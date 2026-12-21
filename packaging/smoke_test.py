"""Smoke test a built SaltyBet:

    python packaging/smoke_test.py <executable> [--app SaltyBet.app]

Runs the real built program (not Python) on a temporary data file and
checks that it serves the page and its static files, saves a player,
opens the running copy on a second launch, stops with the Quit button's
request and releases the data file lock. Exits non-zero on failure.

It is started without a console (no stdout/stderr), as when the app is
double-clicked, so a crash on missing output streams shows up here; its
output then goes to saltybet.log next to the data file.

On macOS, --app also opens the app bundle the way Finder does (``open``,
through LaunchServices) and checks that the server comes up, saves to the
data file and stops with Quit.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 60  # seconds; a cold first start of a frozen app can be slow


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def request(url, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return r.status, raw


def api(url, method="GET", body=None):
    return json.loads(request(url, method, body)[1])


def _close_output():
    os.close(1)
    os.close(2)


def start(exe, port, env):
    """Start ``exe`` with no stdout/stderr, like a double-clicked app."""
    cmd = [str(exe), "--no-browser", "--port", str(port)]
    if sys.platform == "win32":
        # No redirection at all: passing any handle would make the others
        # inherit this console's, and the app would see a console.
        return subprocess.Popen(cmd, env=env, cwd=env["SMOKE_CWD"],
                                creationflags=subprocess.DETACHED_PROCESS)
    return subprocess.Popen(cmd, env=env, cwd=env["SMOKE_CWD"],
                            stdin=subprocess.DEVNULL, preexec_fn=_close_output)


def log_text(env):
    log = Path(env["SALTYBET_DATA_FILE"]).with_name("saltybet.log")
    try:
        return log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(no saltybet.log)"


def wait_ready(base, proc, env):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(
                f"exited early ({proc.returncode}):\n{log_text(env)}")
        try:
            health = api(base + "api/health")
            if health.get("app") == "saltybet":
                return health
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    raise AssertionError(f"server did not start in time:\n{log_text(env)}")


def quit_and_wait(base, proc):
    assert api(base + "api/quit", "POST") == {"stopping": True}
    try:
        code = proc.wait(TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise AssertionError("did not stop after Quit") from None
    assert code == 0, f"exit code {code}"


def open_app(app, port, data_file):
    """Open the .app bundle like a double-click: ``open`` hands it to
    LaunchServices, which starts it with launchd's environment (so the data
    file is passed with --env) and no terminal. ``-W`` makes ``open`` wait
    until the app quits; ``-n`` starts a new copy even if one is running."""
    return subprocess.Popen(
        ["open", "-n", "-W", "--env", f"SALTYBET_DATA_FILE={data_file}",
         str(app), "--args", "--no-browser", "--port", str(port)],
        stdin=subprocess.DEVNULL)


def check_app_bundle(app):
    tmp = Path(tempfile.mkdtemp(prefix="saltybet_smoke_app_"))
    data_file = tmp / "users.json"
    env = {"SALTYBET_DATA_FILE": str(data_file)}  # for log_text
    port = free_port()
    base = f"http://127.0.0.1:{port}/"
    proc = open_app(app, port, data_file)
    try:
        health = wait_ready(base, proc, env)
        assert health["ready"], health
        assert health["data_file"] == str(data_file), health
        api(base + "api/users", "POST", {"name": "Bundle"})
        assert "Bundle" in data_file.read_text(encoding="utf-8")
        print("ok: the .app opened with open(1) serves the page and saves")
        quit_and_wait(base, proc)
        try:
            api(base + "api/health")
        except OSError:
            pass
        else:
            raise AssertionError("the .app still answers after Quit")
        print("ok: the .app stops with Quit")
    finally:
        if proc.poll() is None:
            proc.kill()
        # open -W was killed or the app hung: make sure it is gone.
        subprocess.run(["pkill", "-f", str(app / "Contents" / "MacOS")],
                       check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    app = None
    if len(argv) == 4 and argv[2] == "--app":
        app = Path(argv[3]).resolve()
        argv = argv[:2]
    if len(argv) != 2:
        print(__doc__)
        return 2
    exe = Path(argv[1]).resolve()
    assert exe.is_file(), f"no such executable: {exe}"
    tmp = Path(tempfile.mkdtemp(prefix="saltybet_smoke_"))
    data_file = tmp / "users.json"
    # Run in the temp folder: a saltybet_users.json in the current folder
    # would be copied in as old data on first start.
    env = dict(os.environ, SALTYBET_DATA_FILE=str(data_file), SMOKE_CWD=str(tmp))
    port = free_port()
    base = f"http://127.0.0.1:{port}/"
    procs = []
    try:
        proc = start(exe, port, env)
        procs.append(proc)
        health = wait_ready(base, proc, env)
        assert health["ready"], health
        assert health["data_file"] == str(data_file), health
        print(f"started: SaltyBet {health['version']} on port {port}")

        status, page = request(base)
        assert status == 200 and b"/static/app.js" in page, "index page"
        for name in ("app.js", "style.css", "themes.css"):
            status, _ = request(base + "static/" + name)
            assert status == 200, name
        print("ok: page and static files are bundled")

        state = api(base + "api/state")
        assert state["status"]["can_quit"], "Quit button not offered"
        api(base + "api/users", "POST", {"name": "Smoke"})
        assert "Smoke" in [u["name"] for u in api(base + "api/users")]
        assert "Smoke" in data_file.read_text(encoding="utf-8")
        print("ok: a player is saved to the data file")

        second = start(exe, port, env)
        procs.append(second)
        assert second.wait(TIMEOUT) == 0, log_text(env)
        assert "already running" in log_text(env), log_text(env)
        print("ok: a second launch exits and leaves the running copy alone")

        quit_and_wait(base, proc)
        print("ok: Quit stops the server")

        # The lock was released: a new copy opens the data file normally.
        port = free_port()
        base = f"http://127.0.0.1:{port}/"
        proc = start(exe, port, env)
        procs.append(proc)
        health = wait_ready(base, proc, env)
        assert health["ready"], f"data file still locked: {health}"
        assert "Smoke" in [u["name"] for u in api(base + "api/users")]
        quit_and_wait(base, proc)
        print("ok: the lock is released and the data is kept")

        assert "SaltyBet stopped." in log_text(env), log_text(env)
        print("ok: with no console, output goes to saltybet.log")
        if app is not None:
            check_app_bundle(app)
        print("SMOKE TEST PASSED")
        return 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
