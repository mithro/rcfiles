# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository Overview

This is a personal dotfiles repository (rcfiles) containing configuration files and utilities for setting up a development environment across multiple machines. The repository uses a hostname-aware linking system to support machine-specific configuration overrides.

## Repository Location

The repository is expected to be cloned at `~/github/mithro/rcfiles` with a symlink at `~/rcfiles` pointing to it. This structure allows:
- The repository to be organized within the `~/github/mithro/` directory structure
- Backward compatibility with scripts that reference `~/rcfiles`
- The `setup.sh` script automatically creates the `~/rcfiles` symlink if it doesn't exist

To clone the repository:

```bash
mkdir -p ~/github/mithro
git clone <repository-url> ~/github/mithro/rcfiles
```

## Setup and Installation

The primary setup script is `setup.sh` at the repository root. To set up the environment:

```bash
cd ~/github/mithro/rcfiles
./setup.sh
```

This script:
1. Detects the repository location and creates `~/rcfiles` symlink if needed
2. Converts git remote origin from HTTPS to SSH format (github.com)
3. Initializes all git submodules recursively
4. Creates symlinks for configuration files from various directories (bash, git, vim, tmux, ssh, etc.) to `~/.{filename}`
5. Supports hostname-specific configuration overrides using suffixes like `-$HOSTNAME`, `-$DOMAIN`, or `-$BASE_DOMAIN`
6. Installs required packages (ascii, bpython, curl, git, htop, ipython3, mosh, tmux, zsh, and gitk for desktop systems). Every `apt-get` goes through `apt_get`, which never asks (setup.sh is often run with no one to answer, and dpkg left systemd half configured once over a configuration file question), and packages that are only nice to have through `apt_install_extra`, which installs nothing that would upgrade an installed package
7. Sets up SSH keys (either from a private git repository or generates local keys)
8. Clones `~/github/mithro/dot-claude` and runs its `install.py`, which links the Claude Code configuration into `~/.claude`
9. Links utilities from `bin/` to `~/bin/`
10. Builds YouCompleteMe's `ycm_core` for the Python that the host's Vim embeds (`vim_ycm`; it installs `vim-nox` where Vim has no Python 3). `vim/vimrc` leaves YouCompleteMe out wherever it is not built, so Vim starts without complaint before the build

The awesome window manager (`awesome/setup.sh`, some sixty desktop packages) is not part of the full run: `./setup.sh awesome` installs it.

## Architecture

### Configuration Linking System

The `linkit()` function in `setup.sh` implements a hostname-aware configuration system:
- Base configuration files are in directories like `bash/`, `git/`, `tmux/`, `vim/`
- Files can have hostname-specific overrides with suffixes: `-$BASE_DOMAIN`, `-$DOMAIN`, or `-$HOSTNAME`
- If override files exist, they are appended to the base configuration
- Otherwise, the base file is symlinked directly to `~/.$FILENAME`
- An optional `<base>-postfix` file is appended **last**, after all host-specific parts (generated order: base → host parts → postfix). Used e.g. for the tmux plugin loader, which must load after host `status-right` overrides.

### Directory Structure

- `bash/`: Bash configuration with main `bash_aliases` file and additional scripts in `bash/include/`
- `bash/bash_profile` (`~/.bash_profile`) and `zsh/zshenv` (`~/.zshenv`): a plain `claude` runs claude-profile's launcher (`~/.local/claude-profile/bin/claude`, made by the claude_profile step) in every shell. `bash/include/path` puts that directory first for an interactive bash, but Debian's `~/.profile` sources `~/.bashrc` and then puts `~/bin` and `~/.local/bin` (Claude Code's own `claude`) back in front, so a login bash reads `~/.profile` and then `bash/include/path` again through `~/.bash_profile`. zsh is the login shell on the servers: `~/.zshenv` is the only file of the user's that the zsh ssh runs a command in reads (the ten64s also have a root-owned `/usr/local/bin/claude` linking to Claude Code's). Test with `bin/test_login_path.py`
- `bash/completion/`: Tab completion for `claude`, `claude-teleport`, `claude-resume` and `tmux`, lazy-loaded via `~/.local/share/bash-completion/completions/`. Option lists are never hand-written: `bin/claude-complete` asks the installed binaries. See `bash/completion/README.md`; test with `bin/test_completions.py`
- `git/`: Git configuration (`gitconfig`, `gitignore`)
- `vim/`: Vim configuration with Pathogen plugin manager and multiple plugins as git submodules in `vim/bundle/`
- `tmux/`: Tmux configuration with hostname-specific overrides; TPM vendored at `tmux/plugins/tpm` (plugins clone to `~/.tmux/plugins/`); plugin block in `tmux/tmux.conf-postfix` (appended by linkit after host parts)
- `ssh/`: SSH configuration with control socket persistence and hostname-specific settings
- `kitty/`: kitty terminal config; `ssh.conf` (symlinked to `~/.config/kitty/ssh.conf` by `kitty_conf()`) sets `share_connections no` so the ssh kitten doesn't override the `~/.ssh/config` ControlPath with its own `-o ControlPath=$XDG_RUNTIME_DIR/kssh-*` command-line injection; `select_word.py` (symlinked next to it) is a kitten for the double click bindings that selects a word without its trailing periods, turned on by two `mouse_map` lines in the unmanaged `kitty.conf` (see its docstring; tests in `bin/test_kitty_select_word.py`)
- `bin/`: Utility scripts symlinked to `~/bin/`
- `gdb/`: GDB configuration including gdb-dashboard submodule
- `awesome/`: Awesome window manager configuration, installed only by `./setup.sh awesome`
- `python/`: Python utility libraries
- `other/`, `package/`, `ack/`, `kicad/`, `munin/`, `xorg/`: Additional configuration directories

### Key Features

**Bash Environment:**
- Command logging: All bash commands are logged to `~/.shell_logs/${HOSTNAME}` with timestamps (see `bash/include/commands-log`)
- Go environment setup in `bash/include/go` with `GOPATH=~/gocode` and `GOROOT=~/go`
- Extensive aliases in `bash/bash_aliases` including safer rm, better ls/ps, git, and Google-specific workflows

**SSH Configuration:**
- Uses ControlMaster for connection multiplexing with sockets in `~/.ssh/tmp/`
- Inside kitty, `bash/include/kitty` aliases ssh to `kitten ssh`; `kitty/ssh.conf` disables the kitten's own connection sharing so the same `~/.ssh/tmp/` ControlPath applies there too
- Enables older ssh-rsa algorithms for compatibility
- Defines many host-specific configurations for personal servers, GitHub, GitLab, AWS, and TimVideos infrastructure
- SSH keys stored in `ssh/keys/` (not tracked in main repository)
- On server installations, authorized_keys are downloaded from `github.com/mithro.keys` with local `ssh/authorized_keys` appended if present
- **Agent multiplexing**: `ssh-agent-mux` provides a stable `SSH_AUTH_SOCK` (`~/.ssh/agent/mux.sock`) that multiplexes a local ssh-agent with the SSH-forwarded agent, surviving tmux reattach and SSH reconnect. Config in `ssh/ssh-agent-mux.toml`, startup logic in `tmux/zprofile`, ssh-add wrapper in `bin/ssh-add`. See `ssh/README.md` for architecture details.
- **Clipboard forward**: `*.mithis.com` connections forward the clipboard-over-ssh socket to the server's `~/.ssh/clipboard.sock`, one per server, which each connection that requests it takes over. Two `Match exec` guards decide who requests it: `ssh/bin/clipboard-forward-on-master` (only the ControlMaster), and `ssh/bin/ssh-batch-mode`, which reads the invoking ssh's command line from `/proc` and makes a `-o BatchMode=yes` connection (a script, cron job or agent) never request it and never become the master. `BatchMode` set in a config file is not seen. See `ssh/README.md`; test with `ssh/tests/test_clipboard_forward_batch_mode.py`

**Tmux Session Persistence:**
- TPM (tmux plugin manager) is a pinned git submodule at `tmux/plugins/tpm`; managed plugins live outside the repo in `~/.tmux/plugins/` via `TMUX_PLUGIN_MANAGER_PATH`
- go-tmux-saver (Go, installed from the welland apt repo) owns persistence: periodic saves via its user timer, restore on server start via `tmux-server.service` ExecStartPost, `prefix+M-s` save / `prefix+M-r` restore from its setup-managed `~/.config/go-tmux-saver/tmux.conf` (sourced last from the postfix)
- tmux-resurrect stays as the manual-only fallback (`prefix+M-S` save / `prefix+M-R` restore); tmux-continuum was removed 2026-08-29 (redundant autosave, and its restore re-created dead per-login grouped clones)
- Saves capture pane scrollback and relaunch whitelisted programs (resurrect defaults plus ssh, mosh-client, claude)
- The plugin block ships in `tmux/tmux.conf-postfix`, which `linkit` appends after the base config and all host-specific parts, so the plugin loader and the go-tmux-saver bindings run last
- `setup.sh` installs plugins headlessly via `tmux_plugins()`
- After a change to `tmux/tmux.conf*`, deploy it with `./setup.sh tmux_conf`: it regenerates `~/.tmux.conf` (`linkit tmux`) and has the persistent `tmux -L main` server read it (only that one: the other sockets are mostly throwaway test and review servers; `bin/tmux-reload-config` reloads every server). The full run only regenerates the file. `~/.tmux.conf` is a generated copy on every host, never a link (the postfix is always appended), so a `git pull` alone changes nothing. `linkit tmux` also re-links `~/.zprofile`, as the full run does. A reload resets `status-right`, so the postfix clears go-tmux-saver's `@gts_freshness_installed` marker before sourcing its snippet; otherwise the stale-save warning would be dropped until the server restarted
- `setup.sh` installs go-tmux-saver from its signed apt repo and runs `go-tmux-saver setup install`/`update` via `tmux_saver()` (after `tmux_persistence()`, which owns `tmux-server.service`)

**Vim Configuration:**
- Uses Pathogen for plugin management (`vim/bundle/vim-pathogen`)
- Includes plugins: YouCompleteMe, vim-go, syntastic, tagbar, vim-fugitive, ack.vim, vim-gitgutter
- Language-specific settings for Python, Go, C/C++, and RST
- Persistent undo in `~/.vim/undodir`
- Custom statusline, go configuration, and syntastic settings

**Claude Code Configuration:**
- `~/.claude` is a real directory holding Claude Code's own state; `~/github/mithro/dot-claude/install.py` links `settings.json`, `CLAUDE.md` and the status line script into it (until December 2026 `~/.claude` was a symlink to the whole checkout; `install.py --apply` migrates that)
- Contains Claude Code settings, hooks, and custom configurations
- Automatically cloned and symlinked during setup

**Shared Playwright MCP server (`playwright_mcp()`):**
- One sandboxed Playwright MCP server per host instead of the official plugin's per-session `npx @playwright/mcp@latest` (which left 13 idle copies on ten64)
- `systemd/user/playwright-mcp.socket` listens on `127.0.0.1:26271`; the first connection starts `playwright-mcp-proxy.service` (systemd-socket-proxyd), which pulls in `playwright-mcp.service` on `:26371`; both stop after 30 min idle (`StopWhenUnneeded=`)
- Pinned version (`PLAYWRIGHT_MCP_VERSION` in `setup.sh`) installed with npm into `~/.local/share/playwright-mcp`, with its own Chromium in `~/.cache/playwright-mcp/browsers`; bumping the version restarts a running server
- The server is sandboxed: cgroup limits (MemoryMax 2G, CPUQuota 200%, TasksMax 1024), a read-only system and home with only `~/.cache/playwright-mcp`, `~/local` and `~/github` writable, and NoNewPrivileges
- `setup.sh` registers it as user-scope HTTP server `playwright` (`claude mcp add`) and disables `playwright@claude-plugins-official`
- Traps: `--allowed-hosts` must name the front-door port (`:26271`, the proxy passes the Host header through), and `XDG_CACHE_HOME` must point into the writable cache (Playwright writes `ms-playwright/b` there, not under `PLAYWRIGHT_BROWSERS_PATH`)
- `bin/wait-listen.py` is the shared `ExecStartPost=` helper that holds the unit in "starting" until its port accepts connections
- Port plan, identical on every host: front doors `2627x` (M-C-P on a phone keypad), backends front + 100 — playwright 26271/26371, playwright-stealth 26272/26372, netgear 26273/26373 (below the Linux ephemeral range and clear of 8xxx dev servers)
- `mcp_socket_units NAME [EXTRA]` installs any socket → proxy → server stack and, when the unit text (or EXTRA, the pinned version) changed since the last run (`~/.local/state/rcfiles/NAME.fingerprint`), restarts the socket and stops the proxy + server — a running socket/server otherwise keeps its OLD ports. `claude_mcp_http NAME URL` registers or re-points a user-scope HTTP MCP server
- Not truly on-demand: every open Claude session holds a standalone MCP GET (SSE) stream, so `--exit-idle-time` only fires once no session is open at all
- Deploying a change to these units: get the base checkout (`~/github/mithro/rcfiles`, which `bin()` links `~/bin` from) onto an up-to-date master FIRST — the units run `~/bin/wait-listen.py` and `~/bin/playwright-mcp-*`, so running setup.sh from an older branch would swap working units for ones whose helpers are missing. The first run on a host bounces every MCP server once (no fingerprint yet): open browser tabs are lost, and Claude sessions re-initialize by themselves

**Shared headed ("stealth") Playwright MCP server (`playwright_stealth_mcp()`):**
- Only on hosts with `/usr/bin/google-chrome` plus Chrome Remote Desktop and/or TigerVNC (desktop). Same pattern on `127.0.0.1:26272` → `:26372`, same pinned install, drives the real headed google-chrome, `--isolated` (one Chrome, one context per session)
- `bin/playwright-mcp-pick-display.py` picks CRD display `:20` unless a process descended from another `claude` is an actual X client of `:20` (paired via `ss -xp`; merely having `DISPLAY=:20` does not count — the user manager exports it), else TigerVNC `:99`; a human connected over CRD is deliberately not a reason to fall back
- Trap: the decision runs as an UNSANDBOXED `ExecStartPre=+… --write %t/playwright-stealth-mcp/display`, and the sandboxed `ExecStart=… --exec` only reads it. A user-manager unit with mount sandboxing gets its own user namespace, and the kernel then denies it every other process's `/proc/PID/fd` and `/proc/PID/environ` (`ss -p` shows no owners) — a picker inside the sandbox silently sees nothing
- Contexts are seeded from `~/.config/playwright-mcp/stealth-storage-state.json` (created empty, 0600, never committed); `bin/playwright-mcp-export-storage-state.js` fills it from on-disk Chrome profiles

**Claude Code Remote Control server (`claude_remote_control()`):**
- The always-on hosts run `claude remote-control --name "NAME remote control"` as `claude-remote-control@NAME.service`, a lingering user service (starts at boot, no login needed), in the claude-profile profile `rc` (`~/.claude-rc`, account me@mith.ro, config `rc` from `bin/claude-profile-config.py`) and the empty directory `~/claude-rc`
- A host is switched on by logging the profile in (`claude-profile new rc`, the only interactive step; `setup.sh` then answers Claude Code's two consent questions for this profile: trust of `~/claude-rc` through the config's `trusted_folders`, and `remoteDialogSeen` in its `.claude.json`); until `~/.claude-rc/.credentials.json` exists `setup.sh` only links the unit files, and afterwards every run enables the service and its two timers. NAME is the instance already enabled on the host, else `hostname -f` without `.mithis.com`
- A restart takes the server's last session up again. Claude Code does that only when `~/.claude-rc/projects/*-claude-rc/bridge-pointer.json` was modified in about the last 4 hours, and otherwise makes a second session with the same title (messages sent by title then reach neither), so the unit's `ExecStartPre` touches that file. The limit is documented only for `--continue` (`claude remote-control --help`: "roughly the last 4 hours"), which the unit does not pass; that a plain start takes the session up again within the same limit, and that it goes by the file's modification time, are not documented: the binary has the message `[bridge:pointer] stale mtime, clearing`, and it was found by testing 2.1.352, with a record made 6 hours old and with a server really stopped for 5 hours. Longer gaps (a weekend) are untested: Claude Code may then make a new session anyway (the binary has `was archived. Starting a new session instead.` and `not found. It may have been archived or expired.`); archive the old one on claude.ai. `bin/test_claude_remote_control_unit.py` tests the line, not Claude Code
- Trap: a bad `bridge-pointer.json` no longer ages out. If the server does not come up on one: `systemctl --user stop claude-remote-control@NAME`, delete the file at once (the watchdog starts a stopped unit within 5 minutes; check afterwards that the file is gone or new), start the unit, and archive the old session on claude.ai
- Trap: `--name` only titles a session when it is made. After a change to it, type `/rename NEW NAME` once in each host's session; a restart keeps that title (seen on 2.1.352, not documented)
- `claude-remote-control-watchdog@NAME.timer` (every 5 min) runs `claude-profile remote watchdog`: starts the unit when it has stopped, and restarts it when the server holds no connection for two checks in a row while `api.anthropic.com:443` is reachable; it does nothing while offline. A restart that did not get the server connected is not repeated at once (20 min, doubling to 6 h), and the runs held back **exit 1 on purpose**, as does a run that cannot read the server's connections: a `failed` watchdog unit is a report to read (`journalctl --user -u 'claude-remote-control-watchdog@*'`: usually the login, also systemd not answering or a restart that failed), not a bug in the unit. The refresh fails while offline (its plugins update does)
- `claude-remote-control-refresh@NAME.timer` (hourly) pulls in `claude-update.service` first, then runs `claude-profile remote refresh`: `claude-profile apply rc`, `plugins update rc`, and a restart when the server runs an older Claude Code than the installed one (at once when its sessions are idle, after 24 h regardless)
- The logic lives in go-claude-profile (`claude-profile remote status|watchdog|refresh --unit UNIT PROFILE`, README section "A Remote Control server"); this repo only owns the units. Both timers' services skip themselves (`ExecCondition`) where the installed claude-profile is older than `0.0.post777` (the first build with the restart back-off; `CLAUDE_PROFILE_REMOTE_MIN` in `setup.sh` is the same number), and `setup.sh` warns about that and about a host still on the old `remote` profile. `claude-profile remote status --unit claude-remote-control@NAME.service rc` is the one-line health check
- Trap: a restart kills the unit's whole control group, so anything started from a remote session (a tmux server included) dies with it; start long jobs from a login shell
- Trap: the unit files are symlinks into this checkout, so pulling a change to them takes effect at the next `daemon-reload`/restart without `setup.sh` being run

**Netgear switch MCP server (`ngsw_mcp()`):**
- Runs only on hosts with `/usr/bin/ngsw-mcp` (python3-netgear-switch-library; in practice ten64). Uses the same socket → proxy → server pattern: `ngsw-mcp.socket` on `127.0.0.1:26273`, the server on `:26373`, used by dot-claude's `netgear-switch` plugin
- The site config (`~/.config/ngsw/inventory.toml`, `get-cred.sh`) is deliberately **not** in this public repo
- Not sandboxed like Playwright: `get-cred.sh` resolves switch passwords through `sudo` (gdoc2netcfg), which `NoNewPrivileges=` would break

## Git Submodules

The repository heavily uses git submodules for vim plugins and other tools. All submodules are defined in `.gitmodules`. After cloning, always run:

```bash
git submodule sync --recursive
git submodule update --recursive --init
```

## Testing Changes

When modifying configuration files:
1. Test the configuration file syntax if applicable (e.g., `bash -n` for bash scripts, `vim -u NONE -c 'source vimrc'` for vimrc)
2. For the linking system, verify that hostname-specific overrides work by checking if files with suffixes are properly concatenated
3. The setup script uses `set -e` and `set -x`, so any errors will cause it to exit

## Important Notes

- The repository is designed to be located at `~/github/mithro/rcfiles` with `~/rcfiles` as a symlink for backward compatibility
- The repository supports both server and desktop installations (detected via presence of `ubuntu-desktop` package)
- SSH keys are managed separately in a private repository (`rcfiles-sshkeys`) that must be cloned to `ssh/keys/`
- Configuration files may contain personal server hostnames and network topology
- The repository was designed for Ubuntu/Debian systems (uses apt-get, dpkg)
- If running from the correct location, `setup.sh` will automatically create the `~/rcfiles` symlink
