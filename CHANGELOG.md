# Changelog

All notable changes to Raster Optimizer and its QGIS plugin. Versions follow
[Semantic Versioning](https://semver.org).

## 1.0.6 — 2026-12-08

### Desktop app
- **LERC / LERC_DEFLATE / LERC_ZSTD in the interface:** added LERC, LERC+DEFLATE, and LERC+ZSTD to the Codec selector in both *Optimize (COG)* and *Compress (GeoTIFF)*, together with a **LERC max error** control (`0` = lossless, quick chips `0`, `0.001`, `0.01`, `0.1`), per-build capability probing (`lerc_deflate`, `lerc_zstd`, `cog_lerc*`), GDAL options preview, pre-flight checks, and Inspect/HTML report display. Clicking **Optimize** or **Compress** on a LERC row in the Codec Advisor now applies both the codec and its `max_z_error`.

### RustGIS plugin
- **LERC / LERC_DEFLATE / LERC_ZSTD support:** added all three LERC codecs and a `max_z_error` parameter across all Optimize (COG) and Compress (GeoTIFF) tools and active-layer commands, with matching overview compression (`OVERVIEW_COMPRESS` + `MAX_Z_ERROR_OVERVIEW` / `COMPRESS_OVERVIEW`), LERC inspection formatting/health notes, and version bump to `1.0.6`.

### QGIS plugin & documentation
- **Version & documentation sync:** bumped version to `1.0.6` across the Desktop app, QGIS plugin, and RustGIS plugin; updated `README.md`, `docs/cli.md`, `docs/user-guide.md`, `docs/roadmap.md`, `qgis/README.md`, `qgis/raster_optimizer/metadata.txt`, and `rustgis/` docs to reflect full LERC support.

## 1.0.5 — 2026-12-08

### QGIS plugin
- **Qt6 compatibility fix:** the "LERC max error per pixel" number field in both *Optimize (COG)* and *Compress (GeoTIFF)* now uses the scoped enum type (via a `double_type()` helper mirroring `integer_type()`) instead of the unscoped `QgsProcessingParameterNumber.Double`, which `plugins.qgis.org`'s Qt6 checker flagged. Works on both QGIS 3.34 (Qt5) and QGIS 4 (Qt6).

## 1.0.4 — 2026-12-08

### QGIS plugin
- **Fixed required metadata:** set the maintainer `email` (was empty) so the plugin passes plugins.qgis.org validation.

### Shared engine, CLI & QGIS plugin
- **LERC / LERC_DEFLATE / LERC_ZSTD are now writable codecs:** the Compress (GeoTIFF) and Optimize (COG) engines can emit the LERC codec family, controlled by a new **`max_z_error`** parameter (`0` = lossless; e.g. `0.01` = 1 cm for metric DEMs). LERC carries no TIFF predictor; `LERC_DEFLATE` / `LERC_ZSTD` add a second lossless pass tuned by the DEFLATE / ZSTD level. Overviews are compressed to match (`OVERVIEW_COMPRESS` + `MAX_Z_ERROR_OVERVIEW` for COG, `MAX_Z_ERROR_OVERVIEW` for GeoTIFF). Availability is checked against the active GDAL build (needs liblerc, plus libzstd for `LERC_ZSTD`). Exposed as new codec choices and a `--max-z-error` flag in the CLI, and as new **Codec** entries plus a **LERC max error per pixel** field in both QGIS algorithms. Auto-route is intentionally unchanged (floats stay on ZSTD/DEFLATE) for maximum reader compatibility — LERC is opt-in. Note: some readers (e.g. GeoServer's default imageio-ext GeoTIFF reader) need the GDAL-backed reader to open LERC files.

### Desktop app
- **LERC codec awareness in the inspection report:** `rasteropt.inspector` now recognizes the LERC codec family. Detected `LERC` / `LERC_DEFLATE` / `LERC_ZSTD` compression is annotated as lossless (`MAX_Z_ERROR=0`) or error-bounded (showing the tolerance), and the GIS health notes recommend `LERC_ZSTD` for uncompressed or generically-compressed non-`Byte`, non-palette rasters (DEMs and scientific grids) — gated on LERC being available in the active GDAL build. Aligns the inspection report with the LERC candidates already offered by `rasteropt.bench`.

## 1.0.3 — 2026-12-07

### Desktop app
- **Out-of-range integer `NoData` warning:** `rasteropt.inspector` now flags integer bands whose declared `NoData` falls outside the data type's representable range (e.g., `NoData: -10000` on 8-bit `Byte` rasters) instead of reporting `"No structural issues detected"`.
- **Concise Pixel Size display:** Abbreviates common CRS units (`metre` → `m`, `degree` → `°`, etc.) and renders square pixels cleanly as a single value (e.g., `0.00312 m`) while preserving full `X × Y unit` on hover.
- **Masked `Byte` preview transparency:** `_make_thumb()` now honors internal/external per-dataset masks (`-b mask`) on `Byte` rasters (skipping only palette/alpha bands) so masked corners render transparent instead of solid black.

### RustGIS plugin
- **Byte-level TIFF IFD/`TileOffsets` COG check:** `rio_engine.inspect_raster()` now inspects TIFF IFD offsets and `TileOffsets` (tag `324`) so valid legacy COGs missing GDAL's optional `LAYOUT=COG` ghost header are recognized as `Legacy COG` (`is_cog=True`) while catching unpacked IFDs, post-main overviews, and `KNOWN_INCOMPATIBLE_EDITION=YES`.
- **Tag `42113` `NoData` health warning:** Recovers out-of-range `GDAL_NODATA` values from TIFF tag `42113` when `rasterio` omits them and surfaces an integer range warning.
- **Plain-text dialog reports:** Replaced raw Markdown (`###`, `**`, backticks, pipe tables) in `main.py` command `report` outputs with clean aligned plain text suited for RustGIS's monospace output panel.

### Documentation & samples
- **Whole-raster gigabyte visual examples:** Added full-raster multi-gigabyte benchmarks (`1.10 GP` 1 cm drone orthophoto, `16.83 GP` CONUS NLCD 2021 land cover, `100.2 MP` Colorado 1 m LiDAR DEM) to `README.md`, and clarified legacy-COG labels in `tools/sample_rasters.json`.

## 1.0.2 — 2026-12-07

### RustGIS plugin
- **Preserve partial alpha in explicit `fourth_band="alpha"` mode:** `_inspect_fourth_band` now verifies whether an explicit 8-bit 4th alpha band is strictly binary `{0, 255}` (`_scan_band_binary`). Non-binary/partial transparency (values `1–254`) or unreadable masks are kept lossless (`ZSTD` in `AUTO` codec mode) or allowed with `WEBP`/`DEFLATE`/`ZSTD`/`LZW`, and explicit `JPEG` raises an error before writing instead of silently flattening partial alpha to a 1-bit internal mask.

### Developer tools
- **URL-referenced production test samples:** Added `tools/sample_rasters.json`, `tools/fetch_test_samples.py` (`--tier standard|ultra|all`, `--only`, SHA-256 verification), and `.gitignore` entry for `test_samples/` so open-source and public-domain high-resolution GeoTIFFs are fetched on demand without storing rasters in Git.

## 1.0.1 — 2026-12-07

### Shared engine, desktop app, CLI & QGIS plugin
- **Default existing-file policy (`rename`):** Changed the default `if_exists` policy from `overwrite` to `rename` across the desktop UI, CLI, shared engines, and QGIS plugin (`version=1.0.1`).
- **Symlink & excluded folder input protection:** Resolved canonical paths (`os.path.realpath`) and checked `os.path.samefile` in `rasteropt.compress.plan_outputs`, `rasteropt.cog_plan._plan_outputs`, and per-file engine guards, and passed excluded `*_COG` / `*_compressed` folder files as `protected_paths` so independent pre-existing files are never overwritten.
- **NIR-safe 4th-band detection:** Updated `rasteropt.verify.alpha_looks_like_data` (and `rasteropt.bench.run_trial`) to scan across all blocks of an alpha-tagged 8-bit 4th band, check NIR/IR band descriptions, and fail safe to lossless on oversized rasters or read errors.

### RustGIS plugin
- **Compatibility:** Declare `minRustgisVersion: "0.7.0"` for `mode: "path"` file inputs, and enforce this check in `rustgis/build_plugin.py`.
- **Symlink & source protection:** Resolve canonical paths (`os.path.realpath`) and check `os.path.samefile` in `plan_output_paths` and engine entry points so symlinks/hardlinks pointing at source files are never overwritten.
- **Excluded folder outputs protection:** Pass excluded `*_COG` / `*_compressed` files as protected paths to `plan_output_paths` and default `if_exists` to `"rename"` across tools and commands, preventing independent existing files from being overwritten.
- **NIR-safe 4th-band handling:** Scan the full band (with a large-raster fail-safe and band-description check) instead of a single 512×512 center sample, and add a `fourth_band` parameter (`auto`, `data`, `alpha`) across COG and GeoTIFF compression tools/commands.
- **Resampling extent & dataset masks:** Use ceiling pixel counts in `_stage_preprocessed_source` so pixel-size resampling covers the full source extent, preserve per-dataset validity masks through `WarpedVRT(..., add_alpha=True)`, store dataset masks internally (`GDAL_TIFF_INTERNAL_MASK="YES"`) in `compress_one_geotiff`, and verify both extent and masks in `_verify_output`.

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
