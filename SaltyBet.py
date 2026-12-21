#!/usr/bin/env python3
"""
Salty Bet - A simple Python program for betting on fake wrestling matches.
Each user starts with $1000 (WrestleBucks) and can bet on wrestling matches.
"""

import json
import os
import random
import re
import shutil
import stat
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

DATA_FILE_NAME = "saltybet_users.json"


def _say(*args):
    """Print a message, replacing characters the console can't show.

    A Windows console often uses a code page such as cp1252, which has no
    emoji: printing a user named "Zoë 🥊" would raise UnicodeEncodeError
    and break whatever was being done (a save, a close).
    """
    stream = sys.stdout
    text = ' '.join(map(str, args))
    encoding = getattr(stream, 'encoding', None)
    if encoding:
        text = text.encode(encoding, 'replace').decode(encoding, 'replace')
    print(text)


# Number of wrestlers/teams in each match type.
MATCH_TYPES = {
    "One on One": 2,
    "Triple Threat": 3,
    "Fatal 4 Way": 4,
    "Five Way": 5,
    "Six Way": 6,
    "Seven Way": 7,
    "Eight Way": 8,
}

# Longest user name accepted.
MAX_NAME_LENGTH = 30

# Range of the random hand-out a broke user receives.
BANKRUPTCY_REFILL = (10, 1000)

# Largest balance that can be set by hand in edit mode.
MAX_BALANCE = 1_000_000_000


class SaltyBetError(Exception):
    """A user action was rejected; the message is meant for the user."""


class AlreadyRunningError(SaltyBetError):
    """Another SaltyBet instance is already using the same data file."""


class LockUnavailableError(SaltyBetError):
    """The data file lock could not be created, so it is not safe to run.

    Without the lock a second copy could open the same file and the two
    would overwrite each other's changes, so SaltyBet refuses to start.
    """


def default_data_file():
    """The one place user data lives, unless SALTYBET_DATA_FILE overrides it.

    - Windows: %APPDATA%\\SaltyBet\\saltybet_users.json
    - macOS:   ~/Library/Application Support/SaltyBet/saltybet_users.json
    - others:  $XDG_DATA_HOME/saltybet/saltybet_users.json
               (default ~/.local/share/saltybet/saltybet_users.json)
    """
    override = os.environ.get("SALTYBET_DATA_FILE")
    if override:
        return str(Path(override).expanduser())
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        directory = base / "SaltyBet"
    elif sys.platform == "darwin":
        directory = Path.home() / "Library" / "Application Support" / "SaltyBet"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
        directory = Path(base) / "saltybet"
    return str(directory / DATA_FILE_NAME)


def legacy_data_files():
    """Where older versions may have written the data file, most likely first."""
    script_dir = Path(__file__).resolve().parent
    return [
        script_dir / DATA_FILE_NAME,
        Path.cwd() / DATA_FILE_NAME,
        Path.home() / DATA_FILE_NAME,
        script_dir / "temp_saltybet_users.json",
    ]


class DataFileError(Exception):
    """The data file exists but could not be read or failed validation."""


# Unicode categories never allowed in a name: control characters (Cc),
# format characters such as zero-width spaces and bidi overrides (Cf),
# lone surrogates (Cs) and line/paragraph separators (Zl, Zp).
_FORBIDDEN_CATEGORIES = {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'}
_ZWJ = '\u200d'  # Allowed only inside emoji sequences, see name_problem.


def name_problem(name):
    """Why ``name`` is not usable text, or None if it is.

    Shared by every place a name comes in (players, wrestlers, the data
    file). A name must be a str that can be encoded as UTF-8 (no lone
    surrogates; those made every web response fail), and must not contain
    control or invisible format characters, which make look-alike names.
    The zero-width joiner is allowed between two non-ASCII characters only,
    because emoji such as family or flag sequences need it.
    """
    if not isinstance(name, str):
        return "Names must be text."
    try:
        name.encode('utf-8')
    except UnicodeEncodeError:
        return "Names can't contain broken (unpaired surrogate) characters."
    for i, ch in enumerate(name):
        if ch == _ZWJ:
            before = name[i - 1] if i > 0 else ''
            after = name[i + 1] if i + 1 < len(name) else ''
            if before > '\x7f' and after > '\x7f' and before != _ZWJ:
                continue
        if unicodedata.category(ch) in _FORBIDDEN_CATEGORIES:
            return ("Names can't contain control characters, line breaks or "
                    "invisible formatting characters.")
    return None


def clean_name(name, empty_message="Please enter a user name!"):
    """Normalize a name typed by a user, or raise SaltyBetError.

    Returns the name NFC-normalized (so the same visible text is always
    stored the same way) and stripped; both the typed and the returned
    name must pass name_problem, so what is stored is always valid. Raises SaltyBetError with
    ``empty_message`` if nothing is left, or the reason from name_problem.
    """
    if not isinstance(name, str):
        raise SaltyBetError(empty_message)
    problem = name_problem(name)
    if problem:
        raise SaltyBetError(problem)
    name = unicodedata.normalize('NFC', name).strip()
    if not name:
        raise SaltyBetError(empty_message)
    # Check the stored form too: stripping can leave a joiner with nothing
    # after it (e.g. 'é\u200d\u00a0' becomes 'é\u200d').
    problem = name_problem(name)
    if problem:
        raise SaltyBetError(problem)
    return name


def name_key(name):
    """The form two names are compared in: case and normalization folded."""
    return unicodedata.normalize('NFC', name.casefold())


def _current_umask():
    """The process umask (the mode bits new files don't get)."""
    try:
        with open('/proc/self/status', encoding='ascii') as f:
            for line in f:
                if line.startswith('Umask:'):
                    return int(line.split()[1], 8)
    except (OSError, ValueError):
        pass
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


def _is_count(value):
    """True for a non-negative int (bool is rejected even though it is an int)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_int(value):
    """True for an int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _write_json_atomic(path, data, new_file_mode=None):
    """Write ``data`` as JSON to ``path`` atomically, or raise.

    The JSON goes to a uniquely named temporary file in the same directory,
    is flushed and fsynced, then moved over the real file with os.replace,
    so an interrupted save never leaves a half-written file. The previous
    file is kept as ``<path>.bak`` (best effort). If ``path`` is a symlink,
    the file it points to is replaced and the link is kept; an existing
    file keeps its permissions, a new one gets ``new_file_mode`` (default:
    what the umask allows).
    """
    real = Path(os.path.realpath(path))
    tmp_path = None
    try:
        real.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = SaltyBet._make_temp_file(real)
        with open(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if real.exists():
            # Keep the file's permissions (mkstemp makes it 0600).
            shutil.copymode(real, tmp_path)
            try:
                shutil.copy2(real, real.with_name(real.name + '.bak'))
            except OSError:
                pass  # The backup is best effort; the save still is atomic.
        else:
            mode = new_file_mode
            if mode is None:
                mode = 0o666 & ~_current_umask()
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, real)
        SaltyBet._fsync_dir(real.parent)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise  # KeyboardInterrupt etc. too: the real file is untouched.


def _backup_corrupt(path):
    """Copy an unloadable file to ``<path>.corrupt-<timestamp>``.

    Returns the copy's path, or None if it could not be made.
    """
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backup = f"{path}.corrupt-{stamp}"
    n = 1
    while os.path.exists(backup):
        backup = f"{path}.corrupt-{stamp}-{n}"
        n += 1
    try:
        shutil.copy2(path, backup)
    except OSError as e:
        _say(f"Could not back up {path}: {e}")
        return None
    return backup


def _reject_duplicate_keys(pairs):
    """json object_pairs_hook: a repeated key makes the file invalid."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise DataFileError(f"Duplicate key {key!r}")
        obj[key] = value
    return obj


# ------------------------------------------------------------ match history

HISTORY_FILE_NAME = "saltybet_history.json"
HISTORY_VERSION = 1
# Lock file suffix for a match history (``<history file>.history-lock``).
# Different from the users file lock, so a data file called like another
# data file's history can still be locked as a data file.
HISTORY_LOCK_SUFFIX = '.history-lock'

# Most history entries one read returns.
MAX_HISTORY_PAGE = 100


def history_file_for(data_file):
    """Where the match history for ``data_file`` lives: next to it.

    For the usual ``saltybet_users.json`` it is ``saltybet_history.json`` in
    the same folder. A data file with another name (e.g. one picked with
    SALTYBET_DATA_FILE) gets ``<its name without .json>_history.json``, so
    two data files in one folder never share (and fight over) one history.
    The path is next to ``data_file`` as given: a symlinked data file's
    history is next to the link, not the file it points to.
    """
    path = Path(data_file)
    if path.name == DATA_FILE_NAME:
        return str(path.with_name(HISTORY_FILE_NAME))
    stem = path.name[:-5] if path.name.lower().endswith('.json') else path.name
    return str(path.with_name(f"{stem}_history.json"))


def _user_name_problem(name):
    """Why a user name in the history file is unusable, or None.

    The same rule the users file uses (User.from_dict): non-empty text that
    can be sent to the browser. Older data files may hold names that
    clean_name would now refuse, and their matches must still load.
    """
    if not isinstance(name, str) or not name.strip():
        return "must be a non-empty name"
    try:
        name.encode('utf-8')
    except UnicodeEncodeError:
        return "is not valid text (unpaired surrogate)"
    return None


# Never in a wrestler or match type name in the history: control
# characters and line breaks (Cc, Zl, Zp) and lone surrogates (Cs).
_HISTORY_NAME_FORBIDDEN = {'Cc', 'Cs', 'Zl', 'Zp'}


def _history_name_problem(name):
    """Why a wrestler or match type name in the history is unusable, or None.

    Looser than name_problem, because the first version with a history
    stored names it no longer accepts (such as 'é\u200d', a joiner left
    at the end by strip), and those matches must still load. Still
    refused: anything _user_name_problem refuses, control characters and
    line breaks, and names with nothing visible (only spaces and
    invisible format characters such as a zero-width space).
    """
    problem = _user_name_problem(name)
    if problem:
        return problem
    if any(unicodedata.category(ch) in _HISTORY_NAME_FORBIDDEN
           for ch in name):
        return "contains control characters or line breaks"
    if all(ch.isspace() or unicodedata.category(ch) == 'Cf' for ch in name):
        return "has no visible characters"
    return None


def _check_history_entry(entry, last_id):
    """Validate one history entry; raise DataFileError if it is malformed."""
    if not isinstance(entry, dict):
        raise DataFileError("A history entry is not an object")
    eid = entry.get('id')
    where = f"History entry {eid!r}"
    if not _is_int(eid) or eid <= last_id:
        raise DataFileError(f"{where}: id must be a whole number larger than "
                            f"the one before ({last_id})")
    expected = {'id', 'time', 'type', 'wrestlers', 'winner', 'cancelled',
                'bets'}
    if set(entry) != expected:
        raise DataFileError(f"{where}: fields must be exactly "
                            f"{', '.join(sorted(expected))}")
    if not isinstance(entry['time'], str) or not entry['time']:
        raise DataFileError(f"{where}: time must be text")
    if _history_name_problem(entry['type']):
        raise DataFileError(f"{where}: invalid match type")
    wrestlers = entry['wrestlers']
    if not isinstance(wrestlers, list) or len(wrestlers) < 2:
        raise DataFileError(f"{where}: needs at least two wrestlers")
    for w in wrestlers:
        if _history_name_problem(w):
            raise DataFileError(f"{where}: invalid wrestler name {w!r}")
    if len({name_key(w) for w in wrestlers}) != len(wrestlers):
        raise DataFileError(f"{where}: wrestler names repeat")
    cancelled = entry['cancelled']
    if not isinstance(cancelled, bool):
        raise DataFileError(f"{where}: cancelled must be true or false")
    winner = entry['winner']
    if cancelled:
        if winner is not None:
            raise DataFileError(f"{where}: a no contest has no winner")
    elif winner not in wrestlers:
        raise DataFileError(f"{where}: the winner is not in the match")
    bets = entry['bets']
    if not isinstance(bets, list):
        raise DataFileError(f"{where}: bets must be a list")
    seen = set()
    for bet in bets:
        if not isinstance(bet, dict) or set(bet) != {
                'user', 'wrestler', 'amount', 'payout', 'net'}:
            raise DataFileError(f"{where}: malformed bet")
        problem = _user_name_problem(bet['user'])
        if problem:
            raise DataFileError(f"{where}: bet user {bet['user']!r} {problem}")
        if bet['user'] in seen:
            raise DataFileError(f"{where}: {bet['user']!r} bet twice")
        seen.add(bet['user'])
        if bet['wrestler'] not in wrestlers:
            raise DataFileError(f"{where}: a bet is on a wrestler who is not "
                                f"in the match")
        if not _is_int(bet['amount']) or bet['amount'] <= 0:
            raise DataFileError(f"{where}: a stake must be a positive whole "
                                f"number")
        if not _is_count(bet['payout']) or not _is_int(bet['net']):
            raise DataFileError(f"{where}: payout and net must be whole "
                                f"numbers")


class MatchHistory:
    """The append-only log of finished matches, kept in its own file.

    Money never depends on it: the users file is saved first and on its
    own, and a history that can't be read or written only means matches
    are not logged (the UI says so). Same safety rules as the users file:
    atomic saves with a ``.bak``, symlinks and permissions kept, and an
    unloadable file is copied to ``.corrupt-<timestamp>`` and never
    overwritten until the user chooses to start a new history.

    The file holds ``{"version": 1, "matches": [entry, ...]}``, oldest
    first. Each entry: ``id`` (1, 2, 3, ... never reused), ``time`` (UTC,
    ISO 8601), ``type``, ``wrestlers``, ``winner`` (None for a no contest),
    ``cancelled`` and ``bets``: one ``{user, wrestler, amount, payout,
    net}`` per bet. A won bet pays out twice the stake (net +stake), a lost
    one nothing (net -stake), a called-off one gives the stake back
    (net 0). Balances and manual balance edits are not recorded.
    """

    def __init__(self, path, new_file_mode=None, load=True):
        self.path = str(path)
        self.new_file_mode = new_file_mode
        self.entries = []
        self.load_failed = False
        self.load_error = None
        self.corrupt_backup = None
        self.last_save_error = None
        # Set (with load_failed) when this session must not use the file
        # at all, e.g. another running SaltyBet holds its lock.
        self.disabled = False
        # True while matches in memory are not in the file yet.
        self.unsaved = False
        if load:
            self.load()

    @classmethod
    def unavailable(cls, path, reason):
        """A history that never reads or writes ``path`` this session.

        Matches are still kept in memory, but nothing is written and a new
        history can't be started; ``reason`` is shown to the user.
        """
        history = cls(path, load=False)
        history.load_failed = True
        history.disabled = True
        history.load_error = reason
        return history

    # ---------------------------------------------------------- loading

    @staticmethod
    def _parse(text):
        try:
            data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except (ValueError, RecursionError) as e:
            # JSONDecodeError is a ValueError; so is a number with too many
            # digits. Deep nesting raises RecursionError.
            detail = e if isinstance(e, json.JSONDecodeError) \
                else f"{type(e).__name__}: {e}"
            raise DataFileError(f"Invalid JSON: {detail}") from e
        if not isinstance(data, dict) or set(data) != {'version', 'matches'}:
            raise DataFileError('Top level must be an object with "version" '
                                'and "matches"')
        if data['version'] != HISTORY_VERSION:
            raise DataFileError(f"Unknown history version {data['version']!r}")
        if not isinstance(data['matches'], list):
            raise DataFileError('"matches" must be a list')
        last_id = 0
        for entry in data['matches']:
            _check_history_entry(entry, last_id)
            last_id = entry['id']
        return data['matches']

    def load(self):
        """Read the history file. A missing file is an empty history.

        Returns True if it loaded. If it exists but can't be read or is
        invalid, a ``.corrupt-<timestamp>`` copy is kept, ``load_failed``
        is set and the file is not written until ``start_over()``. Matches
        finished meanwhile are still kept in memory.
        """
        if not os.path.exists(self.path):
            return True
        text = None  # stays None if the file can't be read or decoded
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                text = f.read()
            entries = self._parse(text)
        except Exception as e:  # noqa: BLE001 - a bad history never blocks
            if self._is_users_file(text):
                self.load_failed = True
                self.disabled = True
                self.load_error = (
                    f"{self.path} is a SaltyBet users file, not a match "
                    f"history, so it is never read or written as one. Use "
                    f"a data file whose history file name is free.")
                _say(self.load_error)
                return False
            self.load_failed = True
            self.load_error = (str(e) if isinstance(
                e, (OSError, UnicodeDecodeError, DataFileError))
                else f"{type(e).__name__}: {e}")
            self.corrupt_backup = _backup_corrupt(self.path)
            _say(f"Could not load the match history {self.path}: {e}")
            return False
        self.entries = entries
        return True

    @staticmethod
    def _is_users_file(text):
        """True if ``text`` (which is no valid history) is a valid users file.

        A data file called ``x_history.json`` is where ``x.json`` keeps its
        history; it must never be replaced by one. False for None (the
        file could not be read).
        """
        if text is None:
            return False
        try:
            SaltyBet._parse_users(text)
        except Exception:  # noqa: BLE001 - not a users file either
            return False
        return True

    def can_start_over(self):
        """True if a new history may replace the unloadable file (a copy exists)."""
        return (self.load_failed and not self.disabled
                and self.corrupt_backup is not None)

    def start_over(self):
        """Replace an unloadable history file with a new one.

        Keeps the matches finished this session. Raises SaltyBetError if
        the file loaded fine or no copy of it could be made. Returns
        whether the new file was saved.
        """
        if not self.load_failed:
            raise SaltyBetError("The match history loaded fine; there is "
                                "nothing to start over from.")
        if self.disabled:
            raise SaltyBetError(f"The match history can't be used in this "
                                f"session: {self.load_error}")
        if self.corrupt_backup is None:
            raise SaltyBetError(
                "A backup copy of the match history could NOT be made, so "
                "starting a new one is not allowed: it would destroy the "
                "only copy. Close SaltyBet, copy the history file somewhere "
                "safe (or fix it), move it out of the way, then restart.")
        self.load_failed = False
        return self.save()

    # ----------------------------------------------------------- saving

    def save(self):
        """Write the whole history atomically. Returns True on success."""
        if self.disabled:
            self.last_save_error = (f"The match history is not written in "
                                    f"this session: {self.load_error}")
            return False
        if self.load_failed:
            self.last_save_error = (
                "The match history file could not be loaded, so it is not "
                "written (that would replace it). Start a new history to "
                "turn recording back on.")
            return False
        try:
            _write_json_atomic(self.path, {'version': HISTORY_VERSION,
                                           'matches': self.entries},
                               self.new_file_mode)
        except Exception as e:  # noqa: BLE001 - reported, never fatal
            self.last_save_error = (f"Could not save the match history to "
                                    f"{self.path}: {e}")
            _say(self.last_save_error)
            return False
        self.last_save_error = None
        self.unsaved = False
        return True

    def record(self, match, winner, bets, cancelled=False, when=None):
        """Append one finished match and save. Returns whether it was saved.

        ``match`` is ``{'type', 'wrestlers'}``, ``bets`` a list of
        ``{user, wrestler, amount, payout, net}``. The entry stays in
        memory even if the save fails, so the next save writes it.
        """
        self.add(match, winner, bets, cancelled=cancelled, when=when)
        return self.save()

    def add(self, match, winner, bets, cancelled=False, when=None):
        """Append one finished match in memory only (see record).

        Raises DataFileError (and adds nothing) if the entry would not pass
        the loader's checks: writing it would make the file unloadable.
        """
        last_id = self.entries[-1]['id'] if self.entries else 0
        try:
            stamp = when if when is not None else time.time()
            entry = {
                'id': last_id + 1,
                'time': time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                      time.gmtime(stamp)),
                'type': match['type'],
                'wrestlers': list(match['wrestlers']),
                'winner': None if cancelled else winner,
                'cancelled': bool(cancelled),
                'bets': [{k: b[k] for k in ('user', 'wrestler', 'amount',
                                            'payout', 'net')} for b in bets],
            }
            _check_history_entry(entry, last_id)
        except DataFileError:
            raise
        except Exception as e:  # noqa: BLE001 - malformed input
            raise DataFileError(f"Malformed match: {type(e).__name__}: "
                                f"{e}") from e
        self.entries.append(entry)
        self.unsaved = True

    # ---------------------------------------------------------- reading

    def page(self, limit=20, before=None, user=None, wrestler=None):
        """Matches newest first, ``limit`` at a time.

        ``before``: only matches with a smaller id (pass the previous
        page's ``next_before`` to get the next page). ``user`` /
        ``wrestler``: only matches that user bet on / that wrestler was in,
        names compared ignoring case and Unicode normalization.
        Returns ``{'matches': [...], 'next_before': id or None}``.
        """
        limit = max(1, min(int(limit), MAX_HISTORY_PAGE))
        user_k = name_key(user.strip()) if user else None
        wrestler_k = name_key(wrestler.strip()) if wrestler else None
        out = []
        next_before = None
        for entry in reversed(self.entries):
            if before is not None and entry['id'] >= before:
                continue
            if user_k is not None and not any(
                    name_key(b['user'].strip()) == user_k
                    for b in entry['bets']):
                continue
            if wrestler_k is not None and not any(
                    name_key(w.strip()) == wrestler_k
                    for w in entry['wrestlers']):
                continue
            if len(out) == limit:
                next_before = out[-1]['id']
                break
            out.append(entry)
        return {'matches': [json.loads(json.dumps(e)) for e in out],
                'next_before': next_before}

    def names(self):
        """Every user and wrestler name in the history (for the filters)."""
        users, wrestlers = {}, {}
        for entry in self.entries:
            for b in entry['bets']:
                users.setdefault(name_key(b['user']), b['user'])
            for w in entry['wrestlers']:
                wrestlers.setdefault(name_key(w), w)
        order = lambda d: sorted(d.values(), key=name_key)  # noqa: E731
        return {'users': order(users), 'wrestlers': order(wrestlers)}

    def net_profit(self):
        """Net WrestleBucks won or lost per user (keyed by name_key)."""
        totals = {}
        for entry in self.entries:
            for b in entry['bets']:
                k = name_key(b['user'])
                totals[k] = totals.get(k, 0) + b['net']
        return totals

    def since(self):
        """Time of the first recorded match, or None if there is none."""
        return self.entries[0]['time'] if self.entries else None

    def status(self):
        return {
            'file': self.path,
            'matches': len(self.entries),
            'since': self.since(),
            'load_failed': self.load_failed,
            'disabled': self.disabled,
            'load_error': self.load_error,
            'corrupt_backup': self.corrupt_backup,
            'can_start_over': self.can_start_over(),
            'last_save_error': self.last_save_error,
        }


class User:
    """Represents a user in the Salty Bet system."""

    def __init__(self, name):
        self.name = name
        self.wrestlebucks = 1000  # Starting amount
        self.wins = 0
        self.losses = 0

    def win_bet(self, amount):
        """Settle a winning bet of ``amount``.

        Stakes are not taken when a bet is placed, only when the match is
        resolved. A win pays out double the stake: the stake comes back plus
        the same amount again, so the balance goes up by ``amount``.
        Returns the payout (``2 * amount``).
        """
        self.wrestlebucks += amount
        self.wins += 1
        return amount * 2

    def lose_bet(self, amount):
        """Settle a losing bet: the stake is lost."""
        self.wrestlebucks -= amount
        self.losses += 1

    def get_stats(self):
        """Get user statistics."""
        total_games = self.wins + self.losses
        win_rate = (self.wins / total_games * 100) if total_games > 0 else 0
        return {
            'name': self.name,
            'wrestlebucks': self.wrestlebucks,
            'wins': self.wins,
            'losses': self.losses,
            'win_rate': win_rate
        }

    def to_dict(self):
        """Convert user data to dictionary for JSON serialization."""
        return {
            'name': self.name,
            'wrestlebucks': self.wrestlebucks,
            'wins': self.wins,
            'losses': self.losses
        }

    @classmethod
    def from_dict(cls, name, data):
        """Create a User from one saved record, validating every field.

        ``name`` is the JSON key and is the single source of truth for the
        user's name; the record's own ``name`` field must agree with it.
        Raises DataFileError if the record is malformed.
        """
        if not isinstance(name, str) or not name.strip():
            raise DataFileError(f"Invalid user name key: {name!r}")
        try:
            name.encode('utf-8')
        except UnicodeEncodeError:
            # Such a name can't be sent to the browser; loading it would
            # make every page load fail.
            raise DataFileError(
                f"User name {name!r} is not valid text (it contains an "
                f"unpaired surrogate character)") from None
        if not isinstance(data, dict):
            raise DataFileError(f"Record for {name!r} is not an object")
        missing = [k for k in ('name', 'wrestlebucks', 'wins', 'losses')
                   if k not in data]
        if missing:
            raise DataFileError(
                f"Record for {name!r} is missing: {', '.join(missing)}")
        if data['name'] != name:
            raise DataFileError(
                f"Record key {name!r} does not match its name field "
                f"{data['name']!r}")
        for field in ('wrestlebucks', 'wins', 'losses'):
            if not _is_count(data[field]):
                raise DataFileError(
                    f"Record for {name!r}: {field} must be a non-negative "
                    f"whole number, got {data[field]!r}")
        user = cls(name)
        user.wrestlebucks = data['wrestlebucks']
        user.wins = data['wins']
        user.losses = data['losses']
        return user


class SaltyBet:
    """Main Salty Bet application."""

    def __init__(self, data_file=None, rng=None, lock=True):
        self.users = {}
        # Open bets are kept only in memory and no money moves until the
        # match is resolved, so a save during a match (or closing the app)
        # never records a half-settled state.
        self.current_match = None  # {'type': str, 'wrestlers': [str]}
        self.bets = {}  # {user_name: {'wrestler': str, 'amount': int}}
        self.rng = rng or random.Random()

        # Set when the data file exists but could not be loaded. While it is
        # set, saving is refused so a bad load can never overwrite real data.
        self.load_failed = False
        self.load_error = None
        self.corrupt_backup = None
        self.last_save_error = None

        # Path an older data file was copied from on first start, if any.
        self.migrated_from = None
        # The match log (MatchHistory), opened next to the data file.
        self.history = None
        # Whether the last resolve/cancel was written to the history
        # (None: nothing was recorded).
        self.last_history_saved = None
        # Finished matches waiting for the users file to be saved: the
        # history only gets a match once the money it moved is on disk,
        # so the two files never disagree. Entries: record() kwargs.
        self._pending_history = []
        self._lock_files = []
        try:
            self._open(data_file, lock)
        except BaseException:
            self.close()
            raise

    def _open(self, data_file, lock):
        """Pick the data file, lock it, migrate old data and load it."""
        if data_file is None:
            self.data_file = default_data_file()
            if lock:
                # Lock the target before migrating, so two first starts at
                # once can't both migrate (and end up on different files).
                try:
                    self._acquire_lock()
                except LockUnavailableError:
                    old = self._legacy_fallback()
                    if old is None:
                        raise
                    # The target location can't even hold a lock file, so
                    # it can't hold the data either: use the old file.
                    _say(f"Can't use {self.data_file}; using {old} directly.")
                    self.data_file = str(old)
                    self._acquire_lock()
                else:
                    self._migrate_legacy_file()
            else:
                self._migrate_legacy_file()
        else:
            self.data_file = str(data_file)
            if lock:
                self._acquire_lock()
        if self._lock_files:
            # Also hold the data file's history lock: if another SaltyBet
            # uses this file as its match history, it would overwrite it.
            try:
                self._acquire_lock(
                    self.data_file, suffix=HISTORY_LOCK_SUFFIX,
                    busy_message=(
                        f"{self.data_file} is the match history of another "
                        f"running SaltyBet, so it can't be used as a data "
                        f"file now. Close that copy first, or pick another "
                        f"data file."))
            except LockUnavailableError as e:
                _say(f"Could not lock {self.data_file} against use as a "
                      f"match history: {e}")
            self._remove_stale_temp_files(self.data_file)
        self.load_users_from_file()
        self.history = self._open_history(lock)

    def _open_history(self, lock):
        """Lock and load the match history. Never raises.

        The history has its own lock (``<history file>.history-lock``; every
        instance also holds it for its own data file). Two data files can
        map to one history file (``saltybet.json`` and
        ``saltybet_users.json`` both use ``saltybet_history.json``), and a
        history name can be another data file (``x.json`` keeps its history
        in ``x_history.json``). If the lock is held, the file is a users
        file, or anything else goes wrong, the history is turned off for
        this session and the file is never written; betting and the users
        file are never affected.
        """
        path = self.history_file
        try:
            held = None
            if lock:
                try:
                    held = self._acquire_lock(
                        path, suffix=HISTORY_LOCK_SUFFIX,
                        busy_message=(
                            f"{path} is in use by another running SaltyBet "
                            f"(as its data file or match history), so this "
                            f"one does not record matches."))
                except SaltyBetError as e:
                    return MatchHistory.unavailable(path, str(e))
                self._remove_stale_temp_files(path)
            history = MatchHistory(path, new_file_mode=self._data_file_mode())
            if history.disabled and held is not None:
                # Not ours (a users file): let SaltyBet start on it.
                self._release_lock(held)
            return history
        except Exception as e:  # noqa: BLE001 - history never blocks startup
            _say(f"Could not open the match history {path}: {e}")
            return MatchHistory.unavailable(
                path, f"It could not be opened: {type(e).__name__}: {e}")

    @property
    def history_file(self):
        """The match history file that goes with this data file."""
        return history_file_for(self.data_file)

    def _data_file_mode(self):
        """The users file's permissions (a new history file gets the same)."""
        try:
            return stat.S_IMODE(os.stat(self.data_file).st_mode)
        except OSError:
            return None

    @property
    def _lock_file(self):
        """The main lock (on the data file this instance started with)."""
        return self._lock_files[0] if self._lock_files else None

    def _legacy_fallback(self):
        """The old file to use when the fixed location is unusable, or None."""
        if os.path.exists(self.data_file):
            return None
        for old in legacy_data_files():
            if old.is_file():
                return old
        return None

    @staticmethod
    def _temp_name_pattern(data_path):
        """Matches the temp files saves and migration create for data_path."""
        return re.compile(re.escape(data_path.name)
                          + r'(\.[A-Za-z0-9_]+)?\.tmp')

    @staticmethod
    def _make_temp_file(data_path):
        """Create a new, uniquely named temp file next to data_path.

        A unique name means two writers can never write to or move each
        other's temp file. Returns ``(fd, Path)``.
        """
        fd, tmp = tempfile.mkstemp(dir=data_path.parent,
                                   prefix=data_path.name + '.', suffix='.tmp')
        return fd, Path(tmp)

    def _remove_stale_temp_files(self, path):
        """Delete temp files left by a killed save or migration of ``path``.

        Only called while holding ``path``'s lock: every writer holds it, so
        any temp file that exists now belongs to nobody. Temp files never
        hold the only copy of anything; files are replaced atomically.
        """
        data_path = Path(os.path.realpath(path))
        pattern = self._temp_name_pattern(data_path)
        try:
            names = os.listdir(data_path.parent)
        except OSError:
            return
        for name in names:
            if pattern.fullmatch(name):
                try:
                    os.unlink(data_path.parent / name)
                except OSError:
                    pass

    def _migrate_legacy_file(self):
        """On first start, copy data written by an older version.

        Older versions picked the first *writable* directory, so the data
        could be in the script dir, the cwd or the home dir. If the fixed
        location has no data yet, copy the first existing old file there
        (the old file is left in place). If the copy fails, keep using the
        old file rather than silently starting fresh.

        Runs while holding the lock on the target, so only one instance can
        migrate. The copy goes to a uniquely named temp file, is fsynced and
        only then moved onto the data file with os.replace, so an
        interrupted copy never leaves a partial data file (which would make
        the exists() check skip migration on every later start).
        """
        if os.path.exists(self.data_file):
            return
        data_path = Path(os.path.realpath(self.data_file))
        for old in legacy_data_files():
            if not old.is_file():
                continue
            tmp_path = None
            try:
                data_path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_path = self._make_temp_file(data_path)
                os.close(fd)
                shutil.copy2(old, tmp_path)
                with open(tmp_path, 'r+b') as f:
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, data_path)
                self._fsync_dir(data_path.parent)
            except BaseException as e:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                if not isinstance(e, Exception):
                    raise  # KeyboardInterrupt etc.: retried on next start.
                if os.path.exists(self.data_file):
                    # Someone else's copy finished: that is the data now.
                    _say(f"Could not copy {old} to {self.data_file}: {e}. "
                          f"It exists now, so it is used.")
                    return
                _say(f"Could not copy {old} to {self.data_file}: {e}. "
                      f"Using {old} directly.")
                self.data_file = str(old)
                if self._lock_files:
                    # Also lock the old file, so nothing else can use it
                    # unlocked while this instance does.
                    self._acquire_lock()
                return
            self.migrated_from = str(old)
            _say(f"Copied existing user data from {old} to {self.data_file}")
            return

    def _acquire_lock(self, path=None, suffix='.lock', busy_message=None):
        """Hold an exclusive lock on <path><suffix> for this session.

        ``path`` defaults to the data file. Returns the open lock file.
        A held lock raises AlreadyRunningError (with ``busy_message``).

        Two running instances would each overwrite the other's changes, so
        a second instance on the same data file is refused. The OS drops the
        lock when the process exits, even after a crash.

        Never runs unlocked: if the lock file can't be opened (for example
        it was made read-only), its permissions are repaired; if it still
        can't be opened, LockUnavailableError is raised.
        """
        path = self.data_file if path is None else path
        lock_path = f"{path}{suffix}"
        f = self._open_lock_file(lock_path)
        try:
            if fcntl:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            raise AlreadyRunningError(busy_message or (
                f"SaltyBet is already running with the data file "
                f"{path}. Close the other copy first.")) from None
        self._lock_files.append(f)
        return f

    def _release_lock(self, f):
        """Release one lock taken by _acquire_lock."""
        self._lock_files.remove(f)
        self._unlock(f)

    @staticmethod
    def _unlock(f):
        try:
            if fcntl:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        f.close()

    @staticmethod
    def _open_lock_file(lock_path):
        """Open (creating if needed) the lock file, or raise LockUnavailableError.

        The lock file is never deleted and recreated: another copy may hold
        a lock on the existing file, and a new file would not conflict with
        it. A lock file without write permission gets it back with chmod
        (same file); failing that, on POSIX a read-only handle is enough to
        lock it.
        """
        try:
            Path(lock_path).parent.mkdir(parents=True, exist_ok=True)
            return open(lock_path, 'a+')
        except OSError as e:
            first_error = e
        if os.path.exists(lock_path):
            try:
                mode = stat.S_IMODE(os.stat(lock_path).st_mode)
                os.chmod(lock_path, mode | stat.S_IRUSR | stat.S_IWUSR)
                return open(lock_path, 'a+')
            except OSError:
                pass
            if fcntl:
                try:
                    return open(lock_path, 'r')
                except OSError:
                    pass
        raise LockUnavailableError(
            f"Could not create the lock file {lock_path}: {first_error}. "
            f"SaltyBet uses it to make sure only one copy uses the data file "
            f"at a time, so it won't run without it. Check that the folder "
            f"and the lock file can be written to, then try again.")

    def close(self):
        """Release the data file lock(s). Safe to call more than once."""
        files, self._lock_files = self._lock_files, []
        for f in reversed(files):
            self._unlock(f)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def save_users_to_file(self):
        """Save all users to the data file atomically.

        The data is written to a temporary file in the same directory,
        flushed and fsynced, then moved over the real file with os.replace,
        so an interrupted save can never leave a half-written data file.
        The previous file is kept as ``<data_file>.bak``.

        Returns True on success. On failure returns False and sets
        ``self.last_save_error``. A successful save also writes matches
        waiting for it to the history; ``last_history_saved`` says how
        that went (None: nothing was waiting).
        """
        self.last_history_saved = None
        if self.load_failed:
            self.last_save_error = (
                "Saving is disabled because the data file could not be "
                "loaded. Confirm the reset first.")
            return False

        users_data = {name: user.to_dict() for name, user in self.users.items()}
        try:
            _write_json_atomic(self.data_file, users_data)
        except Exception as e:
            self.last_save_error = f"Could not save to {self.data_file}: {e}"
            _say(self.last_save_error)
            return False

        self.last_save_error = None
        _say(f"User data saved to {self.data_file}")
        self._flush_pending_history()
        return True

    def save_history_before_close(self):
        """Retry writing matches the history doesn't have yet. Never raises.

        Called before closing: matches whose history save failed earlier
        (``history.unsaved``) or that are still waiting in
        ``_pending_history`` would otherwise be lost. Pending matches wait
        for their money to be saved, so the users file is saved first (it
        holds that money in memory). Returns None if nothing was waiting,
        else whether everything was written; failures are printed.
        """
        try:
            if self.load_failed or self.history is None:
                # Nothing can be saved; the waiting matches never happened.
                return None
            if self._pending_history:
                if not self.save_users_to_file():
                    _say("Closing: matches waiting for the data file were "
                          "not saved to the match history.")
                    # Older matches whose money is saved still go in. Not
                    # _flush_pending_history: it would also write the
                    # waiting matches, whose money is not on disk.
                    if self.history.unsaved and not self.history.load_failed:
                        self.history.save()
                    return False
                saved = self.last_history_saved
            else:
                saved = self._flush_pending_history()
            if saved is False:
                _say("Closing: some matches could not be saved to the "
                      "match history.")
            return saved
        except Exception as e:  # noqa: BLE001 - closing must go on
            _say(f"Closing: could not save the match history: "
                  f"{type(e).__name__}: {e}")
            return False

    def _flush_pending_history(self):
        """Write matches whose money is now saved to the history.

        Also retries a history save that failed before (matches in memory
        but not in the file), so they are not lost if SaltyBet closes
        before the next match. Returns None if nothing was waiting, else
        whether the history save worked. Never raises: money never depends
        on the history.
        """
        retry = self.history.unsaved and not self.history.load_failed
        if not self._pending_history and not retry:
            return None
        error = None
        # A match leaves the queue only once it is in the history, so one
        # that can't be added for now (and every one after it) waits for
        # the next save instead of being dropped. One the history can
        # never hold (it fails the loader's checks) is logged and skipped,
        # so it can't block the others for good.
        while self._pending_history:
            try:
                self.history.add(**self._pending_history[0])
            except DataFileError as e:
                bad = self._pending_history.pop(0)
                error = error or e
                _say(f"Skipped a match the history can't hold ({e}): "
                      f"{bad!r}")
                continue
            except Exception as e:  # noqa: BLE001 - logged, settling goes on
                error = e
                break
            self._pending_history.pop(0)
        try:
            saved = self.history.save()
        except Exception as e:  # noqa: BLE001 - logged, settling goes on
            error = error or e
            saved = False
        if error is not None:
            self.history.last_save_error = (
                f"Could not record the match in the history: "
                f"{type(error).__name__}: {error}")
            _say(self.history.last_save_error)
            saved = False
        self.last_history_saved = saved
        return saved

    @staticmethod
    def _fsync_dir(directory):
        """Persist a rename on POSIX; a no-op where directories can't be opened."""
        try:
            fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    @staticmethod
    def _parse_users(text):
        """Parse and validate the data file contents. All or nothing."""
        try:
            data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except (ValueError, RecursionError) as e:
            # JSONDecodeError is a ValueError; so is a number with too many
            # digits. Deep nesting raises RecursionError.
            detail = e if isinstance(e, json.JSONDecodeError) \
                else f"{type(e).__name__}: {e}"
            raise DataFileError(f"Invalid JSON: {detail}") from e
        if not isinstance(data, dict):
            raise DataFileError(
                f"Top level must be an object, got {type(data).__name__}")
        return {name: User.from_dict(name, record)
                for name, record in data.items()}

    def load_users_from_file(self):
        """Load users from the data file.

        Loading is all or nothing: the file is parsed and every record is
        validated before ``self.users`` is replaced. If the file exists but
        is unreadable or invalid, a copy is kept as
        ``<data_file>.corrupt-<timestamp>``, ``self.load_failed`` is set and
        saving is blocked until ``acknowledge_load_failure()`` is called.
        Returns True if the file was loaded (or did not exist).
        """
        if not os.path.exists(self.data_file):
            _say(f"No existing user data found at {self.data_file}. "
                  "Starting fresh!")
            return True

        try:
            with open(self.data_file, 'r', encoding='utf-8') as f:
                text = f.read()
            users = self._parse_users(text)
        except (OSError, UnicodeDecodeError, DataFileError) as e:
            self.load_failed = True
            self.load_error = str(e)
            self.corrupt_backup = self._backup_corrupt_file()
            _say(f"Could not load {self.data_file}: {e}")
            return False

        self.users = users
        _say(f"Loaded {len(self.users)} users from {self.data_file}")
        return True

    def _backup_corrupt_file(self):
        """Copy the unloadable data file aside. Returns the copy's path or None."""
        return _backup_corrupt(self.data_file)

    def acknowledge_load_failure(self):
        """User confirmed: start over with an empty user list and allow saves."""
        self.users = {}
        self.load_failed = False
        # Their money was never saved, so their matches never happened.
        self._pending_history = []

    def play_blocked(self):
        """Why nothing may be played or changed right now, or None.

        While the users file could not be loaded nothing can be saved, so
        new players, matches, bets, results and edits would all be lost
        (and their matches would be in the history with money that never
        existed). Everything that changes users or money is refused until
        the user starts over (acknowledge_load_failure).
        """
        if not self.load_failed:
            return None
        reason = ("Your user data could not be loaded and saving is "
                  "disabled, so nothing can be played or changed.")
        if self.can_start_over():
            return (f"{reason} Start over, or close SaltyBet, fix the data "
                    f"file and restart.")
        return (f"{reason} Close SaltyBet, fix the data file or move it out "
                f"of the way, then restart.")

    def _require_playable(self):
        """Raise SaltyBetError while play_blocked() gives a reason."""
        reason = self.play_blocked()
        if reason is not None:
            raise SaltyBetError(reason)

    def can_start_over(self):
        """True if "start over" may be offered after a failed load.

        Only when a copy of the unloadable file was made: without one, the
        next save would destroy the only copy of the data.
        """
        return self.load_failed and self.corrupt_backup is not None

    def start_over(self):
        """Start over after a failed load, refusing when it is not safe.

        Raises SaltyBetError if nothing failed to load or no backup copy of
        the unloadable file could be made.
        """
        if not self.load_failed:
            raise SaltyBetError("The data file loaded fine; there is nothing "
                                "to start over from.")
        if self.corrupt_backup is None:
            raise SaltyBetError(
                "A backup copy of the data file could NOT be made, so "
                "starting over is not allowed: it would destroy the only "
                "copy. Close SaltyBet, copy the data file somewhere safe "
                "(or fix it), move it out of the way, then restart.")
        self.acknowledge_load_failure()

    def get_data_file_location(self):
        """Get the current data file location."""
        return self.data_file

    def add_user(self, name):
        """Add a new user with 1000 WrestleBucks and save.

        The name is NFC-normalized and stripped; it must be non-empty, valid
        text (see name_problem), at most MAX_NAME_LENGTH characters, and
        differ from every existing name ignoring case.
        Returns ``(name, saved)``: the stored name and whether the save
        worked (see ``last_save_error``). Raises SaltyBetError if the name
        is rejected, or while the users file could not be loaded (see
        play_blocked); nothing is saved then.
        """
        self._require_playable()
        name = clean_name(name)
        if len(name) > MAX_NAME_LENGTH:
            raise SaltyBetError(
                f"User names can be at most {MAX_NAME_LENGTH} characters!")
        folded = name_key(name)
        for existing in self.users:
            if name_key(existing) == folded:
                raise SaltyBetError(f"User '{existing}' already exists!")

        self.users[name] = User(name)
        _say(f"User '{name}' added with 1000 WrestleBucks!")
        return name, self.save_users_to_file()

    def can_delete_user(self, name):
        """Why ``name`` can't be deleted right now, or None if it can.

        The single place for the rules delete_user enforces, so the UI can
        refuse before asking for confirmation.
        """
        if name not in self.users:
            return f"User '{name}' not found!"
        if name in self.bets:
            return (f"User '{name}' has an open bet on the current match. "
                    "Resolve or cancel the match before deleting them.")
        return self.play_blocked()

    def delete_user(self, name):
        """Delete the user called exactly ``name`` and save.

        Refused (SaltyBetError, nothing changes) if the user does not exist,
        has an open bet on the current match (cancel or resolve the match
        first), or saving is blocked because the data file could not be
        loaded.

        Returns True if the deletion was saved. If the save fails the user
        is put back, so memory and the data file stay in agreement, and
        False is returned (see ``last_save_error``).
        """
        reason = self.can_delete_user(name)
        if reason is not None:
            raise SaltyBetError(reason)

        before = self.users
        self.users = {n: u for n, u in before.items() if n != name}
        if not self.save_users_to_file():
            self.users = before
            return False
        _say(f"User '{name}' deleted.")
        return True

    def can_set_balance(self, name):
        """Why ``name``'s balance can't be set right now, or None if it can.

        The single place for the rules set_balance enforces (apart from the
        amount itself), so the UI can refuse before showing an editor.
        """
        if name not in self.users:
            return f"User '{name}' not found!"
        if name in self.bets:
            return (f"User '{name}' has an open bet on the current match. "
                    "Resolve or cancel the match before changing their "
                    "WrestleBucks.")
        return self.play_blocked()

    def set_balance(self, name, amount):
        """Set ``name``'s WrestleBucks to ``amount`` and save.

        ``amount`` must be a whole number (int, not bool) from 0 to
        MAX_BALANCE. Refused (SaltyBetError, nothing changes) for a bad
        amount and for anything can_set_balance refuses.

        A balance set to 0 is left as is: like any broke user, they get the
        bankruptcy hand-out at the next match result or app start (see
        refill_broke_users), not straight away.

        Returns True if the new balance was saved. If the save fails the old
        balance is put back and False is returned (see ``last_save_error``).
        """
        reason = self.can_set_balance(name)
        if reason is not None:
            raise SaltyBetError(reason)
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise SaltyBetError("Please enter a valid whole number!")
        if amount < 0:
            raise SaltyBetError("WrestleBucks can't be negative!")
        if amount > MAX_BALANCE:
            raise SaltyBetError(
                f"WrestleBucks can be at most {MAX_BALANCE:,}!")

        user = self.users[name]
        before = user.wrestlebucks
        user.wrestlebucks = amount
        if not self.save_users_to_file():
            user.wrestlebucks = before
            return False
        _say(f"User '{name}' now has {amount} WrestleBucks "
              f"(was {before}).")
        return True

    # ----- matches and bets -------------------------------------------------

    def setup_match(self, match_type, wrestlers):
        """Set up a new match. Refused while bets are open on the current one.

        Returns the new match dict. Raises SaltyBetError if the input is
        invalid, bets are still open or the users file could not be loaded
        (see play_blocked).
        """
        self._require_playable()
        if self.bets:
            raise SaltyBetError(
                "Bets are open on the current match. Resolve or cancel it "
                "before setting up a new one.")
        if match_type not in MATCH_TYPES:
            raise SaltyBetError(f"Unknown match type: {match_type}")
        wrestlers = list(wrestlers)
        if len(wrestlers) != MATCH_TYPES[match_type]:
            raise SaltyBetError(
                f"{match_type} needs {MATCH_TYPES[match_type]} wrestlers/teams.")
        names = [clean_name(str(w), "All wrestler names must be filled!")
                 for w in wrestlers]
        if len({name_key(n) for n in names}) != len(names):
            raise SaltyBetError("Wrestler names must be unique!")
        self.current_match = {'type': match_type, 'wrestlers': names}
        self.bets = {}
        return self.current_match

    def place_bet(self, user_name, wrestler, amount, replace=False):
        """Record a bet on the current match. No money moves until resolve.

        With ``replace=True`` an existing bet by ``user_name`` is changed
        (side and stake); otherwise a second bet is refused.
        Raises SaltyBetError if the bet is not allowed.
        """
        self._require_playable()
        if not self.current_match:
            raise SaltyBetError("No match is currently set up!")
        if user_name not in self.users:
            raise SaltyBetError(f"User '{user_name}' not found!")
        if user_name in self.bets and not replace:
            raise SaltyBetError(
                f"User '{user_name}' has already placed a bet for this match!")
        if wrestler not in self.current_match['wrestlers']:
            raise SaltyBetError(
                f"Wrestler '{wrestler}' is not in the current match!")
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise SaltyBetError("Please enter a valid whole number!")
        if amount <= 0:
            raise SaltyBetError("Bet amount must be positive!")
        if amount > self.users[user_name].wrestlebucks:
            raise SaltyBetError("Insufficient WrestleBucks!")
        self.bets[user_name] = {'wrestler': wrestler, 'amount': amount}

    def withdraw_bet(self, user_name):
        """Take back ``user_name``'s bet on the open match.

        No money moved when it was placed, so nothing changes but the bet.
        Returns the withdrawn bet. Raises SaltyBetError if there is none.
        """
        if user_name not in self.bets:
            raise SaltyBetError(f"User '{user_name}' has no bet to withdraw!")
        return self.bets.pop(user_name)

    def quick_stakes(self, user_name):
        """Quick-stake amounts for ``user_name``: a quarter, half or all.

        Rounded down, but at least 1 while the user has any money, so every
        quick stake is a valid bet. All 0 when the user is broke.
        """
        balance = self.users[user_name].wrestlebucks
        if balance <= 0:
            return {'quarter': 0, 'half': 0, 'all_in': 0}
        return {'quarter': max(1, balance // 4), 'half': max(1, balance // 2),
                'all_in': balance}

    def startup_refill(self):
        """Hand out money to users who are already broke when the app starts.

        Older versions could leave a user at 0. Returns
        ``(refills, saved)``; ``saved`` is None when nobody needed money.
        """
        refills = self.refill_broke_users()
        if not refills:
            return refills, None
        return refills, self.save_users_to_file()

    def pending_amount(self, user_name):
        """The stake ``user_name`` has on the open match (0 if none)."""
        bet = self.bets.get(user_name)
        return bet['amount'] if bet else 0

    def cancel_match(self, record=True):
        """Cancel the current match (no contest). Every bet is called off.

        Stakes were never taken, so nobody gains or loses anything.
        Returns the cancelled bets. With ``record`` (the default) a set-up
        match is logged in the history as a no contest;
        ``last_history_saved`` says whether that was saved. Shutting down
        passes ``record=False``: closing the app is not a no contest.
        Refused (SaltyBetError) while the users file could not be loaded,
        except with ``record=False``, so closing always works.
        """
        if record:
            self._require_playable()
        match, cancelled = self.current_match, self.bets
        self.current_match = None
        self.bets = {}
        self.last_history_saved = None
        if match and record:
            self._queue_history(match, None, [
                {'user': user, 'wrestler': bet['wrestler'],
                 'amount': bet['amount'], 'payout': bet['amount'], 'net': 0}
                for user, bet in cancelled.items()], cancelled=True)
        return cancelled

    def _queue_history(self, match, winner, bets, cancelled=False):
        """Queue a finished match for the history (see _pending_history).

        Written by the next successful users file save. A no contest moves
        no money, so it is written at once, unless matches before it are
        still waiting (order is kept) or the users file is unloadable
        (its bettors may not exist once the users start over).
        """
        self._pending_history.append({
            'match': match, 'winner': winner, 'bets': bets,
            'cancelled': cancelled, 'when': time.time()})
        if cancelled and len(self._pending_history) == 1 \
                and not self.load_failed:
            return self._flush_pending_history()
        return None

    def refill_broke_users(self):
        """Give every broke user (balance <= 0, no open bet) a random hand-out.

        Returns a list of ``(name, amount_given, new_balance)``.
        """
        refills = []
        for name, user in self.users.items():
            if user.wrestlebucks <= 0 and name not in self.bets:
                amount = self.rng.randint(*BANKRUPTCY_REFILL)
                user.wrestlebucks += amount
                refills.append((name, amount, user.wrestlebucks))
        return refills

    def resolve_match(self, winner):
        """Settle every bet on the current match, refill broke users and save.

        A match with no bets can be resolved too; it is simply closed.
        Returns a dict with ``winner``, ``results`` (one dict per bet with
        user, wrestler, amount, won, payout, net, balance), ``refills``,
        ``saved`` (the users file) and ``history_saved`` (the match was
        logged; see ``history.last_save_error`` when it is False; None when
        the users file was not saved, so the match waits for the next save
        that works). Raises SaltyBetError if there is no match or the winner
        is not in it, or while the users file could not be loaded (see
        play_blocked).
        """
        self._require_playable()
        if not self.current_match:
            raise SaltyBetError("No match to resolve!")
        if winner not in self.current_match['wrestlers']:
            raise SaltyBetError("Please select a winner from the current match!")

        match = self.current_match
        self.last_history_saved = None
        results = []
        for user_name, bet in self.bets.items():
            user = self.users[user_name]
            amount = bet['amount']
            won = bet['wrestler'] == winner
            if won:
                payout = user.win_bet(amount)
                net = amount
            else:
                user.lose_bet(amount)
                payout = 0
                net = -amount
            results.append({
                'user': user_name, 'wrestler': bet['wrestler'],
                'amount': amount, 'won': won, 'payout': payout, 'net': net,
                'balance': user.wrestlebucks,
            })

        self.current_match = None
        self.bets = {}
        refills = self.refill_broke_users()
        # The history gets the match only once its money is saved (by this
        # save or, if it fails, the next one that works), so net profit in
        # the history always matches the users file.
        self._queue_history(match, winner, results)
        saved = self.save_users_to_file()
        history_saved = self.last_history_saved if saved else None
        return {'winner': winner, 'results': results, 'refills': refills,
                'saved': saved, 'history_saved': history_saved}

    # ----- standings --------------------------------------------------------

    LEADERBOARD_ORDERS = ('wrestlebucks', 'wins', 'win_rate', 'net_profit')

    def leaderboard(self, order='wrestlebucks'):
        """Current users ranked, best first.

        WrestleBucks, wins, losses and win rate come from each user's
        counters (all time). ``net_profit`` comes from the match history,
        so it only covers matches recorded since the history began (see
        ``history.since()``). Deleted users are not listed. Ties are
        broken by WrestleBucks, then name.
        Raises SaltyBetError for an unknown ``order``.
        """
        if order not in self.LEADERBOARD_ORDERS:
            raise SaltyBetError(
                f"Unknown order {order!r}; use one of "
                f"{', '.join(self.LEADERBOARD_ORDERS)}.")
        profit = self.history.net_profit()
        rows = []
        for name, user in self.users.items():
            stats = user.get_stats()
            rows.append({
                'name': name,
                'wrestlebucks': user.wrestlebucks,
                'wins': user.wins,
                'losses': user.losses,
                'win_rate': round(stats['win_rate'], 1),
                'net_profit': profit.get(name_key(name), 0),
            })
        rows.sort(key=lambda r: name_key(r['name']))
        rows.sort(key=lambda r: (r[order], r['wrestlebucks']), reverse=True)
        return rows
