// The Settings panel: assistants, performance, web search key, voices.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// Each result goes through its existing menu row. Search labels and aliases only,
// never the contents of a prompt, key, account or server configuration.
const settingsTopics = {
  account: [["API key for this browser", "accountAdvanced", "advanced authentication"]],
  general: [
    ["Theme", "theme", "appearance automatic light dark mode"],
    ["Reasoning", "reasoning", "thinking"],
    ["Image OCR", "ocrInput", "attachments read text png jpeg"],
    ["Voice", "voiceOptions", "dictation microphone speech read aloud"],
    ["Keyboard shortcuts", "searchKey", "keys hotkeys search chats canvas"]
  ],
  answers: [
    ["Answer plan", "planningMode", "planning"],
    ["Edit and approve", "reviewPlan", "approval review plan"],
    ["Background work", "backgroundRuns", "keep working leave chat"]
  ],
  style: [
    ["System prompt", "system"], ["Assistants", "assistantsBtn", "presets"],
    ["Answer profile", "qualityProfile"], ["Temperature", "temperature"], ["Max tokens", "maxTokens", "reply length"],
    ["Sampling and document relevance", "qualityOptions", "top k min p repeat penalty cosine"]
  ],
  toolsBtn: [["Web search", "webSearch", "brave api key duckduckgo index wikipedia"]]
};
const settingsAliases = {
  kbBtn: "documents collections folders", database: "database connection tables",
  modelsBtn2: "download switch hugging face", performance: "cache context memory parallel gpu",
  usersBtn: "members permissions", connectBtn: "api keys apps phone qr lan sharing tailscale",
  usageBtn: "activity statistics", selfCheckBtn: "diagnostics health disk backups https", about: "version"
};
let settingsOrigin = null;
function settingResult(row, name, title, target) {
  const result = btn("", () => {
    if (row.hidden) return;
    settingsOrigin = result;
    result.focus({preventScroll:true});
    row.click();
    if (!target) return;
    const disclosure = target.closest("details");
    if (disclosure) disclosure.open = true;
    const control = target.matches("details") ? target.querySelector("summary") : target;
    if (!narrow.matches) control.focus({preventScroll:true});
    (target.closest("label") || target).scrollIntoView({block:"nearest"});
  });
  result.className = "row nav";
  const label = Object.assign(document.createElement("span"), {textContent:title});
  if (target) label.append(Object.assign(document.createElement("small"), {textContent:name}));
  result.append(label);
  return result;
}
function searchSettings() {
  const query = $("settingsSearch").value.trim().toLowerCase();
  const results = $("settingsResults");
  const previous = settingsOrigin?.textContent;
  // The list is also made again when the account has loaded. The keyboard stays on its result.
  const focused = results.contains(document.activeElement) && document.activeElement.textContent;
  settingsOrigin = null;
  results.replaceChildren();
  results.closest(".body").scrollTop = 0;
  $("settingsIndex").hidden = !!query;
  results.hidden = !query;
  $("settingsMatches").textContent = "";
  if (!query) return;
  const words = query.split(/[\s-]+/).filter(Boolean);
  const matches = text => words.length && words.every(w => text.toLowerCase().includes(w));
  for (const row of $("settingsIndex").querySelectorAll("button:not([hidden])")) {
    const key = row.dataset.pane || row.id;
    const name = key === "account" ? "Account" : row.textContent;
    const before = results.childElementCount;
    for (const [title, id, aliases = ""] of settingsTopics[key] || []) {
      const needsPlan = id === "reviewPlan" && !planningOn();
      const target = needsPlan ? $("planningMode") : $(id);
      if (id !== "webSearch" && target.closest("[hidden]:not([data-view])")) continue;
      if (!matches(title + " " + aliases)) continue;
      results.append(settingResult(row, needsPlan ? "Answers · Turn on Answer plan" : name, title, target));
    }
    let aliases = settingsAliases[key] || "";
    if (key === "account" && me && me.via !== "key") aliases += " password security" + (me.user.has_password ? " second step authenticator 2fa" : "");
    if (key === "usersBtn" && canAdminister()) aliases += " roles admin log";
    if (key === "about" && canAdminister()) aliases += " updates releases";
    if (before === results.childElementCount && matches(name + " " + aliases)) results.append(settingResult(row, name, name));
  }
  if (previous) settingsOrigin = [...results.children].find(item => item.textContent === previous);
  if (focused) ([...results.children].find(item => item.textContent === focused) || $("settingsSearch")).focus();
  const total = results.childElementCount;
  $("settingsMatches").textContent = total ? total + (total === 1 ? " result" : " results") : "No matching settings.";
}
$("settingsSearch").oninput = searchSettings;
$("settingsResults").onkeydown = e => {
  if (e.key === "ArrowUp") (e.target.previousElementSibling || $("settingsSearch")).focus();
  else if (e.key === "ArrowDown") e.target.nextElementSibling?.focus();
  else return;
  e.preventDefault();
};
$("settingsSearch").onkeydown = e => {
  if (e.isComposing || !e.target.value) return;
  if (e.key === "Escape") { e.target.value = ""; searchSettings(); }
  else if (e.key === "Enter") $("settingsResults").firstElementChild?.click();
  else if (e.key === "ArrowDown") $("settingsResults").firstElementChild?.focus();
  else return;
  e.preventDefault();
};

// Settings has a list of panes. A computer shows the list beside the pane, a phone one of the two.
function openPane(name, enter = true) {
  // Voice used to have a page of its own. Restore it inside General.
  if (name === "voice") {
    name = "general";
    $("voiceOptions").open = !$("voiceOptions").hidden;
  }
  const rows = $("settings").querySelectorAll("[data-pane]");
  if (![...rows].some(row => row.dataset.pane === name && !row.hidden)) name = "general";
  showView("settings", name);
  $("settings").classList.toggle("inPane", enter);
  watchPage(enter && narrow.matches ? () => $("settingsBack").click() : null);
  for (const other of rows) {
    if (other.dataset.pane === name) other.setAttribute("aria-current", "page");
    else other.removeAttribute("aria-current");
  }
  if (enter && narrow.matches) $("settingsBack").focus();
  if (name === "database" && !databaseRequest) loadDatabase();
  store.set("llm_settings_pane", name);
}
function openSettings(pane = "") {
  $("settingsSearch").value = "";
  searchSettings();
  settingsLoading("Loading settings…");
  openSheet("settings");
  openPane(pane || store.get("llm_settings_pane", "general"), !!pane);
  if (!pane && !narrow.matches) $("settingsSearch").focus();
  loadMe().then(() => { applyPermissions(); renderAccount(); if (canAdminister()) loadServerSettings(); });
}
// Opens another sheet from Settings. Only one shows at a time; Back on it returns to Settings as it was.
function fromSettings(open) {
  const origin = document.activeElement;
  closeSheet("settings");
  const { _view: pane, classList } = $("settings"), inPane = classList.contains("inPane");
  cameFrom = () => {
    openSheet("settings");
    openPane(pane, inPane);
    if ($("settings").contains(origin)) origin.focus();
    else if (!$("settingsResults").hidden) (settingsOrigin || $("settingsSearch")).focus();
  };
  try { return open(); } finally { cameFrom = null; }
}
$("toggleSettings").onclick = () => openSettings();
$("settingsBack").onclick = () => {
  $("settings").classList.remove("inPane");
  watchPage(null);
  if (!$("settingsResults").hidden) (settingsOrigin || $("settingsSearch")).focus();
  else $("settings").querySelector("[data-pane][aria-current]")?.focus();
};
for (const row of $("settings").querySelectorAll("[data-pane]")) row.onclick = () => openPane(row.dataset.pane);

let editing = null;
function openAssistants() { openSheet("assistants"); renderAssistants(); }
function renderAssistants() {
  const box = $("alist"); box.innerHTML = "";
  for (const a of assistants)
    box.appendChild(listRow({ name: a.name, detail: a.builtin ? "Uses Settings > Instructions and style" : "Temperature " + a.temp,
      open: a.builtin ? null : () => editAssistant(a) }));
}
function editAssistant(a) {
  editing = a;
  showView("assistants", "form", a ? a.name : "New assistant");
  $("aName").value = a ? a.name : ""; $("aSystem").value = a ? a.system : "";
  $("aTemp").value = a ? a.temp : 0.7;
  $("aDelete").hidden = !a;
  if (!a) $("aName").focus();
}
function assistantSaved() { saveAssistants(); renderAssistants(); showAssistant(); showView("assistants", "list"); }
$("aNew").onclick = () => editAssistant(null);
$("aform").onsubmit = e => {
  e.preventDefault();
  const data = { name: $("aName").value.trim() || "Assistant", system: $("aSystem").value.trim(),
                 temp: Math.min(2, Math.max(0, parseFloat($("aTemp").value) || 0)) };
  if (editing) Object.assign(editing, data); else assistants.push({ id: uid(), ...data });
  assistantSaved();
};
$("aDelete").onclick = async () => {
  if (!editing || !await ask({ title: `Delete “${editing.name}”?`, message: "Chats using it switch to Default.", action: "Delete", danger: true })) return;
  assistants = assistants.filter(a => a !== editing);
  assistantSaved();
};
$("assistantsBtn").onclick = () => fromSettings(openAssistants);

async function refreshEngineSettings() {
  await loadInfo(() => {
    if (canAdminister() && $("settings").open) loadServerSettings();
  });
}

function perfHint() {
  const n = +$("perfParallel").value, ctx = +$("perfCtx").value, k = Math.round(ctx / 1024) + "K";
  let t = n === 1
    ? `One reply at a time: each answer is as fast as possible; others wait in line. Each conversation can use up to ${k} tokens.`
    : `Up to ${n} replies can run together. The ${k} context is shared across active replies. ` +
      `Each reply gets about ${Math.floor(ctx / n).toLocaleString()} tokens if they share evenly. ` +
      `A single conversation can still use the full pool. Large requests may queue until context is free.`;
  if (ctx > 16384) t += " More context uses more GPU memory; if the model fails to load afterwards, pick a lower value.";
  if (!$("autoCtxLabel").hidden && $("autoCtx").checked) {
    t = "Up to " + k + " tokens. Startup can reduce context and limits automatic prompt caching to 25% of available Windows RAM. On allocation failure, Q8 can fall back to Q4 KV, which may reduce accuracy.";
    if (info.ctx) t += " Current context: " + info.ctx.toLocaleString() + " tokens.";
  }
  if (!$("adaptiveDraftLabel").hidden && $("adaptiveDraft").checked)
    t += " Tuning may reload the engine after 60 seconds idle. New requests can be unavailable while it reloads.";
  $("perfHint").textContent = t + " Applying restarts the model (about 30 seconds).";
}
const performancePresets = { balanced: [16384, 2, "q8_0"], solo: [16384, 1, "q8_0"],
  long: [32768, 1, "q4_0"], concurrent: [16384, 4, "q8_0"], shared: [16384, 4, "q4_0"] };
$("perfPreset").onchange = () => {
  const values = performancePresets[$("perfPreset").value];
  if (!values) return;
  [$("perfCtx").value, $("perfParallel").value, $("perfKV").value] = values;
  perfHint();
};
for (const id of ["perfParallel", "perfCtx", "perfKV"]) $(id).onchange = () => {
  $("perfPreset").value = "";
  perfHint();
};
$("autoCtx").onchange = perfHint;
$("adaptiveDraft").onchange = perfHint;
$("perfApply").onclick = async () => {
  const body = { parallel: +$("perfParallel").value, ctx: +$("perfCtx").value };
  if (!$("cacheControls").hidden) {
    const mb = $("promptMB");
    if (!mb.reportValidity()) return;
    body.prompt_cache_mb = mb.value === "" ? null : mb.valueAsNumber;
    body.kv_cache = $("perfKV").value;
  }
  if (!$("autoCtxLabel").hidden) body.auto_ctx = $("autoCtx").checked;
  if (!$("adaptiveDraftLabel").hidden) body.adaptive_draft = $("adaptiveDraft").checked;
  $("perfApply").disabled = true;
  try {
    await api("/app/v1/settings", { method: "POST", body: JSON.stringify(body) });
    engineChanging("restarting", refreshEngineSettings);
  } catch (e) { say(e.message); }
  $("perfApply").disabled = false;
};

function settingsLoading(message, retry = false) {
  $("perf").hidden = $("braveForm").hidden = !!message;
  for (const box of document.querySelectorAll(".settingsLoad")) {
    box.hidden = !message;
    box.replaceChildren();
    if (message) box.append(Object.assign(document.createElement("p"), {className: "note", textContent: message}));
    if (retry) box.append(btn("Retry", loadServerSettings));
  }
}

let settingsRequest = 0;
async function loadServerSettings() {
  const request = ++settingsRequest;
  settingsLoading("Loading settings…");
  try {
    const j = await api("/app/v1/settings");
    if (request !== settingsRequest) return;
    settingsLoading("");
    $("settingsError").hidden = !j.settings_error;
    $("settingsError").textContent = j.settings_error || "";
    $("perf").hidden = !j.can_parallel;
    if (j.can_parallel) {
      $("cacheControls").hidden = $("perfPresetRow").hidden = !j.can_cache;
      $("perfPreset").value = "";
      $("perfKV").value = j.kv_cache || "q8_0";
      $("promptMB").value = j.prompt_cache_mb ?? "";
      $("autoCtxLabel").hidden = !j.gpu_engine;
      $("autoCtx").checked = !!j.auto_ctx;
      $("adaptiveDraftLabel").hidden = !j.draft;
      $("adaptiveDraft").checked = !!j.adaptive_draft;
      $("perfParallel").value = String(j.parallel);
      const sel = $("perfCtx");
      if (j.ctx && ![...sel.options].some(o => +o.value === j.ctx)) sel.appendChild(new Option(Math.round(j.ctx / 1024) + "K", j.ctx));
      if (j.ctx) sel.value = String(j.ctx);
      perfHint();
    }
    showDraft(j.draft);
    if (!j.can_parallel) {
      const box = $("settings").querySelector('[data-view="performance"] .settingsLoad');
      box.hidden = false;
      box.textContent = "Performance controls are unavailable for this engine.";
    }
    showBraveKey(j.brave_key_set);
  } catch (e) {
    if (request === settingsRequest) settingsLoading("Could not load settings. " + e.message, true);
  }
}
function showDraft(d) {
  $("draftRow").hidden = !d;
  if (!d) return;
  $("draftOn").checked = !!d.enabled; $("draftOn").disabled = !d.model;
  $("draftName").textContent = d.model || "None";
  const kept = d.drafted ? ` The model kept ${Math.round(100 * d.accepted / d.drafted)}% of its guesses so far.` : "";
  $("draftHint").textContent = !d.model
    ? "A small model of the same family guesses a few words ahead and the model checks them at once: replies come faster, with the same text. Set one in Models (Use as draft)."
    : d.use ? "In use: it guesses a few words ahead, the model checks them at once, so replies come faster." + kept + (d.note ? " " + d.note : "")
    : (d.reason || "Not used.");
  if (d.use && d.depth) $("draftHint").textContent += " Up to " + d.depth + " draft tokens per step.";
}
$("draftOn").onchange = async () => {
  $("draftOn").disabled = true;
  try {
    await api("/app/v1/settings", { method: "POST", body: JSON.stringify({ draft: $("draftOn").checked }) });
    engineChanging("restarting", refreshEngineSettings);
  } catch (e) { say(e.message); }
  loadServerSettings();
};
function loadVoices() {
  const synth = window.speechSynthesis;
  if (!synth) return;
  const sel = $("voice"), want = store.get("llm_voice", "");
  const voices = synth.getVoices().slice().sort((a, b) => a.lang.localeCompare(b.lang) || a.name.localeCompare(b.name));
  sel.innerHTML = '<option value="">Device default</option>';
  for (const v of voices) sel.appendChild(new Option(`${v.name} (${v.lang})`, v.voiceURI));
  sel.value = voices.some(v => v.voiceURI === want) ? want : "";
}
$("voiceOutput").hidden = !window.speechSynthesis;
$("voiceOptions").hidden = !window.speechSynthesis && !voiceInputOk();
if (window.speechSynthesis) speechSynthesis.onvoiceschanged = loadVoices;
loadVoices();
$("voice").onchange = () => store.set("llm_voice", $("voice").value);
for (const id of ["rate", "autoRead"]) {
  const el = $(id), key = "llm_" + id;
  if (el.type === "checkbox") { el.checked = store.get(key, "0") === "1"; el.onchange = () => store.set(key, el.checked ? "1" : "0"); }
  else { el.value = store.get(key, el.value); el.onchange = () => store.set(key, el.value); }
}

$("checkUpdate").onclick = async () => {
  const button = $("checkUpdate"), result = $("updateResult");
  button.disabled = true;
  result.textContent = "Checking GitHub…";
  try {
    const release = await api("/app/v1/settings/check-update", { method: "POST" });
    result.textContent = release.available ? "Update available · v" + release.latest : "No newer release";
  } catch (e) {
    result.textContent = e.message;
  } finally {
    button.disabled = false;
  }
};

// Checkpoints are automatic. Respect earlier opt-outs on this device.
const planCheckpoints = store.get("llm_keep_plan", "on") !== "off";

function planningOn() {
  return $("planningMode").value === "on";
}

function loadPlanning() {
  const mode = $("planningMode"), review = $("reviewPlan");
  $("backgroundRuns").checked = store.get("llm_background", "off") === "on";
  $("backgroundRuns").onchange = () => store.set("llm_background", $("backgroundRuns").checked ? "on" : "off");
  // Fast was the only previous setting that always skipped the planner.
  mode.value = ["off", "fast"].includes(store.get("llm_planning_mode", "on")) ? "off" : "on";
  review.checked = store.get("llm_review_plan", "off") === "on";
  const update = () => {
    const enabled = planningOn();
    review.closest("label").hidden = !enabled;
    review.disabled = !enabled;
    $("planRetention").hidden = !enabled || !planCheckpoints;
    $("planningHint").textContent = enabled
      ? "Plan every answer, including short replies."
      : "Answer directly. Tools remain available. " + (review.checked
          ? "Turning Answer plan back on will also restore approval before running."
          : "Turn on Answer plan to review and approve steps before running.");
    store.set("llm_planning_mode", mode.value);
    store.set("llm_review_plan", review.checked ? "on" : "off");
  };
  review.onchange = update;
  mode.onchange = () => {
    update();
    if ($("settingsSearch").value) searchSettings();
    renderMessages();  // Refresh recovery actions on the last message.
  };
  update();
}
loadPlanning();

// Keep sampling overrides local to this chat model, separate from saved assistants.
const samplingIds = ["top_k", "min_p", "repeat_penalty", "kb_min_similarity"];
let qualityModel = null;
function loadQuality(model, embedder) {
  const pair = JSON.stringify([model, embedder]);
  if (qualityModel === pair) return;
  qualityModel = pair;
  for (const id of ["qualityProfile", ...samplingIds]) {
    const scope = id === "kb_min_similarity" ? pair : model;
    const el = $(id), key = "llm_quality:" + scope + ":" + id;
    el.value = store.get(key, "");
    if (el.validity && !el.validity.valid) el.value = "";
    el.onchange = () => {
      if (!el.reportValidity()) { el.value = store.get(key, ""); return; }
      store.set(key, el.value);
      showQuality();
    };
  }
  showQuality();
}
function showQuality() {
  const custom = getAssistant(current?.assistantId).id !== "default";
  $("qualityProfile").disabled = custom;
  $("temperature").disabled = custom || !!$("qualityProfile").value;
  for (const id of samplingIds) $(id).disabled = custom;
}
function answerOptions(chat) {
  if (getAssistant(chat.assistantId).id !== "default") return {temperature: chatTemp(chat)};
  const profile = $("qualityProfile").value;
  const opts = profile ? {quality_profile: profile} : {temperature: chatTemp(chat)};
  for (const id of samplingIds) {
    const el = $(id);
    if (el.value !== "" && el.validity.valid) opts[id] = el.valueAsNumber;
  }
  return opts;
}
