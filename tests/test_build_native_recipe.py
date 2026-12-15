"""Behavioural contract tests for ``scripts/build-native.sh``'s BUILD RECIPES.

``test_build_native_script.py`` pins the argument gate (target table, PGO
rules), the host guards and the dispatcher's ``case`` line. What the
dispatcher then DOES had no test at all: the cargo/maturin argv, the glibc
floor inside the target triple, the EXCLUSIVE abi3/abi3t feature sets, the
wheel the glob picks, and the ``<tag>/<file name>`` the artifact is written to.
Every one of those could be changed with the suite staying green — measured
by mutation (each of these survived before this module existed):

* ``wheel_arch="win_arm64"`` -> ``win_amd64`` (an x64 wheel staged as ARM64),
* ``tag="windows-${arch}t"`` -> ``windows-${arch}`` (an abi3t binary published
  as the GIL artifact — the two share the file name ``mm_core.pyd``, so the
  directory is the ONLY thing that separates them),
* ``mm_core.pyd`` -> ``mm_core.abi3.pyd`` (a name Windows CPython cannot
  resolve at all),
* the linux/macOS ``mm_core.abi3t.so`` output name and the ``t`` tag suffix,
* ``--no-default-features`` dropped from the ``ft`` builds (abi3 + abi3t
  together make the produced flavour HOST-dependent),
* ``GLIBC_FLOOR`` 2.28 -> 2.34, or the floor dropped from the triple,
* the 5 MiB per-binary budget and the macOS doubled/sliced budget.

The recipes are executed here against a FAKE toolchain inside a throwaway
copy of the repository layout, so no compiler, no network and no real
artifact is involved — and the committed ``native/bin/`` is never
written to (the script derives every path from its own location).

The fake ``maturin`` drops DECOY wheels (the other flavour, the other
Windows architecture), so a widened or mis-arch'd glob cannot pass by
luck. Freshness tests model successful builds that only emitted a wheel for
another platform, while an older matching wheel is still in the worktree.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from harness import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "build-native.sh"

# Every target the dispatcher accepts, with the recipe it must produce.
#   tool     — the build tool the recipe drives
#   flavour  — the Stable-ABI flavour (the `ft` Cargo feature)
#   tag      — the bin/ directory the artifact must land in
#   name     — the file name inside it (Windows keeps the plain .pyd in BOTH
#              flavours: PEP 803 changes the ABI, not the extension suffix)
LINUX_TARGETS = {
    "linux-x86_64": ("x86_64", "abi3", "linux-x86_64", "mm_core.abi3.so"),
    "linux-aarch64": ("aarch64", "abi3", "linux-aarch64", "mm_core.abi3.so"),
    "linux-x86_64t": ("x86_64", "ft", "linux-x86_64t", "mm_core.abi3t.so"),
    "linux-aarch64t": ("aarch64", "ft", "linux-aarch64t", "mm_core.abi3t.so"),
}
WINDOWS_TARGETS = {
    "windows-x86_64": ("x86_64", "abi3", "windows-x86_64", "mm_core.pyd", "win_amd64"),
    "windows-x86_64t": ("x86_64", "ft", "windows-x86_64t", "mm_core.pyd", "win_amd64"),
    "windows-arm64": ("arm64", "abi3", "windows-arm64", "mm_core.pyd", "win_arm64"),
    "windows-arm64t": ("arm64", "ft", "windows-arm64t", "mm_core.pyd", "win_arm64"),
}
MACOS_TARGETS = {
    "macos-universal2": ("abi3", "macos-universal2", "mm_core.abi3.so"),
    "macos-universal2t": ("ft", "macos-universal2t", "mm_core.abi3t.so"),
}

GLIBC_FLOOR = "2.28"
SIZE_BUDGET = 5 * 1024 * 1024


def _bash_executable() -> str:
    """Find real Bash, never Windows System32's WSL launcher."""
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
            root = os.environ.get(variable)
            if root:
                candidates.extend(
                    [
                        os.path.join(root, "Git", "bin", "bash.exe"),
                        os.path.join(root, "Programs", "Git", "bin", "bash.exe"),
                    ]
                )
    for path in candidates:
        if path and os.path.isfile(path) and "system32" not in path.lower().replace("/", os.sep).split(os.sep):
            return path
    pytest.skip("Git Bash is required (the Windows WSL launcher is not a native shell)")


# ---------------------------------------------------------------------------
# Fake toolchain. Each tool is a `#!/bin/sh` wrapper that execs a Python
# implementation with THIS interpreter (absolute, posix-form path — a Windows
# `C:\…` path is not portable through sh), so no `python3` lookup ambiguity
# and no dependency on the host's tooling beyond coreutils.
# ---------------------------------------------------------------------------
# `cwd` is part of the record: both recipes are LOCATION-DEPENDENT. `cargo
# zigbuild` writes into `target/<triple>/release/` relative to the workspace, and
# maturin resolves `native/pyproject.toml` (whose `manifest-path` is
# `crates/mm-core/Cargo.toml`) from the invocation directory — so the script's
# `cd "$NATIVE_DIR"` is load-bearing and the relative `--out` it pairs with is
# only meaningful next to it. Measured: replacing that `cd` with a no-op
# survived the whole suite while the recorded argv stayed identical.
_RECORDER = """
import json, os, sys
def record(tool, argv, **extra):
    with open(os.environ["MM_FAKE_LOG"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"tool": tool, "argv": argv, "cwd": os.getcwd(), **extra}) + "\\n")
"""

_CARGO_IMPL = (
    _RECORDER
    + """
from pathlib import Path
argv = sys.argv[1:]
record("cargo", argv, rustflags=os.environ.get("RUSTFLAGS", ""))
# cargo zigbuild --release --target <triple>[.<glibc floor>] -p mm-core [...]
triple = argv[argv.index("--target") + 1].split(".")[0]
out = Path.cwd() / "target" / triple / "release"
out.mkdir(parents=True, exist_ok=True)
size = int(os.environ.get("MM_FAKE_ARTIFACT_SIZE", "4096"))
(out / "libmm_core.so").write_bytes(b"MM" + bytes(max(0, size - 2)))
"""
)

# maturin's wheel layout is `mm_core/__init__.py` + `mm_core/mm_core.<suffix>`
# (measured with the CI-pinned maturin 1.15.0 on this very workspace), and the
# abi3t ABI tag is the compressed `abi3.abi3t` form (maturin wheel_tag.rs; the
# ARM64 CI run recorded `mm_core-0.4.0-cp315-abi3.abi3t-win_arm64.whl`).
_MATURIN_IMPL = (
    _RECORDER
    + """
import zipfile
from pathlib import Path
argv = sys.argv[1:]
record("maturin", argv)
features = argv[argv.index("--features") + 1].split(",") if "--features" in argv else []
flavour = "ft" if "ft" in features else "abi3"
platform = os.environ["MM_FAKE_WHEEL_PLATFORM"]
out = Path(argv[argv.index("--out") + 1])
out.mkdir(parents=True, exist_ok=True)
other_platform = {"win_arm64": "win_amd64", "win_amd64": "win_arm64"}.get(platform, platform)

def emit(plat, flav, version="0.4.0"):
    tags = "cp315-abi3.abi3t" if flav == "ft" else "cp312-abi3"
    wheel = out / f"mm_core-{version}-{tags}-{plat}.whl"
    ext = ".pyd" if plat.startswith("win_") else (".abi3t.so" if flav == "ft" else ".abi3.so")
    marker = f"{plat}:{flav}".encode()
    size = int(os.environ.get("MM_FAKE_ARTIFACT_SIZE", "4096"))
    payload = marker + bytes(max(0, size - len(marker)))
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mm_core/__init__.py", "")
        archive.writestr(f"mm_core/mm_core{ext}", payload)
        archive.writestr("mm_core-0.4.0.dist-info/METADATA", "Name: mm-core\\n")
        if os.environ.get("MM_FAKE_DUPLICATE_EXT") == "1":
            # A SECOND member with the artifact suffix: extract_from_wheel's
            # "exactly one" member guard must refuse the ambiguity instead of
            # shipping whichever member the zip order lists first.
            archive.writestr(f"mm_core/duplicate{ext}", b"duplicate-member")

scenario = os.environ.get("MM_FAKE_WHEEL_SCENARIO", "normal")
emit(platform, flavour)
if scenario == "ambiguous":
    emit(platform, flavour, "0.4.1")
elif scenario == "normal":
    # Decoys must not match the current build's architecture or ABI glob.
    emit(platform, "abi3" if flavour == "ft" else "ft")
    if other_platform != platform:
        emit(other_platform, flavour)
        emit(other_platform, "abi3" if flavour == "ft" else "ft")
"""
)

# lipo: `-info` prints, `-thin` writes a slice. Model unequal slices too: an
# oversized slice can exist even when the complete fat file is under 10 MiB.
_LIPO_IMPL = (
    _RECORDER
    + """
from pathlib import Path
argv = sys.argv[1:]
record("lipo", argv)
if "-info" in argv:
    print("Architectures in the fat file: x86_64 arm64")
elif "-thin" in argv:
    source = Path(argv[0])
    dest = Path(argv[argv.index("-output") + 1])
    arch = argv[argv.index("-thin") + 1]
    if arch == os.environ.get("MM_FAKE_LIPO_FAILURE"):
        sys.exit(f"lipo: no {arch} slice")
    size = source.stat().st_size
    x86_size = int(os.environ.get("MM_FAKE_X86_SLICE_SIZE", size // 2))
    # Default: the two slices split the fat file exactly, as a real lipo does.
    # The override models the case the per-slice gate cannot reach — BOTH slices
    # inside the single-arch budget while the FAT FILE itself is over its own
    # (doubled) budget, i.e. the only input that exercises `finish`'s budget.
    arm64_size = int(os.environ.get("MM_FAKE_ARM64_SLICE_SIZE", size - x86_size))
    dest.write_bytes(bytes(x86_size if arch == "x86_64" else arm64_size))
else:
    sys.exit(f"unexpected lipo invocation: {argv}")
"""
)

_RUSTUP_IMPL = _RECORDER + '\nrecord("rustup", sys.argv[1:])\n'


def _sandbox(tmp_path: Path, *, host: str, wheel_platform: str = "", artifact_size: int = 4096) -> dict[str, str]:
    """A throwaway repo layout + fake toolchain; returns the script's env.

    ``host`` is what ``uname -s`` answers. It is installed as a ``$BASH_ENV``
    shell FUNCTION, not as a PATH entry: Git for Windows' ``bin\\bash.exe``
    wrapper PREPENDS ``<Git>\\usr\\bin`` to PATH, so a PATH-only ``uname`` fake
    loses to the runner's real one (the incident that made the sibling module
    adopt this mechanism).
    """
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copyfile(SCRIPT, root / "scripts" / "build-native.sh")
    (root / "native").mkdir()

    tools = tmp_path / "tools"
    tools.mkdir()
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    implementations = {"cargo": _CARGO_IMPL, "maturin": _MATURIN_IMPL, "lipo": _LIPO_IMPL, "rustup": _RUSTUP_IMPL}
    for name, source in implementations.items():
        impl = tools / f"{name}.py"
        impl.write_text(source, encoding="utf-8", newline="\n")
        wrapper = bin_dir / name
        wrapper.write_text(f'#!/bin/sh\nexec "$MM_FAKE_PY" "{impl.as_posix()}" "$@"\n', encoding="utf-8", newline="\n")
        wrapper.chmod(0o755)
    # rustc only answers `rustc -vV` (the ARM64 host guard reads its host line).
    rustc_host = "aarch64-pc-windows-msvc" if host == "arm64-windows" else "x86_64-pc-windows-msvc"
    (bin_dir / "rustc").write_text(
        f"#!/bin/sh\necho 'rustc 1.100.1'\necho 'host: {rustc_host}'\n", encoding="utf-8", newline="\n"
    )
    (bin_dir / "rustc").chmod(0o755)

    uname = {"linux": "Linux", "darwin": "Darwin"}.get(host, "MINGW64_NT-10.0-26100")
    bash_env = tmp_path / "fake_host.sh"
    bash_env.write_text(f"uname() {{ echo '{uname}'; }}\n", encoding="utf-8", newline="\n")

    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "MM_CORE_COMMIT": "test",
        "BASH_ENV": bash_env.as_posix(),
        "MM_FAKE_PY": Path(sys.executable).as_posix(),
        "MM_FAKE_LOG": (tmp_path / "argv.jsonl").as_posix(),
        "MM_FAKE_WHEEL_PLATFORM": wheel_platform,
        "MM_FAKE_ARTIFACT_SIZE": str(artifact_size),
    }


def _build(
    tmp_path: Path,
    target: str,
    *args: str,
    host: str,
    wheel_platform: str = "",
    size: int = 4096,
    stale_wheel: tuple[str, str] | None = None,
    committed_artifact: tuple[str, bytes] | None = None,
    extra_env: dict[str, str] | None = None,
):
    env = _sandbox(tmp_path, host=host, wheel_platform=wheel_platform, artifact_size=size)
    env.update(extra_env or {})
    root = tmp_path / "repo"
    if committed_artifact:
        # The `main` / PR checkout shape: native/bin/<tag>/ already carries the
        # PREVIOUS release's binary. Nothing in a build may accept it as this
        # build's output.
        relative, payload = committed_artifact
        artifact = root / "native" / "bin" / relative
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(payload)
    if stale_wheel:
        wheel_name, member = stale_wheel
        wheel = root / "native" / "target" / "wheels" / wheel_name
        wheel.parent.mkdir(parents=True)
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr(member, b"PREVIOUS BUILD")
    proc = subprocess.run(
        [_bash_executable(), str(root / "scripts" / "build-native.sh"), "--target", target, *args],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    log = tmp_path / "argv.jsonl"
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return proc, calls, root / "native" / "bin"


def _features(argv: list[str]) -> list[str]:
    return argv[argv.index("--features") + 1].split(",") if "--features" in argv else []


def _single(calls: list[dict], tool: str) -> dict:
    matches = [c for c in calls if c["tool"] == tool]
    assert len(matches) == 1, (tool, calls)
    return matches[0]


def _assert_native_cwd(call: dict, bin_root: Path) -> None:
    """The tool ran in ``native/`` — the workspace the recipe builds.

    ``build-native.sh`` is invoked from the REPOSITORY ROOT (every CI build job
    and the documented manual procedure run ``./scripts/build-native.sh``), so
    ``cd "$NATIVE_DIR"`` is what puts cargo's ``target/<triple>/release`` and
    maturin's ``pyproject.toml`` (whose ``manifest-path`` is
    ``crates/mm-core/Cargo.toml``) under ``native/``. Measured: replacing that
    ``cd`` with a no-op survived the whole suite — the recorded argv is
    identical either way, and the fake toolchain did not record where it ran.
    """
    assert os.path.samefile(call["cwd"], bin_root.parent), call


def _assert_maturin_argv(call: dict, *extra: str) -> None:
    """maturin's argv EXACTLY: ``build --release --out <fresh dir>`` + the recipe.

    ``build_and_extract_wheel`` is a subshell function that shifts its three
    positional arguments off ``$@`` before ``maturin build --release --out
    "$wheel_dir" "$@"``. A ``shift 3`` -> ``shift 2`` slip therefore appends the
    artifact's DESTINATION PATH to the maturin argv — measured SURVIVED, because
    every existing assertion indexes a flag and a stray positional is invisible
    to all of them (a real maturin would then treat it as a manifest path).
    Pinning the whole tuple is what makes the shift count observable.
    """
    argv = call["argv"]
    assert argv[:3] == ["build", "--release", "--out"], argv
    # `mktemp -d target/wheels/build.XXXXXXXX` relative to native/: a directory
    # of THIS build only, which is the freshness rule of build_and_extract_wheel.
    assert argv[3].startswith("target/wheels/build."), argv
    assert argv[4:] == list(extra), argv


# ---------------------------------------------------------------------------
# Linux: cargo-zigbuild argv + the artifact's tag directory and file name
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", sorted(LINUX_TARGETS))
def test_linux_recipe_drives_cargo_with_the_right_triple_features_and_output(tmp_path, target):
    arch, flavour, tag, name = LINUX_TARGETS[target]
    proc, calls, bin_root = _build(tmp_path, target, "--size-gate", host="linux")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    cargo = [c for c in calls if c["tool"] == "cargo"]
    assert len(cargo) == 1, calls
    argv = cargo[0]["argv"]
    assert argv[:2] == ["zigbuild", "--release"], argv
    # The glibc floor is part of the TARGET TRIPLE (cargo-zigbuild's
    # `<triple>.<version>` form) — it is what widens coverage to Debian 10 /
    # Ubuntu 20.04+, and dropping it silently narrows the shipped platform set.
    assert argv[argv.index("--target") + 1] == f"{arch}-unknown-linux-gnu.{GLIBC_FLOOR}", argv
    assert argv[argv.index("-p") + 1] == "mm-core", argv
    if flavour == "ft":
        # EXCLUSIVE feature set: `stable-abi` (the crate default) must be OFF,
        # otherwise abi3 + abi3t are both enabled and the produced flavour
        # depends on the BUILD HOST's Python.
        assert "--no-default-features" in argv, argv
        assert _features(argv) == ["extension-module", "ft"], argv
    else:
        assert "--no-default-features" not in argv, argv
        assert "--features" not in argv, argv
    _assert_native_cwd(_single(calls, "cargo"), bin_root)
    artifact = bin_root / tag / name
    assert artifact.is_file(), sorted(p.relative_to(bin_root).as_posix() for p in bin_root.rglob("*"))
    assert [p.name for p in bin_root.iterdir()] == [tag]
    assert "size gate: OK" in proc.stdout


@pytest.mark.parametrize("target", ["linux-x86_64", "linux-aarch64"])
def test_linux_pgo_profile_is_passed_through_rustflags(tmp_path, target):
    profile = tmp_path / "merged.profdata"
    profile.write_bytes(b"profile")
    proc, calls, _ = _build(tmp_path, target, "--pgo", str(profile), host="linux")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    rustflags = next(c for c in calls if c["tool"] == "cargo")["rustflags"]
    assert f"-Cprofile-use={profile.as_posix()}" in rustflags or f"-Cprofile-use={profile}" in rustflags
    # The warn-missing-function flag is what the profile-applied gate counts.
    assert "-Cllvm-args=-pgo-warn-missing-function" in rustflags


def test_the_glibc_floor_is_a_documented_override(tmp_path):
    """``MM_GLIBC_FLOOR`` is the script's only portability knob — and the
    single place the floor value exists in the build path (nothing else in the
    recipe reads it, so a broken interpolation lands in the target triple or
    not at all). The default is pinned by the recipe test above; this pins the
    override, which is what a future floor raise would use.
    """
    proc, calls, _ = _build(
        tmp_path, "linux-aarch64", "--size-gate", host="linux", extra_env={"MM_GLIBC_FLOOR": "2.31"}
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    argv = next(c for c in calls if c["tool"] == "cargo")["argv"]
    assert argv[argv.index("--target") + 1] == "aarch64-unknown-linux-gnu.2.31", argv


def test_the_per_binary_size_gate_is_five_mib(tmp_path):
    """The script's own hard gate: 5 MiB passes, one byte more does not."""
    proc, _, bin_root = _build(tmp_path, "linux-x86_64", "--size-gate", host="linux", size=SIZE_BUDGET)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert (bin_root / "linux-x86_64" / "mm_core.abi3.so").stat().st_size == SIZE_BUDGET


def test_an_over_budget_artifact_fails_the_size_gate(tmp_path):
    proc, _, _ = _build(tmp_path, "linux-x86_64", "--size-gate", host="linux", size=SIZE_BUDGET + 1)
    assert proc.returncode == 1
    assert "SIZE BUDGET EXCEEDED" in proc.stderr
    assert f"{SIZE_BUDGET + 1} > {SIZE_BUDGET}" in proc.stderr


def test_without_size_gate_the_budget_is_not_enforced(tmp_path):
    """`--size-gate` is opt-in: the flag must be what makes the difference."""
    proc, _, _ = _build(tmp_path, "linux-x86_64", host="linux", size=SIZE_BUDGET + 1)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "size gate: OK" not in proc.stdout


# ---------------------------------------------------------------------------
# Windows: maturin argv, the wheel the glob selects, and the tag directory
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", sorted(WINDOWS_TARGETS))
def test_windows_recipe_selects_its_own_wheel_and_writes_the_plain_pyd(tmp_path, target):
    arch, flavour, tag, name, platform = WINDOWS_TARGETS[target]
    proc, calls, bin_root = _build(tmp_path, target, "--size-gate", host=f"{arch}-windows", wheel_platform=platform)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    maturin = _single(calls, "maturin")
    argv = maturin["argv"]
    assert argv[:2] == ["build", "--release"], argv
    assert "--pgo" not in argv, argv
    if flavour == "ft":
        assert "--no-default-features" in argv, argv
        assert _features(argv) == ["ft"], argv
        _assert_maturin_argv(maturin, "--no-default-features", "--features", "ft")
    else:
        assert "--no-default-features" not in argv, argv
        assert "--features" not in argv, argv
        _assert_maturin_argv(maturin)
    _assert_native_cwd(maturin, bin_root)
    artifact = bin_root / tag / name
    assert artifact.is_file(), sorted(p.relative_to(bin_root).as_posix() for p in bin_root.rglob("*"))
    assert [p.name for p in bin_root.iterdir()] == [tag]
    # A mis-arch'd glob might find only a decoy; the extracted payload names
    # the architecture and ABI of the wheel it really came from.
    assert artifact.read_bytes().startswith(f"{platform}:{flavour}".encode())


@pytest.mark.parametrize("target", ["windows-x86_64", "windows-arm64"])
def test_windows_pgo_train_hands_pgo_to_maturin(tmp_path, target):
    arch, _, tag, _, platform = WINDOWS_TARGETS[target]
    proc, calls, bin_root = _build(tmp_path, target, "--pgo-train", host=f"{arch}-windows", wheel_platform=platform)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    maturin = _single(calls, "maturin")
    argv = maturin["argv"]
    assert "--pgo" in argv, argv
    _assert_maturin_argv(maturin, "--pgo")
    assert (bin_root / tag / "mm_core.pyd").read_bytes().startswith(f"{platform}:abi3".encode())


# ---------------------------------------------------------------------------
# macOS: universal2 extraction, the doubled fat budget and the per-slice gate
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", sorted(MACOS_TARGETS))
def test_macos_recipe_extracts_its_own_flavour_into_its_own_tag(tmp_path, target):
    flavour, tag, name = MACOS_TARGETS[target]
    # The script's glob wildcards the deployment-version part of the platform
    # tag (`*universal2.whl`); only the `_universal2` suffix is contractual.
    proc, calls, bin_root = _build(
        tmp_path, target, "--size-gate", host="darwin", wheel_platform="macosx_11_0_universal2"
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    maturin = _single(calls, "maturin")
    argv = maturin["argv"]
    assert argv[argv.index("--target") + 1] == "universal2-apple-darwin", argv
    if flavour == "ft":
        assert "--no-default-features" in argv, argv
        assert _features(argv) == ["ft"], argv
        _assert_maturin_argv(
            maturin, "--target", "universal2-apple-darwin", "--no-default-features", "--features", "ft"
        )
    else:
        assert "--no-default-features" not in argv, argv
        _assert_maturin_argv(maturin, "--target", "universal2-apple-darwin")
    _assert_native_cwd(maturin, bin_root)
    artifact = bin_root / tag / name
    assert artifact.is_file(), sorted(p.relative_to(bin_root).as_posix() for p in bin_root.rglob("*"))
    assert [p.name for p in bin_root.iterdir()] == [tag]
    assert artifact.read_bytes().startswith(f"macosx_11_0_universal2:{flavour}".encode())


def test_a_fat_binary_gets_a_doubled_file_budget_and_a_per_slice_gate(tmp_path):
    """A 6 MiB fat file with two 3 MiB slices passes.

    The README's "≤5 MB per architecture slice / 10 MB per fat file" wording
    is exactly this arithmetic, and it lives only in this script.

    Both BUDGETS are asserted as printed numbers, not just as "a gate ran":
    `finish "$out_dir/$out_name" $((SIZE_BUDGET * 2))` is the doubled fat
    budget and the per-slice loop uses the single-arch `SIZE_BUDGET`. Measured:
    `SIZE_BUDGET * 2` -> `* 3` survived the whole suite — 6 MiB passes under
    either factor, so the fat ceiling itself was never observed.
    """
    proc, _, bin_root = _build(
        tmp_path,
        "macos-universal2",
        "--size-gate",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
        size=6 * 1024 * 1024,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert (bin_root / "macos-universal2" / "mm_core.abi3.so").stat().st_size == 6 * 1024 * 1024
    for arch in ("x86_64", "arm64"):
        assert f"size gate ({arch} slice): OK ({3 * 1024 * 1024} <= {SIZE_BUDGET} bytes)" in proc.stdout
    # the FAT file is gated at twice the single-arch budget
    assert f"size gate: OK (<= {2 * SIZE_BUDGET} bytes)" in proc.stdout
    assert not list((bin_root / "macos-universal2").glob(".slice-*"))  # the thinned slices are cleaned up


@pytest.mark.parametrize("target", sorted(MACOS_TARGETS))
def test_the_fat_file_budget_ceiling_is_exactly_ten_mib(tmp_path, target):
    """One byte over the doubled budget fails — in both flavours.

    The per-slice gate cannot reach this branch: its fake splits the fat file
    exactly, so a fat file over 10 MiB always drags one slice over 5 MiB too and
    the SLICE message fires first. `MM_FAKE_ARM64_SLICE_SIZE` models the case
    the slice gate structurally cannot see — both slices inside the single-arch
    budget while the fat FILE is over its own ceiling — which is the only input
    that makes `finish`'s doubled budget the deciding gate.
    """
    _, _, name = MACOS_TARGETS[target]
    small = 4 * 1024 * 1024
    over = 2 * SIZE_BUDGET + 1
    proc, _, bin_root = _build(
        tmp_path,
        target,
        "--size-gate",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
        size=over,
        extra_env={"MM_FAKE_X86_SLICE_SIZE": str(small), "MM_FAKE_ARM64_SLICE_SIZE": str(small)},
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert f"SIZE BUDGET EXCEEDED: {over} > {2 * SIZE_BUDGET} bytes" in proc.stderr, proc.stderr
    assert "(x86_64 slice)" not in proc.stderr and "(arm64 slice)" not in proc.stderr, proc.stderr
    assert (bin_root / target / name).stat().st_size == over  # built, then refused


def test_the_fat_file_budget_accepts_exactly_ten_mib(tmp_path):
    """The other side of both ceilings: 10 MiB / 5 MiB slices are inside, not over.

    `-gt` on both gates, so a slice of exactly SIZE_BUDGET and a fat file of
    exactly 2*SIZE_BUDGET must pass. Measured: the per-slice `-gt` -> `-ge`
    survived the suite — every slice fixture was 3 MiB or 6 MiB, never the
    boundary — and the same slip would fail a legal 5 MiB slice on every macOS
    build.
    """
    proc, _, _ = _build(
        tmp_path,
        "macos-universal2",
        "--size-gate",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
        size=2 * SIZE_BUDGET,
        extra_env={"MM_FAKE_X86_SLICE_SIZE": str(SIZE_BUDGET), "MM_FAKE_ARM64_SLICE_SIZE": str(SIZE_BUDGET)},
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    for arch in ("x86_64", "arm64"):
        assert f"size gate ({arch} slice): OK ({SIZE_BUDGET} <= {SIZE_BUDGET} bytes)" in proc.stdout
    assert f"size gate: OK (<= {2 * SIZE_BUDGET} bytes)" in proc.stdout


def test_macos_pgo_train_hands_pgo_to_maturin(tmp_path):
    """The macOS half of the ``--pgo-train`` rule (Windows has the twin test).

    ``--pgo-train`` is ACCEPTED for macos-universal2 by the argument gate — and
    pinned as accepted by ``test_build_native_script.py`` — but nothing ever ran
    it, so the recipe's `pgo_flag` passthrough was unobserved: measured,
    dropping `--pgo` from the macOS maturin argv survived the whole suite while
    the script still exited 0 and still staged an artifact. The flag reaching
    maturin is the entire content of the accepted-but-untested combination.

    macOS SHIPS non-PGO (the universal2 instrumented-image SIGSEGV recorded in
    native.yml's build step), so this pins the capability, not the shipping
    recipe — the recipe test above asserts `--pgo` is absent without the flag.
    """
    proc, calls, bin_root = _build(
        tmp_path,
        "macos-universal2",
        "--pgo-train",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    maturin = _single(calls, "maturin")
    assert "--pgo" in maturin["argv"], maturin["argv"]
    _assert_maturin_argv(maturin, "--target", "universal2-apple-darwin", "--pgo")
    assert (bin_root / "macos-universal2" / "mm_core.abi3.so").read_bytes().startswith(b"macosx_11_0_universal2:abi3")


@pytest.mark.parametrize("too_big", ["x86_64", "arm64"])
def test_an_over_budget_macos_slice_fails_even_inside_the_fat_budget(tmp_path, too_big):
    proc, _, _ = _build(
        tmp_path,
        "macos-universal2",
        "--size-gate",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
        size=9 * 1024 * 1024,
        extra_env={"MM_FAKE_X86_SLICE_SIZE": str((6 if too_big == "x86_64" else 3) * 1024 * 1024)},
    )
    assert proc.returncode == 1
    assert f"SIZE BUDGET EXCEEDED ({too_big} slice)" in proc.stderr


@pytest.mark.parametrize("missing", ["x86_64", "arm64"])
def test_a_failed_slice_extraction_fails_the_size_gate(tmp_path, missing):
    proc, _, _ = _build(
        tmp_path,
        "macos-universal2t",
        "--size-gate",
        host="darwin",
        wheel_platform="macosx_11_0_universal2",
        extra_env={"MM_FAKE_LIPO_FAILURE": missing},
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert f"cannot measure required {missing} slice" in proc.stderr


@pytest.mark.parametrize(
    ("target", "host", "wrong_platform", "old_wheel", "member"),
    [
        ("windows-arm64", "arm64-windows", "win_amd64", "cp312-abi3-win_arm64", "mm_core.pyd"),
        ("windows-arm64t", "arm64-windows", "win_amd64", "cp315-abi3.abi3t-win_arm64", "mm_core.pyd"),
        ("macos-universal2", "darwin", "macosx_11_0_arm64", "cp312-abi3-macosx_11_0_universal2", "mm_core.abi3.so"),
    ],
)
def test_a_wheel_from_a_previous_build_cannot_satisfy_the_current_build(
    tmp_path, target, host, wrong_platform, old_wheel, member
):
    proc, calls, bin_root = _build(
        tmp_path,
        target,
        "--size-gate",
        host=host,
        wheel_platform=wrong_platform,
        stale_wheel=(f"mm_core-0.4.0-{old_wheel}.whl", f"mm_core/{member}"),
        extra_env={"MM_FAKE_WHEEL_SCENARIO": "one"},
    )
    assert any(c["tool"] == "maturin" for c in calls), calls
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "from this build, found 0" in proc.stderr
    assert not (bin_root / target / member).exists()
    wheels = bin_root.parent / "target" / "wheels"
    assert sorted(p.name for p in wheels.iterdir()) == [f"mm_core-0.4.0-{old_wheel}.whl"]


def test_two_matching_wheels_are_an_error_not_a_timestamp_tiebreaker(tmp_path):
    proc, _, bin_root = _build(
        tmp_path,
        "windows-arm64t",
        "--size-gate",
        host="arm64-windows",
        wheel_platform="win_arm64",
        extra_env={"MM_FAKE_WHEEL_SCENARIO": "ambiguous"},
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "from this build, found 2" in proc.stderr
    assert not (bin_root / "windows-arm64t" / "mm_core.pyd").exists()


def test_an_ambiguous_wheel_set_is_refused_even_with_a_committed_binary(tmp_path):
    """The "exactly one wheel" guard must fail the build on its OWN authority.

    `build_and_extract_wheel` refuses a wheel set it cannot attribute and
    `exit 1`s. Measured: turning that `exit 1` into `exit 0` survived the whole
    suite, because on a fresh worktree the NEXT guard (`finish`'s
    "artifact missing") also refuses — so the test above passes for a reason the
    guard did not provide.

    On `main` / PR checkouts that second guard does NOT fire: native/bin/<tag>/
    already carries the previous release's binary, so a subshell that exits 0
    without extracting lets `finish` gate the STALE committed bytes, print
    "size gate: OK" about them, and the job uploads/publishes a binary this run
    never built. Same "the fresh artifact must win" family the integration
    staging step pins with its `rm -f`.
    """
    stale = b"COMMITTED-BINARY-FROM-THE-PREVIOUS-RELEASE"
    proc, _, bin_root = _build(
        tmp_path,
        "windows-arm64t",
        "--size-gate",
        host="arm64-windows",
        wheel_platform="win_arm64",
        committed_artifact=("windows-arm64t/mm_core.pyd", stale),
        extra_env={"MM_FAKE_WHEEL_SCENARIO": "ambiguous"},
    )
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    assert "from this build, found 2" in proc.stderr, proc.stderr
    # the committed bytes are still there (the checkout owns them) — the point is
    # that the build REFUSED instead of stamping "size gate: OK" on them
    assert (bin_root / "windows-arm64t" / "mm_core.pyd").read_bytes() == stale
    assert "size gate: OK" not in proc.stdout, proc.stdout


# ---------------------------------------------------------------------------
# The wheel-MEMBER uniqueness guard (extract_from_wheel's `len(names) != 1`)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("target", "host", "wheel_platform"),
    [
        ("windows-x86_64", "x86_64-windows", "win_amd64"),
        ("macos-universal2", "darwin", "macosx_11_0_universal2"),
    ],
)
def test_a_wheel_with_two_matching_members_is_refused(tmp_path, target, host, wheel_platform):
    """``extract_from_wheel`` requires EXACTLY ONE member with the artifact suffix.

    ``build_and_extract_wheel``'s "exactly one WHEEL" rule (pinned above) does
    not cover the member level: a wheel whose archive carries a SECOND
    ``.pyd`` / ``.abi3.so`` (a future maturin layout change, a repacked or
    corrupted archive) must fail the build loudly — not silently ship
    ``names[0]`` in zip order. Mutation-measured: relaxing ``!= 1`` to ``< 1``
    survived the whole suite (the first member is usually the right one, so
    every positive test still passed).
    """
    proc, _, bin_root = _build(
        tmp_path,
        target,
        host=host,
        wheel_platform=wheel_platform,
        extra_env={"MM_FAKE_DUPLICATE_EXT": "1"},
    )
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    assert "expected exactly one" in proc.stdout + proc.stderr
    # nothing was staged: the artifact must not exist after the refusal
    assert not any(p.is_file() for p in bin_root.rglob("*")), sorted(p.as_posix() for p in bin_root.rglob("*"))
