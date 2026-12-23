"""Git commit + optional remote push.

Remote target priority:
  1. GitHub (GITHUB_TOKEN + GITHUB_OWNER set) — push via authenticated HTTPS remote.
  2. SIMHOURS_GIT_REMOTE env var — push to that remote.
  3. Local bare repo under workspaces/_remotes/<product>.git — always available.

Every push is best-effort: on failure a warning is printed and the build continues
with the local commit SHA.  Tokens and credentials are never logged.
"""
import os, re, subprocess, sys
from pathlib import Path
from config import settings
from src.builder import github_client as gh


# ---------------------------------------------------------------------------
# Low-level git helper
# ---------------------------------------------------------------------------

def git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=verified-delivery-harness",
         "-c", "user.email=harness@local.invalid", *args],
        cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
    ).stdout.strip()


# ---------------------------------------------------------------------------
# Remote resolution
# ---------------------------------------------------------------------------

def _local_bare(product_id: str) -> str:
    """Return the path to a local bare repo for this product, creating it if needed."""
    remotes_dir = settings.work() / "workspaces" / "_remotes"
    remotes_dir.mkdir(parents=True, exist_ok=True)
    bare = remotes_dir / f"{product_id}.git"
    if not bare.exists():
        subprocess.run(
            ["git", "init", "--bare", "-q", str(bare)],
            check=False, capture_output=True,
        )
    return str(bare)


def _github_remote_url(product_id: str) -> str:
    """Build an authenticated HTTPS remote URL for the GitHub repo.
    Never logs the token."""
    token = os.getenv("GITHUB_TOKEN", "").strip()
    owner = os.getenv("GITHUB_OWNER", "").strip()
    if not token or not owner:
        return ""
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", product_id)[:100]
    # Use token-auth HTTPS; the token is embedded in the URL (never printed)
    return f"https://{token}@github.com/{owner}/{slug}.git"


def _resolve_remote(product_id: str) -> tuple[str, str]:
    """Return (remote_url, remote_kind) in priority order.
    remote_kind is one of: 'github', 'simhours', 'local'.
    Never raises.
    """
    # 1. GitHub
    gh_url = _github_remote_url(product_id)
    if gh_url:
        return gh_url, "github"
    # 2. SIMHOURS_GIT_REMOTE
    sim_remote = os.getenv("SIMHOURS_GIT_REMOTE", "").strip()
    if sim_remote:
        return sim_remote, "simhours"
    # 3. Local bare repo (always available)
    return _local_bare(product_id), "local"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def commit(repo, message: str) -> str:
    """Commit the workspace repo and push to the resolved remote.

    Returns the local commit SHA.  Push failures are logged as warnings and
    never propagate — the build always continues.
    """
    repo = Path(repo)
    product_id = repo.name
    if not (repo / ".git").exists():
        git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    sha = git(repo, "rev-parse", "HEAD")

    remote_url, remote_kind = _resolve_remote(product_id)
    # Set/update the remote (never print the URL — it may contain a token)
    git(repo, "remote", "remove", "origin")
    git(repo, "remote", "add", "origin", remote_url)
    result = subprocess.run(
        ["git", "-c", "user.name=verified-delivery-harness",
         "-c", "user.email=harness@local.invalid",
         "push", "-q", "--force", "origin", "HEAD:refs/heads/main"],
        cwd=repo, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
    )
    if result.returncode != 0:
        # Redact any token that might appear in the error text
        err = result.stderr.strip()
        token = os.getenv("GITHUB_TOKEN", "")
        if token:
            err = err.replace(token, "[REDACTED]")
        print(f"[git_ops] WARNING: push to {remote_kind} remote failed (commit {sha[:12]} kept locally): {err[:200]}",
              flush=True)
    else:
        print(f"[git_ops] pushed {sha[:12]} to {remote_kind} remote", flush=True)
    return sha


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
    """Open a GitHub issue named 'stage — run <run_id>' and return its number.

    Returns None if GitHub is unavailable; the build continues either way.
    Commit messages reference this number so the history is traceable.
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


def repo_url_for(product_id: str) -> str:
    """Return the public repo URL (GitHub html_url) if available, else ""."""
    try:
        url = gh.ensure_repo(product_id, "")
        return url or ""
    except Exception:
        return ""
