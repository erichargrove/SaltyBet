# Salty Bet

A simple Python program for betting on fake wrestling/sports matches, with a tkinter GUI.

## Features

- **User Management**: Add users with starting WrestleBucks; delete a user by selecting them in the Users tab and clicking **Delete Selected User** (you are asked to confirm, and the deletion is saved immediately). A user with an open bet on the current match can't be deleted until the match is resolved or cancelled
- **Match Setup**: Support for various match types (One on One, Triple Threat, Fatal 4 Way, etc.)
- **Betting System**: Place bets on wrestlers with automatic payout calculation. Stakes are settled when the match is resolved; a match can be cancelled (no contest) to call off every bet
- **Statistics Tracking**: Win/loss records and WrestleBucks balance for each user
- **Data Persistence**: Automatic saving/loading of user data
- **Bankruptcy Protection**: Any user who is broke (0 WrestleBucks and no open bet) gets a random hand-out of 10-1000 WrestleBucks after each match and at startup

## Design

Each user starts with $1000 (WrestleBucks). Input the wrestler names for the match, then ask which wrestler the user wants to bet on, and how much. After each user inputs their bet, the program asks who won. The user selects the winner, and the app pays out the bets: a winning bet pays out double the stake (the stake back plus the same amount again, so a net gain equal to the stake), a losing bet loses the stake. The payout is the same for every match type. The application keeps track of each user's win/loss record, as well as their total amount of money.

## Files

- `SaltyBet.py` - Core backend: users, matches, bets, payouts and data storage
- `SaltyBetGUI.py` - GUI interface using tkinter
- `tests/` - Backend tests

## Usage

```bash
python SaltyBetGUI.py
```

There is no command-line version; `SaltyBet.py` is the backend module used by the GUI.

## Data Storage

User data is saved to one fixed, per-user location (shown in the status bar):

- Linux: `~/.local/share/saltybet/saltybet_users.json` (or `$XDG_DATA_HOME/saltybet/`)
- macOS: `~/Library/Application Support/SaltyBet/saltybet_users.json`
- Windows: `%APPDATA%\SaltyBet\saltybet_users.json`

Set `SALTYBET_DATA_FILE` to use a different file.

- On first start, a `saltybet_users.json` left by an older version (in the project directory, the current directory or your home directory) is copied to that location. The old file is left in place.
- Saves are atomic: the file is written to a temporary file and moved into place, and the previous version is kept as `saltybet_users.json.bak`.
- If the data file can't be read or is invalid, a copy is kept as `saltybet_users.json.corrupt-<timestamp>`, you are told at startup, and nothing is saved until you confirm starting over.
- Only one copy of the app can use a data file at a time (it holds `saltybet_users.json.lock`).

## Running the Tests

```bash
python -m unittest discover tests
```

## Requirements

- Python 3.7+
- tkinter (usually included with Python)
- No additional dependencies required
