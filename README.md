# Verified Delivery Harness

Request -> questions -> mold -> generated `rules.py` -> holdout checks -> release -> live traffic -> change while live.
The Python harness is the main one. The earlier Node harness (Halden Trail only) is kept unchanged; see NODE_README.md.

## Setup (Windows PowerShell)
    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt
    copy .env.example .env      # fill LLM_API_KEY, LLM_MODEL
    pytest -q

## Run
| Client | Command |
|---|---|
| Terminal | `python -m src.main --transport local` |
| Telegram | `python -m src.main --transport telegram` |
| Claude | started by Claude itself, see below |
| Sim Hours relay | `python -m src.main --transport relay` |
| Sim Hours HTTPS | `python -m src.main --transport https` (set REGISTRATION_SECRET, PUBLIC_URL; endpoint is `/mcp`) |

Claude Desktop (Settings > Developer > Edit Config), with your own paths, then restart Claude:

    {"mcpServers": {"harness": {
      "command": "C:\\path\\verified-delivery-harness\\.venv\\Scripts\\python.exe",
      "args": ["-m", "src.main", "--transport", "claude"],
      "env": {"PYTHONPATH": "C:\\path\\verified-delivery-harness"}}}}

Kill switch: create `data/KILL`. Reports: `python -m src.ledger.report`.
Product repositories are in `workspaces/<product_id>/`; set SIMHOURS_GIT_REMOTE to push each to a branch of that remote.

## Models and reuse
Routing: `config/policy.yaml` and `*_MODEL` variables. Libraries: FastAPI, uvicorn, httpx, PyYAML.
Code written with AI assistance (Claude); review it and mark your own parts before submitting.
