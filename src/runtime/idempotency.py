"""SQLite key/value shared by the harness and every app version (survives restarts)."""
import json, sqlite3

class Store:
    def __init__(self, path):
        self.path = str(path)
        with self._db() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")

    def _db(self):
        return sqlite3.connect(self.path, timeout=30)

    def get(self, k, default=None):
        with self._db() as c:
            row = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, v):
        with self._db() as c:
            c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))

    def claim(self, k) -> bool:
        with self._db() as c:
            return c.execute("INSERT OR IGNORE INTO kv VALUES(?,?)", (k, "null")).rowcount == 1
