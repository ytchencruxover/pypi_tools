#!/usr/bin/env python3
"""靜態求解：從每個套件的三版窗口中選出一個互相相容的組合。

為什麼不交給 pip：512 個頂層需求 × 每個 3 個候選，pip 的回溯 resolver 會回報
`resolution-too-deep`（實測 27 分鐘後放棄）。但這個問題其實不需要通用 resolver ——
所有候選版本的 requires_dist 都已經抓在本地快取裡，可以直接做約束傳播。

演算法（約束傳播，無網路 I/O，迭代是瞬間的）：
  1. 每個套件先選窗口中最新的版本
  2. 檢查所有「已選版本」之間的相依條件
  3. 有違反時：優先把「提出要求的那一方」降一個候選（它可能有較寬鬆的舊版）；
     該方已無候選可降時，才把「被要求的目標」往下移窗口
  4. 重複到穩定或判定無解

用法: static_solve.py <313|314>
"""
import json
import re
import sys
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import parse as vparse, InvalidVersion

PY_VER = sys.argv[1]
MINOR = int(PY_VER[1:])
MAX_ROUND = 300

ENV = {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
       "python_version": f"3.{MINOR}", "python_full_version": f"3.{MINOR}.0",
       "platform_machine": "x86_64", "implementation_name": "cpython",
       "platform_python_implementation": "CPython", "extra": ""}

BUILD_TOOLING = {"setuptools", "wheel", "pip", "setuptools-scm", "cython"}


def norm(n):
    return re.sub(r"[-_.]+", "-", n).lower()


win_data = json.load(open(f"work/window_{PY_VER}.json"))
win = win_data["window"]
pin_exact = win_data.get("pinned_exact", {})
allreq = json.load(open("work/deps_all_cache.json"))
pypi = json.load(open("work/pypi_cache.json"))


def usable_versions(pkg):
    """該套件在目標 Python 下所有可用版本，由新到舊。"""
    out = []
    for v, files in pypi[pkg]["releases"].items():
        try:
            pv = vparse(v)
        except InvalidVersion:
            continue
        if pv.is_prerelease:
            continue
        for f in files:
            fn = f["fn"]
            if fn.endswith((".tar.gz", ".zip")):
                out.append((pv, v)); break
            if not fn.endswith(".whl"):
                continue
            parts = fn[:-4].split("-")
            if len(parts) < 5:
                continue
            pytag, abitag, plat = parts[-3], parts[-2], parts[-1]
            if not (plat == "any" or
                    any("manylinux" in x and "x86_64" in x for x in plat.split("."))):
                continue
            tags = pytag.split(".")
            if abitag.startswith("abi"):
                for t in tags:
                    m = re.fullmatch(r"cp(\d)(\d+)", t)
                    if m and (int(m.group(1)), int(m.group(2))) <= (3, MINOR):
                        out.append((pv, v)); break
                else:
                    continue
                break
            if f"cp3{MINOR}" in tags or any(t.startswith("py3") for t in tags):
                out.append((pv, v)); break
    out.sort(reverse=True)
    return [v for _, v in out]


# 候選清單：窗口內由新到舊；精確釘版的只有一個候選
cands, extended = {}, {}
for p, info in win.items():
    if p in pin_exact:
        cands[p] = [pin_exact[p]]
    else:
        cands[p] = list(reversed(info["window"]))
    extended[p] = False

sel = {p: c[0] for p, c in cands.items()}


def _extra_names(marker):
    """從 marker 取出它要求的 extra 名稱（可能多個）。"""
    return set(re.findall(r'extra\s*==\s*[\'"]([^\'"]+)[\'"]', str(marker)))


def activated_extras():
    """算出哪些 (套件, extra) 被啟用。

    別人寫 A -> B[e] 時，B 的 `extra == "e"` 相依就會生效 ——
    原本一律跳過 extra 是錯的：spyder 要求 python-lsp-server[all]，
    而該 extra 綁 autopep8<2.1.0，實測確實造成衝突。
    啟用會傳遞（某個 extra 的相依可能再啟用別人的 extra），所以要迭代到穩定。
    """
    act = set()
    for _ in range(20):
        before = len(act)
        for pkg, ver in sel.items():
            deps = allreq.get(f"{pkg}=={ver}")
            if not isinstance(deps, list):
                continue
            for raw in deps:
                try:
                    r = Requirement(raw)
                except Exception:
                    continue
                if not r.extras:
                    continue
                t = norm(r.name)
                if t not in sel:
                    continue
                # 這條本身若在某個 extra 底下，需該 extra 已被啟用才算
                if r.marker:
                    needed = _extra_names(r.marker)
                    if needed and not any((pkg, e) in act for e in needed):
                        continue
                    if not needed:
                        try:
                            if not r.marker.evaluate(ENV):
                                continue
                        except Exception:
                            pass
                for e in r.extras:
                    act.add((t, e))
        if len(act) == before:
            break
    return act


ACT = set()


def reqs_of(pkg, ver):
    deps = allreq.get(f"{pkg}=={ver}")
    if not isinstance(deps, list):
        return []
    out = []
    for raw in deps:
        try:
            r = Requirement(raw)
        except Exception:
            continue
        t = norm(r.name)
        if t not in sel or t in BUILD_TOOLING:
            continue
        if r.marker:
            needed = _extra_names(r.marker)
            if needed:
                # 只有該 extra 已被啟用時才算
                if not any((pkg, e) in ACT for e in needed):
                    continue
            else:
                try:
                    if not r.marker.evaluate(ENV):
                        continue
                except Exception:
                    pass
        if r.specifier:
            out.append((t, r.specifier))
    return out


def violations():
    global ACT
    ACT = activated_extras()
    bad = []
    for p, v in sel.items():
        for target, spec in reqs_of(p, v):
            try:
                if not spec.contains(vparse(sel[target]), prereleases=True):
                    bad.append((p, v, target, spec))
            except InvalidVersion:
                pass
    return bad


log = []
for rnd in range(1, MAX_ROUND + 1):
    bad = violations()
    if not bad:
        print(f"第 {rnd} 輪達到穩定，無衝突。")
        break
    requester, rver, target, spec = bad[0]
    # 先試著把提出要求的一方降版
    ri = cands[requester].index(sel[requester])
    if requester not in pin_exact and ri + 1 < len(cands[requester]):
        sel[requester] = cands[requester][ri + 1]
        log.append(f"{requester}: {rver} → {sel[requester]}（其要求 {target}{spec} 不滿足，降版）")
        continue
    # 否則把目標往下移窗口（政策例外）
    all_v = usable_versions(target)
    fit = [v for v in all_v if spec.contains(vparse(v), prereleases=True)]
    if not fit:
        print(f"無解：{requester} {rver} 要求 {target}{spec}，但 {target} 無任何可用版本符合。")
        sys.exit(1)
    newwin = fit[:3]
    cands[target] = newwin
    sel[target] = newwin[0]
    extended[target] = True
    log.append(f"{target}: 窗口下移 → {newwin}（因 {requester} {sel[requester]} 要求 {spec}）")
else:
    print(f"超過 {MAX_ROUND} 輪未收斂。")
    sys.exit(1)

print(f"\n調整紀錄（{len(log)} 筆）：")
for line in log:
    print("  " + line)

out = {p: {"version": sel[p],
           "window": win[p]["window"],
           "candidates": cands[p],
           "window_shifted": extended[p],
           "kind": win[p]["kind"]}
       for p in sorted(sel)}
json.dump(out, open(f"work/solved_{PY_VER}.json", "w"), ensure_ascii=False, indent=1)
with open(f"work/pinned_{PY_VER}.txt", "w") as f:
    for p in sorted(sel):
        f.write(f"{p}=={sel[p]}\n")
print(f"\n已寫入 work/solved_{PY_VER}.json 與 work/pinned_{PY_VER}.txt（{len(sel)} 筆）")
