"""The server's own tools that find sources: a web search, passages of documents, whole documents. One class a tool, with
all that a reply does with it. Its row is in chat_tools.py, the words that the page shows in static/app-tools.js."""
import re
from time import gmtime, monotonic, strftime
from typing import Tuple

from . import state as shared
from .admission import estimate_tokens
from .chat_tools import about
from .grounding import (MUCH_CONTEXT, compact_passage, compact_sources, evidence_budget, focused_sources, local_query,
                        missing_evidence, select_evidence, source_excerpt)
from .library import NAMED, NOTES, PART, READ_SECONDS, flowing, is_table, pages, portions
from .planning import request_text
from .plan_requirements import web_intent
from .sql_server import Unavailable, folded, words as named
from .verification import visible_answer
from .websearch import PAGES_TEXT, plan_queries, web_search
from .workers import apart


class Lookup:
    """A tool in one reply (tool_loop.Reply). Its calls run in a worker, the rest on the reply's own thread."""
    name = ""
    whole = False    # it takes a document by its name and reads all of it

    def __init__(self, reply):
        self.reply = reply
        self.kind = about(self.name).kind

    @staticmethod
    def offered(reply) -> bool:
        raise NotImplementedError

    def definition(self) -> dict:
        """The parameters and the description that the engine gets."""
        raise NotImplementedError

    def note(self) -> str:
        """A line for the system message on when to use it."""
        return ""

    def call(self, args) -> Tuple[str, tuple]:
        """What the page shows about a call, and the function that runs it with its arguments."""
        raise NotImplementedError

    def read(self, value, event, together):
        """What the model reads of the result, and its sources for the page. `together` calls share the round."""
        raise NotImplementedError

    def failed(self, error) -> str:
        """What the model reads after an error."""
        self.reply.recovery.closed.add(self.name)
        # Small models tend to fill a failed search with made-up "current" facts; say plainly what to do.
        return (f"Search failed: {error}. The search isn't working right now, so don't search again. "
                "Tell the user you couldn't search, and don't present guesses as current facts.")


# Somebody asks for the web, in English or Vietnamese without accents. "Orders on our web shop" and "sold online" don't.
ASKED = re.compile(r"\b(?:search|find|look|check|browse|see)\b.{0,80}\b(?:on|in|from|over) the (?:web|internet)\b|"
                   r"\b(?:search|browse|check|use|try) (?:the )?(?:web|internet|google)\b|\b(?:web|internet|google|online) search\b|"
                   r"^google\b|\bgoogle (?:it|him|her|them|this|that)\b|\b(?:on|with|via|using) google\b|"
                   r"\b(?:tim|tra|kiem|xem)\b.{0,80}\b(?:tren|len|tu|qua) (?:mang|web|internet|google)\b|"
                   r"\b(?:tim|tra|tra cuu|kiem tra) (?:web|mang|internet|google|online|truc tuyen)\b|"
                   r"\b(?:search|look up|tra cuu|tim thong tin)\b.{0,80}\b(?:online|truc tuyen)\W*$")
NAME_SECONDS, QUIET = 6, 60     # how long a search waits for the database, and how long it isn't asked again after that


class Inside(ValueError):
    """A search that would tell a search engine about somebody in the company's database."""


class WebSearch(Lookup):
    name = "web_search"

    @staticmethod
    def offered(reply):
        return bool(reply.web and not (reply.policy and web_intent(reply.question_text) == "excluded"))

    @property
    def database(self):
        """Whether this person may ask the company's database."""
        return any(t.requires == "database" for t in self.reply.server_tools or ())

    def definition(self):
        return {"type": "function", "function": {
            "name": self.name,
            "description": (
                "Search the web. Use it when the question needs current or specific facts you may "
                "not know or that may have changed: news, prices, versions, releases, events, people, "
                "opening hours, sports results. Don't use it for general knowledge, math, coding, "
                "writing or chit-chat."
                + (" Never for this company's customers or staff: they are in query_database." if self.database else "")),
            "parameters": {
                "type": "object",
                "properties": {"queries": {
                    "type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2,
                    "description": ("1 or 2 short search queries: keywords as typed into a search engine, not the "
                                    "user's whole message. Name the exact thing (full names, places, versions). "
                                    "For news or recent events add the month and year. Give a 2nd query only "
                                    "for a 2nd part of the question or another good wording.")}},
                "required": ["queries"]}}}

    def note(self):
        return "You can call web_search when a question needs current or specific facts from the internet."

    def call(self, args):
        ctx = self.reply.ctx
        queries = plan_queries(args, ctx.now(), ctx.user_text)
        words = " · ".join(p["q"] for p in queries)
        return (words,
                (apart, "lookup", self.reply.cancel, self.search, queries, words) if queries else (list,))

    def search(self, queries, words):
        if name := self.known(words):
            raise Inside(f"{name} is in the company's database, so that name isn't searched on the web unless you ask for a web search")
        return web_search(queries)

    def known(self, words):
        """Who of the company's database these words name. None too when somebody asked for the web, or the database can't say."""
        database, question = shared.DATABASE, request_text(self.reply.messages)
        if not self.database or ASKED.search(folded(question)):
            return None
        if name := next((n for n in getattr(self.reply.ctx, "inside", ()) if len(named(n)) > 1 and named(n) <= named(words)), None):
            return name
        if monotonic() < database.quiet_until:
            return None
        try:
            return apart("database", self.reply.cancel, database.knows, words, question, timeout=NAME_SECONDS)
        except (TimeoutError, Unavailable, ValueError):
            database.quiet_until = monotonic() + QUIET
            return None

    def read(self, value, event, together):
        yield from ()
        results, parts = [], []
        for r in value:
            body = source_excerpt(r["snippet"] + ("\n" + r["text"] if r.get("text") else ""))
            if not body.strip():
                continue
            n = self.reply.number()
            day = f"\nDate: {strftime('%Y-%m-%d', gmtime(r['published']))}" if r.get("published") else ""
            parts.append(f"[{n}] {r['title']}\nURL: {r['url']}{day}\n{body}")
            results.append({"n": n, "title": r["title"], "url": r["url"], **({"source": r["source"]} if r.get("source") else {}),
                            **({"passage": body[:PAGES_TEXT + 300]} if self.reply.policy else {})})
        missing = getattr(value, "missing", "")
        if missing and parts:
            alone = all(r.get("source") == "index" for r in value)      # else one of two searches was answered
            event["note"] = missing if alone else f"One of the searches is missing: {missing}"
            parts.append(f"Note: {event['note']}. " + ("These pages are only from this server's own web index. " if alone else "") +
                         "If they don't have the answer, say so, and say that the web search was incomplete.")
        return "\n\n".join(parts) or ("No results found. Say the search provided no evidence. "
                                      "Do not invent a citation."), results

    def failed(self, error):
        if isinstance(error, Inside):
            return f"Not searched: {error}. Look with query_database, answer from there, and say what the tables don't hold."
        return super().failed(error)


class SearchDocuments(Lookup):
    name = "search_documents"

    @staticmethod
    def offered(reply):
        return bool(reply.kb_collections)

    def definition(self):
        collections = self.reply.kb_collections
        return {"type": "function", "function": {
            "name": self.name,
            "description": ("Search the user's own documents (knowledge base). Use it whenever the question "
                            "might be answered by their files: policies, manuals, notes, contracts, reports, "
                            "anything about their work or organization. Available collections: "
                            + ", ".join(collections) + "."),
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string", "description": "What to look for, in a few words"},
                "collection": {"type": "string", "enum": collections,
                               "description": "Optional: search only this collection"}},
                "required": ["query"]}}}

    def note(self):
        return ("You can call search_documents to look things up in the user's own documents "
                f"(collections: {', '.join(self.reply.kb_collections)}). Prefer it for questions about their "
                "files, work or organization.")

    def call(self, args):
        query = local_query(str(args.get("query", "")).strip(), self.reply.messages)
        return query, (apart, "passages", self.reply.cancel, self.search, args, query)

    def search(self, args, query):
        colls, ctx = self.reply.kb_collections, getattr(self.reply.backend, "ctx", None)
        if args.get("collection") in colls:
            colls = [args["collection"]]
        many = 10 if isinstance(ctx, int) and ctx >= MUCH_CONTEXT else 5
        return shared.KB.search(query, colls, many, min_similarity=self.reply.kb_min_similarity) if shared.KB and query else []

    def read(self, value, event, together):
        yield from ()
        reply, query = self.reply, event["query"]
        found = select_evidence(value, query, evidence_budget(getattr(reply.backend, "ctx", None), reply.msgs,
                                                              reply.opts.get("max_tokens")))
        if reply.compact:
            found = focused_sources(found, query)
        include_title = any(word in query.casefold() for word in
                            ("filename", "file name", "which file", "which document", "tên tệp", "tài liệu nào"))
        results, parts = [], []
        for r in found:
            passage = source_excerpt(r["text"])
            if not passage:
                continue
            n, page = reply.number(), (f", page {r['page']}" if r["page"] else "") + ", read from a scan" * bool(r.get("scan"))
            above = source_excerpt(r.get("heading") or "")
            if reply.compact and not include_title:
                parts.append(f"{above}: {compact_passage(passage)} [{n}]" if above else f"{compact_passage(passage)} [{n}]")
            else:
                parts.append("\n".join(x for x in (f"[{n}] {r['name']} ({r['collection']}{page})", above, passage) if x))
            results.append({"n": n, "title": r["name"] + (f" · p. {r['page']}" if r["page"] else ""),
                            "url": f"/api/kb/file/{r['doc_id']}" + (f"#page={r['page']}" if r["page"] else ""),
                            "collection": r["collection"], "query": query[:300], **({"scan": True} if r.get("scan") else {}),
                            "passage": (f"{above}\n\n{passage}" if above else passage)[:1800]})
        if reply.compact:
            return compact_sources(parts) or missing_evidence(reply.messages), results
        return "\n\n".join(parts) or ("No supporting passages found. Say that the documents do not establish the answer. "
                                      "Do not invent a citation."), results


def coverage(previous, document, total, start, end, size):
    """Merge actual ranges. Starting near the end cannot fill an earlier hole."""
    previous = previous or {}
    identity = dict(document=document, total=total, part_size=size)
    spans = []
    if all(previous.get(k) == v for k, v in identity.items()):
        spans.extend(previous["ranges"])
    if 1 <= start <= end <= total:
        spans.append([start, end])
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    next_part = merged[0][1] + 1 if merged and merged[0][0] == 1 else 1
    return dict(identity, ranges=merged, next_part=next_part if next_part <= total else None)


class ReadDocument(Lookup):
    name = "read_document"
    whole = True

    @staticmethod
    def offered(reply):
        return bool(reply.library)

    def definition(self):
        docs = self.reply.library.docs
        return {"type": "function", "function": {
            "name": self.name,
            "description": ("Read one of the user's documents from start to end. Use it to summarize or explain a whole document, or to "
                            "list everything in it. For a single fact use search_documents."),
            "parameters": {"type": "object", "required": ["document"], "additionalProperties": False, "properties": {
                "document": {"type": "string", "description": "Its name", **({"enum": list(docs)} if len(docs) <= NAMED else {})},
                "from_part": {"type": "integer", "minimum": 1,
                              "description": "Only to go on with a long document, from the part that the last result names"}}}}}

    def note(self):
        return ("To summarize a document or list everything in it, call read_document instead: a search finds only pieces."
                if SearchDocuments.name in self.reply.lookups else "")

    def call(self, args):
        return str(args.get("document", "")).strip(), (apart, "passages", self.reply.cancel, self.reply.library.read, args)

    def read(self, value, event, together):
        """A document from start to end. One that is too long for the context is read in parts, and the model's
        notes on each part take its place."""
        reply, doc, flow = self.reply, value.doc, flowing(value.parts)
        source = reply.source(doc, flow[0][1] if flow else "")
        title, whole = f"[{source['n']}] {doc['name']} ({doc['collection']})", source_excerpt("\n\n".join(t for _, t in flow))
        ctx = getattr(reply.backend, "ctx", None)
        ctx = ctx if isinstance(ctx, int) and ctx > 0 else 16_384
        room = ctx - min(reply.opts.get("max_tokens") or 512, ctx // 4) - estimate_tokens(reply.msgs, {"tools": reply.own + reply.client_tools})
        room = max(room - 300, 400) // max(1, together)   # tokens for this result
        chunk = min(PART, max(2000, (ctx - 1200) * 2))
        previous = next((s.coverage for s in reply.graph.steps if s.id == event.get("step_id")), None) if reply.graph else None

        def covered(total, end):
            data = coverage(previous, doc["id"], total, value.start, end, chunk)
            if reply.policy:
                event["coverage"] = data
            return data["next_part"]

        if len(whole) <= room * 5 // 2 and value.start == 1:
            covered(1, int(bool(whole.strip())))
            return f"{title}, the whole document:\n{whole}", [source]
        if is_table(doc):
            lines = whole.split("\n")
            top = "\n".join(lines[:30])[:room * 2]
            covered(1, int(top == whole))
            return (f"{title}, a table of about {len(lines):,} lines. Its first ones:\n{top}\n\nUse analyze_table for figures about "
                    "all rows, or for the rows that match something."), [source]
        parts = portions(flow, chunk)
        total, notes, end, n = len(parts), [], monotonic() + READ_SECONDS, value.start - 1
        if n >= total:
            covered(max(1, total), 0)
            return f"{title} has only {total} parts.", [source]
        size = max(100, min(800, (room - 100) // (total - n)))   # tokens of notes on one part
        request = request_text(reply.messages)[-1500:]
        while n < total and (n == value.start - 1 or monotonic() < end) and size * (len(notes) + 1) <= room and not reply.cancel.is_set():
            first, last, text = parts[n]
            n += 1
            yield {"search": {**event, "status": "searching", "part": f"{n} of {total}"}}
            said = self.take_notes([{"role": "system", "content": NOTES.format(i=n, n=total, request=request)},
                                    {"role": "user", "content": source_excerpt(text)}], size)
            if not said:
                n -= 1
                break
            if said.strip(".* ") != "NOTHING":
                notes.append(f"Part {n}{pages(first, last)}:\n{said}")
            else:
                notes.append(f"Part {n}{pages(first, last)}: nothing about the request.")
        next_part = covered(total, n)
        source["passage"] = "\n\n".join(notes)[:1800]
        done = f"notes from all {total} parts" if n == total and value.start == 1 else f"notes from parts {value.start} to {n} of {total}"
        if not notes:
            done = "no usable notes"
        more = (f"\n\nPart {next_part} is not read yet. Say so in the answer. To go on, call read_document with from_part={next_part}."
                if next_part else "")
        return f"{title}, {done}:\n" + "\n\n".join(notes) + more, [source]

    def take_notes(self, messages, size):
        """What the model writes about one part. If it is too long it ends after a whole line."""
        said, cut = [], False
        for piece in self.reply.backend.stream(messages, self.reply.cancel, max_tokens=size, temperature=0,
                                               template_kwargs={"enable_thinking": False}):
            if isinstance(piece, str):
                said.append(piece)
            else:
                self.reply.charge(piece)
                cut = piece.get("finish_reason") == "length"
        text = visible_answer("".join(said)).strip()
        return (text.rpartition("\n")[0] or text) + "\n(These notes end here. There is more in this part.)" if cut else text

    def failed(self, error):
        return str(error) if isinstance(error, ValueError) else super().failed(error)   # no such document: it names the ones there are


LOOKUP_CLASSES = (WebSearch, SearchDocuments, ReadDocument)    # in the order in which the model gets them
