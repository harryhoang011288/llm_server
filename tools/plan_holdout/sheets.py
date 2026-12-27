"""Synthetic spreadsheet decisions with linked records, alternate scopes and independent numeric oracles."""
import csv
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations, groupby, pairwise
from io import StringIO
import random
from statistics import median_low
from typing import Callable

from tools.benchmark_workflows import workbook
from tools.plan_challenge import Scenario


@dataclass(frozen=True)
class Measure:
    slug: str
    en: str
    vi: str
    evaluate: Callable


@dataclass(frozen=True)
class Register:
    name: str
    key: str
    bucket: str
    groups: str
    fields: str
    measures: tuple


def _up(n, denominator):
    return (n + denominator - 1) // denominator


def _active(run):
    start, stop, pause, _ = run
    return (stop - start) % 1440 - pause


def _simultaneous(runs):
    spans = [(a, a + (b - a) % 1440) for a, b, _, _ in runs]
    return max(sum(start <= at < end for start, end in spans) for at, _ in spans)


def _levels(flow):
    values = [0]
    for added, drawn, lost, recovered in flow:
        values.append(values[-1] + added + recovered - drawn - lost)
    return values


def _drawdown(flow):
    values = _levels(flow)
    return max(0, max(a - b for a, b in combinations(values, 2)))


def _spill(flow):
    stored, spilled = 45, 0
    for added, drawn, lost, recovered in flow:
        stored += added + recovered
        spilled += max(0, stored - 110)
        stored = max(0, min(110, stored) - drawn - lost)
    return spilled


def _longest(flags):
    return max((len(list(run)) for value, run in groupby(flags) if value), default=0)


def _per_rider(scans):
    rides = {}
    for rider, gate, channel, fare in scans:
        rides.setdefault(rider, []).append((gate, channel, fare))
    return rides.values()


def _covered(rectangles):
    return {(i, j) for x, y, w, h in rectangles for i in range(x, x + w) for j in range(y, y + h)}


def _perimeter(rectangles):
    tiles = _covered(rectangles)
    return sum(adjacent not in tiles for x, y in tiles
               for adjacent in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)))


def _collisions(rectangles):
    return sum(x < a + c and a < x + w and y < b + d and b < y + h
               for (x, y, w, h), (a, b, c, d) in combinations(rectangles, 2))


def _weeks(rows):
    for opened, due, closed, bond in rows:
        yield date.fromisoformat(opened), date.fromisoformat(due), date.fromisoformat(closed), bond


def _workdays(rows):
    return sum((start + timedelta(days=n)).weekday() < 5 for start, _, end, _ in _weeks(rows)
               for n in range(1, (end - start).days + 1))


def _exposure(rows):
    periods = list(_weeks(rows))
    return max(sum(cost for start, _, end, cost in periods if start <= day < end)
               for day, _, _, _ in periods)


def _deviations(rows):
    errors = [value - target for value, target, _, _ in rows]
    center = median_low(errors)
    return sum(abs(error - center) for error in errors)


# Each calculation describes a business rule for any nonempty set of records.
# Ordered calculations use the record key, never the physical order of the file.
_BOOKS = (
    Register("studios", "Invoice", "Campus", "Cedar Delta Forge", "Desks Rate Paid Lag", (
        Measure("unpaid", "Outstanding fees are Desks × Rate minus Paid, floored at zero on each invoice. Add those balances.",
                "Phí còn nợ trên mỗi hóa đơn bằng Desks × Rate trừ Paid, không dưới 0. Cộng các khoản nợ.",
                lambda rows: sum(max(0, q * p - a) for q, p, a, _ in rows)),
        Measure("collection", "Find the whole percent of billed fees collected. Cap Paid at Desks × Rate per invoice, pool the capped payments and divide by all billed fees before rounding down.",
                "Tính tỷ lệ phần trăm thu phí, làm tròn xuống số nguyên. Giới hạn Paid của mỗi hóa đơn ở Desks × Rate, cộng các khoản đã giới hạn rồi chia cho toàn bộ phí phải thu.",
                lambda rows: 100 * sum(min(a, q * p) for q, p, a, _ in rows) // sum(q * p for q, p, _, _ in rows)),
        Measure("arrears", "How many desks belong to invoices over seven days late (Lag) where Paid is strictly below Desks × Rate?",
                "Có bao nhiêu bàn (Desks) trên hóa đơn trễ hơn bảy ngày (Lag) mà Paid vẫn thấp hơn Desks × Rate?",
                lambda rows: sum(q for q, p, a, days in rows if days > 7 and a < q * p)),
        Measure("penalties", "An underpaid invoice (Paid < Desks × Rate) incurs 3 credits per started week of Lag, capped at 12 per invoice. Find the combined fee.",
                "Nếu Paid < Desks × Rate thì mỗi tuần trễ bắt đầu theo Lag ngày bị phạt 3 điểm, tối đa 12 điểm một hóa đơn. Cộng tiền phạt.",
                lambda rows: sum(min(12, 3 * _up(days, 7)) for q, p, a, days in rows if a < q * p)),
        Measure("deposit", "What is the smallest flat deposit per desk that would cover every outstanding invoice independently? Each invoice would get Desks times that whole deposit on top of Paid toward Desks × Rate.",
                "Tiền cọc nguyên nhỏ nhất trên mỗi bàn để mọi hóa đơn đều đủ trả là bao nhiêu? Từng hóa đơn lấy Paid cộng Desks lần tiền cọc để trả Desks × Rate. Cọc không âm.",
                lambda rows: max(max(0, p - a // q) for q, p, a, _ in rows)),
    )),
    Register("machineroom", "Run", "Fleet", "Atlas Brio Cirrus", "StartMin EndMin Pause Pieces", (
        Measure("night-work", "Clocks use minutes since midnight. Add productive minutes only for overnight runs (EndMin earlier than StartMin), removing each Pause.",
                "Giờ ghi theo phút từ nửa đêm. Chỉ cộng phút chạy thực của ca qua đêm (EndMin nhỏ hơn StartMin), sau khi trừ Pause.",
                lambda rows: sum(_active(r) for r in rows if r[1] < r[0])),
        Measure("hourly-yield", "Find pooled Pieces per productive hour, rounded down. Elapsed minutes run from StartMin to EndMin on a 1440-minute clock, less Pause.",
                "Sản lượng Pieces mỗi giờ chạy thực khi gộp dữ liệu là bao nhiêu, làm tròn xuống? Tính từ StartMin đến EndMin theo đồng hồ 1440 phút rồi trừ Pause.",
                lambda rows: 60 * sum(r[3] for r in rows) // sum(map(_active, rows))),
        Measure("idle-blocks", "Billing rounds each productive run up to a multiple of 15 minutes. How many unused minutes are billed? Use StartMin to EndMin wrapping at 1440, less Pause.",
                "Từng ca tính tiền theo bội số 15 phút làm tròn lên. Cộng số phút đã tính tiền nhưng không dùng. Ca từ StartMin đến EndMin, qua 1440 thì quay về 0, trừ Pause.",
                lambda rows: sum(-_active(r) % 15 for r in rows)),
        Measure("slow-pieces", "How many Pieces came from runs taking strictly more than four productive minutes per piece? From StartMin to EndMin wrap at 1440, then deduct Pause.",
                "Bao nhiêu sản phẩm Pieces thuộc ca mất hơn bốn phút thực chạy cho mỗi sản phẩm? Từ StartMin tới EndMin, vòng ngày ở 1440, trừ Pause.",
                lambda rows: sum(r[3] for r in rows if _active(r) > 4 * r[3])),
        Measure("concurrency", "All runs start on one date. Find the peak number simultaneously occupying a machine, including pauses. StartMin is inclusive, EndMin exclusive, with midnight at 1440.",
                "Mọi ca bắt đầu cùng ngày. Tìm số ca chiếm máy đồng thời cao nhất kể cả lúc nghỉ. Tính từ StartMin đến trước EndMin, qua nửa đêm ở phút 1440.",
                _simultaneous),
    )),
    Register("cistern", "Step", "Circuit", "Birch Maple Spruce", "Feed Draw Loss Return", (
        Measure("initial-stock", "Process Step ascending. Each net movement equals Feed + Return − Draw − Loss. What minimum nonnegative opening level keeps all closing levels nonnegative?",
                "Đi theo Step tăng dần. Mức thay đổi mỗi bước là Feed + Return − Draw − Loss. Cần dự trữ ban đầu ít nhất bao nhiêu để cuối mọi bước đều không âm?",
                lambda rows: -min(_levels(rows))),
        Measure("storage-swing", "From zero accumulate Feed + Return − Draw − Loss in ascending Step order without clipping. Report the distance between the highest and lowest levels, including the opening level.",
                "Từ 0 cộng dồn Feed + Return − Draw − Loss theo Step tăng dần, cho phép âm. Tìm chênh lệch giữa mức cao nhất và thấp nhất, kể cả mức đầu kỳ.",
                lambda rows: max(_levels(rows)) - min(_levels(rows))),
        Measure("drawdown", "Accumulate Feed + Return − Draw − Loss by ascending Step from zero, allowing negatives. Find the largest decline from any level to a later one. Include opening zero and use zero if never down.",
                "Theo Step tăng dần, từ 0 cộng dồn Feed + Return − Draw − Loss và cho phép âm. Tìm mức giảm lớn nhất từ một mốc đến mốc sau, kể cả mốc đầu. Không giảm thì ghi 0.",
                _drawdown),
        Measure("drain-streak", "In ascending Step order, find the longest uninterrupted run where Draw + Loss exceeds Feed + Return. Use only retained steps, closing gaps in Step, and zero if none.",
                "Xếp Step tăng dần, bỏ qua khoảng trống giữa các mã. Có nhiều nhất bao nhiêu bước liên tiếp mà Draw + Loss lớn hơn Feed + Return? Không có thì ghi 0.",
                lambda rows: _longest(b + c > a + d for a, b, c, d in rows)),
        Measure("spill", "Start with 45 litres and process Step ascending. Add Feed and Return, discard anything above 110, then remove Draw and Loss without going below zero. How many litres were discarded?",
                "Bắt đầu với 45 lít, đi theo Step tăng dần. Cộng Feed và Return, bỏ lượng vượt 110 rồi trừ Draw và Loss nhưng không để mức nước âm. Cộng số lít đã bỏ.",
                _spill),
    )),
    Register("bindery", "Edition", "Press", "Ink Jade Umber", "Copies Pages Colour Binding", (
        Measure("duplex", "With duplex printing and each copy starting on a fresh sheet, how many sheets are needed for all Copies of each title with Pages pages?",
                "In hai mặt, mỗi bản bắt đầu bằng tờ mới. Cần bao nhiêu tờ cho tất cả Copies bản của mỗi tựa có Pages trang?",
                lambda rows: sum(q * _up(p, 2) for q, p, _, _ in rows)),
        Measure("blank-pages", "Each individual copy must be padded to a multiple of 16 pages. Across all Copies, how many blank pages must be added beyond Pages?",
                "Mỗi bản phải đủ số trang là bội số 16. Cộng số trang trắng phải chèn thêm ngoài Pages cho toàn bộ Copies.",
                lambda rows: sum(q * (-p % 16) for q, p, _, _ in rows)),
        Measure("colour-bill", "Each copy costs 1 per monochrome page and 3 per colour page plus Binding. Colour is included in Pages. Price all Copies together.",
                "Mỗi bản tốn 1 cho một trang đen trắng, 3 cho một trang màu và thêm phí Binding. Pages đã bao gồm Colour trang màu. Tính chi phí cho mọi Copies.",
                lambda rows: sum(q * (p + 2 * colour + binding) for q, p, colour, binding in rows)),
        Measure("volume-credit", "Give 1 credit per monochrome page on copies after the first ten of each edition. How many credits are due? Copies is quantity and Pages includes Colour.",
                "Từ bản thứ 11 của mỗi tựa trở đi, mỗi trang đen trắng được hoàn 1 điểm. Copies là số bản, Pages đã gồm Colour. Cần hoàn bao nhiêu điểm?",
                lambda rows: sum(max(0, q - 10) * (p - c) for q, p, c, _ in rows)),
        Measure("binding-switch", "A subcontractor charges 75 per edition instead of Binding per copy. Choose the cheaper route independently per edition. What savings over in-house binding are possible?",
                "Gia công ngoài tốn 75 mỗi tựa thay vì Binding mỗi bản. Với mỗi tựa, chọn bên rẻ hơn. Tiết kiệm được bao nhiêu so với tự đóng mọi Copies?",
                lambda rows: sum(max(0, q * binding - 75) for q, _, _, binding in rows)),
    )),
    Register("jury", "Entry", "Round", "Amber Coral Pearl", "JudgeA JudgeB JudgeC JudgeD", (
        Measure("trimmed-panel", "For each entry discard exactly one largest and one smallest judge score, even in ties. Add the two retained scores across entries.",
                "Từng bài loại đúng một điểm cao nhất và một điểm thấp nhất của ban giám khảo, kể cả khi hòa. Cộng hai điểm còn lại của mọi bài.",
                lambda rows: sum(sum(sorted(row)[1:3]) for row in rows)),
        Measure("quorum", "How many entries have at least three of the four scores at 70 or above and no score below 45?",
                "Bao nhiêu bài có ít nhất ba trong bốn điểm từ 70 trở lên và không điểm nào dưới 45?",
                lambda rows: sum(min(row) >= 45 and sorted(row)[1] >= 70 for row in rows)),
        Measure("judge-gap", "Pool scores vertically for each judge. What is the gap between the most generous and least generous judge totals?",
                "Cộng điểm theo cột của từng giám khảo. Chênh lệch giữa người cho nhiều điểm nhất và người cho ít nhất là bao nhiêu?",
                lambda rows: max(map(sum, zip(*rows))) - min(map(sum, zip(*rows)))),
        Measure("double-weight", "JudgeC has twice the weight of each other judge. Find the weighted mean over all entries, rounding down only at the end.",
                "Điểm JudgeC có trọng số gấp đôi từng giám khảo khác. Lấy bình quân có trọng số trên mọi bài, chỉ làm tròn xuống lúc cuối.",
                lambda rows: sum(sum(row) + row[2] for row in rows) // (5 * len(rows))),
        Measure("pair-disputes", "Within each entry examine all six unordered pairs of judges. How many pair observations differ by at least 25 points in absolute value across entries?",
                "Xét sáu cặp giám khảo không phân thứ tự của từng bài. Cộng số lượt cặp chấm lệch nhau ít nhất 25 điểm trên tất cả các bài.",
                lambda rows: sum(abs(a - b) >= 25 for r in rows for a, b in combinations(r, 2))),
    )),
    Register("gatehouse", "Scan", "Concourse", "East North West", "Rider Gate Channel Fare", (
        Measure("multi-channel", "How many distinct riders used more than one payment Channel? Match Rider exactly.",
                "Có bao nhiêu Rider khác nhau dùng từ hai kênh Channel trở lên? Ghép đúng mã Rider.",
                lambda rows: sum(len({c for _, c, _ in rides}) > 1 for rides in _per_rider(rows))),
        Measure("gate-pairs", "For each Rider form all unordered pairs of different gates they visited, once per rider and pair. Add the pair counts.",
                "Với mỗi Rider, ghép mọi cặp Gate khác nhau đã đi qua, không phân thứ tự. Mỗi cặp chỉ tính một lần mỗi người. Cộng số cặp.",
                lambda rows: sum(len(list(combinations(set(g for g, _, _ in rides), 2))) for rides in _per_rider(rows))),
        Measure("fare-cap", "Cap each Rider's combined Fare at 40 credits. How much of the original charges must be refunded across riders?",
                "Mỗi Rider chỉ phải trả tối đa 40 điểm khi gộp các Fare. Phải hoàn bao nhiêu điểm cho mọi người?",
                lambda rows: sum(max(0, sum(p for _, _, p in rides) - 40) for rides in _per_rider(rows))),
        Measure("repeat-scans", "How many scans remain beyond the first occurrence of each distinct (Rider, Gate, Channel) combination? Disregard Fare.",
                "Có bao nhiêu lượt quét lặp ngoài lần đầu của từng bộ (Rider, Gate, Channel)? Không xét Fare.",
                lambda rows: len(rows) - len({r[:3] for r in rows})),
        Measure("payment-changes", "For each Rider read Scan in ascending order and tally changes in Channel between adjacent retained scans. Combine the tallies.",
                "Theo từng Rider, đọc Scan tăng dần và ghi một lần mỗi khi Channel thay đổi giữa hai lượt kề nhau còn giữ. Cộng các lần đổi.",
                lambda rows: sum(a[1] != b[1] for rides in _per_rider(rows) for a, b in pairwise(rides))),
    )),
    Register("weather", "Reading", "Ridge", "Dune Fern Moss", "MinC MaxC RainMM WindKph", (
        Measure("degree-days", "Compute twice the cooling degree days above 20 °C. For each reading add the positive part of MinC + MaxC − 40.",
                "Tính hai lần số độ ngày làm mát trên 20 °C. Với từng lần đo chỉ cộng phần dương của MinC + MaxC − 40.",
                lambda rows: sum(max(0, low + high - 40) for low, high, _, _ in rows)),
        Measure("storm-run", "Order by Reading ascending and ignore gaps in the codes. How long is the longest consecutive run with both RainMM ≥ 5 and WindKph ≥ 25? Use zero for none.",
                "Theo Reading tăng dần và bỏ qua chỗ khuyết mã, chuỗi liên tiếp dài nhất vừa có RainMM ≥ 5 vừa có WindKph ≥ 25 gồm bao nhiêu lần đo? Nếu không có, ghi 0.",
                lambda rows: _longest(rain >= 5 and wind >= 25 for _, _, rain, wind in rows)),
        Measure("thermal-shock", "Arrange retained readings by increasing Reading. Find the largest absolute change in MaxC between neighboring readings.",
                "Sắp mã Reading còn lại tăng dần. Tìm độ thay đổi tuyệt đối lớn nhất của MaxC giữa hai lần đo kề nhau.",
                lambda rows: max(abs(a[1] - b[1]) for a, b in pairwise(rows))),
        Measure("wind-quantile", "Which WindKph is at the nearest-rank 80th percentile? Sort ascending, retain duplicates and use position ceil(0.8 × n), starting at one.",
                "Tìm phân vị 80 của WindKph theo thứ hạng. Xếp tăng dần, giữ các giá trị lặp và lấy vị trí 0,8 × n làm tròn lên, bắt đầu từ 1.",
                lambda rows: sorted(r[3] for r in rows)[_up(4 * len(rows), 5) - 1]),
        Measure("wet-front", "When retained readings are sorted by Reading ascending, what is the most rain in any two adjacent readings combined? Use RainMM.",
                "Theo mã Reading còn lại tăng dần, lượng RainMM gộp cao nhất trong hai lần đo liền nhau là bao nhiêu?",
                lambda rows: max(a[2] + b[2] for a, b in pairwise(rows))),
    )),
    Register("alignment", "Gauge", "Bench", "Clay Flint Slate", "Measured Target Below Above", (
        Measure("excess", "The permissible interval is [Target − Below, Target + Above]. Add the distance of each Measured value to its nearest point inside that interval, including zero for acceptable values.",
                "Miền cho phép là [Target − Below, Target + Above]. Cộng khoảng cách từ Measured đến điểm gần nhất trong miền, bằng 0 nếu đã đạt.",
                lambda rows: sum(max(0, t - low - x, x - t - high) for x, t, low, high in rows)),
        Measure("square-error", "Calculate mean squared error of Measured relative to Target, rounded down after averaging.",
                "Lấy bình quân các bình phương sai số Measured so với Target, làm tròn xuống lúc cuối.",
                lambda rows: sum((x - t) ** 2 for x, t, _, _ in rows) // len(rows)),
        Measure("shared-offset", "A single signed integer adjustment is added to every Measured value. Minimize the combined absolute deviation from Target and report that minimum deviation.",
                "Cộng cùng một số nguyên có dấu vào mọi Measured để độ lệch tuyệt đối cộng gộp so với Target nhỏ nhất. Báo độ lệch nhỏ nhất sau chỉnh.",
                _deviations),
        Measure("tighter-spec", "How many readings pass the inclusive interval [Target − Below, Target + Above] but fail after moving both boundaries inward by one?",
                "Có bao nhiêu Measured nằm trong [Target − Below, Target + Above] kể cả hai đầu nhưng trượt nếu thu mỗi đầu vào một đơn vị?",
                lambda rows: sum(x in (t - lo, t + hi) for x, t, lo, hi in rows)),
        Measure("calibration-span", "Find the width of the smallest interval containing every signed error Measured − Target.",
                "Tìm độ rộng của khoảng ngắn nhất chứa toàn bộ sai số có dấu Measured − Target.",
                lambda rows: max(x - t for x, t, _, _ in rows) - min(x - t for x, t, _, _ in rows)),
    )),
    Register("floorplan", "Panel", "Deck", "Aft Bow Port", "X Y Width Height", (
        Measure("union", "Panels are axis-aligned rectangles with lower left (X,Y). Find the area covered by at least one panel, treating overlap only once.",
                "Các tấm là hình chữ nhật song song trục, góc dưới trái (X,Y). Tính diện tích được ít nhất một tấm che, vùng chồng chỉ tính một lần.",
                lambda rows: len(_covered(rows))),
        Measure("recoat", "For rectangular panels extending right and up from (X,Y), how much area is painted beyond the first coat? Triple coverage contributes twice its area.",
                "Các tấm chữ nhật trải sang phải và lên trên từ (X,Y). Diện tích sơn thêm ngoài lớp đầu là bao nhiêu? Vùng ba lớp đóng góp hai lần diện tích.",
                lambda rows: sum(w * h for _, _, w, h in rows) - len(_covered(rows))),
        Measure("bounding-box", "What is the area of the smallest axis-parallel rectangle enclosing the panels? Each panel starts at lower left (X,Y) and extends by Width and Height.",
                "Diện tích hình chữ nhật song song trục nhỏ nhất bao tất cả tấm là bao nhiêu? Mỗi tấm có góc dưới trái (X,Y), rộng Width và cao Height.",
                lambda rows: (max(x + w for x, _, w, _ in rows) - min(r[0] for r in rows))
                             * (max(y + h for _, y, _, h in rows) - min(r[1] for r in rows))),
        Measure("panel-overlap", "How many unordered pairs of panels overlap with positive area? Each starts at (X,Y) extending right and up. Ignore contacts only at edges and corners.",
                "Có bao nhiêu cặp tấm không phân thứ tự chồng lên nhau với diện tích dương? Tấm trải sang phải và lên từ (X,Y). Chạm cạnh hay góc không tính.",
                _collisions),
        Measure("edging", "Axis-aligned rectangles start at lower left (X,Y). Find the perimeter of their union, including edges of holes but excluding every internal seam.",
                "Hình chữ nhật song song trục có góc dưới trái (X,Y). Tìm chu vi phần hợp, tính cả mép lỗ trống nhưng bỏ mọi đường ghép nội bộ.",
                _perimeter),
    )),
    Register("permits", "Permit", "Desk", "Fox Lynx Otter", "Opened Due Closed Bond", (
        Measure("workdays", "Across permits, add the Monday–Friday days after Opened through Closed inclusive. Ignore holidays and use ISO dates.",
                "Cộng số ngày từ thứ Hai tới thứ Sáu sau Opened đến hết Closed của từng giấy phép, bỏ qua ngày lễ. Ngày theo chuẩn ISO.",
                _workdays),
        Measure("weekend-roll", "Move weekend deadlines (Due) to the following Monday. How many calendar days of extension does that grant across all permits?",
                "Nếu Due rơi vào cuối tuần thì chuyển sang thứ Hai kế tiếp. Cộng số ngày lịch được gia hạn của tất cả giấy phép.",
                lambda rows: sum((0, 0, 0, 0, 0, 2, 1)[d.weekday()] for _, d, _, _ in _weeks(rows))),
        Measure("bond-days", "Each late closure locks the Bond for every calendar day past Due until Closed. Find the combined bond-days with early closures contributing zero.",
                "Mỗi hồ sơ đóng muộn giữ lại Bond cho từng ngày lịch trễ từ sau Due đến hết Closed. Cộng số tiền nhân ngày bị giữ. Đóng sớm tính 0.",
                lambda rows: sum(max(0, (closed - due).days) * bond for _, due, closed, bond in _weeks(rows))),
        Measure("month-carry", "How much Bond belongs to permits closed in a different calendar month from the one in which they opened? Use Closed and Opened.",
                "Cộng Bond của các giấy phép có tháng dương lịch của Closed khác tháng của Opened.",
                lambda rows: sum(bond for start, _, end, bond in _weeks(rows) if start.month != end.month)),
        Measure("bond-peak", "Find the greatest simultaneous value of active bonds. A Bond is active from Opened inclusive up to but excluding Closed.",
                "Tìm mức Bond cộng gộp đang hoạt động cao nhất tại cùng một thời điểm. Tính từ đầu ngày Opened đến ngay trước ngày Closed.",
                _exposure),
    )),
)


def _observation(register, rng):
    """Correlate the fields where necessary, keeping clocks, dates and constraints physically valid."""
    draw = rng.randint
    if register == "studios":
        desks, rate = draw(1, 8), draw(11, 34)
        return desks, rate, draw(0, desks * rate * 3 // 2), draw(0, 39)
    if register == "machineroom":
        start, length = draw(890, 1420), draw(70, 330)
        return start, (start + length) % 1440, draw(0, 35), draw(16, 75)
    if register == "cistern":
        return draw(8, 75), draw(24, 81), draw(0, 8), draw(2, 24)
    if register == "bindery":
        pages = draw(8, 95)
        return draw(2, 26), pages, draw(0, pages), draw(2, 12)
    if register == "jury":
        return tuple(draw(40, 99) for _ in range(4))
    if register == "gatehouse":
        return (rng.choice(("Ivo", "Nia", "Paz", "Ruy")), rng.choice(("Lake", "Mill", "Oak")),
                rng.choice(("Cash", "Card", "App")), draw(8, 35))
    if register == "weather":
        low = draw(6, 24)
        return low, low + draw(4, 21), draw(0, 15), draw(5, 60)
    if register == "alignment":
        target, below, above = draw(40, 160), draw(2, 8), draw(2, 8)
        return target + rng.choice((-below, above, draw(-14, 14), draw(-14, 14))), target, below, above
    if register == "floorplan":
        return draw(0, 7), draw(0, 7), draw(1, 5), draw(1, 5)
    if register == "permits":
        start = rng.choice((date(2024, 2, 15), date(2025, 12, 19))) + timedelta(days=draw(0, 22))
        due = start + timedelta(days=draw(2, 12))
        closed = start + timedelta(days=draw(1, 20))
        return start.isoformat(), due.isoformat(), closed.isoformat(), draw(20, 120)
    raise ValueError(register)


def _sample(book, rng, count):
    groups = book.groups.split()
    labels = (groups * count)[:count]
    rng.shuffle(labels)
    keys = rng.sample(range(1100, 9900), count)
    return [(f"{book.key[:2].upper()}-{serial}", group, "Posted", *_observation(book.name, rng))
            for serial, group in zip(keys, labels)]


def _table(book, rng, rows, indices):
    columns = (book.key, book.bucket, "Status", *book.fields.split())
    order = rng.sample(indices, len(indices))
    return [[row[i] for i in order] for row in [columns, *rng.sample(rows, len(rows))]]


def _csv(rows, delimiter=","):
    buf = StringIO(newline="")
    csv.writer(buf, delimiter=delimiter, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode("utf-8")


def _run(book, measure, lens, vi, flip):
    """Vary the decision as well as the data. Reject samples where ignoring the key distinction is harmless."""
    slug = f"hs-{measure.slug}-{lens}"
    rng = random.Random(slug)
    rules = measure.vi if vi else measure.en
    evidence = ()
    check = "number"
    flat = f"{book.name}.csv"
    excel = f"{book.name}.xlsx"
    fields = (0, 3, 4, 5, 6)

    def score(rows):
        return measure.evaluate([row[3:] for row in sorted(rows)])

    for _ in range(500):
        if lens == "scope":
            rows = _sample(book, rng, 12)
            for i in rng.sample(range(12), 4):
                rows[i] = (*rows[i][:2], rng.choice(("Review", "Void")), *rows[i][3:])
            omit = rng.choice(book.groups.split())
            selected = [r for r in rows if r[2] == "Posted" and r[1] != omit]
            expected = score(selected)
            if not expected or expected in (score(rows), score([r for r in rows if r[1] != omit]),
                                             score([r for r in rows if r[2] == "Posted"])):
                continue
            files = ((flat, _csv(_table(book, rng, rows, tuple(range(7))), ";" if flip else ",")),)
            lead = (f"Trong {flat}, giữ Status = Posted rồi loại {book.bucket} mang tên {omit}." if vi else
                    f"From {flat} keep Posted rows in Status, then exclude {omit} from {book.bucket}.")
            end = "Chỉ ghi kết quả bằng số." if vi else "Reply with the number alone."
            rubric = f"Keep Posted and remove {omit} from {book.bucket}."
        elif lens == "change":
            prior, trial = (_sample(book, rng, rng.randint(5, 8)) for _ in range(2))
            expected = score(trial) - score(prior)
            if not expected:
                continue
            tabs = [("Prior", _table(book, rng, prior, fields)), ("Trial", _table(book, rng, trial, fields))]
            files = ((excel, workbook(dict(reversed(tabs) if flip else tabs))),)
            evidence = ("sheet Prior", "sheet Trial")
            lead = (f"Mở {excel} rồi tính riêng cho trang Prior và trang Trial." if vi else
                    f"Use {excel} and evaluate sheet Prior, then sheet Trial independently.")
            end = ("Chỉ ghi một số bằng kết quả Trial trừ kết quả Prior, giữ dấu nếu âm." if vi else
                   "Return just the signed change, Trial minus Prior.")
            rubric = "Evaluate each worksheet separately. Subtract Prior from Trial."
        elif lens == "link":
            rows = _sample(book, rng, 11)
            n = rng.randint(4, 7)
            for i in range(n, 9):
                rows[i] = (*rows[i][:2], "Review", *rows[i][3:])
            # The last two keys appear on opposite sides only. In particular,
            # the unmatched detail is Posted and must not enter the result.
            valid = rows[:n]
            if not score(valid) or score(valid) == score(rows[:9]):
                continue
            left, right = f"{book.name}-log.csv", f"{book.name}-detail.xlsx"
            log = _table(book, rng, rows[:10], (0, 1, 3, 4))
            detail = _table(book, rng, [*rows[:9], rows[10]], (0, 2, 5, 6))
            pair = ((left, _csv(log)), (right, workbook({"Details": detail})))
            files = pair[::-1] if flip else pair
            evidence = (left, right)
            lead = (f"Ghép {left} với {right} theo mã {book.key} trùng chính xác rồi chỉ lấy các cặp có Status = Posted."
                    if vi else f"Match {left} to {right} on exact {book.key}, then keep only matched rows with Status = Posted.")
            end = ("Chỉ trả một đối tượng JSON, matched là số cặp giữ lại và value là kết quả." if vi else
                   "Give only a JSON object with matched for the retained pair count and value for the result.")
            check, expected = "json", {"matched": n, "value": score(valid)}
            rubric = f"Inner join by {book.key}, keep Posted, report retained cardinality and result."
        elif lens == "leader":
            rows = _sample(book, rng, 15)
            by_group = {key: score([r for r in rows if r[1] == key]) for key in book.groups.split()}
            if len(set(by_group.values())) == 1:
                continue
            best = (min if flip else max)(by_group.values())
            check, expected = "exact", min(k for k in by_group if by_group[k] == best)
            files = ((flat, _csv(_table(book, rng, rows, (0, 1, 3, 4, 5, 6)))),)
            lead = (f"Đọc {flat} rồi tính riêng chỉ tiêu sau cho từng {book.bucket}." if vi else
                    f"Read {flat}, then evaluate this metric separately for every {book.bucket}.")
            order = "lowest" if flip else "highest"
            lead_vi = "thấp nhất" if flip else "cao nhất"
            end = (f"Chỉ ghi tên {book.bucket} có kết quả {lead_vi}. Nếu hòa, lấy tên đứng trước theo A–Z."
                   if vi else f"Return only the {book.bucket} with the {order} result. Break ties by name A to Z.")
            rubric = f"Compare the {book.bucket} metrics, choose the {order}, breaking ties alphabetically."
        elif lens == "omission":
            rows = _sample(book, rng, rng.randint(5, 7))
            options = {r[0]: score(rows[:i] + rows[i+1:]) for i, r in enumerate(rows)}
            if len(set(options.values())) == 1:
                continue
            best = (max if flip else min)(options.values())
            chosen = min(k for k in options if options[k] == best)
            check, expected = "json", {"omit": chosen, "after": best}
            files = ((excel, workbook({"Review": _table(book, rng, rows, fields)})),)
            lead = (f"Trong {excel}, thử bỏ đúng một dòng rồi tính lại trên phần còn lại cho từng lựa chọn." if vi else
                    f"In {excel}, omit exactly one record at a time, then recompute on the remaining records.")
            order = "largest" if flip else "smallest"
            lead_vi = "lớn nhất" if flip else "nhỏ nhất"
            end = (f"Chọn kết quả {lead_vi}, nếu hòa lấy mã bị bỏ nhỏ nhất theo A–Z. Chỉ ghi JSON với omit là mã "
                   f"{book.key} bị bỏ và after là kết quả sau khi bỏ." if vi else
                   f"Choose the {order} result, breaking ties by the first omitted code A to Z. "
                   f"Reply only with JSON keys omit (removed {book.key}) and after (result without it).")
            rubric = f"Evaluate every single exclusion. Choose the {order} result, then the smallest excluded {book.key}."
        else:
            raise ValueError(lens)
        return Scenario(slug, measure.slug, "vi" if vi else "en", f"{lead} {rules} {end}",
                        expected=expected, check=check, files=files, tools=("analyze_table", "calculator"),
                        required=("analyze_table",), evidence=evidence, rubric=f"{rubric} {measure.en}")
    raise ValueError(f"No discriminating fixture for {slug}")


def cases():
    """Fifty calculations, each applied to five distinct data and decision problems."""
    for i, book in enumerate(_BOOKS):
        for j, measure in enumerate(book.measures):
            for k, lens in enumerate(("scope", "change", "link", "leader", "omission")):
                yield _run(book, measure, lens, (i + j + k) % 2 == 1, (2 * i + j + k) % 3 == 1)
