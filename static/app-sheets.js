// What opens above the page: sheets, menus, questions, and the chat list on a phone.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}
// A button that shows an icon alone. Its label stays in it as text (hidden by the .act and .round styles) for screen readers.
function iconBtn(name, label, fn, title) {
  const b = btn(label, fn, title || label);
  b.className = "act";
  b.setAttribute("aria-label", label);
  b.prepend(icon(name));
  return b;
}

// ---- sheets: <dialog class="sheet">. The browser closes them with Esc and with Back on Android.
const narrow = matchMedia("(max-width: 800px)");
let cameFrom = null;       // while a row in Settings opens another sheet: how Back returns there
function openSheet(id) {
  const sheet = $(id), first = sheet.querySelector("[data-view]");
  closeMenu();
  closeSidebar();
  sheet._back = cameFrom;
  if (first && id !== "settings") showView(id, first.dataset.view); else sheetHead(sheet);
  if (!sheet.open) sheet.showModal();
}
function closeSheet(id) { $(id).close(); }

// Esc and Back on Android leave a page inside a sheet before they close the sheet. A browser lets a dialog refuse
// to close only a few times, so the page gets a watcher of its own. Without one, "cancel" below does it.
let pageWatcher = null;
function watchPage(leave) {
  pageWatcher?.destroy();
  pageWatcher = null;
  if (leave) try { pageWatcher = new CloseWatcher(); pageWatcher.onclose = leave; } catch {}
}

// The pages inside a sheet are its [data-view] parts. The first one is where it opens.
function showView(id, name, title) {
  const sheet = $(id), first = sheet.querySelector("[data-view]").dataset.view;
  for (const view of sheet.querySelectorAll("[data-view]")) {
    view.hidden = view.dataset.view !== name;
    if (view.hidden) continue;
    $(sheet.dataset.heading || sheet.getAttribute("aria-labelledby")).textContent = title || view.dataset.title;
    view.closest(".body").scrollTop = 0;
  }
  sheet._view = name;
  sheetHead(sheet);
  if (id !== "settings") watchPage(name === first ? null : () => showView(id, first));
}
// Close comes first on a sheet of its own. Beside Back it moves to the other end.
function sheetHead(sheet) {
  if (sheet.id === "settings") return;                       // has both in its markup
  const head = sheet.querySelector(".head"), close = head.querySelector(".close");
  const first = sheet.querySelector("[data-view]")?.dataset.view;
  const back = first && sheet._view !== first ? () => showView(sheet.id, first)
    : sheet._back && (() => { const go = sheet._back; sheet.close(); go(); });
  let button = head.querySelector(".back"), end = head.querySelector(".end");
  if (!end) head.append(end = Object.assign(document.createElement("div"), { className: "end" }));
  if (!button) {
    button = iconBtn("back", "Back", () => button._go());
    button.className = "round back";
    head.prepend(button);
  }
  button.hidden = !back;
  button._go = back;
  if (back) end.append(close); else head.prepend(close);
}
for (const sheet of document.querySelectorAll("dialog.sheet")) {
  const close = sheet.querySelector(".close"), panel = sheet.querySelector(".panel");
  for (const button of sheet.querySelectorAll(".close")) button.onclick = () => sheet.close();
  sheet.addEventListener("click", e => { if (e.target === sheet) close.click(); });
  sheet.addEventListener("close", () => { if (!document.querySelector("dialog.sheet[open]")) watchPage(null); });
  sheet.addEventListener("cancel", e => {
    if (e.target !== sheet) return;                          // a file picker inside it was cancelled
    e.preventDefault();
    const back = [...sheet.querySelectorAll(".back")].find(b => b.offsetParent);
    (back || close).click();
  });
  // On a phone a sheet follows the finger down from its title and closes.
  let from = null, moved = 0;
  sheet.addEventListener("pointerdown", e => {
    if (e.pointerType !== "touch" || !narrow.matches || !e.target.closest(".head") || e.target.closest("button, select")) return;
    from = e.clientY; moved = 0;
    panel.style.transition = "none";
  });
  sheet.addEventListener("pointermove", e => {
    if (from === null) return;
    moved = Math.max(0, e.clientY - from);
    panel.style.translate = "0 " + moved + "px";
  });
  for (const end of ["pointerup", "pointercancel"]) sheet.addEventListener(end, () => {
    if (from === null) return;
    from = null;
    panel.style.transition = panel.style.translate = "";
    if (moved > 110) close.click();
  });
}

// A .cells list hides itself when it has no visible child elements.
function listStatus(box, message, retry) {
  const status = Object.assign(document.createElement("div"), { className: "hint", textContent: message });
  status.setAttribute("role", "status");
  box.replaceChildren(status);
  if (retry) {
    const again = btn("Retry", () => retry());
    again.className = "row action";
    box.append(again);
  }
}

// A row of a list in a sheet: a name with a line of detail and badges. The caller adds its buttons.
// badges: a text, or [text, class]. With `open` the whole row is a button. picture: an icon, for a list whose rows aren't.
function listRow({ picture, name, detail = "", kind = "", badges = [], open = null }) {
  const span = (className, textContent) => Object.assign(document.createElement("span"), { className, textContent });
  const row = document.createElement(open ? "button" : "div"), text = span("txt", ""), meta = span("meta", "");
  row.className = open ? "mrow nav" : "mrow";
  if (open) { row.type = "button"; row.onclick = open; }
  if (detail) meta.append(span("sz " + kind, detail));
  for (const badge of badges.filter(Boolean).map(b => [].concat(b))) meta.append(span("badge " + (badge[1] || ""), badge[0]));
  text.append(span("n", name), meta);
  row.append(...(picture ? [icon(picture)] : []), text);
  return row;
}
function moreBtn(label, items) {
  const b = iconBtn("more", label, () => openMenu(b, items));
  b.className = "round more-btn";
  b.setAttribute("aria-haspopup", "menu");
  return b;
}

// ---- questions, in place of the browser's alert, confirm and prompt
// Resolves to null when cancelled, else to true, the text of the field, or the chosen value.
function ask({ title, message, action = "OK", cancel = "Cancel", danger = false, field = null, choices = null }) {
  const dialog = document.createElement("dialog"), form = document.createElement("form");
  dialog.className = "alert";
  form.method = "dialog";
  const heading = Object.assign(document.createElement("h2"), { textContent: title || "" });
  const text = Object.assign(document.createElement("p"), { textContent: message || "" });
  heading.hidden = !title; text.hidden = !message;
  dialog.setAttribute("aria-label", title || message);
  form.append(heading, text);
  let input = null;
  if (field) {
    input = Object.assign(document.createElement("input"), { type: "text", value: field.value || "",
      placeholder: field.placeholder || "", maxLength: field.max || 200, required: true });
    input.setAttribute("aria-label", title);
    form.append(input);
  }
  const buttons = document.createElement("div");
  buttons.className = choices ? "buttons stack" : "buttons";
  const add = (label, kind, value) => {
    const b = Object.assign(document.createElement("button"), { textContent: label, className: kind });
    b.type = value === null ? "button" : "submit";
    b.onclick = () => { if (value === null) dialog.close(); else dialog._value = value; };
    buttons.append(b);
    return b;
  };
  const [first] = (choices || []).map(choice => add(choice.label, "", choice.value));
  const no = cancel && add(cancel, "", null);
  const yes = choices ? null : add(action, danger ? "primary danger" : "primary", true);
  const focus = input || (danger ? no : yes) || first;
  form.append(buttons);
  dialog.append(form);
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.onclose = () => {
      const value = dialog._value;
      dialog.remove();
      resolve(value === undefined ? null : input ? input.value.trim() || null : value);
    };
    dialog.showModal();
    focus.focus();
    input?.select();
  });
}
const say = (message, title) => ask({ title, message: String(message), cancel: "" });

// ---- menus. items: {label, run, danger, checked, title}, or null for a line between groups
let menu = null, menuClosed = { anchor: null, at: 0 };
function closeMenu() { menu?.hidePopover(); }
function openMenu(anchor, items, at = null) {
  // The press that closes an open menu must not open it again.
  if (menuClosed.anchor === anchor && performance.now() - menuClosed.at < 250) return;
  closeMenu();
  const pop = document.createElement("div");
  pop.className = "menu";
  pop.setAttribute("popover", "auto");
  pop.setAttribute("role", "menu");
  for (const item of items) {
    if (!item) { pop.append(document.createElement("hr")); continue; }
    const row = document.createElement("button");
    row.type = "button";
    row.className = item.danger ? "danger" : "";
    row.setAttribute("role", item.checked === undefined ? "menuitem" : "menuitemcheckbox");
    if (item.checked !== undefined) row.setAttribute("aria-checked", String(item.checked));
    if (item.title) row.title = item.title;
    row.append(Object.assign(document.createElement("span"), { textContent: item.label }));
    if (item.checked) row.append(icon("check"));
    row.onclick = () => { pop._picked = true; closeMenu(); report(async () => item.run()); };
    pop.append(row);
  }
  pop.addEventListener("keydown", e => {
    const rows = [...pop.querySelectorAll("button")], i = rows.indexOf(document.activeElement);
    const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: rows.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    rows.at(to % rows.length).focus();
  });
  pop.addEventListener("toggle", e => {
    if (e.newState !== "closed") return;
    if (!pop._picked) menuClosed = { anchor, at: performance.now() };
    if (menu === pop) menu = null;
    if (pop.contains(document.activeElement) || document.activeElement === document.body) anchor.focus({ preventScroll: true });
    pop.remove();
  });
  (anchor.closest("dialog") || document.body).append(pop);
  pop.showPopover();
  menu = pop;
  const r = at ? { left: at.x, right: at.x, top: at.y, bottom: at.y } : anchor.getBoundingClientRect();
  const wide = pop.offsetWidth, high = pop.offsetHeight, below = innerHeight - r.bottom;
  const left = r.left + wide > innerWidth - 8 ? r.right - wide : r.left;
  pop.style.left = Math.max(8, Math.min(left, innerWidth - wide - 8)) + "px";
  pop.style.top = Math.max(8, below > high + 14 || below > r.top ? Math.min(r.bottom + 6, innerHeight - high - 8) : r.top - high - 6) + "px";
  pop.querySelector("button").focus({ preventScroll: true });
}

// ---- the chat list: beside the chat, or over it on a phone
let sideWatcher = null;
function openSidebar() {
  document.body.classList.remove("compact");
  void backgroundWork.refresh();
  if (!narrow.matches) return;
  $("sidebar").classList.add("open");
  $("scrim").classList.add("open");
  $("col").inert = true;
  try {     // Back on Android closes the list instead of leaving the page
    sideWatcher?.destroy();
    sideWatcher = new CloseWatcher();
    sideWatcher.onclose = closeSidebar;
  } catch { sideWatcher = null; }
}
function closeSidebar() {
  const wasOpen = $("sidebar").classList.contains("open");
  $("sidebar").classList.remove("open");
  $("scrim").classList.remove("open");
  $("col").inert = false;
  if (wasOpen && narrow.matches) $("menuBtn").focus({ preventScroll: true });
  const watcher = sideWatcher;
  sideWatcher = null;
  watcher?.destroy();
}
narrow.addEventListener("change", closeSidebar);
$("scrim").onclick = closeSidebar;
$("menuBtn").onclick = () => {
  openSidebar();
  $("collapse").focus();
};
$("collapse").onclick = () => {
  closeSidebar();
  if (!narrow.matches) {
    document.body.classList.add("compact");
    $("menuBtn").focus();
  }
};
