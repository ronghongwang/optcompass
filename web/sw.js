/* 期權羅盤 service worker
   - 介面檔案：先連網路（4 秒內沒回應就用快取），確保改版後馬上生效，離線也能開
   - 盤後資料 API：連不上時回傳上次成功的結果
   - 即時報價 API：一律走網路，不快取 */
const CACHE = 'optcompass-v10';
const SHELL = [
  './', 'style.css', 'workspace.css', 'guide.css', 'pwa.css',
  'vendor/lightweight-charts.standalone.production.js', 'app.js', 'guide.js', 'evidence.js', 'handoff.js', 'stop.js', 'terrain.js', 'workspace.js', 'pwa.js',
  'manifest.webmanifest', 'icons/icon.svg', 'icons/icon-192.png', 'icons/icon-512.png', 'icons/apple-touch-icon.png',
];
const API_FALLBACK = ['/api/eod', '/api/insight', '/api/history', '/api/terrain', '/api/handoff', '/api/kline', '/api/qfr', '/api/review'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

async function networkFirst(req, key, timeoutMs) {
  const cache = await caches.open(CACHE);
  const net = fetch(req).then(res => {
    if (res.ok) cache.put(key, res.clone());
    return res;
  });
  try {
    if (!timeoutMs) return await net;
    return await Promise.race([net, new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), timeoutMs))]);
  } catch (err) {
    const hit = await cache.match(key);
    if (hit) { net.catch(() => {}); return hit; }
    return net; // 沒有快取可用：等網路結果（或讓錯誤照常傳回頁面）
  }
}

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const u = new URL(req.url);
  if (u.origin !== location.origin || u.pathname === '/healthz') return;
  if (u.pathname.startsWith('/api/')) {
    if (!API_FALLBACK.includes(u.pathname) || u.searchParams.has('before')) return;
    e.respondWith(networkFirst(req, req));
    return;
  }
  // 頁面導覽一律對應到首頁快取（忽略 #hash 與查詢字串）
  e.respondWith(networkFirst(req, req.mode === 'navigate' ? './' : req, 4000));
});
