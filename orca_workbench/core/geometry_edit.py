"""Taking over a geometry that was edited (or drawn) in a 3D editor.

The editor hands back coordinates. What the app has on record beside them is
the SMILES, the charge and the multiplicity, and all three can be wrong
afterwards: an atom was removed, a proton moved. `GeometryEdit.take` updates
the molecule and says in plain sentences what changed and what needs a look.

Each save is compared with the geometry that went OUT, not with the save
before it, so undoing a change in the editor and saving again brings the old
SMILES back, also for a metal complex, where no SMILES can be read off the
coordinates.

MoloM (caf68b7, checked 2026-12-16) has fields for charge and multiplicity but
does not write them into the .xyz, so they come from the record. If it starts
to, as JSON or as `charge: -1 | multiplicity: 2`, they are used from here.

UI-free: no window, no launching; `ui/geometry_trip.py` does that.
"""

from typing import List, Optional

from orca_workbench.core import species


class Outcome(object):
    """What one save in the editor did. `text` is shown to the user."""

    def __init__(self, text, attention=False, needs_charge=False, changed=True, review=None):
        self.text = text
        self.attention = attention          # something is wrong or unclear
        self.needs_charge = needs_charge    # charge or multiplicity must be set
        self.changed = changed              # the molecule or its geometry changed
        self.review = review


def _same_coordinates(a, b, tolerance=2e-4):
    if len(a) != len(b):
        return False
    return all(species.element(p[0]) == species.element(q[0])
               and all(abs(p[i] - q[i]) <= tolerance for i in (1, 2, 3))
               for p, q in zip(a, b))


def _atoms(n):
    return "1 atom" if n == 1 else "{} atoms".format(n)


def settle(mol, atoms):
    # type: (object, list) -> bool
    """Charge or multiplicity was set by the user: try again to read a SMILES
    off a geometry that has none since it was edited or drawn. Returns whether
    there is one now."""
    if mol.smiles or not atoms or mol.method not in ("edited", "drawn"):
        return False
    smiles, _why = species.derive_smiles(atoms, mol.charge, mol.multiplicity)
    if not smiles:
        return False
    mol.smiles, mol.outdated_smiles = smiles, None
    return True


def describe_charge(mol, atoms):
    # type: (object, list) -> str
    """Why charge and multiplicity cannot both be right, as a sentence."""
    n = species.electrons(atoms, mol.charge)
    return "Charge {} and multiplicity {} do not fit its {} electrons.".format(
        mol.charge, mol.multiplicity, n)


class GeometryEdit(object):
    def __init__(self, mol, atoms, comment="", calcs=None, editor="the editor"):
        # type: (object, list, str, Optional[List[object]], str) -> None
        self.mol = mol
        self.editor = editor
        self.calcs = calcs if calcs is not None else []
        self.drawn = not atoms                     # nothing went out: drawn from scratch
        self.start_atoms = list(atoms or [])
        self.start_smiles = mol.smiles
        self.start_outdated = mol.outdated_smiles
        self.file_said = species.read_comment(comment)
        self._last_atoms = self.start_atoms
        self._last_smiles = mol.smiles

    def went_back(self, atoms):
        # type: (list) -> None
        """The last save was undone in the app: `atoms` is the geometry now, and
        the next save is compared with it."""
        self._last_atoms, self._last_smiles = list(atoms), self.mol.smiles

    def take(self, atoms, comment=""):
        # type: (list, str) -> Outcome
        mol = self.mol
        if not atoms:
            return self._emptied()
        if _same_coordinates(self._last_atoms, atoms):
            return Outcome("Saved in {}, nothing changed.".format(self.editor), changed=False)
        if mol.smiles != self._last_smiles:
            # Typed in by hand since: that one belongs to the geometry of then.
            self.start_smiles, self.start_outdated = mol.smiles, mol.outdated_smiles
            self.start_atoms = self._last_atoms
        said = species.read_comment(comment)
        self._take_charge(said)
        review = species.review_edit(self.start_smiles, self.start_atoms, atoms,
                                     mol.charge, mol.multiplicity, said.get("smiles"))
        review = self._charge_of_a_drawing(atoms, said, review)
        before, smiles_before = len(self._last_atoms), mol.smiles or mol.outdated_smiles
        if review.smiles:
            mol.smiles, mol.outdated_smiles = review.smiles, None
        elif review.structure_changed:
            mol.smiles, mol.outdated_smiles = None, smiles_before or self.start_smiles
        else:
            mol.smiles, mol.outdated_smiles = self.start_smiles, self.start_outdated
        self._mark(atoms)
        self._last_atoms, self._last_smiles = list(atoms), mol.smiles
        return self._report(atoms, before, smiles_before, review)

    def _emptied(self):
        mol = self.mol
        if self.drawn or not mol.generated:
            return Outcome("The file saved in {} has no atoms.".format(self.editor),
                           attention=True, changed=False)
        mol.generated, mol.gen_status, mol.gen_error = False, "pending", None
        self._last_atoms = []
        return Outcome("The file saved in {} has no atoms, so it has no geometry now. Save it "
                       "again with atoms, or generate it from the SMILES.".format(self.editor),
                       attention=True)

    # ------------------------------------------------------------ charge

    def _take_charge(self, said):
        """Charge and multiplicity from the file, if the editor wrote other
        ones than it was given."""
        mol = self.mol
        for key, name in (("charge", "charge"), ("multiplicity", "multiplicity")):
            new = species._as_int(said.get(key))
            if new is None or new == species._as_int(self.file_said.get(key)):
                continue
            if key == "multiplicity" and new < 1:
                continue
            setattr(mol, name, new)
            if key == "charge":
                mol.charge_unknown = False

    def _charge_of_a_drawing(self, atoms, said, review):
        """Nobody has given a drawn molecule a charge yet: the 0 in its record is
        only the start value. It stands if it makes a complete structure."""
        mol = self.mol
        if not (self.drawn and mol.charge == 0 and "charge" not in said):
            return review
        if review.smiles and review.fits:
            mol.charge_unknown = False
        else:
            mol.charge_unknown = True
        return review

    # ------------------------------------------------------------ the record

    def _mark(self, atoms):
        mol = self.mol
        mol.generated, mol.gen_status, mol.gen_error = True, "ok", None
        mol.method = "drawn" if self.drawn else "edited"
        # An edited geometry is the original now: generating from the SMILES
        # must not overwrite it.
        mol.coords_locked = True
        note = "drawn in {}".format(self.editor) if self.drawn \
            else "geometry hand-edited in the 3D editor"
        if note not in (mol.comment or ""):
            mol.comment = "{}; {}".format(mol.comment, note) if mol.comment else note

    def _report(self, atoms, before, smiles_before, review):
        mol = self.mol
        parts = []
        attention = False
        if self.drawn and not before:
            parts.append("{} drawn in {}.".format(_atoms(len(atoms)), self.editor))
        elif len(atoms) != before:
            parts.append("New geometry from {}: {} (before: {}).".format(
                self.editor, _atoms(len(atoms)), before))
        else:
            parts.append("New geometry from {}: {}.".format(self.editor, _atoms(len(atoms))))
        needs_charge = mol.charge_unknown or not review.fits
        # A wrong charge is its own sentence below, not also the reason here.
        why = "" if needs_charge else review.reason
        if mol.smiles and mol.smiles != smiles_before:
            parts.append("New SMILES: {}.".format(mol.smiles))
        elif mol.smiles:
            parts.append("The SMILES still fits.")
        elif mol.outdated_smiles:
            attention = True
            parts.append("The old SMILES {} no longer fits and is marked as outdated.".format(
                mol.outdated_smiles))
            if why:
                parts.append("No new one could be read off the geometry: {}.".format(why))
        elif why and review.structure_changed:
            parts.append("No SMILES could be read off the geometry: {}.".format(why))
        if mol.charge_unknown:
            # With charge 0 it is no complete molecule: an ion, or not finished.
            parts.append("With charge 0 it is not a complete molecule: set its charge, or add "
                         "what is missing in {}.".format(self.editor))
        elif not review.fits:
            parts.append(describe_charge(mol, atoms))
        else:
            parts.append("Charge {}, multiplicity {}.".format(mol.charge, mol.multiplicity))
        parts.extend(self._about_calcs(review))
        return Outcome(" ".join(parts), attention or needs_charge or
                       self._constraints_at_risk(review) > 0, needs_charge, True, review)

    def _constraints_at_risk(self, review):
        if self.drawn or not review.numbers_changed:
            return 0
        return sum(1 for c in self._mine() if c.geom_spec and not c.exported)

    def _mine(self):
        return [c for c in self.calcs if c.molecule_filename == self.mol.filename]

    def _about_calcs(self, review):
        out = []
        n = self._constraints_at_risk(review)
        if n:
            out.append("The atom numbers changed: check the constraints of {}.".format(
                "its calculation" if n == 1 else "its {} calculations".format(n)))
        built = sum(1 for c in self._mine() if c.exported)
        if built:
            out.append("{} built before this and {} the old geometry.".format(
                "1 calculation was" if built == 1 else "{} calculations were".format(built),
                "has" if built == 1 else "have"))
        return out
