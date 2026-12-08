'use strict';
// Raster Optimizer interface, part 6 of 10: run checks, starting and cancelling, HTML report, results and log.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Run State & Execution ────────────────────────────────────────────────────
function jobActive() { return !!(S.job && ['running', 'cancelling', 'killed'].includes(S.job.state)); }
function benchActive() { return !!(S.bench && ['running', 'cancelling', 'killed'].includes(S.bench.state)); }

// What stops a batch from starting (null = ready), plus the hints that explain it.
function runChecks() {
  const f = S.form;
  const hints = [];
  let blocker = null;

  if (!S.engine) {
    blocker = 'Select a GDAL environment first';
    hints.push({ cls: 'err', msg: 'No GDAL environment selected.', btn: { label: 'Setup GDAL', fn: openDeps } });
  } else if (f.mode === 'cog' && !S.engine.cog) {
    blocker = 'Selected GDAL has no COG driver';
    hints.push({ cls: 'err', msg: 'Selected GDAL has no COG driver (3.1+ required).', btn: { label: 'Compress', fn: () => setView('compress') } });
  } else if (!S.files.length) {
    blocker = 'Add at least one raster or folder';
  } else if (!f.same_folder && !(f.output_folder || '').trim()) {
    blocker = 'Choose an output folder';
    hints.push({ cls: 'warn', msg: 'Choose an output folder or enable "Same folder".' });
  } else if (f.same_folder && !(f.output_suffix || '').trim()) {
    blocker = 'Set a suffix when saving next to source';
    hints.push({ cls: 'err', msg: 'Set a suffix (e.g. _COG) so outputs do not overwrite inputs.' });
  } else if (f.mode === 'cog' && f.pixel_size_enabled && !targetPixelSize()) {
    blocker = 'Enter a valid target pixel size';
    hints.push({ cls: 'warn', msg: 'Enter a positive target pixel size.' });
  } else if (f.mode === 'cog' && f.clip_enabled && !(f.clip_path || '').trim()) {
    blocker = 'Select a clip polygon file';
    hints.push({ cls: 'warn', msg: 'Select a vector file for Clip mask.' });
  } else if (!f.auto_route && LERC.has(f.compression) && f.max_z_error !== '' && (!isFinite(Number(f.max_z_error)) || Number(f.max_z_error) < 0)) {
    blocker = 'Enter a non-negative LERC max error';
    hints.push({ cls: 'warn', msg: 'LERC max error must be 0 (lossless) or greater.' });
  }
  return { blocker, hints };
}

function renderRunState() {
  const f = S.form;
  const { blocker, hints } = runChecks();

  const oobCount = (f.mode === 'cog' && f.clip_enabled && S.clipCheck?.summary?.outside) || 0;
  if (oobCount > 0 && !blocker) {
    hints.push({
      cls: 'err',
      msg: `${oobCount} raster${oobCount === 1 ? ' is' : 's are'} outside clip bounds.`,
      btn: { label: 'Remove', fn: removeOutOfBounds }
    });
  }

  if (S.files.length && S.disk?.free != null && S.disk.free > 0 && !blocker) {
    const est = estimateOutputBytes();
    if (est >= S.disk.free * 0.95) {
      hints.push({ cls: 'err', msg: `Estimated output (~${fmtBytes(est)}) exceeds free space (${fmtBytes(S.disk.free)}).` });
    }
  }

  let badFiles = 0;
  if (!f.auto_route) {
    for (const x of S.files) {
      if (!x.isdir && fileIssues(S.finfo[fkey(x.path)]).some(i => i.lvl === 'err')) badFiles++;
    }
  }
  if (badFiles && !blocker) {
    hints.push({
      cls: 'warn',
      msg: `${badFiles} file${badFiles === 1 ? '' : 's'} incompatible with ${f.compression}.`,
      btn: { label: 'Auto-route', fn: () => { S.form.auto_route = true; markDryRunStale(); syncFormToDom(); scheduleSaveForm(); renderQueue(); } }
    });
  }

  const rh = $('#runHint');
  rh.innerHTML = '';
  for (const h of hints) {
    const d = document.createElement('div');
    d.className = 'rh ' + (h.cls || '');
    d.innerHTML = (h.cls === 'err' ? ICON.err : ICON.warn) + `<span>${esc(h.msg)}</span>`;
    if (h.btn) {
      const b = document.createElement('button');
      b.className = 'btn xs'; b.type = 'button'; b.textContent = h.btn.label; b.onclick = h.btn.fn;
      d.appendChild(b);
    }
    rh.appendChild(d);
  }

  const btn = $('#btnRun');
  const active = jobActive();
  if (active) {
    const cancelling = S.job.state === 'cancelling';
    btn.disabled = false;
    btn.className = 'btn bigbtn ' + (cancelling ? 'danger solid' : 'danger');
    btn.innerHTML = `${ICON.stop}<span>${cancelling ? 'Force stop' : 'Cancel batch'}</span>`;
    btn.title = cancelling ? 'Stop the engine now' : 'Stop after the current GDAL step (Esc)';
  } else {
    btn.disabled = !!blocker || benchActive();
    btn.className = 'btn primary bigbtn';
    const n = S.files.filter(x => !x.isdir).length + S.files.filter(x => x.isdir).reduce((a, d) => a + (d.count || 0), 0);
    const label = f.mode === 'cog' ? 'Optimize to COG' : 'Compress GeoTIFFs';
    btn.innerHTML = `${ICON.play}<span>${label}</span>`;
    btn.title = blocker || label;
  }

  const extra = active ? S.files.filter(x => !x.isdir && !S.runSet.has(fkey(x.path))).length : 0;
  const qb = $('#btnQueue');
  if (extra > 0) {
    qb.hidden = false;
    qb.classList.toggle('on', S.queueNext);
    qb.textContent = S.queueNext ? `Auto-run ${extra} new file${extra === 1 ? '' : 's'} next (on)` : `Queue ${extra} new file${extra === 1 ? '' : 's'} for next batch`;
  } else { qb.hidden = true; if (active) S.queueNext = false; }   // kept when the batch ends: pollOnce starts the next one
}

async function startBatch(overrideFiles = null) {
  if (jobActive()) {
    if (S.job.state === 'running') {
      const ok = await ask('Cancel batch?', '<p>Stop after the current GDAL step finishes?</p>', 'Cancel batch', true, 'Keep running');
      if (!ok) return;
    }
    api('/api/cancel', {}).catch(e => toast(e.message, 'err'));
    return;
  }
  const files = overrideFiles || S.files.filter(x => !x.isdir).map(x => x.path);
  const folders = overrideFiles ? [] : S.files.filter(x => x.isdir).map(x => x.path);
  const cfg = effectiveCfg({ input_files: files, input_folders: folders });
  S.lastJobCfg = { ...cfg };
  // files already queued when a batch starts are not "new files" for the queue
  // button, also when this batch runs only some of them (retry / auto-run)
  S.runSet = new Set([...files, ...S.files.filter(x => !x.isdir).map(x => x.path)].map(fkey));
  S.logSince = 0;
  $('#log').textContent = '';
  try {
    await api('/api/run', { cfg, form: S.form });
    pollOnce();
  } catch (e) { toast(e.message, 'err'); }
}

// ── Batch Audit Report Export (Self-Contained HTML) ──────────────────────────
function buildAuditReportHtml() {
  const j = S.job;
  const cfg = S.lastJobCfg || effectiveCfg();
  const res = j?.results || [];
  const okRows = res.filter(r => r.status === 'OK');
  const skipRows = res.filter(r => r.status === 'SKIPPED' || r.status === 'SKIPPED_LARGER');
  const failRows = res.filter(r => !['OK', 'SKIPPED', 'SKIPPED_LARGER'].includes(r.status));
  const totOrig = okRows.reduce((a, r) => a + (r.original_bytes || 0), 0);
  const totFin = okRows.reduce((a, r) => a + (r.final_bytes || 0), 0);
  const saved = totOrig - totFin;
  const pct = totOrig > 0 ? (saved / totOrig) * 100 : 0;
  const avgMbs = (j?.elapsed || 0) > 0 ? ((totOrig / 1048576) / j.elapsed).toFixed(1) : '—';
  const nowStr = new Date().toLocaleString();
  const modeLbl = (j?.mode || cfg.mode) === 'compress' ? 'Compress (GeoTIFF)' : 'Optimize (Cloud Optimized GeoTIFF)';
  const finalPctW = totOrig > 0 ? Math.max(2, Math.min(100, Math.round((totFin / totOrig) * 100))) : 100;

  const rowsHtml = res.map((r, i) => {
    const ok = r.status === 'OK';
    const skip = r.status === 'SKIPPED' || r.status === 'SKIPPED_LARGER';
    const cls = ok ? 'ok' : skip ? 'warn' : 'err';
    const stLbl = ok ? (r.verified ? 'OK · checked' : 'OK') : r.status === 'SKIPPED_LARGER' ? 'Kept original' : skip ? 'Skipped' : 'Failed';
    const rp = r.reduction_pct || 0;
    const redTxt = ok ? `${rp >= 0 ? '-' : '+'}${Math.abs(rp).toFixed(1)}%` : '—';
    const note = !ok && !skip ? r.status : ((r.notes || []).join('; ') || '');
    return `<tr>
      <td class="mono">${i + 1}</td>
      <td><b>${esc(r.name || r.stem)}</b><div class="path">${esc(r.output || r.input || '')}</div>${note ? `<div class="note ${cls}">${esc(note)}</div>` : ''}</td>
      <td><span class="pill ${cls}">${esc(stLbl)}</span></td>
      <td class="r mono">${fmtBytes(r.original_bytes)}</td>
      <td class="r mono">${ok ? fmtBytes(r.final_bytes) : '—'}</td>
      <td class="r mono ${ok ? (rp >= 0 ? 'good' : 'warn') : ''}">${redTxt}</td>
      <td class="r mono">${fmtTime(r.elapsed)}</td>
    </tr>`;
  }).join('');

  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Raster Optimizer — Batch Audit Report</title>
<style>
  :root{--bg:#f5f7fb;--card:#ffffff;--border:#dfe4ee;--rule:#edf0f6;--ink:#141821;--muted:#5b6475;--acc:#2f5bd8;--ok:#0f7a53;--ok-bg:#e3f6ee;--warn:#9a5e07;--warn-bg:#fef3df;--err:#b42331;--err-bg:#fdebed}
  @media (prefers-color-scheme:dark){:root{--bg:#0e1014;--card:#161920;--border:#262b36;--rule:#1f232d;--ink:#f2f4f8;--muted:#969fae;--acc:#5b8bf5;--ok:#5ad2a2;--ok-bg:rgba(61,184,139,.15);--warn:#f5be6b;--warn-bg:rgba(233,162,59,.16);--err:#ff8c96;--err-bg:rgba(229,90,102,.16)}}
  @media print{:root{--bg:#fff;--card:#fff;--border:#d4dae6;--rule:#eceff5;--ink:#111;--muted:#555}body{padding:0}.wrap{max-width:none;padding:0}}
  *{box-sizing:border-box}
  body{margin:0;padding:28px 20px 56px;background:var(--bg);color:var(--ink);font:400 13.5px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
  .wrap{max-width:1080px;margin:0 auto;display:flex;flex-direction:column;gap:20px}
  header{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;padding-bottom:16px;border-bottom:2px solid var(--border)}
  h1{margin:0;font-size:24px;letter-spacing:-.02em}
  .meta{color:var(--muted);font-size:12.5px;margin-top:4px}
  .kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));border:1px solid var(--border);border-radius:10px;background:var(--card);overflow:hidden}
  .kpi{padding:14px 16px;border-left:1px solid var(--rule)} .kpi:first-child{border-left:0}
  .kpi span{display:block;font-size:11.5px;color:var(--muted)} .kpi b{display:block;font-size:20px;margin-top:3px;font-variant-numeric:tabular-nums}
  .kpi.ok b{color:var(--ok)}
  .card{background:var(--card);border:1px solid var(--border);border-radius:10px;overflow:hidden}
  .card-h{padding:11px 16px;border-bottom:1px solid var(--rule);font-weight:600;font-size:13.5px;display:flex;justify-content:space-between;align-items:center}
  .card-b{padding:14px 16px}
  .bars{display:flex;flex-direction:column;gap:10px}
  .brow{display:grid;grid-template-columns:110px 1fr 110px;gap:12px;align-items:center;font-size:12.5px}
  .track{height:12px;border-radius:999px;background:var(--rule);overflow:hidden}
  .track i{display:block;height:100%;border-radius:999px;background:var(--acc)} .track i.out{background:var(--ok)}
  .kv{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px 18px;font-size:12.5px}
  .kv div span{display:block;font-size:11px;color:var(--muted)} .kv div b{font-weight:500}
  table{width:100%;border-collapse:collapse;font-size:12.5px}
  th{text-align:left;padding:9px 12px;font-size:11.5px;color:var(--muted);border-bottom:1px solid var(--border);background:var(--bg)}
  td{padding:9px 12px;border-bottom:1px solid var(--rule);vertical-align:top}
  tr:last-child td{border-bottom:0}
  .r{text-align:right;white-space:nowrap}
  .mono{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:11.8px}
  .path{font-family:ui-monospace,Consolas,monospace;font-size:11px;color:var(--muted);word-break:break-all;margin-top:2px}
  .note{font-size:11.2px;margin-top:3px} .note.err{color:var(--err)} .note.warn{color:var(--warn)}
  .pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
  .pill.ok{background:var(--ok-bg);color:var(--ok)} .pill.warn{background:var(--warn-bg);color:var(--warn)} .pill.err{background:var(--err-bg);color:var(--err)}
  .good{color:var(--ok);font-weight:600} .warn{color:var(--warn);font-weight:600}
  footer{text-align:center;color:var(--muted);font-size:11.5px;margin-top:8px}
  @media (max-width:780px){.kpis{grid-template-columns:repeat(2,1fr)}.kv{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Raster Optimizer &mdash; Batch Audit Report</h1>
      <div class="meta">Generated ${esc(nowStr)} &middot; ${esc(modeLbl)} &middot; GDAL ${esc(S.engine?.gdal || 'Unknown')} &middot; Raster Optimizer v${esc(S.version || '1.0.0')}</div>
    </div>
    <span class="pill ${failRows.length ? 'err' : 'ok'}" title="Checked = after writing, each output was re-opened and its size, bands, data type, georeferencing and NoData compared with the source">${failRows.length ? `${failRows.length} Failed` : (okRows.length && okRows.every(r => r.verified)) ? 'All outputs checked' : 'Completed'}</span>
  </header>

  <section class="kpis">
    <div class="kpi"><span>Files Processed</span><b>${okRows.length} / ${j?.file_count || res.length}</b></div>
    <div class="kpi"><span>Original Footprint</span><b>${fmtBytes(totOrig)}</b></div>
    <div class="kpi"><span>Output Footprint</span><b>${fmtBytes(totFin)}</b></div>
    <div class="kpi ${saved >= 0 ? 'ok' : ''}"><span>${saved >= 0 ? 'Total Space Saved' : 'Total Size Increase'}</span><b>${Math.abs(pct).toFixed(1)}% (${fmtBytes(Math.abs(saved))})</b></div>
    <div class="kpi"><span>Total Time &amp; Speed</span><b>${fmtTime(j?.elapsed)} &middot; ${avgMbs} MB/s</b></div>
  </section>

  <section class="card">
    <div class="card-h"><span>Storage Footprint Comparison</span><span class="mono">${skipRows.length ? `${skipRows.length} skipped · ` : ''}${failRows.length} failed</span></div>
    <div class="card-b bars">
      <div class="brow"><span>Original</span><div class="track"><i style="width:100%"></i></div><span class="r mono">${fmtBytes(totOrig)}</span></div>
      <div class="brow"><span>Optimized</span><div class="track"><i class="out" style="width:${finalPctW}%"></i></div><span class="r mono">${fmtBytes(totFin)}</span></div>
    </div>
  </section>

  <section class="card">
    <div class="card-h"><span>Applied Processing Profile</span></div>
    <div class="card-b kv">
      <div><span>Pipeline</span><b>${esc(modeLbl)}</b></div>
      <div><span>Compression</span><b>${cfg.auto_route ? 'Auto-route by data type' : esc(cfg.compression) + (LERC.has(cfg.compression) ? ` (MAX_Z_ERROR=${esc(cfg.max_z_error ?? 0)})` : '')}</b></div>
      <div><span>Tiling &amp; Block Size</span><b>${(cfg.mode === 'cog' || cfg.tiled) ? `${cfg.blocksize} × ${cfg.blocksize} px` : 'Stripped'}</b></div>
      <div><span>Overview Pyramids</span><b>${cfg.overviews ? `Yes (${esc(cfg.resampling)})` : 'None'}</b></div>
      <div><span>Transforms</span><b>${cfg.mode === 'cog' ? ([cfg.pixel_size_enabled && `Pixel ${cfg.pixel_size}`, cfg.clip_enabled && `Clip (${baseName(cfg.clip_path)})`, cfg.mask_black && 'Mask (0,0,0)'].filter(Boolean).join(' · ') || 'None') : 'N/A'}</b></div>
      <div><span>Output Suffix &amp; Policy</span><b>${esc(cfg.output_suffix || '(none)')} &middot; ${esc(cfg.if_exists)}</b></div>
    </div>
  </section>

  <section class="card">
    <div class="card-h"><span>Per-File Results (${res.length})</span></div>
    <div style="overflow-x:auto">
      <table>
        <thead><tr><th>#</th><th>Raster &amp; Output Path</th><th>Status</th><th class="r">Original</th><th class="r">Output</th><th class="r">Reduction</th><th class="r">Time</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
  </section>

  <footer>Generated locally by Raster Optimizer v${esc(S.version || '1.0.0')} &middot; Self-contained offline audit report (print to PDF with Ctrl+P)</footer>
</div>
</body>
</html>`;
}

function exportHtmlAuditReport() {
  if (!S.job || !(S.job.results || []).length) {
    toast('No batch results available to export yet.', 'info');
    return;
  }
  const html = buildAuditReportHtml();
  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '_').slice(0, 15);
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `RasterOptimizer_Audit_${stamp}.html`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  toast('Exported HTML Batch Audit Report.', 'ok');
}

// ── Results & Log ────────────────────────────────────────────────────────────
function lineClass(l) {
  if (/^\s*(ERROR|UNEXPECTED|FAIL|\[XX\])|failed:/i.test(l)) return 'err';
  if (/^\s*(DONE|COMPLETED|\[OK\])|\(OK/i.test(l)) return 'ok';
  if (/^\s*(WARNING|NOTE|Skip|Redo)/i.test(l)) return 'warn';
  if (/^={10,}|^-{10,}/.test(l)) return 'dim';
  if (/^\s*>>>/.test(l)) return 'sys';
  if (/RASTER OPTIMIZER|COMPRESSION RESULTS|COMPRESSION ADVISOR|GDAL /.test(l)) return 'hd';
  return '';
}

function appendLog(el, lines) {
  if (!lines || !lines.length) return;
  const pane = el.parentElement;
  const atBottom = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 40;
  const frag = document.createDocumentFragment();
  for (const ln of lines) {
    const s = document.createElement('span');
    const c = lineClass(ln);
    if (c) s.className = c;
    s.textContent = ln + '\n';
    frag.appendChild(s);
  }
  el.appendChild(frag);
  if (atBottom) pane.scrollTop = pane.scrollHeight;
}

function setStatusTag(el, cls, text) {
  el.className = 'status-tag' + (cls ? ' ' + cls : '');
  el.querySelector('span').textContent = text;
}

function renderJob() {
  const j = S.job;
  const badge = $('#stateBadge');
  if (!j) {
    setStatusTag(badge, '', 'Ready');
    $('#progBox').hidden = true;
    $('#rCount').textContent = '';
    $('#btnExportReport').style.display = 'none';
    $('#btnInspectOut').style.display = 'none';
    $('#paneResults').innerHTML = `<div class="empty fill">${ICON.check}<b>No results yet</b><span>Add rasters on the left and run Optimize or Compress to see size reductions, elapsed times, and export an HTML Audit Report.</span></div>`;
    renderRunState();
    renderTelemetry();
    return;
  }

  for (const r of j.results || []) {
    if (r.output && r.input) {
      S.sourceMap[fkey(r.output)] = {
        input: r.input, original_bytes: r.original_bytes, final_bytes: r.final_bytes,
        reduction_pct: r.reduction_pct, mode: r.mode || j.mode,
      };
    }
  }

  const active = jobActive();
  const stateMap = {
    running: ['acc', 'Running'], cancelling: ['warn', 'Cancelling'], killed: ['err', 'Stopping'],
    done: ['ok', 'Done'], partial: ['warn', 'Done with errors'], failed: ['err', 'Failed'], stopped: ['warn', 'Stopped'],
  };
  const [bCls, bTxt] = stateMap[j.state] || ['', j.state];
  setStatusTag(badge, bCls, active ? `${bTxt}, ${fmtTime(j.elapsed)}` : bTxt);

  $('#progBox').hidden = !active;
  $('#viewWork .batchbar').classList.toggle('running', active);
  if (active) {
    const done = (j.results || []).length;
    const tot = Math.max(1, j.file_count || 1);
    const overall = Math.min(100, Math.round(((done + (j.pct || 0) / 100) / tot) * 100));
    const step = Math.round(Math.max(0, Math.min(100, j.pct || 0)));
    $('#progName').textContent = j.file_name || 'Working…';
    $('#progFileNo').textContent = j.file_name ? `File ${Math.min(done + 1, tot)} of ${tot} · ` : '';
    $('#stageTxt').textContent = j.stage || 'Processing';
    $('#progPct').textContent = `${overall}%`;
    $('#barAll').setAttribute('aria-valuenow', overall);
    $('#barAll i').style.width = `${overall}%`;
    $('#stepPct').textContent = `${step}%`;
    $('#barStep').setAttribute('aria-valuenow', step);
    $('#barStep i').style.width = `${step}%`;
    const ar = $('#fileList .qrow.active');
    if (ar) {
      const st = ar.querySelector('.rp-stage');
      if (st) st.textContent = j.stage || 'Working';
      const rb = ar.querySelector('.rp-bar');
      if (rb) { rb.setAttribute('aria-valuenow', step); rb.querySelector('i').style.width = `${step}%`; }
    }
  }

  const res = j.results || [];
  $('#rCount').textContent = res.length ? String(res.length) : '';
  const okRows = res.filter(r => r.status === 'OK');
  const skipRows = res.filter(r => r.status === 'SKIPPED' || r.status === 'SKIPPED_LARGER');
  const failRows = res.filter(r => !['OK', 'SKIPPED', 'SKIPPED_LARGER'].includes(r.status));
  $('#btnInspectOut').style.display = okRows.length ? '' : 'none';
  $('#btnExportReport').style.display = res.length ? '' : 'none';

  const pane = $('#paneResults');
  if (!res.length) {
    pane.innerHTML = active
      ? `<div class="empty fill"><span class="spin" style="width:24px;height:24px"></span><b>Processing first raster&hellip;</b><span>${esc(j.stage || 'Starting GDAL worker')}</span></div>`
      : `<div class="empty fill">${ICON.info}<b>No files processed</b><span>Check the Log tab for details.</span></div>`;
  } else {
    const totOrig = okRows.reduce((a, r) => a + (r.original_bytes || 0), 0);
    const totFin = okRows.reduce((a, r) => a + (r.final_bytes || 0), 0);
    const saved = totOrig - totFin;
    const pct = totOrig > 0 ? (saved / totOrig) * 100 : 0;
    const sumCls = active ? '' : (failRows.length ? 'err' : 'ok');
    const summary = `<div class="rsum ${sumCls}">
      <div class="rsum-title">
        <b>${active ? `Running (${res.length}/${j.file_count || res.length})` : `${okRows.length} of ${j.file_count || res.length} ${j.mode === 'compress' ? 'compressed' : 'converted'}`}</b>
        <span>${[skipRows.length && `${skipRows.length} skipped`, failRows.length && `${failRows.length} failed`, `took ${fmtTime(j.elapsed)}`].filter(Boolean).join(', ').replace(/^./, c => c.toUpperCase())}</span>
      </div>
      <div class="rstats">
        <div class="rstat"><span>Original</span><b>${fmtBytes(totOrig)}</b></div>
        <div class="rstat"><span>Output</span><b>${fmtBytes(totFin)}</b></div>
        <div class="rstat ${saved >= 0 ? 'ok' : ''}"><span>${saved >= 0 ? 'Saved' : 'Grew by'}</span><b>${Math.abs(pct).toFixed(1)}% (${fmtBytes(Math.abs(saved))})</b></div>
      </div>
      ${failRows.length && !active ? `<button class="btn sm" id="btnRetryFailed" type="button">${ICON.retry} Retry (${failRows.length})</button>` : ''}
    </div>`;

    const trs = res.map((r, i) => {
      const ok = r.status === 'OK';
      const skip = r.status === 'SKIPPED' || r.status === 'SKIPPED_LARGER';
      const st = ok ? `<span class="badge ok"${r.verified ? ' title="Output checked after writing: size, bands, data type, georeferencing and NoData match the source"' : ''}>OK${r.verified ? ' ✓' : ''}</span>`
        : r.status === 'SKIPPED_LARGER' ? '<span class="badge warn" title="Size guard: kept original">Kept original</span>'
        : skip ? '<span class="badge">Skipped</span>'
        : `<span class="badge err" title="${esc(r.status)}">Failed</span>`;
      const rp = r.reduction_pct || 0;
      const barW = ok ? Math.max(0, Math.min(100, rp)) : 0;
      const redCell = ok
        ? `<span class="pct ${rp >= 0 ? 'good' : 'bad'}">${rp >= 0 ? '−' : '+'}${Math.abs(rp).toFixed(1)}%</span><span class="sbar-inline"><i style="width:${barW}%"></i></span>`
        : '—';
      const sub = !ok && !skip ? `<span class="sub" style="color:var(--err)">${esc(r.status)}</span>`
        : r.output ? `<span class="sub mono">${esc(baseName(r.output))}</span>` : '';
      return `<tr>
        <td><div class="nm">${esc(r.name || r.stem)}</div>${sub}</td>
        <td>${st}</td>
        <td class="r mono">${fmtBytes(r.original_bytes)}</td>
        <td class="r mono">${ok ? fmtBytes(r.final_bytes) : '—'}</td>
        <td class="r">${redCell}</td>
        <td class="r mono">${fmtTime(r.elapsed)}</td>
        <td><div class="acts">
          ${ok && r.output ? `<button class="btn xs" type="button" data-rinsp="${i}" title="Inspect output">Inspect</button>` : ''}
          ${ok && r.output ? `<button class="btn xs ghost" type="button" data-ropen="${i}" title="Show in Explorer">${ICON.open}</button>` : ''}
        </div></td>
      </tr>`;
    }).join('');

    pane.innerHTML = `<div class="rwrap">${summary}
      <div class="tblwrap"><table class="tbl">
        <thead><tr><th>Raster</th><th>Status</th><th class="r">Original</th><th class="r">Output</th><th class="r">Size change</th><th class="r">Time</th><th></th></tr></thead>
        <tbody>${trs}</tbody>
      </table></div>
    </div>`;

    const rf = $('#btnRetryFailed');
    if (rf) rf.onclick = () => startBatch(failRows.map(r => r.input).filter(Boolean));
    pane.querySelectorAll('[data-rinsp]').forEach(b => b.onclick = () => {
      const r = res[Number(b.dataset.rinsp)];
      if (r?.output) inspectPaths([r.output], true);
    });
    pane.querySelectorAll('[data-ropen]').forEach(b => b.onclick = () => {
      const r = res[Number(b.dataset.ropen)];
      if (r?.output) api('/api/open', { path: r.output }).catch(e => toast(e.message, 'err'));
    });
  }

  // the raster table shows per-file progress: redraw it when a file starts or ends
  const qsig = [j.state, (j.results || []).length, j.file_name || '', j.file_idx ?? ''].join('|');
  if (qsig !== S.qsig) { S.qsig = qsig; renderQueue(); }
  renderRunState();
  renderTelemetry();
}
