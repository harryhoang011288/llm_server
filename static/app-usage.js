// Usage statistics.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
let monitorSession = 0;
function openUsage() {
  $("usageTitle").textContent = isAdmin() ? "Usage" : "Your usage";
  openSheet("usage");
  $("liveMonitor").hidden = !canAdminister() || !!browserKey;
  $("liveBody").replaceChildren();
  $("liveStatus").textContent = "Loading…";
  monitorSession++;
  if (!$("liveMonitor").hidden) refreshMonitor(monitorSession);
  loadUsage();
}

function planningStats(box, modes, info) {
  const table = document.createElement("table");
  table.className = "stats";
  table.setAttribute("aria-label", "Answer plans by requested mode");
  table.innerHTML = '<tr><th>Answer plans</th><th class="n">Fast</th><th class="n">Auto</th>' +
    '<th class="n">Standard</th><th class="n">Deep</th></tr>';
  const ratio = (a, b) => b ? a + "/" + b : "—";
  const ms = n => n == null ? "—" : n < 1000 ? Math.round(n) + " ms" : (n / 1000).toFixed(2) + " s";
  for (const [label, value] of [
    ["Complete", m => ratio(m.complete, m.requests)],
    ["Tools succeeded", m => ratio(m.successes, m.tools)],
    ["Corrections accepted", m => ratio(m.repairs, m.attempts)],
    ["Evidence flags", m => ratio(m.flagged, m.checked)],
    ["Escalated to Deep", m => m.escalated || "—"],
    ["Planning", m => ms(m.planning_ms)],
    ["First token", m => ms(m.first_ms)],
    ["First draft", m => ms(m.draft_ms)],
    ["First final text", m => ms(m.final_ms)],
    ["First final text p95", m => ms(m.p95_final_ms)],
    ["Generated tokens", m => m.generated_tokens ?? "—"],
    ["Total time", m => ms(m.total_ms)],
    ["Total time p95", m => ms(m.p95_total_ms)]
  ]) {
    const row = table.insertRow();
    row.insertCell().textContent = label;
    for (const mode of ["fast", "auto", "standard", "deep"]) {
      const cell = row.insertCell();
      cell.className = "n";
      cell.textContent = value(modes[mode]);
    }
  }
  box.append(table, info("Last 128 chats per mode since startup · Medians unless marked p95 · Times include queueing. First token includes visible web drafts."),
    info("Complete means a finished reply with no unresolved checks. Evidence flags indicate possible unsupported claims. " +
      "Use the bilingual benchmark to measure accuracy."));
}

async function refreshMonitor(session) {
  const visible = () => session === monitorSession && isAdmin() && $("usage").open;
  if (!visible()) return;
  try {
    const m = await api("/app/v1/monitor");
    if (!visible()) return;
    const box = $("liveBody"), cards = document.createElement("div"), counts = m.counts;
    cards.className = "cards";
    const card = (label, value) => {
      const c = document.createElement("div");
      c.className = "card";
      c.append(Object.assign(document.createElement("div"), { className: "v", textContent: value }),
               Object.assign(document.createElement("div"), { className: "l", textContent: label }));
      cards.append(c);
    };
    const gib = ram => (ram.used_mib / 1024).toFixed(1) + " / " + (ram.total_mib / 1024).toFixed(1);
    if (m.host) {
      card("CPU", m.host.cpu_percent == null ? "—" : m.host.cpu_percent + "%");
      card("RAM · GiB", gib(m.host));
    }
    if (m.gpu) {
      card("GPU", m.gpu.busy_percent == null ? "—" : m.gpu.busy_percent + "%");
      card("VRAM · GiB", gib(m.gpu));
    }
    card("Inference / limit", m.inference_occupied + " / " + m.limit);
    for (const o of m.others) card(o.name + (o.ready ? "" : " · not ready"), o.active + " / " + o.limit);
    card("Workflows", m.active);
    card("Waiting on tools", m.parked - m.returning);
    card("Resuming", m.returning);
    if (m.context_capacity) card("Context reserved", m.context_reserved.toLocaleString() + " / " + m.context_capacity.toLocaleString());
    card("Chats waiting", m.waiting);
    card("Embeddings waiting", m.embedding_waiting);
    for (const [name, worker] of Object.entries(m.workers))
      card(name[0].toUpperCase() + name.slice(1) + " workers", worker.active + " / " + worker.limit);
    card("Median speed", m.samples.tokens_per_second.p50 == null ? "—" : m.samples.tokens_per_second.p50.toFixed(1) + " tok/s");
    const table = document.createElement("table");
    table.className = "stats";
    table.innerHTML = '<tr><th>Timing</th><th class="n">P50</th><th class="n">P95</th><th class="n">P99</th></tr>';
    for (const [key, label] of [["queue_seconds", "Queue"], ["ttft_seconds", "Time to first token"],
                                ["first_output_seconds", "First output"],
                                ["first_answer_seconds", "First visible answer"],
                                ["tool_wait_seconds", "Tool wait"],
                                ...["interactive", "background", "summary", "continuation"].map(w => [w + "_queue_seconds", "Queue · " + w]),
                                ["generation_seconds", "Generation"]]) {
      const row = table.insertRow();
      row.insertCell().textContent = label;
      for (const q of ["p50", "p95", "p99"]) {
        const v = m.samples[key][q], cell = row.insertCell();
        cell.className = "n";
        cell.textContent = v == null ? "—" : v < 1 ? Math.round(v * 1000) + " ms" : v.toFixed(2) + " s";
      }
    }
    const info = text => Object.assign(document.createElement("div"), { className: "hint", textContent: text });
    box.replaceChildren(cards, table, info("Latest 512 samples · Time to first token includes queue time. First output excludes it."),
      info("Since start · " + counts.completed + " completed · " + counts.failed + " failed · " +
        counts.timed_out + " timed out · " + counts.cancelled + " cancelled · " + counts.rejected + " rejected"),
      info("Restarts · " + m.engine_restarts + " chat · " + m.embedding_restarts + " embedding" +
        (m.cache_ratio == null ? "" : " · " + Math.round(m.cache_ratio * 100) + "% of prompt tokens reused")));
    if (m.measured_prompts) {
      box.append(info("Prefix cache · " + m.cache_hits + " of " + m.measured_prompts +
        " measured prompts reused tokens · " + m.cached_tokens.toLocaleString() + " / " +
        m.measured_prompt_tokens.toLocaleString() + " tokens reused"));
    } else box.append(info("Prefix cache · No measurements reported yet"));
    if (m.ctx && m.requested_ctx && m.ctx !== m.requested_ctx)
      box.append(info("Context · " + m.ctx.toLocaleString() + " active / " + m.requested_ctx.toLocaleString() + " requested"));
    if (m.draft) {
      const d = m.draft;
      box.append(info("Draft · " + (d.depth ? d.depth + " tokens per step" : "paused") +
        (d.recent_acceptance == null ? "" : " · " + Math.round(d.recent_acceptance * 100) + "% recently accepted") +
        (d.adaptive ? " · automatic" : " · fixed") +
        (d.next_depth === d.depth ? "" : " · next idle target " + (d.next_depth || "pause"))));
    }
    if (m.gpu) {
      const g = m.gpu;
      box.append(info("GPU 0 · " + (g.busy_percent == null ? "" : g.busy_percent + "% busy · ") +
        g.used_mib + " / " + g.total_mib + " MiB used · " +
        (m.adaptive ? "Adaptive limit " + m.limit + " of " + m.parallel : "Fixed limit")));
    } else if (m.adaptive) box.append(info("GPU readings unavailable · Limit " + m.limit + " of " + m.parallel));
    if (m.planning) planningStats(box, m.planning, info);
    $("liveStatus").textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (e) {
    if (visible()) $("liveStatus").textContent = "Update failed";
  }
  if (visible()) setTimeout(() => refreshMonitor(session), 5000);
}

let usageRequest = 0;
async function loadUsage() {
  const request = ++usageRequest;
  const box = $("uBody"); box.innerHTML = '<div class="hint">Loading…</div>';
  let j;
  try { j = await api("/api/stats?days=" + $("uDays").value); }
  catch (e) {
    if (request === usageRequest) box.textContent = e.message;
    return;
  }
  if (request !== usageRequest) return;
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
    const now = new Date(), d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i, 12);  // days of 23 or 25 hours too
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
  chart.setAttribute("role", "img");
  chart.setAttribute("aria-label", `Tokens per day, ${days[0]} to ${days.at(-1)}. The most in a day was ${fmtK(max)}.`);
  box.appendChild(chart);
  const xs = document.createElement("div"); xs.className = "chart-x";
  xs.innerHTML = `<span>${days[0]}</span><span>${days[days.length - 1]}</span>`; box.appendChild(xs);
  const table = (title, rows, key) => {
    const h = document.createElement("h3"); h.textContent = title; box.appendChild(h);
    const wide = Object.assign(document.createElement("div"), { className: "cells scroll" });
    const tb = document.createElement("table"); tb.className = "stats";
    tb.innerHTML = '<tr><th></th><th class="n">Requests</th><th class="n">Tokens in</th><th class="n">Tokens out</th><th class="n">Avg speed</th><th class="n">Errors</th></tr>';
    for (const r of rows) {
      const tr = document.createElement("tr");
      [r[key] || "(unknown)", r.requests, fmtK(r.prompt_tokens || 0), fmtK(r.completion_tokens || 0),
       r.avg_tps ? r.avg_tps + " tok/s" : "–", r.errors || 0].forEach((v, i) => {
        const td = document.createElement("td"); td.textContent = v; if (i) td.className = "n"; tr.appendChild(td); });
      tb.appendChild(tr);
    }
    wide.appendChild(tb); box.appendChild(wide);
  };
  if (!j.mine && j.by_user && j.by_user.length > 1) table("By user", j.by_user, "user");
  table("By app", j.by_client, "client");
  table("By model", j.by_model, "model");
  table("By type", j.by_endpoint, "endpoint");
}
$("usageBtn").onclick = () => fromSettings(openUsage);
$("uDays").onchange = loadUsage;
