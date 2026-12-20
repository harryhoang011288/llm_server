// Checks that the chat page's scripts load without errors in the order index.html lists them. They
// are classic scripts sharing one global scope, so code that runs while a file loads (or at start-up)
// may only use names from files loaded before it. Run: node tools/check_page.js (tools/check.py does).
// A stub DOM stands in for the browser: every property is a callable stub.
const vm = require("vm"), fs = require("fs");
// The scripts index.html loads, in its order (vendor files are left out: stubs stand in for them).
const path = require("path");
const root = path.join(__dirname, "..", "static");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");
const files = [...html.matchAll(/<script src="\/static\/([^"]+)"/g)].map(m => m[1])
  .filter(n => !n.startsWith("vendor/")).map(n => path.join(root, n));
const handler = {
  get(t, p) {
    if (p === Symbol.toPrimitive) return () => "";
    if (p === Symbol.iterator) return function* () {};
    if (p === "then") return undefined;
    if (p === "length") return 0;
    if (!(p in t.kids)) t.kids[p] = stub();
    return t.kids[p];
  },
  set(t, p, v) { t.kids[p] = v; return true; },
  apply() { return stub(); }, construct() { return stub(); },
};
function stub() { const f = function () {}; f.kids = {}; return new Proxy(f, handler); }
const errors = [];
const ctx = { console, setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  Promise, JSON, Math, Date, Object, Array, String, Number, Boolean, RegExp, Error, Map, Set, Symbol, Intl,
  encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN, URL, URLSearchParams, TextDecoder, TextEncoder };
for (const n of ["document", "localStorage", "sessionStorage", "navigator", "location", "history", "speechSynthesis",
                 "fetch", "matchMedia", "requestAnimationFrame", "addEventListener", "indexedDB", "FileReader",
                 "AbortController", "Blob", "Image", "SpeechSynthesisUtterance", "marked", "DOMPurify", "hljs", "qrcode",
                 "getComputedStyle", "innerWidth", "alert", "confirm", "prompt", "open", "MutationObserver", "ResizeObserver",
                 "Event", "CustomEvent", "HTMLElement", "Element", "performance", "crypto", "structuredClone", "queueMicrotask"])
  ctx[n] = stub();
ctx.window = ctx; ctx.self = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
const describe = e => (e && e.name ? `${e.name}: ${e.message}` : String(e)) +
  ((e && e.stack || "").match(/\(?([\w.-]+\.js:\d+)/) || ["", ""])[1].replace(/^/, " at ");
process.on("unhandledRejection", e => errors.push("start-up: " + describe(e)));
for (const f of files) {
  try { new vm.Script(fs.readFileSync(f, "utf8"), { filename: f }).runInContext(ctx); }
  catch (e) { errors.push(path.basename(f) + ": " + describe(e)); }
}
setTimeout(() => {
  console.log(errors.length ? "Page scripts: errors while loading:\n" + errors.join("\n")
                             : `Page scripts: ${files.length} files load in order`);
  process.exit(errors.length ? 1 : 0);
}, 300);
