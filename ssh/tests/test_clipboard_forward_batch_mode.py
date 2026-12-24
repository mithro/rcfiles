#!/usr/bin/env python3
"""Tests that batch-mode ssh connections leave the clipboard forward alone.

ssh/config forwards the clipboard-over-ssh socket to *.mithis.com hosts with

    RemoteForward ~/.ssh/clipboard.sock ~/.ssh/clipboard-over-ssh.sock
    StreamLocalBindUnlink yes

Whichever connection requests that forward unlinks the socket already on the
server and binds its own, and sshd removes it again when that connection ends.
A "ssh -o BatchMode=yes host command" from a script, a cron job or an agent
that did so took the clipboard away from the interactive session that owned
it (one from another machine, say), and left nothing behind when it finished.

The policy under test:

* a batch-mode connection never requests the clipboard forward;
* a batch-mode connection never becomes the ControlMaster, so an interactive
  connection made while it runs is not left a slave of a master that has no
  clipboard forward (it still reuses a master that already exists);
* everything else behaves as before: the first interactive connection is the
  master and forwards, later ones are slaves and do not.

The end-to-end tests run the real ssh against the real ssh/config with
"ssh -G", which evaluates every Match exec and prints the resulting options
without connecting anywhere.
"""

import importlib.machinery
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "ssh" / "config"
HELPER = REPO_ROOT / "ssh" / "bin" / "ssh-batch-mode"
# Sandboxes go in the repo-local, gitignored tmp/ rather than /tmp.
SCRATCH = REPO_ROOT / "tmp"

HOST = "testhost.mithis.com"
OTHER_HOST = "testhost.example.org"
FORWARD_SUFFIX = "/.ssh/clipboard.sock"

# ssh runs a Match exec through $SHELL. bash and zsh exec the command in place
# of themselves, dash forks it, so the helper sees a different process tree.
SHELLS = [s for s in ("/bin/sh", "/bin/bash", "/bin/zsh") if Path(s).exists()]


def load_helper():
    """Import the extension-less helper script as a module."""
    loader = importlib.machinery.SourceFileLoader("ssh_batch_mode", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def make_socket(path: Path) -> Path:
    """Create a real AF_UNIX socket file at path (see the sibling test file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cwd = Path.cwd()
    try:
        os.chdir(path.parent)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(path.name)
        sock.close()
    finally:
        os.chdir(cwd)
    return path


def make_sandbox(tmp: Path) -> tuple[Path, Path]:
    """Build a sandbox $HOME and a copy of ssh/config that runs this checkout.

    The config names its helpers as ~/rcfiles/ssh/bin/..., which is wherever
    the deployed checkout lives; point them at the tree under test instead.
    The Include of the machine-local ~/.ssh/config_extra is dropped.

    ${HOME} in the forward is replaced by a short fixed path: ssh rejects a
    socket path longer than sun_path (about 108 bytes) as a "Bad forwarding
    specification", and the sandbox $HOME, which the guard needs to find
    master sockets in, is longer than that inside a git worktree.
    """
    home = tmp / "home"
    (home / ".ssh" / "tmp").mkdir(parents=True)

    text = CONFIG.read_text()
    if "~/rcfiles/ssh/bin/" not in text:
        raise AssertionError("ssh/config no longer names its helpers as expected")
    text = text.replace("~/rcfiles/", f"{REPO_ROOT}/")
    text = text.replace("${HOME}/", "/sandbox-home/")
    lines = [ln for ln in text.splitlines() if not ln.startswith("Include ")]
    config = tmp / "config"
    config.write_text("\n".join(lines) + "\n")
    return home, config


def ssh_options(home: Path, config: Path, args: list[str], shell: str) -> dict:
    """Return the options "ssh -G" resolves for args, as {keyword: [values]}."""
    env = dict(os.environ, HOME=str(home), SHELL=shell)
    proc = subprocess.run(
        ["ssh", "-F", str(config), "-G", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"ssh -G {args} failed: {proc.stderr}")
    options: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        keyword, _, value = line.partition(" ")
        options.setdefault(keyword, []).append(value)
    return options


def forwards_clipboard(options: dict) -> bool:
    return any(
        value.split()[0].endswith(FORWARD_SUFFIX)
        for value in options.get("remoteforward", [])
    )


def expect(
    name: str, args: list[str], *, forward: bool, master: str, with_master=False
):
    """Build a scenario: ssh args -> clipboard forward or not, ControlMaster."""

    def run() -> bool:
        ok = True
        for shell in SHELLS:
            with tempfile.TemporaryDirectory(dir=SCRATCH) as td:
                home, config = make_sandbox(Path(td))
                if with_master:
                    user = os.environ.get("USER", "tim")
                    make_socket(home / ".ssh" / "tmp" / f"master--{user}@{HOST}:22")
                options = ssh_options(home, config, args, shell)
            got = (forwards_clipboard(options), options["controlmaster"][0])
            if got != (forward, master):
                ok = False
                print(f"FAIL  {name} [{shell}]")
                print(f"        ssh args: {args}")
                print(f"        expected: forward={forward} controlmaster={master}")
                print(f"        actual:   forward={got[0]} controlmaster={got[1]}")
        if ok:
            print(f"PASS  {name}")
        return ok

    return run


BATCH = {"forward": False, "master": "false"}
INTERACTIVE = {"forward": True, "master": "auto"}

END_TO_END = [
    expect(
        "interactive, no master: forwards and becomes master", [HOST], **INTERACTIVE
    ),
    expect(
        "interactive, master exists: slave does not re-forward",
        [HOST],
        forward=False,
        master="auto",
        with_master=True,
    ),
    expect(
        "-o BatchMode=yes: no forward, not master",
        ["-o", "BatchMode=yes", HOST],
        **BATCH,
    ),
    expect(
        "-oBatchMode=yes: no forward, not master", ["-oBatchMode=yes", HOST], **BATCH
    ),
    expect(
        "-o 'batchmode yes': no forward, not master",
        ["-o", "batchmode yes", HOST],
        **BATCH,
    ),
    expect(
        "BatchMode=yes after the host: no forward, not master",
        [HOST, "-o", "BatchMode=yes", "true"],
        **BATCH,
    ),
    expect(
        "BatchMode=yes with a master: still no forward",
        ["-o", "BatchMode=yes", HOST],
        with_master=True,
        **BATCH,
    ),
    expect(
        "-o BatchMode=no: treated as interactive",
        ["-o", "BatchMode=no", HOST],
        **INTERACTIVE,
    ),
    expect(
        "first BatchMode wins, as in ssh itself (no then yes)",
        ["-o", "BatchMode=no", "-o", "BatchMode=yes", HOST],
        **INTERACTIVE,
    ),
    expect(
        "BatchMode=yes in the REMOTE command is not an ssh option",
        [HOST, "ssh", "-o", "BatchMode=yes", "elsewhere"],
        **INTERACTIVE,
    ),
    expect(
        "batch mode to a host without the forward: not master",
        ["-o", "BatchMode=yes", OTHER_HOST],
        **BATCH,
    ),
    expect(
        "interactive to a host without the forward: unchanged",
        [OTHER_HOST],
        forward=False,
        master="auto",
    ),
]

# (ssh argv after "ssh", expected batch mode)
PARSER_CASES = [
    ([HOST], False),
    (["-o", "BatchMode=yes", HOST], True),
    (["-oBatchMode=yes", HOST], True),
    (["-o", "BATCHMODE = yes", HOST], True),
    (["-o", 'BatchMode "yes"', HOST], True),
    (["-o", "BatchMode=true", HOST], True),
    (["-o", "BatchMode=no", HOST], False),
    (["-o", "BatchMode=no", "-o", "BatchMode=yes", HOST], False),
    (["-o", "BatchMode=yes", "-o", "BatchMode=no", HOST], True),
    # Clustered flags, and option arguments that merely look like options.
    (["-qoBatchMode=yes", HOST], True),
    (["-AT", "-p", "22", "-o", "BatchMode=yes", HOST], True),
    (["-i", "-oBatchMode=yes", HOST], False),
    (["-l", "-o", "BatchMode=yes", HOST], False),
    (["-o", "ConnectTimeout=5", "-o", "BatchMode=yes", HOST], True),
    (["-o", "ProxyCommand=ssh -o BatchMode=yes jump -W %h:%p", HOST], False),
    # Options may follow the host; anything after the command starts may not.
    ([HOST, "-o", "BatchMode=yes"], True),
    ([HOST, "-o", "BatchMode=yes", "uptime"], True),
    ([HOST, "uptime", "-o", "BatchMode=yes"], False),
    ([HOST, "--", "-o", "BatchMode=yes"], False),
    (["--", HOST, "-o", "BatchMode=yes"], False),
    (["-o", "BatchMode=yes", "--", HOST], True),
    (["-o"], False),
    ([], False),
]


def test_parser() -> bool:
    helper = load_helper()
    ok = True
    for args, expected in PARSER_CASES:
        actual = helper.batch_mode_from_argv(["ssh", *args])
        if actual != expected:
            ok = False
            print(f"FAIL  parser: ssh {args} -> {actual}, expected {expected}")
    if ok:
        print(f"PASS  parser: {len(PARSER_CASES)} command lines")
    return ok


def test_helper_outside_ssh() -> bool:
    """Run by hand, with no ssh above it, the helper reports "not batch"."""
    proc = subprocess.run([str(HELPER)], capture_output=True, text=True, check=False)
    if proc.returncode == 1 and not proc.stderr:
        print("PASS  helper outside ssh exits 1 quietly")
        return True
    print(f"FAIL  helper outside ssh: exit {proc.returncode}, stderr {proc.stderr!r}")
    return False


def main() -> int:
    if shutil.which("ssh") is None:
        print("ssh not found", file=sys.stderr)
        return 2
    SCRATCH.mkdir(exist_ok=True)
    results = [test_parser(), test_helper_outside_ssh()]
    results += [run() for run in END_TO_END]
    passed, total = sum(results), len(results)
    print(f"\n{passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
