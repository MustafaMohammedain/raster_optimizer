"""Raster Optimizer tests: pure logic + live GDAL integration (skipped without GDAL).

    python -m unittest discover -s tests -v
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from rasteropt import app as ro_app  # noqa: E402
from rasteropt import artwork, common, compress, engine  # noqa: E402


def web_js():
    """The interface script: its parts in the order index.html loads them."""
    web = PROJECT_DIR / "rasteropt" / "web"
    return "\n".join((web / p).read_text(encoding="utf-8") for p in ro_app.JS_PARTS)


class TestPureLogic(unittest.TestCase):
    def test_predictor(self):
        self.assertEqual(compress.resolve_predictor("auto", "Float32")[0], "3")
        self.assertEqual(compress.resolve_predictor("auto", "Byte", has_color_table=True)[0], "1")
        self.assertEqual(compress.resolve_predictor("auto", "UInt16")[0], "2")
        self.assertEqual(compress.resolve_predictor("3", "Byte")[0], "2")

    def test_creation_options(self):
        opts, extra, _ = compress.build_creation_options("ZSTD", zstd_level=6, dtype_name="Float32")
        self.assertIn("ZSTD_LEVEL=6", opts)
        self.assertIn("PREDICTOR=3", opts)
        # RGBA (band 4 is alpha): YCbCr JPEG + internal mask from band 4
        opts, extra, _ = compress.build_creation_options("JPEG", jpeg_quality=80, dtype_name="Byte", band_count=4,
                                                         has_alpha=True)
        self.assertIn("PHOTOMETRIC=YCBCR", opts)
        self.assertEqual(extra.get("maskBand"), 4)
        # 4 bands, band 4 NOT alpha (RGB + NIR): all 4 bands kept, never a mask
        opts, extra, _ = compress.build_creation_options("JPEG", jpeg_quality=80, dtype_name="Byte", band_count=4)
        self.assertIn("PHOTOMETRIC=MINISBLACK", opts)
        self.assertNotIn("maskBand", extra)
        self.assertNotIn("bandList", extra)
        opts, _, _ = compress.build_creation_options("WEBP", jpeg_quality=90, dtype_name="Byte", band_count=3)
        self.assertIn("WEBP_LEVEL=90", opts)
        with self.assertRaises(compress.CompressError):
            compress.build_creation_options("WEBP", dtype_name="Byte", band_count=1)
        with self.assertRaises(compress.CompressError):
            compress.build_creation_options("JPEG", dtype_name="Float32")
        # LERC family: MAX_Z_ERROR, second-stage level, and NO TIFF predictor
        opts, _, _ = compress.build_creation_options("LERC_ZSTD", zstd_level=7, dtype_name="Float32", max_z_error=0.0)
        self.assertIn("COMPRESS=LERC_ZSTD", opts)
        self.assertIn("MAX_Z_ERROR=0", opts)
        self.assertIn("ZSTD_LEVEL=7", opts)
        self.assertFalse(any(o.startswith("PREDICTOR=") for o in opts))
        opts, _, _ = compress.build_creation_options("LERC_DEFLATE", zlevel=8, dtype_name="Int16", max_z_error=0.01)
        self.assertIn("MAX_Z_ERROR=0.01", opts)
        self.assertIn("ZLEVEL=8", opts)
        opts, _, _ = compress.build_creation_options("LERC", dtype_name="Float32", max_z_error=0.5)
        self.assertIn("COMPRESS=LERC", opts)
        self.assertIn("MAX_Z_ERROR=0.5", opts)
        self.assertFalse(any(o.startswith("PREDICTOR=") for o in opts))

    def test_plan_outputs(self):
        outs, skipped, same = compress.plan_outputs(["C:/a/x.tif", "C:/b/x.tif"], "D:/out", "_c")
        self.assertEqual(os.path.basename(outs[0]), "x_c.tif")
        self.assertEqual(os.path.basename(outs[1]), "x_c_2.tif")
        outs, _, same = compress.plan_outputs(["C:/a/x.tif"], "", "", same_folder=True)
        self.assertIn(0, same)

    def test_savings_and_format(self):
        sv = common.compute_savings(1000, 250)
        self.assertEqual(sv["saved_bytes"], 750)
        self.assertAlmostEqual(sv["reduction_pct"], 75.0)
        self.assertEqual(common.fmt_bytes(1536), "1.5 KB")
        self.assertEqual(common.fmt_time(75), "1m 15s")

    def test_collect_files(self):
        with tempfile.TemporaryDirectory() as td:
            for n in ("a.tif", "b.TIF", "a.tif.aux.xml", "c.txt"):
                Path(td, n).write_text("x")
            os.makedirs(os.path.join(td, "sub"))
            Path(td, "sub", "d.tif").write_text("x")
            flat = [os.path.basename(p) for p in common.collect_files(td, "*.tif")]
            self.assertEqual(flat, ["a.tif", "b.TIF"])
            self.assertEqual(len(common.collect_files(td, "*.tif", True)), 3)

    def test_bench_candidates(self):
        from rasteropt import bench
        caps = dict(DEFLATE=True, ZSTD=True, LZW=True, JPEG=True, WEBP=True, LERC=True)
        ids = {c["id"] for c in bench.build_candidates("Byte", 3, False, caps)}
        self.assertTrue({"jpeg85", "webp90", "deflate6"} <= ids)
        ids = {c["id"] for c in bench.build_candidates("Float32", 1, False, caps)}
        self.assertTrue({"lerc0", "zstd3"} <= ids and "jpeg85" not in ids)

    def test_icon(self):
        ico = artwork.ico_bytes(sizes=(16, 32))
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")

    def test_web_assets(self):
        web = PROJECT_DIR / "rasteropt" / "web"
        html = (web / "index.html").read_text(encoding="utf-8")
        js = web_js()
        for f in ("app.css", "icon.svg", "fonts/outfit.woff", "fonts/geistmono.woff2", "fonts/OFL.txt"):
            self.assertTrue((web / f).is_file(), f)
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        js_ids = set(re.findall(r"\$\('#([A-Za-z0-9_-]+)'\)", js))
        dynamic = set(re.findall(r"id=\\?[\"']([A-Za-z0-9_-]+)", js))
        missing = js_ids - html_ids - dynamic
        self.assertEqual(missing, set(), "JS references missing HTML ids: {}".format(missing))
        for req_id in ("btnCompLerc", "btnCompLercDeflate", "btnCompLercZstd", "f_max_z_error"):
            self.assertIn(req_id, html_ids)
        self.assertIn("r.apply.max_z_error", js)
        for codec in ("LERC", "LERC_DEFLATE", "LERC_ZSTD"):
            self.assertIn(codec, ro_app.MODES["cog"]["compressions"])
            self.assertIn(codec, ro_app.MODES["compress"]["compressions"])

    def test_index_loads_every_script_part_in_order(self):
        # The script is in parts, web/js/NN-name.js; index.html must load all of them, in name order
        html = (PROJECT_DIR / "rasteropt" / "web" / "index.html").read_text(encoding="utf-8")
        loaded = re.findall(r'<script src="/web/(js/[^"?]+)', html)
        self.assertEqual(loaded, ro_app.JS_PARTS)
        self.assertGreater(len(loaded), 1)

    def test_served_files_exist(self):
        # every file the server may serve exists, and every font the stylesheet asks for is served
        web = PROJECT_DIR / "rasteropt" / "web"
        for f in ro_app.STATIC:
            self.assertTrue((web / f).is_file(), f)
        css = (web / "app.css").read_text(encoding="utf-8")
        for url in re.findall(r'url\("/web/([^"]+)"\)', css):
            self.assertIn(url, ro_app.STATIC, url)

    def test_help_and_version_do_not_start_the_app(self):
        # "--help" and "--version" print and exit; an early build started the server instead
        from rasteropt import __version__
        for flag in ("--help", "--version"):
            r = subprocess.run([sys.executable, "-m", "rasteropt", flag], cwd=str(PROJECT_DIR),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(__version__, r.stdout)
            self.assertNotIn("127.0.0.1", r.stdout + r.stderr)


class TestServerLifetime(unittest.TestCase):
    """The server must not stop because the PC slept (issue: "Session link expired" after a pause)."""

    @unittest.skipUnless(hasattr(__import__("signal"), "SIGSTOP"), "needs POSIX signals to pause the process")
    def test_server_survives_a_pause_then_stops_when_idle(self):
        import signal
        appdata = tempfile.mkdtemp(prefix="ro_life_")
        env = dict(os.environ, APPDATA=appdata, PYTHONPATH=str(PROJECT_DIR),
                   RO_IDLE_EXIT_S="6", RO_SLEEP_GAP_S="3")
        proc = subprocess.Popen([sys.executable, "-u", "-m", "rasteropt", "--no-browser", "--port", "0"],
                                cwd=str(PROJECT_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            url = None
            t0 = time.time()
            while url is None and time.time() - t0 < 30:
                line = proc.stdout.readline()
                m = re.search(r"http://127\.0\.0\.1:(\d+)/\?t=([\w-]+)", line or "")
                if m:
                    url = m
            self.assertIsNotNone(url, "server did not start")
            base, token = "http://127.0.0.1:{}".format(url.group(1)), url.group(2)
            req = urllib.request.Request(base + "/api/poll?since=0&bsince=0&dsince=0", headers={"X-Token": token})
            urllib.request.urlopen(req, timeout=5).read()              # the window checks in
            proc.send_signal(signal.SIGSTOP)                            # the PC sleeps longer than the idle limit
            time.sleep(9)
            proc.send_signal(signal.SIGCONT)
            time.sleep(2.5)
            self.assertIsNone(proc.poll(), "server stopped right after the pause")
            urllib.request.urlopen(base + "/web/app.css", timeout=5).read()   # still serving (no check-in)
            proc.wait(timeout=20)                                        # silence after that: normal idle stop
            log = (Path(appdata) / "Raster Optimizer" / "events.log").read_text(encoding="utf-8")
            self.assertIn("Resumed after a", log)
            self.assertIn("idle timeout", log)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            shutil.rmtree(appdata, ignore_errors=True)


class TestGDALIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = engine.find_best_engine()
        if cls.eng is None:
            raise unittest.SkipTest("No GDAL Python environment on this machine.")
        cls.tmp = tempfile.mkdtemp(prefix="ro_test_")
        cls.dem = os.path.join(cls.tmp, "dem.tif")
        cls.rgb = os.path.join(cls.tmp, "ortho rgb.tif")
        cls.rgba = os.path.join(cls.tmp, "ortho_rgba.tif")
        cls.kml = os.path.join(cls.tmp, "clip.geojson")
        code = r"""
import math
from osgeo import gdal, osr
gdal.UseExceptions()
drv = gdal.GetDriverByName('GTiff')
srs = osr.SpatialReference(); srs.ImportFromEPSG(32640)
N = 1500
ds = drv.Create(DEM, N, N, 1, gdal.GDT_Float32)
ds.SetGeoTransform((600000.0, 1.0, 0.0, 2600000.0, 0.0, -1.0)); ds.SetProjection(srs.ExportToWkt())
import array
row = lambda y: array.array('f', (100.0 + 10*math.sin(x*0.01) + 5*math.cos(y*0.013) for x in range(N)))
b = ds.GetRasterBand(1)
for y in range(N):
    b.WriteRaster(0, y, N, 1, row(y).tobytes())
b.SetNoDataValue(-9999.0)
ds = None
for path, nb in ((RGB, 3), (RGBA, 4)):
    ds = drv.Create(path, N, N, nb, gdal.GDT_Byte)
    ds.SetGeoTransform((600000.0, 0.5, 0.0, 2600000.0, 0.0, -0.5)); ds.SetProjection(srs.ExportToWkt())
    for bi in range(1, nb + 1):
        if bi == 4:
            data = bytes(0 if (x < 60 or y < 60) else 255 for y in range(N) for x in range(N))
            ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
        else:
            data = bytes(((x // 3 + y // 5 + bi * 40) % 256) if (x > 40) else 0 for y in range(N) for x in range(N))
        ds.GetRasterBand(bi).WriteRaster(0, 0, N, N, data)
    ds = None
open(CLIP, 'w').write('{"type":"FeatureCollection","crs":{"type":"name","properties":{"name":"EPSG:32640"}},'
  '"features":[{"type":"Feature","properties":{"name":"A"},"geometry":{"type":"Polygon","coordinates":'
  '[[[600100,2599900],[600500,2599900],[600500,2599500],[600100,2599500],[600100,2599900]]]}}]}')
print('CREATED_OK')
"""
        code = "DEM={!r}\nRGB={!r}\nRGBA={!r}\nCLIP={!r}\n".format(cls.dem, cls.rgb, cls.rgba, cls.kml) + code
        out = cls._engine_py(code)
        assert "CREATED_OK" in out, out

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "tmp", None):
            shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _engine_py(cls, code):
        env = dict(cls.eng.get("env") or os.environ)
        res = subprocess.run([cls.eng["python"], "-c", code], capture_output=True, text=True, env=env, timeout=300)
        if res.returncode:
            raise RuntimeError(res.stdout + res.stderr)
        return res.stdout

    def _worker(self, cfg, flag="--worker"):
        p = os.path.join(self.tmp, "cfg_{}.json".format(time.time_ns()))
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        cmd, env = engine.worker_cmd(self.eng, flag, p)
        res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600, encoding="utf-8")
        rows = [json.loads(ln[2:]) for ln in res.stdout.splitlines() if ln.startswith("R|")]
        return res.returncode, res.stdout + res.stderr, rows

    def test_probe_caps(self):
        info = self.eng["info"]
        self.assertTrue(info.get("gdal") and info.get("gtiff"))
        self.assertIn("cog", info)

    def test_cog_jpeg_rgba_with_savings(self):
        out = os.path.join(self.tmp, "out_cog")
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.rgba, self.rgb], output_folder=out,
                                          compression="JPEG", jpeg_quality=80, blocksize=256, overviews=True))
        self.assertEqual(rc, 0, log)
        self.assertEqual([r["status"] for r in rows], ["OK", "OK"], log)
        self.assertTrue(all(r["reduction_pct"] > 50 for r in rows), rows)
        # inspect -> valid COG
        rc, log, _ = self._worker({"paths": [rows[0]["output"]]}, "--inspect")
        rep = json.loads(log.split("@@INSPECT@@", 1)[1].splitlines()[0])[0]
        self.assertTrue(rep["ok"], rep)
        self.assertGreater(rep["overviews"], 0)
        self.assertTrue(rep["cog"]["valid"], rep["checks"])

    def test_cog_dem_same_folder_resample_clip(self):
        rc, log, rows = self._worker(dict(mode="cog", input_files=[self.dem], same_folder=True, output_suffix="_cogclip",
                                          compression="ZSTD" if self.eng["info"].get("zstd") else "DEFLATE",
                                          pixel_size_enabled=True, pixel_size=2.0,
                                          clip_enabled=True, clip_path=self.kml))
        self.assertEqual(rc, 0, log)
        self.assertEqual(rows[0]["status"], "OK", log)
        self.assertEqual(os.path.dirname(rows[0]["output"]), self.tmp)
        rc, log, _ = self._worker({"paths": [rows[0]["output"]]}, "--inspect")
        rep = json.loads(log.split("@@INSPECT@@", 1)[1].splitlines()[0])[0]
        self.assertEqual((rep["width"], rep["height"]), (200, 200), rep)
        self.assertAlmostEqual(rep["pixel_size"][0], 2.0)

    def test_compress_dem_and_skip(self):
        out = os.path.join(self.tmp, "out_gtiff")
        cfg = dict(mode="compress", input_files=[self.dem], output_folder=out, compression="DEFLATE", zlevel=6,
                   predictor="auto", overviews=True)
        rc, log, rows = self._worker(cfg)
        self.assertEqual(rc, 0, log)
        self.assertEqual(rows[0]["status"], "OK", log)
        self.assertIn("PREDICTOR=3", rows[0]["options"])
        rc, log, rows = self._worker(dict(cfg, if_exists="skip"))
        self.assertEqual(rows[0]["status"], "SKIPPED", log)

    def test_compress_webp_if_available(self):
        if not self.eng["info"].get("webp"):
            self.skipTest("GDAL without WebP")
        rc, log, rows = self._worker(dict(mode="compress", input_files=[self.rgb], output_folder=os.path.join(self.tmp, "webp"),
                                          compression="WEBP", jpeg_quality=85))
        self.assertEqual(rows[0]["status"], "OK", log)

    def test_cog_and_compress_lerc_if_available(self):
        info = self.eng["info"]
        if not info.get("lerc"):
            self.skipTest("GDAL without LERC")
        cog_codec = "LERC_ZSTD" if info.get("cog_lerc_zstd", info.get("zstd")) else "LERC"
        if info.get("cog") and info.get("cog_lerc", info.get("lerc")):
            out_cog = os.path.join(self.tmp, "lerc_cog")
            rc, log, rows = self._worker(dict(
                mode="cog", input_files=[self.dem], output_folder=out_cog,
                compression=cog_codec, max_z_error=0.01, blocksize=256, overviews=True,
            ))
            self.assertEqual(rc, 0, log)
            self.assertEqual(rows[0]["status"], "OK", log)
            rc_i, log_i, _ = self._worker({"paths": [rows[0]["output"]]}, "--inspect")
            self.assertEqual(rc_i, 0, log_i)
            rep = json.loads(log_i.split("@@INSPECT@@", 1)[1].splitlines()[0])[0]
            self.assertEqual(rep["compression"], cog_codec, rep)
            self.assertTrue(rep["cog"]["valid"], rep["checks"])
            self.assertEqual(str(rep.get("max_z_error")), "0.01", rep)

        comp_codec = "LERC_DEFLATE" if info.get("lerc_deflate", info.get("lerc")) else "LERC"
        out_gt = os.path.join(self.tmp, "lerc_gtiff")
        rc2, log2, rows2 = self._worker(dict(
            mode="compress", input_files=[self.dem], output_folder=out_gt,
            compression=comp_codec, max_z_error=0.0, zlevel=6, overviews=True,
        ))
        self.assertEqual(rc2, 0, log2)
        self.assertEqual(rows2[0]["status"], "OK", log2)
        self.assertIn("MAX_Z_ERROR=0", rows2[0]["options"])
        rc_i2, log_i2, _ = self._worker({"paths": [rows2[0]["output"]]}, "--inspect")
        self.assertEqual(rc_i2, 0, log_i2)
        rep2 = json.loads(log_i2.split("@@INSPECT@@", 1)[1].splitlines()[0])[0]
        self.assertEqual(rep2["compression"], comp_codec, rep2)
        self.assertIn(rep2.get("max_z_error"), (None, "0"), rep2)

    def test_bench_trial(self):
        rc, log, rows = self._worker(dict(mode="bench", bench="trial", path=self.rgb, sample=1024, spread=True))
        self.assertEqual(rc, 0, log)
        meta = [r for r in rows if r["kind"] == "meta"][0]
        trials = [r for r in rows if r["kind"] == "trial"]
        self.assertEqual(meta["windows"], 5)
        self.assertGreaterEqual(len(trials), 4)
        ok = [t for t in trials if not t.get("error")]
        self.assertTrue(ok and all(t["bytes"] > 0 and t["est_bytes"] > 0 for t in ok), log)

    def test_bench_speed(self):
        rc, log, rows = self._worker(dict(mode="bench", bench="speed", path=self.rgb, rows=128))
        self.assertEqual(rc, 0, log)
        speeds = [r for r in rows if r["kind"] == "speed"]
        self.assertEqual(len(speeds), 7, log)

    def test_thumb_and_vector(self):
        rc, log, _ = self._worker({"path": self.dem, "size": 256}, "--thumb")
        th = json.loads(log.split("@@THUMB@@", 1)[1].splitlines()[0])
        self.assertTrue(th.get("png") and th.get("ramp"), th)
        rc, log, _ = self._worker({"path": self.dem, "approx": True}, "--stats")
        st = json.loads(log.split("@@STATS@@", 1)[1].splitlines()[0])
        self.assertEqual(len(st["bands"]), 1, st)
        self.assertTrue(len(st["bands"][0].get("hist") or []) > 0, st)
        rc, log, _ = self._worker({"path": self.kml}, "--vector")
        vi = json.loads(log.split("@@VECTOR@@", 1)[1].splitlines()[0])
        self.assertEqual(vi["layers"][0]["count"], 1, vi)

    def test_auto_route_mixed_batch(self):
        out = os.path.join(self.tmp, "auto_cog")
        rc, log, rows = self._worker(dict(
            mode="cog", auto_route=True, compression="JPEG", jpeg_quality=80,
            input_files=[self.rgb, self.dem], output_folder=out,
            output_suffix="_AUTO", blocksize=256, overviews=True,
        ))
        self.assertEqual(rc, 0, log)
        self.assertEqual(len(rows), 2, log)
        self.assertTrue(all(r["status"] == "OK" for r in rows), rows)
        rc2, log2, _ = self._worker({"paths": [r["output"] for r in rows]}, "--inspect")
        ins = json.loads(log2.split("@@INSPECT@@", 1)[1].splitlines()[0])
        by_dtype = {x["dtype"]: x for x in ins}
        self.assertIn("JPEG", by_dtype["Byte"]["compression"], ins)
        self.assertIn(by_dtype["Float32"]["compression"], ("ZSTD", "DEFLATE"), ins)
        self.assertTrue(by_dtype["Float32"].get("extent_wgs84"), ins)
        self.assertTrue(by_dtype["Float32"].get("gis_notes"), ins)

    def test_dryrun_and_clipcheck(self):
        # 1. Sample Dry-Run Estimator
        rc, log, _ = self._worker(dict(
            mode="cog", auto_route=True, compression="JPEG", jpeg_quality=80,
            input_files=[self.rgb, self.dem], blocksize=256, overviews=True,
        ), "--dryrun")
        self.assertEqual(rc, 0, log)
        dr = json.loads(log.split("@@DRYRUN@@", 1)[1].splitlines()[0])
        self.assertTrue(dr["ok"] and dr["sampled_count"] == 2 and dr["total_est_bytes"] > 0, dr)
        self.assertTrue(all(f["status"] == "ok" and f["est_bytes"] > 0 for f in dr["files"]), dr)

        # 2. Out-of-Bounds Clip Pre-Flight Check (1 intersecting + 1 far outside)
        oob_clip = os.path.join(self.tmp, "clip_oob.geojson")
        Path(oob_clip).write_text(
            '{"type":"FeatureCollection","crs":{"type":"name","properties":{"name":"EPSG:32640"}},'
            '"features":[{"type":"Feature","properties":{"name":"Far"},"geometry":{"type":"Polygon","coordinates":'
            '[[[700000,2700000],[701000,2700000],[701000,2701000],[700000,2701000],[700000,2700000]]]}}]}',
            encoding="utf-8",
        )
        rc2, log2, _ = self._worker(dict(paths=[self.rgb], clip_path=self.kml), "--clipcheck")
        self.assertEqual(rc2, 0, log2)
        ck_in = json.loads(log2.split("@@CLIPCHECK@@", 1)[1].splitlines()[0])
        self.assertEqual(ck_in["summary"]["outside"], 0, ck_in)
        self.assertIn(ck_in["results"][0]["status"], ("inside", "overlap"), ck_in)

        rc3, log3, _ = self._worker(dict(paths=[self.rgb], clip_path=oob_clip), "--clipcheck")
        self.assertEqual(rc3, 0, log3)
        ck_out = json.loads(log3.split("@@CLIPCHECK@@", 1)[1].splitlines()[0])
        self.assertEqual(ck_out["summary"]["outside"], 1, ck_out)
        self.assertEqual(ck_out["results"][0]["status"], "outside", ck_out)

    def test_http_end_to_end(self):
        saved = (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE, ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG)
        d = os.path.join(self.tmp, "appdata")
        ro_app.DATA_DIR, ro_app.SETTINGS_FILE = d, os.path.join(d, "s.json")
        ro_app.LOCK_FILE, ro_app.JOB_FILE = os.path.join(d, "l.json"), os.path.join(d, "j.json")
        ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG = os.path.join(d, "logs"), os.path.join(d, "e.log")
        try:
            from http.server import ThreadingHTTPServer
            import threading
            ro_app.STATE = ro_app.AppState()
            ro_app.STATE.set_engine(self.eng)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), ro_app.Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = "http://127.0.0.1:{}".format(srv.server_address[1])

            def call(path, body=None):
                req = urllib.request.Request(base + path, headers={"X-Token": ro_app.TOKEN, "Content-Type": "application/json"},
                                             data=None if body is None else json.dumps(body).encode())
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.loads(r.read().decode())

            html = urllib.request.urlopen(base + "/?t=" + ro_app.TOKEN).read().decode()
            self.assertIn("Raster Optimizer", html)
            self.assertIn("window.RO_TOKEN = '" + ro_app.TOKEN + "'", html)
            self.assertIn("modes", call("/api/init"))
            res = call("/api/inspect", {"paths": [self.dem]})["results"]
            self.assertEqual(res[0]["dtype"], "Float32")
            call("/api/run", {"cfg": dict(mode="compress", input_files=[self.rgb], output_folder=os.path.join(self.tmp, "http"),
                                          compression="LZW")})
            for _ in range(240):
                st = call("/api/poll?since=0")
                if st["job"] and st["job"]["state"] not in ("running", "cancelling"):
                    break
                time.sleep(0.25)
            self.assertEqual(st["job"]["state"], "done", st["job"]["lines"][-15:])
            self.assertEqual(st["job"]["results"][0]["status"], "OK")
            srv.shutdown()
            srv.server_close()
        finally:
            (ro_app.DATA_DIR, ro_app.SETTINGS_FILE, ro_app.LOCK_FILE, ro_app.JOB_FILE, ro_app.JOB_LOG_DIR, ro_app.EVENT_LOG) = saved

    def test_cli_inspect_and_compress(self):
        out = os.path.join(self.tmp, "cli_out")
        res = subprocess.run(
            [sys.executable, "-m", "rasteropt", "--cli", "compress", self.dem, "-o", out, "-c", "DEFLATE", "-l", "6"],
            capture_output=True, text=True, cwd=str(PROJECT_DIR), timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out_tif = os.path.join(out, "dem_compressed.tif")
        self.assertTrue(os.path.isfile(out_tif))
        res2 = subprocess.run(
            [sys.executable, "-m", "rasteropt", "--cli", "inspect", out_tif, "--json"],
            capture_output=True, text=True, cwd=str(PROJECT_DIR), timeout=120,
        )
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        data = json.loads(res2.stdout)
        self.assertTrue(data[0]["ok"] and data[0]["compression"] == "DEFLATE")


if __name__ == "__main__":
    unittest.main()
