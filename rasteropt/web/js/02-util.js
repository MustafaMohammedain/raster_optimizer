'use strict';
// Raster Optimizer interface, part 2 of 10: effective settings, API calls, formatting, help badges.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── Effective Mode Config Helper ─────────────────────────────────────────────
function effectiveCfg(extra = {}) {
  const f = S.form;
  const isCog = f.mode === 'cog';
  return {
    ...f,
    tiled: isCog ? true : !!f.compress_tiled,
    blocksize: isCog ? Number(f.blocksize || 512) : Number(f.compress_blocksize || 512),
    overviews: isCog ? !!f.overviews : !!f.compress_overviews,
    resampling: isCog ? (f.resampling || 'AUTO') : (f.compress_resampling || 'AUTO'),
    ovr_resampling: isCog ? (f.resampling || 'AUTO') : (f.compress_resampling || 'AUTO'),
    max_z_error: Math.max(0, Number(f.max_z_error || 0) || 0),
    ...extra,
  };
}

// ── API & Formatting ─────────────────────────────────────────────────────────
async function api(url, body) {
  const opt = { headers: { 'X-Token': TOKEN } };
  if (body !== undefined) {
    opt.method = 'POST';
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(url, opt);
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

function fmtBytes(n) {
  if (n == null || !isFinite(n)) return '—';
  const sign = n < 0 ? '-' : '';
  let v = Math.abs(Number(n));
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return sign + (i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)) + ' ' + u[i];
}

function fmtTime(s) {
  if (s == null || !isFinite(s)) return '—';
  s = Math.max(0, Number(s));
  if (s < 10) return s.toFixed(1) + 's';
  if (s < 60) return Math.round(s) + 's';
  const m = Math.floor(s / 60), r = Math.round(s % 60);
  if (m < 60) return `${m}m ${String(r).padStart(2, '0')}s`;
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`;
}

function fmtArea(sqkm) {
  if (sqkm == null || !isFinite(sqkm)) return '—';
  if (sqkm < 0.01) return `${Math.round(sqkm * 1e6).toLocaleString()} m²`;
  if (sqkm < 1) return `${(sqkm * 100).toFixed(2)} ha`;
  return `${sqkm.toFixed(sqkm >= 100 ? 1 : 2)} km²`;
}

function baseName(p) { return String(p || '').split(/[\\/]/).pop() || p; }
function dirName(p) {
  const s = String(p || '').replace(/[\\/]+$/, '');
  const i = Math.max(s.lastIndexOf('\\'), s.lastIndexOf('/'));
  return i > 0 ? s.slice(0, i) : '';
}
function stemName(p) { const b = baseName(p); const i = b.lastIndexOf('.'); return i > 0 ? b.slice(0, i) : b; }

function toast(msg, kind = 'info', action = null) {
  const el = document.createElement('div');
  el.className = 'toast' + (kind === 'err' ? ' err' : '');
  el.innerHTML = (kind === 'err' ? ICON.err : kind === 'ok' ? ICON.ok : ICON.info) + `<div>${esc(msg)}</div>`;
  if (action) {
    const b = document.createElement('button');
    b.className = 'btn sm'; b.textContent = action.label;
    b.onclick = () => { el.remove(); action.fn(); };
    el.appendChild(b);
  }
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), kind === 'err' ? 6000 : 3800);
}

function ask(title, bodyHtml, yesLabel = 'OK', danger = false, noLabel = 'Cancel') {
  return new Promise(resolve => {
    const d = $('#ask');
    $('#askTitle').textContent = title;
    $('#askBody').innerHTML = bodyHtml;
    $('#askNo').textContent = noLabel;
    const yes = $('#askYes');
    yes.textContent = yesLabel;
    yes.className = 'btn ' + (danger ? 'danger solid' : 'primary');
    const onClose = () => { d.removeEventListener('close', onClose); resolve(d.returnValue === 'yes'); };
    d.addEventListener('close', onClose);
    d.showModal();
  });
}

// ── Enhanced Geometric ? Parameter Help Badges & Popover ─────────────────────
function enhanceHelpIcons() {
  $$('.phelp').forEach(btn => { btn.innerHTML = QMARK_SVG; });
}

function applyParamHelp(on) {
  S.showHelp = !!on;
  document.body.classList.toggle('no-phelp', !S.showHelp);
  const b = $('#btnParamHelp');
  b.classList.toggle('on', S.showHelp);
  b.setAttribute('aria-pressed', S.showHelp);
  if (!S.showHelp) hideHelpPop();
  try { localStorage.setItem('ro_phelp_v5', S.showHelp ? '1' : '0'); } catch {}
}

let _popAnchor = null;
function showHelpPop(btn) {
  const info = PARAM_HELP[btn.dataset.help];
  if (!info || !S.showHelp) return;
  _popAnchor = btn;
  $('#helpPopTitle').textContent = info.title;
  $('#helpPopBody').textContent = info.body;
  $('#helpPopTip').textContent = info.tip || '';
  const pop = $('#helpPop');
  pop.hidden = false;
  const r = btn.getBoundingClientRect();
  const pw = pop.offsetWidth, ph = pop.offsetHeight;
  let left = r.right + 10;
  if (left + pw > window.innerWidth - 12) left = r.left - pw - 10;
  if (left < 12) left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.left));
  let top = r.top - 10;
  if (top + ph > window.innerHeight - 12) top = window.innerHeight - ph - 12;
  if (top < 60) top = 60;
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}
function hideHelpPop() { _popAnchor = null; $('#helpPop').hidden = true; }

document.addEventListener('pointerover', e => { const b = e.target.closest('.phelp'); if (b) showHelpPop(b); });
document.addEventListener('pointerout', e => { if (_popAnchor && e.target.closest('.phelp') === _popAnchor) hideHelpPop(); });
document.addEventListener('focusin', e => { const b = e.target.closest('.phelp'); if (b) showHelpPop(b); });
document.addEventListener('focusout', e => { if (_popAnchor && e.target.closest('.phelp') === _popAnchor) hideHelpPop(); });
document.addEventListener('click', e => {
  const b = e.target.closest('.phelp');
  if (b) { e.preventDefault(); e.stopPropagation(); showHelpPop(b); }
  else if (_popAnchor) hideHelpPop();
});
