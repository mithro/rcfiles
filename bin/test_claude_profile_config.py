#!/usr/bin/env python3
"""Tests for bin/claude-profile-config.py.

Run with:
    uv run python bin/test_claude_profile_config.py
Exits non-zero if any case fails; prints one line per case. Scratch files go
under the repository's tmp/, never /tmp.
"""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "claude-profile-config.py")
TMP_ROOT = os.path.join(os.path.dirname(HERE), "tmp")

spec = importlib.util.spec_from_file_location("claude_profile_config", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else ": " + str(detail)))
    if not ok:
        failures.append(name)


def all_enabled():
    known = mod.EVERYWHERE | mod.DEFAULT_ONLY | set().union(*mod.SETS.values())
    plugins = dict.fromkeys(known, True)
    plugins["switched-off@somewhere"] = False
    return plugins


def run(tmp, *args):
    return subprocess.run(
        [
            sys.executable,
            SCRIPT,
            "--config",
            os.path.join(tmp, "config.json"),
            "--settings",
            os.path.join(tmp, "settings.json"),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def main():
    configs = mod.build_configs(all_enabled())
    check(
        "one config per set and per project",
        sorted(configs) == sorted([*mod.SETS, *mod.PROJECTS]),
    )
    for name, project in mod.PROJECTS.items():
        config = configs[name]
        base = configs[project["base"]]
        check(
            f"{name}: its base's plugin switches, as a copy",
            config["settings"]["enabledPlugins"] == base["settings"]["enabledPlugins"]
            and config["settings"]["enabledPlugins"]
            is not base["settings"]["enabledPlugins"],
        )
        check(
            f"{name}: its own plugins, their marketplaces and its account",
            config["plugins"] == project["plugins"]
            and config.get("account") == project.get("account")
            and config.get("trusted_folders") == project.get("trusted_folders")
            and all(
                plugin.split("@")[1] in config["settings"]["extraKnownMarketplaces"]
                or plugin in config["settings"]["enabledPlugins"]
                for plugin in config["plugins"]
            ),
            config,
        )
        check(
            f"{name}: from default, rules linked",
            config["from"] == "default"
            and config["links"] == {"rules": "~/.claude/rules"},
        )
        auto_mode = config["settings"].get("autoMode")
        check(
            f"{name}: only the keys of its settings file beside the plugins",
            set(config["settings"]) - {"enabledPlugins", "extraKnownMarketplaces"}
            == ({"autoMode", "hooks"} if "settings" in project else set()),
            sorted(config["settings"]),
        )
        if "settings" in project:
            # A list without "$defaults" would replace Claude Code's own rules.
            check(
                f"{name}: its auto mode block, which keeps the default rules",
                isinstance(auto_mode.get("environment"), list)
                and all(
                    rules[0] == "$defaults"
                    for key, rules in auto_mode.items()
                    if key != "environment"
                )
                and "soft_deny" not in auto_mode
                and "hard_deny" not in auto_mode,
                auto_mode,
            )
        else:
            check(f"{name}: no auto mode block", auto_mode is None, auto_mode)
        check(
            f"{name}: its account, when it has one, is a shared one",
            project.get("account") in [None, *(a["email"] for a in mod.ACCOUNTS)],
        )
    for name in mod.SETS:
        config = configs[name]
        plugins = config["settings"]["enabledPlugins"]
        on = {plugin for plugin, enabled in plugins.items() if enabled}
        check(
            f"{name}: exactly its set and the common plugins",
            on == mod.EVERYWHERE | mod.SETS[name],
            on,
        )
        check(
            f"{name}: every other enabled plugin is switched off, not left out",
            set(plugins)
            == mod.EVERYWHERE | mod.DEFAULT_ONLY | set().union(*mod.SETS.values()),
        )
        check(
            f"{name}: a plugin settings.json has off is not mentioned",
            "switched-off@somewhere" not in plugins,
        )
        check(
            f"{name}: from default, rules linked",
            config["from"] == "default"
            and config["links"] == {"rules": "~/.claude/rules"},
        )
    check(
        "minimal switches on nothing beyond the common plugins",
        mod.SETS["minimal"] == set(),
    )

    plugins = all_enabled()
    plugins["brand-new@somewhere"] = True
    try:
        mod.build_configs(plugins)
        check("a newly enabled plugin in no set is an error", False, "no error")
    except mod.Misplaced as exc:
        check(
            "a newly enabled plugin in no set is an error",
            "brand-new@somewhere" in str(exc),
            exc,
        )

    plugins = all_enabled()
    gone = min(mod.SETS["docs"])
    plugins[gone] = False
    try:
        mod.build_configs(plugins)
        check("a set naming a plugin that is now off is an error", False, "no error")
    except mod.Misplaced as exc:
        check(
            "a set naming a plugin that is now off is an error", gone in str(exc), exc
        )

    host = {
        "_comment": "kept",
        "accounts": ["me@mith.ro", {"email": "other@example.com"}],
        "chromes": {"discord": {"account": "me@mith.ro", "purpose": "discord"}},
        "profiles": {"work": {"config": "code"}},
        "configs": {"mine": {"from": "clean"}, "code": {"from": "clean"}},
    }
    new = mod.merged(host, configs)
    check(
        "other keys are kept",
        all(new[key] == host[key] for key in ("_comment", "chromes", "profiles")),
    )
    check(
        "an account already there keeps its entry",
        new["accounts"][:2] == host["accounts"],
    )
    check(
        "missing accounts are added, with colours",
        [a["email"] for a in new["accounts"][2:]]
        == ["claude@mith.ro", "claude@wafer.space"]
        and all("color" in a for a in new["accounts"][2:]),
        new["accounts"],
    )
    check("a host's own config is kept", new["configs"]["mine"] == {"from": "clean"})
    check(
        "a shared config replaces one of its name",
        new["configs"]["code"] == configs["code"],
    )
    check("the input is not changed", host["configs"]["code"] == {"from": "clean"})

    os.makedirs(TMP_ROOT, exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=TMP_ROOT, prefix="test_claude_profile_config_"
    ) as tmp:
        with open(os.path.join(tmp, "settings.json"), "w") as f:
            json.dump({"enabledPlugins": all_enabled()}, f)
        path = os.path.join(tmp, "config.json")

        proc = run(tmp)
        check(
            "without --apply nothing is written",
            proc.returncode == 0 and not os.path.exists(path),
            proc.stdout + proc.stderr,
        )

        proc = run(tmp, "--apply")
        written = (
            json.loads(pathlib.Path(path).read_text()) if os.path.exists(path) else {}
        )
        check(
            "--apply creates the file",
            proc.returncode == 0 and sorted(written) == ["accounts", "configs"],
            proc.stdout + proc.stderr,
        )
        check(
            "no leftover temporary file",
            sorted(os.listdir(tmp)) == ["config.json", "settings.json"],
        )

        before = pathlib.Path(path).read_text()
        proc = run(tmp, "--apply")
        check(
            "a second run changes nothing",
            "up to date" in proc.stdout and pathlib.Path(path).read_text() == before,
            proc.stdout,
        )

        with open(os.path.join(tmp, "settings.json"), "w") as f:
            json.dump(
                {"enabledPlugins": {**all_enabled(), "brand-new@somewhere": True}}, f
            )
        proc = run(tmp, "--apply")
        check(
            "an unplaced plugin exits 1 and leaves the file alone",
            proc.returncode == 1
            and "brand-new@somewhere" in proc.stderr
            and pathlib.Path(path).read_text() == before,
            proc.stdout + proc.stderr,
        )

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
