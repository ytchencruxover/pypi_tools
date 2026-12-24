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

## 目錄

```
bootstrap.sh          安裝工具相依到 .tools/
tools/                所有工具
docs/
  RUNBOOK.md          依執行順序的步驟書（含驗收條件與常見失敗）
  FLOW.md             各階段的輸入／輸出／工具對照
  ARCHITECTURE.md     索引結構、nginx 設定、下載器的修補紀錄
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
