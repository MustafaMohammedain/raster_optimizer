"""Regression tests for the review of 2026-11-30: one test per bug found.

    python -m unittest discover -s tests -v

The GDAL tests run the real engine subprocess (like test_rasteropt.py) and
are skipped when no GDAL Python is found.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from rasteropt import app as ro_app  # noqa: E402
from rasteropt import bench, common, compress, engine, inspector, verify  # noqa: E402


def web_js():
    """The interface script: its parts in the order index.html loads them."""
    web = PROJECT_DIR / "rasteropt" / "web"
    return "\n".join((web / p).read_text(encoding="utf-8") for p in ro_app.JS_PARTS)


# ══════════════════════════════════════════════════════════════════════════════
# Pure logic (no GDAL needed)
# ══════════════════════════════════════════════════════════════════════════════
class TestPlanningAndRouting(unittest.TestCase):
    def test_output_never_lands_on_another_input(self):
        """Bug 2: site.img -> site.tif used to overwrite the input site.tif."""
        ins = [os.path.join("D:", os.sep, "a", "site.img"), os.path.join("D:", os.sep, "a", "site.tif")]
        outs, skipped, same = compress.plan_outputs(ins, "", "", same_folder=True, exists_fn=lambda p: False)
        self.assertEqual(os.path.basename(outs[0]), "site_2.tif")
        self.assertIn(1, same)              # site.tif -> site.tif is its own input: an error, not a write
        self.assertNotIn(0, same)

    def test_folder_scan_leaves_out_own_outputs_and_temp_files(self):
        with tempfile.TemporaryDirectory() as td:
            for n in ("a.tif", "a_COG.tif", "a_COG_2.tif", "b_COG.tif", ".a.ro_tmp_1_2.tif", ".x.rc_tmp_3_4.tif"):
                Path(td, n).write_text("x")
            left = []
            got = common.gather_inputs([], [td], "*.tif", False, exclude_suffix="_COG", excluded=left)
            self.assertEqual(sorted(os.path.basename(p) for p in got), ["a.tif", "b_COG.tif"])
            self.assertEqual(sorted(os.path.basename(p) for p in left), ["a_COG.tif", "a_COG_2.tif"])
            # a file added one by one is always kept
            got = common.gather_inputs([os.path.join(td, "a_COG.tif")], [td], "*.tif", False, exclude_suffix="_COG")
            self.assertIn("a_COG.tif", [os.path.basename(p) for p in got])
            # no suffix: nothing is left out
            self.assertEqual(len(common.gather_inputs([], [td], "*.tif", False, exclude_suffix="")), 4)

    def test_auto_route_keeps_non_alpha_4th_band_lossless(self):
        """Bug 1: RGB + NIR (4 bands, no alpha) was routed to JPEG and NIR became a mask."""
        r = common.route_codec
        self.assertEqual(r("Byte", 3), "JPEG")
        self.assertEqual(r("Byte", 4, alpha_last=True), "JPEG")
        self.assertEqual(r("Byte", 4, alpha_last=False), "ZSTD")
        self.assertEqual(r("Byte", 4, alpha_last=False, zstd_ok=False), "DEFLATE")
        self.assertEqual(r("Float32", 1), "ZSTD")
        self.assertEqual(r("Byte", 1, has_color_table=True), "DEFLATE")
        self.assertEqual(r("Byte", 1, nbits=1), "DEFLATE")
        self.assertEqual(r("UInt16", 4), "ZSTD")

    def test_webp_refuses_a_non_alpha_4th_band(self):
        with self.assertRaises(compress.CompressError):
            compress.build_creation_options("WEBP", dtype_name="Byte", band_count=4, has_alpha=False)
        opts, _, _ = compress.build_creation_options("WEBP", dtype_name="Byte", band_count=4, has_alpha=True)
        self.assertIn("COMPRESS=WEBP", opts)

    def test_advisor_candidates_respect_alpha(self):
        caps = dict(DEFLATE=True, ZSTD=True, LZW=True, JPEG=True, WEBP=True, LERC=True)
        nir = {c["id"]: c for c in bench.build_candidates("Byte", 4, False, caps, alpha_last=False)}
        self.assertNotIn("webp90", nir)
        self.assertIn("PHOTOMETRIC=MINISBLACK", nir["jpeg85"]["opts"])
        self.assertNotIn("PHOTOMETRIC=YCBCR", nir["jpeg85"]["opts"])
        rgba = {c["id"] for c in bench.build_candidates("Byte", 4, False, caps, alpha_last=True)}
        self.assertIn("webp90", rgba)
        one_bit = {c["id"] for c in bench.build_candidates("Byte", 1, False, caps, nbits=1)}
        self.assertFalse(any(i.startswith(("jpeg", "webp")) for i in one_bit))

    def test_feedback_counts_failed_files(self):
        """Bug 9: a batch with failed files ended as 'done'."""
        lines = []

        class FB(common.PipeFeedback):
            def _emit(self, line):
                lines.append(line)

        fb = FB()
        for st in ("OK", "SKIPPED", "SKIPPED_LARGER", "Cannot open x"):
            fb.file_result(dict(status=st))
        fb.file_result(dict(kind="trial"))          # benchmark rows carry no status
        fb.done(1, 4, 2)
        self.assertEqual(fb.failed, 1)
        self.assertEqual(lines[-1], "D|1|4|2|1")

    def test_out_of_range_nodata_warns_on_integer_bands(self):
        note = inspector.out_of_range_nodata_note([{"band": 1, "dtype": "Byte", "nodata": -10000.0}])
        self.assertIsNotNone(note)
        self.assertEqual(note["lvl"], "warn")
        self.assertIn("-10000", note["detail"])
        self.assertIn("0..255", note["detail"])
        self.assertIsNotNone(inspector.out_of_range_nodata_note([{"band": 2, "dtype": "UInt16", "nodata": 70000}]))
        self.assertIsNone(inspector.out_of_range_nodata_note([{"band": 1, "dtype": "Byte", "nodata": 255}]))
        self.assertIsNone(inspector.out_of_range_nodata_note([{"band": 1, "dtype": "Float32", "nodata": -9999.0}]))
        self.assertIsNone(inspector.out_of_range_nodata_note([{"band": 1, "dtype": "Byte", "nodata": None}]))

    def test_thumb_should_use_mask(self):
        self.assertTrue(inspector.thumb_should_use_mask(None, False, 2, False))   # Byte + GMF_PER_DATASET
        self.assertFalse(inspector.thumb_should_use_mask(None, False, 1, False))  # Byte + GMF_ALL_VALID
        self.assertFalse(inspector.thumb_should_use_mask(4, False, 2, True))      # explicit alpha band
        self.assertFalse(inspector.thumb_should_use_mask(None, True, 2, True))    # indexed palette
        self.assertTrue(inspector.thumb_should_use_mask(None, False, 8, True))    # Float DEM + GMF_NODATA

    def test_plan_outputs_protects_symlinks_and_excluded_files(self):
        with tempfile.TemporaryDirectory() as td:
            img = os.path.join(td, "image.tif")
            existing = os.path.join(td, "image_compressed.tif")
            Path(img).write_text("x", encoding="utf-8")
            Path(existing).write_text("existing", encoding="utf-8")

            orig_realpath = os.path.realpath

            def fake_realpath(p):
                if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(img)):
                    return existing
                return orig_realpath(p)

            with mock.patch("os.path.realpath", side_effect=fake_realpath):
                for mode in ("overwrite", "skip", "rename"):
                    _, _, same = compress.plan_outputs([img], None, suffix="_compressed", if_exists=mode, same_folder=True)
                    self.assertIn(0, same)

            # samefile identity protection
            other = os.path.join(td, "alias.tif")
            other_out = os.path.join(td, "alias_compressed.tif")
            Path(other).write_text("a", encoding="utf-8")
            Path(other_out).write_text("b", encoding="utf-8")
            orig_samefile = os.path.samefile

            def fake_samefile(p1, p2):
                pair = {os.path.normcase(os.path.abspath(p1)), os.path.normcase(os.path.abspath(p2))}
                want = {os.path.normcase(os.path.abspath(other)), os.path.normcase(os.path.abspath(other_out))}
                if pair == want:
                    return True
                return orig_samefile(p1, p2)

            with mock.patch("os.path.samefile", side_effect=fake_samefile):
                for mode in ("overwrite", "skip", "rename"):
                    _, _, same = compress.plan_outputs([other], None, suffix="_compressed", if_exists=mode, same_folder=True)
                    self.assertIn(0, same)

            # Excluded pre-existing file protection
            outs_def, skipped_def, same_def = compress.plan_outputs(
                [img], None, suffix="_compressed", same_folder=True, protected_paths=[existing]
            )
            self.assertEqual(os.path.basename(outs_def[0]), "image_compressed_2.tif")
            self.assertEqual(skipped_def, [])
            self.assertEqual(same_def, {})

            outs_ow, skipped_ow, same_ow = compress.plan_outputs(
                [img], None, suffix="_compressed", if_exists="overwrite", same_folder=True, protected_paths=[existing]
            )
            self.assertEqual(os.path.basename(outs_ow[0]), "image_compressed_2.tif")
            self.assertEqual(skipped_ow, [])
            self.assertEqual(same_ow, {})

            outs_sk, skipped_sk, same_sk = compress.plan_outputs(
                [img], None, suffix="_compressed", if_exists="skip", same_folder=True, protected_paths=[existing]
            )
            self.assertEqual(os.path.basename(outs_sk[0]), "image_compressed.tif")
            self.assertEqual(skipped_sk, [0])
            self.assertEqual(same_sk, {})

    def test_alpha_looks_like_data_scans_beyond_center_and_fails_safe(self):
        class FakeGdal:
            GCI_AlphaBand = 6
            GCI_Undefined = 0
            GDT_Byte = 1
            GDT_UInt16 = 2

        class FakeBand:
            def __init__(self, w, h, block_fn, *, interp=6, dtype=1, desc=""):
                self._w = w
                self._h = h
                self._block_fn = block_fn
                self._interp = interp
                self.DataType = dtype
                self._desc = desc

            def GetColorInterpretation(self):
                return self._interp

            def GetDescription(self):
                return self._desc

            def GetBlockSize(self):
                return 256, 256

            def ReadRaster(self, xoff, yoff, xs, ys):
                return self._block_fn(xoff, yoff, xs, ys)

        class FakeDS:
            def __init__(self, band):
                self.RasterCount = 4
                self.RasterXSize = band._w
                self.RasterYSize = band._h
                self._band = band

            def GetRasterBand(self, _i):
                return self._band

        saved_gdal = verify.gdal
        verify.gdal = FakeGdal
        try:
            # 1) Binary center, non-binary outer block -> True (treat as data)
            def outer_nir(xoff, yoff, xs, ys):
                if xoff == 0 and yoff == 0:
                    return bytes([120] * (xs * ys))
                return bytes([255] * (xs * ys))

            self.assertTrue(verify.alpha_looks_like_data(FakeDS(FakeBand(1024, 1024, outer_nir))))

            # 2) All blocks strictly 0/255 -> False (real alpha)
            self.assertFalse(
                verify.alpha_looks_like_data(
                    FakeDS(FakeBand(512, 512, lambda _x, _y, xs, ys: bytes([0, 255] * ((xs * ys) // 2))))
                )
            )

            # 3) Read exception -> True (fail-safe to lossless)
            def boom(_x, _y, _xs, _ys):
                raise RuntimeError("read failed")

            self.assertTrue(verify.alpha_looks_like_data(FakeDS(FakeBand(512, 512, boom))))

            # 4) NIR band description -> True even without reading pixels
            self.assertTrue(
                verify.alpha_looks_like_data(
                    FakeDS(FakeBand(512, 512, lambda _x, _y, xs, ys: bytes([255] * (xs * ys)), desc="NIR"))
                )
            )

            # 5) Exceeds max_pixels -> True (fail-safe to lossless)
            self.assertTrue(
                verify.alpha_looks_like_data(
                    FakeDS(FakeBand(512, 512, lambda _x, _y, xs, ys: bytes([255] * (xs * ys)))),
                    max_pixels=1000,
                )
            )
        finally:
            verify.gdal = saved_gdal


class TestServerAndWebContract(unittest.TestCase):
    def setUp(self):
        self.saved = (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE,
                      ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG)
        self.td = tempfile.mkdtemp(prefix="ro_srv_")
        ro_app.DATA_DIR, ro_app.SETTINGS_FILE = self.td, os.path.join(self.td, "s.json")
        ro_app.LOCK_FILE, ro_app.JOB_FILE = os.path.join(self.td, "l.json"), os.path.join(self.td, "j.json")
        ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG = os.path.join(self.td, "logs"), os.path.join(self.td, "e.log")

    def tearDown(self):
        (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE,
         ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG) = self.saved
        shutil.rmtree(self.td, ignore_errors=True)

    def test_compress_run_does_not_switch_off_cog_overviews(self):
        """Bug 5: a Compress run saved overviews=false over the COG setting."""
        st = ro_app.AppState.__new__(ro_app.AppState)
        st.settings = {"form": {"mode": "cog", "overviews": True, "blocksize": 1024, "resampling": "AVERAGE"}}
        run_cfg = dict(mode="compress", tiled=False, blocksize=512, overviews=False, resampling="AUTO",
                       ovr_resampling="AUTO", compress_overviews=False, input_files=["x.tif"])
        st.save_form(run_cfg, from_run=True)
        form = st.settings["form"]
        self.assertTrue(form["overviews"])
        self.assertEqual(form["blocksize"], 1024)
        self.assertEqual(form["resampling"], "AVERAGE")
        self.assertEqual(form["mode"], "compress")
        self.assertNotIn("input_files", form)

    def test_partial_failure_is_its_own_state(self):
        job = ro_app.Job.__new__(ro_app.Job)
        job._init_state(dict(mode="cog"), "batch")
        job.log_file = None
        job._finish(3, notify=False)
        self.assertEqual(job.state, "partial")
        job._init_state(dict(mode="cog"), "batch")
        job.log_file = None
        job._handle("D|3|5|1|1")
        self.assertIn("1 failed", job.summary)

    def test_web_page_reads_the_fields_the_server_sends(self):
        """The page read job.log / log_count / file and d.pending - the server
        sends lines / line_count / file_name / pending_paths (empty Log tab,
        dropped launch files); '+ NumPy' called a route that does not exist."""
        js = web_js()
        py = (PROJECT_DIR / "rasteropt" / "app.py").read_text(encoding="utf-8")
        for field in ("lines", "line_count", "file_name", "pending_paths"):
            self.assertTrue(re.search(r"\.{}\b".format(field), js), "app.js never reads ." + field)
        for stale in (r"d\.job\.log\b", r"job\.log_count", r"bench\.log_count", r"d\.pending\b",
                      r"\bj\.file\b", r"\bb\.file\b"):
            self.assertIsNone(re.search(stale, js), "app.js still reads " + stale)
        routes = set(re.findall(r'route == "(/api/[a-z_/]+)"', py))
        called = set(re.findall(r"api\(['`](/api/[a-z_/]+)", js))
        self.assertEqual(called - routes - {"/api/poll", "/api/init"}, set())

    def test_auto_run_next_is_not_lost_or_misused(self):
        """'Auto-run N new files next (on)' never ran: renderJob() cleared
        S.queueNext when the batch ended, before pollOnce read it.  Once that
        works, files that come back after a page reload (the running batch's
        own files, the saved queue) must not count as new files."""
        js = web_js()
        self.assertIsNone(re.search(r"qb\.hidden = true; S\.queueNext = false;", js),
                          "renderRunState still clears the auto-run flag when the batch ends")
        self.assertIn("if (active) S.queueNext = false", js)
        self.assertIn("if (jobActive() && !opts.restore) S.queueNext = true", js)
        self.assertIn("addPaths(d.job.inputs, { restore: true", js)
        self.assertIn("addPaths(queued, { restore: true", js)
        self.assertIn("['done', 'partial'].includes(S.job.state)", js)   # never after Cancel

    def test_app_start_validates_lerc_capabilities_and_max_z_error(self):
        st = ro_app.AppState.__new__(ro_app.AppState)
        st.job = None
        st.bench = None
        st.settings = {"form": {}, "ui": {}, "recipes": {}}
        st.engine = {
            "python": sys.executable,
            "kind": "python",
            "info": {"gdal": "3.12.0", "gtiff": True, "cog": True, "zstd": True, "lerc": False},
        }
        with self.assertRaises(ro_app.AppError) as ctx:
            st.start(dict(mode="cog", compression="LERC_ZSTD", input_files=["x.tif"], same_folder=True))
        self.assertIn("liblerc", str(ctx.exception))

        st.engine["info"].update({"lerc": True, "lerc_zstd": True, "cog_lerc_zstd": True})
        with self.assertRaises(ro_app.AppError) as ctx2:
            st.start(dict(mode="cog", compression="LERC_ZSTD", max_z_error=-0.5, input_files=["x.tif"], same_folder=True))
        self.assertIn("0 or greater", str(ctx2.exception))


# ══════════════════════════════════════════════════════════════════════════════
# GDAL integration (engine subprocess)
# ══════════════════════════════════════════════════════════════════════════════
MAKE_DATA = r"""
import array, math, os
from osgeo import gdal, osr
gdal.UseExceptions()
drv = gdal.GetDriverByName('GTiff')
srs = osr.SpatialReference(); srs.ImportFromEPSG(32640); WKT = srs.ExportToWkt()
GT = (600000.0, 1.0, 0.0, 2600000.0, 0.0, -1.0)

def make(path, w, h, nb, dt, fill, georef=True, co=None, interps=None, nodata=None):
    ds = drv.Create(path, w, h, nb, dt, options=co or [])
    if georef:
        ds.SetGeoTransform(GT); ds.SetProjection(WKT)
    for bi in range(1, nb + 1):
        b = ds.GetRasterBand(bi)
        if interps:
            b.SetColorInterpretation(interps[bi - 1])
        if nodata is not None:
            b.SetNoDataValue(nodata)
        b.WriteRaster(0, 0, w, h, fill(bi, w, h))
    ds = None

def byte_fill(bi, w, h):
    return bytes(((x // 3 + y // 5 + bi * 50) % 251) for y in range(h) for x in range(w))

def alpha_fill(bi, w, h):
    if bi < 4:
        return byte_fill(bi, w, h)
    return bytes(0 if (x < 40 or y < 40) else 255 for y in range(h) for x in range(w))

def ramp_fill(bi, w, h):               # every value 0..255 equally often
    return bytes((x % 256) for y in range(h) for x in range(w))

def float_fill(value_at):
    def f(bi, w, h):
        return array.array('f', (value_at(x, y) for y in range(h) for x in range(w))).tobytes()
    return f

G = gdal
make(os.path.join(D, 'rgbn.tif'), 600, 600, 4, G.GDT_Byte, byte_fill,
     interps=[G.GCI_RedBand, G.GCI_GreenBand, G.GCI_BlueBand, G.GCI_Undefined])
make(os.path.join(D, 'rgba.tif'), 600, 600, 4, G.GDT_Byte, alpha_fill,
     interps=[G.GCI_RedBand, G.GCI_GreenBand, G.GCI_BlueBand, G.GCI_AlphaBand])
make(os.path.join(D, 'dem.tif'), 1200, 1200, 1, G.GDT_Float32,
     float_fill(lambda x, y: 100.0 + 10 * math.sin(x * 0.01) + 5 * math.cos(y * 0.013)), nodata=-9999.0)
make(os.path.join(D, 'dem_nan.tif'), 600, 600, 1, G.GDT_Float32,
     float_fill(lambda x, y: float('nan') if x < 30 else 50.0 + x * 0.1), nodata=float('nan'))
make(os.path.join(D, 'ramp.tif'), 512, 512, 1, G.GDT_Byte, ramp_fill)
make(os.path.join(D, 'square1024.tif'), 1024, 1024, 1, G.GDT_Byte, byte_fill)
make(os.path.join(D, 'strips1024.tif'), 1024, 1024, 1, G.GDT_Byte, byte_fill)     # GTiff default: strips
make(os.path.join(D, 'bit1.tif'), 800, 800, 1, G.GDT_Byte, lambda bi, w, h: bytes(((x // 50 + y // 50) % 2) for y in range(h) for x in range(w)), co=['NBITS=1'])
ds = drv.Create(os.path.join(D, 'pal.tif'), 800, 800, 1, G.GDT_Byte)
ds.SetGeoTransform(GT); ds.SetProjection(WKT)
ct = G.ColorTable()
for i, c in enumerate(((200, 30, 30, 255), (30, 200, 30, 255), (30, 30, 200, 255))):
    ct.SetColorEntry(i, c)
ds.GetRasterBand(1).SetColorTable(ct)
ds.GetRasterBand(1).WriteRaster(0, 0, 800, 800, bytes((x // 300) for y in range(800) for x in range(800)))
ds = None
# georeferencing + NoData only in a .aux.xml side file
make(os.path.join(D, 'aux.tif'), 600, 600, 1, G.GDT_Byte, byte_fill, georef=False)
with open(os.path.join(D, 'aux.tif.aux.xml'), 'w') as fh:
    fh.write('<PAMDataset><SRS>%s</SRS><GeoTransform>600000, 1, 0, 2600000, 0, -1</GeoTransform>'
             '<PAMRasterBand band="1"><NoDataValue>7</NoDataValue></PAMRasterBand></PAMDataset>'
             % WKT.replace('&', '&amp;').replace('<', '&lt;').replace('"', '&quot;'))
# RGB + NIR written with GDAL defaults: band 4 is LABELLED alpha but holds NIR values
make(os.path.join(D, 'rgbn_default.tif'), 600, 600, 4, G.GDT_Byte, byte_fill)
# same stem, two inputs: site.tiff -> site.tif would hit the input site.tif
os.makedirs(os.path.join(D, 'same'))
make(os.path.join(D, 'same', 'site.tiff'), 300, 300, 1, G.GDT_Byte, byte_fill)
make(os.path.join(D, 'same', 'site.tif'), 800, 800, 1, G.GDT_Byte, byte_fill)
open(os.path.join(D, 'broken.tif'), 'w').write('not a raster')
open(os.path.join(D, 'clip.geojson'), 'w').write(
    '{"type":"FeatureCollection","crs":{"type":"name","properties":{"name":"EPSG:32640"}},'
    '"features":[{"type":"Feature","properties":{},"geometry":{"type":"Polygon","coordinates":'
    '[[[600010,2599990],[600400,2599990],[600400,2599600],[600010,2599600],[600010,2599990]]]}}]}')
print('CREATED_OK')
"""

PROBE = r"""
import json, sys
from osgeo import gdal
gdal.UseExceptions()
out = {}
for key, path in json.loads(sys.argv[1]).items():
    ds = gdal.Open(path)
    b = ds.GetRasterBand(1)
    sr = ds.GetSpatialRef()
    gt = ds.GetGeoTransform(can_return_null=True)
    out[key] = dict(
        bands=ds.RasterCount, w=ds.RasterXSize, h=ds.RasterYSize,
        interps=[gdal.GetColorInterpretationName(ds.GetRasterBand(i).GetColorInterpretation())
                 for i in range(1, ds.RasterCount + 1)],
        mask_flags=b.GetMaskFlags(), nodata=b.GetNoDataValue(), crs=sr.GetName() if sr else None,
        gt=list(gt) if gt else None, ims=ds.GetMetadata('IMAGE_STRUCTURE') or {},
        ovr_ims=[], band_md5=[], ovr_count=b.GetOverviewCount())
    import hashlib
    for i in range(1, ds.RasterCount + 1):
        out[key]['band_md5'].append(hashlib.md5(ds.GetRasterBand(i).ReadRaster()).hexdigest())
    for d in range(2, 2 + b.GetOverviewCount()):
        try:
            o = gdal.Open('GTIFF_DIR:{}:{}'.format(d, path))
            out[key]['ovr_ims'].append(o.GetMetadata('IMAGE_STRUCTURE') or {})
        except Exception as exc:
            out[key]['ovr_ims'].append({'error': str(exc)})
print('@@PROBE@@' + json.dumps(out))
"""


class TestGDALRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = engine.find_best_engine()
        if cls.eng is None:
            raise unittest.SkipTest("No GDAL Python environment on this machine.")
        cls.tmp = tempfile.mkdtemp(prefix="ro_regr_")
        cls.D = os.path.join(cls.tmp, "data")
        os.makedirs(cls.D)
        out = cls._engine_py("D = {!r}\n".format(cls.D) + MAKE_DATA)
        assert "CREATED_OK" in out, out

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "tmp", None):
            shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _engine_py(cls, code, *args):
        env = dict(cls.eng.get("env") or os.environ)
        env["PYTHONPATH"] = str(PROJECT_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        res = subprocess.run([cls.eng["python"], "-c", code] + list(args), capture_output=True, text=True,
                             env=env, timeout=600)
        if res.returncode:
            raise RuntimeError(res.stdout + res.stderr)
        return res.stdout

    def _probe(self, **paths):
        out = self._engine_py(PROBE, json.dumps(paths))
        return json.loads(out.split("@@PROBE@@", 1)[1].splitlines()[0])

    def p(self, *parts):
        return os.path.join(self.D, *parts)

    def _worker(self, cfg, flag="--worker"):
        path = os.path.join(self.tmp, "cfg_{}.json".format(time.time_ns()))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        cmd, env = engine.worker_cmd(self.eng, flag, path)
        res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600, encoding="utf-8")
        rows = [json.loads(ln[2:]) for ln in res.stdout.splitlines() if ln.startswith("R|")]
        return res.returncode, res.stdout + res.stderr, rows

    def _marker(self, log, marker):
        return json.loads(log.split(marker, 1)[1].splitlines()[0])

    # ── bug 1 ────────────────────────────────────────────────────────────────
    def test_bug1_nir_band_is_never_turned_into_a_mask(self):
        out = os.path.join(self.tmp, "b1")
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("rgbn.tif")], output_folder=out,
                                          compression="JPEG", jpeg_quality=85))
        self.assertEqual(rows[0]["status"], "OK", log)
        jp = rows[0]["output"]
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("rgbn.tif")], output_folder=out,
                                          output_suffix="_webp", compression="WEBP", jpeg_quality=85))
        self.assertIn("not an alpha band", rows[0]["status"], log)       # refused, file not written
        self.assertFalse(os.path.exists(rows[0]["output"]))
        auto = {}
        for mode in ("compress", "cog"):
            rc, log, rows = self._worker(dict(mode=mode, input_files=[self.p("rgbn.tif")], output_folder=out,
                                              output_suffix="_auto_" + mode, auto_route=True, compression="JPEG"))
            self.assertEqual(rows[0]["status"], "OK", log)
            auto[mode] = rows[0]["output"]
        pr = self._probe(src=self.p("rgbn.tif"), jpeg=jp, c=auto["compress"], g=auto["cog"])
        self.assertEqual(pr["jpeg"]["bands"], 4)
        self.assertNotEqual(pr["jpeg"]["interps"][3], "Alpha")
        self.assertFalse(pr["jpeg"]["mask_flags"] & 2, "band 4 must not become a mask")
        for k in ("c", "g"):                         # Auto-route: lossless, NIR exact
            self.assertIn(pr[k]["ims"].get("COMPRESSION"), ("ZSTD", "DEFLATE"))
            self.assertEqual(pr[k]["band_md5"], pr["src"]["band_md5"])

    def test_bug1_band_labelled_alpha_but_holding_data(self):
        """GDAL labels band 4 of a plain 4-band 8-bit GeoTIFF as alpha; Auto-route
        must not turn such a NIR band into a mask, and explicit JPEG warns."""
        out = os.path.join(self.tmp, "b1d")
        pr = self._probe(s=self.p("rgbn_default.tif"))["s"]
        self.assertEqual(pr["interps"][3], "Alpha")          # the premise of this test
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("rgbn_default.tif")], output_folder=out,
                                          auto_route=True, compression="JPEG"))
        self.assertEqual(rows[0]["status"], "OK", log)
        o = self._probe(o=rows[0]["output"])["o"]
        self.assertEqual(o["bands"], 4)
        self.assertEqual(o["band_md5"], pr["band_md5"])     # lossless, NIR exact
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("rgbn_default.tif")], output_folder=out,
                                          compression="JPEG"))
        self.assertIn("marked as alpha, but most of its values", log)
        rc, log, _ = self._worker({"paths": [self.p("rgbn_default.tif"), self.p("rgba.tif")]}, "--inspect")
        a, b = self._marker(log, "@@INSPECT@@")
        self.assertTrue(a["alpha_suspect"])
        self.assertFalse(b["alpha_suspect"])

    def test_bug1_rgba_alpha_still_becomes_a_mask(self):
        out = os.path.join(self.tmp, "b1a")
        outs = {}
        for mode in ("compress", "cog"):
            rc, log, rows = self._worker(dict(mode=mode, input_files=[self.p("rgba.tif")], output_folder=out,
                                              output_suffix="_" + mode, compression="JPEG", jpeg_quality=85))
            self.assertEqual(rows[0]["status"], "OK", log)
            self.assertTrue(rows[0].get("verified"), rows[0])
            outs[mode] = rows[0]["output"]
        pr = self._probe(**outs)
        for k in outs:
            self.assertEqual(pr[k]["bands"], 3, pr[k])
            self.assertTrue(pr[k]["mask_flags"] & 2, pr[k])          # GMF_PER_DATASET: internal mask

    # ── bug 2 ────────────────────────────────────────────────────────────────
    def test_bug2_outputs_never_overwrite_another_input(self):
        for mode in ("compress", "cog"):
            work = os.path.join(self.tmp, "b2_" + mode)
            shutil.copytree(self.p("same"), work)
            before = self._probe(t=os.path.join(work, "site.tif"))["t"]
            rc, log, rows = self._worker(dict(mode=mode, input_files=[os.path.join(work, "site.tiff"),
                                                                       os.path.join(work, "site.tif")],
                                              same_folder=True, output_suffix="", if_exists="overwrite",
                                              compression="DEFLATE", files_at_once="1"))
            after = self._probe(t=os.path.join(work, "site.tif"))["t"]
            self.assertEqual(after["band_md5"], before["band_md5"], log)
            self.assertEqual(os.path.basename(rows[0]["output"]), "site_2.tif")
            self.assertEqual(rows[0]["status"], "OK", log)
            self.assertIn("overwrite the source", rows[1]["status"])

    # ── bug 3 ────────────────────────────────────────────────────────────────
    def test_bug3_cancelled_cog_keeps_previous_output(self):
        out = os.path.join(self.tmp, "b3")
        cfg = dict(mode="cog", input_files=[self.p("dem.tif")], output_folder=out, compression="DEFLATE")
        rc, log, rows = self._worker(cfg)
        self.assertEqual(rows[0]["status"], "OK", log)
        target = rows[0]["output"]
        with open(target, "rb") as fh:
            before = fh.read()
        code = r"""
import json, sys
from osgeo import gdal
from rasteropt import worker, cog
from rasteropt.common import PipeFeedback
worker._load_gdal()
class FB(PipeFeedback):
    hit = False
    def set_progress(self, pct):
        if pct >= 20:
            FB.hit = True
    setProgress = set_progress
    def is_canceled(self):
        return FB.hit
    isCanceled = is_canceled
cog.COGConverter().run(json.loads(sys.argv[1]), FB())
"""
        self._engine_py(code, json.dumps(cfg))
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(sorted(os.listdir(out)), [os.path.basename(target)])     # no temp leftovers

    # ── bug 4 ────────────────────────────────────────────────────────────────
    def test_bug4_aux_xml_georeferencing_and_nodata_are_kept(self):
        out = os.path.join(self.tmp, "b4")
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("aux.tif")], output_folder=out,
                                          compression="DEFLATE"))
        self.assertEqual(rows[0]["status"], "OK", log)
        pr = self._probe(o=rows[0]["output"])["o"]
        self.assertEqual(pr["crs"], "WGS 84 / UTM zone 40N")
        self.assertEqual(pr["gt"][:2], [600000.0, 1.0])
        self.assertEqual(pr["nodata"], 7.0)
        aux = self.p("aux.tif.aux.xml")
        with open(aux, "rb") as fh:
            aux_before = fh.read()
        rc, log, _ = self._worker({"paths": [self.p("aux.tif")]}, "--inspect")
        rep = self._marker(log, "@@INSPECT@@")[0]
        self.assertEqual(rep.get("epsg"), "EPSG:32640", rep)
        self.assertEqual(rep.get("nodata"), 7.0)
        # inspection, statistics and previews never write .aux.xml next to user files
        for path in (self.p("aux.tif"), self.p("dem.tif")):
            self._worker({"path": path, "approx": False}, "--stats")
            self._worker({"path": path, "size": 128}, "--thumb")
        with open(aux, "rb") as fh:
            self.assertEqual(fh.read(), aux_before)
        self.assertFalse(os.path.exists(self.p("dem.tif.aux.xml")))

    def test_overwrite_removes_stale_side_files(self):
        out = os.path.join(self.tmp, "side")
        os.makedirs(out)
        stale = os.path.join(out, "ramp_compressed.tif.ovr")
        Path(stale).write_text("old overviews")
        Path(stale[:-4] + ".aux.xml").write_text("<PAMDataset/>")
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("ramp.tif")], output_folder=out,
                                          compression="LZW"))
        self.assertEqual(rows[0]["status"], "OK", log)
        self.assertFalse(os.path.exists(stale))
        self.assertFalse(os.path.exists(stale[:-4] + ".aux.xml"))

    # ── bug 6 ────────────────────────────────────────────────────────────────
    def test_bug6_cog_audit_power_of_two_sizes(self):
        out = os.path.join(self.tmp, "b6")
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("square1024.tif")], output_folder=out,
                                          compression="DEFLATE", blocksize=512))
        self.assertEqual(rows[0]["status"], "OK", log)
        rc, log, _ = self._worker({"paths": [rows[0]["output"], self.p("strips1024.tif")]}, "--inspect")
        cog_rep, strip_rep = self._marker(log, "@@INSPECT@@")
        self.assertTrue(cog_rep["cog"]["valid"], cog_rep["checks"])
        self.assertTrue(all(o["tiled"] for o in cog_rep["bands_detail"][0]["overviews"]))
        self.assertFalse(strip_rep["tiled"])
        self.assertFalse(strip_rep["cog"]["valid"])

    # ── bug 7 ────────────────────────────────────────────────────────────────
    def test_bug7_auto_route_overviews_use_the_routed_codec(self):
        out = os.path.join(self.tmp, "b7")
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.p("dem.tif")], output_folder=out,
                                          auto_route=True, compression="JPEG", overviews=True, blocksize=256))
        self.assertEqual(rows[0]["status"], "OK", log)
        pr = self._probe(o=rows[0]["output"])["o"]
        main = pr["ims"].get("COMPRESSION")
        self.assertIn(main, ("ZSTD", "DEFLATE"))
        self.assertTrue(pr["ovr_ims"], pr)
        for o in pr["ovr_ims"]:
            self.assertEqual(o.get("COMPRESSION"), main, pr["ovr_ims"])
            self.assertEqual(o.get("PREDICTOR"), "3", pr["ovr_ims"])

    # ── bug 8 ────────────────────────────────────────────────────────────────
    def test_bug8_cog_of_one_bit_and_palette_rasters(self):
        out = os.path.join(self.tmp, "b8")
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("bit1.tif"), self.p("pal.tif")],
                                          output_folder=out, compression="DEFLATE", files_at_once="1"))
        self.assertEqual([r["status"] for r in rows], ["OK", "OK"], log)
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("pal.tif")], output_folder=out,
                                          output_suffix="_jpeg", compression="JPEG"))
        self.assertIn("class values", rows[0]["status"])        # lossy refused on a palette raster

    # ── bug 9 ────────────────────────────────────────────────────────────────
    def test_bug9_partial_failure_exit_code(self):
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("ramp.tif"), self.p("broken.tif")],
                                          output_folder=os.path.join(self.tmp, "b9"), compression="LZW"))
        self.assertEqual(rc, 3, log)
        self.assertIn("D|1|2|0|1", log)
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("broken.tif")],
                                          output_folder=os.path.join(self.tmp, "b9"), compression="LZW"))
        self.assertEqual(rc, 1, log)

    # ── found while testing ──────────────────────────────────────────────────
    def test_clip_of_dem_with_nan_nodata(self):
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.p("dem_nan.tif")],
                                          output_folder=os.path.join(self.tmp, "nan"), compression="DEFLATE",
                                          clip_enabled=True, clip_path=self.p("clip.geojson")))
        self.assertEqual(rows[0]["status"], "OK", log)

    def test_exact_histogram_counts_the_maximum(self):
        rc, log, _ = self._worker({"path": self.p("ramp.tif"), "approx": False}, "--stats")
        band = self._marker(log, "@@STATS@@")["bands"][0]
        self.assertEqual(band["valid_pct"], 100.0, band)
        self.assertEqual(sum(band["hist"]), 512 * 512)

    def test_advisor_rows_carry_what_the_page_shows(self):
        rc, log, rows = self._worker(dict(mode="bench", bench="trial", path=self.p("rgbn.tif"), sample=256,
                                          spread=False))
        self.assertEqual(rc, 0, log)
        trials = [r for r in rows if r.get("kind") == "trial"]
        self.assertTrue(trials)
        for t in trials:
            self.assertIn("ok", t)
            if t["ok"]:
                for k in ("lossy", "factor", "est_bytes", "write_mbs", "read_mbs"):
                    self.assertIn(k, t)
        self.assertFalse([t for t in trials if t["id"].startswith("webp")])   # band 4 is NIR

    def test_cli_auto_route(self):
        out = os.path.join(self.tmp, "cli")
        res = subprocess.run([sys.executable, "-m", "rasteropt", "--cli", "compress", self.p("rgbn.tif"),
                              self.p("rgba.tif"), "-o", out, "--auto-route"],
                             capture_output=True, text=True, cwd=str(PROJECT_DIR), timeout=300)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        pr = self._probe(n=os.path.join(out, "rgbn_compressed.tif"), a=os.path.join(out, "rgba_compressed.tif"))
        self.assertIn(pr["n"]["ims"].get("COMPRESSION"), ("ZSTD", "DEFLATE"))
        self.assertIn("JPEG", pr["a"]["ims"].get("COMPRESSION"))

    def test_http_run_keeps_cog_settings_and_poll_fields(self):
        """Bug 5 through the server, plus the poll fields the page reads."""
        saved = (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE,
                 ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG)
        d = os.path.join(self.tmp, "appdata")
        ro_app.DATA_DIR, ro_app.SETTINGS_FILE = d, os.path.join(d, "s.json")
        ro_app.LOCK_FILE, ro_app.JOB_FILE = os.path.join(d, "l.json"), os.path.join(d, "j.json")
        ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG = os.path.join(d, "logs"), os.path.join(d, "e.log")
        try:
            from http.server import ThreadingHTTPServer
            ro_app.STATE = ro_app.AppState()
            ro_app.STATE.set_engine(self.eng)
            ro_app.STATE.settings["form"] = {"mode": "cog", "overviews": True, "blocksize": 1024}
            srv = ThreadingHTTPServer(("127.0.0.1", 0), ro_app.Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = "http://127.0.0.1:{}".format(srv.server_address[1])

            def call(path, body=None):
                req = urllib.request.Request(base + path, headers={"X-Token": ro_app.TOKEN,
                                                                   "Content-Type": "application/json"},
                                             data=None if body is None else json.dumps(body).encode())
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.loads(r.read().decode())

            ro_app.STATE.pending_paths.append(self.p("ramp.tif"))
            form = {"mode": "compress", "overviews": True, "blocksize": 1024, "compress_overviews": False,
                    "compress_blocksize": 512}
            cfg = dict(mode="compress", input_files=[self.p("ramp.tif")], output_folder=os.path.join(self.tmp, "http"),
                       compression="LZW", overviews=False, blocksize=512, tiled=False)
            first = call("/api/poll?since=0")
            self.assertEqual(first["pending_paths"], [self.p("ramp.tif")])
            call("/api/run", {"cfg": cfg, "form": form})
            for _ in range(240):
                st = call("/api/poll?since=0")
                if st["job"] and st["job"]["state"] not in ("running", "cancelling"):
                    break
                time.sleep(0.25)
            job = st["job"]
            self.assertEqual(job["state"], "done", job["lines"][-15:])
            self.assertTrue(job["lines"] and job["line_count"] == len(job["lines"]))
            self.assertIn("file_name", job)
            saved_form = ro_app.load_settings()["form"]
            self.assertTrue(saved_form["overviews"])
            self.assertEqual(saved_form["blocksize"], 1024)
            srv.shutdown()
            srv.server_close()
        finally:
            (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE,
             ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG) = saved


if __name__ == "__main__":
    unittest.main()
