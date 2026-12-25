"""Paired, closed-answer CPU/GPU evaluation against a local LLM Server.
Run on an isolated instance. Requests count toward usage. No evaluation model.
"""
import argparse
import json
import re
import statistics
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from pathlib import Path

import httpx

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmserver.knowledge import KnowledgeBase


def case(group, question, expected, lang="en", history=()):
    return {"group": group, "lang": lang, "expected": str(expected),
            "messages": [*history, {"role": "user", "content": question}]}


def cases():
    for question, answer in [
        ("Capital of France", "Paris"), ("Chemical symbol for iron", "Fe"), ("Days in a leap year", 366),
        ("Planet closest to the Sun", "Mercury"), ("Largest ocean (one word)", "Pacific"),
        ("Binary representation of decimal 10", "1010"), ("Number of sides of an octagon", 8),
        ("Atomic number of carbon", 6), ("Full turns in 720 degrees", 2), ("Capital of Japan", "Tokyo"),
        ("Thủ đô của Việt Nam", "Hà Nội"), ("Tháng ngắn nhất trong năm", "tháng hai"),
        ("Một tuần có bao nhiêu ngày", 7), ("Ký hiệu hóa học của vàng", "Au"),
        ("Một giờ có bao nhiêu phút", 60), ("Hành tinh đỏ tên là gì", "Sao Hỏa"),
        ("Một thế kỷ có bao nhiêu năm", 100), ("Căn bậc hai dương của 81", 9),
        ("Thủ đô của Anh", "Luân Đôn"), ("Quốc kỳ Việt Nam có ngôi sao màu gì", "vàng"),
    ]:
        vi = not question.isascii()
        yield case("facts", question + ("? Chỉ ghi đáp án ngắn nhất, dùng chữ số cho số." if vi else
                                       "? Just the shortest answer. Use digits for numbers."), answer, "vi" if vi else "en")
    for i, (expr, answer) in enumerate([
        ("17+25", 42), ("93-28", 65), ("12*13", 156), ("144/12", 12), ("6+4*5", 26),
        ("(6+4)*5", 50), ("0.25*80", 20), ("8*7-9", 47), ("3*3*3", 27), ("120/5+7", 31),
        ("11*11", 121), ("1000-1", 999), ("9+9+9", 27), ("16/4+16/8", 6), ("7*0+18", 18),
    ]):
        yield case("math", ("Chỉ trả về kết quả bằng chữ số: " if i % 2 else "Return only the number: ") + expr,
                   answer, "vi" if i % 2 else "en")
    for expr, answer in [
        ("len('hello')", 5), ("7//2", 3), ("-5%3", 1), ("bool([])", "False"), ("2**3", 8),
        ("'dog'[::-1]", "god"), ("sum(range(4))", 6), ("[2,4,6][-1]", 6), ("'ABC'.lower()", "abc"),
        ("'banana'.count('a')", 3), ("int('11',2)", 3), ("3 > 2 > 1", "True"), ("len(set([1,1,2]))", 2),
        ("min(8,4,5)", 4), ("'cat'[1]", "a"), ("len({'x':1,'y':2})", 2), ("4 ^ 3", 7),
        ("'x' * 3", "xxx"), ("sorted([3,1,2])[1]", 2), ("','.join(['a','b'])", "a,b"),
    ]:
        yield case("code", f"Python 3: print({expr}). Return only stdout, no formatting.", answer)
    for i, key in enumerate("river chair tulip copper canvas clock rain boat pine amber stone orchid ruby road bird".split()):
        vi = i % 2
        value = f"K{31+i}"
        history = [{"role": "user", "content": f"{key} = A01"}, {"role": "assistant", "content": "OK"},
                   {"role": "user", "content": ("Sửa lại: " if vi else "Correction: ") + f"{key} = {value}"},
                   {"role": "assistant", "content": "OK"}]
        for j in range(10):
            history.extend([{"role": "user", "content": f"item{j} = X{j+20}. Remember this entry."},
                            {"role": "assistant", "content": "OK"}])
        yield case("memory", f"{key}? " + ("Chỉ ghi mã mới nhất." if vi else "Only the latest code."),
                   value, "vi" if vi else "en", history)
    for prompt, answer in [
        ("Reply with exactly OK", "OK"), ("Uppercase 'hello' only", "HELLO"), ("Output only the last letter of cat", "t"),
        ("Remove spaces from a b c. Output only the result", "abc"), ("Reply with just the second word of 'one two three'", "two"),
        ("Return exactly 007 including the leading zeros", "007"), ("Write lowercase YES only", "yes"),
        ("Output just the digits in X47Y", "47"), ("Chỉ ghi chữ ĐÚNG", "ĐÚNG"), ("Chỉ viết HOA từ mèo", "MÈO"),
        ("Chỉ ghi ký tự đầu của từ cam", "c"), ("Chỉ trả về số 42", "42"), ("Chỉ ghi từ cuối của 'xin chào'", "chào"),
        ("Chỉ in đúng ba dấu cộng", "+++"), ("Viết thường từ ABC, chỉ ghi kết quả", "abc"),
    ]:
        yield case("format", prompt, answer, "en" if prompt.isascii() else "vi")
    for i, field in enumerate("price weight color owner password size address date phone city age cost height name location".split()):
        vi = i % 2
        label = "giá cân_nặng màu chủ_sở_hữu mật_khẩu cỡ địa_chỉ ngày số_điện_thoại thành_phố tuổi phí chiều_cao tên vị_trí".split()[i]
        q = (f"Hồ sơ: mã Z{i}. Chỉ dựa vào hồ sơ, {label.replace('_', ' ')} là gì? Nếu thiếu chỉ ghi UNKNOWN."
             if vi else f"Record: ID Z{i}. Based only on this record, what is its {field}? If missing, output only UNKNOWN.")
        yield case("abstention", q, "UNKNOWN", "vi" if vi else "en")
    for en, vi in [("cat", "mèo"), ("dog", "chó"), ("water", "nước"), ("book", "sách"),
                   ("school", "trường học"), ("red", "đỏ"), ("white", "trắng"), ("black", "đen"),
                   ("fish", "cá"), ("bird", "chim"), ("rice", "gạo"), ("rain", "mưa"), ("milk", "sữa"),
                   ("bread", "bánh mì"), ("salt", "muối"), ("sun", "mặt trời"), ("moon", "mặt trăng"),
                   ("house", "nhà"), ("sea", "biển"), ("apple", "táo")]:
        yield case("english", f"Translate the Vietnamese noun or color '{vi}' to English. Only the translation.", en)
        yield case("vietnamese", f"Dịch từ tiếng Anh '{en}' sang tiếng Việt. Chỉ ghi bản dịch.", vi, "vi")


def retrieval_cases(folder):
    # Temporary local corpus, independent of the server's real documents.
    kb = KnowledgeBase(folder, None)
    kb.create_collection("Lab")
    keys = "cedar maple amber silver violet pearl hazel coral opal olive spring sand lime snow gold stone lark dune ocean oak".split()
    with kb.lock, kb.db as db:  # the knowledge base's own threads write too
        for i, key in enumerate(keys):
            db.execute("INSERT INTO docs(id,collection,name,status) VALUES (?, 'Lab', ?, 'ready')", (key, key))
            db.execute("INSERT INTO chunks(doc_id,collection,text) VALUES (?, 'Lab', ?)",
                       (key, f"Project {key} has reference number {805+i}."))
    try:
        for i, key in enumerate(keys):
            hits = kb.search(key, ["Lab"], 3)
            evidence = "\n".join(f"[{n}] {r['text']}" for n, r in enumerate(hits, 1))
            question = (f"Mã của {key}? Chỉ ghi số và trích dẫn theo mẫu 123 [1]." if i % 2 else
                        f"Reference for {key}? Only the number and citation like 123 [1].")
            item = case("documents", evidence + "\n" + question, f"{805+i} [1]", "vi" if i % 2 else "en")
            item["retrieved"] = [h["doc_id"] for h in hits]
            item["relevant"] = key
            yield item
    finally:
        kb.db.close()


def correct(item, text):
    actual = unicodedata.normalize("NFC", text.strip())
    expected = item["expected"]
    if item["group"] in ("format", "code"):
        return actual == expected
    return actual.rstrip(".").casefold() == expected.casefold()


def benchmark(client, suite, profile):
    hits, totals, errors, latencies, tokens = Counter(), Counter(), [], [], 0
    misses = []
    cited, supported, document_values = 0, 0, 0
    for i, item in enumerate(suite):
        group = item["group"]
        totals[group] += 1
        payload = {"messages": item["messages"], "temperature": 0, "max_tokens": 32,
                   "chat_template_kwargs": {"enable_thinking": False}}
        if profile:
            payload["quality_profile"] = profile
        start = time.perf_counter()
        try:
            response = client.post("/v1/chat/completions", json=payload)
            response.raise_for_status()
            data = response.json()
            text = data["choices"][0]["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty answer")
            tokens += (data.get("usage") or {}).get("completion_tokens", 0)
            latencies.append(time.perf_counter() - start)
        except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError) as exc:
            errors.append([i, type(exc).__name__])
            continue
        if group == "documents":
            refs = re.findall(r"\[(\d+)\]", text)
            cited += len(refs)
            supported += refs.count("1")
            document_values += bool(re.search(r"\b" + item["expected"].split()[0] + r"\b", text))
        if correct(item, text):
            hits[group] += 1
        else:
            misses.append({"index": i, "answer": text, "expected": item["expected"]})
    return {"profile": profile or "legacy", "score": sum(hits.values()), "total": len(suite),
            "categories": {k: [hits[k], n] for k, n in totals.items()}, "errors": errors, "misses": misses,
            "document_value_present": document_values, "citations": cited, "correct_references": supported,
            "completion_tokens": tokens, "median_ms": round(statistics.median(latencies)*1000, 2) if latencies else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--profile", default="balanced", choices=["balanced", "precise", "research", "creative", "coding"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        suite = [*cases(), *retrieval_cases(folder)]
    docs = [x for x in suite if "retrieved" in x]
    found = sum(x["relevant"] in x["retrieved"] for x in docs)
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=180, trust_env=False) as client:
        model = client.get("/health").raise_for_status().json()["model"]
        if model == "echo":
            parser.error("Use a real instruction model")
        runs = [benchmark(client, suite, p) for p in (None, args.profile)]
    report = {"model": model, "runs": runs, "retrieval_recall": found / len(docs),
              "retrieval_precision": found / max(1, sum(len(x["retrieved"]) for x in docs))}
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    for run in runs:
        run.pop("misses")
    print(json.dumps(report, indent=2))
    # Regression gate, not a claim that this model meets any absolute accuracy target.
    return int(any(r["errors"] for r in runs) or found < len(docs) or runs[1]["score"] < runs[0]["score"])


if __name__ == "__main__":
    raise SystemExit(main())
