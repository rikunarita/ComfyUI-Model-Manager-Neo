"""The distribution's JOINT contract: every writer and reader of the ten tags.

Windows ARM64 support turned a 4-platform / 8-artifact distribution into a
5-platform / 10-artifact one, and the shape is now spelled out in eight places
that no single test owned:

* ``py/native.py``                       — the loader's platform tags,
* ``scripts/build-native.sh``            — the target case table,
* ``scripts/verify_native_binary.py``    — the closed base-tag world,
* ``native.yml`` publish staging         — the ``targets`` dict,
* ``native.yml`` size-budget             — the shape loop + file-name map,
* ``native.yml`` integration staging     — the ``need=`` file-name map,
* the distribution test modules' own tables (script / recipe / verifier /
  size-budget / publish staging).

A drift between any two of them is the "both ends tested, the JOINT untested"
gap Agent/MEMO.md keeps recording. The set equality was verified by hand
once (that session is in the git history); this file makes it permanent, and
adds the three CI-side pins that hand-check did not cover:

1. every ``verify_native_binary.py <tag> <path>`` invocation names ITS OWN
   artifact (a step pointed at the sibling flavour verifies the wrong file and
   leaves the intended one unchecked — the fail-open family an earlier
   distribution audit fixed),
2. every ARM64 cell installs an ARM64 INTERPRETER (``architecture: arm64`` /
   ``arch: arm64``); without it setup-python falls back to the runner default
   and the cell silently tests x64-under-emulation,
3. the four build jobs upload each of the ten artifacts exactly once, and the
   downstream jobs wait for all four builds.

All of these were measured to be unpinned: flipping ``architecture: arm64`` to
``x64``, re-pointing the ``windows-arm64t`` verification at the GIL binary, or
dropping ``native-build-windows-arm64`` from ``size-budget``'s ``needs`` left
the entire suite green (the only thing that fired was the zizmor line-number
test, and only when the edit happened to shift a line).
"""

from __future__ import annotations

import ast
import fnmatch
import re
import textwrap
import tomllib

import pytest
import yaml
from harness import REPO_ROOT, import_ext

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "native.yml"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-native.sh"

# The shipped shape: 5 platforms x 2 Stable-ABI flavours. Windows keeps the
# plain ``.pyd`` in BOTH flavours (PEP 803), POSIX carries the ABI suffix.
SHAPE = {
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
BASE_TAGS = ("linux-x86_64", "linux-aarch64", "macos-universal2", "windows-x86_64", "windows-arm64")
BUILD_JOBS = (
    "native-build-linux",
    "native-build-macos",
    "native-build-windows",
    "native-build-windows-arm64",
)
ARM64_RUNNER = "windows-11-vs2026-arm"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(job: str) -> list[dict]:
    return _workflow()["jobs"][job]["steps"]


def test_pr_checkout_uses_immutable_head_commit() -> None:
    """Late PR jobs must not depend on the deleted synthetic merge ref."""
    workflow = _workflow()
    env = workflow["env"]
    assert "github.event.pull_request.head.sha" in env["CHECKOUT_REF"]
    assert "github.event.pull_request.head.repo.full_name" in env["CHECKOUT_REPOSITORY"]
    for job_name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            if not step.get("uses", "").startswith("actions/checkout@"):
                continue
            if job_name == "publish-bin":
                # This job pushes back to main and therefore keeps its branch checkout.
                continue
            assert step["with"]["ref"] == "${{ env.CHECKOUT_REF }}", job_name
            assert step["with"]["repository"] == "${{ env.CHECKOUT_REPOSITORY }}", job_name


def _step_script(job: str, name: str) -> str:
    matches = [s for s in _steps(job) if s.get("name") == name]
    assert len(matches) == 1, f"expected exactly one {name!r} step in {job}, found {len(matches)}"
    return matches[0]["run"]


def _shell_case_arms(block: str, variable: str) -> list[tuple[list[str], str]]:
    """The arms of a ``case "<variable>" in ... esac`` block, in source order.

    Only the ``<patterns>) <var>="<value>" ;;`` shape the two staging maps use
    is understood; anything else fails loudly instead of being skipped.
    """
    match = re.search(rf'case "{re.escape(variable)}" in\n(.*?)\n\s*esac', block, re.DOTALL)
    assert match, f"no case block for {variable!r} in:\n{block}"
    arms: list[tuple[list[str], str]] = []
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        arm = re.fullmatch(r'(.+?)\)\s*\w+="([^"]*)"\s*;;', line)
        assert arm, f"unrecognised case arm: {line!r}"
        arms.append(([p.strip() for p in arm.group(1).split("|")], arm.group(2)))
    assert arms, f"empty case block for {variable!r}"
    return arms


def _resolve_case(arms: list[tuple[list[str], str]], value: str) -> str:
    """First matching arm wins — shell ``case`` semantics."""
    for patterns, result in arms:
        if any(fnmatch.fnmatchcase(value, p) for p in patterns):
            return result
    raise AssertionError(f"no case arm matches {value!r}")


# ---------------------------------------------------------------------------
# 1. the ten-tag set, mechanically compared across every writer and reader
# ---------------------------------------------------------------------------
def _loader_tags(monkeypatch) -> set[str]:
    """The loader's five base tags, read from the REAL routing function.

    Only the OS/architecture signals are pinned (no interpreter-version
    fiction), so this stays independent of the host's flavour: the ``t``
    suffix is the loader's documented flavour axis and is applied here.
    """
    import platform

    native = import_ext("native")
    signals = {
        "linux-x86_64": ("Linux", "x86_64", None),
        "linux-aarch64": ("Linux", "aarch64", None),
        "macos-universal2": ("Darwin", "arm64", None),
        "windows-x86_64": ("Windows", "AMD64", "AMD64"),
        "windows-arm64": ("Windows", "ARM64", "ARM64"),
    }
    seen = set()
    for expected, (system, machine, process_arch) in signals.items():
        monkeypatch.setattr(platform, "system", lambda s=system: s)
        monkeypatch.setattr(platform, "machine", lambda m=machine: m)
        if process_arch is None:
            monkeypatch.delenv("PROCESSOR_ARCHITECTURE", raising=False)
        else:
            monkeypatch.setenv("PROCESSOR_ARCHITECTURE", process_arch)
        base = native._base_platform_tag()
        assert base == expected, (system, machine, process_arch, base)
        seen.add(base)
    return {base + suffix for base in seen for suffix in ("", "t")}


def _build_script_tags() -> set[str]:
    text = BUILD_SCRIPT.read_text(encoding="utf-8")
    return set(re.findall(r"^  ([a-z0-9_-]+)\) build_", text, re.MULTILINE))


def _verifier_tags() -> set[str]:
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "mmneo_verify_for_contract", REPO_ROOT / "scripts" / "verify_native_binary.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("mmneo_verify_for_contract", module)
    spec.loader.exec_module(module)
    return {base + suffix for base in module._FORMAT_BY_BASE_TAG for suffix in ("", "t")}


def _publish_targets() -> dict[str, str]:
    """The staging program's ``targets`` dict, read as a literal (not exec'd)."""
    script = _step_script("publish-bin", "Stage the ten platform binaries into native/bin/")
    body = script.split("python3 - <<'PY'", 1)[1].split("\nPY", 1)[0]
    tree = ast.parse(textwrap.dedent(body))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "targets" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("the staging program no longer defines a `targets` dict")


def _size_budget_shape() -> tuple[set[str], dict[str, str]]:
    script = _step_script("size-budget", "Enforce the size budget")
    loop = re.search(r"for tag in ([a-z0-9_ \\\n-]+?); do", script)
    assert loop, "the size-budget shape loop is gone"
    tags = loop.group(1).replace("\\\n", " ").split()
    arms = _shell_case_arms(script, "$tag")
    return set(tags), {tag: _resolve_case(arms, tag) for tag in tags}


def _integration_name_map() -> dict[str, str]:
    script = _step_script("integration", "Stage the artifact under its platform tag")
    arms = _shell_case_arms(script, "${{ matrix.tag }}")
    return {tag: _resolve_case(arms, tag) for tag in SHAPE}


def test_the_ten_tag_shape_agrees_across_every_writer_and_reader(monkeypatch):
    """One distribution, seven spellings — they must be the SAME ten tags.

    The 8 -> 10 artifact migration had to touch all of them; a table left behind
    is invisible until an artifact is missing (publish), mis-named (size
    budget) or routed to the wrong directory (loader).
    """
    expected = set(SHAPE)
    assert _loader_tags(monkeypatch) == expected, "py/native.py"
    assert _build_script_tags() == expected, "scripts/build-native.sh"
    assert _verifier_tags() == expected, "scripts/verify_native_binary.py"
    assert _publish_targets() == SHAPE, "native.yml publish staging"
    size_tags, size_names = _size_budget_shape()
    assert size_tags == expected, "native.yml size-budget tag loop"
    assert size_names == SHAPE, "native.yml size-budget file-name map"
    assert _integration_name_map() == SHAPE, "native.yml integration staging map"


def test_the_distribution_test_tables_match_the_shipped_shape():
    """The tests' own tables are the last spelling — they drift too.

    ``test_build_native_recipe.py`` keeps its expectations as tuples per OS
    family; the tag and file-name columns are the part that must agree with
    the distribution, and the row key must equal the tag column (a row keyed
    by one tag but asserting another would test the wrong recipe).
    """
    import test_build_native_recipe
    import test_build_native_script
    import test_publish_staging
    import test_size_budget
    import test_verify_native_binary

    assert set(test_build_native_script.TARGETS) == set(SHAPE)
    assert test_publish_staging.TARGETS == SHAPE
    assert test_size_budget.TARGETS == SHAPE
    assert dict(test_verify_native_binary._SHIPPED_ARTIFACTS) == {tag: f"{tag}/{name}" for tag, name in SHAPE.items()}
    recipe: dict[str, str] = {}
    for table, tag_column, name_column in (
        (test_build_native_recipe.LINUX_TARGETS, 2, 3),
        (test_build_native_recipe.WINDOWS_TARGETS, 2, 3),
        (test_build_native_recipe.MACOS_TARGETS, 1, 2),
    ):
        for key, row in table.items():
            assert row[tag_column] == key, (key, row)
            recipe[key] = row[name_column]
    assert recipe == SHAPE


# ---------------------------------------------------------------------------
# 2. every verifier invocation names its own artifact
# ---------------------------------------------------------------------------
def test_every_verifier_invocation_names_its_own_artifact():
    """``verify_native_binary.py <tag> <path>`` must be tag/path-consistent.

    The verifier is fail-closed on a mismatch, so a typo turns the step red —
    but pointing BOTH the tag and the path at the sibling artifact (e.g. the
    ``windows-arm64t`` step verifying ``windows-arm64/mm_core.pyd``) passes
    while the abi3t binary is never checked at all. That is the same "the rule
    exists but cannot fire" family as the abi3t forwarder blind spot.
    """
    text = WORKFLOW.read_text(encoding="utf-8")
    invocations = re.findall(r"verify_native_binary\.py\s+(\S+)\s+(\S+)", text)
    assert invocations, "no verifier invocation left in native.yml"

    covered: set[str] = set()
    literal: list[str] = []
    for tag, path in invocations:
        if tag.startswith('"$'):
            continue  # the linux loop, handled below
        assert tag in SHAPE, f"unknown tag in a verifier invocation: {tag}"
        assert path == f"native/bin/{tag}/{SHAPE[tag]}", (tag, path)
        literal.append(tag)
        covered.add(tag)
    assert len(literal) == len(set(literal)), f"a tag is verified twice: {literal}"

    # The linux job verifies its four artifacts in a loop; take the tags from
    # the loop header and check its file-name map the same way.
    linux = _step_script("native-build-linux", "Verify the four linux containers (e_machine + no libpython linkage)")
    loop = re.search(r"for tag in ([a-z0-9_ -]+); do", linux)
    assert loop, "the linux verification loop is gone"
    loop_tags = loop.group(1).split()
    assert len(loop_tags) == len(set(loop_tags)), f"duplicate tag in linux verification loop: {loop_tags}"
    arms = _shell_case_arms(linux, "$tag")
    for tag in loop_tags:
        assert tag in SHAPE, tag
        # the loop's arms interpolate the tag variable into the path
        resolved = _resolve_case(arms, tag).replace("$tag", tag)
        assert resolved == f"native/bin/{tag}/{SHAPE[tag]}", tag
    covered |= set(loop_tags)

    assert covered == set(SHAPE), f"artifacts no CI step verifies: {sorted(set(SHAPE) - covered)}"


# ---------------------------------------------------------------------------
# 3. the ARM64 cells install an ARM64 interpreter
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("job", ["native-build-windows-arm64", "abi3-import-windows-arm64"])
def test_every_arm64_job_pins_an_arm64_interpreter(job):
    """``architecture: arm64`` on EVERY setup-python of the ARM64 jobs.

    setup-python's default is the runner's ``os.arch()``, and an x64 fallback
    is invisible to ``platform.machine()`` on Windows (CPython asks WMI for the
    NATIVE CPU). The interpreter-architecture assertions catch it at runtime,
    but the install itself must be explicit — it is the reason those jobs can
    claim "native ARM64" at all.
    """
    installs = [s for s in _steps(job) if "actions/setup-python@" in s.get("uses", "")]
    assert installs, f"{job} no longer installs Python"
    for step in installs:
        assert step["with"].get("architecture") == "arm64", (job, step["with"])
    assert _workflow()["jobs"][job]["runs-on"] == ARM64_RUNNER


def test_the_integration_matrix_pins_arm64_only_where_it_claims_arm64():
    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    arm64_cells = [c for c in cells if str(c["tag"]).startswith("windows-arm64")]
    assert {c["tag"] for c in arm64_cells} == {"windows-arm64", "windows-arm64t"}
    for cell in cells:
        if str(cell["tag"]).startswith("windows-arm64"):
            assert cell.get("arch") == "arm64", cell
            assert cell["os"] == ARM64_RUNNER, cell
        else:
            # Never force an architecture elsewhere: macos-latest IS arm64 and
            # the action's own default is what those cells want.
            assert "arch" not in cell, cell
    # the x64 Windows build job must not inherit an ARM64 pin either
    for step in _steps("native-build-windows"):
        if "actions/setup-python@" in step.get("uses", ""):
            assert step["with"].get("architecture") != "arm64", step["with"]


# ---------------------------------------------------------------------------
# 4. uploads and job dependencies
# ---------------------------------------------------------------------------
def test_the_build_jobs_build_every_artifact_with_size_gate():
    """Every shipped tag must be built by ``build-native.sh --target <tag> --size-gate``.

    On ``main`` (and PR checkouts), ``native/bin/<tag>/`` already holds
    the previous release's committed binaries, so mutating a build step to
    rebuild the sibling tag (e.g. ``--target windows-arm64`` twice instead of
    ``windows-arm64t``) or dropping ``--size-gate`` would still let the
    verifier, import smoke, upload, size-budget, integration and publish steps
    pass against the stale committed binary. Pinning the build invocations
    per job closes that gap, and pins that every ``<tag>t`` build sits after
    a Python 3.15 setup-python step (PyO3 requires host >= target).
    """
    expected_by_job = {
        "native-build-linux": {"linux-x86_64", "linux-aarch64", "linux-x86_64t", "linux-aarch64t"},
        "native-build-macos": {"macos-universal2", "macos-universal2t"},
        "native-build-windows": {"windows-x86_64", "windows-x86_64t"},
        "native-build-windows-arm64": {"windows-arm64", "windows-arm64t"},
    }
    seen_all: list[str] = []
    for job, expected_tags in expected_by_job.items():
        job_tags: list[str] = []
        python_version: str | None = None
        for step in _steps(job):
            if "actions/setup-python@" in step.get("uses", ""):
                python_version = str(step.get("with", {}).get("python-version", ""))
            run = step.get("run", "")
            for line in run.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if "build-native.sh" not in stripped:
                    continue
                target_match = re.search(r"--target\s+(\S+)", stripped)
                assert target_match, f"{job} calls build-native.sh without --target: {stripped}"
                tag = target_match.group(1)
                assert "--size-gate" in stripped, f"{job} builds {tag} without --size-gate: {stripped}"
                if tag.endswith("t"):
                    assert python_version == "3.15", (
                        f"{job} builds abi3t {tag} under Python {python_version!r} (expected 3.15)"
                    )
                job_tags.append(tag)
                seen_all.append(tag)
        assert len(job_tags) == len(set(job_tags)), f"{job} builds a tag more than once: {job_tags}"
        assert set(job_tags) == expected_tags, (job, job_tags, expected_tags)
    assert len(seen_all) == len(SHAPE) and set(seen_all) == set(SHAPE), seen_all


def test_the_build_jobs_upload_every_artifact_exactly_once():
    """The upload paths are the only route from a build to the shipped set.

    A duplicated path (``windows-arm64`` twice instead of ``windows-arm64t``)
    drops one artifact from the run: size-budget would then fail on the count,
    but the publish job's own staging is what users receive, so the upload
    contract is pinned here directly.
    """
    uploaded: list[str] = []
    for job in BUILD_JOBS:
        for step in _steps(job):
            if "actions/upload-artifact@" in step.get("uses", ""):
                uploaded.extend(step["with"]["path"].split())
    expected = [f"native/bin/{tag}/{name}" for tag, name in SHAPE.items()]
    assert len(uploaded) == len(expected), f"duplicate/extra upload paths: {uploaded}"
    assert sorted(uploaded) == sorted(expected), (uploaded, expected)


@pytest.mark.parametrize("job", ["size-budget", "integration"])
def test_the_downstream_jobs_wait_for_all_four_builds(job):
    needs = _workflow()["jobs"][job]["needs"]
    assert set(needs) == set(BUILD_JOBS), (job, needs)


def test_the_publisher_waits_for_the_artifact_gates_on_main_pushes_only():
    """The write job must not outrun (or bypass a failure in) verification."""
    publisher = _workflow()["jobs"]["publish-bin"]
    assert publisher["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert set(publisher["needs"]) == {
        *BUILD_JOBS,
        "size-budget",
        "integration",
        "abi3-import",
        "abi3-import-windows-arm64",
    }


@pytest.mark.parametrize(
    ("job", "build"),
    [("abi3-import", "native-build-linux"), ("abi3-import-windows-arm64", "native-build-windows-arm64")],
)
def test_the_import_matrices_wait_for_their_own_build(job, build):
    needs = _workflow()["jobs"][job]["needs"]
    needs = [needs] if isinstance(needs, str) else list(needs)
    assert needs == [build], (job, needs)


def test_the_arm64_import_matrix_covers_both_flavours_and_both_315_builds():
    cells = _workflow()["jobs"]["abi3-import-windows-arm64"]["strategy"]["matrix"]["include"]
    assert [(c["python-version"], c["freethreaded"], c["tag"]) for c in cells] == [
        ("3.12", False, "windows-arm64"),
        ("3.14", False, "windows-arm64"),
        ("3.15", False, "windows-arm64t"),
        ("3.15", True, "windows-arm64t"),
    ]


def test_no_workflow_path_writes_an_artifact_under_the_wrong_tag():
    """Every literal ``native/bin/<tag>/<file>`` in native.yml is legal.

    A path is the one thing every job agrees on; a tag/file combination that
    is not in the shipped shape (``windows-arm64t/mm_core.abi3.so``, a typo'd
    ``windows-arm64T``) is a staging or verification step aimed at a file that
    does not exist.
    """
    text = WORKFLOW.read_text(encoding="utf-8")
    pairs = re.findall(r"native/bin/([A-Za-z0-9_-]+)/(mm_core[A-Za-z0-9_.]*)", text)
    assert pairs
    for tag, name in pairs:
        assert tag in SHAPE, f"unknown tag directory in native.yml: {tag}"
        assert name == SHAPE[tag], f"{tag}/{name} is not the shipped file name ({SHAPE[tag]})"


def test_the_linux_import_matrix_covers_both_flavours_and_both_315_builds():
    """The ubuntu ``abi3-import`` matrix is the OTHER half of the load table.

    An abi3t artifact loads on BOTH 3.15 builds, so pointing the 3.15 cells at
    the plain ``linux-x86_64`` tag still imports successfully — the abi3t
    column of the load table would simply never be exercised. The flavour
    assertion (``test_the_abi3_import_cells_assert_the_interpreter_flavour``
    in ``test_distribution.py``) checks the INTERPRETER, not the tag, so the
    pairing has to be pinned here (measured: the swap survived the whole suite).
    """
    cells = _workflow()["jobs"]["abi3-import"]["strategy"]["matrix"]["include"]
    assert [(c["python-version"], c["freethreaded"], c["tag"]) for c in cells] == [
        ("3.12", False, "linux-x86_64"),
        ("3.14", False, "linux-x86_64"),
        ("3.15", False, "linux-x86_64t"),
        ("3.15", True, "linux-x86_64t"),
    ]


# Which uploaded artifact each integration cell must consume. The loader only
# accepts bin/<tag>/, so a cell pointed at another platform's artifact
# stages files under the WRONG tag directory.
_ARTIFACT_BY_TAG = {
    "linux-x86_64": "bin-linux",
    "linux-x86_64t": "bin-linux",
    "macos-universal2": "bin-macos",
    "windows-x86_64": "bin-windows",
    "windows-arm64": "bin-windows-arm64",
    "windows-arm64t": "bin-windows-arm64",
}
_OS_BY_TAG = {
    "linux-x86_64": "ubuntu-latest",
    "linux-x86_64t": "ubuntu-latest",
    "macos-universal2": "macos-latest",
    "windows-x86_64": "windows-latest",
    "windows-arm64": ARM64_RUNNER,
    "windows-arm64t": ARM64_RUNNER,
}


def test_every_integration_cell_pairs_its_tag_with_the_right_artifact_and_os():
    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    assert {c["tag"] for c in cells} == set(_ARTIFACT_BY_TAG), "the integration matrix lost/gained a cell"
    for cell in cells:
        assert cell["artifact"] == _ARTIFACT_BY_TAG[cell["tag"]], cell
        assert cell["os"] == _OS_BY_TAG[cell["tag"]], cell
        # the free-threaded cells are exactly the two `t` ones
        assert bool(cell.get("freethreaded")) == cell["tag"].endswith("t"), cell


# The three legs that run ONLY in the ubuntu GIL cell. Each is a permanent
# gate in its own right (Agent/MEMO.md): the official pip-zipnn
# interoperability gate, the torch reference-writer cross-check and the
# Rust <-> TypeScript wire cross-check. Their `if:` names a matrix tag, so
# pointing them at a tag NO cell has silently disables them — the job stays
# green and the gate simply never runs (measured: all three swaps survived).
_GIL_ONLY_LEGS = {
    "Torch cross-check dependencies (ubuntu GIL cell only)",
    "Tensor-tree wire cross-check (Rust == TypeScript)",
    "Official interoperability gate — cross-validation against pip zipnn (ubuntu GIL cell only)",
}


def test_the_ubuntu_gil_only_legs_are_bound_to_a_cell_that_exists():
    steps = _steps("integration")
    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    gil_cells = [c for c in cells if c["os"] == "ubuntu-latest" and not c.get("freethreaded")]
    assert len(gil_cells) == 1, gil_cells
    gil_tag = gil_cells[0]["tag"]
    assert gil_tag == "linux-x86_64"

    seen = set()
    for step in steps:
        name = step.get("name")
        if name not in _GIL_ONLY_LEGS:
            continue
        seen.add(name)
        condition = step.get("if", "")
        assert condition == f"matrix.tag == '{gil_tag}'", (name, condition)
        # and the tag it names must really be a cell of this matrix
        assert any(c["tag"] == gil_tag for c in cells), (name, condition)
    assert seen == _GIL_ONLY_LEGS, f"a GIL-only leg was renamed or removed: {sorted(_GIL_ONLY_LEGS - seen)}"


# ---------------------------------------------------------------------------
# The integration matrix's interpreter versions (the load-table floors)
# ---------------------------------------------------------------------------
# Which interpreter each integration cell runs is part of the contract: the
# GIL cells pin the abi3-py312 FLOOR (3.12 — the oldest supported interpreter,
# the claim "one binary serves 3.12+") and the `t` cells pin the abi3t floor
# (3.15 free-threaded). A silent drift (3.12 -> 3.14) would keep every cell
# green while the floor claim loses its only full-suite witness — mutation
# measured: the version drift survived until this pin existed.
_PYTHON_VERSION_BY_TAG = {
    "linux-x86_64": "3.12",
    "windows-x86_64": "3.12",
    "windows-arm64": "3.12",
    "macos-universal2": "3.12",
    "windows-arm64t": "3.15",
    "linux-x86_64t": "3.15",
}


def test_every_integration_cell_pins_its_interpreter_version():
    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    assert {c["tag"] for c in cells} == set(_PYTHON_VERSION_BY_TAG)
    for cell in cells:
        assert cell["python-version"] == _PYTHON_VERSION_BY_TAG[cell["tag"]], cell


# ---------------------------------------------------------------------------
# Artifact NAMES: one producer per name, every consumer names a producer
# ---------------------------------------------------------------------------
_UPLOAD_NAME_BY_JOB = {
    "native-build-linux": "bin-linux",
    "native-build-macos": "bin-macos",
    "native-build-windows": "bin-windows",
    "native-build-windows-arm64": "bin-windows-arm64",
}


def test_artifact_names_have_one_producer_and_only_known_consumers():
    """Upload names are the join between the build jobs and every consumer.

    A renamed/colliding upload is red at RUNTIME (upload-artifact refuses a
    duplicate name; download-artifact 404s), but nothing in the suite proved
    the names line up beforehand — a collision mutation (the ARM64 job
    uploading as `bin-windows`) survived the whole suite. Pin: each
    build job uploads EXACTLY its own name; every by-name download in the
    import jobs names a real producer; the integration matrix's `artifact`
    column covers exactly the producer names; the pattern downloads of
    size-budget and publish cover ALL producers and merge them.
    """
    produced: dict[str, str] = {}
    for job in BUILD_JOBS:
        names = [s["with"]["name"] for s in _steps(job) if "actions/upload-artifact@" in s.get("uses", "")]
        assert names == [_UPLOAD_NAME_BY_JOB[job]], (job, names)
        produced[names[0]] = job
    assert len(produced) == len(BUILD_JOBS), "two build jobs share an upload name"

    for job in ("abi3-import", "abi3-import-windows-arm64"):
        for step in _steps(job):
            if "actions/download-artifact@" in step.get("uses", ""):
                assert step["with"]["name"] in produced, (job, step["with"])

    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    # every cell names a real producer AND every producer is consumed (an
    # upload no cell reads would make its build job's output untested)
    assert {c["artifact"] for c in cells} == set(produced), cells

    for job in ("size-budget", "publish-bin"):
        downloads = [s for s in _steps(job) if "actions/download-artifact@" in s.get("uses", "")]
        assert len(downloads) == 1, (job, downloads)
        with_block = downloads[0]["with"]
        assert with_block["pattern"] == "bin-*", (job, with_block)
        assert with_block.get("merge-multiple") is True, (job, with_block)
        for name in produced:
            assert fnmatch.fnmatchcase(name, with_block["pattern"]), (name, with_block)


# ---------------------------------------------------------------------------
# The ARM64 interpreter-assertion step is bound to exactly its cells
# ---------------------------------------------------------------------------
def test_the_integration_arm64_assertion_is_bound_to_exactly_the_arm64_cells():
    """The assertion step's `if:` decides whether the ARM64 cells are gated.

    A renamed/removed step fails loudly elsewhere (test_distribution extracts
    it by name), but WIDENING or re-pointing only the `if:` silently removes
    the interpreter check from the cells that need it: the same
    silent-disable family the GIL-only-legs test above pins, mutation-measured
    as a survivor. Evaluate the condition's prefix against the real matrix:
    it must select EXACTLY the two windows-arm64 cells.
    """
    steps = _steps("integration")
    matches = [s for s in steps if s.get("name") == "Assert the ARM64 cells run on an ARM64 interpreter"]
    assert len(matches) == 1, "the ARM64 assertion step was renamed or removed"
    condition = str(matches[0].get("if", "")).strip()
    binding = re.fullmatch(r"startsWith\(matrix\.tag, '([^']+)'\)", condition)
    assert binding, f"the ARM64 assertion step lost its matrix binding: {condition!r}"
    prefix = binding.group(1)
    cells = _workflow()["jobs"]["integration"]["strategy"]["matrix"]["include"]
    selected = {str(c["tag"]) for c in cells if str(c["tag"]).startswith(prefix)}
    assert selected == {"windows-arm64", "windows-arm64t"}, (prefix, sorted(selected))


# ---------------------------------------------------------------------------
# The abi3-import handshakes pin the loader's api_version range
# ---------------------------------------------------------------------------
def test_the_abi3_import_asserts_match_the_loader_api_range():
    """The CI leg of the api_version four-way sync (Agent/MEMO.md).

    The loader's [MIN, MAX] range is pinned to (6, 6) by test_dtypes, and the
    Rust constant by mm-core's own test — but the abi3-import heredocs'
    `assert mm_core.api_version() == N` was a fourth, UNBOUND spelling: a
    loader bump that forgot the workflow (or vice versa) was only caught by
    the next CI run's red cell. Bind N to the loader constants mechanically.
    """
    native = import_ext("native")
    assert native.MIN_API_VERSION == native.MAX_API_VERSION, "the loader range is not exact"
    expected = f"assert mm_core.api_version() == {native.MAX_API_VERSION}, mm_core.api_version()"
    for job in ("abi3-import", "abi3-import-windows-arm64"):
        script = _step_script(job, "Import the stable-ABI artifact for this flavour")
        assert expected in script, f"{job} no longer pins the built artifact to the loader's api_version"


# ---------------------------------------------------------------------------
# The tensor-tree cross-check leg fails closed on a silent skip
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("identical", "expect_ok"),
    [(True, True), (None, False), (False, False)],
    ids=["ran-and-identical", "skipped-null", "ran-and-differs"],
)
def test_the_cross_check_leg_fails_closed_on_a_silent_skip(tmp_path, identical, expect_ok):
    """Execute the WHOLE tsc step, including its shell-to-Python env binding.

    render-bench treats a cross-check that did not run as a non-failure
    (``gates.rustJsTreeIdentical = null`` and ``passed`` requires only
    ``!== false``) — the documented semantics for LOCAL machines without a
    native binary. In the CI cell that is a silent gate disable. The step
    therefore re-reads the report and requires ``rustJsTreeIdentical is True``.

    Running only the heredoc with CROSSCHECK_JSON injected by the test would
    hide a missing shell ``export``: the real assertion then dies with
    KeyError even after a successful cross-check. Fake npm/node executables
    keep this an execution test of the workflow's actual wiring, not a network
    or benchmark test; the real python3 runs the extracted assertion.
    """
    import os
    import subprocess
    import sys

    from test_integration_staging import _bash_executable

    step = _step_script("integration", "Tensor-tree wire cross-check (Rust == TypeScript)")
    assert "--cross-check" in step, "the leg no longer requests the cross-check"
    assert "CROSSCHECK_JSON=/tmp/front_render_crosscheck.json" in step
    assert '--json-out "$CROSSCHECK_JSON"' in step, "the bench no longer writes the asserted report file"

    # Keep the workflow's commands and assertion verbatim, moving only its
    # absolute scratch paths into this test's temporary directory.
    report_path = tmp_path / "cross-check-report.json"
    step = step.replace("/tmp/mmneo-tsc", (tmp_path / "tsc").as_posix())
    step = step.replace("/tmp/front_render_crosscheck.json", report_path.as_posix())
    script_path = tmp_path / "cross-check-step.sh"
    script_path.write_text(step, encoding="utf-8", newline="\n")

    tools = tmp_path / "tools"
    tools.mkdir()
    node_impl = tmp_path / "fake_node.py"
    node_impl.write_text(
        """import json, os, sys
from pathlib import Path

values = {"true": True, "null": None, "false": False}
identical = values[os.environ["MM_TEST_IDENTICAL"]]
report = {
    "gates": {"rustJsTreeIdentical": identical},
    "tensorTree": {
        "crossCheck": (
            {"ran": True, "identical": identical}
            if identical is not None
            else {"ran": False, "reason": "synthetic skip"}
        )
    },
}
out = Path(sys.argv[sys.argv.index("--json-out") + 1])
out.write_text(json.dumps(report), encoding="utf-8")
""",
        encoding="utf-8",
        newline="\n",
    )
    wrappers = {
        "npm": "#!/bin/sh\nexit 0\n",
        "node": f'#!/bin/sh\nexec "$MM_TEST_PYTHON" "{node_impl.as_posix()}" "$@"\n',
        "python3": '#!/bin/sh\nexec "$MM_TEST_PYTHON" "$@"\n',
    }
    for name, source in wrappers.items():
        executable = tools / name
        executable.write_text(source, encoding="utf-8", newline="\n")
        executable.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '')}",
        "GITHUB_WORKSPACE": str(tmp_path),
        "MM_TEST_PYTHON": sys.executable,
        "MM_TEST_IDENTICAL": {True: "true", None: "null", False: "false"}[identical],
    }
    # In particular, do NOT provide the variable from the test harness: the
    # workflow step itself must export it to the assertion's python3 process.
    env.pop("CROSSCHECK_JSON", None)
    proc = subprocess.run(
        # The runner's real invocation of a `run:` step with NO `shell:` key on
        # Linux: `bash -e <script>` (actions/runner ScriptHandler — see
        # tests/test_integration_staging.py::_run for the same reasoning).
        # `--norc` is added only so a developer's ~/.bashrc cannot interfere.
        [_bash_executable(), "--norc", "-e", str(script_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert (proc.returncode == 0) is expect_ok, (identical, proc.stdout, proc.stderr)
    if expect_ok:
        assert "tensor-tree cross-check: ran, payloads identical" in proc.stdout
    else:
        assert "did not run or did not pass" in proc.stderr, proc.stderr


# ---------------------------------------------------------------------------
# The build jobs' dual-flavour smokes really test BOTH 3.15 flavours
# ---------------------------------------------------------------------------
# Each build job installs a GIL 3.15 (`id: py315`) and a free-threaded 3.15
# (`id: py315t`) and smoke-imports the abi3t artifact under both. The FT leg
# only proves the free-threaded column of the load table if (a) the py315t
# install really requests `freethreaded: true`, (b) the smoke's `$PY315T`
# binds to THAT install's output, and (c) the leg asserts the GIL is disabled
# (an abi3t binary loads on a GIL 3.15 too — without the assert, a silently
# GIL interpreter passes). Mutation-measured: deleting the assert survived
# the whole suite; with the assert deleted, flipping `freethreaded` is
# silent too.
_ABI3T_TAG_BY_BUILD_JOB = {
    "native-build-linux": "linux-x86_64t",
    "native-build-macos": "macos-universal2t",
    "native-build-windows": "windows-x86_64t",
    "native-build-windows-arm64": "windows-arm64t",
}


@pytest.mark.parametrize("job", sorted(_ABI3T_TAG_BY_BUILD_JOB))
def test_the_build_jobs_dual_flavour_smokes_assert_the_free_threaded_leg(job):
    tag = _ABI3T_TAG_BY_BUILD_JOB[job]
    steps = _steps(job)

    # (a) the interpreter installs: py315t IS free-threaded, py315 is NOT
    py315t = [s for s in steps if s.get("id") == "py315t"]
    assert len(py315t) == 1, f"{job}: the py315t setup-python step is gone"
    assert py315t[0]["with"].get("freethreaded") is True, (job, py315t[0]["with"])
    py315 = [s for s in steps if s.get("id") == "py315"]
    assert len(py315) == 1, f"{job}: the py315 setup-python step is gone"
    assert not py315[0]["with"].get("freethreaded"), (job, py315[0]["with"])

    # (b)+(c) exactly one smoke step drives $PY315T; its env binds BOTH
    # interpreters to their own install outputs, and the FT leg asserts the
    # GIL is really disabled while importing from the job's own <tag>t dir
    smokes = [s for s in steps if "PY315T" in str(s.get("run", ""))]
    assert len(smokes) == 1, (job, [s.get("name") for s in smokes])
    smoke = smokes[0]
    env = smoke.get("env", {})
    assert env.get("PY315") == "${{ steps.py315.outputs.python-path }}", (job, env)
    assert env.get("PY315T") == "${{ steps.py315t.outputs.python-path }}", (job, env)
    run = smoke["run"]
    assert "assert not sys._is_gil_enabled()" in run, f"{job}: the FT smoke lost its flavour assertion"
    assert f'PYTHONPATH=native/bin/{tag} "$PY315T"' in run, (job, tag)
    assert f'PYTHONPATH=native/bin/{tag} "$PY315"' in run, (job, tag)


# ---------------------------------------------------------------------------
# 4b. each import matrix downloads the artifact that produces ITS tags
# ---------------------------------------------------------------------------
_BUILD_JOB_BY_IMPORT_JOB = {
    "abi3-import": "native-build-linux",
    "abi3-import-windows-arm64": "native-build-windows-arm64",
}
_ARTIFACT_BY_IMPORT_JOB = {
    "abi3-import": "bin-linux",
    "abi3-import-windows-arm64": "bin-windows-arm64",
}


@pytest.mark.parametrize("job", sorted(_ARTIFACT_BY_IMPORT_JOB))
def test_each_import_matrix_downloads_the_artifact_that_produces_its_tags(job):
    """The download NAME is the join between a matrix's tags and its binaries.

    ``test_artifact_names_have_one_producer_and_only_known_consumers`` proves
    every by-name download names SOME producer — and ``bin-windows`` is a
    producer, so pointing the ARM64 matrix at it passed. The cell then imports
    from ``bin/windows-arm64``, a directory that upload never produced: the job
    goes red at runtime, but the "the load table's columns were proven on the
    artifact this run built" claim was never about those bytes. Mutation-measured:
    re-pointing the ARM64 download at ``bin-windows`` survived the whole suite.
    """
    downloads = [s for s in _steps(job) if "actions/download-artifact@" in s.get("uses", "")]
    assert len(downloads) == 1, (job, downloads)
    with_block = downloads[0]["with"]
    assert with_block.get("name") == _ARTIFACT_BY_IMPORT_JOB[job], (job, with_block)
    assert with_block.get("path") == "bin", (job, with_block)

    build_job = _BUILD_JOB_BY_IMPORT_JOB[job]
    uploaded = {
        path.split("/")[2]
        for step in _steps(build_job)
        if "actions/upload-artifact@" in step.get("uses", "")
        for path in step["with"]["path"].split()
    }
    assert uploaded <= set(SHAPE), (build_job, sorted(uploaded))
    cells = _workflow()["jobs"][job]["strategy"]["matrix"]["include"]
    tags = {str(c["tag"]) for c in cells}
    assert tags, (job, "the matrix lost every cell")
    assert tags <= uploaded, (job, sorted(tags), sorted(uploaded))


# ---------------------------------------------------------------------------
# 5. the GIL import smoke and the import matrices' interpreter bindings
# ---------------------------------------------------------------------------
# The abi3t smokes are pinned above; the GIL (abi3) smoke of each build job and
# the `freethreaded:` input of the two import matrices were NOT. Both are the
# same silent-downgrade family the rest of this file exists for:
#
# * re-pointing a build job's GIL smoke at a sibling tag (`PYTHONPATH=
#   native/bin/windows-x86_64` in the ARM64 job) keeps every other step green —
#   the job still builds, verifies, uploads and publishes windows-arm64, but the
#   "this artifact imports" claim was made about a DIFFERENT file. It only goes
#   red at runtime, on the one runner that cannot load the wrong architecture;
#   the mutation survived the whole suite.
# * pinning `freethreaded: false` in an import matrix keeps the matrix rows (and
#   therefore every matrix-shape test) intact while the free-threaded cell
#   silently becomes a GIL cell — the abi3t artifact loads there too, so only
#   the flavour assertion stands between that cell and a green, unproven run.
_GIL_SMOKE_TAG_BY_BUILD_JOB = {
    "native-build-linux": "linux-x86_64",
    "native-build-macos": "macos-universal2",
    "native-build-windows": "windows-x86_64",
    "native-build-windows-arm64": "windows-arm64",
}


@pytest.mark.parametrize("job", sorted(_GIL_SMOKE_TAG_BY_BUILD_JOB))
def test_the_build_jobs_gil_import_smoke_loads_its_own_artifact(job):
    """The abi3 smoke of each build job must import THAT job's own tag.

    Selected by the exact shape of the invocation (`PYTHONPATH=<dir> python -c
    "import mm_core"` — the abi3t smokes drive `"$PY315"`/`"$PY315T"` instead),
    so a step that imports the sibling flavour's artifact cannot hide in the
    selection.
    """
    tag = _GIL_SMOKE_TAG_BY_BUILD_JOB[job]
    assert SHAPE[tag] == ("mm_core.pyd" if tag.startswith("windows") else "mm_core.abi3.so"), tag
    marker = 'python -c "import mm_core'
    smokes = [s for s in _steps(job) if marker in str(s.get("run", ""))]
    assert len(smokes) == 1, (job, [s.get("name") for s in smokes])
    run = str(smokes[0]["run"])
    assert f"PYTHONPATH=native/bin/{tag} {marker}" in run, (job, tag, run)


@pytest.mark.parametrize("job", ["abi3-import", "abi3-import-windows-arm64"])
def test_the_import_matrices_bind_the_interpreter_to_the_matrix(job):
    """One setup-python per import cell, bound to the matrix row — not pinned.

    `python-version` and `freethreaded` are the two halves of a cell's claim
    ("THIS flavour of THIS CPython loads THIS artifact"). Hard-coding either
    keeps the matrix table — and every matrix-shape test — exactly as it was.
    """
    installs = [s for s in _steps(job) if "actions/setup-python@" in s.get("uses", "")]
    assert len(installs) == 1, (job, installs)
    with_block = installs[0]["with"]
    assert with_block.get("python-version") == "${{ matrix.python-version }}", (job, with_block)
    assert with_block.get("freethreaded") == "${{ matrix.freethreaded }}", (job, with_block)
    assert with_block.get("architecture") == ("arm64" if job.endswith("arm64") else None), (job, with_block)


# ---------------------------------------------------------------------------
# 6. the fuzz surface: every target is declared, seeded and fuzzed by BOTH workflows
# ---------------------------------------------------------------------------
FUZZ_DIR = REPO_ROOT / "native" / "crates" / "znn-codec" / "fuzz"
FUZZ_LONG_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "fuzz-long.yml"


def _fuzz_smoke_targets() -> list[str]:
    """The target list of native.yml's fuzz-smoke ``for t in ...; do`` loop."""
    for step in _steps("fuzz-smoke"):
        match = re.search(r"for t in ([^;]+); do", step.get("run") or "")
        if match:
            return match.group(1).split()
    pytest.fail("native.yml's fuzz-smoke job no longer carries a `for t in ...; do` target loop")


def _fuzz_long_targets() -> list[str]:
    workflow = yaml.safe_load(FUZZ_LONG_WORKFLOW.read_text(encoding="utf-8"))
    return list(workflow["jobs"]["fuzz"]["strategy"]["matrix"]["target"])


def test_every_fuzz_target_is_declared_seeded_and_fuzzed_by_both_workflows():
    """Four spellings of ONE list, hand-synced until now.

    A fuzz target exists in four places that nothing compared:

    * ``fuzz_targets/<name>.rs`` on disk (what ``cargo fuzz`` can build),
    * the ``[[bin]]`` table in ``fuzz/Cargo.toml`` (what it is allowed to build),
    * native.yml's fuzz-smoke ``for t in ...`` loop (the per-push 60 s gate),
    * fuzz-long.yml's ``matrix.target`` (the weekly long-budget gate).

    Adding a target and forgetting a workflow leaves the new hostile-input
    surface with NO continuous fuzzing while every gate stays green - the exact
    "both ends tested, the JOINT untested" gap this file exists for. Measured
    when this pin was added: all four agreed on seven targets, so the drift
    risk was still latent.

    The committed seed corpus is pinned here too, and it was NOT latent: six of
    the seven targets carried committed corpora (6-125 seeds) and the seventh -
    the hostile-WebP decode surface, added as an ADOPTION PRECONDITION for the
    pure-Rust WebP codec - had none. libFuzzer starting from an empty corpus
    with no ``-dict=`` has to synthesise the 12-byte ``RIFF<size>WEBP``
    prologue by chance before it reaches a single line of the bitstream
    decoder, and a rejected magic gives it no coverage gradient to climb: the
    60 s smoke (and even the 3 h budget) would exercise the header rejection
    and never the decoder the precondition was written for.
    """
    on_disk = sorted(path.stem for path in (FUZZ_DIR / "fuzz_targets").glob("*.rs"))
    assert on_disk, "no fuzz targets on disk - every comparison below would pass on an empty set"

    fuzz_toml = tomllib.loads((FUZZ_DIR / "Cargo.toml").read_text(encoding="utf-8"))
    declared = sorted(binary["name"] for binary in fuzz_toml.get("bin", []))
    assert declared == on_disk, f"fuzz/Cargo.toml [[bin]] drift: {sorted(set(declared) ^ set(on_disk))}"

    smoke, long_run = _fuzz_smoke_targets(), _fuzz_long_targets()
    assert sorted(smoke) == on_disk, f"native.yml fuzz-smoke loop drift: {sorted(set(smoke) ^ set(on_disk))}"
    assert sorted(long_run) == on_disk, f"fuzz-long.yml matrix drift: {sorted(set(long_run) ^ set(on_disk))}"
    assert len(smoke) == len(set(smoke)), f"duplicate target in the smoke loop: {smoke}"

    seedless = []
    for target in on_disk:
        corpus = FUZZ_DIR / "corpus" / target
        seeds = [p for p in corpus.glob("*") if p.is_file()] if corpus.is_dir() else []
        if not seeds:
            seedless.append(target)
    assert not seedless, (
        f"fuzz targets with no committed seed corpus: {seedless} - an unseeded libFuzzer run cannot "
        "reach the format's decoder, so the gate is vacuous. Add hand-designed structural seeds "
        "(both a valid container and hostile mutations of it) under fuzz/corpus/<target>/."
    )


# ---------------------------------------------------------------------------
# ci.yml's degraded-platform job: the suite must also run WITHOUT the artifacts
# ---------------------------------------------------------------------------
def _ci_jobs() -> dict:
    import yaml

    return yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]


def _dev_ruff_pin() -> str:
    """The ruff pin from pyproject's `[dependency-groups].dev` — the single
    source `test_the_linter_pin_is_the_same_everywhere_it_is_declared` compares
    every other declaration against. Derived here so this file is not a fourth
    home for the version string.
    """
    with open(REPO_ROOT / "pyproject.toml", "rb") as f:
        group = tomllib.load(f)["dependency-groups"]["dev"]
    pins = [req.split("==")[1] for req in group if req.startswith("ruff==")]
    assert len(pins) == 1, f"pyproject's dev group must pin ruff exactly once: {group}"
    return pins[0]


def test_ci_runs_the_suite_with_the_prebuilt_core_removed():
    """The degraded-platform mode is a DOCUMENTED user-facing configuration
    ("on a platform without a binary … the extension still installs" — the
    READMEs' engine section) and ~170 tests exist to prove it, but NO job used
    to exercise it: dev and main both COMMIT the ten artifacts and native.yml's
    integration job builds one first, so every CI cell ran the artifact mode.

    That blind spot is not theoretical. Measured 2026-12-14: a progress-sequence
    test in `tests/test_upload.py` asserted the artifact-mode event list
    unconditionally and failed the project's documented local no-artifact
    regression run (1 failed / 504 passed / 170 skipped) while every CI job was
    green. This pin keeps the job that closes it wired:

    * the job exists and is not `continue-on-error` (a red degraded mode is a
      real regression, not advice);
    * it actually removes `native/bin` before running pytest — without the
      removal it silently duplicates `verify` and proves nothing;
    * it asserts that the run SKIPPED something, so the mode cannot quietly
      stop being degraded (the loader ignoring the removal, or native/bin
      coming back) and turn the job into a no-op twin of `verify`;
    * its dependency list is the `verify` job's minus the two lint tools, so
      the two jobs cannot drift apart.
    """
    jobs = _ci_jobs()
    job = jobs.get("verify-no-native")
    assert job is not None, f"ci.yml lost the degraded-platform job (jobs: {sorted(jobs)})"
    assert not job.get("continue-on-error"), "the degraded mode must block, not warn"

    steps = job["steps"]
    runs = [step.get("run", "") for step in steps if step.get("run")]
    # "python -m pytest", NOT bare "pytest" — the dependency-install step
    # installs pytest-asyncio and would match first.
    test_step = next((r for r in runs if "python -m pytest" in r), None)
    assert test_step is not None, "the job must run pytest"
    assert re.search(r"rm\s+-rf\s+native/bin", test_step), test_step
    assert "native/bin" in test_step.split("python -m pytest")[0], "the removal must precede the run"
    assert re.search(r"skipped", test_step), "the job must verify the mode really skipped something"
    # GitHub's built-in `shell: bash` is `bash -e` WITHOUT pipefail, so the tee
    # would otherwise mask a pytest failure (see the workflow's own comment).
    assert "set -o pipefail" in test_step, test_step

    install = next(r for r in runs if "uv pip install" in r)
    verify = next(
        (s.get("run", "") for s in jobs["verify"]["steps"] if "uv pip install" in s.get("run", "")),
        None,
    )
    assert verify is not None
    # The two lint tools are removed BY NAME, with the ruff pin DERIVED from
    # pyproject. Spelling `ruff==0.17.5` out here made it a fourth home for the
    # pin that `test_the_linter_pin_is_the_same_everywhere_it_is_declared` does
    # not scan: a bump then left the `.replace()` a no-op and this assertion
    # failed with a message blaming the workflow instead of the stale literal.
    # tests/test_distribution.py now asserts no test file hardcodes a ruff pin.
    lint_tools = (" mypy", f" ruff=={_dev_ruff_pin()}")
    expected = verify.strip()
    for token in lint_tools:
        expected = expected.replace(token, "")
    assert install.strip() == expected.strip(), (
        "the degraded job must install exactly what verify installs minus the lint tools "
        f"\n  verify: {verify}\n  degraded: {install}"
    )


def _job_action_pins(job: dict) -> dict[str, str]:
    """``{action name: full uses ref}`` of one job's steps."""
    return {step["uses"].split("@")[0]: step["uses"] for step in job["steps"] if step.get("uses")}


def _job_python_version(job: dict) -> str | None:
    """The `python-version` input of the job's setup-python step (None if absent)."""
    for step in job["steps"]:
        if str(step.get("uses", "")).startswith("actions/setup-python@"):
            value = (step.get("with") or {}).get("python-version")
            return None if value is None else str(value)
    return None


def test_ci_degraded_job_pins_the_same_toolchain_as_verify():
    """Same interpreter, same SHA-pinned actions as `verify`.

    A drift here (a newer setup-python in one job only) makes the two jobs
    disagree about the environment the suite is proven in, which is the whole
    point of running it twice.

    Both halves are compared PER JOB. The first version of this test read the
    interpreter with a whole-file `re.search`, so it always returned the
    `verify` job's pin and the degraded job could be moved to any other
    Python while the test stayed green — measured 2026-12-14 by setting
    `verify-no-native` to 3.13 (40 passed). Reading the SHA pins per job has
    the same shape of hole the other way round: "every ref is 40 hex
    characters" is satisfied by two jobs pinning two DIFFERENT commits of the
    same action, so the refs are compared by action name.
    """
    jobs = _ci_jobs()
    verify = jobs["verify"]
    degraded = jobs["verify-no-native"]

    # --- the interpreter: identical in both jobs, and the documented one ----
    verify_py = _job_python_version(verify)
    degraded_py = _job_python_version(degraded)
    assert verify_py is not None, "ci.yml lost the verify job's python-version pin"
    assert verify_py == "3.12", f"verify moved off the documented interpreter: {verify_py!r}"
    assert degraded_py == verify_py, (
        f"the degraded job proves the suite on Python {degraded_py!r} while verify proves it "
        f"on {verify_py!r} — the two jobs must not disagree about the environment"
    )

    # --- the actions: same ref per action, and never floating --------------
    verify_pins = _job_action_pins(verify)
    degraded_pins = _job_action_pins(degraded)
    for key, pins in (("verify", verify_pins), ("verify-no-native", degraded_pins)):
        # keys are the action NAMES (the `uses` ref split at the `@`)
        assert any(a == "actions/setup-python" for a in pins), (key, pins)
        assert any(a == "astral-sh/setup-uv" for a in pins), (key, pins)
        for _action, ref in pins.items():
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"unpinned action in {key}: {ref}"
    shared = set(verify_pins) & set(degraded_pins)
    assert shared, "the two jobs share no action at all — the contract test lost its subject"
    for action in sorted(shared):
        assert degraded_pins[action] == verify_pins[action], (
            f"{action} is pinned to {verify_pins[action]!r} in verify but {degraded_pins[action]!r} in verify-no-native"
        )


# ---------------------------------------------------------------------------
# a pipeline must never mask the step's exit code
# ---------------------------------------------------------------------------
def _all_workflows() -> dict[str, dict]:
    return {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    }


@pytest.mark.parametrize("workflow_name", sorted(_all_workflows()))
def test_no_step_pipes_into_tee_without_pipefail(workflow_name: str):
    """``… | tee <log>`` must not become a fail-open on the producer's exit code.

    GitHub's runner invokes a step-level built-in ``bash`` (and the default
    Linux shell) as ``bash -e {0}`` — ``ScriptHandler.cs`` gives ``shell: bash``
    on a step the argument format of ``sh``
    (``GetScriptArgumentsFormat("sh")``), and the
    ``--noprofile --norc -e -o pipefail`` entry in ``_defaultArguments`` is only
    reached for a CUSTOM shell string. ``set -e`` therefore looks at the LAST
    command of a pipeline: ``tee`` always succeeds, so a failing producer passes
    the step. Measured locally (``bash -e`` + ``(exit 3) | tee f`` → the script
    continues, exit 0).

    This is not theoretical here: ``native-build-linux``'s "Build linux-x86_64
    (glibc 2.28 floor, PGO)" step was exactly that until this round. A failed
    ``build-native.sh`` left the checkout's COMMITTED
    ``native/bin/linux-x86_64/mm_core.abi3.so`` in place, every later step of the
    job read that stale file (profile-check finds no missing-function warning in
    a failure log), the artifact uploaded was the previous release's bytes, and
    ``publish-bin`` then had "nothing to commit" — a silent release of stale
    binaries with the whole workflow green.

    The rule is deliberately narrow (pipelines whose right side is ``tee``, i.e.
    logging pipes) so the harmless ones — ``readelf | grep | sort | tail`` inside
    a command substitution, ``curl | tar`` (tar exits 2 on a truncated archive,
    measured), ``find | wc`` — stay out of scope. A ``set … pipefail`` anywhere
    in the step body satisfies it, which is what every other ``tee`` step in
    these workflows already does.
    """
    workflow = _all_workflows()[workflow_name]
    offenders: list[str] = []
    for job_name, job in (workflow.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            run = step.get("run")
            if not run:
                continue
            body = "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))
            if not re.search(r"\|\s*tee\b", body):
                continue
            if re.search(r"^\s*set\s+-[a-z]*o\s+pipefail|\bset\s+-[a-z]*e[a-z]*\b.*pipefail", body, re.MULTILINE):
                continue
            if "pipefail" in body:
                continue
            offenders.append(f"{job_name} :: {step.get('name') or '(unnamed step)'}")
    assert not offenders, (
        "these steps pipe into `tee` without `set -o pipefail`, so tee's exit "
        f"status masks the producer's (see the docstring): {offenders}"
    )
