# -*- coding: utf-8 -*-
"""Cloud Optimized GeoTIFF (COG) engine - ported from COG Studio.

Runs inside the GDAL engine subprocess (``gdal`` is injected by
``rasteropt.worker``).  Features: auto overview pyramid with per-compression
routing and a post-write rescue, adaptive streaming GDAL cache for huge
rasters, parallel conversion of small rasters on SSDs, optional one-pass
warp for pixel-size resampling, vector clip masks and black-border masking.

Raster Optimizer additions: "same folder as input" output, WebP
compression, and size-savings telemetry in every result row.
"""
import logging
import os
import sys
import threading
import time

from . import verify
from .cog_base import (  # noqa: F401  (all re-exported: other modules read cog.<NAME>)
    COMPRESS_NAMES, LOSSY, LERC_NAMES, RESAMPLING_NAMES, WARP_RESAMPLING_NAMES, WARP_RESAMPLING_GDAL,
    DEFAULT_FILTER, DEFAULT_SUFFIX, PARALLEL_MAX_RAW_MB, STREAM_RAW_MB, STREAM_CACHE_MB, STREAM_TILE_ROWS,
    STREAM_SRC_ROWS, EFFORT_LEVELS, IF_EXISTS, COGError)
from .cog_clip import ClipMixin
from .cog_helpers import HelperMixin
from .cog_plan import PlanMixin
from .common import (BufferedFeedback as _BufferedFeedback, compute_savings,
                     file_size_bytes, fmt_bytes, gather_inputs, paths_refer_to_same_file, route_codec)
from .compress import replace_output, resolve_predictor

# Debug only: nothing is shown unless the host sets up logging.
_log = logging.getLogger(__name__)

gdal = None             # injected by rasteropt.worker inside the engine subprocess


# ══════════════════════════════════════════════════════════════════════════════
# Conversion engine (runs in the worker process; ported from COG_v09.py)
# ══════════════════════════════════════════════════════════════════════════════
class COGConverter(PlanMixin, ClipMixin, HelperMixin):
    """Batch COG conversion. Planning, clip/warp and small helpers live in the mixins
    (cog_plan.py, cog_clip.py, cog_helpers.py); run() and _process_one() are here."""

    FLOAT_TYPES = (6, 7)   # Float32, Float64
    BYTE_TYPE   = 1        # Byte / uint8

    def run(self, cfg, feedback):
        batch_start = time.time()

        input_files   = cfg.get('input_files') or []
        input_folders = [f for f in (cfg.get('input_folders') or []) if f]
        if cfg.get('input_folder'):                    # earlier versions: one folder
            input_folders.append(cfg['input_folder'])
        recursive     = bool(cfg.get('recursive'))
        folder_filter = cfg.get('folder_filter') or DEFAULT_FILTER
        compress      = cfg.get('compression', 'DEFLATE')
        auto_route    = bool(cfg.get('auto_route', False))
        blocksize     = int(cfg.get('blocksize', 512))
        build_ovr     = bool(cfg.get('overviews', True))
        resampling    = str(cfg.get('resampling') or 'AUTO').upper()
        if resampling not in RESAMPLING_NAMES:
            resampling = 'AUTO'
        multithread   = bool(cfg.get('multithread', True))
        cache_mb      = int(cfg.get('cache_mb', 0))
        jpeg_quality  = int(cfg.get('jpeg_quality', 75))
        try:
            max_z_error = max(0.0, float(cfg.get('max_z_error', 0) or 0))
        except (TypeError, ValueError):
            max_z_error = 0.0
        self._max_z_error = max_z_error
        effort        = cfg.get('effort') or 'balanced'
        if effort not in ('fast', 'balanced', 'max'):
            effort = 'balanced'
        level         = EFFORT_LEVELS.get(compress, {}).get(effort)
        self._auto_route = auto_route
        self._effort     = effort
        sparse_tiles  = bool(cfg.get('sparse_tiles', False))
        files_at_once = str(cfg.get('files_at_once') or 'auto')
        same_folder   = bool(cfg.get('same_folder'))
        output_folder = (cfg.get('output_folder') or '').strip()
        if output_folder:
            output_folder = os.path.normpath(output_folder)
        if not same_folder and not output_folder:
            raise COGError('Choose an output folder (or enable "Same folder as input").')
        self._same_folder = same_folder
        output_suffix = cfg.get('output_suffix')
        if output_suffix is None:
            output_suffix = DEFAULT_SUFFIX
        if_exists     = cfg.get('if_exists') or 'rename'
        if if_exists not in IF_EXISTS:
            if_exists = 'rename'
        mask_black    = bool(cfg.get('mask_black', False))
        bigtiff       = str(cfg.get('bigtiff') or 'IF_SAFER').upper()
        if bigtiff not in ('IF_SAFER', 'IF_NEEDED', 'YES', 'NO'):
            bigtiff = 'IF_SAFER'
        self._bigtiff = bigtiff
        resample = None
        if cfg.get('pixel_size_enabled'):
            try:
                ps = float(cfg.get('pixel_size'))
            except (TypeError, ValueError):
                ps = 0.0
            import math
            if not (math.isfinite(ps) and ps > 0):
                raise COGError('Resampling is enabled but no valid target pixel size is set.')
            pm = str(cfg.get('pixel_resampling') or 'AUTO').upper()
            if pm not in WARP_RESAMPLING_NAMES:
                pm = 'AUTO'
            resample = dict(pixel_size=ps, method=pm)
        clip = None
        if cfg.get('clip_enabled') and (cfg.get('clip_path') or '').strip():
            clip = dict(path=cfg['clip_path'].strip(),
                        layer=(cfg.get('clip_layer') or '').strip(),
                        where=(cfg.get('clip_where') or '').strip(),
                        crop=bool(cfg.get('clip_crop', True)),
                        mode=cfg.get('clip_mode') or 'auto',
                        nodata=str(cfg.get('clip_nodata') or '').strip(),
                        all_touched=bool(cfg.get('clip_all_touched', False)))

        # ── collect input paths (folder scans leave out earlier outputs) ──────
        own_outputs = []
        input_paths = gather_inputs(input_files, input_folders, folder_filter, recursive,
                                    exclude_suffix=output_suffix, excluded=own_outputs)
        if not input_paths:
            raise COGError(
                'No input rasters found. Add files or folders with matching rasters.')

        # ── GDAL capability checks ────────────────────────────────────────────
        if gdal.GetDriverByName('COG') is None:
            raise COGError(
                'GDAL COG driver not available. Requires GDAL 3.1+.')

        self._zstd_ok = self._zstd_available()
        if not auto_route and compress == 'ZSTD' and not self._zstd_ok:
            raise COGError(
                'ZSTD compression is not available in this GDAL build.\n'
                'GDAL: {}\n'
                'Use LZW or DEFLATE instead, or pick a GDAL build with ZSTD '
                'support.'.format(gdal.VersionInfo('RELEASE_NAME')))

        if not auto_route and compress == 'WEBP' and 'WEBP' not in (gdal.GetDriverByName('COG').GetMetadataItem(
                'DMD_CREATIONOPTIONLIST') or ''):
            raise COGError('WEBP compression is not available in this GDAL build ({}). '
                           'Use JPEG instead.'.format(gdal.VersionInfo('RELEASE_NAME')))

        if not auto_route and compress in LERC_NAMES and compress not in (
                gdal.GetDriverByName('COG').GetMetadataItem('DMD_CREATIONOPTIONLIST') or ''):
            raise COGError('{} compression is not available in this GDAL build ({}). '
                           'It needs GDAL built with liblerc (and libzstd for LERC_ZSTD). '
                           'Use DEFLATE or ZSTD instead.'.format(
                               compress, gdal.VersionInfo('RELEASE_NAME')))

        gdal.UseExceptions()

        # ── automatic resource tuning ─────────────────────────────────────────
        cpu_count, total_mb, avail_mb = self._detect_system_resources()
        self._avail_mb = avail_mb

        cache_auto = (cache_mb <= 0)
        is_32bit = sys.maxsize <= 2 ** 32
        if cache_auto:
            if avail_mb:
                # 25% of free RAM, 1-16 GB (more cache did not help in tests);
                # on low-RAM PCs at most 35% of what is free (1.5 GB -> 525 MB).
                cache_mb = int(min(16384, max(min(1024, avail_mb * 0.35),
                                              avail_mb * 0.25)))
            else:
                cache_mb = 1024   # detection failed - safe default
            if is_32bit:
                cache_mb = min(cache_mb, 512)   # ~2 GB address space
        if avail_mb is not None and avail_mb < 1024:
            feedback.pushInfo('  WARNING: only {} MB of RAM is free - close other applications '
                              'for faster, safer processing.'.format(avail_mb))

        gdal.SetCacheMax(cache_mb * 1024 * 1024)
        self._cache_mb, self._cache_auto = cache_mb, cache_auto

        # Multithreaded overview computation (GDAL 3.2+) and general GDAL ops.
        # NUM_THREADS in COG creation opts covers the CreateCopy compression;
        # GDAL_NUM_THREADS covers BuildOverviews and other internal passes.
        if multithread:
            gdal.SetConfigOption('GDAL_NUM_THREADS', 'ALL_CPUS')

        thread_val = 'ALL_CPUS' if multithread else '1'

        # NOTE: COMPRESS_OVERVIEW is NOT set globally.
        # A global SetConfigOption('COMPRESS_OVERVIEW', ...) overrides the
        # per-file creation option passed to CreateCopy, causing
        # "PHOTOMETRIC_OVERVIEW=YCBCR requires JPEG compression" for JPEG
        # sources.  It is set locally in _process_one and cleared after use.
        gdal.SetConfigOption('GDAL_TIFF_OVR_BLOCKSIZE', str(blocksize))
        gdal.SetConfigOption('INTERLEAVE_OVERVIEW',     'PIXEL')

        if output_folder and not same_folder:
            os.makedirs(output_folder, exist_ok=True)
        n_files = len(input_paths)

        # ── header ────────────────────────────────────────────────────────────
        w = 60
        feedback.pushInfo('=' * w)
        feedback.pushInfo('  RASTER OPTIMIZER  ·  COG  --  {} file(s)'.format(n_files))
        feedback.pushInfo('=' * w)
        feedback.pushInfo('  GDAL         : {}'.format(gdal.VersionInfo('RELEASE_NAME')))
        feedback.pushInfo('  Python       : {}'.format(sys.executable))
        feedback.pushInfo('  CPU threads  : {}'.format(cpu_count))
        feedback.pushInfo('  System RAM   : {}'.format(
            '{:.0f} MB total / {:.0f} MB available'.format(total_mb, avail_mb)
            if total_mb else 'detection unavailable'))
        feedback.pushInfo('  GDAL cache   : {} MB  ({})'.format(
            cache_mb, 'auto-tuned from available RAM' if cache_auto else 'manual'))
        feedback.pushInfo('  Output dir   : {}'.format(
            'same folder as each input' if same_folder else output_folder))
        feedback.pushInfo('  Suffix       : {}'.format(output_suffix))
        feedback.pushInfo('  If exists    : {}'.format(if_exists))
        comp_detail = (
            '  (quality {})'.format(jpeg_quality) if compress in LOSSY else
            '  (MAX_Z_ERROR={:g}{}{})'.format(
                max_z_error,
                '' if max_z_error > 0 else ' lossless',
                ', effort {}, level {}'.format(effort, level) if level else '')
            if compress in LERC_NAMES else
            '  (effort {}, level {})'.format(effort, level) if level else ''
        )
        feedback.pushInfo('  Compression  : {}{}'.format(compress, comp_detail))
        feedback.pushInfo('  Tile size    : {}'.format(blocksize))
        feedback.pushInfo('  BigTIFF      : {}'.format(bigtiff))
        feedback.pushInfo('  Overviews    : {}'.format(
            'Yes (full pyramid, auto levels)' if build_ovr else 'No'))
        feedback.pushInfo('  OVR strategy : {}'.format(
            'N/A' if not build_ovr else
            'IGNORE_EXISTING (COG writer builds overviews, compressed once)'
            if (compress in LOSSY or self._cog_option_supported('OVERVIEW_COMPRESS')) else
            'legacy GDAL: source .ovr + FORCE_USE_EXISTING (fallback IGNORE_EXISTING)'))
        feedback.pushInfo('  Resampling   : {}'.format(
            'AUTO (NEAREST for palette rasters, otherwise AVERAGE)'
            if resampling == 'AUTO' else resampling))
        feedback.pushInfo('  Sparse tiles : {}'.format('Yes' if sparse_tiles else 'No'))
        if mask_black:
            feedback.pushInfo('  Black border : (0,0,0) -> transparent (RGB Byte rasters without alpha)')
        feedback.pushInfo('  Threads      : {}'.format(thread_val))
        feedback.pushInfo('  Files at once: {}'.format(
            'auto (small files only)' if files_at_once == 'auto' else files_at_once))
        if input_folders:
            feedback.pushInfo('  Folders      : {}{}'.format(
                '; '.join(input_folders), '  (with subfolders)' if recursive else ''))
        if own_outputs:
            feedback.pushInfo("  Left out     : {} file(s) in the input folder(s) that are earlier outputs "
                              "(name ends with '{}'), e.g. {}".format(
                                  len(own_outputs), output_suffix, os.path.basename(own_outputs[0])))
        if resample:
            feedback.pushInfo('  Pixel size   : {:g}  (method: {})'.format(
                resample['pixel_size'],
                'AUTO (NEAREST for palette, AVERAGE downsample, BILINEAR upsample)'
                if resample['method'] == 'AUTO' else resample['method']))
        if clip:
            feedback.pushInfo('  Clip mask    : {}{}{}'.format(
                clip['path'],
                '  [layer {}]'.format(clip['layer']) if clip['layer'] else '',
                '  WHERE {}'.format(clip['where']) if clip['where'] else ''))
            feedback.pushInfo('  Clip options : crop={}  outside={}{}  all_touched={}'.format(
                'yes' if clip['crop'] else 'no', clip['mode'],
                ' ({})'.format(clip['nodata']) if clip['nodata'] else '',
                'yes' if clip['all_touched'] else 'no'))
        feedback.pushInfo('=' * w)
        feedback.pushInfo('')

        results = []
        self._tl = threading.local()          # per-thread temp warp/clip file
        log_lock = threading.Lock()
        args = (compress, blocksize, build_ovr, resampling, thread_val,
                jpeg_quality, sparse_tiles, output_folder, clip, level, mask_black, resample)

        # ── output names / existing outputs ───────────────────────────────────
        out_paths, skipped = self._plan_outputs(
            input_paths, output_folder, output_suffix, if_exists, blocksize, feedback,
            protected_paths=own_outputs)
        for idx in skipped:
            stem = os.path.splitext(os.path.basename(input_paths[idx]))[0]
            out_mb = self._file_mb(out_paths[idx])
            res = dict(index=idx, name=os.path.basename(input_paths[idx]), stem=stem,
                       mode='cog', status='SKIPPED', elapsed=0.0,
                       out_mb=out_mb, src_mb=self._file_mb(input_paths[idx]),
                       input=input_paths[idx], output=out_paths[idx],
                       **compute_savings(file_size_bytes(input_paths[idx]),
                                         file_size_bytes(out_paths[idx])))
            results.append(dict(name=stem, status='SKIPPED', elapsed=0.0, out_mb=out_mb))
            feedback.fileResult(res)
        if skipped:
            feedback.pushInfo('  Skipped      : {} file(s) already converted'.format(len(skipped)))
            feedback.pushInfo('')
        todo = [i for i in range(n_files) if i not in skipped]

        def one_file(idx, input_path, fb, announce):
            stem     = os.path.splitext(os.path.basename(input_path))[0]
            if announce:
                feedback.setFile(len(results), n_files, stem, idx)
            out_path = out_paths[idx]
            fb.pushInfo('-' * w)
            fb.pushInfo('  [{}/{}]  {}'.format(idx + 1, n_files, stem))
            fb.pushInfo('  In  : {}'.format(input_path))
            fb.pushInfo('  Out : {}'.format(out_path))
            t_file = time.time()
            status = 'OK'
            info = {}
            self._tl.clip_tmp = None
            try:
                file_args = args[:7] + (os.path.dirname(os.path.abspath(out_path)),) + args[8:]
                info = self._process_one(input_path, out_path, stem, fb, *file_args) or {}
            except Exception as exc:
                # Batch resilience: record the failure and continue.
                status = str(exc) or exc.__class__.__name__
                fb.pushInfo('  ERROR: {}'.format(status))
                fb.pushInfo('  Continuing with next file...')
            if self._tl.clip_tmp:
                self._remove_all([self._tl.clip_tmp], None)
                self._tl.clip_tmp = None
            elapsed = time.time() - t_file
            out_mb  = self._file_mb(out_path)
            if status == 'OK':
                fb.pushInfo('  DONE  {:.1f} MB  in  {}'.format(out_mb, self._fmt_time(elapsed)))
            fb.pushInfo('')
            src_bytes = file_size_bytes(input_path)
            res = dict(index=idx, name=os.path.basename(input_path), stem=stem,
                       mode='cog', status=status, elapsed=elapsed,
                       out_mb=out_mb, src_mb=self._file_mb(input_path),
                       input=input_path, output=out_path,
                       compression=info.get('compression'),
                       verified=bool(info.get('verified')) and status == 'OK',
                       **compute_savings(src_bytes, file_size_bytes(out_path)
                                         if status == 'OK' else src_bytes))
            with log_lock:
                if fb is not feedback:
                    fb.flush_to(feedback)
                results.append(dict(name=stem, status=status, elapsed=elapsed, out_mb=out_mb,
                                    src_b=res['original_bytes'], out_b=res['final_bytes']))
                feedback.fileResult(res)
            return res

        # ── how many files at once ────────────────────────────────────────────
        self._out_dir = output_folder or os.path.dirname(os.path.abspath(input_paths[0]))
        self._plan_note = None
        raw = self._raw_sizes(input_paths, todo)
        workers, small = self._plan_parallel(
            input_paths, todo, raw, files_at_once, cpu_count, avail_mb)
        if self._plan_note:
            feedback.pushInfo('  Parallel     : {}'.format(self._plan_note))
            feedback.pushInfo('')
        if workers > 1:
            feedback.pushInfo('  Parallel     : {} small file(s), {} at a time '
                              '(<= {} MB uncompressed each)'.format(
                                  len(small), workers, PARALLEL_MAX_RAW_MB))
            feedback.pushInfo('')
        self._workers = workers
        large = [i for i in todo if i not in small]

        # ── large files: one at a time, all threads each ──────────────────────
        for idx in large:
            if feedback.isCanceled():
                feedback.pushInfo('Cancelled by user after {}/{} files.'.format(
                    len(results), n_files))
                break
            one_file(idx, input_paths[idx], feedback, True)

        # ── small files: several at once ──────────────────────────────────────
        if small and not feedback.isCanceled():
            if workers <= 1:
                for idx in small:
                    if feedback.isCanceled():
                        feedback.pushInfo('Cancelled by user after {}/{} files.'.format(
                            len(results), n_files))
                        break
                    one_file(idx, input_paths[idx], feedback, True)
            else:
                import concurrent.futures as cf

                def task(idx):
                    if feedback.isCanceled():
                        return None
                    return one_file(idx, input_paths[idx], _BufferedFeedback(feedback), False)

                feedback.setFile(len(results), n_files,
                                 '{} files at once'.format(workers))
                self._stage(feedback, 'Converting {} small files in parallel'.format(workers))
                with cf.ThreadPoolExecutor(workers) as ex:
                    futs = [ex.submit(task, i) for i in small]
                    for fut in cf.as_completed(futs):
                        fut.result()
                        with log_lock:
                            feedback.setFile(len(results), n_files,
                                             '{} files at once'.format(workers))
                            self._stage(feedback, 'Converting {} small files in parallel'.format(workers))
                if feedback.isCanceled():
                    feedback.pushInfo('Cancelled by user after {}/{} files.'.format(
                        len(results), n_files))

        feedback.setFile(n_files, n_files)

        # ── summary ───────────────────────────────────────────────────────────
        total_elapsed = time.time() - batch_start
        ok_count      = sum(1 for r in results if r['status'] == 'OK')
        skip_count    = len(skipped)
        fail_count    = len(results) - ok_count - skip_count

        feedback.pushInfo('=' * w)
        feedback.pushInfo('  COMPLETED  {}/{}  files'.format(ok_count, n_files))
        if skip_count:
            feedback.pushInfo('  SKIPPED    {}  files (already converted)'.format(skip_count))
        if fail_count:
            feedback.pushInfo('  FAILED     {}  files'.format(fail_count))
        feedback.pushInfo('')
        col_w = min(45, max((len(r['name']) for r in results), default=10) + 2)
        for r in results:
            tag    = {'OK': 'OK', 'SKIPPED': 'SK'}.get(r['status'], 'XX')
            detail = ('{:.1f} MB'.format(r['out_mb'])
                      if r['status'] in ('OK', 'SKIPPED') else r['status'][:40])
            feedback.pushInfo('  [{}]  {:<{w}}  {:>10}  {}'.format(
                tag, r['name'][:col_w], self._fmt_time(r['elapsed']),
                detail, w=col_w))
        feedback.pushInfo('')
        ok_rows = [r for r in results if r['status'] == 'OK']
        if ok_rows:
            tot_src = sum(r.get('src_b', 0) for r in ok_rows)
            tot_out = sum(r.get('out_b', 0) for r in ok_rows)
            sv = compute_savings(tot_src, tot_out)
            feedback.pushInfo('  Original   : {}'.format(fmt_bytes(tot_src)))
            feedback.pushInfo('  Output     : {}  ({}{:.1f}%, {} {})'.format(
                fmt_bytes(tot_out), '-' if sv['reduction_pct'] >= 0 else '+',
                abs(sv['reduction_pct']), 'saved' if sv['saved_bytes'] >= 0 else 'added',
                fmt_bytes(abs(sv['saved_bytes']))))
        feedback.pushInfo('  Total time : {}'.format(self._fmt_time(total_elapsed)))
        feedback.pushInfo('=' * w)

        return ok_count, n_files, skip_count

    # ══════════════════════════════════════════════════════════════════════════
    def _process_one(self, input_path, output_path, stem, feedback,
                     compress, blocksize, build_ovr, resampling,
                     thread_val, jpeg_quality, sparse_tiles,
                     output_folder, clip=None, level=None, mask_black=False,
                     resample=None):
        """
        Convert one raster to COG.

        OVERVIEW ROUTING (per compression type — confirmed v03-v08)
        ────────────────────────────────────────────────────────────
        JPEG    → OVERVIEWS=IGNORE_EXISTING + OVERVIEW_COMPRESS=JPEG.
                  FORCE_USE_EXISTING is broken for JPEG RGBA in GDAL 3.9.x
                  (0 overviews silently).  OVERVIEW_COMPRESS must be JPEG
                  to match the YCbCr photometric of the source.
        LZW /
        DEFLATE /
        ZSTD    → source .ovr + FORCE_USE_EXISTING (memory-efficient),
                  fallback IGNORE_EXISTING when the source directory is
                  not writable or verification fails.
                  OVERVIEW_COMPRESS for the fallback matches the output
                  type (ZSTD→ZSTD, else DEFLATE).

        CONFIG-OPTION HYGIENE
        ──────────────────────
        COMPRESS_OVERVIEW is set ONLY as a local config immediately before
        BuildOverviews and cleared (None) immediately after.  Setting it
        globally overrides per-file creation options and causes the
        YCBCR photometric error for JPEG sources.

        POST-CREATION RESCUE
        ─────────────────────
        If GetOverviewCount() on the output is 0 after CreateCopy,
        BuildOverviews runs directly on the output (gdaladdo-equivalent)
        with compression matched to the output type.
        """

        timings  = {}
        cleanup  = []
        n_steps  = 3 if build_ovr else 2

        if paths_refer_to_same_file(output_path, input_path):
            raise COGError('The output would overwrite the source file - '
                           'set a suffix or another output folder.')

        # ── Step 1: open source ───────────────────────────────────────────────
        t0 = time.time()
        feedback.pushInfo('  [1/{}] Opening source...'.format(n_steps))
        self._stage(feedback, 'Reading source')

        src_ds = gdal.Open(input_path, gdal.GA_ReadOnly)
        if src_ds is None:
            raise COGError('Cannot open: {}'.format(input_path))

        data_type = src_ds.GetRasterBand(1).DataType
        n_bands   = src_ds.RasterCount
        width     = src_ds.RasterXSize
        height    = src_ds.RasterYSize
        src_mb    = self._file_mb(input_path)
        timings['open'] = time.time() - t0
        b1  = src_ds.GetRasterBand(1)
        pal = (b1.GetColorTable() is not None or
               b1.GetColorInterpretation() == gdal.GCI_PaletteIndex)
        nbits_md = (b1.GetMetadata('IMAGE_STRUCTURE') or {}).get('NBITS')
        nbits = int(nbits_md) if (nbits_md and str(nbits_md).isdigit()) else None
        dtype_nm = gdal.GetDataTypeName(data_type)
        # only a LAST band marked as alpha is transparency (a 4th NIR band is data)
        alpha_last = src_ds.GetRasterBand(n_bands).GetColorInterpretation() == gdal.GCI_AlphaBand
        alpha_suspect = alpha_last and verify.alpha_looks_like_data(src_ds)
        if getattr(self, '_auto_route', False):
            # a band marked alpha that holds data-like values is not routed to JPEG
            compress = route_codec(dtype_nm, n_bands, has_color_table=pal, nbits=nbits,
                                   alpha_last=alpha_last and not alpha_suspect,
                                   zstd_ok=getattr(self, '_zstd_ok', False))
            level = EFFORT_LEVELS.get(compress, {}).get(getattr(self, '_effort', 'balanced'))
            feedback.pushInfo('  Auto-route: {} ({} band(s), {}{}{})'.format(
                compress, n_bands, self._dtype_name(data_type), ', palette' if pal else '',
                ', band 4 not alpha -> lossless' if (n_bands == 4 and not alpha_last and
                                                     data_type == self.BYTE_TYPE and not pal) else
                ', band 4 is marked alpha but holds data-like values -> lossless' if (
                    n_bands == 4 and alpha_suspect and compress != 'JPEG') else ''))
        if resampling == 'AUTO':
            resampling = 'NEAREST' if (pal or nbits == 1) else 'AVERAGE'
            if build_ovr:
                feedback.pushInfo('  Resampling: {} ({})'.format(
                    resampling, 'palette raster' if pal else '1-bit raster' if nbits == 1 else 'auto'))

        feedback.pushInfo('  {}x{}  |  {} band(s)  |  {}  |  {:.1f} MB'.format(
            width, height, n_bands, self._dtype_name(data_type), src_mb))
        try:
            bx, by = src_ds.GetRasterBand(1).GetBlockSize()
            ims = src_ds.GetMetadata('IMAGE_STRUCTURE') or {}
            slow = self._slow_drives([input_path, output_folder])

            def _drive_kind(path_arg):
                return slow.get(os.path.splitdrive(os.path.abspath(path_arg))[0], 'ssd/other')

            feedback.pushInfo('  Layout   : {} {}x{}  |  interleave {}  |  compression {}  |  '
                              'source drive {}  |  output drive {}'.format(
                                  'tiles' if bx < width else 'strips', bx, by,
                                  ims.get('INTERLEAVE', '?'), ims.get('COMPRESSION', 'none'),
                                  _drive_kind(input_path), _drive_kind(output_folder)))
        except Exception as exc:
            _log.debug('layout line skipped for %s: %s', input_path, exc)

        # ── cache size for this raster (auto mode only) ───────────────────────
        # Set before the clip: its warp also writes through the block cache.
        if getattr(self, '_cache_auto', False):
            bps = max(1, gdal.GetDataTypeSize(data_type) // 8)
            raw_mb = width * height * n_bands * bps / 1048576.0
            if raw_mb > STREAM_RAW_MB:
                # room for STREAM_TILE_ROWS full-width rows of output tiles,
                # otherwise GDAL re-reads source blocks over and over
                row_mb = width * n_bands * bps * blocksize / 1048576.0
                # ...and a few full-width rows of the SOURCE blocks: a compressed
                # source with tall blocks (Metashape JPEG 1024x1024 tiles, tall
                # LZW strips) is otherwise decoded again and again (stalls at 0 %)
                src_by = max(1, src_ds.GetRasterBand(1).GetBlockSize()[1])
                src_row_mb = width * n_bands * bps * min(src_by, height) / 1048576.0
                need_mb = max(row_mb * STREAM_TILE_ROWS, src_row_mb * STREAM_SRC_ROWS)
                # A starved cache is far worse than using more RAM, so a very
                # wide raster may go past the normal auto cache - up to 60 %
                # of the free RAM.
                avail = getattr(self, '_avail_mb', None)
                limit = (max(self._cache_mb, avail * 0.6)
                         if avail and sys.maxsize > 2 ** 32 else self._cache_mb)
                stream_mb = int(min(limit, max(STREAM_CACHE_MB, need_mb)))
                gdal.SetCacheMax(stream_mb * 1024 * 1024)
                feedback.pushInfo('  GDAL cache : {} MB streaming (raster is {:.1f} GB uncompressed; '
                                  '{} output tile rows of {:.0f} MB, {} source block rows of {:.0f} MB)'.format(
                                      stream_mb, raw_mb / 1024.0, STREAM_TILE_ROWS, row_mb,
                                      STREAM_SRC_ROWS, src_row_mb))
                if need_mb > limit:
                    feedback.pushInfo('  WARNING: the source blocks are very large for the available RAM '
                                      '({:.0f} MB per block row) - this file may convert slowly.'.format(src_row_mb))
            else:
                gdal.SetCacheMax(self._cache_mb * 1024 * 1024)

        # ── black border -> transparent: only RGB Byte without alpha ─────────
        if mask_black:
            last = src_ds.GetRasterBand(n_bands).GetColorInterpretation()
            if data_type != self.BYTE_TYPE or n_bands != 3 or last == gdal.GCI_AlphaBand:
                feedback.pushInfo('  Black border: not applied ({} band(s), {} - only 3-band '
                                  'Byte RGB without alpha)'.format(n_bands, self._dtype_name(data_type)))
                mask_black = False

        # ── optional pixel-size resampling check ──────────────────────────────
        active_resample = None
        if resample:
            import math
            target_res = resample['pixel_size']
            gt = src_ds.GetGeoTransform(can_return_null=True)
            if gt is None:
                raise COGError('Pixel size resampling needs a georeferenced raster (no geotransform).')
            src_px = math.hypot(gt[1], gt[4])
            src_py = math.hypot(gt[2], gt[5])
            rotated = bool(gt[2] or gt[4])
            if src_px <= 0 or src_py <= 0:
                raise COGError('Cannot determine source pixel size from geotransform.')
            ext_x, ext_y = width * src_px, height * src_py
            if target_res > ext_x or target_res > ext_y:
                srs = src_ds.GetSpatialRef()
                units = (srs.GetLinearUnitsName() if srs.IsProjected() else 'degree') if srs else ''
                u = ' ' + units if units else ''
                raise COGError(
                    'Target pixel size ({:g}{}) is larger than this raster ({:.4g} x {:.4g}{}).'.format(
                        target_res, u, ext_x, ext_y, u))
            same_res = (not rotated
                        and abs(src_px - target_res) <= target_res * 1e-6
                        and abs(src_py - target_res) <= target_res * 1e-6)
            if same_res:
                feedback.pushInfo('  Pixel size: already {:g} (no resampling needed)'.format(target_res))
            else:
                method = resample['method']
                if method == 'AUTO':
                    b1 = src_ds.GetRasterBand(1)
                    pal = (b1.GetColorTable() is not None or
                           b1.GetColorInterpretation() == gdal.GCI_PaletteIndex)
                    if pal:
                        alg, note = 'near', 'auto - palette raster'
                    elif target_res < min(src_px, src_py):
                        alg, note = 'bilinear', 'auto - upsampling'
                    else:
                        alg, note = 'average', 'auto - downsampling'
                else:
                    alg, note = WARP_RESAMPLING_GDAL.get(method, 'average'), method.lower()
                active_resample = dict(pixel_size=target_res, alg=alg, note=note,
                                       src_px=src_px, src_py=src_py)

        # ── optional vector clip / black mask / resample (one warp pass) ─────
        warped = False
        if clip or mask_black or active_resample:
            t0 = time.time()
            if clip and active_resample:
                stage_lbl, tkey = 'Clipping and resampling', 'clip_resample'
            elif clip:
                stage_lbl, tkey = 'Clipping to polygons', 'clip'
            elif active_resample and mask_black:
                stage_lbl, tkey = 'Resampling and masking black border', 'resample_mask'
            elif active_resample:
                stage_lbl, tkey = 'Resampling to {:g}'.format(active_resample['pixel_size']), 'resample'
            else:
                stage_lbl, tkey = 'Masking black border', 'mask'
            self._stage(feedback, stage_lbl)
            src_ds, self._tl.clip_tmp = self._make_clip(
                src_ds, clip, compress, thread_val, output_folder, feedback,
                mask_black, active_resample)
            cleanup.append(self._tl.clip_tmp)
            timings[tkey] = time.time() - t0
            warped = True
            n_bands = src_ds.RasterCount
            width   = src_ds.RasterXSize
            height  = src_ds.RasterYSize

        # ── free disk space check ─────────────────────────────────────────────
        free_mb = self._free_disk_mb(output_folder)
        needed_mb = src_mb
        if free_mb is not None:
            # lossless output can approach source size; JPEG much smaller
            scale = ((active_resample['src_px'] / active_resample['pixel_size'])
                     * (active_resample['src_py'] / active_resample['pixel_size'])
                     if active_resample else 1.0)
            est_src_mb = src_mb * scale
            needed_mb = est_src_mb if compress not in LOSSY else est_src_mb * 0.5
            if warped:
                needed_mb += est_src_mb  # temporary warped copy
            if free_mb < needed_mb:
                feedback.pushInfo(
                    '  WARNING: output drive has {:.0f} MB free; this file '
                    'may need up to ~{:.0f} MB. Processing will continue '
                    'but may fail on disk space.'.format(free_mb, needed_mb))

        # ── JPEG / WebP guard ─────────────────────────────────────────────────
        # (re-read after a warp: clip / black-border masking may add an alpha band)
        alpha_last = src_ds.GetRasterBand(n_bands).GetColorInterpretation() == gdal.GCI_AlphaBand
        if compress in LOSSY:
            if data_type != self.BYTE_TYPE:
                raise COGError(
                    '{} requires Byte/uint8 data. '
                    'Input is {} (code {}). Use LZW, DEFLATE, or ZSTD.'.format(
                        compress, self._dtype_name(data_type), data_type))
            if pal or nbits == 1:
                raise COGError(
                    '{} would change the class values of this {} raster. '
                    'Use DEFLATE, ZSTD or LZW (lossless).'.format(compress, 'palette' if pal else '1-bit'))
            allowed = (3, 4) if compress == 'WEBP' else (1, 3, 4)
            if n_bands not in allowed:
                raise COGError(
                    '{} supports {} bands only ({} found). '
                    'Use LZW, DEFLATE, or ZSTD.'.format(
                        compress, ', '.join(str(b) for b in allowed), n_bands))
            if n_bands == 4 and compress == 'WEBP' and not alpha_last:
                raise COGError(
                    'WEBP stores a 4th band as transparency, but band 4 of this raster is not an '
                    'alpha band (for example NIR) - WebP would change it and the pixels under it. '
                    'Use DEFLATE, ZSTD or LZW (lossless) or JPEG instead.')
            if n_bands == 4 and compress == 'JPEG' and alpha_last:
                feedback.pushInfo(
                    '  NOTE: RGBA + JPEG -- RGB stored as YCbCr JPEG, '
                    'alpha becomes an internal transparency mask (on/off)')
                if alpha_suspect and not warped:
                    feedback.pushInfo(
                        '  WARNING: band 4 is marked as alpha, but most of its values are neither 0 nor 255 - '
                        'if it is data (e.g. NIR) it will be lost: JPEG keeps only an on/off mask. '
                        'Use a lossless codec to keep it.')
            elif n_bands == 4 and compress == 'JPEG':
                feedback.pushInfo(
                    '  WARNING: band 4 is not an alpha band - all 4 bands are JPEG-compressed '
                    '(lossy), including band 4; use a lossless codec to keep it exact')
            elif n_bands == 4:
                feedback.pushInfo('  NOTE: RGBA + WEBP -- alpha is stored natively by WebP')
            if not alpha_last and any(src_ds.GetRasterBand(i).GetNoDataValue() is not None
                                      for i in range(1, n_bands + 1)):
                feedback.pushInfo(
                    '  NOTE: NoData + {}: lossy compression changes pixel values next to NoData '
                    'areas, so a thin edge may no longer match the NoData value '
                    '(for RGB orthos, "Mask black border" gives clean transparency)'.format(compress))

        # ── ZSTD note for elevation data ──────────────────────────────────────
        if compress == 'ZSTD' and data_type in self.FLOAT_TYPES:
            feedback.pushInfo(
                '  NOTE: Float data + ZSTD + PREDICTOR=3 '
                '(floating-point delta) -- optimal for DEMs/DSMs')

        # PREDICTOR applies to LZW, DEFLATE, and ZSTD (not JPEG / WebP):
        #   3 = floating-point delta (Float16/32/64 - DEMs)
        #   2 = horizontal differencing (integer types)
        #   none for palette, 1-bit and complex rasters (2 is refused for 1-bit)
        if compress in LOSSY or compress in LERC_NAMES:
            predictor = None   # LERC carries no TIFF predictor
        else:
            predictor, _ = resolve_predictor('auto', dtype_nm, has_color_table=pal, nbits=nbits)
            if predictor == '1':
                predictor = None

        # ── dynamic full-pyramid overview levels ──────────────────────────────
        ovr_levels = self._auto_levels(width, height, blocksize)

        # ── Step 2: overview strategy ─────────────────────────────────────────
        use_force = False

        if build_ovr:
            t0 = time.time()
            feedback.pushInfo(
                '  [2/3] Overview levels (auto): {}'.format(
                    ' / '.join(str(lv) for lv in ovr_levels)))

            if compress in LOSSY:
                # JPEG path: always IGNORE_EXISTING (see routing note above)
                feedback.pushInfo(
                    '  {0} output -> IGNORE_EXISTING + OVERVIEW_COMPRESS={0}'.format(compress))
                timings['ovr'] = time.time() - t0

            else:
                # Lossless path (LZW / DEFLATE / ZSTD):
                # try source .ovr + FORCE_USE_EXISTING
                src_dir  = os.path.dirname(os.path.abspath(input_path))
                ovr_path = input_path + '.ovr'

                src_writable = os.access(src_dir, os.W_OK)
                # Never touch overviews the user already has: building on a
                # source with internal overviews fails ("Cannot add external
                # overviews..."), and an existing .ovr would be overwritten
                # and then deleted by the cleanup step.
                src_ovr_count = src_ds.GetRasterBand(1).GetOverviewCount()
                ovr_on_disk   = os.path.exists(ovr_path)
                # GDAL 3.6+ (OVERVIEW_COMPRESS available): the COG writer builds
                # the overviews itself from full resolution and compresses them
                # once - same pixels as a pre-built .ovr, without writing a
                # temporary .ovr next to the source and re-compressing it.
                # The pre-build route is kept for older GDAL only.
                legacy_ovr    = not self._cog_option_supported('OVERVIEW_COMPRESS')
                can_prebuild  = (legacy_ovr and src_writable and not src_ovr_count
                                 and not ovr_on_disk and not warped)
                if not legacy_ovr:
                    reason = 'COG writer builds the overviews'
                elif warped:
                    reason = 'resampled / clipped in temp file'
                elif src_ovr_count or ovr_on_disk:
                    reason = ('source already has {} overview level(s){} - left untouched'.format(
                        src_ovr_count, ' (external .ovr)' if ovr_on_disk else '')
                        if src_ovr_count else 'an .ovr file already exists - left untouched')
                elif not src_writable:
                    reason = 'dir not writable'
                else:
                    reason = ''
                feedback.pushInfo(
                    '  IGNORE_EXISTING ({})'.format(reason) if not legacy_ovr else
                    '  Source dir writable={} -> {}'.format(
                        src_writable,
                        'attempting source .ovr + FORCE_USE_EXISTING' if can_prebuild
                        else 'IGNORE_EXISTING ({})'.format(reason)))

                if can_prebuild:
                    # Local config, set just before BuildOverviews and cleared
                    # right after.  NEVER set globally.
                    gdal.SetConfigOption('COMPRESS_OVERVIEW', 'DEFLATE')
                    feedback.pushInfo(
                        '  2a. BuildOverviews on source  compress DEFLATE...')
                    self._stage(feedback, 'Building overviews')
                    try:
                        err = src_ds.BuildOverviews(
                            resampling, ovr_levels,
                            callback=self._progress_cb, callback_data=feedback)
                    finally:
                        gdal.SetConfigOption('COMPRESS_OVERVIEW', None)
                    feedback.pushInfo(
                        '  2a. code: {}  ({})'.format(
                            err,
                            'CE_None/OK' if err in (0, gdal.CE_None)
                            else 'NON-ZERO'))

                    ovr_exists  = os.path.exists(ovr_path)
                    ovr_size    = os.path.getsize(ovr_path) if ovr_exists else 0
                    ovr_size_ok = ovr_size > (100 * 1024)
                    feedback.pushInfo(
                        '  2b. .ovr on disk: exists={}  size={}  {}'.format(
                            ovr_exists, ovr_size,
                            '(OK)' if ovr_size_ok else '(FAIL)'))

                    if ovr_exists and ovr_size_ok:
                        src_ds = None
                        src_ds = gdal.Open(input_path, gdal.GA_ReadOnly)
                        if src_ds is None:
                            raise COGError(
                                'Cannot reopen source after BuildOverviews: '
                                '{}'.format(input_path))
                        pre_count = src_ds.GetRasterBand(1).GetOverviewCount()
                        feedback.pushInfo(
                            '  2c. GetOverviewCount(): {}  {}'.format(
                                pre_count,
                                '(OK)' if pre_count > 0 else '(FAIL: 0)'))
                        if pre_count > 0:
                            use_force = True
                            cleanup.append(ovr_path)
                        else:
                            feedback.pushInfo(
                                '  .ovr unusable -> IGNORE_EXISTING fallback')
                            try:
                                os.remove(ovr_path)
                            except OSError:
                                pass
                    else:
                        feedback.pushInfo(
                            '  .ovr not written -> IGNORE_EXISTING fallback')

                timings['ovr'] = time.time() - t0
                if can_prebuild:
                    feedback.pushInfo('  Overview pre-build: {}'.format(
                        self._fmt_time(timings['ovr'])))

        # ── COG creation options ──────────────────────────────────────────────
        # FORCE_USE_EXISTING → NO OVERVIEW_COMPRESS in opts (contradiction
        #   causes silent overview discard - root cause of v04/v05 failures).
        # IGNORE_EXISTING → OVERVIEW_COMPRESS set and must be compatible:
        #   JPEG source → JPEG (YCbCr photometric), ZSTD → ZSTD, else DEFLATE.

        opts = [
            'COMPRESS={}'.format(compress),
            'BIGTIFF={}'.format(getattr(self, '_bigtiff', 'IF_SAFER')),
            'BLOCKSIZE={}'.format(blocksize),
            'NUM_THREADS={}'.format(thread_val),
        ]
        if predictor:
            opts.append('PREDICTOR={}'.format(predictor))
        if level:
            # Compression effort (EFFORT_LEVELS): Balanced = DEFLATE 6 / ZSTD 3
            # is about as small as level 9 and up to ~2x faster.
            opts.append('LEVEL={}'.format(level))
        elif compress in LOSSY and jpeg_quality != 75:
            opts.append('QUALITY={}'.format(jpeg_quality))
        if compress in LERC_NAMES:
            opts.append('MAX_Z_ERROR={:g}'.format(getattr(self, '_max_z_error', 0.0)))
        if sparse_tiles:
            opts.append('SPARSE_OK=TRUE')

        if not build_ovr:
            opts.append('OVERVIEWS=NONE')
        elif use_force:
            opts.append('OVERVIEWS=FORCE_USE_EXISTING')
            # OVERVIEW_COMPRESS intentionally omitted - see note above
        else:
            opts.append('OVERVIEWS=IGNORE_EXISTING')
            opts.append('OVERVIEW_RESAMPLING={}'.format(resampling))
            # The COG driver's creation option is OVERVIEW_COMPRESS (GDAL 3.6+);
            # COMPRESS_OVERVIEW is only a GTiff *config* option and is ignored
            # here ("Warning 6: driver COG does not support creation option").
            # Older GDAL: omit it - overviews then inherit COMPRESS.
            if self._cog_option_supported('OVERVIEW_COMPRESS'):
                opts.append('OVERVIEW_COMPRESS={}'.format(
                    compress if (compress in LOSSY or compress in LERC_NAMES) else
                    'ZSTD' if compress == 'ZSTD' else 'DEFLATE'))
                if compress in LERC_NAMES and self._cog_option_supported('MAX_Z_ERROR_OVERVIEW'):
                    opts.append('MAX_Z_ERROR_OVERVIEW={:g}'.format(getattr(self, '_max_z_error', 0.0)))

        feedback.pushInfo('  COG opts : {}'.format('  '.join(opts)))

        # ── Step 3: write COG ─────────────────────────────────────────────────
        step_n = '3' if build_ovr else '2'
        ovr_label = (
            'FORCE_USE_EXISTING' if use_force else
            'IGNORE_EXISTING'    if build_ovr else
            'no overviews')
        t0 = time.time()
        feedback.pushInfo('  [{}/{}] Writing COG  ({})...'.format(
            step_n, n_steps, ovr_label))

        # The COG writer stages the overviews in a temporary file next to the
        # output (LZW by default) and copies them into the COG afterwards.
        # Uncompressed staging is up to ~2x faster for small/medium rasters
        # (output is identical) but needs ~1/3 of the raw raster size on disk,
        # so only when it fits.  Above STREAM_RAW_MB it is no faster or slower
        # (32-thread workstation, 93k-wide ortho: 43 s vs 37 s LZW), so big
        # rasters keep GDAL's LZW staging.
        set_cfg = getattr(gdal, 'SetThreadLocalConfigOption', gdal.SetConfigOption)
        tmp_none = False
        if build_ovr and not use_force and free_mb is not None:
            bps = max(1, gdal.GetDataTypeSize(data_type) // 8)
            raw_mb = width * height * n_bands * bps / 1048576.0
            tmp_mb = width * height * (n_bands + 1) * bps / 3.0 / 1048576.0
            reserve = needed_mb + tmp_mb * getattr(self, '_workers', 1) + 2048
            if raw_mb > STREAM_RAW_MB:
                feedback.pushInfo('  Overview staging: LZW (large raster)')
            else:
                tmp_none = free_mb > reserve
                feedback.pushInfo('  Overview staging: {}'.format(
                    'uncompressed (~{:.0f} MB temp)'.format(tmp_mb) if tmp_none else
                    'LZW (only {:.0f} MB free, uncompressed needs ~{:.0f} MB)'.format(free_mb, tmp_mb)))
        if tmp_none:
            set_cfg('COG_TMP_COMPRESSION', 'NONE')

        # Large UNCOMPRESSED source: build the overviews single-threaded (JPEG
        # / ZSTD / ... compression still uses NUM_THREADS).  GDAL_NUM_THREADS
        # only pays off when it also decodes a compressed source; otherwise
        # its overview threads just compete with the compression threads:
        #   96000 px wide uncompressed  41 s -> 21 s   (32-thread PC: 22 -> 14 s)
        #   36000 px LZW-tiled source   35 s -> 54 s   (so not for those)
        ovr_1thread = None
        if build_ovr and not use_force and gdal.GetConfigOption('GDAL_NUM_THREADS'):
            bps = max(1, gdal.GetDataTypeSize(data_type) // 8)
            raw_mb = width * height * n_bands * bps / 1048576.0
            if raw_mb > STREAM_RAW_MB and not src_ds.GetMetadataItem('COMPRESSION', 'IMAGE_STRUCTURE'):
                # global, not thread-local: GDAL reads it from its own
                # threads too.  Safe - large rasters never run in parallel.
                ovr_1thread = gdal.GetConfigOption('GDAL_NUM_THREADS')
                gdal.SetConfigOption('GDAL_NUM_THREADS', None)
                if not warped:
                    # GTiff takes its thread setting when the file is opened
                    src_ds = None
                    src_ds = gdal.Open(input_path, gdal.GA_ReadOnly)
                feedback.pushInfo('  Overview build: single-threaded (uncompressed source; '
                                  'compression keeps all threads)')

        # Written to a temporary file next to the output and moved into place
        # only when complete and checked: a cancel or failure never destroys
        # an existing output (overwrite mode) and never leaves a partial file.
        tmp_out = os.path.join(
            os.path.dirname(os.path.abspath(output_path)),
            '.{}.ro_tmp_{}_{}.tif'.format(stem, os.getpid(), threading.get_ident()))
        expected = verify.snapshot(src_ds)
        alpha_to_mask = compress == 'JPEG' and alpha_last
        cog_drv = gdal.GetDriverByName('COG')
        try:
            result = cog_drv.CreateCopy(
                tmp_out, src_ds,
                strict=0, options=opts,
                callback=self._write_progress(tmp_out, feedback))
        except Exception:
            # don't leave the temporary source .ovr / output behind on failure/cancel
            src_ds = None
            self._remove_all(cleanup, feedback)
            self._remove_tmp_output(tmp_out)
            if feedback.isCanceled():
                raise COGError('Cancelled by user during COG write.')
            raise
        finally:
            if tmp_none:
                set_cfg('COG_TMP_COMPRESSION', None)
            if ovr_1thread:
                gdal.SetConfigOption('GDAL_NUM_THREADS', ovr_1thread)
        timings['write'] = time.time() - t0
        src_ds = None
        if result is not None:
            result.FlushCache()
            del result

        try:
            if feedback.isCanceled():
                raise COGError('Cancelled by user during COG write.')
            if not os.path.exists(tmp_out):
                raise COGError('GDAL did not write the COG (no output file).')

            # ── post-creation verification + rescue ───────────────────────────
            if build_ovr:
                feedback.pushInfo('  Verifying output...')
                self._stage(feedback, 'Verifying output')
                chk = gdal.Open(tmp_out, gdal.GA_ReadOnly)
                if chk is None:
                    raise COGError(
                        'COG written but cannot be reopened: {}'.format(output_path))
                post_count = chk.GetRasterBand(1).GetOverviewCount()
                chk = None
                needs_ovr = max(width, height) > blocksize
                feedback.pushInfo('  Output overview count: {}  {}'.format(
                    post_count,
                    '(OK)' if post_count > 0 else
                    '(OK - fits in one tile)' if not needs_ovr else
                    '(0 -- running rescue)'))

                if post_count == 0 and needs_ovr:
                    # gdaladdo-equivalent rescue, in-place on the (temporary) output.
                    feedback.pushInfo(
                        '  Rescue: BuildOverviews directly on output...')
                    self._stage(feedback, 'Rebuilding overviews')
                    rescue_compress = (compress if compress in LOSSY else
                                       'ZSTD' if compress == 'ZSTD' else 'DEFLATE')
                    set_cfg('COMPRESS_OVERVIEW', rescue_compress)
                    try:
                        rescue_ds = gdal.Open(tmp_out, gdal.GA_Update)
                        if rescue_ds is None:
                            raise COGError(
                                'Cannot open output for rescue: {}'.format(output_path))
                        rescue_err = rescue_ds.BuildOverviews(
                            resampling, ovr_levels,
                            callback=self._progress_cb, callback_data=feedback)
                        rescue_ds = None
                    finally:
                        set_cfg('COMPRESS_OVERVIEW', None)
                    if rescue_err not in (0, gdal.CE_None):
                        feedback.pushInfo(
                            '  Rescue BuildOverviews code: {}'.format(rescue_err))

                    chk2 = gdal.Open(tmp_out, gdal.GA_ReadOnly)
                    rescue_count = (chk2.GetRasterBand(1).GetOverviewCount()
                                    if chk2 else 0)
                    chk2 = None
                    feedback.pushInfo(
                        '  Rescue result: {} levels  {}'.format(
                            rescue_count,
                            '(OK - overviews present; file may not be strict '
                            'COG byte order)' if rescue_count > 0
                            else '(FAIL - still 0)'))

                    if rescue_count == 0:
                        if os.path.exists(output_path):
                            raise COGError(
                                'All overview strategies failed for this file; the previous '
                                'output was kept unchanged.')
                        replace_output(tmp_out, output_path)
                        raise COGError(
                            'All overview strategies failed for this file.\n'
                            'The COG was written without overviews.\n\n'
                            'Manual fix (OSGeo4W Shell):\n'
                            '  gdaladdo -r {resamp} "{out}" {levels}'.format(
                                resamp=resampling.lower(),
                                out=output_path,
                                levels=' '.join(str(lv) for lv in ovr_levels)))

            # ── the file must still hold the same bands, georeferencing, NoData ─
            self._stage(feedback, 'Checking output')
            errors, warnings = verify.compare(expected, tmp_out, alpha_to_mask=alpha_to_mask)
            for wmsg in warnings:
                feedback.pushInfo('  Check    : {}'.format(wmsg))
            if errors:
                raise COGError('Output check failed - ' + '; '.join(errors))
            feedback.pushInfo('  Check    : size, bands, data type, georeferencing and NoData match{}'.format(
                ' (alpha -> mask)' if alpha_to_mask else ''))

            replace_output(tmp_out, output_path)
        except Exception:
            self._remove_tmp_output(tmp_out)
            self._remove_all(cleanup, feedback)
            raise

        # ── cleanup ───────────────────────────────────────────────────────────
        self._remove_all(cleanup, feedback)

        # ── per-file summary ──────────────────────────────────────────────────
        out_mb = self._file_mb(output_path)
        ratio  = (out_mb / src_mb * 100) if src_mb > 0 else 0.0

        parts = ['Open {}'.format(self._fmt_time(timings['open']))]
        if 'clip_resample' in timings:
            parts.append('Clip+Resample {}'.format(self._fmt_time(timings['clip_resample'])))
        if 'clip' in timings:
            parts.append('Clip {}'.format(self._fmt_time(timings['clip'])))
        if 'resample_mask' in timings:
            parts.append('Resample+Mask {}'.format(self._fmt_time(timings['resample_mask'])))
        if 'resample' in timings:
            parts.append('Resample {}'.format(self._fmt_time(timings['resample'])))
        if 'mask' in timings:
            parts.append('Mask {}'.format(self._fmt_time(timings['mask'])))
        if use_force:
            parts.append('OVR {}'.format(self._fmt_time(timings.get('ovr', 0))))
        parts.append('COG {}'.format(self._fmt_time(timings['write'])))

        feedback.pushInfo('  Strategy : {}'.format(ovr_label))
        feedback.pushInfo('  Timing   : {}'.format('  |  '.join(parts)))
        feedback.pushInfo('  Output   : {:.1f} MB  ({:.1f}% of {:.1f} MB)'.format(
            out_mb, ratio, src_mb))
        return dict(compression=compress, verified=True)

