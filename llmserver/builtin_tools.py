"""Starter tools: calculator, get_datetime, read_url. The one for SQL Server tables is in sql_tool.py."""

import re
from typing import List

from . import sql_tool, state as shared
from .workers import document
from .tools import Tool
from .websearch import html_to_text


# ---------------------------------------------------------- starter tools

_CALC_FUNCS = {
    "sqrt": "sqrt", "exp": "exp", "log": "log", "ln": "log", "log10": "log10", "log2": "log2",
    "sin": "sin", "cos": "cos", "tan": "tan", "asin": "asin", "acos": "acos", "atan": "atan",
    "atan2": "atan2", "sinh": "sinh", "cosh": "cosh", "tanh": "tanh", "degrees": "degrees",
    "radians": "radians", "floor": "floor", "ceil": "ceil", "factorial": "factorial", "gcd": "gcd",
    "lcm": "lcm", "hypot": "hypot",
}
_CALC_CONSTS = {"pi": "pi", "e": "e", "tau": "tau"}


_SEVERAL = {"max", "min", "gcd", "lcm", "hypot", "atan2", "log"}  # functions that take more than one number


def _drop_thousands(text: str) -> str:
    """1,234,567 -> 1234567, but gcd(12,180) keeps its two numbers. In a call that takes several, a comma
    belongs to a number if a zero follows (1,050) or ", " separates the arguments there. Refuses a call that
    makes sense both ways, like max(1,200,3,400): a wrong guess would give a wrong number without an error."""
    group = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
    calls, inside = [], {}  # open brackets: (function name, its commas); comma position -> its bracket
    for i, c in enumerate(text):
        if c == "(":
            name = re.search(r"([a-z]\w*)\s*$", text[:i], re.I)
            calls.append((name[1] if name else "", []))
        elif c == ")" and calls:
            calls.pop()
        elif c == "," and calls:
            inside[i] = calls[-1]
            calls[-1][1].append(i)

    def fix(m):
        name, commas = inside.get(m.start(), ("", []))
        if name not in _SEVERAL or text[m.end()] == "0" or any(text[i + 1:i + 2].isspace() for i in commas):
            return ""
        # One number would be left if every comma belonged to it: only log works with one.
        if name == "log" or not all(group.match(text, i) for i in commas):
            raise ValueError(f"unclear commas in {name}(): put a space after the comma between two numbers "
                             "and write each number without commas, like max(1200, 35)")
        return ","
    return group.sub(fix, text)


def _check_dots(text: str):
    """25.000 is 25 thousand in Vietnamese and 25 in English, so it is refused like an unclear comma."""
    for n in re.findall(r"(?<![\w.])[1-9]\d{0,2}(?:\.\d{3})+(?![\w.])", text):
        whole = n.replace(".", "")
        if n.count(".") > 1:
            raise ValueError(f"write {n} without dots: {whole}")
        if n.endswith("00"):
            raise ValueError(f"unclear number {n}: write {whole} if its dot marks thousands (as in Vietnamese), "
                             f"or {float(n):g} if it marks decimals")


def calculate(expr: str):
    """Evaluates arithmetic safely (no eval): numbers, + - * / // % ** (or ^), parentheses and a
    few math functions. Refuses anything else, and numbers that would get huge."""
    import ast
    import math
    import operator as op
    text = str(expr or "").strip()
    if not text:
        raise ValueError("empty expression")
    if len(text) > 500:
        raise ValueError("expression too long (max 500 characters)")
    text = text.replace("^", "**").replace("\u00d7", "*").replace("\u00f7", "/").replace("\u2212", "-")
    _check_dots(text)
    text = _drop_thousands(text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(a-z])", r"percent(\1)", text)
    tree = ast.parse(text, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 300:
        raise ValueError("expression too complex")
    bins = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
            ast.FloorDiv: op.floordiv, ast.Mod: op.mod, ast.Pow: op.pow}

    def check(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("only numbers are allowed")
        if isinstance(v, int) and v.bit_length() > 3300:  # about 1000 digits
            raise ValueError("the result is too large")
        return v

    def share(n):
        """15%, or a sum of such numbers."""
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub)):
            return share(n.left) and share(n.right)
        return isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "percent"

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return check(n.value)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
            v = ev(n.operand)
            return v if isinstance(n.op, ast.UAdd) else -v
        if isinstance(n, ast.BinOp) and type(n.op) in bins:
            a, b = ev(n.left), ev(n.right)
            # 200 + 15% is 230 on a calculator and 200.15 in a spreadsheet. For 1 + 15% they agree.
            if isinstance(n.op, (ast.Add, ast.Sub)) and share(n.right) and not share(n.left) and a != 1:
                sign = "+" if isinstance(n.op, ast.Add) else "-"
                raise ValueError(f"unclear {sign} {b * 100:.12g}%: write (...) * (1 {sign} {b:.12g}) for {b * 100:.12g}% "
                                 f"{'more' if sign == '+' else 'less'}, or {sign} {b:.12g} for that number itself")
            if isinstance(n.op, ast.Pow):
                if abs(b) > 10000 or (abs(a) > 1 and abs(b) * math.log10(abs(a)) > 1000):
                    raise ValueError("the result is too large")
            return check(bins[type(n.op)](a, b))
        if isinstance(n, ast.Name) and n.id in _CALC_CONSTS:
            return getattr(math, _CALC_CONSTS[n.id])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            name = n.func.id
            args = [ev(a) for a in n.args]
            if name == "percent" and len(args) == 1:
                return args[0] / 100
            if name in ("abs", "min", "max", "round") and args:
                return check({"abs": abs, "min": min, "max": max, "round": round}[name](*args))
            if name in _CALC_FUNCS:
                if name == "factorial" and (len(args) != 1 or args[0] > 400):
                    raise ValueError("factorial needs one whole number up to 400")
                if name == "factorial" and float(args[0]).is_integer():
                    args = [int(args[0])]
                return check(getattr(math, _CALC_FUNCS[name])(*args))
            raise ValueError(f"unknown function {name}")
        raise ValueError("only numbers, + - * / // % ** ^, parentheses and math functions are allowed")

    try:
        v = ev(tree)
    except ZeroDivisionError:
        raise ValueError("division by zero")
    except OverflowError:
        raise ValueError("the result is too large")
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return format(v, ".12g")
    return str(v)


def _tool_calculator(args, ctx):
    expr = str(args.get("expression", "")).strip()
    return f"{expr} = {calculate(expr)}"


def _tool_datetime(args, ctx):
    tz = str(args.get("timezone") or "").strip() or None
    now = ctx.now(tz)
    name = tz or ctx.timezone or (now.tzname() or "server time")
    return clock_result(now, name)


def clock_result(now, name):
    off = now.strftime("%z")
    off = f"UTC{off[:3]}:{off[3:]}" if off else "UTC"
    return (f"{now.strftime('%A')}, {now.day} {now.strftime('%B %Y')}, {now.strftime('%H:%M')} "
            f"({name}, {off}). ISO 8601: {now.isoformat(timespec='seconds')}")


# "setup.py" is a file, unless it's written as a link. (.pl and .cc aren't here: they are mostly sites.)
FILE_ENDINGS = ("md", "py", "rs", "sh", "zip", "mov")


def hosts_in(text: str) -> set:
    """Host names mentioned in a text (links and bare domains like example.com)."""
    out = {m.group(1).strip("[]").lower() for m in re.finditer(r"(?i)\bhttps?://(\[[0-9a-f:.]+\]|[^/\s:?#\[\]\"'<>]+)", text or "")}
    # Whole runs first, then a check of each: one regex for both retries from every dot of a long run.
    for run in re.findall(r"(?i)(?://)?[a-z0-9.-]+/?", text or ""):
        if "." in run and len(run) <= 300:  # a host name has at most 253 characters
            for m in re.finditer(r"(?i)\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62})\b", run):
                host = m.group(1).lower()
                link = run.startswith("//") or host.startswith("www.") or run[m.end():] == "/"
                if link or host.rsplit(".", 1)[1] not in FILE_ENDINGS:
                    out.add(host)
    return out


def _same_site(host: str, mentioned: set) -> bool:
    h = host.lower().rstrip(".")
    h = h[4:] if h.startswith("www.") else h
    for m in mentioned:
        m = m[4:] if m.startswith("www.") else m
        if h == m or h.endswith("." + m):
            return True
    return False


def _tool_read_url(args, ctx):
    import httpx
    url = str(args.get("url", "")).strip().strip("<>\"'")
    if not url:
        raise ValueError("no url given")
    if not re.match(r"(?i)https?://", url):
        url = "https://" + url
    host = httpx.URL(url).host
    if not shared.READ_URL_ANY and not _same_site(host, hosts_in(ctx.typed_text)):
        return ("Not opened: this tool only reads links (or sites) the user typed in the chat, and "
                f"{host} isn't one of them. Ask the user to paste the link if they want it read.")
    r = ctx.fetch(url, timeout=12, max_bytes=3_000_000)
    final = getattr(r, "url_final", url)
    if r.status_code != 200:
        return f"Couldn't read {final}: the site answered HTTP {r.status_code}."
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    path = httpx.URL(final).path.lower()
    title = ""
    if "html" in ctype or (not ctype and r.text.lstrip()[:1] == "<"):
        m = re.search(r"(?i)<title[^>]{0,200}>([^<]{0,1000})", r.text[:200_000])
        title = html_to_text(m.group(1))[:200] if m else ""
        text = html_to_text(r.text[:1_500_000])
    elif ctype == "application/pdf" or path.endswith(".pdf"):
        text = document("page.pdf", r.content)
    elif ctype.startswith("text/") or ctype in ("application/json", "application/xml") or ctype.endswith(("+json", "+xml")):
        text = r.text
    else:
        return f"Couldn't read {final}: it is a {ctype or 'binary'} file, not a page or document."
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    head = f"URL: {final}\n" + (f"Title: {title}\n" if title else "")
    if getattr(r, "truncated", False):
        head += "(Only the first part of this page was downloaded.)\n"
    return head + "\n" + (text or "(The page has no readable text.)")


def builtin_tools() -> List[Tool]:
    return [
        Tool("calculator",
             "Evaluate a math expression exactly. Use it for any arithmetic instead of calculating in your head: "
             "sums, percentages, unit conversions, compound interest. Supports + - * / // % ** ( ), "
             "sqrt, log (natural), log10, sin/cos/tan (radians), pi, e, round, min, max, factorial.",
             {"type": "object", "properties": {"expression": {
                 "type": "string", "description": "The expression, e.g. (1250 * 0.07) / 12 or sqrt(2) * 3"}},
              "required": ["expression"]},
             _tool_calculator, timeout=5),
        Tool("get_datetime",
             "Get the current date and time. Use it when the user asks what time or day it is, here or in "
             "another place, or for anything that depends on the current time.",
             {"type": "object", "properties": {"timezone": {
                 "type": "string", "description": "Optional IANA time zone such as Europe/London or "
                 "Asia/Tokyo. Leave it out for the user's own time."}}},
             _tool_datetime, timeout=5),
        Tool("read_url",
             "Read a web page or online document (HTML, text, PDF) at a link the user gave, and get its text. "
             "Use it when the user pastes a link and asks about it, wants it summarized or checked.",
             {"type": "object", "properties": {"url": {
                 "type": "string", "description": "The full link, starting with http:// or https://"}},
              "required": ["url"]},
             _tool_read_url, timeout=20, max_output=6000, requires="web"),
        sql_tool.tool(),
    ]
