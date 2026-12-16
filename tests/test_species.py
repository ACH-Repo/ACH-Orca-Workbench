"""Charge, multiplicity and SMILES of a geometry (core/species.py)."""

import pytest

from orca_workbench.core import coords, species

pytest.importorskip("rdkit")


def made(smiles):
    return coords.smiles_to_xyz(smiles, prefer_rdkit_only=True)[0]


# ------------------------------------------------------------ what a file says

@pytest.mark.parametrize("comment, expected", [
    ('{"name": "x", "charge": -3}', {"name": "x", "charge": -3}),
    ("charge: -1 | multiplicity: 2", {"charge": -1, "multiplicity": 2}),
    ("charge=+2, mult = 3", {"charge": 2, "multiplicity": 3}),
    ("imported from a.xyz | SMILES: CC", {"smiles": "CC"}),
    ("energy -74.96 charge 1.5e", {}),
    ("br_A start = xTB point 13 (charge -3, outer ligands bare; angle 135.0)", {"charge": -3}),
    ("(charge 0, three protonated)", {"charge": 0}),
    ("the charge is 1.", {}),
    ("total charge 1.", {"charge": 1}),
    ("scan from charge -1 to charge 0", {}),
    ("recharge 5, discharged 3", {}),
    ("partial charge: 0.25", {}),
    ("{broken json", {}),
    ("[1, 2]", {}),
    ("", {}),
])
def test_read_comment(comment, expected):
    assert species.read_comment(comment) == expected


def test_charge_from_the_file_comes_first():
    atoms = made("CC(=O)[O-]")
    assert species.charge_and_multiplicity(atoms, {"charge": -1}) == (-1, 1, "file")
    # Even where a SMILES says something else.
    assert species.charge_and_multiplicity(
        atoms, {"charge": -1, "smiles": "CC"})[0] == -1
    assert species.charge_and_multiplicity(atoms, {"charge": "-1"})[0] == -1


def test_charge_from_a_smiles_of_the_same_atoms():
    atoms = made("CC(=O)[O-]")
    assert species.charge_and_multiplicity(
        atoms, {"smiles": "CC(=O)[O-]"}) == (-1, 1, "smiles")


def test_no_charge_is_not_zero():
    atoms = made("CC(=O)[O-]")
    charge, mult, source = species.charge_and_multiplicity(atoms, None)
    assert charge is None and source is None
    assert mult == 2            # what its electrons would need without a charge
    # A SMILES of other atoms (MoloM adds the missing H) does not count.
    assert species.charge_and_multiplicity(atoms, {"smiles": "CC(=O)O"})[0] is None


def test_electrons_and_multiplicity():
    water = made("O")
    assert species.electrons(water, 0) == 10
    assert species.electrons(water, 1) == 9
    assert species.electrons([("Xx", 0, 0, 0)], 0) is None
    assert species.multiplicity_fits(water, 0, 1)
    assert species.multiplicity_fits(water, 0, 3)
    assert not species.multiplicity_fits(water, 0, 2)
    assert species.multiplicity_fits(water, 1, 2)
    assert not species.multiplicity_fits(water, 0, 13)      # more than it has
    assert species.lowest_multiplicity(water, 1) == 2


def test_formula():
    assert species.formula(made("CCO")) == "C2H6O"
    assert species.formula([("ZN1", 0, 0, 0), ("O", 0, 0, 2)]) == "OZn"


# ------------------------------------------------------------ SMILES from atoms

@pytest.mark.parametrize("smiles", ["CC", "CC(=O)[O-]", "C[NH3+]", "c1ccccc1", "O=[N+]([O-])C",
                                    "C[C@H](O)C(=O)O", "N#N", "O"])
def test_smiles_is_read_off_the_geometry(smiles):
    q, m = coords.smiles_charge_and_mult(smiles)
    found, why = species.derive_smiles(made(smiles), q, m)
    assert found and not why
    assert species._canonical(found) == species._canonical(smiles)


def test_no_smiles_where_it_would_be_a_guess():
    propane = made("CCC")
    smiles, why = species.derive_smiles(propane[:-1], 0, 1)
    assert smiles is None and "25 electrons" in why
    smiles, why = species.derive_smiles(propane[:1] + propane[3:], 0, 1)      # a C is gone
    assert smiles is None and why
    smiles, why = species.derive_smiles([("Zn", 0, 0, 0), ("O", 0, 0, 2.0)], 0, 1)
    assert smiles is None and "Zn" in why
    assert species.derive_smiles([], 0, 1)[0] is None


def test_a_large_broken_molecule_does_not_take_long():
    import time
    atoms = made("CC(C)CC(NC(=O)C(CO)NC(=O)C(Cc1ccccc1)NC(=O)C(C)N)C(=O)NC(CCCCN)C(=O)O")
    start = time.time()
    species.derive_smiles(atoms[:-1], 0, 2)
    assert time.time() - start < 8          # it was 16 s with an open limit


# ------------------------------------------------------------ before and after

def test_moving_atoms_keeps_the_smiles():
    atoms = made("CCC")
    moved = [(a, x + 0.03 * (i % 2), y, z + 5) for i, (a, x, y, z) in enumerate(atoms)]
    r = species.review_edit("CCC", atoms, moved, 0, 1)
    assert r.smiles == "CCC" and not r.structure_changed and not r.numbers_changed


def test_other_atoms_give_a_new_smiles():
    r = species.review_edit("CCC", made("CCC"), made("CC"), 0, 1)
    assert r.smiles == "CC" and r.structure_changed and r.numbers_changed


def test_the_editors_smiles_is_checked():
    """MoloM fills up missing hydrogen, so its SMILES of propane minus H is
    still CCC; and it leaves charges out."""
    propane = made("CCC")
    r = species.review_edit("CCC", propane, propane[:-1], 0, 1, offered="CCC")
    assert r.smiles is None and r.outdated == "CCC" and not r.fits
    acid = made("CC(=O)O")
    r = species.review_edit("CC(=O)O", acid, made("CC(=O)[O-]"), -1, 1, offered="CC(=O)O")
    assert species._canonical(r.smiles) == species._canonical("CC(=O)[O-]")


def test_the_real_metal_put_back_makes_the_smiles_fit():
    zn, mg = "[OH2][Zn+2][OH2]", "[OH2][Mg+2][OH2]"
    shape = [(0, 0, 0), (0, 0, 2.0), (0, .8, 2.5), (0, -.8, 2.5),
             (0, 0, -2.0), (.8, 0, -2.5), (-.8, 0, -2.5)]
    def with_metal(m):
        return [(s,) + p for s, p in zip([m, "O", "H", "H", "O", "H", "H"], shape)]
    r = species.review_edit(zn, with_metal("Mg"), with_metal("Zn"), 2, 1)
    assert r.smiles == zn and r.outdated is None
    # ... but removing a ligand does not.
    r = species.review_edit(zn, with_metal("Zn"), with_metal("Zn")[:4], 2, 1)
    assert r.smiles is None and r.outdated == zn and "Zn" in r.reason
    assert mg


def test_swapped_atoms_change_the_numbers_only():
    atoms = made("CCO")
    swapped = [atoms[1], atoms[0]] + atoms[2:]
    r = species.review_edit("CCO", atoms, swapped, 0, 1)
    assert r.smiles == "CCO" and not r.structure_changed and r.numbers_changed


def test_mirrored_molecule_gets_the_other_configuration():
    atoms = made("C[C@H](O)C(=O)O")
    mirrored = [(a, -x, y, z) for a, x, y, z in atoms]
    r = species.review_edit("C[C@H](O)C(=O)O", atoms, mirrored, 0, 1)
    assert species._canonical(r.smiles) == species._canonical("C[C@@H](O)C(=O)O")
