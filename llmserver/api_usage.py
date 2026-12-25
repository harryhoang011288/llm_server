"""Whose request it is, what it may still use today, and what it used."""
import asyncio
import time
from collections import Counter
from typing import List, Optional
from weakref import WeakValueDictionary

from fastapi import HTTPException

from .accounts import EXTRAS_FREE, EXTRAS_PER_MESSAGE
from .api_errors import AdmissionError
from .api_requests import has_images
from .quota import Reservations
from .stats import AccountingUnavailable


class Usage:
    """Limits and accounting for the requests of one server."""

    def __init__(self, usage_db, accounts, backend):
        self.usage_db, self.accounts, self.backend = usage_db, accounts, backend
        # One event loop serves both APIs. Serialize only admission and settlement
        # for the same account, never a model run or the wait for a slot.
        self.locks = WeakValueDictionary()
        self.pending = Counter()
        self.credits = Reservations(usage_db)

    def client_of(self, request) -> str:
        return getattr(request.state, "client", "unknown")

    def user_of(self, request) -> dict:
        return getattr(request.state, "user", None) or self.accounts.admin()

    async def rec(self, request, model, endpoint, *a, **k):
        # Serialize settlement with admissions and round extensions. Shield the
        # commit so a late disconnect cannot free credit before SQLite sees it.
        state = request.scope["state"]
        budget = state.get("token_budget")
        lock = state.get("quota_lock")

        async def write():
            await asyncio.to_thread(self.usage_db.record, self.client_of(request), model, endpoint, *a,
                                    user_id=self.user_of(request)["id"], key_id=state.get("key_id"),
                                    day=budget.day if budget else None,
                                    operation=budget.operation if budget else state.get("api_request_id"), **k)

        if lock is None:
            return await write()

        async def settle():
            async with lock:
                try:
                    await write()
                finally:
                    self.release(state)

        state["settling"] = asyncio.create_task(settle())
        await asyncio.shield(state["settling"])

    async def reserve(self, request, *args, **kwargs):
        if self.usage_db.degraded:
            raise AccountingUnavailable("Usage storage unavailable")
        user = self.user_of(request)
        lock = self.locks.setdefault(user["id"], asyncio.Lock())
        await self.credits.reserve(request, lock, user, *args, **kwargs)

    def release(self, state):
        if state.get("settling") and state["settling"] is not asyncio.current_task() and not state["settling"].done():
            return
        self.credits.release(state)
        key = state.pop("quota_reservation", None)
        if key is not None:
            self.pending[key] -= 1
            if not self.pending[key]:
                del self.pending[key]

    def quota_lifetime(self, app):
        # Pure ASGI: call_next returns before streaming and queue waits finish.
        async def wrapped(scope, receive, send):
            try:
                await app(scope, receive, send)
            finally:
                state = scope.get("state", {})
                if not state.get("background_run"):
                    self.release(state)  # validation, overload, disconnect
        return wrapped

    async def enforce(self, request, kind: Optional[str] = None):
        """Daily limits for members (the admin has none). kind "message" counts against the message
        limit; "extra" (tool results, summaries) is capped per message sent today. Returns (user, limits)."""
        if self.usage_db.degraded and kind:
            raise AccountingUnavailable("Usage storage unavailable")
        u = self.user_of(request)
        if u["role"] == "admin":
            return u, {}
        lim = u["limits"]
        if kind and lim.get("messages_per_day"):
            lock = self.locks.setdefault(u["id"], asyncio.Lock())
            async with lock:
                key = (u["id"], time.strftime("%Y-%m-%d"), kind)
                used = await asyncio.to_thread(self.usage_db.today, u["id"])
                used[kind + "s"] += self.pending[key]
                self.check_limits(lim, used, kind)
                self.pending[key] += 1
                request.state.quota_reservation = key
                request.state.quota_lock = lock
        elif lim.get("tokens_per_day"):
            self.check_limits(lim, await asyncio.to_thread(self.usage_db.today, u["id"]), kind)
        return u, lim

    def check_limits(self, lim, used, kind):
        per_day = lim.get("messages_per_day")
        if kind == "message" and per_day and used["messages"] >= per_day:
            raise AdmissionError(429, f"You've reached today's limit of {per_day} messages. It resets at midnight.",
                                 "insufficient_quota")
        if kind == "extra" and per_day and used["extras"] >= used["messages"] * EXTRAS_PER_MESSAGE + EXTRAS_FREE:
            raise AdmissionError(429, "Too many tool results or summaries for the messages "
                                 "sent today. Send a new message first; the limit resets at midnight.",
                                 "insufficient_quota")
        if lim.get("tokens_per_day") and used["tokens"] >= lim["tokens_per_day"]:
            raise AdmissionError(429, f"You've reached today's limit of {lim['tokens_per_day']:,} tokens. "
                                 "It resets at midnight.", "insufficient_quota")

    async def check_member(self, request, kind: str, messages) -> tuple:
        """Daily limits (kind as for enforce), and whether this member may send images. Returns (user, limits)."""
        user, lim = await self.enforce(request, kind)
        if lim and not lim["uploads"] and has_images(messages):
            raise HTTPException(status_code=403, detail="Your account can't send images")
        return user, lim

    def usage_recorder(self, request, endpoint: str, msgs: List[dict], model=None):
        """record(stats, reply_chars, ok) logs one reply; token counts are estimated
        (4 characters per token) when the engine didn't report them."""
        t0 = time.time()

        async def record(st: dict, text_len: int, ok: bool = True):
            u = st.get("usage") or {}
            prompt = u.get("prompt_tokens") or sum(len(str(m.get("content"))) for m in msgs) // 4
            completion = u.get("completion_tokens") or text_len // 4
            budget = getattr(request.state, "token_budget", None)
            if budget and (budget.prompt or budget.completion):
                prompt, completion = budget.prompt, budget.completion
            # A routed workflow can be cancelled before its first model
            # permit. Clear any durable hold without charging a message.
            if budget and not budget.started and not ok and not text_len:
                await self.rec(request, model or self.backend.name, "not started", ok=False)
                return
            args = (model or self.backend.name, endpoint, prompt, completion,
                    int((time.time() - t0) * 1000), st.get("tokens_per_second"), ok)
            await self.rec(request, *args)
        return record
