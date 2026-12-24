#!/usr/bin/env python3
"""最小化政策例外集合：逐一移除每個例外，若仍可解則該例外非必要。

每個例外都是交付時要向客戶解釋的「為什麼這個套件不是最新三版」，
所以必須證明每一個都不可或缺。迴圈自動加入的例外常帶有前一輪設定的殘留
（實測 protobuf 與 opentelemetry-api 就是 --prerelease disallow 那輪的副產物）。
"""
import re
import subprocess
import sys
from pathlib import Path

PY_VER = sys.argv[1]
PY_DOT = f"3.{PY_VER[1:]}"
EXTRA = ["tensorflow"] if PY_VER == "314" else []
MC = Path("work/make_constraints.py")
ORIG = MC.read_text()


def exceptions_in(src):
    block = re.search(r"POLICY_EXCEPTIONS = \{(.*?)\n\}", src, re.S).group(1)
    return [m[0] for m in re.findall(
        r'"([a-z0-9._-]+)": \{\s*\n\s*"cap": "([^"]+)"', block)]


def drop(src, pkg):
    return re.sub(
        r'    "' + re.escape(pkg) + r'": \{\n        "cap": "[^"]*",\n'
        r'        "reason": "(?:[^"]|"\s*\n\s*")*",\n    \},\n', '', src)


def resolves(src):
    MC.write_text(src)
    subprocess.run([sys.executable, "work/make_constraints.py", PY_VER] + EXTRA,
                   capture_output=True)
    cmd = ["docker", "run", "--rm", "--user", f"{__import__('os').getuid()}:{__import__('os').getgid()}",
           "-e", "HOME=/tmp", "-v", f"{Path.cwd()}/work:/w", "-w", "/w",
           "python:3.13-slim", "bash", "-c",
           "pip install -q uv >/dev/null 2>&1; export PATH=/tmp/.local/bin:$PATH; "
           f"uv pip compile --python-version {PY_DOT} --python-platform x86_64-manylinux_2_28 "
           f"--constraint constraints_{PY_VER}.txt --output-file /tmp/t.txt "
           f"requirements_{PY_VER}.txt >/dev/null 2>&1"]
    return subprocess.run(cmd, capture_output=True).returncode == 0


cur = ORIG
names = exceptions_in(ORIG)
print(f"檢驗 {len(names)} 個例外是否必要（每個約 25 秒）...\n")
removed, kept = [], []
for pkg in names:
    trial = drop(cur, pkg)
    if trial == cur:
        print(f"  {pkg:<22} 無法解析該條目，保留")
        kept.append(pkg); continue
    if resolves(trial):
        print(f"  {pkg:<22} 非必要 → 移除")
        cur = trial
        removed.append(pkg)
    else:
        print(f"  {pkg:<22} 必要（移除後無解）")
        kept.append(pkg)

MC.write_text(cur)
subprocess.run([sys.executable, "work/make_constraints.py", PY_VER] + EXTRA, capture_output=True)
print(f"\n必要例外 {len(kept)} 個：{kept}")
print(f"已移除 {len(removed)} 個：{removed}")
