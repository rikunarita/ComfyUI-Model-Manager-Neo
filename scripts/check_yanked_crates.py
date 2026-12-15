#!/usr/bin/env python3
"""Fail when a committed Cargo.lock pins a crate version that crates.io yanked.

Why this exists
---------------
A yanked version stays *installable* while a committed lockfile names it, so
nothing in the existing gates noticed that `serde` / `serde_core` /
`serde_derive` **1.0.229** were withdrawn from crates.io on 2026-12-08
(serde-rs/serde#3088 — a rust-version mismatch between `serde` and
`serde_derive`, not a security defect) while both committed locks still pinned
them at the dev tip on 2026-12-14:

* `osv-scanner` (Security / osv-full) answers vulnerability advisories only —
  a yank is not an advisory, so it stayed green;
* `cargo` itself accepts a yanked version that the lock already names, so
  `cargo build --locked` / `cargo check --locked` stayed green;
* Dependabot does propose the replacement, but this repository sets a
  7-day `cooldown` on every ecosystem, so a version published on the Monday
  before a weekly run is not even eligible until the run *after* next — up to
  two weeks of shipping inputs that a fresh resolve would not reproduce.

The damage is concrete even without an advisory: a fresh resolve picks a
different tree than the one that was built and tested, and every yank-aware
policy gate (`cargo audit`, `cargo deny` with `yanked = "deny"`) reports it.

What it does
------------
Reads the committed lockfiles (argv, defaulting to the two this repository
carries: the shipped workspace and the separate cargo-fuzz workspace), pulls
`(name, version)` pairs, and asks the **crates.io sparse index**
(`https://index.crates.io/…`) — the same registry cargo itself reads, and the
only one reachable without an API token from restricted networks. It prints
every yanked pin and exits 1.

Failure policy (deliberate, mirrors the `uv audit` observation slot in ci.yml)
----------------------------------------------------------------------------
* a definitive `yanked: true` answer  -> **blocking** (exit 1);
* an unreachable index / bad payload  -> **non-blocking** warning (exit 0).
  A network outage must not turn the Security workflow red, and a red gate that
  cries wolf gets disabled — but a confirmed yank always fails.

Offline use (tests)
-------------------
`--index-dir DIR` reads `<DIR>/<sparse-path>` files instead of the network, so
`tests/test_yanked_crate_gate.py` pins the parsing and the decision table
without touching the network. `--json PATH` writes a machine-readable report.

Stdlib only: this repository's `scripts/` tooling stays dependency-free (see
scripts/pgo/README.md for the same rule).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The default scan surface: both committed Cargo.lock files. The fuzz
#: workspace is a SEPARATE workspace with its own lock, invisible to the
#: shipped one — tests/test_distribution.py
#: .test_fuzz_lock_matches_the_workspace_lock keeps the crates the two graphs
#: share equal, and this script keeps both free of yanked pins.
DEFAULT_LOCKS = (
    "native/Cargo.lock",
    "native/crates/znn-codec/fuzz/Cargo.lock",
)

INDEX_BASE = "https://index.crates.io"
USER_AGENT = "ComfyUI-Model-Manager-Neo/check-yanked-crates"
#: crates.io's sparse index is a static CDN; three attempts absorb a transient
#: 5xx without turning a network blip into a red gate. The retries are
#: immediate on purpose — this gate only ever downgrades a transport failure to
#: a warning, so keeping the step short matters more than spacing the attempts.
ATTEMPTS = 3
TIMEOUT = 30.0


def sparse_path(name: str) -> str:
    """The crates.io sparse-index path of a crate (the documented layout).

    1 char -> `1/<name>`, 2 -> `2/<name>`, 3 -> `3/<first>/<name>`,
    4+ -> `<first two>/<second two>/<name>`. All lower-cased.
    """
    n = name.lower()
    if len(n) == 1:
        return f"1/{n}"
    if len(n) == 2:
        return f"2/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def parse_lock(text: str) -> list[tuple[str, str]]:
    """Every `(name, version)` package entry of a Cargo.lock.

    A deliberately small parser (no TOML dependency): a v3/v4 lock writes each
    package as a `[[package]]` block with `name = "…"` and `version = "…"`
    lines. A block without a `source` is a path member of this workspace — it
    has no registry record and nothing can be yanked under it, so it is
    skipped. Version-less blocks (the lock's own header) are skipped too.
    """
    packages: list[tuple[str, str]] = []
    name: str | None = None
    version: str | None = None
    has_source = False

    def flush() -> None:
        nonlocal name, version, has_source
        if name is not None and version is not None and has_source:
            packages.append((name, version))
        name, version, has_source = None, None, False

    for raw in text.splitlines():
        line = raw.strip()
        if line == "[[package]]":
            flush()
            continue
        if line.startswith("[") and not line.startswith("[["):
            # a table header ([metadata], [package.dependencies], …): the
            # current package block is over
            flush()
            continue
        if line.startswith("name = "):
            name = line[len("name = ") :].strip().strip('"')
        elif line.startswith("version = "):
            version = line[len("version = ") :].strip().strip('"')
        elif line.startswith("source = "):
            has_source = True
    flush()
    return packages


def _index_records(payload: str) -> list[dict[str, object]]:
    """One JSON object per line (the sparse index's newline-delimited format)."""
    records: list[dict[str, object]] = []
    for line in payload.splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def yanked_versions(
    packages: Iterable[tuple[str, str]],
    fetch: Callable[[str], str] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Split `packages` into `(yanked pins, transport problems)`.

    `fetch(path) -> text` is injectable so the tests can run offline. A crate
    whose index record cannot be read lands in `problems`, NOT in `yanked`:
    "could not check" and "is yanked" are different answers and only the second
    one may fail the gate.
    """
    reader: Callable[[str], str] = fetch or _fetch_index
    yanked: list[tuple[str, str]] = []
    problems: list[str] = []
    cache: dict[str, dict[str, bool]] = {}
    for name, version in sorted(set(packages)):
        if name not in cache:
            try:
                payload = reader(sparse_path(name))
            except Exception as e:  # network, DNS, HTTP error, malformed payload
                problems.append(f"{name}: {e}")
                cache[name] = {}
                continue
            try:
                records = _index_records(payload)
            except ValueError as e:
                problems.append(f"{name}: index payload is not JSON ({e})")
                cache[name] = {}
                continue
            table = {str(r.get("vers")): bool(r.get("yanked", False)) for r in records}
            if not table:
                # A payload that parses but lists NO version is a truncated or
                # empty response, not "this crate has no versions". Left silent
                # it is a fail-open: `if not table: continue` below would drop
                # every pin of this crate without a word, and the gate would
                # report a clean bill of health for crates it never checked.
                # "could not check" is a warning, and a warning is honest.
                problems.append(f"{name}: index payload carries no version records")
            cache[name] = table
        table = cache[name]
        if not table:
            continue  # already recorded as a problem
        if version not in table:
            # A locked version the index no longer lists at all: crates.io
            # removes yanked records from the sparse index after a while, which
            # is a stronger statement than `yanked: true`.
            yanked.append((name, version))
            problems.append(f"{name} {version}: not present in the sparse index any more")
        elif table[version]:
            yanked.append((name, version))
    return yanked, problems


def _fetch_index(path: str) -> str:
    # S310 is triaged per site (see the [tool.ruff.lint] note in pyproject.toml):
    # the URL is a literal `https://index.crates.io/` prefix plus `path`, and
    # `path` comes from sparse_path() over crate names read out of THIS
    # repository's own committed lockfiles — no `file:`/custom scheme, no
    # caller-controlled scheme, no user input. The offline test path never
    # reaches this function (it injects a reader instead).
    url = f"{INDEX_BASE}/{path}"
    last: Exception | None = None
    for _ in range(ATTEMPTS):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
                return response.read().decode("utf-8", "replace")
        except Exception as e:  # urllib raises a dozen different shapes
            last = e
    raise RuntimeError(f"index unreachable after {ATTEMPTS} attempts: {last}")


def _file_fetcher(index_dir: Path) -> Callable[[str], str]:
    def fetch(path: str) -> str:
        candidate = index_dir / path
        if not candidate.is_file():
            raise FileNotFoundError(f"no index record at {candidate}")
        return candidate.read_text(encoding="utf-8", errors="replace")

    return fetch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "locks",
        nargs="*",
        default=list(DEFAULT_LOCKS),
        help="Cargo.lock files to scan (default: both committed locks)",
    )
    parser.add_argument("--index-dir", type=Path, default=None, help="offline sparse-index fixture")
    parser.add_argument("--json", type=Path, default=None, help="write a machine-readable report here")
    args = parser.parse_args(argv)

    locks = [Path(p) for p in (args.locks or DEFAULT_LOCKS)]
    packages: list[tuple[str, str, Path]] = []
    missing: list[str] = []
    for lock in locks:
        path = lock if lock.is_absolute() else REPO_ROOT / lock
        if not path.is_file():
            missing.append(str(path))
            continue
        for name, version in parse_lock(path.read_text(encoding="utf-8", errors="replace")):
            packages.append((name, version, path))

    fetch = _file_fetcher(args.index_dir) if args.index_dir else None
    yanked, problems = yanked_versions([(n, v) for n, v, _ in packages], fetch)
    yanked_set = set(yanked)

    print(
        f"check_yanked_crates: scanned {len({(n, v) for n, v, _ in packages})} pinned crates "
        f"across {len(locks) - len(missing)} lockfile(s)"
    )
    for path in missing:
        print(f"  WARNING: lockfile not found: {path}", file=sys.stderr)
    for name, version in sorted(yanked_set):
        where = ", ".join(str(p) for n, v, p in packages if (n, v) == (name, version))
        print(f"  YANKED: {name} {version} — pinned in {where}", file=sys.stderr)
    unique_problems = sorted(set(problems))
    for problem in unique_problems:
        print(f"  WARNING: could not fully check {problem}", file=sys.stderr)

    if args.json is not None:
        args.json.write_text(
            json.dumps(
                {
                    "scanned": len({(n, v) for n, v, _ in packages}),
                    "yanked": [{"name": n, "version": v} for n, v in sorted(yanked_set)],
                    "problems": unique_problems,
                    "missing_locks": missing,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    if yanked_set:
        print(
            f"check_yanked_crates: FAILED — {len(yanked_set)} yanked pin(s). "
            "Fix with `cargo update -p <crate> --precise <newest non-yanked>` in "
            "EVERY workspace that pins it (native/ and native/crates/znn-codec/fuzz/).",
            file=sys.stderr,
        )
        return 1
    if missing:
        # A lockfile the script was told to scan but cannot find is a broken
        # invocation (a renamed path), not a clean bill of health.
        print("check_yanked_crates: FAILED — a lockfile to scan is missing.", file=sys.stderr)
        return 1
    if unique_problems:
        print("check_yanked_crates: PASSED with warnings (index unreachable for some crates).")
        return 0
    print("check_yanked_crates: PASSED — no yanked pins.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
