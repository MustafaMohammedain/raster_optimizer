# Third-party notices

## Fonts

`rasteropt/web/fonts/` holds two typefaces, unmodified:

| File | Typeface | Copyright | License |
|---|---|---|---|
| `outfit.woff` | Outfit 1.100 | 2021 The Outfit Project Authors ([Outfit-Fonts](https://github.com/Outfitio/Outfit-Fonts)) | SIL Open Font License 1.1 |
| `geistmono.woff2` | Geist Mono 1.701 | 2024 The Geist Project Authors ([geist-font](https://github.com/vercel/geist-font)) | SIL Open Font License 1.1 |

The copyright and license entries above are the ones embedded in the font files. The full license
text is in [`rasteropt/web/fonts/OFL.txt`](rasteropt/web/fonts/OFL.txt).

## Runtime dependencies (not bundled)

Raster Optimizer runs [GDAL](https://gdal.org) (MIT license) through its Python bindings, from
whichever GDAL environment you select: OSGeo4W, QGIS, Conda or a GDAL wheel. NumPy is used when it is
present. Neither is included in this repository.

## Images

The logo and the rasters shown in `docs/images/` are generated from synthetic data by
`rasteropt/artwork.py` and `tools/make_sample_rasters.py`. They contain no third-party imagery.
