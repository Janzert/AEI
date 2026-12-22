# Changelog

All notable changes to AEI are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Entries before 1.4.1 were reconstructed from the release notes and commit
history.

## [Unreleased]

### Added

- The protocol lets an engine send its `id` again after an option changes
  what it is in effect, such as the neural network it plays with, so
  controllers can keep each one's results and analysis apart.
- `gameroom -o NAME=VALUE` (may be repeated) sets an engine option for
  one run, after the bot section's `bot_` options, so a script can start
  a game with a setting of its own without a config section for each.

### Fixed

- A blank line from the engine before its `readyok` no longer crashes
  `EngineController.isready()` with an `IndexError`. It stopped the
  gameroom from starting a game with an engine that answered an option it
  didn't know, such as `tcsetup`, with a warning and a blank line.
- An engine that hangs is now stopped, along with the shell it was
  started through. On Linux and macOS only the shell could be stopped, and
  on Windows `gameroom` could miss the engine too. The engine then kept
  running and `gameroom` could wait on it forever, which kept one of
  `invite_controller`'s games taken.
- On Windows, stopping an engine can no longer stop an unrelated older
  process whose parent had the same process id.
- `gameroom` sends engines a `tcpercent` of 0 for a time control given
  without a percent, as the server plays it, instead of an empty value,
  which could crash the engine.
- `gameroom`'s emergency stop before the time runs out now keeps to the
  time control's turn time limit. It looked for the limit under a name
  the server doesn't use. Engines were sent the limit all along.
- `gameroom` no longer floods the server at 5 seconds a move or less. It
  asked it to hold each request for the opponent's move for zero or a
  negative time, which was answered at once, so it sent several requests
  a second for the whole of the opponent's turn. Now it holds a request
  until 5 seconds before the opponent's move time is up, asks every half
  second for the next 10 seconds, then goes back to held requests.

## [1.5.0] - 2026-11-29

### Added

- Protocol: a new standard option, `tcsetup`, the least move time the
  setup gets, in seconds (0, the default, means the plain `tcmove`). A
  `tcturntime` limit doesn't cut it short, and unused setup time is never
  added to the reserve. arimaa.com gives every setup at
  least a minute, so the gameroom sends `tcsetup 60`, and it no longer
  stops an engine's setup at the plain move time. An addition; the
  protocol version stays 1.
- Protocol: two new info types. `winrate <p>` is the side to move's
  chance of winning (0 to 1), sent beside `score`; an engine that thinks
  in chances can derive its score as 300 ln(p / (1 - p)). `proven win
  [<n>]` / `proven loss [<n>]` says the result is proven, optionally
  with the turns to the end. The spec also now says controllers ignore
  info types they don't recognize. Both are additions; the protocol
  version stays 1.
- `ENGINE_MANIFEST.md`, a draft format for an engine manifest: a JSON
  file published with an engine release that tells a controller where to
  download the engine for each platform, how to start it and what
  options it takes.
- GitHub Actions workflows: CI runs the tests on Python 3.8 to 3.14 (plus
  Windows and macOS), ruff, and package checks on every push and pull
  request; publishing a GitHub release builds the package, attaches it to
  the release and uploads it to PyPI with trusted publishing.
- invite_controller: keeps a bot logged in to the arimaa.com gameroom
  lobby so players can invite it, accepts invitations whose time control
  and rated setting are allowed in an `[invites]` section of
  `gameroom.cfg` (or a per-bot `[<bot>.invites]` section; each time
  control field there can be a value, a range such as `-1m` or `30s-2m`,
  or `*`), declines the
  rest with a reason, and plays each accepted game with `gameroom`. It
  turns the account's invitation setting off while all its game slots are
  taken and on when one frees up, and leaves it as it found it on exit.
- invite_controller: `count_run_dir` in `[invites]` counts every game
  with a live run file in `run_dir` toward `max_games`, so other programs
  playing for the same engine can share its limit.

### Changed

- pyrimaa reads time controls as arimaa.com does, which its game logs
  show. A time control of two fields (`2/2`, `0:30/3`) adds nothing to
  the reserve (a percent of 0, where it was 100), and `str()` writes
  `100` out when that's the percent (`1m30s/5m/100`). A bare number
  after a unit takes the next smaller unit: `2m30` is 2 min 30 s (it was
  32 minutes) and `1h5` is 1 h 5 min. invite_controller's
  `timecontrols` read two fields the same way.
- Local games (`game.py`, as `roundrobin` plays them) no longer cut a
  reserve that starts over its limit (`30s/5m/100/3m`) down to it;
  additions just stop until it's under, as on arimaa.com.
- Development: the `dev` extra installs pre-commit only on Python 3.11
  and newer, since every filelock release that fixes its advisories
  needs 3.11, and `uv.lock` now pins filelock 4.2.4 and virtualenv
  21.14.13. Neither is a dependency of AEI itself.
- The README lists `invite_controller`, `game.py` and the other
  documents, and shows how to run the tests and ruff as CI does.

### Fixed

- gameroom: before the game started, a bot waiting for its opponent to
  sit went by the opponent's presence flag alone, polling every 10 s
  for up to 5 minutes. That flag follows the seat's open poll, so after
  a hiccup on the opponent's side it could read 0 while they played:
  a silver bot missed gold's setup for over two minutes, on its own
  clock. The wait now ends as soon as the game starts or it's the bot's
  turn.
- Local games (`pyrimaa.game`) charge a setup's time past the move time
  to the reserve, which they gave away before; unused setup time still
  isn't added to it.
- gameroom: on Windows, a run file left behind by a bot that died (a
  crash or a reboot mid-game) counted as a game in progress, so with
  `max_bots` reached the bot refused every game until the file was
  removed by hand. Run files now count only while their process is
  running, as they already did elsewhere.
- gameroom: a refused or reset connection to the server (as while it
  restarts) ended the game instead of being retried like a timeout, so a
  short outage left the bot's game to run out on time.
- aei: a socket engine failed to start on macOS when port 40015 was in
  use, instead of trying the next port, because only the Linux and Windows
  "address in use" error numbers were recognized.

## [1.4.1] - 2026-10-02

### Fixed

- gameroom: arimaa.com now rejects gameroom requests (with a 404) unless
  they carry a Referer from a gameroom page, which stopped `gameroom` from
  logging in. Every request now sends one.
- gameroom: a refused login (such as a wrong password) is reported with the
  server's message and exits with status 1, instead of crashing with
  `KeyError: 'sid'`.
- gameroom: an HTTP error from the gameroom is logged with a clear message,
  and one received while logging in or joining a game exits with status 1
  instead of a traceback.
- gameroom: joining a game that another running `gameroom` process is
  already playing crashed with a `TypeError` instead of skipping it. The
  "already playing" message is now logged only when that is true.
- gameroom: a Windows connection timeout during address lookup is retried
  again, and other lookup failures raise the network error rather than a
  `TypeError`.
- The source distribution now includes the Markdown documentation
  (`USAGE.md`, `AEI_PROTOCOL.md`, `CHANGELOG.md`).

### Changed

- roundrobin: elapsed times are printed in whole seconds.
- Development: the `dev` extra installs pre-commit only on Python 3.10 and
  newer, and `uv.lock` now pins virtualenv 21.14.4 and filelock 4.0.9,
  which fix the advisories Dependabot reported. Neither is a dependency of
  AEI itself.

### Added

- Tests for the gameroom interface.
- This changelog.

## [1.4] - 2026-01-08

A minor release to bring the Python code and packaging up to date.

### Changed

- Python 2 support is dropped; Python 3.8 is now the minimum.
- Packaging moved from `setup.py` to `pyproject.toml` (PEP 621). The uv
  package manager is supported, with a lock file, and `uv tool install` is
  the recommended way to install the command-line tools.
- Documentation (README, USAGE, AEI_PROTOCOL) converted from
  reStructuredText to Markdown, with clearer installation instructions for
  tool, library and development use.
- Code modernized: f-strings throughout, current threading and subprocess
  APIs, and Python 2 compatibility code removed.
- Added ruff linting and formatting, pre-commit hooks, and optional coverage
  reporting (terminal, HTML and XML) in the test runner.

### Removed

- The slower x88 board implementation.

### Fixed

- Bare `except:` clauses that could catch system-exiting exceptions.
- A mutable default argument and a `.lstrip()` misuse in the tests, and
  numerous lint issues.

## [1.3] - 2021-06-07

### Added

- Python 3 support, keeping Python 2.7 compatibility. Thanks to TFiFiE for
  the initial Python 3 work.
- Games can be lost by playing an illegal move (Gregory Clark).
- Tests for the aei, analyze, board, game and simple_engine modules.

### Fixed

- Several minor bugs, many found while writing the new tests, including
  `parse_long_pos` and random step move generation in the board module.
- gameroom handles an `OSError` from the server connection.
- roundrobin config error handling, and running the tests on Windows.

## [1.2] - 2015-09-09

Few protocol changes, but a much more robust implementation.

### Added

- Repetition rule checking and resignation in the game module.
- gameroom: config file and bot section selectable on the command line,
  login details settable globally in `gameroom.cfg`, and an option to send
  network logging to a separate file.
- postal_controller: per-game bot sections and usage documentation.
- analyze: strict legality checking is configurable (original patch by
  JDB), plus short option names.
- roundrobin: per-bot time controls, `min_time_left`, and 2008cc support.
- Better usage documentation (thanks to Leon Messerschmidt and
  lightvector), and pip install instructions.
- Tests are included in the built packages.

### Changed

- The scripts moved into the `pyrimaa` package, with setuptools entry
  points.
- postal_controller calls the gameroom interface directly instead of
  running a subprocess.
- analyze and roundrobin option and config handling reworked.

### Fixed

- Reserve time handling for time controls without 100% reserve
  replacement (thanks to Hippo).
- The gameroom interface is more resistant to network problems and game
  timeouts, and sets an error exit status where it used to exit normally.
- Removing silver pieces in the board module, and a check for too many
  steps in a move.
- Engines are killed more reliably on Windows.

## [1.1] - 2010-07-18

### Added

- roundrobin: Bayeselo-compatible PGN output (thanks to Jeff Bacher), more
  game information in the PGN file, game length reporting, and game time
  and move limits.

### Changed

- Engine processes are started through the shell, so engine command lines
  are parsed as usual.
- Moves parsed from strings are fully checked for legality by default.

### Fixed

- Wins at the game time limit are assigned by the current rules.
- `check_step()` and `piece_at()` in the board module (fixes by Rabbits).
- roundrobin no longer crashes when no time control is given.

## [1.0] - 2010-01-26

### Added

- analyze: an option to not search the position, and engine options sent
  after the position.
- roundrobin: configurable communication method and logging, and the time
  spent reported after each round.
- gameroom: retries when fetching the permanent game id after a game, and
  the side can be given as g/w on the command line.
- Examples in the AEI protocol document.

### Fixed

- roundrobin works with engines older than AEI version 1 again, and
  handles time controls with an unlimited maximum reserve.
- analyze errors with move lists and missing file names.

## 1.0beta1 - 2009-11-02

First tagged release.

[Unreleased]: https://github.com/Janzert/AEI/compare/1.5.0...HEAD
[1.5.0]: https://github.com/Janzert/AEI/compare/1.4.1...1.5.0
[1.4.1]: https://github.com/Janzert/AEI/compare/1.4...1.4.1
[1.4]: https://github.com/Janzert/AEI/compare/1.3...1.4
[1.3]: https://github.com/Janzert/AEI/compare/1.2...1.3
[1.2]: https://github.com/Janzert/AEI/compare/1.1...1.2
[1.1]: https://github.com/Janzert/AEI/compare/1.0...1.1
[1.0]: https://github.com/Janzert/AEI/compare/1.0beta1...1.0
