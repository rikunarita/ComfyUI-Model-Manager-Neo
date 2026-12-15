import folder_paths

# NOTE: This is an experiment
# Add .gguf extension to supported_pt_extensions
folder_paths.supported_pt_extensions.add(".gguf")
# ZipNN delta files (`<ft>_delta_<base>.znn`) are managed models too: without
# this they would be invisible in the grids and could never be restored from
# the UI. (Batch-compressed bundles use `.znn.safetensors`, which already
# matches via `.safetensors`.)
folder_paths.supported_pt_extensions.add(".znn")

import os

from .py import config, utils

extension_uri = utils.normalize_path(os.path.dirname(__file__))

# Install requirements
requirements_path = utils.join_path(extension_uri, "requirements.txt")

with open(requirements_path, encoding="utf-8") as f:
    requirements = f.readlines()

requirements = [x.strip() for x in requirements]
# A blank line must be dropped HERE, not handed to `is_installed`: an empty
# entry has no distribution name, so `is_installed("")` answers False (the
# honest answer — nothing named "" is installed) and the entry then reaches
# `pip_install("")`, i.e. `pip install ""`, which exits non-zero and — with
# `check=True` — aborts the whole extension import, so ComfyUI would not load
# this node at all. requirements.txt carries no blank line today, which is the
# only reason this never fired; inserting one to group the list is a natural
# edit and `tests/test_distribution.py` pins the filter.
requirements = [x for x in requirements if x and not x.startswith("#")]

uninstalled_package = [p for p in requirements if not utils.is_installed(p)]

if len(uninstalled_package) > 0:
    utils.print_info("Install dependencies...")
    for p in uninstalled_package:
        utils.pip_install(p)

# Init config settings
config.extension_uri = extension_uri

# Try to download web distribution
version = utils.get_current_version()
utils.download_web_distribution(version)

# Add api routes
from .py import compress, download, identify, information, manager, search, upload, upload_hf, upload_modelscope

routes = config.routes

manager.ModelManager().add_routes(routes)
# NOTE: use the shared singleton so that py/upload.py can register local
# upload tasks into the same download task system.
download.get_model_download().add_routes(routes)
information.Information().add_routes(routes)
upload.ModelUploader().add_routes(routes)
upload_hf.HfUploader().add_routes(routes)
upload_modelscope.MsUploader().add_routes(routes)
compress.ZipNNRoutes().add_routes(routes)
search.SearchRoutes().add_routes(routes)
identify.IdentifyRoutes().add_routes(routes)

# Startup hygiene: sweep `.tmp` partials left behind by a
# crashed/killed ZipNN run and report `.corrupt` verification diagnostics.
# Background (io pool) so a slow or network-mounted library never delays
# ComfyUI's boot; failures only log.
try:
    utils.io_executor().submit(compress.cleanup_stray_files)
except Exception:
    pass

# The optional model-library watcher
# (setting-gated, default OFF - py/watcher.py) starts with the server and
# releases its inotify watches on shutdown, and the shared aiohttp session the
# hub lookups now use is closed with the app instead of leaking at exit.
# Both are best effort: a server object without the aiohttp hooks (or a stub in
# tests) simply leaves the TTL revalidation in charge.
try:
    from .py import http_client, watcher

    watcher.install_server_hooks()
    http_client.install_cleanup_hook()
except Exception:
    pass

WEB_DIRECTORY = "web"
NODE_CLASS_MAPPINGS = {}
__all__ = ["NODE_CLASS_MAPPINGS", "WEB_DIRECTORY"]
