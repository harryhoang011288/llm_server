// Documents: the Docs button and the knowledge base panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let docsOn = store.get("llm_docs", "off") === "on";
let docsCols = null;
try { docsCols = JSON.parse(store.get("llm_docs_cols", "null")); } catch { docsCols = null; }
let kbCollections = [], kbCanEdit = false, kbCanWatch = false, kbTimer = null, kbRender = 0;
let kbAll = false;  // show every file of a long list
const KB_ROWS = 200;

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
    kbCollections = j.collections; kbCanEdit = j.can_edit; kbCanWatch = j.can_watch;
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
  if (canManage("documents")) pop.appendChild(btn("Manage knowledge base…", () => { pop.hidden = true; openKb(); }));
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
  $("kbSettings").hidden = !kbCanEdit || !kbCollections.length;
  $("kbTry").hidden = !kbCollections.length;
  const coll = kbCollections.find(c => c.name === sel.value);
  $("kbDrop").hidden = !coll?.can_add;          // an admin, or a role that manages this collection
  $("kbShared").checked = !!coll?.shared;
  $("kbSharedText").textContent = coll?.shared ? "All members who may use documents" : "Only admins, and the members and roles you picked it for under Users";
  $("kbFolderText").textContent = folderText(coll?.folder);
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
  let busy = !!coll?.folder && (!coll.folder.checked || coll.folder.waiting > 0);
  if (!j.docs.length) box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: coll?.can_add ? "No files in this collection yet. Drop some above." : "No files in this collection." }));
  // What needs a look comes first.
  const rank = d => d.status === "error" ? 0 : d.status !== "ready" ? 1 : d.note || d.scans?.failed ? 2 : 3;
  const sorted = j.docs.map((d, i) => [rank(d), i, d]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(x => x[2]);
  for (const d of kbAll ? sorted : sorted.slice(0, KB_ROWS)) {
    let detail, kind = "";
    const unread = d.scans ? d.scans.pages - d.scans.read : 0, scanning = d.scans && unread > d.scans.failed;
    const missing = [unread && `${unread} scanned page${unread > 1 ? "s" : ""} not read${scanning ? " yet" : ""}`, d.note].filter(Boolean);
    if (d.status === "ready") detail = `${gb(d.size)} · ${d.chunks} passages · ${d.search}`;
    else if (d.status === "error") { kind = "st-error"; detail = "failed: " + (d.error || "unknown error"); }
    else {
      busy = true; kind = "st-busy";
      detail = d.status === "indexing" && d.progress ? `indexing ${Math.floor(d.progress[0] / d.progress[1] * 100)}%`
        : d.status === "indexing" && scanning ? `reading scanned pages, ${d.scans.read} of ${d.scans.pages} done…` : d.status + "…";
    }
    const row = listRow({ picture: missing.length && d.status === "ready" ? "warn" : "file", name: d.name, detail, kind });
    if (d.status === "ready") for (const text of missing)
      row.querySelector(".meta").append(Object.assign(document.createElement("span"), { className: "sz warned", textContent: text }));
    const open = document.createElement("a");
    open.href = "/app/v1/kb/file/" + d.id; open.target = "_blank"; open.className = "button"; open.textContent = "Open";
    row.append(open);
    if (coll?.can_add) row.append(moreBtn("More about " + d.name, [
      { label: "Re-index", icon: "retry", title: "Read the file again",
        run: async () => { await api(`/app/v1/kb/docs/${d.id}/reindex`, { method: "POST" }); renderKb(); } },
      { label: "Delete…", icon: "trash", danger: true, run: async () => {
        if (!await ask({ title: `Delete “${d.name}”?`, message: "The knowledge base no longer finds it.", action: "Delete", danger: true })) return;
        await api("/app/v1/kb/docs/" + d.id, { method: "DELETE" }); renderKb(); } }]));
    files.appendChild(row);
  }
  if (sorted.length > files.childElementCount) files.append(Object.assign(document.createElement("button"), { type: "button", className: "row action",
    textContent: `Show all ${sorted.length} files`, onclick: () => { kbAll = true; renderKb(); } }));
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

function folderText(folder) {
  if (!folder) return "New and changed files in it are added by themselves";
  if (!folder.checked) return folder.path + " · looking…";
  const n = (count, what) => `${count} ${what}${count === 1 ? "" : "s"}`;
  return [folder.path, n(folder.files, "file"), folder.skipped && `${n(folder.skipped, "file")} left out: ${folder.skipped_names.join(", ")}` +
    (folder.skipped > folder.skipped_names.length ? "…" : ""), folder.problem].filter(Boolean).join(" · ");
}
const kbChange = settings => report(async () => {
  try { await api("/app/v1/kb/collections/" + encodeURIComponent($("kbColl").value), { method: "PATCH", body: JSON.stringify(settings) }); }
  finally { renderKb(); }
});
$("kbShared").onchange = () => kbChange({ shared: $("kbShared").checked });
$("kbFolder").onclick = async () => {
  const now = kbCollections.find(c => c.name === $("kbColl").value)?.folder;
  if (now && await ask({ title: "Stop following the folder?", message: `${now.path}\n\nThe documents that came from it stay.`, action: "Stop following" }))
    return kbChange({ folder: null });
  if (now) return;
  if (!kbCanWatch) return say("The server reads the folder with its own rights. So choose it on the server's own machine, where the address of this page starts with http://127.0.0.1.", "Not from this device");
  const folder = await ask({ title: "Follow a folder", action: "Follow", field: { placeholder: "D:\\Documents\\Work", max: 1000 },
    message: "Give its full path on this machine. Files in it and in the folders below are added to this collection, and taken out when they are gone. The folder itself is only read." });
  if (folder) kbChange({ folder });
};
$("kbTry").onsubmit = e => { e.preventDefault(); report(kbSearch); };
async function kbSearch() {
  const query = $("kbQuery").value.trim(), box = $("kbFound"), collection = $("kbColl").value;
  box.replaceChildren();
  if (!query) return;
  const { results } = await api("/v1/kb/search", { method: "POST", body: JSON.stringify({ query, collections: [collection], k: 8 }) });
  const list = Object.assign(document.createElement("div"), { className: "cells" });
  for (const r of results) {
    const row = Object.assign(document.createElement("div"), { className: "found" }), text = document.createElement("blockquote");
    const open = Object.assign(document.createElement("a"), { target: "_blank", href: `/app/v1/kb/file/${r.doc_id}` + (r.page ? `#page=${r.page}` : ""),
      textContent: [r.name, r.page && `page ${r.page}`, r.scan && "read from a scan"].filter(Boolean).join(" · ") });
    markWords(text, (r.heading ? r.heading + "\n" : "") + r.text, query);
    row.append(open, text); list.append(row);
  }
  box.replaceChildren(results.length ? list : Object.assign(document.createElement("div"), { className: "hint", textContent: "Nothing found. A chat would find nothing either." }));
}
$("kbQuery").oninput = () => { if (!$("kbQuery").value) $("kbFound").replaceChildren(); };
$("kbColl").onchange = () => { kbAll = false; $("kbFound").replaceChildren(); $("kbQuery").value = ""; renderKb(); };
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
