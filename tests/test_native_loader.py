"""Baseline loader tests (prebuilt distribution single-path): py/native.py — platform tags,
handshake, diagnostics.

Written against the loader's public surface: ``platform_tag`` / ``load`` /
``available`` / ``core`` / ``core_if_enabled`` / ``reason`` / ``core_version``
/ ``diagnostics`` — plus, since the abi3t work (2026-10), the interpreter-flavour
surface ``is_free_threaded`` / ``tag_rejection_reason`` (abi3t ``<tag>t``
routing and the GIL-3.12 / free-threaded-3.15 floor guards). The prebuilt distribution removed
The prebuilt distribution removed the ``MM_NATIVE`` switch: ``load()`` never raises, it reports
``available() is False`` + ``reason()``, and the ZipNN routes turn that into
their actionable error (covered in test_routes).
The loader caches its attempt in module state, so every test reloads
``mmneo_py.native``; an autouse fixture restores ``sys.path`` and
``sys.modules["mm_core"]`` because ``load()`` appends the binary directory to
the import path, and a second autouse fixture pins a SUPPORTED interpreter
baseline (GIL 3.12) so the floor guards cannot make these assertions depend
on the interpreter that happens to run pytest.
"""

from __future__ import annotations

import importlib
import os
import sys
import sysconfig
from pathlib import Path

import pytest
from harness import REPO_ROOT, import_ext

# Warm the third-party imports that ``py.*`` performs at MODULE scope, BEFORE
# any test below can pin ``sys.version_info``. aiohttp branches on it at import
# time (``client_ws.py``: ``>= (3, 13)`` -> ``typing.TypeVar``, else ->
# ``typing_extensions.TypeVar``), so an aiohttp import that happens UNDER the
# faked GIL-3.12 baseline takes the typing_extensions path and dies on a real
# 3.15 host: ``AttributeError: attribute '__default__' of 'typing.TypeVar'
# objects is not writable`` — and every later test in the file then fails on a
# poisoned, half-initialised aiohttp (``TypeError: ClientTimeout.__init__() got
# an unexpected keyword argument 'total'``). CI only ever escaped this because
# an alphabetically earlier test file imports aiohttp first: a collection-order
# accident, not a guarantee (reproduced on 3.15.0rc2t with
# ``pytest tests/test_native_loader.py`` alone — 11 of 12 tests failed).
importlib.import_module("aiohttp.web")


@pytest.fixture(autouse=True)
def _isolate_loader_state(monkeypatch):
    """Undo the loader's global side effects between tests.

    Also scrub any real ``bin`` directory another test file left on
    ``sys.path`` (e.g. a route test whose ``get_model_metadata`` /
    ``scan_models`` called ``native.load()`` on the built artifact): the loader
    APPENDS its bin_dir, so a pre-existing real entry would shadow the per-test
    fake these loader tests install and the origin guard would fire before the
    version check they are asserting. Removing it at setup is safe — the tests
    that need the real prebuilt re-add it through ``native.load()``.
    """
    sys.path[:] = [p for p in sys.path if "bin" not in p]
    sys.modules.pop("mm_core", None)
    path_snapshot = list(sys.path)
    yield
    sys.path[:] = path_snapshot
    sys.modules.pop("mm_core", None)


def _fresh_native():
    """(Re-)import py.native with pristine attempt state; returns the module."""
    native = import_ext("native")
    return importlib.reload(native)


def _point_extension_at(tmp_path: Path) -> None:
    config = import_ext("config")
    config.extension_uri = str(tmp_path)


class _VersionInfo(tuple):
    """A constructible stand-in for ``sys.version_info``.

    CPython's real object is a structseq whose type refuses instantiation
    ("cannot create 'sys.version_info' instances"), so the loader tests fake
    the interpreter version with a plain tuple subclass that also carries the
    ``major``/``minor``/``micro`` attributes.
    """

    def __new__(cls, major: int, minor: int, micro: int, releaselevel: str = "final", serial: int = 0):
        self = super().__new__(cls, (major, minor, micro, releaselevel, serial))
        self.major, self.minor, self.micro = major, minor, micro
        self.releaselevel, self.serial = releaselevel, serial
        return self


def _force_interpreter(monkeypatch, *, version=(3, 12, 7), free_threaded=False, abiflags=None):
    """Monkeypatch the three interpreter signals the loader reads.

    ``version`` is ``(major, minor, micro)``; ``free_threaded`` drives the
    ``Py_GIL_DISABLED`` sysconfig value (1/0); ``abiflags`` overrides
    ``sys.abiflags`` (default: ``"t"`` when free_threaded, ``""`` otherwise).
    Passing the two flavour signals independently exercises BOTH OR-paths of
    ``is_free_threaded()``."""
    major, minor, micro = version
    monkeypatch.setattr(sys, "version_info", _VersionInfo(major, minor, micro))
    flags = ("t" if free_threaded else "") if abiflags is None else abiflags
    monkeypatch.setattr(sys, "abiflags", flags, raising=False)
    gil_disabled = 1 if free_threaded else 0
    real_get_config_var = sysconfig.get_config_var
    monkeypatch.setattr(
        sysconfig,
        "get_config_var",
        lambda name: gil_disabled if name == "Py_GIL_DISABLED" else real_get_config_var(name),
    )


def _force_windows_process_arch(monkeypatch, process_arch: str | None, *, build_platform: str | None = None):
    """Pin the two signals ``py.native`` reads for the WINDOWS process arch.

    ``platform.machine()`` is deliberately NOT one of them: CPython asks WMI for
    the CPU's NATIVE architecture ("WOW64 processes mask the native
    architecture", Lib/platform.py 3.12 through 3.15), so an x64 interpreter emulated on
    ARM64 Windows reports ``ARM64`` while the artifact it can actually import is
    the x64 one. ``process_arch`` is what ``PROCESSOR_ARCHITECTURE`` reports;
    ``build_platform`` is what ``sysconfig.get_platform()`` returns, used when
    the variable is absent (pass ``process_arch=None`` to exercise that path).
    """
    if process_arch is None:
        monkeypatch.delenv("PROCESSOR_ARCHITECTURE", raising=False)
    else:
        monkeypatch.setenv("PROCESSOR_ARCHITECTURE", process_arch)
    if build_platform is not None:
        monkeypatch.setattr(sysconfig, "get_platform", lambda: build_platform)


# The REAL host interpreter, captured at import time: the autouse baseline
# below monkeypatches exactly these three signals, so a test that has to
# consult the truth cannot read them back from `sys` / `sysconfig` afterwards.
_REAL_VERSION = tuple(sys.version_info[:3])
_REAL_ABIFLAGS = getattr(sys, "abiflags", "")
_REAL_GIL_DISABLED = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
_REAL_FREE_THREADED = _REAL_GIL_DISABLED or "t" in _REAL_ABIFLAGS


def _use_real_interpreter(monkeypatch) -> None:
    """Re-assert the REAL host interpreter over the autouse GIL-3.12 baseline.

    The baseline is a Python-level fiction: it changes what ``py.native``
    BELIEVES the interpreter is, not what the import machinery ACCEPTS. A test
    that performs a real ``import mm_core`` (or reads the real
    ``EXTENSION_SUFFIXES``) therefore has to run against the truth — see
    ``test_load_finds_prebuilt_and_handshakes`` for the incident that made
    this explicit (native run #134: on a free-threaded host the pinned tag
    ``<tag>`` pointed at ``mm_core.abi3.so``, a name such an interpreter
    cannot resolve at all, so the loader correctly reported "No module named
    'mm_core'" and the assertion — not the loader — was wrong).
    """
    _force_interpreter(
        monkeypatch,
        version=_REAL_VERSION,
        free_threaded=_REAL_GIL_DISABLED,
        abiflags=_REAL_ABIFLAGS,
    )


@pytest.fixture(autouse=True)
def _supported_interpreter_baseline(monkeypatch):
    """Pin every test here to a SUPPORTED GIL-3.12 interpreter.

    The floor guards make ``platform_tag()`` / ``load()``
    depend on the RUNNING interpreter — without this pin the assertions below
    would flip on a 3.11 host (floor rejection instead of a tag) or on a
    free-threaded host (``<tag>t``). Tests that exercise other interpreter
    states override the signals again through ``_force_interpreter``; tests
    that touch the REAL import machinery undo the pin entirely through
    ``_use_real_interpreter``.
    """
    _force_interpreter(monkeypatch, version=(3, 12, 7))


def test_platform_tag_mapping(monkeypatch):
    native = _fresh_native()
    import platform

    # (system, platform.machine(), PROCESSOR_ARCHITECTURE) -> expected tag.
    #
    # On WINDOWS the CPU name in platform.machine() is not what decides:
    # CPython resolves it through WMI to the NATIVE architecture, so the two
    # Windows rows below that disagree with their machine name are the
    # emulation matrix, not typos —
    #   * x64 interpreter on ARM64 hardware: machine() "ARM64" + AMD64 process
    #     -> windows-x86_64 (an x64 process cannot import an ARM64 .pyd; this
    #     is the usual ComfyUI-on-Windows-ARM configuration),
    #   * the reverse pairing is pinned too, so the CPU name can never override
    #     the process architecture in either direction.
    cases = [
        (("Linux", "x86_64", None), "linux-x86_64"),
        (("Linux", "amd64", None), "linux-x86_64"),
        (("Linux", "aarch64", None), "linux-aarch64"),
        (("Linux", "arm64", None), "linux-aarch64"),
        (("Windows", "AMD64", "AMD64"), "windows-x86_64"),
        (("Windows", "ARM64", "ARM64"), "windows-arm64"),
        (("Windows", "ARM64", "AMD64"), "windows-x86_64"),
        (("Windows", "AMD64", "ARM64"), "windows-arm64"),
        # Casing is not guaranteed for either signal: the loader lowercases
        # both, so every spelling seen in the wild must map.
        (("Windows", "ARM64", "arm64"), "windows-arm64"),
        (("Windows", "ARM64", "AARCH64"), "windows-arm64"),
        (("Windows", "ARM64", "x86_64"), "windows-x86_64"),
        (("Windows", "ARM64", "Amd64"), "windows-x86_64"),
        # EM64T is Intel's historical spelling of the x64 ISA and one of the
        # values the loader accepts for the x86_64 PROCESS — pinned so the
        # alias cannot be "cleaned up" into a fail-closed rejection unnoticed.
        (("Windows", "AMD64", "EM64T"), "windows-x86_64"),
        (("Windows", "AMD64", "em64t"), "windows-x86_64"),
        # The environment value is stripped before it is compared: a padded
        # PROCESSOR_ARCHITECTURE (a shell that exported it with surrounding
        # whitespace) must still route, not fall through to "unsupported".
        (("Windows", "ARM64", " ARM64 "), "windows-arm64"),
        (("Windows", "AMD64", "\tAMD64\n"), "windows-x86_64"),
        (("Windows", "ARM64", "ARM64EC"), None),
        (("Windows", "ARM64", "X86"), None),
        (("Darwin", "ARM64", None), "macos-universal2"),
        (("Darwin", "arm64", None), "macos-universal2"),
        (("Darwin", "x86_64", None), "macos-universal2"),
        # 32-bit / exotic architectures have no prebuilt support.
        (("Windows", "ARMv7", "ARMv7"), None),
        (("Windows", "x86", "x86"), None),
        (("Plan9", "mips", None), None),
        (("Linux", "riscv64", None), None),
    ]
    for (system, machine, process_arch), expected in cases:
        monkeypatch.setattr(platform, "system", lambda s=system: s)
        monkeypatch.setattr(platform, "machine", lambda m=machine: m)
        _force_windows_process_arch(monkeypatch, process_arch)
        assert native.platform_tag() == expected, (system, machine, process_arch)


def test_windows_arch_falls_back_to_the_interpreter_build_platform(monkeypatch):
    """With no ``PROCESSOR_ARCHITECTURE`` the interpreter's build string decides.

    ``sysconfig.get_platform()`` is derived from the interpreter's own build
    ("win-amd64" / "win-arm64" / "win32"), so it describes the PROCESS too — an
    x64 interpreter on ARM64 hardware is "win-amd64" there as well. Pinned
    because a stripped environment must not degrade to "no artifact".
    """
    import platform

    native = _fresh_native()
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    for build_platform, expected in (
        ("win-amd64", "windows-x86_64"),
        ("win-arm64", "windows-arm64"),
        ("win32", None),
        ("linux-x86_64", None),
    ):
        _force_windows_process_arch(monkeypatch, None, build_platform=build_platform)
        assert native.platform_tag() == expected, build_platform
    # A BLANK (whitespace-only) variable is "absent" for this decision: it must
    # take the same sysconfig fallback as an unset one, not fail closed.
    for blank in ("", "   ", "\t\n"):
        _force_windows_process_arch(monkeypatch, blank, build_platform="win-arm64")
        assert native.platform_tag() == "windows-arm64", repr(blank)


def test_load_finds_prebuilt_and_handshakes(monkeypatch):
    """With bin/<tag>/ populated, load() succeeds and reports versions.

    Runs against the REAL host interpreter (``_use_real_interpreter``): this
    is the only test here that performs a real import of a real extension
    binary, and the autouse GIL-3.12 baseline is a fiction the import
    machinery does not honour. On a free-threaded host the PINNED tag
    (``<tag>``) points at the abi3 family, whose files such an interpreter
    cannot even RESOLVE — CPython compiles the ``.abi3*`` entries of
    ``_PyImport_DynLoadFiletab`` out under ``Py_GIL_DISABLED``
    (``Python/dynload_shlib.c``), so ``.abi3.so`` is absent from
    ``importlib.machinery.EXTENSION_SUFFIXES`` and ``mm_core.abi3.so`` can
    never answer to the module name ``mm_core``. The staged linux artifact
    carries ALL FOUR tag directories, so the file is present and the old
    skip guard did not fire: ``load()`` returned False with "import mm_core
    failed: No module named 'mm_core'" and this assertion — not the loader —
    was wrong (native run #134, integration ubuntu 3.15.0-rc.2t).
    """
    _use_real_interpreter(monkeypatch)
    native = _fresh_native()
    config = import_ext("config")
    config.extension_uri = str(REPO_ROOT)
    tag = native.platform_tag()
    # The file name follows the OS and, on POSIX, the flavour: Windows has no
    # ABI-tagged suffix (`Python/dynload_win.c`) so both flavours ship as
    # `mm_core.pyd` and are separated by their `<tag>` / `<tag>t` directory,
    # whereas POSIX uses `.abi3.so` (GIL) and `.abi3t.so` (free-threaded, PEP
    # 803). Checking `origin` below therefore pins both filename and parent tag.
    if os.name == "nt":
        family = "mm_core.pyd"
    else:
        family = "mm_core.abi3t.so" if native.is_free_threaded() else "mm_core.abi3.so"
    binary = REPO_ROOT / "native" / "bin" / (tag or "") / family
    if tag is None:
        # Reachable on a real host now that the pin is gone: free-threaded
        # 3.13/3.14 (no abi3t family) and GIL < 3.12 (below the abi3-py312
        # floor) have no tag at all — say why instead of "not present for None".
        why = native.tag_rejection_reason() or "unsupported platform"
        pytest.skip(f"no bin tag for this interpreter: {why}")
    if not binary.exists():
        pytest.skip(f"prebuilt {family} not present for {tag} (build it: scripts/build-native.sh --target {tag})")
    assert native.load() is True
    # The tag directory is APPENDED, not prepended — the loader's documented
    # precedence decision (the bundled core must not shadow earlier sys.path
    # entries; a foreign earlier `mm_core` is rejected by the origin guard
    # instead of being overridden). Pinned because `insert(0, ...)` would
    # pass every other assertion in this test while reversing the contract.
    assert sys.path[-1].replace("\\", "/").endswith(f"native/bin/{tag}"), sys.path[-1]
    assert native.available() is True
    assert native.reason() is None
    core = native.core()
    assert core is not None
    assert core.api_version() == native.MIN_API_VERSION
    version = native.core_version()
    assert version and "+" in version  # "x.y.z+commit"
    diag = native.diagnostics()
    assert diag["available"] is True
    assert diag["platformTag"] == tag and diag["apiVersion"] == native.MIN_API_VERSION
    # The artifact really came from the directory and filename this
    # interpreter needs (<tag>/mm_core.abi3.so, <tag>t/mm_core.abi3t.so, or
    # <tag>[t]/mm_core.pyd on Windows).
    origin = Path(core.__file__ or "")
    assert os.path.normcase(origin.name) == os.path.normcase(family), core.__file__
    assert os.path.normcase(origin.parent.name) == os.path.normcase(tag), core.__file__
    assert diag["freeThreaded"] is native.is_free_threaded()
    # Idempotence: a second load() must not re-import or flip state.
    assert native.load() is True


def test_extension_suffixes_enforce_the_flavour_split(monkeypatch):
    """The ``<tag>`` / ``<tag>t`` split is not a preference — it is the only
    thing the import machinery accepts (the mechanism behind the run #134
    failure above, pinned as a permanent guard).

    ``FileFinder._find_spec`` matches nothing but ``name + suffix`` over
    ``importlib.machinery.EXTENSION_SUFFIXES`` (``Lib/importlib/
    _bootstrap_external.py``), and that list IS ``_PyImport_DynLoadFiletab``
    (``_imp.extension_suffixes``). Measured across the flavours this project
    ships for:

    * GIL 3.12 — ``.abi3.so`` (the abi3-py312 family),
    * GIL 3.15.0rc2 — ``.abi3.so`` AND ``.abi3t.so`` (the ``.abi3t*`` entries
      are unconditional in ``Python/dynload_shlib.c``, which is what makes the
      abi3-import matrix's "3.15 GIL x abi3t artifact" cell meaningful),
    * free-threaded 3.15.0rc2t — ``.abi3t.so`` ONLY: the ``.abi3*`` entries sit
      inside ``#ifndef Py_GIL_DISABLED``, so a free-threaded build cannot even
      RESOLVE ``mm_core.abi3.so`` as the module ``mm_core``,
    * free-threaded 3.13.16t / 3.14.8t — still ``.abi3.so`` and no ``.abi3t``
      (the guard landed in 3.15), which is exactly why the loader refuses those
      EARLY with "abi3t requires 3.15+" instead of letting a GIL-only
      extension reach ``dlopen()`` in a no-GIL interpreter,
    * Windows (any flavour) — ``.pyd`` only: ``Python/dynload_win.c`` lists
      just ``PYD_TAGGED_SUFFIX`` / ``PYD_UNTAGGED_SUFFIX``
      (``.cp315[t]-win_amd64.pyd`` / ``.pyd``, ``Include/internal/
      pycore_importdl.h``), so there the flavour split rides on the DIRECTORY
      name, never on the file name.

    Read against the REAL host: the autouse baseline patches the very signals
    this asserts on.
    """
    import importlib.machinery
    import os

    _use_real_interpreter(monkeypatch)
    suffixes = importlib.machinery.EXTENSION_SUFFIXES
    if os.name != "posix":
        assert ".pyd" in suffixes, suffixes
        assert not any(s.startswith(".abi3") for s in suffixes), suffixes
    elif _REAL_FREE_THREADED and _REAL_VERSION[:2] >= (3, 15):
        assert ".abi3.so" not in suffixes, suffixes
        assert ".abi3t.so" in suffixes, suffixes
    else:
        assert ".abi3.so" in suffixes, suffixes


def test_core_if_enabled_never_raises_and_reports_none(tmp_path):
    """the prebuilt distribution contract: ``core_if_enabled`` is the single entry point — it
    loads when the binary is there and returns None (never raises) when it is
    not; ``reason()`` carries the explanation for the ZipNN routes' error."""
    native = _fresh_native()
    _point_extension_at(tmp_path)  # no native/bin under tmp_path
    assert native.core_if_enabled() is None
    assert native.available() is False
    assert "bin directory missing" in (native.reason() or "")


def test_missing_binary_reports_reason_without_raising(tmp_path):
    """No prebuilt => load() False (never raises) + a human-readable reason."""
    native = _fresh_native()
    _point_extension_at(tmp_path)
    assert native.load() is False
    assert native.available() is False
    assert "bin directory missing" in (native.reason() or "")
    assert native.core() is None and native.core_version() is None


def test_unknown_platform_reports_reason(monkeypatch):
    native = _fresh_native()
    import platform

    monkeypatch.setattr(platform, "system", lambda: "Plan9")
    monkeypatch.setattr(platform, "machine", lambda: "mips")
    assert native.platform_tag() is None
    assert native.load() is False
    assert "no prebuilt native core" in (native.reason() or "")


def test_windows_unsupported_arch_reason_names_the_interpreter(monkeypatch, tmp_path):
    """A 32-bit x86 interpreter on ARM64 Windows must degrade with a CLEAR reason.

    ``platform.machine()`` says ARM64 (the CPU), which is NOT why there is no
    artifact — the interpreter is 32-bit. The reason has to name the
    interpreter's own architecture, otherwise the bug report is unactionable.
    """
    native = _fresh_native()
    import platform

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    _force_windows_process_arch(monkeypatch, "x86")
    _point_extension_at(tmp_path)
    assert native.platform_tag() is None
    assert native.load() is False
    reason = native.reason() or ""
    assert "no prebuilt native core for Windows/ARM64" in reason
    assert "interpreter architecture: unsupported" in reason


def test_api_version_mismatch_is_reported_and_not_leaked(tmp_path):
    """A binary with a foreign API version must be refused — with a reason,
    and without leaving the rejected module behind in sys.modules."""
    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    fake_bin = tmp_path / "native" / "bin" / tag
    fake_bin.mkdir(parents=True)
    (fake_bin / "mm_core.py").write_text(
        "def api_version():\n    return 999\n\ndef core_version():\n    return 'fake'\n",
        encoding="utf-8",
    )
    _point_extension_at(tmp_path)
    sys.modules.pop("mm_core", None)

    assert native.load() is False
    reason = native.reason() or ""
    assert "outside supported range" in reason
    # The rejected module must not be importable by accident elsewhere.
    assert "mm_core" not in sys.modules


def test_handshake_exception_is_reported_and_not_leaked(tmp_path):
    """A broken handshake must preserve load()'s never-raises contract.

    Import errors already degrade to ``reason()``; an exception raised BY
    ``api_version()`` must do the same. Otherwise the failed attempt escapes
    to ComfyUI and ``_attempted`` also makes later calls silently return False
    with no useful diagnostic. As with a version mismatch, the rejected module
    must not remain importable through ``sys.modules``.
    """
    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    fake_bin = tmp_path / "native" / "bin" / tag
    fake_bin.mkdir(parents=True)
    (fake_bin / "mm_core.py").write_text(
        "def api_version():\n    raise RuntimeError('broken handshake')\n",
        encoding="utf-8",
    )
    _point_extension_at(tmp_path)
    sys.modules.pop("mm_core", None)

    assert native.load() is False
    reason = native.reason() or ""
    assert "api_version() failed" in reason
    assert "broken handshake" in reason
    assert native.available() is False
    assert "mm_core" not in sys.modules


def test_foreign_sys_modules_mm_core_is_rejected(tmp_path):
    """An ALREADY-IMPORTED foreign ``mm_core`` must not pass as ours.

    ``importlib.import_module`` short-circuits on ``sys.modules`` and never
    consults the appended bin directory in that case — without the
    origin guard, a same-named module from anywhere (another extension, a
    stray pip package) whose ``api_version()`` happens to match would be
    adopted as the native core.
    """
    import types

    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    bin_dir = tmp_path / "native" / "bin" / tag
    bin_dir.mkdir(parents=True)  # exists, but holds no binary
    foreign = types.ModuleType("mm_core")
    foreign.api_version = lambda: native.MIN_API_VERSION  # would PASS the handshake
    foreign.core_version = lambda: "foreign-not-ours"
    foreign.__file__ = str(tmp_path / "elsewhere" / "mm_core.abi3.so")
    sys.modules["mm_core"] = foreign
    _point_extension_at(tmp_path)

    assert native.load() is False
    assert native.available() is False
    assert "does not originate" in (native.reason() or "")
    # The foreign module is not ours to evict — it must stay untouched.
    assert sys.modules.get("mm_core") is foreign


def test_an_origin_rejected_import_does_not_linger_in_sys_modules(tmp_path, monkeypatch):
    """A module ``load()`` ITSELF imported and then origin-rejected must be evicted.

    The handshake failure below has carried this invariant from the start ("a
    rejected module must not linger in sys.modules"); the origin guard only
    honoured it for the PRE-EXISTING foreign module (which belongs to whoever
    imported it — the test above pins that it stays). But ``bin_dir`` is
    APPENDED, so a foreign ``mm_core`` EARLIER on sys.path wins the import
    that ``load()`` itself performs: that module was imported by US and
    rejected — leaving it behind lets any later plain ``import mm_core`` in
    the process silently pick the rejected module back up.
    """
    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    # The extension tree with an EMPTY tag directory: load() passes the
    # directory check and reaches the import, which the earlier sys.path
    # entry below then wins.
    (tmp_path / "native" / "bin" / tag).mkdir(parents=True)
    foreign_dir = tmp_path / "user-site"
    foreign_dir.mkdir()
    (foreign_dir / "mm_core.py").write_text(
        "def api_version():\n    return 6\n\ndef core_version():\n    return 'foreign'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", [str(foreign_dir), *sys.path])
    _point_extension_at(tmp_path)

    assert native.load() is False
    assert "does not originate" in (native.reason() or "")
    assert "mm_core" not in sys.modules, "the rejected module lingers for a later import to adopt"


def test_a_module_symlinked_out_of_the_bin_dir_is_rejected(tmp_path):
    """The origin guard resolves symlinks on BOTH sides (``realpath``).

    A module file inside the tag directory that LINKS OUT of it does not
    "really live inside the probed bin directory" — the guard's
    documented criterion — and must be refused. A string-prefix-only guard
    (abspath/normcase without realpath) adopts it: this test is the mutation
    probe that keeps the realpath semantics pinned. POSIX-only in practice —
    Windows symlink creation needs privileges the CI runners do not grant, so
    the test skips there rather than lying.
    """
    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    bin_dir = tmp_path / "native" / "bin" / tag
    bin_dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    real = outside / "mm_core.py"
    real.write_text(
        "def api_version():\n    return 6\n\ndef core_version():\n    return '0.0.0+symlink'\n",
        encoding="utf-8",
    )
    try:
        os.symlink(real, bin_dir / "mm_core.py")
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symlinks are unavailable on this host")
    _point_extension_at(tmp_path)

    assert native.load() is False
    reason = native.reason() or ""
    assert "does not originate" in reason, reason
    # ... and the self-imported rejected module does not linger (the eviction
    # invariant of the previous test applies to this path too).
    assert "mm_core" not in sys.modules


def test_load_is_idempotent_and_does_not_reimport(tmp_path, monkeypatch):
    """The ``_attempted`` guard: repeated ``load()`` calls answer from cache.

    Every native consumer goes through ``core_if_enabled()`` → ``load()`` —
    per scan, per hash, per compress request. Without the guard each call
    would re-run platform detection, the directory probe and the import
    machinery (and re-derive ``reason()`` after a failure). Pinned with an
    import counter: dropping the guard is otherwise behaviourally invisible
    to every existing test (mutation-measured).
    """
    native = _fresh_native()
    tag = native.platform_tag()
    if tag is None:
        pytest.skip("unsupported platform")
    _stage_fake_core(tmp_path, tag)
    _point_extension_at(tmp_path)
    assert native.load() is True

    calls: list[str] = []
    real_import = importlib.import_module

    def counting_import(name, *args, **kwargs):
        calls.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", counting_import)
    assert native.load() is True
    assert native.load() is True
    assert calls == [], "load() re-imported despite the idempotence guard"


def test_free_threaded_detection_and_t_tags(monkeypatch):
    """Free-threaded 3.15+ is served by ``<tag>t`` (abi3t,
    PEP 803) on every platform — via BOTH detection signals — while the GIL
    build of the SAME 3.15 interpreter stays on the plain ``<tag>`` (the abi3
    artifacts load there too; double-shipping is avoided)."""
    import platform

    native = _fresh_native()
    cases = [
        (("Linux", "x86_64", None), "linux-x86_64t"),
        (("Linux", "aarch64", None), "linux-aarch64t"),
        (("Windows", "AMD64", "AMD64"), "windows-x86_64t"),
        (("Windows", "ARM64", "ARM64"), "windows-arm64t"),
        # x64 interpreter under emulation on ARM64 hardware.
        (("Windows", "ARM64", "AMD64"), "windows-x86_64t"),
        (("Darwin", "arm64", None), "macos-universal2t"),
    ]
    for (system, machine, process_arch), expected in cases:
        monkeypatch.setattr(platform, "system", lambda s=system: s)
        monkeypatch.setattr(platform, "machine", lambda m=machine: m)
        _force_windows_process_arch(monkeypatch, process_arch)
        # Signal path 1: the Py_GIL_DISABLED build flag (abiflags empty —
        # Windows free-threaded builds have no sys.abiflags at all).
        _force_interpreter(monkeypatch, version=(3, 15, 0), free_threaded=True, abiflags="")
        assert native.is_free_threaded() is True, system
        assert native.platform_tag() == expected, system
        # ... and the rejection probe must stay silent for it. `load()` only
        # calls tag_rejection_reason() when platform_tag() is None, so a
        # free-threaded 3.15 never reaches it in production — but it is a
        # PUBLIC surface whose docstring promises exactly this split ("None here
        # does NOT mean supported"), and mutation-measured, `<` -> `<=` and
        # `[:2]` -> `[:0]` both survived: the function would have started
        # reporting "has no stable-ABI artifact" for the one free-threaded
        # version that DOES have one.
        assert native.tag_rejection_reason() is None, system
        # Signal path 2: sys.abiflags "t" with Py_GIL_DISABLED reporting 0.
        _force_interpreter(monkeypatch, version=(3, 15, 0), free_threaded=False, abiflags="t")
        assert native.is_free_threaded() is True, system
        assert native.platform_tag() == expected, system
        assert native.tag_rejection_reason() is None, system
    # The GIL build of 3.15 keeps the abi3 family.
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    _force_interpreter(monkeypatch, version=(3, 15, 0))
    assert native.is_free_threaded() is False
    assert native.platform_tag() == "linux-x86_64"
    assert native.tag_rejection_reason() is None


def test_free_threaded_below_315_degrades_with_reason(monkeypatch, tmp_path):
    """abi3t exists only from 3.15 (PEP 803): free-threaded 3.13/3.14 have NO
    artifact family — the plain abi3 binaries must not be served to them (a
    free-threaded build cannot load them; CPython raises on the attempt). The
    loader converts that into the degrade contract: None tag + reason()."""
    import platform

    for version in ((3, 13, 2), (3, 14, 0)):
        native = _fresh_native()
        monkeypatch.setattr(platform, "system", lambda: "Linux")
        monkeypatch.setattr(platform, "machine", lambda: "x86_64")
        _force_interpreter(monkeypatch, version=version, free_threaded=True)
        assert native.platform_tag() is None, version
        assert "abi3t requires 3.15+" in (native.tag_rejection_reason() or "")
        # the interpreter the message NAMES is the one actually running (the
        # f-string's version_info indices were mutation-survivors: an index swap
        # reports "free-threaded CPython 13.13" in a bug report)
        named = f"free-threaded CPython {version[0]}.{version[1]} has no stable-ABI artifact"
        assert named in (native.tag_rejection_reason() or "")
        _point_extension_at(tmp_path)
        assert native.load() is False
        reason = native.reason() or ""
        assert "abi3t requires 3.15+" in reason, reason
        assert "free-threaded" in reason, reason
        assert named in reason, reason
        assert native.available() is False and native.core() is None


def test_gil_floor_guard_degrades_with_reason(monkeypatch, tmp_path):
    """GIL < 3.12 (the abi3-py312 floor): refuse BEFORE the import attempt —
    on an older interpreter the 3.12 stable-ABI binary fails with unreadable
    undefined-symbol errors, so the loader reports the floor instead.
    3.12 itself is served."""
    import platform

    native = _fresh_native()
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    _force_interpreter(monkeypatch, version=(3, 11, 9))
    assert native.platform_tag() is None
    assert "abi3-py312 floor" in (native.tag_rejection_reason() or "")
    assert "running on 3.11" in (native.tag_rejection_reason() or "")
    _point_extension_at(tmp_path)
    assert native.load() is False
    reason = native.reason() or ""
    assert "3.12+" in reason and "abi3-py312" in reason, reason
    # ... and it names the RUNNING version, not the floor (mutation-measured:
    # `version_info[0]`/`[1]`/`[2]` index swaps in that f-string survived —
    # "running on 11.11" is what a bug report would have carried).
    assert "running on 3.11" in reason, reason

    # The floor version itself is supported (boundary: 3.12.0).
    native = _fresh_native()
    _force_interpreter(monkeypatch, version=(3, 12, 0))
    assert native.platform_tag() == "linux-x86_64"
    assert native.tag_rejection_reason() is None

    # 3.10 (the former floor, EOL 2026-10-01) is rejected too.
    native = _fresh_native()
    _force_interpreter(monkeypatch, version=(3, 10, 11))
    assert native.platform_tag() is None
    assert "abi3-py312 floor" in (native.tag_rejection_reason() or "")


def test_diagnostics_reports_free_threaded(monkeypatch):
    """diagnostics() grows the ``freeThreaded`` key so bug
    reports can tell the flavour the loader routed on."""
    import platform

    native = _fresh_native()
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    _force_interpreter(monkeypatch, version=(3, 15, 0), free_threaded=True)
    diag = native.diagnostics()
    assert diag["freeThreaded"] is True
    assert diag["platformTag"] == "linux-x86_64t"
    _force_interpreter(monkeypatch, version=(3, 12, 7))
    diag = native.diagnostics()
    assert diag["freeThreaded"] is False
    assert diag["platformTag"] == "linux-x86_64"
    # The bug-report surface is a CLOSED key set. `reason` / `coreVersion` /
    # `apiVersion` are the three fields a report actually needs, and renaming
    # one drops it from every report silently — mutation-measured, blanking the
    # `"reason"` or `"coreVersion"` key name survived the whole suite (only
    # `"mode"`-must-be-absent and the two keys above were ever asserted).
    assert set(diag) == {"platformTag", "freeThreaded", "available", "reason", "apiVersion", "coreVersion"}


def _stage_fake_core(root, tag, *, api_version=6, marker="staged"):
    """Write a loadable ``mm_core`` shim into ``root/native/bin/<tag>/``.

    Windows' ``<tag>`` / ``<tag>t`` split rides on the DIRECTORY name only
    (``mm_core.pyd`` is the one file name both flavours use — PEP 803 keeps the
    plain suffix), so the shim's ``MARKER`` is how a test proves WHICH
    directory the loader actually imported from. A ``.py`` module is used
    because it imports on every host; the loader's contract (tag directory ->
    ``sys.path`` -> import ``mm_core`` -> ``api_version`` handshake -> origin
    guard) is identical for a ``.py`` shim and a real ``.pyd``.
    """
    bin_dir = root / "native" / "bin" / tag
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = (
        f"MARKER = {marker!r}\n"
        "\n"
        "def api_version():\n"
        f"    return {api_version}\n"
        "\n"
        "def core_version():\n"
        "    return '0.0.0+test'\n"
    )
    (bin_dir / "mm_core.py").write_text(shim, encoding="utf-8")
    return bin_dir


@pytest.mark.parametrize(
    ("system", "machine", "process_arch", "version", "free_threaded", "tag"),
    [
        # Windows ARM64 with a NATIVE arm64 interpreter: the GIL build takes
        # windows-arm64 ...
        ("Windows", "ARM64", "ARM64", (3, 12, 7), False, "windows-arm64"),
        ("Windows", "ARM64", "ARM64", (3, 14, 0), False, "windows-arm64"),
        # ... and the free-threaded one windows-arm64t.
        ("Windows", "ARM64", "ARM64", (3, 15, 0), True, "windows-arm64t"),
        # x64 interpreter EMULATED on ARM64 Windows (the usual ComfyUI setup
        # there): platform.machine() still says ARM64, but the process can only
        # import the x64 artifact — it must take the x86_64 family. This is the
        # regression the process-architecture detection exists for.
        ("Windows", "ARM64", "AMD64", (3, 12, 7), False, "windows-x86_64"),
        ("Windows", "ARM64", "AMD64", (3, 15, 0), True, "windows-x86_64t"),
        # The x86_64 family answers to itself (regression).
        ("Windows", "AMD64", "AMD64", (3, 12, 7), False, "windows-x86_64"),
        ("Windows", "AMD64", "AMD64", (3, 15, 0), True, "windows-x86_64t"),
    ],
)
def test_windows_flavour_picks_its_own_directory(
    tmp_path, monkeypatch, system, machine, process_arch, version, free_threaded, tag
):
    """The ``<tag>`` / ``<tag>t`` split must be resolved by the DIRECTORY.

    Both Windows flavours ship a file literally named ``mm_core.pyd``; only the
    tag directory separates them, so a loader that picked the wrong one would
    hand a free-threaded interpreter the plain abi3 binary (which CPython
    refuses to load) — and vice versa. This pins the directory that ``load()``
    imports from, per architecture AND per flavour.
    """
    import platform

    native = _fresh_native()
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    _force_windows_process_arch(monkeypatch, process_arch)
    _force_interpreter(monkeypatch, version=version, free_threaded=free_threaded)
    assert native.platform_tag() == tag

    # Stage BOTH halves of the family with distinct markers, so importing the
    # wrong directory cannot pass by accident.
    base = tag[:-1] if tag.endswith("t") else tag
    _stage_fake_core(tmp_path, base, marker=f"{base}-shim")
    _stage_fake_core(tmp_path, base + "t", marker=f"{base}t-shim")
    _point_extension_at(tmp_path)

    assert native.load() is True, native.reason()
    core = native.core()
    assert core is not None
    assert f"{tag}-shim" == core.MARKER, core.MARKER
    assert str(core.__file__).replace("\\", "/").endswith(f"bin/{tag}/mm_core.py")


def test_free_threaded_below_floor_never_falls_back_to_the_gil_directory(tmp_path, monkeypatch):
    """A free-threaded 3.13/3.14 must NOT silently load ``<tag>/mm_core.pyd``.

    The GIL artifact cannot be imported by a free-threaded build, so serving it
    would turn an actionable "no artifact for this interpreter" reason into an
    import failure deep inside a task. ``load()`` must refuse with the floor
    reason even though a perfectly loadable shim sits in the GIL directory.
    """
    import platform

    native = _fresh_native()
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    _force_windows_process_arch(monkeypatch, "ARM64")
    _force_interpreter(monkeypatch, version=(3, 14, 0), free_threaded=True)
    assert native.platform_tag() is None
    _stage_fake_core(tmp_path, "windows-arm64", marker="gil-shim")
    _point_extension_at(tmp_path)

    assert native.load() is False
    assert native.available() is False and native.core() is None
    assert "abi3t requires 3.15+" in (native.reason() or "")


def _load_script_module(relative: str, name: str):
    """Import a standalone script (no package) by path."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


def test_cross_check_platform_tag_agrees_with_the_loader(monkeypatch):
    """``scripts/bench/front/cross_check.py`` duplicates the platform→tag map.

    The duplicate is deliberate (the script must run without the ComfyUI stubs,
    so it cannot import ``py.native``), but it DRIFTED once: ``windows-arm64``
    was missing, so the Rust↔TypeScript tensor-tree cross-check reported "no
    native binary" and skipped on the ARM64 cell instead of failing. Pin the two
    maps to each other for every architecture the project ships — a new platform
    added to the loader without the script (or vice versa) fails here.

    The Windows rows carry the PROCESS-ARCHITECTURE signal as well: the loader
    resolves the Windows tag from ``PROCESSOR_ARCHITECTURE`` /
    ``sysconfig.get_platform()`` because ``platform.machine()`` reports the
    CPU's native architecture there (see ``_force_windows_process_arch``).
    Without it both sides would answer None on a non-Windows host and the
    comparison would be vacuous exactly where the drift matters.

    The FLAVOUR half is pinned too, and that is not a re-run of the same
    fiction: the helper used to mirror only the GIL-build base tags, so on a
    free-threaded interpreter it answered ``<tag>`` while the loader answered
    ``<tag>t`` — a free-threaded build cannot load the plain abi3 binaries,
    the helper's ``import mm_core`` failed, and every tensor-tree pin degraded
    to a skip (measured red on the 3.15t integration cells: native runs #566
    and #569). Both free-threaded branches are asserted here: >=MIN_FT
    routes to ``<tag>t`` (PEP 803 abi3t), below the floor both answer None.
    """
    import platform

    native = _fresh_native()
    cross_check = _load_script_module("scripts/bench/front/cross_check.py", "mmneo_cross_check")
    # (system, platform.machine(), PROCESSOR_ARCHITECTURE, sysconfig build platform)
    cases = [
        ("Linux", "x86_64", None, None),
        ("Linux", "amd64", None, None),
        ("Linux", "aarch64", None, None),
        ("Linux", "arm64", None, None),
        ("Windows", "AMD64", "AMD64", "win-amd64"),
        ("Windows", "AMD64", "x86_64", "win-amd64"),
        ("Windows", "ARM64", "ARM64", "win-arm64"),
        ("Windows", "arm64", "AArch64", "win-arm64"),
        ("Windows", "aarch64", "arm64", "win-arm64"),
        # x64 interpreter EMULATED on ARM64 hardware: the CPU name says ARM64,
        # the process (and the artifact it can import) is x86_64.
        ("Windows", "ARM64", "AMD64", "win-amd64"),
        ("Darwin", "x86_64", None, None),
        ("Darwin", "arm64", None, None),
        # unsupported: both must say None (a supported mapping on one side only
        # is the drift this test exists for)
        ("Windows", "ARMv7", "ARMv7", "win32"),
        ("Windows", "x86", "x86", "win32"),
        ("Linux", "riscv64", None, None),
        ("Plan9", "mips", None, None),
    ]
    for system, machine, process_arch, build_platform in cases:
        monkeypatch.setattr(platform, "system", lambda s=system: s)
        monkeypatch.setattr(platform, "machine", lambda m=machine: m)
        _force_windows_process_arch(monkeypatch, process_arch, build_platform=build_platform)
        loader_tag = native._base_platform_tag()
        assert cross_check._platform_tag() == loader_tag, (system, machine, process_arch)
        # Full platform_tag() equality on the autouse GIL-3.12 baseline ...
        assert cross_check._platform_tag() == native.platform_tag(), (system, machine, process_arch)
        # ... and under BOTH free-threaded fictions (the loader reads its
        # flavour from the same two signals the helper now mirrors).
        for ft_version in ((3, 15, 0), (3, 14, 0)):
            _force_interpreter(monkeypatch, version=ft_version, free_threaded=True)
            assert cross_check._platform_tag() == native.platform_tag(), (
                "free-threaded",
                ft_version,
                system,
                machine,
                process_arch,
            )
        # restore the baseline fiction before the next case
        _force_interpreter(monkeypatch, version=(3, 12, 7))
