"""Relay transport: SEPARATE long-lived MCP sessions to the Sim Hours relay (official `mcp` SDK).
One session does endpoint_inbox_next (polling); a separate session does endpoint_inbox_ack and endpoint_reply
so replies never wait behind a long poll. Unsent replies stay in memory and are re-sent before polling after reconnect.
Nothing is signed here. Needs:  pip install "mcp<2"   (the 1.x SDK)"""
import asyncio, datetime, json, os, re, threading, time, traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import httpx
from src import factory
from src.front_door import contract

URL = "https://simhours.10academy.org/api/mcp/relay"
DELIVERY_WORKERS = int(os.getenv("RELAY_DELIVERY_WORKERS", "6"))
MAX_POLLS = int(os.getenv("RELAY_MAX_POLLS", "2"))
REPLY_TIMEOUT_S = float(os.getenv("RELAY_REPLY_TIMEOUT_S", "10"))
REPLY_RETRIES = int(os.getenv("RELAY_REPLY_RETRIES", "3"))
ACK_TIMEOUT_S = float(os.getenv("RELAY_ACK_TIMEOUT_S", "10"))
KEEPALIVE_EXPIRY_S = float(os.getenv("RELAY_KEEPALIVE_EXPIRY_S", "5"))
# A reply is "deferred" (kept pending, retried after reconnect) once 45 s have passed
# since we picked the item up, even when the item carried no deadline of its own.
DEFER_AFTER_S = float(os.getenv("RELAY_DEFER_AFTER_S", "45"))
RECONNECT_BACKOFF_S = (1, 2, 5)
MAX_CONCURRENT = int(os.getenv("RELAY_CONCURRENCY", str(DELIVERY_WORKERS)))

_SECRET_HDR_RE = re.compile(r"(bearer\s+)[^\s\"',}]+", re.I)

def _iter_leaves(exc: BaseException):
    """Recursively unwrap ExceptionGroup / BaseExceptionGroup into leaf exceptions."""
    if hasattr(exc, "exceptions"):
        for sub in exc.exceptions:
            yield from _iter_leaves(sub)
    else:
        yield exc

def _format_leaf(exc: BaseException, key: str = "") -> str:
    """Format a single leaf exception as type + HTTP status (if any). Never logs keys, headers, or tokens."""
    tname = type(exc).__name__
    status = None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        status = exc.response.status_code
    elif hasattr(exc, "response") and getattr(exc, "response") is not None:
        status = getattr(exc.response, "status_code", None)
    if status is not None:
        return f"{tname}(http={status})"
    # Only include short sanitized class/status info for network errors; strip any Bearer token just in case.
    msg = _SECRET_HDR_RE.sub(r"\1[REDACTED]", _redact(str(exc), key))
    msg = msg.splitlines()[0][:100] if msg else ""
    return f"{tname}: {msg}" if msg else tname

def _is_retryable_relay_error(exc: BaseException) -> bool:
    """Return True if any leaf exception is a retryable transport/timeout/disconnect error."""
    for leaf in _iter_leaves(exc):
        name = type(leaf).__name__
        if isinstance(leaf, (httpx.RemoteProtocolError, httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, TimeoutError, asyncio.TimeoutError, ConnectionError)):
            return True
        if name in ("ClosedResourceError", "BrokenResourceError", "EndOfStream", "RemoteProtocolError", "TimeoutError"):
            return True
        if isinstance(leaf, httpx.HTTPStatusError) and leaf.response is not None and leaf.response.status_code in (429, 502, 503, 504):
            return True
    return False

def make_httpx_client_factory(keepalive_expiry: float = KEEPALIVE_EXPIRY_S, connect_retries: int = 1):
    """Build an MCP httpx_client_factory with short keepalive_expiry and retry-on-connect."""
    def _factory(headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
        limits = httpx.Limits(keepalive_expiry=keepalive_expiry, max_keepalive_connections=4, max_connections=10)
        transport = httpx.AsyncHTTPTransport(retries=connect_retries, limits=limits)
        kwargs: dict = {"follow_redirects": True, "transport": transport, "limits": limits}
        if timeout is None:
            kwargs["timeout"] = httpx.Timeout(30.0, read=300.0)
        else:
            kwargs["timeout"] = timeout
        if headers is not None:
            kwargs["headers"] = headers
        if auth is not None:
            kwargs["auth"] = auth
        return httpx.AsyncClient(**kwargs)
    return _factory

def _parse_deadline(item: dict) -> float | None:
    raw = item.get("deadline") or item.get("expires_at")
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    try:
        s = str(raw).strip()
        if s.replace(".", "", 1).isdigit():
            return float(s)
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None

def _is_fatal(exc: BaseException) -> bool:
    if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
        return True
    if hasattr(exc, "exceptions"):
        return any(_is_fatal(sub) for sub in exc.exceptions)
    return False

def _ticket_key(item: dict) -> str:
    """Best-effort per-ticket lock key so concurrent items for one ticket serialize without blocking others."""
    args = item.get("args") if isinstance(item.get("args"), dict) else {}
    payload = args.get("payload") if isinstance(args.get("payload"), dict) else (
        item.get("payload") if isinstance(item.get("payload"), dict) else {}
    )
    for k in ("ticket_id", "order_id"):
        v = payload.get(k) or args.get(k) or item.get(k)
        if v:
            return f"{k}:{v}"
    rid = args.get("request_id") or item.get("request_id") or item.get("message_id") or item.get("id")
    return f"req:{rid}"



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

async def _call_session(session, name, args, timeout_s=45):
    res = await asyncio.wait_for(
        session.call_tool(name, args, read_timeout_seconds=timedelta(seconds=timeout_s)),
        timeout=timeout_s,
    )
    if res.isError:
        raise RuntimeError(f"{name}: {_as_data(res)}")
    return _as_data(res)

async def _send_reply(reply_call, mid, payload: dict, key: str, pending_replies: dict,
                      deadline_ts: float | None = None, max_retries: int = REPLY_RETRIES,
                      timeout_s: float = REPLY_TIMEOUT_S, force_one: bool = False,
                      fresh_reply_call=None) -> bool:
    """Send endpoint_reply with per-attempt timeout and retries, retrying on a fresh connection after
    RemoteProtocolError/ClosedResourceError/TimeoutError, and keeping unsent results in pending_replies."""
    pending_replies[mid] = {"payload": payload, "deadline": deadline_ts}
    use_fresh = False
    for attempt in range(1, max(1, max_retries) + 1):
        call_timeout = timeout_s
        if deadline_ts is not None:
            remaining = deadline_ts - time.time()
            if remaining <= 0 and not (force_one and attempt == 1):
                print(f"reply attempt {attempt}/{max_retries} message_id={mid} ms=0 result=deadline_expired", flush=True)
                break
            if remaining > 0:
                call_timeout = min(timeout_s, max(0.05, remaining))
        t0 = time.time()
        try:
            caller = fresh_reply_call if (use_fresh and fresh_reply_call is not None) else reply_call
            await caller("endpoint_reply", payload, timeout_s=call_timeout)
            ms = int((time.time() - t0) * 1000)
            pending_replies.pop(mid, None)
            print(f"reply attempt {attempt}/{max_retries} message_id={mid} ms={ms} result=ok"
                  + (" (fresh_conn)" if (use_fresh and fresh_reply_call is not None) else ""), flush=True)
            return True
        except BaseException as e:
            if _is_fatal(e):
                raise
            ms = int((time.time() - t0) * 1000)
            leaves = ", ".join(_format_leaf(lf, key) for lf in _iter_leaves(e))
            retryable = _is_retryable_relay_error(e)
            print(f"reply attempt {attempt}/{max_retries} message_id={mid} ms={ms} result=error([{leaves}]) retryable={retryable}", flush=True)
            if retryable and fresh_reply_call is not None:
                use_fresh = True
            if attempt < max_retries and retryable:
                backoff = min(0.3 * (2 ** (attempt - 1)), 2.0)
                if deadline_ts is not None:
                    rem = deadline_ts - time.time()
                    if rem <= 0:
                        break
                    backoff = min(backoff, rem)
                await asyncio.sleep(backoff)
            elif not retryable:
                break
    return False

async def _serve_sessions(poll_session, reply_session, key: str, replies: dict, pending_replies: dict,
                          max_polls: int = MAX_POLLS, workers: int = DELIVERY_WORKERS,
                          reply_timeout_s: float = REPLY_TIMEOUT_S, reply_retries: int = REPLY_RETRIES,
                          ack_timeout_s: float = ACK_TIMEOUT_S, stop_after_polls: int | None = None,
                          fresh_reply_call=None, defer_after_s: float = DEFER_AFTER_S):
    """Run separate poll and reply sessions. Re-sends every unsent reply before polling begins."""
    pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="relay-delivery")
    loop = asyncio.get_running_loop()
    ticket_locks: dict[str, asyncio.Lock] = {}
    in_flight: set[str] = set()
    tasks: set[asyncio.Task] = set()
    reconnect_event = asyncio.Event()
    poll_count = 0

    async def poll_call(name, args, timeout_s=45):
        return await _call_session(poll_session, name, args, timeout_s=timeout_s)

    async def reply_call(name, args, timeout_s=reply_timeout_s):
        return await _call_session(reply_session, name, args, timeout_s=timeout_s)

    def get_lock(tkey: str) -> asyncio.Lock:
        lk = ticket_locks.get(tkey)
        if lk is None:
            lk = asyncio.Lock()
            ticket_locks[tkey] = lk
        return lk

    # 1. On connect/reconnect, flush every unsent reply BEFORE polling again.
    if pending_replies:
        print(f"flushing {len(pending_replies)} unsent reply(ies) before polling...", flush=True)
        for mid in list(pending_replies):
            entry = pending_replies.get(mid)
            if not entry:
                continue
            ok = await _send_reply(
                reply_call, mid, entry["payload"], key, pending_replies,
                deadline_ts=entry.get("deadline"), max_retries=reply_retries,
                timeout_s=reply_timeout_s, force_one=True, fresh_reply_call=fresh_reply_call,
            )
            if not ok:
                print(f"reply flush still pending message_id={mid}", flush=True)

    async def one(item, mid):
        t0 = time.time()
        tkey = _ticket_key(item)
        deadline_ts = _parse_deadline(item)
        defer_cap = t0 + defer_after_s
        deadline_ts = defer_cap if deadline_ts is None else min(deadline_ts, defer_cap)
        try:
            out = replies.get(mid)
            if out is None:
                if item.get("kind") == "health":
                    out = _describe()
                else:
                    async with get_lock(tkey):
                        out = replies.get(mid)
                        if out is None:
                            out = await loop.run_in_executor(pool, handle, item)
                replies[mid] = out
            t1 = time.time()
            payload = {"message_id": mid, "output": out}
            ok = await _send_reply(
                reply_call, mid, payload, key, pending_replies,
                deadline_ts=deadline_ts, max_retries=reply_retries, timeout_s=reply_timeout_s,
                fresh_reply_call=fresh_reply_call,
            )
            if ok:
                print(f"relay replied: {item.get('kind')} {item.get('tool') or item.get('name') or ''} process {int((t1-t0)*1000)} ms, total {int((time.time()-t0)*1000)} ms", flush=True)
            else:
                print(f"relay reply deferred for reconnect: message_id={mid}", flush=True)
                reconnect_event.set()
        except BaseException as e:  # catches anyio ExceptionGroup / BaseExceptionGroup around each worker
            if _is_fatal(e):
                raise
            leaves = ", ".join(_format_leaf(lf, key) for lf in _iter_leaves(e))
            print(f"relay worker error message_id={mid}: [{leaves}]", flush=True)
            err_payload = {"message_id": mid, "error": _redact(leaves, key)[:500]}
            try:
                ok = await _send_reply(
                    reply_call, mid, err_payload, key, pending_replies,
                    deadline_ts=deadline_ts, max_retries=reply_retries, timeout_s=reply_timeout_s,
                    fresh_reply_call=fresh_reply_call,
                )
                if not ok:
                    reconnect_event.set()
            except BaseException as e2:
                if _is_fatal(e2):
                    raise
                print("relay reply failed:", _redact(e2, key)[:150], flush=True)
                reconnect_event.set()
        finally:
            in_flight.discard(mid)

    async def poller(worker_id: int):
        nonlocal poll_count
        while not reconnect_event.is_set():
            if stop_after_polls is not None and poll_count >= stop_after_polls:
                return
            poll_count += 1
            item = _unwrap(await poll_call("endpoint_inbox_next", {"wait_s": 5}))
            if not isinstance(item, dict):
                continue
            mid = item.get("message_id") or item.get("id")
            if not mid:
                continue
            print("relay item:", item.get("kind"), item.get("tool") or item.get("name") or "", flush=True)
            try:
                await reply_call("endpoint_inbox_ack", {"message_id": mid}, timeout_s=ack_timeout_s)
            except BaseException as e:
                if _is_fatal(e):
                    raise
                print("ack failed:", _redact(e, key)[:150], flush=True)
            if mid in in_flight:
                continue
            in_flight.add(mid)
            t = asyncio.create_task(one(item, mid))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

    print(f"Relay connected and polling (polls={max_polls}, workers={workers}, separate_reply_session=True)...", flush=True)
    pollers = [asyncio.create_task(poller(i)) for i in range(max(1, max_polls))]
    reconn_task = asyncio.create_task(reconnect_event.wait())
    try:
        while True:
            live_pollers = [p for p in pollers if not p.done()]
            if not live_pollers:
                break
            done, _ = await asyncio.wait([*live_pollers, reconn_task], return_when=asyncio.FIRST_COMPLETED)
            if reconn_task in done:
                break
            for d in done:
                if d.exception() is not None:
                    raise d.exception()
        if not reconnect_event.is_set() and tasks:
            await asyncio.gather(*list(tasks), return_exceptions=True)
    finally:
        reconn_task.cancel()
        for p in pollers:
            if not p.done():
                p.cancel()
        await asyncio.gather(reconn_task, *pollers, return_exceptions=True)
        pool.shutdown(wait=False)

async def _serve(url, key, replies, pending_replies):
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
    except ImportError:
        raise SystemExit('Install the MCP SDK first:  pip install "mcp<2"')
    hdrs = {"Authorization": f"Bearer {key}"}
    client_factory = make_httpx_client_factory(keepalive_expiry=KEEPALIVE_EXPIRY_S, connect_retries=1)

    async def fresh_reply_call(name, args, timeout_s=REPLY_TIMEOUT_S):
        fresh_factory = make_httpx_client_factory(keepalive_expiry=KEEPALIVE_EXPIRY_S, connect_retries=1)
        async with streamablehttp_client(
            url, headers=hdrs, timeout=min(timeout_s, 15.0), sse_read_timeout=30,
            httpx_client_factory=fresh_factory,
        ) as (fr, fw, _):
            async with ClientSession(fr, fw) as fsession:
                await asyncio.wait_for(fsession.initialize(), timeout=timeout_s)
                return await _call_session(fsession, name, args, timeout_s=timeout_s)

    async with streamablehttp_client(
        url, headers=hdrs, timeout=30, sse_read_timeout=300, httpx_client_factory=client_factory
    ) as (pr, pw, _), streamablehttp_client(
        url, headers=hdrs, timeout=30, sse_read_timeout=300, httpx_client_factory=client_factory
    ) as (rr, rw, _):
        async with ClientSession(pr, pw) as poll_session, ClientSession(rr, rw) as reply_session:
            await asyncio.gather(poll_session.initialize(), reply_session.initialize())
            await _serve_sessions(
                poll_session, reply_session, key, replies, pending_replies,
                fresh_reply_call=fresh_reply_call,
            )

async def _main():
    key = os.getenv("RELAY_KEY")
    if not key:
        raise SystemExit("Set RELAY_KEY in .env")
    url = os.getenv("RELAY_URL", URL)
    pin_dns(url)
    # Validate model configuration before accepting any work.
    from plugins.pi_router import router as _router
    for warn in _router.validate_startup_models():
        print(warn, flush=True)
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
    replies, pending_replies, step, last = {}, {}, 0, None
    while True:
        try:
            await _serve(url, key, replies, pending_replies)
        except (KeyboardInterrupt, asyncio.CancelledError, SystemExit):
            raise
        except BaseException as e:  # SDK wraps failures in ExceptionGroup
            if _is_fatal(e):
                raise
            leaves = ", ".join(_format_leaf(lf, key) for lf in _iter_leaves(e))
            if leaves != last:
                print(f"relay loop error: [{leaves}]", flush=True)
            last = leaves
            delay = RECONNECT_BACKOFF_S[min(step, len(RECONNECT_BACKOFF_S) - 1)]
            step += 1
            await asyncio.sleep(delay)
        else:
            step = 0
            last = None

def run():
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
