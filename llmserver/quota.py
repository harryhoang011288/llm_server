"""One gateway owns the outstanding reservations. SQLite owns settled usage."""
import asyncio
from collections import Counter, deque
import json
import math
import time
import uuid

from fastapi import HTTPException

from .api_errors import AdmissionError
from .backends import ContextOverflow, EchoBackend, text_only
from .stats import AccountingUnavailable
from .tokens import count_tokens


def prompt_cost(backend, messages, tools=None):
    """Echo's exact counter, otherwise an estimate with some reserve and the template's overhead.
    Image data is encoded separately by the vision projector.
    """
    if isinstance(getattr(backend, "backend", backend), EchoBackend):
        return sum(len(str(m["content"]).split()) for m in text_only(messages))
    size = 16
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            size += 2048 * sum(p.get("type") == "image_url" for p in content)
            msg = text_only([msg])[0]
        size += count_tokens(json.dumps(msg, ensure_ascii=False)) * 5 // 4 + 8
    if tools:
        size += count_tokens(json.dumps(tools, ensure_ascii=False)) * 5 // 4
    return size


class QuotaExceeded(RuntimeError):
    pass


class Reservations:
    def __init__(self, stats):
        self.stats = stats
        self.pending = Counter()
        self.active = Counter()
        self.recent = {}

    async def reserve(self, request, lock, user, backend=None, messages=None, options=None, cost=0, endpoint=None):
        key = getattr(request.state, "key_id", None)
        limits = getattr(request.state, "key_limits", {})
        member = user["limits"] if user["role"] != "admin" else {}
        daily = member.get("tokens_per_day")
        messages_limited = backend and member.get("messages_per_day")
        if not daily and not limits and not messages_limited:
            return
        opts = options if options is not None else {}
        if backend:
            cost = await asyncio.to_thread(prompt_cost, backend, messages, opts.get("client_tools"))
        amount = opts.get("max_tokens", 0)
        if backend and (daily or limits) and amount <= 0:
            raise HTTPException(400, "A positive generation limit is required")
        budget = Budget(self, user["id"], daily, key, limits, lock, getattr(request.state, "api_request_id", None))
        budget.endpoint = endpoint or ("chat" if backend else "embeddings")
        budget.durable = bool(budget.accounts or messages_limited)
        async with lock:
            if self.stats.degraded:
                raise AccountingUnavailable("Usage storage unavailable")
            await budget.resize(cost, amount)
            budget.initial_output = budget.target - cost
            if key and limits:
                rate = limits.get("requests_per_minute")
                cap = limits.get("concurrent")
                if cap and self.active[key] >= cap:
                    raise AdmissionError(429, "API key concurrency limit reached", "concurrency_limit_exceeded",
                                         retry_after=1)
                if rate:
                    now = time.monotonic()
                    recent = self.recent.setdefault(key, deque())
                    while recent and recent[0] <= now - 60:
                        recent.popleft()
                    request.state.request_rate = (rate, max(0, rate - len(recent) - 1))
                    if len(recent) >= rate:
                        # A config reload can lower the cap below the current count.
                        wait = max(1, math.ceil(recent[-rate] + 60 - now))
                        raise AdmissionError(429, "API key request rate exceeded", "rate_limit_exceeded",
                                             retry_after=wait)
                    recent.append(now)
                self.active[key] += 1
            budget.hold()
            request.state.token_budget = budget
            request.state.quota_lock = lock
            if backend:
                opts["quota"] = budget
            elif budget.durable:
                await budget.persist()

    def release(self, state):
        budget = state.pop("token_budget", None)
        if budget:
            budget.closed = True
            budget.hold(0)
            if budget.key and budget.limits:
                self.active[budget.key] -= 1
                if not self.active[budget.key]:
                    del self.active[budget.key]


class Budget:
    """One request, including planner, tools and verification. The worker only
    asks the event loop for more space when a round exceeds the existing hold."""
    def __init__(self, book, uid, daily, key, limits, lock, operation=None):
        self.book, self.uid, self.key, self.limits = book, uid, key, limits
        self.lock = lock
        self.loop = asyncio.get_running_loop()
        self.day = time.strftime("%Y-%m-%d")
        self.accounts = {}
        if daily:
            self.accounts[("user", uid, self.day)] = daily
        if limits.get("tokens_per_day"):
            self.accounts[("key", key, self.day)] = limits["tokens_per_day"]
        self.held = self.target = self.prompt = self.completion = 0
        self.closed = False
        self.operation = operation or uuid.uuid4().hex
        self.endpoint = "chat"
        self.durable = bool(self.accounts)
        self.persisted = None
        self.started = False

    async def persist(self):
        if self.durable and self.persisted != self.held:
            amount = self.held
            write = asyncio.create_task(asyncio.to_thread(
                self.book.stats.reserve, self.operation, self.day, self.uid, self.key, self.endpoint, amount))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write  # settlement cannot overtake an outstanding reservation
                raise
            self.persisted = amount

    def hold(self, amount=None):
        amount = self.target if amount is None else amount
        for account in self.accounts:
            self.book.pending[account] += amount - self.held
            if not self.book.pending[account]:
                del self.book.pending[account]
        self.held = amount

    async def resize(self, prompt, output):
        minimum = self.prompt + self.completion + prompt
        target = minimum + output
        for account, allowance in self.accounts.items():
            used = await asyncio.to_thread(self.book.stats.tokens, *account)
            target = min(target, allowance - used - self.book.pending[account] + self.held)
        if target < minimum + bool(output):
            raise AdmissionError(429, "Insufficient daily tokens for this request", "insufficient_quota")
        self.target = target

    async def extend(self, prompt, output):
        async with self.lock:
            if self.closed:
                raise QuotaExceeded("Request ended")
            try:
                await self.resize(prompt, output)
            except HTTPException as exc:
                raise QuotaExceeded(exc.detail) from exc
            if self.closed:
                raise QuotaExceeded("Request ended")
            self.hold()
            await self.persist()

    def prepare(self, backend, messages, opts):
        prompt = prompt_cost(backend, messages, opts.get("tools"))
        output = max(1, opts.get("max_tokens") or 512)
        if self.prompt + self.completion + prompt + output > self.held:
            asyncio.run_coroutine_threadsafe(self.extend(prompt, output), self.loop).result()
        opts["max_tokens"] = min(output, self.held - self.prompt - self.completion - prompt)
        return prompt

    def stream(self, backend, messages, cancel, prepared_prompt=None, **opts):
        prompt = self.prepare(backend, messages, opts) if prepared_prompt is None else prepared_prompt
        self.started = True
        usage, chars = {}, 0
        try:
            for piece in backend.stream(messages, cancel, **opts):
                if isinstance(piece, str):
                    chars += len(piece)
                elif piece.get("usage"):
                    usage = piece["usage"]
                elif "tool_calls" in piece:
                    chars += len(json.dumps(piece["tool_calls"]))
                yield piece
        except ContextOverflow:  # nothing ran, so nothing counts
            prompt, self.started = 0, self.prompt > 0
            raise
        finally:
            self.prompt += int(usage.get("prompt_tokens", prompt))
            self.completion += int(usage.get("completion_tokens", min(opts["max_tokens"], (chars + 3) // 4)))
