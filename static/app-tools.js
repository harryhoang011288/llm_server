// Tools: the Tools button and the admin's tools panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let toolsOn = store.get("llm_tools", "off") === "on";  // off until the person switches it on
let toolsOff = [];  // tools this person switched off for themselves
try { toolsOff = JSON.parse(store.get("llm_tools_off", "[]")) || []; } catch { toolsOff = []; }
let myTools = [];   // [{name, description}] the server lets this account use

function userZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch { return null; } }
function toolsPicked() {
  const on = myTools.filter(t => !toolsOff.includes(t.name)).map(t => t.name);
  return on.length === myTools.length ? true : on;
}
const tableExports = ["transform_table", "compare_tables", "merge_tables", "pivot_table", "validate_table", "edit_workbook", "excel_dashboard", "workbook_charts", "table_insights", "audit_formulas", "preserve_workbook", "inspect_workbook"];
function tableToolOn() {
  return toolsOn && myTools.some(t => (t.name === "analyze_table" || tableExports.includes(t.name))
    && !toolsOff.includes(t.name));
}
function showTools() {
  const n = myTools.filter(t => !toolsOff.includes(t.name)).length;
  const label = !toolsOn || !n ? "Off" : n === myTools.length ? "On" : `${n} of ${myTools.length}`;
  $("tools").innerHTML = 'Tools<span class="st">: ' + label + "</span>";
  $("tools").setAttribute("aria-pressed", String(toolsOn && n > 0));
  $("tools").hidden = !myTools.length;
}
function saveTools() {
  store.set("llm_tools", toolsOn ? "on" : "off");
  store.set("llm_tools_off", JSON.stringify(toolsOff));
  showTools();
}
async function loadTools() {
  try { myTools = (await api("/api/tools")).tools.filter(t => t.available !== false && (t.enabled !== false)); }
  catch { myTools = []; }
  showTools();
}
async function openToolsPop() {
  const pop = $("toolsPop");
  if (!pop.hidden) { pop.hidden = true; return; }
  await loadTools();
  pop.innerHTML = "";
  const main = document.createElement("label");
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = toolsOn;
  main.append(cb, document.createTextNode("Let the model use tools"));
  pop.appendChild(main);
  const cols = document.createElement("div"); cols.className = "cols";
  if (!myTools.length) cols.innerHTML = '<span class="hint" style="margin:0">No tools are switched on for you.</span>';
  for (const t of myTools) {
    const l = document.createElement("label"), x = document.createElement("input");
    x.type = "checkbox"; x.checked = !toolsOff.includes(t.name);
    x.onchange = () => {
      toolsOff = x.checked ? toolsOff.filter(n => n !== t.name) : [...new Set([...toolsOff, t.name])];
      if (x.checked && !toolsOn) { toolsOn = true; cb.checked = true; }
      saveTools();
    };
    const s = document.createElement("span"); s.textContent = t.name;
    const d = document.createElement("small"); d.textContent = t.description.split(". ")[0].slice(0, 90);
    s.appendChild(d); l.append(x, s); cols.appendChild(l);
  }
  pop.appendChild(cols);
  cb.onchange = () => { toolsOn = cb.checked; saveTools(); };
  if (isAdmin()) pop.appendChild(btn("Manage tools…", () => { pop.hidden = true; openToolsPanel(); }));
  const r = $("tools").getBoundingClientRect();
  pop.style.top = (r.bottom + 6) + "px";
  pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 276)) + "px";
  pop.hidden = false;
}
$("tools").onclick = e => { e.stopPropagation(); openToolsPop(); };
document.addEventListener("click", e => {
  if (!$("toolsPop").hidden && !$("toolsPop").contains(e.target)) $("toolsPop").hidden = true;
});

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
