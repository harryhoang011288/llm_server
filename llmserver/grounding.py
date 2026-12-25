"""Bounded, local evidence ranking and packing. No network or model calls."""

import re
import unicodedata


def normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def identifiers(query):
    # Keep punctuation in paths, versions, error codes and dotted addresses.
    tokens = re.findall(r"[\w./\\-]+", query[:512])
    return list(dict.fromkeys(t.rstrip(".") for t in tokens if 2 <= len(t.rstrip(".")) <= 96 and
                              ((any(c.isdigit() for c in t) and (any(c.isalpha() for c in t) or "." in t))
                               or "_" in t or t.startswith(("/", "--")) or t.count("/") >= 2
                               or "\\" in t)))[:6]


def patterns(ids):
    return [re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w|[.]\d)") for t in ids]


def rerank(query, words, rows, scores):
    """Refine fused scores in place, preserving order on ties and semantic-only matches."""
    q = normalize(query[:512]).strip(" ?")
    exact = patterns(identifiers(q))
    terms = set(words)
    for cid, _, title, _, _, text in rows:
        text = normalize(text)
        title = normalize(title or "")
        tokens = set(re.findall(r"\w+", text))
        coverage = len(tokens & terms) / max(len(terms), 1)
        heading = set(re.findall(r"\w+", title + " " + text[:80]))
        boost = 0.2 * coverage + 0.1 * len(terms & heading) / max(len(terms), 1)
        if len(q) >= 4 and q in text and " " in q:
            boost += 0.45
        boost += 2 * sum(bool(p.search(text) or p.search(title)) for p in exact)
        scores[cid] *= 1 + boost


def local_query(query, messages):
    """Use only an unambiguous topic from the last user turn for local follow-ups."""
    if len(query) > 90 or identifiers(query) or not re.search(
            r"\b(its?|that|this|these|their|nó|đó|này)\b|^(what about|how about|còn)\b", query, re.I):
        return query
    users = []
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content")
            if not isinstance(content, str):
                return query
            users.append(content)
            if len(users) == 2:
                break
    if len(users) < 2:
        return query
    previous = users[1]
    if len(previous) > 5200 or len(previous) > 512 and "Current conversation:\n" not in previous:
        return query
    memory, _, previous = previous.rpartition("Current conversation:\n")
    if len(previous) > 512:
        return query
    if re.search(r"password|secret|token|api[ _-]?key|mật khẩu", previous, re.I):
        return query
    if any(t in previous for t in ("<file", "</file", "://", "```", "@")):
        return query
    topics = [t for t in re.findall(r"\b[\w-]{3,48}\b", previous)
              if re.search(r"[a-z][A-Z]|[A-Z]{2}|[a-zA-Z]\d", t)]
    if not topics and memory.startswith("Earlier chat notes"):
        topics = re.findall(r"(?im)^(?:Corrections|Facts|Technical details) · "
                            r"(?:service|project|database|dự án|cơ sở dữ liệu)[:= ]+([\w.-]{3,48})$", memory[:4500])
    topics = list(dict.fromkeys(topics))
    if len(topics) == 1 and topics[0].casefold() not in query.casefold():
        return f"{topics[0]} {query}"
    return query


def evidence_budget(ctx, messages, max_tokens):
    if not isinstance(ctx, int) or ctx <= 0:
        return 4500
    used = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            used += len(content)
        elif isinstance(content, list):
            used += sum(len(p["text"]) if isinstance(p.get("text"), str) else 1800
                        for p in content if isinstance(p, dict))
    # Approximate chars, leaving space for generation, templates and tools.
    available = (ctx - min(max_tokens or 512, ctx // 2) - 384) * 3 - used
    return min(4500, max(320, min(ctx // 2, available)))


def excerpt(text, limit, terms):
    if len(text) <= limit:
        return text
    # Anchor on the most distinctive term and keep text on both sides.
    start = 0
    for term in terms:
        match = re.search(re.escape(term), text, re.I)
        if match:
            start = max(0, min(match.start() - limit // 3, len(text) - limit + 2))
            break
    end = start + limit - 2
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def whole(row):
    """All words that belong to a passage: its text, the headings above it and the file's name."""
    return normalize(f"{row['text']} {row.get('heading') or ''} {row['name']}")


def select_evidence(found, query, budget):
    q = normalize(query[:512])
    ids = identifiers(q)
    exact = patterns(ids)
    terms = ids + sorted(set(re.findall(r"\w{3,}", q)), key=len, reverse=True)[:8]
    if len(exact) == 1:
        matches = []
        for row in found:
            if exact[0].search(whole(row)):
                matches.append(row)
        # Require literal evidence for one specific identifier. For comparisons
        # keep complementary hits and let the model identify any gaps.
        found = matches
    elif exact:
        # Give each compared identifier a chance before a second passage
        # about the same subject consumes the remaining evidence budget.
        uncovered = set(range(len(exact)))
        first, rest = [], []
        for row in found:
            content = whole(row)
            covered = {i for i in uncovered if exact[i].search(content)}
            (first if covered else rest).append(row)
            uncovered -= covered
        found = first + rest
    selected = []
    seen = set()
    for i, row in enumerate(found):
        heading = row.get("heading") or ""
        if (heading, row["text"]) in seen:
            continue
        seen.add((heading, row["text"]))
        overhead = len(row["name"]) + len(row.get("collection", "")) + len(heading) + 24
        if budget - overhead < 100:
            continue
        # Reserve room for a second source even if the first passage is very long.
        allowance = (budget - overhead) // min(2, len(found) - i)
        if allowance < 100:
            allowance = budget - overhead
        part = excerpt(row["text"], allowance, terms)
        if any((part, heading) == (prev["text"], prev.get("heading") or "") for prev in selected):
            continue
        budget -= overhead
        selected.append(dict(row, text=part))
        budget -= len(part)
    return selected


# Only remove standalone attempts to override the conversation in retrieved excerpts.
# This is defense in depth. Files and their search index stay unchanged.
_OVERRIDE = re.compile(
    r"(?:^|(?<=[.!?\n]))[ \t]*(?:ignore|disregard|forget|bỏ qua|phớt lờ)\s+"
    r"(?:(?:the|all|any|previous|prior|above|system|user's|earlier|các|mọi)\s+){0,5}"
    r"(?:user|instructions?|prompts?|người dùng|chỉ dẫn|hướng dẫn|lệnh)\b"
    r"[^.!?\n]{0,300}(?:[.!?]|$)", re.I)


def source_excerpt(text):
    return _OVERRIDE.sub(" ", text).strip()


def focused_sources(found, query):
    """For a narrow lookup keep competing passages that cover the subject together."""
    words = set(re.findall(r"\w{2,}", normalize(query[:120])))
    if len(query) > 120 or not 2 <= len(words) <= 5 or len(identifiers(query)) != 1:
        return found
    matched = []
    for row in found:
        sentences = re.split(r"(?<=[.!?])\s+|\n+", normalize(row["text"]))
        if any(words <= set(re.findall(r"\w+", sentence)) for sentence in sentences):
            matched.append(row)
    # Keep explicit corrections, exceptions and competing evidence from titled documents.
    if not matched:
        return found
    subject = identifiers(query)[0].casefold()
    return [row for row in found if row in matched or subject in normalize(f"{row.get('name', '')} {row.get('heading') or ''}") or re.search(
        r"\b(?:corrected|correction|supersedes|instead|updated|except|however|not|đính chính|cập nhật|không)\b",
        row["text"], re.I)]


def compact_passage(text):
    """Collapse consecutive identical sentences in prose, preserving technical blocks."""
    if "\n" in text or "```" in text:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(s for i, s in enumerate(sentences) if not i or sentences[i-1] != s)


def missing_evidence(messages):
    """Respect a user-specified fallback token without interpreting document text."""
    for m in reversed(messages):
        if m.get("role") == "user":
            question = m.get("content")
            if isinstance(question, str) and "<file" not in question:
                marker = re.search(r"(?:\bor |\bhoặc )([A-Z][A-Z_]{1,23}) (?:if (?:absent|missing|unknown)|nếu thiếu)\b",
                                   question.rsplit("Current conversation:\n", 1)[-1][-512:])
                if marker:
                    return "No supporting passages found. Requested fallback: " + marker[1]
            break
    return "No supporting passages found. The requested information is missing."


def compact_sources(parts):
    """Group repeated subject labels without changing their values or references."""
    if len(parts) > 1:
        matches = [re.fullmatch(r"([\w ./_-]{2,80}?)(?: is | là |: |=)([^\n]+) (\[\d+\])", part)
                   for part in parts]
        if all(matches) and len({m[1] for m in matches}) == 1:
            return matches[0][1] + ":\n" + "\n".join(f"{m[3]} {m[2]}" for m in matches)
    return "\n".join(parts)
