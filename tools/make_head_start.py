"""Makes llmserver/web_head_start.py: the addresses of pages that answer common questions, which a new web index reads first.

    python tools/make_head_start.py ask FOLDER       # asks DuckDuckGo each question of head_start_questions.tsv once, slowly (about an hour)
    python tools/make_head_start.py write FOLDER     # writes the module from the answers

FOLDER keeps the answers, so an interrupted run goes on where it stopped. A file "closed.txt" in it names pages that can't be read, one address
a line: run the crawler with the new list once, and put those there that it got nothing from. Only addresses go into the module."""
import json
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from llmserver import websearch  # noqa: E402
from llmserver.web_first import unwanted  # noqa: E402
from llmserver.web_pages import clean_url  # noqa: E402

REGIONS = {"vi": {"country": "VN", "language": "vi"}, "en": {}}
MOST = 5        # pages for a question
# Wikipedia comes from its files. The others need an account, sell something or are no text.
NOT_THESE = re.compile(r"(^|\.)(wikipedia|youtube|facebook|tiktok|instagram|pinterest|reddit|quora|linkedin|twitter|x|scribd|shopee|lazada|tiki|amazon|ebay|spotify|udemy|coursera)\.(com|org|vn)(\.\w\w)?$")


def questions():
    lines = (ROOT / "tools" / "head_start_questions.tsv").read_text(encoding="utf-8").splitlines()
    return [tuple(line.split("\t")) for line in lines if line and not line.startswith("#")]


def answers(folder):
    file = folder / "answers.jsonl"
    return {a["question"]: a["urls"] for a in map(json.loads, file.read_text(encoding="utf-8").splitlines())} if file.exists() else {}


def ask(folder):
    refused, have = 0, answers(folder)
    for language, question in questions():
        if question in have:
            continue
        try:
            urls, refused = [r["url"] for r in websearch.search_ddg(question, 8, **REGIONS[language])], 0
        except websearch.SearchBlocked as e:
            refused += 1
            if refused == 3:
                sys.exit(f"{e}. Go on another day.")
            time.sleep(60)
            continue
        except Exception as e:
            print(f"{question}: {type(e).__name__}: {e}", flush=True)
            time.sleep(10)
            continue
        with open(folder / "answers.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"question": question, "urls": urls}, ensure_ascii=False) + "\n")
        time.sleep(random.uniform(3, 5))
    print(f"{len(answers(folder))} of {len(questions())} questions have an answer")


def write(folder):
    have, closed, seen, lists = answers(folder), set(), set(), {}
    if (folder / "closed.txt").exists():
        closed = set((folder / "closed.txt").read_text(encoding="utf-8").split())
    for language in REGIONS:
        rows = []
        for asked, question in questions():
            if asked == language:
                urls = dict.fromkeys(u for u in map(clean_url, have.get(question, [])) if u and u not in closed)
                rows.append([u for u in urls if not unwanted(host := urlsplit(u).netloc) and not NOT_THESE.search(host) and not u.lower().endswith(".pdf")][:MOST])
        # The best page of every question comes before the second of any.
        ordered = [row[i] for i in range(MOST) for row in rows if i < len(row)]
        lists[language] = [u for u in ordered if not (u in seen or seen.add(u))]
    text = "".join(f'    "{language}": """\n' + "".join(u + "\n" for u in urls) + '""",\n' for language, urls in lists.items())
    if "\\" in text:
        sys.exit("An address has a backslash in it")
    (ROOT / "llmserver" / "web_head_start.py").write_text(f'''"""Pages that answer common questions. An index of the wider web reads them first. Made by tools/make_head_start.py."""
from itertools import chain, zip_longest

EDITION = "{time.strftime("%Y-%m-%d")}"      # another one is read again by every index


def pages(languages) -> list:
    """Their addresses, the most useful first."""
    lists = [text.split() for language, text in _PAGES.items() if not languages or language in languages]
    return [url for url in chain(*zip_longest(*lists)) if url]


_PAGES = {{
{text}}}
''', encoding="utf-8")
    print({language: len(urls) for language, urls in lists.items()})


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("ask", "write"):
        sys.exit(__doc__)
    {"ask": ask, "write": write}[sys.argv[1]](Path(sys.argv[2]))
