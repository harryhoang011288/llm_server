"""Ollama API format helpers."""

import json
import socket
import time
from typing import List, Optional

from .tool_contract import arguments


def ollama_time() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000000Z"


def _items(value, kind, name) -> list:
    """A list from a request (null is an empty one)."""
    value = [] if value is None else value
    if not isinstance(value, list) or not all(isinstance(x, kind) for x in value):
        raise ValueError(f"{name} must be a list of {'strings' if kind is str else 'objects'}")
    return value


def ollama_messages(messages: List[dict]) -> List[dict]:
    """Ollama sends images as a list of base64 strings next to the text, tool call arguments as
    objects and tool results without call ids (only the tool's name, if anything)."""
    if not isinstance(messages, list):
        raise ValueError("messages must be an array")
    out, pending = [], []  # (id, name) of the last assistant message's tool calls, not yet answered
    for m in _items(messages, dict, "messages"):
        role = m.get("role", "user")
        content = m.get("content")
        imgs = _items(m.get("images"), str, "images")
        tools = _items(m.get("tool_calls"), dict, "tool_calls")
        if content is not None and not isinstance(content, str):
            raise ValueError("Message content must be text")
        if any(not s for s in imgs):
            raise ValueError("images must be an array of base64 strings")
        if tools and role != "assistant":
            raise ValueError("tool_calls must be an array on an assistant message")
        if tools:
            calls = []
            for i, c in enumerate(tools):
                fn = c.get("function")
                if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"].strip():
                    raise ValueError("Each tool call needs a function with a name")
                if c.get("id") is not None and not isinstance(c["id"], str):
                    raise ValueError("Tool call id must be a string")
                a = fn.get("arguments")
                if isinstance(a, str):  # also accept OpenAI-style JSON strings
                    arguments(a, {})
                elif a is not None and not isinstance(a, dict):
                    raise ValueError("Tool call arguments must be a JSON object")
                calls.append({"id": c.get("id") or f"call_{len(out)}_{i}", "type": "function",
                              "function": {"name": fn["name"],
                                           "arguments": a if isinstance(a, str) else json.dumps(a or {}, allow_nan=False)}})
            pending = [(c["id"], c["function"]["name"]) for c in calls]
            out.append({"role": "assistant", "content": content or "", "tool_calls": calls})
            continue
        if role == "tool":
            if any(m.get(k) is not None and not isinstance(m[k], str) for k in ("tool_name", "name", "tool_call_id")):
                raise ValueError("Tool result name and id must be strings")
            name = m.get("tool_name") or m.get("name")
            i = next((k for k, (_, n) in enumerate(pending) if not name or n == name), None)
            cid = pending.pop(i)[0] if i is not None else m.get("tool_call_id") or ""
            out.append({"role": "tool", "tool_call_id": cid, "content": content or ""})
            continue
        if imgs:
            parts = [{"type": "text", "text": content or ""}]
            for b64 in imgs:
                url = b64 if b64.startswith("data:") else f"data:image/jpeg;base64,{b64}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            out.append({"role": role, "content": parts})
        else:
            out.append({"role": role, "content": content or ""})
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
