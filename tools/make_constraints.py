#!/usr/bin/env python3
"""把「最新三個版本」轉成給 pip resolver 的約束。

做法：對每個套件取「第 3 新的可用版本」V3，產生 pkg>=V3。
resolver 於是能在 [V3, 最新] 這三個候選裡挑出互相相容的組合 ——
比釘死單一版本有彈性，又不會抓到過舊的版本。

3.13 與 3.14 的可用版本集合不同（例如 tensorflow），所以兩個版本各產一份。
"""
import json, sys
from pathlib import Path

EXCLUDE_WINDOWS = {
    "pywin32", "pywin32-ctypes", "pywinpty", "pyreadline",
    "win-inet-pton", "win-unicode-console", "wincertstore", "menuinst",
    "tensorflow-intel",   # Windows 版 tensorflow 的實作套件；非 Windows 只有 0.0.1 空殼
}
EXCLUDE_UNAVAILABLE = {
    "microsoftml": "PyPI 無此套件（Microsoft ML Server 專屬）",
    "revoscalepy": "PyPI 無此套件（Microsoft ML Server 專屬）",
    "umap": "PyPI 無此套件（應為 umap-learn）",
    "paddlepaddle-tiny": "最新 1.6.1（2019），無現代 Python 支援",
    "tensorflow-io-gcs-filesystem": "最高 cp312，3.13/3.14 皆無",
    "zh-core-web-sm": "PyPI 上是佔位套件（999.9.9），真模型走 spaCy GitHub release",
    "tensorflow-gpu": "已廢棄的別名，最後 2.12.0",
    "conda": "不應以 pip 安裝",
    "pycrypto": "已停止維護且有已知漏洞，應改用 pycryptodome",
    # 實測在 3.13 與 3.14 皆無法產生 metadata（setuptools 已移除 use_2to3 等），
    # 且反查確認無任何套件以必要相依依賴它們
    "blaze": "2016 停更，3.13/3.14 無法建置（後繼為 dask）",
    "datashape": "2016 停更，3.13/3.14 無法建置",
    "odo": "2016 停更，3.13/3.14 無法建置（後繼為 dask）",
    "pathtools": "2011 停更，3.13/3.14 無法建置",
    "theano": "2020 停更、classifiers 僅標到 3.8（後繼為 pytensor）",
    # 以下 3 個 metadata 階段通過、真實編譯才失敗（反查確認無必要相依）
    "ecos": "C 擴充在 3.13/3.14 編譯失敗（cvxpy 僅以 extra 形式需要）",
    "imread": "C 擴充在 3.13/3.14 編譯失敗",
    "typed-ast": "在 3.13/3.14 編譯失敗；3.12+ 已無需此套件（ast 進 stdlib）",
}

# build 期工具鏈：不放進 constraints。
# pip 會把 -c 約束一併套用到「隔離的 build 環境」，所以若把 setuptools 鎖在最新三版
# （84.2.1 已移除 pkg_resources），所有在 setup.py 裡 import pkg_resources 的舊 sdist
# 都會建置失敗。這些套件仍會以最新三版安裝進 runtime，只是不約束 build 環境。
BUILD_TOOLING = {"setuptools", "wheel", "pip", "setuptools-scm", "cython"}

# 政策例外：解除「最新三版」約束，讓 resolver 自由挑。
# 每一筆都是實測確認無解後才加入，理由必須寫明 —— 這份就是交付時的例外清單。
# 政策例外：不是「解除約束」，而是「把三版窗口往下移到能滿足阻擋條件的最新三版」。
#
# 完全解除約束會讓 pip 的搜尋空間爆開（numpy 有 200+ 個版本要逐一回溯），
# 實測一輪跑 25 分鐘仍未收斂。往下移窗口同時達成三件事：
#   1. 保留「最新三版」的語意（只是基準點下移）
#   2. 搜尋空間仍然只有 3 個候選
#   3. 例外幅度可量化（落後最新版幾版）
POLICY_EXCEPTIONS = {
    "astroid": {
        "cap": ">=4.0.2,<=4.1",
        "reason": "uv 求解迴圈發現：被其他套件的相依條件限制在此範圍",
    },
    "pylint": {
        "cap": ">=3.1,<4.1.0",
        "reason": "uv 求解迴圈發現：被其他套件的相依條件限制在此範圍",
    },
    "pyflakes": {
        "cap": ">=3.2.0,<3.3.0",
        "reason": "uv 求解迴圈發現：被其他套件的相依條件限制在此範圍",
    },
    "numpy": {
        "cap": "<2.5.0",
        "reason": "presidio-analyzer 三個窗口版本（2.2.364~366）全部要求 numpy<2.5.0，"
                  "與 numpy 最新三版（2.5.2~2.5.4）直接衝突",
    },
    # spyder → python-lsp-server[all] 把整套 linting 工具鏈釘死，
    # 連帶需要 autopep8 / pycodestyle / flake8 三個例外。
    "pycodestyle": {
        "cap": "<2.13.0",
        "reason": "spyder → python-lsp-server[all] 要求 pycodestyle>=2.12.0,<2.13.0",
    },
    "flake8": {
        "cap": "<7.2.0",
        "reason": "flake8 7.2+ 要求 pycodestyle>=2.13，與 spyder 鏈要求的 2.12.x 衝突；"
                  "7.1.x 才配 pycodestyle 2.12.x",
    },
    "autopep8": {
        "cap": "<2.1.0",
        "reason": "spyder 三個窗口版本（6.1.6~6.1.8）全部要求 python-lsp-server[all]，"
                  "而該 extra 綁 autopep8>=2.0.4,<2.1.0，與 autopep8 最新三版（2.3.x）衝突",
    },
    "ipykernel": {
        "cap": "<7",
        "reason": "spyder-kernels 三個窗口版本（3.1.5~3.1.7）全部要求 ipykernel<7,>=6.29.3，"
                  "與 ipykernel 最新三版（7.2.0~7.4.0）直接衝突",
    },
}

# 必須釘死單一版本：窗口內只有這一版能在目標 Python 建置成功。
# 不釘的話 pip 回溯時會去建置舊版而失敗，且錯誤訊息會指向這個套件，
# 掩蓋掉真正的衝突來源。
PIN_EXACT = {
    "openai-whisper": "20250625",   # 窗口內 20240927/20240930 在 3.13/3.14 建置失敗
    # 全量解析時 uv 會選到 1.14.0rc1，但單獨解析（相同約束）會正確選 1.14.0。
    # 非相依衝突（無任何套件把 sympy 壓在 1.14.0 以下）、非 yanked，
    # --prerelease if-necessary 也無效；explicit 則會打壞 opentelemetry 生態系
    # （其 semantic-conventions 所有版本都是 beta）。因此只對本套件精確釘版。
    "sympy": "1.14.0",
}

# 僅對特定 Python 版本排除的項目，每筆附理由
PER_VERSION_EXCLUDE = {
    "314": {
        "tensorflow": "正式版最高 cp313（2.20.0 / 2.21.0），無 cp314；"
                      "僅 2.22.0rc0 有 cp314，不收 rc 進交付清單",
        "gensim": "gensim 4.4.0（最新）只出到 cp313，無 cp314。"
                  "3.14 下有可用 wheel 的最新三版是 0.9.1 / 0.10.0 / 0.10.1（2014 年，"
                  "程式碼仍依賴 six）。屬於上游尚未支援 3.14，非降版可解決，故排除。"
                  "3.13 不受影響，保留 4.4.0 正式版。",
        "smote-variants": "2021 年停更，以必要相依要求 tensorflow（無版本上限）。"
                          "3.14 下唯一有 cp314 的 tensorflow 是 2.22.0rc0，"
                          "且會連帶拖入 keras-nightly dev build。"
                          "清單中已有維護中的 imbalanced-learn 提供 SMOTE 功能",
    },
}

PY_VER = sys.argv[1]            # "313" / "314"
extra_exclude = set(sys.argv[2:]) | set(PER_VERSION_EXCLUDE.get(PY_VER, {}))

audit = json.load(open("work/audit.json"))
_pypi = json.load(open("work/pypi_cache.json"))


def recompute_window(pkg, py_ver, cap):
    """從該套件所有可用版本中，取出滿足 cap 的最新三版。"""
    from packaging.specifiers import SpecifierSet
    from packaging.version import parse as vparse, InvalidVersion
    import re as _re
    minor = int(py_ver[1:])
    ss = SpecifierSet(cap)
    usable = []
    for v, files in _pypi[pkg]["releases"].items():
        try:
            pv = vparse(v)
        except InvalidVersion:
            continue
        if pv.is_prerelease or not ss.contains(pv, prereleases=True):
            continue
        for f in files:
            fn = f["fn"]
            if not fn.endswith(".whl"):
                continue
            parts = fn[:-4].split("-")
            if len(parts) < 5:
                continue
            pytag, abitag, plat = parts[-3], parts[-2], parts[-1]
            plats = plat.split(".")
            if not (plat == "any" or any("manylinux" in x and "x86_64" in x for x in plats)):
                continue
            tags = pytag.split(".")
            if abitag.startswith("abi"):
                hit = False
                for t in tags:
                    m = _re.fullmatch(r"cp(\d)(\d+)", t)
                    if m and (int(m.group(1)), int(m.group(2))) <= (3, minor):
                        hit = True
                        break
                if hit:
                    usable.append((pv, v))
                    break
            elif f"cp3{minor}" in tags or any(t.startswith("py3") for t in tags):
                usable.append((pv, v))
                break
    usable.sort()
    return [v for _, v in usable[-3:]]
names = [l.strip() for l in open("work/unique_packages.txt") if l.strip()]

cons, pinned_window, dropped = [], {}, []
for p in names:
    d = audit[p]
    if "error" in d:
        dropped.append((p, "PyPI 查不到")); continue
    if p in EXCLUDE_WINDOWS:
        dropped.append((p, "Windows 專屬（條件 1）")); continue
    if p in EXCLUDE_UNAVAILABLE:
        dropped.append((p, EXCLUDE_UNAVAILABLE[p])); continue
    if p in extra_exclude:
        reason = PER_VERSION_EXCLUDE.get(PY_VER, {}).get(
            p, f"本輪指定排除（Python 3.{PY_VER[1:]}）")
        dropped.append((p, reason)); continue

    w = d[PY_VER]["latest3_wheel"]
    s = d[PY_VER]["latest3_sdist_only"]
    window = w or s
    if p in POLICY_EXCEPTIONS:
        window = recompute_window(p, PY_VER, POLICY_EXCEPTIONS[p]["cap"]) or window
    if not window:
        dropped.append((p, f"Python 3.{PY_VER[1:]} 無任何可用版本")); continue
    # 必須同時給上下界。只給 ">=第3新" 的話 pip 會優先挑「PyPI 最新版」——
    # 但那一版可能根本沒有目標 Python 的相容檔案（pkuseg 最新 0.0.25 只到 cp38），
    # pip 就會退去編譯 sdist 而失敗。上界鎖在「最新可用版」。
    if p in PIN_EXACT:
        cons.append(f"{p}=={PIN_EXACT[p]}")
    elif p not in BUILD_TOOLING:
        cons.append(f"{p}>={window[0]},<={window[-1]}")
    pinned_window[p] = {"window": window, "kind": "wheel" if w else "sdist"}

Path(f"work/constraints_{PY_VER}.txt").write_text(
    f"# 最新三個版本政策 → 允許區間 [第3新, 最新]，Python 3.{PY_VER[1:]} / linux x86_64\n"
    + "".join(c + "\n" for c in cons))
Path(f"work/requirements_{PY_VER}.txt").write_text("".join(f"{p}\n" for p in pinned_window))

# 窗口內可能夾著「不可用」的中間版本（例如 pkuseg 0.0.17 只有 cp35）。
# 對 wheel 類套件加 --only-binary，pip 遇到無相容 wheel 時直接跳過，
# 不會去嘗試編譯 sdist。
wheel_pkgs = [p for p, v in pinned_window.items() if v["kind"] == "wheel"]
Path(f"work/only_binary_{PY_VER}.txt").write_text(",".join(wheel_pkgs))
json.dump({"window": pinned_window, "dropped": dropped,
           "policy_exceptions": POLICY_EXCEPTIONS, "pinned_exact": PIN_EXACT,
           "build_tooling_unconstrained": sorted(BUILD_TOOLING)},
          open(f"work/window_{PY_VER}.json", "w"), ensure_ascii=False, indent=1)

print(f"Python 3.{PY_VER[1:]}：納入 {len(cons)} 個，排除 {len(dropped)} 個")
only_sdist = [p for p, v in pinned_window.items() if v["kind"] == "sdist"]
print(f"  其中只有 sdist（需編譯）: {len(only_sdist)}")
