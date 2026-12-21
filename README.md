# Salty Bet

Bet fake money (WrestleBucks) on fake wrestling/sports matches with friends, from one screen in your browser.

## Features

- **One screen, no dialogs**: set up the match, let everyone pick a side and a stake inline, then click the winner. Quick-stake buttons (¼, ½, All-in) make a bet two clicks; a **Rematch** button sets up the same match again.
- **Players**: add players (everyone starts with 1,000 WrestleBucks) and delete them with an inline confirm. A player with an open bet on the current match can't be deleted until the match is resolved, cancelled or their bet is cleared.
- **Match types**: One on One, Triple Threat, Fatal 4 Way and Five to Eight Way matches.
- **Bets**: a winning bet pays out double the stake (the stake back plus the same amount again, so a net gain equal to the stake); a losing bet loses the stake. The payout is the same for every match type. No money moves until the match is resolved, so bets can be changed or cleared until then, and **No contest** cancels the match and calls off every bet.
- **Three tabs**: **Match** (the betting screen above), **Leaderboard** and **History**. The tab is kept in the address (`#leaderboard`, `#history`), so reloading stays on it.
- **Stats**: WrestleBucks balance and win/loss record for each player.
- **Leaderboard**: every current player with WrestleBucks, wins, losses, win rate and net profit. Sorted by WrestleBucks; click a column header (or use **Sort by** on a phone) to sort by another column, click again to reverse. Wins, losses and win rate are all time (the players' own counters); **net profit only counts matches recorded since match history started** (see below), which the page notes under the table. Deleted players are not listed.
- **Match history**: every match resolved or called off, newest first, 20 at a time with **Load more**: match type, wrestlers, the winner (or *No contest*), the time, and each player's stake, side and result. Filter by player (deleted players included, marked *deleted*) or by wrestler; names match ignoring upper/lower case.
- **Hidden edit mode**: click the 🏆 logo or the SaltyBet title 5 times quickly (each click within about 2 seconds of the last) to turn on edit mode; an "Edit mode" banner shows while it is on. Then click a player's WrestleBucks in the roster, type the new amount (0 to 1,000,000,000) and press Enter to save, or Esc to cancel. A player with an open bet can't be changed until the match is resolved or cancelled. Five more quick clicks, the banner's **Turn off** button or reloading the page turns it off. A player set to 0 gets the usual bankruptcy hand-out after the next match (or at the next start).
- **Bankruptcy protection**: any player who is broke (0 WrestleBucks and no open bet) gets a random hand-out of 10-1000 WrestleBucks after each match and at startup. Hand-outs are shown with the match result.
- **Themes**: Nord, Catppuccin (Latte, Frappé, Macchiato, Mocha), Gruvbox (dark, light), Dracula and Tokyo Night (night, storm, day). The choice is remembered per browser.
- Works at desktop and phone widths.

## Download and run (no Python needed)

Download the file for your computer from the project's GitHub **Releases** page, unpack it and start SaltyBet. It opens in your browser; stop it with the **Quit** button at the top of the page.

- **Windows** (`SaltyBet-<version>-windows-x64.zip`): unzip, open the `SaltyBet` folder and double-click `SaltyBet.exe`. The app isn't code-signed, so Windows SmartScreen may say it "protected your PC": click **More info**, then **Run anyway** (only needed the first time). Some antivirus programs are suspicious of unsigned apps too.
- **macOS** (`SaltyBet-<version>-macos-arm64.zip`, Apple Silicon Macs): unzip and move `SaltyBet.app` to Applications. The app isn't signed by Apple, so the first time **right-click** it, choose **Open**, then **Open** again (on newer macOS, if there is no Open button: try to open it once, then go to System Settings > Privacy & Security and click **Open Anyway**). It has no Dock icon: it runs in your browser.
- **Linux** (`SaltyBet-<version>-linux-x64.tar.gz`): unpack (`tar xzf SaltyBet-*.tar.gz`) and run `SaltyBet/SaltyBet`.

Keep the whole unpacked folder together: the program needs the files next to it. Starting SaltyBet while it is already running just opens it in the browser again. Without a console (Windows and macOS), messages go to `saltybet.log` next to the data file, trimmed when it gets over about 1 MB (see [Data storage](#data-storage)).

## Setup (from source)

Requires Python 3.11 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"      # Windows: .venv\Scripts\pip install -e ".[dev]"
```

`.[dev]` adds the test dependencies; use `pip install -e .` to only run the app.

## Running

```bash
.venv/bin/saltybet
```

(or `.venv/bin/python -m saltybet_web`). This starts a local server on `127.0.0.1` (port 8765) and opens SaltyBet in your default browser. Stop it with the **Quit** button at the top of the page (it asks first) or Ctrl+C in the terminal; open bets on an unresolved match are called off (no money was taken).

Options:

- `--no-browser`: don't open a browser (for headless runs and tests); open the printed URL yourself.
- `--port N`: use another port. If the port is taken, a free one is picked and printed.

The server only listens on this computer (`127.0.0.1`) and refuses requests for other host names and writes from other web sites. Other web sites can't show it in a frame either.

### One copy at a time

Only one copy of SaltyBet can use a data file at a time: the running server holds `saltybet_users.json.lock` until it stops. If you start SaltyBet again while it is running, it just opens the running copy in your browser. If another copy holds the lock some other way (for example on another port), the page says so and offers **Try again** once the other copy is closed. If the lock file can't be created (for example the folder is read-only), SaltyBet doesn't open the data file at all and says so, rather than running without the lock.

## Data storage

User data is saved to one fixed, per-user location (shown at the bottom of the page):

- Linux: `~/.local/share/saltybet/saltybet_users.json` (or `$XDG_DATA_HOME/saltybet/`)
- macOS: `~/Library/Application Support/SaltyBet/saltybet_users.json`
- Windows: `%APPDATA%\SaltyBet\saltybet_users.json`

Set `SALTYBET_DATA_FILE` to use a different file, e.g. `SALTYBET_DATA_FILE=/tmp/test.json .venv/bin/saltybet`.

- On first start, a `saltybet_users.json` left by an older version (in the project directory, the current directory or your home directory) is copied to that location. The old file is left in place.
- Saves are atomic: the file is written to a temporary file and moved into place, and the previous version is kept as `saltybet_users.json.bak`. If a save fails, the page tells you.
- If the data file can't be read or is invalid, a copy is kept as `saltybet_users.json.corrupt-<timestamp>`, the page tells you, and nothing can be played or changed (adding players, matches, bets, results, edits) and nothing is saved until you confirm **Start over** on the page. If that copy could not be made, starting over is not offered: copy the file somewhere safe (or fix it), move it out of the way and restart.

### Match history

Finished matches are logged in a separate file next to the data file: `saltybet_history.json` next to `saltybet_users.json` (with `SALTYBET_DATA_FILE=/path/mine.json` it is `/path/mine_history.json`). The users file format is unchanged.

- What is recorded: for each match resolved or called off (**No contest**), a number, the time, the match type, the wrestlers, the winner (none for a no contest) and every bet: player, side, stake, payout and net result. Balances and manual edits in edit mode are not recorded. Closing SaltyBet with a match still open is not recorded as a no contest.
- History starts empty with the version that added it: older matches were never stored, so history-based figures (net profit) cover only matches from then on.
- Players who are deleted keep their past matches in the history, under their name.
- The history is kept forever; there is no clearing it from the page.
- It is saved with the same care as the users file (atomic saves, `saltybet_history.json.bak`, symlinks and permissions kept), but money never depends on it: the users file is saved first and on its own, and a match goes into the history only once its WrestleBucks are saved in the users file (if that save fails, the match waits for the next one that works, and closing SaltyBet tries both saves once more; if they still fail, the match is in neither file). If the history can't be saved, the match is still settled and saved, and the page says the history could not be saved (matches are kept while SaltyBet runs and written with the next match that saves, or when SaltyBet is closed).
- If the history file can't be read or is invalid, a copy is kept as `saltybet_history.json.corrupt-<timestamp>`, the page says so, and the file is left alone; betting goes on as usual. **Start a new history** on the page replaces it with a new one (keeping this session's matches).
- The history has its own lock (`saltybet_history.json.history-lock`). Two data files can share one history file (for example `saltybet.json` and `saltybet_users.json` in one folder); while one SaltyBet uses it, another one started on the other data file runs with the history turned off and the page says so. A history file name that holds a users file (with `SALTYBET_DATA_FILE=/path/x.json`, the history `/path/x_history.json` may be someone's data file) is never read or written as a history, and a data file that a running SaltyBet uses as its history can't be opened until that one is closed.

## Files

- `SaltyBet.py`: core backend: users, matches, bets, payouts, match history, leaderboard and data storage. All game rules live here.
- `saltybet_web/`: the local web app: `app.py` (FastAPI routes over the backend), `__main__.py` (the `saltybet` launcher) and `static/` (HTML, JS and CSS; no build step).
- `packaging/`: building the downloadable app (see below).
- `tests/`: backend tests (`test_saltybet.py`), API tests (`test_web.py`) and match history / leaderboard tests (`test_history.py`).

## Running the tests

```bash
.venv/bin/python -m unittest discover tests
```

The API tests are skipped if the dev dependencies are not installed.

## Building the app

The downloads are built with [PyInstaller](https://pyinstaller.org). PyInstaller can't build for another OS, so each one is built on that OS:

```bash
.venv/bin/pip install -e ".[dev,package]"
.venv/bin/python packaging/build.py
```

This builds `dist/SaltyBet/` (`dist/SaltyBet.app` on macOS), runs `packaging/smoke_test.py` on the built program (it starts it without a console on a temporary data file, checks the page, static files, saving, a second launch, Quit and the lock), then packs it as `dist/SaltyBet-<version>-<os>-<arch>.zip` (`.tar.gz` on Linux). `--no-test` skips the smoke test.

GitHub Actions (`.github/workflows/build.yml`) runs the tests, builds and smoke tests on Windows, macOS and Linux for pull requests that touch the app. Pushing a version tag (for example `git tag v2.1.0 && git push origin v2.1.0`) also publishes the three downloads and their SHA-256 checksums as a GitHub Release. Bump `__version__` in `saltybet_web/__init__.py` and `version` in `pyproject.toml` first: the release fails if either does not match the tag. Re-running a release job replaces its downloads.

- The builds are not code-signed (see the SmartScreen and Gatekeeper notes under [Download and run](#download-and-run-no-python-needed)).
- The macOS build is for Apple Silicon only; the Linux build runs on distributions at least as new as Ubuntu 22.04.
