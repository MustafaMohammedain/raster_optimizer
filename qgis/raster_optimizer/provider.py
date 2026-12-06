"""The Processing provider: "Raster Optimizer" in the Processing Toolbox."""
import configparser
import os

from qgis.core import QgsProcessingProvider
from qgis.PyQt.QtGui import QIcon

from .algorithms.compress_geotiff import CompressGeoTiff
from .algorithms.optimize_cog import OptimizeToCog

HERE = os.path.dirname(__file__)


def plugin_version():
    cp = configparser.ConfigParser()
    cp.read(os.path.join(HERE, "metadata.txt"), encoding="utf-8")
    return cp.get("general", "version", fallback="")


class RasterOptimizerProvider(QgsProcessingProvider):
    def id(self):
        return "rasteroptimizer"

    def name(self):
        return "Raster Optimizer"

    def longName(self):  # noqa: N802 (QGIS name)
        return "Raster Optimizer {}".format(plugin_version()).strip()

    def icon(self):
        return QIcon(os.path.join(HERE, "icon.png"))

    def versionInfo(self):  # noqa: N802 (QGIS name)
        return plugin_version()

    def loadAlgorithms(self):  # noqa: N802 (QGIS name)
        self.addAlgorithm(OptimizeToCog())
        self.addAlgorithm(CompressGeoTiff())
