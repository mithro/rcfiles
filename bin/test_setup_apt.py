#!/usr/bin/env python3
"""Tests for setup.sh's apt_get and apt_install_extra, against stub programs.

setup.sh runs its steps when it is sourced, so the two functions are cut out
of it by name and run in a bash of their own, with stub `sudo`, `apt-get` and
`dpkg-query` first on PATH. Nothing is installed and no root is needed.

Run with:
    uv run python bin/test_setup_apt.py
Exits non-zero if any case fails; prints one line per case.
"""

import os
import re
import subprocess
import sys
import tempfile

# bin/ is on PATH via setup.sh's symlinks: leave no __pycache__ behind in it.
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
SETUP = os.path.join(HERE, "..", "setup.sh")

# `sudo` logs its arguments and what it could read on stdin, then succeeds.
SUDO = """#!/bin/sh
echo "sudo $*" >> "$STUB_LOG"
echo "stdin=[$(cat)]" >> "$STUB_LOG"
exit 0
"""

# `apt-get -s install ...` (no sudo) prints the plan in $STUB_PLAN.
APT_GET = """#!/bin/sh
echo "apt-get $*" >> "$STUB_LOG"
cat "$STUB_PLAN"
exit "${STUB_PLAN_STATUS:-0}"
"""

# Packages named in $STUB_INSTALLED are installed ("ii "), others not. NAME:multi
# is installed for two architectures, for which dpkg-query prints "ii ii ".
DPKG_QUERY = """#!/bin/sh
for last; do :; done
case " $STUB_INSTALLED " in
*" $last "*) printf 'ii ' ;;
*" $last:multi "*) printf 'ii ii ' ;;
*) printf 'un ' ;;
esac
"""


def function_source(name):
    """The text of `function NAME {` ... `}` in setup.sh."""
    with open(SETUP) as f:
        text = f.read()
    m = re.search(
        r"^function " + name + r" \{\n.*?^\}\n", text, re.DOTALL | re.MULTILINE
    )
    if not m:
        raise SystemExit(f"setup.sh has no function {name}")
    return m.group(0)


def run(tmp, call, plan="", plan_status=0, installed=""):
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir, exist_ok=True)
    for name, body in (
        ("sudo", SUDO),
        ("apt-get", APT_GET),
        ("dpkg-query", DPKG_QUERY),
    ):
        path = os.path.join(bindir, name)
        with open(path, "w") as f:
            f.write(body)
        os.chmod(path, 0o755)
    log = os.path.join(tmp, "log")
    if os.path.exists(log):
        os.unlink(log)
    plan_file = os.path.join(tmp, "plan")
    with open(plan_file, "w") as f:
        f.write(plan)
    script = (
        "set -e\n"
        + function_source("apt_get")
        + function_source("apt_install_extra")
        + call
        + "\n"
    )
    env = {
        "PATH": bindir + ":/usr/bin:/bin",
        "HOME": tmp,
        "STUB_LOG": log,
        "STUB_PLAN": plan_file,
        "STUB_PLAN_STATUS": str(plan_status),
        "STUB_INSTALLED": installed,
    }
    # Something on stdin that a question would read as its answer.
    proc = subprocess.run(
        ["bash", "-c", script],
        input="y\n",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = []
    if os.path.exists(log):
        with open(log) as f:
            calls = f.read().splitlines()
    return proc, calls


NEW_ONLY = """NOTE: This is only a simulation!
Inst tk8.6 (8.6.18-3 Debian:unstable [arm64])
Inst gitk (1:2.55.0-1 Debian:unstable [all])
Conf tk8.6 (8.6.18-3 Debian:unstable [arm64])
Conf gitk (1:2.55.0-1 Debian:unstable [all])
"""

UPGRADES = """NOTE: This is only a simulation!
Inst libsystemd0 [262.2-1] (263-1 Debian:unstable [arm64])
Inst systemd [262.2-1] (263-1 Debian:unstable [arm64])
Inst systemd-coredump (263-1 Debian:unstable [arm64])
"""

REMOVES = """NOTE: This is only a simulation!
Remv libfoo1 [1.0-1]
Inst libfoo1t64 (1.0-2 Debian:unstable [amd64])
Inst build-essential (12.12 Debian:unstable [amd64])
"""

APT_GET_SUDO = (
    "sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -y"
    " -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
)


def main():
    results = []

    def check(name, cond, detail=""):
        results.append(cond)
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else f": {detail}"))

    scratch = os.path.join(HERE, "..", "tmp")  # gitignored; never /tmp
    os.makedirs(scratch, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        proc, calls = run(tmp, "apt_get install tmux")
        check(
            "apt_get: no questions, local config files kept",
            calls[:1] == [APT_GET_SUDO + " install tmux"],
            calls,
        )
        check(
            "apt_get: stdin is /dev/null, not the caller's",
            calls[1:] == ["stdin=[]"],
            calls,
        )

        proc, calls = run(tmp, "apt_install_extra gitk", plan=NEW_ONLY)
        check(
            "extra: installs when nothing installed is upgraded",
            calls
            == ["apt-get -s install gitk", APT_GET_SUDO + " install gitk", "stdin=[]"],
            calls,
        )

        proc, calls = run(tmp, "apt_install_extra systemd-coredump", plan=UPGRADES)
        check(
            "extra: skips when it would upgrade installed packages",
            calls == ["apt-get -s install systemd-coredump"],
            calls,
        )
        check(
            "extra: says which packages it would upgrade",
            "libsystemd0 systemd;" in proc.stderr and proc.returncode == 0,
            (proc.returncode, proc.stderr),
        )

        proc, calls = run(
            tmp, "apt_install_extra cmake gitk", plan=NEW_ONLY, installed="cmake"
        )
        check(
            "extra: plans and installs only what is missing",
            calls
            == ["apt-get -s install gitk", APT_GET_SUDO + " install gitk", "stdin=[]"],
            calls,
        )

        proc, calls = run(tmp, "apt_install_extra build-essential", plan=REMOVES)
        check(
            "extra: skips when it would remove an installed package",
            calls == ["apt-get -s install build-essential"]
            and "libfoo1" in proc.stderr,
            (calls, proc.stderr),
        )

        proc, calls = run(tmp, "apt_install_extra libc6", installed="libc6:multi")
        check(
            "extra: a package installed for two architectures is installed",
            calls == [],
            calls,
        )

        proc, calls = run(tmp, "apt_install_extra cmake", installed="cmake")
        check(
            "extra: nothing to do when all are installed",
            calls == [] and proc.returncode == 0,
            (calls, proc.returncode),
        )

        proc, calls = run(
            tmp, "apt_install_extra nosuch; echo after", plan="E: no\n", plan_status=100
        )
        check(
            "extra: an unknown package is skipped, not fatal under set -e",
            calls == ["apt-get -s install nosuch"]
            and proc.stdout.endswith("after\n")
            and "nosuch" in proc.stderr,
            (calls, proc.stdout, proc.stderr),
        )

    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
