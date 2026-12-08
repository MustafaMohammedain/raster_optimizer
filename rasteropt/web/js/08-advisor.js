'use strict';
// Raster Optimizer interface, part 8 of 10: the Codec Advisor workspace.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── 3-Column Advisor Workspace ───────────────────────────────────────────────
function syncBenchQuickPick() {
  const el = $('#benchQuick');
  const qFiles = S.files.filter(x => !x.isdir).slice(0, 5);
  if (!qFiles.length) { el.innerHTML = ''; return; }
  el.innerHTML = qFiles.map(x => `<button type="button" data-bp="${esc(x.path)}" title="${esc(x.path)}">${esc(baseName(x.path))}</button>`).join('');
  el.querySelectorAll('[data-bp]').forEach(b => b.onclick = () => { $('#b_path').value = b.dataset.bp; });
}

function setBenchMode(m) {
  S.benchMode = m;
  $$('#segBench button').forEach(b => b.classList.toggle('on', b.dataset.v === m));
  syncChoiceAria();
  $('#benchTrialOpts').hidden = m !== 'trial';
  $('#benchSpeedOpts').hidden = m !== 'speed';
  $('#benchTitle').textContent = m === 'trial' ? 'Codec Advisor' : 'Read Speed Test';
  renderBench();
}

async function runBench() {
  if (benchActive()) {
    api('/api/bench/cancel', {}).catch(e => toast(e.message, 'err'));
    return;
  }
  const path = ($('#b_path').value || '').trim();
  if (!path) { toast('Choose a raster file to test.', 'err'); return; }
  S.benchLogSince = 0;
  $('#benchLog').textContent = '';
  const cfg = {
    bench: S.benchMode, path,
    sample: Number($('#b_sample').value || 4096),
    spread: $('#b_spread').value === 'spread',
    rows: Number($('#b_rows').value || 4096),
    out_dir: ($('#b_outdir').value || '').trim(),
  };
  try { await api('/api/bench/run', { cfg }); pollOnce(); }
  catch (e) { toast(e.message, 'err'); }
}

function applyTrialRow(r, targetView) {
  if (!r.apply) return;
  const isCog = targetView === 'optimize';
  if (LERC.has(r.apply.compression) && !lercSupported(r.apply.compression, isCog, S.engine)) {
    toast(`${codecLabel(r.apply.compression)} is not supported by the selected GDAL build.`, 'err');
    return;
  }
  S.form.auto_route = false;
  S.form.mode = isCog ? 'cog' : 'compress';
  S.form.compression = r.apply.compression;
  if (r.apply.jpeg_quality != null) S.form.jpeg_quality = r.apply.jpeg_quality;
  if (r.apply.effort) S.form.effort = r.apply.effort;
  if (r.apply.zlevel != null) S.form.zlevel = r.apply.zlevel;
  if (r.apply.zstd_level != null) S.form.zstd_level = r.apply.zstd_level;
  if (r.apply.max_z_error != null) S.form.max_z_error = r.apply.max_z_error;
  markDryRunStale();
  setView(targetView);
  syncFormToDom();
  scheduleSaveForm();
  renderQueue();
  toast(`Applied ${r.label} to ${isCog ? 'Optimize' : 'Compress'}.`, 'ok');
}

function renderBench() {
  const b = S.bench;
  const active = benchActive();
  const btn = $('#btnBenchRun');
  const recBox = $('#benchRecBox');
  if (active) {
    btn.className = 'btn danger bigbtn';
    btn.innerHTML = `${ICON.stop}<span>Cancel test</span>`;
    btn.disabled = false;
  } else {
    btn.className = 'btn primary bigbtn';
    btn.innerHTML = `${ICON.play}<span>${S.benchMode === 'trial' ? 'Run Codec Advisor' : 'Run Read Speed Test'}</span>`;
    btn.disabled = !S.engine || jobActive();
  }

  const badge = $('#benchBadge');
  if (!b) {
    setStatusTag(badge, '', 'Ready');
    $('#benchProg').hidden = true;
    $('#benchBody').innerHTML = `<div class="empty fill">${ICON.bench}<b>${S.benchMode === 'trial' ? 'Find the best codec for your raster' : 'Measure cold-disk GDAL read speed'}</b><span>${S.benchMode === 'trial' ? 'Pick a raster on the left, then select Run Codec Advisor. DEFLATE, ZSTD, LZW, LERC, JPEG and WebP are tried on sample windows of it.' : 'Pick a large raster, then select Run Read Speed Test. Strips are converted with several GDAL cache and thread settings and timed.'}</span></div>`;
    recBox.innerHTML = `<div class="side-note">The recommendation appears here when a test finishes.</div>`;
    return;
  }

  const stateMap = { running: ['acc', 'Running'], cancelling: ['warn', 'Cancelling'], done: ['ok', 'Done'], failed: ['err', 'Failed'], stopped: ['warn', 'Stopped'] };
  const [bCls, bTxt] = stateMap[b.state] || ['', b.state];
  setStatusTag(badge, bCls, active ? `${bTxt}, ${fmtTime(b.elapsed)}` : bTxt);

  $('#benchProg').hidden = !active;
  if (active) {
    $('#benchProgName').textContent = b.file_name || 'Testing…';
    $('#benchStage').textContent = b.stage || 'Working';
    $('#benchPct').textContent = `${b.pct || 0}%`;
    $('#benchBar i').style.width = `${Math.max(0, Math.min(100, b.pct || 0))}%`;
  }

  const rows = b.results || [];
  const meta = rows.find(r => r.kind === 'meta');
  const items = rows.filter(r => r.kind === 'trial' || r.kind === 'speed');
  const body = $('#benchBody');
  const num = (v, d = 1) => (v == null || !isFinite(v)) ? '—' : Number(v).toFixed(d);
  const mbs = v => (v == null || !isFinite(v)) ? '—' : `${Number(v).toFixed(v >= 100 ? 0 : 1)} MB/s`;

  if (!items.length && !meta) {
    body.innerHTML = active
      ? `<div class="empty fill"><span class="spin" style="width:24px;height:24px"></span><b>${esc(b.stage || 'Sampling raster…')}</b></div>`
      : `<div class="empty fill">${ICON.info}<b>No test rows</b><span>Check the live log on the right for details.</span></div>`;
    return;
  }

  const parts = [];
  if (meta) {
    const sample = meta.mode === 'trial'
      ? `<span class="badge">${meta.windows > 1 ? meta.windows + ' windows, ' : ''}${num((meta.sample_px || 0) / 1e6, 1)} MP sample</span>`
      : `<span class="badge">${esc(meta.codec || '')}, strips of ${meta.rows} rows</span>`;
    parts.push(`<div class="bhead"><b>${esc(meta.file)}</b><span>${Number(meta.width).toLocaleString()} × ${Number(meta.height).toLocaleString()} px, ${meta.bands} band${meta.bands === 1 ? '' : 's'}, ${esc(meta.dtype)}, ${fmtBytes(meta.src_bytes)}</span>${sample}</div>`);
  }

  if (items.length && items[0].kind === 'trial') {
    const ok = items.filter(x => x.ok);
    const maxEst = Math.max(1, ...ok.map(x => x.est_bytes || 0));
    const bySize = (a, c) => (a.est_bytes || 1e18) - (c.est_bytes || 1e18);
    const bestLossless = ok.filter(x => !x.lossy).sort(bySize)[0];
    const bestLossy = ok.filter(x => x.lossy && x.apply).sort(bySize)[0];

    const fidelity = r => {
      if (!r.lossy) return 'Lossless (exact)';
      if (r.psnr != null) return `PSNR ${num(r.psnr, 1)} dB`;
      if (r.max_err != null) return `max error ${Number(r.max_err).toPrecision(3)}`;
      return 'Lossy';
    };
    const trs = items.map((r, i) => {
      if (!r.ok) return `<tr><td><b>${esc(r.label)}</b></td><td colspan="6" style="color:var(--err)">${esc(r.error || 'Failed')}</td></tr>`;
      const isBest = r === bestLossless || r === bestLossy;
      const pct = Math.max(4, Math.round((r.est_bytes / maxEst) * 100));
      const tag = r === bestLossless ? ' <span class="badge ok">Smallest lossless</span>'
        : r === bestLossy ? ' <span class="badge acc">Smallest lossy</span>' : '';
      return `<tr class="${isBest ? 'best' : ''}">
        <td><b>${esc(r.label)}</b>${tag}${r.note ? `<div class="sub">${esc(r.note)}</div>` : ''}</td>
        <td><div class="bbar-wrap"><div class="bbar ${isBest ? 'ok' : ''}"><i style="width:${pct}%"></i></div><span class="num">${fmtBytes(r.est_bytes)}</span></div></td>
        <td class="r mono">${num(r.factor, 1)}×</td>
        <td class="r mono">${mbs(r.write_mbs)}</td>
        <td class="r mono">${mbs(r.read_mbs)}</td>
        <td class="nowrap"${r.lossy ? '' : ' title="Pixel values stay exact"'}>${esc(fidelity(r))}</td>
        <td class="r">${r.apply ? `<div class="acts use-for"><button class="btn-link" type="button" data-apply-opt="${i}" aria-label="Use ${esc(r.label)} for Optimize">Optimize</button><button class="btn-link" type="button" data-apply-comp="${i}" aria-label="Use ${esc(r.label)} for Compress">Compress</button></div>` : '<span class="badge" title="Not available as an Optimize / Compress setting yet">Info</span>'}</td>
      </tr>`;
    }).join('');
    parts.push(`<div class="tblwrap"><table class="tbl">
      <thead><tr><th>Codec / Level</th><th>Est. Full Size</th><th class="r" title="Uncompressed size / compressed size">Ratio</th><th class="r">Write</th><th class="r">Read</th><th>Fidelity</th><th class="r">Use for</th></tr></thead>
      <tbody>${trs}</tbody>
    </table></div>`);
    body.innerHTML = `<div class="bwrap">${parts.join('')}</div>`;
    body.querySelectorAll('[data-apply-opt]').forEach(btn => btn.onclick = () => applyTrialRow(items[Number(btn.dataset.applyOpt)], 'optimize'));
    body.querySelectorAll('[data-apply-comp]').forEach(btn => btn.onclick = () => applyTrialRow(items[Number(btn.dataset.applyComp)], 'compress'));

    const card = (r, badge, cls, idp) => !r ? '' : `<div class="rec-card">
        <span class="badge ${cls}" style="align-self:flex-start">${badge}</span>
        <b>${esc(r.label)}, ~${fmtBytes(r.est_bytes)} (${num(r.factor, 1)}× smaller)</b>
        <p>${r.lossy ? `${esc(fidelity(r))} on the sample; pixel values change.` : 'Pixel values stay exact.'} Writes at ${mbs(r.write_mbs)} on this PC.</p>
        ${r.apply ? `<div class="row"><button class="btn sm grow" type="button" id="${idp}Opt">Apply to Optimize</button><button class="btn sm grow" type="button" id="${idp}Comp">Compress</button></div>` : ''}
      </div>`;
    recBox.innerHTML = (bestLossless || bestLossy)
      ? card(bestLossless, 'Smallest lossless', 'ok', 'recLl') + card(bestLossy, 'Smallest lossy', 'acc', 'recLy')
      : `<div class="side-note">No codec finished on this raster &mdash; see the log.</div>`;
    for (const [idp, r] of [['recLl', bestLossless], ['recLy', bestLossy]]) {
      const bo = $(`#${idp}Opt`), bc = $(`#${idp}Comp`);
      if (bo) bo.onclick = () => applyTrialRow(r, 'optimize');
      if (bc) bc.onclick = () => applyTrialRow(r, 'compress');
    }
  } else if (items.length && items[0].kind === 'speed') {
    const ok = items.filter(x => x.ok && x.seconds > 0);
    const maxMbs = Math.max(1, ...ok.map(x => x.mbps || 0));
    const fastest = ok.filter(x => x.role === 'config').sort((a, c) => (c.mbps || 0) - (a.mbps || 0))[0];
    const disk = ok.find(x => x.role === 'reference');
    const trs = items.map(r => {
      const best = r === fastest;
      const pct = Math.max(4, Math.round(((r.mbps || 0) / maxMbs) * 100));
      const tag = best ? ' <span class="badge ok">Fastest</span>'
        : r.role === 'reference' ? ' <span class="badge">Disk limit</span>'
        : r.role === 'cached' ? ' <span class="badge">Cached repeat</span>' : '';
      return `<tr class="${best ? 'best' : ''}">
        <td><b>${esc(r.label)}</b>${tag}${r.cache_mb ? `<div class="sub">cache ${r.cache_mb} MB${r.threads ? ', threads ' + esc(r.threads) : ''}</div>` : ''}</td>
        <td class="r mono">${r.ok ? fmtTime(r.seconds) : '—'}</td>
        <td><div class="bbar-wrap"><div class="bbar ${best ? 'ok' : ''}"><i style="width:${pct}%"></i></div><span class="num">${r.ok ? mbs(r.mbps) : esc(r.error || 'Error')}</span></div></td>
        <td class="r mono">${r.ok && r.est_full_s ? fmtTime(r.est_full_s) : '—'}</td>
      </tr>`;
    }).join('');
    parts.push(`<div class="tblwrap"><table class="tbl">
      <thead><tr><th>Configuration</th><th class="r">Strip time</th><th>Throughput</th><th class="r">Est. full raster</th></tr></thead>
      <tbody>${trs}</tbody>
    </table></div>`);
    body.innerHTML = `<div class="bwrap">${parts.join('')}</div>`;

    recBox.innerHTML = fastest ? `<div class="rec-card">
        <span class="badge ok" style="align-self:flex-start">Fastest setup</span>
        <b>${esc(fastest.label)}</b>
        <p>${mbs(fastest.mbps)} on a cold strip${disk ? ` (plain disk read: ${mbs(disk.mbps)})` : ''}.</p>
      </div>` : `<div class="side-note">Run the test to compare setups.</div>`;
  }
}
