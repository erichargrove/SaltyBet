"""Start SaltyBet: ``saltybet`` (or ``python -m saltybet_web``).

Starts the local server on 127.0.0.1 and opens the default browser.

Options:
  --port N        port to use (default 8765; if it is taken, a free one is used)
  --no-browser    do not open a browser (tests, headless runs)

Set SALTYBET_DATA_FILE to use a different data file.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from .app import APP_ID, GameSession, create_app

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def running_instance(port, data_file):
    """URL of a SaltyBet server on ``port`` using ``data_file``, or None."""
    url = f"http://{HOST}:{port}/"
    try:
        with urllib.request.urlopen(url + "api/health", timeout=1) as r:
            info = json.load(r)
    except (OSError, ValueError):
        return None
    if info.get("app") == APP_ID and info.get("data_file") == data_file:
        return url
    return None


def bind(port):
    """A listening socket on ``port``, or on any free port if it is taken."""
    for p in (port, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            # Allow a quick restart while old connections linger in
            # TIME_WAIT (on Windows this option would allow port stealing).
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, p))
        except OSError:
            sock.close()
            if p == 0:
                raise
            print(f"Port {port} is in use; picking a free port instead.")
            continue
        sock.listen(128)
        return sock
    raise AssertionError("unreachable")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="saltybet", description="Start SaltyBet in your browser.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"port to listen on (default {DEFAULT_PORT})")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the default browser")
    args = parser.parse_args(argv)

    session = GameSession()
    print(f"Data file: {session.data_file}")
    if session.lock_error:
        # Most likely this same app is already running: just show it.
        url = running_instance(args.port, session.data_file)
        if url:
            print(f"SaltyBet is already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        print(session.lock_error)
        print("Starting anyway so the page can tell you; it can retry once "
              "the other copy is closed.")

    try:
        sock = bind(args.port)
    except OSError as e:
        print(f"Could not start the server: {e}", file=sys.stderr)
        session.close()
        return 1
    url = f"http://{HOST}:{sock.getsockname()[1]}/"

    config = uvicorn.Config(create_app(session=session), log_level="warning")
    server = uvicorn.Server(config)

    def announce():
        while not server.started and not server.should_exit:
            time.sleep(0.05)
        if server.started:
            print(f"SaltyBet is running at {url}  (Ctrl+C to stop)")
            if not args.no_browser:
                webbrowser.open(url)

    threading.Thread(target=announce, daemon=True).start()
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass  # uvicorn re-raises Ctrl+C after shutting down cleanly
    finally:
        session.close()
    print("SaltyBet stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
