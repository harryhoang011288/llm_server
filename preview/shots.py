"""Takes the pictures of the chat page: shots.py <checkout> <out> <before|after> [only,these,scenes]"""
import json
import sys
import tempfile
import time
import traceback
from datetime import date, timedelta
from pathlib import Path

app, out, variant = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3]
only = set(sys.argv[4].split(",")) if len(sys.argv) > 4 and sys.argv[4] else None
sys.path.insert(0, str(app / "tests"))
from conftest import FAKE_ENGINE, REMOTE, Server, set_password  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

out.mkdir(parents=True, exist_ok=True)
NEW = True
KIND = sys.argv[5] if len(sys.argv) > 5 else "jpeg"
now = time.time() * 1000
H, D = 3600e3, 86400e3

ANSWER = """Có, bạn nên đổi sang gói theo năm nếu dùng máy chủ hơn **8 tháng** mỗi năm. Dưới đây là cách tính với số liệu trong bảng bạn gửi.

## So sánh chi phí

| Gói | Mỗi tháng | Cả năm | Ghi chú |
|---|---:|---:|---|
| Theo giờ | 1.850.000 ₫ | 22.200.000 ₫ | Dừng máy thì không tính tiền |
| Theo tháng | 1.420.000 ₫ | 17.040.000 ₫ | Hủy lúc nào cũng được |
| Theo năm | 1.090.000 ₫ | 13.080.000 ₫ | Trả trước 12 tháng |

Gói theo năm rẻ hơn gói theo tháng **3.960.000 ₫**, tức khoảng 23%.

## Việc cần làm

1. Kiểm tra dung lượng GPU thật sự dùng trong 30 ngày gần nhất.
2. Chuyển bản sao lưu sang ổ thứ hai trước khi đổi gói.
3. Đặt lịch tắt máy vào ban đêm nếu vẫn giữ gói theo giờ.

> Lưu ý: giá trên chưa gồm thuế VAT.

Đoạn mã sau tính điểm hòa vốn cho bất kỳ hai gói nào:

```python
def break_even(hourly, yearly, hours_per_month=730):
    \"\"\"Months of use after which the yearly plan is cheaper.\"\"\"
    monthly = hourly * hours_per_month
    return yearly / monthly

print(round(break_even(2_534, 13_080_000), 1))
```

Bạn có thể xem thêm cách tính ở [trang giá](https://example.com/pricing) hoặc hỏi mình kiểm tra lại với số giờ chạy thật."""

ENGLISH = """Your server is healthy, and one thing is worth a look.

- **Disk:** 212 GB free of 512 GB.
- **Backups:** the last one ran today at 03:00.
- **Engine:** no restarts in 14 days.

The certificate renews by itself on January 9. If you want a reminder, set one a week before."""


def chats():
    def msg(role, text, t, **kw):
        return {"role": role, "createdAt": int(t), **({"text": text, "images": [], "files": []} if role == "user" else
                {"answer": text, "reasoning": None, "stats": {"model": "Qwen3.5-9B", "tps": 41.3, "completion": 412, "total": 5210,
                 "elapsedMs": 10900, "firstMs": 420}, "finish": "stop"}), **kw}
    plan = {"plans": [["Read the price sheet", "Compare the three plans", "Check the totals"]], "planningMode": "standard",
            "progress": [{"id": "1", "label": "Read the price sheet", "tool": "analyze_table", "state": "done", "result": 0},
                         {"id": "2", "label": "Compare the three plans", "tool": "answer", "state": "done"},
                         {"id": "3", "label": "Check the totals", "tool": "verify", "state": "done"}],
            "searches": [{"kind": "tool", "tool": "analyze_table", "query": "bang-gia-2026.xlsx", "status": "done", "summary": "3 rows read",
                          "elapsed_ms": 240, "files": [{"name": "so-sanh-goi.xlsx", "url": "/api/files/abc123", "size": 18432}]}],
            "assessment": {"state": "done", "kind": "local checks", "notes": [], "confidence": "matched"}}
    first = [msg("user", "Xem giúp mình bảng giá này, có nên đổi sang gói theo năm không?", now - 2 * H - 9e4,
                 files=[{"name": "bang-gia-2026.xlsx", "text": "Goi,Gia", "tokens": 640, "id": "f1"}]),
             msg("assistant", ANSWER, now - 2 * H, **plan)]
    return [
        ("c1", "So sánh gói máy chủ theo năm và theo tháng", now - 2 * H, first),
        ("c2", "Is the server healthy?", now - 5 * H, [msg("user", "Is the server healthy?", now - 5 * H), msg("assistant", ENGLISH, now - 5 * H)]),
        ("c3", "Thư mời họp phụ huynh lớp 3A", now - 1 * D - H, None),
        ("c4", "Trip to Da Nang: packing list", now - 1 * D - 3 * H, None),
        ("c5", "Sửa lỗi script sao lưu hằng ngày", now - 3 * D, None),
        ("c6", "Summarize the Q3 sales report", now - 4 * D, None),
        ("c7", "Công thức phở gà cho 6 người", now - 6 * D, None),
        ("c8", "Write a Python function to validate an email address", now - 12 * D, None),
        ("c9", "Kế hoạch học tiếng Anh 3 tháng", now - 16 * D, None),
        ("c10", "Compare two laptops", now - 22 * D, None),
        ("c11", "Email xin nghỉ phép", now - 48 * D, None),
        ("c12", "Explain KV cache", now - 55 * D, None),
    ]


def seed(s):
    for cid, title, t, messages in chats():
        t = int(t)
        body = {"id": cid, "title": title, "updated": t, "assistantId": "default", "messages": messages or [
            {"role": "user", "createdAt": t, "text": title, "images": [], "files": []},
            {"role": "assistant", "createdAt": t, "answer": "Done.", "reasoning": None, "stats": None, "finish": "stop"}]}
        r = s.client.put("/app/v1/conversations/" + cid, json=body)
        assert r.is_success, r.text
    s.client.patch("/app/v1/conversations", json={"ids": ["c4", "c7"], "favorite": True})
    s.client.patch("/app/v1/conversations", json={"ids": ["c5", "c8", "c12"], "folder": "Máy chủ"})
    for name, limits in (("lan.nguyen", {"messages_per_day": 100, "web": True, "docs": True, "uploads": True, "thinking": True}),
                         ("minh", {"messages_per_day": 40, "tokens_per_day": 200000, "web": True, "docs": False, "uploads": True, "thinking": False})):
        assert s.post("/api/users", json={"username": name, "password": "member-pass-123", "limits": limits}).is_success
    assert s.post("/api/keys", json={"name": "VS Code", "scopes": ["models:read", "generation:create"], "limits": {"tokens_per_day": 500000}}).is_success


GB = 1024 ** 3
MODELS = {"models": [
    {"name": "Qwen3.5-9B-Q4_K_M.gguf", "path": "a", "folder": ".", "size": int(5.6 * GB), "vision": True, "active": True},
    {"name": "Qwen3.5-4B-Q4_K_M.gguf", "path": "b", "folder": ".", "size": int(2.7 * GB), "vision": True, "active": False},
    {"name": "Qwen3.5-0.8B-Q4_K_M.gguf", "path": "c", "folder": ".", "size": int(0.6 * GB), "active": False, "draft": True}],
    "downloads": [{"id": "d1", "name": "gemma-4-12b-it-Q4_K_M.gguf", "repo": "example/gemma-4-12b-GGUF", "status": "downloading",
                   "done": int(3.1 * GB), "total": int(7.3 * GB), "speed": 24 * 1024 ** 2}],
    "vram_gb": 8, "device": "gpu", "ram_gb": None, "can_switch": True, "status": "ok", "folder": "models"}
HF = {"results": [{"id": "example/Qwen3.5-4B-GGUF", "downloads": 48210}, {"id": "example/Llama-4-8B-GGUF", "downloads": 31977},
                  {"id": "example/Gemma-4-12B-GGUF", "downloads": 22800}]}
DOCS = [("So-tay-nhan-vien-2026.pdf", 2_400_000, "ready", 184), ("Quy-trinh-sao-luu.docx", 88_000, "ready", 21),
        ("Bang-gia-dich-vu-va-dieu-khoan-thanh-toan-quy-4.xlsx", 310_000, "ready", 46), ("Handbook (English).pdf", 1_900_000, "indexing", 0)]
KB = {"collections": [{"name": "Công việc", "docs": 4, "can_add": True, "can_manage": True}, {"name": "Manuals", "docs": 12}], "can_edit": True, "embeddings": "ok"}


def stats(days):
    import math
    rows = [{"day": (date.today() - timedelta(days=i)).isoformat(), "requests": 20 + i % 7 * 6,
             "prompt_tokens": int(52000 + 38000 * abs(math.sin(i * 1.3))), "completion_tokens": int(14000 + 9000 * abs(math.cos(i)))}
            for i in range(days) if i % 9 != 4]
    row = lambda name, key, n, a, b, t: {key: name, "requests": n, "prompt_tokens": a, "completion_tokens": b, "avg_tps": t, "errors": 0}
    return {"days": days, "since": rows[-1]["day"], "mine": False, "by_day": rows,
            "total": {"requests": 1284, "prompt_tokens": 2_140_000, "completion_tokens": 512_000, "avg_tps": 40.8},
            "by_user": [row("admin", "user", 830, 1_500_000, 340_000, 41.2), row("lan.nguyen", "user", 454, 640_000, 172_000, 40.1)],
            "by_client": [row("web chat", "client", 1100, 1_900_000, 470_000, 40.9), row("VS Code", "client", 184, 240_000, 42_000, 40.2)],
            "by_model": [row("Qwen3.5-9B-Q4_K_M", "model", 1284, 2_140_000, 512_000, 40.8)],
            "by_endpoint": [row("chat", "endpoint", 1284, 2_140_000, 512_000, 40.8)]}


CHECKS = {"summary": "warn", "checks": [
    {"id": "engine", "name": "Engine", "status": "ok", "detail": "Running, build b13528, no restarts in 14 days."},
    {"id": "model", "name": "Model", "status": "ok", "detail": "Qwen3.5-9B-Q4_K_M, 16K context, 5.6 of 8 GB GPU memory."},
    {"id": "disk", "name": "Disk space", "status": "ok", "detail": "212 GB free of 512 GB."},
    {"id": "backups", "name": "Backups", "status": "warn", "detail": "The last backup is 3 days old.",
     "fix": "Check that the backup drive is connected, then press Back up now.", "action": "backup"},
    {"id": "https", "name": "HTTPS certificate", "status": "off", "detail": "Only used on a public server.", "fix": "Nothing to do on a PC."}]}


def mocks(ctx):
    def health(route):
        r = route.fetch()
        j = r.json()
        j.update(model="Qwen3.5-9B-Q4_K_M", vision=True, ctx=16384, app_version="1.2.0")
        route.fulfill(response=r, json=j)

    def settings(route):
        if route.request.method != "GET":
            return route.continue_()
        r = route.fetch()
        j = r.json()
        j.update(can_parallel=True, can_cache=True, gpu_engine=True, parallel=2, ctx=16384, kv_cache="q8_0",
                 draft={"enabled": True, "model": "Qwen3.5-0.8B-Q4_K_M.gguf", "use": True, "drafted": 900, "accepted": 640, "depth": 6})
        route.fulfill(response=r, json=j)

    def kb(route):
        u = route.request.url
        if "/kb/" in u:
            return route.continue_()
        if "collection=" in u:
            return route.fulfill(json={"docs": [{"id": str(i), "name": n, "size": z, "status": st, "chunks": c, "search": "meaning and words",
                                                 "progress": [3, 5] if st == "indexing" else None} for i, (n, z, st, c) in enumerate(DOCS)]})
        route.fulfill(json=KB)
    ctx.route("**/health", health)
    ctx.route("**/app/v1/settings", settings)
    ctx.route("**/app/v1/kb**", kb)
    ctx.route("**/api/models", lambda r: r.fulfill(json=MODELS))
    ctx.route("**/api/hf/search**", lambda r: r.fulfill(json=HF))
    ctx.route("**/api/stats**", lambda r: r.fulfill(json=stats(int(r.request.url.split("days=")[1]))))
    ctx.route("**/api/selfcheck", lambda r: r.fulfill(json=CHECKS))
    ctx.route("**/api/remote", lambda r: r.fulfill(json={"enabled": True, "installed": True, "url": "https://my-pc.example.ts.net", "password_set": True, "this_device_local": True}))


def ready(pg):
    pg.wait_for_selector('#serverStatus[data-status="ok"]', timeout=20000)
    pg.wait_for_function("!!current", timeout=20000)


class Shots:
    def __init__(self, browser, s, device, theme):
        self.phone = device == "phone"
        self.name = f"{device}-{theme}"
        size = {"width": 412, "height": 892} if self.phone else {"width": 1440, "height": 900}
        self.opts = dict(viewport=size, device_scale_factor=2, color_scheme=theme, reduced_motion="reduce",
                         **(dict(is_mobile=True, has_touch=True) if self.phone else {}))
        self.browser, self.s, self.theme = browser, s, theme
        self.ctx = browser.new_context(**self.opts, service_workers="block", bypass_csp=True)
        self.ctx.add_init_script(f"localStorage.setItem('llm_theme', '{theme}')")
        mocks(self.ctx)
        self.pg = self.ctx.new_page()
        self.pg.on("pageerror", lambda e: print("PAGE ERROR", self.name, e))
        self.pg.on("console", lambda m: m.type == "error" and print("CONSOLE", self.name, m.text[:300]))

    def shot(self, name, pg=None):
        pg = pg or self.pg
        pg.wait_for_timeout(450)
        pg.screenshot(path=out / f"{name}--{self.name}--{variant}.{KIND}", **({"quality": 88} if KIND == "jpeg" else {}))
        wide = pg.evaluate("document.scrollingElement.scrollWidth - innerWidth")
        if wide > 0:
            print("WIDE", name, self.name, wide)

    def fresh(self, chat=None):
        pg = self.pg
        pg.goto(self.s.url + "/")
        pg.evaluate("id => localStorage.setItem('llm_open', id || '')", chat)
        pg.reload()
        ready(pg)
        pg.wait_for_function("me && chats.length > 5")

    def run(self, name, fn):
        if only and name[:2] not in only:
            return
        try:
            fn()
        except Exception as e:
            print("FAILED", name, self.name, str(e)[:600])
            traceback.print_exc(limit=2)
            try:
                self.shot("FAILED-" + name)
            except Exception:
                pass


def scenes(x):
    pg = x.pg

    def login():
        ctx = x.browser.new_context(**x.opts, service_workers="block", bypass_csp=True, extra_http_headers=REMOTE)
        p = ctx.new_page()
        p.goto(x.s.url + "/login")
        p.fill("#user", "lan.nguyen")
        p.fill("#pw", "wrong-password")
        x.shot("01-signin", p)
        p.click("#go")
        p.wait_for_function("document.querySelector('#err').textContent")
        x.shot("01-signin-error", p)
        p.evaluate("document.querySelector('#step').hidden = false")
        x.shot("01-signin-code", p)
        p.goto(x.s.url + "/login?change=1")
        x.shot("01-new-password", p)
        ctx.close()
    x.run("01", login)

    def new_chat():
        x.fresh()
        x.shot("02-new-chat")
    x.run("02", new_chat)

    def long_answer():
        x.fresh("c1")
        x.shot("03-answer-end")
        pg.evaluate("document.querySelector('#chat').scrollTop = 0")
        x.shot("03-answer")
        x.fresh("c2")
        x.shot("03-answer-short")
    x.run("03", long_answer)

    def side():
        x.fresh("c2")
        if x.phone:
            pg.click("#menuBtn")
            x.shot("04-sidebar")
        if NEW:
            pg.locator(".chat-item .chat-more").first.click()
            x.shot("04-chat-menu")
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(200)
        else:
            pg.locator(".chat-item .export-btn").first.click()
            x.shot("04-chat-menu")
            pg.evaluate("document.querySelector('#exportPop').hidden = true")
        pg.click("#selectChats")
        pg.locator(".chat-item input").nth(1).check()
        pg.locator(".chat-item input").nth(2).check()
        x.shot("04-select")
        pg.click("#selectChats")
        pg.fill("#search", "kế hoạch")
        pg.wait_for_function("searchHits !== null")
        pg.wait_for_timeout(700)
        x.shot("04-search")
    x.run("04", side)

    def settings():
        x.fresh("c2")
        pg.click("#toggleSettings")
        pg.wait_for_timeout(700)
        x.shot("05-settings")
        if NEW:
            for pane in ("general", "answers", "style", "voice", "web", "performance", "phone", "account", "about"):
                pg.click(f'#settings [data-pane="{pane}"]')
                x.shot("05-settings-" + pane)
                if x.phone:
                    pg.click("#settingsBack")
        else:
            pg.evaluate("document.querySelector('#settings').scrollTop = 500")
            x.shot("05-settings-general")
            pg.evaluate("document.querySelector('#settings').scrollTop = 1100")
            x.shot("05-settings-performance")
    x.run("05", settings)

    def panel(name, js, wait, after=None):
        def go():
            x.fresh("c2")
            pg.evaluate("document.activeElement.blur()")
            pg.evaluate(js)
            pg.wait_for_selector(wait)
            pg.wait_for_timeout(600)
            x.shot(name)
            if after:
                after()
        x.run(name, go)
    panel("06-models", "openModels()", "#localModels .mrow",
          lambda: (pg.fill("#hfQuery", "Qwen3.5"), pg.keyboard.press("Enter"), pg.wait_for_selector("#hfResults .mrow"), x.shot("06-models-search")))
    panel("07-documents", "openKb()", "#kbDocs .mrow")
    panel("08-users", "openUsers()", "#usersList .mrow",
          lambda: ((pg.locator("#usersList .mrow") if NEW else pg.locator("#usersList .mrow button", has_text="Edit")).last.click(), pg.wait_for_timeout(300), x.shot("08-users-edit")))
    panel("09-usage", "openUsage()", "#uBody .chart",
          lambda: (pg.evaluate("document.querySelector('#uBody').scrollIntoView()"), x.shot("09-usage-2")))
    panel("10-connect", "openConnect()", "#cKeys .mrow",
          lambda: (pg.evaluate("document.querySelector('#cKeyForm').scrollIntoView()"), x.shot("10-connect-2")))
    panel("11-tools", "openToolsPanel()", "#toolsList .trow")
    panel("12-self-check", "openSelfCheck()", ".sc-row")
    panel("13-assistants", "openAssistants()", "#alist .mrow",
          lambda: (pg.evaluate("editAssistant(assistants[1])"), x.shot("13-assistants-edit")))
    panel("14-second-step", "openStep()", "#stepBody .qr svg")

    def canvas():
        x.fresh("c1")
        pg.evaluate("openCanvas(1)")
        x.shot("15-canvas")
    x.run("15", canvas)

    def dialogs():
        x.fresh("c1")
        pg.evaluate("""() => { taskProgress.review({mode: 'standard', plan: ['Find this year\\'s prices', 'Compare the plans', 'Check the totals'],
          plan_tools: ['web_search', 'answer', 'verify'], available: ['web_search', 'search_documents', 'answer', 'verify']}, new AbortController().signal); }""")
        x.shot("16-plan-review")
        if NEW:
            pg.click("#cancelPlan")
            pg.evaluate("() => { renameChat(chats[0]); }")
            x.shot("17-rename")
            pg.keyboard.press("Escape")
            pg.evaluate("() => { deleteChat(chats[0]); }")
            x.shot("17-delete")
            pg.keyboard.press("Escape")
            pg.locator(".assistant .act[aria-label=More]").last.click()
            x.shot("17-answer-menu")
            pg.keyboard.press("Escape")
            pg.click("#findOpen")
            pg.fill("#findQuery", "gói theo năm")
            pg.wait_for_function("matches.length")
            x.shot("17-find")
            pg.evaluate("() => { report(async () => { throw new Error('The server is busy. Try again in a moment.'); }); }")
            x.shot("17-message")
            pg.keyboard.press("Escape")
    x.run("16", dialogs)

    def docs():
        x.fresh()
        pg.click("#docs")
        pg.wait_for_selector("#docsPop:not([hidden])")
        x.shot("18-docs-menu")
        pg.keyboard.press("Escape")
        pg.evaluate("document.querySelector('#docsPop').hidden = true")
        pg.fill("#input", "So sánh hai bản hợp đồng này giúp mình, nhất là phần thanh toán và điều khoản chấm dứt hợp đồng trước hạn")
        pg.evaluate("""() => { pendingFiles = [{name: 'Hop-dong-thue-may-chu-2026.docx', text: 'x', tokens: 5200}, {name: 'phu-luc.pdf', text: '', tokens: 0, loading: true}];
            const c = document.createElement('canvas'); c.width = 240; c.height = 180; const g = c.getContext('2d');
            g.fillStyle = '#6aa3c8'; g.fillRect(0, 0, 240, 180); g.fillStyle = '#e8c46a'; g.beginPath(); g.arc(180, 60, 26, 0, 7); g.fill();
            g.fillStyle = '#3d6b52'; g.fillRect(0, 120, 240, 60);
            pendingImages = [c.toDataURL('image/jpeg')]; renderAttachments(); }""")
        x.shot("18-attachments")
    x.run("18", docs)

    def more():
        x.fresh("c1")
        pg.evaluate("document.querySelector('#chatTitle').click()")
        x.shot("20-title-menu")
        pg.keyboard.press("Escape")
        pg.evaluate("docsOn = true; saveDocs()")
        pg.evaluate("""() => { const i = $("form"); i.scrollIntoView(); }""")
        if x.phone:
            pg.locator("#attachBtn").tap()
            x.shot("20-attach-menu")
            pg.keyboard.press("Escape")
        else:
            x.shot("20-docs-on")
        pg.evaluate("docsOn = false; saveDocs()")
        pg.evaluate("openRoles()")
        pg.wait_for_selector("#roleStarters button")
        x.shot("21-roles")
    x.run("20", more)

    def live():
        x.fresh("c2")
        pg.evaluate(r"""() => {
          const realFetch = window.fetch;
          window.fetch = (url, options) => {
            if (url !== "/app/v1/chat/completions") return realFetch(url, options);
            return Promise.resolve(new Response(new ReadableStream({ start(controller) {
              window.emitStep = event => controller.enqueue(new TextEncoder().encode("data: " + JSON.stringify(event) + "\n\n")); } })));
          };
        }""")
        pg.fill("#input", "Find this week's GPU prices in Vietnam and compare them with last month.")
        pg.press("#input", "Enter")
        pg.wait_for_function("!!window.emitStep")
        x.shot("19-waiting")
        print("Error: scroll", x.name, pg.evaluate("""() => { const c = document.querySelector('#chat'), f = document.querySelector('footer');
          return JSON.stringify({foot: document.querySelector('#col').style.getPropertyValue('--foot'), footer: f.offsetHeight, top: c.scrollTop, max: c.scrollHeight - c.clientHeight, follow: followReply}); }"""))
        for e in ({"type": "plan.updated", "plan": ["Search current prices", "Compare with last month", "Check the figures"], "plan_tools": ["web_search", "answer", "verify"]},
                  {"search": {"kind": "web", "query": "giá card đồ họa tháng 12", "status": "searching"}},
                  {"search": {"kind": "web", "query": "giá card đồ họa tháng 12", "status": "done", "results": [
                      {"n": 1, "title": "Bảng giá linh kiện tháng 12", "url": "https://example.com/a"}, {"n": 2, "title": "GPU price tracker", "url": "https://example.org/b"}]}},
                  {"type": "text.delta", "text": "Prices fell by about **4%** since November [1].\n\n- **8 GB cards:** from 7.900.000 ₫\n- **16 GB cards:** from 14.500.000 ₫"}):
            pg.evaluate("e => window.emitStep(e)", e)
        x.shot("19-writing")
    x.run("19", live)
    x.ctx.close()


def one(device, theme):
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        s = Server(Path(tmp) / "srv", ("--llama-server", FAKE_ENGINE, "--model", "m.gguf"))
        try:
            set_password(s, "admin-pass-1234")
            seed(s)
            browser = p.chromium.launch(args=["--no-sandbox", "--force-color-profile=srgb"])
            t = time.time()
            scenes(Shots(browser, s, device, theme))
            print(device, theme, round(time.time() - t), "s", flush=True)
            browser.close()
        finally:
            s.stop()


if __name__ == "__main__":
    from multiprocessing import get_context
    jobs = [get_context("spawn").Process(target=one, args=(d, t)) for d in ("phone", "desktop") for t in ("light", "dark")]
    [j.start() for j in jobs]
    [j.join() for j in jobs]
