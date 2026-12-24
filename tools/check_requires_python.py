"""掃 lock 裡每個 wheel 的 Requires-Python，找出排除 3.15 的。
讀本機索引的檔案本身（wheel 的 METADATA），不靠 PyPI 的 JSON 欄位 ——
presidio-analyzer 正是兩者不一致才漏掉的。"""
import os, re, sys, zipfile, tarfile
sys.path.insert(0, "/tmp/pkgdeps")
from packaging.specifiers import SpecifierSet
from packaging.version import Version

S = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PYPI_INDEX", "simple")
LOCK = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("PYPI_LOCK", "requirements.lock.txt")
norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()
PY315 = Version("3.15.2")

bad, nometa = [], []
for line in open(LOCK):
    s = line.strip()
    if "==" not in s or s.startswith("#"):
        continue
    name, ver = s.split("==", 1); ver = ver.split()[0]
    d = os.path.join(S, norm(name))
    if not os.path.isdir(d):
        nometa.append((name, ver, "索引無此套件")); continue
    cands = [f for f in os.listdir(d) if ver in f and f.endswith((".whl", ".tar.gz"))]
    if not cands:
        nometa.append((name, ver, "索引無此版本")); continue
    f = sorted(cands)[0]
    p = os.path.join(d, f)
    text = ""
    try:
        if f.endswith(".whl"):
            with zipfile.ZipFile(p) as z:
                mn = next((n for n in z.namelist() if n.endswith(".dist-info/METADATA")), None)
                if mn: text = z.read(mn).decode("utf-8", "replace")
        else:
            with tarfile.open(p) as t:
                mn = next((n for n in t.getnames() if n.endswith("PKG-INFO")), None)
                if mn: text = t.extractfile(mn).read().decode("utf-8", "replace")
    except Exception as e:
        nometa.append((name, ver, f"讀取失敗 {type(e).__name__}")); continue
    m = re.search(r"^Requires-Python:\s*(.+)$", text, re.M)
    if not m:
        continue
    spec = m.group(1).strip()
    try:
        if PY315 not in SpecifierSet(spec, prereleases=True):
            bad.append((name, ver, spec, f))
    except Exception:
        nometa.append((name, ver, f"無法解析 Requires-Python: {spec}"))

print(f"=== Requires-Python 排除 3.15 的：{len(bad)} 個 ===")
for n, v, sp, f in sorted(bad):
    print(f"  {n}=={v:<16} Requires-Python: {sp}")
if nometa:
    print(f"\n=== 無法判定：{len(nometa)} 個 ===")
    for n, v, w in nometa[:15]:
        print(f"  {n}=={v}  {w}")
