#!/usr/bin/env python3
"""把 docker save 的輸出直接串流上傳到 Azure Blob，不在本機落地 tar。

為什麼需要：image 15.5 GB，本機只有 19 GB 可用。
先 docker save 成檔案再上傳需要 15.5 GB 落地空間，實測在剩 497 MB 時瀕臨失敗。
改用 Block Blob 的分塊上傳（Put Block / Put Block List），
一邊讀 docker save 的 stdout、一邊送出，峰值只佔一個 block 的記憶體。

單次 PUT 上限 5 GiB，所以 15.5 GB 必須分塊；block 數上限 50000，
用 64 MiB 的 block → 約 248 塊，遠在限制內。
sha256 同時邊算邊更新，省一次完整讀取。
"""
import os
import base64, hashlib, os, subprocess, sys, time
import urllib.request as U
import urllib.error

# 不要把帳號、容器、SAS 寫死在程式裡 —— 用環境變數或參數。
# SAS 是帶簽章的憑證，放檔案裡並確保該檔不進版控。
ACCOUNT = os.environ.get("AZURE_STORAGE_ACCOUNT", "")
CONTAINER = os.environ.get("AZURE_STORAGE_CONTAINER", "")
SAS_FILE = os.environ.get("AZURE_SAS_FILE", "")
BLOCK = 64 * 1024 * 1024
RETRY = 4

blob = sys.argv[1]                      # 例：bundle/pypi-server-offline_20261208_KGI.tar
cmd = sys.argv[2:] or ["docker", "save", "pypi-server:offline"]

if not (ACCOUNT and CONTAINER and SAS_FILE):
    sys.exit("請設定 AZURE_STORAGE_ACCOUNT / AZURE_STORAGE_CONTAINER / AZURE_SAS_FILE")
sas = open(SAS_FILE).readline().strip().lstrip("?")
sv = dict(kv.split("=", 1) for kv in sas.split("&") if "=" in kv).get("sv", "2022-11-02")
base = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/{blob}"

def req(url, data=None, method="PUT", headers=None):
    r = U.Request(url, data=data, method=method)
    r.add_header("x-ms-version", sv)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    return U.urlopen(r, timeout=900)

def put_block(bid, data):
    url = f"{base}?comp=block&blockid={base64.b64encode(bid.encode()).decode()}&{sas}"
    for attempt in range(1, RETRY + 1):
        try:
            with req(url, data=data, headers={"Content-Length": str(len(data))}) as r:
                if r.status in (201, 200):
                    return
                raise IOError(f"HTTP {r.status}")
        except Exception as e:
            if attempt == RETRY:
                raise
            # 指數退避：網路抖動或節流時不要立刻重打
            time.sleep(2 ** attempt)
            print(f"    block {bid} 第 {attempt} 次失敗（{type(e).__name__}），重試", flush=True)

p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
h = hashlib.sha256()
ids, total, t0 = [], 0, time.time()
try:
    n = 0
    while True:
        buf = bytearray()
        # stdout 一次 read 不保證給滿，要湊到 BLOCK 才送（除最後一塊）
        while len(buf) < BLOCK:
            chunk = p.stdout.read(BLOCK - len(buf))
            if not chunk:
                break
            buf += chunk
        if not buf:
            break
        bid = f"blk-{n:06d}"
        put_block(bid, bytes(buf))
        h.update(buf)
        ids.append(bid)
        total += len(buf)
        n += 1
        if n % 10 == 0:
            el = time.time() - t0
            print(f"  {total/2**30:6.2f} GB  {n} blocks  {total/2**20/el:6.1f} MB/s", flush=True)
    rc = p.wait()
    err = p.stderr.read().decode("utf-8", "replace")[:500]
    if rc != 0:
        raise SystemExit(f"docker save 失敗 rc={rc}: {err}")

    # Put Block List：沒有這一步，先前送上去的 block 不會組成 blob
    body = ("<?xml version='1.0' encoding='utf-8'?><BlockList>"
            + "".join(f"<Latest>{base64.b64encode(i.encode()).decode()}</Latest>" for i in ids)
            + "</BlockList>").encode()
    with req(f"{base}?comp=blocklist&{sas}", data=body,
             headers={"Content-Type": "application/xml",
                      "x-ms-blob-content-type": "application/x-tar"}) as r:
        print(f"  Put Block List → HTTP {r.status}")
except urllib.error.HTTPError as e:
    raise SystemExit(f"HTTP {e.code}: {e.read().decode('utf-8','replace')[:300]}")

el = time.time() - t0
print(f"\n  完成：{total} bytes（{total/2**30:.2f} GB），{len(ids)} blocks，"
      f"{el:.0f} 秒，平均 {total/2**20/el:.1f} MB/s")
print(f"  sha256 = {h.hexdigest()}")
open("/tmp/upload_sha256.txt", "w").write(f"{h.hexdigest()}  {os.path.basename(blob)}\n")
open("/tmp/upload_size.txt", "w").write(str(total))
