#!/usr/bin/env bash
# Build the distributable mm_core native artifacts.
#
#   scripts/build-native.sh --target <tag> [--size-gate] [--pgo <profdata> | --pgo-train]
#
# PGO:
#   --pgo <profdata>  linux targets only: link the SHIPPED artifact against a
#                     pre-merged LLVM profile (instrumented build + training
#                     are orchestrated by the caller — see the pgo-measure job
#                     in .github/workflows/native.yml and scripts/pgo/README.md).
#                     Adds -Cllvm-args=-pgo-warn-missing-function so a stale /
#                     mismatched profile shows up as countable warnings (the
#                     CI asserts their ratio, gate profile-check).
#   --pgo-train       macOS / Windows only: hand `--pgo` to maturin, which
#                     runs its three-phase flow (instrumented wheel into a
#                     temporary venv -> [tool.maturin] pgo-command training ->
#                     optimized rebuild).
#
# Targets (= native/native-bin/ layout):
#   linux-x86_64      cargo zigbuild x86_64-unknown-linux-gnu.<glibc floor>   -> mm_core.abi3.so
#   linux-aarch64     cargo zigbuild aarch64-unknown-linux-gnu.<glibc floor>  -> mm_core.abi3.so
#   macos-universal2  maturin universal2 (macOS host only: cargo + lipo)      -> mm_core.abi3.so
#   windows-x86_64    maturin MSVC (Windows host only)                        -> mm_core.pyd
#   windows-arm64     maturin MSVC (ARM64 Windows host only)                  -> mm_core.pyd
#
# abi3t targets (`<tag>t` = the tags above with
# a `t` suffix: linux-x86_64t / linux-aarch64t / macos-universal2t /
# windows-x86_64t / windows-arm64t): the free-threaded Stable ABI flavour (PEP 803, pyo3
# `abi3t-py315` via mm-core's `ft` feature). Built NON-PGO with the
# EXCLUSIVE feature set `--no-default-features --features [extension-module,]ft`
# (never together with stable-abi — combining them makes the produced flavour
# host-dependent). Requires a Python >= 3.15 HOST interpreter (PyO3 host >=
# target; CI uses the 3.15 final from the runner manifest — 3.15 stable decision settled
# 2026-10-13). Outputs: mm_core.abi3t.so (POSIX) / mm_core.pyd
# (Windows — PEP 803 keeps the plain suffix); loadable by BOTH the
# free-threaded and the GIL build of CPython 3.15+.
#
# Why these routes: Linux crosses pin the glibc floor via
# cargo-zigbuild (wider coverage than the legacy C prebuilds' glibc >= 2.34);
# macOS/Windows are built ON their OS with maturin — cross-linking a PyO3
# extension for Apple targets from Linux does not work with zig: pyo3-build-config
# emits `-undefined dynamic_lookup` (and rustc the exported-symbols list) as
# argument shapes zig cc mistranslates (verified 2026-09-23 with zig 0.15/0.16).
#
# Host requirements:
#   linux    rustup stable, pip: cargo-zigbuild + ziglang (+ maturin for wheels)
#   macos    rustup stable (+ both darwin targets), pip: maturin, Xcode CLT (lipo)
#   windows  rustup stable (MSVC toolchain), pip: maturin, bash (git-bash);
#            the windows-arm64[t] targets additionally require an ARM64
#            Windows host (the maturin default target then IS
#            aarch64-pc-windows-msvc) — building them on an x64 host is an
#            error, never a cross-compile
#   <tag>t   additionally: Python >= 3.15 on PATH (GIL build is fine — the
#            abi3t flavour is selected by the `ft` Cargo feature, and PyO3
#            only requires host >= target)
#
# The committed repo needs none of this at runtime: py/native.py only reads
# native-bin/ (no compiler, no pip, no network).
set -euo pipefail

GLIBC_FLOOR="${MM_GLIBC_FLOOR:-2.28}" # Debian 10 / Ubuntu 20.04+
SIZE_BUDGET=$((5 * 1024 * 1024))      # <= 5 MB per binary (guideline)

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Windows (git-bash) runners may only provide `python`, not `python3`.
# The trailing `|| true` is load-bearing: without it the failing command
# substitution makes the ASSIGNMENT fail, `set -e` aborts the script and the
# diagnostic below never prints (measured: exit 1 with empty stderr).
PYTHON="$(command -v python3 || command -v python || true)"
[[ -n "$PYTHON" ]] || { echo "python3/python is required" >&2; exit 1; }
NATIVE_DIR="$REPO_ROOT/native"
BIN_ROOT="$NATIVE_DIR/native-bin"

# Stamp the artifact with the exact commit it is built from (mm-core's
# build.rs picks MM_CORE_COMMIT up and re-runs when it changes — a bare
# `git rev-parse` inside build.rs would go stale on warm incremental builds,
# because new commits on the same branch do not touch .git/HEAD).
MM_CORE_COMMIT="${MM_CORE_COMMIT:-$(git -C "$REPO_ROOT" rev-parse --short=9 HEAD 2>/dev/null || echo dev)}"
export MM_CORE_COMMIT

TARGET=""
SIZE_GATE=0
PGO_PROFDATA=""
PGO_TRAIN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    # A value-taking flag with NO value is a USAGE error like every other
    # malformed invocation (exit 2 + a readable message). Without the guard
    # `"$2"` trips `set -u` and the script dies with a bare
    # "line 87: $2: unbound variable" (exit 1) — the same usage-error-vs-crash
    # inconsistency scripts/verify_native_binary.py's --glibc-floor had.
    --target)
      [[ $# -ge 2 ]] || { echo "missing value for --target" >&2; exit 2; }
      TARGET="$2"; shift 2 ;;
    --size-gate) SIZE_GATE=1; shift ;;
    --pgo)
      [[ $# -ge 2 ]] || { echo "missing value for --pgo" >&2; exit 2; }
      PGO_PROFDATA="$2"; shift 2 ;;
    --pgo-train) PGO_TRAIN=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[[ -n "$TARGET" ]] || { echo "usage: build-native.sh --target <tag> [--size-gate] [--pgo <profdata> | --pgo-train]" >&2; exit 2; }
[[ -z "$PGO_PROFDATA" || "$PGO_TRAIN" -eq 0 ]] || { echo "--pgo and --pgo-train are mutually exclusive" >&2; exit 2; }
# The abi3t (<tag>t) targets build NON-PGO — the LLVM profile runtime is
# unvalidated on free-threaded hosts, and the GIL-side PGO pipeline stays
# exactly as it is.
if [[ -n "$PGO_PROFDATA" ]]; then
  case "$TARGET" in
    linux-x86_64 | linux-aarch64) [[ -f "$PGO_PROFDATA" ]] || { echo "profile not found: $PGO_PROFDATA" >&2; exit 2; } ;;
    *) echo "--pgo <profdata> is linux-GIL-only (macOS/Windows GIL use --pgo-train via maturin; <tag>t targets are non-PGO)" >&2; exit 2 ;;
  esac
fi
if [[ "$PGO_TRAIN" -eq 1 ]]; then
  case "$TARGET" in
    macos-universal2 | windows-x86_64 | windows-arm64) ;;
    *) echo "--pgo-train is macOS/Windows-GIL-only (linux uses --pgo <profdata>; <tag>t targets are non-PGO)" >&2; exit 2 ;;
  esac
fi

log() { printf '== %s\n' "$*"; }

# Extract the extension module out of a maturin wheel (zip) without unzip(1):
# python3 is a hard dependency of this project anyway.
extract_from_wheel() {
  local wheel="$1" suffix="$2" dst="$3"
  "$PYTHON" - "$wheel" "$suffix" "$dst" <<'PY'
import sys, zipfile
wheel, suffix, dst = sys.argv[1], sys.argv[2], sys.argv[3]
with zipfile.ZipFile(wheel) as zf:
    names = [n for n in zf.namelist() if n.endswith(suffix) and "/" in n]
    if len(names) != 1:
        sys.exit(f"expected exactly one *{suffix} in {wheel}, found: {names}")
    with zf.open(names[0]) as src, open(dst, "wb") as out:
        out.write(src.read())
print(f"extracted {names[0]} -> {dst}")
PY
}

# Only this maturin invocation may supply the artifact. A shared wheel
# directory can contain a matching wheel from an earlier build even when this
# build emitted the wrong architecture or ABI (and returned success).
build_and_extract_wheel() (
  local wheel_glob="$1" suffix="$2" dst="$3"
  shift 3
  cd "$NATIVE_DIR"
  mkdir -p target/wheels
  wheel_dir="$(mktemp -d target/wheels/build.XXXXXXXX)"
  trap 'rm -rf -- "$wheel_dir"' EXIT
  maturin build --release --out "$wheel_dir" "$@"
  shopt -s nullglob
  # The caller supplies a fixed filename pattern; expand it inside this build's directory.
  # shellcheck disable=SC2086
  set -- "$wheel_dir"/$wheel_glob
  if [[ $# -ne 1 ]]; then
    echo "expected exactly one $wheel_glob from this build, found $#" >&2
    exit 1
  fi
  extract_from_wheel "$1" "$suffix" "$dst"
)

finish() {
  local dst="$1"
  # Per-binary size budget. Callers pass a doubled budget for
  # the macOS universal2 FAT binary (two architecture slices — see
  # build_macos_universal2, which gates each thinned slice at the single-binary
  # budget); every other target is one architecture and uses the default.
  local budget="${2:-$SIZE_BUDGET}"
  [[ -f "$dst" ]] || { echo "artifact missing: $dst" >&2; exit 1; }
  local size sha
  size=$(wc -c < "$dst" | tr -d ' ')
  sha=$("$PYTHON" -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$dst")
  log "artifact: $dst"
  log "size:     $size bytes"
  log "sha256:   $sha"
  if [[ "$SIZE_GATE" -eq 1 ]]; then
    if [[ "$size" -gt "$budget" ]]; then
      echo "SIZE BUDGET EXCEEDED: $size > $budget bytes ($dst)" >&2
      exit 1
    fi
    log "size gate: OK (<= $budget bytes)"
  fi
}

build_linux() {
  local arch="$1" flavour="${2:-abi3}"
  local triple="${arch}-unknown-linux-gnu.${GLIBC_FLOOR}"
  local out_name="mm_core.abi3.so" tag_suffix=""
  local -a feat=()
  if [[ "$flavour" == "ft" ]]; then
    # abi3t (PEP 803) — EXCLUSIVE feature set: never together with stable-abi
    # (host-dependent flavour). Host python must be >= 3.15.
    out_name="mm_core.abi3t.so"
    tag_suffix="t"
    feat=(--no-default-features --features "extension-module,ft")
    log "flavour: abi3t (ft feature; non-PGO; host Python >= 3.15 required)"
  fi
  local -a pgo_env=()
  if [[ -n "$PGO_PROFDATA" ]]; then
    log "PGO: -Cprofile-use=$PGO_PROFDATA (+ warn-missing-function for the profile-applied check)"
    pgo_env=(env "RUSTFLAGS=-Cprofile-use=$PGO_PROFDATA -Cllvm-args=-pgo-warn-missing-function")
  fi
  # ${feat[*]+...} — bash 3.2 (macOS /bin/bash) treats an EMPTY array as
  # unbound under `set -u`; the +-guard is the same idiom as the invocation
  # below (verified against bash 3.2.57 + 5.2).
  log "cargo zigbuild --release --target $triple -p mm-core ${feat[*]+"${feat[*]}"}"
  (cd "$NATIVE_DIR" && "${pgo_env[@]+"${pgo_env[@]}"}" cargo zigbuild --release --target "$triple" -p mm-core ${feat[@]+"${feat[@]}"})
  local out_dir="$BIN_ROOT/linux-${arch}${tag_suffix}"
  mkdir -p "$out_dir"
  cp "$NATIVE_DIR/target/${arch}-unknown-linux-gnu/release/libmm_core.so" "$out_dir/$out_name"
  finish "$out_dir/$out_name"
}

build_macos_universal2() {
  local flavour="${1:-abi3}"
  [[ "$(uname -s)" == "Darwin" ]] || {
    echo "macos-universal2[t] must be built on macOS (cargo + lipo via maturin; see header)" >&2
    exit 1
  }
  rustup target add aarch64-apple-darwin x86_64-apple-darwin >/dev/null 2>&1 || true
  local out_name="mm_core.abi3.so" tag="macos-universal2"
  local wheel_glob="mm_core-*-cp312-abi3-*universal2.whl" extract_suffix=".abi3.so"
  local -a pgo_flag=() feat=()
  # Explicit `if` for the same reason as build_windows: a `[[ … ]] && A && B`
  # chain is exempt from errexit only while it is not the list's last command,
  # and this block sits immediately above the abi3t `if` / `log` — one edit
  # away from becoming the trap. Keep the shape uniform across both builders.
  if [[ "$PGO_TRAIN" -eq 1 ]]; then
    pgo_flag=(--pgo)
    log "PGO: maturin --pgo (pgo-command trains in a temporary venv)"
  fi
  if [[ "$flavour" == "ft" ]]; then
    # abi3t (PEP 803), non-PGO. tool.maturin's features already
    # carry pyo3/extension-module, so the CLI only adds `ft` and drops the
    # default (stable-abi) — the two stable-ABI flavours stay exclusive.
    out_name="mm_core.abi3t.so"
    tag="macos-universal2t"
    wheel_glob="mm_core-*-cp315*abi3t*universal2.whl"
    extract_suffix=".abi3t.so"
    feat=(--no-default-features --features ft)
    log "flavour: abi3t (ft feature; non-PGO; host Python >= 3.15 required)"
  fi
  # ${feat[*]+...} — bash 3.2 empty-array guard (see build_linux).
  log "maturin build --release --target universal2-apple-darwin ${feat[*]+"${feat[*]}"}"
  local out_dir="$BIN_ROOT/$tag"
  mkdir -p "$out_dir"
  build_and_extract_wheel "$wheel_glob" "$extract_suffix" "$out_dir/$out_name" \
    --target universal2-apple-darwin ${pgo_flag[@]+"${pgo_flag[@]}"} ${feat[@]+"${feat[@]}"}
  lipo -info "$out_dir/$out_name" || true
  # universal2 is a FAT binary (x86_64 + arm64). The "<= 5 MB per
  # binary" budget is PER-ARCHITECTURE, so gate each thinned slice at
  # SIZE_BUDGET; the fat file itself is naturally ~2x and is checked against a
  # doubled budget in finish() (the whole native-bin set still has to fit the
  # size-budget CI job's total — the 40 MB guideline).
  if [[ "$SIZE_GATE" -eq 1 ]]; then
    local arch slice ssz
    for arch in x86_64 arm64; do
      slice="$out_dir/.slice-$arch"
      if ! lipo "$out_dir/$out_name" -thin "$arch" -output "$slice"; then
        rm -f "$slice"
        echo "cannot measure required $arch slice: $out_dir/$out_name" >&2
        exit 1
      fi
      ssz=$(wc -c < "$slice" | tr -d ' ')
      rm -f "$slice"
      if [[ "$ssz" -gt "$SIZE_BUDGET" ]]; then
        echo "SIZE BUDGET EXCEEDED ($arch slice): $ssz > $SIZE_BUDGET bytes" >&2
        exit 1
      fi
      log "size gate ($arch slice): OK ($ssz <= $SIZE_BUDGET bytes)"
    done
  fi
  finish "$out_dir/$out_name" $((SIZE_BUDGET * 2))
}

build_windows() {
  local arch="${1:-x86_64}" flavour="${2:-abi3}"
  local os_name
  os_name="$(uname -s)"
  case "$os_name" in
    CYGWIN*|MINGW*|MSYS*|Windows_NT) ;;
    *) echo "windows-${arch}[t] (MSVC) must be built on Windows (see header)" >&2; exit 1 ;;
  esac
  # The ARM64 artifacts are built ONLY on an ARM64 Windows host —
  # maturin's default target must be aarch64-pc-windows-msvc, otherwise the
  # build is refused (never a silent x64 cross-compile into the arm64 tag).
  if [[ "$arch" == "arm64" ]]; then
    local rust_host
    # The trailing `|| true` is load-bearing, exactly like the PYTHON lookup
    # at the top: without it a MISSING (or failing) rustc makes this
    # ASSIGNMENT itself fail, `set -e` aborts the script and the diagnostic
    # below never prints (measured: exit 127 with an empty stderr — the
    # user learns nothing about the ARM64 host requirement).
    rust_host="$(rustc -vV 2>/dev/null | sed -n 's/^host: //p' || true)"
    if [[ -z "$rust_host" ]]; then
      echo "windows-arm64[t] must be built with the aarch64-pc-windows-msvc toolchain (rustc not on PATH, or it printed no host triple)" >&2
      exit 1
    fi
    if [[ "$rust_host" != "aarch64-pc-windows-msvc" ]]; then
      echo "windows-arm64[t] must be built with the aarch64-pc-windows-msvc toolchain (rustc host reported '$rust_host')" >&2
      exit 1
    fi
  fi
  local tag="windows-${arch}"
  local wheel_arch="win_amd64"
  if [[ "$arch" == "arm64" ]]; then
    wheel_arch="win_arm64"
  fi
  local wheel_glob="mm_core-*-cp312-abi3-${wheel_arch}.whl"
  local -a pgo_flag=() feat=()
  # NOTE the explicit `if` (not `[[ … ]] && …`): under `set -e` a compound
  # command is exempt from errexit ONLY when it is not the LAST command of the
  # list, so the `A && B && C` chain used for the GIL path would exit the
  # script silently whenever --pgo-train was absent — and every `windows-*t`
  # call reaches this line WITHOUT the flag (it is GIL-only above).
  if [[ "$PGO_TRAIN" -eq 1 ]]; then
    pgo_flag=(--pgo)
    log "PGO: maturin --pgo (pgo-command trains in a temporary venv)"
  fi
  if [[ "$flavour" == "ft" ]]; then
    # abi3t (PEP 803), non-PGO. PEP 803 keeps the plain `.pyd`
    # name on Windows — the GIL and t artifacts are separated by their
    # native-bin/<tag> directories, never by filename.
    tag="windows-${arch}t"
    wheel_glob="mm_core-*-cp315*abi3t*${wheel_arch}.whl"
    feat=(--no-default-features --features ft)
    log "flavour: abi3t (ft feature; non-PGO; host Python >= 3.15 required)"
  fi
  # ${feat[*]+...} — bash 3.2 empty-array guard (see build_linux).
  log "maturin build --release (MSVC) ${feat[*]+"${feat[*]}"}"
  local out_dir="$BIN_ROOT/$tag"
  mkdir -p "$out_dir"
  # NOTE: mm_core.pyd, NOT mm_core.abi3.pyd — Windows CPython only recognises
  # the plain `.pyd` suffix in EXTENSION_SUFFIXES (PEP 803 keeps the same
  # rule for abi3t).
  build_and_extract_wheel "$wheel_glob" ".pyd" "$out_dir/mm_core.pyd" \
    ${pgo_flag[@]+"${pgo_flag[@]}"} ${feat[@]+"${feat[@]}"}
  finish "$out_dir/mm_core.pyd"
}

case "$TARGET" in
  linux-x86_64) build_linux x86_64 ;;
  linux-aarch64) build_linux aarch64 ;;
  linux-x86_64t) build_linux x86_64 ft ;;
  linux-aarch64t) build_linux aarch64 ft ;;
  macos-universal2) build_macos_universal2 ;;
  macos-universal2t) build_macos_universal2 ft ;;
  windows-x86_64) build_windows x86_64 ;;
  windows-x86_64t) build_windows x86_64 ft ;;
  windows-arm64) build_windows arm64 ;;
  windows-arm64t) build_windows arm64 ft ;;
  *) echo "unknown target tag: $TARGET (linux-x86_64|linux-aarch64|macos-universal2|windows-x86_64|windows-arm64, each also with a 't' suffix for the abi3t flavour)" >&2; exit 2 ;;
esac
