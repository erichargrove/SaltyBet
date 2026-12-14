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
    stored the same way) and stripped. Raises SaltyBetError with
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
                    print(f"Can't use {self.data_file}; using {old} directly.")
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
            self._remove_stale_temp_files()
        self.load_users_from_file()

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

    def _remove_stale_temp_files(self):
        """Delete temp files left by a killed save or migration.

        Only called while holding the lock: every writer holds it, so any
        temp file that exists now belongs to nobody. Temp files never hold
        the only copy of anything; the data file is replaced atomically.
        """
        data_path = Path(os.path.realpath(self.data_file))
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
                    print(f"Could not copy {old} to {self.data_file}: {e}. "
                          f"It exists now, so it is used.")
                    return
                print(f"Could not copy {old} to {self.data_file}: {e}. "
                      f"Using {old} directly.")
                self.data_file = str(old)
                if self._lock_files:
                    # Also lock the old file, so nothing else can use it
                    # unlocked while this instance does.
                    self._acquire_lock()
                return
            self.migrated_from = str(old)
            print(f"Copied existing user data from {old} to {self.data_file}")
            return

    def _acquire_lock(self):
        """Hold an exclusive lock on <data_file>.lock for this session.

        Two running instances would each overwrite the other's changes, so
        a second instance on the same data file is refused. The OS drops the
        lock when the process exits, even after a crash.

        Never runs unlocked: if the lock file can't be opened (for example
        it was made read-only), its permissions are repaired; if it still
        can't be opened, LockUnavailableError is raised.
        """
        lock_path = f"{self.data_file}.lock"
        f = self._open_lock_file(lock_path)
        try:
            if fcntl:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            raise AlreadyRunningError(
                f"SaltyBet is already running with the data file "
                f"{self.data_file}. Close the other copy first.") from None
        self._lock_files.append(f)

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
            try:
                if fcntl:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                else:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            f.close()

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
        ``self.last_save_error``.
        """
        if self.load_failed:
            self.last_save_error = (
                "Saving is disabled because the data file could not be "
                "loaded. Confirm the reset first.")
            return False

        users_data = {name: user.to_dict() for name, user in self.users.items()}
        # Write next to the real file: if the data file is a symlink, the
        # file it points to is replaced and the link is kept.
        data_path = Path(os.path.realpath(self.data_file))
        tmp_path = None
        try:
            data_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = self._make_temp_file(data_path)
            with open(fd, 'w', encoding='utf-8') as f:
                json.dump(users_data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            if data_path.exists():
                # Keep the data file's permissions (mkstemp makes it 0600).
                shutil.copymode(data_path, tmp_path)
                try:
                    shutil.copy2(data_path,
                                 data_path.with_name(data_path.name + '.bak'))
                except OSError:
                    pass  # The backup is best effort; the save still is atomic.
            else:
                os.chmod(tmp_path, 0o666 & ~_current_umask())
            os.replace(tmp_path, data_path)
            self._fsync_dir(data_path.parent)
        except BaseException as e:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if not isinstance(e, Exception):
                raise  # KeyboardInterrupt etc.: the real file is untouched.
            self.last_save_error = f"Could not save to {self.data_file}: {e}"
            print(self.last_save_error)
            return False

        self.last_save_error = None
        print(f"User data saved to {self.data_file}")
        return True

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

        def no_duplicate_keys(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise DataFileError(f"Duplicate key {key!r}")
                obj[key] = value
            return obj

        try:
            data = json.loads(text, object_pairs_hook=no_duplicate_keys)
        except json.JSONDecodeError as e:
            raise DataFileError(f"Invalid JSON: {e}") from e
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
            print(f"No existing user data found at {self.data_file}. "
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
            print(f"Could not load {self.data_file}: {e}")
            return False

        self.users = users
        print(f"Loaded {len(self.users)} users from {self.data_file}")
        return True

    def _backup_corrupt_file(self):
        """Copy the unloadable data file aside. Returns the copy's path or None."""
        stamp = time.strftime('%Y%m%d-%H%M%S')
        backup = f"{self.data_file}.corrupt-{stamp}"
        n = 1
        while os.path.exists(backup):
            backup = f"{self.data_file}.corrupt-{stamp}-{n}"
            n += 1
        try:
            shutil.copy2(self.data_file, backup)
        except OSError as e:
            print(f"Could not back up {self.data_file}: {e}")
            return None
        return backup

    def acknowledge_load_failure(self):
        """User confirmed: start over with an empty user list and allow saves."""
        self.users = {}
        self.load_failed = False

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
        is rejected; nothing is saved then.
        """
        name = clean_name(name)
        if len(name) > MAX_NAME_LENGTH:
            raise SaltyBetError(
                f"User names can be at most {MAX_NAME_LENGTH} characters!")
        folded = name_key(name)
        for existing in self.users:
            if name_key(existing) == folded:
                raise SaltyBetError(f"User '{existing}' already exists!")

        self.users[name] = User(name)
        print(f"User '{name}' added with 1000 WrestleBucks!")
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
        if self.load_failed:
            return ("Users can't be deleted while saving is disabled because "
                    "the data file could not be loaded.")
        return None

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
        print(f"User '{name}' deleted.")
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
        if self.load_failed:
            return ("Balances can't be changed while saving is disabled "
                    "because the data file could not be loaded.")
        return None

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
        print(f"User '{name}' now has {amount} WrestleBucks "
              f"(was {before}).")
        return True

    # ----- matches and bets -------------------------------------------------

    def setup_match(self, match_type, wrestlers):
        """Set up a new match. Refused while bets are open on the current one.

        Returns the new match dict. Raises SaltyBetError if the input is
        invalid or bets are still open.
        """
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

    def cancel_match(self):
        """Cancel the current match (no contest). Every bet is called off.

        Stakes were never taken, so nobody gains or loses anything.
        Returns the cancelled bets.
        """
        cancelled = self.bets
        self.current_match = None
        self.bets = {}
        return cancelled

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
        user, wrestler, amount, won, payout, net, balance), ``refills`` and
        ``saved``. Raises SaltyBetError if there is no match or the winner
        is not in it.
        """
        if not self.current_match:
            raise SaltyBetError("No match to resolve!")
        if winner not in self.current_match['wrestlers']:
            raise SaltyBetError("Please select a winner from the current match!")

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
        saved = self.save_users_to_file()
        return {'winner': winner, 'results': results, 'refills': refills,
                'saved': saved}
