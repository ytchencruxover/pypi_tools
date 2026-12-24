#!/usr/bin/env python3
"""逐一測試已安裝套件能否 import —— 每個模組用獨立子程序。

為什麼要隔離：llvmlite/numba 與 tensorflow/torch/triton 各自內嵌一份 LLVM，
在同一程序載入會觸發 LLVM 的 CommandLine 重複註冊檢查並直接 exit()，
讓整個測試程序崩潰（實測訊息：
  "Option 'bitcode-mdindex-threshold' registered more than once!"）。
每個模組獨立子程序還能把 segfault / 無限等待隔離開來。

套件名與 import 名常不同（scikit-learn → sklearn、pillow → PIL），
所以用 importlib.metadata.packages_distributions() 取得安裝後的實際對照，
而非猜測名稱。
"""
import importlib.metadata as md
import json
import re
import subprocess
import sys

IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
TIMEOUT = 120

mod2dist = md.packages_distributions()
dist2mods = {}
for mod, dists in mod2dist.items():
    for d in dists:
        dist2mods.setdefault(d.lower().replace("_", "-"), set()).add(mod)

installed = {}
for d in md.distributions():
    name = (d.metadata["Name"] or "").strip()
    if name:
        installed[name.lower().replace("_", "-")] = d.version

results = {"ok": [], "failed": [], "no_module": []}
targets = []
for dist in sorted(installed):
    # packages_distributions() 會回傳一些不是模組的東西：mypyc 編譯產物
    # （black 的 85cae...__mypyc）、型別 stub 目錄（wrapt-stubs）、帶路徑分隔符的
    # 項目（sentencepiece/__init__），以及 top_level.txt 寫錯的條目
    # （pandas-datareader 列了 conftest/dist/docs/tests）。只留合法頂層識別字。
    mods = sorted(m for m in dist2mods.get(dist, [])
                  if IDENT.match(m) and not m.startswith("_")
                  and "__mypyc" not in m
                  and m not in ("tests", "test", "docs", "examples", "conftest",
                                "dist", "build", "setup", "COPYING", "LICENSE"))
    if not mods:
        results["no_module"].append({"dist": dist, "version": installed[dist]})
    else:
        for m in mods:
            targets.append((dist, installed[dist], m))

print(f"待測 {len(targets)} 個模組（來自 {len(installed)} 個套件）", flush=True)

for i, (dist, ver, mod) in enumerate(targets, 1):
    try:
        p = subprocess.run(
            [sys.executable, "-c",
             f"import warnings; warnings.filterwarnings('ignore'); import {mod}"],
            capture_output=True, text=True, timeout=TIMEOUT)
        if p.returncode == 0:
            results["ok"].append({"dist": dist, "version": ver, "module": mod})
        else:
            err = (p.stderr or "").strip().splitlines()
            # 取最後一行有意義的錯誤
            msg = next((l for l in reversed(err) if l.strip() and not l.startswith(" ")), "")
            results["failed"].append({
                "dist": dist, "version": ver, "module": mod,
                "returncode": p.returncode,
                "error": msg[:220],
                "stderr_tail": "\n".join(err[-6:])[:700],
            })
    except subprocess.TimeoutExpired:
        results["failed"].append({
            "dist": dist, "version": ver, "module": mod,
            "returncode": None, "error": f"TIMEOUT (>{TIMEOUT}s)", "stderr_tail": ""})
    if i % 100 == 0:
        print(f"  ...{i}/{len(targets)}  成功 {len(results['ok'])} 失敗 {len(results['failed'])}", flush=True)

out = sys.argv[1] if len(sys.argv) > 1 else "/out/import_result.json"
with open(out, "w") as f:
    json.dump({
        "python": sys.version.split()[0],
        "installed_dists": len(installed),
        "modules_tested": len(targets),
        "import_ok": len(results["ok"]),
        "import_failed": len(results["failed"]),
        "no_top_level_module": len(results["no_module"]),
        **results,
    }, f, ensure_ascii=False, indent=1)

print(f"\npython       {sys.version.split()[0]}")
print(f"已安裝套件    {len(installed)}")
print(f"測試模組      {len(targets)}")
print(f"import 成功   {len(results['ok'])}")
print(f"import 失敗   {len(results['failed'])}")
print(f"無頂層模組    {len(results['no_module'])}")
