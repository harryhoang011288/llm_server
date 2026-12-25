// Service worker for the chat page (served as /sw.js so it covers the whole site). It makes the
// page installable as an app on a phone's home screen, and shows a short "can't reach the server"
// page instead of the browser's error when the network is down.
// It deliberately caches NOTHING: every page, script and reply comes from the server, so after an
// update the browser never mixes old and new files, and no chat or file is kept on the device by it.
"use strict";

const OFFLINE = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>LLM Chat</title>
<style>:root{color-scheme:light dark}body{margin:0;min-height:100dvh;display:grid;place-items:center;
font:17px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:light-dark(#fff,#000);color:light-dark(#1d1d1f,#f5f5f7);padding:16px;text-align:center}
h1{margin:0;font-size:22px;letter-spacing:-.015em}p{margin:8px 0 22px;color:light-dark(#67676c,#a1a1a6);font-size:15px}
button{font:inherit;font-weight:600;min-height:46px;padding:0 24px;border-radius:99px;border:0;background:#0071e3;color:#fff}</style>
</head><body><div><h1>Can't reach the server</h1>
<p>Check your connection (or that the server is on), then try again.</p>
<button onclick="location.reload()">Try again</button></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  if (event.request.mode !== "navigate") return;  // scripts, API calls, files: the browser's normal way
  event.respondWith(fetch(event.request).catch(() => new Response(OFFLINE, {
    status: 503, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } })));
});
