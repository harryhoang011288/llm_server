"""Scanned pages of the knowledge base, read by the chat model from a picture of the page.

It is background work: other replies come first, and a page is given up and started again when somebody waits.
Without a model that can read pictures, Windows reads the pages with its own OCR."""
import asyncio
import os
import re
import threading
from contextlib import aclosing

from .admission import Ticket
from .scheduler import QueueFull
from .workers import WorkerBusy, document

PROMPT = """Write out all text on this page exactly as it stands, from top to bottom, in its own language. \
Use Markdown: "#" before headings, and a table with "|" for a table. Do not translate, explain, correct or add anything. \
If there is no text, write only: EMPTY"""
MAX_TOKENS = 4096   # for one page; a full page with a table takes about 2,000
CUTS = 3            # so often a page gives way to a waiting chat; then it is read to its end
PAUSE = 5           # seconds between two looks for something to do


def clean(text):
    """The text of a page from the model's reply."""
    text = re.sub(r"(?s)^.*</think>", "", text).strip()
    if fenced := re.fullmatch(r"(?s)```\w*\n(.*?)\n?```", text):
        text = fenced[1].strip()
    if loop := repeating(text):
        text = text[:loop]
    return "" if text.strip(' ."*') == "EMPTY" else tables(text)


def tables(text):
    """The same text with every table written as | a | b |. Small models leave out the outer lines, or start the
    names with a "#". In a table printed without lines they can also take two columns for one. The names say so then."""
    lines = text.split("\n")
    cells = [[c.strip() for c in re.sub(r"^\s*(#+\s+)?\|?|\|?\s*$", "", line).split("|")] if "|" in line else [] for line in lines]
    start = 0
    for i in range(len(lines) + 1):
        if i < len(lines) and len(cells[i]) > 1:
            continue
        if i - start > 1:   # at least two lines with cells next to each other
            rows = [row for row in cells[start:i] if any(row) and not all(re.fullmatch(r":?-+:?", c) for c in row)]
            if len(rows) > 2 and sum(len(row) == len(rows[0]) for row in rows[1:]) * 2 < len(rows) - 1:
                rows[0][0] = f"[names not in line with the cells] {rows[0][0]}"
            lines[start:i] = ["| " + " | ".join(row) + " |" for row in rows] + [None] * (i - start - len(rows))
        start = i + 1
    return "\n".join(line for line in lines if line is not None)


def repeating(text):
    """Where a reply starts to repeat itself (small models can write the same line without end), else None."""
    found = re.search(r"(.{4,300}?)\1{7,}\s*$", text[-4000:], re.S)
    return max(0, len(text) - 4000) + found.end(1) if found and re.search(r"\w", found[1]) else None


class ScanReader:
    """Reads the pages that `KnowledgeBase.next_scan` names, one after another."""

    def __init__(self, kb, backend, scheduler):
        self.kb, self.backend, self.scheduler = kb, backend, scheduler
        self.cuts = 0
        kb.can_read = None   # not known until the model is loaded

    async def run(self):
        while True:
            busy = False
            try:
                busy = await self.step()
            except Exception as e:   # e.g. a full disk: go on later
                print("Reading scanned pages failed:", e)
            if not busy:
                await asyncio.sleep(PAUSE)

    async def step(self):
        """Reads one page, or a few with Windows OCR. False if there is nothing to do now."""
        status = getattr(self.backend, "status", "ok")
        if status == "loading":
            return False
        sees = status == "ok" and bool(self.backend.vision)
        reader = self.backend.name if sees else "Windows OCR" if os.name == "nt" else None
        await asyncio.to_thread(self.kb.set_reader, reader)
        if not self.kb.can_read or not (found := await asyncio.to_thread(self.kb.next_scan)):
            return False
        did, name, path, pages = found
        try:
            data = await asyncio.to_thread(_read, path)
            if sees:
                pages = pages[:1]
                texts = {pages[0]: await self.look(name, data, pages[0])}
            else:
                from .windows_ocr import recognize
                pages = pages[:12]
                which = ([n - 1 for n in pages],) if name.lower().endswith(".pdf") else ()   # a picture file has no pages
                read = await asyncio.to_thread(recognize, data, *which)
                texts = {n: read.get(n - 1, "").strip() for n in pages}
        except GaveWay:
            self.cuts += 1
            return True
        except (QueueFull, WorkerBusy):   # later
            return False
        except Exception as e:
            self.cuts = 0
            await asyncio.to_thread(self.kb.scan_failed, did, pages, str(e) or type(e).__name__)
            return False
        self.cuts = 0
        await asyncio.to_thread(self.kb.scan_read, did, texts, reader)
        return True

    async def look(self, name, data, page):
        picture = await asyncio.to_thread(document, name, data, threading.Event(), picture=page)
        if not picture:
            return ""   # an empty page
        ticket, asked = self.request(picture)
        task = asyncio.create_task(self.ask(ticket, *asked))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=.5)
                if ticket.held is not None and self.scheduler.waiting and self.cuts < CUTS and not task.done():
                    raise GaveWay()
            return clean(task.result())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def request(self, picture):
        messages = [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + picture}}, {"type": "text", "text": PROMPT}]}]
        # The picture takes about 1,300 tokens of the context.
        room = max(512, (self.backend.ctx or 16384) - 2000)
        options = {"max_tokens": min(MAX_TOKENS, room), "temperature": 0, "template_kwargs": {"enable_thinking": False}}
        return Ticket.for_request(messages, options, workload="background"), (messages, options)

    async def ask(self, ticket, messages, options):
        text = ""
        async with self.scheduler.slot(ticket=ticket), aclosing(
                self.scheduler.generate(messages, options, ticket.since, ticket)) as pieces:
            async for piece in pieces:
                if isinstance(piece, str):
                    text += piece
                    if "\n" in piece and repeating(text):
                        break
        return text


class GaveWay(Exception):
    """Somebody waits for the model."""


def _read(path):
    with open(path, "rb") as f:
        return f.read()
