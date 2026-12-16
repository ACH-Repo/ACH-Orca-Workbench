"""A geometry that comes back from a 3D editor: the file, the watching, and
what it means for the record."""

import json
import os

import pytest

from orca_workbench.core import coords, geometry_edit, molom_link, roundtrip
from orca_workbench.core.project import Molecule, PlannedCalc, Project, load_project, save_project


def made(smiles):
    pytest.importorskip("rdkit")
    return coords.smiles_to_xyz(smiles, prefer_rdkit_only=True)[0]


def molecule(**kw):
    kw.setdefault("generated", True)
    return Molecule(name="p", filename="000", **kw)


# ------------------------------------------------------------ the launch

def test_the_variable_holds_the_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = molom_link.roundtrip_env("a.xyz", env={"PATH": "x", "MOLOM_GEOMSPEC_FILE": "old"})
    assert env["MOLOM_ROUNDTRIP_FILE"] == str(tmp_path / "a.xyz")
    assert env["PATH"] == "x" and "MOLOM_GEOMSPEC_FILE" not in env


def test_a_launch_to_view_or_to_define_constraints_asks_for_no_write_back():
    start = {"MOLOM_ROUNDTRIP_FILE": "left over"}
    assert "MOLOM_ROUNDTRIP_FILE" not in molom_link.plain_env(start)
    env = molom_link.launch_env("spec.json", start)
    assert "MOLOM_ROUNDTRIP_FILE" not in env and env["MOLOM_GEOMSPEC_FILE"] == "spec.json"
    assert start == {"MOLOM_ROUNDTRIP_FILE": "left over"}       # a copy each time


@pytest.mark.parametrize("program, as_editor, edits", [
    (r"C:\x\molom.EXE", True, True), (r"C:\x\molom.EXE", False, True),
    ("avogadro2", False, True), ("/opt/new-editor", True, True), ("/opt/new-editor", False, False),
    ("molden", True, False), (r"C:\x\PyMOLWin.exe", True, False), ("", True, False)])
def test_which_programs_can_edit(program, as_editor, edits):
    assert roundtrip.can_edit_geometry(program, as_editor) is edits


def test_program_names():
    assert roundtrip.friendly_name(r"C:\x\molom.EXE") == "MoloM"
    assert roundtrip.friendly_name("/usr/bin/avogadro2") == "Avogadro"
    assert roundtrip.friendly_name("/opt/thing.sh") == "thing"


# ------------------------------------------------------------ watching the file

WATER = [("O", 0.0, 0.0, 0.117), ("H", 0.0, 0.757, -0.469), ("H", 0.0, -0.757, -0.469)]


def test_a_save_is_noticed_once_and_only_when_complete(tmp_path):
    path = str(tmp_path / "a.xyz")
    coords.write_xyz(path, WATER)
    w = roundtrip.WatchedXyz(path)
    assert w.poll() is None
    with open(path, "w") as fh:
        fh.write("3\nSMILES: O\nO 0 0 0\nH 0 0 1\n")         # still writing
    assert w.poll() is None and w.poll() is None and w.poll() is None
    with open(path, "a") as fh:
        fh.write("H 0 1 0\n")
    assert w.poll() is None                                    # first look at it
    atoms, comment = w.poll()
    assert len(atoms) == 3 and comment == "SMILES: O"
    assert w.poll() is None
    coords.set_xyz_comment(path, {"name": "ours"})
    w.mark_known()
    assert w.poll() is None and w.poll() is None


def test_empty_file_to_draw_in(tmp_path):
    path = str(tmp_path / "XYZ_INI" / "a.xyz")
    roundtrip.write_empty_xyz(path)
    assert coords.read_complete_xyz(path) == ([], "")


def test_comment_line_is_replaced_and_the_rest_kept(tmp_path):
    path = str(tmp_path / "a.xyz")
    body = "O  0.0000000001   0.0 0.117\nH 0 0.757 -0.469\nH 0 -0.757 -0.469\n"
    with open(path, "w", newline="") as fh:
        fh.write(("3\nfrom a paper\n" + body).replace("\n", "\r\n"))
    assert coords.set_xyz_comment(path, {"charge": 0})
    with open(path, newline="") as fh:
        text = fh.read()
    assert text.split("\r\n", 2)[2] == body.replace("\n", "\r\n")
    assert json.loads(text.split("\r\n")[1]) == {"charge": 0, "file_comment": "from a paper"}
    assert not coords.set_xyz_comment(path, {"charge": 0})     # nothing to change
    # A key of somebody else stays, one of ours that is gone goes.
    coords.set_xyz_comment(path, {"charge": 1, "gen_smiles": "C", "source": "X"})
    coords.set_xyz_comment(path, {"charge": 2})
    said = json.loads(coords.read_xyz_comments(path)[0])
    assert said == {"charge": 2, "file_comment": "from a paper", "source": "X"}
    coords.set_xyz_comment(path, {"charge": 2}, keep_text=False)
    assert coords.read_xyz(path)[0][0] == ("O", 1e-10, 0.0, 0.117)


# ------------------------------------------------------------ what it means

def edit(mol, atoms, comment="", calcs=None):
    return geometry_edit.GeometryEdit(mol, atoms, comment, calcs=calcs, editor="MoloM")


def test_propane_to_ethane_and_back():
    mol = molecule(smiles="CCC")
    e = edit(mol, made("CCC"))
    out = e.take(made("CC"))
    assert mol.smiles == "CC" and mol.outdated_smiles is None and not out.attention
    assert "8 atoms (before: 11)" in out.text and "New SMILES: CC" in out.text
    assert mol.coords_locked and mol.method == "edited" and "hand-edited" in mol.comment
    out = e.take(made("CC")[:-1])                               # one H too few
    assert mol.smiles is None and mol.outdated_smiles == "CC"
    assert out.attention and out.needs_charge and "17 electrons" in out.text
    out = e.take(made("CCC"))
    assert mol.smiles == "CCC" and not out.attention
    assert mol.comment.count("hand-edited") == 1


def test_undoing_an_edit_of_a_complex_brings_its_smiles_back():
    zn = [("Zn", 0, 0, 0), ("O", 0, 0, 2.0), ("H", 0, .8, 2.5), ("H", 0, -.8, 2.5)]
    mol = molecule(smiles="[Zn+2].O", charge=2)
    e = edit(mol, zn)
    e.take(zn[:1])
    assert mol.smiles is None and mol.outdated_smiles == "[Zn+2].O"
    e.take(zn)
    assert mol.smiles == "[Zn+2].O" and mol.outdated_smiles is None


def test_saving_without_a_change_changes_nothing():
    mol = molecule(smiles="CCC")
    out = edit(mol, made("CCC")).take(made("CCC"))
    assert not out.changed and not mol.coords_locked and mol.comment == ""


def test_an_empty_save_is_not_taken_for_a_geometry():
    mol = molecule(smiles="CCC", gen_status="ok")
    out = edit(mol, made("CCC")).take([])
    assert out.attention and not mol.generated and mol.gen_status == "pending"
    assert mol.smiles == "CCC"


def test_charge_the_editor_writes_is_used():
    mol = molecule(smiles="CC(=O)O")
    e = edit(mol, made("CC(=O)O"), '{"charge": 0, "multiplicity": 1}')
    out = e.take(made("CC(=O)[O-]"), '{"charge": -1, "multiplicity": 1}')
    assert mol.charge == -1 and mol.smiles and not out.attention


def test_charge_in_the_file_that_was_there_before_does_not_undo_the_record():
    """The record was changed to -1 by hand; the file still says 0."""
    mol = molecule(smiles="CC(=O)[O-]", charge=-1)
    e = edit(mol, made("CC(=O)O"), '{"charge": 0}')
    e.take(made("CC(=O)[O-]"), '{"charge": 0}')
    assert mol.charge == -1


def test_a_drawn_molecule():
    mol = molecule(generated=False)
    out = edit(mol, []).take(made("O"))
    assert (mol.smiles, mol.charge, mol.multiplicity) == ("O", 0, 1)
    assert mol.method == "drawn" and mol.generated and not mol.charge_unknown
    assert out.text.startswith("3 atoms drawn in MoloM")


def test_a_drawn_ion_is_asked_for_its_charge():
    mol = molecule(generated=False)
    atoms = made("CC(=O)[O-]")
    out = edit(mol, []).take(atoms)
    assert mol.charge_unknown and out.needs_charge and mol.smiles is None
    mol.charge, mol.charge_unknown = -1, False
    assert geometry_edit.settle(mol, atoms) and mol.smiles


def test_calculations_that_are_affected_are_named():
    mol = molecule(smiles="CCC")
    spec = {"constraints": [{"type": "B", "atoms": [0, 1]}]}
    calcs = [PlannedCalc(id="a", molecule_filename="000", recipe_name="r", geom_spec=spec),
             PlannedCalc(id="b", molecule_filename="000", recipe_name="r", exported=True),
             PlannedCalc(id="c", molecule_filename="001", recipe_name="r", geom_spec=spec)]
    out = edit(mol, made("CCC"), calcs=calcs).take(made("CC"))
    assert "check the constraints of its calculation." in out.text
    assert "1 calculation was built before this and has the old geometry." in out.text
    assert out.attention


# ------------------------------------------------------------ the project file

def test_flags_are_saved_beside_the_molecules(tmp_path):
    """Version 1.7 refuses a molecule with fields it does not know, so the two
    flags must not be written into it."""
    path = str(tmp_path / "p.orcast")
    p = Project()
    p.molecules = [molecule(charge_unknown=True), Molecule(name="b", filename="001",
                                                           outdated_smiles="CCC")]
    save_project(p, path)
    with open(path) as fh:
        data = json.load(fh)
    assert data["molecule_flags"] == {"000": {"charge_unknown": True},
                                      "001": {"outdated_smiles": "CCC"}}
    assert not any("charge_unknown" in m or "outdated_smiles" in m for m in data["molecules"])
    q = load_project(path)
    assert q.molecules[0].charge_unknown and q.molecules[1].outdated_smiles == "CCC"
    p.molecules = [molecule()]
    save_project(p, path)
    with open(path) as fh:
        assert "molecule_flags" not in json.load(fh)


def test_an_unknown_charge_is_not_written_and_not_built():
    mol = molecule(charge_unknown=True)
    assert "charge" not in mol.xyz_metadata() and "multiplicity" not in mol.xyz_metadata()
    with pytest.raises(ValueError, match="charge of '000' is not set"):
        mol.require_charge()
    mol.charge_unknown = False
    assert mol.xyz_metadata()["charge"] == 0
    mol.require_charge()


def test_headless_run_refuses_an_unknown_charge(tmp_path):
    from orca_workbench.core.project_runner import ProjectRunner
    p = Project(path=str(tmp_path / "p.orcast"))
    coords.write_xyz(str(tmp_path / "XYZ_INI" / "000.xyz"), WATER)
    mol = molecule(charge_unknown=True, gen_status="ok", xyz_path="XYZ_INI/000.xyz")
    p.molecules = [mol]
    runner = ProjectRunner(p, log=lambda m: None)
    calc = PlannedCalc(id="a", molecule_filename="000", recipe_name=runner.recipes[0].name)
    with pytest.raises(ValueError, match="not set"):
        runner.build_input_text(calc, mol, runner.recipes[0])
    mol.charge, mol.charge_unknown = 1, False
    assert "* xyz 1 1" in runner.build_input_text(calc, mol, runner.recipes[0])


def test_a_molecule_derived_from_an_unknown_charge_has_none_either(tmp_path):
    from orca_workbench.core import workflow_expand
    p = Project(path=str(tmp_path / "p.orcast"))
    coords.write_xyz(str(tmp_path / "XYZ_INI" / "000.xyz"), WATER)
    p.molecules = [molecule(charge_unknown=True, gen_status="ok", xyz_path="XYZ_INI/000.xyz")]
    cache = {}
    assert workflow_expand.read_geometry(p, "000", cache)["unknown"] is True


@pytest.mark.parametrize("ext", ["mol", "sdf"])
def test_charge_is_read_from_formats_that_have_it(tmp_path, ext):
    Chem = pytest.importorskip("rdkit.Chem")
    from rdkit.Chem import AllChem
    m = Chem.AddHs(Chem.MolFromSmiles("CC(=O)[O-]"))
    AllChem.EmbedMolecule(m, randomSeed=1)
    path = str(tmp_path / ("a." + ext))
    with open(path, "w") as fh:
        fh.write(Chem.MolToMolBlock(m) + ("$$$$\n" if ext == "sdf" else ""))
    (atoms, meta), = coords.read_structures(path)
    assert len(atoms) == 7 and meta["charge"] == -1
