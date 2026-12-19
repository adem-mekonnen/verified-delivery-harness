"""Telegram long polling. Only TELEGRAM_CHAT_ID may give orders."""
import json, os, time, httpx
from src.front_door.adapters import cli_adapter

def run():
    token, owner = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env")
    api, offset = f"https://api.telegram.org/bot{token}", 0
    send = lambda chat, text: httpx.post(f"{api}/sendMessage", json={"chat_id": chat, "text": text[:4000]}, timeout=30)
    print("Telegram bot running")
    while True:
        try:
            updates = httpx.get(f"{api}/getUpdates", params={"offset": offset, "timeout": 30}, timeout=40).json()["result"]
        except Exception as e:
            print("poll failed:", type(e).__name__)
            time.sleep(3)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            chat = str((m.get("chat") or {}).get("id"))
            if not owner or chat != owner:
                print("ignored message from chat id", chat, "(put it in TELEGRAM_CHAT_ID if it is yours)")
                continue
            try:
                reply = cli_adapter.handle(m.get("text", ""), f"tg-{u['update_id']}",
                                           lambda s: send(owner, "Build finished:\n" + json.dumps(s, indent=2)))
            except Exception as e:
                reply = f"Error: {e}"[:500].replace(token, "***")
            try:
                send(owner, reply)
            except httpx.HTTPError as e:
                print("send failed:", type(e).__name__)
