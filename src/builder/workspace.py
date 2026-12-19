import re, shutil
from config import settings

def safe(pid: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", pid or "") or pid.startswith("."):
        raise ValueError("product id: letters, numbers, . - _ only")
    return pid

def repo(pid):
    d = settings.records("workspaces") / safe(pid)
    d.mkdir(parents=True, exist_ok=True)
    (d / ".gitignore").write_text("releases/\n__pycache__/\n")
    shutil.copy(settings.ROOT / "scaffold" / "app.py", d / "app.py")
    return d

def open_issue(d, title, body, run) -> int:
    (d / "issues").mkdir(exist_ok=True)
    n = len(list((d / "issues").glob("*.md"))) + 1
    (d / "issues" / f"{n}.md").write_text(f"# {title}\n\nRun: {run}\n\n{body}\n", encoding="utf-8")
    return n

def release_dir(pid, version):
    """A frozen copy, so old and new versions run side by side."""
    out = repo(pid) / "releases" / version
    out.mkdir(parents=True, exist_ok=True)
    for f in (repo(pid) / "app.py", repo(pid) / "rules.py", settings.ROOT / "scaffold" / "world_client.py",
              settings.ROOT / "src" / "runtime" / "idempotency.py", settings.ROOT / "plugins" / "pi_router" / "router.py",
              settings.ROOT / "plugins" / "pi_router" / "pricing.json"):
        shutil.copy(f, out / f.name)
    return out
