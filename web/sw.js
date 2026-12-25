/* Service Worker do Audio Network Stream (PWA do cliente).
 *
 * Estratégia:
 *  - shell (HTML/CSS/JS/ícones do cliente): cache versionado, network-first para
 *    navegação e stale-while-revalidate para assets estáticos;
 *  - NUNCA faz cache de /api/*, /ws/*, /admin nem de requisições que não sejam GET.
 *  - Se o transmissor ficar inacessível, a página inicial do cliente continua
 *    abrindo a partir do cache e mostra o estado "transmissor inacessível".
 */
"use strict";

var CACHE_NAME = "ans-shell-v2";
var OWN_CACHE_PREFIX = "ans-shell-";
var PRECACHE = [
  "/client",
  "/offline.html",
  "/manifest.json",
  "/static/css/base.css",
  "/static/css/client.css",
  "/static/js/theme.js",
  "/static/js/client.js",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/icon-512-maskable.png",
  "/static/icons/apple-touch-icon.png",
  "/static/icons/favicon.ico",
  "/static/icons/tray.png"
];

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then(function (cache) {
        // allSettled: um arquivo eventualmente ausente não impede a instalação.
        return Promise.allSettled(
          PRECACHE.map(function (url) {
            return fetch(new Request(url, { cache: "reload" })).then(function (response) {
              if (response && response.ok) {
                return cache.put(url, response);
              }
              return undefined;
            });
          })
        );
      })
      .then(function () {
        return self.skipWaiting();
      })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches
      .keys()
      .then(function (keys) {
        return Promise.all(
          keys
            .filter(function (key) {
              return key.indexOf(OWN_CACHE_PREFIX) === 0 && key !== CACHE_NAME;
            })
            .map(function (key) {
              return caches.delete(key);
            })
        );
      })
      .then(function () {
        return self.clients.claim();
      })
  );
});

self.addEventListener("message", function (event) {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

function isExcludedPath(pathname) {
  return (
    pathname.indexOf("/api/") === 0 ||
    pathname.indexOf("/ws/") === 0 ||
    pathname === "/admin" ||
    pathname.indexOf("/admin/") === 0 ||
    pathname === "/sw.js"
  );
}

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") {
    return;
  }
  var url;
  try {
    url = new URL(request.url);
  } catch (err) {
    return;
  }
  if (url.origin !== self.location.origin) {
    return;
  }
  var pathname = url.pathname;
  if (isExcludedPath(pathname)) {
    return; // rede direto, sem cache
  }

  // Navegação: rede primeiro; offline cai para a página do cliente em cache.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then(function (response) {
          if (response && response.ok && pathname === "/client") {
            var clone = response.clone();
            caches.open(CACHE_NAME).then(function (cache) {
              cache.put("/client", clone);
            });
          }
          return response;
        })
        .catch(function () {
          return caches
            .match("/client")
            .then(function (cached) {
              return cached || caches.match("/offline.html");
            })
            .then(function (fallback) {
              return (
                fallback ||
                new Response(
                  "<!doctype html><meta charset='utf-8'><title>Transmissor inacessível</title>" +
                    "<p>Não foi possível falar com o transmissor do Audio Network Stream.</p>",
                  { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } }
                )
              );
            });
        })
    );
    return;
  }

  // Assets estáticos do cliente: cache primeiro, atualizando em segundo plano.
  var isStatic =
    pathname.indexOf("/static/") === 0 || pathname === "/manifest.json" || pathname === "/offline.html";
  if (isStatic) {
    event.respondWith(
      caches.match(request).then(function (cached) {
        var network = fetch(request)
          .then(function (response) {
            if (response && response.ok) {
              var clone = response.clone();
              caches.open(CACHE_NAME).then(function (cache) {
                cache.put(request, clone);
              });
            }
            return response;
          })
          .catch(function () {
            return cached;
          });
        return cached || network;
      })
    );
  }
});
