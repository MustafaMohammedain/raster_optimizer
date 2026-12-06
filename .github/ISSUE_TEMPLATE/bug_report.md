---
name: Bug report
about: Something in the app, the command line or the QGIS plugin does not work as described
labels: bug
---

**What happened**
What you did, what you expected, and what happened instead.

**Where**
- [ ] Desktop app
- [ ] Command line
- [ ] QGIS plugin (QGIS version: )

**Versions**
- Raster Optimizer: (top of the user guide, F1; or `python -m rasteropt --version`)
- GDAL: (the GDAL button in the app, or Help › About in QGIS)
- Windows / other OS:

**The raster**
Its properties from **Inspect**, or the output of `python -m rasteropt --cli inspect <file> --json`.
Please do not attach rasters you are not allowed to share; a small synthetic raster that shows the
problem is ideal.

**Log**
The relevant part of the **Log** tab, or of the QGIS Processing log.
