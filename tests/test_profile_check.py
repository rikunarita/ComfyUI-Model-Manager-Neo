"""Contract tests for ``scripts/pgo/profile_check.py`` — the PGO profile-applied gate.

That script is a **hard** gate of the native distribution: ``native.yml`` runs it
in two jobs (``native-build-linux`` after the shipping PGO build of
``linux-x86_64``, and ``pgo-measure``), and its whole job is to notice when the
``-Cprofile-use`` link silently did nothing. A PGO profile that does not apply
has NO other symptom — the artifact still builds, still passes the size gate,
still imports, and simply ships unoptimized.

It had **no test at all** before this module. Measured by mutation (every
survivor below is a hole this file now closes):

* ``return 1`` -> ``return 0`` on the failure path: the gate reports success for
  a wholesale no-op profile, in BOTH jobs, and the entire suite stayed green;
* ``if total_count == 0`` -> ``!=``: the "the instrumented core was never
  exercised" gate INVERTES — it fails every healthy profile and passes the empty
  one it exists to catch;
* ``ratio >= max_missing_ratio`` -> ``>``: the threshold boundary stops being a
  failure (the calibrated 50 % no-op separator);
* ``total_functions < min_functions`` / ``codec_funcs < min_codec_functions``
  -> ``<=``: the two floors stop binding at their own value;
* ``if __name__ == "__main__"``: the CLI entry, i.e. the exact line CI calls —
  breaking it turns both gate steps into silent no-op successes.

The fixtures model ``llvm-profdata show`` / ``show --all-functions`` output.
Only three things are contractual for the parser and they are what the fixtures
carry: the ``Total functions:`` and ``Total count:`` lines of ``show``, and the
profiled symbol names of ``--all-functions`` (the ``znn_codec`` probe). The
healthy fixture uses the run #106 measurements recorded in the module docstring
(7,618 profiled functions, Total count 1.21e9, 1,052 missing-profile warnings =
13.81 % — the benign fat-LTO/PGO inliner divergence the 50 % threshold was
calibrated against).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest
from harness import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "pgo" / "profile_check.py"
_spec = importlib.util.spec_from_file_location("mmneo_profile_check", _SCRIPT)
assert _spec and _spec.loader
_check = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("mmneo_profile_check", _check)
_spec.loader.exec_module(_check)

# The run #106 measurements (see scripts/pgo/profile_check.py's docstring): the
# shipping release profile (fat LTO + codegen-units=1) legitimately leaves ~13.8%
# of the optimized build's functions without a profile record while the profile
# demonstrably applied.
HEALTHY_FUNCTIONS = 7618
HEALTHY_COUNT = 1_210_345_678
HEALTHY_MISSING = 1052
HEALTHY_CODECS = 4096

#: "the caller did not speak to the optional third input" — distinct from
#: passing ``None`` explicitly, which means "run WITHOUT --all-functions-txt".
_UNSET = object()


def _show(functions: int = HEALTHY_FUNCTIONS, count: int = HEALTHY_COUNT) -> str:
    """``llvm-profdata show merged.profdata`` — the two fields the gate reads."""
    return (
        "---------------------------------------------------------------------------\n"
        "  Profile: /tmp/pgo-prof/merged.profdata\n"
        "---------------------------------------------------------------------------\n"
        "  Instrumentation level: Front end\n"
        f"  Total functions: {functions}\n"
        "  Maximum function count: 460590\n"
        "  Maximum internal block count: 460588\n"
        f"  Total count: {count}\n"
        "  Number of counters: 45678\n"
    )


def _build_log(missing: int) -> str:
    """A ``-Cprofile-use`` build log with ``-pgo-warn-missing-function`` enabled.

    One warning line per function of the OPTIMIZED build that has no profile
    record — the numerator of the missing ratio.
    """
    head = (
        "   Compiling mm-core v0.4.0 (/tmp/native/crates/mm-core)\n"
        "   Compiling znn-codec v0.4.0 (/tmp/native/crates/znn-codec)\n"
    )
    body = "".join(
        f"warning: no profile data available for function _ZN10znn_codec5fse{{h}}{index:040x}\n"
        for index in range(missing)
    )
    return head + body + "    Finished release [optimized] target(s)\n"


def _all_functions(symbols: int, prefix: str = "_ZN10znn_codec5fse") -> str:
    """``llvm-profdata show --all-functions`` — the positive workspace probe.

    ``--all-functions`` appends the profiled symbol list to the same header the
    plain ``show`` dump carries; only the names matter here (the gate counts the
    distinct ``znn_codec`` tokens).
    """
    body = "".join(f"  {1000 + index:12}  {prefix}{index:08x}12decode_symbol\n" for index in range(symbols))
    return _show() + "  Functions:\n" + body


def _run(
    tmp_path,
    *,
    functions: int = HEALTHY_FUNCTIONS,
    count: int = HEALTHY_COUNT,
    missing: int = HEALTHY_MISSING,
    all_functions: str | object | None = _UNSET,
    argv: list[str] | None = None,
) -> int:
    """Write the two (or three) inputs and call ``main()`` the way the CLI does.

    Every knob defaults to the run #106 healthy profile, so a test that varies
    ONE gate cannot trip another one by accident (the ratio's numerator and the
    function floor both move together with the defaults below).
    """
    show_path = tmp_path / "show.txt"
    show_path.write_text(_show(functions, count), encoding="utf-8")
    log_path = tmp_path / "build.log"
    log_path.write_text(_build_log(missing), encoding="utf-8")
    args = [str(show_path), str(log_path)]
    if all_functions is _UNSET:
        # The shipping jobs always pass the dump; make it the default here too.
        all_functions = _all_functions(HEALTHY_CODECS)
    if all_functions is not None:
        path = tmp_path / "allfuncs.txt"
        path.write_text(all_functions, encoding="utf-8")
        args += ["--all-functions-txt", str(path)]
    if argv:
        args += argv
    saved = sys.argv
    sys.argv = ["profile_check.py", *args]
    try:
        return _check.main()
    finally:
        sys.argv = saved


class TestTheHealthyProfilePasses:
    def test_the_measured_healthy_profile_passes(self, tmp_path, capsys):
        code = _run(tmp_path)
        out = capsys.readouterr().out
        assert code == 0, out
        assert "profile-check OK: profile applied" in out
        # The exact measured numbers stay visible in the job summary.
        assert f"profiled functions={HEALTHY_FUNCTIONS}" in out
        assert f"total count={HEALTHY_COUNT}" in out
        assert f"missing-profile warnings={HEALTHY_MISSING}" in out
        assert "13.81%" in out

    def test_the_all_functions_probe_is_optional(self, tmp_path, capsys):
        """Without the dump the codec floor is skipped, not silently zero.

        ``--all-functions-txt`` is optional by design; the gate must not invent a
        codec count of 0 when the flag is absent (that would fail every run for
        a missing optional input).
        """
        code = _run(tmp_path, all_functions=None)
        out = capsys.readouterr().out
        assert code == 0, out
        assert "znn_codec symbols=None" in out

    def test_a_profile_of_this_workspace_passes_the_codec_floor(self, tmp_path, capsys):
        code = _run(tmp_path)
        out = capsys.readouterr().out
        assert code == 0, out
        assert f"znn_codec symbols={HEALTHY_CODECS}" in out


class TestUnparsableInput:
    @pytest.mark.parametrize("show", ["", "no counts here\n", "Total functions: 7618\n", "Total count: 5\n"])
    def test_a_dump_without_both_fields_fails_closed(self, tmp_path, capsys, show):
        """A truncated/foreign ``show`` dump must never read as "profile applied"."""
        show_path = tmp_path / "show.txt"
        show_path.write_text(show, encoding="utf-8")
        log_path = tmp_path / "build.log"
        log_path.write_text(_build_log(HEALTHY_MISSING), encoding="utf-8")
        saved = sys.argv
        sys.argv = ["profile_check.py", str(show_path), str(log_path)]
        try:
            code = _check.main()
        finally:
            sys.argv = saved
        out = capsys.readouterr().out
        assert code == 1, (show, out)
        assert "cannot parse" in out


class TestNoOpSignatures:
    def test_too_few_profiled_functions_fails(self, tmp_path, capsys):
        """Training did not run: the profile covers almost nothing."""
        code = _run(tmp_path, functions=10, missing=1)
        out = capsys.readouterr().out
        assert code == 1, out
        assert "profile covers only 10 functions (< 1000)" in out

    def test_the_function_floor_binds_at_its_own_value(self, tmp_path, capsys):
        """``min_functions`` is a floor, not a strict inequality above it."""
        assert _run(tmp_path, functions=999, missing=1) == 1
        assert _run(tmp_path, functions=1000, missing=1) == 0

    def test_the_function_floor_is_a_parameter(self, tmp_path, capsys):
        code = _run(tmp_path, functions=10, missing=1, argv=["--min-functions", "5"])
        assert code == 0, capsys.readouterr().out

    def test_zero_execution_counts_fail(self, tmp_path, capsys):
        """The instrumented core was loaded but never exercised."""
        code = _run(tmp_path, count=0)
        out = capsys.readouterr().out
        assert code == 1, out
        assert "zero execution counts" in out

    def test_a_single_execution_count_is_enough_for_that_gate(self, tmp_path, capsys):
        """The control: the gate is ``== 0``, so any nonzero count passes it."""
        code = _run(tmp_path, count=1)
        assert code == 0, capsys.readouterr().out

    def test_an_empty_profile_reports_instead_of_dividing_by_zero(self, tmp_path, capsys):
        """``Total functions: 0`` must reach the verdict, not a ZeroDivisionError.

        ``ratio = missing / max(total_functions, 1)`` — the ``1`` floor is what
        keeps an empty merged profile (``llvm-profdata merge`` of a training run
        that produced no counters at all) inside the report contract. Measured:
        ``max(total_functions, 0)`` and ``max(total_functions, 2)`` both survived
        the whole suite, i.e. nothing ever fed a zero-function profile here.
        """
        for missing in (0, 5):
            code = _run(tmp_path, functions=0, count=0, missing=missing)
            out = capsys.readouterr().out
            assert code == 1, (missing, out)
            assert "profile covers only 0 functions (< 1000)" in out, (missing, out)
            assert "zero execution counts" in out, (missing, out)

    def test_a_wholesale_hash_mismatch_fails(self, tmp_path, capsys):
        """Every optimized-build function lacks a profile record = the no-op."""
        code = _run(tmp_path, missing=HEALTHY_FUNCTIONS)
        out = capsys.readouterr().out
        assert code == 1, out
        assert "100.00%" in out and "effectively NOT applied" in out

    def test_the_missing_ratio_threshold_binds_at_its_own_value(self, tmp_path, capsys):
        """``>=`` — exactly 50 % is a failure, one warning below is not."""
        half = HEALTHY_FUNCTIONS // 2
        assert _run(tmp_path, missing=half) == 1
        assert _run(tmp_path, missing=half - 1) == 0

    def test_the_missing_ratio_is_a_parameter(self, tmp_path, capsys):
        """The threshold is the calibration knob, not a hard-coded constant."""
        code = _run(tmp_path, missing=HEALTHY_FUNCTIONS, argv=["--max-missing-ratio", "1.5"])
        assert code == 0, capsys.readouterr().out

    def test_the_ratio_denominator_is_the_profile_not_the_log(self, tmp_path, capsys):
        """The two universes are different and the gate says so.

        ``missing`` counts warnings of the OPTIMIZED build; the denominator is
        the PROFILE's function count. A log with more warnings than the profile
        has functions is a >100 % ratio — it must still fail, not divide by the
        log's own line count.
        """
        code = _run(tmp_path, functions=2000, missing=4000)
        out = capsys.readouterr().out
        assert code == 1, out
        assert "200.00%" in out

    def test_a_foreign_profile_fails_the_workspace_probe(self, tmp_path, capsys):
        """The profile was trained on a different artifact (no znn_codec)."""
        code = _run(tmp_path, all_functions=_all_functions(5000, prefix="_ZN4core3fmt5write"))
        out = capsys.readouterr().out
        assert code == 1, out
        assert "znn_codec symbols=0" in out and "wrong workspace?" in out

    def test_the_codec_floor_binds_at_its_own_value(self, tmp_path, capsys):
        assert _run(tmp_path, all_functions=_all_functions(99)) == 1
        assert _run(tmp_path, all_functions=_all_functions(100)) == 0

    def test_the_codec_floor_is_a_parameter(self, tmp_path, capsys):
        code = _run(tmp_path, all_functions=_all_functions(5), argv=["--min-codec-functions", "5"])
        assert code == 0, capsys.readouterr().out

    def test_the_codec_count_counts_distinct_symbols(self, tmp_path, capsys):
        """The probe counts a SET of symbol names, not occurrences.

        ``llvm-profdata`` lists one row per profiled function, but a merged
        profile can carry the same name from several input profiles; counting
        rows would let a handful of hot symbols impersonate a whole workspace.
        """
        code = _run(
            tmp_path, all_functions=_show() + "  Functions:\n" + "  10  _ZN10znn_codec5fse12decode_symbol\n" * 500
        )
        out = capsys.readouterr().out
        assert code == 1, out
        assert "znn_codec symbols=1" in out

    def test_all_failures_are_reported_together(self, tmp_path, capsys):
        """One run lists every broken gate — a fix-then-rerun loop is the point."""
        code = _run(tmp_path, functions=10, count=0, missing=10, all_functions=_all_functions(0))
        out = capsys.readouterr().out
        assert code == 1, out
        assert "profile covers only 10 functions" in out
        assert "zero execution counts" in out
        assert "wrong workspace?" in out


class TestCommandLineEntryPoint:
    """CI invokes the gate as a PROCESS — that line is the gate.

    ``native.yml`` calls ``python scripts/pgo/profile_check.py <show> <log>
    --all-functions-txt <dump>`` and gates the job on its exit code (piping into
    ``tee -a $GITHUB_STEP_SUMMARY`` in ``pgo-measure``, where ``pipefail`` is
    set explicitly). Everything above calls ``main()`` in-process, so the
    ``if __name__ == "__main__": sys.exit(main())`` tail is otherwise executed by
    nothing: measured, ``if __name__ == ""`` survived the whole suite while it
    turns BOTH gate steps into silent exit-0 no-ops.
    """

    def _inputs(self, tmp_path, *, missing: int = HEALTHY_MISSING) -> list[str]:
        show = tmp_path / "show.txt"
        show.write_text(_show(), encoding="utf-8")
        log = tmp_path / "build.log"
        log.write_text(_build_log(missing), encoding="utf-8")
        funcs = tmp_path / "allfuncs.txt"
        funcs.write_text(_all_functions(HEALTHY_CODECS), encoding="utf-8")
        return [str(show), str(log), "--all-functions-txt", str(funcs)]

    def test_a_healthy_profile_exits_zero_through_the_process(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(_SCRIPT), *self._inputs(tmp_path)], capture_output=True, text=True, timeout=120
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "profile-check OK: profile applied" in proc.stdout

    def test_a_noop_profile_exits_nonzero_through_the_process(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(_SCRIPT), *self._inputs(tmp_path, missing=HEALTHY_FUNCTIONS)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "profile-check FAILED" in proc.stdout

    def test_missing_inputs_exit_nonzero_through_the_process(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(_SCRIPT), str(tmp_path / "absent.txt"), str(tmp_path / "also-absent.log")],
            capture_output=True,
            text=True,
            timeout=120,
        )
        # A crash is still a refusal — the gate must never read as "applied".
        assert proc.returncode != 0, proc.stdout + proc.stderr


class TestReadingTheInputs:
    def test_a_build_log_with_invalid_utf8_is_still_judged(self, tmp_path, capsys):
        """``_read`` decodes with ``errors="replace"``, so a binary-contaminated
        log cannot take the gate down with a UnicodeDecodeError.

        A ``-Cprofile-use`` log is rustc's own stderr teed through the shell; a
        mangled byte must not turn a hard gate into a traceback (which would
        still exit non-zero, but with no verdict line in the job summary).
        """
        show_path = tmp_path / "show.txt"
        show_path.write_text(_show(), encoding="utf-8")
        log_path = tmp_path / "build.log"
        log_path.write_bytes(_build_log(HEALTHY_MISSING).encode("utf-8") + b"\xff\xfe broken byte\n")
        saved = sys.argv
        sys.argv = ["profile_check.py", str(show_path), str(log_path)]
        try:
            code = _check.main()
        finally:
            sys.argv = saved
        out = capsys.readouterr().out
        assert code == 0, out
        assert f"missing-profile warnings={HEALTHY_MISSING}" in out
