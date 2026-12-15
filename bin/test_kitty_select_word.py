#!/usr/bin/env python3
"""Tests for the kitty select_word kitten.

stdlib-only; run with:  uv run python bin/test_kitty_select_word.py

The unit tests cover the choice of which cells to keep. The integration test
double-clicks in a real kitty on a private Xvfb display, so nothing appears on
the desktop; it is skipped where kitty, Xvfb, xdotool, xclip or ImageMagick's
import is missing.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KITTEN = os.path.join(os.path.dirname(HERE), "kitty", "select_word.py")

spec = importlib.util.spec_from_file_location("select_word", KITTEN)
kitten = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kitten)


def flags(row):
    """kitty's per-cell flags for a screen row drawn as text: # is selected."""
    return bytes(1 if c == "#" else 0 for c in row)


def case(name, fn):
    try:
        fn()
    except AssertionError as e:
        print(f"FAIL {name}: {e}")
        return False
    except Exception as e:  # noqa: BLE001 - report it; cleanup already ran
        print(f"FAIL {name}: {e!r}")
        return False
    print(f"ok   {name}")
    return True


def test_one_trailing_period_is_dropped():
    #                         0123456789012345
    got = kitten.without_trailing_periods(flags("    #########   "), "notes.md.")
    assert got == (4, 11), got


def test_periods_inside_the_word_are_kept():
    got = kitten.without_trailing_periods(flags("  ########"), "src/a.py")
    assert got is None, got


def test_several_trailing_periods_are_all_dropped():
    #                         0123456789
    got = kitten.without_trailing_periods(flags("#######   "), "wait...")
    assert got == (0, 3), got


def test_a_selection_of_only_periods_is_left_alone():
    got = kitten.without_trailing_periods(flags(" ### "), "...")
    assert got is None, got


def test_no_selection_is_left_alone():
    got = kitten.without_trailing_periods(flags("     "), "")
    assert got is None, got


def test_hyperlink_flags_on_other_cells_are_not_the_selection():
    # kitty marks cells of a hovered hyperlink with 2 in the same buffer.
    cells = bytes([2, 2, 0, 1, 1, 1, 1, 0, 2])
    got = kitten.without_trailing_periods(cells, "end.")
    assert got == (3, 5), got


def test_a_path_ending_in_dot_dot_is_left_alone():
    # The parent directory at the end of a path is not a full stop.
    assert kitten.without_trailing_periods(flags("######"), "foo/..") is None
    assert kitten.without_trailing_periods(flags("#####"), "../..") is None


def test_a_full_stop_after_a_trailing_slash_is_dropped():
    # "see https://e.com/docs/." is far more likely than a path ending in /.
    #                         0123456789012345678901
    got = kitten.without_trailing_periods(
        flags("  ####################"), "https://e.com/docs/."
    )
    assert got == (2, 20), got
    got = kitten.without_trailing_periods(flags("###"), "a/.")
    assert got == (0, 1), got


# ------------------------------------------------------------- integration

LINE = "notes.md. and src/a.py:7 then wait... v1.2.3. plain end."
#       0         1         2         3         4         5
#       0123456789012345678901234567890123456789012345678901234567
CLICKS = [  # (column to double-click, shift held, selection wanted)
    (2, False, "notes.md"),
    (7, False, "notes.md"),
    (15, False, "src/a.py"),
    (31, False, "wait"),
    (39, False, "v1.2.3"),
    (47, False, "plain"),
    (54, False, "end"),
    (2, True, "notes.md"),
    (47, True, "plain"),
]


HIGHLIGHT = (255, 0, 255)  # selection_background in the test's kitty


def highlighted_width(env, rows):
    """Width in pixels of the highlight within the top ROWS rows of the screen."""
    shot = subprocess.run(
        ["import", "-window", "root", "-depth", "8", "ppm:-"],
        env=env,
        capture_output=True,
        check=True,
    ).stdout
    # A binary PPM: "P6 WIDTH HEIGHT MAXVAL", one whitespace byte, then RGB.
    header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", shot)
    assert header, shot[:20]
    width = int(header.group(1))
    pixels = shot[header.end() :]
    highlight = bytes(HIGHLIGHT)
    columns = [
        x
        for y in range(rows)
        for x in range(width)
        if pixels[3 * (y * width + x) : 3 * (y * width + x) + 3] == highlight
    ]
    return max(columns) - min(columns) + 1 if columns else 0


def test_double_click_in_a_real_kitty():
    tools = ("kitty", "Xvfb", "xdotool", "xclip", "import")
    missing = [p for p in tools if not shutil.which(p)]
    if missing:
        print(f"     ({', '.join(missing)} not installed: integration test skipped)")
        return
    tmp_root = os.path.join(os.path.dirname(HERE), "tmp")
    os.makedirs(tmp_root, exist_ok=True)
    tmp = tempfile.mkdtemp(dir=tmp_root)
    sock = os.path.join(tmp, "kitty.sock")

    # A display of its own: Xvfb picks a free number and reports it.
    r, w = os.pipe()
    xvfb = subprocess.Popen(
        ["Xvfb", "-displayfd", str(w), "-screen", "0", "1280x800x24"]
        + ["-nolisten", "tcp", "-ac"],
        pass_fds=[w],
        stderr=subprocess.DEVNULL,  # it complains about each display in use
    )
    os.close(w)
    display = ":" + os.read(r, 16).decode().strip()
    os.close(r)
    kitty = None
    try:
        assert display not in (":", os.environ.get("DISPLAY")), display
        unwanted = ("WAYLAND_DISPLAY", "XAUTHORITY", "KITTY_LISTEN_ON")
        env = {k: v for k, v in os.environ.items() if k not in unwanted}
        env["DISPLAY"] = display
        # Keep this kitty out of the real one's cache (it stores the window
        # size there) and off the session bus.
        env["KITTY_CACHE_DIRECTORY"] = tmp
        env["DBUS_SESSION_BUS_ADDRESS"] = "disabled:"

        def run(*cmd):
            return subprocess.run(
                cmd, env=env, capture_output=True, text=True, check=False
            ).stdout

        def remote(*args):
            return run("kitty", "@", "--to", f"unix:{sock}", *args)

        action = f"kitten {KITTEN}"
        kitty = subprocess.Popen(
            ["kitty", "--config", "NONE", "-o", "linux_display_server=x11"]
            + ["-o", "allow_remote_control=yes", "--listen-on", f"unix:{sock}"]
            + ["-o", "remember_window_size=no", "-o", "initial_window_width=100c"]
            + ["-o", "initial_window_height=24c"]
            + ["-o", "selection_background=#ff00ff", "-o", "window_padding_width=0"]
            + ["-o", f"mouse_map left doublepress ungrabbed {action}"]
            + ["-o", f"mouse_map shift+left doublepress grabbed,ungrabbed {action}"]
            + ["sh", "-c", f"printf '%s\\n' '{LINE}'; sleep 300"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 20
        while not (os.path.exists(sock) and LINE in remote("get-text")):
            assert time.time() < deadline, "kitty did not start on the Xvfb display"
            time.sleep(0.1)

        window = json.loads(remote("ls"))[0]["tabs"][0]["windows"][0]
        xid = run("xdotool", "search", "--onlyvisible", "--class", "kitty").split()[0]
        size = dict(
            line.split("=")
            for line in run("xdotool", "getwindowgeometry", "--shell", xid).split()
        )
        cell_w = int(size["WIDTH"]) / window["columns"]
        cell_h = int(size["HEIGHT"]) / window["lines"]

        def move_to(column, row):
            x, y = int((column + 0.5) * cell_w), int((row + 0.5) * cell_h)
            run("xdotool", "mousemove", "--window", xid, str(x), str(y))

        for column, shift, want in CLICKS:
            # A single click on an empty row clears the last selection; then
            # wait out the double-click interval.
            move_to(5, 3)
            run("xdotool", "click", "1")
            time.sleep(0.7)
            move_to(column, 0)
            if shift:
                run("xdotool", "keydown", "shift")
            run("xdotool", "click", "--repeat", "2", "--delay", "70", "1")
            if shift:
                run("xdotool", "keyup", "shift")
            time.sleep(0.4)
            selected = remote("get-text", "--extent", "selection").rstrip("\n")
            primary = run("xclip", "-o", "-selection", "primary")
            where = f"column {column}, shift={shift}"
            assert selected == want, f"{where}: selected {selected!r}, not {want!r}"
            assert primary == want, f"{where}: primary is {primary!r}, not {want!r}"
            # What is selected must also be what is shown as selected.
            shown = highlighted_width(env, int(cell_h)) / cell_w
            assert abs(shown - len(want)) < 0.5, (
                f"{where}: {shown:.1f} cells are highlighted, not {len(want)}"
            )
    finally:
        for process in (kitty, xvfb):
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    cases = [(n[5:], f) for n, f in globals().items() if n.startswith("test_")]
    results = [case(n, f) for n, f in cases]  # run every case
    ok = all(results)
    print("PASS" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
