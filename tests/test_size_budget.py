"""Contract tests for the ``size-budget`` job's enforcement script in native.yml.

That step is the HARD gate of the distribution (``Enforce the size budget``):

* per-binary budget — 5 MiB, doubled for a Mach-O FAT file detected BY CONTENT
  (``FAT_MAGIC`` / ``FAT_MAGIC_64``, big-endian on disk), because the
  downloaded artifact's directory layout is not guaranteed to carry the
  ``macos-universal2`` segment;
* the 10-binary shape contract — exactly the ten ``<tag>/<file>`` pairs of the
  5-platform x 2-Stable-ABI-flavour distribution (the count alone cannot prove
  the shape: a missing ``windows-arm64t`` cancelled out by a stray file would
  still read 10);
* the 40 MB total GUIDELINE — advisory, a ``::warning::`` plus a job-summary
  line, never a failure.

It used to have no executable test at all: the shape contract was verified
once by hand against synthetic trees and never again. The publish staging
step got ``test_publish_staging.py`` for exactly this reason (it is the
single authorised writer of the ten binaries); this file gives the SIZE gate
the same treatment — the script is extracted from native.yml by its step
name through a YAML parse (so a rename fails loudly instead of quietly
testing nothing) and executed against synthetic ``artifacts/`` layouts.

The script is GNU-flavoured (``stat -c`` / ``od -An -tx1``), so the test
probes those tools and skips where they are unavailable (BSD ``stat`` on
macOS has no ``-c``); GitHub always runs the real step on ubuntu-latest.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml
from harness import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "native.yml"
JOB = "size-budget"
STEP_NAME = "Enforce the size budget"

# The shipped shape: 5 platforms x 2 Stable-ABI flavours (same table the
# publish staging and the verifier's closed tag world carry).
TARGETS = {
    "linux-x86_64": "mm_core.abi3.so",
    "linux-aarch64": "mm_core.abi3.so",
    "macos-universal2": "mm_core.abi3.so",
    "windows-x86_64": "mm_core.pyd",
    "windows-arm64": "mm_core.pyd",
    "linux-x86_64t": "mm_core.abi3t.so",
    "linux-aarch64t": "mm_core.abi3t.so",
    "macos-universal2t": "mm_core.abi3t.so",
    "windows-x86_64t": "mm_core.pyd",
    "windows-arm64t": "mm_core.pyd",
}

FAT_MAGIC = b"\xca\xfe\xba\xbe"
ELF_MAGIC = b"\x7fELF"
PE_MAGIC = b"MZ"


def _bash_executable() -> str | None:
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
    return None


@pytest.fixture(scope="module")
def runner() -> tuple[str, str] | None:
    """(bash, script) when the script's own toolchain is available here."""
    bash = _bash_executable()
    if bash is None:
        return None
    # Probe the tools through the SAME Bash that runs the step. Git for
    # Windows can make GNU stat/od available inside Bash even when Python's
    # Windows PATH cannot resolve either command directly.
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        (scratch / "probe.bin").write_bytes(b"x")
        proc = subprocess.run(
            [bash, "--noprofile", "--norc", "-e", "-c", "stat -c %s probe.bin; od -An -tx1 -N4 probe.bin"],
            cwd=tmp,
            capture_output=True,
            timeout=30,
        )
    if proc.returncode != 0:
        return None
    return bash, _step_script()


def _step_script() -> str:
    """The enforcement script, parsed out of native.yml by its step name.

    A YAML parse (not a text slice): the step body is a plain ``run: |``
    block, so its indentation is the parser's job, and a step rename or a move
    to another job fails the asserts below instead of silently testing some
    other script.
    """
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert JOB in jobs, f"the {JOB} job is gone from native.yml — update this test"
    steps = jobs[JOB]["steps"]
    matches = [s for s in steps if s.get("name") == STEP_NAME]
    assert len(matches) == 1, f"expected exactly one {STEP_NAME!r} step, found {len(matches)}"
    script = matches[0]["run"]
    assert "expected exactly 10 platform binaries" in script, "the 10-binary shape contract left the size-budget step"
    assert "OVER BUDGET" in script, "the per-binary budget gate left the size-budget step"
    return script


def _layout() -> dict[str, bytes]:
    """The real download shape: every tag keeps its ``<tag>/`` segment."""
    out = {}
    for tag, name in TARGETS.items():
        magic = FAT_MAGIC if tag.startswith("macos") else (PE_MAGIC if tag.startswith("windows") else ELF_MAGIC)
        out[f"{tag}/{name}"] = magic.ljust(1028, b"\x00")
    return out


def _run(tmp_path: Path, runner_, layout: dict[str, bytes], *, sizes: dict[str, int] | None = None) -> tuple[int, str]:
    """Materialise ``artifacts/<rel>`` and execute the extracted script in tmp.

    ``sizes`` overrides a file's size (padding with zeros after its magic
    prefix) so the budget arithmetic can be exercised without writing real
    multi-megabyte fixtures.
    """
    bash, script = runner_
    artifacts = tmp_path / "artifacts"
    for rel, data in layout.items():
        target = artifacts / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        size = (sizes or {}).get(rel)
        if size is None:
            target.write_bytes(data)
        else:
            prefix = data[: min(len(data), size)]
            target.write_bytes(prefix + b"\x00" * (size - len(prefix)))
    script_path = tmp_path / "size_budget.sh"
    script_path.write_text(script, encoding="utf-8", newline="\n")
    summary = tmp_path / "summary.md"
    # GitHub runs a `run:` step with NO `shell:` key as `bash -e {0}`, and a
    # `shell: bash` step through the SAME `-e {0}` format: the runner source
    # (actions/runner ScriptHandler.RunAsync) maps the built-in `bash` to
    # `GetScriptArgumentsFormat("sh")`, so the `--noprofile --norc -o pipefail`
    # shape in `_defaultArguments["bash"]` is only reached through a CUSTOM
    # shell string. The faithful invocation is therefore `-e` alone — the
    # earlier harness added pipefail and claimed that was GitHub's default.
    # `$GITHUB_STEP_SUMMARY` is always provided; an unset one would make the
    # summary append fail for a reason unrelated to what is under test.
    proc = subprocess.run(
        [bash, "--noprofile", "--norc", "-e", str(script_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
    )
    return proc.returncode, proc.stdout + proc.stderr


def test_the_real_layout_passes_and_reports_the_total(tmp_path, runner):
    """The normal path: ten tagged binaries, all within budget, exit 0.

    The job summary line is part of the contract (the 40 MB guideline is
    tracked through it on EVERY run), so it is asserted, not just tolerated.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    code, output = _run(tmp_path, runner, _layout())
    assert code == 0, output
    assert "binaries: 10, total:" in output
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "binaries: **10** (shape contract: 10)" in summary
    assert "total: **10280 bytes**" in summary


def test_a_misnamed_tag_directory_fails_the_shape_contract(tmp_path, runner):
    """A wrong ``<tag>`` segment must fail even though the count still reads 10.

    This is the hole the per-tag ``-path`` check exists for: the count alone
    cannot tell a renamed directory from the real one.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    del layout["windows-arm64t/mm_core.pyd"]
    layout["windows-arm64T/mm_core.pyd"] = PE_MAGIC + b"\x00" * 1024  # typo'd tag
    code, output = _run(tmp_path, runner, layout)
    assert code != 0
    assert "expected exactly one windows-arm64t/mm_core.pyd, found 0" in output


def test_a_stray_eleventh_binary_fails_the_count(tmp_path, runner):
    """An extra ``.pyd`` (a mis-uploaded artifact) must not pass as the set."""
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    layout["stray/mm_core.pyd"] = PE_MAGIC + b"\x00" * 1024
    code, output = _run(tmp_path, runner, layout)
    assert code != 0
    assert "expected exactly 10 platform binaries (5 abi3 + 5 abi3t), found 11" in output


def test_an_over_budget_binary_fails_hard(tmp_path, runner):
    """The per-binary 5 MiB gate is the enforced limit — 6 MiB of non-fat ELF fails."""
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    code, output = _run(tmp_path, runner, layout, sizes={"linux-x86_64/mm_core.abi3.so": 6 * 1024 * 1024})
    assert code != 0
    assert "OVER BUDGET" in output and "linux-x86_64/mm_core.abi3.so" in output


def test_a_fat_binary_gets_the_content_detected_doubled_budget(tmp_path, runner):
    """A Mach-O FAT file of 6 MiB passes BECAUSE its magic doubles the budget.

    Pins the content-based FAT detection (the tag segment cannot be assumed
    after download-artifact's LCA): the same size under a non-fat magic fails
    the per-binary gate.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    fat_size = 6 * 1024 * 1024
    code, output = _run(tmp_path, runner, layout, sizes={"macos-universal2/mm_core.abi3.so": fat_size})
    assert code == 0, output
    assert "budget 10485760" in output
    # ... and the control: the SAME size with an ELF magic fails.
    layout["macos-universal2/mm_core.abi3.so"] = ELF_MAGIC + b"\x00" * 1024
    code, output = _run(tmp_path, runner, layout, sizes={"macos-universal2/mm_core.abi3.so": fat_size})
    assert code != 0
    assert "OVER BUDGET" in output


def test_an_lca_stripped_flat_layout_fails_the_shape_not_the_count(tmp_path, runner):
    """download-artifact's least-common-ancestor CAN drop the tag directories.

    The count still reads 10 (ten distinct flat file names), so the per-tag
    ``-path`` check is the only thing standing between that layout and a green
    gate — it must fail.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = {
        # POSIX names stay distinguishable without the tag dir (the same
        # fallback vocabulary test_publish_staging uses); the four Windows
        # binaries need distinct stems for the same reason.
        "mm_core.abi3.so": ELF_MAGIC.ljust(1028, b"\x00"),
        "aarch64.abi3.so": ELF_MAGIC.ljust(1028, b"\x00"),
        "fat.abi3.so": FAT_MAGIC.ljust(1028, b"\x00"),
        "mm_core.abi3t.so": ELF_MAGIC.ljust(1028, b"\x00"),
        "aarch64t.abi3t.so": ELF_MAGIC.ljust(1028, b"\x00"),
        "fatt.abi3t.so": FAT_MAGIC.ljust(1028, b"\x00"),
        "x64.pyd": PE_MAGIC.ljust(1028, b"\x00"),
        "x64t.pyd": PE_MAGIC.ljust(1028, b"\x00"),
        "arm64.pyd": PE_MAGIC.ljust(1028, b"\x00"),
        "arm64t.pyd": PE_MAGIC.ljust(1028, b"\x00"),
    }
    code, output = _run(tmp_path, runner, layout)
    assert code != 0
    assert "expected exactly one linux-x86_64/mm_core.abi3.so, found 0" in output


def test_non_binary_files_do_not_count(tmp_path, runner):
    """A stray report/manifest next to the binaries is none of the gate's business."""
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    layout["notes.txt"] = b"verification notes"
    layout["meta.json"] = b"{}"
    code, output = _run(tmp_path, runner, layout)
    assert code == 0, output
    assert "binaries: 10, total:" in output


def test_the_total_guideline_is_advisory_not_a_gate(tmp_path, runner):
    """The 40 MB total is a GUIDELINE: an overage warns, it never fails.

    User decision (Agent/MEMO.md): the per-binary 5 MiB budget is the
    hard gate, the total is advisory and the shipped set already exceeds it
    (~41.7 MiB). Nothing exercised this branch — making it ``exit 1`` left the
    whole suite green (measured), which would turn every future release run
    red for a documented, accepted overage.

    The fixture stays inside every per-binary budget (8 x 4 MiB single-arch +
    2 x 6 MiB FAT) so ONLY the total branch can fire: 44 MiB = 10 % over.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    sizes = {rel: (6 * 1024 * 1024 if rel.startswith("macos-") else 4 * 1024 * 1024) for rel in layout}
    code, output = _run(tmp_path, runner, layout, sizes=sizes)
    assert code == 0, output
    assert "OVER BUDGET" not in output
    assert "::warning::" in output
    assert "exceeds the 40 MB guideline by 10%" in output
    assert "advisory, non-blocking" in output
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "**OVER GUIDELINE** (> 40 MB by 10%)" in summary
    assert "total: **46137344 bytes**" in summary


def test_an_empty_artifact_does_not_count_as_a_binary(tmp_path, runner):
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    layout["windows-arm64t/mm_core.pyd"] = b""
    code, output = _run(tmp_path, runner, layout)
    assert code == 1, output
    assert "EMPTY ARTIFACT: artifacts/windows-arm64t/mm_core.pyd" in output


def test_the_wide_fat_magic_gets_the_doubled_budget_too(tmp_path, runner):
    """Both on-disk FAT magics mean "two architecture slices".

    ``FAT_MAGIC`` (0xcafebabe) carries 20-byte ``fat_arch`` entries,
    ``FAT_MAGIC_64`` (0xcafebabf) the 32-byte ``fat_arch_64`` form used once an
    offset or size exceeds u32. The step's comment names both and the verifier
    parses both (``scripts/verify_native_binary.py``'s stride-aware branch),
    but only the first was ever executed here: dropping ``cafebabf`` from the
    ``case`` survived the entire suite (measured) — a 6 MiB wide-fat universal2
    binary would then fail a budget that exists precisely for fat files.
    """
    if runner is None:
        pytest.skip("bash with GNU stat/od is required for the size-budget script")
    layout = _layout()
    wide = b"\xca\xfe\xba\xbf"
    layout["macos-universal2/mm_core.abi3.so"] = wide + b"\x00" * 1024
    code, output = _run(tmp_path, runner, layout, sizes={"macos-universal2/mm_core.abi3.so": 6 * 1024 * 1024})
    assert code == 0, output
    assert "macos-universal2/mm_core.abi3.so: 6291456 bytes (magic cafebabf, budget 10485760)" in output
    # the abi3t sibling takes the same path
    layout["macos-universal2t/mm_core.abi3t.so"] = wide + b"\x00" * 1024
    code, output = _run(tmp_path, runner, layout, sizes={"macos-universal2t/mm_core.abi3t.so": 6 * 1024 * 1024})
    assert code == 0, output
    assert "(magic cafebabf, budget 10485760)" in output
