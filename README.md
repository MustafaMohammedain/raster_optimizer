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
  choose. Optional steps on the way: resample to a new pixel size, clip to polygons (GeoPackage,
  Shapefile, KML, GeoJSON and more, with an optional SQL filter), and make pure-black pixels
  transparent, which removes the black border of many orthophotos.
- **Compress (GeoTIFF).** Writes smaller GeoTIFFs for storage and delivery: lossless DEFLATE, ZSTD or
  LZW, or lossy JPEG or WebP, with exact levels (DEFLATE 1–9, ZSTD 1–22), quality and TIFF predictor.
  Tiling and overviews are optional, and a size guard keeps the original when the output would not
  be smaller.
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
- **Command line.** The same batch tools without the window, for scripts and scheduled jobs.

Inputs can be GeoTIFF or any other raster your GDAL reads, such as ERDAS Imagine (`.img`), ASCII
grid (`.asc`), JPEG 2000 (`.jp2`) or a VRT. Outputs are always GeoTIFF.

How much space you save depends on the data, the codec and how the source was stored. On the
uncompressed sample rasters in `tools/`, Compress with Auto-route made the 8-bit RGB image 94%
smaller (JPEG) and the palette land-cover map 94% smaller (lossless DEFLATE), but the Float32 DEM
only 45% smaller (lossless ZSTD). Sources that are already compressed save less.

## Visual Examples (Real-World Data)

Real production benchmarks on three ultra-high-resolution open-source GeoTIFFs (referenced by URL in [`tools/sample_rasters.json`](tools/sample_rasters.json); run `python tools/fetch_test_samples.py --tier ultra` to download all three locally into `.gitignore`-protected `test_samples/`):

| Dataset | Dimensions & GSD | Before | After (Raster Optimizer) | Savings | Verification |
|---|---|---|---|---|---|
| Sub-cm drone ortho (`drone_ortho_3mm`) | `24,630 × 13,188` (`324.8 MP`, `3.1 mm/px`) | `57.37 MB` JPEG (non-COG) | `41.15 MB` WebP q75 COG | **−28.3%** vs source (`−95.8%` vs raw) | Valid OGC COG, 6 overviews, mask kept (`37.66 dB` PSNR, `34.0 s`) |
| Gigapixel drone ortho (`drone_ortho_1cm_gp`) | `30,999 × 35,552` (`1.10 GP`, `1.0 cm/px`) | `157.07 MB` JPEG q75 COG | `118.80 MB` WebP q75 COG | **−24.4%** vs JPEG COG (`−96.4%` vs `3.31 GB` raw) | Valid OGC COG, 7 overviews, mask kept (`37.75 dB` PSNR, `95.2 s`) |
| USGS 3DEP 1 m LiDAR DEM (`usgs_dem_1m`) | `10,012 × 10,012` (`100.2 MP`, `1.0 m/px`) | `219.68 MB` LZW pred 3 COG | `164.22 MB` ZSTD pred 3 COG | **−25.2%** vs USGS LZW (`−59.0%` vs `401.0 MB` raw) | **Bit-exact** (`0.000 m` max diff across `57.41M` cells, `3.92 s`) |

### 1. Sub-Centimeter Non-COG Orthophoto → Verified WebP COG (`3.1 mm/px`)

An already-compressed **324.8-megapixel** drone orthophoto (`24,630 × 13,188`, `3.12 mm/px`, `EPSG:32722`) lacking an OGC `LAYOUT=COG` structural header was converted into a verified Cloud Optimized GeoTIFF with WebP quality 75, shrinking storage from **`57.37 MB` to `41.15 MB`** (**−28.3%** vs JPEG, **−95.8%** vs `974.5 MB` raw) in `34.0 s` while preserving all 6 internal overviews, the per-dataset transparency mask, and `37.66 dB` visual fidelity.

![Sub-centimeter 3.1 mm/px non-COG drone orthophoto converted into a smaller verified WebP Cloud Optimized GeoTIFF](docs/images/example-3mm-ortho-cog.png)

```powershell
python -m rasteropt --cli cog test_samples/drone_ortho_3mm_noncog_rgb.tif -c WEBP -q 75
```

### 2. Gigapixel Drone Orthophoto Re-optimization (`1.0 cm/px` · `1.10 GP`)

A **1.10-gigapixel** (`30,999 × 35,552`, `1.00 cm/px`, `EPSG:32632`) Cloud Optimized GeoTIFF of **Kråkerøy Kirke** (already JPEG q75 compressed at `157.07 MB`, `3.31 GB` uncompressed) was re-encoded to a WebP q75 COG at **`118.80 MB`** (**−24.4%** vs the original JPEG COG, **−96.4%** vs raw) in `95.2 s`, keeping 7 internal overviews (`[2..128]`), its transparency mask, and `37.75 dB` native detail.

![1.0 cm/px 1.10-gigapixel Kråkerøy Kirke drone orthophoto re-optimized from 157.07 MB JPEG COG to 118.80 MB WebP COG](docs/images/example-1cm-gigapixel-cog.png)

```powershell
python -m rasteropt --cli cog test_samples/drone_ortho_1cm_gigapixel_rgb.tif -c WEBP -q 75
```

### 3. 1-Meter USGS 3DEP LiDAR DEM — Bit-Exact ZSTD COG & Codec Advisor

A **100.2-megapixel** `Float32` 1 m LiDAR DEM tile (`10,012 × 10,012`, `EPSG:26916`, `AL_11County_B23`) shipped by USGS with `LZW` (`predictor=3`) at **`219.68 MB`** was optimized by **Auto-route** (`ZSTD`, floating-point `predictor=3`) down to **`164.22 MB`** (**−25.2%** vs USGS LZW, **−59.0%** vs `401.0 MB` raw) in **`3.92 s`**. Full-raster verification confirmed **`0.000000 m`** maximum elevation difference across all **57,406,023** terrain pixels and **0 mismatches** across all **42,834,121** `NoData` cells (`-999999`). For workflows that tolerate `±1 cm` vertical error, **Codec Advisor** further identified `LERC+ZSTD (±0.01 m)` at an estimated **`~42.7 MB`** (**−80.6%** vs USGS LZW).

![USGS 3DEP 1 m Float32 LiDAR DEM compressed bit-exact with Auto-route ZSTD from 219.68 MB to 164.22 MB plus LERC+ZSTD Codec Advisor comparison](docs/images/example-1m-lidar-dem.png)

```powershell
# Bit-exact Auto-route optimization (ZSTD + floating-point predictor 3)
python -m rasteropt --cli cog test_samples/usgs_3dep_1m_lidar_dem_f32.tif --auto-route

# Benchmark lossless vs LERC+ZSTD tolerances on sample windows
python -m rasteropt --cli bench test_samples/usgs_3dep_1m_lidar_dem_f32.tif --kind trial
```

*Open data attribution: 3.1 mm/px orthophoto © Lapig/UFG via OpenAerialMap ([CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/)); 1.0 cm/px Kråkerøy Kirke orthophoto © Johannes Andersen via OpenAerialMap ([CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/)); 1 m LiDAR DEM courtesy of the [U.S. Geological Survey 3DEP](https://www.usgs.gov/3d-elevation-program) (`AL_11County_B23`, U.S. Public Domain).*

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
  a GDAL wheel. The app finds them on start. Optimize needs GDAL 3.1 or later (the COG driver). ZSTD
  and WebP are offered when your GDAL build has them; the Advisor also tests LERC.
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
