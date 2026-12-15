import asyncio
import functools
import json
import logging
import mimetypes
import os
import shutil
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import comfy.utils
import folder_paths
from aiohttp import web

from . import config, http_client

# Media file extensions
VIDEO_EXTENSIONS = [".mp4", ".webm", ".mov", ".avi", ".mkv", ".flv", ".wmv", ".m4v", ".ogv"]
IMAGE_EXTENSIONS = [".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp"]

# The default preview artwork: models without a preview point straight at
# this URL (there is no fallback chain any more - see py/information.py).
NO_PREVIEW_URL = "/model-manager/no-preview.svg"

# Sentinel returned by get_model_preview_name() when a model has no preview on
# disk. BUG FIX: the literal "no-preview.png" was repeated in four modules
# (utils, manager, information, upload) and on the client (hooks/model.ts,
# hooks/download.ts) even though that raster was deleted in the sixth pass -
# a typo in any one of them would have silently re-pointed models at a file
# that no longer exists. It is a value, not a path: nothing is ever read from
# it, callers swap it for NO_PREVIEW_URL.
NO_PREVIEW_SENTINEL = "no-preview.png"

# Preview extensions in priority order (videos first, then images)
PREVIEW_EXTENSIONS = [".webm", ".mp4", ".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp"]

# Content type mappings
VIDEO_CONTENT_TYPE_MAP = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-msvideo": ".avi",
    "video/x-matroska": ".mkv",
    "video/x-flv": ".flv",
    "video/x-ms-wmv": ".wmv",
    "video/ogg": ".ogv",
}

# Own extension -> content-type cache: ComfyUI v0.34.0 removed
# folder_paths.extension_mimetype_cache, and guessing a MIME type per call is
# wasteful on the preview routes.
_extension_mimetypes_cache: dict[str, str] = {}

# ---------------------------------------------------------------------------
# Dedicated executors.
#
# Everything blocking used to share asyncio's *default* executor, so a heavy
# library walk or a multi-gigabyte sha256 pass could starve an in-flight
# download of the very threads it reports progress from. Two pools now
# separate syscall-bound work from CPU-bound work; both are deliberately
# small - the point is isolation, not parallelism.
# ---------------------------------------------------------------------------
_IO_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mm-io")
_CPU_EXECUTOR = ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 2) // 2), thread_name_prefix="mm-cpu")


def io_executor() -> ThreadPoolExecutor:
    """Pool for blocking I/O: model walks, downloads, uploads, HF calls."""
    return _IO_EXECUTOR


def cpu_executor() -> ThreadPoolExecutor:
    """Pool for CPU-bound work: WebP encoding, sha256 passes."""
    return _CPU_EXECUTOR


def print_info(msg, *args, **kwargs):
    logging.info(f"[{config.extension_tag}] {msg}", *args, **kwargs)


def print_warning(msg, *args, **kwargs):
    logging.warning(f"[{config.extension_tag}][WARNING] {msg}", *args, **kwargs)


def print_error(msg, *args, **kwargs):
    logging.error(f"[{config.extension_tag}][ERROR] {msg}", *args, **kwargs)
    logging.debug(traceback.format_exc())


def print_debug(msg, *args, **kwargs):
    logging.debug(f"[{config.extension_tag}] {msg}", *args, **kwargs)


def deprecated(reason: str):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            print_warning(f"{func.__name__} is deprecated: {reason}")
            return func(*args, **kwargs)

        return wrapper

    return decorator


def _matches(predicate: dict):
    def _filter(obj: dict):
        return all(obj.get(key) == value for key, value in predicate.items())

    return _filter


def filter_with(list: list, predicate):
    if isinstance(predicate, dict):
        predicate = _matches(predicate)

    return [item for item in list if predicate(item)]


async def get_request_body(request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


def normalize_path(path: str):
    normpath = os.path.normpath(path)
    return normpath.replace(os.path.sep, "/")


def join_path(path: str, *paths: str) -> str:
    return normalize_path(os.path.join(path, *paths))


def get_current_version():
    try:
        import tomllib

        pyproject_path = join_path(config.extension_uri, "pyproject.toml")
        with open(pyproject_path, "rb") as f:
            data = tomllib.load(f)
        return data.get("project", {}).get("version", "0.0.0")
    except Exception:
        return "0.0.0"


def download_web_distribution(version: str):
    """
    Web distribution is now bundled directly in the repository's 'web/' folder.
    This function only verifies that the local web folder exists and contains JS files.
    The legacy GitHub Releases download logic has been removed.
    """
    web_path = join_path(config.extension_uri, "web")

    if not os.path.isdir(web_path):
        print_error(f"Web distribution folder not found at {web_path}. The Model Manager UI will not load.")
        return

    has_js = any(f.endswith(".js") for f in os.listdir(web_path))
    if not has_js:
        print_error(f"No .js files found in {web_path}. The Model Manager UI will not load.")
        return

    print_info(f"Web distribution loaded from local repository (version {version}).")


# The folder table is static for the life of the process,
# yet nearly every request rebuilt and re-normalised it. The raw structure is
# compared by reference-cheap tuple signature; only a real change re-runs the
# (string-allocating) normalisation.
_base_paths_signature: tuple | None = None
_base_paths_cache: dict[str, list[str]] = {}


def resolve_model_base_paths() -> dict[str, list[str]]:
    """
    Resolve model base paths.
    eg. { "checkpoints": ["path/to/checkpoints"] }
    """
    global _base_paths_signature, _base_paths_cache
    raw = folder_paths.folder_names_and_paths
    signature = (
        tuple(sorted(raw.keys())),
        tuple(tuple(raw[k][0]) for k in sorted(raw.keys())),
    )
    if signature == _base_paths_signature:
        return _base_paths_cache

    folder_keys = list(raw.keys())
    model_base_paths = {}
    folder_black_list = ["configs", "custom_nodes"]
    for folder in folder_keys:
        if folder in folder_black_list:
            continue
        paths = folder_paths.get_folder_paths(folder)
        model_base_paths[folder] = [normalize_path(f) for f in paths]
    _base_paths_signature = signature
    _base_paths_cache = model_base_paths
    return model_base_paths


def resolve_file_content_type(filename: str):
    extension = filename.split(".")[-1].lower()
    if extension not in _extension_mimetypes_cache:
        # NOTE: the `strict` keyword was deprecated in Python 3.11 and
        # REMOVED in 3.13 (TypeError). For every media/model extension this
        # project handles, strict and non-strict results are identical, so
        # dropping the argument is behaviour-preserving and 3.13-safe.
        mime_type, _ = mimetypes.guess_type(filename)
        if not mime_type:
            return None
        content_type = mime_type.split("/")[0]
        _extension_mimetypes_cache[extension] = content_type
    else:
        content_type = _extension_mimetypes_cache[extension]
    return content_type


def get_full_path(model_type: str, path_index: int, filename: str):
    """
    Get the absolute path in the model type through string concatenation.
    """
    folders = resolve_model_base_paths().get(model_type, [])
    if not path_index < len(folders):
        raise RuntimeError(f"PathIndex {path_index} is not in {model_type}")
    base_path = folders[path_index]
    full_path = join_path(base_path, filename)
    real_base = os.path.realpath(base_path)
    real_full = os.path.realpath(full_path)
    if not (real_full == real_base or real_full.startswith(real_base + os.sep)):
        raise RuntimeError("Path traversal detected: filename escapes model directory")
    return full_path


# ---------------------------------------------------------------------------
# ZipNN folder conventions (mirror py/compress.py).
#
# A folder whose name ends with `_DeltaZNN` is a ZipNN bundle: batch
# compression moves every compressed model of `<name>` into
# `<name>_DeltaZNN`, and delta compression stores `<ft>_delta_<base>.znn`
# files into `<base>_DeltaZNN`. Either way the folder may only hold
# ZipNN-compressed content (`*.znn.*` models and `*.znn` delta files).
# The legacy `_ZNN` suffix (bundles created by older versions) is still
# recognised as a bundle so those folders keep decompressing in place.
# Note `*_DeltaZNN` deliberately does NOT match the `_ZNN` suffix (the
# character before "ZNN" is a letter, not an underscore).
# ---------------------------------------------------------------------------
ZNN_FOLDER_SUFFIX = "_ZNN"
DELTA_FOLDER_SUFFIX = "_DeltaZNN"


def is_znn_folder_name(name: str) -> bool:
    """True for legacy `X_ZNN` bundle folders (NOT for `X_DeltaZNN`)."""
    return name.endswith(ZNN_FOLDER_SUFFIX)


def is_delta_folder_name(name: str) -> bool:
    """True for `X_DeltaZNN` bundle / delta folders."""
    return name.endswith(DELTA_FOLDER_SUFFIX)


def is_bundle_folder_name(name: str) -> bool:
    """True for any ZipNN bundle folder (`*_ZNN` legacy or `*_DeltaZNN`)."""
    return is_znn_folder_name(name) or is_delta_folder_name(name)


def enforce_znn_folder_rule(full_path: str) -> None:
    """Refuse to place a non-ZipNN *model* file inside a bundle folder.

    Bundle folders (`*_DeltaZNN`, legacy `*_ZNN`) may only hold ZipNN
    content: `*.znn.*` models and `*.znn` delta files. Sidecar files
    (previews, notes) stay allowed - they belong to the compressed model.
    Called by every code path that can put a new file into a model folder:
    local upload, download tasks and editor rename/move.
    """
    filename = os.path.basename(full_path)
    if ".znn." in filename or filename.endswith(".znn"):
        return  # ZipNN-compressed model / delta file: exactly what bundles hold
    extension = os.path.splitext(filename)[1]
    if extension not in folder_paths.supported_pt_extensions:
        return  # preview / notes / anything non-model
    parts = normalize_path(full_path).split("/")
    if any(is_bundle_folder_name(part) for part in parts[:-1]):
        raise RuntimeError(
            f"ZipNN folders (*{DELTA_FOLDER_SUFFIX}) accept ZipNN-compressed "
            f"models (*.znn.* / *.znn) only, cannot place: {filename}"
        )


def get_valid_full_path(model_type: str, path_index: int, filename: str):
    """
    Like get_full_path but it will check whether the file is valid.
    """
    full_path = get_full_path(model_type, path_index, filename)
    if os.path.isfile(full_path):
        return full_path
    if os.path.islink(full_path):
        raise RuntimeError(f"WARNING path {full_path} exists but doesn't link anywhere, skipping.")
    return None


def get_download_path():
    download_path = join_path(config.extension_uri, "downloads")
    if not os.path.exists(download_path):
        os.makedirs(download_path)
    return download_path


def get_index_cache_dir() -> str:
    """Directory of the persistent scan index (persistent index).

    Derived data under the extension dir (`.mm-cache`, gitignored), created on
    demand. The native scan stores its front-matter snapshot (bincode +
    blake3) here so the cache survives ComfyUI restarts — fixing the
    process-local limit of `manager._SITE_CACHE`. A missing or
    corrupt snapshot is never an error: the native index rebuilds it.
    """
    cache_dir = join_path(config.extension_uri, ".mm-cache")
    if not os.path.exists(cache_dir):
        os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def search_files(directory: str):
    entries = os.listdir(directory)
    return [f for f in entries if os.path.isfile(join_path(directory, f))]


def file_list_to_name_dict(files: list[str]):
    file_dict: dict[str, str] = {}
    for file in files:
        filename = os.path.splitext(file)[0]
        file_dict[filename] = file
    return file_dict


def _native_core():
    """The loaded ``mm_core`` for the header path, or None.

    Lazy import: ``py/native.py`` imports ``py/utils.py`` at module level, so a
    module-level ``from . import native`` here would be circular.
    """
    from . import native

    return native.core_if_enabled()


def get_model_metadata(filename: str):
    """The ``__metadata__`` block of a safetensors file ({} when absent).

    Native path (the scan/index work, 32 MiB header cap): ``mm_core.safetensors_header``
    parses the header with jiter (large-MoE header parsing — an 8 MB MoE header in tens of
    milliseconds, not the ~500 ms ``json.loads`` of the raw header) and drops
    the ``comfy.utils.safetensors_header`` dependency (resilient to ComfyUI API
    churn). The 32 MiB header cap unifies the header limit — the legacy 1 MiB guard
    silently emptied a large MoE ``__metadata__``.
    """
    if not filename.endswith(".safetensors"):
        return {}
    mm = _native_core()
    if mm is not None:
        try:
            header = json.loads(mm.safetensors_header(filename))
            meta = header.get("metadata")
            return meta if isinstance(meta, dict) else {}
        except Exception:
            return {}
    try:
        # 32 MiB header cap: 32 MiB (was 1 MiB, which silently emptied large MoE metadata).
        out = comfy.utils.safetensors_header(filename, max_size=1024 * 1024 * 32)
        if out is None:
            return {}
        dt = json.loads(out)
        if "__metadata__" not in dt:
            return {}
        return dt["__metadata__"]
    except Exception:
        return {}


def get_model_tensors(filename: str):
    """Exact tensor layout of a safetensors file: [{name, dtype, shape}].

    Parses the *full* safetensors JSON header (the structure the safetensors
    library writes), so the Information tab can render a faithful tensor
    table - name / dtype / shape - like Hugging Face's safetensors viewer.
    The `__metadata__` entry is skipped; it has its own section.

    Native path (the scan/index work, 32 MiB header cap): `mm_core.safetensors_header`
    parses with jiter (large-MoE header parsing) and returns the tensor list directly — the output
    shape is byte-identical to the legacy parse (golden-tested).
    """
    if not filename.endswith(".safetensors"):
        return []
    mm = _native_core()
    if mm is not None:
        try:
            header = json.loads(mm.safetensors_header(filename))
            tensors = header.get("tensors")
            return tensors if isinstance(tensors, list) else []
        except Exception:
            return []
    try:
        # MoE headers run into the megabytes; 32 MiB covers every real model.
        out = comfy.utils.safetensors_header(filename, max_size=1024 * 1024 * 32)
        if out is None:
            return []
        header = json.loads(out)
    except Exception:
        return []
    tensors = []
    for name, spec in header.items():
        if name == "__metadata__" or not isinstance(spec, dict):
            continue
        tensors.append(
            {
                "name": name,
                "dtype": spec.get("dtype", ""),
                "shape": spec.get("shape", []),
            }
        )
    return tensors


def _file_stamp(path: str) -> tuple[int, int] | None:
    """`(st_mtime_ns, st_size)` of `path`, or None when it cannot be stat'd.

    The cheap identity check behind [get_model_header]'s "did the file change
    while we were reading its header" guard (the same validity stamp the scan's
    front-matter cache uses).
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def get_model_header(filename: str) -> dict:
    """Everything the model-detail Information tab needs, in ONE place.

    ``{"metadata": {...}, "tensors": [...], "tensorTree": {...} | None}`` —
    the first two are exactly what [get_model_metadata] / [get_model_tensors]
    return (and are served by the same native header parse), the third is the tensor tree pre-grouped in Rust
    ("tensor-tree pre-grouping"): a ``{"v":1,"nodes":[…],"leaves":[…]}``
    document whose leaf indices address THIS response's ``tensors`` array.

    ``tensorTree`` is ``None`` whenever it cannot be produced (a legacy engine,
    a non-safetensors file, a header the tree parse rejects), and the frontend
    then folds the tree itself from ``tensors`` exactly as it did before the
    tensor-tree work — so this is a pure acceleration, never a behaviour change.
    """
    empty: dict = {"metadata": {}, "tensors": [], "tensorTree": None}
    if not filename.endswith(".safetensors"):
        return empty
    mm = _native_core()
    if mm is not None:
        try:
            # The tree's leaf indices address the `tensors` list, and the two
            # come from SEPARATE header parses: a file replaced in between (a
            # ZipNN compress renaming into place, an external download landing)
            # would pair a tree with the wrong tensor list. Stamping the file
            # around the pair detects that and drops the tree - the frontend
            # then folds it from `tensors`, which is always self-consistent.
            # (The frontend additionally rejects a payload whose leaf count does
            # not match the tensor count.)
            before = _file_stamp(filename)
            header = json.loads(mm.safetensors_header(filename))
            meta = header.get("metadata")
            tensors = header.get("tensors")
            tree = None
            try:
                parsed_tree = json.loads(mm.safetensors_tensor_tree(filename))
                if isinstance(parsed_tree, dict) and before is not None and before == _file_stamp(filename):
                    tree = parsed_tree
                elif isinstance(parsed_tree, dict):
                    print_warning("tensor tree dropped: the file changed while its header was read")
            except Exception as e:
                # The tree is an optimisation: the frontend folds it itself.
                print_warning(f"native tensor tree failed ({e}); the frontend will group")
        except Exception:
            return {"metadata": {}, "tensors": [], "tensorTree": None}
        return {
            "metadata": meta if isinstance(meta, dict) else {},
            "tensors": tensors if isinstance(tensors, list) else [],
            "tensorTree": tree,
        }
    # Legacy engine: no tree (the frontend's own grouping is the fallback).
    return {
        "metadata": get_model_metadata(filename),
        "tensors": get_model_tensors(filename),
        "tensorTree": None,
    }


# Preview file naming scheme (ordered by display priority):
#   1. `<basename>.<ext>`          the primary preview
#   2. `<basename>.preview.<ext>`  the second preview (historic name)
#   3. `<basename>.preview<N>.<ext>`  N = 2..19, further previews
# The whole scheme is resolved against a *set of directory names*, so a model
# list walk costs zero extra stat() calls and every preview
# of a model can be enumerated (feature: keep all previews).
_PREVIEW_SUFFIXES = ("", ".preview", *(f".preview{n}" for n in range(2, 20)))


def preview_candidates(basename: str) -> list[str]:
    """Every file name that could hold a preview of `basename`, in slot order.

    The slot suffix MUST be the outer loop: this order is the listing order
    (manager.scan_models) and it has to agree with the positional slot writes
    of save_model_previews()/write_resolved_previews() (item 0 -> `<base>.<ext>`,
    item 1 -> `<base>.preview.<ext>`, ...). The old extension-major order
    listed e.g. `m.preview2.mp4` BEFORE the primary `m.webp`, so any gallery
    holding a video kept re-sorting the primary away from slot 1 on every
    rescan - a saved primary swap never stuck for exactly those models.
    """
    return [f"{basename}{suffix}{ext}" for suffix in _PREVIEW_SUFFIXES for ext in PREVIEW_EXTENSIONS]


def get_dir_names(directory: str) -> set[str]:
    """One scandir() instead of N isfile() probes."""
    try:
        with os.scandir(directory) as it:
            return {entry.name for entry in it}
    except OSError:
        return set()


def previews_in_names(names: set[str], basename: str) -> list[str]:
    """The preview file names present in `names`, in display priority order."""
    return [c for c in preview_candidates(basename) if c in names]


def _get_preview_path(model_path: str, extension: str, suffix: str = "") -> str:
    """Generate preview file path with given extension and scheme suffix.

    `suffix` is one of `_PREVIEW_SUFFIXES`: "" for the primary preview,
    ".preview" for the second, ".preview<N>" for the rest.
    """
    basename = os.path.splitext(model_path)[0]
    return f"{basename}{suffix}{extension}"


def get_model_all_previews(model_path: str, names: set[str] | None = None) -> list[str]:
    """Get all preview files for a model (primary first, then extras)."""
    base_dirname = os.path.dirname(model_path)
    basename = os.path.splitext(os.path.basename(model_path))[0]
    if names is None:
        names = get_dir_names(base_dirname)
    return previews_in_names(names, basename)


def get_model_preview_name(model_path: str, names: set[str] | None = None) -> str:
    """Get the first available preview file, or NO_PREVIEW_SENTINEL if none."""
    all_previews = get_model_all_previews(model_path, names)
    return all_previews[0] if all_previews else NO_PREVIEW_SENTINEL


from io import BytesIO

from PIL import Image


def remove_model_preview(model_path: str):
    """Remove all preview files for a model"""
    base_dirname = os.path.dirname(model_path)

    previews = get_model_all_previews(model_path)
    for preview in previews:
        preview_path = join_path(base_dirname, preview)
        if os.path.exists(preview_path):
            os.remove(preview_path)


def _sniff_kind(head: bytes) -> str | None:
    """Magic-byte kind of preview content, when MIME labels cannot be trusted
    (multipart uploads and proxied responses routinely arrive as
    application/octet-stream or with an empty content-type)."""
    if head[:8] == b"\x89PNG\r\n\x1a\n" or head[:3] == b"\xff\xd8\xff":
        return "image"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[:2] == b"BM":
        return "image"
    if head[4:8] == b"ftyp" or head[:4] == b"\x1aE\xdf\xa3":
        return "video"
    return None


def _resolve_local_preview(url: str) -> str | None:
    """Absolute path of one of our own preview URLs (relative by design).

    Containment, not just shape: preview source strings are NOT trusted input
    (the download-completion path feeds them from HUB page data, the editor
    path from a POST body), and a `..` segment would otherwise read any file
    the ComfyUI process can see into the preview slot. Same realpath guard the
    `GET /model-manager/preview/...` route in py/information.py applies.
    """
    parts = [part for part in url.split("?")[0].split("/") if part]
    # ['model-manager', 'preview', <type>, <index>, <filename...>]
    if len(parts) < 5 or parts[0:2] != ["model-manager", "preview"]:
        return None
    try:
        folders = folder_paths.get_folder_paths(parts[2])
        base_path = folders[int(parts[3])]
        local = join_path(base_path, "/".join(parts[4:]))
        real_base = os.path.realpath(base_path)
        real_local = os.path.realpath(local)
        if not (real_local == real_base or real_local.startswith(real_base + os.sep)):
            return None
    except Exception:
        return None
    return local if os.path.isfile(local) else None


# the preview WebP: the preview WebP encoder settings — kept near PIL's
# `Image.save(..., "WEBP")` defaults (quality 80, method 4) so pre/post-preview WebP
# preview sizes land in the same band (the parity gate is "same dimensions,
# decodable, size within a tolerance", NOT byte-identity — the encoders differ).
_WEBP_QUALITY = 80.0
_WEBP_METHOD = 4

#: Display duration (ms) of an animation frame whose source duration is 0.
#:
#: A zero frame delay means "as fast as possible", NOT "one millisecond". The
#: WebP container spec leaves it to the implementation — "the interpretation of
#: the Frame Duration of 0 (and often <= 10) is defined by the implementation.
#: Many tools and browsers assign a minimum duration similar to GIF"
#: (doc/webp-container-spec.txt, 'ANMF' Chunk / Frame Duration) — and the
#: browser/GIF convention that convention names is 100 ms. Passing the 0
#: through instead lands on the encoder's own 1 ms floor
#: (`znn-codec/src/webp.rs`: `MIN_FRAME_DURATION_MS`, applied by
#: `frame_duration_ms`), i.e. a ~1000 fps runaway.
#:
#: Both animation legs share this ONE value: the PIL-walked leg (GIF / APNG)
#: already mapped a falsy duration to it, and the native leg (animated WebP)
#: now maps it too — see `_encode_preview_webp_native`.
_DEFAULT_FRAME_DURATION_MS = 100

# ---------------------------------------------------------------------------
# Animation budget for the frame-materialising legs of the preview encoder.
#
# The animated-WebP leg is bounded NATIVELY: znn-codec's webp module guards
# the per-frame canvas (webp.rs MAX_PIXELS) before allocating, and zenwebp's
# AnimationDecoder::decode_all enforces its default retained-memory budget
# (Limits::default().max_memory = 1 GiB) across the accumulated frames.
# The PIL-walked leg (animated GIF / APNG / other multi-frame inputs) had no
# equivalent: every frame is materialised as RGBA bytes in Python BEFORE any
# native guard runs, so a small, highly-compressed multi-frame source could
# expand into gigabytes and take the whole ComfyUI process down (a ~1600x
# amplification of the uncapped preview fetch — the pipeline's one unbounded
# memory point). These caps mirror the native ones so both animation legs
# share ONE budget policy; tests/test_webp.py pins the mirror mechanically.
# The policy is applied TWICE on the PIL leg: once up front from the header
# (canvas x frame count, so nothing is materialised at all for the common
# homogeneous case) and once per frame during the walk — a multi-frame source
# is not required to keep one canvas (a multi-page TIFF stores its own
# ImageWidth/ImageLength per IFD), so the header estimate alone under-counts
# every sibling larger than frame 0.
#
# The SINGLE-FRAME (still) leg is guarded by the same canvas ceiling: PIL's own
# decompression-bomb check only ERRORS above 2 * MAX_IMAGE_PIXELS (179 Mpx),
# four times this module's 64 Mpx codec ceiling, so without the pre-flight a
# small single-frame source was fully materialised as RGBA and only then
# refused by encode_still (measured: a 315 709 B / 100 Mpx PNG -> 1 572 MB peak
# RSS from a 42 MB baseline). Same cap, same refusal, one guard function.
# ---------------------------------------------------------------------------
#: Per-frame canvas ceiling — the value of webp.rs `MAX_PIXELS` (64 Mpx).
_MAX_ANIMATION_FRAME_PIXELS = 64 * 1024 * 1024
#: Total retained RGBA ceiling across all frames — zenwebp's default
#: `Limits::max_memory` (1 GiB), the same budget `decode_animation` obeys.
_MAX_ANIMATION_RGBA_BYTES = 1024 * 1024 * 1024


def _guard_animation_budget(w: int, h: int, n_frames: int) -> None:
    """Refuse an image whose RGBA expansion exceeds the pipeline budget.

    Raises BEFORE the frame walk (or the still image's `convert`) materialises
    anything; the caller wraps the failure in the historical "Unsupported or
    corrupt preview image" RuntimeError, so the tolerant download-completion
    path warns and skips the preview while the editor path surfaces it — the
    same contract every other undecodable input follows.

    Called with the whole animation (header canvas x frame count), again per
    frame (`n_frames=1`) inside the walk where `w`/`h` are that frame's own
    geometry, and once for a SINGLE-FRAME (still) source before PIL converts it
    — the ceiling is the codec's (`webp.rs MAX_PIXELS`), not an animation-only
    rule, and the still leg is the one place a small body can still ask for a
    gigabyte of RGBA. With a single frame the retained-total branch cannot fire
    while the per-frame branch passed (64 Mpx x 4 B = 256 MB < 1 GiB), so every
    `n_frames=1` call is exactly the canvas-ceiling check.

    The name keeps its `_animation_` prefix because the constants it reads are
    the animation budget mirrors; they are the shared RGBA-expansion budget of
    the whole preview encoder.
    """
    pixels = int(w) * int(h)
    if pixels > _MAX_ANIMATION_FRAME_PIXELS:
        raise ValueError(
            f"animation frame {w}x{h} = {pixels} px exceeds the {_MAX_ANIMATION_FRAME_PIXELS} px codec ceiling"
        )
    total = pixels * 4 * int(n_frames)
    if total > _MAX_ANIMATION_RGBA_BYTES:
        raise ValueError(
            f"animation too large: {n_frames} frames x {w}x{h}x4 = {total} B "
            f"exceeds the {_MAX_ANIMATION_RGBA_BYTES} B budget"
        )


def _is_webp(content: bytes) -> bool:
    """WebP by magic bytes (``RIFF....WEBP``) — the only input the native
    zenwebp decoder handles (non-WebP is decoded by PIL)."""
    return content[:4] == b"RIFF" and content[8:12] == b"WEBP"


def _encode_preview_webp_native(mm, content: bytes, preview_path: str) -> None:
    """Encode one preview image to WebP through the native zenwebp core (preview WebP).

    Pipeline: a non-WebP input is decoded by PIL, a WebP input
    by zenwebp; an animated source is re-encoded as an ANIMATED WebP (the
    pre-preview WebP PIL path froze those to their first frame — a real Civitai-preview
    regression this removes). Frame extraction: an animated WebP goes through
    zenwebp's animation decoder (PIL does not surface per-frame WebP durations,
    so native keeps them intact); an animated GIF is walked by PIL (which does
    report GIF durations and applies disposal). Both legs are refused up front
    when their RGBA expansion exceeds the animation budget
    ([_guard_animation_budget] — the mirror of the native canvas/memory caps),
    and the PIL leg re-checks every frame it walks, because a multi-frame
    source is not required to keep one canvas. Both legs also map a zero
    source frame duration onto [_DEFAULT_FRAME_DURATION_MS] (the browser/GIF
    convention — the encoder's own floor would be a 1 ms runaway). The still
    leg is refused on the header canvas BEFORE PIL materialises it, for the
    same reason the animation legs are.
    Raises on any failure — the caller wraps it in the historical
    "Unsupported or corrupt preview image" RuntimeError (the prebuilt
    distribution: the PIL re-encode fallback is gone with MM_NATIVE).
    """
    from PIL import ImageSequence

    is_webp = _is_webp(content)
    with Image.open(BytesIO(content)) as image:
        n_frames = getattr(image, "n_frames", 1)
        if n_frames > 1:
            # Animated. Every frame is normalised to the canvas the muxer opens
            # with; durations are preserved from the source. The budget check
            # runs BEFORE any frame is materialised (PIL reports the canvas and
            # frame count from the header alone): the WebP leg would be caught
            # by the native guards anyway, the PIL leg has no other cap. It is a
            # FIRST filter, not the whole policy — the PIL leg below re-checks
            # each frame it walks, because only frame 0's canvas is knowable
            # here (see the per-frame BUG FIX comment in that loop).
            _guard_animation_budget(image.size[0], image.size[1], n_frames)
            if is_webp:
                # Animated WebP: decode natively so the per-frame durations
                # survive (PIL leaves WebP frame durations unset).
                frames, w, h, durations, loop, icc = mm.webp_decode_animation(content)
                # BUG FIX (zero-duration frames, native leg): zenwebp reports the
                # source ANMF Frame Duration verbatim, and a legal 0 ("as fast as
                # possible") reached the muxer's 1 ms floor — the same runaway the
                # PIL leg below already maps onto the 100 ms browser convention.
                # A 0-duration animated WebP preview therefore played at ~1000 fps
                # while the identical GIF preview played at 10 fps. Both legs now
                # share ONE policy (_DEFAULT_FRAME_DURATION_MS); a NONZERO source
                # duration is always preserved verbatim.
                durations = [int(d) or _DEFAULT_FRAME_DURATION_MS for d in durations]
            else:
                # Animated GIF (or other multi-frame non-WebP): PIL walks the
                # frames, applying disposal, and reports each frame's duration.
                canvas = image.size
                w, h = canvas
                frames = []
                durations = []
                for frame in ImageSequence.Iterator(image):
                    # BUG FIX (per-frame budget): the pre-flight check above can
                    # only see frame 0's canvas, but a multi-frame source need
                    # NOT keep one canvas — a multi-page TIFF carries its own
                    # ImageWidth/ImageLength per IFD, so every larger sibling
                    # slipped past the estimate (measured: a 4x4 first frame with
                    # a 13000x13000 sibling passed the guard as (4, 4, 2) and
                    # still materialised 169 Mpx = 676 MB of RGBA, peak RSS
                    # 2,466 MB for a 507 MB input). PIL's own decompression-bomb
                    # check only ERRORS above 2 * MAX_IMAGE_PIXELS (178,956,970
                    # px = 179 Mpx) and merely WARNS above MAX_IMAGE_PIXELS
                    # (89,478,485 px = 89.5 Mpx), so it is no substitute for the
                    # 64 Mpx mirror of webp.rs `MAX_PIXELS`. `frame.size` comes
                    # from the IFD, so the refusal still happens before a single
                    # pixel of that frame is decoded. Homogeneous sources (GIF,
                    # APNG — PIL composites both onto one canvas) are unaffected:
                    # every frame already equals the pre-flight canvas.
                    _guard_animation_budget(frame.size[0], frame.size[1], 1)
                    raw_duration = int(frame.info.get("duration", _DEFAULT_FRAME_DURATION_MS))
                    durations.append(raw_duration or _DEFAULT_FRAME_DURATION_MS)
                    frame_img = frame.convert("RGBA")
                    if frame_img.size != canvas:
                        frame_img = frame_img.resize(canvas)
                    frames.append(frame_img.tobytes())
                # BUG FIX (loop-count domain): an APNG carries its play count as
                # a u32 (`num_plays`) and PIL surfaces it verbatim in
                # `info["loop"]`, while the WebP ANIM chunk stores it as a u16 —
                # a legal animated PNG above 65535 plays used to die at the PyO3
                # boundary (`OverflowError: number too large to fit in target
                # type`) and lose the WHOLE preview. 65535 is the largest finite
                # loop a WebP can express and 0 means "forever" on both sides,
                # so clamping is the honest mapping. (A GIF's Netscape loop is
                # already u16 and the WebP branch above reads a u16 back from
                # the native decoder, so this only ever binds for APNG.)
                loop = max(0, min(int(image.info.get("loop", 0) or 0), 0xFFFF))
                icc = image.info.get("icc_profile", b"") or b""
            webp = mm.webp_encode_animation(frames, w, h, durations, loop, icc, _WEBP_QUALITY, _WEBP_METHOD, False)
        else:
            # Still: a WebP input goes through zenwebp's decoder (full codec
            # use); anything else is already in PIL's hands.
            if is_webp:
                rgba, w, h, icc = mm.webp_decode(content)
            else:
                # BUG FIX (still-leg budget): the animation branch above refuses
                # an over-ceiling canvas BEFORE materialising it, but the still
                # branch had no equivalent — `convert("RGBA")` + `tobytes()`
                # materialised the whole image and `encode_still`'s own canvas
                # guard only fired afterwards. PIL's decompression-bomb check is
                # no substitute: it WARNS above 89 478 485 px and only ERRORS
                # above twice that, so a single-frame PNG of 10 000 x 10 000 px
                # (measured: 315 709 B on disk, 100 Mpx) drove this process to a
                # 1 572 MB peak RSS (from a 42 MB baseline) and was then refused
                # anyway — a ~4850x amplification from a body the uncapped preview
                # fetch happily accepts. `image.size` comes from the header, so
                # the refusal now happens before a single pixel is decoded.
                # n_frames=1 makes this exactly the canvas-ceiling branch (the
                # retained-total branch cannot fire: 64 Mpx x 4 B = 256 MB < 1 GiB).
                _guard_animation_budget(image.size[0], image.size[1], 1)
                rgba_img = image.convert("RGBA")
                w, h = rgba_img.size
                rgba = rgba_img.tobytes()
                icc = image.info.get("icc_profile", b"") or b""
            webp = mm.webp_encode(rgba, w, h, icc, _WEBP_QUALITY, _WEBP_METHOD, False)
    with open(preview_path, "wb") as f:
        f.write(webp)


def _write_preview_content(
    model_path: str,
    content: bytes,
    content_type: str,
    source_name: str,
    suffix: str,
) -> None:
    kind = None
    if content_type.startswith("video/"):
        kind = "video"
    elif content_type.startswith("image/"):
        kind = "image"
    else:
        kind = _sniff_kind(content[:12])
    if kind == "video":
        ext = _get_video_extension_from_url(source_name) or _get_extension_from_content_type(content_type) or ".mp4"
        preview_path = _get_preview_path(model_path, ext, suffix)
        with open(preview_path, "wb") as f:
            f.write(content)
    elif kind == "image":
        preview_path = _get_preview_path(model_path, ".webp", suffix)
        # the prebuilt distribution: the native zenwebp encoder is the SINGLE path (the PIL
        # re-encode was preview WebP's rollback unit, retired together with the
        # MM_NATIVE switch; PIL still decodes non-WebP INPUTS inside
        # _encode_preview_webp_native). A failure keeps the historical
        # RuntimeError wording the tolerant download path skips on and the
        # editor path surfaces.
        mm = _native_core()
        if mm is None:
            from . import native as _native

            raise RuntimeError(f"the native core is unavailable ({_native.reason()}): cannot encode the preview WebP")
        try:
            _encode_preview_webp_native(mm, content, preview_path)
        except Exception as e:
            # Neither PIL nor zenwebp can decode everything labelled image/*
            # (SVG most notably): say what happened instead of leaking the raw
            # "cannot identify image file" traceback at the user.
            raise RuntimeError(f"Unsupported or corrupt preview image ({content_type or 'unknown format'}): {e}") from e
    else:
        raise RuntimeError(f"FileTypeError: expected image or video, got {content_type or 'unknown'}")


async def _write_preview_content_async(
    model_path: str,
    content: bytes,
    content_type: str,
    source_name: str,
    suffix: str,
) -> None:
    """Run the blocking (decode / native WebP encode / file write) preview
    writer on the io executor. aiohttp migration: with the URL fetch moved onto the event loop,
    only this millisecond-scale leg is handed to a worker, so a slow CDN can no
    longer pin one of the eight io slots for the 120 s read timeout."""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        io_executor(), _write_preview_content, model_path, content, content_type, source_name, suffix
    )


async def save_model_preview(
    model_path: str,
    file_or_url: Any,
    platform: str | None = None,
    headers: dict | None = None,
    suffix: str = "",
):
    """Save one preview file for a model. Images -> WebP, videos -> original format.

    aiohttp migration: the URL fetch runs on the event loop through the shared
    aiohttp session (``http_client.fetch_preview``) instead of a blocking
    ``requests.get`` in an io-executor worker; only the PIL / write leg goes to
    the executor (``_write_preview_content_async``).
    """

    # Download file if it is a URL
    if type(file_or_url) is str:
        url = file_or_url

        # The download-completion path is tolerant: an unusable preview must
        # never fail an otherwise finished download, so bad entries are
        # skipped with a warning instead of raising.
        if not url:
            # "no preview" - the normal case, nothing to warn about
            return
        if url == "undefined":
            print_warning(f"Ignoring invalid preview URL: {url}")
            return
        if url.startswith(("blob:", "data:")):
            # Browser-local object URLs only exist inside the page that
            # created them; the server can never fetch them. The client is
            # expected to upload such files as multipart bytes instead.
            print_warning(f"Ignoring browser-local preview URL: {url[:48]}...")
            return

        content: bytes | None = None
        content_type = ""
        # Our own preview URLs are relative: read the stored file server-side
        # instead of round-tripping HTTP (the browser fetch that produced the
        # upload can fail or mislabel the MIME type).
        if url.startswith("/model-manager/preview/"):
            local = _resolve_local_preview(url)
            if local:
                with open(local, "rb") as f:
                    content = f.read()
        if content is None:
            if not url.startswith("http"):
                print_warning(f"Ignoring invalid preview URL: {url}")
                return
            # (connect, read) timeouts: a stalled CDN must not hang the
            # download-completion path forever. aiohttp migration: the wait is on the event
            # loop (shared aiohttp session), not an io-worker socket.
            content, content_type = await http_client.fetch_preview(url, headers=headers or {})
            if not content_type:
                content_type = resolve_file_content_type(url) or ""
        await _write_preview_content_async(model_path, content, content_type, url, suffix)

    # Handle uploaded file
    else:
        file_obj = file_or_url

        if not isinstance(file_obj, web.FileField):
            raise RuntimeError("Invalid file")

        content_type = file_obj.content_type or ""
        filename: str = getattr(file_obj, "filename", "")
        file_obj.file.seek(0)
        content = file_obj.file.read()
        await _write_preview_content_async(model_path, content, content_type, filename or content_type, suffix)


async def resolve_preview_sources(items: list[Any]) -> tuple[list[tuple[str, str, bytes]], list[str]]:
    """Resolve every editor-gallery source to bytes (edit-save path, aiohttp migration async half).

    Mirrors the download-completion path: every source is resolved to bytes
    FIRST (local preview file read, HTTP download, or uploaded multipart
    bytes). Reading everything up front makes reorders collision-free (an
    earlier slot write can never destroy a later entry's source), and keeping
    the resolution server-side removes every browser-side failure mode (fetch
    errors, MIME mislabeling, cache staleness).

    aiohttp migration: this is the async half of the former
    ``replace_model_previews`` - HTTP fetches run on the event loop through the
    shared aiohttp session (``http_client.fetch_preview``) instead of a
    blocking ``requests.get`` inside an io-executor worker, so a stalled CDN no
    longer pins one of the eight io slots for the 120 s read timeout.

    Returns ``(staged, failures)``: ``staged`` is the ordered list of
    ``(name, content_type, bytes)`` and ``failures`` collects the per-index
    error strings. The CALLER raises the historical
    ``"Failed to resolve preview entries"`` RuntimeError (see
    ``manager._resolve_update_previews``) so the surfaced wording is unchanged.
    """
    staged: list[tuple[str, str, bytes]] = []
    failures: list[str] = []
    for index, item in enumerate(items):
        if item is None or item == "":
            continue
        content: bytes | None = None
        content_type = ""
        name = ""
        try:
            if type(item) is str:
                url = item
                if url == "undefined":
                    continue
                if url.startswith("/model-manager/preview/"):
                    local = _resolve_local_preview(url)
                    if local:
                        with open(local, "rb") as f:
                            content = f.read()
                        name = url
                if content is None:
                    if url.startswith(("blob:", "data:")):
                        # Browser-local object URLs cannot be resolved
                        # server-side; the client must upload the bytes as a
                        # multipart file (as the editor now does).
                        raise RuntimeError(f"browser-local preview url cannot be resolved server-side: {url[:48]}...")
                    if not url.startswith("http"):
                        raise RuntimeError(f"invalid preview url: {url}")
                    content, content_type = await http_client.fetch_preview(url)
                    name = url
            else:
                if not isinstance(item, web.FileField):
                    raise RuntimeError("Invalid file")
                item.file.seek(0)
                content = item.file.read()
                content_type = item.content_type or ""
                name = getattr(item, "filename", "")
            staged.append((name, content_type, content))
        except Exception as e:
            failures.append(f"#{index}: {e}")
    return staged, failures


def write_resolved_previews(model_path: str, staged: list[tuple[str, str, bytes]]) -> int:
    """Write an already-resolved gallery (edit-save path, aiohttp migration sync/executor half).

    The synchronous half of the former ``replace_model_previews``: the old set
    is removed and the staged bytes are re-encoded into the suffix slots. Runs
    in the io executor (only the millisecond-scale PIL / write leg - the
    network wait already happened on the loop in ``resolve_preview_sources``).

    Raises when the gallery is too large or any entry cannot be written: a
    partially written gallery would silently reorder the primary preview. The
    RuntimeError wording is verbatim from the pre-aiohttp migration function.
    """
    if len(staged) > len(_PREVIEW_SUFFIXES):
        # Writing past the scheme would create files no listing ever shows
        # (and no cleanup ever removes): refuse loudly instead.
        raise RuntimeError(f"Too many preview entries: {len(staged)} (max {len(_PREVIEW_SUFFIXES)})")
    remove_model_preview(model_path)
    failures: list[str] = []
    written = 0
    for index, (name, content_type, content) in enumerate(staged):
        suffix = _PREVIEW_SUFFIXES[index]
        try:
            _write_preview_content(model_path, content, content_type, name, suffix)
            written += 1
        except Exception as e:
            failures.append(f"#{index}: {e}")
    if failures:
        raise RuntimeError("Failed to save preview entries: " + "; ".join(failures))
    return written


async def save_model_previews(
    model_path: str,
    items: list[Any],
    platform: str | None = None,
    headers: dict | None = None,
    strict: bool = False,
) -> int:
    """Save every supplied preview, in order, under the naming scheme.

    Feature: the editor and the download flow used to keep a single preview
    file and silently drop the rest of a Civitai/Hugging Face gallery. Each
    entry is now stored - primary as `<basename>.<ext>`, the following ones as
    `<basename>.preview.<ext>`, `<basename>.preview2.<ext>`, ... - so the
    carousel and the lightbox can page through all of them.

    With ``strict`` a single unwritable entry fails the whole call instead of
    being dropped: a partially written gallery would otherwise reorder the
    primary behind the caller's back (the "primary swap reverted" defect).

    aiohttp migration: async - each entry's URL fetch runs on the event loop
    (shared aiohttp session) instead of blocking an io-executor worker.

    Returns the number of previews actually written.
    """
    written = 0
    failures: list[str] = []
    for index, item in enumerate(items):
        if item is None or item == "":
            continue
        if index >= len(_PREVIEW_SUFFIXES):
            # Past the naming scheme: such a file would never be listed (and
            # never cleaned up) again - drop it with a warning instead of
            # writing an invisible preview.
            print_warning(f"Ignoring preview #{index}: gallery exceeds {len(_PREVIEW_SUFFIXES)} slots")
            continue
        suffix = _PREVIEW_SUFFIXES[index]
        try:
            await save_model_preview(model_path, item, platform, headers, suffix=suffix)
            written += 1
        except Exception as e:
            # One bad gallery entry must not lose the whole preview set.
            print_warning(f"Failed to save preview #{index}: {e}")
            failures.append(f"#{index}: {e}")
    if strict and failures:
        raise RuntimeError("Failed to save preview entries: " + "; ".join(failures))
    return written


def _get_video_extension_from_url(url: str) -> str | None:
    """Extract video extension from URL."""
    from urllib.parse import urlparse

    path = urlparse(url).path.lower()
    for ext in VIDEO_EXTENSIONS:
        if path.endswith(ext):
            return ext
    return None


def _get_extension_from_content_type(content_type: str) -> str | None:
    """Map content-type to file extension."""
    return VIDEO_CONTENT_TYPE_MAP.get(content_type.lower())


def get_model_all_descriptions(model_path: str):
    base_dirname = os.path.dirname(model_path)
    files = search_files(base_dirname)
    files = folder_paths.filter_files_extensions(files, [".txt", ".md"])

    basename = os.path.splitext(os.path.basename(model_path))[0]
    output: list[str] = []
    for file in files:
        file_basename = os.path.splitext(file)[0]
        if file_basename == basename:
            output.append(file)
    return output


def get_model_description_name(model_path: str):
    descriptions = get_model_all_descriptions(model_path)
    basename = os.path.splitext(os.path.basename(model_path))[0]
    return descriptions[0] if len(descriptions) > 0 else f"{basename}.md"


def save_model_description(model_path: str, content: Any):
    if not isinstance(content, str):
        raise RuntimeError("Invalid description")

    base_dirname = os.path.dirname(model_path)

    # save new description
    basename = os.path.splitext(os.path.basename(model_path))[0]
    extension = ".md"
    new_desc_path = join_path(base_dirname, f"{basename}{extension}")

    with open(new_desc_path, "w", encoding="utf-8", newline="") as f:
        f.write(content)


def rename_model(model_path: str, new_model_path: str):
    if model_path == new_model_path:
        return

    if os.path.exists(new_model_path):
        raise RuntimeError(f"Model {new_model_path} already exists")

    model_name = os.path.splitext(os.path.basename(model_path))[0]
    new_model_name = os.path.splitext(os.path.basename(new_model_path))[0]

    model_dirname = os.path.dirname(model_path)
    new_model_dirname = os.path.dirname(new_model_path)

    if not os.path.exists(new_model_dirname):
        os.makedirs(new_model_dirname)

    # move model
    shutil.move(model_path, new_model_path)

    # move preview
    previews = get_model_all_previews(model_path)
    for preview in previews:
        preview_path = join_path(model_dirname, preview)
        preview_ext = os.path.splitext(preview)[1]
        preview_stem = preview[: -len(preview_ext)] if preview_ext else preview
        # BUG FIX: every non-primary preview used to be re-filed as
        # `<new>.preview<ext>`, so a gallery of three or more images collapsed
        # onto a single file during a rename / compress (the second move
        # overwrote the first, and the `.preview2…` slots were lost entirely).
        # The scheme suffix of each preview ("" / ".preview" / ".preview<N>")
        # is carried over verbatim, keeping the gallery order intact.
        suffix = preview_stem[len(model_name) :] if preview_stem.startswith(model_name) else ""
        if suffix not in _PREVIEW_SUFFIXES:
            suffix = ".preview"
        new_preview_path = join_path(new_model_dirname, f"{new_model_name}{suffix}{preview_ext}")
        shutil.move(preview_path, new_preview_path)

    # move description
    description = get_model_description_name(model_path)
    description_path = join_path(model_dirname, description)
    if os.path.isfile(description_path):
        new_description_path = join_path(new_model_dirname, f"{new_model_name}.md")
        shutil.move(description_path, new_description_path)


import pickle


def save_dict_pickle_file(filename: str, data: Any) -> None:
    with open(filename, "wb") as f:
        pickle.dump(data, f)


def load_dict_pickle_file(filename: str) -> dict:
    with open(filename, "rb") as f:
        return pickle.load(f)  # noqa: S301  # private.key store: local-only, gitignored, written by save_dict_pickle_file above; auth.py migrates it to JSON on load


def resolve_setting_key(key: str) -> str:
    key_paths = key.split(".")
    setting_id: Any = config.setting_key
    try:
        for key_path in key_paths:
            setting_id = setting_id[key_path]
    except Exception:
        pass
    if not isinstance(setting_id, str):
        raise RuntimeError(f"Invalid key: {key}")

    return setting_id


def set_setting_value(request: web.Request, key: str, value: Any):
    try:
        setting_id = resolve_setting_key(key)
        settings = config.serverInstance.user_manager.settings.get_settings(request)
        settings[setting_id] = value
        config.serverInstance.user_manager.settings.save_settings(request, settings)
    except Exception as e:
        print_debug(f"Failed to save setting {key}: {e}")


def get_setting_value(request: web.Request | None, key: str, default: Any = None) -> Any:
    """A persisted ComfyUI setting.

    ``request`` may be None for a READ from a background task (the model
    watcher): ComfyUI's `UserManager.get_request_user_id` only touches the
    request in `--multi-user` mode and returns ``"default"`` otherwise, so the
    single-user default deployment resolves the setting file without one. Under
    `--multi-user` the lookup raises, is swallowed below and the default is
    returned - the safe answer for a per-user value read process-wide.
    """
    try:
        setting_id = resolve_setting_key(key)
        settings = config.serverInstance.user_manager.settings.get_settings(request)
        return settings.get(setting_id, default)
    except Exception as e:
        print_debug(f"Failed to load setting {key}: {e}")
        return default


async def send_json(event: str, data: Any, sid: str | None = None):
    await config.serverInstance.send_json(event, data, sid)


async def notify_models_changed(model_type: str | None, reason: str) -> None:
    """Broadcast that a model type's on-disk listing changed.

    Sent after a download completes, a rename/move/delete, a ZipNN settle or an
    upload registers — every client re-fetches ONLY that type (a partial
    refresh), and the 30 s TTL revalidate stays as the fallback for changes the
    events miss (external tools). `model_type` None means "everything changed"
    (the client does a full background sweep). A broadcast failure is swallowed
    — invalidation is an optimisation, never a reason to fail the operation
    that triggered it.
    """
    try:
        await send_json("models_changed", {"type": model_type, "reason": reason})
    except Exception:  # a ws hiccup must not fail the operation
        pass


import importlib.metadata
import importlib.util
import subprocess
import sys


def _requirement_name(requirement: str) -> str:
    """
    Extract the bare distribution/import name from a PEP 508 requirement
    string ("markdownify>=0.14.0" -> "markdownify").
    """
    name = requirement.strip()
    for sep in ("<", ">", "=", "!", "~", ";", "[", "@", " "):
        index = name.find(sep)
        if index != -1:
            name = name[:index]
    return name


def _version_tuple(version: str):
    import re as _re

    parts = _re.findall(r"\d+", version.split("+")[0].split("-")[0])
    return tuple(int(part) for part in parts[:4]) or (0,)


def _aligned(left: tuple, right: tuple) -> tuple[tuple, tuple]:
    """Zero-pad two release tuples to a common width so they compare elementwise
    (`1.5` and `1.5.0` are the same release, and a shorter spec is a prefix)."""
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)), right + (0,) * (width - len(right))


#: Operators in the order they must be probed: every two-character operator
#: before its one-character prefix, or `>=1.5` would be read as `>  =1.5`.
_SPEC_OPERATORS = (">=", "<=", "==", "!=", "~=", ">", "<")


def _spec_satisfied(installed: str, spec: str) -> bool:
    """One version specifier of a requirement, checked against an installed version.

    The supported subset is what `requirements.txt` / `pyproject.toml` carry:
    `>= <= == != ~= > <`, compared on the numeric release segments. Two of them
    are prefix operators and are handled as such:

    * `~=` is PEP 440's COMPATIBLE RELEASE: `>=X.Y[.Z]` AND
      `==<every segment but the last>.*` — `~=1.4` allows 1.5 but not 2.0,
      `~=2.2.0` allows 2.2.1 but not 2.3.0. It used to be implemented as a bare
      `>=`, which accepts exactly the versions the operator exists to exclude:
      an out-of-range distribution then counts as installed, so `pip_install`
      never corrects it and the pin is nominal (the failure mode the
      range-enforcement fix in `is_installed` exists to prevent).
    * `==X.Y.*` / `!=X.Y.*` is a PREFIX match. It used to be compared as an
      exact tuple, so a matching install looked "missing" and pip re-ran on
      every ComfyUI startup — the regression `is_installed`'s BUG FIX note
      records for the specifier-parsing half.

    KNOWN LIMITATION, measured 2026-12-14 against `packaging` (the PEP 440
    reference): a PRE-RELEASE / DEV suffix on the INSTALLED version is reduced
    to its numeric segments, so `1.5.2rc1` orders above `1.5.2` instead of
    below it. Ordering those correctly needs the full PEP 440 comparator;
    `packaging` is not a guaranteed dependency of the user's ComfyUI Python
    (this runs at startup, before any install), and the partial hand-rolled
    alternative was measured to introduce NEW deviations. No requirement in
    this repository carries a pre-release, and
    `tests/test_distribution.py` pins both the operators above and this
    limitation, so extending it later is a deliberate act.
    """
    spec = spec.strip()
    if not spec:
        return True
    for op in _SPEC_OPERATORS:
        if not spec.startswith(op):
            continue
        raw = spec[len(op) :].strip()
        # `==X.Y.*` / `!=X.Y.*` — PEP 440 allows the wildcard on these two only.
        wildcard = op in ("==", "!=") and raw.endswith("*")
        if wildcard:
            raw = raw[:-1].rstrip(".")
        inst = _version_tuple(installed)
        target = _version_tuple(raw)
        if wildcard:
            if not any(char.isdigit() for char in raw):
                # `==*` matches every version, `!=*` none (PEP 440).
                return op == "=="
            return (inst[: len(target)] == target) if op == "==" else (inst[: len(target)] != target)
        if op == "~=":
            if len(target) < 2:
                # `~=X` names no release prefix: PEP 440 rejects the specifier,
                # so no installed version can satisfy it.
                return False
            inst_floor, spec_floor = _aligned(inst, target)
            if not inst_floor >= spec_floor:
                return False
            prefix = target[:-1]
            return inst[: len(prefix)] == prefix
        inst, target = _aligned(inst, target)
        return {
            ">=": inst >= target,
            "<=": inst <= target,
            "==": inst == target,
            "!=": inst != target,
            ">": inst > target,
            "<": inst < target,
        }[op]
    return True


def requirement_satisfied(requirement: str) -> bool:
    # True when the installed distribution meets every version specifier.
    name = _requirement_name(requirement)
    try:
        installed = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    specs = requirement.strip()[len(name) :]
    return all(_spec_satisfied(installed, spec) for spec in specs.split(","))


def is_installed(package_name: str):
    # BUG FIX: requirements.txt entries carry version specifiers
    # ("hf_xet>=1.1.0"). Probing importlib with the full specifier never
    # matches, so every requirement looked "missing" and pip re-ran on EVERY
    # ComfyUI startup. Check the bare package name instead; pip_install still
    # receives the full specifier so version constraints are honoured.
    name = _requirement_name(package_name)
    if not name:
        return False

    try:
        importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        try:
            spec = importlib.util.find_spec(name)
        except (ModuleNotFoundError, ValueError):
            return False

        return spec is not None

    # RANGE ENFORCEMENT: an installed but out-of-range distribution (e.g. a
    # huggingface_hub older than the `>=1.32.0` floor in requirements.txt)
    # must count as missing so pip_install() corrects it on startup instead
    # of the pin being nominal.
    return requirement_satisfied(package_name)


def pip_install(package_name: str):
    # S603 triage: fixed argv (no shell); the only call
    # site (__init__.py) feeds names parsed from this extension's OWN bundled
    # requirements.txt, never user input.
    subprocess.run([sys.executable, "-m", "pip", "install", package_name], check=True)  # noqa: S603
