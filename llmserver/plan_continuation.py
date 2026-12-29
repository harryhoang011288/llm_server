"""Continue one planned answer without replaying tools."""
import json
import re

import httpx

from .admission import estimate_tokens
from .backends import text_only
from .plan_requirements import long_form
from .plan_writing import stalled


def _visible(text):
    # Preserve whitespace at the join, including Markdown indentation. Never
    # send a reasoning block back to the model as an assistant prefix.
    body = text.rsplit("</think>", 1)[-1]
    return None if "<think>" in body else body


def _suffix(prefix, piece):
    """Drop an echoed reply or repeated boundary without stripping short punctuation."""
    if prefix == piece:
        return ""
    if len(prefix) >= 8 and piece.startswith(prefix):
        return piece[len(prefix):]
    if piece and prefix.endswith(piece) and len(piece) >= 8:
        return ""
    for size in range(min(len(prefix), len(piece), 512), 23, -1):
        if prefix.endswith(piece[:size]):
            return piece[size:]
    return piece


def _allowance(backend, messages, stats, limit, prefix):
    # Use the server's default context if the engine does not advertise one.
    ctx = getattr(backend, "ctx", None) or 16384
    usage = stats.get("usage") or {}
    # The preceding prompt plus its output is useful for code and multilingual replies.
    previous = usage.get("prompt_tokens") or 0
    if prefix:  # A thinking-only pass contributes no text to the new prompt.
        previous += usage.get("completion_tokens") or 0
    return min(limit, ctx - max(previous, estimate_tokens(messages, {})) - 64)


def _repeating(recent):
    """Detect three identical cycles of up to four short segments."""
    for size in range(1, len(recent) // 3 + 1):
        if recent[-3 * size:-2 * size] == recent[-2 * size:-size] == recent[-size:]:
            return True
    return False


def _short_prose(question):
    """Avoid guessing progress for structured output, deliberate repetition or long writing."""
    return (0 < len(question) <= 360 and not long_form(question) and not re.search(
        r"```|\b(?:repeat|copy|verbatim|translate|transcribe|poem|lyrics|story|list|table|rows?|csv|json|"
        r"code|script|program|html|xml|examples|template|detailed|step by step|lặp lại|sao chép|nguyên văn|"
        r"dịch|thơ|truyện|danh sách|bảng|mã|ví dụ|chi tiết|từng bước)\b", question, re.I))


def _stalled(prefix):
    """Catch loops crossing segment boundaries, including a growing run of repeated words."""
    # Limit work even when the caller has a very large context. Keep numbers, names and order.
    tail = prefix[-2400:]
    if "```" in tail or "|" in tail:
        return False
    words = re.findall(r"\w+", tail.casefold())[-192:]
    if len(words) < 96 or set(words[-36:]).difference(words[:-36]):
        return False
    phrases = list(zip(words, words[1:], words[2:], words[3:], words[4:]))
    # At least half of the last 92 phrases recur and almost the entire last block is old.
    return len(set(phrases[-92:])) <= 46 and len(set(phrases[-36:]).difference(phrases[:-36])) <= 2


def _numbered_loop(question, prefix):
    """Stop a numbered prose loop only after the explicit word target is already exceeded."""
    if len(question) > 600 or len(prefix) < 800 or re.search(
            r"\b(?:repeat|identical|same|copy|translate|template|at least|minimum|lặp|giống|sao chép|dịch|ít nhất)\b",
            question, re.I):
        return False
    targets = re.findall(r"(?<![\d.,])([1-9][0-9]{2,4})[ -](?:words?|từ)\b", question, re.I)
    if len(targets) != 1 or len(prefix.split(None, int(targets[0]))) <= int(targets[0]):
        return False
    tail = prefix[-6000:]
    if "\x60\x60\x60" in tail or "|" in tail:
        return False
    blocks = [" ".join(b.split()) for b in re.split(r"(?m)^[0-9]{1,5}[.)] +", tail)]
    # Drop only list markers. Every amount and word inside a block must match.
    return (len(blocks) >= 6 and len(blocks[-2]) >= 120 and len(set(blocks[-5:-1])) == 1
            and blocks[-2].startswith(blocks[-1]))


def _restarted_json(question, prefix):
    """Detect two identical top-level replies, never repetitions inside a single array or record."""
    if (len(question) > 640 or len(prefix) > 24000 or not re.search(
            r"\b(?:only (?:valid )?json|json only|chỉ (?:ghi|trả về) (?:mảng )?json)\b", question, re.I)
            or long_form(question) or re.search(
                r"\b(?:lines?|ndjson|jsonl|repeat|stream|sequence|examples?|từng|mỗi|lặp|dòng)\b", question, re.I)):
        return False
    text = prefix.lstrip()
    if not text.startswith(("{", "[")):
        return False
    try:
        _, end = json.JSONDecoder().raw_decode(text)
    except (ValueError, RecursionError):
        return False
    return text[end:].lstrip().startswith(text[:end])


def extend_answer(backend, cancel, prompt, opts, draft, stats, hold, charge, attempts, question, writing=None,
                  reject=None):
    """Keep the original tool transcript and just one growing assistant prefix.

    Each call goes through the same scheduler, quota and plan budget. Validate
    a segment before appending it so an error cannot replace a usable prefix.
    """
    original = "".join(draft)
    prefix = _visible(original)
    if prefix is None or (not prefix.strip() and "</think>" not in original):
        return stats
    if not prefix.strip():
        prefix = ""  # The first pass spent its entire allowance on thinking.
    # A client prefill and the writer's deltas belong to the same turn.
    # Keep the prefill out of the returned deltas and never turn a tool call
    # or a multimodal message into ordinary text.
    history, assistant, prefill = prompt, {"role": "assistant"}, ""
    if prompt and prompt[-1]["role"] == "assistant":
        history, assistant = prompt[:-1], prompt[-1]
        content = assistant.get("content")
        if (assistant.get("tool_calls") or assistant.get("function_call")
                or isinstance(content, list) and any(p.get("type") != "text" for p in content)):
            return stats
        prefill = _visible(text_only([assistant])[0]["content"] or "")
        if prefill is None:
            return stats
    options = {**opts, "template_kwargs": {**(opts.get("template_kwargs") or {}), "enable_thinking": False}}
    short = _short_prose(question)
    recent = []
    for attempt in attempts:
        if cancel.is_set() or getattr(backend, "remaining", None) == 0:
            break
        if ((short and _stalled(prefix)) or _restarted_json(question, prefix)
                or _numbered_loop(question, prefix)):
            break
        combined = prefill + prefix
        messages = [*history, {**assistant, "content": combined}] if combined else prompt
        limit = _allowance(backend, messages, stats, opts.get("max_tokens") or 512, prefix)
        if writing:
            limit = writing.limit(prefix, backend, limit)
        if limit <= 0:
            break
        options["max_tokens"] = limit
        yield {"stage": "continuing", "continuation": attempt}
        if cancel.is_set():
            break
        parts, result = [], {}
        try:
            for part in backend.stream(messages, cancel, **options):
                if cancel.is_set():
                    return stats
                if isinstance(part, str):
                    parts.append(part)
                else:
                    result.update(part)
        except (RuntimeError, ValueError, OSError, httpx.HTTPError):
            # Includes quota refusal, insufficient context and stream interruption.
            charge(result)
            break
        charge(result)
        if cancel.is_set() or result.get("tool_calls") or result.get("finish_reason") not in ("length", "stop"):
            break
        raw = "".join(parts)
        used = (result.get("usage") or {}).get("completion_tokens")
        if not raw and prefix and result["finish_reason"] == "stop" and used == 1:
            # The last text token filled the previous segment. Only EOS was left.
            return result
        body = _visible(raw)
        if body is None:
            break
        suffix = _suffix(combined if prefill and body.startswith(combined) else prefix, body)
        if not suffix.strip() or (writing and stalled(prefix + suffix)):
            break
        if result["finish_reason"] == "length":
            recent = [*recent[-11:], suffix]
            if _repeating(recent):
                break
        draft.append(suffix)
        prefix += suffix
        stats = result
        if reject:
            if reject(prefix):
                break
        else:
            yield {"draft": suffix} if hold else suffix
        if stats["finish_reason"] == "stop":
            break
    return stats
