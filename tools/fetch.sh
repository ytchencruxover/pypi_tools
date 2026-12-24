#!/bin/sh
# 在「有網路」的機器上重抓 .deb 依賴閉包，給隔離環境用。
# 目標發行版必須與部署用的 base image 一致（Debian 版號 + 架構都要對）。
#
#   ./fetch.sh                      # 預設 python:3.13-slim (Debian 13 trixie)
#   ./fetch.sh python:3.12-slim     # 其他 base image
#   ./fetch.sh ubuntu:22.04         # 非 slim / 其他發行版
#
# 注意 libglib2.0-0 在 Debian 13 / Ubuntu 24.04+ 改名 libglib2.0-0t64，
# 本腳本兩個名字都試，由 apt 自己挑存在的那個。
set -e
IMAGE="${1:-python:3.13-slim}"
OUT="${2:-./debs-$(echo "$IMAGE" | tr ':/' '--')}"
mkdir -p "$OUT"
OUT_ABS=$(cd "$OUT" && pwd)

docker run --rm -v "$OUT_ABS:/out" "$IMAGE" sh -c '
set -e
apt-get update -qq
GLIB=libglib2.0-0t64
apt-cache show "$GLIB" >/dev/null 2>&1 || GLIB=libglib2.0-0
# --download-only 會連遞移依賴一起抓齊，這是離線安裝能成功的關鍵
apt-get install -y --no-install-recommends --download-only \
  -o Dir::Cache::archives=/out \
  libgomp1 "$GLIB" libgl1 libxcb1 libsm6 libxext6 libxrender1 unixodbc git -qq
rm -rf /out/partial /out/lock
chmod 644 /out/*.deb
'
echo "抓到 $(ls "$OUT_ABS"/*.deb | wc -l) 個 .deb，共 $(du -sh "$OUT_ABS" | cut -f1)，放在 $OUT"
(cd "$OUT_ABS" && ls *.deb | sort) > "$OUT_ABS/../$(basename "$OUT").list"
