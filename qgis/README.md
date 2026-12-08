# Raster Optimizer for QGIS

**Version 1.0.6.** The plugin brings the two batch tools of the Raster Optimizer desktop app into
QGIS, running the same engine:

| Tool | What it writes |
|---|---|
| **Optimize (COG)** | A Cloud Optimized GeoTIFF for each raster: tiled, with overviews, and laid out so that a reader can fetch only the parts it needs. Supports DEFLATE, ZSTD, LZW, JPEG, WebP and LERC / LERC_DEFLATE / LERC_ZSTD (`LERC max error per pixel`). COGs draw quickly at any zoom and stream from cloud storage |
| **Compress (GeoTIFF)** | A smaller GeoTIFF for each raster, lossless (DEFLATE, ZSTD, LZW), LERC / LERC_DEFLATE / LERC_ZSTD (`LERC max error per pixel`), or lossy (JPEG, WebP), with exact DEFLATE and ZSTD levels, quality and TIFF predictor. Tiling and overviews are optional |

## Where to find the tools

- **Plugins toolbar:** the Raster Optimizer button. A click opens a menu with **Optimize (COG)** and
  **Compress (GeoTIFF)**.
- **Menu bar:** **Raster › Raster Optimizer**, with the same two entries.
- **Processing Toolbox:** the **Raster Optimizer** group. The Toolbox lists tools A to Z, so Compress
  comes first there.

All three open the same tool dialog. Because the tools are Processing algorithms, they also work in
batch mode, in the model designer and from Python:

```python
processing.run("rasteroptimizer:optimizecog", {"INPUT_FOLDER": "D:/Orthos", "OUTPUT": "D:/COGs"})
```

## What both tools do

- Take raster layers that are files on disk, a folder of rasters (`.tif`, `.tiff`, `.img`, `.asc`,
  `.jp2`, `.vrt`, with or without subfolders), or both. A layer that is not a local file, such as a
  WMS layer, is left out with a message.
- Write each output to a temporary file, compare it with its source (size, bands, data type,
  coordinate system, geotransform, NoData), and only then save it under its name. Inputs are never
  overwritten, and a cancelled run keeps any earlier output.
- Offer **Auto-route**, which picks a codec for each raster: JPEG for 8-bit RGB, ZSTD with the
  floating-point predictor for DEMs, DEFLATE for palette and 1-bit maps, and ZSTD for the rest
  (including RGB + NIR).
- Report a raster that cannot be written with the chosen settings (for example JPEG on a Float32 DEM)
  as a failed raster with its reason, and carry on with the others.
- Can open the outputs in the project when they finish.

The output is always a GeoTIFF, whatever the input format.

Not in the plugin yet: clip to polygons, pixel-size resampling, the Codec Advisor and Inspect. They
are in the desktop app.

## Dependencies

Nothing to install besides the plugin. It uses only what QGIS already has:
- **QGIS 3.34 or later, including QGIS 4**, with its Processing plugin (a core plugin, on by default);
- **GDAL and its Python bindings** (`osgeo.gdal`, `ogr`, `osr`), which come with QGIS; QGIS's own GDAL
  tools in Processing use the same bindings. Optimize needs GDAL's COG driver (GDAL 3.1 or later), and
  ZSTD, WebP and LERC are offered when that GDAL build has them;
- **the Python standard library.**

The engine is copied into the plugin zip when it is built, so the desktop app does not need to be
installed. The plugin does not use NumPy. If QGIS's Python has `psutil`, the engine uses it to read
the free memory (for its log and planning); without it, it asks the operating system directly.

## Install

1. Build the zip (see below), or take it from a release on GitHub.
2. In QGIS: **Plugins › Manage and Install Plugins › Install from ZIP**, choose
   `raster_optimizer-1.0.6.zip`, then **Install Plugin**.

## How it behaves inside QGIS

The desktop app runs its engine in a separate process, where it may change GDAL's settings for the
whole process. Inside QGIS that would change how QGIS itself reads and writes rasters, so for the
length of a run the plugin (`gdal_scope.py`):
- turns every GDAL option the engine sets into a thread-local option and puts the earlier value back
  afterwards;
- leaves QGIS's GDAL block cache size alone;
- switches GDAL exceptions on for gdal, ogr and osr and restores the previous mode when the run
  ends (with GDAL's `ExceptionMgr`, or by hand on GDAL builds whose bindings lack it);
- converts the rasters one after the other, in the thread that runs the tool.

One run at a time: a second run waits for the first to finish.

The engine only reads your sources. QGIS itself may write beside them, though: when it opens a raster
as a layer it can save statistics in a `.aux.xml` file next to it (GDAL's side-file metadata). The
engine then carries those statistics into the output, as it does with any side-file metadata. Choose
a folder input, which the plugin reads without opening layers, if you want the source folders left
exactly as they are.

## Tested

On QGIS 3.34.4 with GDAL 3.8.4 (Ubuntu 24.04, headless), with `tests/test_plugin_in_qgis.py`
(27 checks):
- `metadata.txt` reads the way QGIS reads it, and offers QGIS 3.34 to 4.x;
- the provider and both tools register; the Plugins toolbar gets one Raster Optimizer button whose
  menu lists Optimize (COG) then Compress (GeoTIFF); the Raster menu gets the same two entries; the
  icons load; each entry opens its own tool's dialog; unloading removes all of it;
- Auto-route writes valid COGs with the expected codec for each raster;
- a raster the codec cannot take is reported, not a crash;
- a folder scan finds `.tif`, `.img` and `.asc` rasters;
- on the same files, the COGs are byte-identical to the desktop app's, run by the test with the same
  GDAL; Compress outputs have the same pixels and metadata (multi-threaded GeoTIFF writing can store
  tiles in a different order from one run to the next, in the app too);
- QGIS's GDAL options, cache size and exception mode are the same after each run, including a
  cancelled one, and a cancelled run leaves no file behind;
- with GDAL bindings that lack `ExceptionMgr`, errors are still reported and the exception mode is
  restored.

A separate check ran a tool as a background Processing task: it finished and queued its output to
open in the project.

Not tested yet: Windows, QGIS 3.44 LTR and QGIS 4. `qgisMaximumVersion` is 4.99, so QGIS 4 offers
the plugin. QGIS 4 runs on Qt 6; the plugin's code follows the Qt 6 rules that apply to it (scoped
enums, and `QAction` imported from `QtGui`, with a fallback for Qt 5).

## Build and test

```bash
python qgis/build_plugin.py              # dist/raster_optimizer-<version>.zip
python qgis/build_plugin.py --folder     # also keeps dist/raster_optimizer/
```

The build copies the engine modules from `rasteropt/` into the plugin's `engine/` folder, and the
`LICENSE` file into the plugin folder, so the app and the plugin always run the same engine.

Run the test with the Python that QGIS uses (on Linux, `/usr/bin/python3`; on Windows, the OSGeo4W
shell's `python`). It builds the plugin, runs it, and runs the desktop app's command line with the
same Python for the comparison:

```bash
python tools/make_sample_rasters.py <folder>          # terrain_dem.tif, shaded_relief.tif, landcover.tif
QT_QPA_PLATFORM=offscreen python qgis/tests/test_plugin_in_qgis.py <folder>
```

## Before publishing on plugins.qgis.org

- Test on Windows with QGIS 3.44 LTR and QGIS 4.
- Upload the zip. The repository scans every upload with Bandit and detect-secrets (a finding of
  any severity blocks the version) and runs a Qt 6 check. On the 1.0.0 zip, Bandit and
  detect-secrets find nothing. Keep it that way: no bare
  `except Exception: pass` or `continue` (log the exception instead), and write enums in full,
  such as `QgsProcessing.SourceType.TypeRaster`.

## License

MIT, like the desktop app (compatible with the GPLv2-or-later requirement of the QGIS plugin
repository). The zip includes the `LICENSE` file.
