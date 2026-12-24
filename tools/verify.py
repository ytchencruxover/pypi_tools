#!/usr/bin/env python3
"""離線安裝 + import 驗證：獨立工具，不需要 image。

    verify.py <313|314|315> --index <simple目錄或URL> --lock <lock檔> [options]

為什麼獨立出來：
    原本這件事綁在 image 的建置流程裡（build → run → verify），
    但 image 重建峰值約 30 GB、耗時數分鐘，而驗證本身只需要索引與 lock。
    拆開後可以在「解析完、還沒打包」就驗證，失敗不必白建一次 image。

輸入
    index   PEP 503 索引目錄（file://）或 http(s) URL
    lock    requirements.lock.txt
    debs    系統 library 的 .deb 目錄（預設 ../pypi-server/system-deps/debs-debian13）

輸出
    <out>/verify_<ver>.json   安裝與 import 的完整結果

做法
    1. 起 python:3.X-slim 容器
    2. dpkg -i 系統 library（8 個套件 import 時會 dlopen .so，不裝會失敗）
    3. 斷網（--network=none 或 disconnect）後 pip install -r lock
    4. 逐一 import，每個模組獨立子程序

坑（都是實測踩出來的）
    - import 必須每個模組獨立子程序。llvmlite/numba 與 tensorflow/torch/triton
      各自靜態連結一份 LLVM，同程序載入會觸發 CommandLine 重複註冊並直接 exit()，
      try/except 攔不住，整個測試程序會崩潰。
    - 跑之前要刪舊結果檔。安裝失敗時舊 JSON 還在會被誤讀成成功（實測踩過兩次）。
    - 安裝需要空間：3.13 約 13 GB、3.14 約 11 GB、3.15 約 9.8 GB。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

def _project_root():
    """專案根 —— sets/、constraints_*.txt、lock_*.txt 都放這裡。
    工具在 tools/ 子目錄時要往上一層；可用 PYPI_BUNDLE_ROOT 覆寫。"""
    import os
    env = os.environ.get("PYPI_BUNDLE_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve().parent
    return here.parent if here.name == "tools" else here


WORK = _project_root()
# 預設路徑：可用環境變數覆寫，或用 --debs / --import-test 指定
# PYPI_BUNDLE_DEBS 指向系統 library 的 .deb 目錄（8 個套件 import 時需要）
DEFAULT_DEBS = Path(os.environ.get(
    "PYPI_BUNDLE_DEBS", WORK / "system-deps" / "debs-debian13"))
DEFAULT_TEST = Path(__file__).resolve().parent / "import_test.py"
SYS_LIBS = ("libgomp1 libglib2.0-0t64 libgl1 libxcb1 libsm6 "
            "libxext6 libxrender1 unixodbc git")


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def free_gb(path="/"):
    import os
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize / 2**30


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("version", choices=["313", "314", "315"])
    ap.add_argument("--index", required=True,
                    help="索引目錄（本機路徑）或 http(s)://... URL")
    ap.add_argument("--lock", required=True)
    ap.add_argument("--debs", default=str(DEFAULT_DEBS))
    ap.add_argument("--import-test", default=str(DEFAULT_TEST))
    ap.add_argument("--out", default=str(WORK))
    ap.add_argument("--network", default=None,
                    help="HTTP 索引時要接的 docker 網路名")
    ap.add_argument("--name", default=None, help="容器名（預設 verify-<ver>）")
    ap.add_argument("--keep", action="store_true", help="驗證後保留容器")
    ap.add_argument("--skip-import", action="store_true")
    a = ap.parse_args()

    ver, dot = a.version, f"3.{a.version[1:]}"
    name = a.name or f"verify-{ver}"
    out_dir = Path(a.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    result_file = out_dir / f"verify_{ver}.json"
    http = a.index.startswith(("http://", "https://"))

    need = {"313": 13, "314": 11, "315": 10}[ver]
    have = free_gb()
    print(f"  Python {dot}　索引 {a.index}")
    print(f"  可用空間 {have:.1f} GB（安裝約需 {need} GB）")
    if have < need + 1:
        print(f"  ⚠ 空間可能不足，建議先清出 {need + 2} GB")

    # 刪舊結果：安裝失敗時舊 JSON 會被誤讀成成功
    result_file.unlink(missing_ok=True)

    sh(["docker", "rm", "-f", name])
    run = ["docker", "run", "-d", "--name", name,
           "-v", f"{Path(a.lock).resolve()}:/req.txt:ro",
           "-v", f"{out_dir}:/out"]
    if not a.skip_import:
        run += ["-v", f"{Path(a.import_test).resolve()}:/import_test.py:ro"]
    if Path(a.debs).is_dir():
        run += ["-v", f"{Path(a.debs).resolve()}:/debs:ro"]
    if http:
        if not a.network:
            sys.exit("HTTP 索引需要 --network <docker網路名>")
        run += ["--network", a.network]
        index_url = a.index
    else:
        run += ["-v", f"{Path(a.index).resolve()}:/simple:ro", "--network=none"]
        index_url = "file:///simple"
    run += [f"python:{dot}-slim", "sleep", "infinity"]

    r = sh(run)
    if r.returncode:
        sys.exit(f"容器啟動失敗：{r.stderr.strip()[:300]}")

    rec = {"python": dot, "index": a.index, "lock": str(Path(a.lock).resolve()),
           "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        v = sh(["docker", "exec", name, "python3", "-V"]).stdout.strip()
        rec["interpreter"] = v
        print(f"  容器 {name}　{v}")

        if Path(a.debs).is_dir():
            d = sh(["docker", "exec", name, "bash", "-c", "dpkg -i /debs/*.deb"])
            rec["dpkg_rc"] = d.returncode
            print(f"  系統 library：dpkg rc={d.returncode}")
        else:
            rec["dpkg_rc"] = None
            print(f"  ⚠ 找不到 {a.debs}，跳過系統 library —— "
                  f"lightgbm / pyodbc / opencv / qtpy / gitpython 會 import 失敗")

        # HTTP 索引時，安裝前把容器從預設網路拔掉，確保不會偷連外網
        if http:
            sh(["docker", "network", "disconnect", "bridge", name])

        gcc = sh(["docker", "exec", name, "bash", "-c",
                  "command -v gcc >/dev/null && echo yes || echo no"]).stdout.strip()
        rec["gcc_available"] = gcc

        t0 = time.time()
        pip = ["docker", "exec", name, "pip", "install", "--no-cache-dir",
               "--disable-pip-version-check", "--index-url", index_url]
        if http:
            host = index_url.split("//", 1)[1].split("/", 1)[0].split(":")[0]
            pip += ["--trusted-host", host]
        pip += ["-r", "/req.txt"]
        p = sh(pip)
        rec["pip_rc"] = p.returncode
        rec["pip_seconds"] = round(time.time() - t0)
        print(f"  pip install rc={p.returncode}（{rec['pip_seconds']} 秒）")
        if p.returncode:
            tail = [l for l in (p.stdout + p.stderr).splitlines() if l.strip()][-6:]
            rec["pip_error"] = "\n".join(tail)
            print("\n".join("    " + l[:160] for l in tail))
            result_file.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
            sys.exit(1)

        lock_n = sum(1 for l in Path(a.lock).read_text().splitlines() if "==" in l)
        got = sh(["docker", "exec", name, "pip", "list", "--format=freeze"]).stdout
        rec["lock_count"] = lock_n
        rec["installed_count"] = sum(1 for l in got.splitlines() if "==" in l)
        chk = sh(["docker", "exec", name, "pip", "check"])
        rec["pip_check"] = chk.stdout.strip().splitlines()[-1] if chk.stdout.strip() else ""
        sp = sh(["docker", "exec", name, "du", "-sh",
                 f"/usr/local/lib/python{dot}/site-packages"]).stdout.split()
        rec["site_packages"] = sp[0] if sp else ""
        print(f"  已安裝 {rec['installed_count']} / lock {lock_n}　"
              f"pip check: {rec['pip_check']}　site-packages {rec['site_packages']}")

        if not a.skip_import:
            print("  import 測試中（每模組獨立子程序）…")
            i = sh(["docker", "exec", name, "python3", "/import_test.py",
                    f"/out/import_{ver}.json"])
            rec["import_rc"] = i.returncode
            f = out_dir / f"import_{ver}.json"
            if f.exists():
                d = json.loads(f.read_text())
                for k in ("installed_dists", "modules_tested", "import_ok",
                          "import_failed", "no_top_level_module"):
                    rec[k] = d.get(k)
                rec["failed"] = d.get("failed", [])
                print(f"  import 成功 {d.get('import_ok')} / "
                      f"{d.get('modules_tested')}　失敗 {d.get('import_failed')}")
                for x in d.get("failed", []):
                    print(f"    ✗ {x['dist']}=={x['version']} ({x['module']}) "
                          f"{x['error'][:90]}")
            else:
                print(f"  ⚠ import 測試未產生結果（rc={i.returncode}）")
                rec["import_error"] = (i.stdout + i.stderr)[-400:]
    finally:
        rec["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        result_file.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
        if not a.keep:
            sh(["docker", "rm", "-f", name])
            print(f"  容器已移除（--keep 可保留）")
        print(f"  結果：{result_file}")

    ok = (rec.get("pip_rc") == 0
          and rec.get("installed_count") == rec.get("lock_count")
          and "No broken" in (rec.get("pip_check") or ""))
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
