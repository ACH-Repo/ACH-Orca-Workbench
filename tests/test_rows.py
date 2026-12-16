"""Copy, paste, undo and sorting of rows in the real window (hidden; see
conftest.gui): Molecules, Recipes and Calculations, and "Add node" in Workflow."""

import json
import os

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import coords as coords_mod
from orca_workbench.core import rowcopy, slurm_runtime
from orca_workbench.core.project import load_project, save_project
from test_windows import WATER, add_calc, add_molecule, opt_recipe

CTRL, SHIFT, CAPS = 0x4, 0x1, 0x2


def focus(gui, widget):
    """Keys reach only a window that is shown: it is, on the tests' own desktop."""
    if not gui.root.winfo_viewable():
        gui.root.deiconify()
        gui.update()
    widget.focus_force()
    gui.update()


def press(gui, widget, letter, shift=False, caps=False):
    """Ctrl + a letter, with the key symbol and state a real keyboard gives."""
    focus(gui, widget)
    sym = letter.upper() if shift != caps else letter.lower()
    widget.event_generate("<KeyPress>", keysym=sym,
                          state=CTRL | (SHIFT if shift else 0) | (CAPS if caps else 0))
    gui.update()


def said(gui):
    return gui.app.status_var.get()


def names(gui):
    return [m.filename for m in gui.project.molecules]


def add_by_window(gui, tab, *recipes):
    """Add... on the Calculations tab, with the molecules it preselects."""
    from orca_workbench.ui.add_dialog import AddDialog
    tab.on_add()
    window, = gui.windows(AddDialog)
    window._recipe_list.choose(recipes)
    window.add()
    gui.update()


def ids(gui):
    return [c.id for c in gui.project.planned_calcs]


def select(gui, tab, *rows):
    tab.tree.selection_set(rows)
    gui.update()


def on_tab(gui, name):
    tab = gui.app._ensure_tab(name)
    gui.app._select_tab(name)
    gui.update()
    return tab


# ------------------------------------------------------------------ molecules

def test_copy_and_paste_of_molecules(gui):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000", charge=-1, multiplicity=1, comment="from a paper",
                 smiles="[OH-]", coords_locked=True).name = "hydroxide"
    add_molecule(gui, "001", charge_unknown=True, outdated_smiles="O").locked = True
    add_calc(gui, "c1", "000")
    select(gui, tab, "000", "001")
    press(gui, tab.tree, "c")
    assert "Copied 2 molecules" in said(gui)
    press(gui, tab.tree, "v")
    assert len(gui.project.molecules) == 4 and not gui.boxes.seen
    a, b, c, d = gui.project.molecules
    assert len({m.filename for m in (a, b, c, d)}) == 4
    assert (c.charge, c.multiplicity, c.comment, c.smiles, c.coords_locked) == \
        (-1, 1, "from a paper", "[OH-]", True)
    assert c.name == "hydroxide (copy)"
    assert d.name == d.filename == "003"                # its name was only its file name
    assert d.charge_unknown and d.outdated_smiles == "O"
    assert b.locked and not d.locked                    # the copy is there to be changed
    assert c.xyz_path != a.xyz_path
    atoms, _ = coords_mod.read_xyz(os.path.join(gui.folder, c.xyz_path))
    assert len(atoms) == 3
    assert ids(gui) == ["c1"]                           # no calculations come along
    assert sorted(tab.tree.selection()) == sorted([c.filename, d.filename])
    press(gui, tab.tree, "v", caps=True)
    assert len(gui.project.molecules) == 6


def test_what_was_copied_last_wins(gui):
    """The copied row goes before the text parser, but not before newer text."""
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    tab.refresh()
    select(gui, tab, "000")
    tab.on_copy()
    tab.clipboard_clear()
    tab.clipboard_append("3\ncharge 0\n" + "\n".join("{} {} {} {}".format(*a) for a in WATER))
    tab.on_paste()
    assert len(gui.project.molecules) == 2
    assert "pasted from clipboard" in gui.project.molecules[1].comment
    select(gui, tab, "000")
    tab.on_copy()
    tab.on_paste()
    assert len(gui.project.molecules) == 3
    assert "pasted from clipboard" not in gui.project.molecules[2].comment


def test_rows_of_another_table_say_where_they_belong(gui):
    tab = on_tab(gui, "molecules_tab")
    tab.clipboard_clear()
    tab.clipboard_append(rowcopy.to_text("recipes", [gui.app.recipes[0].to_dict()]))
    tab.on_paste()
    assert "Recipes" in said(gui) and not gui.project.molecules and not gui.boxes.seen


@pytest.mark.parametrize("caps", [False, True])
def test_undo_and_redo_keys(gui, caps):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    tab.refresh()
    select(gui, tab, "000")
    tab.on_copy()
    tab.on_paste()
    copy = gui.project.molecules[1]
    path = os.path.join(gui.folder, copy.xyz_path)
    press(gui, tab.tree, "z", caps=caps)
    assert names(gui) == ["000"] and "Undone: pasting of" in said(gui)
    assert os.path.isfile(path)                         # as after Remove
    press(gui, tab.tree, "y", caps=caps)
    assert len(names(gui)) == 2 and "Redone: pasting of" in said(gui)
    assert os.path.isfile(path)
    press(gui, tab.tree, "z", caps=caps)
    assert names(gui) == ["000"]
    press(gui, tab.tree, "z", shift=True, caps=caps)    # Ctrl+Shift+Z is redo as well
    assert len(names(gui)) == 2


def test_undo_of_remove_brings_back_calculations(gui):
    tab = on_tab(gui, "molecules_tab")
    for n in ("000", "001", "002"):
        add_molecule(gui, n)
    add_calc(gui, "c1", "001")
    select(gui, tab, "001")
    tab.on_remove()
    assert names(gui) == ["000", "002"] and not ids(gui)
    gui.app.on_undo()
    assert names(gui) == ["000", "001", "002"] and ids(gui) == ["c1"]
    assert tab.tree.selection() == ("001",)
    assert gui.app.dirty if hasattr(gui.app, "dirty") else True


def test_undo_of_reordering_and_of_typing(gui):
    tab = on_tab(gui, "molecules_tab")
    for n, name in (("000", "a"), ("001", "b")):
        add_molecule(gui, n).name = name
    tab.refresh()
    select(gui, tab, "001")
    tab._move_focused(-1)
    assert [m.name for m in gui.project.molecules] == ["b", "a"]
    gui.app.on_undo()
    assert [(m.name, m.filename) for m in gui.project.molecules] == [("a", "000"), ("b", "001")]
    select(gui, tab, "000")
    for text in ("w", "wa", "wat"):
        tab.name_var.set(text)
    assert gui.app.history.undo_label
    gui.app.on_undo()
    assert gui.project.molecules[0].name == "a" and tab.name_var.get() == "a"


def test_ctrl_z_in_a_text_field_stays_there(gui):
    tab = on_tab(gui, "molecules_tab")
    tab.on_add()
    gui.update()
    assert len(gui.project.molecules) == 1
    entry = [w for w in tab._edit_frame.winfo_children() if w.winfo_class() == "TEntry"][0]
    press(gui, entry, "z")
    assert len(gui.project.molecules) == 1
    assert "Nothing to undo in this field" in said(gui) and "Edit > Undo" in said(gui)
    gui.app.on_undo()                                   # the menu entry does it
    assert not gui.project.molecules


def test_a_field_forgets_the_row_before(gui):
    """Typed for 000, then 001 selected: Ctrl+Z in the field must not put the old
    value of 000 into 001."""
    tab = on_tab(gui, "molecules_tab")
    for n in ("000", "001"):
        add_molecule(gui, n, charge=-1)
    tab.refresh()
    select(gui, tab, "000")
    entry = [w for w in tab._edit_frame.winfo_children() if w.winfo_class() == "TEntry"][4]
    entry.focus_force()
    gui.update()
    entry.delete(0, "end")
    entry.insert(0, "2")
    entry.event_generate("<KeyRelease>", keysym="2")
    entry.delete(0, "end")
    entry.insert(0, "-1")
    entry.event_generate("<KeyRelease>", keysym="1")
    gui.update()
    select(gui, tab, "001")
    press(gui, entry, "z")
    assert [m.charge for m in gui.project.molecules] == [-1, -1]


def test_pasting_into_a_field_is_one_step_there(gui):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000").name = "a"
    tab.refresh()
    select(gui, tab, "000")
    entry = [w for w in tab._edit_frame.winfo_children() if w.winfo_class() == "TEntry"][0]
    focus(gui, entry)
    entry.clipboard_clear()
    entry.clipboard_append("bc")
    entry.icursor("end")
    entry.event_generate("<<Paste>>")
    gui.update()
    assert gui.project.molecules[0].name == "abc"
    press(gui, entry, "z")
    assert gui.project.molecules[0].name == "a"
    press(gui, entry, "y", caps=True)
    assert gui.project.molecules[0].name == "abc"


def test_planned_calculations_follow_a_new_file_name(gui):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    calc = add_calc(gui, "c1", "000")
    select(gui, tab, "000")
    tab.filename_var.set("water")
    assert calc.molecule_filename == gui.project.molecules[0].filename == "water"
    gui.app.on_undo()
    assert calc.molecule_filename == gui.project.molecules[0].filename == "000"
    calc.exported = True                                # built: files carry the name
    tab.filename_var.set("water")
    assert calc.molecule_filename == gui.project.molecules[0].filename == "000"


def test_ctrl_s_with_caps_lock(gui):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    press(gui, tab.tree, "s", caps=True)
    assert [m.filename for m in load_project(gui.project.path).molecules] == ["000"]


def test_undo_leaves_submitted_jobs_alone(gui):
    tab = on_tab(gui, "molecules_tab")
    add_molecule(gui, "000")
    tab.refresh()
    select(gui, tab, "000")
    tab.on_copy()
    tab.on_paste()
    new = gui.project.molecules[1].filename
    add_calc(gui, "c1", new).job_id = "4711"
    gui.app.on_undo()
    assert len(names(gui)) == 2 and "Not undone" in said(gui)


def test_a_project_has_its_own_history(gui):
    tab = on_tab(gui, "molecules_tab")
    tab.on_add()
    assert gui.app.history.undo_label
    gui.app.on_new()
    assert gui.app.history.undo_label is None
    gui.app.on_undo()
    assert "Nothing to undo" in said(gui)


def test_the_edit_menu_names_the_step(gui):
    on_tab(gui, "molecules_tab").on_add()
    gui.app._fill_edit_menu()
    menu = gui.app._edit_menu
    assert menu.entrycget(0, "label") == "Undo new molecule '000'"
    assert str(menu.entrycget(1, "state")) == "disabled"
    on_tab(gui, "workflow_tab")
    gui.app._fill_edit_menu()
    assert menu.entrycget(0, "label") == "Undo (node graph)"


# --------------------------------------------------------------- calculations

def test_undo_on_the_calculations_tab(gui):
    tab = on_tab(gui, "calculations_tab")
    for n in ("000", "001"):
        add_molecule(gui, n)
    add_calc(gui, "c1", "000")
    select(gui, tab, "c1")
    press(gui, tab.tree, "c")
    press(gui, tab.tree, "v")
    assert len(ids(gui)) == 2
    child = gui.project.planned_calcs[1]
    assert child.parent_id == "c1"
    press(gui, tab.tree, "z")
    assert ids(gui) == ["c1"] and "Undone: pasting of '000'" in said(gui)
    press(gui, tab.tree, "y")
    assert len(ids(gui)) == 2
    select(gui, tab, "c1")
    tab.category_var.set("config")
    press(gui, tab.tree, "z", caps=True)
    assert gui.project.calc_by_id("c1").category == "gen" and tab.category_var.get() == "gen"
    tab.on_remove()                                     # takes the child along or frees it
    gui.app.on_undo()
    assert len(ids(gui)) == 2 and gui.project.planned_calcs[1].parent_id == "c1"


def test_submitting_cannot_be_undone(gui, monkeypatch):
    tab = on_tab(gui, "calculations_tab")
    add_molecule(gui, "000")
    add_by_window(gui, tab, opt_recipe(gui))
    calc, = gui.project.planned_calcs
    tab._build_calcs([calc])
    assert calc.exported
    monkeypatch.setattr(slurm_runtime, "sbatch_available", lambda: True)
    monkeypatch.setattr(slurm_runtime, "submit", lambda *a, **k: ("12", None))
    tab.on_submit()
    assert calc.job_id == "12"
    gui.app.on_undo()
    assert "1 calculation was submitted and cannot be undone" in said(gui)
    gui.app.on_undo()                                   # adding the row: still no
    assert "Not undone (adding '000' with" in said(gui)
    assert ids(gui) == [calc.id] and calc.job_id == "12"


def test_deconstruct_says_that_it_is_final(gui):
    tab = on_tab(gui, "calculations_tab")
    add_molecule(gui, "000")
    calc = add_calc(gui, "c1", "000")
    tab._build_calcs([calc])
    run = os.path.join(gui.folder, calc.rundir)
    assert os.path.isdir(run)
    select(gui, tab, "c1")
    tab.on_deconstruct()
    assert not ids(gui) and not os.path.isdir(run)
    gui.app.on_undo()
    assert "cannot be brought back" in said(gui) and not ids(gui)


@pytest.mark.parametrize("name", ["molecules_tab", "calculations_tab"])
def test_the_third_click_gives_the_own_order_back(gui, name):
    tab = on_tab(gui, name)
    for i, label in enumerate("bca"):
        n = "00%d" % i
        add_molecule(gui, n).name = label
    for calc, mol in (("c0", "001"), ("c1", "002"), ("c2", "000")):
        add_calc(gui, calc, mol)
    gui.app.refresh_all_tabs()
    own = list(tab.tree.get_children())
    col = "name" if name == "molecules_tab" else "molecule"
    seen = []
    for _ in range(3):
        tab._on_header_click(col)
        seen.append(list(tab.tree.get_children()))
    assert seen[0] == [own[2], own[0], own[1]]
    assert seen[1] == seen[0][::-1] and seen[2] == own
    if name == "molecules_tab":                         # and rows can be moved again
        select(gui, tab, "002")
        tab._move_focused(-1)
        assert [m.name for m in gui.project.molecules] == list("bac")


# -------------------------------------------------------------------- recipes

def user_recipe(gui, name="MINE OPT"):
    """A recipe in the project's own folder, so that no test writes in the package."""
    from orca_workbench.core.inputs import Recipe, save_recipe
    folder = os.path.join(gui.folder, "recipes")
    os.makedirs(folder, exist_ok=True)
    r = Recipe(name=name, calctype="OPT", method_label="HF",
               template="! HF Opt\n!!##COORDS_SEC##!!\n")
    save_recipe(r, folder)
    gui.project.recipe_dirs = ["<builtin>", "recipes"]
    gui.app.reload_recipes()
    return gui.app.get_recipe(name)


def test_recipes_are_pasted_beside_the_project(gui):
    tab = on_tab(gui, "recipes_tab")
    first = gui.app.recipes[0]
    select(gui, tab, first.source_path)
    press(gui, tab.tree, "c")
    press(gui, tab.tree, "v")
    folder = os.path.join(gui.folder, "recipes")
    new = gui.app.get_recipe(first.name + " (copy)")
    assert os.path.dirname(new.source_path) == folder and new.template == first.template
    assert gui.project.recipe_dirs == ["<builtin>", "recipes"]
    assert tab.tree.selection() == (new.source_path,)
    assert gui.app.get_recipe(first.name) is not None    # the built-in ones stay in the list
    # The project file says it in a way that still holds when the folder is moved.
    save_project(gui.project, gui.project.path)
    assert load_project(gui.project.path).recipe_dirs == ["<builtin>", "recipes"]
    press(gui, tab.tree, "z")
    assert not os.listdir(folder) and gui.app.get_recipe(new.name) is None
    assert gui.project.recipe_dirs == []
    press(gui, tab.tree, "y")
    assert gui.app.get_recipe(new.name).template == first.template


def test_deleted_and_changed_recipes_come_back(gui):
    tab = on_tab(gui, "recipes_tab")
    r = user_recipe(gui)
    add_molecule(gui, "000")
    calc = add_calc(gui, "c1", "000", recipe="MINE OPT")
    with open(r.source_path, "rb") as fh:
        before = fh.read()
    select(gui, tab, r.source_path)
    tab.name_var.set("OTHER")
    press(gui, tab.tree, "z")                           # before it was saved by itself
    assert calc.recipe_name == "MINE OPT"
    with open(r.source_path, "rb") as fh:
        assert fh.read() == before
    assert tab.name_var.get() == "MINE OPT"
    press(gui, tab.tree, "y")
    assert calc.recipe_name == "OTHER" and gui.app.get_recipe("OTHER") is not None
    press(gui, tab.tree, "z")
    select(gui, tab, r.source_path)
    tab.on_delete()
    assert gui.app.get_recipe("MINE OPT") is None
    press(gui, tab.tree, "z")
    assert gui.app.get_recipe("MINE OPT") is not None
    with open(r.source_path, "rb") as fh:
        assert fh.read() == before


def test_save_as_takes_the_recipes_along(gui, monkeypatch, tmp_path):
    from tkinter import filedialog
    user_recipe(gui)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **k: str(other / "b.orcast"))
    assert gui.app.on_save_as()
    assert len(os.listdir(str(other / "recipes"))) == 1
    assert gui.app.get_recipe("MINE OPT").source_path.startswith(str(other))


# ------------------------------------------------------------------- workflow

def test_a_chain_is_built_by_pressing_buttons(gui):
    tab = on_tab(gui, "workflow_tab")
    tab.wf.nodes[:], tab.wf.edges[:] = [], []
    tab._sel_nodes = []
    for kind in ("molecules", "optimize", "frequencies", "report"):
        tab._add_node(kind)
        assert tab._sel_nodes == [tab.wf.nodes[-1].id]
    mols, opt, freq, report = tab.wf.nodes
    assert [(e.src_node, e.src_port, e.dst_node) for e in tab.wf.edges] == [
        (mols.id, "geometry", opt.id), (opt.id, "geometry", freq.id),
        (freq.id, "results", report.id)]
    for e in tab.wf.edges:                              # straight wires
        a = tab._port_xy(tab.wf.node(e.src_node), e.src_port, False)
        b = tab._port_xy(tab.wf.node(e.dst_node), e.dst_port, True)
        assert a[1] == b[1] and a[0] < b[0]
    # A second branch from the same node goes below the first one.
    tab._select_only(opt.id)
    tab._add_node("property")
    prop = tab.wf.nodes[-1]
    assert prop.x == freq.x and prop.y > freq.y + tab._node_height(freq)
    assert tab.wf.edges[-1].src_node == opt.id
    # A pin that fits nothing: beside it on the same height, and it says so.
    tab._select_only(report.id)
    tab._add_node("optimize")
    assert len(tab.wf.edges) == 4 and "not connected" in said(gui)
    assert tab.wf.nodes[-1].y == report.y
    # One Ctrl+Z takes out the node and its wire.
    tab.on_undo()
    tab.on_undo()
    assert len(tab.wf.nodes) == 4 and len(tab.wf.edges) == 3


def test_the_selection_step_can_be_switched_off(gui, monkeypatch):
    from orca_workbench.ui import workflow_tab
    monkeypatch.setattr(workflow_tab, "SELECT_ADDED_NODE", False)
    tab = on_tab(gui, "workflow_tab")
    tab.wf.nodes[:], tab.wf.edges[:] = [], []
    tab._sel_nodes = []
    tab._add_node("molecules")
    first = tab.wf.nodes[0].id
    tab._add_node("optimize")
    tab._add_node("optimize")
    assert tab._sel_nodes == [first]
    assert {e.src_node for e in tab.wf.edges} == {first} and len(tab.wf.edges) == 2


def test_what_the_workflow_generates_is_one_step(gui):
    for n in ("000", "001"):
        add_molecule(gui, n)
    tab = on_tab(gui, "workflow_tab")
    tab.wf.nodes[:], tab.wf.edges[:] = [], []
    tab._sel_nodes = []
    tab._add_node("molecules")
    tab._add_node("optimize")
    tab.wf.nodes[-1].config["recipe"] = opt_recipe(gui)
    tab._commit()
    assert tab._expand("Generate") is not None
    assert len(ids(gui)) == 2
    on_tab(gui, "calculations_tab")
    gui.app.on_undo()
    assert not ids(gui) and "calculations from the workflow" in said(gui)
    assert len(tab.wf.nodes) == 2


# ------------------------------------------------------------ tips on the tabs

def test_every_tab_has_a_tip(gui):
    from orca_workbench.ui import app as app_mod
    book = gui.app.notebook
    labels = [str(book.tab(t, "text")).strip() for t in book.tabs()]
    assert len(labels) == 5
    for label in labels:
        text = app_mod._TAB_TIPS[label]
        assert len(text) <= 130 and all(ord(c) < 127 for c in text) and text.endswith(".")


def test_the_tip_follows_the_tab_under_the_pointer(gui, monkeypatch):
    import tkinter as tk
    from orca_workbench.ui import app as app_mod
    from orca_workbench.ui import tooltip
    tooltip.set_enabled(True)
    book = gui.app.notebook
    at = {"x": 0}
    # Stand-in for tabs of 100 x 24 pixels: the hidden window has no size.
    monkeypatch.setattr(book, "index", lambda s, real=book.index: (
        ("" if not (0 <= int(s[1:].split(",")[0]) < 500 and 0 <= int(s.split(",")[1]) < 24)
         else int(s[1:].split(",")[0]) // 100) if str(s).startswith("@") else real(s)))
    monkeypatch.setattr(book, "winfo_width", lambda: 800)
    monkeypatch.setattr(book, "winfo_height", lambda: 600)
    monkeypatch.setattr(book, "winfo_pointerxy",
                        lambda: (book.winfo_rootx() + at["x"], book.winfo_rooty() + 10))

    def tips():
        return [str(w.winfo_children()[0].cget("text")) for w in book.winfo_children()
                if isinstance(w, tk.Toplevel) and w.wm_overrideredirect()]
    at["x"] = 50
    book.event_generate("<Enter>", x=50, y=10)
    assert gui.pump(tips, 3) and tips() == [app_mod._TAB_TIPS["Molecules"]]
    at["x"] = 150
    book.event_generate("<Motion>", x=150, y=10)
    assert not tips()
    assert gui.pump(tips, 3) and tips() == [app_mod._TAB_TIPS["Recipes"]]
    at["x"] = 700                                       # beside the tabs
    book.event_generate("<Motion>", x=700, y=10)
    gui.pump(lambda: False, 0.8)
    assert not tips()
