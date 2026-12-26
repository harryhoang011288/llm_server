"""How many tokens a text has, without asking the engine. static/app-messages.js counts the same way."""

_RUNS = bytes(48 if 48 <= i < 58 else 32 for i in range(256))
_WIDE = bytes(range(0xE3, 0xEE))  # the first byte of a Chinese, Japanese or Korean character


def count_tokens(text):
    """Close for Qwen, Gemma and Mistral, high for others. They write each digit as its own token, so a page of
    numbers has four times as many tokens as a page of prose."""
    data = text.encode("utf-8", "replace")
    digits = len(data) - len(data.translate(None, b"0123456789"))
    numbers = (b" " + data.translate(_RUNS)).count(b" 0")  # something separates them
    wide = len(data) - len(data.translate(None, _WIDE))
    return int(digits + numbers + 0.6 * wide + (len(text) - digits - numbers - wide) / 4) + 1


def start_of(text, tokens):
    """The start of a text with about this many tokens."""
    size = count_tokens(text)
    return text if size <= tokens else text[:len(text) * max(0, tokens) // size]


def cut_to(text, tokens):
    """The start and the end of a text, together with about this many tokens."""
    size = count_tokens(text)
    if size <= tokens:
        return text
    chars = max(80, int(len(text) * tokens / size) - 60)
    return text[:chars * 4 // 5] + "\n[… cut to fit, a part was left out here …]\n" + text[-(chars // 5):]
