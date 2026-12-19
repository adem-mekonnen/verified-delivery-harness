"""MCP over Streamable HTTP, verified with Standard Webhooks signatures."""
import base64, hashlib, hmac, json, os, time
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from src import factory
from src.front_door import contract
from src.ledger import db

app = FastAPI()

def verify(secret: str, headers, raw: bytes, now=None) -> bool:
    wid, ts, sigs = headers.get("webhook-id"), headers.get("webhook-timestamp"), headers.get("webhook-signature", "")
    if not (secret and wid and ts and ts.isdigit()) or abs((now or time.time()) - int(ts)) > 300:
        return False
    try:
        key = base64.b64decode(secret.removeprefix("whsec_") + "==") if secret.startswith("whsec_") else secret.encode()
    except ValueError:
        return False
    good = "v1," + base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(good, s) for s in sigs.split())

@app.get("/healthz")
def healthz():
    return {"ok": True}

@app.post("/mcp")
async def mcp(request: Request):
    raw = await request.body()
    if not verify(os.getenv("REGISTRATION_SECRET", ""), request.headers, raw):
        return JSONResponse({"error": "bad signature"}, 401)
    msg = json.loads(raw)
    key = f"wid:{request.headers['webhook-id']}:{hashlib.sha256(raw).hexdigest()}"
    if (first := db.store().get(key)) is not None:
        return JSONResponse(first)
    out = await run_in_threadpool(contract.rpc, msg, contract.TOOLS)
    if out is None:
        return Response(status_code=202)
    if not out.get("result", {}).get("isError"):
        db.store().put(key, out)
    return JSONResponse(out)

@app.post("/webhook/{product_id}")
async def webhook(product_id: str, request: Request):
    raw = await request.body()
    live = db.store().get(f"live:{product_id}") or {}
    if not verify((live.get("world") or {}).get("webhook_secret", ""), request.headers, raw):
        return JSONResponse({"error": "bad signature"}, 401)
    wid = request.headers["webhook-id"]
    import threading  # answer within 10 s; proxy dedupes retries
    threading.Thread(target=factory.webhook, args=(json.loads(raw), wid, product_id), daemon=True).start()
    return {"ok": True}
