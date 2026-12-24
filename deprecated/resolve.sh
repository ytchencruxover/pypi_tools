#!/bin/bash
# 在與目標相同的 Python 容器內做相依解析（--dry-run，不安裝）。
# wheel 的 ABI/平台 tag 綁 Python 版本，必須在目標環境內解析才會選到正確檔案。
#
# 完整輸出留在 work/resolve_<KEY>.log —— 解析一輪要數分鐘，
# 診斷時不該為了看錯誤訊息而重跑。
set -u
PY=$1          # 3.13 / 3.14
KEY=$2         # 313 / 314
cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker run --rm --name "resolve-$KEY" --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/work:/w" -w /w python:$PY-slim bash -c "
    # --only-binary：窗口是 wheel 的套件禁止編譯 sdist，避免 pip 對
    # 「窗口內無相容 wheel 的中間版本」去嘗試建置而失敗
    pip install --dry-run --ignore-installed \
        --only-binary=\"\$(cat only_binary_$KEY.txt)\" \
        -c constraints_$KEY.txt --report report_$KEY.json \
        -r requirements_$KEY.txt > resolve_$KEY.log 2>&1
    echo \"pip exit=\$?\"
  "
echo "--- 結果 ---"
if [ -f "work/report_$KEY.json" ]; then
  echo "report_$KEY.json 已產生 ($(wc -c < "work/report_$KEY.json") bytes)"
else
  echo "未產生 report，錯誤摘要："
  grep -E "^(ERROR|The conflict is caused|  )" "work/resolve_$KEY.log" 2>/dev/null \
    | grep -vE "^  (Downloading|Using cached|Obtaining)" | tail -25
fi
