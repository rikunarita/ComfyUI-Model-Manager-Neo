"""Rust <-> TypeScript tensor-tree cross-check helper (scripts/bench/front/render-bench.mjs).

Reads a JSON list of ``[name, dtype, shape]`` triples, writes them as a real
safetensors container (through the repository's own byte-exact test writer),
asks the built native core for its display tree and prints the payload as JSON
on stdout for the Node harness to compare against `buildTensorTreePayload`.

Deliberately dependency-free (stdlib + the built `mm_core`): it must run on any
machine that has a native binary, and it must NOT need the ComfyUI stubs - the
tree encoder only ever sees a file.

  python3 scripts/bench/front/cross_check.py --names names.json \
      --repo <repo root> --fixture /tmp/tree.safetensors

Prints either ``{"tree": {...}}`` or ``{"skipped": "<reason>"}`` (the harness
treats a skip as "not run", never as a failure).
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import sysconfig
from pathlib import Path

# Interpreter floors, mirrored from py/native.py (the loader owns the
# contract; these constants exist so the duplicate below states it verbatim).
MIN_GIL_VERSION = (3, 12)
MIN_FT_VERSION = (3, 15)


def _platform_tag() -> str | None:
    """The `native/bin/<tag>` directory of this machine.

    Mirrors ``py/native.py``'s ``platform_tag()`` — the base tag AND the
    interpreter-flavour routing — for EVERY platform the project ships,
    including Windows ARM64 (``windows-arm64``). The map is held in lockstep
    with the loader by ``tests/test_native_loader.py::
    test_cross_check_platform_tag_agrees_with_the_loader``: a platform missing
    here (or a flavour routed differently) makes the helper answer "no native
    binary" and SKIP instead of failing. (The cross-check step itself runs in
    the ubuntu GIL integration cell — ``if: matrix.tag == 'linux-x86_64'`` —
    so the non-Linux rows are map-completeness, not a cell that executes
    today.)

    The flavour half is NOT decorative: a free-threaded CPython cannot load
    the plain abi3 binaries, so routing it to the GIL ``<tag>`` directory made
    this helper's ``import mm_core`` fail and every tensor-tree pin degrade to
    a skip on the 3.15t cells (measured red: native runs #566 and #569).
    ``<tag>t`` + the 3.15 abi3t floor are the loader's PEP 803 contract.

    On Windows the tag follows the INTERPRETER's architecture, not
    ``platform.machine()``: CPython resolves that to the CPU's native
    architecture, so an x64 interpreter emulated on ARM64 Windows reports
    ``ARM64`` while only the x64 artifact can be imported. Deliberately
    dependency-free (this script must run without the ComfyUI stubs), so the
    signal is ``sysconfig.get_platform()`` (``win-amd64`` / ``win-arm64`` /
    ``win32``) rather than ``py.native``'s ``PROCESSOR_ARCHITECTURE`` first
    choice — both describe the process, and this one needs no environment.
    """
    system = platform.system()
    machine = platform.machine().lower()
    base: str | None = None
    if system == "Linux":
        if machine in ("x86_64", "amd64"):
            base = "linux-x86_64"
        elif machine in ("aarch64", "arm64"):
            base = "linux-aarch64"
    elif system == "Windows":
        build = sysconfig.get_platform().lower()
        if build == "win-amd64":
            base = "windows-x86_64"
        elif build == "win-arm64":
            base = "windows-arm64"
    elif system == "Darwin" and machine in ("x86_64", "arm64"):
        base = "macos-universal2"
    if base is None:
        return None
    # Flavour routing, identical to py/native.py::platform_tag(): a
    # free-threaded build loads ONLY the abi3t artifacts (<tag>t, CPython
    # 3.15+); a GIL build loads the abi3 ones (<tag>, CPython 3.12+).
    free_threaded = sysconfig.get_config_var("Py_GIL_DISABLED") == 1 or "t" in getattr(sys, "abiflags", "")
    if free_threaded:
        return base + "t" if sys.version_info[:2] >= MIN_FT_VERSION else None
    if sys.version_info[:2] < MIN_GIL_VERSION:
        return None
    return base


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--names", required=True, help="JSON list of [name, dtype, shape]")
    parser.add_argument("--repo", required=True, help="repository root")
    parser.add_argument("--fixture", required=True, help="where to write the safetensors fixture")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    tag = _platform_tag()
    bin_dir = repo / "native" / "bin" / (tag or "")
    if tag is None or not bin_dir.is_dir() or not any(bin_dir.iterdir()):
        print(json.dumps({"skipped": f"no native binary for {tag} ({bin_dir})"}))
        return 0
    sys.path.insert(0, str(bin_dir))
    sys.path.insert(0, str(repo / "tests"))
    try:
        import mm_core
    except Exception as exc:  # a stale/foreign binary must not fail the bench
        print(json.dumps({"skipped": f"mm_core import failed: {exc}"}))
        return 0
    if not hasattr(mm_core, "safetensors_tensor_tree"):
        print(json.dumps({"skipped": f"mm_core api_version {mm_core.api_version()} has no tensor tree"}))
        return 0

    try:
        from harness import write_safetensors
    except Exception as exc:
        print(json.dumps({"skipped": f"tests/harness unavailable: {exc}"}))
        return 0

    spec = json.loads(Path(args.names).read_text(encoding="utf-8"))
    tensors: dict[str, tuple[str, list[int], bytes]] = {}
    for name, dtype, shape in spec:
        elements = 1
        for dim in shape:
            elements *= dim
        bits = {
            "F32": 32,
            "F16": 16,
            "BF16": 16,
            "F64": 64,
            "I8": 8,
            "U8": 8,
            "I16": 16,
            "I32": 32,
            "I64": 64,
            "U16": 16,
            "U32": 32,
            "U64": 64,
            "BOOL": 8,
            "F8_E4M3": 8,
            "F8_E5M2": 8,
            "F8_E8M0": 8,
            "F8_E4M3FNUZ": 8,
            "F8_E5M2FNUZ": 8,
            "C64": 64,
            "F4": 4,
            "F6_E2M3": 6,
            "F6_E3M2": 6,
        }[dtype]
        nbytes = max(1, elements * bits // 8)
        # The tree only ever reads the HEADER, so the payload bytes are
        # irrelevant - zeros keep the fixture tiny and the writer fast.
        tensors[name] = (dtype, list(shape), bytes(nbytes))

    fixture = Path(args.fixture)
    fixture.parent.mkdir(parents=True, exist_ok=True)
    write_safetensors(fixture, tensors, metadata={"format": "pt"})

    tree = json.loads(mm_core.safetensors_tensor_tree(str(fixture)))
    print(json.dumps({"tree": tree, "tensors": len(tensors), "apiVersion": mm_core.api_version()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
