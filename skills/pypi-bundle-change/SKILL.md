---
name: pypi-bundle-change
description: >
  Change an existing offline PyPI bundle: upgrade or downgrade packages, merge
  or subtract package sets, diff two locks, and garbage-collect the index. Use
  for "upgrade numpy in the bundle", "merge these two package sets", "what
  changes if I bump X", "clean up the index", "升版", "差集", "聯集",
  /pypi-bundle-change. To build a bundle from scratch use pypi-bundle.
---

# Change an offline PyPI bundle

Upgrade, downgrade, union and subtract are **one pipeline**:

```
change the input → re-solve → diff the locks → apply the index delta
```

You cannot derive the output delta from the input delta. Resolution is global:
one package moves and the resolver may shift unrelated versions, because every
package gets exactly one version across the closure. So **always re-solve**,
and let `lockdiff.py` tell you what actually changed.

Never merge two locks directly.

## 1. Change the input

### Upgrade or downgrade

Same command; only the version differs.

```bash
tools/pkgset.py pin <base set> numpy==2.5.5 pandas==3.1.2 --out <new set>
```

### Union

```bash
tools/pkgset.py union A B --out C [--prefer newer|first|last] [--allow-clash]
```

Pin conflicts are **not** resolved silently:

```
⚠ 釘版衝突 1 筆：pandas  3.1.1 vs 3.0.6
釘版衝突未處理。加 --prefer newer|first|last 指定策略
```

"Excluded in one set, required in the other" also stops, and needs
`--allow-clash` (the exclusion wins).

### Subtract

```bash
tools/pkgset.py subtract A B --out C          # default
tools/pkgset.py subtract A B --out C --hard   # hard exclude
```

**The two modes are not interchangeable.** Measured on `viz` (numpy, pandas,
scipy, matplotlib, seaborn, plotly) minus `ml` (torch, torchvision,
transformers, numpy):

| mode | after re-solve | |
|---|---|---|
| default | **16 packages, numpy still there** | Only the top-level requirement goes. `matplotlib`/`pandas`/`scipy` need numpy, so it stays as a transitive dependency — this is correct |
| `--hard` | **3 packages**: `plotly` `narwhals` `packaging` | Written as an unsatisfiable constraint. Everything needing numpy is removed with it |

`--hard` names who wanted the excluded package:

```
Because only numpy<=2.6.0rc1 is available and pandas>=3.0.6,<=3.1.1
depends on numpy>=99999, we can conclude that pandas cannot be used
```

**Start with the default.** Use `--hard` only when the package must not appear
at all, and expect the collateral removals.

## 2. Re-solve

```bash
tools/solve.py <ver> --set <new set> --fix
```

**Accept when both post-check numbers are zero.** Same rules as building from
scratch — see the `pypi-bundle` skill.

## 3. Diff

```bash
tools/lockdiff.py <old lock> <new lock> --index <index> --explain --json delta.json
```

This is the "what actually changed" answer: `added` / `removed` / `upgraded` /
`downgraded` / `unchanged`, plus which files the index is missing and which
become candidates for deletion.

`--explain` asks PyPI why each removal happened, and the reasons differ:

```
only ships sdist (--no-build cannot resolve it, add it back by hand)
that version is unusable, newest usable is X
that version is available → dependency conflict or the top-level requirement went
```

**Read this before touching the index.** An upgrade can take a chain with it.
Measured, bumping `scikit-learn` 1.9.1 → 1.10.0:

```
sklearn-compat==0.1.6 depends on scikit-learn>=1.2,<1.10
→ 12 packages lost: causal-learn dowhy imbalanced-learn imblearn librosa
   metric-learn mlxtend pyod shap sklearn-compat tslearn …
```

Those 12 **do not cap scikit-learn themselves** (`imbalanced-learn` allows
`<2,>=1.4.2`). One package, `sklearn-compat`, blocks the whole chain.

The conservative version of the same change (pandas + transformers only) lost
nothing: 542 packages, 554/555 imports, against 557 and 571/572 before.

## 4. Fetch the delta

Download the files `lockdiff` lists under `need_download`, then merge:

```bash
docker run --rm -v "<stage>:/stage" -v "<index>:/simple" \
  -v "$PWD/tools/merge_index.py:/merge_index.py:ro" \
  python:3.13-slim python3 /merge_index.py /stage /simple
```

Via a container because the index files are owned by root.

## 5. Verify

```bash
tools/verify.py <ver> --index <index> --lock <new lock>
```

Resolution guarantees **declared** compatibility. A package can declare
`>=1.4.2` and still break on 1.10 — only installing and importing shows that.
A minor bump (1.9 → 1.10) carries more risk than a patch bump.

Compare the import counts against the previous lock, not just against zero.

## 6. Index cleanup〔optional〕

```bash
# report first
tools/refcount.py --index <index> --lock <lock1>:313 --lock <lock2>:314 --lock <lock3>:315
# only then
tools/refcount.py --index <index> --lock ... --delete
```

A file counts as referenced only when **all three** hold:

1. the package appears in some lock
2. the file's version equals the pinned version
3. the file's tag is compatible with that lock's Python

Matching on name or version alone is not enough — one version can have cp313,
cp314 and cp315 wheels, and for a 3.15 lock the other two are orphans.

**Orphans are not automatically waste.** Measured: three locks against a 15 GB
index leave 1211 orphans (7 GB), because the index holds the latest three
versions per package while each lock pins one. The extra versions are room to
move, not garbage. That is why `--delete` is off by default — its real use is
cleaning up *after* a subtract or a downgrade.

Deletion rewrites the affected `index.html` and removes empty directories;
measured, pip still installs from the pruned index.

## Output

1. What changed in the input (pins, union/subtract, which sets).
2. The lock diff: counts, then the removals **grouped by reason** — sdist-only
   and dependency-cascade are different problems.
3. For an upgrade: the cost. Name the package that blocks a chain, not just the
   list of casualties.
4. Install and import results, compared against the previous lock.
5. Index delta: what to download, what became orphaned, whether you deleted it.
6. A recommendation when there is a cheaper option — a conservative subset of
   an upgrade often costs nothing while the full one loses packages.
