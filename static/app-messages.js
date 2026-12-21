// The chat list in the sidebar, showing messages, reading replies aloud.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function renderSidebar() {
  const q = $("search").value.trim();
  const list = $("chatList");
  list.innerHTML = "";
  const shown = (searchHits || chats).slice().sort((a, b) => b.updated - a.updated).slice(0, 500);
  if (!shown.length) {
    const d = document.createElement("div");
    d.className = "no-chats"; d.textContent = q || searchHits ? "No matching chats." : "No saved chats yet.";
    list.appendChild(d); return;
  }
  for (const c of shown) {
    const row = document.createElement("div");
    row.className = "chat-item" + (current && c.id === current.id ? " active" : "");
    const t = document.createElement("span");
    t.className = "t"; t.textContent = c.title; t.title = c.title;
    if (!$("bulkChats").hidden) {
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
    const exp = btn("⤓", b => exportMenu(c, b), "Save as Markdown or PDF");
    exp.classList.add("export-btn");
    const star = btn(c.favorite ? "★" : "☆", () => organize([c.id], {favorite: !c.favorite}), "Favorite");
    star.className = "star";
    star.setAttribute("aria-label", "Favorite " + c.title);
    star.setAttribute("aria-pressed", String(!!c.favorite));
    if (c.folder) t.title += " · " + c.folder;
    row.append(star, t,
      exp,
      btn("✎", () => renameChat(c), "Rename"),
      btn("✕", () => deleteChat(c), "Delete"));
    row.onclick = e => { if (e.target.tagName !== "BUTTON") openChat(c); };
    list.appendChild(row);
  }
}
function closeSidebar() { $("sidebar").classList.remove("open"); $("scrim").classList.remove("open"); }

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
  if (controller) controller.abort();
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
  if (!c) {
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
}

async function renameChat(meta) {
  const t = prompt("Rename chat", meta.title);
  if (!t || !t.trim()) return;
  const c = loadedChats.get(meta.id) || await Chats.get(meta.id);
  c.title = meta.title = t.trim().slice(0, 80);
  c._dirty = true; rememberChat(c);
  const m = chats.find(x => x.id === c.id); if (m) m.title = c.title;
  try { await Chats.put(c); } catch (e) { organizationError(e.message); }
  renderSidebar();
}

async function deleteChat(meta) {
  if (!confirm(`Delete "${meta.title}"?`)) return;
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
    box.innerHTML = '<div class="empty">Send a message to start.</div>'; return;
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
  acts.appendChild(btn("Copy", el => copyText(m.text, el)));
  if (!controller && i === lastIndex("user")) acts.appendChild(btn("Edit", editLast, "Edit and resend"));
  if (!controller && i === current.messages.length - 1) acts.appendChild(btn("Retry", retry));
  wrap.append(b, acts);
  return wrap;
}

const reasoningState = new WeakMap();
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
  b.append(det, srch, ans, dls, srcs);
  const acts = document.createElement("div");
  acts.className = "actions";
  const stats = document.createElement("span");
  stats.className = "stats";
  addTime(acts, m);
  acts.append(stats,
    btn("Copy", el => copyText(m.answer, el)));
  if (window.speechSynthesis) acts.appendChild(btn(speakingMsg === m ? "Stop" : "Read", el => toggleRead(m, el), "Read aloud"));
  if (!controller && i === current.messages.length - 1) {
    if (m.finish === "length" || m.finish === "stopped")
      acts.appendChild(btn("Continue", () => continueLast(m), "Continue this reply"));
    acts.appendChild(btn("Retry", retry, "Generate a new answer"));
  }
  wrap.append(b, acts);
  wrap._update = (streaming, isThinking) => {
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
      const icon = x.kind === "docs" ? "📄" : "🔎", where = x.kind === "docs" ? "your documents" : "the web";
      const q = x.query ? `: ${x.query}` : "";
      if (x.kind === "tool")
        d.textContent = x.status === "searching" ? `🛠 Using ${x.tool}${q}…`
          : x.status === "error" ? `⚠ ${x.tool} failed${q}: ${x.error}` : `🛠 Used ${x.tool}${q}`;
      else
        d.textContent = x.status === "searching" ? `${icon} Searching ${where}: ${x.query}…`
          : x.status === "error" ? `⚠ Search failed (${x.query}): ${x.error}` : `${icon} Searched ${where}: ${x.query}`;
      srch.appendChild(d);
    }
    srch.hidden = !srch.childElementCount;
    const made = (m.searches || []).flatMap(x => x.files || []);
    dls.innerHTML = ""; dls.hidden = !made.length;
    for (const f of made) {  // files a tool made (Word, Excel, PowerPoint...): kept a few days
      const a = document.createElement("a");
      a.href = f.url; a.download = f.name; a.className = "dl";
      a.textContent = `⬇ ${f.name}`; a.title = `Download ${f.name} (${fmtBytes(f.size)})`;
      dls.appendChild(a);
    }
    srcs.innerHTML = ""; srcs.hidden = !found.length || streaming;
    for (const r of found) {
      const a = document.createElement("a");
      a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      a.textContent = `[${r.n}] ${r.title}`; a.title = r.url;
      srcs.appendChild(a);
    }
    const byN = Object.fromEntries(found.map(r => [r.n, r.url]));
    const linked = found.length ? (m.answer || "").replace(/\[(\d+)\](?!\()/g,
      (all, n) => byN[n] ? `[[${n}]](${byN[n]} "source ${n}")` : all) : m.answer;
    if (m.answer) {
      if (streaming || formatted.get(m)?.text !== linked) {
        renderMarkdown(ans, linked, streaming);
        ans.querySelectorAll('a[title^="source "]').forEach(a => a.classList.add("cite"));
        if (streaming) formatted.delete(m);
        else formatted.set(m, { node: ans, text: linked });
      }
    }
    else ans.textContent = streaming ? (isThinking ? (mode === "hide" ? "Thinking…" : "") : "…") : "";
    stats.textContent = streaming ? "" : statsText(m.stats) +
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

function memoryNote(mem) {
  const d = document.createElement("details");
  d.className = "memory";
  d.innerHTML = "<summary>Earlier messages were summarized for the model (context was getting full) ▸</summary><div></div>";
  d.querySelector("div").textContent = mem.text;
  return d;
}

// ---- long-chat memory: summarize old messages when the context gets ~75% full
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
  const tools = (web || docsOn || toolsOn) ? Math.min(1536, ctx / 8) : 0;
  return Math.floor(ctx - Math.min(ctx / 2, Math.max(ctx / 4, answer + tools)));
}

async function ensureMemory(chat, signal) {
  if (!info.ctx || contextEstimate(chat) <= promptBudget(info.ctx)) return;
  const from = chat.memory ? chat.memory.upto : 0;
  let cut = chat.messages.length - 3;           // keep the newest messages as they are
  while (cut > from && chat.messages[cut].role !== "user") cut--;
  if (cut - from < 2) return;                   // nothing old enough to summarize
  const status = document.createElement("div");
  status.className = "memory"; status.textContent = "Summarizing earlier messages to free up context…";
  if (chat === current) { $("messages").appendChild(status); scrollDown(); }
  const budget = Math.floor(info.ctx * 0.5 * 3.5);  // characters of old chat the summarizer may read
  let transcript = chat.messages.slice(from, cut).map(m => {
    if (m.role === "user") {
      const files = (m.files || []).map(f => `[file ${f.name}]: ${(fileText(f) || "").slice(0, 1500)}`).join("\n");
      return "User: " + (files ? files + "\n" : "") + (m.images && m.images.length ? "[image] " : "") + (m.text || "");
    }
    return "Assistant: " + (m.answer || "").slice(0, 3000);
  }).join("\n\n");
  if (transcript.length > budget) transcript = "…" + transcript.slice(-budget);
  const prompt = (chat.memory ? "Summary so far:\n" + chat.memory.text + "\n\nNewer messages:\n" : "") + transcript +
    "\n\nWrite a compact summary of the conversation above so it can be continued without it. " +
    "Preserve exact names, numbers, constraints, decisions and goals. Latest corrections supersede older claims. Keep code or " +
    "file details that still matter, and open questions. At most 250 words. Output only the summary.";
  let text;
  try {
    const r = await fetch("/v1/chat/completions", { method: "POST", signal, headers: { ...headers(), "X-Purpose": "summary" }, body: JSON.stringify({
      messages: [{ role: "system", content: "You write compact, factual summaries of conversations." },
                 { role: "user", content: prompt }],
      max_tokens: 900, temperature: 0.3, chat_template_kwargs: { enable_thinking: false } }) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    text = splitThink(j.choices[0].message.content || "").answer.trim();
    if (!text) throw new Error("empty summary");
  } catch (e) {
    if (signal.aborted) { status.remove(); return; }
    text = (chat.memory ? chat.memory.text + "\n" : "") + "(Some earlier messages were left out to save space.)";
  }
  chat.memory = { upto: cut, text, at: Date.now() };
  status.remove();
  await save(chat);
}

function showError(text, canRetry) {
  const d = document.createElement("div");
  d.className = "error";
  d.textContent = "Error: " + text;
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

// What the model gets of an attached file: a big spreadsheet's first rows (preview) while analyze_table
// can read the whole file, else the whole text.
function usesPreview(f) { return !!f.preview && (f.previewOnly || tableToolOn()); }
function fileText(f) { return usesPreview(f) ? f.preview : f.text; }
function fileTokens(f) { return usesPreview(f) ? f.previewTokens : f.tokens; }

function apiMessages() {
  const out = [];
  let sys = chatSystem(current);
  const mem = current.memory;
  if (mem) sys = (sys ? sys + "\n\n" : "") +
    "Summary of the earlier part of this conversation (those messages are no longer shown to you):\n" + mem.text;
  if (sys) out.push({ role: "system", content: sys });
  for (const [i, m] of current.messages.entries()) {
    if (mem && i < mem.upto) continue;
    if (m.role === "user") {
      const text = (m.files || []).map(f => `<file name="${f.name}">\n${fileText(f)}\n</file>`)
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
function toggleRead(m, el) {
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
