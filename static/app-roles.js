// What a member may do: the fields for it, shared by a member's form and a role's, and the admin's named roles.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// One row of a form, with an input or a switch.
const fieldRow = (label, name, rest, kind = "") => `<label class="row ${kind}"><span>${label}</span><input name="${name}" ${rest}></label>`;
const switchRow = (label, name, kind = "") => fieldRow(label, name, 'type="checkbox" class="switch"', kind);

// The fields for the limits l. whose: "this person" or "this role". read() gives what they hold now.
function limitFields(l, whose) {
  const box = document.createElement("div"), numbers = ["messages_per_day", "tokens_per_day", "chats_mb"];
  const switches = ["web", "docs", "uploads", "thinking", "database"];
  box.innerHTML = `
    <h3>Limits</h3>
    <section class="cells">
      ${fieldRow("Messages per day", "messages_per_day", 'type="number" min="1" placeholder="No limit"')}
      ${fieldRow("Tokens per day", "tokens_per_day", 'type="number" min="1" step="any" placeholder="No limit"')}
      ${fieldRow("Saved chats in MB", "chats_mb", 'type="number" min="1" placeholder="No limit"')}
    </section>
    <h3>May use</h3>
    <section class="cells">
      ${switchRow("Web search", "web")}${switchRow("Docs (knowledge base)", "docs")}${switchRow("Upload files and images", "uploads")}${switchRow("Thinking", "thinking")}
      ${switchRow("SQL Server tables <small>All that are picked in Settings.</small>", "database", "sql")}
    </section>
    <div class="colls"></div>
    <div class="tls"></div>`;
  const el = n => box.querySelector(`[name="${n}"]`);
  for (const k of numbers) el(k).value = l[k] ?? "";
  for (const k of switches) el(k).checked = !!l[k];
  box.querySelector(".sql").hidden = !usersData.database;
  const colls = box.querySelector(".colls");
  if (usersData.collections.length) {
    colls.innerHTML = `<h3>Collections ${whose} may search</h3><div class="cells checks"></div>`;
    for (const c of usersData.collections) {
      const lab = document.createElement("label"), x = document.createElement("input");
      x.type = "checkbox"; x.value = c; x.checked = l.collections ? l.collections.includes(c) : usersData.shared_collections.includes(c);
      lab.append(x, Object.assign(document.createElement("span"), { textContent: c })); colls.querySelector(".checks").appendChild(lab);
    }
  }
  const tls = box.querySelector(".tls");
  if ((usersData.tools || []).length) {
    tls.innerHTML = `<details class="more"><summary>Tools ${whose} may use</summary><div class="cells checks"></div></details>`;
    for (const name of usersData.tools) {
      const lab = document.createElement("label"), x = document.createElement("input");
      const modes = usersData.office_modes?.[name];
      const grant = name === "web_research" && modes ? "web_research:*" : name;
      const scoped = Object.entries(modes || {}).filter(([, op]) => l.tools?.includes(op));
      x.type = "checkbox"; x.value = grant; x.checked = !l.tools || l.tools.includes(grant);
      const caption = Object.assign(document.createElement("span"), { textContent: name });
      if (!x.checked && scoped.length) {
        // Preserve the exact legacy subset until the admin explicitly toggles this family.
        x.indeterminate = true;
        x.dataset.grants = JSON.stringify(scoped.map(([, op]) => op));
        caption.textContent += " (" + scoped.map(([mode]) => mode).join(", ") + ")";
        x.onchange = () => { caption.textContent = name; };
      }
      lab.append(x, caption); tls.querySelector(".checks").appendChild(lab);
    }
  }
  const read = () => {
    const picked = [...colls.querySelectorAll("input")].filter(x => x.checked).map(x => x.value);
    const toolInputs = [...tls.querySelectorAll("input")];
    const pickedTools = toolInputs.flatMap(x => x.indeterminate ? JSON.parse(x.dataset.grants) : x.checked ? [x.value] : []);
    return { ...Object.fromEntries(numbers.map(k => [k, el(k).value ? +el(k).value : null])),
      ...Object.fromEntries(switches.map(k => [k, el(k).checked])),
      // As shared now means: also the ones that are shared later.
      collections: String(picked) === String(usersData.shared_collections) ? null : picked,
      tools: toolInputs.every(x => x.checked) ? null : pickedTools };
  };
  return { box, read };
}

// What a role manages for the admin: documents, and the members of other roles. Returns { box, read } like limitFields.
function manageFields(r) {
  const box = document.createElement("div"), m = r?.manages || { documents: [], members: [] };
  // One that manages members itself is given out by admins only.
  const others = usersData.roles.filter(x => x.id !== r?.id && !x.manages.members.length);
  const checks = (picked, options) => {
    const cells = Object.assign(document.createElement("div"), { className: "cells checks" });
    for (const [value, name] of options) {
      const lab = document.createElement("label"), x = document.createElement("input");
      x.type = "checkbox"; x.value = value; x.checked = picked.includes(value);
      lab.append(x, Object.assign(document.createElement("span"), { textContent: name })); cells.append(lab);
    }
    return cells;
  };
  const part = (title, note, key, options) => {
    const more = Object.assign(document.createElement("details"), { className: "more", open: m[key].length > 0 });
    more.dataset.manages = key;
    more.append(Object.assign(document.createElement("summary"), { textContent: title }), checks(m[key], options),
      Object.assign(document.createElement("p"), { className: "note", textContent: note }));
    more.hidden = !options.length;
    box.append(more);
  };
  part("Collections this role manages", "They add, delete and re-index documents there. New collections, and who may search them, stay with admins.",
    "documents", usersData.collections.map(c => [c, c]));
  part("Members this role manages", "They add people to the roles you pick here, move them between these roles, give them new passwords and disable them. "
    + "With a new password they could also sign in as one of them. Everyone else is out of their reach.", "members", others.map(x => [x.id, x.name]));
  // A part that isn't shown is left out, and the server keeps what the role has there.
  const read = () => Object.fromEntries([...box.children].filter(p => !p.hidden).map(p => [p.dataset.manages, [...p.querySelectorAll("input")].filter(x => x.checked).map(x => x.value)]));
  return { box, read };
}

// ---- named roles (admin): a sheet that Users opens
const memberCount = n => n === 1 ? "1 member" : n + " members";
async function openRoles() {
  openSheet("rolesPanel");
  await renderRoles();
}
async function renderRoles() {
  const box = $("rolesList"); box.innerHTML = "";
  try { usersData = await api("/app/v1/users"); } catch (e) { box.textContent = e.message; return; }
  for (const r of usersData.roles) {
    const l = r.limits, off = [["web", "web search"], ["docs", "Docs"], ["uploads", "uploads"], ["thinking", "thinking"]].filter(([k]) => !l[k]);
    box.appendChild(listRow({ picture: "people", name: r.name, open: () => roleForm(r),
      detail: [memberCount(r.members), l.messages_per_day && `${l.messages_per_day} messages a day`,
        l.tokens_per_day && `${fmtK(l.tokens_per_day)} tokens a day`, ...off.map(([, name]) => "no " + name), l.database && usersData.database && "SQL Server tables",
        r.manages.documents.length && "manages documents", r.manages.members.length && "manages members"].filter(Boolean).join(" · ") }));
  }
  const starters = usersData.role_starters.filter(s => !usersData.roles.some(r => r.name.toLowerCase() === s.name.toLowerCase()));
  $("roleStarters").hidden = !starters.length;
  $("roleStarters").querySelector(".cells").replaceChildren(...starters.map(s => {
    const b = btn(s.name, () => roleForm(null, s)); b.className = "row nav";
    return b;
  }));
}
async function deleteRole(r) {
  if (!await ask({ title: `Delete the role ${r.name}?`, action: "Delete", danger: true,
    message: r.members ? `Its ${memberCount(r.members)} can still do what they can do now, with limits of their own.`
      + (r.manages.documents.length || r.manages.members.length ? " They no longer manage anything." : "") : "Nobody has it." })) return;
  await api("/app/v1/roles/" + r.id, { method: "DELETE" });
  showView("rolesPanel", "list"); renderRoles();
}
function roleForm(r, starter) {      // starter: a ready-made role to begin with
  const box = $("roleForm"), f = document.createElement("form"); box.innerHTML = "";
  f.innerHTML = `<section class="cells">${fieldRow("Name", "name", 'required maxlength="40" autocomplete="off" placeholder="Sales"')}</section>`;
  const name = f.querySelector("[name=name]"), limits = limitFields((r || starter)?.limits || usersData.default_limits, "this role");
  const manages = manageFields(r);
  const go = Object.assign(document.createElement("button"), { type: "submit", className: "primary wide", textContent: r ? "Save" : "Create" });
  name.value = (r || starter)?.name || "";
  f.append(limits.box, manages.box, go);
  if (r) {
    const last = Object.assign(document.createElement("section"), { className: "cells" }), gone = btn("Delete role", () => deleteRole(r));
    gone.className = "row action danger";
    last.append(gone); f.append(last);
  }
  f.onsubmit = async e => {
    e.preventDefault();
    const body = JSON.stringify({ name: name.value, limits: limits.read(), manages: manages.read() });
    try {
      await (r ? api("/app/v1/roles/" + r.id, { method: "PATCH", body }) : api("/app/v1/roles", { method: "POST", body }));
      showView("rolesPanel", "list"); renderRoles();
    } catch (err) { say(err.message); }
  };
  box.appendChild(f);
  showView("rolesPanel", "form", r ? r.name : "Add role");
  if (!r) name.focus();
}
$("roleAdd").onclick = () => roleForm(null);
$("rolesOpen").onclick = () => {
  const toSettings = $("usersPanel")._back;
  closeSheet("usersPanel");
  cameFrom = () => { cameFrom = toSettings; openUsers(); cameFrom = null; };
  openRoles();
  cameFrom = null;
};
