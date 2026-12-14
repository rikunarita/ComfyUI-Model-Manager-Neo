"""Contract tests for ``scripts/build-native.sh``'s target/flag validation.

The script is the single entry point every ``bin`` artifact is built
through (the CI build jobs and the documented manual procedure), and its
argument handling is pure shell — no compiler or host toolchain is needed to
test it, because every rejected invocation exits BEFORE ``cargo``/``maturin``
is reached. These tests therefore pin the validation gate itself:

* the target table (including the five ``<tag>t`` abi3t targets),
* the ``--pgo`` / ``--pgo-train`` rules — ``--pgo`` is Linux-GIL-only,
  ``--pgo-train`` is macOS/Windows-GIL-only, and the two are mutually
  exclusive (so ``<tag>t`` can never be built PGO by accident),
* the Windows-host and ARM64-host guards (never a silent cross-compile) —
  behaviourally, with a faked `uname`/`rustc`/`maturin` toolchain on PATH,
* the per-target dispatcher (architecture AND Stable-ABI flavour),
* the regression guard for the ``A && B && C`` errexit trap that silently
  skipped every non-PGO Windows/ARM64 build.

Each case asserts on the exit code AND the diagnostic, so a case cannot pass
by failing for an unrelated reason (e.g. a missing toolchain later on).
"""

from __future__ import annotations

import os
import platform
import shlex
import shutil
import subprocess

import pytest
from harness import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "build-native.sh"

# The complete accepted target table (5 platforms x 2 Stable-ABI flavours).
TARGETS = [
    "linux-x86_64",
    "linux-aarch64",
    "macos-universal2",
    "windows-x86_64",
    "windows-arm64",
    "linux-x86_64t",
    "linux-aarch64t",
    "macos-universal2t",
    "windows-x86_64t",
    "windows-arm64t",
]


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
        if path and os.path.isfile(path) and "system32" not in path.lower().replace("/", chr(92)).split(chr(92)):
            return path
    pytest.skip("Git Bash is required (the Windows WSL launcher is not a native shell)")


BASH = _bash_executable()


@pytest.fixture(autouse=True)
def _no_working_tree_leak():
    """The script has no --out flag: it resolves native/bin relative to itself
    and the Windows build path `mkdir -p`s the target directory BEFORE the
    (stub-failing) maturin call. With the committed artifacts present the
    directory already exists and nothing leaks; in artifact-free mode pytest
    would leave fresh empty `native/bin/<tag>` dirs in the working tree — fake
    "bin directory present" state for any later loader probe in the same
    checkout. Removes only what THIS test created, and only when empty:
    tracked files are never touched.
    """
    bin_root = REPO_ROOT / "native" / "bin"
    existed = bin_root.is_dir()
    before = {p for p in bin_root.glob("*") if p.is_dir()} if existed else set()
    yield
    if not bin_root.is_dir():
        return
    for p in bin_root.glob("*"):
        if p.is_dir() and p not in before:
            try:
                p.rmdir()  # only succeeds when the leak is an empty dir
            except OSError:
                pass
    if not existed and not any(bin_root.iterdir()):
        bin_root.rmdir()


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Invoke the script with a minimal env (no inherited toolchain overrides)."""
    base_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        # Keep the script's own git stamp deterministic and offline.
        "MM_CORE_COMMIT": "test",
        **(env or {}),
    }
    return subprocess.run(
        [BASH, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(REPO_ROOT),
        env=base_env,
    )


def test_script_is_executable_and_bash_syntax_clean():
    assert SCRIPT.exists()
    proc = subprocess.run([BASH, "-n", str(SCRIPT)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_no_arguments_prints_usage():
    proc = _run()
    assert proc.returncode == 2
    assert "usage: build-native.sh --target" in proc.stderr


def test_unknown_target_is_rejected_with_the_target_list():
    proc = _run("--target", "windows-arm")
    assert proc.returncode == 2
    assert "unknown target tag: windows-arm" in proc.stderr
    # The help text must name every shipped target family — a target added to
    # the case table without the diagnostic silently loses discoverability.
    for stem in ("linux-x86_64", "linux-aarch64", "macos-universal2", "windows-x86_64", "windows-arm64"):
        assert stem in proc.stderr, stem


def test_unknown_argument_is_rejected():
    proc = _run("--target", "linux-x86_64", "--bogus")
    assert proc.returncode == 2
    assert "unknown argument: --bogus" in proc.stderr


@pytest.mark.parametrize("flag", ["--target", "--pgo"])
def test_a_dangling_value_taking_flag_is_a_usage_error(flag: str):
    """A value-taking flag with no value must print a usage error, not crash.

    ``TARGET="$2"`` under `set -u` died with a bare
    ``line 87: $2: unbound variable`` (exit 1) — every other malformed
    invocation exits 2 with a readable message, and the sibling verifier's
    ``--glibc-floor`` had exactly this inconsistency fixed already.
    """
    argv = ["--target", "linux-x86_64", flag] if flag == "--pgo" else [flag]
    proc = _run(*argv)
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert f"missing value for {flag}" in proc.stderr
    assert "unbound variable" not in proc.stderr


def test_pgo_and_pgo_train_are_mutually_exclusive():
    proc = _run("--target", "linux-x86_64", "--pgo", "/tmp/does-not-exist.profdata", "--pgo-train")
    assert proc.returncode == 2
    assert "mutually exclusive" in proc.stderr


@pytest.mark.parametrize("target", [t for t in TARGETS if not t.startswith("linux-") or t.endswith("t")])
def test_pgo_profdata_is_linux_gil_only(target: str):
    """``--pgo <profdata>`` is accepted only for the two Linux GIL targets."""
    proc = _run("--target", target, "--pgo", "/tmp/x.profdata")
    assert proc.returncode == 2
    assert "--pgo <profdata> is linux-GIL-only" in proc.stderr


@pytest.mark.parametrize("target", ["linux-x86_64", "linux-aarch64"])
def test_pgo_profdata_missing_file_is_reported(target: str):
    """A Linux GIL target accepts the flag but must reject a missing profile."""
    proc = _run("--target", target, "--pgo", "/tmp/definitely-missing.profdata")
    assert proc.returncode == 2
    assert "profile not found" in proc.stderr


@pytest.mark.parametrize(
    "target",
    # every target that is NOT a macOS/Windows GIL build
    [
        "linux-x86_64",
        "linux-aarch64",
        "linux-x86_64t",
        "linux-aarch64t",
        "macos-universal2t",
        "windows-x86_64t",
        "windows-arm64t",
    ],
)
def test_pgo_train_is_macos_windows_gil_only(target: str):
    """``--pgo-train`` must be refused everywhere it is unvalidated.

    The abi3t (``<tag>t``) flavours are non-PGO by policy — the LLVM profile
    runtime is unvalidated on free-threaded hosts — so the flag has to be
    rejected for them BEFORE any build starts.
    """
    proc = _run("--target", target, "--pgo-train")
    assert proc.returncode == 2
    assert "--pgo-train is macOS/Windows-GIL-only" in proc.stderr


@pytest.mark.parametrize("target", ["windows-x86_64", "windows-x86_64t", "windows-arm64", "windows-arm64t"])
def test_windows_targets_are_refused_off_windows(target: str):
    """No implicit cross-compile: a Windows tag needs a Windows host."""
    if os.name == "nt":
        pytest.skip("this is the guard for non-Windows hosts")
    # No extra flag: the argument validation passes and the HOST guard (which
    # runs after it) is what must reject the target here.
    proc = _run("--target", target)
    assert proc.returncode == 1
    assert f"windows-{target.removeprefix('windows-').rstrip('t')}" in proc.stderr
    assert "must be built on Windows" in proc.stderr


def test_macos_target_is_refused_off_macos():
    if platform.system() == "Darwin":
        pytest.skip("this is the guard for non-macOS hosts")
    proc = _run("--target", "macos-universal2")
    assert proc.returncode == 1
    assert "must be built on macOS" in proc.stderr


# ---------------------------------------------------------------------------
# Faked host toolchain: build_windows reads `uname -s` and `rustc -vV`, so the
# ARM64 guard can be exercised end to end on any host without a compiler.
# ---------------------------------------------------------------------------
_FAKE_UN_CHAIN = {
    # Windows shells report one of these from `uname -s` (case 1 of the guard).
    "windows": "MINGW64_NT-10.0-26100",
    "linux": "Linux",
}
_FAKE_RUSTC_HOST = {
    "arm64": "aarch64-pc-windows-msvc",  # a real ARM64 Windows host
    "x86_64": "x86_64-pc-windows-msvc",  # a Windows host with the wrong host triple
}


def _fake_toolchain(tmp_path, *, uname: str, rustc_host: str | None) -> dict[str, str]:
    """The environment that makes `uname`/`rustc`/`maturin` answer like a faked host.

    Returns the ``PATH`` (fake bin dir first) plus ``BASH_ENV`` pointing at a
    file that defines ``uname`` as a shell FUNCTION — the ``uname`` fake cannot
    ride on ``PATH`` alone:

    ``shutil.which("bash")`` on a Windows runner resolves to Git for Windows'
    ``bin\\bash.exe``, which is the **git wrapper**
    (<https://gitforwindows.org/git-wrapper.html>): before it spawns the real
    ``usr\\bin\\bash.exe`` it PREPENDS ``<Git>\\mingw64\\bin``, ``<Git>\\usr\\bin``
    and ``%HOME%\\bin`` to ``PATH``. The real ``/usr/bin/uname.exe`` therefore
    always resolves before this fakebin, so a "Linux host" simulated through
    PATH alone is silently a Windows host again (measured: the Windows
    integration cells of native run 46977913418 saw the runner's MINGW64
    ``uname`` and ran maturin instead of refusing — only the PATH-faked
    ``rustc``/``maturin`` worked, because they do not exist in ``/usr/bin``).
    Bash sources ``BASH_ENV`` before executing a non-interactive script, and a
    function takes precedence over PATH lookup in the command search order, so
    the override holds on every host (Linux/macOS included).

    ``rustc_host=None`` stages NO rustc at all (the "rustc is not even
    installed" arm of the ARM64 guard's diagnostic).
    """
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    # LF newlines on purpose: Path.write_text otherwise writes CRLF on Windows,
    # and the scripts must stay valid shell.
    (bin_dir / "uname").write_text(f"#!/bin/sh\necho '{uname}'\n", encoding="utf-8", newline="\n")
    if rustc_host is not None:
        (bin_dir / "rustc").write_text(
            f"#!/bin/sh\necho 'rustc 1.100.1'\necho 'binary: rustc'\necho 'host: {rustc_host}'\n",
            encoding="utf-8",
            newline="\n",
        )
    # A real maturin must never be reached by these tests: the stub fails so the
    # only thing under assertion is what the script did BEFORE the build.
    (bin_dir / "maturin").write_text(
        "#!/bin/sh\necho 'FAKE maturin invoked' >&2\nexit 1\n", encoding="utf-8", newline="\n"
    )
    fakes = ["uname", "maturin"] + (["rustc"] if rustc_host is not None else [])
    for name in fakes:
        (bin_dir / name).chmod(0o755)
    # The function form of the uname fake (see the docstring): a plain POSIX
    # path keeps this readable by bash on every host.
    bash_env_lines = [f"uname() {{ echo '{uname}'; }}"]
    if rustc_host is None:
        # And a rustc that ANSWERS like a missing one (127, no output), so
        # `rustc -vV | sed ...` yields an empty rust_host — the exact input
        # the guard's "not on PATH / no host triple" arm is written for.
        # Shadowing rustc with a FUNCTION is what makes "no usable rustc" hold
        # on every host without touching the PATH: filtering the PATH (the
        # first fix for the runner leak) strips whole directories, and a host
        # with a DISTRO rustc in /usr/bin would lose dirname/python3/sed
        # together with it — the script then dies at REPO_ROOT with
        # "dirname: command not found" / "python3/python is required" (both
        # measured) instead of ever reaching the guard under test. The GitHub
        # runners keep their rustc in CARGO_HOME/bin, so both mechanisms work
        # there; only the function covers every developer host.
        bash_env_lines.append("rustc() { return 127; }")
    bash_env = tmp_path / "fake_uname.sh"
    bash_env.write_text("\n".join(bash_env_lines) + "\n", encoding="utf-8", newline="\n")
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "BASH_ENV": bash_env.as_posix(),
    }


@pytest.mark.parametrize("target", ["windows-arm64", "windows-arm64t"])
def test_arm64_windows_requires_the_aarch64_msvc_host_toolchain(tmp_path, target: str):
    """On a Windows host whose rustc is NOT aarch64, the ARM64 targets must be
    refused rather than silently cross-compiled.

    Exercised behaviourally (faked `uname`/`rustc` on PATH) instead of by
    grepping the script: a text assertion cannot tell a guard that runs from a
    guard whose condition was accidentally inverted, and this is the check that
    keeps an x64 binary out of the ``windows-arm64`` directory.
    """
    proc = _run(
        "--target",
        target,
        env=_fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["windows"], rustc_host=_FAKE_RUSTC_HOST["x86_64"]),
    )
    assert proc.returncode == 1
    assert "must be built with the aarch64-pc-windows-msvc toolchain" in proc.stderr
    assert "x86_64-pc-windows-msvc" in proc.stderr
    # ... and the build must never have started.
    assert "maturin build --release (MSVC)" not in proc.stdout
    assert "FAKE maturin invoked" not in proc.stderr


@pytest.mark.parametrize("target", ["windows-arm64", "windows-arm64t"])
def test_arm64_windows_passes_the_guard_on_an_arm64_host(tmp_path, target: str):
    """The mirror case: with the aarch64 host triple the script proceeds to the
    build (which the stub then fails, deliberately)."""
    proc = _run(
        "--target",
        target,
        env=_fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["windows"], rustc_host=_FAKE_RUSTC_HOST["arm64"]),
    )
    assert "must be built with the aarch64-pc-windows-msvc toolchain" not in proc.stderr
    assert "maturin build --release (MSVC)" in proc.stdout
    if target.endswith("t"):
        assert "flavour: abi3t" in proc.stdout
    assert "FAKE maturin invoked" in proc.stderr  # the build really was attempted
    assert proc.returncode != 0


def test_windows_gil_target_does_not_require_arm64_when_building_x86_64(tmp_path):
    """The ARM64 guard must not leak into the x86_64 target: an x64 toolchain on
    a Windows host builds windows-x86_64 (the guard is per-arch, not per-OS)."""
    proc = _run(
        "--target",
        "windows-x86_64",
        env=_fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["windows"], rustc_host=_FAKE_RUSTC_HOST["x86_64"]),
    )
    assert "aarch64-pc-windows-msvc" not in proc.stderr
    assert "maturin build --release (MSVC)" in proc.stdout


@pytest.mark.parametrize("uname", ["MINGW64_NT-10.0-26100", "MSYS_NT-10.0-26100", "CYGWIN_NT-10.0.2", "Windows_NT"])
def test_every_windows_shell_spelling_passes_the_host_guard(tmp_path, uname: str):
    """The OS guard accepts every `uname -s` a Windows bash can print.

    Git Bash / MSYS2 print `MINGW*` / `MSYS*`, Cygwin prints `CYGWIN*`, and the
    minimal `uname` implementations print `Windows_NT`. Dropping one of the four
    does not weaken the guard — it REFUSES a legitimate host with "must be built
    on Windows", i.e. the user is told to move to the OS they are already on,
    and for the ARM64 targets the aarch64-toolchain message they actually need
    never prints. Mutation-measured: removing `Windows_NT` from the case list
    survived the suite, which only ever faked `MINGW64_NT`.
    """
    proc = _run(
        "--target",
        "windows-arm64",
        env=_fake_toolchain(tmp_path, uname=uname, rustc_host=_FAKE_RUSTC_HOST["arm64"]),
    )
    assert "must be built on Windows" not in proc.stderr, (uname, proc.stderr)
    assert "must be built with the aarch64-pc-windows-msvc toolchain" not in proc.stderr, (uname, proc.stderr)
    assert "maturin build --release (MSVC)" in proc.stdout, (uname, proc.stdout)
    assert "FAKE maturin invoked" in proc.stderr, uname


def test_non_windows_host_still_wins_over_the_toolchain_guard(tmp_path):
    """Ordering contract: the OS guard fires first on a Linux host, so the user
    is never told to install an ARM64 MSVC toolchain to build a Windows target
    on Linux."""
    proc = _run(
        "--target",
        "windows-arm64",
        env=_fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["linux"], rustc_host=_FAKE_RUSTC_HOST["arm64"]),
    )
    assert proc.returncode == 1
    assert "must be built on Windows" in proc.stderr
    assert "aarch64-pc-windows-msvc" not in proc.stderr


def test_the_uname_fake_survives_a_real_uname_ahead_of_it(tmp_path):
    """The ``$BASH_ENV`` function must win even with a REAL uname first on PATH.

    That ordering is exactly the Git-Bash layout: the ``Git\\bin\\bash.exe``
    git-wrapper prepends ``<Git>\\usr\\bin`` (which holds the real
    ``uname.exe``) before anything a test can inject, which is why a
    PATH-only ``uname`` fake is inert on the Windows runners. Pinning
    the same ordering here keeps the mechanism MUTATION-DETECTABLE on every
    host that has a uname: reverting to a PATH-only fake (dropping the
    BASH_ENV) makes THIS test fail on Linux/macOS as well — the real
    ``uname`` answers "Linux", the OS guard fires and maturin is never
    reached — instead of being caught only by the Windows CI cells.
    """
    real_uname = shutil.which("uname")
    if not real_uname:
        pytest.skip("no uname on PATH to place ahead of the fake (the shadowing cannot be simulated)")
    # The REAL uname, but reachable through an isolated directory: putting its
    # whole parent directory first on PATH would promote everything else that
    # lives there as well — on a host with a distro rustc in /usr/bin the REAL
    # rustc would then shadow the faked aarch64 one and the test would fail for
    # a reason unrelated to the uname ordering under test (the same PATH leak
    # already fixed for the "no rustc" arm; the CI runners keep their rustc in
    # CARGO_HOME/bin, so this only bites developer hosts). The indirection is a
    # one-line `exec` wrapper rather than a copy of the binary: shutil.copy2
    # drags the source's metadata along, and on macOS that means
    # os.chflags(SF_RESTRICTED) from the SIP-protected /usr/bin/uname onto the
    # temp copy — "Operation not permitted" (measured: native run 46995241510,
    # the macOS integration cell).
    ahead_dir = tmp_path / "uname-first"
    ahead_dir.mkdir()
    (ahead_dir / "uname").write_text(
        f'#!/bin/sh\nexec {shlex.quote(real_uname)} "$@"\n', encoding="utf-8", newline="\n"
    )
    (ahead_dir / "uname").chmod(0o755)
    env = _fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["windows"], rustc_host=_FAKE_RUSTC_HOST["arm64"])
    env = dict(env)
    env["PATH"] = os.pathsep.join([str(ahead_dir), env["PATH"]])
    proc = _run("--target", "windows-arm64", env=env)
    # The faked MINGW64 uname is what the script must have seen: the OS guard
    # passes, the (faked) aarch64 host guard passes, and the build starts.
    assert "must be built on Windows" not in proc.stderr, proc.stderr
    assert "maturin build --release (MSVC)" in proc.stdout
    assert "FAKE maturin invoked" in proc.stderr


@pytest.mark.parametrize("target", ["windows-arm64", "windows-arm64t"])
def test_arm64_windows_without_rustc_reports_instead_of_dying_silently(tmp_path, target: str):
    """A Windows host with NO rustc at all must get the ARM64 diagnostic.

    ``rust_host="$(rustc -vV 2>/dev/null | sed ...)"`` used to make the
    ASSIGNMENT itself fail under ``set -e`` (pipefail turns the 127 of a
    missing command into the pipeline's status), so the script died with
    exit 127 and an EMPTY stderr — the requirement to use an ARM64 Windows
    host never reached the user (the same trap as the ``PYTHON`` lookup,
    which carries a load-bearing ``|| true`` for exactly this reason).
    """
    proc = _run(
        "--target",
        target,
        env=_fake_toolchain(tmp_path, uname=_FAKE_UN_CHAIN["windows"], rustc_host=None),
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "must be built with the aarch64-pc-windows-msvc toolchain" in proc.stderr
    assert "rustc not on PATH" in proc.stderr
    # ... and the build must never have started.
    assert "maturin build --release (MSVC)" not in proc.stdout
    assert "FAKE maturin invoked" not in proc.stderr


def test_windows_pgo_flag_is_not_a_failing_last_command():
    """Regression guard for the errexit trap in the Windows/macOS PGO path.

    Under ``set -e`` a ``[[ cond ]] && A && B`` chain exits the shell when the
    condition is FALSE *if the chain is the last command of the function* — so
    every non-PGO call (all ``<tag>t`` targets, and the ARM64 GIL build, which
    ships non-PGO) died before maturin ran, silently. ``f63900e`` replaced it
    with an explicit ``if``. Pin the shape: no ``[[ ... ]] &&`` compound may be
    the last statement of ``build_windows`` / ``build_macos_universal2``.
    """
    text = SCRIPT.read_text(encoding="utf-8")
    for fn in ("build_windows", "build_macos_universal2"):
        body = _function_body(text, fn)
        assert body, f"{fn} not found in {SCRIPT}"
        last = _last_statement(body)
        assert not (last.startswith("[[") and "&&" in last), (
            f"{fn} ends with an `&&` list ({last!r}): under `set -e` a false condition "
            "exits the script when this is the last command"
        )
        # and the PGO flag must be set through an explicit `if`
        assert 'if [[ "$PGO_TRAIN" -eq 1 ]]; then' in body, fn


def _function_body(text: str, name: str) -> str:
    start = text.find(f"\n{name}() {{")
    assert start != -1
    end = text.find("\n}\n", start)
    assert end != -1
    return text[start : end + 2]


def _last_statement(body: str) -> str:
    lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    # drop the closing brace and any trailing blank structure
    while lines and lines[-1] == "}":
        lines.pop()
    return lines[-1] if lines else ""


def test_target_table_covers_every_shipped_tag():
    """The script's case table and the documented 10-artifact shape agree."""
    text = SCRIPT.read_text(encoding="utf-8")
    for target in TARGETS:
        assert f"{target})" in text, f"{target} is missing from the target case table"


# The exact dispatcher line per target. The FLAVOUR argument is the part that
# matters: a `<tag>t` entry that forgets `ft` builds the plain abi3 flavour and
# writes it into the abi3t directory, i.e. it ships a binary free-threaded
# users cannot import — and `publish-bin` would happily commit it
# because the directory tag is what classifies the artifact.
_DISPATCH = {
    "linux-x86_64": "build_linux x86_64",
    "linux-aarch64": "build_linux aarch64",
    "linux-x86_64t": "build_linux x86_64 ft",
    "linux-aarch64t": "build_linux aarch64 ft",
    "macos-universal2": "build_macos_universal2",
    "macos-universal2t": "build_macos_universal2 ft",
    "windows-x86_64": "build_windows x86_64",
    "windows-x86_64t": "build_windows x86_64 ft",
    "windows-arm64": "build_windows arm64",
    "windows-arm64t": "build_windows arm64 ft",
}


def test_case_table_dispatch_pins_the_arch_and_flavour_per_target():
    text = SCRIPT.read_text(encoding="utf-8")
    for target, call in _DISPATCH.items():
        assert f"{target}) {call} ;;" in text, f"{target} must dispatch to `{call}`"


@pytest.mark.parametrize("target", ["macos-universal2", "windows-x86_64", "windows-arm64"])
def test_pgo_train_is_accepted_for_the_three_gil_targets(tmp_path, target: str):
    """The positive half of the ``--pgo-train`` rule.

    Only the rejections used to be tested, so an over-broad rejection (e.g.
    dropping ``windows-arm64`` from the accepted list) would have gone
    unnoticed: the macOS/Windows hosts that need the flag are not this one.
    A Windows target on this host passes the ARGUMENT validation and is then
    stopped by the OS guard — exit 1 with the host message, never the
    ``--pgo-train`` rejection (exit 2).
    """
    if target.startswith("windows") and os.name != "nt":
        proc = _run("--target", target, "--pgo-train")
        assert proc.returncode == 1
        assert "--pgo-train is macOS/Windows-GIL-only" not in proc.stderr
        assert "must be built on Windows" in proc.stderr
        return
    if target.startswith("macos") and platform.system() != "Darwin":
        proc = _run("--target", target, "--pgo-train")
        assert proc.returncode == 1
        assert "--pgo-train is macOS/Windows-GIL-only" not in proc.stderr
        assert "must be built on macOS" in proc.stderr
        return
    pytest.skip(f"{target} can only be built on its own host")
