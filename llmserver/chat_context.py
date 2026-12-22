"""Reconstruct bounded prompts from saved chats without changing their revision."""
import re
import unicodedata

from .admission import estimate_tokens
from .quality import compact_model

KINDS = {"correction": ("Corrections", 6), "decision": ("Decisions", 5), "goal": ("Goals and constraints", 5),
         "fact": ("Facts", 4), "technical": ("Technical details", 3), "question": ("Open questions", 2)}


def words(text):
    return re.findall(r"[\w-]+", unicodedata.normalize("NFC", text).casefold())


def select_notes(memory, query, model, limit):
    """Prefer relevant user records over the model's overview. Support legacy notes."""
    records = memory.get("records")
    if memory.get("version") != 2 or not isinstance(records, list):
        return (memory.get("text") or "")[:limit]
    terms = {w for w in words(query[-1200:]) if len(w) >= 3}
    ranked = []
    for row in records[:32]:
        if not isinstance(row, dict) or row.get("kind") not in KINDS:
            continue
        text = row.get("text")
        if isinstance(text, str) and 0 < len(text) <= 300:
            label, priority = KINDS[row["kind"]]
            score = priority + (8 if terms.intersection(words(text)) else 0)
            ranked.append((score, row, label + " · " + text))
    if (len(query) <= 160 and compact_model(model)
            and re.search(r"\b(?:only (?:the )?|just the )(?:value|number|code|path)\b|"
                          r"chỉ (?:ghi|trả lời|trả về) (?:giá trị|mã|số|đường dẫn)", query, re.I)
            and not any(r["kind"] in ("goal", "decision") for _, r, _ in ranked)):
        normalized = " " + " ".join(words(query)) + " "
        fields = [r["text"] for _, r, _ in ranked if isinstance(r.get("key"), str)
                  and 3 <= len(r["key"]) <= 56 and " " + " ".join(words(r["key"])) + " " in normalized]
        if len(fields) == 1 and len(fields[0]) <= limit:
            return fields[0]
    lines = []
    # Stable KV prefix across follow-ups when no record needs to be dropped.
    # Keep query ranking whenever notes compete for space.
    fits = sum(len(line) + 1 for _, _, line in ranked) <= limit
    for _, _, line in sorted(ranked, key=lambda item: -KINDS[item[1]["kind"]][1] if fits else -item[0]):
        if len(line) + 1 <= limit:
            lines.append(line)
            limit -= len(line) + 1
    if memory.get("overview") and limit > 32:
        lines.append(("Earlier discussion: " + memory["overview"])[:limit])
    return "\n".join(lines)


def _text(message):
    content = message["content"]
    return content if isinstance(content, str) else content[0]["text"]


def _excerpts(earlier, limit):
    """Extract user statements and answer endings. Never copy private reasoning or image data."""
    lines = []
    for message in reversed(earlier):
        if limit < 32:
            break
        text = _text(message).strip()
        if not text:
            continue
        width = min(300, limit - 14)
        excerpt = text if len(text) <= width else text[:width // 2] + " … " + text[-(width // 2):]
        line = message["role"] + ": " + excerpt
        lines.append(line)
        limit -= len(line) + 1
    return "\n".join(reversed(lines))


class OversizedTurn(ValueError):
    pass


def budget_history(messages, notes, ctx, output):
    """Keep the system prompt and latest complete turn intact. Compact older turns only."""
    system = int(messages[0]["role"] == "system")
    start = system
    budget = ctx - max(0, output) if ctx else None
    if budget is not None:
        # Allow for the chat template and the user-level context delimiter.
        left = budget - 64 - estimate_tokens(messages[:system], {})
        end = len(messages)
        for i in range(len(messages) - 1, system - 1, -1):
            if messages[i]["role"] != "user":
                continue
            cost = estimate_tokens(messages[i:end], {})
            if end == len(messages) and cost > left:
                # A requested output is a ceiling. Shorten it before refusing
                # the latest input on a small engine context.
                output -= cost - left
                if output < 1:
                    raise OversizedTurn("The latest turn exceeds context. Reduce attachments or shorten the prompt.")
                left = cost
            if cost > left or (end < len(messages) and left - cost < min(256, ctx // 8)):
                break
            left -= cost
            start = end = i
        # A character can occupy four UTF-8 bytes, so use one character per spare token.
        if start > system:
            notes = "\n".join(filter(None, [notes[:max(0, left // 2)],
                              _excerpts(messages[system:start], min(2400, left))]))
        notes = notes[:max(0, left)]
    if notes:
        item = messages[start]
        content = "Earlier chat notes (context only, newer messages take precedence):\n" + notes
        content += "\n\nCurrent conversation:\n" + _text(item)
        if isinstance(item["content"], list):
            item["content"][0]["text"] = content
        else:
            item["content"] = content
    return messages[:system] + messages[start:], output
