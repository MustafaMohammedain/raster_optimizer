"""Raster inspector, general GIS diagnostics, COG validator, band statistics,
quick-look thumbnails (including safe subsampled fast preview for huge rasters),
and vector info.

Runs inside the GDAL engine subprocess (``gdal`` is injected by ``rasteropt.worker``).
"""
import math
import os

gdal = None     # injected by rasteropt.worker

POLYGON_TYPES = (3, 6, 7, 10, 12, 15)   # Polygon, MultiPolygon, GeometryCollection,
#                                         CurvePolygon, MultiSurface, PolyhedralSurface

THUMB_MAX_FULLRES_PX = 64e6   # without overviews, auto-preview rasters up to 64 MP

_INT_DTYPE_RANGES = {
    'Byte': (0, 255),
    'Int8': (-128, 127),
    'UInt16': (0, 65535),
    'Int16': (-32768, 32767),
    'UInt32': (0, 4294967295),
    'Int32': (-2147483648, 2147483647),
    'UInt64': (0, 18446744073709551615),
    'Int64': (-9223372036854775808, 9223372036854775807),
}


def out_of_range_nodata_note(bands):
    """Return a gis_notes warning dict if any integer band's NoData falls outside its dtype range."""
    bad = []
    for b in bands or ():
        dtype = b.get('dtype')
        bounds = _INT_DTYPE_RANGES.get(dtype)
        nd = b.get('nodata')
        if not bounds or nd is None or isinstance(nd, bool) or not isinstance(nd, (int, float)):
            continue
        if not math.isfinite(nd):
            continue
        lo, hi = bounds
        if nd < lo or nd > hi:
            bad.append((b.get('band', '?'), dtype, nd, lo, hi))
    if not bad:
        return None
    _, dtype, nd, lo, hi = bad[0]
    nd_str = str(int(nd)) if nd == int(nd) else '{:g}'.format(nd)
    band_lbl = 'Band {}'.format(bad[0][0]) if len(bad) == 1 else 'Bands {}'.format(', '.join(str(x[0]) for x in bad))
    return dict(
        lvl='warn',
        label='Out-of-range NoData value',
        detail='{} NoData ({}) is outside {} range ({}..{}); pixels cannot hold this value'.format(
            band_lbl, nd_str, dtype, lo, hi
        ),
    )


class InspectError(Exception):
    pass


def _json_num(v):
    """NaN / inf are not valid JSON - send them as text."""
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    return v


def _ghost_header(head):
    """Parse the GDAL COG 'ghost' structural metadata near the file start."""
    key = b'GDAL_STRUCTURAL_METADATA_SIZE='
    i = head.find(key)
    if i < 0:
        return None
    try:
        size = int(head[i + len(key):i + len(key) + 6])
    except ValueError:
        size = 0
    start = head.find(b'\n', i) + 1
    text = head[start:start + size].decode('latin-1', 'replace')
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition('=')
        if sep and k.strip():
            out[k.strip()] = v.strip()
    return out


def _tiff_ifds(path, max_ifds=128):
    """Layout of every IFD of a TIFF / BigTIFF file: list of dicts
    ``{w, h, tiled, subfile}`` read from the TIFF tags themselves (TileWidth
    present = tiled).  None if the file is not a readable TIFF."""
    import struct
    out = []
    try:
        with open(path, 'rb') as fh:
            hdr = fh.read(16)
            if hdr[:2] == b'II':
                e = '<'
            elif hdr[:2] == b'MM':
                e = '>'
            else:
                return None
            magic = struct.unpack(e + 'H', hdr[2:4])[0]
            if magic == 42:
                big, off = False, struct.unpack(e + 'I', hdr[4:8])[0]
            elif magic == 43:
                big, off = True, struct.unpack(e + 'Q', hdr[8:16])[0]
            else:
                return None
            seen = set()
            while off and off not in seen and len(out) < max_ifds:
                seen.add(off)
                fh.seek(off)
                if big:
                    n = struct.unpack(e + 'Q', fh.read(8))[0]
                    esz = 20
                else:
                    n = struct.unpack(e + 'H', fh.read(2))[0]
                    esz = 12
                if n > 4096:
                    break
                data = fh.read(n * esz)
                tags = {}
                for i in range(n):
                    ent = data[i * esz:(i + 1) * esz]
                    if len(ent) < esz:
                        break
                    tag, typ = struct.unpack(e + 'HH', ent[:4])
                    if tag not in (254, 256, 257, 322):
                        continue
                    val = ent[12:20] if big else ent[8:12]
                    if typ == 3:
                        tags[tag] = struct.unpack(e + 'H', val[:2])[0]
                    elif typ == 4:
                        tags[tag] = struct.unpack(e + 'I', val[:4])[0]
                    elif typ == 16 and big:
                        tags[tag] = struct.unpack(e + 'Q', val[:8])[0]
                nxt = fh.read(8 if big else 4)
                off = struct.unpack(e + ('Q' if big else 'I'), nxt)[0] if len(nxt) == (8 if big else 4) else 0
                out.append(dict(w=tags.get(256), h=tags.get(257), tiled=322 in tags, subfile=tags.get(254, 0)))
    except (OSError, struct.error, ValueError):
        return None
    return out or None


def _looks_tiled(bx, by, w):
    """Fallback when the TIFF tags cannot be read: strips span the full width
    (and are rarely square); a tile column narrower than the image, or a
    square block as wide as the image, means tiles."""
    return bx != w or (by == bx and bx % 16 == 0)


class _KeepAuxXml:
    """Leave a raster's ``.aux.xml`` side file exactly as it was.

    The inspector reads .aux.xml files (CRS, geotransform and NoData may be
    stored only there), but GDAL also SAVES statistics and histograms that
    are computed on a dataset into that file when the dataset is closed -
    even through a VRT.  The previous content is put back (or a new file
    removed) once the work is done and the dataset closed."""

    def __init__(self, path):
        self.aux = str(path) + '.aux.xml'
        self.before = None
        self.times = None

    def __enter__(self):
        try:
            with open(self.aux, 'rb') as fh:
                self.before = fh.read()
            st = os.stat(self.aux)
            self.times = (st.st_atime, st.st_mtime)
        except OSError:
            self.before = None
        return self

    def __exit__(self, *exc):
        try:
            if self.before is None:
                if os.path.exists(self.aux):
                    os.remove(self.aux)
            else:
                with open(self.aux, 'rb') as fh:
                    now = fh.read()
                if now != self.before:
                    with open(self.aux, 'wb') as fh:
                        fh.write(self.before)
                    os.utime(self.aux, self.times)
        except OSError:
            pass
        return False


def _extent_to_wgs84(srs, extent):
    """Transform [minx, miny, maxx, maxy] to WGS84 [minLon, minLat, maxLon, maxLat]."""
    if srs is None or not extent or len(extent) != 4:
        return None
    try:
        from osgeo import osr
        src = srs.Clone()
        if hasattr(osr, 'OAMS_TRADITIONAL_GIS_ORDER'):
            src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        dst = osr.SpatialReference()
        dst.ImportFromEPSG(4326)
        if hasattr(osr, 'OAMS_TRADITIONAL_GIS_ORDER'):
            dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if src.IsSame(dst):
            return [round(float(v), 6) for v in extent]
        ct = osr.CoordinateTransformation(src, dst)
        minx, miny, maxx, maxy = extent
        corners = [
            (minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy),
            ((minx + maxx) * 0.5, miny), ((minx + maxx) * 0.5, maxy),
            (minx, (miny + maxy) * 0.5), (maxx, (miny + maxy) * 0.5),
        ]
        lons, lats = [], []
        for x, y in corners:
            pt = ct.TransformPoint(x, y)
            if math.isfinite(pt[0]) and math.isfinite(pt[1]):
                lons.append(pt[0])
                lats.append(pt[1])
        if lons and lats:
            return [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)]
    except Exception:
        return None
    return None


def inspect_raster(path):
    """See _inspect_raster; any .aux.xml next to the file is left unchanged."""
    with _KeepAuxXml(path):
        return _inspect_raster(path)


def _inspect_raster(path):
    """Collect general GIS properties, georeferencing, storage, metadata, and COG facts."""
    info = dict(path=path, file=os.path.basename(path), ok=False)
    try:
        ds = gdal.Open(path, gdal.GA_ReadOnly)
    except Exception as exc:
        info['error'] = str(exc)
        return info
    if ds is None:
        info['error'] = 'Could not open: {}'.format(path)
        return info

    drv = ds.GetDriver()
    w, h, nb = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    info.update(ok=True, driver=drv.LongName, driver_short=drv.ShortName,
                width=w, height=h, bands=nb)
    try:
        info['size_bytes'] = os.path.getsize(path)
    except OSError:
        info['size_bytes'] = None

    # ── georeferencing ────────────────────────────────────────────────────────
    srs = ds.GetSpatialRef()
    if srs is not None:
        info['crs'] = srs.GetName()
        info['proj_type'] = 'Projected' if srs.IsProjected() else ('Geographic' if srs.IsGeographic() else 'Local')
        try:
            info['datum'] = srs.GetAttrValue('DATUM') or None
        except Exception:
            info['datum'] = None
        try:
            srs.AutoIdentifyEPSG()
        except Exception:
            pass
        code = srs.GetAuthorityCode(None)
        info['epsg'] = '{}:{}'.format(srs.GetAuthorityName(None) or 'EPSG', code) if code else None
        info['units'] = srs.GetLinearUnitsName() if srs.IsProjected() else 'degree'
        try:
            info['wkt'] = srs.ExportToPrettyWkt() or srs.ExportToWkt()
        except Exception:
            info['wkt'] = None
    else:
        info['proj_type'] = 'None'

    gt = ds.GetGeoTransform(can_return_null=True)
    if gt:
        px, py = abs(gt[1]), abs(gt[5])
        info['pixel_size'] = [gt[1], py]
        info['rotated'] = bool(gt[2] or gt[4])
        info['non_square_px'] = bool(px > 0 and py > 0 and abs(px - py) > 1e-4 * max(px, py))
        xs = [gt[0], gt[0] + w * gt[1] + h * gt[2]]
        ys = [gt[3], gt[3] + w * gt[4] + h * gt[5]]
        extent = [min(xs), min(ys), max(xs), max(ys)]
        info['extent'] = extent
        wgs = _extent_to_wgs84(srs, extent)
        if wgs:
            info['extent_wgs84'] = wgs
        try:
            if srs is not None and srs.IsProjected():
                to_m = float(srs.GetLinearUnits() or 1.0)
                area_m2 = abs((extent[2] - extent[0]) * (extent[3] - extent[1])) * (to_m ** 2)
                info['area_sqkm'] = round(area_m2 / 1e6, 4)
            elif wgs:
                mid_lat = math.radians((wgs[1] + wgs[3]) * 0.5)
                dx_km = abs(wgs[2] - wgs[0]) * 111.32 * max(0.01, math.cos(mid_lat))
                dy_km = abs(wgs[3] - wgs[1]) * 110.574
                info['area_sqkm'] = round(dx_km * dy_km, 4)
        except Exception:
            pass

    # ── metadata & storage ────────────────────────────────────────────────────
    st = ds.GetMetadata('IMAGE_STRUCTURE') or {}
    default_md = ds.GetMetadata() or {}
    info['area_or_point'] = default_md.get('AREA_OR_POINT')
    info['compression'] = st.get('COMPRESSION')
    info['interleave'] = st.get('INTERLEAVE')
    info['predictor'] = st.get('PREDICTOR')
    info['quality'] = st.get('JPEG_QUALITY') or st.get('QUALITY')
    info['photometric'] = st.get('PHOTOMETRIC')
    info['max_z_error'] = st.get('MAX_Z_ERROR')   # LERC error tolerance, when GDAL exposes it on read

    # Clean metadata summary (capped so huge XML tags never bloat JSON)
    md_clean = {}
    for k, v in list(default_md.items())[:40]:
        sv = str(v)
        md_clean[str(k)] = sv if len(sv) <= 240 else sv[:237] + '...'
    info['metadata'] = md_clean
    info['image_structure'] = {str(k): str(v) for k, v in st.items()}
    info['has_rpc'] = bool(ds.GetMetadata('RPC'))
    info['has_exif'] = any(str(k).startswith('EXIF_') for k in default_md)

    head = b''
    try:
        with open(path, 'rb') as fh:
            head = fh.read(4096)
    except OSError:
        pass
    if head[:4] in (b'II*\x00', b'MM\x00*'):
        info['tiff'] = 'Classic TIFF'
    elif head[:4] in (b'II+\x00', b'MM\x00+'):
        info['tiff'] = 'BigTIFF'
    ghost = _ghost_header(head)
    info['ghost'] = ghost

    files = ds.GetFileList() or []
    side = [f for f in files[1:]]
    info['side_files'] = [os.path.basename(f) for f in side]
    external_ovr = any(f.lower().endswith('.ovr') for f in side)
    info['external_ovr'] = external_ovr

    # ── bands / overviews ─────────────────────────────────────────────────────
    # Tiled or stripped is read from the TIFF tags (a tiled image exactly one
    # tile wide has the same block size as a strip, so sizes alone can't tell).
    ifds = _tiff_ifds(path) if drv.ShortName == 'GTiff' else None
    if ifds and external_ovr:
        ifds = ifds + (_tiff_ifds(path + '.ovr') or [])
    main_tiled = ifds[0]['tiled'] if ifds else None
    ovr_tiled = {}
    for d in (ifds or [])[1:]:
        if not d['subfile'] & 4 and d['w'] and d['h']:          # not a mask IFD
            ovr_tiled.setdefault((d['w'], d['h']), d['tiled'])
    bands = []
    for i in range(1, nb + 1):
        b = ds.GetRasterBand(i)
        bx, by = b.GetBlockSize()
        ovrs = []
        for o in range(b.GetOverviewCount()):
            ov = b.GetOverview(o)
            if ov is None:
                continue
            obx, oby = ov.GetBlockSize()
            otiled = ovr_tiled.get((ov.XSize, ov.YSize))
            ovrs.append(dict(w=ov.XSize, h=ov.YSize, block='{}x{}'.format(obx, oby),
                             tiled=otiled if otiled is not None else _looks_tiled(obx, oby, ov.XSize),
                             factor=round(w / float(ov.XSize)) if ov.XSize else None))
        ct = b.GetColorTable()
        scale = b.GetScale()
        offset = b.GetOffset()
        bands.append(dict(
            index=i, dtype=gdal.GetDataTypeName(b.DataType),
            bit_depth=gdal.GetDataTypeSize(b.DataType),
            colorinterp=gdal.GetColorInterpretationName(b.GetColorInterpretation()),
            block='{}x{}'.format(bx, by), block_w=bx, block_h=by,
            tiled=main_tiled if main_tiled is not None else _looks_tiled(bx, by, w),
            nodata=_json_num(b.GetNoDataValue()),
            unit=b.GetUnitType() or None,
            scale=scale if (scale is not None and scale != 1.0) else None,
            offset=offset if (offset is not None and offset != 0.0) else None,
            color_table_count=ct.GetCount() if ct is not None else 0,
            overviews=ovrs))
    info['bands_detail'] = bands
    b1 = bands[0] if bands else None

    if nb:
        flags = ds.GetRasterBand(1).GetMaskFlags()
        if flags & gdal.GMF_ALPHA:
            info['mask'] = 'Alpha band'
        elif flags & gdal.GMF_NODATA:
            info['mask'] = 'NoData value'
        elif flags & gdal.GMF_PER_DATASET:
            info['mask'] = 'Internal/external mask band'
        else:
            info['mask'] = 'None (all pixels valid)'

    # ── convenience fields (used by the queue / optimizer UI) ─────────────────
    if nb:
        rb1 = ds.GetRasterBand(1)
        info['dtype'] = gdal.GetDataTypeName(rb1.DataType)
        info['bit_depth'] = gdal.GetDataTypeSize(rb1.DataType)
        raw_bytes = w * h * nb * max(1, gdal.GetDataTypeSize(rb1.DataType) // 8)
        info['raw_bytes'] = raw_bytes
        if info.get('size_bytes') and raw_bytes:
            info['compression_ratio'] = round(raw_bytes / float(info['size_bytes']), 2)
        info['block'] = bands[0]['block']
        info['tiled'] = bands[0]['tiled']
        info['tile_count'] = (
            math.ceil(w / float(max(1, bands[0]['block_w'])))
            * math.ceil(h / float(max(1, bands[0]['block_h'])))
        )
        info['overviews'] = len(bands[0]['overviews'])
        info['has_color_table'] = (rb1.GetColorTable() is not None or
                                   rb1.GetColorInterpretation() == gdal.GCI_PaletteIndex)
        info['has_alpha'] = any(b['colorinterp'] == 'Alpha' for b in bands)
        info['alpha_last'] = bands[-1]['colorinterp'] == 'Alpha'
        # marked alpha, but most values neither 0 nor 255: likely data (e.g. NIR)
        from . import verify
        info['alpha_suspect'] = bool(info['alpha_last'] and verify.alpha_looks_like_data(ds))
        nbits_md = (rb1.GetMetadata('IMAGE_STRUCTURE') or {}).get('NBITS')
        info['nbits'] = int(nbits_md) if (nbits_md and str(nbits_md).isdigit()) else None
        info['nodata'] = bands[0]['nodata']

    # ── general GIS health / sanity diagnostics (independent of COG) ──────────
    gis_notes = []
    if not info.get('crs') or not gt:
        gis_notes.append(dict(lvl='warn', label='Georeferencing incomplete',
                              detail='Missing CRS' if gt else ('Missing geotransform' if info.get('crs') else 'No CRS or geotransform attached')))
    if info.get('non_square_px'):
        gis_notes.append(dict(lvl='warn', label='Non-square pixels',
                              detail='X ({:g}) and Y ({:g}) pixel sizes differ'.format(abs(gt[1]), abs(gt[5]))))
    if info.get('rotated'):
        gis_notes.append(dict(lvl='info', label='Rotated geotransform',
                              detail='Raster grid is rotated/skewed relative to CRS north'))
    if info.get('area_or_point') == 'Point':
        gis_notes.append(dict(lvl='info', label='Pixel-as-Point alignment',
                              detail='AREA_OR_POINT=Point (values represent cell centers — common in DEMs)'))
    # LERC fit: available in this GDAL build, and a data type LERC suits
    # (non-Byte, non-palette: DEMs, scientific grids) - same rule as bench.py.
    _gtiff_drv = gdal.GetDriverByName('GTiff')
    _lerc_ok = 'LERC' in ((_gtiff_drv.GetMetadataItem('DMD_CREATIONOPTIONLIST') or '') if _gtiff_drv else '')
    _lerc_fit = _lerc_ok and info.get('dtype') != 'Byte' and not info.get('has_color_table')
    _comp_up = str(info.get('compression') or '').upper()
    if not info.get('compression') and (info.get('raw_bytes') or 0) > 10 * 1024 * 1024:
        if _lerc_fit:
            detail = ('No compression applied; for this data type LERC_ZSTD (lossless at MAX_Z_ERROR=0) '
                      'usually beats generic codecs on elevation/scientific rasters, or use ZSTD/DEFLATE')
        else:
            detail = 'No compression applied; lossless ZSTD or DEFLATE can substantially shrink disk footprint'
        gis_notes.append(dict(lvl='warn', label='Uncompressed raster', detail=detail))
    elif _lerc_fit and _comp_up in ('DEFLATE', 'ZSTD', 'LZW'):
        gis_notes.append(dict(lvl='info', label='LERC may compress this better',
                              detail='{} is a generic codec; LERC_ZSTD is often smaller for elevation/scientific '
                                     'data (lossless at MAX_Z_ERROR=0, or set a tolerance such as 0.01 units '
                                     'for more)'.format(_comp_up)))
    if info.get('dtype') in ('Float32', 'Float64') and info.get('nodata') is None and not info.get('has_alpha'):
        gis_notes.append(dict(lvl='info', label='No NoData value set',
                              detail='Floating-point raster has no explicit NoData value'))
    nodata_warn = out_of_range_nodata_note(bands)
    if nodata_warn:
        gis_notes.append(nodata_warn)
    if info.get('side_files'):
        gis_notes.append(dict(lvl='info', label='Sidecar files attached',
                              detail='{} — keep alongside main file or embed via Optimize'.format(', '.join(info['side_files'][:4]))))
    if not gis_notes:
        gis_notes.append(dict(lvl='ok', label='No structural issues detected',
                              detail='Georeferencing, pixel geometry, and metadata look clean'))
    info['gis_notes'] = gis_notes

    # ── COG validation: official GDAL validator when available ───────────────
    errors, warnings, details, validator = [], [], {}, None
    if drv.ShortName == 'GTiff':
        try:
            from osgeo_utils.samples.validate_cloud_optimized_geotiff import validate
            validator = 'GDAL validate_cloud_optimized_geotiff'
            try:
                warnings, errors, details = validate(ds, full_check=False)
            except Exception as exc:
                errors = [str(exc)]
        except ImportError:
            validator = None
    ifd_offsets = (details or {}).get('ifd_offsets') or {}
    info['header_bytes'] = max(ifd_offsets.values()) if ifd_offsets else None

    # ── COG checklist ─────────────────────────────────────────────────────────
    checks = []

    def add(key, label, status, detail=''):
        checks.append(dict(key=key, label=label, status=status, detail=detail))

    is_tiff = drv.ShortName == 'GTiff'
    add('format', 'GeoTIFF container', 'ok' if is_tiff else 'fail',
        drv.LongName + ('  ({})'.format(info['tiff']) if info.get('tiff') else ''))

    if b1:
        typical = b1['block_w'] in (256, 512, 1024, 2048) and b1['block_h'] == b1['block_w']
        if b1['tiled']:
            add('tiling', 'Internal tiling', 'ok',
                '{} blocks{}'.format(b1['block'], '' if typical else '  (256-2048 px squares are typical)'))
        else:
            add('tiling', 'Internal tiling', 'fail',
                'Stripped layout ({}): a reader must fetch whole rows'.format(b1['block']))

        ovrs = b1['overviews']
        tile_ref = max(b1['block_w'], 256) if b1['tiled'] else 512
        needs_ovr = max(w, h) > tile_ref
        if ovrs:
            sm = ovrs[-1]
            add('ovr', 'Overviews (pyramid)', 'warn' if external_ovr else 'ok',
                '{} levels, down to {}x{}{}'.format(len(ovrs), sm['w'], sm['h'],
                                                    ' - but in an external .ovr' if external_ovr else ''))
            add('ovr_internal', 'Overviews stored inside the file',
                'fail' if external_ovr else 'ok',
                'External .ovr side file - HTTP/cloud readers will not see it'
                if external_ovr else 'Internal')
            if not all(o['tiled'] for o in ovrs):
                add('ovr_tiled', 'Overviews tiled', 'fail', 'Some overview levels are stripped')
            if max(sm['w'], sm['h']) > 2 * tile_ref:
                add('ovr_depth', 'Pyramid depth', 'warn',
                    'Smallest level {}x{} is larger than ~one tile; zoomed-out views '
                    'still read many tiles'.format(sm['w'], sm['h']))
        elif needs_ovr:
            add('ovr', 'Overviews (pyramid)', 'fail',
                'None - every zoomed-out view reads the full-resolution data')
        else:
            add('ovr', 'Overviews (pyramid)', 'ok', 'Not needed - raster fits in about one tile')

    comp = info['compression']
    if comp:
        extra = []
        if info['predictor'] and info['predictor'] != '1':
            extra.append('predictor {}'.format(info['predictor']))
        if info.get('quality'):
            extra.append('quality {}'.format(info['quality']))
        if str(comp).upper().startswith('LERC'):
            mze = info.get('max_z_error')
            try:
                mze_f = float(mze) if mze not in (None, '') else None
            except (TypeError, ValueError):
                mze_f = None
            if mze_f is not None and mze_f > 0:
                extra.append('max Z error {:g} - error-bounded (lossy)'.format(mze_f))
            elif mze_f == 0:
                extra.append('MAX_Z_ERROR=0 - lossless')
            else:
                extra.append('lossless at MAX_Z_ERROR=0, else error-bounded')
        add('compression', 'Compression', 'ok',
            comp + ('  ({})'.format(', '.join(extra)) if extra else ''))
    else:
        add('compression', 'Compression', 'warn',
            'Uncompressed - valid, but larger files and slower transfers')

    if is_tiff:
        if ghost and ghost.get('LAYOUT') == 'IFDS_BEFORE_DATA':
            add('ghost', 'COG layout declared (ghost header)', 'ok',
                'LAYOUT=IFDS_BEFORE_DATA, BLOCK_ORDER={}'.format(ghost.get('BLOCK_ORDER', '?')))
        else:
            add('ghost', 'COG layout declared (ghost header)', 'info',
                'Not present - file was not written by the GDAL COG driver (optional)')
        if ghost and ghost.get('KNOWN_INCOMPATIBLE_EDITION') == 'YES':
            add('edited', 'Unmodified since COG creation', 'fail',
                'KNOWN_INCOMPATIBLE_EDITION=YES - edited in place, layout no longer guaranteed')
        if validator:
            if errors:
                add('validator', 'Byte layout (GDAL validator)', 'fail', errors[0])
            elif warnings:
                add('validator', 'Byte layout (GDAL validator)', 'warn', warnings[0])
            else:
                hb = info['header_bytes']
                add('validator', 'Byte layout (GDAL validator)', 'ok',
                    'IFDs before data, tiles ordered for range requests' +
                    ('; all headers in first {:.1f} KB'.format(hb / 1024.0) if hb else ''))
        else:
            add('validator', 'Byte layout (GDAL validator)', 'info',
                'osgeo_utils not installed in this GDAL - layout not verified')

    if info.get('crs') and gt:
        add('georef', 'Georeferencing', 'ok', info.get('epsg') or info['crs'])
    else:
        add('georef', 'Georeferencing', 'warn',
            'Missing CRS' if gt else
            'Missing geotransform' if info.get('crs') else 'No CRS and no geotransform')

    if nb:
        add('mask', 'Transparency / NoData', 'info', info.get('mask', ''))

    fails = [c for c in checks if c['status'] == 'fail']
    info['checks'] = checks
    info['cog'] = dict(
        valid=is_tiff and not fails and not errors,
        verified=bool(validator),
        validator=validator, errors=errors, warnings=warnings,
        details={k: v for k, v in (details or {}).items() if k in ('ifd_offsets', 'data_offsets')})
    ds = None
    return info


def band_stats(path, approx=True):
    """See _band_stats; statistics are not saved into the file's .aux.xml."""
    with _KeepAuxXml(path):
        return _band_stats(path, approx)


def _band_stats(path, approx=True):
    """Compute per-band min/max/mean/stddev, valid pixel %, and 32-bin histogram."""
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise InspectError('Could not open: {}'.format(path))
    nb = ds.RasterCount
    total_px = max(1, ds.RasterXSize * ds.RasterYSize)
    bands = []
    for i in range(1, min(nb, 16) + 1):
        b = ds.GetRasterBand(i)
        row = dict(
            index=i,
            dtype=gdal.GetDataTypeName(b.DataType),
            colorinterp=gdal.GetColorInterpretationName(b.GetColorInterpretation()),
            nodata=_json_num(b.GetNoDataValue()),
        )
        try:
            mn, mx, mean, sd = b.ComputeStatistics(bool(approx))
            row.update(min=_json_num(round(mn, 4)), max=_json_num(round(mx, 4)),
                       mean=_json_num(round(mean, 4)), stddev=_json_num(round(sd, 4)))
            if math.isfinite(mn) and math.isfinite(mx) and mx > mn:
                # include_out_of_range=1: pixels equal to the maximum fall just past
                # the last bucket edge and would otherwise not be counted at all
                # (min / max are the real extremes, so nothing else is out of range)
                hist = b.GetHistogram(float(mn), float(mx), 32, include_out_of_range=1,
                                      approx_ok=1 if approx else 0)
                row['hist'] = [int(v) for v in (hist or [])]
                if not approx and hist:
                    row['valid_pct'] = round(min(100.0, 100.0 * sum(hist) / float(total_px)), 1)
            elif math.isfinite(mn):
                row['hist'] = [1]
        except Exception as exc:
            row['error'] = str(exc)
        bands.append(row)
    b = ds = None
    return dict(path=path, approx=bool(approx), total_bands=nb, bands=bands)


def thumb_should_use_mask(alpha, has_palette, mask_flags, has_nodata, gmf_all_valid=1, gmf_per_dataset=2, gmf_nodata=8):
    """Return True when quick-look preview generation should append an alpha/mask band."""
    if alpha or has_palette:
        return False
    if mask_flags is not None:
        return False if (mask_flags & gmf_all_valid) else bool(mask_flags & (gmf_per_dataset | gmf_nodata))
    return bool(has_nodata)


def make_thumb(path, size=640, force=False):
    """See _make_thumb; statistics are not saved into the file's .aux.xml."""
    with _KeepAuxXml(path):
        return _make_thumb(path, size, force)


def _make_thumb(path, size=640, force=False):
    """PNG quicklook (base64).

    - With overviews or <= 64 MP: smooth average-resampled preview.
    - Without overviews and > 64 MP:
        * force=False -> returns needs_confirm=True so huge files never stall on click.
        * force=True  -> fast nearest-neighbor subsampled preview skipping unneeded blocks.
    """
    import base64
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise InspectError('Could not open: {}'.format(path))
    nb, w, h = ds.RasterCount, ds.RasterXSize, ds.RasterYSize
    if not nb:
        raise InspectError('No raster bands')
    b1 = ds.GetRasterBand(1)
    has_ovr = b1.GetOverviewCount() > 0
    is_huge_no_ovr = (not has_ovr) and (w * h > THUMB_MAX_FULLRES_PX)
    if is_huge_no_ovr and not force:
        try:
            sz = os.path.getsize(path)
        except OSError:
            sz = 0
        ds = None
        return dict(
            needs_confirm=True,
            width=w, height=h,
            megapixels=round(w * h / 1e6, 1),
            size_bytes=sz,
            reason='Large raster ({}x{}, {:.0f} MP) has no overviews.'.format(w, h, w * h / 1e6),
        )

    interp = [ds.GetRasterBand(i).GetColorInterpretation() for i in range(1, nb + 1)]
    alpha = interp.index(gdal.GCI_AlphaBand) + 1 if gdal.GCI_AlphaBand in interp else None
    color = [i for i in range(1, nb + 1) if i != alpha]
    bands = color[:3] if len(color) >= 3 else color[:1]
    has_palette = (len(bands) == 1 and ds.GetRasterBand(bands[0]).GetColorTable() is not None)
    scale, use_mask = [], False
    for i in bands:
        b = ds.GetRasterBand(i)
        if b.DataType == gdal.GDT_Byte:
            scale.append([0, 255, 0, 255])
        else:
            mn, mx, mean, sd = b.ComputeStatistics(True)
            lo, hi = max(mn, mean - 2.5 * sd), min(mx, mean + 2.5 * sd)
            scale.append([lo, hi if hi > lo else lo + 1, 0, 255])
        if thumb_should_use_mask(
            alpha,
            has_palette,
            b.GetMaskFlags(),
            b.GetNoDataValue() is not None,
            gdal.GMF_ALL_VALID,
            gdal.GMF_PER_DATASET,
            gdal.GMF_NODATA,
        ):
            use_mask = True
    band_args = [str(i) for i in bands]
    if alpha or use_mask:
        band_args.append(str(alpha) if alpha else 'mask')
        scale.append([0, 255, 0, 255])
    tw = max(1, min(size, w))
    th = max(1, int(round(tw * h / float(w))))
    if th > size:
        th, tw = size, max(1, int(round(size * w / float(h))))
    mem = '/vsimem/cog_thumb_{}.png'.format(os.getpid())
    resample_alg = 'nearest' if is_huge_no_ovr else 'average'
    gdal.Translate(mem, ds, options=[a for n in band_args for a in ('-b', n)],
                   format='PNG', width=tw, height=th,
                   outputType=gdal.GDT_Byte, scaleParams=scale,
                   resampleAlg=resample_alg)
    f = gdal.VSIFOpenL(mem, 'rb')
    gdal.VSIFSeekL(f, 0, 2)
    n = gdal.VSIFTellL(f)
    gdal.VSIFSeekL(f, 0, 0)
    data = gdal.VSIFReadL(1, n, f)
    gdal.VSIFCloseL(f)
    gdal.Unlink(mem)
    source = 'overviews' if has_ovr else ('subsampled' if is_huge_no_ovr else 'fullres')
    out = dict(png=base64.b64encode(data).decode('ascii'), w=tw, h=th,
               source=source, subsampled=bool(is_huge_no_ovr))
    b = ds.GetRasterBand(bands[0])
    if len(color) < 3 and b.DataType != gdal.GDT_Byte and b.GetColorTable() is None:
        out.update(ramp=True, lo=scale[0][0], hi=scale[0][1], unit=b.GetUnitType() or '')
    ds = None
    return out


def vector_info(path):
    """Layers of a vector file (for the clip-mask picker)."""
    from osgeo import ogr
    ogr.UseExceptions()
    ds = ogr.Open(path)
    if ds is None:
        raise InspectError('not a readable vector dataset')
    layers = []
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayer(i)
        srs = lyr.GetSpatialRef()
        epsg = None
        if srs is not None:
            try:
                srs.AutoIdentifyEPSG()
            except Exception:
                pass
            code = srs.GetAuthorityCode(None)
            epsg = '{}:{}'.format(srs.GetAuthorityName(None) or 'EPSG', code) if code else srs.GetName()
        gtype = ogr.GT_Flatten(lyr.GetGeomType())
        layers.append(dict(
            name=lyr.GetName(),
            count=lyr.GetFeatureCount(),
            geom=ogr.GeometryTypeToName(lyr.GetGeomType()),
            polygon=gtype in POLYGON_TYPES or gtype == ogr.wkbUnknown,
            epsg=epsg,
        ))
    ds = None
    return dict(layers=layers)


def _norm_srs(srs):
    from osgeo import osr
    if srs is None:
        return None
    out = srs.Clone()
    if hasattr(osr, 'OAMS_TRADITIONAL_GIS_ORDER'):
        out.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return out


def _bbox_geom(minx, miny, maxx, maxy):
    from osgeo import ogr
    ring = ogr.Geometry(ogr.wkbLinearRing)
    ring.AddPoint(minx, miny)
    ring.AddPoint(maxx, miny)
    ring.AddPoint(maxx, maxy)
    ring.AddPoint(minx, maxy)
    ring.AddPoint(minx, miny)
    poly = ogr.Geometry(ogr.wkbPolygon)
    poly.AddGeometry(ring)
    return poly


def check_clip_bounds(paths, clip_path, clip_layer='', clip_where=''):
    """Check whether each queued raster intersects the clip vector polygon (no map needed)."""
    from osgeo import ogr, osr
    ogr.UseExceptions()
    vds = ogr.Open(clip_path)
    if vds is None:
        raise InspectError('Could not open clip vector: {}'.format(clip_path))
    lyr = None
    if clip_layer:
        lyr = vds.GetLayerByName(clip_layer)
    if lyr is None:
        for i in range(vds.GetLayerCount()):
            cand = vds.GetLayer(i)
            gt = ogr.GT_Flatten(cand.GetGeomType())
            if gt in POLYGON_TYPES or gt == ogr.wkbUnknown:
                lyr = cand
                break
        if lyr is None and vds.GetLayerCount():
            lyr = vds.GetLayer(0)
    if lyr is None:
        vds = None
        raise InspectError('No layers found in clip vector.')

    if clip_where and clip_where.strip():
        try:
            lyr.SetAttributeFilter(clip_where.strip())
        except Exception as exc:
            vds = None
            raise InspectError('Invalid SQL filter: {}'.format(exc))

    clip_srs = _norm_srs(lyr.GetSpatialRef())
    feat_count = lyr.GetFeatureCount()
    if feat_count <= 0:
        vds = None
        raise InspectError('Clip vector has 0 matching features.')

    # Build polygon geometry union (cap at 2000 features; fallback to layer envelope)
    clip_geom = None
    if feat_count <= 2000:
        mp = ogr.Geometry(ogr.wkbMultiPolygon)
        lyr.ResetReading()
        for feat in lyr:
            g = feat.GetGeometryRef()
            if g is None or g.IsEmpty():
                continue
            gtype = ogr.GT_Flatten(g.GetGeometryType())
            if gtype == ogr.wkbPolygon:
                mp.AddGeometry(g)
            elif gtype == ogr.wkbMultiPolygon:
                for k in range(g.GetGeometryCount()):
                    mp.AddGeometry(g.GetGeometryRef(k))
            else:
                env = g.GetEnvelope()
                mp.AddGeometry(_bbox_geom(env[0], env[2], env[1], env[3]))
        if mp.GetGeometryCount() > 0:
            try:
                clip_geom = mp.UnionCascaded() if mp.GetGeometryCount() > 1 else mp.GetGeometryRef(0).Clone()
            except Exception:
                clip_geom = mp
    if clip_geom is None:
        env = lyr.GetExtent()
        clip_geom = _bbox_geom(env[0], env[2], env[1], env[3])

    lyr_name = lyr.GetName()
    vds = None

    summary = dict(total=0, inside=0, overlap=0, outside=0, no_crs=0)
    results = []
    for p in paths or []:
        summary['total'] += 1
        rec = dict(path=p, file=os.path.basename(p), status='no_crs', overlap_pct=None, detail='')
        try:
            ds = gdal.Open(p, gdal.GA_ReadOnly)
            if ds is None:
                rec.update(status='no_crs', detail='Could not open raster')
                summary['no_crs'] += 1
                results.append(rec)
                continue
            gt = ds.GetGeoTransform(can_return_null=True)
            rsrs = _norm_srs(ds.GetSpatialRef())
            w, h = ds.RasterXSize, ds.RasterYSize
            ds = None
            if not gt or rsrs is None or clip_srs is None:
                rec.update(status='no_crs', detail='Missing CRS or geotransform — spatial bounds cannot be verified')
                summary['no_crs'] += 1
                results.append(rec)
                continue

            xs = [gt[0], gt[0] + w * gt[1] + h * gt[2]]
            ys = [gt[3], gt[3] + w * gt[4] + h * gt[5]]
            rpoly = _bbox_geom(min(xs), min(ys), max(xs), max(ys))
            if not rsrs.IsSame(clip_srs):
                ct = osr.CoordinateTransformation(rsrs, clip_srs)
                rpoly.Transform(ct)

            if not rpoly.Intersects(clip_geom):
                rec.update(status='outside', overlap_pct=0.0,
                           detail='Out of bounds — does not intersect clip polygon (0% overlap)')
                summary['outside'] += 1
            else:
                r_area = max(1e-12, rpoly.GetArea())
                try:
                    inter = rpoly.Intersection(clip_geom)
                    pct = min(100.0, max(0.0, round(100.0 * inter.GetArea() / r_area, 1)))
                except Exception:
                    pct = 50.0
                if pct >= 99.5:
                    rec.update(status='inside', overlap_pct=100.0, detail='Fully inside clip polygon')
                    summary['inside'] += 1
                elif pct <= 0.0:
                    rec.update(status='outside', overlap_pct=0.0,
                               detail='Touches clip boundary only (0% area overlap)')
                    summary['outside'] += 1
                else:
                    rec.update(status='overlap', overlap_pct=pct,
                               detail='Partial overlap (~{:.0f}% inside clip polygon)'.format(pct))
                    summary['overlap'] += 1
        except Exception as exc:
            rec.update(status='no_crs', detail='Bounds check error: {}'.format(exc))
            summary['no_crs'] += 1
        results.append(rec)

    return dict(ok=True, clip_layer=lyr_name, feature_count=feat_count, summary=summary, results=results)


def dry_run_estimate(cfg):
    """Fast pre-batch sample dry-run encoding a 512x512 center window per raster in /vsimem/."""
    import time
    from .common import file_size_bytes, gather_inputs, route_codec
    from .compress import resolve_predictor, LERC_COMPRESSIONS

    t_start = time.time()
    mode = cfg.get('mode') or 'cog'
    auto_route = bool(cfg.get('auto_route'))
    comp_req = str(cfg.get('compression') or 'DEFLATE').upper()
    effort = str(cfg.get('effort') or 'balanced')
    zlevel = int(cfg.get('zlevel') or 6)
    zstd_level = int(cfg.get('zstd_level') or 6)
    jq = int(cfg.get('jpeg_quality') or 80)
    try:
        mze = max(0.0, float(cfg.get('max_z_error') or 0))
    except (TypeError, ValueError):
        mze = 0.0
    predictor = str(cfg.get('predictor') or 'auto')
    blocksize = int(cfg.get('blocksize') or 512)
    tiled = True if mode == 'cog' else bool(cfg.get('tiled', True))
    overviews = bool(cfg.get('overviews', mode == 'cog'))
    ps_on = (mode == 'cog') and bool(cfg.get('pixel_size_enabled'))
    try:
        target_ps = float(cfg.get('pixel_size') or 0)
    except (TypeError, ValueError):
        target_ps = 0.0

    # Collect all candidate paths (files + folders), like the batch will
    filt = cfg.get('folder_filter') or '*.tif;*.tiff;*.img;*.asc;*.jp2;*.vrt'
    sfx = cfg.get('output_suffix')
    if sfx is None:
        sfx = '_COG' if mode == 'cog' else '_compressed'
    paths = [p for p in gather_inputs([p for p in (cfg.get('input_files') or []) if p and os.path.isfile(p)],
                                      cfg.get('input_folders') or [], filt, bool(cfg.get('recursive')),
                                      exclude_suffix=sfx)]

    if not paths:
        raise InspectError('Add at least one raster file or folder to run a dry-run estimate.')

    gtiff_drv = gdal.GetDriverByName('GTiff')
    drv_opts = gtiff_drv.GetMetadataItem('DMD_CREATIONOPTIONLIST') or '' if gtiff_drv else ''
    zstd_ok = 'ZSTD' in drv_opts
    webp_ok = 'WEBP' in drv_opts

    # Sample up to 12 evenly distributed rasters
    max_samples = 12
    if len(paths) <= max_samples:
        sample_idxs = list(range(len(paths)))
    else:
        step = (len(paths) - 1) / float(max_samples - 1)
        sample_idxs = sorted({int(round(i * step)) for i in range(max_samples)})

    sampled_rows = []
    tot_sampled_src = 0
    tot_sampled_est = 0
    tot_sampled_sec = 0.0

    for si, idx in enumerate(sample_idxs):
        p = paths[idx]
        src_b = file_size_bytes(p)
        row = dict(path=p, file=os.path.basename(p), src_bytes=src_b, status='ok')
        mem = '/vsimem/ro_dry_{}_{}.tif'.format(os.getpid(), si)
        try:
            ds = gdal.Open(p, gdal.GA_ReadOnly)
            if ds is None or ds.RasterCount <= 0:
                row.update(status='err', error='Cannot open raster')
                sampled_rows.append(row)
                continue
            w, h, nb = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
            b1 = ds.GetRasterBand(1)
            dtype = gdal.GetDataTypeName(b1.DataType)
            has_ct = (b1.GetColorTable() is not None or b1.GetColorInterpretation() == gdal.GCI_PaletteIndex)
            nbits_md = (b1.GetMetadata('IMAGE_STRUCTURE') or {}).get('NBITS')
            nbits = int(nbits_md) if (nbits_md and str(nbits_md).isdigit()) else None
            alpha_last = ds.GetRasterBand(nb).GetColorInterpretation() == gdal.GCI_AlphaBand
            gt = ds.GetGeoTransform(can_return_null=True)

            eff_comp = comp_req
            if auto_route:
                from . import verify
                eff_comp = route_codec(dtype, nb, has_color_table=has_ct, nbits=nbits,
                                       alpha_last=alpha_last and not verify.alpha_looks_like_data(ds),
                                       zstd_ok=zstd_ok)

            # Validate lossy constraints like the batch does
            if eff_comp == 'JPEG' and (dtype != 'Byte' or has_ct or nbits == 1 or nb not in (1, 3, 4)):
                row.update(status='err', codec=eff_comp, error='Incompatible with JPEG ({}, {}b)'.format(dtype, nb))
                ds = None
                sampled_rows.append(row)
                continue
            if eff_comp == 'WEBP' and (not webp_ok or dtype != 'Byte' or has_ct or nbits == 1 or nb not in (3, 4)
                                       or (nb == 4 and not alpha_last)):
                row.update(status='err', codec=eff_comp,
                           error='Incompatible with WebP ({}, {}b{})'.format(
                               dtype, nb, ', band 4 not alpha' if nb == 4 and not alpha_last else ''))
                ds = None
                sampled_rows.append(row)
                continue

            opts = ['COMPRESS=' + eff_comp, 'NUM_THREADS=ALL_CPUS']
            extra = {}
            if eff_comp == 'DEFLATE':
                lv = {'fast': 1, 'balanced': 6, 'max': 9}.get(effort, 6) if mode == 'cog' else zlevel
                opts.append('ZLEVEL={}'.format(lv))
            elif eff_comp == 'ZSTD':
                lv = {'fast': 1, 'balanced': 3, 'max': 9}.get(effort, 3) if mode == 'cog' else zstd_level
                opts.append('ZSTD_LEVEL={}'.format(lv))
            elif eff_comp == 'JPEG':
                opts.append('JPEG_QUALITY={}'.format(jq))
                if nb == 3:
                    opts.append('PHOTOMETRIC=YCBCR')
                elif nb == 4 and alpha_last:
                    opts.append('PHOTOMETRIC=YCBCR')
                    extra['bandList'] = [1, 2, 3]
                    extra['maskBand'] = 4
                elif nb == 4:
                    opts.append('PHOTOMETRIC=MINISBLACK')
            elif eff_comp == 'WEBP':
                opts.append('WEBP_LEVEL={}'.format(jq))
            elif eff_comp in LERC_COMPRESSIONS:
                opts.append('MAX_Z_ERROR={:g}'.format(mze))
                if eff_comp == 'LERC_ZSTD':
                    opts.append('ZSTD_LEVEL={}'.format(
                        {'fast': 1, 'balanced': 3, 'max': 9}.get(effort, 3) if mode == 'cog' else zstd_level))
                elif eff_comp == 'LERC_DEFLATE':
                    opts.append('ZLEVEL={}'.format(
                        {'fast': 1, 'balanced': 6, 'max': 9}.get(effort, 6) if mode == 'cog' else zlevel))

            if eff_comp in ('DEFLATE', 'ZSTD', 'LZW'):
                pr, _ = resolve_predictor('auto' if (mode == 'cog' or auto_route) else predictor, dtype,
                                          has_color_table=has_ct, nbits=nbits)
                opts.append('PREDICTOR={}'.format(pr))

            if tiled:
                bs = min(256, blocksize)
                opts += ['TILED=YES', 'BLOCKXSIZE={}'.format(bs), 'BLOCKYSIZE={}'.format(bs)]

            sw = min(w, 512)
            sh = min(h, 512)
            xoff = max(0, (w - sw) // 2)
            yoff = max(0, (h - sh) // 2)

            t0 = time.time()
            set_local = getattr(gdal, 'SetThreadLocalConfigOption', gdal.SetConfigOption)
            set_local('GDAL_TIFF_INTERNAL_MASK', 'YES')   # mask inside the sample, counted in its size
            try:
                out_ds = gdal.Translate(
                    mem, ds, format='GTiff',
                    srcWin=[xoff, yoff, sw, sh],
                    creationOptions=opts,
                    **extra,
                )
            finally:
                set_local('GDAL_TIFF_INTERNAL_MASK', None)
            if out_ds is not None:
                out_ds.FlushCache()
                out_ds = None
            enc_s = max(0.002, time.time() - t0)
            st = gdal.VSIStatL(mem)
            sample_bytes = st.size if st else 0
            ds = None

            px_scale = (w * h) / float(max(1, sw * sh))
            if ps_on and target_ps > 0 and gt:
                gsd_x, gsd_y = abs(gt[1]), abs(gt[5])
                if gsd_x > 0 and gsd_y > 0:
                    px_scale *= (gsd_x / target_ps) * (gsd_y / target_ps)
            ovr_mult = 1.33 if overviews else 1.0
            est_b = max(4096, int(round(sample_bytes * px_scale * ovr_mult)))
            est_s = max(0.05, enc_s * px_scale * (1.28 if overviews else 1.0))
            red_pct = round((1.0 - est_b / float(max(1, src_b))) * 100.0, 1) if src_b else 0.0

            row.update(
                codec=eff_comp,
                est_bytes=est_b,
                est_seconds=round(est_s, 2),
                reduction_pct=red_pct,
                sample_px='{}x{}'.format(sw, sh),
            )
            tot_sampled_src += src_b
            tot_sampled_est += est_b
            tot_sampled_sec += est_s
        except Exception as exc:
            row.update(status='err', error=str(exc))
        finally:
            try:
                gdal.Unlink(mem)
            except Exception:
                pass
        sampled_rows.append(row)

    # Scale to full queue if only a subset was sampled
    total_src_bytes = sum(file_size_bytes(p) for p in paths)
    if len(sample_idxs) < len(paths) and tot_sampled_src > 0:
        ratio = tot_sampled_est / float(tot_sampled_src)
        sec_per_byte = tot_sampled_sec / float(tot_sampled_src)
        total_est_bytes = int(round(total_src_bytes * ratio))
        total_est_seconds = round(total_src_bytes * sec_per_byte, 1)
    else:
        total_est_bytes = tot_sampled_est
        total_est_seconds = round(tot_sampled_sec, 1)

    est_red = round((1.0 - total_est_bytes / float(max(1, total_src_bytes))) * 100.0, 1) if total_src_bytes else 0.0
    return dict(
        ok=True,
        sampled_count=len(sample_idxs),
        total_count=len(paths),
        total_src_bytes=total_src_bytes,
        total_est_bytes=total_est_bytes,
        total_est_seconds=total_est_seconds,
        est_reduction_pct=est_red,
        sample_ms=int(round((time.time() - t_start) * 1000)),
        files=sampled_rows,
    )
