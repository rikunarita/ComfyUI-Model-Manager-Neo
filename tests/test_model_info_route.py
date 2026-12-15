"""model-detail route executorization: the model-detail route must not block the loop.

Regression test for the model-detail route executorization fix: ``GET /model-manager/model/...``
used to call ``ModelManager.get_model_info`` inline on the event loop, so a
multi-megabyte MoE header parse froze the whole server (websockets
included). The fix hands the call to the IO executor - this test asserts
(a) the work runs on an ``mm-io`` pool thread and (b) the event loop keeps
servicing other coroutines while it runs.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from harness import FakeRequest, import_ext, json_body

# The preview-route pin below imports py/information.py, whose MODULE-level
# imports are markdownify + PIL (same guard and same reasoning as
# tests/test_http.py: a minimal environment must report a clear skip instead of
# a collection error that hides the real result).
pytest.importorskip("markdownify", reason="py/information.py needs markdownify (pip install -r requirements.txt)")
pytest.importorskip("PIL", reason="py/information.py needs pillow")

ROUTE = ("GET", "/model-manager/model/{type}/{index}/{filename:.*}")


def _make_model(model_lib):
    from harness import synth_f32, write_safetensors

    path = model_lib / "checkpoints" / "detail.safetensors"
    write_safetensors(
        path,
        {"weight": ("F32", [4, 4], synth_f32(16))},
        metadata={"format": "pt"},
    )
    return path


@pytest.mark.asyncio
async def test_model_info_runs_off_loop(prompt_server, model_lib):
    manager = import_ext("manager")
    _make_model(model_lib)

    manager.ModelManager().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[ROUTE]

    observed: dict[str, str] = {}

    def slow_info(self, model_path: str):
        observed["thread"] = threading.current_thread().name
        time.sleep(0.4)
        return {"metadata": {}, "description": None, "tensors": []}

    original = manager.ModelManager.get_model_info
    manager.ModelManager.get_model_info = slow_info  # type: ignore[method-assign]

    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.02)

    tick_task = asyncio.create_task(ticker())
    try:
        request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": "detail.safetensors"})
        response = await handler(request)
    finally:
        tick_task.cancel()
        manager.ModelManager.get_model_info = original  # type: ignore[method-assign]

    body = json_body(response)
    assert body["success"] is True
    # (a) executed on the dedicated IO pool, not the loop thread
    assert observed["thread"].startswith("mm-io"), observed
    # (b) the loop kept ticking during the 0.4 s sleep (>=5 ticks of 20 ms)
    assert ticks >= 5, ticks


@pytest.mark.asyncio
async def test_model_info_real_payload(prompt_server, model_lib):
    """Unpatched: the route returns metadata/description/tensors."""
    manager = import_ext("manager")
    _make_model(model_lib)
    manager.ModelManager().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[ROUTE]

    request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": "detail.safetensors"})
    body = json_body(await handler(request))
    assert body["success"] is True
    data = body["data"]
    assert data["metadata"] == {"format": "pt"}
    assert data["description"] is None
    assert data["tensors"] == [{"name": "weight", "dtype": "F32", "shape": [4, 4]}]


@pytest.mark.asyncio
async def test_model_info_missing_file_is_error_not_crash(prompt_server, model_lib):
    manager = import_ext("manager")
    manager.ModelManager().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[ROUTE]

    request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": "ghost.safetensors"})
    body = json_body(await handler(request))
    assert body["success"] is False
    assert "not found" in body["error"]


@pytest.mark.asyncio
async def test_preview_route_containment_is_a_separator_boundary_not_a_prefix(prompt_server, model_lib):
    """The delivery route's realpath guard is the SAME contract as
    `py/utils.py::_resolve_local_preview`'s — its docstring names this route as
    the origin — so both halves need the sibling-prefix case pinned.

    Measured: loosening `real_abs == real_base or real_abs.startswith(real_base
    + os.sep)` to `real_abs.startswith(real_base)` survived the whole suite,
    because every existing traversal pin escapes to the PARENT. With the type
    root at `<models>/checkpoints`, the loose spelling lets
    `../checkpoints-evil/x.png` through — a sibling directory that merely shares
    the root's name prefix — and the route then serves (and re-encodes) any file
    of that neighbour to anyone who can reach the server. The route's `filename`
    comes straight out of the URL, so it is not trusted input.

    The missing-file 404 is pinned alongside it: dropping the `isfile` gate turns
    a deleted preview into an `os.stat` traceback (a 500) instead of the
    documented 404 the client falls back from.
    """
    import io
    import os

    from aiohttp import web
    from PIL import Image

    def png(rgb: tuple[int, int, int]) -> bytes:
        # a REAL png: the route re-encodes through PIL, so a magic-bytes stub
        # would fail inside _encode_preview instead of at the containment guard
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), rgb).save(buf, "PNG")
        return buf.getvalue()

    information = import_ext("information")
    (model_lib / "checkpoints" / "ok.png").write_bytes(png((200, 30, 30)))
    sibling = model_lib / "checkpoints-evil"
    sibling.mkdir()
    (sibling / "private.png").write_bytes(png((10, 200, 10)))

    information.Information().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/preview/{type}/{index}/{filename:.*}")]

    async def status(filename: str):
        request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": filename})
        try:
            return (await handler(request)).status
        except web.HTTPException as exc:  # raised directly when the handler is called
            return exc.status_code

    assert await status("ok.png") != 404, "the legitimate in-root preview still serves"
    assert await status("../checkpoints-evil/private.png") == 404, (
        "a sibling directory sharing the root's name prefix is NOT inside the root"
    )
    assert await status("../private.png") == 404, "the parent escape stays refused"
    assert await status("ghost.png") == 404, "a missing preview is a 404, never a 500"
    assert os.path.isfile(model_lib / "checkpoints" / "ok.png")


# ---------------------------------------------------------------------------
# GET /model-manager/preview/download/{filename}
#
# Measured 2026-12-15: this route had NO test at all, and deleting its
# basename guard survived all 730 tests.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_download_preview_route_refuses_a_separator_smuggled_through_encoding(
    prompt_server, tmp_path, monkeypatch
):
    """The basename check is the ONLY thing keeping this route inside the
    downloads directory, and aiohttp's single-segment matcher does not do it
    for us.

    Measured against aiohttp 3.14.1 (`/home/user/probe/router_encoding.py`):
    `..%2Fsecret.txt`, `%2e%2e%2fsecret.txt` and `..%2f..%2fetc%2fpasswd` all
    reach `match_info["filename"]` already DECODED to `../secret.txt` /
    `../../etc/passwd` — the `{filename}` pattern's "one segment" is a property
    of the encoded path, not of the value the handler gets. The route then does
    `utils.join_path(get_download_path(), filename)` and answers
    `web.FileResponse(...)`, so without the guard any file the ComfyUI process
    may open is served to anyone who can reach the server. The sibling route
    (`/model-manager/preview/{type}/{index}/{filename:.*}`) has a realpath
    containment guard precisely because its filename is untrusted URL input;
    this one relies on the basename check alone, which makes the check
    load-bearing rather than decorative.
    """
    from aiohttp import web

    config = import_ext("config")
    information = import_ext("information")

    monkeypatch.setattr(config, "extension_uri", str(tmp_path))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "task-1.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")

    information.Information().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/preview/download/{filename}")]

    served: list[str] = []
    real_file_response = information.web.FileResponse

    def recording_response(path, **kwargs):
        served.append(str(path))
        return real_file_response(path, **kwargs)

    monkeypatch.setattr(information.web, "FileResponse", recording_response)

    async def status(filename: str):
        request = FakeRequest(match_info={"filename": filename})
        try:
            return (await handler(request)).status
        except web.HTTPException as exc:  # raised directly when the handler is called
            return exc.status_code

    assert await status("task-1.webp") == 200, "a legitimate task preview still serves"
    assert served == [str(downloads / "task-1.webp")], served

    for evil in (
        "../secret.txt",  # what aiohttp hands the handler for `..%2Fsecret.txt`
        "../../etc/passwd",  # `..%2f..%2fetc%2fpasswd`
        "sub/task-1.webp",  # `sub%2Ftask-1.webp`
        "..\\secret.txt",  # the Windows spelling of the same escape
        "",  # an empty segment
    ):
        served.clear()
        assert await status(evil) == 404, f"{evil!r} must be refused, never served"
        assert served == [], f"{evil!r} must never reach FileResponse: {served}"

    assert await status("ghost.webp") == 404, "a missing preview is a 404, never a 500"
    assert not (tmp_path / "secret.txt").is_symlink()
