#!/usr/bin/env python3
"""
Salty Bet - A simple Python program for betting on fake wrestling matches.
Each user starts with $1000 (WrestleBucks) and can bet on wrestling matches.
"""

import json
import os
import random
import shutil
import time
from pathlib import Path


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

# Range of the random hand-out a broke user receives.
BANKRUPTCY_REFILL = (10, 1000)


class SaltyBetError(Exception):
    """A user action was rejected; the message is meant for the user."""


class DataFileError(Exception):
    """The data file exists but could not be read or failed validation."""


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

    def __init__(self, data_file=None, rng=None):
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

        # Set up data file path with proper permissions handling
        if data_file is None:
            self.data_file = self._get_safe_data_file_path()
        else:
            self.data_file = data_file

        self.load_users_from_file()

    def _get_safe_data_file_path(self):
        """Get a safe path for the data file with proper permissions."""
        # Get the directory where the script is located
        script_dir = Path(__file__).parent

        # Try multiple locations in order of preference
        possible_paths = [
            # 1. Script directory (project root when run from File Explorer)
            script_dir / "saltybet_users.json",
            # 2. Current working directory (when run from terminal/Cursor)
            Path.cwd() / "saltybet_users.json",
            # 3. User's home directory (fallback)
            Path.home() / "saltybet_users.json",
            # 4. Temp file in script directory (last resort)
            script_dir / "temp_saltybet_users.json"
        ]

        for path in possible_paths:
            try:
                # Test if we can write to this location
                test_file = path.parent / f".test_write_{path.name}"
                with open(test_file, 'w') as f:
                    f.write("test")
                os.remove(test_file)  # Clean up test file
                return str(path)
            except (PermissionError, OSError):
                continue

        # If all else fails, use script directory (will show error later)
        return str(script_dir / "saltybet_users.json")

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
        data_path = Path(self.data_file)
        tmp_path = data_path.with_name(data_path.name + '.tmp')
        try:
            data_path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(users_data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            if data_path.exists():
                try:
                    shutil.copy2(data_path,
                                 data_path.with_name(data_path.name + '.bak'))
                except OSError:
                    pass  # The backup is best effort; the save still is atomic.
            os.replace(tmp_path, data_path)
            self._fsync_dir(data_path.parent)
        except BaseException as e:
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

    def get_data_file_location(self):
        """Get the current data file location."""
        return self.data_file

    def add_user(self, name):
        """Add a new user to the system."""
        if name in self.users:
            print(f"User '{name}' already exists!")
            return False

        self.users[name] = User(name)
        print(f"User '{name}' added with 1000 WrestleBucks!")
        self.save_users_to_file()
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
        names = [str(w).strip() for w in wrestlers]
        if len(names) != MATCH_TYPES[match_type]:
            raise SaltyBetError(
                f"{match_type} needs {MATCH_TYPES[match_type]} wrestlers/teams.")
        if not all(names):
            raise SaltyBetError("All wrestler names must be filled!")
        if len({n.casefold() for n in names}) != len(names):
            raise SaltyBetError("Wrestler names must be unique!")
        self.current_match = {'type': match_type, 'wrestlers': names}
        self.bets = {}
        return self.current_match

    def place_bet(self, user_name, wrestler, amount):
        """Record a bet on the current match. No money moves until resolve.

        Raises SaltyBetError if the bet is not allowed.
        """
        if not self.current_match:
            raise SaltyBetError("No match is currently set up!")
        if user_name not in self.users:
            raise SaltyBetError(f"User '{user_name}' not found!")
        if user_name in self.bets:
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
