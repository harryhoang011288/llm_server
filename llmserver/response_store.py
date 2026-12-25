"""Opt-in Responses snapshots. One per gateway, owned by its event loop."""
import asyncio
from dataclasses import dataclass
import json
from weakref import WeakSet


TTL = 30 * 60
MAX_RECORD = 2 * 1024 * 1024
MAX_OWNER_BYTES = 8 * 1024 * 1024
MAX_BYTES = 32 * 1024 * 1024
MAX_OWNER_RECORDS = 32
MAX_RECORDS = 256


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


@dataclass(frozen=True)
class Snapshot:
    owner: tuple
    response: bytes
    inputs: bytes
    expiry: asyncio.TimerHandle

    @property
    def size(self):
        return len(self.response) + len(self.inputs)

    def history(self):
        # No links to mutable records. A child remains usable if its parent is deleted.
        return json.loads(self.inputs) + json.loads(self.response)["output"]


@dataclass(eq=False)
class PendingSave:
    """Keep a generation in flight from restoring a deleted account's data."""
    store: "ResponseStore"
    owner: tuple

    def __call__(self, result, *, inputs):
        if self in self.store.pending:
            self.store.save(self.owner, result, inputs=inputs)
        else:
            result["store"] = False


class ResponseStore:
    """Serialize once for immutable reads and byte limits. Oldest writes expire first."""

    def __init__(self):
        self.records = {}
        self.size = 0
        self.pending = WeakSet()

    def writer(self, owner):
        # The request owns this callback. Cancellation and disconnect need no cleanup.
        write = PendingSave(self, owner)
        self.pending.add(write)
        return write

    def _drop(self, rid):
        entry = self.records.pop(rid, None)
        if entry:
            entry.expiry.cancel()
            self.size -= entry.size

    def clear(self):
        self.pending.clear()
        for rid in list(self.records):
            self._drop(rid)

    def forget(self, uid):
        """Remove the account's snapshots across all sessions and API keys."""
        for write in list(self.pending):
            if write.owner[0] == uid:
                self.pending.discard(write)
        for rid, entry in list(self.records.items()):
            if entry.owner[0] == uid:
                self._drop(rid)

    def get(self, owner, rid, *, delete=False):
        entry = self.records.get(rid)
        if entry is None or entry.owner != owner:
            return None
        # A busy loop may not yet have processed the expiration callback.
        if entry.expiry.when() <= asyncio.get_running_loop().time():
            self._drop(rid)
            return None
        if delete:
            self._drop(rid)
        return entry

    def save(self, owner, result, *, inputs):
        if result["status"] not in ("completed", "incomplete"):
            result["store"] = False
            return
        data = encode(result)
        if len(data) + len(inputs) > MAX_RECORD:
            # Preserve the generated answer without claiming it can be retrieved.
            result["store"] = False
            return

        rid = result["id"]
        expiry = asyncio.get_running_loop().call_later(TTL, self._drop, rid)
        entry = Snapshot(owner, data, inputs, expiry)
        self.records[rid] = entry
        self.size += entry.size
        mine = [key for key, row in self.records.items() if row.owner == owner]
        owner_size = sum(self.records[key].size for key in mine)
        for index, key in enumerate(mine):
            if len(mine) - index <= MAX_OWNER_RECORDS and owner_size <= MAX_OWNER_BYTES:
                break
            owner_size -= self.records[key].size
            self._drop(key)
        while len(self.records) > MAX_RECORDS or self.size > MAX_BYTES:
            self._drop(next(iter(self.records)))
