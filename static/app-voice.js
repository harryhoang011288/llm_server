// Voice input: the browser's speech recognition types what you say into the message box (you still press Send).
// Shown only where the browser has it and the page is secure (HTTPS or this PC); Firefox has none.
// The chat page loads these scripts in order (see index.html); they share one global scope.
"use strict";
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
let listening = null;  // the running recognition, if any

function voiceInputOk() { return !!SpeechRec && window.isSecureContext; }
function voiceLang() { return store.get("llm_voiceLang", "") || navigator.language || "en-US"; }

function stopListening() {
  if (!listening || listening.stopping) return;
  // The recognizer may still send its final transcript before onend.
  listening.stopping = true;
  $("voiceStatus").textContent = "Finishing dictation…";
  listening.stop();
}
function clearListening(rec) {
  listening = null;
  rec.onstart = rec.onresult = rec.onerror = rec.onend = null;
  $("voiceStatus").textContent = "";
  $("micBtn").setAttribute("aria-pressed", "false");
  $("micBtn").classList.remove("on");
}
function cancelListening() {
  const rec = listening;
  if (!rec) return;
  clearListening(rec);
  rec.abort();
}
function startListening() {
  const chat = current;
  const rec = new SpeechRec();
  rec.lang = voiceLang(); rec.interimResults = true; rec.continuous = true;
  const input = $("input"), base = input.value && !/\s$/.test(input.value) ? input.value + " " : input.value;
  rec.draft = input.value;
  rec.onstart = () => {
    if (rec === listening && !rec.stopping) $("voiceStatus").textContent = "Listening…";
  };
  rec.onresult = e => {
    if (rec !== listening || chat !== current) return;
    if (input.value !== rec.draft) return cancelListening();
    // Chrome on Android calls every guess final, with confidence 0, and each one repeats the words before it.
    const guess = r => /android/i.test(navigator.userAgent) && r.isFinal && !r[0].confidence;
    const text = [...e.results].filter((r, i, all) => i === all.length - 1 || !guess(r)).map(r => r[0].transcript).join("");
    input.value = base + text.replace(/^\s+/, "");
    rec.draft = input.value;
    input.dispatchEvent(new Event("input"));
  };
  rec.onerror = e => {
    if (rec !== listening) return;
    clearListening(rec);
    const why = {
      "not-allowed": "The microphone is blocked for this page. Allow it in the browser's site settings, then try again.",
      "service-not-allowed": "This browser doesn't allow speech input here.",
      "audio-capture": "No microphone was found.",
      "network": "Speech input needs an internet connection in this browser.",
      "language-not-supported": `Speech input doesn't support "${rec.lang}" here; pick another language in Settings.`,
    }[e.error];
    if (why) say(why);  // "no-speech" and "aborted" need no message
  };
  rec.onend = () => {
    if (rec !== listening) return;
    clearListening(rec);
    if (document.activeElement === $("micBtn")) input.focus();
  };
  listening = rec;
  $("voiceStatus").textContent = "Starting microphone…";
  $("micBtn").setAttribute("aria-pressed", "true"); $("micBtn").classList.add("on");
  try { rec.start(); } catch (e) { clearListening(rec); say("Speech input couldn't start: " + e.message); }
}

function setupVoiceInput() {
  const ok = voiceInputOk();
  $("micBtn").hidden = !ok;
  $("voiceLangLabel").hidden = !ok;
  if (!ok) return;
  $("micBtn").onclick = () => (listening ? stopListening() : startListening());
  // Typing, pasting or choosing a starter takes over from interim speech results.
  $("input").addEventListener("input", e => {
    if (listening && e.target.value !== listening.draft) cancelListening();
  });
  $("form").addEventListener("submit", cancelListening);
  window.addEventListener("pagehide", cancelListening);
  fillVoiceLangs();
  if (window.speechSynthesis) speechSynthesis.addEventListener("voiceschanged", fillVoiceLangs);
  $("voiceLang").onchange = () => store.set("llm_voiceLang", $("voiceLang").value);
}
// Languages to offer: the device's own, plus those it has read-aloud voices for (a good hint of what it supports).
function fillVoiceLangs() {
  const sel = $("voiceLang"), want = store.get("llm_voiceLang", "");
  const langs = new Set([...(navigator.languages || []), ...(window.speechSynthesis ? speechSynthesis.getVoices().map(v => v.lang) : [])]);
  if (want) langs.add(want);
  sel.innerHTML = '<option value="">Device default</option>';
  for (const l of [...langs].filter(Boolean).sort()) sel.appendChild(new Option(l, l));
  sel.value = want;
}
setupVoiceInput();
