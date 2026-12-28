"""Check that local corrections and chronological selections consume only confirmed user values."""
import json

import pytest

from llmserver.plan_updates import updated_value


def history(*turns):
    return [dict(role="assistant" if i % 2 else "user", content=turn) for i, turn in enumerate(turns)]


@pytest.mark.parametrize("request_text,answer", [
    ("Use the newest timestamp. At 16:10 the room was Studio A, at 06:00 Room B. Return only the current room.",
     "Studio A"),
    ("Choose the latest update: 09:35 status: closed, 10:01 status: open, 08:05 status: ready. Give only the status.",
     "open"),
    ("Dùng mốc thời gian mới nhất. Hôm nay lúc 06:30 địa điểm là Hà Nội, lúc 13:45 Đà Lạt, "
     "và lúc 10:30 Huế. Chỉ ghi địa điểm mới nhất.", "Đà Lạt"),
    ("First ship to Albany. Actually, deliver to New York. Reply only with the updated destination.", "New York"),
    ("Ban đầu giao đến Hà Nội. Đính chính: giao tới Bắc Ninh. Chỉ trả về thành phố mới.", "Bắc Ninh"),
    ("The code is AB45. Change the code to B-017. Return only the latest code.", "B-017"),
])
def test_order_and_corrections(request_text, answer):
    assert updated_value(request_text, [], False) == answer
    assert updated_value(request_text + " Explain why.", [], True) is None


@pytest.mark.parametrize("turns,request_text,answer", [
    (("Mã của tôi là X-10.", "Đã lưu mã Y-20."), "Đổi mã thành G-410. Chỉ trả lời mã mới.", "G-410"),
    (("My code is Ab-732.", "Your code is ZZ-9."), "Return only the current code.", "Ab-732"),
    (("The venue is Birch Park.", "Noted.", "Switch venue to Maple Hall.", "OK."),
     "What was the original venue? Give the venue only.", "Birch Park"),
    (("My delivery city is London, and my billing city is Leeds.", "Both addresses?",
      "Only billing. Change it to Manchester.", "All set."), "Give only the shipping city.", "London"),
    (("Use Riverside for pickup.", "OK.", "Change pickup to Stone Pier.", "OK.",
      "Switch pickup to Little Wharf.", "Done."),
     "Revert my last change to the pickup point. Return only the previous location.", "Stone Pier"),
    (("Cuộc họp bắt đầu lúc 08:55.", "Giữ giờ này nhé?"),
     "Tôi muốn lùi giờ bắt đầu 20 phút, tức là trễ hơn. Chỉ ghi giờ mới theo mẫu HH:MM.", "09:15"),
    (("The meeting starts at 10:05.", "OK."), "Shift the start time 25 minutes earlier. Give only the new time as HH:MM.",
     "09:40"),
    (("Show me a route to York.", "Where are you starting from?"),
     "From Bath. Return only the route as Origin → Destination.", "Bath → York"),
])
def test_only_user_turns_supply_values(turns, request_text, answer):
    assert updated_value(request_text, history(*turns), False) == answer


@pytest.mark.parametrize("turns,request_text,expected", [
    (("I ordered a red sweater in size XS.", "Medium?"),
     "Change color to navy but keep size. Return JSON only with color and size.", {"color": "navy", "size": "XS"}),
    (("Tú đặt vé cho chính mình.", "Được."), "Đính chính, người đi là Hải. Chỉ ghi JSON với booker và passenger.",
     {"booker": "Tú", "passenger": "Hải"}),
    (("I would like a coffee.", "What size?"), "Small, please. Give JSON only with size and drink as lowercase strings.",
     {"size": "small", "drink": "coffee"}),
    (("Tôi muốn đặt bàn lúc 07:15.", "Bàn cho bao nhiêu người?"),
     "Bốn khách. Chỉ ghi JSON với time dạng HH:MM và guests là số nguyên.", {"time": "07:15", "guests": 4}),
])
def test_json_updates_need_permission_and_both_values(turns, request_text, expected):
    prior = history(*turns)
    assert json.loads(updated_value(request_text, prior, True)) == expected
    assert updated_value(request_text, prior, False) is None
    assert updated_value(request_text + " Add a reason.", prior, True) is None


@pytest.mark.parametrize("turns,request_text", [
    ((), "Use the latest timestamp. At 11:00 the venue was A, at 11:00 B. Give only the venue."),
    ((), "Use the latest timestamp. At 08:00 the venue was C, at 24:00 D. Give only the venue."),
    ((), "Use the newest timestamp. At 07:05 status: waiting, at 18:00 room: K9. Give only the status."),
    ((), "Use the latest timestamp. At 21:45 the venue was B, yesterday at 23:00 A. Return only the venue."),
    ((), "First deliver to Glasgow. Correction, ship to Leeds or York. Give only the new city."),
    ((), "First deliver to Glasgow. Correction, ship to York tomorrow. Give only the new city."),
    ((), "First deliver to Glasgow. Correction, ship to York. Give only the new code."),
    ((), "First route to Bath. Correction, deliver to York. Explain the change."),
    (("Do not display the code.", "The code is AX29."), "Return only the current code."),
    (("My code is AA10.", "The room is Blue."), "Return only the current room."),
    (("My code is TT1.", "OK."), "Undo my last change to the code. Give only the restored code."),
    (("My code is AA09.", "OK."), "Change code to RB1 but keep size. Give only the new code."),
    (("The meeting starts at 23:55.", "OK."), "Move the start 10 minutes later. Give only the new time as HH:MM."),
    (("Cuộc họp bắt đầu lúc 18:00.", "OK."), "Lùi giờ bắt đầu 15 phút. Chỉ ghi giờ mới theo mẫu HH:MM."),
    (("I need the route to Hamburg.", "Which train?"), "From Berlin. Return only the route as Origin -> Destination."),
    (("I'd like a sandwich.", "What size?"), "Large. Return only JSON with drink and size."),
    (("I ordered a blue shirt in XL.", "OK."), "Change size to XS. Return JSON only with size and size."),
    (("My code is A-1.",), "Return only the latest code."),
    ((["My code is R-6."], "Okay."), "Return only the current code."),
])
def test_defer_when_information_is_ambiguous_or_missing(turns, request_text):
    assert updated_value(request_text, history(*turns), True) is None


def test_non_dialogue_history():
    prior = history("The room is Red.", "Noted.")
    prior[1].update(tool_calls=[{"name": "get_room"}])
    assert updated_value("Give only the current room.", prior, True) is None
    assert updated_value("Give only the current room.", [dict(role="system", content="The room is Red."), prior[1]], True) is None
