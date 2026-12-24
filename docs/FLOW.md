# 離線 PyPI Bundle 製作流程

從一份套件清單產出可離線部署的單一 Docker image。
每個階段標明 **輸入 / 輸出 / 功能**，以及該階段踩過的坑。

```
pypi_list
  │ ① 清單整理
  ├─→ unique_packages.json
  │ ② 版本窗口
  ├─→ window_<ver>.json ─→ constraints_<ver>.txt ─→ requirements_<ver>.txt
  │ ③ 相依解析（逐版）
  ├─→ requirements.lock.txt
  │ ④ 解後驗證  ★ 必做，uv 不會幫你擋
  │ ⑤ 取檔與索引
  ├─→ download_<ver>.txt ─→ simple/ 樹 ─→ index.html
  │ ⑥ 離線安裝驗證
  │ ⑦ 打包交付
  └─→ pypi-server:offline ─→ Azure Blob
```

---

## ① 清單整理

| | |
|---|---|
| **輸入** | `pypi_list`（tab 分隔：`套件名\t版本`，含標頭列） |
| **輸出** | `work/unique_packages.json`、`work/unique_packages.txt` |
| **工具** | `work/dedupe.py` |
| **功能** | 去重。同一套件在清單中可能出現多次且版本不同，保留所有版本資訊供後續決定窗口 |

```bash
python3 work/dedupe.py pypi_list
```

**坑**：原始清單 813 行去重後是 515 個套件 —— 直接拿原始清單去解析會重複處理。

---

## ② 版本窗口

| | |
|---|---|
| **輸入** | `work/unique_packages.json`、PyPI JSON API |
| **輸出** | `work/window_<ver>.json`（窗口與排除理由）<br>`work/constraints_<ver>.txt`（`套件>=第3新,<=最新`）<br>`work/requirements_<ver>.txt`（頂層需求清單）<br>`work/only_binary_<ver>.txt`（禁止編譯 sdist 的套件） |
| **工具** | `work/make_constraints.py <313\|314\|315>` |
| **功能** | 對每個套件查 PyPI 取版本列表，套用「最新三個版本」政策產生允許區間。同時決定排除哪些套件（Windows-only、已停更、不適用該 Python 版本）並記錄理由 |

```bash
python3 work/make_constraints.py 315
```

**坑**：
- 窗口是**以執行當下的 PyPI 狀態**計算的。隔一段時間重跑會得到不同窗口
- `constraints` 檔中少數是 `==` 的精確釘版（如 `sympy==1.14.0`），
  解析這個檔時**不能只處理 `>=` 開頭的行**，否則那些釘版會被默默丟掉

---

## ③ 相依解析（逐版）

| | |
|---|---|
| **輸入** | `constraints_<ver>.txt`、`requirements_<ver>.txt` |
| **輸出** | `bundle/py<ver>/requirements.lock.txt`<br>`work/solve<ver>_decisions.json`（放寬/移除的逐項理由） |
| **工具** | `work/uv_solve_loop.py <ver>`（313/314）<br>`work/solve315_final.py`（315，方法較完整） |
| **功能** | 用 `uv pip compile --no-build` 解析。失敗時從錯誤訊息找根因、放寬該套件窗口，重跑直到收斂 |

```bash
python3 work/solve315_final.py
```

**坑（這階段最多）**：

1. **放寬窗口，不要移除套件。**
   uv 說「X 無可用 wheel，而你需要 Y」時，根因是 X 不是 Y。
   移除 Y 會連鎖 —— 實測砍掉 60 個核心套件（pandas / matplotlib /
   scikit-learn / numba …）且 60 輪未收斂。改成上移 X 的窗口上限後，
   只需放寬 1 個就解出 541 筆。

   抓根因的 pattern（順序重要）：
   ```
   Because <pkg><range> has no usable wheels
   Because <pkg><range> has no wheels with a matching Python ABI
   Because all versions of <pkg> have no usable wheels
   ```
   regex 要允許套件名後緊接 `>=` / `<=`，只允許逗號與空白會完全配不到。

2. **`--prerelease allow` 開太寬。** 會在不必要處挑 rc 版（實測 sympy 選到
   `1.15.0rc3`）。用 `if-necessary-or-explicit`。

3. **`--no-build` 會排除純 sdist 套件。** 上游只發 sdist 的套件（`jieba`
   `minisom` `snownlp` `openai-whisper` 等 16 個）解不出來，但它們是
   **純 Python**，目標機器不需 gcc 就能建。要另外補回 lock。

4. **窗口可能整段沒有該 Python 版本的 wheel。** cp315 的支援多半在窗口
   計算之後才發布，所以 3.15 需要上移 7 個窗口（`numpy` 2.4.6→2.5.5 最關鍵）。

---

## ④ 解後驗證 ★ 必做

| | |
|---|---|
| **輸入** | `requirements.lock.txt`、索引中的 wheel |
| **輸出** | stdout（違規清單） |
| **工具** | `work/check_requires_python.py`<br>`work/feas<ver>.py`（可行性判定）<br>`work/reverse_deps.py`（反向依賴圖） |
| **功能** | 掃每筆 lock 的 `Requires-Python` 是否涵蓋目標版本；核對每筆都有可用檔案 |

```bash
python3 work/check_requires_python.py
```

**坑（最容易漏）**：

**`uv pip compile --python-version X` 不依 `requires-python` 過濾**，
只用它決定 wheel 的 tag 相容性。解出的 lock 可能含有宣告排除該版本的套件，
uv 回報成功、`pip install` 才失敗。實測兩度踩到
（`presidio-analyzer` `<3.14`、`presidio-anonymizer` `<3.15`），
而且一次只抓到一個。

掃描要讀 **wheel 本體的 METADATA**（或 sdist 的 PKG-INFO），
不要只信 PyPI JSON 的 `requires-python` 欄位 —— 實測兩者會不一致。

**判斷 wheel 相容性一律用 `packaging.tags`**，不要用 regex 比對檔名：
```
torchvision-0.29.2-py3-none-any          純 Python tag，任何版本可用
lightgbm-4.7.0-py3-none-manylinux_2_28   同上，帶平台
opencv_python-5.0.0.93-cp37-abi3-...     abi3 的 cpNN 是「最低」支援版本
```
三者 regex 都會漏判。實測因此誤報過「3.15 會失去整個 torch 系列」。

---

## ⑤ 取檔與索引

| | |
|---|---|
| **輸入** | `requirements.lock.txt`、既有索引（若有） |
| **輸出** | `work/download_<ver>.txt`（`目標目錄,URL,MD5`）<br>`pypi_modules/simple/` 樹<br>每個套件的 `index.html` |
| **工具** | `work/gen_download_txt.py`（產清單）<br>`parallel/parallel_download.sh`（取檔）<br>`parallel/make_index.py`（全量重建索引）<br>`work/merge_index.py`（增量併入） |
| **功能** | 產生下載清單、平行取檔並驗 MD5、產生 PEP 503 靜態索引 |

```bash
python3 work/gen_download_txt.py <simple目錄> /output/simple work/
docker run --rm -v "$PWD:/app" -v "$DEST/simple:/output/simple" -w /app \
  pypi-dl ./parallel_download.sh download_py315.txt 8
python3 parallel/make_index.py "$DEST/simple"
```

**坑**：

1. **目錄名必須 PEP 503 正規化**（小寫、`[-_.]+` 併為單一 `-`）。
   pip 只請求正規化後的路徑，`SQLAlchemy/` 會 404（實測）。

2. **`download.txt` 第一欄是容器內路徑** `/output/simple/<套件>`，
   掛載要寫 `-v "$DEST/simple:/output/simple"`。
   寫成 `-v "$DEST:/output/simple"` 會少掉 `simple/` 那層。

3. **產出檔案屬於 root**（容器以 root 寫入），一般使用者刪不掉：
   ```bash
   docker run --rm -v "$DEST:/t" alpine sh -c 'rm -rf /t/simple'
   ```

4. **各版切分要用 `packaging.tags`**，不是比對版本號 ——
   同版本可能同時有 cp313/cp314/cp315 三個 wheel（實測 py313 多收 154 筆）。

5. **增量併入用 `merge_index.py` 而非 `make_index.py`** ——
   後者會 `rmtree` 重建整棵樹，15 GB 的索引不該為了加幾個檔整個重排。

6. **`index.html` 是否必要看存取方式**（實測）：
   | 方式 | 需要 |
   |---|---|
   | nginx + `autoindex on` | 否（nginx 即時產生列表） |
   | `file://` | **是**，沒有就找不到套件 |

---

## ⑥ 離線安裝驗證

| | |
|---|---|
| **輸入** | 索引、`requirements.lock.txt`、`system-deps/debs-debian13/` |
| **輸出** | `bundle/py<ver>/import_result.json` |
| **工具** | `work/verify_offline.sh`<br>`bundle/import_test.py` |
| **功能** | 在斷網容器內離線安裝全部套件，再逐一 import 驗證 |

```bash
docker run --rm --network=none -v "$SIMPLE:/simple:ro" ... python:3.15-slim bash -c '
  dpkg -i /debs/*.deb
  pip install --index-url file:///simple -r /req.txt
  python3 /import_test.py /out/result.json'
```

**坑**：

1. **import 測試必須每個模組跑獨立子程序。** `llvmlite`/`numba` 與
   `tensorflow`/`torch`/`triton` 各自靜態連結一份 LLVM，同程序載入會觸發
   LLVM 的 CommandLine 重複註冊檢查並直接 `exit()`
   （`Option 'bitcode-mdindex-threshold' registered more than once!`），
   `try/except` 攔不住，整個測試程序會崩潰。

2. **套件名 ≠ import 名。** 用 `importlib.metadata.packages_distributions()`
   取實際對照，但要過濾它回傳的非模組項目（mypyc 產物、`-stubs` 目錄、
   帶路徑分隔符的項目、`top_level.txt` 寫錯的條目）。

3. **8 個套件 import 時會 dlopen 系統 `.so`**，pip 裝得起來但 import 失敗。
   必須先 `dpkg -i system-deps/debs-debian13/*.deb`。

4. **跑之前先刪舊結果檔。** 安裝失敗時舊 JSON 還在，會誤讀成成功（本次踩過兩次）。

---

## ⑦ 打包交付

| | |
|---|---|
| **輸入** | `pypi-server/` 整個目錄 |
| **輸出** | `pypi-server:offline` image、Azure Blob 上的 tar |
| **工具** | `Dockerfile`、`work/stream_upload_blob.py`、`work/stream_load_blob.py` |
| **功能** | 把索引、apt 鏡像、文件烤進單一 image；串流上傳/下載避免落地 |

```bash
docker build -t pypi-server:offline .
docker builder prune -af          # 必做，cache 與 image 幾乎 1:1
python3 work/stream_upload_blob.py "bundle/<名稱>.tar" docker save pypi-server:offline
```

**坑**：

1. **BuildKit cache 與 image 幾乎 1:1。** build 峰值 ≈ image × 2
   （15.5 GB 的 image 需要約 30 GB）。Docker 29 已移除 legacy builder，躲不掉。
   **建完一定要 `docker builder prune -af`。**

2. **`docker save` 與 `docker load` 都會先 stage 整份 archive 到
   `/var/lib/docker/tmp`**（各約 15 GB）。所以峰值不是「tar + image」，
   還要再加一份：
   | 做法 | 需要空間 |
   |---|---|
   | 串流（不落地 tar） | 約 29 GB |
   | tar 落地 | 約 44 GB |

3. **`.dockerignore` 的 `*.bak` 只 match 根層級**，巢狀要寫 `**/*.bak`。

4. **`docker save` 的 tar 是 OCI 封存格式**，`tar -xf` 解開只會得到
   `blobs/sha256/*`（每個是一層 layer 的 tar），不是檔案樹。
   取檔案要 `docker load` + `docker cp`，或直接解最大的那層 blob。
   已解開但原 tar 已刪的情況，`cd <目錄> && tar -cf ../x.tar .` 重打包即可 load。

---

## 套件組運算（聯集／差集／升版／降版）

四個操作是**同一條管線**：改輸入 → 重解 → diff → 套用索引差異。

不能從輸入的差集推出輸出的差集 —— 解析是全域的，動一個套件，
resolver 可能連帶改掉不相干套件的版本（整個閉包裡每個套件只能有一個版本）。

```
pkgset.py  →  solve.py --set --fix  →  lockdiff.py  →  refcount.py
                                    →  verify.py
```

### 套件組：意圖與結果要分開

| | |
|---|---|
| **輸入** | 任何套件清單（`pypi_list` 的 tab 格式、一行一名、或 lock 的 `pkg==ver`） |
| **輸出** | `sets/<name>/packages.txt`（意圖）＋ `meta.json`（名稱、來源、sha256） |
| **工具** | `pkgset.py init / list / show / diff / check` |

```bash
pkgset.py init kgi-base --from ../pypi_list --desc "原始套件清單"
pkgset.py list                    # 內容被改過會標 ⚠
pkgset.py check kgi-base --lock <lock>
```

**套件組只記「要裝什麼」，與 Python 版本無關。**

這是從一個實際的錯誤學到的：原本 `requirements_313/314/315.txt` 是
515 / 512 / 476 筆 —— 解不出來的套件被直接從輸入拿掉。
結果手動從 lock 移除的 `tensorflow-estimator` 因為沒同步回輸入，重解時又復活。

正確做法：
```
sets/<name>/packages.txt     543 筆意圖，三版共用
  ↓ solve 313 → lock 582 + decisions（誰被移除、為什麼）
  ↓ solve 314 → lock 579 + decisions
  ↓ solve 315 → lock 556 + decisions
```
**結果不回寫輸入**，所以重解永遠從同一份意圖出發，不累積漂移。

格式：
```
numpy                 要這個套件
pandas==3.1.1         釘版（會覆蓋窗口約束）
-tensorflow           明確排除
-r other-set          引用另一個套件組（預留，尚未實作展開）
```

`sha256` 對正規化後的集合計算，與行序、註解、空白無關。

### 聯集

```bash
pkgset.py union A B --out C --prefer newer [--allow-clash]
```

**釘版衝突不會默默處理** —— 沒給 `--prefer` 就中止：
```
⚠ 釘版衝突 1 筆：pandas  3.1.1 vs 3.0.6
釘版衝突未處理。加 --prefer newer|first|last 指定策略
```

「一組排除、另一組要求」也會擋下，要 `--allow-clash` 確認（排除勝出）。

合併進來的新套件若沒有窗口約束，`solve.py` 會警告並取最新版。

### 差集

```bash
pkgset.py subtract A B --out C          # 只移除頂層需求
pkgset.py subtract A B --out C --hard   # 寫成 -pkg 硬排除
```

**兩種語意不同，不要混用**：

| | 行為 |
|---|---|
| 預設 | 移除頂層需求。若 B 的套件同時是 A 的遞移相依，**重解後仍會留在 lock** —— 這是正確的，A 需要它 |
| `--hard` | 寫成 `-pkg`。重解時若仍被需要會**解析失敗** |

### 升版／降版

兩者是同一個指令，差別只在版本號大小。

```bash
pkgset.py pin kgi-base numpy==2.5.5 --out kgi-v2
solve.py 315 --set kgi-v2 --fix
lockdiff.py lock_kgi-base_315.txt lock_kgi-v2_315.txt --index <simple> --explain
```

「只要更新的套件組」就是 `lockdiff` 的輸出。

### lockdiff：差異計算

| | |
|---|---|
| **輸入** | 兩份 lock |
| **輸出** | `added` / `removed` / `upgraded` / `downgraded` / `unchanged` |
| **選項** | `--explain` 查 PyPI 判定移除原因；`--index` 另算檔案層差異 |

```bash
lockdiff.py A.lock B.lock --index <simple> --explain --json delta.json
```

`--index` 會給出「B 需要但索引沒有的檔」（要下載）與
「A 用過、B 不用的檔」（**可能**是孤兒，實際能否刪要用 refcount 確認）。

### refcount：索引引用計數與 GC

| | |
|---|---|
| **輸入** | 索引 + 一份或多份 lock（`檔案:版本`） |
| **輸出** | 引用分佈、孤兒清單；`--delete` 實際刪除 |

```bash
refcount.py --index <simple> \
  --lock bundle/py313/requirements.lock.txt:313 \
  --lock bundle/py314/requirements.lock.txt:314 \
  --lock bundle/py315/requirements.lock.txt:315 --json rc.json
```

**一個檔案「被引用」的條件有三個，缺一不可**：
1. 該套件出現在某份 lock
2. 該檔案的版本等於 lock 釘的版本
3. 該檔案的 tag 與該 lock 的目標 Python 相容

只比對套件名或版本都不夠 —— 同一版本可能有 cp313/cp314/cp315 三個 wheel，
對 3.15 的 lock 來說另外兩個是孤兒。

實測三版 lock 對 15 GB 索引：
```
被 3 份 lock 引用   466 檔
被 2 份 lock 引用    29 檔
被 1 份 lock 引用   272 檔
孤兒              1211 檔 / 7.08 GB
只被單一 lock 引用  py313 93 / py314 88 / py315 91 檔
```

**那 7 GB 孤兒不是浪費，是設計** —— 索引收「每個套件最新三個版本」，
lock 各釘一版，另外兩版相對於 lock 就無引用。它們的用途是版本選擇餘地。
所以 `--delete` 預設關閉，正確用途是差集／降版之後清理真正沒人用的檔。

`--delete` 實測（兩條路徑都驗過）：
```
33 檔 → 8 檔    重寫 8 個 index.html，移除 0 個空目錄
33 檔 → 5 檔    重寫 5 個 index.html，移除 3 個空目錄，根索引同步更新
兩次刪除後 pip 皆可正常安裝並 import
```

### 解後驗證可以自動修

```bash
solve.py 315 --set kgi-base --fix
```

`--fix` 把 ④ 的驗證接回迴圈：發現 `Requires-Python` 違規 → 移除 → 重解 → 再驗，
最多 5 輪。

實測從原始意圖解 3.15 時抓到：
```
presidio-analyzer==2.2.362  Requires-Python: <3.14,>=3.10
```
這正是手動流程踩過兩次的坑（uv 不會擋，`pip install` 階段才爆）。
`--fix` 一輪就清乾淨，557 → 556 筆。

### 獨立的安裝驗證

```bash
verify.py 315 --index <simple> --lock <lock> [--network <docker網路>]
```

從 image 流程拆出來 —— 可在「解析完、還沒打包」就驗證，
失敗不必白建一次 image（省 30 GB 峰值與數分鐘）。
索引可以是本機目錄（`file://`，自動加 `--network=none`）或 HTTP URL。

## 工具清單

| 階段 | 腳本 | 說明 |
|---|---|---|
| 套件組 | `pkgset.py` | init / list / show / diff / check / union / subtract / intersect / pin / unpin |
| ① | `dedupe.py` | 清單去重（已被 `pkgset.py init` 取代） |
| ② | `make_constraints.py` `static_solve.py` `minimize_exceptions.py` | 版本窗口 |
| ③④ | **`solve.py`** | 解析 ＋ 內建解後驗證 ＋ `--fix` 自動修正 |
| ④ | `check_requires_python.py` `feas315.py` `max_usable_versions.py` `reverse_deps.py` | 獨立檢查工具 |
| 差異 | **`lockdiff.py`** | 兩份 lock 的差異 ＋ 索引層檔案差異 |
| 索引 | **`refcount.py`** | 引用計數、孤兒偵測、`--delete` GC |
| ⑤ | `gen_download_txt.py` `merge_index.py` `make_index.py` `plan_download.py` | 取檔與索引 |
| ⑥ | **`verify.py`** | 離線安裝 ＋ import 驗證（獨立於 image） |
| ⑦ | `stream_upload_blob.py` `stream_load_blob.py` | 串流上傳／下載 |

`work/deprecated/` 保留已淘汰的腳本與淘汰原因，不要使用。

相依（`uv`、`packaging`）裝在 `work/.tools/`，不隨 `/tmp` 被清。
工具會自動尋找，不需設 `PYTHONPATH`。

### 典型流程

```bash
# 建立套件組
pkgset.py init kgi-base --from ../pypi_list

# 解析（自動修 Requires-Python 違規）
solve.py 315 --set kgi-base --fix

# 驗證（不需要 image）
verify.py 315 --index <simple> --lock lock_kgi-base_315.txt

# 升版
pkgset.py pin kgi-base numpy==2.5.5 --out kgi-v2
solve.py 315 --set kgi-v2 --fix
lockdiff.py lock_kgi-base_315.txt lock_kgi-v2_315.txt --index <simple> --explain

# 索引清理（先報告，確認後才 --delete）
refcount.py --index <simple> --lock lock_kgi-v2_315.txt:315
```
