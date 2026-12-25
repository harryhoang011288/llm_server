// The model manager (local models, downloads, Hugging Face search).
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const gb = b => b < 1024 ** 2 ? Math.max(1, Math.round(b / 1024)) + " KB"
                : b < 1024 ** 3 ? Math.round(b / 1024 ** 2) + " MB"
                : (b / 1024 ** 3).toFixed(b >= 10 * 1024 ** 3 ? 0 : 1) + " GB";
let modelsTimer = null;
function filterModels() {
  const query = $("filterModels").value.trim().toLowerCase();
  const rows = [...$("localModels").querySelectorAll(".mrow")];
  for (const row of rows) row.hidden = !row.querySelector(".n").textContent.toLowerCase().includes(query);
  $("noModelMatches").hidden = !rows.length || rows.some(row => !row.hidden);
  $("filterBox").hidden = rows.length < 6 && !query;      // a short list needs no filter
}
$("filterModels").oninput = filterModels;

function openModels() { openSheet("models"); refreshModels(); }

async function refreshModels() {
  clearTimeout(modelsTimer);
  let j;
  try { j = await api("/api/models"); }
  catch (e) { $("localModels").textContent = "Could not load models: " + e.message; return; }
  $("vramNote").textContent = j.device === "cpu"
    ? `No GPU: models run on the processor${j.ram_gb ? ` (RAM: ${j.ram_gb} GB)` : ""}. Small models (2B to 9B) are fastest.`
    : (j.vram_gb ? `GPU memory: ${j.vram_gb} GB` : "");
  const box = $("localModels"); box.innerHTML = "";
  const inUse = j.models.find(m => m.active);
  // A small model of the same family can draft for the one in use (the server checks the family).
  const canDraft = m => j.can_switch && inUse && !m.active && m.size * 4 <= inUse.size;
  if (!j.models.length) box.innerHTML = '<div class="hint">No models yet. Search below to download one.</div>';
  for (const m of j.models) {
    const row = listRow({ picture: "cube", name: m.name, detail: gb(m.size), badges: [m.vision && "vision",
      m.active ? [j.status === "loading" ? "loading…" : "in use", "active"] : m.draft && "draft"] });
    if (m.folder !== ".") row.querySelector(".n").title = m.folder;
    if (!m.active) {
      if (j.can_switch) row.appendChild(btn("Use", () => useModel(m)));
      const items = [{ label: "Delete…", icon: "trash", danger: true, run: () => deleteModel(m) }];
      if (m.draft) items.unshift({ label: "Stop using as draft", icon: "stop", run: () => setDraftModel(""), title: "Stop using it as the draft model" });
      else if (canDraft(m)) items.unshift({ label: "Use as draft", icon: "gauge", run: () => setDraftModel(m.path),
        title: "Let this small model guess ahead for the model in use, so replies come faster (it must be the same family)" });
      row.appendChild(moreBtn("More about " + m.name, items));
    }
    box.appendChild(row);
  }
  filterModels();
  $("dlSection").hidden = !j.downloads.length;
  const dbox = $("downloads"); dbox.innerHTML = "";
  let active = false;
  for (const d of j.downloads) {
    const pct = d.total ? Math.floor(d.done / d.total * 100) : 0;
    const waiting = d.status === "downloading" || d.status === "queued";
    if (waiting) active = true;
    const row = listRow({ picture: "download", name: d.name, kind: d.status === "error" ? "st-error" : "", detail: waiting
      ? d.total ? `${pct}% of ${gb(d.total)} · ${(d.speed / 1024 ** 2).toFixed(1)} MB/s` : "starting…"
      : d.status === "error" ? "failed: " + d.error : d.status });
    row.querySelector(".n").title = d.repo;
    if (waiting || d.status === "error")
      row.appendChild(btn(d.status === "error" ? "Remove" : "Cancel", async () => {
        await api(`/api/downloads/${d.id}/cancel`, { method: "POST" }); refreshModels(); }));
    if (d.status === "downloading") {
      const bar = document.createElement("div"); bar.className = "bar";
      bar.innerHTML = `<div style="width:${pct}%"></div>`; row.querySelector(".txt").appendChild(bar);
    }
    dbox.appendChild(row);
  }
  if ($("models").open && (active || j.status === "loading"))
    modelsTimer = setTimeout(refreshModels, 1000);
}

async function useModel(m) {
  try {
    await api("/api/models/activate", { method: "POST", body: JSON.stringify({ path: m.path }) });
    engineChanging("loading", loadInfo);
    refreshModels();
  } catch (e) { say(e.message); }
}

async function deleteModel(m) {
  if (!await ask({ title: `Delete “${m.name}”?`, message: `This frees ${gb(m.size)}. To use the model again, download it again.`,
                   action: "Delete", danger: true })) return;
  try { await api("/api/models/delete", { method: "POST", body: JSON.stringify({ path: m.path }) }); }
  catch (e) { say(e.message); }
  refreshModels();
}

async function hfSearch(q) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Searching…</div>';
  try {
    const j = await api("/api/hf/search?q=" + encodeURIComponent(q));
    box.innerHTML = "";
    if (!j.results.length) { box.innerHTML = '<div class="hint">No GGUF models found.</div>'; return; }
    const found = Object.assign(document.createElement("div"), { className: "cells" });
    for (const r of j.results)
      found.appendChild(listRow({ picture: "cube", name: r.id, detail: `${fmtK(r.downloads)} downloads`, open: () => hfFiles(r.id) }));
    box.appendChild(found);
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

async function hfFiles(repo) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Loading files…</div>';
  try {
    const j = await api("/api/hf/files?repo=" + encodeURIComponent(repo));
    box.innerHTML = "";
    const head = document.createElement("div"); head.className = "lead";
    const t = document.createElement("strong"); t.textContent = repo;
    const back = iconBtn("back", "Back", () => hfSearch($("hfQuery").value || repo.split("/")[1]), "Back to the search results");
    back.className = "round";
    head.append(back, t);
    box.appendChild(head);
    const files = Object.assign(document.createElement("div"), { className: "cells" });
    let vision = null;
    if (j.mmproj.length) {
      const l = document.createElement("label"); l.className = "row";
      vision = document.createElement("input"); vision.type = "checkbox"; vision.className = "switch"; vision.checked = true;
      l.append(Object.assign(document.createElement("span"), { textContent: `Also download the vision file for images (${gb(j.mmproj[0].size)})` }), vision);
      files.appendChild(l);
    }
    if (!j.files.length) box.appendChild(Object.assign(document.createElement("div"),
                          { className: "hint", textContent: "No single-file GGUF models in this repo." }));
    const labels = [];
    for (const f of j.files) {
      const row = listRow({ picture: "file", name: f.path, detail: gb(f.size), badges: [f.fit] });
      labels.push([row.querySelector(".badge"), f]);
      row.append(btn("Download", async b => {
        b.disabled = true;
        try {
          await api("/api/downloads", { method: "POST", body: JSON.stringify(
            { repo, file: f.path, mmproj: vision && vision.checked ? j.mmproj[0].path : null }) });
          refreshModels();
        } catch (e) { say(e.message); b.disabled = false; }
      }));
      files.appendChild(row);
    }
    // Whether a model fits depends on the vision file that comes with it.
    const showFit = () => { for (const [badge, f] of labels) {
      badge.textContent = vision && vision.checked ? f.fit_vision : f.fit;
      badge.className = "badge " + badge.textContent.replace(" ", "");
    } };
    showFit();
    if (vision) vision.onchange = showFit;
    if (files.childElementCount) box.appendChild(files);
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

$("modelsBtn").onclick = () => { closeSidebar(); openModels(); };
$("modelsBtn2").onclick = () => fromSettings(openModels);
$("models").addEventListener("close", () => clearTimeout(modelsTimer));
$("hfForm").onsubmit = e => { e.preventDefault(); const q = $("hfQuery").value.trim(); if (q) hfSearch(q); };

async function setDraftModel(path) {
  try { await api("/app/v1/settings", { method: "POST", body: JSON.stringify({ draft_model: path, draft: true }) }); }
  catch (e) { say(e.message); return; }
  refreshModels(); setTimeout(refreshEngineSettings, 1500);
}
