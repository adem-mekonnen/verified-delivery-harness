import time, httpx

def wait(url, proc, seconds=30):
    end = time.time() + seconds
    while time.time() < end and proc.poll() is None:
        try:
            if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError("new version did not become healthy")
