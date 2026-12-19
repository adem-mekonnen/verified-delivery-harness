import os, subprocess

def git(cwd, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=verified-delivery-harness", "-c", "user.email=harness@local.invalid", *args],
                          cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60).stdout.strip()

def commit(repo, message) -> str:
    if not (repo / ".git").exists():
        git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    if remote := os.getenv("SIMHOURS_GIT_REMOTE"):
        git(repo, "push", "-q", remote, f"HEAD:refs/heads/{repo.name}")
    return git(repo, "rev-parse", "HEAD")
