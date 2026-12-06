# -*- coding: utf-8 -*-
"""Vector clip and one-pass warp for the COG engine. Part of COGConverter (see cog.py).

Runs inside the GDAL engine subprocess; ``gdal`` is injected by ``rasteropt.worker``."""
import os
import tempfile

from .cog_base import LOSSY, COGError

gdal = None             # injected by rasteropt.worker inside the engine subprocess


class ClipMixin:

    # ══════════════════════════════════════════════════════════════════════════
    # Vector clip
    # ══════════════════════════════════════════════════════════════════════════
    POLYGON_TYPES = (3, 6, 7, 10, 12, 15)   # Polygon, MultiPolygon, GeometryCollection,
    #                                         CurvePolygon, MultiSurface, PolyhedralSurface

    def _make_clip(self, src_ds, clip, compress, thread_val, output_folder, feedback,
                   mask_black=False, resample=None):
        """
        Mask (and optionally crop) src_ds with polygons from a vector file,
        optionally resample to a target pixel size, and/or (mask_black, 3-band
        Byte only) make exact (0,0,0) pixels transparent: srcNodata "0 0 0" +
        UNIFIED_SRC_NODATA, so a pixel is masked only when ALL bands are 0,
        written to an added alpha band.  clip may be None.

        Returns (dataset, tmp_path).  The warped pixels are written ONCE to a
        fast-compressed tiled GTiff next to the output.  (Handing the COG
        driver a warped VRT instead is ~2x slower: the driver reads its source
        twice - overviews, then full resolution - so the warp/cutline would be
        evaluated twice, block by block.)  Without resample, the output keeps
        the SOURCE pixel grid (straight copy, no resampling).  The cutline is
        reprojected to the raster CRS by GDAL when they differ.
        """
        resample_alg = resample['alg'] if resample else 'near'
        if clip is None:
            opts, warp_opts = {}, []
            if mask_black:
                opts.update(srcNodata='0 0 0', dstNodata='None', dstAlpha=True)
                warp_opts += ['UNIFIED_SRC_NODATA=YES', 'INIT_DEST=0']
            if resample:
                ps = resample['pixel_size']
                opts.update(xRes=ps, yRes=ps)
                intro = 'Resampling: {:g}x{:g} -> {:g} ({}){}...'.format(
                    resample['src_px'], resample['src_py'], ps, resample['note'],
                    ' + black (0,0,0) mask' if mask_black else '')
                return self._warp_tmp(src_ds, compress, thread_val, output_folder, feedback, opts,
                                      warp_opts, intro, 'Resample', resample_alg=resample_alg)
            gt = src_ds.GetGeoTransform(can_return_null=True)
            if gt is None:
                raise COGError('Black border mask needs a georeferenced raster (no geotransform).')
            if not (gt[2] or gt[4]) and gt[1] > 0 and gt[5] < 0:
                # same pixel grid as the source - a straight copy, no resampling
                opts.update(outputBounds=(gt[0], gt[3] + src_ds.RasterYSize * gt[5],
                                          gt[0] + src_ds.RasterXSize * gt[1], gt[3]),
                            xRes=gt[1], yRes=-gt[5])
            return self._warp_tmp(src_ds, compress, thread_val, output_folder, feedback, opts,
                                  warp_opts,
                                  'Black mask: (0,0,0) -> transparent (alpha band)...', 'Black mask',
                                  resample_alg='near')
        import math
        from osgeo import ogr, osr
        ogr.UseExceptions()

        path = clip['path']
        try:
            vds = ogr.Open(path)
        except Exception as exc:
            raise COGError('Cannot open clip vector: {}  ({})'.format(path, exc))
        if vds is None:
            raise COGError('Cannot open clip vector: {}'.format(path))
        if clip['layer']:
            lyr = vds.GetLayerByName(clip['layer'])
            if lyr is None:
                raise COGError('Layer "{}" not found in {}'.format(
                    clip['layer'], os.path.basename(path)))
        else:
            lyr = vds.GetLayer(0)
        layer_name = lyr.GetName()
        if clip['where']:
            try:
                lyr.SetAttributeFilter(clip['where'])
            except Exception as exc:
                raise COGError('Invalid clip filter "{}": {}'.format(clip['where'], exc))

        r_srs = src_ds.GetSpatialRef()
        v_srs = lyr.GetSpatialRef()
        ct = None
        if r_srs is not None and v_srs is not None and not r_srs.IsSame(v_srs):
            a, b = r_srs.Clone(), v_srs.Clone()
            a.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            b.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            ct = osr.CoordinateTransformation(b, a)
        elif v_srs is None:
            feedback.pushInfo('  WARNING: clip vector has no CRS - assuming the raster CRS')
        elif r_srs is None:
            feedback.pushInfo('  WARNING: raster has no CRS - assuming the vector CRS')

        env, n_poly = None, 0
        for feat in lyr:
            g = feat.GetGeometryRef()
            if g is None or ogr.GT_Flatten(g.GetGeometryType()) not in self.POLYGON_TYPES:
                continue
            g = g.Clone()
            if ct is not None:
                g.Transform(ct)
            e = g.GetEnvelope()                    # minx, maxx, miny, maxy
            env = e if env is None else (min(env[0], e[0]), max(env[1], e[1]),
                                         min(env[2], e[2]), max(env[3], e[3]))
            n_poly += 1
        vds = None
        if not n_poly:
            raise COGError('No polygon features in clip layer "{}"{}'.format(
                layer_name, ' matching the filter' if clip['where'] else ''))

        gt = src_ds.GetGeoTransform()
        w, h = src_ds.RasterXSize, src_ds.RasterYSize
        nb = src_ds.RasterCount
        b1 = src_ds.GetRasterBand(1)
        dtype = b1.DataType
        last_alpha = src_ds.GetRasterBand(nb).GetColorInterpretation() == gdal.GCI_AlphaBand

        warp_opts = ['CUTLINE_ALL_TOUCHED=TRUE'] if clip['all_touched'] else []
        opts = dict(cutlineDSName=path, cutlineLayer=layer_name)
        if clip['where']:
            opts['cutlineWhere'] = clip['where']

        px, py = gt[1], -gt[5]
        out_xres = resample['pixel_size'] if resample else px
        out_yres = resample['pixel_size'] if resample else py
        if not (gt[2] or gt[4]) and px > 0 and py > 0:
            c0 = max(0, int(math.floor((env[0] - gt[0]) / px + 1e-9)))
            c1 = min(w, int(math.ceil((env[1] - gt[0]) / px - 1e-9)))
            r0 = max(0, int(math.floor((gt[3] - env[3]) / py + 1e-9)))
            r1 = min(h, int(math.ceil((gt[3] - env[2]) / py - 1e-9)))
            if c1 <= c0 or r1 <= r0:
                raise COGError('The clip polygons do not overlap this raster.')
            if not clip['crop']:
                c0, c1, r0, r1 = 0, w, 0, h
            if resample and ((c1 - c0) * px < out_xres or (r1 - r0) * py < out_yres):
                raise COGError('Target pixel size ({:g}) is larger than the clipped extent ({:.4g} x {:.4g}).'.format(
                    out_xres, (c1 - c0) * px, (r1 - r0) * py))
            opts.update(outputBounds=(gt[0] + c0 * px, gt[3] - r1 * py,
                                      gt[0] + c1 * px, gt[3] - r0 * py),
                        xRes=out_xres, yRes=out_yres)
        else:
            feedback.pushInfo('  NOTE: rotated geotransform - GDAL chooses the output grid')
            opts['cropToCutline'] = clip['crop']
            if resample:
                opts.update(xRes=out_xres, yRes=out_yres)

        # ── what happens outside the polygons ────────────────────────────────
        mode = clip['mode']
        if mode == 'auto':
            mode = 'alpha' if (last_alpha or (dtype == gdal.GDT_Byte and nb in (3, 4))) else 'nodata'
        if compress in LOSSY:
            if mode == 'nodata' and nb == 3:
                feedback.pushInfo('  NOTE: {} is lossy - using an alpha band instead of NoData'.format(compress))
                mode = 'alpha'
            elif mode == 'alpha' and nb == 1 and compress == 'JPEG':
                feedback.pushInfo('  NOTE: JPEG cannot store gray+alpha - using NoData (lossy edges)')
                mode = 'nodata'
        if mask_black and mode != 'alpha':
            feedback.pushInfo('  NOTE: black border mask needs transparency - using an alpha band instead of NoData')
            mode = 'alpha'
        if mode == 'alpha':
            opts['dstAlpha'] = True
            if last_alpha:
                opts['srcAlpha'] = True
            if mask_black:
                opts.update(srcNodata='0 0 0', dstNodata='None')
                warp_opts += ['UNIFIED_SRC_NODATA=YES', 'INIT_DEST=0']
            outside = 'transparent (alpha band){}'.format(
                ' + black (0,0,0) border' if mask_black else '')
        else:
            src_nd = b1.GetNoDataValue()
            if clip['nodata']:
                try:
                    nd = float(clip['nodata'])
                except ValueError:
                    raise COGError('Invalid NoData value: {}'.format(clip['nodata']))
            elif src_nd is not None:
                nd = src_nd
            else:
                # signed / float types: -9999 (Int8: -128, its smallest value); unsigned: 0
                nd = -128.0 if dtype == 14 else (-9999.0 if dtype in (3, 5, 6, 7, 13, 15) else 0.0)
            if math.isfinite(nd) and nd == int(nd):     # NaN / inf NoData stay floats
                nd = int(nd)
            opts['dstNodata'] = nd
            outside = 'NoData = {}'.format(nd)

        res_txt = (', resample -> {:g} ({})'.format(resample['pixel_size'], resample['note'])
                   if resample else '')
        return self._warp_tmp(src_ds, compress, thread_val, output_folder, feedback, opts, warp_opts,
                              'Clipping  : {} polygon(s) from "{}", outside {}{}...'.format(
                                  n_poly, layer_name, outside, res_txt),
                              'Clip', resample_alg=resample_alg)

    def _warp_tmp(self, src_ds, compress, thread_val, output_folder, feedback,
                  opts, warp_opts, intro, what, resample_alg='near'):
        """One gdal.Warp pass of src_ds to a fast-compressed temporary tiled
        GTiff next to the output.  Without outputBounds the source grid is
        kept as is.  Returns (dataset, tmp_path)."""
        tmp_co = ['TILED=YES', 'BLOCKXSIZE=512', 'BLOCKYSIZE=512', 'BIGTIFF=IF_SAFER',
                  'NUM_THREADS={}'.format(thread_val)]
        tmp_co += (['COMPRESS=ZSTD', 'ZSTD_LEVEL=1'] if self._zstd_available()
                   else ['COMPRESS=LZW'])
        opts = dict(opts, format='GTiff', resampleAlg=resample_alg, creationOptions=tmp_co,
                    warpOptions=list(warp_opts) + ['NUM_THREADS={}'.format(thread_val)],
                    warpMemoryLimit=int(max(64, min(1024, (getattr(self, '_avail_mb', None)
                                                           or 2048) * 0.1))),
                    multithread=(thread_val != '1'),
                    callback=self._progress_cb, callback_data=feedback)
        feedback.pushInfo('  ' + intro)
        fd, tmp_path = tempfile.mkstemp(prefix='~cog_clip_', suffix='.tif', dir=output_folder)
        os.close(fd)
        os.remove(tmp_path)        # let GDAL create it fresh
        try:
            out = gdal.Warp(tmp_path, src_ds, options=gdal.WarpOptions(**opts))
        except Exception as exc:
            out = None
            err = exc
        else:
            err = None if out is not None else 'gdal.Warp returned nothing'
        if err is not None or feedback.isCanceled():
            self._remove_all([tmp_path], None)
            if feedback.isCanceled():
                raise COGError('Cancelled by user during {}.'.format(what.lower()))
            raise COGError('{} failed: {}'.format(what, err))
        feedback.pushInfo('  {:<10}: -> {}x{} px, {} bands'.format(
            what, out.RasterXSize, out.RasterYSize, out.RasterCount))
        return out, tmp_path
