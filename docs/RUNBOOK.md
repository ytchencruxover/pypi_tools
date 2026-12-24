# 離線 PyPI Bundle 製作 Runbook

從一張套件清單產出可離線部署的 PyPI 索引 zip（或 image）。
**依執行順序排列**，每步標明輸入／輸出／驗收條件／常見失敗。

適合當子任務執行：每一步都有明確的完成判準，失敗時不要往下走。

---

## 前置

```bash
cd <專案>/work
```

工具相依裝在 `work/.tools/`（`uv` + `packaging`），**不要裝在 `/tmp`** ——
實測 `/tmp` 會被清掉，導致 `solve.py` 找不到 uv。

缺了就補：
```bash
curl -fsSL https://astral.sh/uv/install.sh | UV_INSTALL_DIR=./.tools/bin sh
python3 -m pip install --target ./.tools/py packaging
```

**先確認磁碟。** 全流程峰值需求：

| 階段 | 需要 |
|---|---|
| 索引（586 套件 × 三版） | 15 GB |
| 單次安裝驗證 | 10～13 GB |
| 打包 image（可選） | 30 GB |

一次只跑一個驗證，跑完移除容器再跑下一個。

---

## 步驟 1　建立套件組

```bash
python3 pkgset.py init <名稱> --from <清單檔> --desc "<說明>"
python3 pkgset.py show <名稱>
```

**輸入**：任何套件清單
  - tab 分隔（`套件名\t版本`，會自動跳過標頭）
  - 一行一個套件名
  - lock 格式（`pkg==版本`，加 `--keep-pins` 保留釘版）

**輸出**：`sets/<名稱>/packages.txt`（意圖）＋ `meta.json`（來源、sha256）

**驗收**：`pkgset.py list` 顯示該組，套件數與來源去重後的筆數一致。

### 注意

**套件組只記「要裝什麼」，與 Python 版本無關。**
解不出來的套件是「結果」，由 solve 記在 decisions，**絕不回寫套件組**。

這條規則是從實際錯誤學到的：原本三版的 `requirements_31X.txt` 被逐版改成
515 / 512 / 476 筆，結果手動從 lock 移除的 `tensorflow-estimator`
因為沒同步回輸入，重解時又復活。

tab 格式的標頭可能帶空白填充（`Package␣␣␣␣\tVersion`），
比對要 `strip()` 後再比 —— 實測精確比對會多收一筆。

---

## 步驟 2　解析相依

```bash
python3 solve.py <313|314|315> --set <名稱> --fix
```

**輸入**：`sets/<名稱>/packages.txt`，可選 `constraints_<ver>.txt`（版本窗口）
**輸出**：`lock_<名稱>_<ver>.txt`、`solve_<名稱>_<ver>_decisions.json`

**驗收**：
```
解出 N 筆 ✓
④ 解後驗證（N 筆）
  Requires-Python 排除 3.X：0
  無可用 wheel 且非純 sdist：0
```
**兩個 0 都要達成才算過。** 非 0 就不要進下一步。

### 注意

**一定要加 `--fix`。**
`uv pip compile --python-version X` 只影響 wheel tag 選擇，
**不依 `requires-python` 過濾**。解出的 lock 可能含有宣告排除該版本的套件，
uv 回報成功、`pip install` 才失敗。實測兩度踩到
（`presidio-analyzer` `<3.14`、`presidio-anonymizer` `<3.15`），一次只抓到一個。
`--fix` 把驗證接回迴圈：發現違規 → 移除 → 重解 → 再驗，最多 5 輪。

**沒有窗口的套件會自動向 PyPI 取最新 3 版。**
`union` 合併進來的新套件常沒窗口。要關掉用 `--no-auto-window`，
改變版數用 `--window N`。

**留意「可用版本遠落後」的警示。** 自動窗口取的是「該 Python 版本**可用的**
最新三版」，但某些套件已停止支援新 Python，可用的最新版可能是十年前的：
```
⚠ 2 個套件的可用版本遠落後於上游最新 —— 該套件可能已停止支援新 Python：
  gensim             可用最新 0.10.1　上游最新 4.4.0
  tensorflow-intel   可用最新 0.0.1　 上游最新 2.18.0
```
出現這個就要決定：在套件組加 `-gensim` 排除，或接受舊版（會寫進 lock）。
**不處理的話會默默裝進 2014 年的版本。**

**`--no-build` 會排除純 sdist 套件。**
上游只發 sdist 的（`jieba` `minisom` `snownlp` `openai-whisper` `apyori`
`docopt` 等約 16 個）解不出來，但它們是**純 Python**，
目標機器不需 gcc 就能建。**解完要手動補回 lock**，
否則最終索引會少這些套件。

**`decisions.json` 要留存。** 它記錄每一次放寬／下壓／移除的理由，
是日後回答「為什麼這個套件不在」的唯一依據。

### 常見失敗

| 訊息 | 處理 |
|---|---|
| `無法判定，中止` | 看印出的 uv 錯誤尾段。通常是新型態的相依衝突，需要人工判斷 |
| `達上限 N 輪仍未解出` | 加 `--max-round`，或檢查是否有互相衝突的釘版 |
| `找不到 uv` | 見前置，裝到 `.tools/bin` |

---

## 步驟 3　產生下載清單〔可選〕

```bash
python3 gen_download_txt.py <既有索引目錄> /output/simple ./
```

**輸入**：lock、既有索引（判斷哪些已經有）
**輸出**：`download_<ver>.txt`（`目標目錄,URL,MD5` 逗號分隔）

**驗收**：筆數與 lock 一致。

### 注意

**各版切分要用 `packaging.tags`，不是比對版本號。**
同一版本可能同時有 cp313 / cp314 / cp315 三個 wheel，
只比版本號會全收 —— 實測 py313 多收 154 筆。

**目錄名必須 PEP 503 正規化**（小寫、`[-_.]+` 併為單一 `-`）。
pip 只請求正規化後的路徑，`SQLAlchemy/` 會 404（實測）。

---

## 步驟 4　取檔

```bash
docker run --rm -v "$PWD:/app" -v "<目標>/simple:/output/simple" -w /app \
  <下載器image> ./parallel_download.sh download_<ver>.txt 8
```

**輸入**：`download_<ver>.txt`
**輸出**：`<目標>/simple/<套件>/<wheel>`

**驗收**：`Successfully downloaded: N/N files`，`fail.txt` 不存在，
無 0 byte 檔（`find <目標> -type f -size 0`）。

### 注意

**掛載路徑要對。** `download.txt` 第一欄是**容器內**路徑 `/output/simple/<套件>`：
```
-v "<目標>/simple:/output/simple"   ✓ 落在 <目標>/simple/<套件>/
-v "<目標>:/output/simple"          ✗ 少掉 simple/ 那層，pip 之後找不到
```

**產出檔案屬於 root**（容器以 root 寫入），一般使用者改不動也刪不掉：
```bash
# 清理
docker run --rm -v "<目標>:/t" alpine sh -c 'rm -rf /t/simple'
# 或改擁有者
docker run --rm -v "<目標>:/t" alpine sh -c "chown -R $(id -u):$(id -g) /t"
```
後續要併入新檔時也要用容器跑 `merge_index.py`，否則 `PermissionError`。

**已存在且 MD5 正確的檔會跳過**，所以補下載是增量的。

---

## 步驟 5　產生索引〔走 file:// 時必要〕

```bash
# 全量重建
python3 ../pypi-server/parallel/make_index.py <目標>/simple
# 增量併入（已有大索引時用這個）
docker run --rm -v "<暫存>:/stage" -v "<目標>/simple:/simple" \
  -v "$PWD/merge_index.py:/merge_index.py:ro" \
  python:3.13-slim python3 /merge_index.py /stage /simple
```

**輸出**：每個套件一個 `index.html` ＋ 根索引

**驗收**：`index.html` 數 = 套件目錄數 + 1，連結帶 `#sha256=`。

### 注意

**`index.html` 是否必要看存取方式**（實測）：

| 方式 | 需要 index.html |
|---|---|
| nginx + `autoindex on` | 否（nginx 即時產生列表） |
| `file://` | **是**，沒有就「找不到套件」 |

建議一律產生 —— 多了 sha256 驗證，且不受 nginx 設定變動影響。

**增量用 `merge_index.py`，不要用 `make_index.py`** ——
後者會 `rmtree` 重建整棵樹，15 GB 的索引不該為了加幾個檔整個重排。

---

## 步驟 6　離線安裝與 import 驗證〔不建議跳過〕

```bash
python3 verify.py <313|314|315> \
  --index <目標>/simple \
  --lock lock_<名稱>_<ver>.txt \
  --out ./verify_out
```

**輸入**：索引、lock、`system-deps/debs-debian13/`
**輸出**：`verify_out/verify_<ver>.json`、`import_<ver>.json`

**驗收**：
```
pip install rc=0
已安裝 N / lock N        （兩數必須相等）
pip check: No broken requirements found.
import 失敗 ≤ 已知清單
```

**已知且可接受的 import 失敗**：
- `pyreadline3` —— Windows console 專用，Linux 必定失敗（三版都有）
- `keras`（僅 3.14）—— 3.14 無 tensorflow，需 `KERAS_BACKEND=torch`

出現其他失敗就是真問題。

### 注意

**必須先補系統 library。** 有 8 個套件 import 時會 dlopen 系統 `.so`，
**pip 裝得起來但 import 失敗**：

| 套件 | 缺少時 | 需要 |
|---|---|---|
| `lightgbm` | `libgomp.so.1` | `libgomp1` |
| `pyodbc` | `libodbc.so.2` | `unixodbc` |
| `opencv-python` | `libxcb.so.1` → `libGL.so.1` | `libxcb1` `libgl1` |
| `qtpy` `qtawesome` `superqt` | `QtBindingsNotFoundError`（真因是 `libgthread`） | `libglib2.0-0t64` `libgl1` |
| `gitpython` | `GIT_PYTHON_REFRESH` | `git` |

`verify.py` 會自動 `dpkg -i`，但找不到 `.deb` 目錄時只會警告。

`qtpy` 那組的錯誤訊息會誤導 —— 它說「找不到 Qt bindings」，
但 `PyQt5` 本身 import 正常，缺的是 glib 與 GL，**不需要 X11 或 DISPLAY**。

**import 必須每個模組獨立子程序。**
`llvmlite`/`numba` 與 `tensorflow`/`torch`/`triton` 各自靜態連結一份 LLVM，
同程序載入會觸發 CommandLine 重複註冊並直接 `exit()`
（`Option 'bitcode-mdindex-threshold' registered more than once!`），
`try/except` 攔不住，整個測試程序會崩潰。`verify.py` 已處理。

**跑之前要刪舊結果檔。** 安裝失敗時舊 JSON 還在，會被誤讀成成功 ——
本流程實測踩過兩次。`verify.py` 已內建。

**這一步在打包之前做。** 失敗就不必白建一次 image（省 30 GB 峰值與數分鐘）。

---

## 步驟 7　打包 zip〔可選〕

```bash
cd <目標> && zip -0 -qr pypi_modules.zip simple/
```

**輸出**：`pypi_modules.zip`

**驗收**：
```bash
unzip -l pypi_modules.zip | awk 'NR==4{print $4}'   # 必須是 simple/
unzip -t pypi_modules.zip                            # No errors detected
```

### 注意

**最上層必須是 `simple/`。**
在 `simple/` 裡面打包會少一層，部署端解開後 mount 進 nginx，
URL 會變成 `/<套件>/` 而不是 `/simple/<套件>/`，pip 找不到。

**用 `-0` 不壓縮。** wheel 本身已是壓縮格式，實測壓縮率 99.8%，
壓了等於沒壓還拖慢。大檔的壓縮檔中斷時也無法續傳。

---

## 步驟 8　部署驗證〔可選〕

```bash
# 解開 + 起 nginx
mkdir -p <部署>/pypi_modules && unzip -q pypi_modules.zip -d <部署>/pypi_modules/
docker run -d --name nginx -p 8081:80 \
  -v "<部署>/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "<部署>/pypi_modules:/usr/share/nginx/html:ro" nginx:1.25.1

# 從隔離網路驗證
docker network create --internal <net>
docker network connect <net> nginx
python3 verify.py <ver> --index http://nginx/simple --lock <lock> --network <net>
```

**驗收**：同步驟 6，另加「容器內解析不到 `pypi.org`」。

### 注意

**port 的常見錯誤**：`8081:80` 是「主機 8081 → 容器 80」。

| 位置 | 用 |
|---|---|
| 主機 / 區網其他機器 | `http://<主機IP>:8081/simple` |
| 同 compose 網路的容器 | `http://<服務名>/simple`（**port 80**） |

容器內用 8081 會 `Connection refused`。

---

## 版本調整流程（升版／降版）

兩者是同一個操作，差別只在版本號大小。

```bash
# 1. 改釘版
python3 pkgset.py pin <基準組> numpy==2.5.5 pandas==3.1.2 --out <新組>

# 2. 重解
python3 solve.py <ver> --set <新組> --fix

# 3. 算差異 —— 這就是「只要更新的套件組」
python3 lockdiff.py lock_<基準>_<ver>.txt lock_<新組>_<ver>.txt \
  --index <索引> --explain --json delta.json

# 4. 補下載 delta.json 裡 need_download 的檔 → 步驟 4、5
# 5. 驗證 → 步驟 6
```

### 注意

**升版可能連帶砍掉一串套件。** 實測把 `scikit-learn` 從 1.9.1 升到 1.10.0：
```
sklearn-compat==0.1.6 depends on scikit-learn>=1.2,<1.10
→ 連帶失去 12 個：causal-learn dowhy imbalanced-learn imblearn librosa
   metric-learn mlxtend pyod shap sklearn-compat tslearn …
```
那 12 個**本身不限制上限**（`imbalanced-learn` 是 `<2,>=1.4.2`），
是 `sklearn-compat` 一個套件擋住整串。

**所以升版前一定要先跑 lockdiff 看代價**，不要直接重建索引。

同一次測試的保守版（只升 `pandas` + `transformers`）：
```
v1 現行  557 筆  import 571/572
v2 激進  532 筆  import 545/546   ← 失去 12 個 ML 套件
v2b 保守 542 筆  import 554/555   ← 零損失
```

**解析保證「宣告相容」，不保證「執行時能用」。**
`pip check` 乾淨只代表版本範圍互相滿足；套件可能宣告 `>=1.4.2`
卻在 1.10 上實際壞掉。import 驗證能抓到載入失敗，
但抓不到「API 被移除但 import 仍成功」的情況。
minor 版升級（如 scikit-learn 1.9→1.10）風險明顯高於 patch 版。

---

## 集合操作

```bash
python3 pkgset.py union A B --out C --prefer newer [--allow-clash]
python3 pkgset.py subtract A B --out C [--hard]
python3 pkgset.py intersect A B --out C
```

### 注意

**聯集的釘版衝突不會默默處理** —— 沒給 `--prefer` 就中止：
```
⚠ 釘版衝突 1 筆：pandas  3.1.1 vs 3.0.6
釘版衝突未處理。加 --prefer newer|first|last 指定策略
```
「一組排除、另一組要求」也會擋下，要 `--allow-clash` 確認（排除勝出）。

**差集有兩種語意，不要混用**：

| | 行為 | 實測 |
|---|---|---|
| 預設 | 只移除頂層需求。B 的套件若同時是 A 的遞移相依，**重解後仍會留在 lock** —— 這是正確的 | `viz - ml` 後 numpy 仍在（16 筆） |
| `--hard` | 寫成不可滿足的約束（`pkg>=99999`）。需要它的套件會**連帶被移除** | 同一組只剩 3 筆 |

`--hard` 的錯誤訊息會指出是誰需要被排除的套件：
```
Because only numpy<=2.6.0rc1 is available and pandas>=3.0.6,<=3.1.1
depends on numpy>=99999, we can conclude that pandas cannot be used
```

**先用預設模式。** 只有在「這個套件絕對不能出現」時才用 `--hard`。

**任何集合操作後都要重解**，不能直接合併兩份 lock ——
解析是全域的，整個閉包裡每個套件只能有一個版本。

---

## 索引清理

```bash
# 先報告
python3 refcount.py --index <索引> \
  --lock <lock1>:313 --lock <lock2>:314 --lock <lock3>:315
# 確認後才刪
python3 refcount.py --index <索引> --lock ... --delete
```

### 注意

**一個檔案「被引用」要同時滿足三個條件**：
1. 該套件出現在某份 lock
2. 該檔案的版本等於 lock 釘的版本
3. 該檔案的 tag 與該 lock 的目標 Python 相容

只比對套件名或版本都不夠 —— 同一版本可能有 cp313/cp314/cp315 三個 wheel，
對 3.15 的 lock 來說另外兩個是孤兒。

**孤兒不一定是浪費。** 實測三版 lock 對 15 GB 索引有 1211 個孤兒（7 GB），
但那是因為索引收「每個套件最新三個版本」而 lock 各釘一版 ——
多出來的版本是**版本選擇餘地**，不是垃圾。

所以 `--delete` 預設關閉。正確用途是**差集或降版之後**清理真正沒人用的檔。

**刪除會同步重寫 `index.html` 並移除空目錄**，實測刪完 pip 仍可正常安裝。

---

## 檢查清單

每個版本跑完後確認：

- [ ] `solve` 的兩個驗證數字都是 0
- [ ] 純 sdist 套件已補回 lock（約 16 個）
- [ ] `download_<ver>.txt` 筆數 = lock 筆數
- [ ] 下載 `N/N files`，無 `fail.txt`，無 0 byte 檔
- [ ] `index.html` 數 = 套件目錄數 + 1，連結帶 `#sha256=`
- [ ] `verify`：`pip rc=0`、已安裝 = lock、`pip check` 乾淨
- [ ] import 失敗只有已知項（`pyreadline3`，3.14 另加 `keras`）
- [ ] zip 最上層是 `simple/`，`unzip -t` 無錯誤
- [ ] `decisions.json` 與 `lockdiff` 結果已留存

---

## 相關文件

| 檔案 | 內容 |
|---|---|
| `work/FLOW.md` | 各階段的輸入／輸出／工具對照，較詳細的坑 |
| `pypi-server/README.md` | 部署端的使用說明、port、驗證紀錄 |
| `pypi-server/CLAUDE.md` | 架構、`parallel/` 工具的修補紀錄 |
| `pypi-server/bundle/INSTALL.md` | 目標機器的前置要求與安裝步驟 |
| `work/deprecated/README.md` | 已淘汰腳本與淘汰原因 |
