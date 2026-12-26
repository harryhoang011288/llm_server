"""Stored Responses input items, ordered by their position in the conversation."""
import uuid

from fastapi import HTTPException


def _text_parts(content, assistant=False):
    texts = [content] if isinstance(content, str) else [part["text"] for part in content]
    if assistant:
        return [{"type": "output_text", "text": text, "annotations": []} for text in texts]
    return [{"type": "input_text", "text": text} for text in texts]


def normalize_items(items):
    """Assign IDs once to validated, newly submitted items. Keep the parent's IDs when chaining."""
    normalized = []
    for item in items:
        kind = item.get("type", "message")
        if kind == "function_call":
            prefix = "fc_"
            fields = {k: item[k] for k in ("call_id", "name", "arguments")}
        elif kind == "function_call_output":
            prefix = "fco_"
            value = item["output"]
            fields = {"call_id": item["call_id"], "output": value if isinstance(value, str) else _text_parts(value)}
        else:
            prefix = "msg_"
            role = item["role"]
            fields = {"role": role, "content": _text_parts(item["content"], role == "assistant")}
        status = "incomplete" if item.get("status") == "incomplete" else "completed"
        normalized.append({"type": kind, "id": prefix + uuid.uuid4().hex, "status": status, **fields})
    return normalized


def page_size(limit):
    if isinstance(limit, str) and len(limit) <= 3 and limit.isascii() and limit.isdecimal():
        limit = int(limit)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise HTTPException(400, "Use a limit from 1 to 100")
    return limit


def list_items(items, after=None, before=None, order="desc", limit=20):
    """Cursors are exclusive and relative to the requested order."""
    if order not in ("asc", "desc"):
        raise HTTPException(400, "Use asc or desc for order")
    if after is not None and before is not None:
        raise HTTPException(400, "Supply either after or before")

    ordered = items if order == "asc" else items[::-1]
    cursor = after if after is not None else before
    start, end = 0, len(ordered)
    if cursor is not None:
        index = next((i for i, item in enumerate(ordered) if item["id"] == cursor), None)
        if index is None:
            raise HTTPException(400, "Unknown input item cursor")
        if before is not None:
            end = index
        else:
            start = index + 1
    # Backward pages end just before the cursor, keeping the same display order.
    data = ordered[max(0, end - limit):end] if before is not None else ordered[start:start + limit]
    return {"object": "list", "data": data, "has_more": end - start > limit,
            "first_id": data[0]["id"] if data else None, "last_id": data[-1]["id"] if data else None}
