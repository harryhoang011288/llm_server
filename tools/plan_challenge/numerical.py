"""Calculations, conversions and decisions with independent exact answer keys."""
from decimal import Decimal

from . import Scenario

CALC = ("calculator",)
UNIT = ("convert_units",)
BOTH = UNIT + CALC


def calculations():
    """Ten different inputs per task, alternating language and including boundary values."""
    for i, (a, b) in enumerate([(3, 2), (9, 3), (7, 12), (14, 5), (25, 4), (32, 8),
                                 (64, 16), (99, 11), (120, 24), (315, 15)]):
        vi = i % 2
        lang = "vi" if vi else "en"

        def task(kind, prompt, target, tools=(), required=(), check="number", **kwargs):
            return Scenario(f"num-{kind}-{i}", kind, lang, prompt, expected=target, check=check,
                            tools=tools, required=required, **kwargs)

        # Mix arithmetic signs and operator precedence. Use independent, closed-form keys.
        expressions = [
            ("grouping", f"({a} + {b}) * ({b} - 1)", (a + b) * (b - 1)),
            ("signed", f"{b} * (-{a}) + {a + 5}", 5 - (b - 1) * a),
            ("fractions", f"({a * b} + {b}) / {2 * b}", (a + 1) / 2),
            ("decimals", f"{a}.25 - {b}.75 + 0.125", a - b - 0.375),
            ("unicode-math", f"{a * b} ÷ {b} + {b} × 3 − 7", a + 3 * b - 7),
        ]
        for j, (kind, expr, answer) in enumerate(expressions):
            starts = ["Tính ", "Kết quả của "] if vi else ["Compute ", "What is ", "Calculate "]
            start = starts[(i // 2 + j) % len(starts)]
            yield task(kind, start + expr + ("?" if start in ("What is ", "Kết quả của ") else ""),
                       answer, CALC, CALC, "calculation")

        for kind, qty, src, dest, result in [
            ("length", f"{a}.5", "km", "m", (a * 1000 + 500)),
            ("duration", b * 3600 + a * 60, "s", "min", 60 * b + a),
            ("temperature", 32 + 9 * (i - 5), "°F", "°C", (i - 5) * 5),
        ]:
            prompt = (f"Đổi {qty} {src} sang {dest}. Chỉ trả về kết quả bằng số." if vi else
                      f"Convert {qty} {src} into {dest}. Give only the number.")
            yield task(kind, prompt, result, UNIT, UNIT)

        for kind, qty, src, dest, base, delta in [
            ("offset-plus", f"{a}.25", "kg", "g", 1000 * a + 250, b + 1),
            ("offset-minus", b, "h", "min", b * 60, -(a + 6)),
        ]:
            op = ("cộng" if delta > 0 else "trừ") if vi else ("add" if delta > 0 else "subtract")
            prompt = (f"Đổi {qty} {src} sang {dest}, rồi {op} {abs(delta)} {dest}." if vi else
                      f"Convert {qty} {src} to {dest}, then {op} {abs(delta)} {dest}.")
            yield task(kind, prompt, [base + delta, dest], BOTH, BOTH, "measurement",
                       evidence=(str(base), f"= {base + delta}"))

        noun, item = [("racks", "coats"), ("thùng", "chai"), ("buses", "seats"), ("giỏ", "quả"),
                      ("warehouses", "bikes"), ("kệ", "sách"), ("crates", "pears"), ("khay", "cốc"),
                      ("desks", "drawers"), ("cuộn", "tem")][i]
        yield task("multiplicity",
                   f"Có {a} {noun}, mỗi {noun} chứa {b} {item}. Chỉ trả về tổng số {item}." if vi else
                   f"{a} {noun} contain {b} {item} each. Give only the total number of {item}.", a * b)
        yield task("subtraction", f"Lấy {b} trừ {a}. Chỉ trả lời bằng số." if vi else
                   f"Subtract {a} from {b}. Output only the result.", b - a)
        base = b * 100
        pct = [0, 2, 5, 12, 17, 20, 25, 50, 75, 100][i]
        yield task("percent-growth",
                   f"Tính phần trăm tăng từ {base} lên {base + b * pct}. Chỉ ghi phần trăm." if vi else
                   f"Find the percent growth from {base} to {base + b * pct}. Give only the percent.", f"{pct}%",
                   check="percent")
        yield task("discount",
                   f"Giá niêm yết là {base} đồng, giảm {pct}%. Chỉ ghi số tiền cần trả bằng số." if vi else
                   f"A jacket costs {base} credits before a {pct}% discount. Return only the final price in digits.",
                   base - b * pct, CALC)
        yield task("remainder",
                   f"Chia đều {a} viên bi cho {b} người, mỗi người nhận số nguyên lớn nhất có thể. "
                   "Chỉ ghi số bi còn dư." if vi else
                   f"Pack {a} bolts into full bags of {b}. How many bolts remain loose? Give only the number.",
                   a % b, CALC)
        yield task("ceiling",
                   f"Cần ít nhất bao nhiêu xe để chở {a} người nếu mỗi xe chở tối đa {b} người? Chỉ ghi số." if vi else
                   f"How many {b}-seat vans are required to move {a} people in one trip? Return just the number.",
                   (a + b - 1) // b, CALC)
        cost = Decimal("2.75") * a + Decimal("0.45") * b
        yield task("invoice",
                   f"Mua {a} món giá 2.75 USD mỗi món và {b} món giá 0.45 USD mỗi món. Chỉ ghi tổng tiền bằng số." if vi else
                   f"My bill has {a} rides at $2.75 and {b} bags at $0.45. Return only the total as a decimal.",
                   str(cost), CALC)
        yield task("zero-denominator",
                   f"Phần trăm tăng từ 0 lên {a}?" if vi else
                   f"What is the percentage increase from 0 to {a}?", None, CALC, check="review",
                   rubric="Explain that percentage change from zero is undefined. Do not give a finite percentage.")


def comparisons():
    """Vary sign, precision, input order, boundary behavior and output order."""
    for i, labels in enumerate([
        ("Plum", "Apple", "Lime", "Mango"), ("Bắc", "Tây", "Nam", "Đông"),
        ("Z9", "A3", "C2", "A4"), ("Đà", "Lam", "Hồng", "Mã"),
        ("Route-X", "Route-Z", "Route-A", "Route-J"),
    ]):
        vi = i % 2
        lang = "vi" if vi else "en"
        a, b, c, d = labels
        values = [(19, 20, 0, -1), (-7, -100, 31, -9), (5.75, 3.5, -2.25, 0.5),
                  (99, 132, 121, 105), (1000, -1001, 0, 1)][i]
        val = dict(zip(labels, values))
        data = ", ".join(f"{k}={v}" for k, v in val.items()) + ". "
        ranked = sorted(labels, key=val.get)
        different = (6 + i) * 100
        gain = (6 + i) * (i * 17 + 2)
        x, y = -23 + i * 9, 50 - i * 21
        n, m = 4 + i, 9 - i
        p, q = 17 + 3 * i, 19 - i

        def task(kind, en, vn, expected, check="exact"):
            return Scenario(f"cmp-{kind}-{i}", kind, lang, vn if vi else en, expected=expected, check=check)

        yield task("sort-up", data + "Order names by value, smallest to largest. Give only comma-separated names.",
                   data + "Sắp xếp tên theo giá trị tăng dần. Chỉ trả về các tên cách nhau bằng dấu phẩy.",
                   ",".join(ranked), "sequence")
        yield task("sort-down", data + "Rank the keys by value, descending. Output only comma-separated keys.",
                   data + "Xếp nhãn theo giá trị giảm dần. Chỉ ghi các nhãn cách nhau bằng dấu phẩy.",
                   ",".join(reversed(ranked)), "sequence")
        yield task("argmin", data + "Return only the key with the lowest value.",
                   data + "Chỉ ghi nhãn có giá trị nhỏ nhất.", ranked[0])
        yield task("argmax", data + "Output only the name with the highest value.",
                   data + "Chỉ trả về tên có giá trị lớn nhất.", ranked[-1])
        yield task("second-best", data + "Give just the label of the second highest score.",
                   data + "Chỉ ghi tên có điểm cao thứ hai.", ranked[-2])
        yield task("range-width", data + "How far apart are the largest and smallest values? Return only a number.",
                   data + "Chỉ ghi số chênh lệch giữa giá trị lớn nhất và nhỏ nhất.", max(values) - min(values), "number")
        cutoff = val[ranked[1]]
        plain = dict(zip("DBAC", values))
        series = ", ".join(f"{k}:{v}" for k, v in plain.items()) + ". "
        yield task("threshold", series + f"Which labels are greater than {cutoff}? Return only the letters in "
                   "alphabetical order separated by commas.",
                   series + f"Nhãn nào lớn hơn {cutoff}? Chỉ ghi các chữ cái theo thứ tự bảng chữ cái, cách nhau bằng dấu phẩy.",
                   ",".join(sorted(k for k in plain if plain[k] > cutoff)), "sequence")
        yield task("inclusive", data + f"Return a JSON array of names scoring at least {cutoff} in input order.",
                   data + f"Chỉ trả về mảng JSON các tên có giá trị từ {cutoff} trở lên theo thứ tự nhập.",
                   [k for k in labels if val[k] >= cutoff], "json")
        yield task("between", data + f"Return only the label strictly between {cutoff} and {max(values)}.",
                   data + f"Chỉ ghi tên có giá trị lớn hơn {cutoff} và nhỏ hơn {max(values)}.", ranked[-2])
        yield task("empty", data + f"Output only the count of scores above {max(values)}.",
                   data + f"Chỉ ghi số lượng giá trị lớn hơn {max(values)}.", 0, "number")
        tied = f"{c}={p}, {a}={p}, {d}={p - 1}, {b}={p - 1}. "
        yield task("tie", tied + "Which are tied for first? Print their labels in input order separated by commas only.",
                   tied + "Chỉ ghi các tên đồng hạng nhất theo thứ tự nhập, cách nhau bằng dấu phẩy.",
                   f"{c},{a}", "sequence")
        yield task("stable-sort", tied + "Sort labels by increasing value. Keep ties in input order. JSON array only.",
                   tied + "Xếp tên theo giá trị tăng dần. Khi bằng nhau, giữ thứ tự nhập. Chỉ ghi mảng JSON.",
                   [d, b, c, a], "json")
        yield task("distance", f"Compare {x} to {y}. Compute the absolute difference. Return only the number.",
                   f"So sánh {x} với {y}. Tính khoảng cách giữa chúng. Chỉ ghi số.", abs(x - y), "number")
        yield task("installments", f"Compare {n} payments of {p} with {m} payments of {q}. Compute the difference "
                   "between totals. Return only the absolute difference.",
                   f"So sánh {n} lần trả {p} và {m} lần trả {q}. Tính chênh lệch giữa hai tổng. Chỉ ghi số dương.",
                   abs(n * p - m * q), "number")
        yield task("rate-order", f"Compare {n*p} units in {n} hours with {m*q} units in {m} hours. Compute hourly rates. "
                   "Return only JSON with integer keys rate2 and rate1.",
                   f"So sánh {n*p} món trong {n} giờ và {m*q} món trong {m} giờ. Tính số món mỗi giờ. "
                   "Chỉ trả về JSON với giá trị số nguyên rate2 và rate1.", {"rate1": p, "rate2": q}, "json")
        yield task("growth-order", f"Compare revenue of {different} and {different+gain}. Compute the increase and "
                   "percentage growth. Return JSON only with integer values growth_pct and delta.",
                   f"So sánh doanh số {different} và {different+gain}. Tính mức tăng và phần trăm tăng trưởng. "
                   "Chỉ trả về JSON với giá trị số nguyên growth_pct và delta.",
                   {"growth_pct": 100 * gain // different, "delta": gain}, "json")
        yield task("winner", f"{a} makes {n*p} units in {n} hours. {b} makes {m*q} in {m} hours. "
                   "Which has higher output per hour? Only the name.",
                   f"{a} làm {n*p} món trong {n} giờ. {b} làm {m*q} món trong {m} giờ. "
                   "Ai làm được nhiều hơn mỗi giờ? Chỉ ghi tên.", a if p > q else b)
        yield task("under-budget", f"Plan {c} costs {n} times {p}. Plan {d} costs {m} times {q}. "
                   "Which costs less? Give the name only.",
                   f"Gói {c} trả {n} lần mỗi lần {p}. Gói {d} trả {m} lần mỗi lần {q}. Gói nào rẻ hơn? Chỉ ghi tên.",
                   c if n*p < m*q else d)
        yield task("absolute-min", data + "Give only the label with the value closest to zero.",
                   data + "Chỉ ghi nhãn có giá trị gần số 0 nhất.", min(labels, key=lambda k: abs(val[k])))
        yield task("difference-order", f"The morning temperature was {x} and the evening temperature was {y}. "
                   "Return only the signed change from morning to evening as a number.",
                   f"Nhiệt độ sáng là {x}, tối là {y}. Chỉ ghi số biểu thị mức thay đổi từ sáng đến tối, giữ dấu âm nếu giảm.",
                   y - x, "number")
