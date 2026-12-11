"""Contract tests for ``.github/workflows/web-bundle.yml`` — the committed-bundle writer.

``web/`` is a COMMITTED build artifact (vite's ``outDir``, served by ComfyUI
as-is), and this workflow is the only mechanism that keeps it fresh: it is the
counterpart of ``native.yml``'s ``publish-bin`` for the second write path on
``main``. None of it had an executable test — measured: adding ``web/`` to the
workflow's own trigger paths (a self-trigger loop), widening the job to every
branch, turning the toolchain pins into floating tags, replacing the
shallow-safe push recovery with ``git pull --rebase`` (the exact bug that
killed native run #500) and dropping ``-A`` from ``git add web`` ALL left the
whole suite green.

The invariants pinned here:

1. **the trigger set IS the build input set** — derived mechanically from
   ``vite.config.ts`` (the entry html, every ``fs.*`` file read by a plugin,
   the ``?raw`` asset imports under ``src/``) instead of hand-listed, so a new
   build input cannot be added to the config without the filter noticing.
   ``pyproject.toml`` is a real input (``createWebVersion`` stamps
   ``web/version.yaml``'s ``version`` from ``[project].version``) and was
   missing until this pin existed;
2. **the output is never a trigger** (no self-run loop) and the writer is
   ``main``-only with the least privilege that still lets it push;
3. **the toolchain is byte-identical to ``ci.yml``** — the same pnpm
   (``packageManager``), the same Node version, the same build command;
4. **push recovery walks no history**: fetch + ``reset --hard`` + rebuild +
   re-commit + retry, and the write path is confined to ``web/`` because
   ``native.yml``'s ``publish-bin`` is the other writer to the same branch.

The workflow is parsed as YAML (a step rename or a move fails loudly) and the
shell body is additionally run through ``bash -n``.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess

import pytest
import yaml
from harness import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "web-bundle.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
VITE_CONFIG = REPO_ROOT / "vite.config.ts"
JOB = "publish-web"


def _doc() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(doc: dict) -> dict:
    """The ``on:`` block. YAML 1.1 folds the bare key ``on`` to the boolean
    ``True``, so both spellings have to be accepted."""
    for key in ("on", True):
        if key in doc:
            block = doc[key]
            assert isinstance(block, dict), f"the workflow's trigger block is not a mapping: {block!r}"
            return block
    pytest.fail("web-bundle.yml declares no `on:` block")


def _steps() -> list[dict]:
    return _doc()["jobs"][JOB]["steps"]


def _step(name_fragment: str) -> dict:
    matches = [s for s in _steps() if name_fragment in str(s.get("name", ""))]
    assert len(matches) == 1, f"expected exactly one step matching {name_fragment!r}, found {len(matches)}"
    return matches[0]


def _step_by_uses(fragment: str) -> dict:
    matches = [s for s in _steps() if fragment in str(s.get("uses", ""))]
    assert len(matches) == 1, f"expected exactly one step using {fragment!r}, found {len(matches)}"
    return matches[0]


def _push_script() -> str:
    return _step("Commit & push")["run"]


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
    pytest.skip("bash is required to syntax-check the push step")


# ---------------------------------------------------------------------------
# 1. the paths filter IS the set of files the build reads
# ---------------------------------------------------------------------------
#: Every repository path whose content can change the bundle. The three
#: non-obvious members are derived below (config/entry/asset) instead of being
#: asserted from this literal alone.
PINNED_BUILD_INPUTS = {
    "src/**",
    "assets/HashReverse-Icon/**",
    "index.html",
    "vite.config.ts",
    "postcss.config.js",
    "tsconfig.json",
    "package.json",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "pyproject.toml",
}


def _files_read_by_vite_config() -> set[str]:
    """The repository files a vite plugin opens at build time."""
    config = VITE_CONFIG.read_text(encoding="utf-8")
    return {match.group(1) for match in re.finditer(r"""readFileSync\(\s*['"]([^'"]+)['"]""", config)}


def _bundled_asset_trees() -> set[str]:
    """The ``assets/<tree>`` directories pulled INTO the bundle by ``?raw``.

    Everything else under ``assets/`` is served at runtime by
    ``py/information.py`` (``/model-manager/assets/<name>.svg``) or is README
    media, so it must stay out of the trigger.
    """
    out: set[str] = set()
    for path in pathlib.Path(REPO_ROOT / "src").rglob("*"):
        if path.suffix not in (".ts", ".vue", ".js", ".mjs"):
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"""from\s+['"][^'"]*?(assets/[^/'"]+)/[^'"]*\?raw['"]""", text):
            out.add(match.group(1))
    return out


def _trigger_paths() -> list[str]:
    pushes = _triggers(_doc())["push"]
    if isinstance(pushes, list):  # `on:` collapsed to a bare list of event names
        pytest.fail("web-bundle.yml no longer declares push.paths")
    paths = pushes["paths"]
    assert isinstance(paths, list), f"push.paths is not a list: {paths!r}"
    return paths


def test_the_trigger_paths_are_exactly_the_build_inputs():
    """The filter must cover every file whose change alters ``web/``…

    …and nothing whose change cannot. A missing entry leaves the committed
    bundle stale (and ``ci.yml``'s version-triple test red) after a perfectly
    legitimate push; an over-broad entry makes unrelated commits (the demo
    media under ``assets/demo/``) burn runner minutes and churn bot commits.
    """
    trigger = set(_trigger_paths())
    extra, missing = sorted(trigger - PINNED_BUILD_INPUTS), sorted(PINNED_BUILD_INPUTS - trigger)
    assert trigger == PINNED_BUILD_INPUTS, (extra, missing)
    # the version stamp really is read from pyproject.toml by the build (the
    # reason that entry belongs in the filter at all)
    assert "pyproject.toml" in _files_read_by_vite_config(), _files_read_by_vite_config()
    assert _bundled_asset_trees() == {"assets/HashReverse-Icon"}, _bundled_asset_trees()
    assert any(entry.startswith("assets/HashReverse-Icon") for entry in trigger), sorted(trigger)


def test_the_output_directory_is_not_a_trigger_path():
    """``web/`` is the artifact: a trigger on it is a self-run loop."""
    for entry in _trigger_paths():
        assert not entry.startswith("web"), f"the workflow triggers on its own output: {entry}"


# ---------------------------------------------------------------------------
# 2. writer scoping and least privilege
# ---------------------------------------------------------------------------
def test_the_writer_is_main_only_and_elevates_exactly_contents_write():
    doc = _doc()
    assert doc["jobs"][JOB]["if"] == "github.ref == 'refs/heads/main'"
    assert not doc["permissions"], f"the workflow root must stay zero-privilege: {doc['permissions']}"
    assert doc["jobs"][JOB]["permissions"] == {"contents": "write"}
    # push is scoped to main, so a dev push can never move the committed bundle
    assert _triggers(doc)["push"]["branches"] == ["main"]


def test_the_concurrency_queue_never_cancels_a_half_finished_push():
    """Two rapid frontend merges must serialize; a cancel could die mid-push."""
    block = _doc()["concurrency"]
    assert block["group"] == "web-bundle-${{ github.ref }}"
    assert block["cancel-in-progress"] is False


def test_the_checkout_keeps_credentials_because_it_pushes():
    """publish-bin/size-budget drop credentials; THIS job needs them to push.

    Flipping it to false (the pattern used by the read-only jobs) makes the
    push fail with "could not read Username" — a writer job must say so
    explicitly rather than inherit the hardening by copy-paste.
    """
    checkout = _steps()[0]
    assert "actions/checkout@" in checkout["uses"]
    assert checkout.get("with", {}).get("persist-credentials", True) is not False, checkout.get("with")


def test_every_action_is_pinned_to_a_commit_sha():
    """Same policy as native.yml/ci.yml: floating tags are not allowed here.

    The readable tag lives in the YAML comment (the parser drops it), so the
    raw lines are the authority for that half of the assertion.
    """
    for step in _steps():
        uses = step.get("uses")
        if uses:
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", uses), f"unpinned action in web-bundle.yml: {uses}"
    lines = [line.strip() for line in WORKFLOW.read_text(encoding="utf-8").splitlines() if "- uses:" in line]
    assert lines, "web-bundle.yml no longer uses an action"
    for line in lines:
        assert re.search(r"@([0-9a-f]{40}) # v\d", line), f"floating or unlabelled action reference: {line}"


# ---------------------------------------------------------------------------
# 3. the toolchain must be the one ci.yml uses (byte-identical bundles)
# ---------------------------------------------------------------------------
def _node_versions(workflow: pathlib.Path) -> set[str]:
    text = workflow.read_text(encoding="utf-8")
    return set(re.findall(r"node-version:\s*['\"]?([\w.]+)['\"]?", text))


def test_the_build_toolchain_matches_ci_exactly():
    ci, mine = _node_versions(CI_WORKFLOW), _node_versions(WORKFLOW)
    assert ci and mine and ci == mine, (ci, mine)
    # pnpm comes from package.json's packageManager (passing `version:` as
    # well aborts with ERR_PNPM_BAD_PM_VERSION — see ci.yml's header)
    pnpm = _step_by_uses("pnpm/action-setup")
    assert "version" not in pnpm.get("with", {}), pnpm.get("with")
    # and the build command is the raw vite invocation, not the package.json
    # script (which prepends a redundant `pnpm install --frozen-lockfile`)
    assert _step("Build")["run"].strip() == "pnpm exec vite build"
    assert _step("Install JS dependencies")["run"].strip() == "pnpm install --frozen-lockfile"


def test_the_typecheck_gate_runs_before_the_write_back():
    """publish-bin philosophy: no unverified write to main."""
    names = [str(s.get("name", "")) for s in _steps()]
    gate = next((i for i, n in enumerate(names) if "Typecheck" in n), None)
    write = next(i for i, n in enumerate(names) if "Commit & push" in n)
    assert gate is not None and gate < write, names


# ---------------------------------------------------------------------------
# 4. the push recovery must be shallow-safe and path-confined
# ---------------------------------------------------------------------------
def test_the_push_recovery_resets_and_rebuilds_instead_of_rebasing():
    """native run #500: a depth-1 fetch has no merge-base, so rebase replays
    the grafted root and dies on bogus add/add conflicts. The recovery walks
    NO history: fetch the fresh tip, reset onto it, rebuild, re-commit, retry.
    """
    script = _push_script()
    assert "git fetch origin main" in script
    assert "git reset --hard FETCH_HEAD" in script
    assert "pnpm exec vite build" in script, "the recovery must rebuild from the fresh tip's sources"
    # the shallow-unsafe verbs must never come back
    assert not re.search(r"^\s*git\s+(pull|rebase)\b", script, re.MULTILINE), script
    assert "--force" not in script and "--force-with-lease" not in script, "a forced push can rewrite main"
    # bounded retries, and the give-up is loud
    assert "for attempt in 1 2 3; do" in script
    assert "push failed after 3 attempts" in script
    assert script.rstrip().endswith("exit 1")


def test_the_commit_message_names_the_commit_the_bundle_was_built_from():
    """The first call runs at the checkout, the retry calls at the fresh tip:
    ``git rev-parse --short=7 HEAD`` is what makes the subject true on both."""
    script = _push_script()
    assert "chore(web): rebuild the committed bundle from $(git rev-parse --short=7 HEAD)" in script
    assert script.count("commit_bundle") >= 3, "the message body must stay single-sourced"


def test_the_push_step_stays_confined_to_web():
    """Two writers on main (this job: web/, publish-bin: native/bin/). A write
    outside web/ would let a reset --hard destroy the other writer's work."""
    commands = [
        line.strip() for line in _push_script().splitlines() if line.strip() and not line.strip().startswith("#")
    ]
    staging = re.compile(r"git add (?:-A |-f )?([A-Za-z0-9_./-]+)")
    touched = {m.group(1) for line in commands if (m := staging.match(line))}
    assert touched == {"web"}, touched
    assert not [line for line in commands if "native/bin" in line], commands


def test_the_staging_includes_deletions():
    """vite empties outDir, so the previous build's hashed chunks vanish from
    disk. ``git add web`` (no -A) leaves them in the index — a stale bundle
    plus the stale files, and the diff-based no-op check never fires.
    """
    script = _push_script()
    assert "git add -A web" in script
    assert not re.search(r"^\s*git add web\s*$", script, re.MULTILINE), "stale chunks would survive the rebuild"


def test_the_no_op_path_exits_zero_before_the_commit():
    """Most pushes change nothing in web/ (e.g. a pyproject edit outside the
    version); the step must then succeed without an empty commit."""
    script = _push_script()
    head = script.split("commit_bundle()")[0]
    assert "git diff --cached --quiet" in head
    assert "exit 0" in head


def test_the_push_step_is_valid_bash():
    bash = _bash_executable()
    script = _push_script()
    proc = subprocess.run([bash, "-n", "-"], input=script, text=True, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
