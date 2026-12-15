#!/usr/bin/env python3
"""Tests for tmux-open-path: Ctrl+click on a file path in a tmux pane opens it.

stdlib-only; run with:  uv run python bin/test_tmux_open_path.py

The unit tests cover finding the path under the pointer and choosing the
command. The integration test starts a private tmux server, installs the real
bindings into it and clicks through a pty that stands in for the terminal; it
is skipped where tmux is not installed.
"""

import fcntl
import importlib.util
import os
import pty
import select
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "tmux-open-path")
TMP = os.path.join(os.path.dirname(HERE), "tmp")
os.makedirs(TMP, exist_ok=True)
CREATED = []


def _load():
    loader = SourceFileLoader("tmux_open_path", SCRIPT)
    spec = importlib.util.spec_from_loader("tmux_open_path", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


top = _load()


def case(name, fn):
    try:
        fn()
    except AssertionError as e:
        print(f"FAIL {name}: {e}")
        return False
    except Exception as e:  # noqa: BLE001 - report it and still clean up
        print(f"FAIL {name}: {e!r}")
        return False
    print(f"ok   {name}")
    return True


def project(prefix="tmp"):
    """A directory holding src/a.py (text), notes.md (text) and logo.png (binary)."""
    root = tempfile.mkdtemp(dir=TMP, prefix=prefix)
    CREATED.append(root)
    os.mkdir(os.path.join(root, "src"))
    with open(os.path.join(root, "src", "a.py"), "w") as f:
        f.write("print('a')\n")
    with open(os.path.join(root, "notes.md"), "w") as f:
        f.write("# notes\n")
    with open(os.path.join(root, "logo.png"), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    return root


# ---------------------------------------------------------------- find_target


def test_relative_path_with_line_number():
    root = project()
    #       0123456789
    line = "see src/a.py:12 for it"
    got = top.find_target(line, 6, root)
    assert got == (os.path.join(root, "src", "a.py"), 12), got


def test_line_and_column_suffix_keeps_the_line():
    root = project()
    got = top.find_target("src/a.py:12:5: error", 2, root)
    assert got == (os.path.join(root, "src", "a.py"), 12), got


def test_absolute_path_without_line_number():
    root = project()
    path = os.path.join(root, "notes.md")
    got = top.find_target(f"wrote {path}", 8, "/")
    assert got == (path, None), got


def test_click_on_another_word_is_not_a_target():
    root = project()
    #       0123456789
    line = "see src/a.py:12 for it"
    assert top.find_target(line, 1, root) is None
    assert top.find_target(line, 17, root) is None


def test_click_on_the_space_next_to_a_path_is_not_a_target():
    root = project()
    assert top.find_target("see src/a.py:12 for it", 3, root) is None


def test_click_past_the_end_of_the_line_is_not_a_target():
    root = project()
    assert top.find_target("src/a.py", 40, root) is None


def test_missing_file_is_not_a_target():
    root = project()
    assert top.find_target("see src/gone.py:3", 6, root) is None


def test_directory_is_not_a_target():
    # Left for the program in the pane (Claude Code shows it in the file manager).
    root = project()
    assert top.find_target("look in src/ now", 9, root) is None


def test_brackets_quotes_and_backticks_around_a_path_are_ignored():
    root = project()
    want = (os.path.join(root, "src", "a.py"), None)
    for line, x in (
        ("● Write(src/a.py)", 10),
        ("edit `src/a.py` next", 8),
        ('open "src/a.py", then', 8),
        ("[src/a.py]", 3),
    ):
        got = top.find_target(line, x, root)
        assert got == want, (line, got)


def test_sentence_punctuation_after_a_path_is_ignored():
    root = project()
    got = top.find_target("I changed notes.md.", 12, root)
    assert got == (os.path.join(root, "notes.md"), None), got
    got = top.find_target("in src/a.py:3: bad", 5, root)
    assert got == (os.path.join(root, "src", "a.py"), 3), got


def test_tilde_is_the_home_directory():
    root = project()
    got = top.find_target("cat ~/notes.md", 6, "/", home=root)
    assert got == (os.path.join(root, "notes.md"), None), got


def test_wide_characters_before_the_path_count_two_columns_each():
    root = project()
    # "日本" fills columns 0-3, the space column 4, the path starts at column 5.
    line = "日本 notes.md"
    got = top.find_target(line, 5, root)
    assert got == (os.path.join(root, "notes.md"), None), got
    assert top.find_target(line, 3, root) is None


def test_tab_before_a_path_counts_to_the_next_tab_stop():
    # What `git status` prints. The tab fills columns 0-7, "modified:" 8-16,
    # three spaces 17-19, and the path starts at column 20.
    root = project()
    line = "\tmodified:   notes.md"
    got = top.find_target(line, 21, root)
    assert got == (os.path.join(root, "notes.md"), None), got
    assert top.find_target(line, 12, root) is None


def test_pane_running_ssh_shows_another_machines_paths():
    # A path printed over ssh may also exist here; opening the local file of
    # the same name would be the wrong file.
    assert top.runs_elsewhere("ssh") is True
    assert top.runs_elsewhere("mosh-client") is True
    # tmux only shortens an absolute path to its last part.
    assert top.runs_elsewhere("./ssh") is True
    assert top.runs_elsewhere("bash") is False
    assert top.runs_elsewhere("claude") is False


# ------------------------------------------------------------ open_command


def test_text_file_opens_in_editor_at_the_line():
    root = project()
    path = os.path.join(root, "src", "a.py")
    got = top.open_command(path, 12, {"EDITOR": "vim"})
    assert got == (True, ["vim", "+12", path]), got


def test_text_file_without_line_number_has_no_plus_argument():
    root = project()
    path = os.path.join(root, "notes.md")
    got = top.open_command(path, None, {"EDITOR": "vim"})
    assert got == (True, ["vim", path]), got


def test_visual_wins_over_editor_and_may_carry_arguments():
    root = project()
    path = os.path.join(root, "notes.md")
    got = top.open_command(path, None, {"VISUAL": "nvim -R", "EDITOR": "vim"})
    assert got == (True, ["nvim", "-R", path]), got


def test_without_editor_variables_a_terminal_editor_is_still_chosen():
    # tmux runs the script with the server's environment, which has no EDITOR
    # when the server was started by systemd.
    root = project()
    path = os.path.join(root, "notes.md")
    in_terminal, argv = top.open_command(path, 3, {})
    assert in_terminal is True
    assert argv[1:] == ["+3", path], argv
    assert os.path.basename(argv[0]) in ("editor", "vi"), argv


def test_binary_file_goes_to_the_desktop_opener_not_the_editor():
    root = project()
    path = os.path.join(root, "logo.png")
    got = top.open_command(path, None, {"EDITOR": "vim"})
    assert got == (False, ["xdg-open", path]), got


# ------------------------------------------------------------- integration

NASTY = "say \"hi\" $(touch PWNED) `touch PWNED2` 'q' ; touch PWNED3 # src/a.py:7 | end"
TABBED = "\tmodified:   notes.md"

# The project directory's own name is hostile too: tmux does not quote tabs or
# newlines for the shell, and expands #(...) in some arguments.
HOSTILE_PREFIX = "od#(touch PWNED4)d \t\nx;$(touch PWNED5)"

APP = r"""
import os, sys, tty
fd = sys.stdin.fileno()
tty.setraw(fd)
sys.stdout.write("\x1b[?1003h\x1b[?1006h" + "".join(l + "\r\n" for l in sys.argv[2:]))
sys.stdout.flush()
with open(sys.argv[1], "ab", buffering=0) as log:
    while True:
        log.write(os.read(fd, 1024))
"""

# Stays open for a moment, as an editor does, so the button is released while
# the popup is up. Exits non-zero, as vim does after :cq.
STUB_EDITOR = """#!/bin/sh
printf '%s\\0' "$PWD" "$@" > "$STUB_EDITOR_LOG"
sleep 1
exit 1
"""


class Tmux:
    """A private tmux server with one pane, and a pty acting as its terminal."""

    def __init__(self):
        self.cmd = ["tmux", "-L", f"open-path-test-{os.getpid()}", "-f", os.devnull]
        self.socket = None
        self.child = None
        self.fd = None

    def start(self, root, env, lines):
        self.app_log = os.path.join(root, "app.log")
        app = os.path.join(root, "app.py")
        with open(app, "w") as f:
            f.write(APP)
        subprocess.run(
            self.cmd
            + ["new-session", "-d", "-x", "100", "-y", "12"]
            + [sys.executable, app, self.app_log, *lines],
            check=True,
            env=env,
            cwd=root,  # not -c: tmux would expand the #(...) in the name
        )
        self.socket = self.tmux("display-message", "-p", "#{socket_path}").strip()
        self.tmux("set", "-g", "mouse", "on")
        subprocess.run(
            [SCRIPT, "--install"],
            check=True,
            env={**env, "TMUX": f"{self.socket},0,0"},
        )
        self.child, self.fd = pty.fork()
        if self.child == 0:
            os.environ["TERM"] = "xterm-256color"
            os.environ.pop("TMUX", None)
            os.execvp("tmux", self.cmd + ["attach"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 13, 100, 0, 0))
        self.wait_until(lambda: self.tmux("list-clients").strip(), "client attached")
        self.drain(0.5)

    def tmux(self, *args):
        return subprocess.run(
            self.cmd + list(args), check=True, capture_output=True, text=True
        ).stdout

    def drain(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    os.read(self.fd, 65536)
                except OSError:
                    return

    def wait_until(self, ready, what, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            self.drain(0.1)
            got = ready()
            if got:
                return got
        raise AssertionError(f"timed out waiting for: {what}")

    def ctrl_click(self, column, row):
        """Press and release the left button with Ctrl held (SGR, 1-based)."""
        os.write(self.fd, f"\x1b[<16;{column};{row}M".encode())
        self.drain(0.2)
        os.write(self.fd, f"\x1b[<16;{column};{row}m".encode())

    def read_when_written(self, path, what):
        def ready():
            return os.path.exists(path) and Path(path).read_bytes()

        return self.wait_until(ready, what)

    def close(self):
        subprocess.run(self.cmd + ["kill-server"], check=False, capture_output=True)
        if self.fd is not None:
            os.close(self.fd)
        if self.child:
            os.waitpid(self.child, 0)
        if self.socket and os.path.exists(self.socket):
            os.remove(self.socket)


def editor_ran_with(t, editor_log):
    got = t.read_when_written(editor_log, "the editor to run")
    os.remove(editor_log)
    return got.decode().split("\0")[:-1]


def test_ctrl_click_in_a_real_tmux():
    if not shutil.which("tmux"):
        print("     (tmux not installed: integration test skipped)")
        return
    root = project(HOSTILE_PREFIX)
    editor_log = os.path.join(root, "editor.log")
    stub = os.path.join(root, "stub-editor")
    with open(stub, "w") as f:
        f.write(STUB_EDITOR)
    os.chmod(stub, 0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "VISUAL")}
    env["EDITOR"] = shlex.quote(stub)
    env["STUB_EDITOR_LOG"] = editor_log

    t = Tmux()
    try:
        t.start(root, env, ["plain words here", NASTY, TABBED])

        # Row 1 has no path: the program in the pane must get the click itself.
        t.ctrl_click(8, 1)
        got = t.read_when_written(t.app_log, "the click to reach the program")
        assert b"\x1b[<16;8;1M" in got, f"click was not passed through: {got!r}"

        # Row 2: click inside "src/a.py:7". tmux opens the editor instead.
        t.ctrl_click(NASTY.index("src/a.py") + 3, 2)
        got = editor_ran_with(t, editor_log)
        want = [root, "+7", os.path.join(root, "src", "a.py")]
        assert got == want, f"editor ran with {got!r}, wanted {want!r}"

        # The editor exited 1; that must not leave an error screen in the pane.
        t.drain(1.6)
        mode = t.tmux("display-message", "-p", "#{pane_in_mode}").strip()
        assert mode == "0", "a failing editor left the pane in a tmux mode"

        # The click after a file was opened is an ordinary one again: the
        # program gets its press and its release.
        t.ctrl_click(8, 1)
        t.drain(1.0)
        app = Path(t.app_log).read_bytes()
        got = (app.count(b"\x1b[<16;8;1M"), app.count(b"\x1b[<16;8;1m"))
        assert got == (2, 2), f"presses and releases on row 1 were {got}: {app!r}"

        # Row 3: a path after a tab, column 20 on screen (SGR counts from 1).
        t.ctrl_click(23, 3)
        got = editor_ran_with(t, editor_log)
        want = [root, os.path.join(root, "notes.md")]
        assert got == want, f"editor ran with {got!r}, wanted {want!r}"

        t.drain(1.6)
        app = Path(t.app_log).read_bytes()
        for event in (b";2M", b";2m", b";3M", b";3m"):
            assert event not in app, (
                f"a click on a path also reached the program: {app!r}"
            )
        made = sorted(
            name
            for where in (root, os.getcwd(), os.path.expanduser("~"))
            for name in os.listdir(where)
            if name.startswith("PWNED")
        )
        assert made == [], f"text from the screen or a file name was run: {made}"

        # A pane whose program is called ssh shows another machine's files:
        # notes.md exists here too, and must not be opened.
        # tmux names a pane's program from its argv[0], so run a real
        # program (this Python) through a link called ssh.
        os.symlink(os.path.realpath(sys.executable), os.path.join(root, "ssh"))
        with open(os.path.join(root, "remote.py"), "w") as f:
            f.write("print('notes.md')\ninput()\n")
        pane = t.tmux(
            "new-window",
            "-P",
            "-F",
            "#{pane_id}",
            "-c",
            root.replace("#", "##"),
            "exec ./ssh remote.py",
        ).strip()

        def ssh_pane_ready():
            if "notes.md" not in t.tmux("capture-pane", "-p", "-t", pane):
                return None
            return t.tmux(
                "display-message", "-p", "-t", pane, "#{pane_current_command}"
            ).strip()

        command = t.wait_until(ssh_pane_ready, "the ssh pane to print")
        assert command == "./ssh", f"test pane runs {command!r}, not ./ssh"
        t.ctrl_click(3, 1)
        t.drain(1.5)
        assert not os.path.exists(editor_log), "a path in an ssh pane opened locally"
    finally:
        t.close()


def main():
    cases = [(n[5:], f) for n, f in globals().items() if n.startswith("test_")]
    results = [case(n, f) for n, f in cases]
    for root in CREATED:
        shutil.rmtree(root, ignore_errors=True)
    ok = all(results)
    print("PASS" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
