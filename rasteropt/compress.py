"""Compressed (tiled) GeoTIFF engine - ported from Raster Compressor.

Two parts:
  1. Pure-Python option builders (``resolve_predictor``,
     ``build_creation_options``, ``plan_outputs``) usable without GDAL and
     unit-tested directly.
  2. ``RasterCompressor`` running inside the GDAL engine subprocess
     (``gdal`` is injected by ``rasteropt.worker``).

Raster Optimizer additions: WebP compression, mode tag in result rows.
"""
import concurrent.futures as cf
import logging
import os
import sys
import threading
import time

from . import verify
from .common import (DTYPE_BYTES, IF_EXISTS_MODES, BufferedFeedback as _BufferedFeedback,
                     compute_savings, detect_slow_drives, detect_system_resources,
                     file_size_bytes, fmt_bytes, fmt_time, gather_inputs, path_key,
                     paths_refer_to_same_file, real_path_key, route_codec,
                     same_existing_file)

gdal = None  # injected by rasteropt.worker inside the GDAL engine subprocess

# Debug only: nothing is shown unless the host sets up logging.
_log = logging.getLogger(__name__)

COMPRESSIONS = ("DEFLATE", "ZSTD", "LZW", "JPEG", "WEBP", "LERC", "LERC_DEFLATE", "LERC_ZSTD")
LOSSY_COMPRESSIONS = ("JPEG", "WEBP")
# LERC family: lossless at MAX_Z_ERROR=0, error-bounded above it. No TIFF
# PREDICTOR (LERC has its own); LERC_DEFLATE / LERC_ZSTD add a second lossless
# pass whose level is tuned by ZLEVEL / ZSTD_LEVEL respectively.
LERC_COMPRESSIONS = ("LERC", "LERC_DEFLATE", "LERC_ZSTD")
PREDICTORS = ("auto", "1", "2", "3")
BLOCK_SIZES = (256, 512, 1024)
BIGTIFF_MODES = ("IF_SAFER", "IF_NEEDED", "YES", "NO")
OVR_RESAMPLINGS = ("AUTO", "AVERAGE", "NEAREST", "BILINEAR", "CUBIC")
DEFAULT_FILTER = "*.tif;*.tiff;*.img;*.asc"
DEFAULT_SUFFIX = "_compressed"

PARALLEL_MAX_RAW_MB = 256
STREAM_RAW_MB = 1024
STREAM_CACHE_MB = 256
STREAM_TILE_ROWS = 4
STREAM_SRC_ROWS = 3

DTYPE_FLOAT_NAMES = ("Float16", "Float32", "Float64")
DTYPE_INT_NAMES = ("Byte", "Int8", "UInt16", "Int16", "UInt32", "Int32", "UInt64", "Int64")


class CompressError(Exception):
    """Expected user-facing compression or validation error."""


def resolve_predictor(predictor_mode, dtype_name, has_color_table=False, nbits=None):
    """Resolve effective TIFF PREDICTOR ('1', '2', or '3') plus an optional note.

    ``auto`` selects:
      - '3' (floating-point horizontal differencing) for Float32 / Float64
      - '1' (none) for palette / 1-bit / complex rasters
      - '2' (integer horizontal differencing) for Byte / Int / UInt continuous rasters
    """
    mode = str(predictor_mode or "auto").lower()
    is_float = dtype_name in DTYPE_FLOAT_NAMES
    is_int = dtype_name in DTYPE_INT_NAMES

    if mode == "auto":
        if is_float:
            return "3", "auto (Float -> floating-point predictor 3)"
        if has_color_table or nbits == 1:
            return "1", "auto (palette/1-bit -> predictor 1)"
        if is_int:
            return "2", "auto (integer -> horizontal predictor 2)"
        return "1", "auto (complex/other -> predictor 1)"

    if mode == "3" and not is_float:
        fallback = "2" if (is_int and not has_color_table) else "1"
        return fallback, "predictor 3 requires Float32/64; using predictor {} instead".format(fallback)

    if mode in ("1", "2", "3"):
        return mode, None
    return "2", None


def build_creation_options(
    compression="DEFLATE",
    zlevel=6,
    zstd_level=9,
    jpeg_quality=85,
    predictor="auto",
    tiled=True,
    blocksize=512,
    bigtiff="IF_SAFER",
    multithread=True,
    sparse_tiles=False,
    dtype_name="Byte",
    band_count=1,
    has_color_table=False,
    has_alpha=False,
    nbits=None,
    max_z_error=0.0,
):
    """Build GDAL GTiff creationOptions + translate kwargs + diagnostic notes.

    ``has_alpha`` means the LAST band is an alpha (transparency) band; a 4th
    band that is not alpha (NIR, ...) is never turned into a mask.

    Returns ``(creation_options, translate_extra, notes)``.
    Raises ``CompressError`` if compression is incompatible with the source raster.
    """
    comp = str(compression or "DEFLATE").upper()
    if comp not in COMPRESSIONS:
        raise CompressError("Unsupported compression algorithm: {}".format(comp))

    notes = []
    opts = ["COMPRESS={}".format(comp)]
    extra = {}

    if comp == "DEFLATE":
        lvl = max(1, min(9, int(zlevel)))
        opts.append("ZLEVEL={}".format(lvl))
    elif comp == "ZSTD":
        lvl = max(1, min(22, int(zstd_level)))
        opts.append("ZSTD_LEVEL={}".format(lvl))
    elif comp == "WEBP":
        if dtype_name != "Byte" or has_color_table or band_count not in (3, 4):
            raise CompressError(
                "WEBP compression requires 8-bit RGB or RGBA imagery (source: {} band(s), {}{}). "
                "Use JPEG, DEFLATE, ZSTD, or LZW instead.".format(
                    band_count, dtype_name, ", palette" if has_color_table else ""
                )
            )
        if band_count == 4 and not has_alpha:
            raise CompressError(
                "WEBP stores a 4th band as transparency, but band 4 of this raster is not an alpha band "
                "(for example a NIR band) - WebP would change it and the pixels under it. "
                "Use DEFLATE, ZSTD or LZW (lossless) or JPEG instead."
            )
        q = max(1, min(100, int(jpeg_quality)))
        opts.append("WEBP_LEVEL={}".format(q))
        if band_count == 4:
            notes.append("RGBA -> WebP with native alpha")
    elif comp == "JPEG":
        if dtype_name != "Byte":
            raise CompressError(
                "JPEG compression requires 8-bit Byte imagery (source is {}). "
                "Use DEFLATE, ZSTD, or LZW instead.".format(dtype_name)
            )
        if has_color_table:
            raise CompressError(
                "JPEG compression does not support palette (color-table) rasters. "
                "Use DEFLATE, ZSTD, or LZW instead."
            )
        if band_count not in (1, 3, 4):
            raise CompressError(
                "JPEG compression supports 1, 3 (RGB), or 4 (RGBA) bands (source has {}). "
                "Use DEFLATE, ZSTD, or LZW instead.".format(band_count)
            )
        q = max(1, min(100, int(jpeg_quality)))
        opts.append("JPEG_QUALITY={}".format(q))
        if band_count == 3:
            opts.append("PHOTOMETRIC=YCBCR")
        elif band_count == 4 and has_alpha:
            # RGB as YCbCr JPEG; the alpha band becomes an internal 1-bit transparency mask
            opts.append("PHOTOMETRIC=YCBCR")
            extra["bandList"] = [1, 2, 3]
            extra["maskBand"] = 4
            extra["internal_mask"] = True
            notes.append("RGBA -> YCbCr JPEG + internal transparency mask (alpha becomes on/off)")
        elif band_count == 4:
            # Band 4 is data (e.g. NIR), not transparency: keep all 4 bands and do
            # not let GDAL label band 4 as alpha.
            opts.append("PHOTOMETRIC=MINISBLACK")
            notes.append("WARNING: band 4 is not an alpha band - all 4 bands are JPEG-compressed (lossy), "
                         "including band 4; use a lossless codec to keep it exact")

    elif comp in LERC_COMPRESSIONS:
        try:
            mze = max(0.0, float(max_z_error or 0.0))
        except (TypeError, ValueError):
            mze = 0.0
        opts.append("MAX_Z_ERROR={:g}".format(mze))
        # LERC's optional second lossless stage: the level tunes that stage only.
        if comp == "LERC_ZSTD":
            opts.append("ZSTD_LEVEL={}".format(max(1, min(22, int(zstd_level)))))
        elif comp == "LERC_DEFLATE":
            opts.append("ZLEVEL={}".format(max(1, min(9, int(zlevel)))))
        if mze > 0:
            notes.append("LERC error-bounded (lossy): values may change by up to {:g} "
                         "(MAX_Z_ERROR) - use 0 for lossless".format(mze))
        else:
            notes.append("LERC lossless (MAX_Z_ERROR=0)")

    if comp in ("DEFLATE", "ZSTD", "LZW"):
        pred, note = resolve_predictor(predictor, dtype_name, has_color_table=has_color_table, nbits=nbits)
        opts.append("PREDICTOR={}".format(pred))
        if note:
            notes.append(note)

    if tiled:
        bs = int(blocksize) if int(blocksize) in BLOCK_SIZES else 512
        opts.append("TILED=YES")
        opts.append("BLOCKXSIZE={}".format(bs))
        opts.append("BLOCKYSIZE={}".format(bs))
    else:
        opts.append("TILED=NO")

    bt = str(bigtiff or "IF_SAFER").upper()
    if bt not in BIGTIFF_MODES:
        bt = "IF_SAFER"
    opts.append("BIGTIFF={}".format(bt))

    if sparse_tiles:
        opts.append("SPARSE_OK=TRUE")

    opts.append("NUM_THREADS={}".format("ALL_CPUS" if multithread else "1"))
    return opts, extra, notes


def plan_outputs(input_paths, output_folder, suffix=DEFAULT_SUFFIX, if_exists="rename", same_folder=False, exists_fn=None, valid_fn=None, protected_paths=None):
    """Compute non-colliding output paths and skipped indexes.

    Returns ``(out_paths, skipped_indexes, same_file_errors)`` where:
      - ``out_paths`` has the same length as ``input_paths``
      - ``skipped_indexes`` are indices to skip when ``if_exists == 'skip'``
      - ``same_file_errors`` maps index -> error message if output == its own input

    An output never lands on ANOTHER input of the batch (it gets ``_2``,
    ``_3`` ... like two inputs with the same name), so no input is
    overwritten before it is read.
    """
    use_os_samefile = exists_fn is None or exists_fn is os.path.exists
    exists_fn = exists_fn or os.path.exists
    if_exists = if_exists if if_exists in IF_EXISTS_MODES else "rename"
    sfx = "" if suffix is None else str(suffix)
    out_dir_global = os.path.normpath(output_folder) if (output_folder and not same_folder) else ""

    src_norms = [os.path.normpath(p) for p in input_paths]
    src_keys = [path_key(p) for p in src_norms]
    src_reals = [real_path_key(p) for p in src_norms]

    prot_norms = [os.path.normpath(p) for p in (protected_paths or ())]
    prot_keys = {path_key(p) for p in prot_norms}
    prot_reals = {real_path_key(p) for p in prot_norms}

    out_paths = []
    skipped = []
    same_errors = {}
    taken_keys = set()
    taken_reals = set()

    for idx, src_norm in enumerate(src_norms):
        src_key = src_keys[idx]
        src_real = src_reals[idx]

        def _same(p1, p2):
            return use_os_samefile and same_existing_file(p1, p2)

        def _matches_self(cand):
            return path_key(cand) == src_key or real_path_key(cand) == src_real or _same(src_norm, cand)

        def _matches_other_input(cand):
            ck = path_key(cand)
            cr = real_path_key(cand)
            for j, other_norm in enumerate(src_norms):
                if j == idx:
                    continue
                if ck == src_keys[j] or cr == src_reals[j] or _same(other_norm, cand):
                    return True
            return False

        def _matches_protected(cand):
            if not prot_norms:
                return False
            if path_key(cand) in prot_keys or real_path_key(cand) in prot_reals:
                return True
            return any(_same(pp, cand) for pp in prot_norms)

        stem = os.path.splitext(os.path.basename(src_norm))[0]
        target_dir = os.path.dirname(src_norm) if (same_folder or not out_dir_global) else out_dir_global
        base = os.path.join(target_dir, stem + sfx)
        out = base + ".tif"
        n = 1
        while (
            path_key(out) in taken_keys
            or real_path_key(out) in taken_reals
            or _matches_other_input(out)
            or (if_exists != "skip" and _matches_protected(out))
            or (if_exists == "rename" and exists_fn(out) and not _matches_self(out))
        ):
            n += 1
            out = "{}_{}.tif".format(base, n)
        taken_keys.add(path_key(out))
        taken_reals.add(real_path_key(out))
        out_paths.append(os.path.normpath(out))

        if _matches_self(out):
            same_errors[idx] = (
                "Output would overwrite the source file — set a non-empty suffix or choose a different output folder."
            )
            continue

        if if_exists == "skip" and exists_fn(out):
            ok = _matches_protected(out) or (valid_fn(out) if valid_fn is not None else (file_size_bytes(out) > 0))
            if ok:
                skipped.append(idx)

    return out_paths, skipped, same_errors


def replace_output(tmp_path, out_path):
    """Move a finished temporary output onto ``out_path``.

    Side files that described a previous file at ``out_path`` (``.aux.xml``,
    ``.ovr``, ``.msk``) are removed - GDAL would otherwise apply that file's
    georeferencing, statistics or overviews to the new one - and the
    temporary file's own ``.aux.xml`` / ``.msk`` follow it."""
    os.replace(tmp_path, out_path)
    for side in (".aux.xml", ".ovr", ".msk"):
        new_side, old_side = tmp_path + side, out_path + side
        try:
            if os.path.exists(new_side):
                os.replace(new_side, old_side)
            elif os.path.exists(old_side):
                os.remove(old_side)
        except OSError:
            pass


# ── GDAL compression engine ───────────────────────────────────────────────────
class RasterCompressor:
    """Batch GeoTIFF compressor running inside the GDAL engine subprocess."""

    def run(self, cfg, feedback):
        batch_start = time.time()

        input_files = cfg.get("input_files") or []
        input_folders = [f for f in (cfg.get("input_folders") or []) if f]
        recursive = bool(cfg.get("recursive", False))
        folder_filter = cfg.get("folder_filter") or DEFAULT_FILTER

        compression = str(cfg.get("compression") or "DEFLATE").upper()
        zlevel = max(1, min(9, int(cfg.get("zlevel", 6))))
        zstd_level = max(1, min(22, int(cfg.get("zstd_level", 9))))
        jpeg_quality = max(1, min(100, int(cfg.get("jpeg_quality", 85))))
        try:
            max_z_error = max(0.0, float(cfg.get("max_z_error", 0) or 0))
        except (TypeError, ValueError):
            max_z_error = 0.0
        predictor = str(cfg.get("predictor") or "auto").lower()
        tiled = bool(cfg.get("tiled", True))
        blocksize = int(cfg.get("blocksize", 512))
        if blocksize not in BLOCK_SIZES:
            blocksize = 512
        bigtiff = str(cfg.get("bigtiff") or "IF_SAFER").upper()
        if bigtiff not in BIGTIFF_MODES:
            bigtiff = "IF_SAFER"
        sparse_tiles = bool(cfg.get("sparse_tiles", False))
        build_overviews = bool(cfg.get("overviews", False))
        ovr_resampling = str(cfg.get("ovr_resampling") or "AUTO").upper()
        if ovr_resampling not in OVR_RESAMPLINGS:
            ovr_resampling = "AUTO"
        multithread = bool(cfg.get("multithread", True))
        cache_mb = int(cfg.get("cache_mb", 0) or 0)
        files_at_once = str(cfg.get("files_at_once") or "auto")
        keep_smaller = bool(cfg.get("keep_smaller", False))

        same_folder = bool(cfg.get("same_folder", False))
        output_folder = (cfg.get("output_folder") or "").strip()
        if output_folder:
            output_folder = os.path.normpath(output_folder)
        if not same_folder and not output_folder:
            raise CompressError("Choose an output folder (or enable 'Save next to source file').")
        output_suffix = DEFAULT_SUFFIX if cfg.get("output_suffix") is None else str(cfg.get("output_suffix"))
        if_exists = str(cfg.get("if_exists") or "rename")
        if if_exists not in IF_EXISTS_MODES:
            if_exists = "rename"

        # Collect input paths (folder scans leave out earlier outputs of this tool)
        own_outputs = []
        input_paths = gather_inputs(input_files, input_folders, folder_filter, recursive,
                                    exclude_suffix=output_suffix, excluded=own_outputs)

        if not input_paths:
            raise CompressError("No input rasters found. Add files or folders with matching rasters.")

        # Verify GDAL driver & requested compression support
        auto_route = bool(cfg.get("auto_route", False))
        drv = gdal.GetDriverByName("GTiff")
        if drv is None:
            raise CompressError("GDAL GTiff driver is not available.")
        driver_opts = drv.GetMetadataItem("DMD_CREATIONOPTIONLIST") or ""
        zstd_ok = "ZSTD" in driver_opts
        if not auto_route and compression not in driver_opts:
            raise CompressError(
                "{} compression is not supported by this GDAL build ({}). "
                "Choose DEFLATE or LZW, or pick another GDAL build.".format(
                    compression, gdal.VersionInfo("RELEASE_NAME")
                )
            )

        gdal.UseExceptions()
        # PAM stays enabled: CRS, geotransform and NoData kept in a source's
        # .aux.xml must reach the output (sources are only read, never changed).

        # Resource tuning
        cpu_count, total_mb, avail_mb = detect_system_resources()
        self._avail_mb = avail_mb
        cache_auto = cache_mb <= 0
        is_32bit = sys.maxsize <= 2 ** 32
        if cache_auto:
            if avail_mb:
                cache_mb = int(min(8192, max(min(1024, avail_mb * 0.35), avail_mb * 0.25)))
            else:
                cache_mb = 1024
            if is_32bit:
                cache_mb = min(cache_mb, 512)
        if avail_mb is not None and avail_mb < 1024:
            feedback.push_info(
                "  WARNING: only {:.0f} MB RAM free — close other apps for faster, safer processing.".format(avail_mb)
            )
        gdal.SetCacheMax(cache_mb * 1024 * 1024)
        self._cache_mb = cache_mb
        self._cache_auto = cache_auto

        if multithread:
            gdal.SetConfigOption("GDAL_NUM_THREADS", "ALL_CPUS")
        else:
            gdal.SetConfigOption("GDAL_NUM_THREADS", "1")

        if not same_folder and output_folder:
            os.makedirs(output_folder, exist_ok=True)

        n_files = len(input_paths)
        w = 62
        feedback.push_info("=" * w)
        feedback.push_info("  RASTER OPTIMIZER  ·  GeoTIFF  --  {} file(s)".format(n_files))
        feedback.push_info("=" * w)
        feedback.push_info("  GDAL         : {}".format(gdal.VersionInfo("RELEASE_NAME")))
        feedback.push_info("  Python       : {}".format(sys.executable))
        feedback.push_info("  CPU threads  : {} ({})".format(cpu_count, "ALL_CPUS" if multithread else "1"))
        feedback.push_info(
            "  System RAM   : {}".format(
                "{:.0f} MB total / {:.0f} MB available".format(total_mb, avail_mb)
                if total_mb
                else "detection unavailable"
            )
        )
        feedback.push_info(
            "  GDAL cache   : {} MB ({})".format(cache_mb, "auto-tuned" if cache_auto else "manual")
        )
        lvl_desc = (
            "ZLEVEL={}".format(zlevel)
            if compression == "DEFLATE"
            else "ZSTD_LEVEL={}".format(zstd_level)
            if compression == "ZSTD"
            else "QUALITY={}".format(jpeg_quality)
            if compression in LOSSY_COMPRESSIONS
            else "MAX_Z_ERROR={:g}{}".format(max_z_error, "" if max_z_error > 0 else " (lossless)")
            if compression in LERC_COMPRESSIONS
            else "lossless"
        )
        feedback.push_info("  Compression  : {}  ({})".format(compression, lvl_desc))
        if compression not in LOSSY_COMPRESSIONS and compression not in LERC_COMPRESSIONS:
            feedback.push_info("  Predictor    : {}".format(predictor.upper()))
        feedback.push_info(
            "  Layout       : {}".format("TILED ({}x{})".format(blocksize, blocksize) if tiled else "STRIPPED")
        )
        feedback.push_info("  BigTIFF      : {}".format(bigtiff))
        if sparse_tiles:
            feedback.push_info("  Sparse tiles : Yes (empty tiles omitted)")
        if build_overviews:
            feedback.push_info("  Overviews    : Internal pyramid ({})".format(ovr_resampling))
        feedback.push_info(
            "  Output       : {}".format("Same folder as each input" if same_folder else output_folder)
        )
        feedback.push_info("  Suffix       : {}".format(output_suffix or "(none)"))
        feedback.push_info("  If exists    : {}".format(if_exists))
        if keep_smaller:
            feedback.push_info("  Size guard   : Skip keeping output if larger than source")
        if own_outputs:
            feedback.push_info("  Left out     : {} file(s) in the input folder(s) that are earlier outputs "
                               "(name ends with '{}'), e.g. {}".format(
                                   len(own_outputs), output_suffix, os.path.basename(own_outputs[0])))
        feedback.push_info("=" * w)
        feedback.push_info("")

        # Plan outputs & detect skips
        out_paths, skipped, same_errors = plan_outputs(
            input_paths,
            output_folder,
            suffix=output_suffix,
            if_exists=if_exists,
            same_folder=same_folder,
            valid_fn=self._output_valid,
            protected_paths=own_outputs,
        )

        results = []
        for idx in skipped:
            src_path = input_paths[idx]
            out_path = out_paths[idx]
            stem = os.path.splitext(os.path.basename(src_path))[0]
            sv = compute_savings(file_size_bytes(src_path), file_size_bytes(out_path))
            res = dict(
                index=idx,
                name=os.path.basename(src_path),
                stem=stem,
                mode="compress",
                status="SKIPPED",
                elapsed=0.0,
                input=src_path,
                output=out_path,
                **sv,
            )
            results.append(res)
            feedback.file_result(res)
            feedback.push_info("  Skip : {} (exists: {})".format(os.path.basename(src_path), os.path.basename(out_path)))
        if skipped:
            feedback.push_info("")

        todo = [i for i in range(n_files) if i not in skipped]

        # Decide parallel worker count for small files
        raw_sizes = self._raw_sizes(input_paths, todo)
        workers, small, par_note = self._plan_parallel(
            input_paths, out_paths, todo, raw_sizes, files_at_once, cpu_count, avail_mb
        )
        if par_note:
            feedback.push_info("  Parallel     : {}".format(par_note))
            feedback.push_info("")
        elif workers > 1:
            feedback.push_info(
                "  Parallel     : {} small file(s), {} at a time (<= {} MB uncompressed each)".format(
                    len(small), workers, PARALLEL_MAX_RAW_MB
                )
            )
            feedback.push_info("")

        large = [i for i in todo if i not in small]
        log_lock = threading.Lock()
        params = dict(
            compression=compression,
            auto_route=auto_route,
            zstd_ok=zstd_ok,
            zlevel=zlevel,
            zstd_level=zstd_level,
            jpeg_quality=jpeg_quality,
            max_z_error=max_z_error,
            predictor=predictor,
            tiled=tiled,
            blocksize=blocksize,
            bigtiff=bigtiff,
            sparse_tiles=sparse_tiles,
            build_overviews=build_overviews,
            ovr_resampling=ovr_resampling,
            multithread=multithread,
            keep_smaller=keep_smaller,
        )

        def one_file(idx, fb, announce):
            src_path = input_paths[idx]
            out_path = out_paths[idx]
            fname = os.path.basename(src_path)
            stem = os.path.splitext(fname)[0]
            if announce:
                feedback.set_file(len(results), n_files, fname, idx)
            fb.push_info("-" * w)
            fb.push_info("  [{}/{}]  {}".format(idx + 1, n_files, fname))
            fb.push_info("  In  : {}".format(src_path))
            fb.push_info("  Out : {}".format(out_path))
            t0 = time.time()
            orig_bytes = file_size_bytes(src_path)
            status = "OK"
            meta = {}
            try:
                if idx in same_errors:
                    raise CompressError(same_errors[idx])
                meta = self._compress_one(src_path, out_path, fb, params)
                if meta.get("kept_original"):
                    status = "SKIPPED_LARGER"
            except Exception as exc:
                status = str(exc) or exc.__class__.__name__
                fb.push_info("  ERROR: {}".format(status))
            elapsed = time.time() - t0
            fin_bytes = file_size_bytes(out_path) if status == "OK" else meta.get("attempted_bytes", 0)
            sv = compute_savings(orig_bytes, fin_bytes if status == "OK" else orig_bytes)
            if status == "OK":
                speed = (orig_bytes / 1048576.0) / max(elapsed, 0.001)
                sign = "-" if sv["reduction_pct"] >= 0 else "+"
                fb.push_info(
                    "  DONE  {} -> {}  ({}{:.1f}% | Saved: {})  in {} ({:.1f} MB/s)".format(
                        fmt_bytes(orig_bytes),
                        fmt_bytes(fin_bytes),
                        sign,
                        abs(sv["reduction_pct"]),
                        fmt_bytes(sv["saved_bytes"]),
                        fmt_time(elapsed),
                        speed,
                    )
                )
            elif status == "SKIPPED_LARGER":
                fb.push_info(
                    "  NOTE  Output ({}) was larger than input ({}) — removed per size guard.".format(
                        fmt_bytes(meta.get("attempted_bytes", 0)), fmt_bytes(orig_bytes)
                    )
                )
            fb.push_info("")
            res = dict(
                index=idx,
                name=fname,
                stem=stem,
                mode="compress",
                status=status,
                elapsed=elapsed,
                input=src_path,
                output=out_path,
                options=meta.get("options") or [],
                dtype=meta.get("dtype"),
                dims=meta.get("dims"),
                bands=meta.get("bands"),
                src_compression=meta.get("src_compression"),
                compression=meta.get("compression"),
                notes=meta.get("notes") or [],
                verified=bool(meta.get("verified")) and status == "OK",
                attempted_bytes=meta.get("attempted_bytes"),
                **sv,
            )
            with log_lock:
                if fb is not feedback:
                    fb.flush_to(feedback)
                results.append(res)
                feedback.file_result(res)
            return res

        # Run large files sequentially (all threads per file)
        for idx in large:
            if feedback.is_canceled():
                feedback.push_info("Cancelled by user after {}/{} files.".format(len(results), n_files))
                break
            one_file(idx, feedback, True)

        # Run small files (parallel if workers > 1)
        if small and not feedback.is_canceled():
            if workers <= 1:
                for idx in small:
                    if feedback.is_canceled():
                        feedback.push_info("Cancelled by user after {}/{} files.".format(len(results), n_files))
                        break
                    one_file(idx, feedback, True)
            else:
                def task(i):
                    if feedback.is_canceled():
                        return None
                    return one_file(i, _BufferedFeedback(feedback), False)

                feedback.set_file(len(results), n_files, "{} files at once".format(workers))
                feedback.set_stage("Compressing {} small files in parallel".format(workers))
                with cf.ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = [ex.submit(task, i) for i in small]
                    for fut in cf.as_completed(futs):
                        fut.result()
                        with log_lock:
                            feedback.set_file(len(results), n_files, "{} files at once".format(workers))
                            feedback.set_stage("Compressing {} small files in parallel".format(workers))
                if feedback.is_canceled():
                    feedback.push_info("Cancelled by user after {}/{} files.".format(len(results), n_files))

        feedback.set_file(n_files, n_files)

        # Batch summary
        total_elapsed = time.time() - batch_start
        ok_rows = [r for r in results if r["status"] == "OK"]
        skip_rows = [r for r in results if r["status"] in ("SKIPPED", "SKIPPED_LARGER")]
        fail_rows = [r for r in results if r["status"] not in ("OK", "SKIPPED", "SKIPPED_LARGER")]

        feedback.push_info("=" * w)
        feedback.push_info("  COMPRESSION RESULTS")
        feedback.push_info("=" * w)
        feedback.push_info("  Files compressed : {} / {}".format(len(ok_rows), n_files))
        if skip_rows:
            feedback.push_info("  Skipped          : {}".format(len(skip_rows)))
        if fail_rows:
            feedback.push_info("  Failed           : {}".format(len(fail_rows)))
        if ok_rows:
            tot_orig = sum(r["original_bytes"] for r in ok_rows)
            tot_fin = sum(r["final_bytes"] for r in ok_rows)
            tot_sv = compute_savings(tot_orig, tot_fin)
            feedback.push_info("  Original size    : {}".format(fmt_bytes(tot_orig)))
            feedback.push_info("  Final size       : {}".format(fmt_bytes(tot_fin)))
            sign = "-" if tot_sv["reduction_pct"] >= 0 else "+"
            feedback.push_info(
                "  Reduction        : {}{:.1f}%".format(sign, abs(tot_sv["reduction_pct"]))
            )
            feedback.push_info("  Total saved      : {}".format(fmt_bytes(tot_sv["saved_bytes"])))
        feedback.push_info("  Total time       : {}".format(fmt_time(total_elapsed)))
        feedback.push_info("=" * w)

        return len(ok_rows), n_files, len(skip_rows)

    def _compress_one(self, src_path, out_path, fb, p):
        if paths_refer_to_same_file(src_path, out_path):
            raise CompressError(
                "Output would overwrite the source file — set a non-empty suffix or choose a different output folder."
            )
        fb.set_stage("Opening source")
        src_ds = gdal.Open(src_path, gdal.GA_ReadOnly)
        if src_ds is None:
            raise CompressError("Could not open raster: {}".format(src_path))

        tmp_path = os.path.join(
            os.path.dirname(out_path),
            ".{}.rc_tmp_{}_{}.tif".format(
                os.path.splitext(os.path.basename(out_path))[0],
                os.getpid(),
                threading.get_ident(),
            ),
        )
        set_local = getattr(gdal, "SetThreadLocalConfigOption", gdal.SetConfigOption)
        get_local = getattr(gdal, "GetThreadLocalConfigOption", gdal.GetConfigOption)
        try:
            width = src_ds.RasterXSize
            height = src_ds.RasterYSize
            nb = src_ds.RasterCount
            if nb <= 0:
                raise CompressError("Raster has no bands.")
            b1 = src_ds.GetRasterBand(1)
            dtype_name = gdal.GetDataTypeName(b1.DataType)
            has_ct = (
                b1.GetColorTable() is not None
                or b1.GetColorInterpretation() == gdal.GCI_PaletteIndex
            )
            nbits_meta = (b1.GetMetadata("IMAGE_STRUCTURE") or {}).get("NBITS")
            nbits = int(nbits_meta) if (nbits_meta and str(nbits_meta).isdigit()) else None
            # Only a LAST band marked as alpha is transparency (RGBA); a 4th
            # band such as NIR is data and must stay a band.
            alpha_last = src_ds.GetRasterBand(nb).GetColorInterpretation() == gdal.GCI_AlphaBand
            alpha_suspect = alpha_last and verify.alpha_looks_like_data(src_ds)
            src_img_struct = src_ds.GetMetadata("IMAGE_STRUCTURE") or {}
            src_comp = src_img_struct.get("COMPRESSION") or "NONE"
            bx, by = b1.GetBlockSize()

            fb.push_info(
                "  Info : {}x{} | {} band(s) | {} | source: {} ({}x{})".format(
                    width, height, nb, dtype_name, src_comp, bx, by
                )
            )

            # Adaptive streaming block cache for large rasters
            if self._cache_auto:
                bps = DTYPE_BYTES.get(dtype_name, 4)
                raw_mb = (width * height * nb * bps) / 1048576.0
                if raw_mb > STREAM_RAW_MB:
                    out_row_mb = (width * nb * bps * p["blocksize"]) / 1048576.0
                    src_row_mb = (width * nb * bps * min(max(1, by), height)) / 1048576.0
                    need_mb = max(out_row_mb * STREAM_TILE_ROWS, src_row_mb * STREAM_SRC_ROWS)
                    limit = (
                        max(self._cache_mb, self._avail_mb * 0.6)
                        if (self._avail_mb and sys.maxsize > 2 ** 32)
                        else self._cache_mb
                    )
                    stream_mb = int(min(limit, max(STREAM_CACHE_MB, need_mb)))
                    gdal.SetCacheMax(stream_mb * 1024 * 1024)
                    fb.push_info("  Cache: {} MB streaming ({:.1f} GB uncompressed)".format(stream_mb, raw_mb / 1024.0))
                else:
                    gdal.SetCacheMax(self._cache_mb * 1024 * 1024)

            eff_comp = p["compression"]
            eff_pred = p["predictor"]
            if p.get("auto_route"):
                # a band marked alpha that holds data-like values is not routed to JPEG
                eff_comp = route_codec(dtype_name, nb, has_color_table=has_ct, nbits=nbits,
                                       alpha_last=alpha_last and not alpha_suspect, zstd_ok=p.get("zstd_ok"))
                eff_pred = "auto"
                fb.push_info(
                    "  Auto : {} ({} band(s), {}{}{})".format(
                        eff_comp, nb, dtype_name, ", palette" if has_ct else "",
                        ", band 4 not alpha -> lossless" if (nb == 4 and not alpha_last and dtype_name == "Byte"
                                                             and not has_ct) else
                        ", band 4 is marked alpha but holds data-like values -> lossless" if (
                            nb == 4 and alpha_suspect and eff_comp != "JPEG") else ""
                    )
                )

            creation_opts, extra, notes = build_creation_options(
                compression=eff_comp,
                zlevel=p["zlevel"],
                zstd_level=p["zstd_level"],
                jpeg_quality=p["jpeg_quality"],
                max_z_error=p.get("max_z_error", 0.0),
                predictor=eff_pred,
                tiled=p["tiled"],
                blocksize=p["blocksize"],
                bigtiff=p["bigtiff"],
                multithread=p["multithread"],
                sparse_tiles=p["sparse_tiles"],
                dtype_name=dtype_name,
                band_count=nb,
                has_color_table=has_ct,
                has_alpha=alpha_last,
                nbits=nbits,
            )
            fb.push_info("  Opts : {}".format(" ".join(creation_opts)))
            for note in notes:
                fb.push_info("  Note : {}".format(note))
            if alpha_suspect and extra.get("maskBand"):
                fb.push_info("  WARNING: band {} is marked as alpha, but most of its values are neither 0 nor 255 - "
                             "if it is data (e.g. NIR) it will be lost: JPEG keeps only an on/off mask. "
                             "Use a lossless codec to keep it.".format(nb))
            if eff_comp in LOSSY_COMPRESSIONS and not extra.get("maskBand") and any(
                    src_ds.GetRasterBand(i).GetNoDataValue() is not None for i in range(1, nb + 1)):
                fb.push_info("  Note : NoData + {}: lossy compression changes pixel values next to "
                             "NoData areas, so a thin edge may no longer match the NoData value".format(eff_comp))

            os.makedirs(os.path.dirname(out_path), exist_ok=True)

            build_ovr = bool(p["build_overviews"]) and max(width, height) > p["blocksize"]
            translate_weight = 75 if build_ovr else 100

            def translate_cb(complete, _msg, _data):
                if fb.is_canceled():
                    return 0
                fb.set_progress(int(round(complete * translate_weight)))
                return 1

            translate_kwargs = dict(
                format="GTiff",
                creationOptions=creation_opts,
                callback=translate_cb,
            )
            if "bandList" in extra:
                translate_kwargs["bandList"] = extra["bandList"]
            if "maskBand" in extra:
                translate_kwargs["maskBand"] = extra["maskBand"]

            fb.set_stage("Compressing ({})".format(eff_comp))
            expected = verify.snapshot(src_ds)
            prev_mask_opt = get_local("GDAL_TIFF_INTERNAL_MASK")
            if extra.get("internal_mask"):
                # thread-local: other files may be compressed at the same time
                set_local("GDAL_TIFF_INTERNAL_MASK", "YES")
            try:
                out_ds = gdal.Translate(tmp_path, src_ds, **translate_kwargs)
                if out_ds is None:
                    if fb.is_canceled():
                        raise CompressError("Cancelled")
                    raise CompressError("gdal.Translate returned no dataset.")
                out_ds.FlushCache()
                out_ds = None
            finally:
                if extra.get("internal_mask"):
                    set_local("GDAL_TIFF_INTERNAL_MASK", prev_mask_opt)

            if fb.is_canceled():
                raise CompressError("Cancelled")

            # Optional internal overviews (same codec / predictor as the main image)
            if build_ovr:
                self._build_overviews(tmp_path, dict(p, compression=eff_comp, predictor=eff_pred),
                                      has_ct, dtype_name, fb, base_pct=translate_weight, nbits=nbits)
                if fb.is_canceled():
                    raise CompressError("Cancelled")

            # The written file must still hold the same bands, georeferencing and NoData
            fb.set_stage("Verifying output")
            errors, warnings = verify.compare(expected, tmp_path, alpha_to_mask=bool(extra.get("maskBand")))
            for wmsg in warnings:
                fb.push_info("  Check: {}".format(wmsg))
            if errors:
                raise CompressError("Output check failed - " + "; ".join(errors))

            # Optional size guard
            src_bytes = file_size_bytes(src_path)
            tmp_bytes = file_size_bytes(tmp_path)
            if p["keep_smaller"] and src_bytes > 0 and tmp_bytes >= src_bytes:
                self._remove_quiet(tmp_path)
                return dict(
                    options=creation_opts,
                    dtype=dtype_name,
                    dims="{}x{}".format(width, height),
                    bands=nb,
                    src_compression=src_comp,
                    compression=eff_comp,
                    notes=notes,
                    kept_original=True,
                    attempted_bytes=tmp_bytes,
                )

            # Atomic rename onto final destination (stale side files of an old output removed)
            replace_output(tmp_path, out_path)
            fb.set_progress(100)
            return dict(
                options=creation_opts,
                dtype=dtype_name,
                dims="{}x{}".format(width, height),
                bands=nb,
                src_compression=src_comp,
                compression=eff_comp,
                notes=notes,
                kept_original=False,
                verified=True,
                attempted_bytes=tmp_bytes,
            )
        except Exception:
            # Clean up any temp artifact left by this thread
            self._remove_quiet(tmp_path)
            raise
        finally:
            src_ds = None

    def _build_overviews(self, tif_path, p, has_ct, dtype_name, fb, base_pct=75, nbits=None):
        ds = gdal.Open(tif_path, gdal.GA_Update)
        if ds is None:
            return
        try:
            max_dim = max(ds.RasterXSize, ds.RasterYSize)
            factors = []
            f = 2
            while max_dim // f >= p["blocksize"] // 2 and f <= 1024:
                factors.append(f)
                f *= 2
                if max_dim // f < p["blocksize"]:
                    factors.append(f)
                    break
            if not factors:
                factors = [2]
            resamp = p["ovr_resampling"]
            if resamp == "AUTO":
                resamp = "NEAREST" if (has_ct or nbits == 1) else "AVERAGE"
            fb.set_stage("Building {} overview levels ({})".format(len(factors), resamp))

            comp = p["compression"]
            local_opts = {
                "COMPRESS_OVERVIEW": comp,
                "GDAL_TIFF_OVR_BLOCKSIZE": str(p["blocksize"]),
                "INTERLEAVE_OVERVIEW": "PIXEL",
                "BIGTIFF_OVERVIEW": p["bigtiff"],
            }
            if comp == "JPEG":
                local_opts["PHOTOMETRIC_OVERVIEW"] = "YCBCR" if ds.RasterCount == 3 else "MINISBLACK"
                local_opts["JPEG_QUALITY_OVERVIEW"] = str(p["jpeg_quality"])
            elif comp == "WEBP":
                local_opts["WEBP_LEVEL_OVERVIEW"] = str(p["jpeg_quality"])
            elif comp in LERC_COMPRESSIONS:
                # LERC overviews: match the main MAX_Z_ERROR; no TIFF predictor.
                try:
                    mze = max(0.0, float(p.get("max_z_error", 0) or 0))
                except (TypeError, ValueError):
                    mze = 0.0
                local_opts["MAX_Z_ERROR_OVERVIEW"] = "{:g}".format(mze)
            else:
                pred, _ = resolve_predictor(p["predictor"], dtype_name, has_color_table=has_ct, nbits=nbits)
                local_opts["PREDICTOR_OVERVIEW"] = pred

            # Thread-local: several small files may build overviews at the same time,
            # and a process-wide option would leak one file's codec into another.
            set_local = getattr(gdal, "SetThreadLocalConfigOption", gdal.SetConfigOption)
            get_local = getattr(gdal, "GetThreadLocalConfigOption", gdal.GetConfigOption)
            saved = {k: get_local(k) for k in local_opts}
            for k, v in local_opts.items():
                set_local(k, v)
            try:
                def ovr_cb(complete, _msg, _data):
                    if fb.is_canceled():
                        return 0
                    fb.set_progress(base_pct + int(round(complete * (100 - base_pct))))
                    return 1

                ds.BuildOverviews(resamp, factors, callback=ovr_cb)
                ds.FlushCache()
            finally:
                for k, v in saved.items():
                    set_local(k, v)
        finally:
            ds = None

    @staticmethod
    def _output_valid(path):
        try:
            ds = gdal.Open(path, gdal.GA_ReadOnly)
            ok = ds is not None and ds.RasterCount > 0
            ds = None
            return ok
        except Exception:
            return False

    @staticmethod
    def _remove_quiet(path):
        for suffix in ("", ".msk", ".ovr", ".aux.xml"):
            p = path + suffix
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    @staticmethod
    def _raw_sizes(paths, indexes):
        raw = {}
        for i in indexes:
            try:
                ds = gdal.Open(paths[i], gdal.GA_ReadOnly)
                if ds is None or not ds.RasterCount:
                    continue
                bps = max(1, gdal.GetDataTypeSize(ds.GetRasterBand(1).DataType) // 8)
                raw[i] = (ds.RasterXSize * ds.RasterYSize * ds.RasterCount * bps) / 1048576.0
                ds = None
            except Exception as exc:
                _log.debug('raw size not read for %s: %s', paths[i], exc)
        return raw

    @staticmethod
    def _plan_parallel(input_paths, out_paths, todo, raw, files_at_once, cpu_count, avail_mb):
        small = [i for i in todo if i in raw and raw[i] <= PARALLEL_MAX_RAW_MB]
        if len(small) < 2 or files_at_once == "1":
            return 1, small, None
        if files_at_once == "auto":
            slow = detect_slow_drives([input_paths[i] for i in small] + [os.path.dirname(out_paths[i]) for i in small])
            if slow:
                drives = ", ".join("{} ({})".format(k, v) for k, v in sorted(slow.items()))
                return 1, small, "1 at a time (detected slow/network drive: {})".format(drives)
            by_cpu = max(1, min(8, cpu_count // 4))
            by_ram = max(1, int((avail_mb or 4096) // 2048))
            workers = min(len(small), by_cpu, by_ram)
            return workers, small, None
        try:
            n = max(1, min(8, int(files_at_once)))
        except ValueError:
            n = 1
        return min(len(small), n), small, None

