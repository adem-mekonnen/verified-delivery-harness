import pytest
from scaffold.world_client import World
from src.runtime.idempotency import Store
from src.builder.coder import check_source

class Client:
    n = 0
    def call(self, tool, args):
        self.n += 1
        if self.n == 1:
            raise RuntimeError("503 unavailable")
        return {"key": args["idempotency_key"]}

def test_retry_once_and_limit(tmp_path):
    c, s = Client(), Store(tmp_path / "k.db")
    w = World(c, s, "r:p", limit=100)
    a = w.call("payments_refund", {"amount": 50})
    assert World(c, s, "r:p").call("payments_refund", {"amount": 50}) == a and c.n == 2
    with pytest.raises(PermissionError):
        w.call("payments_refund", {"amount": 101})

def test_static_guard():
    with pytest.raises(ValueError):
        check_source("import os\ndef handle(r, w): pass")
