"""Charge, multiplicity and SMILES of a geometry: where they come from, and
whether they still fit after the geometry was edited.

Two places need this. **Import:** an .xyz file has no field for the charge, so
it is read from the comment line if the file has one there (our JSON string,
or `charge: -1` in plain text), else from a SMILES that describes the same
atoms. If neither is there the charge is UNKNOWN, and the user is asked; it
used to become 0 without a word. **The round trip with a 3D editor:** the file
that comes back holds the new coordinates, and MoloM's comment line
(`SMILES: CC`, round 92). That SMILES is checked before it is used: MoloM
leaves out formal charges and fills open valences with hydrogen, so propane
with one H removed came back as `CCC` and acetate as acetic acid
(tried 2026-12-16 with MoloM caf68b7).

No Tkinter here. RDKit is optional: without it nothing is derived, and the
answer says so.
"""

import json
import re
from typing import Dict, List, Optional, Tuple

import numpy as np

from orca_workbench.core import coords as coords_mod
from orca_workbench.core import transform as transform_mod


# Elements whose bonds and charges follow from valence rules, so a SMILES read
# off coordinates means something. Metals are out: the bond orders and the
# charge distribution in a complex are a choice, not a fact of the geometry.
_VALENCE_ELEMENTS = {"H", "B", "C", "N", "O", "F", "Si", "P", "S", "Cl", "Ge",
                     "As", "Se", "Br", "I"}

_NUMBER = {s: i for i, s in enumerate(coords_mod._PERIODIC_TABLE) if i}
_NUMBER.update({"D": 1, "T": 1})


def element(label):
    # type: (str) -> str
    """'CL1' -> 'Cl': the element symbol of an atom label."""
    s = "".join(ch for ch in str(label or "") if ch.isalpha())
    return s[:1].upper() + s[1:2].lower()


def symbols_of(atoms):
    # type: (list) -> List[str]
    return [element(a[0]) for a in atoms or []]


def formula(atoms):
    # type: (list) -> str
    """Hill formula: C first, then H, then the rest alphabetically."""
    count = {}   # type: Dict[str, int]
    for s in symbols_of(atoms):
        count[s] = count.get(s, 0) + 1
    order = sorted(count)
    if "C" in count:
        order = ["C"] + (["H"] if "H" in count else []) + \
                [s for s in order if s not in ("C", "H")]
    return "".join(s + (str(count[s]) if count[s] > 1 else "") for s in order)


def electrons(atoms, charge):
    # type: (list, int) -> Optional[int]
    """Number of electrons, or None if an atom label is not an element."""
    total = 0
    for s in symbols_of(atoms):
        if s not in _NUMBER:
            return None
        total += _NUMBER[s]
    return total - int(charge)


def multiplicity_fits(atoms, charge, multiplicity):
    # type: (list, int, int) -> bool
    """An even number of electrons needs an odd multiplicity and the other way
    round; ORCA stops at once otherwise. Unknown elements: True (no objection)."""
    n = electrons(atoms, charge)
    if n is None or not atoms:
        return True
    unpaired = int(multiplicity) - 1
    return 0 <= unpaired <= n and (n - unpaired) % 2 == 0


def lowest_multiplicity(atoms, charge):
    # type: (list, int) -> int
    n = electrons(atoms, charge)
    return 1 if n is None or n % 2 == 0 else 2


# --------------------------------------------------- what a file says

# "charge: -3", "charge=-3" and "(charge -3, ...)"; not "charge 0.25".
_CHARGE_RE = re.compile(r"(?<!partial )\bcharge\s*[:=]?\s*([+-]?\d+)(?!\d|\.\d)", re.IGNORECASE)
_MULT_RE = re.compile(r"\bmult(?:iplicity)?\s*[:=]?\s*(\d+)(?!\d|\.\d)", re.IGNORECASE)
_SMILES_RE = re.compile(r"(?:^|\|)\s*SMILES:\s*(\S+)\s*(?:\||$)")


def read_comment(comment):
    # type: (str) -> dict
    """What the comment line of an .xyz says, as a dict: our JSON string as it
    is, or `charge`, `multiplicity` and `smiles` found in plain text. A number
    that plain text gives twice with different values is left out."""
    text = (comment or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    out = {}
    for key, pattern in (("charge", _CHARGE_RE), ("multiplicity", _MULT_RE)):
        values = {int(v) for v in pattern.findall(text)}
        if len(values) == 1:
            out[key] = values.pop()
    m = _SMILES_RE.search(text)
    if m:
        out["smiles"] = m.group(1)
    return out


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def charge_and_multiplicity(atoms, info):
    # type: (list, Optional[dict]) -> Tuple[Optional[int], int, Optional[str]]
    """(charge, multiplicity, source) of a structure read from a file.

    source is "file" (the file states the charge), "smiles" (read from a
    SMILES that describes exactly these atoms), or None: unknown. The charge
    is None then, and nobody may treat that as 0."""
    info = info or {}
    charge, mult = _as_int(info.get("charge")), _as_int(info.get("multiplicity"))
    source = "file" if charge is not None else None
    smiles = str(info.get("smiles") or "").strip()
    if charge is None and smiles and smiles_describes(smiles, atoms):
        charge, from_smiles = coords_mod.smiles_charge_and_mult(smiles)
        if charge is not None:
            source = "smiles"
            mult = mult or from_smiles
    if mult is None or mult < 1:
        mult = lowest_multiplicity(atoms, charge or 0)
    return charge, mult, source


# --------------------------------------------------- SMILES against geometry

def _rdkit_mol(smiles):
    try:
        from rdkit import Chem
    except ImportError:
        return None
    coords_mod._ensure_loggers_silenced()
    try:
        mol = Chem.MolFromSmiles(smiles or "")
        return Chem.AddHs(mol) if mol is not None else None
    except Exception:
        return None


def smiles_describes(smiles, atoms):
    # type: (str, list) -> bool
    """True if `smiles`, with its hydrogens, has exactly the elements of
    `atoms`. False when RDKit is missing or cannot read it."""
    mol = _rdkit_mol(smiles)
    if mol is None:
        return False
    return sorted(a.GetSymbol() for a in mol.GetAtoms()) == \
        sorted("H" if s in ("D", "T") else s for s in symbols_of(atoms))


def _bond_sets(atoms):
    """(bonds that are certain, bonds that are possible) by distance."""
    if len(atoms) < 2:
        return set(), set()
    xyz = np.array([(a[1], a[2], a[3]) for a in atoms], dtype=float)
    radii = np.array([transform_mod.COVALENT_RADII.get(s, transform_mod._DEFAULT_RADIUS)
                      for s in symbols_of(atoms)])
    dist = np.sqrt(((xyz[:, None, :] - xyz[None, :, :]) ** 2).sum(axis=2))
    limit = radii[:, None] + radii[None, :]

    def pairs(scale):
        i, j = np.nonzero(np.triu(dist <= scale * limit, k=1))
        return set(zip(i.tolist(), j.tolist()))
    return pairs(1.15), pairs(1.35)


def _graph_signature(atoms):
    """Order-independent signature of the bond graph (element labels refined
    by their neighbours until stable)."""
    syms = symbols_of(atoms)
    sure, _maybe = _bond_sets(atoms)
    neighbours = [[] for _ in syms]
    for i, j in sure:
        neighbours[i].append(j)
        neighbours[j].append(i)
    labels = list(syms)
    for _ in range(min(len(syms), 40)):
        new = [labels[i] + "(" + ",".join(sorted(labels[j] for j in neighbours[i])) + ")"
               for i in range(len(syms))]
        # Short names instead of nested strings that grow with every round.
        names = {v: str(k) for k, v in enumerate(sorted(set(new)))}
        new = [names[v] for v in new]
        if len(set(new)) == len(set(labels)):
            labels = new
            break
        labels = new
    return sorted(zip(labels, syms)), len(sure)


def same_structure(old, new):
    # type: (list, list) -> bool
    """Do both geometries have the same atoms with the same bonds? Moving atoms
    is not a change; a bond near the limit length does not count as broken."""
    a, b = symbols_of(old), symbols_of(new)
    if sorted(a) != sorted(b):
        return False
    if a == b:
        sure_a, maybe_a = _bond_sets(old)
        sure_b, maybe_b = _bond_sets(new)
        if sure_a <= maybe_b and sure_b <= maybe_a:
            return True
    return _graph_signature(old) == _graph_signature(new)


def same_atom_numbers(old, new):
    # type: (list, list) -> bool
    """True if atom i is still the same atom i, so constraints that name atoms
    by number keep their meaning."""
    if symbols_of(old) != symbols_of(new):
        return False
    sure_a, maybe_a = _bond_sets(old)
    sure_b, maybe_b = _bond_sets(new)
    return sure_a <= maybe_b and sure_b <= maybe_a


def _loose_carbon_charge(mol):
    """A carbon with a formal charge that no neighbour balances ([CH3+] next to
    [CH3-]): RDKit's way of closing open valences, not chemistry."""
    for a in mol.GetAtoms():
        q = a.GetFormalCharge()
        if a.GetSymbol() == "C" and q and not any(
                n.GetFormalCharge() * q < 0 for n in a.GetNeighbors()):
            return True
    return False


def derive_smiles(atoms, charge, multiplicity):
    # type: (list, int, int) -> Tuple[Optional[str], str]
    """(SMILES, "") read off the coordinates, or (None, reason).

    Only where the answer is safe: main-group elements, a Lewis structure that
    uses every atom, has exactly this charge, and as many unpaired electrons
    as the multiplicity says."""
    try:
        from rdkit import Chem
        from rdkit.Chem import rdDetermineBonds
    except ImportError:
        return None, "RDKit (with rdDetermineBonds) is not installed here"
    coords_mod._ensure_loggers_silenced()
    if not atoms:
        return None, "there are no atoms"
    other = sorted({s for s in symbols_of(atoms)} - _VALENCE_ELEMENTS)
    if other:
        return None, "it contains {}, and bonds to {} cannot be read off the coordinates".format(
            ", ".join(other), "it" if len(other) == 1 else "them")
    if not multiplicity_fits(atoms, charge, multiplicity):
        return None, "charge {} and multiplicity {} do not fit its {} electrons".format(
            charge, multiplicity, electrons(atoms, charge))
    block = coords_mod._xyz_block([(element(a[0]), a[1], a[2], a[3]) for a in atoms]) + "\n"
    open_valences = False
    # First closed shells with formal charges, then radicals.
    for charged in (True, False):
        for vdw in (False, True):
            mol = Chem.MolFromXYZBlock(block)
            if mol is None:
                return None, "RDKit cannot read the coordinates"
            kw = {"charge": int(charge), "allowChargedFragments": charged, "useVdw": vdw}
            try:
                try:
                    rdDetermineBonds.DetermineBonds(mol, maxIterations=5000, **kw)
                except TypeError:            # (Boost's ArgumentError) an older RDKit
                    rdDetermineBonds.DetermineBonds(mol, **kw)
            except Exception:
                continue
            radicals = sum(a.GetNumRadicalElectrons() for a in mol.GetAtoms())
            balanced = sum(abs(a.GetFormalCharge()) for a in mol.GetAtoms()) <= abs(charge)
            if not balanced and _loose_carbon_charge(mol):
                open_valences = True
                continue
            # A closed-shell Lewis structure is also what a triplet O2 has.
            if radicals and radicals != multiplicity - 1:
                open_valences = True
                continue
            try:
                smiles = Chem.MolToSmiles(Chem.RemoveHs(mol))
            except Exception:
                continue
            q, _m = coords_mod.smiles_charge_and_mult(smiles)
            if q == charge and smiles_describes(smiles, atoms):
                return smiles, ""
    if open_valences:
        return None, "some atoms have open valences (is a hydrogen missing?)"
    return None, "no Lewis structure fits these distances with charge {}".format(charge)


def _canonical(smiles, stereo=True):
    from rdkit import Chem
    mol = Chem.MolFromSmiles(smiles or "")
    return Chem.MolToSmiles(mol, isomericSmiles=stereo) if mol is not None else None


def _stereo_still_fits(old, derived):
    """Does the old SMILES agree with the derived one, where it says anything
    about stereochemistry? (An unmarked centre in the old one is no conflict.)"""
    from rdkit import Chem
    a, b = Chem.MolFromSmiles(old), Chem.MolFromSmiles(derived)
    if a is None or b is None:
        return True
    if _canonical(old, False) != _canonical(derived, False):
        return True          # another way to draw the same bonds: not a stereo question
    return b.HasSubstructMatch(a, useChirality=True)


class Review(object):
    """What an edited geometry means for the recorded species."""

    def __init__(self, smiles=None, outdated=None, reason="", structure_changed=True,
                 numbers_changed=True, fits=True):
        self.smiles = smiles                          # the valid SMILES, or None
        self.outdated = outdated                      # the old one, if it no longer holds
        self.reason = reason                          # why there is no valid one
        self.structure_changed = structure_changed    # other atoms or other bonds
        self.numbers_changed = numbers_changed        # atom i is not atom i any more
        self.fits = fits                              # charge and multiplicity are possible


def review_edit(old_smiles, old_atoms, new_atoms, charge, multiplicity, offered=None):
    # type: (Optional[str], Optional[list], list, int, int, Optional[str]) -> Review
    """Compare a geometry that came back from an editor with the one that went
    out. `offered` is a SMILES the editor wrote into the file."""
    old_smiles = (old_smiles or "").strip() or None
    had_atoms = bool(old_atoms)
    changed = not (had_atoms and same_structure(old_atoms, new_atoms))
    numbers = not (had_atoms and same_atom_numbers(old_atoms, new_atoms))
    fits = multiplicity_fits(new_atoms, charge, multiplicity)

    if not changed and old_smiles:
        if "@" in old_smiles or "/" in old_smiles or "\\" in old_smiles:
            derived, _why = derive_smiles(new_atoms, charge, multiplicity)
            if derived and not _stereo_still_fits(old_smiles, derived):
                return Review(derived, None, "", True, numbers, fits)
        return Review(old_smiles, None, "", False, numbers, fits)

    derived, why = derive_smiles(new_atoms, charge, multiplicity)
    best = derived
    offered = (offered or "").strip()
    if offered and fits and smiles_describes(offered, new_atoms):
        q, m = coords_mod.smiles_charge_and_mult(offered)
        if q == charge and (m == multiplicity or m == 1):
            # The editor's bonds were drawn, ours are read off distances. Keep
            # ours when both say the same, because it also has the stereo marks.
            if not derived or _canonical(offered, False) != _canonical(derived, False):
                best = offered
    if best:
        return Review(best, None, "", changed, numbers, fits)
    # The edit may have made the geometry what the SMILES says all along: the
    # real metal put back after the coordinates were made with a stand-in.
    if changed and fits and had_atoms and smiles_describes(old_smiles, new_atoms) \
            and not smiles_describes(old_smiles, old_atoms):
        return Review(old_smiles, None, "", True, numbers, fits)
    return Review(None, old_smiles if changed else None, why, changed, numbers, fits)
