// Usage statistics.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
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
