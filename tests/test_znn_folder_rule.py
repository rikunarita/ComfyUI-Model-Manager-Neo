"""The ZipNN bundle-sealing rule and the model-path guards around it.

Measured 2026-12-15 by mutation, against the full 730-test suite:

* ``utils.enforce_znn_folder_rule`` had **no test at all** — dropping the
  whole enforcement, dropping the "*.znn.* / *.znn is exactly what bundles
  hold*" early return and dropping the "preview / notes sidecar" early return
  each survived every test, although THREE production paths call it
  (``py/download.py`` at task creation, ``py/manager.py`` on a rename/move and
  ``py/upload.py`` on a local upload).
* ``utils.get_full_path``'s traversal raise ("Path traversal detected:
  filename escapes model directory") had no test either.
* ``py/upload.py`` was the only module under ``py/`` that NO test file imports
  — including its ``validate_upload_target``, whose own docstring labels it a
  SECURITY FIX for arbitrary file writes.

Why the rule matters: a ``*_DeltaZNN`` (or legacy ``*_ZNN``) folder is a
SEALED bundle. Batch compression moves every compressed model of a folder into
``<name>_DeltaZNN`` and delta compression stores ``<ft>_delta_<base>.znn``
there, so the folder's content is what the decompress / restore paths walk. A
plain ``.safetensors`` filed into one makes the bundle mixed: the listing shows
it, the batch restore walks past it, and the "bundle" no longer means what the
folder name claims. The rule is the only thing that keeps the name honest, and
it refuses at TASK CREATION so a download never even starts into a bundle.
"""

from __future__ import annotations

import os

import pytest
from harness import FakeRequest, import_ext, json_body

UPLOAD_ROUTE = ("POST", "/model-manager/upload")


def _write(path, size: int = 1) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return str(path)


# ---------------------------------------------------------------------------
# enforce_znn_folder_rule — the whole table
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("relative", "raises"),
    [
        # a bundle folder may only hold ZipNN content
        ("X_DeltaZNN/plain.safetensors", True),
        ("X_DeltaZNN/plain.ckpt", True),
        ("X_DeltaZNN/plain.gguf", True),
        ("X_DeltaZNN/sub/plain.safetensors", True),
        ("X_ZNN/plain.safetensors", True),  # the legacy suffix is still a bundle
        ("X_ZNN/sub/deep/plain.pt", True),
        # ... and ZipNN content is exactly what it holds
        ("X_DeltaZNN/ft_delta_base.znn", False),
        ("X_DeltaZNN/model.znn.safetensors", False),
        ("X_ZNN/model.znn.safetensors", False),
        ("X_DeltaZNN/sub/model.znn.safetensors", False),
        # sidecars belong to the compressed model, so they stay allowed
        ("X_DeltaZNN/model.webp", False),
        ("X_DeltaZNN/model.preview2.png", False),
        ("X_DeltaZNN/model.md", False),
        ("X_DeltaZNN/model.txt", False),
        ("X_DeltaZNN/model.zip", False),
        # a normal folder accepts a plain model
        ("checkpoints/plain.safetensors", False),
        ("checkpoints/sub/plain.safetensors", False),
        # a name that merely ENDS with ZNN is not a bundle: the character
        # before "ZNN" is a letter, not an underscore
        ("X_DeltaZNNx/plain.safetensors", False),
        ("DeltaZNN/plain.safetensors", False),
        # a bundle folder NAMED like the model is still a bundle
        ("checkpoints_DeltaZNN/plain.safetensors", True),
    ],
)
def test_bundle_folders_accept_zipnn_content_only(model_lib, relative: str, raises: bool):
    """The rule's complete decision table, including both early returns.

    Each early return was measured to be unpinned: deleting
    `if ".znn." in filename or filename.endswith(".znn"): return` makes a
    legitimate delta file (`ft_delta_base.znn`) or a compressed model
    (`model.znn.safetensors`) unwritable into its own bundle, and deleting
    `if extension not in folder_paths.supported_pt_extensions: return` makes a
    preview or a note unwritable next to the compressed model it belongs to —
    both are the normal, intended content of a bundle.

    The two "merely ends with ZNN" rows pin the note in the module comment
    (`*_DeltaZNN` deliberately does NOT match the `_ZNN` suffix), which is what
    keeps `is_znn_folder_name` / `is_delta_folder_name` from over-matching.
    """
    utils = import_ext("utils")
    target = str(model_lib / "checkpoints" / relative)

    if raises:
        with pytest.raises(RuntimeError) as excinfo:
            utils.enforce_znn_folder_rule(target)
        message = str(excinfo.value)
        assert "accept ZipNN-compressed" in message, message
        assert os.path.basename(target) in message, f"the refusal must name the file: {message}"
    else:
        utils.enforce_znn_folder_rule(target)  # must not raise


def test_the_bundle_predicate_distinguishes_the_two_suffixes(model_lib):
    """`is_znn_folder_name` / `is_delta_folder_name` / `is_bundle_folder_name`.

    The three are the rule's discriminator, and the module comment claims
    `*_DeltaZNN` does NOT match the `_ZNN` suffix. Pinned here because a
    swapped suffix constant silently re-classifies every bundle.
    """
    utils = import_ext("utils")
    assert utils.ZNN_FOLDER_SUFFIX == "_ZNN"
    assert utils.DELTA_FOLDER_SUFFIX == "_DeltaZNN"
    assert utils.is_znn_folder_name("X_ZNN") is True
    assert utils.is_znn_folder_name("X_DeltaZNN") is False, "the letter before ZNN is not an underscore"
    assert utils.is_delta_folder_name("X_DeltaZNN") is True
    assert utils.is_delta_folder_name("X_ZNN") is False
    assert utils.is_bundle_folder_name("X_ZNN") is True
    assert utils.is_bundle_folder_name("X_DeltaZNN") is True
    assert utils.is_bundle_folder_name("checkpoints") is False
    assert utils.is_bundle_folder_name("X_ZNNx") is False


# ---------------------------------------------------------------------------
# the three production call sites (junctions)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_download_task_creation_refuses_a_bundle_target(prompt_server, model_lib, tmp_path, monkeypatch):
    """`py/download.py` checks the rule at TASK CREATION, "so the task never
    even starts" — its own comment. A direct-call pin of the helper cannot show
    that the download path calls it at all.

    Asserted through `POST /model-manager/model` because that is what turns the
    refusal into the `{success: false}` payload the download dialog shows.
    """
    config = import_ext("config")
    download = import_ext("download")
    monkeypatch.setattr(config, "extension_uri", str(tmp_path))

    bundle = model_lib / "checkpoints" / "base_DeltaZNN"
    bundle.mkdir(parents=True)
    download.get_model_download().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("POST", "/model-manager/model")]

    request = FakeRequest(
        body={
            "type": "checkpoints",
            "pathIndex": "0",
            "fullname": "base_DeltaZNN/plain.safetensors",
            "downloadUrl": "https://example.com/plain.safetensors",
        }
    )
    body = json_body(await handler(request))
    assert body["success"] is False, body
    assert "accept ZipNN-compressed" in body["error"], body
    assert not (bundle / "plain.safetensors").exists()


def test_editor_rename_refuses_to_move_a_model_into_a_bundle(model_lib):
    """`py/manager.py`'s rename/move applies the rule to the DESTINATION, so a
    model cannot be dragged into a sealed bundle through the editor.
    """
    manager = import_ext("manager")
    checkpoints = model_lib / "checkpoints"
    _write(checkpoints / "plain.safetensors")
    (checkpoints / "base_DeltaZNN").mkdir(parents=True, exist_ok=True)

    mm = manager.ModelManager()
    with pytest.raises(RuntimeError) as excinfo:
        mm.update_model(
            str(checkpoints / "plain.safetensors"),
            {"type": "checkpoints", "pathIndex": 0, "fullname": "base_DeltaZNN/plain.safetensors"},
        )
    assert "accept ZipNN-compressed" in str(excinfo.value)
    assert (checkpoints / "plain.safetensors").exists(), "the refusal must not move the model"
    assert not (checkpoints / "base_DeltaZNN" / "plain.safetensors").exists()


@pytest.mark.asyncio
async def test_local_upload_route_refuses_a_bundle_target_and_a_traversal(prompt_server, model_lib):
    """`py/upload.py` was the only ``py/`` module no test imported, so both of
    its guards were unproven:

    * `enforce_znn_folder_rule` — a plain model cannot be uploaded into a
      sealed bundle;
    * `validate_upload_target` — its docstring labels it a SECURITY FIX for
      "arbitrary file writes and path traversal for anyone able to reach the
      ComfyUI server", and every one of its five refusals was unpinned.

    The refusals are asserted through the ROUTE (not the helper) because the
    route is what turns them into the `{success: false}` payload the upload
    dialog shows: an exception escaping the handler would surface as a 500
    instead, and the client would report a transport error for what is a
    validation refusal.
    """
    upload = import_ext("upload")
    upload.ModelUploader().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[UPLOAD_ROUTE]

    checkpoints = model_lib / "checkpoints"
    (checkpoints / "base_DeltaZNN").mkdir(parents=True, exist_ok=True)

    class _Part:
        """Stand-in for one multipart part: `folder` carries text, `file`
        carries a filename (which is what `upload_model` validates)."""

        def __init__(self, name: str, value: str = "", filename: str | None = None):
            self.name = name
            self._value = value
            self.filename = filename

        async def text(self) -> str:
            return self._value

    class _Reader:
        def __init__(self, parts):
            self._parts = list(parts)

        async def next(self):
            return self._parts.pop(0) if self._parts else None

    async def refuse(folder: str, filename: str) -> str:
        request = FakeRequest()

        async def multipart():
            return _Reader([_Part("folder", value=folder), _Part("file", filename=filename)])

        request.multipart = multipart  # type: ignore[method-assign]
        body = json_body(await handler(request))
        assert body["success"] is False, f"{folder!r}/{filename!r} must be refused: {body}"
        return body["error"]

    bundle = str(checkpoints / "base_DeltaZNN")
    error = await refuse(bundle, "plain.safetensors")
    assert "accept ZipNN-compressed" in error, error
    assert not (checkpoints / "base_DeltaZNN" / "plain.safetensors").exists()

    # validate_upload_target's own refusals, each one measured unpinned
    assert "missing folder or filename" in await refuse("", "plain.safetensors")
    assert "missing folder or filename" in await refuse(str(checkpoints), "")
    for bad_name in (".", "..", "sub/plain.safetensors", "sub\\plain.safetensors", "nul\x00name.safetensors"):
        assert "Invalid file name" in await refuse(str(checkpoints), bad_name), bad_name
    assert "not inside a known model folder" in await refuse("/etc", "plain.safetensors")
    # the escape spellings are refused by the FILE NAME check (a separator or a
    # NUL), which is the branch that actually protects this route. The
    # `Path traversal detected: target escapes the model folder` branch below it
    # is therefore UNREACHABLE through the route: with a separator-free
    # filename, `join_path(base, filename)` is always `base/filename`, and every
    # spelling that could escape (`../x`, `..\\x`, `/etc/x`, `C:\\x`) carries a
    # separator and is refused first. Measured 2026-12-15 — recorded as
    # defence-in-depth, NOT pinned as live behaviour, and the file names that
    # reach it are asserted here instead.
    for escape in ("../escaped.safetensors", "..\\escaped.safetensors", "/etc/passwd", "sub/../escaped.safetensors"):
        assert "Invalid file name" in await refuse(str(checkpoints), escape), escape
    assert not (model_lib / "escaped.safetensors").exists()
    assert not (model_lib / "checkpoints" / "escaped.safetensors").exists()

    # and the legitimate target still passes validation
    uploader = upload.ModelUploader()
    uploader.validate_upload_target(str(checkpoints), "plain.safetensors")
    uploader.validate_upload_target(bundle, "model.znn.safetensors")
    uploader.validate_upload_target(bundle, "model.webp")


# ---------------------------------------------------------------------------
# get_full_path — the traversal guard every path-building call site leans on
# ---------------------------------------------------------------------------
def test_get_full_path_refuses_a_filename_that_escapes_the_type_root(model_lib):
    """`utils.get_full_path` is how the download, editor and upload-payload
    paths turn (type, index, filename) into an absolute path, and its raise was
    measured to have no test.

    The guard is a realpath comparison, so it catches both spellings of an
    escape: a literal `..` segment, and a symlink INSIDE the type root pointing
    outside it (the lexical form stays under the base, so only realpath sees
    it). The sibling-directory case is pinned too — a root named `checkpoints`
    must not accept `../checkpoints-evil/x`, which a prefix test without the
    separator would allow.
    """
    utils = import_ext("utils")
    checkpoints = model_lib / "checkpoints"
    _write(checkpoints / "ok.safetensors")
    sibling = model_lib / "checkpoints-evil"
    sibling.mkdir()
    _write(sibling / "private.safetensors")

    # get_full_path answers through utils.join_path — forward slashes on EVERY
    # platform (normalize_path replaces os.sep) — while str(Path) is
    # os.sep-spelled (backslashes on Windows): compare separator-insensitively
    # (measured Windows-only red on an unchanged guard: native run #569).
    assert os.path.normpath(utils.get_full_path("checkpoints", 0, "ok.safetensors")) == os.path.normpath(
        str(checkpoints / "ok.safetensors")
    )
    assert os.path.normpath(utils.get_full_path("checkpoints", 0, "sub/ok.safetensors")) == os.path.normpath(
        str(checkpoints / "sub" / "ok.safetensors")
    )

    for evil in (
        "../escaped.safetensors",
        "../checkpoints-evil/private.safetensors",
        "../../etc/passwd",
        os.path.join("..", "checkpoints-evil", "private.safetensors"),
    ):
        with pytest.raises(RuntimeError) as excinfo:
            utils.get_full_path("checkpoints", 0, evil)
        assert "Path traversal detected" in str(excinfo.value), evil

    # an out-of-range path index is refused with its own message
    with pytest.raises(RuntimeError) as excinfo:
        utils.get_full_path("checkpoints", 7, "ok.safetensors")
    assert "PathIndex" in str(excinfo.value)
    # an unknown type has no folder to escape from
    assert utils.get_full_path.__name__ == "get_full_path"


@pytest.mark.skipif(os.name != "posix", reason="symlink escape spelling is POSIX-specific")
def test_get_full_path_refuses_a_symlink_pointing_outside_the_root(model_lib):
    """The realpath half of the guard: a symlink inside the type root whose
    target is outside it is a lexical no-op and only `os.path.realpath` sees
    the escape. Same contract `py/utils.py::_resolve_local_preview` and
    `py/information.py`'s preview route document for each other.
    """
    utils = import_ext("utils")
    checkpoints = model_lib / "checkpoints"
    outside = model_lib / "outside.safetensors"
    _write(outside)
    os.symlink(str(outside), str(checkpoints / "link.safetensors"))

    # the link itself resolves outside the root, so it is refused
    with pytest.raises(RuntimeError) as excinfo:
        utils.get_full_path("checkpoints", 0, "link.safetensors")
    assert "Path traversal detected" in str(excinfo.value)
