"""Raster Optimizer: checked Cloud Optimized GeoTIFF and GeoTIFF compression for QGIS Processing."""


def classFactory(iface):  # noqa: N802 (name required by QGIS)
    from .plugin import RasterOptimizerPlugin
    return RasterOptimizerPlugin(iface)
