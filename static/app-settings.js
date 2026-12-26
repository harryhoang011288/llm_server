// The Settings panel: phone access, assistants, performance, web search key, voices.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// Settings has a list of panes. A computer shows the list beside the pane, a phone one of the two.
function openPane(name, enter = true) {
  const row = $("settings").querySelector(`[data-pane="${name}"]`);
  if (!row || row.hidden) name = "general";
  showView("settings", name);
  $("settings").classList.toggle("inPane", enter);
  watchPage(enter && narrow.matches ? () => $("settingsBack").click() : null);
  for (const other of $("settings").querySelectorAll("[data-pane]")) {
    if (other.dataset.pane === name) other.setAttribute("aria-current", "page");
    else other.removeAttribute("aria-current");
  }
  if (enter && narrow.matches) $("settingsBack").focus();
  if (name === "database" && !databaseRequest) loadDatabase();
  store.set("llm_settings_pane", name);
}
function openSettings(pane = "") {
  $("braveKey").value = "";
  sharingError("phoneError");
  settingsLoading("Loading settings…");
  openSheet("settings");
  openPane(pane || store.get("llm_settings_pane", "general"), !!pane);
  loadMe().then(() => { applyPermissions(); renderAccount(); loadPhone(); if (isAdmin()) loadSearchSettings(); });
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
  };
  try { return open(); } finally { cameFrom = null; }
}
$("toggleSettings").onclick = () => openSettings();
$("settingsBack").onclick = () => {
  $("settings").classList.remove("inPane");
  watchPage(null);
  $("settings").querySelector("[data-pane][aria-current]")?.focus();
};
for (const row of $("settings").querySelectorAll("[data-pane]")) row.onclick = () => openPane(row.dataset.pane);

function sharingError(id, message = "") {
  $(id).textContent = message;
  $(id).hidden = !message;
}

function showTailscale(prefix, info) {
  const toggle = $(prefix + "Access");
  toggle.checked = info.enabled;
  toggle.disabled = !!info.problem;
  $(prefix + "Hint").textContent = info.problem || "Share chat and API over private HTTPS with devices on your Tailscale network.";
  $(prefix + "Refresh").hidden = !info.problem;
}

async function changeSharing(toggle, service, errorId, refresh) {
  toggle.disabled = true;
  sharingError(errorId);
  try {
    await api("/api/connect/" + service, { method: "POST", body: JSON.stringify({ enabled: toggle.checked }) });
  } catch (error) {
    sharingError(errorId, error.message);
  } finally {
    await refresh();
    if (toggle.isConnected && !toggle.disabled) toggle.focus({ preventScroll: true });
  }
}

$("phoneAccess").onchange = e => changeSharing(e.currentTarget, "tailscale", "phoneError", loadPhone);
$("phoneRefresh").onclick = () => { sharingError("phoneError"); loadPhone(); };

let phoneRequest = 0;
async function loadPhone() {
  const request = ++phoneRequest;
  if (!isAdmin()) { $("phone").replaceChildren(); $("phoneControls").hidden = true; return; }
  $("phoneAccess").disabled = $("phoneRefresh").disabled = true;
  try {
    const info = await api("/api/remote");
    if (request === phoneRequest) renderPhone(info);
  } catch (error) {
    if (request !== phoneRequest) return;
    $("phone").replaceChildren();
    $("phoneRefresh").disabled = $("phoneRefresh").hidden = false;
    sharingError("phoneError", error.message);
  }
}

function renderPhone(j) {
  const box = $("phone");
  const row = $("settings").querySelector('[data-pane="phone"]');
  row.hidden = $("phoneControls").hidden = !j.editable;
  box.replaceChildren();
  if (!j.editable) return;
  showTailscale("phone", j);
  $("phoneRefresh").disabled = false;
  const line = html => box.appendChild(Object.assign(document.createElement("p"), { className: "note", innerHTML: html }));
  if (j.enabled && j.url) {
    const card = Object.assign(document.createElement("div"), { className: "cells link" });
    if (window.qrcode) {
      const qr = qrcode(0, "M"); qr.addData(j.url); qr.make();
      const q = document.createElement("div"); q.className = "qr"; q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2 });
      card.appendChild(q);
    }
    const a = document.createElement("a"); a.href = j.url; a.textContent = j.url; a.target = "_blank";
    card.appendChild(a);
    box.appendChild(card);
    line("1. Install <strong>Tailscale</strong> on your phone and sign in with the same account as this PC.");
    line("2. Scan the code or open the link, then sign in (as <code>admin</code>, or with a member account from Users).");
  } else if (!j.installed) {
    line("On Windows, choose <strong>Start → LLM Server → Enable phone access</strong> to install Tailscale and sign in.");
  } else if (!j.problem) {
    line("Turn on Tailscale access to see your private link and QR code. Home network access can stay off.");
  }
  if (!j.password_set) line("Set an admin password in <strong>Settings → Account → Change password</strong> first.");
}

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
    if (isAdmin() && $("settings").open) loadSearchSettings();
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
  for (const box of $("settings").querySelectorAll(".settingsLoad")) {
    box.hidden = !message;
    box.replaceChildren();
    if (message) box.append(Object.assign(document.createElement("p"), {className: "note", textContent: message}));
    if (retry) box.append(btn("Retry", loadSearchSettings));
  }
}

let settingsRequest = 0;
async function loadSearchSettings() {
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
  loadSearchSettings();
};
function showBraveKey(saved) {
  $("braveStatus").textContent = saved ? "Key saved. Web search uses Brave." : "No key saved. Web search uses DuckDuckGo.";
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
    showBraveKey(result.brave_key_set);
  } catch (e) { say(e.message); }
  finally { input.disabled = false; updateKeyActions(); }
}
$("braveKey").oninput = updateKeyActions;
$("braveForm").onsubmit = e => {
  e.preventDefault();
  const key = $("braveKey").value.trim();
  if (key) saveBraveKey(key);
};
$("braveRemove").onclick = async () => {
  if (await ask({title: "Remove the Brave Search key?", message: "Web search will use DuckDuckGo.",
    action: "Remove", danger: true})) saveBraveKey("");
};

function loadVoices() {
  const synth = window.speechSynthesis;
  if (!synth) { $("voice").closest("label").hidden = true; return; }
  const sel = $("voice"), want = store.get("llm_voice", "");
  const voices = synth.getVoices().slice().sort((a, b) => a.lang.localeCompare(b.lang) || a.name.localeCompare(b.name));
  sel.innerHTML = '<option value="">Device default</option>';
  for (const v of voices) sel.appendChild(new Option(`${v.name} (${v.lang})`, v.voiceURI));
  sel.value = voices.some(v => v.voiceURI === want) ? want : "";
}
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

// Plans are a device preference independent of the active assistant and sampling profile.
function loadPlanning() {
  const mode = $("planningMode"), review = $("reviewPlan");
  const hints = {
    auto: "Skip simple requests and plan more complex work.",
    fast: "Start answering immediately. Tools remain available.",
    standard: "Show a short plan and check results as they arrive.",
    deep: "Check a draft before showing it. One correction is possible."
  };
  for (const id of ["planTokens", "planSeconds"]) {
    const el = $(id);
    el.value = store.get("llm_" + id, "");
    el.onchange = () => {
      if (!el.checkValidity()) { el.reportValidity(); return; }
      store.set("llm_" + id, el.value);
    };
  }
  $("backgroundRuns").checked = store.get("llm_background", "off") === "on";
  $("backgroundRuns").onchange = () => store.set("llm_background", $("backgroundRuns").checked ? "on" : "off");
  $("keepPlan").checked = store.get("llm_keep_plan", "on") !== "off";
  $("keepPlan").onchange = () => store.set("llm_keep_plan", $("keepPlan").checked ? "on" : "off");
  const specialists = $("planSpecialists");
  specialists.checked = store.get("llm_plan_specialists", "on") !== "off";
  specialists.onchange = () => store.set("llm_plan_specialists", specialists.checked ? "on" : "off");
  mode.value = store.get("llm_planning_mode", "auto");
  if (!mode.value) mode.value = "auto";
  review.checked = store.get("llm_review_plan", "off") === "on";
  const update = () => {
    review.disabled = mode.value === "fast";
    $("planLimits").hidden = review.disabled;
    $("specialistSetting").hidden = review.disabled;
    $("planningHint").textContent = review.checked && mode.value === "auto"
      ? "Review every request, including simple ones." : hints[mode.value];
    store.set("llm_planning_mode", mode.value);
    store.set("llm_review_plan", review.checked ? "on" : "off");
  };
  mode.onchange = review.onchange = update;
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
