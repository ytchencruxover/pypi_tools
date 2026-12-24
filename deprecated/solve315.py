#!/usr/bin/env python3
"""迭代求解 3.15：uv 一次只報一個不可滿足的套件，
從結論句 "and you require <pkg>, we can conclude that your requirements
are unsatisfiable" 抽出要移除的頂層需求，移掉後重跑。

只移除「真的沒有 cp315 wheel」的，每輪都記下 uv 給的理由，
最後輸出完整的缺件清單與原因，不是猜的。
"""
import re, subprocess, sys, json
from pathlib import Path

UV = "/tmp/uvbin/uv"
INPUT = Path("/tmp/req315_wheel.txt")
OUT = Path("/tmp/lock315.txt")
MAX = 60

pkgs = [l.strip() for l in INPUT.read_text().splitlines() if l.strip()]
removed = {}      # pkg -> uv 給的原因

# 最後一句的形式："and you require X, we can conclude that..."
RE_REQUIRE = re.compile(r"(?:and |because )you require ([A-Za-z0-9._-]+)[,\s]")
RE_ALLVER  = re.compile(r"[Bb]ecause all versions of ([A-Za-z0-9._-]+) have no usable wheels")
RE_NOWHEEL = re.compile(r"hint: You require CPython 3\.15 \(`cp315`\), but we only found wheels for `([A-Za-z0-9._-]+)`")

for rnd in range(1, MAX + 1):
    tmp = Path("/tmp/req315_cur.txt")
    tmp.write_text("\n".join(pkgs) + "\n")
    p = subprocess.run(
        [UV, "pip", "compile", str(tmp),
         "--python-version", "3.15",
         "--python-platform", "x86_64-manylinux_2_28",
         "--no-build", "--no-annotate", "--no-header",
         "-o", str(OUT)],
        capture_output=True, text=True, timeout=1800)
    if p.returncode == 0:
        print(f"  第 {rnd} 輪：解出 {sum(1 for l in OUT.read_text().splitlines() if '==' in l)} 筆 ✓")
        break
    err = p.stderr
    cand = None
    for rx in (RE_REQUIRE, RE_ALLVER, RE_NOWHEEL):
        m = rx.search(err)
        if m and m.group(1) in pkgs:
            cand = m.group(1); break
    if not cand:
        print(f"  第 {rnd} 輪：無法從訊息判定要移除哪個，中止")
        print("  --- stderr ---")
        print("\n".join("    " + l for l in err.strip().splitlines()[-18:]))
        break
    # 記下 uv 的原因（取 cause 那段）
    cause = ""
    mc = re.search(r"cause: (.+?)(?:\n\s*\n|\Z)", err, re.S)
    if mc:
        cause = " ".join(mc.group(1).split())[:300]
    removed[cand] = cause
    pkgs.remove(cand)
    print(f"  第 {rnd} 輪：移除 {cand}（剩 {len(pkgs)}）")
else:
    print(f"  達上限 {MAX} 輪仍未解出")

json.dump(removed, open("/tmp/removed315.json", "w"), ensure_ascii=False, indent=1)
print(f"\n  共移除 {len(removed)} 個頂層需求")
