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

from conftest import FAKE_ENGINE, FAKES, REMOTE, set_password
from llmserver import second_step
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
        # wait_for_function() runs text as a script, which the page's policy forbids. test_page_works_with_its_own_policy
        # opens the page without this exception.
        b.new_context = functools.partial(b.new_context, service_workers="block", bypass_csp=True)
        yield b
        b.close()


def page(browser, s, width=1100, remote=False, ctx=None):
    ctx = ctx or browser.new_context(viewport={"width": width, "height": 800},
                                     extra_http_headers=REMOTE if remote else None)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("dialog", lambda d: (pg.errors.append("the browser's own dialog: " + d.message), d.accept()))
    pg.goto(s.url + "/")
    return pg


def setting(pg, name):
    """Shows a page of Settings, or presses the row with that id."""
    if not pg.is_visible("#settings"):
        pg.click("#toggleSettings")
    if pg.is_visible("#settingsBack"):          # a phone shows the list or a page, not both
        pg.click("#settingsBack")
    pg.click("#settings " + (name if name.startswith("#") else f'[data-pane="{name}"]'))


def close_settings(pg):
    pg.locator("#settings .close:visible").first.click()
    pg.wait_for_selector("#settings", state="hidden")


def choose(pg, button, item):
    """Opens a menu and picks from it."""
    button.click()
    pg.click(f".menu button:has-text('{item}')")


def answer_menu(pg, item):
    choose(pg, pg.locator(".assistant .act[aria-label=More]").last, item)


def chat_menu(pg, item):
    choose(pg, pg.locator(".chat-item .chat-more").first, item)


def answer_question(pg, button):
    """Presses a button of the question that is showing."""
    pg.click(f"dialog.alert button:text-is('{button}')")
    pg.wait_for_selector("dialog.alert", state="detached")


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
    answer_menu(pg, "Open in Canvas")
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
    pg.click("#canvasSave")
    pg.wait_for_function("document.querySelector('#canvasStatus').textContent === 'Saved'")
    pg.click("#canvasClose")
    setting(pg, "general")
    pg.fill("#canvasKey", "j")
    pg.press("#canvasKey", "Tab")
    pg.reload()
    ready(pg)
    pg.wait_for_selector(".assistant .act[aria-label=More]")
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
    answer_question(pg, "Keep editing")
    assert pg.is_visible("#canvas")
    pg.keyboard.press("Escape")
    answer_question(pg, "Discard")
    pg.wait_for_selector("#canvas", state="hidden")
    send(pg, "second response")
    choose(pg, pg.locator(".assistant .act[aria-label=More]").first, "Branch into a new chat")
    pg.wait_for_function("current.title.startsWith('Branch')")
    assert pg.evaluate("current.messages.length") == 2
    assert pg.evaluate("async id => (await Chats.get(id)).messages.length", original) == 4
    pg.evaluate("""() => {
      const a = document.createElement('a');
      a.href = '/api/kb/file/doc';
      passageLink(a, {url:'/api/kb/file/doc', passage:'Cost <img> 24', query:'COST', scan:true});
      a.click();
    }""")
    assert pg.inner_text("dialog[open] mark") == "Cost" and "Read from a scanned page" in pg.inner_text("dialog[open]")
    assert not pg.locator("dialog[open] img").count()
    assert not pg.errors


def test_canvas_failed_save_can_be_discarded_or_retried(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Original")
    pg.wait_for_function("!current._dirty")
    answer_menu(pg, "Open in Canvas")
    pg.fill("#canvasText", "First version")
    pg.click("#canvasSave")
    pg.wait_for_selector("#canvasStatus:text-is('Saved')")
    pg.fill("#canvasText", "Rejected version")
    path = "**/app/v1/conversations/*"
    pg.route(path, lambda r: r.fulfill(status=503, json={"detail": "Storage unavailable"}))
    with pg.expect_response(path):
        pg.click("#canvasSave")
    pg.wait_for_selector("#canvasSave:enabled")
    assert "Storage unavailable" in pg.inner_text("#canvasStatus")
    assert pg.input_value("#canvasText") == "Rejected version" and pg.is_enabled("#canvasSave")
    pg.keyboard.press("Escape")
    answer_question(pg, "Discard")
    answer_menu(pg, "Open in Canvas")
    assert pg.input_value("#canvasText") == "First version"
    pg.fill("#canvasText", "Next version")
    pg.click("#canvasSave")
    pg.wait_for_selector("#canvasStatus:has-text('Storage unavailable')")
    pg.unroute(path)
    pg.click("#canvasSave")
    pg.wait_for_selector("#canvasStatus:text-is('Saved')")
    pg.reload()
    ready(pg)
    answer_menu(pg, "Open in Canvas")
    assert pg.input_value("#canvasText") == "Next version" and not pg.errors


def test_canvas_edits_while_saving(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Text")
    pg.wait_for_function("!current._dirty")
    answer_menu(pg, "Open in Canvas")
    held = []
    pg.route("**/app/v1/conversations/*", lambda r: held.append(r))
    pg.fill("#canvasText", "First version")
    with pg.expect_request("**/app/v1/conversations/*"):
        pg.click("#canvasSave")
    assert pg.is_disabled("#canvasSave") and "Saving" in pg.inner_text("#canvasStatus")
    pg.fill("#canvasText", "Later changes")
    held[0].continue_()
    pg.wait_for_selector("#canvasSave:enabled")
    assert pg.inner_text("#canvasStatus") == "Unsaved changes"
    pg.fill("#canvasText", "First version")
    pg.click("#canvasClose")
    pg.wait_for_selector("#canvas", state="hidden")
    assert pg.is_hidden("dialog.alert") and not pg.errors


def test_canvas_landscape_space(browser, make_server):
    ctx = browser.new_context(viewport={"width": 640, "height": 320}, is_mobile=True, has_touch=True)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    send(pg, "Check my table")
    answer_menu(pg, "Open in Canvas")
    pg.select_option("#canvasMode", "csv")
    pg.fill("#canvasText", "Team,Score\nWest,10\nEast,25")
    pg.wait_for_selector("#canvasPreview meter")
    for width, height in [(640, 320), (320, 480)]:
        pg.set_viewport_size({"width": width, "height": height})
        assert pg.eval_on_selector_all(".canvasPanes > *", "els => els.every(el => el.clientHeight >= 125)")
        assert pg.eval_on_selector("#canvas .body", "el => el.scrollWidth <= el.clientWidth")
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
    details = a.locator(".replyDetails")
    assert details.locator(":scope > summary").inner_text() == "Reply details"
    assert details.locator("dl").is_hidden() and pg.is_hidden("#meter")
    details.locator(":scope > summary").click()
    assert "Output" in details.inner_text() and "First output" in details.inner_text()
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


def test_reply_html_only_formats_text(browser, make_server):
    """A reply can repeat HTML from a web page or a document. It must not replace or cover parts of the page."""
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    html = pg.evaluate("""() => {
      const own = $("input"), el = document.createElement("div");
      document.querySelector("#messages").append(el);
      renderMarkdown(el, `<div id="input" name="x" class="scrim open" style="position:fixed" data-view="a" role="dialog">one</div>
<form><input id="input" value="2"><button>two</button></form><style>*{}</style><dialog open>three</dialog>
<code class="language-js menu">four</code>

- [x] done

a<sub>1</sub> <kbd>K</kbd> [link](https://example.com "title")

| a |
|--:|
| 1 |

~~~python
print(1)
~~~`, true);
      if ($("input") !== own) throw Error("the reply stands in for the message box");
      return el.innerHTML;
    }""")
    for gone in ("id=", "name=", "style", "scrim", "menu", "data-view", "role=", "<form", "<button", "<dialog", 'value="2"'):
        assert gone not in html, gone
    for kept in ("one", "two", "three", "four", '<input checked="" disabled="" type="checkbox">', "<sub>1</sub>", "<kbd>K</kbd>",
                 'href="https://example.com" title="title"', '<td align="right">1</td>', 'class="language-python"'):
        assert kept in html, kept
    assert pg.errors == []


def test_page_works_with_its_own_policy(browser, make_server):
    """The policy lets only the server's own files run as scripts, and the page needs nothing else."""
    s = make_server("--model", "echo")
    ctx = browser.new_context(viewport={"width": 1100, "height": 800}, bypass_csp=False)
    ctx.add_init_script("window.refused = []; addEventListener('securitypolicyviolation', e => refused.push(e.violatedDirective));")
    pg = page(browser, s, ctx=ctx)
    pg.wait_for_selector('#serverStatus[data-status="ok"]', timeout=20000)
    pg.fill("#input", "Here is code\n```python\nprint('hi')\n```")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".msg.assistant pre code.hljs", timeout=30000)
    for name in ("general", "answers", "performance", "about"):
        setting(pg, name)
        if name == "general":
            pg.click("#voiceOptions summary")
    assert pg.evaluate("refused") == [] and pg.errors == []
    ran, refused = pg.evaluate("""() => new Promise(done => {
      const script = document.createElement("script");
      script.textContent = "window.ran = true";
      document.body.append(script);
      setTimeout(() => done([!!window.ran, refused.length]), 300);
    })""")
    assert not ran and refused == 1
    ctx.close()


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
    pg.click("#docs")
    sync_api.expect(pg.locator("#docsPop")).to_contain_text("Ask an admin for access")
    assert not pg.is_visible("#docsPop .switch") and pg.locator("#docsPop button").all_inner_texts() == ["Done"]
    pg.keyboard.press("Escape")
    setting(pg, "account")
    pg.wait_for_selector("#account:has-text('Signed in as maria')")  # filled in after Settings opens
    assert pg.is_hidden("#accountAdvanced")
    pg.click("#settingsBack")
    assert pg.is_visible("#usageBtn") and pg.locator("#settings [data-admin]:visible").count() == 0
    assert pg.locator(".settingsNav h3:visible").all_inner_texts() == ["Chat", "Activity and support"]
    assert pg.is_hidden("#perf")
    setting(pg, "general")
    assert pg.is_hidden("#attachmentSettings")
    close_settings(pg)
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "first")
    assert request.value.post_data_json["web_search"] is False
    assert request.value.post_data_json["chat_template_kwargs"] == {"enable_thinking": False}
    send(pg, "second")
    assert "limit of 1 messages" in pg.locator("#messages .error").last.inner_text()
    assert pg.errors == []


def test_settings_groups_follow_access(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    setting(pg, "performance")
    pg.wait_for_selector("#perfParallel")
    groups = pg.locator(".settingsNav h3:visible")
    assert groups.all_inner_texts() == ["Chat", "Tools and data", "Server", "Activity and support"]
    assert pg.locator(".settingsNav .row:visible").all_inner_texts()[1:] == [
        "General", "Answers", "Instructions and style", "Knowledge base", "Tools and web search", "SQL Server",
        "Models", "Performance", "Users", "Apps and devices", "Usage", "Self-check", "About"]
    assert pg.locator(".settingsNav .body").evaluate("e => e.scrollHeight <= e.clientHeight")
    close_settings(pg)

    # A remembered admin page must close if the account can no longer access it.
    account = s.get("/api/me").json()
    account["user"].update(role="member", manages={"documents": ["Company"]})
    pg.route("**/api/me", lambda r: r.fulfill(json=account))
    pg.click("#toggleSettings")
    pg.wait_for_selector("#theme")
    assert groups.all_inner_texts() == ["Chat", "Tools and data", "Activity and support"]
    assert pg.is_visible("#kbBtn") and pg.is_hidden("#usersBtn")
    assert pg.get_attribute('[data-pane="general"]', "aria-current") == "page"
    close_settings(pg)
    account["user"]["manages"] = {"members": ["staff"]}
    pg.click("#toggleSettings")
    pg.wait_for_selector("#usersBtn")
    assert groups.all_inner_texts() == ["Chat", "Server", "Activity and support"]
    assert pg.is_hidden("#kbBtn") and not pg.errors


def test_roles_in_settings(browser, make_server):
    """An admin makes a role, gives it to a member, and deletes it. The member's page follows."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1"}).raise_for_status()
    maria = lambda: next(u for u in s.get("/api/users").json()["users"] if u["username"] == "maria")
    pg = page(browser, s)
    ready(pg)
    setting(pg, "#usersBtn")
    pg.click("#rolesOpen")
    pg.click("#roleAdd")
    pg.fill("#roleForm [name=name]", "Sales")
    pg.fill("#roleForm [name=messages_per_day]", "20")
    pg.uncheck("#roleForm [name=uploads]")
    pg.click("#roleForm summary")
    pg.uncheck("#roleForm input[value=calculator]")
    pg.click("#roleForm [type=submit]")
    pg.wait_for_selector("#rolesList .mrow:has-text('0 members · 20 messages a day')")
    pg.click("#roleAdd")
    pg.fill("#roleForm [name=name]", "sales")
    pg.click("#roleForm [type=submit]")
    pg.wait_for_selector("dialog.alert:has-text('already a role with that name')")
    answer_question(pg, "OK")
    pg.click("#rolesPanel .back")                           # to the list of roles
    pg.click("#rolesPanel .back")                           # and from there to Users
    pg.click("#usersList .mrow:has-text('maria')")
    assert pg.is_visible("#userForm [name=web]")
    pg.select_option("#userForm [name=role]", label="Sales")
    assert pg.is_hidden("#userForm [name=web]") and "The role Sales" in pg.inner_text("#userForm .note")
    pg.click("#userForm [type=submit]")
    pg.wait_for_selector("#usersList .mrow:has-text('maria') .badge:text-is('Sales')")
    limits = maria()["limits"]
    assert limits["messages_per_day"] == 20 and not limits["uploads"] and limits["web"] and "calculator" not in limits["tools"]

    member = page(browser, s, remote=True)
    member.fill("#user", "maria")
    member.fill("#pw", "maria-pass-1")
    member.click("#go")
    member.wait_for_url(s.url + "/")
    ready(member)
    assert member.is_hidden("#attachBtn")
    setting(member, "account")
    member.wait_for_selector("#settings .me .role:text-is('Sales')")

    pg.click("#rolesOpen")
    pg.click("#rolesList .mrow")
    pg.click("#roleForm button:has-text('Delete role')")
    pg.wait_for_selector("dialog.alert:has-text('Its 1 member can still do what they can do now')")
    answer_question(pg, "Delete")
    pg.wait_for_selector("#rolesList .mrow", state="detached")
    assert maria()["role_id"] is None and maria()["limits"] == limits
    assert not pg.errors and not member.errors


def test_managers_in_settings(browser, make_server):
    """An admin starts from a ready-made role and lets another role manage it, with a collection. That member's page has
    these two rows of the admin's, and in them only what the role manages."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    for name in ("Company", "Private"):
        s.post("/api/kb/collections", json={"name": name, "shared": True}).raise_for_status()
    pg = page(browser, s)
    ready(pg)
    setting(pg, "#usersBtn")
    pg.click("#rolesOpen")
    pg.wait_for_selector("#roleStarters button")             # shown once the server has sent the roles
    assert pg.locator("#roleStarters button").all_inner_texts() == ["Staff", "Guest"]
    pg.click("#roleStarters button:has-text('Guest')")
    assert pg.input_value("#roleForm [name=name]") == "Guest" and not pg.is_checked("#roleForm [name=web]")
    pg.click("#roleForm [type=submit]")
    pg.wait_for_selector("#rolesList .mrow:has-text('Guest')")
    assert pg.locator("#roleStarters button").all_inner_texts() == ["Staff"]
    pg.click("#roleAdd")
    pg.fill("#roleForm [name=name]", "Leads")
    pg.click("#roleForm summary:has-text('Collections this role manages')")
    pg.check("#roleForm [data-manages=documents] label:has-text('Company') input")
    pg.click("#roleForm summary:has-text('Members this role manages')")
    pg.check("#roleForm [data-manages=members] label:has-text('Guest') input")
    pg.click("#roleForm [type=submit]")
    pg.wait_for_selector("#rolesList .mrow:has-text('manages documents · manages members')")
    pg.click("#roleAdd")
    assert pg.locator("#roleForm [data-manages=members] label").count() == 1         # Leads itself isn't offered
    roles = {r["name"]: r["id"] for r in s.get("/api/roles").json()["roles"]}
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1", "role_id": roles["Leads"]}).raise_for_status()

    lead = page(browser, s, remote=True)
    lead.fill("#user", "maria")
    lead.fill("#pw", "maria-pass-1")
    lead.click("#go")
    lead.wait_for_url(s.url + "/")
    ready(lead)
    setting(lead, "#usersBtn")
    lead.wait_for_selector("#userAdd")                                               # shown with the list
    assert "a role that you manage" in lead.inner_text("#usersNote")
    assert lead.is_hidden("#rolesOpen") and lead.is_hidden("#logOpen") and lead.locator("#usersList .mrow").count() == 0
    lead.click("#userAdd")
    assert lead.locator("#userForm option").all_inner_texts() == ["Guest"] and lead.locator("#userForm [name=web]").count() == 0
    lead.fill("#userForm [name=username]", "kim")
    lead.fill("#userForm [name=password]", "kim-password-1")
    lead.click("#userForm [type=submit]")
    lead.click("#usersList .mrow:has-text('kim')")
    assert lead.locator("#userForm button").all_inner_texts() == ["Save"]            # no Delete
    lead.check("#userForm [name=disabled]")
    lead.click("#userForm [type=submit]")
    lead.wait_for_selector("#usersList .mrow:has-text('kim') .badge:text-is('disabled')")
    lead.click("#usersPanel .back")
    lead.wait_for_selector("#usersPanel", state="hidden")
    lead.click("#kbBtn")
    lead.wait_for_selector("#kbDrop")
    assert lead.is_hidden("#kbNewColl") and lead.is_hidden("#kbSettings") and lead.is_hidden("#modelsBtn2")
    lead.set_input_files("#kbFiles", {"name": "rules.txt", "mimeType": "text/plain", "buffer": b"Rule one."})
    lead.click("#kbDocs .mrow:has-text('rules.txt') .more-btn")
    lead.click("text=Delete…")
    answer_question(lead, "Delete")
    lead.wait_for_selector("#kbDocs .mrow", state="detached")
    lead.select_option("#kbColl", "Private")
    lead.wait_for_selector("#kbDrop", state="hidden")
    assert not pg.errors and not lead.errors


def test_connecting_a_sql_server(browser, make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"PYTHONPATH": str(FAKES / "driver")})
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1"}).raise_for_status()
    pg = page(browser, s, width=390)
    ready(pg)

    def member(shown):
        setting(pg, "#usersBtn")
        pg.click("#usersList .mrow:has-text('maria')")
        switch = pg.locator("#usersPanel .sql")
        assert switch.is_visible() == shown
        return switch.locator("input")

    def back():
        pg.click("#usersPanel .back")
        pg.wait_for_selector("#usersPanel", state="hidden")
    member(False)
    pg.click("#usersPanel .back")
    assert pg.is_visible("#usersList")
    back()
    setting(pg, "database")
    pg.wait_for_selector("#dbRemove", state="hidden")
    pg.fill("#dbServer", "shop.local")
    pg.fill("#dbName", "Shop")
    pg.fill("#dbUser", "reader")
    pg.fill("#dbPassword", "not the password")
    pg.click("#dbConnect")
    pg.wait_for_selector("#dbState:has-text('refused the sign-in')")
    assert pg.is_hidden("#dbPick")
    pg.fill("#dbPassword", "Reader-for-tests-1")
    pg.click("#dbConnect")
    pg.wait_for_selector("#dbPick")
    assert pg.locator("#dbTables label").all_inner_texts() == ["dbo.Customers", "dbo.Orders"] and "as reader" in pg.inner_text("#dbState")
    pg.check("#dbTables input[value='dbo.Orders']")
    pg.click("#dbSave")
    pg.wait_for_selector("#dbState:has-text('In use: dbo.Orders.')")
    assert pg.input_value("#dbPassword") == "" and "Saved" in pg.get_attribute("#dbPassword", "placeholder")
    pg.click("#dbConnect")                       # with the saved password
    pg.wait_for_selector("#dbPick")
    assert pg.is_checked("#dbTables input[value='dbo.Orders']") and not pg.is_checked("#dbTables input[value='dbo.Customers']")
    switch = member(True)
    assert not switch.is_checked()
    switch.check()
    with pg.expect_response(lambda r: "/users/" in r.url and r.request.method == "PATCH") as saved:
        pg.locator("#usersPanel button:visible:text-is('Save')").first.click()
    assert saved.value.ok and saved.value.request.post_data_json["limits"]["database"] is True
    pg.wait_for_selector("#usersList")
    back()
    setting(pg, "database")
    pg.click("#dbRemove")
    answer_question(pg, "Remove")
    pg.wait_for_selector("#dbRemove", state="hidden")
    assert not s.get("/api/database").json()["set_up"] and pg.input_value("#dbServer") == ""
    assert not pg.errors


def database_page(browser, make_server, width=1100):
    pg = page(browser, make_server("--model", "echo"), width=width)
    ready(pg)
    saved = {"server": "shop.local", "database": "Shop", "username": "reader", "password_set": True,
             "set_up": True, "encrypt": True, "tables": ["dbo.Orders"]}
    pg.route("**/api/database", lambda route: route.fulfill(json=saved))
    setting(pg, "database")
    pg.wait_for_selector("#dbState:has-text('In use')")
    return pg


def test_database_edits_clear_old_tables_and_ignore_a_late_check(browser, make_server):
    pg = database_page(browser, make_server)
    pg.evaluate("""() => {
      const check = {version:'SQL Server', login:'reader', tables:[{id:'dbo.Orders'}]};
      const original = api;
      api = (path, ...args) => {
        if (path !== '/api/database/check') return original(path, ...args);
        if (window.finishCheck) return Promise.resolve(check);
        return new Promise(resolve => { window.finishCheck = () => resolve(check); });
      };
    }""")
    pg.click("#dbConnect")
    pg.fill("#dbName", "Archive")
    pg.evaluate("finishCheck()")
    assert pg.is_hidden("#dbPick") and pg.is_enabled("#dbConnect")
    assert "Connected" not in pg.inner_text("#dbState")
    assert "Saved" in pg.get_attribute("#dbPassword", "placeholder")
    pg.click("#dbConnect")
    pg.wait_for_selector("#dbPick")
    assert not pg.is_checked("#dbTables input") and pg.is_disabled("#dbSave")
    pg.check("#dbTables input")
    pg.fill("#dbServer", "other.local")
    assert pg.is_hidden("#dbPick") and not pg.locator("#dbTables input").count()
    assert "Saved" not in pg.get_attribute("#dbPassword", "placeholder")
    assert pg.locator("#dbPassword").evaluate("x => x.required")
    pg.fill("#dbServer", "shop.local")
    pg.click("#dbConnect")
    pg.wait_for_selector("#dbPick")
    pg.uncheck("#dbEncrypt")
    assert pg.is_hidden("#dbPick")
    assert not pg.errors


def test_database_retry_without_stale_settings(browser, make_server):
    pg = database_page(browser, make_server, width=375)
    pg.fill("#dbPassword", "unsaved-test-value")
    close_settings(pg)
    pg.route("**/api/database", lambda r: r.fulfill(status=503, json={"detail": "Offline"}), times=1)
    setting(pg, "database")
    pg.wait_for_selector("#dbState:has-text('Offline')")
    assert not pg.input_value("#dbPassword") and not pg.input_value("#dbServer")
    assert pg.is_hidden("#dbRemove") and pg.is_hidden("#dbForm")
    pg.click('[data-view="database"] button:text-is("Retry")')
    pg.wait_for_selector("#dbState:has-text('In use')")
    assert pg.input_value("#dbName") == "Shop" and pg.is_visible("#dbRemove")
    assert not pg.errors


def test_database_table_filter_selection_and_save(browser, make_server):
    from llmserver.sql_server import MAX_TABLES
    pg = database_page(browser, make_server, width=320)
    names = ["dbo.Orders"] + [f"dbo.Items{i}" for i in range(MAX_TABLES)]
    pg.route("**/api/database/check", lambda r: r.fulfill(json={
        "version": "SQL Server", "login": "reader", "tables": [{"id": name} for name in names]}))
    pg.click("#dbConnect")
    pg.wait_for_selector("#dbPick")
    assert pg.is_visible("#dbFilter")
    pg.fill("#dbFilter", "ITEMS12")
    assert pg.locator("#dbTables label:visible").all_inner_texts() == ["dbo.Items12"]
    pg.check("#dbTables input[value='dbo.Items12']")
    pg.fill("#dbFilter", "nothing")
    assert "No matching" in pg.inner_text("#dbPick") and "2 selected" in pg.inner_text("#dbPick")
    pg.fill("#dbFilter", "")
    assert pg.is_checked("#dbTables input[value='dbo.Orders']")
    pg.locator("#dbTables input").evaluate_all("rows => rows.slice(0, -1).forEach(x => { if (!x.checked) x.click(); })")
    assert pg.locator("#dbTables input").last.is_disabled()
    assert pg.locator("#dbPick").evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.locator("#dbTables input").first.uncheck()
    assert pg.locator("#dbTables input").last.is_enabled()
    held = []
    pg.route("**/api/database", lambda route: held.append(route), times=1)
    with pg.expect_request("**/api/database"):
        pg.click("#dbSave")
    assert pg.is_disabled("#dbSave") and pg.is_disabled("#dbRemove") and pg.is_disabled("#dbConnect")
    assert held[0].request.post_data_json["tables"] == names[1:-1]
    held[0].fulfill(status=503, json={"detail": "Could not save"})
    pg.wait_for_selector("dialog.alert:has-text('Could not save')")
    answer_question(pg, "OK")
    assert pg.is_enabled("#dbSave") and pg.locator("#dbTables input:checked").count() == MAX_TABLES - 1
    assert not pg.errors


def test_database_reopen_during_a_save(browser, make_server):
    pg = database_page(browser, make_server)
    pg.route("**/api/database/check", lambda r: r.fulfill(json={
        "version": "SQL Server", "login": "reader", "tables": [{"id": "dbo.Stock"}]}))
    pg.fill("#dbName", "Warehouse")
    pg.click("#dbConnect")
    pg.check("#dbTables input")
    held = []
    pg.route("**/api/database", lambda route: held.append(route), times=1)
    with pg.expect_request("**/api/database"):
        pg.click("#dbSave")
    saved = {**held[0].request.post_data_json, "set_up": True, "password_set": True}
    del saved["password"]
    close_settings(pg)
    pg.route("**/api/database", lambda r: r.fulfill(json=saved), times=1)
    setting(pg, "database")
    assert pg.is_hidden("#dbForm") and pg.is_hidden("#dbRemove")
    held[0].fulfill(json=saved)
    pg.wait_for_selector("#dbState:has-text('In use: dbo.Stock.')")
    assert pg.input_value("#dbName") == "Warehouse"
    assert pg.is_enabled("#dbConnect") and pg.is_enabled("#dbRemove")
    assert not pg.errors


def test_sql_mode(browser, make_server):
    """The SQL button: only the tables are asked, and the reply shows the statement that ran."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"PYTHONPATH": str(FAKES / "driver")})
    pg = page(browser, s, width=390)
    ready(pg)
    assert pg.is_hidden("#sqlMode") and pg.is_visible("#docs")                 # nothing is connected yet
    given = dict(server="shop.local", database="Shop", username="reader", password="Reader-for-tests-1", tables=["dbo.Orders", "dbo.Customers"])
    s.client.put("/api/database", json=given).raise_for_status()
    pg.reload()
    ready(pg)
    pg.click("#sqlMode")
    assert pg.get_attribute("#sqlMode", "aria-pressed") == "true" and pg.is_hidden("#docs")
    assert pg.inner_text(".welcome h2") == "Ask your database" and pg.get_attribute("#input", "placeholder") == "Ask about your data…"
    assert pg.locator("#sqlStarters b").all_inner_texts() == ["Customers", "Orders"] and pg.locator(".starters:visible").count() == 1
    for width in (320, 390):                                                   # the buttons share one line, also with Docs
        pg.set_viewport_size({"width": width, "height": 800})
        for _ in range(2):
            pg.click("#sqlMode")
            row = [box for box in map(lambda e: e.bounding_box(), pg.locator("#form .tools > *").all()) if box]
            middle = [box["y"] + box["height"] / 2 for box in row]
            assert max(middle) - min(middle) < 2 and all(box["x"] >= 0 and box["x"] + box["width"] <= width for box in row), row
            assert all(a["x"] + a["width"] <= b["x"] + 1 for a, b in zip(sorted(row, key=lambda x: x["x"]), sorted(row, key=lambda x: x["x"])[1:])), row
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.click("#sqlStarters button:has-text('Orders')")
    assert pg.input_value("#input") == "Show 10 rows of Orders"
    with pg.expect_request("**/chat/completions") as asked:
        send(pg, 'Total of the orders? tool:query_database {"operation": "total", "table": "Orders", "column": "Total"}')
    body = asked.value.post_data_json
    assert body["database_only"] is True and not (body["web_search"] or body["knowledge_base"] or body["office_tools"])
    assert "1,250.5" in pg.locator(".assistant .bubble > .md").last.inner_text()
    assert pg.locator(".ranSql").count() == 1 and not pg.is_visible(".ranSql pre")
    pg.click(".ranSql summary")
    assert "FROM [dbo].[Orders]" in pg.inner_text(".ranSql pre")
    box, answer = pg.locator(".ranSql pre").bounding_box(), pg.locator(".assistant .bubble").last.bounding_box()
    assert box["x"] >= answer["x"] and box["x"] + box["width"] <= answer["x"] + answer["width"] + 1      # long lines scroll inside
    pg.reload()                                                                # the mode stays on, and the statement with the chat
    ready(pg)
    pg.wait_for_selector(".ranSql summary")
    assert "1,250.5" in pg.locator(".assistant .bubble > .md").last.inner_text()
    pg.wait_for_selector("#sqlMode[aria-pressed=true]")
    pg.clock.install()
    pg.route("**/api/tools", lambda route: route.fulfill(status=502), times=1)  # an update: the server is away for a moment
    pg.evaluate("loadTools()")
    pg.clock.run_for(1000)
    assert pg.get_attribute("#sqlMode", "aria-pressed") == "true"
    with pg.expect_response(lambda r: r.url.endswith("/api/tools") and r.ok):
        pg.clock.run_for(15000)                                                # and the page asks again by itself
    pg.click("#sqlMode")
    with pg.expect_request("**/chat/completions") as asked:
        send(pg, "Hello")
    body = asked.value.post_data_json
    assert "database_only" not in body and body["web_search"] and body["office_tools"]
    assert pg.is_visible("#docs") and pg.is_hidden(".msg:last-child .ranSql") and not pg.errors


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
        setting(pg, "account")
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
    pg.wait_for_selector("#stepBody .codes", state="visible", timeout=5000)
    recovery = pg.inner_text("#stepBody .codes").split()
    assert len(recovery) == 8
    pg.keyboard.press("Escape")
    answer_question(pg, "Go back")
    assert pg.is_visible("#stepBody .codes")
    pg.click("#stepBody button:has-text('I saved them')")
    pg.wait_for_selector("#stepBody .codes", state="detached")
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

    ready(pg)
    setting(pg, "#usersBtn")
    pg.wait_for_selector("#usersList .badge:has-text('second step')")
    pg.click("#logOpen")
    pg.wait_for_selector("#adminLog .logline:has-text('Turned on the second sign-in step')")
    pg.click("#usersClose")
    setting(pg, "account")
    assert pg.inner_text("#account .value") == "On"
    account("Second sign-in step")
    pg.fill("#stepBody [name=current]", "admin-pass-1")
    pg.click("#stepBody button:has-text('Turn off')")
    pg.wait_for_selector("#stepPanel", state="hidden")
    assert s.get("/api/me").json()["user"]["second_step"] is False and pg.errors == []


def test_authenticator_setup_on_phone(browser, make_server):
    """A failed setup can be retried. The one-time codes fit and require a deliberate dismissal."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    ctx = browser.new_context(viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True)
    pg = page(browser, s, ctx=ctx)
    ready(pg)
    pending = []
    pg.route("**/api/me/second-step/new", lambda r: pending.append(r), times=1)
    codes = [f"abcde-fghi{i}" for i in range(8)]
    pg.route("**/api/me/second-step", lambda r: pending.append(r), times=1)
    setting(pg, "account")
    open_setup = pg.locator("#account button:has-text('Second sign-in step')")
    with pg.expect_request("**/api/me/second-step/new"):
        open_setup.click()
    pg.wait_for_selector("#stepBody [role=status]:has-text('Loading')")
    pg.click("#stepPanel .back")
    pg.route("**/api/me/second-step/new", lambda r: r.fulfill(status=503, json={"detail": "Try later"}), times=1)
    open_setup.click()
    pg.wait_for_selector("#stepBody [role=status]:has-text('Try later')")
    pg.click("#stepBody button:has-text('Retry')")
    pg.wait_for_selector("#stepBody .qr svg")
    assert pg.evaluate("!document.activeElement.matches('input')")   # the keyboard mustn't cover the QR code
    pg.fill("#stepBody [name=code]", "123456")
    with pg.expect_request_finished(lambda req: req.url.endswith("/api/me/second-step/new")):
        pending.pop().fulfill(json={"secret": "OLD", "link": "old"})
    with pg.expect_request("**/api/me/second-step"):
        pg.click("#stepBody [type=submit]")
    for _ in range(100):        # the request is seen a moment before the route above has it
        if pending:
            break
        pg.wait_for_timeout(50)
    assert pending[0].request.post_data_json["code"] == "123456"     # the late response didn't replace the form
    pg.click("#stepClose")
    pg.wait_for_selector("dialog.alert:has-text('Leave setup?')")
    pending.pop().fulfill(json={"recovery": codes})
    pg.wait_for_selector("#stepBody .codes")
    answer_question(pg, "Close")                 # the answer was about leaving setup, before the codes arrived
    assert pg.is_visible("#stepBody .codes")
    assert pg.inner_text("#stepBody .codes").split() == codes
    assert pg.locator("#stepBody").evaluate("b => b.scrollTop === 0 && b.scrollWidth <= b.clientWidth")
    assert pg.locator("#stepBody .codes").evaluate("c => c.scrollWidth <= c.clientWidth")
    pg.evaluate("document.documentElement.style.fontSize = '22px'")
    assert pg.locator("#stepBody .codes").evaluate("c => c.scrollWidth <= c.clientWidth")
    pg.evaluate("document.documentElement.style.fontSize = ''")
    pg.evaluate("navigator.clipboard.writeText = async text => { window.copied = text; }")
    pg.click("#stepBody button:text-is('Copy')")
    assert pg.evaluate("window.copied") == "\n".join(codes)
    pg.click("#stepClose")
    answer_question(pg, "Go back")
    assert pg.is_visible("#stepBody .codes")
    pg.click("#stepPanel .back")
    answer_question(pg, "Close")
    pg.wait_for_selector("#account")
    pg.wait_for_selector("#stepBody .codes", state="detached")
    assert not pg.errors
    ctx.close()


def test_home_network_switch(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    setting(pg, "#connectBtn")
    toggle = pg.locator("#lanAccess")
    toggle.click()
    sync_api.expect(pg.locator("#lanError")).to_contain_text("password")
    sync_api.expect(toggle).not_to_be_checked()
    set_password(s, "admin-password")
    for enabled in (True, False):
        toggle.click()
        sync_api.expect(toggle).to_be_enabled()
        assert toggle.is_checked() is enabled
        assert s.get("/api/connect").json()["lan_enabled"] is enabled
    assert not pg.errors


def test_tailscale_switch_and_phone_qr(browser, make_server, tmp_path):
    s = make_server("--model", "echo", env={"LLM_TAILSCALE": str(FAKES / "fake_tailscale.py"),
                                            "FAKE_TS_FILE": str(tmp_path / "serve.json")})
    pg = page(browser, s)
    ready(pg)
    requests = []
    pg.on("request", lambda r: requests.append(r.url))
    setting(pg, "general")
    pg.wait_for_selector('#settings [data-pane="performance"]')
    assert not pg.locator('[data-pane="phone"]').count()
    setting(pg, "#connectBtn")
    toggle = pg.locator("#tailscaleAccess")
    pg.wait_for_selector("#sharingPassword")
    assert requests.count(s.url + "/api/connect") == 1 and s.url + "/api/remote" not in requests
    toggle.click()
    sync_api.expect(pg.locator("#lanError")).to_contain_text("password")
    sync_api.expect(toggle).not_to_be_checked()
    set_password(s, "test-admin-password")
    toggle.click()
    sync_api.expect(pg.locator("#cAddr")).to_contain_text("https://gaming-pc.tail1234.ts.net")
    assert toggle.is_checked() and not pg.is_checked("#lanAccess")
    pg.wait_for_selector("#phone .qr svg")
    assert pg.get_attribute("#phoneLink", "href") == "https://gaming-pc.tail1234.ts.net"
    assert pg.is_hidden("#sharingPassword")
    pg.click("#connect .back")
    setting(pg, "#connectBtn")
    pg.wait_for_selector("#phone .qr svg")
    assert toggle.is_checked()
    toggle.click()
    sync_api.expect(toggle).to_be_enabled()
    assert pg.is_hidden("#phone") and not pg.get_attribute("#phoneLink", "href")
    assert not toggle.is_checked() and "gaming-pc" not in pg.inner_text("#cAddr")
    assert not pg.errors


def test_sharing_status_refresh_and_remote_admin(browser, make_server):
    s = make_server("--model", "echo")
    set_password(s, "test-admin-password")
    pg = page(browser, s)
    ready(pg)
    info = s.get("/api/connect").json()
    info["tailscale"].update(installed=False, problem="Install Tailscale and refresh.")
    pg.route("**/api/connect", lambda r: r.fulfill(json=info))
    setting(pg, "#connectBtn")
    pg.wait_for_selector("#tailscaleRefresh")
    assert pg.is_disabled("#tailscaleAccess") and "Enable phone access" in pg.inner_text("#tailscaleHint")
    info["tailscale"].update(installed=True, problem=None)
    pg.click("#tailscaleRefresh")
    sync_api.expect(pg.locator("#tailscaleAccess")).to_be_enabled()
    assert pg.is_hidden("#tailscaleRefresh") and pg.is_hidden("#phone")

    remote = page(browser, s, remote=True)
    remote.fill("#user", "admin")
    remote.fill("#pw", "test-admin-password")
    remote.click("#go")
    remote.wait_for_url(s.url + "/")
    ready(remote)
    setting(remote, "#connectBtn")
    sync_api.expect(remote.locator("#cKeyForm button")).to_be_enabled()
    assert remote.is_hidden("#lanControls") and remote.is_hidden("#phone")
    assert not remote.errors and not pg.errors


def test_key_limits_and_usage_on_phone(browser, make_server):
    s = make_server("--model", "echo")
    member = s.post("/api/users", json={"username": "reader", "password": "reader-test-123"}).json()
    ctx = browser.new_context(viewport={"width": 360, "height": 800}, timezone_id="Asia/Ho_Chi_Minh")
    pg = page(browser, s, ctx=ctx)
    ready(pg)
    setting(pg, "#connectBtn")
    pg.select_option("#cKeyUser", member["id"])
    pg.fill("#cKeyName", "Phone")
    pg.click("#cLimits summary")
    limits = {"tokens_per_day": 500, "requests_per_minute": 12, "concurrent": 2}
    for field, value in limits.items():
        pg.fill(f"#cLimits input[name={field}]", str(value))
    pg.fill("#cExpires", "2000-01-01T00:00")
    pg.click("#cKeyForm button")
    assert "future" in pg.inner_text("dialog.alert")
    answer_question(pg, "OK")
    pg.fill("#cExpires", "2099-01-02T09:00")
    panel = pg.locator("#connect .panel")
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.click("#cKeyForm button")
    pg.wait_for_selector("#cKeys .mrow:has-text('0 requests')")
    key, = s.get("/api/keys").json()["keys"]
    assert key["limits"] == limits
    assert key["expires_at"] == pg.evaluate("Date.parse('2099-01-02T02:00:00Z') / 1000")
    assert set(key["scopes"]) == {"models:read", "generation:create", "embeddings:create"}
    assert pg.input_value("#cKeyUser") == member["id"]
    assert pg.locator("#cLimits input").evaluate_all("fields => fields.every(f => !f.value)")
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    secret = pg.text_content("#cNewKey code")
    with s.remote(headers={"X-API-Key": secret}) as client:
        assert s.chat(client=client).is_success
    pg.click("#connectClose")
    pg.wait_for_selector("#connect", state="hidden")
    assert secret not in panel.text_content()
    setting(pg, "#connectBtn")
    pg.wait_for_selector("#cKeys .mrow:has-text('1 request · 4 tokens')")
    row = pg.inner_text("#cKeys .mrow")
    assert "reader" in row and "500 tokens/day · 12 requests/min · 2 at once" in row
    assert "Expires" in row and "2099" in row
    assert secret not in panel.text_content()
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.fill("#cKeyName", "Default")
    with pg.expect_request("**/api/keys") as creation:
        pg.click("#cKeyForm button")
    assert not {"limits", "expires_at"}.intersection(creation.value.post_data_json)
    pg.wait_for_selector("#cKeys .mrow:has-text('Default')")
    assert not pg.errors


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
        return {docs: [{id: 1, name: name + ".pdf", status: "ready", size: 1, chunks: 1, search: "x"},
                       {id: 2, name: name + "2.pdf", status: "ready", size: 1, chunks: 1, search: "x", scans: {pages: 5, read: 3, failed: 2}},
                       {id: 3, name: name + "3.pdf", status: "indexing", scans: {pages: 5, read: 3, failed: 0}}]};
      };
      const first = renderKb("A");
      await new Promise(r => setTimeout(r, 100));
      await Promise.all([first, renderKb("B")]);
      clearTimeout(kbTimer);
      return [...document.querySelectorAll("#kbDocs .n")].map(x => x.textContent);
    }""")
    assert names == ["B3.pdf", "B2.pdf", "B.pdf"]   # what needs a look comes first
    states = [x.inner_text() for x in pg.locator("#kbDocs .meta").all()]
    assert states[0] == "reading scanned pages, 3 of 5 done…" and states[1].endswith("2 scanned pages not read")
    # an action that fails says so
    pg.evaluate("() => { const b = btn('x', async () => { throw new Error('disk full'); }); document.body.append(b); b.click(); }")
    assert pg.inner_text("dialog.alert p") == "disk full"


def test_knowledge_page(browser, make_server, docs, tmp_path):
    s = make_server("--model", "echo")
    folder = tmp_path / "Work"
    folder.mkdir()
    (folder / "Opening hours.txt").write_text("The warehouse opens at half past seven.")
    (folder / "movie.avi").write_bytes(b"x")
    pg = browser.new_context(viewport={"width": 1100, "height": 900}).new_page()
    pg.goto(s.url + "/")
    ready(pg)
    pg.evaluate("openKb()")
    pg.click("#kbNewColl")
    pg.fill("dialog.alert input", "Work")
    pg.click("dialog.alert button:text-is('Create')")
    pg.wait_for_selector("#kbSettings:visible")
    assert not pg.is_checked("#kbShared")   # members see it when it is shared
    pg.check("#kbShared")
    pg.wait_for_function("kbCollections[0].shared")
    pg.click("#kbFolder")
    pg.fill("dialog.alert input", str(folder))
    pg.click("dialog.alert button:text-is('Follow')")
    pg.wait_for_function("document.querySelector('#kbDocs .n')?.textContent === 'Opening hours.txt'", timeout=20_000)
    pg.wait_for_function("document.querySelector('#kbFolderText').textContent.includes('1 file left out: movie.avi')")
    pg.wait_for_function("!document.querySelector('#kbDocs .st-busy')")
    pg.fill("#kbQuery", "when does the wàrehouse open")
    pg.press("#kbQuery", "Enter")
    pg.wait_for_selector("#kbFound .found")
    assert pg.inner_text("#kbFound a") == "Opening hours.txt" and "warehouse" in pg.locator("#kbFound mark").all_inner_texts()
    if os.environ.get("SHOTS"):
        pg.screenshot(path=os.environ["SHOTS"] + "/kb-wide.png")
        pg.set_viewport_size({"width": 390, "height": 844})
        pg.wait_for_timeout(400)
        pg.screenshot(path=os.environ["SHOTS"] + "/kb-phone.png")
        pg.set_viewport_size({"width": 1100, "height": 900})
    pg.fill("#kbQuery", "zebra")
    pg.press("#kbQuery", "Enter")
    pg.wait_for_selector("#kbFound .hint")
    pg.click("#kbFolder")
    pg.click("dialog.alert button:text-is('Stop following')")
    pg.wait_for_function("document.querySelector('#kbFolderText').textContent.startsWith('New and changed')")
    assert pg.locator("#kbDocs .n").count() == 1


def test_composer_source_scope_and_recovery(browser, make_server):
    s = make_server("--model", "echo")
    ctx = browser.new_context(viewport={"width": 320, "height": 640}, has_touch=True, is_mobile=True)
    pg, expect = page(browser, s, ctx=ctx), sync_api.expect
    ready(pg)
    pg.wait_for_function("myTools.length > 0")
    pg.fill("#input", "Keep my draft")
    pg.route("**/app/v1/kb", lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
    pg.focus("#docs")
    pg.keyboard.press("Enter")
    expect(pg.locator("#docsPop button")).to_be_focused()
    pg.keyboard.press("Enter")
    expect(pg.locator("#docsPop")).to_contain_text("Open knowledge base")
    assert not pg.is_visible("#docsPop .switch")
    pg.click('#docsPop button:text-is("Done")')
    expect(pg.locator("#docs")).to_be_focused()
    assert pg.get_attribute("#docs", "aria-expanded") == "false"
    for name in ["Annual reports", "Meetings"]:
        s.post("/api/kb/collections", json={"name": name}).raise_for_status()
    pg.click("#docs")
    pg.check("#docsPop .switch")
    expect(pg.locator("#sourceScope")).to_contain_text("All collections")
    pg.uncheck('#docsPop .cols label:has-text("Meetings") input')
    assert pg.get_attribute("#docs", "aria-expanded") == "true"
    pg.keyboard.press("Escape")
    expect(pg.locator("#sourceScope")).to_contain_text("Annual reports")
    pg.evaluate("""() => {
        myTools.push({name:"query_database"});
        showSqlMode();
        $("micBtn").hidden = false;
        document.documentElement.style.fontSize = "21px";
    }""")
    assert pg.locator("#form .tools").evaluate("el => el.scrollWidth <= el.clientWidth")
    for control in ["attachBtn", "docs", "sqlMode", "assistant", "micBtn", "send"]:
        box = pg.locator("#" + control).bounding_box()
        assert min(box["width"], box["height"]) >= 44, (control, box)
    pg.select_option("#assistant", "coder")
    assert pg.get_attribute("#assistant", "title") == "Coder"
    pg.click("#sqlMode")
    expect(pg.locator("#sourceScope")).to_have_text("SQL Server tables only")
    pg.click("#sqlMode")
    expect(pg.locator("#sourceScope")).to_contain_text("Annual reports")
    assert pg.input_value("#input") == "Keep my draft" and not pg.errors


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
    switch = pg.locator("#docsPop > label input")
    position = switch.bounding_box()
    switch.check()
    sync_api.expect(pg.locator("#sourceScope")).to_contain_text("All collections")
    assert switch.bounding_box() == position
    pg.click('#docsPop button:text-is("Done")')
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "docs vacation days")
    assert request.value.post_data_json["knowledge_base"] is True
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
    pg.evaluate("myTools = []")
    assert pg.evaluate(f"fileText({f}) === {f}.text")
    assert pg.errors == []


def test_answer_comparison_and_profile_controls(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "apple")
    send(pg, "pear")
    answer_menu(pg, "Compare with an earlier answer")
    panels = pg.locator(".answerCompare section")
    assert panels.count() == 2
    assert "apple" in panels.first.inner_text() and "pear" in panels.last.inner_text()
    pg.keyboard.press("Escape")
    assert pg.evaluate("current.messages.at(-1).stats.elapsedMs >= 0")
    assert not pg.errors
    pg = page(browser, make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf"))
    setting(pg, "performance")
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
    assert not pg.is_visible('#settings [data-pane="performance"]')
    with pg.expect_request("**/app/v1/settings"):
        answer()
    setting(pg, "performance")
    pg.wait_for_selector("#perfParallel", timeout=10000)
    assert not pg.errors


def test_admin_performance_panel(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    send(pg, "dashboard")
    setting(pg, "#usageBtn")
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
    pg.wait_for_selector("#liveMonitor", state="hidden")
    assert pg.errors == []


def test_drafts_theme_and_shortcuts(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("!!current && !!me")
    setting(pg, "general")
    pg.select_option("#theme", "dark")
    close_settings(pg)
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


def test_edit_last_message_keeps_history_and_draft(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    send(pg, "Original question")
    pg.fill("#input", "Follow-up draft")
    pg.set_input_files("#fileInput", {"name": "later.txt", "mimeType": "text/plain", "buffer": b"notes"})
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    edit = pg.locator('.user [aria-label="Edit"]')
    edit.click()
    assert pg.input_value("#input") == "Original question"
    assert pg.locator(".msg").count() == 2 and pg.is_hidden("#attachments .chip")
    pg.fill("#input", "Unfinished edit")
    pg.keyboard.press("Escape")
    assert pg.input_value("#input") == "Follow-up draft"
    assert "later.txt" in pg.inner_text("#attachments")
    edit.click()
    pg.click("#cancelEdit")
    assert pg.input_value("#input") == "Follow-up draft" and pg.locator("#input:focus").count()
    edit.click()
    send(pg, "Updated question")
    assert pg.locator(".msg").count() == 2
    assert "Updated question" in pg.inner_text(".assistant") and "later.txt" not in pg.inner_text("#messages")
    assert pg.input_value("#input") == "Follow-up draft" and "later.txt" in pg.inner_text("#attachments")
    pg.wait_for_function("!current._dirty")
    edit.click()
    pg.fill("#input", "Discard on reload")
    pg.reload()
    ready(pg)
    assert pg.input_value("#input") == "Follow-up draft"
    assert "Updated question" in pg.inner_text(".assistant")
    assert pg.inner_text("#titleText") == "Updated question"
    choose(pg, pg.locator("#chatTitle"), "Rename")
    pg.fill("dialog.alert input", "My custom title")
    answer_question(pg, "Rename")
    pg.wait_for_selector('#titleText:text-is("My custom title")')
    edit.click()
    send(pg, "Final question")
    assert pg.inner_text("#titleText") == "My custom title" and not pg.errors


def test_copy_feedback_and_blocked_clipboard(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "A note")
    pg.evaluate("""() => {
      Object.defineProperty(navigator, "clipboard", {value: {writeText: async text => { window.copied = text; }}});
    }""")
    copy = pg.locator('.assistant .act[title="Copy"]')
    copy.dblclick()
    assert pg.evaluate("window.copied") == "You said: A note"
    assert copy.get_attribute("aria-label") == "Copied"
    pg.wait_for_timeout(1350)  # both clicks' feedback has expired
    assert copy.locator("use").get_attribute("href") == "#i-copy"
    pg.evaluate("""() => {
      navigator.clipboard.writeText = async () => { throw new Error("denied"); };
      document.execCommand = () => false;
    }""")
    copy.click()
    assert copy.get_attribute("aria-label") == "Copy"
    assert pg.is_visible("dialog.alert:has-text('clipboard')")
    answer_question(pg, "OK")
    assert copy.evaluate("b => document.activeElement === b") and not pg.errors


def test_read_aloud_controls_and_leaving_chat(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("""() => {
      speechSynthesis.speak = utterance => { window.reading = utterance.text; };
      speechSynthesis.cancel = () => { window.reading = null; };
    }""")
    send(pg, "A personal message")
    pg.click('.assistant [aria-label="Read"]')
    assert "personal message" in pg.evaluate("window.reading")
    assert pg.locator('.assistant [aria-label="Stop"]:focus').count()
    pg.keyboard.press("Enter")
    assert pg.evaluate("window.reading") is None and pg.locator('.assistant [aria-label="Read"]:focus').count()
    pg.click('.assistant [aria-label="Read"]')
    pg.click("#newChat")
    assert pg.evaluate("window.reading") is None and not pg.errors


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
    pg.wait_for_function("!current._dirty")
    pg.reload()
    ready(pg)
    assert pg.locator(".msg.user").count() == 1 and pg.locator(".msg.assistant").count() == 0
    assert not pg.errors


def test_manual_release_check(browser, make_server, request):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    request.addfinalizer(ctx.close)
    endpoint = "**/app/v1/settings/check-update"
    ctx.route(endpoint, lambda route: route.fulfill(json={"latest": "2.0.0", "available": True}))
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    setting(pg, "about")
    pg.wait_for_selector("#checkUpdate")
    assert pg.inner_text("#appVersion").startswith("LLM Server v")
    with pg.expect_response(endpoint) as response:
        pg.click("#checkUpdate")
    assert response.value.request.method == "POST" and response.value.ok
    sync_api.expect(pg.locator("#updateResult")).to_be_visible()
    sync_api.expect(pg.locator("#updateResult")).to_have_text("Update available · v2.0.0")
    assert not pg.errors


def test_the_fit_label_follows_the_vision_file(browser, make_server, request):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    request.addfinalizer(ctx.close)
    ctx.route("**/api/hf/files*", lambda route: route.fulfill(json={
        "files": [{"path": "Q4.gguf", "size": 5 << 30, "fit": "fits", "fit_vision": "too big"}], "mmproj": [{"path": "mmproj.gguf", "size": 1 << 30}]}))
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.evaluate("openModels()")
    pg.evaluate("hfFiles('a/b')")
    badge, switch = pg.locator("#hfResults .badge"), pg.locator("#hfResults .switch")
    sync_api.expect(badge).to_have_text("too big")
    sync_api.expect(badge).to_have_class("badge toobig")
    switch.uncheck()
    sync_api.expect(badge).to_have_text("fits")
    sync_api.expect(badge).to_have_class("badge fits")
    assert not pg.errors


def test_installable_as_an_app(browser, make_server, tmp_path, request):
    """Chromium sees a valid, installable web app; the service worker answers page loads (and an
    offline page when the server can't be reached) without keeping anything in a cache."""
    s = make_server("--model", "echo")
    # Private contexts cannot install web apps in Edge.
    ctx = browser.browser_type.launch_persistent_context(
        tmp_path / "profile", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM") or None, bypass_csp=True)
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


def test_general_restores_voice_and_handles_image_ocr(browser, make_server):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.evaluate("localStorage.setItem('llm_settings_pane', 'voice')")
    pg.click("#toggleSettings")
    pg.wait_for_selector("#rate")
    assert pg.inner_text("#settingsTitle") == "General"
    assert pg.evaluate("localStorage.getItem('llm_settings_pane')") == "general"
    assert pg.is_visible("#searchKey") and pg.is_visible("#canvasKey")
    shortcut = pg.locator('#settings .row span:text-is("New chat")')
    assert shortcut.is_hidden()
    pg.click('#settings summary:text("Other shortcuts")')
    assert shortcut.is_visible()
    pg.fill("#rate", "1.4")
    pg.check("#autoRead")
    close_settings(pg)
    pg.reload()
    ready(pg)
    setting(pg, "general")
    pg.click("#voiceOptions summary")
    assert pg.input_value("#rate") == "1.4" and pg.is_checked("#autoRead")
    pg.check("#ocrInput")
    close_settings(pg)
    pg.route("**/app/v1/files/extract", lambda r: r.fulfill(json={"text": "Invoice", "tokens_estimate": 2}))
    pg.set_input_files("#fileInput", {"name": "scan.png", "mimeType": "image/png", "buffer": b"sample"})
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    assert pg.evaluate("pendingFiles[0].text") == "Invoice" and not pg.errors
    ctx.close()


def test_general_voice_capabilities(browser, make_server):
    s = make_server("--model", "echo")
    for can_dictate in (True, False):
        ctx = browser.new_context()
        ctx.add_init_script("Object.defineProperty(window, 'speechSynthesis', {value: undefined});"
                            "window.SpeechRecognition = window.webkitSpeechRecognition = undefined;" +
                            (FAKE_SPEECH if can_dictate else ""))
        pg = page(browser, s, ctx=ctx)
        ready(pg)
        setting(pg, "general")
        assert pg.is_visible("#voiceOptions") == can_dictate
        if can_dictate:
            pg.click("#voiceOptions summary")
            assert pg.is_visible("#voiceLang") and pg.is_hidden("#voiceOutput")
        assert not pg.errors
        ctx.close()


def test_voice_input_export_and_self_check(browser, make_server, tmp_path):
    s = make_server("--model", "echo")
    # No speech recognition in this browser: no microphone button
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    ctx.add_init_script("window.SpeechRecognition = undefined; window.webkitSpeechRecognition = undefined;")
    pg = ctx.new_page()
    pg.goto(s.url + "/")
    ready(pg)
    assert pg.locator("#micBtn").is_hidden()
    setting(pg, "general")
    pg.click("#voiceOptions summary")
    assert pg.is_hidden("#voiceLang") and pg.is_visible("#rate")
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
    with pg.expect_download() as dl:
        chat_menu(pg, "Save as Markdown")
    path = tmp_path / dl.value.suggested_filename
    dl.value.save_as(path)
    md = path.read_text(encoding="utf-8")
    assert path.suffix == ".md" and "## You" in md and "## Assistant" in md and "You said: Export **this** chat" in md
    # PDF: the chat is laid out for printing and the print dialog opens
    pg.evaluate("window.print = () => { window.printed = document.querySelector('#printView').innerText; }")
    chat_menu(pg, "Save as PDF")
    pg.wait_for_function("window.printed && window.printed.includes('You said')")
    assert pg.evaluate("document.body.classList.contains('printing')")  # until the dialog closes
    # Self-check: one row per check, with what to do when something needs a look
    setting(pg, "#selfCheckBtn")
    pg.wait_for_selector(".sc-row")
    names = pg.locator(".sc-row .sc-name").all_inner_texts()
    assert "Engine" in names and "Disk space" in names and "Backups" in names
    assert pg.locator(".sc-summary").inner_text()
    assert pg.errors == []
    ctx.close()


MANUAL_SPEECH = """window.SpeechRecognition = class {
  start() { window.lastSpeech = this; window.lateResult = this.onresult; window.lateEnd = this.onend; this.onstart?.(); }
  stop() { this.stopped = true; }
  abort() { this.aborted = true; }
};"""


def test_late_voice_result_cannot_replace_another_chat_draft(browser, make_server):
    ctx = browser.new_context()
    ctx.add_init_script(MANUAL_SPEECH)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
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


def test_dictation_preserves_manual_edits_and_search_focus(browser, make_server):
    ctx = browser.new_context(viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True)
    ctx.add_init_script(MANUAL_SPEECH)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.fill("#input", "Draft")
    pg.click("#micBtn")
    pg.evaluate("lateResult({results:[[{transcript:'one'}]]})")
    pg.evaluate("lateResult({results:[[{transcript:'two'}]]})")
    assert pg.input_value("#input") == "Draft two"
    assert pg.inner_text("#voiceStatus") == "Listening…"
    assert pg.locator("#form").evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.fill("#input", "Corrected by hand")
    pg.evaluate("lateResult({results:[[{transcript:'three'}]]})")
    assert pg.input_value("#input") == "Corrected by hand"
    assert pg.evaluate("lastSpeech.aborted") and pg.get_attribute("#micBtn", "aria-pressed") == "false"
    pg.click("#micBtn")
    pg.click("#micBtn")
    assert pg.evaluate("lastSpeech.stopped")
    assert "Finishing" in pg.inner_text("#voiceStatus")
    pg.click("#findOpen")
    pg.evaluate("lateResult({results:[[{transcript:'final'}]]}); lateEnd()")
    assert pg.input_value("#input") == "Corrected by hand final"
    assert not pg.inner_text("#voiceStatus")
    assert pg.evaluate("document.activeElement.id") == "findQuery"
    assert not pg.errors
    ctx.close()


def test_voice_error_releases_the_microphone(browser, make_server):
    ctx = browser.new_context()
    ctx.add_init_script(MANUAL_SPEECH)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.fill("#input", "My text")
    pg.click("#micBtn")
    pg.evaluate("lastSpeech.onerror({error:'not-allowed'})")
    pg.wait_for_selector("dialog.alert:has-text('microphone is blocked')")
    assert pg.get_attribute("#micBtn", "aria-pressed") == "false" and not pg.inner_text("#voiceStatus")
    answer_question(pg, "OK")
    pg.evaluate("lateResult({results:[[{transcript:'old'}]]})")
    assert pg.input_value("#input") == "My text"
    assert not pg.errors
    ctx.close()


def test_escape_stops_dictation_without_cancelling_the_edit(browser, make_server):
    ctx = browser.new_context()
    ctx.add_init_script(MANUAL_SPEECH)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    send(pg, "Original")
    pg.fill("#input", "Next question")
    pg.click(".user .act[aria-label=Edit]")
    pg.click("#micBtn")
    pg.evaluate("lateResult({results:[[{transcript:'correction'}]]})")
    pg.keyboard.press("Escape")
    assert pg.is_visible("#editBar") and pg.input_value("#input") == "Original correction"
    assert pg.get_attribute("#micBtn", "aria-pressed") == "false"
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#editBar") and pg.input_value("#input") == "Next question"
    assert not pg.errors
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
    chat_menu(pg, "Save as Markdown")
    with pg.expect_download() as download:
        answer_question(pg, "Answers only")
    md = download.value.path().read_text(encoding="utf-8")
    assert answer in md and "PRIVATE" not in md
    chat_menu(pg, "Save as Markdown")
    with pg.expect_download() as download:
        answer_question(pg, "Include reasoning")
    assert "PRIVATE" in download.value.path().read_text(encoding="utf-8")
    chat_menu(pg, "Save as PDF")
    answer_question(pg, "Answers only")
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


def test_export_uses_the_chat_loaded_for_consent(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.evaluate("""() => {
      chats = [{id:'other', title:'Saved elsewhere', updated:Date.now()}];
      renderSidebar();
    }""")
    requests = []

    def load_chat(route):
        requests.append(route.request.url)
        route.fulfill(json={"id": "other", "title": "Saved elsewhere", "messages": [{
            "role": "assistant", "answer": "See [1]", "reasoning": f"Read {len(requests)}",
            "searches": [{"kind": "docs", "results": [{"n": 1, "title": "Guide", "url": "/api/kb/file/doc#page=4"}]}]
        }]})

    pg.route("**/app/v1/conversations/other", load_chat)
    chat_menu(pg, "Save as Markdown")
    with pg.expect_download() as download:
        answer_question(pg, "Include reasoning")
    md = download.value.path().read_text(encoding="utf-8")
    assert len(requests) == 1 and "Read 1" in md
    assert f"[Guide]({s.url}/api/kb/file/doc#page=4)" in md
    assert pg.inner_text("#titleText") == "New chat"
    assert not pg.errors


def test_export_retry_and_print_failure_cleanup(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    title = pg.title()
    pg.evaluate("""() => {
      chats = [{id:'other', title:'Older chat', updated:Date.now()}];
      renderSidebar();
      window.print = () => { throw new Error('Printing disabled'); };
    }""")
    path = "**/app/v1/conversations/other"
    chat = {"id": "other", "title": "Older chat", "messages": [{"role": "assistant", "answer": "Private reply"}]}
    pg.route(path, lambda r: r.fulfill(json=chat), times=1)
    pg.route(path, lambda r: r.fulfill(status=503, json={"detail": "Offline"}), times=1)
    chat_menu(pg, "Save as PDF")
    pg.click("dialog.alert:has-text('Offline') button:text-is('Retry')")
    pg.wait_for_selector("dialog.alert:has-text('Printing disabled')")
    assert pg.title() == title and not pg.text_content("#printView")
    assert not pg.evaluate("document.body.classList.contains('printing')")
    answer_question(pg, "OK")
    assert not pg.errors


def test_printed_chat_keeps_details_files_and_long_cells(browser, make_server):
    import io
    from pypdf import PdfReader

    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    title = pg.title()
    answer = ("<details><summary>Notes</summary>Inside the answer</details>\n\n"
              "~~~js\nconst example = 42;\n~~~\n\nSee [1](https://wrong.example/)\n\n"
              "| Name | Total |\n| --- | ---: |\n| Value | " + "1" * 180 + "CELLLAST |")
    pg.evaluate("""answer => {
      current.messages = [{role:'user',text:'a'.repeat(200)+'QUESTIONLAST'},
        {role:'assistant',answer, searches:[
          {kind:'docs', results:[{n:1,title:'Guide',url:'/api/kb/file/ref#page=3'}]},
          {kind:'tool',files:[{name:'totals.csv'}]}]}];
      loadedChats.set(current.id, current);
      chats = [current]; renderSidebar(); renderMessages(); window.print = () => { window.printed = true; };
    }""", answer)
    chat_menu(pg, "Save as PDF")
    pg.wait_for_function("window.printed")
    pg.emulate_media(media="print")
    # Chromium dispatches afterprint when pdf() finishes, clearing the print view.
    assert pg.locator("#printView").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert pg.locator("#printView pre code").evaluate("el => getComputedStyle(el).color === getComputedStyle(document.body).color")
    pdf = PdfReader(io.BytesIO(pg.pdf()))
    text = "".join("".join(page.extract_text().split()) for page in pdf.pages)
    for part in ("Insidetheanswer", "QUESTIONLAST", "CELLLAST", "totals.csv"):
        assert part in text
    links = [a.get_object()["/A"].get("/URI") for p in pdf.pages for a in p.get("/Annots", []) if "/A" in a.get_object()]
    assert s.url + "/api/kb/file/ref#page=3" in links and "https://wrong.example/" not in links
    pg.emulate_media(media="screen")
    assert pg.title() == title and not pg.text_content("#printView")
    assert not pg.locator("#messages .md details").evaluate("el => el.open")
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
    pg.select_option("#moveChats", "new")
    pg.fill("dialog.alert input", "Work <safe>")
    answer_question(pg, "Create")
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


def test_failed_chat_delete_preserves_current_work(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    send(pg, "Still here")
    pg.wait_for_function("!current._dirty")
    pg.fill("#input", "Working draft")
    pg.set_input_files("#fileInput", {"name": "draft.txt", "mimeType": "text/plain", "buffer": b"draft"})
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    pg.route("**/app/v1/conversations/*", lambda r: r.fulfill(status=503, json={"detail": "Delete failed"}))
    choose(pg, pg.locator("#chatTitle"), "Delete")
    pg.click("dialog.alert button:text-is('Delete')")
    pg.wait_for_selector("dialog.alert:has-text('Delete failed')")
    answer_question(pg, "OK")
    assert pg.inner_text("#titleText") == "Still here"
    assert pg.input_value("#input") == "Working draft" and "draft.txt" in pg.inner_text("#attachments")
    assert not pg.errors


def test_chat_title_changes_only_after_save_and_updates_search(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Original")
    pg.wait_for_function("!current._dirty")
    path = "**/app/v1/conversations/*"
    pg.route(path, lambda r: r.fulfill(status=409, json={"detail": "Rename failed"}), times=1)

    def rename(title):
        choose(pg, pg.locator("#chatTitle"), "Rename")
        pg.fill("dialog.alert input", title)
        pg.click("dialog.alert button:text-is('Rename')")

    with pg.expect_response(path):
        rename("Unsaved")
    pg.wait_for_selector("dialog.alert[open]:has-text('Rename failed')")
    assert pg.inner_text("#titleText") == "Original" and pg.inner_text(".chat-item .t") == "Original"
    answer_question(pg, "OK")
    rename("Unique name")
    pg.wait_for_selector(".chat-item .t:text-is('Unique name')")
    pg.fill("#search", "Unique")
    pg.wait_for_function("searchHits?.length === 1")
    rename("Different")
    pg.wait_for_selector("#titleText:text-is('Different')")
    pg.wait_for_selector(".no-chats:has-text('No matching chats')")
    assert not pg.errors


def test_chat_menu_names_and_deletes(browser, make_server):
    """The page asks in its own windows: Esc and Cancel change nothing, and a delete never has the focus."""
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    assert pg.is_disabled("#chatTitle")                     # nothing saved yet, so nothing to rename
    send(pg, "Kế hoạch")
    pg.wait_for_selector("#chatList h2:text-is('Today')")
    chat_menu(pg, "Rename")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("dialog.alert", state="detached")
    assert pg.inner_text(".chat-item .t") == "Kế hoạch"
    pg.click(".chat-item", button="right")
    pg.click(".menu button:has-text('Rename')")
    assert pg.input_value("dialog.alert input") == "Kế hoạch"
    pg.keyboard.type("Kế hoạch học tiếng Anh")               # the old name is selected
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".chat-item .t:text-is('Kế hoạch học tiếng Anh')")
    assert pg.inner_text("#titleText") == "Kế hoạch học tiếng Anh"
    choose(pg, pg.locator("#chatTitle"), "Favorite")
    pg.wait_for_selector(".chat-item .star")
    choose(pg, pg.locator("#chatTitle"), "Delete")
    assert pg.evaluate("document.activeElement.textContent") == "Cancel"
    pg.keyboard.press("Enter")
    pg.wait_for_selector("dialog.alert", state="detached")
    assert len(s.get("/api/chats").json()["chats"]) == 1
    choose(pg, pg.locator("#chatTitle"), "Delete")
    answer_question(pg, "Delete")
    pg.wait_for_selector(".no-chats")
    assert s.get("/api/chats").json()["chats"] == [] and pg.inner_text("#titleText") == "New chat"
    ages = pg.evaluate("[0, 1, 3, 20].map(days => { const d = new Date(); d.setDate(d.getDate() - days); return chatAge(+d); })")
    assert ages == ["Today", "Yesterday", "Previous 7 days", "Previous 30 days"]
    assert not pg.errors


def test_large_text_and_accessibility_on_a_narrow_phone(browser, make_server):
    ctx = browser.new_context(viewport={"width": 320, "height": 640}, is_mobile=True, has_touch=True, reduced_motion="reduce")
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.evaluate('document.documentElement.style.fontSize = "21px"')
    sync_api.expect(pg.locator(".welcome")).to_have_css("font-size", "21px")
    assert pg.locator(".starters button").first.bounding_box()["width"] > 250
    fits = "el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight"
    for title in pg.locator(".starters b:visible").all():
        assert title.evaluate(fits)
    pg.emulate_media(forced_colors="active")
    assert pg.is_visible("#assistant") and pg.is_hidden(".preset .icon") and pg.is_hidden(".preset span")
    pg.select_option("#assistant", "translator")
    assert pg.input_value("#assistant") == "translator"
    pg.emulate_media(forced_colors="none", reduced_motion="reduce")
    send(pg, "Hello")
    summary = pg.locator(".replyDetails > summary")
    assert summary.bounding_box()["height"] >= 44
    summary.focus()
    pg.keyboard.press("Enter")
    assert pg.locator(".replyDetails dl").evaluate(fits)
    pg.keyboard.press("Control+,")
    pg.fill("#settingsSearch", "approval")
    pg.keyboard.press("ArrowDown")
    result = pg.locator("#settingsResults button")
    sync_api.expect(result).to_be_focused()
    # Account loading can replace the focused result. Check the live button's inset.
    sync_api.expect(result).to_have_css("outline-offset", "-3px")
    pg.keyboard.press("Enter")
    pg.select_option("#planningMode", "off")
    pg.click("#settingsBack")
    sync_api.expect(pg.locator("#settingsSearch")).to_be_focused()
    assert "Turn on Answer plan" in result.inner_text()
    pg.keyboard.press("Enter")
    assert pg.is_visible("#planningMode") and pg.is_hidden("#reviewPlan")
    assert "approve steps" in pg.inner_text("#planningHint")
    pg.click("#settingsBack")
    pg.keyboard.press("Escape")
    setting(pg, "#toolsBtn")
    pg.wait_for_selector("#toolFilter")
    assert pg.locator("#toolsTitle").evaluate(fits)
    assert pg.locator("#toolsPanel .body").evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.click("#toolsPanel .back")
    setting(pg, "answers")
    assert pg.locator('[data-view="answers"]').inner_text().count("24 hours") == 1
    assert not pg.errors


def test_every_sheet_fits_a_small_phone(browser, make_server):
    """One thing at a time: a page or another sheet has a way back to the list, Esc (Back on Android) goes the same way."""
    s = make_server("--model", "echo")
    ctx = browser.new_context(viewport={"width": 360, "height": 640}, is_mobile=True, has_touch=True)
    pg = page(browser, s, ctx=ctx)
    ready(pg)
    send(pg, "Địa chỉ: " + "đường-Nguyễn-Thị-Minh-Khai-" * 5 + "\n\n| Gói | Giá |\n|---|---:|\n| Theo năm | 13.080.000 ₫ |")

    def fits(where):
        wide = pg.evaluate("""() => [document.scrollingElement, ...document.querySelectorAll('#chat, #chatList, dialog[open] .body')]
            .filter(e => e.scrollWidth > e.clientWidth).map(e => e.id || e.className)""")
        assert not wide, (where, wide)
        small = pg.evaluate("""() => [...document.querySelectorAll('dialog[open] :is(button, select), header button, #form .tools button')]
            .map(e => [e.id || e.textContent.trim(), e.getBoundingClientRect()]).filter(([n, r]) => r.width && n !== 'chatTitle' && (r.height < 32 || r.width < 32)).map(([n]) => n)""")
        assert not small, (where, small)
        both = pg.evaluate("""() => [...document.querySelectorAll('button:has(.icon), a:has(.icon), label:has(.icon)')]
            .filter(e => e.offsetParent && e.id !== 'chatTitle' && e.innerText.trim() && getComputedStyle(e).fontSize !== '0px').map(e => e.id || e.innerText)""")
        assert not both, (where, both)                       # words or an icon, never both
    fits("chat")
    foot = pg.evaluate("""() => { const last = document.querySelector('#messages').lastElementChild.getBoundingClientRect();
        return document.querySelector('#form').getBoundingClientRect().top - last.bottom; }""")
    assert foot > 0                                          # the end of the answer isn't under the message box
    pg.click("#menuBtn")
    fits("chat list")
    pg.locator(".chat-item .chat-more").first.click()
    fits("a chat's menu")
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".menu[popover]", state="detached")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#sidebar", state="hidden")
    panes = pg.locator("#settings [data-pane]").evaluate_all("rows => rows.map(r => r.dataset.pane)")
    for pane in panes:
        setting(pg, pane)
        assert pg.is_hidden("#settings .settingsNav")
        for more in pg.locator("#settings details:visible > summary").all():
            more.click()
        fits(pane)
        pg.keyboard.press("Escape")
        assert pg.is_visible("#settings .settingsNav")       # back at the list
    fits("Settings")
    for row, sheet in (("#modelsBtn2", "#models"), ("#kbBtn", "#kbPanel"), ("#toolsBtn", "#toolsPanel"), ("#connectBtn", "#connect"),
                       ("#usersBtn", "#usersPanel"), ("#usageBtn", "#usage"), ("#selfCheckBtn", "#selfCheck")):
        setting(pg, row)
        pg.wait_for_selector(sheet)
        pg.wait_for_timeout(400)
        fits(row)
        if row == "#usersBtn":
            pg.click("#usersList .mrow")
            fits("a user")
            pg.click(sheet + " .back")
            assert pg.is_visible("#usersList")
            pg.click("#rolesOpen")                           # a sheet of its own, and Back leads to Users again
            pg.click("#roleAdd")
            for more in pg.locator("#roleForm summary:visible").all():
                more.click()
            fits("a role")
            pg.click("#rolesPanel .back")
            assert pg.is_visible("#rolesList + section")
            pg.click("#rolesPanel .back")
            pg.wait_for_selector("#usersList .mrow")
        pg.click(sheet + " .back")
        pg.wait_for_selector(sheet, state="hidden")
        assert pg.is_visible("#settings")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#settings", state="hidden")
    assert not pg.errors
    ctx.close()


def test_sign_in_challenge_and_required_password_change(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s, width=320)
    pg.set_viewport_size({"width": 320, "height": 568})
    pg.goto(s.url + "/login")
    pg.route("**/login", lambda r: r.fulfill(status=401, json={"second_step": True}), times=2)
    pg.fill("#user", "example")
    pg.fill("#pw", "test-password")
    for field in ("#user", "#pw"):
        with pg.expect_request("**/login") as request:
            pg.click("#go")
        assert not request.value.post_data_json.get("code")
        pg.wait_for_selector("#code")
        assert pg.evaluate("document.activeElement.id === 'code' && !document.getElementById('code').checkValidity()")
        assert pg.evaluate("document.documentElement.scrollHeight <= innerHeight")
        pg.fill("#code", "abcde-fghij")
        pg.fill(field, "different")
        assert pg.is_hidden("#code") and pg.input_value("#code") == ""
    pg.route("**/login", lambda r: r.fulfill(json={"must_change": True}), times=1)
    pg.click("#go")
    pg.wait_for_selector("#new1")
    assert pg.is_hidden("#cur") and pg.input_value("#pw") == ""
    pg.fill("#new1", "a-new-password-1")
    pg.fill("#new2", "a-new-password-2")
    pg.click("#cgo")
    assert "don't match" in pg.inner_text("#cerr") and pg.evaluate("document.activeElement.id") == "new2"
    pg.fill("#new2", "a-new-password-1")
    assert not pg.inner_text("#cerr") and not pg.errors


def test_failed_sign_out_can_be_retried(browser, make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    pg = page(browser, s, remote=True)
    pg.fill("#pw", "admin-pass-1")
    pg.click("#go")
    pg.wait_for_url(s.url + "/")
    ready(pg)
    setting(pg, "account")
    for fail in (lambda r: r.fulfill(status=503), lambda r: r.abort()):
        pg.route("**/logout", fail, times=1)
        pg.click("#account button:has-text('Sign out')")
        pg.wait_for_selector("dialog.alert:has-text('sign out')", timeout=4000)
        answer_question(pg, "OK")
        assert pg.url == s.url + "/" and pg.is_visible("#account")
    pg.click("#account button:has-text('Sign out')")
    pg.wait_for_url("**/login")
    assert not pg.errors


def test_password_change_and_sign_in_page(browser, make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    pg = page(browser, s, remote=True)
    pg.fill("#user", "admin")
    pg.fill("#pw", "admin-pass-1")
    pg.click("text=Show")
    assert pg.get_attribute("#pw", "type") == "text"
    pg.click("text=Hide")
    assert pg.get_attribute("#pw", "type") == "password"
    pg.click("#go")
    pg.wait_for_url(s.url + "/")
    ready(pg)
    setting(pg, "general")
    pg.select_option("#theme", "light")
    setting(pg, "account")
    pg.click("#account button:has-text('Change password')")
    pg.fill("#passwordPanel [name=current]", "admin-pass-1")
    pg.fill("#passwordPanel [name=new]", "a-new-password-1")
    pg.fill("#passwordPanel [name=again]", "a-new-password-2")
    pg.click("#passwordPanel [type=submit]")
    assert "don't match" in pg.inner_text("#passwordError")
    assert pg.evaluate("document.activeElement.name") == "again"
    pg.fill("#passwordPanel [name=again]", "a-new-password-1")
    assert not pg.inner_text("#passwordError")
    pg.click("#passwordPanel [type=submit]")
    pg.wait_for_selector("dialog.alert:has-text('Password changed')")
    answer_question(pg, "OK")
    assert pg.locator("#passwordForm input").evaluate_all("fields => fields.every(f => !f.value)")
    assert s.remote().post("/login", json={"username": "admin", "password": "a-new-password-1"}).status_code == 200
    pg.context.clear_cookies()
    pg.goto(s.url + "/login")
    assert pg.evaluate("getComputedStyle(document.documentElement).colorScheme") == "light"      # like the chat page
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
    setting(pg, "style")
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
    assert pg.evaluate("msgChars({role:'user',files:[{text:'abcde',preview:'ab',previewOnly:true}]})") == 2
    pg.evaluate("loadQuality('other')")
    assert pg.evaluate("answerOptions(current)") == {"temperature": 0.7}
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
      return [records, memoryText(records, '', 80)];
    }""")
    records, note = result
    assert len(records) == 32
    assert note == "Corrections · Port is now 8800\nGoals and constraints · Goal: protect data"      # the rest has no room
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


def test_chat_starters_and_sidebar(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.click("#collapse")
    assert pg.is_hidden("#sidebar")
    pg.keyboard.press("Control+k")
    assert pg.evaluate("document.activeElement.id") == "search"
    pg.set_viewport_size({"width": 360, "height": 780})
    pg.wait_for_selector("#sidebar", state="hidden")        # over the chat now, so it steps aside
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
    pg = page(browser, make_server("--model", "echo"))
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
    pg.set_viewport_size({"width": 360, "height": 780})
    assert pg.is_hidden("#appearance")                      # no room for it: a phone has Settings > General > Theme
    setting(pg, "general")
    pg.select_option("#theme", "system")
    close_settings(pg)
    pg.set_viewport_size({"width": 1100, "height": 800})
    assert pg.is_visible("#appearance .moon")
    pg.emulate_media(color_scheme="dark")
    pg.wait_for_selector("#appearance .sun")
    assert not pg.errors


def test_chat_header_readiness(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    status = pg.locator("#serverStatus")
    assert status.inner_text() == "Ready"
    assert pg.inner_text("#activeModel") == "echo"
    model = "very-long-model-name-" * 5 + "q4.gguf"
    pg.route("**/health", lambda r: r.fulfill(json={"status": "ok", "model": model, "ctx": 1000}))
    pg.evaluate("loadInfo()")
    assert pg.inner_text("#activeModel") == model
    pg.evaluate("updateMeter({total:800, tps:12})")
    assert pg.is_hidden("#meter")
    pg.evaluate("updateMeter({total:850})")
    assert pg.inner_text("#meter") == "Context 85% full"
    assert pg.locator("header").evaluate("el => el.scrollWidth <= el.clientWidth")
    pg.evaluate("updateMeter(null)")
    assert pg.is_hidden("#meter")
    pg.unroute("**/health")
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


def test_compact_replies_and_direct_answer_details(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    send(pg, "Hello")
    reply = pg.locator(".assistant").last
    details = reply.locator(".replyDetails")
    assert details.count() == 1 and details.locator("dl").is_hidden()
    assert reply.locator(".bubble .taskPlan").count() == 0 and reply.locator(".md").is_visible()
    details.locator(":scope > summary").focus()
    pg.keyboard.press("Enter")
    assert details.locator("ol").is_visible() and "Context" in details.inner_text()
    assert details.evaluate("el => el.scrollWidth <= el.clientWidth")
    setting(pg, "answers")
    pg.select_option("#planningMode", "off")
    close_settings(pg)
    send(pg, "Again")
    assert reply.locator(".taskPlan").is_hidden()
    details.locator(":scope > summary").click()
    pg.evaluate("renderMessages()")
    assert details.locator("dl").is_visible() and "echo" in details.inner_text()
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


def test_message_waits_while_the_line_is_full(browser, make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, "--max-queue", 0)
    pg = page(browser, s)
    ready(pg)
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as busy:
        assert "assistant" in next(lines := busy.iter_lines())
        pg.fill("#input", "hello there")
        pg.keyboard.press("Enter")
        pg.wait_for_selector("text=The server is busy")
        lines.close()
    pg.wait_for_function("document.querySelector('#send').textContent==='Send'", timeout=30000)
    assert "hello there" in pg.text_content("#messages") and "Server busy" not in pg.text_content("#messages")
    assert pg.evaluate("current.messages.length") == 2
    assert pg.errors == []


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
    close_settings(pg)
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
    assert request.value.post_data_json["planning_mode"] == "on"
    assert "Updated plan" not in plan.inner_text()
    assert plan.locator(":scope > ol > li[data-state=done]").count() == 3
    assert plan.locator("[aria-current=step]").count() == 0
    assert plan.locator(":scope > summary").inner_text() == "Reply details"
    assert not plan.evaluate("p => p.open")
    plan.locator(":scope > summary").click()
    assert "3 of 3 complete" in plan.inner_text()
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


def test_retry_partial_answer_replaces_it_and_stop_restores_it(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    emit = start_step_stream(pg, "Write a story")
    emit({"type": "text.delta", "text": "Partial story"})
    emit({"error": {"message": "Connection lost"}})
    pg.wait_for_selector(".error:has-text('Connection lost')")
    pg.evaluate("delete window.emitStep")
    pg.click(".error button:text-is('Retry')")
    pg.wait_for_function("!!window.emitStep")
    emit({"type": "text.delta", "text": "Complete story"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert pg.locator(".assistant .md").all_inner_texts() == ["Complete story"]
    pg.evaluate("delete window.emitStep")
    pg.click('.assistant [aria-label="Retry"]')
    pg.wait_for_function("!!window.emitStep")
    emit({"type": "plan.updated", "plan": ["Write"], "plan_tools": ["answer"], "plan_id": "unused"})
    emit({"type": "run.queued", "queue_position": 1})
    pg.wait_for_selector("#replyStatus:has-text('Queue position 1')")
    pg.click("#send")
    pg.wait_for_selector("#send.primary")
    assert pg.locator(".assistant .md").all_inner_texts() == ["Complete story"]
    pg.wait_for_function("!current._dirty")
    pg.reload()
    ready(pg)
    assert pg.locator(".assistant .md").all_inner_texts() == ["Complete story"] and not pg.errors


def test_reselecting_current_chat_preserves_reply_and_attachments(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=390)
    emit = start_step_stream(pg, "Still working")
    pg.fill("#input", "Next question")
    pg.set_input_files("#fileInput", {"name": "later.txt", "mimeType": "text/plain", "buffer": b"later"})
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    pg.click("#menuBtn")
    pg.click(".chat-item.active .t")
    pg.wait_for_selector("#sidebar", state="hidden")
    assert pg.inner_text("#send") == "Stop"
    assert "later.txt" in pg.inner_text("#attachments") and pg.input_value("#input") == "Next question"
    emit({"type": "text.delta", "text": "Complete"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert pg.inner_text(".assistant .md") == "Complete" and not pg.errors


def test_chat_search_while_answering(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    emit = start_step_stream(pg, "Look for a file")
    pg.fill("#search", "earlier chat")
    pg.keyboard.press("Escape")
    assert pg.input_value("#search") == "" and pg.inner_text("#send") == "Stop"
    pg.keyboard.press("Escape")
    assert pg.locator("#input:focus").count() and pg.inner_text("#send") == "Stop"
    pg.fill("#search", "other")
    emit({"type": "text.delta", "text": "Done"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert pg.locator("#search:focus").count() and pg.input_value("#search") == "other"
    assert not pg.errors


def test_attachment_error_during_reply_and_switching_chats(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    emit = start_step_stream(pg, "Look for news")
    emit({"plan": ["Search news", "Summarize"], "plan_tools": ["web_search", "answer"], "plan_id": "news"})
    pg.route("**/app/v1/files/extract", lambda r: r.fulfill(status=400, json={"detail": "Invalid file"}))
    pg.set_input_files("#fileInput", {"name": "bad.txt", "mimeType": "text/plain", "buffer": b"bad"})
    pg.wait_for_selector(".error:has-text('Invalid file')")
    emit({"search": {"kind": "web", "status": "error", "query": "news", "error": "Busy"}})
    assert pg.is_visible('.taskPlan [data-state=failed]:has-text("Failed")')
    pg.click("#newChat")
    answer_question(pg, "Stop and leave")
    pg.fill("#input", "Different draft")
    pg.wait_for_function("!loadedChats.get(chats[0].id)._generating")
    assert pg.input_value("#input") == "Different draft" and pg.is_hidden(".taskPlan")
    pg.click(".chat-item")
    pg.wait_for_selector('.taskPlan [data-state=stopped]:has-text("Stopped")')
    assert pg.is_visible('.assistant button:text-is("Resume plan")')
    assert pg.is_hidden('.assistant [aria-label="Copy"]') and pg.is_hidden('.assistant [aria-label="Read"]')
    assert not pg.errors


def test_leaving_a_foreground_reply_requires_a_choice(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Earlier question")
    pg.click("#newChat")
    emit = start_step_stream(pg, "In progress")
    emit({"type": "text.delta", "text": "Partial"})
    pg.wait_for_selector('.assistant .md:has-text("Partial")')
    pg.fill("#input", "My follow-up")
    # Changing the preference cannot turn a foreground request into a background run.
    pg.evaluate('$("backgroundRuns").checked = true')
    pg.keyboard.press("Control+Shift+o")
    sync_api.expect(pg.get_by_role("button", name="Stay", exact=True)).to_be_focused()
    pg.keyboard.press("Escape")
    pg.wait_for_selector("dialog.alert", state="detached")
    assert pg.input_value("#input") == "My follow-up"
    emit({"type": "text.delta", "text": " answer"})
    pg.wait_for_selector('.assistant .md:has-text("Partial answer")')
    earlier = pg.locator('.chat-item .t:has-text("Earlier question")')
    earlier.click()
    answer_question(pg, "Stay")
    assert pg.inner_text("#send") == "Stop" and pg.input_value("#input") == "My follow-up"
    earlier.click()
    answer_question(pg, "Stop and leave")
    pg.wait_for_selector('.assistant .md:has-text("Earlier question")')
    pg.locator('.chat-item .t:has-text("In progress")').click()
    pg.wait_for_selector('.assistant .stats:has-text("stopped")')
    assert pg.inner_text(".assistant .md") == "Partial answer"
    assert pg.input_value("#input") == "My follow-up" and not pg.errors


def test_paused_follow_up_can_move_without_sending(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    emit = start_step_stream(pg, "Original question")
    emit({"plan": ["Write"], "plan_tools": ["answer"], "plan_id": "original"})
    pg.get_by_role("button", name="Pause plan").click()
    resume = pg.get_by_role("button", name="Resume plan", exact=True)
    resume.wait_for()
    pg.wait_for_function("!current._dirty")
    pg.evaluate('sessionStorage.setItem(draftKey("new"), "Held draft")')
    pg.fill("#input", "New question")
    pg.set_input_files("#fileInput", {"name": "draft.txt", "mimeType": "text/plain", "buffer": b"draft"})
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    pg.press("#input", "Enter")
    answer_question(pg, "Keep editing")
    assert resume.is_visible() and pg.input_value("#input") == "New question"
    pg.press("#input", "Enter")
    answer_question(pg, "Move draft to new chat")
    assert pg.evaluate("!controller && !current.messages.length")
    assert pg.input_value("#input") == "New question" and "draft.txt" in pg.inner_text("#attachments")
    pg.evaluate("delete window.emitStep")
    pg.press("#input", "Enter")
    pg.wait_for_function("!!window.emitStep")
    emit({"type": "text.delta", "text": "New answer"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    pg.click("#headerNew")
    assert pg.input_value("#input") == "Held draft"
    pg.click("#menuBtn")
    pg.locator('.chat-item .t:has-text("Original question")').click()
    resume.wait_for()
    assert not pg.input_value("#input")
    pg.fill("#input", "Continue here")
    pg.press("#input", "Enter")
    answer_question(pg, "Send here")
    pg.wait_for_selector('.user:has-text("Continue here")')
    assert not resume.count() and not pg.errors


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
    panel.locator(":scope > summary").click()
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
    spinner = panel.locator('[aria-label$=", In progress"] .stepArc')
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "stepSpin"
    assert panel.locator("li .stepTrack").evaluate("el => 0 < getComputedStyle(el).opacity && getComputedStyle(el).opacity < 1")
    assert panel.locator('[aria-label$=", Done"]').count() == 1
    assert panel.locator("li:not([data-state=done]) svg.stepBadge path").count() == 0
    pending = panel.locator("[data-state=pending] svg.stepBadge circle")
    assert pending.evaluate("el => getComputedStyle(el).strokeDasharray !== 'none' && getComputedStyle(el).fill === 'none'")
    done, active, upcoming = panel.locator("li[data-state]").evaluate_all(
        "rows => rows.map(row => getComputedStyle(row.querySelector('span')).color)")
    assert done == upcoming != active
    assert panel.locator('li .stepBadge[aria-hidden="true"]').count() == 3
    assert all(not text for text in panel.locator(".stepBadge").all_text_contents())
    pg.emulate_media(reduced_motion="reduce")
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "none"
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
    assert "Insufficient evidence" in panel.inner_text()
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


def test_collapsed_plan_follows_the_active_step_and_can_pause(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=320)
    emit = start_step_stream(pg, "Check installer requirements")
    label = "Compare installer requirements for Windows and Linux before deciding what to test"
    emit({"planning_mode": "standard", "estimate_ms": 30000})
    emit({"plan": ["Read the request", label, "Summarize"], "plan_id": "installer",
          "plan_tools": ["prepare", "web_search", "answer"]})
    panel = pg.locator(".taskPlan").last
    heading = panel.locator(":scope > summary")
    pause = pg.get_by_role("button", name="Pause plan", exact=True)
    pause.wait_for()
    assert panel.locator(".stepArc:visible").count() == 1 and pg.is_hidden(".planCurrent")
    heading.press("Enter")
    assert "Read the request" in heading.inner_text()
    assert pg.is_visible(".planBar small") and pause.is_visible()
    pause.focus()
    emit({"search": {"kind": "web", "query": "installer", "status": "searching"}})
    sync_api.expect(panel.locator(".planCurrent")).to_have_text(label)
    assert "1 of 3 complete" in heading.inner_text()
    status = pg.locator("#replyStatus")
    assert status.get_attribute("role") == "status" and status.inner_text() == label
    assert status.bounding_box()["height"] == 1 and pg.is_hidden(".typing")
    sync_api.expect(pause).to_be_focused()
    assert panel.locator(".stepArc:visible").count() == 1
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
    spinner = heading.locator(".stepArc")
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "stepSpin"
    pg.emulate_media(reduced_motion="reduce")
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "none"
    pg.evaluate("renderMessages()")
    sync_api.expect(pause).to_be_focused()
    pause.press("Enter")
    pg.get_by_role("button", name="Resume plan", exact=True).wait_for()
    assert not panel.evaluate("p => p.open")
    assert "Paused" in heading.inner_text()
    assert pg.locator(".planBar, .planCurrent, .stepArc").count() == 0
    heading.click()
    assert panel.locator('li[data-state="paused"] .stepBadge path').count() == 1
    assert "Interrupted" not in panel.text_content()
    assert not pg.errors


def test_long_answer_keeps_one_pause_and_a_way_back_to_the_plan(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=320)
    emit = start_step_stream(pg, "Write an installation guide")
    label = "Draft the guide with prerequisites for Windows and Linux"
    emit({"planning_mode": "standard", "estimate_ms": 60000})
    emit({"plan": ["Read the request", label, "Check the guide"], "plan_id": "install",
          "plan_tools": ["prepare", "answer", "verify"]})
    dock = pg.locator("#planDock")
    pause = pg.get_by_role("button", name="Pause plan", exact=True)
    pause.focus()
    assert dock.is_hidden()
    emit({"type": "text.delta", "text": "Check the installation.\n\n" * 45})
    dock.wait_for()
    sync_api.expect(pause).to_be_focused()
    assert pause.count() == 1 and pg.is_hidden(".planBar button")
    assert label in dock.inner_text() and "1 of 3 complete" in dock.inner_text()
    assert dock.evaluate("d => d.scrollWidth <= d.clientWidth")
    spinner = dock.locator(".stepArc")
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "stepSpin"
    pg.emulate_media(reduced_motion="reduce")
    assert spinner.evaluate("el => getComputedStyle(el).animationName") == "none"
    pg.set_viewport_size({"width": 320, "height": 390})
    pg.wait_for_function("""() => document.querySelector('#chat').clientHeight === 390 && followReply &&
        document.querySelector('.assistant .md').getBoundingClientRect().bottom <=
        document.querySelector('#planDock').getBoundingClientRect().top""")

    # New tokens and step changes leave the reader's position alone.
    chat = pg.locator("#chat")
    top = chat.evaluate("el => el.scrollTop -= 200")
    pg.wait_for_selector("#latest")
    emit({"type": "text.delta", "text": "End of guide."})
    emit({"stage": "checking"})
    sync_api.expect(dock).to_contain_text("Check the guide")
    assert "2 of 3 complete" in dock.inner_text() and chat.evaluate("el => el.scrollTop") == top
    dock.get_by_role("button", name="Show plan", exact=False).press("Enter")
    dock.wait_for(state="hidden")
    sync_api.expect(pg.locator(".taskPlan > summary")).to_be_focused()
    assert pause.count() == 1 and pg.is_visible(".planBar button")
    pg.click("#latest")
    dock.wait_for()
    pause.click()
    pg.get_by_role("button", name="Resume plan", exact=True).wait_for()
    assert dock.is_hidden() and not pg.locator(".stepArc").count()
    assert not pg.errors


def test_long_plan_without_recovery_does_not_offer_pause(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    emit = start_step_stream(pg, "List the steps")
    emit({"plan": ["Write the steps"], "plan_tools": ["answer"]})
    pg.click(".taskPlan > summary")
    emit({"type": "text.delta", "text": "A detailed step.\n\n" * 45})
    dock = pg.locator("#planDock")
    dock.wait_for()
    assert "Write the steps" in dock.inner_text() and dock.get_by_role("button").count() == 1
    dock.get_by_role("button").click()
    dock.wait_for(state="hidden")
    assert pg.is_visible(".planCurrent")
    pg.click("#latest")
    dock.wait_for()
    emit({"finish_reason": "stop"})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert dock.is_hidden() and not pg.errors


def test_plan_evidence_stays_open_as_answer_updates(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    emit = start_step_stream(pg, "Check a source")
    emit({"plan": ["Find sources", "Write", "Review"], "plan_tools": ["web_search", "answer", "verify"]})
    emit({"search": {"kind": "web", "status": "done", "query": "news",
                     "results": [{"title": "News", "n": 1, "url": "https://example.org/"}]}})
    evidence = pg.locator('.taskPlan li[data-state=done] details').first
    evidence.locator("summary").click()
    evidence.locator("a").focus()
    emit({"type": "text.delta", "text": "An answer"})
    emit({"type": "run.stage", "stage": "checking"})
    pg.wait_for_selector('[data-state=active]:has-text("Review")')
    assert evidence.locator("a:focus").count()
    emit({"type": "answer.checked", "assessment": {"state": "done", "kind": "local checks", "notes": []}})
    emit(None)
    pg.wait_for_selector("#send.primary")
    assert evidence.locator("a").is_visible() and evidence.locator("a:focus").count()
    pg.focus("#input")
    summary = pg.locator(".taskPlan > summary")
    summary.click()
    pg.evaluate("renderMessages()")
    assert not evidence.locator("a").is_visible()
    summary.click()
    assert evidence.locator("a").is_visible() and not pg.errors


def test_answer_plan_default_migration_and_background_opt_out(browser, make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server, width=375)
    ready(pg)
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, "Hello")
    assert req.value.post_data_json["task_plan"] and req.value.post_data_json["planning_mode"] == "on"
    assert pg.locator(".assistant .taskPlan").last.is_visible()
    assert len(server.engine_requests()) == 1  # Local plan, no extra model call.
    pg.wait_for_function("!current._dirty")
    for previous in ("auto", "standard", "deep", "unknown", "fast"):
        pg.evaluate("mode => localStorage.setItem('llm_planning_mode', mode)", previous)
        pg.reload()
        ready(pg)
        expected = "off" if previous == "fast" else "on"
        assert pg.input_value("#planningMode") == expected
        assert pg.evaluate("localStorage.getItem('llm_planning_mode')") == expected
    setting(pg, "answers")
    pg.check("#backgroundRuns")
    close_settings(pg)
    with pg.expect_request("**/app/v1/runs") as req:
        send(pg, "Research the history of apples.")
    body = req.value.post_data_json
    assert body["planning_mode"] == "off" and body["task_plan"] is False
    assert not any(k.startswith("plan_") for k in body)
    # A permitted tool can still run or request clarification with planning off.
    calls = server.engine_requests()[1:]
    assert calls and all("Create a public task plan" not in (r["system"] or "") for r in calls)
    assert not pg.locator(".assistant").last.locator(".taskPlan").is_visible()
    pg.reload()
    ready(pg)
    assert pg.input_value("#planningMode") == "off"
    assert pg.locator(".assistant").first.locator(".taskPlan").is_visible()
    assert not pg.locator(".assistant").last.locator(".taskPlan").is_visible()
    assert not pg.errors


def test_plan_editor_approval_and_modes(browser, make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server, width=390)
    ready(pg)
    setting(pg, "answers")
    assert pg.input_value("#planningMode") == "on"
    assert pg.locator("#planningMode option").all_text_contents() == ["On", "Off"]
    assert pg.locator('[data-view="answers"] select, [data-view="answers"] input').evaluate_all(
        "fields => fields.map(f => f.id)") == ["planningMode", "reviewPlan", "backgroundRuns"]
    pg.check("#reviewPlan")
    pg.select_option("#planningMode", "off")
    assert pg.is_hidden("#reviewPlan") and pg.is_hidden("#planRetention")
    assert pg.is_visible("#backgroundRuns")
    close_settings(pg)
    with pg.expect_request("**/app/v1/chat/completions") as request:
        send(pg, "Compare apples and pears")
    assert request.value.post_data_json["task_plan"] is False
    assert request.value.post_data_json["planning_mode"] == "off"
    disabled = {"plan_checkpoint", "plan_specialists", "plan_preview", "approved_plan", "resume_plan"}
    assert not disabled & request.value.post_data_json.keys()
    assert pg.locator(".taskPlan:visible").count() == 0
    assert len(server.engine_requests()) == 1
    setting(pg, "answers")
    pg.select_option("#planningMode", "on")
    assert pg.is_visible("#reviewPlan") and pg.is_checked("#reviewPlan")
    assert pg.is_visible("#planRetention")
    close_settings(pg)
    pg.fill("#input", "Any news?")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    assert pg.locator("#planEditor").evaluate("d => d.scrollWidth <= d.clientWidth")
    assert len(server.engine_requests()) == 2
    assert not server.get("/health").json()["active"]
    pg.locator("#planRows textarea").first.press("Enter")
    assert pg.locator("#planEditor[open]").count() and len(server.engine_requests()) == 2
    pg.click("#cancelPlan")
    pg.wait_for_selector("#send.primary")
    assert len(server.engine_requests()) == 2
    assert "Plan cancelled" in pg.locator(".user").last.inner_text()
    pg.click('.user [aria-label="Retry"]')
    pg.wait_for_selector("#planEditor[open]")
    assert pg.locator(".user").count() == 2 and "Plan cancelled" not in pg.inner_text("#messages")
    pg.click("#addAction")
    pg.locator("#planRows button").last.click()
    assert pg.locator('#planRows [data-tool="answer"] textarea:focus').count()
    pg.locator("#planRows button").first.click()
    pg.locator('#planRows [data-tool="answer"] textarea').fill("Write a short response")
    with pg.expect_request("**/app/v1/chat/completions") as request:
        pg.click("#approvePlan")
    pg.wait_for_selector("#send.primary")
    assert request.value.post_data_json["approved_plan"][0] == {"tool":"answer", "label":"Write a short response"}
    plan = pg.locator(".taskPlan").last
    if not plan.evaluate("p => p.open"):
        plan.locator(":scope > summary").click()
    assert "Approved plan" in plan.inner_text()
    assert "Write a short response" in plan.inner_text()
    assert len(server.engine_requests()) == 4
    assert not any(r["tool_text"] for r in server.engine_requests() if r.get("tool_text"))
    pg.reload()
    ready(pg)
    assert pg.input_value("#planningMode") == "on" and pg.is_checked("#reviewPlan")
    pg.fill("#input", "Summarize caching in 2 bullets.")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    pg.locator('#planRows [data-tool="answer"] textarea').fill("Write 3 bullet points")
    assert "asked for 2" in pg.inner_text("#planCount")
    assert "Approve 3 bullets" in pg.inner_text("#approvePlan")
    pg.locator('#planRows [data-tool="verify"] textarea').fill("Check 4 bullets")
    assert pg.is_disabled("#approvePlan")
    pg.click("#addAction")
    pg.locator("#planRows button").last.click()
    assert pg.is_disabled("#approvePlan") and "one bullet count" in pg.inner_text("#planCount")
    pg.locator('#planRows [data-tool="verify"] textarea').fill("Check 3 bullets")
    assert pg.is_enabled("#approvePlan")
    pg.click("#undoTool")
    assert pg.is_disabled("#approvePlan") and "Approve 3 bullets" in pg.inner_text("#approvePlan")
    pg.click("#cancelPlan")
    pg.get_by_role("button", name="Discard edits").click()
    pg.wait_for_selector("#send.primary")
    assert not pg.errors


def test_plan_editor_on_a_narrow_phone(browser, make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    ctx = browser.new_context(viewport={"width": 320, "height": 640}, is_mobile=True, has_touch=True)
    pg = page(browser, server, ctx=ctx)
    ready(pg)
    setting(pg, "answers")
    pg.check("#reviewPlan")
    close_settings(pg)
    pg.fill("#input", "Any news?")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    answer = pg.locator('#planRows [data-tool="answer"] textarea')
    label = "Compare both releases and flag breaking changes before recommending the safer one to install."
    answer.fill(label.replace(" and ", "\nand "))
    assert answer.input_value() == label
    assert answer.evaluate("el => el.scrollHeight <= el.clientHeight && el.scrollWidth <= el.clientWidth && el.clientHeight > 60")
    for _ in range(3):
        pg.click("#addAction")
        pg.fill("#planRows textarea:focus", "Check the changelog")
    body = pg.locator("#planEditor .body")
    assert body.evaluate("b => b.scrollHeight > b.clientHeight && b.scrollWidth <= b.clientWidth")
    for pos in [0, 10000]:
        body.evaluate("(b, pos) => b.scrollTop = pos", pos)
        sync_api.expect(pg.locator("#approvePlan")).to_be_in_viewport(ratio=1)
    pg.keyboard.press("Escape")
    keep = pg.get_by_role("button", name="Keep editing")
    sync_api.expect(keep).to_be_focused()
    keep.click()
    assert answer.input_value() == label
    pg.click("#cancelPlan")
    pg.get_by_role("button", name="Discard edits").click()
    pg.wait_for_selector("#send.primary")
    assert len(server.engine_requests()) == 1
    assert "Plan cancelled" in pg.locator(".user").last.inner_text()
    assert not pg.errors


def test_editor_requires_labels_and_restores_removed_tools(browser, make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server, width=320)
    ready(pg)
    setting(pg, "answers")
    pg.check("#reviewPlan")
    close_settings(pg)
    pg.fill("#input", "Any news on the latest release?")
    pg.press("#input", "Enter")
    pg.wait_for_selector("#planEditor[open]")
    fields = pg.locator("#planRows textarea")
    add, approve = pg.locator("#addAction"), pg.locator("#approvePlan")
    count = pg.locator("#planSteps")
    assert count.inner_text() == f"{fields.count()} of 8 steps"
    add.click()
    new = pg.locator("#planRows textarea:focus")
    assert new.get_attribute("aria-invalid") == "true"
    hint = pg.locator("#" + new.get_attribute("aria-describedby"))
    assert hint.is_visible() and "description" in hint.inner_text()
    assert approve.is_disabled()
    new.press("Enter")
    assert new.input_value() == ""
    new.fill("   ")
    fields.first.fill("")
    assert pg.locator('#planRows textarea[aria-invalid="true"]').count() == 2
    fields.first.fill("Check <draft>")
    assert "plain text" in pg.inner_text("#planRows")
    fields.first.fill("Check release history")
    assert approve.is_disabled()
    pg.locator('#planRows textarea[aria-invalid="true"]').fill("Search for known issues")
    assert approve.is_enabled() and "23 of 120" in hint.inner_text()

    for i in range(8 - fields.count()):
        add.click()
        new.fill(f"Find changes in package {i}")
    assert add.is_disabled() and count.inner_text() == "8 of 8 steps"
    limit = pg.locator("#" + add.get_attribute("aria-describedby"))
    assert limit.is_visible() and "Remove a tool" in limit.inner_text()
    assert pg.locator("#planEditor .body").evaluate("el => el.scrollWidth <= el.clientWidth")
    sync_api.expect(approve).to_be_in_viewport(ratio=1)

    def steps():
        return pg.locator("#planRows > div").evaluate_all(
            "rows => rows.map(r => [r.dataset.tool, r.querySelector('textarea').value])")

    tool = pg.locator("#planRows select").nth(1)
    tool.select_option(index=1)
    before = steps()
    pg.locator("#planRows button").nth(1).click()
    assert add.is_enabled() and count.inner_text() == "7 of 8 steps" and limit.is_hidden()
    undo = pg.get_by_role("button", name="Undo", exact=True)
    sync_api.expect(undo).to_be_in_viewport(ratio=1)
    undo.click()
    assert steps() == before and tool.input_value() == before[1][0]
    assert new.input_value() == "Search for known issues"
    assert undo.is_hidden() and add.is_disabled() and approve.is_enabled()
    pg.locator("#planRows button").first.click()
    add.click()
    assert fields.count() == 8 and undo.is_hidden() and approve.is_disabled()
    pg.set_viewport_size({"width": 320, "height": 390})
    pg.evaluate('document.documentElement.style.fontSize = "21px"')
    fields.last.fill(" ")
    sync_api.expect(pg.locator("#" + fields.last.get_attribute("aria-describedby"))).to_be_in_viewport(ratio=1)
    sync_api.expect(approve).to_be_in_viewport(ratio=1)
    pg.keyboard.press("Escape")
    pg.get_by_role("button", name="Discard edits").click()
    pg.wait_for_selector("#send.primary")
    assert len(server.engine_requests()) == 1 and not pg.errors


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
    assert retry.query_selector(".stepArc")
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
    assert table.locator("th").all_text_contents() == ["Answer plans", "On", "Off"]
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
    plan.locator(":scope > summary").click()
    assert "Find prices and 1 more" in plan.inner_text()
    assert plan.locator(".stepArc:visible").count() == 1
    pg.evaluate("readResult(1, 'done')")
    assert plan.locator(".planCurrent").inner_text() == "Find prices"
    plan.locator(":scope > summary").click()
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
    assert "3 of 3 complete" in plan.text_content()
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
    assert "3 of 3 complete" in plan.text_content()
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
    assert "3 of 3 complete" not in plan.inner_text()
    assert "Limited evidence" in plan.inner_text() and "Missing citation" in plan.inner_text()
    plan.locator(":scope > summary").click()
    assert "3 of 3 complete" in plan.inner_text()
    assert plan.locator('[aria-label$=", Done"] .stepBadge path').count() == 3
    last = plan.locator(":scope > ol > li").last
    assert last.locator(".stepBadge path").is_visible()
    for theme in ("dark", "light"):
        pg.select_option("#theme", theme, force=True)
        fill, tick, label, background = last.evaluate("""li => [
            getComputedStyle(li.querySelector(".stepBadge circle")).fill,
            getComputedStyle(li.querySelector(".stepBadge path")).stroke,
            getComputedStyle(li.querySelector("span")).color,
            getComputedStyle(li.closest(".taskPlan")).backgroundColor
        ]""")
        assert fill == label and tick == background and tick != fill
    last.locator("summary").click()
    assert "Review using model and local checks." in last.inner_text()
    assert plan.inner_text().count("Missing citation") == 1
    assert pg.evaluate("current.messages.at(-1).progress.at(-1).state") == "insufficient"
    assert not pg.errors


def test_format_check_visible_on_collapsed_plan(browser, make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, s, width=375)
    ready(pg)
    send(pg, "Summarize caching in 2 bullets.")
    panel = pg.locator(".assistant .taskPlan").last
    summary = panel.locator(":scope > summary")
    assert "Needs review" in summary.inner_text()
    assert "The answer doesn’t have exactly 2 bullet points." in summary.inner_text()
    assert "Show checks" in summary.inner_text() and "complete" not in summary.inner_text()
    assert "Model review was inconclusive" not in panel.inner_text()
    assert pg.locator(".assistant .stats").last.inner_text() == ""
    assert not panel.evaluate("p => p.open")
    summary.press("Enter")
    assert "Hide checks" in summary.inner_text()
    assert "2 of 2 complete" in panel.inner_text()
    assert "Model review was inconclusive." in panel.inner_text()
    check = panel.locator(":scope > ol > li").last
    assert "2 bullet points" in check.inner_text()
    check.locator("summary").click()
    assert "Review using model and local checks." in check.inner_text()
    assert pg.locator(".assistant").last.inner_text().count("Model review was inconclusive.") == 1
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth")
    assert not pg.errors


def test_plan_warnings_keep_distinct_notes_and_direct_reply_checks(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=320)
    ready(pg)
    pg.wait_for_function("!!current")
    pg.evaluate("""() => {
        const message = {role:"assistant", answer:"Draft", finish:"stop", status:"incomplete",
          plans:[["Write"]], progress:[{tool:"answer", label:"Write", state:"done"}]};
        current.messages.push(
          {...message, assessment:{state:"done", confidence:"mixed", notes:[],
            conflicts:[{values:{1:"12 kg",2:"15 kg"}}]}},
          {...message, assessment:{state:"insufficient", confidence:"matched",
            notes:["Model review was inconclusive.", "Missing field <name>."]},
            verification:["Missing field <name>.", "Model review was inconclusive.", "Check the file."]},
          {role:"assistant", answer:"Direct reply", finish:"stop", verification:["Check the source."]}
        );
        renderMessages();
    }""")
    mixed, missing, direct = pg.locator(".assistant").all()
    assert "Conflicting sources" in mixed.inner_text() and "[1] 12 kg vs [2] 15 kg" in mixed.inner_text()
    assert "No issues" not in mixed.inner_text()
    assert "Needs review" in missing.inner_text() and "Missing field <name>." in missing.inner_text()
    assert missing.locator(".stats").inner_text() == "Check the file."
    missing.locator(".taskPlan > summary").click()
    assert "Model review was inconclusive." in missing.inner_text()
    assert missing.inner_text().count("Missing field <name>.") == 1
    assert direct.locator(".stats").inner_text() == "Check the source."
    assert not pg.errors


def test_unavailable_plan_preserves_draft_and_confirms_restart(browser, make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, server, width=320)
    emit = start_step_stream(pg, "Compare apples and pears.")
    emit({"plan": ["Write", "Check"], "plan_tools": ["answer", "verify"], "plan_id": "1" * 32})
    emit({"type": "text.delta", "text": "Partial answer"})
    pg.wait_for_selector('.assistant .md:has-text("Partial answer")')
    pg.get_by_role("button", name="Pause plan").click()
    pg.wait_for_selector(".planRecovery")
    pg.wait_for_function("!current._dirty")
    pg.reload()
    ready(pg)
    resume = pg.get_by_role("button", name="Resume plan", exact=True)
    # A temporary transport failure keeps the original recovery action.
    pg.route("**/app/v1/chat/completions", lambda r: r.abort(), times=1)
    resume.click()
    pg.wait_for_selector(".error")
    assert resume.is_visible() and not pg.locator(".error button").count()
    with pg.expect_request("**/app/v1/chat/completions") as request:
        resume.click()
    assert request.value.post_data_json["resume_plan"]["id"] == "1" * 32
    pg.wait_for_selector('.planRecovery [role=alert]:has-text("expired")')
    pg.wait_for_function("!current._dirty")
    pg.reload()
    ready(pg)
    assert pg.inner_text(".assistant .md") == "Partial answer"
    assert not resume.count() and not pg.locator('.assistant [aria-label="Retry"]').count()
    pg.get_by_role("button", name="Edit request").click()
    assert pg.input_value("#input") == "Compare apples and pears."
    pg.click("#cancelEdit")
    restart = pg.locator(".planRecovery button", has_text="Start new plan")
    restart.click()
    answer_question(pg, "Keep draft")
    assert "Partial answer" in pg.inner_text(".assistant") and not server.engine_requests()
    setting(pg, "answers")
    pg.check("#reviewPlan")
    close_settings(pg)
    restart.click()
    with pg.expect_request("**/app/v1/chat/completions") as request:
        answer_question(pg, "Start new plan")
    body = request.value.post_data_json
    assert "resume_plan" not in body and body["plan_preview"]
    pg.wait_for_selector("#planEditor[open]")
    pg.click("#cancelPlan")
    pg.wait_for_selector("#send.primary")
    assert pg.inner_text(".assistant .md") == "Partial answer" and not pg.errors


def test_background_recovery_refusals(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Draft")
    for error, explanation in [("Run not found", "unavailable"),
                               ("A planned tool is no longer available. Check permissions.", "permissions"),
                               ("The request, files or document access changed. Start a new plan.", "changed")]:
        pg.evaluate("""() => {
            const m = current.messages.at(-1);
            delete m.recoveryIssue;
            Object.assign(m, {status:"paused", finish:"paused", planId:"old", runId:"old"});
            renderMessages();
        }""")
        pg.route("**/runs/old/resume", lambda r: r.fulfill(status=409, json={"detail": error}), times=1)
        pg.get_by_role("button", name="Resume run").click()
        assert explanation in pg.inner_text(".planRecovery [role=alert]")
        assert "Draft" in pg.inner_text(".assistant .md")
        assert not pg.get_by_role("button", name="Resume run").count()
        pg.wait_for_function("!current._dirty")
    assert not pg.errors


def test_pause_cancel_step_and_resume_after_reload(browser, make_server, fake_search):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"BRAVE_ENDPOINT": fake_search.url + "/brave", "DDG_ENDPOINT": fake_search.url + "/ddg",
                         "LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{fake_search.port}"})
    pg = page(browser, s, width=375)
    ready(pg)
    setting(pg, "answers")
    pg.select_option("#planningMode", "on")
    close_settings(pg)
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
    assert body["plan_checkpoint"] and "plan_specialists" not in body
    assert "plan_seconds" not in body and "plan_tokens" not in body
    panel = pg.locator(".taskPlan").last
    search = panel.locator('li:has-text("Find release news")')
    search.locator("summary").click()
    assert search.locator(".planTools button").all_inner_texts() == ["Cancel step"]
    assert pg.get_by_role("button", name="Pause plan", exact=True).count() == 1
    with pg.expect_request("**/app/v1/chat/completions") as req:
        search.get_by_role("button", name="Cancel step").click()
    command = req.value.post_data_json["resume_plan"]
    assert command["action"] == "cancel" and command["step"] == "1"
    pg.wait_for_selector('.taskPlan li[data-state=skipped]:has-text("Find release news")')
    pg.get_by_role("button", name="Pause plan", exact=True).click()
    resume = pg.get_by_role("button", name="Resume plan", exact=True)
    resume.wait_for()
    assert "Paused" in panel.inner_text() and "Interrupted" not in panel.inner_text()
    assert "reuse completed work" in pg.inner_text(".planRecovery")
    pg.wait_for_function("!current._dirty")
    setting(pg, "answers")
    pg.select_option("#planningMode", "off")
    close_settings(pg)
    assert resume.count() == 0
    pg.reload()
    ready(pg)
    assert resume.count() == 0
    assert "Answer plan is off" in pg.inner_text(".planRecovery")
    pg.get_by_role("button", name="Turn on Answer plan").click()
    sync_api.expect(resume).to_be_focused()
    assert pg.input_value("#planningMode") == "on" and pg.evaluate("!controller")
    with pg.expect_request("**/app/v1/chat/completions") as req:
        pg.get_by_role("button", name="Resume plan", exact=True).click()
    assert req.value.post_data_json["resume_plan"]["action"] == "resume"
    assert "plan_specialists" not in req.value.post_data_json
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


def test_office_steps_leave_questions_to_normal_chat(browser, make_server, tmp_path):
    """The page decides which options and files each request carries, so check the split with its real requests."""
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
    from office_next_live import exercise_catalog
    from test_office_mcp import NEW_NAMES

    from llmserver.office_pool import PUBLIC
    replies = dict.fromkeys({PUBLIC[n] for n in NEW_NAMES} | {"convert_file", "inspect_file"}, {})
    replies.update(organize_pdf={"pages": [1, 2]}, extract_fields={"fields": ["City", "Project"]},
                   create_chart={"title": "Revenue", "label_column": "Department", "value_column": "Revenue"})
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                         env={"FAKE_FUNCTIONS": json.dumps(replies)})
    exercise_catalog(browser, server, tmp_path, ocr_available=bool(shutil.which("tesseract") or os.name == "nt"))


def test_retired_plan_preferences_and_saved_checkpoint_opt_out(browser, make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    pg = page(browser, s, width=375)
    ready(pg)
    q = "Oak=8, Ash=10, Elm=-1. Order names by value, lowest first. Return only comma-separated names."
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, q)
    assert "plan_specialists" not in req.value.post_data_json
    panel = pg.locator(".taskPlan").last
    if not panel.evaluate("p=>p.open"):
        panel.locator(":scope > summary").click()
    assert panel.locator(".planRoles").count() == 0
    assert pg.evaluate("current.messages.at(-1).answer") == "Elm,Oak,Ash"
    assert panel.evaluate("p=>p.scrollWidth<=p.clientWidth")
    # Old opt-ins and limits must not change the next request.
    pg.evaluate("""() => {
        localStorage.setItem("llm_plan_specialists", "on");
        localStorage.setItem("llm_keep_plan", "off");
        localStorage.setItem("llm_planSeconds", "1801");
        localStorage.setItem("llm_planTokens", "400");
    }""")
    pg.reload()
    ready(pg)
    setting(pg, "answers")
    assert pg.is_hidden("#planRetention")
    close_settings(pg)
    with pg.expect_request("**/app/v1/chat/completions") as req:
        send(pg, q)
    body = req.value.post_data_json
    assert "plan_specialists" not in body and not body["plan_checkpoint"]
    assert "plan_seconds" not in body and "plan_tokens" not in body
    assert not pg.errors


def test_office_workflows_browser(browser, make_server, tmp_path):
    """Use the same public-source fixtures and file checks as the two explicit live runs."""
    import json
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


@pytest.mark.parametrize("background", [False, True])
def test_plan_survives_reload(browser, make_server, background):
    pg = page(browser, make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf"), width=375)
    ready(pg)
    pg.evaluate("""background => {
        $("backgroundRuns").checked = background;
    }""", background)
    for prompt, verdict in [("Summarize caching in 2 bullets.", "insufficient"), ("Compare apples and pears.", "done")]:
        send(pg, prompt)
        pg.wait_for_function("!controller && !!current.messages.at(-1).answer && !current._dirty")
        state = """() => {
          const m = current.messages.at(-1);
          return [m.assessment.state, m.verification, m.progress.map(r => [r.id, r.state]), m.runMode];
        }"""
        before = pg.evaluate(state)
        assert before[0] == verdict
        pg.reload()
        ready(pg)
        pg.wait_for_function("!controller && !!current.messages.at(-1)?.answer && !current._dirty")
        assert pg.locator(".assistant .taskPlan").last.is_visible()
        if verdict == "insufficient":
            assert "2 bullet points" in pg.locator(".assistant .taskPlan").last.inner_text()
            assert pg.locator(".assistant .stats").last.inner_text() == ""
        assert pg.evaluate(state) == before
    # A background message saved before summaries were added.
    pg.evaluate("""() => {
        current.messages.push({role:"assistant", plan:["Write", "Review"], planId:"old", runMode:"standard",
          stage:"specialist", useSpecialists:true, specialists:["Analyst (local)", "Reviewer"],
          steps:[{id:"1", tool:"answer", label:"Write", state:"pending"},
                 {id:"2", tool:"verify", label:"Review", state:"pending"}],
          answer:"Earlier", status:"incomplete", finish:"stop", verification:["Check coverage."]});
        renderMessages();
    }""")
    assert "Needs review" in pg.locator(".taskPlan").last.inner_text()
    assert "Analyst" not in pg.locator(".taskPlan").last.text_content()
    assert pg.locator(".taskPlan").last.locator(".planRoles").count() == 0
    assert pg.evaluate("current.messages.at(-1).progress[1].state") == "insufficient"
    pg.evaluate("""() => {
        current.messages.push({role:"assistant", plan:["Read", "Write"], planId:"partial", runMode:"standard",
          assessment:{state:"insufficient", notes:["Partial document"], steps:[
            {id:"1", tool:"read_document", label:"Read", state:"partial", coverage:{next_part:2,total:7}},
            {id:"2", tool:"answer", label:"Write", state:"insufficient"}]},
          answer:"Partial", status:"incomplete", finish:"stop"});
        renderMessages();
    }""")
    assert pg.get_by_role("button", name="Resume plan", exact=True).is_visible()
    assert pg.locator(".taskPlan").last.locator('[data-state="partial"]').count() == 1
    for status in ("paused", "interrupted"):
        pg.evaluate("""async args => {
            const [status, background] = args;
            current.messages[current.messages.length - 1] = {
              role:"assistant", plan:["Write"], steps:[{id:"5", tool:"answer", label:"Write", state:"pending"}],
              planId:"existing", runMode:"standard", stage:"drafting", answer:"Draft", verification:["Draft, not checked"],
              status, runId:background ? "detached" : null, finish:status === "paused" ? "paused" : "error"
            };
            await save(current);
        }""", [status, background])
        pg.wait_for_function("!current._dirty")
        pg.reload()
        ready(pg)
        assert pg.evaluate("current.messages.at(-1).progress[0].id") == "5"
        assert status.title() in pg.locator(".taskPlan").last.inner_text()
        resume = pg.get_by_role("button", name="Resume run" if background else "Resume plan", exact=True)
        assert resume.is_visible()
        setting(pg, "answers")
        pg.select_option("#planningMode", "off")
        close_settings(pg)
        assert resume.count() == 0
        pg.get_by_role("button", name="Turn on Answer plan").click()
        sync_api.expect(resume).to_be_focused()
        assert pg.evaluate("!controller && current.messages.at(-1).status") == status
    assert not pg.errors


def test_accepted_background_run_is_visible_when_leaving(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    pg.evaluate('$("backgroundRuns").checked = true')
    pg.fill("#input", "hello " * 70)
    pg.press("#input", "Enter")
    pg.wait_for_function("!!current.messages.at(-1).backgroundRun && !current._dirty")
    pg.evaluate('$("backgroundRuns").checked = false')
    pg.click("#newChat")
    assert not pg.locator("dialog.alert").count()
    sync_api.expect(pg.locator(".chat-item .runStatus")).to_have_text("Working in background")
    assert pg.evaluate("!current.messages.length")
    pg.locator(".chat-item .t").focus()
    pg.wait_for_selector(".chat-item .runStatus", state="detached", timeout=20000)
    sync_api.expect(pg.locator(".chat-item .t")).to_be_focused()
    pg.click(".chat-item .t")
    pg.wait_for_selector('.assistant .md:has-text("You said")')
    assert s.get("/health").json()["served"] == 1 and not pg.errors


def test_background_run_reconnects_after_reload(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s)
    ready(pg)
    setting(pg, "answers")
    pg.check("#backgroundRuns")
    close_settings(pg)
    with pg.expect_request("**/app/v1/runs"):
        pg.fill("#input", "hello " * 35)
        pg.press("#input", "Enter")
    pg.wait_for_function("!!current.messages.at(-1).backgroundRun && !current._dirty")
    pg.reload()
    ready(pg)
    pg.wait_for_function("!controller && !!current?.messages.at(-1)?.answer && !current._dirty")
    assert pg.evaluate("current.messages.at(-1).answer") == "You said: " + ("hello " * 35).strip()
    assert pg.is_checked("#backgroundRuns")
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


def test_sidebar_keyboard_focus(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=390)
    ready(pg)
    pg.focus("#menuBtn")
    pg.keyboard.press("Enter")
    assert pg.evaluate("document.activeElement.id") == "collapse"
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#sidebar", state="hidden")
    assert pg.evaluate("document.activeElement.id") == "menuBtn"
    pg.keyboard.press("Control+k")
    assert pg.evaluate("document.activeElement.id") == "search"
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#sidebar", state="hidden")
    assert pg.evaluate("document.activeElement.id") == "menuBtn"


def test_landscape_chat_selection(browser, make_server):
    ctx = browser.new_context(viewport={"width": 640, "height": 320}, is_mobile=True, has_touch=True)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    send(pg, "Landscape chat")
    pg.click("#menuBtn")
    pg.click("#selectChats")
    assert pg.locator("#chatList").evaluate("el => el.clientHeight") >= 80
    pg.check("#chatList input", timeout=3000)
    pg.click("#addStar", timeout=3000)
    pg.wait_for_selector("#chatList .star")


def test_retry_opening_last_chat_after_reload(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Last saved chat")
    pg.wait_for_function("!current._dirty")
    pg.route("**/app/v1/conversations/*", lambda r: r.fulfill(status=503, json={"detail": "Not available"}), times=1)
    pg.reload()
    pg.wait_for_selector("dialog.alert[open]")
    assert pg.is_visible("#chatList .chat-item")
    assert "Not available" in pg.inner_text("dialog.alert")
    answer_question(pg, "Retry")
    pg.wait_for_selector(".assistant .md:has-text('Last saved chat')")
    assert pg.inner_text("#titleText") == "Last saved chat" and not pg.errors


def test_active_sidebar_filters_include_new_messages(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.select_option("#chatFilter", "none")
    pg.wait_for_selector(".no-chats:text-is('No matching chats.')")
    send(pg, "First message")
    pg.wait_for_selector(".chat-item .t:text-is('First message')")
    pg.fill("#search", "apricot")
    pg.wait_for_selector(".no-chats:text-is('No matching chats.')")
    send(pg, "An apricot")
    pg.wait_for_selector(".chat-item .t:text-is('First message')")
    assert pg.input_value("#search") == "apricot" and pg.input_value("#chatFilter") == "none"
    assert not pg.errors


def test_sidebar_retry_after_failed_initial_load(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    send(pg, "Saved chat")
    pg.wait_for_function("!current._dirty")
    pg.route("**/app/v1/conversations", lambda r: r.fulfill(status=503, json={"detail": "Offline"}), times=1)
    pg.reload()
    ready(pg)
    assert "No saved chats yet" not in pg.inner_text("#chatList")
    pg.fill("#input", "Don't replace this draft")
    pg.click("#organizeError button:text-is('Retry')")
    pg.wait_for_selector(".chat-item .t:text-is('Saved chat')")
    assert pg.input_value("#input") == "Don't replace this draft"
    assert pg.is_hidden("#organizeError") and not pg.errors


def test_sidebar_search_waits_for_results(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    held = []
    pg.route("**/app/v1/conversations?q=missing", lambda route: held.append(route))
    with pg.expect_request("**/app/v1/conversations?q=missing"):
        pg.fill("#search", "missing")
    assert pg.inner_text("#chatList") == "Searching…"
    held[0].continue_()
    pg.wait_for_selector("#chatList :text-is('No matching chats.')")
    pg.route("**/app/v1/conversations?q=offline", lambda route: route.abort(), times=1)
    pg.fill("#search", "offline")
    pg.wait_for_selector("#organizeError")
    assert pg.inner_text("#chatList") == "Couldn’t load chats."
    with pg.expect_request("**/app/v1/conversations?q=offline"):
        pg.click("#organizeError button:text-is('Retry')")
    pg.wait_for_selector("#chatList :text-is('No matching chats.')")
    assert pg.is_hidden("#organizeError")
    pg.fill("#search", "")
    pg.wait_for_selector("#chatList :text-is('No saved chats yet.')")
    assert pg.is_hidden("#organizeError")


def test_enter_waits_for_attachment(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    held = []
    pg.route("**/app/v1/files/extract", lambda route: held.append(route))
    pg.set_input_files("#fileInput", {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"notes"})
    pg.wait_for_selector("#attachments .loading")
    pg.fill("#input", "Read my notes")
    pg.press("#input", "Enter")
    assert pg.input_value("#input") == "Read my notes"
    assert not pg.locator(".user").count()
    held[0].continue_()
    pg.wait_for_selector("#attachments .chip:not(.loading)")
    send(pg, "Read my notes")
    assert pg.inner_text(".user .chip .n") == "notes.txt"


def test_attachment_batch_stays_in_original_chat(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    held = []
    pg.route("**/app/v1/files/extract", lambda route: held.append(route))
    pg.evaluate("""() => {
        window.batch = addFiles(['one.txt', 'two.txt'].map(name => new File(['test'], name)));
    }""")
    pg.wait_for_selector("#attachments .loading")
    pg.click("#newChat")
    held[0].fulfill(status=400, json={"detail": "Invalid file"})
    pg.unroute("**/app/v1/files/extract")
    pg.evaluate("window.batch")
    assert not pg.locator("#messages .error").count()
    assert not pg.locator("#attachments .chip").count()


def test_many_attachments_fit_phone(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    pg.set_viewport_size({"width": 360, "height": 540})
    pg.evaluate("""() => {
        pendingFiles = Array.from({length: 12}, (_, i) => ({name: 'Meeting notes number ' + i + '.txt', tokens: 10}));
        renderAttachments();
    }""")
    assert pg.locator("#form").bounding_box()["y"] > pg.locator("#bars").bounding_box()["height"]
    pg.get_by_role("button", name="Remove Meeting notes number 11.txt").click(timeout=3000)
    assert pg.locator("#attachments .chip").count() == 11


def test_image_preview_by_keyboard(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("info.vision = true")
    pg.set_input_files("#fileInput", "static/icon-192.png")
    pg.wait_for_selector("#attachments .att img")
    send(pg, "Photo")
    pg.focus(".imgs button")
    pg.keyboard.press("Enter")
    assert pg.is_visible("#viewer")
    assert pg.evaluate("document.activeElement.closest('#viewer') !== null")
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#viewer")
    assert pg.evaluate("document.activeElement.closest('.imgs') !== null")


def test_find_matches_rendered_phrases_and_reveals_details(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    answer = ("Look at **next month** for [release dates](https://example.org).\n\n"
              "```js\nconst price = 7;\n```\n\n"
              "<details><summary>Explanation</summary>Hidden details</details>\n\n"
              "Separate\n\nparagraphs")
    pg.evaluate("""answer => {
      current.messages = [{role:'assistant', answer, reasoning:'private notes'}];
      renderMessages();
    }""", answer)
    pg.click("#findOpen")
    for phrase in ["at next month for release dates", "const price = 7", "Hidden details"]:
        pg.fill("#findQuery", phrase)
        pg.wait_for_function("document.getElementById('findCount').textContent !== ''")
        assert pg.inner_text("#findCount") == "1/1"
        assert pg.evaluate("matches[0].toString()") == phrase
        assert pg.evaluate("matches[0].getBoundingClientRect().height > 0")
    assert pg.locator(".md details").evaluate("d => d.open")
    for absent in ["Separateparagraphs", "private notes", "Copy"]:
        pg.fill("#findQuery", absent)
        pg.wait_for_selector("#findCount:text-is('0/0')")
    assert pg.locator(".md strong").inner_text() == "next month" and not pg.errors


def test_find_large_count_fits_small_touch_screen(browser, make_server):
    ctx = browser.new_context(viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True)
    pg = page(browser, make_server("--model", "echo"), ctx=ctx)
    ready(pg)
    pg.evaluate("""() => {
        current.messages = [{role: "user", text: "next month ".repeat(1001)}];
        renderMessages();
    }""")
    pg.click("#findOpen")
    assert pg.is_disabled("#findNext")
    pg.fill("#findQuery", "next month")
    pg.wait_for_selector("#findCount:text-is('1/1000+')")
    pg.press("#findQuery", "Shift+Enter")
    assert pg.inner_text("#findCount") == "1000/1000+"
    assert pg.locator("#findQuery").evaluate("el => el.clientWidth >= 140")
    assert pg.locator("#findBar").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not pg.errors


def test_find_reveals_folded_code(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=390)
    ready(pg)
    pg.evaluate("""() => {
        const code = 'line\\n'.repeat(40) + ' '.repeat(90) + 'needle';
        current.messages.push({role:'assistant', answer:'```text\\n' + code + '\\n```'});
        renderMessages();
    }""")
    pg.wait_for_selector(".md pre.folded")
    pg.click("#findOpen")
    pg.fill("#findQuery", "needle")
    pg.wait_for_selector("#findCount:text-is('1/1')")
    assert not pg.locator(".md pre.folded").count()
    assert pg.evaluate("""() => {
        const rect = matches[0].getBoundingClientRect();
        const scroll = document.querySelector('.md pre code').getBoundingClientRect();
        return rect.left >= scroll.left && rect.right <= scroll.right + 1 &&
            rect.top >= document.querySelector('#bars').getBoundingClientRect().bottom &&
            rect.bottom <= document.querySelector('#form').getBoundingClientRect().top;
    }""")


@pytest.mark.parametrize("width", [375, 1100])
def test_settings_search_navigation(browser, make_server, width):
    pg, expect = page(browser, make_server("--model", "echo"), width=width), sync_api.expect
    ready(pg)
    pg.keyboard.press("Control+,")
    search, results = pg.locator("#settingsSearch"), pg.locator("#settingsResults")
    expect(pg.locator("#toolsBtn")).to_be_visible()
    if width > 800:
        expect(search).to_be_focused()
    pg.evaluate('document.querySelector("#system").value = "unlisted words"')
    search.fill("unlisted words")
    expect(pg.locator("#settingsMatches")).to_have_text("No matching settings.")
    search.press("Escape")
    expect(search).to_have_value("")
    expect(pg.locator("#settingsIndex")).to_be_visible()
    search.fill("API key")
    expect(results.locator("button")).to_have_count(3)
    search.press("ArrowDown")
    pg.keyboard.press("ArrowDown")
    expect(results.locator("button").nth(1)).to_be_focused()
    pg.evaluate("applyPermissions()")       # as when the account has loaded late
    expect(results.locator("button").nth(1)).to_be_focused()
    pg.keyboard.press("ArrowUp")
    pg.keyboard.press("ArrowUp")
    expect(search).to_be_focused()
    search.fill("TOP K")
    search.press("Enter")
    expect(pg.locator("#top_k")).to_be_visible()
    assert pg.inner_text("#settingsTitle") == "Instructions and style"
    if width <= 800:
        pg.keyboard.press("Escape")
        expect(results.locator("button")).to_be_focused()
        expect(search).to_have_value("TOP K")
    search.fill("brave")
    search.press("ArrowDown")
    expect(results.locator("button")).to_be_focused()
    pg.keyboard.press("Enter")
    expect(pg.locator("#braveKey")).to_be_visible()
    pg.click("#toolsPanel .back")
    expect(search).to_have_value("brave")
    expect(results.locator("button")).to_be_focused()
    search.fill("ocr")
    search.press("Enter")
    expect(pg.locator("#ocrInput")).to_be_visible()
    close_settings(pg)
    pg.click("#toggleSettings")
    expect(search).to_have_value("")
    expect(pg.locator("#settingsIndex")).to_be_visible()
    assert not pg.errors


def test_settings_search_tracks_permissions(browser, make_server):
    s = make_server("--model", "echo")
    pg, expect = page(browser, s), sync_api.expect
    ready(pg)
    account = s.get("/api/me").json()
    account["user"].update(role="member", manages={"documents": ["Team"]}, limits={"uploads": False})
    held = []
    pg.route("**/api/me", lambda r: held.append(r), times=1)
    with pg.expect_request("**/api/me"):
        pg.click("#toggleSettings")
    search, results = pg.locator("#settingsSearch"), pg.locator("#settingsResults")
    search.fill("Brave")
    expect(results).to_contain_text("Web search")
    held[0].fulfill(json=account)
    expect(results.locator("button")).to_have_count(0)
    for q in ["OCR", "api key", "roles", "SQL", "Performance", "Self-check", "updates"]:
        search.fill(q)
        expect(pg.locator("#settingsMatches")).to_have_text("No matching settings.")
    search.fill("collections")
    expect(results).to_contain_text("Knowledge base")
    assert not pg.errors


def test_settings_phone_focus_and_return(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    setting(pg, "general")
    assert pg.evaluate("document.activeElement.id") == "settingsBack"
    pg.keyboard.press("Escape")
    assert pg.evaluate("document.activeElement.dataset.pane") == "general"
    assert pg.get_attribute('[data-pane="general"]', "aria-current") == "page"
    pg.click("#usersBtn")
    pg.click("#usersPanel .back")
    assert pg.evaluate("document.activeElement.id") == "usersBtn"


def test_admin_hidden_limits_do_not_block_role_change(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    setting(pg, "#usersBtn")
    pg.click("#userAdd")
    pg.fill("#userForm [name=username]", "new-user")
    pg.fill("#userForm [name=password]", "sample-password")
    pg.fill("#userForm [name=messages_per_day]", "0")
    pg.select_option("#userForm [name=role]", "admin")
    assert pg.locator("#userForm form").evaluate("form => form.checkValidity()")
    pg.select_option("#userForm [name=role]", "member")
    assert not pg.locator("#userForm form").evaluate("form => form.checkValidity()")


def test_usage_period_ignores_late_response(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("""() => {
        const original = api;
        api = (path, ...args) => {
            if (path.endsWith('stats?days=30')) return new Promise((resolve, reject) => {
                window.failOld = () => reject(new Error('Old period failed'));
            });
            return original(path, ...args);
        };
    }""")
    setting(pg, "#usageBtn")
    pg.select_option("#uDays", "7")
    pg.wait_for_selector("#uBody .cards")
    pg.evaluate("failOld()")
    assert pg.is_visible("#uBody .cards")
    assert "Old period" not in pg.inner_text("#uBody")


def test_admin_settings_failure_and_retry(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    pg.route("**/app/v1/settings", lambda r: r.fulfill(status=503, json={"detail": "Server busy"}), times=1)
    setting(pg, "performance")
    pg.wait_for_selector('#settings [data-view=performance] :text("Server busy")', timeout=3000)
    pg.get_by_role("button", name="Retry", exact=True).click()
    pg.wait_for_selector("#perfParallel")
    assert "Server busy" not in pg.inner_text(".settingsPane")


def test_tool_filter_and_switches(browser, make_server):
    s = make_server("--model", "echo")
    pg, expect = page(browser, s, width=360), sync_api.expect
    ready(pg)
    pg.wait_for_function("myTools.length > 0")
    tools = s.get("/api/tools").json()
    tools["tools"].append({"name": "sample_tool", "description": "A local tool", "source": "custom.py", "enabled": True})
    pg.route("**/api/tools", lambda r: r.fulfill(json=tools), times=1)
    setting(pg, "#toolsBtn")
    expect(pg.locator("#toolsList .trow")).to_have_count(len(tools["tools"]))
    general = pg.locator(".toolGroup > summary").filter(has_text="General")
    general.click()
    pg.click('.toolGroup > summary:has-text("Files")')
    pg.fill("#toolFilter", "custom.py")
    expect(pg.locator("#toolMatches")).to_have_text("1 tool")
    expect(pg.locator(".trow p", has_text="A local tool")).to_be_hidden()
    pg.click('.trow summary:has-text("sample_tool")')
    expect(pg.locator(".trow p", has_text="A local tool")).to_be_visible()
    pg.fill("#toolFilter", "no such tool")
    expect(pg.locator("#toolMatches")).to_have_text("No matching tools.")
    expect(pg.locator(".trow:visible")).to_have_count(0)
    pg.fill("#toolFilter", "DATE AND TIME")
    switch = pg.get_by_role("checkbox", name="Date and time", exact=True)
    expect(switch).to_be_checked()
    pg.fill("#toolFilter", "get_datetime")
    expect(pg.locator("#toolMatches")).to_have_text("1 tool")
    with pg.expect_response("**/api/tools/get_datetime"):
        switch.click()
    expect(switch).to_be_enabled()
    expect(general).to_contain_text("3 of 4 on")
    assert not next(t for t in s.get("/api/tools").json()["tools"] if t["name"] == "get_datetime")["enabled"]
    pg.route("**/api/tools/get_datetime", lambda r: r.fulfill(status=503, json={"detail": "Try again later"}))
    switch.click()
    expect(pg.locator("dialog.alert")).to_contain_text("Try again later")
    answer_question(pg, "OK")
    expect(switch).not_to_be_checked()
    expect(general).to_contain_text("3 of 4 on")
    pg.fill("#toolFilter", "")
    expect(pg.locator('.trow:has-text("get_datetime")')).to_be_hidden()
    expect(pg.locator('.trow:has-text("find_files")')).to_be_visible()
    assert not pg.evaluate("toolsPanel.scrollWidth > toolsPanel.clientWidth") and not pg.errors


def test_web_search_failure_retries_without_hiding_tools(browser, make_server):
    pg, expect = page(browser, make_server("--model", "echo")), sync_api.expect
    ready(pg)
    setting(pg, "#toolsBtn")
    expect(pg.locator("#braveStatus")).to_have_text("DuckDuckGo")
    pg.route("**/app/v1/settings", lambda r: r.fulfill(status=503, json={"detail": "Search offline"}), times=1)
    pg.evaluate("loadWebSearch()")
    expect(pg.locator("#webLoad")).to_contain_text("Search offline")
    expect(pg.locator("#braveStatus")).to_have_text("Unavailable")
    expect(pg.locator("#toolsList .trow").first).to_be_visible()
    pg.click("#webSearch summary")
    expect(pg.locator("#braveKey")).to_be_hidden()
    pg.click("#webLoad button")
    expect(pg.locator("#webLoad")).to_be_hidden()
    expect(pg.locator("#braveStatus")).to_have_text("DuckDuckGo")
    expect(pg.locator("#webSearch summary")).to_be_focused()
    expect(pg.locator("#braveKey")).to_be_visible()
    assert not pg.errors


def test_admin_web_key_requires_explicit_changes(browser, make_server):
    s = make_server("--model", "echo")
    pg = page(browser, s, width=375)
    ready(pg)
    pg.wait_for_function("myTools.length > 0")
    pg.route("**/api/tools", lambda r: r.fulfill(status=503, json={"detail": "Tools offline"}))
    setting(pg, "#toolsBtn")
    pg.wait_for_selector('#toolsList :text("Tools offline")')
    sync_api.expect(pg.locator("#braveStatus")).to_have_text("DuckDuckGo")
    pg.click("#webSearch summary")
    pg.fill("#braveKey", "test-only-key")
    pg.press("#braveKey", "Enter")
    pg.wait_for_selector("#braveRemove:visible", timeout=3000)
    assert s.get("/api/settings").json()["brave_key_set"]
    assert pg.inner_text("#braveStatus") == "Brave"
    assert pg.evaluate("localStorage.getItem('llm_apiKey')") is None
    assert pg.input_value("#braveKey") == ""
    pg.fill("#braveKey", "test-replacement-key")
    assert pg.is_disabled("#braveRemove")
    pg.click("#braveSave")
    sync_api.expect(pg.locator("#braveKey")).to_have_value("")
    pg.press("#braveKey", "Enter")
    pg.click("#braveRemove")
    answer_question(pg, "Cancel")
    assert s.get("/api/settings").json()["brave_key_set"]
    pg.click("#braveRemove")
    answer_question(pg, "Remove")
    pg.wait_for_selector("#braveRemove", state="hidden")
    assert not s.get("/api/settings").json()["brave_key_set"]
    assert pg.inner_text("#braveStatus") == "DuckDuckGo" and not pg.errors


def test_an_admin_sees_how_duckduckgo_answers(browser, make_server):
    pg, expect = page(browser, make_server("--model", "echo"), width=390), sync_api.expect
    ready(pg)
    setting(pg, "#toolsBtn")
    pg.click("#webSearch summary")
    expect(pg.locator("#webOptions")).to_be_visible()
    expect(pg.locator("#webWeek")).to_be_hidden()        # it hasn't been asked anything yet
    pg.evaluate("showWebSearch({ brave_key_set: false, searches_week: { answered: 6, refused: 1, failed: 3 } })")
    assert pg.inner_text("#webWeek") == "In the last 7 days DuckDuckGo answered 6 of 10 searches. It took this server for a program once, and gave it nothing. It couldn’t be reached 3 times."
    pg.evaluate("showWebSearch({ brave_key_set: false, searches_week: { answered: 6, refused: 4, failed: 0 } })")
    expect(pg.locator("#webWeek")).to_contain_text("A Brave key helps then.")
    assert not pg.evaluate("document.documentElement.scrollWidth > innerWidth") and not pg.errors


def test_browser_key_changes_only_on_confirmation(browser, make_server):
    s = make_server("--model", "echo")
    member = s.post("/api/users", json={"username": "reader", "password": "reader-password"}).json()
    key = s.post("/api/keys", json={"name": "Browser", "user": member["id"]}).json()["key"]
    pg = page(browser, s)
    ready(pg)
    setting(pg, "account")
    pg.click("#accountAdvanced summary")
    pg.fill("#apiKey", "sk-local-invalid")
    pg.click("#browserKeySave")
    answer_question(pg, "OK")
    pg.fill("#apiKey", key)
    pg.click("#browserKeySave")
    pg.wait_for_selector('dialog.alert:has-text("reader")')
    answer_question(pg, "Cancel")
    assert pg.evaluate("!headers().Authorization && !localStorage.getItem('llm_apiKey')")
    pg.click("#browserKeySave")
    with pg.expect_navigation():
        pg.click('dialog.alert button:text-is("Save and reload")')
    ready(pg)
    setting(pg, "account")
    pg.wait_for_selector("#account:has-text('Signed in as reader')")
    assert pg.is_hidden("#connectBtn") and pg.is_hidden("#toolsBtn")
    pg.click("#accountAdvanced summary")
    assert pg.input_value("#apiKey") == ""
    assert pg.evaluate("headers().Authorization") == "Bearer " + key
    pg.click("#browserKeyClear")
    with pg.expect_navigation():
        pg.click('dialog.alert button:text-is("Clear and reload")')
    ready(pg)
    setting(pg, "account")
    pg.wait_for_selector("#connectBtn")
    assert pg.evaluate("localStorage.getItem('llm_apiKey')") is None
    assert len(s.get("/api/keys").json()["keys"]) == 1 and not pg.errors


def test_revoked_browser_key_can_be_cleared(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.evaluate("localStorage.setItem('llm_apiKey', 'sk-local-revoked')")
    pg.reload()
    ready(pg)
    setting(pg, "account")
    pg.wait_for_selector("#browserKeyClear")
    assert pg.is_hidden("#modelsBtn2")
    pg.click("#browserKeyClear")
    with pg.expect_navigation():
        pg.click('dialog.alert button:text-is("Clear and reload")')
    ready(pg)
    setting(pg, "performance")
    pg.wait_for_selector("#perfParallel")
    assert not pg.errors


def test_users_retry_does_not_offer_stale_roles(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    setting(pg, "#usersBtn")
    pg.wait_for_selector("#userAdd")
    pg.route("**/app/v1/users", lambda r: r.fulfill(status=503, json={"detail": "Try later"}), times=1)
    pg.click("#rolesOpen")
    pg.wait_for_selector('#rolesList:has-text("Try later")')
    assert not pg.is_visible("#roleAdd")
    pg.get_by_role("button", name="Retry", exact=True).click()
    pg.click("#roleAdd")
    assert pg.is_visible("#roleForm")


def test_connect_retry_and_revoke_updates_examples(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    pg.route("**/api/keys", lambda r: r.fulfill(status=503, json={"detail": "Keys offline"}), times=1)
    setting(pg, "#connectBtn")
    pg.wait_for_selector('#cKeys:has-text("Keys offline")', timeout=3000)
    assert pg.is_disabled("#cKeyForm button")
    pg.click("#cKeys button")
    pg.fill("#cKeyName", "Example")
    pg.click("#cKeyForm button")
    pg.wait_for_selector("#cKeys .mrow")
    secret = pg.text_content("#cNewKey code")
    assert secret in pg.text_content("#cCode")
    pg.click("#cKeys button.danger")
    answer_question(pg, "Revoke")
    pg.wait_for_selector('#cKeys:has-text("No keys yet")')
    assert secret not in pg.text_content("#connect")
    assert "YOUR_API_KEY" in pg.text_content("#cCode")


def test_tools_retry_and_users_retry(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    pg.wait_for_function("myTools.length > 0")
    for path, button, box, row in [
        ("api/tools", "#toolsBtn", "#toolsList", ".trow"),
        ("app/v1/users", "#usersBtn", "#usersList", ".mrow"),
    ]:
        pg.route("**/" + path, lambda r: r.fulfill(status=503, json={"detail": "Busy"}), times=1)
        setting(pg, button)
        pg.wait_for_selector(box + ' :text-is("Busy")', timeout=5000)
        pg.click(box + " button")
        pg.wait_for_selector(box + " " + row)
        pg.click("dialog[open] .back")
    assert not pg.errors


def test_models_retry_and_identify_duplicate_names(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    models = [{"name": "model.gguf", "path": folder + "/model.gguf", "folder": folder,
               "size": 5 << 30, "active": i == 0} for i, folder in enumerate(("Alpha", "Beta"))]
    pg.route("**/api/models", lambda r: r.fulfill(json={"models": models, "downloads": [], "can_switch": True}))
    pg.route("**/api/models", lambda r: r.fulfill(status=503, json={"detail": "Server busy"}), times=1)
    setting(pg, "#modelsBtn2")
    pg.wait_for_selector('#localModels:has-text("Server busy")', timeout=3000)
    pg.click("#localModels button")
    pg.wait_for_selector("#localModels .mrow")
    assert "Beta" in pg.inner_text("#localModels")
    pg.click("#localModels .more-btn")
    pg.click(".menu button:has-text('Delete')")
    assert "Beta/model.gguf" in pg.inner_text("dialog.alert")
    answer_question(pg, "Cancel")
    assert not pg.errors


def test_model_search_latest_query_and_back(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=375)
    ready(pg)
    setting(pg, "#modelsBtn2")
    pg.evaluate("""() => {
      const original = api;
      window.searchCalls = 0;
      api = (path, opts) => {
        if (path.startsWith('/api/hf/search')) {
          searchCalls++;
          if (path.endsWith('slow')) return new Promise(resolve => {
            window.finishSlow = () => resolve({results: [{id:'old/slow', downloads:10}]});
          });
          return Promise.resolve({results: [{id:'new/fast', downloads:20}]});
        }
        if (path.startsWith('/api/hf/files')) return Promise.reject(new Error('File list offline'));
        return original(path, opts);
      };
    }""")
    for query in ("slow", "fast"):
        pg.fill("#hfQuery", query)
        pg.press("#hfQuery", "Enter")
    pg.wait_for_selector("#hfResults .mrow")
    pg.evaluate("finishSlow()")
    assert "new/fast" in pg.inner_text("#hfResults")
    pg.click("#hfResults .mrow")
    pg.wait_for_selector('#hfResults:has-text("File list offline")')
    pg.get_by_role("button", name="Back to search results").click()
    assert pg.evaluate("searchCalls") == 2
    assert pg.evaluate("document.activeElement.innerText.includes('new/fast')")
    pg.fill("#hfQuery", "")
    assert not pg.inner_text("#hfResults")
    assert not pg.errors


def test_model_download_after_cancel(browser, make_server, fake_hf, tmp_path):
    pg = page(browser, make_server("--model", "echo", "--models-dir", tmp_path / "models",
                                   env={"HF_ENDPOINT": fake_hf.url}), width=360)
    ready(pg)
    setting(pg, "#modelsBtn2")
    pg.fill("#hfQuery", "tiny")
    pg.press("#hfQuery", "Enter")
    pg.click("#hfResults .mrow:has-text('tester/Tiny-GGUF')")
    pg.uncheck("#hfResults .switch")
    if os.environ.get("SHOTS"):
        pg.screenshot(path=os.environ["SHOTS"] + "/models-phone.png", animations="disabled")
    download = pg.locator("#hfResults .mrow:has-text('Tiny-Q8_0.gguf') button")
    download.click()
    pg.click("#downloads button:has-text('Cancel')", timeout=5000)
    pg.wait_for_selector("#downloads .mrow", state="detached", timeout=5000)
    assert download.is_enabled()
    assert not pg.errors


def test_kb_pending_search_and_collection_switch(browser, make_server):
    s = make_server("--model", "echo")
    for name in ("Alpha", "Beta"):
        s.post("/api/kb/collections", json={"name": name}).raise_for_status()
    pg = page(browser, s, width=360)
    ready(pg)
    setting(pg, "#kbBtn")
    pg.wait_for_selector("#kbQuery")
    pg.evaluate("""() => {
      const original = api;
      api = (path, opts) => {
        if (path !== '/v1/kb/search') return original(path, opts);
        return new Promise(resolve => {
          window.finishSearch = () => resolve({results:[{doc_id:'a', name:'Alpha.txt', text:'first'}]});
        });
      };
    }""")
    pg.fill("#kbQuery", "first")
    pg.press("#kbQuery", "Enter")
    pg.select_option("#kbColl", "Beta")
    pg.evaluate("finishSearch()")
    assert not pg.inner_text("#kbFound")
    assert pg.input_value("#kbQuery") == ""
    pg.fill("#kbQuery", "another")
    pg.press("#kbQuery", "Enter")
    pg.fill("#kbQuery", "")
    pg.evaluate("finishSearch()")
    assert not pg.inner_text("#kbFound")
    assert not pg.errors


def test_kb_retry_and_no_old_file_actions(browser, make_server):
    s = make_server("--model", "echo")
    for name in ("Alpha", "Beta"):
        s.post("/api/kb/collections", json={"name": name}).raise_for_status()
    s.post("/api/kb/upload", data={"collection": "Alpha"}, files={"files": ("Alpha.txt", b"test")}).raise_for_status()
    wait_indexed(s)
    pg = page(browser, s)
    ready(pg)
    pg.route("**/app/v1/kb", lambda r: r.fulfill(status=503, json={"detail": "Server busy"}), times=1)
    setting(pg, "#kbBtn")
    pg.wait_for_selector('#kbDocs:has-text("Server busy")', timeout=3000)
    assert pg.is_hidden("#kbDelColl")
    pg.click("#kbDocs button")
    pg.wait_for_selector('#kbDocs .mrow:has-text("Alpha.txt")')
    held = []
    pg.route("**/app/v1/kb", lambda r: held.append(r))
    with pg.expect_request("**/app/v1/kb"):
        pg.select_option("#kbColl", "Beta")
    assert not pg.locator("#kbDocs .mrow").count()
    assert not pg.is_visible("#kbSettings")
    held[0].continue_()
    pg.wait_for_selector('#kbDocs:has-text("No files")')
    assert pg.input_value("#kbColl") == "Beta"
    assert not pg.errors


def test_kb_upload_feedback_and_docs_selection(browser, make_server):
    s = make_server("--model", "echo")
    s.post("/api/kb/collections", json={"name": "Work"}).raise_for_status()
    pg = page(browser, s, width=360)
    ready(pg)
    setting(pg, "#kbBtn")
    pg.wait_for_selector("#kbDrop")
    held = []
    pg.route("**/app/v1/kb/upload", lambda r: held.append(r))
    with pg.expect_request("**/app/v1/kb/upload"):
        pg.set_input_files("#kbFiles", {"name": "rules.txt", "mimeType": "text/plain", "buffer": b"Rules"})
    assert pg.is_disabled("#kbDrop") and pg.is_disabled("#kbDelColl")
    held[0].continue_()
    pg.wait_for_selector('#kbDocs .mrow:has-text("rules.txt")')
    assert pg.is_enabled("#kbDrop") and pg.is_enabled("#kbDelColl")
    pg.click("#kbClose")
    pg.click("#docs")
    collection = pg.locator("#docsPop .cols input")
    collection.uncheck()
    pg.check("#docsPop .switch")
    assert collection.is_checked()
    assert not pg.errors


def test_failed_model_load_can_be_retried(browser, make_server):
    pg = page(browser, make_server("--model", "echo"), width=360)
    ready(pg)
    activated = []
    model = {"name": "Start.gguf", "path": "Start.gguf", "folder": ".", "active": True, "size": 1 << 30}

    def activate(route):
        activated.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})

    pg.route("**/api/models", lambda r: r.fulfill(json={"models": [model], "downloads": [],
                                                        "status": "ok" if activated else "error", "can_switch": True}))
    pg.route("**/api/models/activate", activate)
    setting(pg, "#modelsBtn2")
    pg.wait_for_selector("#localModels .badge")
    assert "in use" not in pg.inner_text("#localModels")
    pg.click("#localModels button:has-text('Retry')")
    pg.wait_for_selector('#localModels .badge:text-is("in use")')
    assert activated == [{"path": "Start.gguf"}]
    assert not pg.errors


def test_docs_selection_after_collection_removed(browser, make_server):
    s = make_server("--model", "echo")
    for name in ("Alpha", "Beta"):
        s.post("/api/kb/collections", json={"name": name}).raise_for_status()
    pg = page(browser, s)
    ready(pg)
    pg.click("#docs")
    pg.uncheck("#docsPop .cols label:has-text('Beta') input")
    assert pg.is_checked("#docsPop .switch")
    pg.keyboard.press("Escape")
    assert pg.evaluate("document.activeElement.id") == "docs"
    s.client.delete("/api/kb/collections/Alpha").raise_for_status()
    pg.click("#docs")
    pg.wait_for_selector("#docsPop .switch")
    assert not pg.is_checked("#docsPop .switch")
    assert not pg.is_checked("#docsPop .cols input")
    assert pg.get_attribute("#docs", "aria-pressed") == "false"


def test_kb_progress_refresh_keeps_keyboard_focus(browser, make_server):
    s = make_server("--model", "echo")
    s.post("/api/kb/collections", json={"name": "Work"}).raise_for_status()
    pg = page(browser, s)
    ready(pg)
    files = [{"id": "one", "name": "One.pdf", "status": "indexing", "progress": [1, 10]},
             {"id": "two", "name": "Two.pdf", "status": "ready", "size": 20, "chunks": 1, "search": "keywords only"}]
    pg.route("**/app/v1/kb?collection=Work", lambda r: r.fulfill(json={"docs": files}))
    setting(pg, "#kbBtn")
    pg.focus("#kbDocs a[href$='/two']")
    files[0]["progress"] = [6, 10]
    pg.wait_for_selector('#kbDocs .st-busy:text("60%")', timeout=6000)
    assert pg.evaluate("document.activeElement.matches('#kbDocs a[href$=\"/two\"]')")
    assert not pg.errors


def test_web_chat_observes_full_retry_delay_and_stop(browser, make_server):
    pg = page(browser, make_server("--model", "echo"))
    ready(pg)
    delay, sent = pg.evaluate("""async () => {
      const original = window.setTimeout, stop = new AbortController();
      let delay = 0, sent = 0;
      try {
        window.setTimeout = (fn, ms) => {
          if (ms !== 2000) { delay = ms; queueMicrotask(() => stop.abort()); }
          return original(fn, ms);
        };
        const busy = async () => {
          sent++;
          return new Response("busy", {status: 503, headers: {"Retry-After": "17"}});
        };
        await sendWhenReady(busy, stop.signal, () => {});
      } catch (e) {
        if (e.name !== "AbortError") throw e;
      } finally { window.setTimeout = original; }
      return [delay, sent];
    }""")
    assert 17000 <= delay <= 18000 and sent == 1
