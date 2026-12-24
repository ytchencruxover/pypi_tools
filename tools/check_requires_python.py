"""掃 lock 裡每個 wheel 的 Requires-Python，找出排除目標版本的套件。

與 solve.py 內建的 postcheck 是**兩階段，不是重複**：

    solve.py 的 postcheck   讀 PyPI JSON 的 requires-python 欄位   解析階段用
    本工具                  讀 wheel 本體的 METADATA              下載完成後用

實測兩者會不一致 —— PyPI 的 JSON 欄位與 wheel 內的宣告可能不同步，
所以解析時用前者快速擋掉大部分，檔案到手後再用後者做最終確認。
刪掉任何一個都會留下漏洞。

用法: check_requires_python.py [索引目錄] [lock檔]
      或設 PYPI_INDEX / PYPI_LOCK 環境變數

實例：presidio-analyzer 在 PyPI JSON 宣告 <3.14，uv 仍把它選進 3.15 的 lock，
是離線安裝失敗才發現的。
"""
import os, re, sys, zipfile, tarfile
from pathlib import Path
# 相依在專案根的 .tools/（bootstrap.sh 產生）
_T = Path(__file__).resolve().parent
for _b in (_T, _T.parent):
    if (_b / ".tools" / "py").is_dir():
        sys.path.insert(0, str(_b / ".tools" / "py"))
        break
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
