"""Adding calculations in one window, and editing one or several of them in the
section on the right (real windows, hidden; see conftest.gui)."""

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import workflow
from orca_workbench.ui.add_dialog import AddDialog, NO_FOLLOW_UP
from orca_workbench.ui.calculations_tab import ALWAYS, DIFFERENT
from orca_workbench.ui.geomspec_dialog import GeomSpecDialog
from test_rows import CTRL, focus, on_tab, said, select
from test_windows import WATER, add_calc, add_molecule, opt_recipe


def recipe(gui, kind, n=0):
    return [r.name for r in gui.app.recipes if (r.calctype or "").upper() == kind][n]


def key(gui, widget, keysym, state=0):
    focus(gui, widget)
    widget.event_generate("<KeyPress>", keysym=keysym, state=state)
    gui.update()


def window(gui, cls=AddDialog):
    gui.update()
    w, = gui.windows(cls)
    return w


@pytest.fixture
def tab(gui):
    for n in ("000", "001", "002"):
        add_molecule(gui, n)
    t = on_tab(gui, "calculations_tab")
    gui.app.refresh_all_tabs()
    return t


def links(gui):
    by_id = {c.id: c for c in gui.project.planned_calcs}
    return [(c.molecule_filename, c.recipe_name, c.category,
             by_id[c.parent_id].recipe_name if c.parent_id else None)
            for c in gui.project.planned_calcs]


# ------------------------------------------------------------- the Add window

def test_opt_and_freq_for_several_molecules_in_one_go(gui, tab):
    opt, freq = opt_recipe(gui), recipe(gui, "FREQ")
    tab.on_add()
    w = window(gui)
    assert w._start_list.chosen() == ["000", "001", "002"]      # nothing was selected: all
    assert str(w._add_button["state"]) == "disabled"
    w._recipe_list.search.insert(0, opt)                        # the first hit is chosen
    w.follow_up.set(freq)
    w.category.set("config")
    gui.update()
    assert "Adds 6 calculations: 3 OPT, 3 FREQ." in w._summary.get()
    key(gui, w._recipe_list.search, "Return")
    assert not gui.windows(AddDialog) and not gui.boxes.seen
    assert links(gui) == [(m, opt, "config", None) for m in ("000", "001", "002")] + [
        (m, freq, "config", opt) for m in ("000", "001", "002")]
    assert sorted(tab.tree.selection()) == sorted(c.id for c in gui.project.planned_calcs)
    assert "Added 6 calculations: 3 OPT, 3 FREQ" in said(gui)
    gui.app.on_undo()
    assert not gui.project.planned_calcs
    # the last choice is there again: Enter is enough
    tab.on_add()
    w = window(gui)
    assert w.follow_up.get() == freq and w.category.get() == "config"
    key(gui, w._recipe_list.search, "Return")
    assert len(gui.project.planned_calcs) == 6


def test_what_exists_is_left_out(gui, tab):
    opt = opt_recipe(gui)
    add_calc(gui, "c1", "001")
    tab.on_add()
    w = window(gui)
    w.follow_up.set(NO_FOLLOW_UP)
    w._recipe_list.choose([opt])
    gui.update()
    marks = [w.preview.set(i, "add") for i in w.preview.get_children("")]
    assert marks == ["[x]", "[ ]", "[x]"]
    assert "1 exists already and is left out" in w._summary.get()
    assert "exists already: planned" == w.preview.set("1", "note")
    w._toggle(["1"])                                # wanted all the same
    assert w.preview.set("1", "category") == "gen_2"
    w._toggle(["0"])
    w.add()
    assert links(gui) == [("001", opt, "gen", None), ("001", opt, "gen_2", None),
                          ("002", opt, "gen", None)]


def test_preselected_are_the_selected_molecules(gui, tab):
    molecules = on_tab(gui, "molecules_tab")
    select(gui, molecules, "000", "002")
    tab = on_tab(gui, "calculations_tab")
    tab.on_add()
    w = window(gui)
    assert w._start_list.chosen() == ["000", "002"]
    w.destroy()
    add_calc(gui, "c1", "001")
    select(gui, tab, "c1")                          # rows selected here go first
    tab.on_add()
    assert window(gui)._start_list.chosen() == ["001"]
    key(gui, window(gui)._recipe_list.search, "Escape")
    assert not gui.windows(AddDialog) and len(gui.project.planned_calcs) == 1


def test_derive_uses_the_same_window(gui, tab):
    freq = recipe(gui, "FREQ")
    add_calc(gui, "c1", "000", category="x")
    add_calc(gui, "c2", "001", category="x")
    select(gui, tab, "c1", "c2")
    tab.on_derive()
    w = window(gui)
    w._recipe_list.choose([freq])
    w.orbitals.set(True)
    gui.update()
    assert "2 of the 2 to start from have not finished" in w._summary.get()
    w.add()
    a, b = gui.project.planned_calcs[2:]
    assert (a.parent_id, a.geometry_source, a.orbital_source, a.category) == \
        ("c1", "parent:c1", "parent:c1", "x")
    assert b.parent_id == "c2" and not gui.boxes.seen


def test_all_by_keyboard(gui, tab):
    tab.on_add()
    w = window(gui)
    key(gui, w._recipe_list.search, "Down")                     # into the list
    assert w.focus_get() is w._recipe_list.tree
    first = w._recipe_list.chosen()
    key(gui, w._recipe_list.tree, "Down")
    assert len(first) == 1 and w._recipe_list.chosen() != first
    key(gui, w._recipe_list.tree, "Return")
    assert len(gui.project.planned_calcs) >= 3


# ------------------------------------------------- several in the section

def test_only_the_changed_field_is_written(gui, tab):
    opt, freq = opt_recipe(gui), recipe(gui, "FREQ")
    a, b = add_calc(gui, "c1", "000", category="x"), add_calc(gui, "c2", "001", category="y")
    c = add_calc(gui, "c3", "002", recipe=freq, category="x", exported=True)
    select(gui, tab, "c1", "c2", "c3")
    assert tab.category_var.get() == tab.recipe_var.get() == tab.mol_var.get() == DIFFERENT
    assert str(tab.mol_combo["state"]) == "disabled"
    assert tab.keywords_var.get() == ""
    tab.keywords_entry.insert(0, "TightSCF")
    assert {k.extra_keywords for k in (a, b, c)} == {"TightSCF"}
    assert [k.category for k in (a, b, c)] == ["x", "y", "x"]
    assert [k.recipe_name for k in (a, b, c)] == [opt, opt, freq]
    assert not c.exported                           # has to be built again
    gui.app.on_undo()                               # typed in one go: one step
    assert {k.extra_keywords for k in (a, b, c)} == {None} and c.exported
    assert tab.keywords_var.get() == "" and len(tab.tree.selection()) == 3


def test_a_differing_text_field_makes_room(gui, tab):
    a, b = add_calc(gui, "c1", "000", category="x"), add_calc(gui, "c2", "001", category="y")
    select(gui, tab, "c1", "c2")
    focus(gui, tab.cat_entry)
    assert tab.category_var.get() == ""
    focus(gui, tab.tree)
    assert tab.category_var.get() == DIFFERENT and (a.category, b.category) == ("x", "y")
    focus(gui, tab.cat_entry)
    tab.cat_entry.insert(0, "z")
    focus(gui, tab.tree)
    assert tab.category_var.get() == a.category == b.category == "z"


def test_finished_and_running_ones_are_left_alone(gui, tab, monkeypatch):
    a = add_calc(gui, "c1", "000")
    b = add_calc(gui, "c2", "001", job_id="7", exported=True, rundir="calcs/001")
    c = add_calc(gui, "c3", "002", job_id="8", exported=True, rundir="calcs/002")
    real = tab._own_state
    fake = {"c2": ("done - terminated normally", "done", True, False),
            "c3": ("error in output", "error", False, False)}
    monkeypatch.setattr(tab, "_own_state", lambda k: fake.get(k.id) or real(k))
    select(gui, tab, "c1", "c2", "c3")
    assert tab._editor_note["text"] == \
        "Changes go to 2 of the 3 selected. Left out: 1 finished."
    tab.category_var.set("new")
    assert (a.category, b.category, c.category) == ("new", "gen", "new")
    assert c.job_id == "8" and c.exported           # stopped: used at the next build
    assert "built again" in said(gui)
    select(gui, tab, "c2")
    assert "This one is finished" in tab._editor_note["text"]
    assert all(str(w["state"]) == "disabled" for w in
               (tab.recipe_combo, tab.cat_entry, tab.keywords_entry, tab.cons_button))
    # a job that starts while its row is selected
    select(gui, tab, "c1")
    assert str(tab.cat_entry["state"]) == "normal"
    a.job_id, a.exported = "9", True
    fake["c1"] = ("queue: R", "running", False, True)
    tab.refresh()
    assert str(tab.cat_entry["state"]) == "disabled"


def test_geometry_orbitals_and_condition_of_several(gui, tab):
    opt, freq, nmr = opt_recipe(gui), recipe(gui, "FREQ"), recipe(gui, "NMR")
    for i, m in enumerate(("000", "001")):
        add_calc(gui, "o%d" % i, m)
        add_calc(gui, "f%d" % i, m, recipe=freq)
        add_calc(gui, "n%d" % i, m, recipe=nmr)
    by = gui.project.calc_by_id
    select(gui, tab, "n0", "n1")
    assert tab.parent_combo["values"] == ("OPT  " + opt, "FREQ  " + freq)
    assert str(tab.orbitals_box["state"]) == "disabled"
    tab.rb_parent.invoke()                          # the OPT comes first
    assert [by(n).geometry_source for n in ("n0", "n1")] == ["parent:o0", "parent:o1"]
    assert tab.parent_var.get() == "OPT  " + opt
    tab.orbitals_box.invoke()
    assert [by(n).orbital_source for n in ("n0", "n1")] == ["parent:o0", "parent:o1"]
    tab.gate_var.set(workflow.PREDICATES["no_imaginary_freqs"])
    tab.gate_combo.event_generate("<<ComboboxSelected>>")
    assert [by(n).gate["source"] for n in ("n0", "n1")] == ["f0", "f1"]     # the FREQ, not the OPT
    assert tab.gate_source_var.get() == "FREQ  " + freq
    tab.gate_var.set(ALWAYS)
    tab.gate_combo.event_generate("<<ComboboxSelected>>")
    assert by("n0").gate is None and by("n1").gate is None
    tab.rb_init.invoke()
    assert (by("n0").parent_id, by("n0").orbital_source) == (None, None)
    # the file field waits for a name
    tab.rb_file.invoke()
    assert by("n0").geometry_source == "initial" and tab.geom_mode_var.get() == "file"
    tab.geom_path_var.set("my.xyz")
    assert by("n1").geometry_source == "file:my.xyz"
    # an OPT cannot start from what starts from it
    tab.rb_parent.invoke()
    select(gui, tab, "o0")
    assert [t.split()[0] for t in tab.parent_combo["values"]] == ["FREQ"]


def test_some_have_nothing_to_start_from(gui, tab):
    freq = recipe(gui, "FREQ")
    add_calc(gui, "o0", "000")
    add_calc(gui, "f0", "000", recipe=freq)
    add_calc(gui, "f1", "001", recipe=freq)
    select(gui, tab, "f0", "f1")
    assert tab.parent_combo["values"][0].endswith("(for 1 of 2)")
    tab.rb_parent.invoke()
    assert gui.project.calc_by_id("f0").parent_id == "o0"
    assert gui.project.calc_by_id("f1").parent_id is None
    assert "Changed 1 of 2; the other has no calculation to take it from." in said(gui)


# -------------------------------------------------- constraints of several

def test_one_angle_for_each(gui, tab):
    a, b = add_calc(gui, "c1", "000"), add_calc(gui, "c2", "001")
    add_calc(gui, "c3", "001", recipe=recipe(gui, "FREQ"))
    select(gui, tab, "c1", "c2", "c3")
    tab.cons_button.invoke()                        # the FREQ is not asked
    w = window(gui, GeomSpecDialog)
    assert len(w._targets) == 2
    w._add_row(focus=True)
    w._rows[0]["atoms"].insert(0, "1 0 2")
    assert w._rows[0]["type_var"].get()[0] == "A"   # three atoms are an angle
    w._rows[0]["each"].set(True)
    w._one_each(w._rows[0])
    gui.update()
    first = w._rows[0]["entries"][0]
    w.clipboard_clear()
    w.clipboard_append("115,5\r\n125\r\n")
    first.event_generate("<<Paste>>")
    w._add_row("B", "0 1", "1.0")
    w._save()
    angle = {"type": "A", "atoms": [1, 0, 2]}
    bond = {"type": "B", "atoms": [0, 1], "value": 1.0}
    assert a.geom_spec["constraints"] == [dict(angle, value=115.5), bond]
    assert b.geom_spec["constraints"] == [dict(angle, value=125.0), bond]
    assert tab.constraints_var.get() == "2 of 3 have some"
    select(gui, tab, "c1", "c2")
    assert tab.constraints_var.get() == "2 constraints, values differ"
    tab.cons_button.invoke()
    w = window(gui, GeomSpecDialog)
    gui.update()
    assert [e.get() for e in w._rows[0]["entries"]] == ["115.5", "125.0"]
    assert w._rows[1]["value_var"].get() == "1.0"
    w._rows[0]["values"][1].set("-")                # not for this one
    w._save()
    assert b.geom_spec["constraints"] == [bond]
    gui.app.on_undo()
    assert len(b.geom_spec["constraints"]) == 2


def test_problems_name_the_calculation(gui, tab):
    add_molecule(gui, "odd", atoms=[("C", 0.0, 0.0, 0.0), ("O", 0.0, 0.0, 1.2)])
    add_calc(gui, "c1", "000")
    add_calc(gui, "c2", "odd")
    select(gui, tab, "c1", "c2")
    tab.cons_button.invoke()
    w = window(gui, GeomSpecDialog)
    w._add_row("A", "1 0 2", "110")
    gui.update()
    assert "Atoms 1 0 2 are H O H in 000, but O C ? in odd." in w._odd["text"]
    w._save()
    assert "odd: Constraint 1: atom index 2 is out of range" in gui.boxes.text()
    assert gui.windows(GeomSpecDialog)
    w._rows[0]["atoms_var"].set("a b")
    w._save()
    assert "'a b' are not atom numbers" in gui.boxes.text()
    w.destroy()


def test_constraints_right_after_adding(gui, tab):
    tab.on_add()
    w = window(gui)
    w._recipe_list.choose([opt_recipe(gui)])
    gui.update()
    w.constraints.set(True)
    w.add()
    d = window(gui, GeomSpecDialog)
    assert len(d._targets) == 3
    d.clipboard_clear()
    d.clipboard_append("%geom Constraints\n { A 1 0 2 110 C }\n end\nend\n")
    d._paste()
    key(gui, d, "Return", state=0x4)                # Ctrl+Enter
    assert [c.geom_spec["constraints"][0]["value"] for c in gui.project.planned_calcs] == [110.0] * 3


def test_different_scans_stay_unless_replaced(gui, tab):
    scan = {"type": "B", "atoms": [0, 1], "start": 1.0, "end": 2.0, "steps": 5}
    a = add_calc(gui, "c1", "000", geom_spec={"constraints": [], "scans": [scan]})
    b = add_calc(gui, "c2", "001")
    tab._edit_geom_specs([a, b])
    w = window(gui, GeomSpecDialog)
    assert "different scans" in w._scan_empty["text"]
    w._add_row("A", "1 0 2", "")
    w._save()
    assert a.geom_spec["scans"] == [scan] and b.geom_spec["scans"] == []
    assert "value" not in b.geom_spec["constraints"][0]


# ------------------------------------------------------ several molecules

def test_charge_multiplicity_and_comment_of_several_molecules(gui):
    a = add_molecule(gui, "a", charge_unknown=True)
    b = add_molecule(gui, "b", charge=1, multiplicity=2, comment="old")
    c = add_molecule(gui, "c", charge=2)
    c.locked = True
    t = on_tab(gui, "molecules_tab")
    t.refresh()
    select(gui, t, "a", "b", "c")
    assert "Edit 3 selected molecules (1 locked, left out)" == t._edit_frame["text"]
    assert (t.charge_var.get(), t.name_var.get()) == (DIFFERENT, "")
    entry = t._batch_entries["charge"]
    focus(gui, entry)
    assert t.charge_var.get() == ""
    entry.insert(0, "-")                            # not a number yet
    assert a.charge_unknown and b.charge == 1
    entry.insert("end", "2")
    assert (a.charge, a.charge_unknown, b.charge, c.charge) == (-2, False, -2, 2)
    # nobody had said anything about a: the lowest multiplicity that fits; b keeps its own
    assert a.multiplicity == 1 and b.multiplicity == 2 and t.mult_var.get() == DIFFERENT
    assert "does not fit the electrons of b." in t._charge_note_text.get()
    t._batch_entries["mult"].delete(0, "end")
    t.mult_var.set("1")
    assert b.multiplicity == 1 and not t._charge_note_text.get()
    t.comment_var.set("both")
    assert (a.comment, b.comment, c.comment) == ("both", "both", "")
    for _ in range(3):
        gui.app.on_undo()
    assert a.charge_unknown and (b.charge, b.multiplicity, b.comment) == (1, 2, "old")
    assert t.charge_var.get() == DIFFERENT and len(t.tree.selection()) == 3
    select(gui, t, "b")
    assert t.charge_var.get() == "1" and t.name_var.get() == "b"
    assert (a.name, b.name) == ("a", "b")


def test_only_locked_molecules(gui):
    for n in ("a", "b"):
        add_molecule(gui, n).locked = True
    t = on_tab(gui, "molecules_tab")
    t.refresh()
    select(gui, t, "a", "b")
    assert "all locked" in t._edit_frame["text"] and t.charge_var.get() == "0"
    assert str(t._batch_entries["charge"]["state"]) == "disabled"
    t._toggle_lock_selected()
    assert str(t._batch_entries["charge"]["state"]) == "normal"


# ------------------------------------------------ starting from something else than an OPT

def test_deriving_from_a_single_point_can_be_built(gui, tab):
    """It writes no .xyz, so the new one waited for one for ever."""
    sp = add_calc(gui, recipe=recipe(gui, "SP"))
    tab.refresh()
    select(gui, tab, sp.id)
    tab.on_build()
    key(gui, tab.tree, "c", state=CTRL)
    key(gui, tab.tree, "v", state=CTRL)
    new = gui.project.planned_calcs[-1]
    assert tab.tree.selection() == (new.id,)        # so that its recipe can be chosen
    tab.recipe_var.set(recipe(gui, "NMR"))
    tab.recipe_combo.event_generate("<<ComboboxSelected>>")
    gui.update()
    tab.on_build()
    assert new.exported, said(gui)
    new.exported, new.orbital_source = False, new.geometry_source
    tab.refresh()
    tab.on_build()                                  # its orbitals are not there yet
    assert not new.exported


def test_the_table_of_values_is_scrolled_into_view(gui, tab):
    """On a small screen it lies below the edge of the window."""
    calcs = [add_calc(gui, "c%d" % i, m) for i, m in enumerate(("000", "001", "002"))]
    tab._edit_geom_specs(calcs)
    w = window(gui, GeomSpecDialog)
    w._area._room = (0, 0, 800, 420)
    w._add_row("A", "1 0 2", "110")
    w._rows[0]["each"].set(True)
    w._one_each(w._rows[0])
    gui.update()
    canvas = w._area.canvas

    def visible(e):
        top = e.winfo_rooty() - canvas.winfo_rooty()
        return 0 <= top and top + e.winfo_height() <= canvas.winfo_height()
    assert w._area.inner.winfo_height() > canvas.winfo_height()     # it does not fit
    entries = w._rows[0]["entries"]
    assert visible(entries[0])
    canvas.yview_moveto(0)
    entries[2].focus_force()
    gui.update()
    assert visible(entries[2])
    w.destroy()


def test_another_charge_means_building_again(gui, tab):
    """Or the input with the old charge would be submitted."""
    t = gui.molecules
    built = add_calc(gui, "b", "000", exported=True, inp_path="calcs/000/000.inp")
    sent = add_calc(gui, "s", "000", exported=True, job_id="7")
    other = add_calc(gui, "o", "001", exported=True)
    t.refresh()
    t.tree.selection_set("000")
    gui.update()
    t.charge_var.set("0")                           # no change
    assert built.exported
    t.charge_var.set("-2")
    assert not built.exported and sent.exported and other.exported
    built.exported = True                           # built with -2 now
    gui.app.on_undo()
    assert gui.project.molecules[0].charge == 0, gui.app.status_var.get()
    assert not built.exported
    built.exported = True
    t.tree.selection_set(("000", "001"))
    gui.update()
    t._batch_vars["comment"].set("x")
    assert built.exported and other.exported
    t._batch_vars["charge"].set("2")
    assert not built.exported and not other.exported and sent.exported
    assert "2 calculations have to be built again" in gui.app.status_var.get()
