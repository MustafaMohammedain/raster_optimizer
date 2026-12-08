'use strict';
// Raster Optimizer interface, part 4 of 10: the settings form, presets, sample dry-run, disk budget, clip check.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Form, Presets, Settings Dot, Whispers & Preview ──────────────────────────
let _saveTimer = null;
function scheduleSaveForm() {
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(() => api('/api/settings', { form: S.form }).catch(() => {}), 350);
}

function markDryRunStale() {
  if (S.dryRun) S.dryStale = true;
}

// Same rule as the engine (rasteropt/common.py route_codec): a 4th band is
// only transparency when it is marked as alpha - RGB + NIR stays lossless.
function routedCodecFor(inf) {
  if (!inf || !inf.ok) return null;
  const zstdOk = !S.engine || !!S.engine.zstd;
  if (inf.has_color_table || inf.nbits === 1) return 'DEFLATE';
  if (['Float16', 'Float32', 'Float64'].includes(inf.dtype)) return zstdOk ? 'ZSTD' : 'DEFLATE';
  if (inf.dtype === 'Byte' && (inf.bands === 3 || (inf.bands === 4 && inf.alpha_last && !inf.alpha_suspect))) return 'JPEG';
  return zstdOk ? 'ZSTD' : 'DEFLATE';
}

function updateSettingsDot() {
  const f = S.form;
  const mod = (
    !f.multithread ||
    String(f.files_at_once) !== 'auto' ||
    Number(f.cache_mb || 0) !== 0 ||
    !!f.sparse_tiles ||
    !!f.keep_smaller ||
    String(f.bigtiff) !== 'IF_SAFER' ||
    String(f.notify) !== 'both'
  );
  $('#settingsDot').hidden = !mod;
}

function paintRange(el) {
  const lo = Number(el.min || 0), hi = Number(el.max || 100), v = Number(el.value);
  el.style.setProperty('--p', (hi > lo ? Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100)) : 0) + '%');
}
document.addEventListener('input', e => { if (e.target instanceof HTMLInputElement && e.target.type === 'range') paintRange(e.target); });

function lercSupported(comp, isCog, eng) {
  if (!eng) return true;
  if (isCog) {
    if (comp === 'LERC') return !!(eng.cog_lerc ?? (eng.cog && eng.lerc));
    if (comp === 'LERC_DEFLATE') return !!(eng.cog_lerc_deflate ?? (eng.cog && eng.lerc));
    if (comp === 'LERC_ZSTD') return !!(eng.cog_lerc_zstd ?? (eng.cog && eng.lerc && eng.zstd));
  } else {
    if (comp === 'LERC') return !!eng.lerc;
    if (comp === 'LERC_DEFLATE') return !!(eng.lerc_deflate ?? eng.lerc);
    if (comp === 'LERC_ZSTD') return !!(eng.lerc_zstd ?? (eng.lerc && eng.zstd));
  }
  return false;
}

function syncFormToDom() {
  const f = S.form;
  const setSeg = (sel, val) => $$(sel + ' button').forEach(b => b.classList.toggle('on', String(b.dataset.v) === String(val)));
  setSeg('#segComp', f.compression);
  setSeg('#segEffort', f.effort);

  $$('[data-k]').forEach(el => {
    const k = el.dataset.k;
    if (!(k in f)) return;
    if (el.type === 'checkbox') el.checked = !!f[k];
    else if (el.value !== String(f[k] ?? '')) el.value = String(f[k] ?? '');
  });

  $('#zlevelVal').textContent = f.zlevel;
  $('#zstdVal').textContent = f.zstd_level;
  $('#jqVal').textContent = f.jpeg_quality;
  $('#lblQuality').textContent = f.compression === 'WEBP' ? 'WebP quality' : 'JPEG quality';
  $$('#zlevelChips button').forEach(b => b.classList.toggle('on', Number(b.dataset.val) === Number(f.zlevel)));
  $$('#zstdChips button').forEach(b => b.classList.toggle('on', Number(b.dataset.val) === Number(f.zstd_level)));
  $$('#jqChips button').forEach(b => b.classList.toggle('on', Number(b.dataset.val) === Number(f.jpeg_quality)));
  const mzeNum = Number(f.max_z_error || 0);
  $$('#mzeChips button').forEach(b => b.classList.toggle('on', Number(b.dataset.val) === mzeNum));
  $$('input[type="range"]').forEach(paintRange);
  syncChoiceAria();

  renderFormVisibility();
  updateSettingsDot();
  renderWhispers();
  renderNamePreview();
  renderOptPreview();
  renderPresetState();
  renderDiskBudget();
  renderRunState();
  renderTelemetry();
}

function renderFormVisibility() {
  const f = S.form;
  const isCog = f.mode === 'cog';
  const comp = f.compression;
  const isLossy = LOSSY.has(comp);
  const isLerc = LERC.has(comp);
  const auto = !!f.auto_route;

  const eng = S.engine;
  $('#btnCompZstd').disabled = !!(eng && !eng.zstd);
  $('#btnCompWebp').disabled = !!(eng && !(isCog ? eng.cog_webp : eng.webp));
  $('#btnCompLerc').disabled = !!(eng && !lercSupported('LERC', isCog, eng));
  $('#btnCompLercDeflate').disabled = !!(eng && !lercSupported('LERC_DEFLATE', isCog, eng));
  $('#btnCompLercZstd').disabled = !!(eng && !lercSupported('LERC_ZSTD', isCog, eng));
  $('#preDemSub').textContent = (eng && !eng.zstd) ? 'DEFLATE · Float P3' : 'ZSTD · Float P3';
  $('#presetRail [data-preset="dem"]').title = 'DEM / DSM · ' + $('#preDemSub').textContent;
  for (const [k, d] of Object.entries(PRESET_DESC[isCog ? 'cog' : 'compress'])) {
    const b = $(`#presetRail [data-preset="${k}"]`);
    if (b) { b.querySelector('small').textContent = d; b.title = d; }
  }

  $('#btnAutoRoute').classList.toggle('on', auto);
  $('#btnAutoRoute').setAttribute('aria-pressed', auto);
  $('#autoRouteBanner').hidden = !auto;
  $('#rowCodec').style.display = auto ? 'none' : '';

  $('#rowEffort').style.display = (isCog && (auto || comp === 'DEFLATE' || comp === 'ZSTD' || comp === 'LERC_DEFLATE' || comp === 'LERC_ZSTD')) ? '' : 'none';
  $('#rowZlevel').style.display = (!isCog && (auto || comp === 'DEFLATE' || comp === 'LERC_DEFLATE')) ? '' : 'none';
  $('#rowZstdLevel').style.display = (!isCog && (auto || comp === 'ZSTD' || comp === 'LERC_ZSTD')) ? '' : 'none';
  $('#rowQuality').style.display = (auto || isLossy) ? '' : 'none';
  $('#rowMaxZError').style.display = (!auto && isLerc) ? '' : 'none';
  $('#rowPredictor').style.display = (!isCog && !auto && !isLossy && !isLerc) ? '' : 'none';

  const mzeVal = Number(f.max_z_error || 0);
  $('#mzeWhisper').textContent = (isFinite(mzeVal) && mzeVal > 0)
    ? `Error-bounded (±${mzeVal} per pixel · lossy)`
    : '0 = lossless (exact pixel values)';

  // Tiling & Overviews: Open card in Optimize, Collapsed fold (Off by default) in Compress
  $('#cardTileCog').hidden = !isCog;
  $('#foldTiling').hidden = isCog;
  $('#rowOvrResamp').style.display = f.overviews ? '' : 'none';
  $('#rowCompBlock').style.display = f.compress_tiled ? '' : 'none';
  $('#rowCompOvrResamp').style.display = f.compress_overviews ? '' : 'none';

  const tileParts = [];
  if (f.compress_tiled) tileParts.push(`Tiled ${f.compress_blocksize} px`);
  if (f.compress_overviews) tileParts.push('Overviews');
  $('#compTileBadge').textContent = tileParts.length ? tileParts.join(', ') : 'Off';

  // the closed setting rows show what is set inside them
  const vis = id => $(id).style.display !== 'none';
  const codecName = codecLabel(comp);
  const cparts = auto ? [] : [codecName];
  if (vis('#rowMaxZError')) cparts.push(mzeVal > 0 ? `±${mzeVal}` : 'lossless');
  if (vis('#rowEffort')) cparts.push({ fast: 'Fast', balanced: 'Balanced', max: 'Smallest' }[f.effort] || f.effort);
  if (vis('#rowZlevel')) cparts.push(auto ? `DEFLATE ${f.zlevel}` : `level ${f.zlevel}`);
  if (vis('#rowZstdLevel')) cparts.push(auto ? `ZSTD ${f.zstd_level}` : `level ${f.zstd_level}`);
  if (vis('#rowQuality')) cparts.push(`quality ${f.jpeg_quality}`);
  $('#compFoldVal').textContent = cparts.join(' · ') || (auto ? 'Auto-route' : codecName);
  $('#compFoldVal').title = auto ? 'Auto-route: a codec for each raster' : (COMP_HINTS[comp] || '');
  $('#tileFoldVal').textContent = `${f.blocksize} px · overviews ${f.overviews ? 'on' : 'off'}`;
  const tparts = [f.pixel_size_enabled && 'Resample', f.clip_enabled && 'Clip mask', f.mask_black && 'Mask black border'].filter(Boolean);
  $('#transFoldVal').textContent = tparts.length ? tparts.join(', ') : 'None';

  // Compact 1-Row Transforms (Optimize only)
  $('#cardTransforms').hidden = !isCog;
  $('#resampBody').hidden = !f.pixel_size_enabled;
  $('#clipBody').hidden = !f.clip_enabled;
  $('#maskBlackBody').hidden = !f.mask_black;
  $('#transPanels').hidden = !(f.pixel_size_enabled || f.clip_enabled || f.mask_black);
  $('#clipNodataField').style.display = f.clip_mode === 'alpha' ? 'none' : '';

  const clipAdvCustom = !!(
    (f.clip_where || '').trim() ||
    f.clip_mode !== 'auto' ||
    (f.clip_nodata || '').trim() ||
    !f.clip_crop ||
    !!f.clip_all_touched
  );
  $('#clipAdvBadge').hidden = !clipAdvCustom;

  $('#rowOutFolder').style.display = f.same_folder ? 'none' : '';

  const units = new Set(S.files.map(x => S.finfo[fkey(x.path)]?.units).filter(Boolean));
  $('#resampUnits').textContent = units.size === 1 ? [...units][0] : (units.size > 1 ? 'CRS' : '');
}

function renderWhispers() {
  const f = S.form;
  const inspected = S.files.filter(x => !x.isdir).map(x => S.finfo[fkey(x.path)]).filter(i => i && i.ok);

  const pw = $('#predWhisper');
  if (f.predictor === 'auto' && inspected.length) {
    const picks = new Set(inspected.map(i => {
      if (['Float16', 'Float32', 'Float64'].includes(i.dtype)) return 'P3 (Float)';
      if (i.has_color_table) return 'P1 (Palette)';
      return 'P2 (Int)';
    }));
    pw.textContent = picks.size === 1 ? `→ ${[...picks][0]}` : `→ ${[...picks].join(' / ')}`;
  } else pw.textContent = '';

  const ovrPick = inspected.length
    ? (() => {
      const picks = new Set(inspected.map(i => i.has_color_table ? 'Nearest' : 'Average'));
      return picks.size === 1 ? `→ ${[...picks][0]}` : '→ Avg / Near';
    })()
    : '';
  $('#ovrWhisper').textContent = f.resampling === 'AUTO' ? ovrPick : '';
  $('#compOvrWhisper').textContent = f.compress_resampling === 'AUTO' ? ovrPick : '';
}

function renderNamePreview() {
  const el = $('#namePreview');
  const first = S.files.find(x => !x.isdir);
  if (!first) { el.innerHTML = ''; return; }
  const srcName = baseName(first.path);
  const sfx = S.form.output_suffix ?? '';
  const outName = `${stemName(first.path)}${sfx}.tif`;
  el.innerHTML = `<span>${esc(srcName)}</span> &rarr; <b>${esc(outName)}</b>`;
}

function buildOptsPreview() {
  const f = effectiveCfg();
  const opts = [];
  if (f.mode === 'cog') {
    opts.push('-of COG', `COMPRESS=${f.auto_route ? 'AUTO(per-file)' : f.compression}`, `BLOCKSIZE=${f.blocksize}`, `BIGTIFF=${f.bigtiff}`);
    if (f.auto_route || LOSSY.has(f.compression)) opts.push(`QUALITY=${f.jpeg_quality}`);
    if (!f.auto_route && LERC.has(f.compression)) {
      opts.push(`MAX_Z_ERROR=${f.max_z_error}`);
      if (f.compression === 'LERC_DEFLATE' || f.compression === 'LERC_ZSTD') {
        const lv = f.compression === 'LERC_ZSTD' ? { fast: 1, balanced: 3, max: 9 }[f.effort]
                 : { fast: 1, balanced: 6, max: 9 }[f.effort];
        if (lv) opts.push(`LEVEL=${lv}`);
      }
    } else if (f.auto_route || !LOSSY.has(f.compression)) {
      opts.push('PREDICTOR=AUTO(2/3)');
      const lv = f.compression === 'ZSTD' ? { fast: 1, balanced: 3, max: 9 }[f.effort]
               : { fast: 1, balanced: 6, max: 9 }[f.effort];
      if (lv) opts.push(`LEVEL=${lv}`);
    }
    if (f.overviews) {
      opts.push(`OVERVIEW_RESAMPLING=${f.resampling}`);
      if (!f.auto_route && LERC.has(f.compression)) {
        opts.push(`OVERVIEW_COMPRESS=${f.compression}`, `MAX_Z_ERROR_OVERVIEW=${f.max_z_error}`);
      }
    } else {
      opts.push('OVERVIEWS=NONE');
    }
    if (f.sparse_tiles) opts.push('SPARSE_OK=TRUE');
    if (f.mask_black) opts.push('MASK_BLACK=(0,0,0)->ALPHA');
    if (f.pixel_size_enabled && f.pixel_size) opts.push(`-tr ${f.pixel_size} ${f.pixel_size} (${f.pixel_resampling})`);
    if (f.clip_enabled && f.clip_path) opts.push(`-cutline "${baseName(f.clip_path)}"`);
  } else {
    opts.push('-of GTiff', `COMPRESS=${f.auto_route ? 'AUTO(per-file)' : f.compression}`);
    if (f.auto_route || f.compression === 'DEFLATE' || f.compression === 'LERC_DEFLATE') opts.push(`ZLEVEL=${f.zlevel}`);
    if (f.auto_route || f.compression === 'ZSTD' || f.compression === 'LERC_ZSTD') opts.push(`ZSTD_LEVEL=${f.zstd_level}`);
    if (f.auto_route || f.compression === 'JPEG') opts.push(`JPEG_QUALITY=${f.jpeg_quality}`, 'PHOTOMETRIC=YCBCR');
    else if (f.compression === 'WEBP') opts.push(`WEBP_LEVEL=${f.jpeg_quality}`);
    if (!f.auto_route && LERC.has(f.compression)) {
      opts.push(`MAX_Z_ERROR=${f.max_z_error}`);
    } else if (f.auto_route || !LOSSY.has(f.compression)) {
      opts.push(`PREDICTOR=${f.auto_route ? 'AUTO' : String(f.predictor).toUpperCase()}`);
    }
    if (f.tiled) opts.push('TILED=YES', `BLOCKXSIZE=${f.blocksize}`, `BLOCKYSIZE=${f.blocksize}`);
    else opts.push('TILED=NO');
    opts.push(`BIGTIFF=${f.bigtiff}`);
    if (f.sparse_tiles) opts.push('SPARSE_OK=TRUE');
    if (f.overviews) {
      opts.push(`OVERVIEWS=INTERNAL(${f.resampling})`);
      if (!f.auto_route && LERC.has(f.compression)) opts.push(`MAX_Z_ERROR_OVERVIEW=${f.max_z_error}`);
    }
  }
  opts.push(`NUM_THREADS=${f.multithread ? 'ALL_CPUS' : '1'}`);
  return opts.join('  ');
}

function renderOptPreview() { $('#optPreview').textContent = buildOptsPreview(); }

function applyPreset(key) {
  const p = PRESETS[key];
  if (!p) return;
  const patch = { ...(p[S.form.mode] || p.cog), auto_route: false };
  if (patch.compression === 'ZSTD' && S.engine && !S.engine.zstd) patch.compression = 'DEFLATE';
  Object.assign(S.form, patch);
  S.lastPreset = key;
  markDryRunStale();
  syncFormToDom();
  scheduleSaveForm();
  renderQueue();
}

function renderPresetState() {
  const eng = S.engine;
  let matched = null;
  $$('#presetRail [data-preset]').forEach(btn => {
    const k = btn.dataset.preset;
    const p = PRESETS[k][S.form.mode];
    const eq = !S.form.auto_route && Object.entries(p).every(([pk, pv]) => {
      if (pk === 'compression' && pv === 'ZSTD' && eng && !eng.zstd) return S.form[pk] === 'DEFLATE';
      return String(S.form[pk]) === String(pv);
    });
    btn.classList.toggle('on', eq);
    btn.setAttribute('aria-pressed', eq ? 'true' : 'false');
    if (eq) matched = k;
  });
  const pname = S.form.auto_route ? 'Auto-route' : matched ? PRESETS[matched].label : 'Custom';
  $('#drawerLbl').textContent = `Configure · ${pname}`;
  const st = $('#fmtState');
  if (matched || S.form.auto_route) { st.className = 'fstate'; st.textContent = ''; }
  else if (S.lastPreset && PRESETS[S.lastPreset]) {
    st.className = 'fstate mod';
    st.innerHTML = `Modified <button type="button" id="btnResetPreset">Reset</button>`;
    $('#btnResetPreset').onclick = () => applyPreset(S.lastPreset);
  } else { st.className = 'fstate'; st.textContent = ''; }
  renderRecipes();
}

function renderRecipes() {
  const row = $('#recipeRow');
  const names = Object.keys(S.recipes || {});
  if (!names.length) { row.hidden = true; row.innerHTML = ''; updatePresetArrows(); return; }
  row.hidden = false;
  row.innerHTML = names.map(n =>
    `<button class="rchip" type="button" data-recipe="${esc(n)}" title="Apply saved preset: ${esc(n)}">
      <span>${esc(n)}</span><span class="del" data-delrec="${esc(n)}" title="Delete preset">&times;</span>
    </button>`
  ).join('');
  requestAnimationFrame(updatePresetArrows);
}

// ── Pre-Batch Sample Dry-Run Estimator & Smart Disk Budget Planner ───────────
// A raster the batch will not write with the current settings (a codec its data cannot take, or
// outside the clip): it fails or is skipped, so it adds nothing to the output.
function blockedFile(f, inf = S.finfo[fkey(f.path)]) {
  return !f.isdir && fileIssues(inf, f.path).some(i => i.lvl === 'err');
}

function estimateBytesForFile(f, inf) {
  if (blockedFile(f, inf)) return 0;
  const dr = S.dryByFile[fkey(f.path)];
  if (dr && dr.status === 'ok' && dr.est_bytes != null && !S.dryStale) return dr.est_bytes;
  const cfg = effectiveCfg();
  const sz = f.size_bytes || 0;
  if (!inf || !inf.ok) return sz * 0.55;
  const raw = inf.raw_bytes || sz;
  const comp = cfg.auto_route ? (routedCodecFor(inf) || 'DEFLATE') : cfg.compression;
  let ratio = 0.45;
  if (comp === 'JPEG') ratio = 0.08 + (cfg.jpeg_quality - 40) * 0.0022;
  else if (comp === 'WEBP') ratio = 0.065 + (cfg.jpeg_quality - 40) * 0.0018;
  else if (LERC.has(comp)) ratio = Number(cfg.max_z_error || 0) > 0 ? 0.22 : (inf.dtype?.startsWith('Float') ? 0.30 : 0.42);
  else if (comp === 'ZSTD') ratio = inf.dtype?.startsWith('Float') ? 0.34 : 0.44;
  else if (comp === 'DEFLATE') ratio = inf.dtype?.startsWith('Float') ? 0.36 : 0.46;
  else ratio = 0.54;
  return Math.min(raw, Math.max(4096, raw * ratio * (cfg.overviews ? 1.33 : 1.0)));
}

function estimateOutputBytes() {
  if (S.dryRun && !S.dryStale && S.dryRun.total_est_bytes != null) {
    // the sample also measured rasters that will not be written: take them out again
    const d = S.dryRun, all = d.sampled_count === d.total_count;
    const ratio = d.total_src_bytes ? d.total_est_bytes / d.total_src_bytes : 0;
    let t = d.total_est_bytes;
    for (const x of S.files) {
      if (!blockedFile(x)) continue;
      const dr = S.dryByFile[fkey(x.path)];
      t -= all ? (dr && dr.status === 'ok' && dr.est_bytes != null ? dr.est_bytes : 0) : (x.size_bytes || 0) * ratio;
    }
    return Math.max(0, t);
  }
  let sum = 0;
  for (const x of S.files) {
    if (x.isdir) sum += (x.size_bytes || 0) * 0.5;
    else sum += estimateBytesForFile(x, S.finfo[fkey(x.path)]);
  }
  return sum;
}

async function runDryRun() {
  if (S.dryBusy) return;
  if (!S.engine) { toast('Select a GDAL environment first.', 'err'); openDeps(); return; }
  if (!S.files.length) { toast('Add at least one raster or folder first.', 'info'); return; }
  S.dryBusy = true;
  renderDiskBudget();
  try {
    const cfg = effectiveCfg({
      input_files: S.files.filter(x => !x.isdir).map(x => x.path),
      input_folders: S.files.filter(x => x.isdir).map(x => x.path),
    });
    const res = await api('/api/dryrun', { cfg });
    S.dryRun = res;
    S.dryStale = false;
    S.dryByFile = {};
    for (const r of res.files || []) S.dryByFile[fkey(r.path)] = r;
    if (res.disk && res.disk.free != null) S.disk = res.disk;
    toast(`Sample measured in ${res.sample_ms} ms (${res.sampled_count} raster${res.sampled_count === 1 ? '' : 's'} sampled).`, 'ok');
  } catch (e) {
    toast('Dry-run failed: ' + e.message, 'err');
  } finally {
    S.dryBusy = false;
    renderDiskBudget();
    renderQueue();
    renderTelemetry();
    renderRunState();
  }
}

function renderDiskBudget() {
  const btn = $('#btnDryRun');
  const running = jobActive();
  btn.disabled = S.dryBusy || !S.files.length || !S.engine || running;
  btn.hidden = running;
  btn.innerHTML = S.dryBusy ? '<span class="spin" style="width:12px;height:12px"></span><span>Sampling…</span>' : 'Sample Dry-Run';

  const hasFiles = S.files.length > 0;
  $('#sumStrip').hidden = !hasFiles;
  $('#dropZone').hidden = !hasFiles;
  $('#dropZoneTxt').textContent = running
    ? 'Files you add now can be queued for the next batch'
    : 'Drop more rasters or folders here to add them';
  if (!hasFiles) return;

  const count = S.files.filter(x => !x.isdir).length + S.files.filter(x => x.isdir).reduce((a, d) => a + (d.count || 0), 0);
  const total = S.files.reduce((a, x) => a + (x.size_bytes || 0), 0);
  const blocked = S.files.filter(x => blockedFile(x));
  const nb = blocked.length;
  const totalWritten = total - blocked.reduce((a, x) => a + (x.size_bytes || 0), 0);   // inputs that get an output
  const est = estimateOutputBytes();
  const measured = !!(S.dryRun && !S.dryStale);
  const stale = !!(S.dryRun && S.dryStale);

  $('#sumIn').textContent = fmtBytes(total);
  $('#sumInSub').textContent = `${count} raster${count === 1 ? '' : 's'}`;

  $('#sumOut').textContent = (measured ? '' : '≈ ') + fmtBytes(est);
  const outSub = $('#sumOutSub');
  outSub.textContent = measured
    ? `Measured (${S.dryRun.sampled_count}/${S.dryRun.total_count})` + (S.dryRun.total_est_seconds ? ` · about ${fmtTime(S.dryRun.total_est_seconds)}` : '')
    : stale ? 'Re-sample' : 'Heuristic';
  if (nb) outSub.textContent += ` · ${nb} not written`;
  outSub.className = stale || nb ? 'warn' : '';
  $('#sumOutTile').title = measured ? 'Measured on a sample of each raster' : 'Rough estimate. Use “Sample Dry-Run” for a closer figure.';

  const pct = totalWritten > 0 ? Math.round((totalWritten - est) / totalWritten * 100) : 0;
  $('#sumSave').textContent = !totalWritten ? '—' : pct >= 0 ? `${pct}% smaller` : `${-pct}% larger`;
  $('#sumSaveTile').className = 'sum-tile' + (totalWritten && pct > 0 ? ' ok' : totalWritten && pct < 0 ? ' warn' : '');
  $('#sumSaveSub').textContent = (measured ? 'Measured' : 'Estimated') + (nb ? ` on ${count - nb} of ${count} rasters` : '');

  const free = S.disk?.free ?? null;
  const tile = $('#sumDiskTile');
  if (free != null && free > 0) {
    const p = est / free * 100, rem = free - est;
    const cls = p >= 95 ? 'err' : p >= 70 ? 'warn' : '';
    const verdict = p >= 95 ? 'Insufficient space' : p >= 70 ? 'Disk space tight' : 'Fits comfortably';
    const kind = /^[a-z]+$/i.test(S.disk.kind || '') ? ` (${S.disk.kind.toUpperCase()})` : '';
    $('#sumDisk').textContent = `${fmtBytes(free)} free`;
    $('#sumDiskSub').textContent = verdict + (S.disk.drive ? ` on ${S.disk.drive}${kind}` : '');
    tile.className = 'sum-tile' + (cls ? ' ' + cls : '');
    tile.title = rem >= 0 ? `After the batch: ${fmtBytes(rem)} left` : `Short by ${fmtBytes(-rem)}`;
  } else {
    $('#sumDisk').textContent = '—';
    $('#sumDiskSub').textContent = 'Choose an output folder for the drive check';
    tile.className = 'sum-tile';
    tile.title = '';
  }
}

// ── Instant Out-of-Bounds Clip Pre-Flight Checker (No Map) ───────────────────
let _clipTimer = null;
function scheduleClipCheck() {
  clearTimeout(_clipTimer);
  const f = S.form;
  const filePaths = S.files.filter(x => !x.isdir).map(x => x.path);
  if (f.mode !== 'cog' || !f.clip_enabled || !(f.clip_path || '').trim() || !filePaths.length || !S.engine) {
    S.clipCheck = null;
    S.clipByFile = {};
    renderClipBoundsBar();
    renderQueue();
    renderRunState();
    return;
  }
  _clipTimer = setTimeout(runClipCheck, 280);
}

async function runClipCheck() {
  const f = S.form;
  const filePaths = S.files.filter(x => !x.isdir).map(x => x.path);
  if (f.mode !== 'cog' || !f.clip_enabled || !(f.clip_path || '').trim() || !filePaths.length || !S.engine) return;
  S.clipBusy = true;
  renderClipBoundsBar();
  try {
    const res = await api('/api/clipcheck', {
      paths: filePaths,
      clip_path: f.clip_path,
      clip_layer: f.clip_layer || '',
      clip_where: f.clip_where || '',
    });
    S.clipCheck = res;
    S.clipByFile = {};
    for (const r of res.results || []) S.clipByFile[fkey(r.path)] = r;
  } catch (e) {
    S.clipCheck = { error: e.message };
    S.clipByFile = {};
  } finally {
    S.clipBusy = false;
    renderClipBoundsBar();
    renderQueue();
    renderRunState();
  }
}

function removeOutOfBounds() {
  const before = S.files.length;
  S.files = S.files.filter(x => x.isdir || S.clipByFile[fkey(x.path)]?.status !== 'outside');
  const removed = before - S.files.length;
  if (removed > 0) {
    markDryRunStale();
    toast(`Removed ${removed} out-of-bounds raster${removed === 1 ? '' : 's'} from inputs.`, 'ok');
    scheduleClipCheck();
    renderQueue();
    syncBenchQuickPick();
    refreshDisk();
  }
}

function renderClipBoundsBar() {
  const bar = $('#clipBoundsBar');
  if (S.form.mode !== 'cog' || !S.form.clip_enabled || !(S.form.clip_path || '').trim() || !S.files.some(x => !x.isdir)) {
    bar.hidden = true;
    bar.innerHTML = '';
    return;
  }
  bar.hidden = false;
  if (S.clipBusy) {
    bar.className = 'clip-bounds-bar';
    bar.innerHTML = '<span class="spin" style="width:12px;height:12px"></span><span>Checking raster extents against clip polygon&hellip;</span>';
    return;
  }
  if (!S.clipCheck) { bar.hidden = true; return; }
  if (S.clipCheck.error) {
    bar.className = 'clip-bounds-bar err';
    bar.innerHTML = `${ICON.err}<span>${esc(S.clipCheck.error)}</span>`;
    return;
  }
  const sm = S.clipCheck.summary || {};
  const oob = sm.outside || 0;
  const noCrs = sm.no_crs || 0;
  const okCnt = (sm.inside || 0) + (sm.overlap || 0);
  if (oob > 0) {
    bar.className = 'clip-bounds-bar err';
    bar.innerHTML = `${ICON.err}<span><b>${oob} of ${sm.total} raster${sm.total === 1 ? '' : 's'} ${oob === 1 ? 'is' : 'are'} out of bounds</b> (0% overlap).${okCnt ? ` ${okCnt} intersect${okCnt === 1 ? 's' : ''}.` : ''}</span>
      <button class="btn xs danger solid" type="button" id="btnRemoveOob">Remove (${oob})</button>`;
    $('#btnRemoveOob').onclick = removeOutOfBounds;
  } else if (noCrs > 0) {
    bar.className = 'clip-bounds-bar warn';
    bar.innerHTML = `${ICON.warn}<span>${noCrs} raster${noCrs === 1 ? '' : 's'} missing CRS/extent — spatial bounds could not be verified.</span>`;
  } else {
    bar.className = 'clip-bounds-bar';
    bar.innerHTML = `${ICON.ok}<span>${sm.total === 1 ? '<b>1</b> raster intersects' : `All <b>${sm.total}</b> rasters intersect`} the clip polygon (${sm.inside || 0} inside, ${sm.overlap || 0} partial).</span>`;
  }
}
