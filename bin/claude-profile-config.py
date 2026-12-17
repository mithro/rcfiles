#!/usr/bin/env python3
"""Write the shared part of claude-profile's config.json: accounts and configs.

    claude-profile-config.py            show what would change
    claude-profile-config.py --apply    write it

Run by setup.sh's `claude_profile` step. ~/.config/claude-profile/config.json
is written by claude-profile too (`profiles`, an account's colour) and holds
what differs per host (`chromes`, `profiles`), so this script changes two
keys only and keeps every other key as it finds it:

- `accounts`: the three accounts and their colours, added where missing. An
  account already there keeps its entry, colour included.
- `configs`: one per kind of work. A profile made from one
  (`claude-profile new --config code NAME`) loads only the plugins that kind
  of work needs; `claude-profile doctor` says when a profile has drifted
  from its config and `claude-profile apply NAME` brings it back. A config
  of another name (one a host added for itself) is kept.

Every config is `from: default`: the profile gets ~/.claude's settings.json,
which is dot-claude's, with the plugins outside the config's set switched
off. The sets are below. A plugin that settings.json switches on and no set
names is an error, so a newly enabled plugin has to be placed on purpose
rather than landing in every config, and so is a set naming a plugin that
settings.json no longer switches on.

Each config also links the profile's `rules` to ~/.claude/rules, where a
host's own instructions live (rules/host.md), so they reach every profile.

A project config (PROJECTS below) is a work-type config plus what one project
needs that settings.json does not have: plugins from the project's own
marketplace, and the account its profiles log in to (left out for a project
worked on under several accounts). `claude-profile new fpgas-online` picks
the config of that name by itself.
"""

import argparse
import json
import os
import pathlib
import sys

# Each account's colour. For the last two, `light` and `dark` are the top and
# the accent of a swatch of Chrome's theme picker, and `xterm` is the terminal
# colour that looks like it: the colours `claude-profile colour ACCOUNT green`
# and `... navy` give (go-claude-profile's docs/chrome-theme-colours.md has
# the table). The account's claude-chrome Chromes have a frame of that colour;
# in dark mode, the same swatch picked in the everyday Chrome gives its window
# only a faint tint of it.
ACCOUNTS = [
    {
        # Orange: the hue of the "Work" profile's theme.
        "email": "me@mith.ro",
        "color": {"light": "#c8842c", "dark": "#e0a458", "xterm": 208},
    },
    {
        # Chrome's Green: row 2, 1st swatch.
        "email": "claude@mith.ro",
        "color": {"light": "#23501b", "dark": "#a0d490", "xterm": 70},
    },
    {
        # Chrome's Navy: row 1, 3rd swatch.
        "email": "claude@wafer.space",
        "color": {"light": "#1f467e", "dark": "#aac7ff", "xterm": 68},
    },
]

# In every config: the guard hooks, the conventions, the output style, and the
# nested-chrome skill and hooks.
EVERYWHERE = {
    "hook-block-tmp-creation@mithro-personal",
    "hook-block-stderr-to-null@mithro-personal",
    "hook-safe-force-push@mithro-personal",
    "hook-block-ssh-hash-hostnames@mithro-personal",
    "hook-block-ssh-unsafe-options@mithro-personal",
    "hook-block-inline-scripts@mithro-personal",
    "hook-block-gitconfig-safe-directory@mithro-personal",
    "hook-block-megacommits@mithro-personal",
    "my-conventions@mithro-personal",
    "nested-chrome@mithro-personal",
    "explanatory-output-style@claude-plugins-official",
}

SETS = {
    # Software development.
    "code": {
        "superpowers@claude-plugins-official",
        "code-review@claude-plugins-official",
        "feature-dev@claude-plugins-official",
        "commit-commands@claude-plugins-official",
        "code-simplifier@claude-plugins-official",
        "claude-md-management@claude-plugins-official",
        "github-repo-setup@mithro-personal",
        "background-tasks@mithro-personal",
        "episodic-memory@superpowers-marketplace",
    },
    # Network, hardware and sysadmin work.
    "infra": {
        "superpowers@claude-plugins-official",
        "commit-commands@claude-plugins-official",
        "netgear-switch@mithro-personal",
        "background-tasks@mithro-personal",
        "episodic-memory@superpowers-marketplace",
    },
    # Writing and Google Workspace.
    "docs": {
        "document-skills@anthropic-agent-skills",
        "google-sheets@mithro-personal",
        "writing-sourced-docs@mithro-personal",
        "google-multi-account@anthropic-plugin-directory",
        "google-drive-markdown@anthropic-plugin-directory",
        "frontend-design@claude-plugins-official",
        "episodic-memory@superpowers-marketplace",
    },
    # Coordinators, quick questions, and the base of `rc` below.
    "minimal": set(),
}

# A project's config: the set of the work-type config named by `base`, then
# the project's own plugins and marketplaces, its account, and (`settings`,
# a JSON file beside this script) more settings.json keys of its own. A project
# without `account` is worked on under more than one account: each of its
# profiles is created with the account named on the command line.
PROJECTS = {
    # Chip design, and the business around it: run spreadsheets, shipping,
    # documentation. Its plugins are ones settings.json switches on, so their
    # marketplaces are known already.
    "wafer-space": {
        "base": "code",
        "account": "claude@wafer.space",
        "plugins": [
            "google-sheets@mithro-personal",
            "writing-sourced-docs@mithro-personal",
            "document-skills@anthropic-agent-skills",
        ],
        "marketplaces": {},
    },
    "fpgas-online": {
        "base": "code",
        "account": "claude@mith.ro",
        "plugins": ["fpgas-online@fpgas-online"],
        "marketplaces": {
            "fpgas-online": {
                "source": {"source": "github", "repo": "fpgas-online/fpgas.online-mcp"}
            },
        },
        # `autoMode`: what auto mode's permission check is told about the
        # project: its deploy target and hosts, what the user has approved for
        # good (deploys to welland.fpgas.online, restarting its Raspberry
        # Pis) and what still needs their word each time. Without it the check
        # sees an unknown production host and refuses each deploy.
        # `hooks`: each refusal is logged by the coordinator's script, on the
        # host that has it (desktop); elsewhere the hook does nothing.
        "settings": "claude-profile-fpgas-online.settings.json",
    },
    # Tiny Tapeout: shuttle and demo-board work.
    "tinytapeout": {"base": "code", "plugins": [], "marketplaces": {}},
    # Circuit boards: schematics, layout, fabrication quotes.
    "pcb": {"base": "code", "plugins": [], "marketplaces": {}},
    # GlobalFoundries 180 nm process and PDK work that is not wafer.space's.
    "gf180": {"base": "code", "plugins": [], "marketplaces": {}},
    # Xilinx FPGAs: Vivado installs and builds, Project X-Ray and U-Ray.
    "xray": {"base": "code", "plugins": [], "marketplaces": {}},
    # The evampire project (~/github/mithro/evampire).
    "evampire": {"base": "code", "plugins": [], "marketplaces": {}},
    # Not a project: the profile the always-on Remote Control server runs in
    # (systemd/user/claude-remote-control@.service). `claude-profile new rc`
    # makes it from this config and logs it in to this account, and the
    # hourly `claude-profile remote refresh` brings it back to it. The server
    # has no terminal to ask "trust this folder?" on, so its (empty) working
    # directory is trusted here.
    "rc": {
        "base": "minimal",
        "account": "me@mith.ro",
        "plugins": [],
        "marketplaces": {},
        "trusted_folders": ["~/claude-rc"],
    },
}

# Switched on in ~/.claude (the full set, for working on Claude Code itself)
# and deliberately in none of the configs.
DEFAULT_ONLY = {
    "hookify@claude-plugins-official",
    "claude-code-setup@claude-plugins-official",
    "superpowers-developing-for-claude-code@superpowers-marketplace",
    "superpowers-lab@superpowers-marketplace",
}


class Misplaced(Exception):
    """settings.json and the sets above disagree about a plugin."""


def build_configs(enabled_plugins):
    """The `configs` value for the plugins settings.json switches on."""
    enabled = sorted(name for name, on in enabled_plugins.items() if on)
    known = EVERYWHERE | DEFAULT_ONLY | set().union(*SETS.values())
    unplaced = [name for name in enabled if name not in known]
    if unplaced:
        raise Misplaced(
            "switched on in settings.json but in no set of "
            "claude-profile-config.py (add each to EVERYWHERE, a config's "
            "set, or DEFAULT_ONLY): " + ", ".join(unplaced)
        )
    gone = sorted(known - set(enabled))
    if gone:
        raise Misplaced(
            "named in claude-profile-config.py but not switched on in "
            "settings.json (remove each from the sets): " + ", ".join(gone)
        )
    configs = {}
    for name, extra in SETS.items():
        keep = EVERYWHERE | extra
        configs[name] = {
            "from": "default",
            "settings": {
                "enabledPlugins": {plugin: plugin in keep for plugin in enabled}
            },
            "links": {"rules": "~/.claude/rules"},
        }
    for name, project in PROJECTS.items():
        base = configs[project["base"]]
        configs[name] = {
            "from": "default",
            "settings": {
                "enabledPlugins": dict(base["settings"]["enabledPlugins"]),
                "extraKnownMarketplaces": project["marketplaces"],
            },
            "plugins": list(project["plugins"]),
            "links": dict(base["links"]),
        }
        if "settings" in project:
            own = pathlib.Path(__file__).with_name(project["settings"])
            for key, value in json.loads(own.read_text()).items():
                if key in configs[name]["settings"]:
                    raise Misplaced(f"{own.name} sets {key}, which the config sets already")
                configs[name]["settings"][key] = value
        if "account" in project:
            configs[name]["account"] = project["account"]
        if "trusted_folders" in project:
            configs[name]["trusted_folders"] = list(project["trusted_folders"])
    return configs


def merged(config, configs):
    """`config` with the shared accounts and configs; every other key kept."""
    result = dict(config)
    accounts = list(config.get("accounts", []))
    have = {entry["email"] if isinstance(entry, dict) else entry for entry in accounts}
    accounts.extend(entry for entry in ACCOUNTS if entry["email"] not in have)
    result["accounts"] = accounts
    result["configs"] = {**config.get("configs", {}), **configs}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="write the file")
    home = pathlib.Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    config_home = pathlib.Path(xdg) if os.path.isabs(xdg) else home / ".config"
    parser.add_argument(
        "--config",
        type=pathlib.Path,
        default=config_home / "claude-profile" / "config.json",
        help="claude-profile's config.json (default: %(default)s)",
    )
    parser.add_argument(
        "--settings",
        type=pathlib.Path,
        default=home / ".claude" / "settings.json",
        help="the settings.json the configs are made from (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    try:
        settings = json.loads(args.settings.read_text())
        config = json.loads(args.config.read_text()) if args.config.exists() else {}
        configs = build_configs(settings.get("enabledPlugins", {}))
    except (OSError, ValueError, Misplaced) as exc:
        print(f"claude-profile-config: {exc}", file=sys.stderr)
        return 1

    new = merged(config, configs)
    if new == config:
        print(f"claude-profile-config: {args.config} is up to date")
        return 0
    for key in ("accounts", "configs"):
        if new.get(key) != config.get(key):
            print(f"claude-profile-config: {key} differ in {args.config}")
    if not args.apply:
        print("claude-profile-config: nothing was written; run again with --apply")
        return 0
    args.config.parent.mkdir(parents=True, exist_ok=True)
    # Beside the file, then renamed over it: a reader never sees half a file.
    tmp = args.config.with_name(args.config.name + ".new")
    tmp.write_text(json.dumps(new, indent=2) + "\n")
    os.replace(tmp, args.config)
    print(f"claude-profile-config: wrote {args.config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
