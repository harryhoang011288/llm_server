// Saving a chat: Markdown (a .md file) or PDF (the browser's print dialog, "Save as PDF"; nothing to install).
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
function exportFileName(chat, ext) {
  const base = shorten((chat.title || "chat").replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ").replace(/\s+/g, " ").trim(), 80);
  return (base || "chat") + ext;
}
function exportDate(t) {
  const d = new Date(t || Date.now()), p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function filesMade(m) {
  return (m.searches || []).flatMap(x => x.files || []).map(f => f.name).join(", ");
}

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
      const made = filesMade(m);
      if (made) out.push(`*Files made: ${made}*`, "");
      const found = sourcesOf(m);
      if (found.length) {
        out.push("Sources:", "");
        for (const r of found) {
          const url = r.url.startsWith("/") ? location.origin + r.url : r.url;
          out.push(`${r.n}. [${(r.title || url).replace(/[[\]]/g, "")}](${url})`);
        }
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
function exportMarkdown(chat, includeReasoning = false) {
  downloadText(exportFileName(chat, ".md"), chatMarkdown(chat, includeReasoning), "text/markdown;charset=utf-8");
}

// PDF: the chat is laid out in #printView (only it is printed), then the print dialog opens.
async function exportPdf(c, includeReasoning = false) {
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
      const md = document.createElement("div"); md.className = "md";
      // Paper needs the entire answer, without folded code or dark-theme highlighting.
      renderMarkdown(md, m.answer || "", true);
      for (const details of md.querySelectorAll("details")) details.open = true;
      box.appendChild(md);
      const made = filesMade(m);
      if (made) box.appendChild(Object.assign(document.createElement("div"), { className: "pv-note", textContent: "Files made: " + made }));
      const found = sourcesOf(m);
      if (usedSearch(m)) linkCitations(md, found);
      if (found.length) {
        const s = document.createElement("ol"); s.className = "pv-sources";
        for (const r of found) {
          const li = document.createElement("li"); li.value = r.n;
          const a = document.createElement("a"); a.href = r.url; a.textContent = a.href;
          if (r.title && r.title !== r.url) li.append(r.title, " ");
          li.append(a); s.appendChild(li);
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
  try { window.print(); }
  catch (e) { window.removeEventListener("afterprint", done); done(); throw e; }
}

// Saves with exportMarkdown or exportPdf. A chat that holds reasoning goes out without it unless you say so.
async function exportChat(meta, save) {
  // Use the conversation we asked about, even when it wasn't in the open-chat cache.
  let chat = loadedChats.get(meta.id);
  if (!chat) {
    try { chat = await Chats.get(meta.id); }
    catch (e) {
      if (await ask({ title: "Couldn’t load chat for export", message: e.message, action: "Retry" }))
        return exportChat(meta, save);
      return;
    }
    chat.messages ??= [];
  }
  let withReasoning = false;
  if ($("reasoning").value !== "hide" && chat.messages.some(m => m.reasoning)) {
    const choice = await ask({ title: "Include reasoning?", message: "This chat also holds what the model wrote before its answers.",
      choices: [{ label: "Answers only", value: "answers" }, { label: "Include reasoning", value: "all" }] });
    if (!choice) return;
    withReasoning = choice === "all";
  }
  try { await save(chat, withReasoning); }
  catch (e) { say(e.message, "Couldn’t save this chat"); }
}
