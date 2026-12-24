# pypi-bundle-toolkit

從一張套件清單產出可離線部署的 PyPI 索引。
支援多個 Python 版本、集合運算（聯集／差集）、版本升降級，以及索引的引用計數與 GC。

為隔離環境（無外網）的部署而做：製作階段需要網路，部署階段完全不需要。

---

## 快速開始

```bash
./bootstrap.sh                                   # 安裝 uv 與 packaging 到 .tools/

tools/pkgset.py init myset --from <套件清單>      # 1. 建立套件組
tools/solve.py 315 --set myset --fix             # 2. 解析相依（含解後驗證）
tools/verify.py 315 --index <索引> --lock lock_myset_315.txt   # 6. 離線安裝驗證
```

完整步驟與每步的注意事項見 **[docs/RUNBOOK.md](docs/RUNBOOK.md)**。

---

## 當作 agent 的 skill 用

`skills/` 下有兩個可直接給 AI agent 用的 skill：

| Skill | 用途 |
|---|---|
| `pypi-bundle` | 從套件清單建立離線索引（8 步，標明可選） |
| `pypi-bundle-change` | 升降版、聯集／差集、lockdiff、索引 GC |

安裝（Claude Code）：

```bash
cp -r skills/pypi-bundle skills/pypi-bundle-change ~/.claude/skills/
```

專案層級則放到專案的 `.claude/skills/`。

兩個分開是因為單一 skill 載入 400 行會佔掉不少 context，
而多數時候只需要其中一段。描述裡互相指向，agent 會挑對的那個。

每一步都有**明確的驗收條件**（「兩個數字都要是 0」而不是「跑完就好」），
以及**已知可接受的失敗**（`pyreadline3`、3.14 的 `keras`），
避免把正常現象當成錯誤。

---

## 哪些步驟是必要的

完整流程有 8 步，但**最小可行路徑只有 5 步**：

```bash
tools/pkgset.py init myset --from <清單>          # 1  建套件組
tools/solve.py 315 --set myset --fix              # 2  解析（含解後驗證）
# 3+4  下載（download.txt + 平行下載，或直接 pip download）
tools/make_index.py <索引>                        # 5  產生 index.html
tools/verify.py 315 --index <索引> --lock <lock>  # 6  安裝與 import 驗證
```

### 可選步驟與跳過的代價

| 步驟 | 可跳過的情況 | 代價 |
|---|---|---|
| 1 建套件組 | 已有 lock，只想重新下載 | 失去意圖追溯，重解時會漂移 |
| 2 解析 | 已有 lock | — |
| 3 產生 `download.txt` | 套件少，直接 `pip download -r lock.txt` | 失去 MD5 驗證與平行下載 |
| **5 產生 `index.html`** | **只用 nginx + `autoindex on`** | **`file://` 完全不能用**（實測） |
| 7 打包 zip | 直接 `rsync` 整個目錄 | — |
| 8 部署驗證 | 信任步驟 6 | 沒驗到 nginx 的路徑與 port 設定 |

**步驟 6 不建議跳過。** 它是唯一能抓到「宣告相容但執行時壞掉」的關卡 ——
`pip check` 乾淨只代表版本範圍互相滿足。

### 看起來重複但不能省的

| | 差別 |
|---|---|
| `solve.py` 的 postcheck<br>vs `check_requires_python.py` | **兩階段**：前者讀 PyPI JSON 的欄位（解析時），後者讀 wheel 本體的 METADATA（下載後）。實測兩者會不一致 |
| `make_index.py`<br>vs `merge_index.py` | 全量重建 vs 增量併入。15 GB 的索引不該為了加幾個檔整個重排 |

### 舊窗口管線現在是可選的

`make_constraints.py` / `static_solve.py` / `minimize_exceptions.py`
只在要套用**專案特有的排除表與政策例外**時才需要（它們內含硬編的
`EXCLUDE_WINDOWS`、`POLICY_EXCEPTIONS`、`PIN_EXACT` 表）。

一般情況 `solve.py --set` 會對缺窗口的套件自動向 PyPI 取最新三版，
不需要這三支。

---

## 需要的檔案

### 必要：套件清單（你要提供的唯一輸入）

一張列出「要裝哪些套件」的清單。三種格式都吃：

```
# A. tab 分隔（可帶版本，標頭會自動跳過）
Package                       	Version
numpy	2.4.6
pandas	3.1.1

# B. 一行一個套件名
numpy
pandas

# C. lock 格式（加 --keep-pins 保留版本）
numpy==2.4.6
pandas==3.1.1
```

```bash
tools/pkgset.py init myset --from <清單檔> --desc "說明"
```

產出 `sets/myset/packages.txt`（意圖）與 `meta.json`（來源、sha256）。

### 選用：版本窗口約束

```
# constraints_<ver>.txt —— 每行一個套件的允許區間
numpy>=2.4.4,<=2.5.5
sympy==1.14.0            # 精確釘版也可以
```

**沒有也能跑** —— `solve.py` 會對缺窗口的套件向 PyPI 取最新三版。
有既有窗口時用 `--constraints <檔>` 指定。

`examples/py315/constraints_315.txt` 是可直接參考的實例。

### 選用：系統 library 的 .deb

有 8 個套件 `import` 時會 dlopen 系統 `.so`，**pip 裝得起來但 import 失敗**
（`lightgbm` → `libgomp`、`pyodbc` → `libodbc`、`opencv`/`qtpy` → `libGL`+`libglib`、
`gitpython` → `git`）。

```bash
tools/fetch.sh python:3.13-slim ./debs      # 在有網路的機器抓（約 80 個 .deb / 72 MB）
export PYPI_BUNDLE_DEBS=$PWD/debs           # verify.py 會自動 dpkg -i
```

不提供的話 `verify.py` 會警告，且那 8 個套件的 import 測試會失敗。

### 產出的檔案

| 檔案 | 由誰產生 | 內容 |
|---|---|---|
| `sets/<名稱>/packages.txt` | `pkgset.py init` | 套件組的意圖 |
| `sets/<名稱>/meta.json` | 同上 | 名稱、來源、內容 sha256 |
| `lock_<名稱>_<ver>.txt` | `solve.py` | 解析結果（`pkg==version` 一行一筆） |
| `solve_<名稱>_<ver>_decisions.json` | 同上 | **每次放寬／下壓／移除的理由** |
| `download_<ver>.txt` | `gen_download_txt.py` | 下載清單（`目標,URL,MD5`） |
| `verify_<ver>.json` | `verify.py` | 安裝結果與 import 明細 |
| `lockdiff_*.json` | `lockdiff.py` | 兩份 lock 的差異 |
| `refcount_*.json` | `refcount.py` | 索引引用計數與孤兒清單 |

`decisions.json` **要留存** —— 它是日後回答「為什麼這個套件不在清單裡」的唯一依據。

### 環境變數

| 變數 | 用途 | 預設 |
|---|---|---|
| `PYPI_BUNDLE_ROOT` | 專案根（`sets/`、`lock_*.txt` 的位置） | 自動偵測 |
| `PYPI_BUNDLE_DEBS` | 系統 library 的 `.deb` 目錄 | `<根>/system-deps/debs-debian13` |
| `PYPI_INDEX` | 索引目錄（部分支援工具用） | `simple` |
| `PYPI_LOCK` | lock 檔（部分支援工具用） | `requirements.lock.txt` |
| `AZURE_STORAGE_ACCOUNT`<br>`AZURE_STORAGE_CONTAINER`<br>`AZURE_SAS_FILE` | Blob 串流上傳／下載 | 無，未設會報錯 |

SAS 是帶簽章的憑證 —— 放在檔案裡，並確保該檔**不進版控**。

---

## 目錄

```
bootstrap.sh          安裝工具相依到 .tools/
tools/                所有工具
docs/
  RUNBOOK.md          依執行順序的步驟書（含驗收條件與常見失敗）
  FLOW.md             各階段的輸入／輸出／工具對照
  ARCHITECTURE.md     索引結構、nginx 設定、下載器的修補紀錄
skills/               可給 AI agent 用的 skill（pypi-bundle / pypi-bundle-change）
examples/             一個完整版本（Python 3.15）的產物範例
deprecated/           已淘汰的腳本與淘汰原因（不要使用）
```

工具會自動尋找專案根（`sets/`、`constraints_*.txt`、`lock_*.txt` 放這裡）。
工具在 `tools/` 子目錄時會往上一層；可用 `PYPI_BUNDLE_ROOT` 覆寫。

---

## 工具

### 主要流程

| 工具 | 用途 |
|---|---|
| `pkgset.py` | 套件組：`init` / `list` / `show` / `diff` / `check`<br>集合：`union` / `subtract` / `intersect`<br>版本：`pin` / `unpin` |
| `solve.py` | 相依解析 ＋ 內建解後驗證 ＋ `--fix` 自動修正 |
| `verify.py` | 離線安裝 ＋ import 驗證（**獨立於 image**） |
| `lockdiff.py` | 兩份 lock 的差異 ＋ 索引層檔案差異 |
| `refcount.py` | 索引引用計數、孤兒偵測、`--delete` GC |

### 支援

| 工具 | 用途 |
|---|---|
| `gen_download_txt.py` | lock → 下載清單（`目標,URL,MD5`） |
| `merge_index.py` / `make_index.py` | 增量併入 / 全量重建 PEP 503 索引 |
| `import_test.py` | 逐模組獨立子程序的 import 測試 |
| `check_requires_python.py` | 獨立的 `Requires-Python` 掃描 |
| `reverse_deps.py` | 反向依賴圖 |
| `make_constraints.py` / `static_solve.py` / `minimize_exceptions.py` | 版本窗口計算 |
| `fetch.sh` / `check.sh` / `install.sh` | 系統 library 的 `.deb`（離線補齊） |
| `stream_upload_blob.py` / `stream_load_blob.py` | Azure Blob 串流上傳／下載（不落地） |

---

## 集合操作與版本調整

```bash
tools/pkgset.py union A B --out C [--prefer newer] [--allow-clash]
tools/pkgset.py subtract A B --out C [--hard]
tools/pkgset.py intersect A B --out C
tools/pkgset.py pin A numpy==2.5.5 --out B      # 升版／降版（同一指令）
tools/pkgset.py unpin A numpy --out B
```

**任何集合操作後都要重解** —— 不能直接合併兩份 lock。
解析是全域的，整個閉包裡每個套件只能有一個版本。

### 聯集：釘版衝突不會默默處理

沒給 `--prefer` 就中止：

```
⚠ 釘版衝突 1 筆（策略 --prefer None）：
  pandas  3.1.1 vs 3.0.6 → 3.1.1
釘版衝突未處理。加 --prefer newer|first|last 指定策略
```

「一組排除、另一組要求」也會擋下，要 `--allow-clash` 確認（排除勝出）。

### 差集：兩種語意不同，不要混用

實測（`viz` = numpy/pandas/scipy/matplotlib/seaborn/plotly，`ml` = torch/torchvision/transformers/numpy）：

```bash
tools/pkgset.py subtract viz ml --out viz-only          # 預設
tools/pkgset.py subtract viz ml --out viz-hard --hard   # 硬排除
```

| 模式 | 解析後 | 說明 |
|---|---|---|
| 預設 | **16 筆**，`numpy` **仍在** | 只移除頂層需求。`matplotlib`/`pandas`/`scipy` 需要 numpy，所以它以**遞移相依**留下 —— 這是正確的 |
| `--hard` | **3 筆**，只剩 `plotly` `narwhals` `packaging` | 寫成不可滿足的約束。需要 numpy 的套件全部連帶移除 |

`--hard` 的錯誤訊息會指出是誰需要被排除的套件：

```
Because only numpy<=2.6.0rc1 is available and pandas>=3.0.6,<=3.1.1
depends on numpy>=99999, we can conclude that pandas cannot be used
```

**先用預設模式**。只有在「這個套件絕對不能出現」時才用 `--hard`，
並準備好接受連帶移除。

### 升版／降版

兩者是同一個操作，差別只在版本號大小。

```bash
tools/pkgset.py pin base numpy==2.5.5 pandas==3.1.2 --out v2
tools/solve.py 315 --set v2 --fix
tools/lockdiff.py lock_base_315.txt lock_v2_315.txt --index <索引> --explain
```

`lockdiff` 的輸出就是「只要更新的套件組」，含「索引缺哪些檔」。

**升版前一定要先看 lockdiff 的代價。** 實測把 `scikit-learn` 從 1.9.1 升到 1.10.0：

```
sklearn-compat==0.1.6 depends on scikit-learn>=1.2,<1.10
→ 連帶失去 12 個：causal-learn dowhy imbalanced-learn imblearn librosa
   metric-learn mlxtend pyod shap sklearn-compat tslearn …
```

那 12 個**本身不限制上限**，是 `sklearn-compat` 一個套件擋住整串。
同一次測試的保守版（只升 `pandas` + `transformers`）零損失。

---

## 設計要點

### 意圖與結果分開

套件組只記「要裝什麼」，**與 Python 版本無關**。
某個版本解不出來的套件是「結果」，由 `solve.py` 記在 decisions，
**絕不回寫套件組**。

這條規則是從實際錯誤學到的：原本三個版本的輸入清單被逐版改成
515 / 512 / 476 筆，結果手動從 lock 移除的套件因為沒同步回輸入，
重解時又復活。

### 四種操作是同一條管線

聯集、差集、升版、降版都是「改輸入 → 重解 → diff → 套用索引差異」。

**不能從輸入的差集推出輸出的差集** —— 解析是全域的，
動一個套件，resolver 可能連帶改掉不相干套件的版本。
所以每次都要重解，`lockdiff.py` 給出真正的差異。

### 解析保證「宣告相容」，不保證「執行時能用」

`pip check` 乾淨只代表版本範圍互相滿足。
套件可能宣告 `>=1.4.2` 卻在 1.10 上實際壞掉，
所以 `verify.py` 的 import 測試是必要的一步，而且在打包之前做。

---

## 需要注意的外部行為

這些是實測發現、會讓人踩坑的第三方工具行為：

| 現象 | 影響 |
|---|---|
| `uv pip compile --python-version X` **不依 `requires-python` 過濾** | 解出的 lock 可能含宣告排除該版本的套件，uv 回報成功、`pip install` 才失敗。**務必用 `--fix`** |
| wheel 相容性不能用 regex 判斷 | `py3-none`（通用）與 `abi3`（`cpNN` 是**最低**支援版本）都會被漏判。一律用 `packaging.tags` |
| `--no-build` 會排除純 sdist 套件 | 上游只發 sdist 的約 16 個解不出來，但它們是純 Python，目標機器不需 gcc。**解完要手動補回 lock** |
| 下載器容器以 root 寫檔 | 產出的索引一般使用者改不動也刪不掉，後續併入要用容器跑 |
| `docker save` / `load` 都會 stage 整份 archive | 峰值不是「tar + image」，還要再加一份（串流約 29 GB、落地約 44 GB） |
| BuildKit cache 與 image 幾乎 1:1 | build 峰值 ≈ image × 2，**建完要 `docker builder prune -af`** |
| 停止支援新 Python 的套件仍會「解得出來」 | 自動窗口會取到十年前的版本（實測 `gensim` 在 3.15 只到 0.10.1，上游最新 4.4.0）。`solve.py` 會警示，但要人工決定排除或接受 |

完整清單見 `docs/RUNBOOK.md` 各步驟的「注意」段。

---

## 範例

`examples/` 是一個完整版本（Python 3.15）的實際產物：

```
pypi_list.tsv              輸入清單（813 個套件條目）
sets/kgi-base/             套件組（543 個套件的意圖）
py315/
  constraints_315.txt      版本窗口
  requirements.lock.txt    解析結果（557 筆）
  solve_decisions.json     每次放寬／下壓／移除的理由
  manifest.json            完整決策紀錄（含 PyTorch 對齊、硬阻擋清單）
  download_py315.txt       下載清單
  import_result.json       import 驗證明細
  lockdiff_upgrade.json    升版差異範例
  refcount.json            索引引用計數範例
```

該版本的實測結果：

```
557 筆全部安裝成功　pip check 乾淨　import 571/572
唯一失敗：pyreadline3（Windows console 專用，Linux 必定失敗）
容器內無 gcc —— 證明不需要 C 編譯器
```

---

## 空間需求

| 階段 | 需要 |
|---|---|
| 索引（586 套件 × 三個 Python 版本） | 15 GB |
| 單次安裝驗證 | 10～13 GB |
| 打包成 image | 30 GB（image 15 ＋ BuildKit cache 15） |
| `docker load` 還原 | 29 GB（串流）／ 44 GB（tar 落地） |

一次只跑一個驗證，跑完移除容器再跑下一個。
