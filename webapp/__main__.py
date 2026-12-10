"""Start the dashboard:  python -m webapp  [--port 8501] [--no-browser]

If the dashboard is already running, this just opens it in the browser. If the port is taken by another
program, the next free port is used."""
import argparse
import json
import socket
import threading
import urllib.request
import webbrowser


def _ours(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/status", timeout=2) as r:
            return "collector" in json.loads(r.read().decode())
    except Exception:
        return False


def _free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # like uvicorn: a just-closed port is fine
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    port = a.port
    if not _free(a.host, port):
        if _ours(a.host, port):
            url = f"http://localhost:{port}"
            print(f"The AlgoTrade dashboard is already running: {url}", flush=True)
            if not a.no_browser:
                webbrowser.open(url)
            return
        for p in range(port + 1, port + 20):
            if _free(a.host, p):
                print(f"Port {port} is used by another program; using {p} instead.", flush=True)
                port = p
                break
        else:
            raise SystemExit(f"Ports {port}-{port + 19} are all in use. Start with --port <number>.")
    import uvicorn

    url = f"http://localhost:{port}"
    print(f"AlgoTrade dashboard: {url}  (press Ctrl+C to stop)", flush=True)
    if not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("webapp.server:app", host=a.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
