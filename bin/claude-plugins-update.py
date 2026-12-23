#!/usr/bin/env python3
"""Refresh every Claude Code marketplace and update every user-scope plugin.

Run by setup.sh's `claude` step. Plugins never update themselves, so one
installed in January stays on that version until something updates it. In
2026 that cost a laptop months of transcripts: episodic-memory 1.0.15 bundled
an old Claude Code that ignored cleanupPeriodDays (see
dot-claude/etc-claude-code/README.md), and the fix had shipped long before.

A plugin that fails to update is reported, and the script exits 1 after it
has tried every plugin.
"""

import json
import os
import subprocess
import sys

# Not `claude`: where claude-profile is set up that name is its launcher,
# which cannot run without a terminal (see bin/claude-cli).
CLAUDE_CLI = os.path.join(os.path.dirname(os.path.realpath(__file__)), "claude-cli")


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False).returncode


def user_plugins(claude):
    out = subprocess.run(
        [claude, "plugin", "list", "--json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    # Claude Code's built-in plugins (NAME@builtin) come with Claude Code and
    # update with it; `plugin update` answers "not found" for each of them.
    return [
        p["id"]
        for p in json.loads(out)
        if p.get("scope") == "user" and not p["id"].endswith("@builtin")
    ]


def main():
    claude = CLAUDE_CLI
    if (
        subprocess.run([claude, "--where"], check=False, capture_output=True).returncode
        != 0
    ):
        print("claude-plugins-update: claude not installed, skipping")
        return 0
    failed = []
    if run([claude, "plugin", "marketplace", "update"]) != 0:
        failed.append("marketplace update")
    for plugin in user_plugins(claude):
        if run([claude, "plugin", "update", "--scope", "user", plugin]) != 0:
            failed.append(plugin)
    if failed:
        print("claude-plugins-update: failed: " + ", ".join(failed), file=sys.stderr)
        return 1
    print("claude-plugins-update: done (restart Claude Code to apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
