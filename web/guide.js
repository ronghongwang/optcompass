'use strict';
/* 新手導讀：名詞解說（?）、各頁「怎麼看」、今日重點、預測力成績單、大戶動向。
   依賴 app.js 的 $、fmt、sgn、cls、S。資料來自 /api/insight（盤後歷史回測）。 */
(() => {
  const G = window.Guide = { data: null, busy: false, err: '' };
  const pc = (v, d = 0) => v == null ? '—' : fmt(v * 100, d) + '%';
  const md = d => d.slice(5).replace('-', '/');
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const store = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} } };

  /* ---------- 示意圖 ---------- */
  const FIG = {
    wall: `<svg viewBox="0 0 260 110" role="img" aria-label="價格上下各有一個部位集中的履約價"><line x1="8" x2="252" y1="20" y2="20" stroke="var(--call)" stroke-width="2"/><text x="252" y="13" text-anchor="end" fill="var(--call)">Call 集中區（價外 Call 最多）</text>` +
      `<line x1="8" x2="252" y1="92" y2="92" stroke="var(--put)" stroke-width="2"/><text x="252" y="106" text-anchor="end" fill="var(--put)">Put 集中區（價外 Put 最多）</text>` +
      `<path d="M10 60L40 34L62 50L90 24L118 58L146 86L172 62L200 74L226 44L250 52" fill="none" stroke="var(--text)" stroke-width="2" stroke-linejoin="round"/><text x="12" y="76" fill="var(--muted)">價格</text></svg>`,
    pain: `<svg viewBox="0 0 260 110" role="img" aria-label="結算前價格常被拉向最大痛點"><line x1="8" x2="252" y1="56" y2="56" stroke="var(--accent)" stroke-width="2" stroke-dasharray="6 4"/><text x="10" y="50" fill="var(--accent)">最大痛點</text>` +
      `<path d="M10 22L50 30L90 26L130 38L170 44L210 52L250 55" fill="none" stroke="var(--text)" stroke-width="2"/><path d="M10 96L60 90L110 84L160 72L210 62L250 58" fill="none" stroke="var(--muted)" stroke-width="2" stroke-dasharray="3 3"/>` +
      `<text x="250" y="100" text-anchor="end" fill="var(--muted)">越接近結算 →</text></svg>`,
    sd: `<svg viewBox="0 0 260 110" role="img" aria-label="預期波動是一個向右張開的範圍"><path d="M20 56L250 14L250 98Z" fill="var(--blue)" opacity=".14"/><path d="M20 56L250 14M20 56L250 98" stroke="var(--blue)" stroke-dasharray="4 3" fill="none"/>` +
      `<circle cx="20" cy="56" r="4" fill="var(--text)"/><text x="28" y="50" fill="var(--text)">現價</text><text x="250" y="10" text-anchor="end" fill="var(--blue)">＋1σ</text><text x="250" y="108" text-anchor="end" fill="var(--blue)">−1σ</text>` +
      `<text x="150" y="60" fill="var(--muted)">約 68% 落在這裡</text></svg>`,
  };

  /* ---------- 名詞解說 ---------- */
  // [比對欄位名稱的規則, 標題, 一句話, 怎麼看, 提醒, 示意圖]；越前面越優先
  const HELP = {
    hold: [/守住率/, '守住率', '價格碰到集中區後，沒有明顯穿越、收盤也沒越過的比例。', '要和「同樣距離的普通履約價」比才有意義。2022 年起的檢驗中，集中區 40.0%、普通履約價 43.0%，看不出集中區比較會擋。', '沒被碰到的日子不算在內。'],
    fake: [/假突破/, '假突破', '盤中越過集中區，但收盤又回來。', '用來看越過之後拉回有多常見，不代表下一次會拉回。'],
    tested: [/被測試/, '被測試比例', '所有集中區中，隔天價格真的走到附近的比例。', '比例低＝大部分日子集中區離現價很遠，當天根本碰不到。'],
    callwall: [/Call 集中區/, 'Call 集中區（俗稱 Call 牆）', '收盤價以上、8% 以內，Call 未平倉最多的履約價。', '用來看部位堆在哪裡、往哪裡移動。它不是壓力線：歷史上碰到後反彈的比例，和同樣距離的普通履約價差不多。', '以前一個交易日收盤價為準，盤中不會跟著現價跳動；價格走過去時會標示「已越過」。', 'wall'],
    putwall: [/Put 集中區/, 'Put 集中區（俗稱 Put 牆）', '收盤價以下、8% 以內，Put 未平倉最多的履約價。', '用來看部位堆在哪裡、往哪裡移動。它不是支撐線。', '想知道這個價位今天到不到得了，看圖表右側的觸及機率。', 'wall'],
    stopchk: [/停損健檢/, '停損健檢', '停損價今天會不會被一般波動碰到，碰到時虧多少。', '機率高，代表停損放在平常就會走到的地方；放遠可以降低機率，但每次虧損會變大。兩邊一起看。', '只算到今天收盤，不含留倉過夜；開盤跳空時，成交價可能比停損價更差。'],
    touchp: [/觸及機率/, '觸及機率', '從現在到本交易日收盤，價格碰到某個價位的機率。', '30% 的意思是：過去類似的時刻、類似的波動，大約 10 次有 3 次碰得到。可以用來檢查停損是不是放在一般波動就會掃到的地方。', '只估幅度，不判斷漲跌方向；重大事件當天可能明顯低估。'],
    pain: [/最大痛點|痛點/, '最大痛點（Max Pain）', '如果在這個價位結算，所有買方合計賺最少、賣方賠最少。', '賣方多半是大戶，所以有「結算前價格會被拉向痛點」的說法。離結算越近、現價離痛點越遠，才越值得注意。', '這只是一種傾向，實際準不準請看「完整驗證統計」的回測數字。', 'pain'],
    sd: [/預期波動|σ/, '預期波動（±1σ）', '用選擇權價格反推：市場認為到結算前，價格大概會在這個範圍內。', '約有 68% 的機率落在 ±1σ 之內。範圍越寬＝市場越緊張；價格跑到範圍外＝出現超出預期的行情。', '它只告訴你「幅度」，不告訴你「方向」。', 'sd'],
    pcr: [/P\/C|Put\/Call/, 'P/C 未平倉比', 'Put 未平倉 ÷ Call 未平倉。', '市場慣例把大於 100% 解讀成偏多、小於 100% 解讀成偏空，但近五年檢驗中，它不能預測隔天漲跌。', '單看一天意義不大，看它連續幾天往哪邊走。'],
    dte: [/距結算/, '距結算', '這份合約還有多久到期。', '越接近結算，權利金掉得越快。週選每週三、週五結算，月選是每月第三個週三；遇休市順延到下一個交易日。'],
    netbuy: [/淨主動買|主動買賣|多空力道/, '淨主動買（推估）', '主動用較高價買進的口數 − 主動用較低價賣出的口數。', '正值＝買方比較急；負值＝賣方比較急。Call 淨主動買偏多、Put 淨主動買偏空。', '交易所不公布內外盤，這是用成交價變化推估的近似值。'],
    premium: [/權利金/, '權利金', '買賣選擇權的價格（點），1 點＝50 元。', '買方付權利金、賭大行情；賣方收權利金、賭價格到不了。權利金上漲對買方有利。'],
    oi: [/未平倉/, '未平倉（OI）', '還沒結清、留在場上的合約口數。', '某個履約價的未平倉越多，代表越多資金押在那裡，那個價位就越重要。「增減」是今天比昨天多或少了幾口。', '未平倉只有每天盤後公布一次，盤中看到的是昨天的數字。'],
    breakeven: [/損益兩平/, '損益兩平區間', '結算價落在這個範圍內，這組收租部位就賺錢。', '區間越寬越安全，但通常收到的權利金也越少。'],
    margin: [/安全邊際/, '安全邊際', '現價距離最近一個損益兩平點還有多遠。', '用點數和「幾個 σ」表示；低於 1σ 代表行情稍微大一點就可能賠錢。'],
    maxloss: [/最大風險/, '最大風險', '這組部位最壞情況會賠多少。', '沒買保護翼的賣方，理論上風險沒有上限。新手請一定要有保護翼。'],
    prob: [/機率/, '獲利機率（理論值）', '假設價格照「預期波動」常態分佈時，結算落在獲利區的機率。', '只適合拿來比較不同履約價的組合。', '真實行情偶爾會出現遠超預期的大波動，機率會被高估。'],
    fut: [/台指期|臺指|臺股期貨|期貨/, '台指期（現價）', '台灣加權指數期貨的最新成交價，本系統所有「現價」都指它。', '休市時顯示最後一筆成交。日盤 08:45–13:45，夜盤 15:00–隔日 05:00。'],
  };
  G.h = label => {
    const plain = String(label).replace(/<[^>]+>/g, '');
    for (const k in HELP) if (HELP[k][0].test(plain)) return `${label}<button type="button" class="hp" data-help="${k}" aria-label="${HELP[k][1]}是什麼">?</button>`;
    return label;
  };
  const helpHtml = k => {
    const h = HELP[k]; if (!h) return '';
    return `<h4>${h[1]}</h4><p class="hp-s">${h[2]}</p>${h[5] ? `<div class="fig">${FIG[h[5]]}</div>` : ''}` +
      `<p><b>怎麼看</b>${h[3]}</p>${h[4] ? `<p class="hp-w"><b>提醒</b>${h[4]}</p>` : ''}`;
  };

  /* ---------- 各頁導讀 ---------- */
  const PAGE = {
    chart: { q: '今天還可能走多遠？', steps: ['右側色帶是觸及機率：顏色越深，價格在收盤前越可能碰到那裡。70%、50%、30%、10% 的位置有虛線標示。', '滑鼠移到圖上任何價位，左上角會顯示碰到那裡的機率。', '紅綠橫線是選擇權部位集中的履約價，只代表部位多，不代表會擋住價格。'],
      legend: [['var(--brand)', 'dashed', '觸及機率：收盤前碰到的機會'], ['var(--call)', 'solid', 'Call 集中區：價外 Call 最多'], ['var(--put)', 'solid', 'Put 集中區：價外 Put 最多'], ['var(--accent)', 'dashed', '最大痛點：賣方賠付最少的結算價'], ['var(--blue)', 'dotted', '±1σ：到結算日的預期波動']] },
    inst: { q: '大戶（外資、自營商）站在哪一邊？', steps: ['最上面整理每一種大戶部位往多方或空方調整；這是已發生的動作，不能預測隔天漲跌。', '「外資調整 vs 隔日行情」圖：長條是外資當天加減碼，顏色深的代表隔天行情真的照那個方向走。', '下方表格：買 Call、賣 Put 是看漲；賣 Call、買 Put 是看跌，「偏多淨額」把四種加總成一個數字。'] },
    verify: { q: '選擇權籌碼到底準不準？', steps: ['每張卡片是一個問題，大數字是過去實際的命中率。', '橫條上的直線是「對照組」（隨便猜也能拿到的成績），藍色超過直線越多才越有參考價值。', '下面的圖把集中區區間疊在行情上，橘點就是區間失準的日子。'] },
    review: { q: '這週的紀錄完不完整？和回測像不像？', steps: ['先看「連續完整天數」：要連續 20 個交易日，前向紀錄才夠用。', '「每日紀錄」看哪一天漏了 K 棒，通常是電腦睡眠或程式沒開。', '「前向與回測對照」每組未滿 30 筆前只看有沒有異常，不要拿來判斷劇本好壞。'] },
    chips: { q: '資金都押在哪些價位？', steps: ['中間是履約價，右邊紅條是 Call、左邊綠條是 Put，越長未平倉越多。', '切到「增減」看今天新加了哪裡：這裡看不出是買方還是賣方。', '橘色橫線是現價；這裡看的是部位分佈，不是支撐壓力。'] },
    strike: { q: '某個價位今天是買方強還是賣方強？', steps: ['先用「價平／Call 集中區／Put 集中區」快速選一個履約價。', '上格是權利金走勢：漲代表買方佔上風。', '下格是累計淨主動買：持續往上＝有人一直追買；往下＝有人一直倒貨。'] },
    settle: { q: '結算在哪裡，賣方（大戶）賠最少？', steps: ['橘色曲線最低點就是最大痛點。', '現價離最低點越遠，賣方要多賠的錢越多，越有動機把價格往痛點帶。', '拖動下方滑桿，可以試算不同結算價時賣方要賠多少。'] },
    rent: { q: '如果我也想當賣方收租，風險報酬如何？', steps: ['按「套用部位集中區」，系統會把賣出價位放在 Put 集中區和 Call 集中區。', '看「損益兩平區間」夠不夠寬、「安全邊際」有沒有超過 1σ。', '新手務必選保護翼，把最大風險鎖住。'] },
  };
  const guideHtml = t => {
    const p = PAGE[t];
    return `<p class="g-q">這一頁回答：<b>${p.q}</b></p><ol>${p.steps.map(s => `<li>${s}</li>`).join('')}</ol>` +
      (p.legend ? `<div class="g-leg">${p.legend.map(l => `<span><i style="border-top:2px ${l[1]} ${l[0]}"></i>${l[2]}</span>`).join('')}</div>` : '');
  };
  function mountGuides() {
    for (const t in PAGE) {
      const sec = document.getElementById(t); if (!sec || t === 'chart') continue;
      const d = document.createElement('details'); d.className = 'guide'; const pane = !!sec.closest('.ws-pane'), key = (pane ? 'guide-pane:' : 'guide:') + t; // 側欄空間小，預設收合
      d.open = pane ? store.get(key) === '1' : store.get(key) !== '0';
      d.innerHTML = `<summary><span class="g-ic">?</span>怎麼看這一頁<small>${PAGE[t].q}</small></summary>${guideHtml(t)}`;
      d.addEventListener('toggle', () => store.set(key, d.open ? '1' : '0'));
      sec.prepend(d);
    }
  }

  /* ---------- 浮動說明 ---------- */
  let pop, anchor;
  function closePop() { if (pop) { pop.hidden = true; anchor = null; } }
  function openPop(html, at, modal) {
    if (!pop) { pop = document.createElement('div'); pop.id = 'hpop'; pop.setAttribute('role', 'dialog'); document.body.appendChild(pop); }
    pop.className = 'hpop' + (modal ? ' modal' : '');
    pop.innerHTML = `<button type="button" class="hp-x" aria-label="關閉">✕</button>${html}`; pop.hidden = false; anchor = at;
    if (modal) { pop.style.left = pop.style.top = ''; return; }
    const r = at.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    const x = Math.max(8, Math.min(innerWidth - w - 8, r.left + r.width / 2 - w / 2));
    const y = r.bottom + 8 + h > innerHeight && r.top - 8 - h > 0 ? r.top - 8 - h : r.bottom + 8;
    pop.style.left = x + scrollX + 'px'; pop.style.top = y + scrollY + 'px';
  }

  /* ---------- 大戶動向 ---------- */
  const BIAS = { 1: ['往多方', 'bull'], 0: ['中性', 'neu'], '-1': ['往空方', 'bear'] };
  const light = b => `<span class="lt ${BIAS[b][1]}">${BIAS[b][0]}</span>`;
  function whale() {
    const out = [], e = S.eod, f = e.inst_fut.filter(d => d.foreign != null);
    const a = f[f.length - 1], b = f[f.length - 2], w = f[f.length - 6];
    const side = (net, d) => net < 0 ? (d > 0 ? '空單減少' : '空單增加') : (d > 0 ? '多單增加' : '多單減少');
    if (a && b) {
      const d = a.foreign - b.foreign;
      out.push({ n: '外資期貨・今天', b: Math.sign(d), t: `淨${a.foreign < 0 ? '空' : '多'}單 ${fmt(Math.abs(a.foreign))} 口，單日${d ? side(a.foreign, d) : '沒有變化'} ${fmt(Math.abs(d))} 口`, k: 'foreign' });
    }
    if (a && w) {
      const d = a.foreign - w.foreign;
      out.push({ n: '外資期貨・近 5 日', b: Math.sign(d), t: `5 個交易日累計${d ? side(a.foreign, d) : '沒有變化'} ${fmt(Math.abs(d))} 口` });
    }
    const o = e.inst_opt, x = o[o.length - 1], y = o[o.length - 2];
    const net = v => v ? (v.bc + v.sp - v.sc - v.bp) / 1000 : null;
    for (const [who, name] of [['foreign', '外資選擇權'], ['dealer', '自營商選擇權']]) {
      const n = net(x && x[who]), p = net(y && y[who]); if (n == null || p == null) continue;
      const d = n - p;
      out.push({ n: name, b: Math.abs(d) < 1 ? 0 : Math.sign(d), t: `偏多淨額 ${sgn(n, 0)} 百萬，今天${d > 0 ? '往多方加碼' : d < 0 ? '往空方加碼' : '沒有變化'} ${fmt(Math.abs(d), 0)} 百萬` });
    }
    const ev = G.data ? G.data.events : [];
    for (const [re, name, k] of [[/^shift_/, '集中區移動', 'shift'], [/^build_/, '大量建倉']]) {
      const hit = ev.filter(v => re.test(v.type)); if (!hit.length) continue;
      const s = hit.reduce((t, v) => t + v.bias, 0);
      out.push({ n: name, b: Math.sign(s), t: hit.slice(0, 2).map(v => esc(v.title)).join('；') + (hit.length > 2 ? `…等 ${hit.length} 筆` : ''), k });
    }
    const score = out.reduce((t, v) => t + v.b, 0), bull = out.filter(v => v.b > 0).length, bear = out.filter(v => v.b < 0).length;
    const tone = score >= 2 ? 1 : score <= -2 ? -1 : 0;
    return { items: out, score, bull, bear, b: tone, label: tone > 0 ? '較多項往多方調整' : tone < 0 ? '較多項往空方調整' : bull && bear ? '兩邊都有調整' : '沒有明顯調整' };
  }

  /* ---------- 成績單 ---------- */
  const GRADE = { good: ['有參考價值', 'good'], coin: ['和丟銅板差不多', 'coin'], bad: ['不準，別照著做', 'bad'], off: ['估得不準', 'bad'], few: ['樣本太少', 'coin'], info: ['參考資訊', 'coin'] };
  // [問題, 怎麼算, 對照組名稱]
  const METRIC = {
    range_next: ['兩個集中區之間的範圍，明天收盤還在裡面嗎？', '用最近結算合約的 Put 集中區～Call 集中區當區間，看隔天期貨收盤有沒有落在裡面。', '同樣寬度、以當天收盤為中心的區間'],
    range_settle: ['到結算那天，價格還在區間裡嗎？', '每天的集中區區間，對照該合約最後的結算價。', '同樣寬度、以當天收盤為中心的區間'],
    sd_cover: ['市場預估的波動範圍（±1σ）準嗎？', '結算價落在「當天收盤 ± 預期波動」之內的比例。理論上應該接近 68%，越接近代表估得越準。', '理論值'],
    pain_settle: ['結算價會往最大痛點靠嗎？', '比較「最大痛點」和「當天收盤價」哪一個離最後結算價比較近。超過 50% 才代表痛點有吸引力。', '兩者一樣準'],
    wall_far: ['隔天價格碰得到集中區嗎？', '隔天盤中完全沒走到集中區附近的比例。比例高代表集中區平常離現價很遠，是「外圍邊界」而不是每天都用得到的關卡。', ''],
    wall_hold: ['真的碰到集中區時，擋得住嗎？', '價格碰到集中區後，沒有明顯穿越、收盤也沒越過的比例。', '一半一半'],
    foreign: ['外資期貨今天往哪邊加碼，明天就往哪邊走嗎？', '外資台指期淨部位單日增加算看多、減少算看空，對照隔天期貨收盤漲跌。', '永遠猜同一邊'],
    foreign_big: ['外資「大動作」加碼時，隔天比較準嗎？', '只看調整幅度排前三分之一的日子。', '永遠猜同一邊'],
    shift: ['集中區整體上移或下移，隔天跟著走嗎？', '月選 Call 集中區與 Put 集中區的中心點往上移算看多、往下移算看空。', '永遠猜同一邊'],
    pcr: ['Put 比 Call 多（P/C 大於 100%），隔天就漲嗎？', '月選 Put 未平倉多於 Call 時猜漲，反之猜跌。', '永遠猜同一邊'],
  };
  const metric = k => G.data && G.data.metrics.find(m => m.key === k);
  // 不是猜方向的指標，評語換成比較貼切的說法
  const WORD = { range_next: { coin: '和隨便畫的區間差不多', good: '比隨便畫的區間準', bad: '比隨便畫的區間差' }, range_settle: { coin: '和隨便畫的區間差不多', good: '比隨便畫的區間準', bad: '比隨便畫的區間差' },
    sd_cover: { good: '估得準，可以參考' }, pain_settle: { coin: '沒有明顯吸引力', good: '有往痛點靠', bad: '反而離痛點更遠' }, wall_hold: { good: '多半擋得住', coin: '一半一半', bad: '常常擋不住' } };
  const badge = m => { const g = GRADE[m.grade] || GRADE.few; return `<span class="gd ${g[1]}">${(WORD[m.key] || {})[m.grade] || g[0]}</span>`; };
  function metricCard(m) {
    const t = METRIC[m.key]; if (!t) return '';
    let extra = '';
    if (m.key === 'pain_settle' && m.err != null) extra = `平均誤差：痛點 ${fmt(m.err)} 點、當天收盤價 ${fmt(m.err_base)} 點。`;
    if (m.key === 'wall_hold') extra = `碰到 ${m.n} 次：守住 ${m.hit}、假突破 ${m.fake}、失守 ${m.broken}。`;
    return `<div class="mc"><div class="mc-q">${t[0]}</div><div class="mc-v"><b>${pc(m.rate)}</b>${badge(m)}</div>` +
      `<div class="mbar"><i style="width:${(m.rate || 0) * 100}%"></i>${m.base != null ? `<u style="left:${m.base * 100}%"></u>` : ''}</div>` +
      `<div class="mc-n">${m.n} 次裡有 ${m.hit} 次${m.base != null ? `　｜　對照組 ${pc(m.base)}（${t[2]}）` : ''}</div>` +
      `<p>${t[1]}${extra}</p></div>`;
  }
  function conclusion() {
    const g = k => (metric(k) || {}).grade, out = [];
    const dir = ['foreign', 'foreign_big', 'shift', 'pcr'], good = dir.filter(k => g(k) === 'good');
    if (g('sd_cover') === 'good') out.push(['good', `<b>幅度可以信：</b>市場預估的波動範圍（±1σ）實際涵蓋了 ${pc(metric('sd_cover').rate)} 的結算價，和理論的 68% 很接近。拿它來估「這週大概會在哪個範圍」是可靠的。`]);
    else if (g('sd_cover') === 'off') out.push(['bad', `<b>幅度估得不準：</b>±1σ 實際只涵蓋 ${pc(metric('sd_cover').rate)} 的結算價，和理論的 68% 有落差。`]);
    const rn = metric('range_next');
    if (rn && rn.rate != null) out.push([rn.grade === 'good' ? 'good' : 'coin', `<b>集中區是外圍邊界：</b>隔天收盤有 ${pc(rn.rate)} 留在 Put 集中區～Call 集中區之間，但隨便畫一個同樣寬的區間也有 ${pc(rn.base)}。` +
      (rn.grade === 'good' ? '集中區的位置確實比隨便畫的準。' : '也就是說，高命中率主要來自區間夠寬，不是集中區特別準。')]);
    const wh = metric('wall_hold');
    if (wh && wh.n >= 20) out.push([wh.grade === 'good' ? 'good' : 'bad', `<b>碰到集中區時${wh.rate >= .5 ? '多半擋得住' : '常常擋不住'}：</b>價格真的走到集中區的 ${wh.n} 次裡，只有 ${pc(wh.rate)} 守住。${wh.rate < .5 ? '不要因為碰到集中區就直接反向進場。' : ''}`]);
    out.push(good.length ? ['good', `<b>方向訊號部分有效：</b>${good.map(k => METRIC[k][0].replace(/[？?]$/, '')).join('、')}，命中率明顯高於對照組。`]
      : ['coin', `<b>方向猜不準：</b>外資加減碼、集中區移動、P/C 比這幾種「看方向」的訊號，隔天命中率都和丟銅板差不多。它們比較適合用來了解大戶的態度，不適合單獨當進出場依據。`]);
    return out;
  }

  /* ---------- 圖：集中區區間 vs 行情 ---------- */
  function bandChart(el, days) {
    const D = days.slice(-90), n = D.length; if (n < 3) { el.innerHTML = '<p class="note">資料累積中</p>'; return; }
    const W = el.clientWidth || 600, H = el.clientHeight || 280, m = { l: 54, r: 12, t: 12, b: 24 };
    const band = D.map((d, i) => i && D[i - 1].pw != null ? D[i - 1] : null); // 前一天盤後的區間，套在今天
    const ys = D.flatMap((d, i) => [d.c, band[i] && band[i].pw, band[i] && band[i].cw]).filter(v => v != null);
    let y0 = Math.min(...ys), y1 = Math.max(...ys); const p = (y1 - y0) * .05; y0 -= p; y1 += p;
    const bw = (W - m.l - m.r) / n, X = i => m.l + i * bw + bw / 2, Y = v => H - m.b - (v - y0) / (y1 - y0) * (H - m.t - m.b);
    let h = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="集中區區間與台指期收盤">`;
    for (let i = 0; i <= 4; i++) { const v = y0 + (y1 - y0) * i / 4; h += `<line class="grid" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end">${fmt(v)}</text>`; }
    const step = Math.ceil(n / (W < 480 ? 4 : 8));
    D.forEach((d, i) => { if (i % step === 0) h += `<text x="${X(i)}" y="${H - 6}" text-anchor="middle">${md(d.date)}</text>`; });
    band.forEach((b, i) => {
      if (!b) return;
      const x = m.l + i * bw, yt = Y(Math.max(b.cw, b.pw)), yb = Y(Math.min(b.cw, b.pw));
      h += `<rect x="${x}" y="${yt}" width="${bw + .5}" height="${Math.max(1, yb - yt)}" fill="var(--brand)" opacity=".1"/>` +
        `<line x1="${x}" x2="${x + bw}" y1="${Y(b.cw)}" y2="${Y(b.cw)}" stroke="var(--call)" stroke-width="1.5"/><line x1="${x}" x2="${x + bw}" y1="${Y(b.pw)}" y2="${Y(b.pw)}" stroke="var(--put)" stroke-width="1.5"/>`;
    });
    h += `<path d="${D.map((d, i) => (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(d.c).toFixed(1)).join('')}" fill="none" stroke="var(--text)" stroke-width="2" stroke-linejoin="round"/>`;
    D.forEach((d, i) => {
      const b = band[i]; if (!b) return;
      const out = d.c > Math.max(b.cw, b.pw) || d.c < Math.min(b.cw, b.pw);
      if (out) h += `<circle cx="${X(i)}" cy="${Y(d.c)}" r="4" fill="var(--accent)" stroke="var(--panel)" stroke-width="1.5"/>`;
      h += `<rect x="${m.l + i * bw}" y="${m.t}" width="${bw}" height="${H - m.t - m.b}" fill="transparent"><title>${md(d.date)} 收盤 ${fmt(d.c)}\n前一天的區間 ${fmt(b.pw)} ～ ${fmt(b.cw)}\n${out ? '收在區間外' : '收在區間內'}</title></rect>`;
    });
    el.innerHTML = h + '</svg>';
  }

  /* ---------- 圖：外資調整 vs 隔日行情 ---------- */
  function whaleChart(el, days) {
    const D = days.filter(d => d.dff != null).slice(-60), n = D.length; if (n < 3) { el.innerHTML = '<p class="note">資料累積中</p>'; return; }
    const W = el.clientWidth || 600, H = el.clientHeight || 300, m = { l: 54, r: 12, t: 12, b: 24 }, split = m.t + (H - m.t - m.b) * .55;
    const cs = D.map(d => d.c); let c0 = Math.min(...cs), c1 = Math.max(...cs); const cp = (c1 - c0) * .08 || 1; c0 -= cp; c1 += cp;
    const mx = Math.max(1, ...D.map(d => Math.abs(d.dff)));
    const bw = (W - m.l - m.r) / n, X = i => m.l + i * bw + bw / 2, YC = v => split - 8 - (v - c0) / (c1 - c0) * (split - 8 - m.t);
    const mid = (split + H - m.b) / 2, half = (H - m.b - split) / 2 - 2, YB = v => mid - v / mx * half;
    let h = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="外資期貨單日調整與台指期收盤">`;
    for (let i = 0; i <= 2; i++) { const v = c0 + (c1 - c0) * i / 2; h += `<line class="grid" x1="${m.l}" x2="${W - m.r}" y1="${YC(v)}" y2="${YC(v)}"/><text x="${m.l - 6}" y="${YC(v) + 4}" text-anchor="end">${fmt(v)}</text>`; }
    h += `<text x="${m.l - 6}" y="${YB(mx) + 8}" text-anchor="end">+${fmt(mx)}</text><text x="${m.l - 6}" y="${YB(-mx)}" text-anchor="end">−${fmt(mx)}</text>` +
      `<line x1="${m.l}" x2="${W - m.r}" y1="${mid}" y2="${mid}" stroke="var(--muted)"/>`;
    const step = Math.ceil(n / (W < 480 ? 4 : 8));
    D.forEach((d, i) => {
      if (i % step === 0) h += `<text x="${X(i)}" y="${H - 6}" text-anchor="middle">${md(d.date)}</text>`;
      const y = Math.min(YB(d.dff), mid), hh = Math.abs(YB(d.dff) - mid), nx = D[i + 1];
      h += `<rect x="${m.l + i * bw + bw * .15}" y="${y}" width="${bw * .7}" height="${Math.max(hh, 1)}" rx="1.5" fill="${d.dff >= 0 ? 'var(--up)' : 'var(--down)'}" opacity="${d.ffhit === true ? 1 : d.ffhit === false ? .28 : .6}">` +
        `<title>${md(d.date)} 外資往${d.dff >= 0 ? '多方' : '空方'}調整 ${sgn(d.dff)} 口\n${nx ? `隔天期貨 ${sgn(nx.c - d.c)} 點 → ${d.ffhit ? '方向相同' : '方向相反'}` : '隔天尚未收盤'}</title></rect>`;
    });
    h += `<path d="${D.map((d, i) => (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + YC(d.c).toFixed(1)).join('')}" fill="none" stroke="var(--text)" stroke-width="2" stroke-linejoin="round"/>`;
    el.innerHTML = h + '</svg>';
  }

  /* ---------- 今日重點 ---------- */
  const waiting = () => `<p class="note">${G.err ? '歷史回測載入失敗：' + esc(G.err) : G.data && !G.data.ready ? '歷史資料回補中，完成後會自動顯示回測結果…' : '載入歷史回測中…'}</p>`;
  const acc = k => { const m = metric(k); return m && m.rate != null ? `<small class="acc-n">過去隔日命中 ${pc(m.rate)}（${m.n} 次）</small>` : ''; };

  /* ---------- 預測力驗證頁 ---------- */
  G.score = () => {
    load(); Ev.renderAll();
    const el = $('#score'); if (!el) return;
    if (!G.data || !G.data.ready) { el.innerHTML = `<div class="card">${waiting()}</div>`; return; }
    const d = G.data;
    el.innerHTML = `<div class="card"><h2>結論：選擇權籌碼能預測行情嗎？<small>${d.span[0]} ～ ${d.span[1]}・${d.days.length} 個交易日回測</small></h2>` +
      `<ul class="concl">${conclusion().map(c => `<li class="${c[0]}">${c[1]}</li>`).join('')}</ul></div>` +
      `<div class="card"><h2>集中區區間 vs 實際行情<small>色帶＝前一天盤後的 Put 集中區～Call 集中區，黑線＝台指期收盤</small></h2><div id="bandChart" class="chart"></div>` +
      `<div class="legend"><span><i style="background:var(--call)"></i>Call 集中區</span><span><i style="background:var(--put)"></i>Put 集中區</span><span><i style="background:var(--accent);border-radius:50%"></i>收盤跑到區間外</span><span>滑鼠移到圖上可看每天的數字</span></div></div>` +
      `<div class="card"><h2>預測力成績單<small>藍條＝實際命中率，直線＝對照組</small></h2><div class="mgrid">${d.metrics.map(metricCard).join('')}</div>` +
      `<p class="note">同一份合約會連續好幾天被計入，樣本彼此並不獨立；回測期間只有 ${d.days.length} 個交易日，結果會隨行情型態改變，請當成「目前為止的紀錄」而不是定律。</p></div>` +
      `<h3 class="sech">集中區被碰到時的細節</h3>`;
    bandChart($('#bandChart'), d.days);
  };

  /* ---------- 大戶動向頁 ---------- */
  G.whale = () => {
    load();
    const el = $('#whale'); if (!el) return;
    const w = whale(), n = w.items.length || 1, f = metric('foreign'), fb = metric('foreign_big');
    el.innerHTML = `<div class="card"><h2>大戶部位調整方向<small>把法人與籌碼的最新動作翻成白話・資料日 ${S.eod.asof}</small> ${Ev.tag('fchg')}</h2>` +
      `<div class="thermo"><b>${w.label}</b><span class="tbar"><i class="bear" style="width:${w.bear / n * 100}%"></i><i class="neu" style="width:${(n - w.bull - w.bear) / n * 100}%"></i><i class="bull" style="width:${w.bull / n * 100}%"></i></span>` +
      `<small>${w.bear} 項往空方・${n - w.bull - w.bear} 項中性・${w.bull} 項往多方</small></div>` +
      `<table class="wt"><tbody>${w.items.map(v => `<tr><td>${light(v.b)}</td><td><b>${v.n}</b></td><td>${v.t}${v.k ? acc(v.k) : ''}</td></tr>`).join('')}</tbody></table>` +
      `<p class="note">這裡只代表「大戶往哪邊調整部位」，不能用來預測隔天漲跌；每個訊號過去準不準，請對照下圖與「完整驗證統計」。</p></div>` +
      `<div class="card"><h2>外資調整 vs 隔日行情<small>上：台指期收盤　下：外資期貨單日加減碼（口）</small></h2><div id="whaleChart" class="chart"></div>` +
      `<div class="legend"><span><i style="background:var(--up)"></i>往多方調整</span><span><i style="background:var(--down)"></i>往空方調整</span><span><i style="background:var(--muted)"></i>顏色深＝隔天方向相同；顏色淡＝隔天方向相反</span></div>` +
      (f && f.rate != null ? `<p class="note">回測 ${f.n} 個交易日：照外資單日調整方向猜隔天漲跌，命中 <b>${pc(f.rate)}</b>（對照組 ${pc(f.base)}）${badge(f)}` +
        (fb && fb.rate != null ? `；只看大動作的 ${fb.n} 天，命中 <b>${pc(fb.rate)}</b>${badge(fb)}` : '') + `。</p>` : waiting()) + `</div>`;
    if (G.data && G.data.days.length) whaleChart($('#whaleChart'), G.data.days); else $('#whaleChart').innerHTML = waiting();
  };

  /* ---------- 載入 ---------- */
  let at = 0;
  async function load() {
    if (G.busy || document.hidden || Date.now() - at < (G.data && G.data.ready ? 300000 : 8000)) return;
    G.busy = true; at = Date.now();
    try {
      const j = await (await fetch('/api/insight')).json();
      if (j.error) throw new Error(j.error);
      G.data = j; G.err = '';
    } catch (e) { G.err = e.message; }
    finally { G.busy = false; }
    if (typeof render === 'function' && ['chart', 'verify'].includes(S.tab)) render();
  }

  document.addEventListener('DOMContentLoaded', () => {
    mountGuides();
    document.addEventListener('click', e => {
      const hp = e.target.closest('[data-help]'), go = e.target.closest('[data-go]'), pg = e.target.closest('[data-guide]');
      if (hp) { e.preventDefault(); e.stopPropagation(); return anchor === hp ? closePop() : openPop(helpHtml(hp.dataset.help), hp); }
      const ev = e.target.closest('[data-ev]');
      if (ev) { e.preventDefault(); e.stopPropagation(); return anchor === ev ? closePop() : openPop(Ev.html(ev.dataset.ev), ev); }
      if (pg) return openPop(`<h4>怎麼看${pg.dataset.title || '這一頁'}</h4>${guideHtml(pg.dataset.guide)}`, pg, true);
      if (go) { const b = document.querySelector(`#tabs button[data-tab="${go.dataset.go}"]`); if (b) { closePop(); b.click(); scrollTo({ top: 0 }); } else if (window.WS) WS.side(go.dataset.go); return; }
      if (pop && !pop.hidden && (!e.target.closest('#hpop') || e.target.closest('.hp-x'))) closePop();
    });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') closePop(); });
    addEventListener('resize', closePop);
  });
})();
