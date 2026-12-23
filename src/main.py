import argparse, os
from config import logging as log_setup, settings

def _selftest_models() -> int:
    from plugins.pi_router import router
    failed = 0
    for role in ("MOLD", "EXAMINER", "BUILDER", "READER"):
        res = router.probe_role(role)
        detail = f" detail={res['detail']}" if res.get("detail") else ""
        print(f"{res['role']} model={res['model']} status={res['status']} finish_reason={res['finish_reason']}{detail}", flush=True)
        if res["status"] != "ok":
            failed += 1
    return 1 if failed else 0

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--transport", choices=["claude", "telegram", "local", "https", "relay"])
    p.add_argument("--selftest-models", action="store_true", help="Send one tiny JSON ping per role model and exit.")
    args = p.parse_args()
    settings.load_env()
    if args.selftest_models:
        raise SystemExit(_selftest_models())
    if not args.transport:
        p.error("--transport is required unless --selftest-models is used")
    t = args.transport
    log_setup.setup()
    os.environ.setdefault("KILL_FILE", str(settings.data() / "KILL"))
    os.environ["TRANSPORT"] = t
    if t == "https":
        from plugins.pi_router import router as _router
        for warn in _router.validate_startup_models():
            print(warn, flush=True)
        import uvicorn
        if not os.getenv("REGISTRATION_SECRET"):
            print("WARNING: REGISTRATION_SECRET is not set; every /mcp call will be rejected")
        uvicorn.run("src.front_door.https_server:app", host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8080")))
    elif t == "relay":
        from src.front_door import relay_client
        relay_client.run()
    else:
        import importlib
        name = {"claude": "claude_adapter", "telegram": "telegram_adapter", "local": "cli_adapter"}[t]
        importlib.import_module(f"src.front_door.adapters.{name}").run()

if __name__ == "__main__":
    main()
