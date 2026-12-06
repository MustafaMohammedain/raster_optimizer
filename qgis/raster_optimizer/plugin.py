"""Registers the Processing provider and adds the two tools to the QGIS interface:
- a Raster Optimizer button in the Plugins toolbar, whose menu lists both tools;
- Raster > Raster Optimizer in the menu bar.

Both open the same dialog as a double-click in the Processing Toolbox, so batch mode, the model
designer and Python keep working as for any Processing tool."""
import os

from qgis.core import QgsApplication
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QMenu, QToolButton

try:                                        # Qt 6 (QGIS 4): QAction is in QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:                         # Qt 5 (QGIS 3): QAction is in QtWidgets
    from qgis.PyQt.QtWidgets import QAction

from .provider import RasterOptimizerProvider

HERE = os.path.dirname(__file__)
MENU = "Raster Optimizer"           # the sub-menu under Raster

# (algorithm name, label, icon, tooltip), in the order they appear in the toolbar menu and Raster menu
TOOLS = [
    ("optimizecog", "Optimize (COG)", "optimize.svg",
     "Write Cloud Optimized GeoTIFFs: tiled, with overviews, for fast display and web streaming"),
    ("compressgeotiff", "Compress (GeoTIFF)", "compress.svg",
     "Write smaller GeoTIFFs, lossless or lossy, with exact codec levels"),
]


def tool_icon(file_name):
    return QIcon(os.path.join(HERE, "icons", file_name))


class RasterOptimizerPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.provider = None
        self.actions = []
        self.toolbar_action = None
        self.menu = None

    def initProcessing(self):  # noqa: N802 (QGIS name)
        if self.provider is None:
            self.provider = RasterOptimizerProvider()
            QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):  # noqa: N802 (QGIS name)
        self.initProcessing()
        window = self.iface.mainWindow()
        for alg_name, label, icon, tip in TOOLS:
            action = QAction(tool_icon(icon), label, window)
            action.setToolTip(tip)
            action.setStatusTip(tip)
            action.triggered.connect(lambda _checked=False, name=alg_name: self.open_tool(name))
            self.iface.addPluginToRasterMenu(MENU, action)
            self.actions.append(action)

        # One button in the Plugins toolbar; a click opens a menu with both tools.
        self.menu = QMenu(MENU, window)
        self.menu.addActions(self.actions)
        button = QToolButton(window)
        button.setIcon(QIcon(os.path.join(HERE, "icon.png")))
        button.setToolTip("Raster Optimizer")
        button.setMenu(self.menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)  # scoped: PyQt5 5.15 and PyQt6
        self.toolbar_action = self.iface.addToolBarWidget(button)

    def unload(self):
        for action in self.actions:
            self.iface.removePluginRasterMenu(MENU, action)
        if self.toolbar_action is not None:
            self.iface.removeToolBarIcon(self.toolbar_action)
            self.toolbar_action.deleteLater()
        for action in self.actions:
            action.deleteLater()
        if self.menu is not None:
            self.menu.deleteLater()
        self.actions, self.toolbar_action, self.menu = [], None, None
        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

    def open_tool(self, alg_name):
        """Opens the tool's dialog, as a double-click in the Processing Toolbox does."""
        import processing  # QGIS's Processing plugin, loaded by the time a user clicks

        processing.execAlgorithmDialog("{}:{}".format(self.provider.id(), alg_name))
