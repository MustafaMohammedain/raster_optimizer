"""Headless CLI for Raster Optimizer (COG, GeoTIFF compress, Inspect, Benchmark).

Examples:
    python -m rasteropt --cli cog ortho.tif -o D:\\Out -c JPEG -q 80
    python -m rasteropt --cli cog D:\\DEMs --recursive -c ZSTD --pixel-size 0.5 --clip boundary.gpkg -o D:\\Out
    python -m rasteropt --cli compress dem.tif -c ZSTD --level 6 --keep-smaller
    python -m rasteropt --cli inspect D:\\Out\\ortho_COG.tif
    python -m rasteropt --cli bench ortho.tif --kind trial
    python -m rasteropt --cli bench big_ortho.tif --kind speed
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from . import __version__, app, cog_base, common, compress, engine


def _add_common_io(p, default_suffix):
    p.add_argument("inputs", nargs="+", help="Input raster files or folders.")
    p.add_argument("-o", "--out", default="", help="Output folder (omit to save next to each input).")
    p.add_argument("--suffix", default=default_suffix, help="Output filename suffix (default: {}).".format(default_suffix))
    p.add_argument("--if-exists", choices=common.IF_EXISTS_MODES, default="rename", help="Existing file policy.")
    p.add_argument("--recursive", action="store_true", help="Include subfolders when an input is a folder.")
    p.add_argument("--filter", default=common.DEFAULT_FILTER, help="Semicolon-separated wildcards for folders.")
    p.add_argument("--single-thread", action="store_true", help="Disable GDAL multithreading.")
    p.add_argument("--cache-mb", type=int, default=0, help="GDAL cache MB (0 = Auto streaming).")
    p.add_argument("--files-at-once", default="auto", help="Parallel small files: auto, 1, 2, 4.")
    p.add_argument("--sparse", action="store_true", help="Skip empty tiles (SPARSE_OK=TRUE).")


def build_parser():
    p = argparse.ArgumentParser(
        prog="python -m rasteropt --cli",
        description="Raster Optimizer CLI — COG conversion, GeoTIFF compression, inspection, and benchmarks.",
    )
    p.add_argument("--version", action="version", version="Raster Optimizer " + __version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    # COG
    pc = sub.add_parser("cog", help="Convert rasters to Cloud Optimized GeoTIFF (COG).")
    _add_common_io(pc, "_COG")
    pc.add_argument("-c", "--compression", choices=cog_base.COMPRESS_NAMES, default="DEFLATE")
    pc.add_argument("--auto-route", action="store_true",
                    help="Pick the codec per file: JPEG for 8-bit RGB / RGB+alpha, ZSTD for float, "
                         "DEFLATE for palette / 1-bit, ZSTD for the rest (-c is then ignored).")
    pc.add_argument("--effort", choices=("fast", "balanced", "max"), default="balanced")
    pc.add_argument("-q", "--quality", type=int, default=80, help="JPEG / WebP quality 1-100.")
    pc.add_argument("--max-z-error", type=float, default=0.0,
                    help="LERC max error per pixel (0 = lossless; e.g. 0.01 = 1 cm for metric DEMs).")
    pc.add_argument("--blocksize", type=int, choices=(256, 512, 1024, 2048), default=512)
    pc.add_argument("--no-overviews", action="store_true", help="Skip building overview pyramid.")
    pc.add_argument("--resampling", choices=("AUTO", "AVERAGE", "NEAREST", "BILINEAR", "CUBIC"), default="AUTO")
    pc.add_argument("--mask-black", action="store_true", help="Make every exact (0,0,0) pixel of a 3-band 8-bit RGB raster transparent (removes black borders).")
    pc.add_argument("--pixel-size", type=float, default=0.0, help="Target pixel size (GSD) in CRS units.")
    pc.add_argument("--pixel-resampling", default="AUTO", help="Warp resampling method for --pixel-size.")
    pc.add_argument("--clip", default="", help="Vector polygon file to clip rasters to.")
    pc.add_argument("--clip-layer", default="", help="Layer name inside --clip vector.")
    pc.add_argument("--clip-where", default="", help="Optional SQL WHERE filter for --clip.")
    pc.add_argument("--clip-mode", choices=("auto", "alpha", "nodata"), default="auto")
    pc.add_argument("--clip-nodata", default="", help="Custom NoData value when --clip-mode=nodata.")
    pc.add_argument("--no-crop", action="store_true", help="Mask outside polygons without cropping bounds.")
    pc.add_argument("--all-touched", action="store_true", help="Include every pixel touched by polygon boundary.")

    # Compress (GeoTIFF)
    pg = sub.add_parser("compress", help="Compress rasters to optimized GeoTIFF.")
    _add_common_io(pg, "_compressed")
    pg.add_argument("-c", "--compression", choices=compress.COMPRESSIONS, default="DEFLATE")
    pg.add_argument("--auto-route", action="store_true",
                    help="Pick the codec per file (same rule as cog --auto-route; -c is then ignored).")
    pg.add_argument("-l", "--level", type=int, default=6, help="DEFLATE ZLEVEL (1-9) or ZSTD_LEVEL (1-22).")
    pg.add_argument("-q", "--quality", type=int, default=85, help="JPEG / WebP quality 1-100.")
    pg.add_argument("--max-z-error", type=float, default=0.0,
                    help="LERC max error per pixel (0 = lossless; e.g. 0.01 = 1 cm for metric DEMs).")
    pg.add_argument("--predictor", choices=compress.PREDICTORS, default="auto")
    pg.add_argument("--no-tile", action="store_true", help="Write stripped TIFF instead of tiled.")
    pg.add_argument("--blocksize", type=int, choices=compress.BLOCK_SIZES, default=512)
    pg.add_argument("--bigtiff", choices=compress.BIGTIFF_MODES, default="IF_SAFER")
    pg.add_argument("--overviews", action="store_true", help="Build internal compressed overviews.")
    pg.add_argument("--ovr-resampling", choices=compress.OVR_RESAMPLINGS, default="AUTO")
    pg.add_argument("--keep-smaller", action="store_true", help="Discard output if larger than source.")

    # Inspect
    pi = sub.add_parser("inspect", help="Inspect rasters & validate COG compliance.")
    pi.add_argument("inputs", nargs="+", help="Raster files to inspect.")
    pi.add_argument("--json", action="store_true", help="Print raw JSON output.")

    # Benchmark
    pb = sub.add_parser("bench", help="Codec Advisor (--kind trial) or Read Speed Test (--kind speed).")
    pb.add_argument("input", help="Sample raster file.")
    pb.add_argument("--kind", choices=("trial", "speed"), default="trial")
    pb.add_argument("--sample", type=int, default=2048, help="Sample size in px (trial).")
    pb.add_argument("--no-spread", action="store_true", help="Use single center window instead of 5-window spread.")
    pb.add_argument("--rows", type=int, default=0, help="Strip height in px (speed, 0 = auto).")
    pb.add_argument("-o", "--out", default="", help="Temp output folder for speed test.")

    return p


def _split_inputs(items):
    files, folders = [], []
    for item in items:
        if os.path.isdir(item):
            folders.append(os.path.abspath(item))
        elif os.path.isfile(item):
            files.append(os.path.abspath(item))
        else:
            print("Warning: not found: {}".format(item), file=sys.stderr)
    return files, folders


def _run_worker(eng, cfg):
    tmp = tempfile.mkdtemp(prefix="rasteropt_cli_")
    cfg_path = os.path.join(tmp, "config.json")
    try:
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        cmd, env = engine.worker_cmd(eng, "--worker", cfg_path)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            tag, _, rest = line.partition("|")
            if tag == "L":
                print(rest, flush=True)
            elif tag not in ("P", "F", "S", "R", "D"):
                print(line, flush=True)
        return proc.wait()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    saved = app.load_settings().get("engine")
    eng = engine.find_best_engine(saved)
    if not eng:
        print("Error: no GDAL Python environment detected (install OSGeo4W, QGIS, or a GDAL wheel).", file=sys.stderr)
        return 2

    if args.cmd == "inspect":
        files, _ = _split_inputs(args.inputs)
        if not files:
            print("Error: no valid input files.", file=sys.stderr)
            return 2
        tmp = tempfile.mkdtemp(prefix="rasteropt_cli_")
        try:
            p = os.path.join(tmp, "req.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"paths": files}, fh)
            cmd, env = engine.worker_cmd(eng, "--inspect", p)
            res = subprocess.run(cmd, capture_output=True, text=True, env=env, encoding="utf-8")
            for ln in res.stdout.splitlines():
                if ln.startswith("@@INSPECT@@"):
                    data = json.loads(ln[len("@@INSPECT@@"):])
                    if args.json:
                        print(json.dumps(data, indent=2))
                    else:
                        for r in data:
                            if not r.get("ok"):
                                print("[ERR] {}: {}".format(r.get("file"), r.get("error")))
                                continue
                            cog = "VALID COG" if (r.get("cog") or {}).get("valid") else "NOT COG"
                            print("[{}] {}  |  {}x{} {}b {}  |  {}  |  {}  |  {} ovr".format(
                                cog, r["file"], r["width"], r["height"], r["bands"], r.get("dtype", "?"),
                                common.fmt_bytes(r.get("size_bytes")), r.get("compression") or "Uncompressed",
                                r.get("overviews", 0)))
                    return 0
            print(res.stderr or res.stdout, file=sys.stderr)
            return 1
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    if args.cmd == "bench":
        cfg = dict(mode="bench", bench=args.kind, path=os.path.abspath(args.input),
                   sample=args.sample, spread=not args.no_spread, rows=args.rows,
                   out_dir=os.path.abspath(args.out) if args.out else "")
        return _run_worker(eng, cfg)

    files, folders = _split_inputs(args.inputs)
    if not files and not folders:
        print("Error: no valid input files or folders.", file=sys.stderr)
        return 2

    base = dict(
        input_files=files, input_folders=folders, recursive=args.recursive, folder_filter=args.filter,
        output_folder=os.path.abspath(args.out) if args.out else "", same_folder=not bool(args.out),
        output_suffix=args.suffix, if_exists=args.if_exists, compression=args.compression,
        auto_route=bool(args.auto_route),
        jpeg_quality=args.quality, max_z_error=getattr(args, "max_z_error", 0.0),
        blocksize=args.blocksize, sparse_tiles=args.sparse,
        multithread=not args.single_thread, cache_mb=args.cache_mb, files_at_once=args.files_at_once,
    )
    if args.cmd == "cog":
        cfg = dict(base, mode="cog", effort=args.effort, overviews=not args.no_overviews,
                   resampling=args.resampling, mask_black=args.mask_black,
                   pixel_size_enabled=args.pixel_size > 0, pixel_size=args.pixel_size,
                   pixel_resampling=args.pixel_resampling,
                   clip_enabled=bool(args.clip), clip_path=os.path.abspath(args.clip) if args.clip else "",
                   clip_layer=args.clip_layer, clip_where=args.clip_where, clip_mode=args.clip_mode,
                   clip_nodata=args.clip_nodata, clip_crop=not args.no_crop, clip_all_touched=args.all_touched)
    else:
        cfg = dict(base, mode="compress", zlevel=args.level, zstd_level=args.level, predictor=args.predictor,
                   tiled=not args.no_tile, bigtiff=args.bigtiff, overviews=args.overviews,
                   ovr_resampling=args.ovr_resampling, keep_smaller=args.keep_smaller)
    return _run_worker(eng, cfg)
