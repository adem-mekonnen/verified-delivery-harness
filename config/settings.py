import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip().removeprefix("export ")
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))

def path(env: str, default: Path) -> Path:
    p = Path(os.getenv(env) or default).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p

def work() -> Path:
    return path("SIMHOURS_WORKDIR", ROOT)

def data() -> Path:
    return path("PY_DATA_DIR", work() / "data")

def records(name: str) -> Path:
    return path(f"{name.upper()}_DIR", work() / name)

def holdouts() -> Path:
    return path("HOLDOUTS_DIR", ROOT.parent / "verified-delivery-holdouts")
