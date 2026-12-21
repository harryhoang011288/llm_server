// Saving a chat: Markdown (a .md file) or PDF (the browser's print dialog, "Save as PDF"; nothing to install).
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
async function chatFor(meta) {
  let c = loadedChats.get(meta.id);
  if (!c) { c = await Chats.get(meta.id); c.messages = c.messages || []; loadedChats.set(c.id, c); }
  return c;
}
function exportFileName(chat, ext) {
  const base = (chat.title || "chat").replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 80);
  return (base || "chat") + ext;
}
function exportDate(t) {
  const d = new Date(t || Date.now()), p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function sourcesOf(m) { return (m.searches || []).flatMap(x => x.results || []); }

// The chat as Markdown. Reasoning requires explicit opt-in; images are noted, not embedded.
function chatMarkdown(chat, includeReasoning = false) {
  const withReasoning = includeReasoning && $("reasoning").value !== "hide";
  const out = [`# ${chat.title || "Chat"}`, "", `*Saved from LLM Chat on ${exportDate()}*`, ""];
  for (const m of chat.messages) {
    if (m.role === "user") {
      out.push("## You", "");
      const notes = [];
      if (m.images && m.images.length) notes.push(m.images.length === 1 ? "1 image" : `${m.images.length} images`);
      for (const f of m.files || []) notes.push(f.name);
      if (notes.length) out.push(`*Attached: ${notes.join(", ")}*`, "");
      out.push(m.text || "", "");
    } else {
      out.push("## Assistant", "");
      if (withReasoning && m.reasoning)
        out.push("<details><summary>Reasoning</summary>", "", m.reasoning, "", "</details>", "");
      out.push(m.answer || "", "");
      const made = (m.searches || []).flatMap(x => x.files || []);
      if (made.length) out.push(`*Files made: ${made.map(f => f.name).join(", ")}*`, "");
      const found = sourcesOf(m);
      if (found.length) {
        out.push("Sources:", "");
        for (const r of found) out.push(`${r.n}. [${(r.title || r.url).replace(/[[\]]/g, "")}](${r.url})`);
        out.push("");
      }
    }
  }
  return out.join("\n");
}
function downloadText(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
async function exportMarkdown(meta, includeReasoning = false) {
  try { const c = await chatFor(meta); downloadText(exportFileName(c, ".md"), chatMarkdown(c, includeReasoning), "text/markdown;charset=utf-8"); }
  catch (e) { alert("Couldn't save this chat: " + e.message); }
}

// PDF: the chat is laid out in #printView (only it is printed), then the print dialog opens.
async function exportPdf(meta, includeReasoning = false) {
  let c;
  try { c = await chatFor(meta); } catch (e) { alert("Couldn't open this chat: " + e.message); return; }
  const view = $("printView"); view.innerHTML = "";
  const h = document.createElement("h1"); h.textContent = c.title || "Chat";
  const sub = document.createElement("div"); sub.className = "pv-sub"; sub.textContent = `Saved from LLM Chat on ${exportDate()}`;
  view.append(h, sub);
  const withReasoning = includeReasoning && $("reasoning").value !== "hide";
  for (const m of c.messages) {
    const box = document.createElement("section"); box.className = "pv-msg " + m.role;
    const who = document.createElement("div"); who.className = "pv-who"; who.textContent = m.role === "user" ? "You" : "Assistant";
    box.appendChild(who);
    if (m.role === "user") {
      for (const src of m.images || []) box.appendChild(Object.assign(document.createElement("img"), { src, alt: "attached image" }));
      if (m.files && m.files.length) {
        const f = document.createElement("div"); f.className = "pv-note"; f.textContent = "Attached: " + m.files.map(x => x.name).join(", ");
        box.appendChild(f);
      }
      const t = document.createElement("div"); t.className = "pv-text"; t.textContent = m.text || ""; box.appendChild(t);
    } else {
      if (withReasoning && m.reasoning) {
        const r = document.createElement("div"); r.className = "pv-reasoning"; r.textContent = m.reasoning; box.appendChild(r);
      }
      const md = document.createElement("div"); md.className = "md"; renderMarkdown(md, m.answer || ""); box.appendChild(md);
      const found = sourcesOf(m);
      if (found.length) {
        const s = document.createElement("ol"); s.className = "pv-sources";
        for (const r of found) {
          const li = document.createElement("li"); li.value = r.n;
          li.textContent = `${r.title || ""} ${r.url}`.trim(); s.appendChild(li);
        }
        box.appendChild(s);
      }
    }
    view.appendChild(box);
  }
  const title = document.title;
  document.title = exportFileName(c, "");  // the PDF's suggested file name
  document.body.classList.add("printing");
  const done = () => { document.body.classList.remove("printing"); document.title = title; view.innerHTML = ""; };
  window.addEventListener("afterprint", done, { once: true });
  // Let images load before the dialog takes its snapshot.
  await Promise.all([...view.querySelectorAll("img")].map(im => im.complete ? null : new Promise(r => { im.onload = im.onerror = r; })));
  window.print();
}

// The small menu next to a chat in the list.
function exportMenu(meta, anchor) {
  const pop = $("exportPop");
  if (!pop.hidden && pop.dataset.chat === meta.id) { pop.hidden = true; return; }
  pop.innerHTML = ""; pop.dataset.chat = meta.id;
  const include = document.createElement("input");
  pop.append(btn("Markdown (.md)", () => { pop.hidden = true; exportMarkdown(meta, include.checked); }, "A text file with the whole chat"),
             btn("PDF…", () => { pop.hidden = true; exportPdf(meta, include.checked); }, "Opens the print dialog: choose Save as PDF"));
  include.type = "checkbox";
  if ($("reasoning").value !== "hide") {
    const label = document.createElement("label");
    label.append(include, " Include reasoning");
    pop.append(label);
  }
  pop.hidden = false;
  const r = anchor.getBoundingClientRect();
  pop.style.top = Math.min(r.bottom + 4, window.innerHeight - pop.offsetHeight - 8) + "px";
  pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8)) + "px";
}
document.addEventListener("click", e => {
  const pop = $("exportPop");
  if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".export-btn")) pop.hidden = true;
});
