// The Tools panel, and the words that the page shows for a tool.
// The server enforces tool permissions. The chat uses the list for attachment previews.
"use strict";
// The words for the server's tools that find sources, the same ones as in llmserver/lookups.py. "step" is for a call
// that wasn't in the plan. Other tools go by their own name.
const searchFailed = x => `Search failed (${x.query}): ${x.error}`;
const lookupWords = {
  web_search: {
    icon: "globe", name: "Search web", step: "Search the web",
    running: x => `Searching the web: ${x.query}…`, done: x => `Searched the web: ${x.query}`, failed: searchFailed,
  },
  search_documents: {
    icon: "book", name: "Search documents", step: "Search documents",
    running: x => `Searching your documents: ${x.query}…`, done: x => `Searched your documents: ${x.query}`, failed: searchFailed,
  },
  read_document: {
    icon: "book", name: "Read a document", step: "Read a document",
    running: x => `Reading ${x.query}${x.part ? `, part ${x.part}` : ""}…`, done: x => `Read ${x.query}`,
    failed: x => `Could not read ${x.query}: ${x.error}`,
  },
};
// The two searches don't give their name in an event.
const toolName = event => event.tool || (event.kind === "web" ? "web_search" : "search_documents");
function toolWords(event) {
  const q = event.query ? `: ${event.query}` : "";
  return event.kind !== "tool" && lookupWords[toolName(event)] || {
    icon: "tool", running: x => `Using ${x.tool}${q}… ${x.progress || ""}`.trimEnd(), done: x => `Used ${x.tool}${q}`, failed: x => `${x.tool} failed${q}: ${x.error}`,
  };
}
let myTools = [];   // [{name, description}] the server lets this account use

function userZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch { return null; } }
function tableToolOn() { return myTools.some(t => t.name === "analyze_table"); }
async function loadTools() {
  try { myTools = (await api("/api/tools")).tools.filter(t => t.available !== false && (t.enabled !== false)); }
  catch (e) {
    if (e.status < 500) myTools = [];
    else setTimeout(loadTools, 15000);      // the server is starting again: without this list, SQL mode would stay off
  }
  showSqlMode();
}

async function openToolsPanel() {
  openSheet("toolsPanel");
  $("toolsPanel").querySelector(".body").scrollTop = 0;
  await renderToolsPanel();
}
async function renderToolsPanel(j) {
  const box = $("toolsList");
  if (!j) listStatus(box, "Loading tools…");
  try { j = j || await api("/api/tools"); }
  catch (e) { listStatus(box, e.message, renderToolsPanel); return; }
  $("toolsFolder").textContent = j.folder ? "Tools folder: " + j.folder : "";
  box.innerHTML = "";
  for (const p of j.problems || []) {
    const d = document.createElement("div"); d.className = "hint st-error";
    d.textContent = `${p.file}: ${p.error}`; box.appendChild(d);
  }
  for (const t of j.tools) {
    const row = document.createElement("label"); row.className = "trow";
    const x = document.createElement("input"); x.type = "checkbox"; x.className = "switch"; x.checked = t.enabled;
    x.title = "Switched on: offered to the model";
    x.onchange = async () => {
      try { await api("/api/tools/" + encodeURIComponent(t.name), { method: "PATCH", body: JSON.stringify({ enabled: x.checked }) }); }
      catch (e) { say(e.message); x.checked = !x.checked; }
      loadTools();
    };
    const n = document.createElement("div"); n.className = "n";
    const b = document.createElement("strong"); b.textContent = t.name;
    const s = document.createElement("small");
    s.textContent = `${t.source}${t.requires === "web" ? " · only for people allowed web search" : t.requires === "database" ? " · set up in Settings > SQL Server" : ""} · ${t.description}`;
    n.append(b, s);
    row.append(n, x); box.appendChild(row);
  }
}
$("toolsBtn").onclick = () => fromSettings(openToolsPanel);
$("toolsReload").onclick = async () => {
  try { await renderToolsPanel(await api("/api/tools/reload", { method: "POST" }).then(() => api("/api/tools"))); }
  catch (e) { say(e.message); }
  loadTools();
};
