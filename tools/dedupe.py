#!/usr/bin/env python3
"""把 pypi_list 去重成不重複套件名清單。
條件 3 用「最新三個版本」，所以 input 的版本號不參與選版，只保留供比對。"""
import json, re
from collections import defaultdict
from pathlib import Path

def norm(n): return re.sub(r"[-_.]+", "-", n).lower()

rows = []
for line in Path("pypi_list").read_text().splitlines():
    if not line.strip(): continue
    parts = line.split("\t")
    name = parts[0].strip()
    if not name or name.lower() == "package": continue
    rows.append((name, parts[1].strip() if len(parts) > 1 else ""))

groups = defaultdict(list)
for name, ver in rows:
    groups[norm(name)].append({"spelling": name, "input_version": ver})

out = {k: {"canonical": k,
           "spellings": sorted({g["spelling"] for g in v}),
           "input_versions": sorted({g["input_version"] for g in v if g["input_version"]}),
           "occurrences": len(v)}
       for k, v in sorted(groups.items())}

Path("work/unique_packages.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
Path("work/unique_packages.txt").write_text("".join(f"{k}\n" for k in sorted(out)))
print(f"資料列 {len(rows)} → 不重複套件 {len(out)}")
