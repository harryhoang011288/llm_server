"""Ollama API format helpers."""

import json
import socket
import time
from typing import List, Optional


def ollama_time() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000000Z"


def _items(value, kind, name) -> list:
    """A list from a request (null is an empty one)."""
    value = value or []
    if not isinstance(value, list) or not all(isinstance(x, kind) for x in value):
        raise ValueError(f"{name} must be a list of {'strings' if kind is str else 'objects'}")
    return value


def ollama_messages(messages: List[dict]) -> List[dict]:
    """Ollama sends images as a list of base64 strings next to the text, tool call arguments as
    objects and tool results without call ids (only the tool's name, if anything)."""
    out, pending = [], []  # (id, name) of the last assistant message's tool calls, not yet answered
    for m in _items(messages, dict, "messages"):
        imgs = _items(m.get("images"), str, "images")
        role = m.get("role", "user")
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for i, c in enumerate(_items(m["tool_calls"], dict, "tool_calls")):
                fn = c.get("function") or {}
                if not isinstance(fn, dict):
                    raise ValueError("the function of a tool call must be an object")
                a = fn.get("arguments")
                calls.append({"id": c.get("id") or f"call_{len(out)}_{i}", "type": "function",
                              "function": {"name": str(fn.get("name", "")),
                                           "arguments": a if isinstance(a, str) else json.dumps(a or {})}})
            pending = [(c["id"], c["function"]["name"]) for c in calls]
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
            continue
        if role == "tool":
            name = m.get("tool_name") or m.get("name")
            i = next((k for k, (_, n) in enumerate(pending) if not name or n == name), None)
            cid = pending.pop(i)[0] if i is not None else str(m.get("tool_call_id") or "")
            out.append({"role": "tool", "tool_call_id": cid, "content": str(m.get("content") or "")})
            continue
        if imgs:
            parts = [{"type": "text", "text": m.get("content") or ""}]
            for b64 in imgs:
                url = b64 if b64.startswith("data:") else f"data:image/jpeg;base64,{b64}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            out.append({"role": m.get("role", "user"), "content": parts})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def ollama_format(fmt) -> Optional[dict]:
    """Ollama's `format` ("json" or a JSON schema) as an OpenAI response_format. As in Ollama, "" and null are no format."""
    if fmt in (None, ""):
        return None
    if fmt == "json":
        return {"type": "json_object"}
    if not isinstance(fmt, dict):
        raise ValueError('format must be "json" or a JSON schema object')
    return {"type": "json_schema", "json_schema": {"name": "answer", "schema": fmt}}


def ollama_tool_calls(calls: List[dict]) -> List[dict]:
    """OpenAI-style tool calls -> Ollama's (arguments as an object)."""
    out = []
    for c in calls:
        fn = c.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        out.append({"function": {"name": fn.get("name", ""), "arguments": args if isinstance(args, dict) else {}}})
    return out


class ThinkSplitter:
    """Separates streamed '<think>...</think>' reasoning from the answer text."""

    def __init__(self):
        self.in_think, self.buf = False, ""

    def feed(self, piece: str):
        """Returns (thinking_text, answer_text) for this piece."""
        self.buf += piece
        think, answer = "", ""
        while self.buf:
            tag = "</think>" if self.in_think else "<think>"
            i = self.buf.find(tag)
            if i == -1:
                keep = len(tag) - 1  # a tag may be split across pieces
                safe = self.buf[:-keep] if len(self.buf) > keep else ""
                if not safe and "<" not in self.buf:
                    safe = self.buf
                if self.in_think:
                    think += safe
                else:
                    answer += safe
                self.buf = self.buf[len(safe):]
                break
            if self.in_think:
                think += self.buf[:i]
            else:
                answer += self.buf[:i]
            self.buf = self.buf[i + len(tag):]
            self.in_think = not self.in_think
        return think, answer

    def flush(self):
        rest, self.buf = self.buf, ""
        return (rest, "") if self.in_think else ("", rest)


def lan_ip() -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no traffic is sent
            ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
