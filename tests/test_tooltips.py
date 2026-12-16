"""Tooltips: short, next to what they explain, never over it or off the screen."""

import ast
import glob
import os
import re

import pytest

pytest.importorskip("tkinter")

from orca_workbench.ui import tooltip

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "orca_workbench", "ui")
SCREEN = (0, 0, 1920, 1040)


def texts():
    """Every text given to tip() in the sources, as (file:line, text)."""
    found = []
    for path in sorted(glob.glob(os.path.join(UI, "*.py"))):
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        names = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Constant):
                names.setdefault(node.targets[0].id, []).append((node.lineno, node.value.value))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tip"):
                continue
            arg = node.args[1]
            if isinstance(arg, ast.Call):                    # "...".format(...)
                arg = arg.func.value
            if isinstance(arg, ast.Name):
                before = [v for n, v in sorted(names.get(arg.id, [])) if n <= node.lineno]
                text = before[-1] if before else None
            else:
                text = arg.value if isinstance(arg, ast.Constant) else None
            found.append(("{}:{}".format(os.path.basename(path), node.lineno), text))
    return found


def test_texts_are_one_or_two_short_sentences():
    found = texts()
    assert len(found) > 90
    bad = []
    for where, text in found:
        if text is None:
            if not where.startswith("tooltip.py"):
                bad.append((where, "text not found by this test"))
            continue
        sentences = len(re.findall(r"[a-zA-Z0-9)][.](?=\s+[A-Z]|$)", text.replace("e.g.", "")))
        if len(text) > 130 or sentences not in (1, 2) or "\n" in text \
                or any(ord(c) > 126 for c in text):
            bad.append((where, text))
    assert not bad


def clear_of(pos, size, box):
    x, y = pos
    return x + size[0] <= box[0] or x >= box[2] or y + size[1] <= box[1] or y >= box[3]


def test_below_a_button_at_the_pointer():
    button = (100, 100, 180, 125)
    assert tooltip.place((300, 40), (150, 110), button, SCREEN) == (155, 130)


def test_never_off_the_screen_nor_over_the_thing():
    size = (400, 60)
    for left in range(-20, 1900, 95):
        for top in range(0, 1040, 37):
            thing = (left, top, left + 90, top + 25)
            x, y = tooltip.place(size, (left + 45, top + 12), thing, SCREEN)
            assert 0 <= x <= 1920 - size[0] and 0 <= y <= 1040 - size[1]
            assert clear_of((x, y), size, thing)


def test_at_the_bottom_it_goes_above():
    assert tooltip.place((300, 40), (50, 1020), (10, 1010, 90, 1035), SCREEN) == (55, 965)


def test_a_thing_as_high_as_the_screen_gets_it_beside():
    x, y = tooltip.place((300, 40), (150, 500), (100, 0, 200, 1040), SCREEN)
    assert x == 205 and y == 500
    x, y = tooltip.place((300, 40), (1800, 500), (1750, 0, 1900, 1040), SCREEN)
    assert x + 300 <= 1750


def test_second_screen_left_of_the_first():
    x, y = tooltip.place((300, 40), (-30, 500), (-60, 490, -5, 510), (-1280, 0, 0, 1024))
    assert x == -300 and y == 515


def test_over_a_table_it_stays_in_the_table():
    """In the last row it used to land on the log below the table."""
    table = (10, 200, 1000, 600)
    row = (10, 575, 1000, 597)
    x, y = tooltip.place((400, 60), (300, 585), row, SCREEN, table)
    assert y + 60 <= row[1] and y >= table[1]
    row = (10, 225, 1000, 247)
    assert tooltip.place((400, 60), (300, 235), row, SCREEN, table)[1] == 252


def shown(gui, widget, x, y, monkeypatch):
    """The tip of `widget` with the pointer at (x, y) in it."""
    import tkinter as tk
    px, py = widget.winfo_rootx() + x, widget.winfo_rooty() + y
    monkeypatch.setattr(widget, "winfo_pointerxy", lambda: (px, py))
    widget.event_generate("<Enter>", x=x, y=y)
    assert gui.pump(lambda: any(isinstance(c, tk.Toplevel) and c.wm_overrideredirect()
                                for c in widget.winfo_children()), 3)
    top, = [c for c in widget.winfo_children() if isinstance(c, tk.Toplevel)]
    return top


def test_in_the_window(gui, monkeypatch):
    from tkinter import font as tkfont
    from test_windows import add_molecule
    tooltip.set_enabled(True)
    for i in range(3):
        add_molecule(gui, "%03d" % i)
    tab = gui.molecules
    tab.refresh()
    tree = tab.tree
    gui.update()
    left, top, width, height = tree.bbox("001") or (0, 40, 600, 20)
    # The test window is hidden, so the table has no size of its own.
    monkeypatch.setattr(tree, "winfo_height", lambda: 400)
    monkeypatch.setattr(tree, "winfo_width", lambda: 600)
    monkeypatch.setattr(tree, "identify_row", lambda y: "001")
    monkeypatch.setattr(tree, "bbox", lambda *a: (left, top, width, height))
    tip_window = shown(gui, tree, 50, top + 5, monkeypatch)
    label, = tip_window.winfo_children()
    assert "Double-click opens the molecule" in str(label.cget("text"))
    font = tkfont.Font(font=label.cget("font"))
    assert font.actual("size") == 11
    # On to the next row: gone, and it does not come back by itself.
    tree.event_generate("<Motion>", x=52, y=top + 8, rootx=tree.winfo_rootx() + 52,
                        rooty=tree.winfo_rooty() + top + 8)
    gui.update()
    assert tip_window.winfo_exists()
    tree.event_generate("<Motion>", x=52, y=top + height + 8, rootx=tree.winfo_rootx() + 52,
                        rooty=tree.winfo_rooty() + top + height + 8)
    gui.update()
    assert not tip_window.winfo_exists()


def test_switched_off(gui, monkeypatch):
    import tkinter as tk
    tooltip.set_enabled(False)
    try:
        tree = gui.molecules.tree
        tree.event_generate("<Enter>", x=5, y=5)
        gui.pump(lambda: False, 0.7)
        assert not [c for c in tree.winfo_children() if isinstance(c, tk.Toplevel)]
    finally:
        tooltip.set_enabled(True)


def test_help_windows(gui):
    from orca_workbench.ui import help_window
    for show in (help_window.show_tables_and_keys, help_window.show_node_graphs):
        win = show(gui.root)
        gui.update()
        win.destroy()
    for sections in (help_window.TABLES_AND_KEYS, help_window.NODE_GRAPHS):
        for head, points in sections:
            for p in points:
                text = p[1] if isinstance(p, tuple) else p
                assert text and all(ord(c) < 127 for c in text), text
