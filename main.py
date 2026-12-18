"""
Starts the FastAPI server: website and mobile app API. The speed is read from the radar gun.
"""

import sys
import os
import tempfile
import argparse
from typing import Optional

os.environ["MPLCONFIGDIR"] = tempfile.gettempdir()

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(CURRENT_DIR, "backend")

if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


def _load_env_file():
    """Reads KEY=VALUE lines from .env next to main.py; real environment variables win."""
    path = os.path.join(CURRENT_DIR, ".env")
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def run_server(host: Optional[str] = None, port: Optional[int] = None, reload: bool = False):
    """Starts the FastAPI Web and WebSocket server."""
    import uvicorn
    server_host = host or os.getenv("HOST", "0.0.0.0")
    server_port = port if port is not None else int(os.getenv("PORT", "8000"))
    display_host = "127.0.0.1" if server_host in ("0.0.0.0", "::") else server_host
    print("=" * 70)
    print("STARTING CRICKET BOWLING SPEED ANALYZER SERVER")
    print(f"Server URL:     http://{display_host}:{server_port}/")
    print(f"API Docs:       http://{display_host}:{server_port}/docs")
    print(f"Healthcheck:    http://{display_host}:{server_port}/health")
    print(f"(Listening on {server_host}:{server_port})")
    print("=" * 70)
    uvicorn.run("backend.app:app", host=server_host, port=server_port, reload=reload)


def main():
    parser = argparse.ArgumentParser(description="Radar Gun Speed server")
    parser.add_argument("command", nargs="?", choices=["server"], help="Start the web server (the default)")
    parser.add_argument("--server", action="store_true", help="Same as the server command")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Host interface (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development")
    args = parser.parse_args()
    _load_env_file()
    run_server(host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
