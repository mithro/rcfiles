#!/usr/bin/env python3
"""Tests for the ExecStartPre of claude-remote-control@.service.

stdlib-only; run with:  uv run python bin/test_claude_remote_control_unit.py

`claude remote-control` takes its last session up again only when
bridge-pointer.json was modified in about the last 4 hours, and otherwise
makes a second session with the same title. The unit's ExecStartPre makes the
file look recent. The line is taken from the unit and run here in a home
directory of its own; Claude Code itself is not started.
"""

import os
import shlex
import subprocess
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = os.path.join(HERE, "..", "systemd", "user", "claude-remote-control@.service")
TMP = os.path.join(HERE, "..", "tmp")
SIX_HOURS = 6 * 3600


def start_pre(home):
    """The unit's ExecStartPre as an argv, the way systemd would run it.

    systemd makes "$$" a "$" and leaves the rest of a quoted argument alone;
    the line must need nothing else of it (no %specifier, no ${VAR}).
    """
    section, lines = None, []
    with open(UNIT) as f:
        for line in f:
            line = line.strip()
            if line.startswith("["):
                section = line
            elif line.startswith("ExecStartPre="):
                lines.append((section, line))
    assert len(lines) == 1, f"expected one ExecStartPre, found {lines}"
    section, line = lines[0]
    assert section == "[Service]", (
        f"ExecStartPre is in {section}, where systemd ignores it"
    )
    command = line.partition("=")[2]
    assert command.startswith("-"), "a failure must not keep the server down"
    command = command[1:]
    assert "%" not in command, f"a specifier is not expanded here: {command}"
    assert "$" not in command.replace("$$", ""), f"not expanded here: {command}"
    assert home not in command, "the home directory must come from $HOME"
    return shlex.split(command.replace("$$", "$"))


def pointer(home, project):
    return os.path.join(home, ".claude-rc", "projects", project, "bridge-pointer.json")


def make_old_pointer(home, project):
    path = pointer(home, project)
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        f.write('{"sessionId":"session_x"}')
    old = time.time() - SIX_HOURS
    os.utime(path, (old, old))
    return path


def age(path):
    return time.time() - os.stat(path).st_mtime


def run(home):
    env = {"HOME": home, "PATH": os.environ["PATH"]}
    subprocess.run(start_pre(home), check=True, cwd=home, env=env)


def test_old_pointer_is_made_recent(home):
    path = make_old_pointer(home, "-home-tim-claude-rc")
    run(home)
    assert age(path) < 60, f"still {age(path):.0f} s old"
    with open(path) as f:
        assert f.read() == '{"sessionId":"session_x"}', "the content changed"


def test_no_pointer_is_made_on_a_new_host(home):
    run(home)
    assert os.listdir(home) == [], os.listdir(home)


def test_no_pointer_is_made_in_an_existing_project(home):
    path = pointer(home, "-home-tim-claude-rc")
    os.makedirs(os.path.dirname(path))
    run(home)
    assert not os.path.exists(path), "an empty pointer was made"


def test_home_with_a_space_and_a_quote(home):
    home = os.path.join(home, "a b'c")
    os.mkdir(home)
    path = make_old_pointer(home, "-home-tim-claude-rc")
    run(home)
    assert age(path) < 60, f"still {age(path):.0f} s old"


def test_other_directories_are_left_alone(home):
    path = make_old_pointer(home, "-home-tim-claude-rc-sub")
    run(home)
    assert age(path) > SIX_HOURS - 60, "another directory's pointer was touched"


def case(name, fn):
    os.makedirs(TMP, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP) as home:
        try:
            fn(os.path.abspath(home))
        except (AssertionError, subprocess.CalledProcessError) as e:
            print(f"FAIL {name}: {e}")
            return False
    print(f"ok   {name}")
    return True


def main():
    cases = [
        test_old_pointer_is_made_recent,
        test_no_pointer_is_made_on_a_new_host,
        test_no_pointer_is_made_in_an_existing_project,
        test_home_with_a_space_and_a_quote,
        test_other_directories_are_left_alone,
    ]
    # Run every case, also after one has failed.
    results = [case(fn.__name__.removeprefix("test_"), fn) for fn in cases]
    ok = all(results)
    print("PASS" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
