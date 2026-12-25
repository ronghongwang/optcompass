'use strict';
const $ = s => document.querySelector(s);
const fmt = (n, d = 0) => (n == null || isNaN(n)) ? '—'
  : Number(n).toLocaleString('zh-TW', { maximumFractionDigits: d, minimumFractionDigits: d });
const sgn = (n, d = 0) => (n > 0 ? '+' : '') + fmt(n, d);
const cls = n => n > 0 ? 'up' : n < 0 ? 'down' : '';
const MULT = 50; // 台指選擇權每點 50 元
const NEAR = 0.08; // 部位集中區搜尋範圍：現價 ±8%

const S = { eod: null, live: null, tick: null, liveErr: false, code: null, tab: 'chart', mode: 'oi', range: 45, rentCode: null };

/* ---------- 交易日曆（休市日由後端提供） ---------- */
let OFF = new Set();
const isOff = d => (d + 4) % 7 === 6 || (d + 4) % 7 === 0 || OFF.has(d); // d：1970 起算的日數
const isoDay = s => Date.parse(s + 'T00:00:00Z') / 864e5;
const wallText = (ts, sec) => { const s = new Date(ts * 1000).toISOString(); return s.slice(5, 10).replace('-', '/') + ' ' + s.slice(11, sec ? 19 : 16); };

/* ---------- 計算 ---------- */
// 最新成交：在即時快照、期交所行情、分 K、盤後收盤之中取時間最新的一筆，休市時也不會退回較舊的日盤收盤
function lastPrice() {
  const f = S.eod.fut, e = f[f.length - 1] || {}, p = f[f.length - 2] || {}, list = [];
  if (e.date) list.push({ F: e.c, ref: p.c, t: isoDay(e.date) * 86400 + 49500, src: '盤後收盤' });
  const n = S.eod.night; // 夜盤整盤收盤價；日期是所屬交易日
  if (n && e.date && n.date > e.date) list.push({ F: n.c, ref: e.c, t: isoDay(e.date) * 86400 + 86400 + 17940, src: '夜盤收盤' });
  const b = K.bars[K.bars.length - 1];
  if (b && e.date) list.push({ F: b[4], ref: b[0] > isoDay(e.date) * 86400 + 49500 ? e.c : p.c, t: b[0] + 59, src: '分 K' });
  const lf = S.live && S.live.fut;
  if (lf && lf.last && S.live.at - (S.tick ? S.tick.at : 0) > 20000 && /^(日盤|夜盤)$/.test(S.live.session)) list.push({ F: lf.last, ref: lf.ref, t: Date.parse(S.live.ts.slice(0, 19) + 'Z') / 1000, src: S.live.source || '期交所行情' });
  const t = S.tick;
  if (t && t.last) list.push({ F: t.last, ref: t.ref, t: t.t + 60, src: t.source });
  return list.reduce((a, b) => b.t >= a.t ? b : a, { t: -1 });
}

function expiryMs(c) { return Date.parse(c.expiry + 'T13:30:00+08:00'); }

function model() {
  const c = S.eod.contracts.find(x => x.code === S.code);
  const lq = {};
  const liveOn = S.live && S.live.contract === S.code;
  if (liveOn) for (const q of S.live.quotes) lq[q[0] + q[1]] = q;
  const px = (l, e) => l ? (l[2] || (l[3] && l[4] ? (l[3] + l[4]) / 2 : 0) || e || l[6]) : e;
  const rows = c.strikes.map(s => {
    const lc = lq[s[0] + 'C'], lp = lq[s[0] + 'P'];
    return { k: s[0], coi: s[1], cdoi: s[2], cvol: lc ? lc[5] : s[3], cpx: px(lc, s[4]),
             poi: s[5], pdoi: s[6], pvol: lp ? lp[5] : s[7], ppx: px(lp, s[8]) };
  });
  const lf = S.live && S.live.fut, now = lastPrice(), F = now.F, ref = now.ref;
  // 集中區以資料日收盤價為準：Call 取收盤價以上、Put 取以下，各在 8% 內找未平倉最大的履約價。
  // 盤中不跟著現價重選，價格走過去時才看得出「已越過」
  const F0 = (S.eod.fut.find(f => f.date === S.eod.asof) || S.eod.fut[S.eod.fut.length - 1] || { c: F }).c;
  const near = rows.filter(r => Math.abs(r.k - F0) <= F0 * NEAR), pool = near.length ? near : rows;
  const above = pool.filter(r => r.k >= F0), below = pool.filter(r => r.k <= F0);
  const best = (list, key, alt) => list.length ? list.reduce((a, b) => b[key] > a[key] ? b : a) : alt;
  const callWall = best(above, 'coi', rows[rows.length - 1]), putWall = best(below, 'poi', rows[0]);
  const payout = k => {
    let cp = 0, pp = 0;
    for (const r of rows) { if (k > r.k) cp += r.coi * (k - r.k); else if (k < r.k) pp += r.poi * (r.k - k); }
    return { cp, pp, all: cp + pp };
  };
  let pain = rows[0].k, painV = Infinity;
  for (const r of rows) { if (!(r.coi || r.poi)) continue; const v = payout(r.k).all; if (v < painV) { painV = v; pain = r.k; } }
  const priced = rows.filter(r => r.cpx > 0 && r.ppx > 0);
  const atm = (priced.length ? priced : rows).reduce((a, b) => Math.abs(b.k - F) < Math.abs(a.k - F) ? b : a);
  const straddle = atm.cpx + atm.ppx;
  const sd = straddle / 0.8;
  const sum = key => rows.reduce((a, r) => a + r[key], 0);
  const days = (expiryMs(c) - Date.now()) / 864e5;
  return { c, rows, above, below, F0, now, F, ref, chg: F - ref, callWall, putWall, pain, painV, payout, atm, straddle, sd,
           pcr: sum('coi') ? sum('poi') / sum('coi') : null, sumC: sum('coi'), sumP: sum('poi'),
           sumCd: sum('cdoi'), sumPd: sum('pdoi'), days, liveOn, futName: lf ? lf.name : '台指期（盤後）' };
}

// n=25「近」：現價 ±0.6σ 全部履約價；n=45「中」：涵蓋部位集中區與 ±1σ，只留有份量的履約價；其餘「全」
function windowRows(m, n) {
  const all = m.rows.filter(r => r.coi || r.poi || r.cvol || r.pvol);
  if (n > 100) return all;
  const sd = m.sd || m.F * 0.03, f = n <= 25 ? 0.6 : 1;
  let lo = m.F - sd * f, hi = m.F + sd * f;
  if (n > 25) { lo = Math.min(lo, m.putWall.k, m.pain) - 1; hi = Math.max(hi, m.callWall.k, m.pain) + 1; }
  const span = all.filter(r => r.k >= lo && r.k <= hi);
  if (n <= 25 || n === 70) return span;
  const max = Math.max(1, ...span.map(r => Math.max(r.coi, r.poi)));
  const keep = new Set([m.atm.k, m.callWall.k, m.putWall.k, m.pain]);
  return span.filter(r => keep.has(r.k) || Math.max(r.coi, r.poi) >= max * 0.04);
}

const phi = x => { // 標準常態 CDF
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const d = 0.3989423 * Math.exp(-x * x / 2);
  const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
  return x > 0 ? 1 - p : p;
};

/* ---------- 圖表 ---------- */
function lineChart(el, o) {
  const W = el.clientWidth || 600, H = el.clientHeight || 300, m = { l: 54, r: 14, t: 18, b: 26 };
  const xs = o.series.flatMap(s => s.pts.map(p => p[0])), ys = o.series.flatMap(s => s.pts.map(p => p[1]));
  if (!xs.length) { el.innerHTML = '<p class="note">無資料</p>'; return; }
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (o.zero) { y0 = Math.min(y0, 0); y1 = Math.max(y1, 0); }
  if (y0 === y1) { y0 -= 1; y1 += 1; }
  if (x0 === x1) x1 += 1;
  const pad = (y1 - y0) * 0.08; y1 += pad; if (y0 !== 0 || o.zero) y0 -= pad;
  const X = v => m.l + (v - x0) / (x1 - x0) * (W - m.l - m.r), Y = v => H - m.b - (v - y0) / (y1 - y0) * (H - m.t - m.b);
  const yf = o.yfmt || (v => fmt(v)), xf = o.xfmt || (v => fmt(v));
  let h = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
  for (let i = 0; i <= 4; i++) {
    const v = y0 + (y1 - y0) * i / 4;
    h += `<line class="grid" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end">${yf(v)}</text>`;
  }
  const nt = W < 480 ? 3 : 6;
  for (let i = 0; i <= nt; i++) {
    const v = x0 + (x1 - x0) * i / nt;
    h += `<text x="${X(v)}" y="${H - 6}" text-anchor="middle">${xf(v)}</text>`;
  }
  if (o.zero) h += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--muted)" stroke-width="1"/>`;
  for (const s of o.series) {
    const d = s.pts.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1)).join('');
    if (s.fill) {
      const base = Y(o.zero ? 0 : y0);
      h += `<path d="${d}L${X(s.pts[s.pts.length - 1][0])} ${base}L${X(s.pts[0][0])} ${base}Z" fill="${s.color}" opacity=".13"/>`;
    }
    h += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.w || 2}" ${s.dash ? 'stroke-dasharray="5 4"' : ''} stroke-linejoin="round"/>`;
  }
  (o.vlines || []).forEach((v, i) => {
    if (v.x < x0 || v.x > x1) return;
    const x = X(v.x), anchor = x > W - 90 ? 'end' : x < 90 ? 'start' : 'middle';
    h += `<line x1="${x}" x2="${x}" y1="${m.t}" y2="${H - m.b}" stroke="${v.color}" stroke-dasharray="4 3"/>` +
         `<text x="${x}" y="${m.t - 5 + (i % 2) * 13}" text-anchor="${anchor}" style="fill:${v.color};font-weight:600">${v.label}</text>`;
  });
  if (o.legend) {
    let lx = m.l + 6;
    for (const s of o.series) { h += `<rect x="${lx}" y="${H - m.b - 16}" width="10" height="3" fill="${s.color}"/><text x="${lx + 14}" y="${H - m.b - 10}">${s.name}</text>`; lx += 26 + s.name.length * 12; }
  }
  el.innerHTML = h + '</svg>';
}

function barLine(el, dates, bars, line) {
  const W = el.clientWidth || 600, H = el.clientHeight || 300, m = { l: 58, r: line ? 52 : 14, t: 14, b: 26 }, n = dates.length;
  if (!n) { el.innerHTML = '<p class="note">無資料</p>'; return; }
  let b0 = Math.min(0, ...bars), b1 = Math.max(0, ...bars); const p = (b1 - b0) * 0.08 || 1; b0 -= b0 < 0 ? p : 0; b1 += b1 > 0 ? p : 0;
  const bw = (W - m.l - m.r) / n, Y = v => H - m.b - (v - b0) / (b1 - b0) * (H - m.t - m.b);
  let h = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
  for (let i = 0; i <= 4; i++) {
    const v = b0 + (b1 - b0) * i / 4;
    h += `<line class="grid" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end">${fmt(v)}</text>`;
  }
  bars.forEach((v, i) => {
    const y = Math.min(Y(v), Y(0)), hh = Math.abs(Y(v) - Y(0));
    h += `<rect x="${m.l + i * bw + bw * 0.15}" y="${y}" width="${bw * 0.7}" height="${Math.max(hh, 1)}" rx="2" fill="${v >= 0 ? 'var(--up)' : 'var(--down)'}"><title>${dates[i]}：${fmt(v)}</title></rect>`;
  });
  h += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--muted)"/>`;
  const step = Math.ceil(n / (W < 480 ? 4 : 8));
  dates.forEach((d, i) => { if (i % step === 0) h += `<text x="${m.l + i * bw + bw / 2}" y="${H - 6}" text-anchor="middle">${d.slice(5).replace('-', '/')}</text>`; });
  if (line) {
    const vals = line.filter(v => v != null); let l0 = Math.min(...vals), l1 = Math.max(...vals); const lp = (l1 - l0) * 0.1 || 1; l0 -= lp; l1 += lp;
    const LY = v => H - m.b - (v - l0) / (l1 - l0) * (H - m.t - m.b);
    let d = '', started = false;
    line.forEach((v, i) => { if (v == null) return; d += (started ? 'L' : 'M') + (m.l + i * bw + bw / 2).toFixed(1) + ' ' + LY(v).toFixed(1); started = true; });
    h += `<path d="${d}" fill="none" stroke="var(--blue)" stroke-width="2"/>`;
    for (let i = 0; i <= 4; i++) { const v = l0 + (l1 - l0) * i / 4; h += `<text x="${W - m.r + 6}" y="${LY(v) + 4}" style="fill:var(--blue)">${fmt(v)}</text>`; }
  }
  el.innerHTML = h + '</svg>';
}

const kpi = (l, v, s = '', c = '') => `<div class="kpi"><div class="l">${window.Guide ? Guide.h(l) : l}</div><div class="v ${c}">${v}</div><div class="s">${s}</div></div>`;

/* ---------- 各頁 ---------- */
function renderInsights(m) {
  $('#insights').innerHTML = insights(m).map(t => `<li>${t}</li>`).join('');
}

// 只陳述部位變化，不給多空判斷：這些指標對隔日方向的檢驗都沒有通過
function insights(m) {
  const list = [], add = t => list.push(t);
  if (m.days <= 0) add('此合約已結算，以下為結算前最後一筆未平倉結構。');
  const tc = m.rows.reduce((a, b) => b.cdoi > a.cdoi ? b : a), tp = m.rows.reduce((a, b) => b.pdoi > a.pdoi ? b : a);
  if (tc.cdoi > 0) add(`Call 增倉最多在 ${fmt(tc.k)}（+${fmt(tc.cdoi)} 口），${tc.k >= m.F ? '高於' : '低於'}現價 ${fmt(Math.abs(tc.k - m.F))} 點。`);
  if (tp.pdoi > 0) add(`Put 增倉最多在 ${fmt(tp.k)}（+${fmt(tp.pdoi)} 口），${tp.k >= m.F ? '高於' : '低於'}現價 ${fmt(Math.abs(tp.k - m.F))} 點。`);
  if (m.pcr != null) add(`P/C 未平倉比 ${fmt(m.pcr * 100, 1)}%（Put ${fmt(m.sumP)} 口、Call ${fmt(m.sumC)} 口）。`);
  const f = S.eod.inst_fut, a = f[f.length - 1], b = f[f.length - 2];
  if (a && b && a.foreign != null && b.foreign != null)
    add(`外資台指期淨${a.foreign >= 0 ? '多' : '空'}單 ${fmt(Math.abs(a.foreign))} 口，單日 ${sgn(a.foreign - b.foreign)} 口（${a.date.slice(5)}）。`);
  add(`價平 ${fmt(m.atm.k)} 跨式權利金 ${fmt(m.straddle, 1)} 點，市場隱含到結算約 ±${fmt(m.sd)} 點（${fmt(m.F - m.sd)} ～ ${fmt(m.F + m.sd)}）。`);
  return list;
}

/* ---------- 今日空間：觸及機率（係數由後端估計） ---------- */
const spaceOk = () => S.space && S.space.est ? S.space.est : null;
function touchP(price, F) { // 與 space.py 的 touch() 相同
  const e = spaceOk(); if (!e) return null;
  if (e.scale <= 0) return 0;
  return e.top * Math.exp(-Math.pow(Math.abs(price - F) / e.scale / e.lam, e.k));
}
function touchDist(p) { const e = spaceOk(); return !e || p >= e.top ? null : e.scale * e.lam * Math.pow(-Math.log(p / e.top), 1 / e.k); }
const pctP = p => p == null ? '—' : p < .01 ? '<1%' : p > .99 ? '>99%' : Math.round(p * 100) + '%';

function renderChips(m) {
  const rows = windowRows(m, S.range).reverse();
  const key = { oi: ['coi', 'poi'], doi: ['cdoi', 'pdoi'], vol: ['cvol', 'pvol'] }[S.mode];
  const max = Math.max(1, ...rows.map(r => Math.max(Math.abs(r[key[0]]), Math.abs(r[key[1]]))));
  const side = (r, k, dk, c) => {
    const v = r[k], w = (Math.abs(v) / max * 66).toFixed(1) + '%';
    let t = S.mode === 'doi' ? sgn(v) : fmt(v);
    if (S.mode === 'oi' && r[dk]) t += ` <span class="${cls(r[dk])}">${sgn(r[dk])}</span>`;
    return `<div class="side ${c}" style="--w:${w}"><div class="bar ${v < 0 ? 'neg' : ''}"></div>${v ? `<span class="n">${t}</span>` : ''}</div>`;
  };
  let h = '', lined = false;
  for (const r of rows) {
    if (!lined && r.k < m.F) { h += `<div class="pxline">現價 ${fmt(m.F)}</div>`; lined = true; }
    const c = [r.k === m.callWall.k ? 'wallc' : '', r.k === m.putWall.k ? 'wallp' : '', r.k === m.pain ? 'pain' : '', r.k === m.atm.k ? 'atm' : ''].join(' ');
    h += `<div class="bf ${c}">${side(r, key[1], 'pdoi', 'p')}<div class="k">${fmt(r.k)}</div>${side(r, key[0], 'cdoi', 'c')}</div>`;
  }
  $('#butterfly').innerHTML = h;
  $('#chipsAsof').textContent = `OI：${S.eod.asof} 盤後 · 增減較 ${S.eod.prev || '—'}` + (S.mode === 'vol' ? (m.liveOn ? ' · 量為即時' : ' · 量為盤後') : '');
  $('#tAsof').textContent = m.liveOn ? `成交價/量 即時（${S.live.session}）` : '成交價為盤後結算價';
  const td = (v, c = '') => `<td class="${c}">${v}</td>`;
  $('#ttable').innerHTML = `<thead><tr><th>增減</th><th>未平倉</th><th>量</th><th>Call 價</th><th class="k">履約價</th><th>Put 價</th><th>量</th><th>未平倉</th><th>增減</th></tr></thead><tbody>` +
    windowRows(m, S.range).map(r => {
      const ci = r.k < m.F ? 'itm' : '', pi = r.k > m.F ? 'itm' : '';
      return `<tr class="${r.k === m.atm.k ? 'atm' : ''}">${td(sgn(r.cdoi), ci + ' ' + cls(r.cdoi))}${td(fmt(r.coi), ci)}${td(fmt(r.cvol), ci)}${td(fmt(r.cpx, 1), ci)}` +
        `<td class="k">${fmt(r.k)}</td>${td(fmt(r.ppx, 1), pi)}${td(fmt(r.pvol), pi)}${td(fmt(r.poi), pi)}${td(sgn(r.pdoi), pi + ' ' + cls(r.pdoi))}</tr>`;
    }).join('') + '</tbody>';
}

const yi = v => fmt(v * MULT / 1e8, 1) + ' 億'; // 點×口 → 新台幣億元
function renderSettle(m) {
  const rows = windowRows(m, 70), pts = rows.map(r => [r.k, m.payout(r.k)]);
  lineChart($('#painChart'), {
    legend: true, yfmt: v => fmt(v * MULT / 1e8, 0) + '億',
    series: [
      { name: 'Call 買方獲利', color: 'var(--call)', pts: pts.map(p => [p[0], p[1].cp]), w: 1.5 },
      { name: 'Put 買方獲利', color: 'var(--put)', pts: pts.map(p => [p[0], p[1].pp]), w: 1.5 },
      { name: '合計', color: 'var(--accent)', pts: pts.map(p => [p[0], p[1].all]), fill: true, w: 2.5 }],
    vlines: [{ x: m.pain, label: '最大痛點 ' + fmt(m.pain), color: 'var(--accent)' }, { x: m.F, label: '現價 ' + fmt(m.F), color: 'var(--text)' }],
  });
  const now = m.payout(m.F);
  $('#settleKpis').innerHTML = kpi('最大痛點', fmt(m.pain), '賣方賠付最少', 'acc') + kpi('痛點處買方總獲利', yi(m.painV)) +
    kpi('以現價結算買方總獲利', yi(now.all), `比痛點多 ${yi(now.all - m.painV)}`);
  const sl = $('#settleSlider'), ks = rows.map(r => r.k);
  const step = ks.length > 1 ? Math.min(...ks.slice(1).map((k, i) => k - ks[i])) : 50;
  if (sl.dataset.code !== S.code) { sl.min = ks[0]; sl.max = ks[ks.length - 1]; sl.step = step; sl.value = Math.round(m.F / step) * step; sl.dataset.code = S.code; }
  const v = +sl.value, p = m.payout(v);
  $('#settleOut').innerHTML = kpi('假設結算價', fmt(v), `距現價 ${sgn(v - m.F)} 點`) + kpi('Call 賣方賠付', yi(p.cp), '', 'cc') +
    kpi('Put 賣方賠付', yi(p.pp), '', 'cp') + kpi('賣方合計賠付', yi(p.all), `比痛點多 ${yi(p.all - m.painV)}`, 'acc');
}

function renderRent(m) {
  const puts = m.rows.filter(r => r.ppx > 0 && r.k <= m.F).reverse(), calls = m.rows.filter(r => r.cpx > 0 && r.k >= m.F);
  const sp = $('#rPut'), sc = $('#rCall');
  if (!puts.length || !calls.length) { $('#rentKpis').innerHTML = '<p class="note">此合約目前沒有可用的權利金報價。</p>'; $('#rentChart').innerHTML = ''; return; }
  const near = (list, k) => list.reduce((a, b) => Math.abs(b.k - k) < Math.abs(a.k - k) ? b : a).k;
  const setWalls = () => {
    sp.value = near(puts, m.putWall.k < m.F ? m.putWall.k : m.F - m.sd);
    sc.value = near(calls, m.callWall.k > m.F ? m.callWall.k : m.F + m.sd);
  };
  if (S.rentCode !== S.code) {
    sp.innerHTML = puts.map(r => `<option value="${r.k}">${fmt(r.k)}</option>`).join('');
    sc.innerHTML = calls.map(r => `<option value="${r.k}">${fmt(r.k)}</option>`).join('');
    setWalls(); S.rentCode = S.code;
  }
  $('#rAuto').onclick = () => { setWalls(); render(); };
  const byK = Object.fromEntries(m.rows.map(r => [r.k, r]));
  const Kp = +sp.value, Kc = +sc.value, wing = +$('#rWing').value, lots = Math.max(1, +$('#rLots').value || 1);
  let prem = byK[Kp].ppx + byK[Kc].cpx, Kpw = null, Kcw = null, note = '';
  const opt = (k, cp) => `<option value="${k}">${fmt(k)}（${fmt(byK[k][cp], 1)}）</option>`;
  [...sp.options].forEach(o => o.textContent = `${fmt(+o.value)}（${fmt(byK[+o.value].ppx, 1)} 點）`);
  [...sc.options].forEach(o => o.textContent = `${fmt(+o.value)}（${fmt(byK[+o.value].cpx, 1)} 點）`);
  void opt;
  if (wing) {
    const pw = m.rows.filter(r => r.ppx > 0 && r.k < Kp), cw = m.rows.filter(r => r.cpx > 0 && r.k > Kc);
    if (pw.length && cw.length) {
      Kpw = near(pw, Kp - wing); Kcw = near(cw, Kc + wing);
      prem -= byK[Kpw].ppx + byK[Kcw].cpx;
      note = `保護翼：買進 Put ${fmt(Kpw)}（${fmt(byK[Kpw].ppx, 1)} 點）、買進 Call ${fmt(Kcw)}（${fmt(byK[Kcw].cpx, 1)} 點）。`;
    } else note = '外側沒有可用報價，改以無保護計算。';
  }
  const pnl = s => prem - Math.max(s - Kc, 0) - Math.max(Kp - s, 0) + (Kcw ? Math.max(s - Kcw, 0) : 0) + (Kpw ? Math.max(Kpw - s, 0) : 0);
  const beL = Kp - prem, beH = Kc + prem;
  const prob = m.sd > 0 ? phi((beH - m.F) / m.sd) - phi((beL - m.F) / m.sd) : null;
  const maxLoss = Kpw ? Math.max(Kp - Kpw, Kcw - Kc) - prem : null;
  const money = v => 'NT$ ' + fmt(v * MULT * lots);
  const margin = Math.min(m.F - beL, beH - m.F);
  $('#rentKpis').innerHTML =
    kpi('淨收權利金', fmt(prem, 1) + ' 點', money(prem), prem > 0 ? 'acc' : 'down') +
    kpi('最大風險', maxLoss == null ? '無上限' : fmt(maxLoss, 1) + ' 點', maxLoss == null ? '建議加保護翼' : money(maxLoss) + ` · 報酬/風險 ${fmt(prem / maxLoss * 100, 0)}%`, 'down') +
    kpi('損益兩平區間', `${fmt(beL)} ～ ${fmt(beH)}`, `寬度 ${fmt(beH - beL)} 點`) +
    kpi('安全邊際', fmt(margin) + ' 點', `距現價 ${fmt(margin / m.F * 100, 2)}% · ${m.sd ? fmt(margin / m.sd, 2) + 'σ' : ''}`, margin > 0 ? '' : 'down') +
    kpi('結算落在獲利區機率', prob == null ? '—' : fmt(prob * 100, 0) + '%', '以隱含波動常態估算');
  const span = Math.max(m.sd * 1.5, wing * 1.3, 300), lo = Math.min(Kpw || Kp, m.F) - span, hi = Math.max(Kcw || Kc, m.F) + span;
  const xs = [lo, Kpw, Kp, Kc, Kcw, hi].filter(v => v != null).sort((a, b) => a - b);
  lineChart($('#rentChart'), {
    zero: true, yfmt: v => fmt(v * MULT * lots / 1000, 0) + 'K',
    series: [{ name: '到期損益', color: 'var(--accent)', pts: xs.map(x => [x, pnl(x)]), fill: true, w: 2.5 }],
    vlines: [{ x: m.F, label: '現價 ' + fmt(m.F), color: 'var(--text)' }, { x: beL, label: '損平 ' + fmt(beL), color: 'var(--put)' }, { x: beH, label: '損平 ' + fmt(beH), color: 'var(--call)' }],
  });
  $('#rentNote').textContent = `${note} 權利金採${m.liveOn ? '即時成交價（無成交則用買賣中價）' : '盤後結算價'}，未計手續費、交易稅與保證金；縱軸單位為千元。機率為理論估算，非獲利保證。`;
}

function renderInst() {
  if (window.Guide) Guide.whale();
  const fmap = Object.fromEntries(S.eod.fut.map(f => [f.date, f.c]));
  const f = S.eod.inst_fut.filter(d => d.foreign != null).slice(-30);
  barLine($('#instFutChart'), f.map(d => d.date), f.map(d => d.foreign), f.map(d => fmap[d.date] ?? null));
  const o = S.eod.inst_opt, a = o[o.length - 1], b = o[o.length - 2] || {};
  const table = who => {
    const x = a && a[who], y = b[who] || {};
    if (!x) return '<p class="note">無資料</p>';
    const row = (name, k, c) => `<tr><td class="${c}">${name}</td><td>${fmt(x[k] / 1000, 0)}</td><td class="${cls(x[k] - y[k])}">${y[k] == null ? '—' : sgn((x[k] - y[k]) / 1000, 0)}</td><td>${fmt(x[k + '_v'])}</td></tr>`;
    const net = v => (v.bc + v.sp - v.sc - v.bp) / 1000, n = net(x), dn = y.bc == null ? null : n - net(y);
    return `<table class="itable"><thead><tr><th>${a.date}</th><th>金額</th><th>日增減</th><th>口數</th></tr></thead><tbody>` +
      row('買進 Call（看漲）', 'bc', 'up') + row('賣出 Put（看不跌）', 'sp', 'up') + row('賣出 Call（看不漲）', 'sc', 'down') + row('買進 Put（看跌）', 'bp', 'down') +
      `<tr><td>偏多淨額</td><td class="${cls(n)}">${sgn(n, 0)}</td><td class="${cls(dn)}">${dn == null ? '—' : sgn(dn, 0)}</td><td></td></tr></tbody></table>`;
  };
  $('#instForeign').innerHTML = table('foreign'); $('#instDealer').innerHTML = table('dealer');
  const pc = S.eod.pc_trend.filter(d => d.ratio != null);
  lineChart($('#pcChart'), {
    yfmt: v => fmt(v, 0) + '%', xfmt: v => { const d = pc[Math.round(v)]; return d && Math.abs(v - Math.round(v)) < 0.01 ? d.date.slice(5).replace('-', '/') : ''; },
    series: [{ name: 'P/C', color: 'var(--blue)', pts: pc.map((d, i) => [i, d.ratio * 100]), fill: true }],
  });
}

/* ---------- TradingView 走勢圖：把籌碼位置投影到 K 線上 ---------- */
const K = { chart: null, candle: null, vol: null, prof: null, lines: [], bars: [], tf: 5, fillAt: 0, sig: '', m: null, lv: [], src: '', clock: null,
            layers: { wall: true, pain: true, sd: true, prof: true, prob: true, fit: true } };
const narrow = () => innerWidth < 700; // 手機寬度：標籤用短名稱、右側留白縮小
const cssv = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${n >> 8 & 255},${n & 255},${a})`; };

// 所選合約的籌碼價位：Call/Put 未平倉前三大、最大痛點、±1σ
function levels(m) {
  const top = (list, key) => list.filter(r => r[key] > 0).sort((a, b) => b[key] - a[key]).slice(0, 3);
  const L = [];
  top(m.above, 'coi').forEach((r, i) => L.push({ g: 'wall', c: '--call', price: r.k, title: i ? `Call #${i + 1}` : 'Call 集中區', main: !i, oi: r.coi, doi: r.cdoi, desc: '價外 Call 部位最多' }));
  top(m.below, 'poi').forEach((r, i) => L.push({ g: 'wall', c: '--put', price: r.k, title: i ? `Put #${i + 1}` : 'Put 集中區', main: !i, oi: r.poi, doi: r.pdoi, desc: '價外 Put 部位最多' }));
  L.push({ g: 'pain', c: '--accent', price: m.pain, title: '最大痛點', main: true, desc: '賣方賠付最少的結算價' });
  if (m.sd > 0) {
    L.push({ g: 'sd', c: '--blue', price: Math.round(m.F + m.sd), title: '+1σ', main: true, desc: '預期波動上緣' });
    L.push({ g: 'sd', c: '--blue', price: Math.round(m.F - m.sd), title: '−1σ', main: true, desc: '預期波動下緣' });
  }
  return L;
}

// 同一價位有多個標記時合併成一條線，樣式以主要價位（集中區、痛點）為準
function mergeLevels(list, sep) {
  const by = new Map();
  for (const l of list) {
    const a = by.get(l.price);
    if (!a) by.set(l.price, { ...l });
    else if (l.main && !a.main) by.set(l.price, { ...l, title: l.title + sep + a.title });
    else a.title += sep + l.title;
  }
  return [...by.values()];
}

// 右側未平倉橫條：每個履約價上方畫 Call、下方畫 Put，長度為口數
class OIProfile {
  constructor() { this.rows = []; this.on = true; this.F = 0; }
  attached(p) { this.series = p.series; this.req = p.requestUpdate; }
  detached() { this.series = null; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{ zOrder: () => 'bottom', renderer: () => ({ draw: t => t.useMediaCoordinateSpace(s => self.draw(s.context, s.mediaSize)) }) }];
  }
  draw(ctx, size) {
    if (!this.on || !this.series || this.rows.length < 2) return;
    const Y = p => this.series.priceToCoordinate(p);
    const ks = this.rows.map(r => r.k);
    let dk = Infinity; for (let i = 1; i < ks.length; i++) if (ks[i] - ks[i - 1] > 0) dk = Math.min(dk, ks[i] - ks[i - 1]);
    const y0 = Y(this.F), y1 = Y(this.F + dk); if (y0 == null || y1 == null) return;
    // 履約價太密時合併成較大的價格帶，確保每條至少約 9px 高
    const px = Math.abs(y1 - y0) || 1, mult = [1, 2, 4, 10, 20, 40, 100].find(n => n * px >= 9) || 100, bin = dk * mult;
    const acc = new Map();
    for (const r of this.rows) {
      const k = Math.round(r.k / bin) * bin, a = acc.get(k) || { k, coi: 0, poi: 0 };
      a.coi += r.coi; a.poi += r.poi; acc.set(k, a);
    }
    const h = Math.max(2, Math.min(9, px * mult * 0.42));
    const vis = [...acc.values()].filter(r => { const y = Y(r.k); return y != null && y > -10 && y < size.height + 10; });
    const max = Math.max(1, ...vis.map(r => Math.max(r.coi, r.poi)));
    const nw = narrow(), W = Math.min(size.width * (nw ? .18 : .2), 240), lab = .45, call = cssv('--call'), put = cssv('--put'); // 窄螢幕橫條縮短、只標最大的幾檔
    ctx.font = '10px -apple-system, "PingFang TC", sans-serif'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    for (const r of vis) {
      const y = Y(r.k), wc = r.coi / max * W, wp = r.poi / max * W, R = size.width - probW();
      ctx.fillStyle = rgba(call, .38); ctx.fillRect(R - wc, y - h, wc, h);
      ctx.fillStyle = rgba(put, .38); ctx.fillRect(R - wp, y, wp, h);
      if (h >= 4) {
        if (r.coi >= max * lab) { ctx.fillStyle = call; ctx.fillText(fmt(r.coi), R - wc - 4, y - h / 2); }
        if (r.poi >= max * lab) { ctx.fillStyle = put; ctx.fillText(fmt(r.poi), R - wp - 4, y + h / 2); }
      }
    }
  }
}

// 圖表右緣的觸及機率色帶：顏色越深越可能碰到；70／50／30／10% 的位置畫虛線
const PLV = [.7, .5, .3, .1];
const probW = () => K.layers.prob && spaceOk() ? (narrow() ? 34 : 44) : 0;
class ProbBand {
  constructor() { this.F = 0; }
  attached(p) { this.series = p.series; this.req = p.requestUpdate; }
  detached() { this.series = null; }
  updateAllViews() {}
  paneViews() {
    const self = this;
    return [{ zOrder: () => 'bottom', renderer: () => ({ draw: t => t.useMediaCoordinateSpace(s => self.draw(s.context, s.mediaSize)) }) }];
  }
  draw(ctx, size) {
    const w = probW(); if (!w || !this.series || !this.F) return;
    const x0 = size.width - w, brand = cssv('--brand'), step = 3, bars = K.candle.data(), last = bars[bars.length - 1];
    for (let y = 0; y < size.height; y += step) {
      const p = this.series.coordinateToPrice(y + step / 2); if (p == null) continue;
      ctx.fillStyle = rgba(brand, .03 + .6 * touchP(p, this.F)); ctx.fillRect(x0, y, w, step);
    }
    const xl = last ? K.chart.timeScale().timeToCoordinate(last.time) : null, from = Math.max(0, Math.min(xl == null ? 0 : xl + 6, x0 - 40));
    ctx.font = '600 11px -apple-system, "PingFang TC", sans-serif'; ctx.textBaseline = 'middle'; ctx.lineWidth = 1;
    for (const side of [1, -1]) {
      let prev = null;
      for (const q of PLV) {
        const d = touchDist(q), y = d == null ? null : this.series.priceToCoordinate(this.F + side * d);
        if (y == null || y < 0 || y > size.height || (prev != null && Math.abs(y - prev) < 14)) continue;
        prev = y;
        ctx.strokeStyle = rgba(brand, .5); ctx.setLineDash([2, 4]);
        ctx.beginPath(); ctx.moveTo(from, Math.round(y) + .5); ctx.lineTo(size.width, Math.round(y) + .5); ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = cssv('--text'); ctx.textAlign = 'center'; ctx.fillText(q * 100 + '%', x0 + w / 2, y - 7);
      }
    }
  }
}

// 目前這根 K 棒還有幾秒收盤；now 為台灣牆上秒數（與 K 棒時間同制），非交易時段回傳 null
function barLeft(now, tf) {
  const day = Math.floor(now / 86400), sec = now - day * 86400, wd = (day + 4) % 7; // 0＝週日
  const isDay = sec >= 31500 && sec < 49500 && wd >= 1 && wd <= 5; // 08:45～13:45
  const night = sec >= 54000 ? wd >= 1 && wd <= 5 : sec < 18000 && wd >= 2; // 15:00～隔日 05:00
  if (!isDay && !night) return null;
  if (tf === 'D') return isDay ? 49500 - sec : null; // 日 K 只含日盤
  const len = tf * 60, base = isDay ? 31500 : 0; // 與 aggregate() 相同：日盤從 08:45 起算
  return Math.min(base + (Math.floor((sec - base) / len) + 1) * len, isDay ? 49500 : 86400) - sec;
}
function fmtLeft(s) {
  s = Math.max(0, Math.ceil(s));
  const h = Math.floor(s / 3600), p = n => String(n).padStart(2, '0'), ms = p(Math.floor(s / 60) % 60) + ':' + p(s % 60);
  return h ? h + ':' + ms : ms;
}

// 縱軸現價標籤下方的收盤倒數；由圖表元件繪製，縮放、拖曳時自動跟著現價
class BarCountdown {
  constructor() {
    this.text = ''; this.price = null; this.color = '#888';
    this.views = [{ coordinate: () => this.series.priceToCoordinate(this.price) + 17, text: () => this.text,
                    textColor: () => '#fff', backColor: () => this.color, visible: () => this.shown() }];
  }
  attached(p) { this.series = p.series; this.req = p.requestUpdate; }
  detached() { this.series = this.req = null; }
  updateAllViews() {}
  priceAxisViews() { return this.shown() ? this.views : []; }
  shown() { return !!this.text && !!this.series && this.price != null && this.series.priceToCoordinate(this.price) != null; }
  tick() {
    if (!this.series) return;
    const t = S.tick, now = t ? (Date.now() + K.clock) / 1000 : 0, b = K.candle.data().slice(-1)[0];
    const left = b && t && now - t.t < 180 ? barLeft(now, K.tf) : null; // 3 分鐘沒有成交（例如國定假日）就不倒數
    const text = left == null ? '' : fmtLeft(left);
    if (b) { this.price = b.close; this.color = cssv(b.close >= b.open ? '--up' : '--down'); }
    if (text !== this.text) { this.text = text; this.req(); }
  }
}

function themeChart() {
  if (!K.chart) return;
  const up = cssv('--up'), dn = cssv('--down');
  K.chart.applyOptions({
    layout: { background: { color: 'transparent' }, textColor: cssv('--muted'), attributionLogo: false, fontSize: narrow() ? 11 : 12,
              fontFamily: '-apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", sans-serif' },
    grid: { vertLines: { color: rgba(cssv('--line'), .45) }, horzLines: { color: rgba(cssv('--line'), .45) } },
    // 十字線比照 TradingView：灰色虛線，座標軸上的標籤用品牌藍底
    crosshair: { vertLine: { color: rgba(cssv('--muted'), .7), width: 1, style: 3, labelBackgroundColor: cssv('--brand') },
                 horzLine: { color: rgba(cssv('--muted'), .7), width: 1, style: 3, labelBackgroundColor: cssv('--brand') } },
    rightPriceScale: { borderColor: cssv('--line') }, timeScale: { borderColor: cssv('--line') },
  });
  K.candle.applyOptions({ upColor: up, borderUpColor: up, wickUpColor: up, downColor: dn, borderDownColor: dn, wickDownColor: dn });
  K.sig = ''; if (window.WS) WS.theme();
}

function initChart() {
  const LC = window.LightweightCharts, el = $('#tvchart');
  if (!LC) { el.innerHTML = '<p class="note">圖表元件載入失敗，請重新整理頁面。</p>'; return false; }
  K.chart = LC.createChart(el, {
    autoSize: true, crosshair: { mode: LC.CrosshairMode.Normal },
    handleScroll: { vertTouchDrag: false }, // 手指上下滑交給頁面捲動，左右滑才平移圖表
    localization: { locale: 'zh-TW', priceFormatter: p => fmt(p) },
    timeScale: { timeVisible: true, secondsVisible: false, rightOffset: narrow() ? 5 : 14 },
    rightPriceScale: { scaleMargins: { top: .1, bottom: .22 } },
  });
  K.candle = K.chart.addSeries(LC.CandlestickSeries, {
    priceFormat: { type: 'price', precision: 0, minMove: 1 },
    autoscaleInfoProvider: orig => { // 讓主要籌碼價位（距現價 8% 內）一起進入畫面
      const r = orig();
      if (!r || !r.priceRange || !K.layers.fit || !K.m) return r;
      for (const l of K.lv) if (l.main && K.layers[l.g] && Math.abs(l.price - K.m.F) <= K.m.F * .08) {
        r.priceRange.minValue = Math.min(r.priceRange.minValue, l.price); r.priceRange.maxValue = Math.max(r.priceRange.maxValue, l.price);
      }
      const d = K.layers.prob ? touchDist(.1) : null;
      if (d) { r.priceRange.minValue = Math.min(r.priceRange.minValue, K.m.F - d); r.priceRange.maxValue = Math.max(r.priceRange.maxValue, K.m.F + d); }
      return r;
    },
  });
  K.vol = K.chart.addSeries(LC.HistogramSeries, { priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
  K.chart.priceScale('vol').applyOptions({ scaleMargins: { top: .84, bottom: 0 } });
  K.prof = new OIProfile(); K.candle.attachPrimitive(K.prof);
  K.prob = new ProbBand(); K.candle.attachPrimitive(K.prob);
  K.count = new BarCountdown(); K.candle.attachPrimitive(K.count);
  K.chart.subscribeCrosshairMove(p => {
    const b = p && p.seriesData && p.seriesData.get(K.candle);
    $('#kOhlc').innerHTML = b ? `<span>開 ${fmt(b.open)}</span><span>高 ${fmt(b.high)}</span><span>低 ${fmt(b.low)}</span><span class="${cls(b.close - b.open)}">收 ${fmt(b.close)}</span>` : '';
  });
  themeChart();
  if (window.WS) WS.onInit();
  return true;
}

function aggregate(bars, tf) {
  const out = []; let cur = null;
  for (const b of bars) {
    const day = Math.floor(b[0] / 86400) * 86400; let hm = (b[0] - day) / 60;
    if (hm === 300 || hm === 825) hm--; // 05:00、13:45 的收盤集合競價屬於前一根
    const base = hm >= 525 && hm < 825 ? 525 : 0; // 日盤從 08:45 起算
    const t = day + (base + Math.floor((hm - base) / tf) * tf) * 60;
    if (cur && cur.time === t) { cur.high = Math.max(cur.high, b[2]); cur.low = Math.min(cur.low, b[3]); cur.close = b[4]; cur.v += b[5]; }
    else { cur = { time: t, open: b[1], high: b[2], low: b[3], close: b[4], v: b[5] }; out.push(cur); }
  }
  return out;
}

function chartBars(tail) {
  if (K.tf === 'D') { // 日 K 只含日盤
    const out = S.eod.fut.map(f => ({ time: Date.parse(f.date + 'T00:00:00Z') / 1000, open: f.o, high: f.h, low: f.l, close: f.c, v: f.v }));
    const t = S.tick, last = out[out.length - 1];
    if (t && last) {
      const day = Math.floor(t.t / 86400) * 86400, hm = (t.t - day) / 60;
      if (day > last.time && hm >= 525 && hm < 840 && !isOff(day / 86400)) out.push({ time: day, open: t.open, high: t.high, low: t.low, close: t.last, v: t.vol });
    }
    return tail ? out.slice(-1) : out;
  }
  return aggregate(tail ? K.bars.slice(-300) : K.bars, K.tf);
}
const volBar = b => ({ time: b.time, value: b.v, color: rgba(cssv(b.close >= b.open ? '--up' : '--down'), .5) });

function setChartData(reset) {
  if (!K.chart || !S.eod) return;
  const data = chartBars(false); if (!data.length) return;
  K.chart.applyOptions({ timeScale: { timeVisible: K.tf !== 'D' } });
  K.candle.setData(data); K.vol.setData(data.map(volBar));
  if (window.WS) WS.onData(data);
  if (reset) {
    const view = () => {
      const n = K.candle.data().length, show = narrow() ? 70 : K.tf === 'D' ? 45 : K.tf === 60 ? 110 : 160;
      K.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - show), to: n + (narrow() ? 8 : show * .13) });
      K.chart.priceScale('right').applyOptions({ autoScale: true });
    };
    view();
    if (!K.ready) { K.ready = true; setTimeout(view, 150); } // 首次載入時圖表可能還沒取得寬度，版面就緒後再套一次
  }
}

function applyTick() {
  const t = S.tick; if (!t || !K.chart) return;
  if (K.tf !== 'D') {
    if (!K.bars.length) return;
    const mt = Math.floor(t.t / 60) * 60, last = K.bars[K.bars.length - 1];
    if (mt === last[0]) { last[2] = Math.max(last[2], t.last); last[3] = Math.min(last[3], t.last); last[4] = t.last; last[5] += t.dv || 0; }
    else if (mt > last[0] && t.fresh) {
      // 與上一根之間有漏掉的分鐘（分頁在背景、斷線、切到別的分頁）：立刻向後端回補，不等 30 秒輪詢
      if (mt - last[0] > 60 && Date.now() - K.fillAt > 20000) { K.fillAt = Date.now(); loadKline(); }
      K.bars.push([mt, t.last, t.last, t.last, t.last, t.dv || 0]);
    }
    else return;
    t.dv = 0;
  }
  const b = chartBars(true).pop(); if (!b) return;
  try { K.candle.update(b); K.vol.update(volBar(b)); if (window.WS) WS.onBar(b); } catch (e) { setChartData(false); }
}

let klineBusy = false;
async function loadKline() {
  if (klineBusy || document.hidden || S.tab !== 'chart' || !S.eod) return;
  klineBusy = true;
  try {
    const j = await (await fetch('/api/kline')).json();
    if (j.error) throw new Error(j.error);
    const first = !K.bars.length; K.bars = window.WS ? WS.mergeBars(j.bars) : j.bars; K.src = j.source;
    if (K.tf !== 'D' || first) setChartData(first);
    applyTick();
  } catch (e) { if (!K.bars.length) $('#kAsof').textContent = 'K 線載入失敗：' + e.message; }
  finally { klineBusy = false; }
}

let tickBusy = false;
async function pollTick() {
  if (tickBusy || document.hidden || !S.eod) return;
  tickBusy = true;
  try {
    const j = await (await fetch('/api/tick')).json();
    if (j.error) throw new Error(j.error);
    const p = S.tick;
    j.at = Date.now(); j.fresh = j.now - j.t < 180; // 3 分鐘內有成交才算盤中
    j.dv = p && p.id === j.id && j.vol >= p.vol ? (p.dv || 0) + j.vol - p.vol : 0;
    // 倒數以伺服器時間為準，不受裝置時鐘誤差影響；now 只到整秒，取觀察到的最大差值最接近實際
    const off = j.now * 1000 - j.at; K.clock = K.clock == null || Math.abs(off - K.clock) > 5000 ? off : Math.max(K.clock, off);
    S.tick = j; liveText();
    if (S.tab === 'chart') { applyTick(); render(); }
  } catch (e) { /* 下一輪再試 */ } finally { tickBusy = false; }
}

// 圖上最後一根 K 比最新成交舊很多（來源還沒補齊夜盤）：標出最新成交價並說明缺口，不讓舊收盤看起來像現價
function staleLine(m) {
  const b = K.bars[K.bars.length - 1], gap = b && m.now.t - b[0] > 900, note = $('#wsStale');
  if (gap !== K.stale) {
    K.stale = gap; K.candle.applyOptions({ lastValueVisible: !gap, priceLineVisible: !gap });
  }
  if (K.staleObj && (!gap || K.staleObj.options().price !== m.F)) { K.candle.removePriceLine(K.staleObj); K.staleObj = null; }
  if (gap && !K.staleObj) K.staleObj = K.candle.createPriceLine({ price: m.F, color: cssv('--text'), lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: '最新成交' });
  note.hidden = !gap;
  if (gap) note.textContent = `圖上的 K 棒只到 ${wallText(b[0] % 86400 === 49500 ? b[0] : b[0] + 60)}，之後的分 K 來源尚未提供；最新成交 ${fmt(m.F)}（${wallText(m.now.t - 60)}）`;
}

// 頁首狀態：以市場是否開盤與成交時間為準；選擇權即時報價中斷時另外註明
function liveText() {
  const t = S.tick, k = t && t.mkt; if (!k) return;
  const on = k.open && t.fresh;
  $('#liveBox').className = 'live' + (on ? ' ok' : '');
  $('#liveText').textContent = (on ? `交易中 · ${t.time.slice(11)}` : `${k.holiday ? '今日休市' : k.open ? '等待成交' : '已收盤'}${k.open ? '' : `，${wallText(k.next)} 開盤`}`) +
    (S.liveErr && on ? '（選擇權為盤後值）' : '');
}

let spaceBusy = false;
async function loadSpace() {
  if (spaceBusy || document.hidden || S.tab !== 'chart' || !S.eod) return;
  spaceBusy = true;
  try {
    const j = await (await fetch('/api/space')).json();
    if (j.error) throw new Error(j.error);
    const first = !S.space; S.space = j; S.spaceAt = Date.now(); S.spaceErr = '';
    if (first && K.chart) K.chart.priceScale('right').applyOptions({ autoScale: true });
  } catch (e) { S.spaceErr = e.message; if (S.space && Date.now() - S.spaceAt > 180000) S.space = null; } // 太久沒更新就不再顯示舊機率
  finally { spaceBusy = false; }
  render();
}

// 加權指數；只有和台指期成交時間相差 2 分鐘內才列期現貨價差，避免拿夜盤期貨去比現貨收盤
function indexText() {
  const x = S.live && S.live.spot, t = S.tick; if (!x || !x.last) return '';
  const d = x.last - x.ref, near = t && x.t && Math.abs(t.t - x.t) <= 120;
  return `<span class="idx">加權 ${fmt(x.last)} <span class="${cls(d)}">${sgn(d)}</span>${x.t && !near ? `（${wallText(x.t)}）` : ''}${near ? ` · 期現貨價差 ${sgn(t.last - x.last)}` : ''}</span>`;
}

function renderChart(m) {
  if (!K.chart && !initChart()) return;
  K.m = m; K.lv = levels(m);
  const on = K.lv.filter(l => K.layers[l.g] && (l.main || K.layers.sub));
  const nw = narrow(), short = t => !nw ? t : t.replace(/Call 集中區/g, 'C 集中').replace(/Put 集中區/g, 'P 集中').replace(/最大痛點/g, '痛點').replace(/Call #/g, 'C').replace(/Put #/g, 'P');
  const sig = S.code + '|' + nw + '|' + on.map(l => l.title + l.price).join(',');
  if (sig !== K.sig) { // 價位有變才重畫橫線
    K.sig = sig;
    K.lines.forEach(l => K.candle.removePriceLine(l)); K.lines = [];
    for (const l of mergeLevels(on, '／')) K.lines.push(K.candle.createPriceLine({
      price: l.price, color: cssv(l.c), lineWidth: l.main && l.g !== 'sd' ? 2 : 1,
      lineStyle: l.g === 'sd' ? 1 : l.g === 'pain' ? 2 : l.main ? 0 : 3, axisLabelVisible: false, // 標籤由 workspace.js 統一挑選
      title: short(l.title) }));
  }
  staleLine(m);
  K.prob.F = m.F; if (K.prob.req) K.prob.req();
  K.prof.rows = m.rows.filter(r => r.coi || r.poi); K.prof.F = m.F; K.prof.on = K.layers.prof;
  if (K.prof.req) K.prof.req();
  if (!K.bars.length && K.tf !== 'D') loadKline();

  const t = S.tick, pct = m.ref ? m.chg / m.ref * 100 : 0;
  $('#kQuote').innerHTML = `<span>${t ? '台指期近月' : m.futName}</span><b class="${cls(m.chg)}">${fmt(m.F)}</b>` +
    `<span class="chg ${cls(m.chg)}">${sgn(m.chg)}（${sgn(pct, 2)}%）</span>` +
    (t ? `<span class="at">${t.source} · ${t.time.slice(11)}${t.fresh ? '' : '（最後成交）'}</span>` : '') + indexText();
  $('#kAsof').textContent = `${S.code}｜${m.c.label} · OI ${S.eod.asof} 盤後`;
  $('#kLegend').innerHTML = `<span><i style="background:var(--call)"></i>Call 未平倉</span><span><i style="background:var(--put)"></i>Put 未平倉</span>` +
    `<span><i style="background:var(--accent)"></i>最大痛點</span><span><i style="background:var(--blue)"></i>預期波動 ±1σ</span><span>右側色帶＝觸及機率，橫條＝各履約價未平倉口數</span>`;
  const rowsL = [...K.lv, { now: true, price: m.F, title: '現價', c: '--text' }].sort((a, b) => b.price - a.price);
  $('#kLevels').innerHTML = rowsL.map(l => l.now
    ? `<div class="klv now"><span class="t">現價</span><b>${fmt(l.price)}</b><span class="d"></span></div>`
    : `<div class="klv" style="--c:var(${l.c})"><span class="t">${l.title}</span><b>${fmt(l.price)}</b><span class="d ${cls(l.price - m.F)}">${sgn(l.price - m.F)} 點</span>` +
      `<span class="o">${l.price === m.F ? '' : `觸及機率 ${pctP(touchP(l.price, m.F))} · `}${l.desc}${l.oi ? ` · ${fmt(l.oi)} 口（${sgn(l.doi)}）` : ''}</span></div>`).join('');
  if (window.WS) WS.render(m);
  $('#kNote').textContent = `K 線：台指期近月 1 分 K（${K.src || '載入中'}），最新價每 3 秒更新；籌碼價位取自所選合約 ${S.code} 的盤後未平倉，切換右上角合約可看不同結算日的佈局。`;
}

function pineScript(m) {
  const col = { '--call': 'color.red', '--put': 'color.teal', '--accent': 'color.orange', '--blue': 'color.blue' };
  const body = mergeLevels(levels(m), '/').sort((a, b) => b.price - a.price).map(l =>
    `hline(${l.price}, "${l.title.replace('−', '-')}${l.oi ? ' ' + l.oi + '口' : ''}", color=${col[l.c]}, linestyle=hline.style_${l.g === 'sd' ? 'dotted' : l.main && l.g !== 'pain' ? 'solid' : 'dashed'}, linewidth=${l.main && l.g !== 'sd' ? 2 : 1})`);
  return `//@version=6\n// 期權羅盤：台指選擇權籌碼位置｜合約 ${S.code}｜OI 資料日 ${S.eod.asof}\n// 套用在台指期圖表（例如 TAIFEX:TXF1!）；價位每日盤後更新，請重新複製。\n` +
    `indicator("期權羅盤 籌碼位置 ${S.code}", overlay=true)\n` + body.join('\n') + '\n';
}

async function copyPine() {
  const txt = pineScript(model()), b = $('#kPine');
  try { await navigator.clipboard.writeText(txt); }
  catch (e) { const ta = document.createElement('textarea'); ta.value = txt; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); }
  b.textContent = '已複製 ✓'; setTimeout(() => b.textContent = '複製 Pine Script', 1800);
}

/* ---------- 單一履約價：權利金、主動買賣力道、未平倉逐日 ---------- */
const ST = { chart: null, s: {}, key: '', data: null, err: '', busy: false, tf: 5, k: null, code: null, dirty: false, reset: false, fills: 0 };
// 期交所交易日：15:00 夜盤開盤起算到隔日 13:45；週五與休市前的夜盤併入下一個交易日
const tradeDay = ts => { let d = Math.floor((ts + 9 * 3600) / 86400); while (isOff(d)) d++; return d; };

function strikeSeries(bars) {
  const step = ST.tf * 60, out = []; let cur = null, day = null, cum = 0;
  for (const b of bars) {
    const t = Math.floor(b[0] / step) * step, d = tradeDay(b[0]);
    if (d !== day) { day = d; cum = 0; }
    cum += b[6] - b[7];
    if (cur && cur.time === t) { cur.close = b[4]; cur.cum = cum; }
    else { cur = { time: t, close: b[4], cum }; out.push(cur); }
  }
  return out;
}

// 最新交易日的小結：權利金漲跌（對前一交易日最後成交）與主動買賣口數
function strikeDay(bars) {
  if (!bars.length) return null;
  const d = tradeDay(bars[bars.length - 1][0]), today = bars.filter(b => tradeDay(b[0]) === d), prev = bars[bars.length - today.length - 1];
  const sum = i => today.reduce((a, b) => a + b[i], 0), last = today[today.length - 1][4], ref = prev ? prev[4] : today[0][1];
  return { last, chg: last - ref, vol: sum(5), buy: sum(6), sell: sum(7), net: sum(6) - sum(7), t: today[today.length - 1][0] };
}

function themeStrike() {
  if (!ST.chart) return;
  const line = cssv('--line');
  ST.chart.applyOptions({
    layout: { background: { color: 'transparent' }, textColor: cssv('--muted'), attributionLogo: false, panes: { separatorColor: line },
              fontFamily: '-apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", sans-serif' },
    grid: { vertLines: { color: rgba(line, .5) }, horzLines: { color: rgba(line, .5) } },
    rightPriceScale: { borderColor: line }, leftPriceScale: { borderColor: line, visible: true }, timeScale: { borderColor: line },
  });
  const c = cssv('--call'), p = cssv('--put');
  ST.s.cpx.applyOptions({ color: c }); ST.s.ppx.applyOptions({ color: p });
  ST.s.cnet.applyOptions({ color: c }); ST.s.pnet.applyOptions({ color: p });
}

function initStrikeChart() {
  const LC = window.LightweightCharts, el = $('#schart');
  if (!LC) { el.innerHTML = '<p class="note">圖表元件載入失敗，請重新整理頁面。</p>'; return false; }
  ST.chart = LC.createChart(el, {
    autoSize: true, crosshair: { mode: LC.CrosshairMode.Normal },
    handleScroll: { vertTouchDrag: false }, // 手指上下滑交給頁面捲動，左右滑才平移圖表
    localization: { locale: 'zh-TW' }, timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 4 },
  });
  const px = { lineWidth: 2, priceFormat: { type: 'price', precision: 1, minMove: 0.1 }, priceLineVisible: false };
  const net = { lineWidth: 2, priceFormat: { type: 'price', precision: 0, minMove: 1 }, priceLineVisible: false };
  ST.s.cpx = ST.chart.addSeries(LC.LineSeries, { ...px, priceScaleId: 'right', title: 'Call' }, 0);
  ST.s.ppx = ST.chart.addSeries(LC.LineSeries, { ...px, priceScaleId: 'left', title: 'Put' }, 0);
  ST.s.cnet = ST.chart.addSeries(LC.LineSeries, { ...net, title: 'Call 淨主動買' }, 1);
  ST.s.pnet = ST.chart.addSeries(LC.LineSeries, { ...net, title: 'Put 淨主動買' }, 1);
  ST.s.cnet.createPriceLine({ price: 0, color: cssv('--muted'), lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  ST.chart.subscribeCrosshairMove(p => {
    const v = k => { const d = p && p.seriesData && p.seriesData.get(ST.s[k]); return d ? d.value : null; };
    const a = v('cpx'), b = v('ppx'), c = v('cnet'), d = v('pnet');
    $('#sInfo').innerHTML = [a != null ? `<span class="cc">Call ${fmt(a, 1)}</span>` : '', b != null ? `<span class="cp">Put ${fmt(b, 1)}</span>` : '',
      c != null ? `<span>Call 淨主動買 ${sgn(c)}</span>` : '', d != null ? `<span>Put 淨主動買 ${sgn(d)}</span>` : ''].join('');
  });
  themeStrike();
  return true;
}

async function loadStrike(fill = false) {
  if (ST.busy || document.hidden || S.tab !== 'strike' || !S.eod || !ST.k) return;
  ST.busy = true; const key = S.code + '|' + ST.k;
  try {
    const j = await (await fetch(`/api/strike?contract=${S.code}&k=${ST.k}${fill ? '&fill=1' : ''}`)).json();
    if (j.error) throw new Error(j.error);
    if (key === S.code + '|' + ST.k) { ST.reset = ST.key !== key || !!(ST.data && ST.data.pending); if (ST.key !== key || !j.pending) ST.fills = 0; ST.key = key; ST.data = j; ST.err = ''; ST.dirty = true; }
  } catch (e) { if (key === S.code + '|' + ST.k && ST.key !== key) ST.err = e.message; }
  finally { ST.busy = false; }
  if (S.code + '|' + ST.k !== ST.key && !ST.err) return loadStrike();
  render();
  // 還有日子沒下載：先顯示已有的，再一次補一天；連續 8 次補不完就停，換履約價再試
  if (ST.key === key && ST.data.pending && ST.fills++ < 8) loadStrike(true);
}

function renderStrike(m) {
  const sel = $('#sK'), ks = m.rows.filter(r => r.coi || r.poi || r.cvol || r.pvol).map(r => r.k);
  if (ST.code !== S.code) {
    sel.innerHTML = ks.slice().reverse().map(k => `<option value="${k}">${fmt(k)}</option>`).join('');
    ST.code = S.code; ST.k = m.atm.k;
  }
  if (!ks.includes(ST.k)) ST.k = m.atm.k;
  sel.value = ST.k;
  const quick = { atm: m.atm.k, call: m.callWall.k, put: m.putWall.k };
  $('#sQuick').querySelectorAll('button').forEach(b => { b.classList.toggle('on', quick[b.dataset.q] === ST.k); b.title = fmt(quick[b.dataset.q]); });
  if (!ST.chart && !initStrikeChart()) return;
  const want = S.code + '|' + ST.k, row = m.rows.find(r => r.k === ST.k);
  $('#sLegend').innerHTML = `<span><i style="background:var(--call)"></i>Call ${fmt(ST.k)}（右軸）</span><span><i style="background:var(--put)"></i>Put ${fmt(ST.k)}（左軸）</span>` +
    `<span>上格＝權利金（點）</span><span>下格＝當日累計淨主動買（口，主動買 − 主動賣）</span>`;
  if (ST.key !== want) {
    $('#sAsof').textContent = `${S.code}｜${fmt(ST.k)}`;
    $('#sKpis').innerHTML = `<p class="note">${ST.err ? '載入失敗：' + ST.err : '載入逐筆成交中…'}</p>`;
    if (!ST.err) loadStrike();
    return;
  }
  const j = ST.data, C = j.bars.C, P = j.bars.P;
  if (ST.dirty) {
    ST.dirty = false;
    const sc = strikeSeries(C), sp = strikeSeries(P);
    ST.s.cpx.setData(sc.map(b => ({ time: b.time, value: b.close }))); ST.s.ppx.setData(sp.map(b => ({ time: b.time, value: b.close })));
    ST.s.cnet.setData(sc.map(b => ({ time: b.time, value: b.cum }))); ST.s.pnet.setData(sp.map(b => ({ time: b.time, value: b.cum })));
    if (ST.reset) { ST.reset = false; ST.chart.timeScale().fitContent(); }
  }
  const hm = ts => new Date(ts * 1000).toISOString().slice(5, 16).replace('-', '/').replace('T', ' ');
  const side = (name, d, c) => {
    if (!d) return kpi(name + ' 權利金', '—', '近 5 日無成交') + kpi(name + ' 主動買賣', '—');
    const verdict = d.net > 0 && d.chg > 0 ? '買方主導' : d.net < 0 && d.chg < 0 ? '賣方主導' : d.net > 0 ? '買方追價但價未漲' : d.net < 0 ? '賣方調節但價未跌' : '多空拉鋸';
    return kpi(name + ' 權利金', fmt(d.last, 1), `<span class="${cls(d.chg)}">${sgn(d.chg, 1)}</span> · 量 ${fmt(d.vol)} · ${hm(d.t)}`, c) +
      kpi(name + ' 淨主動買', sgn(d.net) + ' 口', `主動買 ${fmt(d.buy)} / 主動賣 ${fmt(d.sell)} · ${verdict}`, cls(d.net));
  };
  $('#sKpis').innerHTML = side('Call', strikeDay(C), 'cc') + side('Put', strikeDay(P), 'cp') +
    (row ? kpi('未平倉（盤後）', `C ${fmt(row.coi)} / P ${fmt(row.poi)}`, `增減 C <span class="${cls(row.cdoi)}">${sgn(row.cdoi)}</span> / P <span class="${cls(row.pdoi)}">${sgn(row.pdoi)}</span>`) : '');
  $('#sAsof').textContent = `${S.code}｜${fmt(ST.k)} · 更新 ${j.ts.slice(11, 19)}${j.pending ? `・近 5 日還有 ${j.pending} 天補載中` : ''}`;
  $('#sNote').textContent = (C.length || P.length ? '' : '這個履約價近 5 日沒有成交紀錄。') +
    `權利金上漲對買方有利、下跌對賣方有利。主動買／主動賣是以成交價較前一筆上漲或下跌推估（交易所不公布內外盤），屬近似值；累計值於每個交易日（夜盤 15:00 起）歸零。` +
    (j.live_from ? `${hm(j.live_from)} 之後為期交所 1 分 K 推估的當盤資料。` : '') + (j.tick ? '' : '尚未設定歷史資料來源，僅能顯示當盤。');

  const dates = [...new Set([...j.oi.C, ...j.oi.P].map(r => r[0]))].sort(), idx = Object.fromEntries(dates.map((d, i) => [d, i]));
  const by = cp => Object.fromEntries(j.oi[cp].map(r => [r[0], r]));
  const oc = by('C'), op = by('P');
  $('#sOiAsof').textContent = dates.length ? `${fmt(ST.k)} · 盤後資料 ${dates[0].slice(5)} ～ ${dates[dates.length - 1].slice(5)}` : '';
  lineChart($('#sOiChart'), {
    legend: true, xfmt: v => { const d = dates[Math.round(v)]; return d && Math.abs(v - Math.round(v)) < 0.01 ? d.slice(5).replace('-', '/') : ''; },
    series: [{ name: 'Call 未平倉', color: 'var(--call)', pts: j.oi.C.map(r => [idx[r[0]], r[1]]) }, { name: 'Put 未平倉', color: 'var(--put)', pts: j.oi.P.map(r => [idx[r[0]], r[1]]) }],
  });
  const cell = (r, p) => r ? `<td class="${cls(p ? r[1] - p[1] : 0)}">${p ? sgn(r[1] - p[1]) : '—'}</td><td>${fmt(r[1])}</td><td>${fmt(r[2])}</td><td>${fmt(r[3], 1)}</td>` : '<td>—</td><td>—</td><td>—</td><td>—</td>';
  const flip = h => h.replace(/^(<td[^>]*>.*?<\/td>)(<td>.*?<\/td>)(<td>.*?<\/td>)(<td>.*?<\/td>)$/, '$4$3$2$1');
  $('#sOiTable').innerHTML = `<thead><tr><th>Call 增減</th><th>未平倉</th><th>量</th><th>結算價</th><th class="k">日期</th><th>結算價</th><th>量</th><th>未平倉</th><th>Put 增減</th></tr></thead><tbody>` +
    dates.map((d, i) => `<tr>${cell(oc[d], oc[dates[i - 1]])}<td class="k">${d.slice(5).replace('-', '/')}</td>${flip(cell(op[d], op[dates[i - 1]]))}</tr>`).reverse().join('') + '</tbody>';
}

/* ---------- 主流程 ---------- */
function render() {
  if (!S.eod) return;
  const m = model();
  ({ chart: renderChart, strike: renderStrike, settle: renderSettle, rent: renderRent, verify: () => { if (window.Guide) Guide.score(); if (window.WS) WS.renderVerify(); }, review: () => { if (window.WS) WS.renderReview(); }, about: () => {} })[S.tab](m);
  $('#footAsof').textContent = `未平倉資料日 ${S.eod.asof}`;
}

function setContract(code) {
  S.code = code; $('#contract').value = code; S.live = null; render(); pollLive();
}

async function loadEod(first) {
  try {
    const r = await fetch('/api/eod'), j = await r.json();
    if (j.error) throw new Error(j.error);
    S.eod = j; OFF = new Set((j.closed || []).map(isoDay));
    const now = Date.now(), live = j.contracts.filter(c => expiryMs(c) > now);
    $('#contract').innerHTML = j.contracts.filter(c => expiryMs(c) > now - 864e5)
      .map(c => `<option value="${c.code}">${c.code}｜${c.label}</option>`).join('');
    if (!S.code || !j.contracts.some(c => c.code === S.code)) S.code = (live[0] || j.contracts[j.contracts.length - 1]).code;
    $('#contract').value = S.code;
    $('#loading').hidden = true;
    document.querySelectorAll('.tab').forEach(t => t.hidden = t.id !== S.tab);
    render();
    if (first) { pollLive(); pollTick(); loadKline(); loadSpace(); }
  } catch (e) {
    if (first) { const l = $('#loading'); l.classList.add('err'); l.textContent = '資料載入失敗：' + e.message + '（請稍後重新整理）'; }
  }
}

let liveBusy = false;
async function pollLive() {
  if (!S.code || liveBusy || document.hidden) return;
  liveBusy = true; const code = S.code;
  try {
    const j = await (await fetch('/api/live?contract=' + code)).json();
    if (j.error) throw new Error(j.error);
    if (code === S.code) { j.at = Date.now(); S.live = j; S.liveErr = false; }
    if (S.tick) liveText(); else { $('#liveBox').className = 'live ok'; $('#liveText').textContent = `${j.session} · ${j.ts.slice(11, 19)}`; }
    const el = document.activeElement;
    if (!(el && /SELECT|INPUT/.test(el.tagName) && S.tab === 'rent')) render();
  } catch (e) {
    S.liveErr = true; if (S.tick) liveText(); else { $('#liveBox').className = 'live err'; $('#liveText').textContent = '即時報價中斷，顯示盤後值'; }
  } finally { liveBusy = false; }
}

document.addEventListener('DOMContentLoaded', () => {
  let saved = null; try { saved = localStorage.getItem('theme'); } catch (e) {}
  const theme = saved || 'light'; // 預設比照 TradingView 的淺色版面
  document.documentElement.dataset.theme = theme;
  $('#theme').onclick = () => {
    const t = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = t; try { localStorage.setItem('theme', t); } catch (e) {}
    themeChart(); themeStrike(); render();
  };
  $('#tabs').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    S.tab = b.dataset.tab;
    document.querySelectorAll('#tabs button').forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('.tab').forEach(t => t.hidden = t.id !== S.tab);
    render();
    if (S.tab === 'chart') { loadKline(); loadSpace(); }
  };
  $('#sK').onchange = e => { ST.k = +e.target.value; ST.err = ''; render(); };
  $('#sQuick').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    const m = model(); ST.k = { atm: m.atm.k, call: m.callWall.k, put: m.putWall.k }[b.dataset.q]; ST.err = ''; render();
  };
  $('#sTf').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    ST.tf = +b.dataset.tf; ST.dirty = ST.reset = true;
    $('#sTf').querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b)); render();
  };
  const seg = (id, key, attr, num) => $(id).onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    S[key] = num ? +b.dataset[attr] : b.dataset[attr];
    $(id).querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b)); render();
  };
  seg('#chipMode', 'mode', 'm'); seg('#chipRange', 'range', 'r', true);
  $('#contract').onchange = e => setContract(e.target.value);
  $('#settleSlider').oninput = render;
  ['#rPut', '#rCall', '#rWing', '#rLots'].forEach(id => $(id).addEventListener('change', render));
  let rt; addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(render, 150); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { pollLive(); pollTick(); loadKline(); loadStrike(); loadSpace(); } });
  addEventListener('online', () => { pollTick(); loadKline(); }); // 網路恢復：補回斷線期間的 K 線
  $('#kTf').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    K.tf = b.dataset.tf === 'D' ? 'D' : +b.dataset.tf;
    $('#kTf').querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    setChartData(true);
  };
  $('#kLayers').onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    K.layers[b.dataset.l] = b.classList.toggle('on'); K.sig = ''; render();
    if (K.chart) K.chart.priceScale('right').applyOptions({ autoScale: true });
  };
  $('#kPine').onclick = copyPine;
  loadEod(true);
  const every = (fn, ms) => setInterval(() => { if (!document.hidden) fn(); }, ms); // 在背景時不輪詢，省電省流量
  every(pollTick, 3000);
  every(() => { if (K.count && S.tab === 'chart') K.count.tick(); }, 250);
  every(loadKline, 30000);
  every(loadSpace, 20000);
  every(() => loadStrike(), 20000);
  every(pollLive, 15000);
  setInterval(() => loadEod(false), 10 * 60 * 1000);
});
