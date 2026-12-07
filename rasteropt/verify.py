"""Post-write checks: does the written file still describe the same data?

Runs inside the GDAL engine subprocess (``gdal`` is injected by
``rasteropt.worker``).  The engines take a ``snapshot`` of the dataset they
hand to GDAL and ``compare`` it with the file GDAL wrote, before that file
replaces an existing output.  A failed check fails the file instead of
silently delivering a raster that lost bands, georeferencing or NoData.
"""
import logging
import math

gdal = None     # injected by rasteropt.worker

# Debug only: nothing is shown unless the host sets up logging.
_log = logging.getLogger(__name__)


def snapshot(ds):
    """Facts about ``ds`` that a compression / COG copy must keep."""
    nb = ds.RasterCount
    srs = ds.GetSpatialRef()
    gt = ds.GetGeoTransform(can_return_null=True)
    bands = [ds.GetRasterBand(i) for i in range(1, nb + 1)]
    return dict(
        width=ds.RasterXSize, height=ds.RasterYSize, bands=nb,
        dtype=gdal.GetDataTypeName(bands[0].DataType) if bands else None,
        srs_wkt=srs.ExportToWkt() if srs is not None else None,
        gt=tuple(gt) if gt else None,
        nodata=[b.GetNoDataValue() for b in bands],
        alpha_last=bool(bands) and bands[-1].GetColorInterpretation() == gdal.GCI_AlphaBand,
    )


_ALPHA_SCAN_MAX_PIXELS = 32_000_000
_NIR_DESC_TOKENS = ("nir", "near_ir", "near-ir", "infrared", "swir", "rededge", "red_edge", "thermal")


def alpha_looks_like_data(ds, window=512, max_pixels=_ALPHA_SCAN_MAX_PIXELS):
    """True when the last band is marked as alpha but holds data rather than
    strictly binary 0/255 transparency (typical of RGB+NIR saved with GDAL
    defaults). Scans across the full band and fails safe to True on errors
    or oversized rasters so intermediate data values are never lost."""
    nb = ds.RasterCount
    if nb < 2:
        return False
    b = ds.GetRasterBand(nb)
    if b.GetColorInterpretation() != gdal.GCI_AlphaBand:
        return False
    if b.DataType != gdal.GDT_Byte:
        return True
    desc = (b.GetDescription() or "").strip().lower()
    if any(tok in desc for tok in _NIR_DESC_TOKENS):
        return True
    w, h = ds.RasterXSize, ds.RasterYSize
    if w * h > max_pixels:
        return True
    try:
        bx, by = b.GetBlockSize()
    except Exception:
        bx, by = 512, 512
    step_x = max(1, min(w, bx or 512))
    step_y = max(1, min(h, by or 512))
    if step_x == w and step_y < 512:
        step_y = min(h, 512)
    try:
        for yoff in range(0, h, step_y):
            ys = min(step_y, h - yoff)
            for xoff in range(0, w, step_x):
                xs = min(step_x, w - xoff)
                data = b.ReadRaster(xoff, yoff, xs, ys)
                if not data:
                    return True
                if len(data) != data.count(0) + data.count(255):
                    return True
    except Exception:
        return True
    return False


def _same_number(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, float) and math.isnan(a):
        return isinstance(b, float) and math.isnan(b)
    if isinstance(b, float) and math.isnan(b):
        return False
    return a == b or abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def compare(expected, path, alpha_to_mask=False):
    """Compare the written file with ``expected`` (a ``snapshot``).

    ``alpha_to_mask``: the last (alpha) band was turned into an internal mask
    (JPEG), so the output has one band less and must carry a mask.
    Returns ``(errors, warnings)``: lists of short messages."""
    errors, warnings = [], []
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        return ["the written file cannot be opened"], warnings
    try:
        got = snapshot(ds)
        want_bands = expected["bands"] - (1 if alpha_to_mask else 0)
        if got["alpha_last"] and not expected["alpha_last"] and not alpha_to_mask:
            errors.append("band {} became an alpha (transparency) band".format(got["bands"]))
        if (got["width"], got["height"]) != (expected["width"], expected["height"]):
            errors.append("size changed: {}x{} -> {}x{}".format(
                expected["width"], expected["height"], got["width"], got["height"]))
        if got["bands"] != want_bands:
            errors.append("band count changed: expected {}, written {}".format(want_bands, got["bands"]))
        if got["dtype"] != expected["dtype"]:
            errors.append("data type changed: {} -> {}".format(expected["dtype"], got["dtype"]))
        if expected["srs_wkt"] and not got["srs_wkt"]:
            errors.append("coordinate system was lost")
        elif expected["srs_wkt"] and got["srs_wkt"]:
            try:
                from osgeo import osr
                a, b = osr.SpatialReference(), osr.SpatialReference()
                a.ImportFromWkt(expected["srs_wkt"])
                b.ImportFromWkt(got["srs_wkt"])
                if not a.IsSame(b, ["IGNORE_DATA_AXIS_TO_SRS_AXIS_MAPPING=YES",
                                    "CRITERION=EQUIVALENT_EXCEPT_AXIS_ORDER_GEOGCRS"]):
                    warnings.append("coordinate system is written differently - check it")
            except Exception as exc:
                _log.debug('coordinate systems not compared: %s', exc)
        if expected["gt"] and not got["gt"]:
            errors.append("georeferencing (geotransform) was lost")
        elif expected["gt"] and got["gt"] and not all(
                _same_number(float(x), float(y)) for x, y in zip(expected["gt"], got["gt"])):
            errors.append("georeferencing (geotransform) changed")
        for i in range(min(want_bands, got["bands"])):
            want_nd, got_nd = expected["nodata"][i], got["nodata"][i]
            if want_nd is not None and got_nd is None:
                errors.append("NoData value of band {} was lost".format(i + 1))
                break
            if want_nd is not None and not _same_number(float(want_nd), float(got_nd)):
                errors.append("NoData value of band {} changed: {} -> {}".format(i + 1, want_nd, got_nd))
                break
        if alpha_to_mask and got["bands"]:
            if not ds.GetRasterBand(1).GetMaskFlags() & gdal.GMF_PER_DATASET:
                errors.append("transparency mask is missing (alpha band was not converted)")
    finally:
        ds = None
    return errors, warnings
