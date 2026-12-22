/* PWA 與手機版體驗：service worker、安裝提示、離線提示、底部導覽、分頁深連結 */
(() => {
  const $ = s => document.querySelector(s);
  const store = {
    get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} },
  };
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  if ('serviceWorker' in navigator) {
    addEventListener('load', () => navigator.serviceWorker.register('sw.js').catch(() => {}));
  }

  // 狀態列顏色跟著深淺色主題
  const syncThemeColor = () => {
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
    const m = $('meta[name="theme-color"]'); if (m && bg) m.content = bg;
  };
  new MutationObserver(syncThemeColor).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  document.addEventListener('DOMContentLoaded', () => {
    syncThemeColor();
    if (standalone()) document.documentElement.classList.add('standalone');
    const tabs = $('#tabs'), more = $('#tabMore'), sheet = $('#tabsMore');

    // 工具選單
    const setMore = open => { tabs.classList.toggle('open', open); more.setAttribute('aria-expanded', open); };
    const flip = e => { e.stopPropagation(); setMore(!tabs.classList.contains('open')); };
    more.addEventListener('click', flip); $('#wsToolBtn').addEventListener('click', flip);
    document.addEventListener('click', e => { if (!e.target.closest('#tabMore')) setMore(false); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') setMore(false); });

    // 分頁深連結：#chart、#inst…（主畫面捷徑會用到），切換分頁時回到頂端
    const ids = [...tabs.querySelectorAll('button[data-tab]')].map(b => b.dataset.tab);
    const PANES = { overview: 'levels', chips: 'chips', inst: 'inst', events: 'events' }; // 舊分頁的連結改開側欄
    const fromHash = () => {
      const id = location.hash.slice(1);
      if (PANES[id]) { tabs.querySelector('[data-tab="chart"]').click(); WS.side(PANES[id]); return; }
      const b = ids.includes(id) && tabs.querySelector(`button[data-tab="${id}"]`);
      if (b && !b.classList.contains('on')) b.click();
    };
    tabs.addEventListener('click', e => {
      const b = e.target.closest('button[data-tab]'); if (!b) return;
      if (location.hash.slice(1) !== b.dataset.tab) history.replaceState(null, '', b.dataset.tab === ids[0] ? location.pathname : '#' + b.dataset.tab);
      if (e.isTrusted) scrollTo({ top: 0 });
    });
    addEventListener('hashchange', fromHash);
    fromHash();

    // 離線提示
    const off = $('#offline'), syncNet = () => { off.hidden = navigator.onLine; };
    addEventListener('online', syncNet); addEventListener('offline', syncNet); syncNet();

    // 安裝提示：Chrome／Android 用系統安裝視窗，iOS Safari 給加入主畫面的步驟
    const bar = $('#install'), txt = $('#installText'), go = $('#installGo');
    let deferred = null;
    const dismissed = () => store.get('pwaInstallDismissed') === '1';
    const hide = () => { bar.hidden = true; };
    addEventListener('beforeinstallprompt', e => {
      e.preventDefault(); deferred = e;
      if (dismissed() || standalone()) return;
      txt.textContent = '安裝到主畫面，像 App 一樣開啟。'; go.hidden = false; bar.hidden = false;
    });
    go.onclick = async () => {
      if (!deferred) return;
      deferred.prompt(); await deferred.userChoice.catch(() => {}); deferred = null; hide();
    };
    $('#installX').onclick = () => { store.set('pwaInstallDismissed', '1'); hide(); };
    addEventListener('appinstalled', hide);
    if (isIOS && !standalone() && !dismissed()) {
      txt.textContent = '加到主畫面：點瀏覽器的「分享」，再選「加入主畫面」。'; go.hidden = true; bar.hidden = false;
    }
  });
})();
