#!/usr/bin/env python3
"""Tests that every kind of shell finds claude-profile's `claude` first.

bash/bash_profile (~/.bash_profile) and zsh/zshenv (~/.zshenv) put
~/.local/claude-profile/bin ahead of Claude Code's own ~/.local/bin/claude
and of a /usr/local/bin/claude. Each case starts a real shell in a fake home
laid out as setup.sh leaves it, with a Debian-style ~/.profile, and asks it
`command -v claude`.

Run with:
    uv run python bin/test_login_path.py
Exits non-zero if any case fails; prints one line per case. The zsh cases are
skipped, and say so, where zsh is not installed. Scratch files go under the
repository's tmp/, never /tmp.
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TMP_ROOT = os.path.join(REPO, "tmp")

# The PATH part of Debian's and Ubuntu's /etc/skel/.profile: it sources
# ~/.bashrc first, then puts ~/bin and ~/.local/bin ahead of everything.
DEBIAN_PROFILE = """\
if [ -n "$BASH_VERSION" ]; then
    if [ -f "$HOME/.bashrc" ]; then
        . "$HOME/.bashrc"
    fi
fi
if [ -d "$HOME/bin" ] ; then
    PATH="$HOME/bin:$PATH"
fi
if [ -d "$HOME/.local/bin" ] ; then
    PATH="$HOME/.local/bin:$PATH"
fi
"""

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else ": " + detail))
    if not ok:
        failures.append(name)


def executable(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod(path, 0o755)


def make_home(root):
    """A home as setup.sh leaves it, plus a system bin with its own claude."""
    home = os.path.join(root, "home")
    os.makedirs(home)
    os.symlink(REPO, os.path.join(home, "rcfiles"))
    os.symlink(
        os.path.join(REPO, "bash", "bash_profile"), os.path.join(home, ".bash_profile")
    )
    os.symlink(os.path.join(REPO, "zsh", "zshenv"), os.path.join(home, ".zshenv"))
    with open(os.path.join(home, ".profile"), "w") as f:
        f.write(DEBIAN_PROFILE)
    # ~/.bashrc as far as PATH goes: bash_aliases sources bash/include/*.
    with open(os.path.join(home, ".bashrc"), "w") as f:
        f.write('. "$HOME/rcfiles/bash/include/path"\n')
    # The hosts' ~/.zshrc is one line, `. "$HOME/.local/bin/env"`: uv's, which
    # puts ~/.local/bin first unless it is already on PATH.
    with open(os.path.join(home, ".zshrc"), "w") as f:
        f.write('. "$HOME/.local/bin/env"\n')
    os.makedirs(os.path.join(home, ".local", "bin"))
    with open(os.path.join(home, ".local", "bin", "env"), "w") as f:
        f.write(
            'case ":${PATH}:" in\n    *:"$HOME/.local/bin":*) ;;\n    *) export PATH="$HOME/.local/bin:$PATH" ;;\nesac\n'
        )
    executable(os.path.join(home, ".local", "bin", "claude"))  # Claude Code's own
    executable(os.path.join(home, ".local", "claude-profile", "bin", "claude"))
    os.makedirs(os.path.join(home, "bin"))
    sysbin = os.path.join(root, "usr-local-bin")
    executable(os.path.join(sysbin, "claude"))  # as /usr/local/bin/claude on the ten64s
    return home, sysbin


def which_claude(home, sysbin, argv):
    env = {"HOME": home, "TERM": "dumb", "PATH": sysbin + ":/usr/bin:/bin"}
    r = subprocess.run(
        argv + ["command -v claude"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=home,
    )
    return r.returncode, r.stdout.strip().splitlines()[-1:] or [""], r.stderr


def main():
    os.makedirs(TMP_ROOT, exist_ok=True)
    root = tempfile.mkdtemp(prefix="test_login_path.", dir=TMP_ROOT)
    try:
        home, sysbin = make_home(root)
        want = os.path.join(home, ".local", "claude-profile", "bin", "claude")
        cases = [
            ("bash login (bash -l)", ["bash", "-l", "-c"]),
            ("bash login and interactive (bash -li)", ["bash", "-l", "-i", "-c"]),
            ("bash interactive (bash -i)", ["bash", "-i", "-c"]),
        ]
        if shutil.which("zsh"):
            cases += [
                ("zsh command, as ssh runs one (zsh -c)", ["zsh", "-c"]),
                (
                    "zsh interactive, with the hosts' ~/.zshrc (zsh -i)",
                    ["zsh", "-i", "-c"],
                ),
            ]
        else:
            print("SKIP zsh cases: zsh is not installed")
        for name, argv in cases:
            code, got, err = which_claude(home, sysbin, argv)
            check(
                name,
                code == 0 and got[0] == want,
                f"exit {code}, got {got[0]!r}, want {want!r}; stderr {err.strip()!r}",
            )

        # The order the rest of PATH keeps: ~/bin, then ~/.local/bin, ahead of the system's.
        env = {"HOME": home, "TERM": "dumb", "PATH": sysbin + ":/usr/bin:/bin"}
        r = subprocess.run(
            ["bash", "-l", "-c", 'echo "$PATH"'],
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=home,
        )
        parts = r.stdout.strip().split(":")
        ok = (
            parts[:1] == [os.path.join(home, ".local", "claude-profile", "bin")]
            and parts.count(os.path.join(home, ".local", "claude-profile", "bin")) == 1
            and os.path.join(home, ".local", "bin") in parts
            # Debian's /etc/profile sets PATH outright, dropping the stand-in
            # for /usr/local/bin; Ubuntu's leaves it.
            and (
                sysbin not in parts
                or parts.index(os.path.join(home, ".local", "bin"))
                < parts.index(sysbin)
            )
        )
        check(
            "bash login PATH: claude-profile once and first, ~/.local/bin before the system",
            ok,
            r.stdout.strip(),
        )
        if shutil.which("zsh"):
            for name, opts in (
                ("zsh", []),
                ("zsh with KSH_ARRAYS", ["-o", "ksharrays"]),
            ):
                r = subprocess.run(
                    ["zsh", *opts, "-c", 'echo "$PATH"'],
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    cwd=home,
                )
                parts = r.stdout.strip().split(":")
                ok = (
                    parts[:3]
                    == [
                        os.path.join(home, ".local", "claude-profile", "bin"),
                        os.path.join(home, "bin"),
                        os.path.join(home, ".local", "bin"),
                    ]
                    and parts.count(
                        os.path.join(home, ".local", "claude-profile", "bin")
                    )
                    == 1
                    and parts[3:] == (sysbin + ":/usr/bin:/bin").split(":")
                )
                check(
                    f"{name} PATH: claude-profile, ~/bin, ~/.local/bin, then the system",
                    ok,
                    r.stdout.strip(),
                )

        # A shell started from one: PATH is inherited, and the directory must
        # still be there once, and first.
        cp_dir = os.path.join(home, ".local", "claude-profile", "bin")
        nested = [
            (
                "bash login in a bash login",
                ["bash", "-l", "-c", 'bash -l -c "echo \\$PATH"'],
            )
        ]
        if shutil.which("zsh"):
            nested.append(("zsh in a zsh", ["zsh", "-c", 'zsh -c "echo \\$PATH"']))
            nested.append(
                ("zsh in a bash login", ["bash", "-l", "-c", 'zsh -c "echo \\$PATH"'])
            )
        for name, argv in nested:
            r = subprocess.run(
                argv,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
                cwd=home,
            )
            parts = r.stdout.strip().split(":")
            check(
                f"{name}: claude-profile once and first",
                parts[:1] == [cp_dir] and parts.count(cp_dir) == 1,
                r.stdout.strip(),
            )

        # Without claude-profile's symlink, nothing is put first.
        os.remove(want)
        code, got, err = which_claude(home, sysbin, ["bash", "-l", "-c"])
        check(
            "bash login without the symlink: Claude Code's own",
            got[0] == os.path.join(home, ".local", "bin", "claude"),
            f"got {got[0]!r}",
        )
        if shutil.which("zsh"):
            code, got, err = which_claude(home, sysbin, ["zsh", "-c"])
            check(
                "zsh without the symlink: Claude Code's own",
                got[0] == os.path.join(home, ".local", "bin", "claude"),
                f"got {got[0]!r}",
            )
    finally:
        shutil.rmtree(root)
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    main()
