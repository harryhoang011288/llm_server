// Web search in Tools and web search: who answers searches, how often, and the Brave key.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let webRequest = 0;

async function loadWebSearch() {
  const request = ++webRequest, retrying = !$("webLoad").hidden;
  $("webLoad").hidden = true;
  if ($("webOptions").hidden) $("braveStatus").textContent = "Loading…";     // after a change of the key they stay in view
  try {
    const result = await api("/app/v1/settings");
    if (request !== webRequest) return;
    showWebSearch(result);
    $("webOptions").hidden = false;
    if (retrying) $("webSearch").querySelector("summary").focus();
  } catch (e) {
    if (request !== webRequest) return;
    $("webOptions").hidden = true;
    $("braveStatus").textContent = "Unavailable";
    $("webLoad").hidden = false;
    listStatus($("webLoad"), "Couldn’t load search settings. " + e.message, loadWebSearch);
  }
}
function showWebSearch(j) {
  const engine = j.brave_key_set ? "Brave" : "DuckDuckGo", { answered = 0, refused = 0, failed = 0 } = j.searches_week || {};
  const asked = answered + refused + failed, times = n => n === 1 ? "once" : `${n.toLocaleString()} times`;
  $("braveStatus").textContent = engine;
  showBraveKey(j.brave_key_set);
  $("webWeek").hidden = !asked;
  $("webWeek").textContent = `In the last 7 days ${engine} answered ${answered.toLocaleString()} of ${asked.toLocaleString()} searches.` +
    (refused ? ` It took this server for a program ${times(refused)}, and gave it nothing.` : "") + (failed ? ` It couldn’t be reached ${times(failed)}.` : "") +
    (refused > asked / 5 ? " A Brave key helps then." : "");
}

function showBraveKey(saved) {
  $("braveKey").placeholder = saved ? "Enter a replacement key" : "Optional";
  $("braveRemove").hidden = !saved;
  $("braveSave").textContent = saved ? "Replace key" : "Save key";
  updateKeyActions();
}
function updateKeyActions() {
  const input = $("braveKey");
  $("braveSave").disabled = input.disabled || !input.value.trim();
  $("braveRemove").disabled = input.disabled || !!input.value.trim();
}
async function saveBraveKey(key) {
  const input = $("braveKey");
  if (input.disabled) return;
  input.disabled = true;
  updateKeyActions();
  try {
    await api("/app/v1/settings", { method: "POST", body: JSON.stringify({ brave_api_key: key }) });
    input.value = "";
    await loadWebSearch();
  } catch (e) { say(e.message); }
  finally { input.disabled = false; updateKeyActions(); }
}
$("braveKey").oninput = updateKeyActions;
$("toolsPanel").addEventListener("close", () => {
  ++webRequest;
  $("webLoad").hidden = $("webOptions").hidden = true;
  $("braveKey").value = "";
  updateKeyActions();
});
$("braveForm").onsubmit = e => {
  e.preventDefault();
  const key = $("braveKey").value.trim();
  if (key) saveBraveKey(key);
};
$("braveRemove").onclick = async () => {
  if (await ask({title: "Remove the Brave Search key?", message: "DuckDuckGo takes its place.",
    action: "Remove", danger: true})) saveBraveKey("");
};
