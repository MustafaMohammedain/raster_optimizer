'use strict';
// Raster Optimizer interface, part 5 of 10: batch bar text, raster table, row thumbnails and checks.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Batch bar text (where the files go; progress during a batch) ────────────
const IF_EXISTS_WORDS = { overwrite: 'overwrite', skip: 'skip', rename: 'auto-rename (_2)' };
function renderTelemetry() {
  const j = S.job;
  const title = $('#bbTitle'), detail = $('#bbDetail');
  const results = (j && j.results) || [];
  const okRows = results.filter(r => r.status === 'OK');
  const failRows = results.filter(r => !['OK', 'SKIPPED', 'SKIPPED_LARGER'].includes(r.status));
  const sizes = rows => {
    const o = rows.reduce((a, r) => a + (r.original_bytes || 0), 0);
    const n = rows.reduce((a, r) => a + (r.final_bytes || 0), 0);
    return { o, n, pct: o > 0 ? Math.round((o - n) / o * 100) : 0 };
  };

  if (jobActive()) {
    title.textContent = `${results.length} of ${j.file_count || '…'} raster${j.file_count === 1 ? '' : 's'} done`;
    const z = sizes(okRows);
    detail.textContent = okRows.length
      ? `${fmtBytes(z.o)} became ${fmtBytes(z.n)} so far (${z.pct}% smaller)${failRows.length ? `, ${failRows.length} failed` : ''}. Elapsed ${fmtTime(j.elapsed)}.`
      : `Working on the first raster. Elapsed ${fmtTime(j.elapsed)}.`;
    return;
  }

  const files = S.files.filter(x => !x.isdir);
  const fileCount = files.length + S.files.filter(x => x.isdir).reduce((a, d) => a + (d.count || 0), 0);
  // the finished batch is shown until the list changes
  const curMode = S.form.mode === 'cog' ? 'cog' : 'compress';
  const sameList = results.length && files.length && (!j.mode || j.mode === curMode)
    && files.every(x => S.runSet.has(fkey(x.path)));
  if (j && sameList) {
    const z = sizes(okRows);
    title.textContent = `Last batch: ${okRows.length} of ${j.file_count || results.length} done in ${fmtTime(j.elapsed)}`;
    detail.textContent = (okRows.length ? `${fmtBytes(z.o)} became ${fmtBytes(z.n)} (${z.pct}% smaller)` : 'No file was written')
      + (failRows.length ? `, ${failRows.length} failed. See Results.` : '.');
    return;
  }
  if (!fileCount) {
    title.textContent = 'No rasters yet';
    detail.textContent = 'Add files or folders to plan a batch.';
    return;
  }
  const nb = S.files.filter(x => blockedFile(x)).length;      // rasters these settings cannot write
  const n = nb ? `${fileCount - nb} of ${fileCount} rasters` : `${fileCount} raster${fileCount === 1 ? '' : 's'}`;
  const { blocker } = runChecks();
  const dest = (S.form.output_folder || '').trim();
  title.textContent = blocker ? `${n} · ${blocker}`
    : S.form.same_folder ? `Ready: ${n}, each saved next to its source`
    : `Ready: ${n} into ${dest}`;
  const parts = [];
  // small windows hide the summary strip: then the size estimate leads this line
  const totalBytes = S.files.reduce((a, x) => a + (x.size_bytes || 0), 0);
  if (totalBytes && $('#sumStrip').offsetParent === null) {
    const measured = !!(S.dryRun && !S.dryStale);
    parts.push(`${fmtBytes(totalBytes)} → ${measured ? '' : '≈ '}${fmtBytes(estimateOutputBytes())}`);
  }
  const first = files[0];
  if (first) parts.push(`Named ${stemName(first.path)}${S.form.output_suffix ?? ''}.tif${fileCount > 1 ? ' and so on' : ''}`);
  parts.push(`if a file exists: ${IF_EXISTS_WORDS[S.form.if_exists] || IF_EXISTS_WORDS.rename}`);
  detail.textContent = parts.join(' · ');
}

// ── Left Sidebar Input Cards & Preflight Checks ──────────────────────────────
function targetPixelSize() {
  if (S.form.mode !== 'cog' || !S.form.pixel_size_enabled) return null;
  const n = parseFloat(S.form.pixel_size);
  return (isFinite(n) && n > 0) ? n : null;
}

function fileIssues(inf, path) {
  const f = S.form, iss = [];
  const cb = path ? S.clipByFile[fkey(path)] : null;
  if (f.mode === 'cog' && f.clip_enabled && cb) {
    if (cb.status === 'outside') iss.push({ lvl: 'err', msg: 'Out of bounds', tip: cb.detail });
    else if (cb.status === 'no_crs') iss.push({ lvl: 'warn', msg: 'No CRS', tip: cb.detail });
    else if (cb.status === 'overlap') iss.push({ lvl: 'ok', msg: `Clip ~${Math.round(cb.overlap_pct || 0)}%`, tip: cb.detail });
    else if (cb.status === 'inside') iss.push({ lvl: 'ok', msg: 'Inside clip', tip: cb.detail });
  }
  if (!inf || !inf.ok) return iss;
  if (f.auto_route) {
    const routed = routedCodecFor(inf);
    if (routed && !iss.some(x => x.lvl === 'err')) iss.push({ lvl: 'acc', msg: `Auto → ${routed}` });
    return iss;
  }
  const comp = f.compression;
  const nirTip = 'Band 4 is not marked as alpha (e.g. NIR), so it is not transparency.';
  if (comp === 'JPEG') {
    if (inf.dtype && inf.dtype !== 'Byte') iss.push({ lvl: 'err', msg: `Needs Byte (${inf.dtype})` });
    else if (inf.has_color_table) iss.push({ lvl: 'err', msg: 'Palette not JPEG' });
    else if (inf.nbits === 1) iss.push({ lvl: 'err', msg: '1-bit not JPEG' });
    else if (inf.bands && ![1, 3, 4].includes(inf.bands)) iss.push({ lvl: 'err', msg: `${inf.bands} bands: no JPEG` });
    else if (inf.bands === 4 && !inf.alpha_last) iss.push({ lvl: 'warn', msg: 'Band 4 lossy', tip: nirTip + ' JPEG keeps all 4 bands, all lossy.' });
    else if (inf.bands === 4 && inf.alpha_suspect) iss.push({ lvl: 'warn', msg: 'Alpha looks like data', tip: 'Band 4 is marked as alpha, but most of its values are neither 0 nor 255 (e.g. NIR). JPEG keeps only an on/off mask from it.' });
  } else if (comp === 'WEBP') {
    if (inf.dtype && inf.dtype !== 'Byte') iss.push({ lvl: 'err', msg: `Needs Byte (${inf.dtype})` });
    else if (inf.has_color_table) iss.push({ lvl: 'err', msg: 'Palette not WebP' });
    else if (inf.nbits === 1) iss.push({ lvl: 'err', msg: '1-bit not WebP' });
    else if (inf.bands && ![3, 4].includes(inf.bands)) iss.push({ lvl: 'err', msg: `${inf.bands} bands: no WebP` });
    else if (inf.bands === 4 && !inf.alpha_last) iss.push({ lvl: 'err', msg: 'Band 4 not alpha', tip: nirTip + ' WebP would store it as transparency.' });
  } else if (LERC.has(comp)) {
    if (/^C/.test(inf.dtype || '')) iss.push({ lvl: 'err', msg: 'Complex not LERC' });
    else if (f.mode === 'cog' && inf.nbits === 1) iss.push({ lvl: 'err', msg: '1-bit not LERC COG' });
    else if (inf.has_color_table && isLercLossy(comp, f.max_z_error)) {
      iss.push({ lvl: 'warn', msg: 'Palette + lossy LERC', tip: 'Error-bounded LERC can alter class indices in palette maps; set LERC max error to 0 for lossless.' });
    }
  }
  if (LOSSY.has(comp) && inf.nodata != null && !inf.alpha_last && !iss.some(x => x.lvl === 'err')
      && !(f.mode === 'cog' && f.mask_black)) {
    iss.push({ lvl: 'warn', msg: 'NoData edges', tip: 'Lossy compression changes pixel values next to NoData areas, so a thin edge may no longer match the NoData value.' });
  }
  if (f.mode === 'cog' && f.mask_black && (inf.dtype !== 'Byte' || inf.bands !== 3 || inf.has_alpha)) {
    iss.push({ lvl: 'warn', msg: 'Border skip' });
  }
  if (f.mode === 'cog' && inf.cog?.valid && !f.pixel_size_enabled && !f.clip_enabled && !f.mask_black && !iss.length) {
    iss.push({ lvl: 'ok', msg: 'Already COG' });
  }
  return iss;
}

// opts.restore: the paths come back from a saved queue or a running batch (not
// new input from the user), so they never switch on "auto-run next";
// opts.quiet: no "nothing new" message.
async function addPaths(paths, opts = {}) {
  if (!paths || !paths.length) return;
  let info;
  try { info = (await api('/api/fileinfo', { paths })).files || []; }
  catch (e) { toast(e.message, 'err'); return; }
  const existing = new Set(S.files.map(x => fkey(x.path)));
  const addedFiles = [], addedDirs = [];
  for (const it of info) {
    if (!it.exists && !it.isdir) continue;
    const k = fkey(it.path);
    if (existing.has(k)) continue;
    existing.add(k);
    S.files.push({ path: it.path, isdir: !!it.isdir, exists: !!it.exists, size_bytes: it.size_bytes || 0 });
    if (it.isdir) addedDirs.push(it.path); else addedFiles.push(it.path);
  }
  if (!addedFiles.length && !addedDirs.length) { if (!opts.quiet) toast('No new valid raster files or folders found.', 'info'); return; }
  if (!S.form.same_folder && !S.form.output_folder) {
    const base = addedDirs[0] || dirName(addedFiles[0]);
    if (base) { S.form.output_folder = base; syncFormToDom(); }
  }
  markDryRunStale();
  if (jobActive() && !opts.restore) S.queueNext = true;
  renderQueue();
  renderNamePreview();
  refreshDisk();
  syncBenchQuickPick();
  scheduleClipCheck();
  if (addedDirs.length) await refreshFolders();
  if (addedFiles.length && S.engine) inspectQueueFiles(addedFiles);
}

// Row quick-looks: a small preview of each raster in the table, in place of the file icon.
// Only cheap ones (overviews present, or up to 16 MP), one at a time, never during a batch
// or a codec test; a raster that cannot be previewed keeps its icon.
const ROW_THUMB_MAX_PX = 16e6;
S.rowThumbs = {};
let rowThumbBusy = false;
async function pumpRowThumbs() {
  if (rowThumbBusy || !S.engine || jobActive() || benchActive()) return;
  const next = S.files.find(f => {
    if (f.isdir) return false;
    const k = fkey(f.path), inf = S.finfo[k];
    if (!inf || !inf.ok || S.rowThumbs[k]) return false;
    return inf.overviews > 0 || inf.width * inf.height <= ROW_THUMB_MAX_PX;
  });
  if (!next) return;
  rowThumbBusy = true;
  const k = fkey(next.path);
  try {
    const r = await api('/api/thumb', { path: next.path, size: 96 });
    S.rowThumbs[k] = r && r.png ? 'data:image/png;base64,' + r.png : 'none';
  } catch { S.rowThumbs[k] = 'none'; }
  rowThumbBusy = false;
  renderQueue();
}

async function inspectQueueFiles(paths) {
  const need = paths.filter(p => !S.finfo[fkey(p)]);
  if (!need.length) return;
  try {
    const res = await api('/api/inspect', { paths: need });
    for (const r of res.results || []) S.finfo[fkey(r.path)] = r;
    renderQueue();
    renderFormVisibility();
    renderWhispers();
    renderDiskBudget();
    renderRunState();
    renderTelemetry();
    refreshDisk();
  } catch {}
}

async function refreshFolders() {
  const dirs = S.files.filter(x => x.isdir);
  $('#scanOpts').style.display = dirs.length ? '' : 'none';
  for (const d of dirs) {
    try {
      const r = await api('/api/preview', { folder: d.path, filter: S.form.folder_filter, recursive: !!S.form.recursive, suffix: S.form.output_suffix });
      d.exists = r.exists; d.count = r.count; d.size_bytes = r.total_bytes || 0;
    } catch {}
  }
  renderQueue();
  refreshDisk();
}

// What will happen to one raster: codec and output size (estimate, or measured on a sample).
function queuePlan(f, inf, dr) {
  if (!inf || !inf.ok) return '';
  const codec = S.form.auto_route ? (routedCodecFor(inf) || 'DEFLATE') : S.form.compression;
  const est = estimateBytesForFile(f, inf);
  const name = codecLabel(codec);
  const lossy = LOSSY.has(codec) || isLercLossy(codec, S.form.max_z_error);
  const tip = dr ? 'Measured on a sample of this raster' : 'Rough estimate. Use “Sample Dry-Run” for a closer figure.';
  if (blockedFile(f, inf)) return `<span class="codec${lossy ? ' lossy' : ''}">${esc(name)}</span><span class="est" title="See the status: this raster will not be written with these settings">not written</span>`;
  return `<span class="codec${lossy ? ' lossy' : ''}" title="${lossy ? (LERC.has(codec) ? 'Error-bounded lossy LERC codec' : 'Lossy codec') : 'Lossless codec'}">${esc(name)}</span>`
    + (est ? `<span class="est" title="${esc(tip)}">${dr ? '' : '≈ '}${fmtBytes(est)}</span>` : '');
}

function renderQueue() {
  const list = $('#fileList');
  closeRowMenu(false);            // its row may move or go away in the redraw
  const dirs = S.files.filter(x => x.isdir);
  const files = S.files.filter(x => !x.isdir);
  $('#scanOpts').style.display = dirs.length ? '' : 'none';
  const totalCount = files.length + dirs.reduce((a, d) => a + (d.count || 0), 0);
  $('#qCount').textContent = totalCount ? String(totalCount) : '';
  $('#btnClear').hidden = S.files.length === 0;
  const empty = !S.files.length;
  $('#viewWork .stage').classList.toggle('is-empty', empty && (S.wsTab || 'setup') === 'setup');
  $('#queueEmpty').hidden = !empty;
  $('#queueHead').hidden = empty;
  list.hidden = empty;

  if (empty) {
    list.innerHTML = '';
    saveQueue();
    $('#filesTotal').textContent = '';
    $('#filesDir').textContent = '';
    renderWhispers();
    renderNamePreview();
    renderDiskBudget();
    renderRunState();
    renderTelemetry();
    return;
  }

  const tps = targetPixelSize();
  const rows = [];
  // results of the last batch in this workspace, by input file
  const jobMode = S.form.mode === 'cog' ? 'cog' : 'compress';
  const done = {};
  for (const r of (S.job?.results || [])) if (r.input && r.mode === jobMode) done[fkey(r.input)] = r;

  // a folder row sums up the results of the rasters found inside it
  const dirStatus = (k, f) => {
    const pre = k.replace(/\\+$/, '') + '\\';
    const inside = Object.keys(done).filter(rk => rk.startsWith(pre)).map(rk => done[rk]);
    const okN = inside.filter(r => r.status === 'OK').length;
    const failN = inside.filter(r => !['OK', 'SKIPPED', 'SKIPPED_LARGER'].includes(r.status)).length;
    if (failN) return `<span class="badge err">${okN} done, ${failN} failed</span>`;
    if (inside.length) return `<span class="badge ok">${okN}${f.count ? ' of ' + f.count : ''} done</span>`;
    if (jobActive() && S.runSet.has(k)) return '<span class="badge">Waiting</span>';
    return '';
  };

  // the file being written: the batch reports it by name (COG: stem, Compress: file name);
  // its index counts the expanded folder list, so it cannot address a row here
  const running = jobActive();
  const curName = running ? String(S.job?.file_name || '').toLowerCase() : '';

  S.files.forEach((f, idx) => {
    const k = fkey(f.path);
    const nmL = baseName(f.path).toLowerCase();
    const active = !f.isdir && !!curName && S.runSet.has(k) && !done[k]
      && (curName === nmL || curName === nmL.replace(/\.[^.]+$/, ''));
    if (f.isdir) {
      rows.push(`<div class="fcard qrow dir${f.exists ? '' : ' missing'}" role="listitem" tabindex="0" data-idx="${idx}" draggable="true">
        <span class="q-ic">${ICON.folder}</span>
        <div class="q-name"><span class="fc-name" title="${esc(f.path)}">${esc(baseName(f.path))}</span><span class="q-dir" title="${esc(dirName(f.path))}"><bdi>${esc(dirName(f.path) || 'Folder')}</bdi></span></div>
        <div class="q-type">Folder<span>${f.count != null ? `${f.count} raster${f.count === 1 ? '' : 's'}${S.form.recursive ? ', with subfolders' : ''}` : 'Scanning…'}</span></div>
        <div class="q-size r">${f.count != null ? fmtBytes(f.size_bytes) : ''}</div>
        <div class="q-plan">${S.form.auto_route ? '<span class="codec">Per raster</span>' : `<span class="codec">${esc(codecLabel(S.form.compression))}</span>`}</div>
        <div class="fc-st">${dirStatus(k, f)}</div>
        <div class="fc-acts"><button class="btn xs ghost icon fc-rm" data-rm="${idx}" type="button" title="Remove from the list" aria-label="Remove ${esc(baseName(f.path))} from the list">${ICON.x}</button><button class="btn xs ghost icon fc-more" data-menu="${idx}" type="button" aria-haspopup="menu" aria-expanded="false" aria-label="Actions for ${esc(baseName(f.path))}">${ICON.more}</button></div>
      </div>`);
      return;
    }

    const inf = S.finfo[k];
    const iss = fileIssues(inf, f.path);
    const isOob = S.form.mode === 'cog' && S.form.clip_enabled && S.clipByFile[k]?.status === 'outside';
    const dr = (!S.dryStale && S.dryByFile[k]?.status === 'ok') ? S.dryByFile[k] : null;
    const res = done[k];
    let dims = '', typeLine = '', stHtml = '';

    if (inf && inf.ok) {
      if (tps && inf.pixel_size) {
        const nw = Math.max(1, Math.round(inf.width * Math.abs(inf.pixel_size[0]) / tps));
        const nh = Math.max(1, Math.round(inf.height * Math.abs(inf.pixel_size[1]) / tps));
        dims = `<b>${nw.toLocaleString()} × ${nh.toLocaleString()} px</b>`;
      } else {
        dims = `${inf.width.toLocaleString()} × ${inf.height.toLocaleString()} px`;
      }
      const tparts = [`${inf.bands} band${inf.bands === 1 ? '' : 's'}`, esc(inf.dtype || '')];
      if (inf.pixel_size) {
        const cur = Math.abs(inf.pixel_size[0]);
        const curStr = cur < 0.01 ? cur.toExponential(1) : String(Number(cur.toFixed(3)));
        tparts.push(tps ? `${curStr} → ${esc(String(tps))}${inf.units ? ' ' + esc(inf.units) : ''}` : `${curStr}${inf.units ? ' ' + esc(inf.units) : ''}`);
      }
      typeLine = tparts.filter(Boolean).join(', ');

      // problems first, then what happened, then plain information. The routed codec
      // ('acc') is not repeated here: the Output plan column already shows it.
      const blocking = iss.filter(i => i.lvl === 'err' || i.lvl === 'warn');
      const info = iss.filter(i => i.lvl === 'ok');
      const issueBadge = i => `<span class="badge ${i.lvl}" title="${esc(i.tip || i.msg)}">${esc(i.msg)}</span>`;
      if (active) {
        const sp = Math.max(0, Math.min(100, S.job?.pct || 0));
        stHtml = `<div class="rowprog"><b class="rp-stage">${esc(S.job?.stage || 'Working')}</b><div class="bar rp-bar" role="progressbar" aria-label="${esc(baseName(f.path))}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(sp)}"><i style="width:${sp}%"></i></div></div>`;
      } else if (blocking.length) {
        stHtml = issueBadge(blocking[0]);
      } else if (running && !S.runSet.has(k)) {
        stHtml = '<span class="badge acc">Next batch</span>';
      } else if (res && res.status === 'OK') {
        const rp = res.reduction_pct || 0;
        stHtml = `<span class="badge ok" title="${res.verified ? 'Written and checked against its source' : 'Written'}${res.output ? ': ' + esc(res.output) : ''}">${res.verified ? 'Checked, ' : 'Done, '}${rp >= 0 ? Math.round(rp) + '% smaller' : Math.round(-rp) + '% larger'}</span>`;
      } else if (res && (res.status === 'SKIPPED' || res.status === 'SKIPPED_LARGER')) {
        stHtml = `<span class="badge">${res.status === 'SKIPPED_LARGER' ? 'Kept original' : 'Skipped'}</span>`;
      } else if (res) {
        stHtml = `<span class="badge err" title="${esc(res.status)}">Failed</span>`;
      } else if (running) {
        stHtml = '<span class="badge">Waiting</span>';
      } else if (info.length) {
        stHtml = issueBadge(info[0]);
      } else {
        stHtml = '<span class="badge">Ready</span>';
      }
    } else if (inf && inf.error) {
      typeLine = 'Cannot be read as a raster';
      stHtml = `<span class="badge err" title="${esc(inf.error)}">Unreadable</span>`;
    } else if (S.engine) {
      typeLine = 'Reading metadata…';
    }

    const thumb = S.rowThumbs[k] && S.rowThumbs[k] !== 'none' ? S.rowThumbs[k] : '';
    const lead = thumb ? `<img src="${thumb}" alt="">` : active ? '<span class="spin" aria-hidden="true"></span>' : ICON.file;
    const nm = baseName(f.path);
    rows.push(`<div class="fcard qrow${f.exists ? '' : ' missing'}${isOob ? ' oob' : ''}${active ? ' active' : ''}" role="listitem" tabindex="0" data-idx="${idx}" draggable="true" aria-label="${esc(nm)}">
      <span class="q-ic${thumb ? ' has-thumb' : ''}">${lead}</span>
      <div class="q-name"><span class="fc-name" title="${esc(f.path)}">${esc(nm)}</span><span class="q-dir" title="${esc(dirName(f.path))}"><bdi>${esc(dirName(f.path))}</bdi></span></div>
      <div class="q-type">${dims}<span>${typeLine}</span></div>
      <div class="q-size r">${fmtBytes(f.size_bytes)}</div>
      <div class="q-plan">${queuePlan(f, inf, dr)}</div>
      <div class="fc-st">${stHtml}</div>
      <div class="fc-acts">
        <button class="btn xs fc-txt" data-insp="${idx}" type="button" title="Inspect raster" aria-label="Inspect ${esc(nm)}">Inspect</button>
        <button class="btn xs fc-txt" data-bench="${idx}" type="button" title="Test codecs in Advisor" aria-label="Advisor: test codecs on ${esc(nm)}">Advisor</button>
        <button class="btn xs ghost icon fc-rm" data-rm="${idx}" type="button" title="Remove from the list" aria-label="Remove ${esc(nm)} from the list">${ICON.x}</button>
        <button class="btn xs ghost icon fc-more" data-menu="${idx}" type="button" aria-haspopup="menu" aria-expanded="false" aria-label="Actions for ${esc(nm)}">${ICON.more}</button>
      </div>
    </div>`);
  });

  // keep keyboard focus and scroll position across a redraw (it also runs during a batch)
  const ae = document.activeElement;
  let refocus = null;
  if (ae && list.contains(ae)) {
    const row = ae.closest('.qrow');
    if (row) refocus = { idx: row.dataset.idx, attr: ['data-insp', 'data-bench', 'data-rm', 'data-menu'].find(a => ae.hasAttribute(a)) };
  }
  const top = list.scrollTop;
  list.innerHTML = rows.join('');
  list.scrollTop = top;
  setTimeout(pumpRowThumbs, 0);
  if (refocus) {
    const row = list.querySelector(`.qrow[data-idx="${refocus.idx}"]`);
    const el = row && (refocus.attr ? row.querySelector(`[${refocus.attr}]`) : row);
    if (el) el.focus({ preventScroll: true });
  }
  saveQueue();
  const totBytes = S.files.reduce((a, x) => a + (x.size_bytes || 0), 0);
  $('#filesTotal').textContent = `${totalCount} raster${totalCount === 1 ? '' : 's'}, ${fmtBytes(totBytes)}`;
  const commonDirs = new Set(files.map(f => dirName(f.path)).filter(Boolean));
  $('#filesDir').textContent = commonDirs.size === 1 ? [...commonDirs][0] : '';

  renderWhispers();
  renderNamePreview();
  renderDiskBudget();
  renderRunState();
  renderTelemetry();
}

let _diskTimer = null;
function refreshDisk() {
  clearTimeout(_diskTimer);
  _diskTimer = setTimeout(async () => {
    const p = S.form.same_folder ? (S.files[0] ? (S.files[0].isdir ? S.files[0].path : dirName(S.files[0].path)) : '') : S.form.output_folder;
    if (!p) { S.disk = null; renderDiskBudget(); return; }
    try {
      S.disk = await api('/api/diskfree', { path: p });
    } catch { S.disk = null; }
    renderDiskBudget();
    renderRunState();
  }, 220);
}
