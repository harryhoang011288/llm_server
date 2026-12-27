"""Literal document requests must bind before any model can change the target."""
import pytest

from test_office_targets import binding, plan


@pytest.mark.parametrize("question", [
    "From the attached meeting transcript, pull together the follow-up tasks and owners.",
    "Could you give me a checklist of what everyone promised to do on the call?",
    "Đọc bản chép lời cuộc họp rồi liệt kê những việc các bạn đã hứa sẽ làm.",
    "Tổng hợp các công việc sau buổi họp, ai phụ trách và thời hạn nhé.",
])
def test_commitments(question):
    assert binding(plan(question, "Memo.txt"), "extract_action_items")["file_id"] == "source000"


@pytest.mark.parametrize("question,target", [
    ('In Board pack.docx, put “Đã duyệt” in the page footer, please.', "footer"),
    ('Change the page header in Board pack.docx to “Đã duyệt”.', "header"),
    ('In Board pack.docx, could you change the footer to read “Đã duyệt” please?', "footer"),
    ('Đổi phần đầu trang của Board pack.docx thành “Đã duyệt” giúp mình nhé.', "header"),
    ('Please update table 3, row 4, column 1 in Board pack.docx to “Đã duyệt”.', "table:3,4,1"),
    ('Trong “Board pack.docx”, sửa bảng 2, dòng 3, cột 4 thành “Đã duyệt” nhé.', "table:2,3,4"),
])
def test_word_structure(question, target):
    args = binding(plan(question, "Other.docx", "Board pack.docx"), "word_edit")
    assert (args["file_id"], args["target"], args["text"]) == ("source001", target, "Đã duyệt")


@pytest.mark.parametrize("question", [
    'In “Q2.docx”, change every instance of “June” to “Tháng 7”.',
    'Trong “Q2.docx”, đổi mọi cụm “June” thành “Tháng 7” nhé.',
])
def test_global_replacement(question):
    args = binding(plan(question, "Q1.docx", "Q2.docx"), "word_find_replace")
    assert (args["file_id"], args["find"], args["replacement"]) == ("source001", "June", "Tháng 7")


@pytest.mark.parametrize("question, text", [
    ("Thêm vào cuối hợp đồng câu: Hợp đồng có hiệu lực từ ngày ký.", "Hợp đồng có hiệu lực từ ngày ký."), ("Add this sentence at the end: The contract starts on signing.", "The contract starts on signing."),
    ('Thêm đoạn "Cảm ơn quý khách." vào cuối file', "Cảm ơn quý khách."), ('Append a paragraph at the end saying "Thank you."', "Thank you.")])
def test_text_at_the_end(question, text):
    """The 4B put a comment on the first paragraph instead."""
    args = binding(plan(question, "Contract.docx"), "word_edit")
    assert (args["target"], args.get("text")) == ("end", text)


@pytest.mark.parametrize("question", ["Add a comment at the end of the contract: check this", "Add a table at the end", "Thêm câu này vào cuối đoạn 2: Cảm ơn",
                                      "Summarize it and add your opinion at the end", "Did they write anything at the end?", "Tóm tắt rồi ghi nguồn ở cuối"])
def test_other_things_at_the_end(question):
    chat = plan(question, "Contract.docx")
    assert not chat or "word_edit" not in chat.requested or binding(chat, "word_edit").get("target") != "end"
    schema, bound = plan("Viết thêm một điều khoản bảo mật vào cuối tài liệu", "Contract.docx").spec("word_edit")
    assert bound["target"] == "end" and list(schema["function"]["parameters"]["properties"]) == ["text"]       # the model writes it


def test_the_end_of_a_document(tmp_path):
    import io
    from docx import Document
    from llmserver.office_verify import run
    from llmserver.tool_files import FileStore
    from office_tools._mcp_files import Store
    from office_tools._mcp_word import word_edit
    store, doc, out = Store(FileStore(str(tmp_path)), "owner"), Document(), io.BytesIO()
    doc.add_heading("Hợp đồng", 1)
    doc.add_paragraph("Giao hàng trong 10 ngày.").alignment = 3
    doc.save(out)
    file_id = store.files.save("owner", "A.docx", out.getvalue(), kind="upload")["id"]
    saved = run(word_edit, store, dict(file_id=file_id, text="Điều 2\nThanh toán trong 30 ngày.", paragraph=0, section="", target="end"), True)
    found = Document(io.BytesIO(store.read(saved["file_id"], {"docx"}))).paragraphs
    assert [p.text for p in found] == ["Hợp đồng", "Giao hàng trong 10 ngày.", "Điều 2", "Thanh toán trong 30 ngày."] and found[3].alignment == 3 and found[3].style.name == "Normal"


@pytest.mark.parametrize("question,source,target", [
    ("Move slide 4 to the very front of the presentation.", 4, 1),
    ("Move the fifth slide into third place, please.", 5, 3),
    ("Đưa slide 6 lên vị trí đầu tiên của bản trình chiếu nhé.", 6, 1),
    ("Chuyen slide thu 8 len vi tri thu 5.", 8, 5),
    ("In Road map.pptx, could you move the sixth slide to the second position?", 6, 2),
    ('Move slide 5 in “Road map.pptx” to position 3.', 5, 3),
    ("Move slide 2 in Road map.pptx right before slide 6, please.", 2, 5),
    ("Đưa slide thứ ba trong Road map.pptx ngay sau slide 1 giúp mình nhé.", 3, 2),
    ("Chuyen slide 3 trong Road map.pptx den vi tri 7 nhe.", 3, 7),
])
def test_slide_order(question, source, target):
    args = binding(plan(question, "Road map.pptx"), "ppt_edit_slide")
    assert (args["slide"], args["move_to"]) == (source, target)


@pytest.mark.parametrize("question", [
    'For the sixth slide, use “See slide 4” as the speaker notes.',
    'Ở slide thứ sáu, dùng câu “See slide 4” làm ghi chú.',
    'Could you put “See slide 4” in the notes for slide 6 in Workshop.pptx?',
    'Sửa ghi chú của slide 6 trong Workshop.pptx thành “See slide 4” nhé.',
])
def test_notes(question):
    args = binding(plan(question, "Workshop.pptx"), "ppt_speaker_notes")
    assert (args["slide"], args["notes"]) == (6, "See slide 4")


@pytest.mark.parametrize("question", [
    "Can you save pages 4, 2 and 3 from Budget 2026.pdf as a single PDF?",
    "Lấy trang 4, 2 và 3 của Budget 2026.pdf thành một bản PDF mới giúp mình.",
])
def test_page_export(question):
    args = binding(plan(question, "Budget 2026.pdf"), "pdf_split")
    assert args["pages"] == [4, 2, 3] and args["single_pdf"] is True


@pytest.mark.parametrize("question", [
    "Pull the text from page 6 for me.",
    "Lấy phần chữ ở trang thứ sáu nhé.",
])
def test_page_text(question):
    assert binding(plan(question, "Manual.pdf"), "pdf_read")["page_number"] == 6


@pytest.mark.parametrize("question", [
    "This is a scan. Read the Vietnamese text on page 4.",
    "Đọc văn bản tiếng Việt trên trang 4 của bản scan giúp mình.",
])
def test_ocr_language(question):
    args = binding(plan(question, "Manual.pdf"), "pdf_ocr")
    assert (args["page_number"], args["language"]) == (4, "vi")


@pytest.mark.parametrize("question,file", [
    ("Could you export the whole workbook as one PDF, with the sheets in their current order?", "Q1.xlsx"),
    ("Xuất toàn bộ bảng tính ra một bản PDF theo thứ tự các sheet hiện tại giúp mình.", "Q1.xlsx"),
    ("I need a PDF version of this presentation with one slide per page.", "Q1.pptx"),
    ("Chuyển toàn bộ bài trình chiếu sang PDF, mỗi trang một slide nhé.", "Q1.pptx"),
])
def test_whole_document(question, file):
    assert binding(plan(question, file), "file_convert")["target"] == "pdf"


@pytest.mark.parametrize("question,file", [
    ('In Draft.docx, replace “yes” with “no” in the footer only.', "Draft.docx"),
    ('Đổi chân trang thành “Mới” chỉ ở trang đầu tiên.', "Draft.docx"),
    ('Set the page header to “A” on the first page only.', "Draft.docx"),
    ('Use “Pause” as presenter notes for slide 5 if approved.', "Deck.pptx"),
    ('Thay tat ca “A” thanh “B” tru vi du.', "Draft.docx"),
    ('Replace “A” with “B” and “C” with “D”.', "Draft.docx"),
    ('Replace “A” with “B” in paragraphs 1 and 2.', "Draft.docx"),
    ('Đổi mọi cụm “A” thành “B” trong bảng 2.', "Draft.docx"),
    ("Export just page 3 of the Word document to PDF.", "Draft.docx"),
    ("Give me a PDF of Report.xlsx with just the summary.", "Report.xlsx"),
    ("In Report.xlsx, make a PDF of the last 10 records.", "Report.xlsx"),
    ("Make a PDF of the first page of Brief.docx.", "Brief.docx"),
    ("Give me a PDF of my document without the appendix.", "Brief.docx"),
    ("Give me a PDF of the presentation, leaving out the appendix.", "Brief.pptx"),
    ("Chuyển tài liệu sang PDF, bỏ qua phần phụ lục.", "Brief.docx"),
    ('Đổi tất cả "A" thành "B" trừ các ví dụ.', "Brief.docx"),
    ('Change every "A" to "B" apart from the examples.', "Brief.docx"),
    ('Please update the second paragraph to "Acme" and the third to "Beta".', "Brief.docx"),
    ('Sửa đoạn 2 và đoạn 3 thành "Mới".', "Brief.docx"),
    ("I have a list of tasks from the meeting.", "Memo.txt"),
    ("Please leave the action items alone for now.", "Memo.txt"),
    ("Did you move slide 2 to position 4?", "Talk.pptx"),
    ("Bạn đã sửa ghi chú của slide 3 chưa?", "Talk.pptx"),
    ("Export all slides except the cover as one PDF.", "Talk.pptx"),
    ("Chỉ xuất trang tính đầu tiên sang PDF.", "Data.xlsx"),
    ("Extract pages 3 and 3 as a new PDF.", "Book.pdf"),
    ("Run OCR on every page of the PDF.", "Book.pdf"),
    ("Run OCR on page 3, 5 of this PDF.", "Book.pdf"),
])
def test_no_partial_or_undelegated_calls(question, file):
    chat = plan(question, file)
    for group in chat.stages if chat else []:
        for name in group:
            if chat.tools[name].writes or name == "pdf_ocr":
                with pytest.raises(ValueError):
                    chat.spec(name)


@pytest.mark.parametrize("question", [
    "Save pages 7 and 2 as two separate PDFs, one page per file.",
    "Tách trang 7 và 2, mỗi trang một tệp.",
    "Save pages 7 and 2, each in its own PDF.",
])
def test_preserve_pdf_page_order(question):
    args = binding(plan(question, "Book.pdf"), "pdf_split")
    assert args["pages"] == [7, 2] and args["single_pdf"] is False


def test_slide_notes_in_meeting_summary_are_not_an_extra_task_export():
    chat = plan("Turn my notes from the meeting into Word minutes with decisions and tasks.", "Meeting.txt")
    assert chat.stages == [("meeting_minutes",)]


def test_ordinal_paragraph():
    args = binding(plan('Thay toàn bộ đoạn thứ hai bằng “Hẹn gặp lại.”', "Draft.docx"), "word_edit")
    assert args["paragraph"] == 2 and args["text"] == "Hẹn gặp lại."


@pytest.mark.parametrize("question", [
    "Save pages 2 and 4 as a single PDF in reverse order.",
    "Tách trang 2 và 4 thành một bản PDF theo thứ tự ngược.",
])
def test_reverse_pdf_page_order(question):
    args = binding(plan(question, "Book.pdf"), "pdf_split")
    assert args["pages"] == [4, 2] and args["single_pdf"] is True


@pytest.mark.parametrize("question", [
    'Replace the whole fifth paragraph with “Chào bạn”.',
    'Replace the 5th paragraph with “Chào bạn”.',
    'Thay toàn bộ đoạn văn thứ năm bằng “Chào bạn”.',
])
def test_paragraph_as_replacement_target(question):
    args = binding(plan(question, "Intro.docx"), "word_edit")
    assert args["paragraph"] == 5 and args["text"] == "Chào bạn"


@pytest.mark.parametrize("question,pages", [
    ("Extract page 6 followed by page 2 as a single new PDF.", [6, 2]),
    ("Tách trang 6 rồi đến trang 2 thành một PDF mới.", [6, 2]),
    ("Save the first three pages as one PDF.", [1, 2, 3]),
    ("Lưu ba trang đầu tiên ra một tệp PDF mới.", [1, 2, 3]),
])
def test_page_sequence(question, pages):
    args = binding(plan(question, "Plan.pdf"), "pdf_split")
    assert args["pages"] == pages and args["single_pdf"]
