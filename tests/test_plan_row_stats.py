"""Bind only fully specified statistics, and reject unreadable or ambiguous observations."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from llmserver.plan_row_stats import bind


def result(text, rows):
    calculate = bind(text, tuple(rows[0]))
    assert calculate
    value = calculate(rows)
    assert type(value) in (int, Decimal)
    return value


@pytest.mark.parametrize("text,expected", [
    ("What is the mean squared difference between Estimate and Actual?", Decimal("2.5")),
    ("Calculate MSE of Estimate vs. Actual, rounded down at the end.", 2),
    ("Tính trung bình bình phương sai số estimate so với actual, làm tròn xuống sau khi lấy trung bình.", 2),
    ("Sum of squared errors of Estimate against Actual.", 5),
    ("Tổng các sai số tuyệt đối giữa Actual và Estimate.", 3),
    ("MAE between Actual and Estimate", Decimal("1.5")),
    ("Find the range of signed differences Estimate minus Actual.", 3),
    ("Lấy khoảng biến thiên của sai số có dấu Estimate − Actual.", 3),
])
def test_differences_are_paired_per_row_before_aggregation(text, expected):
    assert result(text, [dict(Estimate="1,25", Actual=2.25), dict(Estimate=7, Actual=5)]) == expected


def test_names_with_matching_units_are_literal():
    assert result('Compute MSE of [Weight (kg)] versus "Goal (kg)".',
                  [{"Goal (kg)": 0.3, "Weight (kg)": "0,2"}]) == Decimal("0.01")


def test_no_implicit_rounding():
    rows = [dict(P=1, Q=x) for x in (1, 1, 5)]
    with pytest.raises(ValueError):
        result("MSE of P vs Q", rows)
    assert result("MSE of P vs Q. Round down after averaging.", rows) == 5
    assert result("MSE of P vs Q, rounded down.", [dict(P=1.25, Q=0), dict(P=1.6, Q=0)]) == 2


@pytest.mark.parametrize("text,expected", [
    ("Nearest-rank 1st percentile of Lag", -1),
    ("Give the 75th percentile of Lag, using the nearest rank method.", 2),
    ("Which Lag is at the nearest rank 60th percentile? Sort ascending, retain duplicates "
     "and use position ceil(0.6 × n), starting at one.", 2),
    ("Tìm phân vị thứ 60 của Lag theo thứ hạng. Xếp tăng dần, giữ giá trị lặp "
     "và lấy vị trí 0,6 × n làm tròn lên, bắt đầu từ 1.", 2),
    ("Nearest-rank 100th percentile for Lag.", 9),
])
def test_nearest_rank_rounds_up_and_counts_ties(text, expected):
    assert result(text, [dict(Lag=x) for x in (2, -1, 9, 2)]) == expected


@pytest.mark.parametrize("keys", [
    [10, 2, "5"], ["K-010", "K-002", "K-005"], ["C", "a", "B"], ["100", "006", "008"],
    [date(2027, 6, 10), datetime(2027, 6, 2, 17), "2027-06-05"],
])
def test_use_specified_order_without_changing_the_table(keys):
    rows = [dict(Batch=k, Flow=v) for k, v in zip(keys, (0, 11, 8))]
    assert result("Sort records by increasing Batch. Find the maximum absolute difference "
                  "in Flow between consecutive rows.", rows) == 8
    assert result("Sắp xếp theo Batch giảm dần. Tìm mức thay đổi tuyệt đối lớn nhất của Flow "
                  "giữa hai lần đo liên tiếp.", rows) == 8
    assert [row["Batch"] for row in rows] == keys


@pytest.mark.parametrize("keys", [
    (1,), ("1", 1), ("AA-1", "AA-11"), ("AA1", "AB2"), ("A", "a"), ("A", 1),
    (1, None), ("001", "12"), ("001", 2), (date(2025, 1, 1), "2025-02-30"), ("1/2/24", "2/1/24"),
    (datetime(2026, 3, 1, tzinfo=timezone.utc), date(2026, 3, 7)),
])
def test_ambiguous_or_missing_order(keys):
    with pytest.raises(ValueError):
        result("Sort by Batch, then find the greatest absolute jump of Flow between adjacent measurements.",
               [dict(Batch=k, Flow=10) for k in keys])


def test_drop_only_one_copy_of_each_extreme():
    text = "Sum Amount after dropping one largest and one smallest value."
    rows = [dict(Amount=x) for x in (8, -3, 8, -3)]
    assert result(text, rows) == 5
    assert result("Tính tổng cột Amount sau khi bỏ một giá trị lớn nhất và một giá trị nhỏ nhất.", rows) == 5
    with pytest.raises(ValueError):
        result(text, rows[:2])


PANEL = ("For each row, drop one highest and one lowest reviewer rating, even if tied. "
         "Sum the three remaining ratings across all rows.")


def test_trim_each_row_separately_using_only_declared_score_columns():
    headers = ["other", "Reviewer_4", "Reviewer_1", "Reviewer_3", "Reviewer_5", "Reviewer_2"]
    data = [(100, 0, 0, 8, 5, 8), (100, 6, 6, 6, 6, 6)]
    assert result(PANEL, [dict(zip(headers, row)) for row in data]) == 31
    text = "Mỗi dòng, bỏ một điểm cao nhất và một điểm thấp nhất của ban giám khảo. Cộng ba điểm còn lại của mọi bài."
    assert result(text, [{"Giám khảo " + c: i for i, c in enumerate("ABCDE")}]) == 6


@pytest.mark.parametrize("series", ["1234", "12346", "1234x", "ABCDEZ", "ABCD", "ABCDF"])
def test_missing_or_unexpected_score_columns(series):
    assert bind(PANEL, tuple("Reviewer_" + s for s in series)) is None


@pytest.mark.parametrize("text", [
    "MSE of X against X", "Mean squared difference X versus Z", "MSE of X vs Y in meters",
    "MSE of X vs Y, weighted by X", "MSE of X vs Y. Exclude missing values.",
    "Find the 50th percentile of X", "Nearest-rank 11st percentile of X", "Nearest-rank 101st percentile of X",
    "Nearest-rank 50th percentile of X. Sort ascending, retain duplicates and use position ceil(0.2 * n).",
    "Nearest-rank 50th percentile of X. Sort descending, retain duplicates and use position ceil(0.5 * n).",
    "Sort by increasing X descending. Find the maximum absolute change in Y between consecutive readings.",
    "Sort by X. Find the maximum percentage change in Y between consecutive readings.",
    "Sort by X. Find the maximum absolute change in Z between consecutive readings.",
    "Find the largest absolute difference in X between two consecutive readings.",
    "Sum X after removing all highest and lowest values.", "MSE of X vs Y" + " " * 600,
])
def test_cannot_discard_qualifiers_or_invent_names(text):
    assert bind(text, ("X", "Y")) is None


def test_duplicate_names_and_incompatible_units():
    assert bind("MSE of X vs Y", ("X", "Y", "x ")) is None
    assert bind("MSE of X vs 0", ("X", "0")) is None
    assert bind("MSE of [X (ft)] vs [Y (m)]", ("X (ft)", "Y (m)")) is None
    assert bind("MSE of X_kg vs Y_g", ("X_kg", "Y_g")) is None
    assert bind("MSE of PathKm vs TargetM", ("PathKm", "TargetM")) is None
    assert bind("MSE of PathKm vs Target_km", ("PathKm", "Target_km"))


@pytest.mark.parametrize("value", [
    None, "", "1,500", "1.500", "4 kg", "2%", "$5", "=1+2", "Infinity", float("nan"), 10**30, True,
])
def test_no_coercion_or_skipping(value):
    with pytest.raises(ValueError):
        result("Nearest rank 33rd percentile of X", [dict(X=1), dict(X=value)])


def test_all_bound_operands_must_be_present():
    calculate = bind("Mean absolute difference of R vs S", ("R", "S"))
    for rows in ([], [dict(R=2)], [dict(R=2, S=1), dict(R=0, S=None)]):
        with pytest.raises(ValueError):
            calculate(rows)
