'use strict';
// Raster Optimizer interface, part 10 of 10: event wiring and start-up.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Wiring & Boot ────────────────────────────────────────────────────────────
function wireEvents() {
  $$('.modes [data-view]').forEach(b => b.onclick = () => setView(b.dataset.view));
  $$('#viewWork .utab-list [data-tab]').forEach(b => b.onclick = () => setWsTab(b.dataset.tab));

  $('#btnParamHelp').onclick = () => applyParamHelp(!S.showHelp);
  $('#btnSettings').onclick = () => { renderOptPreview(); $('#dlgSettings').showModal(); };
  $('#btnResetAdvanced').onclick = () => {
    Object.assign(S.form, ADVANCED_DEFAULTS);
    markDryRunStale();
    syncFormToDom();
    scheduleSaveForm();
    toast('Advanced settings reset to defaults.', 'ok');
  };
  $('#btnEngine').onclick = openDeps;
  $('#btnTheme').onclick = () => applyTheme({ auto: 'light', light: 'dark', dark: 'auto' }[S.theme] || 'auto');
  try {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { if (S.theme === 'auto') applyTheme('auto'); });
  } catch {}
  $('#btnHelp').onclick = () => $('#dlgHelp').showModal();
  $('#btnQuit').onclick = async () => {
    if (jobActive() || benchActive()) {
      const ok = await ask('Close window?', '<p>A task is running. Closing leaves the GDAL worker running in the background and reattaches next time you open Raster Optimizer.</p>', 'Close window');
      if (!ok) return;
    }
    api('/api/quit', {}).catch(() => {});
    window.close();
  };

  $$('dialog [data-close]').forEach(b => b.onclick = () => b.closest('dialog').close());
  $('#askNo').onclick = () => $('#ask').close('no');
  $('#askYes').onclick = () => $('#ask').close('yes');

  // Sliding Presets Rail
  window.addEventListener('resize', updatePresetArrows);

  $$('#presetRail [data-preset]').forEach(b => b.onclick = () => applyPreset(b.dataset.preset));
  $('#btnAutoRoute').onclick = () => {
    S.form.auto_route = !S.form.auto_route;
    markDryRunStale(); syncFormToDom(); scheduleSaveForm(); renderQueue();
  };
  $('#btnDisableAutoRoute').onclick = () => {
    S.form.auto_route = false;
    markDryRunStale(); syncFormToDom(); scheduleSaveForm(); renderQueue();
  };
  $('#btnSaveRecipe').onclick = async () => {
    const name = window.prompt('Name this custom preset (e.g. "Drone 5cm WebP"):');
    if (!name || !name.trim()) return;
    const snap = {};
    for (const k of ['mode','auto_route','compression','effort','zlevel','zstd_level','jpeg_quality','max_z_error','predictor','blocksize','overviews','resampling','compress_tiled','compress_blocksize','compress_overviews','compress_resampling','bigtiff','mask_black','pixel_size_enabled','pixel_size','pixel_resampling','sparse_tiles','keep_smaller']) {
      snap[k] = S.form[k];
    }
    try {
      const r = await api('/api/recipes', { action: 'save', name: name.trim(), data: snap });
      S.recipes = r.recipes || {};
      renderRecipes();
      toast(`Saved preset "${name.trim()}".`, 'ok');
    } catch (e) { toast(e.message, 'err'); }
  };
  $('#recipeRow').addEventListener('click', async e => {
    const del = e.target.closest('[data-delrec]');
    if (del) {
      e.stopPropagation();
      const r = await api('/api/recipes', { action: 'delete', name: del.dataset.delrec }).catch(() => null);
      if (r) { S.recipes = r.recipes || {}; renderRecipes(); }
      return;
    }
    const chip = e.target.closest('[data-recipe]');
    if (chip && S.recipes[chip.dataset.recipe]) {
      const rec = S.recipes[chip.dataset.recipe];
      Object.assign(S.form, rec);
      markDryRunStale();
      if (rec.mode === 'cog' && S.view !== 'optimize') setView('optimize');
      else if (rec.mode === 'compress' && S.view !== 'compress') setView('compress');
      syncFormToDom(); scheduleSaveForm(); renderQueue();
    }
  });

  // Segmented controls & Slider chips
  const bindSeg = (sel, key) => {
    $$(sel + ' button').forEach(b => b.onclick = () => {
      if (b.disabled) return;
      S.form[key] = b.dataset.v;
      if (key === 'compression') S.form.auto_route = false;
      markDryRunStale(); syncFormToDom(); scheduleSaveForm(); renderQueue();
    });
  };
  bindSeg('#segComp', 'compression');
  bindSeg('#segEffort', 'effort');

  const bindChips = (sel, key) => $$(sel + ' button').forEach(b => b.onclick = () => {
    S.form[key] = Number(b.dataset.val);
    markDryRunStale(); syncFormToDom(); scheduleSaveForm();
  });
  bindChips('#zlevelChips', 'zlevel');
  bindChips('#zstdChips', 'zstd_level');
  bindChips('#jqChips', 'jpeg_quality');
  $$('#mzeChips button').forEach(b => b.onclick = () => {
    S.form.max_z_error = Number(b.dataset.val);
    markDryRunStale(); syncFormToDom(); scheduleSaveForm(); renderQueue();
  });

  $$('[data-k]').forEach(el => {
    const k = el.dataset.k;
    const ev = (el.type === 'checkbox' || el.tagName === 'SELECT') ? 'change' : 'input';
    el.addEventListener(ev, () => {
      if (el.type === 'checkbox') S.form[k] = el.checked;
      else if (el.type === 'range' || el.type === 'number' || k === 'blocksize' || k === 'compress_blocksize') {
        S.form[k] = el.value === '' ? '' : Number(el.value);
      } else S.form[k] = el.value;
      if (['zlevel','zstd_level','jpeg_quality','max_z_error','predictor','blocksize','overviews','compress_tiled','compress_blocksize','compress_overviews','pixel_size_enabled','pixel_size'].includes(k)) markDryRunStale();
      if (k === 'recursive' || k === 'folder_filter') refreshFolders();
      if (k === 'output_folder' || k === 'same_folder') refreshDisk();
      if (k === 'clip_path') loadVectorInfo(el.value);
      if (['clip_enabled', 'clip_layer', 'clip_where'].includes(k)) scheduleClipCheck();
      syncFormToDom();
      scheduleSaveForm();
      if (['pixel_size_enabled', 'pixel_size', 'mask_black', 'clip_enabled', 'compression', 'max_z_error', 'predictor', 'resampling', 'compress_resampling'].includes(k)) renderQueue();
    });
  });

  $('#btnDryRun').onclick = runDryRun;

  $('#btnPickOut').onclick = async () => {
    try {
      const r = await api('/api/pick', { kind: 'output_folder', initial: S.form.output_folder });
      if (r.paths?.[0]) { S.form.output_folder = r.paths[0]; syncFormToDom(); scheduleSaveForm(); refreshDisk(); }
    } catch (e) { if (e.message !== 'nodialog') toast(e.message, 'err'); }
  };
  $('#btnOpenOut').onclick = () => {
    const p = S.form.output_folder || (S.files[0] ? dirName(S.files[0].path) : '');
    if (p) api('/api/open', { path: p }).catch(e => toast(e.message, 'err'));
  };
  $('#btnPickClip').onclick = async () => {
    try {
      const r = await api('/api/pick', { kind: 'vector', initial: S.form.clip_path });
      if (r.paths?.[0]) { S.form.clip_path = r.paths[0]; syncFormToDom(); scheduleSaveForm(); loadVectorInfo(r.paths[0]); }
    } catch (e) { if (e.message !== 'nodialog') toast(e.message, 'err'); }
  };

  // Input queue tools & drag-reorder
  $('#btnAddFiles').onclick = () => pickAndAdd('files');
  $('#btnAddFolder').onclick = () => pickAndAdd('folder');
  $('#btnPaste').onclick = () => openPaste('queue');
  $('#emAddFiles').onclick = () => pickAndAdd('files');
  $('#emAddFolder').onclick = () => pickAndAdd('folder');
  $('#emPaste').onclick = () => openPaste('queue');
  $('#btnClear').onclick = () => {
    S.files = []; S.dryRun = null; S.dryByFile = {}; S.clipCheck = null; S.clipByFile = {};
    renderClipBoundsBar(); renderQueue(); syncBenchQuickPick(); refreshDisk();
  };

  let dragIdx = null;
  $('#fileList').addEventListener('click', e => {
    const mb = e.target.closest('[data-menu]');
    if (mb) { if (!$('#rowMenu').hidden && _menuBtn === mb) closeRowMenu(); else openRowMenu(mb); return; }
    const rm = e.target.closest('[data-rm]');
    if (rm) { rowAction('rm', Number(rm.dataset.rm)); return; }
    const insp = e.target.closest('[data-insp]');
    if (insp) { rowAction('insp', Number(insp.dataset.insp)); return; }
    const bench = e.target.closest('[data-bench]');
    if (bench) rowAction('bench', Number(bench.dataset.bench));
  });
  $('#rowMenu').addEventListener('click', e => {
    const it = e.target.closest('[data-act]');
    if (!it) return;
    const idx = _menuIdx, act = it.dataset.act;
    closeRowMenu(act !== 'rm');
    rowAction(act, idx);
    if (act === 'rm' && S.files.length) requestAnimationFrame(() => $(`#fileList .fcard[data-idx="${Math.min(idx, S.files.length - 1)}"]`)?.focus());
  });
  $('#rowMenu').addEventListener('keydown', e => {
    const items = [...$$('#rowMenu [role="menuitem"]')].filter(b => !b.hidden);
    const i = items.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeRowMenu(); }
    else if (e.key === 'Tab') closeRowMenu(false);
    else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      e.preventDefault();
      const n = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1
        : (i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items[n].focus();
    }
  });
  document.addEventListener('pointerdown', e => { if (!e.target.closest('#rowMenu, [data-menu]')) closeRowMenu(false); });
  $('#fileList').addEventListener('scroll', () => closeRowMenu(false));
  window.addEventListener('resize', () => closeRowMenu(false));

  // Configure as a drawer in narrow windows
  $('#btnDrawer').onclick = () => (drawerOpen() ? closeDrawer() : openDrawer());
  $('#btnDrawerClose').onclick = () => closeDrawer();
  $('#drawerScrim').onclick = () => closeDrawer();
  narrowMq.addEventListener('change', () => { if (!narrowMq.matches) closeDrawer(false); });
  // the summary strip shows or hides with the table's size; the batch bar follows (renderTelemetry)
  if (window.ResizeObserver) new ResizeObserver(() => { if (!jobActive()) renderTelemetry(); }).observe($('#viewWork .stage'));

  // setting rows stay open or closed as the user left them
  let folds = {};
  try { folds = JSON.parse(localStorage.getItem('ro.folds') || '{}') || {}; } catch {}
  $$('details[data-fold]').forEach(d => {
    d.open = !!folds[d.dataset.fold];
    d.addEventListener('toggle', () => {
      folds[d.dataset.fold] = d.open;
      try { localStorage.setItem('ro.folds', JSON.stringify(folds)); } catch {}
    });
  });

  // arrow keys inside tab lists and radio groups (automatic activation)
  document.addEventListener('keydown', e => {
    const t = e.target;
    const role = t && t.getAttribute && t.getAttribute('role');
    if ((role !== 'tab' && role !== 'radio') || e.altKey || e.ctrlKey || e.metaKey) return;
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return;
    const group = t.closest(role === 'tab' ? '[role="tablist"]' : '[role="radiogroup"]');
    if (!group) return;
    const items = [...group.querySelectorAll(`[role="${role}"]`)].filter(b => !b.disabled && b.offsetParent !== null);
    let i = items.indexOf(t);
    if (i < 0) return;
    e.preventDefault();
    if (e.key === 'Home') i = 0;
    else if (e.key === 'End') i = items.length - 1;
    else i = (i + (e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length;
    items[i].focus();
    items[i].click();
  });
  $('#fileList').addEventListener('dragstart', e => {
    const row = e.target.closest('.fcard');
    if (!row) return;
    dragIdx = Number(row.dataset.idx);
    row.classList.add('dragging');
  });
  $('#fileList').addEventListener('dragend', () => {
    dragIdx = null;
    $$('.fcard').forEach(r => r.classList.remove('dragging', 'drop-before', 'drop-after'));
  });
  $('#fileList').addEventListener('dragover', e => {
    if (dragIdx == null) return;
    const row = e.target.closest('.fcard');
    if (!row) return;
    e.preventDefault();
    const rect = row.getBoundingClientRect();
    const before = e.clientY < rect.top + rect.height / 2;
    $$('.fcard').forEach(r => r.classList.remove('drop-before', 'drop-after'));
    row.classList.add(before ? 'drop-before' : 'drop-after');
  });
  $('#fileList').addEventListener('drop', e => {
    if (dragIdx == null) return;
    const row = e.target.closest('.fcard');
    if (!row) return;
    e.preventDefault();
    const to = Number(row.dataset.idx);
    const rect = row.getBoundingClientRect();
    const after = e.clientY >= rect.top + rect.height / 2;
    const [item] = S.files.splice(dragIdx, 1);
    let ins = to > dragIdx ? to - 1 : to;
    if (after) ins++;
    S.files.splice(ins, 0, item);
    dragIdx = null;
    renderQueue();
  });

  // Run & Results tools
  $('#btnRun').onclick = () => startBatch();
  $('#btnQueue').onclick = () => { S.queueNext = !S.queueNext; renderRunState(); };
  $('#btnExportReport').onclick = exportHtmlAuditReport;
  $('#btnInspectOut').onclick = () => {
    const outs = (S.job?.results || []).filter(r => r.status === 'OK' && r.output).map(r => r.output);
    if (outs.length) inspectPaths(outs, true);
  };
  $('#btnCopyLog').onclick = () => navigator.clipboard?.writeText($('#log').textContent || '').then(() => toast('Log copied.', 'ok'));
  $('#btnSaveLog').onclick = () => {
    const blob = new Blob([$('#log').textContent || ''], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'raster_optimizer_log.txt'; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $('#btnClearLog').onclick = () => { $('#log').textContent = ''; };

  // Inspect actions
  $('#btnInspAdd').onclick = pickAndInspect;
  $('#btnInspPaste').onclick = () => openPaste('inspect');
  $('#btnInspClear').onclick = () => { S.insp = []; S.inspSel = null; renderInspectList(); renderInspectDetail(); };
  $('#inspList').addEventListener('click', e => {
    const rm = e.target.closest('[data-irm]');
    if (rm) {
      const k = rm.dataset.irm;
      S.insp = S.insp.filter(x => fkey(x.path) !== k);
      if (S.inspSel === k) S.inspSel = S.insp[0] ? fkey(S.insp[0].path) : null;
      renderInspectList(); renderInspectDetail(); return;
    }
    const it = e.target.closest('[data-ikey]');
    if (it) { S.inspSel = it.dataset.ikey; renderInspectList(); renderInspectDetail(); }
  });

  // Advisor actions
  $$('#segBench button').forEach(b => b.onclick = () => setBenchMode(b.dataset.v));
  $('#btnBenchPick').onclick = async () => {
    try {
      const r = await api('/api/pick', { kind: 'file', initial: $('#b_path').value });
      if (r.paths?.[0]) $('#b_path').value = r.paths[0];
    } catch (e) { if (e.message !== 'nodialog') toast(e.message, 'err'); }
  };
  $('#btnBenchOut').onclick = async () => {
    try {
      const r = await api('/api/pick', { kind: 'output_folder', initial: $('#b_outdir').value });
      if (r.paths?.[0]) $('#b_outdir').value = r.paths[0];
    } catch (e) { if (e.message !== 'nodialog') toast(e.message, 'err'); }
  };
  $('#btnBenchRun').onclick = runBench;
  $('#btnBenchClear').onclick = () => { if (!benchActive()) { S.bench = null; $('#benchLog').textContent = ''; renderBench(); } };

  // GDAL Environment dialog
  $('#btnDepsScan').onclick = () => api('/api/deps/scan', {}).then(pollOnce).catch(e => toast(e.message, 'err'));
  $('#btnDepsAdd').onclick = async () => {
    try {
      const r = await api('/api/pick', { kind: 'python' });
      if (r.paths?.[0]) await api('/api/deps/add', { path: r.paths[0] }).then(pollOnce);
    } catch (e) {
      if (e.message === 'nodialog') {
        const p = window.prompt('Full path to python.exe:');
        if (p) api('/api/deps/add', { path: p }).then(pollOnce).catch(err => toast(err.message, 'err'));
      } else toast(e.message, 'err');
    }
  };

  // Paste dialog
  $('#btnPasteOk').onclick = () => {
    const paths = parsePastedPaths($('#pasteArea').value);
    $('#dlgPaste').close();
    if (!paths.length) return;
    if (S.pasteTarget === 'inspect') inspectPaths(paths, true);
    else addPaths(paths);
  };

  // OS Drag & Drop
  let dragDepth = 0;
  window.addEventListener('dragenter', e => {
    if (dragIdx != null) return;
    if (e.dataTransfer?.types?.includes('Files')) {
      dragDepth++;
      $('#dropTxt').textContent = S.view === 'inspect' ? 'Drop rasters to inspect' : S.view === 'advisor' ? 'Drop a raster to test in Advisor' : 'Drop rasters or folders to queue';
      $('#drop').classList.add('on');
    }
  });
  window.addEventListener('dragleave', () => { if (dragDepth > 0 && --dragDepth === 0) $('#drop').classList.remove('on'); });
  window.addEventListener('dragover', e => { if (dragIdx == null && e.dataTransfer?.types?.includes('Files')) e.preventDefault(); });
  window.addEventListener('drop', async e => {
    if (dragIdx != null) return;
    dragDepth = 0; $('#drop').classList.remove('on');
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    resolveAndUse([...e.dataTransfer.files].map(f => ({ name: f.name, size: f.size, dir: f.type === '' && f.size === 0 ? null : false })));
  });

  // Ctrl+V outside a text box: pasted paths, or files copied in Explorer
  const typing = e => !!(e.target && e.target.closest && e.target.closest('input,textarea,select,[contenteditable]'));
  document.addEventListener('paste', e => {
    if (typing(e) || document.querySelector('dialog[open]')) return;
    const cd = e.clipboardData;
    if (!cd) return;
    const paths = parsePastedPaths(cd.getData('text') || '').filter(p => /^([a-zA-Z]:[\\/]|\\\\|\/)/.test(p));
    if (paths.length) { e.preventDefault(); usePaths(paths); return; }
    const files = [...(cd.files || [])];
    if (files.length) { e.preventDefault(); resolveAndUse(files.map(f => ({ name: f.name, size: f.size || -1, dir: null }))); }
  });

  // Keyboard: Ctrl+O add files (Ctrl+Shift+O folder), Ctrl+Enter run, F1 / ? help,
  // Esc cancel a running batch (asks first); in the queue Delete removes,
  // Alt+Up/Down moves, Up/Down walks the list.
  document.addEventListener('keydown', e => {
    const dlg = document.querySelector('dialog[open]');
    if (dlg) {
      if (dlg.id === 'dlgPaste' && (e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); $('#btnPasteOk').click(); }
      return;
    }
    if (e.key === 'Escape' && drawerOpen()) { e.preventDefault(); closeDrawer(); return; }
    const mod = e.ctrlKey || e.metaKey;
    const work = S.view === 'optimize' || S.view === 'compress';
    if (mod && e.key === 'Enter') {                 // start only - a running batch is cancelled with Esc
      e.preventDefault();
      if (work && !jobActive() && !$('#btnRun').disabled) startBatch();
      else if (S.view === 'advisor' && !benchActive() && !$('#btnBenchRun').disabled) runBench();
      return;
    }
    if (mod && !e.altKey && e.key.toLowerCase() === 'o') {
      e.preventDefault();
      if (S.view === 'inspect') pickAndInspect();
      else if (S.view === 'advisor') $('#btnBenchPick').click();
      else pickAndAdd(e.shiftKey ? 'folder' : 'files');
      return;
    }
    if (typing(e) || mod) return;
    if (e.key === 'F1' || (e.key === '?' && !e.altKey)) { e.preventDefault(); $('#dlgHelp').showModal(); }
    else if (e.key === 'Escape' && work && S.job?.state === 'running') { e.preventDefault(); startBatch(); }
  });
  $('#fileList').addEventListener('keydown', e => {
    const card = e.target.closest('.fcard');
    if (!card || e.target !== card) return;
    const idx = Number(card.dataset.idx);
    const focusAt = i => requestAnimationFrame(() => $(`#fileList .fcard[data-idx="${i}"]`)?.focus());
    const up = e.key === 'ArrowUp', down = e.key === 'ArrowDown';
    if (e.key === 'Delete') {
      e.preventDefault();
      S.files.splice(idx, 1);
      markDryRunStale(); scheduleClipCheck(); renderQueue(); syncBenchQuickPick(); refreshDisk();
      if (S.files.length) focusAt(Math.min(idx, S.files.length - 1));
    } else if (e.altKey && (up || down)) {
      e.preventDefault();
      const to = idx + (up ? -1 : 1);
      if (to < 0 || to >= S.files.length) return;
      [S.files[idx], S.files[to]] = [S.files[to], S.files[idx]];
      renderQueue(); focusAt(to);
    } else if (up || down) {
      e.preventDefault();
      focusAt(Math.max(0, Math.min(S.files.length - 1, idx + (up ? -1 : 1))));
    }
  });

  window.addEventListener('beforeunload', () => {
    try {
      const q = `t=${encodeURIComponent(TOKEN)}&w=${window.outerWidth}&h=${window.outerHeight}&x=${window.screenX}&y=${window.screenY}`;
      navigator.sendBeacon(`/api/bye?${q}`);
    } catch {}
  });
}

async function boot() {
  enhanceHelpIcons();
  let savedTheme = 'auto';
  let savedHelp = false;
  try { savedTheme = localStorage.getItem('ro_theme') || 'auto'; } catch {}
  try { const h = localStorage.getItem('ro_phelp_v5'); if (h !== null) savedHelp = h === '1'; } catch {}
  applyTheme(savedTheme);
  applyParamHelp(savedHelp);
  wireEvents();

  try {
    const init = await api('/api/init');
    S.version = init.version || '1.0.0';
    S.urls = init.urls || {};
    S.dialogs = !!init.dialogs;
    S.helpText = init.help || '';
    S.recipes = init.recipes || {};
    const savedForm = init.form || {};
    Object.assign(S.form, savedForm);
    // One-time v5 migration so batch completion defaults to Sound & notification combined
    if (!savedForm._v5_notify) {
      S.form.notify = 'both';
      S.form._v5_notify = true;
    }
    if (!['both', 'beep', 'toast', 'off'].includes(S.form.notify)) S.form.notify = 'both';
    if (!['auto', '1', '2', '3', '4'].includes(String(S.form.files_at_once))) S.form.files_at_once = 'auto';
    if (![256, 512, 1024, 2048].includes(Number(S.form.blocksize))) S.form.blocksize = 512;
    if (![256, 512, 1024].includes(Number(S.form.compress_blocksize))) S.form.compress_blocksize = 512;
    if (!['auto', '1', '2', '3'].includes(String(S.form.predictor))) S.form.predictor = 'auto';
    if (!['IF_SAFER', 'YES', 'NO'].includes(String(S.form.bigtiff))) S.form.bigtiff = 'IF_SAFER';
    if (S.form.max_z_error == null || S.form.max_z_error === '' || !isFinite(Number(S.form.max_z_error)) || Number(S.form.max_z_error) < 0) S.form.max_z_error = 0;
    // One-time repair of settings saved by early development builds, where a Compress run
    // saved its own values over the COG settings of the same name and could switch COG
    // overviews off.
    if (!savedForm._v11_cog_ovr && savedForm.mode === 'compress' && savedForm.overviews === false
        && !savedForm.compress_overviews && Number(savedForm.blocksize) === Number(savedForm.compress_blocksize ?? 512)) {
      S.form.overviews = true;
      setTimeout(() => toast('Optimize (COG): "Build overview pyramids" is on again. An earlier Compress run had switched it off by mistake.', 'info'), 1200);
    }
    S.form._v11_cog_ovr = true;
    $('#helpVer').textContent = `v${S.version}`;
    $('#helpBody').textContent = S.helpText;

    const links = $('#depsLinks');
    links.innerHTML = '';
    for (const [label, url] of [['Download OSGeo4W (Recommended)', S.urls.osgeo4w], ['Download QGIS', S.urls.qgis]]) {
      if (!url) continue;
      const b = document.createElement('button');
      b.className = 'btn sm ghost'; b.type = 'button'; b.innerHTML = `${ICON.open}<span>${esc(label)}</span>`;
      b.onclick = () => api('/api/url', { url });
      links.appendChild(b);
    }

    if (init.ui?.bench) {
      const bu = init.ui.bench;
      if (bu.sample) $('#b_sample').value = String(bu.sample);
      if (bu.spread) $('#b_spread').value = bu.spread ? 'spread' : 'center';
      if (bu.rows) $('#b_rows').value = String(bu.rows);
      if (bu.out_dir) $('#b_outdir').value = bu.out_dir;
    }
  } catch (e) { toast('Failed to initialize: ' + e.message, 'err'); }

  setView(S.form.mode === 'compress' ? 'compress' : 'optimize');
  syncFormToDom();
  const queued = savedQueue();
  renderQueue();
  renderInspectList();
  renderInspectDetail();
  renderBench();
  if (S.form.clip_enabled && S.form.clip_path) loadVectorInfo(S.form.clip_path);
  refreshDisk();
  requestAnimationFrame(updatePresetArrows);
  pollOnce();
  // restore the input queue of the last session, then keep it saved
  if (queued.length) await addPaths(queued, { restore: true, quiet: true });
  S.queueRestored = true;
  saveQueue();
}

boot();
