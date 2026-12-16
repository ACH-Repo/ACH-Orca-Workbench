"""The Molecules tab in the real (hidden) window: the round trip with a 3D
editor, double-clicks, and the charge of imported structures.

The editor is a stand-in: `editor` records what would have been launched, and
the test saves the file itself, the way MoloM does."""

import json
import os
import sys

import pytest

pytest.importorskip("tkinter")
pytest.importorskip("rdkit")

from orca_workbench.core import config as config_mod
from orca_workbench.core import coords as coords_mod
from orca_workbench.core.project import Molecule
from test_windows import WATER, add_calc, add_molecule


def made(smiles):
    return coords_mod.smiles_to_xyz(smiles, prefer_rdkit_only=True)[0]


class Child(object):
    def __init__(self, args, env, label):
        self.args, self.env, self.label = args, env, label
        self.code = None
        self.pid = 0

    def poll(self):
        return self.code

    @property
    def path(self):
        return self.args[1]

    def save(self, atoms, comment=""):
        """Write the file as MoloM does: a plain comment line, two spaces."""
        with open(self.path, "w") as fh:
            fh.write("{}\n{}\n".format(len(atoms), comment))
            for a in atoms:
                fh.write("{}  {:.6f}  {:.6f}  {:.6f}\n".format(*a))


@pytest.fixture
def editor(gui, monkeypatch, tmp_path):
    """MoloM is set as 3D editor; returns the list of launches."""
    from orca_workbench.ui import geometry_trip, starting
    program = tmp_path / "molom.exe"
    program.write_text("")
    config_mod.set_value("editor_3d_path", str(program))
    monkeypatch.setattr(geometry_trip, "POLL_MS", 20)
    launched = []

    def start(app, args, env=None, label="", name=None):
        launched.append(Child(args, env, label))
        return launched[-1]
    monkeypatch.setattr(starting, "start", start)
    return launched


def double_click(gui, name, monkeypatch, column="#2"):
    tab = gui.molecules
    tab.refresh()
    monkeypatch.setattr(tab.tree, "identify_row", lambda y: name)
    monkeypatch.setattr(tab.tree, "identify_column", lambda x: column)

    class E(object):
        x = y = 5
    return tab._on_double_click(E)


def lines(gui):
    from orca_workbench.ui.geometry_trip import TripLine
    return [w for w in gui.windows(TripLine) if w.winfo_manager()]


def row(gui, name="000"):
    values = gui.molecules.tree.item(name)["values"]
    return dict(zip(("status", "name", "filename", "smiles", "charge", "mult", "lock"), values))


# ------------------------------------------------------------ the round trip

def test_double_click_opens_the_round_trip_and_takes_over_what_is_saved(
        gui, editor, monkeypatch):
    mol = add_molecule(gui, atoms=made("CCC"), smiles="CCC")
    double_click(gui, "000", monkeypatch)
    child, = editor
    path = os.path.join(gui.folder, "XYZ_INI", "000.xyz")
    assert child.path == path and child.label == "000"
    assert child.env["MOLOM_ROUNDTRIP_FILE"] == os.path.abspath(path)
    # The editor is told the charge the record has.
    assert json.loads(coords_mod.read_xyz_comments(path)[0])["charge"] == 0
    line, = lines(gui)
    assert "'000' is open in MoloM. Press Ctrl+S there" in line.text.get()

    child.save(made("CC"), "p | SMILES: CC")
    assert gui.pump(lambda: mol.smiles == "CC")
    gui.update()
    assert "8 atoms (before: 11). New SMILES: CC." in line.text.get()
    assert row(gui)["smiles"] == "CC" and row(gui)["status"] == "ok (edited)"
    # The comment line is ours again, and that is not taken for another save.
    said = json.loads(coords_mod.read_xyz_comments(path)[0])
    assert said["smiles"] == "CC" and said["charge"] == 0 and "file_comment" not in said
    text = line.text.get()
    gui.pump(lambda: False, 0.2)
    assert line.text.get() == text

    child.code = 0
    gui.pump(lambda: not gui.molecules.trips.any_open)
    assert lines(gui) == [line]            # what came back stays until it is closed
    line.close_button.invoke()
    assert lines(gui) == []
    assert not gui.boxes.seen


def test_a_missing_hydrogen_marks_the_smiles_and_asks_for_the_charge(gui, editor, monkeypatch):
    mol = add_molecule(gui, atoms=made("CC(=O)O"), smiles="CC(=O)O")
    gui.molecules.refresh()
    gui.molecules.tree.selection_set("000")
    gui.update()
    double_click(gui, "000", monkeypatch)
    acetate = made("CC(=O)[O-]")
    editor[0].save(acetate, "SMILES: CC(=O)O")
    assert gui.pump(lambda: mol.outdated_smiles)
    gui.update()
    line, = lines(gui)
    assert "no longer fits and is marked as outdated" in line.text.get()
    assert line.charge_button.winfo_manager()
    tab = gui.molecules
    assert row(gui)["smiles"] == "(outdated) CC(=O)O"
    assert tab.tree.item("000")["tags"] == ["check"]
    assert tab.smiles_var.get() == ""
    assert "CC(=O)O" in tab._smiles_note_text.get()
    assert "31 electrons" in tab._charge_note_text.get()

    from orca_workbench.ui.charge_dialog import ChargeDialog

    def answer():
        d, = gui.windows(ChargeDialog)
        r, = d.rows
        assert r.charge.get() == "0" and "31 electrons" in r.verdict.get() or r.mult.get() == "2"
        r.charge.set("-1")
        assert r.mult.get() == "1" and "32 electrons: fits" in r.verdict.get()
        d.ok()
    gui.root.after(100, answer)
    line.charge_button.invoke()
    assert (mol.charge, mol.multiplicity) == (-1, 1)
    assert mol.smiles and mol.outdated_smiles is None      # read off with the right charge
    assert not line.charge_button.winfo_manager()
    assert tab._charge_note_text.get() == "" and tab._smiles_note_text.get() == ""


def test_the_charge_can_be_set_in_the_form_too(gui, editor, monkeypatch):
    mol = add_molecule(gui, atoms=made("CC(=O)[O-]"), method="edited",
                       outdated_smiles="CC(=O)O")
    tab = gui.molecules
    tab.refresh()
    tab.tree.selection_set("000")
    gui.update()
    tab.charge_var.set("-1")
    assert mol.smiles and mol.outdated_smiles is None
    assert tab.smiles_var.get() == mol.smiles
    # ... and the JSON string in the file follows.
    path = os.path.join(gui.folder, mol.xyz_path)
    assert gui.pump(lambda: '"charge": -1' in (coords_mod.read_xyz_comments(path) or [""])[0], 4)


def test_old_smiles_can_be_kept(gui):
    mol = add_molecule(gui, atoms=WATER, method="edited", outdated_smiles="O")
    tab = gui.molecules
    tab.refresh()
    tab.tree.selection_set("000")
    gui.update()
    tab.on_keep_old_smiles()
    assert mol.smiles == "O" and mol.outdated_smiles is None
    assert tab._smiles_note_text.get() == ""


def test_a_molecule_is_not_opened_twice(gui, editor, monkeypatch):
    add_molecule(gui)
    double_click(gui, "000", monkeypatch)
    double_click(gui, "000", monkeypatch)
    assert len(editor) == 1
    assert "already open in MoloM" in gui.app.status_var.get()
    editor[0].code = 0
    assert gui.pump(lambda: not gui.molecules.trips.trips)
    assert "closed without a new geometry" in gui.app.status_var.get()
    double_click(gui, "000", monkeypatch)
    assert len(editor) == 2


def test_the_comment_a_file_came_with_survives_an_edit(gui, editor, monkeypatch):
    gui.molecules._import_paths([xyz_file(
        gui, "a.xyz", made("CCC"), "from a paper (charge 0), table 3")])
    double_click(gui, "a", monkeypatch)
    for smiles in ("CC", "C"):
        editor[0].save(made(smiles), "imported from a.xyz | SMILES: " + smiles)
        assert gui.pump(lambda: gui.project.molecules[0].smiles == smiles)
        gui.update()
        said = json.loads(coords_mod.read_xyz_comments(editor[0].path)[0])
        assert said["file_comment"] == "from a paper (charge 0), table 3"
        assert said["smiles"] == smiles and said["charge"] == 0


def test_closing_the_line_does_not_lose_a_later_save(gui, editor, monkeypatch):
    mol = add_molecule(gui, atoms=made("CCC"), smiles="CCC")
    double_click(gui, "000", monkeypatch)
    lines(gui)[0].close_button.invoke()
    assert lines(gui) == []
    editor[0].save(made("CC"))
    assert gui.pump(lambda: mol.smiles == "CC")
    assert len(lines(gui)) == 1


def test_a_launcher_that_ends_at_once_is_not_the_end_of_the_round_trip(
        gui, editor, monkeypatch, tmp_path):
    (tmp_path / "avogadro2.exe").write_text("")
    config_mod.set_value("editor_3d_path", str(tmp_path / "avogadro2.exe"))
    mol = add_molecule(gui, atoms=made("CCC"), smiles="CCC")
    double_click(gui, "000", monkeypatch)
    editor[0].code = 0
    gui.pump(lambda: False, 0.2)
    editor[0].save(made("CC"))
    assert gui.pump(lambda: mol.smiles == "CC")


def test_an_error_while_taking_a_save_over_does_not_end_the_watch(
        gui, editor, monkeypatch):
    mol = add_molecule(gui, atoms=made("CCC"), smiles="CCC")
    double_click(gui, "000", monkeypatch)
    trips = gui.molecules.trips
    errors = []
    monkeypatch.setattr(gui.root, "report_callback_exception", lambda *a: errors.append(a[1]))
    real = trips._take
    monkeypatch.setattr(trips, "_take", lambda *a: {}["broken"])
    editor[0].save(made("CC"))
    assert gui.pump(lambda: errors)
    monkeypatch.setattr(trips, "_take", real)
    editor[0].save(made("C"))
    assert gui.pump(lambda: mol.smiles == "C")


def test_removing_the_molecule_ends_the_watch(gui, editor, monkeypatch):
    add_molecule(gui)
    double_click(gui, "000", monkeypatch)
    gui.project.molecules = []
    assert gui.pump(lambda: not gui.molecules.trips.trips)
    assert lines(gui) == []


def test_rows_are_not_renumbered_while_one_is_open(gui, editor, monkeypatch):
    add_molecule(gui, "000")
    add_molecule(gui, "001")
    double_click(gui, "000", monkeypatch)
    gui.molecules._apply_new_order(["001", "000"])
    assert [m.filename for m in gui.project.molecules] == ["001", "000"]
    gui.molecules.trips.close(gui.molecules.trips.trips[0])
    gui.molecules._apply_new_order(["001", "000"])
    assert [m.filename for m in gui.project.molecules] == ["000", "001"]


# ------------------------------------------------------------ what a double-click does

def test_empty_molecule_is_drawn_in_the_editor(gui, editor, monkeypatch):
    mol = Molecule(name="new", filename="000")
    gui.project.molecules.append(mol)
    double_click(gui, "000", monkeypatch)
    child, = editor
    assert coords_mod.read_complete_xyz(child.path) == ([], "")
    assert mol.xyz_path is None and not mol.generated
    assert "Draw it in MoloM" in lines(gui)[0].text.get()
    child.save(made("O"))
    assert gui.pump(lambda: mol.generated)
    assert mol.xyz_path == "XYZ_INI/000.xyz"
    assert (mol.smiles, mol.charge, mol.multiplicity) == ("O", 0, 1)
    assert row(gui)["status"] == "ok (drawn)"


def test_the_empty_file_goes_when_nothing_was_drawn(gui, editor, monkeypatch):
    gui.project.molecules.append(Molecule(name="new", filename="000"))
    double_click(gui, "000", monkeypatch)
    editor[0].code = 0
    assert gui.pump(lambda: not gui.molecules.trips.trips)
    assert not os.path.exists(editor[0].path)


def test_a_file_left_by_a_removed_molecule_is_not_emptied(gui, editor, monkeypatch):
    old = os.path.join(gui.folder, "XYZ_INI", "000.xyz")
    coords_mod.write_xyz(old, WATER)
    gui.project.molecules.append(Molecule(name="new", filename="000"))
    double_click(gui, "000", monkeypatch)
    assert editor[0].path != old and len(coords_mod.read_xyz(old)[0]) == 3


def test_a_molecule_with_only_a_smiles_gets_its_coordinates_first(gui, editor, monkeypatch):
    mol = Molecule(name="new", filename="000", smiles="CC")
    gui.project.molecules.append(mol)
    double_click(gui, "000", monkeypatch)
    assert mol.generated and len(coords_mod.read_xyz(editor[0].path)[0]) == 8


def test_a_locked_molecule_is_only_shown(gui, editor, monkeypatch):
    add_molecule(gui, locked=True)
    double_click(gui, "000", monkeypatch)
    assert "MOLOM_ROUNDTRIP_FILE" not in editor[0].env
    assert "to view only" in gui.app.status_var.get() and lines(gui) == []


def test_without_an_editor_the_double_click_shows_the_molecule(gui, monkeypatch):
    """The gateway: no program configured, molden is offered in the path window."""
    from orca_workbench.ui.molecules_tab import OpenXyzDialog
    add_molecule(gui)
    double_click(gui, "000", monkeypatch)
    gui.update()
    assert len(gui.windows(OpenXyzDialog)) == 1
    gui.windows(OpenXyzDialog)[0].destroy()
    gui.project.molecules.append(Molecule(name="new", filename="001"))
    double_click(gui, "001", monkeypatch)
    assert "has no coordinates yet" in gui.app.status_var.get() and not gui.boxes.text()


def test_the_lock_column_does_not_open_anything(gui, editor, monkeypatch):
    add_molecule(gui)
    double_click(gui, "000", monkeypatch, column="#7")
    assert editor == []


def test_right_click_menu_has_both(gui, editor):
    mol = add_molecule(gui)
    menu = gui.molecules._row_menu(mol)
    assert menu.entrycget(0, "label") == "Edit geometry in MoloM"
    assert menu.entrycget(1, "label") == "View geometry only (3D)"
    menu.invoke(1)
    assert "MOLOM_ROUNDTRIP_FILE" not in editor[0].env
    menu.invoke(0)
    assert "MOLOM_ROUNDTRIP_FILE" in editor[1].env


# ------------------------------------------------------------ the charge at import

def xyz_file(gui, name, atoms, comment=""):
    path = os.path.join(gui.folder, name)
    with open(path, "w") as fh:
        fh.write("{}\n{}\n".format(len(atoms), comment))
        for a in atoms:
            fh.write("{} {} {} {}\n".format(*a))
    return path


def texts_in(widget):
    out = []
    for w in widget.winfo_children():
        if w.winfo_class() == "TLabel":
            out.append(str(w.cget("text")))
        out += texts_in(w)
    return out


def test_several_files_without_a_charge_open_no_window(gui):
    """Christian, 2026-12-16: no window for a batch. A bar, yellow rows, and the
    charge window only when its button is pressed."""
    from orca_workbench.ui.charge_dialog import ChargeDialog
    acetate = made("CC(=O)[O-]")
    paths = [xyz_file(gui, "json.xyz", acetate, '{"charge": -1, "comment": "c"}'),
             xyz_file(gui, "text.xyz", acetate, "start of a scan (charge -1, gas phase)"),
             xyz_file(gui, "smiles.xyz", acetate, '{"smiles": "CC(=O)[O-]"}'),
             xyz_file(gui, "plain.xyz", acetate, "from a paper"),
             xyz_file(gui, "later.xyz", WATER)]
    seen = []
    tab = gui.molecules

    def answer():
        d, = gui.windows(ChargeDialog)
        seen.append(len(d.rows))
        assert d.rows[0].charge.get() == ""                # nothing is suggested as 0
        assert texts_in(d).count("from a paper") == 1      # what the file itself said
        d.rows[0].charge.set("-1")
        assert d.rows[0].mult.get() == "1"
        d.ok()
    tab._import_paths(paths)
    assert not gui.windows(ChargeDialog) and not gui.boxes.seen
    assert len(gui.project.molecules) == 5
    assert "2 without a charge" in gui.app.status_var.get()
    assert "Charge of 1 read from the text" in gui.app.status_var.get()
    assert tab.notices.text("charge").startswith("2 molecules have no charge")
    assert [f for f in tab.tree.get_children() if "nocharge" in tab.tree.item(f, "tags")] \
        == ["plain", "later"]
    gui.root.after(100, answer)
    tab.on_set_charges()
    assert seen == [2]
    assert tab.notices.text("charge").startswith("'later' has no charge")
    by = {m.filename: m for m in gui.project.molecules}
    assert [by[n].charge for n in ("json", "text", "smiles", "plain")] == [-1] * 4
    assert [by[n].multiplicity for n in ("json", "text", "smiles", "plain")] == [1] * 4
    assert not by["plain"].charge_unknown and by["later"].charge_unknown
    assert row(gui, "later")["charge"] == "?" and row(gui, "plain")["charge"] == -1
    assert "nocharge" not in tab.tree.item("plain", "tags")
    # The answer is in the copy of the file, so the next import does not ask.
    said = json.loads(coords_mod.read_xyz_comments(
        os.path.join(gui.folder, "XYZ_INI", "plain.xyz"))[0])
    assert said["charge"] == -1 and said["file_comment"] == "from a paper"
    assert "charge" not in json.loads(coords_mod.read_xyz_comments(
        os.path.join(gui.folder, "XYZ_INI", "later.xyz"))[0])


def test_one_file_without_a_charge_is_asked_for_at_once(gui):
    from orca_workbench.ui.charge_dialog import ChargeDialog
    paths = [xyz_file(gui, "said.xyz", WATER, "charge 0"), xyz_file(gui, "plain.xyz", WATER)]

    def answer():
        d, = gui.windows(ChargeDialog)
        assert len(d.rows) == 1
        d.rows[0].charge.set("1")
        d.ok()
    gui.root.after(100, answer)
    gui.molecules._import_paths(paths)
    assert [(m.charge, m.multiplicity) for m in gui.project.molecules] == [(0, 1), (1, 2)]
    assert not gui.molecules.notices.text("charge")


def test_the_bar_goes_away_by_itself(gui):
    """Once the charges are typed in the fields, and with Ctrl+Z it comes back."""
    tab = gui.molecules
    for name in ("000", "001"):
        add_molecule(gui, name, charge_unknown=True)
    tab.refresh()
    assert "2 molecules" in tab.notices.text("charge")
    for name in ("000", "001"):
        tab.tree.selection_set(name)
        gui.update()
        tab.charge_var.set("0")
    assert not tab.notices.text("charge")
    assert not [f for f in tab.tree.get_children() if "nocharge" in tab.tree.item(f, "tags")]
    gui.app.on_undo()
    assert "'001' has no charge" in tab.notices.text("charge")
    assert gui.project.molecules[1].charge_unknown and tab.charge_var.get() == ""


def test_locked_rows_stay_grey(gui):
    tab = gui.molecules
    mol = add_molecule(gui, charge_unknown=True)
    mol.locked = True
    tab.refresh()
    assert tab.tree.item("000", "tags")[0] == "locked"


def test_hundreds_of_molecules_in_the_charge_window(gui):
    from orca_workbench.ui import charge_dialog
    n = charge_dialog.MOST + 240
    d = charge_dialog.ChargeDialog(gui.root, [{"name": str(i), "atoms": WATER}
                                              for i in range(n)], "t", "x")
    assert len(d.rows) == charge_dialog.MOST
    d.rows[0].charge.set("1")
    d.ok()
    assert len(d.result) == n and d.result[0] == (1, 2) and d.result[-1] == (None, 1)
    d = charge_dialog.ChargeDialog(gui.root, [{"name": str(i), "atoms": WATER}
                                              for i in range(n)], "t", "x")
    d.same.set("-1")
    d.fill_all()
    d.rows[0].charge.set("0")
    d.ok()
    assert d.result == [(0, 1)] + [(-1, 2)] * (n - 1)


def test_every_look_can_show_a_missing_charge():
    """The text must be readable on the yellow: at least 4.5 to 1 (WCAG)."""
    from orca_workbench.core import theme

    def light(colour):
        parts = [int(colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        parts = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    for skin_id in ("default", "dark", "aero", "boombox"):
        skin = theme.get_skin(skin_id)
        yellow = skin["tags"]["nocharge"]
        text = skin["tag_fg"] or "#000000"
        a, b = sorted((light(yellow), light(text)), reverse=True)
        assert (a + 0.05) / (b + 0.05) >= 4.5, (skin["id"], yellow, text)
        assert yellow != skin["tags"]["locked"]


def test_no_question_when_every_file_gives_a_charge(gui):
    path = xyz_file(gui, "a.xyz", WATER, '{"charge": 0, "multiplicity": 3}')
    gui.molecules._import_paths([path])
    mol, = gui.project.molecules
    assert (mol.charge, mol.multiplicity, mol.charge_unknown) == (0, 3, False)


def test_an_unknown_charge_stops_the_build_until_it_is_entered(gui):
    mol = add_molecule(gui, charge_unknown=True)
    calc = add_calc(gui)
    ct = gui.calculations
    recipe = gui.app.get_recipe(calc.recipe_name)
    assert ct._validate(calc, mol, recipe) == (False, "charge not set (Molecules tab)")
    ct._build_calcs([calc])
    assert not calc.exported
    tab = gui.molecules
    tab.refresh()
    tab.tree.selection_set("000")
    gui.update()
    assert tab.charge_var.get() == "" and "not known" in tab._charge_note_text.get()
    tab.charge_var.set("1")
    assert mol.charge == 1 and not mol.charge_unknown
    assert mol.multiplicity == 2 and tab.mult_var.get() == "2"     # 9 electrons
    assert tab._charge_note_text.get() == ""
    ct._build_calcs([calc])
    with open(os.path.join(gui.folder, calc.inp_path)) as fh:
        assert "* xyz 1 2" in fh.read()


def test_pasted_coordinates_are_asked_for_too(gui):
    from orca_workbench.ui.charge_dialog import ChargeDialog
    tab = gui.molecules
    tab.clipboard_clear()
    tab.clipboard_append("3\n\n" + "\n".join("{} {} {} {}".format(*a) for a in WATER))

    def answer():
        d, = gui.windows(ChargeDialog)
        d.rows[0].charge.set("0")
        d.ok()
    gui.root.after(100, answer)
    tab.on_paste()
    mol, = gui.project.molecules
    assert (mol.filename, mol.charge, mol.multiplicity) == ("000", 0, 1)
    assert "pasted from clipboard" in mol.comment


def test_charge_window_fills_all_rows(gui):
    from orca_workbench.ui.charge_dialog import ChargeDialog
    d = ChargeDialog(gui.root, [{"name": str(i), "atoms": WATER} for i in range(40)], "t", "x")
    gui.update()
    d.same.set("2-")
    d.fill_all()
    d.rows[3].charge.set("")
    d.rows[4].charge.set("abc")
    d.ok()
    assert d.result is None and d.winfo_exists()           # "abc" is not a charge
    d.rows[4].charge.set("+1")
    d.ok()
    assert d.result[0] == (-2, 1) and d.result[3][0] is None and d.result[4] == (1, 2)


def test_form_fields_do_not_lie_on_top_of_each_other(gui):
    """Also not with both notes shown between them."""
    add_molecule(gui, charge_unknown=True, outdated_smiles="CCC")
    tab = gui.molecules
    tab.refresh()
    tab.tree.selection_set("000")
    gui.update()
    cells = [(w.grid_info()["row"], w.grid_info()["column"])
             for w in tab._edit_frame.grid_slaves()]
    assert len(cells) == 2 * 7 + 2 and len(set(cells)) == len(cells)
    labels = {w.grid_info()["row"]: str(w.cget("text")) for w in tab._edit_frame.grid_slaves(column=0)}
    order = [labels[r].split(" ")[0] for r in sorted(labels)]
    assert order == ["Name:", "Filename", "SMILES:", "Coord-gen", "Charge:", "Multiplicity:",
                     "Comment:"]
    rows = sorted(r for r, _c in cells)
    note_rows = [w.grid_info()["row"] for w in (tab._smiles_note, tab._charge_note)]
    assert labels[note_rows[0] - 1].startswith("SMILES") and rows
    assert labels[note_rows[1] - 1].startswith("Multiplicity")


# ------------------------------------------------------------ "Starting MoloM ..."

def test_the_sign_is_shown_until_the_program_has_a_window(gui, monkeypatch):
    from orca_workbench.core import procs
    from orca_workbench.ui import starting
    monkeypatch.setattr(starting, "POLL_MS", 20)
    has_window = []
    monkeypatch.setattr(procs, "has_window", lambda pid: bool(has_window))
    child = Child(["molom.exe"], None, "")
    sign = gui.app.start_sign
    sign.watch(child, "MoloM", "000")
    gui.pump(lambda: False, 0.1)
    assert sign.active and sign.winfo_manager()
    assert sign.text.get() == "Starting MoloM for 000 ..."
    has_window.append(1)
    assert gui.pump(lambda: not sign.active)
    assert not sign.winfo_manager() and not gui.boxes.seen


def test_a_program_that_fails_to_start_is_reported(gui, monkeypatch):
    from orca_workbench.ui import starting
    monkeypatch.setattr(starting, "POLL_MS", 20)
    child = starting.start(gui.app, [sys.executable, "-c", "import sys; sys.exit(3)"])
    child.wait()
    assert gui.pump(lambda: gui.boxes.seen)
    assert "exit code 3" in gui.boxes.text()


@pytest.mark.skipif(sys.platform != "win32", reason="windows of other programs: Windows only")
def test_a_window_of_a_child_process_is_seen():
    import subprocess
    import time
    from orca_workbench.core import procs
    code = ("import subprocess, sys; subprocess.call([sys.executable, '-c', "
            "'import own_desktop; assert own_desktop.move_here(); "
            "import tkinter; r = tkinter.Tk(); r.geometry(\"60x40+0+0\"); r.after(4000, "
            "r.destroy); r.mainloop()'])")
    child = subprocess.Popen([sys.executable, "-c", code],
                             env=dict(os.environ, PYTHONPATH=os.path.dirname(__file__)),
                             **procs.hidden())
    try:
        assert procs.has_window(child.pid) is False
        end = time.time() + 8
        while not procs.has_window(child.pid) and time.time() < end:
            time.sleep(0.1)
        assert procs.has_window(child.pid) is True
    finally:
        child.wait(timeout=15)
    assert procs.has_window(child.pid) is False
