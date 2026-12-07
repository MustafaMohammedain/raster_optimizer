"""Benchmark / advisor engine (runs in the GDAL engine subprocess).

Two benchmarks:

``trial``  Compression advisor.  Encodes representative sample windows of a
           raster with every suitable codec / level (DEFLATE, ZSTD, LZW,
           JPEG, WebP, LERC) and measures size, write and read time and -
           for lossy codecs - the error (RMSE / PSNR / max error, needs
           numpy).  The full-size output is estimated from the sample ratio,
           so a user can pick settings with evidence instead of guessing.

``speed``  GDAL tuning speed test (ported from COG_Speed_Test.py).  Converts
           full-width strips of a big raster to COG with several cache /
           thread setups; each setup reads its OWN strip so every timing is a
           cold disk read.  Ends with a plain disk-read reference and one
           cached repeat.  Nothing in the source is changed.

Result rows are emitted with ``feedback.file_result`` (``R|json``):
``{"kind": "meta", ...}`` once, then one ``{"kind": "trial"|"speed", ...}``
row per measurement.
"""
import math
import os
import shutil
import tempfile
import time

from . import verify
from .common import DTYPE_BYTES, drive_kind, file_size_bytes, fmt_bytes

gdal = None     # injected by rasteropt.worker


class BenchError(Exception):
    pass


# ══════════════════════════════════════════════════════════════════════════════
# Compression trial
# ══════════════════════════════════════════════════════════════════════════════
def _caps():
    drv = gdal.GetDriverByName("GTiff")
    opts = (drv.GetMetadataItem("DMD_CREATIONOPTIONLIST") or "") if drv else ""
    return {k: (k in opts) for k in ("DEFLATE", "ZSTD", "LZW", "JPEG", "WEBP", "LERC")}


def _cand(cid, label, family, comp, opts, apply, note=""):
    return dict(id=cid, label=label, family=family, compression=comp, opts=opts, apply=apply, note=note)


def build_candidates(dtype, nb, has_ct, caps, gdal_ok=True, alpha_last=False, nbits=None):
    """Return the list of candidate encodings suitable for this raster.

    ``alpha_last``: the last band is an alpha band.  A 4th band that is not
    alpha (NIR, ...) is never turned into a mask: JPEG then keeps all 4 bands
    (no YCbCr) and WebP, which would store it as transparency, is not offered."""
    is_float = dtype in ("Float16", "Float32", "Float64")
    is_byte = dtype == "Byte"
    pred = "3" if is_float else ("1" if has_ct else "2")
    out = []
    lossless = [
        ("deflate6", "DEFLATE 6", "DEFLATE", ["ZLEVEL=6"], dict(compression="DEFLATE", effort="balanced", zlevel=6)),
        ("deflate9", "DEFLATE 9", "DEFLATE", ["ZLEVEL=9"], dict(compression="DEFLATE", effort="max", zlevel=9)),
        ("zstd1", "ZSTD 1", "ZSTD", ["ZSTD_LEVEL=1"], dict(compression="ZSTD", effort="fast", zstd_level=1)),
        ("zstd3", "ZSTD 3", "ZSTD", ["ZSTD_LEVEL=3"], dict(compression="ZSTD", effort="balanced", zstd_level=3)),
        ("zstd9", "ZSTD 9", "ZSTD", ["ZSTD_LEVEL=9"], dict(compression="ZSTD", effort="max", zstd_level=9)),
        ("lzw", "LZW", "LZW", [], dict(compression="LZW")),
    ]
    for cid, label, comp, extra, apply in lossless:
        if not caps.get(comp):
            continue
        apply = dict(apply, predictor=pred)
        out.append(_cand(cid, label + " · pred " + pred, "lossless", comp,
                         ["COMPRESS=" + comp, "PREDICTOR=" + pred] + extra, apply))
    if caps.get("LERC") and not has_ct and not is_byte:
        out.append(_cand("lerc0", "LERC+ZSTD · exact", "lossless", "LERC_ZSTD",
                         ["COMPRESS=LERC_ZSTD", "MAX_Z_ERROR=0"],
                         dict(compression="LERC_ZSTD", max_z_error=0),
                         "LERC+ZSTD - lossless"))
        if is_float:
            out.append(_cand("lerc001", "LERC+ZSTD · ±0.01", "lossy", "LERC_ZSTD",
                             ["COMPRESS=LERC_ZSTD", "MAX_Z_ERROR=0.01"],
                             dict(compression="LERC_ZSTD", max_z_error=0.01),
                             "Max error 0.01 units (1 cm for metric DEMs)"))
    lossy_ok = is_byte and not has_ct and nbits != 1
    if lossy_ok and nb in (1, 3, 4) and caps.get("JPEG"):
        for q in (75, 85, 92):
            o = ["COMPRESS=JPEG", "JPEG_QUALITY={}".format(q)]
            if nb == 3 or (nb == 4 and alpha_last):
                o.append("PHOTOMETRIC=YCBCR")
            elif nb == 4:
                o.append("PHOTOMETRIC=MINISBLACK")
            out.append(_cand("jpeg{}".format(q), "JPEG q{}".format(q), "lossy", "JPEG", o,
                             dict(compression="JPEG", jpeg_quality=q),
                             "band 4 is not alpha: all 4 bands lossy" if (nb == 4 and not alpha_last) else ""))
    if lossy_ok and (nb == 3 or (nb == 4 and alpha_last)) and caps.get("WEBP"):
        for q in (75, 90):
            out.append(_cand("webp{}".format(q), "WebP q{}".format(q), "lossy", "WEBP",
                             ["COMPRESS=WEBP", "WEBP_LEVEL={}".format(q)],
                             dict(compression="WEBP", jpeg_quality=q)))
    return out


def _windows(w, h, size, spread):
    """Sample windows (xoff, yoff, xs, ys): one centred window, or the centre
    plus the four quadrant centres (half size each) for a spread sample."""
    if not spread or w <= size or h <= size:
        xs, ys = min(size, w), min(size, h)
        return [((w - xs) // 2, (h - ys) // 2, xs, ys)]
    half = max(256, size // 2)
    xs, ys = min(half, w), min(half, h)
    out = []
    for fx, fy in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
        x0 = int(max(0, min(w - xs, fx * w - xs / 2)))
        y0 = int(max(0, min(h - ys, fy * h - ys / 2)))
        out.append((x0, y0, xs, ys))
    return out


def _numpy():
    try:
        import numpy
        return numpy
    except Exception:
        return None


def _error_metrics(np, ref_ds, test_path, bands, dtype):
    """RMSE / max abs error / PSNR of ``test_path`` vs ``ref_ds`` (numpy)."""
    t = gdal.Open(test_path)
    sq, n, mx = 0.0, 0, 0.0
    for bi in bands:
        a = ref_ds.GetRasterBand(bi).ReadAsArray().astype("float64")
        b = t.GetRasterBand(bi).ReadAsArray().astype("float64")
        d = a - b
        finite = np.isfinite(d)
        d = d[finite]
        if d.size:
            sq += float((d * d).sum())
            n += d.size
            mx = max(mx, float(np.abs(d).max()))
    t = None
    if not n:
        return None
    rmse = math.sqrt(sq / n)
    peak = 255.0 if dtype == "Byte" else None
    psnr = (99.0 if rmse == 0 else 20 * math.log10(peak / rmse)) if peak else None
    return dict(rmse=rmse, max_err=mx, psnr=psnr)


def run_trial(cfg, fb):
    path = cfg.get("path") or ""
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise BenchError("Cannot open raster: " + path)
    w, h, nb = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    if not nb:
        raise BenchError("Raster has no bands.")
    b1 = ds.GetRasterBand(1)
    dtype = gdal.GetDataTypeName(b1.DataType)
    has_ct = b1.GetColorTable() is not None or b1.GetColorInterpretation() == gdal.GCI_PaletteIndex
    alpha_last = (
        ds.GetRasterBand(nb).GetColorInterpretation() == gdal.GCI_AlphaBand
        and not verify.alpha_looks_like_data(ds)
    )
    nbits_md = (b1.GetMetadata("IMAGE_STRUCTURE") or {}).get("NBITS")
    nbits = int(nbits_md) if (nbits_md and str(nbits_md).isdigit()) else None
    bps = DTYPE_BYTES.get(dtype, 4)
    ims = ds.GetMetadata("IMAGE_STRUCTURE") or {}
    size = int(cfg.get("sample") or 2048)
    size = max(256, min(8192, size))
    spread = bool(cfg.get("spread", True))
    wins = _windows(w, h, size, spread)
    sample_px = sum(xs * ys for _, _, xs, ys in wins)
    full_raw = w * h * nb * bps
    caps = _caps()
    cands = build_candidates(dtype, nb, has_ct, caps, alpha_last=alpha_last, nbits=nbits)
    want = set(cfg.get("candidates") or [])
    if want:
        cands = [c for c in cands if c["id"] in want] or cands
    np = _numpy()

    fb.push_info("=" * 62)
    fb.push_info("  COMPRESSION ADVISOR  --  {}".format(os.path.basename(path)))
    fb.push_info("=" * 62)
    fb.push_info("  Raster  : {} x {} x {} band(s) | {}{} | source {}".format(
        w, h, nb, dtype, " palette" if has_ct else "", ims.get("COMPRESSION", "uncompressed")))
    fb.push_info("  Sample  : {} window(s), {:,} px ({:.1f}% of the raster)".format(
        len(wins), sample_px, 100.0 * sample_px / max(1, w * h)))
    fb.push_info("  Codecs  : {}".format(", ".join(c["label"] for c in cands)))
    if not np:
        fb.push_info("  NOTE    : numpy not found in this engine - lossy error metrics are skipped")
    fb.push_info("")
    fb.file_result(dict(kind="meta", mode="trial", file=os.path.basename(path), path=path,
                        width=w, height=h, bands=nb, dtype=dtype, palette=has_ct,
                        src_bytes=file_size_bytes(path), raw_bytes=full_raw,
                        src_compression=ims.get("COMPRESSION"), sample_px=sample_px,
                        windows=len(wins), candidates=len(cands), numpy=bool(np)))

    tmp = tempfile.mkdtemp(prefix="rasteropt_bench_")
    try:
        fb.set_stage("Reading sample windows")
        mems = []
        for i, (x0, y0, xs, ys) in enumerate(wins):
            mems.append(gdal.Translate("", ds, format="MEM", srcWin=[x0, y0, xs, ys]))
            if fb.is_canceled():
                raise BenchError("Cancelled")
        raw_sample = sample_px * nb * bps
        total = len(cands)
        gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")
        for ci, c in enumerate(cands):
            if fb.is_canceled():
                fb.push_info("Cancelled by user.")
                break
            fb.set_file(ci, total, c["label"], ci)
            fb.set_stage("Encoding " + c["label"])
            row = dict(kind="trial", id=c["id"], label=c["label"], family=c["family"],
                       compression=c["compression"], opts=c["opts"], apply=c["apply"], note=c["note"])
            try:
                size_b, t_write, t_read, errs = 0, 0.0, 0.0, []
                for wi, mem in enumerate(mems):
                    out = os.path.join(tmp, "{}_{}.tif".format(c["id"], wi))
                    co = list(c["opts"]) + ["TILED=YES", "BLOCKXSIZE=512", "BLOCKYSIZE=512",
                                            "NUM_THREADS=ALL_CPUS", "BIGTIFF=IF_SAFER"]
                    kw = dict(format="GTiff", creationOptions=co)
                    mask4 = c["compression"] == "JPEG" and nb == 4 and alpha_last
                    if mask4:
                        kw.update(bandList=[1, 2, 3], maskBand=4)
                        gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
                    t0 = time.perf_counter()
                    try:
                        o = gdal.Translate(out, mem, **kw)
                        o.FlushCache()
                        o = None
                    finally:
                        if mask4:
                            gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK", None)
                    t_write += time.perf_counter() - t0
                    size_b += file_size_bytes(out)
                    t0 = time.perf_counter()
                    r = gdal.Open(out)
                    for bi in range(1, r.RasterCount + 1):
                        r.GetRasterBand(bi).ReadRaster()
                    r = None
                    t_read += time.perf_counter() - t0
                    if np is not None and c["family"] == "lossy":
                        m = _error_metrics(np, mem, out, [1, 2, 3] if mask4 else range(1, min(nb, 4) + 1), dtype)
                        if m:
                            errs.append(m)
                    try:
                        os.remove(out)
                    except OSError:
                        pass
                    fb.set_progress(int(100 * (wi + 1) / len(mems)))
                ratio = size_b / float(raw_sample) if raw_sample else 1.0
                raw_mb = raw_sample / 1048576.0
                row.update(bytes=size_b, raw_sample=raw_sample, ratio=ratio,
                           factor=(raw_sample / float(size_b)) if size_b else None,
                           est_bytes=int(ratio * full_raw), write_s=t_write, read_s=t_read,
                           mbps=raw_mb / max(t_write, 1e-6),
                           write_mbs=raw_mb / max(t_write, 1e-6), read_mbs=raw_mb / max(t_read, 1e-6),
                           lossy=c["family"] == "lossy", ok=True)
                if errs:
                    row["rmse"] = max(e["rmse"] for e in errs)
                    row["max_err"] = max(e["max_err"] for e in errs)
                    ps = [e["psnr"] for e in errs if e.get("psnr") is not None]
                    row["psnr"] = min(ps) if ps else None
                elif c["family"] == "lossless":
                    row.update(rmse=0.0, max_err=0.0)
                fb.push_info("  {:<24} {:>10}  ({:5.1f}% of raw)  write {:6.2f}s  read {:6.2f}s{}".format(
                    c["label"], fmt_bytes(size_b), ratio * 100, t_write, t_read,
                    "  PSNR {:.1f} dB".format(row["psnr"]) if row.get("psnr") else
                    "  max err {:.4g}".format(row["max_err"]) if row.get("max_err") else ""))
            except Exception as exc:
                row.update(error=str(exc) or exc.__class__.__name__, ok=False, lossy=c["family"] == "lossy")
                fb.push_info("  {:<24} FAILED: {}".format(c["label"], row["error"]))
            fb.file_result(row)
        fb.set_file(total, total)
        mems = None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    fb.push_info("")
    fb.push_info("  Estimated full sizes assume the sample is representative of the raster.")
    fb.push_info("  COG output adds ~25-33% for the overview pyramid.")
    return len(cands)


# ══════════════════════════════════════════════════════════════════════════════
# GDAL speed test (ported from COG_Speed_Test.py)
# ══════════════════════════════════════════════════════════════════════════════
SPEED_STEPS = [
    # name, cache ('stream' = Raster Optimizer streaming cache), GDAL_NUM_THREADS, GDAL_TIFF_OVR_BLOCKSIZE
    ("B  Optimizer default", "stream", "ALL_CPUS", "512"),
    ("G  1 overview thread", "stream", None, "512"),
    ("C  Fixed 2 GB cache", 2048, None, None),
    ("H  2x streaming cache", "stream2", "ALL_CPUS", "512"),
    ("I  Half the threads", "stream", "HALF", "512"),
]


def _strips(h, rows):
    lo, hi = h // 2 - 8192, h // 2 + 8192
    wins = [(y, min(rows, h - y)) for y in range(0, h, rows) if h - y >= rows // 2]
    fresh = [wv for wv in wins if wv[0] + wv[1] <= lo or wv[0] >= hi]
    used = [wv for wv in wins if wv not in fresh]
    return fresh, used


def run_speed(cfg, fb):
    src = cfg.get("path") or ""
    out_dir = (cfg.get("out_dir") or "").strip() or os.path.dirname(os.path.abspath(src))
    if not os.access(out_dir, os.W_OK):
        out_dir = tempfile.gettempdir()
    ds = gdal.Open(src)
    if ds is None:
        raise BenchError("Cannot open raster: " + src)
    w, h, nb = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    b1 = ds.GetRasterBand(1)
    dtype = gdal.GetDataTypeName(b1.DataType)
    bps = max(1, gdal.GetDataTypeSize(b1.DataType) // 8)
    bx, by = b1.GetBlockSize()
    ims = ds.GetMetadata("IMAGE_STRUCTURE") or {}
    ds = None
    plan = list(SPEED_STEPS) + [("R  Plain disk read", None, None, None)]
    rows = int(cfg.get("rows") or 0)
    if rows <= 0:
        rows = 10240
    fresh, _ = _strips(h, rows)
    while len(fresh) < len(plan) and rows > 256:
        rows = max(256, rows // 2)
        fresh, _ = _strips(h, rows)
    if len(fresh) < len(plan):
        # small rasters: ignore the "possibly cached middle" rule
        fresh = [(y, min(rows, h - y)) for y in range(0, h, rows) if h - y >= rows // 2]
    if len(fresh) < len(plan):
        raise BenchError("Raster too small for a speed test ({} rows; needs at least {} strips).".format(h, len(plan)))
    if dtype == "Byte" and nb in (1, 3, 4):
        comp = ["COMPRESS=JPEG", "QUALITY=75", "OVERVIEW_COMPRESS=JPEG"]
        comp_lbl = "JPEG q75"
    else:
        comp = ["COMPRESS=DEFLATE", "LEVEL=6", "PREDICTOR=YES"]
        comp_lbl = "DEFLATE 6"
    stream_mb = int(max(256, w * nb * bps * 512 / 1048576.0 * 4, w * nb * bps * min(by, h) / 1048576.0 * 3))
    gb = w * rows * nb * bps / 2.0 ** 30
    meta = dict(kind="meta", mode="speed", file=os.path.basename(src), path=src, width=w, height=h,
                src_bytes=file_size_bytes(src),
                bands=nb, dtype=dtype, gdal=gdal.__version__, cpus=gdal.GetNumCPUs(),
                layout="tiles" if bx < w else "strips", block="{}x{}".format(bx, by),
                interleave=ims.get("INTERLEAVE", "?"), src_compression=ims.get("COMPRESSION", "none"),
                src_drive=drive_kind(src), out_drive=drive_kind(out_dir), rows=rows, strip_gb=gb,
                codec=comp_lbl, out_dir=out_dir, stream_mb=stream_mb, steps=len(plan) + 1)
    fb.file_result(meta)
    fb.push_info("GDAL {}  |  {} CPU threads".format(gdal.__version__, gdal.GetNumCPUs()))
    fb.push_info("Source : {}x{} x{} bands | {} {}x{} | interleave {} | compression {}".format(
        w, h, nb, meta["layout"], bx, by, meta["interleave"], meta["src_compression"]))
    fb.push_info("Drives : source {}  |  output {} ({})".format(meta["src_drive"], meta["out_drive"], out_dir))
    fb.push_info("Test   : {} x {} strips ({:.2f} GB uncompressed each), {} COG, 512 px tiles".format(w, rows, gb, comp_lbl))
    fb.push_info("-" * 72)

    vrt = os.path.join(out_dir, "~rasteropt_speedtest.vrt")
    out = os.path.join(out_dir, "~rasteropt_speedtest.tif")
    saved = {k: gdal.GetConfigOption(k) for k in ("GDAL_NUM_THREADS", "GDAL_TIFF_OVR_BLOCKSIZE")}
    old_cache = gdal.GetCacheMax()

    def convert(cache_mb, nthreads, ovr_bs):
        gdal.SetCacheMax(int(cache_mb) * 1024 * 1024)
        gdal.SetConfigOption("GDAL_NUM_THREADS", nthreads)
        gdal.SetConfigOption("GDAL_TIFF_OVR_BLOCKSIZE", ovr_bs)
        t0 = time.time()
        half = [None]

        def cb(c, _m, _d):
            fb.set_progress(int(c * 100))
            if half[0] is None and c >= 0.5:
                half[0] = time.time() - t0
            return 0 if fb.is_canceled() else 1

        gdal.GetDriverByName("COG").CreateCopy(out, gdal.Open(vrt), options=comp + [
            "BLOCKSIZE=512", "NUM_THREADS=ALL_CPUS", "BIGTIFF=IF_SAFER",
            "OVERVIEWS=IGNORE_EXISTING", "OVERVIEW_RESAMPLING=AVERAGE"], callback=cb)
        dt = time.time() - t0
        for p in (out, out + ".aux.xml"):
            if os.path.exists(p):
                os.remove(p)
        return dt, half[0] or 0.0

    total = len(plan) + 1
    try:
        for i, ((name, cache, nthreads, ovr_bs), (y0, n)) in enumerate(zip(plan, fresh)):
            if fb.is_canceled():
                fb.push_info("Cancelled by user.")
                break
            fb.set_file(i, total, name.strip(), i)
            fb.set_stage(name.strip())
            gdal.Translate(vrt, src, format="VRT", srcWin=[0, y0, w, n])
            strip_mb = w * n * nb * bps / 1048576.0
            if name.startswith("R"):
                gdal.SetCacheMax(256 * 1024 * 1024)
                vds = gdal.Open(vrt)
                t0 = time.time()
                for y in range(0, n, 512):
                    vds.ReadRaster(0, y, w, min(512, n - y))
                    fb.set_progress(int(100 * y / max(1, n)))
                dt = time.time() - t0
                vds = None
                row = dict(kind="speed", id="R", label=name[3:].strip(), y0=y0, rows=n, cache_mb=256,
                           seconds=dt, half=None, mbps=strip_mb / max(dt, 1e-6), reference=True,
                           role="reference", ok=True, est_full_s=dt * h / float(max(1, n)))
                fb.push_info("{}  rows {:6d}+                  ->  {:7.1f} s   ({:.0f} MB/s)".format(name, y0, dt, row["mbps"]))
                fb.file_result(row)
                continue
            cache_mb = {"stream": stream_mb, "stream2": 2 * stream_mb}.get(cache, cache)
            if nthreads == "HALF":
                nthreads = str(max(1, gdal.GetNumCPUs() // 2))
            dt, half = convert(cache_mb, nthreads, ovr_bs)
            row = dict(kind="speed", id=name[0], label=name[3:].strip(), y0=y0, rows=n, cache_mb=cache_mb,
                       threads=nthreads or "default", seconds=dt, half=half, mbps=strip_mb / max(dt, 1e-6),
                       role="config", ok=True, est_full_s=dt * h / float(max(1, n)))
            fb.push_info("{}  rows {:6d}+  cache {:5d} MB  ->  {:7.1f} s   (50% at {:.0f} s)".format(name, y0, cache_mb, dt, half))
            fb.file_result(row)
        else:
            y0, n = fresh[0]
            fb.set_file(total - 1, total, "Default again, cached strip", total - 1)
            fb.set_stage("Cached repeat")
            gdal.Translate(vrt, src, format="VRT", srcWin=[0, y0, w, n])
            dt, half = convert(stream_mb, "ALL_CPUS", "512")
            row = dict(kind="speed", id="B2", label="Optimizer default, cached strip", y0=y0, rows=n,
                       cache_mb=stream_mb, threads="ALL_CPUS", seconds=dt, half=half,
                       mbps=w * n * nb * bps / 1048576.0 / max(dt, 1e-6), cached=True,
                       role="cached", ok=True, est_full_s=None)
            fb.push_info("B  again, cached strip  rows {:6d}+  cache {:5d} MB  ->  {:7.1f} s".format(y0, stream_mb, dt))
            fb.file_result(row)
        fb.set_file(total, total)
    finally:
        for p in (vrt, out, out + ".aux.xml"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        for k, v in saved.items():
            gdal.SetConfigOption(k, v)
        gdal.SetCacheMax(old_cache)
    fb.push_info("-" * 72)
    fb.push_info("Done. Lower is better; compare each setup with the plain disk read (the drive limit).")
    return total


def run(cfg, fb):
    kind = cfg.get("bench") or "trial"
    if not cfg.get("path") or not os.path.isfile(cfg.get("path")):
        raise BenchError("Choose an existing raster file to benchmark.")
    gdal.UseExceptions()
    if kind == "speed":
        n = run_speed(cfg, fb)
    else:
        n = run_trial(cfg, fb)
    return n, n, 0
