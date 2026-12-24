---
name: pypi-bundle
description: >
  Build an offline PyPI index from a package list: resolve dependencies, fetch
  wheels, generate the PEP 503 index, and verify by installing and importing
  everything with no network. Use for "build an offline bundle", "make a pypi
  mirror", "offline pip index", "air-gapped python packages", "離線套件",
  /pypi-bundle. For upgrades, set operations or index cleanup use
  pypi-bundle-change instead.
---

# Offline PyPI bundle

Produce an index that installs with no network. Every step has an acceptance
check — **do not move on when it fails**, the later steps will not tell you
what broke.

Tools live in `tools/`. Run `./bootstrap.sh` once (installs `uv` and
`packaging` into `.tools/`, which `/tmp` would wipe).

## Before you start

Check disk. The full flow needs, at peak:

| | |
|---|---|
| index (586 packages × 3 Python versions) | 15 GB |
| one install verification | 10–13 GB |
| packing into an image | 30 GB |

Run one verification at a time and remove the container before the next.

## 1. Package set

```bash
tools/pkgset.py init <name> --from <list> --desc "<what this is>"
```

Takes a tab-separated list (`name\tversion`, header skipped), one name per
line, or a lock file (`--keep-pins` keeps the versions).

**Accept when** `tools/pkgset.py list` shows it with the expected count.

A package set records **what you want**, not what a given Python version can
do. Packages that fail to resolve are a *result* — `solve.py` records them in
decisions. **Never write that back into the set.** Doing so is how a removed
package came back on the next solve.

## 2. Resolve

```bash
tools/solve.py <313|314|315> --set <name> --fix
```

**Accept when both numbers are zero:**

```
④ 解後驗證（N 筆）
  Requires-Python 排除 3.X：0
  無可用 wheel 且非純 sdist：0
```

Always pass `--fix`. `uv pip compile --python-version X` picks wheels by tag
but **does not filter on `requires-python`** — the lock can contain packages
that declare the target version unsupported, uv reports success, and
`pip install` is where it fails. `--fix` feeds the check back into the loop.

Packages with no version window get the latest three from PyPI. Watch for:

```
⚠ N 個套件的可用版本遠落後於上游最新 —— 該套件可能已停止支援新 Python
  gensim  可用最新 0.10.1  上游最新 4.4.0
```

That package stopped supporting new Python; the "latest usable" is a decade
old. Decide: exclude it in the set (`-gensim`), or accept the old version.
Ignoring this silently ships 2014 code.

`--no-build` drops packages that ship only sdists (~16 of them: `jieba`,
`minisom`, `snownlp`, `openai-whisper`…). They are **pure Python** and need no
compiler on the target. **Add them back to the lock by hand** or the index
will be missing them.

Keep `solve_<name>_<ver>_decisions.json`. It is the only record of why a
package is not in the lock.

## 3. Download list〔optional〕

```bash
tools/gen_download_txt.py <existing index> /output/simple ./
```

Skip it for small sets and use `pip download -r lock.txt` instead; you lose
MD5 verification and parallelism.

**Accept when** the line count equals the lock count.

Directory names must be PEP 503 normalised (lowercase, `[-_.]+` → `-`). pip
only requests the normalised path, so `SQLAlchemy/` returns 404.

## 4. Fetch

```bash
docker run --rm -v "$PWD:/app" -v "<dest>/simple:/output/simple" -w /app \
  <downloader image> ./parallel_download.sh download_<ver>.txt 8
```

**Accept when** `Successfully downloaded: N/N files`, no `fail.txt`, and
`find <dest> -type f -size 0` is empty.

The first column of `download.txt` is the path **inside the container**
(`/output/simple/<pkg>`), so mount `<dest>/simple:/output/simple`. Mounting
`<dest>:/output/simple` loses the `simple/` level and pip will not find
anything later.

Files land owned by **root**. To clean or add to them later:

```bash
docker run --rm -v "<dest>:/t" alpine sh -c 'rm -rf /t/simple'
```

## 5. Index〔required for file://〕

```bash
tools/make_index.py <dest>/simple                    # full rebuild
# or, when adding to a large existing index:
docker run --rm -v "<stage>:/stage" -v "<dest>/simple:/simple" \
  -v "$PWD/tools/merge_index.py:/merge_index.py:ro" \
  python:3.13-slim python3 /merge_index.py /stage /simple
```

**Accept when** `index.html` count = package directories + 1, and the links
carry `#sha256=`.

| access | needs index.html |
|---|---|
| nginx with `autoindex on` | no — nginx generates the listing |
| `file://` | **yes** — without it pip finds nothing |

Use `merge_index.py` to add files. `make_index.py` does `rmtree` and rebuilds
the whole tree, which a 15 GB index should not do for a few new files.

## 6. Verify〔do not skip〕

```bash
tools/verify.py <ver> --index <dest>/simple --lock <lock> --out ./verify_out
```

**Accept when:**

```
pip install rc=0
installed N / lock N        (equal)
pip check: No broken requirements found.
```

Known and acceptable import failures:

- `pyreadline3` — Windows console only, always fails on Linux
- `keras` on 3.14 only — no tensorflow there; needs `KERAS_BACKEND=torch`

Anything else is a real problem.

Eight packages dlopen system libraries at import time — **pip installs them
fine and the import still fails**: `lightgbm`→`libgomp1`,
`pyodbc`→`unixodbc`, `opencv-python`→`libxcb1`+`libgl1`,
`qtpy`/`qtawesome`/`superqt`→`libglib2.0-0t64`+`libgl1`, `gitpython`→`git`.
`verify.py` installs them from `PYPI_BUNDLE_DEBS`; it only warns when that
directory is missing.

The `qtpy` error says "No Qt bindings could be found", which misleads —
`PyQt5` imports fine, glib and GL are what is missing. **No X11 or DISPLAY
needed.**

This step runs **before** packaging. A failure here costs nothing; finding it
after building an image costs 30 GB of peak disk and several minutes.

## 7. Pack〔optional〕

```bash
cd <dest> && zip -0 -qr pypi_modules.zip simple/
```

**Accept when** `unzip -l` shows `simple/` as the top entry and `unzip -t`
reports no errors.

Pack from the parent so the top level is `simple/` — packing inside it loses a
level and the mounted URL becomes `/<pkg>/` instead of `/simple/<pkg>/`.

`-0` because wheels are already compressed; measured ratio is 99.8%.

## 8. Deployment check〔optional〕

Serve the unpacked index with nginx and run step 6 again against the HTTP URL
from an `--internal` network, so nothing can reach pypi.org.

`8081:80` maps **host 8081 to container 80**. Containers on the same network
use the service name and **port 80**; 8081 exists only on the host.

## Output

Report, in this order:

1. Lock count per Python version, and what was removed with the reason
   (sdist-only, no usable wheel, dependency conflict — they are different).
2. The two post-check numbers.
3. Install result: `pip rc`, installed vs lock, `pip check`.
4. Import failures, separating known ones from real problems.
5. Anything you did not verify, and what it would take to verify it.

Resolution guarantees **declared** compatibility — `pip check` only means the
version ranges agree. A package can declare `>=1.4.2` and still break on 1.10.
The import test catches load failures but not an API that was removed while
the import still works. Say so rather than implying the bundle is proven.
