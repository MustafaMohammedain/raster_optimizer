'use strict';
// Raster Optimizer interface, part 7 of 10: the Inspect workspace.
// The parts are classic scripts loaded in order by index.html and share one global scope.

// ── 3-Column Inspect Workspace ───────────────────────────────────────────────
async function inspectPaths(paths, switchTab = false) {
  if (!paths || !paths.length) return;
  if (switchTab) setView('inspect');
  if (!S.engine) { toast('Select a GDAL environment first.', 'err'); openDeps(); return; }
  const clean = [...new Set(paths.map(p => String(p).trim()).filter(Boolean))];
  for (const p of clean) {
    const k = fkey(p);
    if (!S.insp.some(x => fkey(x.path) === k)) S.insp.push({ path: p, file: baseName(p), loading: true });
  }
  S.inspSel = fkey(clean[0]);
  renderInspectList();
  renderInspectDetail();
  let failMsg = 'Not found, or not a raster file';
  try {
    const res = await api('/api/inspect', { paths: clean });
    for (const r of res.results || []) {
      const k = fkey(r.path);
      const i = S.insp.findIndex(x => fkey(x.path) === k);
      if (i >= 0) S.insp[i] = r; else S.insp.push(r);
      S.finfo[k] = r;
    }
  } catch (e) { toast(e.message, 'err'); failMsg = e.message; }
  // paths the server skipped (folders, missing files) or a failed request
  const asked = new Set(clean.map(fkey));
  S.insp = S.insp.map(x => (x.loading && asked.has(fkey(x.path)))
    ? { path: x.path, file: x.file, ok: false, error: failMsg } : x);
  renderInspectList();
  renderInspectDetail();
}

function renderInspectList() {
  $('#navInspCount').textContent = S.insp.length ? String(S.insp.length) : '';
  const el = $('#inspList');
  if (!S.insp.length) {
    el.innerHTML = `<div class="empty">${ICON.search}<b>No rasters loaded</b><span>Add files here, or use Inspect on a raster in the batch list or results.</span></div>`;
    return;
  }
  el.innerHTML = S.insp.map(r => {
    const k = fkey(r.path);
    const on = k === S.inspSel;
    const dotCls = r.loading ? '' : (!r.ok ? 'err' : (r.cog?.valid ? 'ok' : 'no'));
    const dotTip = r.loading ? 'Reading…' : (!r.ok ? 'Unreadable file' : (r.cog?.valid ? 'Valid COG' : 'Standard raster (not COG)'));
    const sub = r.loading ? 'Inspecting…'
      : r.ok ? `${Number(r.width).toLocaleString()} × ${Number(r.height).toLocaleString()}, ${r.bands} band${r.bands === 1 ? '' : 's'}, ${fmtBytes(r.size_bytes)}`
      : (r.error || 'Error');
    return `<div class="iitem${on ? ' on' : ''}">
      <button class="iitem-sel" type="button" data-ikey="${esc(k)}" aria-pressed="${on}" title="${esc(r.path)}">
        <span class="cog-dot ${dotCls}" title="${esc(dotTip)}"></span>
        <span class="info"><b>${esc(r.file || baseName(r.path))}</b><span>${esc(sub)}</span></span>
      </button>
      <button class="btn xs ghost rm" type="button" data-irm="${esc(k)}" title="Remove from the list" aria-label="Remove ${esc(r.file || baseName(r.path))} from the list">${ICON.x}</button>
    </div>`;
  }).join('');
}

function renderHistogramSvg(hist) {
  if (!hist || !hist.length) return '';
  const mx = Math.max(1, ...hist);
  const w = 240, h = 42, bw = w / hist.length;
  const rects = hist.map((v, i) => {
    const bh = Math.max(v > 0 ? 2 : 0, Math.round((v / mx) * (h - 4)));
    return `<rect x="${(i * bw + 0.5).toFixed(1)}" y="${h - bh}" width="${Math.max(1, bw - 1.2).toFixed(1)}" height="${bh}" rx="1" fill="var(--accent)"/>`;
  }).join('');
  return `<svg class="hist-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">${rects}</svg>`;
}

function renderBandStatsHtml(path) {
  const k = fkey(path);
  const st = S.stats[k];
  if (!st) {
    return `<div class="row" style="justify-content:space-between;flex-wrap:wrap">
      <span class="hint">Compute minimum, maximum, mean, standard deviation and a 32-bin histogram for each band.</span>
      <div class="row">
        <button class="btn sm" type="button" id="btnStatsApprox">Compute stats (Fast)</button>
        <button class="btn sm ghost" type="button" id="btnStatsExact">Exact full scan</button>
      </div>
    </div>`;
  }
  if (st.loading) {
    return `<div class="row hint"><span class="spin"></span><span>Computing ${st.approx ? 'fast approximate' : 'exact full-scan'} band statistics&hellip;</span></div>`;
  }
  if (st.error) {
    return `<div class="row" style="justify-content:space-between"><span class="hint err">${esc(st.error)}</span><button class="btn sm" type="button" id="btnStatsApprox">Retry</button></div>`;
  }
  const cards = (st.bands || []).map(b => {
    if (b.error) {
      return `<div class="stcard"><div class="stcard-h"><span>Band ${b.index} (${esc(b.colorinterp)})</span><span class="badge err">Error</span></div><span class="hint err">${esc(b.error)}</span></div>`;
    }
    return `<div class="stcard">
      <div class="stcard-h"><span>Band ${b.index} (${esc(b.colorinterp)})</span><span class="badge">${esc(b.dtype)}</span></div>
      ${renderHistogramSvg(b.hist)}
      <div class="stnums">
        <div><span>Min</span><b>${b.min}</b></div>
        <div><span>Max</span><b>${b.max}</b></div>
        <div><span>Mean</span><b>${b.mean}</b></div>
        <div><span>Std</span><b>${b.stddev}</b></div>
        ${b.valid_pct != null ? `<div><span>Valid</span><b>${b.valid_pct}%</b></div>` : ''}
      </div>
    </div>`;
  }).join('');
  return `<div class="row" style="justify-content:space-between;flex-wrap:wrap">
    <span class="hint">${st.approx ? 'Fast approximate scan' : 'Exact full-pixel scan'}, ${st.bands?.length || 0} of ${st.total_bands || 0} band${st.total_bands === 1 ? '' : 's'}</span>
    <div class="row">
      ${st.approx ? `<button class="btn xs" type="button" id="btnStatsExact">Run exact scan</button>` : `<button class="btn xs" type="button" id="btnStatsApprox">Refresh fast</button>`}
    </div>
  </div><div class="stats-grid">${cards}</div>`;
}

async function computeBandStats(path, approx) {
  const k = fkey(path);
  S.stats[k] = { loading: true, approx };
  const host = $('#statsBody');
  if (host) host.innerHTML = renderBandStatsHtml(path);
  try { S.stats[k] = await api('/api/stats', { path, approx }); }
  catch (e) { S.stats[k] = { error: e.message }; }
  if (S.inspSel === k) {
    const h = $('#statsBody');
    if (h) { h.innerHTML = renderBandStatsHtml(path); wireStatsButtons(path); }
  }
}

function wireStatsButtons(path) {
  const ba = $('#btnStatsApprox');
  const be = $('#btnStatsExact');
  if (ba) ba.onclick = () => computeBandStats(path, true);
  if (be) be.onclick = () => computeBandStats(path, false);
}

function renderInspectDetail() {
  const el = $('#inspDetail');
  const side = $('#inspSide');
  const lbl = $('#thumbSrcLbl');
  const inf = S.insp.find(x => fkey(x.path) === S.inspSel);
  if (!inf) {
    lbl.textContent = '';
    el.innerHTML = `<div class="empty fill">
      ${ICON.search}
      <b>Inspect any raster</b>
      <span>Examine CRS, WGS84 extent, storage efficiency, band definitions, GIS health checks, band statistics, quick-look previews, and optional COG compliance.</span>
      <div class="row" style="margin-top:8px">
        <button class="btn primary" id="emInspAdd" type="button">Add rasters to inspect</button>
        <button class="btn" id="emInspPaste" type="button">Paste paths</button>
      </div>
    </div>`;
    side.innerHTML = `<div class="empty fill">${ICON.file}<b>No preview</b><span>Select a raster on the left to view its quick-look preview and DEM color ramps here.</span></div>`;
    $('#emInspAdd').onclick = () => pickAndInspect();
    $('#emInspPaste').onclick = () => openPaste('inspect');
    return;
  }
  if (inf.loading) {
    lbl.textContent = 'Reading…';
    el.innerHTML = `<div class="empty fill"><span class="spin" style="width:24px;height:24px"></span><b>Inspecting ${esc(inf.file)}&hellip;</b></div>`;
    side.innerHTML = `<div class="ssec"><div class="thumb-box"><span class="spin"></span></div></div>`;
    return;
  }
  if (!inf.ok) {
    lbl.textContent = 'Error';
    el.innerHTML = `<div class="empty fill">${ICON.err}<b>Cannot inspect ${esc(inf.file)}</b><span>${esc(inf.error || 'Unknown error')}</span></div>`;
    side.innerHTML = '';
    return;
  }

  const cogOk = !!inf.cog?.valid;
  const srcPair = S.sourceMap[fkey(inf.path)];
  const shortUnit = u => ({ metre: 'm', meter: 'm', metres: 'm', meters: 'm', degree: '°', degrees: '°', foot: 'ft', feet: 'ft', 'us survey foot': 'ft', kilometre: 'km', kilometer: 'km' }[String(u || '').toLowerCase()] || u || '');
  const pxFull = inf.pixel_size ? `${Number(Math.abs(inf.pixel_size[0]).toPrecision(5))} × ${Number(Math.abs(inf.pixel_size[1]).toPrecision(5))}${inf.units ? ' ' + inf.units : ''}` : '—';
  let pxTxt = '—';
  if (inf.pixel_size) {
    const px0 = Number(Math.abs(inf.pixel_size[0]).toPrecision(5));
    const px1 = Number(Math.abs(inf.pixel_size[1]).toPrecision(5));
    const u = shortUnit(inf.units);
    pxTxt = (!inf.non_square_px && px0 === px1)
      ? `${px0}${u ? ' ' + u : ''}`
      : `${px0} × ${px1}${u ? ' ' + u : ''}`;
  }
  const extTxt = inf.extent ? inf.extent.map(v => Number(v.toFixed(3))).join(', ') : '—';
  const wgsTxt = inf.extent_wgs84 ? `${inf.extent_wgs84[0]}, ${inf.extent_wgs84[1]}  →  ${inf.extent_wgs84[2]}, ${inf.extent_wgs84[3]}` : '—';
  const ratioSub = !inf.raw_bytes ? ''
    : (inf.compression_ratio >= 1.05 ? `Raw ${fmtBytes(inf.raw_bytes)}, ${inf.compression_ratio}× smaller` : `Raw ${fmtBytes(inf.raw_bytes)}`);

  const notesHtml = (inf.gis_notes || []).map(n => {
    const ic = n.lvl === 'ok' ? ICON.ok : n.lvl === 'warn' ? ICON.warn : ICON.info;
    return `<div class="gnote ${n.lvl}">${ic}<div><b>${esc(n.label)}</b><span>${esc(n.detail)}</span></div></div>`;
  }).join('');

  const ovrs = (inf.bands_detail || [])[0]?.overviews || [];
  let pyrHtml = `<div class="pyr-row"><span>Full res</span><div class="pyr-bar"><i style="width:100%"></i></div><span class="mono" style="text-align:right">${inf.width}×${inf.height}</span></div>`;
  for (const o of ovrs) {
    const p = Math.max(4, Math.round((o.w / Math.max(1, inf.width)) * 100));
    pyrHtml += `<div class="pyr-row"><span>1/${o.factor || '?'}×</span><div class="pyr-bar"><i style="width:${p}%"></i></div><span class="mono" style="text-align:right">${o.w}×${o.h}</span></div>`;
  }
  if (!ovrs.length) pyrHtml += `<div class="hint">No internal or external overview pyramid levels.</div>`;

  const chkHtml = (inf.checks || []).map(c => {
    const ic = c.status === 'ok' ? ICON.ok : c.status === 'fail' ? ICON.err : c.status === 'warn' ? ICON.warn : ICON.info;
    return `<div class="chk">${ic}<div><b>${esc(c.label)}</b><span>${esc(c.detail)}</span></div></div>`;
  }).join('');

  const bRows = (inf.bands_detail || []).map(b => `<tr>
    <td class="mono">${b.index}</td>
    <td>${esc(b.dtype)}</td>
    <td class="mono">${b.bit_depth ? b.bit_depth + '-bit' : '—'}</td>
    <td>${esc(b.colorinterp)}</td>
    <td class="mono">${esc(b.block)}</td>
    <td class="mono">${b.nodata ?? '—'}</td>
    <td class="mono">${b.color_table_count ? `${b.color_table_count}` : '—'}</td>
    <td class="mono">${(b.overviews || []).length}</td>
  </tr>`).join('');

  const mdEntries = Object.entries(inf.metadata || {});
  const stEntries = Object.entries(inf.image_structure || {});
  const mdRows = [
    ...stEntries.map(([k, v]) => `<tr><td class="mono">IMAGE_STRUCTURE.${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`),
    ...mdEntries.map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`),
  ].join('');
  const metaCount = mdEntries.length + stEntries.length;

  el.innerHTML = `
    <div class="ihead">
      <div>
        <h2>${esc(inf.file)}</h2>
        <div class="ipath">${esc(inf.path)}</div>
      </div>
    </div>

    <div class="imetric-strip">
      <div class="mcell">
        <span class="mlbl">Dimensions &amp; Bands</span>
        <b class="mval">${inf.width.toLocaleString()} × ${inf.height.toLocaleString()}</b>
        <span class="msub">${inf.bands} band${inf.bands === 1 ? '' : 's'}, ${esc(inf.dtype || '—')}</span>
      </div>
      <div class="mcell">
        <span class="mlbl">Disk Size &amp; Efficiency</span>
        <b class="mval">${fmtBytes(inf.size_bytes)}</b>
        <span class="msub">${esc(ratioSub)}</span>
      </div>
      <div class="mcell">
        <span class="mlbl">Pixel Size</span>
        <b class="mval" title="${esc(pxFull)}">${esc(pxTxt)}</b>
        <span class="msub">${inf.area_sqkm != null ? `Area: ${fmtArea(inf.area_sqkm)}` : (inf.rotated ? 'Rotated grid' : 'North-up grid')}</span>
      </div>
      <div class="mcell">
        <span class="mlbl">Coordinate System</span>
        <b class="mval">${esc(inf.epsg || (inf.crs ? 'Custom CRS' : 'No CRS'))}</b>
        <span class="msub">${esc(inf.crs || inf.proj_type || 'Unprojected')}</span>
      </div>
    </div>

    <div class="dcard">
      <div class="dcard-h"><h3>GIS Properties &amp; Storage</h3><span class="sub">${esc(inf.driver_short || '')}${inf.tiff ? ', ' + esc(inf.tiff) : ''}</span></div>
      <div class="dcard-b">
        <div class="notes-list">${notesHtml}</div>
        <dl class="kv">
          <dt>CRS / Projection</dt><dd>${esc(inf.crs || 'None')}${inf.epsg ? ` <span class="badge">${esc(inf.epsg)}</span>` : ''}${inf.proj_type ? ` <span class="badge">${esc(inf.proj_type)}</span>` : ''}</dd>
          ${inf.datum ? `<dt>Datum</dt><dd>${esc(inf.datum)}</dd>` : ''}
          <dt>Native Extent</dt><dd class="mono">${esc(extTxt)}</dd>
          <dt>WGS84 Extent</dt><dd class="mono">${esc(wgsTxt)}</dd>
          <dt>Ground Area</dt><dd>${fmtArea(inf.area_sqkm)}</dd>
          <dt>Compression</dt><dd>${esc(inf.compression || 'Uncompressed')}${inf.predictor ? `, predictor ${esc(inf.predictor)}` : ''}${inf.quality ? `, quality ${esc(inf.quality)}` : ''}${inf.max_z_error != null && inf.max_z_error !== '' ? `, max error ${esc(inf.max_z_error)}${Number(inf.max_z_error) === 0 ? ' (lossless)' : ''}` : ''}</dd>
          <dt>Layout &amp; Tiles</dt><dd>${inf.tiled ? `Tiled (${esc(inf.block)})` : `Stripped (${esc(inf.block)})`}${inf.tile_count ? `, ${inf.tile_count.toLocaleString()} blocks` : ''}${inf.interleave ? `, ${esc(inf.interleave)} interleave` : ''}</dd>
          <dt>Photometric / Mask</dt><dd>${esc(inf.photometric || 'Default')}, ${esc(inf.mask || '—')}</dd>
          <dt>Pixel Alignment</dt><dd>${esc(inf.area_or_point || 'Not declared (Area default)')}</dd>
          <dt>Overviews</dt><dd>${inf.overviews || 0} level${inf.overviews === 1 ? '' : 's'}${inf.external_ovr ? ' (external .ovr)' : ''}</dd>
          ${inf.side_files?.length ? `<dt>Sidecar files</dt><dd class="mono">${esc(inf.side_files.join(', '))}</dd>` : ''}
        </dl>
      </div>
    </div>

    <div class="dcard">
      <div class="dcard-h"><h3>Bands</h3><span class="sub">${inf.bands} band${inf.bands === 1 ? '' : 's'}</span></div>
      <div class="tblwrap" style="border:0;border-radius:0"><table class="tbl">
        <thead><tr><th>#</th><th>Type</th><th>Depth</th><th>Color</th><th>Block</th><th>NoData</th><th>Palette</th><th>Overviews</th></tr></thead>
        <tbody>${bRows}</tbody>
      </table></div>
    </div>

    <details class="ecard" id="ecStats">
      <summary>${ICON.chev}<span>Band Statistics &amp; Histograms</span><span class="badge">On demand</span><span class="sub">Min, Max, Mean, Std &amp; distribution</span></summary>
      <div class="ecard-b" id="statsBody">${renderBandStatsHtml(inf.path)}</div>
    </details>

    <details class="ecard" id="ecCog">
      <summary>
        ${ICON.chev}
        <span>COG Compliance Audit &amp; Pyramid</span>
        <span class="badge ${cogOk ? 'ok' : 'warn'}">${cogOk ? 'Valid COG' : 'Not COG'}</span>
        <span class="sub">${inf.cog?.verified ? 'GDAL COG validator' : 'Structural check'}</span>
      </summary>
      <div class="ecard-b">
        <div class="row" style="justify-content:space-between;flex-wrap:wrap">
          <span class="hint">${cogOk ? 'Meets the Cloud Optimized GeoTIFF rules for tiling, overviews and byte order.' : 'Misses one or more rules that cloud range requests depend on.'}</span>
          ${!cogOk ? `<button class="btn sm" type="button" id="btnCogConvert">Optimize to COG</button>` : ''}
        </div>
        <div class="chklist">${chkHtml}</div>
        <div>
          <div class="subhead">Overviews (${ovrs.length} level${ovrs.length === 1 ? '' : 's'})</div>
          <div class="pyr">${pyrHtml}</div>
        </div>
      </div>
    </details>

    <details class="ecard" id="ecMeta">
      <summary>${ICON.chev}<span>Metadata Tags &amp; CRS WKT</span><span class="badge">${metaCount} tags</span><span class="sub">${[inf.has_rpc && 'RPC', inf.has_exif && 'EXIF', 'header tags'].filter(Boolean).join(', ')}</span></summary>
      <div class="ecard-b">
        ${mdRows ? `<div class="tblwrap"><table class="tbl"><thead><tr><th>Tag</th><th>Value</th></tr></thead><tbody>${mdRows}</tbody></table></div>` : '<span class="hint">No custom metadata tags found.</span>'}
        ${inf.wkt ? `<div><div class="subhead">Spatial Reference WKT</div><pre class="wkt-pre mono">${esc(inf.wkt)}</pre></div>` : ''}
      </div>
    </details>
  `;

  side.innerHTML = `
    <div class="ssec" id="thumbHost">
      <div class="thumb-box"><span class="spin"></span><span class="thumb-note">Generating preview&hellip;</span></div>
    </div>
    <div class="ssec">
      <div class="ssec-h"><span>Actions</span></div>
      <div class="insp-act-grid">
        <button class="btn sm primary" type="button" id="btnInspOpt">Optimize (COG)</button>
        <button class="btn sm" type="button" id="btnInspComp">Compress</button>
        <button class="btn sm" type="button" id="btnInspAdv">${ICON.bench} Advisor</button>
        <button class="btn sm" type="button" id="btnInspOpen">${ICON.open} Explorer</button>
      </div>
      <button class="btn sm ghost wide" type="button" id="btnInspRe">${ICON.retry} Re-inspect file</button>
    </div>
  `;

  $('#btnInspOpen').onclick = () => api('/api/open', { path: inf.path }).catch(e => toast(e.message, 'err'));
  $('#btnInspRe').onclick = () => { delete S.thumbs[fkey(inf.path)]; delete S.stats[fkey(inf.path)]; inspectPaths([inf.path]); };
  $('#btnInspOpt').onclick = () => { addPaths([inf.path]); setView('optimize'); setWsTab('setup'); };
  $('#btnInspComp').onclick = () => { addPaths([inf.path]); setView('compress'); setWsTab('setup'); };
  $('#btnInspAdv').onclick = () => { $('#b_path').value = inf.path; setView('advisor'); };
  const bcog = $('#btnCogConvert');
  if (bcog) bcog.onclick = () => { addPaths([inf.path]); setView('optimize'); setWsTab('setup'); };
  wireStatsButtons(inf.path);

  loadThumbFor(inf.path, srcPair);
}

async function fetchThumb(path, force = false) {
  const k = fkey(path);
  if (!force && S.thumbs[k] && !S.thumbs[k].needs_confirm) return S.thumbs[k];
  try {
    const res = await api('/api/thumb', { path, size: 600, force });
    S.thumbs[k] = res;
    return res;
  } catch (e) { return { error: e.message }; }
}

async function loadThumbFor(path, srcPair, force = false) {
  const host = $('#thumbHost');
  const lbl = $('#thumbSrcLbl');
  if (!host) return;
  if (force) {
    host.innerHTML = `<div class="thumb-box"><span class="spin"></span><span class="thumb-note">Rendering subsampled fast preview&hellip;</span></div>`;
  }
  const cur = await fetchThumb(path, force);
  if (S.inspSel !== fkey(path)) return;

  if (cur.needs_confirm) {
    if (lbl) lbl.textContent = 'No overviews';
    host.innerHTML = `<div class="thumb-box">
      ${ICON.warn}
      <b>${cur.width.toLocaleString()} × ${cur.height.toLocaleString()} (${cur.megapixels} MP)</b>
      <span class="thumb-note">This ${fmtBytes(cur.size_bytes)} raster has no overviews. Load a fast subsampled preview safely without decoding the entire file.</span>
      <button class="btn sm" type="button" id="btnForceThumb">Load Fast Preview</button>
    </div>`;
    $('#btnForceThumb').onclick = () => loadThumbFor(path, srcPair, true);
    return;
  }

  if (cur.error || !cur.png) {
    if (lbl) lbl.textContent = 'Unavailable';
    host.innerHTML = `<div class="thumb-box"><span class="thumb-note">${esc(cur.error || 'Preview unavailable')}</span></div>`;
    return;
  }

  const srcBadge = cur.source === 'overviews' ? 'Overviews' : cur.subsampled ? 'Subsampled' : 'Full-res';
  if (lbl) lbl.textContent = srcPair ? `Before and after, ${srcBadge}` : srcBadge;

  if (srcPair && srcPair.input) {
    const orig = await fetchThumb(srcPair.input, false);
    if (S.inspSel !== fkey(path)) return;
    if (orig.png) {
      host.innerHTML = `<div class="cmp-grid">
        <div class="cmp-col"><div class="clbl"><span>Before</span><span class="mono">${fmtBytes(srcPair.original_bytes)}</span></div><div class="thumb-box" id="tbBefore"></div></div>
        <div class="cmp-col"><div class="clbl"><span>After (${srcPair.reduction_pct >= 0 ? '-' : '+'}${Math.abs(srcPair.reduction_pct || 0).toFixed(1)}%)</span><span class="mono">${fmtBytes(srcPair.final_bytes)}</span></div><div class="thumb-box" id="tbAfter"></div></div>
      </div><div id="rampHost"></div>`;
      renderThumbMedia($('#tbBefore'), orig);
      renderThumbMedia($('#tbAfter'), cur);
      renderRampBar($('#rampHost'), cur, () => { renderThumbMedia($('#tbBefore'), orig); renderThumbMedia($('#tbAfter'), cur); });
      return;
    }
  }
  host.innerHTML = `<div class="thumb-box" id="tbSingle"></div><div id="rampHost"></div>`;
  renderThumbMedia($('#tbSingle'), cur);
  renderRampBar($('#rampHost'), cur, () => renderThumbMedia($('#tbSingle'), cur));
}

function rampColor(stops, t) {
  t = Math.max(0, Math.min(1, t));
  for (let i = 1; i < stops.length; i++) {
    if (t <= stops[i][0]) {
      const a = stops[i - 1], b = stops[i];
      const f = (t - a[0]) / Math.max(1e-6, b[0] - a[0]);
      return [a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f];
    }
  }
  const last = stops[stops.length - 1];
  return [last[1], last[2], last[3]];
}

function renderThumbMedia(box, t) {
  if (!box) return;
  const src = 'data:image/png;base64,' + t.png;
  if (!t.ramp || S.ramp === 'gray') { box.innerHTML = `<img src="${src}" alt="Quick-look preview">`; return; }
  const img = new Image();
  img.onload = () => {
    const c = document.createElement('canvas');
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    const ctx = c.getContext('2d');
    ctx.drawImage(img, 0, 0);
    const id = ctx.getImageData(0, 0, c.width, c.height);
    const d = id.data, stops = RAMPS[S.ramp] || RAMPS.terrain;
    for (let i = 0; i < d.length; i += 4) {
      if (d[i + 3] === 0) continue;
      const [r, g, b] = rampColor(stops, d[i] / 255);
      d[i] = r; d[i + 1] = g; d[i + 2] = b;
    }
    ctx.putImageData(id, 0, 0);
    box.innerHTML = '';
    box.appendChild(c);
  };
  img.src = src;
}

function renderRampBar(host, t, redraw) {
  if (!host || !t.ramp) return;
  const stops = RAMPS[S.ramp] || RAMPS.terrain;
  const grad = 'linear-gradient(90deg,' + stops.map(s => `rgb(${s[1]},${s[2]},${s[3]}) ${Math.round(s[0] * 100)}%`).join(',') + ')';
  const fmtV = v => v == null ? '' : Number(v).toFixed(Math.abs(v) >= 100 ? 0 : 2);
  host.innerHTML = `<div class="rampbar">
    <div class="chips" id="rampChips">
      ${['terrain', 'viridis', 'magma', 'gray'].map(r => `<button type="button" class="${S.ramp === r ? 'on' : ''}" data-ramp="${r}">${r[0].toUpperCase() + r.slice(1)}</button>`).join('')}
    </div>
    <div class="leg"><span>${fmtV(t.lo)}</span><div class="grad" style="background:${grad}"></div><span>${fmtV(t.hi)}${t.unit ? ' ' + esc(t.unit) : ''}</span></div>
  </div>`;
  host.querySelectorAll('[data-ramp]').forEach(b => b.onclick = () => { S.ramp = b.dataset.ramp; redraw(); renderRampBar(host, t, redraw); });
}
