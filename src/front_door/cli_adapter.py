"""The same commands in a terminal (used by Telegram too)."""
import json
from src.front_door.adapters import chat

HELP = """/new <product> <requirements>
/answer <product> <your answers>
/change <product> <change>
/ask <product> <customer message>
/status <order_id>"""

def handle(text: str, request_id: str = "", done=None) -> str:
    parts = text.split(maxsplit=2)
    cmd, a = (parts[0].split("@")[0] if parts else ""), parts[1:]
    if cmd == "/status" and a:
        out = chat.order_status(a[0])
    elif len(a) != 2:
        return HELP
    elif cmd == "/new":
        q = chat.new_app(*a)["questions"]
        return "Answer with /answer " + a[0] + " ...\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(q, 1))
    elif cmd == "/answer":
        out = chat.build_app(*a, done=done)
    elif cmd == "/change":
        out = chat.change_app(*a, done=done)
    elif cmd == "/ask":
        message, data = a[1], ""
        if "{" in message:  # /ask product some text {"booking_id": "B1", "amount": 150}
            head, _, tail = message.partition("{")
            try:
                json.loads("{" + tail)
                message, data = head.strip() or "request", "{" + tail
            except ValueError:
                pass
        out = chat.send_request(a[0], message, request_id, data)
    else:
        return HELP
    return json.dumps(out, indent=2)

def run():
    print(HELP)
    n = 0
    while True:
        try:
            line = input("> ")
        except (EOFError, KeyboardInterrupt):
            return
        try:
            print(handle(line, done=lambda s: print("\nbuild finished:", json.dumps(s, indent=2))))
        except Exception as e:
            print("Error:", e)
