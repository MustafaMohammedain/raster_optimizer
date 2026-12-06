"""Synthetic sample rasters for the documentation screenshots (seeded, reproducible).

    python tools/make_sample_rasters.py <out_dir>        (needs numpy and GDAL Python)

terrain_dem.tif      Float32 DEM, 5 m, EPSG:32640, spectral (1/f) terrain
shaded_relief.tif    Byte RGB: hypsometric tint x hillshade of that DEM
landcover.tif        Byte, 5 classes with a colour table
All uncompressed and stripped, like typical raw exports."""
import sys, numpy as np
from osgeo import gdal, osr
gdal.UseExceptions()
out = sys.argv[1]
N, PX, X0, Y0 = 1536, 5.0, 600000.0, 2620000.0
rng = np.random.default_rng(20261202)
fy = np.fft.fftfreq(N)[:, None]; fx = np.fft.fftfreq(N)[None, :]
f = np.sqrt(fx * fx + fy * fy); f[0, 0] = 1.0
spec = (rng.normal(size=(N, N)) + 1j * rng.normal(size=(N, N))) / f ** 2.3
z = np.real(np.fft.ifft2(spec)); z = (z - z.min()) / (z.max() - z.min())
z = 40 + 1360 * z ** 1.35                                   # 40 .. 1400 m, flatter lowlands
srs = osr.SpatialReference(); srs.ImportFromEPSG(32640)
def create(name, bands, dtype):
    ds = gdal.GetDriverByName('GTiff').Create(f'{out}/{name}', N, N, bands, dtype)
    ds.SetGeoTransform((X0, PX, 0, Y0, 0, -PX)); ds.SetProjection(srs.ExportToWkt()); return ds
d = create('terrain_dem.tif', 1, gdal.GDT_Float32); d.GetRasterBand(1).WriteArray(z.astype('float32')); d.GetRasterBand(1).SetNoDataValue(-9999); d = None
# hillshade (azimuth 315, altitude 45)
gy, gx = np.gradient(z, PX)
slope = np.arctan(np.hypot(gx, gy)); aspect = np.arctan2(-gx, gy)
slope_hs = np.arctan(2.5 * np.hypot(gx, gy))                # 2.5x vertical exaggeration for the shading only
az, alt = np.radians(315.0), np.radians(45.0)
hs = np.clip(np.sin(alt) * np.cos(slope_hs) + np.cos(alt) * np.sin(slope_hs) * np.cos(az - aspect), 0, 1)
stops = np.array([40, 160, 420, 800, 1150, 1400.0])
cols = np.array([[52, 104, 120], [96, 150, 92], [160, 172, 104], [196, 160, 98], [150, 120, 96], [236, 232, 222.0]])
rgb = np.stack([np.interp(z, stops, cols[:, i]) for i in range(3)], 0) * (0.35 + 0.65 * hs)
r = create('shaded_relief.tif', 3, gdal.GDT_Byte)
for i in range(3): r.GetRasterBand(i + 1).WriteArray(np.clip(rgb[i], 0, 255).astype('uint8'))
r = None
deg = np.degrees(slope)
lc = np.full((N, N), 3, 'uint8')                             # 3 shrubland
lc[z < 160] = 1                                              # 1 water / wadi bed
lc[(z >= 160) & (z < 420) & (deg < 12)] = 2                  # 2 cropland
lc[deg >= 25] = 4                                            # 4 bare rock
lc[z >= 1150] = 5                                            # 5 high plateau
l = create('landcover.tif', 1, gdal.GDT_Byte); b = l.GetRasterBand(1)
ct = gdal.ColorTable()      # the colour table goes in before any pixel is written (TIFF photometric tag)
for k, c in {0: (0, 0, 0, 0), 1: (52, 120, 160, 255), 2: (128, 176, 72, 255), 3: (200, 184, 120, 255), 4: (150, 128, 112, 255), 5: (232, 228, 216, 255)}.items(): ct.SetColorEntry(k, c)
b.SetRasterColorTable(ct); b.SetNoDataValue(0); b.WriteArray(lc); l = None
for n in ('terrain_dem.tif', 'shaded_relief.tif', 'landcover.tif'):
    i = gdal.Info(f'{out}/{n}', format='json'); print(n, i['size'], [x['type'] for x in i['bands']], i['metadata'].get('IMAGE_STRUCTURE', {}))
