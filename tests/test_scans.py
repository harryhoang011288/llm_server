"""Scanned pages of the knowledge base, read by the chat model."""
import asyncio
import io
import sqlite3
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from conftest import FAKE_ENGINE
from llmserver import scans
from llmserver.extract import page_picture, pdf_pages
from llmserver.knowledge import KnowledgeBase
from llmserver.scheduler import Scheduler
from test_search_models_kb import upload, wait_indexed

PAGE = "# Nội quy kho\n\nKho mở cửa lúc 7 giờ 30.\n\n| Mã | Giá |\n| --- | --- |\n| P-100 | 1.250.000 |\n"


def picture(text="scan", size=(600, 850)):
    page = Image.new("RGB", size, "white")
    if text:
        ImageDraw.Draw(page).text((60, 60), text, fill="black", font_size=40)
    return page


def scanned(*texts, kind="PDF"):
    out, pages = io.BytesIO(), [picture(t) for t in texts]
    pages[0].save(out, kind, **({"save_all": True, "append_images": pages[1:]} if kind == "PDF" else {}))
    return out.getvalue()


def mixed():
    """A page with text, then a scan with only a scanner app's line printed on it, then a scan."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    out = PdfWriter()
    for texts, scan in ((["Clause 1. The rent is 500 dollars a month and is due on the first day."], False), (["Scanned by App"], True), ([], True)):
        if scan:
            page = out.add_page(PdfReader(io.BytesIO(scanned("a scan"))).pages[0])
        else:
            page = out.add_blank_page(595, 842)
        if texts:
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F9 11 Tf 50 700 Td ({texts[0]}) Tj ET".encode())
            old = page.get("/Contents")
            page[NameObject("/Contents")] = out._add_object(stream) if old is None else __import__("pypdf").generic.ArrayObject(
                [old.indirect_reference or out._add_object(old.get_object()), out._add_object(stream)])
            fonts = page.setdefault(NameObject("/Resources"), DictionaryObject()).get_object()
            fonts[NameObject("/Font")] = DictionaryObject({NameObject("/F9"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica")})})
    data = io.BytesIO()
    out.write(data)
    return data.getvalue()


class Model:
    """A chat model that sees. `say`: the reply, or an exception, or a function of the number of calls."""
    name, vision, ctx, status = "sees.gguf", True, 8192, "ok"

    def __init__(self, say=PAGE):
        self.say, self.calls = say, []

    def stream(self, messages, cancel, **opts):
        self.calls.append((messages, opts))
        said = self.say(len(self.calls)) if callable(self.say) else self.say
        if isinstance(said, Exception):
            raise said
        for part in said if isinstance(said, list) else [said]:
            if cancel.is_set():
                return
            if part is None:
                time.sleep(.05)
            else:
                yield part


def settled(kb, wanted=("ready",)):
    end = time.time() + 20
    while time.time() < end and not (kb.docs() and all(d["status"] in wanted for d in kb.docs())):
        time.sleep(.05)
    return {d["name"]: d for d in kb.docs()}


@pytest.fixture
def base(tmp_path):
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("Work")
    yield kb
    kb.db.close()


def read(kb, model, steps=30):
    """Runs the reader until it has nothing to do."""
    async def go():
        reader = scans.ScanReader(kb, model, Scheduler(model, 8, 1))
        for _ in range(steps):
            await asyncio.to_thread(kb.queue.join)
            if not await reader.step() and not kb.next_scan():
                break
        await asyncio.to_thread(kb.queue.join)
    asyncio.run(go())


def test_scanned_pages_are_found(base):
    base.can_read = None   # the chat model still loads
    base.add_file("Work", "Nội quy.pdf", scanned("one", "", "three"))
    base.add_file("Work", "Hợp đồng.pdf", mixed())
    base.add_file("Work", "Ảnh.png", scanned("photo", kind="PNG"))
    base.queue.join()
    docs = settled(base, ("ready", "indexing"))
    assert docs["Nội quy.pdf"]["status"] == "indexing" and docs["Nội quy.pdf"]["scans"] == {"pages": 3, "read": 0, "failed": 0}
    assert docs["Hợp đồng.pdf"]["status"] == "ready" and docs["Hợp đồng.pdf"]["scans"]["pages"] == 2
    assert base.search("rent clause")[0]["page"] == 1 and not base.search("rent clause")[0]["scan"]
    model = Model(lambda n: PAGE.replace("kho", f"kho {n}").replace("P-100", f"P-{n}00"))
    read(base, model)
    docs = settled(base)
    assert {d["scans"]["read"] for d in docs.values()} == {3, 2, 1}
    assert len(model.calls) == 5   # the empty page isn't shown to the model
    messages, options = model.calls[0]
    assert messages[0]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert options["temperature"] == 0 and options["template_kwargs"] == {"enable_thinking": False}
    hit = base.search("gia P-400")[0]   # the document with the fewest pages left comes first
    assert hit["scan"] and hit["name"] == "Nội quy.pdf" and hit["page"] == 1 and hit["heading"] == "Nội quy kho 4"
    assert "Mã | Giá\nP-400 | 1.250.000" in hit["text"]
    assert not any("Scanned by App" in h["text"] for h in base.search("scanned app", k=8))   # the model has read the whole page
    assert all(h["page"] is None for h in base.search("kho", k=8) if h["name"] == "Ảnh.png")
    # What was read is kept: indexing again asks no one.
    base.reindex(docs["Nội quy.pdf"]["id"])
    base.queue.join()
    assert base.next_scan() is None and settled(base)["Nội quy.pdf"]["chunks"]
    # Another model reads it again on Re-index. Until then the text stays.
    base.set_reader("better.gguf")
    base.reindex(docs["Nội quy.pdf"]["id"])
    base.queue.join()
    assert base.next_scan()[3] == [1, 2, 3] and any(h["name"] == "Nội quy.pdf" for h in base.search("kho", k=8))
    base.delete_doc(docs["Nội quy.pdf"]["id"])
    assert base.next_scan() is None and base.db.execute("SELECT COUNT(DISTINCT doc_id) FROM scans").fetchone()[0] == 2


def test_new_version_waits_for_its_scans(base):
    base.set_reader("sees.gguf")
    base.add_file("Work", "Quy định.pdf", scanned("first"))
    read(base, Model("Giờ làm việc từ 8 giờ sáng."))
    base.add_file("Work", "Quy định.pdf", scanned("second", "and more"))
    base.queue.join()
    assert "8 giờ" in base.search("giờ làm việc")[0]["text"] and len(base.docs()) == 2
    read(base, Model("Giờ làm việc từ 9 giờ sáng."))
    assert "9 giờ" in base.search("giờ làm việc")[0]["text"] and len(settled(base)) == len(base.docs()) == 1


def test_a_model_that_cannot_see(base, monkeypatch):
    monkeypatch.setattr(scans.os, "name", "posix")
    base.can_read = None
    base.add_file("Work", "Scan.pdf", scanned("one"))
    base.queue.join()
    blind = Model()
    blind.vision = False
    read(base, blind, steps=1)
    base.queue.join()
    doc = settled(base, ("error",))["Scan.pdf"]
    assert "a chat model that can read pictures" in doc["error"] and not blind.calls
    read(base, Model())   # another model is chosen: it goes on by itself
    assert settled(base)["Scan.pdf"]["chunks"]


def test_pages_that_fail_are_left_out(base):
    base.can_read = None
    base.add_file("Work", "Scan.pdf", scanned("one", "two"))
    base.queue.join()
    model = Model(lambda n: ValueError("bad picture") if n <= 3 else PAGE)
    read(base, model)
    doc = settled(base)["Scan.pdf"]
    assert doc["scans"] == {"pages": 2, "read": 1, "failed": 1} and doc["chunks"] and len(model.calls) == 4
    base.reindex(doc["id"])   # asks for them again
    read(base, Model())
    assert settled(base)["Scan.pdf"]["scans"] == {"pages": 2, "read": 2, "failed": 0}


def test_a_waiting_chat_goes_first(base):
    base.can_read = None
    base.add_file("Work", "Scan.pdf", scanned("one"))
    base.queue.join()
    model = Model([None] * 40 + [PAGE])

    async def say(scheduler):
        return [part async for part in scheduler.stream([{"role": "user", "content": "hi"}])]

    async def go():
        scheduler = Scheduler(model, 8, 1)
        reader = scans.ScanReader(base, model, scheduler)
        for n in range(scans.CUTS + 1):
            page = asyncio.create_task(reader.step())
            while not scheduler.active:
                await asyncio.sleep(.02)
            chat = asyncio.create_task(say(scheduler))
            assert await page and (reader.cuts == n + 1 if n < scans.CUTS else reader.cuts == 0)
            assert PAGE in await chat
        # A page that waits for a running chat is not given up for it.
        base.reindex(base.docs()[0]["id"])
        with base.lock, base.db as db:   # the index may be writing
            db.execute("UPDATE scans SET done = 0")
        chat = asyncio.create_task(say(scheduler))
        while not scheduler.active:
            await asyncio.sleep(.02)
        assert await reader.step() and reader.cuts == 0 and PAGE in await chat
    asyncio.run(go())
    assert settled(base)["Scan.pdf"]["chunks"]


def test_windows_reads_them_without_such_a_model(base, monkeypatch):
    from llmserver import windows_ocr
    asked = []
    monkeypatch.setattr(windows_ocr, "recognize", lambda data, pages=None: asked.append(pages) or {n: f"Trang {n}: kho mở cửa" for n in pages or [0]})
    monkeypatch.setattr(scans, "os", SimpleNamespace(name="nt"))
    base.can_read = None
    base.add_file("Work", "Scan.pdf", scanned(*"abcdefghijklmn"))
    base.add_file("Work", "Photo.jpg", scanned("photo", kind="JPEG"))
    base.queue.join()
    blind = Model()
    blind.vision = False
    read(base, blind)
    assert {d["scans"]["read"] for d in settled(base).values()} == {14, 1} and sorted(len(p or [0]) for p in asked) == [1, 2, 12]


def test_scans_from_an_older_version_are_read(tmp_path):
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("Work")
    for name in ("Failed.pdf", "Note.pdf", "Plain.txt"):
        kb.add_file("Work", name, scanned("x", "y") if name != "Plain.txt" else b"Nothing about PDF text layers here")
    kb.queue.join()
    kb.db.close()
    db = sqlite3.connect(tmp_path / "knowledge.db")   # as version 1.0 left it
    db.executescript("""DROP TRIGGER docs_scans; DROP TABLE scans;
        UPDATE docs SET status = 'error', error = 'PDF has no text layer. Local OCR needs Windows' WHERE name = 'Failed.pdf';
        UPDATE docs SET status = 'ready', chunks = 1, layout = 1 WHERE name = 'Note.pdf';
        INSERT INTO chunks (doc_id, collection, page, text) SELECT id, 'Work', 2, '[No text layer. OCR unavailable.]' FROM docs
            WHERE name = 'Note.pdf';""")
    db.commit()
    db.close()
    kb = KnowledgeBase(tmp_path, None)
    kb.can_read = None
    time.sleep(.3)
    model = Model()
    read(kb, model)
    docs = settled(kb)
    assert {d["name"]: (d["scans"] or {}).get("read") for d in docs.values()} == {"Failed.pdf": 2, "Note.pdf": 2, "Plain.txt": None}
    assert not [h for h in kb.search("text layer", k=8) if "No text layer" in h["text"]]
    kb.db.close()


def test_reply_is_cleaned():
    assert scans.clean("```markdown\n# A\n\nb\n```") == "# A\n\nb" and scans.clean("EMPTY") == scans.clean(" **EMPTY** ") == ""
    row = "| Ống nhựa | 1.250.000 |\n"
    assert scans.clean("# Giá\n" + row * 60) == "# Giá\n" + row.rstrip()   # said once
    assert scans.clean("A\n" + "| | | |\n" * 30 + "Ký tên") == "A\nKý tên"   # an empty form is no loop
    sheet = "# Mã | Tên | Cỡ | Giá\nA1 | Ống 4 m | 45000\nA2 | Ống 5 m | 45500\nA3 | Ống 6 m | 46000\n\nHết | trang"
    assert scans.clean(sheet) == ("| [names not in line with the cells] Mã | Tên | Cỡ | Giá |\n| A1 | Ống 4 m | 45000 |\n"
                                  "| A2 | Ống 5 m | 45500 |\n| A3 | Ống 6 m | 46000 |\n\nHết | trang")
    assert scans.clean(PAGE) == PAGE.replace("| --- | --- |\n", "").strip()
    assert scans.clean("Tổng " + "." * 200).startswith("Tổng ....")


def test_page_pictures():
    data = scanned("one", "")
    page = Image.open(io.BytesIO(page_picture("a.pdf", data, 1)))
    assert page.format == "JPEG" and max(page.size) == 1280 and page_picture("a.pdf", data, 2) == b""
    out = io.BytesIO()
    picture().convert("RGBA").resize((3000, 1000)).save(out, "PNG")
    assert Image.open(io.BytesIO(page_picture("b.PNG", out.getvalue(), 1))).size == (1280, 427)
    found = []
    assert pdf_pages(mixed(), None, found)[0].startswith("Clause 1") and found == [1, 2]


def test_server_reads_scans(make_server, tmp_path):
    (tmp_path / "mm.gguf").write_bytes(b"GGUF")
    (tmp_path / "Nội quy.pdf").write_bytes(scanned("one", "two"))
    args = ("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--mmproj", tmp_path / "mm.gguf")
    s = make_server(*args, env={"FAKE_PAGE": PAGE})
    s.post("/api/kb/collections", json={"name": "Work"})
    upload(s, "Work", tmp_path / "Nội quy.pdf")
    doc = wait_indexed(s, 40)[0]
    assert doc["status"] == "ready" and doc["scans"] == {"pages": 2, "read": 2, "failed": 0}
    hits = s.post("/v1/kb/search", json={"query": "kho mo cua luc nao"}).json()["results"]
    assert hits[0]["scan"] and "7 giờ 30" in hits[0]["text"]
    reply = s.chat('tool:search_documents {"query":"kho mở cửa"}', knowledge_base=True)
    assert reply.is_success and "read from a scan" in s.engine_requests()[-1]["tool_text"]
