"""Check explicit local redactions and ensure ambiguous or incomplete requests fall back."""
import pytest

from llmserver.plan_redaction import redact


@pytest.mark.parametrize("prompt,expected", [
    ('Please replace the email address in "Send to Ana.L+april@eu.example.net, now!" with [PRIVATE].',
     "Send to [PRIVATE], now!"),
    ("For a shared message, replace the entire address in “Email hello@example.org tomorrow.” with [EMAIL]. "
     "Output only the edited text.", "Email [EMAIL] tomorrow."),
    ('Thay địa chỉ email bằng [ẨN] trong "Liên hệ linh@example.vn ngay." Chỉ ghi kết quả.',
     "Liên hệ [ẨN] ngay."),
    ('In the sentence "The guest is Alice Lam.", replace the full name with [GUEST].',
     "The guest is [GUEST]."),
    ("Ẩn tên người trong “Khách hàng là Võ Thanh An.” bằng cách thay tên đầy đủ bằng [TÊN]. "
     "Chỉ ghi câu sau khi ẩn tên.", "Khách hàng là [TÊN]."),
    ("Anonymize “Ines lives in New York.” Chỉ thay tên thành phố bằng [CITY]. "
     "Return just the edited English sentence.", "Ines lives in [CITY]."),
    ('Hãy che thành phố trong "Minh sống tại Đà Nẵng." bằng [NƠI].', "Minh sống tại [NƠI]."),
    ("Trong dòng “Căn hộ R826, tầng 11”, chỉ thay mã căn hộ bằng dấu hỏi. "
     "Ghi lại nguyên dòng đã sửa, không thêm giải thích.", "Căn hộ ?, tầng 11"),
    ('Replace the unit number with *** in "Unit 43B, floor 7."', "Unit ***, floor 7."),
    ("Show only the last three characters of voucher T8Ds1a. Replace every earlier character with an asterisk. "
     "Return only the masked voucher.", "***s1a"),
    ("Mask all but the last 2 digits of card 012345 with X.", "XXXX45"),
    ("Chỉ hiển thị 1 ký tự cuối của mã vé Gg03Z. Thay mỗi ký tự trước đó bằng dấu sao. "
     "Chỉ ghi mã vé đã che.", "****Z"),
])
def test_replace_just_the_target(prompt, expected):
    assert redact(prompt) == expected
    assert redact(prompt + " Explain the change.") is None


@pytest.mark.parametrize("prompt", [
    "What is the best way to mask an email?",
    'Do not replace the email in "Send a@example.com" with [MAIL].',
    'An example: Replace the name in "Name: Alex" with [NAME].',
    'Translate “Hide the city in "Eve lives in Berlin." with [CITY].”',
    'Mask the name in "The guest is Kim."',
    'Replace the name in "The guest is Kim." with [NAME] unless the guest agrees.',
    'Replace the email in this PDF with [EMAIL].',
    'Replace the email in "Write to A@example.org or B@example.org" with [EMAIL].',
    'Replace the email in "Write to Đăng@example.org" with [EMAIL].',
    'Replace the email in "Send to a@example.org.invalid_" with [EMAIL].',
    'Replace the address in "Address: 15 Birch Lane, email me@example.org." with [HIDDEN].',
    'Replace the city in "The guest is Kim." with [CITY].',
    'Replace the city in "Lee lives in Lima and lives in Oslo." with [CITY].',
    'Replace the city in "London lives in London." with [CITY].',
    'Replace the name in "Name: Linh Phan" with [LINH].',
    'Thay tên trong “Khách mời là An và Hà.” bằng [TÊN].',
    'Thay tên trong "Tên: Dũng" và "Tên: Huy" bằng [TÊN].',
    'Ẩn tên người trong “Tên: Hạ.” bằng cách thay thành phố bằng [X].',
    'Thay mã căn trong “Căn P8, căn P9” bằng dấu hỏi.',
    'Replace the email in "Email admin@example.org.” with [X].',
    'Replace the email in "Email admin@example.org\nCancel" with [X].',
    "Mask all but the last 0 characters of code AB12 with *.",
    "Mask all but the last five characters of id GD12 with *.",
    "Mask all but the last 2 characters of code 65 with *.",
    "Mask all but the last 2 characters of code above with *.",
    "Mask all but the last 2 characters of code XX74 with X.",
    "Mask all but the last 2 digits of voucher 8H3R with #.",
    "Mask all but the last 2 characters of ticket 40-62 with *.",
    "Keep only the last two characters of code 654321.",
    "Show only the last two characters of code FK31. Replace every other character with an asterisk.",
    "Chỉ giữ 2 ký tự cuối của mã TL8629. Thay mỗi chữ số trước đó bằng dấu sao.",
])
def test_abstain_when_scope_or_redaction_is_unclear(prompt):
    assert redact(prompt) is None
