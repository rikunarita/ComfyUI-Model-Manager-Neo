"""Contract tests for ``scripts/build-native.sh``'s target/flag validation.

The script is the single entry point every ``native-bin`` artifact is built
through (the CI build jobs and the documented manual procedure), and its
argument handling is pure shell — no compiler or host toolchain is needed to
test it, because every rejected invocation exits BEFORE ``cargo``/``maturin``
is reached. These tests therefore pin the validation gate itself:

* the target table (including the five ``<tag>t`` abi3t targets),
* the ``--pgo`` / ``--pgo-train`` rules — ``--pgo`` is Linux-GIL-only,
  ``--pgo-train`` is macOS/Windows-GIL-only, and the two are mutually
  exclusive (so ``<tag>t`` can never be built PGO by accident),
* the Windows-host and ARM64-host guards (never a silent cross-compile),
* the regression guard for the ``A && B && C`` errexit trap that silently
  skipped every non-PGO Windows/ARM64 build.

Each case asserts on the exit code AND the diagnostic, so a case cannot pass
by failing for an unrelated reason (e.g. a missing toolchain later on).
"""

from __future__ import annotations

import os
import platform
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
    proc = _run("--target", target, "--no-such-flag")
    # --no-such-flag exits first, at argument parsing, on every host; drop it
    # and assert the HOST guard instead, which runs after the arg parsing.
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


def test_arm64_windows_requires_the_aarch64_msvc_host_toolchain():
    """The ARM64 guard, exercised without an ARM64 host.

    ``build_windows`` checks the rustc HOST triple before invoking maturin, so
    on a Windows host with an x86_64 toolchain the arm64 targets must fail
    loudly rather than cross-compile. This host is neither, so the OS guard
    fires first — that ordering is itself the contract, and the toolchain text
    is pinned as a text assertion so a rename cannot silently drop the check.
    """
    text = SCRIPT.read_text(encoding="utf-8")
    assert "aarch64-pc-windows-msvc" in text
    assert "must be built with the aarch64-pc-windows-msvc toolchain" in text
    # ...and it must live in build_windows, ahead of the maturin invocation.
    head, _, tail = text.partition("maturin build --release (MSVC)")
    assert "aarch64-pc-windows-msvc" in head, "the host guard must precede the build"
    assert tail, "the maturin invocation marker is gone — update this test"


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
