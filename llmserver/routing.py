"""Opt-in, explicit text inference on one operator-configured peer."""
import ssl
from urllib.parse import urlsplit

from .generation import GenerationError

from .backends import CompletionStream
from .overflow import Extra
from .scheduler import Scheduler


class Peer(Extra, CompletionStream):
    ctx = None  # it isn't known here
    vision = False
    cache_prompt = False
    draft_window = None
    first_token_timeout = 180
    idle_timeout = 60

    def __init__(self, origin, model, key, overflow=0):
        parsed = urlsplit(origin)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or not model or model.startswith("remote/") or not key
                or (parsed.scheme != "https" and not (
                    parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1")))):
            raise ValueError("Peer requires an HTTPS origin, model name and key (HTTP only on loopback)")
        self.base = origin.rstrip("/")
        self.model = model
        self.name = self.label = "remote/" + model
        self.parallel = overflow  # replies at once that it takes from the local engine. 0: only what asks for it by name
        self.headers = {"Authorization": "Bearer " + key}
        self._ssl_context = ssl.create_default_context()

    def takes(self, ticket):
        return ticket.remote and not ticket.pictures

    async def _events(self, body):
        body.pop("cache_prompt", None)
        body["model"] = self.model
        async for event in super()._events(body):
            yield event


class Router:
    def __init__(self, local, peer=None):
        self.local = local
        self.remote = Scheduler(peer, local.max_queue, parallel=1) if peer else None

    def models(self):
        local = self.local.backend
        models = [dict(id=local.name, location="local", context_length=local.ctx,
                       vision=local.vision, tools=True, streaming=True)]
        if self.remote:
            models.append(dict(id=self.remote.backend.name, location="remote", context_length=None,
                               vision=False, tools=False, streaming=True))
        return models

    def select(self, req, scopes, images, local_only=False):
        # Preserve the old single-model behavior for arbitrary local SDK names.
        if not (req.model or "").startswith("remote/"):
            return self.local
        if local_only or not self.remote or req.model != self.remote.backend.name:
            raise GenerationError(404, "Remote model unavailable")
        if scopes is not None and "inference:remote" not in scopes:
            raise GenerationError(403, "Key cannot use remote inference")
        if (req.tools or req.server_tools or req.web_search or req.knowledge_base or req.office_tools
                or req.planning_mode or req.file_ids or req.office_file_ids or images or req.tool_choice
                or any(m.role not in ("user", "assistant", "system") or not isinstance(m.content, str)
                       or m.model_extra for m in req.messages)):
            raise GenerationError(400, "Remote inference accepts plain text conversations only")
        return self.remote

    def expire(self):
        self.local.expire()
        if self.remote:
            self.remote.expire()
