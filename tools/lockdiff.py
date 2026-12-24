#!/usr/bin/env python3
"""比較兩份 lock，輸出新增／移除／升版／降版。

    lockdiff.py <lock_A> <lock_B> [--index <simple目錄>] [--explain] [--json 檔]

為什麼需要：
    聯集／差集／升版／降版四個操作的「輸出」都是這份 diff ——
    因為解析是全域的，無法從輸入的差集推出輸出的差集
    （動一個套件，resolver 可能連帶改掉不相干套件的版本）。
    所以每個操作都是「改輸入 → 重解 → diff」，diff 是共用的那一塊。

輸入
    lock_A / lock_B   requirements.lock.txt 格式（`pkg==version` 一行一筆）

輸出（stdout 摘要；--json 另存完整結果）
    added        B 有、A 沒有
    removed      A 有、B 沒有
    upgraded     版本變新
    downgraded   版本變舊
    unchanged    版本相同

選項
    --index    同時算「檔案層」的差異：B 需要但索引沒有的檔、
               以及移除後可能變成孤兒的檔（孤兒判定需配合 refcount.py）
    --explain  對 removed / downgraded 查 PyPI，說明是不是「該版本無可用 wheel」
"""
import argparse
import json
import re
import sys
import urllib.request as U
from pathlib import Path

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

from packaging.tags import compatible_tags, cpython_tags      # noqa: E402
from packaging.utils import canonicalize_name, parse_wheel_filename  # noqa: E402
from packaging.version import InvalidVersion, Version         # noqa: E402

ACCEPT = "application/vnd.pypi.simple.v1+json"
PLATS = [f"manylinux_2_{m}_x86_64" for m in range(40, 4, -1)] + [
    "manylinux2014_x86_64", "manylinux_2_17_x86_64",
    "manylinux2010_x86_64", "manylinux1_x86_64", "linux_x86_64"]


def read_lock(path):
    d = {}
    for line in Path(path).read_text().splitlines():
        s = line.strip()
        if "==" in s and not s.startswith("#"):
            n, v = s.split("==", 1)
            d[canonicalize_name(n)] = v.split()[0].strip()
    return d


def cmp_ver(a, b):
    """回傳 -1/0/1；版本字串無法解析時退回字串比較。"""
    try:
        va, vb = Version(a), Version(b)
        return (va > vb) - (va < vb)
    except InvalidVersion:
        return (a > b) - (a < b)


def pypi_files(name, cache={}):
    name = canonicalize_name(name)
    if name not in cache:
        try:
            r = U.urlopen(U.Request(f"https://pypi.org/simple/{name}/",
                                    headers={"Accept": ACCEPT}), timeout=30)
            cache[name] = json.load(r).get("files", [])
        except Exception:
            cache[name] = []
    return cache[name]


def usable_versions(name, minor):
    """該套件有哪些版本提供了 Python 3.<minor> 可用的 wheel。"""
    ok = (set(cpython_tags((3, minor), platforms=PLATS))
          | set(compatible_tags((3, minor), platforms=PLATS)))
    vs = set()
    for f in pypi_files(name):
        fn = f["filename"]
        if not fn.endswith(".whl"):
            continue
        try:
            _, pv, _, tags = parse_wheel_filename(fn)
        except Exception:
            continue
        if any(t in ok for t in tags):
            vs.add(str(pv))
    return vs


def index_files(simple):
    """索引中每個套件實際有哪些檔。"""
    out = {}
    root = Path(simple)
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if d.is_dir():
            fs = {f.name for f in d.iterdir()
                  if f.suffix in (".whl", ".gz", ".zip")}
            if fs:
                out[d.name] = fs
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lock_a")
    ap.add_argument("lock_b")
    ap.add_argument("--index")
    ap.add_argument("--explain", action="store_true")
    ap.add_argument("--minor", type=int, default=None,
                    help="目標 Python 次版本（--explain 用，預設從檔名猜）")
    ap.add_argument("--json")
    ap.add_argument("--label-a", default=None)
    ap.add_argument("--label-b", default=None)
    a = ap.parse_args()

    A, B = read_lock(a.lock_a), read_lock(a.lock_b)
    la = a.label_a or Path(a.lock_a).name
    lb = a.label_b or Path(a.lock_b).name

    minor = a.minor
    if minor is None:
        m = re.search(r"3?1(\d)", Path(a.lock_a).stem + Path(a.lock_b).stem)
        minor = 10 + int(m.group(1)) if m else 13

    res = {"a": {"file": str(Path(a.lock_a).resolve()), "label": la, "count": len(A)},
           "b": {"file": str(Path(a.lock_b).resolve()), "label": lb, "count": len(B)},
           "added": {}, "removed": {}, "upgraded": {}, "downgraded": {},
           "unchanged_count": 0}

    for p in sorted(set(A) | set(B)):
        if p not in A:
            res["added"][p] = B[p]
        elif p not in B:
            res["removed"][p] = A[p]
        else:
            c = cmp_ver(B[p], A[p])
            if c > 0:
                res["upgraded"][p] = {"from": A[p], "to": B[p]}
            elif c < 0:
                res["downgraded"][p] = {"from": A[p], "to": B[p]}
            else:
                res["unchanged_count"] += 1

    print(f"  {la}: {len(A)} 筆    {lb}: {len(B)} 筆")
    print(f"  新增 {len(res['added'])}  移除 {len(res['removed'])}  "
          f"升版 {len(res['upgraded'])}  降版 {len(res['downgraded'])}  "
          f"不變 {res['unchanged_count']}")

    if a.explain and (res["removed"] or res["downgraded"]):
        print(f"\n  查 PyPI 判定原因（Python 3.{minor}）…")
        for p, v in res["removed"].items():
            uv = usable_versions(p, minor)
            if not uv:
                sd = any(f["filename"].endswith((".tar.gz", ".zip"))
                         for f in pypi_files(p))
                reason = "只發 sdist（--no-build 解不出來，需另外補回）" if sd \
                    else f"無任何 3.{minor} 可用 wheel"
            elif v in uv:
                reason = "該版本可用 → 應是相依衝突或頂層需求被移除"
            else:
                reason = f"該版本不可用，可用的最新是 {max(uv, key=Version)}"
            res["removed"][p] = {"version": v, "reason": reason}
        for p, d in res["downgraded"].items():
            uv = usable_versions(p, minor)
            d["reason"] = ("原版本無可用 wheel" if d["from"] not in uv
                           else "被相依條件壓低")

    def show(title, items, fmt):
        if not items:
            return
        print(f"\n  --- {title}（{len(items)}）---")
        for k in sorted(items):
            print("    " + fmt(k, items[k]))

    show("新增", res["added"], lambda k, v: f"{k}=={v}")
    show("移除", res["removed"],
         lambda k, v: f"{k}=={v['version']}  {v['reason']}" if isinstance(v, dict)
         else f"{k}=={v}")
    show("升版", res["upgraded"], lambda k, v: f"{k}  {v['from']} → {v['to']}")
    show("降版", res["downgraded"],
         lambda k, v: f"{k}  {v['from']} → {v['to']}"
         + (f"  {v['reason']}" if "reason" in v else ""))

    if a.index:
        idx = index_files(a.index)
        need, orphan = [], []
        for p, v in B.items():
            fs = idx.get(p, set())
            if not any(f"-{v}-" in f or f"-{v}." in f for f in fs):
                need.append(f"{p}=={v}")
        for p, v in A.items():
            if p not in B:
                orphan += [f"{p}/{f}" for f in idx.get(p, set())]
            elif cmp_ver(B[p], v) != 0:
                orphan += [f"{p}/{f}" for f in idx.get(p, set())
                           if f"-{v}-" in f or f"-{v}." in f]
        res["index"] = {"path": str(Path(a.index).resolve()),
                        "need_download": need, "possibly_orphan": orphan}
        print(f"\n  --- 索引差異 ---")
        print(f"    B 需要但索引沒有：{len(need)}")
        for x in need[:10]:
            print(f"      {x}")
        if len(need) > 10:
            print(f"      …另 {len(need) - 10} 筆")
        print(f"    A 用過、B 不用的檔：{len(orphan)}"
              f"（實際能否刪除須用 refcount 確認其他 lock 是否仍引用）")

    if a.json:
        Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"\n  完整結果：{a.json}")


if __name__ == "__main__":
    main()
