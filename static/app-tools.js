// The server enforces tool permissions. The chat uses the list for attachment previews.
"use strict";
let myTools = [];   // [{name, description}] the server lets this account use

function userZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch { return null; } }
const tableExports = ["transform_table", "compare_tables", "merge_tables", "pivot_table", "validate_table", "edit_workbook", "excel_dashboard", "workbook_charts", "table_insights", "audit_formulas", "preserve_workbook", "inspect_workbook"];
function tableToolOn() {
  return myTools.some(t => t.name === "analyze_table" || tableExports.includes(t.name));
}
async function loadTools() {
  try { myTools = (await api("/api/tools")).tools.filter(t => t.available !== false && (t.enabled !== false)); }
  catch { myTools = []; }
}

async function openToolsPanel() { $("toolsPanel").classList.add("open"); await renderToolsPanel(); }
async function renderToolsPanel(j) {
  const box = $("toolsList");
  try { j = j || await api("/api/tools"); } catch (e) { box.textContent = e.message; return; }
  $("toolsFolder").textContent = j.folder ? "Tools folder: " + j.folder : "";
  box.innerHTML = "";
  for (const p of j.problems || []) {
    const d = document.createElement("div"); d.className = "hint st-error";
    d.textContent = `⚠ ${p.file}: ${p.error}`; box.appendChild(d);
  }
  for (const t of j.tools) {
    const row = document.createElement("div"); row.className = "trow";
    const x = document.createElement("input"); x.type = "checkbox"; x.checked = t.enabled;
    x.title = "Switched on: offered to the model";
    x.onchange = async () => {
      try { await api("/api/tools/" + encodeURIComponent(t.name), { method: "PATCH", body: JSON.stringify({ enabled: x.checked }) }); }
      catch (e) { alert(e.message); x.checked = !x.checked; }
      loadTools();
    };
    const n = document.createElement("div"); n.className = "n";
    const b = document.createElement("strong"); b.textContent = t.name;
    const s = document.createElement("small");
    s.textContent = `${t.source}${t.requires === "web" ? " · only for people allowed web search" : ""} · ${t.description}`;
    n.append(b, s);
    row.append(x, n); box.appendChild(row);
  }
}
$("toolsBtn").onclick = () => { $("settings").classList.remove("open"); openToolsPanel(); };
$("toolsReload").onclick = async () => {
  try { await renderToolsPanel(await api("/api/tools/reload", { method: "POST" }).then(() => api("/api/tools"))); }
  catch (e) { alert(e.message); }
  loadTools();
};
$("toolsClose").onclick = () => $("toolsPanel").classList.remove("open");
$("toolsPanel").onclick = e => { if (e.target.id === "toolsPanel") $("toolsPanel").classList.remove("open"); };
