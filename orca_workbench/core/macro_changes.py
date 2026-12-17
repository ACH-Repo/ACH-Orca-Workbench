"""What a macro would change: the project before it and the copy after it, compared.

Made for looking at first and for applying afterwards. Only what a macro may change is
taken over (the lists below), whatever the code in the macro did to its copy.
"""

import os
import re

from orca_workbench.core import geomspec
from orca_workbench.core import workflow
from orca_workbench.core.undo import put_state, read_bytes, state_of

_MOLECULE = ("charge", "multiplicity", "comment", "charge_unknown", "smiles", "outdated_smiles")
_CALC = ("recipe_name", "category", "geom_spec", "extra_keywords", "orbital_source", "gate",
         "exported")
_FILE = re.compile(r"^XYZ_INI/[A-Za-z0-9_.-]+\.xyz$")


class NotAllowed(Exception):
    """The copy differs in something that a macro cannot change."""


def _count(n, what):
    return "{} {}{}".format(n, what, "" if n == 1 else "s")


def _plain(value):
    return "%g" % value if isinstance(value, float) else value


class Changes(object):
    """`files`: {path in the project folder: content} of the new molecules."""

    def __init__(self, before, after, files, recipe_type=None):
        self.files = dict(files)
        self._after = after
        self._type = recipe_type or (lambda name: None)
        self.new_molecules, self._molecules = self._compare(
            before.molecules, after.molecules, "filename", _MOLECULE)
        self.new_calcs, self._calcs = self._compare(
            before.planned_calcs, after.planned_calcs, "id", _CALC)
        # An input that was built with the old charge is no change of the calculation.
        self._again = [c for c, f in self._calcs if set(f) == {"exported"}]
        mine = {m.xyz_path for m in self.new_molecules}
        for path in self.files:
            if not _FILE.match(path) or path not in mine:
                raise NotAllowed("a file {}".format(path))

    @staticmethod
    def _compare(old, new, key, allowed):
        names = [getattr(r, key) for r in old]
        if [getattr(r, key) for r in new[:len(old)]] != names:
            raise NotAllowed("the order or the names of what was there")
        changed = []
        for a, b in zip(old, new):
            a, b = state_of(a), state_of(b)
            fields = {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}
            if not set(fields) <= set(allowed) or fields.get("exported", (0, 0))[1]:
                raise NotAllowed("the {} of {}".format(
                    ", ".join(sorted(set(fields) - set(allowed)) or ["state"]), a[key]))
            if fields:
                changed.append((b[key], fields))
        added = new[len(old):]
        if len(set(names) | {getattr(r, key) for r in added}) != len(new) or any(
                getattr(r, "job_id", None) or getattr(r, "exported", None) or
                getattr(r, "rundir", None) for r in added):
            raise NotAllowed("new rows that are not new")
        return added, changed

    @property
    def empty(self):
        return not (self.new_molecules or self.new_calcs or self._molecules or self._calcs)

    def headline(self):
        """"6 molecules and 12 calculations added, nothing existing changed"."""
        if self.empty:
            return "Nothing would change"
        calcs = len(self._calcs) - len(self._again)

        def what(molecules, calculations):
            parts = [_count(n, name) for n, name in ((molecules, "molecule"),
                                                     (calculations, "calculation")) if n]
            return " and ".join(parts)
        added = what(len(self.new_molecules), len(self.new_calcs))
        changed = what(len(self._molecules), calcs)
        text = "{}, {}".format("{} added".format(added) if added else "Nothing added",
                               "{} changed".format(changed) if changed else
                               "nothing existing changed")
        if self._again:
            text += ", {} to be built again".format(_count(len(self._again), "calculation"))
        return text

    def rows(self):
        """[(what, molecule, details), ...], one for each molecule and calculation."""
        out = []
        for m in self.new_molecules:
            data = self.files.get(m.xyz_path)
            atoms = data.split(None, 1)[0].decode() if data else None
            out.append(("new molecule", m.filename, ", ".join(
                (["charge not known"] if m.charge_unknown else
                 ["charge {}".format(m.charge), "multiplicity {}".format(m.multiplicity)]) +
                ([_count(int(atoms), "atom")] if atoms else []))))
        for c in self.new_calcs:
            text = ["{}, category {}".format(c.recipe_name, c.category)]
            if c.parent_id:
                text.append("starts from {}{}".format(
                    self._short(c.parent_id), " with its orbitals" if c.orbital_source else ""))
            for field in ("geom_spec", "extra_keywords", "gate"):
                if getattr(c, field):
                    text.append(self._show(field, getattr(c, field)))
            out.append(("new " + (self._type(c.recipe_name) or "calculation"),
                        c.molecule_filename, "; ".join(text)))
        names = {"recipe_name": "recipe", "extra_keywords": "keywords",
                 "geom_spec": "constraints", "orbital_source": "orbitals", "gate": "condition"}
        for name, fields in self._molecules:
            out.append(("changed molecule", name, "; ".join(
                "{}: {} -> {}".format(
                    k, "not known" if k == "charge" and fields.get("charge_unknown", (0,))[0]
                    else v[0] or (0 if k == "charge" else "none"), v[1] if v[1] != "" else "none")
                for k, v in sorted(fields.items()) if k in ("charge", "multiplicity", "comment"))
                or "charge: {}".format(self._after.molecule_by_filename(name).charge)))
        for cid, fields in self._calcs:
            c = self._after.calc_by_id(cid)
            text = "; ".join("{}: {} -> {}".format(
                names.get(k, k), self._show(k, v[0]), self._show(k, v[1]))
                for k, v in sorted(fields.items()) if k != "exported")
            out.append(("changed calculation" if text else "build again", c.molecule_filename,
                        "{} ({}): {}".format(c.recipe_name, c.category, text or
                                             "its input was built with the old charge")))
        return out

    def _short(self, calc_id):
        c = self._after.calc_by_id(calc_id)
        return "?" if c is None else "its {}".format(self._type(c.recipe_name) or c.recipe_name)

    def _show(self, field, value):
        if not value:
            return "none"
        if field == "geom_spec":
            return ", ".join(
                ["{} {}{}".format(c["type"], " ".join(str(a) for a in c["atoms"]),
                                  " = {}".format(_plain(c["value"]))
                                  if c.get("value") not in (None, "") else " held")
                 for c in value.get("constraints") or []] +
                ["scan " + geomspec.scan_line(s) for s in geomspec.scans_of(value)])
        if field == "gate":
            return "only if {}: {}".format(
                self._short(value["source"]), workflow.PREDICATES[value["predicate"]])
        return "those of its parent" if field == "orbital_source" else str(value)

    # ------------------------------------------------------------------ applying

    def write_files(self, root, history=None):
        """The structures of the new molecules, recorded in the open step of `history`.
        If one cannot be written, none is there afterwards, and the OSError goes on."""
        done = []
        try:
            for rel, data in self.files.items():
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                done.append((path, read_bytes(path)))
                with open(path, "wb") as f:
                    f.write(data)
        except OSError:
            for path, old in reversed(done):
                try:
                    if old is None:
                        os.remove(path)
                    else:
                        with open(path, "wb") as f:
                            f.write(old)
                except OSError:
                    pass
            raise
        if history is not None:
            for (path, old), data in zip(done, self.files.values()):
                history.file(path, before=old, gone=True)
                history.wrote(path, data)

    def put_into(self, project):
        """Make the changes in `project`, which must be as it was when the macro ran.
        Returns (molecules whose charge, multiplicity or comment changed)."""
        touched = []
        for name, fields in self._molecules:
            mol = project.molecule_by_filename(name)
            put_state(mol, dict(state_of(mol), **{k: v[1] for k, v in fields.items()}))
            touched.append(mol)
        for cid, fields in self._calcs:
            calc = project.calc_by_id(cid)
            put_state(calc, dict(state_of(calc), **{k: v[1] for k, v in fields.items()}))
        project.molecules.extend(self.new_molecules)
        project.planned_calcs.extend(self.new_calcs)
        return touched
