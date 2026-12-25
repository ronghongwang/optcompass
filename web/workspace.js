'use strict';
/* TradingView 式工作區：歷史集中區階梯線、驗證與事件標記、盤中籌碼副圖、右側面板、繪圖工具、驗證統計頁、QFR 趨勢偵測圖層。
   依賴 app.js 的全域：S、K、$、fmt、sgn、cls、cssv、rgba、render、chartBars、setChartData。 */
(function () {
  const load = k => { try { return JSON.parse(localStorage.getItem(k)); } catch (e) { return null; } };
  const save = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} };
  /* 圖層組合：一次切換週期與所有圖層。沒列出的圖層一律關閉。 */
  const FLAGS = ['q60', 'qfr', 'qfrLine', 'qfrRange', 'qfrBrk', 'qfrZone', 'qfrRev', 'ma', 'hist', 'verdict', 'events', 'alerts', 'flow', 'terrain'];
  const LAYERS = ['wall', 'sub', 'pain', 'sd', 'prof', 'prob', 'fit'];
  const PRESET = {
    plan:   { tf: '60', o: ['qfr', 'qfrLine', 'qfrRange', 'hist'], l: ['wall', 'prof', 'prob', 'fit'] },
    track:  { tf: '5',  o: ['q60', 'qfr', 'qfrLine', 'qfrBrk', 'alerts', 'flow'], l: ['wall', 'prob'] },
    chips:  { tf: '60', o: ['terrain'], l: ['wall', 'prob'] },
    review: { tf: '15', o: ['q60', 'qfr', 'qfrLine', 'hist', 'verdict', 'events', 'alerts'], l: ['wall'] },
  };
  // 時段：日盤盤中預設「追蹤」，其餘時間預設「規劃」。同一時段內保留使用者自己的調整
  const slot = () => {
    const t = Date.now() / 1000 + 8 * 3600, d = Math.floor(t / 86400), m = (t % 86400) / 60, wk = (d + 4) % 7;
    return wk > 0 && wk < 6 && m >= 525 && m < 825 ? 'D' + d : 'N' + Math.floor((t - 825 * 60) / 86400);
  };
  const opt = Object.assign({ terrain: false, side: true, metric: 'net', tab: 'levels', chip: 'oi', legMin: true, terMode: 'doi', terOne: false }, load('ws.opt2') || {});
  if (opt.alerts == null) opt.alerts = opt.preset !== 'plan'; // 舊設定沒有這個圖層
  const usePreset = p => {
    for (const k of FLAGS) opt[k] = PRESET[p].o.includes(k);
    for (const k of LAYERS) K.layers[k] = PRESET[p].l.includes(k);
    opt.layers = { ...K.layers }; opt.tf = PRESET[p].tf; opt.preset = p; opt.slot = slot();
  };
  if (opt.slot !== slot() || !opt.layers) usePreset(slot()[0] === 'D' ? 'track' : 'plan'); else Object.assign(K.layers, { prob: true }, opt.layers);
  K.tf = opt.tf === 'D' ? 'D' : +opt.tf;
  const keep = () => save('ws.opt2', opt);
  const W = window.WS = { hist: null, flow: null, old: [], more: true, busy: false, times: [], s: {}, mk: null, fmap: new Map(),
                          last: {}, names: {}, q60: null, sheet: false, tool: null, anchor: null, lines: load('ws.lines') || [], lineObjs: [], evFilter: 'alert', pb: null, code: null, rows: null, sig: {}, opt };

  const dts = d => Date.parse(d + 'T00:00:00Z') / 1000;
  const md = d => d.slice(5).replace('-', '/');
  const hm = ts => new Date(ts * 1000).toISOString().slice(5, 16).replace('-', '/').replace('T', ' ');
  // 所屬交易日（14:30 之後算下一個交易日，跳過週末與休市日），回傳該日 00:00 的秒數
  const tdateTs = ts => { let d = Math.floor(ts / 86400); if (ts - d * 86400 >= 870 * 60) d++; while (isOff(d)) d++; return d * 86400; };
  const bucket = ts => { // 與 app.js aggregate() 相同的分 K 歸併規則
    if (K.tf === 'D') return tdateTs(ts);
    const day = Math.floor(ts / 86400) * 86400, m0 = (ts - day) / 60, m = m0 === 300 || m0 === 825 ? m0 - 1 : m0, base = m >= 525 && m < 825 ? 525 : 0;
    return day + (base + Math.floor((m - base) / K.tf) * K.tf) * 60;
  };
  const lastLE = (arr, v, key) => { // 最後一個 ≤ v 的索引
    let lo = 0, hi = arr.length - 1, r = -1;
    while (lo <= hi) { const mid = lo + hi >> 1; if ((key ? arr[mid][key] : arr[mid]) <= v) { r = mid; lo = mid + 1; } else hi = mid - 1; }
    return r;
  };
  const fam = () => S.code && S.code.length === 6 ? 'month' : 'front';
  const famName = () => fam() === 'month' ? '月選' : '最近結算';
  const kindName = c => !c[6] ? '月選' : c[6] === 'W' ? '週三選' : '週五選';
  const set = (sel, html) => { const el = $(sel); if (el && el.__h !== html) { el.innerHTML = html; el.__h = html; } };

  // 目前合約家族（月選／最近結算）的逐日集中區，from＝該日盤後起算點（15:00 夜盤開盤）
  function famRows() {
    if (!W.hist) return [];
    const key = fam() + W.hist.n;
    if (W.rowsKey !== key) {
      W.rows = W.hist.levels.filter(l => l[fam()]).map(l => ({ ...l, from: dts(l.date) + 15 * 3600 }));
      W.codes = new Set(W.rows.map(l => l.code)); W.rowsKey = key;
    }
    return W.rows;
  }
  function levelAt(t) {
    const rows = famRows(), i = lastLE(rows, K.tf === 'D' ? t + 9 * 3600 : t, 'from');
    return i < 0 ? null : rows[i];
  }

  /* ---------- QFR 趨勢偵測 ----------
     所有計算都在後端；這裡只把 /api/qfr 回傳的狀態畫出來：
     趨勢線（後端開放時）、前段關鍵高低點、突破標籤、價格位置底色、逆向穿越背景、狀態卡。 */
  const QCOL = '#a78bfa', Q60 = '#7c3aed';
  const MSN = ['結構尚未成形', '區間震盪', '多方趨勢', '空方趨勢'], MSI = { UNKNOWN: 0, RANGE: 1, TREND_UP: 2, TREND_DOWN: 3 };
  const MSC = ['', 'acc', 'up', 'down'];
  const DIRN = { BULL: '偏多', BEAR: '偏空' }, BRKN = { NONE: '未突破', UP: '向上突破', DOWN: '向下突破' };
  const ZONEI = { UNDER_LEVEL_1: 0, LEVEL_1_TO_2: 1, LEVEL_2_TO_3: 2, OVER_LEVEL_3: 3 };
  const tfName = () => K.tf === 'D' ? '日 K' : K.tf + ' 分 K';
  const qOk = () => W.qfr && W.qfr.tf === String(K.tf) ? W.qfr : null;
  // 60 分狀態疊在小週期圖上：60 分 K 收完（開始時間＋3600 秒）之後才算已知，避免提早顯示
  const HR = 3600, on60 = () => opt.q60 && W.q60 && [1, 5, 15].includes(K.tf);
  const row60 = t => { const i = lastLE(W.q60.times, t - HR); return i < 0 ? null : W.q60.bars[i]; };
  const qRow = t => { const Q = qOk(); if (!Q) return null; const i = lastLE(Q.times, t); return i < 0 ? null : Q.bars[i]; };
  const zoneName = (z, L) => { const f = v => String(+(+v).toFixed(2)); return [`${f(L[0])}% 以下`, `${f(L[0])}%～${f(L[1])}%`, `${f(L[1])}%～${f(L[2])}%`, `${f(L[2])}% 以上`][typeof z === 'number' ? z : ZONEI[z]] || '—'; };
  const qVal = v => ({ UNKNOWN: '—', RANGE: '區間震盪', TREND_UP: '多方趨勢', TREND_DOWN: '空方趨勢', BULL: '偏多', BEAR: '偏空',
                       NONE: '未突破', UP: '向上突破', DOWN: '向下突破' }[v] || (qOk() ? zoneName(v, qOk().position_levels) : v));
  const QEV = { MARKET_STATE_CHANGE: '市場狀態', TREND_DIRECTION_CHANGE: '趨勢方向', BREAKOUT_STATE_CHANGE: '突破狀態',
                EXTREME_POSITION_ENTER: '價格位置', EXTREME_POSITION_EXIT: '價格位置' };
  const brkText = s => s.breakout_state === 'NONE' ? '' :
    `已突破 ${s.bars_since_breakout} 根 K` + (s.breakout_distance_pct == null ? '' : `・突破後 ${sgn(s.breakout_distance_pct, 1)}%`);

  // 背景圖層：價格位置區間底色（離趨勢基準越遠越深）、逆向穿越提示
  class QBg {
    attached(p) { this.req = p.requestUpdate; }
    detached() { this.req = null; }
    updateAllViews() {}
    paneViews() {
      const self = this;
      return [{ zOrder: () => 'bottom', renderer: () => ({ draw: t => t.useMediaCoordinateSpace(s => self.draw(s.context, s.mediaSize)) }) }];
    }
    draw(ctx, size) {
      const D = W.data, Q = opt.qfr ? qOk() : null;
      if (!Q || !D || !D.length || !(opt.qfrZone || opt.qfrRev)) return;
      const ts = K.chart.timeScale(), vr = ts.getVisibleLogicalRange(); if (!vr) return;
      const half = ts.options().barSpacing / 2, a = Math.max(0, Math.floor(vr.from)), b = Math.min(D.length - 1, Math.ceil(vr.to));
      const band = (i, j, color) => {
        const x0 = ts.logicalToCoordinate(i), x1 = ts.logicalToCoordinate(j); if (x0 == null || x1 == null) return;
        ctx.fillStyle = color; ctx.fillRect(x0 - half, 0, x1 - x0 + half * 2, size.height);
      };
      if (opt.qfrZone) {
        let from = a, z = 0;
        for (let i = a; i <= b + 1; i++) {
          const r = i <= b ? qRow(D[i].time) : null, zi = r ? r[5] : 0;
          if (zi !== z) { if (z > 0) band(from, i - 1, rgba(QCOL, [0, .07, .14, .22][z])); from = i; z = zi; }
        }
      }
      if (opt.qfrRev) for (let i = a; i <= b; i++) if (Q.rev.has(D[i].time)) band(i, i, rgba(cssv('--blue'), .3));
    }
  }

  /* ---------- 圖上標籤（比照 TradingView 的標記樣式）----------
     單字＝圓形徽章（守／假／失），多字＝圓角膠囊標籤；同一根 K 上有多個就往外堆疊，太擠時縮成小圓點。 */
  class Badges {
    constructor() { this.items = []; this.hits = []; }
    attached(p) { this.series = p.series; this.req = p.requestUpdate; }
    detached() { this.series = null; }
    updateAllViews() {}
    set(items) { this.items = items; if (this.req) this.req(); }
    paneViews() {
      const self = this;
      return [{ zOrder: () => 'top', renderer: () => ({ draw: t => t.useMediaCoordinateSpace(s => self.draw(s.context, s.mediaSize)) }) }];
    }
    hitTest(x, y) {
      for (let i = this.hits.length - 1; i >= 0; i--) { const h = this.hits[i]; if (x >= h.x0 && x <= h.x1 && y >= h.y0 && y <= h.y1) return { externalId: h.id, cursorStyle: 'pointer', zOrder: 'top' }; }
      return null;
    }
    draw(ctx, size) {
      this.hits = [];
      const D = W.data; if (!D || !D.length || !this.items.length || !this.series) return;
      const ts = K.chart.timeScale(), bg = cssv('--bg'), list = [], dense = ts.options().barSpacing < 30;
      ctx.font = '600 11px -apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", sans-serif';
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      for (let q = this.items.length - 1; q >= 0; q--) { // 由新到舊：位置不夠時，舊的縮成小點
        const m = this.items[q], text = dense && m.short ? m.short : m.text, x = ts.timeToCoordinate(m.time); if (x == null || x < -40 || x > size.width + 40) continue;
        const i = lastLE(D, m.time, 'time'); if (i < 0 || D[i].time !== m.time) continue;
        const up = m.position === 'above', y0 = this.series.priceToCoordinate(up ? D[i].high : D[i].low); if (y0 == null) continue;
        const round = text.length <= 1 || text === m.short, w = round ? Math.max(18, Math.ceil(ctx.measureText(text).width) + 8) : Math.ceil(ctx.measureText(text).width) + 12, h = 18;
        let lvl = 0, r = null;
        for (; lvl < 4; lvl++) {
          const cy = y0 + (up ? -1 : 1) * (17 + lvl * 21);
          r = { x0: x - w / 2, x1: x + w / 2, y0: cy - h / 2, y1: cy + h / 2 };
          if (!list.some(o => o.x0 < r.x1 + 2 && o.x1 > r.x0 - 2 && o.y0 < r.y1 + 2 && o.y1 > r.y0 - 2)) break;
        }
        ctx.fillStyle = m.color;
        if (lvl === 4) { ctx.beginPath(); ctx.arc(x, y0 + (up ? -7 : 7), 3, 0, Math.PI * 2); ctx.fill();
          this.hits.push({ x0: x - 6, x1: x + 6, y0: y0 + (up ? -13 : 1), y1: y0 + (up ? -1 : 13), id: m.id }); continue; }
        list.push(r);
        ctx.strokeStyle = m.color; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(Math.round(x) + .5, y0 + (up ? -3 : 3)); ctx.lineTo(Math.round(x) + .5, up ? r.y1 : r.y0); ctx.stroke();
        ctx.strokeStyle = bg; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.roundRect(r.x0, r.y0, w, h, round ? 9 : 5); ctx.fill(); ctx.stroke();
        ctx.fillStyle = '#fff'; ctx.fillText(text, x, (r.y0 + r.y1) / 2 + .5);
        this.hits.push({ ...r, id: m.id });
      }
    }
  }

  /* ---------- 均線 MA5／MA20／MA60 ---------- */
  const MA = [[5, '#ff9800'], [20, '#2962ff'], [60, '#9c27b0']];
  const maAt = (i, n) => { const D = W.data; if (!D || i < n - 1) return null; let s = 0; for (let j = i - n + 1; j <= i; j++) s += D[j].close; return s / n; };
  function setMa() {
    const D = W.data || [];
    for (const [n] of MA) {
      const out = []; let sum = 0;
      if (opt.ma) for (let i = 0; i < D.length; i++) { sum += D[i].close; if (i >= n) sum -= D[i - n].close; if (i >= n - 1) out.push({ time: D[i].time, value: sum / n }); }
      put('ma' + n, out);
    }
  }
  // 主圖與副圖的高度比例固定為約 4：1，不受圖表建立當下是否隱藏影響
  function fitPanes() { const ps = K.chart ? K.chart.panes() : []; if (ps[1]) { ps[0].setStretchFactor(narrow() ? 80 : 78); ps[1].setStretchFactor(narrow() ? 20 : 22); } }

  // 階梯線資料：價位改變的那一根把連接線設為透明，只留水平線段
  function steps(row, k) {
    let p = null;
    return (W.data || []).map(b => {
      const r = row(b.time), v = r ? r[k] : null, o = v == null ? { time: b.time } : p != null && p !== v ? { time: b.time, value: v, color: 'transparent' } : { time: b.time, value: v };
      p = v; return o;
    });
  }
  const lastVal = a => { for (let i = a.length - 1; i >= 0; i--) if (a[i].value != null) return a[i].value; return null; };
  function put(k, data) { W.s[k].setData(data); W.last[k] = lastVal(data); }
  function set60() { const ok = on60(); put('sh', ok ? steps(row60, 3) : []); put('sl', ok ? steps(row60, 4) : []); }

  function setQfr() {
    set60();
    const Q = opt.qfr ? qOk() : null, D = W.data || [];
    if (W.bg && W.bg.req) W.bg.req();
    if (!Q || !D.length) { put('qh', []); put('ql', []); W.s.qt.setData([]); return; }
    put('qh', opt.qfrRange ? steps(qRow, 3) : []); put('ql', opt.qfrRange ? steps(qRow, 4) : []);
    // 趨勢線：後端有開放可畫圖數值時才有資料；只畫線，不顯示名稱與數值
    const line = [];
    if (opt.qfrLine && Q.line) for (const b of D) {
      const v = Q.line.get(b.time), r = v == null ? null : qRow(b.time);
      if (r) line.push({ time: b.time, value: v, color: r[2] === 1 ? cssv('--up') : cssv('--down') });
    }
    W.s.qt.setData(line);
  }

  function renderQfr() {
    const Q = qOk(), s = Q && Q.state;
    if (!opt.qfr) return set('#wsQfrCard', '');
    if (!Q) return set('#wsQfrCard', `<h4>QFR 趨勢偵測・${tfName()}</h4><p>載入中…</p>`);
    if (!s || !s.trend_direction) return set('#wsQfrCard', `<h4>QFR 趨勢偵測・${tfName()}</h4><p>歷史 K 棒不足，尚未完成初始化。</p>`);
    const ms = MSI[s.market_state], bull = s.trend_direction === 'BULL', L = Q.position_levels;
    const row = (k, v, sub) => `<div class="vrow"><span>${k}</span><span class="qv">${v}${sub ? `<small>${sub}</small>` : ''}</span></div>`;
    const range = s.range_high == null || s.range_low == null ? '前段高低點尚未成形' :
      `${fmt(s.range_low)} ～ ${fmt(s.range_high)}・寬度 ${fmt(s.range_width_pct, 1)}%` +
      (s.distance_from_range_pct == null ? '' : `・已離開區間 ${ms === 2 ? '+' : ''}${fmt(s.distance_from_range_pct, 1)}%`);
    const evs = Q.events.slice(-6).reverse();
    set('#wsQfrCard', `<h4>QFR 趨勢偵測・${tfName()}<small>截至 ${K.tf === 'D' ? md(new Date(s.timestamp * 1000).toISOString().slice(0, 10)) : hm(s.timestamp)} 收 K</small></h4>` +
      row('市場狀態', `<b class="qb ${MSC[ms]}">${ms ? MSN[ms] : '—'}</b>`, ms ? '' : MSN[0]) +
      row('趨勢方向', `<b class="qb ${bull ? 'up' : 'down'}">${DIRN[s.trend_direction]}</b>`) +
      row('突破狀態', `<b class="qb ${s.breakout_state === 'UP' ? 'up' : s.breakout_state === 'DOWN' ? 'down' : ''}">${BRKN[s.breakout_state]}</b>`, brkText(s)) +
      row('價格位置', `<b class="qb ${s.price_position_zone === 'OVER_LEVEL_3' ? 'acc' : ''}">${zoneName(s.price_position_zone, L)}</b>`,
        s.price_position_direction === 'ABOVE' ? '偏上方' : '偏下方') +
      row('區間資訊', '', range) +
      (evs.length ? `<h4 class="qh">最近狀態改變<small>只在 K 棒收完後判定</small></h4><div class="ws-list qev">` +
        evs.map(e => `<button data-ts="${e.timestamp}"><span class="h"><span>${K.tf === 'D' ? md(new Date(e.timestamp * 1000).toISOString().slice(0, 10)) : hm(e.timestamp)}</span>` +
          `<span class="vb">${QEV[e.eventType]}</span></span><span class="t">${qVal(e.previousValue)} → ${qVal(e.currentValue)}</span></button>`).join('') + '</div>' : ''));
  }

  /* ---------- 圖表圖層 ---------- */
  const RES = { held: ['守', '守住'], fake: ['假', '假突破'], broken: ['失', '失守'], untested: ['', '未測試'], na: ['', '已越過'],
                toward: ['', '往痛點靠近'], away: ['', '遠離痛點'], pinned: ['', '釘在痛點'] };
  const LIVE = { held: '觸及・守住中', fake: '曾穿越・已拉回', broken: '目前越過集中區', untested: '尚未觸及', na: '開盤前已越過',
                 toward: '往痛點靠近中', away: '遠離痛點中', pinned: '貼著痛點' };
  const EV = { shift: '集中區移動', build: '大量建倉', unwind: '集中區減倉', react: '失守後反應', settle: '結算', inst: '外資期貨',
               touch: '觸及集中區', break: '越過集中區', defense: '附近放量', flow: '盤中爆量' };
  const EVS = { shift: '移動', build: '建倉', unwind: '減倉', react: '反應', settle: '結算', inst: '外資', touch: '觸及', break: '越過', defense: '放量', flow: '爆量' };
  const evName = e => EV[e.type.split('_')[0]] || e.type;
  const evOn = e => e.code === 'TX' || W.codes.has(e.code);

  W.onInit = () => {
    const LC = LightweightCharts;
    const line = () => K.chart.addSeries(LC.LineSeries, {
      lineType: LC.LineType.WithSteps, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      priceFormat: { type: 'price', precision: 0, minMove: 1 }, autoscaleInfoProvider: () => null });
    W.s.cw = line(); W.s.pw = line(); W.s.pain = line();
    const qline = (title, solid) => K.chart.addSeries(LC.LineSeries, { lineType: LC.LineType.WithSteps, lineWidth: 2, lineStyle: solid ? 0 : 2, color: solid ? Q60 : QCOL, title,
      priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      priceFormat: { type: 'price', precision: 0, minMove: 1 }, autoscaleInfoProvider: () => null });
    W.s.sh = qline(narrow() ? '60高' : '60分關鍵高點', true); W.s.sl = qline(narrow() ? '60低' : '60分關鍵低點', true);
    W.s.qh = qline(narrow() ? '前高' : '前段關鍵高點'); W.s.ql = qline(narrow() ? '前低' : '前段關鍵低點');
    for (const [n, color] of MA) W.s['ma' + n] = K.chart.addSeries(LC.LineSeries, { color, lineWidth: 1, title: narrow() ? '' : 'MA' + n, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: { type: 'price', precision: 0, minMove: 1 }, autoscaleInfoProvider: () => null });
    W.s.qt = K.chart.addSeries(LC.LineSeries, { lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      autoscaleInfoProvider: () => null });
    W.bg = new QBg(); K.candle.attachPrimitive(W.bg); Terrain.attach();
    W.mk = new Badges(); K.candle.attachPrimitive(W.mk);
    K.chart.subscribeCrosshairMove(onMove);
    K.chart.subscribeClick(onClick);
    K.chart.timeScale().subscribeVisibleLogicalRangeChange(r => { if (r && r.from < 30 && K.tf !== 'D' && K.bars.length) loadOlder(); labelsSoon(); });
    W.theme(); drawLines();
  };

  W.theme = () => {
    if (!W.s.cw) return;
    W.s.cw.applyOptions({ color: rgba(cssv('--call'), .75) }); W.s.pw.applyOptions({ color: rgba(cssv('--put'), .75) });
    W.s.pain.applyOptions({ color: rgba(cssv('--accent'), .75), lineStyle: 2 });
    if (W.s.fc) W.s.fc.applyOptions({ color: cssv('--accent') });
    K.chart.applyOptions({ layout: { panes: { separatorColor: cssv('--line') } } });
    if (W.times.length) { setQfr(); setMarkers(); setFlow(); drawLines(); legend(W.hoverT); }
  };

  W.onData = data => {
    if (!W.s.cw) return;
    W.data = data; W.times = data.map(b => b.time); W.tset = new Set(W.times);
    const pts = { cw: [], pw: [], pain: [] }; let prev = null;
    for (const t of W.times) {
      const l = opt.hist ? levelAt(t) : null;
      // 價位改變的那一根把連接線設為透明，只留水平線段，避免換約時出現長長的直線
      for (const k in pts) pts[k].push(!l ? { time: t } : prev && prev[k] !== l[k] ? { time: t, value: l[k], color: 'transparent' } : { time: t, value: l[k] });
      prev = l;
    }
    for (const k in pts) W.s[k].setData(pts[k]);
    if (!qOk()) loadQfr();
    setMa(); setQfr(); setMarkers(); setFlow(); legend(W.hoverT);
  };

  W.onBar = b => {
    if (!W.s.cw || !W.times.length) return;
    const D = W.data, n = D.length, isNew = b.time > W.times[W.times.length - 1];
    if (isNew) D.push(b); else if (D[n - 1].time === b.time) D[n - 1] = b;
    if (opt.ma) for (const [m] of MA) { const v = maAt(D.length - 1, m); if (v != null) { W.s['ma' + m].update({ time: b.time, value: v }); W.last['ma' + m] = v; } }
    if (W.hoverT == null) legend();
    if (!isNew) return;
    W.times.push(b.time); W.tset.add(b.time);
    const l = opt.hist ? levelAt(b.time) : null;
    if (l) for (const k of ['cw', 'pw', 'pain']) W.s[k].update({ time: b.time, value: l[k] });
    const h = on60() ? row60(b.time) : null;
    if (h) for (const [k, i] of [['sh', 3], ['sl', 4]]) if (h[i] != null) { W.s[k].update({ time: b.time, value: h[i], color: W.last[k] === h[i] ? Q60 : 'transparent' }); W.last[k] = h[i]; }
    const r = opt.qfr ? qRow(b.time) : null; // 尚未收完的 K 沿用最後一根已確認的狀態
    if (r) {
      if (opt.qfrRange && r[3] != null) W.s.qh.update({ time: b.time, value: r[3] });
      if (opt.qfrRange && r[4] != null) W.s.ql.update({ time: b.time, value: r[4] });
    }
  };

  W.mergeBars = nb => {
    if (!nb.length) return W.old;
    W.old = W.old.filter(b => b[0] < nb[0][0]);
    return W.old.concat(nb);
  };

  function snap(ts) { const i = lastLE(W.times, bucket(ts)); return i < 0 ? null : W.times[i]; }

  const ALK = { touch: '到價', cross: '越過', back: '收回' };
  function setMarkers() {
    if (!W.mk) return;
    const out = [], rows = famRows();
    if (W.hist && W.times.length) {
      const t0 = W.times[0], call = cssv('--call'), put = cssv('--put'), acc = cssv('--accent'), blue = cssv('--blue'), mut = cssv('--muted');
      if (opt.verdict) {
        const keys = new Set(rows.map(l => l.date + l.code));
        for (const v of W.hist.verdicts) {
          if (!v.touch || !RES[v.result][0] || !keys.has(v.date + v.code) || v.touch < t0) continue;
          const t = snap(v.touch); if (t == null) continue;
          const cw = v.kind === 'cw';
          out.push({ time: t, id: 'v' + v.touch, position: cw ? 'above' : 'below', text: RES[v.result][0],
                     color: v.result === 'held' ? acc : v.result === 'fake' ? blue : (cw ? call : put) });
        }
      }
      if (opt.events) {
        const by = new Map();
        for (const e of W.hist.events) {
          if (!evOn(e) || e.ts < t0) continue;
          const t = snap(e.ts); if (t == null) continue;
          const a = by.get(t) || { n: 0, bias: 0, e }; a.n++; a.bias += e.bias; by.set(t, a);
        }
        for (const [t, a] of by) out.push({ time: t, id: 'e' + t, position: 'below', short: String(a.n),
          color: a.bias > 0 ? cssv('--up') : a.bias < 0 ? cssv('--down') : mut, text: a.n > 1 ? a.n + ' 事件' : EVS[a.e.type.split('_')[0]] || '事件' });
      }
    }
    const Q = opt.qfr ? qOk() : null;
    if (Q && W.tset) {
      const call = cssv('--up'), put = cssv('--down');
      if (opt.qfrBrk) for (const [t, d] of Q.breakouts) if (W.tset.has(t)) {
        const upw = d === 'UP';
        out.push({ time: t, id: 'q' + t, position: upw ? 'below' : 'above', color: upw ? call : put, text: upw ? '↑ 突破' : '↓ 跌破' });
      }
    }
    if (opt.alerts && W.pb && W.times.length) {
      const by = new Map(); // 同一根 K 的提醒合併；標在觸發的那根 5 分 K 上
      for (const a of W.pb.alerts) {
        if (a.ts <= W.times[0]) continue;
        const t = snap(a.ts - 60); if (t != null) by.set(t, [...(by.get(t) || []), a]);
      }
      for (const [t, l] of by) {
        const c = cssv('--blue'), a = l[0];
        out.push({ time: t, id: 'a' + t, position: 'above', color: c, short: l.length > 1 ? String(l.length) : ALK[a.kind][0],
                   text: l.length > 1 ? l.length + ' 則提醒' : ALK[a.kind] + ' ' + fmt(a.price) });
      }
    }
    if (on60()) for (const [t, d] of W.q60.breakouts) { // 標在 60 分 K 收完的那一根小週期 K
      if (t < W.times[0]) continue;
      const x = snap(t + HR - 60); if (x == null) continue;
      out.push({ time: x, id: 's' + t, position: d === 'UP' ? 'below' : 'above', color: Q60, text: d === 'UP' ? '60分 ↑ 突破' : '60分 ↓ 跌破' });
    }
    out.sort((a, b) => a.time - b.time);
    W.mk.set(out);
  }

  /* ---------- 盤中籌碼副圖 ---------- */
  const METRIC = { net: ['多空力道', '口', r => r[5] - r[6]], vol: ['C−P 成交量', '口', r => r[1] - r[2]], prem: ['權利金流向', '萬元', r => (r[3] - r[4]) * 50 / 1e4] };
  function setFlow() {
    const LC = LightweightCharts, rows = W.flow && W.flow.code === S.code ? W.flow.rows : [];
    const on = opt.flow && rows.length > 0;
    if (on && !W.s.fh) {
      W.s.fh = K.chart.addSeries(LC.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false }, 1);
      W.s.fc = K.chart.addSeries(LC.LineSeries, { priceScaleId: 'left', lineWidth: 2, color: cssv('--accent'), priceLineVisible: false,
                                                 lastValueVisible: false, crosshairMarkerVisible: false }, 1);
      fitPanes();
    }
    if (!on) {
      if (W.s.fh) { K.chart.removeSeries(W.s.fh); K.chart.removeSeries(W.s.fc); W.s.fh = W.s.fc = null; }
      W.fmap = new Map(); return;
    }
    const f = METRIC[opt.metric][2], acc = new Map();
    for (const r of rows) { const t = bucket(r[0]); if (W.tset.has(t)) acc.set(t, (acc.get(t) || 0) + f(r)); }
    const call = rgba(cssv('--up'), .6), put = rgba(cssv('--down'), .6), hist = [], cum = [];
    let day = null, c = 0; W.fmap = new Map();
    for (const t of [...acc.keys()].sort((a, b) => a - b)) {
      const v = acc.get(t), d = tdateTs(t);
      if (d !== day) { day = d; c = 0; }
      c += v;
      hist.push({ time: t, value: v, color: v >= 0 ? call : put }); cum.push({ time: t, value: c });
      W.fmap.set(t, [v, c]);
    }
    W.s.fh.setData(hist); W.s.fc.setData(cum);
  }

  /* ---------- 圖例、量測、點選 ---------- */
  function legend(t) {
    const D = W.data || []; if (!D.length) return;
    let i = t == null ? D.length - 1 : lastLE(D, t, 'time'); if (i < 0) i = D.length - 1;
    const b = D[i], pb = D[i - 1], chg = pb ? b.close - pb.close : 0, c = cls(b.close - b.open);
    const eye = (k, name) => `<button class="eye" data-eye="${k}" title="${opt[k] ? '隱藏' : '顯示'}${name}" aria-label="${opt[k] ? '隱藏' : '顯示'}${name}">${opt[k] ? '◉' : '○'}</button>`;
    const ov = (k, v) => `<span class="ov"><i>${k}</i><b class="${c}">${fmt(v)}</b></span>`;
    let h = `<div class="lg main"><span class="nm">台指期近月 · ${K.tf === 'D' ? '日' : K.tf + ' 分'}</span>` +
      `<span class="ohlc">${ov('開', b.open)}${ov('高', b.high)}${ov('低', b.low)}${ov('收', b.close)}<b class="${cls(chg)}">${sgn(chg)}（${sgn(pb ? chg / pb.close * 100 : 0, 2)}%）</b></span>` +
      `<button class="lg-tog" data-tog aria-expanded="${!opt.legMin}" title="${opt.legMin ? '展開' : '收合'}指標圖例" aria-label="${opt.legMin ? '展開' : '收合'}指標圖例">${opt.legMin ? '▾<i> 指標數值</i>' : '▴<i> 收合</i>'}</button></div>`;
    if (opt.legMin) return set('#wsLegend', h);
    h += `<div class="lg ${opt.ma ? '' : 'off'}">${eye('ma', '均線')}<span class="nm">MA</span>` +
      (opt.ma ? MA.map(([n, col]) => { const v = maAt(i, n); return `<span style="color:${col}">${n}<b> ${v == null ? '—' : fmt(v)}</b></span>`; }).join('') : '') + '</div>';
    const s6 = on60() ? row60(b.time) : null;
    if ([1, 5, 15].includes(K.tf)) h += `<div class="lg ${opt.q60 ? '' : 'off'}">${eye('q60', '60 分關鍵價位')}<span class="nm">60 分 QFR</span>` +
      (s6 ? `<b class="${MSC[s6[1]]}">${MSN[s6[1]]}</b><span>方向 <b class="${s6[2] === 1 ? 'up' : 'down'}">${s6[2] === 1 ? '偏多' : '偏空'}</b></span>` +
        (s6[3] != null && s6[4] != null ? `<span><i class="sw" style="background:${Q60}"></i>關鍵低高點 ${fmt(s6[4])}～${fmt(s6[3])}</span>` : '') : '') + '</div>';
    const Q = qOk(), r = Q && qRow(b.time), qs = Q && Q.state, latest = i === D.length - 1;
    h += `<div class="lg ${opt.qfr ? '' : 'off'}">${eye('qfr', ' QFR 趨勢偵測')}<span class="nm">QFR 趨勢偵測</span>` +
      (!opt.qfr ? '' : !Q ? '<span>載入中…</span>' : !r ? '<span>K 棒不足，尚未完成初始化</span>' :
        `<b class="${MSC[r[1]]}">${MSN[r[1]]}</b><span>趨勢方向 <b class="${r[2] === 1 ? 'up' : 'down'}">${r[2] === 1 ? '偏多' : '偏空'}</b></span>` +
        (r[3] != null && r[4] != null ? `<span><i class="sw" style="background:${QCOL}"></i>區間 ${fmt(r[4])}～${fmt(r[3])}</span>` : '') +
        `<span>${['', '未突破', '向上突破', '向下突破'][r[1]]}${latest && qs && qs.breakout_state !== 'NONE' && qs.bars_since_breakout != null ? '・' + brkText(qs) : ''}</span>` +
        `<span>價格位置 ${zoneName(r[5], Q.position_levels)}</span>` + (Q.rev.has(b.time) ? '<span class="acc">逆向穿越</span>' : '')) + '</div>';
    const l = opt.hist ? levelAt(b.time) : null;
    h += `<div class="lg ${opt.hist ? '' : 'off'}">${eye('hist', '歷史集中區')}<span class="nm">選擇權籌碼${l ? ` ${md(l.date)} 盤後・${kindName(l.code)}` : ''}</span>` +
      (l ? `<span class="cc">Call 集中區${fmt(l.cw)}</span><span class="cp">Put 集中區${fmt(l.pw)}</span><span class="acc">最大痛點 ${fmt(l.pain)}</span>` : '') + '</div>';
    const f = W.fmap.get(b.time), m = METRIC[opt.metric];
    h += `<div class="lg ${opt.flow ? '' : 'off'}">${eye('flow', '盤中籌碼副圖')}<span class="nm">盤中籌碼 ${m[0]}</span>` +
      (f ? `<span><b class="${cls(f[0])}">${sgn(f[0])}</b> ${m[1]}</span><span>當日累計 <b class="${cls(f[1])}">${sgn(f[1])}</b></span>` : '') + '</div>';
    set('#wsLegend', h);
  }

  // 滑到哪個價位，就顯示碰到那裡的機率
  function hoverProb(p) {
    const el = $('#wsProb'), v = K.layers.prob && W.m && p && p.point && (p.paneIndex || 0) === 0 ? K.candle.coordinateToPrice(p.point.y) : null;
    el.hidden = v == null || !spaceOk(); if (el.hidden) return;
    el.innerHTML = `${fmt(v)}（${sgn(Math.round(v - W.m.F))} 點）收盤前觸及機率 <b>${pctP(touchP(v, W.m.F))}</b>`;
  }

  function onMove(p) {
    W.hoverT = p && p.time != null ? p.time : null; legend(W.hoverT); hoverLabel(p); hoverProb(p); Terrain.hover(p);
    const tip = $('#wsTip');
    if (W.tool !== 'measure' || !W.anchor || W.anchor.done || !p || !p.point) return;
    const price = K.candle.coordinateToPrice(p.point.y); if (price == null) return;
    const d = price - W.anchor.price, n = p.logical != null && W.anchor.logical != null ? Math.round(p.logical - W.anchor.logical) : null;
    tip.hidden = false;
    tip.innerHTML = `<b class="${cls(d)}">${sgn(d)} 點（${sgn(d / W.anchor.price * 100, 2)}%）</b>${n == null ? '' : ` · ${Math.abs(n)} 根`} · ${fmt(W.anchor.price)} → ${fmt(price)}`;
    tip.style.left = Math.min(p.point.x + 14, $('#tvchart').clientWidth - 260) + 'px'; tip.style.top = Math.max(p.point.y - 34, 4) + 'px';
  }

  function onClick(p) {
    if (!p || !p.point) return;
    const price = K.candle.coordinateToPrice(p.point.y);
    if (W.tool === 'stop' && price != null) { Stop.set(price); setTool(null); sideTab('levels'); $('#wsStop').scrollIntoView({ block: 'nearest' }); return; }
    if (W.tool === 'line' && price != null) {
      W.lines.push(Math.round(price)); save('ws.lines', W.lines); drawLines(); setTool(null); renderUser(); return;
    }
    if (W.tool === 'measure' && price != null) {
      if (!W.anchor) W.anchor = { price, logical: p.logical };
      else if (!W.anchor.done) W.anchor.done = true;
      else setTool(null);
      return;
    }
    const id = p.hoveredObjectId;
    if (typeof id === 'string' && (id[0] === 'e' || id[0] === 'a')) { evFilter(id[0] === 'a' ? 'alert' : 'all'); sideTab('events'); hitEvents(+id.slice(1)); }
    else if (typeof id === 'string' && id[0] === 'v') sideTab('verify');
  }

  function setTool(t) {
    W.tool = W.tool === t ? null : t; W.anchor = null; $('#wsTip').hidden = true;
    $('#wsLine').classList.toggle('on', W.tool === 'line'); $('#wsMeasure').classList.toggle('on', W.tool === 'measure'); $('#wsStopTool').classList.toggle('on', W.tool === 'stop');
    document.querySelector('.ws-chart').classList.toggle('tool', !!W.tool);
  }

  W.tool_ = t => { if (phone()) { W.sheet = false; applySide(); } setTool(t); }; // 手機先收起面板才點得到圖

  /* ---------- 價格標籤：最多 5 個，離現價近的優先，彼此至少隔 21px；其餘滑到線上才顯示 ---------- */
  const GAP = 21, MAXL = 5;
  let labT = 0;
  const labelsSoon = () => { clearTimeout(labT); labT = setTimeout(labels, 80); };
  function labels() {
    if (!K.candle || !W.m || !W.data || !W.data.length) return;
    const F = W.m.F, H = K.chart.panes()[0].getHeight(), Y = p => K.candle.priceToCoordinate(p);
    const all = K.lines.map(l => { const o = l.options(); return { price: o.price, title: o.title, color: o.color, wall: /集中/.test(o.title), obj: l, key: 'axisLabelVisible' }; });
    for (const k of ['sh', 'sl', 'qh', 'ql', 'ma5', 'ma20', 'ma60']) if (W.last[k] != null) {
      const o = W.s[k].options(); if (W.names[k] == null) W.names[k] = o.title;
      all.push({ price: W.last[k], title: W.names[k] || k.toUpperCase(), name: W.names[k], color: o.color, wall: false, obj: W.s[k], key: 'lastValueVisible' });
    }
    const lg = $('#wsLegend').firstElementChild, top = lg ? lg.offsetHeight + 10 : 8; // 圖例第一列底下才放標籤
    const busy = [F, ...W.lines].map(Y).filter(y => y != null).concat(K.count.shown() ? Y(F) + 17 : []), up = [], dn = [];
    let n = 0; W.hid = [];
    for (const c of all.sort((a, b) => b.wall - a.wall || Math.abs(a.price - F) - Math.abs(b.price - F))) {
      const y = Y(c.price), inside = y != null && y > top + 10 && y < H - 10;
      const show = inside && n < MAXL && busy.every(v => Math.abs(v - y) >= GAP);
      if (show) { n++; busy.push(y); } else if (inside) W.hid.push(c);
      else if (c.wall) (c.price > F ? up : dn).push(c);
      if (c.obj.__lab !== show) { c.obj.__lab = show; c.obj.applyOptions(c.name == null ? { [c.key]: show } : { [c.key]: show, title: show ? c.name : '' }); } // 線圖的名稱不會跟著數值一起隱藏
    }
    // 集中區在畫面外時，用邊緣小標籤提示方向與距離
    const chip = (c, a) => `<span class="${a}" style="--c:${c.color}">${a === 'u' ? '↑' : '↓'} ${c.title} ${fmt(c.price)}<small>${sgn(c.price - F)}</small></span>`;
    const near = l => l.sort((a, b) => Math.abs(a.price - F) - Math.abs(b.price - F))[0];
    const e = $('#wsEdge'); e.style.right = K.chart.priceScale('right').width() + probW() + 6 + 'px'; e.style.height = H - top + 'px'; e.style.top = top + 'px';
    set('#wsEdge', (up.length ? chip(near(up), 'u') : '') + (dn.length ? chip(near(dn), 'd') : ''));
  }
  function hoverLabel(p) {
    const el = $('#wsLv'), y = p && p.point && (p.paneIndex || 0) === 0 ? p.point.y : null;
    const c = y == null ? null : (W.hid || []).map(c => ({ c, d: Math.abs(K.candle.priceToCoordinate(c.price) - y) })).filter(v => v.d <= 7).sort((a, b) => a.d - b.d)[0];
    el.hidden = !c; if (!c) return;
    el.textContent = `${c.c.title} ${fmt(c.c.price)}`; el.style.background = c.c.color;
    el.style.top = K.candle.priceToCoordinate(c.c.price) - 10 + 'px'; el.style.right = K.chart.priceScale('right').width() + 6 + 'px';
  }

  function drawLines() {
    if (!K.candle) return;
    W.lineObjs.forEach(l => K.candle.removePriceLine(l));
    W.lineObjs = W.lines.map(p => K.candle.createPriceLine({ price: p, color: cssv('--text'), lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: '自訂' }));
  }
  function renderUser() {
    set('#wsUser', W.lines.map((p, i) => `<button data-i="${i}" title="點一下刪除這條水平線">自訂 ${fmt(p)} ✕</button>`).join(''));
  }

  /* ---------- 往左捲動載入更早的 K 線、跳到指定時間 ---------- */
  function loadOlder() { // 同時間只跑一個請求，重複呼叫共用同一個結果
    if (!W.pending) W.pending = olderOnce().finally(() => { W.pending = null; });
    return W.pending;
  }
  async function olderOnce() {
    if (!W.more || !K.bars.length) return false;
    try {
      const first = K.bars[0][0], j = await (await fetch('/api/kline?before=' + first)).json();
      if (j.error) throw new Error(j.error);
      const add = j.bars.filter(b => b[0] < first);
      W.more = !!j.more && add.length > 0;
      if (!add.length) return false;
      const vr = K.chart.timeScale().getVisibleLogicalRange(), n0 = K.candle.data().length;
      W.old = add.concat(W.old); K.bars = add.concat(K.bars);
      setChartData(false);
      const d = K.candle.data().length - n0; // 前面多了幾根就平移幾根，保留右側留白
      if (vr) K.chart.timeScale().setVisibleLogicalRange({ from: vr.from + d, to: vr.to + d });
      return true;
    } catch (e) { return false; }
  }

  W.goto = async ts => {
    if (S.tab !== 'chart') document.querySelector('#tabs button[data-tab="chart"]').click();
    if (!K.chart) return;
    if (K.tf !== 'D') for (let n = 0; n < 16 && K.bars.length && K.bars[0][0] > ts; n++) if (!await loadOlder()) break;
    const i = Math.max(0, lastLE(W.times, bucket(ts)));
    K.chart.timeScale().setVisibleLogicalRange({ from: i - 90, to: i + 60 });
  };

  /* ---------- 右側面板 ---------- */
  const phone = () => matchMedia('(max-width: 900px)').matches;
  function sideTab(t, open = true) {
    if (!document.querySelector(`.ws-pane[data-s="${t}"]`)) t = 'levels';
    opt.tab = t; keep();
    document.querySelectorAll('#wsTabs button[data-s]').forEach(b => b.classList.toggle('on', b.dataset.s === t));
    document.querySelectorAll('.ws-pane').forEach(p => p.hidden = p.dataset.s !== t);
    if (open) { if (phone()) W.sheet = true; else opt.side = true; }
    applySide(); renderPane();
  }
  W.side = t => sideTab(t);
  const sideOpen = () => phone() ? W.sheet : opt.side;
  function applySide() { document.querySelector('.ws-body').classList.toggle('noside', !sideOpen()); $('#wsSideBtn').classList.toggle('on', !!opt.side); }
  // 籌碼、大戶兩個面板只在打開時才畫；大戶資料一天一次，內容沒變就不重畫
  function renderPane() {
    if (!S.eod || !W.m || !sideOpen()) return;
    if (opt.tab === 'levels') renderInsights(W.m);
    if (opt.tab === 'chips' && opt.chip !== 'flow') renderChips(W.m);
    if (opt.tab === 'chips') { Terrain.card(); Terrain.load(); }
    if (opt.tab === 'inst') {
      const sig = [S.eod.generated, window.Guide && Guide.data ? Guide.data.days.length : 0, $('#wsSide').clientWidth].join('|');
      if (sig !== W.sig.inst) { W.sig.inst = sig; renderInst(); }
    }
  }
  function chipTab(c) {
    opt.chip = c; keep();
    $('#wsChip').querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.c === c));
    document.querySelectorAll('#chips > [data-c]').forEach(d => d.hidden = d.dataset.c !== c);
    renderPane();
  }
  function evFilter(f) {
    W.evFilter = f; $('#wsEvFilter').querySelectorAll('button').forEach(x => x.classList.toggle('on', x.dataset.f === f)); renderSide();
  }
  function hitEvents(t) {
    let first = null;
    document.querySelectorAll('#wsEvents button').forEach(b => { const on = +b.dataset.b === t; b.classList.toggle('hit', on); if (on && !first) first = b; });
    if (first) first.scrollIntoView({ block: 'nearest' });
  }

  const KN = { breakout: '順勢突破', pullback: '順勢拉回', edge: '區間邊緣', fakeout: '假突破' };
  const pct = v => v == null ? '—' : fmt(v * 100, 0) + '%';
  const statLine = s => !s || !s.tested ? '樣本不足' : `測試 ${s.tested} 次・守住 ${pct(s.held / s.tested)}・假突破 ${pct(s.fake / s.tested)}・失守 ${pct(s.broken / s.tested)}`;
  const waiting = () => {
    const st = W.hist && W.hist.state;
    return `<div class="ws-empty">${!W.hist ? '載入歷史資料中…' : st.err ? '歷史資料更新失敗：' + st.err : `首次啟動正在回補歷史資料：${st.phase}${st.total ? `（${st.done}/${st.total}）` : ''}`}</div>`;
  };

  // 合約清單（相當於 TradingView 的觀察清單）
  function renderWatch() {
    const now = Date.now();
    set('#wsWatch', '<table class="wl"><thead><tr><th>合約</th><th>結算</th><th>未平倉</th><th title="Put 未平倉 ÷ Call 未平倉">P/C</th></tr></thead><tbody>' +
      S.eod.contracts.filter(c => Date.parse(c.expiry + 'T13:30:00+08:00') > now - 864e5).map(c => {
        const co = c.strikes.reduce((a, x) => a + x[1], 0), po = c.total_oi - co, pc = co ? po / co : 0;
        return `<tr data-code="${c.code}" class="${c.code === S.code ? 'on' : ''}"><td><b>${c.code}</b><small>${kindName(c.code)}</small></td>` +
          `<td>${md(c.expiry)}</td><td>${fmt(c.total_oi)}</td><td class="${pc > 1 ? 'up' : 'down'}">${fmt(pc * 100, 0)}%</td></tr>`;
      }).join('') + '</tbody></table>');
  }

  const mixText = s => {
    const ms = MSI[s.market_state], bull = s.trend_direction === 'BULL';
    return ms === 2 && !bull ? '多方結構，短期轉弱' : ms === 3 && bull ? '空方結構，短期轉強' : ms === 1 ? `區間震盪，${bull ? '偏多' : '偏空'}` : ms ? MSN[ms] : `趨勢方向${bull ? '偏多' : '偏空'}`;
  };
  // 工具列右側：60 分方向與目前週期的狀態並列
  function renderDir() {
    const one = (n, Q) => { const s = Q && Q.state; return s && s.trend_direction ? `<span>${n} <b class="qb ${MSC[MSI[s.market_state]]}">${mixText(s)}</b></span>` : ''; };
    set('#wsDir', one('60分', W.q60) + (K.tf === 60 ? '' : one(K.tf === 'D' ? '日K' : K.tf + '分', qOk())));
  }

  /* ---------- 今日空間卡片 ---------- */
  function renderSpace(m) {
    const X = S.space, e = spaceOk();
    if (!e) return set('#wsSpace', `<h4>今日空間</h4><p>${S.spaceErr ? '暫時無法估計：' + S.spaceErr : '估計中…'}</p>`);
    const F = m.F, has = X.hi != null, hi = has ? Math.max(X.hi, F) : F, lo = has ? Math.min(X.lo, F) : F, M = X.model;
    const d3 = touchDist(.3) || 0, a = Math.min(lo, F - d3), b = Math.max(hi, F + d3), x = v => ((v - a) / (b - a || 1) * 100).toFixed(1) + '%';
    const row = (k, v, sub) => `<div class="vrow"><span>${k}${sub ? `<small>${sub}</small>` : ''}</span><b>${v}</b></div>`;
    const size = e.pct == null ? '' : e.pct >= 80 ? '比同時刻平常大' : e.pct <= 20 ? '比同時刻平常小' : '和同時刻平常差不多';
    const r10 = v => fmt(Math.round(v / 10) * 10);
    set('#wsSpace', `<h4>今日空間<small>交易日 ${md(X.tdate)}・估到 13:45 收盤</small>${Ev.tag('space')}</h4>` +
      `<div class="sp-big"><b>約 ${r10(e.mid)} 點</b><span>${X.m > 0 ? '從現在起還可能走的全距' : '整個交易日可能走的全距'}<small>常見範圍 ${r10(e.low)}～${r10(e.high)} 點</small></span></div>` +
      `<div class="sp-bar" role="img" aria-label="已走區間 ${fmt(lo)} 到 ${fmt(hi)}，現價 ${fmt(F)}"><i class="rg" style="left:${x(lo)};width:calc(${x(hi)} - ${x(lo)})"></i><i class="px" style="left:${x(F)}"></i></div>` +
      `<div class="bf-ends"><span>${fmt(a)}</span><span>現價 ${fmt(F)}</span><span>${fmt(b)}</span></div>` +
      `<p class="sp-cap">深色＝已走區間；淺色兩端延伸到觸及機率 30% 的價位。</p>` +
      (has ? row('已走全距', `${fmt(hi - lo)} 點`, `${fmt(lo)}～${fmt(hi)}${size ? '・' + size : ''}`) +
        row(`再創新高（過 ${fmt(hi)}）`, pctP(touchP(hi, F))) + row(`再創新低（破 ${fmt(lo)}）`, pctP(touchP(lo, F))) : '') +
      (X.iv_old ? `<p class="acc">波動率資料日是 ${md(X.iv_date)}，盤後資料還沒更新，估計會偏舊。</p>` : '') +
      `<details class="sp-det"><summary>這個機率準不準？</summary><p>用 ${M.from.slice(0, 7)} 起的資料估計，再拿沒看過的 ${M.test_from.slice(0, 7)}～${M.to.slice(0, 7)}（${fmt(M.test_days)} 個交易日）驗證，預測和實際平均差 ${fmt(M.error * 100, 1)} 個百分點；實際全距有 ${fmt(M.cover * 100)}% 落在「常見範圍」內。</p>` +
      `<table class="sp-cal"><tr><th>預測</th>${M.calibration.filter((_, i) => i % 2 === 0 || i === 9).map(c => `<td>${fmt(c[0] * 100)}%</td>`).join('')}</tr><tr><th>實際</th>${M.calibration.filter((_, i) => i % 2 === 0 || i === 9).map(c => `<td>${fmt(c[1] * 100)}%</td>`).join('')}</tr></table>` +
      `<p>隱含波動率 ${fmt(X.iv * 100, 1)}%（${md(X.iv_date)} 盤後）。只估幅度，不判斷漲跌；重大消息當天可能低估。</p></details>`);
  }

  // 白話解讀：把位置、方向、盤中力道、結算各講一句
  function renderBrief(m) {
    const F = m.F, cw = m.callWall.k, pw = m.putWall.k, rows = [];
    const EVK = { 位置: 'wall', 方向: 'qfr', 短線: 'qfr', 盤中: 'flow' };
    const add = (k, c, main, sub) => rows.push(`<div class="bf-row ${c}"><span class="k">${k}</span><span>${main}${sub ? `<small>${sub}</small>` : ''}${EVK[k] ? Ev.tag(EVK[k]) : ''}</span></div>`);
    const far = `Put 集中區 <b>${fmt(pw)}</b>、Call 集中區 <b>${fmt(cw)}</b>`, tp = k => spaceOk() ? `，觸及機率 ${pctP(touchP(k, F))}` : '';
    if (F > cw) add('位置', '', `現價 <b>${fmt(F)}</b> 已越過 Call 集中區 <b>${fmt(cw)}</b>，高出 ${fmt(F - cw)} 點`, '部位是出場還是增加，要等盤後未平倉公布才看得出來。');
    else if (F < pw) add('位置', '', `現價 <b>${fmt(F)}</b> 已越過 Put 集中區 <b>${fmt(pw)}</b>，低了 ${fmt(pw - F)} 點`, '部位是出場還是增加，要等盤後未平倉公布才看得出來。');
    else add('位置', '', far, `離 Put 集中區 ${fmt(F - pw)} 點${tp(pw)}；離 Call 集中區 ${fmt(cw - F)} 點${tp(cw)}。部位多不代表擋得住。`);
    const say = (k, s, name) => {
      if (!s || !s.trend_direction) return;
      const ms = MSI[s.market_state];
      add(k, ms === 2 ? 'bull' : ms === 3 ? 'bear' : '', `${name}：<b>${mixText(s)}</b>`,
        (s.breakout_state === 'NONE' ? (s.range_high != null && s.range_low != null ? `關鍵低高點 ${fmt(s.range_low)}～${fmt(s.range_high)}（寬 ${fmt(s.range_width_pct, 1)}%）。` : '')
          : `${BRKN[s.breakout_state]}，${brkText(s)}。`) + (s.price_position_zone === 'OVER_LEVEL_3' ? '價格位置已進入最高區間，乖離偏大。' : ''));
    };
    say('方向', W.q60 && W.q60.state, 'QFR 60 分');
    if (K.tf !== 60) say('短線', qOk() && qOk().state, `QFR ${tfName().replace(' K', '')}`);
    const Fl = W.flow && W.flow.code === S.code && W.flow.strikes.length ? W.flow : null;
    if (Fl) {
      const net = Fl.strikes.reduce((a, r) => a + (r[1] === 'C' ? r[4] : -r[4]), 0), vol = Fl.strikes.reduce((a, r) => a + r[2], 0);
      const cur = S.tick && S.tick.mkt ? S.tick.mkt.tdate : null, old = cur && Fl.tdate !== cur;
      add('盤中', '', old ? `本交易日還沒有選擇權成交資料，最近一筆是 ${md(Fl.tdate)}` : vol < 1000 ? `選擇權成交只有 ${fmt(vol)} 口，力道還看不出來` :
        `選擇權推估主動買盤偏${net > 0 ? ' Call' : net < 0 ? ' Put' : '中性'}，力道 <b>${sgn(net)}</b> 口`, old || vol < 1000 ? '' : '和價格同步變動，不能預測下一段；由成交價推估。');
    }
    if (m.days > 0) add('結算', '', `${md(m.c.expiry)} 13:30 結算（${m.days >= 1 ? fmt(m.days, 1) + ' 天' : fmt(m.days * 24, 1) + ' 小時'}後）`, S.tick && S.tick.mkt && S.tick.mkt.holiday ? `今日休市，${hm(S.tick.mkt.next)} 開盤。` : '');
    set('#wsBrief', `<h4>現在怎麼看<small>${S.code}・資料整理，非投資建議</small></h4>${rows.join('')}<p class="note">五年回測中，QFR 突破搭配部位集中區的規則沒有通過驗證；以上只描述現況。</p>`);
  }

  function renderSide() {
    renderUser(); renderWatch(); if (W.m) { Handoff.render(); renderSpace(W.m); Stop.render(); renderBrief(W.m); } renderQfr(); renderDir(); renderPane(); renderTrack();
    if (!W.hist || !W.hist.state.ready) { const w = waiting(); set('#wsNow', w); if (W.evFilter !== 'alert') set('#wsEvents', w); set('#wsVerdicts', w); set('#wsVerSum', ''); renderFlow(); return; }
    const H = W.hist, sfx = S.code.length === 6 ? 'M' : 'W';
    // 價位：本盤驗證＋同類集中區歷史表現
    const mine = H.verdicts.filter(v => v.code === S.code), last = mine.length ? mine[mine.length - 1].date : null;
    const cur = mine.filter(v => v.date === last);
    let h = '';
    if (cur.length) {
      const live = !cur[0].final;
      h += `<h4>${live ? '本盤驗證（進行中）' : '最近一次驗證'}・${md(last)} 盤後集中區 → ${md(cur[0].ndate)}</h4>` +
        cur.map(v => `<div class="vrow"><span>${{ cw: 'Call 集中區', pw: 'Put 集中區', pain: '最大痛點' }[v.kind]} <b>${fmt(v.level)}</b> <small>起始距離 ${fmt(v.dist0)} 點</small></span>` +
          `<span class="vb ${v.result}">${live ? LIVE[v.result] : RES[v.result][1]}</span></div>`).join('');
    } else h += `<p>${S.code} 不在驗證範圍：目前只驗證最近結算的合約與月選。</p>`;
    h += `<h4 style="margin-top:12px">同類集中區歷史表現・近 ${H.params.days} 天${S.code.length === 6 ? '月選' : '週選'}</h4>` +
      `<div class="vrow"><span>Call 集中區</span><small>${statLine(H.stats.by['cw' + sfx])}</small></div>` +
      `<div class="vrow"><span>Put 集中區</span><small>${statLine(H.stats.by['pw' + sfx])}</small></div>`;
    set('#wsNow', h);

    // 事件
    famRows();
    if (W.evFilter !== 'alert') {
    const evs = H.events.filter(e => W.evFilter === 'all' || e.src === W.evFilter).slice(-250).reverse();
    set('#wsEvents', evs.length ? evs.map(e => `<button data-ts="${e.ts}" data-b="${snap(e.ts)}">` +
      `<span class="h"><span>${hm(e.ts)}</span><span class="vb">${e.src === 'live' ? '盤中' : '盤後'}・${evName(e)}</span>${e.code === 'TX' ? '' : `<span>${e.code}</span>`}</span>` +
      `<span class="t ${e.bias > 0 ? 'bull' : e.bias < 0 ? 'bear' : ''}">${e.title}</span><span class="d">${e.detail}</span></button>`).join('')
      : '<div class="ws-empty">目前沒有符合的事件。盤中訊號會在交易時段由採集器即時產生。</div>');
    }

    // 驗證
    const rows = famRows(), vmap = new Map(H.verdicts.map(v => [v.date + v.code + v.kind, v]));
    set('#wsVerSum', `<h4>${famName()}合約・近 ${H.params.days} 天</h4>` +
      `<div class="vrow"><span>Call 集中區</span><small>${statLine(H.stats.by['cw' + sfx])}</small></div>` +
      `<div class="vrow"><span>Put 集中區</span><small>${statLine(H.stats.by['pw' + sfx])}</small></div>` +
      `<div class="vrow"><span>最大痛點</span><small>隔日往痛點靠近 ${pct(H.pain.rate)}（${H.pain.n} 次）</small></div>` +
      `<button class="btn ghost" id="wsToStats">看完整驗證統計</button>`);
    const item = (v, name) => v ? `<span>${name} ${fmt(v.level)} <b class="vb ${v.result}">${v.final ? RES[v.result][1] : LIVE[v.result]}</b></span>` : '<span></span>';
    set('#wsVerdicts', rows.slice().reverse().slice(0, 90).map(l => {
      const c = vmap.get(l.date + l.code + 'cw'), p = vmap.get(l.date + l.code + 'pw'); if (!c && !p) return '';
      const ts = (c && c.touch) || (p && p.touch) || l.from;
      return `<button data-ts="${ts}"><span class="h"><span>${md(l.date)} 盤後 → ${md((c || p).ndate)}</span><span>${kindName(l.code)} ${l.code}</span><span>期貨 ${fmt(l.F)}</span></span>` +
        `<span class="vd">${item(c, 'Call')}${item(p, 'Put')}</span></button>`;
    }).join('') || '<div class="ws-empty">尚無驗證紀錄（需要歷史分 K 資料）。</div>');
    renderFlow();
  }

  /* ---------- 盤中價位提醒：狀態、清單、提示音 ---------- */
  const ALS = { far: '', near: '接近', touch: '已到價', cross: '已越過', back: '已收回' };
  const TGS = { sent: 'Telegram 已送', pending: '送出中', sending: '送出中', late: '逾時未送', failed: 'Telegram 失敗', unknown: '不確定是否送達' };
  function renderTrack() {
    const P = W.pb;
    if (!P) return set('#wsTrack', '<p>讀取盤中追蹤狀態…</p>');
    const F = W.m && W.m.F || P.close;
    let h = `<h4>盤中追蹤${P.ndate ? `・交易日 ${md(P.ndate)}・${P.code}` : ''}</h4>` +
      `<p>${P.phase}${P.last_bar && !P.over ? `，判斷到 ${hm(P.last_bar)} 收完的 5 分 K` : ''}。</p>`;
    if (P.err) h += '<p class="acc">追蹤程式發生錯誤，會自動重試。</p>';
    if (P.levels && !P.over) h += P.levels.map(l => `<div class="vrow"><span>${l.name} <b>${fmt(l.price)}</b>${F ? ` <small>${sgn(l.price - F)} 點</small>` : ''}</span>` +
      `<span class="vb ${l.status === 'far' ? '' : 'al'}">${ALS[l.status] || '未到'}</span></div>`).join('');
    if (P.setups) h += `<p>另有 ${P.setups} 筆劇本觸發已存檔。劇本未通過驗證，只留紀錄，不發提醒。</p>`;
    set('#wsTrack', h);
    set('#wsTg', P.telegram ? 'Telegram：已設定' : 'Telegram：未設定（見「名詞與說明」）');
    if (W.evFilter === 'alert') set('#wsEvents', P.alerts.map(a => `<button data-ts="${a.ts - 60}" data-b="${snap(a.ts - 60)}"><span class="h"><span>${hm(a.ts)}</span><span class="vb al">${ALK[a.kind]}</span>` +
      `${a.late ? '<span>事後補記</span>' : TGS[a.tg] ? `<span>${TGS[a.tg]}</span>` : ''}</span><span class="t">${a.title}</span><span class="d">${a.detail}</span></button>`).join('') ||
      '<div class="ws-empty">還沒有提醒。交易時段每根 5 分 K 收完後檢查一次。</div>');
  }
  let audio = null;
  function beep() {
    if (!audio || audio.state !== 'running') return false;
    for (const [f, d] of [[880, 0], [1175, .18]]) {
      const o = audio.createOscillator(), g = audio.createGain(), t = audio.currentTime + d;
      o.frequency.value = f; g.gain.setValueAtTime(.0001, t); g.gain.exponentialRampToValueAtTime(.25, t + .02); g.gain.exponentialRampToValueAtTime(.0001, t + .16);
      o.connect(g).connect(audio.destination); o.start(t); o.stop(t + .17);
    }
    return true;
  }
  const soundOn = () => load('ws.sound') === true;
  function unlock() { // 瀏覽器規定要先有點按才能發聲
    if (!soundOn()) return;
    try { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume().then(paintSound); } catch (e) {}
  }
  function paintSound() {
    const b = $('#wsSound'), on = soundOn(), ok = audio && audio.state === 'running';
    b.textContent = !on ? '開啟提示音' : ok ? '提示音：開' : '提示音：點一下頁面即可啟用';
    b.setAttribute('aria-pressed', on); b.classList.toggle('on', on);
  }
  let toastT = 0;
  function toast(list) {
    const el = $('#toast');
    el.innerHTML = list.slice(0, 4).map(a => `<b>${a.title}</b><small>${hm(a.ts)}・${a.detail}</small>`).join('');
    el.hidden = false; clearTimeout(toastT); toastT = setTimeout(() => { el.hidden = true; }, 12000);
  }
  let pbBusy = false;
  async function loadPb() { // 分頁在背景也要跑，提示音才有用
    if (pbBusy) return;
    pbBusy = true;
    try {
      const j = await (await fetch('/api/playbook')).json();
      if (j.error) throw new Error(j.error);
      const old = W.pb ? W.pb.alerts.length + ':' + (W.pb.alerts[0] || {}).id : '';
      W.pb = j;
      // 已看過的最大編號存在瀏覽器：重新整理或開多個分頁都不會重複響
      const top = j.alerts.reduce((m, a) => Math.max(m, a.id), 0), seen = load('ws.alSeen') || 0;
      const fresh = j.alerts.filter(a => a.id > seen && !a.late && j.now - a.ts < 600);
      if (top !== seen) save('ws.alSeen', top);
      if (fresh.length) { toast(fresh); if (soundOn()) beep(); }
      if (old !== j.alerts.length + ':' + (j.alerts[0] || {}).id && K.chart) setMarkers();
      renderTrack();
    } catch (e) { /* 下一輪再試 */ } finally { pbBusy = false; }
  }

  function renderFlow() {
    const F = W.flow && W.flow.code === S.code ? W.flow : null;
    if (!F || !F.strikes.length) {
      set('#wsFlowSum', `<p>${F ? `${S.code} 尚無盤中成交紀錄。` : '載入盤中籌碼中…'}交易時段每分鐘記錄各履約價成交，收盤後以逐筆成交回補。</p>`);
      return set('#wsFlowTable', '');
    }
    const sum = (cp, i) => F.strikes.reduce((a, r) => a + (r[1] === cp ? r[i] : 0), 0);
    const cv = sum('C', 2), pv = sum('P', 2), cn = sum('C', 4), pn = sum('P', 4), m = W.m;
    set('#wsFlowSum', `<h4>${S.code}・交易日 ${md(F.tdate)}・${F.src === 'snap' ? '逐筆成交＋當盤每分鐘快照' : '逐筆成交'}</h4>` +
      `<div class="vrow"><span>Call 成交 <b>${fmt(cv)}</b> 口</span><small>推估淨主動買 <b class="${cls(cn)}">${sgn(cn)}</b></small></div>` +
      `<div class="vrow"><span>Put 成交 <b>${fmt(pv)}</b> 口</span><small>推估淨主動買 <b class="${cls(pn)}">${sgn(pn)}</b></small></div>` +
      `<div class="vrow"><span>多空力道（Call − Put 淨主動買）</span><b class="${cls(cn - pn)}">${sgn(cn - pn)}</b></div>` +
      `<p style="margin-top:8px">交易所不公布盤中未平倉與內外盤。主動方向是由每分鐘最後成交價的漲跌推估的近似值；這些成交是新倉還是平倉，要等盤後未平倉公布才能確認。</p>`);
    const top = F.strikes.slice().sort((a, b) => b[2] - a[2]).slice(0, 16), max = top[0][2] || 1;
    set('#wsFlowTable', `<table class="ws-ftable"><thead><tr><th>成交熱區</th><th>成交量</th><th>均價</th><th>推估淨主動買</th></tr></thead><tbody>` +
      top.map(r => {
        const c = r[1] === 'C', wall = m && (c ? r[0] === m.callWall.k : r[0] === m.putWall.k);
        return `<tr><td><i class="bar" style="width:${Math.max(3, r[2] / max * 46)}px;background:var(${c ? '--call' : '--put'})"></i>` +
          `<b class="${c ? 'cc' : 'cp'}">${c ? 'Call' : 'Put'} ${fmt(r[0])}</b>${wall ? ' <span class="vb">集中區</span>' : ''}</td>` +
          `<td>${fmt(r[2])}</td><td>${fmt(r[2] ? r[3] / r[2] : 0, 1)}</td><td class="${cls(r[4])}">${sgn(r[4])}</td></tr>`;
      }).join('') + '</tbody></table>');
  }

  W.render = m => {
    W.m = m;
    if (W.code !== S.code) {
      W.code = S.code; loadFlow(); Terrain.load();
      if (K.chart && W.times.length) W.onData(chartBars(false));
    }
    renderSide(); labelsSoon();
  };

  /* ---------- 驗證統計頁 ---------- */
  W.renderVerify = () => {
    if (!W.hist) { loadHist(); return set('#vGroups', waiting()); }
    if (!W.hist.state.ready) return set('#vGroups', waiting());
    const H = W.hist, G = H.stats.groups, all = G[0].rows[0], kind = G[1].rows, P = H.params;
    const kp = (l, v, s, c = '') => `<div class="kpi"><div class="l">${window.Guide ? Guide.h(l) : l}</div><div class="v ${c}">${v}</div><div class="s">${s}</div></div>`;
    set('#vKpis', kp('集中區守住率', pct(all.rate), `被測試 ${all.tested} 次中守住 ${all.held} 次`, 'acc') +
      kp('被測試比例', pct(all.n ? all.tested / all.n : null), `${all.n} 個集中區樣本`) +
      kp('Call 集中區守住率', pct(kind[0].rate), `測試 ${kind[0].tested} 次`, 'cc') + kp('Put 集中區守住率', pct(kind[1].rate), `測試 ${kind[1].tested} 次`, 'cp') +
      kp('假突破比例', pct(all.tested ? all.fake / all.tested : null), '穿越後收盤拉回') + kp('隔日往痛點靠近', pct(H.pain.rate), `${H.pain.n} 次`));
    const dates = H.levels.map(l => l.date);
    set('#vAsof', dates.length ? `${dates[0]} ～ ${dates[dates.length - 1]}・最近結算合約與月選` : '');
    set('#vRule', `每個交易日盤後取得集中區後，用下一個夜盤加日盤（15:00 到隔日 13:45，結算日到 13:30）的台指期 1 分 K 評分。` +
      `<b>觸及</b>＝價格進到集中區 ${fmt(P.touch * 100, 1)}% 或近 10 日平均振幅的 ${fmt(P.atr_touch * 100)}% 以內（取較大者）；` +
      `<b>守住</b>＝觸及後最大穿越不超過 ${fmt(P.brk * 100, 1)}% 或振幅的 ${fmt(P.atr_brk * 100)}%，且收盤沒有越過；` +
      `<b>假突破</b>＝穿越超過容許值但收盤回到原側；<b>失守</b>＝收盤越過集中區；沒有觸及的算<b>未測試</b>，不列入守住率。` +
      `樣本數少的分組只能當參考，不代表未來表現。`);
    set('#vGroups', '<div class="vgrid">' + G.slice(1).map(g => `<div class="card"><h2>${g.name}</h2><table class="vtable"><thead><tr><th></th><th>樣本</th><th>測試</th><th>守住率</th><th>假突破</th><th>失守</th><th>平均反彈</th></tr></thead><tbody>` +
      g.rows.map(r => `<tr><td>${r.label}</td><td>${r.n}</td><td>${r.tested}</td><td><span class="vrate"><i style="width:${(r.rate || 0) * 100}%"></i></span>${pct(r.rate)}</td>` +
        `<td>${r.fake}</td><td>${r.broken}</td><td>${r.bounce == null ? '—' : fmt(r.bounce) + ' 點'}</td></tr>`).join('') + '</tbody></table></div>').join('') + '</div>');
    const vs = H.verdicts.filter(v => v.kind !== 'pain' && v.result !== 'untested' && v.result !== 'na').reverse().slice(0, 300);
    set('#vTable', '<thead><tr><th>集中區日 → 驗證日</th><th>合約</th><th>集中區</th><th>起始距離</th><th>結果</th><th>最大穿越</th><th>觸及後反彈</th><th>收盤</th></tr></thead><tbody>' +
      vs.map(v => `<tr data-ts="${v.touch}"><td>${md(v.date)} → ${md(v.ndate)}</td><td>${kindName(v.code)} ${v.code}</td>` +
        `<td class="${v.kind === 'cw' ? 'cc' : 'cp'}">${v.kind === 'cw' ? 'Call' : 'Put'} ${fmt(v.level)}</td><td>${fmt(v.dist0)}</td>` +
        `<td><span class="vb ${v.result}">${v.final ? RES[v.result][1] : LIVE[v.result]}</span></td><td>${fmt(Math.max(0, v.pen))}</td><td>${fmt(v.bounce)}</td><td>${fmt(v.close)}</td></tr>`).join('') + '</tbody>');
  };

  /* ---------- 每週檢討 ---------- */
  const monday = d => { const t = new Date(d + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() - (t.getUTCDay() + 6) % 7); return t.toISOString().slice(0, 10); };
  const OUT = { TARGET: '達標', STOPPED: '失效', TIMEOUT: '收盤出場' };
  const RVV = { none: '尚無紀錄', few: '累積中', nobt: '無可比回測', same: '和回測沒有明顯差別', below: '低於回測範圍', above: '高於回測範圍' };
  const pc3 = v => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(3) + '%';
  let rvBusy = false, rvAt = 0;
  async function loadReview() {
    if (rvBusy || document.hidden || S.tab !== 'review' || Date.now() - rvAt < 20000) return;
    rvBusy = true; rvAt = Date.now();
    try {
      const j = await (await fetch('/api/review')).json();
      if (j.error) throw new Error(j.error);
      W.rv = j; W.rvErr = false;
    } catch (e) { W.rvErr = true; } finally { rvBusy = false; }
    if (S.tab === 'review') W.renderReview();
  }
  W.renderReview = () => {
    loadReview();
    const R = W.rv;
    if (!R) return set('#rvKpis', `<p class="note">${W.rvErr ? '檢討資料載入失敗，稍後會自動重試。' : '載入檢討資料中…'}</p>`);
    const weeks = [...new Set(R.days.map(d => monday(d.ndate)))].sort().reverse();
    if (!weeks.includes(W.rvWeek)) W.rvWeek = weeks[0];
    const end = w => { const t = new Date(w + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() + 4); return t.toISOString().slice(0, 10); };
    set('#rvWeek', weeks.map(w => `<option value="${w}"${w === W.rvWeek ? ' selected' : ''}>${w.slice(0, 4)}/${md(w)} ～ ${md(end(w))}</option>`).join(''));
    const D = R.days.filter(d => monday(d.ndate) === W.rvWeek), closed = D.filter(d => !d.open), T = D.flatMap(d => d.trades), L = T.filter(t => t.live);
    const add = (a, f) => a.reduce((s, x) => s + f(x), 0), an = add(D, d => d.alerts.n), ao = add(D, d => d.alerts.ontime);
    const bars = add(D, d => d.bars), ok = add(D, d => d.ontime), pts = add(L, t => t.points), sent = add(D, d => d.alerts.sent), fail = add(D, d => d.alerts.failed);
    const kp = (l, v, s) => `<div class="kpi"><div class="l">${l}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;
    set('#rvKpis', kp('連續完整天數', `${R.streak} / ${R.target}`, `最長 ${R.best} 天・不分週次`) +
      kp('本週完整交易日', `${closed.filter(d => d.complete).length} / ${closed.length}`, D.length > closed.length ? '另有 1 天進行中' : '已收盤的交易日') +
      kp('即時判斷率', bars ? fmt(ok / bars * 100, 1) + '%' : '—', `${fmt(bars)} 根 5 分 K 中 ${fmt(ok)} 根`) +
      kp('價位提醒', `${an} 則`, `即時 ${ao} 則・Telegram 送達 ${sent}${fail ? `、未確認 ${fail}` : ''}`) +
      kp('即時劇本', `${L.length} 筆`, L.length ? `扣成本後合計 ${sgn(Math.round(pts))} 點` : '本週沒有即時觸發並出場的劇本'));
    set('#rvSpan', '交易日從前一天 16:00 夜盤算到當天日盤收盤');
    set('#rvDays', '<thead><tr><th>交易日</th><th>合約</th><th>狀態</th><th>即時／已判斷</th><th>應有</th><th>價位提醒</th><th>提醒延遲</th><th>劇本</th><th>與重算比對</th></tr></thead><tbody>' +
      D.slice().reverse().map(d => {
        const gap = d.expect - d.bars, why = d.ontime < d.bars ? `${d.bars - d.ontime} 根未即時` : `缺 ${gap} 根`;
        return `<tr><td>${md(d.ndate)}</td><td>${d.code}</td><td><span class="vb ${d.open ? 'al' : d.complete ? 'held' : 'broken'}">${d.open ? '進行中' : d.complete ? '完整' : why}</span></td>` +
          `<td>${d.ontime} / ${d.bars}</td><td>${d.expect}</td><td>${d.alerts.n}</td><td>${d.alerts.lag == null ? '—' : d.alerts.lag + ' 秒'}</td><td>${d.open ? '收盤後結算' : d.trades.length}</td>` +
          `<td>${d.open ? '—' : d.diff.length ? `${d.diff.length} 處不同` : '一致'}</td></tr>`;
      }).join('') + '</tbody>');
    const df = D.filter(d => d.diff.length);
    set('#rvDiff', df.length ? `<ul class="rv-diff">${df.map(d => `<li><b>${md(d.ndate)}</b> ${d.diff.join('；')}</li>`).join('')}</ul>` : '');
    set('#rvTrades', T.length ? '<thead><tr><th>觸發時間</th><th>劇本</th><th>紀錄</th><th>進場</th><th>出場</th><th>結果</th><th>淨點數</th><th>淨報酬</th><th>對照組</th></tr></thead><tbody>' +
      T.slice().sort((a, b) => b.trigger_ts - a.trigger_ts).map(t => `<tr data-ts="${t.trigger_ts - 60}"><td>${hm(t.trigger_ts)}</td><td>${KN[t.kind]}${t.side > 0 ? '做多' : '做空'}</td>` +
        `<td>${t.live ? '即時' : '事後補算'}</td><td>${fmt(t.entry)}</td><td>${fmt(t.exit)}</td><td>${OUT[t.outcome] || t.outcome}</td><td>${sgn(Math.round(t.points))}</td><td>${pc3(t.pct)}</td><td>${pc3(t.ctl)}</td></tr>`).join('') + '</tbody>'
      : '<tbody><tr><td>本週沒有已出場的劇本。</td></tr></tbody>');
    const B = R.backtest, p0 = v => v == null ? '—' : fmt(v * 100, 1) + '%';
    set('#rvBt', B ? `累計全部前向紀錄・回測 ${B.from} ～ ${B.to}` : '這台電腦沒有回測結果檔');
    set('#rvRows', '<thead><tr><th>劇本</th><th>前向筆數</th><th>前向勝率</th><th>前向淨報酬</th><th>前向對照組</th><th>回測筆數</th><th>回測勝率</th><th>回測淨報酬</th><th>回測對照組</th><th>回測同筆數範圍</th><th>判讀</th></tr></thead><tbody>' +
      R.rows.map((r, i) => `<tr${i === R.rows.length - 1 ? ' class="rv-sum"' : ''}><td>${r.name}</td><td>${r.n}</td><td>${p0(r.win)}</td><td>${pc3(r.pct)}</td><td>${pc3(r.ctl)}</td>` +
        `<td>${r.bt_n}</td><td>${p0(r.bt_win)}</td><td>${pc3(r.bt_pct)}</td><td>${pc3(r.bt_ctl)}</td><td>${r.range ? `${pc3(r.range[0])} ～ ${pc3(r.range[1])}` : '—'}</td><td>${RVV[r.verdict]}</td></tr>`).join('') + '</tbody>');
    set('#rvNote', `${R.snapshot ? `這裡是 ${R.snapshot} 部署時的紀錄快照，之後的前向紀錄只存在執行追蹤程式的主機上。` : ''}每組滿 ${R.min_n} 筆才下判讀。八組劇本在回測中都沒有通過驗證，這張表用來檢查前向表現有沒有偏離回測，不是買賣建議。報酬已扣手續費、期交稅與滑價；前向對照組用前 30 個交易日同一時刻進場，回測對照組用前後各 30 個交易日。`);
  };

  /* ---------- 資料載入 ---------- */
  let histBusy = false, flowBusy = false, histN = 0, qBusy = false;
  async function loadQfr() {
    if (qBusy || document.hidden || S.tab !== 'chart') return;
    qBusy = true; const tf = String(K.tf);
    try {
      const j = await (await fetch('/api/qfr?tf=' + tf)).json();
      if (j.error) throw new Error(j.error);
      j.tf = tf; j.times = j.bars.map(b => b[0]); j.rev = new Set(j.reverse_cross || []); j.line = j.trend_line ? new Map(j.trend_line) : null;
      if (tf === String(K.tf)) {
        W.qfr = j;
        if (K.chart && W.times.length) { setQfr(); setMarkers(); legend(W.hoverT); }
        if (W.m) renderBrief(W.m);
        renderQfr(); renderDir(); labelsSoon();
      }
    } catch (e) { /* 下一輪再試 */ } finally { qBusy = false; }
    if (tf !== String(K.tf)) loadQfr();
  }
  let q6Busy = false;
  async function loadQ60() { // 60 分方向：頁首、解讀與小週期疊圖共用
    if (q6Busy || document.hidden || S.tab !== 'chart') return;
    q6Busy = true;
    try {
      const j = await (await fetch('/api/qfr?tf=60')).json();
      if (j.error) throw new Error(j.error);
      j.times = j.bars.map(b => b[0]); W.q60 = j;
      if (K.chart && W.times.length) { set60(); setMarkers(); legend(W.hoverT); labelsSoon(); }
      renderDir(); if (W.m) renderBrief(W.m);
    } catch (e) { /* 下一輪再試 */ } finally { q6Busy = false; }
  }
  async function loadHist() {
    if (histBusy || document.hidden || !(S.tab === 'chart' || S.tab === 'verify')) return;
    histBusy = true;
    try {
      const j = await (await fetch('/api/history')).json();
      if (j.error) throw new Error(j.error);
      const sig = j.levels.length + '|' + j.verdicts.length + '|' + j.events.length + '|' + j.state.ts + '|' + j.state.phase + j.state.done;
      if (sig !== W.sig.hist) {
        W.sig.hist = sig; j.n = ++histN; W.hist = j;
        if (K.chart && W.times.length && S.eod) W.onData(chartBars(false));
        if (S.eod) render();
      }
    } catch (e) { /* 下一輪再試 */ } finally { histBusy = false; }
    if (!W.hist || !W.hist.state.ready) setTimeout(loadHist, 5000);
  }
  async function loadFlow() {
    if (flowBusy || document.hidden || S.tab !== 'chart' || !S.code) return;
    flowBusy = true; const code = S.code;
    try {
      const j = await (await fetch('/api/flow?contract=' + code)).json();
      if (j.error) throw new Error(j.error);
      if (code === S.code) { W.flow = j; if (W.times.length) { setFlow(); legend(); } renderFlow(); }
    } catch (e) { /* 下一輪再試 */ } finally { flowBusy = false; }
    if (code !== S.code) loadFlow();
  }

  document.addEventListener('DOMContentLoaded', () => {
    const body = document.body, sync = () => body.classList.toggle('ws-on', S.tab === 'chart');
    sync();
    // 圖表若在分頁隱藏時建立，副圖高度會被放大；切回走勢圖時把比例拉回來
    const fixPane = () => { const p = K.chart && K.chart.panes()[1], h = $('#tvchart').clientHeight; if (p && h && (p.getHeight() > h * .4 || p.getHeight() < 60)) fitPanes(); };
    $('#tabs').addEventListener('click', () => { sync(); loadHist(); loadFlow(); loadQfr(); loadQ60(); });
    new ResizeObserver(() => { setTimeout(fixPane, 60); labelsSoon(); }).observe($('#tvchart'));
    const menu = $('#wsMenu'), btn = $('#wsIndBtn');
    btn.onclick = e => { e.stopPropagation(); menu.hidden = !menu.hidden; btn.setAttribute('aria-expanded', String(!menu.hidden)); };
    document.addEventListener('click', e => { if (!menu.hidden && !menu.contains(e.target)) { menu.hidden = true; btn.setAttribute('aria-expanded', 'false'); } });
    const paint = () => {
      document.querySelectorAll('#wsLayers button, #wsFlow button[data-o], #wsQfr button, #wsTerrain button[data-o]').forEach(b => b.classList.toggle('on', !!opt[b.dataset.o]));
      document.querySelectorAll('#wsFlow button[data-m]').forEach(b => b.classList.toggle('on', opt.metric === b.dataset.m));
      document.querySelectorAll('#wsTerrain button[data-t]').forEach(b => b.classList.toggle('on', b.dataset.t === 'one' ? opt.terOne : b.dataset.t === 'all' ? !opt.terOne : opt.terMode === b.dataset.t));
      document.querySelectorAll('#kLayers button').forEach(b => b.classList.toggle('on', !!K.layers[b.dataset.l]));
      document.querySelectorAll('#wsPreset button').forEach(b => b.classList.toggle('on', opt.preset === b.dataset.p));
      document.querySelectorAll('#kTf button').forEach(b => b.classList.toggle('on', b.dataset.tf === String(K.tf)));
    };
    const custom = () => { opt.preset = null; keep(); paint(); }; // 自己動過圖層或週期就不再標示組合名稱
    $('#wsPreset').onclick = e => {
      const b = e.target.closest('button'); if (!b) return;
      usePreset(b.dataset.p); keep(); K.tf = opt.tf === 'D' ? 'D' : +opt.tf; K.sig = ''; paint();
      $('#wsRange').querySelectorAll('button').forEach(x => x.classList.remove('on'));
      setChartData(true); render(); Terrain.load(); Terrain.card();
    };
    $('#kLayers').addEventListener('click', () => { opt.layers = { ...K.layers }; custom(); });
    $('#kTf').addEventListener('click', () => { opt.tf = String(K.tf); custom(); labelsSoon(); });
    const toggle = e => {
      const b = e.target.closest('button'); if (!b) return;
      if (b.dataset.o) opt[b.dataset.o] = !opt[b.dataset.o]; else opt.metric = b.dataset.m;
      if (b.dataset.o) custom(); else { keep(); paint(); }
      if (K.chart && S.eod) W.onData(chartBars(false));
      labelsSoon();
    };
    $('#wsLayers').onclick = toggle; $('#wsFlow').onclick = toggle; $('#wsQfr').onclick = toggle; paint();
    const terrain = e => {
      const b = e.target.closest('button'); if (!b) return;
      const t = b.dataset.t;
      if (b.dataset.o) opt.terrain = !opt.terrain; else { opt.terrain = true; if (t === 'all' || t === 'one') opt.terOne = t === 'one'; else opt.terMode = t; }
      custom(); Terrain.load(); Terrain.paint(); Terrain.card();
    };
    $('#wsTerrain').onclick = terrain;
    $('#wsMove').onclick = e => { if (e.target.id === 'mvShow') { opt.terrain = !opt.terrain; custom(); Terrain.load(); Terrain.paint(); Terrain.card(); if (opt.terrain && phone()) { W.sheet = false; applySide(); } } };
    $('#wsLegend').onclick = e => {
      if (e.target.closest('[data-tog]')) { opt.legMin = !opt.legMin; keep(); return legend(W.hoverT); }
      const b = e.target.closest('[data-eye]'); if (!b) return;
      opt[b.dataset.eye] = !opt[b.dataset.eye]; custom();
      if (K.chart && S.eod) W.onData(chartBars(false));
      labelsSoon();
    };
    $('#wsWatch').onclick = e => { const r = e.target.closest('tr[data-code]'); if (r && r.dataset.code !== S.code) setContract(r.dataset.code); };
    $('#wsRange').onclick = async e => {
      const b = e.target.closest('button'); if (!b || !K.chart) return;
      const d = +b.dataset.r, tf = d === 1 ? '1' : d === 5 ? '5' : d === 30 ? '60' : 'D';
      document.querySelector(`#kTf button[data-tf="${tf}"]`).click();
      b.classList.add('on');
      if (!W.times.length) return;
      const last = W.times[W.times.length - 1], from = last - d * 86400;
      if (!d) return K.chart.timeScale().fitContent();
      if (K.tf !== 'D') for (let n = 0; n < 8 && K.bars.length && K.bars[0][0] > from; n++) if (!await loadOlder()) break;
      K.chart.timeScale().setVisibleRange({ from: Math.max(from, W.times[0]), to: W.times[W.times.length - 1] });
    };
    $('#kTf').addEventListener('click', () => $('#wsRange').querySelectorAll('button').forEach(x => x.classList.remove('on')), true);
    const tick = () => { $('#wsClock').textContent = new Date(Date.now() + 8 * 3600e3).toISOString().slice(11, 19) + ' UTC+8'; };
    tick(); setInterval(tick, 1000);
    $('#wsLine').onclick = () => setTool('line'); $('#wsMeasure').onclick = () => setTool('measure'); $('#wsStopTool').onclick = () => setTool('stop');
    $('#wsClear').onclick = () => { W.lines = []; save('ws.lines', W.lines); drawLines(); renderUser(); setTool(null); };
    $('#wsLatest').onclick = () => K.chart && K.chart.timeScale().scrollToPosition(14, false);
    $('#wsSideBtn').onclick = () => { opt.side = !opt.side; keep(); applySide(); renderPane(); };
    $('#wsGrip').onclick = () => $('#wsSide').classList.toggle('full');
    $('#wsChip').onclick = e => { const b = e.target.closest('button'); if (b) chipTab(b.dataset.c); };
    matchMedia('(max-width: 900px)').addEventListener('change', applySide);
    $('#wsTabs').onclick = e => { const b = e.target.closest('button[data-s]'); if (!b) return;
      if (phone() && W.sheet && opt.tab === b.dataset.s) { W.sheet = false; return applySide(); } // 手機：再點一次收起
      sideTab(b.dataset.s);
    };
    $('#wsUser').onclick = e => { const b = e.target.closest('button'); if (!b) return; W.lines.splice(+b.dataset.i, 1); save('ws.lines', W.lines); drawLines(); renderUser(); };
    $('#wsEvFilter').onclick = e => {
      const b = e.target.closest('button'); if (b) evFilter(b.dataset.f);
    };
    const jump = e => { const b = e.target.closest('[data-ts]'); if (b && +b.dataset.ts) W.goto(+b.dataset.ts); };
    $('#wsEvents').onclick = jump; $('#wsVerdicts').onclick = jump; $('#vTable').onclick = jump; $('#rvTrades').onclick = jump;
    $('#rvWeek').onchange = e => { W.rvWeek = e.target.value; W.renderReview(); }; $('#wsQfrCard').onclick = jump;
    $('#wsVerSum').onclick = e => { if (e.target.id === 'wsToStats') document.querySelector('#tabs button[data-tab="verify"]').click(); };
    document.addEventListener('keydown', e => { if (e.key === 'Escape') { if (W.tool) setTool(W.tool); menu.hidden = true; } });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { loadHist(); loadFlow(); loadQfr(); loadQ60(); } });
    chipTab(opt.chip); sideTab(opt.tab, false); keep();
    $('#wsSound').onclick = () => { const on = !soundOn(); save('ws.sound', on); if (on) { unlock(); setTimeout(beep, 150); } paintSound(); };
    document.addEventListener('pointerdown', () => { if (!audio || audio.state !== 'running') unlock(); });
    $('#toast').onclick = () => { $('#toast').hidden = true; if (S.tab !== 'chart') document.querySelector('#tabs button[data-tab="chart"]').click(); W.side('events'); };
    paintSound(); loadPb(); setInterval(loadPb, 10000);
    Handoff.load(); setInterval(() => { if (!document.hidden) Handoff.load(); }, 30000);
    loadHist(); loadQ60(); setTimeout(() => Terrain.load(), 1500);
    const every = (fn, ms) => setInterval(() => { if (!document.hidden) fn(); }, ms);
    every(() => { if (S.tab === 'review') loadReview(); }, 30000);
    every(() => { if (S.tab === 'chart' && !document.hidden) labels(); }, 700); // 縮放價格軸、副圖開合都不會發事件，定時重排標籤
    every(loadHist, 60000); every(loadFlow, 30000); every(() => Terrain.load(), 60000); every(loadQfr, 20000); every(loadQ60, 60000);
  });
})();
