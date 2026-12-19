"""MCP client for the world, and the guarded World object that generated rules receive."""
import hashlib, itertools, json, os, random, re, threading, time
import httpx

MONEY = re.compile(r"refund|credit|payout|charge|transfer|payment|pay_", re.I)
READ = re.compile(r"(^|_)(get|list|find|search|view|read|returns|lookup|check|history)(_|$)", re.I)
RETRYABLE_STATUS = {429, 502, 503, 504}
RETRYABLE_RE = re.compile(r"\b(502|503|504|500|429)\b|timeout|timed out|unavailable|temporar|connect|reset|broken pipe|eof", re.I)

def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        return exc.response.status_code in RETRYABLE_STATUS
    return bool(RETRYABLE_RE.search(f"{type(exc).__name__}: {exc}"))

def call_with_retry(fn, max_elapsed_s: float = 60.0, base_delay: float = 0.5, max_delay: float = 15.0,
                    sleep=None, clock=None, jitter=None):
    """Retry transient 502/503/504, timeout, and connection errors with exponential backoff + jitter."""
    if sleep is None:
        sleep = time.sleep
    if clock is None:
        clock = time.monotonic
    if jitter is None:
        jitter = random.uniform
    deadline = clock() + max_elapsed_s
    attempt = 0
    while True:
        try:
            return fn()
        except (httpx.HTTPError, RuntimeError, OSError) as e:
            if not is_retryable(e):
                raise
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            delay = min(base_delay * (2 ** attempt), max_delay)
            delay = delay + jitter(0, delay * 0.25)
            delay = min(delay, remaining)
            attempt += 1
            sleep(delay)
            if clock() >= deadline:
                raise

class McpClient:
    def __init__(self, url, token, timeout=45, max_retry_s=300.0):
        self.url, self.ids, self.ready = url, itertools.count(1), False
        self.max_retry_s = max_retry_s
        self.lock = threading.Lock()
        self.http = httpx.Client(timeout=timeout, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})

    def _post(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            msg["id"] = next(self.ids)
        r = self.http.post(self.url, json=msg)
        r.raise_for_status()
        if sid := r.headers.get("mcp-session-id"):
            self.http.headers["mcp-session-id"] = sid
        if notify:
            return None
        if "text/event-stream" in r.headers.get("content-type", ""):
            found = [json.loads(l[5:]) for l in r.text.splitlines() if l.startswith("data:") and l[5:].strip()]
            body = next(m for m in found if m.get("id") == msg["id"])
        else:
            body = r.json()
        if "error" in body:
            raise RuntimeError(f"{method}: {body['error'].get('message')}")
        return body["result"]

    def _init(self):
        with self.lock:
            if not self.ready:
                res = call_with_retry(
                    lambda: self._post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "verified-delivery-harness", "version": "1.0"}}),
                    max_elapsed_s=self.max_retry_s,
                )
                self.http.headers["mcp-protocol-version"] = res.get("protocolVersion", "2025-06-18")
                call_with_retry(lambda: self._post("notifications/initialized", notify=True),
                                max_elapsed_s=self.max_retry_s)
                self.ready = True

    def tools(self):
        self._init()
        return call_with_retry(lambda: self._post("tools/list")["tools"], max_elapsed_s=self.max_retry_s)

    def _call_once(self, name, args=None):
        self._init()
        res = self._post("tools/call", {"name": name, "arguments": args or {}})
        data = res.get("structuredContent")
        if data is None:
            text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            try:
                data = json.loads(text)
            except ValueError:
                data = text
        if isinstance(data, dict) and "ok" in data and ("data" in data or "error" in data):
            if not data["ok"]:
                raise RuntimeError(f"{name}: {data.get('error')}")
            data = data.get("data")
        if res.get("isError"):
            raise RuntimeError(f"{name}: {data}")
        return data

    def call(self, name, args=None, max_retry_s=None, retry=True):
        if not retry:
            return self._call_once(name, args)
        cap = self.max_retry_s if max_retry_s is None else max_retry_s
        return call_with_retry(lambda: self._call_once(name, args), max_elapsed_s=cap)

class World:
    """Adds idempotency keys, retries, and blocks unapproved money above the limit."""
    def __init__(self, client, store, scope, limit=None, approved=False, reader=None, max_retry_s=60.0):
        self.client, self.store, self.scope = client, store, scope
        self.limit, self.approved, self.reader = limit, approved, reader
        self.max_retry_s = max_retry_s

    def call(self, tool, args=None):
        args = dict(args or {})
        if os.path.exists(os.getenv("KILL_FILE", "data/KILL")):
            raise PermissionError("kill switch is on")
        amount = args.get("amount")
        is_money = bool(MONEY.search(tool)) and not READ.search(tool) and "approval" not in tool
        if is_money and self.limit is not None and not self.approved and float(amount or 0) > float(self.limit):
            raise PermissionError(f"{tool}: {amount} is over the approval limit; request approval first")
        if self.client is None:  # chat clients: nothing is executed, only recorded
            return {"dry_run": True, "tool": tool}
        key = None
        if not READ.search(tool):
            raw = json.dumps([self.scope, tool, {k: v for k, v in args.items() if k != "idempotency_key"}], sort_keys=True)
            args.setdefault("idempotency_key", hashlib.sha256(raw.encode()).hexdigest()[:40])
            key = f"effect:{self.scope}:{args['idempotency_key']}"
            if (done := self.store.get(key)) is not None:
                return done["result"]
        def _invoke():
            try:
                return self.client.call(tool, args, retry=False)
            except TypeError:
                return self.client.call(tool, args)
        result = call_with_retry(_invoke, max_elapsed_s=self.max_retry_s)
        if key:
            self.store.put(key, {"result": result})
        return result

    def read(self, text, instruction):
        return self.reader(text, instruction) if self.reader else {}

    def remember(self, key, value):
        self.store.put(f"memory:{self.scope}:{key}", value)

    def recall(self, key):
        return self.store.get(f"memory:{self.scope}:{key}")
