# Roadmap

Planned work, roughly in order. Nothing here is promised for a date; open an issue to discuss an
item or to suggest another.

## Next

- **Exact NoData with lossy codecs (opt-in).** Today JPEG and WebP can change pixel values beside
  NoData areas; the app warns about this ("NoData edges"). An option would write a mask from the
  NoData value so the edge stays exact.
- **Command line: `--dry-run` and a machine-readable report.** The sample measurement and a JSON or
  CSV result per file, for scripts and audits.
- **Browser tests in the repository.** The interface checks used during development (batches,
  statuses, accessibility) packaged with their test-data generator, so contributors can run them.
- **QGIS plugin on plugins.qgis.org.** Version 1.0.0 ([`qgis/`](../qgis/README.md)) has Optimize
  (COG) and Compress (GeoTIFF). Next: test it on Windows with QGIS 3.44 LTR and on QGIS 4, publish
  it, then add clipping and resampling, Inspect and the Codec Advisor.

## Later

- **LERC for DEMs, with an error limit.** LERC is already tested by the Codec Advisor, including a
  ±0.01 error limit for float rasters. The next step is to offer it in Optimize and Compress,
  with the error limit (`MAX_Z_ERROR`) as a setting.
- **Watch folders.** Point Raster Optimizer at the export folder of a processing tool (Pix4D,
  Metashape, DJI Terra). It then optimizes and checks each new raster once it is complete, with a
  saved preset.
- **Before-and-after swipe in Inspect.** A split view with synchronised zoom, plus a map of the
  difference between the original and a lossy output.
- **Mosaic and retile.** Merge many tiles into one COG through a VRT, or split a very large raster
  into a tile grid.
- **Band tools.** Drop an alpha band that is fully opaque, pick or reorder bands (for example RGB out
  of RGB + NIR), scale 16-bit imagery to 8-bit for viewing, and harmonise NoData values.
- **Reprojection and web tiling.** A target coordinate system, and GDAL's COG `TILING_SCHEME`
  (for example `GoogleMapsCompatible`) for web maps.
- **STAC metadata.** A STAC item written beside each COG, with its footprint, pixel size and checksum.
- **Cloud upload.** Send finished COGs to S3-compatible storage, Azure Blob or Google Cloud Storage,
  check range-request speed, and keep a small local VRT that points at the cloud copy.
- **More formats.** MRF (Meta Raster Format, with LERC or JPEG) and raster PMTiles.

## Done

See the [changelog](../CHANGELOG.md).
