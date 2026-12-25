'use strict';
/* 籌碼地形圖：把每天盤後各履約價的未平倉（或增減）畫成 K 線背後的熱區。
   每一欄從公布當天 15:00 夜盤開始畫，和當時看得到的資料一致。每個履約價上半格是 Call、下半格是 Put。 */
window.Terrain = (function () {
  const T = { data: {}, busy: false, at: {} };
  const code = () => WS.opt.terOne ? S.code : 'all', cur = () => T.data[code()] || null, mode = () => WS.opt.terMode === 'oi' ? 'oi' : 'doi';
  const from = d => Date.parse(d + 'T15:00:00Z') / 1000, md = d => d.slice(5).replace('-', '/');

  class Layer {
    attached(p) { this.series = p.series; this.req = p.requestUpdate; }
    detached() { this.series = null; }
    updateAllViews() {}
    paneViews() {
      const self = this;
      return [{ zOrder: () => 'bottom', renderer: () => ({ draw: t => t.useMediaCoordinateSpace(s => self.draw(s.context, s.mediaSize)) }) }];
    }
    draw(ctx, size) {
      const J = cur(), D = WS.data; if (!WS.opt.terrain || !J || !D || !D.length || !this.series) return;
      const ts = K.chart.timeScale(), half = ts.options().barSpacing / 2, shift = K.tf === 'D' ? 9 * 3600 : 0; // 日 K 的時間是當天 00:00，日盤開始前公布的都算已知
      const Y = p => this.series.priceToCoordinate(p), F = K.m ? K.m.F : D[D.length - 1].close, y0 = Y(F), y1 = Y(F + 100); if (y0 == null || y1 == null) return;
      const px = Math.abs(y1 - y0) / 100, bin = [50, 100, 200, 500, 1000, 2000].find(b => b * px >= 10) || 2000, h = bin * px, right = size.width - probW();
      const X = i => ts.logicalToCoordinate(i), first = t => { let a = 0, b = D.length; while (a < b) { const m = a + b >> 1; if (D[m].time + shift < t) a = m + 1; else b = m; } return a; };
      const cols = [];
      J.days.forEach((d, i) => {
        const a = first(from(d.date)), n = J.days[i + 1], b = n ? first(from(n.date)) : null;
        if (b === a) return;                                                       // 圖上沒有這一段的 K 棒
        const x0 = X(a) == null ? null : X(a) - half, x1 = b == null ? right : Math.min(X(b) - half, right);
        if (x0 == null || x1 <= 0 || x0 >= right) return;
        const acc = new Map();
        for (const r of d.k) {
          const k = Math.round(r[0] / bin) * bin, y = Y(k); if (y == null || y < -h || y > size.height + h) continue;
          const c = acc.get(k) || [y, 0, 0]; c[1] += mode() === 'oi' ? r[1] : r[2]; c[2] += mode() === 'oi' ? r[3] : r[4]; acc.set(k, c);
        }
        cols.push([Math.max(x0, 0), x1, [...acc.values()]]);
      });
      const all = cols.flatMap(c => c[2].flatMap(v => [Math.abs(v[1]), Math.abs(v[2])])).filter(v => v > 0).sort((a, b) => a - b); if (!all.length) return;
      const max = all[Math.floor(all.length * .98)] || 1, col = [cssv('--call'), cssv('--put')], hh = Math.max(h / 2 - 1, 2);  // 以畫面內第 98 百分位為最深，避免單一巨量蓋掉其他
      ctx.lineWidth = 1;
      for (const [x0, x1, cells] of cols) for (const c of cells) for (const s of [0, 1]) {
        const v = c[1 + s], q = Math.min(Math.abs(v) / max, 1); if (q < .12) continue;
        const y = s ? c[0] + .5 : c[0] - hh - .5, w = x1 - x0 - 1; if (w <= 0) continue;
        if (v > 0) { ctx.fillStyle = rgba(col[s], .06 + .4 * q); ctx.fillRect(x0, y, w, hh); }
        else { ctx.strokeStyle = rgba(col[s], .25 + .5 * q); ctx.setLineDash([3, 3]); ctx.strokeRect(x0 + .5, y + .5, Math.max(w - 1, 1), Math.max(hh - 1, 1)); ctx.setLineDash([]); }
      }
    }
  }

  async function load(force) {
    const want = WS.opt.terrain || WS.opt.tab === 'chips', c = code();
    if (!want || !c || T.busy || document.hidden || S.tab !== 'chart' || (!force && Date.now() - (T.at[c] || 0) < 300000)) return;
    T.busy = true;
    try {
      const j = await (await fetch('/api/terrain?contract=' + c)).json(); if (j.error) throw new Error(j.error);
      T.data[c] = j; T.at[c] = Date.now(); T.err = '';
    } catch (e) { T.err = e.message; T.at[c] = Date.now() - 270000; } finally { T.busy = false; }
    paint(); card();
    if (code() !== c) load();
  }
  const paint = () => { if (T.layer && T.layer.req) T.layer.req(); };

  // 滑到圖上：顯示那一天、那個履約價的未平倉
  function hover(p) {
    const el = $('#wsTer'), J = cur(), D = WS.data, on = WS.opt.terrain && J && D && D.length && p && p.point && (p.paneIndex || 0) === 0;
    let h = '';
    if (on) {
      const v = K.candle.coordinateToPrice(p.point.y), t = (p.time != null ? p.time : D[D.length - 1].time + 86400 * 30) + (K.tf === 'D' ? 9 * 3600 : 0);
      let d = null; for (const x of J.days) if (from(x.date) <= t) d = x;
      const r = d && v != null && d.k.length ? d.k.reduce((a, b) => Math.abs(b[0] - v) < Math.abs(a[0] - v) ? b : a) : null;
      if (r && Math.abs(r[0] - v) <= 250) h = `${md(d.date)} 盤後・<b>${fmt(r[0])}</b>　Call ${fmt(r[1])}（${sgn(r[2])}）　Put ${fmt(r[3])}（${sgn(r[4])}）`;
    }
    el.hidden = !h; if (h) el.innerHTML = h;
  }

  // 籌碼面板：近 1 日與近 5 日，部位增減最多的履約價
  function card() {
    const el = $('#wsMove'), J = cur(); if (!el) return;
    if (!J) { el.innerHTML = `<h4>部位往哪裡搬</h4><p>${T.err ? '載入失敗：' + T.err : '載入中…'}</p>`; return; }
    const list = a => a.length ? a.map(x => `<span><b>${fmt(x[0])}</b> ${sgn(x[1])}</span>`).join('') : '<span>沒有明顯變化</span>';
    const block = n => { const m = J.move[n]; return !m ? '' : `<div class="mv"><h5>近 ${n} 日<small>${md(m.from)} → ${md(J.asof)}</small></h5>` +
      [['Call 增加', 'cc', m.c_up], ['Call 減少', 'cc', m.c_dn], ['Put 增加', 'cp', m.p_up], ['Put 減少', 'cp', m.p_dn]].map(r => `<div class="mvr"><span class="${r[1]}">${r[0]}</span><div>${list(r[2])}</div></div>`).join('') + '</div>'; };
    el.innerHTML = `<h4>部位往哪裡搬<small>${J.code === 'all' ? '全部合約合計' : J.code}・口</small>${Ev.tag('build')}</h4>${block(1)}${block(5)}` +
      `<button class="btn ghost" type="button" id="mvShow">${WS.opt.terrain ? '關閉' : '在圖上顯示'}地形圖</button>` +
      `<p>已扣掉到期結算的合約，減少代表淨平倉。看不出是買方還是賣方；過去增倉最多的履約價，碰到後反彈 41%，同距離的普通履約價 43%，沒有比較會擋。</p>`;
  }
  const attach = () => { T.layer = new Layer(); K.candle.attachPrimitive(T.layer); };
  return { attach, load, paint, hover, card };
})();
