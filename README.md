<p align="center">
  <img src="rasteropt/web/icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">Raster Optimizer</h1>

<p align="center">
  Make rasters fast, compact and efficient for web streaming and the desktop:<br>create Cloud
  Optimized GeoTIFFs (COGs) and compress a variety of raster formats, saving up to 90% of storage.
</p>

<p align="center">
  <a href="docs/user-guide.md">User guide</a> ·
  <a href="qgis/README.md">QGIS plugin</a> ·
  <a href="docs/cli.md">Command line</a> ·
  <a href="docs/architecture.md">How it works</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

![Three rasters planned for Optimize: each row shows the raster, its size and type, the codec it will get and the estimated output size, with a summary of the batch under the table; Configure, with Output & Run first, is on the right and the batch bar with the Run button at the bottom](docs/images/cloud-optimize.png)

Raster Optimizer is a desktop app and a QGIS plugin for remote sensing, photogrammetry, survey and
GIS work. It turns heavy rasters (high-resolution imagery, orthomosaics, DEMs, thematic maps) into
**Cloud Optimized GeoTIFFs** that draw quickly at any zoom and stream over the web, and into
**smaller GeoTIFFs**, with lossless or lossy compression as you choose. It also **inspects** rasters,
so you can see what you have before and after.

It runs GDAL for you, in batches, with settings that suit each kind of raster. It never changes your
source files, and it keeps an output only after checking it against its source.

## Why Cloud Optimized GeoTIFF

A Cloud Optimized GeoTIFF (COG) is a regular GeoTIFF whose inside is arranged for reading in parts:
the image is cut into tiles, reduced-resolution copies (overviews) are stored in the same file, and
the parts are ordered so that a reader can ask for just the bytes it needs with HTTP range requests.
In practice:

- a web map or a cloud tool reads only the part of the image it shows, straight from cloud storage
  or a web server, instead of downloading the whole file;
- desktop GIS draws it quickly at any zoom, because the overviews are inside the file;
- it is still a GeoTIFF, so any software that reads GeoTIFF opens it. One file serves both uses.

COG is an OGC standard (version 1.0, 2023). Read more at [cogeo.org](https://cogeo.org/), in the
[OGC standard](https://docs.ogc.org/is/21-026/21-026.html) and in GDAL's
[COG driver documentation](https://gdal.org/en/stable/drivers/raster/cog.html).

## What it does

- **Optimize (COG).** Writes Cloud Optimized GeoTIFFs, with the tile size, overviews and codec you
  choose: lossless DEFLATE, ZSTD or LZW, LERC / LERC_DEFLATE / LERC_ZSTD (lossless at max error 0,
  or error-bounded for DEMs and scientific grids), or lossy JPEG or WebP. Optional steps on the way:
  resample to a new pixel size, clip to polygons (GeoPackage, Shapefile, KML, GeoJSON and more, with
  an optional SQL filter), and make pure-black pixels transparent, which removes the black border of
  many orthophotos.
- **Compress (GeoTIFF).** Writes smaller GeoTIFFs for storage and delivery: lossless DEFLATE, ZSTD or
  LZW, LERC / LERC_DEFLATE / LERC_ZSTD (`MAX_Z_ERROR`), or lossy JPEG or WebP, with exact levels
  (DEFLATE 1–9, ZSTD 1–22), quality, max error per pixel and TIFF predictor. Tiling and overviews are
  optional, and a size guard keeps the original when the output would not be smaller.
- **Auto-route.** Picks a codec for each raster from its data, so orthophotos, DEMs and thematic maps
  can share one batch:
  - 8-bit RGB, or RGB with alpha → JPEG;
  - floating-point rasters such as DEMs → ZSTD with the floating-point predictor;
  - palette and 1-bit maps → DEFLATE;
  - everything else, including RGB + NIR → lossless ZSTD.
- **Inspect.** Coordinate system, extents, pixel size, ground area, storage layout, bands and health
  notes; band statistics and histograms on demand; a quick-look preview with colour ramps for DEMs;
  and a COG check, with GDAL's own validator when your GDAL includes it.
- **Advisor.** Tries each suitable codec on sample windows of your raster and reports the estimated
  size, write and read speed, and fidelity (PSNR for 8-bit data, otherwise the largest per-pixel
  error). A read-speed test times GDAL cache and thread settings on your disk.
- **QGIS plugin.** Optimize (COG) and Compress (GeoTIFF) inside QGIS, on the same engine: in the
  Processing Toolbox, the Plugins toolbar and the Raster menu. See [qgis/README.md](qgis/README.md).
- **RustGIS plugin.** Optimize (COG), Compress (GeoTIFF), Inspect & COG Check, and Codec Advisor inside
  RustGIS Desktop and `rustgis-cli`. See [rustgis/README.md](rustgis/README.md).
- **Command line.** The same batch tools without the window, for scripts and scheduled jobs.

Inputs can be GeoTIFF or any other raster your GDAL reads, such as ERDAS Imagine (`.img`), ASCII
grid (`.asc`), JPEG 2000 (`.jp2`) or a VRT. Outputs are always GeoTIFF.

How much space you save depends on the data, the codec and how the source was stored. On the
uncompressed sample rasters in `tools/`, Compress with Auto-route made the 8-bit RGB image 94%
smaller (JPEG) and the palette land-cover map 94% smaller (lossless DEFLATE), but the Float32 DEM
only 45% smaller (lossless ZSTD). Sources that are already compressed save less.

## Visual Examples (Real-World Data)

Whole-raster benchmarks across multi-gigabyte open-source GeoTIFFs covering all three Raster Optimizer data families (referenced by URL in [`tools/sample_rasters.json`](tools/sample_rasters.json); run `python tools/fetch_test_samples.py --tier ultra` to fetch them locally into `.gitignore`-protected `test_samples/`):

| Dataset (Whole Raster) | Dimensions & Uncompressed Size | Before | After (Raster Optimizer) | Savings | Verification |
|---|---|---|---|---|---|
| **1.10-GP Drone Orthophoto** (`drone_ortho_1cm_gp`) | `30,999 × 35,552` (`1.10 GP`, `3.31 GB` raw BigTIFF, `1.0 cm/px`) | `3.31 GB` raw BigTIFF / `157.1 MB` OAM JPEG COG | `116.8 MB` WebP q75 COG (`166.5 MB` Auto-route JPEG q80) | **−96.5%** vs raw (**−25.6%** vs OAM JPEG) | Valid OGC COG, 7 overviews `[2..128]`, mask preserved, `37.83 dB` WebP / `46.79 dB` JPEG PSNR |
| **Full-CONUS NLCD 2021 Land Cover** (`nlcd_conus_30m`) | `161,190 × 104,424` (`16.83 GP`, `16.83 GB` raw, `30 m/px`) | `16.83 GB` raw / `1.636 GB` USGS LZW COG | `1.621 GB` ZSTD COG (`effort=max`, sparse) | **−90.4%** vs raw (**−0.9%** vs USGS LZW, `78.4 s`) | **Bit-exact** (`0` mismatches across all `16.83B` pixels), exact NLCD palette & 11 NEAREST overviews |
| **USGS 1 m Colorado LiDAR DEM** (`usgs_dem_1m_co`) | `10,012 × 10,012` (`100.2 MP`, `401.0 MB` raw, `1.0 m/px`) | `399.5 MB` Legacy LZW COG (no pred, no `LAYOUT=COG`) | `200.3 MB` Auto-route ZSTD COG (`pred 3`) | **−49.9%** vs USGS LZW (**−50.0%** vs raw, `1.44 s`; `LERC ±0.01 m` ~`71.9 MB` / **−82.0%**) | **Bit-exact** (`0.000 m` max diff across `99.46M` terrain cells; `0` NoData mismatches), valid OGC COG |

### 1. Whole 1.10-Gigapixel 1 cm Drone Orthophoto (`3.31 GB` Raw BigTIFF → `116.8 MB` WebP COG)

Starting from a **`3.31 GB` uncompressed stripped BigTIFF** of the entire `30,999 × 35,552` **Kråkerøy Kirke** drone survey (`1.00 cm/px`, `EPSG:32632`, `3.31 GB` raw pixel payload — typical of unoptimized photogrammetry exports), **Auto-route** (`JPEG q80 COG`) reduced storage to **`166.5 MB`** (**−95.0%** vs raw, `85.4 s`, `46.79 dB` native detail), and **WebP q75 COG** compressed the full survey to **`116.8 MB`** (**−96.5%** vs raw, and **−25.6%** smaller than the original `157.1 MB` OpenAerialMap JPEG q75 COG) while keeping all 7 internal overviews (`[2..128]`), its transparency mask, and `37.83 dB` visual fidelity.

![Whole 1.10-gigapixel Kråkerøy Kirke drone orthophoto compressed from a 3.31 GB raw BigTIFF down to a 116.8 MB WebP Cloud Optimized GeoTIFF](docs/images/example-1cm-gigapixel-cog.png)

```powershell
# Re-optimize or convert a whole gigapixel orthophoto to a compact WebP COG
python -m rasteropt --cli cog test_samples/drone_ortho_1cm_gigapixel_rgb.tif -c WEBP -q 75
```

### 2. Whole Continental United States 30 m Land Cover (`16.83 GB` Raw / `16.83 GP` → `1.621 GB` ZSTD COG)

Processing the **entire contiguous United States** (`161,190 × 104,424`, `16.83 billion` categorical pixels, `16.83 GB` uncompressed `UInt8`, distributed by USGS/MRLC as a `1.636 GB` LZW COG), Raster Optimizer streamed the whole CONUS mosaic with `ZSTD` (`--effort max --sparse`) into a **`1.621 GB`** verified COG (**−90.4%** vs raw, and smaller than the USGS LZW distribution) in **`78.4 s`** (bounded `GDAL_CACHEMAX`). A full block-by-block check across all **16,832,104,560 pixels** confirmed **0 class mismatches** with the exact 256-entry NLCD color table and all 11 `NEAREST` overviews preserved.

![Whole Continental US NLCD 2021 16.83-gigapixel land-cover map optimized bit-exact to a 1.621 GB ZSTD COG with native 30 m Chesapeake detail](docs/images/example-conus-nlcd-cog.png)

```powershell
# Whole-CONUS lossless ZSTD COG with sparse empty-tile skipping
python -m rasteropt --cli cog test_samples/nlcd_2021_conus_30m_palette.tif -c ZSTD --effort max --sparse
```

### 3. Whole 1-Meter USGS Colorado Front Range LiDAR DEM (`399.5 MB` Legacy LZW COG → `200.3 MB` Bit-Exact ZSTD COG)

A full **`10 km × 10 km` 1 m LiDAR tile** of Colorado's South Platte / Front Range (`10,012 × 10,012`, `EPSG:26913`, `99.2%` valid terrain from `1,526–1,890 m`) distributed by USGS as a **legacy `LZW` (`predictor=1`, missing `LAYOUT=COG`) GeoTIFF** at **`399.5 MB`** was upgraded by **Auto-route** (`ZSTD`, floating-point `predictor=3`) into a **`200.3 MB`** verified OGC COG (**−49.9%** vs USGS LZW, halving storage) in **`1.44 s`**. Full-raster verification confirmed **`0.000000 m`** maximum elevation difference across all **99,462,082** terrain pixels and **0 mismatches** across all **778,062** `NoData` cells. For `±1 cm`-tolerant elevation workflows, **Codec Advisor** further identified `LERC+ZSTD (±0.01 m)` at an estimated **`~71.9 MB`** (**−82.0%** vs USGS LZW).

![Whole 10 km x 10 km USGS 3DEP 1 m Colorado Front Range LiDAR DEM halved from 399.5 MB Legacy LZW COG to 200.3 MB bit-exact ZSTD COG in 1.44 s](docs/images/example-1m-lidar-dem.png)

```powershell
# Bit-exact Auto-route optimization (Legacy LZW COG -> ZSTD + floating-point predictor 3 COG)
python -m rasteropt --cli cog test_samples/usgs_3dep_1m_colorado_noncog_dem_f32.tif --auto-route

# Benchmark lossless vs LERC+ZSTD tolerances on sample windows
python -m rasteropt --cli bench test_samples/usgs_3dep_1m_colorado_noncog_dem_f32.tif --kind trial

# Or write an error-bounded (±0.01 m) LERC+ZSTD COG directly
python -m rasteropt --cli cog test_samples/usgs_3dep_1m_colorado_noncog_dem_f32.tif -c LERC_ZSTD --max-z-error 0.01
```

*Open data attribution: 1.0 cm/px Kråkerøy Kirke orthophoto © Johannes Andersen via OpenAerialMap ([CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/)); Contiguous US NLCD 2021 courtesy of USGS / MRLC (U.S. Public Domain, mirrored via `opengeos/datasets`); Colorado 1 m LiDAR DEM courtesy of the [U.S. Geological Survey 3DEP](https://www.usgs.gov/3d-elevation-program) (`CO_SoPlatteRiver_Lot2a_2013`, U.S. Public Domain).*

## Safe by design

- **Sources are only read.** Each output is written to a temporary file next to its target, checked
  against the source (size, band count, data type, georeferencing and NoData), and only then moved
  into place. A cancel, a crash or a failed check never leaves a half-written file under the output
  name, and never destroys an existing output.
- **Inputs are never overwritten.** An output that would land on its own input fails. One that would
  land on another input in the batch gets a `_2` suffix.
- **Folder scans skip the tool's own outputs.** Running a folder twice does not produce
  `name_COG_COG.tif`.
- **Side-file georeferencing is kept.** If the coordinate system or NoData exists only in a `.aux.xml`
  side file, it is carried into the output. Inspecting a raster never changes its `.aux.xml`.
- **A 4th band is transparency only when it is marked as alpha and its values look like it.** JPEG
  keeps any other 4th band, such as NIR, as a band and warns that it becomes lossy. WebP refuses it.
- **Partial failures are reported as such.** A batch where some files fail ends as
  "Done with errors" (exit code `3` on the command line), not "Done".

## Requirements

- **Windows 10 or 11.** The window opens in Microsoft Edge or Google Chrome app mode, and the app
  stops when you close it, unless a batch is still running. The local server and the command line
  also run on Linux, where the automated tests run.
- **Python 3.8 or later** to start the app. A plain Python is enough.
- **GDAL Python bindings**, in any environment on the same PC: OSGeo4W, QGIS, Conda or Miniforge, or
  a GDAL wheel. The app finds them on start. Optimize needs GDAL 3.1 or later (the COG driver). ZSTD,
  WebP and LERC are offered when your GDAL build has them.
- **For the QGIS plugin:** QGIS 3.34 or later, including QGIS 4. It uses the GDAL that comes with QGIS.

## Quick start

1. Download or clone this repository. Keep the `rasteropt` folder next to `Raster Optimizer.pyw`.
2. Double-click **`Raster Optimizer.pyw`**.
3. If the GDAL button in the top bar is red, click it. Pick a GDAL environment, or install a GDAL
   wheel from there.
4. Drop rasters or folders onto the window. In the Configure panel, choose an output folder (or
   **Same folder**) and a preset, then select **Optimize to COG** or **Compress GeoTIFFs**.

The [user guide](docs/user-guide.md) walks through every setting.

| | |
|---|---|
| ![Start screen: a card on a plain background with Add files, Add folder and Paste paths](docs/images/empty-state.png) | ![Results of a batch: 3 of 3 converted, 59% smaller, each output checked](docs/images/results.png) |
| ![Inspect: a cloud-optimized DEM with its properties and a before-and-after preview](docs/images/inspect.png) | ![Advisor: codecs ranked by estimated size, speed and fidelity](docs/images/codec-advisor.png) |

The dark theme follows Windows, or can be set in the top bar:

![The Compress workspace in the dark theme](docs/images/compress-dark.png)

## QGIS plugin

1. Build the plugin zip with `python qgis/build_plugin.py`, or take it from a release.
2. In QGIS: **Plugins › Manage and Install Plugins › Install from ZIP**.
3. Use the **Raster Optimizer** button in the Plugins toolbar, **Raster › Raster Optimizer**, or the
   Processing Toolbox. The tools also work in batch mode, in the model designer and from Python.

What it was tested on, and how it behaves inside QGIS: [qgis/README.md](qgis/README.md).

## Command line

```powershell
# Optimize a folder of orthophotos to COG: JPEG quality 80, 0.10 m pixels, clipped to a site boundary
python -m rasteropt --cli cog D:\Orthos --recursive -c JPEG -q 80 --pixel-size 0.10 --clip site.gpkg -o D:\COGs

# Mixed folder: a codec per raster, the same rule as Auto-route in the app
python -m rasteropt --cli cog D:\Survey --recursive --auto-route -o D:\COGs

# Compress a DEM with ZSTD level 6; keep the original if the output is larger
python -m rasteropt --cli compress D:\DEMs\dem.tif -c ZSTD --level 6 --keep-smaller

# Compress a Float32 DEM to COG with LERC+ZSTD (0.01 m max error; use 0 for lossless)
python -m rasteropt --cli cog D:\DEMs\dem.tif -c LERC_ZSTD --max-z-error 0.01 -o D:\COGs

# Inspect a raster and check it as a COG
python -m rasteropt --cli inspect D:\COGs\site_COG.tif
```

Exit codes:
- `0`: every file was done or skipped (an existing output, or the size guard).
- `3`: the batch finished, but some files failed.
- `1`: no file was done or skipped.
- `2`: the batch could not run.

All options are in the [command-line reference](docs/cli.md).

## Documentation

- [User guide](docs/user-guide.md): every workspace and setting, keyboard shortcuts, troubleshooting.
- [QGIS plugin](qgis/README.md): install, the two tools, how it behaves inside QGIS, tests.
- [Command line](docs/cli.md): all commands and options.
- [How it works](docs/architecture.md): the local server, the GDAL engine process, and the safety
  pipeline.
- [Development](docs/development.md): running from source, the tests and the release checklist.
- [Roadmap](docs/roadmap.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## Project layout

```
Raster Optimizer.pyw     launcher (double-click; no console window)
Raster Optimizer.ico     Windows icon for shortcuts
rasteropt/               the application package
  app.py                 local web server, settings, job control
  engine.py              finds and checks GDAL environments
  worker.py              entry points that run inside the GDAL environment
  cog.py, compress.py    Optimize (COG) and Compress engines
  cog_*.py               parts of the COG engine: settings, planning, clip and warp, helpers
  verify.py              output checks against the source
  inspector.py, bench.py Inspect and Advisor
  cli.py                 command line
  artwork.py             draws the logo (SVG and .ico)
  web/                   the interface: index.html, app.css, js/ (the script in ordered parts), fonts
qgis/                    the QGIS plugin: Processing tools, toolbar and menu on the same engine
  build_plugin.py        builds the plugin zip (copies the engine in)
  tests/                 the plugin's test, run inside QGIS
rustgis/                 the RustGIS Desktop & CLI plugin (rasterio + numpy backend)
  build_plugin.py        builds and validates the .rgplugin package and registry JSON
  tests/                 the RustGIS plugin tests
tests/                   unit and GDAL integration tests of the app
tools/                   synthetic sample generator (make_sample_rasters.py) and URL-based open test sample fetcher (fetch_test_samples.py, sample_rasters.json)
docs/                    documentation and screenshots
```

## Author

Raster Optimizer is made by Mustafa Mohammedain. Developed with the help of AI coding tools. All code
was reviewed and tested, and is maintained, by the author.

Bug reports and ideas are welcome: see [Contributing](CONTRIBUTING.md).

## License

[MIT](LICENSE) © 2026 Mustafa Mohammedain.

The bundled fonts, Outfit and Geist Mono, are under the SIL Open Font License 1.1; see
[third-party notices](THIRD_PARTY_NOTICES.md). The UI screenshots use synthetic rasters generated
by `tools/make_sample_rasters.py`; the real-world visual example figures derive from open-data
rasters under CC-BY 4.0 and U.S. Public Domain licenses (attributed above and in
[third-party notices](THIRD_PARTY_NOTICES.md)).
