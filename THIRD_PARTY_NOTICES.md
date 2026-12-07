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

The logo and the UI screenshots in `docs/images/` are generated from synthetic data by
`rasteropt/artwork.py` and `tools/make_sample_rasters.py`.

The real-world visual example figures in `docs/images/` depict open-licensed datasets (which are
referenced by URL in `tools/sample_rasters.json` and not redistributed in the repository):

- `docs/images/example-1cm-gigapixel-cog.png` — derived from the Kråkerøy Kirke orthophoto by
  **Johannes Andersen** via [OpenAerialMap](https://openaerialmap.org/) ([CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
- `docs/images/example-conus-nlcd-cog.png` — derived from **USGS / MRLC** NLCD 2021 Continental
  United States 30 m land cover (`nlcd_2021_land_cover_30m`, U.S. Public Domain).
- `docs/images/example-1m-lidar-dem.png` — derived from **U.S. Geological Survey 3DEP** 1 m LiDAR
  elevation data (`CO_SoPlatteRiver_Lot2a_2013`, U.S. Public Domain).
