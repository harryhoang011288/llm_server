// Sending: generating replies, attachments, the message box and the chat's toggles.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function repeatedEnding(text) {
  const lines = text.slice(-3000).trim().split(/\n+/).slice(-3).map(v => v.trim());
  return lines.length === 3 && lines[0].length >= 24 && new Set(lines).size === 1;
}
// cont: an assistant message to continue (it was cut off at max tokens).
async function changePlan(m, action, row = null) {
  if (!planningOn() || m !== current?.messages.at(-1) || !m.planId || (controller && !m._pause)) return;
  const command = {id:m.planId, action};
  if (row) command.step = row.id;
  // Abort frees the slot. The server commits evidence before announcing it.
  if (m._pause) await m._pause();
  if (action === "pause" || controller || m !== current?.messages.at(-1)) return;
  await generate(null, cutEarly(m) ? moreTokens() : null, {previous:m, command});
}

async function generate(cont = null, maxOverride = null, recovery = null, reconnect = null) {
  followLatest();
  const chat = current;  // the reply belongs to this chat even if you switch away
  const planning = !cont && planningOn();
  if (recovery && !planning) return;
  const review = planning && !reconnect && !recovery && $("reviewPlan").checked;
  const m = cont || { role: "assistant", createdAt: Date.now(), answer: "", reasoning: null, stats: null };
  const base = cont ? { answer: m.answer, completion: (m.stats && m.stats.completion) || 0 } : null;
  // Retry and plan recovery replace a turn. Keep the answer if the new request never gets going.
  const last = chat.messages.at(-1);
  let previous = !cont && !reconnect && last?.role === "assistant" ? last : null;
  if (last?.role === "user") delete last._planCancelled;
  if (previous && reading?.message === previous) stopReading();
  if (reconnect) {
    m.runId = m.messageId = m.backgroundRun = reconnect;
    m.approved = last.approved;
    m.useSpecialists = last.useSpecialists;
    chat.messages[chat.messages.length - 1] = m;
  } else if (previous) {
    if (recovery) m.approved = previous.approved;
    chat.messages[chat.messages.length - 1] = m;
  } else if (!cont) chat.messages.push(m);
  if (cont) taskProgress.answering(m);
  chat._generating = true;
  let complete = false, terminal = false, queued = false;
  const pendingKey = "llm_run_" + chat.id;
  let durable = !!reconnect;
  const background = reconnect || (!cont && $("backgroundRuns").checked);
  const started = performance.now();
  const active = controller = new AbortController();
  let release, paused = false;
  const stopped = new Promise(resolve => { release = resolve; });
  if (!cont) m._pause = () => { paused = true; active.abort(); return stopped; };
  setBusy(true);
  renderMessages();
  replyStatus("Waiting for reply…");
  // A progress frame can arrive before the browser dispatches the user's scroll event.
  const viewport = $("chat");
  let followedTop = viewport.scrollTop;
  const respectScroll = () => {
    if (followReply && viewport.scrollTop < followedTop - 1 &&
        viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop >= 48) {
      followReply = false;
      $("latest").hidden = false;
    }
  };
  // The server shows some answers as a draft while it checks them. The checked text then takes its place.
  let raw = "", draft = "", t0 = 0, pieces = 0, usage = null, tps = null, failed = null, timer = null, finish = null;
  let outdated = false;
  const refused = async (status, detail) => {
    // E.g. Retry on a page that still shows an older state. "Already submitted" is about this request, not the chat.
    if (status === 409 && chat.revision && !detail.startsWith("Already submitted")) {
      outdated = true; recovery = previous = null;
      await catchUp(chat);
      return new Error("This chat changed on another device. Here is its current state.");
    }
    return new Error(detail);
  };
  const apply = () => {
    const p = splitThink(raw || draft);
    if (!raw && draft) m._draft = true; else delete m._draft;
    if (base) m.answer = base.answer + p.answer;  // any new reasoning is dropped
    else { m.reasoning = p.reasoning; m.answer = p.answer; }
    return p;
  };
  let answering = false, answerStart = 0;
  const paint = () => {
    timer = null;
    const p = apply();
    const visible = p.answer.slice(answerStart).trimStart();
    if (!answering && visible && !"<think>".startsWith(visible)) {
      answering = true;
      taskProgress.answering(m);
    }
    if (chat === current && controller === active) {
      respectScroll();
      // Upload errors for the next message can appear below the live reply.
      let reply = $("messages").lastElementChild;
      while (reply?.classList.contains("error")) reply = reply.previousElementSibling;
      reply?._update?.(true, p.thinking);
      scrollDown();
      followedTop = viewport.scrollTop;
    }
  };
  paint();
  const waiting = text => { if (controller === active && chat === current) replyStatus(text); };
  try {
    // Right after the page opened, what this account may use isn't known yet. Stop ends the wait.
    // Use the committed revision even if several saves were queued in this tab.
    const cancelled = new Promise(resolve => active.signal.addEventListener("abort", resolve));
    // The server answers from the saved chat, so a save that failed is tried again.
    const saved = (chat._saving || Promise.resolve()).catch(() => Chats.put(chat));
    await sayIfHeld(Promise.race([Promise.all([setup.known, saved]), cancelled]), active.signal, waiting);
    if (active.signal.aborted) return;
    let system = chatSystem(chat);
    const options = answerOptions(chat);
    // Leave the template's reasoning mode to the model for ordinary replies.
    if (cont || !(isAdmin() || lim().thinking)) {
      options.chat_template_kwargs = { enable_thinking: false };
    } else if (!options.quality_profile) {
      // A new system message would suppress the server's answer profile.
      const guidance = "Answer straightforward questions directly. Use deeper reasoning only when the task needs it.";
      system = system ? system + "\n\n" + guidance : guidance;
    }
    const sql = !cont && sqlMode();      // the server leaves out the web, documents and files then (app-database.js)
    const request = {
        conversation_id: chat.id, revision: chat.revision, continuation: !!cont, system,
        use_previews: tableToolOn(),
        stream: true, queue_updates: true, task_plan: planning,
        planning_mode: cont ? undefined : recovery?.previous.runMode || (planning ? "on" : "off"),
        verify_answers: !cont,
        ...options,
        ...(sql && { database_only: true }),
        web_search: !cont && !sql && canSearchWeb(),
        knowledge_base: docsOn && !cont && !sql ? (docsCols && docsCols.length ? docsCols : true) : false,
        server_tools: !cont,
        office_tools: !cont && !sql,
        office_file_ids: cont ? [] : officeFileIds(chat),
        timezone: userZone(),
        file_ids: chatFileIds(chat),
        max_tokens: maxOverride || parseInt($("maxTokens").value) || 4096,
    };
    if (planning && !reconnect) {
      request.plan_checkpoint = !!recovery || planCheckpoints;
      request.plan_specialists = m.useSpecialists = recovery?.previous.useSpecialists ?? specialistRoles;
      if (recovery) request.resume_plan = recovery.command;
    }
    if (review) {
      replyStatus("Preparing plan…");
      const proposed = await fetch("/app/v1/chat/completions", {
        method: "POST", headers: headers(), signal: active.signal,
        body: JSON.stringify({...request, stream: false, plan_preview: true}),
      });
      if (needSignIn(proposed)) return;
      if (!proposed.ok) throw new Error((await proposed.json()).detail || "Plan preview unavailable");
      const preview = await proposed.json();
      if (!preview.plan?.length) throw new Error("No plan received. Nothing was run.");
      if (controller !== active || chat !== current || active.signal.aborted) return;
      replyStatus("Waiting for approval");
      const edited = await taskProgress.review(preview, active.signal);
      if (!edited || active.signal.aborted || controller !== active || chat !== current) {
        if (!edited && !active.signal.aborted && last?.role === "user") last._planCancelled = true;
        return;
      }
      request.approved_plan = edited;
      request.planning_mode = preview.mode;
      m.approved = true;
      replyStatus("Starting approved plan…");
    }
    let r;
    if (background) {
      if (!reconnect) {
        // Persist the identity before sending. A lost response can be retried
        // with the same body without duplicating inference or tool calls.
        const prior = store.get(pendingKey, "").split("/");
        const key = prior[0] === chat.revision && prior[1] ? prior[1] : uid();
        store.set(pendingKey, chat.revision + "/" + key);
        const start = async () => {
          const created = await sendWhenReady(() => fetch("/app/v1/runs", {
            method: "POST", headers: {...headers(), "Idempotency-Key": key}, body: JSON.stringify(request),
          }), active.signal, waiting);
          if (needSignIn(created)) return;
          const result = await created.json();
          if (!created.ok) {
            if (created.status < 500) store.set(pendingKey, "");
            throw await refused(created.status, result.detail || "Cannot start background work");
          }
          return result;
        };
        let result;
        try { result = await start(); }
        catch (e) {
          if (!(e instanceof TypeError || e instanceof SyntaxError)) throw e;
          result = await start();
        }
        if (!result) return;
        durable = true;
        m.runId = m.messageId = m.backgroundRun = result.run_id;
        stored(chat, result.revision);
        store.set(pendingKey, "");
      }
      r = await fetch("/app/v1/runs/" + encodeURIComponent(m.backgroundRun) + "/events",
                      {headers: headers(), signal: active.signal});
      if (r.status === 404) terminal = true;
    } else {
      const submission = uid();
      r = await sendWhenReady(() => fetch("/app/v1/chat/completions", {
        method: "POST", headers: {...headers(), "X-Submission-ID": submission}, signal: active.signal,
        body: JSON.stringify(request),
      }), active.signal, waiting);
    }
    if (needSignIn(r)) return;
    if (!r.ok) {
      let msg = r.status + " " + r.statusText;
      try { msg = (await r.json()).detail || msg; } catch {}
      throw await refused(r.status, msg);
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
        if (data === "[DONE]") { complete = true; continue; }
        const j = JSON.parse(data);
        queued = !!j.queue_position;
        if (j.error) {
          if (!durable) throw new Error(j.error.message);
          failed = j.error.message;
        }
        if (j.status && j.type === "run." + j.status) {
          terminal = true;
          m.status = j.status;
          if (j.revision) stored(chat, j.revision);
          if (!["completed", "incomplete", "waiting_input"].includes(j.status))
            throw new Error(failed || "Background run " + j.status);
        }
        if (Array.isArray(j.verification)) m.verification = j.verification;
        if (controller === active && j.queue_position) replyStatus("Queue position " + j.queue_position
          + (j.wait_seconds > 1 ? ", about " + (j.wait_seconds < 100 ? j.wait_seconds + " s" : Math.round(j.wait_seconds / 60) + " min") : ""));
        if (controller === active && (j.role || j.choices?.[0]?.delta?.role)) replyStatus(cont ? "Continuing…" : "Starting…");
        if (j.planning_mode) {
          m.planningMode = j.planning_mode;
          m.runMode ||= j.planning_mode;
          if (j.estimate_ms) m.estimateEnd = Date.now() + j.estimate_ms;
          if (controller === active) replyStatus(j.planning_mode === "fast" ? "Generating…" : "Planning…");
        }
        if (j.limit) m.limit = j.limit;
        if (j.stage || j.assessment) {
          if (j.specialist) {
            taskProgress.specialize(m, j.specialist, j.local);
            if (controller === active && m.specialist) replyStatus(m.specialist + "…");
          } else taskProgress.stage(m, j.stage, j.assessment);
          if (j.stage === "drafting" || j.stage === "recovering") draft = "";
          clearTimeout(timer);
          paint();
        }
        if (Array.isArray(j.plan)) {
          if (j.plan.length) {
            if (j.plan_id) m.planId = j.plan_id;
            taskProgress.revise(m, j.plan, j.plan_tools, j.steps);
            if (m.planId && !durable) void save(chat);
            answering = false;
            clearTimeout(timer);
            paint();
          }
          if (controller === active && !j.plan.length) replyStatus("Generating…");
        }
        if (j.usage) usage = j.usage;
        if (j.tokens_per_second) tps = j.tokens_per_second;
        finish = j.finish_reason || j.choices?.[0]?.finish_reason || finish;
        if (j.search) {  // the model is searching the web
          if (!m.progress && controller === active && j.search.status !== "searching") replyStatus("Reviewing results…");
          draft = "";
          answerStart = splitThink(raw).answer.length;
          answering = false;
          m.searches = m.searches || [];
          const sIdx = m.searches.findIndex(x => x.status === "searching" && (j.search.event_id
            ? x.event_id === j.search.event_id : x.query === j.search.query && x.tool === j.search.tool && x.kind === j.search.kind));
          taskProgress.toolEvent(m, j.search, sIdx < 0 ? m.searches.length : sIdx);
          if (sIdx >= 0) m.searches[sIdx] = j.search; else m.searches.push(j.search);
          clearTimeout(timer);
          paint();
        }
        const piece = j.type === "text.delta" ? j.text : j.choices?.[0]?.delta?.content;
        if (j.type === "text.draft") {
          if (!t0) t0 = performance.now();
          draft += j.draft;
          if (!timer) timer = setTimeout(paint, Math.min(300, 80 + draft.length / 50));
        }
        if (piece) {
          if (!t0) t0 = performance.now();
          if (!m.progress && controller === active && !$("replyStatus").hidden) replyStatus();
          pieces += j.pieces || 1; raw += piece;
          if (!timer) timer = setTimeout(paint, Math.min(300, 80 + raw.length / 50));
        }
      }
    }
    if (!complete && !active.signal.aborted) failed = "Reply stream ended unexpectedly. Retry to get a complete response.";
  } catch (e) {
    if (e.name !== "AbortError") failed = e.message;
  } finally {
    if (m.backgroundRun && active.signal.aborted && !active.detach && !terminal) {
      try {
        const action = paused ? "/pause" : "/cancel";
        const stoppedRun = await api("/app/v1/runs/" + encodeURIComponent(m.backgroundRun) + action, {method: "POST"});
        if (stoppedRun.revision) stored(chat, stoppedRun.revision);
        m.status = stoppedRun.status;
        terminal = true;
      } catch (e) { failed = "Could not confirm cancellation. Reopen this chat to check progress."; }
    }
    if (terminal || complete) delete m.backgroundRun;
    chat._generating = false;
    delete m._pause;
    release();
    clearTimeout(timer);
    if (!raw && draft) {  // stopped or cut off before the check: keep what you saw
      raw = draft;
      m.verification = ["Draft, not checked"];
    }
    apply();
    delete m._draft;
    const secs = t0 ? (performance.now() - t0) / 1000 : 0;
    if (raw || m.progress) {
      m.finish = paused ? "paused" : active.signal.aborted ? "stopped" : failed ? "error" : finish || "stop";
      taskProgress.finish(m);
      m.stats = {
        model: info.model || "",
        elapsedMs: Math.round(performance.now() - started),
        firstMs: t0 ? Math.round(t0 - started) : null,
        repeated: repeatedEnding(m.answer),
        autoReason: !cont && !!m.reasoning,
        tps: tps || (secs > 0.3 ? +(pieces / secs).toFixed(1) : null),
        completion: ((usage && usage.completion_tokens) || pieces || 0) + (base ? base.completion : 0) || null,
        total: (usage && usage.total_tokens) || null,
      };
    }
    // A local plan can arrive before the first model slot. Stopping in that
    // queue should leave no empty reply. Keep explicit pauses and tool work.
    const stoppedBeforeWork = queued && active.signal.aborted && !paused && !recovery && !m.searches?.length;
    if (!durable && !raw && !base && !m.backgroundRun) {
      if (previous && (!m.planId || stoppedBeforeWork)) chat.messages[chat.messages.indexOf(m)] = previous;
      else if (!m.progress || stoppedBeforeWork) chat.messages.splice(chat.messages.indexOf(m), 1);
    }
    if (controller !== active) { if (!durable) await save(chat); return; }
    controller = null;
    // Draw the finished reply before Send comes back, so the button never says "done"
    // while the last pieces are still unformatted (saving can take a moment).
    if (chat === current) {
      respectScroll();
      renderMessages();
      if (raw) updateMeter(m.stats);
      if (raw && !active.signal.aborted && !failed && $("autoRead").checked && m.answer) toggleRead(m);
      if (failed) showError(failed, !m.runId && !outdated);
      if (followReply && [document.body, $("send")].includes(document.activeElement)) $("input").focus({ preventScroll: true });
    }
    setBusy(false);
    if (!durable && !outdated && !store.get(pendingKey, "")) await save(chat, !!failed);
  }
}

function suggestedTitle(message) {
  return shorten((message.text || message.files?.[0]?.name || "Image").replace(/\s+/g, " "), 48);
}

function sendMessage() {
  // requestSubmit() from Enter can bypass a disabled submit button.
  if ($("send").disabled) return;
  const text = $("input").value.trim().normalize("NFC");  // the server compares names and values with those in files
  if (!text && !pendingImages.length && !pendingFiles.length) return;
  if (!current) newChat();
  keepUnsent(current.id, text);
  const message = { role: "user", createdAt: Date.now(), text, images: pendingImages, files: pendingFiles };
  // Follow changes to the first question only while the chat still has its automatic title.
  if (!current.messages.length || (messageEdit?.index === 0 && current.title === suggestedTitle(current.messages[0])))
    current.title = suggestedTitle(message);
  if (messageEdit) {
    const i = messageEdit.index;
    if (reading && current.messages.indexOf(reading.message) >= i) stopReading();
    current.messages.splice(i);
    if (current.memory && current.memory.upto >= i) delete current.memory;
    endEdit();
  } else {
    $("input").value = ""; saveDraft();
    pendingImages = []; pendingFiles = [];
  }
  autoGrow();
  renderAttachments();
  followLatest();
  current.messages.push(message);
  const chat = current;
  const prep = controller = new AbortController();
  setBusy(true);
  save(chat, true);  // generate() waits for it and reports a failure
  renderMessages();
  ensureMemory(chat, prep.signal).finally(() => {
    if (controller !== prep) return;
    controller = null;
    if (prep.signal.aborted) { setBusy(false); renderMessages(); return; }
    generate();
  });
}

// The limit ended the reply while the model was thinking or writing a file. It starts again with more room.
const cutEarly = m => m.finish === "length" && (!m.answer || m.stage === "waiting");
const moreTokens = () => Math.min((parseInt($("maxTokens").value) || 4096) * 2, 32768);

function continueLast(m) {
  if (controller) return;
  // Retry and more room replace this reply (see generate()).
  if (!m.answer || cutEarly(m)) { generate(null, moreTokens()); return; }
  generate(m);
}

function retry() {
  if (controller || messageEdit) return;
  generate();
}

function editLast() {
  if (controller || messageEdit) return;
  const i = lastIndex("user");
  if (i < 0) return;
  if (pendingFiles.some(f => f.loading)) return say("Wait for the attachments to finish loading before editing.");
  cancelListening();
  saveDraft();
  messageEdit = { index: i, draft: $("input").value, images: pendingImages, files: pendingFiles };
  const m = current.messages[i];
  $("editBar").hidden = false;
  $("input").setAttribute("aria-describedby", "editLabel");
  $("send").title = "Resend edited message (Enter)";
  $("input").value = m.text; autoGrow();
  pendingImages = (m.images || []).slice(); pendingFiles = (m.files || []).slice(); renderAttachments();
  renderMessages();
  $("input").focus();
}

function endEdit() {
  if (!messageEdit) return;
  $("editBar").hidden = true;
  $("input").removeAttribute("aria-describedby");
  $("input").value = messageEdit.draft;
  pendingImages = messageEdit.images;
  pendingFiles = messageEdit.files;
  messageEdit = null;
}

function cancelEdit() {
  cancelListening();
  endEdit();
  autoGrow();
  renderAttachments();
  setBusy(false);
  renderMessages();
  $("input").focus();
}
$("cancelEdit").onclick = cancelEdit;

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
    img.onerror = () => { URL.revokeObjectURL(url); rej(new Error(`Couldn't read ${file.name}. Try it as a JPEG or PNG picture.`)); };
    img.src = url;
  });
}

async function addFiles(files) {
  // Register the whole batch before awaiting anything. Leaving the chat or
  // removing a chip also removes queued work from this draft.
  const ocr = $("ocrInput").checked;
  const batch = [];
  let slots = MAX_IMAGES - pendingImages.length, imageError = "";
  for (const file of files) {
    const image = !ocr && file.type.startsWith("image/");
    if (image && (!info.vision || slots <= 0)) {
      imageError = info.vision ? `Up to ${MAX_IMAGES} images per message.` :
        "This model can't read images (no vision file loaded).";
      continue;
    }
    if (image) slots--;
    const chip = { name: file.name.normalize("NFC"), text: null, tokens: 0, loading: true };
    pendingFiles.push(chip);
    batch.push({file, image, chip});
  }
  if (imageError) showError(imageError);
  renderAttachments();
  for (const {file, image, chip} of batch) {
    if (!pendingFiles.includes(chip)) continue;
    if (image) await addImage(file, chip);
    else await addDocument(file, chip);
  }
}

async function addDocument(f, chip) {
  try {
    const fd = new FormData();
    fd.append("file", f);
    fd.append("keep", "true");  // the server keeps the original a few days, for tools (analyze_table)
    const h = headers(); delete h["Content-Type"];
    const r = await fetch("/app/v1/files/extract", { method: "POST", headers: h, body: fd });
    if (!pendingFiles.includes(chip) || needSignIn(r)) return;
    const j = await r.json().catch(() => ({}));
    if (!pendingFiles.includes(chip)) return;
    if (!r.ok) throw new Error(j.detail || r.statusText);
    // The instructions, the tools and the answer need room too.
    const ctx = info.ctx || 8192, limit = Math.floor(ctx - Math.min(ctx * 0.3, 5000));
    // A big spreadsheet the server kept comes with a preview (its first rows): with analyze_table on,
    // the model gets the preview and the tool reads the whole file. Too big for the context: preview always.
    const big = j.tokens_estimate > limit;
    // A kept document can still be read in slices or converted by the Office tools.
    if (big && !j.preview && j.id && myTools.some(t => t.source === "Office MCP")) {
      while (j.tokens_estimate > limit) {
        j.text = shorten(j.text, Math.floor(j.text.length * Math.min(0.95, limit / j.tokens_estimate)));
        j.tokens_estimate = estTok(j.text);
      }
      j.text += "\n[Preview only]";
      j.truncated = true;
    } else if (big && !j.preview) {
      throw new Error(`${f.name} has about ${fmtK(j.tokens_estimate)} tokens. The model can take a file of up to ` +
                      `${fmtK(limit)}. Try a shorter file or a section of it.`);
    }
    Object.assign(chip, { text: j.text, tokens: j.tokens_estimate, truncated: j.truncated, loading: false });
    if (j.id) chip.id = j.id;
    if (j.preview) Object.assign(chip, { preview: j.preview, previewTokens: j.preview_tokens, previewOnly: big });
  } catch (e) {
    if (!pendingFiles.includes(chip)) return;
    pendingFiles = pendingFiles.filter(x => x !== chip);
    showError("Couldn't read " + f.name + ": " + e.message);
  }
  renderAttachments();
}

function fileChip(f, onRemove) {
  const c = document.createElement("span");
  c.className = "chip" + (f.loading ? " loading" : "");
  const n = document.createElement("span"); n.className = "n"; n.textContent = f.name; n.title = f.name;
  const k = document.createElement("span"); k.className = "k";
  k.textContent = f.loading ? "reading…" : "~" + fmtK(fileTokens(f)) + " tokens" +
    (usesPreview(f) ? ", first rows" : f.truncated ? ", first part" : "");
  const text = Object.assign(document.createElement("span"), { className: "txt" });
  text.append(n, k);
  c.append(icon("file"), text);
  if (onRemove) c.appendChild(iconBtn("close", "Remove " + f.name, onRemove, "Remove"));
  return c;
}

async function addImage(file, chip) {
  try {
    const src = await resizeImage(file);
    if (!pendingFiles.includes(chip)) return;
    if (pendingImages.length >= MAX_IMAGES) throw new Error(`Up to ${MAX_IMAGES} images per message.`);
    pendingImages.push(src);
  } catch (e) {
    if (!pendingFiles.includes(chip)) return;
    showError(e.message);
  }
  pendingFiles = pendingFiles.filter(x => x !== chip);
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
    d.append(im, iconBtn("close", "Remove image", () => { pendingImages.splice(i, 1); renderAttachments(); }, "Remove"));
    box.appendChild(d);
  });
  pendingFiles.forEach(f => box.appendChild(fileChip(f, () => {
    pendingFiles = pendingFiles.filter(x => x !== f); renderAttachments(); })));
  const tok = pendingFiles.reduce((a, f) => a + (fileTokens(f) || 0), 0);
  if (info.ctx && tok > info.ctx * 0.6) {
    const n = document.createElement("div"); n.className = "att-note";
    n.textContent = `Attached files use about ${fmtK(tok)} of ${fmtK(info.ctx)} context tokens; long chats may get cut off.`;
    box.appendChild(n);
  }
  box.classList.toggle("has", pendingImages.length + pendingFiles.length > 0);
  $("send").disabled = !controller && pendingFiles.some(f => f.loading);
}

function view(src) { $("viewer").querySelector("img").src = src; $("viewer").showModal(); }

function autoGrow() {
  const t = $("input");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 220) + "px";
}

$("form").addEventListener("submit", e => {
  e.preventDefault();
  if (controller) { controller.abort(); return; }
  sendMessage();
});
$("input").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!controller) $("form").requestSubmit(); }
});
$("input").addEventListener("input", autoGrow);
$("input").addEventListener("paste", e => {
  const data = e.clipboardData, files = [...(data?.files || [])];
  // Cells copied in Excel come with a picture of them. The model needs the text.
  const copied = data?.getData("text/plain").trim() && ["text/html", "text/rtf"].some(t => data.types.includes(t));
  if (!files.length || (copied && files.every(f => f.type.startsWith("image/")))) return;
  e.preventDefault(); addFiles(files);
});
// A phone's file picker shows folders first, so offer its photos and camera as well.
$("attachBtn").onclick = () => {
  if (!matchMedia("(pointer: coarse)").matches || !(info.vision || $("ocrInput").checked)) return $("fileInput").click();
  openMenu($("attachBtn"), [
    { label: "Photos", run: () => $("photoInput").click() },
    { label: "Camera", run: () => $("cameraInput").click() },
    { label: "Files", run: () => $("fileInput").click() }]);
};
for (const id of ["fileInput", "photoInput", "cameraInput"])
  $(id).onchange = () => { addFiles([...$(id).files]); $(id).value = ""; };
const chatEl = $("col");
for (const type of ["dragover", "drop"]) document.addEventListener(type, e => {
  // Dragged text goes into the message box as usual.
  if (e.defaultPrevented || !e.dataTransfer?.types.includes("Files")) return;
  const here = chatEl.contains(e.target);
  e.preventDefault();  // beside the chat, the browser would open the file in place of this page
  if (!here) e.dataTransfer.dropEffect = "none";
  chatEl.classList.toggle("drag", here && type === "dragover");
  if (here && type === "drop") addFiles([...e.dataTransfer.files]);
});
chatEl.addEventListener("dragleave", () => chatEl.classList.remove("drag"));
$("viewer").onclick = () => $("viewer").close();
$("newChat").onclick = $("headerNew").onclick = newChat;
$("search").oninput = onSearch;
document.querySelector(".welcome").onclick = e => {
  const starter = e.target.closest(".starters button");
  if (!starter) return;
  const input = $("input");
  input.value = starter.dataset.prompt + input.value;
  input.dispatchEvent(new Event("input"));
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
};
function showAssistant() {
  const sel = $("assistant");
  sel.innerHTML = "";
  for (const a of assistants) sel.appendChild(new Option(a.name, a.id));
  sel.appendChild(new Option("Manage assistants…", "__manage"));
  sel.value = getAssistant(current && current.assistantId).id;
  showQuality();
}
$("assistant").onchange = () => {
  const v = $("assistant").value;
  if (v === "__manage") { showAssistant(); openAssistants(); return; }
  const a = getAssistant(v);
  current.assistantId = a.id;
  showQuality();
  store.set("llm_assistant", a.id);
  if (current.messages.length) save();
};
