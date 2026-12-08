# Command line

The command line runs the same engines as the app, without the window. It is useful for scripts,
scheduled tasks and servers.

```powershell
python -m rasteropt --cli <command> [options]
```

Run it from the folder that holds `rasteropt`, with any Python 3.8+. GDAL does not have to be in that
Python. The command line uses the GDAL environment you selected in the app. Failing that, it uses
the first one it finds with the COG driver, or else the first one with GDAL.

| Command | What it does |
|---|---|
| `cog` | Writes Cloud Optimized GeoTIFFs |
| `compress` | Writes compressed GeoTIFFs |
| `inspect` | Prints a raster's properties and its COG check |
| `bench` | Tests codecs on a sample of a raster, or measures read speed |

`python -m rasteropt --cli <command> --help` prints the options of each command.

## Exit codes

`cog`, `compress` and `bench` return:

| Code | Meaning |
|---|---|
| `0` | Every file was done or skipped (an existing output with `--if-exists skip`, or the size guard `--keep-smaller`) |
| `3` | The batch finished, but some files failed |
| `1` | No file was done or skipped |
| `2` | The batch could not run: no GDAL, no input rasters, invalid settings, or an unexpected error (see the log) |

## Options shared by `cog` and `compress`

| Option | Meaning |
|---|---|
| `inputs` | Raster files or folders, one or more |
| `-o, --out FOLDER` | Output folder. Without it, each output is saved next to its input |
| `--suffix TEXT` | Added to each output name. Default `_COG` (`cog`) or `_compressed` (`compress`) |
| `--if-exists overwrite\|skip\|rename` | What to do when the output exists. Default `rename` (adds `_2`) |
| `--recursive` | Include subfolders of input folders |
| `--filter PATTERNS` | Wildcards for files in folders, separated by `;` |
| `--single-thread` | Do not use several CPU cores inside GDAL |
| `--cache-mb N` | GDAL cache in MB. `0` = automatic (streaming) |
| `--files-at-once N` | Process small files in parallel: `auto`, `1`, `2` or `4` |
| `--sparse` | Do not write empty tiles (`SPARSE_OK=TRUE`) |
| `-c, --compression CODEC` | `DEFLATE`, `ZSTD`, `LZW`, `JPEG`, `WEBP`, `LERC`, `LERC_DEFLATE` or `LERC_ZSTD` |
| `--auto-route` | Pick the codec per raster (see below). `-c` is then ignored |
| `-q, --quality N` | JPEG or WebP quality, 1–100 |
| `--max-z-error VALUE` | LERC max error per pixel (`0` = lossless, e.g. `0.01` = 1 cm for metric DEMs). Default `0.0` |

**Auto-route.** The same rule as in the app:
- 8-bit RGB, or RGB plus an alpha band, gets JPEG;
- floating-point rasters get ZSTD;
- palette and 1-bit rasters get DEFLATE;
- everything else, including RGB + NIR, gets ZSTD.

Without ZSTD in your GDAL build, DEFLATE replaces ZSTD.

## `cog`

```powershell
python -m rasteropt --cli cog inputs... [options]
```

| Option | Meaning |
|---|---|
| `--effort fast\|balanced\|max` | How hard DEFLATE, ZSTD, LERC_DEFLATE or LERC_ZSTD work. Default `balanced` |
| `--blocksize 256\|512\|1024\|2048` | Tile size in pixels. Default `512` |
| `--no-overviews` | Do not build overview levels |
| `--resampling AUTO\|AVERAGE\|NEAREST\|BILINEAR\|CUBIC` | Overview resampling. `AUTO`: nearest neighbour for palette rasters, average otherwise |
| `--mask-black` | Make every pure-black `(0, 0, 0)` pixel transparent (3-band 8-bit RGB only); removes black borders |
| `--pixel-size SIZE` | Resample to this pixel size (GSD), in the units of the coordinate system |
| `--pixel-resampling METHOD` | Resampling for `--pixel-size`: `AUTO`, `AVERAGE`, `BILINEAR`, `CUBIC`, `CUBICSPLINE`, `LANCZOS`, `NEAREST`, `MODE` |
| `--clip FILE` | Clip to the polygons in a vector file (KML, KMZ, GeoPackage, Shapefile, GeoJSON, GML) |
| `--clip-layer NAME` | Layer to use from `--clip` |
| `--clip-where SQL` | Attribute filter for `--clip`, for example `"phase = 2"` |
| `--clip-mode auto\|alpha\|nodata` | Outside the polygons: transparent (alpha), a NoData value, or chosen automatically |
| `--clip-nodata VALUE` | The NoData value for `--clip-mode nodata` |
| `--no-crop` | Mask outside the polygons, but keep the raster's full extent |
| `--all-touched` | Keep every pixel that the polygon boundary touches |

## `compress`

```powershell
python -m rasteropt --cli compress inputs... [options]
```

| Option | Meaning |
|---|---|
| `-l, --level N` | DEFLATE level 1–9 (DEFLATE / LERC_DEFLATE), or ZSTD level 1–22 (ZSTD / LERC_ZSTD) |
| `--predictor auto\|1\|2\|3` | TIFF predictor (DEFLATE, ZSTD, LZW; ignored for LERC). `auto`: 3 for floating point, 2 for other integer data, 1 (none) for palette, 1-bit and complex rasters |
| `--no-tile` | Write strips instead of tiles |
| `--blocksize 256\|512\|1024` | Tile size in pixels |
| `--bigtiff IF_SAFER\|IF_NEEDED\|YES\|NO` | BigTIFF container (needed above 4 GB) |
| `--overviews` | Build internal overview levels |
| `--ovr-resampling AUTO\|AVERAGE\|NEAREST\|BILINEAR\|CUBIC` | Overview resampling |
| `--keep-smaller` | Size guard: keep the original when the output would be larger |

## `inspect`

```powershell
python -m rasteropt --cli inspect rasters... [--json]
```

Prints one line per raster:

```
[VALID COG] site_COG.tif  |  12000x9000 3b Byte  |  41.2 MB  |  JPEG  |  5 ovr
```

The fields are: the COG check, the file name, its size in pixels, bands and data type, file size,
compression, and overview levels. `--json` prints the full result, including the coordinate system,
the extents and the health notes.

## `bench`

```powershell
python -m rasteropt --cli bench raster [--kind trial|speed] [options]
```

| Option | Meaning |
|---|---|
| `--kind trial` | Codec Advisor: tries every suitable codec on sample windows |
| `--kind speed` | Read Speed Test: converts full-width strips to COG with different GDAL cache and thread settings, each from a cold read |
| `--sample N` | Codec Advisor: sample size in pixels |
| `--no-spread` | Codec Advisor: use one centre window instead of five spread across the raster |
| `--rows N` | Read Speed Test: strip height in pixels (`0` = 10240). Halved when the raster is too short for enough separate strips |
| `-o, --out FOLDER` | Read Speed Test: scratch folder |

## Examples

```powershell
# Orthophotos to COG: JPEG quality 80, 0.10 m pixels, clipped to a site boundary
python -m rasteropt --cli cog D:\Orthos --recursive -c JPEG -q 80 --pixel-size 0.10 --clip site.gpkg -o D:\COGs

# A mixed survey folder, with a codec per raster
python -m rasteropt --cli cog D:\Survey --recursive --auto-route -o D:\COGs

# DEMs with ZSTD level 6, keeping any original that would grow
python -m rasteropt --cli compress D:\DEMs --recursive -c ZSTD --level 6 --keep-smaller -o D:\DEMs_small

# DEMs to COG with LERC+ZSTD (max 0.01 m error per pixel; omit --max-z-error or pass 0 for lossless)
python -m rasteropt --cli cog D:\DEMs --recursive -c LERC_ZSTD --max-z-error 0.01 -o D:\DEM_COGs

# Check a delivered COG
python -m rasteropt --cli inspect D:\COGs\site_COG.tif

# Which codec suits this ortho?
python -m rasteropt --cli bench D:\Orthos\sample.tif --kind trial
```

In a PowerShell script, `$LASTEXITCODE` holds the exit code after each command.
