"""Verify typed row metrics at endpoint, duration, rounding and input-safety boundaries."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from llmserver.plan_row_time import bind


def measure(metric, *rows):
    return bind(metric, tuple(rows[0]))(list(rows))


@pytest.mark.parametrize("clause,expected", [
    ("after Signed through Settled inclusive", 11),
    ("between Signed (exclusive) and Settled (inclusive)", 11),
    ("from Signed inclusive to Settled inclusive", 12),
    ("from Signed exclusive to Settled exclusive", 10),
    ("from Signed inclusive to Settled exclusive", 11),
])
def test_weekdays_cross_the_year_and_use_both_boundaries(clause, expected):
    assert measure(f"Sum working days {clause}. Ignore holidays.",
                   {"Signed": date(2023, 12, 29), "Settled": "2024-01-15"}) == expected


def test_vietnamese_calendar_skip_the_weekend_include_leap_day():
    body = "Tính tổng ngày làm việc sau Tạo đến hết Xong, bỏ qua ngày lễ."
    assert measure(body, {"Tạo": "2024-02-28", "Xong": datetime(2024, 3, 3)},
                   {"Tạo": "2024-03-04", "Xong": date(2024, 3, 4)}) == 2


def test_weekend_extension_and_calendar_carry():
    rows = [{"Ngày": "2021-12-31", "Cuối": "2022-01-02", "Nợ": "2,75"},
            {"Ngày": "2022-01-01", "Cuối": "2022-01-08", "Nợ": 5},
            {"Ngày": "2022-01-02", "Cuối": "2022-01-03", "Nợ": 6}]
    assert measure("Roll weekend dates (Cuối) to next Monday. Sum calendar days added.", *rows) == 3
    assert measure("Nếu Cuối rơi vào cuối tuần thì dời sang thứ Hai tiếp theo. Tính tổng số ngày lịch được gia hạn.",
                   *rows) == 3
    assert measure("Sum Nợ when Ngày and Cuối fall in different calendar months.", *rows) == Decimal("2.75")
    assert measure("Cộng Nợ có tháng dương lịch của Cuối khác tháng của Ngày.", *rows) == Decimal("2.75")


def test_weighted_lateness_uses_elapsed_days_with_a_per_row_floor():
    prompt = "Add LateFee times calendar days after Limit through Paid, counting early payments as zero."
    assert measure(prompt, {"Limit": "2024-02-28", "Paid": "2024-03-01", "LateFee": 1.05},
                   {"Limit": "2024-04-04", "Paid": "2024-04-01", "LateFee": 8}) == Decimal("2.10")


@pytest.mark.parametrize("metric", [
    "Find maximum concurrent sum of Debt from Begin inclusive until Maturity exclusive.",
    "Peak concurrency weighted by Debt from Begin inclusive up to but excluding Maturity.",
    "Find the highest concurrent value of active debts. A Debt is active from Begin inclusive to before Maturity.",
    "Tính tổng Debt cao nhất đồng thời từ Begin đến trước Maturity.",
])
def test_peak_tied_events_cancel_and_empty_intervals_add_nothing(metric):
    rows = [{"Maturity": "2026-07-07", "Debt": 12, "Begin": "2026-07-04"},
            {"Maturity": "2026-07-05", "Debt": "9.05", "Begin": "2026-07-01"},
            {"Maturity": "2026-07-04", "Debt": 9, "Begin": "2026-06-27"},
            {"Maturity": "2026-07-05", "Debt": 99, "Begin": "2026-07-05"}]
    assert measure(metric, *rows) == Decimal("21.05")
    assert measure(metric, *reversed(rows)) == Decimal("21.05")


WINDOW = "From ClockIn to ClockOut wrapping at 1440 minutes, subtract Rest."
CLOCKS = ({"ClockOut": 42, "Units": 15, "ClockIn": "1402", "Rest": 5, "Rate": 6.5},
          {"ClockOut": 801, "Units": 7, "ClockIn": 751, "Rest": 15, "Rate": 21})


@pytest.mark.parametrize("metric,result", [
    ("Total net minutes. " + WINDOW, 110),
    (WINDOW + " Calculate combined Units per working hour, round down.", 12),
    ("Tính Units mỗi giờ hoạt động khi gộp dữ liệu, làm tròn xuống. "
     "Từ ClockIn tới ClockOut, qua nửa đêm ở phút 1440, trừ Rest.", 12),
    ("Time-weighted mean of Rate by net minutes rounded down. " + WINDOW, 11),
    ("Tính trung bình có trọng số của Rate theo phút hoạt động làm tròn xuống. "
     "Từ ClockIn đến ClockOut theo đồng hồ 1440 phút rồi trừ Rest.", 11),
    ("Round each active shift up to a multiple of 20 minutes. Sum unused billed minutes. " + WINDOW, 10),
    ("How many Units came from shifts taking more than five net minutes per unit? " + WINDOW, 0),
    ("Bao nhiêu đơn vị Units thuộc ca mất hơn bốn phút hoạt động cho mỗi đơn vị? "
     "Từ ClockIn tới ClockOut, vòng ngày ở 1440, trừ Rest.", 22),
    ("Times are minutes since midnight. Sum active minutes for overnight shifts "
     "(ClockOut < ClockIn), minus Rest.", 75),
    ("Tính theo phút từ nửa đêm. Chỉ cộng phút hoạt động của ca qua đêm "
     "(ClockOut nhỏ hơn ClockIn), trừ Rest.", 75),
])
def test_break_deducted_once_before_per_row_and_pooled_operations(metric, result):
    assert measure(metric, *CLOCKS) == result


def test_slow_units_use_a_strict_threshold_and_count_units_instead_of_rows():
    row = dict(CLOCKS[1], Units=5)
    prompt = "How many Units came from runs taking strictly more than 5 net minutes per unit? " + WINDOW
    assert measure(prompt, *CLOCKS, row) == 5


def test_overlapping_shifts_crossing_midnight_are_not_folded_onto_the_first_morning():
    prompt = ("All shifts start on the same day. Find maximum concurrency including breaks. "
              "Arrive inclusive and Leave exclusive, with midnight at 1440.")
    assert measure(prompt, {"Arrive": 1, "Leave": 99}, {"Arrive": 99, "Leave": 100},
                   {"Arrive": 1300, "Leave": 43}, {"Arrive": 1320, "Leave": 21}) == 2


@pytest.mark.parametrize("question", [
    "Total net minutes. From ClockIn to ClockOut, less Rest.",
    "Total net minutes. From ClockIn to ClockOut wrapping at 720, deduct Rest.",
    "Total net minutes. From ClockIn to ClockIn wrapping at 1440, less Rest.",
    "Total net minutes. From ClockIn to ClockOut wrapping at 1440, less Missing.",
    "Pooled Units per net hour, rounded up. " + WINDOW,
    "How many Units came from runs taking at least five net minutes per unit? " + WINDOW,
    "How many Units came from runs taking more than five net minutes per crate? " + WINDOW,
    "Sum active minutes. " + WINDOW + " Ignore short runs.",
    "Sum active minutes but do not deduct breaks. " + WINDOW,
    "Maximum concurrent sum of Units from ClockIn inclusive to ClockOut inclusive.",
    "Find the greatest simultaneous value of active rentals. A Rate is active from ClockIn inclusive to ClockOut exclusive.",
    "Sum weekdays after ClockIn through ClockOut inclusive. Exclude holidays.",
    "Sum business days from ClockIn to ClockOut.",
    "DROP TABLE. " + WINDOW,
])
def test_unsupported_qualifiers_fields_and_units_do_not_bind(question):
    assert bind(question, tuple(CLOCKS[0])) is None


def test_duplicate_casefolded_headers_are_ambiguous():
    assert bind("Total net minutes. " + WINDOW, (*CLOCKS[0], "REST")) is None


@pytest.mark.parametrize("change", [
    {"ClockIn": 1440}, {"ClockIn": -5}, {"ClockOut": True}, {"ClockOut": 1402}, {"ClockIn": 1.5},
    {"Rest": None}, {"Rest": 81}, {"Rest": -1}, {"Units": float("nan")}, {"Units": "25.000"},
    {"Units": 10**16}, {"Units": float("inf")}, {"Units": "5%"}, {"Rest": 80, "Units": 0},
])
def test_refuse_unsafe_clock_data(change):
    metric = bind("Report pooled Units per productive hour rounded down. " + WINDOW, tuple(CLOCKS[0]))
    with pytest.raises(ValueError):
        metric([dict(CLOCKS[0], **change)])


@pytest.mark.parametrize("finish", [
    None, "2022-02-29", "10/12/2022", "2024-01-01", "2024-02-01 00:30",
    datetime(2024, 2, 1, 0, 30), datetime(2024, 2, 1, tzinfo=timezone.utc),
])
def test_missing_ambiguous_or_reversed_dates_fail(finish):
    metric = bind("Sum weekdays after A through B inclusive. Ignore holidays.", ("A", "B"))
    with pytest.raises(ValueError):
        metric([{"A": "2024-01-29", "B": finish}])


def test_missing_header_in_records_is_not_a_zero():
    metric = bind("Peak concurrent count from `Checked In` inclusive to Exit exclusive.", ("Checked In", "Exit"))
    assert metric([{"Checked In": date(2025, 1, 20), "Exit": date(2025, 1, 21)}]) == 1
    with pytest.raises(ValueError):
        metric([{"Exit": date(2025, 1, 21)}])
    with pytest.raises(ValueError):
        metric([])
