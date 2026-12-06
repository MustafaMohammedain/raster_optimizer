"""Build the QGIS plugin zip: the plugin folder with the shared engine copied into it.

    python qgis/build_plugin.py            -> dist/raster_optimizer-<version>.zip
    python qgis/build_plugin.py --folder   -> also leaves dist/raster_optimizer/ (to copy
                                              into a QGIS profile's python/plugins for testing)

The engine modules are copied from rasteropt/ (the desktop app), so the app and the plugin run the
same code. Nothing else from the app goes into the plugin."""
import configparser
import os
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "raster_optimizer"
SRC = os.path.join(ROOT, "qgis", NAME)
ENGINE = ["common.py", "verify.py", "compress.py", "cog.py", "cog_base.py", "cog_clip.py",
          "cog_helpers.py", "cog_plan.py"]
SKIP = ("__pycache__", ".pyc", ".pyo")


def version():
    cp = configparser.ConfigParser()
    cp.read(os.path.join(SRC, "metadata.txt"), encoding="utf-8")
    return cp.get("general", "version"), cp.get("general", "email", fallback="").strip()


def build(keep_folder=False):
    ver, email = version()
    dist = os.path.join(ROOT, "dist")
    stage = os.path.join(dist, NAME)
    shutil.rmtree(stage, ignore_errors=True)
    shutil.copytree(SRC, stage, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "engine"))
    eng = os.path.join(stage, "engine")
    os.makedirs(eng)
    with open(os.path.join(eng, "__init__.py"), "w", encoding="utf-8") as fh:
        fh.write('"""The Raster Optimizer engine, copied from the desktop app (rasteropt/) at build time."""\n')
    for f in ENGINE:
        shutil.copy2(os.path.join(ROOT, "rasteropt", f), os.path.join(eng, f))
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(stage, "LICENSE"))
    zpath = os.path.join(dist, "{}-{}.zip".format(NAME, ver))
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(stage):
            dirs[:] = sorted(d for d in dirs if d not in SKIP)
            for f in sorted(files):
                if f.endswith(SKIP):
                    continue
                full = os.path.join(base, f)
                z.write(full, os.path.relpath(full, dist))
    if not keep_folder:
        shutil.rmtree(stage)
    print("Wrote", zpath, "({:.0f} KB)".format(os.path.getsize(zpath) / 1024))
    if not email:
        print("Note: metadata.txt has no email yet. plugins.qgis.org needs one before an upload.")
    return zpath


if __name__ == "__main__":
    build(keep_folder="--folder" in sys.argv)
