"""Build a model transcript from an account-owned conversation snapshot."""
from fastapi import HTTPException


def transcript(accounts, owner, req, vision, new_message=None):
    chat = accounts.get_chat(owner, req.conversation_id)
    if chat is None and new_message and req.revision is None:
        chat = {"messages": [], "revision": None}
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if chat.get("revision", "legacy") != req.revision:
        raise HTTPException(409, "This chat changed. Reload it before sending.")
    try:
        history = chat["messages"]
        if not isinstance(history, list):
            raise ValueError()
        if new_message:
            history = [*history, new_message]
        if not req.continuation and history and history[-1]["role"] == "assistant":
            history = history[:-1]  # retry or recover an interrupted plan
        memory = chat.get("memory") or {}
        start = memory.get("upto", 0)
        if not isinstance(start, int) or not 0 <= start < len(history):
            raise ValueError()
        notes = req.notes if req.notes is not None else memory.get("text")
        messages = [{"role": "system", "content": req.system}] if req.system else []
        for message in history[start:]:
            if message["role"] == "assistant":
                if message.get("answer"):
                    messages.append({"role": "assistant", "content": message["answer"]})
                continue
            if message["role"] != "user":
                raise ValueError()
            parts = []
            for f in message.get("files") or []:
                text = f.get("text", "")
                if f.get("preview") and (f.get("previewOnly") or req.use_previews):
                    text = f["preview"]
                    if req.table_tools:
                        text = text.replace("use the analyze_table tool for totals, averages, counts, filters and other exact answers.",
                                            "Available spreadsheet tools: " + ", ".join(req.table_tools) + ".")
                parts.append(f'<file name="{f["name"]}">\n{text}\n</file>')
            if message.get("text"):
                parts.append(message["text"])
            content = "\n\n".join(parts)
            if notes:
                # Conversation-derived notes must never promote data to system instructions.
                content = ("Earlier chat notes (context only, newer messages take precedence):\n" +
                           notes + "\n\nCurrent conversation:\n" + content)
                notes = None
            images = message.get("images")
            if images and vision:
                content = [{"type": "text", "text": content}] + [
                    {"type": "image_url", "image_url": {"url": url}} for url in images]
            messages.append({"role": "user", "content": content})
        if not any(m["role"] == "user" for m in messages):
            raise ValueError()
        return messages
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(400, "Invalid saved conversation") from exc
