// Service worker for the chat page (served as /sw.js so it covers the whole site). It makes the
// page installable as an app on a phone's home screen, and shows a short "can't reach the server"
// page instead of the browser's error when the network is down.
// It deliberately caches NOTHING: every page, script and reply comes from the server, so after an
// update the browser never mixes old and new files, and no chat or file is kept on the device by it.
"use strict";

const OFFLINE = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>LLM Chat</title>
<style>body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;
font:16px/1.5 system-ui,-apple-system,sans-serif;background:#f7f7f5;color:#1d1d1b;padding:16px;text-align:center}
@media (prefers-color-scheme: dark){body{background:#161615;color:#ececea}}
button{font:inherit;padding:10px 18px;border-radius:10px;border:none;background:#2f6f5e;color:#fff}</style>
</head><body><div><h1 style="font-size:20px">Can't reach the server</h1>
<p>Check your connection (or that the server is on), then try again.</p>
<button onclick="location.reload()">Try again</button></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  if (event.request.mode !== "navigate") return;  // scripts, API calls, files: the browser's normal way
  event.respondWith(fetch(event.request).catch(() => new Response(OFFLINE, {
    status: 503, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } })));
});
