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
}
$("filterModels").oninput = filterModels;

function openModels() { $("models").classList.add("open"); refreshModels(); }
function closeModels() { $("models").classList.remove("open"); clearTimeout(modelsTimer); }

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
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = m.name;
    if (m.folder !== ".") n.title = m.folder;
    const sz = document.createElement("span"); sz.className = "sz"; sz.textContent = gb(m.size);
    row.append(n, sz);
    if (m.vision) { const v = document.createElement("span"); v.className = "badge"; v.textContent = "vision"; row.appendChild(v); }
    if (m.active) {
      const a = document.createElement("span"); a.className = "badge active";
      a.textContent = j.status === "loading" ? "loading…" : "in use"; row.appendChild(a);
    } else {
      if (m.draft) { const d = document.createElement("span"); d.className = "badge"; d.textContent = "draft"; row.appendChild(d); }
      if (j.can_switch) row.appendChild(btn("Use", () => useModel(m)));
      if (m.draft) row.appendChild(btn("No draft", () => setDraftModel(""), "Stop using it as the draft model"));
      else if (canDraft(m)) row.appendChild(btn("Use as draft", () => setDraftModel(m.path),
        "Let this small model guess ahead for the model in use, so replies come faster (it must be the same family)"));
      row.appendChild(btn("Delete", () => deleteModel(m)));
    }
    box.appendChild(row);
  }
  filterModels();
  $("dlSection").hidden = !j.downloads.length;
  const dbox = $("downloads"); dbox.innerHTML = "";
  let active = false;
  for (const d of j.downloads) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = d.name; n.title = d.repo;
    const pct = d.total ? Math.floor(d.done / d.total * 100) : 0;
    const sz = document.createElement("span"); sz.className = "sz";
    if (d.status === "downloading" || d.status === "queued") {
      active = true;
      sz.textContent = d.total ? `${pct}% of ${gb(d.total)} · ${(d.speed / 1024 ** 2).toFixed(1)} MB/s` : "starting…";
    } else sz.textContent = d.status === "error" ? "failed: " + d.error : d.status;
    row.append(n, sz);
    if (d.status === "downloading" || d.status === "queued" || d.status === "error")
      row.appendChild(btn(d.status === "error" ? "Remove" : "Cancel", async () => {
        await api(`/api/downloads/${d.id}/cancel`, { method: "POST" }); refreshModels(); }));
    if (d.status === "downloading") {
      const bar = document.createElement("div"); bar.className = "bar";
      bar.innerHTML = `<div style="width:${pct}%"></div>`; row.appendChild(bar);
    }
    dbox.appendChild(row);
  }
  if ($("models").classList.contains("open") && (active || j.status === "loading"))
    modelsTimer = setTimeout(refreshModels, 1000);
}

async function useModel(m) {
  try {
    await api("/api/models/activate", { method: "POST", body: JSON.stringify({ path: m.path }) });
    $("model").textContent = m.name + " (loading model, please wait…)";
    setTimeout(loadInfo, 1500);
    refreshModels();
  } catch (e) { alert(e.message); }
}

async function deleteModel(m) {
  if (!confirm(`Delete ${m.name} (${gb(m.size)})?`)) return;
  try { await api("/api/models/delete", { method: "POST", body: JSON.stringify({ path: m.path }) }); }
  catch (e) { alert(e.message); }
  refreshModels();
}

async function hfSearch(q) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Searching…</div>';
  try {
    const j = await api("/api/hf/search?q=" + encodeURIComponent(q));
    box.innerHTML = "";
    if (!j.results.length) { box.innerHTML = '<div class="hint">No GGUF models found.</div>'; return; }
    for (const r of j.results) {
      const row = document.createElement("div"); row.className = "mrow click";
      const n = document.createElement("span"); n.className = "n"; n.textContent = r.id;
      const sz = document.createElement("span"); sz.className = "sz";
      sz.textContent = `${fmtK(r.downloads)} downloads`;
      row.append(n, sz);
      row.onclick = () => hfFiles(r.id);
      box.appendChild(row);
    }
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

async function hfFiles(repo) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Loading files…</div>';
  try {
    const j = await api("/api/hf/files?repo=" + encodeURIComponent(repo));
    box.innerHTML = "";
    const head = document.createElement("div"); head.className = "head";
    const t = document.createElement("strong"); t.textContent = repo;
    head.append(btn("← Back", () => hfSearch($("hfQuery").value || repo.split("/")[1])), t);
    box.appendChild(head);
    let vision = null;
    if (j.mmproj.length) {
      const l = document.createElement("label"); l.className = "hint";
      l.style.display = "flex"; l.style.gap = "6px"; l.style.alignItems = "center";
      vision = document.createElement("input"); vision.type = "checkbox"; vision.checked = true;
      l.append(vision, document.createTextNode(`Also download the vision file for images (${gb(j.mmproj[0].size)})`));
      box.appendChild(l);
    }
    if (!j.files.length) box.appendChild(Object.assign(document.createElement("div"),
                          { className: "hint", textContent: "No single-file GGUF models in this repo." }));
    for (const f of j.files) {
      const row = document.createElement("div"); row.className = "mrow";
      const n = document.createElement("span"); n.className = "n"; n.textContent = f.path;
      const sz = document.createElement("span"); sz.className = "sz"; sz.textContent = gb(f.size);
      const fit = document.createElement("span");
      fit.className = "badge " + f.fit.replace(" ", ""); fit.textContent = f.fit;
      row.append(n, sz, fit, btn("Download", async b => {
        b.disabled = true;
        try {
          await api("/api/downloads", { method: "POST", body: JSON.stringify(
            { repo, file: f.path, mmproj: vision && vision.checked ? j.mmproj[0].path : null }) });
          refreshModels();
        } catch (e) { alert(e.message); b.disabled = false; }
      }));
      box.appendChild(row);
    }
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

$("modelsBtn").onclick = openModels;
$("modelsBtn2").onclick = () => { $("settings").classList.remove("open"); openModels(); };
$("modelsClose").onclick = closeModels;
$("models").onclick = e => { if (e.target.id === "models") closeModels(); };
$("hfForm").onsubmit = e => { e.preventDefault(); const q = $("hfQuery").value.trim(); if (q) hfSearch(q); };

async function setDraftModel(path) {
  try { await api("/api/settings", { method: "POST", body: JSON.stringify({ draft_model: path, draft: true }) }); }
  catch (e) { alert(e.message); return; }
  refreshModels(); setTimeout(refreshEngineSettings, 1500);
}
