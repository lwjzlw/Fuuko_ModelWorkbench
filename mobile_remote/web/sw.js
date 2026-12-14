'use strict';
const CACHE = 'mw-remote-shell-v1.13.0';
const SHELL = ['./', 'index.html', 'app.js', 'cli-receipts.js', 'style.css', 'icon.svg', 'manifest.webmanifest', 'markdown.js', 'markdown.css', 'vendor/katex/katex.min.js', 'vendor/katex/katex.min.css'];
self.addEventListener('install', event => event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL))));
self.addEventListener('activate', event => event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('mw-remote-shell-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim())));
self.addEventListener('message', event => { if (event.data?.type === 'SKIP_WAITING') self.skipWaiting(); });
self.addEventListener('fetch', event => {
  const request = event.request, url = new URL(request.url), scope = new URL(self.registration.scope);
  // Never intercept API requests, credentials or messages. Only this app's fixed shell.
  if (request.method !== 'GET' || url.origin !== scope.origin || url.search || request.headers.has('Authorization')) return;
  const relative = url.pathname.slice(scope.pathname.length);
  if (!url.pathname.startsWith(scope.pathname) || !['', ...SHELL.slice(1)].includes(relative) && !/^vendor\/katex\/fonts\/KaTeX_[A-Za-z0-9_-]+\.woff2$/.test(relative)) return;
  event.respondWith(fetch(request).then(response => {
    if (response.ok) {const copy = response.clone(); event.waitUntil(caches.open(CACHE).then(cache => cache.put(request, copy)));}
    return response;
  }).catch(() => caches.match(request).then(cached => cached || Response.error())));
});
