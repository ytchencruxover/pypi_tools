# 已淘汰的腳本

保留供追溯，**不要使用**。

| 腳本 | 淘汰原因 |
|---|---|
| `solve315.py` | 解析失敗時移除「要求該套件的套件」而非放寬被卡住的套件窗口。實測連鎖砍掉 60 個核心套件（pandas / matplotlib / scikit-learn / numba / lightgbm / opencv-python / dask …）且 60 輪未收斂。正確做法見 `../solve.py` |
| `resolve.sh` | 用 `pip install --dry-run` 解析。512 個頂層需求 × 3 候選會耗盡 pip 的 backtracking resolver（實測跑 27 分鐘後放棄）。改用 uv 的 PubGrub，20 秒解出 |
| `plan_dl.py` | 與 `plan_download.py` 重複，後者是改過路徑的版本 |
| `dedupe.py` | 去重已是 `pkgset.py init` 的一部分（`sorted(set(lines))`），不需要獨立步驟 |
