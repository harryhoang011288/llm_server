// The Tools panel, and the words that the page shows for a tool.
// The server enforces tool permissions. The chat uses the list for attachment previews.
"use strict";
// The words for the server's tools that find sources, the same ones as in llmserver/lookups.py. "step" is for a call
// that wasn't in the plan. Other tools go by their own name.
const searchFailed = x => `Search failed (${x.query}): ${x.error}`;
const lookupWords = {
  web_search: {
    icon: "globe", name: "Search web", step: "Search the web",
    running: x => `Searching the web: ${x.query}…`, done: x => `Searched the web: ${x.query}${x.note ? ". " + x.note : ""}`, failed: searchFailed,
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
  $("toolFilter").value = "";
  loadWebSearch();
  await renderToolsPanel();
}

// IDs stay unchanged for apps and permissions. Plugins and future tools get a fallback group.
const toolSections = {
  "General": {calculator:"Calculator", get_datetime:"Date and time", convert_units:"Convert units", convert_currency:"Convert currency"},
  "Files": {find_files:"Find files", inspect_file:"Inspect a file", read_file:"Read a file", search_content:"Search file contents",
    extract_fields:"Extract fields", convert_file:"Convert a file", package_files:"Package files", make_file:"Create a file"},
  "Data and charts": {query_database:"Query SQL Server", analyze_table:"Analyze a table", write_excel:"Write to Excel",
    query_data:"Query data", profile_data:"Profile data", create_chart:"Create a chart", create_report:"Create a report"},
  "Documents and slides": {edit_word:"Edit a Word document", fill_word_template:"Fill a Word template", compare_documents:"Compare documents",
    review_document:"Review a document", translate_document:"Translate a document", create_slides:"Create slides",
    edit_slides:"Edit slides", apply_slide_template:"Apply a slide template"},
  "PDF": {organize_pdf:"Organize pages", extract_pdf_tables:"Extract tables", fill_pdf_form:"Fill a form", redact_pdf:"Redact content"},
  "Web": {read_url:"Read a web page", web_research:"Research the web", web_extract:"Extract web data",
    web_verify_claims:"Verify claims", web_export:"Export web results", web_monitor_changes:"Monitor website changes"},
  "Work and email": {process_meeting:"Process a meeting", draft_email:"Draft an email", summarize_email:"Summarize email",
    extract_invoices:"Extract invoices", reconcile_expenses:"Reconcile expenses", create_project_timeline:"Create a project timeline"},
  "Other tools": {}
};

function toolRow(t, name, countEnabled) {
  const row = document.createElement("div"); row.className = "trow";
  row.dataset.search = [name, t.name, t.source].join(" ").toLowerCase();
  const details = document.createElement("details");
  const title = document.createElement("summary");
  title.textContent = name;
  const id = document.createElement("small");
  id.textContent = t.name;
  title.append(id);
  const note = document.createElement("p");
  const access = t.requires === "web" ? " · requires web access" : t.requires === "database" ? " · set up in Settings > SQL Server" : "";
  note.textContent = t.source + access + " · " + t.description;
  details.append(title, note);
  const label = document.createElement("label");
  const x = document.createElement("input"); x.type = "checkbox"; x.className = "switch"; x.checked = t.enabled;
  x.setAttribute("aria-label", name);
  x.onchange = async () => {
    x.disabled = true;
    try {
      await api("/api/tools/" + encodeURIComponent(t.name), { method: "PATCH", body: JSON.stringify({ enabled: x.checked }) });
      loadTools();
    } catch (e) { x.checked = !x.checked; say(e.message); }
    finally { x.disabled = false; countEnabled(); }
  };
  label.append(x);
  row.append(details, label);
  return row;
}

function filterTools() {
  const q = $("toolFilter").value.trim().toLowerCase();
  let matches = 0;
  for (const group of $("toolsList").querySelectorAll(".toolGroup")) {
    let found = 0;
    for (const row of group.querySelectorAll(".trow")) {
      row.hidden = !group.dataset.section.includes(q) && !row.dataset.search.includes(q);
      if (!row.hidden) found++;
    }
    matches += found;
    group.hidden = !found;
    if (q) {
      group._wasOpen ??= group.open;
      group.open = !!found;
    } else if (group._wasOpen !== undefined) {
      group.open = group._wasOpen;
      delete group._wasOpen;
    }
  }
  $("toolMatches").hidden = !q;
  $("toolMatches").textContent = matches ? matches + (matches === 1 ? " tool" : " tools") : "No matching tools.";
}
$("toolFilter").oninput = filterTools;

async function renderToolsPanel(j) {
  const box = $("toolsList");
  $("toolFilter").hidden = $("toolMatches").hidden = true;
  if (!j) listStatus(box, "Loading tools…");
  try { j = j || await api("/api/tools"); }
  catch (e) { listStatus(box, e.message, renderToolsPanel); return; }
  $("toolsFolder").textContent = j.folder ? "Tools folder: " + j.folder : "";
  box.innerHTML = "";
  for (const p of j.problems || []) {
    const d = document.createElement("div"); d.className = "hint st-error";
    d.textContent = `${p.file}: ${p.error}`; box.appendChild(d);
  }
  const groups = new Map(Object.keys(toolSections).map(name => [name, []]));
  for (const tool of j.tools) {
    const section = Object.keys(toolSections).find(k => Object.hasOwn(toolSections[k], tool.name)) || "Other tools";
    groups.get(section).push(tool);
  }
  for (const [section, tools] of groups) {
    if (!tools.length) continue;
    const group = document.createElement("details");
    group.className = "toolGroup";
    group.dataset.section = section.toLowerCase();
    group.open = section === "General";
    const title = document.createElement("summary"); title.className = "row nav";
    const count = document.createElement("span"); count.className = "value";
    const countEnabled = () => { count.textContent = group.querySelectorAll("input:checked").length + " of " + tools.length + " on"; };
    title.append(section, count);
    group.append(title);
    for (const t of tools) {
      const name = section === "Other tools" ? t.name.replaceAll("_", " ").replace(/^./, c => c.toUpperCase()) : toolSections[section][t.name];
      group.append(toolRow(t, name, countEnabled));
    }
    countEnabled();
    box.append(group);
  }
  if (!box.childElementCount) listStatus(box, "No tools installed.");
  $("toolFilter").hidden = !j.tools.length;
  filterTools();
}
$("toolsBtn").onclick = () => fromSettings(openToolsPanel);
$("toolsReload").onclick = async () => {
  try { await renderToolsPanel(await api("/api/tools/reload", { method: "POST" }).then(() => api("/api/tools"))); }
  catch (e) { say(e.message); }
  loadTools();
};
