"""The text of the pages that a web search found: HTML, forms, pages of JavaScript and PDFs. And the words of a question."""
import io
import json
import time
import types

import pytest

from llmserver import web_scripts, websearch
from llmserver.web_ranking import question_words
from llmserver.web_text import FULL_PAGE, page_text

TEXT = "Something that people read here. " * 9


@pytest.mark.parametrize("text", ['He said "hello" to all the people who were standing there', "Giá vàng hôm nay tăng mạnh lên mức cao nhất từ trước tới nay",
                                  "The first line of this text here\nThe second line of this text here"])
@pytest.mark.parametrize("escaped", [True, False])
def test_text_in_scripts_with_a_backslash(text, escaped):
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"text": text}}, ensure_ascii=escaped)}</script>'
    assert web_scripts.text_in_scripts(page) == text


def test_a_page_of_javascript():
    text = "The museum opens at nine in the morning. " * 8
    app = "<html><head><title>Museum</title></head><body><div id=root></div>%s</body></html>"
    data = json.dumps({"page": {"body": text, "class": "flex px-4 items-center text-sm font-bold"}})
    assert page_text(app % f'<script id="__NEXT_DATA__" type="application/json">{data}</script>') == text.strip()
    assert len(page_text(app % "<noscript>You need to enable JavaScript to run this app.</noscript><script>start({a: 1})</script>")) < FULL_PAGE


@pytest.mark.parametrize("page,wanted,unwanted", [
    # ASP.NET puts all of a page into a form, with the state of the page at its start.
    (f'<body><form method="post" id="aspnetForm"><input type="hidden" name="__VIEWSTATE" value="{"x" * 900}"><div>Menu</div><h1>Bảng lương</h1><p>{TEXT * 6}</p></form></body>', TEXT.strip(), "Menu"),
    (f'<body><form id="form1"><div>{TEXT * 3}</div></form><p>The foot of the page</p></body>', TEXT.strip(), "VIEWSTATE"),
    (f'<body><form action="/search"><label>Search this website</label><select><option>All countries</select></form><h1>News</h1><p>{TEXT * 6}</p></body>', TEXT.strip(), "Search this website"),
    (f'<body><h1>News</h1><p>{TEXT * 6}</p><form><p>Leave your address and get our letter every week</p></form></body>', TEXT.strip(), "Leave your address"),
    (f'<body><h1>News</h1><p>{TEXT * 6}</p><select><option>Albania<option>Algeria</select></body>', TEXT.strip(), "Algeria"),
])
def test_text_in_a_form(page, wanted, unwanted):
    text = page_text(page)
    assert wanted in text and unwanted not in text


def test_a_page_of_forms_takes_no_time():
    began = time.monotonic()
    page_text("<form>" * 200_000 + "<p>Text</p></form>")
    page_text("<form><h1>" * 100_000 + "</form>" * 100_000)
    assert time.monotonic() - began < 3


def make_pdf(*lines):
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    pdf = canvas.Canvas(out, invariant=1)
    for i, line in enumerate(lines):
        pdf.drawString(40, 800 - 14 * i, line)
    pdf.save()
    return out.getvalue()


def test_a_pdf_is_read(monkeypatch):
    def answers(content, cut=False):
        monkeypatch.setattr(websearch, "safe_get", lambda url, **kw: types.SimpleNamespace(status_code=200, content=content, truncated=cut, headers={"content-type": "application/pdf"}))
        return websearch.fetch_page_text("https://a.org/prices.pdf")
    price = make_pdf("Price list of the walnut farm", *["A bag of walnuts costs 12 dollars in the shop."] * 9)
    assert "12 dollars" in answers(price)
    assert answers(price, cut=True) == "" and answers(b"%PDF-1.4 nothing") == "" and answers(make_pdf()) == ""      # too long, broken, a scan


@pytest.mark.parametrize("asked, query", [("google translate", "google translate"), ("Google Maps Hanoi", "Google Maps Hanoi"), ("google llama.cpp vulkan", "llama.cpp vulkan"),
                                          ("please google the weather in Hue", "the weather in Hue")])
def test_google_as_a_name(asked, query):
    assert websearch.clean_query(asked) == query


@pytest.mark.parametrize("question, words", [
    ("Vịnh Hạ Long thuộc tỉnh nào", "vinh ha long thuoc tinh"), ("Hội An", "hoi an"), ("du lịch Mỹ", "du lich my"),      # words that English has too
    ("can tho", "can tho"), ("What can I do in Hoi An?", "hoi an"), ("What is the population of Can Tho?", "population can tho"),
    ("Tại sao trời xanh?", "troi xanh"), ("How do I reset my phone", "reset phone"), ("Who is the king of Norway?", "king norway"), ("The Who", "the who"),
    ("giá vàng hôm nay", "gia vang"), ("news today", ""), ("site:python.org latest C++ versions", "cpp version"),
])
def test_words_that_do_not_matter_are_left_out(question, words):
    assert " ".join(question_words(question)) == words
