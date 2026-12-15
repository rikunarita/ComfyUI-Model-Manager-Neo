//! preview WebP codec — the preview **WebP** codec.
//!
//! A thin, adversarial-input-hardened wrapper over [`zenwebp`] (the pure-Rust
//! VP8/VP8L codec). The preview pipeline in `py/utils.py` decodes an incoming
//! image (PIL for PNG/JPEG/GIF/BMP, this module for WebP) into an RGBA buffer
//! and re-encodes it as WebP; animated sources keep their frames through
//! [`encode_animation`]. Everything here is pure Rust (`znn-codec` denies
//! `unsafe_code`; zenwebp is `forbid(unsafe_code)` + upstream-fuzzed), so the
//! only soundness surface is *resource exhaustion* — every entry point guards
//! the canvas dimensions and the pixel count BEFORE allocating, and every
//! zenwebp error is mapped to [`WebpError`] (never a panic).
//!
//! [`decode_still`] is the `ASan` fuzz target (`webp_decode`): hostile WebP bytes
//! must always come back as `Err`, never a panic and never an allocation beyond
//! the input's own scale.
//!
//! Licence: zenwebp is **AGPL-3.0-only OR LicenseRef-Imazen-Commercial**. This
//! extension is GPL-3.0-only, so it is used under the AGPL-3.0 terms (AGPLv3
//! §13 explicitly permits combining with GPLv3 works) — see `native/NOTICE`,
//! the READMEs' Credits sections.

use zenwebp::{EncodeRequest, EncoderConfig, ImageInfo, PixelLayout, decoder::LoopCount};

/// zenwebp's own canvas ceiling (both [`decode_still`] and [`encode_still`]
/// reject anything larger; a hostile header claiming a gigantic canvas is
/// refused here BEFORE any `w * h * 4` allocation).
const MAX_DIMENSION: u32 = 16384;

/// Pixel-count ceiling. Previews are model thumbnails (rarely above ~4k×4k);
/// 64 Mpx (a 8192×8192 canvas = 256 MB of RGBA) is generous for a preview and
/// bounds a hostile decode to well inside the fuzz `rss_limit`.
const MAX_PIXELS: u64 = 64 * 1024 * 1024;

/// RGBA bytes per pixel (the only layout this module crosses the boundary in).
const BPP: usize = 4;

/// Longest display time one animation frame can express.
///
/// The WebP `ANMF` chunk stores `Duration` as **24 bits** (1 ms units), so
/// `0x00FF_FFFF` ms is the ceiling. zenwebp enforces it by *rejecting* the
/// frame outright (`mux::assemble::push_frame` ->
/// `MuxError::FrameDurationTooLarge`), and one rejected frame fails the whole
/// `AnimationEncoder` — i.e. the entire preview is lost and `py/utils.py`
/// reports it as "Unsupported or corrupt preview image".
///
/// That is reachable with perfectly legal input: an APNG `fcTL` delay is
/// `delay_num / delay_den * 1000` with **two u16 fields**, so Pillow 13 reports
/// up to `65535 / 1 * 1000 = 65,535,000 ms` (measured: an APNG written with a
/// 16,778,000 ms per-frame delay — `delay_num=16778, delay_den=1` — already
/// failed the encode). Clamping onto the largest expressible value is the same
/// honest mapping [`encode_animation`] applies to `loop_count` (an APNG
/// `num_plays` above the WebP `ANIM` chunk's u16 is clamped to 65535 rather
/// than losing the preview): the preview survives, and an already-in-range
/// duration passes through bit-for-bit, so no input that works today changes.
const MAX_FRAME_DURATION_MS: u32 = 0x00FF_FFFF;

/// Presentational floor of one frame: a 0 ms duration would be a ~1000 fps
/// runaway, so the encoder's own floor is 1 ms.
///
/// `py/utils.py` maps a zero source duration onto its documented 100 ms
/// browser convention before calling in (`_DEFAULT_FRAME_DURATION_MS`); this
/// floor is the last line of defence for any other caller.
const MIN_FRAME_DURATION_MS: u32 = 1;

/// Duration used when the caller supplied fewer entries than there are frames.
const DEFAULT_FRAME_DURATION_MS: u32 = 100;

/// Map one requested frame duration onto the WebP container's domain.
///
/// See [`MAX_FRAME_DURATION_MS`] — this is the single place the 24-bit `ANMF`
/// ceiling is applied, so both the cumulative timestamp walk and `finalize`'s
/// last-frame duration obey it.
fn frame_duration_ms(requested: u32) -> u32 {
    requested.clamp(MIN_FRAME_DURATION_MS, MAX_FRAME_DURATION_MS)
}

/// Encoder knobs. The defaults mirror PIL's `Image.save(..., "WEBP")` closely
/// enough that the pre/post-preview WebP preview sizes land in the same band (the pytest
/// parity gate is "same dimensions, decodable, size within a tolerance", not
/// byte-identity — the encoders differ).
#[derive(Debug, Clone, Copy)]
pub struct WebpEncodeOpts {
    /// Lossy quality (0.0..=100.0) / lossless effort hint.
    pub quality: f32,
    /// Compression method (0 = fast ..= 6 = slowest/smallest).
    pub method: u8,
    /// Lossless (VP8L) instead of lossy (VP8).
    pub lossless: bool,
}

impl Default for WebpEncodeOpts {
    fn default() -> Self {
        Self {
            quality: 80.0,
            method: 4,
            lossless: false,
        }
    }
}

/// Every failure mode of the preview WebP codec (mapped to a Python
/// `RuntimeError` by `mm-core`; `py/utils.py` wraps it in the historical
/// "Unsupported or corrupt preview image" wording — the download-completion
/// path warns and skips such a preview, the editor path surfaces it; the
/// PIL re-encode fallback was retired with the `MM_NATIVE` switch).
#[derive(thiserror::Error, Debug)]
pub enum WebpError {
    /// zenwebp could not decode the input (corrupt / truncated / unsupported).
    #[error("webp decode failed: {0}")]
    Decode(String),
    /// zenwebp could not encode the pixels.
    #[error("webp encode failed: {0}")]
    Encode(String),
    /// The canvas is empty or beyond the dimension / pixel ceilings.
    #[error("webp canvas out of range: {0}")]
    Canvas(String),
    /// An RGBA buffer's length is not exactly `w * h * 4`.
    #[error("webp buffer length {got} != {w}x{h}x4 = {expected}")]
    BufferMismatch {
        got: usize,
        expected: usize,
        w: u32,
        h: u32,
    },
    /// No frames were supplied to the animation encoder.
    #[error("webp animation needs at least one frame")]
    NoFrames,
}

/// Reject an empty / oversized canvas before any pixel allocation.
fn guard_canvas(w: u32, h: u32) -> Result<(), WebpError> {
    if w == 0 || h == 0 || w > MAX_DIMENSION || h > MAX_DIMENSION {
        return Err(WebpError::Canvas(format!(
            "{w}x{h} outside 1..={MAX_DIMENSION}"
        )));
    }
    let pixels = u64::from(w) * u64::from(h);
    if pixels > MAX_PIXELS {
        return Err(WebpError::Canvas(format!(
            "{w}x{h} = {pixels} px > {MAX_PIXELS}"
        )));
    }
    Ok(())
}

/// The exact RGBA byte count of a `w × h` canvas (checked — an overflow here
/// would be a hostile-input bug, not a wrap).
fn rgba_len(w: u32, h: u32) -> Result<usize, WebpError> {
    (w as usize)
        .checked_mul(h as usize)
        .and_then(|n| n.checked_mul(BPP))
        .ok_or_else(|| WebpError::Canvas(format!("{w}x{h} overflows usize")))
}

/// Decode the first frame of a WebP into RGBA.
///
/// Returns `(rgba, width, height, icc_profile)` — `icc_profile` is empty when
/// the file carries no ICCP chunk. This is the still-image leg of the preview
/// pipeline (a WebP input is decoded here, re-encoded by [`encode_still`]) and
/// the **`ASan` fuzz surface**: `data` is treated as fully hostile, so the canvas
/// is validated from the header ([`ImageInfo::from_webp`]) BEFORE any decode
/// allocation, and every zenwebp error becomes [`WebpError::Decode`].
///
/// # Errors
/// [`WebpError::Decode`] on a corrupt / truncated / unsupported bitstream,
/// [`WebpError::Canvas`] on an empty or over-ceiling image,
/// [`WebpError::BufferMismatch`] if zenwebp ever returned a short buffer.
pub fn decode_still(data: &[u8]) -> Result<(Vec<u8>, u32, u32, Vec<u8>), WebpError> {
    // Header probe first: cheap, and it carries the dimensions we guard on plus
    // the ICC profile (decode_rgba does not surface ICC).
    let info = ImageInfo::from_webp(data).map_err(|e| WebpError::Decode(e.to_string()))?;
    guard_canvas(info.width, info.height)?;

    let (rgba, w, h) =
        zenwebp::oneshot::decode_rgba(data).map_err(|e| WebpError::Decode(e.to_string()))?;
    guard_canvas(w, h)?;
    let expected = rgba_len(w, h)?;
    if rgba.len() != expected {
        return Err(WebpError::BufferMismatch {
            got: rgba.len(),
            expected,
            w,
            h,
        });
    }
    Ok((rgba, w, h, info.icc_profile.unwrap_or_default()))
}

/// Every frame of a decoded animated WebP ([`decode_animation`]'s return).
#[derive(Debug, Clone)]
pub struct DecodedAnimation {
    /// Per-frame RGBA canvases (each `width * height * 4` bytes, zenwebp
    /// composites the sub-frames onto the full canvas).
    pub frames: Vec<Vec<u8>>,
    /// Canvas width.
    pub width: u32,
    /// Canvas height.
    pub height: u32,
    /// Per-frame display duration in milliseconds.
    pub durations_ms: Vec<u32>,
    /// Loop count (0 = forever).
    pub loop_count: u16,
    /// ICC profile (empty when the file carries no ICCP chunk).
    pub icc: Vec<u8>,
}

/// Decode every frame of an animated WebP.
///
/// Returns the frames + geometry + per-frame durations + loop count + ICC (a
/// [`DecodedAnimation`]). This is the WebP-input leg of the animation path: PIL
/// does NOT surface per-frame WebP durations, so an animated WebP preview is
/// decoded here (durations intact) and re-muxed by [`encode_animation`]. Canvas
/// dimensions are guarded from the header before any frame allocation.
///
/// # Errors
/// [`WebpError::Decode`] on a corrupt / non-animated bitstream,
/// [`WebpError::Canvas`] on an over-ceiling canvas, [`WebpError::NoFrames`] on
/// an empty animation, [`WebpError::BufferMismatch`] on a short frame.
pub fn decode_animation(data: &[u8]) -> Result<DecodedAnimation, WebpError> {
    use zenwebp::mux::AnimationDecoder;

    let info = ImageInfo::from_webp(data).map_err(|e| WebpError::Decode(e.to_string()))?;
    guard_canvas(info.width, info.height)?;

    let mut decoder = AnimationDecoder::new(data).map_err(|e| WebpError::Decode(e.to_string()))?;
    let anim = decoder.info();
    let (width, height) = (anim.canvas_width, anim.canvas_height);
    guard_canvas(width, height)?;
    let icc = decoder
        .icc_profile()
        .map_err(|e| WebpError::Decode(e.to_string()))?
        .unwrap_or_default();
    let decoded = decoder
        .decode_all()
        .map_err(|e| WebpError::Decode(e.to_string()))?;
    if decoded.is_empty() {
        return Err(WebpError::NoFrames);
    }
    // zenwebp composites each frame to RGBA (4 B/px) when the animation has
    // alpha and to RGB (3 B/px) when it does not (AnimationDecoder::
    // current_frame_data). Detect the layout from the frame length and
    // normalise to RGBA so `encode_animation` (Rgba8) always gets 4 B/px.
    let pixels = (width as usize)
        .checked_mul(height as usize)
        .ok_or_else(|| WebpError::Canvas(format!("{width}x{height} overflows usize")))?;
    let rgba_expected = pixels
        .checked_mul(BPP)
        .ok_or_else(|| WebpError::Canvas("rgba length overflows usize".to_string()))?;
    let rgb_expected = pixels
        .checked_mul(3)
        .ok_or_else(|| WebpError::Canvas("rgb length overflows usize".to_string()))?;
    let mut frames = Vec::with_capacity(decoded.len());
    let mut durations_ms = Vec::with_capacity(decoded.len());
    for frame in decoded {
        let rgba = match frame.data.len() {
            n if n == rgba_expected => frame.data,
            n if n == rgb_expected => rgb_to_rgba(&frame.data),
            n => {
                return Err(WebpError::BufferMismatch {
                    got: n,
                    expected: rgba_expected,
                    w: width,
                    h: height,
                });
            }
        };
        frames.push(rgba);
        durations_ms.push(frame.duration_ms);
    }
    let loop_count = match anim.loop_count {
        LoopCount::Forever => 0,
        LoopCount::Times(n) => n.get(),
    };
    Ok(DecodedAnimation {
        frames,
        width,
        height,
        durations_ms,
        loop_count,
        icc,
    })
}

/// Expand a packed RGB (3 B/px) buffer to RGBA (4 B/px, opaque alpha).
fn rgb_to_rgba(rgb: &[u8]) -> Vec<u8> {
    let mut rgba = Vec::with_capacity(rgb.len() / 3 * BPP);
    for px in rgb.chunks_exact(3) {
        rgba.extend_from_slice(&[px[0], px[1], px[2], 255]);
    }
    rgba
}

/// Encode an RGBA buffer (`w * h * 4` bytes) into a WebP bitstream.
///
/// The still-image leg of the preview pipeline: PIL (non-WebP input) or
/// [`decode_still`] (WebP input) hands over the pixels, this writes the WebP.
/// A non-empty `icc` is embedded as an ICCP chunk (colour management is NOT
/// applied — pixels pass through in their stored colour space, matching
/// libwebp/PIL).
///
/// # Errors
/// [`WebpError::Canvas`] / [`WebpError::BufferMismatch`] on a bad geometry,
/// [`WebpError::Encode`] if zenwebp rejects the pixels.
pub fn encode_still(
    rgba: &[u8],
    w: u32,
    h: u32,
    icc: &[u8],
    opts: &WebpEncodeOpts,
) -> Result<Vec<u8>, WebpError> {
    guard_canvas(w, h)?;
    let expected = rgba_len(w, h)?;
    if rgba.len() != expected {
        return Err(WebpError::BufferMismatch {
            got: rgba.len(),
            expected,
            w,
            h,
        });
    }
    let config = encoder_config(opts);
    let mut request = EncodeRequest::new(&config, rgba, PixelLayout::Rgba8, w, h);
    if !icc.is_empty() {
        request = request.with_icc_profile(icc);
    }
    request
        .encode()
        .map_err(|e| WebpError::Encode(e.to_string()))
}

/// Encode RGBA frames (each exactly `w * h * 4` bytes) into an **animated**
/// WebP, preserving the per-frame `durations_ms` and the `loop_count`
/// (0 = loop forever, matching PIL's `image.info["loop"]`).
///
/// This is what keeps an animated GIF / animated WebP preview animated instead
/// of freezing it to the first frame (the pre-preview WebP PIL behaviour). Frames are
/// presented by cumulative timestamp; zenwebp derives each frame's duration
/// from the gap to the next (and `finalize` sets the last one).
///
/// Every duration is mapped through [`frame_duration_ms`] first, so the 24-bit
/// `ANMF` ceiling can never fail the assembly (see [`MAX_FRAME_DURATION_MS`]).
///
/// KNOWN LIMITATION, measured: the cumulative timestamp is a `u32` of
/// milliseconds, so an animation whose TOTAL presentation time exceeds
/// 4,294,967,295 ms (49.7 days) saturates and every frame past that point is
/// stored with a 0 ms duration. No container encoding exists for a longer
/// animation in u32 ms, so this degrades gracefully (the preview still plays
/// and still holds every frame) instead of failing. Reaching it needs e.g. 300
/// frames of 16,777,000 ms each — measured 42 trailing 0 ms frames.
///
/// # Errors
/// [`WebpError::NoFrames`] on an empty frame list, [`WebpError::Canvas`] /
/// [`WebpError::BufferMismatch`] on a bad geometry, [`WebpError::Encode`] if
/// zenwebp rejects a frame or the assembly.
pub fn encode_animation(
    frames: &[Vec<u8>],
    w: u32,
    h: u32,
    durations_ms: &[u32],
    loop_count: u16,
    icc: &[u8],
    opts: &WebpEncodeOpts,
) -> Result<Vec<u8>, WebpError> {
    if frames.is_empty() {
        return Err(WebpError::NoFrames);
    }
    guard_canvas(w, h)?;
    let expected = rgba_len(w, h)?;
    for frame in frames {
        if frame.len() != expected {
            return Err(WebpError::BufferMismatch {
                got: frame.len(),
                expected,
                w,
                h,
            });
        }
    }

    let config = zenwebp::mux::AnimationConfig {
        loop_count: LoopCount::from(loop_count),
        ..zenwebp::mux::AnimationConfig::default()
    };
    let mut encoder = zenwebp::mux::AnimationEncoder::new(w, h, config)
        .map_err(|e| WebpError::Encode(e.to_string()))?;
    if !icc.is_empty() {
        encoder.icc_profile(icc.to_vec());
    }
    let enc_config = encoder_config(opts);

    let mut timestamp_ms: u32 = 0;
    for (index, frame) in frames.iter().enumerate() {
        encoder
            .add_frame(frame, PixelLayout::Rgba8, timestamp_ms, &enc_config)
            .map_err(|e| WebpError::Encode(e.to_string()))?;
        // Presentation time of the NEXT frame = this frame's duration away.
        let duration = frame_duration_ms(
            durations_ms
                .get(index)
                .copied()
                .unwrap_or(DEFAULT_FRAME_DURATION_MS),
        );
        timestamp_ms = timestamp_ms.saturating_add(duration);
    }
    let last_duration = frame_duration_ms(
        durations_ms
            .get(frames.len() - 1)
            .copied()
            .unwrap_or(DEFAULT_FRAME_DURATION_MS),
    );
    encoder
        .finalize(last_duration)
        .map_err(|e| WebpError::Encode(e.to_string()))
}

/// Build the runtime-selectable encoder config from our options.
fn encoder_config(opts: &WebpEncodeOpts) -> EncoderConfig {
    let base = if opts.lossless {
        EncoderConfig::new_lossless()
    } else {
        EncoderConfig::new_lossy()
    };
    base.with_quality(opts.quality.clamp(0.0, 100.0))
        .with_method(opts.method.min(6))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn solid(w: u32, h: u32, [r, g, b, a]: [u8; 4]) -> Vec<u8> {
        let mut v = Vec::with_capacity((w * h * 4) as usize);
        for _ in 0..w * h {
            v.extend_from_slice(&[r, g, b, a]);
        }
        v
    }

    #[test]
    fn still_round_trips_and_is_decodable() {
        let opts = WebpEncodeOpts::default();
        let rgba = solid(24, 16, [200, 30, 30, 255]);
        let webp = encode_still(&rgba, 24, 16, &[], &opts).expect("encode");
        // The RIFF/WEBP container magic.
        assert_eq!(&webp[..4], b"RIFF");
        assert_eq!(&webp[8..12], b"WEBP");
        let (back, w, h, icc) = decode_still(&webp).expect("decode");
        assert_eq!((w, h), (24, 16));
        assert_eq!(back.len(), (24 * 16 * 4) as usize);
        assert!(icc.is_empty());
        // Lossy: not byte-identical, but the dominant colour survives.
        let (r, g, b) = (back[0], back[1], back[2]);
        assert!(r > 150 && g < 90 && b < 90, "decoded pixel {r},{g},{b}");
    }

    #[test]
    fn lossless_round_trips_byte_exact() {
        let opts = WebpEncodeOpts {
            lossless: true,
            ..WebpEncodeOpts::default()
        };
        let rgba = solid(8, 8, [1, 2, 3, 255]);
        let webp = encode_still(&rgba, 8, 8, &[], &opts).expect("encode");
        let (back, w, h, _) = decode_still(&webp).expect("decode");
        assert_eq!((w, h), (8, 8));
        assert_eq!(back, rgba, "lossless must be byte-exact");
    }

    #[test]
    fn icc_profile_survives_the_round_trip() {
        let opts = WebpEncodeOpts::default();
        let rgba = solid(8, 8, [10, 20, 30, 255]);
        let icc = b"fake-icc-profile-bytes".to_vec();
        let webp = encode_still(&rgba, 8, 8, &icc, &opts).expect("encode");
        let (_, _, _, back_icc) = decode_still(&webp).expect("decode");
        assert_eq!(back_icc, icc);
    }

    #[test]
    fn encode_rejects_a_mismatched_buffer() {
        let opts = WebpEncodeOpts::default();
        let err = encode_still(&[0u8; 10], 4, 4, &[], &opts).unwrap_err();
        assert!(matches!(err, WebpError::BufferMismatch { .. }), "{err}");
    }

    #[test]
    fn canvas_guards_reject_empty_and_oversized() {
        let opts = WebpEncodeOpts::default();
        assert!(matches!(
            encode_still(&[], 0, 4, &[], &opts).unwrap_err(),
            WebpError::Canvas(_)
        ));
        // 16384 x 16384 = 268 Mpx > MAX_PIXELS, refused before any allocation.
        assert!(matches!(
            encode_still(&[], 16384, 16384, &[], &opts).unwrap_err(),
            WebpError::Canvas(_)
        ));
    }

    #[test]
    fn canvas_guards_are_exclusive_at_both_ceilings() {
        // `guard_canvas` is the module's ONE soundness boundary ("every entry
        // point guards the canvas dimensions and the pixel count BEFORE
        // allocating"), so BOTH ceilings are pinned from BOTH sides — an
        // off-by-one (`>` -> `>=`) would silently reject a legitimate canvas,
        // and the reverse would let a 256 MB allocation through on hostile
        // header bytes. Nothing else in the suite touches the exact boundary:
        // the Python mirror test pins only the MAX_PIXELS *value*.
        // dimension ceiling: 16384 is the WebP format max and inclusive
        assert!(
            guard_canvas(MAX_DIMENSION, 1).is_ok(),
            "{MAX_DIMENSION} wide is legal"
        );
        assert!(
            guard_canvas(1, MAX_DIMENSION).is_ok(),
            "{MAX_DIMENSION} tall is legal"
        );
        assert!(
            matches!(
                guard_canvas(MAX_DIMENSION + 1, 1),
                Err(WebpError::Canvas(_))
            ),
            "one pixel past the dimension ceiling is refused"
        );
        assert!(matches!(guard_canvas(0, 1), Err(WebpError::Canvas(_))));
        assert!(matches!(guard_canvas(1, 0), Err(WebpError::Canvas(_))));
        // ...and the dimension ceiling VALUE is the WebP format maximum, pinned
        // LITERALLY: measured, `MAX_DIMENSION` 16384 -> 16383 survived the suite
        // because every assertion above spells the constant symbolically, so a
        // narrowed ceiling would silently reject legitimate 16384-wide previews.
        assert!(
            guard_canvas(16384, 1).is_ok(),
            "16384 is the WebP format max"
        );
        assert!(
            guard_canvas(1, 16384).is_ok(),
            "and it applies to both axes"
        );
        assert!(
            matches!(guard_canvas(16385, 1), Err(WebpError::Canvas(_))),
            "one pixel past the format max is refused"
        );
        // pixel ceiling: 8192 x 8192 is EXACTLY MAX_PIXELS and stays legal
        assert!(
            guard_canvas(8192, 8192).is_ok(),
            "a canvas of exactly MAX_PIXELS is legal (exclusive ceiling)"
        );
        assert_eq!(
            8192_u64 * 8192,
            MAX_PIXELS,
            "the fixture must sit on the ceiling"
        );
        assert!(
            matches!(guard_canvas(8193, 8192), Err(WebpError::Canvas(_))),
            "one pixel past MAX_PIXELS is refused"
        );
        // rgba_len agrees with the guard and is checked, not wrapping
        assert_eq!(rgba_len(8192, 8192).unwrap(), MAX_PIXELS as usize * BPP);
        assert!(matches!(
            rgba_len(u32::MAX, u32::MAX),
            Err(WebpError::Canvas(_))
        ));
    }

    #[test]
    fn decode_rejects_garbage_without_panicking() {
        for bad in [
            &b""[..],
            &b"RIFF\x00\x00\x00\x00WEBP"[..],
            &b"not a webp at all"[..],
            &b"RIFF\xff\xff\xff\xffWEBPVP8 "[..],
        ] {
            let _ = decode_still(bad); // must return Err, never panic
        }
        assert!(decode_still(b"garbage").is_err());
    }

    #[test]
    fn animation_round_trips_frame_count_and_durations() {
        let opts = WebpEncodeOpts::default();
        let frames = vec![
            solid(12, 10, [255, 0, 0, 255]),
            solid(12, 10, [0, 255, 0, 255]),
            solid(12, 10, [0, 0, 255, 255]),
        ];
        let durations = vec![120u32, 80, 200];
        let webp =
            encode_animation(&frames, 12, 10, &durations, 0, &[], &opts).expect("encode anim");
        assert_eq!(&webp[..4], b"RIFF");

        // Decode it back with zenwebp's animation decoder and check the shape.
        let info = ImageInfo::from_webp(&webp).expect("info");
        assert!(info.has_animation, "output must be an animated WebP");
        assert_eq!(info.frame_count, 3);
        assert_eq!((info.width, info.height), (12, 10));

        let mut decoder = zenwebp::mux::AnimationDecoder::new(&webp).expect("anim decoder");
        let decoded = decoder.decode_all().expect("decode_all");
        assert_eq!(decoded.len(), 3);
        let got: Vec<u32> = decoded.iter().map(|f| f.duration_ms).collect();
        assert_eq!(got, durations, "per-frame durations must be preserved");
    }

    #[test]
    fn animation_rejects_ragged_frames() {
        let opts = WebpEncodeOpts::default();
        let frames = vec![solid(8, 8, [0, 0, 0, 255]), vec![0u8; 10]];
        let err = encode_animation(&frames, 8, 8, &[100, 100], 0, &[], &opts).unwrap_err();
        assert!(matches!(err, WebpError::BufferMismatch { .. }), "{err}");
        assert!(matches!(
            encode_animation(&[], 8, 8, &[], 0, &[], &opts).unwrap_err(),
            WebpError::NoFrames
        ));
    }

    #[test]
    fn decode_animation_returns_frames_durations_and_loop() {
        let opts = WebpEncodeOpts::default();
        let frames = vec![
            solid(10, 8, [255, 0, 0, 255]),
            solid(10, 8, [0, 255, 0, 255]),
        ];
        let durations = vec![50u32, 250];
        let webp = encode_animation(&frames, 10, 8, &durations, 7, &[], &opts).expect("encode");
        let anim = decode_animation(&webp).expect("decode_animation");
        assert_eq!((anim.width, anim.height), (10, 8));
        assert_eq!(anim.frames.len(), 2, "both frames come back");
        assert_eq!(anim.frames[0].len(), (10 * 8 * 4) as usize);
        assert_eq!(
            anim.durations_ms, durations,
            "durations preserved through the round trip"
        );
        assert_eq!(anim.loop_count, 7);
        assert!(anim.icc.is_empty());
    }

    #[test]
    fn animation_icc_profile_survives_the_round_trip() {
        // The Python pipeline reads `icc` from decode_animation and hands it
        // back to encode_animation (py/utils.py::_encode_preview_webp_native);
        // this pins the Rust half of that junction - an animation carrying an
        // ICCP chunk must come back with the same profile bytes.
        let opts = WebpEncodeOpts::default();
        let frames = vec![solid(6, 5, [9, 8, 7, 255]), solid(6, 5, [1, 2, 3, 255])];
        let icc = b"animation-icc-profile-bytes".to_vec();
        let webp = encode_animation(&frames, 6, 5, &[40, 60], 2, &icc, &opts).expect("encode anim");
        let anim = decode_animation(&webp).expect("decode_animation");
        assert_eq!(anim.icc, icc, "ICCP survives the animation round trip");
        assert_eq!(anim.loop_count, 2);
        assert_eq!(anim.durations_ms, vec![40, 60]);
    }

    #[test]
    fn decode_animation_rejects_a_still_webp() {
        // A still (non-animated) WebP is not an animation: decode_animation
        // must come back empty-handed rather than panic.
        let opts = WebpEncodeOpts::default();
        let webp = encode_still(&solid(6, 6, [1, 2, 3, 255]), 6, 6, &[], &opts).expect("encode");
        assert!(decode_animation(&webp).is_err());
    }

    #[test]
    fn animation_durations_floor_zero_and_default_missing_entries() {
        // Two duration rules of the muxer loop, both reachable from the Python
        // preview pipeline and neither pinned before:
        //
        // * `frame_duration_ms`' floor — a 0 duration becomes 1 ms. `py/utils.py`
        //   maps a zero source duration onto its own 100 ms convention BEFORE
        //   calling in (a 1 ms frame is a ~1000 fps runaway), so this floor is
        //   the LAST resort for a caller that did not; `tests/test_webp.py` pins
        //   both halves of that junction.
        // * `unwrap_or(DEFAULT_FRAME_DURATION_MS)` — a SHORT durations list
        //   (fewer entries than frames) defaults the missing ones to 100 ms
        //   instead of silently making every remaining frame a 0/1 ms flash.
        //   `webp_encode_animation` documents exactly this ("a missing entry
        //   defaults to 100 ms").
        let opts = WebpEncodeOpts::default();
        let frames = vec![
            solid(10, 8, [255, 0, 0, 255]),
            solid(10, 8, [0, 255, 0, 255]),
            solid(10, 8, [0, 0, 255, 255]),
        ];

        let zero = encode_animation(&frames, 10, 8, &[0, 0, 0], 0, &[], &opts).expect("encode");
        assert_eq!(
            durations_of(&zero),
            vec![1, 1, 1],
            "a 0 duration floors at 1 ms"
        );

        let mixed = encode_animation(&frames, 10, 8, &[0, 7, 250], 0, &[], &opts).expect("encode");
        assert_eq!(
            durations_of(&mixed),
            vec![1, 7, 250],
            "only the zero is floored"
        );

        let short = encode_animation(&frames, 10, 8, &[120], 0, &[], &opts).expect("encode");
        assert_eq!(
            durations_of(&short),
            vec![120, 100, 100],
            "a missing entry defaults to the documented 100 ms"
        );

        let empty = encode_animation(&frames, 10, 8, &[], 0, &[], &opts).expect("encode");
        assert_eq!(durations_of(&empty), vec![100, 100, 100]);
    }

    #[test]
    fn encode_animation_clamps_a_duration_beyond_the_24_bit_anmf_field() {
        // THE BUG: the WebP ANMF `Duration` field is 24 bits and zenwebp
        // REJECTS a larger value (`MuxError::FrameDurationTooLarge`), so ONE
        // inexpressible frame failed the whole assembly. py/utils.py turned that
        // into "Unsupported or corrupt preview image" and the preview was lost.
        //
        // Legal input reaches it: an APNG fcTL delay is `delay_num / delay_den
        // * 1000` over two u16 fields, so Pillow reports up to 65,535,000 ms.
        // Measured before the fix, through the production preview path:
        //   16,778,000 ms -> RuntimeError: webp encode failed: Frame duration
        //       16778000 ms exceeds the 24-bit ANMF field (max 16777215)
        //   65,535,000 ms -> same failure
        // The same failure class the loop_count clamp on the Python side exists
        // for; 0xFFFFFF is the longest frame a WebP can express, so clamping is
        // the honest mapping (the sibling test below proves an in-range
        // duration is untouched, i.e. no input that worked before changes).
        let opts = WebpEncodeOpts::default();
        let frames = vec![
            solid(10, 8, [255, 0, 0, 255]),
            solid(10, 8, [0, 255, 0, 255]),
            solid(10, 8, [0, 0, 255, 255]),
        ];

        // A middle frame too long: the derived gap must clamp, not fail.
        let middle = encode_animation(&frames, 10, 8, &[100, 65_535_000, 100], 0, &[], &opts)
            .expect("an inexpressible duration must clamp, not lose the preview");
        assert_eq!(
            durations_of(&middle),
            vec![100, MAX_FRAME_DURATION_MS, 100],
            "the over-long frame clamps onto the ANMF ceiling"
        );

        // THE LAST FRAME goes through `finalize`, a separate call site of the
        // same ceiling — pinning only the loop above would leave it open.
        let last = encode_animation(&frames, 10, 8, &[100, 100, 65_535_000], 0, &[], &opts)
            .expect("finalize must clamp too");
        assert_eq!(
            durations_of(&last),
            vec![100, 100, MAX_FRAME_DURATION_MS],
            "the final frame's duration clamps on the finalize path"
        );

        // u32::MAX — the widest the PyO3 boundary can hand us.
        let widest = encode_animation(&frames, 10, 8, &[u32::MAX; 3], 0, &[], &opts)
            .expect("u32::MAX must clamp, not fail");
        assert_eq!(
            durations_of(&widest),
            vec![MAX_FRAME_DURATION_MS; 3],
            "every frame clamps onto the ceiling"
        );

        // NO FALSE FIX: the exact ceiling and everything below it are stored
        // verbatim, so no animation that encoded before this clamp changes.
        let exact = encode_animation(&frames, 10, 8, &[0xFFFFFF, 0xFFFFFE, 1], 0, &[], &opts)
            .expect("encode");
        assert_eq!(
            durations_of(&exact),
            vec![0xFFFFFF, 0xFFFFFE, 1],
            "an expressible duration passes through bit-for-bit"
        );
    }

    /// Solid RGB (3 B/px) pixels — the input shape of [`mux_rgb_animation`].
    fn solid_rgb(w: u32, h: u32, [r, g, b]: [u8; 3]) -> Vec<u8> {
        let mut v = Vec::with_capacity((w * h * 3) as usize);
        for _ in 0..w * h {
            v.extend_from_slice(&[r, g, b]);
        }
        v
    }

    /// Mux an **opaque** animation straight from RGB (3 B/px) frames.
    ///
    /// `encode_animation` always hands zenwebp `PixelLayout::Rgba8` and the
    /// muxer keeps the alpha flag set, so its output decodes back as RGBA and
    /// the RGB→RGBA normalisation leg of [`decode_animation`] is never reached.
    /// `PixelLayout::Rgb8` produces what a real hub preview looks like (an
    /// opaque animated WebP encoded by libwebp/PIL): the container carries no
    /// alpha, `AnimationInfo::has_alpha` is false and `AnimFrame::data` is
    /// 3 bytes per pixel.
    fn mux_rgb_animation(frames: &[Vec<u8>], w: u32, h: u32, durations_ms: &[u32]) -> Vec<u8> {
        let config = zenwebp::mux::AnimationConfig {
            loop_count: LoopCount::from(0u16),
            ..zenwebp::mux::AnimationConfig::default()
        };
        let mut encoder = zenwebp::mux::AnimationEncoder::new(w, h, config).expect("anim encoder");
        let enc = encoder_config(&WebpEncodeOpts::default());
        let mut timestamp_ms = 0u32;
        for (index, frame) in frames.iter().enumerate() {
            encoder
                .add_frame(frame, PixelLayout::Rgb8, timestamp_ms, &enc)
                .expect("add_frame");
            timestamp_ms =
                timestamp_ms.saturating_add(durations_ms.get(index).copied().unwrap_or(100));
        }
        encoder
            .finalize(*durations_ms.last().unwrap_or(&100))
            .expect("finalize")
    }

    #[test]
    fn decode_animation_normalises_an_opaque_webp_to_rgba() {
        // The RGB→RGBA leg is the shape a REAL hub preview arrives in (an
        // opaque animated WebP carries no alpha, so zenwebp composites to
        // 3 B/px), yet every other animation fixture here is muxed from RGBA
        // and therefore decodes as RGBA. Measured: the whole suite stayed green
        // with that leg deleted outright, with the channels swapped
        // (R↔B, G↔B) and with the synthesised alpha written as 0 — all four
        // reach the user as a wrongly coloured or invisible model preview.
        let frames = vec![
            solid_rgb(6, 5, [200, 30, 40]),
            solid_rgb(6, 5, [10, 210, 20]),
            solid_rgb(6, 5, [20, 30, 220]),
        ];
        let webp = mux_rgb_animation(&frames, 6, 5, &[100, 150, 250]);

        // Precondition: the fixture really is the opaque shape and zenwebp
        // really does hand back 3 B/px for it — otherwise this test silently
        // degenerates into the RGBA leg the other tests already cover.
        let mut decoder = zenwebp::mux::AnimationDecoder::new(&webp).expect("anim decoder");
        assert!(!decoder.info().has_alpha, "the fixture must carry no alpha");
        let raw = decoder.decode_all().expect("decode_all");
        assert_eq!(
            raw.iter().map(|f| f.data.len()).collect::<Vec<_>>(),
            vec![(6 * 5 * 3) as usize; 3],
            "zenwebp composites an opaque animation to RGB (3 B/px)"
        );
        // The source colour survived the lossy round trip closely enough that
        // the expectation built below is about the MAPPING, not about black.
        assert!(
            (raw[0].data[..3][0] as i32 - 200).abs() < 16
                && (raw[0].data[..3][1] as i32 - 30).abs() < 16
                && (raw[0].data[..3][2] as i32 - 40).abs() < 16,
            "frame 0 must still look like the source colour, got {:?}",
            &raw[0].data[..3]
        );

        let anim = decode_animation(&webp).expect("decode_animation");
        assert_eq!((anim.width, anim.height), (6, 5));
        assert_eq!(anim.frames.len(), 3);
        assert_eq!(anim.durations_ms, vec![100, 150, 250]);
        for (index, frame) in anim.frames.iter().enumerate() {
            assert_eq!(
                frame.len(),
                (6 * 5 * 4) as usize,
                "frame {index} must be normalised to RGBA before it crosses the Python boundary"
            );
            // Byte-exact expectation built from zenwebp's OWN rgb output: pins
            // the channel order and the synthesised alpha without depending on
            // what the lossy encoder did to the source colour.
            let expected: Vec<u8> = raw[index]
                .data
                .chunks_exact(3)
                .flat_map(|px| [px[0], px[1], px[2], 255u8])
                .collect();
            assert_eq!(*frame, expected, "frame {index} RGB->RGBA mapping");
        }
    }

    #[test]
    fn decode_animation_reports_an_infinite_loop_as_zero() {
        // `LoopCount::Forever => 0` is the whole decode-side loop contract:
        // WebP's ANIM Loop Count 0 means "forever", and so does the u16 this
        // module returns (and PIL's `info["loop"]`), so `py/utils.py` can pass
        // the value straight back into `webp_encode_animation`. Measured:
        // mapping Forever to 1 survived the suite — the round-trip tests encode
        // loop 0 but only ever read a loop back from a `Times(7)` file. A
        // non-zero answer here re-muxes an infinitely looping preview as a
        // play-once one.
        let forever = mux_rgb_animation(
            &[solid_rgb(4, 4, [1, 2, 3]), solid_rgb(4, 4, [4, 5, 6])],
            4,
            4,
            &[100, 100],
        );
        let decoder = zenwebp::mux::AnimationDecoder::new(&forever).expect("anim decoder");
        assert_eq!(
            decoder.info().loop_count,
            LoopCount::Forever,
            "fixture precondition"
        );
        assert_eq!(decode_animation(&forever).expect("decode").loop_count, 0);

        // ...and a finite count still comes back verbatim (the mirror half).
        let opts = WebpEncodeOpts::default();
        let frames = vec![solid(4, 4, [1, 2, 3, 255]), solid(4, 4, [4, 5, 6, 255])];
        let finite = encode_animation(&frames, 4, 4, &[100, 100], 5, &[], &opts).expect("encode");
        assert_eq!(decode_animation(&finite).expect("decode").loop_count, 5);
    }

    #[test]
    fn decode_still_refuses_an_overstated_vp8x_canvas_before_decoding() {
        // The header probe is the still leg's ONLY pre-allocation guard: it runs
        // on `ImageInfo::from_webp` BEFORE `decode_rgba`, which is where a canvas
        // claim would otherwise be paid for. Measured: deleting it survived the
        // suite, because every other fixture's header agrees with its bitstream
        // and the probe then looks redundant. A file whose VP8X canvas
        // disagrees with its bitstream is exactly the hostile shape the module
        // doc promises to refuse, so the refusal — not a decode — is pinned.
        let webp = encode_still(
            &solid(8, 8, [10, 20, 30, 255]),
            8,
            8,
            b"fake-icc",
            &WebpEncodeOpts::default(),
        )
        .expect("encode");
        let idx = webp
            .windows(4)
            .position(|w| w == b"VP8X")
            .expect("the ICC profile makes the muxer emit VP8X");
        let mut patched = webp.clone();
        // VP8X payload: flags(1) + reserved(3), then canvas width-1 and
        // height-1 as 3-byte LE integers. 9000x9000 = 81 Mpx sits ABOVE this
        // module's 64 Mpx ceiling and still BELOW zenwebp's own 100 Mpx
        // `Limits::max_total_pixels`, so the refusal is ours, not the codec's.
        patched[idx + 12..idx + 15].copy_from_slice(&(9000u32 - 1).to_le_bytes()[..3]);
        patched[idx + 15..idx + 18].copy_from_slice(&(9000u32 - 1).to_le_bytes()[..3]);

        let info = ImageInfo::from_webp(&patched).expect("the patched header is still readable");
        assert_eq!(
            (info.width, info.height),
            (9000, 9000),
            "fixture precondition"
        );
        let claimed = u64::from(info.width) * u64::from(info.height);
        assert!(
            claimed > MAX_PIXELS,
            "the fixture must sit above the ceiling it trips ({claimed} px)"
        );

        match decode_still(&patched) {
            Err(WebpError::Canvas(_)) => {}
            other => panic!("an overstated VP8X canvas must be refused as Canvas, got {other:?}"),
        }
    }

    #[test]
    fn animation_canvas_guard_rejects_empty_and_oversized() {
        // `canvas_guards_reject_empty_and_oversized` pins the same guard on the
        // STILL encoder. Measured: deleting `encode_animation`'s `guard_canvas`
        // call survived the whole Rust suite, so the animation entry point was
        // the one place the module doc's "every entry point guards the canvas
        // dimensions and the pixel count BEFORE allocating" promise was
        // unpinned — and the animation leg is the one that multiplies the
        // canvas by a frame count.
        //
        // The frame list is deliberately EMPTY: with the guard in place the
        // canvas is refused before the buffer length is ever looked at, so the
        // test separates `Canvas` from `BufferMismatch` without allocating the
        // 256 MB a real over-ceiling frame would need. Drop the guard and every
        // case below turns into `BufferMismatch` — or `Encode`, for the zero
        // canvas, from zenwebp's own dimension check — instead of `Canvas`.
        let opts = WebpEncodeOpts::default();
        for (w, h) in [
            (0, 1),
            (1, 0),
            (MAX_DIMENSION + 1, 1),
            (1, MAX_DIMENSION + 1),
            (8193, 8192),
            (MAX_DIMENSION, MAX_DIMENSION),
        ] {
            let err = encode_animation(&[Vec::new()], w, h, &[100], 0, &[], &opts).unwrap_err();
            assert!(matches!(err, WebpError::Canvas(_)), "{w}x{h} -> {err}");
        }
    }

    #[test]
    fn decode_animation_refuses_an_overstated_vp8x_canvas_before_decoding() {
        // Mirror of `decode_still_refuses_an_overstated_vp8x_canvas_before_decoding`
        // for the animation leg. Measured: deleting BOTH canvas guards of
        // `decode_animation` — the header probe on `ImageInfo::from_webp` and
        // the one on `AnimationDecoder::info()`'s canvas — survived the whole
        // Rust suite, because every other animation fixture's header agrees
        // with its bitstream and each guard then looks redundant in isolation.
        // The pair is what the module doc promises, and without it a hostile
        // VP8X canvas is paid for: `decode_all` materialises every frame at the
        // CLAIMED geometry, up to zenwebp's own 1 GiB retained-memory budget.
        let webp = encode_animation(
            &[
                solid(8, 8, [10, 20, 30, 255]),
                solid(8, 8, [30, 20, 10, 255]),
            ],
            8,
            8,
            &[100, 100],
            0,
            b"fake-icc",
            &WebpEncodeOpts::default(),
        )
        .expect("encode anim");
        let idx = webp
            .windows(4)
            .position(|w| w == b"VP8X")
            .expect("an animation carries a VP8X chunk (ANIM requires it)");
        let mut patched = webp.clone();
        // VP8X payload: flags(1) + reserved(3), then canvas width-1 and
        // height-1 as 3-byte LE integers. 9000x9000 = 81 Mpx sits ABOVE this
        // module's 64 Mpx ceiling and still BELOW zenwebp's own 100 Mpx
        // `Limits::max_total_pixels`, so the refusal is ours, not the codec's.
        patched[idx + 12..idx + 15].copy_from_slice(&(9000u32 - 1).to_le_bytes()[..3]);
        patched[idx + 15..idx + 18].copy_from_slice(&(9000u32 - 1).to_le_bytes()[..3]);

        let info = ImageInfo::from_webp(&patched).expect("the patched header is still readable");
        assert_eq!(
            (info.width, info.height),
            (9000, 9000),
            "fixture precondition"
        );
        let claimed = u64::from(info.width) * u64::from(info.height);
        assert!(
            claimed > MAX_PIXELS,
            "the fixture must sit above the ceiling it trips ({claimed} px)"
        );

        match decode_animation(&patched) {
            Err(WebpError::Canvas(_)) => {}
            other => panic!("an overstated VP8X canvas must be refused as Canvas, got {other:?}"),
        }
    }

    /// The per-frame display durations (ms) of an encoded animation, read back
    /// through zenwebp's own animation decoder.
    fn durations_of(webp: &[u8]) -> Vec<u32> {
        let mut decoder = zenwebp::mux::AnimationDecoder::new(webp).expect("anim decoder");
        decoder
            .decode_all()
            .expect("decode_all")
            .iter()
            .map(|frame| frame.duration_ms)
            .collect()
    }
}
