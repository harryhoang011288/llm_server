// Documents: the Docs button and the knowledge base panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let docsOn = store.get("llm_docs", "off") === "on";
let docsCols = null;
try { docsCols = JSON.parse(store.get("llm_docs_cols", "null")); } catch { docsCols = null; }
let kbCollections = [], kbCanEdit = false, kbCanWatch = false, kbTimer = null, kbRender = 0;
let kbShown = null, kbSearchRequest = 0, docsRequest = 0;
const kbUploads = new Map();  // collection name → number of files being uploaded
let kbAll = false;  // show every file of a long list
const KB_ROWS = 200;

function showDocs() {
  const selection = docsCols?.length ? docsCols.join(", ") : "All collections";
  $("docs").setAttribute("aria-pressed", String(docsOn));
  $("docs").title = docsOn ? selection : "Choose saved documents to search";
  const scope = $("sourceScope");
  // Keep the menu anchored while its switch changes the source line.
  const expanded = $("docs").getAttribute("aria-expanded") === "true";
  const text = sqlMode() ? "SQL Server tables only" : docsOn ? "Documents · " + selection : expanded ? "Documents · Off" : "";
  if (scope.textContent !== text) scope.textContent = scope.title = text;
}
function saveDocs() {
  store.set("llm_docs", docsOn ? "on" : "off");
  store.set("llm_docs_cols", JSON.stringify(docsCols));
  showDocs();
}

// Losing access to the last selected collection must not broaden a search to all documents.
function syncDocsSelection(collections) {
  if (!docsCols?.length) return;
  const kept = docsCols.filter(name => collections.some(c => c.name === name));
  if (kept.length === docsCols.length) return;
  docsCols = kept;
  if (!kept.length) docsOn = false;
  saveDocs();
}

async function loadDocsPop() {
  const pop = $("docsPop"), request = ++docsRequest;
  const wasInside = pop.contains(document.activeElement);
  listStatus(pop, "Loading collections…");
  if (wasInside) $("docs").focus({preventScroll:true});
  let collections;
  try { collections = (await api("/app/v1/kb")).collections; }
  catch (e) {
    if (request !== docsRequest || pop.hidden) return;
    listStatus(pop, "Couldn’t load collections. " + e.message, loadDocsPop);
    if (document.activeElement === $("docs")) pop.querySelector("button").focus();
    return;
  }
  if (request !== docsRequest || pop.hidden) return;
  syncDocsSelection(collections);
  pop.innerHTML = "";
  const main = document.createElement("label");
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.className = "switch"; cb.checked = docsOn;
  main.append(Object.assign(document.createElement("span"), { textContent: "Search saved documents" }), cb);
  if (collections.length || docsOn) pop.appendChild(main);
  const manage = canManage("documents");
  const hint = Object.assign(document.createElement("p"), { className: "hint" });
  pop.append(hint);
  const cols = document.createElement("div"); cols.className = "cols";
  if (!collections.length) {
    hint.textContent = manage ? "Add documents to the knowledge base to search them across chats."
      : "No collections are shared with you. Ask an admin for access.";
  } else {
    hint.textContent = "Choose which collections the assistant can search.";
    pop.appendChild(cols);
    for (const c of collections) {
      const l = document.createElement("label");
      const x = document.createElement("input"); x.type = "checkbox";
      x.checked = !docsCols || docsCols.includes(c.name);
      x.onchange = () => {
        const on = [...cols.querySelectorAll("input")].map((i, k) => i.checked ? collections[k].name : null).filter(Boolean);
        docsCols = on.length === collections.length ? null : on;
        if (!on.length) { docsOn = false; cb.checked = false; }
        else if (!docsOn) { docsOn = true; cb.checked = true; }
        saveDocs();
      };
      l.append(x, Object.assign(document.createElement("span"), { textContent: c.name }), Object.assign(document.createElement("small"), { textContent: c.docs }));
      cols.appendChild(l);
    }
  }
  cb.onchange = () => {
    docsOn = cb.checked;
    if (!collections.length) main.remove();
    if (docsOn && docsCols && !docsCols.length) {
      docsCols = null;
      for (const input of cols.querySelectorAll("input")) input.checked = true;
    }
    saveDocs();
  };
  if (manage) pop.appendChild(btn(collections.length ? "Manage knowledge base…" : "Open knowledge base…", () => {
    closeDocsPop(true);
    return openKb();
  }));
  pop.appendChild(btn("Done", () => closeDocsPop(true)));
  if (document.activeElement === $("docs")) pop.querySelector("input, button").focus();
}
function closeDocsPop(returnFocus = false) {
  $("docsPop").hidden = true;
  $("docs").setAttribute("aria-expanded", "false");
  showDocs();
  if (returnFocus) $("docs").focus({preventScroll:true});
}
$("docs").onclick = e => {
  e.stopPropagation();
  const pop = $("docsPop");
  if (!pop.hidden) { closeDocsPop(); return; }
  $("docs").setAttribute("aria-expanded", "true");
  showDocs();
  showComposerMenu(pop, $("docs"));
  loadDocsPop();
};
for (const event of ["click", "focusin"]) document.addEventListener(event, e => {
  if (!$("docsPop").hidden && e.target !== $("docs") && !e.composedPath().includes($("docsPop"))) closeDocsPop();
});

async function openKb(select) {
  openSheet("kbPanel");
  kbShown = null;
  $("kbColl").hidden = true;
  await renderKb(select);
}
function clearKbSearch() {
  kbSearchRequest++;
  $("kbFound").replaceChildren();
}
function resetKbView() {
  kbAll = false;
  clearKbSearch();
  $("kbQuery").value = "";
  $("kbOwner").hidden = $("kbSettings").hidden = $("kbDrop").hidden = $("kbTry").hidden = true;
  listStatus($("kbDocs"), "Loading collection…");
}
async function renderKb(select) {
  clearTimeout(kbTimer);
  const turn = ++kbRender;  // a newer call (another collection, the progress timer) takes over
  const sel = $("kbColl"), box = $("kbDocs"), prev = select || sel.value;
  if (prev !== kbShown) resetKbView();
  let j0;
  try { j0 = await api("/app/v1/kb"); }
  catch (e) {
    if (turn !== kbRender) return;
    resetKbView();
    sel.hidden = true;
    listStatus(box, "Could not load collections. " + e.message, () => renderKb(prev));
    return;
  }
  if (turn !== kbRender) return;
  kbCollections = j0.collections; kbCanEdit = j0.can_edit; kbCanWatch = j0.can_watch;
  syncDocsSelection(kbCollections);
  sel.hidden = !kbCollections.length;
  sel.innerHTML = "";
  for (const c of kbCollections) sel.appendChild(new Option(`${c.name} (${c.docs} file${c.docs === 1 ? "" : "s"})`, c.name));
  if (kbCollections.some(c => c.name === prev)) sel.value = prev;
  if (sel.value !== prev) resetKbView();
  kbShown = sel.value;
  $("kbOwner").hidden = !kbCanEdit;
  $("kbDelColl").hidden = !kbCollections.length;
  $("kbSettings").hidden = !kbCanEdit || !kbCollections.length;
  $("kbTry").hidden = !kbCollections.length;
  const coll = kbCollections.find(c => c.name === sel.value);
  $("kbDrop").hidden = !coll?.can_add;          // an admin, or a role that manages this collection
  kbDropText();
  $("kbShared").checked = !!coll?.shared;
  $("kbSharedText").textContent = coll?.shared ? "All members who may use documents" : "Only admins, and the members and roles you picked it for under Users";
  $("kbFolderLabel").textContent = coll?.folder ? "Stop following folder" : "Follow a folder";
  $("kbFolderText").textContent = folderText(coll?.folder);
  if (!kbCollections.length) {
    box.innerHTML = kbCanEdit ? '<div class="hint">Create a collection (for example "Work" or "Manuals"), then upload files into it.</div>'
                              : '<div class="hint">No documents yet. The server owner can add them from the PC.</div>';
    return;
  }
  let j;
  try { j = await api("/app/v1/kb?collection=" + encodeURIComponent(sel.value)); }
  catch (e) {
    if (turn === kbRender) listStatus(box, "Could not load files. " + e.message, () => renderKb());
    return;
  }
  if (turn !== kbRender) return;
  // Indexing progress may reorder rows while somebody is navigating the list.
  const focused = document.activeElement;
  const focusedId = focused.closest("#kbDocs .mrow")?.dataset.docId;
  let restoreFocus;
  box.innerHTML = "";
  const files = Object.assign(document.createElement("div"), { className: "cells" });
  if (j0.embeddings !== "ok") box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: j0.embeddings === "loading" ? "The embedding model is loading; new files are indexed when it's ready."
               : "No embedding model is running, so documents are searched by keywords only." }));
  const busy = (coll?.folder && (!coll.folder.checked || coll.folder.waiting > 0))
    || j.docs.some(d => d.status !== "ready" && d.status !== "error");
  if (!j.docs.length) box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: coll?.can_add ? "No files in this collection yet. Drop some above." : "No files in this collection." }));
  // What needs a look comes first.
  const rank = d => d.status === "error" ? 0 : d.status !== "ready" ? 1 : d.note || d.scans?.failed ? 2 : 3;
  const sorted = j.docs.map((d, i) => [rank(d), i, d]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(x => x[2]);
  for (const d of kbAll ? sorted : sorted.slice(0, KB_ROWS)) {
    let detail, kind = "";
    const unread = d.scans ? d.scans.pages - d.scans.read : 0, scanning = d.scans && unread > d.scans.failed;
    const missing = [unread && `${unread} scanned page${unread > 1 ? "s" : ""} not read${scanning ? " yet" : ""}`, d.note].filter(Boolean);
    if (d.status === "ready") detail = `${gb(d.size)} · ${d.chunks} passage${d.chunks === 1 ? "" : "s"} · ${d.search}`;
    else if (d.status === "error") { kind = "st-error"; detail = "failed: " + (d.error || "unknown error"); }
    else {
      kind = "st-busy";
      detail = d.status === "indexing" && d.progress ? `indexing ${Math.floor(d.progress[0] / d.progress[1] * 100)}%`
        : d.status === "indexing" && scanning ? `reading scanned pages, ${d.scans.read} of ${d.scans.pages} done…` : d.status + "…";
    }
    const row = listRow({ picture: missing.length && d.status === "ready" ? "warn" : "file", name: d.name, detail, kind });
    row.dataset.docId = d.id;
    if (d.status === "ready") for (const text of missing)
      row.querySelector(".meta").append(Object.assign(document.createElement("span"), { className: "sz warned", textContent: text }));
    const open = document.createElement("a");
    open.href = "/app/v1/kb/file/" + d.id; open.target = "_blank"; open.className = "button"; open.textContent = "Open";
    open.setAttribute("aria-label", "Open " + d.name);
    row.append(open);
    if (coll?.can_add) row.append(moreBtn("More about " + d.name, [
      { label: "Re-index", title: "Read the file again",
        run: async () => { await api(`/app/v1/kb/docs/${d.id}/reindex`, { method: "POST" }); renderKb(); } },
      { label: "Delete…", danger: true, run: async () => {
        if (!await ask({ title: `Delete “${d.name}”?`, message: "The knowledge base no longer finds it.", action: "Delete", danger: true })) return;
        await api("/app/v1/kb/docs/" + d.id, { method: "DELETE" }); renderKb(); } }]));
    if (row.dataset.docId === focusedId) restoreFocus = focused.matches("a") ? open : row.querySelector(".more-btn");
    files.appendChild(row);
  }
  if (sorted.length > files.childElementCount) files.append(Object.assign(document.createElement("button"), { type: "button", className: "row action",
    textContent: `Show all ${sorted.length} files`, onclick: () => { kbAll = true; renderKb(); } }));
  if (j.docs.length) box.appendChild(files);
  restoreFocus?.focus({ preventScroll: true });
  if (busy && $("kbPanel").open) kbTimer = setTimeout(renderKb, 1500);
}

function kbDropText() {
  const count = kbUploads.get($("kbColl").value);
  $("kbDrop").disabled = $("kbDelColl").disabled = !!count;
  const text = count ? `Uploading ${count} file${count === 1 ? "" : "s"}…` : "Add files";
  if ($("kbUploadStatus").textContent !== text) $("kbUploadStatus").textContent = text;
}
async function kbUpload(files) {
  const coll = $("kbColl").value;
  if (!coll || !files.length || $("kbDrop").hidden || kbUploads.has(coll)) return;
  const fd = new FormData();
  fd.append("collection", coll);
  for (const f of files) fd.append("files", f);
  const h = headers(); delete h["Content-Type"];
  kbUploads.set(coll, files.length);
  kbDropText();
  try {
    const r = await fetch("/app/v1/kb/upload", { method: "POST", headers: h, body: fd });
    if (needSignIn(r)) return;
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    if (j.errors.length) say(j.errors.join("\n"), `Some files were not added to “${coll}”`);
  } catch (e) { say(e.message, `Upload to “${coll}” failed`); }
  finally {
    kbUploads.delete(coll);
    if ($("kbPanel").open && coll === $("kbColl").value) {
      kbDropText();
      renderKb();
    }
  }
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
  if (!query || !collection) return clearKbSearch();
  const request = ++kbSearchRequest;
  listStatus(box, "Searching…");
  let results;
  try {
    const data = await api("/v1/kb/search", { method: "POST", body: JSON.stringify({ query, collections: [collection], k: 8 }) });
    results = data.results;
  } catch (e) {
    if (request === kbSearchRequest) listStatus(box, e.message, kbSearch);
    return;
  }
  if (request !== kbSearchRequest) return;
  const list = Object.assign(document.createElement("div"), { className: "cells" });
  for (const r of results) {
    const row = Object.assign(document.createElement("div"), { className: "found" }), text = document.createElement("blockquote");
    const open = Object.assign(document.createElement("a"), { target: "_blank", href: `/app/v1/kb/file/${r.doc_id}` + (r.page ? `#page=${r.page}` : ""),
      textContent: [r.name, r.page && `page ${r.page}`, r.scan && "read from a scan"].filter(Boolean).join(" · ") });
    markWords(text, (r.heading ? r.heading + "\n" : "") + r.text, query);
    row.append(open, text); list.append(row);
  }
  if (results.length) box.replaceChildren(list);
  else listStatus(box, "No matching passages in this collection.");
}
$("kbQuery").oninput = clearKbSearch;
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
$("kbPanel").addEventListener("close", () => {
  clearTimeout(kbTimer);
  kbRender++;
  clearKbSearch();
});
