// Sidebar actions use metadata only. Folder names exist while they contain chats.
"use strict";
const selectedChats = new Set();
let searchTimer, searchVersion = 0, organizing = false;
function setChatFolders(names) {
  for (const select of [$("chatFilter"), $("moveChats")]) {
    const previous = select.value;
    while (select.options.length > 3) select.remove(3);
    for (const name of names) select.add(new Option("▸ " + name, "folder:" + name));
    select.value = previous;
    if (select.selectedIndex < 0) select.selectedIndex = 0;
  }
}
function organizationError(message) {
  $("organizeError").textContent = message;
  $("organizeError").hidden = !message;
}
function updateSelection() {
  $("picked").textContent = selectedChats.size + " selected";
  for (const id of ["addStar", "removeStar", "moveChats"]) $(id).disabled = organizing || !selectedChats.size;
}
function selectMode(enabled) {
  selectedChats.clear();
  $("bulkChats").hidden = !enabled;
  $("selectChats").textContent = enabled ? "Done" : "Select";
  $("selectChats").setAttribute("aria-pressed", String(enabled));
  updateSelection();
  renderSidebar();
}
async function refreshChats() {
  clearTimeout(searchTimer);
  const version = ++searchVersion;
  const q = $("search").value.trim(), filter = $("chatFilter").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (filter === "favorites") params.set("favorites", "true");
  if (filter === "none") params.set("folder", "");
  if (filter.startsWith("folder:")) params.set("folder", filter.slice(7));
  try {
    const result = await api("/app/v1/conversations?" + params);
    if (version !== searchVersion) return;
    setChatFolders(result.folders || []);
    if ($("chatFilter").value !== filter) return refreshChats();
    if (q || filter !== "all") searchHits = result.chats;
    else { chats = result.chats; searchHits = null; }
    organizationError("");
    renderSidebar();
  } catch (e) {
    if (version === searchVersion) organizationError(e.message);
  }
}
function onSearch() {
  clearTimeout(searchTimer);
  searchVersion++;
  selectedChats.clear(); updateSelection();
  searchHits = [];
  renderSidebar();
  searchTimer = setTimeout(refreshChats, 250);
}
async function organize(ids, change) {
  if (organizing || !ids.length) return;
  organizing = true; updateSelection();
  try {
    // A new conversation may still be making its first PUT.
    await Promise.all(ids.map(id => loadedChats.get(id)?._saving));
    await api("/app/v1/conversations", {method: "PATCH", body: JSON.stringify({ids, ...change})});
    const changed = new Set(ids);
    for (const c of chats) if (changed.has(c.id)) Object.assign(c, change);
    selectMode(false);
    await refreshChats();
  } catch (e) { organizationError(e.message); }
  finally { organizing = false; updateSelection(); }
}
$("selectChats").onclick = () => selectMode($("bulkChats").hidden);
$("chatFilter").onchange = () => { selectMode(false); refreshChats(); };
$("addStar").onclick = () => organize([...selectedChats], {favorite: true});
$("removeStar").onclick = () => organize([...selectedChats], {favorite: false});
$("moveChats").onchange = e => {
  const value = e.target.value;
  e.target.value = "";
  if (!value) return;
  const folder = value === "new" ? prompt("New folder name (up to 64 characters)")?.trim()
    : value === "none" ? "" : value.slice(7);
  if (value !== "new" || folder) organize([...selectedChats], {folder});
};

// Search rendered message text without rewriting sanitized Markdown, code or reasoning.
let findTimer, matches = [], matchIndex = 0;
function clearMatches() {
  clearTimeout(findTimer);
  matches = []; matchIndex = 0;
  window.CSS?.highlights?.delete("chat-match");
  $("messages").querySelector(".found")?.classList.remove("found");
  $("findCount").textContent = "";
}
function closeFind() {
  if ($("findBar").hidden) return;
  clearMatches();
  $("findBar").hidden = true;
  $("findQuery").value = "";
}
function showMatch(step) {
  if (!matches.length) return;
  matchIndex = (matchIndex + step + matches.length) % matches.length;
  const range = matches[matchIndex];
  if (!range.startContainer.isConnected || !range.startContainer.parentElement?.closest(".bubble")) {
    scheduleFind(); return;
  }
  const target = range.startContainer.parentElement;
  $("messages").querySelector(".found")?.classList.remove("found");
  target.closest(".bubble").classList.add("found");
  if (window.CSS?.highlights) CSS.highlights.set("chat-match", new Highlight(range));
  target.scrollIntoView({block: "nearest"});
  const chat = $("chat"), rect = range.getBoundingClientRect();
  chat.scrollTop += rect.top - chat.getBoundingClientRect().top - chat.clientHeight / 2;
  $("findCount").textContent = (matchIndex + 1) + "/" + matches.length + (matches.length === 1000 ? "+" : "");
}
function findText() {
  clearMatches();
  const q = $("findQuery").value.trim();
  if (!q) return;
  const pattern = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
  for (const root of $("messages").querySelectorAll(".user .bubble, .assistant .md")) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node; (node = walker.nextNode());) {
      if (node.parentElement.closest(".code-actions, .chips, .imgs, .reasoning, [hidden]")) continue;
      for (const match of node.data.matchAll(pattern)) {
        const range = document.createRange();
        range.setStart(node, match.index); range.setEnd(node, match.index + match[0].length);
        matches.push(range);
        if (matches.length === 1000) return showMatch(0);
      }
    }
  }
  if (matches.length) showMatch(0); else $("findCount").textContent = "0/0";
}
function scheduleFind() {
  clearMatches();
  findTimer = setTimeout(findText, 150);
}
$("findOpen").onclick = () => {
  closeSidebar(); $("findBar").hidden = false; $("findQuery").focus();
};
$("findClose").onclick = () => { closeFind(); $("input").focus(); };
$("findQuery").oninput = scheduleFind;
$("findPrev").onclick = () => showMatch(-1);
$("findNext").onclick = () => showMatch(1);
$("findBar").onkeydown = e => {
  if (e.key === "Escape") { e.preventDefault(); $("findClose").click(); }
  if (e.key === "Enter" && e.target === $("findQuery")) {
    e.preventDefault(); showMatch(e.shiftKey ? -1 : 1);
  }
};
