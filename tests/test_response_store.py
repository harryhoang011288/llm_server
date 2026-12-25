"""Resource and retention bounds for the gateway's optional Responses store."""
import asyncio
import json

from llmserver import response_store


def result(rid):
    return {"id": rid, "status": "completed", "store": True, "text": "café"}


def test_owner_and_global_eviction_and_immutable_bytes(monkeypatch):
    async def run():
        store = response_store.ResponseStore()
        size = len(response_store.encode(result("1"))) + len(b"[]")
        monkeypatch.setattr(response_store, "MAX_OWNER_RECORDS", 2)
        monkeypatch.setattr(response_store, "MAX_BYTES", size * 3)
        first = result("1")
        store.save("a", first, inputs=b"[]")
        first["text"] = "changed"
        assert json.loads(store.get("a", "1").response) == result("1")
        for name, rid in [("b", "2"), ("b", "3"), ("b", "4")]:
            store.save(name, result(rid), inputs=b"[]")
        assert list(store.records) == ["1", "3", "4"] and store.size == size * 3
        assert store.get("b", "1", delete=True) is None and store.get("a", "1")
        store.save("c", result("5"), inputs=b"[]")
        assert list(store.records) == ["3", "4", "5"] and store.size == size * 3
        store.get("c", "5", delete=True)
        assert store.size == size * 2
        monkeypatch.setattr(response_store, "MAX_RECORD", size - 1)
        big = result("6")
        store.save("c", big, inputs=b"[]")
        assert big["store"] is False and store.get("c", "6") is None
        store.clear()
        assert not store.records and not store.size

    asyncio.run(run())


def test_forget_removes_only_the_deleted_accounts_snapshots():
    async def run():
        store = response_store.ResponseStore()
        session = ("maria", "session", None, None)
        key = ("maria", "key", "app", b"hash")
        other = ("john", "session", None, None)
        for owner, rid in [(session, "1"), (other, "2"), (key, "3")]:
            store.save(owner, result(rid), inputs=b"[]")
        first, third = store.get(session, "1"), store.get(key, "3")
        pending = store.writer(key)
        unrelated = store.writer(other)
        store.forget("maria")
        late = result("4")
        pending(late, inputs=b"[]")
        assert late["store"] is False
        assert list(store.records) == ["2"]
        assert first.expiry.cancelled() and third.expiry.cancelled()
        assert store.size == store.get(other, "2").size
        unrelated(result("5"), inputs=b"[]")
        assert store.get(other, "5") is not None

    asyncio.run(run())


def test_expiry_without_another_read(monkeypatch):
    async def run():
        store = response_store.ResponseStore()
        monkeypatch.setattr(response_store, "TTL", 0)
        store.save("a", result("1"), inputs=b"[]")
        store.save("a", result("2"), inputs=b"[]")
        assert store.get("a", "1") is None
        await asyncio.sleep(0.01)
        assert not store.records and not store.size

    asyncio.run(run())
