"""How often the search engines answered this server, for Settings and the self-check. DuckDuckGo turns some servers away."""
import sqlite3
import threading
import time
from contextlib import closing, suppress

OUTCOMES = ("answered", "refused", "failed")
KEPT = 31       # days


class SearchCounts:
    """One row for each day, engine and outcome in the usage database. What was searched isn't in it."""

    def __init__(self, path: str):
        self.path = path

    def _open(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("CREATE TABLE IF NOT EXISTS searches (day INTEGER, engine TEXT, outcome TEXT, searches INTEGER, PRIMARY KEY (day, engine, outcome)) WITHOUT ROWID")
        return closing(db)

    def count(self, engine: str, outcome: str):
        """Not in the way of the search: the database may be busy."""
        threading.Thread(target=self.add, args=(engine, outcome), daemon=True, name="search-count").start()

    def add(self, engine: str, outcome: str):
        day = int(time.time() // 86400)
        with suppress(sqlite3.Error), self._open() as db, db:       # a search that isn't counted is no reason to fail
            db.execute("INSERT INTO searches VALUES (?,?,?,1) ON CONFLICT(day, engine, outcome) DO UPDATE SET searches=searches+1", (day, engine, outcome))
            db.execute("DELETE FROM searches WHERE day<?", (day - KEPT,))

    def days(self, engine: str, days: int = 7) -> dict:
        """{"answered", "refused", "failed"}: the searches of the last days, today included."""
        found = {}
        with suppress(sqlite3.Error), self._open() as db:
            found = dict(db.execute("SELECT outcome, SUM(searches) FROM searches WHERE engine=? AND day>? GROUP BY outcome", (engine, time.time() // 86400 - days)))
        return {outcome: found.get(outcome, 0) for outcome in OUTCOMES}
