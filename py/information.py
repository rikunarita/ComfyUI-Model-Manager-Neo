import asyncio
import hashlib
import math
import os
import re
from abc import ABC, abstractmethod
from io import BytesIO
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlparse

import folder_paths
import markdownify
import yaml
from aiohttp import web
from PIL import Image

from . import auth, config, hf_endpoint, http_client, readme, utils

# aiohttp migration: the hub base URLs are module constants so the mock tests
# can point them at a local server (no live API dependency).
HF_API_BASE = "https://huggingface.co/api"
# Web root for resolve/raw URLs (README, download links, previews) - a module
# constant so the mock tests can point the searcher at a local hub.
HF_WEB_BASE = "https://huggingface.co"

# ---------------------------------------------------------------------------
# Browser-cacheable SVG artwork.
#
# The glass folder icons and the NO-PREVIEW artwork used to be inlined into the
# bundle as data: URIs, so every folder card carried its own ~10-25 KB copy in
# the DOM and the browser could never cache any of it. They are now served over
# HTTP with an ETag and a day-long max-age: one decode per session, shared by
# every card, revalidated (304) afterwards.
# ---------------------------------------------------------------------------
SVG_CACHE_CONTROL = "public, max-age=86400, must-revalidate"

_SVG_ASSETS = {
    # Usage-named artwork: the card icon and the tiny breadcrumb glyph.
    "folder-card": ("assets", "Folder-Icons", "folder-card.svg"),
    "folder-glyph": ("assets", "Folder-Icons", "folder-glyph.svg"),
    # The old SMIL opening/closing morphs were retired together with their
    # animated SVGs; a sparkle hover variant came and went the same day
    # (real-device QA found it cheapened the UI), so hover is float-only.
    "no-preview": ("assets", "NOPREVIEW-Icon", "NO-PREVIEW.svg"),
    "zipnn-button": ("assets", "ZipNN-icon", "ZipNN-Button_Icon.svg"),
    # Model-hub logos, worn as the background of the "open model page" button.
    "civitai-icon": ("assets", "AIModelHub-Logos", "civitai-icon.svg"),
    "hf-icon": ("assets", "AIModelHub-Logos", "hf-icon.svg"),
    "modelscope-icon": ("assets", "AIModelHub-Logos", "modelscope-icon.svg"),
}
_SVG_CACHE: dict[str, tuple[int, str, bytes]] = {}


def _svg_payload(name: str) -> tuple[str, bytes]:
    # Keyed by mtime as well: a `git pull` that replaces the artwork must be
    # served on the next request even without a ComfyUI restart (a stale
    # in-process cache used to keep serving the old SVG - and its old
    # transparent-margin viewBox - forever).
    path = utils.join_path(config.extension_uri, *_SVG_ASSETS[name])
    mtime = os.stat(path).st_mtime_ns
    hit = _SVG_CACHE.get(name)
    if hit is not None and hit[0] == mtime:
        return hit[1], hit[2]
    with open(path, "rb") as f:
        body = f.read()
    etag = f'"svg-{hashlib.sha256(body).hexdigest()[:16]}"'
    _SVG_CACHE[name] = (mtime, etag, body)
    return etag, body


def _not_modified(request, etag: str) -> bool:
    header = request.headers.get("If-None-Match", "")
    return header == etag or etag in [h.strip() for h in header.split(",")]


def svg_response(request, name: str) -> web.Response:
    etag, body = _svg_payload(name)
    headers = {"ETag": etag, "Cache-Control": SVG_CACHE_CONTROL}
    if _not_modified(request, etag):
        return web.Response(status=304, headers=headers)
    return web.Response(body=body, content_type="image/svg+xml", headers=headers)


# ---------------------------------------------------------------------------
# Encoded-preview cache.
#
# The preview route re-decoded and re-encoded every image (every frame of an
# animated one) on *each* request, so refreshing a 1000-model grid re-ran PIL a
# thousand times. The WebP bytes are now memoised against (mtime_ns, size) and
# answered with an ETag, so a warm grid costs a dict hit plus a 304.
# ---------------------------------------------------------------------------
# `no-cache` (revalidate every use against the ETag): a primary-preview swap
# rewrites the bytes behind UNCHANGED preview URLs, so a fresh-looking
# max-age cache kept showing the old image ("the switch reverted") until it
# expired. 304s keep the revalidation cheap (server-side encode is memoised).
PREVIEW_CACHE_CONTROL = "private, no-cache"
_PREVIEW_ENCODE_CACHE: dict[str, tuple[int, int, bytes]] = {}
_PREVIEW_ENCODE_LIMIT = 64


# Civitai is mirrored at `civitai.red`: the REST API and the download
# endpoints answer identically (both hosts were queried and compared), so
# URLs from either front door resolve through the same searcher and both
# wear the Civitai identity (logo, API key, safety net) everywhere.
CIVITAI_HOSTS = ("civitai.com", "civitai.red")


def civitai_api_base(host: str) -> str:
    """The Civitai API base of the host a model URL arrived on.

    A function (not an f-string at the call site) for two reasons: the mirror
    hosts must reach THEIR OWN API rather than the canonical one, and the aiohttp migration
    mock tests point it at a local server without touching the URL parsing.
    """
    return f"https://{host}/api/v1"


class ModelSearcher(ABC):
    """
    Abstract class for model searcher.

    aiohttp migration: the lookup is a coroutine. The HTTP round trips run on
    the server's event loop through the shared aiohttp session; a searcher whose
    backend is a blocking SDK (ModelScope) moves that call into an executor
    itself, so the route never pins an io worker for a network wait.
    """

    @abstractmethod
    async def search_by_url(self, url: str) -> list[dict]:
        pass


class UnknownWebsiteSearcher(ModelSearcher):
    async def search_by_url(self, url: str):
        raise RuntimeError(
            "Unknown Website, please input a URL from huggingface.co (or hf-mirror.com), civitai.com or modelscope.ai."
        )


class CivitaiModelSearcher(ModelSearcher):
    async def search_by_url(self, url: str):
        parsed_url = urlparse(url)

        # The host the URL arrived on must be used for the API round trip
        # and echoed into the stored model page, otherwise looking up a
        # mirror URL hit the canonical API and silently re-pointed the model
        # at civitai.com.
        host = parsed_url.hostname if parsed_url.hostname in CIVITAI_HOSTS else CIVITAI_HOSTS[0]

        pathname = parsed_url.path
        match = re.match(r"^/models/(\d*)", pathname)
        model_id = match.group(1) if match else None

        query_params = parse_qs(parsed_url.query)
        version_id = query_params.get("modelVersionId", [None])[0]

        if not model_id:
            return []

        headers = auth.get_civitai_headers()
        # Timeouts everywhere: a hung API must not pin the dialog spinner
        # forever. (connect, read-between-bytes) - the same pair the replaced
        # `requests.get(timeout=(10, 60))` used, and the same raise_for_status
        # wording for a non-2xx (http_client.HttpStatusError).
        res_data: dict = await http_client.fetch_json(
            f"{civitai_api_base(host)}/models/{model_id}",
            headers=headers,
            timeout=http_client.HUB_TIMEOUT,
        )

        model_versions: list[dict] = res_data["modelVersions"]
        if version_id:
            model_versions = utils.filter_with(model_versions, {"id": int(version_id)})

        models: list[dict] = []

        for version in model_versions:
            version_files: list[dict] = version.get("files", [])
            model_files = utils.filter_with(version_files, {"type": "Model"})
            # issue: https://github.com/hayden-cn/ComfyUI-Model-Manager/issues/188
            # Some Embeddings do not have Model file, but Negative
            # Make sure there are at least downloadable files
            model_files = version_files if len(model_files) == 0 else model_files

            shortname = version.get("name", None) if len(model_files) > 0 else None

            for file in model_files:
                name = file.get("name", None) or ""
                extension = os.path.splitext(name)[1]
                basename = os.path.splitext(name)[0]

                metadata_info = {
                    "website": "Civitai",
                    "modelPage": f"https://{host}/models/{model_id}?modelVersionId={version.get('id')}",
                    "author": res_data.get("creator", {}).get("username", None),
                    "baseModel": version.get("baseModel"),
                    "hashes": file.get("hashes"),
                    "metadata": file.get("metadata"),
                    # BUG FIX: `version["images"]` raised KeyError for Civitai
                    # versions without an image list, failing the whole search.
                    "preview": [i["url"] for i in version.get("images", [])],
                }

                description_parts: list[str] = []
                description_parts.append("---")
                description_parts.append(yaml.dump(metadata_info).strip())
                description_parts.append("---")
                description_parts.append("")
                description_parts.append("# Trigger Words")
                description_parts.append("")
                description_parts.append(", ".join(version.get("trainedWords", ["No trigger words"])))
                description_parts.append("")
                description_parts.append("# About this version")
                description_parts.append("")
                # BUG FIX: `.get(key, default)` still returns None when the
                # API sends an explicit JSON null; markdownify(None) raised a
                # TypeError and aborted the entire lookup.
                version_description = version.get("description") or "<p>No description about this version</p>"
                description_parts.append(markdownify.markdownify(version_description).strip())
                description_parts.append("")
                description_parts.append(f"# {res_data.get('name')}")
                description_parts.append("")
                model_description = res_data.get("description") or "<p>No description about this model</p>"
                description_parts.append(markdownify.markdownify(model_description).strip())
                description_parts.append("")

                model = {
                    "id": version.get("id"),
                    "shortname": shortname or basename,
                    "basename": basename,
                    "extension": extension,
                    "preview": metadata_info.get("preview"),
                    "sizeBytes": file.get("sizeKB", 0) * 1024,
                    "type": self._resolve_model_type(res_data.get("type", "")),
                    "pathIndex": 0,
                    "subFolder": "",
                    "description": "\n".join(description_parts),
                    "metadata": file.get("metadata"),
                    "downloadPlatform": "civitai",
                    "downloadUrl": file.get("downloadUrl"),
                    "hashes": file.get("hashes"),
                    "files": version_files if len(version_files) > 1 else None,
                }
                models.append(model)

        return models

    # BUG FIX: `_resolve_model_type` was dropped in the fork and the Civitai
    # model type hardcoded to "". The Create Download Task dialog then had no
    # type to pre-select, so every Civitai download had to be typed by hand
    # (and was rejected with "Please select model type first" otherwise).
    # Restored from upstream, with one hardening step: the resolved type is
    # only used when ComfyUI actually has a matching model folder, so Civitai
    # categories with no local counterpart ("Wildcards", "Poses", ...) degrade
    # to "" exactly as before instead of producing an unusable type.
    CIVITAI_TYPE_MAP: ClassVar[dict[str, str]] = {
        "TextualInversion": "embeddings",
        "LoCon": "loras",
        "DoRA": "loras",
        "Controlnet": "controlnet",
        "Upscaler": "upscale_models",
        "VAE": "vae",
        "unknown": "",
    }

    def _resolve_model_type(self, model_type: str) -> str:
        if not model_type:
            return ""
        resolved = self.CIVITAI_TYPE_MAP.get(model_type, f"{model_type.lower()}s")
        if not resolved:
            return ""
        return resolved if resolved in utils.resolve_model_base_paths() else ""


class HuggingfaceModelSearcher(ModelSearcher):
    async def search_by_url(self, url: str):
        parsed_url = urlparse(url)

        pathname = parsed_url.path
        path_parts = [p for p in pathname.strip("/").split("/") if p]

        if len(path_parts) < 2:
            raise RuntimeError(f"Invalid Hugging Face URL: {url}")

        space = path_parts[0]
        name = path_parts[1]
        model_id = f"{space}/{name}"

        # Extract revision and rest_pathname from tree/blob paths. A plain
        # repository page has no explicit revision: it is resolved to the
        # hub's CURRENT default-branch commit below, so "re-download latest"
        # pins the exact revision instead of assuming the branch is `main`.
        revision = ""
        rest_pathname = ""
        if len(path_parts) >= 4 and path_parts[2] in ("tree", "blob"):
            revision = path_parts[3]
            rest_pathname = "/".join(path_parts[4:])

        # Endpoint selection: official hub or the configured mirror (the
        # mirror serves the same API/resolve shapes under its own origin).
        api_base = hf_endpoint.hf_api_base(HF_API_BASE)
        web_base = hf_endpoint.hf_web_base(HF_WEB_BASE)

        headers = auth.get_hf_headers()

        # Fetch model info from HF API (aiohttp migration: shared aiohttp session, no executor)
        res_data: dict = await http_client.fetch_json(
            f"{api_base}/models/{model_id}",
            headers=headers,
            timeout=http_client.HUB_TIMEOUT,
        )

        if not revision:
            revision = str(res_data.get("sha") or "main")

        # The repo README is the model card: fetch it up front so every file
        # entry of this repository carries it in the notes (the Description tab).
        readme_base = f"{web_base}/{model_id}/resolve/{revision}/"
        readme_text = await readme.fetch_hub_readme(f"{readme_base}README.md", headers=headers)
        readme_body: str | None = None
        readme_card: dict = {}
        if readme_text:
            readme_card, readme_body = readme.process_readme(readme_text, readme_base)

        # Fetch file tree to get actual file sizes
        file_sizes = {}
        try:
            # BUG FIX: without `recursive=true` the tree API only returns the
            # repository root, so files inside sub-directories never got a
            # size (shown as 0 B until the download corrected it).
            tree_url = f"{api_base}/models/{model_id}/tree/{revision}?recursive=true"
            status, tree_data = await http_client.fetch_status_json(
                tree_url, headers=headers, timeout=http_client.HUB_TIMEOUT
            )
            if status == 200:
                file_sizes = self._build_file_sizes(tree_data)
        except Exception as e:
            utils.print_warning(f"Failed to fetch file tree for size info: {e}")

        sibling_files: list[str] = [x.get("rfilename") or "" for x in res_data.get("siblings", [])]

        model_files = utils.filter_with(
            utils.filter_with(sibling_files, self._match_model_files()),
            self._match_tree_files(rest_pathname),
        )

        image_files = utils.filter_with(
            utils.filter_with(sibling_files, self._match_image_files()),
            self._match_tree_files(rest_pathname),
        )
        image_files = [f"{web_base}/{model_id}/resolve/{revision}/{filename}" for filename in image_files]

        models: list[dict] = []

        for filename in model_files:
            fullname = os.path.basename(filename)
            extension = os.path.splitext(fullname)[1]
            basename = os.path.splitext(fullname)[0]
            size_bytes = file_sizes.get(filename, 0)

            metadata_info = {
                "website": "Hugging Face",
                "modelPage": f"{web_base}/{model_id}",
                "author": res_data.get("author"),
                "preview": image_files,
            }
            if readme_card:
                metadata_info = readme.merge_card_metadata(metadata_info, readme_card)

            description_parts: list[str] = []
            description_parts.append("---")
            description_parts.append(yaml.dump(metadata_info).strip())
            description_parts.append("---")
            description_parts.append("")
            description_parts.append("# Trigger Words")
            description_parts.append("")
            description_parts.append("No trigger words")
            description_parts.append("")
            description_parts.append("# About this version")
            description_parts.append("")
            description_parts.append("No description about this version")
            description_parts.append("")
            description_parts.append(f"# {res_data.get('name')}")
            description_parts.append("")
            description_parts.append(readme_body or "No description about this model")
            description_parts.append("")

            model = {
                "id": filename,
                "shortname": filename,
                "basename": basename,
                "extension": extension,
                "preview": image_files,
                "sizeBytes": size_bytes,
                "type": "",
                "pathIndex": 0,
                "subFolder": "",
                "description": "\n".join(description_parts),
                "metadata": {},
                "downloadPlatform": "huggingface",
                "downloadUrl": f"{web_base}/{model_id}/resolve/{revision}/{filename}?download=true",
                "revision": revision,
            }
            models.append(model)

        return models

    def _build_file_sizes(self, tree_data):
        """Recursively build a dict of {filepath: size} from HF tree API response."""
        sizes = {}
        if isinstance(tree_data, list):
            for item in tree_data:
                if item.get("type") == "file":
                    sizes[item.get("path", "")] = item.get("size", 0)
                elif item.get("type") == "directory":
                    children = item.get("children", [])
                    if children:
                        sizes.update(self._build_file_sizes(children))
        return sizes

    def _match_model_files(self):
        extension = [
            ".bin",
            ".ckpt",
            ".gguf",
            ".onnx",
            ".pt",
            ".pth",
            ".safetensors",
        ]

        def _filter_model_files(file: str):
            return any(file.endswith(ext) for ext in extension)

        return _filter_model_files

    def _match_image_files(self):
        extension = [
            ".png",
            ".webp",
            ".jpeg",
            ".jpg",
            ".jfif",
            ".gif",
            ".apng",
        ]

        def _filter_image_files(file: str):
            return any(file.endswith(ext) for ext in extension)

        return _filter_image_files

    def _match_tree_files(self, pathname: str):
        # BUG FIX: `rest_pathname` (built in search_by_url) already has the
        # leading `tree|blob/<revision>` segments stripped, so the previous
        # check that required the first segment to be "tree"/"blob" never
        # matched and the filter degenerated into a no-op returning every
        # model file of the repository. The remaining pathname IS the
        # sub-path: match the exact file (blob URL) or everything inside the
        # directory (tree URL).
        prefix = pathname.strip("/")

        def _filter_tree_files(file: str):
            if not prefix:
                return True
            return file == prefix or file.startswith(prefix + "/")

        return _filter_tree_files


# ModelScope international site (per project policy: always the .ai domain).
MODELSCOPE_INTL_ENDPOINT = "https://www.modelscope.ai"

_MODEL_FILE_EXTS = (".bin", ".ckpt", ".gguf", ".onnx", ".pt", ".pth", ".safetensors")


class ModelScopeModelSearcher(ModelSearcher):
    """Model listing of a ModelScope model repository (international site).

    Mirrors the Hugging Face searcher: one entry per model file of the repo,
    with the front-matter the Information tab and the duplicate warning read
    (`website: ModelScope`), plus the repo/file pair the downloader needs.
    """

    def _list_repo_files(self, repo_id: str, revision: str | None = None):
        """The blocking `modelscope_hub` call (aiohttp migration keeps SDK traffic in an
        executor; only Neo's own round trips moved to aiohttp)."""
        from modelscope_hub import HubApi

        token = auth.get_modelscope_token()
        api = HubApi(endpoint=MODELSCOPE_INTL_ENDPOINT, token=token)
        return api.list_repo_files(repo_id, "model", revision=revision)

    async def search_by_url(self, url: str):
        parsed_url = urlparse(url)
        parts = [p for p in parsed_url.path.strip("/").split("/") if p]
        if len(parts) < 3 or parts[0] != "models":
            return []
        owner, name = parts[1], parts[2]
        repo_id = f"{owner}/{name}"

        query = parse_qs(parsed_url.query)
        requested_revision = (query.get("revision", [None])[0] or "").strip()
        if requested_revision and not re.fullmatch(r"[0-9a-fA-F]{40}", requested_revision):
            raise RuntimeError("ModelScope revision must be a full 40-character commit hash")
        # `/models/owner/repo/files/<path>` selects one file; the plain model
        # page (with an optional ?revision=) keeps the historical repo listing.
        file_path = "/".join(parts[4:]) if len(parts) > 4 and parts[3] == "files" else None
        loop = asyncio.get_running_loop()
        files = await loop.run_in_executor(
            utils.io_executor(), self._list_repo_files, repo_id, requested_revision or None
        )
        if file_path:
            files = [fi for fi in files if fi.path == file_path]

        # The repo README is the model card: fetch it so every file entry of
        # this repository carries it in the notes (the Description tab).
        ms_headers = auth.get_modelscope_headers()
        readme_body: str | None = None
        readme_card: dict = {}
        revisions = (requested_revision,) if requested_revision else ("master", "main")
        for rev in revisions:
            readme_base = f"{MODELSCOPE_INTL_ENDPOINT}/models/{repo_id}/resolve/{rev}/"
            readme_text = await readme.fetch_hub_readme(f"{readme_base}README.md", headers=ms_headers)
            if readme_text:
                readme_card, readme_body = readme.process_readme(readme_text, readme_base)
                break

        model_page = f"{MODELSCOPE_INTL_ENDPOINT}/models/{repo_id}"
        models: list[dict] = []
        for fi in files:
            if fi.is_dir:
                continue
            ext = os.path.splitext(fi.path)[1]
            if ext not in _MODEL_FILE_EXTS:
                continue
            basename = os.path.splitext(os.path.basename(fi.path))[0]
            sha = fi.sha256 or (fi.lfs or {}).get("sha256")
            hashes = {"SHA256": sha} if sha else None

            metadata_info: dict = {
                "website": "ModelScope",
                "modelPage": model_page,
                "author": owner,
            }
            if hashes:
                metadata_info["hashes"] = hashes
            if readme_card:
                metadata_info = readme.merge_card_metadata(metadata_info, readme_card)
            description_parts = [
                "---",
                yaml.dump(metadata_info).strip(),
                "---",
                "",
                f"# {name}",
                "",
                f"Model repository: {model_page}",
                "",
            ]
            if readme_body:
                description_parts.append(readme_body)
                description_parts.append("")

            models.append(
                {
                    "id": fi.path,
                    "shortname": name,
                    "basename": basename,
                    "extension": ext,
                    "preview": [],
                    "sizeBytes": fi.size or 0,
                    "type": "",
                    "pathIndex": 0,
                    "subFolder": "",
                    "description": "\n".join(description_parts),
                    "metadata": {},
                    "downloadPlatform": "modelscope",
                    "downloadUrl": None,
                    "hashes": hashes,
                    "files": None,
                    "msRepoId": repo_id,
                    "msFilePath": fi.path,
                    "revision": requested_revision or None,
                }
            )
        return models


class Information:
    def add_routes(self, routes):

        @routes.get("/model-manager/model-info")
        async def fetch_model_info(request):
            """
            Fetch model information from network with model page.
            """
            try:
                model_page = request.query.get("model-page", None)
                # BUG FIX (historical): `search_by_url` performed one or more
                # blocking `requests.get` round trips (Civitai model + version
                # data, or the Hugging Face model info AND recursive file tree)
                # and running them inline froze ComfyUI's event loop, so they
                # were moved to an io-executor worker. aiohttp migration makes
                # the round trips async on the loop instead - which is strictly
                # better than either predecessor: no freeze AND no worker pinned
                # for the duration of the lookup. The ModelScope SDK call is the
                # one blocking part left, and it runs in an executor inside its
                # searcher.
                result = await self.fetch_model_info(model_page)
                return web.json_response({"success": True, "data": result})
            except Exception as e:
                error_msg = f"Fetch model info failed: {e!s}"
                utils.print_error(error_msg)
                return web.json_response({"success": False, "error": error_msg})

        @routes.get("/model-manager/no-preview.svg")
        async def read_no_preview(request):
            """
            The default preview artwork (glass NO-PREVIEW.svg), served
            verbatim. Models without a preview reference this URL directly
            from the model list; it is a default, not a fallback. Cached by the
            browser like the rest of the artwork.
            """
            return svg_response(request, "no-preview")

        @routes.get("/model-manager/assets/{name}.svg")
        async def read_asset_svg(request):
            """Glass artwork (folder icons, glyphs) with browser caching."""
            name = request.match_info["name"]
            if name not in _SVG_ASSETS:
                raise web.HTTPNotFound()
            return svg_response(request, name)

        @routes.get("/model-manager/preview/{type}/{index}/{filename:.*}")
        async def read_model_preview(request):
            """
            Get the file stream of the specified preview.

            Only real preview files are served: models without a preview
            already carry the default `/model-manager/no-preview.svg` URL in
            the model list, so this route has no fallback chain any more and
            answers 404 for anything that does not exist.

            :param type: The type of the model. eg.checkpoints, loras, vae, etc.
            :param index: The index of the model folders.
            :param filename: The filename of the preview.
            """
            model_type = request.match_info.get("type", None)
            index = int(request.match_info.get("index", None))
            filename = request.match_info.get("filename", None)

            # `filename` is always a concrete preview file name produced by
            # `scan_models` (e.g. `model.webp`, `sub/model.preview2.png`), so
            # the route serves exactly that file - there is no re-resolution to
            # a "primary" preview and therefore no fallback chain. BUG FIX: the
            # old code ran `get_model_preview_name()` on the requested path,
            # which re-resolved to the highest-priority sibling and (a) collapsed
            # a gallery onto its first frame whenever a model carried two base
            # previews of different extensions, and (b) only stayed inside the
            # model folder by accident. The explicit realpath guard below makes
            # the containment deliberate.
            try:
                folders = folder_paths.get_folder_paths(model_type)
                base_path = folders[index]
                abs_path = utils.join_path(base_path, filename)
                real_base = os.path.realpath(base_path)
                real_abs = os.path.realpath(abs_path)
                if not (real_abs == real_base or real_abs.startswith(real_base + os.sep)):
                    raise web.HTTPNotFound()
            except web.HTTPNotFound:
                raise
            except Exception as exc:
                raise web.HTTPNotFound() from exc

            if not os.path.isfile(abs_path):
                raise web.HTTPNotFound()

            stat = os.stat(abs_path)
            etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
            cache_headers = {"ETag": etag, "Cache-Control": PREVIEW_CACHE_CONTROL}
            if _not_modified(request, etag):
                return web.Response(status=304, headers=cache_headers)

            # Determine content type from the actual file
            content_type = utils.resolve_file_content_type(abs_path)

            if content_type == "video":
                # Serve video files directly
                return web.FileResponse(abs_path, headers=cache_headers)
            # Serve image files (WebP or fallback images). The encode is
            # CPU-bound, so it lives on the cpu pool
            # and is memoised against (mtime, size).
            loop = asyncio.get_running_loop()
            encoded = await loop.run_in_executor(utils.cpu_executor(), self.get_image_preview_data, abs_path)
            return web.Response(
                body=encoded.getvalue(),
                content_type="image/webp",
                headers=cache_headers,
            )

        @routes.get("/model-manager/preview/download/{filename}")
        async def read_download_preview(request):
            """Preview of a download task; 404 when the task has none (the
            client then shows the default NO-PREVIEW.svg URL instead)."""
            filename = request.match_info.get("filename", None)

            # `{filename}` is a single URL segment, but percent-encoding lets
            # a client smuggle separators through the router; the value is
            # joined onto the downloads directory, so anything but a
            # separator-free base name would escape it. Legitimate names are
            # `<task id>.<preview ext>` produced by the task system itself.
            if not filename or filename != os.path.basename(filename):
                raise web.HTTPNotFound()

            download_path = utils.get_download_path()
            preview_path = utils.join_path(download_path, filename)

            if not os.path.isfile(preview_path):
                raise web.HTTPNotFound()

            return web.FileResponse(preview_path)

    def get_image_preview_data(self, filename: str):
        """WebP bytes for a preview, memoised against (mtime_ns, size)."""
        from io import BytesIO as _BytesIO

        stat = os.stat(filename)
        key = os.path.realpath(filename)
        hit = _PREVIEW_ENCODE_CACHE.get(key)
        if hit is not None and hit[0] == stat.st_mtime_ns and hit[1] == stat.st_size:
            return _BytesIO(hit[2])
        encoded = self._encode_preview(filename).getvalue()
        _PREVIEW_ENCODE_CACHE[key] = (stat.st_mtime_ns, stat.st_size, encoded)
        while len(_PREVIEW_ENCODE_CACHE) > _PREVIEW_ENCODE_LIMIT:
            _PREVIEW_ENCODE_CACHE.pop(next(iter(_PREVIEW_ENCODE_CACHE)))
        return _BytesIO(encoded)

    def _encode_preview(self, filename: str):
        with Image.open(filename) as img:
            max_size = 1024

            exif_data = img.info.get("exif")
            icc_profile = img.info.get("icc_profile")

            frame_count = int(getattr(img, "n_frames", 1))
            if getattr(img, "is_animated", False) and frame_count > 1:
                total_frames = frame_count
                step = max(1, math.ceil(total_frames / 30))

                frames, durations = [], []

                for frame_idx in range(0, total_frames, step):
                    img.seek(frame_idx)
                    frame = img.copy()
                    frame.thumbnail((max_size, max_size), Image.Resampling.NEAREST)

                    frames.append(frame)
                    durations.append(img.info.get("duration", 100) * step)

                save_args: dict[str, Any] = {
                    "format": "WEBP",
                    "save_all": True,
                    "append_images": frames[1:],
                    "duration": durations,
                    "loop": 0,
                    "quality": 80,
                    "method": 0,
                    "allow_mixed": False,
                }

                if exif_data:
                    save_args["exif"] = exif_data

                if icc_profile:
                    save_args["icc_profile"] = icc_profile

                img_byte_arr = BytesIO()
                frames[0].save(img_byte_arr, **save_args)
                img_byte_arr.seek(0)
                return img_byte_arr

            img.thumbnail((max_size, max_size), Image.Resampling.BICUBIC)

            img_byte_arr = BytesIO()
            save_args = {"format": "WEBP", "quality": 80}

            if exif_data:
                save_args["exif"] = exif_data
            if icc_profile:
                save_args["icc_profile"] = icc_profile

            img.save(img_byte_arr, **save_args)
            img_byte_arr.seek(0)
            return img_byte_arr

    async def fetch_model_info(self, model_page: str):
        if not model_page:
            return []

        model_searcher = self.get_model_searcher_by_url(model_page)
        return await model_searcher.search_by_url(model_page)

    def get_model_searcher_by_url(self, url: str) -> ModelSearcher:
        parsed_url = urlparse(url)
        host_name = parsed_url.hostname
        if host_name in CIVITAI_HOSTS:
            return CivitaiModelSearcher()
        if host_name in ("huggingface.co", "hf-mirror.com"):
            return HuggingfaceModelSearcher()
        if host_name in ("modelscope.ai", "modelscope.cn") or (host_name or "").endswith(".modelscope.ai"):
            return ModelScopeModelSearcher()
        return UnknownWebsiteSearcher()
