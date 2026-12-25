"""The queue for reading documents: first come, first served, a full queue, cancelling, time limits, room beside OCR."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading
import time

import pytest

from llmserver import workers
from llmserver.office_worker import OfficeWorker


def wait_for(count):
    deadline = time.monotonic() + 3
    while workers.snapshot()["document"]["waiting"] != count:
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_fifo_cancellation_and_overflow(monkeypatch):
    monkeypatch.setattr(workers, "DOCUMENT_QUEUE", 2)
    order = []

    def take(i, cancel):
        with workers.capacity("document", cancel, 10):
            order.append(i)

    with ThreadPoolExecutor(3) as pool, workers.capacity("document"):
        with workers.capacity("document"):
            stop = threading.Event()
            first = pool.submit(take, 1, stop)
            wait_for(1)
            with pytest.raises(workers.WorkerBusy):
                with workers.capacity("document", stop, workers.DOCUMENT_BYTES):
                    pass
            second = pool.submit(take, 2, threading.Event())
            wait_for(2)
            with pytest.raises(workers.WorkerBusy):
                take(3, stop)
            stop.set()
            with pytest.raises(workers.Cancelled):
                first.result(2)
            third = pool.submit(take, 3, threading.Event())
            wait_for(2)
        second.result(2)
        third.result(2)
    assert order == [2, 3]
    assert workers.snapshot()["document"]["waiting_bytes"] == 0


def test_timeout(monkeypatch):
    monkeypatch.setattr(workers, "DOCUMENT_WAIT", .01)
    with workers.capacity("document"), workers.capacity("document"):
        with pytest.raises(workers.WorkerBusy, match="timed out"):
            with workers.capacity("document", threading.Event()):
                pass
    wait_for(0)


def test_ocr_leaves_room_for_other_tools(monkeypatch):
    worker = OfficeWorker(0, None)
    worker._target = (1, 'test')
    start, release = threading.Event(), threading.Event()
    store = SimpleNamespace(user="test")

    def request(body, target, op):
        if op == "pdf_ocr":
            assert worker.snapshot()["ocr_active"] == 1
            start.set()
            assert release.wait(4)
        return {"success": True}, b""

    monkeypatch.setattr(worker, "_request", request)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(worker.call, "pdf_ocr", {}, store)
        if not start.wait(3):
            first.result(1)
            pytest.fail('OCR did not start')
        try:
            other = pool.submit(worker.call, "pdf_ocr", {}, store)
            assert pool.submit(worker.call, "pdf_read", {}, store).result(2)["success"]
            assert worker.snapshot()["active"] == 1
        finally:
            release.set()
        assert first.result()["success"] and other.result()["success"]
    assert not worker.snapshot()["ocr_active"]
