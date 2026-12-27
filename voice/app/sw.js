// Minimal service worker: makes the app installable; shell cached, API never.
// Bump CACHE with every shell change — a stale index.html against a new app.js is the
// failure mode this guards against (the WebView has its own HTTP cache on top of this).
const CACHE = 'comms-v515';
const STATIC = ['/', '/app.css?v=161', '/app.js', '/mdview.js', '/speech.js', '/words.js', '/settings.js', '/reload.js', '/swap.js', '/tour.js', '/noise.js', '/brains.js', /* add-ons */ '/ui-map.json', '/manifest.webmanifest',
                '/icon-192.png', '/icon-512.png',
                '/icons/gear.svg', '/icons/send.svg', '/icons/thinking.svg', '/icons/mic.svg',
                '/fonts/ru-mono.woff2', '/icons/bot.svg', '/icons/clip.svg'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(STATIC)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks =>
    Promise.all(ks.filter(k => k !== CACHE && k !== 'comms-words').map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (url.pathname.startsWith('/api/') || url.pathname === '/app.apk') return;   // network only
  const iconLike = /\.(svg|png|woff2)$/.test(url.pathname);
  if (iconLike) {                                            // cache first: these never change in place
    e.respondWith(caches.match(e.request).then(hit => hit || fetch(e.request).then(r => {
      const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return r;
    })));
    return;
  }
  e.respondWith(                                             // shell: network first, cache fallback
    fetch(e.request).then(r => {
      const copy = r.clone();
      caches.open(CACHE).then(c => c.put(e.request, copy));
      return r;
    }).catch(() => caches.match(e.request))
  );
});
