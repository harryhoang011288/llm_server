// The model manager (local models, downloads, Hugging Face search).
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const gb = b => b < 1024 ** 2 ? Math.max(1, Math.round(b / 1024)) + " KB"
                : b < 1024 ** 3 ? Math.round(b / 1024 ** 2) + " MB"
                : (b / 1024 ** 3).toFixed(b >= 10 * 1024 ** 3 ? 0 : 1) + " GB";
let modelsTimer = null, modelsRequest = 0, hfRequest = 0;
let installedSnapshot = "", downloads = [];
function filterModels() {
  const query = $("filterModels").value.trim().toLowerCase();
  const rows = [...$("localModels").querySelectorAll(".mrow")];
  for (const row of rows) row.hidden = !row.dataset.path.toLowerCase().includes(query);
  $("noModelMatches").hidden = !rows.length || rows.some(row => !row.hidden);
  $("filterBox").hidden = rows.length < 6 && !query;      // a short list needs no filter
}
$("filterModels").oninput = filterModels;

function modelListStatus(message, retry) {
  installedSnapshot = "";
  $("filterBox").hidden = $("noModelMatches").hidden = $("dlSection").hidden = true;
  $("vramNote").textContent = "";
  listStatus($("localModels"), message, retry);
}

function openModels() {
  openSheet("models");
  modelListStatus("Loading models…");
  refreshModels();
}

async function refreshModels() {
  clearTimeout(modelsTimer);
  const request = ++modelsRequest;
  let j;
  try { j = await api("/api/models"); }
  catch (e) {
    if (request !== modelsRequest) return;
    modelListStatus("Could not load models. " + e.message, refreshModels);
    return;
  }
  if (request !== modelsRequest) return;
  $("vramNote").textContent = j.device === "cpu"
    ? `No GPU: models run on the processor${j.ram_gb ? ` (RAM: ${j.ram_gb} GB)` : ""}. Small models (2B to 9B) are fastest.`
    : (j.vram_gb ? `GPU memory: ${j.vram_gb} GB` : "");
  // Polling download progress shouldn't interrupt keyboard navigation in the installed list.
  const snapshot = JSON.stringify([j.models, j.status, j.can_switch]);
  if (snapshot !== installedSnapshot) {
    renderInstalled(j);
    installedSnapshot = snapshot;
  }
  downloads = j.downloads;
  renderDownloads();
  if ($("models").open && (downloads.some(downloading) || j.status === "loading"))
    modelsTimer = setTimeout(refreshModels, 1000);
}

function renderInstalled(j) {
  const box = $("localModels"); box.innerHTML = "";
  const inUse = j.models.find(m => m.active);
  const activeBadge = j.status === "error" ? ["load failed", "st-error"]
    : j.status === "loading" ? ["loading…", "st-busy"] : ["in use", "active"];
  // A small model of the same family can draft for the one in use (the server checks the family).
  const canDraft = m => j.can_switch && inUse && !m.active && m.size * 4 <= inUse.size;
  if (!j.models.length) box.innerHTML = '<div class="hint">No models yet. Search below to download one.</div>';
  for (const m of j.models) {
    const row = listRow({ picture: "cube", name: m.name, detail: gb(m.size), badges: [m.vision && "vision",
      m.active ? activeBadge : m.draft && "draft"] });
    row.dataset.path = m.path;
    if (m.folder && m.folder !== ".")
      row.querySelector(".n").after(Object.assign(document.createElement("span"), { className: "sz", textContent: m.folder }));
    if (j.can_switch && (!m.active || j.status === "error")) {
      const action = m.active ? "Retry" : "Use";
      row.append(btn(action, async b => {
        b.disabled = true;
        try { await useModel(m); } finally { b.disabled = false; }
      }, action + " " + m.path));
    }
    if (!m.active) {
      const items = m.draft ? [] : [{ label: "Delete…", danger: true, run: () => deleteModel(m) }];
      if (m.draft) items.unshift({ label: "Stop using as draft", run: () => setDraftModel(""), title: "Stop using it as the draft model" });
      else if (canDraft(m)) items.unshift({ label: "Use as draft", run: () => setDraftModel(m.path),
        title: "Let this small model guess ahead for the model in use, so replies come faster (it must be the same family)" });
      row.appendChild(moreBtn("More about " + m.path, items));
    }
    box.appendChild(row);
  }
  filterModels();
}

const downloading = d => d.status === "downloading" || d.status === "queued";
function renderDownloads() {
  $("dlSection").hidden = !downloads.length;
  const dbox = $("downloads"), focus = document.activeElement.dataset.download;
  dbox.replaceChildren();
  for (const d of downloads) {
    const pct = d.total ? Math.min(100, Math.floor(d.done / d.total * 100)) : 0;
    let detail = d.status;
    if (d.status === "downloading")
      detail = d.total ? `${pct}% of ${gb(d.total)} · ${(d.speed / 1024 ** 2).toFixed(1)} MB/s` : "starting…";
    if (d.status === "error") detail = "failed: " + d.error;
    const row = listRow({ picture: "download", name: d.name, kind: d.status === "error" ? "st-error" : "", detail });
    row.querySelector(".n").title = d.repo;
    if (downloading(d) || d.status === "error") {
      const action = btn(d.status === "error" ? "Remove" : "Cancel", async () => {
        await api(`/api/downloads/${d.id}/cancel`, { method: "POST" }); refreshModels();
      });
      action.dataset.download = d.id;
      action.setAttribute("aria-label", action.textContent + " " + d.name);
      row.append(action);
    }
    if (d.status === "downloading") {
      const bar = document.createElement("div"); bar.className = "bar";
      bar.innerHTML = `<div style="width:${pct}%"></div>`; row.querySelector(".txt").appendChild(bar);
    }
    dbox.appendChild(row);
    if (d.id === focus) row.querySelector("button")?.focus({ preventScroll: true });
  }
  syncDownloadButtons();
}

async function useModel(m) {
  await api("/api/models/activate", { method: "POST", body: JSON.stringify({ path: m.path }) });
  engineChanging("loading", loadInfo);
  await refreshModels();
}

async function deleteModel(m) {
  if (!await ask({ title: `Delete “${m.path}”?`, message: `This frees ${gb(m.size)}. To use the model again, download it again.`,
                   action: "Delete", danger: true })) return;
  try { await api("/api/models/delete", { method: "POST", body: JSON.stringify({ path: m.path }) }); }
  catch (e) { say(e.message); }
  refreshModels();
}

async function hfSearch(q) {
  const box = $("hfResults"), request = ++hfRequest;
  listStatus(box, "Searching…");
  try {
    const j = await api("/api/hf/search?q=" + encodeURIComponent(q));
    if (request !== hfRequest) return;
    if (!j.results.length) return listStatus(box, "No GGUF models found.");
    const found = Object.assign(document.createElement("div"), { className: "cells" });
    for (const r of j.results) {
      const row = listRow({ name: r.id, detail: `${fmtK(r.downloads)} downloads`, open: () => hfFiles(r.id, row) });
      found.append(row);
    }
    box.replaceChildren(found);
  } catch (e) {
    if (request === hfRequest) listStatus(box, e.message, () => hfSearch(q));
  }
}

function syncDownloadButtons() {
  for (const button of $("hfResults").querySelectorAll("button[data-file]")) {
    if (button.dataset.starting) continue;
    const d = downloads.findLast(d => d.repo === button.dataset.repo && d.file === button.dataset.file);
    button.disabled = !!d && downloading(d);
    button.textContent = button.disabled ? (d.status === "queued" ? "Queued" : "Downloading…")
      : d?.status === "error" ? "Retry" : "Download";
  }
}

async function hfFiles(repo, origin) {
  const box = $("hfResults"), request = ++hfRequest;
  // Keep the original list and keyboard position even if the file request fails.
  const head = document.createElement("div"); head.className = "lead";
  const t = document.createElement("strong"); t.textContent = repo;
  const back = iconBtn("back", "Back to search results", () => {
    hfRequest++;
    if (!origin) return hfSearch($("hfQuery").value || repo.split("/")[1]);
    box.replaceChildren(origin.parentElement);
    origin.focus();
  });
  back.className = "round";
  head.append(back, t);
  const status = document.createElement("div");
  listStatus(status, "Loading files…");
  box.replaceChildren(head, status);
  back.focus();
  try {
    const j = await api("/api/hf/files?repo=" + encodeURIComponent(repo));
    if (request !== hfRequest) return;
    if (!j.files.length) return listStatus(status, "No single-file GGUF models in this repo.");
    const files = Object.assign(document.createElement("div"), { className: "cells" });
    let vision = null;
    if (j.mmproj.length) {
      const l = document.createElement("label"); l.className = "row";
      vision = document.createElement("input"); vision.type = "checkbox"; vision.className = "switch"; vision.checked = true;
      l.append(Object.assign(document.createElement("span"), { textContent: `Also download the vision file for images (${gb(j.mmproj[0].size)})` }), vision);
      files.appendChild(l);
    }
    const labels = [];
    for (const f of j.files) {
      const row = listRow({ picture: "file", name: f.path, detail: gb(f.size), badges: [f.fit] });
      labels.push([row.querySelector(".badge"), f]);
      const download = btn("Download", async b => {
        b.disabled = true;
        b.dataset.starting = "true";
        b.textContent = "Starting…";
        try {
          await api("/api/downloads", { method: "POST", body: JSON.stringify(
            { repo, file: f.path, mmproj: vision && vision.checked ? j.mmproj[0].path : null }) });
          await refreshModels();
        } catch (e) { say(e.message); }
        finally {
          delete b.dataset.starting;
          syncDownloadButtons();
        }
      }, "Download " + f.path);
      download.dataset.repo = repo;
      download.dataset.file = f.path;
      row.append(download);
      files.appendChild(row);
    }
    // Whether a model fits depends on the vision file that comes with it.
    const showFit = () => { for (const [badge, f] of labels) {
      const fit = vision && vision.checked ? f.fit_vision : f.fit;
      badge.textContent = fit === "unknown" ? "fit unknown" : fit;
      badge.className = "badge " + fit.replace(" ", "");
    } };
    showFit();
    if (vision) vision.onchange = showFit;
    status.replaceWith(files);
    syncDownloadButtons();
  } catch (e) {
    if (request === hfRequest) listStatus(status, e.message, () => hfFiles(repo, origin));
  }
}

$("modelsBtn").onclick = () => { closeSidebar(); openModels(); };
$("modelsBtn2").onclick = () => fromSettings(openModels);
$("models").addEventListener("close", () => { clearTimeout(modelsTimer); modelsRequest++; });
$("hfQuery").oninput = () => { hfRequest++; $("hfResults").replaceChildren(); };
$("hfForm").onsubmit = e => { e.preventDefault(); const q = $("hfQuery").value.trim(); if (q) hfSearch(q); };

async function setDraftModel(path) {
  try { await api("/app/v1/settings", { method: "POST", body: JSON.stringify({ draft_model: path, draft: true }) }); }
  catch (e) { say(e.message); return; }
  refreshModels(); setTimeout(refreshEngineSettings, 1500);
}
