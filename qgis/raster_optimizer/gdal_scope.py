"""Run the engine inside QGIS without changing QGIS's own GDAL settings.

The engine was written for its own process: it switches GDAL exceptions on, sizes GDAL's block
cache to the free memory and sets options such as GDAL_NUM_THREADS, GDAL_TIFF_OVR_BLOCKSIZE and
INTERLEAVE_OVERVIEW for the whole process. Inside QGIS those would change how QGIS itself reads
and writes rasters. So, for the length of one run:

* the engine modules get a stand-in for ``gdal`` that turns every option the engine sets into a
  thread-local option (``SetThreadLocalConfigOption``), remembers the earlier value and puts it
  back afterwards, ignores ``SetCacheMax`` (QGIS keeps its cache size) and ignores
  ``UseExceptions`` / ``DontUseExceptions``;
* exceptions are switched on for gdal, ogr and osr and the previous mode is restored when the run
  ends (with ``ExceptionMgr`` where GDAL's Python bindings have it, else by hand);
* files are converted one after the other in the calling thread (``files_at_once = 1``), so the
  thread-local options reach every GDAL call of the run.

One run at a time: the stand-in replaces the engine modules' ``gdal`` reference, so a lock keeps
two runs from overlapping."""
import threading
from contextlib import contextmanager

from osgeo import gdal, ogr, osr

from .engine import cog, cog_clip, cog_helpers, cog_plan, compress, verify

ENGINE_MODULES = (cog, cog_clip, cog_helpers, cog_plan, compress, verify)
_RUN_LOCK = threading.Lock()


class ScopedGdal:
    """``osgeo.gdal`` for the engine: global settings become thread-local and are undone later."""

    def __init__(self, real):
        self._gdal = real
        self._saved = {}

    def __getattr__(self, name):
        return getattr(self._gdal, name)

    def _remember(self, key):
        if key not in self._saved:
            self._saved[key] = self._gdal.GetThreadLocalConfigOption(key, None)

    def SetConfigOption(self, key, value):  # noqa: N802 (GDAL name)
        self._remember(key)
        self._gdal.SetThreadLocalConfigOption(key, value)

    def SetThreadLocalConfigOption(self, key, value):  # noqa: N802 (GDAL name)
        self._remember(key)
        self._gdal.SetThreadLocalConfigOption(key, value)

    def SetCacheMax(self, nbytes):  # noqa: N802 (GDAL name)
        """QGIS keeps its own block cache size."""

    def UseExceptions(self):  # noqa: N802 (GDAL name)
        """Exceptions are switched on by ExceptionMgr for the run, and restored after it."""

    def DontUseExceptions(self):  # noqa: N802 (GDAL name)
        """See UseExceptions."""

    def restore(self):
        for key, value in self._saved.items():
            self._gdal.SetThreadLocalConfigOption(key, value)
        self._saved.clear()


@contextmanager
def exceptions_on(module):
    """GDAL exceptions on for one module (gdal, ogr or osr), then back to the previous mode."""
    manager = getattr(module, "ExceptionMgr", None)
    if manager is not None:
        with manager(useExceptions=True):
            yield
        return
    was_on = module.GetUseExceptions()     # bindings without ExceptionMgr
    module.UseExceptions()
    try:
        yield
    finally:
        if not was_on:
            module.DontUseExceptions()


@contextmanager
def engine_gdal():
    """Give the engine modules the scoped ``gdal`` for one run, then put everything back."""
    with _RUN_LOCK:
        scoped = ScopedGdal(gdal)
        before = [m.gdal for m in ENGINE_MODULES]
        try:
            with exceptions_on(gdal), exceptions_on(ogr), exceptions_on(osr):
                for m in ENGINE_MODULES:
                    m.gdal = scoped
                yield scoped
        finally:
            for m, g in zip(ENGINE_MODULES, before):
                m.gdal = g
            scoped.restore()
