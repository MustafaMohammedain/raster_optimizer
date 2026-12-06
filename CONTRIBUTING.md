# Contributing

Thank you for helping. Bug reports, fixes and ideas are all welcome.

## Report a bug

Open an issue with the **Bug report** template. It asks for:
- what you did, what you expected and what happened;
- the Raster Optimizer version (top of the user guide, F1, or `python -m rasteropt --version`) and
  the GDAL version (the GDAL button; in QGIS, Help › About);
- the raster's properties from **Inspect**, or `python -m rasteropt --cli inspect <file> --json`;
- the relevant part of the **Log** tab.

Please do not attach rasters that you are not allowed to share. A small synthetic raster that shows
the problem is ideal.

## Propose a change

1. Open an issue first for anything larger than a small fix, so we can agree on the approach.
2. Keep the safety rules intact (see [How it works](docs/architecture.md#the-safety-pipeline-cogpy-compresspy-verifypy)):
   - sources are only read;
   - every output is written to a temporary file and checked before it replaces anything;
   - inputs are never overwritten.
3. Add a test. For a bug, write a test that fails before the fix.
4. Run `python -m unittest discover -s tests -v` on a PC with GDAL. If you changed the engine or the
   plugin, also run the plugin's test with a QGIS Python ([qgis/README.md](qgis/README.md#build-and-test)).
5. For interface changes, follow the notes in [Development](docs/development.md#change-the-interface):
   - 4.5:1 text contrast in both themes;
   - text of 12 px or more;
   - click targets of 24 px or more;
   - keyboard access.
6. Describe the change in `CHANGELOG.md` under a new heading.

## Style

- Python: PEP 8, standard library only in the parts that run in the app's own Python (`app.py`,
  `engine.py`, `cli.py`, `artwork.py`). GDAL and NumPy are imported only in code that runs in the GDAL
  environment.
- The engine modules (`cog*.py`, `compress.py`, `verify.py`, `common.py`) are also copied into the
  QGIS plugin. After changing them, run the plugin's test too ([qgis/README.md](qgis/README.md)).
- Interface text: plain words, sentence case. Name things the way a GIS user would, and keep the
  same name for the same thing everywhere.

By contributing, you agree that your contribution is licensed under the [MIT License](LICENSE).
