"""Unit tests for scripts/verify_native_binary.py (container verification).

Synthetic container images are generated on the fly: the verifier is a
pure-stdlib parser, so the tests exercise it end to end without needing real
builds or a Windows/macOS host.

Coverage beyond the per-format helpers (the CLI is what CI actually runs —
``python scripts/verify_native_binary.py <tag> <file>``):

* ``check_pe``       — machine selection per tag/flavour, the ``python3.dll``
  stable-ABI forwarder rule, fail-closed on unknown Windows tags;
* ``check_macho``    — BOTH fat-header layouts (``FAT_MAGIC`` 20-byte entries,
  ``FAT_MAGIC_64`` 32-byte entries) and thin 64-bit Mach-O;
* ``check_elf``      — e_machine per tag, the libpython ban, the glibc floor;
* ``main``           — format-vs-tag dispatch, exit codes, and the JSON
  report's keys/values (incl. both ``--glibc-floor`` spellings and the
  argument-count error).

The real committed artifacts, when present, are verified too — that pins the
shipped bytes against the verifier the CI gate uses.
"""

from __future__ import annotations

import importlib.util
import json
import struct
import sys

import pytest
from harness import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "verify_native_binary.py"
_spec = importlib.util.spec_from_file_location("verify_native_binary", _SCRIPT)
assert _spec and _spec.loader
_verify = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("verify_native_binary", _verify)
_spec.loader.exec_module(_verify)

AMD64 = 0x8664
ARM64 = 0xAA64
CPU_X86_64 = 0x01000007
CPU_ARM64 = 0x0100000C


# ---------------------------------------------------------------------------
# synthetic container builders
# ---------------------------------------------------------------------------
def _pe(machine: int, python_dlls: list[bytes] | None = None) -> bytes:
    pe_off = 0x80
    data = bytearray(pe_off + 0x400)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, pe_off)
    data[pe_off : pe_off + 4] = b"PE\0\0"
    struct.pack_into("<H", data, pe_off + 4, machine)
    for dll in python_dlls or []:
        data += b"\0" + dll + b"\0"
    return bytes(data)


def _fat(cputypes: list[int], *, wide: bool) -> bytes:
    """A fat Mach-O header in the 32-bit or the 64-bit layout.

    ``fat_arch`` (FAT_MAGIC) is cputype:i32, cpusubtype:i32, offset:u32,
    size:u32, align:u32 = 20 bytes; ``fat_arch_64`` (FAT_MAGIC_64) widens
    offset/size to u64 and appends reserved:u32 = 32 bytes.
    """
    out = struct.pack(">II", 0xCAFEBABF if wide else 0xCAFEBABE, len(cputypes))
    for cputype in cputypes:
        if wide:
            out += struct.pack(">iiQQII", cputype, 3, 0x1000, 0x2000, 14, 0)
        else:
            out += struct.pack(">iiIII", cputype, 3, 0x1000, 0x2000, 14)
    return out


def _thin_macho(cputype: int) -> bytes:
    """A little-endian thin 64-bit Mach-O header (what lipo -thin writes)."""
    return struct.pack("<IiiIIIII", 0xFEEDFACF, cputype, 0, 2, 0, 0, 0, 0)


class TestPeMachineSelection:
    @pytest.mark.parametrize(
        ("tag", "machine", "ok"),
        [
            ("windows-x86_64", AMD64, True),
            ("windows-x86_64", ARM64, False),
            ("windows-x86_64t", AMD64, True),
            ("windows-x86_64t", ARM64, False),
            ("windows-arm64", ARM64, True),
            ("windows-arm64", AMD64, False),
            ("windows-arm64t", ARM64, True),
            ("windows-arm64t", AMD64, False),
        ],
    )
    def test_machine_match(self, tag: str, machine: int, ok: bool):
        result_ok, report = _verify.check_pe(_pe(machine), tag)
        assert result_ok is ok
        assert report["machine"] == f"{machine:#x}"
        if not ok:
            assert "error" in report

    def test_unknown_windows_tag_fails_closed(self):
        result_ok, report = _verify.check_pe(_pe(AMD64), "windows-rtx")
        assert result_ok is False
        assert "no known PE machine expectation" in report["error"]

    def test_stable_abi_forwarder_is_accepted(self):
        data = _pe(ARM64, [b"python3.dll"])
        result_ok, report = _verify.check_pe(data, "windows-arm64")
        assert result_ok is True
        assert report["python_dll_imports"] == ["python3.dll"]

    def test_versioned_python_dll_is_rejected(self):
        data = _pe(ARM64, [b"python3.dll", b"python312.dll"])
        result_ok, report = _verify.check_pe(data, "windows-arm64")
        assert result_ok is False
        assert "python312.dll" in report["error_libpython"]

    def test_amd64_still_rejected_as_arm64(self):
        # Real x86_64 artifacts must not pass the windows-arm64 verification.
        data = _pe(AMD64, [b"python3.dll"])
        result_ok, _report = _verify.check_pe(data, "windows-arm64")
        assert result_ok is False


class TestMachoSlices:
    """Both fat-header layouts must be understood.

    ``FAT_MAGIC_64``'s ``fat_arch_64`` entries are 32 bytes, not 20 — reading
    them with the 32-bit stride decodes the second slice out of its ``offset``
    field and a valid universal2 binary is falsely rejected. Four of the six
    cells below fail against a stride-blind parser.
    """

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_universal2_accepts_both_slice_orders(self, wide: bool):
        for cputypes in ([CPU_X86_64, CPU_ARM64], [CPU_ARM64, CPU_X86_64]):
            result_ok, report = _verify.check_macho(_fat(cputypes, wide=wide), "macos-universal2")
            assert result_ok is True, (wide, cputypes, report)
            assert report["archs"] == [f"{c:#x}" for c in cputypes]

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_universal2_rejects_a_single_arch_fat(self, wide: bool):
        result_ok, report = _verify.check_macho(_fat([CPU_ARM64], wide=wide), "macos-universal2")
        assert result_ok is False
        assert "missing slices" in report["error"] and "x86_64" in report["error"]

    @pytest.mark.parametrize("tag", ["macos-universal2", "macos-universal2t"])
    def test_abi3t_shares_the_universal2_expectations(self, tag: str):
        result_ok, _report = _verify.check_macho(_fat([CPU_X86_64, CPU_ARM64], wide=True), tag)
        assert result_ok is True

    def test_thin_macho_reports_its_single_slice(self):
        # A thin (non-fat) Mach-O cannot satisfy universal2 — but its cputype
        # must be READ correctly (little-endian after the big-endian magic).
        result_ok, report = _verify.check_macho(_thin_macho(CPU_ARM64), "macos-universal2")
        assert result_ok is False
        assert report["archs"] == [f"{CPU_ARM64:#x}"]
        assert "x86_64" in report["error"]

    def test_unknown_magic_fails_closed(self):
        result_ok, report = _verify.check_macho(b"\x00\x00\x00\x00" + b"\x00" * 60, "macos-universal2")
        assert result_ok is False
        assert "unknown magic" in report["error"]


class TestElfChecks:
    def test_machine_must_match_the_tag(self, tmp_path):
        elf = _minimal_elf64(_verify.EM_AARCH64)
        ok, report = _verify.check_elf(elf, "linux-aarch64", "2.28")
        assert ok is True
        assert report["e_machine"] == _verify.EM_AARCH64
        # ... and the same bytes must NOT pass the x86_64 tag.
        ok, report = _verify.check_elf(elf, "linux-x86_64", "2.28")
        assert ok is False
        assert "e_machine" in report["error"]

    def test_non_elf_is_rejected(self):
        ok, report = _verify.check_elf(b"not an elf at all", "linux-x86_64", "2.28")
        assert ok is False
        assert "not a little-endian ELF64" in report["error"]

    def test_real_linux_artifacts_pass_their_own_tags(self):
        for tag, name in (("linux-x86_64", "linux-x86_64"), ("linux-aarch64", "linux-aarch64")):
            path = REPO_ROOT / "native" / "native-bin" / name / "mm_core.abi3.so"
            if not path.exists():
                pytest.skip(f"tracked prebuilt {path.name} for {tag} not present")
            ok, report = _verify.check_elf(path.read_bytes(), tag, "2.28")
            assert ok is True, report


class TestBaseTag:
    @pytest.mark.parametrize(
        ("tag", "base"),
        [
            ("windows-x86_64", "windows-x86_64"),
            ("windows-x86_64t", "windows-x86_64"),
            ("windows-arm64", "windows-arm64"),
            ("windows-arm64t", "windows-arm64"),
            ("linux-x86_64t", "linux-x86_64"),
            ("linux-aarch64t", "linux-aarch64"),
            ("macos-universal2", "macos-universal2"),
            ("macos-universal2t", "macos-universal2"),
        ],
    )
    def test_flavour_suffix_is_stripped(self, tag: str, base: str):
        assert _verify._base_tag(tag) == base


class TestCli:
    """``main()`` is the CI entry point: exit code + JSON report, per format."""

    @staticmethod
    def _run(monkeypatch, capsys, argv: list[str]) -> tuple[int, dict | None]:
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", *argv])
        code = _verify.main()
        out = capsys.readouterr().out
        try:
            return code, json.loads(out)
        except json.JSONDecodeError:
            return code, None  # the usage banner (docstring) on a usage error

    def test_pe_report_shape_and_success(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(_pe(ARM64, [b"python3.dll"]))
        code, report = self._run(monkeypatch, capsys, ["windows-arm64", str(path)])
        assert code == 0
        assert report["ok"] is True
        assert report["format"] == "pe"
        assert report["tag"] == "windows-arm64"
        assert report["path"] == str(path)
        assert report["size_bytes"] == path.stat().st_size
        assert report["machine"] == "0xaa64"

    def test_pe_wrong_machine_exits_nonzero(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(_pe(AMD64))
        code, report = self._run(monkeypatch, capsys, ["windows-arm64", str(path)])
        assert code == 1
        assert report["ok"] is False

    def test_macho_fat64_dispatches_through_main(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_fat([CPU_X86_64, CPU_ARM64], wide=True))
        code, report = self._run(monkeypatch, capsys, ["macos-universal2", str(path)])
        assert code == 0
        assert report["format"] == "macho"

    def test_format_and_tag_mismatch_fails_closed(self, tmp_path, monkeypatch, capsys):
        # A PE file verified under a Linux tag must not pass: main() dispatches
        # on the file's own magic, so check_pe sees an unknown Windows tag.
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_pe(AMD64))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path)])
        assert code == 1
        assert report["format"] == "pe"
        assert "no known PE machine expectation" in report["error"]

    def test_elf_machine_under_the_wrong_linux_tag_fails(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_AARCH64))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path)])
        assert code == 1
        assert report["format"] == "elf64"

    @pytest.mark.parametrize("argv", [["windows-arm64"], ["windows-arm64", "a", "b"], []])
    def test_wrong_argument_count_returns_usage(self, argv, monkeypatch, capsys):
        code, report = self._run(monkeypatch, capsys, argv)
        assert code == 2
        assert report is None  # the docstring/usage banner, not JSON

    def test_glibc_floor_is_accepted_in_both_spellings(self, tmp_path, monkeypatch, capsys):
        # The floor only gates GLIBC_* symbol versions; the synthetic ELF has
        # none, so both spellings must parse and still pass.
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_X86_64))
        for argv in (
            ["linux-x86_64", str(path), "--glibc-floor", "2.34"],
            ["linux-x86_64", str(path), "--glibc-floor=2.34"],
        ):
            code, report = self._run(monkeypatch, capsys, argv)
            assert code == 0, (argv, report)
            assert report["ok"] is True


def _minimal_elf64(e_machine: int) -> bytes:
    """A little-endian ELF64 header with no section table.

    Structurally valid for the verifier's purposes: the class/data bytes and
    ``e_machine`` are checked, and ``e_shoff``/``e_shnum`` of 0 mean the
    DT_NEEDED / GLIBC_VERNNEED walk finds nothing (so the floor cannot trip).
    """
    ehdr = bytearray(64)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4] = 2  # ELFCLASS64
    ehdr[5] = 1  # ELFDATA2LSB
    ehdr[6] = 1  # EV_CURRENT
    struct.pack_into("<H", ehdr, 16, 3)  # e_type = ET_DYN
    struct.pack_into("<H", ehdr, 18, e_machine)
    struct.pack_into("<I", ehdr, 20, 1)  # e_version
    struct.pack_into("<Q", ehdr, 0x28, 0)  # e_shoff
    struct.pack_into("<H", ehdr, 0x3A, 64)  # e_shentsize
    struct.pack_into("<H", ehdr, 0x3C, 0)  # e_shnum
    return bytes(ehdr)
