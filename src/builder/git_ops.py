"""Git commit + optional GitHub push/issue creation.

Always falls back gracefully: if GITHUB_TOKEN is missing or any call fails,
commit still happens locally (via SIMHOURS_GIT_REMOTE if set) and the build
continues with a note "no GitHub repo".
"""
import os, subprocess
from src.builder import github_client as gh


def git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=verified-delivery-harness",
         "-c", "user.email=harness@local.invalid", *args],
        cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
    ).stdout.strip()


def commit(repo, message) -> str:
    """Commit the repo and return the SHA."""
    if not (repo / ".git").exists():
        git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    if remote := os.getenv("SIMHOURS_GIT_REMOTE"):
        git(repo, "push", "-q", remote, f"HEAD:refs/heads/{repo.name}")
    return git(repo, "rev-parse", "HEAD")


def setup_product_repo(product_id: str, description: str) -> str:
    """Create (or look up) a GitHub repo for the product.

    Returns the repo HTML URL, or "" if GitHub is unavailable.
    Never raises; on any failure returns "".
    """
    try:
        url = gh.ensure_repo(product_id, description)
        return url or ""
    except Exception:
        return ""


def create_stage_issue(product_id: str, stage: str, run_id: str, body: str = "") -> int | None:
    """Open a GitHub issue named '{stage} — run {run_id}' and return its number.

    Returns None if GitHub is unavailable; the build continues either way.
    """
    title = f"{stage} — run {run_id}"
    try:
        return gh.create_issue(product_id, title, body or title)
    except Exception:
        return None


def push_product_files(product_id: str, files: dict[str, str], commit_msg: str) -> str | None:
    """Push a dict of {path: content} files to the GitHub repo.

    Returns the commit SHA from GitHub, or None if unavailable.
    """
    last_sha = None
    for path, content in files.items():
        try:
            last_sha = gh.push_file(product_id, path, content, commit_msg) or last_sha
        except Exception:
            pass
    return last_sha
