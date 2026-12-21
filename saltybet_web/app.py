"""FastAPI service over the SaltyBet backend, plus the static web UI.

All game rules live in SaltyBet.py; this module only translates HTTP to
backend calls and the backend state to JSON. One ``GameSession`` holds the
single SaltyBet instance (and with it the data file lock) for as long as the
server runs.
"""

from __future__ import annotations

import threading
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import SaltyBet as backend
from SaltyBet import (MATCH_TYPES, MAX_BALANCE, MAX_HISTORY_PAGE,
                      MAX_NAME_LENGTH, AlreadyRunningError,
                      LockUnavailableError, SaltyBet, SaltyBetError)

from . import __version__

STATIC_DIR = Path(__file__).resolve().parent / "static"
APP_ID = "saltybet"
LOCAL_HOSTS = ("127.0.0.1", "localhost")

# Sent with every response: no other page may show SaltyBet in a frame,
# so it can't be tricked into clicking "Delete" or "Start over".
# Shown with the leaderboard: net profit is worked out from the match
# history, which only exists from the version that added it.
NET_PROFIT_NOTE = ("Net profit only counts matches recorded since match "
                   "history started. WrestleBucks, wins, losses and win rate "
                   "are all time.")

SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
}


class NotReadyError(Exception):
    """The game could not be opened (e.g. another copy holds the lock)."""


def refill_dicts(refills):
    return [{"user": name, "amount": amount, "balance": balance}
            for name, amount, balance in refills]


class GameSession:
    """Owns the one SaltyBet instance and what the UI must be told about it.

    If the data file lock is held by another copy, the server still starts
    so the page can say so; ``retry()`` tries again.
    """

    def __init__(self, data_file=None, factory=SaltyBet):
        self.lock = threading.RLock()
        self._data_file = data_file
        self._factory = factory
        self.game = None
        self.lock_error = None
        self.startup_error = None
        self.lock_unavailable = False
        self.migrated_from = None
        self.startup_refills = []
        self.last_result = None
        # Set by the launcher: stops the server (the page's Quit button).
        self.on_quit = None
        self.open()

    @property
    def data_file(self):
        if self.game is not None:
            return self.game.data_file
        return str(self._data_file or backend.default_data_file())

    def open(self):
        """Open the data file. Returns True if the game is ready."""
        with self.lock:
            if self.game is not None:
                return True
            self.lock_error = self.startup_error = None
            self.lock_unavailable = False
            try:
                game = self._factory(data_file=self._data_file)
            except AlreadyRunningError as e:
                self.lock_error = str(e)
                return False
            except LockUnavailableError as e:
                # Not opened at all, so nothing can be saved unlocked.
                self.startup_error = str(e)
                self.lock_unavailable = True
                return False
            except Exception as e:  # noqa: BLE001 - shown in the UI
                traceback.print_exc()
                self.startup_error = f"{type(e).__name__}: {e}"
                return False
            self.game = game
            self.migrated_from = game.migrated_from
            # Users left broke by an older version get their hand-out now.
            refills, _saved = game.startup_refill()
            self.startup_refills = refill_dicts(refills)
            return True

    def retry(self):
        return self.open()

    def close(self):
        """Call off open bets (no money was taken) and release the lock.

        Not logged as a no contest: the match just never finished. Matches
        the history doesn't have yet (an earlier save failed) are written
        first; a failure is logged and never stops the close.
        """
        with self.lock:
            if self.game is not None:
                try:
                    self.game.save_history_before_close()
                except Exception:  # noqa: BLE001 - closing must go on
                    traceback.print_exc()
                self.game.cancel_match(record=False)
                self.game.close()
                self.game = None

    def require_game(self):
        if self.game is None:
            raise NotReadyError(
                self.lock_error or self.startup_error
                or "The data file is not open.")
        return self.game

    # ----------------------------------------------------------- snapshot

    def status(self):
        g = self.game
        return {
            "ready": g is not None,
            "data_file": self.data_file,
            "lock_error": self.lock_error,
            "startup_error": self.startup_error,
            "lock_unavailable": self.lock_unavailable,
            "load_failed": bool(g and g.load_failed),
            "load_error": g.load_error if g else None,
            "corrupt_backup": g.corrupt_backup if g else None,
            "can_start_over": bool(g and g.can_start_over()),
            "saving_enabled": bool(g and not g.load_failed),
            # Why adding players, matches, bets and edits are refused.
            "play_blocked": g.play_blocked() if g else None,
            "last_save_error": g.last_save_error if g else None,
            "migrated_from": self.migrated_from,
            "startup_refills": self.startup_refills,
            "history": g.history.status() if g else None,
            "can_quit": self.on_quit is not None,
        }

    def snapshot(self):
        g = self.game
        users = []
        match = None
        if g is not None:
            for name, user in g.users.items():
                stats = user.get_stats()
                bet = g.bets.get(name)
                users.append({
                    **stats,
                    "win_rate": round(stats["win_rate"], 1),
                    "bet": dict(bet) if bet else None,
                    "stakes": g.quick_stakes(name),
                    "delete_blocked": g.can_delete_user(name),
                    "balance_blocked": g.can_set_balance(name),
                })
            if g.current_match:
                match = {
                    "type": g.current_match["type"],
                    "wrestlers": list(g.current_match["wrestlers"]),
                    "bets": len(g.bets),
                    "pot": sum(b["amount"] for b in g.bets.values()),
                }
        return {
            "app": APP_ID,
            "version": __version__,
            "status": self.status(),
            "match_types": MATCH_TYPES,
            "max_name_length": MAX_NAME_LENGTH,
            "max_balance": MAX_BALANCE,
            "users": users,
            "match": match,
            "last_result": self.last_result,
        }


# ----------------------------------------------------------------- requests

class NewUser(BaseModel):
    name: str


class MatchSetup(BaseModel):
    type: str
    wrestlers: list[str]


class Bet(BaseModel):
    wrestler: str
    amount: int = Field(strict=True)


class Balance(BaseModel):
    amount: int = Field(strict=True)


class Winner(BaseModel):
    winner: str


class StartOver(BaseModel):
    confirm: bool = False


# Longest history filter value accepted (generous: old files may hold long
# names, but a filter needs no more than this to find them).
MAX_FILTER_LENGTH = 1000


def filter_name(value, what):
    """A history filter name, stripped, or None for no filter.

    Not checked like a new name: the history holds names (from older data
    files and versions) that clean_name refuses, and every one of them
    must be usable as a filter.
    """
    if value is None or not value.strip():
        return None
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise SaltyBetError(f"The {what} filter is not valid text.") from None
    return value.strip()


# ---------------------------------------------------------------------- app

def create_app(session: GameSession | None = None, data_file=None,
               allowed_hosts=LOCAL_HOSTS, on_quit=None) -> FastAPI:
    """Build the app. ``session`` defaults to a new GameSession on
    ``data_file`` (None: the backend's default location). ``on_quit`` is
    called (with no arguments) when the page asks the server to stop;
    without it the Quit button is not offered."""
    owns_session = session is None
    if session is None:
        session = GameSession(data_file=data_file)
    if on_quit is not None:
        session.on_quit = on_quit

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            if owns_session:
                session.close()

    app = FastAPI(title="SaltyBet", version=__version__, lifespan=lifespan)
    app.state.session = session
    hosts = set(allowed_hosts)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Refuse other host names (DNS rebinding) and cross-site writes from
        # other web pages: this server is only for this computer's browser.
        response = await local_checks(request, call_next)
        response.headers.update(SECURITY_HEADERS)
        return response

    async def local_checks(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0]
        if host.strip("[]") not in hosts:
            return JSONResponse({"detail": "Unknown host."}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Cross-site request refused."},
                                    status_code=403)
        return await call_next(request)

    @app.exception_handler(SaltyBetError)
    async def _rejected(_request, exc: SaltyBetError):
        with session.lock:
            snap = session.snapshot()
        return JSONResponse({"detail": str(exc), "state": snap},
                            status_code=400)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request, exc: RequestValidationError):
        fields = {str(e["loc"][-1]) for e in exc.errors() if e.get("loc")}
        if "amount" in fields:
            detail = "Please enter a valid whole number!"
        else:
            detail = "Invalid request: " + "; ".join(
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
                for e in exc.errors())
        return JSONResponse({"detail": detail}, status_code=400)

    @app.exception_handler(NotReadyError)
    async def _not_ready(_request, exc: NotReadyError):
        with session.lock:
            snap = session.snapshot()
        return JSONResponse({"detail": str(exc), "state": snap},
                            status_code=503)

    @app.exception_handler(Exception)
    async def _unexpected(_request, exc: Exception):
        # Runs outside local_only (Starlette's outermost error middleware),
        # so the security headers are added here too.
        traceback.print_exception(type(exc), exc, exc.__traceback__)
        return JSONResponse(
            {"detail": f"Something went wrong: {type(exc).__name__}: {exc}. "
                       "The details were printed in the terminal."},
            status_code=500, headers=SECURITY_HEADERS)

    def reply(saved=None, **extra):
        out = {"state": session.snapshot(), "saved": saved}
        if saved is False:
            out["save_error"] = session.game.last_save_error
        g = session.game
        if saved and g is not None and g.last_history_saved is not None:
            # This save also wrote matches that were waiting for it to the
            # history (see SaltyBet._flush_pending_history).
            out["history_saved"] = g.last_history_saved
            if g.last_history_saved is False:
                out["history_error"] = g.history.last_save_error
        out.update(extra)
        return out

    def history_reply(saved, g):
        # The users file was saved (or not) on its own; this only says
        # whether the match made it into the history file.
        extra = {"history_saved": g.last_history_saved}
        if g.last_history_saved is False:
            extra["history_error"] = g.history.last_save_error
        return reply(saved, **extra)

    # ------------------------------------------------------------ status

    @app.get("/api/health")
    def health():
        return {"app": APP_ID, "version": __version__,
                "data_file": session.data_file, "ready": session.game is not None}

    @app.post("/api/quit")
    def quit_app():
        # Only stops the server: the launcher then closes the session (open
        # bets are called off, no money was taken) and releases the lock.
        if session.on_quit is None:
            return JSONResponse(
                {"detail": "This copy of SaltyBet can't be stopped from the "
                           "page. Stop it where it was started (Ctrl+C)."},
                status_code=409)
        session.on_quit()
        return {"stopping": True}

    @app.get("/api/state")
    def state():
        with session.lock:
            return session.snapshot()

    @app.post("/api/session/retry")
    def retry():
        with session.lock:
            session.retry()
            return reply()

    @app.post("/api/session/start-over")
    def start_over(body: StartOver):
        with session.lock:
            g = session.require_game()
            if not body.confirm:
                raise SaltyBetError("Confirm that you want to start over.")
            g.start_over()
            return reply()

    # ------------------------------------------------------------- users

    @app.get("/api/users")
    def users():
        with session.lock:
            session.require_game()
            return session.snapshot()["users"]

    @app.post("/api/users")
    def add_user(body: NewUser):
        with session.lock:
            name, saved = session.require_game().add_user(body.name)
            return reply(saved, name=name)

    @app.delete("/api/users/{name:path}")
    def delete_user(name: str):
        with session.lock:
            saved = session.require_game().delete_user(name)
            return reply(saved, name=name)

    @app.put("/api/balances/{name:path}")
    def set_balance(name: str, body: Balance):
        with session.lock:
            saved = session.require_game().set_balance(name, body.amount)
            return reply(saved, name=name)

    # ----------------------------------------------------- match and bets

    @app.post("/api/match")
    def setup_match(body: MatchSetup):
        with session.lock:
            session.require_game().setup_match(body.type, body.wrestlers)
            return reply()

    @app.put("/api/bets/{name:path}")
    def place_bet(name: str, body: Bet):
        with session.lock:
            session.require_game().place_bet(name, body.wrestler, body.amount,
                                             replace=True)
            return reply()

    @app.delete("/api/bets/{name:path}")
    def withdraw_bet(name: str):
        with session.lock:
            session.require_game().withdraw_bet(name)
            return reply()

    @app.post("/api/match/resolve")
    def resolve(body: Winner):
        with session.lock:
            g = session.require_game()
            match = dict(g.current_match or {})
            outcome = g.resolve_match(body.winner)
            session.last_result = {
                "kind": "resolved",
                "match": match,
                "winner": outcome["winner"],
                "results": outcome["results"],
                "refills": refill_dicts(outcome["refills"]),
            }
            return history_reply(outcome["saved"], g)

    @app.post("/api/match/cancel")
    def cancel():
        with session.lock:
            g = session.require_game()
            if not g.current_match:
                raise SaltyBetError("No match is currently set up!")
            match = dict(g.current_match)
            cancelled = g.cancel_match()
            session.last_result = {"kind": "cancelled", "match": match,
                                   "bets": len(cancelled)}
            return history_reply(None, g)

    # ------------------------------------------ leaderboard and history

    @app.get("/api/leaderboard")
    def leaderboard(order: str = "wrestlebucks"):
        with session.lock:
            g = session.require_game()
            history = g.history.status()
            return {
                "order": order,
                "rows": g.leaderboard(order),
                "orders": list(g.LEADERBOARD_ORDERS),
                "net_profit_note": NET_PROFIT_NOTE,
                "net_profit_since": history["since"],
                "history": history,
            }

    @app.get("/api/history")
    def history(limit: int = Query(20, ge=1, le=MAX_HISTORY_PAGE),
                before: int | None = Query(None, ge=1),
                user: str | None = Query(None, max_length=MAX_FILTER_LENGTH),
                wrestler: str | None = Query(None,
                                             max_length=MAX_FILTER_LENGTH)):
        with session.lock:
            g = session.require_game()
            user = filter_name(user, "user")
            wrestler = filter_name(wrestler, "wrestler")
            page = g.history.page(limit=limit, before=before, user=user,
                                  wrestler=wrestler)
            return {
                **page,
                "filters": {"user": user, "wrestler": wrestler},
                "names": g.history.names(),
                # Who is still a player (others are shown as deleted).
                "players": list(g.users),
                "history": g.history.status(),
            }

    @app.post("/api/history/start-over")
    def history_start_over(body: StartOver):
        with session.lock:
            g = session.require_game()
            if not body.confirm:
                raise SaltyBetError("Confirm that you want to start a new "
                                    "match history.")
            saved = g.history.start_over()
            extra = {"history_saved": saved}
            if not saved:
                extra["history_error"] = g.history.last_save_error
            return reply(**extra)

    # ---------------------------------------------------------- frontend

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html",
                            headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
