#!/usr/bin/env python3
"""依既有索引的實際檔案，產生原 repo parallel_download.sh 吃的 download.txt。

格式（逗號分隔，無標頭）：
    <目標目錄>,<下載URL>,<MD5>

檔案清單以本機索引為準（那是已驗證過的交付內容），
URL 與 MD5 向 PyPI 的 JSON API 查 —— 一個套件一次呼叫，一次拿到所有版本的檔案。

目錄名用 PEP 503 正規化（原 repo 缺這步，導致 SQLAlchemy 之類的大寫套件 pip 404）。
"""
import json, os, re, sys, urllib.request as U
from pathlib import Path
# 相依在專案根的 .tools/（bootstrap.sh 產生）
_T = Path(__file__).resolve().parent
for _b in (_T, _T.parent):
    if (_b / ".tools" / "py").is_dir():
        sys.path.insert(0, str(_b / ".tools" / "py"))
        break
from packaging.tags import cpython_tags, compatible_tags
from packaging.utils import parse_wheel_filename

_PLATS = [f"manylinux_2_{m}_x86_64" for m in range(35, 4, -1)] + [
    "manylinux2014_x86_64", "manylinux_2_17_x86_64",
    "manylinux2010_x86_64", "manylinux1_x86_64", "linux_x86_64"]

def tagset(minor):
    return (set(cpython_tags((3, minor), platforms=_PLATS))
            | set(compatible_tags((3, minor), platforms=_PLATS)))

SIMPLE = sys.argv[1] if len(sys.argv) > 1 else \
    os.environ.get("PYPI_INDEX", "simple")
OUT_ROOT = sys.argv[2] if len(sys.argv) > 2 else "/output/simple"
OUT_DIR = sys.argv[3] if len(sys.argv) > 3 else os.environ.get("PYPI_BUNDLE_ROOT", ".")
BUNDLE = os.environ.get("PYPI_BUNDLE_DIR", "bundle")

norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()

# 索引中每個套件實際有哪些檔
have = {}
for d in sorted(os.listdir(SIMPLE)):
    p = os.path.join(SIMPLE, d)
    if os.path.isdir(p):
        fs = {f for f in os.listdir(p) if f.endswith((".whl", ".tar.gz"))}
        if fs:
            have[d] = fs
print(f"  索引：{len(have)} 個套件，{sum(len(v) for v in have.values())} 個檔", flush=True)

# 向 PyPI 查 URL 與 md5
meta, miss = {}, []
for i, pkg in enumerate(sorted(have), 1):
    try:
        d = json.load(U.urlopen(f"https://pypi.org/pypi/{pkg}/json", timeout=30))
    except Exception as e:
        miss.append((pkg, f"{type(e).__name__}")); continue
    for rel in d.get("releases", {}).values():
        for f in rel:
            if f["filename"] in have[pkg]:
                meta[f["filename"]] = (f["url"], f["digests"].get("md5", ""))
    if i % 100 == 0:
        print(f"  ...{i}/{len(have)}", flush=True)

# 每個 Python 版本一份，另產一份全量
def write(name, files):
    path = os.path.join(OUT_DIR, name)
    n, nomd5, notfound = 0, 0, []
    with open(path, "w") as fh:
        for pkg, fn in files:
            if fn not in meta:
                notfound.append(fn); continue
            url, md5 = meta[fn]
            fh.write(f"{OUT_ROOT}/{norm(pkg)},{url},{md5}\n")
            n += 1
            if not md5: nomd5 += 1
    print(f"  {name}: {n} 筆" + (f"（{nomd5} 筆無 MD5）" if nomd5 else "")
          + (f"，{len(notfound)} 筆在 PyPI 查不到" if notfound else ""))
    return notfound

allfiles = [(pkg, fn) for pkg, fs in have.items() for fn in sorted(fs)]
nf = write("download_all.txt", allfiles)

# 依各版 lock 切分：lock 列出的套件==版本，取索引中該版本的檔
for v in ("py313", "py314", "py315"):
    lock = {}
    lp = f"{BUNDLE}/{v}/requirements.lock.txt"
    if not os.path.exists(lp): continue
    for line in open(lp):
        s = line.strip()
        if "==" in s and not s.startswith("#"):
            a, b = s.split("==", 1); lock[norm(a)] = b.split()[0]
    # 用 packaging.tags 精確挑「該 Python 版本實際會用的那一個檔」——
    # 只比對版本號會把同版本的其他 cpXX wheel 也收進來（實測 py313 多收 154 筆）
    minor = int(v[3:])
    OK = tagset(minor)
    sel = []
    for pkg, fs in have.items():
        if norm(pkg) not in lock: continue
        ver = lock[norm(pkg)]
        best = None
        for fn in sorted(fs):
            if fn.endswith(".whl"):
                try:
                    _, pv, _, tags = parse_wheel_filename(fn)
                except Exception:
                    continue
                if str(pv) != ver or not any(t in OK for t in tags):
                    continue
                # 偏好帶平台的（更專一），其次 any
                score = 0 if any(t.platform != "any" for t in tags) else 1
                if best is None or score < best[0]:
                    best = (score, fn)
            elif f"-{ver}." in fn and best is None:
                best = (2, fn)
        if best:
            sel.append((pkg, best[1]))
    write(f"download_{v}.txt", sel)

if miss:
    print(f"  ! PyPI 查詢失敗 {len(miss)} 個: {miss[:5]}")
if nf:
    print(f"  ! 索引有但 PyPI 查不到 {len(nf)} 個（可能已下架）: {nf[:5]}")
