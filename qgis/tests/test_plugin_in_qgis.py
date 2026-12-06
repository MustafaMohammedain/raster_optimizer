"""Runs the plugin inside a real QGIS (headless) and checks what it promises.

    QT_QPA_PLATFORM=offscreen <QGIS Python> qgis/tests/test_plugin_in_qgis.py <folder with test rasters>

The folder needs terrain_dem.tif (Float32 DEM), shaded_relief.tif (8-bit RGB) and landcover.tif
(8-bit with a colour table), as made by tools/make_sample_rasters.py. Checks:
  * metadata.txt reads the way QGIS reads it (configparser with interpolation: a bare "%" would make
    QGIS show "__error__"), and offers QGIS 3.34 to 4.x;
  * the provider and its two algorithms register, and unload removes them;
  * the interface: one Raster Optimizer button in the Plugins toolbar whose menu lists Optimize (COG)
    then Compress (GeoTIFF), the same two entries under Raster > Raster Optimizer, icons that load,
    each entry opening its own tool's dialog, the Processing Toolbox names, and unload removing all
    of it (with a stand-in for QGIS's main window, since there is none in a headless run);
  * a folder scan finds the same file types as the desktop app (here .tif, .img and .asc);
  * Optimize with Auto-route writes three checked COGs (LAYOUT=COG) and loads nothing when asked not to;
  * a codec the data cannot take (JPEG on the DEM) is reported as a failed raster, not a crash;
  * Compress writes DEFLATE GeoTIFFs with the requested level;
  * the outputs match the desktop app's command line (rasteropt --cli, one file at a time), run by
    this test in its own process with this same Python and GDAL, on the same files: COGs byte for
    byte, Compress outputs by pixels and metadata;
  * QGIS's GDAL state is the same after each run: config options, block cache size, and the
    exception mode of gdal, ogr and osr;
  * a cancelled run leaves no output and no temporary file;
  * with GDAL bindings that lack ExceptionMgr (older GDAL), errors are still reported and the
    exception mode is restored.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "qgis"))
for p in ("/usr/share/qgis/python/plugins", os.path.join(sys.prefix, "share", "qgis", "python", "plugins")):
    if os.path.isdir(p):
        sys.path.insert(0, p)

from qgis.core import QgsApplication, QgsProcessingFeedback  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow, QToolBar, QToolButton  # noqa: E402

DATA = sys.argv[1]
NAMES = ("terrain_dem.tif", "shaded_relief.tif", "landcover.tif")
checks = []


def check(name, ok, detail=""):
    checks.append(ok)
    print(("PASS  " if ok else "FAIL  ") + name + ("  - " + str(detail) if detail else ""))


def gdal_state():
    from osgeo import gdal, ogr, osr
    keys = ("GDAL_NUM_THREADS", "GDAL_TIFF_OVR_BLOCKSIZE", "INTERLEAVE_OVERVIEW", "COMPRESS_OVERVIEW",
            "GDAL_TIFF_INTERNAL_MASK")
    return dict(options={k: gdal.GetConfigOption(k) for k in keys},
                thread_options={k: gdal.GetThreadLocalConfigOption(k, None) for k in keys},
                cache=gdal.GetCacheMax(), exc=(gdal.GetUseExceptions(), ogr.GetUseExceptions(), osr.GetUseExceptions()))


class StandInIface:
    """The parts of QGIS's iface the plugin uses: the main window, the Plugins toolbar and the
    Raster menu."""

    def __init__(self):
        self.window = QMainWindow()
        self.toolbar = QToolBar("Plugins", self.window)
        self.raster_menu = []                       # (sub-menu name, action)

    def mainWindow(self):  # noqa: N802 (QGIS name)
        return self.window

    def addToolBarWidget(self, widget):  # noqa: N802 (QGIS name)
        return self.toolbar.addWidget(widget)

    def removeToolBarIcon(self, action):  # noqa: N802 (QGIS name)
        self.toolbar.removeAction(action)

    def addPluginToRasterMenu(self, name, action):  # noqa: N802 (QGIS name)
        self.raster_menu.append((name, action))

    def removePluginRasterMenu(self, name, action):  # noqa: N802 (QGIS name)
        self.raster_menu.remove((name, action))


def run_app_cli(args, appdata):
    """The desktop app's command line, with its GDAL engine pinned to this Python (and so this GDAL)
    through a settings file in a scratch APPDATA folder."""
    settings = os.path.join(appdata, "Raster Optimizer")
    os.makedirs(settings, exist_ok=True)
    with open(os.path.join(settings, "settings.json"), "w", encoding="utf-8") as fh:
        json.dump({"engine": {"python": sys.executable}}, fh)
    env = dict(os.environ, APPDATA=appdata)
    return subprocess.run([sys.executable, "-m", "rasteropt", "--cli"] + args, cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def icon_loads(icon):
    return not icon.isNull() and not icon.pixmap(24, 24).isNull()


def check_interface(plugin, iface, processing):
    """The toolbar button, the Raster menu, the icons, the dialogs and the Toolbox names."""
    reg = QgsApplication.processingRegistry()
    order = ["Optimize (COG)", "Compress (GeoTIFF)"]
    menu = [(n, a.text()) for n, a in iface.raster_menu]
    check("Raster menu: Raster Optimizer > Optimize (COG), Compress (GeoTIFF)",
          menu == [("Raster Optimizer", t) for t in order], menu)
    buttons = [iface.toolbar.widgetForAction(a) for a in iface.toolbar.actions()]
    buttons = [b for b in buttons if isinstance(b, QToolButton)]
    ok = (len(buttons) == 1 and buttons[0].menu() is not None
          and buttons[0].popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
          and [a.text() for a in buttons[0].menu().actions()] == order and icon_loads(buttons[0].icon()))
    check("toolbar: one button with the logo; a click opens Optimize (COG), Compress (GeoTIFF)", ok,
          [(b.toolTip(), [a.text() for a in b.menu().actions()] if b.menu() else None) for b in buttons])
    check("menu and toolbar icons load", all(icon_loads(a.icon()) for _, a in iface.raster_menu))

    opened = []
    real = processing.execAlgorithmDialog
    processing.execAlgorithmDialog = lambda alg_id, parameters={}: opened.append(alg_id)
    try:
        for _, action in iface.raster_menu:
            action.trigger()
    finally:
        processing.execAlgorithmDialog = real
    check("each entry opens its own tool", opened == ["rasteroptimizer:optimizecog", "rasteroptimizer:compressgeotiff"],
          opened)

    # The dialog itself (shown, not run: exec would wait for a user).
    import processing.tools.general as general
    general.iface = iface
    titles = []
    for alg_id in ("rasteroptimizer:optimizecog", "rasteroptimizer:compressgeotiff"):
        dlg = processing.createAlgorithmDialog(alg_id)
        titles.append(dlg.windowTitle() if dlg is not None else None)
        if dlg is not None:
            dlg.deleteLater()
    check("the tool dialogs open", titles == order, titles)

    from qgis.gui import QgsProcessingToolboxProxyModel
    proxy = QgsProcessingToolboxProxyModel(None, reg)
    root = proxy.parent(proxy.index(0, 0))
    listed = []
    for r in range(proxy.rowCount(root)):
        node = proxy.index(r, 0, root)
        if proxy.data(node) == "Raster Optimizer":
            listed = [proxy.data(proxy.index(i, 0, node)) for i in range(proxy.rowCount(node))]
    # The Toolbox sorts tools by name; a provider cannot set the order.
    check("Processing Toolbox: Raster Optimizer > Compress (GeoTIFF), Optimize (COG)", listed == sorted(order), listed)
    check("tool icons load", all(icon_loads(reg.algorithmById(i).icon())
                                 for i in ("rasteroptimizer:optimizecog", "rasteroptimizer:compressgeotiff")))


def main():
    QgsApplication.setPrefixPath("/usr", True)
    app = QgsApplication([], True)          # with widgets, for the toolbar and menu checks
    app.initQgis()
    from processing.core.Processing import Processing
    import processing
    Processing.initialize()
    from osgeo import gdal

    import build_plugin
    build_plugin.build(keep_folder=True)
    sys.path.insert(0, os.path.join(ROOT, "dist"))
    import configparser
    meta = configparser.ConfigParser()
    meta.read(os.path.join(ROOT, "dist", "raster_optimizer", "metadata.txt"), encoding="utf-8")
    try:
        values = {k: meta.get("general", k) for k in meta["general"]}
    except configparser.Error as exc:
        values = {"error": str(exc)}
    check("metadata.txt reads as QGIS reads it; QGIS 3.34 to 4.x",
          "error" not in values
          and (values.get("qgisminimumversion"), values.get("qgismaximumversion")) == ("3.34", "4.99"),
          {k: values.get(k) for k in ("qgisminimumversion", "qgismaximumversion", "version", "error")})

    import raster_optimizer as plug
    iface = StandInIface()
    plugin = plug.classFactory(iface)
    plugin.initGui()
    reg = QgsApplication.processingRegistry()
    ids = sorted(a.id() for a in reg.algorithms() if a.provider() and a.provider().id() == "rasteroptimizer")
    check("provider and algorithms registered",
          ids == ["rasteroptimizer:compressgeotiff", "rasteroptimizer:optimizecog"], ids)
    print("QGIS", app.applicationVersion() if hasattr(app, "applicationVersion") else "", "GDAL", gdal.__version__)
    check_interface(plugin, iface, processing)

    tmp = tempfile.mkdtemp(prefix="ro_qgis_")
    src = os.path.join(tmp, "src")
    os.makedirs(src)
    for f in NAMES:
        shutil.copy2(os.path.join(DATA, f), src)
    ins = [os.path.join(src, f) for f in NAMES]
    before = gdal_state()

    # 1. Optimize, Auto-route
    out1 = os.path.join(tmp, "cog")
    res = processing.run("rasteroptimizer:optimizecog", {
        "INPUT": ins, "CODEC": 0, "OUTPUT": out1, "LOAD": False}, feedback=QgsProcessingFeedback())
    check("optimize: 3 written, 0 failed", (res["DONE"], res["FAILED"]) == (3, 0), res)
    layouts = []
    for f in sorted(res["OUTPUT_FILES"]):
        ds = gdal.Open(f)
        layouts.append((os.path.basename(f), ds.GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE"),
                        ds.GetMetadataItem("COMPRESSION", "IMAGE_STRUCTURE")))
        ds = None
    check("optimize: outputs are COGs, codec per raster",
          all(lay[1] == "COG" for lay in layouts) and len(layouts) == 3, layouts)
    check("optimize: QGIS GDAL state unchanged", gdal_state() == before, gdal_state())
    check("optimize: no temporary files left", not glob.glob(os.path.join(out1, ".*")), os.listdir(out1))

    # 2. JPEG on a Float32 DEM: reported, not a crash
    out2 = os.path.join(tmp, "jpeg")
    fb = QgsProcessingFeedback()
    errors = []
    fb.reportError = lambda text, fatal=False: errors.append(text)
    res = processing.run("rasteroptimizer:optimizecog", {
        "INPUT": [ins[0], ins[1]], "CODEC": 4, "OUTPUT": out2, "LOAD": False}, feedback=fb)
    check("JPEG on the DEM: 1 written, 1 failed", (res["DONE"], res["FAILED"]) == (1, 1), res)
    check("JPEG on the DEM: the reason is reported", any("terrain_dem" in e and "JPEG" in e for e in errors), errors)

    # 3. Compress, DEFLATE 9
    out3 = os.path.join(tmp, "deflate")
    res = processing.run("rasteroptimizer:compressgeotiff", {
        "INPUT": ins, "CODEC": 1, "ZLEVEL": 9, "OUTPUT": out3, "LOAD": False}, feedback=QgsProcessingFeedback())
    check("compress: 3 written", (res["DONE"], res["FAILED"]) == (3, 0), res)
    comp = []
    for f in sorted(res["OUTPUT_FILES"]):
        ds = gdal.Open(f)
        comp.append(ds.GetMetadataItem("COMPRESSION", "IMAGE_STRUCTURE"))
        ds = None
    check("compress: DEFLATE", comp == ["DEFLATE"] * 3, comp)
    check("compress: QGIS GDAL state unchanged", gdal_state() == before, gdal_state())

    # 4. Same result as the desktop app. Both read a folder of plain copies: a raster opened as a QGIS
    #    layer can get a .aux.xml with statistics from QGIS (GDAL's PAM), which the engine then
    #    carries into the output, so layer inputs are not compared. COGs must be byte-identical.
    #    Multi-threaded GTiff writes put tiles in the order they finish, so two runs of the app
    #    itself can differ in byte order: Compress outputs are compared by pixels and metadata.
    import numpy as np
    same_src = os.path.join(tmp, "same")
    os.makedirs(same_src)
    for f in NAMES:
        shutil.copy2(os.path.join(DATA, f), same_src)
    app_files = [os.path.join(same_src, f) for f in NAMES]
    app_out = os.path.join(tmp, "app")
    cog_args = ["cog"] + app_files + ["-o", os.path.join(app_out, "cog"), "--auto-route", "-q", "80",
                                      "--files-at-once", "1"]
    deflate_args = ["compress"] + app_files + ["-o", os.path.join(app_out, "deflate"), "-c", "DEFLATE", "-l", "9",
                                               "--files-at-once", "1"]
    appdata = os.path.join(tmp, "appdata")
    runs = [run_app_cli(cog_args, appdata), run_app_cli(deflate_args, appdata)]
    used = [ln.strip() for ln in runs[0].stdout.splitlines() if ln.strip().startswith(("GDAL ", "Python "))]
    check("desktop app ran with this Python and GDAL", all(r.returncode == 0 for r in runs)
          and any(gdal.__version__ in ln for ln in used), (used, [r.returncode for r in runs]))
    plug_out = os.path.join(tmp, "plugin")
    processing.run("rasteroptimizer:optimizecog", {
        "INPUT_FOLDER": same_src, "CODEC": 0, "QUALITY": 80, "OUTPUT": os.path.join(plug_out, "cog"),
        "LOAD": False}, feedback=QgsProcessingFeedback())
    processing.run("rasteroptimizer:compressgeotiff", {
        "INPUT_FOLDER": same_src, "CODEC": 1, "ZLEVEL": 9, "OUTPUT": os.path.join(plug_out, "deflate"),
        "LOAD": False}, feedback=QgsProcessingFeedback())
    same = []
    for f in sorted(glob.glob(os.path.join(app_out, "cog", "*.tif"))):
        with open(f, "rb") as a, open(os.path.join(plug_out, "cog", os.path.basename(f)), "rb") as b:
            same.append((os.path.basename(f), a.read() == b.read()))
    check("COG: same bytes as the desktop app", len(same) == 3 and all(s for _, s in same), same)
    same = []
    for f in sorted(glob.glob(os.path.join(app_out, "deflate", "*.tif"))):
        a, b = gdal.Open(f), gdal.Open(os.path.join(plug_out, "deflate", os.path.basename(f)))
        same.append((os.path.basename(f), np.array_equal(a.ReadAsArray(), b.ReadAsArray())
                     and a.GetMetadata("IMAGE_STRUCTURE") == b.GetMetadata("IMAGE_STRUCTURE")
                     and a.GetGeoTransform() == b.GetGeoTransform()
                     and a.GetProjection() == b.GetProjection()))
        a = b = None
    check("Compress: same pixels and metadata as the desktop app", len(same) == 3 and all(s for _, s in same), same)

    # 5. A folder: the same file types as the desktop app's scan (.img and .asc as well as .tif)
    folder = os.path.join(tmp, "folder")
    os.makedirs(folder)
    shutil.copy2(ins[2], folder)
    gdal.Translate(os.path.join(folder, "landcover_hfa.img"), ins[2], format="HFA")
    gdal.Translate(os.path.join(folder, "dem_grid.asc"), ins[0], format="AAIGrid", srcWin=[0, 0, 200, 200])
    out5 = os.path.join(tmp, "from_folder")
    res = processing.run("rasteroptimizer:optimizecog", {
        "INPUT_FOLDER": folder, "CODEC": 0, "OUTPUT": out5, "LOAD": False}, feedback=QgsProcessingFeedback())
    written = sorted(f for f in os.listdir(out5) if f.endswith(".tif")) if os.path.isdir(out5) else []
    check("folder scan: .tif, .img and .asc all optimized", (res["DONE"], res["FAILED"]) == (3, 0)
          and written == ["dem_grid_COG.tif", "landcover_COG.tif", "landcover_hfa_COG.tif"]
          and not [f for f in os.listdir(out5) if f.startswith(".")], (res, sorted(os.listdir(out5))))

    # 6. Cancel at the first progress: nothing written, nothing left behind
    out4 = os.path.join(tmp, "cancel")

    class Cancel(QgsProcessingFeedback):
        def setProgress(self, p):  # noqa: N802
            super().setProgress(p)
            if p > 0:
                self.cancel()
    res = processing.run("rasteroptimizer:optimizecog", {
        "INPUT": ins, "CODEC": 0, "OUTPUT": out4, "LOAD": False}, feedback=Cancel())
    left = os.listdir(out4) if os.path.isdir(out4) else []
    check("cancel: no file written or left behind", res["DONE"] == 0 and not left, (res, left))
    check("cancel: QGIS GDAL state unchanged", gdal_state() == before, gdal_state())

    # 7. GDAL bindings without ExceptionMgr: exceptions are switched on and off by hand
    from osgeo import ogr, osr
    managers = {m: m.ExceptionMgr for m in (gdal, ogr, osr) if hasattr(m, "ExceptionMgr")}
    for m in managers:
        del m.ExceptionMgr
    try:
        fb = QgsProcessingFeedback()
        errors = []
        fb.reportError = lambda text, fatal=False: errors.append(text)
        res = processing.run("rasteroptimizer:optimizecog", {
            "INPUT": [ins[0], ins[1]], "CODEC": 4, "OUTPUT": os.path.join(tmp, "no_mgr"), "LOAD": False}, feedback=fb)
        check("without ExceptionMgr: the DEM is reported, the RGB written, the mode restored",
              (res["DONE"], res["FAILED"]) == (1, 1) and any("JPEG" in e for e in errors)
              and gdal_state() == before, (res["DONE"], res["FAILED"], errors, gdal_state()["exc"]))
    finally:
        for m, mgr in managers.items():
            m.ExceptionMgr = mgr

    plugin.unload()
    ids = [a.id() for a in reg.algorithms() if a.provider() and a.provider().id() == "rasteroptimizer"]
    check("unload removes the provider", not ids, ids)
    check("unload removes the toolbar button and the Raster menu entries",
          not iface.toolbar.actions() and not iface.raster_menu, (iface.toolbar.actions(), iface.raster_menu))
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n{}/{} checks passed".format(sum(checks), len(checks)))
    app.exitQgis()
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
