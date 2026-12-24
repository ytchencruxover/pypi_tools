#!/usr/bin/env python3
"""反查：清單裡有誰依賴指定的套件（以 Linux / CPython 3.13 評估 marker）。"""
import json, re, sys
from packaging.requirements import Requirement

ENV = {"sys_platform":"linux","platform_system":"Linux","os_name":"posix",
       "python_version":"3.13","python_full_version":"3.13.0",
       "platform_machine":"x86_64","implementation_name":"cpython",
       "platform_python_implementation":"CPython","extra":""}

def norm(n): return re.sub(r"[-_.]+","-",n).lower()

deps = json.load(open("work/deps_cache.json"))
targets = {norm(t) for t in sys.argv[1:]}

hits = []
for pkg, d in sorted(deps.items()):
    for raw in d.get("requires_dist", []):
        try: r = Requirement(raw)
        except Exception: continue
        if norm(r.name) not in targets: continue
        optional = bool(r.marker and "extra" in str(r.marker))
        applies = True
        if r.marker and not optional:
            try: applies = r.marker.evaluate(ENV)
            except Exception: applies = True
        hits.append((pkg, d["version"], raw, optional, applies))

if not hits:
    print("  沒有任何套件依賴這些名稱 ✓")
for pkg, ver, raw, opt, applies in hits:
    tag = "選用相依(extra)" if opt else ("必要相依" if applies else "條件不成立，不適用")
    print(f"  {pkg} {ver}")
    print(f"      → {raw}   [{tag}]")
