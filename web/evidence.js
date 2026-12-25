'use strict';
/* 證據標籤：每個指標過去檢驗的結果，沒通過的也列出來。
   觸及機率與停損比例的數字直接讀模型檔（隨模型更新）；其餘是固定的檢驗紀錄，重新檢驗後要改這裡。 */
window.Ev = (function () {
  const P = '2022-01～2026-12', KIND = { ok: '已驗證', no: '沒有優勢', wait: '待觀察' };
  const model = () => (S.space && S.space.model) || T.model;
  const T = { model: null };
  const DB = {
    space: { n: '觸及機率與今日空間', k: 'ok', q: '模型說 30% 會碰到的價位，實際上是不是約 30% 碰到？',
      r: () => { const m = model(); return m ? `預測與實際平均差 ${fmt(m.error * 100, 1)} 個百分點；「常見範圍」實際涵蓋 ${fmt(m.cover * 100)}%` : '載入中'; }, b: '完全準確＝差 0；常見範圍的目標是 80%',
      s: () => { const m = model(); return m ? `${fmt(m.test_days)} 個沒看過的交易日（${m.test_from.slice(0, 7)}～${m.to.slice(0, 7)}）` : '—'; }, w: '只估幅度，不判斷漲跌。準度和「只看隱含波動率加同時刻平均」差不多。' },
    wash: { n: '停損被掃後又回到原價', k: 'ok', q: '估計的「掃到後又走回來」比例，和實際差多少？',
      r: () => { const m = model(); return m ? `平均差 ${fmt(m.wash.error * 100, 1)} 個百分點` : '載入中'; }, b: '完全準確＝差 0', s: () => { const m = model(); return m ? `${fmt(m.test_days)} 個沒看過的交易日` : '—'; }, w: '只算到當天收盤，不含留倉。' },
    sd: { n: '選擇權隱含波動（±1σ）', k: 'ok', q: '隔天收盤有沒有落在隱含的 ±1σ 內？', r: '70.7%', b: '理論值 68.3%', s: `1,194 個交易日（${P}）`, w: '驗證的是隔日收盤；到結算日的涵蓋率請看下方成績單。' },
    wall: { n: '部位集中區（Call／Put 牆）', k: 'no', q: '價格碰到後，會不會比較容易反彈？', r: '反彈 40.0%', b: '同距離的普通履約價 43.0%；差距的 95% 區間 −7.8～+1.6 個百分點', s: `碰到 400 次（${P}）`, w: '所以不稱為支撐或壓力，只表示部位多。' },
    build: { n: '增倉最多的履約價', k: 'no', q: '當天增倉最多的履約價，碰到後會不會比較容易反彈？', r: '反彈 41.3%', b: '同距離的普通履約價 43.0%；差距的 95% 區間 −5.8～+2.7 個百分點', s: `碰到 479 次（${P}）`, w: '地形圖用來看部位搬到哪裡，不代表會守住。' },
    pain: { n: '最大痛點', k: 'no', q: '結算價離痛點，會不會比離當時的現價更近？', r: '45.0%', b: '50%（兩者一樣準）', s: `1,192 筆合約日（${P}）`, w: '同一份合約會連續幾天被計入，樣本不完全獨立。' },
    night: { n: '夜盤漲跌方向', k: 'no', q: '夜盤漲，日盤開盤後會不會繼續漲？', r: '同方向 48.1%', b: '每天都猜同一邊 51.1%', s: '1,197 個交易日（2021-10～2026-12）', w: '夜盤「振幅」則有參考價值：夜盤走得大，日盤通常也走得大（相關 0.55），已經算進今日空間。' },
    fnight: { n: '外資夜盤買賣', k: 'no', q: '外資夜盤淨買超，日盤會不會漲？', r: '同方向 50.6%；只看買賣最大的三分之一天，也是 50.0%', b: '每天都猜同一邊 51.3%', s: '1,196 個交易日（2021-10～2026-12）', w: '它和「同一個夜盤」的漲跌有關（同方向 62%），是已經發生的事。' },
    fchg: { n: '外資期貨單日增減', k: 'no', q: '外資今天加碼的方向，能不能預測隔天漲跌？', r: '相關 0.00', b: '0＝沒有關係', s: `1,163 個交易日（${P}）`, w: '近幾個月的逐日命中率在下方成績單。' },
    flevel: { n: '外資期貨淨部位水位', k: 'wait', q: '外資淨部位高低，和隔天日盤有沒有關係？', r: '相關 0.06，前後兩段期間同方向', b: '0＝沒有關係', s: `1,164 個交易日（${P}）`, w: '單獨看似乎有一點關係，但一次檢驗了 110 項，校正後沒有通過，只能當假設。' },
    pcr: { n: 'P/C 未平倉比', k: 'no', q: 'P/C 比高低，能不能預測隔天漲跌？', r: '相關 −0.02', b: '0＝沒有關係', s: `1,164 個交易日（${P}）`, w: '「大於 100% 偏多」是市場慣例，不是檢驗出來的結論。' },
    flow: { n: '盤中多空力道', k: 'wait', q: '這 15 分鐘的力道，能不能預測下一個 15 分鐘？', r: '相關 0.02（和同一段價格的相關是 0.72）', b: '0＝沒有關係', s: '1,444 段，約 20 個交易日', w: '只能描述正在發生的事；樣本還少，會繼續累積。' },
    qfr: { n: 'QFR 突破搭配部位集中區', k: 'no', q: '照規則進出場，扣掉同期大盤後有沒有賺？', r: '8 組主要規則，通過 0 組', b: '通過標準：超額報酬的 95% 區間全部大於 0', s: '1,194 個交易日（2022-01～2026-12）', w: '不看 QFR 的 8 組對照規則有 1 組過關，但一次測很多組難免碰巧，只列觀察。' },
  };
  const val = v => typeof v === 'function' ? v() : v;
  const tag = (id, label) => { const d = DB[id]; return `<button type="button" class="ev ${d.k}" data-ev="${id}" aria-label="${d.n}：${KIND[d.k]}，看檢驗結果">${label ? label + '：' : ''}${KIND[d.k]}</button>`; };
  function html(id) {
    const d = DB[id]; if (!d) return '';
    return `<h4>${d.n}</h4><p class="hp-s">${d.q}</p><dl class="ev-dl"><dt>判定</dt><dd><b>${KIND[d.k]}</b></dd><dt>結果</dt><dd>${val(d.r)}</dd><dt>對照</dt><dd>${d.b}</dd><dt>樣本</dt><dd>${val(d.s)}</dd></dl><p class="hp-w">${d.w}</p>` +
      `<button type="button" class="btn ghost" data-go="verify">看全部檢驗結果</button>`;
  }
  async function renderAll() {
    const el = document.querySelector('#evAll'); if (!el) return;
    if (!model() && !T.busy) { // 直接打開這一頁時，今日空間還沒載入
      T.busy = true;
      fetch('/api/space').then(r => r.json()).then(j => { if (j.model) { T.model = j.model; renderAll(); } }).catch(() => {}).finally(() => { T.busy = false; });
    }
    const ids = Object.keys(DB), c = k => ids.filter(i => DB[i].k === k).length, order = ['ok', 'wait', 'no'];
    const h = `<div class="card"><h2>每個指標的證據<small>已驗證 ${c('ok')} 項・待觀察 ${c('wait')} 項・沒有優勢 ${c('no')} 項</small></h2><div class="tablewrap"><table class="ev-tab"><thead><tr><th>指標</th><th>檢驗的問題</th><th>結果</th><th>對照</th><th>樣本</th><th>判定</th></tr></thead><tbody>` +
      ids.sort((a, b) => order.indexOf(DB[a].k) - order.indexOf(DB[b].k)).map(i => { const d = DB[i]; return `<tr><td>${d.n}</td><td>${d.q}<small>${d.w}</small></td><td>${val(d.r)}</td><td>${d.b}</td><td>${val(d.s)}</td><td>${tag(i)}</td></tr>`; }).join('') +
      `</tbody></table></div><p class="note">檢驗日期 2026-12-25。沒通過的也公開；過去的結果不保證未來相同。</p></div>`;
    if (el.__h !== h) el.innerHTML = el.__h = h;
  }
  document.addEventListener('DOMContentLoaded', () => document.querySelectorAll('[data-evs]').forEach(s => { const [id, l] = s.dataset.evs.split(':'); s.innerHTML = tag(id, l); }));
  return { tag, html, renderAll, DB };
})();
