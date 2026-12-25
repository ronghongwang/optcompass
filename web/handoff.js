'use strict';
/* 盤前交接：夜盤走了多少、法人夜盤買賣、今天預估空間、是否結算日。日盤盤中預設收合。 */
window.Handoff = (function () {
  const T = { data: null, busy: false, err: '', phase: null };
  const md = d => d.slice(5).replace('-', '/'), kind = c => !c[6] ? '月選' : c[6] === 'W' ? '週三選' : '週五選';
  const row = (k, v, sub, ev) => `<div class="vrow"><span>${k}${ev ? Ev.tag(ev, { night: '方向', fnight: '方向' }[ev]) : ''}${sub ? `<small>${sub}</small>` : ''}</span><b>${v}</b></div>`;

  async function load() {
    if (T.busy || document.hidden || S.tab !== 'chart') return;
    T.busy = true;
    try { const j = await (await fetch('/api/handoff')).json(); if (j.error) throw new Error(j.error); T.data = j; T.err = ''; }
    catch (e) { T.err = e.message; } finally { T.busy = false; }
    render();
  }

  function body(J) {
    const N = J.night, I = J.inst, e = spaceOk(), F = K.m ? K.m.F : null, out = [];
    if (!N) out.push(row('夜盤', '還沒開盤', '15:00 開盤後更新'));
    else {
      const d = N.base ? N.c - N.base : null, size = N.pct == null ? '' : N.pct >= 80 ? '，比平常大' : N.pct <= 20 ? '，比平常小' : '，和平常差不多';
      out.push(row(N.done ? '夜盤' : '夜盤（進行中）', d == null ? fmt(N.c) : `${sgn(d)} 點<small>${sgn(d / N.base * 100, 2)}%</small>`,
        `收 ${fmt(N.c)}・${fmt(N.l)}～${fmt(N.h)}，振幅 ${fmt(N.h - N.l)} 點${size}${N.rolled ? '。昨天是月結算日，漲跌改和夜盤開盤價比' : ''}`.replace('收 ', N.done ? '收 ' : '目前 '), 'night'));
    }
    if (I && I.foreign != null) {
      const now = I.date === J.tdate, big = I.rank == null ? '' : I.rank >= .8 ? `，口數比近 ${I.days} 個夜盤多數時候大` : '';
      out.push(row(now ? '外資夜盤期貨' : `外資夜盤期貨（${md(I.date)}）`, `${I.foreign === 0 ? '買賣相當' : (I.foreign > 0 ? '淨買 ' : '淨賣 ') + fmt(Math.abs(I.foreign)) + ' 口'}`,
        `${now ? '' : `${md(J.tdate)} 這一盤還沒公布，先列上一盤。`}自營商 ${sgn(I.dealer || 0)}、投信 ${sgn(I.trust || 0)} 口${big}`, 'fnight'));
    } else out.push(row('外資夜盤期貨', '沒有資料', J.inst_err ? '來源暫時連不上' : '尚未公布'));
    if (e && F) {
      const d = touchDist(.3), r = v => fmt(Math.round(v / 10) * 10);
      out.push(row(S.space.m >= 1066 ? '從現在到收盤' : '預估還會走', `約 ${r(e.mid)} 點`, d == null ? `常見範圍 ${r(e.low)}～${r(e.high)} 點` : `三成機率碰到：上 ${fmt(Math.round(F + d))}、下 ${fmt(Math.round(F - d))}`, 'space'));
    }
    out.push(J.expiring.length ? row('結算日', '是', `${J.expiring.map(c => `${kind(c)} ${c}`).join('、')}，13:30 結算`)
      : row('結算日', '不是', J.next ? `下一個是 ${md(J.next.date)} ${kind(J.next.code)}` : ''));
    const m = J.move, top = a => a && a[0] ? `${fmt(a[0][0])}（${sgn(a[0][1])}）` : '沒有明顯增加';
    if (m) out.push(`<div class="vrow"><span>盤後增倉最多${Ev.tag('build')}<small>${md(J.asof)} 盤後・Call ${top(m.c_up)}、Put ${top(m.p_up)}</small></span></div>`);
    if (J.gap > 1) out.push(`<p class="acc">和上個交易日隔了 ${J.gap} 天，休市期間的消息可能在開盤時一次反映，預估空間已經納入。</p>`);
    return out.join('') + '<p>這裡只整理已經發生的事與可能的幅度。夜盤方向和法人夜盤買賣，過去都不能預測日盤漲跌。</p>';
  }

  function render() {
    const el = document.querySelector('#wsHand'), J = T.data; if (!el) return;
    const day = J ? J.m >= 1065 && J.mkt.open : false, ph = J ? J.tdate + day : null;
    if (J && ph !== T.phase) { T.phase = ph; el.open = !day; } // 換到新的時段才自動展開或收合，之後尊重使用者的操作
    const s = `盤前交接<small>${J ? `交易日 ${md(J.tdate)}${J.expiring.length ? '・結算日' : ''}${J.night && J.night.base ? `・夜盤 ${sgn(J.night.c - J.night.base)} 點` : ''}` : ''}</small>`;
    const sm = el.querySelector('summary'); if (sm.__h !== s) sm.innerHTML = sm.__h = s;
    const h = J ? body(J) : `<p>${T.err ? '載入失敗：' + T.err : '載入中…'}</p>`, b = document.querySelector('#haBody'); if (b.__h !== h) b.innerHTML = b.__h = h;
  }
  return { load, render };
})();
