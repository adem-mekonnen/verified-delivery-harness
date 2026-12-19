"""One uvicorn process per released version."""
import atexit, os, socket, subprocess, sys, threading
from config import settings
from src.builder import workspace
from src.runtime import health

procs, lock = {}, threading.Lock()

def ensure(pid: str, version: str) -> str:
    """Start (or restart after a crash) and return the base URL."""
    with lock:
        live = procs.get((pid, version))
        if live and live[0].poll() is None:
            return live[1]
        d = workspace.repo(pid) / "releases" / version
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {**os.environ, "DB_PATH": str(settings.data() / "runtime.db"), "APP_VERSION": version}
        with open(settings.data() / f"app-{pid}-{version}.log", "a") as log:
            p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--app-dir", str(d), "--host", "127.0.0.1",
                                  "--port", str(port)], cwd=d, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        url = f"http://127.0.0.1:{port}"
        try:
            health.wait(url, p)
        except Exception:
            p.kill()
            raise
        procs[(pid, version)] = (p, url)
        return url

@atexit.register
def stop_all():
    for p, _ in procs.values():
        p.terminate()
