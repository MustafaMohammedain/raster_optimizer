# User guide

- [Start](#start)
- [The window](#the-window)
- [Optimize or Compress?](#optimize-or-compress)
- [Optimize and Compress](#optimize-and-compress)
  - [Add rasters](#add-rasters) · [The raster table](#the-raster-table) · [Configure](#configure) ·
    [Output & Run](#output--run) · [Summary and Disk Budget](#summary-and-disk-budget) ·
    [Run a batch](#run-a-batch) · [Results and log](#results-and-log)
- [Inspect](#inspect)
- [Advisor](#advisor)
- [Settings](#settings)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Troubleshooting](#troubleshooting)

## Start

Double-click `Raster Optimizer.pyw`. The app opens in its own window (a Microsoft Edge or Google
Chrome app window). You can also drop raster files or folders onto `Raster Optimizer.pyw` to open
the app with them in the list.

The **GDAL** button in the top bar shows the GDAL environment in use:
- a green dot means it is ready;
- red means none was found.

Click it to see every environment found on this PC. There you can:
- choose one;
- add a `python.exe` by hand;
- **Rescan**;
- install a GDAL wheel, NumPy or psutil into an environment that has pip.

Raster Optimizer finds GDAL in the Python that runs the app, in OSGeo4W, in QGIS installs, and in
Conda, Miniforge and Mambaforge environments.

Optimize and Compress are also available inside QGIS, as a plugin: see
[the QGIS plugin](../qgis/README.md).

## The window

![The Optimize workspace](images/cloud-optimize.png)

The top bar has three groups:

- **Raster Optimizer** (the logo).
- **The workspaces:**
  - **Optimize** writes Cloud Optimized GeoTIFFs;
  - **Compress** writes compressed GeoTIFFs;
  - **Inspect** reads a raster's properties;
  - **Advisor** tests codecs on your raster.
- **The tools:**
  - the GDAL status;
  - **Param help**, which shows a **?** badge beside every setting, explaining it;
  - **Settings**;
  - the **user guide** (F1);
  - the **theme**, which cycles same as Windows → light → dark;
  - **close**.

## Optimize or Compress?

- **Optimize** writes Cloud Optimized GeoTIFFs. Choose it when the rasters will be viewed or served:
  web maps, cloud storage, or large files you open often in GIS. Every output is tiled and, unless
  you switch them off, carries overviews, so it draws quickly at any zoom and a viewer can read just
  the part it shows.
- **Compress** writes GeoTIFFs with the codec settings under your exact control. Choose it to make
  archives and deliveries smaller, or when the receiving software needs a particular codec, level or
  predictor. Tiling and overviews are off by default.

Both can write lossless (DEFLATE, ZSTD, LZW), LERC (`LERC`, `LERC+DEFLATE`, `LERC+ZSTD` — lossless at
max error `0`, or error-bounded above `0`), or lossy (JPEG, WebP). Lossless keeps every pixel
value. Error-bounded LERC keeps every pixel within your `LERC max error` tolerance, which makes it
well suited to DEMs and scientific grids. JPEG and WebP are smaller still but change pixel values, so
keep them for imagery that people look at, not for DEMs or classified maps. Auto-route follows this
rule for you (and keeps DEMs on ZSTD/DEFLATE for widest reader compatibility; LERC is opt-in).

## Optimize and Compress

Both workspaces share one layout. On the left is the **raster table**, with a slim drop area right
under it, the **summary** of the batch at the foot of the panel, and the **batch bar** at the bottom.
On the right is **Configure**: **Output & Run** first, then the presets and the settings.

While the list is empty, a start card in the middle holds **Add files**, **Add folder** and
**Paste paths**; the bar above it then shows only the Rasters, Results and Log tabs.

In a window narrower than 760 px (for example at 200 % zoom on a laptop), **Configure** opens as a
panel from the right: click **Configure** above the table, and Esc or **×** to close it.

### Add rasters

- **Add files** (Ctrl+O) or **Add folder** (Ctrl+Shift+O).
- **Paste paths** (Ctrl+V): full paths, one per line, or files copied in Windows Explorer.
- Drop files or folders from Windows Explorer anywhere in the window.

Files dropped or copied in Explorer reach the window as names only. Raster Optimizer finds their
full paths in the open Explorer windows, the folders already in your list, the output folder, the
Desktop and Downloads. If it cannot find a name, it says so; add that file with **Add files** or
**Paste paths**.

A folder is scanned for `*.tif; *.tiff; *.img; *.asc; *.jp2; *.vrt` by default. With a folder in the
list, **Folder scan** shows two options above the table:
- **Subfolders** includes subfolders;
- a **filter box** sets your own wildcards.

Folder scans leave out this tool's earlier outputs: `name_COG.tif` next to `name.tif` is not
processed again when you run the same folder twice. The list is kept for the next session.

### The raster table

Each row shows what will happen to one raster, and then what happened:

| Column | Shows |
|---|---|
| Thumbnail | A quick look. Shown for rasters with overviews or up to 16 MP; others keep a file icon |
| Raster | The file name and its folder |
| Size and type | Pixels, bands, data type and pixel size. With **Resample pixel size** on, the new size in bold |
| File size | On disk |
| Output plan | The codec this raster will get, marked **lossy** for JPEG, WebP and error-bounded LERC (`max error > 0`), and the estimated output size. After **Sample Dry-Run**, the size is measured, not estimated |
| Status | Before a batch: **Ready**, or a problem such as **NoData edges**, **Out of bounds** (outside the clip polygons) or **Unreadable**. During a batch: **Waiting**; the stage and progress of the raster being written, for example "Building overviews"; or **Next batch** for rows added after it started. After it: **Checked, 61% smaller**, **Skipped**, **Kept original** or **Failed** |

The buttons at the end of a row:
- **Inspect** opens the raster in Inspect;
- **Advisor** sends it to the Advisor;
- **×** removes it.

In a narrow table, these are in the **···** menu at the end of the row.

Drag rows to change the order, or use Alt+↑ / Alt+↓. Delete removes the selected row.

A folder row sums up its rasters after a batch, for example **3 of 3 done**.

### Configure

**Output & Run** comes first; see [Output & Run](#output--run).

**Presets.** The tiles set several options at once:

| Preset | Optimize | Compress |
|---|---|---|
| **Auto-route** | A codec per raster, by its data | A codec per raster, by its data |
| **RGB Ortho** | JPEG quality 80, 512 px tiles | JPEG quality 85 |
| **DEM / DSM** | ZSTD at Balanced level, 512 px tiles, average overviews | ZSTD level 6 |
| **Thematic** | DEFLATE at Smallest level, 256 px tiles, nearest-neighbour overviews | DEFLATE level 9 |
| **Max Archive** | DEFLATE at Smallest level, 512 px tiles | DEFLATE level 9 |

When your GDAL build has no ZSTD, DEM / DSM uses DEFLATE.

When you change a setting after choosing a preset, the panel says **Modified**, with a **Reset**
link. **+ Save** stores the current settings under your own name; they appear as chips
under the tabs.

**Auto-route** picks the codec per raster:
- 8-bit RGB, or RGB plus an alpha band → JPEG;
- floating-point rasters, such as DEMs → ZSTD with the floating-point predictor;
- palette and 1-bit maps → DEFLATE;
- everything else, including RGB + NIR → lossless ZSTD.

ZSTD becomes DEFLATE when your GDAL build has no ZSTD. A 4th band counts as transparency only when
it is marked as alpha and holds mostly 0 and 255; otherwise the raster stays lossless.

**Compression**, **Tiling & Overviews** and **Transforms** are rows that open on a click. A closed
row shows its current setting, for example "512 px · overviews on". Rows stay open or closed as you
leave them.

**Compression.**
- **Codec**: DEFLATE, ZSTD, LZW, JPEG, WebP, LERC, LERC+DEFLATE or LERC+ZSTD. ZSTD, WebP and the
  LERC codecs are greyed out when your GDAL build lacks them.
- **LERC max error**: maximum allowed error per pixel in the raster's units (`0` = lossless; e.g.
  `0.01` = 1 cm on metric DEMs), with quick chips for `0`, `0.001`, `0.01` and `0.1`. Note: some
  readers (such as GeoServer's default imageio-ext GeoTIFF reader) need the GDAL-backed reader to open
  LERC files.
- Optimize: **Compression level** (Fast, Balanced, Smallest) for DEFLATE, ZSTD, LERC+DEFLATE and
  LERC+ZSTD.
- Compress: **DEFLATE level** (1–9) for DEFLATE / LERC+DEFLATE, and **ZSTD level** (1–22) for ZSTD /
  LERC+ZSTD, with quick picks.
- **JPEG quality** or **WebP quality** for those lossy codecs.
- DEFLATE, ZSTD and LZW use a TIFF predictor: 3 (floating point) for float data, 2 (horizontal) for
  other integer data, and none for palette, 1-bit and complex rasters. In Compress you can also set
  **Predictor** by hand; **Auto** follows this rule. LERC carries no TIFF predictor.

**Tiling & Overviews.**
- Optimize always tiles. Choose the **tile size** (256 to 2048 px) and whether to **build
  overview pyramids**, with their resampling. **Auto** uses nearest neighbour for palette and 1-bit
  rasters, and average otherwise.
- In Compress, tiling and overviews are off by default. Turn on **internal tiling** and
  **overviews** in this row if you want them.

**Transforms** (Optimize only):
- **Resample pixel size.** A new pixel size (GSD), in the units of the raster's coordinate system,
  and the resampling method.
- **Clip mask.** A polygon file, for example GeoPackage, Shapefile, KML or KMZ, GeoJSON or GML.
  Choose the layer.
  The bar under it says whether each raster overlaps the polygons. A raster outside them is marked
  **Out of bounds** in the table, and **Remove** takes those rasters out of the list.
  **Advanced clip options**:
  - an attribute filter (SQL), for example `phase = 2`;
  - what to write outside the polygons: transparent, a NoData value, or Auto;
  - **Crop to polygon**;
  - **All touched pixels**.
- **Mask black border.** Makes every pure-black `(0, 0, 0)` pixel transparent, which removes the black
  border around many orthos. Pure-black pixels inside the image become transparent too. Only for
  3-band 8-bit RGB rasters without an alpha band.

### Output & Run

- **Output folder**, or switch on **Same folder** to write each output beside its input.
- **Suffix** is added to each output name: `_COG` or `_compressed` by default.
- **If exists**:
  - **Overwrite existing**;
  - **Skip existing**;
  - **Auto-rename**, which adds `_2`.
- The line under these shows the resulting name for the first raster.

Your inputs are never overwritten. An output that would land on its own input is an error. One that
would land on another input in the batch gets `_2`.

### Summary and Disk Budget

At the foot of the table panel, four tiles sum up the batch:
- **Input**: the total size and the number of rasters;
- **Estimated output**: the expected size, marked **Heuristic** (a rough estimate) or
  **Measured** (after a dry-run), with the expected time once measured;
- **Saving**: how much smaller the output is expected to be;
- **Disk Budget**: the free space on the output drive, and whether the batch fits.

**Sample Dry-Run**, in the drop area under the table, encodes a 512 × 512 px window from the centre of each raster with the current
settings, in memory, and scales the result to the whole raster, including overviews and any new pixel
size. With more than 12 rasters, 12 spread over the list are measured, and the total is scaled from
them. The table then shows measured sizes instead of estimates. Nothing is written to disk. A clip
is not taken into account.

### Run a batch

The **batch bar** shows:
- where the files will be saved, for example "Ready: 3 rasters into D:\Survey\COG", or what is
  still missing, for example "3 rasters · Choose an output folder". When the settings cannot write
  some rasters (for example JPEG on a DEM), it counts only the others: "Ready: 1 of 3 rasters …";
- how the outputs are named (the first one, "and so on") and what happens when a file exists;
- any problems that would stop the batch, such as files a codec cannot take.

The sizes, the saving and the free space are in the summary tiles. In a small window the tiles are
hidden; the batch bar then starts with the input size and the estimated output.

The Run button says **Optimize to COG** or **Compress GeoTIFFs**. Ctrl+Enter does the same.

During the batch, the **Rasters** tab stays open, and the bar shows:
- **This file** and **Batch**: two progress bars, each with its percentage;
- the file being written, its number, and its stage, for example "Building overviews".

The row being written shows the same stage and progress. When the batch ends, the **Results** tab
opens. **Cancel batch** (Esc) asks first (**Keep running** or **Cancel batch**), then stops after
the current GDAL step. The file being written is discarded, and any earlier output of that file is
kept. While the batch stops, the button changes to **Force stop**, which ends the engine at once.

Rasters you add during a batch are marked **Next batch**. Click **Queue … for next batch** in the
batch bar to run them as soon as the current batch ends.

Each output is written to a temporary file, checked against its source, and only then saved under
its name. The check covers size, bands, data type, coordinate system, geotransform and NoData.

### Results and log

**Results** shows:
- the batch summary: how many were done, the original and output sizes, what was saved, and the
  time taken;
- a row per raster with its status, sizes, size change and time;
- a button to open each output in Inspect, and one to show it in Explorer.

**Export HTML Report** saves an HTML report. **Inspect all** opens every output in Inspect.

**Log** has the full processing log, including the GDAL creation options used for each file. You can
copy it, download it as a text file, or clear it.

A batch where some files failed ends as **Done with errors**. **Retry** in Results runs the failed
rasters again.

## Inspect

![Inspect](images/inspect.png)

Add rasters with **Add**, paste their paths, or open them from a table row or from Results.
Then pick one in the list.

- **Summary.** The size in pixels, the size on disk (with the uncompressed size and the ratio), the
  pixel size with the ground area, and the coordinate system.
- **GIS Properties & Storage.** Health notes, the coordinate system and datum, the native and WGS 84
  extents, the ground area, compression, layout (tiles or strips, blocks, interleave), photometric
  and mask, pixel alignment, overviews, and a table of bands.
- **Band Statistics & Histograms** (on demand). Minimum, maximum, mean and standard deviation, and a histogram
  per band. Choose a fast approximate scan or an exact full-pixel one.
- **COG Compliance Audit & Pyramid.** A COG checklist, using GDAL's own COG validator when your GDAL
  includes it, and the overview levels.
  **Optimize to COG** appears when the raster is not a valid COG.
- **Metadata Tags & CRS WKT.** Metadata tags and the coordinate system as WKT.

The **Quick-Look Preview** panel shows a quick look, read from the overviews when there are any. For DEMs
you can choose a colour ramp: Terrain, Viridis, Magma or Gray. After a batch, it compares
**Before** and **After**. A very large raster without overviews is not previewed automatically:
**Load Fast Preview** reads a subsample. Inspect never writes into your raster or its `.aux.xml`.

## Advisor

![Advisor](images/codec-advisor.png)

Choose a raster (**Browse**, or one of the quick picks from your list), then a test mode.

**Codec Advisor.** Every suitable codec and level is tried on sample windows. Codecs your GDAL build lacks
are left out.
- Every raster: DEFLATE 6 and 9, ZSTD 1, 3 and 9, and LZW, each with the right predictor.
- Rasters that are not 8-bit and have no palette: LERC, lossless. Float rasters also get LERC with a
  ±0.01 error limit.
- 8-bit rasters with 1, 3 or 4 bands and no palette: JPEG 75, 85 and 92. RGB and RGB + alpha also
  get WebP 75 and 90.

Options:
- **Sample window**: 2048, 4096 or 8192 px;
- **Sampling strategy**: one centre window, or five windows spread across the raster.

The table shows for each codec:
- the estimated full size and the compression ratio;
- write and read speed on this PC;
- fidelity: **Lossless (exact)**, or for a lossy result the PSNR in dB (8-bit data) or the largest error
  (other data). Measuring it needs NumPy in the GDAL environment; without it, the column says
  **Lossy**.

The recommendation names the smallest lossless and the smallest lossy result.
**Apply to Optimize** and **Compress** copy that codec to the settings of that workspace.

**Read Speed** converts full-width strips of a large raster to COG with different GDAL cache and
thread settings. Each setup reads its own strip, so every timing includes a cold disk read. A plain
disk read and one cached repeat follow for reference. Options:
- **Strip height**;
- **Scratch folder** for the test files: the raster's folder by default, or a temporary folder when
  that one is read-only. The test files are deleted afterwards, and the source is not changed.

## Settings

| Setting | What it does |
|---|---|
| Use all CPU cores | Lets GDAL use several threads for compression and overviews |
| Parallel files | How many small files (up to 256 MB uncompressed) run at once. Auto runs them in parallel, within your CPU cores and free memory, unless a hard disk or network drive is involved |
| GDAL RAM cache | GDAL's block cache in MB. 0 = automatic |
| Sparse empty tiles | Does not write tiles that are empty (`SPARSE_OK`) |
| Size guard (skip if larger — Compress) | Compress only: the output is dropped when it is not smaller than the source. The row then says **Kept original** |
| BigTIFF container | Auto switches to BigTIFF when the file may pass 4 GB |
| When batch finishes | Sound, a Windows notification, both, or nothing when a batch finishes |

**GDAL options preview** shows the creation options and configuration that will be
used.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl+O / Ctrl+Shift+O | Add files / add a folder. In Inspect and the Advisor, Ctrl+O picks a raster there |
| Ctrl+V | Paste paths, or files copied in Explorer |
| Ctrl+Enter | Run the batch, or the test in the Advisor |
| Esc | Close the Configure panel in a narrow window; otherwise cancel a running batch (asks first) |
| F1 or ? | This guide |
| ↑ / ↓ | Move between rows of the table |
| Delete | Remove the selected row |
| Alt+↑ / Alt+↓ | Move the selected row |
| ← / → | Move between tabs, and between the choices of a group such as the codecs |

## Troubleshooting

**The GDAL button is red.** No usable GDAL was found. Open the GDAL dialog, then either add the
`python.exe` of an OSGeo4W, QGIS or Conda installation, or install a GDAL wheel from there.

**ZSTD, WebP or LERC is greyed out.** Your GDAL build cannot write it (LERC requires `liblerc`, plus
`libzstd` for `LERC+ZSTD`). Choose another environment in the GDAL dialog, or use DEFLATE or JPEG.

**"NoData edges" warning.** JPEG and WebP change pixel values next to NoData areas, so a thin edge
may no longer match the NoData value. Use a lossless codec, or Auto-route, for rasters where exact
NoData matters.

**A batch ended as "Done with errors".** At least one file failed. Its row in Results and the Log
say why. The other outputs were checked and saved.

**A file named `.<name>.ro_tmp_….tif`, `.<name>.rc_tmp_….tif` or `~cog_clip_….tif` is in the output
folder.** It is a temporary file of a batch whose engine was ended with **Force stop** or did not
finish. It is safe to delete, and folder scans ignore it.

**The list from last time is missing.** The list is kept per app address. If port 8771 was busy when
the app started, it ran on another port and could not see the saved list. The list comes back the
next time the app runs on port 8771.

**The window was closed during a batch.** The batch carries on to the end. Open Raster Optimizer
again while it runs to follow it.
