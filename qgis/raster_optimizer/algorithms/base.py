"""What the two algorithms share: the inputs (raster layers and/or a folder), the output folder,
running the engine, and the outputs (the written files, loaded into the project if asked)."""
import os

from qgis.core import (Qgis, QgsProcessing, QgsProcessingAlgorithm, QgsProcessingContext,
                       QgsProcessingException, QgsProcessingOutputMultipleLayers,
                       QgsProcessingOutputNumber, QgsProcessingParameterBoolean,
                       QgsProcessingParameterEnum, QgsProcessingParameterFile,
                       QgsProcessingParameterFolderDestination, QgsProcessingParameterMultipleLayers,
                       QgsProcessingParameterNumber, QgsProcessingParameterString,
                       QgsProviderRegistry)
from qgis.PyQt.QtGui import QIcon

from ..engine.common import DEFAULT_FILTER
from ..feedback import EngineFeedback
from ..gdal_scope import engine_gdal

HERE = os.path.dirname(os.path.dirname(__file__))

IF_EXISTS = [("overwrite", "Overwrite the existing file"), ("skip", "Skip the raster"),
             ("rename", "Save under a new name (_2)")]
LEVELS = [("fast", "Fast"), ("balanced", "Balanced"), ("max", "Smallest")]
BLOCKSIZES = [256, 512, 1024]
FOLDER_TYPES = ", ".join(p.lstrip("*") for p in DEFAULT_FILTER.split(";") if p)   # .tif, .tiff, ...


def raster_type():
    """The raster layer type, in QGIS 3.36+ spelling when it exists."""
    pst = getattr(Qgis, "ProcessingSourceType", None)
    return pst.Raster if pst is not None else QgsProcessing.SourceType.TypeRaster


def integer_type():
    pnt = getattr(Qgis, "ProcessingNumberParameterType", None)
    return pnt.Integer if pnt is not None else QgsProcessingParameterNumber.Type.Integer


def double_type():
    pnt = getattr(Qgis, "ProcessingNumberParameterType", None)
    return pnt.Double if pnt is not None else QgsProcessingParameterNumber.Type.Double


def folder_behavior():
    pfb = getattr(Qgis, "ProcessingFileParameterBehavior", None)
    return pfb.Folder if pfb is not None else QgsProcessingParameterFile.Behavior.Folder


def advanced(param):
    flag = getattr(Qgis, "ProcessingParameterFlag", None)
    param.setFlags(param.flags() | (flag.Advanced if flag is not None else param.FlagAdvanced))
    return param


def layer_file(layer):
    """The file behind a raster layer, or None when it is not a local GDAL file."""
    if layer is None or layer.providerType() != "gdal":
        return None
    path = QgsProviderRegistry.instance().decodeUri("gdal", layer.source()).get("path") or ""
    return path if os.path.isfile(path) else None


class EngineAlgorithm(QgsProcessingAlgorithm):
    """Base for the algorithms that run a batch through the shared engine."""

    INPUT = "INPUT"
    INPUT_FOLDER = "INPUT_FOLDER"
    RECURSIVE = "RECURSIVE"
    SUFFIX = "SUFFIX"
    IF_EXISTS = "IF_EXISTS"
    OUTPUT = "OUTPUT"
    LOAD = "LOAD"
    OUTPUT_FILES = "OUTPUT_FILES"
    DONE = "DONE"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"

    default_suffix = ""
    icon_file = ""                  # a file in icons/, set by each tool (else the plugin icon)

    def createInstance(self):  # noqa: N802 (QGIS name)
        return type(self)()

    def group(self):
        return ""

    def groupId(self):  # noqa: N802 (QGIS name)
        return ""

    def icon(self):
        if self.icon_file:
            return QIcon(os.path.join(HERE, "icons", self.icon_file))
        return QIcon(os.path.join(HERE, "icon.png"))

    # ── parameters shared by both tools ───────────────────────────────────────
    def add_input_parameters(self):
        self.addParameter(QgsProcessingParameterMultipleLayers(
            self.INPUT, "Raster layers (files on disk)", layerType=raster_type(), optional=True))
        self.addParameter(QgsProcessingParameterFile(
            self.INPUT_FOLDER, "Or a folder of rasters ({})".format(FOLDER_TYPES),
            behavior=folder_behavior(), optional=True))
        self.addParameter(QgsProcessingParameterBoolean(self.RECURSIVE, "Include subfolders", False))

    def add_output_parameters(self):
        self.addParameter(QgsProcessingParameterString(self.SUFFIX, "Suffix added to each output name",
                                                       self.default_suffix))
        self.addParameter(QgsProcessingParameterEnum(self.IF_EXISTS, "When an output file already exists",
                                                     [t for _, t in IF_EXISTS], defaultValue=2))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUTPUT, "Output folder"))
        self.addParameter(QgsProcessingParameterBoolean(self.LOAD, "Open the outputs in the project", True))
        self.addOutput(QgsProcessingOutputMultipleLayers(self.OUTPUT_FILES, "Written rasters"))
        self.addOutput(QgsProcessingOutputNumber(self.DONE, "Rasters written"))
        self.addOutput(QgsProcessingOutputNumber(self.FAILED, "Rasters that failed"))
        self.addOutput(QgsProcessingOutputNumber(self.SKIPPED, "Rasters skipped"))

    def common_cfg(self, parameters, context):
        layers = self.parameterAsLayerList(parameters, self.INPUT, context) or []
        files, not_files = [], []
        for lyr in layers:
            path = layer_file(lyr)
            (files.append(path) if path else not_files.append(lyr.name()))
        folder = self.parameterAsFile(parameters, self.INPUT_FOLDER, context) or ""
        if not files and not folder:
            raise QgsProcessingException(
                "Choose raster layers stored as files, or a folder of rasters."
                + (" These layers are not local raster files: {}.".format(", ".join(not_files)) if not_files else ""))
        out = self.parameterAsString(parameters, self.OUTPUT, context)
        if not out:
            raise QgsProcessingException("Choose an output folder.")
        os.makedirs(out, exist_ok=True)
        return not_files, dict(
            input_files=files,
            input_folders=[folder] if folder else [],
            folder_filter=DEFAULT_FILTER,   # the same file types as the desktop app's folder scan
            recursive=self.parameterAsBool(parameters, self.RECURSIVE, context),
            output_folder=out,
            same_folder=False,
            output_suffix=self.parameterAsString(parameters, self.SUFFIX, context),
            if_exists=IF_EXISTS[self.parameterAsEnum(parameters, self.IF_EXISTS, context)][0],
            files_at_once="1",          # one file at a time, in this thread (see gdal_scope)
            cache_mb=0,
        )

    # ── running the engine ────────────────────────────────────────────────────
    def run_engine(self, run, cfg, parameters, context, feedback, not_files):
        for name in not_files:
            feedback.reportError("Left out (not a local raster file): {}".format(name), False)
        efb = EngineFeedback(feedback)
        with engine_gdal():
            try:
                run(cfg, efb)
            except Exception as exc:        # the engine's own errors explain themselves
                raise QgsProcessingException(str(exc))
        rows = [r for r in efb.results if isinstance(r, dict)]
        written = [r["output"] for r in rows if r.get("status") == "OK" and r.get("output")]
        skipped = sum(1 for r in rows if str(r.get("status", "")).startswith("SKIPPED"))
        failed = sum(1 for r in rows if r.get("status") not in ("OK", "SKIPPED", "SKIPPED_LARGER"))
        if self.parameterAsBool(parameters, self.LOAD, context):
            for path in written:
                context.addLayerToLoadOnCompletion(path, QgsProcessingContext.LayerDetails(
                    os.path.splitext(os.path.basename(path))[0], context.project(), self.OUTPUT_FILES))
        feedback.pushInfo("{} written, {} skipped, {} failed.".format(len(written), skipped, failed))
        return {self.OUTPUT: cfg["output_folder"], self.OUTPUT_FILES: written,
                self.DONE: len(written), self.FAILED: failed, self.SKIPPED: skipped}
