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
    # The route builds the served path through utils.join_path, whose
    # normalize_path spells separators with FORWARD SLASHES on every platform,
    # while str(Path) is os.sep-spelled (backslashes on Windows). Compare
    # separator-insensitively — a raw string equality here is a Windows-only
    # red on an unchanged route (measured: native run #569, the windows cells).
    import os

    assert [os.path.normpath(p) for p in served] == [os.path.normpath(str(downloads / "task-1.webp"))], served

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


# ---------------------------------------------------------------------------
# the delivery side of the preview pipeline: the (mtime_ns, size) encode cache,
# its bound, its pool, and the ETag the cache sits behind. Every mutation named
# in a docstring below was measured SURVIVING the whole suite before its pin.
# ---------------------------------------------------------------------------
def _png(rgb: tuple[int, int, int], size: tuple[int, int] = (8, 8)) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, "PNG")
    return buf.getvalue()


def _preview_handler(prompt_server):
    information = import_ext("information")
    information.Information().add_routes(prompt_server.routes)
    return prompt_server.routes.handlers[("GET", "/model-manager/preview/{type}/{index}/{filename:.*}")]


def _clear_encode_cache():
    information = import_ext("information")
    saved = dict(information._PREVIEW_ENCODE_CACHE)
    information._PREVIEW_ENCODE_CACHE.clear()
    return saved


@pytest.mark.asyncio
async def test_preview_etag_carries_the_size_as_well_as_the_mtime(prompt_server, model_lib):
    """The preview ETag is `"<mtime_ns>-<size>"`, and BOTH halves are load-bearing.

    Measured: dropping the `-{size:x}` half survived the whole suite. The ETag is
    what makes `Cache-Control: private, no-cache` work — the browser revalidates
    every use, and a matching ETag is answered with a 304 that keeps the cached
    bytes. A tool that rewrites a preview while preserving its mtime
    (`shutil.copy2`, `rsync -t`, most editors' atomic-save) therefore produced
    the SAME ETag for different bytes: the client kept the old picture forever,
    which is precisely the "the primary swap reverted" defect the
    `PREVIEW_CACHE_CONTROL` note records. The mtime half is pinned alongside it
    so neither component can be dropped alone.
    """
    import os

    root = model_lib / "checkpoints"
    (root / "ok.png").write_bytes(_png((200, 30, 30)))
    handler = _preview_handler(prompt_server)
    fixed = 1_700_000_000_000_000_000
    # NTFS keeps file times on a 100 ns grid: a +1 ns move is rounded BACK to
    # the same instant there, so "the mtime moved" is unobservable on Windows
    # and the ETag-difference assertions below fail (measured: native run
    # #569). Step by a whole second — a multiple of the 100 ns grid and of the
    # finer grids Linux/macOS use — while `fixed` itself stays exactly
    # representable (…000 ns), so the pin round-trips on every platform.
    step = 1_000_000_000

    async def etag() -> str:
        request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": "ok.png"})
        return (await handler(request)).headers["ETag"]

    first = await etag()
    assert first.count("-") == 1 and first.startswith('"') and first.endswith('"'), first

    # same mtime_ns, DIFFERENT size -> a different ETag (the size half)
    os.utime(root / "ok.png", ns=(fixed, fixed))
    pinned_mtime = await etag()
    (root / "ok.png").write_bytes(_png((30, 30, 200), size=(24, 24)))
    os.utime(root / "ok.png", ns=(fixed, fixed))
    assert os.stat(root / "ok.png").st_mtime_ns == fixed, "fixture precondition: the mtime is really pinned"
    resized = await etag()
    assert resized != pinned_mtime, "a rewritten preview must not keep the old ETag"

    # same size, DIFFERENT mtime_ns -> a different ETag (the mtime half)
    same_size = (root / "ok.png").read_bytes()
    os.utime(root / "ok.png", ns=(fixed + step, fixed + step))
    assert (await etag()) != resized, "an mtime-only change is still a new entity"
    (root / "ok.png").write_bytes(same_size)
    os.utime(root / "ok.png", ns=(fixed, fixed))
    assert await etag() == resized, "the same (mtime_ns, size) pair is stable across requests"


def test_preview_encode_cache_invalidates_on_a_changed_file(tmp_path):
    """`get_image_preview_data` memoises against (mtime_ns, size) — and must
    notice when either moves.

    Measured: reducing the validity check to `if hit is not None` survived the
    whole suite, i.e. nothing proved the cache ever invalidates. That is the
    server-side half of the "primary preview swap" contract: the route's ETag is
    computed from the FILE, so a re-encoded preview answers with a fresh ETag
    while the cache behind it keeps serving the OLD WebP bytes — a 200 with stale
    content under a new tag, which no client-side `no-cache` can undo.

    The mtimes are pinned with `os.utime` instead of being left to the clock:
    measured on this sandbox's overlayfs, five successive writes in a row all
    report the SAME `st_mtime_ns`, so a test that relies on wall-clock movement
    would exercise the size half only and pass while the mtime half rotted.
    """
    import os

    information = import_ext("information")
    info = information.Information()
    saved = _clear_encode_cache()
    PINNED_MTIME = 1_700_000_000_000_000_000
    # A +1 ns mtime move rounds back on the NTFS 100 ns grid and the
    # "fixture precondition" pins fail there (measured: native run #569); a
    # whole-second step is observable on every platform the suite runs on.
    STEP = 1_000_000_000
    try:
        path = tmp_path / "a.png"

        def rewrite(rgb: tuple[int, int, int], size: tuple[int, int], mtime: int) -> None:
            path.write_bytes(_png(rgb, size=size))
            os.utime(path, ns=(mtime, mtime))
            assert os.stat(path).st_mtime_ns == mtime, "fixture precondition: the mtime is pinned"

        rewrite((200, 30, 30), (8, 8), PINNED_MTIME)
        first = info.get_image_preview_data(str(path)).getvalue()
        assert first[:4] == b"RIFF" and first[8:12] == b"WEBP", "the memoised value is a WebP"
        # unchanged (mtime_ns, size) -> the memoised bytes, no re-encode
        assert info.get_image_preview_data(str(path)).getvalue() == first
        key = os.path.realpath(str(path))
        assert key in information._PREVIEW_ENCODE_CACHE, "the entry is keyed by realpath"
        assert information._PREVIEW_ENCODE_CACHE[key][:2] == (PINNED_MTIME, path.stat().st_size)

        # DIFFERENT mtime_ns, same size -> re-encoded (the mtime half)
        same_size = path.stat().st_size
        rewrite((30, 200, 30), (8, 8), PINNED_MTIME + STEP)
        assert path.stat().st_size == same_size, "fixture precondition: the size is unchanged"
        mtime_moved = info.get_image_preview_data(str(path)).getvalue()
        assert mtime_moved != first, "a moved mtime must not be served from the cache"

        # SAME mtime_ns, DIFFERENT size -> re-encoded (the size half)
        rewrite((30, 30, 200), (24, 24), PINNED_MTIME + STEP)
        assert path.stat().st_size != same_size, "fixture precondition: the size moved"
        size_moved = info.get_image_preview_data(str(path)).getvalue()
        assert size_moved != mtime_moved, "a size-only change must not be served from the cache"
    finally:
        information._PREVIEW_ENCODE_CACHE.clear()
        information._PREVIEW_ENCODE_CACHE.update(saved)


def test_preview_encode_cache_is_bounded(tmp_path):
    """The encode cache evicts past `_PREVIEW_ENCODE_LIMIT`.

    Mirrors `test_avatar_owner_cache_is_bounded` / `test_forget_task_bounds_the_
    bookkeeping_table`: every entry holds an encoded WebP of the preview, and
    nothing else inspects the table, so deleting the eviction loop survived the
    whole suite — an unbounded table here grows with every distinct preview a
    long-lived ComfyUI session touches.
    """
    import os

    information = import_ext("information")
    info = information.Information()
    limit = information._PREVIEW_ENCODE_LIMIT
    saved = _clear_encode_cache()
    try:
        paths = []
        for i in range(limit + 5):
            path = tmp_path / f"p{i}.png"
            path.write_bytes(_png((i * 7 % 256, 40, 90), size=(8, 8)))
            info.get_image_preview_data(str(path))
            paths.append(os.path.realpath(str(path)))
        table = information._PREVIEW_ENCODE_CACHE
        assert len(table) <= limit, f"the encode cache must stay bounded: {len(table)} > {limit}"
        assert paths[0] not in table, "the oldest entry is evicted first"
        assert paths[limit - 1] in table
        assert paths[limit + 4] in table, "the newest entry is the one that triggered the eviction"
    finally:
        information._PREVIEW_ENCODE_CACHE.clear()
        information._PREVIEW_ENCODE_CACHE.update(saved)


@pytest.mark.asyncio
async def test_preview_encode_runs_on_the_cpu_pool(prompt_server, model_lib, monkeypatch):
    """The WebP re-encode is CPU work and must be handed to the cpu pool.

    Mirrors `test_run_hub_upload_keeps_hash_on_the_cpu_pool_and_net_on_the_io_
    pool`: the route has one blocking millisecond-scale leg (PIL decode +
    thumbnail + WebP save) and the io pool is the eight-slot pool that downloads,
    hub calls and hygiene walks share. Measured: `utils.cpu_executor()` ->
    `utils.io_executor()` at this call site survived the whole suite — no test
    observes which pool a preview encode lands on, and a grid refresh of a
    thousand models would otherwise starve an in-flight download of the very
    threads it reports progress from (the failure the two pools exist to
    prevent).
    """
    information = import_ext("information")
    root = model_lib / "checkpoints"
    (root / "ok.png").write_bytes(_png((200, 30, 30)))
    handler = _preview_handler(prompt_server)

    original = information.Information.get_image_preview_data
    seen: dict[str, str] = {}

    def spy(self, filename: str):
        seen["thread"] = threading.current_thread().name
        return original(self, filename)

    monkeypatch.setattr(information.Information, "get_image_preview_data", spy)
    request = FakeRequest(match_info={"type": "checkpoints", "index": "0", "filename": "ok.png"})
    response = await handler(request)
    assert response.status == 200
    assert response.headers["Content-Type"] == "image/webp"
    assert seen["thread"].startswith("mm-cpu"), seen


def test_not_modified_accepts_a_conditional_etag_list():
    """`If-None-Match` may carry a LIST of entity tags (RFC 9110 §13.1.2), and
    `_not_modified` parses it — that parsing was unpinned.

    Measured: reducing the helper to `header == etag` survived the whole suite,
    because every existing request sends exactly one tag. A client (or an
    intermediary) that forwards a list then gets a full 200 body instead of the
    304 it earned — a bandwidth regression on every revalidated preview and SVG,
    not a correctness break, which is exactly why nothing noticed.
    """
    information = import_ext("information")
    etag = '"svg-0123456789abcdef"'

    def header(value: str):
        request = FakeRequest()
        request.headers = {"If-None-Match": value}
        return request

    assert information._not_modified(header(etag), etag), "the single-tag form"
    assert information._not_modified(header(f'"other", {etag}'), etag), "a list with a leading entry"
    assert information._not_modified(header(f'{etag}, "other"'), etag), "a list with a trailing entry"
    assert information._not_modified(header(f'"a","{etag[1:-1]}a",{etag}'), etag), "unspaced separators"
    assert not information._not_modified(header('"a","b"'), etag), "a list that does not contain our tag"
    assert not information._not_modified(header(""), etag), "no conditional header"
    assert not information._not_modified(header("*"), etag), "the wildcard is not our tag"
