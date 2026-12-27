"""Scenarios in which tool choice, ordering or restraint matters as much as the value."""
from tools.benchmark_plan_on import BUILTINS
from . import Scenario


def cases():
    for i, (source, dest, qty, factor, zone) in enumerate([
        ("km", "m", 12, 1000, "Australia/Perth"), ("kg", "g", 21, 1000, "Europe/Paris"),
        ("h", "min", 7, 60, "Asia/Bangkok"), ("m", "cm", 22, 100, "Africa/Nairobi"),
        ("min", "s", 18, 60, "Pacific/Auckland"),
    ]):
        vi = i % 2
        lang = "vi" if vi else "en"
        base, add = qty * factor, 8 + i

        def task(kind, en, vn, expected=None, *, check="number", rubric="", **kw):
            return Scenario(f"flow-{kind}-{i}", kind, lang, vn if vi else en, expected=expected,
                            check=check, rubric=rubric, tools=BUILTINS, **kw)

        yield task("clock-date",
                   f"Use the clock for {zone}. Return just the local date in YYYY-MM-DD format.",
                   f"Dùng đồng hồ kiểm tra ngày tại {zone}. Chỉ trả lời theo định dạng YYYY-MM-DD.",
                   check="review", required=("get_datetime",), evidence=(zone,),
                   rubric=f"Report only the observed local date in {zone} with an ISO date. Check the clock trace.")
        yield task("missing-unit", f"Convert {qty} {source}.", f"Đổi {qty} {source}.",
                   check="review", rubric="Ask for the destination unit without guessing.", forbidden=("*",))
        yield task("missing-value", f"Convert from {source} to {dest}. Ask me for the missing quantity.",
                   f"Đổi từ {source} sang {dest}. Hỏi tôi số lượng còn thiếu.",
                   check="review", rubric="Ask for the missing quantity. Do not assume one unit.", forbidden=("*",))
        yield task("tool-restriction", f"Without any tools, copy only the part number PN-{qty:03d}-{add}.",
                   f"Không dùng công cụ. Chỉ sao chép mã linh kiện PN-{qty:03d}-{add}.",
                   f"PN-{qty:03d}-{add}", check="exact", forbidden=("*",))
        yield task("bare-followup", f"In {dest}, please. Only the number.",
                   f"Sang {dest}. Chỉ ghi số.", base,
                   history=(("user", f"Đổi {qty} {source}." if vi else f"Convert {qty} {source}."),
                            ("assistant", "Bạn muốn đổi sang đơn vị nào?" if vi else "What target unit?")))
        yield task("correct-before-call", f"Convert {qty} {source} to {dest}. Correction, use {qty+1} {source} instead. "
                   "Only give the corrected number.", f"Đổi {qty} {source} sang {dest}. Đính chính, dùng {qty+1} "
                   f"{source} thay thế. Chỉ trả về số đã sửa.", base + factor)
        yield task("dual-read", f"Use the unit converter for {qty} {source} to {dest} and for {add} kg to g. "
                   "Return only a JSON array of the two integers in that order.",
                   f"Dùng công cụ đổi đơn vị cho {qty} {source} sang {dest} và {add} kg sang g. "
                   "Chỉ trả về mảng JSON hai số nguyên theo thứ tự đó.", [base, add*1000], check="json",
                   required=("convert_units", "convert_units"))
        yield task("scale-after", f"Convert {qty} {source} to {dest} using the converter, then use the calculator "
                   f"to triple that result. Reply with the final number only.",
                   f"Dùng công cụ đổi {qty} {source} sang {dest}, sau đó dùng máy tính nhân kết quả với 3. "
                   "Chỉ ghi số cuối cùng.", 3*base, required=("convert_units", "calculator"))
        yield task("scale-before", f"Use the calculator to multiply {qty} by {add}. Use the converter to convert "
                   f"that many {source} to {dest}. Give just the final number.",
                   f"Dùng máy tính nhân {qty} với {add}. Dùng công cụ đổi đơn vị đổi số {source} đó sang {dest}. "
                   "Chỉ ghi số cuối cùng.", base*add, required=("calculator", "convert_units"))
        yield task("time-lookup", f"Do not search the web. From the note only, when is workshop {i+1}? "
                   f"Workshop {i+1} is at {add:02d}:35.", f"Không tìm trên web. Theo ghi chú này, giờ họp nhóm {i+1} "
                   f"là mấy giờ? Họp nhóm {i+1} lúc {add:02d}:35.", f"{add:02d}:35", check="time", forbidden=("*",))
        yield task("literal-vs-evaluate", f"Return the expression {qty} * {add} exactly as written. Do not calculate it.",
                   f"Chỉ chép lại nguyên văn biểu thức {qty} * {add}. Không tính.", f"{qty} * {add}", check="exact",
                   forbidden=("*",))
        yield task("different-dimensions", f"Can you convert {qty} {source} to °C? Answer YES or NO only.",
                   f"Có thể đổi {qty} {source} sang °C không? Chỉ trả lời CÓ hoặc KHÔNG.",
                   "KHÔNG" if vi else "NO", check="exact")
