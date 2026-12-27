"""Requests the Office rules do not know: the model picks one action from a short menu and fills in its fields."""
import io
import json
from threading import Event
from types import SimpleNamespace

import pytest
from docx import Document
from openpyxl import load_workbook

from llmserver import office_menu, state
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_mcp import operations
from llmserver.tool_files import FileStore
from llmserver.tool_routing import _latest
from office_requests import REQUESTS
from test_office_mcp import sales

ALL = operations()


def reached(prompt, types, attached=True):
    """The operations a request can lead to: by the rules, or else through the menu."""
    ruled = {n for stage in route(_latest([{"role": "user", "content": prompt}]), set(types), set(types)) or [] for n in stage}
    if not types or any(ALL[n].writes for n in ruled) or not office_menu.wants_change(prompt, bool(ruled), attached):
        return ruled, set()
    files = [{"name": f"File {i}.{t}"} for i, t in enumerate(types)]
    return ruled, {action.op for action in office_menu.offered(files, ALL).values()}


@pytest.mark.parametrize("language", REQUESTS)
def test_everyday_requests_reach_an_action_that_fits(language):
    missed = []
    for prompt, types, accepted in REQUESTS[language]:
        ruled, menu = reached(prompt, types.split())
        if not (ruled & accepted or menu & accepted or not ruled and "" in accepted):
            missed.append((prompt, ruled, menu))
    assert not missed


@pytest.mark.parametrize("prompt", [
    "Which customer spent the most?", "What does this file say?", "How do I sort by date in Excel?", "Total revenue by region",
    "Summarize this document", "Explain the numbers in this sheet", "thanks", "ok cảm ơn bạn", "Tài liệu này nói về gì?",
    "Doanh thu Hà Nội là bao nhiêu?", "khach nao mua nhieu nhat", "Tổng doanh thu theo tháng", "Should I remove the empty rows?",
    "What happens if I delete column B?", "Don't change the file", "Đừng sửa file", "Create a copy. Never mind.",
    "Có nên xoá cột này không?", "Tìm lỗi trong file này",
])
def test_questions_never_ask_the_model_for_an_action(prompt):
    assert not office_menu.wants_change(prompt, attached=True)


def test_words_are_told_apart_by_their_accents():
    assert office_menu.wants_change("Nối hai file này") and not office_menu.wants_change("Tài liệu nói về đối tác")
    assert office_menu.wants_change("doi ten sheet 2") and not office_menu.wants_change("I want to know more")


def test_not_showing_something_is_a_change():
    for prompt in ("Please don't show the Status column", "Đừng hiện cột Status", "Cột chi phí không cần hiện ra"):
        assert office_menu.wants_change(prompt)


def test_later_messages_must_name_a_part_of_the_file():
    """The file came with an earlier message. The chat may have moved on."""
    for prompt in ("Now hide the cost column", "sort by date", "xoa cac dong trung", "Đổi tên sheet thứ hai", "add a row with the total"):
        assert office_menu.wants_change(prompt)
    for prompt in ("Write a Python function to validate an email address", "Change the tone, more formal", "Translate that into French",
                   "Add two more ideas", "Remove the second point", "Sửa lại câu trả lời cho ngắn hơn", "Make it shorter"):
        assert not office_menu.wants_change(prompt)


def test_the_menu_fits_the_files_and_the_account():
    xlsx, docx, pdf = ({"name": "A." + e} for e in ("xlsx", "docx", "pdf"))
    assert {"sort_rows", "hide_columns", "zip_files"} <= office_menu.offered([xlsx], ALL).keys()
    assert "sort_rows" not in office_menu.offered([docx], ALL)
    assert "join_pdfs" not in office_menu.offered([pdf], ALL) and "join_pdfs" in office_menu.offered([pdf, pdf], ALL)
    allowed = {n: t for n, t in ALL.items() if n != "excel_batch"}
    assert "sort_rows" not in office_menu.offered([xlsx], allowed)


class Model:
    """Answers the menu with `action`, then the fields. Keeps what it was asked."""
    ctx = 8192

    def __init__(self, action, **fields):
        self.action, self.fields, self.asked = action, fields, []

    def stream(self, messages, cancel, tools, **options):
        self.asked.append((messages, tools[0]["function"]))
        name = tools[0]["function"]["name"]
        args = {"action": self.action} if name == "choose_action" else {
            k: v for k, v in self.fields.items() if k in tools[0]["function"]["parameters"]["properties"]}
        yield {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}
        yield {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    from llmserver.office_worker import OfficeWorker
    store = FileStore(str(tmp_path_factory.mktemp("files")))
    running = OfficeWorker(0, store)
    running.start()
    yield store, running
    running.close()


@pytest.fixture
def ask(worker, monkeypatch):
    """Run one request as the chat does. Returns (events, new files), or None when normal chat answers it."""
    store, running = worker
    monkeypatch.setattr(state, "FILES", store)
    monkeypatch.setattr(state, "OFFICE_WORKER", running)
    monkeypatch.setattr(state, "TOOLS", SimpleNamespace(office_operations=lambda user: dict(ALL)))

    def run(prompt, model, *uploads):
        files = [store.save("u", name, data, kind="upload") for name, data in uploads]
        text = "".join(f'<file name="{name}">\nText.\n</file>\n\n' for name, _ in uploads) + prompt
        messages = [{"role": "user", "content": text}]
        office = OfficeChat.for_request({"id": "u"}, messages, [f["id"] for f in files], False, [], files)
        if not office:
            return None
        spent = {}

        def add(total, piece):
            for key, value in piece.get("usage", {}).items():
                total[key] = spent[key] = total.get(key, 0) + value
        steps, events = office.stream(model, messages, Event(), None, {"max_tokens": 500}, add), []
        while True:
            try:
                events.append(next(steps))
            except StopIteration as end:
                handed_over = end.value is not None
                break
        made = [f for e in events if isinstance(e, dict) for f in e.get("search", {}).get("files", [])]
        return SimpleNamespace(text="".join(e for e in events if isinstance(e, str)), files=made, spent=spent, chat=handed_over)
    return run


def book(store, made):
    with open(store.get("u", made["id"])["path"], "rb") as file:
        return load_workbook(io.BytesIO(file.read()))


@pytest.mark.parametrize("name,data", [("Sales.xlsx", None), ("Sales.csv", b"Department,Revenue\nNorth,10\nSouth,20\nNorth,30\n")])
@pytest.mark.parametrize("prompt", ["Remove the North orders and save the others to Excel", "Exclude anything from North and export to Excel", "Bỏ các đơn North rồi lưu ra Excel"])
def test_rows_that_should_go_are_not_the_ones_that_stay(ask, worker, name, data, prompt):
    """The rules know no column here. The model had to type the remaining rows into a new workbook, or to turn the comparison round itself."""
    from openpyxl import Workbook
    if not data:
        book_, made = Workbook(), io.BytesIO()
        for row in (["Department", "Revenue"], ["North", 10], ["South", 20], ["North", 30]):
            book_.active.append(row)
        book_.save(made)
        data = made.getvalue()
    model = Model("drop_rows", conditions=[dict(column="Department", comparison="equal", value="North")])
    done = ask(prompt, model, (name, data))
    assert [[str(v) for v in row] for row in book(worker[0], done.files[0]).active.values] == [["Department", "Revenue"], ["South", "20"]]
    assert "drop_rows: remove or leave out" in model.asked[0][0][0]["content"] and "Department is North" in done.text


@pytest.mark.parametrize("prompt", ["Export the unpaid orders to Excel", "Save only the orders from the north to a new Excel file", "Xuất các đơn chưa thanh toán ra Excel",
                                    "Lưu 2 đơn lớn nhất ra file Excel mới"])
def test_rows_of_an_attached_table_are_picked_and_not_typed_again(prompt):
    ruled, menu = reached(prompt, ["xlsx"])
    assert "excel_create" not in ruled and "data_filter" in ruled | menu
    assert reached("Create an Excel file with the columns Name and Total and 3 rows", ["xlsx"])[0] == {"excel_create"}


def test_several_conditions_are_never_half_done(ask, worker):
    from openpyxl import Workbook
    book_, made = Workbook(), io.BytesIO()
    table = [["City", "Status", "Amount"], ["Huế", "Paid", 9], ["Huế", "Unpaid", 6_000_000], ["Vinh", "Unpaid", 7_000_000], ["Huế", "Unpaid", 5]]
    for row in table:
        book_.active.append(row)
    book_.save(made)
    text = '<file name="Orders.xlsx">\n## Sheet: Sheet\n' + "\n".join("\t".join(map(str, row)) for row in table) + "\n</file>\n\n"
    where = lambda column, comparison, value: dict(column=column, comparison=comparison, value=value)
    done = ask(text + "Export the unpaid orders over 5 million from Huế to Excel", Model("none"), ("Orders.xlsx", made.getvalue()))
    assert [list(row) for row in book(worker[0], done.files[0]).active.values] == [table[0], table[2]]
    assert done.text.endswith("Kept the rows where Status is Unpaid and Amount is over 5000000 and City is Huế.")
    prompt = text + "Export the unpaid orders over 5 million from Huế to Excel for Mai"        # nobody in the table: the model has a look
    good = Model("none", conditions=[where("Status", "equal", "Unpaid"), where("City", "equal", "Huế"), where("Amount", "greater", "5 million")])
    done = ask(prompt, good, ("Orders.xlsx", made.getvalue()))
    assert [list(row) for row in book(worker[0], done.files[0]).active.values] == [table[0], table[2]] and "City is Huế" in done.text
    either = Model("none", conditions=[where("Status", "equal", "Unpaid"), where("Amount", "greater", "5 million")])
    assert not ask(prompt.replace("over 5 million from Huế", "or those over 5 million"), either, ("Orders.xlsx", made.getvalue())).files and "one or the other" in str(either.asked[-1])
    for part in (where("Amount", "greater", "5000000"), where("Status", "equal", "Unpaid")):
        half = Model("none", conditions=[part])
        assert not ask(prompt, half, ("Orders.xlsx", made.getvalue())).files and "Give one condition for each part" in str(half.asked[-1])
    half = Model("none", conditions=[where("Status", "equal", "Unpaid")])       # with no amount, too
    assert not ask(text + "Export the unpaid orders from Huế to Excel for Mai", half, ("Orders.xlsx", made.getvalue())).files and "Give one condition for each part" in str(half.asked[-1])


@pytest.mark.parametrize("prompt,expected,said", [
    ("Export the paid orders to Excel sorted by Amount", [2, 7], "Kept the rows where Status is Paid, sorted by Amount, lowest first."),
    ("Sort the unpaid orders by Amount and save to Excel", [5, 9], "Kept the rows where Status is Unpaid, sorted by Amount, lowest first."),
    ("Lọc đơn ở Huế sắp xếp theo Amount giảm dần rồi lưu ra Excel", [9, 7, 5], "Kept the rows where City is Huế, sorted by Amount, highest first."),
    ("Remove the paid orders and sort by Amount, save to Excel", [5, 9], "Left out the rows where Status is Paid, sorted by Amount, lowest first."), ("Sort by Amount and save to Excel", [2, 5, 7, 9], "Created Filtered.xlsx."),
    ("Export the paid orders from Huế sorted by Amount to Excel", [7], "Kept the rows where Status is Paid and City is Huế, sorted by Amount, lowest first."),
    ("Export the orders from Huế or Vinh over 4 except the unpaid ones to Excel", [7], "Kept the rows where City is Huế or Vinh and Amount is over 4 and Status isn't Unpaid."),
    ("Export the paid orders sorted by Amount for Mai to Excel", [2, 7], "Kept the rows where Status is Paid."),
    ("Export the paid orders from Huế sorted by Amount for Mai to Excel", None, "Ask for this in two steps: first the rows to keep, then their order."),
    ("Filter the rows where Amount is over 5 and calculate the total, save to Excel", None, "Ask for this in two steps: first the rows to keep, then their total."),
    ("Export the paid orders to PDF", None, "Ask for this in two steps: first save the rows you want"), ("Draw a chart of the paid orders in Excel", None, "Ask for this in two steps: first save the rows you want")])
def test_the_rows_of_a_sorted_file_a_chart_or_a_pdf(ask, worker, prompt, expected, said):
    """"Export the paid orders sorted by Amount" saved the unpaid ones as well, and a chart showed them too."""
    from openpyxl import Workbook
    book_, made = Workbook(), io.BytesIO()
    table = [["City", "Status", "Amount"], ["Huế", "Unpaid", 9], ["Huế", "Paid", 7], ["Vinh", "Paid", 2], ["Huế", "Unpaid", 5]]
    for row in table:
        book_.active.append(row)
    book_.save(made)
    text = '<file name="Orders.xlsx">\n## Sheet: Sheet\n' + "\n".join("\t".join(map(str, row)) for row in table) + "\n</file>\n\n"
    done = ask(text + prompt, Model("none", sort_by="Amount"), ("Orders.xlsx", made.getvalue()))
    assert said in done.text and [row[2] for f in done.files for row in book(worker[0], f).active.iter_rows(min_row=2, values_only=True)] == (expected or [])


def test_a_chart_of_everything_needs_no_other_file():
    table = [("a.xlsx", "## Sheet: S\nCity\tStatus\tTotal\nHuế\tPaid\t5\nVinh\tUnpaid\t6\nTotal\t\t11")]
    for prompt in ("Draw a chart of Total by City in Excel", "Create an Excel file with a chart of Total for Paid and Unpaid", "Convert a.xlsx to PDF"):
        messages = [{"role": "user", "content": f'<file name="a.xlsx">\n{table[0][1]}\n</file>\n\n{prompt}'}]
        assert not OfficeChat.from_inputs(messages, ALL, [dict(id="a.xlsx", name="a.xlsx", preview=table[0][1])], False).unclear


def test_a_rank_needs_a_word_for_it():
    """Asked for the orders over 5 million, the 4B saved the 100 largest."""
    for prompt, offered in (("Lấy các đơn trên 5 triệu lưu ra file Excel", False), ("Lấy 5 đơn lớn nhất lưu ra file Excel", True), ("Save the top 3 orders as Excel", True)):
        assert ("top_rows" in office_menu.offered([{"name": "Orders.xlsx"}], ALL, prompt)) == offered


@pytest.mark.parametrize("prompt", ["Give me a file with the 2 lowest Revenue", "Cho tôi file 2 dòng có Revenue thấp nhất, kèm lời khuyên"])
def test_a_request_without_a_rule_is_not_refused(worker, monkeypatch, prompt):
    """The answer was "Specify the exact Excel action and target", though the chat has tools for it."""
    store = worker[0]
    monkeypatch.setattr(state, "FILES", store)
    monkeypatch.setattr(state, "TOOLS", SimpleNamespace(office_operations=lambda user: dict(ALL)))
    file = store.save("u", "Sales.xlsx", sales(), kind="upload")
    messages = [{"role": "user", "content": f'<file name="Sales.xlsx">\n## Sheet: S\nDepartment\tRevenue\nDesign\t900\n</file>\n\n{prompt}'}]
    office = OfficeChat.for_request({"id": "u"}, messages, [file["id"]], False, [SimpleNamespace(name="analyze_table"), SimpleNamespace(name="make_file")], [file])
    if office:
        steps, said = office.stream(Model("none"), messages, Event(), None, {"max_tokens": 500}, lambda total, piece: None), []
        with pytest.raises(StopIteration) as end:
            while True:
                said.append(next(steps))
        assert end.value.value is not None and not [e for e in said if isinstance(e, str)]      # normal chat goes on


@pytest.mark.parametrize("prompt", [
    "Bỏ các đơn đã hủy rồi lưu ra Excel", "Lọc các dòng có Trạng thái là Đã hủy và lưu ra Excel", "Xuất các đơn bị huỷ ra Excel", "Lọc các đơn hủy ra Excel",
    "Lọc các đơn chưa được giao và lưu ra Excel", "Xuất các đơn hàng North chưa được thanh toán ra Excel", "Xuất danh sách hóa đơn chưa xuất ra Excel",
    "Lọc các khách không được giảm giá ra file mới", "Export the orders that are not yet paid to Excel", "Export the rows that do not have a phone number to Excel",
    "Save the customers who did not pay to a new Excel file", "Remove the customers who don't have an email and save to Excel", "Delete the customers who never ordered and save to Excel",
    "Export the orders on hold to Excel", "Filter the rows where Status is On hold and save to Excel", "Remove the orders that we already exported and save to Excel",
    "Export the customers who no longer need support to Excel", "Lọc các đơn chờ xác nhận và lưu ra Excel", "Lọc các khách đã yêu cầu hoàn tiền và lưu ra Excel", "Lọc các đơn tạm dừng ra Excel"])
def test_what_rows_are_like_is_no_refusal(prompt):
    """"Cancelled", "not paid" and "chưa được giao" stood for "never mind", and nothing happened."""
    from llmserver.office_intent import allow_writers
    from llmserver.tool_routing import _latest
    text = _latest([{"role": "user", "content": prompt}])
    assert office_menu.wants_change(text, attached=True) and allow_writers(text)


@pytest.mark.parametrize("prompt", [
    "Hủy yêu cầu này", "Tôi đã hủy yêu cầu đó", "Xuất ra Excel. À thôi, hủy nhé", "Lọc đơn North ra Excel nhưng chưa cần làm ngay", "Đơn hàng này chưa cần xuất",
    "Đừng xuất các đơn đã hủy", "Các tệp không được mở", "Khóa các dòng không được sửa", "Don't export the orders yet", "Do not export the orders that were not paid",
    "Don't touch the file that should not be changed", "Cancel the export of the unpaid orders",
    "Put this on hold", "We already exported this file", "Việc này đang chờ duyệt, để sau nhé", "Chờ xác nhận rồi hãy xuất ra Excel"])
def test_a_refusal_about_rows_stays_one(prompt):
    from llmserver.tool_routing import _latest
    assert not office_menu.wants_change(_latest([{"role": "user", "content": prompt}]), attached=True)


@pytest.mark.parametrize("prompt, gone", [
    ("Filter out the cancelled orders and save to Excel", "keep_rows"), ("Remove the cancelled orders and save the others", "keep_rows"), ("Bỏ các đơn đã hủy rồi lưu ra Excel", "keep_rows"),
    ("Export the unpaid orders to Excel", "drop_rows"), ("Xuất các đơn ở Huế ra Excel", "drop_rows"), ("Remove everything except the paid orders", ""), ("Xóa hết, chỉ giữ các đơn đã thanh toán", "")])
def test_the_menu_does_not_offer_the_opposite(prompt, gone):
    """Asked to filter out the cancelled orders, the 4B saved these alone."""
    menu = office_menu.offered([{"name": "Orders.xlsx"}], ALL, prompt)
    assert {"keep_rows", "drop_rows"} - menu.keys() == ({gone} if gone else set())


@pytest.mark.parametrize("down, kept", [(True, ["1799.9", "1700"]), (False, ["100.1", "650"])])
def test_only_the_highest_or_lowest_rows(ask, worker, down, kept):
    done = ask("Lưu 2 dòng có doanh thu cao nhất ra file Excel mới" if down else "Save the 2 rows with the lowest sales as a new Excel file",
               Model("top_rows", column="Revenue", descending=down, count=2), ("Sales.xlsx", sales()))
    assert [str(c.value) for c in book(worker[0], done.files[0]).active["B"]] == ["Revenue", *kept]


def test_the_model_sorts_with_the_real_headers(ask, worker):
    model = Model("sort_rows", column="Revenue")
    done = ask("Biggest revenue goes first", model, ("Sales.xlsx", sales()))
    column = model.asked[1][1]["parameters"]["properties"]["column"]
    assert column["enum"] == ["Department", "Revenue"]
    hide = office_menu.spec(office_menu.ACTIONS["hide_columns"], [{"sheet": "S", "columns": 2, "first_30_headers": ["Name", ""]}])[0]
    assert hide["properties"]["columns"]["items"]["enum"] == ["Name", "A", "B"]
    sheet = book(worker[0], done.files[0]).active
    assert [c.value for c in sheet["B"]] == ["Revenue", 1799.9, 1700, 1200, 900, 870, 650, 100.1]
    assert "Sorted 7 rows by Revenue" in done.text and done.spent["prompt_tokens"] == 20


@pytest.mark.parametrize("prompt, action, fields, check", [
    ("tô đỏ những ô lớn hơn 1000", "color_cells", dict(column="Revenue", comparison="greater", value="1000", color="red"),
     lambda s: [c.row for c in s["B"] if c.fill.fgColor.rgb not in ("00000000", None) and c.row > 1] == [3, 5, 6]),
    ("doi ten sheet 1 thanh Doanh thu", "rename_sheet", dict(name="Doanh thu"), lambda s: s.title == "Doanh thu"),
    ("Every Design must say Studio", "replace_value", dict(old="Design", new="Studio"),
     lambda s: [c.value for c in s["A"]].count("Studio") == 2),
    ("Nobody should see the revenue column", "hide_columns", dict(columns=["Revenue"]), lambda s: s.column_dimensions["B"].hidden),
    ("Revenue in euros please", "number_format", dict(column="Revenue", format="euro"), lambda s: "€" in s["B2"].number_format),
    ("Put Legal, 500 at the bottom", "add_row", dict(values=["Legal", "500"]),
     lambda s: [c.value for c in s[s.max_row]] == ["Legal", 500]),
])
def test_actions_change_a_copy_of_the_workbook(ask, worker, prompt, action, fields, check):
    done = ask(prompt, Model(action, **fields), ("Sales.xlsx", sales()))
    assert len(done.files) == 1, done.text
    assert check(book(worker[0], done.files[0]).active)


def test_the_answer_says_what_the_model_chose(ask):
    done = ask("Every Design must say Studio", Model("replace_value", old="Design", new="Studio"), ("Sales.xlsx", sales()))
    assert "Chosen action: replace one cell text" in done.text and "old: Design; new: Studio" in done.text


def test_the_answer_names_the_slide(ask):
    from pptx import Presentation
    deck, data = Presentation(), io.BytesIO()
    for _ in range(3):
        deck.slides.add_slide(deck.slide_layouts[1]).shapes.title.text = "Old"
    deck.save(data)
    done = ask("Tiêu đề slide 3 là Ngân sách", Model("edit_slide", title="Ngân sách"), ("Deck.pptx", data.getvalue()))
    assert "slide" in done.text and "3" in done.text and "title: Ngân sách" in done.text


@pytest.mark.parametrize("prompt, color", [
    ("to vang khach o Hue", "yellow"), ("Tô đỏ các ô Unpaid", "red"), ("Highlight the totals in green", "green"),
    ("xanh dương cho khách ở Huế", "blue"), ("Đơn đã trả thì tô xanh", None), ("Red or green, whatever fits", None),
])
def test_a_named_color_is_not_left_to_the_model(prompt, color):
    fields, bound = office_menu.spec(office_menu.ACTIONS["color_cells"], [{"sheet": "S", "columns": 1, "first_30_headers": ["A"]}], prompt)
    assert bound.get("color") == color and ("color" in fields["properties"]) == (color is None)


@pytest.mark.parametrize("prompt, down", [
    ("xep theo doanh thu giam dan", True), ("Xếp doanh thu từ thấp đến cao", False), ("Mới nhất lên đầu", True),
    ("Oldest entries first please", False), ("Sort by city", None), ("Smallest amounts at the bottom", None),
])
def test_a_named_order_is_not_left_to_the_model(prompt, down):
    assert office_menu.named_order(prompt) is down


def test_two_workbooks_need_a_name(ask):
    model = Model("sort_rows", column="Revenue", descending=True)
    done = ask("Biggest revenue goes first", model, ("Sales.xlsx", sales()), ("Old.xlsx", sales()))
    assert "Please specify one filename" in done.text and not done.files
    assert ask("Biggest revenue in Old.xlsx goes first", model, ("Sales.xlsx", sales()), ("Old.xlsx", sales())).files


def test_the_word_last_does_not_leave_out_a_pdf(ask, worker):
    from pypdf import PdfReader, PdfWriter
    data = io.BytesIO()
    with PdfWriter() as pdf:
        pdf.add_blank_page(100, 100)
        pdf.write(data)
    done = ask("Both PDFs in one file, Annex last", Model("join_pdfs"), ("Report.pdf", data.getvalue()), ("Annex.pdf", data.getvalue()))
    assert len(PdfReader(worker[0].get("u", done.files[0]["id"])["path"]).pages) == 2


def test_an_action_without_fields_needs_one_answer_from_the_model(ask, worker):
    model = Model("remove_duplicate_rows")
    done = ask("Take out the repeats", model, ("Sales.xlsx", sales()))
    assert len(model.asked) == 1 and "There are no duplicate rows." in done.text and not done.files


def test_a_word_request_uses_the_same_steps_as_the_rules(ask, worker):
    doc, data = Document(), io.BytesIO()
    doc.add_paragraph("The client pays. The client signs.")
    doc.save(data)
    done = ask("Anywhere it reads client I need customer", Model("replace_words", find="client", replacement="customer"),
               ("Contract.docx", data.getvalue()))
    with open(worker[0].get("u", done.files[0]["id"])["path"], "rb") as file:
        assert Document(io.BytesIO(file.read())).paragraphs[0].text == "The customer pays. The customer signs."


def test_normal_chat_answers_when_no_action_fits(ask):
    model = Model("none")
    done = ask("A haiku for this sheet please", model, ("Sales.xlsx", sales()))
    assert done.chat and not done.files and not done.text and len(model.asked) == 1 and done.spent["prompt_tokens"] == 10
    assert ask("What does this file say?", model, ("Sales.xlsx", sales())) is None and len(model.asked) == 1


def test_an_answer_outside_the_menu_changes_nothing(ask):
    done = ask("Merge it with nothing", Model("format_the_disk"), ("Sales.xlsx", sales()))
    assert done.chat and not done.files


def test_the_rules_come_first(ask, worker):
    model = Model("sort_rows", column="Revenue", descending=True)
    ask("Freeze the top row", model, ("Sales.xlsx", sales()))
    assert "choose_action" not in [spec["name"] for _, spec in model.asked]
