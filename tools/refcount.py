#!/usr/bin/env python3
"""索引引用計數：算出每個檔案被哪些 lock 引用，找出可安全刪除的孤兒。

    refcount.py --index <simple目錄> --lock <lock檔> [--lock ...] [選項]

為什麼需要：
    索引裡的檔案是跨 lock 共用的。實測三版 lock 合計 582 個套件，
    其中 557 個（95.7%）三版都有 —— 直接依單一 lock 刪檔會刪到別版還在用的。
    差集、降版、GC 都必須先過這一關。

重點：一個「檔案」被引用，條件是
    1. 該套件出現在某份 lock，且
    2. 該檔案的版本等於 lock 釘的版本，且
    3. 該檔案的 tag 與該 lock 的目標 Python 相容
    三者缺一，這個檔對那份 lock 就是無用的。
    只比對套件名或版本都不夠 —— 同一版本可能有 cp313/cp314/cp315 三個 wheel，
    對 3.15 的 lock 來說另外兩個是孤兒。

輸入
    --index   PEP 503 索引目錄（simple/）
    --lock    一份或多份 lock；用 `檔案:版本` 指定目標 Python（如 a.txt:315）
              未指定時從檔名猜（py313 / lock_313 / _313 皆可）

輸出
    stdout 摘要；--json 存完整結果
    --delete 真的刪除孤兒並重寫受影響的 index.html（預設只報告）
"""
import argparse
import collections
import json
import re
import sys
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
def _find_tools():
    """相依裝在專案根的 .tools/（bootstrap.sh 產生）。
    工具可能被放在 tools/ 子目錄，所以往上找兩層。"""
    here = Path(__file__).resolve().parent
    for base in (here, here.parent):
        if (base / ".tools" / "py").is_dir():
            return base / ".tools"
    return here / ".tools"


_TOOLS = _find_tools()
if (_TOOLS / "py").is_dir():
    sys.path.insert(0, str(_TOOLS / "py"))

from packaging.tags import compatible_tags, cpython_tags          # noqa: E402
from packaging.utils import canonicalize_name, parse_wheel_filename  # noqa: E402

PLATS = [f"manylinux_2_{m}_x86_64" for m in range(40, 4, -1)] + [
    "manylinux2014_x86_64", "manylinux_2_17_x86_64",
    "manylinux2010_x86_64", "manylinux1_x86_64", "linux_x86_64"]
_tagcache = {}


def tagset(minor):
    if minor not in _tagcache:
        _tagcache[minor] = (set(cpython_tags((3, minor), platforms=PLATS))
                            | set(compatible_tags((3, minor), platforms=PLATS)))
    return _tagcache[minor]


def guess_minor(path):
    m = re.search(r"(?:py|lock_|_)3?1(\d)", Path(path).stem)
    return 10 + int(m.group(1)) if m else None


def read_lock(path):
    d = {}
    for line in Path(path).read_text().splitlines():
        s = line.strip()
        if "==" in s and not s.startswith("#"):
            n, v = s.split("==", 1)
            d[canonicalize_name(n)] = v.split()[0].strip()
    return d


def file_version(fn, pkg):
    """從檔名取版本。wheel 用標準解析，sdist 退回字串切。"""
    if fn.endswith(".whl"):
        try:
            _, pv, _, _ = parse_wheel_filename(fn)
            return str(pv)
        except Exception:
            return None
    for ext in (".tar.gz", ".zip"):
        if fn.endswith(ext):
            stem = fn[: -len(ext)]
            return stem.rsplit("-", 1)[-1] if "-" in stem else None
    return None


def compatible(fn, minor):
    if not fn.endswith(".whl"):
        return True          # sdist 任何版本都能建（純 Python 的情況）
    try:
        _, _, _, tags = parse_wheel_filename(fn)
    except Exception:
        return False
    return any(t in tagset(minor) for t in tags)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", required=True)
    ap.add_argument("--lock", action="append", required=True,
                    help="lock 檔，可加 `:版本` 指定目標 Python（如 a.txt:315）")
    ap.add_argument("--json")
    ap.add_argument("--delete", action="store_true",
                    help="真的刪除孤兒（預設只報告）")
    ap.add_argument("--show", type=int, default=15)
    a = ap.parse_args()

    simple = Path(a.index).resolve()
    if not simple.is_dir():
        sys.exit(f"索引不存在：{simple}")

    locks = []
    for spec in a.lock:
        path, _, ver = spec.partition(":")
        minor = int(ver[1:]) if ver else guess_minor(path)
        if minor is None:
            sys.exit(f"無法判斷 {path} 的目標 Python，請用 `{path}:315` 指定")
        # 多份 lock 常同名（bundle/py313/requirements.lock.txt …），
        # 只用 basename 會在統計時併成一筆。取「父目錄/檔名」當標籤。
        pp = Path(path)
        label = f"{pp.parent.name}/{pp.name}" if pp.parent.name else pp.name
        if any(l[0] == label for l in locks):
            label = f"{label}#{len(locks)}"
        locks.append((label, minor, read_lock(path)))
        print(f"  lock {label}　Python 3.{minor}　{len(locks[-1][2])} 筆")

    # 掃索引
    refs = collections.defaultdict(list)   # "pkg/file" -> [lock 名稱]
    total_files = total_bytes = 0
    pkgs = {}
    for d in sorted(simple.iterdir()):
        if not d.is_dir():
            continue
        pkg = canonicalize_name(d.name)
        files = [f for f in d.iterdir() if f.suffix in (".whl", ".gz", ".zip")]
        if not files:
            continue
        pkgs[pkg] = d
        for f in files:
            total_files += 1
            total_bytes += f.stat().st_size
            key = f"{d.name}/{f.name}"
            fv = file_version(f.name, pkg)
            for lname, minor, lk in locks:
                if lk.get(pkg) == fv and compatible(f.name, minor):
                    refs[key].append(lname)

    orphans = []
    for d in sorted(simple.iterdir()):
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.suffix in (".whl", ".gz", ".zip"):
                key = f"{d.name}/{f.name}"
                if not refs[key]:
                    orphans.append((key, f.stat().st_size))

    dist = collections.Counter(len(v) for v in refs.values())
    orphan_bytes = sum(s for _, s in orphans)

    print(f"\n  索引：{len(pkgs)} 套件 / {total_files} 檔 / {total_bytes/2**30:.2f} GB")
    print(f"  引用分佈：")
    for n in sorted(dist, reverse=True):
        label = f"被 {n} 份 lock 引用" if n else "孤兒（無人引用）"
        print(f"    {label:<22} {dist[n]} 檔")
    print(f"  孤兒合計 {len(orphans)} 檔 / {orphan_bytes/2**30:.2f} GB "
          f"（{100*orphan_bytes/total_bytes:.1f}%）")

    if orphans:
        print(f"\n  --- 孤兒（最大 {a.show} 個）---")
        for k, s in sorted(orphans, key=lambda x: -x[1])[:a.show]:
            print(f"    {s/2**20:8.1f} MB  {k}")
        if len(orphans) > a.show:
            print(f"    …另 {len(orphans) - a.show} 檔")

    # 只被單一 lock 引用的檔案 —— 移除那份 lock 時這些才會變孤兒
    single = collections.defaultdict(int)
    for k, v in refs.items():
        if len(v) == 1:
            single[v[0]] += 1
    if single:
        print(f"\n  --- 只被單一 lock 引用（移除該 lock 時才會變孤兒）---")
        for lname, n in sorted(single.items(), key=lambda x: -x[1]):
            print(f"    {lname:<30} {n} 檔")

    res = {"index": str(simple), "packages": len(pkgs), "files": total_files,
           "bytes": total_bytes,
           "locks": [{"name": n, "minor": m, "count": len(d)} for n, m, d in locks],
           "ref_distribution": {str(k): v for k, v in dist.items()},
           "orphans": [{"file": k, "bytes": s} for k, s in orphans],
           "orphan_bytes": orphan_bytes,
           "single_ref": dict(single)}

    if a.delete and orphans:
        print(f"\n  --- 刪除 {len(orphans)} 個孤兒 ---")
        touched = set()
        for k, _ in orphans:
            p = simple / k
            try:
                p.unlink()
                touched.add(p.parent)
            except OSError as e:
                print(f"    ✗ {k}: {e}")
        # 重寫受影響的 index.html；整個目錄空掉就移除
        sys.path.insert(0, str(WORK))
        from merge_index import write_pkg_index, write_root_index
        removed_dirs = 0
        for d in sorted(touched):
            left = [f for f in d.iterdir() if f.suffix in (".whl", ".gz", ".zip")]
            if left:
                write_pkg_index(d, d.name)
            else:
                for f in d.iterdir():
                    f.unlink()
                d.rmdir()
                removed_dirs += 1
        n = write_root_index(simple)
        print(f"    刪除 {len(orphans)} 檔，重寫 {len(touched) - removed_dirs} 個 index.html，"
              f"移除 {removed_dirs} 個空目錄，根索引剩 {n} 套件")
        res["deleted"] = True
    elif orphans:
        print(f"\n  （只報告。要真的刪除請加 --delete）")

    if a.json:
        Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"\n  完整結果：{a.json}")


if __name__ == "__main__":
    main()
