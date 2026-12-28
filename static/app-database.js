// Settings > SQL Server: the connection to a company's database, and which of its tables the chat may read. And SQL mode,
// the button in the message box: while it's on, the chat answers from these tables alone (ChatRequest.database_only).
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function databaseForm() {
  return { server: $("dbServer").value.trim(), database: $("dbName").value.trim(), username: $("dbUser").value.trim(),
           password: $("dbPassword").value || null, encrypt: $("dbEncrypt").checked };
}
// Keep the last request until Settings closes. Restoring a pane on a phone can open it twice.
let databaseSaved = null, databaseRequest = null, databaseWrite = null;
const maxDatabaseTables = 40;  // sql_server.MAX_TABLES

function clearDatabaseTables() {
  $("dbTables").replaceChildren();
  $("dbFilter").value = "";
  $("dbPick").hidden = $("dbSave").disabled = true;
}
function resetDatabase() {
  databaseRequest?.abort();
  databaseRequest = null;
  databaseSaved = null;
  clearDatabaseTables();
  $("dbForm").reset();
  $("dbPassword").placeholder = "";
  $("dbForm").hidden = $("dbRemove").hidden = $("dbRetry").hidden = true;
  $("dbState").textContent = "";
}
$("settings").addEventListener("close", () => { if (!$("settings").open) resetDatabase(); });

// Like the server, only offer to reuse a password for the saved address and login.
function sameDatabaseLogin() {
  return databaseSaved?.server === $("dbServer").value.trim() && databaseSaved.username === $("dbUser").value.trim();
}
function updateDatabasePassword() {
  const saved = databaseSaved?.password_set && sameDatabaseLogin();
  $("dbPassword").placeholder = saved ? "Saved. Type to replace" : "";
  $("dbPassword").required = !!$("dbUser").value.trim() && !saved;
}
function showDatabase(j) {
  databaseSaved = j;
  clearDatabaseTables();
  $("dbServer").value = j.server; $("dbName").value = j.database; $("dbUser").value = j.username;
  $("dbPassword").value = "";
  updateDatabasePassword();
  $("dbEncrypt").checked = j.encrypt;
  $("dbState").textContent = j.set_up ? `In use: ${j.tables.join(", ")}. Press Connect to pick other tables.` : "";
  $("dbForm").hidden = $("dbConnect").disabled = false;
  $("dbRemove").hidden = !j.set_up;
}
async function loadDatabase() {
  resetDatabase();
  databaseRequest = new AbortController();
  const {signal} = databaseRequest;
  $("dbState").textContent = "Loading connection…";
  // Reopening Settings during a save must show the committed connection.
  if (databaseWrite) await databaseWrite.catch(() => {});
  if (signal.aborted) return;
  try {
    const saved = await api("/api/database", {signal});
    if (!signal.aborted) showDatabase(saved);
  } catch (e) {
    if (signal.aborted) return;
    $("dbState").textContent = "Couldn’t load the connection. " + e.message;
    $("dbRetry").hidden = false;
  }
}
$("dbRetry").onclick = loadDatabase;
$("dbForm").oninput = () => {
  databaseRequest?.abort();
  updateDatabasePassword();
  clearDatabaseTables();
  $("dbConnect").disabled = false;
  $("dbState").textContent = "Press Connect to check these settings and choose tables.";
};

function updateTableSelection() {
  const rows = $("dbTables").querySelectorAll("input");
  const count = $("dbTables").querySelectorAll("input:checked").length;
  const filter = $("dbFilter").value.trim().toLowerCase();
  let visible = 0;
  for (const row of rows) {
    row.disabled = !row.checked && count >= maxDatabaseTables;
    row.parentElement.hidden = !row.value.toLowerCase().includes(filter);
    if (!row.parentElement.hidden) visible++;
  }
  const status = count >= maxDatabaseTables ? `${count} selected. Clear one to add another.`
    : count ? `${count} selected · Up to ${maxDatabaseTables}` : `Choose 1 to ${maxDatabaseTables} tables.`;
  $("dbCount").textContent = (visible ? "" : "No matching tables. ") + status;
  $("dbSave").disabled = !count || count > maxDatabaseTables;
}
$("dbFilter").oninput = updateTableSelection;
$("dbTables").onchange = updateTableSelection;
function showTables(found) {
  $("dbState").textContent = found.problem || (found.tables.length ? `Connected to ${found.version} as ${found.login}.`
    : `Connected as ${found.login}, but this login can't read any table. Give it SELECT on the tables, then connect again.`);
  if (found.problem || !found.tables.length) return;
  const box = $("dbTables");
  const saved = sameDatabaseLogin() && databaseSaved.database === $("dbName").value.trim();
  for (const t of found.tables) {
    const label = document.createElement("label"), x = document.createElement("input");
    x.type = "checkbox"; x.value = t.id; x.checked = saved && databaseSaved.tables.includes(t.id);
    label.append(x, Object.assign(document.createElement("span"), { textContent: t.id + (t.view ? " (view)" : "") }));
    box.append(label);
  }
  $("dbPick").hidden = false;
  $("dbSearch").hidden = found.tables.length <= 6;
  updateTableSelection();
  $("dbPick").scrollIntoView({block: "nearest"});
}
$("dbForm").onsubmit = async e => {
  e.preventDefault();
  if (!databaseSaved || $("dbConnect").disabled) return;
  databaseRequest = new AbortController();
  const {signal} = databaseRequest;
  $("dbConnect").disabled = true;
  clearDatabaseTables();
  $("dbState").textContent = "Connecting…";
  try {
    const found = await api("/api/database/check", { method: "POST", signal, body: JSON.stringify(databaseForm()) });
    if (!signal.aborted) showTables(found);
  } catch (err) {
    if (!signal.aborted) $("dbState").textContent = err.message;
  } finally {
    if (!signal.aborted) {
      $("dbConnect").disabled = false;
      if ($("dbPick").hidden) $("dbState").scrollIntoView({block: "nearest"});
    }
  }
};
async function writeDatabase(method) {
  if (!databaseSaved || databaseWrite) return;
  const request = databaseRequest;
  request.abort();
  const options = {method};
  if (method === "PUT") {
    const tables = [...$("dbTables").querySelectorAll("input:checked")].map(x => x.value);
    options.body = JSON.stringify({ ...databaseForm(), tables });
  }
  const action = method === "PUT" ? $("dbSave") : $("dbRemove"), label = action.textContent;
  const controls = [...$("dbForm").elements, $("dbRemove"), $("dbSave")];
  for (const control of controls) control.disabled = true;
  $("dbPick").inert = true;
  action.textContent = method === "PUT" ? "Saving…" : "Removing…";
  try {
    databaseWrite = api("/api/database", options);
    const saved = await databaseWrite;
    if (request === databaseRequest) showDatabase(saved);
    loadTools();
  } finally {
    databaseWrite = null;
    for (const control of controls) control.disabled = false;
    $("dbPick").inert = false;
    action.textContent = label;
    if ($("dbPick").hidden) $("dbSave").disabled = true;
    else updateTableSelection();
  }
}
$("dbSave").onclick = () => report(() => writeDatabase("PUT"));
$("dbRemove").onclick = async () => {
  if (!await ask({ title: "Remove the connection?", message: `The chat will lose access to ${databaseSaved.database} on ${databaseSaved.server}. The saved login will be deleted here. Nothing changes in SQL Server.`,
                   action: "Remove", danger: true })) return;
  report(() => writeDatabase("DELETE"));
};

let sqlOn = store.get("llm_sql", "off") === "on";
const sqlTool = () => myTools.find(t => t.name === "query_database");
const sqlMode = () => sqlOn && !!sqlTool();
function showSqlMode() {
  const on = sqlMode(), tables = sqlTool()?.tables || [], button = $("sqlMode");
  button.hidden = !sqlTool();
  button.setAttribute("aria-pressed", String(on));
  button.title = on ? "SQL mode is on: answers come only from your SQL Server tables" : "SQL mode: answer only from your SQL Server tables";
  $("form").classList.toggle("sql", on);
  if (on) closeDocsPop();
  showDocs();
  $("input").placeholder = on ? "Ask about your data…" : "Ask anything…";
  document.querySelector(".welcome h2").textContent = on ? "Ask your database" : "How can I help?";
  document.querySelector(".starters").hidden = on && tables.length > 0;
  $("sqlStarters").hidden = !on || !tables.length;
  $("sqlStarters").replaceChildren(...tables.slice(0, 4).map(t => {
    const b = Object.assign(document.createElement("button"), { type: "button" });
    b.dataset.prompt = `Show 10 rows of ${t.name}`;
    b.append(Object.assign(document.createElement("b"), { textContent: t.name }),
      Object.assign(document.createElement("small"), { textContent: t.columns.slice(0, 5).join(", ") }));
    return b;
  }));
}
$("sqlMode").onclick = () => {
  sqlOn = !sqlOn;
  store.set("llm_sql", sqlOn ? "on" : "off");
  showSqlMode();
};
