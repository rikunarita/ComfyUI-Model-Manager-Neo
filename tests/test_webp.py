"""preview WebP - the preview WebP pipeline goes native (zenwebp).

`py/utils.py::_write_preview_content` used to re-encode every preview with PIL
(`Image.open(...).save(..., "WEBP")`), which also FROZE an animated GIF / WebP
to its first frame. preview WebP routes the image leg through the native zenwebp core:
a WebP input is decoded by zenwebp, a non-WebP input by PIL, and the RGBA is
re-encoded by zenwebp - stills as still WebP, animated sources as ANIMATED
WebP (frames + durations preserved).

The parity gate is a BEHAVIOUR contract, not byte-identity (the encoders
differ): "same dimensions, decodable, size within a tolerance band". These
tests pin that, the animation preservation (frames, per-frame durations, the
loop count and the ICC profile at the container-byte level) and the native
WebP decode. The prebuilt distribution retired the PIL re-encode fallback together with the
MM_NATIVE switch: the zenwebp pipeline is the SINGLE image path, so a missing
core or an undecodable input surfaces the historical RuntimeError instead of
silently re-encoding through PIL. dev and main both commit the ten
artifacts, so ci.yml's ``verify`` job and the native workflow's integration
cells run every test here for real; the skip path is what ci.yml's
``verify-no-native`` job (which deletes ``native/bin``) covers.
"""

from __future__ import annotations

import io
import os

import pytest
from harness import REPO_ROOT, import_ext

pytest.importorskip("PIL", reason="the preview pipeline needs pillow")


def _reset_native_loader():
    config = import_ext("config")
    config.extension_uri = str(REPO_ROOT)
    native = import_ext("native")
    native._module = None
    native._reason = None
    native._attempted = False
    return native


def _require_native():
    """Load the native core (skip when absent) — the only path since the prebuilt distribution."""
    native = _reset_native_loader()
    if native.core_if_enabled() is None:
        pytest.skip(f"native core unavailable: {native.reason()}")
    return native


def _gradient_png(width: int, height: int) -> bytes:
    """A non-trivial image (gradient + noise) so WebP sizes are representative
    (a solid colour compresses to almost nothing and hides size regressions)."""
    from PIL import Image

    img = Image.new("RGB", (width, height))
    pixels = img.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = ((x * 7 + y * 3) % 256, (x * 3 + y * 11) % 256, (x * y) % 256)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _webp_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """The top-level RIFF chunks of a WebP as ``(fourcc, payload)`` pairs."""
    import struct

    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return []
    chunks: list[tuple[bytes, bytes]] = []
    i, n = 12, len(data)
    while i + 8 <= n:
        fourcc = data[i : i + 4]
        size = struct.unpack("<I", data[i + 4 : i + 8])[0]
        payload = data[i + 8 : i + 8 + size]
        chunks.append((fourcc, payload))
        i += 8 + size + (size & 1)  # RIFF chunks are padded to an even size
    return chunks


def _webp_anmf_durations(data: bytes) -> list[int]:
    """Per-frame durations (ms) parsed from an animated WebP's ANMF chunks.

    PIL's WebP reader does not surface per-frame ``duration`` through
    ``info`` (it reports ``n_frames`` but leaves duration unset), so the
    preservation contract is checked at the byte level - the ANMF frame header
    carries Frame Duration as a 24-bit LE value at payload offset 12.
    """
    durations: list[int] = []
    for fourcc, payload in _webp_chunks(data):
        if fourcc == b"ANMF" and len(payload) >= 16:
            durations.append(int.from_bytes(payload[12:15], "little"))
    return durations


def _webp_anim_loop_count(data: bytes) -> int | None:
    """The ANIM chunk's Loop Count (u16 LE at payload offset 4, after the
    4-byte background colour); ``None`` when the file carries no ANIM chunk.

    Byte-level on purpose: neither PIL's ``info`` nor ``n_frames`` surfaces
    the loop count of a WebP, so the preservation contract (a GIF's Netscape
    loop / a source WebP's ANIM loop must survive the re-mux) is only pinned
    by parsing the container.
    """
    for fourcc, payload in _webp_chunks(data):
        if fourcc == b"ANIM" and len(payload) >= 6:
            return int.from_bytes(payload[4:6], "little")
    return None


def _webp_iccp(data: bytes) -> bytes | None:
    """The ICCP chunk payload (``None`` when the file carries no ICC profile)."""
    for fourcc, payload in _webp_chunks(data):
        if fourcc == b"ICCP":
            return payload
    return None


# ---------------------------------------------------------------------------
# still parity: native vs the PIL reference (same dims, decodable, size band)
# ---------------------------------------------------------------------------
def test_native_still_webp_parity_with_pil(tmp_path):
    """The native encode produces a WebP of the SAME dimensions as PIL's, that
    decodes, and whose size is in the same band (the preview WebP parity contract)."""
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    content = _gradient_png(96, 64)

    # native path (production _write_preview_content)
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/png", "src.png", "")
    native_webp = (tmp_path / "m.webp").read_bytes()

    # PIL reference (the pre-preview WebP behaviour)
    pil_buf = io.BytesIO()
    Image.open(io.BytesIO(content)).save(pil_buf, "WEBP")
    pil_webp = pil_buf.getvalue()

    assert native_webp[:4] == b"RIFF" and native_webp[8:12] == b"WEBP"
    with Image.open(io.BytesIO(native_webp)) as n_img, Image.open(io.BytesIO(pil_webp)) as p_img:
        assert n_img.format == "WEBP"
        assert n_img.size == p_img.size == (96, 64), "dimensions must match PIL"
        n_img.load()  # decodable
    ratio = len(native_webp) / max(1, len(pil_webp))
    assert 0.4 < ratio < 2.5, f"native/PIL size ratio {ratio:.2f} outside the tolerance band"


def test_native_webp_input_is_decoded_natively(tmp_path):
    """A WebP INPUT is decoded by zenwebp (not PIL) and re-encoded - the round
    trip keeps dimensions and stays decodable."""
    native = _require_native()
    utils = import_ext("utils")
    from PIL import Image

    # Build a WebP input.
    src = io.BytesIO()
    Image.open(io.BytesIO(_gradient_png(48, 36))).save(src, "WEBP")
    webp_in = src.getvalue()

    mm = native.core_if_enabled()
    rgba, w, h, _icc = mm.webp_decode(webp_in)
    assert (w, h) == (48, 36)
    assert len(rgba) == 48 * 36 * 4

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), webp_in, "image/webp", "src.webp", "")
    out = (tmp_path / "m.webp").read_bytes()
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "WEBP" and img.size == (48, 36)
        img.load()


# ---------------------------------------------------------------------------
# animation preservation (the real Civitai-preview regression preview WebP removes)
# ---------------------------------------------------------------------------
def test_animated_gif_becomes_an_animated_webp(tmp_path):
    """An animated GIF preview keeps its frame count and per-frame durations
    (the pre-preview WebP PIL path froze it to frame 0)."""
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    frames = [Image.new("RGB", (24, 18), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    gif = tmp_path / "anim.gif"
    frames[0].save(
        gif,
        save_all=True,
        append_images=frames[1:],
        duration=[100, 200, 300],
        loop=0,
    )
    content = gif.read_bytes()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/gif", "anim.gif", "")
    out = (tmp_path / "m.webp").read_bytes()

    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "WEBP"
        assert getattr(img, "n_frames", 1) == 3, "animation must survive (3 frames)"
    # durations are preserved in the ANMF chunks (PIL doesn't surface them)
    assert _webp_anmf_durations(out) == [100, 200, 300]


def test_animated_webp_input_stays_animated(tmp_path):
    """An animated WebP input is re-muxed to an animated WebP (not flattened)."""
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    frames = [Image.new("RGB", (20, 20), c) for c in [(10, 20, 30), (40, 50, 60)]]
    src = tmp_path / "anim.webp"
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=[150, 250], loop=0)
    content = src.read_bytes()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/webp", "anim.webp", "")
    out = (tmp_path / "m.webp").read_bytes()
    with Image.open(io.BytesIO(out)) as img:
        assert getattr(img, "n_frames", 1) == 2
    assert _webp_anmf_durations(out) == [150, 250], "animated WebP durations preserved"


def test_animation_loop_count_is_preserved(tmp_path):
    """The source loop count survives the re-mux (ANIM chunk, byte level).

    Both animation legs must carry it: an animated GIF's Netscape loop
    (``image.info["loop"]``, read AFTER the frame iteration - PIL keeps the
    key) and an animated WebP's ANIM loop (from ``webp_decode_animation``).
    A regression that hardcoded ``loop = 0`` would silently turn every
    finite-loop preview into an infinite one and pass every other test here.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out_path = tmp_path / "m.webp"
    frames = [Image.new("RGB", (12, 10), c) for c in [(255, 0, 0), (0, 0, 255)]]

    def remux(content: bytes, content_type: str, name: str) -> bytes:
        if out_path.exists():
            out_path.unlink()
        utils._write_preview_content(str(model), content, content_type, name, "")
        return out_path.read_bytes()

    # animated GIF with a finite Netscape loop
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=[50, 60], loop=5)
    assert _webp_anim_loop_count(remux(buf.getvalue(), "image/gif", "a.gif")) == 5

    # animated GIF that loops forever (0) stays 0 (not 1, not dropped)
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    assert _webp_anim_loop_count(remux(buf.getvalue(), "image/gif", "a.gif")) == 0

    # animated WebP input: the ANIM loop goes through webp_decode_animation
    buf = io.BytesIO()
    frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=[50, 60], loop=3)
    assert _webp_anim_loop_count(remux(buf.getvalue(), "image/webp", "a.webp")) == 3


def test_animation_icc_profile_is_preserved(tmp_path):
    """An animated WebP's ICC profile survives the native decode -> re-mux
    (ICCP chunk, byte level). ``decode_animation`` surfaces the profile and
    ``_encode_preview_webp_native`` must hand it to ``webp_encode_animation``;
    dropping it there would shift colours on wide-gamut previews and pass
    every dimension/duration assertion above.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    icc = b"audit-icc-profile-payload-for-animation"
    frames = [Image.new("RGB", (14, 11), c) for c in [(200, 10, 10), (10, 200, 10)]]
    buf = io.BytesIO()
    frames[0].save(
        buf,
        "WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=[90, 110],
        loop=0,
        icc_profile=icc,
    )
    content = buf.getvalue()
    assert _webp_iccp(content) == icc, "PIL must write the ICCP chunk we preserve"

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/webp", "anim-icc.webp", "")
    out = (tmp_path / "m.webp").read_bytes()
    assert _webp_iccp(out) == icc, "the re-muxed animation must carry the same ICCP bytes"
    assert _webp_anmf_durations(out) == [90, 110], "durations intact alongside the ICC"


# ---------------------------------------------------------------------------
# the prebuilt distribution: the native pipeline is the SINGLE path (no PIL re-encode fallback)
# ---------------------------------------------------------------------------
def test_preview_image_requires_the_native_core(tmp_path, monkeypatch):
    """With no loadable core the image branch raises the actionable
    "native core is unavailable" RuntimeError instead of silently re-encoding
    through PIL (the pre-native PIL fallback is gone with the MM_NATIVE switch).
    The tolerant download path turns this into a warning+skip, the editor
    path surfaces it - both are pinned in test_http.py."""
    native = _reset_native_loader()
    monkeypatch.setattr(native, "core_if_enabled", lambda: None)
    utils = import_ext("utils")
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    with pytest.raises(RuntimeError, match="native core is unavailable"):
        utils._write_preview_content(str(model), _gradient_png(16, 12), "image/png", "src.png", "")
    assert not (tmp_path / "m.webp").exists(), "nothing may be written without the core"


def test_native_encode_failure_raises_without_a_pil_retry(tmp_path, monkeypatch):
    """A native encode failure surfaces the historical "Unsupported or corrupt
    preview image" RuntimeError - there is NO PIL second attempt any more (a
    mutation that silently swallowed the native error and re-encoded through
    PIL would pass the pre-removal suite; this pins the single path)."""
    native = _require_native()
    utils = import_ext("utils")

    mm = native.core_if_enabled()

    def boom(*_a, **_k):
        raise RuntimeError("native encode exploded")

    monkeypatch.setattr(mm, "webp_encode", boom)
    monkeypatch.setattr(mm, "webp_encode_animation", boom)

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    content = _gradient_png(32, 32)
    with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image"):
        utils._write_preview_content(str(model), content, "image/png", "src.png", "")
    assert not (tmp_path / "m.webp").exists(), "a failed encode must not leave a preview behind"


def test_corrupt_image_raises_the_historical_wording(tmp_path):
    """A corrupt image raises the SAME RuntimeError wording the PIL path used
    (the native pipeline fails inside PIL's decode of the non-WebP input), so
    the tolerant download path still skips it and the editor path still
    surfaces the identical message."""
    _require_native()
    utils = import_ext("utils")
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image"):
        utils._write_preview_content(str(model), b"not an image at all", "image/png", "x.png", "")


# ---------------------------------------------------------------------------
# the native decode surface is exposed and rejects garbage cleanly
# ---------------------------------------------------------------------------
def test_webp_decode_parity_with_pil():
    """Decode parity (preview WebP security gate ii): zenwebp's decode matches PIL's on a
    real WebP. A lossless (VP8L) bitstream decodes deterministically, so the
    native RGBA must be byte-identical to both the original and PIL's decode."""
    native = _require_native()
    from PIL import Image

    mm = native.core_if_enabled()
    img = Image.new("RGB", (16, 12))
    px = img.load()
    for y in range(12):
        for x in range(16):
            px[x, y] = ((x * 13 + y * 7) % 256, (x * 5 + y * 11) % 256, (x * y) % 256)
    orig_rgba = img.convert("RGBA").tobytes()

    # native lossless encode -> native decode round-trips byte-exactly
    webp = mm.webp_encode(orig_rgba, 16, 12, b"", 100.0, 6, True)
    rgba_n, wn, hn, _icc = mm.webp_decode(webp)
    assert (wn, hn) == (16, 12)
    assert rgba_n == orig_rgba, "lossless native round trip is byte-exact"

    # ... and PIL decodes the SAME bytes to the SAME pixels (the parity gate)
    rgba_pil = Image.open(io.BytesIO(webp)).convert("RGBA").tobytes()
    assert rgba_n == rgba_pil, "zenwebp decode == PIL/libwebp decode"


def test_webp_decode_rejects_garbage():
    """mm_core.webp_decode maps a corrupt input to a RuntimeError (never a
    panic / hang) - the production face of the webp_decode ASan fuzz target.

    The deterministic malformed inputs MUST raise (a decode that silently
    returned pixels for garbage would defeat the whole guard chain); the
    random bytes only must not crash the interpreter (they cannot be a
    *guaranteed* error - randomness is not assertable).
    """
    native = _require_native()
    mm = native.core_if_enabled()
    for bad in [b"", b"garbage", b"RIFF\x00\x00\x00\x00WEBP", b"RIFF\x24\x00\x00\x00WEBPVP8X" + b"\x00" * 28]:
        with pytest.raises(RuntimeError):
            mm.webp_decode(bad)
    for _ in range(8):
        try:
            mm.webp_decode(os.urandom(64))
        except RuntimeError:
            pass  # expected for essentially every random input


def test_still_preview_keeps_the_icc_profile(tmp_path):
    """Still (single-frame) previews must carry their ICC profile through the
    native pipeline - the animation leg is pinned by
    ``test_animation_icc_profile_is_preserved``; a regression that drops the
    ``icc`` argument only on the still leg (PIL -> webp_encode, or the
    webp_decode -> webp_encode round trip) would silently shift colours on
    wide-gamut model previews and pass every dimension/size assertion above.
    The contract is pinned at the container-byte level (ICCP chunk)."""
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    icc = b"still-preview-icc-profile-payload"

    # leg 1: non-WebP input (PIL decodes, zenwebp encodes - the icc must come
    # from PIL's info and be written as an ICCP chunk)
    png = io.BytesIO()
    Image.new("RGB", (20, 16), (100, 150, 200)).save(png, "PNG", icc_profile=icc)
    model_a = tmp_path / "a.safetensors"
    model_a.write_bytes(b"x")
    utils._write_preview_content(str(model_a), png.getvalue(), "image/png", "src.png", "")
    out_a = (tmp_path / "a.webp").read_bytes()
    assert _webp_iccp(out_a) == icc, "the PIL leg must hand the ICC profile to webp_encode"

    # leg 2: WebP input (zenwebp decodes - the profile must come out of the
    # native decode and be re-embedded)
    webp_in = io.BytesIO()
    Image.open(io.BytesIO(png.getvalue())).save(webp_in, "WEBP", icc_profile=icc)
    assert _webp_iccp(webp_in.getvalue()) == icc, "PIL must write the ICCP chunk we preserve"
    model_b = tmp_path / "b.safetensors"
    model_b.write_bytes(b"x")
    utils._write_preview_content(str(model_b), webp_in.getvalue(), "image/webp", "src.webp", "")
    out_b = (tmp_path / "b.webp").read_bytes()
    assert _webp_iccp(out_b) == icc, "the native decode leg must return the ICC profile"


# ---------------------------------------------------------------------------
# animation budget: the PIL-walked leg's OOM amplification cap (mirror of the
# native per-frame canvas ceiling and zenwebp's retained-memory budget)
# ---------------------------------------------------------------------------
def _tiny_animated_gif(n_frames: int = 3, size: tuple[int, int] = (24, 18)) -> bytes:
    from PIL import Image

    colours = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255)]
    frames = [Image.new("RGB", size, colours[i % len(colours)]) for i in range(n_frames)]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=[100] * n_frames, loop=0)
    return buf.getvalue()


def _tiny_animated_webp(n_frames: int = 2, size: tuple[int, int] = (20, 16)) -> bytes:
    from PIL import Image

    frames = [Image.new("RGB", size, (i * 40 % 256, 90, 130)) for i in range(n_frames)]
    buf = io.BytesIO()
    frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=[80] * n_frames, loop=0)
    return buf.getvalue()


def test_animation_budget_refuses_an_explosive_source_before_materialising(tmp_path, monkeypatch):
    """A multi-frame preview whose RGBA expansion exceeds the animation budget
    must be refused BEFORE the frame walk materialises anything, with the
    historical "Unsupported or corrupt preview image" contract (download path
    warns+skips, editor path surfaces). The real-world shape of the regression:
    a small, highly-compressed GIF expanding to gigabytes of RGBA and taking
    the whole ComfyUI process down — the tests shrink the budget constants
    instead of allocating the real thing. Both branches (per-frame canvas /
    retained total) and both legs (PIL-walked GIF, native animated WebP) are
    pinned; removing the guard call from either leg fails here."""
    _require_native()
    utils = import_ext("utils")

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"

    def refuse(content: bytes, content_type: str, needle: str):
        if out.exists():
            out.unlink()
        with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image") as exc:
            utils._write_preview_content(str(model), content, content_type, "anim.src", "")
        assert needle in str(exc.value), str(exc.value)
        assert not out.exists(), "a refused animation must not leave a preview behind"

    # retained-total branch, GIF leg (the PIL walk is the unbounded one)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 16)
    refuse(_tiny_animated_gif(), "image/gif", "animation too large")

    # per-frame canvas branch, GIF leg
    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 1024 * 1024 * 1024)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 10)
    refuse(_tiny_animated_gif(), "image/gif", "codec ceiling")

    # both branches also gate the animated-WebP leg (budget checked before
    # the native decode, mirroring the caps zenwebp enforces internally)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 64 * 1024 * 1024)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 16)
    refuse(_tiny_animated_webp(), "image/webp", "animation too large")
    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 1024 * 1024 * 1024)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 10)
    refuse(_tiny_animated_webp(), "image/webp", "codec ceiling")

    # sanity: with the real budget restored, the same GIF encodes fine
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 64 * 1024 * 1024)
    utils._write_preview_content(str(model), _tiny_animated_gif(), "image/gif", "anim.gif", "")
    assert out.exists()


def test_animation_budget_mirrors_the_native_caps():
    """The Python-side budget is a MIRROR of the native guards, not an
    independent invention: the per-frame ceiling must stay equal to webp.rs
    `MAX_PIXELS` (parsed from the Rust source so the two cannot drift
    silently), and the retained total must stay at zenwebp's default
    `Limits::max_memory` (1 GiB — registry source, provenance documented at
    the constants in py/utils.py; pinned by value here)."""
    import re

    utils = import_ext("utils")
    rust = (REPO_ROOT / "native" / "crates" / "znn-codec" / "src" / "webp.rs").read_text(encoding="utf-8")
    match = re.search(r"const MAX_PIXELS:\s*u64\s*=\s*([0-9]+(?:\s*\*\s*[0-9]+)*)\s*;", rust)
    assert match, "webp.rs MAX_PIXELS constant not found - re-pin the mirror deliberately"
    rust_max_pixels = 1
    for factor in match.group(1).split("*"):
        rust_max_pixels *= int(factor.strip())
    assert rust_max_pixels == utils._MAX_ANIMATION_FRAME_PIXELS, "the per-frame mirror drifted from webp.rs"
    assert utils._MAX_ANIMATION_RGBA_BYTES == 1024 * 1024 * 1024, "zenwebp Limits::default().max_memory is 1 GiB"


def test_apng_loop_count_beyond_u16_is_clamped_not_fatal(tmp_path):
    """BUG FIX regression (loop-count domain mismatch).

    An animated PNG stores its play count as a **u32** (`acTL.num_plays`) and
    PIL surfaces that value verbatim in ``info["loop"]``, while the WebP ANIM
    chunk stores the loop count as a **u16**. Handing the APNG value straight
    to ``webp_encode_animation`` made PyO3 raise
    ``OverflowError: number too large to fit in target type``, which the caller
    wrapped in the historical "Unsupported or corrupt preview image" wording -
    i.e. a perfectly legal animated-PNG preview was silently dropped on the
    download path (warn + skip) and turned into a user-facing error on the
    editor path. The clamp keeps every representable value exact and maps the
    unrepresentable tail onto 65535, the largest finite loop a WebP can express.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    def apng(loop: int) -> bytes:
        frames = [Image.new("RGB", (8, 6), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
        buf = io.BytesIO()
        frames[0].save(
            buf,
            "PNG",
            save_all=True,
            append_images=frames[1:],
            duration=[30, 40, 50],
            loop=loop,
        )
        return buf.getvalue()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out_path = tmp_path / "m.webp"

    def remux(loop: int) -> int | None:
        if out_path.exists():
            out_path.unlink()
        utils._write_preview_content(str(model), apng(loop), "image/png", "anim.png", "")
        return _webp_anim_loop_count(out_path.read_bytes())

    # in-domain values must survive EXACTLY (a blanket "clamp to 0" would
    # silently turn every finite-loop APNG into an infinite one)
    assert remux(0) == 0, "APNG num_plays 0 = loop forever, same meaning in WebP"
    assert remux(3) == 3
    assert remux(65535) == 65535, "the u16 ceiling is representable and must stay exact"
    # out-of-domain values are clamped, not fatal
    assert remux(65536) == 65535
    assert remux(70000) == 65535
    assert remux(0xFFFFFFFF) == 65535, "the full u32 range must not reach the PyO3 boundary"
    assert _webp_anmf_durations(out_path.read_bytes()) == [30, 40, 50], "durations intact too"


def test_gif_frame_duration_zero_becomes_the_documented_100ms(tmp_path):
    """A GIF frame delay of 0 means "as fast as possible", which in a WebP
    container becomes a 1 ms frame (the encoder's ``MIN_FRAME_DURATION_MS``
    floor) - a
    runaway. ``_encode_preview_webp_native`` therefore maps a falsy duration to
    the 100 ms browser convention (the same value PIL's own GIF writer uses as
    its default, and zenwebp clamps a second time). Dropping the ``or 100``
    guard leaves frame 0 at 100 ms (PIL does not surface a duration for the
    first GIF frame) while every following 0-delay frame collapses to 1 ms."""
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    frames = [Image.new("RGB", (10, 8), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=[0, 0, 0], loop=0)
    content = buf.getvalue()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/gif", "zero.gif", "")
    out = (tmp_path / "m.webp").read_bytes()
    assert _webp_anmf_durations(out) == [100, 100, 100]


def test_preview_webp_encoder_settings_match_the_pil_defaults(tmp_path, monkeypatch):
    """The documented size-parity contract of the preview WebP pipeline is
    "quality 80 / method 4, mirroring PIL's ``Image.save(..., "WEBP")``
    defaults" - that is what keeps pre/post-native preview sizes in the same
    band (the parity gate is a size BAND, not byte identity, so a silent
    quality change passes every other test in this module). Pin both the
    constants AND the wiring: a recorder around the native core proves the two
    knobs are the values actually handed to ``webp_encode`` /
    ``webp_encode_animation`` (and that ``lossless`` stays off)."""
    real = _require_native().core_if_enabled()
    utils = import_ext("utils")
    from PIL import Image

    assert (utils._WEBP_QUALITY, utils._WEBP_METHOD) == (80.0, 4)

    seen: dict[str, tuple] = {}

    class _Recorder:
        def webp_decode(self, data):
            return real.webp_decode(data)

        def webp_decode_animation(self, data):
            return real.webp_decode_animation(data)

        def webp_encode(self, rgba, w, h, icc, quality, method, lossless):
            seen["still"] = (quality, method, lossless)
            return real.webp_encode(rgba, w, h, icc, quality, method, lossless)

        def webp_encode_animation(self, frames, w, h, durations, loop, icc, quality, method, lossless):
            seen["anim"] = (quality, method, lossless)
            return real.webp_encode_animation(frames, w, h, durations, loop, icc, quality, method, lossless)

    monkeypatch.setattr(utils, "_native_core", lambda: _Recorder())

    png = io.BytesIO()
    Image.new("RGB", (16, 12), (120, 60, 200)).save(png, "PNG")
    still_model = tmp_path / "s.safetensors"
    still_model.write_bytes(b"x")
    utils._write_preview_content(str(still_model), png.getvalue(), "image/png", "s.png", "")
    assert (tmp_path / "s.webp").read_bytes()[:4] == b"RIFF"
    assert seen["still"] == (80.0, 4, False), "the still leg must pass the documented knobs"

    frames = [Image.new("RGB", (12, 10), c) for c in [(255, 0, 0), (0, 0, 255)]]
    gif = io.BytesIO()
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    anim_model = tmp_path / "a.safetensors"
    anim_model.write_bytes(b"x")
    utils._write_preview_content(str(anim_model), gif.getvalue(), "image/gif", "a.gif", "")
    assert (tmp_path / "a.webp").read_bytes()[:4] == b"RIFF"
    assert seen["anim"] == (80.0, 4, False), "the animation leg must pass the documented knobs"


def test_is_webp_requires_the_webp_fourcc():
    """``_is_webp`` is the DECODER DISPATCH for the still/animated legs: a true
    answer sends the bytes to zenwebp, a false one to PIL. RIFF is a container
    format shared with AVI / WAV, so matching on ``RIFF`` alone would route a
    non-WebP RIFF payload into the WebP decoder (and, on the animated leg, into
    ``webp_decode_animation``) instead of the decoder that can actually read
    it."""
    utils = import_ext("utils")
    assert utils._is_webp(b"RIFF\x24\x00\x00\x00WEBPVP8 ")
    assert utils._is_webp(b"RIFF\x00\x00\x00\x00WEBPVP8X")
    assert not utils._is_webp(b"RIFF\x00\x00\x00\x00AVI LIST"), "a RIFF/AVI container is not a WebP"
    assert not utils._is_webp(b"RIFF\x00\x00\x00\x00WAVEfmt "), "a RIFF/WAVE container is not a WebP"
    assert not utils._is_webp(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0d")
    assert not utils._is_webp(b"\xff\xd8\xff\xe0\x00\x00\x00\x00\x00\x00")
    assert not utils._is_webp(b"")


# ---------------------------------------------------------------------------
# heterogeneous frames: a multi-frame source need NOT keep one canvas
# ---------------------------------------------------------------------------
def _multi_size_tiff(frames: list[tuple[int, int]]) -> bytes:
    """A multi-page TIFF whose pages carry their OWN geometry.

    Every other animated fixture here is homogeneous: PIL composites GIF and
    APNG frames onto a single canvas (measured: saving 10x10 + 4x30 pages reads
    back as two 10x30 frames). A TIFF is different — each IFD stores its own
    ImageWidth/ImageLength, so `Image.open().size` describes page 0 ONLY and
    `ImageSequence.Iterator` yields pages of differing sizes. That makes it the
    one realistic preview input that can defeat a budget estimate taken from the
    header. `features.check("libtiff")` is True in every Pillow wheel we target.
    """
    from PIL import Image

    pages = [Image.new("RGB", size, (i * 60 % 256, 40, 90)) for i, size in enumerate(frames)]
    buf = io.BytesIO()
    pages[0].save(buf, "TIFF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


def test_animation_budget_refuses_an_oversized_sibling_frame(tmp_path, monkeypatch):
    """BUG FIX regression (per-frame budget).

    The header pre-flight can only see frame 0's canvas, so a multi-page TIFF
    with a tiny first page and an oversized later page slipped through: the
    guard was called with (4, 4, 2) while PIL then materialised a 13000x13000
    page = 169 Mpx = 676 MB of RGBA (measured peak RSS 2,466 MB for a 507 MB
    input). PIL's own decompression-bomb check is no substitute — it only
    WARNS above `MAX_IMAGE_PIXELS` (89 Mpx) and ERRORS above twice that
    (357 Mpx), i.e. 5.6x past the 64 Mpx mirror of webp.rs `MAX_PIXELS`.

    The budget is therefore re-checked per frame inside the walk, from
    `frame.size` (IFD metadata, available before a single pixel is decoded).
    The test shrinks the ceiling instead of allocating the real thing, and
    pins both halves of the contract: the oversized sibling is refused with the
    historical wording and leaves no preview file, while a sibling that merely
    DIFFERS in size (the legitimate multi-page TIFF) still encodes.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"

    # The legitimate case first: heterogeneous but tiny pages must still encode
    # (this is also the pin for the per-frame resize — see the next test).
    mixed = _multi_size_tiff([(30, 20), (12, 40), (7, 7)])
    utils._write_preview_content(str(model), mixed, "image/tiff", "m.tif", "")
    assert out.exists(), "a heterogeneous but small multi-page TIFF is a valid preview"
    with Image.open(io.BytesIO(out.read_bytes())) as img:
        assert img.size == (30, 20), "the muxer opens with frame 0's canvas"
        assert getattr(img, "n_frames", 1) == 3
    out.unlink()

    # The refused case: the FIRST page is inside the (shrunk) ceiling, a LATER
    # page is not. The header pre-flight passes; the per-frame check must fire.
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 1000)
    content = _multi_size_tiff([(4, 4), (60, 60)])  # 16 px, then 3600 px
    with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image") as exc:
        utils._write_preview_content(str(model), content, "image/tiff", "m.tif", "")
    assert "codec ceiling" in str(exc.value), str(exc.value)
    assert not out.exists(), "a refused animation must not leave a preview behind"


def test_animation_frame_is_resized_to_the_muxer_canvas(tmp_path):
    """Every walked frame is normalised to the canvas the muxer opens with.

    `webp_encode_animation` requires each frame to be exactly `w*h*4` bytes, so
    dropping the `resize(canvas)` step turns a legitimate multi-page TIFF (pages
    of differing geometry) into a `BufferMismatch` — the whole preview is lost
    with the historical "Unsupported or corrupt preview image" wording. The
    per-frame canvas guard above cannot substitute for it: it refuses what is
    too BIG, this shrinks what merely DIFFERS.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    # first page smallest on purpose: the canvas is frame 0's, so pages 1-2 are
    # the ones that need the resize
    content = _multi_size_tiff([(8, 6), (40, 11), (3, 3)])
    utils._write_preview_content(str(model), content, "image/tiff", "m.tif", "")
    out = (tmp_path / "m.webp").read_bytes()
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (8, 6), "the canvas is frame 0's geometry, not the largest page"
        assert getattr(img, "n_frames", 1) == 3


def test_animation_output_dimensions_come_from_the_canvas(tmp_path):
    """The re-muxed animation keeps the source CANVAS (width x height, in that
    order). Frame count, durations, loop count and ICC were all pinned; the
    geometry was not — and a transposed canvas (`w, h = canvas[::-1]`) still
    produces a correctly sized RGBA buffer (`w*h*4 == h*w*4`), so it sails
    through every length check in `encode_animation` and silently ships a
    rotated preview. Pin it on both animation legs.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out_path = tmp_path / "m.webp"
    # deliberately non-square: a square canvas cannot tell (w, h) from (h, w)
    frames = [Image.new("RGB", (32, 11), c) for c in [(255, 0, 0), (0, 0, 255)]]

    def remux(content: bytes, content_type: str, name: str) -> tuple[int, int]:
        if out_path.exists():
            out_path.unlink()
        utils._write_preview_content(str(model), content, content_type, name, "")
        with Image.open(io.BytesIO(out_path.read_bytes())) as img:
            return img.size

    gif = io.BytesIO()
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    assert remux(gif.getvalue(), "image/gif", "a.gif") == (32, 11), "the PIL-walked leg"

    webp = io.BytesIO()
    frames[0].save(webp, "WEBP", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    assert remux(webp.getvalue(), "image/webp", "a.webp") == (32, 11), "the native decode leg"


def test_animation_icc_survives_the_pil_walked_leg(tmp_path):
    """The animation ICCP contract has TWO producers: `webp_decode_animation`
    (animated WebP input — pinned by test_animation_icc_profile_is_preserved)
    and `image.info["icc_profile"]` on the PIL-walked leg (GIF / APNG / TIFF).
    The second one was unpinned: hardcoding `icc = b""` there kept the whole
    suite green while silently dropping colour management from every
    wide-gamut animated PNG preview.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    icc = b"audit-icc-profile-payload-for-the-pil-leg"
    frames = [Image.new("RGB", (14, 11), c) for c in [(200, 10, 10), (10, 200, 10)]]
    buf = io.BytesIO()
    # APNG (not GIF): Pillow's GIF writer cannot carry an ICC profile, the APNG
    # one can — and `image.info["icc_profile"]` is read AFTER the frame walk,
    # exactly like the loop count.
    frames[0].save(
        buf,
        "PNG",
        save_all=True,
        append_images=frames[1:],
        duration=[30, 40],
        loop=0,
        icc_profile=icc,
    )
    content = buf.getvalue()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/png", "anim.png", "")
    out = (tmp_path / "m.webp").read_bytes()
    assert _webp_iccp(out) == icc, "the PIL-walked animation leg must forward the source ICCP"
    assert _webp_anmf_durations(out) == [30, 40], "durations intact alongside the ICC"


def test_animation_budget_counts_rgba_bytes_and_exact_boundaries(monkeypatch, tmp_path):
    """The budget's two arithmetic/boundary contracts, both of which a probe
    could mutate without failing anything:

    * the retained total is measured in RGBA BYTES (`pixels * 4 * n_frames`) —
      dropping the `* 4` silently quadruples the real ceiling while every
      monkeypatched-constant test still fires;
    * both branches refuse strictly ABOVE the cap (`>`), matching webp.rs
      `guard_canvas` and zenwebp's `Limits`, so a source that lands exactly on
      a cap still encodes.
    """
    _require_native()
    utils = import_ext("utils")

    assert utils._MAX_ANIMATION_FRAME_PIXELS == 64 * 1024 * 1024
    assert utils._MAX_ANIMATION_RGBA_BYTES == 1024 * 1024 * 1024

    # exact arithmetic, straight from the function under test
    utils._guard_animation_budget(10, 10, 1)  # 400 B — trivially inside
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 3)
    with pytest.raises(ValueError, match="codec ceiling"):
        utils._guard_animation_budget(2, 2, 1)  # 4 px > a 3 px ceiling
    utils._guard_animation_budget(1, 3, 1)  # exactly 3 px == ceiling -> allowed
    with pytest.raises(ValueError, match="codec ceiling"):
        utils._guard_animation_budget(2, 3, 1)  # 6 px > ceiling
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 64 * 1024 * 1024)

    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 400)
    utils._guard_animation_budget(10, 10, 1)  # 10*10*4*1 = 400 == cap -> allowed
    with pytest.raises(ValueError, match="animation too large"):
        utils._guard_animation_budget(10, 10, 2)  # 10*10*4*2 = 800 > cap
    # the *4 IS the point: the same 10x10x2 source counts as 200 without it,
    # which sails through this very 400 cap — so this call is the RGBA-factor pin
    with pytest.raises(ValueError, match="animation too large"):
        utils._guard_animation_budget(10, 10, 2)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", 1024 * 1024 * 1024)


# ---------------------------------------------------------------------------
# zero-duration animation frames: ONE policy for both legs
# ---------------------------------------------------------------------------
def test_animated_webp_zero_duration_frames_use_the_documented_100ms(tmp_path):
    """BUG FIX regression (zero-duration frames on the native leg).

    A WebP ANMF Frame Duration of 0 means "as fast as possible", and the WebP
    container spec leaves its interpretation to the implementation: "the
    interpretation of the Frame Duration of 0 (and often <= 10) is defined by
    the implementation. Many tools and browsers assign a minimum duration
    similar to GIF" (doc/webp-container-spec.txt, 'ANMF' Chunk). The GIF/APNG
    leg already mapped a falsy duration onto the 100 ms browser convention;
    the animated-WebP leg passed the native decoder's verbatim 0 straight to
    the muxer, which floors it at **1 ms** — so a legal 0-duration animated
    WebP preview played at ~1000 fps while the identical GIF preview played at
    10 fps. Both legs now share `_DEFAULT_FRAME_DURATION_MS`.

    A NONZERO source duration is still preserved verbatim (including the
    sub-10 ms values a 60 fps+ export legitimately carries): only the
    implementation-defined 0 is mapped.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    def webp(durations: list[int]) -> bytes:
        frames = [Image.new("RGB", (20, 16), (i * 40 % 256, 90, 130)) for i in range(len(durations))]
        buf = io.BytesIO()
        frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=durations, loop=0)
        return buf.getvalue()

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"

    def remux(durations: list[int]) -> list[int]:
        if out.exists():
            out.unlink()
        utils._write_preview_content(str(model), webp(durations), "image/webp", "anim.webp", "")
        return _webp_anmf_durations(out.read_bytes())

    assert utils._DEFAULT_FRAME_DURATION_MS == 100, "the documented browser/GIF convention"
    # every frame 0 -> the convention, not the encoder's 1 ms floor
    assert remux([0, 0, 0]) == [100, 100, 100], "a 0-duration WebP frame must not reach the 1 ms floor"
    # a mixed animation keeps its real timings and only normalises the zeros
    assert remux([0, 0, 200]) == [100, 100, 200]
    # nonzero durations survive EXACTLY, including sub-10 ms ones
    assert remux([40, 60, 250]) == [40, 60, 250]
    assert remux([1, 5, 10]) == [1, 5, 10], "only the implementation-defined 0 is remapped"

    # the GIF leg of the SAME pipeline agrees (one policy, not two)
    gif_frames = [Image.new("RGB", (20, 16), (i * 40 % 256, 90, 130)) for i in range(3)]
    gif_buf = io.BytesIO()
    gif_frames[0].save(gif_buf, "GIF", save_all=True, append_images=gif_frames[1:], duration=[0, 0, 0], loop=0)
    if out.exists():
        out.unlink()
    utils._write_preview_content(str(model), gif_buf.getvalue(), "image/gif", "anim.gif", "")
    assert _webp_anmf_durations(out.read_bytes()) == [100, 100, 100], "both legs share the zero-duration policy"


def test_native_encoder_floor_is_1ms_which_is_why_the_mapping_exists(tmp_path):
    """The Rust muxer floors a 0 duration at 1 ms (`znn-codec/src/webp.rs`:
    `MIN_FRAME_DURATION_MS`, applied by `frame_duration_ms`), so the Python
    layer's mapping is load-bearing:
    dropping it silently produces 1 ms frames instead of failing loudly. This
    pins the native half of that junction through the prebuilt core."""
    native = _require_native()
    mm = native.core_if_enabled()
    rgba = bytes([200, 30, 30, 255] * (12 * 10))
    frames = [rgba, rgba, rgba]
    out = mm.webp_encode_animation(frames, 12, 10, [0, 0, 0], 0, b"", 80.0, 4, False)
    assert _webp_anmf_durations(out) == [1, 1, 1], "the muxer floor is 1 ms — see _DEFAULT_FRAME_DURATION_MS"
    assert _webp_anmf_durations(mm.webp_encode_animation(frames, 12, 10, [0, 7, 250], 0, b"", 80.0, 4, False)) == [
        1,
        7,
        250,
    ]


def test_animation_budget_boundaries_are_exact_through_the_writer(tmp_path, monkeypatch):
    """The budget's exact-boundary semantics measured END TO END, and the
    retained-total RGBA factor at a value the direct-call pin cannot reach.

    `test_animation_budget_counts_rgba_bytes_and_exact_boundaries` calls
    `_guard_animation_budget` directly with cap 400 / source 10x10x2 (800 B).
    That catches the factor collapsing to 1 (200 B, under the cap) but NOT a
    factor of 3 (600 B — still over 400, so it raises and the assertion passes)
    or 8. This test pins the boundary at `total == cap` (must PASS) and
    `total == cap - 1` (must REFUSE) through `_write_preview_content`, which is
    exactly the pair that separates 4 from 3 and from 8, and it pins `>` (not
    `>=`) on both ceilings: a source landing exactly on a cap is legal.

    Fixture: a 24x18 GIF of 3 frames -> 432 px per frame, retained RGBA
    432 * 4 * 3 = 5184 B.
    """
    _require_native()
    utils = import_ext("utils")

    content = _tiny_animated_gif(n_frames=3, size=(24, 18))
    frame_pixels = 24 * 18
    rgba_total = frame_pixels * 4 * 3
    assert rgba_total == 5184

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"

    def encode(frame_cap: int, total_cap: int) -> None:
        if out.exists():
            out.unlink()
        monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", frame_cap)
        monkeypatch.setattr(utils, "_MAX_ANIMATION_RGBA_BYTES", total_cap)
        utils._write_preview_content(str(model), content, "image/gif", "anim.gif", "")

    def refuse(frame_cap: int, total_cap: int, needle: str) -> None:
        with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image") as exc:
            encode(frame_cap, total_cap)
        assert needle in str(exc.value), str(exc.value)
        assert not out.exists(), "a refused animation must not leave a preview behind"

    huge = 1024 * 1024 * 1024
    # per-frame canvas: exactly at the ceiling passes, one pixel under refuses
    encode(frame_cap=frame_pixels, total_cap=huge)
    assert out.exists(), "a canvas exactly at the per-frame ceiling is legal"
    refuse(frame_cap=frame_pixels - 1, total_cap=huge, needle="codec ceiling")
    # retained RGBA total: exactly at the budget passes, one byte under refuses
    encode(frame_cap=huge, total_cap=rgba_total)
    assert out.exists(), "an expansion exactly at the retained budget is legal"
    refuse(frame_cap=huge, total_cap=rgba_total - 1, needle="animation too large")
    # sanity: the real budgets encode the same file
    encode(frame_cap=64 * 1024 * 1024, total_cap=1024 * 1024 * 1024)
    assert out.exists()


def test_animation_pixels_keep_the_source_orientation(tmp_path):
    """The re-muxed frames carry the source's PIXELS in the source's
    orientation — not a transposition of them.

    `test_animation_output_dimensions_come_from_the_canvas` pins the container
    geometry and names the threat ("silently ships a rotated preview"), but its
    frames are SOLID colours, and a solid block resized to a transposed canvas
    is still that same solid block: the mutant below kept the declared size
    `(32, 11)` correct, kept every length check happy (`w*h*4 == h*w*4`) and
    shipped a preview whose pixels were rotated — with the whole suite green.

    Normalising every frame to the muxer canvas is therefore only half of the
    geometry contract; the other half is WHICH pixels land where. A horizontal
    gradient separates the two: read in the right orientation the mid row gets
    clearly darker towards the left, and a transposed buffer turns it into
    repeating bands. Measured 2026-12-14: real `+113.9` mean-R difference
    between the halves, transposed `-26.2` — the threshold below sits far
    inside that gap, so lossy-encode noise cannot flip it.

    Mutation this catches: normalising frames to a transposed canvas
    (`canvas = (image.size[1], image.size[0])`) while handing the muxer the
    un-transposed `w, h`.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    width, height = 32, 11  # deliberately non-square

    def gradient(phase: int) -> Image.Image:
        img = Image.new("RGB", (width, height))
        pixels = img.load()
        for y in range(height):
            for x in range(width):
                pixels[x, y] = ((x * 7 + phase) % 256, (y * 22 + phase) % 256, (x + y + phase) % 256)
        return img

    frames = [gradient(0), gradient(120)]
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out_path = tmp_path / "m.webp"

    def mid_row_red_balance(content: bytes, content_type: str, name: str) -> float:
        """mean(R) of the right half minus mean(R) of the left half, frame 0.

        Strongly positive for the source orientation (the gradient brightens
        towards the right), near zero once the buffer is transposed.
        """
        if out_path.exists():
            out_path.unlink()
        utils._write_preview_content(str(model), content, content_type, name, "")
        with Image.open(io.BytesIO(out_path.read_bytes())) as img:
            assert img.size == (width, height), "the container geometry is the other test's contract"
            img.seek(0)
            pixels = img.convert("RGB").load()
            row = height // 2
            left = [pixels[x, row][0] for x in range(width // 2)]
            right = [pixels[x, row][0] for x in range(width // 2, width)]
            return sum(right) / len(right) - sum(left) / len(left)

    gif = io.BytesIO()
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    assert mid_row_red_balance(gif.getvalue(), "image/gif", "a.gif") > 60, "the PIL-walked leg"

    webp = io.BytesIO()
    frames[0].save(webp, "WEBP", save_all=True, append_images=frames[1:], duration=[50, 60], loop=0)
    assert mid_row_red_balance(webp.getvalue(), "image/webp", "a.webp") > 60, "the native decode leg"


# ---------------------------------------------------------------------------
# which decoder actually runs, and the loop default
# ---------------------------------------------------------------------------
def _spy_on_native(utils, monkeypatch):
    """Wrap the real core so every native entry point the pipeline calls is recorded.

    `_write_preview_content` obtains the core through `utils._native_core()`, so
    swapping that one function instruments the whole pipeline without touching
    the prebuilt module. Returns `(spy, calls)`.
    """
    real = utils._native_core()
    assert real is not None, "the caller must have required the native core"
    calls: list[str] = []

    class _Spy:
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            attr = getattr(real, name)
            if not callable(attr):
                return attr

            def wrapper(*args, **kwargs):
                calls.append(name)
                return attr(*args, **kwargs)

            return wrapper

    monkeypatch.setattr(utils, "_native_core", lambda: _Spy())
    return calls


def _webp_vp8x_flags(data: bytes) -> int | None:
    """The VP8X flags byte (`None` when the container has no VP8X chunk).

    Bit 4 (0x10) is the ALPHA flag and bit 1 (0x02) the ANIMATION flag
    (zenwebp's own `decoder/extended.rs`: ICC 0x20 / ALPHA 0x10 / EXIF 0x08 /
    XMP 0x04 / ANIMATION 0x02). The ALPHA bit is what decides whether
    `decode_animation` receives RGBA (4 B/px) or RGB (3 B/px) frames.
    """
    for fourcc, payload in _webp_chunks(data):
        if fourcc == b"VP8X" and payload:
            return payload[0]
    return None


def test_a_still_webp_input_is_decoded_by_the_native_codec(tmp_path, monkeypatch):
    """The still leg's decoder choice is pinned at the junction, not by outcome.

    `py/utils.py::_encode_preview_webp_native` decodes a WebP input with
    zenwebp (`mm.webp_decode`) and anything else with PIL. Measured: forcing
    the WebP branch off (`if False:`) left the WHOLE suite green — PIL can also
    decode WebP, and the two produce the same dimensions, so the existing
    "a WebP input round-trips" test cannot tell which decoder ran.

    That is not a cosmetic question. The native decoder is the leg that applies
    webp.rs `guard_canvas` (64 Mpx) BEFORE a single pixel is allocated; routed
    through PIL, an oversized WebP is materialised as RGBA first (PIL's own
    decompression-bomb check only ERRORS above 178,956,970 px and merely warns
    above 89,478,485 px) and is refused only afterwards by the encoder. So the
    branch decides whether a hostile canvas costs 0 bytes or up to ~680 MB.
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    webp_in = io.BytesIO()
    Image.open(io.BytesIO(_gradient_png(48, 36))).save(webp_in, "WEBP")
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")

    # WebP input -> the native decoder runs, and it runs on the input bytes.
    calls = _spy_on_native(utils, monkeypatch)
    utils._write_preview_content(str(model), webp_in.getvalue(), "image/webp", "src.webp", "")
    assert "webp_decode" in calls, f"a WebP input must be decoded by zenwebp, native calls: {calls}"
    assert "webp_encode" in calls, calls
    assert (tmp_path / "m.webp").read_bytes()[:12][8:12] == b"WEBP"

    # PNG input -> PIL decodes, so the native decoder must NOT be called.
    (tmp_path / "m.webp").unlink()
    calls = _spy_on_native(utils, monkeypatch)
    utils._write_preview_content(str(model), _gradient_png(48, 36), "image/png", "src.png", "")
    assert "webp_decode" not in calls, f"only WebP input goes to zenwebp, native calls: {calls}"
    assert "webp_encode" in calls, calls


def test_an_opaque_animated_webp_keeps_its_colours(tmp_path):
    """An OPAQUE animated WebP preview survives the pipeline with its colours.

    The realistic hub shape: an animated WebP with no alpha channel. Its VP8X
    carries no ALPHA flag, so zenwebp composites every frame to RGB (3 B/px) and
    `znn-codec::webp::decode_animation` has to normalise to RGBA before the
    pixels cross into Python. Measured: the whole suite stayed green with that
    normalisation deleted, channel-swapped (R<->B, G<->B) and with the alpha
    written as 0 — every one of those ships a wrongly coloured or fully
    transparent model preview.

    This is the Python half of the junction (the byte-exact mapping is pinned on
    the Rust side by `decode_animation_normalises_an_opaque_webp_to_rgba`); what
    is pinned here is that the COLOURS, the frame count and the durations all
    still come out right after decode -> re-encode.
    """
    native = _require_native()
    utils = import_ext("utils")
    from PIL import Image

    colours = [(210, 25, 30), (25, 205, 35), (30, 35, 215)]
    frames = [Image.new("RGB", (24, 18), c) for c in colours]
    buf = io.BytesIO()
    frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=[120, 130, 140], loop=0)
    content = buf.getvalue()

    # precondition: the fixture really is the opaque shape (VP8X ALPHA flag
    # clear), i.e. the leg under test is the one that runs. PIL keeps RGB frames
    # as RGB for animation, so an ordinary hub-style animated WebP is exactly
    # this — measured: flags = 0b00000010 (ANIMATION only).
    flags = _webp_vp8x_flags(content)
    assert flags is not None and flags & 0x02, f"the fixture must be animated, VP8X flags = {flags:#010b}"
    assert not flags & 0x10, f"the fixture must carry no alpha, VP8X flags = {flags:#010b}"

    mm = native.core_if_enabled()
    in_frames, in_w, in_h, in_durations, _in_loop, _in_icc = mm.webp_decode_animation(content)
    assert (in_w, in_h) == (24, 18) and len(in_frames) == 3
    assert all(f[3] == 255 for f in in_frames), "the RGB leg must synthesise an opaque alpha"
    assert in_durations == [120, 130, 140]

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    utils._write_preview_content(str(model), content, "image/webp", "anim.webp", "")
    out = (tmp_path / "m.webp").read_bytes()

    assert _webp_anmf_durations(out) == [120, 130, 140], "durations survive the opaque round trip"
    out_frames, w, h, _durations, _loop, _icc = mm.webp_decode_animation(out)
    assert (w, h) == (24, 18)
    assert len(out_frames) == 3, "the animation must not be flattened"
    for index, (frame, want) in enumerate(zip(out_frames, colours, strict=True)):
        r, g, b, a = frame[0], frame[1], frame[2], frame[3]
        assert a == 255, f"frame {index} came back transparent (alpha {a})"
        assert abs(r - want[0]) < 24 and abs(g - want[1]) < 24 and abs(b - want[2]) < 24, (
            f"frame {index} pixel 0 is ({r}, {g}, {b}), expected ~{want} — "
            "a channel swap in the RGB->RGBA normalisation lands here"
        )


def test_an_animation_without_loop_metadata_keeps_looping_forever(tmp_path):
    """A multi-frame source that carries NO loop count stays an infinite loop.

    `image.info.get("loop", 0)`'s default is the whole contract for sources PIL
    reports no loop for: a GIF saved without the Netscape extension (measured:
    PIL then exposes no `loop` key at all) and a multi-page TIFF, which has no
    animation concept. 0 is WebP's "forever" and PIL's, so the re-muxed preview
    loops. Measured: changing the default to 1 survived the suite — every other
    animation fixture passes `loop=` explicitly — and would silently turn those
    previews into play-once files.

    (A play-once GIF is a real thing; mapping an absent count onto "once" is a
    behaviour change this stage deliberately does NOT make — the same stance
    `_DEFAULT_FRAME_DURATION_MS` takes for non-zero source durations. Pinned
    here so the choice cannot drift unnoticed.)
    """
    _require_native()
    utils = import_ext("utils")
    from PIL import Image

    frames = [Image.new("RGB", (16, 12), c) for c in [(200, 20, 20), (20, 200, 20), (20, 20, 200)]]
    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"

    def gif(loop) -> bytes:
        buf = io.BytesIO()
        kwargs = {"duration": [111, 222, 333]}
        if loop is not None:
            kwargs["loop"] = loop
        frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], **kwargs)
        data = buf.getvalue()
        # the fixture precondition: PIL really does hide the key when omitted
        with Image.open(io.BytesIO(data)) as opened:
            assert ("loop" in opened.info) == (loop is not None), opened.info
        return data

    def remux(content: bytes) -> int | None:
        if out.exists():
            out.unlink()
        utils._write_preview_content(str(model), content, "image/gif", "anim.gif", "")
        return _webp_anim_loop_count(out.read_bytes())

    assert remux(gif(None)) == 0, "an absent loop count means forever, not 'play once'"
    assert remux(gif(0)) == 0, "an explicit forever stays forever"
    assert remux(gif(2)) == 2, "a finite count still survives"


def test_a_still_source_is_refused_before_pil_materialises_it(tmp_path, monkeypatch):
    """BUG FIX regression (the still leg had no canvas pre-flight).

    The animation branch refuses an over-ceiling canvas BEFORE materialising it,
    but the still branch converted to RGBA first and let `encode_still`'s own
    guard fire afterwards. PIL's decompression-bomb check is no substitute: it
    merely WARNS above 89 478 485 px and only ERRORS above twice that — four
    times this module's 64 Mpx codec ceiling. Measured with a 10 000 x 10 000 px
    PNG (315 709 B on disk, a solid fill):

        without the pre-flight  peak RSS 42 MB -> 1 572 MB, then refused
        with    the pre-flight  peak RSS 42 MB ->    45 MB, refused

    i.e. a ~4 850x memory amplification of the uncapped preview fetch, for an
    image that is rejected either way. The refusal contract is unchanged
    (historical RuntimeError wording, nothing left on disk); only the peak and
    the inner message differ, so this pins the JUNCTION — the encoder must not
    be reached at all — the way `test_a_still_webp_input_is_decoded_by_the_native_codec`
    pins the decoder choice.
    """
    _require_native()
    utils = import_ext("utils")

    model = tmp_path / "m.safetensors"
    model.write_bytes(b"x")
    out = tmp_path / "m.webp"
    still = _gradient_png(24, 18)

    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 10)
    calls = _spy_on_native(utils, monkeypatch)
    with pytest.raises(RuntimeError, match="Unsupported or corrupt preview image") as exc:
        utils._write_preview_content(str(model), still, "image/png", "still.png", "")
    assert "codec ceiling" in str(exc.value), str(exc.value)
    assert not calls, f"the refusal must happen before the encoder is reached: {calls}"
    assert not out.exists(), "a refused still must not leave a preview behind"

    # the real ceiling restores the encode, and a canvas of exactly the ceiling
    # is legal (the guard is exclusive, like webp.rs `MAX_PIXELS`)
    monkeypatch.setattr(utils, "_MAX_ANIMATION_FRAME_PIXELS", 64 * 1024 * 1024)
    utils._write_preview_content(str(model), still, "image/png", "still.png", "")
    assert out.exists()
    assert utils._guard_animation_budget(8192, 8192, 1) is None, "exactly MAX_PIXELS stays legal"
