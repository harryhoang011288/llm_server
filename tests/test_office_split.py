"""Which chat requests run Office steps and which ones normal chat answers. Requests look like the page's own."""
import json
import time
from threading import Event
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE
from llmserver import state
from llmserver.admission import estimate_tokens
from llmserver.office_chat import OfficeChat, shown_files
from llmserver.office_route import route
from llmserver.office_intent import allow_writers
from llmserver.office_mcp import operations
from llmserver.tool_files import FileStore
from test_office_chat import done
from test_office_mcp import sales, upload

PAGE = dict(server_tools=True, office_tools=True, task_plan=True, planning_mode="auto", verify_answers=True,
            max_tokens=4096)
CUT_TABLE = ("Name,City\nAna,Hue\n... (900 more rows not shown here. The whole file is attached: use the analyze_table "
             "tool for totals, averages, counts, filters and other exact answers.)")


def message(prompt, *names, text="First line.\nSecond line."):
    """A user message as the page builds it. The text of the attachments comes before the question."""
    return "".join(f'<file name="{name}">\n{text}\n</file>\n\n' for name in names) + prompt


def office_tools(*missing):
    available = {n: t for n, t in operations().items() if n not in missing}
    return SimpleNamespace(office_operations=lambda user: available)


@pytest.fixture
def decide(tmp_path, monkeypatch):
    """Return the Office steps for a request, or None when normal chat answers it."""
    store = FileStore(tmp_path)
    monkeypatch.setattr(state, "FILES", store)
    monkeypatch.setattr(state, "TOOLS", office_tools())

    def run(prompt, *names, helpers=("make_file", "analyze_table"), before=(), made=(), **kw):
        files = [store.save("u", name, b"x", kind="upload") for name in names]
        copies = [store.save("u", name, b"x", kind="made") for name in made]
        messages = [*before, {"role": "user", "content": message(prompt, *names, **kw)}]
        return OfficeChat.for_request({"id": "u"}, messages, [f["id"] for f in files + copies], True,
                                      [SimpleNamespace(name=n) for n in helpers], files)
    return run


DOCUMENT = ["Summarize this document", "What does this document say about payment?", "Who signed this document?",
            "Find spelling mistakes in this document", "How many people are named in this document?",
            "What documents are mentioned in this file?", "Tóm tắt tài liệu này", "Tài liệu này nói về gì?",
            "Tìm các điều khoản bất lợi trong tài liệu này"]
TABLE = ["Summarize this file", "Total Amount by Region", "What is the total Amount by Region?", "Top 5 products by revenue",
         "Average price by product", "Find mistakes in this file", "Tổng doanh thu theo tháng", "Tìm lỗi trong file này"]


@pytest.mark.parametrize("name, prompts", [
    ("Notes.docx", DOCUMENT), ("Notes.pdf", DOCUMENT), ("Notes.txt", DOCUMENT), ("Sales.csv", TABLE),
    ("Sales.xlsx", TABLE + ["What does this workbook show?", "Is there anything unusual in this sheet?"]),
    ("main.py", ["Find the bug in main.py", "Explain main.py", "Tìm lỗi trong main.py"]),
])
def test_questions_about_a_whole_file_are_answered_in_chat(decide, name, prompts):
    assert not [p for p in prompts if decide(p, name)]


def test_questions_without_a_file_are_answered_in_chat(decide):
    prompts = ["Search for breaking changes in Node.js 24", "Find the best table library in Vue.js",
               "Find a file manager for Linux", "List the documents needed for a passport",
               "What files does a Python package need?", "List all files in a folder with PowerShell",
               "Liệt kê các tập tin cấu hình của Nginx", "Tìm file lớn nhất trên Linux"]
    assert not [p for p in prompts if decide(p)]


@pytest.mark.parametrize("name, prompt, steps", [
    ("Notes.docx", 'Find "payment" in this document', "office_search_content"),
    ("Notes.docx", "Find the word payment in this document", "office_search_content"),
    ("Notes.docx", "Convert this document to PDF", "file_convert"),
    ("Notes.docx", "Create a PowerPoint presentation from this document", "ppt_create"),
    ("Notes.pdf", "What is on page 2 of this PDF?", "pdf_read"),
    ("Notes.pdf", "How many pages does this PDF have?", "pdf_inspect"),
    ("Sales.xlsx", "Show cells A1:B3", "excel_read"),
    ("Sales.xlsx", "What are the sheets called?", "excel_inspect"),
    ("Sales.xlsx", "File này có bao nhiêu dòng?", "excel_inspect"),
    ("Sales.xlsx", "Save the total Amount by Region as a new workbook", "excel_inspect data_aggregate"),
    ("Sales.csv", "Create a bar chart of the total Amount by Region", "data_aggregate chart_create"),
    ("", "Create a Word document about tea", "word_create"),
    ("", "Tạo file Excel theo dõi chi tiêu", "excel_create"),
    ("", "Write an email to Ana about Friday", "email_draft"),
    ("", "Show the files I uploaded", "file_list"),
    ("", "Tìm tệp hợp đồng của tôi", "file_search"),
])
def test_new_files_exact_parts_and_saved_files_use_office_steps(decide, name, prompt, steps):
    office = decide(prompt, *[name] if name else [])
    assert [group[0] for group in office.stages] == steps.split()


def test_office_steps_read_what_the_chat_does_not_show(decide):
    assert decide("Summarize this document", "Long.pdf", text="First page\n[Preview only]")
    assert decide("Find Ana in this file", "Names.csv", text=CUT_TABLE)
    # A total needs every row, so it depends on analyze_table.
    assert decide("Total Amount by City", "Names.csv", text=CUT_TABLE) is None
    assert decide("Total Amount by City", "Names.csv", text=CUT_TABLE, helpers=["make_file"])


def test_file_text_without_an_end_is_read_quickly():
    text = '<file name="a.csv">\n' * 15_000
    start = time.perf_counter()
    assert shown_files([{"role": "user", "content": text}]) == {}
    assert time.perf_counter() - start < 3      # 17 seconds with one pattern for the whole file


def test_office_steps_read_the_files_made_in_the_chat(decide):
    """Their text is not in the conversation, also when a copy has the name of its original."""
    assert decide("Summarize Notes.docx", "Notes.docx", made=["Report.docx"]) is None
    assert decide("Summarize Report.docx", "Notes.docx", made=["Report.docx"])
    assert decide("What does the document say now?", "Notes.docx", made=["Notes.docx"])
    assert decide("How many pages are in the latest PDF?", "Notes.docx", made=["Notes.pdf"])


def test_normal_chat_replaces_only_the_steps_it_can_do(decide, monkeypatch):
    monkeypatch.setattr(state, "TOOLS", office_tools("word_create", "pdf_merge", "office_search_content"))
    assert decide("Create a Word document about tea") is None
    assert decide('Find "tea" in this document', "Notes.docx") is None
    assert decide("Create a Word document about tea", helpers=[]).blocked
    assert decide("Merge these PDF files", "A.pdf", "B.pdf").blocked


@pytest.mark.parametrize("missing, name, prompt, left", [
    ("excel_read", "Book.xlsx", "Read this memo", {"excel_inspect", "data_profile"}),
    ("data_profile", "Book.xlsx", "Đọc tài liệu này", {"excel_inspect", "excel_read"}),
    ("pdf_inspect", "Contract.pdf", "What is in this workbook?", {"pdf_read"}),
])
def test_a_tool_that_is_switched_off_leaves_the_others(decide, monkeypatch, missing, name, prompt, left):
    """Some questions can go to one of several steps. One that this member may not use is only left out."""
    monkeypatch.setattr(state, "TOOLS", office_tools(missing))
    chat = decide(prompt, made=[name])
    assert not chat.blocked and {op for group in chat.stages for op in group} == left


@pytest.mark.parametrize("prompt", [
    "Write a Python function to validate an email address", "write a python script that exports a list to excel",
    "Write a VBA macro for excel that sorts column A", "Give me the excel shortcut for inserting a row",
    "Give me ideas for a presentation about dogs", "Write a poem about slides", "Draft a tweet about our email campaign",
    "Write a review of Microsoft Word", "Compose an email subject line", "Prepare an email marketing strategy",
    "viết hàm python kiểm tra địa chỉ email", "tạo hàm excel tính tổng", "Viết câu chuyện về một file excel",
])
def test_code_and_short_texts_are_not_files(prompt):
    assert not route(prompt.casefold(), set())


@pytest.mark.parametrize("prompt, step", [
    ("Create a Word document titled Class rules", "word_create"), ("Write a Word report on code quality", "word_create"),
    ("Write a letter in Word to my landlord", "word_create"), ("Create an Excel tracker for app bugs", "excel_create"),
    ("Give me a spreadsheet of expenses", "excel_create"), ("Make a slide deck with three ideas for growth", "ppt_create"),
    ("Tạo bảng tính Excel công thức nấu ăn", "excel_create"), ("Soạn giúp tôi một email xin nghỉ phép", "email_draft"),
    ("Draft a reply to this email", "email_draft"), ("Draft a reply confirming the date to that email", "email_draft"),
    ("Draft an email reply confirming that samples ship Friday", "email_draft"),
])
def test_requested_files_still_get_their_step(prompt, step):
    assert route(prompt.casefold(), set()) == [(step,)]


@pytest.mark.parametrize("prompt", [
    "Create an Excel budget for my wedding. Don't include the honeymoon.",
    "Create a Word invitation for the party on Friday. Please do not mention gifts.",
    "Create an Excel shopping list so that I don't forget anything.", "Can you turn this into a file I can download?",
    "Could you put that in a document for me?", "Explain photosynthesis and put it in a Word file",
    "Soạn file Word thông báo nghỉ lễ, không cần ghi số điện thoại.", "Bạn có thể lưu nội dung này thành file cho tôi không?",
])
def test_file_tools_stay_when_a_file_is_wanted(prompt):
    assert allow_writers(prompt.casefold())


@pytest.mark.parametrize("prompt", [
    "Do not create a Word document.", "Just tell me the total. No file needed, don't make a report.",
    "How do I create an Excel file?", "Explain how to merge PDFs", "What does this document say about payment?",
    "Create a Word report. Never mind.", "Đừng tạo file.", "Đừng lưu gì cả", "Hướng dẫn tạo bảng tính.",
])
def test_file_tools_are_hidden_when_no_file_is_wanted(prompt):
    assert not allow_writers(prompt.casefold())


class Writer:
    """A model that makes one tool call. Keeps the messages it was shown."""

    def __init__(self, ctx=8192, **args):
        self.ctx, self.args = ctx, args

    def stream(self, messages, cancel, tools, **opts):
        self.messages = messages
        yield {"tool_calls": [{"function": {"name": tools[0]["function"]["name"], "arguments": json.dumps(self.args)}}]}


def shown_to(writer, office, messages, **opts):
    office.select(writer, messages, Event(), office.stages[0], opts, lambda usage: None, planned=True)
    return writer.messages


WORD = dict(title="Notes", content="The party is on Friday.")
EMAIL = dict(subject="Update", body="Please reply by Friday.")


@pytest.mark.parametrize("prompt, fact, args", [
    ("Yesterday we sold 20 laptops and 5 printers. Create a Word report about these sales.", "20 laptops", WORD),
    ("We will open a new shop in Hue on 5 March. Create a Word invitation letter as a Word document.", "Hue on 5 March", WORD),
    ("Our supplier increased prices by 12 percent last month. Draft an email asking for a discount.", "12 percent", EMAIL),
    ("Cuộc họp đã được dời sang thứ Sáu lúc 15 giờ tại phòng 204. Soạn email báo cho cả nhóm.", "phòng 204", EMAIL),
])
def test_the_model_sees_the_facts_before_the_request(decide, prompt, fact, args):
    seen = shown_to(Writer(**args), decide(prompt), [{"role": "user", "content": prompt}])
    assert fact in seen[-1]["content"]


def test_the_model_writes_from_the_conversation_and_the_whole_file(decide):
    before = [{"role": "user", "content": "Our mascot is a green otter."}, {"role": "assistant", "content": "Noted."}]
    text = "\n".join(f"Paragraph {n} about safety." for n in range(400)) + "\nThe last rule is patience."
    prompt = "Create a Word document that explains this to children."
    messages = [{"role": "system", "content": "Answer in a friendly tone."}, *before,
                {"role": "user", "content": message(prompt, "Rules.docx", text=text)}]
    office = decide(prompt, "Rules.docx", before=messages[:-1], text=text)
    system, *turns, last = shown_to(Writer(**WORD), office, messages)
    assert "friendly tone" in system["content"] and turns == before
    assert "The last rule is patience." in last["content"] and prompt in last["content"]


@pytest.mark.parametrize("line", ["word ", "25.000 "])
def test_long_conversations_are_cut_before_the_request(decide, line):
    """Old turns go first, then the end of the attached text. Pictures and the request stay."""
    prompt = "Create a Word document from these notes."
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    content = [{"type": "text", "text": message(prompt, "Long.txt", text=line * 6000)}, picture]
    messages = [{"role": "user", "content": "old " * 900}, {"role": "assistant", "content": "Fine."},
                {"role": "user", "content": content}]
    office = decide(prompt, "Long.txt", before=messages[:-1], text=line * 6000)
    seen = shown_to(Writer(**WORD), office, messages)
    assert [m["role"] for m in seen] == ["system", "user"]
    text = seen[-1]["content"][0]["text"]
    assert "[Preview only]\n</file>\n\n" + prompt in text and picture in seen[-1]["content"]
    assert 5000 < estimate_tokens(seen, {}) < 8192
    assert messages[-1]["content"] is content and "[Preview only]" not in content[0]["text"]


def test_page_requests_keep_the_tools_they_need(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    book = upload(server, "Sales.xlsx", sales())

    def offered(prompt, **opts):
        before = len(server.engine_requests())
        text, _ = server.stream(prompt, **PAGE, **opts)
        assert text
        return {tool for r in server.engine_requests()[before:] for tool in r["tools"]}

    attached = dict(office_file_ids=[book], file_ids=[book])
    assert "make_file" in offered("Can you turn this into a file I can download?", office_file_ids=[], file_ids=[])
    for prompt in ("Which product is the most profitable?", "What is the total Revenue by Department?",
                   "Doanh thu tháng nào cao nhất?"):
        tools = offered(message(prompt, "Sales.xlsx"), **attached)
        assert "analyze_table" in tools and "make_file" not in tools
    # "Node.js" looks like a file name. It is one only if the chat has files.
    assert "web_search" in offered("What is new in Node.js 24?", web_search=True, office_file_ids=[], file_ids=[])
    assert "web_search" not in offered(message("What is new in Sales.xlsx?", "Sales.xlsx"), web_search=True, **attached)


@pytest.mark.parametrize("plan", [{}, {"planning_mode": "standard", "plan_checkpoint": True}], ids=["auto", "planned"])
def test_normal_chat_answers_after_a_failed_step(make_server, plan):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    # The column with the remarks has no name. Only analyze_table reads such a file.
    text = "Region,Amount,\nNorth,5,\nSouth,7,late\nNorth,2,"
    source = upload(server, "Sales.csv", text.encode())
    prompt = message('Save the total Amount by Region. tool:query_data {"group_by":"Region","column":"Amount"} '
                     'tool:analyze_table {"operation":"group","column":"Amount","by":"Region"}',
                     "Sales.csv", text=text)
    answer, events = server.stream(prompt, office_file_ids=[source], file_ids=[source], **{**PAGE, **plan})
    assert "answer is here" in answer and "Office" not in answer, (answer, events)
    assert [e["tool"] for e in done(events)] == ["analyze_table"]
    results = [r["tool_text"] for r in server.engine_requests() if r["tool_text"]]
    assert any("North" in r and "7" in r for r in results)
    # The tokens of the failed step still count.
    calls = [r for r in server.engine_requests() if r["tool_choice"] == "required"]
    usage = [e["usage"] for e in events if e.get("usage")][-1]
    assert calls and usage["completion_tokens"] > 10 * len(calls)
