"""The yanked-crate gate (scripts/check_yanked_crates.py) + the pin it protects.

Why this file exists: crates.io withdrew ``serde`` / ``serde_core`` /
``serde_derive`` **1.0.229** on 2026-12-08 (serde-rs/serde#3088 — a
rust-version mismatch between ``serde`` and ``serde_derive``, NOT a security
defect) while BOTH committed Cargo.lock files still pinned them. Nothing in the
existing gates could see that:

* ``osv-scanner`` answers vulnerability advisories only — a yank is not one;
* ``cargo`` accepts a yanked version that a committed lock already names, so
  ``--locked`` builds and checks stayed green;
* Dependabot would propose the replacement, but this repository's 7-day
  ``cooldown`` on every ecosystem makes a Monday-published version ineligible
  until the run after next.

Two layers, both pinned here:

1. the GATE — offline, fixture-driven: the sparse-index path layout, the lock
   parser, and the whole decision table (confirmed yank blocks, an unreachable
   index only warns, a missing lockfile blocks). The fixture keeps the suite
   network-free; the real index is what CI reads.
2. the PIN — the exact defect, permanently, without any network: neither
   committed lock may name the 2026-12-08 yanked serde family.
"""

from __future__ import annotations

import importlib.util
import json
import sys

import pytest
from harness import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "check_yanked_crates.py"
_spec = importlib.util.spec_from_file_location("check_yanked_crates", _SCRIPT)
assert _spec and _spec.loader
_gate = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("check_yanked_crates", _gate)
_spec.loader.exec_module(_gate)

WS_LOCK = REPO_ROOT / "native" / "Cargo.lock"
FUZZ_LOCK = REPO_ROOT / "native" / "crates" / "znn-codec" / "fuzz" / "Cargo.lock"

#: The crates.io yank of 2026-12-08. serde-rs/serde#3088; 1.0.230 (published the
#: same day, rust-version 1.71) is the replacement and is NOT yanked.
YANKED_SERDE = "1.0.229"
SERDE_FAMILY = ("serde", "serde_core", "serde_derive")


# ---------------------------------------------------------------------------
# the permanent pin (no network)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("lock", [WS_LOCK, FUZZ_LOCK], ids=["workspace", "fuzz"])
def test_no_committed_lock_pins_the_yanked_serde_family(lock):
    """Neither committed Cargo.lock may name serde/serde_core/serde_derive
    1.0.229. This is the defect itself, frozen: a future lock regeneration, a
    hand-edit, or a Dependabot PR that resolves back onto the yanked floor all
    fail here — offline, in CI's Python job, on every push."""
    assert lock.is_file(), f"{lock} is gone — update this pin deliberately"
    pins = dict(_gate.parse_lock(lock.read_text(encoding="utf-8", errors="replace")))
    for name in SERDE_FAMILY:
        assert pins.get(name) != YANKED_SERDE, (
            f"{lock.relative_to(REPO_ROOT)} pins the yanked {name} {YANKED_SERDE}; "
            "fix with `cargo update -p serde --precise 1.0.230` in EVERY workspace"
        )


@pytest.mark.parametrize("lock", [WS_LOCK, FUZZ_LOCK], ids=["workspace", "fuzz"])
def test_the_workspace_declaration_floor_is_not_a_yanked_version(lock):
    """`native/Cargo.toml`'s declared floor must itself be installable: a floor
    naming a yanked version makes a fresh resolve (no lock) pick a DIFFERENT
    tree than the committed lock describes, which is exactly what the equality
    tests in this repository exist to prevent. The declaration is a caret range,
    so the locked version must satisfy it too."""
    import tomllib

    manifest = tomllib.loads((REPO_ROOT / "native" / "Cargo.toml").read_text(encoding="utf-8"))
    declared = manifest["workspace"]["dependencies"]["serde"]
    floor = declared["version"] if isinstance(declared, dict) else declared
    assert floor != YANKED_SERDE, f"the declared serde floor {floor} was yanked on 2026-12-08"

    pins = dict(_gate.parse_lock(lock.read_text(encoding="utf-8", errors="replace")))
    locked = pins.get("serde")
    assert locked is not None, "the lock must pin serde"
    # ^1.0.<floor> admits >= 1.0.<floor>, < 2.0.0 — a two-tuple comparison is
    # exactly that range for a 1.x caret
    assert tuple(int(p) for p in locked.split(".")[:2]) >= (1, 0)
    assert [int(p) for p in locked.split(".")] >= [int(p) for p in floor.split(".")], (
        f"the lock pins serde {locked}, below the declared floor {floor}"
    )


# ---------------------------------------------------------------------------
# the gate: pure helpers
# ---------------------------------------------------------------------------
def test_sparse_path_follows_the_documented_index_layout():
    """crates.io's sparse index slices by name length; a wrong path is a 404,
    which the gate would report as "could not check" — a silent loss of
    coverage rather than a wrong answer, so it is pinned explicitly."""
    assert _gate.sparse_path("a") == "1/a"
    assert _gate.sparse_path("ab") == "2/ab"
    # the 3-character branch is the odd one out: `3/<first char>/<name>`
    # (every path below was measured against the live index on 2026-12-14)
    assert _gate.sparse_path("log") == "3/l/log"
    # every name of 4+ characters slices by its first two pairs — measured
    # against the live index on 2026-12-14 (index.crates.io/se/rd/serde -> 200)
    assert _gate.sparse_path("serde") == "se/rd/serde"
    assert _gate.sparse_path("serde_json") == "se/rd/serde_json"
    assert _gate.sparse_path("notify-debouncer-full") == "no/ti/notify-debouncer-full"
    assert _gate.sparse_path("Serde_Json") == "se/rd/serde_json", "the index is lower-cased"


def test_parse_lock_reads_registry_entries_and_skips_path_members():
    """The parser is deliberately tiny (no TOML dependency): it must capture
    every registry package and skip (a) this workspace's own path members,
    which have no registry record and cannot be yanked, and (b) blocks without
    a version."""
    lock = """
# This file is automatically @generated by Cargo.
version = 4

[[package]]
name = "znn-codec"
version = "0.4.0"

[[package]]
name = "serde"
version = "1.0.230"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "8437a8b4"
dependencies = [
 "serde_core",
]

[[package]]
name = "serde_core"
version = "1.0.230"
source = "registry+https://github.com/rust-lang/crates.io-index"

[metadata]
"checksum serde 1.0.230 (registry+https://github.com/rust-lang/crates.io-index)" = "8437a8b4"
"""
    assert _gate.parse_lock(lock) == [("serde", "1.0.230"), ("serde_core", "1.0.230")]


def test_parse_lock_covers_both_committed_locks_completely():
    """The parser must not silently drop entries from the REAL locks: every
    `[[package]]` block that carries a `source` line has to come back, and the
    two workspace members must not."""
    for lock in (WS_LOCK, FUZZ_LOCK):
        text = lock.read_text(encoding="utf-8", errors="replace")
        pins = _gate.parse_lock(text)
        chunks = text.split("[[package]]")[1:]
        registry_blocks = sum(1 for chunk in chunks if "source = " in chunk)
        assert len(chunks) > 50, f"{lock.name}: the lock has no package blocks?"
        assert len(pins) == registry_blocks, f"{lock.name}: {len(pins)} parsed vs {registry_blocks} registry blocks"
        assert len(pins) > 50, f"{lock.name}: the parser found almost nothing ({len(pins)})"
        names = {n for n, _ in pins}
        assert "znn-codec" not in names and "mm-core" not in names, "path members must be skipped"
        assert "serde" in names and "serde_json" in names


# ---------------------------------------------------------------------------
# the gate: the decision table (offline fixture)
# ---------------------------------------------------------------------------
def _fixture(tmp_path, records: dict[str, list[tuple[str, bool]]]):
    """Materialise an offline sparse-index fixture: {crate: [(version, yanked)]}."""
    index = tmp_path / "index"
    for name, versions in records.items():
        path = index / _gate.sparse_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps({"name": name, "vers": v, "yanked": y}) + "\n" for v, y in versions),
            encoding="utf-8",
        )
    return index


def _run(tmp_path, locks, index=None, json_out=None):
    argv = [str(p) for p in locks]
    if index is not None:
        argv += ["--index-dir", str(index)]
    if json_out is not None:
        argv += ["--json", str(json_out)]
    return _gate.main(argv)


def test_a_confirmed_yank_blocks_and_names_the_lock(tmp_path, capsys):
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "serde"\nversion = "1.0.229"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    index = _fixture(tmp_path, {"serde": [("1.0.228", False), ("1.0.229", True), ("1.0.230", False)]})
    report = tmp_path / "report.json"
    assert _run(tmp_path, [lock], index, report) == 1, "a yanked pin must fail the gate"
    assert "YANKED: serde 1.0.229" in capsys.readouterr().err
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["yanked"] == [{"name": "serde", "version": "1.0.229"}]
    assert payload["scanned"] == 1


def test_a_clean_lock_passes(tmp_path, capsys):
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "serde"\nversion = "1.0.230"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    index = _fixture(tmp_path, {"serde": [("1.0.229", True), ("1.0.230", False)]})
    assert _run(tmp_path, [lock], index) == 0
    assert "PASSED — no yanked pins" in capsys.readouterr().out


def test_an_unreachable_index_warns_but_does_not_block(tmp_path, capsys):
    """A network outage must not turn the Security workflow red — a gate that
    cries wolf gets disabled. Only a DEFINITIVE yanked:true (or a version the
    index no longer lists at all) may fail it."""
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "serde"\nversion = "1.0.230"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    empty = tmp_path / "empty-index"
    empty.mkdir()
    assert _run(tmp_path, [lock], empty) == 0, "an unreachable index is a warning, not a failure"
    captured = capsys.readouterr()
    assert "WARNING: could not fully check serde" in captured.err, captured.err
    assert "PASSED with warnings" in captured.out, captured.out


def test_a_version_the_index_dropped_is_treated_as_withdrawn(tmp_path, capsys):
    """crates.io removes yanked records from the sparse index after a while.
    A locked version that is not listed at all is therefore a STRONGER signal
    than `yanked: true`, never a clean bill of health."""
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "gone"\nversion = "0.1.0"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    index = _fixture(tmp_path, {"gone": [("0.2.0", False)]})
    assert _run(tmp_path, [lock], index) == 1
    assert "not present in the sparse index any more" in capsys.readouterr().err


def test_a_missing_lockfile_blocks_instead_of_passing_vacuously(tmp_path, capsys):
    """A lock the gate was told to scan but cannot find is a broken invocation
    (a renamed path), not a clean result. Scanning nothing must never be green —
    the same lesson the repository's other guards record."""
    assert _run(tmp_path, [tmp_path / "does-not-exist.lock"], None) == 1
    assert "lockfile not found" in capsys.readouterr().err


def test_the_default_scan_surface_is_both_committed_locks():
    """The default argv must cover the shipped workspace AND the separate
    cargo-fuzz workspace: the fuzz lock is invisible to the shipped one, which
    is the drift the equality test in test_distribution.py guards."""
    assert _gate.DEFAULT_LOCKS == (
        "native/Cargo.lock",
        "native/crates/znn-codec/fuzz/Cargo.lock",
    )
    for rel in _gate.DEFAULT_LOCKS:
        assert (REPO_ROOT / rel).is_file(), f"{rel} is gone — update the gate's default surface"


def test_the_gate_is_wired_into_the_security_workflow():
    """A gate nothing runs is not a gate. The Security workflow must invoke it,
    as its own job, and the step must NOT be wrapped in `continue-on-error`
    (which would turn the blocking half of the contract into a no-op)."""
    import re

    import yaml

    workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8"))
    hits = [
        (job_id, step)
        for job_id, job in workflow["jobs"].items()
        for step in (job.get("steps") or [])
        if "check_yanked_crates.py" in (step.get("run") or "")
    ]
    assert hits, "the gate is not invoked by any step of security.yml"
    assert len(hits) == 1, f"expected exactly one invocation, got {len(hits)}"
    job_id, step = hits[0]
    assert not step.get("continue-on-error"), "the yanked-crate gate must be blocking"
    assert re.search(r"python3?\s+scripts/check_yanked_crates\.py", step["run"]), step["run"]
    job = workflow["jobs"][job_id]
    # least privilege, and a bound: the job talks to one HTTPS endpoint and
    # installs nothing
    assert job.get("permissions") == {"contents": "read"}, job.get("permissions")
    assert job.get("timeout-minutes"), "the job must bound its runtime"


def test_an_empty_index_record_is_a_warning_never_a_silent_pass(tmp_path, capsys):
    """A record that parses but lists NO version is "could not check", not "clean".

    The index reader distinguishes three answers: a definitive ``yanked: true``
    (block), an unreachable index (warn), and — implicitly — a payload that
    parses to zero records. That third case used to fall through
    ``cache[name] = {...}`` into ``if not table: continue`` with NO problem
    recorded, so a truncated or empty 200 response made the gate skip every pin
    of that crate and still print ``PASSED — no yanked pins``: a fail-open in a
    gate whose whole job is to not miss a withdrawal.

    ``test_an_unreachable_index_warns_but_does_not_block`` cannot see it — that
    fixture has no file at all, so the reader raises. Here the file exists and
    is readable, it just carries no records.
    """
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "serde"\nversion = "1.0.229"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
        encoding="utf-8",
    )
    index = tmp_path / "index"
    record = index / _gate.sparse_path("serde")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("", encoding="utf-8")  # 200 OK, zero records

    assert _run(tmp_path, [lock], index) == 0, "an unreadable record is a warning, not a failure"
    captured = capsys.readouterr()
    assert "could not fully check serde" in captured.err, captured.err
    assert "PASSED with warnings" in captured.out, captured.out
    assert "PASSED — no yanked pins" not in captured.out, "a crate that was never checked must not read as clean"


def test_parse_lock_ends_a_package_at_a_table_header():
    """A table header closes the current package block, so a ``name``/``version``
    line below it can never be attributed to that block.

    The parser's docstring names ``[metadata]`` / ``[package.dependencies]`` as
    exactly the headers that end a block, and the completeness test above cannot
    see the rule: Cargo.lock v4 writes dependencies inline, so neither committed
    lock contains such a header and deleting the flush kept the whole suite
    green. The lock below is therefore SYNTHETIC — it is the shape the documented
    rule exists for (a header whose body carries ``name =``/``version =`` lines).
    Without the flush, ``aaa``'s block swallows the header's body: the real crate
    disappears from the scan surface and a phantom ``not-a-crate 1.1.1`` is
    checked against the index instead — a gate that silently verifies the wrong
    pin while still reporting a clean bill of health.
    """
    lock = """
version = 4

[[package]]
name = "aaa"
version = "1.1.1"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "zzz"
version = "2.2.2"
source = "registry+https://github.com/rust-lang/crates.io-index"

[package.metadata]
name = "not-a-crate"
"""
    assert _gate.parse_lock(lock) == [("aaa", "1.1.1"), ("zzz", "2.2.2")], (
        "the header's body must not be attributed to the package block above it"
    )
