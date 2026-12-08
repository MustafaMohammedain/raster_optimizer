"""Rasterio + NumPy execution backend for the Raster Optimizer RustGIS plugin.

Reuses Raster Optimizer's pure-Python rules (`rasteropt.common` and `rasteropt.cog_base`)
while running on `rasterio`'s bundled GDAL (prebuilt PyPI wheels on Windows, macOS, and
Linux) so RustGIS's `uv` Python environment installs cleanly everywhere without requiring
system GDAL or QGIS.

Provides:
  - Optimize (COG): Auto-route, DEFLATE/ZSTD/LZW/JPEG/WebP/LERC/LERC_DEFLATE/LERC_ZSTD,
    effort levels, tile sizes, overviews & resampling, optional black-border transparency,
    optional pixel-size warp, atomic temp write + post-write verification.
  - Compress (GeoTIFF): Auto-route, DEFLATE 1-9, ZSTD 1-22, LZW, JPEG, WebP,
    LERC/LERC_DEFLATE/LERC_ZSTD (`max_z_error`), exact TIFF predictor, optional tiling &
    overviews, size guard (`keep_smaller`), atomic write + post-write verification.
  - Inspect & COG Check: zero-side-effect inspection (`.aux.xml` untouched), TIFF IFD
    parsing, GDAL ghost header inspection, COG compliance and health notes.
  - Codec Advisor: representative sample-window trials across suitable lossless and lossy
    codecs (including LERC_ZSTD for float/16-bit), reporting estimated full-file size,
    savings, write/read MB/s, and PSNR / RMSE / max error.
"""

from __future__ import annotations

import math
import os
import shutil
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import rasterio
import rasterio.shutil as rshutil
from affine import Affine
from rasterio.enums import ColorInterp, MaskFlags, Resampling
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window

# Support both packaged .rgplugin layout (sibling rasteropt/) and unpacked local dev
# via RustGIS "Add Plugin Folder..." pointing at rustgis/raster_optimizer/.
_HERE = Path(__file__).resolve().parent
if not (_HERE / "rasteropt").is_dir():
    _REPO_ROOT = _HERE.parent.parent
    if (_REPO_ROOT / "rasteropt").is_dir() and str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

from rasteropt.cog_base import (  # noqa: E402
    COMPRESS_NAMES,
    DEFAULT_SUFFIX as COG_DEFAULT_SUFFIX,
    EFFORT_LEVELS,
    IF_EXISTS,
    LERC_NAMES,
    RESAMPLING_NAMES,
    COGError,
)
from rasteropt.common import (  # noqa: E402
    DEFAULT_FILTER,
    DTYPE_BYTES,
    IF_EXISTS_MODES,
    compute_savings,
    file_size_bytes,
    fmt_bytes,
    fmt_time,
    gather_inputs,
    route_codec,
)

COMPRESS_DEFAULT_SUFFIX = "_compressed"
BLOCK_SIZES = (256, 512, 1024)
PREDICTORS = ("auto", "1", "2", "3")
FOURTH_BAND_MODES = ("auto", "data", "alpha")
_ALPHA_SCAN_MAX_PIXELS = 32_000_000
_NIR_DESC_TOKENS = ("nir", "near_ir", "near-ir", "infrared", "swir", "rededge", "red_edge", "thermal")

_RIO_TO_GDAL_DTYPE = {
    "uint8": "Byte",
    "int8": "Int8",
    "uint16": "UInt16",
    "int16": "Int16",
    "uint32": "UInt32",
    "int32": "Int32",
    "uint64": "UInt64",
    "int64": "Int64",
    "float16": "Float16",
    "float32": "Float32",
    "float64": "Float64",
    "complex64": "CFloat32",
    "complex128": "CFloat64",
}

_FLOAT_DTYPES = ("Float16", "Float32", "Float64")
_INT_DTYPES = ("Byte", "Int8", "UInt16", "Int16", "UInt32", "Int32", "UInt64", "Int64")

_RESAMPLING_MAP = {
    "AVERAGE": Resampling.average,
    "NEAREST": Resampling.nearest,
    "BILINEAR": Resampling.bilinear,
    "CUBIC": Resampling.cubic,
    "CUBICSPLINE": Resampling.cubic_spline,
    "LANCZOS": Resampling.lanczos,
    "MODE": Resampling.mode,
}

_COG_PREDICTOR_MAP = {
    "1": "NO",
    "2": "STANDARD",
    "3": "FLOATING_POINT",
}


class OptimizerError(Exception):
    """Expected user-facing optimization, compression, or verification error."""


# --------------------------------------------------------------------------- helpers

def _gdal_dtype(rio_dtype: str) -> str:
    return _RIO_TO_GDAL_DTYPE.get(str(rio_dtype).lower(), str(rio_dtype))


def _parse_max_z_error(value: Any) -> float:
    """Validate and return a non-negative finite LERC MAX_Z_ERROR value."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0.0
    try:
        mze = float(value)
    except (TypeError, ValueError) as exc:
        raise OptimizerError(f"Invalid LERC max_z_error {value!r}: must be 0 or greater.") from exc
    if not math.isfinite(mze) or mze < 0.0:
        raise OptimizerError(f"Invalid LERC max_z_error {value!r}: must be 0 or greater.")
    return mze


def resolve_predictor(
    predictor_mode: str,
    dtype_name: str,
    has_color_table: bool = False,
    nbits: int | None = None,
) -> tuple[str, str | None]:
    """Mirror rasteropt.compress.resolve_predictor: resolve TIFF PREDICTOR ('1', '2', '3')."""
    mode = str(predictor_mode or "auto").lower()
    is_float = dtype_name in _FLOAT_DTYPES
    is_int = dtype_name in _INT_DTYPES

    if mode == "auto":
        if is_float:
            return "3", "auto (Float -> floating-point predictor 3)"
        if has_color_table or nbits == 1:
            return "1", "auto (palette/1-bit -> predictor 1)"
        if is_int:
            return "2", "auto (integer -> horizontal predictor 2)"
        return "1", "auto (other -> predictor 1)"

    if mode == "3" and not is_float:
        fallback = "2" if (is_int and not has_color_table) else "1"
        return fallback, f"predictor 3 requires Float32/64; using predictor {fallback} instead"

    if mode in ("1", "2", "3"):
        return mode, None
    return "2", None


def _has_colormap(ds: rasterio.DatasetReader) -> bool:
    if ds.count < 1:
        return False
    if ds.colorinterp and ds.colorinterp[0] == ColorInterp.palette:
        return True
    try:
        return bool(ds.colormap(1))
    except ValueError:
        return False


def _band_nbits(ds: rasterio.DatasetReader) -> int | None:
    try:
        tags = ds.tags(1, ns="IMAGE_STRUCTURE") or ds.tags(ns="IMAGE_STRUCTURE") or {}
    except Exception:
        return None
    raw = tags.get("NBITS")
    return int(raw) if raw and str(raw).isdigit() else None


def _scan_band_binary(ds: rasterio.DatasetReader, band_index: int) -> tuple[bool, bool]:
    """Return `(is_binary, scan_ok)` across all blocks of `band_index` for values outside {0, 255}."""
    try:
        for _, win in ds.block_windows(band_index):
            arr = ds.read(band_index, window=win)
            if arr.size and bool(np.any((arr != 0) & (arr != 255))):
                return False, True
        return True, True
    except Exception:
        return False, False


def _inspect_fourth_band(
    ds: rasterio.DatasetReader,
    fourth_band: str = "auto",
) -> tuple[bool, bool, bool, str | None]:
    """Return `(real_alpha, suspicious_alpha_data, binary_alpha, note)` for the last band."""
    mode = str(fourth_band or "auto").strip().lower()
    if mode not in FOURTH_BAND_MODES:
        mode = "auto"

    nb = ds.count
    if nb < 2:
        return False, False, False, None

    is_tagged_alpha = bool(ds.colorinterp) and ds.colorinterp[-1] == ColorInterp.alpha
    dtype_last = _gdal_dtype(ds.dtypes[-1])
    is_byte = dtype_last == "Byte"

    if mode == "data":
        note = f"Band {nb} treated as data band (fourth_band='data')." if nb == 4 else None
        return False, is_tagged_alpha, False, note

    if mode == "alpha":
        if not is_byte:
            return False, is_tagged_alpha, False, f"Band {nb} is {dtype_last}; cannot treat as 8-bit transparency."
        is_binary, scan_ok = _scan_band_binary(ds, nb)
        if is_binary:
            return True, False, True, None
        if scan_ok:
            return (
                True,
                False,
                False,
                f"Band {nb} contains partial transparency (values 1-254); JPEG's 1-bit mask cannot preserve partial alpha.",
            )
        return (
            True,
            False,
            False,
            f"Band {nb} could not be verified as binary (0/255) transparency; refusing lossy 1-bit JPEG mask.",
        )

    # mode == "auto"
    if not is_tagged_alpha:
        return False, False, False, None
    if not is_byte:
        return False, True, False, f"Band {nb} is tagged alpha but is {dtype_last}; treated as data band."

    if ds.descriptions and len(ds.descriptions) >= nb:
        desc = str(ds.descriptions[nb - 1] or "").strip()
        if any(tok in desc.lower() for tok in _NIR_DESC_TOKENS):
            return False, True, False, f"Band {nb} description ('{desc}') indicates data; treated as data band."

    if ds.width * ds.height > _ALPHA_SCAN_MAX_PIXELS:
        return (
            False,
            True,
            False,
            f"Band {nb} is tagged alpha on a large raster ({ds.width}x{ds.height}); keeping lossless in AUTO mode "
            "to protect potential NIR/non-binary data (set fourth_band='alpha' if it is transparency).",
        )

    is_binary, scan_ok = _scan_band_binary(ds, nb)
    if not scan_ok:
        return (
            False,
            True,
            False,
            f"Band {nb} could not be verified as binary transparency; treated as data band.",
        )
    if not is_binary:
        return (
            False,
            True,
            False,
            f"Band {nb} is tagged alpha but contains intermediate values (e.g. NIR or soft alpha); "
            "treated as data band in AUTO mode (set fourth_band='alpha' to force transparency).",
        )

    return True, False, True, None


def _real_alpha_last(ds: rasterio.DatasetReader, fourth_band: str = "auto") -> tuple[bool, bool]:
    """Return `(real_alpha, suspicious_alpha_data)` for the last band."""
    real_alpha, suspicious, _, _ = _inspect_fourth_band(ds, fourth_band=fourth_band)
    return real_alpha, suspicious


def _has_per_dataset_mask(ds: rasterio.DatasetReader) -> bool:
    if ds.count < 1 or not ds.mask_flag_enums:
        return False
    mflags = set(ds.mask_flag_enums[0])
    return (
        MaskFlags.per_dataset in mflags
        and MaskFlags.alpha not in mflags
        and MaskFlags.all_valid not in mflags
    )


def _resolve_ovr_resampling(mode: str, has_ct: bool, nbits: int | None, dtype_name: str) -> str:
    m = str(mode or "AUTO").upper()
    if m in ("AVERAGE", "NEAREST", "BILINEAR", "CUBIC"):
        return m
    if has_ct or nbits == 1:
        return "NEAREST"
    return "AVERAGE"


def _auto_overview_levels(width: int, height: int, blocksize: int) -> list[int]:
    levels: list[int] = []
    factor = 2
    while max(width, height) // factor > blocksize:
        levels.append(factor)
        factor *= 2
    return levels or ([2] if max(width, height) >= 64 else [])


def _same_number(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, float) and math.isnan(a):
        return isinstance(b, float) and math.isnan(b)
    if isinstance(b, float) and math.isnan(b):
        return False
    fa, fb = float(a), float(b)
    return fa == fb or abs(fa - fb) <= 1e-6 * max(1.0, abs(fa), abs(fb))


def _snapshot(ds: rasterio.DatasetReader) -> dict[str, Any]:
    real_alpha, _ = _real_alpha_last(ds)
    has_geo = ds.transform is not None and not ds.transform.is_identity
    return {
        "width": ds.width,
        "height": ds.height,
        "bands": ds.count,
        "dtype": _gdal_dtype(ds.dtypes[0]) if ds.count else None,
        "crs": ds.crs,
        "transform": tuple(ds.transform)[:6] if ds.transform is not None else None,
        "bounds": (ds.bounds.left, ds.bounds.bottom, ds.bounds.right, ds.bounds.top) if has_geo else None,
        "nodata": list(ds.nodatavals),
        "alpha_last": bool(ds.colorinterp) and ds.colorinterp[-1] == ColorInterp.alpha,
        "real_alpha": real_alpha,
        "has_dataset_mask": _has_per_dataset_mask(ds),
    }


def _verify_output(
    expected: dict[str, Any],
    out_path: str,
    *,
    alpha_to_mask: bool = False,
    added_mask: bool = False,
    resampled: bool = False,
    allow_alpha_last: bool = False,
) -> tuple[list[str], list[str]]:
    """Post-write safety verification mirroring rasteropt.verify.compare."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        with rasterio.open(out_path) as ds:
            got = _snapshot(ds)
            want_bands = expected["bands"] - (1 if alpha_to_mask else 0)
            if got["alpha_last"] and not expected["alpha_last"] and not alpha_to_mask and not added_mask and not allow_alpha_last:
                errors.append(f"band {got['bands']} unexpectedly became an alpha (transparency) band")
            if not resampled and (got["width"], got["height"]) != (expected["width"], expected["height"]):
                errors.append(
                    f"size changed: {expected['width']}x{expected['height']} -> {got['width']}x{got['height']}"
                )
            if not added_mask and got["bands"] != want_bands:
                errors.append(f"band count changed: expected {want_bands}, written {got['bands']}")
            if got["dtype"] != expected["dtype"]:
                errors.append(f"data type changed: {expected['dtype']} -> {got['dtype']}")
            if expected["crs"] is not None and got["crs"] is None:
                errors.append("coordinate system was lost")
            elif expected["crs"] is not None and got["crs"] is not None and expected["crs"] != got["crs"]:
                warnings.append("coordinate system encoding differs from source — verify CRS")
            if not resampled:
                if expected["transform"] and not got["transform"]:
                    errors.append("geotransform was lost")
                elif expected["transform"] and got["transform"]:
                    if not all(_same_number(x, y) for x, y in zip(expected["transform"], got["transform"])):
                        errors.append("geotransform changed")
            elif expected.get("bounds") and got.get("bounds"):
                exp_l, exp_b, exp_r, exp_t = expected["bounds"]
                got_l, got_b, got_r, got_t = got["bounds"]
                tol = 1e-6 * max(1.0, abs(exp_r - exp_l), abs(exp_t - exp_b))
                if got_l > exp_l + tol or got_b > exp_b + tol or got_r < exp_r - tol or got_t < exp_t - tol:
                    errors.append("resampled output extent does not cover source bounds")
            for idx in range(min(want_bands, got["bands"])):
                want_nd = expected["nodata"][idx] if idx < len(expected["nodata"]) else None
                got_nd = got["nodata"][idx] if idx < len(got["nodata"]) else None
                if want_nd is not None and got_nd is None:
                    errors.append(f"NoData value of band {idx + 1} was lost")
                    break
                if want_nd is not None and not _same_number(want_nd, got_nd):
                    errors.append(f"NoData value of band {idx + 1} changed: {want_nd} -> {got_nd}")
                    break
            if (alpha_to_mask or expected.get("has_dataset_mask")) and not added_mask and got["bands"]:
                mflags = set(ds.mask_flag_enums[0])
                if MaskFlags.per_dataset not in mflags and MaskFlags.alpha not in mflags:
                    if alpha_to_mask:
                        errors.append("transparency mask is missing (alpha band was not preserved)")
                    else:
                        errors.append("dataset validity mask was lost")
    except Exception as exc:
        errors.append(f"written file could not be verified: {exc}")
    return errors, warnings


def _remove_tmp_sidecars(tmp_path: str) -> None:
    for ext in ("", ".ovr", ".ovr.tmp", ".msk", ".msk.ovr.tmp", ".aux.xml"):
        p = tmp_path + ext
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass


def _replace_output(tmp_path: str, out_path: str) -> None:
    """Atomically move finished temporary GeoTIFF onto target path and clean stale sidecars."""
    os.replace(tmp_path, out_path)
    for ext in (".aux.xml", ".ovr", ".msk"):
        stale = out_path + ext
        if os.path.exists(stale):
            try:
                os.remove(stale)
            except OSError:
                pass


class _KeepAuxXml:
    """Leave a raster's `.aux.xml` sidecar completely untouched during inspection."""

    def __init__(self, path: str) -> None:
        self.aux = str(path) + ".aux.xml"
        self.before: bytes | None = None
        self.times: tuple[float, float] | None = None

    def __enter__(self) -> _KeepAuxXml:
        try:
            with open(self.aux, "rb") as fh:
                self.before = fh.read()
            st = os.stat(self.aux)
            self.times = (st.st_atime, st.st_mtime)
        except OSError:
            self.before = None
        return self

    def __exit__(self, *_exc: Any) -> bool:
        try:
            if self.before is None:
                if os.path.exists(self.aux):
                    os.remove(self.aux)
            else:
                with open(self.aux, "rb") as fh:
                    now = fh.read()
                if now != self.before:
                    with open(self.aux, "wb") as fh:
                        fh.write(self.before)
                    if self.times is not None:
                        os.utime(self.aux, self.times)
        except OSError:
            pass
        return False


def _ghost_header(head: bytes) -> dict[str, str] | None:
    key = b"GDAL_STRUCTURAL_METADATA_SIZE="
    i = head.find(key)
    if i < 0:
        return None
    try:
        size = int(head[i + len(key) : i + len(key) + 6])
    except ValueError:
        size = 0
    start = head.find(b"\n", i) + 1
    text = head[start : start + size].decode("latin-1", "replace")
    out: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip():
            out[k.strip()] = v.strip()
    return out


_INT_DTYPE_RANGES: dict[str, tuple[int, int]] = {
    "Byte": (0, 255),
    "uint8": (0, 255),
    "Int8": (-128, 127),
    "int8": (-128, 127),
    "UInt16": (0, 65535),
    "uint16": (0, 65535),
    "Int16": (-32768, 32767),
    "int16": (-32768, 32767),
    "UInt32": (0, 4294967295),
    "uint32": (0, 4294967295),
    "Int32": (-2147483648, 2147483647),
    "int32": (-2147483648, 2147483647),
    "UInt64": (0, 18446744073709551615),
    "uint64": (0, 18446744073709551615),
    "Int64": (-9223372036854775808, 9223372036854775807),
    "int64": (-9223372036854775808, 9223372036854775807),
}


def _read_tiff_uints(fh: Any, e: str, big: bool, typ: int, count: int, val: bytes) -> list[int]:
    """Decode unsigned integer tag array (inline or external pointer) for TileOffsets."""
    fmt_map = {3: ("H", 2), 4: ("I", 4), 16: ("Q", 8)}
    if typ not in fmt_map or count <= 0:
        return []
    fc, esz = fmt_map[typ]
    inline_cap = 8 if big else 4
    total = esz * count
    if total <= inline_cap:
        return list(struct.unpack(e + fc * count, val[:total]))
    ptr = struct.unpack(e + ("Q" if big else "I"), val[:inline_cap])[0]
    n_read = min(count, 16384)
    fh.seek(ptr)
    raw = fh.read(n_read * esz)
    actual = len(raw) // esz
    return list(struct.unpack(e + fc * actual, raw[: actual * esz])) if actual else []


def _tiff_ifds(path: str, max_ifds: int = 128) -> list[dict[str, Any]] | None:
    out: list[dict[str, Any]] = []
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(16)
            if hdr[:2] == b"II":
                e = "<"
            elif hdr[:2] == b"MM":
                e = ">"
            else:
                return None
            magic = struct.unpack(e + "H", hdr[2:4])[0]
            if magic == 42:
                big, off = False, struct.unpack(e + "I", hdr[4:8])[0]
            elif magic == 43:
                big, off = True, struct.unpack(e + "Q", hdr[8:16])[0]
            else:
                return None
            seen: set[int] = set()
            while off and off not in seen and len(out) < max_ifds:
                cur_off = off
                seen.add(off)
                fh.seek(off)
                if big:
                    n = struct.unpack(e + "Q", fh.read(8))[0]
                    esz = 20
                else:
                    n = struct.unpack(e + "H", fh.read(2))[0]
                    esz = 12
                if n > 4096:
                    break
                data = fh.read(n * esz)
                tags: dict[int, int] = {}
                tile_ref: tuple[int, int, bytes] | None = None
                nodata_ref: tuple[int, int, bytes] | None = None
                for i in range(n):
                    ent = data[i * esz : (i + 1) * esz]
                    if len(ent) < esz:
                        break
                    tag, typ = struct.unpack(e + "HH", ent[:4])
                    count = struct.unpack(e + ("Q" if big else "I"), ent[4:12] if big else ent[4:8])[0]
                    val = ent[12:20] if big else ent[8:12]
                    if tag == 324:
                        tile_ref = (typ, count, val)
                        continue
                    if tag == 42113 and typ == 2:
                        nodata_ref = (count, 8 if big else 4, val)
                        continue
                    if tag not in (254, 256, 257, 322):
                        continue
                    if typ == 3:
                        tags[tag] = struct.unpack(e + "H", val[:2])[0]
                    elif typ == 4:
                        tags[tag] = struct.unpack(e + "I", val[:4])[0]
                    elif typ == 16 and big:
                        tags[tag] = struct.unpack(e + "Q", val[:8])[0]
                nxt = fh.read(8 if big else 4)
                off = struct.unpack(e + ("Q" if big else "I"), nxt)[0] if len(nxt) == (8 if big else 4) else 0
                first_tile = None
                if tile_ref is not None:
                    tile_offs = _read_tiff_uints(fh, e, big, *tile_ref)
                    nz = [t for t in tile_offs if t > 0]
                    if nz:
                        first_tile = min(nz)
                gdal_nodata = None
                if nodata_ref is not None and len(out) == 0:
                    nd_cnt, cap, nd_val = nodata_ref
                    if 0 < nd_cnt <= cap:
                        raw_nd = nd_val[:nd_cnt]
                    elif nd_cnt > cap:
                        nd_ptr = struct.unpack(e + ("Q" if big else "I"), nd_val[:cap])[0]
                        fh.seek(nd_ptr)
                        raw_nd = fh.read(min(nd_cnt, 128))
                    else:
                        raw_nd = b""
                    nd_txt = raw_nd.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
                    if nd_txt:
                        try:
                            gdal_nodata = float(nd_txt)
                        except ValueError:
                            pass
                rec: dict[str, Any] = {
                    "w": tags.get(256),
                    "h": tags.get(257),
                    "tiled": 322 in tags,
                    "subfile": tags.get(254, 0),
                    "ifd_off": cur_off,
                    "first_tile": first_tile,
                }
                if gdal_nodata is not None:
                    rec["gdal_nodata"] = gdal_nodata
                out.append(rec)
    except (OSError, struct.error, ValueError):
        return None
    return out or None


def _path_key(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def _real_path_key(p: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def _same_existing_file(p1: str, p2: str) -> bool:
    try:
        return os.path.exists(p1) and os.path.exists(p2) and os.path.samefile(p1, p2)
    except OSError:
        return False


def _paths_refer_to_same_file(p1: str, p2: str) -> bool:
    return (
        _path_key(p1) == _path_key(p2)
        or _real_path_key(p1) == _real_path_key(p2)
        or _same_existing_file(p1, p2)
    )


def plan_output_paths(
    input_paths: list[str],
    output_folder: str | None,
    *,
    suffix: str,
    if_exists: str = "rename",
    same_folder: bool = False,
    protected_paths: list[str] | set[str] | tuple[str, ...] | None = None,
) -> tuple[list[str], set[int], dict[int, str]]:
    """Compute non-colliding output paths, skipped indices, and same-file errors."""
    if_exists = if_exists if if_exists in IF_EXISTS_MODES else "rename"
    sfx = "" if suffix is None else str(suffix)
    out_dir_global = os.path.normpath(output_folder) if (output_folder and not same_folder) else ""

    src_norms = [os.path.normpath(p) for p in input_paths]
    src_keys = [_path_key(p) for p in src_norms]
    src_reals = [_real_path_key(p) for p in src_norms]

    prot_norms = [os.path.normpath(p) for p in (protected_paths or ())]
    prot_keys = {_path_key(p) for p in prot_norms}
    prot_reals = {_real_path_key(p) for p in prot_norms}

    out_paths: list[str] = []
    skipped: set[int] = set()
    same_errors: dict[int, str] = {}
    taken_keys: set[str] = set()
    taken_reals: set[str] = set()

    for idx, src_norm in enumerate(src_norms):
        src_key = src_keys[idx]
        src_real = src_reals[idx]

        def _matches_self(cand: str) -> bool:
            return (
                _path_key(cand) == src_key
                or _real_path_key(cand) == src_real
                or _same_existing_file(src_norm, cand)
            )

        def _matches_other_input(cand: str) -> bool:
            ck = _path_key(cand)
            cr = _real_path_key(cand)
            for j, other_norm in enumerate(src_norms):
                if j == idx:
                    continue
                if ck == src_keys[j] or cr == src_reals[j] or _same_existing_file(other_norm, cand):
                    return True
            return False

        def _matches_protected(cand: str) -> bool:
            if not prot_norms:
                return False
            if _path_key(cand) in prot_keys or _real_path_key(cand) in prot_reals:
                return True
            return any(_same_existing_file(pp, cand) for pp in prot_norms)

        stem = os.path.splitext(os.path.basename(src_norm))[0]
        target_dir = os.path.dirname(src_norm) if (same_folder or not out_dir_global) else out_dir_global
        base = os.path.join(target_dir, stem + sfx)
        out = base + ".tif"
        n = 1
        while (
            _path_key(out) in taken_keys
            or _real_path_key(out) in taken_reals
            or _matches_other_input(out)
            or (if_exists != "skip" and _matches_protected(out))
            or (if_exists == "rename" and (_matches_self(out) or os.path.exists(out)))
        ):
            n += 1
            out = f"{base}_{n}.tif"
        taken_keys.add(_path_key(out))
        taken_reals.add(_real_path_key(out))
        out_paths.append(os.path.normpath(out))

        if _matches_self(out):
            same_errors[idx] = (
                "Output would overwrite the source file — set a non-empty suffix or choose a different output folder."
            )
            continue

        if if_exists == "skip" and os.path.exists(out) and (file_size_bytes(out) > 0 or _matches_protected(out)):
            skipped.add(idx)

    return out_paths, skipped, same_errors


def _stage_preprocessed_source(
    src_path: str,
    stage_dir: str,
    *,
    pixel_size: float | None = None,
    warp_resampling: str = "AVERAGE",
    mask_black: bool = False,
    force_alpha_last: bool = False,
) -> tuple[str, bool, bool, list[str]]:
    """Optionally warp to new pixel_size, convert RGB (0,0,0) to alpha, or tag band 4 as alpha."""
    notes: list[str] = []
    resampled = False
    added_mask = False
    cur_path = src_path

    with rasterio.open(src_path) as src:
        do_warp = pixel_size is not None and pixel_size > 0
        do_mask = (
            mask_black
            and src.count == 3
            and _gdal_dtype(src.dtypes[0]) == "Byte"
            and not _has_colormap(src)
        )
        if mask_black and not do_mask:
            notes.append("Make black borders transparent applies only to 8-bit 3-band RGB rasters; skipped.")

        if not do_warp and not do_mask and not force_alpha_last:
            return cur_path, False, False, notes

        if do_warp:
            if src.transform is None or src.transform.is_identity:
                raise OptimizerError("Cannot resample pixel size: raster has no geotransform.")
            bounds = src.bounds
            ps = float(pixel_size)
            span_x = abs(bounds.right - bounds.left)
            span_y = abs(bounds.top - bounds.bottom)
            new_w = max(1, int(math.ceil(span_x / ps - 1e-9)))
            new_h = max(1, int(math.ceil(span_y / ps - 1e-9)))
            new_t = Affine(ps, 0.0, bounds.left, 0.0, -ps, bounds.top)
            rs_enum = _RESAMPLING_MAP.get(str(warp_resampling or "AVERAGE").upper(), Resampling.average)
            src_has_mask = _has_per_dataset_mask(src)
            has_ct_src = _has_colormap(src)
            warped_path = os.path.join(stage_dir, "warped.tif")
            with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
                with WarpedVRT(
                    src,
                    transform=new_t,
                    width=new_w,
                    height=new_h,
                    resampling=rs_enum,
                    add_alpha=src_has_mask,
                ) as vrt:
                    profile = vrt.profile.copy()
                    profile.update(
                        driver="GTiff",
                        count=src.count,
                        tiled=True,
                        blockxsize=256,
                        blockysize=256,
                        compress="DEFLATE",
                    )
                    if (
                        src.count == 4
                        and not force_alpha_last
                        and not (src.colorinterp and src.colorinterp[-1] == ColorInterp.alpha)
                    ):
                        profile["ALPHA"] = "NO"
                    with rasterio.open(warped_path, "w", **profile) as dst:
                        if has_ct_src:
                            dst.write_colormap(1, src.colormap(1))
                        elif force_alpha_last and src.count == 4:
                            dst.colorinterp = (
                                ColorInterp.red,
                                ColorInterp.green,
                                ColorInterp.blue,
                                ColorInterp.alpha,
                            )
                        elif src.colorinterp and len(src.colorinterp) == src.count:
                            dst.colorinterp = src.colorinterp
                        dst.update_tags(**src.tags())
                        band_indexes = list(range(1, src.count + 1))
                        for _, w in dst.block_windows(1):
                            dst.write(vrt.read(band_indexes, window=w), window=w)
                            if src_has_mask and vrt.count == src.count + 1:
                                mask_arr = vrt.read(vrt.count, window=w)
                                dst.write_mask(np.where(mask_arr > 0, 255, 0).astype(np.uint8), window=w)
            cur_path = warped_path
            resampled = True
            notes.append(f"Resampled to {ps:g} CRS units ({new_w}x{new_h})")

        if do_mask:
            masked_path = os.path.join(stage_dir, "masked_rgba.tif")
            with rasterio.open(cur_path) as msrc:
                msrc_has_mask = _has_per_dataset_mask(msrc)
                profile = msrc.profile.copy()
                profile.update(
                    driver="GTiff",
                    count=4,
                    tiled=True,
                    blockxsize=256,
                    blockysize=256,
                    compress="DEFLATE",
                    nodata=None,
                )
                with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
                    with rasterio.open(masked_path, "w", **profile) as dst:
                        dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)
                        for _, w in dst.block_windows(1):
                            rgb = msrc.read(window=w)
                            is_black = (rgb[0] == 0) & (rgb[1] == 0) & (rgb[2] == 0)
                            if msrc_has_mask:
                                orig_mask = msrc.dataset_mask(window=w)
                                alpha = np.where(is_black | (orig_mask == 0), 0, 255).astype(np.uint8)
                            else:
                                alpha = np.where(is_black, 0, 255).astype(np.uint8)
                            dst.write(rgb, indexes=[1, 2, 3], window=w)
                            dst.write(alpha, indexes=4, window=w)
            cur_path = masked_path
            added_mask = True
            notes.append("Converted pure-black (0,0,0) RGB pixels to transparency")
        elif force_alpha_last and not do_warp:
            alpha_path = os.path.join(stage_dir, "alpha_tagged.tif")
            with rasterio.open(cur_path) as asrc:
                if asrc.count == 4:
                    asrc_has_mask = _has_per_dataset_mask(asrc)
                    profile = asrc.profile.copy()
                    profile.update(
                        driver="GTiff",
                        tiled=True,
                        blockxsize=256,
                        blockysize=256,
                        compress="DEFLATE",
                    )
                    with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
                        with rasterio.open(alpha_path, "w", **profile) as dst:
                            dst.colorinterp = (
                                ColorInterp.red,
                                ColorInterp.green,
                                ColorInterp.blue,
                                ColorInterp.alpha,
                            )
                            dst.update_tags(**asrc.tags())
                            for _, w in dst.block_windows(1):
                                dst.write(asrc.read(window=w), window=w)
                                if asrc_has_mask:
                                    dst.write_mask(asrc.dataset_mask(window=w), window=w)
                    cur_path = alpha_path

    return cur_path, resampled, added_mask, notes


# --------------------------------------------------------------------------- Optimize (COG)

def optimize_one_cog(
    src_path: str,
    out_path: str,
    *,
    codec: str = "AUTO",
    effort: str = "balanced",
    quality: int = 80,
    max_z_error: float = 0.0,
    blocksize: int = 512,
    overviews: bool = True,
    resampling: str = "AUTO",
    mask_black: bool = False,
    pixel_size: float | None = None,
    sparse_tiles: bool = False,
    fourth_band: str = "auto",
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Convert one raster to a verified Cloud Optimized GeoTIFF (COG)."""
    if _paths_refer_to_same_file(src_path, out_path):
        raise OptimizerError("Output would overwrite the source file — choose a different output path.")
    t0 = time.perf_counter()
    src_bytes = file_size_bytes(src_path)
    if progress:
        progress(f"Reading {os.path.basename(src_path)}...")

    with rasterio.open(src_path) as ds:
        if ds.count < 1:
            raise OptimizerError("Raster has no bands.")
        expected = _snapshot(ds)
        dtype_name = expected["dtype"] or "Byte"
        has_ct = _has_colormap(ds)
        nbits = _band_nbits(ds)
        real_alpha, _, binary_alpha, alpha_note = _inspect_fourth_band(ds, fourth_band=fourth_band)

    notes: list[str] = []
    if alpha_note:
        notes.append(alpha_note)

    eff_bands = expected["bands"] + (1 if (mask_black and expected["bands"] == 3 and dtype_name == "Byte" and not has_ct) else 0)
    eff_alpha = real_alpha or (eff_bands == 4 and mask_black and expected["bands"] == 3)
    eff_binary_alpha = (real_alpha and binary_alpha) or (eff_bands == 4 and mask_black and expected["bands"] == 3)

    want_codec = str(codec or "AUTO").upper()
    if want_codec == "AUTO":
        comp = route_codec(dtype_name, eff_bands, has_color_table=has_ct, nbits=nbits, alpha_last=eff_binary_alpha, zstd_ok=True)
        if eff_alpha and not eff_binary_alpha:
            notes.append(f"Auto-route selected {comp} (lossless) to preserve partial transparency in band 4.")
        else:
            notes.append(f"Auto-route selected {comp}")
    else:
        if want_codec not in COMPRESS_NAMES:
            raise OptimizerError(f"Unsupported COG codec: {want_codec}")
        comp = want_codec

    # Validate lossy codec compatibility
    if comp == "JPEG":
        if dtype_name != "Byte":
            raise OptimizerError(f"JPEG requires 8-bit Byte imagery (source is {dtype_name}). Use ZSTD, DEFLATE, or LZW.")
        if has_ct:
            raise OptimizerError("JPEG does not support palette (color-table) rasters. Use DEFLATE or ZSTD.")
        if eff_bands not in (1, 3, 4):
            raise OptimizerError(f"JPEG supports 1, 3 (RGB), or 4 (RGBA) bands (source has {eff_bands}).")
        if eff_bands == 4 and not eff_alpha:
            raise OptimizerError(
                "COG JPEG does not safely store a non-alpha 4th band (such as NIR). Use ZSTD, DEFLATE, or LZW."
            )
        if eff_bands == 4 and eff_alpha and not eff_binary_alpha:
            raise OptimizerError(
                "JPEG uses a 1-bit transparency mask and cannot preserve partial or unverified non-binary "
                "alpha values (1-254) in band 4. Use ZSTD, DEFLATE, LZW, or WEBP to keep partial transparency."
            )
    elif comp == "WEBP":
        if dtype_name != "Byte" or has_ct or eff_bands not in (3, 4):
            raise OptimizerError(
                f"WebP requires 8-bit RGB or RGBA imagery (source: {eff_bands} band(s), {dtype_name})."
            )
        if eff_bands == 4 and not eff_alpha:
            raise OptimizerError(
                "WebP stores band 4 as transparency, but band 4 of this raster is not an alpha band (e.g. NIR). "
                "Use ZSTD, DEFLATE, or LZW instead."
            )

    mze: float | None = None
    if comp in LERC_NAMES:
        mze = _parse_max_z_error(max_z_error)
        if dtype_name.startswith("C"):
            raise OptimizerError(f"{comp} does not support complex data type ({dtype_name}). Use DEFLATE or ZSTD.")
        if nbits == 1:
            raise OptimizerError(f"{comp} COG does not support 1-bit rasters. Use DEFLATE or LZW.")
        if has_ct and mze > 0.0:
            raise OptimizerError(
                "Error-bounded LERC (max_z_error > 0) can alter palette class indices; use max_z_error=0 for lossless or DEFLATE."
            )

    bs = int(blocksize) if int(blocksize) in BLOCK_SIZES else 512
    eff_key = effort if effort in ("fast", "balanced", "max") else "balanced"
    ovr_res = _resolve_ovr_resampling(resampling, has_ct, nbits, dtype_name)

    cog_opts: dict[str, Any] = {
        "driver": "COG",
        "COMPRESS": comp,
        "BLOCKSIZE": bs,
        "BIGTIFF": "IF_SAFER",
        "NUM_THREADS": "ALL_CPUS",
    }
    if sparse_tiles:
        cog_opts["SPARSE_OK"] = "YES"

    if overviews:
        cog_opts["OVERVIEW_RESAMPLING"] = ovr_res
        if comp in LERC_NAMES:
            cog_opts["OVERVIEW_COMPRESS"] = comp
            cog_opts["MAX_Z_ERROR_OVERVIEW"] = f"{mze:g}"
    else:
        cog_opts["OVERVIEWS"] = "NONE"

    if comp in ("DEFLATE", "ZSTD", "LERC_DEFLATE", "LERC_ZSTD"):
        lvl = EFFORT_LEVELS.get(comp, {}).get(eff_key)
        if lvl is not None:
            cog_opts["LEVEL"] = lvl
    if comp in ("DEFLATE", "ZSTD", "LZW"):
        pred_code, pred_note = resolve_predictor("auto", dtype_name, has_color_table=has_ct, nbits=nbits)
        cog_opts["PREDICTOR"] = _COG_PREDICTOR_MAP[pred_code]
        if pred_note:
            notes.append(pred_note)
    elif comp in LERC_NAMES:
        cog_opts["MAX_Z_ERROR"] = f"{mze:g}"
        if mze > 0.0:
            notes.append(f"LERC error-bounded (lossy): MAX_Z_ERROR={mze:g}")
        else:
            notes.append("LERC lossless (MAX_Z_ERROR=0)")
    elif comp in ("JPEG", "WEBP"):
        cog_opts["QUALITY"] = max(1, min(100, int(quality)))

    alpha_to_mask = comp == "JPEG" and eff_bands == 4 and eff_alpha
    if alpha_to_mask:
        notes.append("RGBA -> YCbCr JPEG + internal 1-bit transparency mask")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    tmp_path = os.path.join(out_dir, f".{os.path.basename(out_path)}.ro_tmp_{os.getpid()}.tif")
    _remove_tmp_sidecars(tmp_path)

    force_alpha_last = (
        str(fourth_band or "auto").strip().lower() == "alpha"
        and eff_bands == 4
        and eff_alpha
        and not expected["alpha_last"]
        and not (mask_black and expected["bands"] == 3 and dtype_name == "Byte" and not has_ct)
    )

    stage_dir = tempfile.mkdtemp(prefix="ro_stage_")
    try:
        work_src, resampled, added_mask, stage_notes = _stage_preprocessed_source(
            src_path,
            stage_dir,
            pixel_size=pixel_size,
            warp_resampling=ovr_res,
            mask_black=mask_black,
            force_alpha_last=force_alpha_last,
        )
        notes.extend(stage_notes)

        if progress:
            progress(f"Writing COG ({comp}, {bs}px) for {os.path.basename(src_path)}...")

        with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
            rshutil.copy(work_src, tmp_path, **cog_opts)

        if progress:
            progress(f"Verifying {os.path.basename(out_path)}...")

        v_errors, v_warnings = _verify_output(
            expected,
            tmp_path,
            alpha_to_mask=alpha_to_mask and not added_mask,
            added_mask=added_mask,
            resampled=resampled,
            allow_alpha_last=force_alpha_last,
        )
        notes.extend(v_warnings)
        if v_errors:
            raise OptimizerError("Post-write verification failed: " + "; ".join(v_errors))

        _replace_output(tmp_path, out_path)
    except Exception:
        _remove_tmp_sidecars(tmp_path)
        raise
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    elapsed = time.perf_counter() - t0
    final_bytes = file_size_bytes(out_path)
    savings = compute_savings(src_bytes, final_bytes)
    return {
        "status": "OK",
        "mode": "cog",
        "input": src_path,
        "output": out_path,
        "codec": comp,
        "max_z_error": mze if comp in LERC_NAMES else None,
        "blocksize": bs,
        "overviews": overviews,
        "resampling": ovr_res if overviews else "NONE",
        "elapsed_s": elapsed,
        "notes": notes,
        **savings,
    }


# --------------------------------------------------------------------------- Compress (GeoTIFF)

def compress_one_geotiff(
    src_path: str,
    out_path: str,
    *,
    codec: str = "DEFLATE",
    zlevel: int = 6,
    zstd_level: int = 9,
    quality: int = 85,
    max_z_error: float = 0.0,
    predictor: str = "auto",
    tiled: bool = True,
    blocksize: int = 512,
    overviews: bool = False,
    ovr_resampling: str = "AUTO",
    keep_smaller: bool = False,
    sparse_tiles: bool = False,
    fourth_band: str = "auto",
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Compress one raster to a verified GeoTIFF with optional tiling, overviews, and size guard."""
    if _paths_refer_to_same_file(src_path, out_path):
        raise OptimizerError("Output would overwrite the source file — choose a different output path.")
    t0 = time.perf_counter()
    src_bytes = file_size_bytes(src_path)
    if progress:
        progress(f"Reading {os.path.basename(src_path)}...")

    with rasterio.open(src_path) as ds:
        if ds.count < 1:
            raise OptimizerError("Raster has no bands.")
        expected = _snapshot(ds)
        dtype_name = expected["dtype"] or "Byte"
        has_ct = _has_colormap(ds)
        nbits = _band_nbits(ds)
        real_alpha, _, binary_alpha, alpha_note = _inspect_fourth_band(ds, fourth_band=fourth_band)

    notes: list[str] = []
    if alpha_note:
        notes.append(alpha_note)

    want_codec = str(codec or "DEFLATE").upper()
    if want_codec == "AUTO":
        comp = route_codec(
            dtype_name,
            expected["bands"],
            has_color_table=has_ct,
            nbits=nbits,
            alpha_last=(real_alpha and binary_alpha),
            zstd_ok=True,
        )
        if real_alpha and not binary_alpha:
            notes.append(f"Auto-route selected {comp} (lossless) to preserve partial transparency in band 4.")
        else:
            notes.append(f"Auto-route selected {comp}")
    else:
        if want_codec not in COMPRESS_NAMES:
            raise OptimizerError(f"Unsupported compression codec: {want_codec}")
        comp = want_codec

    bs = int(blocksize) if int(blocksize) in BLOCK_SIZES else 512
    co: dict[str, Any] = {
        "driver": "GTiff",
        "COMPRESS": comp,
        "TILED": "YES" if tiled else "NO",
        "BIGTIFF": "IF_SAFER",
        "NUM_THREADS": "ALL_CPUS",
    }
    if tiled:
        co["BLOCKXSIZE"] = bs
        co["BLOCKYSIZE"] = bs
    if sparse_tiles:
        co["SPARSE_OK"] = "TRUE"

    alpha_to_mask = False
    mze: float | None = None
    if comp == "DEFLATE":
        co["ZLEVEL"] = max(1, min(9, int(zlevel)))
    elif comp == "ZSTD":
        co["ZSTD_LEVEL"] = max(1, min(22, int(zstd_level)))
    elif comp in LERC_NAMES:
        mze = _parse_max_z_error(max_z_error)
        if dtype_name.startswith("C"):
            raise OptimizerError(f"{comp} does not support complex data type ({dtype_name}). Use DEFLATE or ZSTD.")
        if has_ct and mze > 0.0:
            raise OptimizerError(
                "Error-bounded LERC (max_z_error > 0) can alter palette class indices; use max_z_error=0 for lossless or DEFLATE."
            )
        co["MAX_Z_ERROR"] = f"{mze:g}"
        if comp == "LERC_DEFLATE":
            co["ZLEVEL"] = max(1, min(9, int(zlevel)))
        elif comp == "LERC_ZSTD":
            co["ZSTD_LEVEL"] = max(1, min(22, int(zstd_level)))
        if mze > 0.0:
            notes.append(f"LERC error-bounded (lossy): MAX_Z_ERROR={mze:g}")
        else:
            notes.append("LERC lossless (MAX_Z_ERROR=0)")
    elif comp == "WEBP":
        if dtype_name != "Byte" or has_ct or expected["bands"] not in (3, 4):
            raise OptimizerError(
                f"WebP requires 8-bit RGB or RGBA imagery (source: {expected['bands']} band(s), {dtype_name})."
            )
        if expected["bands"] == 4 and not real_alpha:
            raise OptimizerError(
                "WebP stores band 4 as transparency, but band 4 is not an alpha band (e.g. NIR). "
                "Use ZSTD, DEFLATE, LZW, or JPEG instead."
            )
        if expected["bands"] == 4 and real_alpha and not expected["alpha_last"]:
            co["ALPHA"] = "YES"
        co["WEBP_LEVEL"] = max(1, min(100, int(quality)))
    elif comp == "JPEG":
        if dtype_name != "Byte":
            raise OptimizerError(f"JPEG requires 8-bit Byte imagery (source is {dtype_name}).")
        if has_ct:
            raise OptimizerError("JPEG does not support palette (color-table) rasters.")
        if expected["bands"] not in (1, 3, 4):
            raise OptimizerError(f"JPEG supports 1, 3 (RGB), or 4 (RGBA) bands (source has {expected['bands']}).")
        co["JPEG_QUALITY"] = max(1, min(100, int(quality)))
        if expected["bands"] == 3:
            co["PHOTOMETRIC"] = "YCBCR"
        elif expected["bands"] == 4 and real_alpha:
            if not binary_alpha:
                raise OptimizerError(
                    "JPEG uses a 1-bit transparency mask and cannot preserve partial or unverified non-binary "
                    "alpha values (1-254) in band 4. Use ZSTD, DEFLATE, LZW, or WEBP to keep partial transparency."
                )
            co["PHOTOMETRIC"] = "YCBCR"
            alpha_to_mask = True
            notes.append("RGBA -> YCbCr JPEG + internal 1-bit transparency mask")
        elif expected["bands"] == 4:
            co["PHOTOMETRIC"] = "MINISBLACK"
            co["ALPHA"] = "NO"
            notes.append(
                "WARNING: band 4 is not an alpha band — all 4 bands are JPEG-compressed (lossy); "
                "use DEFLATE/ZSTD/LZW to keep it exact."
            )

    if comp in ("DEFLATE", "ZSTD", "LZW"):
        pred_code, pred_note = resolve_predictor(predictor, dtype_name, has_color_table=has_ct, nbits=nbits)
        co["PREDICTOR"] = pred_code
        if pred_note:
            notes.append(pred_note)
        if expected["bands"] == 4 and not real_alpha:
            co["ALPHA"] = "NO"
        elif expected["bands"] == 4 and real_alpha and not expected["alpha_last"]:
            co["ALPHA"] = "YES"
    elif comp in LERC_NAMES:
        if expected["bands"] == 4 and not real_alpha:
            co["ALPHA"] = "NO"
        elif expected["bands"] == 4 and real_alpha and not expected["alpha_last"]:
            co["ALPHA"] = "YES"

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    tmp_path = os.path.join(out_dir, f".{os.path.basename(out_path)}.rc_tmp_{os.getpid()}.tif")
    _remove_tmp_sidecars(tmp_path)

    try:
        if progress:
            progress(f"Compressing {os.path.basename(src_path)} ({comp})...")

        with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
            if alpha_to_mask:
                with rasterio.open(src_path) as src:
                    profile = {
                        "driver": "GTiff",
                        "width": src.width,
                        "height": src.height,
                        "count": 3,
                        "dtype": "uint8",
                        "crs": src.crs,
                        "transform": src.transform,
                        "tiled": tiled,
                        "compress": "JPEG",
                        "jpeg_quality": co["JPEG_QUALITY"],
                        "photometric": "YCBCR",
                        "BIGTIFF": "IF_SAFER",
                        "NUM_THREADS": "ALL_CPUS",
                    }
                    if tiled:
                        profile["blockxsize"] = bs
                        profile["blockysize"] = bs
                    with rasterio.open(tmp_path, "w", **profile) as dst:
                        for _, w in dst.block_windows(1):
                            rgb = src.read([1, 2, 3], window=w)
                            alpha = src.read(4, window=w)
                            dst.write(rgb, window=w)
                            dst.write_mask(alpha, window=w)
                        dst.update_tags(**src.tags())
            else:
                rshutil.copy(src_path, tmp_path, **co)

            if overviews:
                ovr_res_name = _resolve_ovr_resampling(ovr_resampling, has_ct, nbits, dtype_name)
                levels = _auto_overview_levels(expected["width"], expected["height"], bs)
                if levels:
                    if progress:
                        progress(f"Building overviews {levels} ({ovr_res_name})...")
                    rs_enum = _RESAMPLING_MAP.get(ovr_res_name, Resampling.average)
                    if comp in LERC_NAMES:
                        with rasterio.Env(COMPRESS_OVERVIEW=comp, MAX_Z_ERROR_OVERVIEW=f"{mze:g}"):
                            with rasterio.open(tmp_path, "r+") as dst:
                                dst.build_overviews(levels, rs_enum)
                    else:
                        with rasterio.open(tmp_path, "r+") as dst:
                            dst.build_overviews(levels, rs_enum)
                            dst.update_tags(ns="rio_overview", resampling=ovr_res_name.lower())

        final_bytes = file_size_bytes(tmp_path)
        if keep_smaller and src_bytes > 0 and final_bytes >= src_bytes:
            _remove_tmp_sidecars(tmp_path)
            elapsed = time.perf_counter() - t0
            return {
                "status": "SKIPPED_LARGER",
                "mode": "compress",
                "input": src_path,
                "output": None,
                "codec": comp,
                "elapsed_s": elapsed,
                "notes": notes + [
                    f"Size guard kept original: output ({fmt_bytes(final_bytes)}) was not smaller than source ({fmt_bytes(src_bytes)})."
                ],
                **compute_savings(src_bytes, final_bytes),
            }

        if progress:
            progress(f"Verifying {os.path.basename(out_path)}...")

        v_errors, v_warnings = _verify_output(
            expected,
            tmp_path,
            alpha_to_mask=alpha_to_mask,
            allow_alpha_last=(str(fourth_band or "auto").strip().lower() == "alpha"),
        )
        notes.extend(v_warnings)
        if v_errors:
            raise OptimizerError("Post-write verification failed: " + "; ".join(v_errors))

        _replace_output(tmp_path, out_path)
    except Exception:
        _remove_tmp_sidecars(tmp_path)
        raise

    elapsed = time.perf_counter() - t0
    final_bytes = file_size_bytes(out_path)
    return {
        "status": "OK",
        "mode": "compress",
        "input": src_path,
        "output": out_path,
        "codec": comp,
        "max_z_error": mze if comp in LERC_NAMES else None,
        "tiled": tiled,
        "blocksize": bs if tiled else None,
        "overviews": overviews,
        "elapsed_s": elapsed,
        "notes": notes,
        **compute_savings(src_bytes, final_bytes),
    }


# --------------------------------------------------------------------------- Inspect & COG Check

def inspect_raster(path: str) -> dict[str, Any]:
    """Collect full GIS properties, storage layout, COG structural check, and health notes."""
    with _KeepAuxXml(path):
        size_bytes = file_size_bytes(path)
        with rasterio.open(path) as ds:
            w, h, nb = ds.width, ds.height, ds.count
            dtype_name = _gdal_dtype(ds.dtypes[0]) if nb else "Unknown"
            has_ct = _has_colormap(ds)
            nbits = _band_nbits(ds)
            real_alpha, suspicious_alpha = _real_alpha_last(ds)
            ims = ds.tags(ns="IMAGE_STRUCTURE") or {}
            comp = ims.get("COMPRESSION") or (ds.compression.value.upper() if ds.compression else "NONE")
            predictor = ims.get("PREDICTOR")
            max_z_error = ims.get("MAX_Z_ERROR")
            layout = ims.get("LAYOUT", "").upper()
            tiled = bool(ds.profile.get("tiled", False))
            block_shape = ds.block_shapes[0] if ds.block_shapes else None
            ovrs = ds.overviews(1) if nb else []
            crs = ds.crs
            epsg = crs.to_string() if crs is not None else None
            is_geo = bool(crs.is_geographic) if crs is not None else False
            t = ds.transform
            res = (abs(t.a), abs(t.e)) if t is not None and not t.is_identity else None
            rotated = bool(t is not None and (t.b or t.d))
            bounds = list(ds.bounds) if t is not None and not t.is_identity else None
            nodata = ds.nodata
            driver = ds.driver

        # Low-level TIFF IFD & GDAL ghost header inspection
        ghost = None
        ifds = None
        try:
            with open(path, "rb") as fh:
                ghost = _ghost_header(fh.read(4096))
        except OSError:
            ghost = None
        if driver == "GTiff":
            ifds = _tiff_ifds(path)

        cog_issues: list[str] = []
        legacy_cog = False
        ghost_layout = (ghost.get("LAYOUT", "") if ghost else "").upper()
        ghost_incompat = (ghost.get("KNOWN_INCOMPATIBLE_EDITION", "") if ghost else "").upper()
        has_cog_header = layout == "COG" or ghost_layout in ("COG", "IFDS_BEFORE_DATA")

        if driver != "GTiff":
            cog_issues.append(f"Driver is {driver}, not GeoTIFF")
        else:
            if not tiled:
                cog_issues.append("Raster is stripped (not tiled)")
            if ghost_incompat == "YES":
                cog_issues.append("COG header marked KNOWN_INCOMPATIBLE_EDITION=YES (modified after creation)")
            if max(w, h) > 512 and not ovrs:
                cog_issues.append("No internal overviews (pyramids) for raster > 512 px")
            if ifds:
                if any(not ifd.get("tiled") for ifd in ifds):
                    cog_issues.append("One or more TIFF IFDs are not tiled")
                tile_offs = [ifd["first_tile"] for ifd in ifds if ifd.get("first_tile") is not None]
                max_ifd_off = max((ifd["ifd_off"] for ifd in ifds if ifd.get("ifd_off") is not None), default=None)
                if tile_offs and max_ifd_off is not None and max_ifd_off > min(tile_offs):
                    cog_issues.append("TIFF IFDs are not packed before image data")
                main_tiles = [
                    ifd["first_tile"]
                    for ifd in ifds
                    if (ifd.get("subfile", 0) & 1) == 0 and ifd.get("first_tile") is not None
                ]
                ovr_tiles = [
                    ifd["first_tile"]
                    for ifd in ifds
                    if (ifd.get("subfile", 0) & 1) == 1 and ifd.get("first_tile") is not None
                ]
                if main_tiles and ovr_tiles and max(ovr_tiles) >= min(main_tiles):
                    cog_issues.append("Overview data appears after main image data")
            elif not has_cog_header:
                cog_issues.append("Missing GDAL COG structural metadata header (LAYOUT=COG)")

            if not cog_issues and not has_cog_header:
                legacy_cog = True

        is_cog = driver == "GTiff" and not cog_issues
        tag_nodata = ifds[0].get("gdal_nodata") if ifds else None
        effective_nodata = nodata if nodata is not None else tag_nodata

        bps = DTYPE_BYTES.get(dtype_name, 4)
        raw_bytes = w * h * nb * bps
        recommended = route_codec(dtype_name, nb, has_color_table=has_ct, nbits=nbits, alpha_last=real_alpha, zstd_ok=True)

        health: list[str] = []
        comp_up = comp.upper()
        lerc_fit = dtype_name != "Byte" and not has_ct
        if comp_up in ("NONE", ""):
            if lerc_fit:
                health.append(
                    "Uncompressed — compressing with Auto-route (ZSTD) or LERC_ZSTD (lossless at max_z_error=0) can save significant storage."
                )
            else:
                health.append("Uncompressed — compressing with Auto-route can save significant storage.")
        elif lerc_fit and comp_up in ("DEFLATE", "ZSTD", "LZW"):
            health.append(
                f"{comp_up} is a generic codec; LERC_ZSTD is often smaller for elevation/scientific data (lossless at max_z_error=0, or set a tolerance such as 0.01)."
            )
        if not tiled and max(w, h) > 512:
            health.append("Stripped layout — tiling (256/512 px) speeds up panning and partial reads.")
        if max(w, h) > 1024 and not ovrs:
            health.append("No internal overviews — slow rendering when zoomed out.")
        if crs is None:
            health.append("No CRS defined.")
        if rotated:
            health.append("GeoTransform includes rotation/shear.")
        if suspicious_alpha:
            health.append(f"Band {nb} is marked alpha but looks like data (e.g. NIR) — Auto-route keeps it lossless.")
        bounds = _INT_DTYPE_RANGES.get(dtype_name)
        if bounds and isinstance(effective_nodata, (int, float)) and not isinstance(effective_nodata, bool) and math.isfinite(effective_nodata):
            lo, hi = bounds
            if effective_nodata < lo or effective_nodata > hi:
                nd_str = str(int(effective_nodata)) if effective_nodata == int(effective_nodata) else f"{effective_nodata:g}"
                health.append(f"Out-of-range NoData ({nd_str}) for {dtype_name} ({lo}..{hi}); pixels cannot hold this value.")
        if legacy_cog:
            health.append("Legacy COG structure verified via IFDs (missing optional GDAL LAYOUT=COG header).")
        if not is_cog:
            health.append(f"Not a valid COG ({'; '.join(cog_issues)}). Recommended codec: {recommended}.")

        return {
            "path": os.path.abspath(path),
            "file": os.path.basename(path),
            "driver": driver,
            "width": w,
            "height": h,
            "bands": nb,
            "dtype": dtype_name,
            "palette": has_ct,
            "nbits": nbits,
            "real_alpha": real_alpha,
            "suspicious_alpha": suspicious_alpha,
            "nodata": effective_nodata,
            "compression": comp,
            "predictor": predictor,
            "max_z_error": max_z_error,
            "tiled": tiled,
            "block_shape": list(block_shape) if block_shape else None,
            "overviews": ovrs,
            "layout": layout or None,
            "ghost_header": ghost,
            "ifd_count": len(ifds) if ifds else None,
            "is_cog": is_cog,
            "legacy_cog": legacy_cog,
            "cog_issues": cog_issues,
            "crs": epsg,
            "geographic": is_geo,
            "resolution": list(res) if res else None,
            "rotated": rotated,
            "bounds": bounds,
            "size_bytes": size_bytes,
            "raw_bytes": raw_bytes,
            "recommended_codec": recommended,
            "health": health,
        }


# --------------------------------------------------------------------------- Codec Advisor

def _sample_windows(w: int, h: int, size: int, spread: bool) -> list[Window]:
    if not spread or w <= size or h <= size:
        xs, ys = min(size, w), min(size, h)
        return [Window((w - xs) // 2, (h - ys) // 2, xs, ys)]
    half = max(256, size // 2)
    xs, ys = min(half, w), min(half, h)
    wins: list[Window] = []
    for fx, fy in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
        x0 = int(max(0, min(w - xs, fx * w - xs / 2)))
        y0 = int(max(0, min(h - ys, fy * h - ys / 2)))
        wins.append(Window(x0, y0, xs, ys))
    return wins


def _advisor_candidates(
    dtype_name: str,
    nb: int,
    has_ct: bool,
    real_alpha: bool,
    nbits: int | None,
) -> list[dict[str, Any]]:
    """Suitable codecs for Codec Advisor, mirroring rasteropt.bench.build_candidates."""
    is_float = dtype_name in _FLOAT_DTYPES
    is_byte = dtype_name == "Byte"
    pred, _ = resolve_predictor("auto", dtype_name, has_color_table=has_ct, nbits=nbits)
    cands: list[dict[str, Any]] = [
        {"id": "deflate6", "label": f"DEFLATE 6 (pred {pred})", "family": "lossless", "comp": "DEFLATE",
         "opts": {"compress": "DEFLATE", "zlevel": 6, "predictor": int(pred)}},
        {"id": "deflate9", "label": f"DEFLATE 9 (pred {pred})", "family": "lossless", "comp": "DEFLATE",
         "opts": {"compress": "DEFLATE", "zlevel": 9, "predictor": int(pred)}},
        {"id": "zstd1", "label": f"ZSTD 1 (pred {pred})", "family": "lossless", "comp": "ZSTD",
         "opts": {"compress": "ZSTD", "zstd_level": 1, "predictor": int(pred)}},
        {"id": "zstd3", "label": f"ZSTD 3 (pred {pred})", "family": "lossless", "comp": "ZSTD",
         "opts": {"compress": "ZSTD", "zstd_level": 3, "predictor": int(pred)}},
        {"id": "zstd9", "label": f"ZSTD 9 (pred {pred})", "family": "lossless", "comp": "ZSTD",
         "opts": {"compress": "ZSTD", "zstd_level": 9, "predictor": int(pred)}},
        {"id": "lzw", "label": f"LZW (pred {pred})", "family": "lossless", "comp": "LZW",
         "opts": {"compress": "LZW", "predictor": int(pred)}},
    ]
    if not has_ct and not is_byte:
        cands.append({
            "id": "lerc0", "label": "LERC+ZSTD (exact)", "family": "lossless", "comp": "LERC_ZSTD",
            "opts": {"compress": "LERC_ZSTD", "MAX_Z_ERROR": 0},
        })
        if is_float:
            cands.append({
                "id": "lerc001", "label": "LERC+ZSTD (±0.01)", "family": "lossy", "comp": "LERC_ZSTD",
                "opts": {"compress": "LERC_ZSTD", "MAX_Z_ERROR": 0.01},
            })

    lossy_ok = is_byte and not has_ct and nbits != 1
    if lossy_ok and nb in (1, 3, 4):
        for q in (75, 85, 92):
            opts: dict[str, Any] = {"compress": "JPEG", "jpeg_quality": q}
            mask4 = nb == 4 and real_alpha
            if nb == 3 or mask4:
                opts["photometric"] = "YCBCR"
            elif nb == 4:
                opts["photometric"] = "MINISBLACK"
                opts["ALPHA"] = "NO"
            cands.append({
                "id": f"jpeg{q}",
                "label": f"JPEG q{q}",
                "family": "lossy",
                "comp": "JPEG",
                "opts": opts,
                "mask4": mask4,
                "note": "band 4 not alpha: all 4 bands lossy" if (nb == 4 and not real_alpha) else "",
            })
    if lossy_ok and (nb == 3 or (nb == 4 and real_alpha)):
        for q in (75, 90):
            cands.append({
                "id": f"webp{q}",
                "label": f"WebP q{q}",
                "family": "lossy",
                "comp": "WEBP",
                "opts": {"compress": "WEBP", "webp_level": q},
            })
    return cands


def run_codec_advisor(
    path: str,
    *,
    sample_size: int = 1024,
    spread: bool = True,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Benchmark suitable codecs on representative sample windows of `path`."""
    size = max(256, min(4096, int(sample_size or 1024)))
    src_bytes = file_size_bytes(path)

    with rasterio.open(path) as ds:
        w, h, nb = ds.width, ds.height, ds.count
        if nb < 1:
            raise OptimizerError("Raster has no bands.")
        dtype_rio = ds.dtypes[0]
        dtype_name = _gdal_dtype(dtype_rio)
        has_ct = _has_colormap(ds)
        nbits = _band_nbits(ds)
        real_alpha, _ = _real_alpha_last(ds)
        ims = ds.tags(ns="IMAGE_STRUCTURE") or {}
        src_comp = ims.get("COMPRESSION") or "uncompressed"
        wins = _sample_windows(w, h, size, spread)
        if progress:
            progress(f"Reading {len(wins)} sample window(s) from {os.path.basename(path)}...")
        samples = [ds.read(window=win) for win in wins]
        crs = ds.crs
        nodata = ds.nodata
        colormap = ds.colormap(1) if has_ct else None

    bps = DTYPE_BYTES.get(dtype_name, 4)
    sample_px = sum(int(s.shape[1] * s.shape[2]) for s in samples)
    raw_sample = sample_px * nb * bps
    full_raw = w * h * nb * bps
    raw_mb = raw_sample / 1048576.0
    cands = _advisor_candidates(dtype_name, nb, has_ct, real_alpha, nbits)
    recommended = route_codec(dtype_name, nb, has_color_table=has_ct, nbits=nbits, alpha_last=real_alpha, zstd_ok=True)

    rows: list[dict[str, Any]] = []
    tmpdir = tempfile.mkdtemp(prefix="ro_advisor_")
    try:
        with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_TIFF_INTERNAL_MASK="YES"):
            for idx, cand in enumerate(cands):
                if progress:
                    progress(f"[{idx + 1}/{len(cands)}] Testing {cand['label']}...")
                mask4 = bool(cand.get("mask4"))
                total_b = 0
                t_write = 0.0
                t_read = 0.0
                sq_err = 0.0
                n_err = 0
                max_err = 0.0
                ok = True
                err_msg = ""
                try:
                    for wi, arr in enumerate(samples):
                        out = os.path.join(tmpdir, f"{cand['id']}_{wi}.tif")
                        _, sh, sw = arr.shape
                        bx = min(256, max(16, (sw // 16) * 16 or 16))
                        by = min(256, max(16, (sh // 16) * 16 or 16))
                        profile: dict[str, Any] = {
                            "driver": "GTiff",
                            "width": sw,
                            "height": sh,
                            "count": 3 if mask4 else nb,
                            "dtype": dtype_rio,
                            "crs": crs,
                            "transform": Affine(1.0, 0.0, 1.0, 0.0, -1.0, 1.0),
                            "nodata": None if mask4 else nodata,
                            "tiled": True,
                            "blockxsize": bx,
                            "blockysize": by,
                            "BIGTIFF": "IF_SAFER",
                            "NUM_THREADS": "ALL_CPUS",
                            **cand["opts"],
                        }
                        if nb == 4 and not real_alpha and "ALPHA" not in profile:
                            profile["ALPHA"] = "NO"

                        t0 = time.perf_counter()
                        with rasterio.open(out, "w", **profile) as dst:
                            if mask4:
                                dst.write(arr[:3])
                                dst.write_mask(arr[3])
                            else:
                                dst.write(arr)
                            if colormap is not None:
                                dst.write_colormap(1, colormap)
                        t_write += time.perf_counter() - t0
                        total_b += file_size_bytes(out)

                        t0 = time.perf_counter()
                        with rasterio.open(out) as rd:
                            got = rd.read()
                        t_read += time.perf_counter() - t0

                        if cand["family"] == "lossy":
                            ref = arr[:3] if mask4 else arr
                            diff = ref.astype("float64") - got.astype("float64")
                            finite = np.isfinite(diff)
                            d = diff[finite]
                            if d.size:
                                sq_err += float((d * d).sum())
                                n_err += int(d.size)
                                max_err = max(max_err, float(np.abs(d).max()))
                        try:
                            os.remove(out)
                        except OSError:
                            pass
                except Exception as exc:
                    ok = False
                    err_msg = str(exc) or exc.__class__.__name__

                if ok:
                    ratio = total_b / float(raw_sample) if raw_sample else 1.0
                    est_bytes = int(ratio * full_raw)
                    rmse = math.sqrt(sq_err / n_err) if n_err else 0.0
                    psnr = None
                    if cand["family"] == "lossy" and dtype_name == "Byte":
                        psnr = 99.0 if rmse == 0.0 else 20.0 * math.log10(255.0 / rmse)
                    rows.append({
                        "id": cand["id"],
                        "label": cand["label"],
                        "family": cand["family"],
                        "codec": cand["comp"],
                        "ok": True,
                        "sample_bytes": total_b,
                        "ratio": ratio,
                        "est_bytes": est_bytes,
                        "est_savings_pct": ((src_bytes - est_bytes) / float(src_bytes) * 100.0) if src_bytes else 0.0,
                        "write_mbs": raw_mb / max(t_write, 1e-6),
                        "read_mbs": raw_mb / max(t_read, 1e-6),
                        "rmse": rmse,
                        "max_err": max_err,
                        "psnr": psnr,
                        "note": cand.get("note", ""),
                    })
                else:
                    rows.append({
                        "id": cand["id"],
                        "label": cand["label"],
                        "family": cand["family"],
                        "codec": cand["comp"],
                        "ok": False,
                        "error": err_msg,
                    })
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    ok_rows = sorted([r for r in rows if r["ok"]], key=lambda r: r["est_bytes"])
    bad_rows = [r for r in rows if not r["ok"]]
    return {
        "file": os.path.basename(path),
        "path": os.path.abspath(path),
        "width": w,
        "height": h,
        "bands": nb,
        "dtype": dtype_name,
        "src_bytes": src_bytes,
        "raw_bytes": full_raw,
        "src_compression": src_comp,
        "windows": len(wins),
        "sample_px": sample_px,
        "sample_pct": 100.0 * sample_px / max(1, w * h),
        "recommended_codec": recommended,
        "results": ok_rows + bad_rows,
    }


__all__ = [
    "BLOCK_SIZES",
    "COG_DEFAULT_SUFFIX",
    "COMPRESS_DEFAULT_SUFFIX",
    "COMPRESS_NAMES",
    "DEFAULT_FILTER",
    "EFFORT_LEVELS",
    "FOURTH_BAND_MODES",
    "IF_EXISTS",
    "OptimizerError",
    "PREDICTORS",
    "RESAMPLING_NAMES",
    "compress_one_geotiff",
    "fmt_bytes",
    "fmt_time",
    "gather_inputs",
    "inspect_raster",
    "optimize_one_cog",
    "plan_output_paths",
    "resolve_predictor",
    "run_codec_advisor",
]
