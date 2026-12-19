"""MCP over stdio, so Claude Desktop or Claude Code can act as the client."""
import json, sys
from src.front_door import contract
from src.front_door.adapters import chat

S = {"type": "string"}
def args(fn): return lambda a: fn(**a)

TOOLS = {
    f.__name__: contract.tool(args(f), f.__doc__, req, **{k: S for k in props})
    for f, req, props in [
        (chat.new_app, ["product_id", "request"], ["product_id", "request"]),
        (chat.build_app, ["product_id", "answers"], ["product_id", "answers"]),
        (chat.change_app, ["product_id", "change"], ["product_id", "change"]),
        (chat.send_request, ["product_id", "message"], ["product_id", "message", "request_id", "data_json"]),
        (chat.order_status, ["order_id"], ["order_id"])]
}

def run():
    out, sys.stdout = sys.stdout, sys.stderr  # nothing but JSON-RPC on stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        reply = contract.rpc(json.loads(line), TOOLS)
        if reply is not None:
            out.write(json.dumps(reply) + "\n")
            out.flush()
