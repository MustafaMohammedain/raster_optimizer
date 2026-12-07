"""Optimize (COG): rasters to Cloud Optimized GeoTIFFs (the desktop app's Optimize workspace)."""
from qgis.core import (QgsProcessingParameterBoolean, QgsProcessingParameterEnum,
                       QgsProcessingParameterNumber)

from ..engine import cog
from .base import BLOCKSIZES, FOLDER_TYPES, LEVELS, EngineAlgorithm, advanced, integer_type

CODECS = [("AUTO", "Auto-route (a codec for each raster, by its data type)"),
          ("DEFLATE", "DEFLATE (lossless)"), ("ZSTD", "ZSTD (lossless, fast)"), ("LZW", "LZW (lossless)"),
          ("JPEG", "JPEG (lossy, 8-bit RGB / gray)"), ("WEBP", "WebP (lossy, 8-bit RGB / RGBA)"),
          ("LERC", "LERC (lossless / error-bounded, any data type)"),
          ("LERC_DEFLATE", "LERC + DEFLATE (elevation / scientific)"),
          ("LERC_ZSTD", "LERC + ZSTD (elevation / scientific, fast)")]
RESAMPLING = ["AUTO", "AVERAGE", "NEAREST", "BILINEAR", "CUBIC"]


class OptimizeToCog(EngineAlgorithm):
    CODEC = "CODEC"
    LEVEL = "LEVEL"
    QUALITY = "QUALITY"
    MAX_Z_ERROR = "MAX_Z_ERROR"
    BLOCKSIZE = "BLOCKSIZE"
    OVERVIEWS = "OVERVIEWS"
    RESAMPLING = "RESAMPLING"
    MASK_BLACK = "MASK_BLACK"

    default_suffix = "_COG"
    icon_file = "optimize.svg"

    def name(self):
        return "optimizecog"

    def displayName(self):  # noqa: N802 (QGIS name)
        return "Optimize (COG)"

    def tags(self):
        return ["cog", "cloud optimized geotiff", "geotiff", "tiles", "overviews", "pyramids", "web", "stream",
                "convert", "lerc", "dem", "elevation"]

    def shortHelpString(self):  # noqa: N802 (QGIS name)
        return ("Writes a Cloud Optimized GeoTIFF (COG) for each raster: a GeoTIFF with internal tiles, "
                "overviews and a byte layout that lets a reader fetch only the parts it needs, over "
                "HTTP range requests. COGs draw quickly at any zoom in QGIS and stream from cloud "
                "storage, and any software that reads GeoTIFF can open them.\n\n"
                "Inputs: raster layers stored as files, or a folder of rasters ({types}).\n\n"
                "Each output is written to a temporary file, compared with its source (size, bands, "
                "data type, coordinate system, geotransform, NoData), and only then saved under its "
                "name. Inputs are never overwritten, and a cancelled run keeps any earlier output.\n\n"
                "Auto-route picks the codec for each raster: JPEG for 8-bit RGB, ZSTD with the "
                "floating-point predictor for DEMs, DEFLATE for palette and 1-bit maps, ZSTD for the "
                "rest (including RGB + NIR).\n\n"
                "Rasters are converted one after the other with the GDAL of this QGIS.").format(types=FOLDER_TYPES)

    def initAlgorithm(self, config=None):  # noqa: N802 (QGIS name)
        self.add_input_parameters()
        self.addParameter(QgsProcessingParameterEnum(self.CODEC, "Codec", [t for _, t in CODECS], defaultValue=0))
        self.addParameter(QgsProcessingParameterEnum(self.LEVEL, "Compression level (DEFLATE, ZSTD)",
                                                     [t for _, t in LEVELS], defaultValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.QUALITY, "Quality (JPEG, WebP)", integer_type(),
                                                       80, minValue=1, maxValue=100))
        self.addParameter(QgsProcessingParameterNumber(
            self.MAX_Z_ERROR, "LERC max error per pixel (0 = lossless)",
            QgsProcessingParameterNumber.Double, 0.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterEnum(self.BLOCKSIZE, "Tile size (px)",
                                                     [str(b) for b in BLOCKSIZES], defaultValue=1))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERVIEWS, "Build overviews", True))
        self.addParameter(QgsProcessingParameterEnum(self.RESAMPLING, "Overview resampling", RESAMPLING,
                                                     defaultValue=0))
        self.addParameter(advanced(QgsProcessingParameterBoolean(
            self.MASK_BLACK, "Make black (0,0,0) borders transparent (8-bit RGB)", False)))
        self.add_output_parameters()

    def processAlgorithm(self, parameters, context, feedback):  # noqa: N802 (QGIS name)
        not_files, cfg = self.common_cfg(parameters, context)
        codec = CODECS[self.parameterAsEnum(parameters, self.CODEC, context)][0]
        cfg.update(
            mode="cog",
            auto_route=codec == "AUTO",
            compression="DEFLATE" if codec == "AUTO" else codec,
            effort=LEVELS[self.parameterAsEnum(parameters, self.LEVEL, context)][0],
            jpeg_quality=self.parameterAsInt(parameters, self.QUALITY, context),
            max_z_error=self.parameterAsDouble(parameters, self.MAX_Z_ERROR, context),
            blocksize=BLOCKSIZES[self.parameterAsEnum(parameters, self.BLOCKSIZE, context)],
            overviews=self.parameterAsBool(parameters, self.OVERVIEWS, context),
            resampling=RESAMPLING[self.parameterAsEnum(parameters, self.RESAMPLING, context)],
            mask_black=self.parameterAsBool(parameters, self.MASK_BLACK, context),
        )
        return self.run_engine(cog.COGConverter().run, cfg, parameters, context, feedback, not_files)
