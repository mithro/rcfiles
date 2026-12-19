#!/usr/bin/python3
"""Open the usual kitty terminals at login.

  1. A kitty attached to the local tmux (`tmux -L main`, a clone of the
     shared `default` session group, same as tmux/zprofile does).
  2. If the ssh key is not in the ssh-agent yet, a kitty running `ssh-add`
     for it; this script waits for that window to finish.
  3. One kitty per HOST running the equivalent of
         while true; do ssh -A HOST; sleep 30; done

Usage:
    login-terminals.py [--dry-run] [--key PATH] HOST [HOST ...]

A terminal that is already running (from an earlier run of this script) is
not opened again, so re-running this only fills in the missing ones.

Run from an XDG autostart entry (~/.config/autostart/login-terminals.desktop),
which is also where the host list lives.

The shebang is /usr/bin/python3 on purpose: this is started by the desktop
session and must not depend on whichever python is first on PATH.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
DEFAULT_KEY = os.path.join(HOME, ".ssh", "keys", "new_misc_key")
# The stable agent socket every tmux pane uses (see tmux-server.service).
FRONT_SOCK = os.path.join(HOME, ".ssh", "agent", "front.sock")
RECONNECT_DELAY = 30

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
    out = subprocess.run(
        ["ssh-keygen", "-l", "-f", key + ".pub"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return out.split()[1]


def key_loaded(key):
    """True if KEY's fingerprint is listed by the ssh-agent."""
    fingerprint = key_fingerprint(key)
    # rc 1 = agent has no identities, rc 2 = cannot reach the agent.
    listing = subprocess.run(
        ["ssh-add", "-l"], check=False, capture_output=True, text=True
    )
    if listing.returncode == 2:
        sys.stderr.write(listing.stderr)
    return any(fingerprint in line.split()[1:2] for line in listing.stdout.splitlines())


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
    """Runs inside the key-loading kitty: retry ssh-add until KEY is loaded."""
    while not key_loaded(key):
        print(f"{key} is not in the ssh-agent ({os.environ.get('SSH_AUTH_SOCK')}).")
        result = subprocess.run([ssh_add_wrapper(), key], check=False)
        if result.returncode != 0:
            try:
                input("ssh-add failed; Enter to retry, Ctrl-C to give up: ")
            except (KeyboardInterrupt, EOFError):
                return 1
    return 0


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
    print("+", " ".join(argv), flush=True)
    if dry_run:
        return 0
    if wait:
        return subprocess.run(argv, check=False).returncode
    subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("hosts", nargs="*", metavar="HOST")
    parser.add_argument(
        "--key",
        default=DEFAULT_KEY,
        help="private key that must be in the agent (%(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the kitty commands instead of running them",
    )
    parser.add_argument("--tmux", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--load-key", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ssh-loop", metavar="HOST", help=argparse.SUPPRESS)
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

    spawn("tmux", ["--tmux"], args.dry_run)

    if not args.hosts:
        return 0

    if key_loaded(args.key):
        print(f"{args.key} already in the ssh-agent")
    else:
        spawn(
            "ssh-add " + os.path.basename(args.key),
            ["--key", args.key, "--load-key"],
            args.dry_run,
            wait=True,
        )
        if not args.dry_run and not key_loaded(args.key):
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
