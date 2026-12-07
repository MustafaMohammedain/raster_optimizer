"""Compress (GeoTIFF): rasters to compressed GeoTIFFs (the desktop app's Compress workspace)."""
from qgis.core import (QgsProcessingParameterBoolean, QgsProcessingParameterEnum,
                       QgsProcessingParameterNumber)

from ..engine import compress
from .base import BLOCKSIZES, FOLDER_TYPES, EngineAlgorithm, advanced, integer_type

CODECS = [("AUTO", "Auto-route (a codec for each raster, by its data type)"),
          ("DEFLATE", "DEFLATE (lossless)"), ("ZSTD", "ZSTD (lossless, fast)"), ("LZW", "LZW (lossless)"),
          ("JPEG", "JPEG (lossy, 8-bit RGB / gray)"), ("WEBP", "WebP (lossy, 8-bit RGB / RGBA)"),
          ("LERC", "LERC (lossless / error-bounded, any data type)"),
          ("LERC_DEFLATE", "LERC + DEFLATE (elevation / scientific)"),
          ("LERC_ZSTD", "LERC + ZSTD (elevation / scientific, fast)")]
PREDICTORS = [("auto", "Auto (by data type)"), ("1", "None (1)"), ("2", "Horizontal (2)"),
              ("3", "Floating point (3)")]
OVR_RESAMPLING = ["AUTO", "AVERAGE", "NEAREST", "BILINEAR", "CUBIC"]


class CompressGeoTiff(EngineAlgorithm):
    CODEC = "CODEC"
    ZLEVEL = "ZLEVEL"
    ZSTD_LEVEL = "ZSTD_LEVEL"
    QUALITY = "QUALITY"
    MAX_Z_ERROR = "MAX_Z_ERROR"
    PREDICTOR = "PREDICTOR"
    TILED = "TILED"
    BLOCKSIZE = "BLOCKSIZE"
    OVERVIEWS = "OVERVIEWS"
    OVR_RESAMPLING = "OVR_RESAMPLING"
    KEEP_SMALLER = "KEEP_SMALLER"

    default_suffix = "_compressed"
    icon_file = "compress.svg"

    def name(self):
        return "compressgeotiff"

    def displayName(self):  # noqa: N802 (QGIS name)
        return "Compress (GeoTIFF)"

    def tags(self):
        return ["geotiff", "compress", "compression", "deflate", "zstd", "lzw", "jpeg", "webp", "lerc",
                "predictor", "smaller", "dem", "elevation"]

    def shortHelpString(self):  # noqa: N802 (QGIS name)
        return ("Writes each raster as a smaller GeoTIFF, lossless (DEFLATE, ZSTD, LZW) or lossy "
                "(JPEG, WebP), with exact control over the DEFLATE level (1-9), the ZSTD level (1-22), "
                "JPEG / WebP quality and the TIFF predictor. Tiling and overviews are optional.\n\n"
                "Inputs: raster layers stored as files, or a folder of rasters ({types}). The output "
                "is always a GeoTIFF.\n\n"
                "Each output is written to a temporary file, compared with its source, and only then "
                "saved under its name. Inputs are never overwritten.\n\n"
                "With \"Keep the original when the output is not smaller\", an output that would not "
                "save space is dropped.\n\n"
                "Rasters are compressed one after the other with the GDAL of this QGIS.").format(types=FOLDER_TYPES)

    def initAlgorithm(self, config=None):  # noqa: N802 (QGIS name)
        self.add_input_parameters()
        self.addParameter(QgsProcessingParameterEnum(self.CODEC, "Codec", [t for _, t in CODECS], defaultValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.ZLEVEL, "DEFLATE level (1-9)", integer_type(), 6,
                                                       minValue=1, maxValue=9))
        self.addParameter(QgsProcessingParameterNumber(self.ZSTD_LEVEL, "ZSTD level (1-22)", integer_type(), 9,
                                                       minValue=1, maxValue=22))
        self.addParameter(QgsProcessingParameterNumber(self.QUALITY, "Quality (JPEG, WebP)", integer_type(), 85,
                                                       minValue=1, maxValue=100))
        self.addParameter(QgsProcessingParameterNumber(
            self.MAX_Z_ERROR, "LERC max error per pixel (0 = lossless)",
            QgsProcessingParameterNumber.Double, 0.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterEnum(self.PREDICTOR, "Predictor (DEFLATE, ZSTD, LZW)",
                                                     [t for _, t in PREDICTORS], defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(self.TILED, "Tiled", True))
        self.addParameter(QgsProcessingParameterEnum(self.BLOCKSIZE, "Tile size (px)",
                                                     [str(b) for b in BLOCKSIZES], defaultValue=1))
        self.addParameter(QgsProcessingParameterBoolean(self.OVERVIEWS, "Build overviews", False))
        self.addParameter(QgsProcessingParameterEnum(self.OVR_RESAMPLING, "Overview resampling", OVR_RESAMPLING,
                                                     defaultValue=0))
        self.addParameter(advanced(QgsProcessingParameterBoolean(
            self.KEEP_SMALLER, "Keep the original when the output is not smaller", False)))
        self.add_output_parameters()

    def processAlgorithm(self, parameters, context, feedback):  # noqa: N802 (QGIS name)
        not_files, cfg = self.common_cfg(parameters, context)
        codec = CODECS[self.parameterAsEnum(parameters, self.CODEC, context)][0]
        cfg.update(
            mode="compress",
            auto_route=codec == "AUTO",
            compression="DEFLATE" if codec == "AUTO" else codec,
            zlevel=self.parameterAsInt(parameters, self.ZLEVEL, context),
            zstd_level=self.parameterAsInt(parameters, self.ZSTD_LEVEL, context),
            jpeg_quality=self.parameterAsInt(parameters, self.QUALITY, context),
            max_z_error=self.parameterAsDouble(parameters, self.MAX_Z_ERROR, context),
            predictor=PREDICTORS[self.parameterAsEnum(parameters, self.PREDICTOR, context)][0],
            tiled=self.parameterAsBool(parameters, self.TILED, context),
            blocksize=BLOCKSIZES[self.parameterAsEnum(parameters, self.BLOCKSIZE, context)],
            overviews=self.parameterAsBool(parameters, self.OVERVIEWS, context),
            ovr_resampling=OVR_RESAMPLING[self.parameterAsEnum(parameters, self.OVR_RESAMPLING, context)],
            keep_smaller=self.parameterAsBool(parameters, self.KEEP_SMALLER, context),
        )
        return self.run_engine(compress.RasterCompressor().run, cfg, parameters, context, feedback, not_files)
