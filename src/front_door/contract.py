"""Factory contract v1 as MCP tools, served by one small JSON-RPC dispatcher."""
import json
from src import factory
from src.front_door import proxy

S = {"type": "string"}

def tool(fn, description, required=(), **props):
    return {"fn": fn, "description": description,
            "inputSchema": {"type": "object", "properties": props, "required": list(required)}}

TOOLS = {
    "describe": tool(lambda a: factory.describe(), "Describe this harness."),
    "submit_order": tool(factory.submit_order, "New product or change order.", ["order_id", "kind", "request_text"],
                         order_id=S, run_id=S, kind=S, product_id=S, client_name=S, request_text=S,
                         world={"type": "object"}, virtual_now=S, model_gateway={}),
    "order_status": tool(lambda a: factory.order_status(a["order_id"]), "State of an order.", ["order_id"], order_id=S),
    "deliver": tool(proxy.deliver, "One live request.", ["product_id", "request_id", "kind"],
                    product_id=S, request_id=S, kind=S, virtual_now=S, payload={}),
}

def rpc(msg: dict, tools: dict) -> dict | None:
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:
        return None  # notification
    reply = lambda **kw: {"jsonrpc": "2.0", "id": mid, **kw}
    if method == "initialize":
        return reply(result={"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                             "serverInfo": {"name": "verified-delivery-harness", "version": "1.0.0"}})
    if method == "ping":
        return reply(result={})
    if method == "tools/list":
        return reply(result={"tools": [{"name": n, "description": t["description"], "inputSchema": t["inputSchema"]}
                                       for n, t in tools.items()]})
    if method == "tools/call" and params.get("name") in tools:
        try:
            out = tools[params["name"]]["fn"](params.get("arguments") or {})
            return reply(result={"content": [{"type": "text", "text": json.dumps(out)}], "structuredContent": out})
        except Exception as e:
            return reply(result={"content": [{"type": "text", "text": str(e)[:500]}], "isError": True})
    return reply(error={"code": -32601, "message": f"unknown method or tool: {method}"})
