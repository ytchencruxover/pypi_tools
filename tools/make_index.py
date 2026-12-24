#!/usr/bin/env python3
"""為 simple/ 樹產生 PEP 503 靜態 index.html。
產生後不再依賴 nginx autoindex，且能直接用 file:// 當 index-url 離線安裝。"""
import hashlib
import sys
from pathlib import Path

HTML = ('<!DOCTYPE html>\n<html><head><meta name="pypi:repository-version" '
        'content="1.0"><title>{title}</title></head>\n<body>\n{links}\n</body></html>\n')


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(root):
    root = Path(root)
    pkgs = sorted(d for d in root.iterdir() if d.is_dir())

    for d in pkgs:
        links = []
        for f in sorted(d.iterdir()):
            if f.name == "index.html":
                continue
            # 帶上 hash fragment，pip 會據此驗證下載完整性
            links.append(f'<a href="{f.name}#sha256={sha256(f)}">{f.name}</a><br/>')
        (d / "index.html").write_text(
            HTML.format(title=f"Links for {d.name}", links="\n".join(links)))
        print(f"  {d.name}/index.html  ({len(links)} 個檔案)")

    # 根索引：列出所有套件
    links = "\n".join(f'<a href="{d.name}/">{d.name}</a><br/>' for d in pkgs)
    (root / "index.html").write_text(HTML.format(title="Simple index", links=links))
    print(f"\n根索引 index.html（{len(pkgs)} 個套件）")


if __name__ == "__main__":
    main(sys.argv[1])
