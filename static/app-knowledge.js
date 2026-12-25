// Documents: the Docs button and the knowledge base panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let docsOn = store.get("llm_docs", "off") === "on";
let docsCols = null;
try { docsCols = JSON.parse(store.get("llm_docs_cols", "null")); } catch { docsCols = null; }
let kbCollections = [], kbCanEdit = false, kbTimer = null, kbRender = 0;

function showDocs() {
  const label = !docsOn ? "Off" : (docsCols && docsCols.length ? docsCols.join(", ") : "All");
  $("docs").replaceChildren(icon("book"), "Docs", Object.assign(document.createElement("span"), { className: "st", textContent: ": " + label }));
  $("docs").setAttribute("aria-pressed", String(docsOn));
  $("docs").title = docsOn ? "Searching your documents: " + label : "Docs: the model may search your knowledge base";
}
function saveDocs() {
  store.set("llm_docs", docsOn ? "on" : "off");
  store.set("llm_docs_cols", JSON.stringify(docsCols));
  showDocs();
}

async function refreshCollections() {
  try {
    const j = await api("/app/v1/kb");
    kbCollections = j.collections; kbCanEdit = j.can_edit;
    if (docsCols) docsCols = docsCols.filter(c => kbCollections.some(k => k.name === c));
    return j;
  } catch { kbCollections = []; return null; }
}

async function openDocsPop() {
  const pop = $("docsPop");
  if (!pop.hidden) { pop.hidden = true; return; }
  await refreshCollections();
  pop.innerHTML = "";
  const main = document.createElement("label");
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.className = "switch"; cb.checked = docsOn;
  main.append(Object.assign(document.createElement("span"), { textContent: "Search my documents" }), cb);
  pop.appendChild(main);
  const cols = document.createElement("div"); cols.className = "cols";
  if (!kbCollections.length) {
    cols.innerHTML = '<span class="hint" style="margin:0">' + (isAdmin() ? "No documents yet." : "No document collections are shared with you.") + "</span>";
  } else {
    for (const c of kbCollections) {
      const l = document.createElement("label");
      const x = document.createElement("input"); x.type = "checkbox";
      x.checked = !docsCols || !docsCols.length || docsCols.includes(c.name);
      x.onchange = () => {
        const on = [...cols.querySelectorAll("input")].map((i, k) => i.checked ? kbCollections[k].name : null).filter(Boolean);
        docsCols = on.length === kbCollections.length ? null : on;
        if (!on.length) { docsOn = false; cb.checked = false; }
        else if (!docsOn) { docsOn = true; cb.checked = true; }
        saveDocs();
      };
      l.append(x, Object.assign(document.createElement("span"), { textContent: c.name }), Object.assign(document.createElement("small"), { textContent: c.docs }));
      cols.appendChild(l);
    }
  }
  pop.appendChild(cols);
  cb.onchange = () => { docsOn = cb.checked; if (docsOn && docsCols && !docsCols.length) docsCols = null; saveDocs(); };
  if (isAdmin()) pop.appendChild(btn("Manage knowledge base…", () => { pop.hidden = true; openKb(); }));
  showComposerMenu(pop, $("docs"));
}
$("docs").onclick = e => { e.stopPropagation(); openDocsPop(); };
document.addEventListener("click", e => {
  if (!$("docsPop").hidden && !$("docsPop").contains(e.target)) $("docsPop").hidden = true;
});

async function openKb(select) {
  openSheet("kbPanel");
  kbDropText();
  await renderKb(select);
}
async function renderKb(select) {
  clearTimeout(kbTimer);
  const turn = ++kbRender;  // a newer call (another collection, the progress timer) takes over
  const prev = select || $("kbColl").value;
  const j0 = await refreshCollections();
  if (turn !== kbRender) return;
  if (!j0) { $("kbDocs").textContent = "The knowledge base isn't available."; return; }
  const sel = $("kbColl"); sel.innerHTML = "";
  for (const c of kbCollections) sel.appendChild(new Option(`${c.name} (${c.docs} file${c.docs === 1 ? "" : "s"})`, c.name));
  if (kbCollections.some(c => c.name === prev)) sel.value = prev;
  $("kbOwner").hidden = !kbCanEdit;
  $("kbDelColl").hidden = !kbCollections.length;
  $("kbDrop").hidden = !kbCanEdit || !kbCollections.length;
  const box = $("kbDocs");
  if (!kbCollections.length) {
    box.innerHTML = kbCanEdit ? '<div class="hint">Create a collection (for example "Work" or "Manuals"), then upload files into it.</div>'
                              : '<div class="hint">No documents yet. The server owner can add them from the PC.</div>';
    return;
  }
  let j;
  try { j = await api("/app/v1/kb?collection=" + encodeURIComponent(sel.value)); }
  catch (e) { if (turn === kbRender) box.textContent = "Could not load the files: " + e.message; return; }
  if (turn !== kbRender) return;
  box.innerHTML = "";
  const files = Object.assign(document.createElement("div"), { className: "cells" });
  if (j0.embeddings !== "ok") box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: j0.embeddings === "loading" ? "The embedding model is loading; new files are indexed when it's ready."
               : "No embedding model is running, so documents are searched by keywords only." }));
  let busy = false;
  if (!j.docs.length) box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: kbCanEdit ? "No files in this collection yet. Drop some above." : "No files in this collection." }));
  for (const d of j.docs) {
    let detail, kind = "";
    const unread = d.scans ? d.scans.pages - d.scans.read : 0, scanning = d.scans && unread > d.scans.failed;
    if (d.status === "ready") detail = `${gb(d.size)} · ${d.chunks} passages · ${d.search}` +
      (unread ? ` · ${unread} scanned page${unread > 1 ? "s" : ""} not read${scanning ? " yet" : ""}` : "");
    else if (d.status === "error") { kind = "st-error"; detail = "failed: " + (d.error || "unknown error"); }
    else {
      busy = true; kind = "st-busy";
      detail = d.status === "indexing" && d.progress ? `indexing ${Math.floor(d.progress[0] / d.progress[1] * 100)}%`
        : d.status === "indexing" && scanning ? `reading scanned pages, ${d.scans.read} of ${d.scans.pages} done…` : d.status + "…";
    }
    const row = listRow({ picture: "file", name: d.name, detail, kind });
    const open = document.createElement("a");
    open.href = "/app/v1/kb/file/" + d.id; open.target = "_blank"; open.className = "button"; open.textContent = "Open";
    row.append(open);
    if (kbCanEdit) row.append(moreBtn("More about " + d.name, [
      { label: "Re-index", icon: "retry", title: "Read the file again",
        run: async () => { await api(`/app/v1/kb/docs/${d.id}/reindex`, { method: "POST" }); renderKb(); } },
      { label: "Delete…", icon: "trash", danger: true, run: async () => {
        if (!await ask({ title: `Delete “${d.name}”?`, message: "The knowledge base no longer finds it.", action: "Delete", danger: true })) return;
        await api("/app/v1/kb/docs/" + d.id, { method: "DELETE" }); renderKb(); } }]));
    files.appendChild(row);
  }
  if (j.docs.length) box.appendChild(files);
  if (busy && $("kbPanel").open) kbTimer = setTimeout(renderKb, 1500);
}

function kbDropText(busy = "") {
  $("kbDrop").replaceChildren(icon("file"), Object.assign(document.createElement("strong"), { textContent: busy || "Add files" }),
    Object.assign(document.createElement("small"), { textContent: "Choose them or drop them here. PDF, PNG, JPEG, Word, PowerPoint, Excel and text · the chat model reads scanned pages when it has time" }));
}
async function kbUpload(files) {
  const coll = $("kbColl").value;
  if (!coll || !files.length) return;
  const fd = new FormData();
  fd.append("collection", coll);
  for (const f of files) fd.append("files", f);
  const h = headers(); delete h["Content-Type"];
  kbDropText(`Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`);
  try {
    const r = await fetch("/app/v1/kb/upload", { method: "POST", headers: h, body: fd });
    if (needSignIn(r)) return;
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    if (j.errors.length) say(j.errors.join("\n"), "Some files were not added");
  } catch (e) { say("Upload failed: " + e.message); }
  kbDropText();
  renderKb();
}

$("kbColl").onchange = () => renderKb();
$("kbNewColl").onclick = async () => {
  const name = await ask({ title: "New collection", action: "Create", field: { placeholder: "Work, Manuals, Recipes" } });
  if (!name) return;
  try { const j = await api("/app/v1/kb/collections", { method: "POST", body: JSON.stringify({ name }) }); renderKb(j.name); }
  catch (e) { say(e.message); }
};
$("kbDelColl").onclick = () => report(async () => {
  const c = $("kbColl").value;
  if (!c || !await ask({ title: `Delete “${c}” and all its files?`, message: "This can't be undone.", action: "Delete", danger: true })) return;
  await api("/app/v1/kb/collections/" + encodeURIComponent(c), { method: "DELETE" });
  renderKb();
});
$("kbDrop").onclick = () => $("kbFiles").click();
$("kbFiles").onchange = () => { kbUpload([...$("kbFiles").files]); $("kbFiles").value = ""; };
$("kbDrop").addEventListener("dragover", e => { e.preventDefault(); $("kbDrop").classList.add("over"); });
$("kbDrop").addEventListener("dragleave", () => $("kbDrop").classList.remove("over"));
$("kbDrop").addEventListener("drop", e => { e.preventDefault(); $("kbDrop").classList.remove("over"); kbUpload([...e.dataTransfer.files]); });
$("kbBtn").onclick = () => fromSettings(openKb);
$("kbPanel").addEventListener("close", () => clearTimeout(kbTimer));
