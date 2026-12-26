// The sidebar: folders, selecting, moving and searching chats, and finding text in the open one.
// Sidebar actions use metadata only. Folder names exist while they contain chats.
"use strict";
const selectedChats = new Set();
let searchTimer, searchVersion = 0, organizing = false;
let searchStatus = "";
function setChatFolders(names) {
  for (const select of [$("chatFilter"), $("moveChats")]) {
    const previous = select.value;
    select.querySelector("optgroup")?.remove();
    if (names.length) {
      const folders = Object.assign(document.createElement("optgroup"), { label: "Folders" });
      folders.append(...names.map(name => new Option(name, "folder:" + name)));
      select.append(folders);
    }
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
    searchStatus = "";
    organizationError("");
    renderSidebar();
  } catch (e) {
    if (version !== searchVersion) return;
    searchStatus = "Couldn’t load chats.";
    organizationError(e.message);
    renderSidebar();
  }
}
function onSearch(event) {
  clearTimeout(searchTimer);
  searchVersion++;
  organizationError("");
  searchStatus = $("search").value.trim() ? "Searching…" : "Loading chats…";
  searchHits = [];
  if (event.target === $("chatFilter")) {
    selectMode(false);
    refreshChats();
  } else {
    selectedChats.clear(); updateSelection();
    renderSidebar();
    searchTimer = setTimeout(refreshChats, 250);
  }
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
$("chatFilter").onchange = onSearch;
$("addStar").onclick = () => organize([...selectedChats], {favorite: true});
$("removeStar").onclick = () => organize([...selectedChats], {favorite: false});
async function moveChats(ids, value) {
  const folder = value !== "new" ? value === "none" ? "" : value.slice(7)
    : await ask({title: "New folder", action: "Create", field: {placeholder: "Name", max: 64}});
  if (folder !== null) await organize(ids, {folder});
}
$("moveChats").onchange = e => {
  const value = e.target.value;
  e.target.value = "";
  if (value) moveChats([...selectedChats], value);
};
// The folders to choose from are the ones the list's own filter offers.
async function moveChat(meta) {
  const folders = [...$("chatFilter").options].filter(o => o.value.startsWith("folder:") && o.value !== "folder:" + meta.folder);
  const value = await ask({title: "Move to folder", choices: [
    ...folders.map(o => ({label: o.text, value: o.value})),
    ...(meta.folder ? [{label: "No folder", value: "none"}] : []), {label: "New folder…", value: "new"}]});
  if (value) await moveChats([meta.id], value);
}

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
  // A text range can sit below the fold and far across a single code line.
  target.closest("pre.folded")?.querySelector(".code-actions [aria-expanded=false]")?.click();
  target.scrollIntoView({block: "nearest", inline: "nearest"});
  const chat = $("chat"), rect = range.getBoundingClientRect();
  const code = target.closest("pre > code");
  if (code) {
    const bounds = code.getBoundingClientRect();
    if (rect.left < bounds.left || rect.right > bounds.right)
      code.scrollLeft += rect.left - bounds.left - Math.max(0, (bounds.width - rect.width) / 2);
  }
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
