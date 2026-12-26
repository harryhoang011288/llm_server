// The canvas beside the chat, and a second branch of a chat. Canvas edits stay separate from the conversation sent to the model.
"use strict";
function shortcut(id) {
  return store.get("llm_" + id, id === "canvasKey" ? "e" : "k");
}
for (const id of ["canvasKey", "searchKey"]) {
  $(id).value = shortcut(id);
  $(id).onchange = () => {
    const key = $(id).value.toLowerCase();
    if (/^[a-z]$/.test(key) && !(id === "canvasKey" && key === "o")) store.set("llm_" + id, key);
    $(id).value = shortcut(id);
  };
}

async function branchChat(i) {
  if (controller) return;
  const chat = { id: uid(), title: shorten("Branch · " + current.title, 200),
    assistantId: current.assistantId, updated: Date.now(),
    messages: JSON.parse(serialize(current.messages.slice(0, i + 1))) };
  rememberChat(chat);
  await openChat(chat);
  await save(chat);
}

function canvasRows(text) {
  const sep = text.split("\n", 1)[0].includes("\t") ? "\t" : ",";
  const rows = [];
  let row = [], value = "", quoted = false;
  text = text.replace(/\r\n?/g, "\n") + "\n";
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted && c === '"' && text[i+1] === '"') { value += '"'; i++; }
    else if (c === '"' && (quoted || !value)) quoted = !quoted;
    else if (!quoted && (c === sep || c === "\n")) {
      row.push(value); value = "";
      if (row.length > 40) throw Error("Preview supports up to 40 columns.");
      if (c === "\n") {
        if (row.length > 1 || row[0]) rows.push(row);
        row = [];
        if (rows.length > 501) throw Error("Preview supports up to 500 data rows.");
      }
    } else value += c;
  }
  if (quoted || rows.length < 2 || rows[0].length < 2 || rows.some(r => r.length !== rows[0].length))
    throw Error("Enter comma or tab separated rows with a header and matching columns.");
  return rows;
}

function canvasTable(panel, text) {
  let header, rows;
  try { [header, ...rows] = canvasRows(text); }
  catch (e) { panel.textContent = e.message; return; }
  const select = document.createElement("select"), plot = document.createElement("div");
  select.setAttribute("aria-label", "Chart column");
  const table = document.createElement("table"), head = table.createTHead().insertRow(), body = table.createTBody();
  let sort = -1, direction = 1;
  header.forEach((title, i) => {
    const numeric = rows.every(row => row[i].trim() && Number.isFinite(Number(row[i])));
    if (numeric) select.add(new Option(title, i));
    const th = document.createElement("th");
    th.append(btn(title || String(i+1), () => {
      direction = sort === i ? -direction : 1; sort = i;
      rows.sort((a, b) => direction * (numeric ? Number(a[i])-Number(b[i]) : a[i].localeCompare(b[i])));
      for (const cell of head.cells) cell.removeAttribute("aria-sort");
      th.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
      draw();
    }, "Sort rows"));
    head.append(th);
  });
  function draw() {
    body.replaceChildren(); plot.replaceChildren();
    const i = Number(select.value), max = Math.max(...rows.map(row => Math.abs(Number(row[i])))) || 1;
    for (const [n, row] of rows.entries()) {
      const tr = body.insertRow();
      for (const value of row) tr.insertCell().textContent = value;
      if (select.length && n < 20) {
        const line = document.createElement("div"), bar = document.createElement("meter");
        bar.max = max; bar.value = Math.abs(Number(row[i]));
        bar.setAttribute("aria-label", row[0] + " " + header[i]);
        line.append(row[0], bar, row[i]); plot.append(line);
      }
    }
  }
  select.onchange = draw;
  if (select.length) panel.append("Magnitude · first 20 rows ", select, plot);
  panel.append(table); draw();
}

function openCanvas(i) {
  const chat = current, answer = chat.messages[i];
  if (!answer || controller) return;
  closeMenu();
  const dialog = $("canvas"), editor = $("canvasText"), mode = $("canvasMode");
  const source = $("canvasSource"), panel = $("canvasPreview"), status = $("canvasStatus");
  const files = chat.messages.slice(0, i+1).flatMap(m => m.files || []).filter(f => f.text || f.preview);
  source.replaceChildren(new Option("Live preview", ""));
  files.forEach((f, n) => source.add(new Option(f.name, String(n))));
  const fence = /^```[^\n]*\n([\s\S]*?)\n```\s*$/.exec(answer.answer);
  editor.value = answer.canvas?.text ?? fence?.[1] ?? answer.answer;
  mode.value = answer.canvas?.mode || (fence ? "txt" : "md");
  status.textContent = "Original answer stays unchanged";
  let timer, dirty = false;
  function preview() {
    panel.replaceChildren();
    const file = files[source.value];
    if (file || mode.value === "txt") {
      const pre = document.createElement("pre");
      pre.textContent = file ? file.text || file.preview : editor.value;
      if (file?.truncated || file?.previewOnly) panel.append("Partial attachment");
      panel.append(pre);
    } else if (mode.value === "csv") canvasTable(panel, editor.value);
    else renderMarkdown(panel, editor.value, true);
  }
  editor.oninput = mode.onchange = () => {
    dirty = true; status.textContent = "Unsaved changes";
    clearTimeout(timer); timer = setTimeout(preview, 180);
  };
  source.onchange = preview;
  $("canvasSave").onclick = async () => {
    const draft = { text: editor.value, mode: mode.value };
    answer.canvas = draft;
    await save(chat);
    if (!dialog.open || current !== chat || answer !== chat.messages[i]) return;
    dirty = chat._dirty || editor.value !== draft.text || mode.value !== draft.mode;
    status.textContent = dirty ? "Changes pending" : "Saved";
  };
  $("canvasExport").onclick = () => downloadText("canvas." + mode.value, editor.value, "text/plain;charset=utf-8");
  $("canvasClose").onclick = async () => {
    if (!dirty || await ask({ title: "Discard your changes?", message: "They aren't saved in the chat yet.", action: "Discard",
                              cancel: "Keep editing", danger: true })) dialog.close();
  };
  dialog.onclose = () => { clearTimeout(timer); editor.value = ""; panel.replaceChildren(); source.replaceChildren(); };
  preview(); dialog.showModal();
}
