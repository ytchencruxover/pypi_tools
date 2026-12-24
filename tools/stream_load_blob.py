#!/usr/bin/env python3
"""從 Azure Blob 邊下載邊餵給 docker load，不在本機落地 tar。

為什麼：tar 14.43 GiB 落地後再 docker load，還要加上 image 層 15.5 GB
與 dockerd 在 /var/lib/docker/tmp 的 staging 約 15 GB，總共超過 45 GB。
串流掉落地那一份，需求降到約 30.5 GB。

同時邊算 sha256，下載完立刻比對，避免「載進去了才發現內容不對」。
"""
import os
import hashlib, os, subprocess, sys, time
import urllib.request as U

# 同 stream_upload_blob.py：不要寫死帳號與 SAS 路徑
ACCOUNT = os.environ.get("AZURE_STORAGE_ACCOUNT", "")
CONTAINER = os.environ.get("AZURE_STORAGE_CONTAINER", "")
SAS_FILE = os.environ.get("AZURE_SAS_FILE", "")
blob = sys.argv[1]
expect = sys.argv[2] if len(sys.argv) > 2 else None

if not (ACCOUNT and CONTAINER and SAS_FILE):
    sys.exit("請設定 AZURE_STORAGE_ACCOUNT / AZURE_STORAGE_CONTAINER / AZURE_SAS_FILE")
sas = open(SAS_FILE).readline().strip().lstrip("?")
url = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/{blob}?{sas}"

r = U.urlopen(url, timeout=900)
size = int(r.headers["Content-Length"])
print(f"  來源 {size} bytes（{size/2**30:.2f} GiB）", flush=True)

p = subprocess.Popen(["docker", "load"], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
h = hashlib.sha256(); got = 0; t0 = time.time(); last = 0
try:
    while True:
        b = r.read(8 << 20)
        if not b:
            break
        h.update(b)
        p.stdin.write(b)
        got += len(b)
        if got - last >= 2 << 30:          # 每 2 GiB 回報一次
            last = got
            el = time.time() - t0
            print(f"  {got/2**30:6.2f} / {size/2**30:.2f} GiB  "
                  f"{got/2**20/el:6.1f} MB/s  可用 "
                  f"{os.statvfs('/').f_bavail*os.statvfs('/').f_frsize/2**30:.1f} GB", flush=True)
    p.stdin.close()
except BrokenPipeError:
    print("  docker load 提前結束（stdin 斷開）", flush=True)

out = p.stdout.read().decode("utf-8", "replace")
rc = p.wait()
el = time.time() - t0
print(f"\n  下載 {got} bytes，{el:.0f} 秒，平均 {got/2**20/el:.1f} MB/s")
print(f"  docker load rc={rc}")
for line in out.strip().splitlines():
    print(f"    {line}")

digest = h.hexdigest()
print(f"  sha256 = {digest}")
if got != size:
    print(f"  ✗ byte 數不符：收到 {got}，應為 {size}"); sys.exit(1)
if expect:
    print("  ✓ sha256 與預期一致" if digest == expect else f"  ✗ sha256 不符，預期 {expect}")
    sys.exit(0 if digest == expect else 1)
