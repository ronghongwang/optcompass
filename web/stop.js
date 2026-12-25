'use strict';
/* 停損健檢：停損價在收盤前被碰到的機率、碰到後又回到現價的比例、停損出場的金額。
   只用 app.js 的觸及機率與後端給的歷史比例計算；輸入只存在這台裝置。 */
window.Stop = (function () {
  const MULT = { TX: ['大台', 200], MTX: ['小台', 50], TMF: ['微台', 10] }, KEY = 'ws.stop';
  const D0 = { side: 1, prod: 'TX', qty: 1, entry: null, stop: null, budget: null };
  let v = { ...D0 }, lines = [];
  try { v = { ...D0, ...JSON.parse(localStorage.getItem(KEY)) }; } catch (e) { /* 沒有舊設定 */ }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) {} };
  const num = s => { const n = parseFloat(String(s).replace(/,/g, '')); return n > 0 ? n : null; };

  // 依停損距離（÷預估剩餘全距）查歷史比例，與 space.py 的 wash() 相同
  function rate(dist, kind) {
    const e = spaceOk(), w = S.space && S.space.model && S.space.model.wash; if (!e || !w) return null;
    const x = w.z, y = w[kind], z = e.scale > 0 ? Math.abs(dist) / e.scale : 9;
    if (z <= x[0]) return y[0];
    for (let i = 1; i < x.length; i++) if (z <= x[i]) return y[i - 1] + (y[i] - y[i - 1]) * (z - x[i - 1]) / (x[i] - x[i - 1]);
    return y[y.length - 1];
  }

  function calc(o, F) {
    const entry = o.entry || F, stop = o.stop, one = MULT[o.prod][1], qty = Math.max(1, Math.round(o.qty || 1));
    if (!stop) return null;
    const pts = (stop - entry) * o.side, hit = (F - stop) * o.side <= 0; // pts：停損出場時的損益點數；hit：現價已到停損價
    const per = pts * one;
    return { entry, stop, qty, pts, hit, money: per * qty, p: hit ? null : touchP(stop, F), back: rate(stop - F, 'back'), gap: rate(stop - F, 'gap'),
             lots: o.budget && per < 0 ? Math.floor(o.budget / -per) : null };
  }

  const day = () => S.space.tdate.slice(5).replace('-', '/');
  const wan = n => `${fmt(Math.abs(Math.round(n)))} 元`;
  function result(F) {
    const X = S.space, c = calc(v, F), row = (k, val, sub) => `<div class="vrow"><span>${k}${sub ? `<small>${sub}</small>` : ''}</span><b>${val}</b></div>`;
    if (!spaceOk()) return `<p>${S.spaceErr ? '暫時無法估計機率：' + S.spaceErr : '機率估計中…'}</p>`;
    let h = '';
    if (!c) h = '<p>輸入停損價，或按「在圖上點選」直接點停損的位置。</p>';
    else if (c.hit) h = `<p class="acc">現價 ${fmt(F)} 已經到了或越過停損價 ${fmt(c.stop)}。${v.side > 0 ? '多單的停損要低於現價' : '空單的停損要高於現價'}，請檢查方向或價位。</p>`;
    else {
      const d = Math.abs(F - c.stop), closed = X.m >= 840 && X.m <= 1065;
      h = `<div class="sp-big"><b>${pctP(c.p)}</b><span>${day()} 收盤前碰到停損 ${fmt(c.stop)} 的機率<small>離現價 ${fmt(d)} 點（${fmt(d / F * 100, 2)}%）</small></span></div>` +
        row('碰到後又回到現價', c.back == null ? '—' : `約 ${pctP(c.back)}`, '出場後當天價格又走回來的比例') +
        row(c.pts < 0 ? '停損出場虧損' : '停損出場仍獲利', c.pts < 0 ? `<span class="acc">${wan(c.money)}</span>` : wan(c.money),
          `${MULT[v.prod][0]} ${fmt(c.qty)} 口・${v.entry ? '進場' : '以現價'} ${fmt(c.entry)}・${fmt(Math.abs(c.pts))} 點`) +
        (c.lots == null ? '' : row(`虧損上限 ${wan(v.budget)}`, c.lots ? `最多 ${fmt(c.lots)} 口` : '1 口就超過', '只用停損點數換算，沒有考慮保證金')) +
        (closed && c.gap != null ? `<p class="acc">目前還沒開盤。過去碰到停損的情況中，約 ${pctP(c.gap)} 是開盤直接跳過停損價，實際虧損會比上面大。</p>` : '');
    }
    const one = MULT[v.prod][1] * Math.max(1, Math.round(v.qty || 1)), base = v.entry || F;
    const rows = [.5, .3, .2, .1].map(p => { const d = touchDist(p); if (d == null) return '';
      const st = Math.round(F - v.side * d), l = (st - base) * v.side * one;
      return `<tr data-stop="${st}" tabindex="0" title="套用這個停損價"><td>${p * 100}%</td><td>${fmt(st)}</td><td>${fmt(d)}</td><td>${l < 0 ? '−' : '+'}${fmt(Math.abs(l))}</td></tr>`; }).join('');
    h += rows ? `<table class="st-tab"><caption>不同停損位置的對照<small>點一列可套用</small></caption><thead><tr><th>碰到機率</th><th>停損價</th><th>點數</th><th>出場損益（元）</th></tr></thead><tbody>${rows}</tbody></table>` : '';
    return h + `<details class="sp-det"><summary>怎麼算的？</summary><p>碰到機率和「今日空間」是同一個模型，只算到本交易日 13:45；留倉過夜的風險不在內。</p>` +
      `<p>「又回到現價」取自 ${X.model.from.slice(0, 7)} 起的 1 分 K，用後半段 ${fmt(X.model.test_days)} 個交易日驗證，平均差 ${fmt(X.model.wash.error * 100, 1)} 個百分點。</p>` +
      `<p>停損放遠，被掃到的機會變小，但每次虧得更多；這裡只列出兩邊的數字，不代表哪個比較好。金額不含手續費、交易稅與滑價。</p></details>`;
  }

  function draw(F) {
    if (!K.candle) return;
    const c = calc(v, F), want = !c ? [] : [[c.stop, `停損${c.hit || c.p == null ? '' : ' ' + pctP(c.p)}`, '--accent', 0]].concat(v.entry ? [[v.entry, '進場', '--muted', 2]] : []);
    const sig = JSON.stringify([want, document.documentElement.dataset.theme]); if (sig === draw.sig) return; draw.sig = sig;
    lines.forEach(l => K.candle.removePriceLine(l));
    lines = want.map(([price, title, color, style]) => K.candle.createPriceLine({ price, title, color: cssv(color), lineWidth: 2, lineStyle: style, axisLabelVisible: true }));
  }

  function form() {
    const f = $('#wsStop'); if (!f || f.dataset.ok) return !!f;
    f.dataset.ok = 1;
    f.innerHTML = `<h4>停損健檢<small>算到本交易日 13:45 收盤</small>${Ev.tag('wash')}</h4><div class="st-form">` +
      `<div class="seg" data-f="side" role="group" aria-label="方向"><button data-v="1">多單</button><button data-v="-1">空單</button></div>` +
      `<div class="seg" data-f="prod" role="group" aria-label="商品">${Object.keys(MULT).map(k => `<button data-v="${k}" title="每點 ${MULT[k][1]} 元">${MULT[k][0]}</button>`).join('')}</div>` +
      `<label>進場價<input data-i="entry" inputmode="decimal" placeholder="空白＝現價"></label><label>停損價<input data-i="stop" inputmode="decimal" placeholder="例如 37,700"></label>` +
      `<label>口數<input data-i="qty" inputmode="numeric"></label><label>虧損上限（元）<input data-i="budget" inputmode="numeric" placeholder="可不填"></label></div>` +
      `<div class="st-act"><button class="btn ghost" id="stPick" type="button">在圖上點選停損</button><button class="btn ghost" id="stClear" type="button">清除</button></div><div id="stRes" aria-live="polite"></div>`;
    f.addEventListener('click', e => {
      const b = e.target.closest('.seg button'), t = e.target.closest('tr[data-stop]');
      if (b) { const k = b.parentNode.dataset.f; v[k] = k === 'side' ? +b.dataset.v : b.dataset.v; done(); }
      else if (t) set(+t.dataset.stop);
      else if (e.target.id === 'stPick') WS.tool_('stop');
      else if (e.target.id === 'stClear') { v = { ...v, entry: null, stop: null, budget: null }; done(); }
    });
    f.addEventListener('keydown', e => { const t = e.target.closest('tr[data-stop]'); if (t && e.key === 'Enter') set(+t.dataset.stop); });
    f.addEventListener('input', e => { const k = e.target.dataset.i; if (!k) return; v[k] = num(e.target.value); save(); render(); });
    f.addEventListener('focusout', e => { if (e.target.dataset.i) fill(); });
    fill();
    return true;
  }
  function fill() {
    document.querySelectorAll('#wsStop .seg').forEach(s => s.querySelectorAll('button').forEach(b => { const on = String(v[s.dataset.f]) === b.dataset.v; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); }));
    document.querySelectorAll('#wsStop input').forEach(i => { if (i !== document.activeElement) i.value = v[i.dataset.i] ? fmt(v[i.dataset.i]) : ''; });
  }
  function done() { save(); fill(); render(); }
  function set(price) { v.stop = Math.round(price); done(); }
  function render() {
    if (!K.m || !form()) return;
    const h = result(K.m.F), el = $('#stRes');
    if (el.__h !== h) { const open = !!el.querySelector('details[open]'); el.innerHTML = el.__h = h; if (open) el.querySelector('details').open = true; }
    draw(K.m.F);
  }
  return { render, set, calc, rate };
})();
