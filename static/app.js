// The chat page's script (static/index.html loads it after the page markup).
"use strict";
const $ = id => document.getElementById(id);
const store = {
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};
const uid = () => (crypto.randomUUID ? crypto.randomUUID()
                   : Date.now().toString(36) + Math.random().toString(36).slice(2));
const MAX_IMAGES = 4;

// ================================================================ storage
// Chats are saved on the server under the signed-in account.
const serialize = c => JSON.stringify(c, (k, v) => (k.startsWith("_") ? undefined : v));
const Chats = {
  async list(q) { return (await api("/api/chats" + (q ? "?q=" + encodeURIComponent(q) : ""))).chats; },
  async get(id) { return await api("/api/chats/" + encodeURIComponent(id)); },
  put(c) {  // saves in order, even when several saves overlap
    c._saving = (c._saving || Promise.resolve()).catch(() => {}).then(() =>
      api("/api/chats/" + encodeURIComponent(c.id), { method: "PUT", body: serialize(c) }));
    return c._saving;
  },
  async del(id) { await api("/api/chats/" + encodeURIComponent(id), { method: "DELETE" }); },
};

// Chats from before accounts lived in this browser: move them into this account once.
async function importBrowserChats() {
  if (!window.indexedDB) return 0;
  const old = await new Promise(res => {
    try {
      const r = indexedDB.open("llm-chat", 1);
      r.onupgradeneeded = () => r.result.createObjectStore("chats", { keyPath: "id" });
      r.onsuccess = () => {
        try {
          const q = r.result.transaction("chats", "readonly").objectStore("chats").getAll();
          q.onsuccess = () => { r.result.close(); res(q.result || []); };
          q.onerror = () => { r.result.close(); res([]); };
        } catch { r.result.close(); res([]); }
      };
      r.onerror = () => res([]);
    } catch { res([]); }
  });
  let n = 0;
  for (const c of old) { try { await Chats.put(c); n++; } catch {} }
  if (n === old.length) { try { indexedDB.deleteDatabase("llm-chat"); } catch {} }
  return n;
}

// ================================================================ state
let chats = [];          // this account's chats: {id, title, updated, assistantId}
const loadedChats = new Map();  // full chats fetched so far
let searchHits = null;   // server search results while searching
let me = null;           // {user: {username, role, limits}, local, usage_today}
const isAdmin = () => !!(me && me.user.role === "admin");
const lim = () => (me && me.user.role !== "admin" && me.user.limits) || {};
let current = null;      // the open chat {id, title, updated, messages}
let controller = null;   // AbortController while generating
let pendingImages = [];  // data URLs waiting to be sent
let pendingFiles = [];   // {name, text, tokens} documents waiting to be sent
let info = { vision: false, ctx: null, model: "" };
let thinking = store.get("llm_thinking", "off") === "on";
let web = store.get("llm_web", "off") === "on";
let summarizing = false;

const DEFAULT_ASSISTANTS = [
  { id: "default", name: "Default", system: "", temp: 0.7, thinking: false, web: false, builtin: true },
  { id: "coder", name: "Coder", temp: 0.2, thinking: true, web: false,
    system: "You are an expert programmer. Give correct, complete, runnable code with short explanations. Point out bugs and edge cases. Ask for details only when they are really needed." },
  { id: "translator", name: "Translator", temp: 0.2, thinking: false, web: false,
    system: "You are a professional translator. Translate the user's text. If no target language is given, translate into English, or into the user's language if the text is already English. Keep the tone and formatting. Output only the translation." },
  { id: "researcher", name: "Researcher", temp: 0.4, thinking: false, web: true,
    system: "You answer questions accurately and concisely. Search the web for anything current or specific, compare sources, and cite them. Say clearly when you are not sure." },
];
let assistants;
try { assistants = JSON.parse(store.get("llm_assistants", "")); } catch { assistants = null; }
if (!Array.isArray(assistants) || !assistants.length) assistants = DEFAULT_ASSISTANTS.map(a => ({ ...a }));
const getAssistant = id => assistants.find(a => a.id === id) || assistants.find(a => a.id === "default") || DEFAULT_ASSISTANTS[0];
const saveAssistants = () => store.set("llm_assistants", JSON.stringify(assistants));

for (const id of ["system", "temperature", "maxTokens", "apiKey", "reasoning"]) {
  $(id).value = store.get("llm_" + id, $(id).value);
  $(id).addEventListener("change", () => { store.set("llm_" + id, $(id).value); if (id === "reasoning") renderMessages(); });
}

// ================================================================ helpers
function headers() {
  const h = { "Content-Type": "application/json" };
  if ($("apiKey").value) h["Authorization"] = "Bearer " + $("apiKey").value;
  return h;
}

function splitThink(text) {
  let t = text.replace(/^\s+/, ""), reasoning = null;
  const add = r => { reasoning = reasoning ? (r ? reasoning + "\n\n" + r : reasoning) : r; };
  while (t.startsWith("<think>")) {  // with web search there can be one block per round
    const end = t.indexOf("</think>");
    if (end === -1) { add(t.slice(7)); return { reasoning, answer: "", thinking: true }; }
    add(t.slice(7, end).trim());
    t = t.slice(end + 8).replace(/^\s+/, "");
  }
  return { reasoning, answer: reasoning === null ? text : t, thinking: false };
}

const hasMd = () => window.marked && window.DOMPurify;
function renderMarkdown(el, text) {
  if (!hasMd()) { el.textContent = text; el.style.whiteSpace = "pre-wrap"; return; }
  el.innerHTML = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }));
  el.querySelectorAll("a").forEach(a => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
  el.querySelectorAll("pre code").forEach(code => {
    if (window.hljs) { try { hljs.highlightElement(code); } catch {} }
    const b = document.createElement("button");
    b.type = "button"; b.className = "copy-code"; b.textContent = "Copy";
    b.onclick = () => copyText(code.innerText, b);
    code.parentElement.appendChild(b);
  });
}

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); }
  catch {  // http on a LAN address has no clipboard API
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch {}
    ta.remove();
  }
  if (btn) { const old = btn.textContent; btn.textContent = "Copied"; setTimeout(() => btn.textContent = old, 1200); }
}

const fmtK = n => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "K" : String(n);
function statsText(s) {
  if (!s) return "";
  const parts = [];
  if (s.tps) parts.push(s.tps + " tok/s");
  if (s.completion) parts.push(s.completion + " tokens");
  return parts.join(" · ");
}
function updateMeter(s) {
  const m = $("meter");
  if (!s) { m.textContent = ""; m.classList.remove("warn"); return; }
  const parts = [];
  if (s.total && info.ctx) parts.push(`${fmtK(s.total)}/${fmtK(info.ctx)} context`);
  if (s.tps) parts.push(s.tps + " tok/s");
  m.textContent = parts.join(" · ");
  m.classList.toggle("warn", !!(s.total && info.ctx && s.total / info.ctx > 0.8));
  m.title = m.classList.contains("warn")
    ? "Context is over 80% full: start a new chat soon, or older messages may be cut off"
    : "Context used by the last reply, and generation speed";
}
function scrollDown() { $("chat").scrollTop = $("chat").scrollHeight; }
function btn(label, fn, title) {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = label; if (title) b.title = title;
  b.onclick = () => fn(b); return b;
}

// ================================================================ server info
async function loadInfo() {
  try {
    const hr = await fetch("/health");
    if (needSignIn(hr)) return;
    const j = await hr.json();
    info.local = j.local;
    info = { ...info, vision: !!j.vision, ctx: j.ctx, model: j.model };
    if (j.status === "loading") {
      $("model").textContent = j.model + " (loading model, please wait…)";
      setTimeout(loadInfo, 2000);
    } else if (j.status === "error") {
      $("model").textContent = j.model + " (failed to load, see logs)";
      showError("Model failed to load: " + (j.error || "unknown error"));
    } else {
      $("model").textContent = j.model;
    }
  } catch {
    $("model").textContent = "server not reachable, retrying…";
    setTimeout(loadInfo, 3000);
  }
}

// ================================================================ sidebar
function renderSidebar() {
  const q = $("search").value.trim();
  const list = $("chatList");
  list.innerHTML = "";
  const shown = (q && searchHits ? searchHits : chats).slice().sort((a, b) => b.updated - a.updated);
  if (!shown.length) {
    const d = document.createElement("div");
    d.className = "no-chats"; d.textContent = q ? "No matching chats." : "No saved chats yet.";
    list.appendChild(d); return;
  }
  for (const c of shown) {
    const row = document.createElement("div");
    row.className = "chat-item" + (current && c.id === current.id ? " active" : "");
    const t = document.createElement("span");
    t.className = "t"; t.textContent = c.title; t.title = c.title;
    row.append(t,
      btn("✎", () => renameChat(c), "Rename"),
      btn("✕", () => deleteChat(c), "Delete"));
    row.onclick = e => { if (e.target.tagName !== "BUTTON") openChat(c); };
    list.appendChild(row);
  }
}
let searchTimer = null;
function onSearch() {
  clearTimeout(searchTimer);
  const q = $("search").value.trim();
  if (!q) { searchHits = null; renderSidebar(); return; }
  searchTimer = setTimeout(async () => {
    try { searchHits = await Chats.list(q); } catch { searchHits = []; }
    renderSidebar();
  }, 250);
}

function closeSidebar() { $("sidebar").classList.remove("open"); $("scrim").classList.remove("open"); }

async function save(chat = current) {
  if (!chat || !chat.messages.length) return;
  chat.updated = Date.now();
  loadedChats.set(chat.id, chat);
  const meta = { id: chat.id, title: chat.title, updated: chat.updated, assistantId: chat.assistantId };
  const i = chats.findIndex(c => c.id === chat.id);
  if (i >= 0) chats[i] = meta; else chats.push(meta);
  if (chat === current) store.set("llm_open", chat.id);
  renderSidebar();
  try { await Chats.put(chat); }
  catch (e) { showError("Could not save this chat: " + e.message); }
}

function newChat() {
  if (controller) controller.abort();
  current = { id: uid(), title: "New chat", updated: Date.now(), messages: [],
              assistantId: store.get("llm_assistant", "default") };
  showAssistant();
  pendingImages = []; pendingFiles = []; renderAttachments();
  renderMessages(); renderSidebar(); updateMeter(null); closeSidebar();
  $("input").focus();
}

async function openChat(meta) {
  if (controller) controller.abort();
  let c = loadedChats.get(meta.id);
  if (!c) {
    try { c = await Chats.get(meta.id); }
    catch (e) { showError("Couldn't open this chat: " + e.message); return; }
    c.messages = c.messages || [];
    loadedChats.set(c.id, c);
  }
  current = c; store.set("llm_open", c.id);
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
  loadedChats.set(c.id, c);
  const m = chats.find(x => x.id === c.id); if (m) m.title = c.title;
  await Chats.put(c);
  renderSidebar();
}

async function deleteChat(meta) {
  if (!confirm(`Delete "${meta.title}"?`)) return;
  await Chats.del(meta.id);
  chats = chats.filter(x => x.id !== meta.id);
  if (searchHits) searchHits = searchHits.filter(x => x.id !== meta.id);
  loadedChats.delete(meta.id);
  if (current && current.id === meta.id) newChat(); else renderSidebar();
}

// ================================================================ messages
function lastIndex(role) {
  for (let i = current.messages.length - 1; i >= 0; i--) if (current.messages[i].role === role) return i;
  return -1;
}

function renderMessages() {
  const box = $("messages");
  box.innerHTML = "";
  if (!current || !current.messages.length) {
    box.innerHTML = '<div class="empty">Send a message to start.</div>'; return;
  }
  current.messages.forEach((m, i) => {
    if (current.memory && i === current.memory.upto) box.appendChild(memoryNote(current.memory));
    box.appendChild(m.role === "user" ? userBubble(m, i) : assistantBubble(m, i));
  });
  scrollDown();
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
  acts.appendChild(btn("Copy", el => copyText(m.text, el)));
  if (!controller && i === lastIndex("user")) acts.appendChild(btn("Edit", editLast, "Edit and resend"));
  wrap.append(b, acts);
  return wrap;
}

function assistantBubble(m, i) {
  const wrap = document.createElement("div");
  wrap.className = "msg assistant";
  const b = document.createElement("div");
  b.className = "bubble";
  const det = document.createElement("details");
  det.className = "reasoning";
  det.innerHTML = "<summary></summary><div></div>";
  const ans = document.createElement("div");
  ans.className = "md";
  const srch = document.createElement("div"); srch.className = "searches";
  const srcs = document.createElement("div"); srcs.className = "sources";
  const dls = document.createElement("div"); dls.className = "downloads";
  b.append(det, srch, ans, dls, srcs);
  const acts = document.createElement("div");
  acts.className = "actions";
  const stats = document.createElement("span");
  stats.className = "stats";
  acts.append(stats,
    btn("Copy", el => copyText(m.answer, el)));
  if (window.speechSynthesis) acts.appendChild(btn(speakingMsg === m ? "Stop" : "Read", el => toggleRead(m, el), "Read aloud"));
  if (!controller && i === current.messages.length - 1) {
    if (m.finish === "length")
      acts.appendChild(btn("Continue", () => continueLast(m), "The answer hit the max-token limit; keep going"));
    acts.appendChild(btn("Retry", retry, "Generate a new answer"));
  }
  wrap.append(b, acts);
  wrap._update = (streaming, isThinking) => {
    const mode = $("reasoning").value;
    det.hidden = !(m.reasoning && mode !== "hide");
    if (!det.hidden) {
      det.querySelector("summary").textContent = isThinking ? "Thinking…" : "Reasoning";
      det.querySelector("div").textContent = m.reasoning;
      if (!det.dataset.init) { det.open = mode === "show"; det.dataset.init = "1"; }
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
      renderMarkdown(ans, linked);
      ans.querySelectorAll('a[title^="source "]').forEach(a => a.classList.add("cite"));
    }
    else ans.textContent = streaming ? (isThinking ? (mode === "hide" ? "Thinking…" : "") : "…") : "";
    stats.textContent = streaming ? "" : statsText(m.stats) +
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
    return (m.text || "").length + (m.files || []).reduce((a, f) => a + (f.text || "").length, 0) +
           (m.images || []).length * 2100;  // an image costs very roughly 600 tokens
  return (m.answer || "").length;
}
function contextEstimate(chat) {
  const from = chat.memory ? chat.memory.upto : 0;
  return estTok(chatSystem(chat).length + (chat.memory ? chat.memory.text.length : 0) +
                chat.messages.slice(from).reduce((a, m) => a + msgChars(m), 0)) + 300;
}

async function ensureMemory(chat) {
  if (!info.ctx || contextEstimate(chat) <= info.ctx * 0.75) return;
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
      const files = (m.files || []).map(f => `[file ${f.name}]: ${(f.text || "").slice(0, 1500)}`).join("\n");
      return "User: " + (files ? files + "\n" : "") + (m.images && m.images.length ? "[image] " : "") + (m.text || "");
    }
    return "Assistant: " + (m.answer || "").slice(0, 3000);
  }).join("\n\n");
  if (transcript.length > budget) transcript = "…" + transcript.slice(-budget);
  const prompt = (chat.memory ? "Summary so far:\n" + chat.memory.text + "\n\nNewer messages:\n" : "") + transcript +
    "\n\nWrite a compact summary of the conversation above so it can be continued without it. " +
    "Keep important facts, names, numbers, decisions, the user's goals and preferences, code or " +
    "file details that still matter, and open questions. At most 250 words. Output only the summary.";
  let text;
  try {
    const r = await fetch("/v1/chat/completions", { method: "POST", headers: { ...headers(), "X-Purpose": "summary" }, body: JSON.stringify({
      messages: [{ role: "system", content: "You write compact, factual summaries of conversations." },
                 { role: "user", content: prompt }],
      max_tokens: 900, temperature: 0.3, chat_template_kwargs: { enable_thinking: false } }) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    text = splitThink(j.choices[0].message.content || "").answer.trim();
    if (!text) throw new Error("empty summary");
  } catch (e) {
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
      const text = (m.files || []).map(f => `<file name="${f.name}">\n${f.text}\n</file>`)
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

function setBusy(busy) {
  $("send").textContent = busy ? "Stop" : "Send";
  $("send").classList.toggle("primary", !busy);
}

// ================================================================ generation
// cont: an assistant message to continue (it was cut off at max tokens).
async function generate(cont = null, maxOverride = null) {
  const chat = current;  // the reply belongs to this chat even if you switch away
  const messages = apiMessages();  // when continuing, ends with the partial answer
  const m = cont || { role: "assistant", answer: "", reasoning: null, stats: null };
  const base = cont ? { answer: m.answer, completion: (m.stats && m.stats.completion) || 0 } : null;
  if (!cont) chat.messages.push(m);
  controller = new AbortController();
  setBusy(true);
  renderMessages();
  const el = $("messages").lastElementChild;
  let raw = "", t0 = 0, pieces = 0, usage = null, tps = null, failed = null, timer = null, finish = null;
  const apply = () => {
    const p = splitThink(raw);
    if (base) m.answer = base.answer + p.answer;  // any new reasoning is dropped
    else { m.reasoning = p.reasoning; m.answer = p.answer; }
    return p;
  };
  const paint = () => {
    timer = null;
    const p = apply();
    if (chat === current) { el._update(true, p.thinking); scrollDown(); }
  };
  paint();
  try {
    const r = await fetch("/v1/chat/completions", {
      method: "POST", headers: headers(), signal: controller.signal,
      body: JSON.stringify({
        messages, stream: true,
        temperature: chatTemp(chat),
        web_search: web && !cont,
        knowledge_base: docsOn && !cont ? (docsCols && docsCols.length ? docsCols : true) : false,
        server_tools: toolsOn && !cont && myTools.length ? toolsPicked() : false,
        timezone: userZone(),
        file_ids: chatFileIds(chat),
        max_tokens: maxOverride || parseInt($("maxTokens").value) || 4096,
        chat_template_kwargs: { enable_thinking: cont ? false : thinking },
      }),
    });
    if (needSignIn(r)) return;
    if (!r.ok) {
      let msg = r.status + " " + r.statusText;
      try { msg = (await r.json()).detail || msg; } catch {}
      throw new Error(msg);
    }
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const data = line.slice(6).trim();
        if (data === "[DONE]") continue;
        const j = JSON.parse(data);
        if (j.error) throw new Error(j.error.message);
        if (j.usage) usage = j.usage;
        if (j.tokens_per_second) tps = j.tokens_per_second;
        if (j.choices?.[0]?.finish_reason) finish = j.choices[0].finish_reason;
        if (j.search) {  // the model is searching the web
          m.searches = m.searches || [];
          const sIdx = m.searches.findIndex(x => x.query === j.search.query && x.tool === j.search.tool && x.status === "searching");
          if (sIdx >= 0) m.searches[sIdx] = j.search; else m.searches.push(j.search);
          if (!timer) timer = setTimeout(paint, 30);
        }
        const piece = j.choices?.[0]?.delta?.content;
        if (piece) {
          if (!t0) t0 = performance.now();
          pieces++; raw += piece;
          if (!timer) timer = setTimeout(paint, 60);
        }
      }
    }
  } catch (e) {
    if (e.name !== "AbortError") failed = e.message;
  } finally {
    clearTimeout(timer);
    apply();
    const secs = t0 ? (performance.now() - t0) / 1000 : 0;
    if (raw) {
      m.finish = finish || (failed ? "error" : "stop");
      m.stats = {
        tps: tps || (secs > 0.3 ? +(pieces / secs).toFixed(1) : null),
        completion: ((usage && usage.completion_tokens) || pieces || 0) + (base ? base.completion : 0) || null,
        total: (usage && usage.total_tokens) || null,
      };
    }
    if (!raw && !base) chat.messages.splice(chat.messages.indexOf(m), 1);  // drop an empty reply
    controller = null;
    // Draw the finished reply before Send comes back, so the button never says "done"
    // while the last pieces are still unformatted (saving can take a moment).
    if (chat === current) {
      renderMessages();
      if (raw) updateMeter(m.stats);
      if (raw && !failed && $("autoRead").checked && m.answer) toggleRead(m, null);
      if (failed) showError(failed, true);
      $("input").focus();
    }
    setBusy(false);
    await save(chat);
  }
}

function sendMessage() {
  const text = $("input").value.trim();
  if (!text && !pendingImages.length && !pendingFiles.length) return;
  if (!current) newChat();
  current.messages.push({ role: "user", text, images: pendingImages.slice(), files: pendingFiles.slice() });
  if (current.title === "New chat")
    current.title = (text || (pendingFiles[0] && pendingFiles[0].name) || "Image").replace(/\s+/g, " ").slice(0, 48);
  pendingImages = []; pendingFiles = []; renderAttachments();
  $("input").value = ""; autoGrow();
  renderMessages();
  save();
  summarizing = true; setBusy(true); $("send").disabled = true;
  ensureMemory(current).finally(() => {
    summarizing = false; $("send").disabled = false;
    generate();
  });
}

function continueLast(m) {
  if (controller) return;
  if (!m.answer) {
    // Cut off while still thinking: there's no answer to continue, so try again with more room.
    const more = Math.min((parseInt($("maxTokens").value) || 4096) * 2, 32768);
    current.messages.pop();
    generate(null, more);
    return;
  }
  generate(m);
}

function retry() {
  if (controller) return;
  if (current.messages.length && current.messages[current.messages.length - 1].role === "assistant") current.messages.pop();
  generate();
}

function editLast() {
  if (controller) return;
  const i = lastIndex("user");
  if (i < 0) return;
  const m = current.messages[i];
  current.messages.splice(i);
  if (current.memory && current.memory.upto >= i) delete current.memory;  // summary covered edited part
  $("input").value = m.text; autoGrow();
  pendingImages = (m.images || []).slice(); pendingFiles = (m.files || []).slice(); renderAttachments();
  renderMessages(); save();
  $("input").focus();
}

// ================================================================ images
function resizeImage(file, max = 1280) {
  return new Promise((res, rej) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const s = Math.min(1, max / Math.max(img.width, img.height));
      const c = document.createElement("canvas");
      c.width = Math.round(img.width * s); c.height = Math.round(img.height * s);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      res(c.toDataURL("image/jpeg", 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); rej(new Error("Could not read image")); };
    img.src = url;
  });
}

async function addFiles(files) {
  const imgs = files.filter(f => f.type.startsWith("image/"));
  const docs = files.filter(f => !f.type.startsWith("image/"));
  if (imgs.length) await addImages(imgs);
  for (const f of docs) await addDocument(f);
}

async function addDocument(f) {
  const chip = { name: f.name, text: null, tokens: 0, loading: true };
  pendingFiles.push(chip); renderAttachments();
  try {
    const fd = new FormData();
    fd.append("file", f);
    fd.append("keep", "true");  // the server keeps the original a few days, for tools (analyze_table)
    const h = headers(); delete h["Content-Type"];
    const r = await fetch("/v1/files/extract", { method: "POST", headers: h, body: fd });
    if (needSignIn(r)) return;
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || r.statusText);
    const limit = info.ctx || 8192;
    if (j.tokens_estimate > limit * 0.9) {
      throw new Error(`${f.name} is about ${fmtK(j.tokens_estimate)} tokens, more than the model's ` +
                      `${fmtK(limit)} context. Try a shorter file or a section of it.`);
    }
    Object.assign(chip, { text: j.text, tokens: j.tokens_estimate, truncated: j.truncated, loading: false });
    if (j.id) chip.id = j.id;
  } catch (e) {
    pendingFiles = pendingFiles.filter(x => x !== chip);
    showError("Couldn't read " + f.name + ": " + e.message);
  }
  renderAttachments();
}

function fileChip(f, onRemove) {
  const c = document.createElement("span");
  c.className = "chip";
  const n = document.createElement("span"); n.className = "n"; n.textContent = "📄 " + f.name; n.title = f.name;
  const k = document.createElement("span"); k.className = "k";
  k.textContent = f.loading ? "reading…" : "~" + fmtK(f.tokens) + " tokens";
  c.append(n, k);
  if (onRemove) c.appendChild(btn("×", onRemove, "Remove"));
  return c;
}

async function addImages(files) {
  if (!info.vision) { showError("This model can't read images (no vision file loaded)."); return; }
  for (const f of files) {
    if (!f.type.startsWith("image/")) continue;
    if (pendingImages.length >= MAX_IMAGES) { showError(`Up to ${MAX_IMAGES} images per message.`); break; }
    try { pendingImages.push(await resizeImage(f)); } catch (e) { showError(e.message); }
  }
  renderAttachments();
}

function renderAttachments() {
  const box = $("attachments");
  box.innerHTML = "";
  pendingImages.forEach((src, i) => {
    const d = document.createElement("div");
    d.className = "att";
    const im = document.createElement("img");
    im.src = src; im.alt = "image to send";
    d.append(im, btn("×", () => { pendingImages.splice(i, 1); renderAttachments(); }, "Remove"));
    box.appendChild(d);
  });
  pendingFiles.forEach(f => box.appendChild(fileChip(f, () => {
    pendingFiles = pendingFiles.filter(x => x !== f); renderAttachments(); })));
  const tok = pendingFiles.reduce((a, f) => a + (f.tokens || 0), 0);
  if (info.ctx && tok > info.ctx * 0.6) {
    const n = document.createElement("div"); n.className = "att-note";
    n.textContent = `Attached files use about ${fmtK(tok)} of ${fmtK(info.ctx)} context tokens; long chats may get cut off.`;
    box.appendChild(n);
  }
  box.classList.toggle("has", pendingImages.length + pendingFiles.length > 0);
  $("send").disabled = pendingFiles.some(f => f.loading);
}

function view(src) { $("viewer").querySelector("img").src = src; $("viewer").classList.add("open"); }

// ================================================================ events
function autoGrow() {
  const t = $("input");
  t.style.height = "46px";
  t.style.height = Math.min(t.scrollHeight + 2, 220) + "px";
}

$("form").addEventListener("submit", e => {
  e.preventDefault();
  if (summarizing) return;
  if (controller) { controller.abort(); return; }
  sendMessage();
});
$("input").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("form").requestSubmit(); }
});
$("input").addEventListener("input", autoGrow);
$("input").addEventListener("paste", e => {
  const files = [...(e.clipboardData?.files || [])];
  if (files.length) { e.preventDefault(); addFiles(files); }
});
$("attachBtn").onclick = () => $("fileInput").click();
$("fileInput").onchange = () => { addFiles([...$("fileInput").files]); $("fileInput").value = ""; };
const chatEl = $("chat");
chatEl.addEventListener("dragover", e => { e.preventDefault(); chatEl.classList.add("drag"); });
chatEl.addEventListener("dragleave", () => chatEl.classList.remove("drag"));
chatEl.addEventListener("drop", e => {
  chatEl.classList.remove("drag");
  e.preventDefault(); addFiles([...e.dataTransfer.files]);
});
$("viewer").onclick = () => $("viewer").classList.remove("open");
$("newChat").onclick = newChat;
$("search").oninput = onSearch;
$("menuBtn").onclick = () => { $("sidebar").classList.add("open"); $("scrim").classList.add("open"); };
$("scrim").onclick = closeSidebar;
$("toggleSettings").onclick = () => {
  $("settings").classList.toggle("open");
  if ($("settings").classList.contains("open")) { loadMe().then(renderAccount); loadPhone(); if (isAdmin()) loadSearchSettings(); }
};

async function loadPhone() {
  const box = $("phone");
  box.innerHTML = '<div class="txt">Checking phone access…</div>';
  let j;
  if (!isAdmin()) { box.innerHTML = ""; return; }
  try { j = await api("/api/remote"); } catch { box.innerHTML = ""; return; }
  box.innerHTML = "";
  const txt = document.createElement("div"); txt.className = "txt";
  const line = (html) => { const d = document.createElement("div"); d.innerHTML = html; txt.appendChild(d); };
  if (!j.this_device_local) { box.innerHTML = ""; return; }
  line("<strong>Phone access</strong>");
  if (j.enabled && j.url) {
    if (window.qrcode) {
      const qr = qrcode(0, "M"); qr.addData(j.url); qr.make();
      const q = document.createElement("div"); q.className = "qr"; q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2 });
      box.appendChild(q);
    }
    const a = document.createElement("a"); a.href = j.url; a.textContent = j.url; a.target = "_blank";
    txt.appendChild(a);
    line("1. Install <strong>Tailscale</strong> on your phone and sign in with the same account as this PC.");
    line("2. Scan the code or open the link, then sign in (as <code>admin</code>, or with a member account from Users).");
    if (!j.password_set) line('<span style="color:var(--warn)">No password is set yet: use <code>Set password</code> in the Start menu.</span>');
  } else if (!j.installed) {
    line("Not set up. On this PC, run <code>Enable phone access</code> from the Start menu (LLM Server folder).");
  } else {
    line("Tailscale is installed but this server isn't shared yet. Run <code>Enable phone access</code> from the Start menu.");
  }
  box.appendChild(txt);
}

function showWeb() {
  $("web").innerHTML = 'Web<span class="st">: ' + (web ? "On" : "Off") + "</span>";
  $("web").setAttribute("aria-pressed", String(web));
}
$("web").onclick = () => { web = !web; store.set("llm_web", web ? "on" : "off"); showWeb(); };

function showAssistant() {
  const sel = $("assistant");
  sel.innerHTML = "";
  for (const a of assistants) sel.appendChild(new Option(a.name, a.id));
  sel.appendChild(new Option("Manage assistants…", "__manage"));
  sel.value = getAssistant(current && current.assistantId).id;
}
$("assistant").onchange = () => {
  const v = $("assistant").value;
  if (v === "__manage") { showAssistant(); openAssistants(); return; }
  const a = getAssistant(v);
  current.assistantId = a.id;
  store.set("llm_assistant", a.id);
  thinking = !!a.thinking; web = !!a.web;            // the assistant's defaults
  if (me && !isAdmin()) { thinking = thinking && lim().thinking; web = web && lim().web; }
  store.set("llm_thinking", thinking ? "on" : "off"); store.set("llm_web", web ? "on" : "off");
  showThinking(); showWeb();
  if (current.messages.length) save();
};

let editing = null;
function openAssistants() { $("assistants").classList.add("open"); renderAssistants(); $("aform").hidden = true; }
function renderAssistants() {
  const box = $("alist"); box.innerHTML = "";
  for (const a of assistants) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = a.name;
    const d = document.createElement("span"); d.className = "sz";
    d.textContent = a.builtin ? "uses Settings" : [a.thinking && "Thinking", a.web && "Web", "temp " + a.temp].filter(Boolean).join(" · ");
    row.append(n, d);
    if (!a.builtin) row.appendChild(btn("Edit", () => editAssistant(a)));
    box.appendChild(row);
  }
}
function editAssistant(a) {
  editing = a;
  $("aform").hidden = false;
  $("aName").value = a ? a.name : ""; $("aSystem").value = a ? a.system : "";
  $("aTemp").value = a ? a.temp : 0.7; $("aThink").checked = !!(a && a.thinking); $("aWeb").checked = !!(a && a.web);
  $("aDelete").hidden = !a;
  $("aName").focus();
}
$("aNew").onclick = () => editAssistant(null);
$("aform").onsubmit = e => {
  e.preventDefault();
  const data = { name: $("aName").value.trim() || "Assistant", system: $("aSystem").value.trim(),
                 temp: Math.min(2, Math.max(0, parseFloat($("aTemp").value) || 0)),
                 thinking: $("aThink").checked, web: $("aWeb").checked };
  if (editing) Object.assign(editing, data); else assistants.push({ id: uid(), ...data });
  saveAssistants(); renderAssistants(); showAssistant(); $("aform").hidden = true;
};
$("aDelete").onclick = () => {
  if (!editing || !confirm(`Delete the assistant "${editing.name}"? Chats using it switch to Default.`)) return;
  assistants = assistants.filter(a => a !== editing);
  saveAssistants(); renderAssistants(); showAssistant(); $("aform").hidden = true;
};
$("assistantsClose").onclick = () => $("assistants").classList.remove("open");
$("assistants").onclick = e => { if (e.target.id === "assistants") $("assistants").classList.remove("open"); };

function perfHint() {
  const n = +$("perfParallel").value, ctx = +$("perfCtx").value, k = Math.round(ctx / 1024) + "K";
  let t = n === 1
    ? `One reply at a time: each answer is as fast as possible; others wait in line. Each conversation can use up to ${k} tokens.`
    : `Up to ${n} replies at once: nobody waits for someone else's answer to finish, but each reply streams somewhat slower. ` +
      `The ${k} context becomes one shared pool: a single conversation can still use all of it, but ` +
      `${n === 2 ? "two" : "several"} long conversations (or big documents) at the same time can run out, and then a reply fails and can be retried. ` +
      `Raising the context helps.`;
  if (ctx > 16384) t += " More context uses more GPU memory; if the model fails to load afterwards, pick a lower value.";
  $("perfHint").textContent = t + " Applying restarts the model (about 30 seconds).";
}
$("perfParallel").onchange = perfHint;
$("perfCtx").onchange = perfHint;
$("perfApply").onclick = async () => {
  const body = { parallel: +$("perfParallel").value, ctx: +$("perfCtx").value };
  $("perfApply").disabled = true;
  try {
    await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    $("model").textContent = (info.model || "Model") + " (restarting with new settings…)";
    setTimeout(loadInfo, 1500);
  } catch (e) { alert(e.message); }
  $("perfApply").disabled = false;
};

async function loadSearchSettings() {
  try {
    const j = await api("/api/settings");
    $("perf").hidden = !j.can_parallel;
    if (j.can_parallel) {
      $("perfParallel").value = String(j.parallel);
      const sel = $("perfCtx");
      if (j.ctx && ![...sel.options].some(o => +o.value === j.ctx)) sel.appendChild(new Option(Math.round(j.ctx / 1024) + "K", j.ctx));
      if (j.ctx) sel.value = String(j.ctx);
      perfHint();
    }
    $("braveKey").value = "";
    $("braveKey").placeholder = j.brave_key_set ? "Key saved: using Brave (type to replace, clear + Enter to remove)"
                                                : "optional: without it, DuckDuckGo is used";
  } catch {}
}
$("braveKey").addEventListener("change", async () => {
  await api("/api/settings", { method: "POST", body: JSON.stringify({ brave_api_key: $("braveKey").value }) });
  loadSearchSettings();
});
$("braveKey").addEventListener("keydown", async e => {
  if (e.key === "Enter" && !$("braveKey").value) {
    await api("/api/settings", { method: "POST", body: JSON.stringify({ brave_api_key: "" }) });
    loadSearchSettings();
  }
});

function showThinking() {
  $("thinking").innerHTML = 'Thinking<span class="st">: ' + (thinking ? "On" : "Off") + "</span>";
  $("thinking").setAttribute("aria-pressed", String(thinking));
}
$("thinking").onclick = () => {
  thinking = !thinking;
  store.set("llm_thinking", thinking ? "on" : "off");
  showThinking();
};

// ================================================================ knowledge base
let docsOn = store.get("llm_docs", "off") === "on";
let docsCols = null;
try { docsCols = JSON.parse(store.get("llm_docs_cols", "null")); } catch { docsCols = null; }
let kbCollections = [], kbCanEdit = false, kbTimer = null;

function showDocs() {
  const label = !docsOn ? "Off" : (docsCols && docsCols.length ? docsCols.join(", ") : "All");
  $("docs").innerHTML = 'Docs<span class="st">: ' + label.replace(/[<>&]/g, "") + "</span>";
  $("docs").setAttribute("aria-pressed", String(docsOn));
  $("docs").title = docsOn ? "Searching your documents: " + label : "Docs: the model may search your knowledge base";
}
function saveDocs() {
  store.set("llm_docs", docsOn ? "on" : "off");
  store.set("llm_docs_cols", JSON.stringify(docsCols));
  showDocs();
}

async function refreshCollections() {
  try {
    const j = await api("/api/kb");
    kbCollections = j.collections; kbCanEdit = j.can_edit;
    if (docsCols) docsCols = docsCols.filter(c => kbCollections.some(k => k.name === c));
    return j;
  } catch { kbCollections = []; return null; }
}

async function openDocsPop() {
  const pop = $("docsPop");
  if (!pop.hidden) { pop.hidden = true; return; }
  await refreshCollections();
  pop.innerHTML = "";
  const main = document.createElement("label");
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = docsOn;
  main.append(cb, document.createTextNode("Search my documents"));
  pop.appendChild(main);
  const cols = document.createElement("div"); cols.className = "cols";
  if (!kbCollections.length) {
    cols.innerHTML = '<span class="hint" style="margin:0">' + (isAdmin() ? "No documents yet." : "No document collections are shared with you.") + "</span>";
  } else {
    for (const c of kbCollections) {
      const l = document.createElement("label");
      const x = document.createElement("input"); x.type = "checkbox";
      x.checked = !docsCols || !docsCols.length || docsCols.includes(c.name);
      x.onchange = () => {
        const on = [...cols.querySelectorAll("input")].map((i, k) => i.checked ? kbCollections[k].name : null).filter(Boolean);
        docsCols = on.length === kbCollections.length ? null : on;
        if (!on.length) { docsOn = false; cb.checked = false; }
        else if (!docsOn) { docsOn = true; cb.checked = true; }
        saveDocs();
      };
      l.append(x, document.createTextNode(`${c.name} (${c.docs})`));
      cols.appendChild(l);
    }
  }
  pop.appendChild(cols);
  cb.onchange = () => { docsOn = cb.checked; if (docsOn && docsCols && !docsCols.length) docsCols = null; saveDocs(); };
  if (isAdmin()) pop.appendChild(btn("Manage knowledge base…", () => { pop.hidden = true; openKb(); }));
  const r = $("docs").getBoundingClientRect();
  pop.style.top = (r.bottom + 6) + "px";
  pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 276)) + "px";
  pop.hidden = false;
}
$("docs").onclick = e => { e.stopPropagation(); openDocsPop(); };
document.addEventListener("click", e => {
  if (!$("docsPop").hidden && !$("docsPop").contains(e.target)) $("docsPop").hidden = true;
});

// ================================================================ tools
let toolsOn = store.get("llm_tools", "on") === "on";
let toolsOff = [];  // tools this person switched off for themselves
try { toolsOff = JSON.parse(store.get("llm_tools_off", "[]")) || []; } catch { toolsOff = []; }
let myTools = [];   // [{name, description}] the server lets this account use

function userZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch { return null; } }
function toolsPicked() {
  const on = myTools.filter(t => !toolsOff.includes(t.name)).map(t => t.name);
  return on.length === myTools.length ? true : on;
}
function showTools() {
  const n = myTools.filter(t => !toolsOff.includes(t.name)).length;
  const label = !toolsOn || !n ? "Off" : n === myTools.length ? "On" : `${n} of ${myTools.length}`;
  $("tools").innerHTML = 'Tools<span class="st">: ' + label + "</span>";
  $("tools").setAttribute("aria-pressed", String(toolsOn && n > 0));
  $("tools").hidden = !myTools.length;
}
function saveTools() {
  store.set("llm_tools", toolsOn ? "on" : "off");
  store.set("llm_tools_off", JSON.stringify(toolsOff));
  showTools();
}
async function loadTools() {
  try { myTools = (await api("/api/tools")).tools.filter(t => t.available !== false && (t.enabled !== false)); }
  catch { myTools = []; }
  showTools();
}
async function openToolsPop() {
  const pop = $("toolsPop");
  if (!pop.hidden) { pop.hidden = true; return; }
  await loadTools();
  pop.innerHTML = "";
  const main = document.createElement("label");
  const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = toolsOn;
  main.append(cb, document.createTextNode("Let the model use tools"));
  pop.appendChild(main);
  const cols = document.createElement("div"); cols.className = "cols";
  if (!myTools.length) cols.innerHTML = '<span class="hint" style="margin:0">No tools are switched on for you.</span>';
  for (const t of myTools) {
    const l = document.createElement("label"), x = document.createElement("input");
    x.type = "checkbox"; x.checked = !toolsOff.includes(t.name);
    x.onchange = () => {
      toolsOff = x.checked ? toolsOff.filter(n => n !== t.name) : [...new Set([...toolsOff, t.name])];
      if (x.checked && !toolsOn) { toolsOn = true; cb.checked = true; }
      saveTools();
    };
    const s = document.createElement("span"); s.textContent = t.name;
    const d = document.createElement("small"); d.textContent = t.description.split(". ")[0].slice(0, 90);
    s.appendChild(d); l.append(x, s); cols.appendChild(l);
  }
  pop.appendChild(cols);
  cb.onchange = () => { toolsOn = cb.checked; saveTools(); };
  if (isAdmin()) pop.appendChild(btn("Manage tools…", () => { pop.hidden = true; openToolsPanel(); }));
  const r = $("tools").getBoundingClientRect();
  pop.style.top = (r.bottom + 6) + "px";
  pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 276)) + "px";
  pop.hidden = false;
}
$("tools").onclick = e => { e.stopPropagation(); openToolsPop(); };
document.addEventListener("click", e => {
  if (!$("toolsPop").hidden && !$("toolsPop").contains(e.target)) $("toolsPop").hidden = true;
});

async function openToolsPanel() { $("toolsPanel").classList.add("open"); await renderToolsPanel(); }
async function renderToolsPanel(j) {
  const box = $("toolsList");
  try { j = j || await api("/api/tools"); } catch (e) { box.textContent = e.message; return; }
  $("toolsFolder").textContent = j.folder ? "Tools folder: " + j.folder : "";
  box.innerHTML = "";
  for (const p of j.problems || []) {
    const d = document.createElement("div"); d.className = "hint st-error";
    d.textContent = `⚠ ${p.file}: ${p.error}`; box.appendChild(d);
  }
  for (const t of j.tools) {
    const row = document.createElement("div"); row.className = "trow";
    const x = document.createElement("input"); x.type = "checkbox"; x.checked = t.enabled;
    x.title = "Switched on: offered to the model";
    x.onchange = async () => {
      try { await api("/api/tools/" + encodeURIComponent(t.name), { method: "PATCH", body: JSON.stringify({ enabled: x.checked }) }); }
      catch (e) { alert(e.message); x.checked = !x.checked; }
      loadTools();
    };
    const n = document.createElement("div"); n.className = "n";
    const b = document.createElement("strong"); b.textContent = t.name;
    const s = document.createElement("small");
    s.textContent = `${t.source}${t.requires === "web" ? " · only for people allowed web search" : ""} · ${t.description}`;
    n.append(b, s);
    row.append(x, n); box.appendChild(row);
  }
}
$("toolsBtn").onclick = () => { $("settings").classList.remove("open"); openToolsPanel(); };
$("toolsReload").onclick = async () => {
  try { await renderToolsPanel(await api("/api/tools/reload", { method: "POST" }).then(() => api("/api/tools"))); }
  catch (e) { alert(e.message); }
  loadTools();
};
$("toolsClose").onclick = () => $("toolsPanel").classList.remove("open");
$("toolsPanel").onclick = e => { if (e.target.id === "toolsPanel") $("toolsPanel").classList.remove("open"); };

async function openKb(select) {
  $("kbPanel").classList.add("open");
  await renderKb(select);
}
async function renderKb(select) {
  clearTimeout(kbTimer);
  const prev = select || $("kbColl").value;
  const j0 = await refreshCollections();
  if (!j0) { $("kbDocs").textContent = "The knowledge base isn't available."; return; }
  const sel = $("kbColl"); sel.innerHTML = "";
  for (const c of kbCollections) sel.appendChild(new Option(`${c.name} (${c.docs} file${c.docs === 1 ? "" : "s"})`, c.name));
  if (kbCollections.some(c => c.name === prev)) sel.value = prev;
  $("kbOwner").hidden = !kbCanEdit;
  $("kbDelColl").hidden = !kbCollections.length;
  $("kbDrop").hidden = !kbCanEdit || !kbCollections.length;
  const box = $("kbDocs"); box.innerHTML = "";
  if (!kbCollections.length) {
    box.innerHTML = kbCanEdit ? '<div class="hint">Create a collection (for example "Work" or "Manuals"), then upload files into it.</div>'
                              : '<div class="hint">No documents yet. The server owner can add them from the PC.</div>';
    return;
  }
  if (j0.embeddings !== "ok") box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: j0.embeddings === "loading" ? "The embedding model is loading; new files are indexed when it's ready."
               : "No embedding model is running, so documents are searched by keywords only." }));
  const j = await api("/api/kb?collection=" + encodeURIComponent(sel.value));
  let busy = false;
  if (!j.docs.length) box.appendChild(Object.assign(document.createElement("div"), { className: "hint",
    textContent: kbCanEdit ? "No files in this collection yet. Drop some above." : "No files in this collection." }));
  for (const d of j.docs) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = d.name;
    const st = document.createElement("span"); st.className = "sz";
    if (d.status === "ready") { st.classList.add("st-ready"); st.textContent = `${gb(d.size)} · ${d.chunks} passages · ${d.search}`; }
    else if (d.status === "error") { st.classList.add("st-error"); st.textContent = "failed: " + (d.error || "unknown error"); }
    else {
      busy = true; st.classList.add("st-busy");
      st.textContent = d.status === "indexing" && d.progress ? `indexing ${Math.floor(d.progress[0] / d.progress[1] * 100)}%` : d.status + "…";
    }
    row.append(n, st);
    const open = document.createElement("a"); open.href = "/api/kb/file/" + d.id; open.target = "_blank";
    open.textContent = "Open"; open.style.fontSize = "12px"; open.style.color = "var(--accent)";
    row.appendChild(open);
    if (kbCanEdit) {
      row.appendChild(btn("Re-index", async () => { await api(`/api/kb/docs/${d.id}/reindex`, { method: "POST" }); renderKb(); }));
      row.appendChild(btn("Delete", async () => {
        if (!confirm(`Delete ${d.name} from the knowledge base?`)) return;
        await api("/api/kb/docs/" + d.id, { method: "DELETE" }); renderKb(); }));
    }
    box.appendChild(row);
  }
  if (busy && $("kbPanel").classList.contains("open")) kbTimer = setTimeout(renderKb, 1500);
}

async function kbUpload(files) {
  const coll = $("kbColl").value;
  if (!coll || !files.length) return;
  const fd = new FormData();
  fd.append("collection", coll);
  for (const f of files) fd.append("files", f);
  const h = headers(); delete h["Content-Type"];
  $("kbDrop").textContent = `Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`;
  try {
    const r = await fetch("/api/kb/upload", { method: "POST", headers: h, body: fd });
    if (needSignIn(r)) return;
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    if (j.errors.length) alert("Some files were not added:\n" + j.errors.join("\n"));
  } catch (e) { alert("Upload failed: " + e.message); }
  $("kbDrop").innerHTML = 'Drop files here or click to choose<br><small>PDF, Word (.docx), Excel (.xlsx), text, Markdown, CSV, code · up to 50 MB each</small>';
  renderKb();
}

$("kbColl").onchange = () => renderKb();
$("kbNewColl").onclick = async () => {
  const name = prompt("Name for the new collection (e.g. Work, Manuals, Recipes):");
  if (!name) return;
  try { const j = await api("/api/kb/collections", { method: "POST", body: JSON.stringify({ name }) }); renderKb(j.name); }
  catch (e) { alert(e.message); }
};
$("kbDelColl").onclick = async () => {
  const c = $("kbColl").value;
  if (!c || !confirm(`Delete the collection "${c}" and all its files?`)) return;
  await api("/api/kb/collections/" + encodeURIComponent(c), { method: "DELETE" });
  renderKb();
};
$("kbDrop").onclick = () => $("kbFiles").click();
$("kbFiles").onchange = () => { kbUpload([...$("kbFiles").files]); $("kbFiles").value = ""; };
$("kbDrop").addEventListener("dragover", e => { e.preventDefault(); $("kbDrop").classList.add("over"); });
$("kbDrop").addEventListener("dragleave", () => $("kbDrop").classList.remove("over"));
$("kbDrop").addEventListener("drop", e => { e.preventDefault(); $("kbDrop").classList.remove("over"); kbUpload([...e.dataTransfer.files]); });
$("kbBtn").onclick = () => { $("settings").classList.remove("open"); openKb(); };
$("kbClose").onclick = () => { $("kbPanel").classList.remove("open"); clearTimeout(kbTimer); };
$("kbPanel").onclick = e => { if (e.target.id === "kbPanel") { $("kbPanel").classList.remove("open"); clearTimeout(kbTimer); } };

// ================================================================ read aloud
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

// ================================================================ connect an app
let conn = null, newKey = null, codeTab = "python";
function kvRow(box, k, v, copy = true, hint = "") {
  const a = document.createElement("span"); a.className = "k"; a.textContent = k;
  const b = document.createElement("span");
  if (v) { const c = document.createElement("code"); c.textContent = v; b.appendChild(c); }
  else { b.className = "hint"; b.style.margin = "0"; b.textContent = hint; }
  box.append(a, b, v && copy ? btn("Copy", el => copyText(v, el)) : document.createElement("span"));
}
async function openConnect() {
  $("connect").classList.add("open");
  newKey = null; $("cNewKey").innerHTML = "";
  try { conn = await api("/api/connect"); } catch (e) { $("cAddr").textContent = e.message; return; }
  const a = $("cAddr"); a.innerHTML = "";
  if (conn.public_url) kvRow(a, "Internet (HTTPS)", conn.public_url);
  kvRow(a, "This PC", conn.local_url);
  kvRow(a, "Home network", conn.lan_url, true, "Off. On the PC: Start menu > LLM Server > Allow home network access.");
  kvRow(a, "Tailscale", conn.tailscale_url, true, "Off. On the PC: Start menu > LLM Server > Enable phone access.");
  renderConnectSettings();
  loadKeys();
}
function baseUrl() { return (conn && (conn.public_url || conn.lan_url || conn.tailscale_url || conn.local_url)) || location.origin; }
function renderConnectSettings() {
  const b = baseUrl(), box = $("cSettings"); box.innerHTML = "";
  kvRow(box, "OpenAI-compatible base URL", b + "/v1");
  kvRow(box, "Ollama-compatible URL", b);
  kvRow(box, "API key", newKey || "", true, "Create one below (not needed for apps on this PC).");
  kvRow(box, "Model name", conn ? conn.model : "", true, "");
  kvRow(box, "Embeddings", conn && conn.embeddings === "ok" ? b + "/v1/embeddings" : "", true,
        conn && conn.embeddings === "loading" ? "Embedding model is loading…" : "Not available (no embedding model).");
  renderCode();
}
async function loadKeys() {
  const box = $("cKeys"); box.innerHTML = "";
  let j; try { j = await api("/api/keys"); } catch (e) { box.textContent = e.message; return; }
  const us = $("cKeyUser"), keep = us.value; us.innerHTML = "";
  for (const u of j.users) us.appendChild(new Option("for " + u.username, u.id));
  if (keep) us.value = keep;
  us.hidden = j.users.length < 2;
  if (!j.keys.length) box.innerHTML = '<div class="hint">No keys yet.</div>';
  for (const k of j.keys) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = k.name;
    const d = document.createElement("span"); d.className = "sz";
    d.textContent = `${k.user} · ${k.prefix} · ${k.last_used ? "used " + new Date(k.last_used * 1000).toLocaleString() : "never used"}`;
    row.append(n, d, btn("Revoke", async () => {
      if (!confirm(`Revoke the key for "${k.name}"? Apps using it stop working.`)) return;
      await api("/api/keys/" + k.id, { method: "DELETE" }); loadKeys(); }));
    box.appendChild(row);
  }
}
$("cKeyForm").onsubmit = async e => {
  e.preventDefault();
  const name = $("cKeyName").value.trim(); if (!name) return;
  try {
    const j = await api("/api/keys", { method: "POST", body: JSON.stringify({ name, user: $("cKeyUser").value || undefined }) });
    newKey = j.key; $("cKeyName").value = "";
    const box = $("cNewKey"); box.innerHTML = "";
    const d = document.createElement("div"); d.className = "newkey";
    d.innerHTML = `<strong></strong><br>Copy it now: it is shown only once.<br>`;
    d.querySelector("strong").textContent = `Key for ${j.name}:`;
    const c = document.createElement("code"); c.textContent = j.key; c.style.display = "inline-block"; c.style.margin = "6px 8px 0 0";
    d.append(c, btn("Copy", el => copyText(j.key, el)));
    box.appendChild(d);
    renderConnectSettings(); loadKeys();
  } catch (err) { alert(err.message); }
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
  embeddings: (b, k, m) => `curl ${b}/v1/embeddings \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer ${k}" \\
  -d '{"input": ["first text", "second text"]}'`,
};
function renderCode() {
  const tabs = $("cTabs"); tabs.innerHTML = "";
  for (const t of Object.keys(CODE)) {
    const b = btn(t === "javascript" ? "JavaScript" : t[0].toUpperCase() + t.slice(1), () => { codeTab = t; renderCode(); });
    if (t === codeTab) b.className = "on";
    tabs.appendChild(b);
  }
  $("cCode").textContent = CODE[codeTab](baseUrl(), newKey || "YOUR_API_KEY", conn ? conn.model : "local");
}
$("cCopyCode").onclick = e => copyText($("cCode").textContent, e.target);
$("connectBtn").onclick = () => { $("settings").classList.remove("open"); openConnect(); };
$("connectClose").onclick = () => $("connect").classList.remove("open");
$("connect").onclick = e => { if (e.target.id === "connect") $("connect").classList.remove("open"); };

// ================================================================ usage stats
async function openUsage() { $("usageTitle").textContent = isAdmin() ? "Usage" : "Your usage"; $("usage").classList.add("open"); loadUsage(); }
async function loadUsage() {
  const box = $("uBody"); box.innerHTML = '<div class="hint">Loading…</div>';
  let j; try { j = await api("/api/stats?days=" + $("uDays").value); } catch (e) { box.textContent = e.message; return; }
  box.innerHTML = "";
  const t = j.total, tok = x => (x.prompt_tokens || 0) + (x.completion_tokens || 0);
  const cards = document.createElement("div"); cards.className = "cards";
  for (const [v, l] of [[t.requests || 0, "requests"], [fmtK(t.prompt_tokens || 0), "tokens in"],
                        [fmtK(t.completion_tokens || 0), "tokens out"], [t.avg_tps ? t.avg_tps + " tok/s" : "–", "average speed"]]) {
    const c = document.createElement("div"); c.className = "card";
    c.innerHTML = '<div class="v"></div><div class="l"></div>';
    c.querySelector(".v").textContent = v; c.querySelector(".l").textContent = l;
    cards.appendChild(c);
  }
  box.appendChild(cards);
  if (j.mine && j.limits) {
    const l = j.limits, u = j.usage_today, d = document.createElement("div"); d.className = "hint";
    d.textContent = "Today: " + [l.messages_per_day ? `${u.messages} of ${l.messages_per_day} messages` : `${u.messages} messages`,
      l.tokens_per_day ? `${fmtK(u.tokens)} of ${fmtK(l.tokens_per_day)} tokens` : `${fmtK(u.tokens)} tokens`].join(" · ") +
      ". Limits reset at midnight.";
    box.appendChild(d);
  }
  if (!t.requests) { box.appendChild(Object.assign(document.createElement("div"), { className: "hint", textContent: "No requests in this period yet." })); return; }
  // tokens per day (days without use show as empty)
  const byDay = Object.fromEntries(j.by_day.map(d => [d.day, d]));
  const days = [];
  for (let i = j.days - 1; i >= 0; i--) {
    const d = new Date(Date.now() - i * 86400000);
    days.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`);
  }
  const max = Math.max(1, ...days.map(d => byDay[d] ? tok(byDay[d]) : 0));
  const h3 = document.createElement("h3"); h3.textContent = "Tokens per day"; box.appendChild(h3);
  const chart = document.createElement("div"); chart.className = "chart";
  for (const d of days) {
    const x = byDay[d], bar = document.createElement("div");
    bar.style.height = (x ? Math.max(2, tok(x) / max * 100) : 0) + "%";
    bar.title = x ? `${d}: ${x.requests} requests, ${fmtK(tok(x))} tokens` : `${d}: no use`;
    chart.appendChild(bar);
  }
  box.appendChild(chart);
  const xs = document.createElement("div"); xs.className = "chart-x";
  xs.innerHTML = `<span>${days[0]}</span><span>${days[days.length - 1]}</span>`; box.appendChild(xs);
  const table = (title, rows, key) => {
    const h = document.createElement("h3"); h.textContent = title; box.appendChild(h);
    const tb = document.createElement("table"); tb.className = "stats";
    tb.innerHTML = '<tr><th></th><th class="n">Requests</th><th class="n">Tokens in</th><th class="n">Tokens out</th><th class="n">Avg speed</th><th class="n">Errors</th></tr>';
    for (const r of rows) {
      const tr = document.createElement("tr");
      [r[key] || "(unknown)", r.requests, fmtK(r.prompt_tokens || 0), fmtK(r.completion_tokens || 0),
       r.avg_tps ? r.avg_tps + " tok/s" : "–", r.errors || 0].forEach((v, i) => {
        const td = document.createElement("td"); td.textContent = v; if (i) td.className = "n"; tr.appendChild(td); });
      tb.appendChild(tr);
    }
    box.appendChild(tb);
  };
  if (!j.mine && j.by_user && j.by_user.length > 1) table("By user", j.by_user, "user");
  table("By app", j.by_client, "client");
  table("By model", j.by_model, "model");
  table("By type", j.by_endpoint, "endpoint");
}
$("usageBtn").onclick = () => { $("settings").classList.remove("open"); openUsage(); };
$("usageClose").onclick = () => $("usage").classList.remove("open");
$("usage").onclick = e => { if (e.target.id === "usage") $("usage").classList.remove("open"); };
$("uDays").onchange = loadUsage;

// ================================================================ models panel
const gb = b => b < 1024 ** 2 ? Math.max(1, Math.round(b / 1024)) + " KB"
                : b < 1024 ** 3 ? Math.round(b / 1024 ** 2) + " MB"
                : (b / 1024 ** 3).toFixed(b >= 10 * 1024 ** 3 ? 0 : 1) + " GB";
let modelsTimer = null;

function needSignIn(r) {
  if (r.status === 401) { location.href = "/login"; return true; }
  if (r.status === 403 && r.headers.get("x-password-change") === "1") { location.href = "/login?change=1"; return true; }
  return false;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: headers() });
  needSignIn(r);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}

function openModels() { $("models").classList.add("open"); refreshModels(); }
function closeModels() { $("models").classList.remove("open"); clearTimeout(modelsTimer); }

async function refreshModels() {
  clearTimeout(modelsTimer);
  let j;
  try { j = await api("/api/models"); }
  catch (e) { $("localModels").textContent = "Could not load models: " + e.message; return; }
  $("vramNote").textContent = j.device === "cpu"
    ? `No GPU: models run on the processor${j.ram_gb ? ` (RAM: ${j.ram_gb} GB)` : ""}. Small models (2B to 9B) are fastest.`
    : (j.vram_gb ? `GPU memory: ${j.vram_gb} GB` : "");
  const box = $("localModels"); box.innerHTML = "";
  if (!j.models.length) box.innerHTML = '<div class="hint">No models yet. Search below to download one.</div>';
  for (const m of j.models) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = m.name;
    if (m.folder !== ".") n.title = m.folder;
    const sz = document.createElement("span"); sz.className = "sz"; sz.textContent = gb(m.size);
    row.append(n, sz);
    if (m.vision) { const v = document.createElement("span"); v.className = "badge"; v.textContent = "vision"; row.appendChild(v); }
    if (m.active) {
      const a = document.createElement("span"); a.className = "badge active";
      a.textContent = j.status === "loading" ? "loading…" : "in use"; row.appendChild(a);
    } else {
      if (j.can_switch) row.appendChild(btn("Use", () => useModel(m)));
      row.appendChild(btn("Delete", () => deleteModel(m)));
    }
    box.appendChild(row);
  }
  $("dlSection").hidden = !j.downloads.length;
  const dbox = $("downloads"); dbox.innerHTML = "";
  let active = false;
  for (const d of j.downloads) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = d.name; n.title = d.repo;
    const pct = d.total ? Math.floor(d.done / d.total * 100) : 0;
    const sz = document.createElement("span"); sz.className = "sz";
    if (d.status === "downloading" || d.status === "queued") {
      active = true;
      sz.textContent = d.total ? `${pct}% of ${gb(d.total)} · ${(d.speed / 1024 ** 2).toFixed(1)} MB/s` : "starting…";
    } else sz.textContent = d.status === "error" ? "failed: " + d.error : d.status;
    row.append(n, sz);
    if (d.status === "downloading" || d.status === "queued" || d.status === "error")
      row.appendChild(btn(d.status === "error" ? "Remove" : "Cancel", async () => {
        await api(`/api/downloads/${d.id}/cancel`, { method: "POST" }); refreshModels(); }));
    if (d.status === "downloading") {
      const bar = document.createElement("div"); bar.className = "bar";
      bar.innerHTML = `<div style="width:${pct}%"></div>`; row.appendChild(bar);
    }
    dbox.appendChild(row);
  }
  if ($("models").classList.contains("open") && (active || j.status === "loading"))
    modelsTimer = setTimeout(refreshModels, 1000);
}

async function useModel(m) {
  try {
    await api("/api/models/activate", { method: "POST", body: JSON.stringify({ path: m.path }) });
    $("model").textContent = m.name + " (loading model, please wait…)";
    setTimeout(loadInfo, 1500);
    refreshModels();
  } catch (e) { alert(e.message); }
}

async function deleteModel(m) {
  if (!confirm(`Delete ${m.name} (${gb(m.size)})?`)) return;
  try { await api("/api/models/delete", { method: "POST", body: JSON.stringify({ path: m.path }) }); }
  catch (e) { alert(e.message); }
  refreshModels();
}

async function hfSearch(q) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Searching…</div>';
  try {
    const j = await api("/api/hf/search?q=" + encodeURIComponent(q));
    box.innerHTML = "";
    if (!j.results.length) { box.innerHTML = '<div class="hint">No GGUF models found.</div>'; return; }
    for (const r of j.results) {
      const row = document.createElement("div"); row.className = "mrow click";
      const n = document.createElement("span"); n.className = "n"; n.textContent = r.id;
      const sz = document.createElement("span"); sz.className = "sz";
      sz.textContent = `${fmtK(r.downloads)} downloads`;
      row.append(n, sz);
      row.onclick = () => hfFiles(r.id);
      box.appendChild(row);
    }
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

async function hfFiles(repo) {
  const box = $("hfResults");
  box.innerHTML = '<div class="hint">Loading files…</div>';
  try {
    const j = await api("/api/hf/files?repo=" + encodeURIComponent(repo));
    box.innerHTML = "";
    const head = document.createElement("div"); head.className = "head";
    const t = document.createElement("strong"); t.textContent = repo;
    head.append(btn("← Back", () => hfSearch($("hfQuery").value || repo.split("/")[1])), t);
    box.appendChild(head);
    let vision = null;
    if (j.mmproj.length) {
      const l = document.createElement("label"); l.className = "hint";
      l.style.display = "flex"; l.style.gap = "6px"; l.style.alignItems = "center";
      vision = document.createElement("input"); vision.type = "checkbox"; vision.checked = true;
      l.append(vision, document.createTextNode(`Also download the vision file for images (${gb(j.mmproj[0].size)})`));
      box.appendChild(l);
    }
    if (!j.files.length) box.appendChild(Object.assign(document.createElement("div"),
                          { className: "hint", textContent: "No single-file GGUF models in this repo." }));
    for (const f of j.files) {
      const row = document.createElement("div"); row.className = "mrow";
      const n = document.createElement("span"); n.className = "n"; n.textContent = f.path;
      const sz = document.createElement("span"); sz.className = "sz"; sz.textContent = gb(f.size);
      const fit = document.createElement("span");
      fit.className = "badge " + f.fit.replace(" ", ""); fit.textContent = f.fit;
      row.append(n, sz, fit, btn("Download", async b => {
        b.disabled = true;
        try {
          await api("/api/downloads", { method: "POST", body: JSON.stringify(
            { repo, file: f.path, mmproj: vision && vision.checked ? j.mmproj[0].path : null }) });
          refreshModels();
        } catch (e) { alert(e.message); b.disabled = false; }
      }));
      box.appendChild(row);
    }
  } catch (e) { box.innerHTML = ""; box.appendChild(Object.assign(document.createElement("div"),
                  { className: "hint", textContent: e.message })); }
}

$("modelsBtn").onclick = openModels;
$("modelsBtn2").onclick = () => { $("settings").classList.remove("open"); openModels(); };
$("modelsClose").onclick = closeModels;
$("models").onclick = e => { if (e.target.id === "models") closeModels(); };
$("hfForm").onsubmit = e => { e.preventDefault(); const q = $("hfQuery").value.trim(); if (q) hfSearch(q); };

// ================================================================ accounts
async function loadMe() {
  try { me = await api("/api/me"); } catch { me = null; }
  return me;
}

function applyPermissions() {
  const admin = isAdmin(), l = lim();
  const hide = (el, h) => { if (el) el.hidden = h; };
  for (const id of ["modelsBtn", "modelsBtn2", "connectBtn", "kbBtn", "toolsBtn"]) hide($(id), !admin);
  hide($("braveKey").closest("label"), !admin);
  hide($("apiKey").closest("label"), !admin);
  hide($("phone"), !admin);
  if (!admin && me) {
    if (!l.web) { web = false; showWeb(); }
    if (!l.thinking) { thinking = false; showThinking(); }
    if (!l.docs) { docsOn = false; showDocs(); }
    hide($("web"), !l.web); hide($("thinking"), !l.thinking); hide($("docs"), !l.docs);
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

// ---- users panel (admin)
let usersData = null;
async function openUsers() { $("usersPanel").classList.add("open"); $("userForm").innerHTML = ""; await renderUsers(); }
async function renderUsers() {
  const box = $("usersList"); box.innerHTML = "";
  try { usersData = await api("/api/users"); } catch (e) { box.textContent = e.message; return; }
  for (const u of usersData.users) {
    const row = document.createElement("div"); row.className = "mrow";
    const n = document.createElement("span"); n.className = "n"; n.textContent = u.username;
    const b = document.createElement("span"); b.className = "badge" + (u.role === "admin" ? " active" : "");
    b.textContent = u.role; row.append(n, b);
    if (u.disabled) { const d = document.createElement("span"); d.className = "badge toobig"; d.textContent = "disabled"; row.appendChild(d); }
    const sz = document.createElement("span"); sz.className = "sz"; const l = u.limits || {}, t = u.usage_today;
    sz.textContent = u.role === "admin" ? `${t.messages} messages today · no limits · ${u.chats} chats`
      : `today ${t.messages}${l.messages_per_day ? "/" + l.messages_per_day : ""} msgs · ` +
        `${fmtK(t.tokens)}${l.tokens_per_day ? "/" + fmtK(l.tokens_per_day) : ""} tokens · ${u.chats} chats`;
    row.appendChild(sz);
    row.appendChild(btn("Edit", () => userForm(u)));
    if (u.id !== me.user.id) row.appendChild(btn("Delete", async () => {
      if (!confirm(`Delete ${u.username} and all of their chats? This can't be undone.`)) return;
      try { await api("/api/users/" + u.id, { method: "DELETE" }); } catch (e) { alert(e.message); }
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
    <label class="lim">Messages per day (empty = no limit) <input name="messages_per_day" type="number" min="1"></label>
    <label class="lim">Tokens per day (empty = no limit) <input name="tokens_per_day" type="number" min="1" step="any"></label>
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
  el("messages_per_day").value = l.messages_per_day ?? "";
  el("tokens_per_day").value = l.tokens_per_day ?? "";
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
      x.type = "checkbox"; x.value = name; x.checked = !l.tools || l.tools.includes(name);
      lab.append(x, document.createTextNode(name)); tls.querySelector(".checks").appendChild(lab);
    }
  }
  const showLimits = () => f.querySelectorAll(".lim").forEach(x => x.hidden = el("role").value === "admin");
  el("role").onchange = showLimits; showLimits();
  f.querySelector(".cancel").onclick = () => { box.innerHTML = ""; };
  f.onsubmit = async e => {
    e.preventDefault();
    const picked = [...colls.querySelectorAll("input")].filter(x => x.checked).map(x => x.value);
    const pickedTools = [...tls.querySelectorAll("input")].filter(x => x.checked).map(x => x.value);
    const body = { username: el("username").value.trim(), role: el("role").value,
      limits: { messages_per_day: el("messages_per_day").value ? +el("messages_per_day").value : null,
                tokens_per_day: el("tokens_per_day").value ? +el("tokens_per_day").value : null,
                web: el("web").checked, docs: el("docs").checked, uploads: el("uploads").checked, thinking: el("thinking").checked,
                collections: picked.length === usersData.collections.length ? null : picked,
                tools: pickedTools.length === (usersData.tools || []).length ? null : pickedTools } };
    if (el("password").value) body.password = el("password").value;
    if (!isNew) body.disabled = el("disabled").checked;
    try {
      if (isNew) await api("/api/users", { method: "POST", body: JSON.stringify(body) });
      else await api("/api/users/" + u.id, { method: "PATCH", body: JSON.stringify(body) });
      box.innerHTML = ""; renderUsers();
    } catch (err) { alert(err.message); }
  };
  box.appendChild(f);
  el("username").focus();
}
$("userAdd").onclick = () => userForm(null);
$("usersClose").onclick = () => $("usersPanel").classList.remove("open");
$("usersPanel").onclick = e => { if (e.target.id === "usersPanel") $("usersPanel").classList.remove("open"); };

// ================================================================ start
(async () => {
  showThinking(); showWeb(); showDocs(); showTools();
  loadInfo();
  await loadMe();
  applyPermissions();
  loadTools();
  try { chats = await Chats.list(); } catch { chats = []; }
  const moved = await importBrowserChats();
  if (moved) { try { chats = await Chats.list(); } catch {} }
  const last = chats.find(c => c.id === store.get("llm_open", ""));
  if (last) await openChat(last); else newChat();
  if (moved) {
    const n = document.createElement("div"); n.className = "memory";
    n.textContent = `Moved ${moved} chat${moved > 1 ? "s" : ""} saved in this browser into your account.`;
    $("messages").prepend(n);
  }
})();
