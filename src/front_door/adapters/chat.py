"""Client actions shared by Claude, Telegram and the terminal. Here YOU are the client's people."""
import json, uuid
from plugins.pi_router import router
from src import factory
from src.builder.workspace import safe
from src.front_door import proxy
from src.ledger import db

def new_app(product_id: str, request: str) -> dict:
    """Start a new app: returns questions the client must answer before the build."""
    pid = safe(product_id)
    data, _ = router.ask("MOLD", "A client asks for software. Return {\"questions\": [str]}: up to 6 short questions "
                         "about rules, limits, boundaries and exceptions the request does not say.", request)
    db.store().put(f"draft:{pid}", {"request": request, "questions": data.get("questions", [])})
    return {"product_id": pid, "questions": data.get("questions", []), "next": "answer them with build_app"}

def _order(pid, kind, text, answers=None, done=None):
    oid = f"{pid}-{uuid.uuid4().hex[:6]}"
    factory.submit_order({"order_id": oid, "kind": kind, "product_id": pid, "request_text": text,
                          "answers": answers or []}, done)
    return {"order_id": oid, "next": "check order_status until state is live or failed"}

def build_app(product_id: str, answers: str, done=None) -> dict:
    """Build the app using the client's answers. Runs in the background."""
    draft = db.store().get(f"draft:{safe(product_id)}")
    if not draft:
        return {"error": "call new_app first"}
    log = [{"persona": "client", "question": draft["questions"], "answer": answers}]
    db.append("conversations", f"{product_id}.jsonl", log[0])
    return _order(product_id, "new_product", draft["request"], log, done)

def change_app(product_id: str, change: str, done=None) -> dict:
    """Change a live app; the old version serves until the new one passes its checks."""
    return _order(safe(product_id), "change", change, done=done)

def send_request(product_id: str, message: str, request_id: str = "", data_json: str = "") -> dict:
    """Send one live request (a customer message plus optional JSON facts) to the app."""
    payload = {"text": message, **(json.loads(data_json) if data_json else {})}
    return proxy.deliver({"product_id": safe(product_id), "request_id": request_id or uuid.uuid4().hex, "kind": "message",
                          "virtual_now": payload.get("now") or __import__("datetime").date.today().isoformat(),
                          "payload": payload})

def order_status(order_id: str) -> dict:
    """State of a build or change."""
    return factory.order_status(order_id)
