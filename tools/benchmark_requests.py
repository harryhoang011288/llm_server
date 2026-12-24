"""Everyday Office requests from start to finish with a real model: the rules or the model's choice, then the saved file.

    python tools/benchmark_requests.py --engine PATH/llama-server --model MODEL.gguf [--language English] [--limit 20]

Uses sample files in a temporary folder, never a running server. Reads the requests of tests/office_requests.py,
or your own with --requests FILE: a JSON list of [request, "xlsx" or "docx pdf" ..., [accepted operations, "" for chat]]."""
import argparse
import io
import json
import sys
import tempfile
import time
from pathlib import Path
from threading import Event
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def workbook():
    from openpyxl import Workbook
    book, data = Workbook(), io.BytesIO()
    book.active.title = "Sales"
    for row in [["Date", "Customer", "City", "Revenue", "Cost", "Status"], ["03/02/2026", "An", "Hanoi", 900, 300, "Paid"],
                ["15/01/2026", "Binh", "Hue", 1500, 700, "Unpaid"], [None]*6, ["03/02/2026", "An", "Hanoi", 900, 300, "Paid"],
                ["20/12/2025", "Chi", "Da Nang", 1200, 200, "Unpaid"]]:
        book.active.append(row)
    book.create_sheet("Plan").append(["Item", "Amount"])
    book.save(data)
    return data.getvalue()


def document(extra=""):
    from docx import Document
    doc, data = Document(), io.BytesIO()
    for text in ("Contract", "The client pays 500 USD on 1 May 2026. The client signs first.",
                 "Khách hàng thanh toán trong 30 ngày." + extra):
        doc.add_paragraph(text)
    doc.save(data)
    return data.getvalue()


def pdf():
    from reportlab.pdfgen.canvas import Canvas
    data = io.BytesIO()
    canvas = Canvas(data)
    for page in range(1, 7):
        canvas.drawString(72, 720, f"Page {page}. Phone 0901234567. Invoice {page}.")
        canvas.showPage()
    canvas.save()
    return data.getvalue()


def deck():
    from pptx import Presentation
    slides, data = Presentation(), io.BytesIO()
    for n in range(1, 5):
        slide = slides.slides.add_slide(slides.slide_layouts[1])
        slide.shapes.title.text, slide.placeholders[1].text = f"Topic {n}", f"Point {n}"
    slides.save(data)
    return data.getvalue()


def samples(types):
    """One file for each named type. A second one of a type differs a little."""
    make = {"xlsx": lambda n: workbook(), "docx": lambda n: document(" Phạt 2%." if n else ""), "pdf": lambda n: pdf(),
            "pptx": lambda n: deck()}
    for i, kind in enumerate(types):
        copy = types[:i].count(kind)
        yield f"Sample{' new' if copy else ''}.{kind}", make[kind](copy)


def answer(backend, prompt, types):
    """(operations that ran, chosen by rule or model, what the person reads). None ran: normal chat answers."""
    from llmserver import state
    from llmserver.office_chat import OfficeChat
    files = [state.FILES.save("u", name, data, kind="upload") for name, data in samples(types)]
    text = "".join(f'<file name="{f["name"]}">\n(text)\n</file>\n\n' for f in files) + prompt
    messages = [{"role": "user", "content": text}]
    helpers = [SimpleNamespace(name=n) for n in ("make_file", "analyze_table")]
    office = OfficeChat.for_request({"id": "u"}, messages, [f["id"] for f in files], False, helpers, files)
    if not office:
        return set(), "chat", ""
    events = list(office.stream(backend, messages, Event(), None, {"max_tokens": 400}, lambda total, piece: None))
    steps = [e["search"] for e in events if isinstance(e, dict) and "search" in e]
    said = " ".join("".join(e for e in events if isinstance(e, str)).split())
    ran = set(office.results) | set(office.rule.results if office.rule else ())
    if any(s["status"] == "error" for s in steps) or said and not ran:
        ran = {"failed"}
    return ran, "model" if office.menu else "rule", said


def main():
    from office_requests import REQUESTS
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--language", choices=REQUESTS)
    parser.add_argument("--requests", type=Path)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--gpu-layers", type=int, default=0)
    parser.add_argument("--threads", type=int, default=0)
    args = parser.parse_args()
    if args.requests:
        cases = [(p, t, set(ok)) for p, t, ok in json.loads(args.requests.read_text(encoding="utf-8"))]
    else:
        cases = [c for language, group in REQUESTS.items() if args.language in (None, language) for c in group]
    cases = sorted((c for c in cases if c[1]), key=lambda c: c[1])  # The engine reads the menu of a file type once.
    cases = cases[:args.limit or None]

    from llmserver import state
    from llmserver.backends import LlamaServerBackend
    from llmserver.office_mcp import operations
    from llmserver.office_worker import OfficeWorker
    from llmserver.tool_files import FileStore
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        state.FILES = FileStore(folder)
        state.TOOLS = SimpleNamespace(office_operations=lambda user: dict(operations()))
        state.OFFICE_WORKER = OfficeWorker(0, state.FILES)
        state.OFFICE_WORKER.start()
        backend = LlamaServerBackend(args.engine, args.model, 8192, args.gpu_layers, log_dir=folder, parallel=1,
                                     threads=args.threads)
        good = 0
        try:
            for prompt, types, accepted in cases:
                start = time.perf_counter()
                ran, how, said = answer(backend, prompt, types.split())
                fits = bool(ran & accepted) or not ran and "" in accepted
                good += fits
                print(f"{'ok  ' if fits else 'MISS'} {how:5} {time.perf_counter() - start:5.1f} s  {prompt}  ->  {said[:110]}", flush=True)
        finally:
            backend.close()
            state.OFFICE_WORKER.close()
    print(f"{good} of {len(cases)} answered by a step that fits")


if __name__ == "__main__":
    main()
