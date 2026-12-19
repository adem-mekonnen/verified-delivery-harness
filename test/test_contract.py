import base64, hashlib, hmac, json, time
from fastapi.testclient import TestClient
from src.front_door.https_server import app

def signed(secret_bytes, body, wid="m1", age=0):
    ts = str(int(time.time()) - age)
    sig = base64.b64encode(hmac.new(secret_bytes, f"{wid}.{ts}.{body}".encode(), hashlib.sha256).digest()).decode()
    return {"webhook-id": wid, "webhook-timestamp": ts, "webhook-signature": f"v1,{sig}"}

def test_signature_and_describe(monkeypatch):
    monkeypatch.setenv("REGISTRATION_SECRET", "whsec_" + base64.b64encode(b"k" * 24).decode())
    c = TestClient(app)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "describe"}})
    ok = c.post("/mcp", content=body, headers=signed(b"k" * 24, body))
    assert ok.json()["result"]["structuredContent"]["contract_version"] == "1"
    assert c.post("/mcp", content=body, headers=signed(b"x" * 24, body)).status_code == 401
    assert c.post("/mcp", content=body, headers=signed(b"k" * 24, body, age=600)).status_code == 401
