#!/bin/sh
# 離線安裝 Python 套件所需的系統 library（不需網路、不需 apt-get update）
#
# 為什麼需要這個：
#   8 個 Python 套件載入時會 dlopen 系統 .so，slim 映像把這些剝除了：
#     lightgbm   -> libgomp.so.1          (libgomp1)
#     pyodbc     -> libodbc.so.2          (unixodbc)
#     opencv     -> libxcb.so.1 libGL.so.1 (libxcb1 libgl1)
#     qtpy/qtawesome/superqt
#                -> libgthread-2.0.so.0 libGL.so.1 (libglib2.0-0t64 libgl1)
#     gitpython  -> git 執行檔            (git)
#   這不是「要升級系統」，而是 slim 基底映像本來就沒裝。
#   Ubuntu 22.04 / Debian 完整版通常已內建，先跑 check.sh 確認是否真的需要。
#
# 用法： ./install.sh [debs 目錄]
#   預設 debs-debian13/（對應 python:3.1x-slim 的 Debian 13 trixie / amd64）
#   其他發行版請用 fetch.sh 在有網路的機器上重新抓取。
set -e
DIR="${1:-$(dirname "$0")/debs-debian13}"

[ -d "$DIR" ] || { echo "找不到目錄：$DIR" >&2; exit 1; }
set -- "$DIR"/*.deb
[ -e "$1" ] || { echo "$DIR 裡沒有 .deb" >&2; exit 1; }

echo "從 $DIR 安裝 $# 個 .deb（離線）"
# dpkg -i 一次給全部，讓它自己排解彼此的安裝順序
dpkg -i "$DIR"/*.deb
echo "完成。驗證："
sh "$(dirname "$0")/check.sh"
