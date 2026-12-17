"""Project state — a JSON file that holds the molecules and planned calculations.

This is the persistent "memory" of the app between sessions. Open/save behaves
like a document: File > Open <name>.orcast, edit, File > Save.

The save file is plain JSON whatever it is called. Since 1.7.0 (the rename to
Orcastrator) a project is saved as `<name>.orcast`, so a project can be told
apart from the other JSON files the app writes and reads (recipes, reports,
skins, the per-user config). Projects saved before that are `<name>.json`;
they open unchanged and keep that name until the user does Save as. (`.owb`
was the first idea for the extension and is taken by Origin.)

Recipes are NOT stored here; they live as individual JSON files in data/recipes/
(or a user-configurable recipe directory) so they can be shared between projects.
"""

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from typing import List, Optional


@dataclass
class Molecule(object):
    name: str
    filename: str  # without .xyz extension; also used as the molname dir in calcs/
    smiles: Optional[str] = None
    charge: int = 0
    multiplicity: int = 1
    comment: str = ""
    generated: bool = False
    xyz_path: Optional[str] = None  # relative to project root
    method: Optional[str] = None    # "rdkit" / "pybel" / "imported"
    gen_smiles: Optional[str] = None  # alternate SMILES used ONLY for coord generation
                                      # (e.g. metal-swap hack: real SMILES has Cu, gen_smiles
                                      # has Mg so RDKit can embed; user manually swaps back
                                      # in the .xyz, ORCA's OPT then handles the real metal).
    gen_status: str = "pending"       # "pending" | "ok" | "failed" — drives UI row coloring
    gen_error: Optional[str] = None   # last generation error message, populated when status=failed
    coords_locked: bool = False       # True for structures imported from a coordinate file:
                                      # their .xyz is the original, so SMILES generation is
                                      # refused (it would overwrite + lose provenance). To use
                                      # SMILES instead, delete the entry and add it fresh.
    locked: bool = False              # user "Lock molecule" flag (Ctrl+L / the Lock column):
                                      # greys the row and protects it from removal. Distinct
                                      # from coords_locked (which is about SMILES regeneration).
    # The next two are saved in the project's "molecule_flags", not in the
    # molecule itself: versions up to 1.7 refuse a molecule with a field they
    # do not know, and then the project would not open on a machine that has
    # not been updated yet.
    charge_unknown: bool = False      # imported without a charge, and the user has not set
                                      # one: `charge` is 0 only because it must be a number
    outdated_smiles: Optional[str] = None  # the SMILES from before a geometry edit that
                                      # changed the molecule; `smiles` is None then, so
                                      # nothing can use the old one by mistake

    @classmethod
    def from_dict(cls, d):
        # Be tolerant of older project files that lack the newer fields, and of
        # newer ones that have fields this version does not know.
        known = set(cls.__dataclass_fields__)
        d = {k: v for k, v in d.items() if k in known}
        d.setdefault("gen_smiles", None)
        d.setdefault("gen_error", None)
        d.setdefault("locked", False)
        if "gen_status" not in d:
            # Migrate: derive from the boolean `generated` flag.
            d["gen_status"] = "ok" if d.get("generated") else "pending"
        # Older projects predate the lock flag: a structure imported from a file
        # (method "imported") should lock retroactively so re-generation can't
        # clobber its original coordinates.
        d.setdefault("coords_locked", d.get("method") == "imported")
        return cls(**d)

    def require_charge(self):
        # type: () -> None
        """Raise ValueError if nobody has said which charge this molecule has.
        Every way to an ORCA input goes through this, in the window and without."""
        if self.charge_unknown:
            raise ValueError("the charge of '{}' is not set (Molecules tab)".format(
                self.filename))

    def xyz_metadata(self):
        # type: () -> dict
        """The JSON string for the comment line of this molecule's .xyz. An
        unknown charge is left out, so that nobody reads it as 0 later."""
        out = {"name": self.name, "smiles": self.smiles}
        if not self.charge_unknown:
            out["charge"] = self.charge
            out["multiplicity"] = self.multiplicity
        out["method"] = self.method
        out["comment"] = self.comment
        if self.gen_smiles:
            out["gen_smiles"] = self.gen_smiles
        return out


@dataclass
class PlannedCalc(object):
    id: str
    molecule_filename: str  # foreign key into Molecule.filename
    recipe_name: str        # foreign key into Recipe.name
    category: str = "gen"
    geometry_source: str = "initial"  # "initial" | "file:<path>" | "parent:<calc_id>"
    exported: bool = False
    inp_path: Optional[str] = None
    slurm_path: Optional[str] = None
    job_id: Optional[str] = None       # SLURM job id once submitted
    rundir: Optional[str] = None       # relative dir holding the .inp/.slurm/.out
    parent_id: Optional[str] = None    # id of the calc this derives from (None = root)
    # Conditional gate from a Workflow pipeline. When set, this calc only runs
    # if the gate's predicate holds on the output of calc `source`:
    #   {"source": "<calc_id>", "predicate": "no_imaginary_freqs"}
    gate: Optional[dict] = None
    # The Workflow graph node that produced this calc (None for calcs made by
    # hand in the Calculations tab). Together with molecule_filename it gives a
    # stable identity, so re-running a pipeline reuses calcs instead of
    # duplicating them.
    origin_node: Optional[str] = None
    # Restart from another calc's converged wavefunction (MOREAD): "parent:<calc_id>"
    # makes the build inject `! ... MOREAD` + `%moinp "<that calc's .gbw>"`. The
    # recipe MUST use the same basis as that parent. None = fresh SCF guess.
    orbital_source: Optional[str] = None
    # Geometry constraints / a relaxed surface scan for an OPT job, injected into the
    # ORCA input's %geom block (see core/geomspec.py). None = plain optimization.
    # Shape: {"constraints": [{type, atoms, value?}, ...], "scans": [{type, atoms, start,
    # end, steps} | None}. Atom indices are 0-based (ORCA's convention).
    geom_spec: Optional[dict] = None
    # Extra ORCA simple-input keywords appended to the `!` line at build time (e.g.
    # "UseSym" to optimise within a point group). Free-form; None/"" = nothing added.
    extra_keywords: Optional[str] = None
    # Each restart from a stopped job's .out (core/restart.py), oldest first:
    # {"when", "job_id", "kind", "summary", "geometry_source", "geom_spec",
    #  "kept_points": [[value, energy], ...]}. None = never restarted; not
    # written to the file then, so older versions still open the project.
    restarts: Optional[list] = None

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        # Fields a newer version wrote are dropped rather than refused.
        known = set(cls.__dataclass_fields__)
        d = {k: v for k, v in d.items() if k in known}
        d.setdefault("job_id", None)
        d.setdefault("rundir", None)
        d.setdefault("parent_id", None)
        d.setdefault("gate", None)
        d.setdefault("origin_node", None)
        d.setdefault("orbital_source", None)
        d.setdefault("geom_spec", None)
        d.setdefault("extra_keywords", None)
        return cls(**d)

    def replaced_job_ids(self):
        # type: () -> set
        """Job ids this calc ran as before a restart. Their outputs stay in the
        run folder but are no longer this calc's: job-id recovery and the
        output lookup pass them over."""
        return {str(e.get("job_id")) for e in (self.restarts or []) if e.get("job_id")}

    def children(self, project):
        # type: ("Project") -> list
        return [c for c in project.planned_calcs if c.parent_id == self.id]


# Molecule fields kept apart from the molecules in the file (see Molecule).
_MOLECULE_FLAGS = ("charge_unknown", "outdated_smiles")


def _molecule_dict(mol):
    # type: (Molecule) -> dict
    d = asdict(mol)
    for name in _MOLECULE_FLAGS:
        d.pop(name, None)
    return d


def _molecule_flags(molecules):
    # type: (list) -> dict
    """{filename: {flag: value}} for the molecules that have any flag set."""
    out = {}
    for m in molecules:
        flags = {n: getattr(m, n) for n in _MOLECULE_FLAGS if getattr(m, n)}
        if flags:
            out[m.filename] = flags
    return out


def _calc_dict(calc):
    # type: (PlannedCalc) -> dict
    d = asdict(calc)
    if not d.get("restarts"):
        d.pop("restarts", None)     # keeps the file readable by older versions
    return d


@dataclass
class Project(object):
    path: Optional[str] = None
    usermail: str = ""   # DEPRECATED: read only for one-time migration to per-user
                         # config; never written back (see to_dict). The SLURM
                         # email is a per-user setting now, kept out of project
                         # files so they're safe to share/publish.
    molecules: List[Molecule] = field(default_factory=list)
    planned_calcs: List[PlannedCalc] = field(default_factory=list)
    recipe_dir: Optional[str] = None  # DEPRECATED single-dir field; kept in sync with
                                      # recipe_dirs[0] for back-compat with older app
                                      # versions that read it. Use recipe_dirs.
    recipe_dirs: List[str] = field(default_factory=list)  # ordered recipe folders the
                                      # project uses; [0] is the primary (where new recipes
                                      # are saved). Empty = use the built-in default only.
                                      # Entries may be relative (vs project root), absolute,
                                      # or the "<builtin>" sentinel for the packaged recipes.
    workflow: Optional[dict] = None   # Workflow node-graph (see core/workflow.py),
                                      # stored as a plain dict for forward-compat.
    slurm_template: str = ""          # a SLURM submit script for this project only; empty:
                                      # the general one (core/slurm.py). Not written when
                                      # empty. Versions before it existed drop it on saving.

    def to_dict(self):
        # Note: usermail is intentionally NOT serialised — see field comment.
        out = {
            "molecules": [_molecule_dict(m) for m in self.molecules],
            "planned_calcs": [_calc_dict(c) for c in self.planned_calcs],
            # Keep the legacy singular key = the primary folder so an older app
            # version still finds a recipe dir; the plural is the source of truth.
            "recipe_dir": (self.recipe_dirs[0] if self.recipe_dirs else self.recipe_dir),
            "recipe_dirs": list(self.recipe_dirs),
            "workflow": self.workflow,
        }
        if self.slurm_template:
            out["slurm_template"] = self.slurm_template
        flags = _molecule_flags(self.molecules)
        if flags:
            out["molecule_flags"] = flags
        return out

    @classmethod
    def from_dict(cls, d, path=None):
        # Migrate the legacy single recipe_dir string into the ordered list.
        dirs = d.get("recipe_dirs")
        if not dirs:
            single = d.get("recipe_dir")
            dirs = [single] if single else []
        dirs = [x for x in dirs if x]
        molecules = [Molecule.from_dict(m) for m in d.get("molecules", [])]
        flags = d.get("molecule_flags") or {}
        for m in molecules:
            for name, value in (flags.get(m.filename) or {}).items():
                if name in _MOLECULE_FLAGS:
                    setattr(m, name, value)
        return cls(
            path=path,
            usermail=d.get("usermail", ""),
            molecules=molecules,
            planned_calcs=[PlannedCalc.from_dict(c) for c in d.get("planned_calcs", [])],
            recipe_dir=(dirs[0] if dirs else None),
            recipe_dirs=list(dirs),
            workflow=d.get("workflow"),
            slurm_template=str(d.get("slurm_template") or ""),
        )

    def root(self):
        # type: () -> str
        if self.path:
            return os.path.dirname(os.path.abspath(self.path))
        return os.getcwd()

    def molecule_by_filename(self, fname):
        # type: (str) -> Optional[Molecule]
        for m in self.molecules:
            if m.filename == fname:
                return m
        return None

    def calc_by_id(self, calc_id):
        # type: (str) -> Optional[PlannedCalc]
        for c in self.planned_calcs:
            if c.id == calc_id:
                return c
        return None


def new_calc_id():
    # type: () -> str
    return uuid.uuid4().hex[:12]


# Save-file extension. Every name a project file can have lives here, so the
# file dialogs, the autosave, the CLI and the tests all agree.
PROJECT_EXT = ".orcast"
LEGACY_PROJECT_EXT = ".json"         # projects saved by ORCA Workbench <= 1.6
PROJECT_EXTS = (PROJECT_EXT, LEGACY_PROJECT_EXT)

# The scratch project a session autosaves to when it was started without a
# project file. It lives in the launch directory. The legacy name is still
# found (and offered for resuming) so an unsaved session from an older version
# is not lost.
TEMPSAVE_NAME = "tempsave" + PROJECT_EXT
LEGACY_TEMPSAVE_NAMES = ("tempsave" + LEGACY_PROJECT_EXT,)


def is_legacy_project_path(path):
    # type: (Optional[str]) -> bool
    """True for a project file with the pre-1.7 `.json` name."""
    return bool(path) and os.path.splitext(path)[1].lower() == LEGACY_PROJECT_EXT


def with_project_ext(path):
    # type: (str) -> str
    """`path` with the project extension added unless it already ends in one
    a project may have (`.orcast`, or a legacy `.json` the user typed on
    purpose). 'run2' -> 'run2.orcast'; 'run.v2' -> 'run.v2.orcast'."""
    if os.path.splitext(path)[1].lower() in PROJECT_EXTS:
        return path
    return path + PROJECT_EXT


def project_filetypes(for_save=False):
    # type: (bool) -> list
    """Tk `filetypes` for the project dialogs. Open lists both names (old
    projects are still `.json`); Save offers only `.orcast`."""
    if for_save:
        return [("Orcastrator project", "*" + PROJECT_EXT)]
    return [("Orcastrator project", "*{} *{}".format(PROJECT_EXT, LEGACY_PROJECT_EXT)),
            ("Orcastrator project (new)", "*" + PROJECT_EXT),
            ("Legacy project (ORCA Workbench .json)", "*" + LEGACY_PROJECT_EXT),
            ("All files", "*.*")]


def is_tempsave_path(path):
    # type: (Optional[str]) -> bool
    """True if `path` is a scratch autosave (current or legacy name), i.e. a
    project the user never named."""
    if not path:
        return False
    return os.path.basename(path) in (TEMPSAVE_NAME,) + LEGACY_TEMPSAVE_NAMES


def find_tempsave(dirpath):
    # type: (str) -> Optional[str]
    """The scratch autosave left in `dirpath` by an earlier unsaved session,
    or None. The current name wins over a legacy one."""
    for name in (TEMPSAVE_NAME,) + LEGACY_TEMPSAVE_NAMES:
        path = os.path.abspath(os.path.join(dirpath, name))
        if os.path.isfile(path):
            return path
    return None


def load_project(path):
    # type: (str) -> Project
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return Project.from_dict(data, path=path)


def save_project(project, path=None):
    # type: (Project, Optional[str]) -> str
    """Atomic write: writes to a temp file in the same dir then renames."""
    target = path or project.path
    if not target:
        raise ValueError("No path given and project has no path set.")
    target = os.path.abspath(target)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    # Not tempfile.mkstemp: where writing is not allowed it never comes back on Windows.
    tmp = os.path.join(os.path.dirname(target), ".project_{}.tmp".format(uuid.uuid4().hex[:12]))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(project.to_dict(), f, indent=2)
        os.replace(tmp, target)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise
    project.path = target
    return target
