// Offline fallback, registered only over HTTPS (browsers don't allow service workers on plain HTTP).
// Network first, so a new version always wins when the server is up; the last copy is used when
// it isn't, and the app then says it can't reach the lights. The API is never cached.
const CACHE = 'yeelight-room';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname === '/version') return;
  e.respondWith(
    fetch(e.request)
      .then(r => { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return r; })
      .catch(() => caches.match(e.request))
  );
});
