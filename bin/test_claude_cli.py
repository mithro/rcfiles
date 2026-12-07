#!/usr/bin/env python3
"""Tests for bin/claude-cli and the claude-profile block of bash/include/path.

Run with:
    uv run python bin/test_claude_cli.py
Exits non-zero if any case fails; prints one line per case. Scratch files go
under the repository's tmp/, never /tmp.
"""

import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "claude-cli")
PATH_INCLUDE = os.path.join(os.path.dirname(HERE), "bash", "include", "path")
TMP_ROOT = os.path.join(os.path.dirname(HERE), "tmp")

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else ": " + detail))
    if not ok:
        failures.append(name)


def executable(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, 0o755)


def run(home, path, *args):
    env = {"HOME": home, "PATH": path}
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def main():
    os.makedirs(TMP_ROOT, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix="test_claude_cli_") as home:
        # A stand-in for /usr/bin/claude-profile, and the launcher link to it
        # in the directory that is first on PATH.
        profile = os.path.join(home, "usr", "claude-profile")
        executable(profile, "#!/bin/sh\necho LAUNCHER\nexit 2\n")
        first = os.path.join(home, ".local", "claude-profile", "bin")
        os.makedirs(first)
        os.symlink(profile, os.path.join(first, "claude"))
        real = os.path.join(home, "real", "claude")
        executable(real, '#!/bin/sh\necho "REAL $CLAUDE_CONFIG_DIR $*"\n')
        path = first + ":" + os.path.dirname(real) + ":/usr/bin:/bin"

        proc = run(home, path, "--where")
        check(
            "--where skips the claude-profile link",
            proc.stdout.strip() == real,
            proc.stdout + proc.stderr,
        )
        check("--where exits 0", proc.returncode == 0)

        proc = run(home, path, "mcp", "list")
        check(
            "runs the real binary with the arguments",
            proc.stdout.strip() == "REAL  mcp list",
            proc.stdout + proc.stderr,
        )

        # Not on PATH at all (a systemd unit): the installer's place is found.
        installed = os.path.join(home, ".local", "bin", "claude")
        executable(installed, "#!/bin/sh\necho INSTALLED\n")
        proc = run(home, first + ":/usr/bin:/bin", "--version")
        check(
            "falls back to ~/.local/bin/claude",
            proc.stdout.strip() == "INSTALLED",
            proc.stdout + proc.stderr,
        )

        os.unlink(installed)
        proc = run(home, first + ":/usr/bin:/bin", "--where")
        check(
            "--where exits 1 when only the launcher exists",
            proc.returncode == 1 and proc.stdout == "",
            proc.stdout,
        )
        proc = run(home, first + ":/usr/bin:/bin", "--version")
        check(
            "exits 127 with a message when there is none",
            proc.returncode == 127 and "not installed" in proc.stderr,
            proc.stderr,
        )

        # bash/include/path: the launcher's directory ends up first, once.
        for label, start in (
            ("absent", "/usr/bin:/bin"),
            ("already last", "/usr/bin:/bin:" + first),
            ("already in the middle", "/usr/bin:" + first + ":/bin"),
        ):
            proc = subprocess.run(
                ["bash", "-c", '. "$1"; echo "$PATH"', "bash", PATH_INCLUDE],
                env={"HOME": home, "PATH": start},
                capture_output=True,
                text=True,
                check=False,
            )
            parts = proc.stdout.strip().split(":")
            check(
                f"path include puts the launcher first, once ({label})",
                parts[0] == first
                and parts.count(first) == 1
                and "" not in parts
                and "/usr/bin" in parts
                and "/bin" in parts,
                proc.stdout + proc.stderr,
            )

        os.unlink(os.path.join(first, "claude"))
        proc = subprocess.run(
            ["bash", "-c", '. "$1"; echo "$PATH"', "bash", PATH_INCLUDE],
            env={"HOME": home, "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        check(
            "path include adds nothing without the launcher",
            first not in proc.stdout,
            proc.stdout,
        )

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
