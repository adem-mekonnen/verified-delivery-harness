"""Relay transport: ONE long-lived MCP session to the Sim Hours relay (official `mcp` SDK, same design as the Node version).
Poll, ack and reply all travel over that single connection; items are handled concurrently. Nothing is signed here.
Needs:  pip install "mcp<2"   (the 1.x SDK)"""
import asyncio, json, os, threading, time, traceback
from datetime import timedelta
from src import factory
from src.front_door import contract

URL = "https://simhours.10academy.org/api/mcp/relay"
MAX_CONCURRENT = int(os.getenv("RELAY_CONCURRENCY", "4"))



def handle(item: dict):
    kind, args = item.get("kind"), item.get("args") or {}
    if kind == "health":
        return factory.describe()
    if kind == "call":
        t = contract.TOOLS.get(item.get("tool") or item.get("name"))
        if not t:
            raise ValueError("unknown tool")
        return t["fn"](args)
    if kind == "webhook":
        body = item.get("body") or item.get("raw_body") or args.get("body") or item.get("payload") or {}
        body = json.loads(body) if isinstance(body, str) else body
        headers = {k.lower(): v for k, v in (item.get("headers") or args.get("headers") or {}).items()}
        wid = headers.get("webhook-id") or item.get("webhook_id") or item.get("message_id")
        return factory.webhook(body, wid, item.get("product_id") or args.get("product_id"))
    if kind == "probe":
        return item.get("output") or args.get("output") or {"ok": True}
    raise ValueError(f"unknown item kind {kind}")

# ---- DNS cache: a cold lookup here can take 5-30 s, health must answer in 5 s ----
import socket
from urllib.parse import urlparse
_real_gai, _dns, _dns_lock = socket.getaddrinfo, {}, threading.Lock()
_PINNED = set()

def _v4_first(res):
    return sorted(res, key=lambda r: 0 if r[0] == socket.AF_INET else 1)

def _gai(host, port, family=0, type=0, proto=0, flags=0):
    if host not in _PINNED:
        return _real_gai(host, port, family, type, proto, flags)
    key = (host, port)  # whatever flags the caller passes, we only ever open TCP streams here
    with _dns_lock:
        hit = _dns.get(key)
    if hit:
        return hit[1]  # answered from memory; the refresher keeps it fresh
    res = _v4_first(_real_gai(host, port, 0, socket.SOCK_STREAM))
    with _dns_lock:
        _dns[key] = (time.time(), res)
    return res

def _dns_refresher():
    while True:
        time.sleep(60)
        with _dns_lock:
            keys = list(_dns)
        for key in keys:
            try:
                res = _v4_first(_real_gai(key[0], key[1], 0, socket.SOCK_STREAM))
                with _dns_lock:
                    _dns[key] = (time.time(), res)
            except Exception:
                pass  # keep the last good answer

def pin_dns(url):
    host = urlparse(url).hostname
    _PINNED.add(host)
    socket.getaddrinfo = _gai
    for attempt in range(4):
        try:
            t = time.time()
            socket.getaddrinfo(host, 443)
            print(f"DNS for {host} cached ({int((time.time()-t)*1000)} ms)", flush=True)
            break
        except Exception as e:
            print("DNS warm-up retry:", type(e).__name__, flush=True)
            time.sleep(1)
    threading.Thread(target=_dns_refresher, daemon=True).start()

_desc = {"t": 0.0, "v": None}

def _describe():
    if _desc["v"] is None or time.time() - _desc["t"] > 120:
        _desc["v"], _desc["t"] = factory.describe(), time.time()
    return _desc["v"]

def _as_data(res):
    if getattr(res, "structuredContent", None) is not None:
        return res.structuredContent
    text = "".join(getattr(c, "text", "") for c in (res.content or []) if getattr(c, "type", "") == "text")
    try:
        return json.loads(text)
    except ValueError:
        return text

def _unwrap(data):
    if not isinstance(data, dict):
        return None
    if "item" in data:
        return data["item"]
    return data.get("message") or data.get("next") or (data if data.get("message_id") or data.get("kind") else None)

def _redact(text, key):
    return str(text).replace(key, "[REDACTED]") if key else str(text)

async def _serve(url, key, replies):
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
    except ImportError:
        raise SystemExit('Install the MCP SDK first:  pip install "mcp<2"')
    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {key}"}, timeout=30, sse_read_timeout=300) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def call(name, args):
                res = await session.call_tool(name, args, read_timeout_seconds=timedelta(seconds=45))
                if res.isError:
                    raise RuntimeError(f"{name}: {_as_data(res)}")
                return _as_data(res)

            async def one(item, mid):
                t0 = time.time()
                ack = asyncio.create_task(call("endpoint_inbox_ack", {"message_id": mid}))
                try:
                    out = replies.get(mid)
                    if out is None:
                        out = _describe() if item.get("kind") == "health" else await asyncio.to_thread(handle, item)
                        replies[mid] = out
                    t1 = time.time()
                    try:
                        await ack
                    except Exception as e:
                        print("ack failed:", _redact(e, key)[:150], flush=True)
                    await call("endpoint_reply", {"message_id": mid, "output": out})
                    print(f"relay replied: {item.get('kind')} {item.get('tool') or item.get('name') or ''} process {int((t1-t0)*1000)} ms, total {int((time.time()-t0)*1000)} ms", flush=True)
                except Exception as e:
                    traceback.print_exc()
                    try:
                        await call("endpoint_reply", {"message_id": mid, "error": _redact(e, key)[:500]})
                    except Exception as e2:
                        print("relay reply failed:", _redact(e2, key)[:150], flush=True)

            print("Relay connected and polling...", flush=True)
            tasks = set()
            while True:
                if len(tasks) >= MAX_CONCURRENT:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    continue
                item = _unwrap(await call("endpoint_inbox_next", {"wait_s": 5}))
                if not isinstance(item, dict):
                    continue
                mid = item.get("message_id") or item.get("id")
                if not mid:
                    continue
                print("relay item:", item.get("kind"), item.get("tool") or item.get("name") or "", flush=True)
                t = asyncio.create_task(one(item, mid))
                tasks.add(t)
                t.add_done_callback(tasks.discard)

async def _main():
    key = os.getenv("RELAY_KEY")
    if not key:
        raise SystemExit("Set RELAY_KEY in .env")
    url = os.getenv("RELAY_URL", URL)
    pin_dns(url)
    try:
        _describe()
    except Exception as e:
        print("describe() failed at startup:", e, flush=True)
    try:
        resumed = factory.resume_pending()
        if resumed:
            print("resumed pending release reports:", resumed, flush=True)
    except Exception as e:
        print("resume_pending failed:", type(e).__name__, str(e)[:120], flush=True)
    replies, delay, last = {}, 1, None
    while True:
        try:
            await _serve(url, key, replies)
        except (KeyboardInterrupt, asyncio.CancelledError, SystemExit):
            raise
        except BaseException as e:  # SDK wraps failures in ExceptionGroup
            reason = _redact(f"{type(e).__name__}: {e}", key)[:300]
            if reason != last:
                print("relay loop error:", reason, flush=True)
            last = reason
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10)
        else:
            delay = 1

def run():
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
