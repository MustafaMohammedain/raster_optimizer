# Raster Optimizer — RustGIS Plugin

This folder contains the **RustGIS Desktop & `rustgis-cli`** plugin for **Raster Optimizer** (mirroring `qgis/`).

Unlike the desktop app and QGIS plugin (which use system/QGIS `osgeo.gdal`), the RustGIS plugin uses **`rasterio` + `numpy`** (prebuilt PyPI wheels bundling GDAL 3.12+ with COG, DEFLATE, ZSTD, LZW, JPEG, WebP, and LERC) while sharing Raster Optimizer's pure-Python rules (`rasteropt/common.py` and `rasteropt/cog_base.py`). This allows RustGIS's `uv` runtime to install the plugin cleanly on Windows, macOS, and Linux and pass `opengeos/rustgis-plugins` CI.

---

## 1. Build & Validate `.rgplugin`

From the repository root:

```bash
python rustgis/build_plugin.py
```

Optional flags:

```bash
# Verify the git tag matches plugin.json version
python rustgis/build_plugin.py --tag v1.0.2

# Also fetch and run opengeos/rustgis-plugins scripts/build.py checks online
python rustgis/build_plugin.py --registry-check
```

Outputs in `dist/`:
- `dist/raster-optimizer-<version>.rgplugin` — reproducible ZIP archive (all files at archive root, zero dead `osgeo` code).
- `dist/raster-optimizer.json` — ready-to-submit registry entry for `opengeos/rustgis-plugins` (`registry/raster-optimizer.json`).

---

## 2. Test Locally

### Automated Unit & Protocol Tests
```bash
python -m pytest -v rustgis/tests/test_rustgis_plugin.py
```

### Live Test in RustGIS Desktop
1. Open RustGIS Desktop → **Plugins › Plugin Manager › Settings**:
   - For live-reloading development: click **Add Plugin Folder…** and select `rustgis/raster_optimizer/`.
   - Or to test the exact release archive: click **Install From File…** and choose `dist/raster-optimizer-1.0.2.rgplugin`.
2. Click **Prepare** if shown (downloads Python 3.12 + `rasterio`/`numpy` once via `uv`).
3. Open a local GeoTIFF on the map and try the **Raster Optimizer** ribbon tab:
   - **Map Layers:** `Optimize Active (COG)`, `Compress Active`, `Inspect & COG Check`, `Codec Advisor`, `Load Last Output`.
   - **File & Batch Tools:** `Optimize to COG`, `Optimize Folder (COG)`, `Compress GeoTIFF`, `Compress Folder`, `Codec Advisor`.

### Headless Smoke Test (`rustgis-cli`)
```bash
rustgis-cli plugins install dist/raster-optimizer-1.0.2.rgplugin
rustgis-cli run --sample --cmd info.commands --cmd plugin:raster-optimizer/inspect-active-raster
rustgis-cli plugins uninstall raster-optimizer
```

---

## 3. Publish to the Official RustGIS Plugin Registry

1. Attach `dist/raster-optimizer-<version>.rgplugin` to GitHub Release `v<version>` on `MustafaMohammedain/raster_optimizer`.
2. Fork [opengeos/rustgis-plugins](https://github.com/opengeos/rustgis-plugins) and copy `dist/raster-optimizer.json` to `registry/raster-optimizer.json`.
3. Open a Pull Request on `opengeos/rustgis-plugins` (do **not** commit plugin source code to `opengeos/rustgis-plugins`).
4. CI verifies the SHA-256 hash, manifest rules, and runs `scripts/smoke.py` in `rustgis-cli`; after maintainer review and merge, the plugin appears in **Plugins › Plugin Manager › Browse**.
