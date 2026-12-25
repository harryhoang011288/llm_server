// The Self-check panel (admin): what GET /api/selfcheck found, one row per check, with what to do.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const SC_ICON = { ok: "check", warn: "warn", fail: "close", off: "info" };
const SC_WORD = { ok: "OK", warn: "Needs a look", fail: "Problem", off: "Not set up" };

function openSelfCheck() { openSheet("selfCheck"); runSelfCheck(); }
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
  const rows = Object.assign(document.createElement("div"), { className: "cells" });
  rows.append(...j.checks.map(selfCheckRow));
  box.append(head, rows);
}
function selfCheckRow(c) {
  const row = document.createElement("div"); row.className = "sc-row " + c.status; row.dataset.id = c.id;
  const mark = document.createElement("span"); mark.className = "sc-icon"; mark.append(icon(SC_ICON[c.status] || "info"));
  mark.title = SC_WORD[c.status] || c.status;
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
    catch (e) { say(e.message); b.disabled = false; b.textContent = "Back up now"; }
  }));
  row.append(mark, body);
  return row;
}
$("selfCheckBtn").onclick = () => fromSettings(openSelfCheck);
$("scAgain").onclick = runSelfCheck;
