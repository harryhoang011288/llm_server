// Your account, signing out, and the users panel, for an admin and for members whose role manages others.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
async function loadMe() {
  try { me = await api("/api/me"); } catch {}  // no answer, e.g. during a restart: still the same person
  return me;
}

function applyPermissions() {
  const admin = isAdmin(), l = lim();
  const hide = (el, h) => { if (el) el.hidden = h; };
  hide($("modelsBtn"), !admin);
  for (const row of $("settings").querySelectorAll("[data-admin]"))
    if (row.dataset.pane !== "phone" || !admin) hide(row, !admin);      // loadPhone() shows that one
  hide($("kbBtn"), !canManage("documents"));
  hide($("usersBtn"), !canManage("members"));
  hide($("checkUpdate"), !admin || me?.via === "key");
  hide($("releases"), !admin);
  if (!admin && me) {
    if (!l.docs) { docsOn = false; showDocs(); }
    hide($("docs"), !l.docs);
    hide($("attachBtn"), !l.uploads);
  }
  const name = me?.user.username || "";
  hide($("accountBtn"), !me);
  for (const box of [$("accountBtn"), $("settings").querySelector(".me")]) {
    box.querySelector(".who").textContent = name || "Account";
    box.querySelector(".avatar").textContent = name.slice(0, 1).toUpperCase();
  }
  $("settings").querySelector(".me .role").textContent = !me ? "" : !admin ? me.user.role_name || "Member" : me.local ? "Admin on this PC" : "Admin";
}
$("accountBtn").onclick = () => openSettings("account");

function renderAccount() {
  const box = $("account"); box.innerHTML = "";
  if (!me) return;
  const u = me.user, l = lim(), t = me.usage_today || { messages: 0, tokens: 0 };
  const hero = document.createElement("div"); hero.className = "hero";
  hero.append(Object.assign(document.createElement("span"), { className: "avatar", textContent: u.username.slice(0, 1).toUpperCase() }),
    Object.assign(document.createElement("strong"), { textContent: me.local && u.role === "admin" ? "On this PC you're the admin" : `Signed in as ${u.username}` }));
  if (u.role !== "admin") {
    const use = document.createElement("div"); use.className = "use";
    use.textContent = "Today: " + [l.messages_per_day ? `${t.messages}/${l.messages_per_day} messages` : `${t.messages} messages`,
      l.tokens_per_day ? `${fmtK(t.tokens)}/${fmtK(l.tokens_per_day)} tokens` : `${fmtK(t.tokens)} tokens`].join(" · ");
    hero.appendChild(use);
  }
  const rows = Object.assign(document.createElement("section"), { className: "cells" }), out = rows.cloneNode();
  const row = (label, kind, run, value) => {
    const b = btn(label, run); b.className = "row " + kind;
    if (value) b.append(Object.assign(document.createElement("span"), { className: "value", textContent: value }));
    return b;
  };
  if (me.via !== "key") rows.append(row("Change password", "nav", () => fromSettings(openPassword)));
  if (me.via !== "key" && u.has_password) rows.append(row("Second sign-in step", "nav", () => fromSettings(openStep), u.second_step ? "On" : "Off"));
  if (me.via === "session") out.append(row("Sign out", "action danger", async () => {
    await fetch("/logout", { method: "POST" }); location.href = "/login"; }));
  box.append(hero, rows, out);
}

function openPassword() {
  $("passwordForm").reset();
  $("passwordError").textContent = "";
  const ask = !me.local && me.user.has_password;
  $("oldPassword").hidden = !ask;
  $("passwordForm").elements.current.required = ask;
  openSheet("passwordPanel");
}
$("passwordForm").onsubmit = async e => {
  e.preventDefault();
  const form = $("passwordForm"), error = $("passwordError"), go = form.querySelector("[type=submit]");
  const { current: old, new: pw, again } = Object.fromEntries(new FormData(form));
  error.textContent = pw === again ? "" : "The new passwords don't match.";
  if (error.textContent) return;
  go.disabled = true;
  try {
    await api("/api/me/password", { method: "POST", body: JSON.stringify({ current: old, new: pw }) });
    closeSheet("passwordPanel");
    say("Your other devices must sign in again.", "Password changed");
  } catch (x) { error.textContent = x.message; }
  go.disabled = false;
};
$("passwordPanel").addEventListener("close", () => $("passwordForm").reset());

// ---- the second sign-in step: a code from an authenticator app
function openStep() {
  $("stepBody").innerHTML = ""; openSheet("stepPanel");
  if (me.user.second_step) stepOff(); else stepOn();
}
function stepForm(html, send) {
  const box = $("stepBody"); box.innerHTML = "";
  const f = document.createElement("form"); f.className = "stepform"; f.innerHTML = html;
  const pw = f.querySelector("[name=current]");
  if (me.local) pw.closest("label").remove(); else pw.required = true;    // this PC needs no password
  const err = Object.assign(document.createElement("div"), { className: "err" });
  err.setAttribute("role", "alert"); f.querySelector("[type=submit]").before(err);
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
    <p class="note">After your password, signing in then also asks for a code from your phone. Someone who learns
      your password still can't get in.</p>
    <h3>1. Scan this with an authenticator app</h3>
    <div class="cells link"><div class="qr"></div>
      <p class="note">Google Authenticator or Microsoft Authenticator, for example. Can't scan it? Type this key into the app: <code class="key"></code></p></div>
    <h3>2. Enter the 6-digit code it shows now</h3>
    <section class="cells"><input name="code" aria-label="6-digit code" required autocomplete="one-time-code" inputmode="numeric" maxlength="7" placeholder="6-digit code"></section>
    <label><h3>3. Your password</h3><section class="cells"><input name="current" type="password" autocomplete="current-password" placeholder="Password"></section></label>
    <button type="submit" class="primary wide">Turn on</button>`, async body => {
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
  box.innerHTML = `<div class="hero"><strong>It's on</strong><div class="use">Your other devices must sign in again.</div></div>
    <h3>Recovery codes</h3><pre class="cells codes"></pre>
    <p class="note">Save these recovery codes somewhere other than your phone. Each works once in place of a code, if you lose the phone.
      They aren't shown again.</p>`;
  box.querySelector("pre").textContent = codes.join("\n");
  const row = Object.assign(document.createElement("div"), { className: "row-actions" });
  const saved = btn("I saved them", () => closeSheet("stepPanel")); saved.className = "primary";
  row.append(btn("Copy", el => copyText(codes.join("\n"), el)), saved);
  box.appendChild(row);
}
function stepOff() {
  stepForm(`
    <p class="note">It's on: signing in asks for a code from your authenticator app.</p>
    <label><h3>Your password, to turn it off</h3><section class="cells"><input name="current" type="password" autocomplete="current-password" placeholder="Password"></section></label>
    <button type="submit" class="wide danger">Turn off</button>`, async body => {
    await api("/api/me/second-step", { method: "DELETE", body: JSON.stringify(body) });
    me.user.second_step = false; renderAccount(); closeSheet("stepPanel");
  });
}

// ---- users panel: a member who manages others gets only their accounts, and none of the admin's rows
let usersData = null;
async function openUsers() {
  for (const row of $("usersPanel").querySelectorAll("[data-admin]")) row.hidden = !isAdmin();
  $("usersNote").textContent = isAdmin()
    ? "Each person signs in with their own username and password and sees only their own chats. Limits reset at midnight. On this PC you are always the admin."
    : "These are the people with a role that you manage. An admin looks after everyone else, and deletes accounts.";
  openSheet("usersPanel");
  await renderUsers();
}
// Users and Roles share the same snapshot. Only the latest request may replace it.
let usersRequest = 0;
async function loadUserList(box, add, retry) {
  const request = ++usersRequest;
  add.hidden = true;
  listStatus(box, "Loading…");
  try {
    const data = await api("/app/v1/users");
    if (request !== usersRequest) return false;
    usersData = data;
    box.replaceChildren();
    add.hidden = false;
    return true;
  } catch (e) {
    if (request !== usersRequest) return false;
    listStatus(box, e.message, retry);
    return false;
  }
}
async function renderUsers() {
  const box = $("usersList");
  if (!await loadUserList(box, $("userAdd"), renderUsers)) return;
  for (const u of usersData.users) {
    const l = u.limits || {}, t = u.usage_today;
    box.appendChild(listRow({ name: u.username, open: () => userForm(u),
      detail: u.role === "admin" ? `${t.messages} messages today · no limits · ${u.chats} chats`
        : `today ${t.messages}${l.messages_per_day ? "/" + l.messages_per_day : ""} msgs · ` +
          `${fmtK(t.tokens)}${l.tokens_per_day ? "/" + fmtK(l.tokens_per_day) : ""} tokens · ${u.chats} chats`,
      badges: [u.role === "admin" && ["admin", "active"], u.role_name, u.second_step && "second step", u.disabled && ["disabled", "toobig"]] }));
  }
}
async function deleteUser(u) {
  if (!await ask({ title: `Delete ${u.username} and all of their chats?`, message: "This can't be undone.", action: "Delete", danger: true })) return;
  await api("/app/v1/users/" + u.id, { method: "DELETE" });
  showView("usersPanel", "list"); renderUsers();
}
function userForm(u) {
  const box = $("userForm"); box.innerHTML = "";
  if (!isAdmin()) return managedForm(u);
  const isNew = !u, l = (u && u.limits && Object.keys(u.limits).length ? u.limits : usersData.default_limits);
  const f = document.createElement("form"), limits = limitFields(l, "this person");
  f.innerHTML = `
    <section class="cells">
      ${fieldRow("Username", "username", 'required maxlength="32" autocapitalize="none" autocomplete="off"')}
      ${fieldRow(isNew ? "Password" : "New password", "password", `type="password" ${isNew ? "required" : ""} minlength="12" autocomplete="new-password" placeholder="${isNew ? "At least 12 characters" : "Leave empty to keep"}"`)}
      <label class="row"><span>Role</span><select name="role"><option value="member">Member with own limits</option><option value="admin">Admin (no limits, manages everything)</option></select></label>
    </section>
    <p class="note"></p>
    <section class="cells">
      ${switchRow("Disabled <small>Can't sign in.</small>", "disabled", "dis")}
      ${switchRow("Turn off the second sign-in step <small>They lost their phone.</small>", "second_step", "stp")}
    </section>
    <button type="submit" class="primary wide">${isNew ? "Create" : "Save"}</button>`;
  f.querySelector("[type=submit]").before(limits.box);
  if (!isNew && u.id !== me.user.id) {
    const gone = btn("Delete user", () => deleteUser(u)); gone.className = "row action danger";
    const last = Object.assign(document.createElement("section"), { className: "cells" });
    last.append(gone); f.append(last);
  }
  const el = n => f.querySelector(`[name="${n}"]`);
  const named = () => usersData.roles.find(r => r.id === el("role").value);
  for (const r of usersData.roles) el("role").add(new Option(r.name, r.id), el("role").options.length - 1);   // Admin stays last
  el("username").value = u ? u.username : "";
  el("role").value = u ? u.role_id || u.role : "member";
  el("disabled").checked = !!(u && u.disabled);
  f.querySelector(".dis").hidden = isNew;
  f.querySelector(".stp").hidden = !u?.second_step || u.id === me.user.id;
  const showLimits = () => {
    const role = named(), note = f.querySelector(".note");
    limits.box.hidden = el("role").value !== "member";
    for (const input of limits.box.querySelectorAll("input")) input.disabled = limits.box.hidden;
    // A member who manages others gave them this password, and could use it until they choose their own.
    const early = u?.must_change && u.role !== "admin" && (el("role").value === "admin" || role && (role.manages.members.length || role.manages.documents.length));
    note.hidden = !role && !early;
    note.textContent = [role && `The role ${role.name} says what this person may do. Change it under Roles, for everyone who has it.`,
      early && `${u.username} hasn't chosen a password of their own yet. Set a new one here too, so that nobody else knows it.`].filter(Boolean).join(" ");
  };
  el("role").onchange = showLimits; showLimits();
  f.onsubmit = async e => {
    e.preventDefault();
    const role = named(), body = { username: el("username").value.trim(), role: role ? "member" : el("role").value, role_id: role ? role.id : null };
    if (!limits.box.hidden) body.limits = limits.read();
    if (el("password").value) body.password = el("password").value;
    if (!isNew) body.disabled = el("disabled").checked;
    if (el("second_step").checked) body.second_step = false;
    try {
      if (isNew) await api("/app/v1/users", { method: "POST", body: JSON.stringify(body) });
      else await api("/app/v1/users/" + u.id, { method: "PATCH", body: JSON.stringify(body) });
      showView("usersPanel", "list"); renderUsers();
    } catch (err) { say(err.message); }
  };
  box.appendChild(f);
  showView("usersPanel", "form", isNew ? "Add member" : u.username);
  if (isNew) el("username").focus();
}
// The same for a member who manages others: their role gives them these fields, and the server refuses any other.
function managedForm(u) {
  const box = $("userForm"), f = document.createElement("form"), isNew = !u;
  f.innerHTML = `
    <section class="cells">
      ${fieldRow("Username", "username", 'required maxlength="32" autocapitalize="none" autocomplete="off"')}
      ${fieldRow(isNew ? "Password" : "New password", "password", `type="password" ${isNew ? "required" : ""} minlength="12" autocomplete="new-password" placeholder="${isNew ? "At least 12 characters" : "Leave empty to keep"}"`)}
      <label class="row"><span>Role</span><select name="role"></select></label>
    </section>
    <p class="note">They choose a password of their own when they first sign in with the one you give them.</p>
    <section class="cells">
      ${switchRow("Disabled <small>Can't sign in.</small>", "disabled", "dis")}
      ${switchRow("Turn off the second sign-in step <small>They lost their phone.</small>", "second_step", "stp")}
    </section>
    <button type="submit" class="primary wide">${isNew ? "Create" : "Save"}</button>`;
  const el = n => f.querySelector(`[name="${n}"]`);
  for (const r of usersData.roles) el("role").add(new Option(r.name, r.id));
  if (u) { el("username").value = u.username; el("role").value = u.role_id; el("disabled").checked = u.disabled; }
  f.querySelector(".dis").hidden = isNew;
  f.querySelector(".stp").hidden = !u?.second_step;
  f.onsubmit = async e => {
    e.preventDefault();
    const body = { username: el("username").value.trim(), role_id: el("role").value };
    if (el("password").value) body.password = el("password").value;
    if (!isNew) body.disabled = el("disabled").checked;
    if (el("second_step").checked) body.second_step = false;
    try {
      await api("/app/v1/users" + (isNew ? "" : "/" + u.id), { method: isNew ? "POST" : "PATCH", body: JSON.stringify(body) });
      showView("usersPanel", "list"); renderUsers();
    } catch (err) { say(err.message); }
  };
  box.appendChild(f);
  showView("usersPanel", "form", isNew ? "Add member" : u.username);
  if (isNew) el("username").focus();
}
// ---- what admins changed, and members who manage something
async function showLog(before) {
  const box = $("adminLog");
  let entries;
  try { entries = (await api("/api/users/log" + (before ? "?before=" + before : ""))).entries; }
  catch (e) { say(e.message); return; }
  if (!before) {
    box.innerHTML = '<div class="cells"></div><p class="note">Changes by admins and by members who manage something, and password changes by everyone. Kept for a year.</p>';
    showView("usersPanel", "log");
  }
  const list = box.querySelector(".cells");
  box.querySelector("button")?.remove();
  for (const e of entries) {
    const row = document.createElement("div"); row.className = "logline";
    const when = Object.assign(document.createElement("span"), { className: "sz", textContent: new Date(e.t * 1000).toLocaleString() });
    const what = Object.assign(document.createElement("span"), { className: "n", textContent: e.about ? `${e.action}: ${e.about}` : e.action });
    const who = Object.assign(document.createElement("span"), { className: "sz", textContent: e.username || e.ip, title: e.ip });
    row.append(what, when, who); list.appendChild(row);
  }
  if (entries.length === 100) box.appendChild(btn("Show older", () => showLog(entries.at(-1).n)));
  else if (!before && !entries.length) list.append(Object.assign(document.createElement("div"), { className: "row hint", textContent: "Nothing yet." }));
}
$("logOpen").onclick = () => showLog();
$("userAdd").onclick = () => userForm(null);
$("usersBtn").onclick = () => fromSettings(openUsers);
