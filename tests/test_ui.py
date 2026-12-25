"""Browser smoke tests for the chat page (Playwright + Chromium).

Setup once:  pip install playwright && python -m playwright install chromium
Use another Chromium/Chrome with:  set PLAYWRIGHT_CHROMIUM=C:\\path\\to\\chrome.exe
"""
import functools
import os
import subprocess
import sys
import time

import pytest

from conftest import REMOTE, set_password
from llmserver import second_step
from llmserver.tokens import count_tokens
from test_search_models_kb import wait_indexed

pytestmark = pytest.mark.browser
sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM") or None,
                                  args=["--no-sandbox"])
        except Exception as e:  # browser not installed
            pytest.skip(f"Chromium not available: {e}")
        # Answers replaced with route() are missed when the service worker takes over the page at that moment.
        # test_installable_as_an_app covers the worker, in a browser of its own.
        b.new_context = functools.partial(b.new_context, service_workers="block")
        yield b
        b.close()


def page(browser, s, width=1100, remote=False, ctx=None):
    ctx = ctx or browser.new_context(viewport={"width": width, "height": 800},
                                     extra_http_headers=REMOTE if remote else None)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("dialog", lambda d: d.accept())
    pg.goto(s.url + "/")
    return pg


def starting_page(browser, s):
    """A page that doesn't know yet who you are; `answer()` tells it."""
    held, known = [], []
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    ctx.route("**/api/me", lambda route: route.continue_() if known else held.append(route))
    pg = page(browser, s, ctx=ctx)

    def answer():
        assert held
        known.append(True)
        for route in held:
            route.continue_()
    return pg, answer


def ready(pg):
    pg.wait_for_selector('#serverStatus[data-status="ok"]', timeout=20000)
    pg.wait_for_function("!!current", timeout=20000)     # the page has opened a chat


def send(pg, text):
    pg.fill("#input", text)
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('#send').textContent==='Send' && !document.querySelector('#send').disabled",
                         timeout=30000)


def test_an_emoji_where_a_text_is_cut(browser, make_server):
    """Titles hold 48 characters. With half an emoji at the end, nothing more could be sent in the chat
    and it was gone after a reload."""
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    title = "Please write a friendly birthday message for me"       # 47 characters
    send(pg, title + "\U0001f382\U0001f389 and keep it short")
    send(pg, "hello again")
    pg.reload()
    ready(pg)
    chat, = s.get("/app/v1/conversations").json()["chats"]
    assert chat["title"] == title
    messages = s.get("/app/v1/conversations/" + chat["id"]).json()["messages"]
    assert [m["text"] for m in messages if m["role"] == "user"] == [title + "\U0001f382\U0001f389 and keep it short", "hello again"]
    assert pg.evaluate("['a🎂', '🎂a', 'a🎂b'].map(t => [shorten(t, 2), shorten(t, -2), shorten(t, 3)])") == [
        ["a", "🎂", "a🎂"], ["🎂", "a", "🎂a"], ["a", "b", "a🎂"]]
    assert not pg.errors


def test_canvas_branch_and_passage(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "first response")
    original = pg.evaluate("current.id")
    pg.evaluate("""() => {
      current.messages[0].files = [{name:'cost.csv', text:'Cost,Total\\nItem,12', tokens:5}];
      return save();
    }""")
    pg.click(".actions button:text-is('Canvas')")
    pg.select_option("#canvasSource", "0")
    assert "Item,12" in pg.inner_text("#canvasPreview")
    pg.select_option("#canvasSource", "")
    pg.select_option("#canvasMode", "csv")
    pg.fill("#canvasText", 'Team,Cost,Sales\n"North, east",42,300\nWest,20,440')
    pg.wait_for_selector("#canvasPreview meter")
    pg.click("#canvasPreview button:text-is('Cost')")
    assert pg.locator("#canvasPreview tbody td").first.inner_text() == "West"
    pg.select_option("#canvasPreview select", "2")
    assert pg.locator("meter").first.evaluate("e => e.value") == 440
    pg.fill("#canvasKey", "j")
    pg.click("#canvasSave")
    pg.wait_for_function("document.querySelector('#canvasStatus').textContent === 'Saved'")
    pg.click("#canvasClose")
    pg.reload()
    ready(pg)
    pg.wait_for_selector(".actions button:text-is('Branch')")
    pg.set_viewport_size({"width": 360, "height": 780})
    pg.keyboard.press("Control+Shift+j")
    pg.wait_for_selector("#canvas[open]")
    assert "North, east" in pg.input_value("#canvasText")
    assert pg.evaluate("document.querySelector('#canvas').getBoundingClientRect().right <= 360")
    pg.select_option("#canvasMode", "txt")
    pg.fill("#canvasText", "<script>alert(1)</script>")
    pg.wait_for_selector("#canvasPreview pre")
    assert not pg.locator("#canvasPreview script").count()
    pg.click("#canvasClose")
    send(pg, "second response")
    pg.locator(".actions button:text-is('Branch')").first.click()
    pg.wait_for_function("current.title.startsWith('Branch')")
    assert pg.evaluate("current.messages.length") == 2
    assert pg.evaluate("async id => (await Chats.get(id)).messages.length", original) == 4
    pg.evaluate("""() => {
      const a = document.createElement('a');
      a.href = '/api/kb/file/doc';
      passageLink(a, {url:'/api/kb/file/doc', passage:'Cost <img> 24', query:'COST'});
      a.click();
    }""")
    assert pg.inner_text("dialog[open] mark") == "Cost"
    assert not pg.locator("dialog[open] img").count()
    assert not pg.errors


def test_reasoning_choice_and_memory_normalization(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    assert pg.evaluate("memoryStatement('Hãy nhớ rằng Cổng: 1234'.normalize('NFD'), 1).key") == "cổng"
    assert pg.evaluate("repeatedEnding(('This is an identical line of text.\\n').repeat(3))")
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "Compare two choices")
    assert "chat_template_kwargs" not in request.value.post_data_json
    assert not pg.errors


def test_chat_page_renders_markdown_and_reasoning(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    assert pg.evaluate("!!(window.marked && window.DOMPurify && window.hljs)"), "bundled libraries load offline"
    assert pg.locator("#thinking, #autoReason, #aThink").count() == 0
    send(pg, "Here is **bold**\n```python\nprint('hi')\n```")
    a = pg.locator(".msg.assistant").last
    assert a.locator(".md strong").count() == 1 and a.locator("pre code.hljs").count() == 1
    assert a.locator("details.reasoning").is_hidden()  # Echo emits none by default.
    assert a.locator(".stats").inner_text()                    # speed / tokens shown
    import time
    end = time.time() + 10                                     # saved on the server...
    while time.time() < end and not s.get("/api/chats").json()["chats"]:
        time.sleep(0.2)
    assert len(s.get("/api/chats").json()["chats"]) == 1
    pg.reload()
    ready(pg)
    pg.wait_for_selector(".chat-item")                         # ...and listed again after a reload
    assert pg.locator(".chat-item").count() == 1
    assert pg.errors == []


def test_member_sees_limited_page(browser, make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1", "limits": {
        "messages_per_day": 1, "web": False, "uploads": False, "thinking": False, "docs": True}})
    pg = page(browser, s, width=390, remote=True)
    pg.fill("#user", "maria")
    pg.fill("#pw", "maria-pass-1")
    pg.click("#go")
    pg.wait_for_url(s.url + "/")
    ready(pg)
    vis = {i: pg.is_visible("#" + i) for i in ("web", "thinking", "attachBtn", "docs")}
    assert vis == {"web": False, "thinking": False, "attachBtn": False, "docs": True}
    pg.click("#toggleSettings")
    pg.wait_for_selector("#account:has-text('Signed in as maria')")  # filled in after Settings opens
    assert not pg.is_visible("#connectBtn") and not pg.is_visible("#kbBtn") and not pg.is_visible("#perf")
    pg.click("#toggleSettings")
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "first")
    assert request.value.post_data_json["web_search"] is False
    assert request.value.post_data_json["chat_template_kwargs"] == {"enable_thinking": False}
    send(pg, "second")
    assert "limit of 1 messages" in pg.locator(".error").last.inner_text()
    assert pg.errors == []


def test_second_sign_in_step_and_activity(browser, make_server):
    """Turned on with the authenticator app's key, asked for at the next sign-in, listed under Activity, and turned off."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    pg = page(browser, s, remote=True)

    def sign_in():
        pg.fill("#user", "admin")
        pg.fill("#pw", "admin-pass-1")
        pg.click("#go")

    def account(button):
        ready(pg)
        pg.click("#toggleSettings")
        pg.click(f"#account button:has-text('{button}')")
    sign_in()
    account("Second sign-in step")
    pg.wait_for_selector("#stepBody .qr svg")       # drawn once the server has sent a new key
    secret = pg.inner_text("#stepBody .key").replace(" ", "")
    pg.fill("#stepBody [name=code]", "000000")
    pg.fill("#stepBody [name=current]", "admin-pass-1")
    pg.click("#stepBody button:has-text('Turn on')")
    pg.wait_for_selector("#stepBody .err:has-text('That code')")
    pg.fill("#stepBody [name=code]", second_step.code(secret, int(time.time()) // 30))
    pg.click("#stepBody button:has-text('Turn on')")
    recovery = pg.inner_text("#stepBody .codes").split()
    assert len(recovery) == 8
    pg.click("#stepBody button:has-text('I saved them')")
    account("Sign out")
    pg.wait_for_url("**/login")

    sign_in()
    pg.wait_for_selector("#code")
    assert pg.inner_text("#err") == ""
    pg.fill("#code", "123")
    pg.click("#go")
    pg.wait_for_selector("#err:has-text('That code')")
    pg.fill("#code", recovery[0])
    pg.click("#go")
    pg.wait_for_url(s.url + "/")

    account("Users")
    pg.wait_for_selector("#usersList .badge:has-text('second step')")
    pg.click("#logOpen")
    pg.wait_for_selector("#adminLog .logline:has-text('Turned on the second sign-in step')")
    pg.click("#usersClose")
    account("Second sign-in step: on")
    pg.fill("#stepBody [name=current]", "admin-pass-1")
    pg.click("#stepBody button:has-text('Turn off')")
    pg.wait_for_selector("#stepPanel", state="hidden")
    assert s.get("/api/me").json()["user"]["second_step"] is False and pg.errors == []


def test_switching_collections_while_files_load(browser, make_server):
    """A slow answer for the first collection must not add its files to the second one's list."""
    s = make_server("--model", "echo")
    pg = browser.new_context().new_page()
    pg.goto(s.url + "/")
    ready(pg)
    names = pg.evaluate("""async () => {
      const waits = {A: 300, B: 50};
      api = async path => {
        const name = new URL(path, location.origin).searchParams.get("collection");
        if (!name) return {collections: [{name: "A", docs: 1}, {name: "B", docs: 1}], can_edit: true, embeddings: "ok"};
        await new Promise(r => setTimeout(r, waits[name]));
        return {docs: [{id: 1, name: name + ".pdf", status: "ready", size: 1, chunks: 1, search: "x"}]};
      };
      const first = renderKb("A");
      await new Promise(r => setTimeout(r, 100));
      await Promise.all([first, renderKb("B")]);
      return [...document.querySelectorAll("#kbDocs .n")].map(x => x.textContent);
    }""")
    assert names == ["B.pdf"]
    # an action that fails says so
    said = []
    pg.on("dialog", lambda d: (said.append(d.message), d.accept()))
    pg.evaluate("() => { const b = btn('x', async () => { throw new Error('disk full'); }); document.body.append(b); b.click(); }")
    pg.wait_for_timeout(200)
    assert said == ["disk full"]


def test_document_answer_has_citations(browser, make_server, docs):
    s = make_server("--model", "echo", "--embed-model", "echo")
    s.post("/api/kb/collections", json={"name": "Work"})
    with open(docs["handbook.txt"], "rb") as f:
        s.post("/api/kb/upload", data={"collection": "Work"}, files={"files": ("handbook.txt", f)})
    wait_indexed(s)
    pg = page(browser, s)
    ready(pg)
    pg.click("#docs")
    pg.wait_for_selector("#docsPop:not([hidden])")
    pg.locator("#docsPop > label input").check()
    pg.mouse.click(600, 500)
    send(pg, "docs vacation days")
    a = pg.locator(".msg.assistant").last
    assert "Searched your documents" in a.locator(".searches").inner_text()
    assert a.locator(".sources a").first.inner_text().startswith("[1] handbook.txt")
    assert pg.errors == []


@pytest.mark.parametrize("width", [360, 390])
def test_phone_header_fits(browser, make_server, width):
    s = make_server("--model", "echo")
    pg = page(browser, s, width=width)
    ready(pg)
    right = pg.evaluate("Math.max(...[...document.querySelectorAll('header > *')].filter(e=>e.offsetWidth)"
                        ".map(e=>e.getBoundingClientRect().right))")
    assert right <= width


def test_tools_available_by_default_and_big_sheets_send_first_rows(browser, make_server, tmp_path):
    import openpyxl
    s = make_server("--model", "echo")
    wb = openpyxl.Workbook()
    wb.active.append(["Region", "Units"])
    for i in range(200):
        wb.active.append(["North", i])
    wb.save(tmp_path / "units.xlsx")
    pg = page(browser, s)
    ready(pg)
    pg.wait_for_function("myTools.some(t => t.name === 'analyze_table')", timeout=20000)
    assert pg.locator("#tools, #toolsPop").count() == 0
    pg.set_input_files("#fileInput", str(tmp_path / "units.xlsx"))
    pg.wait_for_function("pendingFiles.length === 1 && !pendingFiles[0].loading", timeout=20000)
    f = "pendingFiles[0]"
    assert pg.evaluate(f"{f}.id && {f}.preview.includes('more rows not shown here')")
    assert pg.evaluate(f"fileText({f}) === {f}.preview && fileTokens({f}) < {f}.tokens")
    pg.evaluate("renderAttachments()")
    assert pg.locator("#attachments .chip .k").first.inner_text().endswith("tokens, first rows")
    for tool in ("transform_table", "compare_tables", "merge_tables", "pivot_table", "validate_table", "edit_workbook", "excel_dashboard", "workbook_charts", "table_insights", "audit_formulas", "preserve_workbook", "inspect_workbook"):
        pg.evaluate("name => { myTools = [{name}]; }", tool)
        assert pg.evaluate(f"usesPreview({f}) && fileText({f}).includes('more rows not shown here')")
        assert pg.evaluate("fileText(pendingFiles[0]).includes('" + tool + "')")
        pg.evaluate("myTools = []")
        assert pg.evaluate(f"fileText({f}) === {f}.text")
    assert pg.errors == []


def test_answer_comparison_and_profile_controls(browser, make_server):
    from conftest import FAKE_ENGINE
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "apple")
    send(pg, "pear")
    pg.get_by_role("button", name="Compare", exact=True).click()
    panels = pg.locator(".answerCompare section")
    assert panels.count() == 2
    assert "apple" in panels.first.inner_text() and "pear" in panels.last.inner_text()
    pg.keyboard.press("Escape")
    assert pg.evaluate("current.messages.at(-1).stats.elapsedMs >= 0")
    assert not pg.errors
    pg = page(browser, make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf"))
    pg.click("#toggleSettings")
    pg.select_option("#perfPreset", "long")
    assert pg.input_value("#perfKV") == "q4_0"
    assert pg.input_value("#perfCtx") == "32768"
    assert pg.input_value("#perfParallel") == "1"
    pg.select_option("#perfParallel", "3")
    assert "Up to 3 replies" in pg.inner_text("#perfHint")
    pg.select_option("#perfPreset", "concurrent")
    assert pg.input_value("#perfKV") == "q8_0"
    assert pg.input_value("#perfCtx") == "16384"
    assert pg.input_value("#perfParallel") == "4"
    assert not pg.errors


def test_settings_opened_before_the_page_knows_who_you_are(browser, make_server):
    pg, answer = starting_page(browser, make_server("--model", "echo"))
    pg.click("#toggleSettings")
    pg.wait_for_timeout(300)
    assert not pg.is_visible("#perfParallel")
    with pg.expect_request("**/api/remote"):    # phone access
        answer()
    pg.wait_for_selector("#perfParallel", timeout=10000)
    assert not pg.errors


def test_admin_performance_panel(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    send(pg, "dashboard")
    pg.click("#toggleSettings")
    pg.click("#usageBtn")
    pg.wait_for_selector("#liveBody:has-text('1 completed')")
    for label in ("First visible answer", "Inference / limit", "Waiting on tools", "Context reserved", "Plugin workers"):
        assert label in pg.locator("#liveBody").inner_text()
    assert "First output" in pg.locator("#liveBody").inner_text()
    assert "Time to first token" in pg.locator("#liveBody").inner_text()
    assert "Prefix cache" in pg.locator("#liveBody").inner_text()
    assert "P95" in pg.locator("#liveBody").inner_text()
    if os.name == "nt":
        assert "RAM · GiB" in pg.locator("#liveBody").inner_text()
    pg.click("#usageClose")
    assert not pg.is_visible("#liveMonitor")
    assert pg.errors == []


def test_drafts_theme_and_shortcuts(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current && !!me")
    pg.click("#toggleSettings")
    pg.select_option("#theme", "dark")
    pg.fill("#input", "unsent")
    pg.reload()
    ready(pg)
    pg.wait_for_function("!!current && !!me")
    assert pg.input_value("#input") == "unsent"
    assert pg.locator("html").get_attribute("data-theme") == "dark"
    send(pg, "first message")
    pg.fill("#input", "follow up")
    pg.keyboard.press("Control+Shift+o")
    assert pg.input_value("#input") == ""
    pg.keyboard.press("Control+k")
    assert pg.evaluate("document.activeElement.id") == "search"
    pg.click(".chat-item")
    assert pg.input_value("#input") == "follow up"
    assert not pg.errors


def test_code_download_and_timestamps(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    source = "\n".join(f"print({i})" for i in range(20))
    send(pg, "Example\n```python\n" + source + "\n```")
    assert pg.locator(".msg time[datetime]").count() == 2
    assert pg.locator(".md pre.folded").count() == 1
    bar = pg.locator(".code-actions")
    bar.get_by_text("Expand", exact=True).click()
    assert bar.get_by_text("Collapse", exact=True).get_attribute("aria-expanded") == "true"
    with pg.expect_download() as download:
        bar.get_by_text("Download", exact=True).click()
    assert download.value.path().read_text().rstrip() == source
    assert not pg.errors


def test_scroll_and_stop_partial_reply(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.fill("#input", "a long line\n" * 90)
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".assistant .md:has-text('You')")
    pg.evaluate("document.getElementById('chat').scrollTop = 0")
    pg.wait_for_selector("#latest")
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".assistant .stats:has-text('stopped')")
    assert pg.locator("#chat").evaluate("el => el.scrollTop") < 5
    pg.click("#latest")
    assert pg.locator("#latest").is_hidden()
    assert not pg.errors


def test_stop_while_queued(browser, make_server):
    s = make_server("--model", "echo", "--parallel", 1)
    pg = page(browser, s)
    ready(pg)
    # About a minute, ended below: a slow browser must still find the only slot taken.
    body = {"messages": [{"role": "user", "content": "slow " * 1200}], "stream": True, "max_tokens": 2000}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as active:
        lines = active.iter_lines()
        assert '"assistant"' in next(lines)
        pg.fill("#input", "waiting")
        pg.keyboard.press("Enter")
        pg.wait_for_selector("#replyStatus:has-text('Queue position 1')", timeout=20000)
        pg.click("#send")
        pg.wait_for_selector("#send:has-text('Send')")
        assert pg.locator("#replyStatus").is_hidden()
        assert pg.locator(".msg.assistant").count() == 0
    assert not pg.errors


def test_manual_release_check(browser, make_server, request):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    request.addfinalizer(ctx.close)
    endpoint = "**/app/v1/settings/check-update"
    ctx.route(endpoint, lambda route: route.fulfill(json={"latest": "2.0.0", "available": True}))
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.click("#toggleSettings")
    pg.wait_for_selector("#checkUpdate")
    assert pg.inner_text("#appVersion").startswith("LLM Server v")
    with pg.expect_response(endpoint) as response:
        pg.click("#checkUpdate")
    assert response.value.request.method == "POST" and response.value.ok
    sync_api.expect(pg.locator("#updateResult")).to_be_visible()
    sync_api.expect(pg.locator("#updateResult")).to_have_text("Update available · v2.0.0")
    assert not pg.errors


def test_installable_as_an_app(browser, make_server, tmp_path, request):
    """Chromium sees a valid, installable web app; the service worker answers page loads (and an
    offline page when the server can't be reached) without keeping anything in a cache."""
    s = make_server("--model", "echo")
    # Private contexts cannot install web apps in Edge.
    ctx = browser.browser_type.launch_persistent_context(
        tmp_path / "profile", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM") or None)
    request.addfinalizer(ctx.close)
    pg = page(browser, s, ctx=ctx)
    ready(pg)
    pg.evaluate("navigator.serviceWorker.ready.then(() => true)")
    cdp = pg.context.new_cdp_session(pg)
    assert cdp.send("Page.getInstallabilityErrors")["installabilityErrors"] == []
    manifest = cdp.send("Page.getAppManifest")
    assert manifest["url"].endswith("/manifest.webmanifest") and not manifest.get("errors")
    pg.reload()
    ready(pg)
    assert pg.evaluate("!!navigator.serviceWorker.controller"), "the page is served through the worker"
    assert pg.evaluate("caches.keys()") == []                 # nothing cached
    pg.context.set_offline(True)
    pg.goto(s.url + "/")
    assert "Can't reach the server" in pg.content()
    pg.context.set_offline(False)
    pg.goto(s.url + "/")
    ready(pg)
    assert pg.errors == []

FAKE_SPEECH = """
window.SpeechRecognition = class {
  start() { setTimeout(() => this.onresult && this.onresult({ results: [[{ transcript: "hello from" }], [{ transcript: " my voice" }]] }), 50); }
  stop() { setTimeout(() => this.onend && this.onend(), 10); }
  abort() { setTimeout(() => this.onend && this.onend(), 10); }
};"""


def test_voice_input_export_and_self_check(browser, make_server, tmp_path):
    s = make_server("--model", "echo")
    # No speech recognition in this browser: no microphone button
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    ctx.add_init_script("window.SpeechRecognition = undefined; window.webkitSpeechRecognition = undefined;")
    pg = ctx.new_page()
    pg.goto(s.url + "/")
    ready(pg)
    assert pg.locator("#micBtn").is_hidden()
    ctx.close()
    # With it (a stand-in, as headless browsers have no microphone): spoken words land in the message box
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    ctx.add_init_script(FAKE_SPEECH)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(s.url + "/")
    ready(pg)
    pg.fill("#input", "Note:")
    pg.click("#micBtn")
    pg.wait_for_function("document.querySelector('#input').value === 'Note: hello from my voice'")
    assert pg.get_attribute("#micBtn", "aria-pressed") == "true"
    pg.click("#micBtn")
    pg.wait_for_function("document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'")
    send(pg, "Export **this** chat")
    pg.wait_for_selector(".chat-item")
    # Markdown: a .md file with both sides of the chat
    pg.click(".chat-item .export-btn")
    with pg.expect_download() as dl:
        pg.click("#exportPop button:has-text('Markdown')")
    path = tmp_path / dl.value.suggested_filename
    dl.value.save_as(path)
    md = path.read_text(encoding="utf-8")
    assert path.suffix == ".md" and "## You" in md and "## Assistant" in md and "You said: Export **this** chat" in md
    # PDF: the chat is laid out for printing and the print dialog opens
    pg.evaluate("window.print = () => { window.printed = document.querySelector('#printView').innerText; }")
    pg.click(".chat-item .export-btn")
    pg.click("#exportPop button:has-text('PDF')")
    pg.wait_for_function("window.printed && window.printed.includes('You said')")
    assert pg.evaluate("document.body.classList.contains('printing')")  # until the dialog closes
    # Self-check: one row per check, with what to do when something needs a look
    pg.click("#toggleSettings")
    pg.click("#selfCheckBtn")
    pg.wait_for_selector(".sc-row")
    names = pg.locator(".sc-row .sc-name").all_inner_texts()
    assert "Engine" in names and "Disk space" in names and "Backups" in names
    assert pg.locator(".sc-summary").inner_text()
    assert pg.errors == []
    ctx.close()


def test_late_voice_result_cannot_replace_another_chat_draft(browser, make_server):
    s = make_server("--model", "echo")
    ctx = browser.new_context()
    ctx.add_init_script("""window.SpeechRecognition = class {
      start() { window.lastSpeech = this; window.lateResult = this.onresult; window.lateEnd = this.onend; }
      abort() { this.aborted = true; }
    };""")
    pg = ctx.new_page()
    pg.goto(s.url + "/")
    ready(pg)
    send(pg, "First conversation")
    pg.fill("#input", "Original text")
    pg.click("#micBtn")
    pg.click("#newChat")
    assert pg.evaluate("lastSpeech.aborted")
    pg.fill("#input", "Second draft")
    pg.evaluate("lateResult({results:[[{transcript:'first conversation'}]]})")
    assert pg.input_value("#input") == "Second draft"
    pg.evaluate("window.oldEnd = lateEnd")
    pg.click("#micBtn")
    pg.evaluate("oldEnd()")
    assert pg.get_attribute("#micBtn", "aria-pressed") == "true"
    pg.click(".chat-item")
    assert pg.input_value("#input") == "Original text"
    ctx.close()


def test_export_fidelity_and_reasoning_consent(browser, make_server):
    import io
    from pypdf import PdfReader

    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    code = "\n".join(f"LINE{i:03d}" for i in range(1, 101))
    answer = "    indented\n\n\nnext\n\n```text\n" + code + "\n```"
    pg.evaluate("""answer => {
      current.messages = [{role:'assistant', answer, reasoning:'PRIVATE'}];
      loadedChats.set(current.id, current);
      chats = [current]; renderSidebar(); window.print = () => {};
    }""", answer)
    pg.click(".export-btn")
    assert not pg.is_checked("#exportPop input")
    with pg.expect_download() as download:
        pg.click("#exportPop button:has-text('Markdown')")
    md = download.value.path().read_text(encoding="utf-8")
    assert answer in md and "PRIVATE" not in md
    pg.click(".export-btn")
    pg.check("#exportPop input")
    with pg.expect_download() as download:
        pg.click("#exportPop button:has-text('Markdown')")
    assert "PRIVATE" in download.value.path().read_text(encoding="utf-8")
    pg.click(".export-btn")
    assert not pg.is_checked("#exportPop input")
    pg.click("#exportPop button:has-text('PDF')")
    pg.wait_for_function("document.body.classList.contains('printing')")
    pg.emulate_media(media="print")
    assert pg.locator("#sidebar").is_hidden()
    pdf = PdfReader(io.BytesIO(pg.pdf()))
    text = "".join(page.extract_text() for page in pdf.pages)
    assert all(line in text for line in code.splitlines())
    assert not any(word in text for word in ("PRIVATE", "Download", "Expand"))
    pg.evaluate("document.getElementById('reasoning').value = 'hide'")
    assert "PRIVATE" not in pg.evaluate("chatMarkdown(current, true)")
    assert not pg.errors


def test_chat_organization_and_find(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "First [literal] [literal]")
    pg.click("#newChat")
    send(pg, "Second")
    pg.click("#selectChats")
    pg.locator(".chat-item input").first.check()
    pg.locator(".chat-item input").last.check()
    pg.evaluate('() => { window.prompt = () => "Work <safe>"; }')
    pg.select_option("#moveChats", "new")
    pg.wait_for_function("!organizing && document.querySelector('#chatFilter').options.length === 4")
    pg.select_option("#chatFilter", "folder:Work <safe>")
    pg.wait_for_function("searchHits?.length === 2")
    pg.click("#selectChats")
    for check in pg.locator(".chat-item input").all():
        check.check()
    pg.click("#addStar")
    pg.wait_for_function("document.querySelectorAll('.star[aria-pressed=true]').length === 2")
    pg.reload()
    ready(pg)
    pg.select_option("#chatFilter", "favorites")
    pg.wait_for_function("searchHits?.length === 2")
    pg.locator(".chat-item .t").filter(has_text="First").click()
    pg.wait_for_selector(".user .bubble:has-text('First')")
    pg.click("#findOpen")
    pg.fill("#findQuery", "[literal]")
    pg.wait_for_selector(".user .bubble.found")
    assert pg.inner_text("#findCount").startswith("1/")
    pg.keyboard.press("Enter")
    assert pg.inner_text("#findCount").startswith("2/")
    pg.keyboard.press("Escape")
    assert not pg.is_visible("#findBar")
    pg.locator(".star").first.click()
    pg.wait_for_function("searchHits?.length === 1")
    assert not pg.errors


def test_chat_cache_and_find_privacy(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate("""() => {
      current.messages = [{role: "assistant", answer: "Visible", reasoning: "hidden-keyword"}];
      renderMessages();
      rememberChat(current);
      rememberChat({id: "unsaved", _dirty: true});
      for (let i = 0; i < 12; i++) rememberChat({id: String(i)});
    }""")
    assert pg.evaluate("loadedChats.size === 6 && loadedChats.has(current.id) && loadedChats.has('unsaved') && !loadedChats.has('0')")
    pg.click("#findOpen")
    pg.fill("#findQuery", "hidden-keyword")
    pg.wait_for_function("document.querySelector('#findCount').textContent === '0/0'")
    pg.click("#newChat")
    assert not pg.is_visible("#findBar") and not pg.input_value("#findQuery")
    assert not pg.errors


def test_answer_settings_and_budget(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    pg.click("#toggleSettings")
    pg.select_option("#qualityProfile", "precise")
    pg.click("#qualityOptions summary")
    pg.fill("#top_k", "0")
    pg.fill("#min_p", "0.05")
    pg.fill("#kb_min_similarity", "0.42")
    pg.press("#kb_min_similarity", "Tab")
    pg.reload()
    ready(pg)
    pg.wait_for_function("!!current")
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, "quality")
    body = req.value.post_data_json
    assert body["quality_profile"] == "precise" and "temperature" not in body
    assert body["top_k"] == 0 and body["min_p"] == 0.05 and body["kb_min_similarity"] == 0.42
    assert pg.evaluate("answerOptions({assistantId:'coder'})") == {"temperature": 0.2}
    assert pg.evaluate("promptBudget(8192)") == 4096
    assert pg.evaluate("msgTokens({role:'user',files:[{text:'1'.repeat(99),preview:'25.000',previewOnly:true}]})") == 8
    for text in ("", "Tổng: 25.000 ₫, 12/03/2026\n" * 9, "第一天签署 2026", "😀 a\u2028b"):
        assert abs(pg.evaluate("estTok", text) - count_tokens(text)) <= 1
    pg.evaluate("loadQuality('other')")
    assert pg.evaluate("answerOptions(current)") == {"temperature": 0.7}
    assert not pg.errors


def test_a_file_full_of_numbers(browser, make_server):
    """Each digit is a token, so such a file is four times as long for the model as the same text in words."""
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("info.ctx = 8192")
    files = [{"name": n, "mimeType": "text/plain", "buffer": t.encode()} for n, t in
             (("words.txt", "invoice " * 1250), ("numbers.txt", "1250000 " * 1250))]  # 10,000 characters each
    pg.set_input_files("#fileInput", files)
    pg.wait_for_function("pendingFiles.length === 2 && !pendingFiles.some(f => f.loading)")
    words, numbers = pg.evaluate("pendingFiles")
    assert words["text"] == ("invoice " * 1250).strip() and not words["truncated"]
    assert numbers["text"].endswith("[Preview only]") and 4500 < numbers["tokens"] < 6000  # as much as fits
    assert len(numbers["text"]) == pytest.approx(numbers["tokens"], rel=0.02)
    assert pg.locator("#attachments").inner_text().count("first part") == 1
    # Without the Office tools nothing can read the rest.
    pg.evaluate("pendingFiles = []; myTools = myTools.filter(t => t.source !== 'Office MCP')")
    pg.set_input_files("#fileInput", files)
    pg.wait_for_function("document.querySelector('#messages').innerText.includes('numbers.txt has about 10K tokens')")
    assert pg.evaluate("pendingFiles.map(f => f.name)") == ["words.txt"]
    assert not pg.errors


def test_memory_rounds_and_reload(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.wait_for_function("!!current")
    requests = []

    def summary(route):
        requests.append(route.request.post_data_json)
        note = "Earlier setup used 7211.\nKeep file tests." if len(requests) == 2 else "Keep file tests."
        route.fulfill(json={"choices": [{"message": {"content": note}, "finish_reason": "stop"}]})

    pg.route("**/app/v1/chat/completions", summary)
    compact = r"""async text => {
      if (current.messages.length) current.messages.pop();
      current.messages.push({role:'user',text},
        {role:'assistant',answer:'long '.repeat(3900) + 'FINAL_TRACE', reasoning:'PRIVATE_THINK'},
        {role:'user',text:'Next'}, {role:'assistant',answer:'Okay'}, {role:'user',text:'Which port?'});
      const stop = new AbortController();
      const first = ensureMemory(current, stop.signal);
      const second = ensureMemory(current, new AbortController().signal);
      stop.abort();
      await Promise.all([first, second]);
      return current.memory;
    }"""
    first = pg.evaluate(compact, "Goal: keep data\nDecision: stay offline\nPort: 7211\nMã lỗi: E-450")
    assert len(requests) == 1
    assert first["version"] == 2 and first["upto"] == 2
    assert "FINAL_TRACE" in str(requests[0]) and "PRIVATE_THINK" not in str(requests)
    second = pg.evaluate(compact, "Đính chính: Port = 9327\nOpen question: Which driver?")
    assert second["upto"] == 6 and len(requests) == 2
    assert all(v in second["text"] for v in ["9327", "keep data", "stay offline", "E-450", "Which driver?"])
    assert "7211" not in second["text"]
    assert s.get("/api/chats/" + pg.evaluate("current.id")).json()["memory"] == second
    pg.reload()
    ready(pg)
    pg.wait_for_selector("details.memory")
    assert pg.evaluate("current.memory") == second
    pg.evaluate("document.querySelector('#system').value = 'Custom prompt'")
    msgs = pg.evaluate("apiMessages()")
    assert msgs[0] == {"role": "system", "content": "Custom prompt"}
    assert msgs[1]["role"] == "user" and "9327" in msgs[1]["content"]
    assert "7211" not in str(msgs) and "PRIVATE_THINK" not in str(msgs)
    pg.click("#newChat")
    assert "9327" not in str(pg.evaluate("apiMessages()"))
    assert not pg.errors


def test_memory_failure_abort_and_legacy(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate("""() => {
      current.memory = {upto:2, text:'Legacy topic'};
      current.messages = [{role:'user',text:'old'}, {role:'assistant',answer:'old'},
        {role:'user',text:'Port: 4010'}, {role:'assistant',answer:'trace '.repeat(4000)},
        {role:'user',text:'step two'}, {role:'assistant',answer:'ok'}, {role:'user',text:'next'}];
    }""")
    assert "Legacy topic" in pg.evaluate("apiMessages()[0].content")
    pg.evaluate("""async () => {
      const abort = new AbortController(), original = window.fetch;
      window.fetch = async () => {
        abort.abort();
        return new Response(JSON.stringify({choices:[{message:{content:'late'}}]}));
      };
      try { await ensureMemory(current, abort.signal); } finally { window.fetch = original; }
    }""")
    assert pg.evaluate("current.memory") == {"upto": 2, "text": "Legacy topic"}
    pg.route("**/app/v1/chat/completions", lambda route: route.fulfill(status=503))
    pg.evaluate("async () => { await ensureMemory(current,new AbortController().signal); renderMessages(); }")
    mem = pg.evaluate("current.memory")
    assert mem["fallback"] and "Legacy topic" in mem["text"] and "4010" in mem["text"]
    assert "excerpts" in pg.inner_text("details.memory summary")
    assert pg.evaluate("current.messages.length") == 7
    assert not pg.errors


def test_memory_priority_and_bounds(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    result = pg.evaluate(r"""() => {
      const sample = {messages:[
        {role:'user',text:'Goal: protect data\nPort is 7777\nPort is now 8800\n```\nPort: 0000\n```'},
        {role:'assistant',answer:'Port: 3333',reasoning:'Private'},
        {role:'user',text:Array.from({length:200},(_,i)=>'Server'+i+': '+i).join('\n'),
          files:[{name:'a',text:'Port: 5555'}]},
        {role:'user',text:'Compiler: zephyr'}]};
      const {records} = memoryRecords(sample,0,sample.messages.length);
      return [records, memoryText({records, version:2},'Which compiler?',35)];
    }""")
    records, note = result
    assert len(records) == 32 and "zephyr" in note and len(note) <= 35
    assert "8800" in str(records) and "protect data" in str(records)
    assert all(x not in str(records) for x in ("0000", "3333", "5555", "7777", "Private"))
    assert not pg.errors


def test_citation_validation_after_stream(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate(r"""() => {
      const answer = "Confirmed [2], missing [9]. [1](https://bogus.example/) `arr[2]`\n\n```js\nlet x = a[9];\n```";
      const searches = [{kind:'docs',status:'done',results:[{n:1, url:'/api/kb/file/a#page=3'}]},
                        {kind:'web',status:'done',results:[{n:2,url:'https://example.org/'}]}];
      for (const m of [{answer, searches}, {answer:"Missing [1]",searches:[{kind:'docs',results:[]}]},
                       {answer:"Array [1]"}]) $("messages").append(assistantBubble(m,0));
    }""")
    assert pg.locator(".md a.cite").first.get_attribute("href") == "https://example.org/"
    assert pg.locator(".md a.cite").last.get_attribute("href") == "/api/kb/file/a#page=3"
    assert pg.locator(".md .unverified").all_text_contents() == ["[9] (unverified)", "[1] (unverified)"]
    assert "arr[2]" in pg.locator(".md code").first.text_content()
    assert "a[9]" in pg.locator(".md pre code").first.text_content()
    assert not pg.errors


def test_small_model_single_field_memory(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current")
    answers = pg.evaluate("""() => {
      info.model = "Tiny-0.5B.gguf";
      const mem = {version:2, records:[
        {kind:"technical", key:"tệp cấu hình", text:"Tệp cấu hình: /opt/test.cfg"},
        {kind:"correction", key:"port", text:"Port: 4111"}]};
      const single = memoryText(mem, "Tệp cấu hình là gì? Chỉ ghi giá trị.");
      const mixed = memoryText(mem, "Port and tệp cấu hình? Return only the value.");
      const general = memoryText(mem, "Explain port changes");
      mem.records.push({kind:"goal", key:"", text:"Stay offline"});
      return [single,mixed,general,memoryText(mem,"What is the port? Just the number.")];
    }""")
    assert answers[0] == "Tệp cấu hình: /opt/test.cfg"
    assert all("4111" in v and "/opt/test.cfg" in v for v in answers[1:])
    assert "Stay offline" in answers[-1]


def test_chat_starters_and_sidebar(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.click("#collapse")
    assert pg.is_hidden("#sidebar")
    pg.keyboard.press("Control+k")
    assert pg.evaluate("document.activeElement.id") == "search"
    pg.set_viewport_size({"width": 360, "height": 780})
    pg.click("#collapse")
    pg.fill("#input", "my project")
    pg.click(".starters button:has-text('Brainstorm')")
    assert pg.input_value("#input") == "Brainstorm ideas for my project"
    assert pg.locator(".msg").count() == 0
    assert pg.evaluate("document.activeElement.id") == "input"
    pg.click("#docs")
    pg.wait_for_selector("#docsPop")
    menu = pg.locator("#docsPop").bounding_box()
    assert 0 <= menu["y"] < menu["y"] + menu["height"] <= pg.locator("#form").bounding_box()["y"]
    pg.click("#input")
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "hello")
    assert request.value.post_data_json["server_tools"] is True
    assert pg.is_hidden(".starters")
    assert not pg.errors


def test_header_theme_switch(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    pg.emulate_media(color_scheme="light")
    assert pg.input_value("#theme") == "dark"
    assert pg.is_visible("header #appearance .sun")
    assert pg.evaluate("getComputedStyle(document.body).colorScheme") == "dark"
    pg.click("#appearance")
    pg.reload()
    ready(pg)
    assert pg.input_value("#theme") == "light"
    assert pg.is_visible("header #appearance .moon")
    pg.click("#appearance")
    assert pg.get_attribute("#syntax-dark", "media") == "all"
    pg.click("#toggleSettings")
    pg.select_option("#theme", "system")
    assert pg.is_visible("#appearance .moon")
    pg.emulate_media(color_scheme="dark")
    pg.wait_for_selector("#appearance .sun")
    assert not pg.errors


def test_chat_header_readiness(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    status = pg.locator("#serverStatus")
    assert status.inner_text() == "Ready"
    assert "echo" not in pg.locator("header").inner_text()
    for state, label in [("loading", "Loading…"), ("draining", "Stopping…"), ("error", "Unavailable")]:
        pg.route("**/health", lambda route, request, value=state: route.fulfill(json={"status": value, "model": "private-name"}))
        pg.evaluate("loadInfo()")
        assert status.inner_text() == label
        assert "private-name" not in pg.locator("header").inner_text()
        pg.unroute("**/health")
    pg.route("**/health", lambda route: route.abort())
    pg.evaluate("loadInfo()")
    assert status.inner_text() == "Restarting…"     # it was there a moment ago
    pg.evaluate("lastReady = 0; loadInfo()")
    assert status.inner_text() == "Offline"
    pg.unroute("**/health")
    ready(pg)
    assert status.inner_text() == "Ready"
    assert not pg.errors


def test_message_sent_during_a_restart_waits_for_the_server(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    down = {"on": True, "sent": 0}

    def gate(route):
        if "/chat/completions" in route.request.url:
            down["sent"] += 1
        if down["on"]:
            route.abort()
        else:
            route.continue_()

    pg.route("**/health", gate)
    pg.route("**/app/v1/chat/completions", gate)
    pg.fill("#input", "are you there")
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('#replyStatus').textContent.includes('restarting')", timeout=30000)
    down["on"] = False
    pg.wait_for_function("document.querySelector('.assistant')?.textContent.includes('are you there')", timeout=30000)
    pg.wait_for_selector("#send:has-text('Send')")      # until then the page ignores Enter
    assert down["sent"] == 2 and pg.locator(".user").count() == 1
    # A refusal that isn't a restart is shown at once, not repeated.
    down["sent"] = 0
    pg.unroute("**/app/v1/chat/completions")
    pg.route("**/app/v1/chat/completions", lambda route: (down.update(sent=down["sent"] + 1),
                                                          route.fulfill(status=503, json={"detail": "Queue is full"})))
    send(pg, "again")
    assert down["sent"] == 1 and "Queue is full" in pg.locator("body").inner_text()
    assert not pg.errors


def test_message_sent_before_the_page_has_opened_a_chat(browser, make_server):
    s = make_server("--model", "echo")
    pg = browser.new_context().new_page()
    held = []
    pg.route("**/app/v1/conversations", lambda route: held.append(route) if not held else route.continue_())
    pg.goto(s.url + "/")
    pg.wait_for_selector('#serverStatus[data-status="ok"]', timeout=20000)
    pg.fill("#input", "early bird")
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('.assistant')?.textContent.includes('early bird')", timeout=30000)
    assert held
    pg.fill("#input", "still typing")
    with pg.expect_response("**/app/v1/conversations"):
        held[0].continue_()
    pg.wait_for_timeout(500)
    assert pg.locator(".user").count() == 1 and pg.input_value("#input") == "still typing"
    assert pg.locator(".chat-item").count() == 1


def test_message_sent_before_the_page_knows_who_you_are(browser, make_server):
    pg, answer = starting_page(browser, make_server("--model", "echo"))
    sent = []
    pg.on("request", lambda r: sent.append(r.post_data_json) if r.url.endswith("/app/v1/chat/completions") else None)
    pg.wait_for_selector('#serverStatus[data-status="ok"]', timeout=20000)
    pg.fill("#input", "early bird")
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('#send').textContent === 'Stop'")
    pg.click("#send")
    pg.wait_for_function("document.querySelector('#send').textContent === 'Send'")
    pg.click(".actions button:text-is('Retry')")
    pg.wait_for_function("document.querySelector('#send').textContent === 'Stop'")
    pg.wait_for_timeout(500)
    assert not sent
    answer()
    pg.wait_for_function("document.querySelector('.assistant')?.textContent.includes('early bird')", timeout=30000)
    assert len(sent) == 1 and sent[0]["web_search"] is True and "chat_template_kwargs" not in sent[0]
    assert sent[0]["use_previews"] is True      # the server's tools are known too
    assert pg.locator(".user").count() == 1 and not pg.errors


def test_message_sent_while_the_model_loads_keeps_your_choices(browser, make_server, tmp_path):
    from conftest import FAKE_ENGINE
    loading = tmp_path / "loading"
    loading.touch()
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"FAKE_LOADING_WHILE": str(loading)},
                    wait_status=("loading",))
    ctx = browser.new_context()
    ctx.add_init_script("localStorage.setItem('llm_quality:m.gguf:qualityProfile', 'precise');"
                        "localStorage.setItem('llm_quality:m.gguf:top_k', '7')")
    pg = page(browser, s, ctx=ctx)
    pg.wait_for_selector('#serverStatus[data-status="loading"]', timeout=20000)
    with pg.expect_request("**/app/v1/chat/completions") as sent:
        pg.fill("#input", "early bird")
        pg.keyboard.press("Enter")
    loading.unlink()
    body = sent.value.post_data_json
    assert body.get("quality_profile") == "precise" and body.get("top_k") == 7 and "temperature" not in body
    pg.wait_for_function("document.querySelector('.assistant')?.textContent.includes('Hello from the engine')", timeout=30000)
    assert not pg.errors


def test_a_failed_account_check_changes_nothing(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.route("**/api/me", lambda route: route.abort())      # the server is away as Settings asks again
    with pg.expect_event("requestfailed", lambda r: r.url.endswith("/api/me")):
        pg.click("#toggleSettings")
    pg.click("#toggleSettings")
    with pg.expect_request("**/app/v1/chat/completions") as sent:
        send(pg, "still me")
    body = sent.value.post_data_json
    assert body["web_search"] is True and "chat_template_kwargs" not in body
    assert not pg.errors


def test_page_says_why_a_held_message_takes_long(browser, make_server):
    from llmserver import handover
    from conftest import SERVER
    s = make_server("--model", "echo", name="held")
    pg = page(browser, s)
    ready(pg)
    logs = str(s.dir / "logs")
    held = subprocess.run([sys.executable, str(SERVER.parent / "llmserver/handover.py"), "hold", logs, str(os.getpid())], timeout=90)
    assert held.returncode == 0
    try:
        s.stop()
        pg.fill("#input", "are you there")
        pg.keyboard.press("Enter")
        pg.wait_for_function("document.querySelector('#replyStatus').textContent.includes('restarting')", timeout=30000)
        make_server("--model", "echo", name="held", port=s.port)
        pg.wait_for_function("document.querySelector('.assistant')?.textContent.includes('are you there')", timeout=30000)
        assert pg.locator(".user").count() == 1 and not pg.errors
    finally:
        handover.release(logs)


def test_automatic_web_search(browser, make_server, fake_search):
    from conftest import FAKE_ENGINE
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"BRAVE_ENDPOINT": fake_search.url + "/brave", "DDG_ENDPOINT": fake_search.url + "/ddg",
                         "LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{fake_search.port}"})
    pg = page(browser, s)
    ready(pg)
    pg.evaluate("localStorage.setItem('llm_web', 'off'); localStorage.setItem('llm_thinking', 'on')")
    pg.reload()
    ready(pg)
    assert pg.locator("#web, #aWeb").count() == 0
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "hello")
    assert request.value.post_data_json["web_search"] is True
    assert "chat_template_kwargs" not in request.value.post_data_json
    assert pg.locator(".assistant details.reasoning").last.is_visible()
    assert not any(r.get("tool_text") for r in s.engine_requests())
    pg.select_option("#assistant", "coder")
    send(pg, "any news on llama.cpp?")
    assert any("release b9999" in (r.get("tool_text") or "") for r in s.engine_requests())
    assert all(not r.get("template_kwargs") for r in s.engine_requests()
               if not (r.get("system") or "").startswith("Create a public task plan."))
    assert request.value.post_data_json["task_plan"] is True
    plan = pg.locator(".assistant .taskPlan").last
    assert request.value.post_data_json["planning_mode"] == "auto"
    assert "Updated plan" not in plan.inner_text()
    assert plan.locator(":scope > ol > li[data-state=done]").count() == 3
    assert plan.locator("[aria-current=step]").count() == 0
    assert "3 of 3 complete" in plan.inner_text()
    assert not plan.evaluate("p => p.open")
    plan.locator(":scope > summary").click()
    assert plan.locator(":scope > ol").is_visible()
    pg.evaluate("renderMessages()")
    assert plan.evaluate("p => p.open")
    assert "Find release news" in plan.inner_text()
    assert "Check the answer" in plan.inner_text()
    plan.locator("li details summary").first.click()
    assert plan.locator("li details a").count() > 0
    assert "Summarize the updates" in plan.inner_text()
    assert "Verify the release" not in pg.locator(".assistant .md").last.inner_text()
    pg.reload()
    ready(pg)
    pg.wait_for_selector(".taskPlan:has-text('3 of 3 complete')")
    assert not plan.evaluate("p => p.open")
    assert pg.errors == []



def start_step_stream(pg, prompt):
    ready(pg)
    pg.wait_for_function("!!current")
    # Send one event at a time to inspect the DOM between model and tool responses.
    pg.evaluate(r"""() => {
      const realFetch = window.fetch;
      window.fetch = (url, options) => {
        if (url !== "/app/v1/chat/completions") return realFetch(url, options);
        return Promise.resolve(new Response(new ReadableStream({
          start(controller) {
            window.emitStep = event => {
              const data = event ? JSON.stringify(event) : "[DONE]";
              controller.enqueue(new TextEncoder().encode("data: " + data + "\n\n"));
              if (!event) controller.close();
            };
            options.signal.addEventListener("abort", () => controller.error(new DOMException("Stop", "AbortError")));
          }
        })));
      };
    }""")
    pg.fill("#input", prompt)
    pg.press("#input", "Enter")
    pg.wait_for_function("!!window.emitStep")

    def emit(event):
        pg.evaluate("event => window.emitStep(event)", event)

    return emit


def test_continuing_answer_progress(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    emit = start_step_stream(pg, "Write a long answer.")
    panel = pg.locator(".taskPlan").last
    emit({"type": "plan.updated", "plan": ["Write the guide", "Check the guide"], "plan_tools": ["answer", "verify"]})
    emit({"type": "text.delta", "text": "First part"})
    emit({"type": "run.stage", "stage": "continuing", "continuation": 1})
    pg.wait_for_selector('#replyStatus:has-text("Continuing the answer")')
    assert panel.locator("[data-state=active]").inner_text() == "Write the guide"
    assert panel.locator("[data-state=pending]").inner_text() == "Check the guide"
    assert pg.locator(".assistant .md").last.inner_text() == "First part"
    emit({"type": "text.delta", "text": " and second part.", "pieces": 4})  # a stored reply joins what it got at once
    emit({"type": "run.stage", "stage": "checking"})
    pg.wait_for_selector('[data-state=active]:has-text("Check the guide")')
    emit({"type": "answer.checked", "assessment": {"state": "done", "kind": "local checks", "notes": []}})
    emit({"type": "answer.finished", "finish_reason": "stop"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert pg.locator(".assistant").count() == 1
    assert pg.locator(".assistant .md").last.inner_text() == "First part and second part."
    assert pg.evaluate("current.messages.at(-1).stats.completion") == 5
    assert "2 of 2 complete" in panel.inner_text()
    assert pg.is_hidden("#replyStatus")
    assert not pg.errors


def test_draft_is_readable_while_it_is_checked(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    emit = start_step_stream(pg, "Compare the two plans.")
    answer = lambda: pg.locator(".assistant .md").last.inner_text()
    emit({"type": "plan.updated", "plan": ["Compare the plans", "Check it"], "plan_tools": ["answer", "verify"]})
    emit({"type": "run.stage", "stage": "drafting"})
    emit({"type": "text.draft", "draft": "Let me look"})
    pg.wait_for_function("document.querySelector('.assistant .md').innerText === 'Let me look'")
    emit({"search": {"kind": "docs", "query": "plans", "event_id": "1", "status": "searching"}})     # not an answer after all
    emit({"search": {"kind": "docs", "query": "plans", "event_id": "1", "status": "done", "results": []}})
    emit({"type": "run.stage", "stage": "drafting"})
    emit({"type": "text.draft", "draft": "Plan A costs 10"})
    emit({"type": "text.draft", "draft": " and plan B 12.", "pieces": 4})
    emit({"type": "run.stage", "stage": "checking"})
    pg.wait_for_selector('.stats:has-text("Draft, still being checked")')
    assert answer() == "Plan A costs 10 and plan B 12."
    pg.wait_for_selector('#replyStatus:has-text("Checking the draft")')
    emit({"type": "answer.checked", "assessment": {"state": "done", "kind": "local checks", "notes": [], "corrected": True}})
    emit({"type": "text.delta", "text": "Plan A costs 10 and plan B costs 11."})
    emit({"type": "answer.finished", "finish_reason": "stop"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert answer() == "Plan A costs 10 and plan B costs 11."
    assert "raft" not in pg.locator(".assistant .stats").last.inner_text()
    assert pg.evaluate("current.messages.at(-1).answer") == answer() and not pg.errors


def test_stopping_during_the_check_keeps_the_draft(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    emit = start_step_stream(pg, "Compare the two plans.")
    emit({"type": "run.stage", "stage": "drafting"})
    emit({"type": "text.draft", "draft": "<think>hm</think>Plan A is cheaper."})
    pg.wait_for_selector('.stats:has-text("Draft, still being checked")')
    pg.click("#send")
    pg.wait_for_selector("#send.primary")
    assert pg.locator(".assistant .md").last.inner_text() == "Plan A is cheaper."
    assert "Draft, not checked" in pg.locator(".assistant .stats").last.inner_text()
    assert "_draft" not in pg.evaluate("Object.keys(current.messages.at(-1))") and not pg.errors


def test_live_step_progress(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=1100)
    emit = start_step_stream(pg, "Find the latest release and compare it with the previous one.")
    panel = pg.locator(".taskPlan").last
    emit({"plan": ["Identify the releases", "Check the release notes", "Compare the changes"],
          "plan_tools": ["prepare", "web_search", "answer"]})
    pg.wait_for_selector('[data-state=active]:has-text("Identify the releases")')
    assert panel.locator("[data-state=pending]").count() == 2
    search = {"kind": "web", "query": "release notes"}
    emit({"search": {**search, "status": "searching"}})
    pg.wait_for_selector('[data-state=active]:has-text("Check the release notes")')
    assert panel.locator("[data-state=done]").count() == 1
    assert panel.locator("[data-state=done] svg.stepBadge path").count() == 1
    assert panel.locator('[aria-label$=", Not done"]').count() == 1
    spinner = panel.locator('[aria-label$=", In progress"] .stepBadge circle')
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "stepSpin"
    assert panel.locator('[aria-label$=", Done"]').count() == 1
    assert panel.locator("li:not([data-state=done]) svg.stepBadge path").count() == 0
    assert panel.locator("[data-state=pending] svg.stepBadge circle").count() == 1
    assert all(not text for text in panel.locator(".stepBadge").all_text_contents())
    assert pg.inner_text("#replyStatus") == "Check the release notes"
    pg.set_viewport_size({"width": 390, "height": 820})
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
    assert pg.is_hidden("#sidebar .chat-item.active .star")
    emit({"search": {**search, "status": "done", "results": []}})
    emit({"plan": ["Explain the missing evidence"], "plan_tools": ["answer"]})
    pg.wait_for_selector('[data-state=active]:has-text("Explain the missing evidence")')
    assert panel.locator(":scope > details ol").first.evaluate("el => getComputedStyle(el).listStyleType") == "none"
    assert panel.locator("[data-state=done]").count() == 1
    assert panel.locator("[data-state=insufficient]").count() == 1
    emit({"choices": [{"delta": {"content": "No sources were found."}}]})
    emit({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert panel.evaluate("p => p.open")
    assert "2 of 3 complete" in panel.inner_text()
    assert panel.locator("[data-state=insufficient]").count() == 1
    assert panel.locator("[aria-current=step]").count() == 0
    pg.evaluate("delete window.emitStep")
    pg.fill("#input", "Check again")
    pg.press("#input", "Enter")
    pg.wait_for_function("!!window.emitStep")
    emit({"plan": ["Retry the search", "Summarize"], "plan_tools": ["web_search", "answer"]})
    emit({"search": {**search, "status": "searching"}})
    emit({"search": {**search, "status": "error", "error": "Unavailable"}})
    pg.wait_for_selector('[data-state=failed]:has-text("Retry the search")')
    pg.click("#send")
    pg.wait_for_selector("[data-state=stopped]")
    assert panel.evaluate("p => p.open")
    assert panel.locator("[data-state=done]").count() == 0
    assert not pg.errors


def test_plan_editor_approval_and_modes(browser, make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server, width=390)
    ready(pg)
    pg.click("#toggleSettings")
    assert pg.input_value("#planningMode") == "auto"
    pg.select_option("#planningMode", "fast")
    assert pg.is_disabled("#reviewPlan")
    pg.click("#toggleSettings")
    send(pg, "Compare apples and pears")
    assert pg.locator(".taskPlan:visible").count() == 0
    assert len(server.engine_requests()) == 1
    pg.click("#toggleSettings")
    pg.select_option("#planningMode", "standard")
    pg.check("#reviewPlan")
    pg.click("#toggleSettings")
    pg.fill("#input", "Any news?")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    assert pg.locator("#planEditor").evaluate("d => d.scrollWidth <= d.clientWidth")
    assert len(server.engine_requests()) == 2
    assert not server.get("/health").json()["active"]
    pg.click("#cancelPlan")
    pg.wait_for_selector("#send.primary")
    assert len(server.engine_requests()) == 2
    pg.fill("#input", "Any news?")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    pg.click("#addAction")
    pg.locator("#planRows button").last.click()
    pg.locator("#planRows button").first.click()
    pg.locator('#planRows [data-tool="answer"] input').fill("Write a short response")
    with pg.expect_request("**/app/v1/chat/completions") as request:
        pg.click("#approvePlan")
    pg.wait_for_selector("#send.primary")
    assert request.value.post_data_json["approved_plan"][0] == {"tool":"answer", "label":"Write a short response"}
    assert "Approved plan" in pg.locator(".taskPlan").last.inner_text()
    plan = pg.locator(".taskPlan").last
    if not plan.evaluate("p => p.open"):
        plan.locator(":scope > summary").click()
    assert "Write a short response" in plan.inner_text()
    assert len(server.engine_requests()) == 4
    assert not any(r["tool_text"] for r in server.engine_requests() if r.get("tool_text"))
    pg.reload()
    ready(pg)
    assert pg.input_value("#planningMode") == "standard" and pg.is_checked("#reviewPlan")
    assert not pg.errors


def test_deep_progress_states_and_results(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate("""() => {
        const m = {role:'assistant', answer:'', planningMode:'deep', searches:[]};
        current.messages.push(m);
        taskProgress.revise(m, ['Find totals','Summarize','Check'], ['calculator','answer','verify']);
        const emit = (status, extra={}) => {
          const event = {kind:'tool', tool:'calculator', status, ...extra};
          const i = m.searches.length - (status === 'searching' ? 0 : 1);
          m.searches[i] = event;
          taskProgress.toolEvent(m,event,i);
          renderMessages();
        };
        emit('searching');
        emit('error',{error:'Invalid expression'});
        emit('searching',{retry:true});
        window.nextPlanEvent = () => {
          emit('done',{retry:true, summary:'12 + 4 = 16',files:[{name:'total.txt',url:'/api/files/123',size:2}]});
          taskProgress.stage(m,'checking');
          taskProgress.stage(m,'correcting');
          renderMessages();
        };
        window.endPlan = () => {
          taskProgress.stage(m,'',{state:'done',kind:'model and local checks',notes:[],corrected:true});
          m.answer = '16'; m.finish = 'stop';
          taskProgress.finish(m);
          renderMessages();
        };
    }""")
    retry = pg.wait_for_selector('[data-state=retrying]')
    assert retry.get_attribute("aria-label").endswith(", In progress")
    assert not retry.query_selector("small, .stepBadge path")
    pg.evaluate("nextPlanEvent()")
    retry = pg.wait_for_selector('[data-state=retrying]')
    assert retry.get_attribute("aria-label").endswith(", In progress")
    assert not retry.query_selector("small, .stepBadge path")
    assert pg.locator('[aria-label="Summarize, Done"] .stepBadge path').is_visible()
    pg.evaluate("endPlan()")
    panel = pg.locator(".taskPlan").last
    assert panel.locator("[data-state=failed]").count() == 1
    assert panel.evaluate("p => p.open")
    pg.locator('.taskPlan li:has-text("12 + 4") summary').first.click()
    assert pg.is_visible('.taskPlan a[download="total.txt"]')
    pg.locator('.taskPlan li:has-text("Corrected and checked") summary').click()
    assert "Corrected and checked again." in pg.locator(".taskPlan").last.inner_text()
    assert pg.locator(".taskPlan").last.evaluate("d => d.scrollWidth <= d.clientWidth")
    assert not pg.errors


def test_concurrent_plan_and_admin_quality(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    send(pg, "hello")
    pg.evaluate("openUsage()")
    table = pg.locator('table[aria-label="Answer plans by requested mode"]')
    table.wait_for()
    assert "1/1" in table.inner_text()
    assert "Corrections accepted" in table.inner_text() and "First token" in table.inner_text()
    assert table.evaluate("t => t.getBoundingClientRect().right <= window.innerWidth")
    pg.click("#usageClose")
    pg.evaluate("""() => {
        const m = {role:'assistant', answer:'', searches:[]};
        current.messages.push(m);
        const labels = ["Find prices","Find fees","Compare"];
        const tools = ["web_search","web_search","answer"];
        taskProgress.revise(m, labels, tools, labels.map((label,i) => ({
          label, tool:tools[i], id:String(i+1), state:"pending", depends_on:[]
        })));
        window.readResult = (i, status) => {
          const event = {kind:"web", status, query:labels[i], step_id:String(i+1),
            results:[{n:i+1, title:"Source", url:"https://example.org"}]};
          if (status === "done") Object.assign(event,{result_count:1, elapsed_ms:45});
          m.searches[i] = event;
          taskProgress.toolEvent(m, event, i);
          renderMessages();
        };
        readResult(0, "searching"); readResult(1, "searching");
    }""")
    plan = pg.locator(".taskPlan").last
    assert plan.locator("[data-state=active]").count() == 2
    pg.evaluate("readResult(1, 'done')")
    assert "Find fees" in plan.locator("[data-state=done]").inner_text()
    assert "45 ms" not in plan.inner_text()
    plan.locator("[data-state=done] summary").click()
    assert "1 result" in plan.inner_text() and "45 ms" in plan.inner_text()
    assert "Find prices" in plan.locator("[data-state=active]").inner_text()
    pg.evaluate("""() => {
        const m = current.messages.at(-1);
        taskProgress.stage(m, "", {state:"done", notes:[], steps:[
          {id:"1", state:"done"}, {id:"2", state:"done"}, {id:"3", state:"done"}
        ]});
        m.finish = "stop";
        m.answer = "Compared";
        taskProgress.finish(m);
        renderMessages();
    }""")
    assert "3 of 3 complete" in plan.inner_text()
    plan.locator(":scope > summary").click()
    assert plan.locator('[aria-label$=", Done"] .stepBadge path').count() == 3
    assert plan.locator('[aria-label$=", In progress"]').count() == 0
    # A saved chat from an older client can contain stale step states.
    pg.evaluate("""() => {
        const saved = JSON.parse(JSON.stringify(current.messages.at(-1)));
        saved.progress[0].state = "skipped";
        current.messages[current.messages.length - 1] = saved;
        renderMessages();
    }""")
    assert "3 of 3 complete" in plan.inner_text()
    assert plan.locator('[aria-label="Find prices, Done"] .stepBadge path').count() == 1
    assert not pg.errors


def test_completed_review_with_limited_evidence(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "hello")
    pg.evaluate("""() => {
        const steps = ["web_search", "answer", "verify"].map((tool, i) => ({
          id: String(i + 1), tool, label: ["Search", "Write answer", "Check answer"][i],
          state: i === 0 ? "done" : "insufficient"
        }));
        const m = {role:"assistant", answer:"Here is the answer.", finish:"stop",
          plans:[steps.map(s => s.label)], progress:steps, searches:[],
          assessment:{state:"insufficient", confidence:"limited", kind:"model and local checks",
            notes:["Missing citation"], steps:structuredClone(steps)}};
        current.messages.push(m);
        renderMessages();
    }""")
    plan = pg.locator(".taskPlan").last
    assert "3 of 3 complete" in plan.inner_text()
    assert "Limited evidence" in plan.inner_text()
    plan.locator(":scope > summary").click()
    assert plan.locator('[aria-label$=", Done"] .stepBadge path').count() == 3
    last = plan.locator(":scope > ol > li").last
    assert last.locator(".stepBadge path").is_visible()
    colors = last.evaluate("""li => ["circle", "path"].map(tag => {
        const style = getComputedStyle(li.querySelector(tag));
        return tag === "circle" ? style.fill : style.stroke;
    })""")
    assert colors in (["rgb(22, 132, 97)", "rgb(255, 255, 255)"],
                      ["rgb(91, 215, 164)", "rgb(16, 43, 35)"])
    last.locator("summary").click()
    assert "Missing citation" in last.inner_text()
    assert pg.evaluate("current.messages.at(-1).progress.at(-1).state") == "insufficient"
    assert not pg.errors


def test_format_check_visible_on_collapsed_plan(browser, make_server):
    from conftest import FAKE_ENGINE
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, s, width=375)
    ready(pg)
    send(pg, "Summarize caching in 2 bullets.")
    panel = pg.locator(".assistant .taskPlan").last
    assert "Needs review" in panel.locator(":scope > summary").inner_text()
    assert not panel.evaluate("p => p.open")
    panel.locator(":scope > summary").click()
    check = panel.locator(":scope > ol > li").last
    assert "2 bullet points" in check.inner_text()
    check.locator("summary").click()
    assert "Use exactly 2 bullet points." in check.inner_text()
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
    assert not pg.errors


def test_pause_cancel_step_and_resume_after_reload(browser, make_server, fake_search):
    from conftest import FAKE_ENGINE
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"BRAVE_ENDPOINT": fake_search.url + "/brave", "DDG_ENDPOINT": fake_search.url + "/ddg",
                         "LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{fake_search.port}"})
    pg = page(browser, s, width=375)
    ready(pg)
    pg.click("#toggleSettings")
    pg.select_option("#planningMode", "standard")
    pg.click("#toggleSettings")
    pg.evaluate("document.getElementById('planTokens').value = '400'")
    pg.evaluate("document.getElementById('planSeconds').value = '60'")
    # Keep the first transport open long enough to pause after the plan frame.
    pg.evaluate("""() => {
        const original = window.fetch;
        window.fetch = async (...args) => {
          const r = await original(...args);
          if (args[0] !== "/app/v1/chat/completions") return r;
          const text = await r.text();
          const frame = text.split("\\n").find(line => line.includes('"plan_id"'));
          return new Response(new ReadableStream({start(c) {
            c.enqueue(new TextEncoder().encode(frame + "\\n\\n"));
            args[1].signal.addEventListener("abort", () => c.error(new DOMException("Stopped", "AbortError")));
          }}));
        };
    }""")
    with pg.expect_request("**/app/v1/chat/completions") as req:
        pg.fill("#input", "Any news on llama.cpp?")
        pg.keyboard.press("Enter")
    body = req.value.post_data_json
    assert body["plan_checkpoint"] and body["plan_seconds"] == 60 and body["plan_tokens"] == 400
    panel = pg.locator(".taskPlan").last
    search = panel.locator('li:has-text("Find release news")')
    search.locator("summary").click()
    assert search.locator(".planTools button").all_inner_texts() == ["Pause here", "Cancel step"]
    with pg.expect_request("**/app/v1/chat/completions") as req:
        search.get_by_role("button", name="Cancel step").click()
    command = req.value.post_data_json["resume_plan"]
    assert command["action"] == "cancel" and command["step"] == "1"
    pg.wait_for_selector('.taskPlan li[data-state=skipped]:has-text("Find release news")')
    pg.get_by_role("button", name="Pause plan", exact=True).click()
    pg.get_by_role("button", name="Resume plan", exact=True).wait_for()
    pg.wait_for_function("!current._dirty")
    pg.reload()
    ready(pg)
    with pg.expect_request("**/app/v1/chat/completions") as req:
        pg.get_by_role("button", name="Resume plan", exact=True).click()
    assert req.value.post_data_json["resume_plan"]["action"] == "resume"
    pg.wait_for_function("!controller && !!current.messages.at(-1).answer")
    assert search.get_attribute("data-state") == "skipped"      # a cancelled step stays cancelled
    if not panel.evaluate("p=>p.open"):
        panel.locator(":scope > summary").click()
    for summary in panel.locator("li details summary").all():
        summary.click()
    # Finished steps show their results and have no buttons.
    assert all(panel.locator("li details").evaluate_all("steps => steps.map(d => d.open && d.children.length > 1)"))
    assert panel.locator("button").count() == 0
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
    assert not pg.errors


def test_office_chat(browser, make_server, tmp_path):
    """Optionally run unmarked natural-language prompts against a local GGUF instead of the fake."""
    from conftest import FAKE_ENGINE
    from test_office_chat import REPORT, SCRIPT, verify_files
    from test_office_mcp import sales

    model = os.environ.get("LLM_OFFICE_MODEL")
    if model:
        server = make_server("--model", model, "--llama-server", os.environ["LLM_OFFICE_ENGINE"],
                             "--device", "cpu", "--parallel", "1", "--threads", "4", "--ctx", "8192")
    else:
        server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server)
    ready(pg)
    pg.wait_for_function("!!current")
    source = tmp_path / "Sales.xlsx"
    source.write_bytes(sales())
    pg.set_input_files("#fileInput", str(source))
    pg.wait_for_function("pendingFiles[0]?.id")
    original = pg.evaluate("pendingFiles[0].id")

    def ask(question, script):
        pg.fill("#input", question if model else question + script)
        pg.press("#input", "Enter")
        pg.wait_for_function("document.querySelector('#send').textContent==='Send' && !document.querySelector('#send').disabled",
                             timeout=350000 if model else 30000)
        msg = pg.evaluate("current.messages.at(-1)")
        assert msg.get("answer") and msg.get("searches"), msg
        return msg

    report = ask(REPORT, SCRIPT)
    files = verify_files(server, report["searches"])
    assert "1,900" in report["answer"]
    assert pg.locator(".downloads .dl").count() == 4
    with pg.expect_download() as download:
        pg.locator(".downloads .dl").last.click()
    assert download.value.path().read_bytes() == server.get(files[-1]["url"]).content
    assert server.get("/api/files/" + original).content == source.read_bytes()
    followup = ask("How many pages are in the latest PDF?", " tool:inspect_file {}")
    assert followup["searches"][0]["tool"] == "inspect_file"
    if model:
        assert "1" in followup["answer"] or "one" in followup["answer"].lower()
    profile = ask("Profile missing values in Sales.xlsx.", " tool:profile_data {}")
    assert profile["searches"][0]["tool"] == "profile_data"
    assert profile["searches"][0]["status"] == "done"
    listing = ask("List my saved files.", " tool:find_files {}")
    assert listing["searches"][0]["tool"] == "find_files"
    assert len(listing["searches"][0]["matches"]) == 5
    assert pg.locator(".downloads .dl").count() == 9
    assert not pg.errors
    pg.context.close()


@pytest.mark.parametrize("keep_plan, button", [(True, "Resume plan"), (False, "Continue")])
def test_a_file_that_was_too_long_starts_again_with_more_room(browser, make_server, keep_plan, button):
    from conftest import FAKE_ENGINE
    from test_long_files import WORD, tries
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, s, width=375)
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate("keep => { $('maxTokens').value = 304; $('keepPlan').checked = keep; }", keep_plan)
    send(pg, WORD["Office step"])
    pg.wait_for_selector(".msg.assistant:last-child .actions button:text-is('Retry')")
    last = pg.locator(".msg.assistant").last
    assert "longer than the limit for one reply" in last.inner_text() and tries(s) == [304, 608]
    last.locator("button", has_text=button).click()  # goes on with the text otherwise, and nothing can write the file
    pg.wait_for_selector(".downloads .dl")
    assert tries(s) == [304, 608, 608, 1216] and pg.locator(".msg.assistant").count() == 1
    assert not pg.errors


def test_office_steps_leave_questions_to_normal_chat(browser, make_server, tmp_path):
    """The page decides which options and files each request carries, so check the split with its real requests."""
    from conftest import FAKE_ENGINE
    from test_office_mcp import sales

    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server)
    ready(pg)
    source = tmp_path / "Sales.xlsx"
    source.write_bytes(sales())
    pg.set_input_files("#fileInput", str(source))
    pg.wait_for_function("pendingFiles[0]?.id")

    def ask(question):
        before = len(server.engine_requests())
        send(pg, question)
        reply = pg.evaluate("current.messages.at(-1)")
        assert reply["answer"], reply
        return [(s["tool"], s["status"]) for s in reply.get("searches") or []], server.engine_requests()[before:]

    used, _ = ask('Which department earns the most? tool:analyze_table {"operation":"top","column":"Revenue","limit":1}')
    assert used == [("analyze_table", "done")]
    used, asked = ask("Write a Python function to validate an email address. tool:draft_email {}")
    assert not used and all(r["tool_choice"] != "required" for r in asked)
    # The writer needs the conversation. Without it "our results" means nothing.
    used, asked = ask('Create a Word document about our results. tool:create_report {"title":"Results","content":"Design leads."}')
    assert used == [("create_report", "done")]
    writing = next(r for r in asked if r["tool_choice"] == "required")
    assert writing["roles"] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert pg.locator(".downloads .dl").count() == 1 and not pg.errors
    pg.context.close()


def test_office_extended_browser(browser, make_server, tmp_path):
    """Same prompts and artifact checks as the live catalog, with deterministic inference."""
    import json
    import shutil
    from conftest import FAKE_ENGINE
    from office_next_live import exercise_catalog
    from test_office_mcp import NEW_NAMES

    from llmserver.office_pool import PUBLIC
    replies = dict.fromkeys({PUBLIC[n] for n in NEW_NAMES} | {"convert_file", "inspect_file"}, {})
    replies.update(organize_pdf={"pages": [1, 2]}, extract_fields={"fields": ["City", "Project"]},
                   create_chart={"title": "Revenue", "label_column": "Department", "value_column": "Revenue"})
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                         env={"FAKE_FUNCTIONS": json.dumps(replies)})
    exercise_catalog(browser, server, tmp_path, ocr_available=bool(shutil.which("tesseract") or os.name == "nt"))


def test_specialist_roles_and_opt_out(browser, make_server):
    from conftest import FAKE_ENGINE
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, s, width=375)
    ready(pg)
    q = "Oak=8, Ash=10, Elm=-1. Order names by value, lowest first. Return only comma-separated names."
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, q)
    assert req.value.post_data_json["plan_specialists"]
    panel = pg.locator(".taskPlan").last
    if not panel.evaluate("p=>p.open"):
        panel.locator(":scope > summary").click()
    trail = panel.locator(".planRoles")
    assert trail.is_visible() and "Analyst (local)" in trail.text_content()
    assert "Reviewer" in trail.text_content() and panel.evaluate("p=>p.scrollWidth<=p.clientWidth")
    pg.click("#toggleSettings")
    pg.select_option("#planningMode", "fast")
    assert not pg.locator("#specialistSetting").is_visible()
    pg.select_option("#planningMode", "auto")
    pg.uncheck("#planSpecialists")
    pg.reload()
    ready(pg)
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, q)
    assert not req.value.post_data_json["plan_specialists"]
    assert not pg.errors


def test_office_workflows_browser(browser, make_server, tmp_path):
    """Use the same public-source fixtures and file checks as the two explicit live runs."""
    import json
    from conftest import FAKE_ENGINE
    from office_workflows_live import exercise
    from test_office_mcp import WORKFLOWS
    from workflow_examples import corpus

    from llmserver.office_pool import PUBLIC
    replies = dict.fromkeys({PUBLIC[n] for n in WORKFLOWS} | {"package_files", "convert_file", "edit_slides"}, {})
    replies.update(draft_email={"subject": "Sample shipment"}, create_slides={"title": "Atlas shipping"},
                   web_research={"query": "Atlas shipping"})
    with corpus() as site:
        server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                             env={**site.env, "FAKE_FUNCTIONS": json.dumps(replies), "FAKE_TRANSLATION": "Bonjour"})
        exercise(browser, server, tmp_path, site)


def test_background_run_reconnects_after_reload(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.evaluate("document.getElementById('backgroundRuns').checked = true")
    with pg.expect_request("**/app/v1/runs"):
        pg.fill("#input", "hello " * 35)
        pg.press("#input", "Enter")
    pg.wait_for_function("!!current.messages.at(-1).backgroundRun && !current._dirty")
    pg.reload()
    ready(pg)
    pg.wait_for_function("!controller && !!current?.messages.at(-1)?.answer && !current._dirty")
    assert pg.evaluate("current.messages.at(-1).answer") == "You said: " + ("hello " * 35).strip()
    assert s.get("/health").json()["served"] == 1
    assert not pg.errors


def test_background_lost_receipt_then_next_message(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.evaluate("""() => {
      document.getElementById("backgroundRuns").checked = true;
      const original = window.fetch;
      window.runKeys = [];
      window.fetch = async (url, init) => {
        if (url !== "/app/v1/runs") return original(url, init);
        runKeys.push(new Headers(init.headers).get("Idempotency-Key"));
        const result = await original(url, init);
        if (runKeys.length === 1) {
          await result.text();
          throw new TypeError("Lost acknowledgement");
        }
        return result;
      };
    }""")
    send(pg, "first")
    keys = pg.evaluate("runKeys")
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
    assert s.get("/health").json()["served"] == 1
    send(pg, "second")
    cid = pg.evaluate("current.id")
    saved = s.get("/app/v1/conversations/" + cid).json()
    assert [m.get("answer") for m in saved["messages"][1::2]] == ["You said: first", "You said: second"]
    assert pg.evaluate("current.revision") == saved["revision"]
    assert not pg.errors


def asked(pg):
    """The messages of the open chat: questions as they are, "-" for a reply."""
    return pg.evaluate("current.messages.map(m => m.role === 'user' ? m.text : m.answer ? '-' : '')")


def test_a_chat_goes_on_on_another_device(browser, make_server):
    """The phone went on with a chat that is still open on the PC."""
    s = make_server("--model", "echo")
    pc, phone = page(browser, s), page(browser, s, width=390)
    ready(pc)
    send(pc, "one")
    chat = "current && current.messages.length"
    phone.reload()
    ready(phone)
    phone.evaluate("openChat(chats[0])")
    phone.wait_for_function(chat)
    send(phone, "two")
    # A message on the older page is added after the phone's.
    send(pc, "three")
    assert asked(pc) == ["one", "-", "two", "-", "three", "-"]
    assert pc.locator(".msg.user").all_inner_texts()[1].startswith("two")
    assert pc.locator("#messages .error").all_inner_texts() == []
    # The phone's page catches up when it is looked at again.
    phone.evaluate("looked = 0; document.dispatchEvent(new Event('visibilitychange'))")
    phone.wait_for_function(chat + " === 6")
    assert phone.locator(".msg.user").count() == 3
    # Asking again for a reply that is no longer the last one: nothing gets lost.
    send(phone, "four")
    pc.locator(".msg.assistant button", has_text="Retry").last.click()
    pc.wait_for_function(chat + " === 8 && !controller")
    assert "changed on another device" in pc.inner_text("#messages .error") and not pc.locator("#messages .error button").count()
    assert asked(pc) == asked(phone)
    # A new name on one page, a new message on the other.
    send(phone, "five")
    pc.once("dialog", lambda d: None)
    pc.evaluate("window.prompt = () => 'Invoices'; renameChat(chats[0])")
    pc.wait_for_function(chat + " === 10")
    pc.wait_for_function("!current._dirty")
    saved = s.get("/app/v1/conversations/" + pc.evaluate("current.id")).json()
    assert saved["title"] == "Invoices" and len(saved["messages"]) == 10
    # Deleted on the phone while the PC goes on with it.
    phone.evaluate("deleteChat(chats[0])")
    phone.wait_for_function("!chats.length")
    send(pc, "six")
    assert asked(pc) == ["one", "-", "two", "-", "three", "-", "four", "-", "five", "-", "six", "-"]
    assert len(s.get("/app/v1/conversations/" + pc.evaluate("current.id")).json()["messages"]) == 12
    assert not pc.errors and not phone.errors


def test_a_message_that_could_not_be_saved(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.route("**/app/v1/conversations/*", lambda r: r.abort() if r.request.method == "PUT" else r.continue_())
    pg.fill("#input", "keep this")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#messages .error button")
    pg.wait_for_function("!current._dirty || current._saving.then(() => 0, () => 1)")
    assert pg.locator("#messages .error").count() == 1
    pg.unroute("**/app/v1/conversations/*")
    pg.evaluate("window.dispatchEvent(new Event('online'))")
    pg.wait_for_function("!current._dirty")
    assert s.get("/app/v1/conversations/" + pg.evaluate("current.id")).json()["messages"][0]["text"] == "keep this"
    pg.click("#messages .error button")
    pg.wait_for_function("current.messages.length === 2 && !controller")
    assert asked(pg) == ["keep this", "-"]
    assert pg.evaluate("takeUnsent()") == []


def test_signed_out_while_typing(browser, make_server):
    """After signing in again, the message is back in the message box."""
    s = make_server("--model", "echo")
    s.post("/api/users", json={"username": "reader", "password": "reader-test-123"})
    pg = page(browser, s, remote=True)

    def sign_in():
        pg.fill("#user", "reader")
        pg.fill("#pw", "reader-test-123")
        pg.click("#go")
        ready(pg)
    sign_in()
    for text in ("first message", "second message"):
        pg.context.clear_cookies()
        pg.fill("#input", text)
        pg.keyboard.press("Enter")
        pg.wait_for_selector("#go")
        sign_in()
        assert pg.input_value("#input") == text
        send(pg, text)
        pg.reload()
        ready(pg)
        assert pg.input_value("#input") == ""
    assert asked(pg) == ["first message", "-", "second message", "-"]


def test_enter_waits_for_attachments(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    held = []
    pg.route("**/app/v1/files/extract", lambda route: held.append(route))
    file = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"The code is 4711."}
    pg.set_input_files("#fileInput", [file, {**file, "name": "b.txt"}])
    pg.fill("#input", "What is the code?")
    pg.wait_for_function("pendingFiles.length === 1")
    pg.keyboard.press("Enter")
    assert pg.input_value("#input") == "What is the code?" and pg.is_disabled("#send")
    held.pop().continue_()
    pg.wait_for_function("pendingFiles.length === 2")
    # The rest belongs to this chat, not to the one opened next.
    pg.click("#newChat")
    held.pop().continue_()
    pg.wait_for_timeout(300)
    assert pg.evaluate("pendingFiles.length") == 0
    pg.unroute("**/app/v1/files/extract")
    pg.set_input_files("#fileInput", file)
    pg.wait_for_function("!document.querySelector('#send').disabled")
    send(pg, "What is the code?")
    assert "4711" in pg.evaluate("current.messages[0].files[0].text")
    assert not pg.errors


def test_paste_and_drop(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("""window.moved = (type, where, parts) => {
      const data = new DataTransfer();
      for (const [kind, value] of Object.entries(parts))
        kind === "file" ? data.items.add(new File([value], value, {type: value.endsWith("png") ? "image/png" : "text/plain"}))
                        : data.setData(kind, value);
      const init = {bubbles: true, cancelable: true};
      const event = type === "paste" ? new ClipboardEvent(type, {...init, clipboardData: data})
                                     : new DragEvent(type, {...init, dataTransfer: data});
      document.querySelector(where).dispatchEvent(event);
      return event.defaultPrevented;
    }; window.added = []; addFiles = async files => added.push(...files.map(f => f.name)); 0""")

    def moved(*args):
        return pg.evaluate("a => [moved(...a), added.splice(0)]", list(args))
    cells = {"text/plain": "Hà Nội\t1000", "text/html": "<table><tr><td>Hà Nội</td></tr></table>"}
    assert moved("paste", "#input", {**cells, "file": "image.png"}) == [False, []]  # Excel: the browser pastes the text
    assert moved("paste", "#input", {"file": "image.png"}) == [True, ["image.png"]]
    assert moved("paste", "#input", {"text/html": "<img src=x>", "file": "image.png"}) == [True, ["image.png"]]
    assert moved("paste", "#input", {**cells, "file": "notes.txt"}) == [True, ["notes.txt"]]
    assert moved("drop", "#input", {"text/plain": "some words"}) == [False, []]
    assert moved("drop", "#input", {"file": "notes.txt"}) == [True, ["notes.txt"]]
    assert moved("drop", "#sidebar", {"file": "notes.txt"}) == [True, []]  # must not open in place of the page
    assert not pg.errors


def test_voice_input_on_android(browser, make_server):
    """Chrome on Android sends every guess as a final result, with confidence 0."""
    ctx = browser.new_context(user_agent="Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/140.0 Mobile Safari/537.36")
    ctx.add_init_script("""window.SpeechRecognition = class {
      start() { window.heard = said => this.onresult({results: said.map(([transcript, confidence]) =>
        Object.assign([{transcript, confidence}], {isFinal: true}))}); }
      abort() {}
    };""")
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.click("#micBtn")
    said = [["doanh thu", 0], ["doanh thu tháng", 0], ["doanh thu tháng ba", 0.9]]
    for n, text in enumerate(["doanh thu", "doanh thu tháng", "doanh thu tháng ba"], 1):
        pg.evaluate("heard", said[:n])
        assert pg.input_value("#input") == text
    pg.evaluate("heard", [*said, [" so với", 0], [" so với tháng hai", 0]])
    assert pg.input_value("#input") == "doanh thu tháng ba so với tháng hai"
    ctx.close()
