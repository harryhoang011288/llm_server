"""Fills a web index from real websites, then compares it with the backup search engine on the same questions.

  python tools/benchmark_search.py visit --folder data --minutes 60 --most 20000 --languages vi,en --sites docs.python.org/3/
  python tools/benchmark_search.py ask --folder data --output found.json
  python tools/benchmark_search.py ask --folder data --llama-server llama-server --model model.gguf --kinds docs,now
  python tools/benchmark_search.py parts --folder data --llama-server llama-server --embed-model bekko.gguf

`visit` runs the crawler as the server does and reports its speed, its traffic and who turned it away. `ask` looks at the
text that a model gets: from the index alone, from the backup alone, and from both as the server uses them. With a model,
the server answers each question in these three ways. The questions are in search_questions.tsv; the news ones are
headlines of the moment. .github/workflows/search-live.yml runs both on GitHub's machines.
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE), str(HERE.parent / "tests")]
from benchmark_database import ask, folded  # noqa: E402
from llmserver import state, web_settings, websearch  # noqa: E402
from llmserver.web_answers import OwnSearch  # noqa: E402
from llmserver.web_crawler import CrawlerProcess  # noqa: E402
from llmserver.web_index import KNOWN, OUT, READ, WIDE, WebIndex  # noqa: E402
from llmserver.web_pages import read_list  # noqa: E402

FEEDS = ["https://feeds.bbci.co.uk/news/world/rss.xml", "https://www.theguardian.com/world/rss",
         "https://dantri.com.vn/rss/home.rss", "https://vietnamnet.vn/rss/thoi-su.rss"]
WAYS = ("own", "backup", "both")
NO_NEWS = set("facts facts-vi docs now latest work tech typing list".split())


# ---------------------------------------------------------------- filling the index
def received():
    """Bytes that this machine got from the network, on Linux."""
    try:
        rows = [line.replace(":", " ").split() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
        return sum(int(r[1]) for r in rows if r[0] != "lo")
    except OSError:
        return 0


def used(pid):
    """(processor seconds, MB of memory at most) of a process, on Linux."""
    try:
        times = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        peak = re.search(r"VmHWM:\s+(\d+)", Path(f"/proc/{pid}/status").read_text())
        return (int(times[11]) + int(times[12])) / os.sysconf("SC_CLK_TCK"), int(peak[1]) // 1024
    except (OSError, TypeError):
        return 0, 0


def visit(a):
    speeds = a.speed.split(",")     # one after the other, each for its part of the time
    for n, speed in enumerate(speeds):
        a.speed, minutes, before = speed, a.minutes, a.most
        a.minutes = minutes / len(speeds)
        print(f"\n=== {speed}")
        a.most = before - visits(a)
        a.minutes = minutes


def fresh(index, since):
    """How many minutes after its own date a page of today was in the index, for each chosen website."""
    for site in index.sites():
        if site["url"] != WIDE:
            ages = sorted((f - p) / 60 for f, p in index.reader().execute(
                "SELECT fetched, published FROM pages WHERE site=? AND state=1 AND published>? AND fetched>published", (site["id"], since)))
            if ages:
                print(f"  new pages of {site['url']}: {len(ages)}, in the index after {ages[len(ages) // 2]:.0f} minutes (median), {ages[len(ages) * 9 // 10]:.0f} (9 of 10)")
    long = index.reader().execute("SELECT COUNT(*), SUM(length(body)<150 OR body IS NULL) FROM pages WHERE state=1").fetchone()
    print(f"  {long[1]} of {long[0]} read pages have next to no text")


def visits(a):
    index, begun = WebIndex(str(Path(a.folder) / "search")), time.time()
    web_settings.apply(index, web_settings.clean({
        "wide": not a.no_wide, "sites": [s for s in a.sites.split(",") if s], "languages": [x for x in a.languages.split(",") if x],
        "speed": a.speed, "max_gb": 20}))
    def visited():
        rows = dict(index.reader().execute("SELECT state, COUNT(*) FROM pages GROUP BY state"))
        return rows.get(READ, 0), rows.get(OUT, 0), rows.get(KNOWN, 0)
    old, had = visited(), index.bytes()      # an index can go on where it was
    crawler, start, before = CrawlerProcess(index), time.monotonic(), received()
    crawler.start()
    seen, work = 0, (0, 0)
    try:
        while (minutes := (time.monotonic() - start) / 60) < a.minutes and seen < a.most - min(60, a.most // 10):     # visits under way aren't counted yet
            time.sleep(2 if seen > a.most - 2000 else 10)
            now = visited()
            seen, work = now[0] + now[1] - old[0] - old[1], used(crawler.pid) if crawler.pid else work
            if int(minutes) != int((time.monotonic() - start) / 60):
                print(f"{minutes:5.1f} min: {now[0]} read, {now[1]} left out, {now[2]} known, "
                      f"{index.bytes() / 1e6:.0f} MB, {(received() - before) / 1e6:.0f} MB received, crawler {work[1]} MB", flush=True)
    finally:
        crawler.close()
    db, minutes, now = index.reader(), (time.monotonic() - start) / 60, visited()
    read, out, size, traffic = now[0] - old[0], now[1] - old[1], index.bytes(), received() - before
    print(f"\n{read} pages read and {out} left out in {minutes:.0f} minutes, {(read + out) / minutes:.0f} a minute, {(read + out) / minutes * 1440:,.0f} a day")
    print(f"Received {traffic / 1e6:.0f} MB, {traffic / max(1, read + out) / 1000:.0f} KB a visit, {traffic / minutes * 1440 / 1e9:.1f} GB a day at this speed")
    print(f"The index has {size / 1e6:.0f} MB ({had / 1e6:.0f} before), {now[0]} texts and {now[2]} addresses more")
    print(f"The crawler used {work[0] / minutes / 60:.0%} of one processor and at most {work[1]} MB of memory")
    hosts = db.execute("""SELECT COUNT(*), SUM(pages>0), SUM(fails>0), SUM(robots LIKE '%["/", false]%' OR robots LIKE '[[["", false]%'), SUM(robots LIKE '%true]') FROM hosts
                          WHERE robots IS NOT NULL""").fetchone()
    print(f"{hosts[0]} websites visited: {hosts[1]} with pages read, {hosts[2]} couldn't be reached or turned the visit away, {hosts[3]} have a "
          f"robots.txt that keeps programs out or can't be read, {hosts[4]} don't want to be in a search for AI")
    for site in index.sites():
        n = dict(db.execute("SELECT state, COUNT(*) FROM pages WHERE site=? GROUP BY state", (site["id"],)))
        print(f"  {'the wider web' if site['url'] == WIDE else site['url']}: {n.get(READ, 0)} read, {n.get(OUT, 0)} left out, {n.get(KNOWN, 0)} known"
              + (f". {site['note']}" if site["note"] else ""))
    ends = Counter(urlsplit(u).hostname.rpartition(".")[2] for u, in db.execute("SELECT url FROM pages WHERE state=1 AND site=(SELECT id FROM sites WHERE start='*')"))
    print("  endings of the wider web: " + ", ".join(f".{e} {n}" for e, n in ends.most_common(12)))
    fresh(index, begun)
    index.set_options(paused=True)
    return read + out


# ---------------------------------------------------------------- the same questions, three ways
def questions(kinds, most, files):
    out = []
    for line in "\n".join((HERE / f).read_text(encoding="utf-8") for f in files.split(",")).splitlines():
        if line and not line.startswith("#"):
            kind, question, needed = line.split("\t")
            out.append((kind, question, needed.split("|") if not needed.startswith("re:") else [needed]))
    for feed in FEEDS if not kinds or "news" in kinds else ():
        try:
            entries = read_list(websearch.safe_get(feed, {"User-Agent": "Mozilla/5.0 (compatible; llm-server-search/1.0)"}, 15, max_bytes=2_000_000).content, feed)[0]
            out += [("news", e.title, None) for e in entries if len(e.title.split()) >= 5][:3]
        except Exception as e:
            print(f"No headlines from {feed}: {type(e).__name__}: {e}")
    out = [q for q in out if not kinds or q[0] in kinds]
    if most:        # as many of each kind
        seen = Counter()
        out = [q for q in out if (seen.update([q[0]]) or seen[q[0]]) <= most]
    return out


def right(question, needed, text, urls=()):
    """Whether this has the answer."""
    text = folded(text)
    if needed is None:      # a headline: most of its words, in one result
        words = {w for w in re.findall(r"\w{3,}", folded(question))}
        return any(len(words & set(re.findall(r"\w{3,}", folded(part)))) >= .7 * len(words) for part in text.split("\0"))
    for need in needed:
        if need.startswith("site:"):
            hosts = [urlsplit(u).hostname or "" for u in urls[:3]]
            if any(h == need[5:] or h.endswith("." + need[5:]) for h in hosts) or not urls and need[5:] in text:
                return True
        elif re.search(need[3:], text) if need.startswith("re:") else folded(need) in text:
            return True
    return False


def compare(a, asked):
    """What the model gets for each question."""
    own, answers, backup, asked_backup = OwnSearch(WebIndex(str(Path(a.folder) / "search"))), {}, websearch.search_backup, []
    own.index.set_options(paused=True)
    own.remember = lambda results: None     # it would learn from the backup what it is asked next

    def once(query, **region):      # the backup is asked once for a question, not twice
        asked_backup.append(query)
        if query not in answers:
            try:
                answers[query] = backup(query, **region)
            except Exception as e:
                answers[query] = e
        if isinstance(answers[query], Exception):
            raise answers[query]
        return [dict(r) for r in answers[query]]
    websearch.search_backup, rows = once, []
    for kind, question, needed in asked:
        row, plan = {"kind": kind, "question": question}, websearch.plan_queries({"query": question}, user_text=question)
        time.sleep(a.pause)
        state.OWN_SEARCH, start = own, time.monotonic()
        quick = own.find(plan[0]["plain"], websearch.MAX_RESULTS, plan[0]["q"] != plan[0]["plain"])
        best = quick.results[:2]
        row["found"] = {"ms": round(1000 * (time.monotonic() - start)), "score": [r["score"] for r in best], "titled": best[0]["titled"] if best else 0,
                        "stored": sum(bool(r["page"]) for r in quick.results), "of": len(quick.results),
                        # The answer is on a page that was found, also if it isn't in the part that the model gets.
                        "in_full": bool(needed) and right(question, needed, "\0".join(f"{r['title']}\n{r['page']}" for r in quick.results), [r["url"] for r in quick.results])}
        for way in WAYS:
            state.OWN_SEARCH, state.SETTINGS["search_backup"] = None if way == "backup" else own, way != "own"
            start, problem = time.monotonic(), ""
            asked_backup.clear()
            try:
                found = websearch.web_search(plan)
            except Exception as e:
                found, problem = [], f"{type(e).__name__}: {e}"[:120]
            text = "\0".join(f"{r['title']}\n{r['url']}\n{r.get('snippet', '')}\n{r.get('text', '')}" for r in found)
            row[way] = {"right": right(question, needed, text, [r["url"] for r in found]), "seconds": round(time.monotonic() - start, 1),
                        "sources": Counter(r.get("source", "?") for r in found), "first": [urlsplit(r["url"]).hostname for r in found[:3]],
                        "opened": sum(len(r.get("text") or "") >= websearch.FULL_PAGE for r in found), **({"problem": problem} if problem else {})}
            if way == "both":       # only pages of the index can also mean that the backup was asked and refused
                row["enough"] = not asked_backup
        if needed == ["none"]:      # the server must not be content with what it has
            for way in WAYS:
                row[way]["right"] = not row["enough"]
        rows.append(row)
        print(f"{kind:9}{question[:64]:66}" + "  ".join(f"{way} {'yes' if row[way]['right'] else 'no ':3} {row[way]['seconds']:4}s" for way in WAYS)
              + ("  index was enough" if row["enough"] else "") + "  " + json.dumps(row["found"]) + f"  {', '.join(row['both']['first'])}"
              + "".join(f"  [{way}: {row[way]['problem']}]" for way in WAYS if "problem" in row[way]), flush=True)
    return rows


def share(entries, text):
    """How many of these a text has, from 0 to 1."""
    return sum(right("", [entry], text) for entry in entries) / len(entries)


def parts(a, asked):
    """What of the same pages the model reads, picked in different ways. search_lists.tsv has questions whose answer is a list."""
    from llmserver import web_parts
    from llmserver.embeddings import EmbedHolder
    state.OWN_SEARCH = OwnSearch(WebIndex(str(Path(a.folder) / "search"))) if a.folder else None
    if state.OWN_SEARCH:
        state.OWN_SEARCH.index.set_options(paused=True)
        state.OWN_SEARCH.remember = lambda results: None
    holder = EmbedHolder(argparse.Namespace(embed_model=a.embed_model, llama_server=a.llama_server, gpu_layers=0, threads=0, log_dir=None))
    while holder.status == "loading":
        time.sleep(.5)
    assert holder.status == "ok", holder.error
    kept, read, room = {}, websearch.read_pages, websearch.PAGES_TEXT

    def noted(results, *more):
        kept.update(results=results, texts=read(results, *more))
        return kept["texts"]
    websearch.read_pages = noted

    def first(questions, pages, n):     # until December 2026
        texts = {i: p["text"] for i, p in list(pages.items())[:3]}
        return {i: text[:n // len(texts)] for i, text in texts.items()}
    ways = {"starts": first, "words": web_parts.choose, "meaning": lambda *x: web_parts.choose(*x, lambda q, t: holder.embed(q + t)),
            "all": lambda q, pages, n: {i: p["text"] for i, p in pages.items()}}
    sums, count = {}, Counter()
    for kind, question, needed in asked:
        time.sleep(a.pause)
        kept.clear()
        try:
            websearch.web_search(plan := websearch.plan_queries({"query": question}, user_text=question))
        except Exception as e:
            print(f"{kind:9}{question[:64]:66}{type(e).__name__}: {e}"[:150], flush=True)
            continue
        if not kept.get("texts") or needed is None or needed == ["none"] or needed[0].startswith("site:"):
            continue
        pages = {i: {"title": kept["results"][i]["title"], "text": text, "weight": kept["results"][i].get("weight")} for i, text in kept["texts"].items()}
        said, count[kind] = [], count[kind] + 1
        for way, pick in ways.items():
            start, text = time.monotonic(), "\0".join(pick([p["plain"] for p in plan], pages, room).values())
            points = share(needed, text) if kind == "list" else float(right(question, needed, text))
            sums.setdefault((kind, way), []).append(points)
            said.append(f"{way} {points:.0%} {time.monotonic() - start:.1f}s")
        print(f"{kind:9}{question[:64]:66}{', '.join(said)}  {len(pages)} pages, {sum(len(p['text']) for p in pages.values())} characters", flush=True)
    print(f"\n{'':9}{'questions':>10}" + "".join(f"{way:>10}" for way in ways))
    for kind in count:
        print(f"{kind:9}{count[kind]:10}" + "".join(f"{statistics.mean(sums[kind, way]):10.0%}" for way in ways))
    holder.close()


def talk(client, question):
    """An answer, the tools that were used, the seconds it took, and what the model searched for."""
    queries, stream = [], client.stream

    def noted(*args, **kwargs):
        inside = stream(*args, **kwargs)
        opened = inside.__enter__

        def enter():
            response = opened()
            lines = response.iter_lines

            def read():
                for line in lines():
                    if line.startswith("data: {") and '"search"' in line and (event := json.loads(line[6:]).get("search") or {}).get("status") == "done" and event.get("query"):
                        queries.append((event["query"], dict(Counter(r.get("source", "?") for r in event.get("results") or ()))))
                    yield line
            response.iter_lines = read
            return response
        inside.__enter__ = enter
        return type("Stream", (), {"__enter__": lambda self: enter(), "__exit__": lambda self, *e: inside.__exit__(*e)})()
    client.stream = noted
    try:
        answer, _, tools, seconds = ask(client, [{"role": "user", "content": question}])
    finally:
        client.stream = stream
    return answer, tools, seconds, queries


def answers(a, asked):
    """What a real model answers, through the whole server."""
    import httpx
    from conftest import free_port, wait_http
    rows = [{"kind": kind, "question": question} for kind, question, _ in asked]
    for way in a.ways.split(","):
        folder, port = Path(tempfile.mkdtemp() if way == "backup" else a.folder), free_port()
        (folder / "config.json").write_text(json.dumps({"port": port, "web_index": {} if way == "backup" else {"wide": True, "paused": True, "backup": way != "own"}}), encoding="utf-8")
        with open(folder / "server.log", "w", encoding="utf-8") as log:
            server = subprocess.Popen([sys.executable, str(HERE.parent / "llm_server.py"), "serve", "--port", str(port), "--config", str(folder / "config.json"),
                                       "--log-dir", str(folder / "logs"), "--kb-dir", str(folder / "knowledge"), "--llama-server", a.llama_server,
                                       "--model", a.model, "--device", "cpu", "--ctx", "16384", "--parallel", "1"],
                                      stdout=log, stderr=log, env={**os.environ, "LLM_MCP_WORKER_PORT": "0", "PYTHONUTF8": "1"})
            try:
                wait_http(f"http://127.0.0.1:{port}/health", 300)
                client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=900)
                for row, (kind, question, needed) in zip(rows, asked):
                    answer, tools, seconds, queries = talk(client, question)
                    row[way] = {"right": right(question, needed, answer), "seconds": seconds, "searched": "web" in tools or "web_search" in tools, "answer": answer}
                    print(f"{way:7}{kind:9}{question[:60]:62}{'right' if row[way]['right'] else 'WRONG'} {seconds:4} s, tools {tools} {queries}: "
                          + " ".join(answer.split())[:450], flush=True)
            finally:
                server.terminate()
                server.wait(30)
    return rows


def summary(rows, ways):
    kinds = [*dict.fromkeys(r["kind"] for r in rows), "all"]
    print(f"\n{'':10}{'questions':>10}" + "".join(f"{way:>10}" for way in ways) + ("   index was enough, and right then" if "enough" in rows[0] else ""))
    for kind in kinds:
        some = [r for r in rows if kind in ("all", r["kind"])]
        done = [r for r in some if r.get("enough")]
        print(f"{kind:10}{len(some):>10}" + "".join(f"{sum(r[way]['right'] for r in some):>10}" for way in ways)
              + (f"   {len(done)}, {sum(r['both']['right'] for r in done)}" if "enough" in rows[0] else ""))
    print("median s  " + " " * 10 + "".join(f"{statistics.median(r[way]['seconds'] for r in rows):>10}" for way in ways))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    v = sub.add_parser("visit")
    v.add_argument("--folder", required=True)
    v.add_argument("--minutes", type=float, default=60)
    v.add_argument("--most", type=int, default=20_000, help="pages")
    v.add_argument("--sites", default="", help="to read in depth, with commas")
    v.add_argument("--no-wide", action="store_true")
    v.add_argument("--languages", default="")
    v.add_argument("--speed", default="fast", help="normal,fast: half of the time each")
    q = sub.add_parser("ask")
    q.add_argument("--folder", required=True)
    q.add_argument("--questions", default="search_questions.tsv", help="files here, with commas")
    q.add_argument("--kinds", default="", help="only these, with commas")
    q.add_argument("--most", type=int, default=0, help="questions of each kind")
    q.add_argument("--part", default="1/1", help="2/4: the second of four parts")
    q.add_argument("--pause", type=float, default=4, help="seconds between questions to the backup")
    q.add_argument("--llama-server")
    q.add_argument("--model")
    q.add_argument("--ways", default=",".join(WAYS), help="for a model")
    q.add_argument("--output", type=Path)
    t = sub.add_parser("parts")
    t.add_argument("--folder", help="with an index; without one only the backup is asked")
    t.add_argument("--questions", default="search_questions.tsv,search_questions_2.tsv,search_lists.tsv")
    t.add_argument("--kinds", default="")
    t.add_argument("--most", type=int, default=0)
    t.add_argument("--part", default="1/1")
    t.add_argument("--pause", type=float, default=9)
    t.add_argument("--llama-server", required=True)
    t.add_argument("--embed-model", required=True)
    a = p.parse_args()
    if a.what == "visit":
        return visit(a)
    kinds = {k for k in a.kinds.split(",") if k} or (NO_NEWS if a.what == "parts" else set())
    asked = questions(kinds, a.most, a.questions)
    part, of = map(int, a.part.split("/"))
    asked = asked[part - 1::of]
    if a.what == "parts":
        return parts(a, asked)
    rows = answers(a, asked) if a.model else compare(a, asked)
    summary(rows, a.ways.split(",") if a.model else WAYS)
    if a.output:
        a.output.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
