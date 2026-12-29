// Light and dark, following the newest words, unsent drafts, times and code buttons. Drafts never leave this tab.
"use strict";
const theme = $("theme");
theme.value = store.get("llm_theme", "dark");
const systemDark = matchMedia("(prefers-color-scheme: dark)");
function isDarkTheme() {
  return theme.value === "dark" || (theme.value === "system" && systemDark.matches);
}
function updateThemeButton() {
  const button = $("appearance");
  const dark = isDarkTheme();
  button.querySelector(".moon").toggleAttribute("hidden", dark);
  button.querySelector(".sun").toggleAttribute("hidden", !dark);
  button.title = dark ? "Switch to light mode" : "Switch to dark mode";
  button.setAttribute("aria-label", button.title);
}
systemDark.addEventListener("change", updateThemeButton);
$("appearance").onclick = () => {
  theme.value = isDarkTheme() ? "light" : "dark";
  theme.dispatchEvent(new Event("change"));
};
function applyTheme() {
  const choice = theme.value || "system";
  document.documentElement.dataset.theme = choice;
  updateThemeButton();
  for (const scheme of ["light", "dark"]) {
    const media = choice === "system" ? "(prefers-color-scheme: " + scheme + ")" : choice === scheme ? "all" : "not all";
    $("syntax-" + scheme).media = media;
    $("bar-" + scheme).media = media;  // the phone's status bar in the home-screen app
  }
}
theme.onchange = () => { store.set("llm_theme", theme.value); applyTheme(); };
applyTheme();

let followReply = true;
function followLatest() {
  followReply = true;
  $("latest").hidden = true;
  scrollDown();
}
$("chat").addEventListener("scroll", () => {
  const chat = $("chat");
  followReply = chat.scrollHeight - chat.clientHeight - chat.scrollTop < 48;
  $("latest").hidden = followReply;
}, { passive: true });
$("latest").onclick = followLatest;
// The messages scroll under the bars at the top and bottom, so they need to know how high these are.
const barSizes = new ResizeObserver(() => {
  $("col").style.setProperty("--head", $("bars").offsetHeight + "px");
  $("col").style.setProperty("--foot", document.querySelector("footer").offsetHeight + "px");
  if (!$("docsPop").hidden) showComposerMenu($("docsPop"), $("docs"));
  scrollDown();
});
barSizes.observe($("bars"));
barSizes.observe(document.querySelector("footer"));
// A phone keyboard can shrink the viewport without changing either bar.
barSizes.observe($("chat"), {box:"border-box"});

let draftTimer = null;
function draftKey(id) {
  return me?.user?.id && id ? "llm_draft:" + me.user.id + ":" + id : null;
}
function saveDraft() {
  clearTimeout(draftTimer);
  const key = draftKey(current && (current.messages.length ? current.id : "new"));
  if (!key) return;
  try {
    const text = messageEdit?.draft ?? $("input").value;
    if (text) sessionStorage.setItem(key, text);
    else sessionStorage.removeItem(key);
  } catch {} // Storage may be disabled.
}
// Put an existing new-chat draft aside while a moved follow-up is being
// reviewed. Restore it on the next empty new chat without mixing prompts.
function holdNewDraft() {
  const key = draftKey("new");
  if (!key || !$("input").value) return;
  try {
    const held = JSON.parse(sessionStorage.getItem(key + ":held") || "[]");
    held.push($("input").value);
    sessionStorage.setItem(key + ":held", JSON.stringify(held));
  } catch {} // Storage may be disabled.
}
function restoreDraft() {
  const key = draftKey(current && (current.messages.length ? current.id : "new"));
  let text = "";
  try {
    if (key) text = sessionStorage.getItem(key) || "";
    if (key && !text && !current.messages.length) {
      const held = JSON.parse(sessionStorage.getItem(key + ":held") || "[]");
      if (held.length) {
        text = held.pop();
        sessionStorage.setItem(key, text);
        sessionStorage.setItem(key + ":held", JSON.stringify(held));
      }
    }
  } catch {}
  $("input").value = text;
  autoGrow();
}
$("input").addEventListener("input", () => {
  clearTimeout(draftTimer);
  draftTimer = setTimeout(saveDraft, 250);
});
window.addEventListener("pagehide", saveDraft);

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
function addTime(actions, message) {
  const date = new Date(message.createdAt);
  if (!Number.isFinite(message.createdAt) || !Number.isFinite(date.getTime())) return;
  const stamp = document.createElement("time");
  stamp.dateTime = date.toISOString();
  stamp.title = date.toLocaleString();
  stamp.textContent = clock.format(date);
  actions.append(stamp);
}

function codeActions(code) {
  const pre = code.parentElement, source = code.textContent;
  const language = (code.className.match(/language-([\w+#.-]+)/i)?.[1] || "text").toLowerCase();
  const bar = document.createElement("div");
  bar.className = "code-actions";
  const copy = btn("Copy", b => copyText(source, b), "Copy code");
  copy.className = "copy-code";
  bar.append(Object.assign(document.createElement("span"), { textContent: language }), copy,
    btn("Download", () => {
      const url = URL.createObjectURL(new Blob([source], { type: "text/plain;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "snippet.txt";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    }, "Save as plain text"));
  if (source.trimEnd().split("\n").length > 16) {
    pre.classList.add("folded");
    const expand = btn("Expand", b => {
      const folded = pre.classList.toggle("folded");
      b.textContent = folded ? "Expand" : "Collapse";
      b.setAttribute("aria-expanded", String(!folded));
    });
    expand.setAttribute("aria-expanded", "false");
    bar.append(expand);
  }
  pre.prepend(bar);
}

document.addEventListener("keydown", e => {
  if (e.defaultPrevented || e.isComposing || e.repeat || e.altKey || menu || document.querySelector("dialog[open]")) return;
  const key = e.key.toLowerCase();
  if (key === "escape" && e.target === $("search")) {
    if (e.target.value) return; // native search clear
    if (narrow.matches) closeSidebar(); else $("input").focus();
    e.preventDefault();
    return;
  }
  if (key === "escape" && !$("docsPop").hidden) {
    closeDocsPop(true);
  } else if (key === "escape" && $("sidebar").classList.contains("open")) closeSidebar();
  else if (key === "escape" && listening) cancelListening();
  else if (key === "escape" && messageEdit) cancelEdit();
  else if (key === "escape" && controller) controller.abort();
  else if ((e.ctrlKey || e.metaKey) && key === ",") openSettings();
  else if ((e.ctrlKey || e.metaKey) && e.shiftKey && key === "o") newChat();
  else if ((e.ctrlKey || e.metaKey) && e.shiftKey && key === shortcut("canvasKey")) {
    const i = lastIndex("assistant");
    if (controller || i < 0) return;
    openCanvas(i);
  } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && key === shortcut("searchKey")) {
    openSidebar();
    $("search").focus();
    $("search").select();
  } else if (key === "/" && !e.ctrlKey && !e.metaKey && !e.target.closest("textarea, input, select, [contenteditable]")) {
    $("input").focus();
  } else return;
  e.preventDefault();
});
