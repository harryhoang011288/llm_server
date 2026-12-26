"""Text read from pictures with the OCR of Windows, documents added to a collection in use, sums in the formula check."""
import io
import os
from pathlib import Path

import pytest

from llmserver import windows_ocr
from llmserver.extract import extract_text


@pytest.mark.skipif(os.name != "nt" or not os.getenv("TEST_DESKTOP_OCR"), reason="Requires Windows OCR language")
def test_desktop_ocr():
    from PIL import Image, ImageDraw, ImageFont
    page = Image.new("RGB", (900, 240), "white")
    font = ImageFont.truetype(str(Path(os.environ["SystemRoot"]) / "Fonts/arial.ttf"), 64)
    ImageDraw.Draw(page).text((60, 60), "Invoice 7532", font=font, fill="black")
    for kind in ("PNG", "PDF"):
        stream = io.BytesIO()
        page.save(stream, kind)
        assert "7532" in extract_text("test." + kind, stream.getvalue())


def test_scanned_image(monkeypatch):
    monkeypatch.setattr(windows_ocr, "recognize", lambda data: {0: "Invoice 7532"})
    assert "7532" in extract_text("sample.jpg", b"example")


def test_incremental_search(tmp_path):
    from llmserver.knowledge import KnowledgeBase
    kb = KnowledgeBase(str(tmp_path), None)
    group = kb.create_collection("Reports")
    for n in (20, 30):
        name, data = f"sales{n}.txt", f"Revenue was {n} million.".encode()
        did = kb.add_file(group, name, data)
        import time
        for _ in range(100):
            if all(d["status"] == "ready" for d in kb.docs(group)):
                break
            time.sleep(.05)
        assert kb.add_file(group, name, data) == did
    assert len({r["doc_id"] for r in kb.search("compare revenue", [group], k=2)}) == 2


@pytest.mark.parametrize("name,expected", [("SUM", "6"), ("MIN", "2"), ("MAX", "4"), ("AVERAGE", "3")])
def test_totals(name, expected):
    from decimal import Decimal
    from openpyxl.formula import Tokenizer
    from office_tools._excel_audit import arithmetic
    tokens = Tokenizer(f"={name}($A$1:A2)").items
    assert arithmetic(tokens, {"A1": Decimal(2), "A2": Decimal(4)}) == expected
    with pytest.raises(KeyError):
        arithmetic(tokens, {"A1": Decimal(2)})
