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
// Update just the status, so refreshing a run never moves keyboard focus
// or changes which chats match a search.
const backgroundWork = (() => {
  let live = new Map(), timer, version = 0;
  function label(button) {
    const run = live.get(button._chatId);
    let line = button.querySelector(".runStatus");
    if (!run) { line?.remove(); return; }
    if (!line) {
      line = document.createElement("small");
      line.className = "runStatus";
      button.append(line);
    }
    line.textContent = run.status === "queued" ? "Queued in background" : "Working in background";
  }
  function paint() {
    $("chatList").querySelectorAll("button.t").forEach(label);
    clearTimeout(timer);
    if (live.size && !document.hidden) timer = setTimeout(refresh, 5000);
  }
  async function refresh() {
    if (document.hidden || !chats.length) return;
    const request = ++version;
    try {
      const {runs} = await api("/app/v1/runs?status=active");
      if (request !== version) return;
      live = new Map(runs.filter(run => run.conversation_id).map(run => [run.conversation_id, run]));
    } catch {
      if (request !== version) return;
      // Keep the last known state on a transient failure.
    }
    paint();
  }
  function update(id, runId, finished = false) {
    if (finished && live.get(id)?.run_id !== runId) return;
    version++;
    if (finished) live.delete(id);
    else live.set(id, {run_id:runId});
    paint();
  }
  document.addEventListener("visibilitychange", refresh);
  return {label, refresh, update};
})();

function renderSidebar() {
  const q = $("search").value.trim();
  const list = $("chatList");
  showTitle();
  list.innerHTML = "";
  const shown = (searchHits || chats).slice().sort((a, b) => b.updated - a.updated).slice(0, 500);
  if (!shown.length) {
    const d = document.createElement("div");
    d.className = "no-chats";
    d.setAttribute("role", "status");
    d.textContent = searchStatus || (q || searchHits ? "No matching chats." : "No saved chats yet.");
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
    t._chatId = c.id;
    backgroundWork.label(t);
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
    { label: c.favorite ? "Remove from favorites" : "Favorite", run: () => organize([c.id], {favorite: !c.favorite}) },
    { label: "Rename…", run: () => renameChat(c) },
    { label: "Move to folder…", run: () => moveChat(c) },
    null,
    { label: "Save as Markdown", run: () => exportChat(c, exportMarkdown), title: "A text file with the whole chat" },
    { label: "Save as PDF…", run: () => exportChat(c, exportPdf), title: "Opens the print dialog: choose Save as PDF" },
    null,
    { label: "Delete…", danger: true, run: () => deleteChat(c) }], at);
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

function updateChatList(chat) {
  rememberChat(chat);
  const meta = { id: chat.id, title: chat.title, updated: chat.updated, assistantId: chat.assistantId };
  const i = chats.findIndex(c => c.id === chat.id);
  if (i >= 0) Object.assign(chats[i], meta); else chats.push(meta);
  const hit = searchHits?.find(c => c.id === chat.id);
  if (hit) Object.assign(hit, meta);
  if (chat === current) store.set("llm_open", chat.id);
  renderSidebar();
}

async function save(chat = current) {
  if (!chat || chat._deleted || !chat.messages.length) return;
  chat.updated = Date.now();
  chat._dirty = true;
  updateChatList(chat);
  try {
    await Chats.put(chat);
    // A new or edited message can change which chats match the active search or filter.
    if (searchHits && !searchStatus && !chat._generating && !chat._dirty) void refreshChats();
  } catch (e) { showError("Could not save this chat: " + e.message); }
}

// Reuse formatted replies only while viewing this chat.
let formatted = new WeakMap();
let opening = 0;
function leaveChat() {
  closeFind();
  cancelListening();
  stopReading();
  formatted = new WeakMap();
  readButtons = new WeakMap();
  saveDraft();
  endEdit();
  if (controller) { controller.detach = true; controller.abort(); }
  controller = null;
  setBusy(false);
  pendingImages = []; pendingFiles = []; renderAttachments();
  followLatest();
}

function leavingStopsReply() {
  return controller && !controller.signal.aborted && !current?._deleted && !current?.messages.at(-1)?.backgroundRun;
}
function confirmLeave() {
  return ask({title:"Stop this reply and leave?", message:"Leaving will stop this reply. The text already written will stay in this chat.",
    cancel:"Stay", action:"Stop and leave", danger:true});
}

async function newChat() {
  const token = ++opening;
  if (leavingStopsReply() && !await confirmLeave()) return;
  if (token !== opening) return;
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
  const reconnect = c && !c._dirty && (c.messages.at(-1)?.backgroundRun || store.get("llm_run_" + meta.id, ""));
  if (current?.id === meta.id && (controller || !reconnect)) { closeSidebar(); return; }
  if (!c || reconnect) {
    try { c = await Chats.get(meta.id); }
    catch (e) {
      if (token !== opening) return;
      if (!current) newChat(); // Keep the other saved chats available on startup.
      if (await ask({title: "Couldn’t open “" + shorten(meta.title, 60) + "”", message: e.message, action: "Retry"}))
        return openChat(meta);
      return;
    }
    c.messages = c.messages || [];
  }
  if (token !== opening) return;
  if (leavingStopsReply() && !await confirmLeave()) return;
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
  if (!t || t === meta.title) return;
  const c = loadedChats.get(meta.id) || await Chats.get(meta.id);
  const title = shorten(t, 80);
  try { await Chats.put(c, {title}); }
  catch (e) { return say(e.message, "Couldn’t rename chat"); }
  c.title = title;
  updateChatList(c);
  if (searchHits) await refreshChats();
}

async function deleteChat(meta) {
  if (!await ask({title: `Delete “${shorten(meta.title, 60)}”?`, message: "This can't be undone.", action: "Delete", danger: true})) return;
  const old = loadedChats.get(meta.id);
  if (old) { old._deleted = true; await old._saving?.catch(() => {}); }
  try { await Chats.del(meta.id); }
  catch (e) { if (old) old._deleted = false; throw e; }
  chats = chats.filter(x => x.id !== meta.id);
  if (searchHits) searchHits = searchHits.filter(x => x.id !== meta.id);
  loadedChats.delete(meta.id);
  if (current && current.id === meta.id) newChat(); else renderSidebar();
  try { sessionStorage.removeItem(draftKey(meta.id)); } catch {}
  if (meta.folder || searchHits) refreshChats();
}

function lastIndex(role) {
  for (let i = current.messages.length - 1; i >= 0; i--) if (current.messages[i].role === role) return i;
  return -1;
}

function renderMessages() {
  const box = $("messages"), top = $("chat").scrollTop;
  const refocus = taskProgress.rememberFocus(box);
  if (!$("findBar").hidden) scheduleFind();
  box.innerHTML = "";
  if (!current || !current.messages.length) {
    box.innerHTML = '<div class="empty"></div>'; return;
  }
  current.messages.forEach((m, i) => {
    if (current.memory && i === current.memory.upto) box.appendChild(memoryNote(current.memory));
    box.appendChild(m.role === "user" ? userBubble(m, i) : assistantBubble(m, i));
  });
  refocus?.();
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
      im.src = src; im.alt = "";
      const preview = btn("", () => view(src));
      preview.setAttribute("aria-label", "View attached image " + (imgs.childElementCount + 1));
      preview.append(im);
      imgs.append(preview);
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
  if (m.text) acts.appendChild(iconBtn("copy", "Copy", el => copyText(m.text, el)));
  if (!controller && !messageEdit && i === lastIndex("user")) acts.appendChild(iconBtn("pen", "Edit", editLast, "Edit and resend"));
  if (!controller && !messageEdit && i === current.messages.length - 1) {
    if (m._planCancelled) {
      const notice = Object.assign(document.createElement("span"), {className:"stats", textContent:"Plan cancelled"});
      notice.setAttribute("role", "status");
      acts.append(notice);
    }
    acts.appendChild(iconBtn("retry", "Retry", retry));
  }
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

// Saved copies and the live chat use the same sources and citation numbers.
function sourcesOf(m) {
  return (m.searches || []).flatMap(x => x.results || [])
    .filter(r => typeof r.url === "string" && /^(https?:\/\/|\/api\/kb\/file\/)/i.test(r.url));
}
function usedSearch(m) {
  return (m.searches || []).some(x => x.kind !== "tool" || x.results?.length);
}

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

// Resolve plain citation text only after Markdown sanitization. Keep code and links intact.
function linkCitations(root, sources) {
  const urls = new Map(sources.map(r => [String(r.n), r.url]));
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

function canRecoverRun(m) {
  return planningOn() || !(m.planId || m.plan?.length || m.plans?.length || ["standard", "deep"].includes(m.runMode));
}

// Both the stream and the run endpoint can reject recovery. Only retire
// controls for known refusals. Network and admission errors are retryable.
function recoveryProblem(message) {
  if (/Plan expired or unavailable|Run not found|No recovery data for this run|Invalid plan recovery request/.test(message)) return "expired";
  if (/The request, files or document access changed|Attachment unavailable/.test(message)) return "changed";
  if (/A planned tool is no longer available|Review the Office plan and permissions again|approved Office steps or permissions changed/.test(message)) return "access";
  if (/Cannot safely repeat tool work|This action may already have run/.test(message)) return "output";
  if (/This run cannot be recovered with that action|This reply is no longer the last turn/.test(message)) return "superseded";
}

async function restartReply(m) {
  const chat = current;
  const planning = planningOn();
  if (!await ask({title:"Start this request again?",
    message:"A fresh answer may run tools again. Check any files already created before continuing.",
    action:planning ? "Start new plan" : "Start new answer", cancel:"Keep draft"})) return;
  if (current === chat && chat.messages.at(-1) === m && planningOn() === planning) retry();
}

function recoveryControls(m, runAction) {
  if (!runAction && !m.recoveryIssue && !(m.planId && (!m.finish || ["length","stopped","paused","error"].includes(m.finish)
      || m.assessment?.steps?.some(step => step.state === "partial" && step.coverage?.next_part)))) return null;
  const bar = document.createElement("div");
  bar.className = "planRecovery";
  const label = {approve:"Approve run", resume:"Resume run", retry:"Retry run"}[runAction] || "Resume plan";
  if (m.recoveryIssue) {
    const reasons = {
      expired:"The saved plan expired or is unavailable.",
      changed:"The request, files or document access changed. Review the request before starting again.",
      access:"A required tool is unavailable. Check tool permissions or edit your request.",
      output:"A tool may already have run. Check your files before starting again.",
      superseded:"This run has changed. Reopen the chat to check its latest status."
    };
    const issue = document.createElement("div");
    issue.setAttribute("role", "alert");
    issue.append(Object.assign(document.createElement("strong"), {textContent:"This plan can’t resume"}),
      document.createTextNode(reasons[m.recoveryIssue] || reasons.expired));
    bar.append(issue);
    if (m.recoveryIssue === "superseded") return bar;
    bar.append(btn("Edit request", editLast));
  } else if (!canRecoverRun(m)) {
    const hint = document.createElement("span");
    hint.textContent = "Answer plan is off. Turn it on to " + (runAction ? runAction + " this run." : "resume this plan.");
    bar.append(hint, btn("Turn on Answer plan", () => {
      // Restore the setting only. Starting work always takes a separate click.
      $("planningMode").value = "on";
      $("planningMode").dispatchEvent(new Event("change"));
      $("messages").querySelector(".planRecovery button")?.focus();
    }));
  } else {
    if (m.planId && (runAction === "resume" || m.finish === "paused")) {
      bar.append(Object.assign(document.createElement("span"), {textContent: "Resume to reuse completed work."}));
    }
    bar.append(btn(label, () => runAction ? recoverRun(m, runAction) : changePlan(m, "resume"),
      runAction ? label : "Reuse completed work"));
  }
  if (m.recoveryIssue || !runAction)
    bar.append(btn(planningOn() ? "Start new plan" : "Start new answer", () => restartReply(m)));
  return bar;
}

async function recoverRun(m, action) {
  if (controller || current.messages.at(-1) !== m || !m.runId || !canRecoverRun(m)) return;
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
  } catch (e) {
    if (chat !== current || controller || chat.messages.at(-1) !== m) return;
    const problem = recoveryProblem(e.message);
    if (!problem) return showError(e.message, false);
    m.recoveryIssue = problem;
    renderMessages();
    if (problem !== "superseded") await save(chat);
  }
}

// A completed plan already remembers its open steps and keyboard focus. Reuse its
// disclosure for the reply, keeping plans that need attention above the answer.
const openMetrics = new WeakSet();
function appendReplyDetails(wrap, plan, m) {
  const s = m.stats || {};
  const fold = plan._complete && m.finish === "stop" && m.answer && !m.limit &&
    (!m.status || m.status === "completed") && (!m.assessment?.state || m.assessment.state === "done") &&
    !["limited", "mixed"].includes(m.assessment?.confidence);
  const metrics = document.createElement("dl");
  const add = (label, value) => {
    metrics.append(Object.assign(document.createElement("dt"), {textContent: label}),
      Object.assign(document.createElement("dd"), {textContent: value}));
  };
  if (s.model) add("Model", s.model);
  if (s.completion) add("Output", s.completion + (s.completion === 1 ? " token" : " tokens"));
  if (s.tps) add("Speed", s.tps + " tok/s");
  if (Number.isFinite(s.elapsedMs)) add("Total time", (s.elapsedMs / 1000).toFixed(1) + " s");
  if (Number.isFinite(s.firstMs)) add("First output", s.firstMs + " ms");
  if (s.total) add("Context", s.total.toLocaleString() + (s.ctx ? " of " + s.ctx.toLocaleString() : "") + " tokens");
  if (s.autoReason) add("Reasoning", "Automatic");
  if (!fold && !metrics.childElementCount) return;
  const details = fold ? plan : document.createElement("details");
  details.classList.add("replyDetails");
  const summary = document.createElement("summary");
  summary.textContent = "Reply details";
  if (fold) {
    const heading = document.createElement("div");
    heading.className = "planHeading";
    heading.append(...plan.firstElementChild.childNodes);
    plan.firstElementChild.replaceWith(summary, heading);
  } else {
    details.append(summary);
    details.open = openMetrics.has(m);
    // A chat redraw can happen before the native toggle event.
    new MutationObserver(() => {
      if (details.open) openMetrics.add(m); else openMetrics.delete(m);
    }).observe(details, {attributes: true, attributeFilter: ["open"]});
  }
  if (metrics.childElementCount) details.append(metrics);
  wrap.append(details);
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
  const sql = document.createElement("details");
  sql.className = "more ranSql";
  b.append(plan, det, srch, ans, sql, dls, srcs);
  const acts = document.createElement("div");
  acts.className = "actions";
  const stats = document.createElement("span");
  stats.className = "stats";
  if (m.answer) acts.append(iconBtn("copy", "Copy", el => copyText(m.answer, el)));
  if (m.answer && window.speechSynthesis) {
    const read = btn("", () => toggleRead(m));
    read.className = "act";
    readButtons.set(m, read);
    updateReadButton(m);
    acts.append(read);
  }
  const last = !controller && !messageEdit && i === current.messages.length - 1;
  const runAction = last && m.runId && (["paused","interrupted"].includes(m.status) ? "resume" :
    m.status === "failed" ? "retry" : m.status === "waiting_approval" ? "approve" : null);
  const recovery = last && recoveryControls(m, runAction);
  if (last && !recovery) acts.appendChild(iconBtn("retry", "Retry", retry, "Generate a new answer"));
  if (!controller && m.answer) {
    const more = [
      { label: "Open in Canvas", run: () => openCanvas(i), title: "Edit a copy and preview files" },
      { label: "Branch into a new chat", run: () => branchChat(i), title: "Start a new chat through this answer" }];
    if (last && current.messages.slice(0, i).some(x => x.role === "assistant" && x.answer))
      more.push({ label: "Compare with an earlier answer", run: () => compareAnswers(i) });
    const button = iconBtn("more", "More", b => openMenu(b, more), "Canvas, branch and compare");
    button.setAttribute("aria-haspopup", "menu");
    acts.append(button);
  }
  if (last && !runAction && !m.recoveryIssue && (!recovery || !planningOn()) && (m.finish === "length" || m.finish === "stopped"))
    acts.appendChild(btn("Continue", () => continueLast(m), "Continue this reply"));
  addTime(acts, m);
  wrap.append(b, stats);
  if (recovery) wrap.append(recovery);
  wrap.append(acts);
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
    const found = sourcesOf(m);
    srch.innerHTML = "";
    for (const x of m.searches || []) {
      const d = document.createElement("div");
      const words = toolWords(x);
      const line = document.createElement("span");
      line.textContent = (x.status === "searching" ? words.running : x.status === "error" ? words.failed : words.done)(x);
      d.append(icon(x.status === "error" ? "warn" : words.icon), line);
      srch.appendChild(d);
    }
    srch.hidden = !srch.childElementCount || !!m.progress?.some(row => row.result !== undefined);
    const ran = [...new Set((m.searches || []).flatMap(x => x.sql || []))].join(";\n\n");     // in SQL mode
    sql.hidden = !ran || streaming;
    if (!sql.hidden && !sql.childElementCount) {
      sql.innerHTML = '<summary>SQL</summary><div class="md"></div>';
      renderMarkdown(sql.lastChild, fenced(ran, "sql"));
    }
    const made = (m.searches || []).flatMap(x => x.files || x.matches || []);
    dls.innerHTML = ""; dls.hidden = !made.length;
    for (const f of made) {  // generated files and explicit search results
      const a = document.createElement("a");
      a.href = f.url; a.download = f.name; a.className = "dl";
      a.title = `Download ${f.name}`;
      a.append(Object.assign(document.createElement("span"), { textContent: f.name }),
        Object.assign(document.createElement("small"), { textContent: fmtBytes(f.size) }));
      dls.appendChild(a);
    }
    srcs.innerHTML = ""; srcs.hidden = !found.length || streaming;
    for (const r of found) {
      const a = document.createElement("a");
      a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      passageLink(a, r);
      a.textContent = `[${r.n}] ${r.title}`; a.title = r.url;
      srcs.appendChild(a);
    }
    const linked = m.answer;
    if (m.answer) {
      if (streaming || formatted.get(m)?.text !== linked) {
        renderMarkdown(ans, linked, streaming);
        if (!streaming && usedSearch(m)) linkCitations(ans, found);
        if (streaming) formatted.delete(m);
        else formatted.set(m, { node: ans, text: linked });
      }
    }
    else {
      ans.textContent = streaming && isThinking && mode === "hide" ? "Thinking…" : "";
      if (streaming && !isThinking) ans.innerHTML = '<span class="typing" aria-hidden="true"><i></i><i></i><i></i></span>';
    }
    const reviewing = plan.classList.contains("needsReview");
    const statusInPlan = reviewing && m.status === "incomplete" ||
      !plan.hidden && (m.status === "interrupted" || m.status === "paused" && m.planId);
    const verification = Array.isArray(m.verification) ? m.verification : [];
    stats.textContent = streaming ? (m._draft ? "Draft, still being checked" : "") : [
      ...verification.filter(note => !reviewing || !m.assessment.notes?.includes(note)),
      m.stats?.repeated && "repeated ending detected",
      m.status && m.status !== "completed" && !statusInPlan && m.status.replaceAll("_", " "),
      m.finish === "error" && "incomplete reply",
      m.finish === "stopped" && "stopped",
      m.finish === "length" && "cut off at max tokens"
    ].filter(Boolean).join(" · ");
  };
  wrap._update(false, false);
  if (!current._generating || i !== current.messages.length - 1) appendReplyDetails(wrap, plan, m);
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
  if (canRetry) d.appendChild(btn("Retry", retry));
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
function fileText(f) { return usesPreview(f) ? f.preview : f.text; }
function fileTokens(f) { return usesPreview(f) ? f.previewTokens : f.tokens; }

function replyStatus(text = "", inPlan = false) {
  $("replyStatus").textContent = text;
  $("replyStatus").classList.toggle("inPlan", inPlan);
  $("replyStatus").hidden = !text;
}
function setBusy(busy) {
  if (!busy) { replyStatus(); taskProgress.clearDock(); }
  $("send").disabled = !busy && pendingFiles.some(f => f.loading);
  $("send").title = busy ? "Stop reply (Esc)" : "Send (Enter)";
  $("send").textContent = busy ? "Stop" : "Send";
  $("send").classList.toggle("primary", !busy);
}

let reading = null;
let readButtons = new WeakMap();
function updateReadButton(m) {
  const button = readButtons.get(m);
  if (!button) return;
  const playing = reading?.message === m, label = playing ? "Stop" : "Read";
  button.replaceChildren(icon(playing ? "stop" : "speaker"), label);
  button.setAttribute("aria-label", label);
  button.title = playing ? "Stop reading" : "Read aloud";
}
function stopReading() {
  if (!reading) return;
  const {message} = reading;
  reading = null;
  window.speechSynthesis.cancel();
  updateReadButton(message);
}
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
  const playing = reading?.message === m;
  stopReading();
  if (playing) return;
  const voice = synth.getVoices().find(v => v.voiceURI === $("voice").value);
  const chunks = speechChunks(speechText(m.answer || ""));
  if (!chunks.length) return;
  const session = reading = {message:m};
  updateReadButton(m);
  chunks.forEach((c, i) => {
    const u = new SpeechSynthesisUtterance(c);
    if (voice) { u.voice = voice; u.lang = voice.lang; }
    u.rate = parseFloat($("rate").value) || 1;
    if (i === chunks.length - 1) u.onend = u.onerror = () => {
      if (reading === session) { reading = null; updateReadButton(m); }
    };
    synth.speak(u);
  });
}
