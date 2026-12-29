// Start-up: loads everything once all the other scripts are in.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// Lets a phone add the page to its home screen as an app (sw.js caches nothing). HTTPS or localhost only.
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
if (!("popover" in HTMLElement.prototype) || !CSS.supports("color", "light-dark(#000, #fff)"))
  say("The page may look wrong, and its menus won't open. Update the browser, or use another one.", "This browser is too old");
(async () => {
  showDocs();
  const model = loadInfo();
  await loadMe();
  applyPermissions();
  Promise.all([model, loadTools()]).finally(setup.done);
  // Someone quick may have sent a message by now: keep that chat, and text still being typed.
  const listed = async () => {
    try {
      await listChats();
      if (!searchVersion) { searchStatus = ""; organizationError(""); }
    } catch (e) {
      if (!searchVersion) chatListFailed(e);
    }
  };
  await listed();
  const moved = await importBrowserChats();
  if (moved) await listed();
  if (current) renderSidebar();
  else {
    const [chat, unsent] = takeUnsent();
    let typed = $("input").value;
    const last = chats.find(c => c.id === (chat || store.get("llm_open", "")));
    if (last) await openChat(last); else newChat();
    if (unsent !== current.messages[lastIndex("user")]?.text) typed ||= unsent;
    if (typed && !$("input").value) { $("input").value = typed; autoGrow(); }
  }
  if (moved) {
    const n = document.createElement("div"); n.className = "memory";
    n.textContent = `Moved ${moved} chat${moved > 1 ? "s" : ""} saved in this browser into your account.`;
    $("messages").prepend(n);
  }
})();
