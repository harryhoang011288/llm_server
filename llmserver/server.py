"""The web server process: uvicorn, plus handing the port over to an update and stopping without cutting replies off."""
import asyncio
import os
import threading

import uvicorn

from . import handover, takeover


def probe(model, cancel):
    """One small inference on the actual engine, without tools, chat history or user charges."""
    text, finish = [], None
    for piece in model.stream([{"role": "user", "content": "Say hello"}], cancel,
                              max_tokens=12, temperature=0, template_kwargs={"enable_thinking": False}):
        if isinstance(piece, str):
            text.append(piece)
        elif piece.get("error"):
            return False
        else:
            finish = piece.get("finish_reason", finish)
    return bool("".join(text).strip() and finish in ("stop", "length"))


class Server(uvicorn.Server):
    """uvicorn, with sockets that an update can take over and a stop that waits for replies."""
    door = asked = checking = None

    def __init__(self, config, args, backend, embedder):
        super().__init__(config)
        self.args, self.backend, self.embedder = args, backend, embedder
        self.state = config.app.state

    async def startup(self, sockets=None):
        await super().startup(sockets=[])   # the Door accepts instead of uvicorn's own listeners
        loop = asyncio.get_running_loop()

        def protocol():
            return self.config.http_protocol_class(config=self.config, server_state=self.server_state,
                                                   app_state=self.lifespan.state, _loop=loop)
        note = handover.read(self.args.log_dir) if self.args.log_dir else {}
        pending = note.get("candidate") == os.getpid()
        self.door = handover.Door(sockets, protocol, loop, paused=pending)
        if pending:
            self.checking = loop.create_task(self.verify(note))
        self._log_started_message(sockets)

    async def verify(self, note):
        """Only a verified model may accept from the inherited listeners."""
        cancel = threading.Event()
        ok = False
        try:
            while self.backend.status == "loading":
                await asyncio.sleep(0.1)
            if self.backend.status == "ok" and self.backend.name == os.path.basename(self.args.model):
                ok = await asyncio.wait_for(asyncio.to_thread(probe, self.backend, cancel), 30)
                ok = ok and self.backend.status == "ok"
        except Exception as exc:
            print(f"Model check failed: {exc}", flush=True)
        finally:
            cancel.set()
        try:
            await asyncio.to_thread(handover.checked, note, ok)
        except handover.ERRORS:
            pass  # installer closed, this process still owns the sockets
        if ok:
            self.pace_restart()
            self.door.open()
        else:
            print("Model failed its update check. Waiting for rollback.", flush=True)

    def pace_restart(self):
        for sched in (self.state.scheduler, self.state.router.remote):
            if sched:
                sched.pace_restart()

    def idle(self):
        # A free model slot does not imply an answer has reached the client.
        # Include uploads, tools, pending delivery and durable background runs.
        return not (self.server_state.tasks or self.state.runs.tasks or any(
            s and (s.active or s.waiting or s.held) for s in (self.state.scheduler, self.state.router.remote)))

    def port_changed(self, given):
        """The update's helper holds the port now: visitors who are still connected come back through it."""
        # Door.pause has already handed every accepted connection to the loop.
        # Close idle keep-alives there and let active requests finish their bodies.
        if given:
            async def retire():
                for connection in list(self.server_state.connections):
                    connection.shutdown()
                await asyncio.sleep(0)
            asyncio.run_coroutine_threadsafe(retire(), self.door.loop).result(timeout=5)
        elif not self.should_exit and not self.door.closed:
            self.door.loop.call_soon_threadsafe(self.pace_restart)
        takeover.handed(given)
        close = (b"connection", b"close")
        for place, name in ((self.config, "encoded_headers"), (self.server_state, "default_headers")):
            setattr(place, name, [h for h in getattr(place, name) if h != close] + [close] * given)

    async def shutdown(self, sockets=None):
        if self.checking:
            self.checking.cancel()
            await asyncio.gather(self.checking, return_exceptions=True)
        if self.door:
            await asyncio.to_thread(self.door.close)
        self.state.draining = True
        timer = asyncio.get_running_loop().call_later(self.args.shutdown_grace, self.state.router.expire)
        try:
            await super().shutdown(sockets=sockets)
        finally:
            timer.cancel()

    async def on_tick(self, counter):
        # A Windows desktop supervisor runs without a console for Ctrl+Break.
        if os.name == "nt" and self.args.log_dir and counter % 5 == 0:
            marker = os.path.join(self.args.log_dir, f"stop-{os.getpid()}.request")
            if os.path.isfile(marker):
                try:
                    os.remove(marker)
                except OSError:
                    pass  # stop.ps1 also removes the marker
                return True
        if self.args.log_dir and counter % 5 == 0 and getattr(self.backend, "status", "ok") == "ok":
            note = handover.read(self.args.log_dir)  # an update asks for the port
            if note and not note.get("held") and note.get("name") != self.asked:
                self.asked = note.get("name")
                threading.Thread(target=handover.offer, daemon=True,
                                 args=(self.args.log_dir, self.door, self.idle, self.port_changed,
                                       lambda pid: takeover.offer(pid, self.backend, self.embedder))).start()
        return await super().on_tick(counter)
