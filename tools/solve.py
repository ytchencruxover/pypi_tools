#!/usr/bin/env python3
"""相依解析：一支吃版本參數，取代 uv_solve_loop.py 與 solve315_final.py。

    用法: solve.py <313|314|315> [--platform x86_64-manylinux_2_28] [--max-round 80]

輸入（皆在 work/ 下）
    constraints_<ver>.txt   版本窗口（`pkg>=lo,<=hi` 或 `pkg==v`）
    requirements_<ver>.txt  頂層需求清單（一行一個套件名）

輸出
    work/lock_<ver>.txt              解出的釘版清單
    work/solve_<ver>_decisions.json  每一次放寬／下壓／移除的理由

為什麼要整併：
    原本兩支迴圈解的是不同問題，缺一不可 ——
      uv_solve_loop.py    相依衝突（A 要求 B<2.0，但窗口是 B>=2.1）→ 窗口往下壓
      solve315_final.py   該 Python 版本無可用 wheel              → 窗口往上移
    分成兩支的結果是：拿其中一支去解另一類問題就會失敗或誤判。

三個內建的教訓（都是實測踩出來的）
    1. 卡住時放寬「被卡住的那個套件」，不是移除「要求它的套件」。
       移除 requirer 會連鎖 —— 實測砍掉 60 個核心套件且 60 輪未收斂。
    2. uv 的 --python-version 只影響 wheel tag 選擇，**不依 requires-python 過濾**。
       解完必須自己掃，否則 uv 回報成功、pip install 才失敗（實測兩度踩到）。
    3. 判斷 wheel 相容性一律用 packaging.tags。regex 比檔名會漏判
       py3-none、abi3（cpNN 是最低支援版本）。
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.request as U
from pathlib import Path

# 相依放在 work/.tools，避免 /tmp 被清就失效（實測踩過）
def _find_tools():
    """相依裝在專案根的 .tools/（bootstrap.sh 產生）。
    工具可能被放在 tools/ 子目錄，所以往上找兩層。"""
    here = Path(__file__).resolve().parent
    for base in (here, here.parent):
        if (base / ".tools" / "py").is_dir():
            return base / ".tools"
    return here / ".tools"


_TOOLS = _find_tools()
if (_TOOLS / "py").is_dir():
    sys.path.insert(0, str(_TOOLS / "py"))

try:
    from packaging.specifiers import SpecifierSet
    from packaging.tags import compatible_tags, cpython_tags
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from packaging.version import InvalidVersion, Version
except ImportError:
    sys.exit("需要 packaging：pip install packaging（或設 PYTHONPATH 指向已安裝處）")

def _project_root():
    """專案根 —— sets/、constraints_*.txt、lock_*.txt 都放這裡。
    工具在 tools/ 子目錄時要往上一層；可用 PYPI_BUNDLE_ROOT 覆寫。"""
    import os
    env = os.environ.get("PYPI_BUNDLE_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve().parent
    return here.parent if here.name == "tools" else here


WORK = _project_root()
ACCEPT = "application/vnd.pypi.simple.v1+json"
PLATS = [f"manylinux_2_{m}_x86_64" for m in range(40, 4, -1)] + [
    "manylinux2014_x86_64", "manylinux_2_17_x86_64",
    "manylinux2010_x86_64", "manylinux1_x86_64", "linux_x86_64"]


def find_uv():
    """uv 可能在 PATH、/tmp/uvbin，或還沒裝。"""
    for c in (str(_TOOLS / "bin" / "uv"), shutil.which("uv"), "/tmp/uvbin/uv"):
        if c and Path(c).exists():
            return c
    sys.exit(f"找不到 uv。安裝：curl -fsSL https://astral.sh/uv/install.sh | "
             f"UV_INSTALL_DIR={_TOOLS}/bin sh")


class PyPI:
    """查 PyPI 的 simple JSON API，結果快取在記憶體。"""

    def __init__(self, minor, glibc_max):
        plats = [p for p in PLATS if self._glibc_ok(p, glibc_max)]
        self.ok_tags = (set(cpython_tags((3, minor), platforms=plats))
                        | set(compatible_tags((3, minor), platforms=plats)))
        self.target = Version(f"3.{minor}")
        self._files = {}

    @staticmethod
    def _glibc_ok(tag, glibc_max):
        m = re.match(r"manylinux_2_(\d+)_", tag)
        return int(m.group(1)) <= glibc_max if m else True

    def files(self, name):
        name = canonicalize_name(name)
        if name not in self._files:
            try:
                r = U.urlopen(U.Request(f"https://pypi.org/simple/{name}/",
                                        headers={"Accept": ACCEPT}), timeout=30)
                self._files[name] = json.load(r).get("files", [])
            except Exception:
                self._files[name] = []
        return self._files[name]

    def usable_versions(self, name):
        """該套件有哪些版本提供了目標 Python 可用的 wheel。"""
        vs = set()
        for f in self.files(name):
            fn = f["filename"]
            if not fn.endswith(".whl"):
                continue
            try:
                _, pv, _, tags = parse_wheel_filename(fn)
            except Exception:
                continue
            if any(t in self.ok_tags for t in tags):
                vs.add(str(pv))
        return sorted(vs, key=Version)

    def window(self, name, n=3, allow_pre=False):
        """該套件在目標 Python 上可用的最新 n 個版本（新→舊）。

        與 make_constraints.py 的差別：那支用 regex 比對檔名 tag，
        會漏判 py3-none 與 abi3；這裡用 packaging.tags，是權威做法。
        """
        vs = self.usable_versions(name)
        stable = [v for v in vs if not Version(v).is_prerelease]
        pool = stable or (vs if allow_pre else [])
        return sorted(pool, key=Version)[-n:] if pool else []

    def newest_any(self, name):
        """該套件在 PyPI 上的最新版（不限 Python 版本）。"""
        vs = set()
        for f in self.files(name):
            fn = f["filename"]
            if not fn.endswith(".whl"):
                continue
            try:
                _, pv, _, _ = parse_wheel_filename(fn)
            except Exception:
                continue
            if not pv.is_prerelease:
                vs.add(str(pv))
        return max(vs, key=Version) if vs else None

    def requires_python_ok(self, name, ver):
        """該版本的檔案是否宣告支援目標 Python。回傳 (是否OK, 宣告字串)。"""
        for f in self.files(name):
            fn = f["filename"]
            if not (f"-{ver}-" in fn or f"-{ver}." in fn):
                continue
            rp = (f.get("requires-python") or "").strip()
            if not rp:
                continue
            try:
                return (self.target in SpecifierSet(rp, prereleases=True)), rp
            except Exception:
                return True, rp
        return True, ""


def load_set(name):
    """讀套件組，回傳 (include{pkg:pin}, exclude{pkg}, sha256)。"""
    d = WORK / "sets" / name
    f = d / "packages.txt"
    if not f.exists():
        sys.exit(f"套件組不存在：{name}（{f}）")
    inc, exc, refs = {}, set(), []
    for line in f.read_text().splitlines():
        t = line.split("#", 1)[0].strip()
        if not t:
            continue
        if t.startswith("-r "):
            refs.append(t[3:].strip())
        elif t.startswith("-"):
            exc.add(canonicalize_name(t[1:].strip()))
        elif "==" in t:
            a, b = t.split("==", 1)
            inc[canonicalize_name(a)] = b.strip()
        else:
            inc[canonicalize_name(t)] = None
    if refs:
        print(f"  ⚠ {name} 引用了 {refs} —— 巢狀展開尚未實作，已忽略")
    meta = {}
    mf = d / "meta.json"
    if mf.exists():
        meta = json.loads(mf.read_text())
    return inc, exc, meta.get("sha256", "")


class Constraints:
    """窗口表：pkg -> ("==", v) 或 (lo, hi)。hi 可為 None。"""

    def __init__(self, path):
        self.head, self.c = [], {}
        for line in Path(path).read_text().splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                self.head.append(line)
            elif "==" in s:
                n, v = s.split("==", 1)
                self.c[canonicalize_name(n)] = ("==", v.strip())
            elif ">=" in s:
                # 注意：只處理 >= 會漏掉 == 的精確釘版（實測漏掉 sympy==1.14.0）
                n = canonicalize_name(s.split(">=")[0])
                lo = s.split(">=")[1].split(",")[0].strip()
                hi = s.split("<=")[1].strip() if "<=" in s else None
                self.c[n] = (lo, hi)

    def dump(self, path):
        out = list(self.head)
        for n, v in sorted(self.c.items()):
            if v[0] == "==":
                out.append(f"{n}=={v[1]}")
            elif v[0] == ">=":            # 硬排除：僅下限，且下限高到無解
                out.append(f"{n}>={v[1]}")
            elif v[1]:
                out.append(f"{n}>={v[0]},<={v[1]}")
            else:
                out.append(f"{n}>={v[0]}")
        Path(path).write_text("\n".join(out) + "\n")


# uv 的錯誤訊息型態。順序重要：先抓「根因」再抓「頂層需求」。
RE_NO_WHEEL = re.compile(r"[Bb]ecause ([A-Za-z0-9._-]+)[><=!~][^\s]* has no usable wheels")
RE_NO_ABI = re.compile(r"[Bb]ecause ([A-Za-z0-9._-]+)[><=!~][^\s]* has no wheels with a matching Python ABI")
RE_ALL_VER = re.compile(r"[Bb]ecause all versions of ([A-Za-z0-9._-]+) have no usable wheels")
# 相依衝突：... depends on <pkg><specifier>
RE_DEPENDS = re.compile(r"depends on ([A-Za-z0-9._-]+)([<>=!~,0-9.*]+)\.?\s*$", re.M)
# 最後才看頂層需求（它是推論鏈的終點，不是根因）
RE_REQUIRE = re.compile(r"you require ([A-Za-z0-9._-]+)(?=[,\s<>=!~])")


def solve(ver, platform, max_round, glibc_max, set_name=None, cons_file=None,
          out_prefix=None, exclude=None, auto_window=True, win_n=3):
    minor = int(ver[1:])
    uv = find_uv()
    pypi = PyPI(minor, glibc_max)

    cons = Constraints(Path(cons_file) if cons_file
                       else WORK / f"constraints_{ver}.txt")
    decisions = {"relaxed_up": {}, "capped_down": {}, "removed": {},
                 "excluded_by_set": [], "no_window": []}

    if set_name:
        inc, exc, sha = load_set(set_name)
        decisions["set"] = {"name": set_name, "sha256": sha, "packages": len(inc)}
        reqs = sorted(inc)
        # 套件組的釘版覆蓋窗口 —— 使用者明確指定的優先於政策
        for k, v in inc.items():
            if v:
                cons.c[k] = ("==", v)
        # 套件組的排除（`-pkg`）要是**硬**排除。
        # 只從頂層需求移除不夠 —— resolver 仍會把它當遞移相依拉進來
        # （實測 subtract --hard 移除 numpy 後，matplotlib/pandas 還是把它拉回 lock）。
        # 做法：寫成不可能滿足的約束。該套件若真的被需要，解析就會失敗並指出是誰要它，
        # 這正是 --hard 想要的語意。
        for k in sorted(exc):
            if k in reqs:
                reqs.remove(k)
            cons.c[k] = (">=", "99999")       # 無此版本 → 被需要時必定失敗
            decisions["excluded_by_set"].append(k)
        if exclude:
            for k in sorted(exclude):
                if k in reqs:
                    reqs.remove(k)
                cons.c.pop(k, None)
                decisions["excluded_by_set"].append(f"{k}（postcheck）")
        no_win = [k for k in reqs if k not in cons.c]
        decisions["no_window"] = no_win
        if no_win and auto_window:
            print(f"  {len(no_win)} 個套件沒有窗口約束，向 PyPI 取最新 {win_n} 版…")
            made, none_usable = {}, []
            for k in no_win:
                w = pypi.window(k, win_n)
                if len(w) >= 2:
                    cons.c[k] = (w[0], w[-1])
                    made[k] = f"{w[0]}~{w[-1]}"
                elif len(w) == 1:
                    cons.c[k] = ("==", w[0])
                    made[k] = f"=={w[0]}"
                else:
                    none_usable.append(k)
            # 可用的最新版若遠落後於上游最新，多半是該套件已停止支援新 Python。
            # 照規則取「可用的最新三版」會拿到古早版本 —— 實測 gensim 在 3.15
            # 只到 0.10.1（2014），而上游最新是 4.4.0。這種要讓使用者知道。
            stale = []
            for k in made:
                newest = pypi.newest_any(k)
                got = cons.c[k][1] if cons.c[k][0] != "==" else cons.c[k][1]
                if newest and got:
                    try:
                        if Version(newest).major > Version(got).major:
                            stale.append((k, got, newest))
                    except InvalidVersion:
                        pass
            decisions["auto_window"] = made
            decisions["no_usable_version"] = none_usable
            decisions["stale_window"] = {k: f"可用最新 {g}，上游最新 {n}"
                                         for k, g, n in stale}
            print(f"    產生 {len(made)} 個窗口"
                  + (f"，{len(none_usable)} 個無可用版本（交給解析迴圈處理）"
                     if none_usable else ""))
            for k, w in list(made.items())[:6]:
                print(f"      {k}  {w}")
            if len(made) > 6:
                print(f"      …另 {len(made) - 6} 個")
            if stale:
                print(f"\n    ⚠ {len(stale)} 個套件的可用版本遠落後於上游最新 ——"
                      f" 該套件可能已停止支援新 Python：")
                for k, g, n in stale:
                    print(f"      {k}  可用最新 {g}　上游最新 {n}")
                print(f"      考慮在套件組加 -{stale[0][0]} 排除，"
                      f"或接受舊版（會寫進 lock）")
        elif no_win:
            print(f"  ⚠ {len(no_win)} 個套件沒有窗口約束，將取最新版（--no-auto-window）："
                  f"{', '.join(no_win[:8])}" + (" …" if len(no_win) > 8 else ""))
    else:
        reqs = [l.strip() for l in (WORK / f"requirements_{ver}.txt").read_text().splitlines()
                if l.strip() and not l.strip().startswith("#")]

    tag = out_prefix or (f"{set_name}_{ver}" if set_name else ver)
    cur_cons = WORK / f".solve_{tag}_cons.txt"
    cur_reqs = WORK / f".solve_{tag}_reqs.txt"
    lock = WORK / f"lock_{tag}.txt"

    for rnd in range(1, max_round + 1):
        cons.dump(cur_cons)
        cur_reqs.write_text("\n".join(reqs) + "\n")
        p = subprocess.run(
            [uv, "pip", "compile", str(cur_reqs),
             "--python-version", f"3.{minor}", "--python-platform", platform,
             "--constraint", str(cur_cons), "--no-build",
             # 不用 allow：會在不必要處挑 rc 版（實測 sympy 選到 1.15.0rc3）
             "--prerelease", "if-necessary-or-explicit",
             "--no-annotate", "--no-header", "-q", "-o", str(lock)],
            capture_output=True, text=True, timeout=1800)

        if p.returncode == 0:
            n = sum(1 for l in lock.read_text().splitlines() if "==" in l)
            print(f"  第 {rnd} 輪：解出 {n} 筆 ✓")
            break

        err = p.stderr
        act = step(err, cons, reqs, pypi, decisions, rnd)
        if act is None:
            print(f"  第 {rnd} 輪：無法判定，中止")
            print("\n".join("    " + x for x in err.strip().splitlines()[-14:]))
            return None, decisions
        reqs = act
    else:
        print(f"  達上限 {max_round} 輪仍未解出")
        return None, decisions

    cur_cons.unlink(missing_ok=True)
    cur_reqs.unlink(missing_ok=True)
    return lock, decisions


def step(err, cons, reqs, pypi, dec, rnd):
    """處理一輪失敗。回傳新的 reqs，或 None 表示無法判定。"""
    # (1) 根因：某套件在目標 Python 上沒有可用 wheel → 窗口往上移
    for rx in (RE_NO_WHEEL, RE_NO_ABI, RE_ALL_VER):
        m = rx.search(err)
        if not m:
            continue
        tgt = canonicalize_name(m.group(1))
        if tgt not in cons.c or cons.c[tgt][0] == "==":
            break
        usable = pypi.usable_versions(tgt)
        old = cons.c[tgt]
        if usable:
            newhi = usable[-1]
            try:
                lo = min(old[0], newhi, key=Version) if old[0] else newhi
            except InvalidVersion:
                lo = old[0] or newhi
            if (str(lo), newhi) == old:
                cons.c.pop(tgt, None)
                dec["removed"][tgt] = "放寬到最新可用版本仍不可滿足"
                print(f"  第 {rnd} 輪：{tgt} 已放到最寬仍失敗 → 移除")
                return [x for x in reqs if canonicalize_name(x) != tgt]
            cons.c[tgt] = (str(lo), newhi)
            dec["relaxed_up"][tgt] = f"{old[0]}~{old[1]} → {lo}~{newhi}"
            print(f"  第 {rnd} 輪：放寬 {tgt} 至 <={newhi}")
            return reqs
        cons.c.pop(tgt, None)
        dec["removed"][tgt] = f"無任何 3.{pypi.target.minor} 可用 wheel"
        print(f"  第 {rnd} 輪：移除 {tgt}（無可用 wheel）")
        return [x for x in reqs if canonicalize_name(x) != tgt]

    # (2) 相依衝突：別的套件要求某個版本範圍 → 窗口往下壓
    m = RE_DEPENDS.findall(err)
    if m:
        tgt, spec = canonicalize_name(m[-1][0]), m[-1][1].rstrip(".")
        if tgt in cons.c and cons.c[tgt][0] != "==":
            old = cons.c[tgt]
            caps = re.findall(r"<=?([0-9][^,\s]*)", spec)
            if caps and old[1] != caps[-1]:
                cons.c[tgt] = (old[0], caps[-1])
                dec["capped_down"][tgt] = f"{old[0]}~{old[1]} → <={caps[-1]}（被 {spec} 限制）"
                print(f"  第 {rnd} 輪：下壓 {tgt} 至 <={caps[-1]}")
                return reqs

    # (3) 最後才看頂層需求（推論鏈終點，不是根因）
    m = RE_REQUIRE.search(err)
    if m and m.group(1) in reqs:
        k = m.group(1)
        mc = re.search(r"cause: (.+?)(?:\n\s*\n|\Z)", err, re.S)
        dec["removed"][k] = " ".join(mc.group(1).split())[:260] if mc else ""
        print(f"  第 {rnd} 輪：移除頂層需求 {k}")
        return [x for x in reqs if x != k]
    return None


def postcheck(lock_path, pypi, minor):
    """④ 解後驗證 —— 內建為必經步驟，不是「記得要跑」。"""
    entries = []
    for line in Path(lock_path).read_text().splitlines():
        s = line.strip()
        if "==" in s and not s.startswith("#"):
            n, v = s.split("==", 1)
            entries.append((canonicalize_name(n), v.split()[0]))

    bad_rp, no_file = [], []
    for name, ver in entries:
        ok, rp = pypi.requires_python_ok(name, ver)
        if not ok:
            bad_rp.append((name, ver, rp))
        if ver not in pypi.usable_versions(name):
            # 純 sdist 套件沒有 wheel，不算錯
            if any(f["filename"].endswith((".tar.gz", ".zip")) for f in pypi.files(name)):
                continue
            no_file.append((name, ver))

    print(f"\n  ④ 解後驗證（{len(entries)} 筆）")
    print(f"    Requires-Python 排除 3.{minor}：{len(bad_rp)}")
    for n, v, rp in bad_rp:
        print(f"      {n}=={v}  Requires-Python: {rp}")
    print(f"    無可用 wheel 且非純 sdist：{len(no_file)}")
    for n, v in no_file:
        print(f"      {n}=={v}")
    if bad_rp or no_file:
        print("    ⚠ uv 不依 requires-python 過濾，這些會在 pip install 階段才失敗")
    return bad_rp, no_file


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("version", choices=["313", "314", "315"])
    ap.add_argument("--platform", default="x86_64-manylinux_2_28")
    ap.add_argument("--max-round", type=int, default=80)
    ap.add_argument("--glibc-max", type=int, default=35,
                    help="目標主機的 glibc 次版本（Ubuntu 22.04 是 35）")
    ap.add_argument("--set", dest="set_name",
                    help="套件組名稱（sets/<name>/），取代 requirements_<ver>.txt")
    ap.add_argument("--constraints", help="自訂窗口約束檔")
    ap.add_argument("--out-prefix", help="輸出檔名前綴（預設 <set>_<ver> 或 <ver>）")
    ap.add_argument("--no-auto-window", action="store_true",
                    help="套件組中沒有窗口約束的套件，不自動向 PyPI 產生（改取最新版）")
    ap.add_argument("--window", type=int, default=3,
                    help="自動窗口取最新幾版（預設 3，與既有政策一致）")
    ap.add_argument("--fix", action="store_true",
                    help="解後驗證發現 Requires-Python 違規時，自動移除並重解")
    a = ap.parse_args()

    tag = a.out_prefix or (f"{a.set_name}_{a.version}" if a.set_name else a.version)
    src = f"套件組 {a.set_name}" if a.set_name else f"requirements_{a.version}.txt"
    print(f"解析 Python 3.{a.version[1:]}　輸入：{src}"
          f"（platform={a.platform}, glibc<=2.{a.glibc_max}）")
    lock, dec = solve(a.version, a.platform, a.max_round, a.glibc_max,
                      a.set_name, a.constraints, a.out_prefix,
                      auto_window=not a.no_auto_window, win_n=a.window)
    out = WORK / f"solve_{tag}_decisions.json"
    out.write_text(json.dumps(dec, ensure_ascii=False, indent=1))

    print(f"\n  放寬 {len(dec['relaxed_up'])} / 下壓 {len(dec['capped_down'])} "
          f"/ 移除 {len(dec['removed'])}"
          + (f" / 套件組排除 {len(dec['excluded_by_set'])}" if dec.get("excluded_by_set") else "")
          + f"　→ {out.name}")
    if lock is None:
        sys.exit(1)

    pypi = PyPI(int(a.version[1:]), a.glibc_max)
    bad_rp, no_file = postcheck(lock, pypi, a.version[1:])

    # ④ 的違規不是「報告完就算」——
    # uv 不會擋，留著就是 pip install 階段才爆。--fix 把它們移掉重解。
    rounds = 0
    while a.fix and bad_rp and rounds < 5:
        rounds += 1
        drop = {n for n, _, _ in bad_rp}
        print(f"\n  --fix 第 {rounds} 輪：移除 {len(drop)} 個 Requires-Python 違規後重解")
        for n in sorted(drop):
            dec.setdefault("removed_by_postcheck", {})[n] = \
                next(rp for x, _, rp in bad_rp if x == n)
        extra = WORK / f".solve_{tag}_exclude.txt"
        prev = set(extra.read_text().split()) if extra.exists() else set()
        extra.write_text("\n".join(sorted(prev | drop)) + "\n")
        lock, d2 = solve(a.version, a.platform, a.max_round, a.glibc_max,
                         a.set_name, a.constraints, a.out_prefix,
                         exclude=prev | drop,
                         auto_window=not a.no_auto_window, win_n=a.window)
        for k in ("relaxed_up", "capped_down", "removed"):
            dec[k].update(d2.get(k, {}))
        if lock is None:
            break
        bad_rp, no_file = postcheck(lock, pypi, a.version[1:])
    if a.fix:
        (WORK / f".solve_{tag}_exclude.txt").unlink(missing_ok=True)
    out.write_text(json.dumps(dec, ensure_ascii=False, indent=1))

    print(f"\n  lock：{lock}")
    sys.exit(0 if not (bad_rp or no_file) else 2)


if __name__ == "__main__":
    main()
