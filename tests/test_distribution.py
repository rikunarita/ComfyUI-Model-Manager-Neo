"""the prebuilt distribution: the distribution invariants — single path, version sync,
licence inheritance, no third_party residue.

The prebuilt distribution completes the migration: the vendored C core (``third_party/``) and
the ``MM_NATIVE`` switch are gone, the prebuilt ``mm_core`` under
``native/bin/`` is the single engine, and the release is PREPARED by
synchronising the version across pyproject / package.json / web/version.yaml
(the publish itself — GitHub Release, tag, registry, the dev→main merge — is
the user's job). These tests pin the invariants that can silently
regress:

* requirements.txt (the runtime contract ComfyUI / ComfyUI-Manager reads)
  equals pyproject's ``[project].dependencies`` (the documented one-way sync);
* the version triple is in sync (the vite plugin regenerates web/version.yaml
  from pyproject at build time, so a drift means a stale committed bundle);
* no third_party residue: the tree is gone and no runtime module mentions it;
* the MM_NATIVE switch is really gone: nothing in ``py/`` reads the variable
  and the loader exposes no mode API;
* ``native/NOTICE`` inherits the ZipNN (MIT) and FiniteStateEntropy (BSD-2)
  licence texts verbatim and attributes zenwebp (AGPL-3.0) — the inheritance
  the third_party removal was conditioned on;
* ``.gitignore`` re-includes the shipped bin binaries (without the
  negation the publish job's commit would silently contain nothing) and the
  publish job stays main-only.
"""

from __future__ import annotations

import json
import os
import re
import tomllib

import pytest
from harness import REPO_ROOT


def _pyproject() -> dict:
    with open(REPO_ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)


def test_requirements_matches_pyproject_dependencies():
    """The runtime contract (requirements.txt) is the pyproject dependency
    list, comment lines aside — the documented one-way sync (see Agent/MEMO.md). A drift would mean Manager
    installs something the metadata does not declare (or vice versa)."""
    deps = _pyproject()["project"]["dependencies"]
    lines = [
        line.strip()
        for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines == list(deps), (lines, deps)


def test_version_triple_is_in_sync():
    """pyproject == package.json == web/version.yaml (the committed bundle's
    stamp). The vite plugin writes version.yaml FROM pyproject at build time,
    so a mismatch means web/ was not rebuilt after a version bump — exactly
    the kind of release-prep drift the prebuilt distribution's version sync must not ship."""
    py_version = _pyproject()["project"]["version"]
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == py_version, (pkg["version"], py_version)
    stamp = (REPO_ROOT / "web" / "version.yaml").read_text(encoding="utf-8")
    match = re.search(r"^version:\s*(\S+)\s*$", stamp, re.MULTILINE)
    assert match, f"web/version.yaml has no version line: {stamp!r}"
    assert match.group(1) == py_version, (match.group(1), py_version)


def test_third_party_is_gone_and_unreferenced():
    """The vendored C core tree no longer exists and no runtime module (or the
    extension entry point) mentions it — a leftover sys.path push would try to
    load binaries that no longer ship."""
    assert not (REPO_ROOT / "third_party").exists(), "third_party/ must be removed in the prebuilt distribution"
    sources = [REPO_ROOT / "__init__.py", *sorted((REPO_ROOT / "py").glob("*.py"))]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "third_party" not in text, f"{path.name} still references third_party"


def test_mm_native_switch_is_gone():
    """Nothing in py/ reads MM_NATIVE any more and the loader exposes no mode
    API — the switch's removal must be complete, not just defaulted."""
    for path in sorted((REPO_ROOT / "py").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert 'environ.get("MM_NATIVE"' not in text, f"{path.name} still reads MM_NATIVE"
        assert 'environ["MM_NATIVE"]' not in text, f"{path.name} still reads MM_NATIVE"
    from harness import import_ext

    native = import_ext("native")
    assert not hasattr(native, "native_mode"), "the loader's mode API must be gone"
    assert "mode" not in native.diagnostics(), "diagnostics must not report a mode any more"


def test_notice_inherits_the_licence_texts():
    """native/NOTICE carries what third_party/'s licence files carried: the
    ZipNN MIT text, the FiniteStateEntropy BSD-2 text and the zenwebp AGPL
    attribution (the condition of the removal)."""
    notice = (REPO_ROOT / "native" / "NOTICE").read_text(encoding="utf-8")
    # ZipNN (MIT) — the verbatim upstream text
    assert "MIT License" in notice
    assert "Permission is hereby granted, free of charge" in notice
    assert "International Business Machines" in notice
    # FiniteStateEntropy (BSD-2-Clause, Yann Collet)
    assert "Yann Collet" in notice
    assert "Redistribution and use in source and binary forms" in notice
    # zenwebp (AGPL-3.0-only OR Imazen commercial)
    assert "zenwebp" in notice and "AGPL-3.0" in notice and "Imazen" in notice


def test_binary_ignores_stay_and_the_publisher_force_adds():
    """The *.so ignore must STAY (a dev/PR worktree may never commit a local
    debug build by accident) while the publish job is the single authorised
    writer and force-adds the release artifacts — `git add -f` is what makes
    the prebuilt distribution fresh-clone story work despite the ignore (tracked files clone
    regardless). A negation pattern instead would re-expose every local build
    to `git add -A`."""
    ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "!third_party" not in ignore, "the third_party negations must be gone"
    assert "!native/bin" not in ignore, "bin must stay ignored in dev worktrees"
    workflow = (REPO_ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    assert "git add -f native/bin" in workflow


def test_publish_job_is_main_only():
    """The bin publisher runs ONLY on main pushes (dev/PR runs are
    verification-only; a tag checkout is detached and must never be pushed
    to) — pinned as text so a trigger edit cannot quietly widen it."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    assert "publish-bin:" in workflow
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in workflow
    # the binaries it ships are content-classified (the download-artifact
    # layout is not guaranteed to carry the <tag> segment) and all five
    # platforms x two flavours (ten binaries) are verified present before the
    # commit
    assert "cannot classify artifact" in workflow
    assert "is missing or empty" in workflow


def _job_block(workflow: str, name: str) -> str:
    """The YAML text of one top-level job (``  <name>:`` up to the next job)."""
    start = workflow.find(f"\n  {name}:")
    assert start != -1, f"job {name} not found in native.yml"
    body = workflow[start + 1 :]
    lines = body.splitlines(keepends=True)
    end = len(body)
    offset = len(lines[0])
    for line in lines[1:]:
        if re.fullmatch(r"[ ]{2}[a-z][a-z0-9-]*:[ ]*\n?", line):
            end = offset
            break
        offset += len(line)
    return body[:end]


def test_windows_arm64_jobs_assert_the_interpreter_platform():
    """Every job that CLAIMS an ARM64 interpreter must assert it that way.

    ``platform.machine()`` cannot do the job on Windows: CPython answers it from
    WMI (``platform._get_machine_win32`` → ``Win32_Processor.Architecture``),
    i.e. with the NATIVE processor, so an x64 interpreter under emulation
    reports ``ARM64`` and passes — while being unable to load the
    ``windows-arm64`` ``.pyd`` at all. ``sysconfig.get_platform()`` (the
    interpreter's own build target, ``win-arm64``) is the signal that actually
    decides importability, and it is what ``py/native.py`` routes on.
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    # the three jobs that build/import/run the ARM64 artifacts on an ARM64 host
    for job in ("native-build-windows-arm64", "abi3-import-windows-arm64", "integration"):
        block = _job_block(workflow, job)
        assert "windows-11-vs2026-arm" in block or job == "integration", job
        assert "sysconfig.get_platform()" in block, f"{job} must assert the interpreter platform"
        assert "win-arm64" in block, f"{job} must require the win-arm64 interpreter"
        # the hardware check stays alongside it (a runner image change to x64
        # hardware invalidates the cell for a different reason)
        assert "platform.machine()" in block, f"{job} should report the native machine too"
    # the linux-only jobs must NOT carry the ARM64 assertion (2a173c4 removed a
    # misplaced one that turned all four abi3-import cells red)
    assert "win-arm64" not in _job_block(workflow, "abi3-import")


def test_no_legacy_engine_residue_in_compress():
    """py/compress.py is the single-path engine wrapper: none of the vendored
    install machinery (ensure_zipnn and friends) may come back — the route
    contract tests exercise the native job API exclusively."""
    import ast

    tree = ast.parse((REPO_ROOT / "py" / "compress.py").read_text(encoding="utf-8"))
    names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}
    banned = {
        "ensure_zipnn",
        "zipnn_available",
        "zipnn_installed",
        "compress_safetensors",
        "decompress_safetensors",
        "delta_compress_files",
        "delta_decompress_file",
        "_build_core_from_source",
        "_cleanup_targets",
    }
    assert not (names & banned), f"legacy engine functions resurrected: {sorted(names & banned)}"
    # and the module never imports the vendored package
    text = (REPO_ROOT / "py" / "compress.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+zipnn\b", text, re.MULTILINE)


def test_zizmor_line_scoped_ignores_point_at_the_live_cache_steps():
    """``.github/zizmor.yml``'s cache-poisoning ignores are keyed by LINE NUMBER,
    so any edit to ``native.yml`` above them silently invalidates them.

    That has now happened three times (a size-budget comment insert shifted them
    by +2; the ARM64 job insert by ~+100; a ten-line deletion in the abi3-import
    job by -10 and left FOUR high-severity findings un-suppressed). The config
    calls this brittleness deliberate — "a suppressed finding RE-APPEARS and
    forces re-review" — so the re-review needs a mechanical trigger: this test
    compares the ignore list against the steps that actually produce the
    findings. Re-point the numbers with
    ``grep -n 'rust-cache@\\|setup-uv@' .github/workflows/native.yml`` and
    re-verify with ``zizmor --offline .github`` at the CI pin (1.31.1).
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8").splitlines()
    step_lines = [
        number
        for number, line in enumerate(workflow, start=1)
        if "Swatinem/rust-cache@" in line or "astral-sh/setup-uv@" in line
    ]
    config = (REPO_ROOT / ".github" / "zizmor.yml").read_text(encoding="utf-8")
    ignored = [int(m) for m in re.findall(r"^\s*-\s*native\.yml:(\d+)\b", config, re.MULTILINE)]
    assert len(step_lines) == 13, f"the 13 cache steps moved or were added/removed: {step_lines}"
    assert ignored == step_lines, (
        "zizmor.yml's line-scoped cache-poisoning ignores are stale — "
        f"config says {ignored}, native.yml has {step_lines}"
    )


def test_every_shipped_binary_name_is_gitignored():
    """A local build must be un-committable for BOTH artifact families.

    ``*.so`` covers Linux/macOS (``mm_core.abi3.so`` / ``.abi3t.so``); the
    Windows artifacts are ``mm_core.pyd`` and are covered by the generic
    byte-code pattern ``*.py[cod]`` (its character class matches ``.pyc``,
    ``.pyo`` and ``.pyd``) rather than by a rule of their own — an easy thing
    to "clean up" without noticing that it silently made the two Windows
    release binaries committable from a dev worktree.
    """
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    import subprocess

    names = [
        "native/bin/linux-x86_64/mm_core.abi3.so",
        "native/bin/linux-aarch64/mm_core.abi3.so",
        "native/bin/linux-x86_64t/mm_core.abi3t.so",
        "native/bin/linux-aarch64t/mm_core.abi3t.so",
        "native/bin/macos-universal2/mm_core.abi3.so",
        "native/bin/macos-universal2t/mm_core.abi3t.so",
        "native/bin/windows-x86_64/mm_core.pyd",
        "native/bin/windows-arm64/mm_core.pyd",
        "native/bin/windows-x86_64t/mm_core.pyd",
        "native/bin/windows-arm64t/mm_core.pyd",
    ]
    ignored = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "--stdin"],
        # Byte input with explicit LF, on purpose. With ``text=True`` Python
        # writes the paths with Windows CRLF line endings and git's
        # check-ignore keeps the "\r" as part of the path — the names then
        # match NO ignore rule, and the test fails on Windows only (measured:
        # the Windows integration cells of native run 46977913418 reported
        # every "\r"-suffixed path as not-ignored; only the LAST name, which
        # ``"\n".join`` leaves unterminated, arrived clean and was covered).
        # The trailing newline makes the last path a complete line as well.
        input=("\n".join(names) + "\n").encode(),
        capture_output=True,
        timeout=60,
    )
    # An ALREADY-tracked path is not reported by check-ignore (tracked files
    # override the ignore rules) — on a main checkout the ten artifacts are
    # committed, so only the untracked ones can be judged. Compare against the
    # union of "ignored" and "tracked", and require every name to be in it.
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--", "native/bin"],
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.split()
    covered = set(ignored.stdout.decode().split()) | set(tracked)
    missing = [name for name in names if name not in covered]
    assert not missing, f"these shipped binary names are neither ignored nor tracked: {missing}"


# ---------------------------------------------------------------------------
# The ARM64 interpreter assertions, EXECUTED.
#
# The text pin above proves the three jobs mention the right signals; it
# cannot tell an assertion that fires from one whose condition was widened
# (accepting `win-amd64` next to `win-arm64` keeps every substring in place
# and turns the guard back into the near-tautology it replaced). The heredoc
# bodies are therefore extracted from native.yml and run against a faked
# signal set — the same "execute the only writer" treatment the publish
# staging and the size-budget script get.
# ---------------------------------------------------------------------------
_ARM64_ASSERTION_STEPS = {
    "native-build-windows-arm64": "Import smoke (CPython 3.12, ARM64 host)",
    "abi3-import-windows-arm64": "Assert the interpreter is native ARM64 (never x64 emulation)",
    "integration": "Assert the ARM64 cells run on an ARM64 interpreter",
}


def _heredoc_body(run: str) -> str:
    """The ``python - <<'PY' … PY`` body of a step, de-indented by the parser."""
    marker = "python - <<'PY'\n"
    assert marker in run, run[:200]
    body = run.split(marker, 1)[1]
    end = body.index("\nPY\n") if "\nPY\n" in body else len(body.rstrip("\n"))
    return body[:end]


def _workflow() -> dict:
    import yaml

    return yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8"))


def _step(job: str, name: str) -> dict:
    steps = _workflow()["jobs"][job]["steps"]
    matches = [s for s in steps if s.get("name") == name]
    assert len(matches) == 1, f"expected exactly one {name!r} step in {job}, found {len(matches)}"
    return matches[0]


@pytest.mark.parametrize("job", sorted(_ARM64_ASSERTION_STEPS))
@pytest.mark.parametrize(
    ("process_arch", "build_platform", "machine", "expected_ok"),
    [
        # the real ARM64 cell
        ("ARM64", "win-arm64", "ARM64", True),
        # x64 interpreter under emulation on ARM64 hardware — the configuration
        # `platform.machine()` alone cannot see (it reports the native CPU)
        ("AMD64", "win-amd64", "ARM64", False),
        # the runner image stopped being ARM64 hardware
        ("ARM64", "win-arm64", "AMD64", False),
        # stripped environment: sysconfig is the deciding signal
        (None, "win-arm64", "ARM64", True),
        # stripped environment AND an x64 interpreter: still a hard fail
        (None, "win-amd64", "ARM64", False),
        # The two signals DISAGREE: the environment claims an x64 process while
        # the interpreter build says arm64. The loader routes on the environment
        # FIRST, so this must fail on that signal alone — a guard that only
        # looked at sysconfig would wave it through.
        ("AMD64", "win-arm64", "ARM64", False),
        # blank variable + lowercase hardware name
        ("", "win-arm64", "arm64", True),
        # The hardware signal came back EMPTY. `platform.machine()` has no
        # "unknown" value to fall back on here (CPython's WMI query either
        # answers or the platform is not Windows), and the step's own comment
        # makes the hardware condition a separate claim: a runner image that
        # stopped reporting ARM64 silicon invalidates the cell FOR ITS OWN
        # REASON — tolerating the blank would silently drop that leg while the
        # two interpreter signals still passed.
        ("ARM64", "win-arm64", "", False),
    ],
    ids=[
        "native-arm64",
        "x64-emulated",
        "x64-hardware",
        "no-env",
        "no-env-x64",
        "signals-disagree",
        "blank-env",
        "blank-machine",
    ],
)
def test_the_arm64_interpreter_assertions_reject_an_x64_interpreter(
    tmp_path, job, process_arch, build_platform, machine, expected_ok
):
    import subprocess
    import sys

    body = _heredoc_body(_step(job, _ARM64_ASSERTION_STEPS[job])["run"])
    # Patch PROCESSOR_ARCHITECTURE inside the child Python process rather than
    # via `subprocess.run(..., env=...)`: on Windows on ARM64, the OS loader
    # (CreateProcess) overwrites PROCESSOR_ARCHITECTURE in the child's
    # environment block to match the child PE image (`ARM64` for arm64
    # python.exe), ignoring caller-supplied `AMD64`, `""` or unset values.
    # Setting os.environ in-process mirrors the sysconfig/platform patches and
    # keeps `no-env`, `no-env-x64`, `signals-disagree` and `blank-env` testing
    # the intended signal on every host (Linux, macOS, Windows x64 and ARM64).
    env_patch = (
        'os.environ.pop("PROCESSOR_ARCHITECTURE", None)\n'
        if process_arch is None
        else f'os.environ["PROCESSOR_ARCHITECTURE"] = {process_arch!r}\n'
    )
    driver = (
        "import os, platform, sysconfig\n"
        + env_patch
        + f"sysconfig.get_platform = lambda: {build_platform!r}\n"
        + f"platform.machine = lambda: {machine!r}\n"
        + body
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    expected_pa = (process_arch or "").strip().lower() or "(unset)"
    assert f"process arch: {expected_pa};" in proc.stdout, (proc.stdout, proc.stderr)
    assert (proc.returncode == 0) is expected_ok, (job, process_arch, build_platform, machine, proc.stderr)
    if not expected_ok:
        assert "BUG:" in proc.stderr, proc.stderr


@pytest.mark.parametrize("job", ["abi3-import", "abi3-import-windows-arm64"])
@pytest.mark.parametrize("matches_host", [True, False], ids=["matching-flavour", "wrong-flavour"])
def test_the_abi3_import_cells_assert_the_interpreter_flavour(tmp_path, job, matches_host):
    """An abi3t cell must prove it really ran a FREE-THREADED interpreter.

    The abi3t artifacts load on BOTH 3.15 builds (that is the point of PEP
    803), so an import only proves "some 3.15 loaded it": a free-threaded cell
    that silently received a GIL interpreter would pass and the load table's
    free-threaded column would be unproven. The step therefore asserts the
    flavour against the matrix, exactly like the build jobs' dual smokes.

    Executed against a stub ``mm_core`` so the assertion — not the presence of
    a binary — is what the test measures. The expectation is derived from the
    REAL host flavour, so the test holds on the GIL and the 3.15t CI cells
    alike.
    """
    import os
    import subprocess
    import sys
    import sysconfig

    step = _step(job, "Import the stable-ABI artifact for this flavour")
    assert step["env"]["EXPECT_FREE_THREADED"] == "${{ matrix.freethreaded }}", step["env"]
    body = _heredoc_body(step["run"])

    (tmp_path / "mm_core.py").write_text(
        "def api_version():\n    return 6\n\n"
        "def core_version():\n    return '0.0.0+test'\n\n"
        "def webp_decode(*a):\n    pass\n\n"
        "def webp_decode_animation(*a):\n    pass\n\n"
        "def webp_encode(*a):\n    pass\n\n"
        "def webp_encode_animation(*a):\n    pass\n",
        encoding="utf-8",
    )
    host_ft = sysconfig.get_config_var("Py_GIL_DISABLED") == 1 or "t" in getattr(sys, "abiflags", "")
    claimed_ft = host_ft if matches_host else not host_ft
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "EXPECT_FREE_THREADED": str(claimed_ft).lower()}
    proc = subprocess.run(
        [sys.executable, "-c", body],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert (proc.returncode == 0) is matches_host, (job, claimed_ft, proc.stdout, proc.stderr)
    if not matches_host:
        assert "cell wants free-threaded=" in proc.stderr, proc.stderr


def test_mypy_files_covers_every_backend_module():
    """Config-consolidation continuity (the mypy config merge): every module
    under py/ must be listed in [tool.mypy].files. mypy checks EXACTLY the
    `files` list - a module added later but left out of the config is
    silently untyped in CI, which is precisely how the config drifts after a
    consolidation. A new py/ module without a files entry fails here."""
    listed = {os.path.normpath(str(REPO_ROOT / entry)) for entry in _pyproject()["tool"]["mypy"]["files"]}
    actual = {str(path) for path in (REPO_ROOT / "py").glob("*.py")}
    assert listed == actual, f"mypy files drift: {sorted(actual ^ listed)}"


def test_the_linter_pin_is_the_same_everywhere_it_is_declared():
    """The Ruff pin is declared in THREE places and nothing compared them.

    Ruff is pinned (not floated) in `pyproject.toml`'s `[dependency-groups].dev`
    — that is what `uv sync --frozen` gives a developer — and independently in
    ci.yml's `uv pip install` line, which is what the lint/format gate actually
    runs. The README badge is the public claim. Measured: bumping one and not
    the others left every gate green, so the local toolchain and the CI
    toolchain silently diverge — the same "config drift after a consolidation"
    class this module already pins for the mypy `files` list, and the reason a
    ruff upgrade is a three-file commit rather than a one-file commit.
    """
    import re

    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    group = _pyproject()["dependency-groups"]["dev"]

    pins = [req.split("==")[1] for req in group if req.startswith("ruff==")]
    assert len(pins) == 1, f"pyproject's dev group must pin ruff exactly once: {group}"
    pyproject_pin = pins[0]

    ci_pins = set(re.findall(r"\bruff==([\w.]+)", ci))
    assert ci_pins == {pyproject_pin}, (
        f"ci.yml installs {sorted(ci_pins)} but pyproject's dev group pins {pyproject_pin} — "
        "the CI lint gate and the documented local toolchain must be the same ruff"
    )

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    badge = set(re.findall(r"badge/Ruff-([\w.]+)-", readme))
    assert badge == {pyproject_pin}, f"the README badge says {sorted(badge)}, the pin is {pyproject_pin}"


def test_fuzz_lock_matches_the_workspace_lock():
    """The fuzz workspace (native/crates/znn-codec/fuzz — its own workspace
    root so cargo-fuzz never joins the parent) carries its OWN committed
    Cargo.lock, and neither the /native lock nor a plain workspace build ever
    touches it. Without this pin the two silently diverge — measured
    2026-12-09: 17 crates drifted, the continuous webp_decode fuzz gate was
    exercising zenwebp 0.4.4 while the shipped binaries ran 0.4.6, and the
    serde_json 1.0.157 security bump (§ RUSTSEC-2026-0649/0650) had never
    arrived in the fuzz graph at all. Every crate present in BOTH lockfiles
    must resolve to the SAME version — otherwise the fuzz targets are not
    fuzzing what ships. (The dependabot cargo entry for the fuzz directory
    keeps them fresh together; this test is the fail-safe.)"""

    def lock_versions(path):
        data = tomllib.load(path.open("rb"))
        return {pkg["name"]: pkg["version"] for pkg in data.get("package", [])}

    workspace = lock_versions(REPO_ROOT / "native" / "Cargo.lock")
    fuzz = lock_versions(REPO_ROOT / "native" / "crates" / "znn-codec" / "fuzz" / "Cargo.lock")
    shared = set(workspace) & set(fuzz)
    assert shared, "the two lockfiles share no packages - the comparison lost its meaning"
    drift = {name: (workspace[name], fuzz[name]) for name in sorted(shared) if workspace[name] != fuzz[name]}
    assert not drift, f"native/Cargo.lock vs fuzz/Cargo.lock drift: {drift}"


def test_dependabot_watches_the_fuzz_workspace_lock():
    """The lock-equality guard above only holds if SOMETHING keeps the fuzz
    lock moving with the workspace lock: dependabot reads Cargo.lock files per
    `directory`, and the fuzz workspace is a separate root that the `/native`
    entry cannot see (that blind spot is exactly how the 17-crate drift of
    2026-12-09 happened). Removing the dedicated entry would stay invisible
    until the NEXT weekly bump actually drifts the two locks apart - this pin
    fails the moment the wiring itself disappears. Schedule and target branch
    must match the /native entry so both locks refresh on one cadence."""
    import yaml

    cfg = yaml.safe_load((REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    entries = {(e.get("package-ecosystem"), e.get("directory")): e for e in cfg["updates"]}
    fuzz_entry = entries.get(("cargo", "/native/crates/znn-codec/fuzz"))
    native_entry = entries.get(("cargo", "/native"))
    assert native_entry is not None, "the /native cargo entry must exist"
    assert fuzz_entry is not None, "the fuzz workspace needs its OWN dependabot cargo entry"
    assert fuzz_entry["schedule"] == native_entry["schedule"], "same weekly cadence as /native"
    assert fuzz_entry.get("target-branch") == native_entry.get("target-branch") == "dev"


# ---------------------------------------------------------------------------
# repository hygiene: no internal plan / phase identifiers in the shipped tree
# ---------------------------------------------------------------------------
# The project's standing rule (Agent/Plan.md, Agent/MEMO.md 1) is that internal
# plan numbers and work-stage identifiers never appear in code, Actions or
# documentation: they mean nothing to a reader who was not in the session that
# coined them, and they rot the moment a plan is renumbered or retired.
#
# The patterns are assembled from string fragments so THIS FILE does not match
# itself (quoting an identifier literally in the comment that forbids it is the
# trap this scan exists to catch).
_IDENTIFIER_PATTERNS = (
    # the work-stage spelling in ANY case, with a space / dash / underscore /
    # nothing before the digit - an earlier hand sweep only looked for the
    # capitalised spelling with a space and so missed a lower-case identifier
    # glued inside a test function name.
    ("work-stage number", re.compile("pha" + "se[-_ ]?[0-9]", re.IGNORECASE)),
    # the retired internal plan-document ids (an acronym, a year, a serial)
    ("internal plan id", re.compile("NEO[-_ ]?PLA" + "N[-_ ]?[0-9]{4}", re.IGNORECASE)),
    # the retired numbered plan files. ``Agent/Plan.md`` is the CURRENT work
    # regulation and carries no number, so it is deliberately not matched.
    ("retired plan document", re.compile(r"\bPla" + r"n-[0-9]+\.md\b")),
    # the plan's per-item ids: a capital T immediately followed by a one- or
    # two-digit number (the item labels the retired toolchain stage numbered
    # its eight deliverables with). These survived the same hand sweep for the
    # same reason - the sweep's pattern named the STAGE spelling, not the ITEM
    # spelling. They mean nothing outside the session that coined them: a
    # docstring must say WHAT the contract is, not which checklist item it was.
    ("plan item id", re.compile(r"\bT" + r"[0-9]{1,2}\b")),
)

_SCAN_SKIP_PREFIXES = (
    "web/",  # committed build output (regenerated from src/)
    "native/bin/",  # shipped binaries
    "assets/",  # binary media / user-managed demo material
    "native/crates/znn-codec/fuzz/corpus/",  # binary fuzz seeds
    "native/crates/znn-codec/fuzz/artifacts/",
)
_SCAN_SKIP_SUFFIXES = (".lock",)  # generated lockfiles: no prose, huge
_SCAN_MAX_BYTES = 4_000_000


def test_no_internal_plan_or_stage_identifiers_survive_in_the_tree():
    """Mechanical, PERMANENT version of the identifier sweep.

    Sweeping by hand is what let a lower-case work-stage number survive inside
    a test function name after the sweep that declared "0 residual": the manual
    pattern was narrower than the rule. This scans every tracked TEXT file
    (build output, shipped binaries, fuzz corpora and generated lockfiles
    excluded) so a reintroduced identifier fails pytest instead of waiting for
    the next audit. Note for whoever adds a record of a fix here: describe the
    offending identifier, do not quote it literally - the record would trip
    this very scan.
    """
    import subprocess

    listing = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    paths = [p for p in listing.split("\0") if p]
    assert paths, "git ls-files returned nothing - the scan would silently pass on an empty tree"

    offenders: list[str] = []
    scanned = 0
    for rel in paths:
        if rel.startswith(_SCAN_SKIP_PREFIXES) or rel.endswith(_SCAN_SKIP_SUFFIXES):
            continue
        path = REPO_ROOT / rel
        if not path.is_file() or path.stat().st_size > _SCAN_MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary payload (a fuzz seed, an icon): nothing to read
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pattern in _IDENTIFIER_PATTERNS:
                if pattern.search(line):
                    offenders.append(f"{rel}:{lineno}: {label}")
    # Guard the guard: a scan that silently read nothing proves nothing.
    assert scanned > 200, f"only {scanned} text files scanned - the file list or the skip rules broke"
    assert not offenders, f"internal plan/stage identifiers remain: {offenders}"


def test_zenwebp_version_claims_match_the_resolved_lock():
    """The three places that name a zenwebp version must agree, and each must
    say WHICH kind of version it is.

    zenwebp ships under three distinct numbers and conflating them is a real,
    measured defect class, not a nitpick:

    * the DECLARATION FLOOR in ``native/Cargo.toml`` (``zenwebp = "0.4.4"`` —
      a caret range, so ``>=0.4.4, <0.5.0``);
    * the RESOLVED version in ``native/Cargo.lock`` (what actually compiles
      into the shipped binaries and the fuzz gate);
    * the ``max_stable_version`` crates.io reports (a moving external fact).

    A comment that asserted "0.4.4 = max_stable_version" went stale twice: the
    ``native/NOTICE`` instance was corrected to 0.4.6 on 2026-12-09, and the
    ``native/Cargo.toml`` twin of the SAME claim was missed by that sweep and
    re-verified only on 2026-12-14 (crates.io had moved to 0.5.0 a day after
    the NOTICE re-verification). This pin compares what is mechanically
    comparable — NOTICE's claimed version against the lock's resolved version,
    and the Cargo.toml floor against the lock — so a future bump that updates
    the lock but not the prose fails here. The external ``max_stable`` is
    deliberately NOT pinned (it moves without a repository change); the prose
    only has to stop claiming an equality this test can disprove.
    """
    lock = tomllib.load((REPO_ROOT / "native" / "Cargo.lock").open("rb"))
    resolved = {pkg["name"]: pkg["version"] for pkg in lock.get("package", [])}
    assert "zenwebp" in resolved, "zenwebp must be in the workspace lock"
    resolved_version = resolved["zenwebp"]

    # 1. native/NOTICE's "Version:" attribution entry must name the resolved
    #    version. The entry is a hanging block ("Version:   resolved 0.4.6 in
    #    Cargo.lock (the workspace declares the 0.4.4 floor; …)"), so the FIRST
    #    version token of the entry — not of the whole file — is the claim.
    notice = (REPO_ROOT / "native" / "NOTICE").read_text(encoding="utf-8")
    lines = notice.splitlines()
    head = next((n for n, line in enumerate(lines) if re.match(r"^\s*Version:", line)), None)
    assert head is not None, "native/NOTICE must carry a 'Version:' attribution line"
    indent = len(lines[head]) - len(lines[head].lstrip())
    entry = [lines[head]]
    for line in lines[head + 1 :]:
        if line.strip() and (len(line) - len(line.lstrip())) > indent:
            entry.append(line)
        else:
            break
        if len(entry) > 8:  # a runaway continuation would mean a malformed entry
            break
    claimed = re.search(r"(\d+\.\d+\.\d+)", " ".join(entry))
    assert claimed, f"the Version entry names no version: {' '.join(entry)!r}"
    assert claimed.group(1) == resolved_version, (
        f"native/NOTICE claims zenwebp {claimed.group(1)} but the lock resolves {resolved_version}"
    )

    # 2. native/Cargo.toml's declaration floor must be a floor of the lock, not
    #    a claim about what resolves. caret range: same major, >= floor.
    cargo = tomllib.load((REPO_ROOT / "native" / "Cargo.toml").open("rb"))
    declared = cargo["workspace"]["dependencies"]["zenwebp"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", declared), f"unexpected zenwebp declaration {declared!r}"
    floor = tuple(int(part) for part in declared.split("."))
    got = tuple(int(part) for part in resolved_version.split("."))
    assert got[0] == floor[0], "a major-version change needs an explicit declaration edit"
    assert got >= floor, f"the lock resolves {resolved_version}, below the declared floor {declared}"

    # 3. the Cargo.toml comment must not tie the FLOOR to crates.io's
    #    max_stable_version in either word order — that equality is exactly
    #    what went stale twice ("0.4.4 = max_stable_version" and its mirror).
    raw = (REPO_ROOT / "native" / "Cargo.toml").read_text(encoding="utf-8")
    head = raw[: raw.index("zenwebp = ")]
    tail = head[head.rindex("# preview WebP codec") :]
    #    Two ordered equality shapes, in EITHER word order. A proximity window
    #    is NOT enough: the correct current comment names the floor and
    #    max_stable within 80 characters of each other while stating them as
    #    two different facts, and a window test false-positives on it.
    stale = re.search(rf"{re.escape(declared)}\s*=\s*max_stable", tail) or re.search(
        rf"max_stable\w*\s*=\s*\**{re.escape(declared)}\b", tail
    )
    assert stale is None, (
        "the zenwebp comment must state declaration floor / resolved version / "
        f"crates.io max_stable as THREE separate facts — an equality between "
        f"'{declared}' and max_stable (in either word order) goes stale on the "
        "next upstream release"
    )


# ---------------------------------------------------------------------------
# the runtime dependency contract: requirements.txt specifiers are honoured
# ---------------------------------------------------------------------------
def test_requirement_specifiers_follow_pep_440():
    """`is_installed` decides whether ComfyUI re-runs pip at startup, so the
    specifier comparison has to mean what PEP 440 means.

    `py/utils.py::_spec_satisfied` is a hand-rolled subset (the runtime contract
    cannot assume `packaging` is present in the user's ComfyUI Python — it runs
    BEFORE any install). Two of its operators were measured 2026-12-14 to
    deviate from the standard, both in a direction that silently defeats the
    range enforcement `is_installed` documents:

    * `~=` was a bare `>=`, so `~=1.4` accepted 2.0 and `~=2.2.0` accepted
      2.3.0 — exactly the versions the compatible-release operator exists to
      exclude. An out-of-range distribution then counts as installed and
      `pip_install` never corrects it.
    * `==X.Y.*` was compared as an exact tuple, so a MATCHING install looked
      missing and pip re-ran on every startup — the regression the BUG FIX note
      in `is_installed` records for the specifier-parsing half.

    Every case below was cross-checked against `packaging.specifiers` (the PEP
    440 reference) over a 225-case matrix; these are the ones that pin the two
    operators, including both sides of each boundary.
    """
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT / "tests"))
    import stubs

    stubs.install()
    from harness import import_ext

    utils = import_ext("utils")
    satisfied = utils._spec_satisfied

    # compatible release: >= floor AND == <all but the last segment>.*
    assert satisfied("1.4.5", "~=1.4") is True
    assert satisfied("1.9.9", "~=1.4") is True, "a later minor of the same major is compatible"
    assert satisfied("2.0", "~=1.4") is False, "~=X.Y is capped at the next major"
    assert satisfied("1.3.9", "~=1.4") is False, "below the floor"
    assert satisfied("2.2.1", "~=2.2.0") is True
    assert satisfied("2.3.0", "~=2.2.0") is False, "~=X.Y.Z is capped at the next minor"
    assert satisfied("2.1.9", "~=2.2.0") is False, "below the floor"
    assert satisfied("1.4", "~=1.4") is True, "the floor itself is included"
    # `~=X` names no release prefix at all, so PEP 440 rejects the specifier and
    # no installed version can satisfy it. Without the guard it degrades to a
    # bare `>=X` (an empty prefix matches everything), which is how a typo'd
    # requirement would silently accept the next major.
    assert satisfied("2.0", "~=2") is False
    assert satisfied("9.9", "~=2") is False

    # == / != prefix wildcards
    assert satisfied("1.4.2", "==1.4.*") is True, "a matching prefix must NOT look missing"
    assert satisfied("1.4.0", "==1.4.*") is True
    assert satisfied("1.5.0", "==1.4.*") is False
    assert satisfied("1.4.2", "!=1.4.*") is False
    assert satisfied("1.5.0", "!=1.4.*") is True
    assert satisfied("1.4.2", "==*") is True, "a bare wildcard matches every version"

    # the ordinary comparisons keep their meaning (both sides of each boundary)
    for spec, expected in (
        (">=1.5.2", True),
        (">=1.5.3", False),
        ("<=1.5.2", True),
        ("<=1.5.1", False),
        ("==1.5.2", True),
        ("==1.5.3", False),
        ("!=1.5.2", False),
        ("!=1.5.3", True),
        (">1.5.1", True),
        (">1.5.2", False),
        ("<1.5.3", True),
        ("<1.5.2", False),
        ("", True),
    ):
        assert satisfied("1.5.2", spec) is expected, f"1.5.2 {spec!r}"

    # a specifier this subset does not understand is not silently a failure:
    # it reads as satisfied, so a stray form cannot make pip re-run every start
    assert satisfied("1.5.2", "===1.5.2") is True


def test_the_requirement_checker_records_its_pre_release_limitation():
    """The documented deviation, pinned so extending it stays deliberate.

    A pre-release suffix on the INSTALLED version is reduced to its numeric
    segments, so `1.5.2rc1` orders ABOVE `1.5.2` (PEP 440 says below). Fixing
    that needs the full comparator; `packaging` cannot be assumed in the user's
    ComfyUI Python at startup, and the partial alternatives were measured to
    introduce new deviations (see `_spec_satisfied`'s docstring). No requirement
    in this repository carries a pre-release. If that ever changes, this test
    failing is the intended signal to implement the ordering properly.
    """
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT / "tests"))
    import stubs

    stubs.install()
    from harness import import_ext

    utils = import_ext("utils")
    assert utils._spec_satisfied("1.5.2rc1", ">=1.5.2") is True, (
        "the pre-release limitation changed — update _spec_satisfied's docstring "
        "and this pin together (PEP 440 itself says False)"
    )


# ---------------------------------------------------------------------------
# the startup dependency bootstrap: name / version parsing and range enforcement
#
# Measured 2026-12-15 by mutation: `_spec_satisfied` is the only part of this
# path the suite pinned. Everything AROUND it — `_requirement_name`,
# `_version_tuple`, `requirement_satisfied`, `is_installed` and the
# RANGE ENFORCEMENT return — survived all 730 tests, i.e. the half of the
# bootstrap that decides whether ComfyUI re-runs pip at all was unproven.
# ---------------------------------------------------------------------------
def _utils():
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT / "tests"))
    import stubs

    stubs.install()
    from harness import import_ext

    return import_ext("utils")


def test_requirement_name_strips_every_separator_form():
    """`_requirement_name` has to cut a PEP 508 requirement down to the bare
    distribution name, because `is_installed` probes importlib with it and
    `requirement_satisfied` slices the specifier off with `[len(name):]`.

    The separator scan is order-dependent and every separator is load-bearing:
    measured, dropping `"["` and dropping `"@"` each survived the whole suite.
    A name that keeps its extras or its direct-reference URL makes
    `importlib.metadata.version()` raise `PackageNotFoundError`, so
    `is_installed` answers False and `pip install "pkg[extra]>=1.0"` re-runs on
    EVERY ComfyUI startup — the exact regression the BUG FIX note in
    `is_installed` records, reintroduced through the other half of the parse.
    """
    utils = _utils()
    name = utils._requirement_name
    assert name("markdownify>=0.14.0") == "markdownify"
    assert name("hf_xet>=1.5.2,<2.0.0") == "hf_xet", "the first separator cuts, not the last"
    assert name("pkg[extra]>=1.0") == "pkg", "extras are cut even though '>' comes first"
    assert name("pkg[extra]") == "pkg"
    assert name("pkg @ https://example.com/pkg.whl") == "pkg", "a direct reference is cut"
    assert name("pkg>=1.0 ; python_version<'3.13'") == "pkg", "an environment marker is cut"
    assert name("pkg!=1.2") == "pkg"
    assert name("pkg~=1.4") == "pkg"
    assert name("pkg<=2") == "pkg"
    assert name("  pkg  ") == "pkg", "surrounding whitespace is stripped"
    assert name("zope.interface") == "zope.interface", "a dotted name has no separator"
    assert name("") == "", "an empty requirement has no name (see the bootstrap pin)"


def test_version_tuple_reduces_a_version_to_its_numeric_segments():
    """`_version_tuple` is what makes the comparison numeric rather than
    lexical, and both of its truncations are load-bearing:

    * `[:4]` — measured, `[:3]` survived the suite. A four-segment installed
      version (`1.2.3.4`) is then compared against a three-segment spec as
      `1.2.3.4` vs `1.2.3.0`, so `==1.2.3` still matches but `>1.2.3.1` is
      answered with a truncated tuple.
    * `split("+")[0].split("-")[0]` — the local version and any legacy `-rN`
      suffix are not release segments. Measured, dropping both survived:
      `1.5.2+cpu` would then contribute the `2` of `cpu`… it does not, but
      `1.5.2-1` would contribute a `1` and order ABOVE `1.5.2`, which is how a
      local build starts looking newer than the floor it was built from.
    """
    utils = _utils()
    version = utils._version_tuple
    assert version("1.5.2") == (1, 5, 2)
    assert version("1.5") == (1, 5), "a shorter spec is a prefix, not a different release"
    assert version("1.2.3.4") == (1, 2, 3, 4), "four segments are kept"
    assert version("1.2.3.4.5") == (1, 2, 3, 4), "and only four"
    assert version("1.5.2+cpu") == (1, 5, 2), "a local version is not a release segment"
    assert version("1.5.2-1") == (1, 5, 2), "a legacy separator suffix is not either"
    assert version("1.5.2rc1") == (1, 5, 2, 1), "the documented pre-release reduction"
    assert version("abc") == (0,), "no digits at all still yields a comparable tuple"


def test_requirement_satisfied_needs_every_specifier_of_the_list():
    """A requirement may carry several comma-separated specifiers and ALL of
    them must hold. Measured: `all(...)` -> `any(...)` survived the whole suite.

    `hf_xet>=1.5.2,<2.0.0` is the live example in requirements.txt: with `any`,
    an installed 3.1 satisfies `>=1.5.2` and counts as installed, so the `<2.0.0`
    ceiling is nominal and pip never corrects it — the same "pin is nominal"
    failure mode `_spec_satisfied`'s docstring records for `~=`.
    """
    utils = _utils()
    import importlib.metadata

    real_version = importlib.metadata.version

    def fake_version(name: str) -> str:
        if name == "hf_xet":
            return "3.1.0"
        return real_version(name)

    importlib.metadata.version = fake_version  # type: ignore[assignment]
    try:
        assert utils.requirement_satisfied("hf_xet>=1.5.2,<2.0.0") is False, (
            "a version above the ceiling must not count as satisfied"
        )
        assert utils.requirement_satisfied("hf_xet>=1.5.2") is True, "the floor alone is met"
        assert utils.requirement_satisfied("hf_xet<2.0.0") is False
    finally:
        importlib.metadata.version = real_version  # type: ignore[assignment]

    # a missing distribution is False regardless of the specifiers
    assert utils.requirement_satisfied("definitely-not-installed-pkg>=1.0") is False
    # no specifier at all is satisfied by any install
    assert utils.requirement_satisfied("pytest") is True
    # `,` is NOT one of the name separators (a specifier always opens with an
    # operator, so it never needs to be): a malformed trailing comma keeps the
    # comma in the probed name, the distribution is not found and the answer is
    # False. requirements.txt cannot carry one — the equality gate above pins it
    # to pyproject's dependency list — so this is recorded, not "fixed".
    assert utils.requirement_satisfied("pytest,") is False


def test_is_installed_enforces_the_version_range_not_just_the_name():
    """The RANGE ENFORCEMENT return of `is_installed`.

    `is_installed` is the gate in `__init__.py`: a distribution that IS present
    but out of range must count as MISSING, so `pip_install` corrects it at
    startup instead of the pin in requirements.txt being nominal. Measured:
    replacing the final `return requirement_satisfied(package_name)` with
    `return True` survived all 730 tests, i.e. nothing proved the enforcement
    runs at all — the whole reason the BUG FIX / RANGE ENFORCEMENT notes exist.

    Also pinned: the bare-name probe (the BUG FIX half — probing importlib with
    the full specifier made every requirement look missing and re-ran pip on
    every startup), the importlib-fallback for import-only names, and the empty
    name answering False.
    """
    utils = _utils()
    import importlib.metadata
    import importlib.util

    real_distribution = importlib.metadata.distribution
    real_version = importlib.metadata.version
    real_find_spec = importlib.util.find_spec

    class _Dist:
        pass

    def fake_distribution(name: str):
        if name == "hf_xet":
            return _Dist()
        raise importlib.metadata.PackageNotFoundError(name)

    def fake_version(name: str) -> str:
        if name == "hf_xet":
            return "3.1.0"
        return real_version(name)

    def fake_find_spec(name: str, package=None):
        if name == "aiohttp":
            return object()
        return real_find_spec(name, package)

    importlib.metadata.distribution = fake_distribution  # type: ignore[assignment]
    importlib.metadata.version = fake_version  # type: ignore[assignment]
    importlib.util.find_spec = fake_find_spec  # type: ignore[assignment]
    try:
        # present but above the ceiling -> MISSING, so pip corrects it
        assert utils.is_installed("hf_xet>=1.5.2,<2.0.0") is False, (
            "an out-of-range install must count as missing (RANGE ENFORCEMENT)"
        )
        # present and in range -> installed, with the specifier in the argument
        assert utils.is_installed("hf_xet>=1.5.2") is True
        # the BUG FIX half: the specifier never reaches the importlib probe
        assert utils.is_installed("hf_xet>=0.0.1") is True
        # an import-only name (no dist metadata) is found through find_spec
        assert utils.is_installed("aiohttp") is True
        # a name nothing knows about
        assert utils.is_installed("definitely-not-installed-pkg") is False
        assert utils.is_installed("definitely-not-installed-pkg>=1.0") is False
    finally:
        importlib.metadata.distribution = real_distribution  # type: ignore[assignment]
        importlib.metadata.version = real_version  # type: ignore[assignment]
        importlib.util.find_spec = real_find_spec  # type: ignore[assignment]

    assert utils.is_installed("") is False, "an empty requirement has no name to probe"
    assert utils.is_installed("   ") is False


def test_pip_install_receives_the_full_specifier_as_one_argv_element():
    """`pip_install` gets the requirement VERBATIM (so the version constraint
    survives into the install) and passes it as a single argv element with no
    shell — the S603 triage note in `py/utils.py` claims exactly that, and
    nothing pinned it. `check=True` is what turns a failing pip into a raised
    CalledProcessError instead of a silently half-installed extension.
    """
    utils = _utils()
    import subprocess

    calls: list[tuple] = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    real = subprocess.run
    subprocess.run = fake_run  # type: ignore[assignment]
    try:
        utils.pip_install("hf_xet>=1.5.2,<2.0.0")
    finally:
        subprocess.run = real  # type: ignore[assignment]

    assert len(calls) == 1, calls
    argv, kwargs = calls[0]
    assert argv == [__import__("sys").executable, "-m", "pip", "install", "hf_xet>=1.5.2,<2.0.0"], argv
    assert kwargs.get("check") is True, "a failing pip must raise, not pass silently"


def test_the_bootstrap_never_hands_pip_an_empty_requirement():
    """`__init__.py` filters requirements.txt down to what `is_installed` /
    `pip_install` see, and a blank line must be dropped THERE.

    `is_installed("")` answers False (honestly: nothing named `""` is
    installed), so an empty entry falls into `uninstalled_package` and reaches
    `pip_install("")` — `pip install ""` exits non-zero, `check=True` raises,
    and the whole extension import dies, i.e. ComfyUI would not load this node
    at all. requirements.txt carries no blank line today, which is the only
    reason this never fired, and a blank line is a NATURAL edit (grouping the
    list with a comment) that `test_requirements_matches_pyproject_dependencies`
    does not see — it filters blanks out of its own comparison.
    """
    entry = (REPO_ROOT / "__init__.py").read_text(encoding="utf-8")
    assert 'if x and not x.startswith("#")' in entry, (
        "__init__.py must drop blank requirements lines as well as comments — "
        "an empty entry reaches pip_install and aborts the extension import"
    )

    # and the runtime list is still exactly the declared dependency list
    utils = _utils()
    lines = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    parsed = [x.strip() for x in lines]
    parsed = [x for x in parsed if x and not x.startswith("#")]
    assert parsed == _pyproject()["project"]["dependencies"]
    assert all(x for x in parsed), "no empty entry may reach is_installed"
    assert all(utils._requirement_name(x) for x in parsed), "every entry has a name to probe"


def test_the_linter_pin_covers_every_readme_language():
    """The four READMEs are one documented surface (the permanent regulation
    requires all four languages to stay in sync), and `README.md` is only one of
    them. Measured: bumping the badge in README.ja.md / README.zh-CN.md /
    README.zh-TW.md alone left every gate green, because
    `test_the_linter_pin_is_the_same_everywhere_it_is_declared` reads README.md
    only — a reader of the Japanese README is then told a ruff version the
    repository does not pin.

    The same scan also proves the pin has no FIFTH home: the degraded-job test
    used to spell `ruff==0.17.5` out literally, which made a ruff bump fail a
    test whose message blames the workflow instead of the stale literal.
    """
    pin = next(req.split("==")[1] for req in _pyproject()["dependency-groups"]["dev"] if req.startswith("ruff=="))
    for name in ("README.md", "README.ja.md", "README.zh-CN.md", "README.zh-TW.md"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        badges = set(re.findall(r"badge/Ruff-([\w.]+)-", text))
        assert badges == {pin}, f"{name} advertises {sorted(badges)} but the pin is {pin}"

    for name in ("tests/test_native_workflow_contract.py", "tests/test_distribution.py"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        stray = set(re.findall(r"\bruff==([\w.]+)", text))
        assert stray <= {pin}, f"{name} hardcodes {sorted(stray)} — derive the pin instead of spelling it out"


def test_the_python_target_is_the_same_in_every_config_that_declares_it():
    """Four places name the Python the backend is written for, and the config
    consolidation put three of them in the SAME file without comparing them.

    * `[project].requires-python` — the install floor ComfyUI / pip enforce;
    * `[tool.ruff].target-version` — which pyupgrade rewrites Ruff applies;
    * `[tool.mypy].python_version` — the stdlib typing surface mypy checks
      against;
    * ci.yml's `verify` job `python-version` — the interpreter the gates and
      the suite actually run on.

    Measured 2026-12-15: moving mypy's `python_version` to 3.13 and Ruff's
    `target-version` to py313 each survived all 774 tests. Both drifts are
    silent and both are the exact failure class the consolidation was supposed
    to end — mypy then proves the code against a NEWER stdlib than the floor
    supports (an `X | Y` annotation or a 3.13-only signature type-checks green
    and raises at import on a 3.12 install), and Ruff stops offering the
    py312-safe rewrites / starts offering ones the floor cannot run.

    `line-length` is deliberately NOT pinned here: changing it is caught by the
    CI `ruff format --check` and `ruff check` (E501) steps themselves, which
    is a stronger gate than a string comparison.
    """
    project = _pyproject()
    floor = project["project"]["requires-python"]
    match = re.fullmatch(r">=\s*(\d+)\.(\d+)", floor.strip())
    assert match, f"requires-python must be a simple >= floor, got {floor!r}"
    floor_minor = int(match.group(2))

    ruff_target = project["tool"]["ruff"]["target-version"]
    assert ruff_target == f"py3{floor_minor}", (
        f"[tool.ruff].target-version {ruff_target!r} must follow requires-python {floor!r}"
    )

    mypy_version = project["tool"]["mypy"]["python_version"]
    assert mypy_version == f"3.{floor_minor}", (
        f"[tool.mypy].python_version {mypy_version!r} must follow requires-python {floor!r} — "
        "mypy otherwise proves the backend against a newer stdlib than the floor supports"
    )

    import yaml

    ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    for job_name in ("verify", "verify-no-native"):
        steps = ci["jobs"][job_name]["steps"]
        pinned = [
            (step.get("with") or {}).get("python-version")
            for step in steps
            if str(step.get("uses", "")).startswith("actions/setup-python@")
        ]
        assert pinned == [f"3.{floor_minor}"], f"{job_name} runs the gates on {pinned} but the floor is {floor!r}"


def test_the_pytest_config_pins_the_asyncio_fixture_loop_scope():
    """`tests/pytest.ini` must state pytest-asyncio's fixture loop scope.

    The option was never set, so every run of both CI jobs printed
    `PytestDeprecationWarning: The configuration option
    "asyncio_default_fixture_loop_scope" is unset.` — and, the part that
    matters more than a clean log, the effective value stayed IMPLICIT. The
    installed plugin (pytest_asyncio/plugin.py 1.5.0, `_pytest_asyncio_fixture`)
    resolves it as

        default_loop_scope = config.getini("asyncio_default_fixture_loop_scope")
        if default_loop_scope == "fixture-scope":
            default_loop_scope = fixturedef.scope
        loop_scope = func._loop_scope or default_loop_scope or fixturedef.scope

    An unset ini is `""`, which is falsy, so `loop_scope` falls through to
    `fixturedef.scope`: **`fixture-scope` is the spelling that pins today's
    behaviour exactly**, while the plugin's own deprecation note states that a
    future version defaults to "function". Writing the current behaviour down is
    what keeps a dependency bump from changing which event loop the async
    fixtures run on unnoticed — the same "config drift after a consolidation"
    class this module already pins for the mypy `files` list and the Ruff pin.

    The value is asserted, not merely its presence: `function` would silence the
    same warning while quietly being the FUTURE default rather than the current
    behaviour, and the two differ as soon as a class/module/session-scoped async
    fixture appears.
    """
    import configparser

    ini = configparser.ConfigParser()
    ini.read(REPO_ROOT / "tests" / "pytest.ini", encoding="utf-8")
    assert ini.has_section("pytest"), "tests/pytest.ini lost its [pytest] section"
    value = ini.get("pytest", "asyncio_default_fixture_loop_scope", fallback=None)
    assert value == "fixture-scope", (
        "tests/pytest.ini must pin asyncio_default_fixture_loop_scope to the plugin's "
        f"current effective behaviour ('fixture-scope'), got {value!r}"
    )
