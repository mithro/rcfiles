"""kitty kitten: select the word under the mouse, without trailing periods.

kitty's double click takes every character in select_by_word_characters, and
that list has the period in it so that file names and versions stay whole. A
word at the end of a sentence then comes with the full stop: "notes.md.".
This selects the same word and drops the periods at its end, keeping those
inside it.

In kitty.conf:

    mouse_map left doublepress ungrabbed kitten select_word.py
    mouse_map shift+left doublepress grabbed,ungrabbed kitten select_word.py

A path that ends in the parent directory ("foo/..") is left whole. A single
period after a slash is dropped like any other: "https://e.com/docs/." is
far more often the end of a sentence than a path ending in "/.".

When periods were dropped the selection is finished at once and is no longer
a word selection: dragging after the double click does not extend it, and a
right click extends it by the cell, not by the word.
"""

try:
    from kittens.tui.handler import result_handler
except ImportError:  # outside kitty, for the tests

    def result_handler(**_):
        return lambda f: f


def without_trailing_periods(cells, text):
    """(first, last) cell to select instead, or None to keep the selection.

    CELLS is kitty's buffer of one flag byte per screen cell, row after row,
    with bit 1 set on selected cells. TEXT is the selected text.
    """
    word = text.rstrip(".")
    periods = len(text) - len(word)
    selected = [i for i, flag in enumerate(cells) if flag & 1]
    if not periods or not word or periods >= len(selected):
        return None
    if text.endswith("/.."):
        return None
    return selected[0], selected[-1 - periods]


def main(args):
    pass


@result_handler(no_ui=True)
def handle_result(args, answer, target_window_id, boss):
    from kitty.fast_data_types import EXTEND_CELL, MOUSE_SELECTION_WORD

    window = boss.window_id_map.get(target_window_id)
    if window is None:
        return
    window.mouse_selection(MOUSE_SELECTION_WORD)
    screen = window.screen
    keep = without_trailing_periods(
        screen.current_selections(), window.text_for_selection()
    )
    if keep is None:
        # Reading the selection above also marked it as drawn, so kitty
        # would not draw it. Selecting again makes it new.
        window.mouse_selection(MOUSE_SELECTION_WORD)
        return
    (y1, x1), (y2, x2) = (divmod(cell, screen.columns) for cell in keep)
    screen.start_selection(x1, y1, False, EXTEND_CELL, True)
    # Up to the right edge of the last cell, and finished: kitty then puts
    # it in the primary selection, and the button release leaves it alone.
    screen.update_selection(x2, y2, False, True)
