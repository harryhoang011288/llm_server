// The steps of a plan during a reply and in its details afterwards.
// Step changes follow the chat stream. A revision replaces only future work.
"use strict";
const taskProgress = (() => {
  const inProgress = state => state === "active" || state === "retrying";

  function indicator(state) {
    const ns = "http://www.w3.org/2000/svg";
    const icon = document.createElementNS(ns, "svg");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("class", "stepBadge");
    icon.setAttribute("aria-hidden", "true");
    const ring = document.createElementNS(ns, "circle");
    ring.setAttribute("cx", "12");
    ring.setAttribute("cy", "12");
    ring.setAttribute("r", inProgress(state) ? "8.5" : "10");
    icon.appendChild(ring);
    if (state === "done" || state === "paused") {
      const path = document.createElementNS(ns, "path");
      path.setAttribute("d", state === "paused" ? "M9.5 8.5v7m5-7v7" : "M7.5 12.5l3.5 3.7 6-8.4");
      icon.appendChild(path);
    } else if (inProgress(state)) {
      const arc = ring.cloneNode();
      ring.setAttribute("class", "stepTrack");
      arc.setAttribute("class", "stepArc");
      icon.appendChild(arc);
    }
    return icon;
  }
  const history = new WeakMap();
  const expandedSteps = new WeakSet();
  const running = row => inProgress(row.state);
  const available = row => running(row) || row.state === "pending";
  const local = tool => ["answer", "prepare", "verify"].includes(tool);
  const human = tool => lookupWords[tool]?.name || {answer:"Answer", verify:"Check", prepare:"Prepare"}[tool] || tool.replaceAll("_", " ");

  function review(preview, signal) {
    const dialog = $("planEditor"), rows = $("planRows"), add = $("addAction");
    const tools = preview.available.filter(t => !local(t));
    const maxSteps = 8, limit = $("planLimit");
    let removed = null, serial = 0;
    rows.replaceChildren();
    function updateApproval() {
      const notice = $("planCount"), approve = $("approvePlan");
      const counts = new Set();
      if (preview.bullets) {
        for (const input of rows.querySelectorAll('[data-tool="answer"] textarea,[data-tool="verify"] textarea')) {
          const text = input.value.replace(/```[\s\S]*?```/g, "");
          const hits = [...text.matchAll(/\b([1-9]\d?)\s+(?:bullet(?:s| points?)?|gạch đầu dòng)\b/gi)];
          if (hits.length !== 1) continue;
          const [hit] = hits;
          if (/(?:\d\s*(?:[-–]|to|đến)|\b(?:at least|at most|up to|no more than|about|tối đa|ít nhất|khoảng))\s*$/i.test(text.slice(0, hit.index))
              || /^\s+(?:per|each|for each|mỗi|cho mỗi)\b/i.test(text.slice(hit.index + hit[0].length))) continue;
          if (+hit[1] !== preview.bullets) counts.add(+hit[1]);
        }
      }
      notice.hidden = !counts.size;
      approve.disabled = counts.size > 1 || !!rows.querySelector("textarea:invalid");
      const [count] = counts;
      notice.textContent = counts.size > 1 ? "Use one bullet count for the answer and its check."
        : counts.size ? "Your request asked for " + preview.bullets + " bullets. Approval changes both writing and review to " + count + "." : "";
      approve.textContent = counts.size === 1 ? "Approve " + count + (count === 1 ? " bullet" : " bullets") + " and run" : "Approve and run";
    }
    rows.oninput = updateApproval;
    // Older browsers lack field-sizing. Refit on edits and width changes.
    function fit(field) {
      if (CSS.supports("field-sizing", "content") || !field.clientWidth) return;
      field.style.height = "auto";
      field.style.height = field.scrollHeight + "px";
    }
    const resize = new ResizeObserver(() => rows.querySelectorAll("textarea").forEach(fit));
    const refresh = () => {
      const full = rows.children.length >= maxSteps;
      $("planSteps").textContent = rows.children.length + " of " + maxSteps + " steps";
      add.disabled = !tools.length || full;
      limit.hidden = !add.disabled;
      limit.textContent = !tools.length ? "No tools are available for this request." :
        full ? "Remove a tool to add another." : "";
      if (full) removed = null;  // A new tool used the last slot.
      $("toolUndo").hidden = !removed;
      $("removedTool").textContent = removed ? human(removed.row.dataset.tool) + " removed" : "";
      for (const [i, row] of Array.from(rows.children).entries()) {
        row.querySelector("textarea").setAttribute("aria-label", "Step " + (i + 1));
        row.querySelector("select")?.setAttribute("aria-label", "Allowed tool for step " + (i + 1));
        row.querySelector("button")?.setAttribute("aria-label", "Remove tool from step " + (i + 1));
      }
      updateApproval();
    };
    function insert(label, tool, before = null) {
      const row = document.createElement("div"), title = document.createElement("textarea");
      row.dataset.tool = tool;
      title.rows = 1;
      title.value = label;
      title.placeholder = "Describe this step";
      title.maxLength = 120;
      title.required = true;
      const hint = document.createElement("small");
      hint.id = "stepHint" + ++serial;
      title.setAttribute("aria-describedby", hint.id);
      function validate() {
        const label = title.value.trim();
        const error = !label ? "Add a description before approval." :
          label.includes("<") ? "Use plain text without the < character." :
          /\p{C}|[^\S ]/u.test(label) ? "Use plain text on one line." : "";
        title.setCustomValidity(error);
        title.setAttribute("aria-invalid", String(!!error));
        hint.textContent = error || title.value.length + " of " + title.maxLength;
        hint.title = error ? "" : hint.textContent + " characters";
      }
      validate();
      // Enter in a label must not implicitly approve the plan and start tool calls.
      title.onkeydown = e => {
        if (e.key !== "Enter" || e.isComposing) return;
        e.preventDefault();
        if (title.validity.valid) (row.nextElementSibling?.querySelector("textarea") ||
          rows.querySelector("textarea:invalid") || $("approvePlan")).focus();
      };
      title.oninput = () => {
        // Labels may wrap visually, but the server accepts a single line.
        if (title.value.includes("\n")) title.value = title.value.replaceAll("\n", " ");
        validate();
        fit(title);
        if (!title.validity.valid) hint.scrollIntoView({block:"nearest"});
      };
      if (local(tool)) {
        const type = document.createElement("span");
        type.textContent = human(tool);
        row.append(type, title);
      } else {
        const select = document.createElement("select");
        for (const name of tools) select.add(new Option(human(name), name));
        select.value = tool;
        select.onchange = () => { row.dataset.tool = select.value; };
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "×";
        remove.onclick = () => {
          const next = row.nextElementSibling || row.previousElementSibling;
          removed = {row, index:[...rows.children].indexOf(row)};
          row.remove();
          refresh();
          (next?.querySelector("textarea") || add).focus();
        };
        row.append(select, title, remove);
      }
      row.append(hint);
      rows.insertBefore(row, before);
      refresh();
      return title;
    }
    preview.plan.forEach((text, i) => insert(text, preview.plan_tools[i]));
    const steps = () => Array.from(rows.children, row => ({
      tool: row.dataset.tool, label: row.querySelector("textarea").value.trim()
    }));
    const original = JSON.stringify(steps());
    $("undoTool").onclick = () => {
      if (!removed) return;
      const {row, index} = removed;
      removed = null;
      rows.insertBefore(row, rows.children[index] || null);
      refresh();
      const field = row.querySelector("textarea");
      fit(field);
      field.focus();
    };
    add.onclick = () => insert("", tools[0], rows.querySelector('[data-tool="answer"]')).focus();
    return new Promise(resolve => {
      dialog.returnValue = "";
      const cancel = () => dialog.close("cancel");
      $("cancelPlan").onclick = async () => {
        if (JSON.stringify(steps()) !== original && !await ask({
          title: "Discard plan edits?", message: "Your changes will be lost and the plan won’t run.",
          action: "Discard edits", cancel: "Keep editing", danger: true
        })) return;
        if (!signal.aborted) cancel();
      };
      signal.addEventListener("abort", cancel, {once:true});
      dialog.onclose = () => {
        signal.removeEventListener("abort", cancel);
        resize.disconnect();
        removed = null;
        $("undoTool").onclick = null;
        const edited = steps();
        rows.replaceChildren();
        resolve(dialog.returnValue === "approve" ? edited : null);
      };
      dialog.showModal();
      if (!CSS.supports("field-sizing", "content")) resize.observe(rows);
    });
  }

  function select(rows, current) {
    for (const row of rows) {
      if (row === current) row.state = "active";
      else if (running(row)) row.state = "pending";
    }
  }

  function revise(m, labels, tools, steps) {
    const previous = m.progress || [];
    const past = previous.filter(row => !available(row));
    if (steps?.length) {
      // Retain evidence on a revision, including the previous attempt at a failed lookup.
      const upcoming = steps.filter(s => s.state === "pending" || !past.some(row => row.id === s.id));
      m.plans = [...(m.plans || []), labels];
      m.progress = [...past, ...upcoming.map(s => ({
        id: s.id, label: s.label || human(s.tool), tool: s.tool, criterion: s.criterion,
        state: s.state === "active" ? "pending" : s.state, dependencies: s.depends_on
      }))];
      select(m.progress, m.progress.find(available));
      return;
    }
    const upcoming = labels.map((label, i) => ({
      label, tool: tools?.[i] || "", state: "pending"
    })).filter(row => !past.some(old => old.state === "done" && old.label === row.label && old.tool === row.tool));
    if (!upcoming.some(row => row.tool === "answer")) {
      if (upcoming.length && !upcoming.at(-1).tool) upcoming.at(-1).tool = "answer";
      else upcoming.push({label: "Write the answer", tool: "answer", state: "pending"});
    }
    m.plans = [...(m.plans || []), labels];
    m.progress = [...past, ...upcoming];
    select(m.progress, upcoming[0]);
  }

  // Preparation ends at the first tool call or the first visible answer text.
  function prepared(rows) {
    const row = rows.find(step => step.tool === "prepare" && step.state === "active");
    if (row) row.state = "done";
  }

  function toolEvent(m, event, index) {
    const rows = m.progress;
    if (!rows) return;
    prepared(rows);
    const name = toolName(event);
    let step = (event.step_id && rows.findLast(row => row.id === event.step_id))
      || rows.find(row => available(row) && row.tool === name && row.result === index)
      || rows.find(row => available(row) && row.result == null && row.tool === name);
    if (!step) {
      step = rows.find(row => available(row) && !row.tool);
      if (step) step.tool = name;
      else {
        const label = lookupWords[name]?.step || "Run " + name.replaceAll("_", " ");
        step = {label, tool: name, state: "pending"};
        const at = rows.findIndex(available);
        rows.splice(at < 0 ? rows.length : at, 0, step);
      }
    }
    for (const row of rows) if (running(row) && row.result == null) row.state = "pending";
    step.state = "active";
    if (event.step_id) step.id = event.step_id;
    step.result = index;
    if (event.status === "paused") { step.state = "paused"; return; }
    if (event.retry) step.state = "retrying";
    if (event.status !== "searching") {
      const empty = ["docs", "web"].includes(event.kind) && !event.results?.length;
      step.state = event.status !== "done" ? "failed" :
        event.outcome === "partial" ? "partial" : empty || event.outcome === "insufficient" ? "insufficient" : "done";
      if (event.also_completed && step.state === "done") {
        const sibling = rows.find(row => row.id === event.also_completed);
        if (sibling) {
          sibling.result = index;
          sibling.state = "done";
        }
      }
      if (!rows.some(running)) select(rows, rows.find(available));
    }
  }

  function answering(m) {
    const rows = m.progress;
    if (!rows || m.stage === "waiting" || m.assessment) return;
    prepared(rows);
    const answer = rows.find(row => row.tool === "answer");
    if (answer && available(answer) && !running(answer)) select(rows, answer);
  }

  function applyStepReport(rows, report) {
    for (const action of report.steps || []) {
      // A retry can share an ID with an earlier failed attempt.
      const row = rows.findLast(r => r.id === action.id);
      if (row && ["done", "skipped", "insufficient", "partial", "failed", "waiting"].includes(action.state)) {
        row.state = action.state;
      }
    }
  }

  function stage(m, name, report) {
    m.stage = name || "";
    // An unplanned tool can also ask for clarification.
    if (!m.progress && !["standard", "deep"].includes(m.runMode)) return;
    if (name === "budget") {
      if (!m.progress) revise(m, ["Prepare the plan"], ["answer"]);
      return;
    }
    if (name === "waiting") {
      if (!m.progress) revise(m, ["Clarify the request"], ["answer"]);
      for (const row of m.progress) {
        if (available(row)) row.state = row.tool === "answer" ? "waiting" : "skipped";
      }
      return;
    }
    if (!m.progress) return;
    if (name === "recovering") {
      const next = m.progress.find(row => available(row) && !local(row.tool));
      if (next) select(m.progress, next);
      return;
    }
    if (name === "drafting" || name === "continuing") { answering(m); return; }
    // Unknown stages from older saved turns must not advance the review.
    if (!report && !["checking", "correcting", "rechecking", "escalating"].includes(name)) return;
    prepared(m.progress);
    const verify = m.progress.find(row => row.tool === "verify");
    const draft = m.progress.find(row => row.tool === "answer");
    if (report) {
      m.assessment = report;
      m.verification = report.notes;
      // Older reports only give an overall verdict.
      if (verify) verify.state = report.state;
      if (draft) draft.state = report.state;
      applyStepReport(m.progress, report);
      return;
    }
    if (!verify) return;
    // The draft is ready when review starts, even if its text is held until after review.
    if (draft && available(draft)) draft.state = "done";
    select(m.progress, verify);
    if (name === "correcting") verify.state = "retrying";
  }

  function finish(m) {
    for (const event of m.searches || []) {
      if (event.status === "searching") {
        if (m.finish === "paused") { event.status = "paused"; continue; }
        event.status = "error";
        event.error = m.finish === "stopped" ? "Stopped" : "Interrupted";
      }
    }
    if (!m.progress) return;
    const success = m.finish === "stop" && !!m.answer?.trim();
    if (success && !m.assessment) answering(m);
    const gap = m.progress.some(row => row.state === "insufficient" || row.state === "partial" || row.state === "failed");
    for (const row of m.progress) {
      if (!available(row)) continue;
      if (success && row.tool === "answer") row.state = m.assessment?.state || (gap ? "insufficient" : "done");
      else if (success) row.state = "skipped";
      else if (m.finish === "paused" || m.limit) row.state = running(row) ? "paused" : "pending";
      else if (running(row)) {
        row.state = m.finish === "length" ? "paused" : m.finish === "stopped" ? "stopped" : "failed";
      } else row.state = "skipped";
    }
  }

  function conflictValues(conflict) {
    return Object.entries(conflict.values).map(([n, v]) => "[" + n + "] " + v).join(" vs ");
  }

  // A completed check can still flag a problem. Pick the finding that helps
  // the reader first, leaving the rest with the expanded checks.
  function reviewIssue(m) {
    const report = m.assessment;
    if (!report || m.finish !== "stop" || !m.answer?.trim() || m.limit || report.state === "waiting" ||
        m.stage === "waiting" || m.status === "waiting_input") return;
    const mixed = report.confidence === "mixed";
    const limited = report.confidence === "limited";
    if (!mixed && !limited && report.state !== "insufficient") return;
    const heading = mixed ? "Conflicting sources" : limited ? "Limited evidence" : "Needs review";
    const notes = Array.isArray(report.notes) ? report.notes.filter(note => typeof note === "string" && note.trim()) : [];
    const finding = notes.find(note => !/^(Calculator result:|Model review was inconclusive|Full model review skipped)/.test(note));
    let reason = finding?.replace(/^Use exactly (\d+ bullet points?)\.$/, "The answer doesn’t have exactly $1.");
    if (!reason && mixed && report.conflicts?.[0]?.values) reason = conflictValues(report.conflicts[0]);
    if (!reason) reason = limited || mixed ? "Check the answer against the sources." : "The checks couldn’t confirm this answer.";
    return {heading, reason, notes: notes.filter(note => note !== finding)};
  }

  function details(m, row, label, issue) {
    const event = m.searches?.[row.result];
    const box = document.createElement("details"), title = document.createElement("summary");
    const lines = [];
    if (row.criterion) lines.push(row.criterion);
    if (event?.cached) lines.push("Used a recent result for the same inputs.");
    if (event?.reused) lines.push("Restored from the saved plan.");
    if (event && event.status !== "searching" && event.status !== "paused") {
      if (Number.isFinite(event.elapsed_ms)) {
        const count = event.result_count || 0;
        const duration = event.elapsed_ms < 1000 ? Math.round(event.elapsed_ms) + " ms" :
          (event.elapsed_ms / 1000).toFixed(1) + " s";
        lines.push((count ? count + (count === 1 ? " result · " : " results · ") : "") + duration);
      }
      if (row.dependencies?.length) {
        const names = row.dependencies.map(id => m.progress.find(r => r.id === id)?.label).filter(Boolean);
        if (names.length) lines.push("Depends on " + names.join(", "));
      }
      if (event.query) lines.push(event.query);
      if (event.error && !(row.state === "paused" && event.error === "Interrupted")) lines.push(event.error);
      if (event.summary) lines.push(event.summary);
      if (event.coverage?.next_part) lines.push("Next unread part " + event.coverage.next_part + " of " + event.coverage.total + ".");
      if (row.state === "insufficient") lines.push("No usable result returned.");
      for (const source of event.results || []) {
        if (!/^(https?:\/\/|\/api\/kb\/file\/)/i.test(source.url)) continue;
        const link = document.createElement("a");
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "[" + source.n + "] " + source.title;
        const finder = { duckduckgo: "DuckDuckGo", brave: "Brave" }[source.source];
        lines.push(link);
        if (finder) lines.push("Found by " + finder);
        if (source.passage) lines.push(shorten(source.passage, 320));
      }
      for (const file of event.files || []) {
        if (!/^\/api\/files\/[\w-]+$/.test(file.url)) continue;
        const link = document.createElement("a");
        link.href = file.url;
        link.download = file.name;
        link.textContent = "Download " + file.name;
        lines.push(link);
      }
      if (!lines.length) lines.push("Tool finished.");
    } else if (row.tool === "verify" && m.assessment) {
      if (m.assessment.escalated) lines.push("An extra review checked this answer.");
      if (m.assessment.kind) lines.push("Review using " + m.assessment.kind + ".");
      if (m.assessment.corrected) lines.push("Corrected and checked again.");
      const assessment = m.assessment;
      if (assessment.confidence && !(issue && ["limited", "mixed"].includes(assessment.confidence))) {
        const confidence = {matched:"Cited details match the excerpts", mixed:"Sources disagree",
          limited:"Limited evidence", unassessed:"No claim-level confidence estimate"};
        lines.push(confidence[assessment.confidence]);
      }
      for (const part of assessment.parts || []) {
        lines.push("Part " + part.part + (part.matched ? " · matched" : " · check coverage"));
      }
      for (const row of assessment.claims || []) {
        lines.push(row.status + " · " + row.claim + " " + row.sources.map(n => "[" + n + "]").join(" "));
      }
      for (const conflict of assessment.conflicts || []) {
        const values = conflictValues(conflict);
        if (values !== issue?.reason) lines.push("Sources disagree · " + values);
      }
      if (!issue) {
        lines.push(...(assessment.notes || []));
        if (!assessment.notes?.length) lines.push("No issues flagged by these checks.");
      }
    } else if (row.tool === "answer" && m.finish && m.answer) lines.push(shorten(m.answer, 320));
    else if (row.tool === "prepare" && row.state === "done") lines.push("Request reviewed. Work started.");
    const canCancel = !local(row.tool) && available(row) && planningOn() && m.planId && !m.recoveryIssue && row.id &&
      !messageEdit && m === current?.messages.at(-1) && (m._pause || !controller) &&
      m.progress.findLast(r => r.id === row.id) === row;
    if (!lines.length && !canCancel) return null;
    title.append(label);
    box.append(title);
    for (const line of lines) {
      const p = document.createElement("div");
      p.append(line);
      box.append(p);
    }
    if (canCancel) {
      const bar = document.createElement("div");
      bar.className = "planTools";
      bar.append(btn("Cancel step", () => changePlan(m, "cancel", row)));
      box.append(bar);
    }
    return box;
  }

  function displayState(m, row) {
    // A completed review can flag limited evidence. Preserve that verdict in the
    // report and step details without treating the draft or review as unfinished.
    if (row.state === "insufficient" && m.finish === "stop" && m.answer?.trim()) {
      if (row.tool === "answer" || (row.tool === "verify" && m.assessment)) return "done";
    }
    return row.state || "pending";
  }

  // A step can move when the server revises the plan. Follow its identity, not its list position.
  function rememberFocus(root) {
    const active = document.activeElement;
    const pause = active?.closest(".planBar");
    if (pause && root.contains(pause)) {
      return () => {
        const replacement = root.querySelector(".planBar");
        if (replacement?._step === pause._step) replacement.firstElementChild.focus({preventScroll:true});
      };
    }
    const panel = active?.closest(".taskPlan");
    const step = panel && active.closest("details")?._step;
    if (!step || !root.contains(active)) return;
    return () => {
      const panels = Array.from(document.querySelectorAll(".taskPlan"));
      const updated = panels.find(p => p._step === panel._step);
      if (!updated) return;
      const group = Array.from(updated.querySelectorAll("details")).find(d => d._step === step) || updated;
      const target = Array.from(group.querySelectorAll("a, button")).find(el =>
        (el.href && el.href === active.href) || (el.tagName === "BUTTON" && el.textContent === active.textContent));
      (target || group.firstElementChild).focus({preventScroll:true});
    };
  }

  const stepStatus = {partial:"Partly read", failed:"Failed", insufficient:"Insufficient evidence", paused:"Paused", skipped:"Skipped",
    stopped:"Stopped", waiting:"Waiting for input"};

  // Background turns store public steps. Older turns have only the last plan
  // and the initial step states. Use the live event handlers for both shapes.
  function restore(m) {
    if (m.progress) return;
    const plans = m.plans?.length ? m.plans : Array.isArray(m.plan) && m.plan.length ? [m.plan] : [];
    if (!plans.length) {
      if (m.status === "waiting_input" || m.stage === "waiting") stage(m, "waiting");
      else if (m.limit) stage(m, "budget");
      return;
    }
    if (!m.steps?.length && !m.plan && !m.assessment?.steps) return;
    const steps = m.assessment?.steps || m.steps;
    revise(m, plans.at(-1), m.plan_tools, steps);
    m.plans = plans;
    for (const [i, event] of (m.searches || []).entries()) toolEvent(m, event, i);
    if (m.assessment) stage(m, "", m.assessment);
    else if (m.status === "waiting_input") stage(m, "waiting");
    else if (m.finish === "stop" && m.verification?.length) {
      // A legacy warning is evidence that the review ran. Never infer success
      // from a step still pending in the original plan.
      stage(m, "", {state:m.status === "completed" ? "done" : "insufficient", notes:m.verification});
    } else if (m.stage) stage(m, m.stage);
    if (m.finish) finish(m);
  }

  // Keep Pause outside the disclosure so it stays available when the list is closed.
  function pauseControls(panel, m) {
    if (!planningOn() || !m.planId || !m._pause || m !== current?.messages.at(-1)) {
      panel._pauseBar?.remove();
      delete panel._pauseBar;
      return;
    }
    if (!panel._pauseBar) {
      const bar = document.createElement("div");
      bar.className = "planBar";
      bar._step = m;
      bar.append(btn("Pause plan", () => changePlan(m, "pause")));
      panel.after(bar);
      panel._pauseBar = bar;
    }
    if (!m.estimateEnd || panel._pauseBar.querySelector("small")) return;
    const eta = document.createElement("small");
    panel._pauseBar.append(eta);
    const tick = () => {
      const seconds = Math.ceil((m.estimateEnd - Date.now()) / 1000);
      eta.textContent = seconds > 0 ? "About " + seconds + " s left" : "Taking longer than usual";
      if (seconds > 0) setTimeout(() => { if (eta.isConnected && m._pause) tick(); }, 1000);
    };
    tick();
  }

  // Keep the inline bar's space when it scrolls behind the header. Removing
  // it would shift the text being read and move the scroll threshold.
  const dock = $("planDock"), jump = $("jumpToPlan"), pause = $("dockPause");
  let livePlan, frame;
  function positionDock() {
    frame = null;
    const bar = livePlan?._pauseBar;
    const anchor = bar?.firstElementChild || livePlan;
    if (!anchor?.isConnected) return;
    const show = anchor.getBoundingClientRect().bottom <= $("bars").getBoundingClientRect().bottom;
    const focused = document.activeElement;
    bar?.classList.toggle("docked", show);
    if (dock.hidden === !show) return;
    dock.hidden = !show;
    if (show && focused === anchor) pause.focus({preventScroll:true});
    if (!show && focused === pause) anchor.focus({preventScroll:true});
    if (!show && focused === jump) livePlan.firstElementChild.focus({preventScroll:true});
  }
  function scheduleDock() {
    if (livePlan && !frame) frame = requestAnimationFrame(positionDock);
  }
  $("chat").addEventListener("scroll", scheduleDock, {passive:true});
  const sizes = new ResizeObserver(scheduleDock);
  for (const id of ["bars", "chat", "messages"]) sizes.observe($(id));
  jump.onclick = () => {
    const title = livePlan.firstElementChild;
    const step = livePlan.open && livePlan.querySelector('li:is([data-state=active], [data-state=retrying])');
    title.focus({preventScroll:true});
    (step || title).scrollIntoView({block:"center"});
  };
  pause.onclick = () => report(() => changePlan(livePlan._step, "pause"));
  function clearDock() {
    livePlan?._pauseBar?.classList.remove("docked");
    livePlan = null;
    dock.hidden = true;
    jump.querySelector(".stepBadge")?.remove();
    $("dockStep").textContent = $("dockCount").textContent = "";
    jump.removeAttribute("aria-label");
  }
  function trackPlan(panel, count) {
    const step = panel.querySelector(".planCurrent");
    if (!step) { clearDock(); return; }
    livePlan = panel;
    if (!jump.querySelector(".stepBadge")) jump.prepend(indicator("active"));
    $("dockStep").textContent = step.textContent;
    $("dockCount").textContent = count;
    jump.setAttribute("aria-label", "Show plan, " + step.textContent + ", " + count);
    pause.hidden = !panel._pauseBar;
    scheduleDock();
  }

  function update(panel, m, streaming) {
    if (!streaming) restore(m);
    if (!m.plans?.length) return;
    // A chat saved midstream may be opened after a server or browser restart.
    if (m.planId && !m.finish && !m._pause && !streaming) {
      for (const row of m.progress || []) if (running(row)) row.state = "paused";
    }
    if (m.finish && m.progress && m.assessment?.steps) applyStepReport(m.progress, m.assessment);
    const version = m.plans.length - 1;
    const rows = m.progress || m.plans[version].map(label => ({label}));
    const states = rows.map(row => displayState(m, row));
    const key = [version, m.stage, m.finish, !!m._pause, m.planId, m.estimateEnd, m.searches?.length, ...states].join(",");
    const active = rows.findIndex(running);
    if (streaming && active >= 0) {
      const status = {continuing:"Continuing the answer…",
        recovering:"Checking missing results", escalating:"Reviewing the draft",
        correcting:"Correcting the draft", rechecking:"Checking the correction", checking:"Checking the draft"};
      const text = status[m.stage] || rows[active].label;
      if ($("replyStatus").textContent !== text) replyStatus(text, !status[m.stage]);
    }
    if (panel.dataset.version === key) return;
    const refocus = rememberFocus(panel);
    const first = panel.hidden;
    panel.hidden = false;
    // Collapse once on completion unless someone is reviewing a step or an earlier plan.
    const done = states.filter(state => state === "done").length;
    const issue = !streaming && reviewIssue(m);
    panel._complete = rows.length > 0 && done === rows.length;
    const settled = panel._complete || !!issue;
    const previous = history.get(m);
    if (first || previous?.settled !== settled) {
      const expanded = settled ? previous?.open && [...rows, ...m.plans].some(row => expandedSteps.has(row))
        : streaming || (m === current?.messages.at(-1) && !!m.progress);
      panel.open = previous?.settled === settled ? previous.open : expanded;
      history.set(m, {settled, open: panel.open});
    }
    // Native toggle events can arrive after a chat redraw has detached this panel.
    // Observe the open attribute before the next paint, keeping the current completion state.
    if (first) {
      panel._step = m;
      new MutationObserver(changes => {
        for (const {target} of changes) {
          if (!target.isConnected) continue;
          if (target === panel) history.get(m).open = panel.open;
          else if (target.open) expandedSteps.add(target._step);
          else expandedSteps.delete(target._step);
        }
      }).observe(panel, {attributes: true, attributeFilter: ["open"], subtree: true});
    }
    panel.dataset.version = key;
    const title = document.createElement("summary");
    const count = m.progress ? done + " of " + rows.length + " complete" :
      rows.length + (rows.length === 1 ? " step" : " steps");
    const prefix = version ? "Updated plan" : m.approved ? "Approved plan" : "Plan";
    const notice = m.limit ? " · " + (m.limit === "time" ? "Time limit" : "Token limit") :
      m.status === "interrupted" ? " · Interrupted" :
      m.planId && (m.finish === "paused" || (!m.finish && !m._pause)) ? " · Paused" : "";
    const progress = prefix + " · " + count + notice;
    title.textContent = progress;
    panel.classList.toggle("needsReview", !!issue);
    panel.querySelector(".planReport")?.remove();
    if (issue) {
      const line = (className, textContent) => Object.assign(document.createElement("span"), {className, textContent});
      title.replaceChildren(line("issueHeading", issue.heading), line("issueReason", issue.reason),
        line("showChecks", "Show checks"), line("hideChecks", "Hide checks"));
    } else if (active >= 0 && !m.finish) {
      const currentStep = document.createElement("span");
      currentStep.className = "planCurrent";
      const others = rows.filter(running).length - 1;
      const label = rows[active].label + (others ? " and " + others + " more" : "");
      currentStep.append(indicator(rows[active].state), document.createTextNode(label));
      title.append(currentStep);
    } else if (!streaming && (m.assessment?.state === "waiting" || m.stage === "waiting")) {
      title.textContent += " · Waiting for input";
    } else if (!streaming && m.assessment?.confidence && m.assessment.confidence !== "unassessed") {
      title.textContent += " · " + ({matched:"Evidence matched", limited:"Limited evidence",
        mixed:"Conflicting sources"}[m.assessment.confidence] || "");
    } else if (!streaming && m.assessment?.state === "insufficient") {
      title.textContent += " · Needs review";
    }
    const list = document.createElement("ol");
    list.setAttribute("aria-label", "Task steps");
    for (const [index, row] of rows.entries()) {
      const item = document.createElement("li");
      const badge = indicator(states[index]);
      const label = document.createElement("span");
      label.textContent = row.label;
      const status = stepStatus[states[index]];
      if (status) label.append(Object.assign(document.createElement("span"), {className:"stepStatus", textContent:status}));
      const box = details(m, row, label, issue);
      if (box) {
        box._step = row;
        box.open = expandedSteps.has(row);
      }
      item.append(badge, box || label);
      item.dataset.state = states[index];
      const description = status || (states[index] === "done" ? "Done" : running(row) ? "In progress" : "Not done");
      item.setAttribute("aria-label", row.label + ", " + description);
      list.appendChild(item);
    }
    pauseControls(panel, m);
    if (first) panel.append(title, list);
    else {
      panel.firstElementChild.replaceChildren(...title.childNodes);
      panel.querySelector("ol").replaceWith(list);
    }
    if (issue) {
      const report = document.createElement("div");
      report.className = "planReport";
      report.textContent = progress;
      for (const note of issue.notes) report.append(Object.assign(document.createElement("div"), {textContent:note}));
      list.before(report);
    }
    // Keep an expanded revision open while later steps stream in.
    for (let i = panel.querySelectorAll(":scope > details").length; i < version; i++) {
      const earlier = document.createElement("details");
      earlier._step = m.plans[i];
      earlier.open = expandedSteps.has(earlier._step);
      const heading = document.createElement("summary");
      heading.textContent = i ? "Revision " + i : "Original plan";
      const old = document.createElement("ol");
      for (const text of m.plans[i]) {
        const item = document.createElement("li");
        item.append(indicator(), document.createTextNode(text));
        old.appendChild(item);
      }
      earlier.append(heading, old);
      panel.appendChild(earlier);
    }
    if (current?._generating && m === current.messages.at(-1)) trackPlan(panel, count);
    refocus?.();
  }
  return {revise, toolEvent, answering, finish, update, review, stage, rememberFocus, clearDock};
})();

