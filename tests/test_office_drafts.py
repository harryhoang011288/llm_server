"""Keep requested facts in Word bodies and reject incomplete drafts before writing."""
import asyncio
import json
from threading import Event
from unittest.mock import Mock

import pytest
from docx import Document

from llmserver import office_drafts
from llmserver.office_agent import run
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations
from llmserver.planning import PlanOptions
from test_office_mcp import download


def draft(prompt):
    messages = [{"role": "user", "content": prompt}]
    chat = OfficeChat.from_inputs(messages, operations(), [], web=False)
    assert chat.stages == [("word_create",)]
    return chat, messages


@pytest.mark.parametrize("prompt, facts", [
    ("Draft a one-page Word document for the front desk explaining the new weekend opening hours, 9 am to 3 pm.",
     ("front desk", "weekend", "9 am", "3 pm")),
    ("Soạn một tài liệu Word dài một trang cho quầy lễ tân, thông báo giờ mở cửa mới vào cuối tuần từ 9 giờ đến 15 giờ.",
     ("quầy lễ tân", "cuối tuần", "9 giờ", "15 giờ")),
    ("Write a Word notice about the clinic's weekday opening hours from 8:15 am to 6:30 pm.",
     ("clinic", "weekday", "8:15 am", "6:30 pm")),
    ("Tạo tài liệu Word về giờ mở cửa của thư viện vào các ngày trong tuần từ 8:30 đến 17:45.",
     ("thư viện mở cửa", "các ngày trong tuần", "8:30", "17:45")),
])
def test_schedule_binds_body_without_inventing_facts(prompt, facts):
    chat, messages = draft(prompt)
    backend = Mock()
    _, args, _ = chat.select(backend, messages, Event(), chat.stages[0], {}, lambda _: None, planned=True)
    backend.stream.assert_not_called()
    assert all(fact in args["content"].casefold() for fact in facts)


@pytest.mark.parametrize("extra", [
    " except Christmas", " and include the address", " starting June 4", " and from 6 pm to 8 pm",
])
def test_do_not_drop_other_requirements(extra):
    assert not office_drafts.opening_notice("Draft a Word notice about weekend opening hours from 9 am to 3 pm" + extra)


@pytest.mark.parametrize("prompt, literal", [
    ('Create a Word document with the exact body "Do not change this."', 'Do not change this.'),
    ('Viết một tài liệu Word với nội dung nguyên văn “Gặp tại phòng số 4.”', 'Gặp tại phòng số 4.'),
])
def test_exact_body_treated_as_data(prompt, literal):
    chat, _ = draft(prompt)
    spec, bound = chat.spec("word_create")
    assert bound["content"] == literal and "content" not in spec["function"]["parameters"]["properties"]


def test_word_count_is_not_a_document_request():
    for prompt in ("Write a 100 word notice", "Draft a 40-word announcement"):
        assert OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), [], False) is None


def test_heading_free_document_has_one_literal_paragraph(make_server):
    server = make_server("--model", "echo")
    for prompt, expected in [
        ('Create a Word document with just this sentence and no heading: “Meet at noon.”', "Meet at noon."),
        ('Soạn một tài liệu Word không có tiêu đề, chỉ ghi đúng câu này: “Gặp ở sảnh.”', "Gặp ở sảnh."),
    ]:
        result = asyncio.run(run(server.url, prompt))
        event, = result["events"]
        assert event["selection"] == "bound" and event["verification"]
        doc = Document(download(server, result["artifacts"][0]))
        assert [p.text for p in doc.paragraphs] == [expected]
        assert doc.paragraphs[0].style.name == "Normal"


def test_vietnamese_scheduled_training_and_how_to_are_distinct():
    draft("Soạn một tài liệu Word cho buổi hướng dẫn an toàn.")
    prompt = "Hướng dẫn tôi cách soạn một tài liệu Word."
    assert OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), [], False) is None


def test_weekend_schedule_preserves_both_days():
    notice = office_drafts.opening_notice("Tạo tài liệu Word thông báo giờ mở cửa của bảo tàng vào cuối tuần, "
                                         "thứ Bảy từ 8 giờ đến 16 giờ và Chủ nhật từ 9 giờ đến 12 giờ.")
    assert "Thứ Bảy từ 8 giờ đến 16 giờ và Chủ nhật từ 9 giờ đến 12 giờ." in notice["content"]


@pytest.mark.parametrize("prompt, audience, fact", [
    ("Prepare a Word announcement to inform students that the recital is at River Hall on 21 May 2028.",
     "students", "The recital is at River Hall on 21 May 2028."),
    ("Viết một tài liệu Word thông báo gửi sinh viên về buổi biểu diễn tại hội trường A ngày 21 tháng 5 năm 2028.",
     "sinh viên", "buổi biểu diễn tại hội trường A ngày 21 tháng 5 năm 2028."),
])
def test_event_notice_retains_the_actual_facts(prompt, audience, fact):
    chat, _ = draft(prompt)
    _, args = chat.spec("word_create")
    assert audience in args["title"] and fact in args["content"]
    assert not office_drafts.event_notice(prompt + " Include directions.")


@pytest.mark.parametrize("content", [
    "This document will contain a notice.",
    "Bài viết này sẽ cung cấp thông tin về sự kiện.",
    "Tôi có thể giúp bạn tạo một tài liệu Word.",
])
def test_promises_are_not_completed_notices(content):
    with pytest.raises(ValueError, match="complete document body"):
        office_drafts.check_body("Write a notice.", content)


HOURS = "Write a Word notice for the front desk with our weekend opening hours, 9 am to 3 pm."
GIO = "Soạn một tài liệu Word thông báo giờ mở cửa cuối tuần từ 9 giờ đến 15 giờ."
SAFETY = "Create a Word document about fire safety."


@pytest.mark.parametrize("prompt, body", [
    (HOURS, "We are open on weekends from 9:00 AM to 3:00 PM."), (HOURS, "Open every weekend, 9am–3pm."),
    (HOURS, "We are open on Saturday and Sunday from 9 a.m. to 3 p.m."),
    (HOURS, "Weekend hours are 09:00 to 15:00. Please arrive before 14:30."),
    (HOURS, "Weekend opening hours: 9 am to 3 pm.\n\nThe front desk opens at 9 am."),
    (HOURS + " Write it in French.", "Nous sommes ouverts le week-end de 9 h à 15 h."),
    (HOURS.replace("9 am to 3 pm", "8 am to noon"), "We are open on weekends from 8:00 to 12:00."),
    (GIO, "Cuối tuần chúng tôi mở cửa từ 9h đến 15h."), (GIO, "Thứ bảy và Chủ nhật: từ 9 giờ sáng đến 3 giờ chiều."),
    (SAFETY, "This document will cover the basic rules.\n\n1. Know the exits.\n2. Never use the lift.\n3. Call 114."),
    (SAFETY, "Tài liệu này sẽ cung cấp các quy tắc an toàn.\n\nKhông dùng thang máy khi có cháy. Gọi 114 ngay."),
])
def test_correct_drafts_may_word_times_and_days_differently(prompt, body):
    office_drafts.check_body(prompt, body)


@pytest.mark.parametrize("prompt, body", [
    (HOURS, "We are open on weekends from 9 am to 5 pm."), (HOURS, "We are open on weekends from 9 pm to 3 am."),
    (HOURS, "We are open from 9 am to 3 pm."), (GIO, "Cuối tuần mở cửa từ 9 giờ đến 17 giờ."),
    (SAFETY, "Here is your document. You can copy and paste it into Word."),
])
def test_drafts_with_wrong_hours_or_without_a_body_are_refused(prompt, body):
    with pytest.raises(ValueError):
        office_drafts.check_body(prompt, body)


class DraftBackend:
    def __init__(self, bodies):
        self.bodies = iter(bodies)
        self.requests = []

    def stream(self, messages, cancel, **opts):
        self.requests.append(messages[-1]["content"])
        args = {"title": "Weekend hours 9 am to 3 pm", "content": next(self.bodies)}
        yield {"tool_calls": [{"function": {"name": "create_report", "arguments": json.dumps(args)}}]}


@pytest.mark.parametrize("bad", ["   ", "Đây là bản thông báo. Nội dung: ", "Content:",
                                  "Open on weekends.", "Weekdays from 9 am to 3 pm.", "Weekend 3 pm to 9 am."])
def test_draft_correction_checks_the_body_even_with_a_correct_title(bad):
    chat, messages = draft("Write a Word document on weekend opening hours from 9 am to 3 pm for visitors.")
    valid = "We are open on weekends from 9 am to 3 pm."
    backend = DraftBackend([bad, valid])
    _, args, _ = chat.select(backend, messages, Event(), chat.stages[0], {}, lambda _: None, planned=True)
    assert args["content"] == valid and len(backend.requests) == 2
    assert "Correct the call" in backend.requests[-1]


def test_incomplete_draft_never_reaches_a_writer():
    chat, messages = draft("Soạn tài liệu Word về công ty.")
    chat.dispatch = Mock()
    backend = DraftBackend(["Nội dung:", "Nội dung:"])
    result = list(chat.stream(backend, messages, Event(), PlanOptions("standard"), {}, lambda *_: None))
    assert len(backend.requests) == 2
    assert any("clarify" in piece for piece in result if isinstance(piece, str))
    chat.dispatch.assert_not_called()
