"""Durable conversation turns. The journal attaches accounts.db so both the
message and its run transition commit in one SQLite transaction."""
import json
from pathlib import Path
import time
import uuid

from fastapi import HTTPException

from . import chat_store
from .workers import document
from .extract import FileError, MAX_FILE_CHARS


UNCHECKED = "Draft, not checked"  # app-send.js says the same


def user_message(deps, user, text, ids, cancel=None):
    if ids and user["role"] != "admin" and not user["limits"]["uploads"]:
        raise HTTPException(403, "Uploads disabled for this account")
    files = []
    for meta in deps.attached_files(user, ids):
        try:
            content = document(meta["name"], Path(meta["path"]).read_bytes(), cancel)
        except (OSError, FileError) as exc:
            raise HTTPException(400, "Cannot read attachment") from exc
        files.append(dict(name=meta["name"], id=meta["id"], text=content[:MAX_FILE_CHARS]))
    if len(files) != len(ids):
        raise HTTPException(404, "Attachment unavailable")
    if not text.strip() and not files:
        raise HTTPException(400, "Supply a message or attachment")
    return dict(role="user", text=text, files=files, createdAt=int(time.time() * 1000))


def save(db, owner, cid, chat, prefix, limited=False):
    chat.update(revision=uuid.uuid4().hex, updated=int(time.time() * 1000))
    try:
        chat_store.write(db, owner, cid, chat, attached=True, prefix=prefix, limited=limited)
    except ValueError as exc:
        raise HTTPException(413, str(exc)) from exc
    return chat["revision"]


def begin(db, owner, cid, rid, key, revision, new_message, parent, continuation):
    chat, prefix = chat_store.load(db, owner, cid, attached=True, tail=0 if new_message and not parent else 2)
    if chat is None and new_message and revision is None:
        chat = dict(id=cid, messages=[], title=new_message["text"][:48] or "Attachment", revision=None)
    if not chat or revision != chat.get("revision", "legacy"):
        raise HTTPException(409, "Conversation changed before admission")
    if db.execute("SELECT 1 FROM account.chat_turns WHERE user_id=? AND cid=? AND status='active'",
                  (owner, cid)).fetchone():
        raise HTTPException(409, "This conversation already has an active reply")
    if key and db.execute("SELECT 1 FROM account.chat_turns WHERE user_id=? AND request_id=?",
                          (owner, key)).fetchone():
        raise HTTPException(409, "This turn has already run. Reload the conversation.")
    messages = chat["messages"]
    if parent and (not messages or messages[-1].get("runId") != parent):
        raise HTTPException(409, "This reply is no longer the last turn")
    if new_message:
        messages.append(new_message)
    previous = messages.pop() if messages and messages[-1]["role"] == "assistant" else {}
    if not messages or messages[-1]["role"] != "user":
        raise HTTPException(400, "A user message is required")
    question = messages[-1].setdefault("messageId", uuid.uuid4().hex)
    response = dict(previous) if continuation else {}
    response.update(role="assistant", createdAt=int(time.time() * 1000), messageId=rid,
                    runId=rid, backgroundRun=rid, answer=response.get("answer", ""))
    messages.append(response)
    db.execute("""INSERT INTO account.chat_turns(user_id,cid,run_id,request_id,question_id,created,status)
                  VALUES(?,?,?,?,?,?,'active')""", (owner, cid, rid, key, str(question), time.time()))
    return save(db, owner, cid, chat, prefix, limited=True)


def plan_summary(result, event):
    """Store public plan metadata only, without keeping a second event log."""
    if mode := event.get("planning_mode"):
        result.setdefault("runMode", mode)
        result["planningMode"] = mode
    if "plan_specialists" in event:
        result["useSpecialists"] = event["plan_specialists"]
    if event.get("approved"):
        result["approved"] = True
    if labels := event.get("plan"):
        result["plan"] = [s[:120] for s in labels[:8]]
        result["plans"] = [*result.get("plans", [])[-7:], result["plan"]]
        result["steps"] = event.get("steps", [])[:32]
        result["plan_tools"] = event.get("plan_tools", [])[:8]
    if stage := event.get("stage"):
        result["stage"] = stage
    role = event.get("specialist")
    if role in ("planner", "researcher", "analyst", "writer", "reviewer"):
        label = role.capitalize() + (" (local)" if event.get("local") else "")
        roles = result.setdefault("specialists", [])
        if label not in roles:
            roles.append(label)
    if report := event.get("assessment"):
        summary = {key: report[key] for key in ("state", "confidence", "corrected", "attempted", "escalated",
                                                "unsupported", "kind") if key in report}
        for key, limit in (("claims", 48), ("parts", 12), ("conflicts", 8), ("notes", 64), ("steps", 32)):
            if key in report:
                summary[key] = report[key][:limit]
        result["assessment"] = summary
        if summary.get("steps"):
            result["steps"] = summary["steps"]
        result["verification"] = summary.get("notes", [])
        result.pop("stage", None)


def answer(events, status, current):
    text, draft, searches, result = [], [], {}, dict(current)
    result.pop("backgroundRun", None)
    for event in events:
        if event.get("type") == "text.delta":
            text.append(event["text"])
        elif event.get("type") == "text.draft":
            draft.append(event["draft"])
        elif event.get("search") or event.get("stage") in ("drafting", "recovering"):
            draft.clear()  # that draft made way for a tool call or a new one
        if event.get("search"):
            search = event["search"]
            key = search.get("event_id") or (search.get("kind"), search.get("tool"), search.get("query"))
            searches[key] = search
        if event.get("type") not in ("text.delta", "text.draft"):
            plan_summary(result, event)
        for field, name in (("plan_id", "planId"), ("verification", "verification"),
                            ("limit", "limit"), ("finish_reason", "finish")):
            if event.get(field):
                result[name] = event[field]
        if event.get("usage"):
            usage = event["usage"]
            result["stats"] = dict(completion=usage.get("completion_tokens"), total=usage.get("total_tokens"),
                                   tps=event.get("tokens_per_second"))
    if searches:
        result["searches"] = list(searches.values())
    if draft and not "".join(text).strip():  # stopped or cut off before the check: keep what the reader saw
        text = draft
        result.pop("assessment", None)
        result["verification"] = [UNCHECKED]
    # Match splitThink in the browser. Preserve indentation and literal tags
    # inside the answer, and never send private reasoning on the next turn.
    visible, thoughts = "".join(text), []
    while visible.lstrip().startswith("<think>"):
        thought, _, rest = visible.lstrip()[7:].partition("</think>")
        thoughts.append(thought.strip())
        visible = rest.lstrip()
    result["answer"] = result.get("answer", "") + visible
    result["reasoning"] = "\n\n".join(thoughts) or None
    result["status"] = status
    if status in ("failed", "cancelled", "interrupted", "paused"):
        result["finish"] = {"cancelled": "stopped", "paused": "paused"}.get(status, "error")
    return result


def finish(db, rid, status):
    row = db.execute("SELECT user_id,cid FROM account.chat_turns WHERE run_id=? AND status='active'",
                     (rid,)).fetchone()
    if not row:
        return None  # deleted chat or standalone job
    owner, cid = row
    chat, prefix = chat_store.load(db, owner, cid, attached=True, tail=1)
    if prefix[0] and chat["messages"][-1].get("runId") != rid:
        # An older pending approval may be declined after later edits.
        chat, prefix = chat_store.load(db, owner, cid, attached=True)
    current = next((m for m in chat["messages"] if m.get("runId") == rid), None)
    if current is None:
        db.execute("UPDATE account.chat_turns SET status=? WHERE run_id=?", (status, rid))
        return None
    events = (json.loads(r[0]) for r in db.execute("SELECT data FROM events WHERE run=? ORDER BY seq", (rid,)))
    message = answer(events, status, current)
    db.execute("UPDATE account.chat_turns SET status=?,assistant=? WHERE run_id=?",
               (status, json.dumps(message), rid))
    if current.get("backgroundRun") == rid or current.get("status") == "waiting_approval":
        index = chat["messages"].index(current)
        chat["messages"][index] = message
        try:
            return save(db, owner, cid, chat, prefix)
        except HTTPException:
            # Keep the full answer in the turn row even for a nearly full snapshot.
            chat["messages"][index] = dict(role="assistant", runId=rid, status=status, finish="error",
                                        answer="Conversation full. Retrieve this reply from the messages endpoint.")
            return save(db, owner, cid, chat, prefix)
