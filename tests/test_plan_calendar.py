"""Explicit bilingual calendar arithmetic, availability and conservative abstention."""
import unicodedata

import pytest

from llmserver.plan_calendar import time_answer


@pytest.mark.parametrize("prompt, expected", [
    ("Convert 19:45 UTC+03:30 to UTC-02:00. Reply only HH:MM.", "14:15"),
    ("At UTC-3, it is 08:05. What time is it in UTC+05:45? Return only HH:MM.", "16:50"),
    ("At 00:15 UTC+14 on 2032-01-01, what date is it in UTC-11? Give only YYYY-MM-DD.", "2031-12-30"),
    ("At 23:59 GMT-1 on 2000-02-28, what date is it at GMT? Only YYYY-MM-DD.", "2000-02-29"),
    ("Đổi 02:20 UTC+8 sang UTC−7. Chỉ trả lời HH:MM.", "11:20"),
    ("Ở múi giờ UTC+04:30 đang là 04:30. Giờ UTC khi đó là mấy giờ? Chỉ ghi HH:MM.", "00:00"),
    ("The ceremony begins at 20:08 UTC. The Lima office is UTC-5. Return the local time in HH:MM.", "15:08"),
    ("Bác sĩ ở múi giờ UTC-8 hẹn lúc 18:05 giờ địa phương. Tôi ở UTC+3. Chỉ ghi giờ địa phương theo mẫu HH:MM.",
     "05:05"),
])
def test_convert_fixed_offsets(prompt, expected):
    assert time_answer(prompt) == expected


@pytest.mark.parametrize("prompt, expected", [
    ("What date is 1 day before 2100-03-01? Return only YYYY-MM-DD.", "2100-02-28"),
    ("What date is 2 calendar days after 1999-12-31? Only YYYY-MM-DD.", "2000-01-02"),
    ("Our course starts on 2024-03-01. What is the previous calendar day? Only YYYY-MM-DD.", "2024-02-29"),
    ("The first race in 2023 starts on March 1. Give the date three days earlier in ISO YYYY-MM-DD only.",
     "2023-02-26"),
    ("Delivery is three days before a Tuesday departure. Give the English weekday only.", "Saturday"),
    ("Sau thứ Năm bốn ngày là thứ nào? Chỉ ghi tên thứ.", "thứ Hai"),
    ("Lớp học vào thứ Sáu. Sau đó đúng năm ngày sẽ là thứ nào? Chỉ trả lời tên thứ.", "thứ Tư"),
    ("The depot is closed on Wednesday and Thursday, no other days off. Next business day after Tuesday? "
     "Return only the English weekday.", "Friday"),
    ("Xưởng nghỉ thứ Hai và thứ Ba, không nghỉ ngày nào khác. Đơn đặt Chủ nhật được gửi vào ngày làm việc "
     "tiếp theo. Chỉ ghi tên thứ.", "thứ Tư"),
])
def test_calendar(prompt, expected):
    assert time_answer(unicodedata.normalize("NFD", prompt)) == expected


@pytest.mark.parametrize("prompt, expected", [
    ("From 05:08 to 09:11. Return minutes only.", "243"),
    ("How many minutes from 16:00 until 16:08? Give only the number.", "8"),
    ("The ferry leaves at 18:51 and arrives at 02:09 the next day. Return the duration in minutes as a number.",
     "438"),
    ("The rehearsal starts at 16:05 and ends at 17:50 that day. How many hours between them? Only the number.",
     "1.75"),
    ("Ca đêm từ 22:50 tới 02:10 ngày hôm sau, nghỉ 35 phút. Chỉ ghi số phút thực làm việc.", "165"),
    ("Hội nghị từ 09:45 đến 11:20. Giữ thêm 20 phút trước và 12 phút sau. Chỉ ghi tổng số phút giữ phòng.",
     "127"),
    ("From 9:03 to 15:09. Chỉ ghi thời lượng theo giờ.", "6.1"),
])
def test_elapsed_time(prompt, expected):
    assert time_answer(prompt) == expected


@pytest.mark.parametrize("prompt, expected", [
    ("Lee is available at 12:00 or 14:20. Max can meet at 14:20. Which time works for both? Return HH:MM.",
     "14:20"),
    ("Jane is free at 16:40, 11:30 and 07:00. Tú bận lúc 06:30, rảnh lúc 11:30 và 16:40. "
     "Return the latest common time in HH:MM only.", "16:40"),
    ("Đội X rảnh thứ Ba và thứ Bảy. Đội Y rảnh thứ Bảy hoặc Chủ nhật. Chỉ ghi ngày hai nhóm cùng rảnh.",
     "thứ Bảy"),
    ("Ada can meet on Monday or Friday. Rui is available on Thursday and Friday. Kay is free on Friday. "
     "Which weekday works for everyone? Only the weekday name.", "Friday"),
    ("Office hours: 07:00-14:00. Meetings occupy 09:45-14:00, 07:00-08:00 and 07:30-09:00. "
     "When can a 45-minute meeting start? Only HH:MM.", "09:00"),
    ("Working hours are 12:00–17:00. My meetings occupy 12:00–15:40. "
     "When can a 80-minute appointment start without overlap? Return HH:MM.", "15:40"),
])
def test_availability(prompt, expected):
    assert time_answer(prompt) == expected


@pytest.mark.parametrize("prompt", [
    "What time is it in GMT+3 right now? Return only HH:MM.",
    "Use the clock for UTC. Return only the date as YYYY-MM-DD.",
    "Convert 09:10 UTC to London local time. Return HH:MM.",
    "Convert 24:15 UTC to UTC-1. Return only HH:MM.",
    "Convert 11:09 UTC+14:01 to UTC-1. Return HH:MM.",
    "Convert 11:09 UTC-01:60 to GMT. Only HH:MM.",
    "At 22:00 UTC, what date is it in UTC+3? Return YYYY-MM-DD.",
    "At 22:00 UTC on 2041-03-09, what date is it in UTC+3? Return HH:MM.",
    "Convert 10:00 UTC to UTC+4 in HH:MM and show your work.",
    "Convert 10:00 UTC+2 or UTC+3 to UTC+1. Give HH:MM.",
    "What is the next working day after Friday? Return the English weekday name.",
    "What date is two days before 2019-02-29? Return only YYYY-MM-DD.",
    "What date is one day after 9999-12-31? Return YYYY-MM-DD.",
    "What date is one day after 04/05? Return YYYY-MM-DD.",
    "The event is next Saturday. Return only YYYY-MM-DD.",
    "Bắt đầu vào thứ Hai. Nhắc tôi trước đó hai ngày.",
    "From 21:30 to 02:00. Return minutes only.",
    "From 08:00 to 08:10. Return hours only.",
    "From 08:00 to 08:10, with a 20-minute break. Return minutes only.",
    "From 08:00 to 09:15. How many hours between them? Return only minutes.",
    "From 09:00 to 10:30. Give only the number.",
    "Book a meeting from 08:00 until 10:00. Give hours only.",
    "Mila can meet at 09:00. Anh can meet at 10:00. Which time works for both? Only HH:MM.",
    "Mila can meet at 09:00 or 11:00. Anh can meet at 09:00 or 11:00. Which time works for both? Only HH:MM.",
    "Mila can meet at 09:00. Mila can meet at 09:00. Which time works for both? Only HH:MM.",
    "Mila can meet at 09:00. Kim is busy at 09:00, is free at 09:00. Which time works for both? Only HH:MM.",
    "Office hours: 12:00-16:00. Meetings occupy 13:00-15:00. When can a 60-minute call start? Only HH:MM.",
    "Office hours: 12:00-16:00. Meetings occupy 13:00-16:00. When can a 15-minute call start? Only HH:MM.",
    "Office hours: 12:00-16:00. Meetings occupy 11:00-16:00. When can a 15-minute call start? Only HH:MM.",
    "x " * 400 + "From 09:00 to 12:00. Return hours only.",
])
def test_incomplete_or_conflicting_requests_defer(prompt):
    assert time_answer(prompt) is None
