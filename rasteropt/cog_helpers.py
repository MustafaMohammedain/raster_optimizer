# -*- coding: utf-8 -*-
"""Small helpers of the COG engine: capability checks, temp files, progress, formatting. Part of COGConverter (see cog.py).

Runs inside the GDAL engine subprocess; ``gdal`` is injected by ``rasteropt.worker``."""
import os
import time

gdal = None             # injected by rasteropt.worker inside the engine subprocess


class HelperMixin:

    @staticmethod
    def _zstd_available():
        """True if the GDAL build supports ZSTD compression for GTiff/COG."""
        drv = gdal.GetDriverByName('GTiff')
        if drv is None:
            return False
        opt_list = drv.GetMetadataItem('DMD_CREATIONOPTIONLIST') or ''
        return 'ZSTD' in opt_list

    @staticmethod
    def _cog_option_supported(name):
        """True if the COG driver lists `name` as a creation option."""
        drv = gdal.GetDriverByName('COG')
        opt_list = (drv.GetMetadataItem('DMD_CREATIONOPTIONLIST') or '') if drv else ''
        return "name='{}'".format(name) in opt_list

    @staticmethod
    def _auto_levels(width, height, blocksize):
        """
        Full-pyramid overview levels: halve until the largest dimension of
        the smallest overview fits within one tile.
        Example: 78209x109348 @512 -> [2, 4, 8, 16, 32, 64, 128, 256]
        """
        levels = []
        factor = 2
        while max(width, height) // factor > blocksize:
            levels.append(factor)
            factor *= 2
        return levels or [2]

    @staticmethod
    def _remove_tmp_output(tmp_out):
        """Remove a temporary COG and the staging files GDAL writes next to it."""
        for side in ('', '.ovr.tmp', '.msk.ovr.tmp', '.aux.xml', '.msk', '.ovr'):
            p = tmp_out + side
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    @staticmethod
    def _remove_all(paths, feedback):
        for p in paths:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError as exc:
                    if feedback is not None:
                        feedback.pushInfo('  Note: could not remove {}: {}'.format(
                            os.path.basename(p), exc))

    @staticmethod
    def _stage(feedback, text):
        set_stage = getattr(feedback, 'setStage', None)
        if set_stage:
            set_stage(text)

    def _write_progress(self, output_path, feedback):
        """
        Progress callback for the COG write that also reports the stage.
        GDAL gives one percentage for the whole write; the stage is read from
        the temporary files its COG driver leaves next to the output:
          <out>.msk.ovr.tmp  -> transparency-mask overviews (RGBA input)
          <out>.ovr.tmp      -> image overviews
          <out> (rewritten)  -> final COG: full-resolution tiles + overviews
        """
        t_start = time.time()
        msk, ovr = output_path + '.msk.ovr.tmp', output_path + '.ovr.tmp'
        last = [0.0]

        def written():
            try:
                return os.path.getmtime(output_path) >= t_start - 1
            except OSError:
                return False

        def cb(complete, message, data):
            now = time.time()
            if now - last[0] > 0.4:
                last[0] = now
                self._stage(feedback,
                            'Writing COG' if written() else
                            'Building overviews' if os.path.exists(ovr) else
                            'Building mask overviews' if os.path.exists(msk) else
                            'Preparing COG write')
            return self._progress_cb(complete, message, feedback)
        return cb

    @staticmethod
    def _progress_cb(complete, message, feedback):
        """
        GDAL progress -> GUI progress bar.
        Returns 0 (abort the GDAL operation) when the user has cancelled.
        """
        if feedback is not None:
            feedback.setProgress(int(complete * 100))
            if feedback.isCanceled():
                return 0
        return 1

    @staticmethod
    def _file_mb(path):
        try:
            return os.path.getsize(path) / (1024.0 * 1024.0)
        except OSError:
            return 0.0

    @staticmethod
    def _fmt_time(secs):
        if secs >= 3600:
            return '{}h {}m {:.0f}s'.format(
                int(secs // 3600), int((secs % 3600) // 60), secs % 60)
        if secs >= 60:
            return '{}m {:.1f}s'.format(int(secs // 60), secs % 60)
        return '{:.2f}s'.format(secs)

    @staticmethod
    def _dtype_name(code):
        return {
            0: 'Unknown',   1: 'Byte/uint8',  2: 'UInt16',
            3: 'Int16',     4: 'UInt32',       5: 'Int32',
            6: 'Float32',   7: 'Float64',      8: 'CInt16',
            9: 'CInt32',   10: 'CFloat32',    11: 'CFloat64',
            12: 'UInt64',  13: 'Int64',       14: 'Int8',
        }.get(code, 'Unknown')
