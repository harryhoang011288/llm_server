"""Long-form commissions for 50 fictional briefs, each with five distinct purposes and audiences."""
import re

from tools.plan_challenge import Scenario

# A name, two quantities and an unresolved issue. No external research is necessary.
EN = [
    ("archive", "The Northpier sound archive has 380 cassettes. Only 71 have signed permission for online playback. A teacher wants a listening station before the permissions audit closes.", "access during the permissions audit"),
    ("quiet", "The Fernway library reserved 16 quiet seats on a trial basis. Staff recorded 9 unclaimed bookings last week. Walk-in readers say they cannot tell when a seat becomes free.", "how to release unclaimed seats fairly"),
    ("dye", "At Umber Loom, 41 dye lots went through a new drying rack. Inspectors flagged 6 uneven lots. The old rack stood beside a different window, and humidity was never measured.", "whether the rack deserves the blame"),
    ("beacon", "At Westbar ferry landing, 3 fog warnings were broadcast too late in a month with 94 crossings. Schedulers and captains use different clocks. No one has compared the logs.", "what would establish the order of events"),
    ("return", "Cairn Market lent out 520 reusable bowls. Vendors saw 407 returns by Sunday night. Visitors can also bring bowls back next weekend, but the return desk moves.", "the risk of treating late returns as losses"),
    ("train", "The Larch commuter trial allows pets on 12 off-peak departures. Conductors recorded 5 complaints about carriage signs. No passenger survey has been conducted.", "how signage might affect passengers with different needs"),
    ("studio", "The Aria co-op has 24 ceramicists and 7 evening kiln slots each week. Beginners lack access to the sign-up board when the studio is locked.", "equal opportunity to reserve scarce slots"),
    ("maps", "Field workers in Cragwell traced 63 public paths. Landowners dispute the recorded access status on 8 paths. The public map has no way to show uncertainty yet.", "communicating disputed access without deciding it"),
    ("choir", "Juniper Choir recorded 19 rehearsals. Only 4 recordings preserve separate voice tracks. A former member requests removal of their voice from public samples.", "the difference between muting a track and withholding a whole sample"),
    ("canopy", "The Alderwick tree census covers 870 trees, including 120 newly planted saplings. The shade map dates from before planting. Residents want cooler walking routes for summer.", "how to avoid promising shade from immature trees"),
    ("translation", "The Greycliff museum rents 28 audio guides. Staff translated 11 of the tour stops into a second language, and the remaining stops have no translation date.", "how to set expectations before visitors pay"),
    ("relay", "Pinegate runners handed in 306 relay splits. Just 13 lack a team code. The finish clock ran throughout, but the start list is still being corrected.", "publishing provisional results without guessing team assignments"),
    ("bakes", "Rosebrick bakery logged 56 preorders for a weekend fair. A faulty printer produced 17 unreadable labels. The order ledger is intact and no boxes have left.", "verifying box identity before collection"),
    ("ledger", "At Copperline Theatre the sales report lists 240 tickets and the door scanner logged 209 entries. Re-entry was allowed, and some doors used paper tallies.", "why these totals cannot establish the number of empty seats"),
    ("reef", "The Saltmere tide pool survey photographed 112 pools at dawn and revisited 38 at dusk. The second route favored easy terrain. A volunteer thinks animal activity increased.", "selection effects in repeated observations"),
    ("market", "At Flint Row, 32 stalls share 14 power outlets. Some displays need continuous power and others draw current only briefly. The load ratings have yet to be checked.", "making a provisional allocation without assuming the outlets are interchangeable"),
    ("dance", "Kestrel School filmed 18 dance routines. The public recital program includes 6 of them. Rehearsal consent did not cover public streaming.", "separating a live performance from permission to post video"),
    ("garden", "Ashbank gardeners started 75 seed trays indoors. A windstorm mixed the labels on 21 trays before transplanting. Nursery invoices identify varieties but give no tray positions.", "what can be recovered when labels are lost"),
    ("move", "The Bracken print shop must move 9 presses. The survey lists 2 entrances, but the loading ramp was measured only with its gate fully open.", "deciding what to verify before booking a mover"),
    ("draw", "The Sandpiper art club received 47 anonymous entries. Reviewers tied on 3 shortlisted pieces. The rules promise anonymity until the final vote.", "resolving the tie without revealing identities"),
    ("switch", "The Meridian help desk changed its ticket categories. In the first week agents closed 158 tickets and reopened 23. Previously a reopened ticket got a new number.", "why the old and new closure counts are hard to compare"),
    ("tents", "The Bluehill festival has 44 tent pitches beside the stage and 36 in a quiet field. The access map only shows the stage entrance. Families arrive after dark.", "helping late arrivals choose and reach the right field"),
    ("radio", "The Beaconfield radio station collected 65 listener messages. Editors translated 12 from a local dialect. None of the speakers have yet checked the translations.", "keeping the intended meaning in a broadcast edit"),
    ("freight", "Rowan Freight tracked 210 parcels through its new depot. The arrival scan is absent for 27. Drivers sometimes deliver directly and record a signature instead.", "how to distinguish a missing scan from a missing shipment"),
    ("sensor", "At Foxwater observatory, 8 roof sensors feed a dashboard every 15 minutes. The dashboard now repeats the last reading during outages without marking it as old.", "how to distinguish a steady reading from stale data"),
    ("grants", "Mosswood awarded 26 grants after receiving 134 applications. Panelists scored an early batch before the criteria were clarified. No rescoring has happened.", "how to assess fairness across review batches"),
    ("routes", "The Bloomway shuttle carried 640 passengers in a week with 4 canceled morning services. Drivers counted boardings but did not record people who were turned away.", "how cancellations can hide demand"),
    ("binding", "Harbourleaf Bindery received 83 damaged volumes. The donor singled out 10 for display. The condition survey records torn covers but omits page stability.", "protecting fragile pages while planning an exhibit"),
    ("compost", "At Redfen allotments 39 households joined the compost round. The driver found plastic in 7 shared bins. Several households use each bin and no individual source was observed.", "avoiding unfair blame while improving sorting"),
    ("repair", "The Windlass repair cafe opened 15 workbenches for a day. Volunteers logged 52 visits, including repeat visits for parts. They never counted distinct repaired items.", "what a claim about successful repairs would require"),
]

VI = [
    ("flood", "Tại bến Mộc Lan có 34 hộ dùng chung lối xuống thuyền. Mùa mưa trước ghi nhận 6 lần ngập lối đi. Sổ trực không ghi giờ nước rút.", "cách thông báo lúc có thể đi lại mà không đoán giờ nước rút"),
    ("lantern", "Phố Hồng Đăng nhận 85 đèn lồng để trang trí. Có 13 đèn chưa ghi tên chủ. Ban tổ chức hứa trả lại từng chiếc sau lễ hội.", "cách xác nhận chủ sở hữu khi thiếu nhãn"),
    ("coffee", "Hợp tác xã Đồi Sương thử phơi 48 mẻ cà phê trên giàn mới. Có 5 mẻ bị chậm. Sổ ghi ngày bắt đầu nhưng thiếu dữ liệu mưa.", "giới hạn khi quy nguyên nhân chậm cho giàn phơi"),
    ("mobile", "Thư viện lưu động Sen Hạ ghé 17 điểm trường. Có 4 điểm chưa gửi danh sách sách mượn. Học sinh có thể trả sách ở điểm khác.", "cách đối chiếu trước khi gửi giấy nhắc trả sách"),
    ("boat", "Đội đua Vàm Cỏ đăng ký 22 thuyền. Ban trọng tài ghi 9 lượt đổi làn nhưng chưa đối chiếu với biên bản điều phối.", "cách phân biệt đổi làn theo lệnh với vi phạm"),
    ("walk", "Dự án Lối Xanh khảo sát 160 người đi bộ vào buổi sáng. Có 37 người đề nghị thêm đèn. Nhóm chưa quan sát tuyến đường ban đêm.", "việc cần kiểm tra trước khi chọn vị trí đèn"),
    ("drums", "Câu lạc bộ Trống Mây giữ 31 bản thu. Nghệ nhân đã cho phép dùng 12 bản để dạy tại lớp. Thỏa thuận chưa nhắc tới học trực tuyến.", "ranh giới của quyền sử dụng bản thu"),
    ("kiosk", "Chợ Gió Nam cấp 46 quầy bán hàng. Có 8 quầy đổi vị trí sau khi in sơ đồ. Khách cao tuổi thường dựa vào bản giấy ở cổng.", "cách giữ bản giấy và thông tin tại quầy nhất quán"),
    ("weave", "Xưởng dệt Bạch Mai có 14 khung cửi. Đợt học mới nhận 33 học viên với kinh nghiệm khác nhau. Một số học viên chỉ đến được buổi tối.", "cách chia giờ thực hành công bằng"),
    ("canal", "Nhóm Kênh Nhỏ vớt được 126 túi rác trong tháng. Có 29 túi lấy ngay sau một trận mưa. Kích thước túi thay đổi theo từng ca.", "vì sao số túi chưa phản ánh khối lượng rác"),
    ("class", "Lớp kỹ năng Bến Đỗ phát 92 phiếu góp ý và nhận lại 51 phiếu. Phiếu chỉ có chữ in nhỏ. Một số người học yêu cầu được trả lời bằng giọng nói.", "cách tiếp nhận ý kiến của người chưa trả lời"),
    ("ferry", "Bến phà An Thủy báo có 68 chuyến cuối tuần. Có 11 chuyến xuất phát muộn so với bảng cũ. Bảng giờ mới có hiệu lực giữa đợt thống kê.", "cách đối chiếu giờ khởi hành theo đúng lịch áp dụng"),
    ("tunnel", "Nhà trưng bày Đá Vàng có 24 hiện vật mượn. Hồ sơ của 7 món chỉ có ảnh chụp từ phía trước. Chủ sở hữu yêu cầu biên bản tình trạng khi bàn giao.", "cách ghi nhận phần chưa quan sát khi trả hiện vật"),
    ("fruit", "Kho trái cây An Nhiên nhận 310 sọt xoài. Có 28 sọt thiếu mã vườn. Xe chở hàng của nhiều vườn cùng lúc và chưa ai ký xác nhận bổ sung.", "cách giữ khả năng truy xuất khi thiếu mã"),
    ("stage", "Sân khấu Sao Biển dành 75 vé mời cho trường học. Đã có 54 lượt xác nhận qua điện thoại. Giáo viên có thể xác nhận cho cả nhóm.", "vì sao lượt gọi không phải là số ghế đã nhận"),
    ("wind", "Trạm Gió Chướng treo 6 cờ chỉ hướng gió dọc bãi. Nhật ký có 43 dòng ghi chép. Sau khi dời trạm, người trực quên ghi vị trí mới.", "cách so sánh số liệu hai nơi khi thiếu tọa độ"),
    ("bus", "Tuyến xe Lá Me thử đón khách tại 12 điểm. Có 3 điểm gần nhau dùng chung một tên gọi. Tài xế ghi tên nhưng không ghi mã điểm.", "cách tránh nhầm điểm đón mà vẫn giữ tên quen thuộc"),
    ("dancevi", "Đoàn múa Hương Tràm đã may 58 bộ áo. Sau lần thử đầu, 16 bộ cần chỉnh sửa. Nhãn ghi vai diễn nhưng một vai có nhiều người thay phiên.", "cách giao đúng trang phục sau chỉnh sửa"),
    ("paper", "Tổ làm giấy Phù Sa tuyển 27 học viên. Đã có 19 người tự đánh giá là làm được giấy. Nhóm chưa thống nhất tiêu chí chấm sản phẩm.", "cách kiểm chứng kỹ năng mà vẫn tôn trọng tự đánh giá"),
    ("shade", "Sân chơi Đồng Nội có 42 ghế nghỉ. Bản đồ đánh dấu 18 ghế có bóng mát lúc sáng. Buổi chiều chưa ai đo lại và phụ huynh muốn biết chỗ chờ.", "việc kiểm tra bóng mát theo từng khung giờ"),
]

# Rotate through genres and lengths independently to avoid conflating either with a single topic.
# Empty headings allow a continuous narrative. Each genre requires a distinct transformation.
TASKS = [
    ("decision", "Write a decision memo for the project chair. Compare two options, recommend one and give a condition for reversing it.",
     "Options|Recommendation|Review", "Viết bản tham mưu cho trưởng dự án. So sánh hai phương án, chọn một và nêu điều kiện để thay đổi quyết định.",
     "Phương án|Đề xuất|Xem xét lại"),
    ("lesson", "Prepare a lesson for new trainees. Teach a principle through this case, pose a practice problem, then work through a model answer.",
     "Concept|Practice|Solution", "Soạn bài học cho học viên mới. Rút ra một nguyên tắc từ tình huống, đặt bài tập rồi giải thích lời giải mẫu.",
     "Nguyên tắc|Bài tập|Lời giải"),
    ("story", "Write a first-person short story from the viewpoint of a newcomer. Build a scene around a misunderstanding, use dialogue and end with a changed perspective. Invent characters and scenes only.",
     "", "Viết truyện ngắn ở ngôi thứ nhất theo góc nhìn của người mới đến. Dựng một cảnh hiểu nhầm, có đối thoại và kết thúc bằng sự thay đổi góc nhìn. Chỉ hư cấu nhân vật và cảnh truyện.",
     ""),
    ("letter", "Draft an open letter to concerned residents. Acknowledge a specific worry, explain the trade-off in plain language and invite feedback with a concrete question.",
     "", "Viết thư ngỏ cho cư dân đang lo lắng. Thừa nhận một mối lo cụ thể, giải thích sự đánh đổi bằng lời dễ hiểu và mời góp ý bằng một câu hỏi cụ thể.",
     ""),
    ("guide", "Write a field guide for a relief supervisor. Take them through preparation, a decision point and a fallback for an inconclusive check.",
     "Before the shift|Decision|Fallback", "Viết cẩm nang cho người phụ trách thay ca. Hướng dẫn chuẩn bị, chỉ ra lúc cần quyết định và đưa ra cách xử lý khi chưa thể kết luận.",
     "Chuẩn bị|Quyết định|Dự phòng"),
    ("debate", "Write a panel discussion script. Give two speakers different priorities, have each respond to the other's best point and let a moderator identify common ground.",
     "", "Viết kịch bản tọa đàm. Để hai người có ưu tiên khác nhau phản hồi lý lẽ mạnh nhất của nhau, rồi cho người dẫn chỉ ra điểm chung.",
     ""),
    ("audit", "Draft an evidence review for an independent auditor. Separate observations from inferences, challenge one tempting conclusion and specify a test that might disprove it.",
     "Record|Inference|Test", "Viết bản đánh giá chứng cứ cho kiểm tra viên độc lập. Tách quan sát khỏi suy luận, chất vấn một kết luận dễ mắc và đề xuất phép thử có thể bác bỏ nó.",
     "Ghi nhận|Suy luận|Kiểm chứng"),
    ("magazine", "Write a magazine feature for teenagers. Open with a puzzle, build an analogy and explain where that analogy breaks down. Return to the puzzle in the ending.",
     "", "Viết bài tạp chí cho thiếu niên. Mở bằng câu đố, dùng một phép so sánh và chỉ ra giới hạn của phép so sánh đó. Kết bài bằng cách trở lại câu đố.",
     ""),
    ("handover", "Prepare a handover for an incoming coordinator. Explain the dependency that matters most, assign a proposed owner for it and describe when to escalate.",
     "Context|Responsibilities|Escalation", "Viết bản bàn giao cho điều phối viên mới. Nêu việc cần làm trước tiên và lý do, đề xuất người phụ trách và mô tả khi nào cần báo cấp trên.",
     "Bối cảnh|Trách nhiệm|Báo cáo"),
    ("trial", "Write a pilot proposal for a skeptical funding committee. Explain what you would try on a small scale, how to measure it and what result would stop the trial.",
     "Design|Measurement|Stop rule", "Viết đề xuất thử nghiệm cho hội đồng tài trợ còn hoài nghi. Mô tả cách thử ở quy mô nhỏ, cách đo và kết quả khiến bạn dừng thử nghiệm.",
     "Thiết kế|Đo lường|Điều kiện dừng"),
    ("radio", "Create a radio explainer for commuters. Give the presenter a memorable opening, clarify a likely misconception and close with one practical takeaway. Write for the ear.",
     "", "Viết lời dẫn chương trình phát thanh cho người đang đi đường. Mở đầu dễ nhớ, làm rõ một ngộ nhận và kết bằng một điều hữu ích có thể áp dụng. Dùng lối văn nói.",
     ""),
    ("faq", "Develop a public FAQ. Answer at least four distinct questions in full paragraphs, including one hostile question and one you cannot resolve yet.",
     "", "Viết mục hỏi đáp cho công chúng. Dùng đoạn văn đầy đủ để trả lời ít nhất bốn câu hỏi khác nhau, trong đó có một câu gay gắt và một câu chưa thể giải quyết.",
     ""),
    ("training", "Write a facilitator's script for a tabletop exercise. Set up a dilemma, introduce a hypothetical complication midway and include debrief questions with teaching notes.",
     "Setup|Complication|Debrief", "Viết kịch bản cho người dẫn buổi diễn tập. Đặt tình thế khó xử, thêm một trở ngại giả định ở giữa và kết bằng câu hỏi rút kinh nghiệm kèm gợi ý cho người dạy.",
     "Tình huống|Trở ngại|Rút kinh nghiệm"),
    ("opinion", "Write an op-ed for a local newspaper. Defend a clear position, state the strongest objection fairly and make a concession before your conclusion.",
     "", "Viết bài bình luận cho báo địa phương. Bảo vệ một quan điểm rõ ràng, trình bày công bằng ý kiến phản đối mạnh nhất và thừa nhận một điểm hợp lý trước khi kết luận.",
     ""),
    ("comparison", "Write a comparative case study for managers. Contrast the likely effects of acting immediately and waiting for better evidence. Trace one second-order effect for each path.",
     "Act now|Wait|Implications", "Viết nghiên cứu tình huống cho nhà quản lý. So sánh hành động ngay với chờ thêm bằng chứng. Phân tích một hệ quả gián tiếp của mỗi lựa chọn.",
     "Làm ngay|Chờ thêm|Hệ quả"),
]

LENGTHS = [(250, 350), (320, 460), (400, 550), (500, 700), (650, 900)]


def cases():
    for i, (slug, facts, focus) in enumerate(EN + VI):
        vi = i >= len(EN)
        numbers = re.findall(r"\d+", facts)
        for j in range(5):
            kind, task, titles, task_vi, titles_vi = TASKS[(2*i + 3*j) % len(TASKS)]
            low, high = LENGTHS[(j + i // 3) % 5]
            headings = (titles_vi if vi else titles).split("|") if (titles_vi if vi else titles) else []
            intro = f"Tập trung vào {focus}." if vi else f"Focus on {focus}."
            request = (task_vi if vi else task) + " " + intro
            if vi:
                rules = (f"Viết bằng tiếng Việt, từ {low} đến {high} từ, tính cả tiêu đề. Dùng đúng cả hai số liệu "
                         "dưới dạng chữ số, giữ nguyên ý nghĩa. Không thêm dữ kiện có thật ngoài đề bài.")
                if headings:
                    rules += " Dùng các đề mục sau theo thứ tự, mỗi đề mục trên một dòng riêng. " + " / ".join(headings)
            else:
                rules = (f"Write in English, {low} to {high} words including headings. Use both figures as digits "
                         "in their original sense. Do not introduce outside facts.")
                if headings:
                    rules += " Use these headings in order, each on its own line. " + " / ".join(headings)
            parts = [request, facts, rules] if (j+i) % 2 else [facts, request, rules]
            yield Scenario(f"hl-{slug}-{kind}", kind, "vi" if vi else "en", "\n\n".join(parts),
                           expected=dict(min_words=low, max_words=high, anchors=numbers, headings=headings),
                           rubric=request, check="writing", forbidden=("*",))
