# Raster Optimizer for RustGIS

Create **Cloud Optimized GeoTIFFs (COGs)**, compress GeoTIFFs with **Auto-route** and exact codec/predictor control, inspect COG structure, and benchmark codecs with **Codec Advisor** directly inside **RustGIS Desktop** and **`rustgis-cli`**.

> **Note:** Raster Optimizer is a Python process plugin (`runtime: "process"`, *Not sandboxed*). It runs on RustGIS Desktop and `rustgis-cli`, not in the browser app. On first install, RustGIS automatically provisions Python 3.12 with prebuilt `rasterio` (bundling GDAL) and `numpy` wheels via `uv` — no separate GDAL or QGIS installation is needed.

## Ribbon Tab, Tools & Commands

### Map Layers (One-Step Interactive Workflow)
- **Optimize Active (COG)** (`optimize-active-cog`) — Convert an open map raster layer into a verified COG (supports Auto-route, DEFLATE, ZSTD, LZW, JPEG, WebP, and LERC / LERC_DEFLATE / LERC_ZSTD with `max_z_error`; writes to a temporary file by default and adds it straight to the map, or saves permanently to a chosen folder).
- **Compress Active** (`compress-active`) — Compress an open map raster layer with exact DEFLATE/ZSTD levels, JPEG/WebP quality, LERC `max_z_error`, TIFF predictor, and optional size guard.
- **Inspect & COG Check** (`inspect-active-raster`) — Check COG compliance (`LAYOUT=COG`, tiling, IFDs, overviews), compression, CRS, and health notes without touching `.aux.xml`.
- **Codec Advisor** (`advise-active-raster`) — Benchmark suitable lossless & lossy codecs (DEFLATE, ZSTD, LZW, LERC+ZSTD, JPEG, WebP) on sample windows and display a ranked table of estimated size, speed, and fidelity (PSNR / RMSE / max error).
- **Load Last Output** (`load-last-output`) — Add the most recent tool output directly onto the map.

### File & Batch Tools (Tools › Plugins › Raster Optimizer)
- **Optimize to COG** (`optimize-cog`) & **Optimize Folder (COG)** (`optimize-folder`)
- **Compress GeoTIFF** (`compress-geotiff`) & **Compress Folder** (`compress-folder`)
- **Codec Advisor** (`codec-advisor`)

## Safety & Permissions

- Sources are never overwritten; outputs are written atomically to temporary files and verified (dimensions, bands, dtype, CRS, geotransform, NoData, alpha mask) before replacing targets.
- `files`: Read local raster files and write optimized GeoTIFF/COG outputs.
- `edit`: Load generated GeoTIFF/COG outputs back onto the active RustGIS map (`layer.addData`).

## License

MIT © 2026 Mustafa Mohammedain.
