#!/usr/bin/env python3
"""Verify a built mm_core extension binary.

Pure-stdlib container parsing (no readelf/objdump on minimal hosts or CI):

* ELF64 (linux-x86_64 / linux-aarch64): e_machine must match the tag, every
  DT_NEEDED entry is printed (a versioned ``libpython3.*`` dependency is a
  HARD FAIL — abi3 + extension-module must not link libpython), and the
  maximum required GLIBC symbol version must be <= the floor (2.28 for the
  shipped zigbuild artifacts — wider coverage than the legacy C prebuilds'
  glibc >= 2.34).
* Mach-O / fat Mach-O (macos-universal2): both x86_64 and arm64 slices must
  be present. Fat headers are parsed in BOTH layouts — ``FAT_MAGIC``
  (20-byte ``fat_arch`` entries) and ``FAT_MAGIC_64`` (32-byte
  ``fat_arch_64`` entries).
* PE (windows-x86_64 / windows-arm64): the machine must match the tag's
  architecture (x86_64 -> AMD64 0x8664, arm64 -> ARM64 0xAA64); the ONLY
  python import allowed is the flavour's stable-ABI forwarder — ``python3.dll``
  for the abi3 tags, ``python3t.dll`` for the ``<tag>t`` abi3t tags (PEP 803:
  CPython's ``dynload_win.c`` preloads exactly those two names). A versioned
  reference (``python312.dll`` / ``python315t.dll``) is a hard fail.

The five ``<tag>t`` abi3t variants (linux-x86_64t /
linux-aarch64t / macos-universal2t / windows-x86_64t / windows-arm64t — the
PEP 803 free-threaded stable ABI) go through the SAME container checks: the
trailing ``t`` is stripped for the architecture expectations (PEP 803 changes
the ABI, not the file format — the checks are tag-orthogonal).

The tag side is a CLOSED world: the tag must name a known platform tag in the
format of the file it is used with. Anything else (a typo such as ``linux-x86``,
an ELF verified under ``windows-arm64``, a Mach-O file under ``linux-x86_64``)
fails. Previously those combinations skipped every architecture expectation and
reported ``ok``, so a mistyped tag silently disabled the check it was meant to
enforce. The ``windows-*`` case was already fail-closed; ELF64 and Mach-O are
now the same.

Truncated and corrupt containers fail the SAME way — with the JSON report, not
a traceback. A short file (a failed copy, a 0-byte artifact) cannot carry the
fixed header of its claimed format, so every path length-checks the header
before any struct read (the Mach-O magic guard came first, 2026-12-02; PE and
ELF64 had the same hole, plus the deeper ones: a PE ending exactly at its
signature, a fat header whose arch table outlives the file, and a large ELF
whose section-header table points past EOF). The verdict direction never
changed — an escape was already exit 1 — but the report contract below is.

Usage: verify_native_binary.py <tag> <file> [--glibc-floor 2.28]
Exit code 0 = all checks passed; the JSON report is printed either way.
"""

from __future__ import annotations

import json
import re
import struct
import sys

EM_X86_64 = 62
EM_AARCH64 = 183
SHT_DYNAMIC = 6
SHT_GNU_VERNEED = 0x6FFFFFFE
DT_NEEDED = 1
DT_NULL = 0
# The reads a container check performs before it trusts the file's own
# structure. A file shorter than this cannot even carry the fixed header of
# its claimed format, so the length is checked BEFORE any struct read: a
# truncated artifact (a failed copy, a 0-byte download) must reach the JSON
# report, not escape as `struct.error` from a header field read.
_ELF64_EHDR_SIZE = 64  # sizeof(Elf64_Ehdr) — the verifier reads up to e_shnum
_PE_DOS_HEADER_SIZE = 0x40  # the e_lfanew field lives at 0x3C..0x40
_MACHO_MAGIC_SIZE = 8  # magic + nfat (the guard the 2026-12-02 fix introduced)
MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
CPU_TYPE_X86_64 = 0x01000007
CPU_TYPE_ARM64 = 0x0100000C
IMAGE_FILE_MACHINE_AMD64 = 0x8664
IMAGE_FILE_MACHINE_ARM64 = 0xAA64
# PE machine expected for each Windows tag family (the trailing abi3t ``t`` is
# stripped before the lookup — flavour is orthogonal to the file format).
_PE_MACHINE_BY_TAG = {
    "windows-x86_64": IMAGE_FILE_MACHINE_AMD64,
    "windows-arm64": IMAGE_FILE_MACHINE_ARM64,
}
# Base tag -> container format it must be. This table is the verifier's CLOSED
# world: a tag that is absent from it (a typo, or a tag nobody taught this
# script) is a hard failure. It used to be open — an ELF file verified under
# ``windows-arm64`` merely skipped the architecture expectation and PASSED, so
# a mistyped tag in a CI step disabled the check it was meant to run.
_FORMAT_BY_BASE_TAG = {
    "linux-x86_64": "elf64",
    "linux-aarch64": "elf64",
    "macos-universal2": "macho",
    "windows-x86_64": "pe",
    "windows-arm64": "pe",
}


def _base_tag(tag: str) -> str:
    """Strip the abi3t ``t`` suffix.

    ``linux-x86_64t`` and ``linux-x86_64`` share every container-level
    expectation (same ELF class, same e_machine, same glibc floor) — the t
    suffix selects the PEP 803 ABI flavour, not the file format.
    """
    return tag[:-1] if tag.endswith("t") else tag


def _format_mismatch(tag: str, expected: str) -> str | None:
    """Error text when ``tag`` does not name an ``expected``-format artifact.

    None when it does. Unknown tags fail here as well: the trailing ``t`` is
    the only tolerated variation, and only on a base tag this script knows.
    """
    base = _base_tag(tag)
    if _FORMAT_BY_BASE_TAG.get(base) == expected:
        return None
    known = sorted(t + suffix for t, fmt in _FORMAT_BY_BASE_TAG.items() if fmt == expected for suffix in ("", "t"))
    return f"{tag} is not a {expected} tag (expected one of: {', '.join(known)})"


def _glibc_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def check_elf(data: bytes, tag: str, glibc_floor: str) -> tuple[bool, dict]:
    report: dict[str, object] = {"format": "elf64"}
    ok = True
    mismatch = _format_mismatch(tag, "elf64")
    if mismatch is not None:
        return False, {"format": "elf64", "error": mismatch}
    # NOTE the slice reads: `data[4]`/`data[5]` on a 4/5-byte file raise
    # IndexError (a bare "\x7fELF" stub is exactly that), while the slice form
    # answers b"" and fails the comparison — the length guard below then names
    # the truncation for every file that DOES carry the class/data bytes.
    if data[:4] != b"\x7fELF" or data[4:6] != b"\x02\x01":
        return False, {"format": "elf64", "error": "not a little-endian ELF64 file"}
    # A truncated file (a failed copy, a 0-byte artifact) must reach the JSON
    # report, not escape as `struct.error` from the e_machine / e_shoff /
    # e_shnum reads — the Mach-O path got this guard first (2026-12-02); the
    # ELF64 header is 64 bytes and every field this parser reads sits inside
    # it, so anything shorter is not a parsable ELF64 regardless of its magic.
    if len(data) < _ELF64_EHDR_SIZE:
        return False, {
            "format": "elf64",
            "error": f"file is too small to be an ELF64 container ({len(data)} bytes)",
        }
    e_machine = struct.unpack_from("<H", data, 18)[0]
    base = _base_tag(tag)
    expected = EM_X86_64 if base == "linux-x86_64" else EM_AARCH64
    report["e_machine"] = e_machine
    if e_machine != expected:
        report["error"] = f"e_machine {e_machine} != expected {expected} for {tag}"
        ok = False
    e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
    e_shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    e_shnum = struct.unpack_from("<H", data, 0x3C)[0]
    # The section-header walk reads up to `off + 0x2C + 4` bytes per entry
    # (sh_link, the last field the parser touches), so the END of the last
    # entry must be inside the file. A partially-copied large artifact (a
    # 3.5 MB .so interrupted at 100 KB) has a perfectly valid 64-byte header
    # pointing at a section table far beyond EOF — the header-size guard above
    # cannot catch that, and the unpack would die as a bare traceback.
    if e_shnum and e_shoff + (e_shnum - 1) * e_shentsize + 0x30 > len(data):
        return False, {
            **report,
            "error": (
                "section header table out of range (truncated file?): "
                f"e_shoff={e_shoff}, e_shnum={e_shnum}, e_shentsize={e_shentsize}, size={len(data)}"
            ),
        }
    sections: list[tuple[int, int, int, int]] = []
    try:
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            sh_type = struct.unpack_from("<I", data, off + 4)[0]
            sh_offset = struct.unpack_from("<Q", data, off + 0x18)[0]
            sh_size = struct.unpack_from("<Q", data, off + 0x20)[0]
            sh_link = struct.unpack_from("<I", data, off + 0x28)[0]
            sections.append((sh_type, sh_offset, sh_size, sh_link))

        def cstr(strtab_off: int, str_off: int) -> str:
            end = data.index(b"\0", strtab_off + str_off)
            return data[strtab_off + str_off : end].decode("ascii", "replace")

        needed: list[str] = []
        glibc_versions: list[str] = []
        for sh_type, sh_offset, sh_size, sh_link in sections:
            if sh_type == SHT_DYNAMIC:
                strtab_off = sections[sh_link][1]
                for pos in range(sh_offset, sh_offset + sh_size, 16):
                    d_tag, d_val = struct.unpack_from("<qQ", data, pos)
                    if d_tag == DT_NULL:
                        break
                    if d_tag == DT_NEEDED:
                        needed.append(cstr(strtab_off, d_val))
            elif sh_type == SHT_GNU_VERNEED:
                strtab_off = sections[sh_link][1]
                pos = sh_offset
                while pos < sh_offset + sh_size:
                    _vn_version, vn_cnt, _vn_file, vn_aux, vn_next = struct.unpack_from("<HHIII", data, pos)
                    aptr = pos + vn_aux
                    for _ in range(vn_cnt):
                        _vna_hash, _vna_flags, _vna_other, vna_name, vna_next = struct.unpack_from("<IHHII", data, aptr)
                        glibc_versions.append(cstr(strtab_off, vna_name))
                        if vna_next == 0:
                            break
                        aptr += vna_next
                    if vn_next == 0:
                        break
                    pos += vn_next
    except (struct.error, ValueError, IndexError) as exc:
        # The walk is driven by the file's OWN offsets (sh_offset / sh_size /
        # vn_next / the string table), so a structurally corrupt-but-
        # header-plausible file can still point a read past EOF. The verdict
        # direction is unchanged — an escape was already exit 1 — but the
        # documented contract ("the JSON report is printed either way") is
        # honoured and the reason stays machine-readable in the CI log.
        return False, {**report, "error": f"malformed or truncated ELF64 container: {exc!r}"}
    report["needed"] = needed
    bad = [n for n in needed if n.startswith("libpython")]
    if bad:
        report["error_libpython"] = f"links libpython (abi3 violation): {bad}"
        ok = False
    if glibc_versions:
        # Only GLIBC_* symbol versions bound the runtime floor; the same
        # section also carries e.g. GCC_4.2.0 (libgcc_s) and GLIBCXX_*
        # references, which are irrelevant to the glibc requirement.
        glibc_only = [v for v in glibc_versions if v.startswith("GLIBC_")]
        report["symbol_versions"] = sorted(set(glibc_versions), key=_glibc_key)
        if glibc_only:
            maxv = max(glibc_only, key=_glibc_key)
            report["max_glibc"] = maxv
            if _glibc_key(maxv) > _glibc_key(glibc_floor):
                report["error_glibc"] = f"requires {maxv} > floor GLIBC_{glibc_floor}"
                ok = False
    return ok, report


def check_macho(data: bytes, tag: str) -> tuple[bool, dict]:
    mismatch = _format_mismatch(tag, "macho")
    if mismatch is not None:
        return False, {"format": "macho", "error": mismatch}
    # A truncated file (a failed copy, a 0-byte artifact) must reach the JSON
    # report, not escape as `struct.error` from the magic read: under a tag
    # whose format IS Mach-O the mismatch guard above cannot catch it, so
    # `verify_native_binary.py macos-universal2 <empty file>` used to print a
    # traceback instead of a reason.
    if len(data) < _MACHO_MAGIC_SIZE:
        return False, {
            "format": "macho",
            "error": f"file is too small to be a Mach-O container ({len(data)} bytes)",
        }
    magic = struct.unpack_from(">I", data, 0)[0]
    archs: list[int] = []
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = struct.unpack_from(">I", data, 4)[0]
        # The arch table stride depends on the HEADER VARIANT, not just on an
        # arch count: `struct fat_arch` is 20 bytes (cputype:i32,
        # cpusubtype:i32, offset:u32, size:u32, align:u32 — mach-o/fat.h),
        # while `struct fat_arch_64` widens offset/size to u64 and adds
        # `reserved:u32`, i.e. 32 bytes. Reading a 64-bit fat file with the
        # 20-byte stride misparses every entry after the first (the second
        # slice decodes out of `offset`) and a valid universal2 binary is then
        # rejected as "missing arm64" — the reason this branch is stride-aware.
        stride = 32 if magic == FAT_MAGIC_64 else 20
        # A fat header that CLAIMS more slices than the file carries (a
        # truncated copy: magic + nfat survived, the arch table did not) must
        # report instead of raising — the 8-byte magic guard above only covers
        # the header itself, not the table it points at.
        if 8 + nfat * stride > len(data):
            return False, {
                "format": "macho",
                "error": (
                    f"fat arch table out of range (truncated file?): needs {8 + nfat * stride} "
                    f"bytes for {nfat} slices, file is {len(data)}"
                ),
            }
        for i in range(nfat):
            cputype = struct.unpack_from(">i", data, 8 + i * stride)[0]
            archs.append(cputype)
    elif magic in (MH_MAGIC_64, MH_CIGAM_64):
        archs.append(struct.unpack_from("<i", data, 4)[0])
    else:
        return False, {"format": "macho", "error": f"unknown magic {magic:#x}"}
    report: dict[str, object] = {"format": "macho", "archs": [f"{a:#x}" for a in archs]}
    ok = True
    if _base_tag(tag) == "macos-universal2":
        missing = [n for n, t in (("x86_64", CPU_TYPE_X86_64), ("arm64", CPU_TYPE_ARM64)) if t not in archs]
        if missing:
            report["error"] = f"universal2 missing slices: {missing}"
            ok = False
    return ok, report


def check_pe(data: bytes, tag: str) -> tuple[bool, dict]:
    if data[:2] != b"MZ":
        return False, {"format": "pe", "error": "not a PE file"}
    # A truncated file must reach the JSON report, not escape as
    # `struct.error` from the e_lfanew read at 0x3C — the same class the
    # Mach-O path fixed first (2026-12-02): a 0-byte artifact or a failed
    # copy that kept only the "MZ" stub still says "MZ" to the dispatch in
    # main() and used to die with a bare traceback.
    if len(data) < _PE_DOS_HEADER_SIZE:
        return False, {
            "format": "pe",
            "error": f"file is too small to be a PE container ({len(data)} bytes)",
        }
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off : pe_off + 4] != b"PE\0\0":
        return False, {"format": "pe", "error": "bad PE signature"}
    # The machine field sits at pe_off+4..pe_off+6: a file that ends exactly
    # at the signature passes the signature slice check and then dies reading
    # the machine (measured: pe_off=0x80, file length 0x84).
    if len(data) < pe_off + 6:
        return False, {
            "format": "pe",
            "error": f"truncated PE header (machine field out of range: file is {len(data)}, needs {pe_off + 6})",
        }
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    report: dict[str, object] = {"format": "pe", "machine": f"{machine:#x}"}
    base = _base_tag(tag)
    expected = _PE_MACHINE_BY_TAG.get(base)
    if expected is None:
        report["error"] = f"no known PE machine expectation for tag {tag}"
        ok = False
    else:
        report["expected_machine"] = f"{expected:#x}"
        ok = machine == expected
        if not ok:
            report["error"] = f"machine {machine:#x} != expected {expected:#x} for {tag}"
    # The Windows stable-ABI forwarder is FLAVOUR-dependent: an abi3 extension
    # links `python3.dll`, an abi3t extension (PEP 803) links `python3t.dll` —
    # CPython's dynload_win.c preloads exactly those two (`_Py_CheckPython3` /
    # `_Py_CheckPython3t`) and the versioned names are the ones a broken build
    # leaks. The scan therefore has to SEE both spellings and their versioned
    # forms (`python312.dll`, `python315t.dll`, ...): the previous
    # `python3\d*\.dll` pattern matched no `t` name at all, so every abi3t
    # artifact reported an EMPTY import list and the rule silently never ran
    # (measured on the shipped windows-x86_64t/mm_core.pyd, 2026-11-30).
    allowed = "python3t.dll" if tag.endswith("t") else "python3.dll"
    # CASE-INSENSITIVE match with a normalised hit: PE import names resolve
    # case-insensitively on Windows, so `Python312.dll` is exactly the
    # versioned reference this rule exists to reject — a case-sensitive scan
    # would simply not see it (fail-open, the same failure class as the `t`
    # blind spot above), while `PYTHON3.DLL` is the plain forwarder and must
    # pass. Measured on both shipped Windows artifacts: the case-insensitive
    # scan yields the same single lowercase hit, so nothing real changes
    # verdict.
    pydlls = sorted({m.group(0).decode().lower() for m in re.finditer(rb"python3[a-z0-9_]*\.dll", data, re.IGNORECASE)})
    report["python_dll_imports"] = pydlls
    report["allowed_forwarder"] = allowed
    bad = [d for d in pydlls if d != allowed]
    if bad:
        report["error_libpython"] = (
            f"versioned python DLL reference(s): {bad} (the "
            f"{'abi3t' if allowed == 'python3t.dll' else 'abi3'} stable ABI must use {allowed} only)"
        )
        ok = False
    return ok, report


def main() -> int:
    argv = sys.argv[1:]
    floor = "2.28"
    pos: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        # EXACT flag spelling (not a prefix match): `--glibc-floorXYZ=2.99`
        # used to be swallowed as if it were --glibc-floor and silently RAISED
        # the floor the gate enforces. An unrecognised flag now falls through
        # to the positional list and ends in the usage error, i.e. fail-closed.
        if a == "--glibc-floor" or a.startswith("--glibc-floor="):
            if "=" in a:
                floor = a.split("=", 1)[1]
            else:
                i += 1
                # A dangling value-taking flag is a USAGE error, not a crash:
                # every other malformed invocation prints the banner and
                # returns 2, and an IndexError traceback here would hide that
                # path behind a traceback instead.
                if i >= len(argv):
                    print(__doc__)
                    return 2
                floor = argv[i]
        else:
            pos.append(a)
        i += 1
    if len(pos) != 2:
        print(__doc__)
        return 2
    tag, path = pos
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] == b"\x7fELF":
        ok, report = check_elf(data, tag, floor)
    elif data[:2] == b"MZ":
        ok, report = check_pe(data, tag)
    else:
        ok, report = check_macho(data, tag)
    report.update({"tag": tag, "path": path, "size_bytes": len(data), "ok": ok})
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
