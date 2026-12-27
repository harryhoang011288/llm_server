// Shared basics: storage, page state, helpers (headers, Markdown, api()), server info.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const $ = id => document.getElementById(id);
const store = {
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};
const uid = () => (crypto.randomUUID ? crypto.randomUUID()
                   : Date.now().toString(36) + Math.random().toString(36).slice(2));
const MAX_IMAGES = 4;

// The first n characters of a text (the last ones if n is negative) without half an emoji at the cut:
// a chat with one can't be sent.
const shorten = (text, n) => (n < 0 ? text.slice(n) : text.slice(0, n)).replace(/^[\udc00-\udfff]|[\ud800-\udbff]$/g, "");

// Chats are saved on the server under the signed-in account.
const serialize = c => JSON.stringify(c, (k, v) => (k.startsWith("_") ? undefined : v));
const Chats = {
  async list() {
    const result = await api("/app/v1/conversations");
    setChatFolders(result.folders || []);
    return result.chats;
  },
  async get(id) {
    const c = await api("/app/v1/conversations/" + encodeURIComponent(id));
    c.messages = c.messages || [];
    stored(c, c.revision);
    return c;
  },
  put(c, changes = null) {  // saves in order, even when several saves overlap
    const previous = c._saving, dirty = c._dirty;
    c._saving = (previous || Promise.resolve()).catch(() => {}).then(() => storeChat(c, changes));
    const pending = c._saving;
    c._dirty = true;
    return pending.then(result => {
      if (pending === c._saving) { c._dirty = false; trimChats(); }
      return result;
    }, e => {
      // A staged edit never changed the chat. Its failure must not block the next action.
      if (changes && pending === c._saving) { c._saving = previous; c._dirty = dirty; }
      throw e;
    });
  },
  async del(id) { await api("/app/v1/conversations/" + encodeURIComponent(id), { method: "DELETE" }); },
};

// What the server has of a chat. Everything else in it is new on this page.
function stored(c, revision, messages = c.messages) {
  c.revision = revision;
  c._stored = { title: c.title, assistantId: c.assistantId, messages: (messages || []).slice() };
}

async function storeChat(c, changes = null, again = true) {
  const messages = c.messages?.slice();
  try {
    const result = await api("/app/v1/conversations/" + encodeURIComponent(c.id), { method: "PUT", body: serialize({...c, ...changes}) });
    stored(c, result.revision, messages);
    if (changes?.title) c._stored.title = changes.title;
    keepUnsent(c.id);
    return result;
  } catch (e) {
    if (e.status !== 409 || !again) throw e;
    try { await catchUp(c); }
    catch (gone) {
      if (gone.status !== 404) throw gone;
      delete c.revision;  // deleted on another device, but still in use here
    }
    // A staged list of messages was made from the older ones. The next try starts from the current ones.
    if (changes?.messages) throw new Error("This chat changed on another device. Its newer messages are here now, so save again.");
    return storeChat(c, changes, false);
  }
}

const sameMessage = (a, b) => a.role === b.role && (a.createdAt === b.createdAt || (a.messageId && a.messageId === b.messageId));

// Another device went on with this chat: go on from there, with what is new on this page at the end.
async function catchUp(c) {
  const was = c._stored || { messages: [] }, mine = {};
  const theirs = await api("/app/v1/conversations/" + encodeURIComponent(c.id) + "?known=" + (c.revision || ""));
  if (!theirs.messages) return;  // nothing changed
  stored(theirs, theirs.revision);
  const added = (c.messages || []).filter(m => !was.messages.includes(m) && !theirs.messages.some(x => sameMessage(m, x)));
  for (const k of ["title", "assistantId"]) if (k in was && c[k] !== was[k]) mine[k] = c[k];
  delete c.memory;
  Object.assign(c, theirs, mine, { updated: Math.max(c.updated || 0, theirs.updated || 0),
                                   messages: [...theirs.messages, ...added] });
  if (c !== current) return;
  if (messageEdit && lastIndex("user") !== messageEdit.index) {  // newer questions came in: keep the text, but replace nothing
    messageEdit.draft ||= $("input").value;
    cancelEdit();
  }
  showAssistant(); renderMessages(); followLatest();
}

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

let chats = [];          // this account's chats: {id, title, updated, assistantId}
async function listChats() {
  const found = await Chats.list();
  const unsaved = c => c.id === current?.id || loadedChats.get(c.id)?._dirty;
  chats = [...chats.filter(c => unsaved(c) && !found.some(f => f.id === c.id)), ...found];
}
const loadedChats = new Map();
function trimChats() {
  // Keep the most recently used full chats. Failed writes stay recoverable.
  for (const [id, chat] of loadedChats) {
    if (loadedChats.size <= 6) break;
    if (chat !== current && !chat._dirty && !chat._generating) loadedChats.delete(id);
  }
}
function rememberChat(chat) {
  loadedChats.delete(chat.id);
  loadedChats.set(chat.id, chat);
  trimChats();
}
let searchHits = null;   // server search results while searching
let me = null;           // {user: {username, role, limits}, local, usage_today}
const setup = {};        // setup.known: resolved once the page has asked for the model, your account and your tools
setup.known = new Promise(done => { setup.done = done; });
const isAdmin = () => !!(me && me.user.role === "admin");
const canAdminister = () => isAdmin() && me.via !== "key";
// An admin, or a member whose role manages "documents" or "members". An app's key manages nothing.
const canManage = what => canAdminister() || !!me?.user.manages?.[what]?.length && me.via !== "key";
const lim = () => (me && me.user.role !== "admin" && me.user.limits) || {};
let current = null;      // the open chat {id, title, updated, messages}
let controller = null;   // AbortController while generating
let messageEdit = null;  // last message index and the unsent draft set aside while editing
let pendingImages = [];  // data URLs waiting to be sent
let pendingFiles = [];   // {name, text, tokens} documents waiting to be sent
let info = { vision: false, ctx: null, model: "" };
const canSearchWeb = () => isAdmin() || !!lim().web;


const DEFAULT_ASSISTANTS = [
  { id: "default", name: "Default", system: "", temp: 0.7, builtin: true },
  { id: "coder", name: "Coder", temp: 0.2,
    system: "You are an expert programmer. Give correct, complete, runnable code with short explanations. Point out bugs and edge cases. Ask for details only when they are really needed." },
  { id: "translator", name: "Translator", temp: 0.2,
    system: "You are a professional translator. Translate the user's text. If no target language is given, translate into English, or into the user's language if the text is already English. Keep the tone and formatting. Output only the translation." },
  { id: "researcher", name: "Researcher", temp: 0.4,
    system: "You answer questions accurately and concisely. Search the web for anything current or specific, compare sources, and cite them. Say clearly when you are not sure." },
];
let assistants;
try { assistants = JSON.parse(store.get("llm_assistants", "")); } catch { assistants = null; }
if (!Array.isArray(assistants) || !assistants.length) assistants = DEFAULT_ASSISTANTS.map(a => ({ ...a }));
const getAssistant = id => assistants.find(a => a.id === id) || assistants.find(a => a.id === "default") || DEFAULT_ASSISTANTS[0];
const saveAssistants = () => store.set("llm_assistants", JSON.stringify(assistants));

for (const id of ["system", "temperature", "maxTokens", "reasoning"]) {
  $(id).value = store.get("llm_" + id, $(id).value);
  $(id).addEventListener("change", () => { store.set("llm_" + id, $(id).value); if (id === "reasoning") renderMessages(); });
}

// Keep this tab's requests tied to the same account until a confirmed change reloads it.
const browserKey = store.get("llm_apiKey", "");
function headers() {
  const h = { "Content-Type": "application/json" };
  if (browserKey) h["Authorization"] = "Bearer " + browserKey;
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
// A reply may repeat HTML from a web page or a document. Only what formats text stays. An id or a name could stand in for a
// part of this page, because $() finds it, and a style or one of the page's classes could cover the page.
const REPLY_HTML = {
  ALLOWED_TAGS: ("a abbr b blockquote br caption code col colgroup dd del details div dl dt em h1 h2 h3 h4 h5 h6 hr i img input ins " +
    "kbd li mark ol p pre q s samp small span strong sub summary sup table tbody td tfoot th thead tr u ul var wbr").split(" "),
  ALLOWED_ATTR: "align alt checked class colspan disabled href open rowspan src start title type".split(" "),
  ALLOW_ARIA_ATTR: false, ALLOW_DATA_ATTR: false,
};
function renderMarkdown(el, text, plainCode = false) {
  if (!hasMd()) { el.textContent = text; el.style.whiteSpace = "pre-wrap"; return; }
  el.innerHTML = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }), REPLY_HTML);
  el.querySelectorAll("[class]").forEach(part => {      // only a code block's language
    if (!/^language-\S+$/.test(part.getAttribute("class"))) part.removeAttribute("class");
  });
  el.querySelectorAll("input").forEach(box => {         // only the boxes of a task list
    if (box.type === "checkbox") box.disabled = true; else box.remove();
  });
  // The page's policy blocks images from other sites (their address could carry chat text out): show a link.
  el.querySelectorAll("img").forEach(img => {
    if (/^(data|blob):/i.test(img.src) || img.src.startsWith(location.origin + "/")) return;
    const a = document.createElement("a");
    a.href = img.src; a.textContent = img.alt || img.src;
    img.replaceWith(a);
  });
  el.querySelectorAll("a").forEach(a => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
  if (plainCode) return; // No highlighting or code buttons while streaming, previewing or printing.
  el.querySelectorAll("pre > code").forEach(code => {
    if (window.hljs) { try { hljs.highlightElement(code); } catch {} }
    codeActions(code);
  });
}

// Text as a code block in Markdown, whatever backticks it holds.
function fenced(text, language) {
  const fence = "`".repeat(Math.max(3, ...(text.match(/`+/g) || []).map(run => run.length + 1)));
  return `${fence}${language}\n${text}\n${fence}`;
}

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); }
  catch {  // http on a LAN address has no clipboard API
    const focus = document.activeElement;
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    (btn?.closest("dialog[open]") || document.body).appendChild(ta);
    ta.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch {}
    ta.remove();
    focus.focus({preventScroll:true});
    if (!copied) return say("Select the text and copy it manually.", "Couldn't copy to the clipboard");
  }
  if (!btn || btn._copyFeedback) return;
  btn._copyFeedback = true;
  const use = btn.querySelector("use"), old = use ? use.getAttribute("href") : btn.textContent;
  const show = (picture, label) => {
    if (use) { use.setAttribute("href", picture); btn.setAttribute("aria-label", label); }
    else btn.textContent = label;
  };
  show("#i-check", "Copied");
  setTimeout(() => {
    show(old, use ? "Copy" : old);
    delete btn._copyFeedback;
  }, 1200);
}

const fmtK = n => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "K" : String(n);
function statsText(s) {
  if (!s) return "";
  const parts = [];
  if (s.tps) parts.push(s.tps + " tok/s");
  if (s.completion) parts.push(s.completion + (s.completion === 1 ? " token" : " tokens"));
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
function scrollDown() { if (followReply) $("chat").scrollTop = $("chat").scrollHeight; }
function btn(label, fn, title) {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = label; if (title) b.title = title;
  b.onclick = () => report(async () => fn(b)); return b;
}
// Runs an action a click started; if it fails, says so instead of leaving the page unchanged.
async function report(action) {
  try { await action(); } catch (e) { if (e?.name !== "AbortError") say(e.message || e); }
}

const readinessLabels = new Map([
  ["ok", "Ready"], ["loading", "Loading…"], ["restarting", "Restarting…"],
  ["draining", "Stopping…"], ["error", "Unavailable"], ["offline", "Offline"]
]);
let healthTimer, healthRequest, lastReady = 0;
function setReadiness(state) {
  const el = $("serverStatus");
  if (el.dataset.status === state) return;
  el.dataset.status = state;
  el.textContent = readinessLabels.get(state);
}

function engineChanging(state, refresh) {
  clearTimeout(healthTimer);
  healthRequest?.abort();
  healthRequest = null;
  setReadiness(state);
  healthTimer = setTimeout(refresh, 1500);
}

async function loadInfo(afterLoad = null) {
  clearTimeout(healthTimer);
  healthRequest?.abort();
  const request = healthRequest = new AbortController();
  const timeout = setTimeout(() => request.abort(), 8000);
  let state = "offline";
  try {
    const hr = await fetch("/health", { cache: "no-store", signal: request.signal });
    if (needSignIn(hr, false)) return;
    if (!hr.ok) throw new Error("Health check failed");
    const j = await hr.json();
    if (request !== healthRequest) return;
    $("appVersion").textContent = j.app_version ? "LLM Server v" + j.app_version : "LLM Server";
    info = { ...info, local: j.local, vision: !!j.vision, ctx: j.ctx, model: j.model };
    state = readinessLabels.has(j.status) ? j.status : "error";
    if (state === "ok" || state === "loading") loadQuality(j.model, j.embedding_model);
  } catch {
    if (request !== healthRequest) return;
    state = "offline";
  } finally {
    clearTimeout(timeout);
  }
  if (state === "ok") lastReady = Date.now();
  // Gone a moment ago: most likely an update or a restart, back within a minute.
  else if (state === "offline" && Date.now() - lastReady < 120000) state = "restarting";
  setReadiness(state);
  const retry = state !== "ok" && state !== "error";
  const delay = state === "ok" ? 15000 : state === "loading" ? 2000 : 3000;
  healthTimer = setTimeout(() => loadInfo(retry ? afterLoad : null), delay);
  if (!retry && typeof afterLoad === "function") afterLoad();
}

// Waits while the server restarts or loads its model (at most 3 minutes). True once it's ready after
// a wait; false if it didn't need one, so whatever went wrong wasn't a restart.
async function waitForServer(signal, status) {
  const end = Date.now() + 180000;
  for (let waited = false; ; waited = true) {
    let state = "offline";
    try {
      const r = await fetch("/health", { cache: "no-store", signal });
      if (r.status < 500) state = r.ok ? (await r.json()).status : "ok";
    } catch (e) { if (signal.aborted) throw e; }
    if (!["offline", "draining", "loading"].includes(state)) return waited && state === "ok";
    if (Date.now() > end) return false;
    status(state === "loading" ? "Loading the model…" : "The server is restarting…");
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
}

// During an update connections wait for the new version instead of failing: says so if `work` takes long.
async function sayIfHeld(work, signal, status) {
  let done = false, told = false;
  const slow = setTimeout(async () => {
    try { await fetch("/health", { cache: "no-store", signal: AbortSignal.timeout(2000) }); }
    catch { if (!done && !signal.aborted) { told = true; status("The server is restarting…"); } }
  }, 2000);
  try { return await work; }
  finally {
    done = true;
    clearTimeout(slow);
    if (told) status("Waiting for reply…");
  }
}

// Both callers reuse the original submission ID or durable run key on reconnect.
async function sendWhenReady(send, signal, status) {
  const end = performance.now() + 600000;
  while (true) {
    signal.throwIfAborted();
    let reply;
    try {
      reply = await sayIfHeld(send(), signal, status);
    } catch (e) {
      if (!(e instanceof TypeError) || !await waitForServer(signal, status) || performance.now() >= end) throw e;
      return send();
    }
    if (reply.status !== 503 || reply.headers.get("x-should-retry") === "false") return reply;
    const seconds = Number(reply.headers.get("retry-after"));
    if (!(seconds > 0 && Number.isFinite(seconds))) return reply;
    const delay = seconds * 1000 + Math.random() * Math.min(1000, seconds * 250);
    if (performance.now() + delay >= end) return reply;
    status("The server is busy. Trying again in a moment…");
    await new Promise(resolve => {
      const finish = () => { clearTimeout(timer); signal.removeEventListener("abort", finish); resolve(); };
      const timer = setTimeout(finish, delay);
      signal.addEventListener("abort", finish, { once: true });
    });
    signal.throwIfAborted();
    if (performance.now() >= end) return reply;
    await reply.body?.cancel();
  }
}

function needSignIn(r, usingKey = !!browserKey) {
  // Signing in cannot fix a revoked browser key. Keep Account accessible to clear it.
  if (r.status === 401 && !usingKey) { location.href = "/login"; return true; }
  if (r.status === 403 && r.headers.get("x-password-change") === "1") { location.href = "/login?change=1"; return true; }
  return false;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: headers() });
  needSignIn(r);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.detail || r.statusText), { status: r.status });
  return j;
}

// Above the message box, so the text stays readable.
function showComposerMenu(pop, button) {
  const top = Math.max($("form").getBoundingClientRect().top, Math.min(190, button.getBoundingClientRect().top));
  const left = button.getBoundingClientRect().left;
  pop.style.bottom = (window.innerHeight - top + 6) + "px";
  pop.style.maxHeight = Math.max(0, top - 14) + "px";
  pop.style.left = Math.max(8, Math.min(left, window.innerWidth - 296)) + "px";
  pop.hidden = false;
}
