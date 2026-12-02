"""Contract tests for the ``publish-native-bin`` staging program in native.yml.

That step is the ONLY authorised writer of the ten shipped binaries (it runs on
``main`` pushes and commits ``native/native-bin/``), and it is the one place
where a mistake reaches every user of the prebuilt distribution:

* GIL and free-threaded Windows artifacts share the file name ``mm_core.pyd``
  (PEP 803 keeps the plain Windows suffix), so `<tag>` vs `<tag>t` is decided by
  the DIRECTORY alone. A mis-classification would ship the abi3 binary to
  free-threaded interpreters (their CPython refuses to load it) or vice versa.
* A missing tag would silently leave the previous release's binary in place.

The program therefore lives inline in the workflow (so the published bytes are
produced by the code under review, with no extra file to drift), and these
tests EXECUTE THAT EXACT SOURCE — extracted from native.yml by its step name —
against synthetic ``artifacts/`` layouts. If the step is renamed or the heredoc
moves, ``_staging_program()`` fails loudly instead of quietly testing nothing.
"""

from __future__ import annotations

import pathlib
import struct
import subprocess
import sys
import textwrap

from harness import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "native.yml"
STEP_NAME = "Stage the ten platform binaries into native/native-bin/"

# The shipped shape: 5 platforms x 2 Stable-ABI flavours.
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

EM_X86_64 = 0x3E
EM_AARCH64 = 0xB7


def _staging_program() -> str:
    """The ``python3 - <<'PY' … PY`` body of the staging step, de-indented."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert STEP_NAME in workflow, f"the staging step {STEP_NAME!r} is gone from native.yml — update this test"
    marker = "python3 - <<'PY'"
    start = workflow.index(marker, workflow.index(STEP_NAME)) + len(marker)
    end = workflow.index("PY\n", start)
    program = textwrap.dedent(workflow[start:end])
    assert program.lstrip().startswith("import pathlib"), program[:120]
    return program


def _elf(machine: int) -> bytes:
    """Minimal ELF64 header: only ``e_machine`` (bytes 18..20) is classified."""
    data = bytearray(64)
    data[0:4] = b"\x7fELF"
    data[4] = 2
    data[5] = 1
    struct.pack_into("<H", data, 18, machine)
    return bytes(data)


def _fat() -> bytes:
    """Minimal fat Mach-O header (FAT_MAGIC, big-endian on disk)."""
    return b"\xca\xfe\xba\xbe" + b"\x00" * 60


def _run(tmp_path: pathlib.Path, layout: dict[str, bytes]) -> tuple[int, str]:
    """Materialise ``artifacts/<rel>`` and run the extracted program in tmp."""
    artifacts = tmp_path / "artifacts"
    for rel, data in layout.items():
        target = artifacts / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (artifacts).mkdir(exist_ok=True)
    (tmp_path / "native" / "native-bin").mkdir(parents=True, exist_ok=True)
    script = tmp_path / "stage_native_bin.py"
    script.write_text(_staging_program(), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _directory_tag_layout() -> dict[str, bytes]:
    """The real upload shape: download-artifact keeps the ``<tag>/`` segment."""
    return {f"{tag}/{name}": f"BYTES-{tag}".encode() for tag, name in TARGETS.items()}


def test_the_directory_layout_stages_all_ten_binaries(tmp_path):
    """The normal publish path: every tag lands in its own directory, verbatim.

    Byte-for-byte equality is the assertion that matters — a staging bug that
    renamed or mangled the payload would still "pass" a presence-only check.
    """
    layout = _directory_tag_layout()
    code, output = _run(tmp_path, layout)
    assert code == 0, output
    staged = tmp_path / "native" / "native-bin"
    for tag, name in TARGETS.items():
        assert (staged / tag / name).read_bytes() == f"BYTES-{tag}".encode(), tag
    assert len([p for p in staged.rglob("*") if p.is_file()]) == 10


def test_one_flavour_missing_fails_instead_of_publishing_a_stale_binary(tmp_path):
    layout = _directory_tag_layout()
    del layout["windows-arm64t/mm_core.pyd"]
    code, output = _run(tmp_path, layout)
    assert code != 0
    assert "missing platform binaries" in output
    assert "windows-arm64t" in output
    # nothing is written when the set is incomplete
    assert not any((tmp_path / "native" / "native-bin").rglob("*.pyd"))


def test_duplicate_tag_is_rejected(tmp_path):
    """Two uploads for one tag must not silently overwrite each other.

    The stray file is what a second, mis-uploaded artifact would look like
    (both uploads keep a ``<tag>`` segment, so the directory tag matches twice).
    """
    layout = _directory_tag_layout()
    layout["windows-arm64t/mm_core.abi3.so"] = b"STRAY"
    code, output = _run(tmp_path, layout)
    assert code != 0
    assert "duplicate artifact for windows-arm64" in output or "duplicate artifact for windows-arm64t" in output


def test_a_bare_pyd_is_never_staged(tmp_path):
    """A tag-less ``mm_core.pyd`` cannot be attributed — fail closed.

    Windows GIL and abi3t share the file name, so guessing would ship the wrong
    ABI flavour; the documented behaviour is a hard failure.
    """
    layout = {name: b"X" for name in TARGETS.values() if name == "mm_core.pyd"}
    layout["mm_core.pyd"] = b"X"
    code, output = _run(tmp_path, layout)
    assert code != 0
    assert "cannot classify artifact" in output


def test_lca_stripped_layout_is_classified_by_content(tmp_path):
    """The fallback: no ``<tag>`` segment, so content signatures decide.

    ``download-artifact`` stores files relative to the uploads' least common
    ancestor, which CAN drop the tag directory. The linux/macOS payloads are
    still identifiable (ELF ``e_machine`` / ``FAT_MAGIC`` + the ``.abi3t.so``
    name), while the bare Windows ``.pyd`` cannot be — so the run must fail
    with the Windows tags reported as missing, never stage a guess.
    """
    layout = {
        "mm_core.abi3.so": _elf(EM_X86_64),
        "linux-aarch64.abi3.so": _elf(EM_AARCH64),
        "fat.abi3.so": _fat(),
        "mm_core.abi3t.so": _elf(EM_X86_64),
        "linux-aarch64t.abi3t.so": _elf(EM_AARCH64),
        "fat.abi3t.so": _fat(),
        "mm_core.pyd": b"X",
    }
    code, output = _run(tmp_path, layout)
    assert code != 0
    assert "cannot classify artifact" in output
    assert "mm_core.pyd" in output


def test_the_step_still_verifies_all_ten_paths_after_staging():
    """The follow-up verification step must still list every tag.

    It is the guard that turns a silent staging shortfall into a red job, so it
    has to move together with ``TARGETS`` (this is a text pin on purpose: the
    list is shell, and the point is that it covers the same ten paths).
    """
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "Verify all ten platform binaries are staged in the worktree" in workflow
    for tag, name in TARGETS.items():
        assert f"native/native-bin/{tag}/{name}" in workflow, tag
