import json, threading, time
from config import settings
from src.runtime.idempotency import Store

_lock = threading.Lock()

def store() -> Store:
    return Store(settings.data() / "runtime.db")

def append(folder: str, name: str, row: dict):
    d = settings.records(folder) / name
    d.parent.mkdir(parents=True, exist_ok=True)
    with _lock, open(d, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **row}) + "\n")
