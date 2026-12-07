# Development

## Run from source

```powershell
python -m rasteropt                     # opens the app window
python -m rasteropt --no-browser --port 0   # starts the server only and prints its address
python -m rasteropt --help
```

Run these from the repository folder. The Python that starts the app needs no packages. GDAL runs in
the environment chosen in the GDAL dialog (see [How it works](architecture.md)).

There is no build step. The interface is plain HTML, CSS and JavaScript in `rasteropt/web/`, served
as is. The server adds a build id to the URLs of the stylesheet, the script and the logo: the version
plus the newest change time of the main source files. So the window never runs a stale copy of them
after an update. Fonts and canvas images are cached by file name, so give a changed one a new name.

## Tests

```powershell
python -m unittest discover -s tests -v
```

| File | Covers |
|---|---|
| `tests/test_rasteropt.py` (24 tests) | Pure logic: predictors, creation options, output planning, savings, file collection, codec candidates, the icon, the web assets, `--help`. The server staying up after a pause (as when the PC sleeps), then stopping when idle. Plus GDAL integration on generated rasters: Optimize and Compress batches (JPEG with alpha, DEMs, WebP, size guard), resample and clip, Auto-route on a mixed batch, the sample measurement and clip check, previews and vector reading, both Advisor tests, the HTTP API end to end, and the command line |
| `tests/test_regressions.py` (26 tests) | Regression tests: one test for each bug found in the review before release |

The GDAL tests use the same engine discovery as the app. Without a usable GDAL environment they are
skipped, not failed. On a PC with OSGeo4W or QGIS, they run against that GDAL. The server-pause test
needs POSIX signals, so it is skipped on Windows. It lowers the two server time limits with the
environment variables `RO_IDLE_EXIT_S` and `RO_SLEEP_GAP_S`.

Before release, the interface was also checked in a real browser (headless Chrome):
- full batches, Auto-route, clip, resample, the sample measurement and reload during a batch;
- the table statuses during and after a batch;
- WCAG 2.2 A and AA rules with axe-core in every view, in both themes, and at 720, 683 and 320 px
  wide;
- keyboard use of the tabs, choice groups, row menu and Configure panel, and Chrome's
  forced-colours emulation for Windows contrast themes.

Those scripts are not in the repository yet.

The QGIS plugin has its own test, run with the Python of a QGIS install: see
[qgis/README.md](../qgis/README.md#build-and-test).

## Change the interface

- `rasteropt/web/app.css` starts with the design notes: layout, colour roles, type scale and the
  contrast rule. Colours are CSS custom properties, set once for light and once for dark
  (`:root[data-theme="dark"]`). Every text colour must keep at least 4.5:1 contrast on the panel
  colour.
- Keep text at 12 px or more and click targets at 24 × 24 px or more.
- The script is in ordered parts, `rasteropt/web/js/NN-name.js` (core, util, nav, form, queue, run,
  inspect, advisor, io, boot). They are classic scripts that share one global scope, loaded in name
  order by `index.html`; a test checks that the page loads every part, in order. A new part needs
  only a new file with the right number: the server lists `js/*.js` itself.
- The script refers to elements by `id`. `tests/test_rasteropt.py` fails if it asks for an id that
  the page does not have.
- New static files must be added to `STATIC` in `app.py`. Apart from the page itself (`index.html`,
  served at `/`), the server serves no other file from `rasteropt/web/`. A test checks that every file
  in `STATIC` exists, and that every file the stylesheet loads is listed.

## Regenerate the artwork

```powershell
python rasteropt/artwork.py                  # logo: rasteropt/web/icon.svg and "Raster Optimizer.ico"
python tools/make_sample_rasters.py <folder> # the rasters used in the screenshots (numpy, GDAL)
```

Both are seeded and give the same output on every run. The repository's SVG and PNG files may also
carry C2PA content credentials (provenance metadata) added when they were saved, so they can differ
from a fresh output in that metadata only.

`docs/images/icon-alt-fh6a.svg` is an alternative logo ("Quadtree Stream") that is not used. It is
kept as an option for a future change of `rasteropt/web/icon.svg`.

## Production test rasters

Open-source and public-domain production test rasters are referenced by URL in
`tools/sample_rasters.json` rather than stored in Git, and fetched on demand into `test_samples/`
(which is listed in `.gitignore`):

```powershell
python tools/fetch_test_samples.py --list
python tools/fetch_test_samples.py --tier standard
python tools/fetch_test_samples.py --tier ultra
python tools/fetch_test_samples.py
```

The QGIS plugin's tool icons, `qgis/raster_optimizer/icons/optimize.svg` and `compress.svg`, are the
app's Optimize and Compress tab icons with their colours written in (slate `#7d8a98`, crimson
`#fa1228`), since QGIS does not read the app's CSS variables.

## Release checklist

The app and the plugin share one version number.

1. Set `__version__` in `rasteropt/__init__.py`, and `version` and `changelog` in
   `qgis/raster_optimizer/metadata.txt`.
2. Add the changes to `CHANGELOG.md`.
3. Run the tests on a PC with GDAL, and the plugin's test with a QGIS Python
   ([qgis/README.md](../qgis/README.md#build-and-test)).
4. Retake the screenshots in `docs/images/` if the interface changed.
5. Build the plugin zip: `python qgis/build_plugin.py`.
6. Tag the release, for example `git tag v1.0.0`, push the tag, and create a GitHub release from it
   with the plugin zip attached.
