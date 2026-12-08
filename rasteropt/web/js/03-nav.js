'use strict';
// Raster Optimizer interface, part 3 of 10: theme, workspace tabs, Configure drawer, row menu, presets rail.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Theme & 4-Tab Navigation ─────────────────────────────────────────────────
function applyTheme(t) {
  if (!['auto', 'light', 'dark'].includes(t)) t = 'auto';
  S.theme = t;
  const sysDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  const eff = t === 'auto' ? (sysDark ? 'dark' : 'light') : t;
  document.documentElement.setAttribute('data-theme', eff);
  const meta = $('meta[name="theme-color"]');
  if (meta) meta.content = eff === 'dark' ? '#0b151b' : '#e4eaec';
  const name = { auto: 'Theme: same as Windows', light: 'Theme: light', dark: 'Theme: dark' }[t];
  $('#btnTheme').innerHTML = t === 'dark' ? ICON.moon : t === 'light' ? ICON.sun : ICON.monitor;
  $('#btnTheme').title = name + ' (click to change)';
  $('#btnTheme').setAttribute('aria-label', name);
  try { localStorage.setItem('ro_theme', t); } catch {}
}

function setView(v) {
  S.view = v;
  $$('.modes [data-view]').forEach(b => {
    const on = b.dataset.view === v;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on);
  });
  const isWork = (v === 'optimize' || v === 'compress');
  $('#viewWork').hidden = !isWork;
  $('#viewInspect').hidden = v !== 'inspect';
  $('#viewAdvisor').hidden = v !== 'advisor';

  if (isWork) {
    const targetMode = v === 'optimize' ? 'cog' : 'compress';
    if (S.form.mode !== targetMode) switchMode(targetMode);
    else syncFormToDom();
    requestAnimationFrame(updatePresetArrows);
  }
  if (v === 'advisor') syncBenchQuickPick();
  if (!isWork) closeDrawer(false);
  syncTabStops();
  hideHelpPop();
}

function switchMode(newMode) {
  const curSfx = (S.form.output_suffix || '').trim();
  const prevDefault = S.form.mode === 'cog' ? '_COG' : '_compressed';
  const nextDefault = newMode === 'cog' ? '_COG' : '_compressed';
  S.form.mode = newMode;
  if (curSfx === prevDefault || curSfx === '') S.form.output_suffix = nextDefault;
  if (S.form.compression === 'WEBP' && S.engine && !(newMode === 'cog' ? S.engine.cog_webp : S.engine.webp)) {
    S.form.compression = 'JPEG';
  }
  if (LERC.has(S.form.compression) && S.engine && !lercSupported(S.form.compression, newMode === 'cog', S.engine)) {
    S.form.compression = S.engine.zstd ? 'ZSTD' : 'DEFLATE';
  }
  markDryRunStale();
  syncFormToDom();
  scheduleSaveForm();
  renderQueue();
  scheduleClipCheck();
}

function setWsTab(t) {
  S.wsTab = t;
  $$('#viewWork .utab-list [data-tab]').forEach(b => {
    const on = b.dataset.tab === t;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on);
  });
  $('#paneSetup').style.display = t === 'setup' ? '' : 'none';
  $('#paneResults').style.display = t === 'results' ? '' : 'none';
  $('#paneLog').style.display = t === 'log' ? '' : 'none';
  $('#resTools').style.display = t !== 'setup' ? '' : 'none';
  $('#queueTools').hidden = t !== 'setup';
  $('#viewWork .stage').classList.toggle('is-empty', t === 'setup' && !S.files.length);
  if (t === 'log') { const p = $('#paneLog'); p.scrollTop = p.scrollHeight; }
  syncTabStops();
}

// Tab lists take one Tab stop (the selected tab); arrow keys move between tabs.
function syncTabStops() {
  $$('[role="tablist"]').forEach(list => {
    const tabs = [...list.querySelectorAll('[role="tab"]')];
    const sel = tabs.find(t => t.getAttribute('aria-selected') === 'true') || tabs[0];
    tabs.forEach(t => t.tabIndex = t === sel ? 0 : -1);
  });
}

// One-of-many buttons tell assistive technology which one is chosen.
function syncChoiceAria() {
  $$('.seg[role="radiogroup"]').forEach(g => {
    const bs = [...g.querySelectorAll('button')];
    const sel = bs.find(b => b.classList.contains('on') && !b.disabled) || bs.find(b => !b.disabled);
    bs.forEach(b => {
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', b.classList.contains('on') ? 'true' : 'false');
      b.tabIndex = b === sel ? 0 : -1;
    });
  });
  $$('.chips button').forEach(b => b.setAttribute('aria-pressed', b.classList.contains('on') ? 'true' : 'false'));
}

// ── Configure drawer (windows narrower than 760 px) ──────────────────────────
const narrowMq = window.matchMedia('(max-width: 760px)');
function drawerOpen() { return $('#recipePanel').classList.contains('open'); }
function openDrawer() {
  if (!narrowMq.matches) return;
  closeRowMenu(false);
  $('#recipePanel').classList.add('open');
  $('#drawerScrim').hidden = false;
  $('#btnDrawer').setAttribute('aria-expanded', 'true');
  for (const el of [$('.topbar'), $('#viewWork .stage'), $('#viewWork .batchbar')]) el && (el.inert = true);
  requestAnimationFrame(() => $('#btnDrawerClose').focus());
}
function closeDrawer(refocus = true) {
  const was = drawerOpen();
  $('#recipePanel').classList.remove('open');
  $('#drawerScrim').hidden = true;
  $('#btnDrawer').setAttribute('aria-expanded', 'false');
  for (const el of [$('.topbar'), $('#viewWork .stage'), $('#viewWork .batchbar')]) el && (el.inert = false);
  if (was && refocus && narrowMq.matches) $('#btnDrawer').focus();
}

// ── Row actions menu (narrow raster table) ───────────────────────────────────
let _menuIdx = null, _menuBtn = null;
function openRowMenu(btn) {
  const m = $('#rowMenu');
  _menuIdx = Number(btn.dataset.menu); _menuBtn = btn;
  const f = S.files[_menuIdx];
  m.querySelector('[data-act="insp"]').hidden = !f || !!f.isdir;
  m.querySelector('[data-act="bench"]').hidden = !f || !!f.isdir;
  m.hidden = false;
  btn.setAttribute('aria-expanded', 'true');
  const r = btn.getBoundingClientRect(), mw = m.offsetWidth, mh = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(window.innerWidth - mw - 8, r.right - mw)) + 'px';
  m.style.top = (r.bottom + 4 + mh > window.innerHeight - 8 ? Math.max(8, r.top - mh - 4) : r.bottom + 4) + 'px';
  m.querySelector('[role="menuitem"]:not([hidden])').focus();
}
function closeRowMenu(refocus = true) {
  const m = $('#rowMenu');
  if (m.hidden) return;
  m.hidden = true;
  if (_menuBtn) { _menuBtn.setAttribute('aria-expanded', 'false'); if (refocus && document.contains(_menuBtn)) _menuBtn.focus(); }
  _menuBtn = null;
}
function rowAction(act, idx) {
  const x = S.files[idx];
  if (!x) return;
  if (act === 'rm') {
    S.files.splice(idx, 1);
    markDryRunStale(); scheduleClipCheck(); renderQueue(); syncBenchQuickPick(); refreshDisk();
  } else if (act === 'insp') inspectPaths([x.path], true);
  else if (act === 'bench') { $('#b_path').value = x.path; setView('advisor'); }
}

// ── Sliding Presets Rail Controls ────────────────────────────────────────────
function updatePresetArrows() {}   // presets are a grid now (kept: called from several places)
