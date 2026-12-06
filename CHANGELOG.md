# Changelog

All notable changes to Raster Optimizer and its QGIS plugin. Versions follow
[Semantic Versioning](https://semver.org).

## 1.0.0 — 2026-12-06

First public release: the desktop app and the QGIS plugin, both version 1.0.0. Version numbers used
before this release (up to 1.2.3) belonged to development builds that were not released.

### Desktop app
- **Optimize (COG).** Writes Cloud Optimized GeoTIFFs with a chosen codec (DEFLATE, ZSTD, LZW, JPEG,
  WebP), tile size and overviews. Optional resampling to a new pixel size, clipping to polygons
  (with an attribute filter, crop and all-touched options), and transparent pure-black borders.
- **Compress (GeoTIFF).** Writes smaller GeoTIFFs with exact DEFLATE (1–9) and ZSTD (1–22) levels,
  JPEG and WebP quality, the TIFF predictor, optional tiling and overviews, and a size guard that
  keeps the original when the output would not be smaller.
- **Auto-route** picks a codec for each raster from its data, so orthophotos, DEMs and thematic maps
  can share one batch.
- **Inspect:** coordinate system, extents, storage layout, bands, health notes, statistics and
  histograms, a quick-look preview with DEM colour ramps, and a COG check.
- **Advisor:** tries the suitable codecs on sample windows of a raster and ranks them by size, speed
  and fidelity; a read-speed test times GDAL cache and thread settings on your disk.
- **Batches:** a raster table that shows the plan for each file (codec, estimated size, problems)
  and then its result; a sample dry-run that measures the output size; a disk budget; cancel with
  the earlier output kept; rasters queued for the next batch; results with an HTML report; and a
  full log with the GDAL options used.
- **Safety:** sources are only read; each output is written to a temporary file and checked against
  its source (size, bands, data type, coordinate system, geotransform, NoData) before it is kept;
  inputs are never overwritten; folder scans skip the tool's own outputs; georeferencing kept only
  in a `.aux.xml` side file is carried into the output.
- **Command line:** `cog`, `compress` and `inspect`, with exit codes for scripts.
- **Interface:** light and dark themes; keyboard shortcuts and keyboard access to the tabs, choices,
  row menus and the Configure panel; text contrast of at least 4.5:1; WCAG 2.2 A and AA checks with
  axe-core in both themes, at widths down to 320 px.

### QGIS plugin
- **Optimize (COG)** and **Compress (GeoTIFF)** as QGIS Processing tools on the same engine as the
  app, so they also work in batch mode, in the model designer and from Python.
- A **Raster Optimizer** button in the Plugins toolbar, whose menu opens either tool, and the same
  two entries under **Raster › Raster Optimizer**.
- Inputs: raster layers stored as files, or a folder (`.tif`, `.tiff`, `.img`, `.asc`, `.jp2`,
  `.vrt`). Outputs can open in the project when the run ends.
- GDAL settings that the engine changes are kept local to the run, so QGIS's own GDAL options, cache
  size and exception mode are the same afterwards. See [qgis/README.md](qgis/README.md).
- Runs on QGIS 3.34 and later, including QGIS 4 (`qgisMaximumVersion` 4.99). `QAction` is imported
  from `QtGui`, where Qt 6 keeps it, with a fallback for Qt 5, and processing enums are written in
  full so they resolve on both Qt 5 and Qt 6.
- A one-line description in the Plugin Manager, and a longer one that does not break lines in the
  middle of sentences.
- Passes the plugins.qgis.org security scan: the best-effort probes in the engine (RAM and CPU
  detection, size estimates, the layout log line, the coordinate-system cross-check) no longer
  swallow errors silently but record them to a debug logger. Behaviour is unchanged.

### Documentation
- A tagline in the README, and a note on how much space you save, with the measured results on
  the sample rasters.
