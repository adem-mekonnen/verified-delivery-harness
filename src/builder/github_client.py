"""GitHub API client for per-product repositories and issue tracking.

Reads GITHUB_TOKEN and GITHUB_OWNER from the environment.  Never logs them.
Every create call is idempotent (looks up before creating).  Transient errors
(5xx, rate-limit, network) are retried with exponential back-off.  If the token
is missing or any call fails beyond retries, the caller gets None / "" and the
build continues; a note says "no GitHub repo".
"""
import json, os, re, time
from typing import Any
import httpx

_API_DEFAULT = "https://api.github.com"
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_MAX_RETRIES = 4
_BACKOFF = (1, 2, 4, 8)   # seconds


def _api_base() -> str:
    return os.getenv("GITHUB_API_URL", _API_DEFAULT).rstrip("/")


def _headers() -> dict[str, str] | None:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        return None
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, body: dict | None = None) -> dict | None:
    """Make one authenticated request to the GitHub API, retrying transient errors.
    Returns the parsed JSON body, or None on permanent failure."""
    hdrs = _headers()
    if not hdrs:
        return None
    url = f"{_api_base()}{path}"
    for attempt in range(_MAX_RETRIES):
        try:
            r = httpx.request(method, url, headers=hdrs,
                              content=json.dumps(body).encode() if body is not None else None,
                              timeout=30)
            if r.status_code in _RETRYABLE:
                wait = float(r.headers.get("retry-after", _BACKOFF[min(attempt, len(_BACKOFF) - 1)]))
                wait = min(wait, 60)
                time.sleep(wait)
                continue
            if r.status_code == 404:
                return None
            if r.status_code == 422 and "already exists" in (r.text or ""):
                # Idempotency: treat 422 "already exists" as success by fetching
                return _request("GET", path)
            if not r.is_success:
                return None
            if r.status_code == 204 or not r.content:
                return {}
            return r.json()
        except (httpx.HTTPError, OSError, ValueError):
            if attempt < _MAX_RETRIES - 1:
                time.sleep(_BACKOFF[min(attempt, len(_BACKOFF) - 1)])
            else:
                return None
    return None


def _owner() -> str:
    return os.getenv("GITHUB_OWNER", "").strip()


def _slug(product_id: str) -> str:
    """Safe repo slug from a product id."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", product_id)[:100]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def ensure_repo(product_id: str, description: str = "") -> str | None:
    """Create the repo if it doesn't exist. Return the clone URL, or None."""
    if not _owner() or not _headers():
        return None
    slug = _slug(product_id)
    # Look up first (idempotent)
    existing = _request("GET", f"/repos/{_owner()}/{slug}")
    if existing and existing.get("html_url"):
        return existing["html_url"]
    # Create
    created = _request("POST", f"/orgs/{_owner()}/repos", {
        "name": slug, "description": description,
        "private": True, "auto_init": False,
    })
    if created is None:
        # May be a user (not org) account — try user endpoint
        created = _request("POST", "/user/repos", {
            "name": slug, "description": description,
            "private": True, "auto_init": False,
        })
    if created and created.get("html_url"):
        return created["html_url"]
    return None


def create_issue(product_id: str, title: str, body: str = "") -> int | None:
    """Create a GitHub issue. Return the issue number, or None."""
    if not _owner() or not _headers():
        return None
    slug = _slug(product_id)
    # Check for an existing open issue with the same title (idempotency)
    existing = _request("GET", f"/repos/{_owner()}/{slug}/issues?state=open&per_page=100")
    if isinstance(existing, list):
        for iss in existing:
            if isinstance(iss, dict) and iss.get("title") == title:
                return iss["number"]
    result = _request("POST", f"/repos/{_owner()}/{slug}/issues", {
        "title": title, "body": body,
    })
    if result and isinstance(result, dict):
        return result.get("number")
    return None


def push_file(product_id: str, path: str, content: str, message: str, sha: str | None = None) -> str | None:
    """Create or update a file in the repo. Return the commit SHA, or None."""
    if not _owner() or not _headers():
        return None
    import base64
    slug = _slug(product_id)
    b64 = base64.b64encode(content.encode("utf-8", errors="replace")).decode()
    body: dict[str, Any] = {"message": message, "content": b64}
    if sha:
        body["sha"] = sha
    else:
        # Fetch existing blob SHA for idempotency
        existing = _request("GET", f"/repos/{_owner()}/{slug}/contents/{path}")
        if isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
    result = _request("PUT", f"/repos/{_owner()}/{slug}/contents/{path}", body)
    if isinstance(result, dict) and isinstance(result.get("commit"), dict):
        return result["commit"].get("sha")
    return None


def close_issue(product_id: str, issue_number: int) -> bool:
    """Close a GitHub issue. Returns True on success."""
    if not _owner() or not _headers():
        return False
    slug = _slug(product_id)
    result = _request("PATCH", f"/repos/{_owner()}/{slug}/issues/{issue_number}",
                      {"state": "closed"})
    return bool(result)
