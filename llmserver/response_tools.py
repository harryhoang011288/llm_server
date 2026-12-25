"""Translate stateless Responses function calls to the existing client tool protocol."""
import re
import uuid

from fastapi import HTTPException

from .tool_contract import arguments


def _name(item):
    name = item.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise HTTPException(400, "Function names need 1–64 letters, digits, underscores or hyphens")
    return name


def tool_options(tools, tool_choice, parallel_tool_calls):
    """Only client functions. The shared tool loop checks choices and validates model arguments."""
    specs = []
    for tool in tools or []:
        if tool.get("type") != "function":
            raise HTTPException(400, "Only client function tools are supported")
        fn = {"name": _name(tool)}
        for key, kind in (("parameters", dict), ("description", str), ("strict", bool)):
            if tool.get(key) is not None:
                if not isinstance(tool[key], kind):
                    raise HTTPException(400, f"Invalid function {key}")
                fn[key] = tool[key]
        if any(v is not None for k, v in tool.items() if k not in fn and k != "type"):
            raise HTTPException(400, "Unsupported function tool option")
        specs.append({"type": "function", "function": fn})
    if isinstance(tool_choice, dict):
        if tool_choice.get("type") != "function" or tool_choice.keys() != {"type", "name"}:
            raise HTTPException(400, "A named tool_choice needs type function and a name")
        tool_choice = {"type": "function", "function": {"name": _name(tool_choice)}}
    return {"tools": specs, "tool_choice": tool_choice, "parallel_tool_calls": parallel_tool_calls}


def _output_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(
            isinstance(p, dict) and p.get("type") == "input_text" and isinstance(p.get("text"), str) for p in value):
        return "\n".join(p["text"] for p in value)
    raise HTTPException(400, "Function output must be a string or an array of input_text parts")


def input_messages(items, message):
    """Group parallel calls into one assistant turn and match their outputs by call_id."""
    messages, pending, seen = [], {}, set()
    for item in items:
        kind = item.get("type")
        if kind not in ("function_call", "function_call_output"):
            if pending:
                raise HTTPException(400, "Provide all function outputs before the next message")
            messages.append(message(item))
            continue
        cid = item.get("call_id")
        if not isinstance(cid, str) or not cid.strip() or item.get("status") not in (None, "completed"):
            raise HTTPException(400, "Supply a completed function call or output with a nonempty call_id")
        if kind == "function_call_output":
            if cid not in pending or item.get("name") not in (None, pending[cid]):
                raise HTTPException(400, "Function output needs a matching unanswered call_id")
            messages.append({"role": "tool", "tool_call_id": cid, "content": _output_text(item.get("output"))})
            del pending[cid]
            continue
        if cid in seen:
            raise HTTPException(400, "Duplicate function call_id")
        if pending and messages[-1]["role"] == "tool":
            raise HTTPException(400, "Complete the previous function outputs before starting another call")
        name, raw = _name(item), item.get("arguments")
        if not isinstance(raw, str) or not raw:
            raise HTTPException(400, "Function arguments must be a JSON object encoded as a string")
        try:
            arguments(raw, None)
        except ValueError as exc:
            raise HTTPException(400, f"Invalid function arguments: {exc}") from exc
        if not messages or messages[-1]["role"] != "assistant":
            messages.append({"role": "assistant", "content": ""})
        calls = messages[-1].setdefault("tool_calls", [])
        calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": raw}})
        pending[cid] = name
        seen.add(cid)
    if pending:
        raise HTTPException(400, "Missing function_call_output for a function call")
    return messages


def function_item(call):
    # Engines may reuse call IDs on subsequent turns of the same input history.
    fn = call["function"]
    return {"type": "function_call", "status": "completed", "name": fn["name"], "arguments": fn.get("arguments") or "{}",
            "id": "fc_" + uuid.uuid4().hex, "call_id": "call_" + uuid.uuid4().hex}
