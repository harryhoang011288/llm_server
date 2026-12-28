// Web search in Tools and web search: the server's own index, the engine it falls back on, and the Brave key.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let webIndex = null, webTimer = null, webRequest = 0;

function scheduleWebRefresh() {
  clearTimeout(webTimer);
  if ($("toolsPanel").open && $("webSearch").open && webIndex?.running) webTimer = setTimeout(loadWebIndex, 5000);
}
async function loadWebIndex(change = null) {
  const request = ++webRequest;
  clearTimeout(webTimer);
  const retrying = !$("webLoad").hidden;
  if (!webIndex) {
    $("braveStatus").textContent = "Loading…";
    $("webOptions").hidden = $("webLoad").hidden = true;
  }
  try {
    const result = await api("/app/v1/search", change ? {method:"POST", body:JSON.stringify(change)} : {});
    if (request !== webRequest) return;
    showWebIndex(result);
    $("webOptions").hidden = false;
    if (retrying) $("webSearch").querySelector("summary").focus();
  } catch (e) {
    if (request !== webRequest) return;
    if (change && webIndex && e.status >= 400 && e.status < 500 && e.status !== 403) {
      showWebIndex(webIndex);
      say(e.message);
    } else {
      webIndex = null;
      $("webOptions").hidden = true;
      $("braveStatus").textContent = "Unavailable";
      $("webLoad").hidden = false;
      listStatus($("webLoad"), "Couldn’t load search settings. " + e.message, loadWebIndex);
    }
  }
  scheduleWebRefresh();
}
function changeWebIndex(change) {
  if (webIndex) return loadWebIndex(change);
}
function showWebSpeed() {
  const daily = {slow:"40,000 pages and 5 GB", normal:"200,000 pages and 25 GB", fast:"1 million pages and 110 GB"};
  $("webSpeedText").textContent = "About " + daily[$("webSpeed").value] + " of downloads a day at full speed";
}
function showWebIndex(j) {
  const count = n => n.toLocaleString(), started = j.wide || j.sites.length > 0 || j.topics.length > 0 || j.wikipedia.length > 0 || j.known > 0;
  const engine = j.backup_engine === "brave" ? "Brave" : "DuckDuckGo";
  // Before the first build, the two limits are local choices. Keep them across a provider change.
  if (started || !webIndex || webIndex.started) {
    if (![...$("webSpace").options].some(o => +o.value === j.max_gb)) $("webSpace").append(new Option(j.max_gb + " GB", j.max_gb));
    $("webSpace").value = String(j.max_gb);
    $("webSpeed").value = j.speed;
    showWebSpeed();
  }
  webIndex = { ...j, started, running: started && !j.paused };
  $("braveStatus").textContent = !started ? (j.backup ? engine : "Off") : "Own index" + (j.backup ? ", then " + engine : "");
  $("webBuild").hidden = $("webStartHint").hidden = started;
  $("webState").hidden = $("webIndex").hidden = !started;
  $("webBackupName").textContent = engine;
  $("webBackup").checked = j.backup;
  $("webBackupTitle").textContent = started ? "When the index finds too little" : "Search engine";
  showWebBackup(engine, j);
  if (!started) return;
  const size = j.bytes >= 1e9 ? (j.bytes / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(j.bytes / 1e6)) + " MB";
  $("webState").textContent = `${count(j.read)} pages read, ${count(j.known - j.read)} more known by their links. ${size} of ${j.max_gb} GB.` +
    (j.paused ? " Visits are off." : j.wider_web?.note ? " " + j.wider_web.note + "." : "");
  $("webVisits").checked = !j.paused;
  $("webWide").checked = j.wide;
  $("webWideText").textContent = j.wider_web ? `The most visited websites, a few pages of each. ${count(j.wider_web.read)} pages so far.`
    : "The most visited websites, a few pages of each";
  $("webWikipediaText").textContent = j.wikipedia_files.length ? j.wikipedia_files.map(webWikipedia).join(" ") : "Languages to read from its monthly files";
  for (const [id, value] of [["webLanguages", j.languages.join(", ")], ["webWikipedia", j.wikipedia.join(", ")], ["webContact", j.contact]])
    if (document.activeElement !== $(id)) $(id).value = value;
  $("webSites").replaceChildren(...j.sites.map(webSite));
  j.topic_lists.forEach(showWebTopic);
}
function showWebBackup(engine, j) {
  const { answered, refused, failed } = j.backup_week, asked = answered + refused + failed, times = n => n === 1 ? "once" : `${n.toLocaleString()} times`;
  $("webBackupNote").hidden = !asked || !j.backup;
  $("webBackupNote").textContent = `In the last 7 days ${engine} answered ${answered.toLocaleString()} of ${asked.toLocaleString()} searches.` +
    (refused ? ` It took this server for a program ${times(refused)}, and gave it nothing.` : "") + (failed ? ` It couldn’t be reached ${times(failed)}.` : "") +
    (refused > asked / 5 ? " Wikipedia in your index or a Brave key helps then." : "");
}
// A row stays while its numbers change, so that a switch in use keeps the focus.
function showWebTopic(topic) {
  const element = (tag, more) => Object.assign(document.createElement(tag), more), id = "webTopic-" + topic.id;
  if (!$(id)) {
    const row = element("label", { className: "row" }), name = element("span", { textContent: topic.title });
    name.append(element("small", { id: id + "-text" }));
    row.append(name, element("input", { type: "checkbox", className: "switch", id, onchange: e => changeWebTopic(topic.id, e.target) }));
    $("webTopics").append(row);
  }
  $(id).checked = topic.on;
  $(id + "-text").textContent = topic.about + ". " + (topic.on ? `${topic.read.toLocaleString()} of about ${topic.pages.toLocaleString()} pages read, from ${topic.websites_read} of ${topic.websites.length} websites.`
    : `${topic.websites.length} websites, about ${topic.pages.toLocaleString()} pages and ${topic.gb} GB.`);
}
async function changeWebTopic(id, box) {
  const topic = webIndex.topic_lists.find(t => t.id === id);
  if (!box.checked && topic.read && !await ask({ title: `Leave out ${topic.title}?`, message: `Its ${topic.read.toLocaleString()} pages leave the index. Reading them again takes hours.`,
    action: "Leave out", danger: true })) { box.checked = true; return; }
  changeWebIndex({ topics: [...webIndex.topics.filter(t => t !== id), ...(box.checked ? [id] : [])] });
}
const webWikipedia = f => `${f.language}: ` + (f.note ? f.note + "." : f.share === 1 ? `${f.read.toLocaleString()} articles.`
  : `${f.read.toLocaleString()} articles so far, ${Math.floor(f.share * 100)}% of the file.`);
const webSizes = { small: "Small, 300 pages", medium: "Medium, 3,000 pages", large: "Large, 30,000 pages" };
function webSite(site) {
  const name = site.url.replace(/^https?:\/\//, "").replace(/\/$/, "");
  const row = listRow({ picture: "globe", name, kind: site.note ? "st-error" : "",
    detail: site.note || `${site.read.toLocaleString()} of up to ${site.most.toLocaleString()} pages read, ${(site.known - site.read).toLocaleString()} more known` });
  row.append(moreBtn("More for " + name, [
    ...Object.entries(webSizes).map(([size, label]) => ({ label, checked: site.size === size, run: () => changeWebIndex({ add: { url: site.url, size } }) })),
    { label: "Remove", danger: true, run: async () => {
      if (await ask({ title: `Remove ${name}?`, message: "Its pages leave the index.", action: "Remove", danger: true })) changeWebIndex({ remove: site.url });
    } }]));
  return row;
}
$("webBuild").onclick = async () => {
  // The languages of this browser are a good first guess.
  const languages = [...new Set((navigator.languages || []).map(x => x.slice(0, 2).toLowerCase()).filter(x => /^[a-z]{2}$/.test(x)))].slice(0, 5);
  $("webBuild").disabled = true;
  // Simple English is small and has the facts. All of English needs 40 GB.
  await changeWebIndex({ wide: true, paused: false, languages, max_gb: +$("webSpace").value, speed: $("webSpeed").value,
    wikipedia: [...new Set(languages.map(x => x === "en" ? "simple" : x))].slice(0, 2) });
  $("webBuild").disabled = false;
};
$("webVisits").onchange = () => changeWebIndex({ paused: !$("webVisits").checked });
$("webBackup").onchange = () => changeWebIndex({ backup: $("webBackup").checked });
$("webWide").onchange = async () => {
  const on = $("webWide").checked, pages = webIndex.wider_web?.read || 0;
  if (!on && pages && !await ask({ title: "Leave out the wider web?", message: `Its ${pages.toLocaleString()} pages leave the index. Reading them again takes days.`,
    action: "Leave out", danger: true })) { $("webWide").checked = true; return; }
  changeWebIndex({ wide: on });
};
$("webSpace").onchange = () => { if (webIndex?.started) changeWebIndex({ max_gb: +$("webSpace").value }); };
$("webSpeed").onchange = () => {
  showWebSpeed();
  if (webIndex?.started) changeWebIndex({ speed: $("webSpeed").value });
};
$("webLanguages").onchange = () => changeWebIndex({ languages: $("webLanguages").value.split(/[\s,;]+/).filter(Boolean) });
$("webWikipedia").onchange = async () => {
  const wanted = $("webWikipedia").value.toLowerCase().split(/[\s,;]+/).filter(Boolean), gone = webIndex.wikipedia_files.filter(f => f.read && !wanted.includes(f.language));
  if (gone.length && !await ask({ title: "Leave out Wikipedia?", message: `The articles in ${gone.map(f => f.language).join(" and ")} leave the index. Reading them again takes a while.`,
    action: "Leave out", danger: true })) { $("webWikipedia").value = webIndex.wikipedia.join(", "); return; }
  changeWebIndex({ wikipedia: wanted });
};
$("webContact").onchange = () => changeWebIndex({ contact: $("webContact").value.trim() });
$("webAdd").onclick = async () => {
  const url = await ask({ title: "Add a website", message: "The server reads up to 3,000 of its pages, as far as the website allows it. An address with a path, such as docs.python.org/3/, takes only what is below it.",
    action: "Add", field: { placeholder: "example.com", max: 300 } });
  if (url) changeWebIndex({ add: { url, size: "medium" } });
};
$("webSearch").addEventListener("toggle", scheduleWebRefresh);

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
    const result = await api("/app/v1/settings", { method: "POST", body: JSON.stringify({ brave_api_key: key }) });
    input.value = "";
    await loadWebIndex();
    showBraveKey(result.brave_key_set);
  } catch (e) { say(e.message); }
  finally { input.disabled = false; updateKeyActions(); }
}
$("braveKey").oninput = updateKeyActions;
$("toolsPanel").addEventListener("close", () => {
  ++webRequest;
  clearTimeout(webTimer);
  webIndex = null;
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
