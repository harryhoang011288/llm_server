// Documents: the Docs button and the knowledge base panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let docsOn = store.get("llm_docs", "off") === "on";
let docsCols = null;
try { docsCols = JSON.parse(store.get("llm_docs_cols", "null")); } catch { docsCols = null; }
let kbCollections = [], kbCanEdit = false, kbTimer = null, kbRender = 0;

function showDocs() {
  const label = !docsOn ? "Off" : (docsCols && docsCols.length ? docsCols.join(", ") : "All");
  $("docs").innerHTML = 'Docs<span class="st">: ' + label.replace(/[<>&]/g, "") + "</span>";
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
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = docsOn;
  main.append(cb, document.createTextNode("Search my documents"));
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
      l.append(x, document.createTextNode(`${c.name} (${c.docs})`));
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
  $("kbPanel").classList.add("open");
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
  if (j0.embeddings !== "ok") box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: j0.embeddings === "loading" ? "The embedding model is loading; new files are indexed when it's ready."
               : "No embedding model is running, so documents are searched by keywords only." }));
  let busy = false;
  if (!j.docs.length) box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: kbCanEdit ? "No files in this collection yet. Drop some above." : "No files in this collection." }));
  for (const d of j.docs) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = d.name;
    const st = document.createElement("span"); st.className = "sz";
    const unread = d.scans ? d.scans.pages - d.scans.read : 0, scanning = d.scans && unread > d.scans.failed;
    if (d.status === "ready") {
      st.classList.add("st-ready"); st.textContent = `${gb(d.size)} · ${d.chunks} passages · ${d.search}`;
      if (unread) st.textContent += ` · ${unread} scanned page${unread > 1 ? "s" : ""} not read${scanning ? " yet" : ""}`;
    }
    else if (d.status === "error") { st.classList.add("st-error"); st.textContent = "failed: " + (d.error || "unknown error"); }
    else {
      busy = true; st.classList.add("st-busy");
      st.textContent = d.status === "indexing" && d.progress ? `indexing ${Math.floor(d.progress[0] / d.progress[1] * 100)}%`
        : d.status === "indexing" && scanning ? `reading scanned pages, ${d.scans.read} of ${d.scans.pages} done…` : d.status + "…";
    }
    row.append(n, st);
    const open = document.createElement("a"); open.href = "/app/v1/kb/file/" + d.id; open.target = "_blank";
    open.textContent = "Open"; open.style.fontSize = "12px"; open.style.color = "var(--accent)";
    row.appendChild(open);
    if (kbCanEdit) {
      row.appendChild(btn("Re-index", async () => { await api(`/app/v1/kb/docs/${d.id}/reindex`, { method: "POST" }); renderKb(); }));
      row.appendChild(btn("Delete", async () => {
        if (!confirm(`Delete ${d.name} from the knowledge base?`)) return;
        await api("/app/v1/kb/docs/" + d.id, { method: "DELETE" }); renderKb(); }));
    }
    box.appendChild(row);
  }
  if (busy && $("kbPanel").classList.contains("open")) kbTimer = setTimeout(renderKb, 1500);
}

async function kbUpload(files) {
  const coll = $("kbColl").value;
  if (!coll || !files.length) return;
  const fd = new FormData();
  fd.append("collection", coll);
  for (const f of files) fd.append("files", f);
  const h = headers(); delete h["Content-Type"];
  $("kbDrop").textContent = `Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`;
  try {
    const r = await fetch("/app/v1/kb/upload", { method: "POST", headers: h, body: fd });
    if (needSignIn(r)) return;
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    if (j.errors.length) alert("Some files were not added:\n" + j.errors.join("\n"));
  } catch (e) { alert("Upload failed: " + e.message); }
  $("kbDrop").innerHTML = 'Drop files here or click to choose<br><small>PDF, PNG, JPEG, Word, PowerPoint, Excel and text · the chat model reads scanned pages when it has time</small>';
  renderKb();
}

$("kbColl").onchange = () => renderKb();
$("kbNewColl").onclick = async () => {
  const name = prompt("Name for the new collection (e.g. Work, Manuals, Recipes):");
  if (!name) return;
  try { const j = await api("/app/v1/kb/collections", { method: "POST", body: JSON.stringify({ name }) }); renderKb(j.name); }
  catch (e) { alert(e.message); }
};
$("kbDelColl").onclick = () => report(async () => {
  const c = $("kbColl").value;
  if (!c || !confirm(`Delete the collection "${c}" and all its files?`)) return;
  await api("/app/v1/kb/collections/" + encodeURIComponent(c), { method: "DELETE" });
  renderKb();
});
$("kbDrop").onclick = () => $("kbFiles").click();
$("kbFiles").onchange = () => { kbUpload([...$("kbFiles").files]); $("kbFiles").value = ""; };
$("kbDrop").addEventListener("dragover", e => { e.preventDefault(); $("kbDrop").classList.add("over"); });
$("kbDrop").addEventListener("dragleave", () => $("kbDrop").classList.remove("over"));
$("kbDrop").addEventListener("drop", e => { e.preventDefault(); $("kbDrop").classList.remove("over"); kbUpload([...e.dataTransfer.files]); });
$("kbBtn").onclick = () => { $("settings").classList.remove("open"); openKb(); };
$("kbClose").onclick = () => { $("kbPanel").classList.remove("open"); clearTimeout(kbTimer); };
$("kbPanel").onclick = e => { if (e.target.id === "kbPanel") { $("kbPanel").classList.remove("open"); clearTimeout(kbTimer); } };
