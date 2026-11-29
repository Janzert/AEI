# AEI Readme

This package provides a specification for the Arimaa Engine Interface (AEI).
It also includes some tools for using engines that implement AEI. Including an
interface to the arimaa.com gameroom. A full description of AEI can be found in
the file `AEI_PROTOCOL.md`.

The scripts included for working with an AEI engine are:

- `analyze` - A simple script that runs an engine and has it search a given position or move sequence.
- `gameroom` - AEI controller that connects to the arimaa.com gameroom and plays a game.
- `invite_controller` - Keeps a bot logged in to the arimaa.com gameroom lobby so players can invite it, and plays the invitations whose time control and rated setting it allows.
- `postal_controller` - Keeps a bot making moves as needed in any postal games it is a participant in.
- `pyrimaa_tests` - Test runner utility.
- `roundrobin` - Plays engines against each other in a round robin tournament.
- `simple_engine` - Very basic AEI engine, just plays random step moves.

Basic examples of using the scripts can be found in the file `USAGE.md`, and
`gameroom_example.cfg` shows the settings for `gameroom`, `postal_controller`
and `invite_controller`.

The pyrimaa package also includes modules implementing the controller side of
the AEI protocol (`aei.py`), the Arimaa position representation (as bitboards
in `board.py`), local games between two engines with time controls
(`game.py`), and a few utility functions for handling Arimaa timecontrols
(`util.py`).

Other documents:

- `ENGINE_MANIFEST.md` - Draft format for an engine manifest, a JSON file
  published with an engine release that tells a controller where to download
  the engine, how to start it and what options it takes.
- `CHANGELOG.md` - Changes in each release.

## Installation

### For CLI Tools (Recommended)

If you just want to use the command-line tools, install with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install aei
```

This creates an isolated environment for the AEI tools and makes them available in your PATH automatically. You can immediately run commands like `analyze`, `gameroom`, `roundrobin`, etc. without managing virtual environments.

### For Library Usage or Traditional Installation

If you need to import `pyrimaa` modules in your own Python code (for example, to use `pyrimaa.aei`, `pyrimaa.board`, or `pyrimaa.util`), use:

```bash
uv pip install aei
```

Or install from a source directory checkout:

```bash
uv pip install .
```

Or skipping `uv` and using plain `pip`:

```bash
pip install aei
```

### For Development

If you're contributing to the AEI project, install in editable mode:

```bash
uv pip install -e .
```

Or with pip:

```bash
pip install -e .
```

To run the tests and the linter as CI does:

```bash
uv run pyrimaa_tests
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .
```

