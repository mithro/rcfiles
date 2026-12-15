#!/usr/bin/env python3
"""Tests for the kitty select_word kitten's choice of which cells to keep.

stdlib-only; run with:  uv run python bin/test_kitty_select_word.py
The kitten itself only runs inside kitty; this covers its arithmetic.
"""

import importlib.util
import os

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


def main():
    cases = [(n[5:], f) for n, f in globals().items() if n.startswith("test_")]
    ok = all([case(n, f) for n, f in cases])
    print("PASS" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
