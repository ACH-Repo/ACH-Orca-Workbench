"""Macro > Run macro...: the text first, then the preview, then one step of undo."""

import os

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import config, coords, macro_run
from orca_workbench.core.project import save_project
from orca_workbench.ui import macro_menu, macro_window
from orca_workbench.ui.macro_window import MacroWindow
from test_rows import on_tab
from test_windows import add_calc, add_molecule, opt_recipe

PEROXIDE = [("H", 0.0, 0.9, 0.2), ("O", 0.0, 0.0, 0.0), ("O", 1.45, 0.0, 0.0),
            ("H", 1.45, 0.3, 0.9)]


@pytest.fixture
def macro(gui, tmp_path):
    """macro(text) -> the window that shows it."""
    folder = tmp_path / "macros"
    folder.mkdir()
    coords.write_xyz(str(folder / "a.xyz"), PEROXIDE)

    def start(text):
        path = folder / "m.py"
        path.write_text(text, encoding="utf-8")
        return gui.app.macro_menu.run(str(path))
    return start


def buttons(window):
    return {b["text"]: b for b in window.buttons.winfo_children()}


def texts(window):
    return [w["text"] for w in window.body.winfo_children() if w.winfo_class() == "TLabel"]


def warning(window):
    """The red text, with its exclamation marks."""
    return [w["text"] for row in window.body.winfo_children() for w in row.winfo_children()
            if w.winfo_class() == "TLabel" and str(w["style"]) == "Warning.TLabel"]


def run(gui, window):
    buttons(window)["Run"].invoke()
    assert window.phase == "running"
    gui.pump(lambda: window.phase != "running")
    return window.phase


ADD = '''
mol = project.add_molecule("a.xyz", charge=0)
opt = mol.add_calc("{}", constraints=[("B", 1, 2, 1.5)])
print("done with", mol.name)
'''


def test_menu_between_settings_and_help(gui):
    bar = gui.app.root.nametowidget(gui.app.root["menu"])
    names = [bar.entrycget(i, "label") for i in range(bar.index("end") + 1)
             if bar.type(i) == "cascade"]
    assert names == ["File", "Edit", "Settings", "Macro", "Help"]
    assert gui.app.macro_menu.entrycget(0, "label") == "Run macro..."


def test_from_the_text_to_one_step_of_undo(gui, macro):
    add_molecule(gui, "old")
    before = macro_run.fingerprint(gui.project)
    w = macro(ADD.format(opt_recipe(gui)))
    assert w.phase == "read" and len(texts(w)) == 2
    assert warning(w) == ["!", "!", macro_window.TRUST]
    assert "INCLUDING YOUR SAVE FILE" in macro_window.TRUST
    assert '2  mol = project.add_molecule("a.xyz", charge=0)' in w.text.get("1.0", "end")
    assert w.focus_get() is not buttons(w)["Run"]
    assert run(gui, w) == "preview"
    assert texts(w)[0] == "1 molecule and 1 calculation added, nothing existing changed."
    assert macro_run.fingerprint(gui.project) == before
    rows = [w.table.item(i, "values") for i in w.table.get_children()]
    assert rows[0] == ("new molecule", "a", "charge 0, multiplicity 1, 4 atoms")
    assert rows[1][:2] == ("new OPT", "a") and rows[1][2].endswith("; B 1 2 = 1.5")
    buttons(w)["Apply"].invoke()
    assert not w.winfo_exists()
    gui.pump(lambda: gui.app.current_tab() == "calculations_tab")
    mol, calc = gui.project.molecules[-1], gui.project.planned_calcs[-1]
    assert (mol.filename, calc.molecule_filename) == ("a", "a")
    assert gui.calculations.tree.selection() == (calc.id,)
    assert gui.app.status_var.get() == ("m.py: 1 molecule and 1 calculation added, nothing "
                                        "existing changed. Ctrl+Z takes it back.")
    path = os.path.join(gui.project.root(), "XYZ_INI", "a.xyz")
    assert len(coords.read_xyz(path)[0]) == 4
    gui.app.on_undo()
    assert macro_run.fingerprint(gui.project) == before and not os.path.exists(path)
    gui.app.on_redo()
    assert gui.project.planned_calcs == [calc] and os.path.exists(path)


def test_an_error_names_the_line_and_can_be_corrected(gui, macro):
    before = macro_run.fingerprint(gui.project)
    w = macro('print("first")\nproject.recipe("nothing like it")\n')
    assert run(gui, w) == "error"
    assert texts(w)[0] == "Nothing has changed. Line 2:"
    assert texts(w)[1].startswith('There is no recipe "nothing like it". There are ')
    assert w.text.tag_ranges("wrong")[0].string == "2.0"
    assert macro_run.fingerprint(gui.project) == before and not gui.boxes.seen
    buttons(w)["Run again"].invoke()                    # the same text once more
    assert w.phase == "running"
    gui.pump(lambda: w.phase == "error")
    with open(w.path, "w") as f:
        f.write('print("corrected")\n')
    buttons(w)["Run again"].invoke()                    # another text is shown first
    assert w.phase == "read" and texts(w)[0].startswith("The file has changed.")
    assert run(gui, w) == "preview" and texts(w)[0] == "Nothing would change."
    assert list(buttons(w)) == ["Close"]


def test_stop_and_cancel(gui, macro):
    w = macro("while True:\n    pass\n")
    buttons(w)["Run"].invoke()
    buttons(w)["Stop"].invoke()
    gui.pump(lambda: w.phase == "error")
    assert texts(w)[1] == "The macro was stopped."
    buttons(w)["Run again"].invoke()
    process = w._run._process
    w.close()
    assert process.poll() is not None                   # nothing runs on
    w = macro(ADD.format(opt_recipe(gui)))
    run(gui, w)
    buttons(w)["Cancel"].invoke()
    assert not gui.project.molecules and gui.app.history.undo_label is None


def test_a_project_that_changed_in_the_meantime(gui, macro):
    add_molecule(gui, "old")
    w = macro('for m in project.molecules:\n    m.change(charge=2)\n')
    run(gui, w)
    add_molecule(gui, "new")
    buttons(w)["Apply"].invoke()
    assert w.phase == "running" and gui.project.molecules[0].charge == 0
    gui.pump(lambda: w.phase == "preview")
    assert len(w.table.get_children()) == 2
    buttons(w)["Apply"].invoke()
    assert [m.charge for m in gui.project.molecules] == [2, 2]
    gui.molecules.flush_comments()
    path = os.path.join(gui.project.root(), "XYZ_INI", "old.xyz")
    assert coords.read_xyz(path)[1]["charge"] == 2
    gui.app.on_undo()
    assert [m.charge for m in gui.project.molecules] == [0, 0]


def test_the_states_of_the_table(gui, macro, monkeypatch):
    tab = on_tab(gui, "calculations_tab")
    add_molecule(gui, "000")
    tags = ("notbuilt", "built", "running", "done", "error", "interrupted")
    for t in tags:
        add_calc(gui, t, category=t)
    monkeypatch.setattr(tab, "_own_state", lambda c: ("", c.id, False, False))
    w = macro('print(*(c.state for c in project.calculations))\n'
              'for c in project.calculations:\n    c.change(keywords="X")\n')
    run(gui, w)
    assert w.result.output == "planned built running finished failed stopped\n"
    assert len(w.result.changes.rows()) == 4 and len(w.result.notes) == 2


def test_files_that_cannot_be_written(gui, macro, monkeypatch):
    w = macro(ADD.format(opt_recipe(gui)))
    run(gui, w)
    with open(os.path.join(gui.project.root(), "XYZ_INI"), "w") as f:
        f.write("a file in the place of the folder")
    buttons(w)["Apply"].invoke()
    assert w.phase == "error" and "could not be written" in texts(w)[1]
    assert not gui.project.molecules and gui.app.history.undo_label is None


def test_recent_ones_and_a_new_one(gui, macro, tmp_path, monkeypatch):
    menu = gui.app.macro_menu
    w = macro("pass")
    w.close()
    gone = str(tmp_path / "gone.py")
    config.set_value("recent_macros", [gone] + menu.recent())
    menu._fill()
    labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
              if menu.type(i) == "command"]
    assert labels[1].startswith("Run again: gone.py") and labels[2].startswith("Run again: m.py")
    assert menu.run(gone) is None and "not there any more" in gui.app.status_var.get()
    assert [os.path.basename(p) for p in menu.recent()] == ["m.py"]
    new, opened = str(tmp_path / "new.py"), []
    monkeypatch.setattr(macro_menu.filedialog, "asksaveasfilename", lambda **kw: new)
    monkeypatch.setattr(macro_menu.extprog, "open_with", lambda *a, **kw: opened.append(a[2]))
    menu.on_new()
    assert opened == [new] and [os.path.basename(p) for p in menu.recent()] == ["new.py", "m.py"]
    add_molecule(gui, "water")
    w = menu.run(new)
    assert run(gui, w) == "preview" and "Molecules: water" in w.result.output


def test_says_when_a_script_is_no_macro(gui, macro):
    w = macro('open("made.txt", "w").close()\nprint("a project of my own")\n')
    assert texts(w)[-1] == macro_run.NOT_A_MACRO
    assert run(gui, w) == "preview"
    assert texts(w)[0] == "Nothing would change." and "already done so" in texts(w)[1]
    w.close()
    assert macro_run.uses_project("for m in project.molecules: pass")
    assert macro_run.uses_project("not Python (")
    assert not macro_run.uses_project("from a.project import b  # project\nx = 'project'")
