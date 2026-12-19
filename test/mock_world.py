"""A tiny MCP world over HTTP for end-to-end tests."""
import json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

calls = []

def answer(name, a):
    calls.append((name, a))
    if name == "view":
        return {"ok": True, "data": {"personas": [{"id": "boss", "role": "owner"}], "brief": "bookings"}}
    if name == "ask_person":
        return {"ok": True, "data": {"reply": "Limit is 100."}}
    return {"ok": True, "data": {"done": True}}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        m = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if "id" not in m:
            self.send_response(202); self.end_headers(); return
        if m["method"] == "initialize":
            res = {"protocolVersion": "2025-06-18"}
        elif m["method"] == "tools/list":
            res = {"tools": [{"name": "payments_refund", "inputSchema": {"type": "object", "required": ["amount"]}}]}
        else:
            res = {"structuredContent": answer(m["params"]["name"], m["params"]["arguments"]), "content": []}
        body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': res})}\n\n".encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def start():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}/mcp"
