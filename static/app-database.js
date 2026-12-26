// Settings > SQL Server: the connection to a company's database, and which of its tables the chat may read.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function databaseForm() {
  return { server: $("dbServer").value.trim(), database: $("dbName").value.trim(), username: $("dbUser").value.trim(),
           password: $("dbPassword").value || null, encrypt: $("dbEncrypt").checked };
}
let databaseSaved = null;   // what the server has, without the password
function showDatabase(j) {
  databaseSaved = j;
  $("dbServer").value = j.server; $("dbName").value = j.database; $("dbUser").value = j.username;
  $("dbPassword").value = "";
  $("dbPassword").placeholder = j.password_set ? "Saved. Type to replace" : "";
  $("dbEncrypt").checked = j.encrypt;
  $("dbState").textContent = j.set_up ? `In use: ${j.tables.join(", ")}. Press Connect to pick other tables.` : "";
  $("dbPick").hidden = true;
  $("dbRemove").hidden = !j.set_up;
}
async function loadDatabase() {
  try { showDatabase(await api("/api/database")); } catch (e) { $("dbState").textContent = e.message; }
}
function showTables(found) {
  const box = $("dbTables");
  box.innerHTML = "";
  for (const t of found.tables) {
    const label = document.createElement("label"), x = document.createElement("input");
    x.type = "checkbox"; x.value = t.id; x.checked = databaseSaved?.tables.includes(t.id);
    label.append(x, Object.assign(document.createElement("span"), { textContent: t.id + (t.view ? " (view)" : "") }));
    box.append(label);
  }
  const usable = found.tables.length && !found.problem;
  $("dbState").textContent = found.problem || (found.tables.length ? `Connected to ${found.version} as ${found.login}.`
    : `Connected as ${found.login}, but this login can't read any table. Give it SELECT on the tables, then connect again.`);
  $("dbPick").hidden = !usable;
}
$("dbForm").onsubmit = async e => {
  e.preventDefault();
  $("dbConnect").disabled = true;
  $("dbPick").hidden = true;
  $("dbState").textContent = "Connecting…";
  try { showTables(await api("/api/database/check", { method: "POST", body: JSON.stringify(databaseForm()) })); }
  catch (err) { $("dbState").textContent = err.message; }
  $("dbConnect").disabled = false;
};
$("dbSave").onclick = () => report(async () => {
  const tables = [...$("dbTables").querySelectorAll("input:checked")].map(x => x.value);
  showDatabase(await api("/api/database", { method: "PUT", body: JSON.stringify({ ...databaseForm(), tables }) }));
  loadTools();
});
$("dbRemove").onclick = async () => {
  if (!await ask({ title: "Remove the connection?", message: "The chat can't read these tables any more, and the saved login is deleted here. Nothing changes in SQL Server.",
                   action: "Remove", danger: true })) return;
  report(async () => { showDatabase(await api("/api/database", { method: "DELETE" })); loadTools(); });
};
