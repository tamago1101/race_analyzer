// ============================================================================
// Service Worker: GitHub Pages ＋ iPad Safari 完全オフライン動作対応
// 自宅Wi-Fiで一度開けば、外出先（オフライン）でSafariの再読み込みが走っても
// キャッシュ済みのHTML・JSONを即座に返します。
// ============================================================================
const CACHE_NAME = "keiba-analyzer-offline-v1";
const APP_SHELL_FILES = [
  "./",
  "./oracle_race_analyzer.html",
  "./race_name_pedigree_analyzer.html",
  "./oracle_manifest.json"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return Promise.allSettled(
        APP_SHELL_FILES.map((url) => cache.add(url).catch(() => null))
      );
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => {
      return Promise.all(
        keys
          .filter((key) => key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      );
    }).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  // 同一オリジン（GitHub Pages上のHTML/JSON）のみキャッシュ対象にする
  if (url.origin !== self.location.origin) return;

  // クエリパラメータ(?t=...)を除いた正規化キーでもオフライン時に引けるようにする
  const cleanUrl = `${url.origin}${url.pathname}`;

  event.respondWith(
    fetch(req)
      .then((networkRes) => {
        if (networkRes && networkRes.ok) {
          const cloneForExact = networkRes.clone();
          const cloneForClean = networkRes.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(req, cloneForExact).catch(() => {});
            cache.put(cleanUrl, cloneForClean).catch(() => {});
          });
        }
        return networkRes;
      })
      .catch(async () => {
        const cache = await caches.open(CACHE_NAME);
        const cachedExact = await cache.match(req);
        if (cachedExact) return cachedExact;
        const cachedClean = await cache.match(cleanUrl);
        if (cachedClean) return cachedClean;
        if (req.mode === "navigate") {
          const fallbackHtml = await cache.match("./oracle_race_analyzer.html");
          if (fallbackHtml) return fallbackHtml;
        }
        return new Response("Offline", { status: 503, statusText: "Offline" });
      })
  );
});