"""The commands of a macro: the object `project` and what it gives out.

A macro is a Python file that adds molecules and calculations to a project, or changes
planned ones. It works on a copy of the project (core/macro_run.py runs it in a process
of its own), and core/macro_changes.py shows and applies the difference. So there is
nothing here that submits, builds, cancels or deletes.

The rules are those of the windows, and come from the same code: what exists already is
not added twice (batch_add), finished and running calculations are not changed, locked
molecules stay as they are, and an unknown charge stays unknown.

Users read this file's error messages more often than its code: each says in a sentence
what is wrong and what to do. The commands are described in data/ai_guide.md; a test
compares the two.
"""

import contextlib
import difflib
import io
import operator
import os
import traceback

from orca_workbench.core import batch_add
from orca_workbench.core import calc_fields
from orca_workbench.core import coords as coords_mod
from orca_workbench.core import geometry_edit
from orca_workbench.core import geomspec
from orca_workbench.core import parent_geometry
from orca_workbench.core import run_folders
from orca_workbench.core import species
from orca_workbench.core import structures
from orca_workbench.core import workflow

# What `calculation.state` can be.
STATES = ("planned", "built", "running", "finished", "failed", "stopped")
# The states in which a calculation is not changed, and how to say so.
FIXED = {"finished": "finished", "running": "queued or running"}


class MacroError(Exception):
    """What the macro asks for is not possible. The text says what to do about it."""


class _Unchanged(object):
    def __repr__(self):
        return "unchanged"


_UNCHANGED = _Unchanged()


# ---------------------------------------------------------------------- helpers

def _unknown(what, name, names):
    """There is no such thing. The closest names help with a typing error, and a short list
    is named as a whole."""
    close = difflib.get_close_matches(str(name), names, n=3, cutoff=0.7)

    def quoted(some):
        return ['"{}"'.format(n) for n in some]
    if close:
        more = " Did you mean {}?".format(" or ".join(quoted(close)))
    elif not names:
        more = " The project has none."
    else:
        more = " There are {}: {}{}.".format(
            len(names), ", ".join(quoted(names[:8])), ", ..." if len(names) > 8 else "")
    return MacroError('There is no {} "{}".{}'.format(what, name, more))


def _whole(value, what):
    """A whole number; True and 1.5 are none."""
    try:
        if isinstance(value, bool):
            raise TypeError
        return operator.index(value)
    except TypeError:
        raise MacroError("{} must be a whole number, not {!r}.".format(what, value))


def _words(text, what):
    if not isinstance(text, str):
        raise MacroError("{} must be a text in quotation marks, not {!r}.".format(what, text))
    return text.strip()


def _value(v, where):
    """A number, or a formula such as "current + 0.5"."""
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return v.strip()
    try:
        if isinstance(v, bool):
            raise TypeError
        return float(v)
    except (TypeError, ValueError):
        raise MacroError("{}: {!r} is no number.".format(where, v))


_FORMS = {
    "constraint": '("D", 0, 1, 2, 3, 180): the type (B, A, D or C), the atom numbers, and the '
                  'value to hold; without a value the present one is held',
    "scan": '("B", 0, 1, 1.5, 3.0, 10): the type (B, A or D), the atom numbers, start, end and '
            'the number of points'}


def _items(given, what):
    """[(type, the rest), ...] of a list of constraints or scans."""
    if given is None:
        return []
    if isinstance(given, (tuple, list)) and given and isinstance(given[0], str):
        given = [given]                     # one alone, without the brackets of the list
    out = []
    for item in given if isinstance(given, (tuple, list)) else [given]:
        if not isinstance(item, (tuple, list)) or len(item) < 2 or \
                not isinstance(item[0], str) or item[0].upper() not in geomspec.COORD_TYPES:
            raise MacroError("{!r} is no {}. Write it like {}.".format(item, what, _FORMS[what]))
        out.append((item[0].upper(), list(item[1:]), item))
    return out


def _constraints(given):
    out = []
    for kind, rest, item in _items(given, "constraint"):
        n = len(rest) if kind == "C" else geomspec.n_atoms_for(kind)
        if not n <= len(rest) <= n + 1:
            raise MacroError("{!r}: {} needs {} atoms. Write it like {}.".format(
                item, kind, n, _FORMS["constraint"]))
        c = {"type": kind, "atoms": [_whole(a, "An atom number in {!r}".format(item))
                                     for a in rest[:n]]}
        if len(rest) > n and rest[n] is not None:
            c["value"] = _value(rest[n], repr(item))
        if c in out:
            continue                # a macro that adds one to the list may run twice
        if kind != "C" and any(o["type"] == kind and o["atoms"] in (c["atoms"], c["atoms"][::-1])
                               for o in out):
            raise MacroError("{!r}: this {} is held already, at another value.".format(
                item, {"B": "bond", "A": "angle", "D": "dihedral"}[kind]))
        out.append(c)
    return out


def _scans(given):
    out = []
    for kind, rest, item in _items(given, "scan"):
        n = geomspec.n_atoms_for(kind)
        if kind not in geomspec.SCAN_TYPES or len(rest) != n + 3:
            raise MacroError("{!r} is no scan. Write it like {}.".format(item, _FORMS["scan"]))
        out.append({"type": kind, "atoms": [_whole(a, "An atom number in {!r}".format(item))
                                            for a in rest[:n]],
                    "start": _value(rest[n], repr(item)), "end": _value(rest[n + 1], repr(item)),
                    "steps": _whole(rest[n + 2], "The number of points in {!r}".format(item))})
    return out


def _same_spec(a, b):
    def plain(items):
        return [{k: _value(v, "") if k in ("value", "start", "end") else v
                 for k, v in item.items() if v not in (None, "")} for item in items]
    return plain((a or {}).get("constraints") or []) == plain((b or {}).get("constraints") or []) \
        and plain(geomspec.scans_of(a)) == plain(geomspec.scans_of(b))


# ------------------------------------------------------------------- the session

class Session(object):
    """The copy of a project that a macro works on, and what it has to say.

    states   {calculation id: one of STATES}
    folder   where relative file names are looked up: the folder of the macro"""

    def __init__(self, project, recipes, states=None, folder=None):
        self.project = project
        self.recipes = {r.name: r for r in recipes}
        self.states = dict(states or {})
        self.folder = folder or project.root()
        self.files = {}             # path in the project folder -> bytes, for new molecules
        self._atoms = {}            # molecule name -> its atoms
        self._added = []            # molecules this macro has added
        self._there = {"molecule": [], "calculation": []}
        self._left = {}             # why -> names of what was therefore not changed
        self._said = []

    def say(self, text):
        if text not in self._said:
            self._said.append(text)

    def there(self, what, name):
        if name not in self._there[what]:
            self._there[what].append(name)

    def leave(self, what, why, name):
        names = self._left.setdefault((what, why), [])
        if name not in names:
            names.append(name)

    def notes(self):
        """What the user should know before applying, one sentence each."""
        def some(names):
            return ", ".join(names[:4]) + (" and {} more".format(len(names) - 4)
                                           if len(names) > 4 else "")
        out = ["Not changed, because {}: {}.".format(
            "{} {}".format("it is" if len(names) == 1 else "they are", why), some(names))
            for (_what, why), names in self._left.items()]
        unknown = [m.filename for m in self._added if m.charge_unknown]
        if unknown:
            out.append("No charge is known for {}. {} marked in yellow and not built before the "
                       "charge is set. In the macro: charge=... .".format(
                           some(unknown), "It is" if len(unknown) == 1 else "They are"))
        there = ["{} {}{}".format(len(names), what, "" if len(names) == 1 else "s")
                 for what, names in self._there.items() if names]
        if there:
            out.append("Not added, because {} there already: {}.".format(
                "it is" if sum(len(n) for n in self._there.values()) == 1 else "they are",
                " and ".join(there)))
        return out + self._said

    def atoms_of(self, mol):
        """[(element, x, y, z), ...], empty if it has no geometry yet."""
        if mol.filename not in self._atoms:
            atoms = []
            if mol.xyz_path:
                try:
                    atoms = coords_mod.read_xyz(
                        os.path.join(self.project.root(), mol.xyz_path))[0]
                except (OSError, ValueError, IndexError):
                    pass
            self._atoms[mol.filename] = atoms
        return self._atoms[mol.filename]

    def state_of(self, calc):
        return self.states.get(calc.id) or ("running" if calc.job_id else
                                            "built" if calc.exported else "planned")

    def recipe(self, name):
        name = getattr(name, "name", name)          # also a recipe from project.recipes
        if name not in self.recipes:
            raise _unknown("recipe", name, list(self.recipes))
        return self.recipes[name]

    def folder_of(self, calc):
        mol = self.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.recipes.get(calc.recipe_name)
        if calc.job_id and calc.rundir:
            return calc.rundir
        return run_folders.target_folder(calc, mol, recipe) if mol and recipe else None

    def name_of(self, calc):
        return '"{}" of {} ({})'.format(calc.recipe_name, calc.molecule_filename, calc.category)


class _View(object):
    """Something of the project, to look at. Changes go through its commands."""

    __slots__ = ("_session", "_record")

    def __init__(self, session, record):
        object.__setattr__(self, "_session", session)
        object.__setattr__(self, "_record", record)

    def __setattr__(self, name, value):
        raise MacroError("{0} cannot be set like this.{1}".format(
            name, " Write .change({}=...).".format(name) if hasattr(self, "change") else ""))

    def __eq__(self, other):
        return isinstance(other, _View) and other._record is self._record

    def __ne__(self, other):
        return not self == other

    def __hash__(self):
        return id(self._record)


class Recipe(_View):
    """A recipe: name, type (OPT, FREQ, ...), method, variant, text."""

    __slots__ = ()
    name = property(lambda self: self._record.name)
    type = property(lambda self: self._record.calctype)
    method = property(lambda self: self._record.method_label)
    variant = property(lambda self: self._record.variant)
    text = property(lambda self: self._record.template)

    def __repr__(self):
        return "<recipe {}>".format(self.name)


class Molecule(_View):
    __slots__ = ()
    name = property(lambda self: self._record.filename)
    charge = property(lambda self: None if self._record.charge_unknown else self._record.charge)
    multiplicity = property(lambda self: self._record.multiplicity)
    comment = property(lambda self: self._record.comment)
    smiles = property(lambda self: self._record.smiles)
    locked = property(lambda self: bool(self._record.locked))
    atoms = property(lambda self: list(self._session.atoms_of(self._record)))

    @property
    def calculations(self):
        return [Calculation(self._session, c) for c in self._session.project.planned_calcs
                if c.molecule_filename == self.name]

    def __repr__(self):
        return "<molecule {}>".format(self.name)

    def change(self, charge=_UNCHANGED, multiplicity=_UNCHANGED, comment=_UNCHANGED):
        """Returns whether it may be changed."""
        s, m = self._session, self._record
        if m.locked:
            s.leave("molecule", "locked", m.filename)
            return False
        if comment is not _UNCHANGED:
            m.comment = _words(comment or "", "The comment")
        if charge is _UNCHANGED and multiplicity is _UNCHANGED:
            return True
        atoms, before = s.atoms_of(m), (m.charge, m.multiplicity)
        q = m.charge if charge is _UNCHANGED else _whole(charge, "The charge")
        if charge is _UNCHANGED and m.charge_unknown:
            raise MacroError("The charge of {} is not known. Give it together with the "
                             "multiplicity.".format(m.filename))
        if multiplicity is not _UNCHANGED:
            mult = _whole(multiplicity, "The multiplicity")
        elif m.charge_unknown or not species.multiplicity_fits(atoms, q, m.multiplicity):
            mult = species.lowest_multiplicity(atoms, q)
        else:
            mult = m.multiplicity
        _check_multiplicity(m.filename, atoms, q, mult)
        m.charge, m.multiplicity, m.charge_unknown = q, mult, False
        geometry_edit.settle(m, atoms)
        if (q, mult) != before:
            structures.outdate_inputs(s.project, m)
        return True

    def add_calc(self, recipe, category="gen", constraints=_UNCHANGED, scans=_UNCHANGED,
                 keywords=_UNCHANGED, condition=_UNCHANGED):
        """A calculation that starts from the geometry of the molecule."""
        return _add(self._session, self._record, None, recipe, category, False,
                    dict(constraints=constraints, scans=scans, keywords=keywords,
                         condition=condition))


class Calculation(_View):
    __slots__ = ()
    recipe = property(lambda self: self._record.recipe_name)
    category = property(lambda self: self._record.category)
    state = property(lambda self: self._session.state_of(self._record))
    folder = property(lambda self: self._session.folder_of(self._record))
    keywords = property(lambda self: self._record.extra_keywords or "")
    orbitals = property(lambda self: bool(self._record.orbital_source))

    @property
    def molecule(self):
        return Molecule(self._session, self._session.project.molecule_by_filename(
            self._record.molecule_filename))

    @property
    def type(self):
        recipe = self._session.recipes.get(self.recipe)
        return recipe.calctype if recipe else None

    @property
    def starts_from(self):
        """The calculation whose geometry it takes; None: that of the molecule."""
        source = self._session.project.calc_by_id(self._record.parent_id) \
            if calc_fields.geometry_mode(self._record) == "parent" else None
        return Calculation(self._session, source) if source else None

    @property
    def constraints(self):
        return [tuple([c["type"]] + list(c["atoms"]) +
                      ([c["value"]] if c.get("value") not in (None, "") else []))
                for c in (self._record.geom_spec or {}).get("constraints") or []]

    @property
    def scans(self):
        return [tuple([c["type"]] + list(c["atoms"]) + [c["start"], c["end"], c["steps"]])
                for c in geomspec.scans_of(self._record.geom_spec)]

    @property
    def condition(self):
        gate = self._record.gate
        source = self._session.project.calc_by_id(gate.get("source")) if gate else None
        return (gate["predicate"], Calculation(self._session, source)) if source else None

    def __repr__(self):
        return "<calculation {}>".format(self._session.name_of(self._record))

    def derive(self, recipe, category=None, orbitals=False, constraints=_UNCHANGED,
               scans=_UNCHANGED, keywords=_UNCHANGED, condition=_UNCHANGED):
        """A calculation that starts from the geometry this one ends with."""
        return _add(self._session, self.molecule._record, self._record, recipe, category,
                    bool(orbitals), dict(constraints=constraints, scans=scans,
                                         keywords=keywords, condition=condition))

    def change(self, recipe=_UNCHANGED, category=_UNCHANGED, constraints=_UNCHANGED,
               scans=_UNCHANGED, keywords=_UNCHANGED, orbitals=_UNCHANGED,
               condition=_UNCHANGED):
        """Returns whether it may be changed."""
        s, c = self._session, self._record
        if self.state in FIXED:
            s.leave("calculation", FIXED[self.state], s.name_of(c))
            return False
        before = _settings(c)
        if recipe is not _UNCHANGED:
            c.recipe_name = s.recipe(recipe).name
        if category is not _UNCHANGED:
            c.category = _words(category, "The category") or "gen"
        _set(s, c, dict(constraints=constraints, scans=scans, keywords=keywords,
                        condition=condition))
        if orbitals is not _UNCHANGED:
            if orbitals and calc_fields.geometry_mode(c) != "parent":
                raise MacroError("{} starts from the molecule, so there are no orbitals to start "
                                 "from.".format(s.name_of(c)))
            c.orbital_source = "parent:" + c.parent_id if orbitals else None
        if recipe is not _UNCHANGED and c.geom_spec:
            _check_optimises(s, c)
        if _settings(c) != before:
            _check_folder(s, c)
            if not c.job_id:
                c.exported = False          # what was built no longer fits
                s.states.pop(c.id, None)
        return True


def _settings(calc):
    return (calc.recipe_name, calc.category, repr(calc.geom_spec), calc.extra_keywords,
            calc.orbital_source, repr(calc.gate))


def _check_multiplicity(name, atoms, charge, multiplicity):
    if multiplicity < 1 or not species.multiplicity_fits(atoms, charge, multiplicity):
        n = species.electrons(atoms, charge)
        raise MacroError("Multiplicity {} is not possible for {} with charge {}{}.".format(
            multiplicity, name, charge, "" if n is None else ": {} electrons need an {} one".format(
                n, "odd" if n % 2 == 0 else "even")))


def _check_optimises(session, calc):
    recipe = session.recipes.get(calc.recipe_name)
    if recipe is not None and parent_geometry.keeps_geometry(recipe):
        raise MacroError('Constraints and scans need an optimisation, but "{}" is of the type {}. '
                         "Give them to the OPT it starts from.".format(recipe.name,
                                                                     recipe.calctype))


def _check_folder(session, calc):
    """Two calculations in one folder would replace each other's files."""
    mine = session.folder_of(calc)
    for other in session.project.planned_calcs:
        if other is not calc and mine and session.folder_of(other) and \
                run_folders.key(session.folder_of(other)) == run_folders.key(mine):
            raise MacroError("{} would share its folder {} with {}, and one would replace the "
                             "results of the other. Give it another category.".format(
                                 session.name_of(calc), mine, session.name_of(other)))


def _set(session, calc, given):
    """Constraints, scans, keywords and condition, as far as they are given."""
    if given["constraints"] is not _UNCHANGED or given["scans"] is not _UNCHANGED:
        spec = _spec(session, calc, given)
        calc.geom_spec = spec
        if spec:
            _check_optimises(session, calc)
            mol = session.project.molecule_by_filename(calc.molecule_filename)
            atoms = session.atoms_of(mol)
            if not atoms:
                raise MacroError("{} has no geometry yet, so there are no atom numbers for "
                                 "constraints. Press Generate XYZ on the Molecules tab "
                                 "first.".format(mol.filename))
            wrong = geomspec.validate(spec, len(atoms), atoms)
            if wrong:
                raise MacroError("{}: {}{}".format(
                    session.name_of(calc), " ".join(t.rstrip(".") + "." for t in wrong),
                    " Atom numbers start at 0, as in ORCA." if "index" in " ".join(wrong)
                    else ""))
    if given["keywords"] is not _UNCHANGED:
        calc.extra_keywords = _words(given["keywords"] or "", "keywords") or None
    if given["condition"] is not _UNCHANGED:
        calc.gate = _gate(session, calc, given["condition"])


def _spec(session, calc, given):
    old = calc.geom_spec or {}
    spec = {"constraints": old.get("constraints") or [] if given["constraints"] is _UNCHANGED
            else _constraints(given["constraints"]),
            "scans": geomspec.scans_of(old) if given["scans"] is _UNCHANGED
            else _scans(given["scans"])}
    return None if geomspec.is_empty(spec) else spec


def _gate(session, calc, condition):
    if condition is None:
        return None
    form = 'condition=("no_imaginary_freqs", freq), where freq is the calculation to look at'
    if not isinstance(condition, (tuple, list)) or len(condition) != 2 or \
            not isinstance(condition[1], Calculation):
        raise MacroError("{!r} is no condition. Write it like {}.".format(condition, form))
    name, source = condition[0], condition[1]._record
    if name not in workflow.PREDICATES:
        raise MacroError('"{}" is no condition. There are: {}.'.format(
            name, ", ".join(sorted(workflow.PREDICATES))))
    if source.molecule_filename != calc.molecule_filename:
        raise MacroError("The condition of {} must be about a calculation of the same molecule, "
                         "not {}.".format(session.name_of(calc), session.name_of(source)))
    if source is calc or source.id in calc_fields.followers(calc, session.project.planned_calcs):
        raise MacroError("{} cannot wait for {}, which comes after it.".format(
            session.name_of(calc), session.name_of(source)))
    return {"source": source.id, "predicate": name}


def _add(session, mol, parent, recipe, category, orbitals, given):
    """A new calculation, or the one that is there already with the same settings."""
    s, recipe = session, session.recipe(recipe)
    if category is not None:
        category = _words(category, "The category") or "gen"
    entry = batch_add.plan(s.project, s.recipes.get, [(mol, parent)], [recipe],
                           category=category, orbitals=orbitals)[0]
    if entry.existing is None:
        calc = batch_add.create([entry])[0]
        _set(s, calc, given)
        s.project.planned_calcs.append(calc)
        return Calculation(s, calc)
    there = entry.existing
    differs = _differences(s, there, parent, recipe, orbitals, given)
    if differs:
        free = s.state_of(there) not in FIXED and there.recipe_name == recipe.name and \
            "start" not in differs[0]
        raise MacroError("{} is there already, with {}. {} the new one another category.".format(
            s.name_of(there), " and ".join(differs),
            "Use .change(...) to change it, or give" if free else "Give"))
    s.there("calculation", there.id)
    return Calculation(s, there)


def _differences(session, there, parent, recipe, orbitals, given):
    """In what the calculation that is there differs from the one that is asked for."""
    out = []
    if there.recipe_name != recipe.name:
        return ['another recipe, "{}", for the same folder'.format(there.recipe_name)]
    if (there.parent_id or None) != (parent.id if parent is not None else None):
        source = session.project.calc_by_id(there.parent_id) if there.parent_id else None
        return ["another start: {}".format(session.name_of(source) if source
                                           else "the molecule")]
    if parent is not None and bool(there.orbital_source) != orbitals:
        out.append("{} the orbitals".format("without" if orbitals else "with"))
    spec = _spec(session, there, given)
    for key, name in (("constraints", "constraints"), ("scans", "scans")):
        if given[key] is not _UNCHANGED:
            only = {"constraints": [], "scans": []}
            mine, its = dict(only, **{key: (spec or {}).get(key) or []}), dict(
                only, **{key: geomspec.scans_of(there.geom_spec) if key == "scans" else
                         (there.geom_spec or {}).get(key) or []})
            if not _same_spec(mine, its):
                out.append("other " + name)
    if given["keywords"] is not _UNCHANGED and \
            (given["keywords"] or "").strip() != (there.extra_keywords or ""):
        out.append("other keywords")
    if given["condition"] is not _UNCHANGED and \
            _gate(session, there, given["condition"]) != there.gate:
        out.append("another condition")
    return out


class Project(object):
    """What a macro knows as `project`."""

    def __init__(self, session):
        object.__setattr__(self, "_session", session)

    def __setattr__(self, name, value):
        raise MacroError("{} cannot be set.".format(name))

    def __repr__(self):
        return "<project in {}>".format(self.folder)

    @property
    def folder(self):
        return self._session.project.root()

    @property
    def molecules(self):
        return [Molecule(self._session, m) for m in self._session.project.molecules]

    @property
    def calculations(self):
        return [Calculation(self._session, c) for c in self._session.project.planned_calcs
                if self._session.project.molecule_by_filename(c.molecule_filename)]

    @property
    def recipes(self):
        return [Recipe(self._session, r) for r in self._session.recipes.values()]

    def molecule(self, name):
        m = self._session.project.molecule_by_filename(name)
        if m is None:
            raise _unknown("molecule", name,
                           [m.filename for m in self._session.project.molecules])
        return Molecule(self._session, m)

    def recipe(self, name):
        return Recipe(self._session, self._session.recipe(name))

    def add_molecule(self, file, charge=None, multiplicity=None, name=None, comment=None,
                     structure=None):
        """A molecule from a file with coordinates (.xyz, .sdf, .mol, .pdb, .cif, ...).
        The same one again is not added twice: you get the one that is there."""
        s = self._session
        found = self._read(file, structure)
        if charge is not None:
            charge = _whole(charge, "The charge")
        if multiplicity is not None:
            multiplicity = _whole(multiplicity, "The multiplicity")
        stem = structures.safe_stem(_words(name, "The name")) if name is not None else found.stem
        there = next((m for m in s.project.molecules if m.filename.lower() == stem.lower()), None)
        if there is not None and there.filename != stem:
            raise MacroError("There is a molecule {} already, and {} would be the same file on "
                             'Windows. Give this one another name: name="...".'.format(
                                 there.filename, stem))
        if there is not None:
            return self._again(there, found, charge, multiplicity)
        said = species.charge_and_multiplicity(found.atoms, found.info)
        info = dict(found.info) if charge is None else dict(found.info, charge=charge)
        q, mult, _source = species.charge_and_multiplicity(found.atoms, info)
        if multiplicity is not None:
            mult = multiplicity
            _check_multiplicity(found.label, found.atoms, q or 0, mult)
        elif not species.multiplicity_fits(found.atoms, q or 0, mult):
            mult = species.lowest_multiplicity(found.atoms, q or 0)
        if charge is not None and said[0] not in (None, charge):
            s.say("{} says charge {}, the macro {}, which is used.".format(
                found.label, said[0], charge))
        if found.charge_from_text and charge is None:
            s.say("The charge {} of {} was read from the text of its comment line.".format(
                q, stem))
        mol = structures.new_molecule(found, stem, q, mult, comment)
        if not structures.in_place(found, s.project.root(), mol):
            data = structures.file_data(found, mol)
            path = os.path.join(s.project.root(), mol.xyz_path)
            if os.path.exists(path):
                with open(path, "rb") as f:
                    if f.read() != data:
                        s.say("{} exists, though no molecule uses it, and is replaced.".format(
                            mol.xyz_path))
            s.files[mol.xyz_path] = data
        s._atoms[stem] = list(found.atoms)
        s._added.append(mol)
        s.project.molecules.append(mol)
        return Molecule(s, mol)

    def _read(self, file, structure):
        s = self._session
        try:
            path = os.path.join(s.folder, os.fspath(file))
        except TypeError:
            raise MacroError("add_molecule needs the name of a file, not {!r}.".format(file))
        label = os.path.basename(path)
        if not os.path.isfile(path):
            folder = os.path.dirname(path)
            try:
                near = difflib.get_close_matches(label, os.listdir(folder), n=2, cutoff=0.6)
            except OSError:
                raise MacroError("There is no folder {}.".format(folder))
            raise MacroError("There is no file {} in {}.{}".format(
                label, folder, " Did you mean {}?".format(" or ".join(near)) if near else ""))
        if coords_mod.is_smiles_list_file(path):
            raise MacroError("{} holds SMILES, no coordinates. Import it on the Molecules tab and "
                             "press Generate XYZ.".format(label))
        try:
            structs = coords_mod.read_structures(path)
        except Exception as e:
            raise MacroError("{} could not be read: {}".format(label, e))
        if structure is None:
            if len(structs) > 1:
                raise MacroError("{} holds {} structures. Say which one: structure=0 to {}, or "
                                 "-1 for the last.".format(label, len(structs), len(structs) - 1))
            structure = 0
        index = _whole(structure, "structure")
        if not -len(structs) <= index < len(structs):
            raise MacroError("{} holds {} structures, counted from 0: there is no structure "
                             "{}.".format(label, len(structs), index))
        found = structures.found_in(path, structs, [index % len(structs)])[0]
        if not found.atoms:
            raise MacroError("There are no atoms in {}.".format(found.label))
        return found

    def _again(self, there, found, charge, multiplicity):
        """There is a molecule of this name. It is the one that is meant if it has the same
        geometry and no other charge."""
        s, name = self._session, there.filename
        other = '. Give this one another name: name="...".'
        if not geometry_edit.same_coordinates(s.atoms_of(there), found.atoms):
            raise MacroError("There is already a molecule {}, with another geometry{}".format(
                name, other))
        if there.charge_unknown and charge is not None:
            Molecule(s, there).change(charge=charge, multiplicity=_UNCHANGED if multiplicity is
                                      None else multiplicity)
        elif charge is not None and charge != there.charge:
            raise MacroError("There is already a molecule {}, with charge {}{}".format(
                name, there.charge, other))
        elif multiplicity is not None and multiplicity != there.multiplicity:
            raise MacroError("There is already a molecule {}, with multiplicity {}{}".format(
                name, there.multiplicity, other))
        s.there("molecule", name)
        return Molecule(s, there)


# --------------------------------------------------------------------- running it

def run(source, path, session):
    # type: (str, str, Session) -> dict
    """Run the text of a macro. {"output": what it printed, "error": None or
    {"line", "code", "text", "details"}}. The session holds the rest."""
    out = io.StringIO()
    error = None
    scope = {"__name__": "__main__", "__file__": path, "project": Project(session)}
    try:
        code = compile(source, path, "exec", dont_inherit=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exec(code, scope)
    except SystemExit as e:
        if e.code not in (None, 0):
            error = _where(e, source, path, "The macro stopped itself: {}".format(e.code))
    except SyntaxError as e:
        error = _where(e, source, path, "This is no valid Python: {}.".format(e.msg))
        if e.filename == path:
            error["line"], error["details"] = e.lineno, ""
    except MacroError as e:
        error = _where(e, source, path, str(e))
        error["details"] = ""
    except BaseException as e:
        error = _where(e, source, path, "{}: {}".format(type(e).__name__, e))
    if error is not None:
        lines = source.splitlines()
        if error["line"] and error["line"] <= len(lines):
            error["code"] = lines[error["line"] - 1].strip()
    return {"output": out.getvalue(), "error": error}


def _where(error, source, path, text):
    """The last line of the macro itself on the way to the error."""
    steps = traceback.extract_tb(error.__traceback__)
    line = next((s.lineno for s in reversed(steps) if s.filename == path), None)
    own = next((i for i, s in enumerate(steps) if s.filename == path), 0)
    details = "".join(traceback.format_list(steps[own:]) +
                      traceback.format_exception_only(type(error), error))
    return {"line": line, "code": "", "text": text, "details": details}
