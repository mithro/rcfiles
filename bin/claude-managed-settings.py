#!/usr/bin/env python3
"""Install dot-claude's managed settings into /etc/claude-code.

    claude-managed-settings.py DOT_CLAUDE_DIR [--dest FILE] [--dry-run]

Claude Code reads /etc/claude-code/managed-settings.json in every process.
The copy to install is DOT_CLAUDE_DIR/etc-claude-code/managed-settings.json.

- Nothing installed: install it.
- Installed and identical: nothing to do.
- Installed and identical to an earlier version of the file in dot-claude's
  git history: replace it (an upgrade).
- Installed and matching no version: it was changed by hand. Print a diff,
  leave it, and exit 1.

Writing goes through `sudo install`, so it asks for a password where sudo does.
"""

import argparse
import difflib
import pathlib
import subprocess
import sys

RELATIVE = "etc-claude-code/managed-settings.json"


def earlier_versions(repo):
    """Every committed content of the file, newest first."""
    revs = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%H", "--", RELATIVE],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    for rev in revs:
        shown = subprocess.run(
            ["git", "-C", str(repo), "show", f"{rev}:{RELATIVE}"],
            capture_output=True,
            check=False,
        )
        if shown.returncode == 0:
            yield shown.stdout


def decide(source, installed, history):
    """'install', 'same', 'upgrade' or 'differs'. `installed` is None when absent."""
    if installed is None:
        return "install"
    if installed == source:
        return "same"
    if any(installed == old for old in history):
        return "upgrade"
    return "differs"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dot_claude", type=pathlib.Path)
    parser.add_argument(
        "--dest",
        type=pathlib.Path,
        default=pathlib.Path("/etc/claude-code/managed-settings.json"),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="say what would be done, change nothing"
    )
    args = parser.parse_args()

    src = args.dot_claude / RELATIVE
    if not src.is_file():
        print(f"{src} is missing; nothing to install", file=sys.stderr)
        return 1
    source = src.read_bytes()
    installed = args.dest.read_bytes() if args.dest.exists() else None
    action = decide(source, installed, earlier_versions(args.dot_claude))
    if action == "same":
        return 0
    if action == "differs":
        print(
            f"Warning: {args.dest} matches no version of {src}; not overwriting:",
            file=sys.stderr,
        )
        sys.stderr.writelines(
            difflib.unified_diff(
                installed.decode(errors="replace").splitlines(keepends=True),
                source.decode(errors="replace").splitlines(keepends=True),
                str(args.dest),
                str(src),
            )
        )
        return 1
    print(("Installing " if action == "install" else "Upgrading ") + str(args.dest))
    if args.dry_run:
        return 0
    return subprocess.run(
        ["sudo", "install", "-D", "-m", "0644", str(src), str(args.dest)], check=False
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
