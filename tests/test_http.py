"""aiohttp migration - the requests -> aiohttp unification.

The acceptance condition for aiohttp migration: behaviour parity
(timeouts / error wording / what the UI shows) plus mock tests that do not
depend on a live API. Every test here therefore runs against a LOCAL aiohttp server (no network, no
recorded fixtures to go stale) and pins the parts of the old `requests`
behaviour that reach the user:

* the HTTP-status error wording (`"403 Client Error: Forbidden for url: ..."`)
  and the `.response.status_code` attribute the Civitai 401 hint reads;
* the per-provider degradation of the search sweep (one failing provider must
  not fail the others, a hanging one becomes `"search timed out"`);
* the avatar users -> organizations fallback and its cache;
* the by-hash lookup order (first notation that hits wins, non-200 and
  non-JSON bodies are skipped, not raised);
* the capped avatar streaming (an oversized body is refused);
* the JSON bodies the two `information.py` searchers turn into download-task
  entries.
"""

from __future__ import annotations

import asyncio
import io
import json

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from harness import REPO_ROOT, FakeRequest, import_ext, json_body

# `py/search.py` imports `py/information.py`, whose MODULE-level imports are
# markdownify + PIL. Every CI cell that runs this suite installs them (ci.yml:
# `-r requirements.txt`; native.yml: the two pytest dependency steps); the guard
# keeps a minimal environment reporting a clear skip instead of a collection
# error that hides the real result.
pytest.importorskip("markdownify", reason="py/information.py needs markdownify (pip install -r requirements.txt)")
pytest.importorskip("PIL", reason="py/information.py needs pillow")


def _reset_native_loader():
    config = import_ext("config")
    config.extension_uri = str(REPO_ROOT)
    native = import_ext("native")
    native._module = None
    native._reason = None
    native._attempted = False
    return native


def _skip_without_native():
    """the prebuilt distribution: preview IMAGE writes go through the native zenwebp encoder
    exclusively (the PIL re-encode fallback retired with MM_NATIVE), so tests
    that write a WebP need the built core. dev AND main both commit the ten
    artifacts (`git ls-files native/bin`), so ci.yml's `verify` and native.yml's
    integration cells run them for real; the skip path is what ci.yml's
    `verify-no-native` job (which deletes native/bin) covers."""
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")


# ---------------------------------------------------------------------------
# local mock hub
# ---------------------------------------------------------------------------
class MockHub:
    """A tiny aiohttp server standing in for the hub APIs.

    `routes` maps ``"METHOD path"`` to a handler returning either a dict (sent
    as JSON with 200) or a `(status, payload)` / `(status, payload, headers)`
    tuple. Every request is recorded in `calls` so the tests can assert the
    order and the number of round trips.
    """

    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.calls: list[tuple[str, str]] = []
        self.server: TestServer | None = None
        self.base = ""

    async def start(self) -> MockHub:
        app = web.Application()

        async def dispatch(request: web.Request) -> web.Response:
            key = f"{request.method} {request.path}"
            self.calls.append((request.method, request.path))
            handler = self.routes.get(key)
            if handler is None:
                return web.json_response({"error": f"unexpected {key}"}, status=404)
            result = handler(request) if callable(handler) else handler
            if isinstance(result, tuple):
                status, payload = result[0], result[1]
                headers = result[2] if len(result) > 2 else None
                if isinstance(payload, (bytes, bytearray)):
                    return web.Response(body=payload, status=status, headers=headers)
                return web.json_response(payload, status=status, headers=headers)
            return web.json_response(result)

        # One catch-all per method keeps the mock route table declarative.
        app.router.add_route("*", "/{tail:.*}", dispatch)
        self.server = TestServer(app)
        await self.server.start_server()
        self.base = str(self.server.make_url("")).rstrip("/")
        return self

    async def stop(self) -> None:
        if self.server is not None:
            await self.server.close()
            self.server = None


@pytest_asyncio.fixture
async def hub_factory():
    """Yields a factory of started mock hubs; all are closed after the test."""
    started: list[MockHub] = []

    async def make(routes: dict[str, object]) -> MockHub:
        hub = await MockHub(routes).start()
        started.append(hub)
        return hub

    yield make
    for hub in started:
        await hub.stop()


@pytest_asyncio.fixture(autouse=True)
async def _close_shared_session():
    """The shared aiohttp session belongs to the running loop; pytest-asyncio
    gives every test a fresh one, so close it here instead of letting the next
    test's `get_session()` close a session whose loop is already gone."""
    _reset_native_loader()
    yield
    http_client = import_ext("http_client")
    await http_client.close_session()


# ---------------------------------------------------------------------------
# http_client primitives
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_status_error_keeps_the_requests_wording(hub_factory):
    """`raise_for_status` parity: the message AND `.response.status_code`."""
    http_client = import_ext("http_client")
    hub = await hub_factory({"GET /api/thing": (403, {"detail": "no"})})

    with pytest.raises(http_client.HttpStatusError) as info:
        await http_client.fetch_json(f"{hub.base}/api/thing")
    message = str(info.value)
    assert message.startswith("403 Client Error:"), message
    assert " for url: " in message
    assert message.endswith("/api/thing"), message
    # the attribute the Civitai 401 hint reads
    assert info.value.response.status_code == 403

    # 5xx reads "Server Error", exactly like requests
    hub5 = await hub_factory({"GET /boom": (503, {})})
    with pytest.raises(http_client.HttpStatusError) as info5:
        await http_client.fetch_json(f"{hub5.base}/boom")
    assert str(info5.value).startswith("503 Server Error:"), str(info5.value)


@pytest.mark.asyncio
async def test_json_is_decoded_whatever_the_content_type(hub_factory):
    """`requests`' `.json()` ignores the content type; aiohttp's does not -
    the helper must keep the permissive behaviour (hub CDNs are sloppy)."""
    http_client = import_ext("http_client")
    hub = await hub_factory(
        {
            "GET /json-as-octet": (
                200,
                json.dumps({"ok": True}).encode(),
                {"Content-Type": "application/octet-stream"},
            ),
            "GET /not-json": (200, b"<html>nope</html>", {"Content-Type": "text/html"}),
        }
    )
    assert await http_client.fetch_json(f"{hub.base}/json-as-octet") == {"ok": True}
    with pytest.raises(http_client.HttpJsonError):
        await http_client.fetch_json(f"{hub.base}/not-json")


@pytest.mark.asyncio
async def test_fetch_status_json_never_raises_on_a_bad_status(hub_factory):
    http_client = import_ext("http_client")
    hub = await hub_factory({"GET /missing": (404, {"error": "gone"}), "GET /ok": {"a": 1}})
    status, payload = await http_client.fetch_status_json(f"{hub.base}/missing")
    assert (status, payload) == (404, None)
    status, payload = await http_client.fetch_status_json(f"{hub.base}/ok")
    assert (status, payload) == (200, {"a": 1})


@pytest.mark.asyncio
async def test_declared_charset_is_honoured_and_a_bogus_one_degrades(hub_factory):
    """`requests` decodes through `Response.text`, i.e. with the charset the
    response declares; an unusable codec name must degrade to UTF-8 instead of
    escaping as a LookupError (a 500 where requests answered a JSON error)."""
    http_client = import_ext("http_client")
    latin1_body = json.dumps({"café": "naïve"}, ensure_ascii=False).encode("iso-8859-1")
    hub = await hub_factory(
        {
            "GET /latin1": (
                200,
                latin1_body,
                {"Content-Type": "application/json; charset=iso-8859-1"},
            ),
            "GET /bogus": (200, b'{"ok": true}', {"Content-Type": "application/json; charset=not-a-codec"}),
            "GET /utf8": (
                200,
                json.dumps({"ok": "値"}, ensure_ascii=False).encode(),
                {"Content-Type": "application/json"},
            ),
        }
    )
    assert await http_client.fetch_json(f"{hub.base}/latin1") == {"café": "naïve"}
    assert await http_client.fetch_json(f"{hub.base}/bogus") == {"ok": True}
    assert await http_client.fetch_json(f"{hub.base}/utf8") == {"ok": "値"}
    # the unit-level contract (no server needed)
    assert http_client.decode_json('{"a": "値"}'.encode(), None) == {"a": "値"}
    assert http_client.decode_json(b'{"a": 1}', "not-a-codec") == {"a": 1}
    with pytest.raises(http_client.HttpJsonError):
        http_client.decode_json(b"<html>nope</html>")


@pytest.mark.asyncio
async def test_fetch_bytes_capped_refuses_an_oversized_body(hub_factory):
    """The avatar proxy's 5 MiB guard survives the aiohttp port."""
    http_client = import_ext("http_client")
    body = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    hub = await hub_factory({"GET /avatar": (200, body, {"Content-Type": "image/png"})})
    assert await http_client.fetch_bytes_capped(f"{hub.base}/avatar", max_bytes=1024) == body
    assert await http_client.fetch_bytes_capped(f"{hub.base}/avatar", max_bytes=16) is None
    missing = await hub_factory({"GET /gone": (404, {})})
    assert await http_client.fetch_bytes_capped(f"{missing.base}/gone", max_bytes=1024) is None


@pytest.mark.asyncio
async def test_timeouts_map_onto_connect_and_read_not_a_total(hub_factory):
    """A `requests` timeout is (connect, read-between-bytes); the mapping must
    not turn it into an overall deadline (a slow-but-steady body would be
    aborted)."""
    http_client = import_ext("http_client")

    async def slow_then_done(_request: web.Request) -> web.Response:
        # Two chunks 120 ms apart with a 1 s read timeout and a 0.3 s total:
        # the historical behaviour completes, a `total=` mapping would not.
        response = web.StreamResponse(status=200, headers={"Content-Type": "application/json"})
        await response.prepare(_request)
        await response.write(b'{"a"')
        await asyncio.sleep(0.12)
        await response.write(b": 1}")
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_get("/slow", slow_then_done)
    server = TestServer(app)
    await server.start_server()
    try:
        base = str(server.make_url("")).rstrip("/")
        session = await http_client.get_session()
        async with session.get(f"{base}/slow", timeout=http_client.client_timeout((1.0, 1.0))) as response:
            payload = json.loads(await response.read())
        assert payload == {"a": 1}
        timeout = http_client.client_timeout((10.0, 60.0))
        assert timeout.connect == 10.0 and timeout.sock_read == 60.0 and timeout.total is None
        scalar = http_client.client_timeout(12.0)
        assert scalar.connect == 12.0 and scalar.sock_read == 12.0 and scalar.total is None
    finally:
        await server.close()


# ---------------------------------------------------------------------------
# search.py providers
# ---------------------------------------------------------------------------
CIVITAI_PAYLOAD = {
    "items": [
        {
            "id": 11,
            "name": "Small Model",
            "creator": {"username": "alice"},
            "stats": {"downloadCount": 5, "thumbsUpCount": 90, "commentCount": 1},
        },
        {
            "id": 22,
            "name": "Big Model",
            "creator": {"username": "bob"},
            "stats": {"downloadCount": 500, "thumbsUpCount": 10, "commentCount": 7},
        },
    ],
    "metadata": {"nextCursor": "cur-2"},
}


@pytest.mark.asyncio
async def test_civitai_search_shape_sort_and_cursor(hub_factory, monkeypatch):
    search = import_ext("search")
    hub = await hub_factory({"GET /api/v1/models": CIVITAI_PAYLOAD})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{hub.base}/api/v1")

    items, next_cursor = await search._search_civitai("sd", 8, None, "Most Downloaded")
    assert next_cursor == "cur-2"
    assert [item["title"] for item in items] == ["Big Model", "Small Model"], "downloads desc"
    assert items[0] == {
        "platform": "civitai",
        "key": "22",
        "owner": "bob",
        "repo": "Big Model",
        "title": "Big Model",
        "downloads": 500,
        "likes": 10,
        "avatar": None,
        "pageUrl": "https://civitai.com/models/22",
        "ownerUrl": "https://civitai.com/user/bob",
    }
    # the query/limit/sort parameters survived the port
    assert hub.calls == [("GET", "/api/v1/models")]

    # "Most Liked" uses the other key (the API ignores `sort` with a query)
    hub2 = await hub_factory({"GET /api/v1/models": CIVITAI_PAYLOAD})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{hub2.base}/api/v1")
    items2, _ = await search._search_civitai("sd", 8, None, "Most Liked")
    assert [item["title"] for item in items2] == ["Small Model", "Big Model"]


@pytest.mark.asyncio
async def test_civitai_search_reports_the_requests_worded_error(hub_factory, monkeypatch):
    """A non-2xx must reach the UI with the historical message text."""
    search = import_ext("search")
    hub = await hub_factory({"GET /api/v1/models": (403, {"error": "blocked"})})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{hub.base}/api/v1")
    with pytest.raises(search.http_client.HttpStatusError) as info:
        await search._search_civitai("sd", 8, None, "Highest Rated")
    assert str(info.value).startswith("403 Client Error:"), str(info.value)


@pytest.mark.asyncio
async def test_hf_avatar_falls_back_to_organizations_and_caches(hub_factory, monkeypatch):
    search = import_ext("search")
    search._AVATAR_CACHE.clear()
    hub = await hub_factory(
        {
            "GET /api/users/org-owner/avatar": (404, {"error": "This user does not exist"}),
            "GET /api/organizations/org-owner/avatar": {"avatarUrl": "https://cdn/x.png"},
            "GET /api/users/solo/avatar": {"avatarUrl": "https://cdn/solo.png"},
        }
    )
    monkeypatch.setattr(search, "HF_API_BASE", f"{hub.base}/api")
    assert await search._hf_avatar("solo") == "https://cdn/solo.png"
    assert await search._hf_avatar("org-owner") == "https://cdn/x.png"
    assert hub.calls == [
        ("GET", "/api/users/solo/avatar"),
        ("GET", "/api/users/org-owner/avatar"),
        ("GET", "/api/organizations/org-owner/avatar"),
    ]
    # the second ask is served from the cache (no new round trip)
    before = len(hub.calls)
    assert await search._hf_avatar("org-owner") == "https://cdn/x.png"
    assert len(hub.calls) == before
    # an owner without any avatar caches the negative answer
    empty = await hub_factory({})
    monkeypatch.setattr(search, "HF_API_BASE", f"{empty.base}/api")
    search._AVATAR_CACHE.clear()
    assert await search._hf_avatar("nobody") is None
    assert await search._hf_avatar("nobody") is None
    assert len(empty.calls) == 2, "users + organizations, then cached"


@pytest.mark.asyncio
async def test_modelscope_owner_info_is_parsed_and_cached(hub_factory, monkeypatch):
    search = import_ext("search")
    search._MS_OWNER_CACHE.clear()
    payload = {
        "Data": {
            "Name": "repo",
            "Organization": {
                "Name": "Qwen",
                "Description": '["root",{},["p",{},["span",{"data-type":"text"},["span",{"data-type":"leaf"},"hi"]]]]',
                "Avatar": "https://resources.modelscope.ai/a.png",
            },
        }
    }
    hub = await hub_factory({"GET /api/v1/models/Qwen/repo": payload})
    # search.py imports the endpoint constant into its own namespace
    monkeypatch.setattr(search, "MODELSCOPE_INTL_ENDPOINT", hub.base)

    avatar, display, description = await search._ms_owner_info("Qwen", "repo")
    assert display == "Qwen"
    assert description == "hi", "rich-text descriptions flatten to their leaves"
    # both leaf-marker shapes the API sends flatten (the attribute-dict form
    # used to yield nothing - see _ms_plain_description)
    plain = search._ms_plain_description
    assert plain('["root",{},["span","leaf","a b"]]') == "a b"
    assert plain('["root",{},["span",{"data-type":"leaf"},"c d"]]') == "c d"
    assert plain("just text") == "just text"
    assert plain("   ") is None
    assert plain('["root",{}]') is None
    assert avatar == "https://resources.modelscope.ai/a.png"
    assert await search._ms_owner_info("Qwen", "repo") == (avatar, display, description)
    assert len(hub.calls) == 1, "the owner cache absorbs the second ask"


@pytest.mark.asyncio
async def test_search_route_degrades_per_provider(hub_factory, monkeypatch, prompt_server):
    """The three-provider sweep: one success, one failure, one hang ->
    partial results with the historical per-column entries."""
    search = import_ext("search")
    monkeypatch.setattr(search, "SEARCH_TIMEOUT", (0.2, 0.2))
    monkeypatch.setattr(search, "SWEEP_MARGIN", 0.3)

    async def ok(query, limit, cursor, sort):
        return [{"platform": "hf", "title": "a/b"}], None

    async def boom(query, limit, cursor, sort):
        raise RuntimeError("provider down")

    async def hangs(query, limit, cursor, sort):
        await asyncio.sleep(30)
        return [], None

    monkeypatch.setattr(search, "_PROVIDERS", {"hf": ok, "civitai": boom, "modelscope": hangs})
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/search")]

    request = FakeRequest()
    request.query = {"query": "sd", "limit": "5"}
    body = json_body(await handler(request))
    assert body["success"] is True
    data = body["data"]
    assert set(data) == {"hf", "civitai", "modelscope"}
    assert data["hf"]["items"] == [{"platform": "hf", "title": "a/b"}]
    assert data["civitai"]["items"] == [] and data["civitai"]["error"] == "provider down"
    assert data["modelscope"]["error"] == "search timed out", "a hung provider degrades"


@pytest.mark.asyncio
async def test_search_sweep_cancels_providers_when_the_client_goes_away(prompt_server, monkeypatch):
    """A client that navigates away mid-search must not leave the provider
    coroutines running with nobody to read their result (the old executor
    version got this from `pool.shutdown(cancel_futures=True)`)."""
    search = import_ext("search")
    monkeypatch.setattr(search, "SEARCH_TIMEOUT", (5.0, 5.0))
    monkeypatch.setattr(search, "SWEEP_MARGIN", 5.0)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def hangs(query, limit, cursor, sort):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return [], None

    monkeypatch.setattr(search, "_PROVIDERS", {"civitai": hangs})
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/search")]

    request = FakeRequest()
    request.query = {"query": "sd"}
    task = asyncio.create_task(handler(request))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Wait on the CONDITION (the provider's CancelledError handler setting the
    # event), not a fixed number of loop yields: `task.cancel()` only schedules
    # the inner cancellation, so a bare `sleep(0)` loop could assert before it
    # is delivered. A bounded wait is both robust and fails loudly on a real
    # orphan (the handler leaving the provider running with nobody to read it).
    await asyncio.wait_for(cancelled.wait(), timeout=5)
    assert cancelled.is_set(), "the in-flight provider coroutine was orphaned"


@pytest.mark.asyncio
async def test_search_route_single_platform_and_empty_query(prompt_server, monkeypatch):
    search = import_ext("search")
    seen: list[tuple] = []

    async def ok(query, limit, cursor, sort):
        seen.append((query, limit, cursor, sort))
        return [{"title": "x"}], "next"

    monkeypatch.setattr(search, "_PROVIDERS", {"civitai": ok})
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/search")]

    request = FakeRequest()
    request.query = {"query": "  pony  ", "limit": "3", "platform": "civitai", "cursor": "c1", "sort_civitai": "Newest"}
    body = json_body(await handler(request))
    assert body == {"success": True, "data": {"civitai": {"items": [{"title": "x"}], "nextCursor": "next"}}}
    assert seen == [("pony", 3, "c1", "Newest")]

    empty = FakeRequest()
    empty.query = {"query": "   "}
    assert json_body(await handler(empty)) == {"success": True, "data": {}}


@pytest.mark.asyncio
async def test_civitai_whoami_401_keeps_the_scope_hint(hub_factory, monkeypatch, prompt_server):
    """The UI's "the key was rejected (401)" guidance depends on
    `e.response.status_code` - which the aiohttp shim must still provide."""
    search = import_ext("search")
    auth = import_ext("auth")
    hub = await hub_factory({"GET /api/v1/me": (401, {"error": "unauthorized"})})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{hub.base}/api/v1")
    monkeypatch.setattr(auth, "get_civitai_token", lambda: "tok")
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/civitai/whoami")]

    body = json_body(await handler(FakeRequest()))
    assert body["success"] is False
    assert "401 Client Error" in body["error"], body["error"]
    assert "The key was rejected (401)" in body["error"], body["error"]

    ok_hub = await hub_factory({"GET /api/v1/me": {"username": "me", "id": 7}})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{ok_hub.base}/api/v1")
    body = json_body(await handler(FakeRequest()))
    assert body == {"success": True, "data": {"name": "me", "id": 7}}


@pytest.mark.asyncio
async def test_civitai_image_meta_matches_by_id_and_url(hub_factory, monkeypatch, prompt_server):
    search = import_ext("search")
    payload = {
        "items": [
            {"id": 1, "url": "https://image.civitai.com/a.png?width=100", "meta": {"prompt": "cat"}},
            {"id": 2, "url": "https://image.civitai.com/b.jpg", "meta": None},
        ]
    }
    hub = await hub_factory({"GET /api/v1/images": payload})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{hub.base}/api/v1")
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/civitai/image-meta")]

    request = FakeRequest()
    request.query = {"model-version-id": "9", "url": "https://image.civitai.com/a.png?x=1"}
    assert json_body(await handler(request)) == {"success": True, "data": {"prompt": "cat"}}

    request2 = FakeRequest()
    request2.query = {"model-version-id": "9", "url": "https://image.civitai.com/b.jpg"}
    assert json_body(await handler(request2)) == {"success": True, "data": None}

    # a hub outage degrades to "no data", never to a failed request
    dead = await hub_factory({"GET /api/v1/images": (500, {})})
    monkeypatch.setattr(search, "CIVITAI_API_BASE", f"{dead.base}/api/v1")
    assert json_body(await handler(request)) == {"success": True, "data": None}


# ---------------------------------------------------------------------------
# identify.py by-hash lookup
# ---------------------------------------------------------------------------
MATCH_PAYLOAD = {
    "id": 555,
    "modelId": 44,
    "name": "v1",
    "baseModel": "SD 1.5",
    "model": {"id": 44, "name": "Model", "type": "Checkpoint"},
    "files": [{"name": "m.safetensors", "sizeKB": 10, "downloadUrl": "https://x/y", "hashes": {"SHA256": "AA"}}],
    "images": [{"url": "https://x/i.png"}],
}


@pytest.mark.asyncio
async def test_lookup_by_hashes_first_hit_wins_and_skips_misses(hub_factory, monkeypatch):
    identify = import_ext("identify")
    hub = await hub_factory(
        {
            "GET /api/v1/model-versions/by-hash/SHA-MISS": (404, {}),
            "GET /api/v1/model-versions/by-hash/BAD-JSON": (200, b"<html>", {"Content-Type": "text/html"}),
            "GET /api/v1/model-versions/by-hash/NO-ID": (200, {"modelId": 1}),
            "GET /api/v1/model-versions/by-hash/HIT": MATCH_PAYLOAD,
        }
    )
    monkeypatch.setattr(identify, "CIVITAI_API_BASE", f"{hub.base}/api/v1")

    # _LOOKUP_ORDER is ("SHA256", "AutoV2", "BLAKE3", "CRC32", "AutoV1")
    match = await identify.lookup_by_hashes(
        {"SHA256": "SHA-MISS", "AutoV2": "BAD-JSON", "BLAKE3": "NO-ID", "CRC32": "HIT", "AutoV1": "never"}
    )
    assert match is not None
    assert match["hash"] == "HIT" and match["hashType"] == "CRC32"
    assert match["versionId"] == 555 and match["modelId"] == 44
    assert match["modelPage"] == "https://civitai.com/models/44?modelVersionId=555"
    assert match["images"] == ["https://x/i.png"]
    assert [path for _, path in hub.calls] == [
        "/api/v1/model-versions/by-hash/SHA-MISS",
        "/api/v1/model-versions/by-hash/BAD-JSON",
        "/api/v1/model-versions/by-hash/NO-ID",
        "/api/v1/model-versions/by-hash/HIT",
    ], "sequential, in _LOOKUP_ORDER, stopping at the first hit"

    # an empty hash set never touches the network
    hub2 = await hub_factory({})
    monkeypatch.setattr(identify, "CIVITAI_API_BASE", f"{hub2.base}/api/v1")
    assert await identify.lookup_by_hashes({"SHA256": "  "}) is None
    assert hub2.calls == []


@pytest.mark.asyncio
async def test_identify_route_hashes_only_when_the_sidecar_missed(hub_factory, monkeypatch, prompt_server, tmp_path):
    """The route's flow (recorded hashes first, then the CPU hash pass) is
    unchanged - only the transport moved."""
    identify = import_ext("identify")
    utils = import_ext("utils")
    hub = await hub_factory({"GET /api/v1/model-versions/by-hash/RECORDED": MATCH_PAYLOAD})
    monkeypatch.setattr(identify, "CIVITAI_API_BASE", f"{hub.base}/api/v1")

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x" * 16)
    monkeypatch.setattr(utils, "get_full_path", lambda *_args, **_kw: str(model))
    monkeypatch.setattr(identify, "recorded_hashes", lambda _path: {"SHA256": "RECORDED"})
    hashed: list[str] = []
    monkeypatch.setattr(identify, "compute_hashes", lambda path: hashed.append(path) or {"SHA256": "COMPUTED"})

    identify.IdentifyRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/identify-by-hash")]
    request = FakeRequest()
    request.query = {"type": "checkpoints", "index": "0", "filename": "m.safetensors"}
    body = json_body(await handler(request))
    assert body["success"] is True
    assert body["data"]["hashedFile"] is False, "a recorded hash avoids the CPU pass"
    assert hashed == []
    assert body["data"]["matched"]["hashType"] == "SHA256"

    # no recorded hash -> the file is hashed, then looked up again
    hub2 = await hub_factory({"GET /api/v1/model-versions/by-hash/COMPUTED": MATCH_PAYLOAD})
    monkeypatch.setattr(identify, "CIVITAI_API_BASE", f"{hub2.base}/api/v1")
    monkeypatch.setattr(identify, "recorded_hashes", lambda _path: {})
    body = json_body(await handler(request))
    assert body["data"]["hashedFile"] is True
    assert hashed == [str(model)]
    assert body["data"]["hashes"] == {"SHA256": "COMPUTED"}
    assert body["data"]["matched"]["hash"] == "COMPUTED"


# ---------------------------------------------------------------------------
# information.py searchers
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_civitai_searcher_builds_download_entries(hub_factory, monkeypatch):
    information = import_ext("information")
    payload = {
        "name": "Model",
        "type": "Checkpoint",
        "description": "<p>about</p>",
        "creator": {"username": "alice"},
        "modelVersions": [
            {
                "id": 7,
                "name": "v1",
                "baseModel": "SD 1.5",
                "trainedWords": ["tok"],
                "description": "<p>ver</p>",
                "images": [{"url": "https://x/i.png"}],
                "files": [
                    {
                        "name": "m.safetensors",
                        "sizeKB": 2,
                        "type": "Model",
                        "hashes": {"SHA256": "AA"},
                        "downloadUrl": "https://x/m",
                    }
                ],
            }
        ],
    }
    hub = await hub_factory({"GET /api/v1/models/44": payload})
    # the arrival host decides which API is called (mirror support), so the
    # test redirects that one function at the mock server.
    monkeypatch.setattr(information, "civitai_api_base", lambda host: f"{hub.base}/api/v1")
    searcher = information.CivitaiModelSearcher()
    monkeypatch.setattr(searcher, "_resolve_model_type", lambda kind: "checkpoints")

    models = await searcher.search_by_url("https://civitai.com/models/44?modelVersionId=7")
    assert len(models) == 1
    entry = models[0]
    assert entry["basename"] == "m" and entry["extension"] == ".safetensors"
    assert entry["sizeBytes"] == 2 * 1024
    assert entry["downloadUrl"] == "https://x/m"
    assert entry["hashes"] == {"SHA256": "AA"}
    assert entry["preview"] == ["https://x/i.png"]
    assert entry["description"].startswith("---\n")
    assert "modelPage:" in entry["description"]
    # the mirror rule is untouched: the stored page points at the arrival host
    assert "https://civitai.com/models/44?modelVersionId=7" in entry["description"]


@pytest.mark.asyncio
async def test_hf_searcher_uses_the_recursive_tree_for_sizes(hub_factory, monkeypatch):
    information = import_ext("information")
    model_payload = {
        "author": "owner",
        "siblings": [
            {"rfilename": "root.safetensors"},
            {"rfilename": "sub/nested.safetensors"},
            {"rfilename": "preview.png"},
            {"rfilename": "notes.txt"},
        ],
    }
    tree_payload = [
        {"type": "file", "path": "root.safetensors", "size": 111},
        {
            "type": "directory",
            "path": "sub",
            "children": [{"type": "file", "path": "sub/nested.safetensors", "size": 222}],
        },
    ]
    hub = await hub_factory(
        {
            "GET /api/models/owner/repo": model_payload,
            "GET /api/models/owner/repo/tree/main": tree_payload,
        }
    )
    monkeypatch.setattr(information, "HF_API_BASE", f"{hub.base}/api")
    searcher = information.HuggingfaceModelSearcher()
    models = await searcher.search_by_url("https://huggingface.co/owner/repo")
    sizes = {model["basename"]: model["sizeBytes"] for model in models}
    assert sizes == {"root": 111, "nested": 222}, "recursive tree sizes, .txt/.png excluded"
    assert all(model["downloadPlatform"] == "huggingface" for model in models)
    assert [path for _, path in hub.calls] == [
        "/api/models/owner/repo",
        "/api/models/owner/repo/tree/main",
    ]
    # a tree outage must not fail the lookup (sizes degrade to 0)
    dead = await hub_factory(
        {
            "GET /api/models/owner/repo": model_payload,
            "GET /api/models/owner/repo/tree/main": (500, {}),
        }
    )
    monkeypatch.setattr(information, "HF_API_BASE", f"{dead.base}/api")
    degraded = await searcher.search_by_url("https://huggingface.co/owner/repo")
    assert {model["basename"]: model["sizeBytes"] for model in degraded} == {"root": 0, "nested": 0}


# ---------------------------------------------------------------------------
# the preview pipeline's requests -> aiohttp completion.
#
# aiohttp migration moves the LAST two blocking `requests.get` calls
# (utils.save_model_preview's download-completion fetch and the editor-save
# fetch) onto the shared aiohttp session, so a stalled CDN no longer pins one
# of the eight io-executor workers for the 120 s read timeout. These tests pin
# the behaviour-parity contract: 200 / non-200 (requests wording)
# / timeout / missing content-type / the local-preview branch / blob rejection,
# plus the "no direct requests in py/" invariant.
# ---------------------------------------------------------------------------
def _webp_bytes(rgb=(200, 30, 30), size=(8, 8)) -> bytes:
    """A real (tiny) WebP so `_write_preview_content`'s native pipeline
    (zenwebp decode of the WebP input, zenwebp re-encode) succeeds."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, "WEBP")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_hf_plain_repo_pins_current_default_commit(hub_factory, monkeypatch):
    """A plain repository page (no /tree/ or /blob/) must resolve to the
    hub's CURRENT default-branch commit, not assume `main`."""
    information = import_ext("information")
    monkeypatch.setattr(information, "HF_API_BASE", "https://hub.local/api")
    monkeypatch.setattr(information, "HF_WEB_BASE", "https://hub.local")

    async def fake_json(url, headers=None, timeout=None):
        return {"sha": "a" * 40, "siblings": [{"rfilename": "model.safetensors"}], "author": "owner"}

    async def fake_status_json(url, headers=None, timeout=None):
        return 200, [{"type": "file", "path": "model.safetensors", "size": 10}]

    async def fake_readme(url, headers=None):
        return None

    monkeypatch.setattr(information.http_client, "fetch_json", fake_json)
    monkeypatch.setattr(information.http_client, "fetch_status_json", fake_status_json)
    monkeypatch.setattr(information.readme, "fetch_hub_readme", fake_readme)
    searcher = information.HuggingfaceModelSearcher()
    models = await searcher.search_by_url("https://huggingface.co/owner/repo")
    assert models[0]["revision"] == "a" * 40
    assert "/resolve/" + "a" * 40 + "/" in models[0]["downloadUrl"]


@pytest.mark.asyncio
async def test_fetch_preview_returns_body_and_content_type(hub_factory):
    """200 with a content-type: (body, content-type) come back verbatim."""
    http_client = import_ext("http_client")
    body = _webp_bytes()
    hub = await hub_factory({"GET /p.webp": (200, body, {"Content-Type": "image/webp"})})
    got_body, got_ct = await http_client.fetch_preview(f"{hub.base}/p.webp")
    assert got_body == body
    assert got_ct == "image/webp"
    assert hub.calls == [("GET", "/p.webp")]


@pytest.mark.asyncio
async def test_video_extension_falls_back_through_content_type_then_mp4(hub_factory, model_lib):
    """The video preview extension chain's OTHER two links (the URL-suffix
    link is pinned by
    ``test_video_preview_keeps_the_url_extension_when_the_content_type_is_generic``):
    a stream URL with NO filename extension must take its extension from the
    Content-Type map (video/webm -> .webm), and a content type the map does
    not know (video/mpeg) must fall back to ".mp4". Dropping either link
    silently renames stored previews - or string-formats ``None`` into the
    file name ("mNone") - and every other preview test stays green."""
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    for name in ("a.safetensors", "b.safetensors"):
        with open(os.path.join(checkpoints, name), "wb") as f:
            f.write(b"x")
    webm = b"\x1aE\xdf\xa3" + b"w" * 64  # EBML magic
    mpeg = b"\x00\x00\x01\xb3" + b"m" * 64  # a video/* body the map does not know
    hub = await hub_factory(
        {
            "GET /stream": (200, webm, {"Content-Type": "video/webm"}),
            "GET /other": (200, mpeg, {"Content-Type": "video/mpeg"}),
        }
    )
    await utils.save_model_preview(os.path.join(checkpoints, "a.safetensors"), f"{hub.base}/stream")
    await utils.save_model_preview(os.path.join(checkpoints, "b.safetensors"), f"{hub.base}/other")
    assert os.path.isfile(os.path.join(checkpoints, "a.webm")), "the content-type map link picks .webm"
    assert os.path.isfile(os.path.join(checkpoints, "b.mp4")), "an unmapped video/* falls back to .mp4"
    assert not os.path.exists(os.path.join(checkpoints, "bNone")), "None must never reach the file name"


@pytest.mark.asyncio
async def test_fetch_preview_non_2xx_keeps_the_requests_wording(hub_factory):
    """A non-2xx raises HttpStatusError with `requests`' raise_for_status text
    and the `.response.status_code` the call sites historically inspected."""
    http_client = import_ext("http_client")
    hub = await hub_factory({"GET /forbidden": (403, {"error": "nope"})})
    with pytest.raises(http_client.HttpStatusError) as excinfo:
        await http_client.fetch_preview(f"{hub.base}/forbidden")
    message = str(excinfo.value)
    assert message.startswith("403 Client Error:")
    assert "for url:" in message
    assert excinfo.value.response.status_code == 403


@pytest.mark.asyncio
async def test_fetch_preview_passes_through_a_generic_content_type(hub_factory):
    """A generic content-type (application/octet-stream - what an unlabelled CDN
    object arrives as, and aiohttp's default for a raw body) is passed through
    unchanged; `_write_preview_content`'s magic-byte sniff handles it, exactly
    as the pre-aiohttp migration `response.headers.get("content-type", "")` path did."""
    http_client = import_ext("http_client")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    hub = await hub_factory({"GET /raw": (200, png)})
    body, content_type = await http_client.fetch_preview(f"{hub.base}/raw")
    assert body == png
    assert content_type == "application/octet-stream"


@pytest.mark.asyncio
async def test_save_model_preview_falls_back_to_url_content_type_when_missing(model_lib, monkeypatch):
    """When the fetch reports NO content-type (a real CDN can omit it; aiohttp's
    test server cannot), save_model_preview falls back to
    `resolve_file_content_type(url)` exactly as the pre-aiohttp migration requests path did.

    TWO contracts are pinned here, because the naive version of this test was
    measured to be soft (removing the fallback entirely survived it):

    1. the outcome is driven by the MAGIC BYTES + the URL extension, not by the
       fallback. `resolve_file_content_type` returns the bare MAJOR type
       ("image" / "video" — py/information.py compares it with `== "video"`),
       while `_write_preview_content` keys off a full MIME type
       (`startswith("video/")`), so the fallback value can never flip `kind`.
       A WebP body behind a `.mp4` URL therefore still re-encodes to `m.webp`;
       were the fallback ever made effective, this case would store the WebP
       bytes as `m.mp4`. That is the discriminating assertion.
    2. the fallback still runs, and its only remaining observable effect is the
       wording of the FileTypeError / decode error (``content_type or
       'unknown'``): an undecodable body behind a `.gif` URL reports "image",
       not "unknown".
    """
    _skip_without_native()
    import os

    utils = import_ext("utils")
    http_client = import_ext("http_client")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    webp = _webp_bytes()

    async def fake_fetch(url, *, headers=None, timeout=None):
        return webp, ""  # server sent no content-type

    monkeypatch.setattr(http_client, "fetch_preview", fake_fetch)

    # contract 1: magic bytes decide — the .mp4 URL does NOT make this a video
    await utils.save_model_preview(model_path, "https://cdn.example.com/img/p.webp")
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))
    assert not os.path.exists(os.path.join(checkpoints, "m.mp4"))

    async def fake_fetch_video_url(url, *, headers=None, timeout=None):
        return webp, ""

    monkeypatch.setattr(http_client, "fetch_preview", fake_fetch_video_url)
    await utils.save_model_preview(model_path, "https://cdn.example.com/clip/p.mp4")
    assert os.path.isfile(os.path.join(checkpoints, "m.webp")), "the WebP magic must win over the .mp4 URL"
    assert not os.path.exists(os.path.join(checkpoints, "m.mp4")), (
        "the URL-content-type fallback must not flip `kind` (resolve_file_content_type "
        "returns a bare major type, _write_preview_content wants a full MIME type)"
    )

    # contract 2: the fallback is still called and reaches the error wording
    async def fake_fetch_undecodable(url, *, headers=None, timeout=None):
        return b"not an image at all", ""

    monkeypatch.setattr(http_client, "fetch_preview", fake_fetch_undecodable)
    with pytest.raises(RuntimeError, match="FileTypeError: expected image or video") as exc:
        await utils.save_model_preview(model_path, "https://cdn.example.com/img/broken.gif")
    assert "got image" in str(exc.value), f"the .gif URL's major type must reach the wording: {exc.value}"
    assert "unknown" not in str(exc.value), "the fallback was skipped (the wording would say 'unknown')"
    # an extension mimetypes cannot resolve keeps the "unknown" wording
    with pytest.raises(RuntimeError, match="FileTypeError: expected image or video") as exc2:
        await utils.save_model_preview(model_path, "https://cdn.example.com/img/broken.zzz")
    assert "got unknown" in str(exc2.value), exc2.value


@pytest.mark.asyncio
async def test_fetch_preview_honours_the_read_timeout(hub_factory):
    """The (connect, read-between-bytes) mapping means a stalled body trips the
    sock_read budget - the network wait is on the loop, but it is still bounded
    (a hung CDN cannot wedge the fetch forever)."""
    http_client = import_ext("http_client")

    async def hang(_request: web.Request) -> web.Response:
        response = web.StreamResponse(status=200, headers={"Content-Type": "image/webp"})
        await response.prepare(_request)
        await response.write(b"partial")
        await asyncio.sleep(5)  # far beyond the 0.2 s sock_read below
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_get("/hang", hang)
    server = TestServer(app)
    await server.start_server()
    try:
        base = str(server.make_url("")).rstrip("/")
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await http_client.fetch_preview(f"{base}/hang", timeout=(5.0, 0.2))
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_save_model_preview_writes_webp_and_skips_blob(hub_factory, model_lib):
    """Download-completion path: an HTTP image is re-encoded to `<base>.webp`;
    a browser-local `blob:` URL is skipped with no fetch and no file."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    model_path = os.path.join(str(model_lib / "checkpoints"), "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    hub = await hub_factory({"GET /p.webp": (200, _webp_bytes(), {"Content-Type": "image/webp"})})

    await utils.save_model_preview(model_path, f"{hub.base}/p.webp")
    assert os.path.isfile(os.path.join(str(model_lib / "checkpoints"), "m.webp"))

    # blob: is refused server-side (never fetched) and writes nothing new.
    await utils.save_model_preview(model_path, "blob:http://localhost/xyz")
    assert hub.calls == [("GET", "/p.webp")], "the blob URL must not round-trip"


@pytest.mark.asyncio
async def test_save_model_preview_local_branch_reads_the_stored_file(model_lib):
    """Our own `/model-manager/preview/...` URL is read from disk server-side
    (no HTTP round trip), matching the pre-aiohttp migration behaviour."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    with open(os.path.join(checkpoints, "src.webp"), "wb") as f:
        f.write(_webp_bytes((0, 200, 0)))

    await utils.save_model_preview(model_path, "/model-manager/preview/checkpoints/0/src.webp")
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))


@pytest.mark.asyncio
async def test_save_model_preview_skips_data_urls(model_lib, monkeypatch):
    """Browser-local exclusion covers `data:` exactly like `blob:` (the
    aiohttp-migration parity list): never fetched, never written, warned with the historical
    browser-local wording. A regression that checks only `blob:` falls into
    the invalid-URL warning - different wording, same skip - so the message
    class is pinned, not just the absence of a fetch."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    http_client = import_ext("http_client")

    async def no_fetch(*_a, **_k):
        raise AssertionError("a data: URL must not reach the HTTP layer")

    monkeypatch.setattr(http_client, "fetch_preview", no_fetch)
    warned: list[str] = []
    monkeypatch.setattr(utils, "print_warning", lambda msg, *_a: warned.append(msg))

    model_path = os.path.join(str(model_lib / "checkpoints"), "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    await utils.save_model_preview(model_path, "data:image/png;base64,AAAA")
    assert not os.path.exists(os.path.join(str(model_lib / "checkpoints"), "m.webp"))
    assert any("browser-local" in w for w in warned), warned


@pytest.mark.asyncio
async def test_save_model_preview_skips_a_url_that_is_not_http(model_lib, monkeypatch):
    """A preview source that is neither our own readable preview file nor an
    ``http`` URL is SKIPPED with the historical warning — it must never reach
    the HTTP layer and must never raise.

    Measured hole: deleting the `if not url.startswith("http")` guard survived
    the whole suite. The reachable shape is exactly what a hub page or a stale
    editor gallery hands this path — a relative `/model-manager/preview/...`
    URL whose file is gone (or whose model type/index no longer exists), so
    `_resolve_local_preview` answers None and the code falls through. Without
    the guard the URL goes to aiohttp, which raises an invalid-URL error
    instead of the documented "Ignoring invalid preview URL" skip: the tolerant
    download-completion contract ("an unusable preview must never fail an
    otherwise finished download") then depends on the outer per-item
    `except Exception` rather than on the guard that documents it, and the
    editor path surfaces a transport error instead of the historical wording.
    """
    _skip_without_native()
    import os

    utils = import_ext("utils")
    http_client = import_ext("http_client")

    async def no_fetch(*_a, **_k):
        raise AssertionError("a non-http URL must not reach the HTTP layer")

    monkeypatch.setattr(http_client, "fetch_preview", no_fetch)
    warned: list[str] = []
    monkeypatch.setattr(utils, "print_warning", lambda msg, *_a: warned.append(msg))

    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")

    # A relative URL of OUR OWN scheme whose stored file no longer exists.
    await utils.save_model_preview(model_path, "/model-manager/preview/checkpoints/0/gone.webp")
    # A relative URL that is not our preview route at all.
    await utils.save_model_preview(model_path, "/some/other/route.png")
    # A scheme the server can never fetch, but which is not the browser-local
    # pair the dedicated guard above handles.
    await utils.save_model_preview(model_path, "ftp://cdn.example.com/p.png")

    assert not os.path.exists(os.path.join(checkpoints, "m.webp")), "a skipped source writes nothing"
    assert len(warned) == 3, warned
    assert all("Ignoring invalid preview URL" in w for w in warned), warned


def test_resolve_local_preview_refuses_a_url_outside_the_preview_route(model_lib):
    """The route prefix is checked INSIDE the resolver, not only by its callers.

    Both call sites gate on `url.startswith("/model-manager/preview/")` before
    calling, so dropping the resolver's own `parts[0:2] != ["model-manager",
    "preview"]` test measured as an equivalent mutation today. It is pinned
    anyway because it is the guard that keeps the function safe for the NEXT
    caller: the containment it provides (model-type root from the URL, index
    from the URL, tail joined onto it) is meaningless for a path that is not a
    preview route, and `_resolve_local_preview` is a module-level helper any
    future route can import.
    """
    import os

    utils = import_ext("utils")
    inside = model_lib / "checkpoints" / "ok.webp"
    inside.write_bytes(b"RIFF....WEBP")

    # the positive control: the same file through the real preview route
    resolved = utils._resolve_local_preview("/model-manager/preview/checkpoints/0/ok.webp")
    assert resolved == utils.join_path(str(model_lib / "checkpoints"), "ok.webp"), resolved
    assert resolved is not None and os.path.isfile(resolved)

    assert utils._resolve_local_preview("/model-manager/download/checkpoints/0/ok.webp") is None
    assert utils._resolve_local_preview("/other/model-manager/preview/checkpoints/0/ok.webp") is None
    # ...and a preview route that is too short to carry a filename
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0") is None


def test_resolve_local_preview_refuses_traversal(model_lib):
    """Containment at the local-preview read (the aiohttp-migration junction):
    the preview
    SOURCE string is not trusted input (the download-completion path feeds it
    from hub page data, the editor path from a POST body), so a
    `/model-manager/preview/<type>/<index>/...` URL whose tail leaves the
    model root with a `..` segment must resolve to NOTHING - reading any file
    the ComfyUI process can reach would smuggle it into the preview slot,
    retrievable over the public preview route. The live
    `GET /model-manager/preview/...` route applies the same realpath guard
    (py/information.py); this closes the mirror image of it."""
    import os

    utils = import_ext("utils")
    (model_lib / "private.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/../private.png") is None
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/a/b/../../../private.png") is None

    inside = model_lib / "checkpoints" / "ok.webp"
    inside.write_bytes(b"RIFF....WEBP")
    resolved = utils._resolve_local_preview("/model-manager/preview/checkpoints/0/ok.webp")
    # The resolver returns a join_path()-normalised path (forward slashes -
    # the same shape the live preview route builds and open() accepts on
    # every platform), NOT pathlib's OS-native flavour: on Windows a
    # `str(Path)` comparison would fail on the separators alone (observed on
    # the native workflow's Windows integration cells). Compare against the
    # production normalisation and re-check that it really is the file.
    assert resolved == utils.join_path(str(model_lib / "checkpoints"), "ok.webp")
    assert resolved is not None and os.path.isfile(resolved)


@pytest.mark.asyncio
async def test_resolve_preview_sources_refuses_traversal(model_lib):
    """Editor-path junction: an escaping local preview URL must fail to
    resolve (surfaced in the historical `invalid preview url` failure), and
    the bytes outside the model root must NEVER be staged."""
    utils = import_ext("utils")
    (model_lib / "private.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    staged, failures = await utils.resolve_preview_sources(["/model-manager/preview/checkpoints/0/../private.png"])
    assert staged == [], "a file outside the model root must not be staged as a preview"
    assert len(failures) == 1


def test_preview_timeout_stays_the_historical_budget():
    """aiohttp-migration parity: the preview fetch keeps the exact (connect,
    read) pair the
    removed `requests.get(timeout=(15, 120))` literals used - the
    pool-exhaustion analysis behind the aiohttp migration depends on THIS
    budget being bounded, so the constant, the fetch_preview default binding
    and the aiohttp timeout mapping (no overall deadline) are all pinned."""
    import inspect

    http_client = import_ext("http_client")
    assert http_client.PREVIEW_TIMEOUT == (15.0, 120.0)
    default = inspect.signature(http_client.fetch_preview).parameters["timeout"].default
    assert default == http_client.PREVIEW_TIMEOUT
    timeout = http_client.client_timeout(http_client.PREVIEW_TIMEOUT)
    assert timeout.connect == 15.0 and timeout.sock_read == 120.0 and timeout.total is None


def test_timeout_table_keeps_the_historical_requests_budgets():
    """aiohttp parity for the REST of the table: every shared timeout constant
    is the verbatim (connect, read-between-bytes) pair the replaced
    `requests.get(timeout=…)` literals used - the pool-exhaustion analysis
    behind the migration is quantified with THESE budgets. search.py aliases
    SEARCH_TIMEOUT from the shared policy and identify.py's scalar
    _LOOKUP_TIMEOUT maps onto the same 12/12 pair (client_timeout duplicates a
    bare float, exactly like requests does). A silent retune would change the
    hang behaviour of every hub route while all functional tests stay green."""
    http_client = import_ext("http_client")
    search = import_ext("search")
    identify = import_ext("identify")
    assert http_client.SEARCH_TIMEOUT == (12.0, 12.0)
    assert http_client.HUB_TIMEOUT == (10.0, 60.0)
    assert http_client.AVATAR_TIMEOUT == (8.0, 8.0)
    assert search.SEARCH_TIMEOUT is http_client.SEARCH_TIMEOUT, "search must alias the shared policy"
    lookup = http_client.client_timeout(identify._LOOKUP_TIMEOUT)
    assert (lookup.connect, lookup.sock_read, lookup.total) == (12.0, 12.0, None)


@pytest.mark.asyncio
async def test_save_model_previews_is_tolerant_of_a_bad_entry(hub_factory, model_lib):
    """The download-completion path stays tolerant: a 500 on one gallery entry
    is warned+skipped, the good one is written, and the call does NOT raise."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    model_path = os.path.join(str(model_lib / "checkpoints"), "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    hub = await hub_factory(
        {
            "GET /ok.webp": (200, _webp_bytes(), {"Content-Type": "image/webp"}),
            "GET /bad.webp": (500, {}),
        }
    )
    written = await utils.save_model_previews(model_path, [f"{hub.base}/ok.webp", f"{hub.base}/bad.webp"])
    assert written == 1
    assert os.path.isfile(os.path.join(str(model_lib / "checkpoints"), "m.webp"))


@pytest.mark.asyncio
async def test_resolve_preview_sources_parity(hub_factory):
    """Editor path (resolve half): a good URL stages its bytes+content-type, and
    each failure class keeps its historical wording (404 -> requests text,
    blob -> 'browser-local', non-URL -> 'invalid preview url')."""
    utils = import_ext("utils")
    webp = _webp_bytes((10, 20, 30))
    hub = await hub_factory(
        {
            "GET /ok.webp": (200, webp, {"Content-Type": "image/webp"}),
            "GET /gone.webp": (404, {}),
        }
    )
    staged, failures = await utils.resolve_preview_sources(
        [f"{hub.base}/ok.webp", f"{hub.base}/gone.webp", "blob:xyz", "not-a-url"]
    )
    assert len(staged) == 1
    name, content_type, content = staged[0]
    assert name.endswith("/ok.webp")
    assert content_type == "image/webp"
    assert content == webp
    joined = "; ".join(failures)
    assert len(failures) == 3
    assert "404 Client Error" in joined
    assert "browser-local preview url" in joined
    assert "invalid preview url" in joined


@pytest.mark.asyncio
async def test_write_resolved_previews_rewrites_the_gallery(model_lib):
    """Editor path (write half): staged bytes are re-encoded into the suffix
    slots and the old set is replaced."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    staged = [
        ("a.webp", "image/webp", _webp_bytes((255, 0, 0))),
        ("b.webp", "image/webp", _webp_bytes((0, 255, 0))),
    ]
    written = utils.write_resolved_previews(model_path, staged)
    assert written == 2
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))
    assert os.path.isfile(os.path.join(checkpoints, "m.preview.webp"))


@pytest.mark.asyncio
async def test_update_model_junction_resolve_write_then_remove(hub_factory, model_lib):
    """Junction test (the 'junction' gap discipline): the editor route resolves the
    gallery on the loop (``_resolve_update_previews``) and hands the result to
    ``update_model``, which writes/removes in the executor. Both halves are
    pinned above; this pins the CONNECTION so a signature/plumbing regression
    between them (the classic untested-junction defect) fails here."""
    _skip_without_native()
    import os

    manager = import_ext("manager")
    mm = manager.ModelManager()
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    hub = await hub_factory({"GET /p.webp": (200, _webp_bytes(), {"Content-Type": "image/webp"})})

    # ("write", staged): an http gallery entry is fetched on the loop, then written.
    model_data = {"previewFile": f"{hub.base}/p.webp"}
    resolved = await mm._resolve_update_previews(model_data)
    assert resolved is not None and resolved[0] == "write"
    mm.update_model(model_path, model_data, resolved)
    webp_path = os.path.join(checkpoints, "m.webp")
    assert os.path.isfile(webp_path)

    # ("remove",): the "undefined" sentinel deletes the stored preview.
    resolved = await mm._resolve_update_previews({"previewFile": "undefined"})
    assert resolved == ("remove",)
    mm.update_model(model_path, {}, resolved)
    assert not os.path.isfile(webp_path)

    # None: no preview keys -> no preview work (and no crash).
    resolved = await mm._resolve_update_previews({"description": "x"})
    assert resolved is None
    mm.update_model(model_path, {}, resolved)


def test_py_backend_has_no_direct_requests_usage():
    """aiohttp migration gate: `py/` must not import or call `requests` directly any more (it
    stays only as a transitive dep of modelscope_hub). AST-based so docstrings /
    comments that mention `requests.get` (http_client.py explains the parity)
    are NOT false positives."""
    import ast

    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "py").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "requests" or alias.name.startswith("requests."):
                        offenders.append(f"{path.name}: import requests")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "requests" or (node.module or "").startswith("requests."):
                    offenders.append(f"{path.name}: from requests")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "requests":
                offenders.append(f"{path.name}: requests.{node.attr}")
    assert not offenders, f"direct requests usage remains in py/: {offenders}"


@pytest.mark.asyncio
async def test_resolve_preview_sources_mixed_source_kinds(hub_factory, model_lib):
    """Junction (aiohttp migration): one gallery mixing an http URL, our own local preview URL,
    a blob: URL and a non-URL string — each takes its historical branch and the
    per-index failure wording is unchanged."""
    import os

    utils = import_ext("utils")
    webp = _webp_bytes()
    checkpoints = str(model_lib / "checkpoints")
    # a stored local preview the local branch can resolve
    with open(os.path.join(checkpoints, "stored.webp"), "wb") as f:
        f.write(webp)
    hub = await hub_factory({"GET /ok.webp": (200, webp, {"Content-Type": "image/webp"})})

    staged, failures = await utils.resolve_preview_sources(
        [
            f"{hub.base}/ok.webp",  # http -> fetched
            "/model-manager/preview/checkpoints/0/stored.webp",  # local -> read from disk
            "blob:http://x/y",  # blob -> failure wording
            "not-a-url",  # invalid -> failure wording
        ]
    )
    assert len(staged) == 2, f"http + local resolve, got {len(staged)}"
    assert staged[0][2] == webp and staged[0][0].endswith("/ok.webp")
    assert staged[1][2] == webp and staged[1][0].endswith("stored.webp")
    joined = "; ".join(failures)
    assert len(failures) == 2
    assert "browser-local preview url" in joined
    assert "invalid preview url" in joined
    # the http round trip happened exactly once (local/blob never hit the hub)
    assert hub.calls == [("GET", "/ok.webp")]


@pytest.mark.asyncio
async def test_save_model_preview_video_url_writes_the_original_bytes(hub_factory, model_lib):
    """aiohttp migration parity: a video/* preview is still stored verbatim (no re-encode), the
    async fetch must not change the video branch."""
    import os

    utils = import_ext("utils")
    video = b"\x00\x00\x00\x18ftypmp42" + b"v" * 2048
    hub = await hub_factory({"GET /p.mp4": (200, video, {"Content-Type": "video/mp4"})})
    model_path = os.path.join(str(model_lib / "checkpoints"), "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    await utils.save_model_preview(model_path, f"{hub.base}/p.mp4")
    out = os.path.join(str(model_lib / "checkpoints"), "m.mp4")
    assert os.path.isfile(out)
    with open(out, "rb") as f:
        assert f.read() == video, "video previews are stored byte-for-byte"


def _file_field(filename: str, content: bytes, content_type: str) -> web.FileField:
    """A multipart upload entry shaped exactly like aiohttp's parser output."""
    from multidict import CIMultiDict

    return web.FileField(
        name="file",
        filename=filename,
        file=io.BytesIO(content),  # type: ignore[arg-type]  # BytesIO quacks like the BufferedReader
        content_type=content_type,
        headers=CIMultiDict(),
    )


@pytest.mark.asyncio
async def test_save_model_preview_accepts_an_uploaded_file_field(model_lib):
    """aiohttp migration junction: the editor's multipart upload branch (a ``web.FileField``
    instead of a URL string) goes through the SAME async writer - the field's
    own content-type/filename drive the re-encode and no HTTP round trip
    happens. This branch moved untouched through the requests -> aiohttp
    refactor but had no test pinning it."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    png_buf = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (7, 5), (1, 2, 3)).save(png_buf, "PNG")
    png = png_buf.getvalue()

    await utils.save_model_preview(model_path, _file_field("up.png", png, "image/png"))
    out = os.path.join(checkpoints, "m.webp")
    assert os.path.isfile(out)
    with Image.open(out) as back:
        assert back.format == "WEBP" and back.size == (7, 5)

    # a non-FileField, non-str entry keeps the historical "Invalid file" error
    with pytest.raises(RuntimeError, match="Invalid file"):
        await utils.save_model_preview(model_path, 12345)


@pytest.mark.asyncio
async def test_resolve_preview_sources_stages_uploaded_file_fields():
    """aiohttp migration junction: the editor gallery may mix uploaded multipart files with
    URL strings - a FileField stages its bytes under the field's filename and
    content-type, and a non-FileField object becomes the historical
    ``Invalid file`` failure entry (not a crash)."""
    utils = import_ext("utils")
    payload = b"raw-upload-bytes"
    staged, failures = await utils.resolve_preview_sources([_file_field("shot.png", payload, "image/png"), 42])
    assert len(staged) == 1
    name, content_type, content = staged[0]
    assert name == "shot.png"
    assert content_type == "image/png"
    assert content == payload
    assert len(failures) == 1 and "Invalid file" in failures[0]


@pytest.mark.asyncio
async def test_preview_without_native_core_degrades_per_path(model_lib, monkeypatch):
    """the prebuilt distribution degradation contract with NO loadable core: the tolerant
    download-completion path warns+skips (written == 0, the download itself
    never fails), while the editor write path surfaces the actionable
    "native core is unavailable" reason inside its historical wording."""
    native = _reset_native_loader()
    monkeypatch.setattr(native, "core_if_enabled", lambda: None)
    utils = import_ext("utils")

    import os

    from PIL import Image

    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")
    buf = io.BytesIO()
    Image.new("RGB", (8, 6), (3, 2, 1)).save(buf, "PNG")
    png = buf.getvalue()

    # tolerant path: warn + skip, never raise
    written = await utils.save_model_previews(model_path, [_file_field("up.png", png, "image/png")])
    assert written == 0
    assert not os.path.isfile(os.path.join(checkpoints, "m.webp"))

    # editor path: the failure surfaces with the historical prefix
    with pytest.raises(RuntimeError, match="Failed to save preview entries"):
        utils.write_resolved_previews(model_path, [("up.png", "image/png", png)])


def test_sniff_kind_recognises_every_documented_magic():
    """Magic-byte classification is the ONLY kind detection a preview gets when
    the hub answers with a generic/empty content-type (multipart uploads and
    proxied CDN responses routinely do). Each magic decides whether the bytes
    are stored verbatim (video) or re-encoded (image), so a dropped entry does
    not merely change an error message - it turns a working preview into
    ``FileTypeError: expected image or video``."""
    utils = import_ext("utils")
    assert utils._sniff_kind(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0d") == "image"
    assert utils._sniff_kind(b"\xff\xd8\xff\xe0\x00\x00\x00\x00\x00\x00") == "image"
    assert utils._sniff_kind(b"GIF87a\x00\x00\x00\x00\x00\x00") == "image"
    assert utils._sniff_kind(b"GIF89a\x00\x00\x00\x00\x00\x00") == "image"
    assert utils._sniff_kind(b"RIFF\x24\x00\x00\x00WEBPVP8 ") == "image"
    assert utils._sniff_kind(b"BM\x36\x00\x00\x00\x00\x00\x00\x00") == "image", "BMP is a supported preview format"
    assert utils._sniff_kind(b"\x00\x00\x00\x18ftypmp42") == "video"
    assert utils._sniff_kind(b"\x00\x00\x00\x1cftypisom") == "video"
    assert utils._sniff_kind(b"\x1aE\xdf\xa3\x00\x00\x00\x00\x00\x00") == "video"
    assert utils._sniff_kind(b"\x00" * 12) is None
    assert utils._sniff_kind(b"") is None
    # RIFF is a CONTAINER, not a format: AVI and WAV share the fourcc with WebP.
    # Matching on `RIFF` alone routes a video/audio payload into the image leg
    # (PIL + the zenwebp decoder) instead of storing it verbatim as a video —
    # the same dispatch argument `test_is_webp_requires_the_webp_fourcc` makes
    # for `_is_webp`, on the other side of the same junction.
    assert utils._sniff_kind(b"RIFF\x00\x00\x00\x00AVI LIST") is None, "a RIFF/AVI container is not an image"
    assert utils._sniff_kind(b"RIFF\x00\x00\x00\x00WAVEfmt ") is None, "a RIFF/WAVE container is not an image"


@pytest.mark.asyncio
async def test_fetch_bytes_capped_boundary_is_exact(hub_factory):
    """The avatar/preview byte cap must be enforced at EXACTLY ``max_bytes``:
    a body of that size is the last acceptable one, one byte more is refused.
    A loosened comparison (``> max_bytes * N``, or dropping the check while
    streaming) still passes a test whose body is comfortably oversized, which
    is how an in-memory cache guard silently stops being one."""
    http_client = import_ext("http_client")
    body = b"x" * 64
    hub = await hub_factory({"GET /exact": (200, body, {"Content-Type": "image/png"})})
    assert await http_client.fetch_bytes_capped(f"{hub.base}/exact", max_bytes=64) == body
    assert await http_client.fetch_bytes_capped(f"{hub.base}/exact", max_bytes=63) is None


@pytest.mark.asyncio
async def test_video_preview_keeps_the_url_extension_when_the_content_type_is_generic(hub_factory, model_lib):
    """A video preview is stored VERBATIM, so its extension is the only record
    of what the bytes actually are. The extension comes from the URL first and
    the content-type map second (``.mp4`` last): a CDN that serves
    ``application/octet-stream`` for a ``.webm`` must not have the clip filed as
    an ``.mp4`` (which no player would then treat as Matroska)."""
    import os

    utils = import_ext("utils")
    video = b"\x1aE\xdf\xa3" + b"v" * 2048  # EBML head -> _sniff_kind says "video"
    hub = await hub_factory({"GET /clip.webm": (200, video, {"Content-Type": "application/octet-stream"})})
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")

    await utils.save_model_preview(model_path, f"{hub.base}/clip.webm")

    out = os.path.join(checkpoints, "m.webm")
    assert os.path.isfile(out), "the URL's .webm must decide the stored extension"
    assert not os.path.isfile(os.path.join(checkpoints, "m.mp4")), "it must not fall through to the .mp4 default"
    with open(out, "rb") as f:
        assert f.read() == video


@pytest.mark.asyncio
async def test_video_extension_survives_case_and_a_query_string(hub_factory, model_lib):
    """The URL link of the video extension chain normalises BOTH the case and
    the query string, and the content-type link lowercases its key.

    All three normalisations measured as unpinned: removing any one of them
    left the whole suite green, because the two existing chain tests use a
    lowercase, query-less URL and a lowercase content type.

    These are not exotic shapes — they are the NORMAL shape of a hub preview.
    Signed CDN objects carry a query string (``…/clip.webm?token=…``), object
    keys keep the uploader's casing (``Preview.WEBM``), and MIME subtype
    matching is case-insensitive per RFC 2045, so a hub answering
    ``Video/WEBM`` is legal. A video preview is stored verbatim, so when the
    URL link misses, the extension silently falls through to the content-type
    map (or to ``.mp4``) and a Matroska clip is filed as an MP4 that no player
    will treat as one.
    """
    import os

    utils = import_ext("utils")
    video = b"\x1aE\xdf\xa3" + b"v" * 2048  # EBML head -> _sniff_kind says "video"
    # every route serves the SAME bytes with a content type that maps to .mp4,
    # so only the URL link can produce .webm — the discriminating signal.
    hub = await hub_factory(
        {
            "GET /Clip.WEBM": (200, video, {"Content-Type": "video/mp4"}),
            "GET /clip.webm": (200, video, {"Content-Type": "video/mp4"}),
            "GET /stream": (200, video, {"Content-Type": "Video/WEBM"}),
        }
    )
    checkpoints = str(model_lib / "checkpoints")
    for name in ("upper.safetensors", "query.safetensors", "ctype.safetensors"):
        with open(os.path.join(checkpoints, name), "wb") as f:
            f.write(b"x")

    # 1. the URL's extension wins regardless of case
    await utils.save_model_preview(os.path.join(checkpoints, "upper.safetensors"), f"{hub.base}/Clip.WEBM")
    # 2. ...and survives the signed-CDN query string
    await utils.save_model_preview(
        os.path.join(checkpoints, "query.safetensors"), f"{hub.base}/clip.webm?token=abc&sig=1"
    )
    # 3. with no usable URL extension, a mixed-case content type still maps
    await utils.save_model_preview(os.path.join(checkpoints, "ctype.safetensors"), f"{hub.base}/stream")

    for name in ("upper", "query", "ctype"):
        assert os.path.isfile(os.path.join(checkpoints, f"{name}.webm")), f"{name}: the .webm link was lost"
        assert not os.path.isfile(os.path.join(checkpoints, f"{name}.mp4")), f"{name}: fell through to the .mp4 default"


def test_write_resolved_previews_removes_the_slots_a_shrunk_gallery_leaves_behind(model_lib):
    """Editor-path junction: shrinking a gallery must DELETE the freed slots.
    ``write_resolved_previews`` writes into positional slots, so without the
    ``remove_model_preview`` pass a 3-preview gallery edited down to 1 keeps
    ``m.preview.webp`` / ``m.preview2.webp`` on disk - the listing still finds
    them, the carousel still shows them, and the user's deletion silently did
    not happen. A stale sibling of a DIFFERENT extension (left by an older
    gallery) must go too."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")

    three = [(f"{i}.webp", "image/webp", _webp_bytes((i * 40 + 9, 10, 10))) for i in range(3)]
    assert utils.write_resolved_previews(model_path, three) == 3
    for name in ("m.webp", "m.preview.webp", "m.preview2.webp"):
        assert os.path.isfile(os.path.join(checkpoints, name)), name

    # a leftover of another extension, as an older gallery would leave behind
    png_buf = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (6, 5), (1, 2, 3)).save(png_buf, "PNG")
    stale = os.path.join(checkpoints, "m.preview3.png")
    with open(stale, "wb") as f:
        f.write(png_buf.getvalue())

    assert utils.write_resolved_previews(model_path, [("a.webp", "image/webp", _webp_bytes((9, 9, 9)))]) == 1
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))
    for name in ("m.preview.webp", "m.preview2.webp", "m.preview3.png"):
        assert not os.path.exists(os.path.join(checkpoints, name)), f"{name} must be removed when the gallery shrinks"


@pytest.mark.asyncio
async def test_gallery_slot_boundaries_are_exact(model_lib, monkeypatch):
    """The naming scheme has exactly ``len(_PREVIEW_SUFFIXES)`` slots. Both
    gallery writers must treat that number as INCLUSIVE: a full gallery is
    legal, one entry past it is refused - and refused on the write path BEFORE
    anything is deleted (a size check after ``remove_model_preview`` would
    destroy the existing gallery and then raise). On the tolerant download
    path the over-the-limit entry is dropped with the "gallery exceeds"
    warning, never with an IndexError leaking out of the slot lookup."""
    _skip_without_native()
    import os

    utils = import_ext("utils")
    slots = len(utils._PREVIEW_SUFFIXES)
    assert slots == 20, "the scheme is primary + .preview + .preview2..19"

    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")

    full = [(f"{i}.webp", "image/webp", _webp_bytes((i + 1, 2, 3), size=(4, 4))) for i in range(slots)]
    assert utils.write_resolved_previews(model_path, full) == slots
    assert os.path.isfile(os.path.join(checkpoints, f"m{utils._PREVIEW_SUFFIXES[slots - 1]}.webp"))

    with pytest.raises(RuntimeError, match=r"Too many preview entries: 21 \(max 20\)"):
        utils.write_resolved_previews(
            model_path, [*full, ("x.webp", "image/webp", _webp_bytes((1, 2, 3), size=(4, 4)))]
        )
    # the refused call must not have touched the gallery it was about to rewrite
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))
    assert os.path.isfile(os.path.join(checkpoints, f"m{utils._PREVIEW_SUFFIXES[slots - 1]}.webp"))

    warned: list[str] = []
    monkeypatch.setattr(utils, "print_warning", lambda msg, *_a: warned.append(msg))
    items = [_file_field(f"u{i}.png", _png_bytes(), "image/png") for i in range(slots + 1)]
    written = await utils.save_model_previews(model_path, items)
    assert written == slots, "the first `slots` entries are written"
    assert any("gallery exceeds" in w for w in warned), warned
    assert not any("out of range" in w for w in warned), f"the slot lookup must be guarded, not raised: {warned}"


def _png_bytes(rgb=(5, 6, 7), size=(4, 4)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_the_shared_session_honours_environment_proxies():
    """aiohttp migration parity: `requests` reads ``HTTP(S)_PROXY`` /
    ``NO_PROXY`` by DEFAULT, aiohttp only opts in - so the shared session must
    be constructed with ``trust_env=True`` or every hub round trip silently
    stops working behind a corporate or CI proxy. No mock-hub test can see
    this (the mock is reached over loopback), so the flag itself is pinned."""
    http_client = import_ext("http_client")
    session = await http_client.get_session()
    assert session.trust_env is True


def test_raise_for_status_matches_the_requests_boundaries():
    """`requests`' ``raise_for_status`` raises for 4xx/5xx ONLY: a 3xx that
    reaches the call (a 304 revalidation, a redirect aiohttp was told not to
    follow) is not an error. Tightening the boundary to ``< 300`` would turn
    those into 500s, and the wording/attribute contract the call sites read
    (``str(exc)`` verbatim + ``exc.response.status_code`` for the Civitai 401
    guidance) is pinned here alongside it."""
    http_client = import_ext("http_client")
    for status in (200, 204, 301, 302, 304, 399):
        http_client.raise_for_status(status, "reason", "https://hub.example/x")
    with pytest.raises(http_client.HttpStatusError) as client_err:
        http_client.raise_for_status(404, "Not Found", "https://hub.example/x")
    assert str(client_err.value) == "404 Client Error: Not Found for url: https://hub.example/x"
    assert client_err.value.response.status_code == 404
    with pytest.raises(http_client.HttpStatusError) as server_err:
        http_client.raise_for_status(503, "Service Unavailable", "https://hub.example/x")
    assert str(server_err.value) == "503 Server Error: Service Unavailable for url: https://hub.example/x"
    assert server_err.value.response.status_code == 503


def test_gallery_listing_order_is_slot_major_not_extension_major(model_lib):
    """The preview LISTING order is slot-major (`for suffix in _PREVIEW_SUFFIXES:
    for ext in PREVIEW_EXTENSIONS`), never extension-major.

    This is the order `manager.scan_models` publishes and it has to agree with
    the positional slot writes of `save_model_previews()` /
    `write_resolved_previews()`. Extension-major order was a real historical
    defect (documented on `preview_candidates`): a gallery that mixes a video
    into a later slot lists `m.preview2.mp4` BEFORE the primary `m.webp`, so the
    carousel's primary and the "which file is slot 0" answer both flipped on
    every rescan and a saved primary swap never stuck. Pinning the order needs a
    MIXED-EXTENSION gallery — every other gallery test here uses one extension,
    where the two orders coincide.
    """
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")

    # slot 0 = an image, slot 1 = absent, slot 2 = a video. `PREVIEW_EXTENSIONS`
    # lists ".webm"/".mp4" BEFORE ".webp", so extension-major order puts the
    # video first; slot-major keeps the primary at the head.
    files = ["m.webp", "m.preview2.mp4"]
    for name in files:
        with open(os.path.join(checkpoints, name), "wb") as f:
            f.write(b"x")

    listed = utils.get_model_all_previews(os.path.join(checkpoints, "m.safetensors"))
    assert listed == ["m.webp", "m.preview2.mp4"], (
        f"the listing must follow slot order, got {listed} — an extension-major order "
        "re-promotes a later video slot over the primary on every rescan"
    )
    assert utils.get_model_preview_name(os.path.join(checkpoints, "m.safetensors")) == "m.webp"

    # and the same order through the pure-name helper the scan uses
    assert utils.previews_in_names(set(files), "m") == ["m.webp", "m.preview2.mp4"]


# ---------------------------------------------------------------------------
# the shared session's shutdown hook and the per-call-site timeout budgets
# ---------------------------------------------------------------------------
class _FakeApp:
    """Minimal aiohttp ``Application`` stand-in: only ``on_cleanup`` matters."""

    def __init__(self) -> None:
        self.on_cleanup: list = []


class _FakeServer:
    def __init__(self, app) -> None:
        self.app = app


@pytest.mark.asyncio
async def test_install_cleanup_hook_registers_the_session_close(monkeypatch):
    """The extension entry point calls ``http_client.install_cleanup_hook()``
    so the shared aiohttp session is closed when ComfyUI shuts down — without
    it the session outlives its loop, leaks the connector's sockets and logs
    "Unclosed client session". Nothing pinned ANY of it: replacing
    ``app.on_cleanup.append(_on_cleanup)`` with ``pass`` kept the whole suite
    green, because no test ever looked at the hook list.

    Pins all four halves of the contract: exactly one callback is registered,
    that callback really closes the shared session, a server object without a
    usable ``app`` is a silent no-op, and an ``app`` that raises on attribute
    access must not break startup (the docstring's "never break startup on an
    unexpected server object").
    """
    config = import_ext("config")
    http_client = import_ext("http_client")

    app = _FakeApp()
    monkeypatch.setattr(config, "serverInstance", _FakeServer(app))
    http_client.install_cleanup_hook()
    assert len(app.on_cleanup) == 1, "exactly one cleanup callback must be registered"

    # the registered callback really closes the session
    session = await http_client.get_session()
    assert not session.closed
    await app.on_cleanup[0](app)
    assert session.closed, "the cleanup callback must close the shared session"
    assert http_client._session is None, "and drop the module-level handle"

    # a server without an app: silent no-op, nothing registered, no raise
    bare = _FakeApp()
    monkeypatch.setattr(config, "serverInstance", _FakeServer(None))
    http_client.install_cleanup_hook()
    assert bare.on_cleanup == []

    # an app without on_cleanup: same
    monkeypatch.setattr(config, "serverInstance", _FakeServer(object()))
    http_client.install_cleanup_hook()

    # an app whose attribute access explodes: the hook must swallow it
    class _Exploding:
        @property
        def app(self):
            raise RuntimeError("no server for you")

    monkeypatch.setattr(config, "serverInstance", _Exploding())
    http_client.install_cleanup_hook()  # must not raise


def test_every_hub_call_site_uses_its_documented_timeout_budget():
    """The timeout CONSTANTS are pinned by
    ``test_timeout_table_keeps_the_historical_requests_budgets``; this pins the
    JUNCTION — the budget each call site actually ends up with. A call site that
    silently switches to another constant (or drops its explicit budget for a
    shared default) keeps every functional test green while changing that
    route's hang behaviour, and the mock hub answers instantly so no behaviour
    test can observe it.

    The budgets are the verbatim `requests` literals the aiohttp migration
    replaced (verified against the removed lines of that commit):
    `timeout=10, stream=True` for the avatar BYTES fetch — a DIFFERENT call from
    the avatar/owner *info* probes, which used `timeout=8`; `SEARCH_TIMEOUT` for
    the search fan-out and the two Civitai probes; `_LOOKUP_TIMEOUT` for the
    by-hash lookup; `(10, 60)` for the hub page lookups; `(15, 120)` for
    previews; and `HUB_TIMEOUT` for the README fetch (born in the aiohttp era,
    so it has no requests predecessor).

    The assertion is a whole-set equality, so a NEW call site without a pin and
    a REMOVED one both fail: the table cannot quietly stop covering the code.
    """
    import ast
    from collections import Counter

    http_client = import_ext("http_client")
    modules = {
        "search": import_ext("search"),
        "readme": import_ext("readme"),
        "identify": import_ext("identify"),
        "information": import_ext("information"),
        "utils": import_ext("utils"),
    }
    #: the default each primitive applies when the call site passes no budget
    primitive_defaults = {
        "fetch_json": http_client.HUB_TIMEOUT,
        "fetch_status_json": http_client.HUB_TIMEOUT,
        "fetch_bytes_capped": http_client.AVATAR_TIMEOUT,
        "fetch_preview": http_client.PREVIEW_TIMEOUT,
    }

    def resolve(expr, module_name: str):
        """Evaluate a call site's `timeout=` expression to its requests-style pair."""
        if expr is None:
            return None
        if isinstance(expr, ast.Constant):
            return float(expr.value)
        if isinstance(expr, ast.Name):
            return getattr(modules[module_name], expr.id)
        if isinstance(expr, ast.Attribute):
            return getattr(http_client, expr.attr)
        raise AssertionError(f"unsupported timeout expression: {ast.unparse(expr)}")

    def owner(node, parents: dict) -> str:
        """The enclosing function name of an AST node (module-level: `<module>`)."""
        current = node
        while current is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return current.name
            current = parents.get(current)
        return "<module>"

    discovered: Counter = Counter()
    budgets: dict = {}
    for rel, module_name in (
        ("py/search.py", "search"),
        ("py/readme.py", "readme"),
        ("py/identify.py", "identify"),
        ("py/information.py", "information"),
        ("py/utils.py", "utils"),
    ):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        parents: dict = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            method = node.func.attr
            if method not in primitive_defaults:
                continue
            if not isinstance(node.func.value, ast.Name) or node.func.value.id != "http_client":
                continue
            key = (rel, owner(node, parents), method)
            discovered[key] += 1
            expr = next((kw.value for kw in node.keywords if kw.arg == "timeout"), None)
            passed = resolve(expr, module_name)
            budget = http_client.client_timeout(passed if passed is not None else primitive_defaults[method])
            effective = (budget.connect, budget.sock_read, budget.total)
            if key in budgets:
                assert budgets[key] == effective, f"{key}: two call sites with different budgets"
            budgets[key] = effective

    assert discovered, "no http_client call site found — the AST walk is broken, not the code"
    assert dict(discovered) == {
        ("py/search.py", "_fetch_avatar_bytes", "fetch_bytes_capped"): 1,
        ("py/search.py", "_ms_owner_info", "fetch_status_json"): 1,
        ("py/search.py", "_hf_avatar", "fetch_status_json"): 1,
        ("py/search.py", "_search_civitai", "fetch_json"): 1,
        ("py/search.py", "civitai_whoami", "fetch_json"): 1,
        ("py/search.py", "civitai_image_meta", "fetch_json"): 1,
        ("py/readme.py", "fetch_hub_readme", "fetch_bytes_capped"): 1,
        ("py/identify.py", "lookup_by_hashes", "fetch_status_json"): 1,
        ("py/information.py", "search_by_url", "fetch_json"): 2,
        ("py/information.py", "search_by_url", "fetch_status_json"): 1,
        ("py/utils.py", "save_model_preview", "fetch_preview"): 1,
        ("py/utils.py", "resolve_preview_sources", "fetch_preview"): 1,
    }, f"the http_client call-site set changed — re-derive the budget table: {dict(discovered)}"
    assert budgets == {
        ("py/search.py", "_fetch_avatar_bytes", "fetch_bytes_capped"): (10.0, 10.0, None),
        ("py/search.py", "_ms_owner_info", "fetch_status_json"): (8.0, 8.0, None),
        ("py/search.py", "_hf_avatar", "fetch_status_json"): (8.0, 8.0, None),
        ("py/search.py", "_search_civitai", "fetch_json"): (12.0, 12.0, None),
        ("py/search.py", "civitai_whoami", "fetch_json"): (12.0, 12.0, None),
        ("py/search.py", "civitai_image_meta", "fetch_json"): (12.0, 12.0, None),
        ("py/readme.py", "fetch_hub_readme", "fetch_bytes_capped"): (10.0, 60.0, None),
        ("py/identify.py", "lookup_by_hashes", "fetch_status_json"): (12.0, 12.0, None),
        ("py/information.py", "search_by_url", "fetch_json"): (10.0, 60.0, None),
        ("py/information.py", "search_by_url", "fetch_status_json"): (10.0, 60.0, None),
        ("py/utils.py", "save_model_preview", "fetch_preview"): (15.0, 120.0, None),
        ("py/utils.py", "resolve_preview_sources", "fetch_preview"): (15.0, 120.0, None),
    }, f"a call site changed its effective budget: {budgets}"
    # `total` is None everywhere: the requests parity contract (no overall
    # deadline — a slow-but-steady transfer is never aborted)
    assert all(b[2] is None for b in budgets.values()), budgets


# ---------------------------------------------------------------------------
# second-pass mutation gaps (measured SURVIVED on the current tip)
# ---------------------------------------------------------------------------


def test_preview_extension_priority_keeps_videos_before_images_within_a_slot():
    """Within ONE gallery slot a video outranks an image (the documented
    "videos first, then images" priority of ``PREVIEW_EXTENSIONS``).

    Complementary to `test_gallery_listing_order_is_slot_major_not_extension_major`,
    which pins the SLOT-major order end to end through `get_model_all_previews`;
    this pins the extension order INSIDE a slot, which that fixture (one
    extension per slot) cannot see — reversing `PREVIEW_EXTENSIONS` kept the
    whole suite green.

    ``get_model_preview_name`` returns the FIRST hit of
    ``preview_candidates``, so the order decides a model's card preview
    whenever a slot holds both — which happens whenever a model that used to
    have a video preview is re-saved with an image one (the download-completion
    writer ``save_model_previews`` does not clear the slot first; only the
    editor writer does). Reversing the order silently swaps the card preview.
    """
    utils = import_ext("utils")
    names = set(utils.PREVIEW_EXTENSIONS)
    assert names == {".webm", ".mp4", ".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp"}
    assert utils.PREVIEW_EXTENSIONS.index(".webm") < utils.PREVIEW_EXTENSIONS.index(".webp")
    assert utils.PREVIEW_EXTENSIONS.index(".mp4") < utils.PREVIEW_EXTENSIONS.index(".png")
    candidates = utils.preview_candidates("m")
    # slot 0 comes first, and inside it videos before images
    assert candidates[0] == "m.webm"
    assert candidates.index("m.webp") > candidates.index("m.webm")
    # the primary slot precedes every later slot (the listing-order contract)
    assert candidates.index("m.webp") < candidates.index("m.preview.webp")
    assert candidates.index("m.preview.webp") < candidates.index("m.preview2.webp")
    # THE discriminating assertion: the slot suffix is the OUTER loop, so even
    # the LAST extension of slot 0 precedes the FIRST extension of slot 1.
    # The documented historic defect was exactly this inversion ("the old
    # extension-major order listed e.g. `m.preview2.mp4` BEFORE the primary
    # `m.webp`, so any gallery holding a video kept re-sorting the primary away
    # from slot 1 on every rescan"). An extension-major rebuild of the same
    # list keeps every assertion above, so only this one catches it.
    assert candidates.index("m.bmp") < candidates.index("m.preview.webm"), (
        "slot 0's last extension must precede slot 1's first (suffix-major order)"
    )
    assert candidates.index("m.webp") < candidates.index("m.preview2.mp4")


def test_resolve_local_preview_refuses_a_symlink_escape(model_lib):
    """The containment guard resolves symlinks (``os.path.realpath``), not just
    lexically normalises (``abspath``).

    ``_resolve_local_preview``'s docstring names the contract: "Same realpath
    guard the `GET /model-manager/preview/...` route in py/information.py
    applies". A symlink INSIDE the model folder pointing at a private file
    outside it satisfies an abspath-only check (the link's own path is under
    the base) and would then be read into the preview slot and served — the
    preview source strings are untrusted input (hub page data / POST body).
    The existing traversal tests only cover literal ``..`` segments, so the
    measured mutation (realpath -> abspath on one side) survived.

    POSIX-only in practice: Windows symlink creation needs privileges the CI
    runners do not grant, so the test skips there rather than lying (the same
    stance as ``test_a_module_symlinked_out_of_the_bin_dir_is_rejected``).
    """
    import os

    utils = import_ext("utils")
    checkpoints = model_lib / "checkpoints"
    outside = model_lib.parent / "private"
    outside.mkdir(parents=True, exist_ok=True)
    secret = outside / "private.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\n" + b"secret")
    link = checkpoints / "ok.webp"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symlinks are unavailable on this host")

    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/ok.webp") is None, (
        "a symlink escaping the model folder must not be readable through the preview slot"
    )
    # a real file inside the folder still resolves (the guard is not a blanket refusal)
    real = checkpoints / "real.webp"
    real.write_bytes(_webp_bytes())
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/real.webp") == utils.join_path(
        str(checkpoints), "real.webp"
    )


def test_resolve_local_preview_requires_an_existing_file(model_lib):
    """The guard answers None for a path that does not exist, so the caller
    takes its "not one of ours" branch instead of opening the path.

    Without the ``os.path.isfile`` gate the caller's ``open(local, "rb")``
    raises ``FileNotFoundError`` and the tolerant download path reports a
    traceback-shaped warning instead of the documented "Ignoring invalid
    preview URL" skip; the editor path reports "Invalid file" mechanics it
    never meant to. Measured SURVIVED before this pin.
    """
    utils = import_ext("utils")
    (model_lib / "checkpoints" / "here.webp").write_bytes(_webp_bytes())
    missing = utils._resolve_local_preview("/model-manager/preview/checkpoints/0/missing.webp")
    assert missing is None, "a non-existent preview path must not be handed back"
    # a directory is not a preview either (the containment check passes for it)
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/") is None


@pytest.mark.asyncio
async def test_resolve_preview_sources_skips_null_slots_but_keeps_the_gallery(model_lib, hub_factory):
    """The reachable shape of the null slot: a gallery of
    ``[None, "", <good url>]`` resolves to exactly the good entry.

    ``resolve_preview_sources`` must skip None/"" (they are not sources), and
    must NOT turn them into failures — otherwise an editor save carrying a
    null slot fails the whole gallery with "Failed to resolve preview entries".
    """
    utils = import_ext("utils")
    hub = await hub_factory({"GET /ok.webp": (200, _webp_bytes(), {"Content-Type": "image/webp"})})
    staged, failures = await utils.resolve_preview_sources([None, "", f"{hub.base}/ok.webp"])
    assert failures == [], failures
    assert len(staged) == 1, "only the real source is staged"
    assert staged[0][0] == f"{hub.base}/ok.webp"
    assert staged[0][2] == _webp_bytes()


@pytest.mark.asyncio
async def test_fetch_status_json_returns_a_payload_for_200_only(hub_factory):
    """`fetch_status_json` mirrors the call sites that branched on
    ``r.status_code != 200``: ANY status other than exactly 200 answers
    ``(status, None)`` without raising.

    Relaxing the gate to ``>= 400`` makes a 204 (no body) or a 3xx (an HTML
    redirect page) fall into ``decode_json`` and escape as ``HttpJsonError`` —
    the one thing this helper's contract forbids ("WITHOUT raising on a non-2xx
    status"). Measured SURVIVED: the existing pin only covers 404 and 200.
    """
    http_client = import_ext("http_client")
    hub = await hub_factory(
        {
            "GET /no-content": (204, b""),
            "GET /redirect": (301, b"<html>moved</html>"),
            "GET /teapot": (418, b"not a json body"),
        }
    )
    for path, expected in (("/no-content", 204), ("/redirect", 301), ("/teapot", 418)):
        status, payload = await http_client.fetch_status_json(f"{hub.base}{path}")
        assert status == expected, path
        assert payload is None, f"{path} must not be decoded as JSON"


@pytest.mark.asyncio
async def test_the_shared_session_is_closed_on_app_cleanup(prompt_server):
    """`install_cleanup_hook` must really register on the ComfyUI app.

    An aiohttp session that outlives its loop logs "Unclosed client session"
    and leaks the connector's sockets; the hook is the only thing that closes
    it on shutdown (``__init__.py`` calls it next to the watcher hooks). The
    registration is a two-line side effect nothing else observes, so the
    measured mutation (replacing ``app.on_cleanup.append`` with ``pass``)
    survived every existing test until this pin. The stub PromptServer carries
    no ``app`` attribute, so the test attaches a minimal one — which also
    covers the "unexpected server object must not break startup" branch.
    """
    http_client = import_ext("http_client")

    # branch 1: no `app` on the server object -> install silently, never raises
    http_client.install_cleanup_hook()

    class _App:
        def __init__(self) -> None:
            self.on_cleanup: list = []

    app = _App()
    prompt_server.app = app
    http_client.install_cleanup_hook()
    assert len(app.on_cleanup) == 1, "the cleanup hook must be registered exactly once"

    # and the registered callback really closes the shared session
    await http_client.get_session()
    session = http_client._session  # type: ignore[attr-defined]
    assert session is not None and not session.closed
    await app.on_cleanup[0](app)
    assert http_client._session is None  # type: ignore[attr-defined]
    assert session.closed


def test_write_resolved_previews_clears_a_slot_whose_kind_changed(model_lib):
    """The old-set removal runs on EVERY editor write, not only when the
    gallery shrinks.

    ``_write_preview_content`` picks the extension from the CONTENT (videos keep
    their container, images become WebP), so a same-size gallery whose slot
    changed kind leaves the previous container behind: slot 0 written as
    ``m.webm`` and then re-saved as an image produces ``m.webp`` WHILE ``m.webm``
    is still on disk. ``preview_candidates`` orders videos before images, so the
    STALE ``m.webm`` becomes the model's primary preview — the user replaced a
    video preview with an image and the card keeps playing the old video.
    Measured SURVIVED by a "remove only when the gallery shrinks" mutation,
    which the shrink test cannot see (it always writes fewer entries).
    """
    _skip_without_native()
    import os

    utils = import_ext("utils")
    checkpoints = str(model_lib / "checkpoints")
    model_path = os.path.join(checkpoints, "m.safetensors")
    with open(model_path, "wb") as f:
        f.write(b"x")

    video = b"\x1aE\xdf\xa3\x00\x00\x00\x00\x00\x00\x00\x00"  # EBML: _sniff_kind -> video
    # 1) slot 0 is a video, slot 1 an image
    assert (
        utils.write_resolved_previews(
            model_path, [("clip.webm", "video/webm", video), ("a.webp", "image/webp", _webp_bytes())]
        )
        == 2
    )
    assert os.path.isfile(os.path.join(checkpoints, "m.webm"))
    assert os.path.isfile(os.path.join(checkpoints, "m.preview.webp"))

    # 2) the SAME two slots re-saved, slot 0 now an image
    assert (
        utils.write_resolved_previews(
            model_path,
            [("a.webp", "image/webp", _webp_bytes((9, 1, 1))), ("b.webp", "image/webp", _webp_bytes((1, 9, 1)))],
        )
        == 2
    )
    assert not os.path.exists(os.path.join(checkpoints, "m.webm")), (
        "a slot whose kind changed must not leave the old container behind"
    )
    assert os.path.isfile(os.path.join(checkpoints, "m.webp"))
    # the primary preview is the new image, not the stale video
    assert utils.get_model_preview_name(model_path) == "m.webp"


def test_resolve_local_preview_reads_a_sub_directory_preview(model_lib):
    """A preview URL may name a file BELOW the type root (a model in a
    sub-folder), and the guard rejoins every remaining path segment:
    `"/".join(parts[4:])`, not `parts[4]`.

    Taking only `parts[4]` survived every existing test because all of them use
    a flat file name — and it turns a sub-folder preview into a read of the
    DIRECTORY (which `isfile` then rejects), so a legitimate sub-folder
    preview silently loses its round-trip read and falls through to the HTTP
    branch that a relative URL cannot satisfy.
    """
    import os

    utils = import_ext("utils")
    sub = model_lib / "checkpoints" / "sub" / "deeper"
    sub.mkdir(parents=True)
    (sub / "x.webp").write_bytes(_webp_bytes())

    resolved = utils._resolve_local_preview("/model-manager/preview/checkpoints/0/sub/deeper/x.webp")
    assert resolved == utils.join_path(str(model_lib / "checkpoints"), "sub/deeper/x.webp")
    assert os.path.isfile(resolved)
    # a query string is stripped before the split, as always
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/sub/deeper/x.webp?v=2") == resolved


def test_resolve_local_preview_refuses_a_sibling_sharing_the_root_prefix(model_lib):
    """Containment is per PATH COMPONENT, never per string prefix.

    The guard is `real_local == real_base or real_local.startswith(real_base +
    os.sep)`. Dropping the separator — the single-character weakening
    `startswith(real_base)` — passed every existing test here, because all of
    them either use a flat file name inside the root or escape with `..` far
    enough to break the prefix too.

    A sibling directory whose name merely STARTS WITH the type root's name is
    the case that separates the two: `/model-manager/preview/checkpoints/0/../
    checkpoints-secret/private.png` realpaths to `<root>/checkpoints-secret/
    private.png`, which still starts with `<root>/checkpoints`. Under the
    weakened guard the private file resolves, is read into the preview slot and
    is then retrievable over the public preview route — the exact smuggling the
    containment exists to stop. `py/utils.py::get_full_path` and
    `py/information.py::read_model_preview` apply the same separator-anchored
    form; this pins the mirror.
    """
    import os

    utils = import_ext("utils")
    sibling = model_lib / "checkpoints-secret"
    sibling.mkdir(parents=True, exist_ok=True)
    (sibling / "private.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    escaped = utils._resolve_local_preview("/model-manager/preview/checkpoints/0/../checkpoints-secret/private.png")
    assert escaped is None, "a directory that only shares the root's NAME PREFIX is still outside the root"

    # and the separator-anchored form must not over-reach: the same root's own
    # files keep resolving (the positive half of the boundary).
    inside = model_lib / "checkpoints" / "ok.webp"
    inside.write_bytes(_webp_bytes())
    assert utils._resolve_local_preview("/model-manager/preview/checkpoints/0/ok.webp") == utils.join_path(
        str(model_lib / "checkpoints"), "ok.webp"
    )
    assert os.path.isfile(str(inside))


@pytest.mark.asyncio
async def test_decode_json_degrades_an_unknown_codec_to_utf8_not_a_latin1_fallback(hub_factory):
    """An unknown declared charset must degrade to UTF-8 — and the body has to
    carry non-ASCII bytes for that promise to be observable.

    `decode_json` catches `LookupError` and retries with UTF-8, which its
    docstring states as the contract ("An unknown codec name degrades to UTF-8
    instead of escaping as a LookupError"). The existing unknown-codec coverage
    uses an ASCII-only body, where UTF-8 and any single-byte fallback agree —
    so swapping the retry encoding to latin-1 survived every test while quietly
    corrupting every non-ASCII label of a hub that declares a codec Python does
    not know.
    """
    http_client = import_ext("http_client")
    body = json.dumps({"name": "値-π-ü"}, ensure_ascii=False).encode("utf-8")
    hub = await hub_factory(
        {"GET /unknown-codec": (200, body, {"Content-Type": "application/json; charset=x-unknown-8"})}
    )
    assert await http_client.fetch_json(f"{hub.base}/unknown-codec") == {"name": "値-π-ü"}
    # the unit-level half of the same contract (no server involved)
    assert http_client.decode_json(body, "x-unknown-8") == {"name": "値-π-ü"}
    assert http_client.decode_json(body, "  x-unknown-8  ") == {"name": "値-π-ü"}


@pytest.mark.asyncio
async def test_fetch_bytes_capped_reports_an_empty_body_as_none(hub_factory):
    """A 200 with an EMPTY body is a failure (`None`), not an empty avatar.

    `fetch_bytes_capped` ends with `return body or None`, and the avatar proxy
    branches on `if body is None: raise web.HTTPNotFound()`. Dropping the `or
    None` therefore turns "the CDN answered 200 with no bytes" into a cached,
    permanently-served 200 response with an empty body and a sniffed
    content-type — the browser gets a broken image instead of a 404 it can
    fall back from. A test whose body is always non-empty cannot see the
    difference, which is how the `or None` stayed unpinned.
    """
    http_client = import_ext("http_client")
    hub = await hub_factory({"GET /empty": (200, b"", {"Content-Type": "image/png"})})
    assert await http_client.fetch_bytes_capped(f"{hub.base}/empty", max_bytes=1024) is None
    # a 404 stays None too (the other half of the same caller branch)
    hub404 = await hub_factory({"GET /gone": (404, b"")})
    assert await http_client.fetch_bytes_capped(f"{hub404.base}/gone", max_bytes=1024) is None


# ---------------------------------------------------------------------------
# measured holes of the sixth strict-scrutiny round (every mutation named in a
# docstring below was measured SURVIVING before its pin). The two holes this
# round shared with the parallel session — the sibling-prefix containment of
# `_resolve_local_preview` and the empty-body contract of
# `fetch_bytes_capped` — are pinned by that session's versions instead, so
# they are deliberately absent here.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_every_fetcher_passes_its_params_and_headers_to_the_hub(hub_factory):
    """The four shared fetchers must actually PUT their `params` / `headers`
    arguments on the wire.

    `MockHub.dispatch` records only ``(method, path)``, so every existing mock
    test is blind to the request's query string and headers. Measured: replacing
    `params=params` with `params=None` in `fetch_json` AND `fetch_status_json`,
    and `headers=headers` with `headers=None` in all four fetchers, kept the
    whole suite green — four independent survivors.

    That is not cosmetic. `search.py`'s Civitai image-meta call is the ONLY
    producer of `withMeta=true&flatMeta=true`, and its own comment records that
    without the pair "the API answers `meta: null`" — the route would quietly
    return `data: null` for every model forever. And `civitai_whoami` sends the
    user's key as `Authorization: Bearer …`; dropping the headers argument turns
    an authenticated identity check into an anonymous one (or a 401 the UI
    reports as a broken key).

    Pins, per fetcher: the query string is transmitted verbatim where the
    signature accepts one and is EMPTY where it does not, and both custom
    headers arrive.
    """
    from urllib.parse import parse_qsl

    http_client = import_ext("http_client")
    seen: list[tuple[str, str, str | None, str | None]] = []

    def record(request: web.Request):
        seen.append(
            (
                request.path,
                request.rel_url.query_string,
                request.headers.get("User-Agent"),
                request.headers.get("Authorization"),
            )
        )
        return {"ok": True}

    hub = await hub_factory({f"GET /{name}": record for name in ("json", "status", "bytes", "preview")})
    params = {"modelVersionId": "77", "withMeta": "true", "flatMeta": "true", "limit": "100"}
    headers = {"User-Agent": "ComfyUI-Model-Manager-Neo/0.1", "Authorization": "Bearer tok-1"}

    await http_client.fetch_json(f"{hub.base}/json", params=params, headers=headers)
    await http_client.fetch_status_json(f"{hub.base}/status", params=params, headers=headers)
    assert await http_client.fetch_bytes_capped(f"{hub.base}/bytes", headers=headers, max_bytes=1024)
    body, _ct = await http_client.fetch_preview(f"{hub.base}/preview", headers=headers)
    assert body

    assert [entry[0] for entry in seen] == ["/json", "/status", "/bytes", "/preview"], seen
    for path, _query, agent, authorization in seen:
        assert agent == headers["User-Agent"], f"{path}: the caller's User-Agent never reached the hub"
        assert authorization == headers["Authorization"], f"{path}: the Authorization header never reached the hub"
    # the two JSON fetchers take a params mapping; the two byte fetchers do not,
    # so an empty query is their correct shape (and a stray one would be a bug)
    assert dict(parse_qsl(seen[0][1])) == params, "fetch_json dropped/rewrote its query parameters"
    assert dict(parse_qsl(seen[1][1])) == params, "fetch_status_json dropped/rewrote its query parameters"
    assert seen[2][1] == "" and seen[3][1] == "", "the byte fetchers take no params; a query must not appear"


def test_raise_for_status_raises_on_the_400_boundary_itself():
    """The lower boundary of `requests`' `raise_for_status` is exactly 400, and
    the Client/Server wording boundary is exactly 500.

    The existing pin walks 200/204/301/302/304/399 (no raise) and 404/503
    (raise), so BOTH off-by-ones survived measurement:
    `status < 400` -> `status <= 400` makes a 400 Bad Request a SUCCESS —
    `civitai_whoami` then reports `{"success": True, "data": {"name": null}}`
    for a hub that rejected the request, and `fetch_json` hands the caller an
    error document as if it were the payload. `400 <= code < 500` -> `< 501`
    mislabels a 500 as a "Client Error" in the text every route surfaces.
    """
    http_client = import_ext("http_client")
    url = "https://hub.example/x"

    with pytest.raises(http_client.HttpStatusError) as lower:
        http_client.raise_for_status(400, "Bad Request", url)
    assert str(lower.value) == f"400 Client Error: Bad Request for url: {url}"
    assert lower.value.response.status_code == 400
    assert lower.value.status_code == 400

    with pytest.raises(http_client.HttpStatusError) as last_client:
        http_client.raise_for_status(499, "Client Closed Request", url)
    assert str(last_client.value) == f"499 Client Error: Client Closed Request for url: {url}"
    with pytest.raises(http_client.HttpStatusError) as first_server:
        http_client.raise_for_status(500, "Internal Server Error", url)
    assert str(first_server.value) == f"500 Server Error: Internal Server Error for url: {url}"


def test_rename_model_carries_every_gallery_slot_across(model_lib):
    """A rename/move keeps the WHOLE preview gallery, slot for slot.

    `rename_model` is the one place the `_PREVIEW_SUFFIXES` scheme is
    re-derived from file NAMES, and it carried an explicit BUG FIX for the
    defect where every non-primary preview was re-filed as
    `<new>.preview<ext>` — a three-image gallery collapsed onto one file and the
    `.preview2…` slots were lost entirely. Measured: the whole function had
    ZERO tests, so reverting `suffix = preview_stem[len(model_name):] …` to a
    constant `""` (exactly that defect) survived the entire suite, as did
    dropping the `suffix not in _PREVIEW_SUFFIXES -> ".preview"` normalisation.
    """
    utils = import_ext("utils")
    checkpoints = model_lib / "checkpoints"
    webp = _webp_bytes()
    for name in ("old.safetensors", "old.webp", "old.preview.png", "old.preview2.mp4", "old.md"):
        (checkpoints / name).write_bytes(b"x" if name.endswith((".safetensors", ".md")) else webp)
    model_path = str(checkpoints / "old.safetensors")

    utils.rename_model(model_path, str(checkpoints / "new.safetensors"))

    listed = utils.get_model_all_previews(str(checkpoints / "new.safetensors"))
    assert listed == ["new.webp", "new.preview.png", "new.preview2.mp4"], (
        f"the gallery order/slots did not survive the rename: {listed}"
    )
    assert utils.get_model_preview_name(str(checkpoints / "new.safetensors")) == "new.webp"
    assert (checkpoints / "new.md").is_file(), "the notes sidecar moves with the model"
    assert not (checkpoints / "old.webp").exists(), "the old slot must not be left behind"
    # A rename INTO a sub-folder keeps the slots too (the move half of the same
    # call, which is how the editor's "move to another type" reaches here).
    utils.rename_model(str(checkpoints / "new.safetensors"), str(checkpoints / "sub" / "moved.safetensors"))
    moved = checkpoints / "sub"
    assert utils.get_model_all_previews(str(moved / "moved.safetensors")) == [
        "moved.webp",
        "moved.preview.png",
        "moved.preview2.mp4",
    ]


def test_avatar_proxy_allowlist_needs_a_dot_boundary():
    """`_is_allowed_avatar_host` matches an EXACT host or a true subdomain.

    The function's own docstring records why: a plain `endswith` suffix test also
    matched look-alike domains (`evil-civitai.com`), "turning the proxy into a
    limited SSRF relay". Measured: the whole function had no test at all, so
    `host.endswith("." + domain)` -> `host.endswith(domain)` — exactly the
    defect the docstring says was fixed — survived the entire suite.

    This is the gate in front of `http_client.fetch_bytes_capped`, i.e. the only
    thing standing between a request parameter and an outbound fetch, so the
    look-alike class is pinned for every allowed domain, together with the
    legitimate subdomains that must keep working.
    """
    search = import_ext("search")
    for domain in search._AVATAR_PROXY_HOSTS:
        assert search._is_allowed_avatar_host(domain), f"{domain} itself is allowed"
        assert search._is_allowed_avatar_host(f"resources.{domain}"), f"a subdomain of {domain} is allowed"
        assert search._is_allowed_avatar_host(f"a.b.{domain}"), "any depth of subdomain is allowed"
        look_alike = f"evil-{domain}"
        assert not search._is_allowed_avatar_host(look_alike), f"{look_alike} is NOT {domain}"
        assert not search._is_allowed_avatar_host(f"{domain}.example.org"), "a suffix of the host is not a subdomain"
    assert not search._is_allowed_avatar_host("")
    assert not search._is_allowed_avatar_host("modelscope.ai.evil.test")


def test_avatar_owner_cache_is_bounded():
    """`_cache_avatar` evicts the oldest owner entry past `_AVATAR_CACHE_LIMIT`.

    The table is module state nothing else inspects and the limit sits far above
    any test's entry count, so deleting the eviction loop survived every test —
    the same blind spot `test_forget_task_bounds_the_bookkeeping_table` closes
    for upload tasks.
    """
    search = import_ext("search")
    table = search._AVATAR_CACHE
    limit = search._AVATAR_CACHE_LIMIT
    saved = dict(table)
    table.clear()
    try:
        for i in range(limit + 5):
            search._cache_avatar(f"k{i}", "v")
        assert len(table) <= limit, f"the owner cache must stay bounded: {len(table)} > {limit}"
        assert "k0" not in table, "the oldest entry is evicted first"
        assert f"k{limit - 1}" in table
        assert table[f"k{limit + 4}"] == "v", "the newest entry is the one that triggered the eviction"
    finally:
        table.clear()
        table.update(saved)


@pytest.mark.asyncio
async def test_avatar_proxy_cache_is_bounded_and_refuses_foreign_urls(prompt_server, monkeypatch):
    """The route-level avatar cache evicts past `_AVATAR_PROXY_LIMIT`, and the
    host allowlist is enforced on the way in.

    Measured: dropping the eviction loop in `avatar_proxy` survived the whole
    suite (nothing else observes the table, and the limit is far above any test's
    entry count). This half matters more than the owner cache because every entry
    holds up to `_AVATAR_PROXY_MAX_BYTES` of body — an unbounded table here is
    unbounded memory keyed by a request query parameter.

    The route also gets its first allowlist test: a non-https URL and a
    look-alike host must both answer 404 without ever reaching the fetcher.
    """
    search = import_ext("search")
    search._AVATAR_PROXY_CACHE.clear()
    limit = search._AVATAR_PROXY_LIMIT
    fetched: list[str] = []

    async def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return b"\x89PNG\r\n\x1a\n" + url.encode()

    monkeypatch.setattr(search, "_fetch_avatar_bytes", fake_fetch)
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/avatar")]

    for i in range(limit + 3):
        request = FakeRequest()
        request.query = {"url": f"https://resources.modelscope.ai/a/{i}.png"}
        response = await handler(request)
        assert response.status == 200, i
    assert len(search._AVATAR_PROXY_CACHE) <= limit, (
        f"the proxy cache must stay bounded: {len(search._AVATAR_PROXY_CACHE)} > {limit}"
    )
    assert "https://resources.modelscope.ai/a/0.png" not in search._AVATAR_PROXY_CACHE, "oldest first"
    assert f"https://resources.modelscope.ai/a/{limit + 2}.png" in search._AVATAR_PROXY_CACHE

    # the ETag path: a revalidation answers 304 with no second fetch
    before = len(fetched)
    cached = search._AVATAR_PROXY_CACHE[f"https://resources.modelscope.ai/a/{limit + 2}.png"]
    revalidate = FakeRequest()
    revalidate.query = {"url": f"https://resources.modelscope.ai/a/{limit + 2}.png"}
    revalidate.headers = {"If-None-Match": cached[0]}
    assert (await handler(revalidate)).status == 304
    assert len(fetched) == before, "a cache hit must not re-fetch"

    # allowlist: never fetched, always refused with a 404. Called directly, the
    # handler RAISES the aiohttp exception (the framework is what would turn it
    # into a response), so that is what the pin asserts.
    search._AVATAR_PROXY_CACHE.clear()
    for bad in (
        "http://resources.modelscope.ai/a.png",  # not https
        "https://evil-modelscope.ai/a.png",  # look-alike host
        "https://modelscope.ai.evil.test/a.png",  # suffix, not subdomain
        "ftp://modelscope.ai/a.png",
        "",
    ):
        request = FakeRequest()
        request.query = {"url": bad}
        with pytest.raises(web.HTTPNotFound):
            await handler(request)
    assert len(fetched) == before, "a refused url must never reach the fetcher"


@pytest.mark.asyncio
async def test_get_session_rebuilds_the_session_when_the_loop_changed():
    """The shared session belongs to the loop that created it.

    `get_session()` compares `_session_loop is loop` and, on a mismatch, closes
    the stale session and builds a fresh one. Measured: deleting that comparison
    survived the whole suite, because the autouse `_close_shared_session` fixture
    already closes the session after every test — so the branch is exercised by
    NOTHING while the docstring names tests as one of its two real triggers.

    Reusing a session across loops is not benign: every later request dies with
    "Event loop is closed" instead of transparently rebuilding, i.e. every hub
    route of the extension fails at once. The pin drives the branch directly by
    re-pointing `_session_loop` at another live loop.
    """
    http_client = import_ext("http_client")
    loop = asyncio.get_running_loop()
    first = await http_client.get_session()
    assert http_client._session_loop is loop  # type: ignore[attr-defined]

    other = asyncio.new_event_loop()
    try:
        http_client._session_loop = other  # type: ignore[attr-defined]
        second = await http_client.get_session()
        assert second is not first, "a session bound to another loop must never be handed out"
        assert first.closed, "the stale session is closed, not leaked"
        assert http_client._session_loop is loop  # type: ignore[attr-defined]
        # and the fresh session still works on the running loop
        assert second is await http_client.get_session()
    finally:
        await http_client.close_session()
        other.close()


# ---------------------------------------------------------------------------
# the avatar proxy's two remaining halves
#
# Measured 2026-12-15: `avatar_proxy_url` had no test at all, and two of the
# six branches of `_sniff_image_content_type` (WebP and SVG) survived the whole
# suite — the route test always feeds a PNG body back from its injected fetcher.
# ---------------------------------------------------------------------------
def test_sniff_image_content_type_recognises_every_documented_magic():
    """The proxy's WHOLE reason to exist is the content type.

    `py/search.py`'s module comment records it: ModelScope's CDN serves avatar
    objects as `application/octet-stream`, "which browsers may refuse to paint
    inside `<img>`", so the extension re-serves them with a sniffed type. The
    route test injects a fetcher that always returns a PNG body, so the JPEG,
    WebP and SVG branches were never exercised — measured: deleting the WebP
    branch and the SVG branch each survived all 730 tests, and either one
    silently returns `application/octet-stream` for those avatars, i.e. the
    exact failure the proxy was built to remove.

    Mirrors `test_sniff_kind_recognises_every_documented_magic` (the preview
    pipeline's sibling sniffer) so both tables are pinned the same way.
    """
    search = import_ext("search")
    sniff = search._sniff_image_content_type

    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 24
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    gif87 = b"GIF87a" + b"\x00" * 16
    gif89 = b"GIF89a" + b"\x00" * 16
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
    bmp = b"BM" + b"\x00" * 16
    svg = b'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>'
    svg_bare = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"

    assert sniff(jpeg) == "image/jpeg"
    assert sniff(png) == "image/png"
    assert sniff(gif87) == "image/gif"
    assert sniff(gif89) == "image/gif"
    assert sniff(webp) == "image/webp"
    assert sniff(bmp) == "image/bmp"
    assert sniff(svg) == "image/svg+xml"
    assert sniff(svg_bare) == "image/svg+xml"
    # anything unrecognised stays octet-stream: the proxy must not claim a type
    # it cannot prove (a wrong type is what breaks the <img> in the first place)
    assert sniff(b"") == "application/octet-stream"
    assert sniff(b"not an image at all") == "application/octet-stream"
    assert sniff(b"RIFF\x00\x00\x00\x00AVI ") == "application/octet-stream"
    # a truncated RIFF must not be called WebP
    assert sniff(b"RIFF") == "application/octet-stream"

    # KNOWN LIMITATION, measured: the SVG probe only looks at the first 64
    # bytes, so an SVG whose XML prolog / comment pushes `<svg` past byte 64 is
    # reported as octet-stream. Recorded rather than "fixed" because widening
    # the window is a behaviour change on a path that has never been observed
    # (hub avatars are PNG/JPEG), and the failure mode is the pre-proxy one,
    # not a wrong type.
    late_svg = b"<!--" + b"x" * 80 + b"--><svg/>"
    assert sniff(late_svg) == "application/octet-stream"


def test_avatar_proxy_url_requires_https_and_wraps_the_url_safely():
    """The URL builder in front of the proxy — measured to have no test.

    `avatar_proxy_url` is what puts a hub avatar URL into the page, and it
    applies the same two gates the route does (https + the host allowlist). The
    route re-checks them, so dropping the builder's scheme gate does not open
    the SSRF relay — but it does emit a proxy URL that the route then answers
    with a 404, i.e. a permanently broken avatar for every http-only hub
    response. Both halves are pinned so the two gates cannot drift apart.

    The `quote(url, safe="")` encoding is pinned too: without it an avatar URL
    carrying `&` or `#` would inject extra query parameters into the proxy
    request (or truncate it at the fragment).
    """
    from urllib.parse import parse_qs, quote, urlparse

    search = import_ext("search")
    build = search.avatar_proxy_url

    # nothing to route
    assert build(None) is None
    assert build("") is None

    # the scheme gate: only https is proxied
    assert build("http://resources.modelscope.ai/a.png") is None
    assert build("ftp://modelscope.ai/a.png") is None
    assert build("resources.modelscope.ai/a.png") is None
    assert build("//resources.modelscope.ai/a.png") is None

    # the host gate: exact host or a true subdomain
    for domain in search._AVATAR_PROXY_HOSTS:
        got = build(f"https://{domain}/a.png")
        assert got is not None and got.startswith("/model-manager/avatar?url="), (domain, got)
        assert build(f"https://resources.{domain}/a.png") is not None, domain
    assert build("https://evil-modelscope.ai/a.png") is None
    assert build("https://modelscope.ai.evil.test/a.png") is None

    # a legitimate URL round-trips through the query parameter unchanged
    original = "https://resources.modelscope.ai/a.png"
    parsed = urlparse(build(original))
    assert parsed.path == "/model-manager/avatar"
    assert parse_qs(parsed.query)["url"] == [original]

    # and a URL with reserved characters stays ONE parameter
    tricky = "https://cdn.huggingface.co/a.png?x=1&y=2#frag"
    parsed = urlparse(build(tricky))
    assert parse_qs(parsed.query)["url"] == [tricky], parse_qs(parsed.query)
    assert build(tricky) == f"/model-manager/avatar?url={quote(tricky, safe='')}"


@pytest.mark.asyncio
async def test_decode_json_survives_invalid_utf8_the_way_requests_does(hub_factory):
    """`decode_json` decodes with `errors="replace"`, and that is the `requests`
    parity contract — measured to be unpinned.

    `py/http_client.py`'s module docstring promises parity with the `requests`
    call sites it replaced, and `requests` reads `.json()` through `.text`,
    which decodes with `errors="replace"`. Dropping the `"replace"` argument
    survived all 730 tests: a hub body carrying one invalid byte (a truncated
    multi-byte character in a model description — routine on a large
    CodeQL-scanned corpus of hub metadata) then raises `UnicodeDecodeError`,
    which `decode_json` turns into `HttpJsonError`, i.e. a hub lookup that used
    to succeed starts failing with "response body is not valid JSON".

    Asserted through `fetch_json` against the local mock hub, so the whole leg
    (read → status → charset → decode) is pinned, not just the helper.
    """
    # a RAW 0xFF byte: invalid UTF-8 (a str literal would encode to the valid
    # two-byte \xc3\xbf and prove nothing)
    body = b'{"name": "a truncated utf-8 byte: \xff end", "n": 1}'
    assert b"\xff" in body
    http_client = import_ext("http_client")
    hub = await hub_factory({"GET /bad-utf8": (200, body, {"Content-Type": "application/json"})})

    payload = await http_client.fetch_json(f"{hub.base}/bad-utf8")
    assert payload["n"] == 1
    assert "\ufffd" in payload["name"], "the invalid byte becomes U+FFFD, exactly like requests' .text"

    # a declared charset is honoured, and an unknown one degrades to UTF-8
    latin = '{"name": "caf\xe9"}'.encode("latin-1")
    hub2 = await hub_factory(
        {
            "GET /latin": (200, latin, {"Content-Type": "application/json; charset=latin-1"}),
            "GET /unknown": (200, latin, {"Content-Type": "application/json; charset=bogus-codec"}),
        }
    )
    assert (await http_client.fetch_json(f"{hub2.base}/latin"))["name"] == "caf\u00e9"
    assert (await http_client.fetch_json(f"{hub2.base}/unknown"))["name"] == "caf\ufffd", (
        "an unknown codec degrades to UTF-8 with replacement, not a LookupError"
    )

    # a body that is not JSON at all still raises the ValueError-shaped error
    hub3 = await hub_factory({"GET /nope": (200, b"<html>nope</html>", {"Content-Type": "text/html"})})
    with pytest.raises(http_client.HttpJsonError):
        await http_client.fetch_json(f"{hub3.base}/nope")


@pytest.mark.asyncio
async def test_fetch_avatar_bytes_passes_the_user_agent_and_the_cap(monkeypatch):
    """`_fetch_avatar_bytes` must put its OWN headers / cap / budget on the call.

    `test_every_fetcher_passes_its_params_and_headers_to_the_hub` pins that the
    four shared fetchers FORWARD their `headers` argument to aiohttp. This pins
    the other half of the junction: that the avatar call site actually PASSES
    them. Measured: `headers=_UA` -> `headers=None` survived the whole suite —
    the mock hub answers regardless of the User-Agent, so nothing observed the
    header. `test_every_hub_call_site_uses_its_documented_timeout_budget` pins
    the timeout of this very call site by AST, which is exactly why the header
    next to it needed its own pin: the hub CDNs are UA-sensitive, and a request
    without one is the classic 403 that shows up as a silently missing avatar.
    """
    search = import_ext("search")
    http_client = import_ext("http_client")
    seen: dict = {}

    async def recorder(url: str, **kwargs) -> bytes:
        seen["url"] = url
        seen.update(kwargs)
        return b"\x89PNG\r\n\x1a\n"

    monkeypatch.setattr(http_client, "fetch_bytes_capped", recorder)
    url = "https://resources.modelscope.ai/avatars/a.png"
    assert await search._fetch_avatar_bytes(url) == b"\x89PNG\r\n\x1a\n"
    assert seen["url"] == url
    assert seen["headers"] == search._UA, "the avatar CDN is UA-sensitive; the header must be sent"
    assert seen["max_bytes"] == search._AVATAR_PROXY_MAX_BYTES, "the 5 MiB cap is the cache's only bound"


@pytest.mark.asyncio
async def test_search_sweep_cancels_providers_that_exceeded_the_budget(prompt_server, monkeypatch):
    """The sweep's TIMEOUT branch cancels the providers it gave up on.

    `test_search_sweep_cancels_providers_when_the_client_goes_away` pins the
    `except BaseException` half. The `if pending:` half — the one that runs on an
    ordinary slow provider, i.e. the common case — had no pin: dropping the
    cancel plus the settle `gather` survived the suite, because the partial
    result the client sees is identical either way. What differs is what the
    server keeps: an orphaned coroutine holding an aiohttp connection for the
    rest of its own budget, with nobody left to read its result (and, in a test
    process, a task destroyed while still pending).
    """
    search = import_ext("search")
    monkeypatch.setattr(search, "SEARCH_TIMEOUT", (0.2, 0.2))
    monkeypatch.setattr(search, "SWEEP_MARGIN", 0.0)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def hangs(query, limit, cursor, sort):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return [], None

    async def fast(query, limit, cursor, sort):
        return [{"title": "ok"}], None

    monkeypatch.setattr(search, "_PROVIDERS", {"civitai": fast, "hf": hangs})
    search.SearchRoutes().add_routes(prompt_server.routes)
    handler = prompt_server.routes.handlers[("GET", "/model-manager/search")]

    request = FakeRequest()
    request.query = {"query": "sd"}
    body = json_body(await handler(request))

    assert started.is_set(), "the slow provider never even started — the fixture is broken"
    assert body["data"]["civitai"]["items"] == [{"title": "ok"}], "the fast provider's partial result survives"
    assert body["data"]["hf"] == {"items": [], "error": "search timed out", "nextCursor": None}
    # the handler returns only after the settle gather, so the cancellation has
    # already been delivered — no fixed sleep, no flake
    assert cancelled.is_set(), "a provider the sweep gave up on was left running"
