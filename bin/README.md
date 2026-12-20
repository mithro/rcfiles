# Utility Scripts

This directory contains utility scripts that are symlinked to `~/bin/` during setup.

## Scripts

### Git Utilities

- **`git-branch-squash`** - Squash commits in a git branch
- **`git-fetch-all`** - Fetch from all git remotes
- **`git-credential-stop`** - Stop git credential helper

### Chrome/Browser

- **`chrome-personal.sh`** - Launch Chrome with personal profile
- **`chrome-work.sh`** - Launch Chrome with work profile
- **`chrome-profiles.py`** - Report every Chrome profile on the machine: running browser and root pid, Chrome sign-in, sync, a stale or inconsistent `SingletonLock`, the Claude in Chrome extension's state, and which password store (basic, keyring or portal) each user-data-dir's cookies and logins are encrypted with (table, Markdown or `--json`; read-only). Tests: `uv run python bin/test_chrome_profiles.py`

### Claude Code

- **`claude-cli`** - Run Claude Code's own `claude`, never claude-profile's launcher (for scripts: the launcher ignores `CLAUDE_CONFIG_DIR` and cannot run without a terminal). Tests: `uv run python bin/test_claude_cli.py`
- **`claude-profile-config.py`** - Write the shared part of claude-profile's `config.json`: the accounts and the work-type configs (`code`, `infra`, `docs`, `minimal`) and project configs (`wafer-space`, `fpgas-online`), made from the plugins `~/.claude/settings.json` switches on. Tests: `uv run python bin/test_claude_profile_config.py`

### Development Tools

- **`findpython.py`** - Find Python interpreters on the system
- **`json_pp`** - Pretty-print JSON files
- **`xmlsort`** - Sort XML files

### Display/Monitor

- **`external-monitor.sh`** - Configure external monitor setup
- **`mirror-monitor.sh`** - Mirror display to external monitor
- **`xcursorclamp`** - Clamp cursor to specific display

### System Utilities

- **`eog`** - Eye of GNOME image viewer wrapper
- **`fastcomplete`** - Fast bash completion helper
- **`out`** - Output helper utility
- **`login-terminals.py`** - Open the login kitty terminals: one attached to the local tmux, then (after loading `new_misc_key` into the ssh-agent if it is missing) one `ssh -A HOST` reconnect loop per host argument. Run from `~/.config/autostart/login-terminals.desktop`, which holds the host list; `--dry-run` prints the kitty commands. A terminal that is already open is not opened again, and only one run opens terminals at a time. Tests (stub programs only, no windows): `uv run python bin/test_login_terminals.py`
- **`tmux-open-path`** - Ctrl+click a file path (`PATH` or `PATH:LINE`) in a tmux pane to open it in `$VISUAL`/`$EDITOR`, in a popup over the window; a file that is not text goes to `xdg-open`. Every other Ctrl+click is passed on to the program in the pane, as is every click in a pane running ssh or mosh. `tmux.conf` runs `tmux-open-path --install` to bind it. Tests: `uv run python bin/test_tmux_open_path.py`

Tests for things outside `bin/` also live here so `make test` finds them: `test_kitty_select_word.py` covers `kitty/select_word.py`, the kitty kitten that makes a double click leave out a word's trailing periods.

### Specialized Tools

- **`recover-sqlite.py`** - Recover corrupted SQLite databases
- **`fix-chrome-sqlite.sh`** - Fix Chrome's SQLite databases
- **`ppa-upload.sh`** - Upload packages to Ubuntu PPA
- **`setup-xilinx.sh`** - Setup Xilinx FPGA tools
- **`setup-conda.sh`** - Setup Conda Python environment
- **`triplej`** - Triple J radio utility

### Data Processing

- **`csv_bulletproof.py`** - Robust CSV file processing

## Usage

After running `setup.sh`, all scripts are available in your PATH via symlinks in `~/bin/`.

Example:
```bash
git-fetch-all        # Fetch from all remotes in current git repo
json_pp file.json    # Pretty-print JSON file
```
