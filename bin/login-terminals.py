#!/usr/bin/python3
"""Open the usual kitty terminals at login.

  1. A kitty attached to the local tmux (`tmux -L main`, a clone of the
     shared `default` session group, same as tmux/zprofile does).
  2. If the ssh key is not in the ssh-agent yet, a kitty running `ssh-add`
     for it; this script waits for that window to finish.
  3. One kitty per HOST running the equivalent of
         while true; do ssh -A HOST; sleep 30; done

Usage:
    login-terminals.py [--dry-run] [--key PATH] [HOST ...]

With no HOST only the tmux terminal is opened, and the key is not looked at.

A terminal that is already running (from an earlier run of this script) is
not opened again, so re-running this only fills in the missing ones. Only one
run opens terminals at a time; a second one waits for the first.

Run from an XDG autostart entry (~/.config/autostart/login-terminals.desktop),
which is also where the host list lives.

The shebang is /usr/bin/python3 on purpose: this is started by the desktop
session and must not depend on whichever python is first on PATH.
"""

import argparse
import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
DEFAULT_KEY = os.path.join(HOME, ".ssh", "keys", "new_misc_key")
# The stable agent socket every tmux pane uses (see tmux-server.service).
FRONT_SOCK = os.path.join(HOME, ".ssh", "agent", "front.sock")
RECONNECT_DELAY = 30
# How long to wait for a new kitty to start its program.
STARTUP_WAIT = 15


class Problem(Exception):
    """Something the user has to fix; shown without a traceback."""


TMUX_ATTACH = [
    "tmux",
    "-L",
    "main",
    "new-session",
    "-t",
    "default",
    ";",
    "set-option",
    "destroy-unattached",
    "keep-last",
]


def ssh_add_wrapper():
    """~/bin/ssh-add sends mutating operations to the local agent when an
    ssh-agent-mux is in front; the session PATH may not include ~/bin."""
    wrapper = os.path.join(HOME, "bin", "ssh-add")
    if os.access(wrapper, os.X_OK):
        return wrapper
    return shutil.which("ssh-add") or "/usr/bin/ssh-add"


def key_fingerprint(key):
    """SHA256 fingerprint of KEY, read from the public half (no passphrase)."""
    result = subprocess.run(
        ["ssh-keygen", "-l", "-f", key + ".pub"],
        check=False,
        capture_output=True,
        text=True,
    )
    fields = result.stdout.split()
    if result.returncode != 0 or len(fields) < 2:
        raise Problem(
            f"cannot read the fingerprint of {key}.pub: {result.stderr.strip()}"
        )
    return fields[1]


LOADED, NOT_LOADED, NO_AGENT = "loaded", "not loaded", "no agent"


def key_state(key):
    """Whether the ssh-agent lists KEY: LOADED, NOT_LOADED or NO_AGENT."""
    fingerprint = key_fingerprint(key)
    # rc 1 = agent has no identities, rc 2 = cannot reach the agent.
    listing = subprocess.run(
        ["ssh-add", "-l"], check=False, capture_output=True, text=True
    )
    if listing.returncode == 2:
        sys.stderr.write(listing.stderr)
        return NO_AGENT
    if any(fingerprint in line.split()[1:2] for line in listing.stdout.splitlines()):
        return LOADED
    return NOT_LOADED


def kitty(title, command):
    return ["kitty", "--title", title, "--"] + command


def self_command(*args):
    return [os.path.abspath(__file__)] + list(args)


def already_running(*args):
    """True if one of this user's processes is this script run with ARGS.

    Every terminal's child is this script in one of its hidden modes
    (--tmux, --load-key, --ssh-loop HOST) and stays alive for as long as the
    terminal does, so its command line identifies the terminal exactly --
    unlike a bare `ssh HOST` or `tmux attach`, which the user may have started
    by hand for another purpose.
    """
    name = os.path.basename(__file__)
    want = list(args)
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = os.fsdecode(f.read()).split("\0")[:-1]
        except OSError:
            continue  # the process exited while we were looking
        for i, arg in enumerate(argv[:2]):  # [script] or [python, script]
            if os.path.basename(arg) == name and argv[i + 1 :] == want:
                return True
    return False


def cmd_tmux():
    """Runs inside the tmux kitty. Not an exec: this process staying alive
    is what already_running() looks for."""
    return subprocess.run(TMUX_ATTACH, check=False).returncode


def cmd_load_key(key):
    """Runs inside the key-loading kitty: retry ssh-add until KEY is loaded.

    Every attempt that does not end with the key listed stops to ask, so
    that nothing here can repeat without the user.
    """
    agent = os.environ.get("SSH_AUTH_SOCK")
    while True:
        state = key_state(key)
        if state == LOADED:
            return 0
        if state == NO_AGENT:
            problem = f"cannot reach the ssh-agent ({agent})"
        else:
            print(f"{key} is not in the ssh-agent ({agent}).")
            if subprocess.run([ssh_add_wrapper(), key], check=False).returncode != 0:
                problem = "ssh-add failed"
            elif key_state(key) == LOADED:
                return 0
            else:
                # ~/bin/ssh-add adds to the local agent; the one listed here
                # is the mux in front of it, which may be down.
                problem = f"ssh-add added the key, but the ssh-agent ({agent}) does not list it"
        try:
            input(f"{problem}; Enter to retry, Ctrl-C to give up: ")
        except EOFError:
            print()
            return 1


def cmd_ssh_loop(host):
    """Runs inside a host kitty: ssh, and reconnect 30s after it exits."""
    # `kitten ssh` is what the interactive `ssh` alias runs inside kitty; it
    # installs the xterm-kitty terminfo on the remote end.
    ssh = ["kitten", "ssh"] if shutil.which("kitten") else ["ssh"]
    try:
        while True:
            rc = subprocess.run(ssh + ["-A", host], check=False).returncode
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            print(
                f"[{stamp}] ssh {host} exited ({rc}); "
                f"reconnecting in {RECONNECT_DELAY}s (Ctrl-C to stop)"
            )
            time.sleep(RECONNECT_DELAY)
    except KeyboardInterrupt:
        return 130


def spawn(title, mode_args, dry_run, wait=False):
    """Open a kitty titled TITLE running this script with MODE_ARGS, unless
    such a terminal is already running."""
    if already_running(*mode_args):
        print(f"already running, not reopening: {title}", flush=True)
        return 0
    argv = kitty(title, self_command(*mode_args))
    print("+", shlex.join(argv), flush=True)
    if dry_run:
        return 0
    if wait:
        return subprocess.run(argv, check=False).returncode
    terminal = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL)
    # The terminal counts as running only once kitty has started its program;
    # wait for that, so that the next run to look finds it.
    deadline = time.monotonic() + STARTUP_WAIT
    while terminal.poll() is None and time.monotonic() < deadline:
        if already_running(*mode_args):
            break
        time.sleep(0.05)
    return 0


def one_at_a_time():
    """Wait until no other run of this script is opening terminals.

    Returns the lock, which is held until this process exits.
    """
    where = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(HOME, ".cache")
    os.makedirs(where, exist_ok=True)
    lock = open(os.path.join(where, "login-terminals.lock"), "w")  # noqa: SIM115
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(
            "another login-terminals is opening terminals; waiting for it", flush=True
        )
        fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def hostname(value):
    """A HOST argument: ssh would read one starting with "-" as an option."""
    if not value or value.startswith("-"):
        raise argparse.ArgumentTypeError(f"not a host name: {value!r}")
    return value


def main():
    try:
        return run()
    except Problem as e:
        sys.stderr.write(f"login-terminals: {e}\n")
        return 1
    except FileNotFoundError as e:  # a program that is not installed
        sys.stderr.write(f"login-terminals: cannot run {e.filename}: {e.strerror}\n")
        return 127
    except KeyboardInterrupt:
        return 130


def run():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("hosts", nargs="*", metavar="HOST", type=hostname)
    parser.add_argument(
        "--key",
        default=DEFAULT_KEY,
        help="private key that must be in the agent (%(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the kitty commands instead of running them "
        "(with a HOST, the ssh-agent is still asked whether the key is loaded)",
    )
    parser.add_argument("--tmux", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--load-key", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--ssh-loop", metavar="HOST", type=hostname, help=argparse.SUPPRESS
    )
    args = parser.parse_args()

    # The desktop session's SSH_AUTH_SOCK is not guaranteed to be the agent
    # tmux panes use; pin the same one so the key is loaded where it is used.
    if os.path.exists(FRONT_SOCK):
        os.environ["SSH_AUTH_SOCK"] = FRONT_SOCK

    if args.tmux:
        return cmd_tmux()
    if args.load_key:
        return cmd_load_key(args.key)
    if args.ssh_loop:
        return cmd_ssh_loop(args.ssh_loop)

    if not args.dry_run:
        lock = one_at_a_time()  # noqa: F841 - held until exit

    spawn("tmux", ["--tmux"], args.dry_run)

    if not args.hosts:
        return 0

    if key_state(args.key) == LOADED:
        print(f"{args.key} already in the ssh-agent")
    else:
        spawn(
            "ssh-add " + os.path.basename(args.key),
            ["--key", args.key, "--load-key"],
            args.dry_run,
            wait=True,
        )
        if not args.dry_run and key_state(args.key) != LOADED:
            sys.stderr.write(
                f"{args.key} still not in the ssh-agent; "
                "not opening the ssh terminals\n"
            )
            return 1

    for host in args.hosts:
        spawn(host, ["--ssh-loop", host], args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
