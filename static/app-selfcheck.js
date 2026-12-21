// The Self-check panel (admin): what GET /api/selfcheck found, one row per check, with what to do.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const SC_ICON = { ok: "✓", warn: "!", fail: "✕", off: "–" };
const SC_WORD = { ok: "OK", warn: "Needs a look", fail: "Problem", off: "Not set up" };

function openSelfCheck() { $("settings").classList.remove("open"); $("selfCheck").classList.add("open"); runSelfCheck(); }
async function runSelfCheck() {
  const box = $("scList"); box.innerHTML = '<div class="hint">Checking…</div>';
  $("scAgain").disabled = true;
  let j;
  try { j = await api("/api/selfcheck"); }
  catch (e) { box.textContent = "The check couldn't run: " + e.message; $("scAgain").disabled = false; return; }
  $("scAgain").disabled = false;
  box.innerHTML = "";
  const head = document.createElement("div"); head.className = "sc-summary " + j.summary;
  const bad = j.checks.filter(c => c.status === "fail" || c.status === "warn").length;
  head.textContent = bad ? `${bad} thing${bad > 1 ? "s" : ""} to look at.` : "Everything checked is working.";
  box.appendChild(head);
  for (const c of j.checks) box.appendChild(selfCheckRow(c));
}
function selfCheckRow(c) {
  const row = document.createElement("div"); row.className = "sc-row " + c.status; row.dataset.id = c.id;
  const icon = document.createElement("span"); icon.className = "sc-icon"; icon.textContent = SC_ICON[c.status] || "?";
  icon.title = SC_WORD[c.status] || c.status;
  const body = document.createElement("div"); body.className = "sc-body";
  const name = document.createElement("div"); name.className = "sc-name"; name.textContent = c.name;
  const detail = document.createElement("div"); detail.className = "sc-detail"; detail.textContent = c.detail;
  body.append(name, detail);
  if (c.fix && c.status !== "ok") {
    const fix = document.createElement("div"); fix.className = "sc-fix"; fix.textContent = c.fix; body.appendChild(fix);
  }
  if (c.action === "backup") body.appendChild(btn("Back up now", async b => {
    b.disabled = true; b.textContent = "Backing up…";
    try { await api("/api/backups", { method: "POST" }); runSelfCheck(); }
    catch (e) { alert(e.message); b.disabled = false; b.textContent = "Back up now"; }
  }));
  row.append(icon, body);
  return row;
}
$("selfCheckBtn").onclick = openSelfCheck;
$("scAgain").onclick = runSelfCheck;
$("scClose").onclick = () => $("selfCheck").classList.remove("open");
$("selfCheck").onclick = e => { if (e.target.id === "selfCheck") $("selfCheck").classList.remove("open"); };
