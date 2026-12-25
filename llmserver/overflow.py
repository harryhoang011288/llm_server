"""Engines that take what the first one has no room for: the same model on another GPU of this computer, or a second
server that the operator trusts with the text (routing.Peer). The scheduler asks each for a place (Place)."""
import argparse
import threading
import time

from .backends import EngineError, LlamaServerBackend, ModelHolder

REST = 60  # seconds without new requests after a failure


class Extra:
    """What the scheduler needs of such an engine, besides stream() and ctx."""
    parallel = 0      # replies at once
    label = ""        # for the monitor
    until = 0.        # after a failure it gets no requests before this time

    @property
    def ready(self):
        return time.monotonic() >= self.until

    def takes(self, ticket):
        return True

    def failed(self, exc):
        """It didn't write anything, and the first engine does it instead."""
        print(f"{self.label}: a request goes to the first engine instead: {str(exc)[:200]}")
        if not isinstance(exc, EngineError) or exc.status >= 500:  # else it refused just this one, e.g. as too long
            self.until = time.monotonic() + REST


class Place:
    """The scheduler's books for one more engine."""

    def __init__(self, engine):
        self.engine = engine
        self.occupied = self.reserved = self.served = 0

    @property
    def capacity(self):
        return self.engine.ctx or 0

    @property
    def limit(self):
        return self.engine.parallel if self.engine.ready else 0

    def fits(self, ticket):
        return (self.occupied < self.limit and self.engine.takes(ticket)
                and (not self.capacity or self.reserved + min(ticket.tokens, self.capacity) <= self.capacity))

    def snapshot(self):
        return dict(name=self.engine.label, ready=self.engine.ready, active=self.occupied, limit=self.engine.parallel,
                    served=self.served)


class SecondEngine(Extra, ModelHolder):
    """The model of the first engine once more, on another GPU of this computer. It follows the first one's settings:
    until it has loaded the same model with the same context, it gets no requests."""

    def __init__(self, first, gpu):
        self.first, self.gpu, self.label = first, gpu, f"GPU {gpu}"
        self.loaded = None  # the settings of the first engine that it was loaded with
        super().__init__(argparse.Namespace(**vars(first.args)))
        threading.Thread(target=self._follow, daemon=True).start()

    def _wanted(self):
        # While the first engine starts again after a crash, this one goes on with the context that it had.
        ctx = self.first.ctx or (self.loaded or {}).get("ctx")
        return dict(vars(self.first.args), ctx=ctx)

    @property
    def ready(self):
        return super().ready and self.status == "ok" and self.loaded == self._wanted()

    @property
    def parallel(self):
        return getattr(self.args, "parallel", 1)

    def takes(self, ticket):
        return self.vision or not ticket.pictures

    def _load(self):
        while not self.first.backend:  # it may still find out how much context fits
            if self._closing.wait(.2):
                return
        wanted = self._wanted()
        self.args = argparse.Namespace(**wanted)
        vars(self.args).update(gpus=self.gpu, auto_ctx=False, log_name=f"llama-server-gpu{self.gpu}.log")
        if self.args.prompt_cache_mb is None:
            self.args.prompt_cache_mb = 1024  # the first engine already has a quarter of the RAM
        super()._load()
        self.loaded = wanted

    def _follow(self):
        while not self._closing.wait(1):
            if self.first.backend and self.backend and self.loaded and self.loaded != self._wanted():
                print(f"{self.label}: loading the model with the new settings")
                self._respawn()

    def stream(self, messages, cancel, **opts):
        engine = self.backend
        if not isinstance(engine, LlamaServerBackend):
            raise RuntimeError("The engine is loading")
        yield from engine.stream(messages, cancel, **opts)
