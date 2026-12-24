# SSH Configuration

## Files

| File | Deployed to | Purpose |
|------|-------------|---------|
| `config` | `~/.ssh/config` | SSH client config (ControlMaster, host-specific settings) |
| `authorized_keys` | Appended to `~/.ssh/authorized_keys` | Public keys for server installs |
| `authorized_keys.<short-hostname>` | Appended to `~/.ssh/authorized_keys` on that host only | Keys one server alone should accept (`authorized_keys.big-storage`: the rrsync-restricted `claude-sessions-backup` keys) |
| `keys/` | `~/.ssh/keys/` | Private keys (separate repo: `rcfiles-sshkeys`) |
| `ssh-agent-mux.toml` | `~/.config/ssh-agent-mux/ssh-agent-mux.toml` | Mux daemon config |
| `bin/ssh-add` | `~/bin/ssh-add` | ssh-add wrapper for mux compatibility |

## Agent Multiplexing (ssh-agent-mux)

### Problem

SSH agent forwarding (`ssh -A`) creates an ephemeral socket per connection. Inside tmux, existing panes cache the old `SSH_AUTH_SOCK` path, breaking SSH operations after reconnecting.

### Architecture

```
SSH_AUTH_SOCK = ~/.ssh/agent/mux.sock
                        |
                  ssh-agent-mux
                   /            \
          local.sock      forwarded-agent.sock
              |                    |
        local ssh-agent      symlink -> sshd socket
        (persistent)         (updated each login)
```

ssh-agent-mux is a read-only multiplexer: it forwards `list-keys` and `sign` requests to all backends, returning the union of available keys. It does not support `add`/`remove`/`lock` — those go directly to the local agent.

### Key Files

**`ssh-agent-mux.toml`** — Mux daemon configuration:
- Listens on `~/.ssh/agent/mux.sock`
- Backends: `~/.ssh/agent/local.sock` and `~/.ssh/forwarded-agent.sock`
- Missing backends are silently skipped (forwarded agent may not exist)

**`bin/ssh-add`** — Wrapper around `/usr/bin/ssh-add`:
- Read-only flags (`-l`, `-L`, `-E`): Pass through to `SSH_AUTH_SOCK` (the mux)
- Mutating operations (add key, `-d`, `-D`, `-x`, `-X`): Redirected to `~/.ssh/agent/local.sock`

**`../tmux/zprofile`** — Login hook (runs on SSH login, before tmux):
- Repoints the forwarded agent symlink at this login's sshd socket, but **only
  if this login actually has a working forwarded agent** (see Design Decisions)
- Ensures systemd user services are started (`systemctl --user start`)
- Waits for mux socket to appear
- Serialized with `flock` to prevent races from concurrent SSH logins
- Writes debug logs to `~/.ssh/agent/zprofile.<pid>.log`

### Systemd Services

Agent processes run as systemd user services (with linger enabled so they
persist between SSH sessions):

- `ssh-agent.service` — Local ssh-agent with per-PID socket indirection.
  Uses `~/bin/ssh-agent-start.sh` wrapper for atomic `local.sock` symlink.
- `ross-williams-ssh-agent-mux.service` — Installed by `ssh-agent-mux --install-service`.
  Drop-in override adds `Restart=always`, `LimitCORE=infinity`, and ssh-agent ordering.

Core dumps from ssh-agent-mux are captured by `systemd-coredump` (viewable with `coredumpctl`).

Useful commands:
```bash
systemctl --user status ssh-agent ross-williams-ssh-agent-mux
journalctl --user -u ssh-agent -u ross-williams-ssh-agent-mux
coredumpctl list ssh-agent-mux
```

### Installation

The `ssh-agent-mux` binary is installed by `setup.sh`:
```bash
# In setup.sh — downloads ARM64/AMD64 binary to ~/bin/
ssh_agent_mux
```

Config symlink is also created by `setup.sh`:
```bash
mkdir -p ~/.config/ssh-agent-mux
ln -sf "$RCFILES/ssh/ssh-agent-mux.toml" ~/.config/ssh-agent-mux/ssh-agent-mux.toml
```

`setup.sh` also installs the systemd unit files (`ssh-agent.service` and the
`ross-williams-ssh-agent-mux.service` drop-in override) and enables linger for
the current user (`loginctl enable-linger`) so the services persist across
SSH sessions.

### Design Decisions

- **Per-PID sockets** (`local.<pid>.sock` with `local.sock` symlink): Prevents killing an orphan agent from deleting the active agent's socket (ssh-agent unlinks its `-a` path on SIGTERM).
- **Atomic symlinks** (`ln -s tmp.$$ && mv -f`): Prevents races when multiple SSH sessions update the forwarded agent symlink simultaneously.
- **`9>&-` on daemon launches**: The flock block uses fd 9; without closing it, child daemons inherit the lock and hold it forever, hanging subsequent logins.
- **`/proc/PID/comm` validation**: A plain `ssh-agent` accidentally bound to `mux.sock` satisfies "PID alive + socket exists" but doesn't multiplex. Checking the process name catches this.
- **Only a working forward may repoint `forwarded-agent.sock`** ("last login *with a working forward* wins"): a login without one leaves the symlink alone, and repairs it to `local.sock` only when it is dangling or absent. **A mosh login always has a dead forward**: `mosh` runs `ssh <host> mosh-server new ...`, mosh-server daemonises, and the launcher ssh exits — at which point sshd unlinks the forwarded agent socket it created. The orphaned mosh-server still carries that dead path and hands it to the login shell, so `SSH_AUTH_SOCK` is non-empty but names a socket that no longer exists. Before this rule, connecting a mosh session repointed the symlink at the local agent and silently stripped the forwarded keys out of the mux for a *still-connected* `ssh -A` session.

### Tests

`ssh/tests/test_forwarded_agent_symlink.py` runs the real, unmodified
`tmux/zprofile` against a sandbox `$HOME` (with PATH stubs for `tmux` and
`systemctl`) and asserts on the resulting symlink, covering each case above:

```bash
uv run ssh/tests/test_forwarded_agent_symlink.py
```

## Clipboard Forwarding (clipboard-over-ssh)

`config` forwards the local clipboard-over-ssh socket to `*.mithis.com` hosts:

```
RemoteForward ~/.ssh/clipboard.sock ~/.ssh/clipboard-over-ssh.sock
StreamLocalBindUnlink yes
```

There is one `~/.ssh/clipboard.sock` per server, and whichever connection
requests the forward unlinks the one already there and binds its own; sshd
removes it again when that connection ends. So the forward is requested only
by the connection that should own it. Two `Match exec` helpers in `bin/`
decide that:

| Connection | Clipboard forward | ControlMaster |
|------------|-------------------|---------------|
| Interactive, no master socket yet | yes | becomes the master |
| Interactive, master socket exists | no (reuses the master's) | slave |
| Batch mode (`-o BatchMode=yes`) | never | never the master; slave if one exists |

- **`bin/clipboard-forward-on-master`** — succeeds only for the first
  (master) connection to a host, and never for a batch-mode one.
- **`bin/ssh-batch-mode`** — succeeds when the ssh evaluating the config was
  started with `BatchMode=yes` on its command line. ssh_config cannot match on
  an option's value, so it reads the command line of its ancestor `ssh`
  process from `/proc`. `BatchMode` set in a config file is not seen, and
  neither is batch mode on the hop to a jump host (`-J`, `ProxyJump`): ssh
  starts that as an ssh of its own, without the user's `-o` options. It never
  forwards the clipboard (`-W` clears forwardings), but it can become the jump
  host's ControlMaster.

Batch-mode connections are scripts, cron jobs and agents: not where the
clipboard is wanted. Before they were excluded, one made while no master
existed on this machine took the socket from whichever interactive session
owned it (one from another machine, say) and left nothing when it finished.
They are also kept from becoming the master, because an interactive connection
made while such a master was running would be its slave: no clipboard, and
killed along with the script.

```bash
uv run ssh/tests/test_clipboard_forward_batch_mode.py
```
