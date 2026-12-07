# -*- coding: utf-8 -*-
"""Settings and the error type of the COG engine (used by cog.py and its parts)."""

COMPRESS_NAMES        = ('LZW', 'DEFLATE', 'ZSTD', 'JPEG', 'WEBP', 'LERC', 'LERC_DEFLATE', 'LERC_ZSTD')
LOSSY                 = ('JPEG', 'WEBP')
# LERC family: lossless at MAX_Z_ERROR=0, error-bounded above it. Treated as
# lossless for the overview strategy; no TIFF predictor.
LERC_NAMES            = ('LERC', 'LERC_DEFLATE', 'LERC_ZSTD')
RESAMPLING_NAMES      = ('AUTO', 'AVERAGE', 'NEAREST', 'BILINEAR', 'CUBIC')
WARP_RESAMPLING_NAMES = ('AUTO', 'AVERAGE', 'BILINEAR', 'CUBIC', 'CUBICSPLINE',
                         'LANCZOS', 'NEAREST', 'MODE')
WARP_RESAMPLING_GDAL  = {
    'AVERAGE':     'average',
    'BILINEAR':    'bilinear',
    'CUBIC':       'cubic',
    'CUBICSPLINE': 'cubicspline',
    'LANCZOS':     'lanczos',
    'NEAREST':     'near',
    'MODE':        'mode',
}
DEFAULT_FILTER   = '*.tif;*.TIF;*.tiff;*.TIFF'
DEFAULT_SUFFIX   = '_COG'
# Files converted at the same time: only rasters up to this uncompressed size
# (larger ones already saturate the CPU and slow down when run together).
PARALLEL_MAX_RAW_MB = 256
# GDAL block cache vs raster size (measured, GDAL 3.13, RGBA -> JPEG):
#   0.6 GB raster: 128 MB cache 4.6 s,  1.5 GB cache 2.6 s   (fits -> big cache wins)
#   2.1 GB raster: 128 MB cache 14 s,   2 GB cache 69 s,  6 GB 25 s
#   4.8 GB raster: 128 MB cache 34 s,   4.5 GB cache 394 s
#   96000 px wide 4.3 GB: 128 MB 686 s (a tile row is 188 MB and does not
#                         fit), 512 MB 36 s, 1 GB 37 s, 2 GB 52 s
# A big cache slows large rasters down badly, so rasters above this size
# (uncompressed) stream through a cache sized to a few full-width tile rows.
STREAM_RAW_MB    = 1024
STREAM_CACHE_MB  = 256      # floor
STREAM_TILE_ROWS = 4        # rows of output tiles
STREAM_SRC_ROWS  = 3        # rows of source blocks (strips / tiles)
EFFORT_LEVELS    = {'DEFLATE': {'fast': 1, 'balanced': 6, 'max': 9},
                    'ZSTD':    {'fast': 1, 'balanced': 3, 'max': 9},
                    'LERC_DEFLATE': {'fast': 1, 'balanced': 6, 'max': 9},
                    'LERC_ZSTD':    {'fast': 1, 'balanced': 3, 'max': 9}}
IF_EXISTS        = ('overwrite', 'skip', 'rename')


class COGError(Exception):
    pass
