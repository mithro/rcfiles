#!/usr/bin/env python3
"""Tests for login-terminals.py: the kitty terminals opened at login.

stdlib-only; run with:  uv run python bin/test_login_terminals.py

Nothing here opens a window or talks to a real ssh-agent, tmux or host. The
script runs with a scratch HOME and a PATH that holds only stub `kitty`,
`tmux`, `ssh`, `ssh-add` and `ssh-keygen` programs, which log how they were
called. It runs under another file name, so that the terminals this machine
really has open are not mistaken for the test's.
"""

import ast
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "login-terminals.py")
TMP = os.path.join(os.path.dirname(HERE), "tmp")
os.makedirs(TMP, exist_ok=True)
PYTHON = "/usr/bin/python3"

# Every stub logs its arguments, one call per line, to $STUB_DIR/NAME.log.
STUB_HEAD = f"""#!{PYTHON}
import os, subprocess, sys, time
d = os.environ["STUB_DIR"]
name = os.path.basename(sys.argv[0])
with open(os.path.join(d, name + ".log"), "a") as f:
    f.write(repr(sys.argv[1:]) + "\\n")
def setting(key, default=""):
    try:
        return open(os.path.join(d, key)).read().strip()
    except FileNotFoundError:
        return default
"""

STUBS = {
    # Like kitty: runs the command after "--" and lives as long as it does.
    "kitty": """
time.sleep(float(setting("kitty-delay", "0")))
sys.exit(subprocess.call(sys.argv[sys.argv.index("--") + 1:]))
""",
    "tmux": "time.sleep(60)\n",
    "ssh": "sys.exit(255)\n",
    "ssh-keygen": """
pub = sys.argv[sys.argv.index("-f") + 1]
if not os.path.exists(pub):
    sys.stderr.write(pub + ": No such file or directory\\n")
    sys.exit(255)
print("256 SHA256:TESTFINGERPRINT test@test (ED25519)")
""",
    # agent: "up" or "down". add: what adding a key does ("ok", "fail", or
    # "unseen": succeeds, but the agent that is listed never shows the key).
    "ssh-add": """
listing = os.path.join(d, "listing")
if "-l" in sys.argv:
    if setting("agent", "up") == "down":
        sys.stderr.write("Error connecting to agent: No such file or directory\\n")
        sys.exit(2)
    keys = setting("listing")
    if not keys:
        print("The agent has no identities.")
        sys.exit(1)
    print(keys)
    sys.exit(0)
how = setting("add", "ok")
if how == "fail":
    sys.exit(1)
if how == "ok":
    with open(listing, "w") as f:
        f.write("256 SHA256:TESTFINGERPRINT test@test (ED25519)\\n")
print("Identity added: " + sys.argv[-1])
""",
}

LOADED = "256 SHA256:TESTFINGERPRINT test@test (ED25519)\n"


class Sandbox:
    """A scratch HOME with the stubs on PATH and the script under a test name."""

    def __init__(self, without=()):
        self.dir = tempfile.mkdtemp(prefix="login-terminals-", dir=TMP)
        self.bin = os.path.join(self.dir, "stubs")
        os.makedirs(self.bin)
        for name, body in STUBS.items():
            if name in without:
                continue
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(STUB_HEAD + body)
            os.chmod(path, 0o755)
        self.script = os.path.join(self.dir, f"lt-test-{os.getpid()}.py")
        os.symlink(SCRIPT, self.script)
        self.key = os.path.join(self.dir, "key")
        self.set("key.pub", "ssh-ed25519 AAAA test@test\n")
        self.runs = 0
        self.env = {
            "PATH": self.bin,
            "HOME": self.dir,
            "XDG_RUNTIME_DIR": self.dir,
            "STUB_DIR": self.dir,
            "LANG": "C",
        }

    def set(self, name, value):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(value)

    def log(self, name):
        try:
            with open(os.path.join(self.dir, name + ".log")) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def start(self, *args):
        """Start the script. Its output goes to files, not pipes: the stub
        terminals it leaves running would hold a pipe open."""
        self.runs += 1
        files = [
            os.path.join(self.dir, f"{name}-{self.runs}") for name in ("out", "err")
        ]
        with open(files[0], "w") as out, open(files[1], "w") as err:
            proc = subprocess.Popen(
                [self.script, "--key", self.key, *args],
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
            )
        proc.files = files
        return proc

    def finish(self, proc, timeout=20):
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        texts = []
        for name in proc.files:
            with open(name) as f:
                texts.append(f.read())
        out, err = texts
        if proc.returncode == -signal.SIGKILL:
            raise AssertionError(
                f"still running after {timeout}s: {out[-300:]}{err[-300:]}"
            )
        return proc.returncode, out, err

    def run(self, *args, timeout=20):
        return self.finish(self.start(*args), timeout)

    def opened(self):
        """The title of every kitty that was started, in order."""
        return [ast.literal_eval(line)[1] for line in self.log("kitty")]

    def close(self):
        """Stop everything started from this sandbox, then remove it."""
        me = os.getpid()
        for _ in range(3):
            for pid in os.listdir("/proc"):
                if not pid.isdigit() or int(pid) == me:
                    continue
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as f:
                        cmdline = os.fsdecode(f.read())
                    if self.dir in cmdline:
                        os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    continue
            time.sleep(0.1)
        shutil.rmtree(self.dir)


def case(name, fn):
    box = Sandbox(**getattr(fn, "sandbox", {}))
    try:
        fn(box)
    except AssertionError as e:
        print(f"FAIL {name}: {e}")
        return False
    except Exception as e:  # noqa: BLE001 - report it and still clean up
        print(f"FAIL {name}: {e!r}")
        return False
    finally:
        box.close()
    print(f"ok   {name}")
    return True


def no_traceback(err):
    assert "Traceback" not in err, err[-600:]


# ------------------------------------------------------------------ terminals


def test_opens_tmux_and_one_terminal_per_host(box):
    box.set("listing", LOADED)
    rc, out, err = box.run("hostA", "hostB")
    assert rc == 0, (rc, out, err)
    assert box.opened() == ["tmux", "hostA", "hostB"], box.opened()
    deadline = time.time() + 5
    while len(box.log("ssh")) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert sorted(box.log("ssh")) == ["['-A', 'hostA']", "['-A', 'hostB']"], box.log(
        "ssh"
    )


def test_a_second_run_opens_nothing_new(box):
    box.set("listing", LOADED)
    box.run("hostA")
    rc, out, err = box.run("hostA", "hostB")
    assert rc == 0, (rc, out, err)
    assert box.opened() == ["tmux", "hostA", "hostB"], box.opened()


def test_runs_that_overlap_open_each_terminal_once(box):
    # kitty takes a second to start its program, so a check made by another
    # run in that second finds nothing running yet.
    box.set("listing", LOADED)
    box.set("kitty-delay", "1")
    procs = [box.start("hostA"), box.start("hostA")]
    time.sleep(0.3)
    procs.append(box.start("hostA"))
    for proc in procs:
        box.finish(proc, timeout=30)
    assert sorted(box.opened()) == ["hostA", "tmux"], box.opened()


def test_no_hosts_opens_only_tmux_and_does_not_ask_the_agent(box):
    rc, out, err = box.run()
    assert rc == 0, (rc, out, err)
    assert box.opened() == ["tmux"], box.opened()
    assert box.log("ssh-add") == [], box.log("ssh-add")


def test_dry_run_opens_nothing(box):
    box.set("listing", LOADED)
    rc, out, err = box.run("--dry-run", "hostA")
    assert rc == 0, (rc, out, err)
    assert box.opened() == [], box.opened()
    assert "--ssh-loop hostA" in out, out


# ------------------------------------------------------------------- the key


def test_loads_the_key_first_then_opens_the_hosts(box):
    rc, out, err = box.run("hostA")
    assert rc == 0, (rc, out, err)
    assert box.opened() == ["tmux", "ssh-add key", "hostA"], box.opened()


def test_no_host_terminals_when_the_key_does_not_load(box):
    box.set("add", "fail")
    rc, out, err = box.run("hostA")
    assert rc == 1, (rc, out, err)
    assert box.opened() == ["tmux", "ssh-add key"], box.opened()
    no_traceback(err)


def adds(box):
    return [line for line in box.log("ssh-add") if "-l" not in line]


def test_load_key_stops_to_ask_when_the_agent_never_shows_the_key(box):
    # ssh-add works (the wrapper adds to the local agent) but the agent that
    # is listed is another one. Asking again at once would never end.
    box.set("add", "unseen")
    rc, out, err = box.run("--load-key", timeout=5)
    assert rc == 1, (rc, out, err)
    assert len(adds(box)) == 1, adds(box)
    assert "does not list it" in out, out


def test_load_key_does_not_add_to_an_agent_it_cannot_reach(box):
    box.set("agent", "down")
    rc, out, err = box.run("--load-key", timeout=5)
    assert rc == 1, (rc, out, err)
    assert adds(box) == [], adds(box)
    assert "cannot reach the ssh-agent" in out, out


def test_load_key_succeeds_when_ssh_add_does(box):
    rc, out, err = box.run("--load-key", timeout=5)
    assert rc == 0, (rc, out, err)
    assert len(adds(box)) == 1, adds(box)


# -------------------------------------------------------------------- errors


def test_a_missing_public_key_is_an_error_message(box):
    os.remove(box.key + ".pub")
    rc, out, err = box.run("hostA")
    assert rc == 1, (rc, out, err)
    no_traceback(err)
    assert "key.pub" in err, err
    assert "hostA" not in box.opened(), box.opened()


def test_a_missing_program_is_an_error_message(box):
    rc, out, err = box.run()
    assert rc != 0, (rc, out, err)
    no_traceback(err)
    assert "kitty" in err, err


test_a_missing_program_is_an_error_message.sandbox = {"without": ("kitty",)}


def test_missing_ssh_in_a_host_terminal_is_an_error_message(box):
    rc, out, err = box.run("--ssh-loop", "hostA", timeout=5)
    assert rc != 0, (rc, out, err)
    no_traceback(err)
    assert "ssh" in err, err


test_missing_ssh_in_a_host_terminal_is_an_error_message.sandbox = {"without": ("ssh",)}


def test_a_host_that_looks_like_an_option_is_refused(box):
    box.set("listing", LOADED)
    for hosts in (["--", "-oProxyCommand=evil"], [""], ["good", ""]):
        rc, out, err = box.run(*hosts)
        assert rc == 2, (hosts, rc, out, err)
        no_traceback(err)
    assert box.opened() == [], box.opened()
    rc, out, err = box.run("--ssh-loop=", timeout=5)
    assert rc == 2, (rc, out, err)
    assert box.opened() == [], box.opened()


def main():
    cases = [(n[5:], f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    ok = [case(name, fn) for name, fn in cases]
    print("PASS" if all(ok) else "FAILED")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
