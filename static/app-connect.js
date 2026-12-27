// Apps and devices: addresses, API keys and code samples.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let conn = null, newKey = null, codeTab = "python";
function kvRow(box, k, v, copy = true, hint = "") {
  const row = Object.assign(document.createElement("div"), { className: "row" }), text = document.createElement("span");
  text.append(Object.assign(document.createElement("small"), { textContent: k }),
    v ? Object.assign(document.createElement("code"), { textContent: v }) : Object.assign(document.createElement("span"), { className: "hint", textContent: hint }));
  row.append(text);
  if (v && copy) {
    const b = iconBtn("copy", "Copy", el => copyText(v, el), "Copy " + k);
    b.className = "round";
    row.append(b);
  }
  box.append(row);
}
function clearNewKey() {
  newKey = null;
  $("cNewKey").replaceChildren();
  $("cSettings").replaceChildren();
  $("cCode").replaceChildren();
}
async function openConnect() {
  clearNewKey();
  openSheet("connect");
  $("connect").querySelector(".body").scrollTop = 0;
  return loadConnect();
}
const createKeyButton = $("cKeyForm").querySelector("[type=submit]");
async function loadConnect() {
  sharingError();
  $("lanControls").hidden = true;
  listStatus($("cAddr"), "Loading addresses…");
  $("cKeys").replaceChildren();
  createKeyButton.disabled = $("cCopyCode").disabled = true;
  if (await refreshAddresses()) loadKeys();
}
function sharingError(message = "") {
  $("lanError").textContent = message;
  $("lanError").hidden = !message;
}
function showTailscale(info) {
  $("tailscaleAccess").checked = info.enabled;
  $("tailscaleAccess").disabled = !!info.problem;
  $("tailscaleRefresh").hidden = !info.problem;
  $("tailscaleHint").textContent = info.problem || "Share chat and API over private HTTPS. Home network access can stay off.";
  if (!info.installed) $("tailscaleHint").textContent += " On Windows, choose Start → LLM Server → Enable phone access.";
  $("sharingPassword").hidden = info.password_set;
  if (!info.enabled || !info.url) return;
  $("phoneLink").href = info.url;
  const box = $("phone").querySelector(".qr");
  box.hidden = !window.qrcode;
  if (window.qrcode) {
    const qr = qrcode(0, "M");
    qr.addData(info.url);
    qr.make();
    box.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2 });
  }
  $("phone").hidden = false;
}
let addressRequest = 0;
async function refreshAddresses() {
  const request = ++addressRequest;
  $("lanAccess").disabled = $("tailscaleAccess").disabled = $("tailscaleRefresh").disabled = true;
  $("sharingPassword").hidden = $("phone").hidden = true;
  $("phoneLink").removeAttribute("href");
  $("phone").querySelector(".qr").replaceChildren();
  try {
    const info = await api("/api/connect");
    if (request !== addressRequest) return false;
    conn = info;
  } catch (e) {
    if (request !== addressRequest) return false;
    $("lanControls").hidden = true;
    $("cSettings").replaceChildren();
    $("cCode").replaceChildren();
    $("cCopyCode").disabled = true;
    listStatus($("cAddr"), e.message, loadConnect);
    return false;
  }
  $("lanAccess").disabled = $("tailscaleRefresh").disabled = false;
  $("cCopyCode").disabled = false;
  $("lanControls").hidden = !conn.lan_editable;
  $("lanAccess").checked = conn.lan_enabled;
  if (conn.tailscale) showTailscale(conn.tailscale);
  const a = $("cAddr"); a.innerHTML = "";
  if (conn.public_url) kvRow(a, "Internet (HTTPS)", conn.public_url);
  kvRow(a, "This PC", conn.local_url);
  kvRow(a, "Home network", conn.lan_url, true, conn.lan_enabled ? "On. No network address detected." : "Off");
  kvRow(a, "Tailscale", conn.tailscale_url, true, conn.tailscale?.problem ? "Unavailable" : "Off");
  renderConnectSettings();
  return true;
}
async function changeSharing(toggle, service) {
  const request = addressRequest;
  $("lanAccess").disabled = $("tailscaleAccess").disabled = $("tailscaleRefresh").disabled = true;
  sharingError();
  try {
    await api("/api/connect/" + service, { method: "POST", body: JSON.stringify({ enabled: toggle.checked }) });
  } catch (error) {
    if (request === addressRequest) sharingError(error.message);
  }
  if (!$("connect").open || request !== addressRequest) return;
  if (await refreshAddresses() && !toggle.disabled) toggle.focus({ preventScroll: true });
}
$("tailscaleAccess").onchange = e => changeSharing(e.currentTarget, "tailscale");
$("lanAccess").onchange = e => changeSharing(e.currentTarget, "lan");
$("tailscaleRefresh").onclick = () => { sharingError(); refreshAddresses(); };
function baseUrl() { return (conn && (conn.public_url || conn.lan_url || conn.tailscale_url || conn.local_url)) || location.origin; }
function renderConnectSettings() {
  const b = baseUrl(), box = $("cSettings"); box.innerHTML = "";
  kvRow(box, "OpenAI-compatible base URL", b + "/v1");
  kvRow(box, "Ollama-compatible URL", b);
  kvRow(box, "API key", newKey?.key || "", true, "Create one below (not needed for apps on this PC).");
  kvRow(box, "Model name", conn ? conn.model : "", true, "");
  kvRow(box, "Embeddings", conn && conn.embeddings === "ok" ? b + "/v1/embeddings" : "", true,
        conn && conn.embeddings === "loading" ? "Embedding model is loading…" : "Not available (no embedding model).");
  renderCode();
}
async function loadKeys() {
  const box = $("cKeys");
  createKeyButton.disabled = true;
  listStatus(box, "Loading keys…");
  let j;
  try { j = await api("/api/keys"); }
  catch (e) { listStatus(box, e.message, loadKeys); return; }
  box.replaceChildren();
  createKeyButton.disabled = false;
  const scopes = $("cScopes"); scopes.replaceChildren();
  for (const name of j.scopes) {
    const label = document.createElement("label"), cb = document.createElement("input");
    cb.type = "checkbox"; cb.value = name;
    cb.checked = ["models:read", "generation:create", "embeddings:create"].includes(name);
    label.append(cb, Object.assign(document.createElement("span"), { textContent: name })); scopes.append(label);
  }
  const us = $("cKeyUser"), keep = us.value; us.innerHTML = "";
  for (const u of j.users) us.appendChild(new Option(u.username, u.id));
  if (j.users.some(u => String(u.id) === keep)) us.value = keep;
  $("cKeyUserRow").hidden = j.users.length === 1 && !!us.value;
  if (!j.keys.length) box.innerHTML = '<div class="row hint">No keys yet.</div>';
  for (const k of j.keys) {
    const row = listRow({ picture: "key", name: k.name });
    function detail(text) {
      const line = document.createElement("span"); line.className = "sz"; line.textContent = text;
      row.querySelector(".txt").appendChild(line);
    }
    detail(`${k.user} · ${k.prefix} · ${k.last_used ? "used " + new Date(k.last_used * 1000).toLocaleString() : "no recorded use"}`);
    if (k.usage_today) {
      const { requests, tokens } = k.usage_today;
      detail(`Today · ${requests.toLocaleString()} request${requests === 1 ? "" : "s"} · ${tokens.toLocaleString()} token${tokens === 1 ? "" : "s"}`);
    }
    const { tokens_per_day, requests_per_minute, concurrent } = k.limits || {};
    const limits = [];
    if (tokens_per_day) limits.push(tokens_per_day.toLocaleString() + " tokens/day");
    if (requests_per_minute) limits.push(requests_per_minute.toLocaleString() + " requests/min");
    if (concurrent) limits.push(concurrent.toLocaleString() + " at once");
    if (limits.length) detail("Limits · " + limits.join(" · "));
    if (k.expires_at) {
      const expiry = new Date(k.expires_at * 1000);
      detail((expiry <= Date.now() ? "Expired " : "Expires ") + expiry.toLocaleString());
    }
    detail(k.scopes ? k.scopes.join(", ") || "no permissions" : "legacy access");
    const revoke = btn("Revoke", async () => {
      if (!await ask({ title: `Revoke the key for “${k.name}”?`, message: "Apps using it stop working.", action: "Revoke", danger: true })) return;
      await api("/api/keys/" + k.id, { method: "DELETE" });
      if (newKey?.name === k.name) {
        clearNewKey();
        renderConnectSettings();
      }
      loadKeys();
    });
    revoke.className = "danger";
    row.append(revoke);
    box.appendChild(row);
  }
}
$("cKeyForm").onsubmit = async e => {
  e.preventDefault();
  if (createKeyButton.disabled) return;
  const name = $("cKeyName").value.trim(); if (!name) return;
  createKeyButton.disabled = true;
  try {
    const user = $("cKeyUser").value;
    if (!user) throw new Error("Select an account for this key.");
    const scopes = Array.from($("cScopes").querySelectorAll("input:checked"), el => el.value);
    const body = { name, user, scopes };
    const inputs = $("cLimits").querySelectorAll("input[type=number]");
    for (const field of inputs) {
      if (field.value) (body.limits ??= {})[field.name] = field.valueAsNumber;
    }
    if ($("cExpires").value) {
      body.expires_at = Math.floor(new Date($("cExpires").value).getTime() / 1000);
      if (!(body.expires_at > Date.now() / 1000)) throw new Error("Choose an expiration in the future.");
    }
    const j = await api("/api/keys", { method: "POST", body: JSON.stringify(body) });
    newKey = j; $("cKeyName").value = "";
    for (const field of inputs) field.value = "";
    $("cExpires").value = ""; $("cLimits").open = false;
    const box = $("cNewKey"); box.innerHTML = "";
    const d = document.createElement("div"); d.className = "newkey";
    d.innerHTML = "<strong></strong><p>Copy it now: it is shown only once.</p>";
    d.querySelector("strong").textContent = `Key for ${j.name} (${j.username})`;
    const c = document.createElement("code"); c.textContent = j.key;
    const copy = btn("Copy key", el => copyText(j.key, el)); copy.className = "primary";
    d.append(c, copy);
    box.appendChild(d);
    d.scrollIntoView({ block: "center" });
    renderConnectSettings(); loadKeys();
  } catch (err) { createKeyButton.disabled = false; say(err.message); }
};
const CODE = {
  python: (b, k, m) => `# pip install openai
from openai import OpenAI

client = OpenAI(base_url="${b}/v1", api_key="${k}")
reply = client.chat.completions.create(
    model="${m}",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(reply.choices[0].message.content)`,
  javascript: (b, k, m) => `const r = await fetch("${b}/v1/chat/completions", {
  method: "POST",
  headers: { "Content-Type": "application/json", "Authorization": "Bearer ${k}" },
  body: JSON.stringify({ model: "${m}", messages: [{ role: "user", content: "Hello!" }] }),
});
console.log((await r.json()).choices[0].message.content);`,
  curl: (b, k, m) => `curl ${b}/v1/chat/completions \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer ${k}" \\
  -d '{"model": "${m}", "messages": [{"role": "user", "content": "Hello!"}]}'`,
  ollama: (b, k, m) => `# Apps that speak the Ollama API: set the Ollama URL to
#   ${b}
# (from another device the app must also send the header "Authorization: Bearer ${k}")
curl ${b}/api/chat -H "Authorization: Bearer ${k}" \\
  -d '{"model": "${m}", "messages": [{"role": "user", "content": "Hello!"}], "stream": false}'`,
  embeddings: (b, k) => `curl ${b}/v1/embeddings \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer ${k}" \\
  -d '{"input": ["first text", "second text"]}'`,
};
function renderCode() {
  const tabs = $("cTabs"); tabs.innerHTML = "";
  for (const t of Object.keys(CODE)) {
    const b = btn(t === "javascript" ? "JavaScript" : t[0].toUpperCase() + t.slice(1), () => { codeTab = t; renderCode(); });
    if (t === codeTab) b.className = "on";
    b.setAttribute("aria-pressed", String(t === codeTab));
    tabs.appendChild(b);
  }
  $("cCode").textContent = CODE[codeTab](baseUrl(), newKey?.key || "YOUR_API_KEY", conn ? conn.model : "local");
}
$("cCopyCode").onclick = e => copyText($("cCode").textContent, e.target);
$("connectBtn").onclick = () => fromSettings(openConnect);
$("connect").addEventListener("close", clearNewKey);
