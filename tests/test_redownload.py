"""Version re-download safety: verified replacement and concurrent-edit guards."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from harness import import_ext


@pytest.fixture
def download_env(prompt_server, model_lib, tmp_path, monkeypatch):
    config = import_ext("config")
    monkeypatch.setattr(config, "extension_uri", str(tmp_path))
    download = import_ext("download")
    utils = import_ext("utils")
    return download, download.ModelDownload(), utils, utils.get_download_path()


@pytest.fixture
def env(download_env):
    download, md, utils, dl_path = download_env
    path = utils.get_full_path("checkpoints", 0, "model.safetensors")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"old model")
    stem = os.path.splitext(path)[0]
    sidecars = [f"{stem}.md", f"{stem}.preview.webp"]
    for name in sidecars:
        with open(name, "wb") as f:
            f.write(b"old sidecar")
    return download, md, utils, dl_path, path, sidecars


def _stage(download, md, utils, dl_path, *, signature=None, replace=True, fullname="model.safetensors"):
    data = b"verified replacement"
    task_id = "replacement"
    content = download.TaskContent(
        type="checkpoints",
        pathIndex=0,
        fullname=fullname,
        description="new notes",
        downloadPlatform="huggingface",
        downloadUrl=None,
        sizeBytes=len(data),
        replaceExisting=replace,
        replaceSignature=signature,
    )
    md.set_task_content(task_id, content)
    staged = utils.join_path(dl_path, f"{task_id}.download")
    with open(staged, "wb") as f:
        f.write(data)
    with open(os.path.splitext(staged)[0] + ".preview.webp", "wb") as f:
        f.write(b"new preview")
    return task_id, staged


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", ["main", "a" * 39, "g" * 40, 123])
async def test_hub_task_rejects_non_commit_revisions(download_env, revision):
    _download, md, _utils, _download_path = download_env
    with pytest.raises(RuntimeError, match="full 40-character commit hashes"):
        await md.create_model_download_task(
            {
                "type": "checkpoints",
                "pathIndex": 0,
                "fullname": "model.safetensors",
                "downloadPlatform": "huggingface",
                "requireCommit": True,
                "revision": revision,
            },
            None,
        )


@pytest.mark.asyncio
async def test_replacement_removes_old_sidecars_and_installs_new_notes(env):
    download, md, utils, dl_path, path, sidecars = env
    task_id, staged = _stage(download, md, utils, dl_path, signature=download._model_signature(path))
    await md._download_complete(task_id)
    with open(path, "rb") as f:
        assert f.read() == b"verified replacement"
    assert os.path.exists(os.path.splitext(path)[0] + ".md")
    with open(os.path.splitext(path)[0] + ".preview.webp", "rb") as f:
        assert f.read() == b"new preview"
    with open(sidecars[0], encoding="utf-8") as f:
        assert f.read() == "new notes"
    assert not os.path.exists(staged)


@pytest.mark.asyncio
async def test_concurrent_edit_aborts_without_touching_any_file(env):
    download, md, utils, dl_path, path, sidecars = env
    signature = download._model_signature(path)
    _stage(download, md, utils, dl_path, signature=signature)
    with open(path, "wb") as f:
        f.write(b"user edited after task creation")
    with pytest.raises(RuntimeError, match="changed after"):
        await md._download_complete("replacement")
    with open(path, "rb") as f:
        assert f.read() == b"user edited after task creation"
    assert all(os.path.exists(p) for p in sidecars)


@pytest.mark.asyncio
async def test_replacement_across_filesystems(download_env, tmp_path, monkeypatch):
    import shutil
    import tempfile

    download, md, utils, dl_path = download_env
    shared_memory = Path("/dev/shm")
    if not shared_memory.is_dir() or shared_memory.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second writable filesystem available")
    target_dir = Path(tempfile.mkdtemp(prefix="mm-redownload-", dir=shared_memory))
    try:
        path = target_dir / "model.safetensors"
        path.write_bytes(b"old model")
        path.with_suffix(".md").write_text("old notes", encoding="utf-8")
        monkeypatch.setattr(utils, "get_full_path", lambda *args: str(path))
        _stage(download, md, utils, dl_path, signature=download._model_signature(str(path)))
        await md._download_complete("replacement")
        assert path.read_bytes() == b"verified replacement"
        assert path.with_suffix(".md").read_text(encoding="utf-8") == "new notes"
        assert path.with_suffix(".preview.webp").read_bytes() == b"new preview"
    finally:
        shutil.rmtree(target_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_file_created_while_downloading_is_not_overwritten(download_env):
    download, md, utils, dl_path = download_env
    path = utils.get_full_path("checkpoints", 0, "new-model.safetensors")
    _stage(download, md, utils, dl_path, signature=None, fullname="new-model.safetensors")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"created by another task")
    with pytest.raises(RuntimeError, match="changed after"):
        await md._download_complete("replacement")
    with open(path, "rb") as f:
        assert f.read() == b"created by another task"


@pytest.mark.asyncio
async def test_failed_install_restores_the_old_model_and_sidecars(env, monkeypatch):
    download, md, utils, dl_path, path, sidecars = env
    _stage(download, md, utils, dl_path, signature=download._model_signature(path))

    real_replace = os.replace

    def fail(source, target):
        if str(source).endswith(".download"):
            raise OSError("simulated disk failure")
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="simulated"):
        await md._download_complete("replacement")
    with open(path, "rb") as f:
        assert f.read() == b"old model"
    assert all(os.path.exists(p) for p in sidecars)


def test_replace_signature_detects_same_size_rewrite(tmp_path):
    download = import_ext("download")
    path = tmp_path / "model"
    path.write_bytes(b"abc")
    first_stat = path.stat()
    first = download._model_signature(str(path))
    path.write_bytes(b"xyz")
    os.utime(path, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns + 1_000_000))
    assert download._model_signature(str(path)) != first


def test_task_content_roundtrip_preserves_replacement_options():
    download = import_ext("download")
    task = download.TaskContent(replaceExisting="true", replaceSignature="1:2", revision="a" * 40)
    restored = download.TaskContent(**task.to_dict())
    assert restored.replace_existing
    assert restored.replace_signature == "1:2"
    assert restored.revision == "a" * 40


@pytest.mark.asyncio
async def test_failed_first_backup_move_never_deletes_the_original(env, monkeypatch):
    """If the very first os.replace (model -> backup) fails, rollback must
    leave the original model and every sidecar exactly where they were."""
    download, md, utils, dl_path, path, sidecars = env
    _stage(download, md, utils, dl_path, signature=download._model_signature(path))
    real_replace = os.replace

    def fail(source, target):
        if str(source) == path and ".bak" in str(target):
            raise OSError("simulated backup failure")
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="simulated backup failure"):
        await md._download_complete("replacement")
    with open(path, "rb") as f:
        assert f.read() == b"old model"
    assert all(os.path.exists(p) for p in sidecars)


@pytest.mark.asyncio
async def test_sidecar_edited_while_downloading_aborts(env):
    download, md, utils, dl_path, path, sidecars = env
    signature = download._model_signature(path)
    _stage(download, md, utils, dl_path, signature=signature)
    with open(sidecars[0], "wb") as f:
        f.write(b"user edited notes")
    with pytest.raises(RuntimeError, match="changed after"):
        await md._download_complete("replacement")
    with open(path, "rb") as f:
        assert f.read() == b"old model"
    with open(sidecars[0], "rb") as f:
        assert f.read() == b"user edited notes"


@pytest.mark.asyncio
async def test_pinned_replacement_rejects_branch_revision(download_env):
    _download, md, _utils, _download_path = download_env
    with pytest.raises(RuntimeError, match="full 40-character commit hashes"):
        await md.create_model_download_task(
            {
                "type": "checkpoints",
                "pathIndex": 0,
                "fullname": "model.safetensors",
                "downloadPlatform": "huggingface",
                "replaceExisting": True,
                "revision": "main",
            },
            None,
        )


@pytest.mark.asyncio
async def test_mirror_download_uses_http_without_mutating_xet(download_env, monkeypatch):
    """A mirror transfer must take the classic HTTP path and leave the
    huggingface_hub Xet constant untouched (no process-wide disable)."""
    download, md, _utils, _dl_path = download_env
    hf_endpoint = import_ext("hf_endpoint")
    monkeypatch.setattr(hf_endpoint, "huggingface_endpoint", lambda: hf_endpoint.MIRROR_ENDPOINT)
    task_id = "mirror-task"
    md.set_task_content(
        task_id,
        download.TaskContent(
            type="checkpoints",
            pathIndex=0,
            fullname="model.safetensors",
            description="",
            downloadPlatform="huggingface",
            downloadUrl="https://hf-mirror.com/owner/repo/resolve/main/model.safetensors",
            sizeBytes=1,
        ),
    )
    called = {}

    async def fake_http(task_id, headers, progress_callback, interval=1.0):
        called["http"] = task_id

    monkeypatch.setattr(md, "download_model_file_http", fake_http)

    async def noop(task_status):
        pass

    await md.download_model_file_hf(task_id, noop)
    assert called == {"http": task_id}
    try:
        from huggingface_hub import constants

        assert constants.HF_HUB_DISABLE_XET is False
    except ImportError:
        pass
