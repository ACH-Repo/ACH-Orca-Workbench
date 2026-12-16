"""The tests must leave the clipboard of whoever runs them alone."""

import pytest

import own_clipboard
from test_rows import focus, on_tab, press, select
from test_windows import add_molecule


def test_copy_and_paste_do_not_reach_the_real_clipboard(gui):
    import tkinter as tk
    from tkinter import ttk
    real = own_clipboard.real_changes()
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    tab.refresh()
    select(gui, tab, "000")
    press(gui, tab.tree, "c")
    assert "Orcastrator" in "".join(own_clipboard.TEXT)
    press(gui, tab.tree, "v")
    assert len(gui.project.molecules) == 2

    window = tk.Toplevel(gui.root)
    for cls in (tk.Entry, ttk.Entry, tk.Text):
        one, two = cls(window), cls(window)
        for w in (one, two):
            w.pack()
        one.insert(tk.END, cls.__name__)
        focus(gui, one)
        if cls is tk.Text:
            one.tag_add("sel", "1.0", "end-1c")
        else:
            one.selection_range(0, "end")
        one.event_generate("<<Copy>>")
        gui.update()
        assert own_clipboard.TEXT == [cls.__name__]
        one.event_generate("<<Cut>>")
        focus(gui, two)
        two.event_generate("<<Paste>>")
        gui.update()
        text = two.get("1.0", "end-1c") if cls is tk.Text else two.get()
        assert text == cls.__name__
    window.clipboard_clear()
    with pytest.raises(tk.TclError):
        window.clipboard_get()
    with pytest.raises(tk.TclError):
        window.selection_get(selection="CLIPBOARD")
    window.destroy()
    assert own_clipboard.real_changes() == real


def test_other_selections_still_work(gui):
    import tkinter as tk
    entry = tk.Entry(gui.root)
    entry.insert(0, "marked")
    entry.selection_range(0, "end")
    gui.update()
    assert entry.selection_get() == "marked"
    entry.destroy()
