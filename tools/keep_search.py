"""Test branch only: real searches kept once, so that changes can be tried on them without asking anybody again.
keep_search.py collect 1/6 | keep_search.py replay"""
import json
import pickle
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent), str(Path(__file__).parent.parent / "tests")]
from benchmark_search import NO_NEWS, questions, right
from llmserver import state, websearch
from llmserver.web_answers import OwnSearch
from llmserver.web_index import WebIndex

FILES = "search_questions.tsv,search_questions_2.tsv,search_questions_3.tsv"
own = OwnSearch(WebIndex("data/search"))
own.index.set_options(paused=True)
own.remember = lambda results: None
state.OWN_SEARCH = own
KINDS = NO_NEWS | {"find", "none"}


def plan_of(question):
    return websearch.plan_queries({"query": question}, user_text=question)


def collect(part, of):
    kept = {"backup": {}, "text": {}, "at": time.time()}
    backup, live, stored = websearch.search_backup, websearch.fetch_page_text, own.text
    for kind, question, needed in questions(KINDS, 0, FILES)[part - 1::of]:
        plan = plan_of(question)
        for q in dict.fromkeys([p["q"] for p in plan] + ([question] if kind == "find" else [])):
            for attempt in (0, 1):
                time.sleep(5 + 40 * attempt)
                try:
                    kept["backup"][q] = backup(q)
                    break
                except Exception as e:
                    kept["backup"][q] = f"{type(e).__name__}: {e}"
        found = [r for p in plan for r in own.find(p["plain"], 6, p["q"] != p["plain"]).results]
        others = [r for q in {question, *(p["q"] for p in plan)} if isinstance(kept["backup"].get(q), list) for r in kept["backup"][q]]
        for these, read in ((found, stored), (others, live)):
            keep = lambda r, *more: kept["text"].setdefault(("own" if read is stored else "live", r["url"]), read(r, *more) if read is stored else read(r["url"]))
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(6) as pool:
                list(pool.map(keep, these))
        print(kind, question, len(found), len(others) or kept["backup"][plan[0]["q"]] if others or isinstance(kept["backup"][plan[0]["q"]], str) else 0, flush=True)
    Path("kept").mkdir(exist_ok=True)
    Path(f"kept/{part}.pickle").write_bytes(pickle.dumps(kept))


def replay():
    if len(sys.argv) > 2 and "," in sys.argv[2]:
        from llmserver import web_wanted
        web_wanted.NEAR, web_wanted.SHARE = int(sys.argv[2].split(",")[0]), float(sys.argv[2].split(",")[1])
    kept = {"backup": {}, "text": {}}
    for f in sorted(Path("kept").glob("*.pickle")):
        one = pickle.loads(f.read_bytes())
        for k in kept:
            kept[k].update(one[k])
        at = one["at"]
    asked, unknown = [], Counter()
    if not {"fresh", "stored"} & set(sys.argv):
        time.time = lambda: at + 300         # as old as they were
    blocked = [False]

    def search(query, **region):
        asked.append(query)
        found = kept["backup"].get(query)
        if blocked[0] or not isinstance(found, list):
            if query not in kept["backup"]:
                unknown["query"] += 1
            raise RuntimeError("blocked")
        return [dict(r) for r in found]

    def read(way, url):
        if (way, url) not in kept["text"]:
            unknown["page"] += 1
        return kept["text"].get((way, url), "")
    websearch.search_backup, websearch.fetch_page_text = search, lambda url: read("live", url)
    if "stored" in sys.argv:      # only what the index holds, so before and after can be compared
        own.text = lambda r, recent=False: r.get("page") or ""
    elif "fresh" in sys.argv:       # another index: its pages are read as they are now
        real, asked_before = own.text, {}

        def text(r, recent=False):
            if r["url"] not in asked_before:
                asked_before[r["url"]] = real(r, recent)
            return asked_before[r["url"]]
        own.text = text
    else:
        own.text = lambda r, recent=False: read("own", r["url"])
    websearch.PAGES_GRACE = .2
    if "meaning" in sys.argv:       # with the knowledge base's model, as on a server that has one
        import argparse
        import os

        from llmserver import web_parts
        from llmserver.embeddings import EmbedHolder
        holder = EmbedHolder(argparse.Namespace(embed_model=os.environ["EMBED"], llama_server=os.environ["LLAMA"], gpu_layers=0, threads=0, log_dir=None))
        while holder.status == "loading":
            time.sleep(.5)
        assert holder.status == "ok", holder.error
        web_parts.model = lambda: lambda q, t: holder.embed(q + t)
    option = dict(a.split("=", 1) for a in sys.argv if "=" in a)
    if "order" in option:       # words, or full4, keep8 ...: how much the meaning of a page counts, and whether the page that the index trusts stays first
        from llmserver import web_answers, web_parts
        from llmserver.web_ranking import focus
        real_find, how, much = own.find, option["order"][:4], float(option["order"][4:] or 0) if option["order"] != "words" else 0

        def find(query, n, recent=False):       # as on a server, where such a question gets the month and the year
            return real_find(query, n, recent or bool(websearch._RECENT.search(query)))

        def in_order(question, found):
            results = found.results
            if not much or not found.more or not results or results[0]["named"]:
                return results
            pages = {r["url"]: r for r in [*results, *found.more]}
            near = web_parts.compare([question], list(pages), [f"{r['title']}\n{focus(r['page'], r['words'], 600, r['weight']) if r['page'] else r['snippet']}" for r in pages.values()], web_parts.model())
            if not near:
                print("no answer from the model in time")
                return results
            least = min(near[0].values())
            ordered = sorted(pages.values(), key=lambda r: -r["score"] - much * near[0].get(r["url"], least))
            if how == "keep" and found.enough:
                ordered = [results[0], *(r for r in ordered if r["url"] != results[0]["url"])]
            return ordered[:len(results)]
        own.find, own.in_order = find, in_order
    news = {q for f in ("search_questions_3.tsv",) for _, q, _ in questions(KINDS, 0, f)}
    rows = []
    shard, shards = map(int, option.get("shard", "0/1").split("/"))
    for kind, question, needed in questions(KINDS, 0, FILES)[shard::shards]:
        plan, row = plan_of(question), {"kind": kind, "question": question, "new": question in news, "free": all(isinstance(kept["backup"].get(p["q"]), list) for p in plan_of(question))}
        for way in ("blocked",) if "alone" in sys.argv else ("both", "blocked") if "order" in option else ("own", "backup", "both", "blocked"):
            state.OWN_SEARCH, state.SETTINGS["search_backup"], blocked[0] = None if way == "backup" else own, way != "own", way == "blocked"
            asked.clear()
            try:
                found = websearch.web_search(plan)
            except Exception as e:
                found = []
                row["problem " + way] = f"{type(e).__name__}: {e}"[:80]
            text = "\0".join(f"{r['title']}\n{r['url']}\n{r.get('snippet', '')}\n{r.get('text', '')}" for r in found)
            row[way] = right(question, needed, text, [r["url"] for r in found]) if needed != ["none"] else way == "both" and bool(asked)
            if way == "blocked":
                row["own first"] = [r["url"] for r in found[:6]]
                full = own.find(plan[0]["plain"], 6).results
                row["in full"] = right(question, needed, "\0".join(f"{r['title']}\n{r['page']}" for r in full), [r["url"] for r in full]) if needed != ["none"] else None
            if way == "both":
                row.update(asked=bool(asked), first=[r["url"][:60] for r in found[:3]])
        rows.append(row)
        if "order" in option:
            print("RESULT", json.dumps([question, kind, row["free"], int(bool(row["both"])), int(bool(row["blocked"])), int(row["asked"])]), flush=True)
            continue
        if "alone" in sys.argv:
            continue
        if not row["both"] or not row["asked"]:
            print(f"{'new' if row['new'] else '   '} {kind:9}{question[:58]:60}" + "  ".join(f"{w} {'yes' if row[w] else 'no '}" for w in ("own", "backup", "both")) +
                  ("  trusted" if not row["asked"] else "") + ("" if row["free"] else "  (DuckDuckGo was blocked)") + f"  {row['first']}", flush=True)
    if "order" in option:
        return
    if "alone" in sys.argv:
        print("the index alone:", sum(r["blocked"] for r in rows), "old", sum(r["blocked"] for r in rows if not r["new"]), "new", sum(r["blocked"] for r in rows if r["new"]),
              {k: f"{sum(r['blocked'] for r in rows if r['kind'] == k)} of {n}" for k, n in Counter(r["kind"] for r in rows).items()})
        print("missed:", [r["question"] for r in rows if not r["blocked"] and r["kind"] != "none"])
        return
    for name, some in (("old", [r for r in rows if not r["new"]]), ("new", [r for r in rows if r["new"]]), ("all", rows)):
        free = [r for r in some if r["free"]]
        trusted = [r for r in some if not r["asked"]]
        print(f"{name}: {len(some)} questions, DuckDuckGo free for {len(free)}: both right {sum(r['both'] for r in free)}, DuckDuckGo alone {sum(r['backup'] for r in free)}, own alone {sum(r['own'] for r in free)}"
              f" | trusted {len(trusted)}, right {sum(r['both'] for r in trusted)} | if DuckDuckGo is always blocked, right {sum(r['blocked'] for r in some)}")
    print("not kept:", dict(unknown))
    why(rows, kept)
    Path("rows.json").write_text(json.dumps(rows, ensure_ascii=False))


def why(rows, kept):
    """For what the index alone can't answer and DuckDuckGo can: where the answer was, and what the index has of that."""
    from urllib.parse import urlsplit
    db, causes = own.index.reader(), Counter()
    needs = {q: n for _, q, n in questions(KINDS, 0, FILES)}
    print("\nWHY")
    for row in rows:
        q, needed = row["question"], needs[row["question"]]
        if row["blocked"] or needed in (None, ["none"]):
            continue
        there = []
        for p in plan_of(q):
            found = kept["backup"].get(p["q"])
            for r in found if isinstance(found, list) else ():
                if needed[0].startswith("site:"):
                    ok = right(q, needed, "", [r["url"]])
                else:
                    ok = right(q, needed, f"{r['title']} {r['snippet']} {kept['text'].get(('live', r['url']), '')}")
                if not ok:
                    continue
                host = urlsplit(r["url"]).netloc
                page = db.execute("SELECT state, body IS NOT NULL FROM pages WHERE url=? OR url=?", (r["url"], r["url"].rstrip("/"))).fetchone()
                h = db.execute("SELECT pages, known, fails, robots FROM hosts WHERE host=?", (host,)).fetchone()
                there.append((host, {None: "page unknown"}.get(page, f"page {['known', 'read', 'left out'][page[0]]}" if page else ""),
                              "website unknown" if not h else f"{h[0]} read, {h[1]} known, {h[2] or 0} fails" + (", robots refuse" if h[3] and '["/", false]' in h[3] else "")))
        cause = ("cut from the text" if row["in full"] else "DuckDuckGo had none either" if not there else "read but not found" if any(t[1] == "page read" for t in there)
                 else "known, not read yet" if any(t[1] == "page known" for t in there) else "website read, page unknown" if any("website unknown" != t[2] and not t[2].startswith("0 read") for t in there)
                 else "website refuses or unread" if any(t[2] != "website unknown" for t in there) else "website unknown")
        causes[cause] += 1
        print(f"{row['kind']:9}{q[:60]:62}{cause:28}{there[:4]}")
    print("\ncauses:", causes.most_common())
    print("by kind, right with the index alone:", {k: f"{sum(r['blocked'] for r in rows if r['kind'] == k)} of {n}" for k, n in Counter(r["kind"] for r in rows).items()})


if __name__ == "__main__":
    collect(*map(int, sys.argv[2].split("/"))) if sys.argv[1] == "collect" else replay()
