"""Picks what the model reads of the pages that a search found: the pieces that say most about the question.

Their words decide first. If the server has an embedding model, it then compares the best of them with the question by meaning,
which finds an answer in other words, or in another language. A list or table that the question wants isn't cut up."""
import re
import threading
import time
from typing import Callable, Dict, List, NamedTuple, Optional

from . import state as shared
from .embeddings import prefixes
from .web_ranking import joined, pieces, read_query, tokens, worth

COMPARED = 32       # pieces that the embedding model reads
AT_ONCE = 8         # in one call
SECONDS = 1.5       # after which it starts no other call. What it hasn't read keeps the points of its words
LONGEST = 3         # seconds until the search goes on without it
MEANING = 8         # how much more than words the meaning counts (a cosine is between 0 and 1)
PLACE = .1          # points that a page loses for each better result before it
NEXT = .5           # points that a piece gets when the one before it is chosen
ROWS = 5            # points instead, if the question wants a list and both are part of one
EARLY = .5          # points for the first 1500 characters of a page, if the question wants a list: it often starts there
LINE = 90           # characters: the lines of a table or list are shorter than this
_LIST = re.compile(r"\b(?:list|table|all|every|names? of|types|kinds|standings|ranking|schedule|calendar|members?|top \d+|by year|versions|codes|colou?rs|"
                   r"methods|holidays|countries|states|cities|zones|danh sách|bảng|biểu|lịch|các|những|gồm|tất cả|mấy loại|xếp hạng|giá)\b", re.I)
LEAST = 120         # characters: a shorter rest of the room stays empty


class Piece(NamedTuple):
    page: int
    start: int
    end: int


def rows(text: str) -> bool:
    """Whether this piece of a page is part of a table or list."""
    return sum(0 < len(line) < LINE for line in text.split("\n")) >= 4


def choose(questions: List[str], pages: Dict[int, dict], room: int, embed: Optional[Callable] = None) -> Dict[int, str]:
    """pages: {place among the results: {"title", "text", "weight": how rare the words are, if known}} -> {place: the best of its text},
    together about `room` characters. Several questions share them."""
    if sum(len(p["text"]) for p in pages.values()) <= room:
        return {i: p["text"] for i, p in pages.items()}
    found = {}      # piece -> its words
    for i, page in pages.items():
        found.update((Piece(i, a, b), tokens(page["text"][a:b])) for a, b in pieces(page["text"]))
    points = []     # for each question: piece -> points
    lists = [bool(_LIST.search(question)) for question in questions]
    for question, listed in zip(questions, lists):
        mine, words = {}, read_query(question).words
        for i, page in pages.items():
            own = [p for p in found if p.page == i]
            for p, n in zip(own, worth([found[p] for p in own], words, page.get("weight"))):
                mine[p] = n - PLACE * i + (EARLY if listed and p.start < 1500 else 0)
        points.append(mine)
    if embed:
        best = [sorted(mine, key=mine.get, reverse=True) for mine in points]
        # The best of each question in turn, as many as the model can read.
        best = list(dict.fromkeys(p for row in zip(*best) for p in row))[:COMPARED]
        near = compare(questions, best, [f"{pages[p.page]['title']}\n{pages[p.page]['text'][p.start:p.end]}" for p in best], embed)
        for mine, sims in zip(points, near):
            least = min(sims.values())
            for piece in mine:
                mine[piece] += MEANING * sims.get(piece, least)
    after = {(p.page, p.start): p for p in found}
    chosen, left, turn = {}, room, 0
    while left >= LEAST and len(chosen) < len(found):
        mine, listed = points[turn % len(points)], lists[turn % len(points)]
        piece = max((p for p in mine if p not in chosen), key=mine.get)
        chosen[piece] = min(piece.end, piece.start + left - 3)
        left, turn = left - (chosen[piece] - piece.start + 3), turn + 1
        # A table or a list goes on in the next piece, which may have none of the question's words.
        if (more := after.get((piece.page, piece.end))) and more not in chosen:
            mine[more] += ROWS if listed and all(rows(pages[p.page]["text"][p.start:p.end]) for p in (piece, more)) else NEXT
    return {i: joined(page["text"], [(p.start, end) for p, end in chosen.items() if p.page == i])
            for i, page in pages.items() if any(p.page == i for p in chosen)}


def compare(questions, best, texts, embed) -> List[Dict[Piece, float]]:
    """For each question, how close these pieces are to it by meaning, as far as the model gets in SECONDS. [] if it can't say."""
    import numpy as np
    done, over = [], threading.Event()

    def work():
        end, asked = time.monotonic() + SECONDS, None
        try:
            for n in range(0, len(texts), AT_ONCE):
                found = np.asarray(embed(questions if asked is None else [], texts[n:n + AT_ONCE]), dtype=np.float32)
                found /= np.linalg.norm(found, axis=1, keepdims=True) + 1e-9
                if asked is None:
                    asked, found = found[:len(questions)], found[len(questions):]
                done.append((n, asked @ found.T))
                if time.monotonic() > end:
                    break
        except Exception as e:
            print(f"Web search goes by words alone: {type(e).__name__}: {e}")
        finally:
            over.set()
    threading.Thread(target=work, daemon=True, name="web-meaning").start()
    over.wait(LONGEST)
    ready = list(done)
    return [{best[n + i]: float(x) for n, near in ready for i, x in enumerate(near[q])} for q in range(len(questions))] if ready else []


def model() -> Optional[Callable]:
    """What turns questions and texts into vectors, if this server has it ready."""
    embedder = getattr(shared.KB, "embedder", None)
    if not embedder or embedder.status != "ok":
        return None
    before_question, before_text = prefixes(embedder.name)
    return lambda questions, texts: embedder.embed([before_question + q for q in questions] + [before_text + t for t in texts])
