# -*- coding: utf-8 -*-
"""Output planning, parallel planning and system resources for the COG engine. Part of COGConverter (see cog.py).

Runs inside the GDAL engine subprocess; ``gdal`` is injected by ``rasteropt.worker``."""
import logging
import os
import sys

from .cog_base import PARALLEL_MAX_RAW_MB
from .common import drive_kind, path_key, real_path_key, same_existing_file

# Debug only: nothing is shown unless the host sets up logging.
_log = logging.getLogger(__name__)

gdal = None             # injected by rasteropt.worker inside the engine subprocess


class PlanMixin:

    # ══════════════════════════════════════════════════════════════════════════
    # Output names
    # ══════════════════════════════════════════════════════════════════════════
    def _plan_outputs(self, paths, output_folder, suffix, if_exists, blocksize, feedback, protected_paths=None):
        """
        Returns (out_paths, skipped_indexes).
        if_exists: 'overwrite' | 'skip' | 'rename' (name_2.tif, name_3.tif, ...).
        Two inputs with the same name never share an output, and an output
        never lands on ANOTHER input of the batch: the later one gets _2,
        _3, ... in every mode.  'skip' only keeps an output that opens and
        has its overviews - an unfinished file from a force-stop is
        converted again.
        """
        src_norms = [os.path.normpath(p) for p in paths]
        src_keys = [path_key(p) for p in src_norms]
        src_reals = [real_path_key(p) for p in src_norms]

        prot_norms = [os.path.normpath(p) for p in (protected_paths or ())]
        prot_keys = {path_key(p) for p in prot_norms}
        prot_reals = {real_path_key(p) for p in prot_norms}

        out_paths, skipped, taken_keys, taken_reals = [], [], set(), set()
        for idx, src_norm in enumerate(src_norms):
            src_key = src_keys[idx]
            src_real = src_reals[idx]

            def _matches_self(cand):
                return (
                    path_key(cand) == src_key
                    or real_path_key(cand) == src_real
                    or same_existing_file(src_norm, cand)
                )

            def _matches_other_input(cand):
                ck = path_key(cand)
                cr = real_path_key(cand)
                for j, other_norm in enumerate(src_norms):
                    if j == idx:
                        continue
                    if ck == src_keys[j] or cr == src_reals[j] or same_existing_file(other_norm, cand):
                        return True
                return False

            def _matches_protected(cand):
                if not prot_norms:
                    return False
                if path_key(cand) in prot_keys or real_path_key(cand) in prot_reals:
                    return True
                return any(same_existing_file(pp, cand) for pp in prot_norms)

            stem = os.path.splitext(os.path.basename(src_norm))[0]
            target_dir = (os.path.dirname(os.path.abspath(src_norm))
                          if getattr(self, '_same_folder', False) else output_folder)
            base = os.path.join(target_dir, stem + suffix)
            out, n = base + '.tif', 1
            while (
                path_key(out) in taken_keys
                or real_path_key(out) in taken_reals
                or _matches_other_input(out)
                or (if_exists != 'skip' and _matches_protected(out))
                or (if_exists == 'rename' and os.path.exists(out) and not _matches_self(out))
            ):
                n += 1
                out = '{}_{}.tif'.format(base, n)
            taken_keys.add(path_key(out))
            taken_reals.add(real_path_key(out))
            out_paths.append(out)
            if _matches_self(out):
                continue        # reported as an error by _process_one
            if if_exists == 'skip' and os.path.exists(out):
                if _matches_protected(out) or self._output_complete(out, blocksize):
                    skipped.append(idx)
                    feedback.pushInfo('  Skip    : {}  (exists: {})'.format(stem, os.path.basename(out)))
                else:
                    feedback.pushInfo('  Redo    : {}  (existing {} is unreadable or unfinished)'.format(
                        stem, os.path.basename(out)))
        return out_paths, skipped

    @staticmethod
    def _output_complete(path, blocksize):
        """True if an existing output opens and has its overview pyramid."""
        try:
            ds = gdal.Open(path, gdal.GA_ReadOnly)
            if ds is None or not ds.RasterCount:
                return False
            b = ds.GetRasterBand(1)
            ok = b.GetOverviewCount() > 0 or max(ds.RasterXSize, ds.RasterYSize) <= blocksize
            ds = None
            return ok
        except Exception:
            return False

    @staticmethod
    def _raw_sizes(paths, indexes):
        """{index: uncompressed MB} for the rasters GDAL can open."""
        raw = {}
        for i in indexes:
            try:
                ds = gdal.Open(paths[i], gdal.GA_ReadOnly)
                if ds is None:
                    continue
                bps = max(1, gdal.GetDataTypeSize(ds.GetRasterBand(1).DataType) // 8)
                raw[i] = ds.RasterXSize * ds.RasterYSize * ds.RasterCount * bps / 1048576.0
                ds = None
            except Exception as exc:
                _log.debug('raw size not read for %s: %s', paths[i], exc)
        return raw

    # ══════════════════════════════════════════════════════════════════════════
    # Parallel planning
    # ══════════════════════════════════════════════════════════════════════════
    def _plan_parallel(self, paths, todo, raw, setting, cpu_count, avail_mb):
        """
        Returns (workers, small_indexes) among the `todo` indexes; `raw` is
        {index: uncompressed MB}.  Only rasters up to PARALLEL_MAX_RAW_MB
        uncompressed run together: a big raster already keeps every core busy
        (two 12k x 12k orthos together were ~30% SLOWER than one after the other),
        while small ones leave cores idle (16 x 3000^2 tiles: ~1.4-1.7x faster).
        Capped by CPU (one worker per 4 logical CPUs) and RAM (~2 GB each).
        Disabled on GDAL builds without OVERVIEW_COMPRESS (their overview path
        uses process-wide config options).
        """
        if setting in ('1', 1) or len(todo) < 2 or sys.maxsize <= 2 ** 32:
            return 1, []
        if not self._cog_option_supported('OVERVIEW_COMPRESS'):
            return 1, []
        small = [i for i in todo if i in raw and raw[i] <= PARALLEL_MAX_RAW_MB]
        if len(small) < 2:
            return 1, []
        cap_cpu = max(1, (cpu_count or 4) // 4)     # 4 thr -> 1, 16 -> 4, 32 -> 8, 64+ -> 16
        cap_ram = max(1, int((avail_mb or 4096) // 2048))
        if setting == 'auto':
            want = min(16, cap_cpu)
            # Hard disks / network shares: several files at once makes the
            # drive seek between them - slower, so stay one-at-a-time.
            slow = self._slow_drives([paths[i] for i in small] + [self._out_dir])
            if slow:
                self._plan_note = 'one at a time ({} on {})'.format(
                    'hard disk' if 'hdd' in slow.values() else 'network drive',
                    ', '.join(sorted(slow)))
                return 1, []
        else:
            try:
                want = max(1, min(16, int(setting)))
            except ValueError:
                want = 1
        workers = min(want, cap_cpu, cap_ram, len(small))
        return (workers, small) if workers > 1 else (1, [])

    @staticmethod
    def _slow_drives(paths):
        """{drive: 'hdd' | 'network'} for drives that suffer from parallel I/O
        (Windows seek-penalty query, no admin rights, no PowerShell)."""
        out, seen = {}, set()
        for pth in paths:
            drive = os.path.splitdrive(os.path.abspath(pth))[0]
            if not drive or drive in seen:
                continue
            seen.add(drive)
            kind = drive_kind(pth)
            if kind in ('hdd', 'network'):
                out[drive] = kind
        return out

    # ══════════════════════════════════════════════════════════════════════════
    # System resource detection
    # ══════════════════════════════════════════════════════════════════════════
    @staticmethod
    def _detect_system_resources():
        """
        Return (cpu_count, total_ram_mb, available_ram_mb).
        RAM values are None if all detection methods fail.

        Detection chain:  psutil -> Windows API -> POSIX sysconf
        """
        cpu_count = os.cpu_count() or 4
        try:
            # GDAL's own count is what ALL_CPUS really uses (on Windows PCs
            # with more than 64 threads it may see only one processor group).
            cpu_count = min(cpu_count, gdal.GetNumCPUs()) or cpu_count
        except Exception as exc:
            _log.debug('gdal.GetNumCPUs() unavailable: %s', exc)

        # 1 - psutil
        try:
            import psutil
            vm = psutil.virtual_memory()
            return (cpu_count,
                    int(vm.total / (1024 * 1024)),
                    int(vm.available / (1024 * 1024)))
        except Exception as exc:
            _log.debug('psutil RAM probe failed: %s', exc)

        # 2 - Windows API
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ('dwLength',                ctypes.c_ulong),
                    ('dwMemoryLoad',            ctypes.c_ulong),
                    ('ullTotalPhys',            ctypes.c_ulonglong),
                    ('ullAvailPhys',            ctypes.c_ulonglong),
                    ('ullTotalPageFile',        ctypes.c_ulonglong),
                    ('ullAvailPageFile',        ctypes.c_ulonglong),
                    ('ullTotalVirtual',         ctypes.c_ulonglong),
                    ('ullAvailVirtual',         ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return (cpu_count,
                        int(stat.ullTotalPhys / (1024 * 1024)),
                        int(stat.ullAvailPhys / (1024 * 1024)))
        except Exception as exc:
            _log.debug('Windows RAM probe failed: %s', exc)

        # 3 - POSIX sysconf
        try:
            page  = os.sysconf('SC_PAGE_SIZE')
            total = os.sysconf('SC_PHYS_PAGES')
            avail = os.sysconf('SC_AVPHYS_PAGES')
            return (cpu_count,
                    int(page * total / (1024 * 1024)),
                    int(page * avail / (1024 * 1024)))
        except (ValueError, OSError, AttributeError):
            pass

        return cpu_count, None, None

    @staticmethod
    def _free_disk_mb(path):
        """Free disk space at path in MB, or None if undetectable."""
        try:
            import shutil
            return shutil.disk_usage(path).free / (1024.0 * 1024.0)
        except Exception:
            return None
