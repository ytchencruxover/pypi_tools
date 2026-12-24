#!/usr/bin/env python3
"""套件組管理：給「要裝哪些套件」一個名字、一個內容雜湊、一份來源紀錄。

    pkgset.py init <name> --from <檔案> [--desc ...]
    pkgset.py list
    pkgset.py show <name>
    pkgset.py diff <name_a> <name_b>
    pkgset.py check <name> --lock <lock檔>

為什麼需要：
    現在的輸入是一張沒有名字的 pypi_list，而且**逐版被改過** ——
    解不出來的套件被直接從 requirements_<ver>.txt 拿掉
    （313 有 515 筆、314 剩 512、315 剩 476）。
    這把「你想要什麼」和「這個 Python 版本做得到什麼」混在一起，
    結果是：手動從 lock 移除的套件因為沒同步回輸入，重解時又復活
    （實測 tensorflow-estimator 就這樣回來過）。

    套件組只記錄**意圖**，與 Python 版本無關。
    哪些解不出來是**結果**，記在 solve 的 decisions 裡，不回寫輸入。

格式（sets/<name>/packages.txt）
    # 開頭為註解
    numpy                 單純要這個套件
    pandas==3.1.1         釘版（會成為 constraints 的 == 項）
    -tensorflow           明確排除（union 時仍會被排除，供差集語意使用）
    -r other-set          引用另一個套件組（預留，目前未實作展開）

輸出
    sets/<name>/packages.txt   套件組本體
    sets/<name>/meta.json      名稱、描述、建立時間、來源、sha256
"""
import argparse
import hashlib
import json
import re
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
SETS = WORK / "sets"
norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()


def parse(path):
    """回傳 (include{name:spec}, exclude{name}, refs[], 原始行數)。"""
    inc, exc, refs, n = {}, set(), [], 0
    for line in Path(path).read_text().splitlines():
        s = line.split("#", 1)[0].strip()
        if not s:
            continue
        n += 1
        if s.startswith("-r "):
            refs.append(s[3:].strip())
        elif s.startswith("-"):
            exc.add(norm(s[1:].strip()))
        elif "==" in s:
            a, b = s.split("==", 1)
            inc[norm(a)] = b.strip()
        else:
            inc[norm(s)] = None
    return inc, exc, refs, n


def content_hash(inc, exc, refs):
    """內容雜湊：對正規化後的集合計算，與行序、註解、空白無關。"""
    body = "\n".join(
        [f"+{k}=={v}" if v else f"+{k}" for k, v in sorted(inc.items())]
        + [f"-{k}" for k in sorted(exc)]
        + [f"r:{r}" for r in sorted(refs)])
    return hashlib.sha256(body.encode()).hexdigest()


def load(name):
    d = SETS / name
    if not (d / "packages.txt").exists():
        sys.exit(f"套件組不存在：{name}（{d}）")
    inc, exc, refs, _ = parse(d / "packages.txt")
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    return d, inc, exc, refs, meta


def save_meta(d, meta):
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))


def cmd_init(a):
    d = SETS / a.name
    if d.exists() and not a.force:
        sys.exit(f"已存在：{d}（--force 覆寫）")
    d.mkdir(parents=True, exist_ok=True)
    src = Path(a.source)
    lines, pinned = [], 0
    for raw in src.read_text().splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        # 支援三種來源：tab 分隔的 pypi_list、一行一名、lock 的 pkg==ver
        if "\t" in s:
            parts = s.split("\t")
            # 標頭可能帶空白填充（實測 pypi_list 是 "Package                       \tVersion"）
            if parts[0].strip().lower() in ("package", "name", "package_name"):
                continue
            if not parts[0].strip():
                continue
            lines.append(norm(parts[0].strip()))
        elif "==" in s:
            n, v = s.split("==", 1)
            lines.append(f"{norm(n)}=={v.strip()}" if a.keep_pins else norm(n))
            pinned += 1
        else:
            lines.append(norm(s))
    uniq = sorted(set(lines))
    header = [f"# 套件組：{a.name}"]
    if a.desc:
        header.append(f"# {a.desc}")
    header += [f"# 來源：{src}",
               f"# 建立：{time.strftime('%Y-%m-%d %H:%M:%S')}",
               "#",
               "# 這裡只記錄「要裝什麼」的意圖，與 Python 版本無關。",
               "# 某個版本解不出來的套件記在 solve 的 decisions，不要回寫到這裡。",
               ""]
    (d / "packages.txt").write_text("\n".join(header + uniq) + "\n")
    inc, exc, refs, _ = parse(d / "packages.txt")
    save_meta(d, {"name": a.name, "description": a.desc or "",
                  "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "source": str(src.resolve()),
                  "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
                  "packages": len(inc), "excludes": len(exc),
                  "sha256": content_hash(inc, exc, refs)})
    print(f"  建立 {d}")
    print(f"  {len(inc)} 個套件" + (f"（其中 {pinned} 個帶版本）" if pinned and a.keep_pins else "")
          + f"　sha {content_hash(inc, exc, refs)[:12]}")


def cmd_list(a):
    if not SETS.is_dir():
        print("  尚無套件組（用 pkgset.py init 建立）"); return
    rows = []
    for d in sorted(SETS.iterdir()):
        if (d / "packages.txt").exists():
            inc, exc, refs, _ = parse(d / "packages.txt")
            m = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
            drift = "" if m.get("sha256") == content_hash(inc, exc, refs) else "  ⚠ 已被修改"
            rows.append((d.name, len(inc), len(exc), content_hash(inc, exc, refs)[:12],
                         m.get("description", "")[:30], drift))
    if not rows:
        print("  尚無套件組"); return
    print(f"  {'名稱':<22}{'套件':>6}{'排除':>6}  {'sha':<14}說明")
    for n, i, e, h, desc, drift in rows:
        print(f"  {n:<22}{i:>6}{e:>6}  {h:<14}{desc}{drift}")


def cmd_show(a):
    d, inc, exc, refs, meta = load(a.name)
    print(f"  {a.name}　{len(inc)} 套件　{len(exc)} 排除　"
          f"sha {content_hash(inc, exc, refs)[:12]}")
    if meta.get("description"):
        print(f"  {meta['description']}")
    if meta.get("sha256") and meta["sha256"] != content_hash(inc, exc, refs):
        print(f"  ⚠ 內容已被修改（meta 記錄 {meta['sha256'][:12]}）")
    if refs:
        print(f"  引用：{', '.join(refs)}（尚未實作展開）")
    pins = {k: v for k, v in inc.items() if v}
    if pins:
        print(f"  釘版 {len(pins)}：" + ", ".join(f"{k}=={v}" for k, v in sorted(pins.items())[:8]))
    if exc:
        print(f"  排除：{', '.join(sorted(exc))}")
    if a.all:
        for k in sorted(inc):
            print(f"    {k}" + (f"=={inc[k]}" if inc[k] else ""))


def cmd_diff(a):
    _, ia, ea, _, _ = load(a.name_a)
    _, ib, eb, _, _ = load(a.name_b)
    only_a, only_b = sorted(set(ia) - set(ib)), sorted(set(ib) - set(ia))
    both = set(ia) & set(ib)
    pin_diff = [(k, ia[k], ib[k]) for k in sorted(both) if ia[k] != ib[k]]
    print(f"  {a.name_a}: {len(ia)} 套件    {a.name_b}: {len(ib)} 套件")
    print(f"  共有 {len(both)}　只在 {a.name_a}: {len(only_a)}　只在 {a.name_b}: {len(only_b)}"
          f"　釘版不同 {len(pin_diff)}")
    for title, items in ((f"只在 {a.name_a}", only_a), (f"只在 {a.name_b}", only_b)):
        if items:
            print(f"\n  --- {title}（{len(items)}）---")
            print("    " + "\n    ".join(
                " ".join(items[i:i + 6]) for i in range(0, len(items), 6)))
    if pin_diff:
        print(f"\n  --- 釘版不同（{len(pin_diff)}）---")
        for k, va, vb in pin_diff:
            print(f"    {k}  {va or '(未釘)'} → {vb or '(未釘)'}")


def write_set(name, inc, exc, refs, desc, provenance, force=False):
    """寫出一個新套件組。"""
    d = SETS / name
    if d.exists() and not force:
        sys.exit(f"已存在：{d}（--force 覆寫）")
    d.mkdir(parents=True, exist_ok=True)
    header = [f"# 套件組：{name}"]
    if desc:
        header.append(f"# {desc}")
    header += [f"# 產生：{time.strftime('%Y-%m-%d %H:%M:%S')}",
               f"# 來源：{provenance}",
               "#",
               "# 這裡只記錄「要裝什麼」的意圖，與 Python 版本無關。",
               ""]
    body = ([f"-r {r}" for r in sorted(refs)]
            + [f"{k}=={v}" if v else k for k, v in sorted(inc.items())]
            + [f"-{k}" for k in sorted(exc)])
    (d / "packages.txt").write_text("\n".join(header + body) + "\n")
    save_meta(d, {"name": name, "description": desc or "",
                  "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "provenance": provenance,
                  "packages": len(inc), "excludes": len(exc),
                  "sha256": content_hash(inc, exc, refs)})
    print(f"  建立 {d}")
    print(f"  {len(inc)} 套件　{len(exc)} 排除　sha {content_hash(inc, exc, refs)[:12]}")


def cmd_union(a):
    """聯集：合併多個套件組的意圖。釘版衝突必須明確處理。"""
    inc, exc, refs, src = {}, set(), [], []
    pin_conflict = []
    for name in a.names:
        _, i, e, r, _ = load(name)
        src.append(name)
        for k, v in i.items():
            if k in inc and inc[k] and v and inc[k] != v:
                pin_conflict.append((k, inc[k], v))
                if a.prefer == "newer":
                    try:
                        from packaging.version import Version
                        inc[k] = max(inc[k], v, key=Version)
                    except Exception:
                        inc[k] = v
                elif a.prefer == "last":
                    inc[k] = v
                # prefer == "first" 就保留原值
            elif k not in inc or (v and not inc[k]):
                inc[k] = v
        exc |= e
        refs += [x for x in r if x not in refs]
    # 被某一組排除、卻被另一組明確要求 —— 必須讓使用者知道
    clash = sorted(exc & set(inc))
    print(f"  聯集 {' + '.join(a.names)}")
    for name in a.names:
        _, i, _, _, _ = load(name)
        print(f"    {name}: {len(i)} 套件")
    print(f"  結果 {len(inc)} 套件")
    if pin_conflict:
        print(f"\n  ⚠ 釘版衝突 {len(pin_conflict)} 筆（策略 --prefer {a.prefer}）：")
        for k, va, vb in pin_conflict:
            print(f"    {k}  {va} vs {vb} → {inc[k]}")
        if a.prefer is None:
            sys.exit("  釘版衝突未處理。加 --prefer newer|first|last 指定策略")
    if clash:
        print(f"\n  ⚠ 下列套件被某一組排除、卻被另一組要求：{', '.join(clash)}")
        if not a.allow_clash:
            sys.exit("  請用 --allow-clash 確認（排除會勝出，該套件不會進 lock）")
        for k in clash:
            inc.pop(k, None)
    write_set(a.out, inc, exc, refs, a.desc or f"聯集：{' + '.join(a.names)}",
              f"union({', '.join(src)})", a.force)


def cmd_subtract(a):
    """差集：從 A 的頂層需求移除 B 的套件。

    注意語意：預設只移除「頂層需求」。若 B 的某個套件同時是 A 的遞移相依，
    重解後它仍會出現在 lock —— 這是正確的，因為 A 需要它。
    要強制它不出現，用 --hard（寫成 `-pkg` 排除，重解時若真的需要會解析失敗）。
    """
    _, ia, ea, ra, _ = load(a.name_a)
    _, ib, _, _, _ = load(a.name_b)
    removed = sorted(set(ia) & set(ib))
    inc = {k: v for k, v in ia.items() if k not in ib}
    exc = set(ea)
    if a.hard:
        exc |= set(removed)
    print(f"  差集 {a.name_a} - {a.name_b}")
    print(f"    {a.name_a}: {len(ia)} 套件    {a.name_b}: {len(ib)} 套件")
    print(f"    移除 {len(removed)} 個頂層需求 → 剩 {len(inc)}")
    if removed:
        print("    " + "\n    ".join(
            " ".join(removed[i:i + 6]) for i in range(0, len(removed), 6)))
    print(f"\n  {'已寫成硬排除（-pkg）' if a.hard else '只移除頂層需求'} —— "
          f"{'重解時若仍被需要會解析失敗' if a.hard else '若仍是 A 的遞移相依，重解後會留在 lock'}")
    write_set(a.out, inc, exc, ra,
              a.desc or f"差集：{a.name_a} - {a.name_b}"
              + ("（硬排除）" if a.hard else ""),
              f"subtract({a.name_a}, {a.name_b}, hard={a.hard})", a.force)


def cmd_intersect(a):
    _, ia, ea, ra, _ = load(a.name_a)
    _, ib, _, _, _ = load(a.name_b)
    both = sorted(set(ia) & set(ib))
    inc = {k: (ia[k] or ib[k]) for k in both}
    print(f"  交集 {a.name_a} ∩ {a.name_b}：{len(both)} 套件")
    write_set(a.out, inc, set(ea), ra,
              a.desc or f"交集：{a.name_a} ∩ {a.name_b}",
              f"intersect({a.name_a}, {a.name_b})", a.force)


def cmd_pin(a):
    """調整釘版 —— 升版／降版就是改這裡，再重解。"""
    d, inc, exc, refs, meta = load(a.name)
    changed = []
    for spec in a.specs:
        if "==" in spec:
            k, v = spec.split("==", 1)
        elif "=" in spec:
            k, v = spec.split("=", 1)
        else:
            sys.exit(f"格式錯誤：{spec}（應為 pkg==version 或 pkg=version）")
        k, v = norm(k), v.strip()
        if k not in inc and not a.add:
            sys.exit(f"{k} 不在套件組中（--add 可新增）")
        changed.append((k, inc.get(k), v))
        inc[k] = v
    for k, old, new in changed:
        arrow = "新增" if old is None and k not in inc else ("未釘" if old is None else old)
        print(f"  {k}: {arrow} → {new}")
    tgt = a.out or a.name
    write_set(tgt, inc, exc, refs,
              a.desc or meta.get("description", ""),
              f"pin({a.name}, {' '.join(a.specs)})", force=True)
    print(f"\n  下一步：solve 重解後用 lockdiff 取得「只要更新的套件組」")


def cmd_unpin(a):
    d, inc, exc, refs, meta = load(a.name)
    for name in a.packages:
        k = norm(name)
        if k in inc and inc[k]:
            print(f"  {k}: {inc[k]} → 未釘")
            inc[k] = None
        else:
            print(f"  {k}: 本來就沒釘")
    write_set(a.out or a.name, inc, exc, refs,
              meta.get("description", ""),
              f"unpin({a.name}, {' '.join(a.packages)})", force=True)


def cmd_check(a):
    _, inc, exc, refs, meta = load(a.name)
    lock = {}
    for line in Path(a.lock).read_text().splitlines():
        s = line.strip()
        if "==" in s and not s.startswith("#"):
            n, v = s.split("==", 1)
            lock[norm(n)] = v.split()[0]
    missing = sorted(set(inc) - set(lock))
    leaked = sorted(exc & set(lock))
    pin_bad = [(k, inc[k], lock[k]) for k in sorted(set(inc) & set(lock))
               if inc[k] and lock[k] != inc[k]]
    print(f"  套件組 {a.name}（{len(inc)} 意圖）vs lock（{len(lock)} 筆）")
    print(f"    意圖中但 lock 沒有：{len(missing)}")
    print(f"    已排除卻出現在 lock：{len(leaked)}")
    print(f"    釘版不符：{len(pin_bad)}")
    if missing and a.verbose:
        print("    " + ", ".join(missing))
    for k in leaked:
        print(f"    ⚠ {k}=={lock[k]} —— 套件組標記排除，卻在 lock 裡")
    for k, want, got in pin_bad:
        print(f"    ⚠ {k}：套件組釘 {want}，lock 是 {got}")
    print(f"\n  （lock 比意圖少是正常的 —— 該 Python 版本解不出來的會被移除，"
          f"原因看 solve 的 decisions）")
    sys.exit(0 if not (leaked or pin_bad) else 2)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("name")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--desc"); p.add_argument("--force", action="store_true")
    p.add_argument("--keep-pins", action="store_true",
                   help="來源是 lock 時保留 ==版本")
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser("list"); p.set_defaults(fn=cmd_list)
    p = sub.add_parser("show"); p.add_argument("name")
    p.add_argument("--all", action="store_true"); p.set_defaults(fn=cmd_show)
    p = sub.add_parser("diff"); p.add_argument("name_a"); p.add_argument("name_b")
    p.set_defaults(fn=cmd_diff)
    p = sub.add_parser("union"); p.add_argument("names", nargs="+")
    p.add_argument("--out", required=True); p.add_argument("--desc")
    p.add_argument("--force", action="store_true")
    p.add_argument("--prefer", choices=["newer", "first", "last"],
                   help="釘版衝突時的取捨策略")
    p.add_argument("--allow-clash", action="store_true",
                   help="允許「一組排除、另一組要求」的情況（排除勝出）")
    p.set_defaults(fn=cmd_union)
    p = sub.add_parser("subtract"); p.add_argument("name_a"); p.add_argument("name_b")
    p.add_argument("--out", required=True); p.add_argument("--desc")
    p.add_argument("--force", action="store_true")
    p.add_argument("--hard", action="store_true",
                   help="寫成硬排除（-pkg），重解時若仍被需要會失敗")
    p.set_defaults(fn=cmd_subtract)
    p = sub.add_parser("intersect"); p.add_argument("name_a"); p.add_argument("name_b")
    p.add_argument("--out", required=True); p.add_argument("--desc")
    p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_intersect)
    p = sub.add_parser("pin"); p.add_argument("name"); p.add_argument("specs", nargs="+")
    p.add_argument("--out"); p.add_argument("--desc")
    p.add_argument("--add", action="store_true", help="允許新增不在組裡的套件")
    p.set_defaults(fn=cmd_pin)
    p = sub.add_parser("unpin"); p.add_argument("name"); p.add_argument("packages", nargs="+")
    p.add_argument("--out"); p.set_defaults(fn=cmd_unpin)
    p = sub.add_parser("check"); p.add_argument("name")
    p.add_argument("--lock", required=True); p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_check)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
