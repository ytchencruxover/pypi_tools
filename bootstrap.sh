#!/bin/sh
# 安裝工具相依到 .tools/
#
# 為什麼不裝在 /tmp：實測 /tmp 會被系統清掉，
# 導致 solve.py 找不到 uv，每次重開機都要重裝。
set -e
cd "$(dirname "$0")"
mkdir -p .tools

echo "安裝 uv …"
curl -fsSL https://astral.sh/uv/install.sh | UV_INSTALL_DIR="$PWD/.tools/bin" sh >/dev/null 2>&1
"$PWD/.tools/bin/uv" --version

echo "安裝 packaging …"
python3 -m pip install --quiet --target "$PWD/.tools/py" packaging
python3 -c "import sys;sys.path.insert(0,'$PWD/.tools/py');import packaging;print('packaging', packaging.__version__)"

echo
echo "完成。工具會自動尋找 .tools/，不需設 PYTHONPATH。"
echo "下一步：讀 docs/RUNBOOK.md"
