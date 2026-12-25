// The chat list in the sidebar, showing messages, reading replies aloud.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
// The heading a chat goes under: Today, Yesterday, the last 7 and 30 days, then its month.
const monthName = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" });
function chatAge(time) {
  const now = new Date(), midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.round((midnight - new Date(new Date(time).setHours(0, 0, 0, 0))) / 86400000);
  return days <= 0 ? "Today" : days === 1 ? "Yesterday" : days <= 7 ? "Previous 7 days"
    : days <= 30 ? "Previous 30 days" : monthName.format(time);
}
function renderSidebar() {
  const q = $("search").value.trim();
  const list = $("chatList");
  showTitle();
  list.innerHTML = "";
  const shown = (searchHits || chats).slice().sort((a, b) => b.updated - a.updated).slice(0, 500);
  if (!shown.length) {
    const d = document.createElement("div");
    d.className = "no-chats"; d.textContent = q || searchHits ? "No matching chats." : "No saved chats yet.";
    list.appendChild(d); return;
  }
  let age = "";
  for (const c of shown) {
    if (chatAge(c.updated) !== age) {
      age = chatAge(c.updated);
      list.appendChild(Object.assign(document.createElement("h2"), { textContent: age }));
    }
    const row = document.createElement("div");
    row.className = "chat-item" + (current && c.id === current.id ? " active" : "");
    if (!$("bulkChats").hidden) {
      const t = Object.assign(document.createElement("span"), { className: "t", textContent: c.title, title: c.title });
      const check = document.createElement("input");
      check.type = "checkbox"; check.checked = selectedChats.has(c.id);
      check.setAttribute("aria-label", "Select " + c.title);
      check.onchange = () => {
        if (check.checked) selectedChats.add(c.id); else selectedChats.delete(c.id);
        updateSelection();
      };
      row.append(check, t);
      row.onclick = e => { if (e.target !== check) check.click(); };
      list.appendChild(row);
      continue;
    }
    const t = Object.assign(document.createElement("button"), { type: "button", className: "t", textContent: c.title,
      title: c.title + (c.folder ? " · " + c.folder : "") });
    if (current && c.id === current.id) t.setAttribute("aria-current", "true");
    row.append(t);
    if (c.favorite) {
      const star = iconBtn("star-on", "Favorite " + c.title, () => organize([c.id], {favorite: false}), "Remove from favorites");
      star.className = "star";
      star.setAttribute("aria-pressed", "true");
      row.append(star);
    }
    const more = iconBtn("more", "More about " + c.title, b => chatMenu(c, b), "Rename, move, save or delete");
    more.className = "chat-more";
    more.setAttribute("aria-haspopup", "menu");
    row.append(more);
    row.onclick = e => { if (!e.target.closest(".star, .chat-more")) openChat(c); };
    // A right click, or a long press on a phone.
    row.oncontextmenu = e => { e.preventDefault(); chatMenu(c, more, { x: e.clientX, y: e.clientY }); };
    list.appendChild(row);
  }
}
function chatMenu(c, anchor, at) {
  openMenu(anchor, [
    { label: c.favorite ? "Remove from favorites" : "Favorite", icon: c.favorite ? "star-on" : "star",
      run: () => organize([c.id], {favorite: !c.favorite}) },
    { label: "Rename…", icon: "pen", run: () => renameChat(c) },
    { label: "Move to folder…", icon: "folder", run: () => moveChat(c) },
    null,
    { label: "Save as Markdown", icon: "download", run: () => exportChat(c, exportMarkdown), title: "A text file with the whole chat" },
    { label: "Save as PDF…", icon: "file", run: () => exportChat(c, exportPdf), title: "Opens the print dialog: choose Save as PDF" },
    null,
    { label: "Delete…", icon: "trash", danger: true, run: () => deleteChat(c) }], at);
}
// The open chat's name at the top. Once the chat is saved, it opens the same menu as in the list.
function showTitle() {
  $("titleText").textContent = current?.title || "New chat";
  $("chatTitle").disabled = !current?.messages.length;
}
$("chatTitle").onclick = () => {
  const saved = [...chats, ...(searchHits || [])].find(c => c.id === current?.id);
  if (saved) chatMenu(saved, $("chatTitle"));
};

async function save(chat = current) {
  if (!chat || chat._deleted || !chat.messages.length) return;
  chat.updated = Date.now();
  chat._dirty = true;
  rememberChat(chat);
  const meta = { id: chat.id, title: chat.title, updated: chat.updated, assistantId: chat.assistantId };
  const i = chats.findIndex(c => c.id === chat.id);
  if (i >= 0) Object.assign(chats[i], meta); else chats.push(meta);
  const hit = searchHits?.find(c => c.id === chat.id);
  if (hit) Object.assign(hit, meta);
  if (chat === current) store.set("llm_open", chat.id);
  renderSidebar();
  try { await Chats.put(chat); }
  catch (e) { showError("Could not save this chat: " + e.message); }
}

// Reuse formatted replies only while viewing this chat.
let formatted = new WeakMap();
let opening = 0;
function leaveChat() {
  closeFind();
  cancelListening();
  formatted = new WeakMap();
  saveDraft();
  if (controller) { controller.detach = true; controller.abort(); }
  controller = null;
  setBusy(false);
  pendingImages = []; pendingFiles = []; renderAttachments();
  followLatest();
}

function newChat() {
  opening++;
  leaveChat();
  store.set("llm_open", "");
  current = { id: uid(), title: "New chat", updated: Date.now(), messages: [],
              assistantId: store.get("llm_assistant", "default") };
  showAssistant(); restoreDraft();
  renderMessages(); renderSidebar(); updateMeter(null); closeSidebar();
  $("input").focus();
}

async function openChat(meta) {
  const token = ++opening;
  let c = loadedChats.get(meta.id);
  if (!c || (!c._dirty && (c.messages.at(-1)?.backgroundRun || store.get("llm_run_" + meta.id, "")))) {
    try { c = await Chats.get(meta.id); }
    catch (e) { showError("Couldn't open this chat: " + e.message); return; }
    c.messages = c.messages || [];
  }
  if (token !== opening) return;
  leaveChat();
  current = c; rememberChat(c); store.set("llm_open", c.id);
  restoreDraft();
  showAssistant();
  renderMessages(); renderSidebar(); closeSidebar();
  const last = [...c.messages].reverse().find(m => m.role === "assistant");
  updateMeter(last && last.stats);
  const run = c.messages.at(-1)?.backgroundRun;
  if (run && c.messages.at(-1).role === "assistant") void generate(null, null, null, run);
}

async function renameChat(meta) {
  const t = await ask({title: "Rename chat", action: "Rename", field: {value: meta.title, max: 80}});
  if (!t) return;
  const c = loadedChats.get(meta.id) || await Chats.get(meta.id);
  c.title = meta.title = shorten(t, 80);
  c._dirty = true; rememberChat(c);
  const m = chats.find(x => x.id === c.id); if (m) m.title = c.title;
  try { await Chats.put(c); } catch (e) { organizationError(e.message); }
  renderSidebar();
}

async function deleteChat(meta) {
  if (!await ask({title: `Delete “${shorten(meta.title, 60)}”?`, message: "This can't be undone.", action: "Delete", danger: true})) return;
  const deleting = current?.id === meta.id;
  if (deleting) newChat();
  const old = loadedChats.get(meta.id);
  if (old) { old._deleted = true; await old._saving?.catch(() => {}); }
  try { await Chats.del(meta.id); }
  catch (e) { if (old) old._deleted = false; throw e; }
  try { sessionStorage.removeItem(draftKey(meta.id)); } catch {}
  chats = chats.filter(x => x.id !== meta.id);
  if (searchHits) searchHits = searchHits.filter(x => x.id !== meta.id);
  loadedChats.delete(meta.id);
  if (current && current.id === meta.id) newChat(); else renderSidebar();
  if (meta.folder || searchHits) refreshChats();
}

function lastIndex(role) {
  for (let i = current.messages.length - 1; i >= 0; i--) if (current.messages[i].role === role) return i;
  return -1;
}

function renderMessages() {
  const box = $("messages"), top = $("chat").scrollTop;
  if (!$("findBar").hidden) scheduleFind();
  box.innerHTML = "";
  if (!current || !current.messages.length) {
    box.innerHTML = '<div class="empty"></div>'; return;
  }
  current.messages.forEach((m, i) => {
    if (current.memory && i === current.memory.upto) box.appendChild(memoryNote(current.memory));
    box.appendChild(m.role === "user" ? userBubble(m, i) : assistantBubble(m, i));
  });
  if (followReply) scrollDown(); else $("chat").scrollTop = top;
}

function userBubble(m, i) {
  const wrap = document.createElement("div");
  wrap.className = "msg user";
  const b = document.createElement("div");
  b.className = "bubble";
  if (m.images && m.images.length) {
    const imgs = document.createElement("div");
    imgs.className = "imgs";
    for (const src of m.images) {
      const im = document.createElement("img");
      im.src = src; im.alt = "attached image"; im.onclick = () => view(src);
      imgs.appendChild(im);
    }
    b.appendChild(imgs);
  }
  if (m.files && m.files.length) {
    const chips = document.createElement("div");
    chips.className = "chips";
    for (const f of m.files) chips.appendChild(fileChip(f));
    b.appendChild(chips);
  }
  b.appendChild(document.createTextNode(m.text));
  const acts = document.createElement("div");
  acts.className = "actions";
  addTime(acts, m);
  acts.appendChild(iconBtn("copy", "Copy", el => copyText(m.text, el)));
  if (!controller && i === lastIndex("user")) acts.appendChild(iconBtn("pen", "Edit", editLast, "Edit and resend"));
  if (!controller && i === current.messages.length - 1) acts.appendChild(iconBtn("retry", "Retry", retry));
  wrap.append(b, acts);
  return wrap;
}

// Writes the text into the element, with the words of the query marked. Accents don't matter.
function markWords(element, text, query) {
  const flat = text => text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/đ/g, "d");
  const terms = new Set(flat(query).match(/[\p{L}\p{N}]{2,}/gu));
  for (const word of text.split(/([\p{L}\p{N}]+)/gu))
    element.append(terms.has(flat(word)) ? Object.assign(document.createElement("mark"), { textContent: word }) : word);
}

// Resolve plain citation text only after Markdown sanitization. Keep code and links intact.
function passageLink(link, source) {
  if (!source?.passage || !source.url.startsWith("/api/kb/file/")) return;
  link.addEventListener("click", e => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const dialog = document.createElement("dialog"), text = document.createElement("blockquote");
    dialog.className = "passage";
    dialog.onclose = () => dialog.remove();
    dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
    const original = link.cloneNode(false);
    original.className = "";
    original.textContent = source.title || "Open document";
    const bar = Object.assign(document.createElement("div"), { className: "bar" });
    bar.append(original, btn("Close", () => dialog.close()));
    dialog.append(bar, text);
    if (source.scan) bar.after(Object.assign(document.createElement("p"), { className: "hint",
      textContent: "Read from a scanned page. Check numbers and names in the document." }));
    markWords(text, source.passage, source.query || "");
    document.body.append(dialog); dialog.showModal();
  });
}

function linkCitations(root, sources) {
  const urls = new Map();
  for (const r of sources) {
    if (typeof r.url === "string" && /^(https?:\/\/|\/api\/kb\/file\/)/i.test(r.url))
      urls.set(String(r.n), r.url);
  }
  // A model-supplied numeric Markdown link cannot override a returned source.
  for (const a of root.querySelectorAll("a")) {
    if (!a.closest("pre, code") && /^\[?\d+\]?$/.test(a.textContent))
      a.replaceWith("[" + a.textContent.replace(/\D/g, "") + "]");
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.data.includes("[") && !node.parentElement.closest("a, pre, code, kbd, samp, button")) nodes.push(node);
  }
  for (const node of nodes) {
    const fragment = document.createDocumentFragment();
    let start = 0;
    for (const match of node.data.matchAll(/\[(\d+)\]/g)) {
      const [label, number] = match;
      fragment.append(node.data.slice(start, match.index));
      const url = urls.get(number);
      const tag = document.createElement(url ? "a" : "span");
      tag.textContent = label;
      if (url) {
        tag.className = "cite"; tag.title = "source " + number; tag.href = url;
        passageLink(tag, sources.find(r => String(r.n) === number && r.url === url));
        tag.target = "_blank"; tag.rel = "noopener noreferrer";
      } else {
        tag.className = "unverified"; tag.textContent += " (unverified)";
        tag.title = "No matching source was returned";
      }
      fragment.append(tag);
      start = match.index + label.length;
    }
    if (start) { fragment.append(node.data.slice(start)); node.replaceWith(fragment); }
  }
}

const reasoningState = new WeakMap();
function compareAnswers(i) {
  const choices = current.messages.map((msg, index) => ({msg, index}))
    .filter(({msg, index}) => index < i && msg.role === "assistant" && msg.answer);
  if (!choices.length) return;
  const dlg = document.createElement("dialog"), select = document.createElement("select");
  dlg.className = "answerCompare";
  dlg.setAttribute("aria-label", "Compare answers");
  select.setAttribute("aria-label", "Earlier answer");
  for (const {msg, index} of choices.reverse())
    select.add(new Option("Reply " + (index + 1) + " · " + (msg.stats?.model || shorten(msg.answer, 48)), index));
  const cols = document.createElement("div");
  const panel = msg => {
    const box = document.createElement("section"), title = document.createElement("strong");
    title.textContent = msg.stats?.model || "Saved answer";
    box.append(title, document.createTextNode("\n\n" + msg.answer));
    return box;
  };
  const chat = current;
  select.onchange = () => cols.replaceChildren(panel(chat.messages[+select.value]), panel(chat.messages[i]));
  select.onchange();
  const bar = Object.assign(document.createElement("div"), { className: "bar" });
  select.className = "pop";
  bar.append(select, btn("Close", () => dlg.close()));
  dlg.append(bar, cols);
  dlg.onclose = () => dlg.remove();
  dlg.onclick = e => { if (e.target === dlg) dlg.close(); };
  document.body.append(dlg);
  dlg.showModal();
}

async function recoverRun(m, action) {
  if (controller || current.messages.at(-1) !== m || !m.runId) return;
  const chat = current;
  try {
    const url = "/app/v1/runs/" + encodeURIComponent(m.runId) + "/" + action;
    const r = await fetch(url, {method: "POST", headers: {...headers(), "Idempotency-Key": action + "-" + m.runId}});
    if (needSignIn(r)) return;
    const result = await r.json();
    if (!r.ok) throw new Error(result.detail || "Cannot recover this run");
    if (controller || chat !== current || chat.messages.at(-1) !== m) return;
    chat.revision = result.revision;
    await generate(null, null, null, result.run_id);
  } catch (e) { showError(e.message, false); }
}

function assistantBubble(m, i) {
  const wrap = document.createElement("div");
  wrap.className = "msg assistant";
  const b = document.createElement("div");
  b.className = "bubble";
  const det = document.createElement("details");
  det.className = "reasoning";
  det.innerHTML = "<summary></summary><div></div>";
  const ans = formatted.get(m)?.node || document.createElement("div");
  ans.className = "md";
  const srch = document.createElement("div"); srch.className = "searches";
  const srcs = document.createElement("div"); srcs.className = "sources";
  const dls = document.createElement("div"); dls.className = "downloads";
  const plan = document.createElement("details");
  plan.className = "taskPlan";
  plan.hidden = true;
  b.append(plan, det, srch, ans, dls, srcs);
  const acts = document.createElement("div");
  acts.className = "actions";
  const stats = document.createElement("span");
  stats.className = "stats";
  acts.append(iconBtn("copy", "Copy", el => copyText(m.answer, el)));
  if (window.speechSynthesis) acts.appendChild(speakingMsg === m ? iconBtn("stop", "Stop", () => toggleRead(m), "Stop reading")
    : iconBtn("speaker", "Read", () => toggleRead(m), "Read aloud"));
  const last = !controller && i === current.messages.length - 1;
  if (last && (!m.runId || !["paused","interrupted","failed","waiting_approval"].includes(m.status)))
    acts.appendChild(iconBtn("retry", "Retry", retry, "Generate a new answer"));
  if (!controller && m.answer) {
    const more = [
      { label: "Open in Canvas", icon: "canvas", run: () => openCanvas(i), title: "Edit a copy and preview files" },
      { label: "Branch into a new chat", icon: "branch", run: () => branchChat(i), title: "Start a new chat through this answer" }];
    if (last && current.messages.slice(0, i).some(x => x.role === "assistant" && x.answer))
      more.push({ label: "Compare with an earlier answer", icon: "compare", run: () => compareAnswers(i) });
    const button = iconBtn("more", "More", b => openMenu(b, more), "Canvas, branch and compare");
    button.setAttribute("aria-haspopup", "menu");
    acts.append(button);
  }
  if (last) {
    if (m.runId && ["paused","interrupted","failed","waiting_approval"].includes(m.status)) {
      const action = m.status === "waiting_approval" ? "approve" : m.status === "failed" ? "retry" : "resume";
      const label = {approve:"Approve run", resume:"Resume run", retry:"Retry run"}[action];
      acts.appendChild(btn(label, () => recoverRun(m, action)));
    } else if (m.planId && (!m.finish || ["length","stopped","paused","error"].includes(m.finish))) {
      acts.appendChild(btn("Resume plan", () => changePlan(m, "resume"), "Reuse completed work"));
    } else if (m.finish === "length" || m.finish === "stopped")
      acts.appendChild(btn("Continue", () => continueLast(m), "Continue this reply"));
  }
  const foot = document.createElement("div");
  foot.className = "foot";
  addTime(foot, m);
  foot.append(stats);
  acts.append(foot);
  wrap.append(b, acts);
  wrap._update = (streaming, isThinking) => {
    wrap.classList.toggle("live", streaming);
    taskProgress.update(plan, m, streaming);
    const mode = $("reasoning").value;
    det.hidden = !(m.reasoning && mode !== "hide");
    if (!det.hidden) {
      det.querySelector("summary").textContent = isThinking ? "Thinking…" : "Reasoning";
      det.querySelector("div").textContent = m.reasoning;
      if (!det.dataset.init) {
        const previous = reasoningState.get(m);
        det.open = previous?.mode === mode ? previous.open : mode === "show";
        det.ontoggle = () => reasoningState.set(m, { mode, open: det.open });
        det.dataset.init = "1";
      }
    }
    const found = (m.searches || []).flatMap(x => x.results || []);
    srch.innerHTML = "";
    for (const x of m.searches || []) {
      const d = document.createElement("div");
      const where = x.kind === "docs" ? "your documents" : "the web";
      const q = x.query ? `: ${x.query}` : "";
      const line = document.createElement("span");
      if (x.kind === "tool")
        line.textContent = x.status === "searching" ? `Using ${x.tool}${q}…`
          : x.status === "error" ? `${x.tool} failed${q}: ${x.error}` : `Used ${x.tool}${q}`;
      else if (x.tool === "read_document")
        line.textContent = x.status === "searching" ? `Reading ${x.query}${x.part ? `, part ${x.part}` : ""}…`
          : x.status === "error" ? `Could not read ${x.query}: ${x.error}` : `Read ${x.query}`;
      else
        line.textContent = x.status === "searching" ? `Searching ${where}: ${x.query}…`
          : x.status === "error" ? `Search failed (${x.query}): ${x.error}` : `Searched ${where}: ${x.query}`;
      d.append(icon(x.status === "error" ? "warn" : x.kind === "docs" ? "book" : x.kind === "tool" ? "tool" : "globe"), line);
      srch.appendChild(d);
    }
    srch.hidden = !srch.childElementCount || !!m.progress?.some(row => row.result !== undefined);
    const made = (m.searches || []).flatMap(x => x.files || x.matches || []);
    dls.innerHTML = ""; dls.hidden = !made.length;
    for (const f of made) {  // generated files and explicit search results
      const a = document.createElement("a");
      a.href = f.url; a.download = f.name; a.className = "dl";
      a.title = `Download ${f.name}`;
      a.append(icon("file"), Object.assign(document.createElement("span"), { textContent: f.name }),
        Object.assign(document.createElement("small"), { textContent: fmtBytes(f.size) }), icon("download"));
      dls.appendChild(a);
    }
    srcs.innerHTML = ""; srcs.hidden = !found.length || streaming;
    for (const r of found) {
      const a = document.createElement("a");
      if (!/^(https?:\/\/|\/api\/kb\/file\/)/i.test(r.url)) continue;
      a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      passageLink(a, r);
      a.textContent = `[${r.n}] ${r.title}`; a.title = r.url;
      srcs.appendChild(a);
    }
    const searched = (m.searches || []).some(x => x.kind !== "tool" || x.results?.length);
    const linked = m.answer;
    if (m.answer) {
      if (streaming || formatted.get(m)?.text !== linked) {
        renderMarkdown(ans, linked, streaming);
        if (!streaming && searched) linkCitations(ans, found);
        if (streaming) formatted.delete(m);
        else formatted.set(m, { node: ans, text: linked });
      }
    }
    else {
      ans.textContent = streaming && isThinking && mode === "hide" ? "Thinking…" : "";
      if (streaming && !isThinking) ans.innerHTML = '<span class="typing" aria-hidden="true"><i></i><i></i><i></i></span>';
    }
    stats.textContent = streaming ? (m._draft ? "Draft, still being checked" : "") : statsText(m.stats) +
      (!streaming && Array.isArray(m.verification) && m.verification.length ? " · " + m.verification.join(" · ") : "") +
      (Number.isFinite(m.stats?.elapsedMs) ? " · " + (m.stats.elapsedMs / 1000).toFixed(1) + " s total" : "") +
      (Number.isFinite(m.stats?.firstMs) ? " · " + m.stats.firstMs + " ms to first output" : "") +
      (m.stats?.autoReason ? " · automatic reasoning" : "") +
      (m.stats?.repeated ? " · repeated ending detected" : "") +
      (m.status && m.status !== "completed" ? " · " + m.status.replaceAll("_", " ") : "") +
      (m.finish === "error" ? " · incomplete reply" : "") +
      (m.finish === "stopped" ? " · stopped" : "") +
      (m.finish === "length" ? (m.stats ? " · " : "") + "cut off at max tokens" : "");
  };
  wrap._update(false, false);
  return wrap;
}

function fmtBytes(n) {
  return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
}

function chatFileIds(chat) {  // attachments the server kept, newest last (tools may read them)
  const ids = chat.messages.flatMap(m => (m.files || []).map(f => f.id)).filter(Boolean);
  return [...new Set(ids)].slice(-20);
}

function officeFileIds(chat) {
  // Prefer fresh attachments. Otherwise include previous downloads for follow-up requests.
  const latest = chat.messages.findLast(m => m.role === "user");
  const question = (latest?.text || "").toLowerCase();
  const files = latest?.files?.length ? latest.files : chat.messages.flatMap(m =>
    [...(m.files || []), ...(m.searches || []).flatMap(s =>
      s.files || (s.matches || []).filter(f => question.includes(f.name.toLowerCase())))]);
  return [...new Set(files.map(f => f.id).filter(Boolean))].slice(-20);
}

function memoryNote(mem) {
  const d = document.createElement("details");
  d.className = "memory";
  d.innerHTML = "<summary>Earlier messages were summarized for the model (context was getting full)</summary><div></div>";
  d.querySelector("div").textContent = mem.text;
  if (mem.fallback) d.querySelector("summary").textContent = "Summary unavailable · using earlier notes and excerpts";
  return d;
}

// ---- long-chat memory: summarize old messages when the prompt exceeds its budget
const estTok = n => Math.ceil(n / 3.5);
function msgChars(m) {
  if (m.role === "user")
    return (m.text || "").length + (m.files || []).reduce((a, f) => a + (fileText(f) || "").length, 0) +
           (m.images || []).length * 2100;  // an image costs very roughly 600 tokens
  return (m.answer || "").length;
}
function contextEstimate(chat) {
  const from = chat.memory ? chat.memory.upto : 0;
  return estTok(chatSystem(chat).length + (chat.memory ? chat.memory.text.length : 0) +
                chat.messages.slice(from).reduce((a, m) => a + msgChars(m), 0)) + 300;
}

function promptBudget(ctx) {
  // Keep at least half the context for history. Reserve extra room for tool results.
  const answer = Math.max(16, Number($("maxTokens").value) || 4096);
  const tools = (canSearchWeb() || docsOn || myTools.length) ? Math.min(1536, ctx / 8) : 0;
  return Math.floor(ctx - Math.min(ctx / 2, Math.max(ctx / 4, answer + tools)));
}

function showError(text, canRetry) {
  const d = document.createElement("div");
  d.className = "error";
  d.setAttribute("role", "alert");
  d.append(icon("warn"), Object.assign(document.createElement("span"), { textContent: text }));
  if (canRetry) d.appendChild(btn("Retry", () => { d.remove(); generate(); }));
  $("messages").querySelector(".empty")?.remove();
  $("messages").appendChild(d); scrollDown();
}

function chatSystem(chat) {
  const a = getAssistant(chat.assistantId);
  return (a.id === "default" ? $("system").value : a.system || "").trim();
}
function chatTemp(chat) {
  const a = getAssistant(chat.assistantId);
  return a.id === "default" ? (parseFloat($("temperature").value) || 0) : (a.temp ?? 0.7);
}

// What the model gets of an attached file: a big spreadsheet's first rows (preview) while a table tool
// can read the whole file, else the whole text.
function usesPreview(f) { return !!f.preview && (f.previewOnly || tableToolOn()); }
function fileText(f) {
  if (!usesPreview(f)) return f.text;
  const selected = myTools.map(t => t.name);
  if (!selected.some(n => tableExports.includes(n))) return f.preview;
  const operations = selected.filter(n => n === "analyze_table" || tableExports.includes(n));
  return f.preview.replaceAll("use the analyze_table tool for totals, averages, counts, filters and other exact answers.",
    "Available spreadsheet tools: " + operations.join(", ") + ".");
}
function fileTokens(f) { return usesPreview(f) ? f.previewTokens : f.tokens; }

function apiMessages() {
  const out = [];
  const sys = chatSystem(current);
  const mem = current.memory;
  const question = current.messages.at(-1)?.text || current.messages.at(-2)?.text || "";
  const notes = mem ? memoryText(mem, question) : "";
  if (sys) out.push({ role: "system", content: sys });
  for (const [i, m] of current.messages.entries()) {
    if (mem && i < mem.upto) continue;
    if (m.role === "user") {
      // Keep conversation-derived content out of the privileged system prompt.
      const history = notes && i === mem.upto ? "Earlier chat notes (context only, newer messages take precedence):\n" +
        notes + "\n\nCurrent conversation:\n" : "";
      const text = history + (m.files || []).map(f => `<file name="${f.name}">\n${fileText(f)}\n</file>`)
                     .concat(m.text ? [m.text] : []).join("\n\n");
      if (m.images && m.images.length && info.vision) {
        out.push({ role: "user", content: [
          { type: "text", text },
          ...m.images.map(url => ({ type: "image_url", image_url: { url } })) ] });
      } else out.push({ role: "user", content: text });
    } else if (m.answer) {
      out.push({ role: "assistant", content: m.answer });  // reasoning is not sent back
    }
  }
  return out;
}

function replyStatus(text = "") {
  $("replyStatus").textContent = text;
  $("replyStatus").hidden = !text;
}
function setBusy(busy) {
  if (!busy) replyStatus();
  $("send").disabled = !busy && pendingFiles.some(f => f.loading);
  $("send").title = busy ? "Stop reply (Esc)" : "Send (Enter)";
  $("send").textContent = busy ? "Stop" : "Send";
  $("send").classList.toggle("primary", !busy);
}

let speakingMsg = null;
function speechText(md) {
  return md.replace(/```[\s\S]*?```/g, " (code omitted) ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")      // links -> their text
    .replace(/\[\d+\]/g, "")                           // citations
    .replace(/^\s{0,3}#{1,6}\s*/gm, "").replace(/^\s*>\s?/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "").replace(/\|/g, " ").replace(/[*_~]{1,3}/g, "")
    .replace(/\s+/g, " ").trim();
}
function speechChunks(text) {  // long utterances get cut off in some browsers
  const out = [];
  for (const sentence of text.match(/[^.!?。！？]+[.!?。！？]*\s*/g) || [text]) {
    if (out.length && (out[out.length - 1] + sentence).length < 220) out[out.length - 1] += sentence;
    else out.push(sentence);
  }
  return out;
}
function toggleRead(m) {
  const synth = window.speechSynthesis;
  if (!synth) return;
  if (speakingMsg === m) { synth.cancel(); speakingMsg = null; renderMessages(); return; }
  synth.cancel();
  const voice = synth.getVoices().find(v => v.voiceURI === $("voice").value);
  const chunks = speechChunks(speechText(m.answer || ""));
  if (!chunks.length) return;
  speakingMsg = m;
  chunks.forEach((c, i) => {
    const u = new SpeechSynthesisUtterance(c);
    if (voice) { u.voice = voice; u.lang = voice.lang; }
    u.rate = parseFloat($("rate").value) || 1;
    if (i === chunks.length - 1) u.onend = u.onerror = () => { if (speakingMsg === m) { speakingMsg = null; renderMessages(); } };
    synth.speak(u);
  });
  renderMessages();
}
