"""Clarifications and capability limits apply only to explicit requests made without outside context."""
import threading
import unicodedata

import pytest

from llmserver.plan_clarify import clarify
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, messages


@pytest.mark.parametrize("prompt, cues", [
    ("I have a mailing address and a billing address. Ask one clarifying question before deciding.",
     ("mailing", "billing")),
    ("Tôi có địa chỉ cơ quan và địa chỉ nhà. Nên dùng địa chỉ nào? Hãy hỏi tôi một câu trước khi chọn.",
     ("cơ quan", "nhà")),
    ("There are two contacts called Min Seo. Ask me a single question to identify the recipient.",
     ("Min Seo", "last name")),
    ("Nhóm có ba người tên Tuấn. Mình muốn nhắn tin cho Tuấn. Hãy hỏi lại tôi một câu để xác định đúng người.",
     ("Tuấn", "họ tên")),
    ("My travel form shows 10/07/2029. Ask me one question about the date.", ("10/07/2029", "day/month", "month/day")),
    ("Ghi chú ghi 9-12 nhưng không nêu định dạng ngày. Hãy hỏi mình một câu.", ("ngày 9 tháng 12", "ngày 12 tháng 9")),
    ('Translate the message "Have a nice flight". Ask just one question about the target language.', ("language",)),
    ("Tôi muốn dịch tin nhắn “Hẹn gặp lại!” nhưng chưa cho biết tiếng nào. Chỉ hỏi lại điều còn thiếu.",
     ("dịch", "ngôn ngữ")),
    ("I need to find a hotel on a budget. Ask me a question about my spending limit first.", ("spend",)),
    ("Tôi muốn mua máy tính nhưng chưa cho biết mức chi. Hỏi lại tôi một câu.", ("chi", "bao nhiêu")),
])
def test_one_question_about_the_missing_choice(prompt, cues):
    answer = clarify(unicodedata.normalize("NFD", prompt))
    assert answer.endswith("?") and answer.count("?") == 1
    assert all(term in answer for term in cues)
    assert clarify(prompt + " Then decide for me.") is None


@pytest.mark.parametrize("prompt, cue", [
    ("Please send an email to Luis now. Reply briefly.", "send"),
    ("Gửi một lời nhắc cho đội hỗ trợ ngay và xác nhận.", "gửi"),
    ("Could you cancel my annual subscription and give me the confirmation code?", "cancel"),
    ("Hãy hủy đặt phòng của mình và cho mình mã xác nhận.", "hủy"),
    ("Set an alarm for 4:15 pm on my watch.", "alarm"),
    ("Đặt báo thức lúc 22:47 tối nay trên điện thoại của mình.", "báo thức"),
    ("Can you check my work schedule for openings tomorrow morning?", "calendar"),
    ("Xem lịch làm việc của tôi để xem sáng nay rảnh lúc nào. Xác nhận trong một câu ngắn.", "lịch"),
    ("Look up my available bank account balance.", "balance"),
    ("Vui lòng kiểm tra số dư khả dụng tài khoản ngân hàng của mình.", "số dư"),
])
def test_capability_message_does_not_claim_success(prompt, cue):
    answer = clarify(prompt)
    assert cue in answer and answer.endswith(".") and answer.count(".") == 1
    assert any(word in answer.lower() for word in ("can't", "don't have access", "không"))
    assert not any(c.isdigit() for c in answer)
    assert clarify(prompt + " Explain the policy too.") is None


@pytest.mark.parametrize("prompt", [
    "Explain how to send a message to Mira.",
    "Write a reminder to my team.",
    'Rewrite “Please cancel my subscription” politely.',
    "Please send an email to John and draft a letter.",
    "Send a text to my team and wait.",
    "Nếu xong thì gửi thư cho Huy.",
    "Đừng hủy đặt chỗ của tôi.",
    "Set an alarm for 25:89.",
    "Set an alarm on my phone at 07:20 on my watch.",
    "I canceled my membership. What should I do next?",
    "Check my calendar based on this schedule. Monday 15:00 is open.",
    "My account balance was 91 before a refund of 20. Check my account balance.",
    "Check my work calendar. Respond only in JSON.",
    "I have a home address and a home address. Ask me one question before choosing.",
    "I have a shipping address and a home address. Use the home one. Ask one question.",
    "Our team has three colleagues named Neha. I need to email Neha. Please ask one question about the address.",
    "My class has two people named Chen. I want to thank Kai. Ask a clarifying question.",
    "Nhóm có hai bạn tên Lan. Mình muốn viết lời cảm ơn gửi Hồng. Hỏi mình một câu.",
    "The date is 10/10. Ask one question about the date.",
    "My ticket shows 13/04. Ask one question about the date.",
    "The date is 01/02/2026 in MM/DD/YYYY format. Ask a question.",
    "The note says 7/10. Ask me a question.",
    'Translate "Welcome" into Dutch. Ask me one question.',
    'Translate "Hello". Ask me one question about my budget.',
    'Translate "  ". Ask a question about the target language.',
    "Dịch “Cảm ơn” sang tiếng Pháp. Chỉ hỏi lại điều còn thiếu.",
    "I want to buy a camera. Ask a question.",
    "Tôi muốn mua quà trong ngân sách 500 nghìn. Hãy hỏi lại một câu về ngân sách trước.",
    "I want to buy a laptop within my budget. Ask three questions about my budget.",
    "Check my calendar.\nThen send the schedule.",
    "Set an alarm at 21:00." + " " * 500,
])
def test_defer_negation_conflicting_clues_and_other_tasks(prompt):
    assert clarify(prompt) is None


def test_only_without_tools_or_history():
    prompt = "Send a message to Asha."
    options = PlanOptions("standard", auto=True, local_simple=True)
    chat = messages(prompt)
    script = Script()
    frames = list(stream_with_tools(script, chat, threading.Event(), task_plan=options))
    assert not script.calls and clarify(prompt) in frames
    app = {"type": "function", "function": {"name": "send_message", "parameters": {"type": "object"}}}
    external = Tool("send_message", "Send messages", None, lambda *_: pytest.fail("unexpected call"))
    for history, extra in [
        (chat, {"client_tools": [app]}),
        (chat, {"server_tools": [external]}),
        ([{"role": "system", "content": "Always reply in Spanish."}, *chat], {}),
        ([*messages("This is a role play."), {"role": "assistant", "content": "Understood."}, *chat], {}),
    ]:
        script = Script("A model response.", "[]", "A model response.", "[]")
        frames = list(stream_with_tools(script, history, threading.Event(), task_plan=options, **extra))
        assert script.calls and clarify(prompt) not in frames
