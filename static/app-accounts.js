// Your account, signing out, and the admin's users panel.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
async function loadMe() {
  try { me = await api("/api/me"); } catch {}  // no answer, e.g. during a restart: still the same person
  return me;
}

function applyPermissions() {
  const admin = isAdmin(), l = lim();
  const hide = (el, h) => { if (el) el.hidden = h; };
  for (const id of ["modelsBtn", "modelsBtn2", "connectBtn", "kbBtn", "toolsBtn", "selfCheckBtn"]) hide($(id), !admin);
  hide($("braveKey").closest("label"), !admin);
  hide($("apiKey").closest("label"), !admin);
  hide($("phone"), !admin);
  hide($("checkUpdate"), !admin || me?.via === "key");
  hide($("releases"), !admin);
  if (!admin && me) {
    if (!l.docs) { docsOn = false; showDocs(); }
    hide($("docs"), !l.docs);
    hide($("attachBtn"), !l.uploads);
  }
}

function renderAccount() {
  const box = $("account"); box.innerHTML = "";
  if (!me) return;
  const who = document.createElement("div"); who.className = "who";
  const u = me.user, l = lim(), t = me.usage_today || { messages: 0, tokens: 0 };
  const strong = document.createElement("strong");
  strong.textContent = me.local && u.role === "admin" ? "On this PC you're the admin" : `Signed in as ${u.username}`;
  who.appendChild(strong);
  if (u.role !== "admin") {
    const use = document.createElement("div"); use.className = "use";
    use.textContent = "Today: " + [l.messages_per_day ? `${t.messages}/${l.messages_per_day} messages` : `${t.messages} messages`,
      l.tokens_per_day ? `${fmtK(t.tokens)}/${fmtK(l.tokens_per_day)} tokens` : `${fmtK(t.tokens)} tokens`].join(" · ");
    who.appendChild(use);
  }
  box.appendChild(who);
  if (u.role === "admin") box.appendChild(btn("Users…", () => { $("settings").classList.remove("open"); openUsers(); }));
  if (me.via !== "key") box.appendChild(btn("Change password", changePassword));
  if (me.via !== "key" && u.has_password) box.appendChild(btn(`Second sign-in step${u.second_step ? ": on" : ""}`, openStep));
  if (me.via === "session") box.appendChild(btn("Sign out", async () => {
    await fetch("/logout", { method: "POST" }); location.href = "/login"; }));
}

async function changePassword() {
  const needCurrent = !me.local && me.user.has_password;
  const cur = needCurrent ? prompt("Your current password:") : "";
  if (needCurrent && cur === null) return;
  const pw = prompt("New password (at least 12 characters):");
  if (!pw) return;
  if (prompt("Type the new password again:") !== pw) { alert("The passwords don't match."); return; }
  try { await api("/api/me/password", { method: "POST", body: JSON.stringify({ current: cur, new: pw }) }); alert("Password changed."); }
  catch (e) { alert(e.message); }
}

// ---- the second sign-in step: a code from an authenticator app
function openStep() {
  $("settings").classList.remove("open"); $("stepPanel").classList.add("open");
  if (me.user.second_step) stepOff(); else stepOn();
}
function stepForm(html, send) {
  const box = $("stepBody"); box.innerHTML = "";
  const f = document.createElement("form"); f.className = "uform stepform"; f.innerHTML = html;
  const pw = f.querySelector("[name=current]");
  if (me.local) pw.closest("label").remove(); else pw.required = true;    // this PC needs no password
  const err = Object.assign(document.createElement("div"), { className: "wide err" });
  err.setAttribute("role", "alert"); f.appendChild(err);
  f.onsubmit = async e => {
    e.preventDefault(); err.textContent = "";
    const go = f.querySelector("[type=submit]"); go.disabled = true;
    try { await send(Object.fromEntries(new FormData(f))); } catch (x) { err.textContent = x.message; }
    go.disabled = false;
  };
  box.appendChild(f); f.querySelector("input")?.focus();
  return f;
}
async function stepOn() {
  let offer;
  try { offer = await api("/api/me/second-step/new", { method: "POST" }); } catch (e) { $("stepBody").textContent = e.message; return; }
  const f = stepForm(`
    <div class="wide hint">After your password, signing in then also asks for a code from your phone. Someone who learns
      your password still can't get in.</div>
    <div class="wide">1. Scan this with an authenticator app, such as Google Authenticator or Microsoft Authenticator.</div>
    <div class="wide qr"></div>
    <div class="wide hint">Can't scan it? Type this key into the app: <code class="key"></code></div>
    <label class="wide">2. The 6-digit code the app shows now <input name="code" required autocomplete="one-time-code" inputmode="numeric" maxlength="7"></label>
    <label class="wide">3. Your password <input name="current" type="password" autocomplete="current-password"></label>
    <div class="wide row"><button type="submit" class="primary">Turn on</button></div>`, async body => {
    const done = await api("/api/me/second-step", { method: "POST", body: JSON.stringify({ ...body, secret: offer.secret }) });
    me.user.second_step = true; renderAccount(); recoveryCodes(done.recovery);
  });
  f.querySelector(".key").textContent = offer.secret.replace(/(.{4})(?=.)/g, "$1 ");
  if (window.qrcode) {
    const qr = qrcode(0, "M"); qr.addData(offer.link); qr.make();
    f.querySelector(".qr").innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2 });
  }
}
function recoveryCodes(codes) {
  const box = $("stepBody");
  box.innerHTML = `<p><strong>It's on.</strong> Your other devices must sign in again.</p>
    <p>Save these recovery codes somewhere other than your phone. Each works once in place of a code, if you lose the phone.
      They aren't shown again.</p><pre class="codes"></pre>`;
  box.querySelector("pre").textContent = codes.join("\n");
  const row = Object.assign(document.createElement("div"), { className: "row-actions" });
  row.append(btn("Copy", el => copyText(codes.join("\n"), el)), btn("I saved them", () => $("stepPanel").classList.remove("open")));
  box.appendChild(row);
}
function stepOff() {
  stepForm(`
    <div class="wide">It's on: signing in asks for a code from your authenticator app.</div>
    <label class="wide">Your password, to turn it off <input name="current" type="password" autocomplete="current-password"></label>
    <div class="wide row"><button type="submit">Turn off</button></div>`, async body => {
    await api("/api/me/second-step", { method: "DELETE", body: JSON.stringify(body) });
    me.user.second_step = false; renderAccount(); $("stepPanel").classList.remove("open");
  });
}
$("stepClose").onclick = () => $("stepPanel").classList.remove("open");

// ---- users panel (admin)
let usersData = null;
async function openUsers() {
  $("usersPanel").classList.add("open"); $("userForm").innerHTML = ""; $("adminLog").hidden = true;
  await renderUsers();
}
async function renderUsers() {
  const box = $("usersList"); box.innerHTML = "";
  try { usersData = await api("/app/v1/users"); } catch (e) { box.textContent = e.message; return; }
  for (const u of usersData.users) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = u.username;
    const b = document.createElement("span"); b.className = "badge" + (u.role === "admin" ? " active" : "");
    b.textContent = u.role; row.append(n, b);
    if (u.second_step) { const d = document.createElement("span"); d.className = "badge"; d.textContent = "second step"; row.appendChild(d); }
    if (u.disabled) { const d = document.createElement("span"); d.className = "badge toobig"; d.textContent = "disabled"; row.appendChild(d); }
    const sz = document.createElement("span"); sz.className = "sz"; const l = u.limits || {}, t = u.usage_today;
    sz.textContent = u.role === "admin" ? `${t.messages} messages today · no limits · ${u.chats} chats`
      : `today ${t.messages}${l.messages_per_day ? "/" + l.messages_per_day : ""} msgs · ` +
        `${fmtK(t.tokens)}${l.tokens_per_day ? "/" + fmtK(l.tokens_per_day) : ""} tokens · ${u.chats} chats`;
    row.appendChild(sz);
    row.appendChild(btn("Edit", () => userForm(u)));
    if (u.id !== me.user.id) row.appendChild(btn("Delete", async () => {
      if (!confirm(`Delete ${u.username} and all of their chats? This can't be undone.`)) return;
      try { await api("/app/v1/users/" + u.id, { method: "DELETE" }); } catch (e) { alert(e.message); }
      renderUsers(); }));
    box.appendChild(row);
  }
}
function userForm(u) {
  const box = $("userForm"); box.innerHTML = "";
  const isNew = !u, l = (u && u.limits && Object.keys(u.limits).length ? u.limits : usersData.default_limits);
  const f = document.createElement("form"); f.className = "uform";
  f.innerHTML = `
    <label>Username <input name="username" required maxlength="32"></label>
    <label>${isNew ? "Password" : "New password (leave empty to keep)"} <input name="password" type="password" ${isNew ? "required" : ""} minlength="12" autocomplete="new-password"></label>
    <label>Role <select name="role"><option value="member">Member</option><option value="admin">Admin (no limits, manages everything)</option></select></label>
    <label class="dis"><span>Account</span><span class="checks"><label><input name="disabled" type="checkbox"> Disabled (can't sign in)</label></span></label>
    <label class="stp"><span>Second sign-in step</span><span class="checks"><label><input name="second_step" type="checkbox"> Turn it off (they lost their phone)</label></span></label>
    <label class="lim">Messages per day (empty = no limit) <input name="messages_per_day" type="number" min="1"></label>
    <label class="lim">Tokens per day (empty = no limit) <input name="tokens_per_day" type="number" min="1" step="any"></label>
    <label class="lim">Saved chats in MB (empty = no limit) <input name="chats_mb" type="number" min="1"></label>
    <div class="wide lim checks">
      <label><input name="web" type="checkbox"> Web search</label>
      <label><input name="docs" type="checkbox"> Docs (knowledge base)</label>
      <label><input name="uploads" type="checkbox"> Upload files and images</label>
      <label><input name="thinking" type="checkbox"> Thinking</label>
    </div>
    <div class="wide lim colls"></div>
    <div class="wide lim tls"></div>
    <div class="wide row"><button type="button" class="cancel">Cancel</button><button type="submit" class="primary">${isNew ? "Create" : "Save"}</button></div>`;
  const el = n => f.querySelector(`[name="${n}"]`);
  el("username").value = u ? u.username : "";
  el("role").value = u ? u.role : "member";
  el("disabled").checked = !!(u && u.disabled);
  f.querySelector(".dis").hidden = isNew;
  f.querySelector(".stp").hidden = !u?.second_step || u.id === me.user.id;
  el("messages_per_day").value = l.messages_per_day ?? "";
  el("tokens_per_day").value = l.tokens_per_day ?? "";
  el("chats_mb").value = l.chats_mb ?? "";
  for (const k of ["web", "docs", "uploads", "thinking"]) el(k).checked = !!l[k];
  const colls = f.querySelector(".colls");
  if (usersData.collections.length) {
    colls.innerHTML = '<div class="hint" style="margin:0 0 4px">Collections this person may search:</div><div class="checks"></div>';
    for (const c of usersData.collections) {
      const lab = document.createElement("label"), x = document.createElement("input");
      x.type = "checkbox"; x.value = c; x.checked = !l.collections || l.collections.includes(c);
      lab.append(x, document.createTextNode(c)); colls.querySelector(".checks").appendChild(lab);
    }
  }
  const tls = f.querySelector(".tls");
  if ((usersData.tools || []).length) {
    tls.innerHTML = '<div class="hint" style="margin:0 0 4px">Tools this person may use (when switched on):</div><div class="checks"></div>';
    for (const name of usersData.tools) {
      const lab = document.createElement("label"), x = document.createElement("input");
      const modes = usersData.office_modes?.[name];
      const grant = name === "web_research" && modes ? "web_research:*" : name;
      const scoped = Object.entries(modes || {}).filter(([, op]) => l.tools?.includes(op));
      x.type = "checkbox"; x.value = grant; x.checked = !l.tools || l.tools.includes(grant);
      const caption = document.createTextNode(name);
      if (!x.checked && scoped.length) {
        // Preserve the exact legacy subset until the admin explicitly toggles this family.
        x.indeterminate = true;
        x.dataset.grants = JSON.stringify(scoped.map(([, op]) => op));
        caption.data += " (" + scoped.map(([mode]) => mode).join(", ") + ")";
        x.onchange = () => { caption.data = name; };
      }
      lab.append(x, caption); tls.querySelector(".checks").appendChild(lab);
    }
  }
  const showLimits = () => f.querySelectorAll(".lim").forEach(x => x.hidden = el("role").value === "admin");
  el("role").onchange = showLimits; showLimits();
  f.querySelector(".cancel").onclick = () => { box.innerHTML = ""; };
  f.onsubmit = async e => {
    e.preventDefault();
    const picked = [...colls.querySelectorAll("input")].filter(x => x.checked).map(x => x.value);
    const toolInputs = [...tls.querySelectorAll("input")];
    const pickedTools = toolInputs.flatMap(x => x.indeterminate ? JSON.parse(x.dataset.grants) : x.checked ? [x.value] : []);
    const body = { username: el("username").value.trim(), role: el("role").value,
      limits: { messages_per_day: el("messages_per_day").value ? +el("messages_per_day").value : null,
                tokens_per_day: el("tokens_per_day").value ? +el("tokens_per_day").value : null,
                chats_mb: el("chats_mb").value ? +el("chats_mb").value : null,
                web: el("web").checked, docs: el("docs").checked, uploads: el("uploads").checked, thinking: el("thinking").checked,
                collections: picked.length === usersData.collections.length ? null : picked,
                tools: toolInputs.every(x => x.checked) ? null : pickedTools } };
    if (el("password").value) body.password = el("password").value;
    if (!isNew) body.disabled = el("disabled").checked;
    if (el("second_step").checked) body.second_step = false;
    try {
      if (isNew) await api("/app/v1/users", { method: "POST", body: JSON.stringify(body) });
      else await api("/app/v1/users/" + u.id, { method: "PATCH", body: JSON.stringify(body) });
      box.innerHTML = ""; renderUsers();
    } catch (err) { alert(err.message); }
  };
  box.appendChild(f);
  el("username").focus();
}
// ---- what admins changed
async function showLog(before) {
  const box = $("adminLog");
  let entries;
  try { entries = (await api("/api/users/log" + (before ? "?before=" + before : ""))).entries; }
  catch (e) { alert(e.message); return; }
  if (!before) {
    box.innerHTML = '<div class="hint">Changes by admins, and password changes by everyone. Kept for a year.</div>';
    box.hidden = false;
  }
  box.querySelector("button")?.remove();
  for (const e of entries) {
    const row = document.createElement("div"); row.className = "logline";
    const when = Object.assign(document.createElement("span"), { className: "sz", textContent: new Date(e.t * 1000).toLocaleString() });
    const what = Object.assign(document.createElement("span"), { className: "n", textContent: e.about ? `${e.action}: ${e.about}` : e.action });
    const who = Object.assign(document.createElement("span"), { className: "sz", textContent: e.username || e.ip, title: e.ip });
    row.append(when, what, who); box.appendChild(row);
  }
  if (entries.length === 100) box.appendChild(btn("Show older", () => showLog(entries.at(-1).n)));
  else if (!before && !entries.length) box.append("Nothing yet.");
}
$("logOpen").onclick = () => { if ($("adminLog").hidden) showLog(); else $("adminLog").hidden = true; };
$("userAdd").onclick = () => userForm(null);
$("usersClose").onclick = () => $("usersPanel").classList.remove("open");
$("usersPanel").onclick = e => { if (e.target.id === "usersPanel") $("usersPanel").classList.remove("open"); };
