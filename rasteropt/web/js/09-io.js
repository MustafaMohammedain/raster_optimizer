'use strict';
// Raster Optimizer interface, part 9 of 10: GDAL dialog, pickers, drag and drop, paste, saved list, polling.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── GDAL Environment Dialog ──────────────────────────────────────────────────
function openDeps() {
  $('#dlgDeps').showModal();
  if (!S.deps || !S.deps.scanned) api('/api/deps/scan', {}).then(pollOnce).catch(e => toast(e.message, 'err'));
}

function renderEnginePill() {
  const b = $('#btnEngine'), lbl = $('#engLabel'), ban = $('#engBanner');
  if (!S.engineChecked) { b.className = 'eng busy'; lbl.textContent = 'Detecting GDAL…'; ban.hidden = true; return; }
  if (!S.engine) {
    b.className = 'eng bad'; lbl.textContent = 'No GDAL';
    ban.hidden = false;
    ban.innerHTML = `${ICON.err}<span>No GDAL Python environment detected. Select OSGeo4W, QGIS, Conda, or install a GDAL wheel.</span><div class="spacer"></div><button class="btn sm" id="banDeps" type="button">Configure GDAL</button>`;
    $('#banDeps').onclick = openDeps;
    return;
  }
  ban.hidden = true;
  b.className = 'eng ok';
  const caps = [S.engine.cog && 'COG', S.engine.zstd && 'ZSTD', (S.engine.webp || S.engine.cog_webp) && 'WebP', (S.engine.lerc || S.engine.cog_lerc) && 'LERC'].filter(Boolean).join(' ');
  lbl.innerHTML = `GDAL ${esc(S.engine.gdal)}<span class="caps">${esc(caps)}</span>`;
}

function renderDeps() {
  const d = S.deps;
  if (!d) return;
  $('#depsBusy').hidden = !d.busy;
  if (d.busy) $('#depsBusy').textContent = d.busy + '…';
  const list = $('#depsList');
  if (!d.scanned && d.busy) {
    list.innerHTML = `<div class="empty"><span class="spin"></span><b>Scanning Python &amp; GDAL installations&hellip;</b></div>`;
  } else if (!d.cands.length) {
    list.innerHTML = `<div class="empty"><b>No Python environments found</b><span>Click "Add python.exe…" to point to an OSGeo4W, QGIS, or Conda Python.</span></div>`;
  } else {
    list.innerHTML = d.cands.map(c => {
      const caps = c.ok ? [
        `<span class="badge ok">GDAL ${esc(c.gdal)}</span>`,
        c.cog ? '<span class="badge ok">COG</span>' : '<span class="badge warn">No COG</span>',
        c.zstd ? '<span class="badge ok">ZSTD</span>' : '<span class="badge">No ZSTD</span>',
        c.webp ? '<span class="badge ok">WebP</span>' : '<span class="badge">No WebP</span>',
        c.lerc ? '<span class="badge ok">LERC</span>' : '',
        c.validator ? '<span class="badge ok">Validator</span>' : '',
        c.numpy ? '<span class="badge">NumPy</span>' : '',
      ].filter(Boolean).join('') : '';
      return `<div class="cand${c.current ? ' cur' : ''}">
        <div class="cinfo">
          <b><span>${esc(c.kind)}</span>${c.version ? `<span class="badge">Python ${esc(c.version)}</span>` : ''}${c.current ? '<span class="badge acc">Active</span>' : ''}</b>
          <div class="cpath" title="${esc(c.python)}">${esc(c.python)}</div>
          ${caps ? `<div class="ccaps">${caps}</div>` : ''}
          ${c.error ? `<div class="cerr">${esc(c.error)}</div>` : ''}
        </div>
        <div class="cacts">
          ${c.ok && !c.current ? `<button class="btn sm primary" type="button" data-duse="${c.index}">Use</button>` : ''}
          ${!c.ok && c.kind === 'python' && c.pip ? `<button class="btn sm" type="button" data-dinst="${c.index}" ${d.busy ? 'disabled' : ''}>Install GDAL</button>` : ''}
          ${c.ok && c.pip && !c.numpy ? `<button class="btn sm ghost" type="button" data-dpkg="${c.index}:numpy" ${d.busy ? 'disabled' : ''}>+ NumPy</button>` : ''}
          ${c.ok && c.pip && !c.psutil ? `<button class="btn sm ghost" type="button" data-dpkg="${c.index}:psutil" ${d.busy ? 'disabled' : ''}>+ psutil</button>` : ''}
        </div>
      </div>`;
    }).join('');
    list.querySelectorAll('[data-duse]').forEach(b => b.onclick = () => api('/api/deps/use', { index: Number(b.dataset.duse) }).then(pollOnce).catch(e => toast(e.message, 'err')));
    list.querySelectorAll('[data-dinst]').forEach(b => b.onclick = () => { $('#depsLogWrap').open = true; api('/api/deps/install_gdal', { index: Number(b.dataset.dinst) }).then(pollOnce).catch(e => toast(e.message, 'err')); });
    list.querySelectorAll('[data-dpkg]').forEach(b => b.onclick = () => {
      const [i, pkg] = b.dataset.dpkg.split(':');
      $('#depsLogWrap').open = true;
      api('/api/deps/install', { index: Number(i), pkg }).then(pollOnce).catch(e => toast(e.message, 'err'));
    });
  }
}

// ── Pickers, Vector Info, Drag & Drop, Paste ─────────────────────────────────
async function pickAndAdd(kind) {
  try {
    const res = await api('/api/pick', { kind, initial: S.files[0] ? dirName(S.files[0].path) : S.form.output_folder });
    if (res.paths?.length) addPaths(res.paths);
  } catch (e) {
    if (e.message === 'nodialog') openPaste('queue');
    else toast(e.message, 'err');
  }
}

async function pickAndInspect() {
  try {
    const res = await api('/api/pick', { kind: 'files', initial: S.insp[0] ? dirName(S.insp[0].path) : '' });
    if (res.paths?.length) inspectPaths(res.paths, true);
  } catch (e) {
    if (e.message === 'nodialog') openPaste('inspect');
    else toast(e.message, 'err');
  }
}

async function loadVectorInfo(path) {
  const meta = $('#clipMeta'), lf = $('#clipLayerField'), sel = $('#f_clip_layer');
  if (!path || !path.trim()) { meta.textContent = ''; meta.className = 'clip-meta'; lf.style.display = 'none'; scheduleClipCheck(); return; }
  meta.textContent = 'Reading vector layers…'; meta.className = 'clip-meta';
  try {
    const r = await api('/api/vector', { path });
    const lyrs = r.layers || [];
    if (!lyrs.length) { meta.textContent = 'No layers found.'; meta.className = 'clip-meta err'; lf.style.display = 'none'; scheduleClipCheck(); return; }
    const polys = lyrs.filter(l => l.polygon);
    if (lyrs.length > 1) {
      lf.style.display = '';
      sel.innerHTML = lyrs.map(l => `<option value="${esc(l.name)}">${esc(l.name)} (${l.count} ${esc(l.geom)})</option>`).join('');
      if (!lyrs.some(l => l.name === S.form.clip_layer)) S.form.clip_layer = (polys[0] || lyrs[0]).name;
      sel.value = S.form.clip_layer;
    } else {
      lf.style.display = 'none';
      S.form.clip_layer = lyrs[0].name;
    }
    const cur = lyrs.find(l => l.name === S.form.clip_layer) || lyrs[0];
    meta.textContent = `${cur.count} feature${cur.count === 1 ? '' : 's'}, ${cur.geom}${cur.epsg ? ', ' + cur.epsg : ''}`;
    meta.className = 'clip-meta ' + (cur.polygon ? 'ok' : 'err');
    scheduleClipCheck();
  } catch (e) {
    meta.textContent = e.message; meta.className = 'clip-meta err'; lf.style.display = 'none';
    S.clipCheck = null; S.clipByFile = {}; renderClipBoundsBar();
  }
}

function openPaste(target) {
  S.pasteTarget = target;
  $('#pasteArea').value = '';
  $('#dlgPaste').showModal();
  $('#pasteArea').focus();
}

function parsePastedPaths(text) {
  return String(text || '').split(/\r?\n/).map(s => s.trim().replace(/^["']|["']$/g, '')).filter(Boolean);
}

// Files dropped or copied in Explorer reach the page as names only; the server
// finds their folders (open Explorer windows, queued folders, known folders).
async function resolveAndUse(items) {
  const hints = [...new Set([...S.files.map(x => x.isdir ? x.path : dirName(x.path)), S.form.output_folder].filter(Boolean))];
  try {
    const r = await api('/api/resolve_drop', { items, hints });
    if (r.paths?.length) usePaths(r.paths);
    if (r.missing?.length) toast(`Could not resolve path for: ${r.missing.slice(0, 3).join(', ')}. Use Add files or Paste.`, 'err');
  } catch (err) { toast(err.message, 'err'); }
}

// Paths go where the user is: Inspect list, Advisor raster, or the input queue.
function usePaths(paths) {
  if (!paths.length) return;
  if (S.view === 'inspect') inspectPaths(paths, true);
  else if (S.view === 'advisor') $('#b_path').value = paths[0];
  else addPaths(paths);
}

// ── Input queue kept across reloads / restarts (like Raster Compressor) ──
const QUEUE_KEY = 'ro_queue_v1';
function saveQueue() {
  if (!S.queueRestored) return;            // never overwrite the saved queue before it is restored
  try { localStorage.setItem(QUEUE_KEY, JSON.stringify(S.files.map(x => x.path))); } catch {}
}
function savedQueue() {
  try { const v = JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]'); return Array.isArray(v) ? v : []; }
  catch { return []; }
}

// ── Polling ──────────────────────────────────────────────────────────────────
let _pollTimer = null, _prevActive = false, _prevBenchActive = false, _pollFails = 0;

function showConnLost(expired) {
  if (!$('#connLost')) $('#toasts').insertAdjacentHTML('beforeend', '<div class="toast err" id="connLost"></div>');
  const t = $('#connLost');
  t.innerHTML = ICON.err + (expired
    ? '<div><b>Raster Optimizer was restarted.</b> This window belongs to the old session &mdash; close it and use the new one.</div>'
    : '<div><b>Lost connection to Raster Optimizer.</b> Retrying&hellip; If it was closed, start it again with Raster Optimizer.pyw &mdash; a running batch keeps going and reattaches.</div>'
      + '<button class="btn sm" type="button" id="btnReconnect">Retry now</button>');
  const b = $('#btnReconnect');
  if (b) b.onclick = () => { b.disabled = true; b.textContent = 'Connecting…'; pollOnce(); };
}

async function pollOnce() {
  clearTimeout(_pollTimer);
  try {
    const d = await api(`/api/poll?since=${S.logSince}&bsince=${S.benchLogSince}&dsince=${S.depsLogSince}`);
    _pollFails = 0;
    $('#connLost')?.remove();
    const engChanged = JSON.stringify(d.engine) !== JSON.stringify(S.engine) || d.engine_checked !== S.engineChecked;
    S.engine = d.engine;
    S.engineChecked = !!d.engine_checked;
    if (engChanged) {
      renderEnginePill();
      renderFormVisibility();
      renderPresetState();
      renderDiskBudget();
      renderRunState();
      renderBench();
      if (S.engine && S.files.length) {
        inspectQueueFiles(S.files.filter(x => !x.isdir).map(x => x.path));
        scheduleClipCheck();
      }
    }

    if (d.pending_paths?.length) addPaths(d.pending_paths);

    S.job = d.job;
    if (d.job) {
      if (d.job.line_count < S.logSince) {          // a different (reattached) batch: start over
        S.logSince = 0;
        $('#log').textContent = '';
        _pollTimer = setTimeout(pollOnce, 50);
        return;
      }
      if (d.job.lines?.length) appendLog($('#log'), d.job.lines);
      S.logSince = d.job.line_count ?? S.logSince;
      if (d.job.inputs?.length) {
        // page reloaded during a batch: its files are not "new files"
        if (jobActive() && !S.runSet.size) S.runSet = new Set(d.job.inputs.map(fkey));
        if (!S.files.length) addPaths(d.job.inputs, { restore: true, quiet: true });
      }
    }
    renderJob();
    const nowAct = jobActive();
    if (_prevActive && !nowAct && S.job) {
      const okN = (S.job.results || []).filter(r => r.status === 'OK').length;
      const totN = S.job.file_count || (S.job.results || []).length;
      const failN = (S.job.results || []).filter(r => !['OK', 'SKIPPED', 'SKIPPED_LARGER'].includes(r.status)).length;
      if (S.job.state === 'done') toast(`Batch complete: ${okN}/${totN} file${totN === 1 ? '' : 's'}.`, 'ok');
      else if (S.job.state === 'partial') toast(`Batch finished: ${okN} of ${totN} done, ${failN} failed — see Results.`, 'err');
      else if (S.job.state === 'failed') toast('Batch failed — see the Log tab.', 'err');
      let chained = false;
      if (S.queueNext) {
        const extra = S.files.filter(x => !x.isdir && !S.runSet.has(fkey(x.path))).map(x => x.path);
        S.queueNext = false;
        // only after a batch that ran to its end - not after Cancel or a batch error
        if (extra.length && ['done', 'partial'].includes(S.job.state)) { startBatch(extra); chained = true; }
        else renderRunState();
      }
      // the Rasters tab showed the batch as it ran; its results open when it ends
      if (!chained && (S.wsTab || 'setup') === 'setup' && (S.job.results || []).length) setWsTab('results');
    }
    _prevActive = nowAct;

    S.bench = d.bench;
    if (d.bench) {
      if (d.bench.line_count < S.benchLogSince) { S.benchLogSince = 0; $('#benchLog').textContent = ''; }
      else {
        if (d.bench.lines?.length) appendLog($('#benchLog'), d.bench.lines);
        S.benchLogSince = d.bench.line_count ?? S.benchLogSince;
      }
    }
    renderBench();
    const nowB = benchActive();
    if (_prevBenchActive && !nowB && S.bench?.state === 'done') toast((S.bench.results || []).some(r => r.kind === 'speed') ? 'Advisor test finished.' : 'Advisor test finished.', 'ok');
    _prevBenchActive = nowB;

    S.deps = d.deps;
    if (d.deps) {
      if (d.deps.log?.length) appendLog($('#depsLog'), d.deps.log);    // kept while the dialog is closed
      S.depsLogSince = d.deps.log_count ?? S.depsLogSince;
    }
    if ($('#dlgDeps').open) renderDeps();
  } catch (e) {
    _pollFails++;
    if (e.message === 'bad token') showConnLost(true);
    else if (_pollFails >= 2) showConnLost(false);
  }
  const fast = jobActive() || benchActive() || !S.engineChecked || S.deps?.busy;
  _pollTimer = setTimeout(pollOnce, fast ? 350 : 1800);
}
