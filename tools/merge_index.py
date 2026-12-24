#!/usr/bin/env python3
"""把暫存區的 wheel/sdist 增量併入既有的 PEP 503 索引。

與 make_simple.py 的差別：那支會 rmtree 重建整棵樹，這支是增量——
13 GB 的索引不該為了加 185 個檔而整個重排。

每個套件目錄的 index.html 由該目錄實際內容重新產生（含 sha256 片段），
根索引只在新增套件時才改動。
"""
import hashlib, os, re, shutil, sys
from pathlib import Path

norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()

def dist_name(fn):
    if fn.endswith(".whl"):
        return fn.split("-")[0]
    for e in (".tar.gz", ".zip"):
        if fn.endswith(e):
            return fn[: -len(e)].rsplit("-", 1)[0]
    return None

def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

def write_pkg_index(d: Path, name: str):
    files = sorted(f for f in os.listdir(d)
                   if f.endswith((".whl", ".tar.gz", ".zip")))
    lines = ['<!DOCTYPE html>',
             '<html><head><meta name="pypi:repository-version" content="1.0">'
             f'<title>Links for {name}</title></head>',
             '<body>']
    for f in files:
        lines.append(f'<a href="{f}#sha256={sha256(d / f)}">{f}</a><br/>')
    lines += ['</body>', '</html>', '']
    (d / "index.html").write_text("\n".join(lines))
    return len(files)

def write_root_index(S: Path):
    pkgs = sorted(d for d in os.listdir(S) if (S / d).is_dir())
    lines = ['<!DOCTYPE html>',
             '<html><head><meta name="pypi:repository-version" content="1.0">'
             '<title>Simple index</title></head>', '<body>']
    for p in pkgs:
        lines.append(f'<a href="{p}/">{p}</a><br/>')
    lines += ['</body>', '</html>', '']
    (S / "index.html").write_text("\n".join(lines))
    return len(pkgs)

def main(stage, simple):
    stage, S = Path(stage), Path(simple)
    touched, moved, new_pkgs, dup = set(), 0, [], 0
    for f in sorted(os.listdir(stage)):
        if not f.endswith((".whl", ".tar.gz", ".zip")):
            continue
        dn = dist_name(f)
        if not dn:
            print(f"  ! 無法判定套件名: {f}"); continue
        d = S / norm(dn)
        if not d.exists():
            d.mkdir(parents=True); new_pkgs.append(norm(dn))
        if (d / f).exists():
            dup += 1; os.remove(stage / f); continue
        shutil.move(str(stage / f), str(d / f))
        moved += 1
        touched.add((d, norm(dn)))
    for d, name in sorted(touched):
        write_pkg_index(d, name)
    n = write_root_index(S)
    print(f"  移入 {moved} 檔（重複跳過 {dup}）")
    print(f"  重寫 {len(touched)} 個套件的 index.html")
    print(f"  新增套件目錄 {len(new_pkgs)}: {new_pkgs}")
    print(f"  根索引共 {n} 個套件")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
