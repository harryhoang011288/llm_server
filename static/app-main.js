// Start-up: loads everything once all the other scripts are in.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// Lets a phone add the page to its home screen as an app (sw.js caches nothing). HTTPS or localhost only.
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
(async () => {
  showThinking(); showWeb(); showDocs(); showTools();
  loadInfo();
  await loadMe();
  applyPermissions();
  loadTools();
  try { chats = await Chats.list(); } catch { chats = []; }
  const moved = await importBrowserChats();
  if (moved) { try { chats = await Chats.list(); } catch {} }
  const last = chats.find(c => c.id === store.get("llm_open", ""));
  if (last) await openChat(last); else newChat();
  if (moved) {
    const n = document.createElement("div"); n.className = "memory";
    n.textContent = `Moved ${moved} chat${moved > 1 ? "s" : ""} saved in this browser into your account.`;
    $("messages").prepend(n);
  }
})();
