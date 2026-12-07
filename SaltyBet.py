#!/usr/bin/env python3
"""
Salty Bet - A simple Python program for betting on fake wrestling matches.
Each user starts with $1000 (WrestleBucks) and can bet on wrestling matches.
"""

import json
import os
import shutil
import time
from pathlib import Path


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

    def place_bet(self, amount):
        """Place a bet and deduct from WrestleBucks."""
        if amount > self.wrestlebucks:
            return False, "Insufficient WrestleBucks!"
        if amount <= 0:
            return False, "Bet amount must be positive!"

        self.wrestlebucks -= amount
        return True, f"Bet of {amount} WrestleBucks placed!"

    def win_bet(self, amount):
        """Process a winning bet (double the bet amount)."""
        winnings = amount * 2
        self.wrestlebucks += winnings
        self.wins += 1
        return winnings

    def lose_bet(self):
        """Process a losing bet (no payout)."""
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

    def __init__(self, data_file=None):
        self.users = {}
        self.current_match = None
        self.bets = {}  # {user_name: {'wrestler': str, 'amount': int}}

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
