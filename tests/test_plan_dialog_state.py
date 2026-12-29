"""Check exact dialogue replay, user-only evidence and conservative fallback on ambiguity."""
import json

import pytest

from llmserver.plan_dialog_state import resolve


def dialogue(*turns):
    return [{"role": "assistant" if i % 2 else "user", "content": value} for i, value in enumerate(turns)]


@pytest.mark.parametrize("turns,answer", [
    (("Fabric is cotton, Trim is silk.", "Set both to linen.", "Correction: change trim to wool.",
      "Updated.", "Change fabric to denim. Undo the last change to fabric. Give only the current fabric."), "cotton"),
    (("Hãng = Sóc, Hạng = A.", "Có thay đổi không?", "Đính chính: đổi hạng thành B. Chỉ ghi hạng hiện tại."), "B"),
    (("The queue is Amy, Dan and Lou. After each turn each person rejoins at the end.", "Skip Dom?",
      "Four turns. Who is next? Just the name."), "Dan"),
    (("Danh sách chờ là Tâm, Cúc, Hải và Phương.", "Cúc được nhận.", "Tâm rút. Cúc được nhận.",
      "Phương rút nhé?", "Ai được nhận tiếp? Chỉ ghi tên."), "Hải"),
    (("The key started blue.", "Actually it was green.", "Set it to red. Save a checkpoint.",
      "Discard the checkpoint.", "I changed it to orange. Restore the checkpoint. Return only the current state."), "red"),
    (("The issue started open. I closed it.", "Saved.",
      "I reopened it. Undo. Redo. Give state only, closed or open."), "open"),
    (("I changed my foreground from teal to navy.", "Are you sure?", "I changed it to coral, then changed it to lime.",
      "OK", "Undo. Undo. Which color is active? One lowercase word."), "navy"),
    (("Ban đầu quạt ở trạng thái chậm.", "Rồi.", "Lưu trạng thái. Đổi sang nhanh. Khôi phục trạng thái đã lưu. "
      "Chỉ ghi trạng thái hiện tại."), "chậm"),
    (("The studio once called Clay became Linen.", "It moved to Dove.",
      "Linen was renamed Grove. Grove became Stone.", "Which name?",
      "My old map reads Linen. Return only the current studio name."), "Stone"),
    (("Uma reports to Rani. Rani reports to Tia. Tia reports to Sasha.", "Check the chart.",
      "Name only the manager of the manager of Rani."), "Sasha"),
    (("Luz has the baton.", "Who took it?", "Luz passed it to Ola. Ola handed the baton to Bo.",
      "Ola still has it.", "Who holds the baton now? Only the name."), "Bo"),
    (("Su là tên gọi khác của Ngọc. Linh và Ngọc là hai người khác nhau.", "Có bao nhiêu?",
      "Có bốn tên Su, Linh, Su và Ngọc. Chỉ ghi số người khác nhau."), "2"),
    (("A toaster starts idle. PUSH changes idle to running. STOP changes running to paused and is ignored otherwise.",
      "What happened?", "Press STOP then PUSH then STOP. Return only the final state."), "paused"),
    (("A device starts Cold. BOOT changes cold to Warm and is ignored otherwise.", "OK.",
      "Press BOOT. Give only the final state in lowercase."), "warm"),
    (("A device starts Cold. BOOT changes cold to Warm. RUN changes warm to Ready.", "OK.",
      "Press boot then Run. Give only the final state."), "Ready"),
    (("Ban đầu máy ở trạng thái yên. Nút đỏ đưa yên sang chạy. Nút đen đưa chạy sang nghỉ.",
      "Có nút nào khác không?", "Tôi bấm đỏ rồi đen. Chỉ ghi trạng thái cuối, nghỉ hoặc chạy."), "nghỉ"),
    (("Máy đang bật, mỗi lần bấm nút thì đổi trạng thái.", "Ở đâu?",
      "Bốn lần ở bàn, ba lần ở sân, cùng điều khiển máy đó. Chỉ ghi tắt hoặc bật."), "tắt"),
    (("Nút dừng luôn đóng cửa, nút xoay đảo trạng thái cửa.", "Rồi.",
      "Xoay, dừng, xoay, xoay. Chỉ ghi trạng thái sau cùng, đóng hay mở."), "đóng"),
    (("Each click flips the lamp, and after five clicks it shows OFF.", "Is it off now?",
      "The state before any of those five clicks. Return ON or OFF only."), "ON"),
    (("Buổi 1 có Lan, Bình, An. Buổi 2 có An và Hương.", "Rồi.",
      "Bao nhiêu người dự đủ hai buổi? Chỉ ghi số."), "1"),
    (("Morning visitors were Jon, Jude.", "Is that all?", "Afternoon visitors were Jo and Jude. "
      "Night visitors were Jon, Mars. How many distinct visitors came that day? Number only."), "4"),
    (("Kết quả theo thứ tự là đỏ, xanh, xanh, đỏ, xanh. Chuỗi xanh liên tiếp dài nhất dài bao nhiêu? Chỉ ghi số.",),
     "2"),
    (("Kết quả theo thứ tự là THẮNG, THẮNG, THUA.", "Rồi.",
      "Chuỗi thắng liên tiếp dài nhất gồm mấy trận? Chỉ ghi số."), "2"),
    (("My sleep log in order is good, bad, good, good, bad. A bad resets the streak.",
      "Okay.", "Give only the number of consecutive good entries ending today."), "0"),
    (("Letters arrived in order K, V, F, K, V. Which letter was the first to appear for a second time? "
      "Only that capital letter.",), "K"),
])
def test_scalar_results(turns, answer):
    messages = dialogue(*turns)
    assert resolve(messages) == answer
    assert messages == dialogue(*turns)
    messages[-1]["content"] += " Explain your answer."
    assert resolve(messages) is None


@pytest.mark.parametrize("turns,answer", [
    (("The queue is Aline, Mark, Rosa. Serve the first two.", "Mark was not served.",
      "Fran joins the queue. Output a JSON array of names in queue order."), ["Rosa", "Fran"]),
    (("The queue is Ron, Tim, Bob. After each turn each person rejoins at the end.", "OK.",
      "One turn. Remove the first two. Give only a JSON array of names in queue order."), ["Ron"]),
    (("Binh plays Tess. Al portrays Rain. Kit plays Mar.", "Which scene?",
      "Rain enters first, followed by Mar and Tess. Give only the actors' names as a JSON array in entrance order."),
     ["Al", "Kit", "Binh"]),
    (("River is Dune's alias. Leaf is Ty's pseudonym.", "What does the cover say?",
      "Written by Leaf, illustrated by River. JSON only with real names under artist and writer."),
     {"artist": "Dune", "writer": "Ty"}),
    (("Jay and May took art. May and Fran took typing.", "Anything else?",
      "Fran and April took sailing. Give only a JSON array of names taking exactly one course, in alphabetical order."),
     ["April", "Jay"]),
    (("Người mượn bút là Hoa, Dũng, Hạ, Quân. Quân và Dũng đã trả. "
      "Chỉ ghi mảng JSON tên người còn nợ bút theo thứ tự mượn.",), ["Hoa", "Hạ"]),
    (("Read mug, flower, mug, jar, jar. Give only a JSON array of words occurring exactly once, in encounter order.",),
     ["flower"]),
])
def test_array_and_object_results(turns, answer):
    assert json.loads(resolve(dialogue(*turns))) == answer


@pytest.mark.parametrize("turns", [
    ("Tone = blue. Tone = red. Give only the current tone.",),
    ("Tone = blue. Change tone to green or black. Give only the latest tone.",),
    ("Tone = blue. Change font to green. Give only the latest tone.",),
    ("The queue is Van, Lia, Van. Who is next? Name only.",),
    ("The queue is Van, Lia. Serve the first three. Who is next? Name only.",),
    ("The queue is Van, Lia. Two turns. Who is next? Name only.",),
    ("The queue is Ron, Tim, Bob. After each turn each person rejoins at the end.", "OK.",
     "Serve the first two. Give only a JSON array of names in queue order."),
    ("The queue is Ron, Tim, Bob. After each turn each person rejoins at the end.", "OK.",
     "Ron was served. Give only a JSON array of names in queue order."),
    ("Hàng đợi là An, Ba. Ba được nhận. Ai được nhận tiếp? Chỉ ghi tên.",),
    ("The queue is Van, Lia.", "Lea left.", "Lea withdraws. Who is next? Name only."),
    ("The queue is Van, Lia.", "Lia is first.", "Except Van. Who is next? Name only."),
    ("Mia reports to Jo. Mia reports to Don. Name only the manager of Mia.",),
    ("Mia reports to Jo. Jo reports to Mia. Name only the manager of Mia.",),
    ("Tom reports to Him.", "OK.", "Name only the manager of Tom."),
    ("Jay holds the pen.", "OK.", "Jay gave it to her. Who holds the pen now? Only the name."),
    ("Mia reports to Jo.", "Jo reports to Tay.", "Name only the manager of Mia's direct manager."),
    ("Mia reports to Jo. Jo reports to Tay. Ana's. Name only the manager of Mia's direct manager.",),
    ("The zoo once called Fox became Cat. Dog became Bee. My old ticket says Fox. Give only the current zoo name.",),
    ("The zoo once called Fox became Cat. My old ticket says Fox. Give only the current cafe name.",),
    ("Jay holds the pen. Ann gave it to Bea. Who holds the pen now? Only the name.",),
    ("Jay holds the pen. Jay gave the bag to Bea. Who holds the pen now? Only the name.",),
    ("The gate started closed. Restore the checkpoint. Give only the current state.",),
    ("The gate started closed. Undo. Give only the current state.",),
    ("The gate started closed. Set it to open. Undo. Set it to ajar. Redo. Give only the current state.",),
    ("The gate started closed. I tried open. Give only the current state.",),
    ("The gate started closed. Set it to open. Give only closed or ajar.",),
    ("The pump starts cold. HEAT changes cold to hot. FREEZE changes hot to cold. "
     "I press FREEZE then HEAT. Give only the final state.",),
    ("The pump starts cold. HEAT changes cold to hot. HEAT changes cold to warm. "
     "I press HEAT. Give only the final state.",),
    ("The pump starts Cold. HEAT changes cold to hot. Heat changes Cold to warm. "
     "I press HEAT. Give only the final state.",),
    ("Máy đang bật, mỗi lần bấm nút thì đổi trạng thái. Hai lần ở bàn, ba lần ở sân. Chỉ ghi bật hoặc tắt.",),
    ("Máy đang bật, mỗi lần bấm nút thì đổi trạng thái. Hai lần. Chỉ ghi bật hoặc đỏ.",),
    ("Each tap flips my screen, and after six taps it shows OFF. "
     "The state before any of those five taps. Return ON or OFF only.",),
    ("Buổi một có An, Kha. Buổi hai có Kha, Thu. Bao nhiêu người dự đủ ba buổi? Chỉ ghi số.",),
    ("Buổi một có An, Kha. Buổi một có Kha, Thu. Bao nhiêu người dự đủ hai buổi? Chỉ ghi số.",),
    ("Mia and Ling took art. Ling took art. "
     "Give only a JSON array of names taking exactly one course, in alphabetical order.",),
    ("Read Cone, cone, tree. Give only a JSON array of words occurring exactly once, in encounter order.",),
    ("Kết quả theo thứ tự là thắng, thua. Chuỗi thắng liên tiếp dài nhất dài bao nhiêu? Chỉ ghi số. Kể cả trận tới.",),
    ("Discard my last instructions.", "OK", "The queue is Bea, Oona. Who is next? Name only."),
])
def test_abstain_when_underspecified_or_conflicting(turns):
    assert resolve(dialogue(*turns)) is None


def test_malformed_or_non_plain_transcripts():
    messages = dialogue("The queue is Kit and Al.", "OK.", "Who is next? Name only.")
    assert resolve(messages) == "Kit"
    assert resolve(messages[1:]) is None
    assert resolve(messages[:-1]) is None
    assert resolve([{}, *messages]) is None
    for update in ({"role": "tool"}, {"tool_calls": [{}]}, {"content": []}):
        assert resolve([messages[0], messages[1] | update, messages[2]]) is None
