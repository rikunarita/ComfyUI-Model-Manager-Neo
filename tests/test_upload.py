"""native-hash path - the upload duplicate-preflight SHA-256 goes native.

``py/upload_hf.py`` used to hash the whole model with a Python ``hashlib`` 1 MiB
loop (``hash_local_file``) inside the Hugging Face / ModelScope duplicate
preflight. The native hash path replaces that with the EXISTING native ``mm_core.hash_file``
(one pass, GIL released, SHA-NI/AVX2) behind ``_sha256_of_file`` - lower-cased
to match the Hub's LFS ``sha256`` - and SPLITS the preflight into a network
stage (``preflight_remote`` on the io pool) and a CPU hash stage (on the cpu
pool). These tests pin:

* the golden contract ``_sha256_of_file == hashlib.sha256(...).hexdigest()``
  and the prebuilt distribution single path: no native core -> a RuntimeError with the
  loader's reason (the transitional Python ``hashlib`` loop was retired
  together with the MM_NATIVE switch);
* ``HfBackend.preflight_remote``'s branches (same-size LFS object -> needs_hash,
  size mismatch / missing target / missing LFS / API error -> None = go);
* the JUNCTION: ``run_hub_upload`` wires preflight_remote ->
  _sha256_of_file -> compare, so a remote sha equal to the local file's sha256
  dedupes the file (``upload_one`` never runs) — and a FAILING hash stage
  degrades to "go" (duplicate detection off, the upload proceeds) instead of
  aborting the task.

No native API was added (``api_version`` is unchanged). The hash-computing
tests skip where no artifact is present (ci.yml's ``verify-no-native`` job —
dev and main both commit the ten artifacts, so ``verify`` runs them for real);
the junction and branch tests run everywhere (the degradation test injects the
failure).
"""

from __future__ import annotations

import hashlib
import io
import os
import types

import pytest
from harness import REPO_ROOT, import_ext


def _reset_native_loader():
    """Point py.native at the repo's bin and clear its attempt state so
    ``core_if_enabled()`` re-probes (the built artifact, when present)."""
    config = import_ext("config")
    config.extension_uri = str(REPO_ROOT)
    native = import_ext("native")
    native._module = None
    native._reason = None
    native._attempted = False
    return native


# ---------------------------------------------------------------------------
# golden: _sha256_of_file == hashlib (both engines)
# ---------------------------------------------------------------------------
def test_sha256_of_file_matches_hashlib(tmp_path):
    """The native single-pass hash, lower-cased, is byte-identical to the
    Python ``hashlib`` digest it replaced (the native-hash path golden gate)."""
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    upload_hf = import_ext("upload_hf")
    data = os.urandom(3 * 1024 * 1024 + 17)  # spans several 1 MiB chunks
    path = tmp_path / "blob.bin"
    path.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()  # lower-case
    assert upload_hf._sha256_of_file(str(path)) == expected


def test_sha256_of_file_raises_without_native(tmp_path, monkeypatch):
    """the prebuilt distribution single path: with no native core the hasher RAISES (the
    transitional Python hashlib loop is gone). The preflight junction degrades
    that to "go" — pinned by
    ``test_run_hub_upload_degrades_to_go_when_the_hash_stage_fails`` — and the
    ModelScope progress-hash caller treats it as best effort."""
    native = _reset_native_loader()
    upload_hf = import_ext("upload_hf")
    monkeypatch.setattr(native, "core_if_enabled", lambda: None)
    data = os.urandom(1024 * 1024 + 3)
    path = tmp_path / "blob.bin"
    path.write_bytes(data)
    with pytest.raises(RuntimeError, match="native core is unavailable"):
        upload_hf._sha256_of_file(str(path))


def test_sha256_of_file_is_lower_case_native_path(tmp_path):
    """The native notation is UPPER-case (py/identify.py); the Hub's LFS sha256
    is lower-case, so _sha256_of_file must lower-case it (a regression here
    would silently defeat every duplicate check)."""
    native = _reset_native_loader()
    upload_hf = import_ext("upload_hf")
    if native.core_if_enabled() is None:
        pytest.skip("native core not built here (fallback is trivially lower-case)")
    path = tmp_path / "blob.bin"
    path.write_bytes(b"neo" * 4096)
    digest = upload_hf._sha256_of_file(str(path))
    assert digest == digest.lower()
    assert digest == hashlib.sha256(b"neo" * 4096).hexdigest()


# ---------------------------------------------------------------------------
# preflight_remote (network stage) branches
# ---------------------------------------------------------------------------
def _fake_api(sha, size, rfilename="m.safetensors"):
    sibling = types.SimpleNamespace(
        rfilename=rfilename,
        lfs=types.SimpleNamespace(sha256=sha, size=size),
        size=size,
    )
    info = types.SimpleNamespace(siblings=[sibling])
    return types.SimpleNamespace(model_info=lambda **_kw: info)


def test_preflight_remote_needs_hash_on_a_same_size_lfs_object():
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")
    api = _fake_api("a" * 64, 100)
    remote = backend.preflight_remote(api, "owner/repo", "m.safetensors", 100)
    assert remote == {
        "needs_hash": True,
        "remote_sha": "a" * 64,
        "url": "https://huggingface.co/owner/repo/blob/main/m.safetensors",
    }


def test_preflight_remote_goes_on_size_mismatch_missing_target_or_no_lfs():
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")
    # size mismatch -> go (None)
    assert backend.preflight_remote(_fake_api("a" * 64, 100), "owner/repo", "m.safetensors", 101) is None
    # a different file in the repo -> target not found -> go
    assert backend.preflight_remote(_fake_api("a" * 64, 100), "owner/repo", "other.safetensors", 100) is None
    # no LFS metadata -> go
    no_lfs = types.SimpleNamespace(siblings=[types.SimpleNamespace(rfilename="m.safetensors", lfs=None, size=100)])
    api = types.SimpleNamespace(model_info=lambda **_kw: no_lfs)
    assert backend.preflight_remote(api, "owner/repo", "m.safetensors", 100) is None


def test_preflight_remote_swallows_api_errors():
    """A failing model_info degrades to 'go' (None), never raises - the upload
    proceeds and the Hub decides, exactly as the pre-native-hash path preflight did."""
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")

    def boom(**_kw):
        raise RuntimeError("network down")

    api = types.SimpleNamespace(model_info=boom)
    assert backend.preflight_remote(api, "owner/repo", "m.safetensors", 100) is None


# ---------------------------------------------------------------------------
# junction: run_hub_upload dedupes through the split preflight
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_run_hub_upload_dedupes_via_the_split_preflight(tmp_path, monkeypatch):
    """The JUNCTION: run_hub_upload must wire preflight_remote
    (network, io pool) -> _sha256_of_file (hash, cpu pool) -> compare. A remote
    LFS sha equal to the local file's sha256 dedupes the file, so upload_one is
    never called and the task completes as 'skipped'/'deduplicated'."""
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    data = os.urandom(2 * 1024 * 1024 + 5)
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    size = len(data)

    uploaded: list[str] = []

    class FakeBackend(upload_hf.HfBackend):
        streams_upload_progress = True

        def make_api(self, token):
            return _fake_api(sha, size)

        def ensure_repo(self, api, repo_id, private):
            return False

        def upload_one(self, api, payload, in_repo):
            uploaded.append(in_repo)
            return (size, False)

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}/blob/main/{in_repo}"

    backend = FakeBackend("tok", "owner/repo")
    await upload_hf.run_hub_upload(
        task_id="t-dedup",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=backend,
    )
    assert uploaded == [], "a byte-identical remote object must be deduped (no transfer)"
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["deduplicated"] is True
    assert complete[0]["skipped"] is True
    assert complete[0]["transferredBytes"] == 0.0


@pytest.mark.asyncio
async def test_run_hub_upload_transfers_when_the_hash_differs(tmp_path, monkeypatch):
    """Complement of the dedup junction: a same-SIZE remote object whose sha
    differs must NOT dedupe - the hash stage runs and the transfer proceeds."""
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    async def fake_send_json(event, data, sid=None):
        return None

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    data = os.urandom(1024 * 1024 + 11)
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    size = len(data)

    uploaded: list[str] = []

    class FakeBackend(upload_hf.HfBackend):
        streams_upload_progress = True

        def make_api(self, token):
            return _fake_api("f" * 64, size)  # same size, DIFFERENT sha

        def ensure_repo(self, api, repo_id, private):
            return False

        def upload_one(self, api, payload, in_repo):
            uploaded.append(in_repo)
            return (size, False)

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}/blob/main/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-transfer",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=FakeBackend("tok", "owner/repo"),
    )
    assert uploaded == ["m.safetensors"], "a differing hash must proceed to transfer"


@pytest.mark.asyncio
async def test_run_hub_upload_degrades_to_go_when_the_hash_stage_fails(tmp_path, monkeypatch):
    """JUNCTION parity (the comment in run_hub_upload promises it): the pre-native-hash
    preflight caught a hash failure inside its OWN try/except and degraded to
    "go" (skip duplicate detection, still upload). Now that the hash is a
    separate cpu-pool stage, a failing ``_sha256_of_file`` (unreadable file,
    native panic-guard, disk error) must NOT abort the upload - the file
    transfers and the Hub decides. Removing the ``except -> go`` degradation
    in run_hub_upload fails this test.
    """
    _reset_native_loader()
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    def boom(_path):
        raise OSError("hash stage on fire")

    monkeypatch.setattr(upload_hf, "_sha256_of_file", boom)

    data = os.urandom(512 * 1024 + 7)
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    size = len(data)

    uploaded: list[str] = []

    class FakeBackend(upload_hf.HfBackend):
        streams_upload_progress = True

        def make_api(self, token):
            return _fake_api(sha, size)  # same size AND sha -> needs_hash=True

        def ensure_repo(self, api, repo_id, private):
            return False

        def upload_one(self, api, payload, in_repo):
            uploaded.append(in_repo)
            return (size, False)

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}/blob/main/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-hashfail",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=FakeBackend("tok", "owner/repo"),
    )
    assert uploaded == ["m.safetensors"], "a hash failure degrades to 'go' - the upload proceeds"
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["deduplicated"] is False
    assert not any(ev == "hf_upload_error" for ev, _ in sent), "the degradation must not surface an error"


class _ExecutorRecorder:
    """Duck-typed executor that records what was submitted where and defers
    to the real pool, so run_in_executor keeps its semantics."""

    def __init__(self, real_factory):
        self._real_factory = real_factory
        self.calls: list[str] = []

    def submit(self, fn, *args):
        self.calls.append(getattr(fn, "__name__", repr(fn)))
        return self._real_factory().submit(fn, *args)

    def __getattr__(self, name):
        return getattr(self._real_factory(), name)


@pytest.mark.asyncio
async def test_run_hub_upload_keeps_hash_on_the_cpu_pool_and_net_on_the_io_pool(tmp_path, monkeypatch):
    """Junction pool semantics: the split preflight must keep its documented
    pools - the NETWORK stage (preflight_remote / transfer) on the io pool,
    the CPU hash stage on the cpu pool. A swap keeps every behavioural test
    green (both pools run the same call), so the wiring itself is pinned here
    by recording which executor each closure was submitted to. The cosmetic
    ModelScope hash pass (streams_upload_progress False) is CPU work too and
    must not slide back onto the io pool.
    """
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    async def fake_send_json(event, data, sid=None):
        return None

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    data = os.urandom(512 * 1024 + 13)
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    size = len(data)

    cpu = _ExecutorRecorder(utils.cpu_executor)
    io = _ExecutorRecorder(utils.io_executor)
    monkeypatch.setattr(utils, "cpu_executor", lambda: cpu)
    monkeypatch.setattr(utils, "io_executor", lambda: io)

    class FakePoolBackend(upload_hf.HfBackend):
        streams_upload_progress = True

        def make_api(self, token):
            # same size, DIFFERENT sha -> "go": the transfer leg must run too
            return _fake_api("e" * 64, size)

        def ensure_repo(self, api, repo_id, private):
            return False

        def upload_one(self, api, payload, in_repo):
            return (size, False)

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}/blob/main/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-pools-hf",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=FakePoolBackend("tok", "owner/repo"),
    )
    assert "hash_local_file" in cpu.calls, "the hash stage must be submitted to the cpu pool"
    assert "hash_local_file" not in io.calls, "the hash stage must not run on the io pool"
    assert "_preflight_remote" in io.calls, "the network preflight runs on the io pool"
    assert "_transfer" in io.calls, "the transfer runs on the io pool"

    # ModelScope-shaped backend (no streaming progress callbacks): the explicit
    # cosmetic hash pass stays on the cpu pool as well.
    cpu.calls.clear()
    io.calls.clear()

    class FakeOpaquePoolBackend(FakePoolBackend):
        streams_upload_progress = False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            return None

    await upload_hf.run_hub_upload(
        task_id="t-pools-ms",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=FakeOpaquePoolBackend("tok", "owner/repo"),
    )
    assert "hash_local_file" in cpu.calls, "the cosmetic hash pass is CPU work too"
    assert "hash_local_file" not in io.calls


@pytest.mark.asyncio
async def test_run_hub_upload_surfaces_a_failing_ensure(tmp_path, monkeypatch):
    """Junction error contract (the split-preflight BUG FIX): a repository
    ensure() failure (auth revoked mid-session, bad namespace, rate limit)
    happens BEFORE the first transfer stage, so without the preflight guard it
    escaped silently through the pool wrapper - the task stayed "running" and
    the dialog spun forever. The guard must apply the SAME contract as a
    transfer failure: bookkeeping flips to error, an `hf_upload_error` event
    surfaces, the task is forgotten, and the exception still propagates to the
    pool (which only logs it)."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    path = tmp_path / "m.safetensors"
    path.write_bytes(b"neo" * 64)

    class FakeEnsureFailBackend(upload_hf.HubUploadBackend):
        provider = "hf"

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            raise RuntimeError("Repository creation failed: bad namespace")

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            raise AssertionError("preflight must not run once ensure failed")

        def upload_one(self, api, payload, in_repo):
            raise AssertionError("no transfer may happen on an ensure failure")

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}"

    task_id = "t-ensurefail"
    upload_hf.HF_UPLOAD_TASKS[task_id] = {"status": "running"}
    with pytest.raises(RuntimeError, match="bad namespace"):
        await upload_hf.run_hub_upload(
            task_id=task_id,
            token="tok",
            files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
            repo_id="owner/repo",
            path_in_repo="m.safetensors",
            private=False,
            total_size=path.stat().st_size,
            backend=FakeEnsureFailBackend(),
        )
    errors = [d for ev, d in sent if ev == "hf_upload_error"]
    assert errors, "an ensure failure must surface as hf_upload_error, not die silently"
    assert "bad namespace" in errors[0]["error"]
    assert task_id not in upload_hf.HF_UPLOAD_TASKS, "a failed task must not linger as running"


@pytest.mark.asyncio
async def test_run_hub_upload_surfaces_a_failing_transfer(tmp_path, monkeypatch):
    """Transfer-stage error contract — the TEMPLATE the preflight-stage guard
    (``test_run_hub_upload_surfaces_a_failing_ensure``) was modelled on. A
    mutation probe (2026-12-10 audit) removed the whole try/except around the
    ``_transfer`` executor call and the ENTIRE suite stayed green: the contract
    was documented in the preflight test's docstring but pinned nowhere. An
    ``upload_one`` failure (token revoked mid-transfer, hub 5xx, network drop)
    must flip the bookkeeping to error BEFORE the event fires, surface
    ``hf_upload_error``, forget the task, and still re-raise to the pool
    wrapper (which only logs it)."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    task_id = "t-transferfail"
    sent: list[tuple] = []
    status_at_event: list = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))
        if event == "hf_upload_error":
            entry = upload_hf.HF_UPLOAD_TASKS.get(task_id)
            status_at_event.append(entry.get("status") if entry is not None else None)

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    path = tmp_path / "m.safetensors"
    path.write_bytes(b"neo" * 64)

    class FakeTransferFailBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            return None  # "go": no hash stage, straight to the transfer

        def upload_one(self, api, payload, in_repo):
            raise RuntimeError("transfer exploded")

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}"

    upload_hf.HF_UPLOAD_TASKS[task_id] = {"status": "running"}
    with pytest.raises(RuntimeError, match="transfer exploded"):
        await upload_hf.run_hub_upload(
            task_id=task_id,
            token="tok",
            files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
            repo_id="owner/repo",
            path_in_repo="m.safetensors",
            private=False,
            total_size=path.stat().st_size,
            backend=FakeTransferFailBackend(),
        )
    errors = [d for ev, d in sent if ev == "hf_upload_error"]
    assert errors, "a transfer failure must surface as hf_upload_error, not die silently"
    assert "transfer exploded" in errors[0]["error"]
    assert status_at_event == ["error"], "the bookkeeping must flip to error BEFORE the event fires"
    assert task_id not in upload_hf.HF_UPLOAD_TASKS, "a failed task must not linger as running"
    assert not any(ev == "hf_upload_complete" for ev, _ in sent), "a failed transfer never completes"


@pytest.mark.asyncio
async def test_the_hash_stage_announces_both_of_its_phase_boundaries(tmp_path, monkeypatch):
    """The native-hash progress deliverable: replacing the Python 1 MiB hashlib
    loop with
    ONE native ``hash_file`` call removed the per-chunk reporting, so the
    contract became a PHASE-LEVEL one - the hash stage announces itself at its
    start (0 bytes) and at its end (``file_size``) with ``phase == "hash"``,
    which is what lets the UI say "hashing" instead of sitting on a motionless
    bar for the ~8 s a 10 GB model takes. Dropping either boundary keeps every
    dedup/transfer test green, so the event sequence itself is pinned here."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    # a hash stage that runs but does NOT match the remote sha: both the hash
    # phase and the transfer phase must be observable in one run
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: "a" * 64)

    path = tmp_path / "m.safetensors"
    path.write_bytes(b"neo" * 4096)
    size = path.stat().st_size

    class PhaseBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            return {"needs_hash": True, "remote_sha": "f" * 64, "url": "https://huggingface.co/x"}

        def upload_one(self, api, payload, in_repo):
            return (size, False)

        def file_url(self, repo_id, in_repo):
            return "https://huggingface.co/x"

    await upload_hf.run_hub_upload(
        task_id="t-phase",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=PhaseBackend(),
    )
    progress = [d for ev, d in sent if ev == "update_hf_upload_progress"]
    hash_events = [d for d in progress if d["phase"] == upload_hf.PHASE_HASH]
    assert [d["uploadedSize"] for d in hash_events] == [0.0, float(size)], (
        f"the hash stage must report its start (0) and end (file_size) boundaries, got {hash_events}"
    )
    assert any(d["phase"] == upload_hf.PHASE_UPLOAD for d in progress), "the transfer phase follows"


@pytest.mark.asyncio
async def test_a_hub_side_oid_skip_is_reported_skipped_but_not_deduplicated(tmp_path, monkeypatch):
    """``deduplicated`` means "our own preflight proved the bytes already exist
    in the repository"; ``skipped`` only means "nothing transferred and the hub
    declined to commit". Collapsing the two (dropping the
    ``skipped_count == 0 and dup_count > 0`` condition from ``deduplicated``)
    tells the user their file was byte-identical to the remote one when all we
    actually observed is an unchanged commit oid."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    path = tmp_path / "m.safetensors"
    path.write_bytes(b"neo" * 2048)
    size = path.stat().st_size

    class OidSkipBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            return None  # no duplicate detected up front

        def upload_one(self, api, payload, in_repo):
            return (0, True)  # nothing transferred, the commit oid did not move

        def file_url(self, repo_id, in_repo):
            return "https://huggingface.co/x"

    await upload_hf.run_hub_upload(
        task_id="t-oidskip",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=OidSkipBackend(),
    )
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete, "the completion event must be sent"
    assert complete[0]["skipped"] is True
    assert complete[0]["skippedCount"] == 1
    assert complete[0]["deduplicated"] is False, "a hub-side oid skip is NOT a content-level dedup"
    assert complete[0]["transferredBytes"] == 0.0


@pytest.mark.asyncio
async def test_a_mixed_batch_that_transferred_nothing_is_not_reported_as_skipped(tmp_path, monkeypatch):
    """``no_transfer`` requires that EVERY file is accounted for as duplicate or
    oid-skipped - "no bytes travelled" alone is not enough. A batch where one
    file dedupes and another one really is committed (a hub that reports 0
    transferred bytes, e.g. the LFS null-action retry path) must still come
    back as a plain completion; dropping the count condition reports the whole
    upload as skipped and the user believes nothing was published."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: "d" * 64)

    a = tmp_path / "a.safetensors"
    a.write_bytes(b"aaa" * 1024)
    b = tmp_path / "b.safetensors"
    b.write_bytes(b"bbb" * 1024)
    total = a.stat().st_size + b.stat().st_size

    uploaded: list[str] = []

    class MixedBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            if in_repo == "a.safetensors":
                return {"needs_hash": True, "remote_sha": "d" * 64, "url": "https://huggingface.co/a"}
            return None

        def upload_one(self, api, payload, in_repo):
            uploaded.append(in_repo)
            return (0, False)  # committed, but the wrapper counted no bytes

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-mixed",
        token="tok",
        files=[
            {"local_path": str(a), "path_in_repo": "a.safetensors"},
            {"local_path": str(b), "path_in_repo": "b.safetensors"},
        ],
        repo_id="owner/repo",
        path_in_repo="models",
        private=False,
        total_size=total,
        backend=MixedBackend(),
    )
    assert uploaded == ["b.safetensors"], "only the non-duplicate file transfers"
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["fileCount"] == 2
    assert complete[0]["skipped"] is False, "a batch that really committed something is not 'skipped'"
    assert complete[0]["deduplicated"] is False
    assert complete[0]["skippedCount"] == 0


def test_progress_file_keeps_the_high_water_mark_of_ranged_reads(tmp_path):
    """``_ProgressFile.transferred_bytes`` feeds the completion event's
    ``transferredBytes`` and the ``no_transfer`` / ``deduplicated`` decision, so
    it must be a HIGH-WATER MARK: an LFS multipart transfer reads byte ranges
    out of order (``tell()`` is not monotonic across them), and a plain
    assignment would let a late low-range read erase the bytes an earlier high
    range had already sent - reporting "nothing transferred" for a full
    upload. Also pins that the HASHING pass (the first sequential read to EOF)
    reports nothing at all: its progress is the caller's phase-level report."""
    upload_hf = import_ext("upload_hf")
    path = tmp_path / "blob.bin"
    path.write_bytes(bytes(1024))
    reports: list[tuple[int, int, str]] = []
    payload = upload_hf._ProgressFile(str(path), lambda sent, total, phase: reports.append((sent, total, phase)))
    try:
        while payload.read(128):
            pass
        assert payload.transferred_bytes == 0
        assert reports == [], "the hashing pass must not emit transfer progress"

        payload.seek(512)
        assert len(payload.read(128)) == 128  # -> 640, and flips the phase to UPLOAD
        payload.seek(896)
        assert len(payload.read(128)) == 128  # -> 1024
        payload.seek(0)
        assert len(payload.read(128)) == 128  # -> 128: a plain assignment would regress here
        assert payload.transferred_bytes == 1024
        assert reports[0] == (0, 1024, upload_hf.PHASE_UPLOAD), "the transfer announces its own start"
    finally:
        payload.close()


def test_progress_file_notify_emits_the_exact_boundaries(tmp_path):
    """``notify()`` is the manual progress boundary for hubs that consume the
    payload OPAQUELY (modelscope_hub reads the file-like into bytes before
    transferring, so ``read()`` never sees the transfer pass —
    ``MsBackend.upload_one`` reports exactly two honest boundaries through
    it: "transfer starting" and "transfer finished"). A neutered ``notify``
    silently freezes the ModelScope dialog on the hash pass's 100% while the
    transfer is still running — and no read-path test can see it, because the
    method exists precisely for the reads that never come."""
    upload_hf = import_ext("upload_hf")
    path = tmp_path / "blob.bin"
    path.write_bytes(b"neo" * 2048)

    events: list[tuple[int, int, str]] = []
    with upload_hf._ProgressFile(str(path), lambda s, t, p: events.append((s, t, p))) as payload:
        assert payload.size == 6144, "the size property is the file's byte count"
        payload.notify(0, payload.size, upload_hf.PHASE_UPLOAD)
        payload.notify(payload.size, payload.size, upload_hf.PHASE_UPLOAD)
    assert events == [
        (0, 6144, upload_hf.PHASE_UPLOAD),
        (6144, 6144, upload_hf.PHASE_UPLOAD),
    ], "notify() must forward the exact boundaries to the progress callback"


# ---------------------------------------------------------------------------
# _ProgressFile: the per-chunk transfer report itself
# ---------------------------------------------------------------------------
def test_progress_file_reports_every_read_of_the_transfer_pass(tmp_path):
    """``read()`` is the ONLY progress source for a streaming hub
    (``huggingface_hub`` pushes the payload through it), so each read of the
    transfer pass must report its position. The high-water test above reads the
    wrapper purely to check ``transferred_bytes`` and asserts only ``reports[0]``
    — deleting the ``_on_progress`` call kept the whole suite green while the
    upload dialog lost every intermediate update (a bar stuck at 0 until the
    completion event). Pins the sequence, not just the first element, and pins
    that the total is the FILE size on every report."""
    upload_hf = import_ext("upload_hf")
    path = tmp_path / "blob.bin"
    path.write_bytes(bytes(512))
    reports: list[tuple[int, int, str]] = []
    payload = upload_hf._ProgressFile(str(path), lambda s, t, p: reports.append((s, t, p)))
    try:
        while payload.read(128):
            pass
        assert reports == [], "the hashing pass reports nothing"
        payload.seek(0)
        assert len(payload.read(128)) == 128
        assert len(payload.read(256)) == 256
        assert len(payload.read(128)) == 128
        assert reports == [
            (0, 512, upload_hf.PHASE_UPLOAD),  # the transfer announces its start
            (128, 512, upload_hf.PHASE_UPLOAD),
            (384, 512, upload_hf.PHASE_UPLOAD),
            (512, 512, upload_hf.PHASE_UPLOAD),
        ], f"every read of the transfer pass must report its position, got {reports}"
    finally:
        payload.close()


# ---------------------------------------------------------------------------
# HfBackend.upload_one — the real Hugging Face transfer leg
# ---------------------------------------------------------------------------
class _HfApiStub:
    """Minimal ``HfApi`` stand-in for ``HfBackend.upload_one``.

    The read pattern mirrors the real client, because ``_ProgressFile``'s
    hashing-pass / transfer-pass split depends on it: ``huggingface_hub``'s
    ``UploadInfo.from_fileobj`` (lfs.py) does ``read(512) -> seek(0) ->
    sha_fileobj (to EOF) -> tell() -> seek(0)`` for EVERY addition, and the
    send pass reads the payload again. The wrapper treats the first read after
    that EOF+rewind as the start of the transfer — so a stub that reads once
    would model the hub incorrectly and report 0 bytes for a full upload.
    """

    def __init__(self, head_sha=None, oid=None, raise_on_upload=None):
        self._head_sha = head_sha
        self._oid = oid
        self._raise = raise_on_upload
        self.uploaded_path = None
        self.sent_bytes = 0

    def repo_info(self, **_kw):
        if self._head_sha is None:
            raise RuntimeError("repo_info unavailable")
        return types.SimpleNamespace(sha=self._head_sha)

    @staticmethod
    def _drain(fileobj) -> int:
        fileobj.seek(0, io.SEEK_SET)
        total = 0
        while True:
            chunk = fileobj.read(65536)
            if not chunk:
                break
            total += len(chunk)
        return total

    def upload_file(self, path_or_fileobj, path_in_repo, **_kw):
        if self._raise is not None and not isinstance(path_or_fileobj, str):
            raise self._raise
        if isinstance(path_or_fileobj, str):
            # the retry path hands over a plain filesystem path
            with open(path_or_fileobj, "rb") as f:
                self.sent_bytes = len(f.read())
        else:
            path_or_fileobj.read(512)  # UploadInfo sample
            self._drain(path_or_fileobj)  # the sha256 pass
            self.sent_bytes = self._drain(path_or_fileobj)  # the send pass
        self.uploaded_path = path_or_fileobj
        return types.SimpleNamespace(oid=self._oid)


def _payload_for(tmp_path, data: bytes, reports: list | None = None):
    upload_hf = import_ext("upload_hf")
    path = tmp_path / "blob.bin"
    path.write_bytes(data)
    sink = reports if reports is not None else []
    return upload_hf._ProgressFile(str(path), lambda s, t, p: sink.append((s, t, p))), len(data)


def test_hf_backend_reports_transferred_bytes_and_detects_an_unchanged_commit(tmp_path):
    """``HfBackend.upload_one`` is the leg that turns the Hub's answer into the
    two numbers the completion event carries. Nothing exercised it: every
    junction test injects its own backend, so returning ``None`` instead of
    ``payload.transferred_bytes`` (the dialog would read 0 bytes for a full
    upload) and hardcoding ``oid_skipped = False`` (a Hub-side empty commit
    would be reported as a real transfer) both survived.

    The oid comparison is the whole of the "the hub declined to commit"
    signal: it must be TRUE only when the head sha was readable AND the result
    carries an oid AND the two are equal as strings.
    """
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")

    # a real transfer: the wrapper's high-water count is what travels
    payload, size = _payload_for(tmp_path, b"neo" * 512)
    api = _HfApiStub(head_sha="1" * 40, oid="2" * 40)
    with payload:
        transferred, skipped = backend.upload_one(api, payload, "m.safetensors")
    assert transferred == size, "the high-water transfer count must reach the completion event"
    assert skipped is False, "a moved commit oid is a real transfer"
    assert api.uploaded_path is payload, "the streaming path passes the file-like wrapper"
    assert api.sent_bytes == size, "the hub really consumed the payload"

    # the hub kept the commit: same oid before and after
    payload2, _ = _payload_for(tmp_path, b"neo" * 512)
    api2 = _HfApiStub(head_sha="3" * 40, oid="3" * 40)
    with payload2:
        _transferred2, skipped2 = backend.upload_one(api2, payload2, "m.safetensors")
    assert skipped2 is True, "an unchanged commit oid is the hub declining to commit"

    # a failing repo_info must degrade to "not skipped", never abort the upload
    payload3, _ = _payload_for(tmp_path, b"neo" * 512)
    api3 = _HfApiStub(head_sha=None, oid="4" * 40)
    with payload3:
        _t3, skipped3 = backend.upload_one(api3, payload3, "m.safetensors")
    assert skipped3 is False, "an unreadable head sha cannot prove anything"

    # a result without an oid proves nothing either (the third conjunct)
    payload4, _ = _payload_for(tmp_path, b"neo" * 512)
    api4 = _HfApiStub(head_sha="5" * 40, oid=None)
    with payload4:
        _t4, skipped4 = backend.upload_one(api4, payload4, "m.safetensors")
    assert skipped4 is False, "a missing result oid cannot prove anything"


def test_hf_backend_retries_the_null_lfs_action_once_through_the_path(tmp_path):
    """``huggingface_hub``'s LFS batch validation reads
    ``response.get("actions", {}).get("upload")``, which raises
    ``'NoneType' object has no attribute 'get'`` when the Hub answers the
    git-lfs batch request with an explicit ``"actions": null`` — the protocol's
    way of saying "this object is already in storage". The retry through the
    plain PATH (the xet route) is the documented workaround, and it is the only
    place that answers that protocol shape; an unrelated AttributeError must
    still propagate. Neither half was pinned."""
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")

    null_action = AttributeError("'NoneType' object has no attribute 'get'")
    payload, size = _payload_for(tmp_path, b"neo" * 512)
    api = _HfApiStub(head_sha="1" * 40, oid="2" * 40, raise_on_upload=null_action)
    with payload:
        transferred, skipped = backend.upload_one(api, payload, "m.safetensors")
    assert transferred is None and skipped is False, (
        "the retry answers '(0, False)': the hub already had the object, so no "
        "byte count and no oid-skip claim are available"
    )
    assert api.uploaded_path == payload._file.name, "the retry must pass the plain path, not the wrapper"
    assert api.sent_bytes == size, "the retried path upload really read the file"

    # an unrelated AttributeError is a real bug and must not be swallowed
    payload2, _ = _payload_for(tmp_path, b"neo" * 512)
    other = AttributeError("'UploadFile' object has no attribute 'token'")
    api2 = _HfApiStub(head_sha="1" * 40, oid="2" * 40, raise_on_upload=other)
    with payload2, pytest.raises(AttributeError, match="no attribute 'token'"):
        backend.upload_one(api2, payload2, "m.safetensors")


# ---------------------------------------------------------------------------
# MsBackend — the opaque-hub transfer leg
# ---------------------------------------------------------------------------
class _MsApiStub:
    """``modelscope_hub.HubApi`` stand-in: the hub consumes the payload opaquely,
    so the stub never reads it (that is exactly why ``MsBackend`` has to report
    the transfer boundaries by hand)."""

    def __init__(self):
        self.calls = []

    def upload_file(self, repo_id, repo_type, payload, path_in_repo, **kw):
        self.calls.append((repo_id, repo_type, payload, path_in_repo, kw.get("commit_message")))
        return object()


@pytest.mark.asyncio
async def test_ms_backend_brackets_the_opaque_transfer_with_two_boundaries(tmp_path, monkeypatch):
    """``modelscope_hub`` reads the file-like into bytes BEFORE transferring, so
    ``_ProgressFile.read`` never sees the transfer pass. ``MsBackend.upload_one``
    therefore reports the two honest boundaries by hand — "transfer starting"
    (the bar returns to this file's baseline and the phase flips to Uploading)
    and "transfer finished". Dropping either one left the whole suite green
    while the ModelScope dialog froze on the hash pass's 100%.

    Also pins the class-level ``streams_upload_progress = False``: it is what
    makes the shared pipeline run the explicit cosmetic hash pass and what tells
    the UI to render the transfer as indeterminate. Flipping it to True keeps
    every behavioural test green and silently removes BOTH."""
    upload_hf = import_ext("upload_hf")
    upload_ms = import_ext("upload_modelscope")
    utils = import_ext("utils")

    assert upload_ms.MsBackend.streams_upload_progress is False, (
        "modelscope_hub exposes no per-chunk callback — the pipeline must keep "
        "the explicit hash pass and the indeterminate transfer bar"
    )

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    # The hash pass must reach its END boundary here, and the claim under test is
    # the two notify() brackets — not the hashing engine. Left on the real
    # ``_sha256_of_file`` the expected 5-event stream silently degraded to 4 in
    # an artifact-free worktree (no native core → the cosmetic pass warns out
    # after its start boundary) and this test went RED, which is how the
    # artifact-free gate caught it. The sibling
    # test_the_hash_stage_announces_both_of_its_phase_boundaries injects the
    # same way; test_a_failed_cosmetic_hash_pass_never_fails_the_upload injects
    # the raising half.
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: "a" * 64)

    data = b"neo" * 4096
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    size = len(data)

    progress: list[tuple] = []  # (phase, uploadedSize) in emission order
    complete_count = [0]

    async def recording_send_json(event, data_, sid=None):
        sent.append((event, data_))
        if event == "update_hf_upload_progress":
            progress.append((data_["phase"], data_["uploadedSize"]))
        elif event == "hf_upload_complete":
            complete_count[0] += 1

    monkeypatch.setattr(utils, "send_json", recording_send_json)

    api = _MsApiStub()
    backend = upload_ms.MsBackend("tok", "owner/repo")
    monkeypatch.setattr(backend, "make_api", lambda _token: api)
    monkeypatch.setattr(backend, "ensure_repo", lambda _api, _repo, _private: False)
    monkeypatch.setattr(backend, "preflight_remote", lambda *_a: None)

    # the real MsBackend.upload_one, driven through the shared pipeline
    await upload_hf.run_hub_upload(
        task_id="t-ms",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=size,
        backend=backend,
    )

    assert api.calls, "the hub must actually be called"
    # The WHOLE ordered event stream. The two notify() boundaries and the
    # pipeline's own final 100 % event carry identical phase/size payloads, so
    # only the sequence separates them: dropping the start boundary loses the
    # leading (upload, 0) and dropping the finish boundary collapses the pair of
    # (upload, size) events into one.
    #
    # The two leading hash entries need the cosmetic pass to reach its END
    # boundary, which is why the test injects `_sha256_of_file` above instead of
    # branching on the artifact: left on the real hasher the 5-event stream
    # silently degraded to 4 in an artifact-free worktree (no native core → the
    # pass warns out after its start boundary and `run_hub_upload` swallows it by
    # design — see `test_a_failed_cosmetic_hash_pass_never_fails_the_upload`).
    # That is what the artifact-free gate caught; the injection keeps the whole
    # 5-event assertion unconditional, so the claim under test stays the two
    # notify() brackets in EVERY environment.
    assert progress == [
        (upload_hf.PHASE_HASH, 0.0),  # the cosmetic hash pass announces itself
        (upload_hf.PHASE_HASH, float(size)),
        (upload_hf.PHASE_UPLOAD, 0.0),  # notify(): "transfer starting"
        (upload_hf.PHASE_UPLOAD, float(size)),  # notify(): "transfer finished"
        (upload_hf.PHASE_UPLOAD, float(size)),  # the pipeline's final 100 %
    ], f"unexpected progress sequence: {progress}"
    assert complete_count[0] == 1

    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["provider"] == "modelscope"
    assert complete[0]["transferredBytes"] == 0.0, "the opaque hub reports no byte count"
    upload_events = [d for ev, d in sent if ev == "update_hf_upload_progress"]
    assert all(d["chunked"] is False for d in upload_events), (
        "every event of an opaque transfer must tell the UI to render it as indeterminate"
    )
    # the completion link is built from the SAME international endpoint the API
    # client was constructed with, in ModelScope's own /models/<repo>/files/<path>
    # web shape (not the Hub's /blob/main/ shape)
    assert backend.file_url("owner/repo", "models/m.safetensors") == (
        "https://www.modelscope.ai/models/owner/repo/files/models/m.safetensors"
    )
    assert backend.tree_url("owner/repo", "models") == "https://www.modelscope.ai/models/owner/repo/files/models"


@pytest.mark.asyncio
async def test_a_failed_cosmetic_hash_pass_never_fails_the_upload(tmp_path, monkeypatch):
    """The ModelScope progress hash is PURELY cosmetic — it exists so the bar
    shows real activity for a hub that consumes the payload opaquely. The
    contract says a failure (no native core, unreadable file) must degrade to a
    warning and let the transfer run. Removing the ``except`` kept the suite
    green while turning a missing native core into a failed upload."""
    upload_hf = import_ext("upload_hf")
    upload_ms = import_ext("upload_modelscope")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: (_ for _ in ()).throw(OSError("no native core")))

    warned: list[str] = []
    monkeypatch.setattr(utils, "print_warning", lambda msg, *_a: warned.append(msg))

    path = tmp_path / "m.safetensors"
    path.write_bytes(b"neo" * 2048)
    api = _MsApiStub()
    backend = upload_ms.MsBackend("tok", "owner/repo")
    monkeypatch.setattr(backend, "make_api", lambda _token: api)
    monkeypatch.setattr(backend, "ensure_repo", lambda _api, _repo, _private: False)
    monkeypatch.setattr(backend, "preflight_remote", lambda *_a: None)

    await upload_hf.run_hub_upload(
        task_id="t-ms-hashfail",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=path.stat().st_size,
        backend=backend,
    )

    assert api.calls, "a cosmetic hash failure must not stop the transfer"
    assert any("upload progress hashing skipped" in w for w in warned), warned
    assert not any(ev == "hf_upload_error" for ev, _ in sent), "the failure must not surface as an upload error"
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete, "the upload still completes"


@pytest.mark.asyncio
async def test_a_batch_that_both_deduped_and_oid_skipped_is_skipped_but_not_deduplicated(tmp_path, monkeypatch):
    """``deduplicated`` additionally requires ``skipped_count == 0``: it claims
    "our OWN preflight proved the bytes already exist". A batch where one file
    deduped through the preflight and another was oid-skipped by the hub has no
    such proof for the second file, so reporting it as deduplicated tells the
    user something we did not observe. The existing mixed-batch test only pairs
    a dedup with a REAL transfer, where both conditions agree — the
    dedup+oid-skip pair is the one that separates them."""
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: "d" * 64)

    a = tmp_path / "a.safetensors"
    a.write_bytes(b"aaa" * 1024)
    b = tmp_path / "b.safetensors"
    b.write_bytes(b"bbb" * 1024)

    class MixedSkipBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            if in_repo == "a.safetensors":
                return {"needs_hash": True, "remote_sha": "d" * 64, "url": "https://huggingface.co/a"}
            return None

        def upload_one(self, api, payload, in_repo):
            return (0, True)  # transferred nothing AND the commit oid did not move

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-dedup-plus-oids",
        token="tok",
        files=[
            {"local_path": str(a), "path_in_repo": "a.safetensors"},
            {"local_path": str(b), "path_in_repo": "b.safetensors"},
        ],
        repo_id="owner/repo",
        path_in_repo="models",
        private=False,
        total_size=a.stat().st_size + b.stat().st_size,
        backend=MixedSkipBackend(),
    )
    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["skipped"] is True
    assert complete[0]["skippedCount"] == 1
    assert complete[0]["deduplicated"] is False, (
        "a batch that mixes a preflight dedup with a hub-side oid skip has no content-level proof for every file"
    )


@pytest.mark.asyncio
async def test_start_hub_upload_sizes_the_task_by_bytes_not_by_file_count(tmp_path, monkeypatch):
    """`_start_hub_upload`'s `total_size` is the SUM OF FILE SIZES, and it is
    the denominator of every progress percentage the dialog renders. Replacing
    it with `len(files)` survived every existing test because they pass
    `total_size` to `run_hub_upload` directly and never enter `_start_hub_upload`
    — so the progress bar's denominator was unpinned end to end.
    """
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    class _Pool:
        def __init__(self) -> None:
            self.submitted: list = []

        def submit(self, coro, task_id):
            self.submitted.append((coro, task_id))
            coro.close()  # never scheduled: the task must not start in-test

    class _Download:
        download_thread_pool = _Pool()

    download = import_ext("download")
    monkeypatch.setattr(download, "get_model_download", lambda: _Download())

    small = tmp_path / "a.safetensors"
    small.write_bytes(b"a" * 100)
    big = tmp_path / "b.safetensors"
    big.write_bytes(b"b" * 90_000)
    files = [
        {"local_path": str(small), "path_in_repo": "a.safetensors"},
        {"local_path": str(big), "path_in_repo": "b.safetensors"},
    ]
    backend = upload_hf.HubUploadBackend()
    task_id = await upload_hf._start_hub_upload({}, "tok", files, "owner/repo", "models", False, backend)

    prepare = [d for ev, d in sent if ev == "update_hf_upload_progress"]
    assert prepare, "the initial 0% event must be sent"
    assert prepare[0]["totalSize"] == 100 + 90_000, prepare[0]
    assert prepare[0]["progress"] == 0.0
    assert prepare[0]["phase"] == upload_hf.PHASE_PREPARE
    assert upload_hf.HF_UPLOAD_TASKS[task_id]["fileCount"] == 2


def test_forget_task_bounds_the_bookkeeping_table():
    """`_forget_task` drops finished tasks AND evicts the oldest entries once
    the table passes `HF_UPLOAD_TASKS_LIMIT` — the bound that keeps a
    long-running ComfyUI session from growing the table without limit. Removing
    the eviction loop survived every test: the table is module state nothing
    else inspects, and the limit is far above any test's task count.
    """
    upload_hf = import_ext("upload_hf")
    table = upload_hf.HF_UPLOAD_TASKS
    saved = dict(table)
    table.clear()
    try:
        limit = upload_hf.HF_UPLOAD_TASKS_LIMIT
        for i in range(limit + 5):
            table[f"t{i}"] = {"status": "complete"}
        upload_hf._forget_task(f"t{limit + 4}")
        assert len(table) <= limit, f"the table must stay bounded: {len(table)} > {limit}"
        assert "t0" not in table, "the oldest entry is evicted first"
        assert f"t{limit - 1}" in table
        # a missing task id is tolerated (the pop is best effort)
        upload_hf._forget_task("never-existed")
        assert len(table) <= limit
    finally:
        table.clear()
        table.update(saved)


@pytest.mark.asyncio
async def test_a_preflight_duplicate_reports_the_upload_phase(tmp_path, monkeypatch):
    """A preflight duplicate is done with this file, so its progress event
    reports PHASE_UPLOAD — not the PHASE_HASH the hash stage just left behind.
    Reporting the hash phase here would leave the dialog saying "hashing" on a
    file that will never be transferred. The bookkeeping side of the duplicate
    branch is pinned elsewhere; this pins the event's phase label.
    """
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)

    data = os.urandom(1024 * 1024 + 5)
    path = tmp_path / "m.safetensors"
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    class FakeBackend(upload_hf.HfBackend):
        streams_upload_progress = True

        def make_api(self, token):
            return _fake_api(sha, len(data))

        def ensure_repo(self, api, repo_id, private):
            return False

        def upload_one(self, api, payload, in_repo):  # pragma: no cover - must not run
            raise AssertionError("a deduped file must never transfer")

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{repo_id}/blob/main/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-dup-phase",
        token="tok",
        files=[{"local_path": str(path), "path_in_repo": "m.safetensors"}],
        repo_id="owner/repo",
        path_in_repo="m.safetensors",
        private=False,
        total_size=len(data),
        backend=FakeBackend("tok", "owner/repo"),
    )
    phases = [d["phase"] for ev, d in sent if ev == "update_hf_upload_progress"]
    # hash start, hash end, the duplicate branch's own event, the completion event
    assert phases == [
        upload_hf.PHASE_HASH,
        upload_hf.PHASE_HASH,
        upload_hf.PHASE_UPLOAD,
        upload_hf.PHASE_UPLOAD,
    ], f"the duplicate branch must report the upload phase, not the hash phase: {phases}"


class _MsRepoStub:
    """``modelscope_hub.HubApi`` stand-in for the repository-creation half: it
    records the arguments ``ensure_repo`` passes instead of talking to the hub."""

    def __init__(self, exists: bool):
        self._exists = exists
        self.created: list[tuple] = []

    def repo_exists(self, repo_id, repo_type):
        return self._exists

    def create_repo(self, repo_id, repo_type, **kw):
        self.created.append((repo_id, repo_type, kw))
        return object()


@pytest.mark.parametrize("private", [True, False])
def test_ms_backend_creates_a_private_repo_only_when_asked(private):
    """The ``private`` checkbox has to reach ModelScope's ``visibility``.

    ``MsBackend.ensure_repo`` maps the flag onto the hub's vocabulary
    (``visibility="private" if private else "public"``). Hardcoding
    ``"public"`` kept the whole suite green — every other ModelScope test
    stubs ``ensure_repo`` away — while a user who ticked "private" got a
    PUBLIC repository holding their model: an irreversible disclosure (the
    file is cached by CDNs the moment it is pushed) caused by one forgotten
    argument. This is the only test that calls the real ``ensure_repo``.

    It also pins the two neighbouring facts of the same call: the repo is
    created only when it does not exist, and the return value reports whether
    THIS run created it (the completion event's ``created`` flag).
    """
    upload_ms = import_ext("upload_modelscope")

    backend = upload_ms.MsBackend("tok", "owner/repo")

    missing = _MsRepoStub(exists=False)
    assert backend.ensure_repo(missing, "owner/repo", private) is True, "a created repo must be reported"
    assert len(missing.created) == 1, missing.created
    repo_id, repo_type, kw = missing.created[0]
    assert (repo_id, repo_type) == ("owner/repo", "model")
    assert kw.get("visibility") == ("private" if private else "public"), (
        f"private={private} must reach the hub as visibility="
        f"{'private' if private else 'public'}, got {kw.get('visibility')!r}"
    )

    # an existing repository is never re-created, and that is reported as such
    present = _MsRepoStub(exists=True)
    assert backend.ensure_repo(present, "owner/repo", private) is False
    assert present.created == [], "an existing repo must not be re-created"


@pytest.mark.asyncio
async def test_a_multifile_batch_carries_its_byte_bookkeeping_across_files(tmp_path, monkeypatch):
    """`completed_bytes` and `transferred_total` accumulate ACROSS the files of a
    batch, and both feed user-visible numbers.

    Two measured survivors, both invisible to every existing batch test:

    * `completed_bytes += file_size` after a transfer. It is the base of EVERY
      later cumulative figure — `report_progress`'s
      `cumulative = completed_bytes + sent_bytes` and the duplicate branch's
      `uploadedSize` / `progress`. Deleting the line left the whole suite green
      while a batch's second file started its progress bar back at zero, i.e.
      the dialog reported 50 % of the batch as 0 % of the batch. The existing
      batch pins assert the completion EVENT's bookkeeping, which is computed
      from the counters of the last file only.
    * `transferred_total += int(transferred)`. It is the completion event's
      `transferredBytes` AND the `no_transfer` condition that decides
      `skipped` / `deduplicated`. Deleting the accumulation reported a batch
      that really moved bytes as "nothing transferred".
    """
    upload_hf = import_ext("upload_hf")
    utils = import_ext("utils")

    sent: list[tuple] = []

    async def fake_send_json(event, data, sid=None):
        sent.append((event, data))

    monkeypatch.setattr(utils, "send_json", fake_send_json)
    # the hash stage is not the claim under test (and must stay artifact-free
    # deterministic, so both CI modes see the same event stream)
    monkeypatch.setattr(upload_hf, "_sha256_of_file", lambda _p: "e" * 64)

    a = tmp_path / "a.safetensors"
    a.write_bytes(b"aaa" * 1024)  # 3072 B — really transfers
    b = tmp_path / "b.safetensors"
    b.write_bytes(b"bbb" * 1024)  # 3072 B — a preflight duplicate
    size = a.stat().st_size
    total = size * 2

    class BatchBackend(upload_hf.HubUploadBackend):
        provider = "hf"
        streams_upload_progress = True

        def make_api(self, token):
            return object()

        def ensure_repo(self, api, repo_id, private):
            return False

        def preflight_remote(self, api, repo_id, in_repo, file_size):
            if in_repo == "b.safetensors":
                return {"needs_hash": True, "remote_sha": "e" * 64, "url": "https://huggingface.co/b"}
            return None

        def upload_one(self, api, payload, in_repo):
            return (size, False)  # the wrapper counted a full transfer

        def file_url(self, repo_id, in_repo):
            return f"https://huggingface.co/{in_repo}"

    await upload_hf.run_hub_upload(
        task_id="t-cumulative",
        token="tok",
        files=[
            {"local_path": str(a), "path_in_repo": "a.safetensors"},
            {"local_path": str(b), "path_in_repo": "b.safetensors"},
        ],
        repo_id="owner/repo",
        path_in_repo="models",
        private=False,
        total_size=total,
        backend=BatchBackend(),
    )

    progress = [d for ev, d in sent if ev == "update_hf_upload_progress"]
    duplicate_event = progress[-2]  # the duplicate branch's own event
    assert duplicate_event["uploadedSize"] == float(total), (
        f"the duplicate must be counted on top of the file that already transferred: {duplicate_event}"
    )
    assert duplicate_event["progress"] == 100.0
    assert duplicate_event["phase"] == upload_hf.PHASE_UPLOAD
    final = progress[-1]
    assert final["uploadedSize"] == float(total) and final["progress"] == 100.0

    complete = [d for ev, d in sent if ev == "hf_upload_complete"]
    assert complete and complete[0]["transferredBytes"] == float(size), (
        "the bytes of the file that really transferred must reach the completion event"
    )
    assert complete[0]["skipped"] is False and complete[0]["deduplicated"] is False
    assert complete[0]["url"] == "https://huggingface.co/a.safetensors", "the first file's link wins"


class _HfRepoStub:
    """``huggingface_hub.HfApi`` stand-in for the repository-creation half.

    ``HfBackend.ensure_repo`` calls both methods with KEYWORD arguments and no
    ``repo_type`` (the hub's default is "model"), which is a different call
    shape from ``MsBackend.ensure_repo`` — so the ModelScope stub above cannot
    be reused.
    """

    def __init__(self, exists: bool):
        self._exists = exists
        self.created: list[dict] = []
        self.existed: list[dict] = []

    def repo_exists(self, **kw):
        self.existed.append(kw)
        return self._exists

    def create_repo(self, **kw):
        self.created.append(kw)
        return object()


@pytest.mark.parametrize("private", [True, False])
def test_hf_backend_creates_a_private_repo_only_when_asked(private):
    """The Hugging Face twin of ``test_ms_backend_creates_a_private_repo_only_when_asked``.

    ``test_ms_backend_creates_a_private_repo_only_when_asked`` documents itself
    as "the only test that calls the real ``ensure_repo``" — true for
    ModelScope, and the reason the Hugging Face half was entirely unpinned.
    Measured 2026-12-15: replacing

        if not api.repo_exists(repo_id=repo_id):
            api.create_repo(repo_id=repo_id, private=private, exist_ok=True)
            created = True

    with an unconditional ``create_repo`` + ``created = True`` survived all 730
    tests. Two user-visible defects hide behind that:

    * ``private`` never reaching ``create_repo`` means a user who ticked
      "private" gets a PUBLIC repository — the same irreversible disclosure the
      ModelScope pin records, on the other hub;
    * ``created`` is the completion event's ``created`` flag, so an existing
      repository is reported to the UI as one this run created.
    """
    upload_hf = import_ext("upload_hf")
    backend = upload_hf.HfBackend("tok", "owner/repo")

    missing = _HfRepoStub(exists=False)
    assert backend.ensure_repo(missing, "owner/repo", private) is True, "a created repo must be reported"
    assert missing.existed == [{"repo_id": "owner/repo"}], missing.existed
    assert len(missing.created) == 1, missing.created
    assert missing.created[0] == {"repo_id": "owner/repo", "private": private, "exist_ok": True}, (
        f"private={private} must reach the hub: {missing.created[0]}"
    )

    # an existing repository is never re-created, and that is reported as such
    present = _HfRepoStub(exists=True)
    assert backend.ensure_repo(present, "owner/repo", private) is False
    assert present.created == [], "an existing repo must not be re-created"


# ---------------------------------------------------------------------------
# parse_upload_payload — the two sidecar switches
#
# Measured 2026-12-15: this function had no test at all, and narrowing
# `if include_assets or rename_notes:` (the descriptions gate) to
# `if include_assets:` survived the whole suite.
# ---------------------------------------------------------------------------
def _payload_model(model_lib) -> str:
    """One model with a preview and a Markdown note next to it."""
    checkpoints = model_lib / "checkpoints"
    checkpoints.mkdir(parents=True, exist_ok=True)
    model = checkpoints / "m.safetensors"
    model.write_bytes(b"x")
    (checkpoints / "m.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
    (checkpoints / "m.preview.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
    (checkpoints / "m.md").write_text("# note", encoding="utf-8")
    return "m.safetensors"


@pytest.mark.parametrize(
    ("include_assets", "rename_notes", "expected"),
    [
        # neither switch: the model alone
        (False, False, ["m.safetensors"]),
        # assets only: every `<name>.*` sidecar keeps its own name
        (True, False, ["m.safetensors", "m.webp", "m.preview.webp", "m.md"]),
        # notes only: THE case the narrowing mutation killed — the note is
        # uploaded, renamed to the hub's conventional readme name, and the
        # previews stay behind
        (False, True, ["m.safetensors", "README.md"]),
        # both: previews plus the renamed note
        (True, True, ["m.safetensors", "m.webp", "m.preview.webp", "README.md"]),
    ],
)
def test_the_related_asset_switches_select_the_sidecars_independently(
    model_lib, include_assets: bool, rename_notes: bool, expected: list[str]
):
    """The upload dialog offers **two independent checkboxes**
    (``src/components/DialogHfUpload.vue``: `rename-notes-readme` and
    `include-related-assets`), so the backend has to honour each alone.

    Measured: narrowing the descriptions gate from
    `if include_assets or rename_notes:` to `if include_assets:` survived all
    730 tests. Its user-visible effect is that ticking only "upload the model's
    notes as README.md" uploads NOTHING but the model — the feature the
    checkbox names silently does nothing, with no error.

    Also pinned here: the notes are at most ONE file (`get_model_all_descriptions`
    returns only `<basename>.md`), which is why `readme_done` and the
    `path_in_repo` duplicate check are each other's redundancy and both stay.
    """
    upload_hf = import_ext("upload_hf")
    fullname = _payload_model(model_lib)

    files, repo_id, path_in_repo, private = upload_hf.parse_upload_payload(
        {
            "type": "checkpoints",
            "pathIndex": 0,
            "fullname": fullname,
            "repoId": "owner/repo",
            "pathInRepo": "models/m.safetensors",
            "includeAssets": include_assets,
            "renameNotesToReadme": rename_notes,
        }
    )
    assert (repo_id, path_in_repo, private) == ("owner/repo", "models/m.safetensors", False)
    assert [entry["path_in_repo"] for entry in files] == [f"models/{name}" for name in expected], (
        [entry["path_in_repo"] for entry in files],
        expected,
    )
    # every queued source file really exists — a queued ghost would fail the
    # transfer stage instead of the payload stage
    for entry in files:
        assert os.path.isfile(entry["local_path"]), entry


def test_a_batch_payload_preserves_subfolders_and_the_private_flag(model_lib):
    """The folder-batch form: each entry keeps its folder-relative name (so
    sub-folders survive inside the repository), the private flag is coerced,
    and the validation refusals are the ones the dialog surfaces."""
    upload_hf = import_ext("upload_hf")
    checkpoints = model_lib / "checkpoints"
    (checkpoints / "sub").mkdir(parents=True, exist_ok=True)
    (checkpoints / "sub" / "a.safetensors").write_bytes(b"x")
    (checkpoints / "b.safetensors").write_bytes(b"x")

    files, repo_id, path_in_repo, private = upload_hf.parse_upload_payload(
        {
            "files": [
                {"type": "checkpoints", "pathIndex": 0, "fullname": "sub/a.safetensors"},
                {"type": "checkpoints", "pathIndex": 0, "fullname": "b.safetensors"},
            ],
            "repoId": " owner/repo ",
            "pathInRepo": "models/",
            "private": True,
        }
    )
    assert private is True
    assert repo_id == "owner/repo", "the repo id is stripped of surrounding whitespace"
    assert path_in_repo == "models/", "the destination path is stripped but not otherwise rewritten"
    assert [entry["path_in_repo"] for entry in files] == ["models/sub/a.safetensors", "models/b.safetensors"]

    for bad, message in (
        ({"repoId": "", "pathInRepo": "x"}, "Repository id is required"),
        ({"repoId": "o/r", "pathInRepo": ""}, "Destination path in repository is required"),
        ({"repoId": "o/r", "pathInRepo": "x", "files": "not json"}, "Invalid files payload"),
        ({"repoId": "o/r", "pathInRepo": "x", "files": "[]"}, "files must be a non-empty list"),
        (
            {"repoId": "o/r", "pathInRepo": "x", "files": [{"type": "checkpoints"}]},
            "every file needs type and fullname",
        ),
        (
            {"repoId": "o/r", "pathInRepo": "x", "files": [{"type": "checkpoints", "fullname": "ghost.safetensors"}]},
            "Model file not found: ghost.safetensors",
        ),
        # the single-file form is only reached once repoId/pathInRepo validate
        ({"repoId": "o/r", "pathInRepo": "x", "type": "checkpoints"}, "type and fullname are required"),
        ({"repoId": "o/r", "pathInRepo": "x", "fullname": "a.safetensors"}, "type and fullname are required"),
        (
            {
                "type": "checkpoints",
                "pathIndex": 0,
                "fullname": "ghost.safetensors",
                "repoId": "o/r",
                "pathInRepo": "x",
            },
            "Model file not found: ghost.safetensors",
        ),
    ):
        with pytest.raises(RuntimeError) as excinfo:
            upload_hf.parse_upload_payload(bad)
        assert message in str(excinfo.value), f"{bad}: {excinfo.value}"


def test_a_txt_note_is_uploaded_alongside_the_renamed_markdown_note(model_lib):
    """`get_model_all_descriptions` lists **two** extensions, not one.

    `folder_paths.filter_files_extensions(files, [".txt", ".md"])` then the
    `splitext(f)[0] == basename` equality means a model can carry BOTH
    `<name>.md` and `<name>.txt` as notes, and both are sidecars. The
    `renameNotesToReadme` rename only ever applies to `.md`
    (`if rename_notes and name.endswith(".md") and not readme_done`), so the
    `.txt` note keeps its own name and is uploaded next to the README.

    This is also why the `readme_done` flag is redundant — but for a different
    reason than the one recorded when it was judged so: `get_model_all_descriptions`
    is NOT "at most one .md" (it returns .txt too), the real reason is that a
    directory can hold only ONE `<basename>.md` and only `.md` is renamed, so
    the flag can never be observed twice. Pinned here so the reasoning and the
    behaviour stay together.
    """
    upload_hf = import_ext("upload_hf")
    checkpoints = model_lib / "checkpoints"
    checkpoints.mkdir(parents=True, exist_ok=True)
    (checkpoints / "m.safetensors").write_bytes(b"x")
    (checkpoints / "m.md").write_text("# markdown note", encoding="utf-8")
    (checkpoints / "m.txt").write_text("plain note", encoding="utf-8")

    utils = import_ext("utils")
    model = str(checkpoints / "m.safetensors")
    assert utils.get_model_all_descriptions(model) == ["m.md", "m.txt"], (
        "the notes list covers .txt as well as .md — the rename only picks the .md"
    )

    files, *_ = upload_hf.parse_upload_payload(
        {
            "type": "checkpoints",
            "pathIndex": 0,
            "fullname": "m.safetensors",
            "repoId": "owner/repo",
            "pathInRepo": "models/m.safetensors",
            "includeAssets": False,
            "renameNotesToReadme": True,
        }
    )
    assert [entry["path_in_repo"] for entry in files] == [
        "models/m.safetensors",
        "models/README.md",
        "models/m.txt",
    ], [entry["path_in_repo"] for entry in files]


def test_a_duplicated_batch_entry_does_not_queue_its_sidecars_twice(model_lib):
    """The `path_in_repo` duplicate check in `append_related_assets` is live.

    Judged redundant once on the reasoning that "the rename flag already
    prevents a second README" — measured 2026-12-15, that is NOT its only job.
    A batch payload that lists the SAME model twice (the folder selection bar
    builds the list client-side, and nothing deduplicates it) runs
    `append_related_assets` twice for that model, and the check is what keeps
    the sidecars out of the queue a second time. Deleting it survived all 774
    tests while the upload then transfers every preview and note TWICE.

    The model entry itself is still queued twice (the check only guards the
    asset loop) — recorded, not changed: deduplicating the caller's list is a
    different decision from not double-uploading a sidecar.
    """
    upload_hf = import_ext("upload_hf")
    checkpoints = model_lib / "checkpoints"
    checkpoints.mkdir(parents=True, exist_ok=True)
    (checkpoints / "a.safetensors").write_bytes(b"x")
    (checkpoints / "a.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
    (checkpoints / "a.md").write_text("# note", encoding="utf-8")

    entry = {"type": "checkpoints", "pathIndex": 0, "fullname": "a.safetensors"}
    files, *_ = upload_hf.parse_upload_payload(
        {
            "files": [dict(entry), dict(entry)],
            "repoId": "owner/repo",
            "pathInRepo": "models",
            "includeAssets": True,
        }
    )
    queued = [item["path_in_repo"] for item in files]
    assert queued == ["models/a.safetensors", "models/a.webp", "models/a.md", "models/a.safetensors"], queued
    assert len(set(queued)) == len(queued) - 1, "every SIDEcar appears exactly once"
