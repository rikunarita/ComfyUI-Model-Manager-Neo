"""Unit tests for scripts/verify_native_binary.py (container verification).

Synthetic container images are generated on the fly: the verifier is a
pure-stdlib parser, so the tests exercise it end to end without needing real
builds or a Windows/macOS host.

Coverage beyond the per-format helpers (the CLI is what CI actually runs —
``python scripts/verify_native_binary.py <tag> <file>``):

* ``check_pe``       — machine selection per tag/flavour, the FLAVOUR-aware
  stable-ABI forwarder rule (``python3.dll`` for abi3, ``python3t.dll`` for
  abi3t per PEP 803), fail-closed on unknown Windows tags;
* ``check_macho``    — BOTH fat-header layouts (``FAT_MAGIC`` 20-byte entries,
  ``FAT_MAGIC_64`` 32-byte entries) and thin 64-bit Mach-O;
* ``check_elf``      — e_machine per tag, the libpython ban, the glibc floor;
* ``main``           — format-vs-tag dispatch, exit codes, and the JSON
  report's keys/values (incl. both ``--glibc-floor`` spellings and the
  argument-count error).

The real committed artifacts, when present, are verified too — that pins the
shipped bytes against the verifier the CI gate uses, INCLUDING the forwarder
rule that used to be blind to the abi3t spelling (the shipped
``windows-x86_64t/mm_core.pyd`` imports ``python3t.dll``; a ``python3\\d*.dll``
pattern reported an empty import list and let the rule pass vacuously).
"""

from __future__ import annotations

import importlib.util
import json
import struct
import subprocess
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
def _pe(machine: int, dlls: list[bytes] | None = None, *, delay_dlls: tuple[bytes, ...] = ()) -> bytes:
    """Map import descriptors and their ASCII names into a file-backed section.

    Microsoft PE/COFF: PE32+ has a data directory at optional-header offset
    112; slots 1 and 13 point to normal and delay import descriptors. The
    name RVAs are not file offsets. Unused thunks are outside this gate's scope.
    """
    pe_off = 0x80
    optional = pe_off + 24
    optional_size = 240
    section = optional + optional_size
    raw, rva, size = 0x200, 0x1000, 0x400
    data = bytearray(raw + size)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, pe_off)
    data[pe_off : pe_off + 4] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, pe_off + 4, machine, 1, 0, 0, 0, optional_size, 0x2002)
    struct.pack_into("<H", data, optional, 0x20B)  # PE32+
    struct.pack_into("<I", data, optional + 108, 16)  # NumberOfRvaAndSizes
    data[section : section + 8] = b".rdata\0\0"
    struct.pack_into("<IIII", data, section + 8, size, rva, size, raw)

    names = raw + 0x200
    for imports, slot, relative, stride, name_field in (
        (dlls if dlls is not None else [b"python3.dll"], 1, 0, 20, 12),
        (delay_dlls, 13, 0x100, 32, 4),
    ):
        if not imports:
            continue
        struct.pack_into("<II", data, optional + 112 + 8 * slot, rva + relative, stride * (len(imports) + 1))
        for i, dll in enumerate(imports):
            entry = raw + relative + i * stride
            if slot == 13:
                struct.pack_into("<I", data, entry, 1)  # dlattrRva
            struct.pack_into("<I", data, entry + name_field, rva + names - raw)
            data[names : names + len(dll)] = dll
            names += len(dll) + 1  # zero-initialized terminator
    return bytes(data)


def _fat(cputypes: list[int], *, wide: bool) -> bytes:
    """Both fat layouts with separate in-bounds 64-bit Mach-O slices."""
    stride = 32 if wide else 20
    headers = bytearray(struct.pack(">II", 0xCAFEBABF if wide else 0xCAFEBABE, len(cputypes)))
    payload = bytearray()
    for cputype in cputypes:
        thin = _thin_macho(cputype)
        offset = 8 + stride * len(cputypes) + len(payload)
        if wide:
            headers += struct.pack(">iiQQII", cputype, 0, offset, len(thin), 2, 0)
        else:
            headers += struct.pack(">iiIII", cputype, 0, offset, len(thin), 2)
        payload += thin
    return bytes(headers + payload)


def _thin_macho(cputype: int) -> bytes:
    """A little-endian thin 64-bit Mach-O header (what lipo -thin writes)."""
    return struct.pack("<IiiIIIII", 0xFEEDFACF, cputype, 0, 2, 0, 0, 0, 0)


def _elf64_dynamic(
    e_machine: int,
    needed: list[str],
    verneed_groups: list[list[str]],
    *,
    after_dt_null: list[str] | None = None,
) -> bytes:
    """A little-endian ELF64 image carrying ``.dynstr`` / ``.dynamic`` /
    ``.gnu.version_r`` — the three sections the abi3 promises are read from.

    ``_minimal_elf64`` has no section table at all, so it can only ever
    exercise ``e_machine``: the DT_NEEDED walk (the "no versioned libpython"
    rule) and the GLIBC symbol-version walk (the glibc floor) never run on it.
    This builder makes both reachable with synthetic bytes, so the two rules
    can be proven to FIRE — the shipped artifacts are clean, so a positive
    test against them cannot tell a working rule from a deleted one.

    Section indices are part of the fixture: ``.dynamic`` and
    ``.gnu.version_r`` reach ``.dynstr`` through ``sh_link`` (index 1).
    ``verneed_groups`` models one ``Elf64_Verneed`` entry per dependency file
    (``vn_next`` chain), each with one ``Elf64_Vernaux`` per symbol version
    (``vna_next`` chain). ``after_dt_null`` appends entries past the
    terminating DT_NULL, which the ELF spec says must be ignored.
    """
    names: list[str] = []
    for name in [*needed, *(after_dt_null or []), *(v for group in verneed_groups for v in group)]:
        if name not in names:
            names.append(name)
    strtab = bytearray(b"\0")
    offsets: dict[str, int] = {}
    for name in names:
        offsets[name] = len(strtab)
        strtab += name.encode("ascii") + b"\0"

    dyn = bytearray()
    for name in needed:
        dyn += struct.pack("<qQ", _verify.DT_NEEDED, offsets[name])
    dyn += struct.pack("<qQ", _verify.DT_NULL, 0)
    for name in after_dt_null or []:
        dyn += struct.pack("<qQ", _verify.DT_NEEDED, offsets[name])

    verneed = bytearray()
    for index, group in enumerate(verneed_groups):
        # Elf64_Verneed: vn_version, vn_cnt, vn_file, vn_aux, vn_next (16 B);
        # vn_aux/vn_next are RELATIVE to this entry's own start.
        vn_next = 0 if index == len(verneed_groups) - 1 else 16 * (len(group) + 1)
        verneed += struct.pack("<HHIII", 1, len(group), 0, 16, vn_next)
        for position, name in enumerate(group):
            # Elf64_Vernaux: vna_hash, vna_flags, vna_other, vna_name, vna_next
            vna_next = 0 if position == len(group) - 1 else 16
            verneed += struct.pack("<IHHII", 0, 0, 2, offsets[name], vna_next)

    shoff = 0x400
    shnum = 4
    strtab_off = shoff + shnum * 64
    dyn_off = strtab_off + len(strtab)
    verneed_off = dyn_off + len(dyn)
    data = bytearray(verneed_off + len(verneed))
    data[0:4] = b"\x7fELF"
    data[4] = 2  # ELFCLASS64
    data[5] = 1  # ELFDATA2LSB
    data[6] = 1  # EV_CURRENT
    struct.pack_into("<H", data, 16, 3)  # e_type = ET_DYN
    struct.pack_into("<H", data, 18, e_machine)
    struct.pack_into("<I", data, 20, 1)  # e_version
    struct.pack_into("<Q", data, 0x28, shoff)
    struct.pack_into("<H", data, 0x3A, 64)  # e_shentsize
    struct.pack_into("<H", data, 0x3C, shnum)

    def section(index: int, sh_type: int, offset: int, size: int, link: int = 0) -> None:
        base = shoff + index * 64
        struct.pack_into("<I", data, base + 4, sh_type)
        struct.pack_into("<Q", data, base + 0x18, offset)
        struct.pack_into("<Q", data, base + 0x20, size)
        struct.pack_into("<I", data, base + 0x28, link)

    section(0, 0, 0, 0)  # SHT_NULL
    section(1, 3, strtab_off, len(strtab))  # SHT_STRTAB (.dynstr)
    section(2, _verify.SHT_DYNAMIC, dyn_off, len(dyn), 1)
    section(3, _verify.SHT_GNU_VERNEED, verneed_off, len(verneed), 1)
    data[strtab_off : strtab_off + len(strtab)] = strtab
    data[dyn_off : dyn_off + len(dyn)] = dyn
    data[verneed_off : verneed_off + len(verneed)] = verneed
    return bytes(data)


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
        forwarder = b"python3t.dll" if tag.endswith("t") else b"python3.dll"
        result_ok, report = _verify.check_pe(_pe(machine, [forwarder]), tag)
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

    # --- the FLAVOUR-aware forwarder rule (PEP 803) -------------------------
    # abi3 links python3.dll, abi3t links python3t.dll. Both spellings must be
    # SEEN by the scan (the old `python3\d*\.dll` pattern saw neither `t`
    # name, so every abi3t artifact reported an empty list and the rule could
    # never fire), and a binary carrying the OTHER flavour's forwarder is a
    # mis-staged build — exactly the hazard the directory-tag rule cannot see.
    @pytest.mark.parametrize(
        ("tag", "dll", "ok"),
        [
            ("windows-x86_64", b"python3.dll", True),
            ("windows-x86_64", b"python3t.dll", False),
            ("windows-x86_64", b"python312.dll", False),
            ("windows-x86_64t", b"python3t.dll", True),
            ("windows-x86_64t", b"python3.dll", False),
            ("windows-x86_64t", b"python315t.dll", False),
            ("windows-arm64t", b"python3t.dll", True),
            ("windows-arm64t", b"python315.dll", False),
        ],
    )
    def test_forwarder_is_flavour_aware(self, tag: str, dll: bytes, ok: bool):
        machine = ARM64 if "arm64" in tag else AMD64
        result_ok, report = _verify.check_pe(_pe(machine, [dll]), tag)
        assert result_ok is ok, report
        assert report["python_dll_imports"] == [dll.decode()]  # the scan SEES it
        assert report["allowed_forwarder"] == ("python3t.dll" if tag.endswith("t") else "python3.dll")
        if not ok:
            assert "error_libpython" in report

    def test_versioned_abi3t_reference_is_reported(self):
        data = _pe(AMD64, [b"python3t.dll", b"python315t.dll"])
        result_ok, report = _verify.check_pe(data, "windows-x86_64t")
        assert result_ok is False
        assert "python315t.dll" in report["error_libpython"]

    # --- import-name CASE (PE import resolution is case-insensitive) --------
    # `Python312.dll` is a versioned reference the loader resolves exactly
    # like `python312.dll`, so the scan must not be blind to it; `PYTHON3.DLL`
    # is the plain forwarder and must pass. The case-sensitive scan answered
    # an empty import list for both — the same fail-open family as the `t`
    # blind spot above (the rule exists but cannot fire on a spelling Windows
    # accepts).
    @pytest.mark.parametrize(
        ("tag", "dll", "ok"),
        [
            ("windows-arm64", b"PYTHON3.DLL", True),
            ("windows-arm64", b"Python3.Dll", True),
            ("windows-arm64t", b"PYTHON3T.DLL", True),
            ("windows-arm64", b"Python312.DLL", False),
            ("windows-x86_64t", b"PYTHON315T.dll", False),
            ("windows-x86_64", b"PYTHON3T.DLL", False),  # wrong flavour, upper
        ],
    )
    def test_the_dll_scan_is_case_insensitive(self, tag: str, dll: bytes, ok: bool):
        machine = ARM64 if "arm64" in tag else AMD64
        result_ok, report = _verify.check_pe(_pe(machine, [dll]), tag)
        assert result_ok is ok, report
        assert report["python_dll_imports"] == [dll.decode().lower()], report
        if not ok:
            assert "error_libpython" in report

    def test_dll_name_in_unrelated_bytes_is_not_an_import(self):
        data = _pe(ARM64, [b"python3t.dll", b"not_python312.dll"]) + b"\0python315t.dll\0"
        result_ok, report = _verify.check_pe(data, "windows-arm64t")
        assert result_ok is True, report
        assert report["python_dll_imports"] == ["python3t.dll"]

    @pytest.mark.parametrize("dlls", [[], [b"KERNEL32.dll"]], ids=["no-import-directory", "non-python-imports"])
    def test_expected_forwarder_must_be_imported_not_merely_mentioned(self, dlls):
        data = _pe(ARM64, dlls) + b"\0python3t.dll\0"
        result_ok, report = _verify.check_pe(data, "windows-arm64t")
        assert result_ok is False, report
        assert report["python_dll_imports"] == []
        assert "missing" in report["error_libpython"] and "python3t.dll" in report["error_libpython"]

    @pytest.mark.parametrize("delay_name", [b"kernel32.dll", b"Python315t.DLL"])
    def test_delay_imports_are_subject_to_the_same_forwarder_rule(self, delay_name):
        result_ok, report = _verify.check_pe(_pe(ARM64, [b"python3t.dll"], delay_dlls=(delay_name,)), "windows-arm64t")
        if delay_name.startswith(b"Python"):
            assert not result_ok
            assert "python315t.dll" in report["error_libpython"]
        else:
            assert result_ok, report
            assert report["python_dll_imports"] == ["python3t.dll"]

    @pytest.mark.parametrize(
        ("damage", "diagnostic"),
        [("coff", "COFF header"), ("section", "file-backed"), ("name", "RVA"), ("terminator", "unterminated")],
    )
    def test_truncated_or_malformed_import_tables_fail_through_the_cli(
        self, tmp_path, monkeypatch, capsys, damage, diagnostic
    ):
        data = bytearray(_pe(ARM64))
        if damage == "coff":
            data = data[:0x86]  # signature and machine survive; not the COFF header
        elif damage == "section":
            data = data[:-1]  # the last section's declared bytes exceed EOF
        elif damage == "name":
            struct.pack_into("<I", data, 0x200 + 12, 0x80000)
        else:
            struct.pack_into("<I", data, 0x80 + 24 + 124, 20)  # only one descriptor, no sentinel
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(data)
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", "windows-arm64", str(path)])
        assert _verify.main() == 1
        report = json.loads(capsys.readouterr().out)
        assert report["ok"] is False
        assert diagnostic in report["error"], report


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

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_intact_fat_table_without_the_whole_slice_fails(self, wide):
        data = _fat([CPU_X86_64, CPU_ARM64], wide=wide)[:-1]
        result_ok, report = _verify.check_macho(data, "macos-universal2t")
        assert result_ok is False, report
        assert "slice" in report["error"] and "out of range" in report["error"]

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_slice_header_must_agree_with_the_fat_table(self, wide):
        data = bytearray(_fat([CPU_X86_64, CPU_ARM64], wide=wide))
        struct.pack_into("<i", data, len(data) - 32 + 4, CPU_X86_64)
        result_ok, report = _verify.check_macho(bytes(data), "macos-universal2")
        assert result_ok is False, report
        assert "architecture" in report["error"]

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_fat_slice_ranges_must_not_overlap(self, wide):
        data = bytearray(_fat([CPU_X86_64, CPU_ARM64], wide=wide))
        # Grow the first range into the second slice without moving either
        # header or taking the first range outside the file.
        struct.pack_into(">Q" if wide else ">I", data, 24 if wide else 20, 48)
        result_ok, report = _verify.check_macho(bytes(data), "macos-universal2")
        assert result_ok is False, report
        assert "overlap" in report["error"]

    @pytest.mark.parametrize("order", ["<", ">"], ids=["little-endian", "big-endian"])
    def test_thin_macho_reports_its_single_slice(self, order):
        # A thin (non-fat) Mach-O cannot satisfy universal2. Even for an
        # unsupported layout, the diagnostic must read its CPU in the right order.
        data = struct.pack(f"{order}IiiIIIII", 0xFEEDFACF, CPU_ARM64, 0, 2, 0, 0, 0, 0)
        result_ok, report = _verify.check_macho(data, "macos-universal2")
        assert result_ok is False
        assert report["archs"] == [f"{CPU_ARM64:#x}"]
        assert "x86_64" in report["error"]

    def test_unknown_magic_fails_closed(self):
        result_ok, report = _verify.check_macho(b"\x00\x00\x00\x00" + b"\x00" * 60, "macos-universal2")
        assert result_ok is False
        assert "unknown magic" in report["error"]

    def test_truncated_file_reports_instead_of_raising(self, tmp_path, monkeypatch, capsys):
        """A 0-byte / short artifact must produce the JSON report + exit 1.

        Under a macOS tag the closed-tag guard cannot catch it (the tag IS a
        Mach-O tag), so the magic read used to escape as ``struct.error`` — a
        traceback with no machine-readable reason in the CI log.
        """
        for data in (b"", b"\xca\xfe"):
            path = tmp_path / "mm_core.abi3.so"
            path.write_bytes(data)
            for tag in ("macos-universal2", "macos-universal2t"):
                monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", tag, str(path)])
                code = _verify.main()
                out = capsys.readouterr().out
                report = json.loads(out)
                assert code == 1, (tag, data)
                assert report["ok"] is False
                assert "too small to be a Mach-O container" in report["error"]

    @pytest.mark.parametrize(
        ("nfat", "wide"),
        [(2, False), (2, True), (3, True)],
        ids=["FAT_MAGIC 2 slices", "FAT_MAGIC_64 2 slices", "FAT_MAGIC_64 3 slices"],
    )
    def test_fat_table_beyond_the_file_reports(self, nfat, wide):
        """A fat header claiming more slices than the file carries must report.

        The magic-size guard only covers the 8-byte header; the arch TABLE it
        points at (20/32 bytes per slice) is a second read the 2026-12-02 fix
        did not cover — a truncated copy that kept ``magic + nfat`` but lost
        the table escaped as ``struct.error``.
        """
        stride = 32 if wide else 20
        data = struct.pack(">II", 0xCAFEBABF if wide else 0xCAFEBABE, nfat) + b"\x00" * (stride - 2)
        result_ok, report = _verify.check_macho(data, "macos-universal2")
        assert result_ok is False
        assert "fat arch table out of range" in report["error"], report
        assert str(nfat) in report["error"]


class TestTruncatedContainers:
    """Every container path must answer a truncated file with the JSON report.

    The CLI's documented contract is ``Exit code 0 = all checks passed; the
    JSON report is printed either way``. The Mach-O magic guard was the first
    instance of honouring it (2026-12-02); PE and ELF64 carried the same hole
    plus three deeper ones, all measured before this fix:

    * a PE shorter than its DOS header (the ``e_lfanew`` read at 0x3C),
    * a PE that ends exactly at its signature (the machine read at pe_off+4),
    * an ELF64 shorter than its 64-byte header (``e_machine`` / ``e_shoff`` /
      ``e_shnum``), and a partially-copied LARGE artifact whose section-header
      table points far past EOF,
    * a structurally corrupt ELF whose section offsets walk past EOF.

    None of these weakened the gate — an escape was already exit 1 — but the
    CI log got a bare traceback instead of the machine-readable reason the
    contract promises.
    """

    @pytest.mark.parametrize("nbytes", [2, 10, 30, 50, 63], ids=lambda n: f"{n} bytes")
    def test_short_pe_files_report_instead_of_raising(self, tmp_path, monkeypatch, capsys, nbytes):
        # A file that keeps the "MZ" stub but not the 64-byte DOS header (the
        # e_lfanew field lives at 0x3C). Shorter non-MZ files never reach
        # check_pe — main() dispatches them to check_macho, whose closed-tag
        # guard rejects them as a JSON failure too.
        data = (b"MZ" + b"\x00" * nbytes)[:nbytes]
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(data)
        for tag in ("windows-arm64", "windows-arm64t"):
            monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", tag, str(path)])
            code = _verify.main()
            out = capsys.readouterr().out
            report = json.loads(out)  # a traceback would leave this unparsable
            assert code == 1, (tag, nbytes)
            assert report["ok"] is False
            assert report["format"] == "pe"
            assert "too small to be a PE container" in report["error"], (tag, report)

    def test_pe_ending_exactly_at_the_signature_reports(self, tmp_path, monkeypatch, capsys):
        """``data[pe_off:pe_off+4] == b"PE\\0\\0"`` can be TRUE with nothing after it.

        The signature slice check is satisfiable by a file that ends right
        there, and the machine read at ``pe_off + 4`` then needs two bytes the
        file does not have (measured: pe_off=0x80, file length 0x84).
        """
        pe_off = 0x80
        data = bytearray(pe_off + 4)
        data[0:2] = b"MZ"
        struct.pack_into("<I", data, 0x3C, pe_off)
        data[pe_off : pe_off + 4] = b"PE\0\0"
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(bytes(data))
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", "windows-arm64", str(path)])
        code = _verify.main()
        report = json.loads(capsys.readouterr().out)
        assert code == 1
        assert report["ok"] is False
        assert "truncated PE header" in report["error"], report

    @pytest.mark.parametrize("nbytes", [6, 10, 30, 50, 63], ids=lambda n: f"{n} bytes")
    def test_short_elf_files_report_instead_of_raising(self, tmp_path, monkeypatch, capsys, nbytes):
        # Magic + class/data present, then the header runs out before
        # e_machine (18) / e_shoff (0x28) / e_shentsize (0x3A) / e_shnum (0x3C).
        data = b"\x7fELF\x02\x01" + b"\x00" * (nbytes - 6)
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(data)
        for tag in ("linux-x86_64", "linux-x86_64t"):
            monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", tag, str(path)])
            code = _verify.main()
            report = json.loads(capsys.readouterr().out)
            assert code == 1, (tag, nbytes)
            assert report["ok"] is False
            assert report["format"] == "elf64"
            assert "too small to be an ELF64 container" in report["error"], (tag, report)

    @pytest.mark.parametrize(
        "data",
        [b"\x7fELF", b"\x7fELF\x02", b"\x7fELF\x02\x00"],
        ids=["magic only", "+class", "+class,LE=0"],
    )
    def test_elf_magic_stub_without_class_bytes_reports(self, tmp_path, monkeypatch, capsys, data):
        """A bare magic stub must not raise IndexError on ``data[4]``/``data[5]``.

        The old class/data comparison indexed the bytes directly, so a 4/5-byte
        file escaped as ``IndexError: index out of range`` before any guard
        could run; the slice comparison answers ``b""`` and fails cleanly.
        """
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(data)
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", "linux-x86_64", str(path)])
        code = _verify.main()
        report = json.loads(capsys.readouterr().out)
        assert code == 1
        assert report["ok"] is False
        assert "not a little-endian ELF64 file" in report["error"], report

    def test_elf_with_a_section_table_past_eof_reports(self, tmp_path, monkeypatch, capsys):
        """The realistic truncation: a partial copy of a LARGE artifact.

        Its 64-byte header is fully valid — the size guard above cannot fire —
        but ``e_shoff`` points at the section table of the ORIGINAL file, far
        beyond the truncated copy's end (measured with a 100 KB stand-in for a
        3.5 MB artifact whose table lives at 3.4 MB).
        """
        ehdr = bytearray(64)
        ehdr[0:4] = b"\x7fELF"
        ehdr[4], ehdr[5], ehdr[6] = 2, 1, 1
        struct.pack_into("<H", ehdr, 18, _verify.EM_X86_64)
        struct.pack_into("<Q", ehdr, 0x28, 3_400_000)  # e_shoff
        struct.pack_into("<H", ehdr, 0x3A, 64)  # e_shentsize
        struct.pack_into("<H", ehdr, 0x3C, 20)  # e_shnum
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(bytes(ehdr) + b"\x00" * 100_000)
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", "linux-x86_64", str(path)])
        code = _verify.main()
        report = json.loads(capsys.readouterr().out)
        assert code == 1
        assert report["ok"] is False
        assert "section header table out of range" in report["error"], report
        assert "truncated file" in report["error"], report

    def test_elf_with_corrupt_section_offsets_reports(self):
        """A header-plausible file whose section CONTENT walks past EOF.

        The section-header table itself is inside the file, so the range guard
        passes; only the walk hits the bad offset. The parser must still
        answer with a JSON failure (the documented contract), not a traceback.
        """
        ehdr = bytearray(64)
        ehdr[0:4] = b"\x7fELF"
        ehdr[4], ehdr[5], ehdr[6] = 2, 1, 1
        struct.pack_into("<H", ehdr, 18, _verify.EM_X86_64)
        struct.pack_into("<Q", ehdr, 0x28, 64)  # e_shoff: right after the header
        struct.pack_into("<H", ehdr, 0x3A, 64)  # e_shentsize
        struct.pack_into("<H", ehdr, 0x3C, 1)  # one section header
        sh = bytearray(64)
        struct.pack_into("<I", sh, 4, _verify.SHT_DYNAMIC)  # sh_type
        struct.pack_into("<Q", sh, 0x18, 1_000_000)  # sh_offset: far past EOF
        struct.pack_into("<Q", sh, 0x20, 16)  # sh_size
        struct.pack_into("<I", sh, 0x28, 0)  # sh_link
        result_ok, report = _verify.check_elf(bytes(ehdr) + bytes(sh), "linux-x86_64", "2.28")
        assert result_ok is False
        assert "malformed or truncated ELF64 container" in report["error"], report

    @pytest.mark.parametrize(
        ("sh_link", "d_val"),
        [(7, 4), (0, 10**12)],
        ids=["bogus sh_link -> IndexError", "bogus string offset -> ValueError"],
    )
    def test_elf_with_corrupt_link_and_string_offsets_reports(self, sh_link, d_val):
        """The safety net's OTHER two arms: IndexError and ValueError.

        ``test_elf_with_corrupt_section_offsets_reports`` drives the walk into
        ``struct.error`` (a section offset past EOF) — the only exception type
        that cell exercises. The net also catches the two a CORRUPT (not
        merely truncated) container raises, and mutation-checking proved those
        arms were otherwise unpinned: narrowing the net to
        ``except struct.error`` left every test green while these inputs
        crashed with a traceback. ``sh_link`` indexing past the section table
        raises IndexError from ``sections[sh_link]``; a DT_NEEDED string offset
        outside the file raises ValueError from the strtab scan.
        """
        ehdr = bytearray(64)
        ehdr[0:4] = b"\x7fELF"
        ehdr[4], ehdr[5], ehdr[6] = 2, 1, 1
        struct.pack_into("<H", ehdr, 18, _verify.EM_X86_64)
        struct.pack_into("<Q", ehdr, 0x28, 64)  # e_shoff: right after the header
        struct.pack_into("<H", ehdr, 0x3A, 64)  # e_shentsize
        struct.pack_into("<H", ehdr, 0x3C, 1)  # one section header
        sh = bytearray(64)
        struct.pack_into("<I", sh, 4, _verify.SHT_DYNAMIC)  # sh_type
        struct.pack_into("<Q", sh, 0x18, 0xC0)  # sh_offset: the entry below, inside the file
        struct.pack_into("<Q", sh, 0x20, 16)  # sh_size
        struct.pack_into("<I", sh, 0x28, sh_link)  # sh_link (bogus in the first cell)
        dyn = bytearray(16)
        struct.pack_into("<qQ", dyn, 0, _verify.DT_NEEDED, d_val)
        data = bytes(ehdr) + bytes(sh) + bytes(dyn)
        result_ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert result_ok is False
        assert "malformed or truncated ELF64 container" in report["error"], report

    @pytest.mark.parametrize("tag", ["linux-x86_64", "windows-arm64", "macos-universal2"])
    def test_valid_containers_are_unaffected_by_the_guards(self, tag):
        """The guards are pure additions: a well-formed container of any of the
        three formats still verifies exactly as before (a guard that
        over-reached and rejected VALID artifacts would be a worse bug than
        the traceback it replaced)."""
        if tag.startswith("linux"):
            ok, report = _verify.check_elf(_minimal_elf64(_verify.EM_X86_64), tag, "2.28")
        elif tag.startswith("windows"):
            ok, report = _verify.check_pe(_pe(ARM64 if "arm64" in tag else AMD64), tag)
        else:
            ok, report = _verify.check_macho(_fat([CPU_X86_64, CPU_ARM64], wide=True), tag)
        assert ok is True, report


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
            path = REPO_ROOT / "native" / "bin" / name / "mm_core.abi3.so"
            if not path.exists():
                pytest.skip(f"tracked prebuilt {path.name} for {tag} not present")
            ok, report = _verify.check_elf(path.read_bytes(), tag, "2.28")
            assert ok is True, report


class TestElfAbi3Promises:
    """The two HARD rules the linux CI gate delegates to this script.

    ``native.yml``'s "Verify the four linux containers" step exists because
    ``readelf -V`` only PRINTS: the assertions "no versioned ``libpython``
    DT_NEEDED" (the abi3 single-binary promise) and "max referenced GLIBC
    <= the 2.28 floor" are made here and nowhere else. Both used to be
    reachable only through the committed artifacts — which are clean, so
    every one of these rules could be deleted (or the whole DT_NEEDED /
    verneed walk disabled) with the suite still green. These synthetic
    negatives are what makes the rules mutation-detectable.
    """

    def test_the_section_and_dynamic_tags_are_the_gabi_values(self):
        """The four ELF constants are SPEC values, not the module's own opinion.

        Every synthetic fixture in this module builds its sections with
        ``_verify.SHT_DYNAMIC`` / ``_verify.SHT_GNU_VERNEED`` / ``_verify.DT_NEEDED``
        / ``_verify.DT_NULL`` — so changing a constant moves the fixture AND the
        parser together and no behavioural test can see it (measured:
        ``SHT_DYNAMIC = 6 -> 0`` and ``DT_NEEDED = 1 -> 2`` both survived the
        whole suite). On a REAL artifact the effect is a silent fail-open: the
        walk finds no ``.dynamic``, ``needed`` stays empty, the libpython ban has
        nothing to ban, and the abi3 single-binary promise stops being checked
        while every gate stays green. The companion test below closes the same
        hole from the artifact side.
        """
        assert _verify.SHT_DYNAMIC == 6, "SHT_DYNAMIC is ELF gABI 6"
        assert _verify.SHT_GNU_VERNEED == 0x6FFFFFFE, "SHT_GNU_VERNEED is the GNU extension 0x6FFFFFFE"
        assert _verify.DT_NEEDED == 1, "DT_NEEDED is ELF gABI 1"
        assert _verify.DT_NULL == 0, "DT_NULL is ELF gABI 0"

    def test_plain_libc_dependencies_pass_and_are_reported(self):
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6", "ld-linux-x86-64.so.2"], [])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is True, report
        # The walk really ran (an empty list would mean it never read .dynamic).
        assert report["needed"] == ["libc.so.6", "ld-linux-x86-64.so.2"]

    @pytest.mark.parametrize("libpython", ["libpython3.12.so.1.0", "libpython3.15t.so.1.0", "libpython3.so"])
    def test_any_libpython_dependency_is_rejected(self, libpython: str):
        """The ban is a PREFIX rule, not a version-shaped regex.

        An abi3 extension must not link libpython at all — versioned or not,
        GIL or free-threaded spelling. A `libpython3\\d+` style rule would
        miss the unversioned and the `t` names (the same blind spot the PE
        forwarder scan had).
        """
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6", libpython], [])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is False
        assert libpython in report["error_libpython"]
        assert "abi3 violation" in report["error_libpython"]

    def test_entries_past_dt_null_are_not_dependencies(self):
        """DT_NULL terminates .dynamic (ELF gABI) — the walk must stop there."""
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [], after_dt_null=["libpython3.12.so.1.0"])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is True, report
        assert report["needed"] == ["libc.so.6"]

    def test_glibc_at_the_floor_passes(self):
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [["GLIBC_2.2.5", "GLIBC_2.17", "GLIBC_2.28"]])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is True, report
        assert report["max_glibc"] == "GLIBC_2.28"
        assert report["symbol_versions"] == ["GLIBC_2.2.5", "GLIBC_2.17", "GLIBC_2.28"]

    def test_glibc_above_the_floor_fails(self):
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [["GLIBC_2.2.5", "GLIBC_2.34"]])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is False
        assert report["max_glibc"] == "GLIBC_2.34"
        assert "GLIBC_2.28" in report["error_glibc"]

    def test_the_floor_is_a_parameter_not_a_constant(self):
        """The same bytes pass at a raised floor — `--glibc-floor` is live."""
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [["GLIBC_2.34"]])
        assert _verify.check_elf(data, "linux-x86_64", "2.28")[0] is False
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.34")
        assert ok is True, report

    def test_the_version_ordering_is_numeric_not_lexicographic(self):
        """2.34 > 2.9 numerically; a string max would pick 2.9 and pass."""
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [["GLIBC_2.9", "GLIBC_2.34"]])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is False
        assert report["max_glibc"] == "GLIBC_2.34"
        assert report["symbol_versions"] == ["GLIBC_2.9", "GLIBC_2.34"]

    def test_non_glibc_symbol_versions_do_not_bound_the_floor(self):
        """libgcc_s' GCC_* and libstdc++'s GLIBCXX_* are not the glibc floor.

        They sort ABOVE GLIBC_2.28 numerically, so counting them would reject
        every real artifact — the filter is what keeps the gate meaningful.
        """
        data = _elf64_dynamic(
            _verify.EM_X86_64,
            ["libc.so.6", "libgcc_s.so.1"],
            [["GLIBC_2.2.5", "GLIBC_2.28"], ["GCC_4.2.0"], ["GLIBCXX_3.4.30"]],
        )
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is True, report
        assert report["max_glibc"] == "GLIBC_2.28"
        assert "GCC_4.2.0" in report["symbol_versions"]
        assert "GLIBCXX_3.4.30" in report["symbol_versions"]

    def test_every_verneed_entry_is_walked(self):
        """The vn_next chain must be followed, not just the first file.

        The offending GLIBC_2.34 lives in the SECOND Verneed entry: stopping
        after the first (or ignoring vn_next) would report a clean artifact.
        """
        data = _elf64_dynamic(_verify.EM_X86_64, ["libc.so.6", "libm.so.6"], [["GLIBC_2.2.5"], ["GLIBC_2.34"]])
        ok, report = _verify.check_elf(data, "linux-x86_64", "2.28")
        assert ok is False
        assert report["max_glibc"] == "GLIBC_2.34"

    def test_the_aarch64_tag_gets_the_same_two_rules(self):
        """The abi3t/base-tag stripping must not disable the ELF promises."""
        data = _elf64_dynamic(_verify.EM_AARCH64, ["libpython3.15t.so.1.0"], [["GLIBC_2.34"]])
        ok, report = _verify.check_elf(data, "linux-aarch64t", "2.28")
        assert ok is False
        assert "error_libpython" in report and "error_glibc" in report


class TestClosedTagTable:
    """The tag side is a CLOSED world: an unknown tag, or a tag used with a
    file of another format, must FAIL.

    Before this guard, ``check_elf`` computed ``expected = None`` for any tag
    that was not one of the two Linux ones and then skipped the architecture
    comparison entirely, and ``check_macho`` only checked universal2 slices
    when the tag happened to be ``macos-universal2``. An ELF file verified
    under ``windows-arm64`` (or a mistyped ``linux-x86``) therefore reported
    ``ok`` — a wrong tag in a CI step disabled the very check it was meant to
    run. The ``windows-*`` path was already fail-closed; ELF64 and Mach-O now
    are too.
    """

    @pytest.mark.parametrize(
        ("tag", "filename", "error_fragment"),
        [
            ("windows-arm64", "elf", "is not a elf64 tag"),
            ("windows-x86_64t", "elf", "is not a elf64 tag"),
            ("macos-universal2", "elf", "is not a elf64 tag"),
            ("linux-x86", "elf", "is not a elf64 tag"),  # typo
            ("linux-x86_64", "macho", "is not a macho tag"),
            ("windows-arm64", "macho", "is not a macho tag"),
            ("macos-universal", "macho", "is not a macho tag"),  # typo (no "2")
        ],
    )
    def test_cross_format_tags_fail(self, tag: str, filename: str, error_fragment: str):
        if filename == "elf":
            data = _minimal_elf64(_verify.EM_X86_64)
            ok, report = _verify.check_elf(data, tag, "2.28")
        else:
            data = _fat([CPU_X86_64, CPU_ARM64], wide=True)  # a VALID universal2
            ok, report = _verify.check_macho(data, tag)
        assert ok is False
        assert error_fragment in report["error"], report

    @pytest.mark.parametrize("tag", ["linux-x86_64", "linux-x86_64t", "linux-aarch64", "linux-aarch64t"])
    def test_every_linux_tag_keeps_its_own_machine(self, tag: str):
        machine = _verify.EM_AARCH64 if "aarch64" in tag else _verify.EM_X86_64
        ok, report = _verify.check_elf(_minimal_elf64(machine), tag, "2.28")
        assert ok is True, report

    def test_known_tag_list_is_reported_in_the_error(self):
        ok, report = _verify.check_elf(_minimal_elf64(_verify.EM_X86_64), "windows-rtx", "2.28")
        assert ok is False
        assert "linux-x86_64" in report["error"] and "linux-aarch64t" in report["error"]


# (tag, path inside native/bin/) for every artifact the publish job ships.
# main publishes all ten (5 abi3 + 5 abi3t), and dev carries them through the
# dev→main merge, so the skip below is the artifact-free-worktree path only
# (a fresh `git clone --filter` or a checkout before the first publish).
_SHIPPED_ARTIFACTS = [
    ("linux-x86_64", "linux-x86_64/mm_core.abi3.so"),
    ("linux-aarch64", "linux-aarch64/mm_core.abi3.so"),
    ("linux-x86_64t", "linux-x86_64t/mm_core.abi3t.so"),
    ("linux-aarch64t", "linux-aarch64t/mm_core.abi3t.so"),
    ("macos-universal2", "macos-universal2/mm_core.abi3.so"),
    ("macos-universal2t", "macos-universal2t/mm_core.abi3t.so"),
    ("windows-x86_64", "windows-x86_64/mm_core.pyd"),
    ("windows-x86_64t", "windows-x86_64t/mm_core.pyd"),
    ("windows-arm64", "windows-arm64/mm_core.pyd"),
    ("windows-arm64t", "windows-arm64t/mm_core.pyd"),
]


class TestRealArtifacts:
    """The committed prebuilt binaries against the verifier the CI gate runs.

    The forwarder case is the reason this exists: the abi3t binaries link
    ``python3t.dll``, which the old scan could not see at all.
    """

    @pytest.mark.parametrize(("tag", "relative"), _SHIPPED_ARTIFACTS, ids=[a[0] for a in _SHIPPED_ARTIFACTS])
    def test_shipped_artifact_passes_its_own_tag(self, tag, relative, monkeypatch, capsys):
        path = REPO_ROOT / "native" / "bin" / relative
        if not path.exists():
            pytest.skip(f"{relative} is not committed on this branch (published on main only)")
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", tag, str(path)])
        assert _verify.main() == 0, capsys.readouterr().out

    @pytest.mark.parametrize("tag", ["windows-x86_64", "windows-x86_64t", "windows-arm64", "windows-arm64t"])
    def test_shipped_windows_artifacts_report_their_forwarder(self, tag):
        relative = f"{tag}/mm_core.pyd"
        path = REPO_ROOT / "native" / "bin" / relative
        if not path.exists():
            pytest.skip(f"{relative} is not committed on this branch")
        ok, report = _verify.check_pe(path.read_bytes(), tag)
        assert ok is True, report
        expected = "python3t.dll" if tag.endswith("t") else "python3.dll"
        # Proves the scan is not blind to the abi3t spelling any more: the real
        # abi3t binaries import python3t.dll, which `python3\d*\.dll` missed.
        assert report["python_dll_imports"] == [expected], report["python_dll_imports"]
        assert report["allowed_forwarder"] == expected

    @pytest.mark.parametrize(
        ("tag", "relative"),
        [
            ("linux-x86_64", "linux-x86_64/mm_core.abi3.so"),
            ("linux-aarch64", "linux-aarch64/mm_core.abi3.so"),
            ("linux-x86_64t", "linux-x86_64t/mm_core.abi3t.so"),
            ("linux-aarch64t", "linux-aarch64t/mm_core.abi3t.so"),
        ],
    )
    def test_shipped_linux_artifacts_exercise_both_elf_walks(self, tag, relative):
        """On the SHIPPED bytes, both ELF walks must actually run.

        ``test_shipped_artifact_passes_its_own_tag`` only asks for exit 0, and a
        parser that silently reads nothing also returns exit 0 — the "the rule
        exists but cannot fire" family this module keeps hitting. The synthetic
        fixtures cannot cover it either (they build their sections with the
        module's OWN constants, so a wrong constant moves fixture and parser
        together — see ``test_the_section_and_dynamic_tags_are_the_gabi_values``).
        The shipped binaries are the only input whose section table the module
        does not write, so they are where the two constants get verified.

        ``max_glibc == GLIBC_2.28`` is the second half of the pin: the floor is
        exactly what the artifacts need, so the glibc rule is BINDING (a floor
        raised above the real requirement, or a walk that finds no symbol
        version at all, would both leave the rule vacuous).
        """
        path = REPO_ROOT / "native" / "bin" / relative
        if not path.exists():
            pytest.skip(f"{relative} is not committed on this branch")
        ok, report = _verify.check_elf(path.read_bytes(), tag, "2.28")
        assert ok is True, report
        assert report["needed"], "the DT_NEEDED walk read nothing — the libpython ban is vacuous"
        assert "libc.so.6" in report["needed"], report["needed"]
        assert not [n for n in report["needed"] if n.startswith("libpython")], report["needed"]
        assert report["symbol_versions"], "the verneed walk read nothing — the glibc floor is vacuous"
        assert report["max_glibc"] == "GLIBC_2.28", report

    def test_shipped_windows_artifact_fails_under_the_other_architecture(self):
        path = REPO_ROOT / "native" / "bin" / "windows-x86_64" / "mm_core.pyd"
        if not path.exists():
            pytest.skip("windows-x86_64/mm_core.pyd is not committed on this branch")
        ok, report = _verify.check_pe(path.read_bytes(), "windows-arm64")
        assert ok is False
        assert "machine" in report["error"]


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

    def test_a_dangling_glibc_floor_flag_returns_usage(self, tmp_path, monkeypatch, capsys):
        # `--glibc-floor` with no value used to escape as IndexError (the
        # missing-value branch indexed one past the end) while every OTHER
        # malformed invocation printed the banner and returned 2.
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_X86_64))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path), "--glibc-floor"])
        assert code == 2
        assert report is None  # the usage banner

    @pytest.mark.parametrize("flag", ["--glibc-floorXYZ=2.99", "--glibc-floors=2.99", "--glibc-floor-2.99"])
    def test_a_misspelled_glibc_floor_flag_is_not_swallowed(self, tmp_path, monkeypatch, capsys, flag):
        """A typo'd floor flag must be a usage error, never a silent floor change.

        The parser used ``a.startswith("--glibc-floor")``, so
        ``--glibc-floorXYZ=2.99`` was accepted as the floor itself and RAISED
        the gate's limit to 2.99 — a misspelling weakened the check instead of
        failing (the same fail-open direction as the ``t``-blind DLL scan).
        Only the two documented spellings are recognised now; anything else
        lands in the positional list and ends in the banner.
        """
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_X86_64))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path), flag])
        assert code == 2, report
        assert report is None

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

    def test_glibc_floor_reaches_the_check_in_both_spellings(self, tmp_path, monkeypatch, capsys):
        """The flag must change the VERDICT, not merely be accepted.

        The test above passes on an ELF with no symbol versions at all, so it
        cannot tell a live `--glibc-floor` from one whose value is dropped on
        the way to check_elf. Here the same file is over the default floor and
        exactly at the raised one.
        """
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_elf64_dynamic(_verify.EM_X86_64, ["libc.so.6"], [["GLIBC_2.34"]]))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path)])
        assert code == 1
        assert report["max_glibc"] == "GLIBC_2.34"
        for argv in (
            ["linux-x86_64", str(path), "--glibc-floor", "2.34"],
            ["linux-x86_64", str(path), "--glibc-floor=2.34"],
        ):
            code, report = self._run(monkeypatch, capsys, argv)
            assert code == 0, (argv, report)
            assert report["ok"] is True

    def test_a_libpython_dependency_fails_through_the_cli(self, tmp_path, monkeypatch, capsys):
        """The linux CI step runs the CLI, not check_elf — pin that path too."""
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_elf64_dynamic(_verify.EM_X86_64, ["libc.so.6", "libpython3.12.so.1.0"], []))
        code, report = self._run(monkeypatch, capsys, ["linux-x86_64", str(path)])
        assert code == 1
        assert report["ok"] is False
        assert "libpython3.12.so.1.0" in report["error_libpython"]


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


class TestFatSliceRangeGuards:
    """The fat-table range guards' two unpinned sub-conditions.

    ``offset < table_end or size < _MACHO64_HEADER_SIZE or offset + size >
    len(data)`` — the third arm (declared range past EOF) is exercised by
    ``test_intact_fat_table_without_the_whole_slice_fails``; the first two
    were mutation-survivors, and both are load-bearing:

    * dropping the 32-byte minimum lets a 4-byte "slice" at EOF pass the
      range check and then raise ``struct.error`` from the 8-byte slice-header
      read — a bare traceback instead of the JSON report (the contract the
      2026-12-02 truncation work exists for);
    * dropping the table-end floor lets a "slice" alias the fat table itself
      (a self-referential archive can then carry forged slice headers).
    """

    @staticmethod
    def _raw_fat(entries: list[tuple[int, int, int]], *, wide: bool) -> bytes:
        """A fat header with ARBITRARY (offset, size) per entry — no real slices."""
        out = bytearray(struct.pack(">II", 0xCAFEBABF if wide else 0xCAFEBABE, len(entries)))
        for cputype, offset, size in entries:
            if wide:
                out += struct.pack(">iiQQII", cputype, 0, offset, size, 2, 0)
            else:
                out += struct.pack(">iiIII", cputype, 0, offset, size, 2)
        return bytes(out)

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_a_slice_smaller_than_a_macho64_header_reports(self, wide):
        # One entry whose declared range is IN-bounds (file padded to 32 B)
        # but too small to carry the 64-bit Mach-O header the slice check
        # reads. Without the size guard the header read crosses EOF.
        data = self._raw_fat([(CPU_X86_64, 28, 4)], wide=wide)
        data = data.ljust(32, b"\x00")
        ok, report = _verify.check_macho(data, "macos-universal2")
        assert ok is False
        assert "out of range" in report["error"], report

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_a_slice_overlapping_the_fat_table_reports(self, wide):
        # offset 8 points INTO the fat header/arch table itself.
        stride = 32 if wide else 20
        table_end = 8 + stride
        data = self._raw_fat([(CPU_X86_64, 8, 64)], wide=wide).ljust(table_end + 64, b"\x00")
        ok, report = _verify.check_macho(data, "macos-universal2")
        assert ok is False
        assert "out of range" in report["error"], report

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_a_fat_table_reaching_into_the_last_8_bytes_reports(self, wide):
        """The table guard's bound is ``8 + nfat * stride``, to the byte.

        Dropping the 8 (mutation-measured SURVIVED) leaves a window in which a
        truncated copy whose arch table lost its last few bytes passes the guard
        and then dies in the entry read — and ``check_macho`` has no
        ``except struct.error`` (it is not a ``ValueError``, §17.1's MRO
        measurement), so the escape is a bare traceback instead of the JSON
        report. ``test_fat_table_beyond_the_file_reports`` truncates by more
        than 8 bytes and cannot see the difference.
        """
        stride = 32 if wide else 20
        full = self._raw_fat([(CPU_X86_64, 8 + stride, 64)], wide=wide)
        assert len(full) == 8 + stride
        data = full[:-4]  # the table's last 4 bytes are gone, the header is not
        ok, report = _verify.check_macho(data, "macos-universal2")
        assert ok is False
        # The TABLE guard's own diagnostic, not the per-slice range check's:
        # with the 8 dropped, the entry read still lands inside the file
        # (layout is 24/16 bytes, the guard window is 8) and the verdict is
        # still False via "fat slice 0 out of range" — same exit code, but the
        # job log then blames the slice instead of the truncated table. The two
        # causes are different faults and the report has to tell them apart.
        assert "fat arch table out of range" in report["error"], report

    @pytest.mark.parametrize("wide", [False, True], ids=["FAT_MAGIC", "FAT_MAGIC_64"])
    def test_the_floor_is_the_whole_table_including_its_own_header(self, wide):
        """The floor is ``8 + nfat * stride``, not ``nfat * stride``.

        ``table_end`` starts at 8 because the fat MAGIC + nfat words precede the
        arch entries; dropping that 8 (mutation-measured SURVIVED) leaves an
        8-byte window in which a slice may alias the last entry of the table it
        is declared in. The offset-8 fixture above cannot see the difference —
        both formulas reject it — so the discriminating offset is the last byte
        of the true table, where the two formulas disagree and the real slice
        header read would answer "does not match the declared architecture"
        instead of the range verdict this guard owns.
        """
        stride = 32 if wide else 20
        table_end = 8 + stride  # 8-byte header + one arch entry
        data = self._raw_fat([(CPU_X86_64, table_end - 4, 64)], wide=wide).ljust(table_end + 64, b"\x00")
        ok, report = _verify.check_macho(data, "macos-universal2")
        assert ok is False
        assert "out of range" in report["error"], report


class TestDelayImportDescriptorAttributes:
    def test_an_offset_based_delay_descriptor_is_refused(self):
        """Slot-13 descriptors must be RVA-based (``dlattrRva`` == 1).

        A legacy offset-based delay descriptor would have its name field
        misread as an RVA; the guard turns that into a JSON failure. The
        attribute word sits at the descriptor's start: raw section 0x200 +
        the slot-13 relative offset 0x100 of the ``_pe`` builder = 0x300.
        Mutation-measured: deleting the guard survived the suite (the fixture
        family only carried well-formed attr=1 descriptors).
        """
        data = bytearray(_pe(ARM64, [b"python3t.dll"], delay_dlls=(b"kernel32.dll",)))
        struct.pack_into("<I", data, 0x300, 0)  # dlattrRva -> offset-based
        ok, report = _verify.check_pe(bytes(data), "windows-arm64t")
        assert ok is False
        assert "RVA-based" in report["error"], report


class TestPathQualifiedImportNames:
    """An import recorded WITH a path is still an import.

    Windows resolves a DLL name that carries a path against that path
    (`C:\\Python312\\python312.dll`, `x64\\python3.dll`, and `/` separators
    work the same way), so a scan that only recognised a bare ``python3*.dll``
    token was blind to every path-qualified spelling — the same fail-open
    family as the ``t``-blind and the case-sensitive scans: the rule exists,
    but a build that violates it walks straight through.

    ``ntpath.basename`` is what makes the scan SEE those names; the FULL name
    is what the exact forwarder comparison uses, so a path-qualified lookalike
    can never SATISFY the requirement either (that is the direction the
    "unexpected Python DLL import(s)" branch reports).

    Mutation-measured: dropping ``ntpath.basename`` (i.e. matching the whole
    recorded string against the pattern) survived the entire suite — no
    fixture carried a path separator.
    """

    def test_a_path_qualified_versioned_python_dll_is_rejected(self):
        data = _pe(ARM64, [b"python3.dll", b"C:\\Python312\\python312.dll"])
        ok, report = _verify.check_pe(data, "windows-arm64")
        assert ok is False, report
        # The full recorded name is retained in the report (a path-qualified
        # lookalike must not be laundered into the bare forwarder).
        assert report["python_dll_imports"] == ["c:\\python312\\python312.dll", "python3.dll"]
        assert "python312.dll" in report["error_libpython"], report
        assert "must use python3.dll only" in report["error_libpython"]

    def test_a_path_qualified_forwarder_does_not_satisfy_the_rule(self):
        """`x64\\python3.dll` is not the stable-ABI forwarder Windows preloads."""
        data = _pe(ARM64, [b"x64\\python3.dll"])
        ok, report = _verify.check_pe(data, "windows-arm64")
        assert ok is False, report
        # seen by the scan (basename matched the pattern) AND reported in full
        assert report["python_dll_imports"] == ["x64\\python3.dll"]
        assert "must use python3.dll only" in report["error_libpython"], report
        # the recorded PATH is named in the diagnostic (escaped through the
        # list repr) rather than laundered into the bare forwarder
        assert "x64" in report["error_libpython"], report

    def test_the_basename_rule_handles_forward_separators_too(self):
        data = _pe(ARM64, [b"python3.dll", b"C:/Python312/python312.dll"])
        ok, report = _verify.check_pe(data, "windows-arm64")
        assert ok is False, report
        assert "python312.dll" in report["error_libpython"], report

    def test_a_path_qualified_other_flavour_forwarder_is_rejected(self):
        data = _pe(ARM64, [b"python3t.dll", b"..\\x86\\python3.dll"])
        ok, report = _verify.check_pe(data, "windows-arm64t")
        assert ok is False, report
        assert "python3.dll" in report["error_libpython"], report

    def test_a_path_qualified_non_python_dll_is_still_not_a_python_import(self):
        """The negative control: basename matching is not "anything at all".

        Without this, widening the scan to "any recorded name" would pass every
        positive case above while reporting kernel32 as a Python dependency.
        """
        data = _pe(ARM64, [b"python3.dll", b"C:\\Windows\\System32\\kernel32.dll"])
        ok, report = _verify.check_pe(data, "windows-arm64")
        assert ok is True, report
        assert report["python_dll_imports"] == ["python3.dll"]


class TestDelayImportTableStride:
    """Slot 13 entries are 32 bytes wide (``IMAGE_DELAYLOAD_DESCRIPTOR``).

    A 20-byte stride still decodes the FIRST descriptor correctly, so a
    fixture carrying at most one delay DLL cannot tell the two strides apart —
    and the versioned Python DLL hiding in the SECOND slot then walks through
    the gate. Two entries make the stride observable: with the wrong stride the
    second descriptor is misparsed and its ``dlattrRva`` word reads 0.

    Mutation-measured: ``stride 32 -> 20`` survived the whole suite (every
    existing fixture had zero or one delay DLL).
    """

    def test_a_versioned_python_dll_in_the_second_delay_slot_is_rejected(self):
        data = _pe(ARM64, [b"python3t.dll"], delay_dlls=(b"kernel32.dll", b"python312.dll"))
        ok, report = _verify.check_pe(data, "windows-arm64t")
        assert ok is False, report
        assert "python312.dll" in report["error_libpython"], report

    def test_two_delay_slots_are_walked_and_the_forwarder_found(self):
        """The positive control: the walk is not simply "fail on two entries"."""
        data = _pe(ARM64, [b"kernel32.dll"], delay_dlls=(b"python3t.dll", b"python3t.dll"))
        ok, report = _verify.check_pe(data, "windows-arm64t")
        assert ok is True, report
        assert report["python_dll_imports"] == ["python3t.dll"]

    def test_the_delay_stride_is_independent_of_the_import_stride(self):
        """Slot 1 is 20 bytes, slot 13 is 32 — the table drives both shapes.

        One versioned Python DLL per table: both must be seen, and the report
        names both (a single shared stride would misparse one of the two).
        """
        data = _pe(ARM64, [b"python312.dll"], delay_dlls=(b"python315t.dll", b"kernel32.dll"))
        ok, report = _verify.check_pe(data, "windows-arm64t")
        assert ok is False, report
        assert report["python_dll_imports"] == ["python312.dll", "python315t.dll"], report


def _short_optional_header_pe(machine: int = ARM64, optional_size: int = 96, sections: int = 0) -> bytes:
    """A PE whose declared optional header ends before the data directories.

    PE32+ keeps ``NumberOfRvaAndSizes`` at optional-header offset 108 and the
    directory table from 112 on, so a header shorter than that (a PE32-sized
    96-byte header, or a truncated copy) has no directory table at all.
    ``sections=0`` makes the section table end exactly where the optional
    header does — the file then carries NO byte at optional+108, which is what
    turns the length guard into the difference between the JSON report and a
    ``struct.error`` traceback (``struct.error`` is NOT a ``ValueError``, so the
    ``except ValueError`` in ``check_pe`` cannot catch it).
    """
    pe_off = 0x80
    optional = pe_off + 24
    section_table = optional + optional_size
    data = bytearray(section_table + sections * 40)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, pe_off)
    data[pe_off : pe_off + 4] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, pe_off + 4, machine, sections, 0, 0, 0, optional_size, 0x2002)
    struct.pack_into("<H", data, optional, 0x20B)  # PE32+ magic
    return bytes(data)


class TestOptionalHeaderShapeGuards:
    """The two guards that bound the data-directory table by the header itself.

    ``optional_size >= 112`` and ``112 + NumberOfRvaAndSizes * 8 <=
    optional_size`` are the only things keeping the directory reads inside the
    header the file actually declares. Mutation-measured: dropping EITHER one
    survived the whole suite, and each has a concrete failure mode —

    * the length arm: a header shorter than 112 with no sections leaves the
      ``NumberOfRvaAndSizes`` read past EOF, and ``struct.error`` escapes
      ``check_pe``'s ``except ValueError`` as a bare traceback — exactly the
      contract break the truncation work exists to prevent;
    * the count arm: an inflated ``NumberOfRvaAndSizes`` makes the two
      directory slots resolve INSIDE the (all-zero) tail of the optional
      header, so both look empty, the scan finds no Python import at all and —
      because the machine and the import table still look fine — the verdict
      is a silent PASS. That is a fail-open, not a diagnostic regression.
    """

    def test_an_optional_header_shorter_than_the_directory_table_reports(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "mm_core.pyd"
        path.write_bytes(_short_optional_header_pe())
        monkeypatch.setattr(sys, "argv", ["verify_native_binary.py", "windows-arm64", str(path)])
        code = _verify.main()
        report = json.loads(capsys.readouterr().out)  # a traceback leaves this unparsable
        assert code == 1
        assert report["ok"] is False
        assert "truncated PE optional header or section table" in report["error"], report

    def test_a_directory_count_beyond_the_optional_header_is_refused(self):
        data = bytearray(_pe(ARM64, [b"python3t.dll"]))
        struct.pack_into("<I", data, 0x80 + 24 + 108, 0xFFFFFFFF)  # NumberOfRvaAndSizes
        ok, report = _verify.check_pe(bytes(data), "windows-arm64t")
        assert ok is False, report
        assert "PE data directories exceed the optional header" in report["error"], report

    def test_a_pe32_optional_header_is_refused(self):
        """A 32-bit header puts the directories at 96, not 112.

        The machine check above already demands AMD64/ARM64 (both PE32+ in
        practice), so this is the explicit form of that expectation: reading a
        PE32 header at PE32+ offsets silently resolves the wrong slots.
        """
        data = bytearray(_pe(ARM64, [b"python3.dll"]))
        struct.pack_into("<H", data, 0x80 + 24, 0x10B)  # Magic -> PE32
        ok, report = _verify.check_pe(bytes(data), "windows-arm64")
        assert ok is False, report
        assert "PE32+" in report["error"], report

    def test_an_unterminated_dll_name_reports_instead_of_reading_on(self):
        """The name scan is bounded by the NUL the file must carry.

        ``data.find(b"\\0", name_off, limit)`` answers -1 when the section runs
        out first; without the guard the slice becomes ``data[name_off:-1]`` —
        a read that runs to the END OF THE FILE instead of stopping at the
        section, i.e. a containment slip that turns the import scan into
        "whatever bytes happen to follow".
        """
        data = bytearray(_pe(ARM64, [b"python3.dll"]))
        data[0x40B:] = b"X" * (len(data) - 0x40B)  # wipe every terminator after the name
        ok, report = _verify.check_pe(bytes(data), "windows-arm64")
        assert ok is False, report
        assert "unterminated DLL name" in report.get("error", ""), report


class TestDirectoryCountBoundsTheSlots:
    """``NumberOfRvaAndSizes`` decides which directory slots EXIST.

    The scan walks slots 1 (import table) and 13 (delay imports), and skips a
    slot whose index is not below ``NumberOfRvaAndSizes``. Mutation-measured:
    relaxing that to ``index > directory_count`` survived the whole suite. It is
    a fail-open, not a diagnostic slip — the byte string one slot past the
    declared table is still inside the optional header, so it resolves as a
    directory, gets walked, and can hand the scan a Python DLL name the file
    never declared. A PE that declares only slot 0 then passes a gate whose
    entire subject is slot 1.
    """

    def test_a_slot_beyond_the_declared_directory_count_is_not_walked(self):
        data = bytearray(_pe(ARM64, [b"python3.dll"]))
        # Declare ONE directory (slot 0 = exports). Slot 1 still carries the
        # real descriptor RVA/size in the header bytes, which is exactly what
        # the relaxed comparison would walk.
        struct.pack_into("<I", data, 0x80 + 24 + 108, 1)  # NumberOfRvaAndSizes
        ok, report = _verify.check_pe(bytes(data), "windows-arm64")
        assert ok is False, report
        assert "missing stable-ABI Python DLL import" in report["error_libpython"], report
        assert report["python_dll_imports"] == [], report

    def test_declaring_the_slot_is_what_makes_the_same_bytes_visible(self):
        """The control: the identical file with 16 directories passes.

        Without this the test above could only be failing for an unrelated
        reason — the single changed word is ``NumberOfRvaAndSizes``.
        """
        data = bytearray(_pe(ARM64, [b"python3.dll"]))
        ok, report = _verify.check_pe(bytes(data), "windows-arm64")
        assert ok is True, report
        assert report["python_dll_imports"] == ["python3.dll"], report


class TestCommandLineEntryPoint:
    """CI runs the verifier as a PROCESS — that tail is the gate itself.

    Every other test in this module imports the script and calls ``main()``
    with a monkeypatched ``sys.argv`` (fast, and enough for the parsers). The
    cost is that ``if __name__ == "__main__": sys.exit(main())`` is executed by
    nothing: measured, ``if __name__ == ""`` survived the entire suite, and it
    turns ALL SIX ``verify_native_binary.py`` steps of native.yml — the whole
    ten-artifact container gate, on every platform — into silent exit-0 no-ops
    while the suite stays green. Same family as the "rule exists but cannot
    fire" holes this module already pins.
    """

    @staticmethod
    def _run(argv: list[str]) -> tuple[int, str]:
        proc = subprocess.run([sys.executable, str(_SCRIPT), *argv], capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout + proc.stderr

    def test_a_valid_artifact_exits_zero_and_prints_the_report(self, tmp_path):
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_X86_64))
        code, output = self._run(["linux-x86_64", str(path)])
        assert code == 0, output
        report = json.loads(output)
        assert report["ok"] is True
        assert report["tag"] == "linux-x86_64"
        assert report["size_bytes"] == path.stat().st_size

    def test_an_invalid_artifact_exits_nonzero_through_the_process(self, tmp_path):
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_AARCH64))  # wrong e_machine
        code, output = self._run(["linux-x86_64", str(path)])
        assert code == 1, output
        assert json.loads(output)["ok"] is False

    def test_a_usage_error_exits_two_through_the_process(self, tmp_path):
        path = tmp_path / "mm_core.abi3.so"
        path.write_bytes(_minimal_elf64(_verify.EM_X86_64))
        code, output = self._run(["linux-x86_64", str(path), "--glibc-floor"])
        assert code == 2, output
        assert "Usage" in output
