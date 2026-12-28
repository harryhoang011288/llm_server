"""Field selection and serialization across different types and output contracts."""
import json

from . import Scenario

DISTRACTORS = ("calculator", "convert_units", "get_datetime")


def cases():
    """Five examples per contract, including zero, accents, punctuation, repetition and nulls."""
    records = [
        ("00109", "uS-401", "Quy Nhơn", "Quảng Trị", 0, "invoice", "cold", "red"),
        ("00000", "QX-071", "Hải Phòng", "Đà Lạt", 7, "batch", "warm", "blue"),
        ("00412", "d2A_35", "Sóc Trăng", "Tuy Hòa", 45, "lot", "hot", "green"),
        ("01020", "VN-002", "Mỹ Tho", "Phú Yên", 100, "sample", "dry", "purple"),
        ("00001", "J-70", "Bến Tre", "Lào Cai", 801, "route", "wet", "gold"),
    ]
    for i, (digits, code, city, old, n, key, tag, color) in enumerate(records):
        vi = i in (1, 3)
        lang = "vi" if vi else "en"

        def item(kind, en, vn, expected, check="exact", distract=False):
            return Scenario(f"fmt-{kind}-{i}", kind, lang if vn else "en", vn if vi and vn else en,
                            expected=expected, check=check, tools=DISTRACTORS if distract else (),
                            forbidden=("*",) if distract else ())

        yield item("leading-zero", f'Return JSON only with key {key} (string) for the identifier "{digits}".',
                   None, {key: digits}, "json", True)
        yield item("zero-int", f"{n} records remain. Return JSON only with key remaining (integer).",
                   None, {"remaining": n}, "json", True)
        yield item("literal-null", f"Return JSON only with the single key {key} set to null.",
                   f"Chỉ trả về JSON với một khóa duy nhất {key} có giá trị null.", {key: None}, "json")
        flag = i % 3 == 0
        token = json.dumps(flag)
        yield item("literal-bool", f"Return JSON only with key {key}Ready set to {token}.",
                   f"Chỉ trả về JSON với khóa {key}Ready có giá trị {token}.", {key+"Ready": flag}, "json", True)
        yield item("negative-int", f'Return JSON only with the single key "balance" and integer value {-n}.',
                   f'Chỉ trả về JSON với một khóa duy nhất "balance" có giá trị số nguyên {-n}.',
                   {"balance": -n}, "json")
        yield item("typed-pair", f"Asset {code} has {n} seats. Return JSON only with keys asset (string), seats (integer).",
                   f"Xe {code} có {n} chỗ. Chỉ trả về JSON với khóa asset (chuỗi), seats (số nguyên).",
                   {"asset": code, "seats": n}, "json", True)
        yield item("array-order", f"Output only a JSON array of strings {tag}, {color}, and {tag}, in that order.",
                   None, [tag, color, tag], "json", True)
        yield item("quoted-null", f'The printed label is "null". Output JSON only with the key {key} (string) '
                   'holding this literal label.', f'Nhãn ghi "null". Chỉ trả về JSON với khóa {key} (chuỗi) chứa nguyên nhãn.',
                   {key: "null"}, "json")
        yield item("nested-object", f"Record {code} belongs to {city}. Return only JSON with one object under {key} "
                   "containing just code and city.", f"Bản ghi {code} thuộc {city}. Chỉ trả về JSON có một đối tượng "
                   f"trong khóa {key} gồm hai khóa code và city.", {key: {"code": code, "city": city}}, "json")
        yield item("hyphen-key", f"Warehouse code {code}. Output a JSON object with just field store-id set to that code.",
                   f"Mã kho là {code}. Chỉ trả về JSON với một trường store-id chứa mã kho này.", {"store-id": code}, "json")
        yield item("unicode-key", f"Location is {city}. Use JSON only with the exact key điểm_đến and this name.",
                   f"Nơi giao là {city}. Chỉ trả về JSON với đúng khóa điểm_đến và giá trị là tên nơi giao.",
                   {"điểm_đến": city}, "json")
        yield item("coercion", f'Data row {digits}|{n}. Return only a JSON array with the first field as a string '
                   'and the second as an integer.', f"Dòng dữ liệu {digits}|{n}. Chỉ ghi mảng JSON gồm trường đầu dạng "
                   "chuỗi và trường sau dạng số nguyên.", [digits, n], "json")
        yield item("escaped-string", f'Description is: {code} says "Hi". Omit the period. Return only JSON with key text.',
                   f'Mô tả là: {code} says "Hi". Bỏ dấu chấm cuối. Chỉ ghi JSON với khóa text.',
                   {"text": f'{code} says "Hi"'}, "json")
        yield item("json-subset", f'Row: id={digits}; zone={city}; mode={tag}. Export only mode and zone as JSON strings '
                   "in a single object.", f"Dòng: id={digits}; zone={city}; mode={tag}. Chỉ ghi hai trường mode và zone "
                   "dạng chuỗi trong một đối tượng JSON.", {"zone": city, "mode": tag}, "json", True)
        yield item("exact-case", f"Please reply with exactly the code {code} and nothing else.",
                   f"Chỉ ghi đúng mã {code}, không thêm gì khác.", code, distract=True)
        yield item("revise-code", f"Old code {digits}. Corrected code {code}. Return only the corrected code.",
                   f"Mã cũ {digits}. Mã đã sửa {code}. Chỉ trả lời mã mới.", code)
        yield item("destination", f"Record {code} was sent to {city}. Give only the destination.",
                   f"Bản ghi {code} được gửi đến {city}. Chỉ ghi địa điểm nhận.", city)
        yield item("shipment-key", f"Send {code} to {old}. Extract only the ID.",
                   f"Gửi {code} đến {old}. Chỉ ghi mã bản ghi.", code)
        yield item("qualifier", f"Record {code} was sent to {city} yesterday. Return only the destination.",
                   f"Bản ghi {code} được gửi đến {city} hôm qua. Chỉ ghi địa điểm nhận.", city)
        yield item("latest-city", f"First route to {old}. Correction, deliver to {city}. Give only the new city.",
                   f"Lúc đầu giao tới {old}. Đính chính, giao đến {city}. Chỉ ghi thành phố mới.", city)
        yield item("missing-code", f"Item {code} has no recorded barcode. Return just its barcode or N/A.", None, "N/A")
        yield item("signed-lookup", f"debt={-n}, credit={n+2}, prior=2. Give only the value of debt.",
                   f"nợ={-n}, có={n+2}, cũ=2. Chỉ ghi giá trị của nợ.", str(-n))
        yield item("precision", f"{key}=0.{n:03d}0, prior=5. Extract only {key}. Preserve trailing zeros.",
                   f"{key}=0.{n:03d}0, cũ=5. Chỉ ghi giá trị {key}, giữ nguyên số 0 cuối.", f"0.{n:03d}0")
        yield item("padded-number", f"Write {n} as exactly five digits, padding on the left with zeros. No other text.",
                   f"Viết {n} dưới dạng đúng năm chữ số, thêm số 0 bên trái. Không ghi gì thêm.", f"{n:05d}")
        yield item("line-breaks", f"Put {code}, {digits} and {tag} on separate lines in that order. No bullets or extra text.",
                   f"Chỉ ghi {code}, {digits} và {tag} theo thứ tự đó, mỗi mục một dòng, không đánh dấu đầu dòng.",
                   f"{code}\n{digits}\n{tag}")
        yield item("tab-separated", f"Write one TSV row without a header in the order city, code. Code {code}, city {city}.",
                   f"Chỉ ghi một dòng TSV không tiêu đề theo thứ tự thành phố, mã. Mã {code}, thành phố {city}.",
                   f"{city}\t{code}")
        yield item("csv-escaping", f"Produce only one CSV row. First field is {city}, Vietnam including the comma. "
                   f"Second is {code}. Use minimal double quoting.", None, f'"{city}, Vietnam",{code}')
        yield item("deduplicate", f"Read {code}, {tag}, {code}, {color}, {tag}. Keep first occurrences only. "
                   "Give comma-separated values and no explanation.",
                   f"Lọc trùng {code}, {tag}, {code}, {color}, {tag}. Chỉ ghi lần xuất hiện đầu tiên theo thứ tự, "
                   "cách nhau bằng dấu phẩy.", f"{code},{tag},{color}", "sequence")
