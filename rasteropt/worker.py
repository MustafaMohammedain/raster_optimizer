"""Subprocess entry points that run inside the GDAL engine Python.

    python -m rasteropt --worker  cfg.json   batch (cfg["mode"]: cog | compress | bench)
    python -m rasteropt --inspect req.json   prints @@INSPECT@@[...]
    python -m rasteropt --thumb   req.json   prints @@THUMB@@{...}
    python -m rasteropt --vector  req.json   prints @@VECTOR@@{...}

Exit code of --worker: 0 all done, 3 done but some files failed, 1 nothing
done, 2 setup error (no GDAL, bad settings, no inputs).

GDAL's .aux.xml (PAM) side files stay enabled so CRS / NoData kept in them
are read; nothing here writes one (see inspector._KeepAuxXml).
"""
import json
import os
import sys
import traceback

from .common import PipeFeedback, keep_system_awake, reconfigure_utf8


def _load_gdal():
    from osgeo import gdal
    from . import bench, cog, cog_clip, cog_helpers, cog_plan, compress, inspector, verify
    for mod in (bench, cog, cog_clip, cog_helpers, cog_plan, compress, inspector, verify):
        mod.gdal = gdal
    gdal.UseExceptions()
    return gdal


def run_worker(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    mode = cfg.get("mode") or "cog"
    fb = PipeFeedback(cfg.get("cancel_file"), cfg.get("log_file"), cfg.get("stream_file"))
    try:
        if cfg.get("log_file"):
            fb.push_info("Log file: " + cfg["log_file"])
        if mode != "bench" and keep_system_awake():
            fb.push_info("Windows is kept awake until this batch ends (no idle sleep).")
        try:
            _load_gdal()
        except Exception as exc:
            fb.push_info("ERROR: cannot import GDAL in {}:\n  {!r}".format(sys.executable, exc))
            fb.push_info('Open the GDAL engine window to select or install GDAL.')
            fb.done(0, 0)
            return 2
        from . import bench, cog, compress
        known = (cog.COGError, compress.CompressError, bench.BenchError)
        try:
            if mode == "compress":
                ok, count, skipped = compress.RasterCompressor().run(cfg, fb)
            elif mode == "bench":
                ok, count, skipped = bench.run(cfg, fb)
            else:
                ok, count, skipped = cog.COGConverter().run(cfg, fb)
        except known as exc:
            fb.push_info("ERROR: {}".format(exc))
            fb.done(0, 0)
            return 2
        except Exception:
            fb.push_info("UNEXPECTED ERROR:\n" + traceback.format_exc())
            fb.done(0, 0)
            return 2
        fb.done(ok, count, skipped)
        if fb.failed and (ok or skipped):
            return 3            # finished, but some files failed
        return 0 if (ok or skipped) else 1
    finally:
        fb.close()


def _emit(marker, obj):
    print(marker + json.dumps(obj, default=str), flush=True)


def run_inspect(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        paths = json.load(fh).get("paths") or []
    try:
        _load_gdal()
    except Exception as exc:
        _emit("@@INSPECT@@", {"error": "Cannot import GDAL: {!r}".format(exc)})
        return 2
    from . import inspector
    out = []
    for p in paths:
        try:
            out.append(inspector.inspect_raster(p))
        except Exception as exc:
            out.append(dict(path=p, file=os.path.basename(p), ok=False, error=repr(exc)))
    _emit("@@INSPECT@@", out)
    return 0


def run_thumb(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        req = json.load(fh)
    try:
        _load_gdal()
        from . import inspector
        out = inspector.make_thumb(
            req.get("path") or "",
            int(req.get("size") or 640),
            force=bool(req.get("force")),
        )
    except Exception as exc:
        out = dict(error=str(exc) or exc.__class__.__name__)
    _emit("@@THUMB@@", out)
    return 0


def run_stats(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        req = json.load(fh)
    try:
        _load_gdal()
        from . import inspector
        out = inspector.band_stats(req.get("path") or "", approx=bool(req.get("approx", True)))
    except Exception as exc:
        out = dict(error=str(exc) or exc.__class__.__name__)
    _emit("@@STATS@@", out)
    return 0


def run_vector(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        path = json.load(fh).get("path") or ""
    try:
        _load_gdal()
        from . import inspector
        out = inspector.vector_info(path)
    except Exception as exc:
        out = dict(error="Cannot read vector: {}".format(exc))
    _emit("@@VECTOR@@", out)
    return 0


def run_clipcheck(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        req = json.load(fh)
    try:
        _load_gdal()
        from . import inspector
        out = inspector.check_clip_bounds(
            req.get("paths") or [],
            req.get("clip_path") or "",
            req.get("clip_layer") or "",
            req.get("clip_where") or "",
        )
    except Exception as exc:
        out = dict(error=str(exc) or exc.__class__.__name__)
    _emit("@@CLIPCHECK@@", out)
    return 0


def run_dryrun(cfg_path):
    reconfigure_utf8()
    with open(cfg_path, "r", encoding="utf-8") as fh:
        req = json.load(fh)
    try:
        _load_gdal()
        from . import inspector
        out = inspector.dry_run_estimate(req)
    except Exception as exc:
        out = dict(error=str(exc) or exc.__class__.__name__)
    _emit("@@DRYRUN@@", out)
    return 0
