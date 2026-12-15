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
    print(f"ok   {name}")
    return True


def project():
    """A directory holding src/a.py (text), notes.md (text) and logo.png (binary)."""
    root = tempfile.mkdtemp(dir=TMP)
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

APP = r"""
import os, sys, tty
fd = sys.stdin.fileno()
tty.setraw(fd)
sys.stdout.write("\x1b[?1003h\x1b[?1006h" + "plain words here\r\n" + sys.argv[2] + "\r\n")
sys.stdout.flush()
with open(sys.argv[1], "ab", buffering=0) as log:
    while True:
        log.write(os.read(fd, 1024))
"""

STUB_EDITOR = """#!/bin/sh
printf '%s\\n' "$PWD" "$@" > "{log}"
"""


class Tmux:
    """A private tmux server with one pane, and a pty acting as its terminal."""

    def __init__(self, root, env):
        self.cmd = ["tmux", "-L", f"open-path-test-{os.getpid()}", "-f", os.devnull]
        self.app_log = os.path.join(root, "app.log")
        app = os.path.join(root, "app.py")
        with open(app, "w") as f:
            f.write(APP)
        subprocess.run(
            self.cmd
            + ["new-session", "-d", "-x", "100", "-y", "12", "-c", root]
            + [sys.executable, app, self.app_log, NASTY],
            check=True,
            env=env,
        )
        self.tmux("set", "-g", "mouse", "on")
        socket = self.tmux("display-message", "-p", "#{socket_path}").strip()
        subprocess.run(
            [SCRIPT, "--install"], check=True, env={**env, "TMUX": f"{socket},0,0"}
        )
        pid, self.fd = pty.fork()
        if pid == 0:
            os.environ["TERM"] = "xterm-256color"
            os.environ.pop("TMUX", None)
            os.execvp("tmux", self.cmd + ["attach"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 13, 100, 0, 0))
        self.drain(1.5)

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

    def ctrl_click(self, column, row):
        """Press and release the left button with Ctrl held (SGR, 1-based)."""
        os.write(self.fd, f"\x1b[<16;{column};{row}M".encode())
        self.drain(0.2)
        os.write(self.fd, f"\x1b[<16;{column};{row}m".encode())

    def wait_for(self, path, seconds=8):
        end = time.time() + seconds
        while time.time() < end:
            self.drain(0.1)
            if os.path.exists(path) and os.path.getsize(path):
                return Path(path).read_bytes()
        return b""

    def close(self):
        subprocess.run(self.cmd + ["kill-server"], check=False, capture_output=True)


def test_ctrl_click_in_a_real_tmux():
    if not shutil.which("tmux"):
        print("     (tmux not installed: integration test skipped)")
        return
    root = project()
    editor_log = os.path.join(root, "editor.log")
    stub = os.path.join(root, "stub-editor")
    with open(stub, "w") as f:
        f.write(STUB_EDITOR.format(log=editor_log))
    os.chmod(stub, 0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "VISUAL")}
    env["EDITOR"] = stub

    t = Tmux(root, env)
    try:
        # Row 1 has no path: the program in the pane must get the click itself.
        t.ctrl_click(8, 1)
        got = t.wait_for(t.app_log)
        assert b"\x1b[<16;8;1M" in got, f"click was not passed through: {got!r}"

        # Row 2: click inside "src/a.py:7". tmux opens the editor instead.
        column = NASTY.index("src/a.py") + 3
        t.ctrl_click(column, 2)
        got = t.wait_for(editor_log).decode().splitlines()
        want = [root, "+7", os.path.join(root, "src", "a.py")]
        assert got == want, f"editor ran with {got!r}, wanted {want!r}"

        t.drain(0.5)
        app = Path(t.app_log).read_bytes()
        assert b";2M" not in app, f"press on the path also reached the program: {app!r}"
        assert b";2m" not in app, (
            f"release on the path also reached the program: {app!r}"
        )
        made = sorted(n for n in os.listdir(root) if n.startswith("PWNED"))
        assert made == [], f"text from the clicked line was run by a shell: {made}"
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
