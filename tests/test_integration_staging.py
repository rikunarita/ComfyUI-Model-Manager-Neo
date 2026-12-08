"""Contract tests for the ``integration`` job's artifact-staging step.

``Stage the artifact under its platform tag`` is what puts the freshly built
binary where ``py/native.py`` looks for it (``native/bin/<tag>/``) in
every integration cell. It is the third of the three inline shell/Python
programs that decide what the distribution tests actually run against —
``publish-bin``'s staging has ``test_publish_staging.py``, the
``size-budget`` gate has ``test_size_budget.py``, and this one had neither:
a regression here does not ship a wrong binary, it silently tests the WRONG
ONE (or nothing at all, which is how the historic skip-storm stayed invisible).

Two shapes have to work, because ``upload-artifact`` stores files relative to
the uploads' least common ancestor:

* ``<tag>/`` directories (what all four build jobs upload today), and
* bare files (the LCA can strip the tag segment).

…and the merge has to be FILE-wise: on ``main`` / PR checkouts the tag
directories already hold the committed binaries, so moving whole directories
fails with "Directory not empty" (measured: native run #98). The fresh
artifact must win over the committed one — the cell has to test what THIS run
built.

The step body is extracted from native.yml by its step name through a YAML
parse (a rename fails loudly instead of quietly testing nothing) and executed
the way the runner executes it (see ``_run`` for the verified invocation).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from harness import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "native.yml"
JOB = "integration"
STEP_NAME = "Stage the artifact under its platform tag"

# What each cell expects to find after staging (the step's own `case` table).
EXPECTED_NAME = {
    "linux-x86_64": "mm_core.abi3.so",
    "linux-x86_64t": "mm_core.abi3t.so",
    "macos-universal2": "mm_core.abi3.so",
    "macos-universal2t": "mm_core.abi3t.so",
    "windows-x86_64": "mm_core.pyd",
    "windows-x86_64t": "mm_core.pyd",
    "windows-arm64": "mm_core.pyd",
    "windows-arm64t": "mm_core.pyd",
}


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
    pytest.skip("Bash is required (the Windows WSL launcher is not a native shell)")


def _step_script(tag: str) -> str:
    """The staging script with this cell's ``matrix.tag`` substituted."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"][JOB]["steps"]
    matches = [s for s in steps if s.get("name") == STEP_NAME]
    assert len(matches) == 1, f"expected exactly one {STEP_NAME!r} step, found {len(matches)}"
    script = matches[0]["run"]
    assert "${{ matrix.tag }}" in script, "the step no longer keys on matrix.tag — update this test"
    assert "staging failed" in script, "the post-staging presence check left the step"
    return script.replace("${{ matrix.tag }}", tag)


def _run(tmp_path: Path, tag: str, staging: dict[str, bytes], committed: dict[str, bytes] | None = None) -> tuple:
    """Materialise ``native/bin/{_staging,<tag>}`` and run the step."""
    bin_root = tmp_path / "native" / "bin"
    for rel, data in staging.items():
        target = bin_root / "_staging" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for rel, data in (committed or {}).items():
        target = bin_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (bin_root / "_staging").mkdir(parents=True, exist_ok=True)
    script = tmp_path / "stage.sh"
    script.write_text(_step_script(tag), encoding="utf-8", newline="\n")
    proc = subprocess.run(
        # GitHub's REAL invocation of a `shell: bash` step, verified against the
        # runner source (actions/runner `ScriptHandler.RunAsync`: for the
        # built-in shells `bash` takes `GetScriptArgumentsFormat("sh")` =
        # `-e {0}`; the `--noprofile --norc -o pipefail` shape belongs to the
        # `_defaultArguments["bash"]` entry, which is only reached for a
        # step/action that spells a CUSTOM shell string). `--norc` is kept
        # beyond the runner's own flags purely for test determinism — a
        # developer's ~/.bashrc must not be able to break (or fake) the run.
        [_bash_executable(), "--norc", "-e", str(script)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode, proc.stdout + proc.stderr, bin_root


def test_the_directory_layout_stages_every_uploaded_tag(tmp_path):
    """The real shape: the ARM64 upload carries BOTH flavours, the cell uses one."""
    tag = "windows-arm64t"
    staging = {
        "windows-arm64/mm_core.pyd": b"FRESH-abi3",
        "windows-arm64t/mm_core.pyd": b"FRESH-abi3t",
    }
    code, output, bin_root = _run(tmp_path, tag, staging)
    assert code == 0, output
    assert (bin_root / tag / "mm_core.pyd").read_bytes() == b"FRESH-abi3t"
    # the sibling flavour is staged too (the loader picks by directory)
    assert (bin_root / "windows-arm64" / "mm_core.pyd").read_bytes() == b"FRESH-abi3"
    assert not (bin_root / "_staging").exists()


def test_the_linux_layout_stages_all_four_artifacts(tmp_path):
    staging = {
        "linux-x86_64/mm_core.abi3.so": b"A",
        "linux-aarch64/mm_core.abi3.so": b"B",
        "linux-x86_64t/mm_core.abi3t.so": b"C",
        "linux-aarch64t/mm_core.abi3t.so": b"D",
    }
    code, output, bin_root = _run(tmp_path, "linux-x86_64t", staging)
    assert code == 0, output
    for rel, data in staging.items():
        assert (bin_root / rel).read_bytes() == data, rel


def test_an_lca_stripped_bare_file_lands_under_the_cells_tag(tmp_path):
    """The fallback shape: no ``<tag>/`` segment survives the download."""
    code, output, bin_root = _run(tmp_path, "macos-universal2", {"mm_core.abi3.so": b"BARE"})
    assert code == 0, output
    assert (bin_root / "macos-universal2" / "mm_core.abi3.so").read_bytes() == b"BARE"


def test_a_missing_flavour_fails_instead_of_testing_the_committed_binary(tmp_path):
    """The cell must not fall back to whatever the checkout already carried."""
    code, output, bin_root = _run(
        tmp_path,
        "windows-arm64t",
        {"windows-arm64/mm_core.pyd": b"ONLY-GIL"},
        committed={"windows-arm64t/mm_core.pyd": b"COMMITTED-STALE"},
    )
    assert code != 0
    assert "staging failed: windows-arm64t/mm_core.pyd missing" in output
    # The stale committed copy is gone: the job is red AND nothing is left for
    # a later step to load by accident.
    assert not (bin_root / "windows-arm64t" / "mm_core.pyd").exists()


def test_the_fresh_artifact_wins_over_a_non_empty_committed_directory(tmp_path):
    """run #98: ``mv`` of a whole directory fails against a committed one.

    On main / PR checkouts ``native/bin/<tag>/`` already holds the
    published binary, so the merge is FILE-wise and the fresh build must
    overwrite it — otherwise the cell would silently test the previous
    release.
    """
    tag = "linux-x86_64"
    code, output, bin_root = _run(
        tmp_path,
        tag,
        {f"{tag}/mm_core.abi3.so": b"FRESH"},
        committed={f"{tag}/mm_core.abi3.so": b"COMMITTED", f"{tag}/README.md": b"kept"},
    )
    assert code == 0, output
    assert (bin_root / tag / "mm_core.abi3.so").read_bytes() == b"FRESH"
    assert (bin_root / tag / "README.md").read_bytes() == b"kept"


@pytest.mark.parametrize(
    ("tag", "wrong_name"),
    [
        ("windows-arm64t", "mm_core.abi3t.so"),
        ("windows-arm64", "mm_core.abi3.so"),
        ("linux-x86_64t", "mm_core.abi3.so"),
        ("macos-universal2", "mm_core.abi3t.so"),
    ],
)
def test_the_expected_file_name_is_part_of_the_contract(tmp_path, tag, wrong_name):
    """A POSIX-style name under a Windows tag (or a flavour mix-up) must fail.

    Windows keeps the plain ``.pyd`` in BOTH flavours (PEP 803), so the
    ``windows-*`` arm has to precede the ``*t`` arm — a reordered ``case``
    would look for ``mm_core.abi3t.so`` on Windows and reject a correct build,
    or accept a mis-named one.
    """
    code, output, _bin_root = _run(tmp_path, tag, {f"{tag}/{wrong_name}": b"X"})
    assert code != 0
    assert f"staging failed: {tag}/{EXPECTED_NAME[tag]} missing" in output


def test_an_empty_artifact_does_not_satisfy_the_integration_stage(tmp_path):
    path = "windows-arm64t/mm_core.pyd"
    code, output, _ = _run(tmp_path, "windows-arm64t", {path: b""}, committed={path: b"COMMITTED"})
    assert code == 1, output
    assert f"staging failed: {path} missing or empty" in output
