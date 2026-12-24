"""決定 3.15 需要、而索引裡還沒有的檔案。
用目標環境（cp315 / manylinux_2_28 / x86_64）的 tag 集合做比對，
而不是字串猜測 —— abi3 與 py3-none-any 都會被正確涵蓋。"""
import json
from pathlib import Path
import os, os, re, sys, urllib.request as U
# 相依在專案根的 .tools/（bootstrap.sh 產生）
_T = Path(__file__).resolve().parent
for _b in (_T, _T.parent):
    if (_b / ".tools" / "py").is_dir():
        sys.path.insert(0, str(_b / ".tools" / "py"))
        break
from packaging.tags import cpython_tags, compatible_tags, Tag
from packaging.utils import parse_wheel_filename, canonicalize_name

S = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PYPI_INDEX", "simple")
ACCEPT = "application/vnd.pypi.simple.v1+json"

# 目標環境的 tag 集合：cp315、linux x86_64、glibc <= 2.35（主機實際值）
plats = [f"manylinux_2_{m}_x86_64" for m in range(35, 4, -1)]
plats += ["manylinux2014_x86_64", "manylinux_2_17_x86_64",
          "manylinux2010_x86_64", "manylinux1_x86_64", "linux_x86_64"]
ok_tags = set()
for t in cpython_tags((3, 15), platforms=plats):
    ok_tags.add(t)
for t in compatible_tags((3, 15), platforms=plats):
    ok_tags.add(t)

have = {}
for d in os.listdir(S):
    p = os.path.join(S, d)
    if os.path.isdir(p):
        for f in os.listdir(p):
            if f.endswith((".whl", ".tar.gz")):
                have[f] = d

lock = []
LOCK = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("PYPI_LOCK", "requirements.lock.txt")
for line in open(LOCK):
    s = line.strip()
    if "==" in s and not s.startswith("#"):
        n, v = s.split("==", 1)
        lock.append((canonicalize_name(n), v.split()[0]))

need, already, nofile, tot = [], 0, [], 0
for name, ver in lock:
    try:
        req = U.Request(f"https://pypi.org/simple/{name}/", headers={"Accept": ACCEPT})
        data = json.load(U.urlopen(req, timeout=30))
    except Exception as e:
        nofile.append((name, ver, f"查詢失敗 {type(e).__name__}")); continue
    best = None
    sdist = None
    for f in data.get("files", []):
        fn = f["filename"]
        if fn.endswith(".whl"):
            try:
                pn, pv, _, tags = parse_wheel_filename(fn)
            except Exception:
                continue
            if str(pv) != ver:
                continue
            if any(t in ok_tags for t in tags):
                # 偏好非 any 的（更專一），其次任何符合的
                score = 0 if any(t.platform != "any" for t in tags) else 1
                if best is None or score < best[0]:
                    best = (score, fn, f.get("url"), f.get("size") or 0)
        elif fn.endswith((".tar.gz", ".zip")) and f"-{ver}." in fn or fn.startswith(f"{name}-{ver}."):
            sdist = (fn, f.get("url"), f.get("size") or 0)
    if best:
        _, fn, url, sz = best
        if fn in have:
            already += 1
        else:
            need.append((name, fn, url, sz)); tot += sz
    elif sdist:
        fn, url, sz = sdist
        if fn in have:
            already += 1
        else:
            need.append((name, fn, url, sz)); tot += sz
    else:
        nofile.append((name, ver, "無符合 tag 的檔案"))

print(f"  lock 3.15        {len(lock)} 筆")
print(f"  索引已有          {already} 筆")
print(f"  需要下載          {len(need)} 筆  共 {tot/2**30:.2f} GB")
print(f"  找不到檔案        {len(nofile)} 筆")
for n, v, why in nofile[:12]:
    print(f"    {n}=={v}  {why}")
print("\n  前 12 大待下載：")
for n, fn, url, sz in sorted(need, key=lambda x: -x[3])[:12]:
    print("    %-26s %8.1f MB  %s" % (n, sz/2**20, fn[:58]))
json.dump([{"name": n, "file": fn, "url": u, "size": s} for n, fn, u, s in need],
          open("/tmp/dl315c.json", "w"), indent=1)
