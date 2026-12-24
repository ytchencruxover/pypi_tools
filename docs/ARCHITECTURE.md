# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a local PyPI server implementation that allows hosting Python packages locally using nginx. The server provides a PyPI-compatible interface for installing packages with pip. Bundle 製作工具在 `parallel/` 目錄。

本交付包的 `pypi_modules/simple/` 已含 586 個套件 / 1978 個檔（約 15 GB），
支援 **Python 3.13 / 3.14 / 3.15**，每個套件取最新三個版本。
並非由 `parallel/` 的工具產生 —— 見該目錄 `packages.txt` 的說明與 `README.md`。

交付形式是**單一 Docker image**（`pypi-server:offline`，15.5 GB）：
索引、apt 鏡像、文件全部烤進 image，不是 bind-mount。
`Dockerfile` 在根目錄，`docker save` 出來的檔案就是完整交付物。

image 提供三個路徑：`/simple/`（PEP 503 索引）、`/apt/`（Debian flat repo）、
`/docs/`（INSTALL.md 與各版 lock、驗證紀錄）。

## Commands

### PyPI Server Operations
```bash
# 起伺服器（port 8081）。必須指定 nginx —— 否則 test-env 也會被啟動
docker compose up -d nginx

# 停止
docker compose down

# 重建 image（峰值約 30 GB：image 15.5 + BuildKit cache 15.5，建完要 prune）
docker compose build && docker builder prune -af

# 不起服務查看 image 內容
docker run --rm pypi-server:offline manifest

# 進驗證容器（掛 internal 網路，連不到外網；pip 與 apt 已指向伺服器）
docker compose run --rm test-env
PY_VER=3.15 docker compose run --rm test-env     # 切 Python 版本

# 從本機安裝
# 同 compose 網路的容器用 port 80（8081 是主機端映射，容器網路內無效）
pip3 install --index-url http://nginx:80/simple --trusted-host nginx <package_name>
# 從主機或區網其他機器才用 8081
pip3 install --index-url http://<host>:8081/simple --trusted-host <host> <package_name>
```

**`jupyter` service 已移除**（原本在 8787）。現在的 service 只有 `nginx` 與 `test-env`。

**service 名刻意保留 `nginx`**，container 名是 `pypi-srv`，兩個網路都設了
`nginx` 與 `pypi-srv` 別名 —— 舊的 `http://nginx:80/simple` 與新的
`http://pypi-srv/simple` 都能解析，既有腳本不必改。

**`test-env` 的設定寫在 `entrypoint` 而不是 `command`** ——
`docker compose run` 帶指令時會覆蓋 `command`，寫在那裡的設定就不會執行
（實測踩過：`git: command not found`、pip 找不到套件）。

### Parallel Downloader (Recommended)
```bash
# Navigate to parallel directory
cd parallel/

# Docker method (recommended)
./run_docker.sh start          # Build and start container
./run_docker.sh python         # Generate download list from packages.txt
./run_docker.sh download 4     # Download with 4 parallel jobs
./run_docker.sh shell          # Interactive shell access
./run_docker.sh stop           # Stop container

# Direct execution method
python3 generate_download.py   # Generate download.txt from packages.txt
./parallel_download.sh download.txt 8  # Download with 8 parallel jobs
./parallel_download.sh fail.txt        # Retry failed downloads
```

## Architecture

### Core Components
- **nginx server**（`Dockerfile` 建出的 `pypi-server:offline`）：
  索引烤進 image，用 `alias` 對應三個路徑而非把目錄掛成 web root
  （`/simple/` → `/srv/pypi/simple/`、`/apt/` → `/srv/apt/`、`/docs/` → `/srv/docs/`）。
  主機端 port 8081。
- **system-deps/**：8 個套件 import 時需要的系統 `.so`，打包成 80 個 `.deb`（72 MB，
  含完整遞移依賴）＋ `dpkg-scanpackages` 產生的 apt 索引，供隔離環境離線補齊。
- **parallel/ directory**: Advanced parallel downloader system with intelligent package selection

### Parallel Downloader System
The `parallel/` directory contains a sophisticated package downloading system:

#### Key Files
- **packages.txt**: CSV input defining packages, versions, and Python compatibility
- **generate_download.py**: Fetches PyPI metadata and generates optimized download lists
- **parallel_download.sh**: Parallel downloader with xargs, MD5 verification, and failure recovery
- **run_docker.sh**: Docker wrapper for containerized execution

#### Package Selection Intelligence
1. **Wheel Priority**: manylinux > musllinux > py3-none-any > tar.gz / zip
   - **abi3 wheel 的 python tag 是「最低」支援版本**（`cp38-abi3` 在 3.13 可用），
     不是唯一支援版本。原始版本把它當精確比對，導致 `cryptography`、`opencv-python`、
     `psutil`、`tornado`、`PyQt5` 等 10 個套件誤退到 sdist（而那些 sdist 需要
     Rust / CMake / Qt 工具鏈）。已修補。
   - **`py2-none-any` 不可用於 Python 3**。原始版本因「非 cp 開頭即放行」而選到
     `backports.os`、`google-pasta` 的 py2 檔案。已修補。
   - **abi3 同一套件可能提供多個起始版本**（`cryptography 50.0.2` 同時有
     `cp39-abi3` 與 `cp311-abi3`）。依 python tag 分組會把兩個都留下，
     但 pip 只會用較高的那一個 —— 已改為只保留不超過目標上限的最高起始版本。
2. **Platform Filtering**: x86_64 Linux only，且 **glibc 需求不高於 `GLIBC_FLOOR`**
   （預設 `(2, 28)`）。平台 tag 內含 glibc 版本，高於目標的 wheel 裝得上但執行時
   會出現 `GLIBC_2.xx not found`。本實作解析版本號做數值比較，
   因此自動涵蓋 `manylinux_2_24` / `manylinux_2_27` 等所有中間值 ——
   這點優於 `pip download --platform`（後者是精確字串比對，需列出全部 28 個變體）。
   - **排除 free-threaded ABI**（`cp3XXt`）。它與標準 CPython ABI 不相容，
     但 python tag 相同（都是 `cp3XX`），只比對 python tag 會多收一份同樣大小的
     檔案（`torch` 的 `cp314t` 是 514MB）。
3. **Python Version Mapping**: 312 = Python 3.12, 313 = Python 3.13
4. **Version Logic**: 
   - `download_version`: Download N latest versions
   - `mini_version`: Download versions >= specified version
   - `mini_version` 支援 `==x.y.z` 前綴做精確釘版（本 repo 新增）。
     原始格式無法表達精確版本 —— 用 `>=` 表達釘版清單實測會抓到 9.8 倍的檔案量。
5. **Wheel Parsing**: Regex extraction of name, version, python tag, platform from filenames

### Package Storage Structure
- Basic: `pypi_modules/simple/<normalized_name>/`
- Parallel: `parallel/simple/<normalized_name>/`

**目錄名必須依 PEP 503 正規化**（小寫、`[-_.]+` 併為單一 `-`），否則 pip 會 404 ——
pip 只會請求正規化後的路徑（`scikit_learn` → `/simple/scikit-learn/`）。
`generate_download.py` 已修補此問題（`normalize_name()`）。

**注意**：`Dockerfile` 把 `pypi_modules/simple/` **COPY 進 image**（不是 bind-mount），
而 `parallel/` 的下載器寫到 `parallel/simple/` —— 兩個目錄互不相連，
下載器的產出不會進 image。要納入必須先搬到 `pypi_modules/simple/` 再重建 image。

增量併入用 `work/merge_index.py`（不要用 `parallel/make_index.py` ——
它會 `rmtree` 重建整棵樹，15 GB 的索引不該為了加幾個檔整個重排）。
併入後務必跑 `work/check_requires_python.py` 掃一次 `Requires-Python`。

### Docker Integration
The parallel system runs in `python:3.13.5-alpine3.22` with volume mounts:
- Host `parallel/` → Container `/app` (bidirectional sync)
- Host `parallel/simple/` → Container `/output/simple` (downloads persist)

**⚠ 這個 image 是 Alpine（musl libc），不是 glibc。**
它只適合跑本工具 —— 因為本工具自己解析檔名判斷平台，不依賴 pip 的 tag 判斷。
若改用 `pip download` 取檔，**必須換成 glibc 的 image**（如 `python:3.13-slim`），
否則 pip 只會接受 `musllinux` 的 wheel，一個 manylinux 都抓不到。

下載目標可用環境變數 `OUTPUT_ROOT` 指定（預設 `/output/simple`）。
要直接寫進 nginx 服務的目錄：`OUTPUT_ROOT=/app/../pypi_modules/simple`。

### 相依解析的缺口與補法

`generate_download.py` **不做相依解析** —— 只抓 `packages.txt` 列出的套件。
實測：6 個直接相依的清單展開後是 18 個套件（12 個是遞移相依）；
543 個套件的清單展開後是 586 個。手動維護必然漏。

正確分工：

| 階段 | 工具 | 理由 |
|---|---|---|
| 相依解析 | `uv pip compile` | 正確處理 glibc / extra 傳遞啟用 / marker / abi3；pip 在 500+ 套件會 `resolution-too-deep` |
| 轉換 | `parallel/lock_to_packages.py` | lock 檔 → packages.txt（精確釘版） |
| 取檔 | `generate_download.py` + `parallel_download.sh` | 已修補平台判斷 |
| 產生索引 | `parallel/make_index.py` | 靜態 `index.html`，支援 `file://` 離線安裝與 sha256 驗證 |

完整流程：

```bash
# 1. 解析（在與目標相同的 Python 容器內，或用 uv 的 --python-version）
uv pip compile --python-version 3.13 --python-platform x86_64-manylinux_2_28 \
    -o requirements.lock.txt requirements.in

# 2. 轉成 packages.txt
python3 parallel/lock_to_packages.py requirements.lock.txt 313 parallel/packages.txt

# 3. 取檔
cd parallel && OUTPUT_ROOT=/out/simple python3 generate_download.py
./parallel_download.sh download.txt 8

# 4. 產生靜態索引
python3 make_index.py <simple 目錄>
```

## 用 parallel/ 重建索引的完整流程

原 repo 的 `parallel/` 只做「抓檔」，要產出可直接 mount 的索引還差四件事。
本節記錄完整流程與每一步的坑。

```
lock → packages.txt → download.txt → 下載 → index.html → zip → mount
       (1)            (2)            (3)     (4)         (5)   (6)
```

### 需要但原 repo 沒有的檔案

| 檔案 | 原 repo | 用途 |
|---|---|---|
| `parallel/lock_to_packages.py` | **無** | lock → packages.txt（精確釘版，支援 `==x.y.z`） |
| `parallel/make_index.py` | **無** | 產生 PEP 503 的靜態 `index.html` |

兩者都在交付包的 `parallel/` 下。要在別處跑這流程必須一併帶過去。

### (2) download.txt 可以跳過重新產生

`work/gen_download_txt.py` 已依既有索引產好四份，格式與
`parallel_download.sh` 相容（`目標目錄,URL,MD5`）：

```
work/download_all.txt     1978 筆   全量（586 套件 × 最新三版）
work/download_py313.txt    582 筆   與 py313 lock 一致
work/download_py314.txt    579 筆   與 py314 lock 一致
work/download_py315.txt    557 筆   與 py315 lock 一致
```

檔案清單以索引實際內容為準，URL 與 MD5 向 PyPI JSON API 查，
目錄名做 PEP 503 正規化。

**各版切分要用 `packaging.tags` 而非比對版本號** —— 同一版本可能同時有
`cp313` / `cp314` / `cp315` 三個 wheel，只比版本號會全收（實測 py313 多收 154 筆）。

### (3) 下載：掛載路徑與檔案擁有者

`download.txt` 第一欄是**容器內**路徑 `/output/simple/<套件>`，所以：

```bash
# 正確：檔案落在 $DEST/simple/<套件>/
docker run --rm -v "$PWD:/app" -v "$DEST/simple:/output/simple" -w /app   pypi-dl ./parallel_download.sh download_py315.txt 8
```

掛成 `-v "$DEST:/output/simple"` 會少掉 `simple/` 那層，
之後 mount 進 nginx 時 URL 變 `/<套件>/` 而不是 `/simple/<套件>/`，pip 找不到。

**產出的檔案屬於 root**（Alpine 容器以 root 寫入），一般使用者刪不掉：

```bash
# 清理要用容器
docker run --rm -v "$DEST:/t" alpine sh -c 'rm -rf /t/simple'
# 或改擁有者
docker run --rm -v "$DEST:/t" alpine sh -c "chown -R $(id -u):$(id -g) /t"
```

### (4) index.html：看存取方式決定是否必要

實測（同一份目錄，0 個 `index.html`）：

| 方式 | 結果 |
|---|---|
| nginx + `autoindex on` | ✓ 裝得起來（nginx 即時產生列表 HTML） |
| `file://` 直接指目錄 | ✗ **找不到套件** |
| `file://` + `index.html` | ✓ 裝得起來 |

走 HTTP 時 `autoindex` 就夠；但 `file://` 沒有伺服器產生列表，必須有實體
`index.html`。另外 `index.html` 的連結帶 `#sha256=`，pip 會順便驗證檔案完整性。

```bash
python3 parallel/make_index.py "$DEST/simple"
```

### (5) zip：最上層必須是 `simple/`

```bash
cd "$DEST" && zip -0 -qr pypi_modules.zip simple/
```

- 在 `simple/` **裡面**打包會少一層，解開後 mount 路徑就錯了
- 用 `-0` 不壓縮 —— wheel 本身已是壓縮格式，實測壓縮率 99.8%，壓了等於沒壓

### (6) mount

```yaml
volumes:
  - ./nginx.conf:/etc/nginx/conf.d/default.conf
  - ./pypi_modules:/usr/share/nginx/html     # 解開後的 simple/ 在這底下
```

### 這個流程不做相依解析

`generate_download.py` 只抓 `packages.txt` 列出的套件。手寫幾個套件就只抓幾個，
安裝時才會發現缺相依（實測：只抓 20 個套件時 `pip install aiohttp` 失敗於
`No matching distribution found for attrs`）。

`work/download_py31X.txt` 沒有這問題 —— 它們從 lock 產生，而 lock 是
`uv pip compile` 解析出的**完整相依閉包**。

## Development Notes

### Working with packages.txt
CSV format: `package_name,mini_version,download_version,min_python_version,max_python_version`
- Python versions use 3-digit format (312 = Python 3.12)
- Empty fields are valid (use commas as placeholders)
- Changes are immediately available in running Docker containers

### Failure Recovery
- Failed downloads automatically logged to `fail.txt`
- Retry with: `./parallel_download.sh fail.txt`
  （原始版本此流程是壞的：第 123 行無條件 `rm -f fail.txt`，會在第 134 行讀取前
   刪掉輸入檔並用垃圾覆寫原始失敗清單。本 repo 已修補。）
- MD5 verification prevents corrupted downloads
- Existing files with correct checksums are skipped

### Package Selection Examples
- `SQLAlchemy,,3,312,313`: Latest 3 versions for Python 3.12-3.13
- `greenlet,3.0.0,,312,313`: All versions >= 3.0.0 for Python 3.12-3.13
- `tensorflow-cpu,2.18.1,,312,312`: Versions >= 2.18.1 for Python 3.12 only