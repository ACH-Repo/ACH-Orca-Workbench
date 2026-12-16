"""core/rowcopy.py: rows on the clipboard."""

import pytest

from orca_workbench.core import coords, rowcopy
from orca_workbench.core.project import Molecule

XYZ = "2\n{\"name\": \"OH\"}\nO 0.0000000001 0 0\nH 0 0 0.97\n"


def test_a_molecule_survives_the_clipboard():
    mol = Molecule(name="hydroxide α", filename="007", smiles="[OH-]", charge=-1,
                   comment="from a \"paper\"\nsecond line", coords_locked=True, locked=True,
                   method="imported", gen_status="ok", generated=True, xyz_path="XYZ_INI/007.xyz")
    text = rowcopy.to_text("molecules", [rowcopy.molecule_item(mol, XYZ)])
    assert text.startswith("# Orcastrator copy: 1 molecule (")
    assert all(ord(c) < 128 for c in text)              # any clipboard can hold it
    data = rowcopy.from_text("\r\n" + text.replace("\n", "\r\n"))
    (item,) = data["items"]
    assert item["xyz"] == XYZ
    new = rowcopy.molecule_from(item, "008", {"hydroxide α"})
    assert (new.name, new.filename, new.charge, new.smiles, new.comment, new.coords_locked) == \
        ("hydroxide α (copy)", "008", -1, "[OH-]", mol.comment, True)
    assert new.gen_status == "ok" and new.generated
    assert not new.locked and new.xyz_path is None      # its own file, free to be changed


def test_unknown_charge_and_outdated_smiles_come_along():
    mol = Molecule(name="000", filename="000", charge_unknown=True, outdated_smiles="CCO",
                   gen_status="ok", generated=True)
    new = rowcopy.molecule_from(rowcopy.molecule_item(mol, XYZ), "001", {"000"})
    assert new.charge_unknown and new.outdated_smiles == "CCO" and new.name == "001"


def test_without_its_file_a_copy_is_pending():
    mol = Molecule(name="x", filename="000", smiles="CCO", gen_status="ok", generated=True,
                   coords_locked=True)
    new = rowcopy.molecule_from(rowcopy.molecule_item(mol, None), "001", set())
    assert new.gen_status == "pending" and not new.generated and not new.coords_locked


@pytest.mark.parametrize("text", ["", "CCO ethanol\nO water", XYZ, "2\n\nO 0 0 0\nH 0 0 1",
                                  '{"kind": "molecules", "items": []}'])
def test_other_text_is_not_taken_for_rows(text):
    assert rowcopy.from_text(text) is None


def test_the_marker_is_not_a_smiles_list_for_older_parsers():
    """Were it ever to reach the SMILES parser: no row of it is a molecule."""
    text = rowcopy.to_text("molecules", [])
    assert coords.parse_xyz_frames_text(text) == []


@pytest.mark.parametrize("cut", [30, 90, 200])
def test_half_a_copy_is_an_error(cut):
    text = rowcopy.to_text("molecules", [rowcopy.molecule_item(Molecule("a", "000"), XYZ)])
    with pytest.raises(ValueError):
        rowcopy.from_text(text[:cut])


def test_a_newer_format_is_refused():
    with pytest.raises(ValueError, match="newer"):
        rowcopy.from_text(rowcopy.MARK + ' x\n{"format": 99, "kind": "molecules", "items": []}')


@pytest.mark.parametrize("name,used,expected", [
    ("007", {"007", "012", "water"}, "013"), ("0012", {"0012"}, "0013"),
    ("007", {"003"}, "004"),                            # into another project
    ("water", {"water"}, "water_2"), ("water", set(), "water"),
    ("water_2", {"water", "water_2"}, "water_3"), ("a_conf0", {"a_conf0"}, "a_conf0_2"),
    ("", {"mol_2"}, "mol_3")])
def test_file_names_of_copies(name, used, expected):
    assert rowcopy.copy_filename(name, used) == expected


def test_names_of_copies():
    used = {"OPT"}
    for expected in ("OPT (copy)", "OPT (copy 2)", "OPT (copy 3)"):
        assert rowcopy.copy_name("OPT", used) == expected
        used.add(expected)
    assert rowcopy.copy_name("OPT (copy)", used) == "OPT (copy 4)"
    assert rowcopy.copy_name("FREQ", used) == "FREQ"


def test_rows_of_another_table_are_named():
    data = rowcopy.from_text(rowcopy.to_text("recipes", [{}, {}]))
    items, hint = rowcopy.split(data, "molecules")
    assert items == [] and hint == \
        "The clipboard holds 2 copied recipes. Paste them into a Recipes table."
    assert rowcopy.split(data, "recipes") == ([{}, {}], "")
    assert rowcopy.split(None, "recipes") == ([], "")
