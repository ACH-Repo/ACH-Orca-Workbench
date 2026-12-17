"""Undo and redo for the rows of Molecules, Calculations and Recipes.

One history for the three tabs, because one action often changes more than one
of them (removing a molecule removes its calculations). An action is recorded by
comparing the project before and after it:

    with history.step("removal of 3 molecules", "molecules"):
        ... change the project in any way ...

so nothing has to be written twice, once for doing and once for undoing. Files
that the action writes itself (a molecule's .xyz, a recipe) are announced with
`history.file(path)` before they are written; `history.move(old, new)` records a
renamed file.

What undo never does, whatever was recorded:

* It does not touch a job. A step whose calculations were submitted or run since
  is refused, and said so.
* It does not delete results. No file in a run folder is written or removed here,
  and the .xyz of an undone import stays on disk, as it does after Remove.
* It does not overwrite what somebody else changed. If a row or a file is no
  longer as the step left it, the step is refused.

What cannot be undone at all (submitting, deleting run folders) leaves a note in
the history. Ctrl+Z then says so once, instead of silently undoing whatever came
before, and the next Ctrl+Z goes on with that.
"""

import contextlib
import copy
import os
import time
import uuid
from typing import Callable, Dict, List, Optional, Tuple

from orca_workbench.core.structures import outdate_inputs

LIMIT = 100
# Typing into one field counts as one step as long as the keys follow each
# other within this many seconds.
TYPING_SECONDS = 3.0

# (list in the project, field that identifies a record)
_LISTS = (("molecules", "filename"), ("planned_calcs", "id"))

# What Build writes into a calculation. It follows from the input files and not
# from the user's decisions, so it never stands in the way of an undo.
_BUILT = ("exported", "inp_path", "slurm_path", "rundir")

# What happens to a calculation by itself, also while a window of a step is open
# (the pipeline goes on submitting). No step is ever made of that alone.
_OUTSIDE = _BUILT + ("job_id", "restarts")


_READ = object()        # "look at the file yourself"


class Refused(Exception):
    """The step cannot be undone (or redone) as things are. With `later`, it
    may work once something else has been done, so it stays in the history."""

    def __init__(self, reason, later=False):
        super(Refused, self).__init__(reason)
        self.reason = reason
        self.later = later


class Outcome(object):
    """What Ctrl+Z or Ctrl+Y did. `done` is False for a note or a refusal."""

    def __init__(self, done, text, step=None, rows=(), records=()):
        self.done = done
        self.text = text                # for the status line
        self.step = step
        self.rows = list(rows)          # identifiers of the rows to select
        self.records = list(records)    # the records that are in the project now


_PLAIN = frozenset((str, int, float, bool, type(None)))


def _copied(value):
    """A deep copy. The project is plain data, and this runs for every record at
    every key typed into a field, so it avoids what can be avoided."""
    kind = type(value)
    if kind is dict:
        return {k: v if type(v) in _PLAIN else _copied(v) for k, v in value.items()}
    if kind is list:
        return [v if type(v) in _PLAIN else _copied(v) for v in value]
    return value if kind in _PLAIN else copy.deepcopy(value)


def state_of(record):
    # type: (object) -> dict
    return _copied(vars(record))


def put_state(record, state):
    # type: (object, dict) -> None
    for k in list(vars(record)):
        if k not in state:
            delattr(record, k)
    for k, v in state.items():
        setattr(record, k, _copied(v))


def read_bytes(path):
    # type: (str) -> Optional[bytes]
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _write_bytes(path, data):
    # type: (str, bytes) -> None
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = "{}.{}.tmp".format(path, uuid.uuid4().hex[:8])
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _same_content(path, a, b):
    # type: (str, Optional[bytes], Optional[bytes]) -> bool
    """Equal, apart from the comment line of an .xyz, which follows the
    molecule's record one second behind it."""
    if a == b:
        return True
    if a is None or b is None or not path.lower().endswith(".xyz"):
        return False

    def atoms(data):
        lines = data.decode("utf-8", "replace").splitlines()
        return [ln.split() for ln in lines[:1] + lines[2:] if ln.strip()]
    return atoms(a) == atoms(b)


class _Snapshot(object):
    def __init__(self, project):
        self.lists = {name: list(getattr(project, name)) for name, _key in _LISTS}
        self.states = {name: {id(r): state_of(r) for r in self.lists[name]}
                       for name in self.lists}
        self.recipe_dirs = list(project.recipe_dirs or [])


class Step(object):
    """One thing the user did. Records are kept by reference, so a row that
    comes back is the same object as before."""

    def __init__(self, label, tab, key=None):
        self.label = label              # "removal of 3 molecules"
        self.tab = tab                  # the tab to show: "molecules", ...
        self.key = key                  # equal keys in quick succession are one step
        self.when = time.time()
        # list name -> {id(record): (record, state before or None, state after or None)}
        self.records = {}               # type: Dict[str, Dict[int, tuple]]
        self.order = {}                 # type: Dict[str, Tuple[list, list]]
        self.recipe_dirs = None         # type: Optional[Tuple[list, list]]
        # path -> (bytes before or None, bytes after or None, gone after undo?)
        self.files = {}                 # type: Dict[str, tuple]
        self.moves = []                 # type: List[Tuple[str, str]]
        self.run_over = {}              # type: Dict[str, bytes]
        self.rows = []                  # further rows to select (recipe paths)

    @property
    def empty(self):
        # type: () -> bool
        return not (any(self.records.values()) or self.order or self.recipe_dirs
                    or self.files or self.moves)

    @property
    def edits_only(self):
        # type: () -> bool
        """Changes fields, but adds, removes, moves nothing."""
        return not (self.order or self.recipe_dirs or self.moves) and not any(
            before is None or after is None
            for recs in self.records.values() for _r, before, after in recs.values())

    def compare(self, before, after):
        # type: (_Snapshot, _Snapshot) -> None
        for name, _key in _LISTS:
            found = {}
            old, new = before.states[name], after.states[name]
            for r in before.lists[name] + after.lists[name]:
                a, b = old.get(id(r)), new.get(id(r))
                if a != b and not (a and b and all(
                        f in _OUTSIDE for f in set(a) | set(b) if a.get(f) != b.get(f))):
                    found[id(r)] = (r, a, b)
            self.records[name] = found
            if [id(r) for r in before.lists[name]] != [id(r) for r in after.lists[name]]:
                self.order[name] = (before.lists[name], after.lists[name])
        if before.recipe_dirs != after.recipe_dirs:
            self.recipe_dirs = (before.recipe_dirs, after.recipe_dirs)

    def absorb(self, later):
        # type: (Step) -> None
        """Take over a step that continues this one (more keys in one field)."""
        for name, recs in later.records.items():
            mine = self.records.setdefault(name, {})
            for rid, (r, before, after) in recs.items():
                first = mine[rid][1] if rid in mine else before
                if first == after:
                    mine.pop(rid, None)         # typed back to what it was
                else:
                    mine[rid] = (r, first, after)
        for path, (before, after, gone) in later.files.items():
            first = self.files[path][0] if path in self.files else before
            if first == after:
                self.files.pop(path, None)
            else:
                self.files[path] = (first, after, gone)
        self.label, self.when = later.label, later.when


class _Note(object):
    """Something that happened and cannot be taken back."""

    def __init__(self, text):
        self.text = text


class History(object):
    """The undo history of one project. UI-free: `on_change` is called whenever
    the stacks change. `busy(record)` may return why a row cannot be taken away,
    or its file renamed, or a calculation changed, right now (the molecule is
    open in an editor, the pipeline is running)."""

    def __init__(self, project):
        self.project = project
        self.busy = lambda record: None         # type: Callable
        self.on_change = lambda: None           # type: Callable
        self._undo = []
        self._redo = []
        self._open = None                       # type: Optional[Step]
        self._root = project.root()

    # ------------------------------------------------------------ recording

    def reset(self, project=None):
        """Forget everything: another project, or the same in another folder."""
        if project is not None:
            self.project = project
        self._undo, self._redo, self._open = [], [], None
        self._root = self.project.root()
        self.on_change()

    @contextlib.contextmanager
    def step(self, label, tab, key=None, within=TYPING_SECONDS):
        """Record what happens inside as one step. A step inside another one
        belongs to the outer one. With `key`, the step continues the previous
        one if that has the same key and is not older than `within` seconds
        (None: however old)."""
        if self._open is not None:
            yield self._open
            return
        if self.project.root() != self._root:
            self.reset()
        project, before = self.project, _Snapshot(self.project)
        step = self._open = Step(label, tab, key)
        try:
            yield step
        finally:
            if self._open is step:
                self._open = None
                if self.project is project:
                    self._finish(step, before, within)

    def _finish(self, step, before, within):
        step.compare(before, _Snapshot(self.project))
        for path, (old, new, gone) in list(step.files.items()):
            if new is _READ:
                new = read_bytes(path)
            if new == old:
                del step.files[path]
            else:
                step.files[path] = (old, new, gone)
        # A file that was in the way of a rename, and not itself renamed, is gone.
        away = {old for old, _new in step.moves}
        step.run_over = {p: d for p, d in step.run_over.items()
                         if d is not None and p not in away}
        step.when = time.time()
        if step.empty:
            return
        last = self._undo[-1] if self._undo and not self._redo else None
        if (step.key is not None and isinstance(last, Step) and last.key == step.key
                and last.edits_only and step.edits_only
                and (within is None or step.when - last.when <= within)):
            last.absorb(step)
            if last.empty:
                self._undo.pop()
        else:
            self._push(step)
        self.on_change()

    def _push(self, entry):
        self._undo.append(entry)
        del self._undo[:-LIMIT]
        self._redo = []

    def file(self, path, before=_READ, gone=False):
        # type: (str, object, bool) -> None
        """The open step is about to write or delete `path`. If that has already
        happened, `before` is what was in it (None: there was no file). With
        `gone`, undo removes a file that the step made; otherwise it stays."""
        if self._open is None:
            return
        path = os.path.abspath(path)
        if path not in self._open.files:
            self._open.files[path] = (read_bytes(path) if before is _READ else before,
                                      _READ, gone)

    def wrote(self, path, data):
        # type: (str, bytes) -> None
        """What the step has just written into a file announced with `file`. Only
        saves reading it again, which takes seconds for hundreds of new files."""
        path = os.path.abspath(path)
        if self._open is not None and path in self._open.files:
            before, _after, gone = self._open.files[path]
            self._open.files[path] = (before, data, gone)

    def move(self, old, new):
        # type: (str, str) -> None
        """The open step is about to rename `old` to `new`, which is called
        before a file that stands at `new` is replaced."""
        if self._open is not None:
            old, new = os.path.abspath(old), os.path.abspath(new)
            self._open.moves.append((old, new))
            self._open.run_over[new] = read_bytes(new)

    def note(self, text):
        # type: (str) -> None
        """Something happened that cannot be undone. `text` is a full sentence
        saying so. Inside a step it is ignored: the step says what it can."""
        if self._open is None:
            self._push(_Note(text))
            self.on_change()

    # -------------------------------------------------------------- reading

    def _next(self, stack):
        for entry in reversed(stack):
            if isinstance(entry, Step):
                return entry.label
            return ""
        return None

    @property
    def undo_label(self):
        # type: () -> Optional[str]
        """What Ctrl+Z would undo; "" if it would only explain; None: nothing."""
        return self._next(self._undo)

    @property
    def redo_label(self):
        # type: () -> Optional[str]
        return self._next(self._redo)

    # --------------------------------------------------------- undo and redo

    def undo(self):
        # type: () -> Outcome
        if self.project.root() != self._root:
            self.reset()
        if not self._undo:
            return Outcome(False, "Nothing to undo.")
        entry = self._undo.pop()
        if isinstance(entry, _Note):
            self.on_change()
            return Outcome(False, entry.text + self._what_next())
        return self._go(entry, True)

    def redo(self):
        # type: () -> Outcome
        if self.project.root() != self._root:
            self.reset()
        if not self._redo:
            return Outcome(False, "Nothing to redo.")
        return self._go(self._redo.pop(), False)

    def _what_next(self):
        label = self.undo_label
        return " Ctrl+Z again undoes: {}.".format(label) if label else ""

    def _go(self, step, back):
        stack, other = (self._undo, self._redo) if back else (self._redo, self._undo)
        try:
            rows, records = _Change(self.project, step, back, self.busy).run()
        except Refused as e:
            word = "Not undone" if back else "Not redone"
            text = "{} ({}): {}.".format(word, step.label, e.reason)
            if e.later:
                stack.append(step)
            else:
                if not back:
                    del stack[:]            # what follows builds on this step
                text += self._what_next() if back else ""
            self.on_change()
            return Outcome(False, text, step)
        except OSError as e:
            stack.append(step)
            return Outcome(False, "Not {} ({}): {}".format(
                "undone" if back else "redone", step.label, e), step)
        other.append(step)
        step.key = None                     # later typing starts a step of its own
        self.on_change()
        return Outcome(True, "{}: {}. {}".format(
            "Undone" if back else "Redone", step.label,
            "Ctrl+Y brings it back." if back else "Ctrl+Z undoes it."), step, rows, records)


class _Change(object):
    """Applies one step backwards or forwards, after checking that nothing has
    changed in the meantime that it would run over."""

    def __init__(self, project, step, back, busy):
        self.project, self.step, self.back, self.busy = project, step, back, busy
        self._rollback = []

    def _turn(self, before, after):
        """(how it is expected to be now, how it shall become)"""
        return (after, before) if self.back else (before, after)

    def run(self):
        final = {}
        for name, key in _LISTS:
            final[name] = self._check_records(name, key)
        self._check_links(final)
        self._check_files()
        try:
            self._move_files()
            self._write_files()
        except OSError:
            for put_back in reversed(self._rollback):
                try:
                    put_back()
                except OSError:
                    pass
            raise
        for name, _key in _LISTS:
            for rid, (rec, before, after) in self.step.records.get(name, {}).items():
                expected, wanted = self._turn(before, after)
                if wanted is None:
                    continue
                built_since = expected is not None and name == "planned_calcs" and any(
                    getattr(rec, f, None) != expected.get(f) for f in _BUILT)
                put_state(rec, wanted)
                if built_since:
                    rec.exported = False    # the input on disk is for the other version
                if name == "molecules" and expected is not None and any(
                        expected.get(f) != wanted.get(f) for f in ("charge", "multiplicity")):
                    outdate_inputs(self.project, rec)
            if name in self.step.order:
                setattr(self.project, name, final[name])
        if self.step.recipe_dirs is not None:
            expected, wanted = self._turn(*self.step.recipe_dirs)
            if list(self.project.recipe_dirs or []) == expected:
                self.project.recipe_dirs = list(wanted)
        return self._touched(final)

    def _touched(self, final):
        rows, records = [], []
        for name, key in _LISTS:
            present = {id(r) for r in final[name]}
            for rid, (rec, _b, _a) in self.step.records.get(name, {}).items():
                if rid in present:
                    records.append(rec)
        shown = {"molecules": "molecules", "calculations": "planned_calcs"}.get(self.step.tab)
        for name, key in _LISTS:
            if name == shown:
                touched = self.step.records.get(name, {})
                rows = [getattr(r, key) for r in final[name] if id(r) in touched]
        return rows + [p for p in self.step.rows if os.path.exists(p)], records

    # ---------------------------------------------------------------- checks

    def _check_records(self, name, key):
        """The list as it will be. Raises Refused."""
        now = list(getattr(self.project, name))
        here = {id(r) for r in now}
        touched = self.step.records.get(name, {})
        drop, add = set(), set()
        for rid, (rec, before, after) in touched.items():
            expected, wanted = self._turn(before, after)
            if expected is None:
                if rid in here:
                    raise Refused("the list has changed since")
                add.add(rid)
                continue
            if rid not in here:
                raise Refused("{} is not in the list any more".format(_name(expected, key)))
            self._check_record(name, rec, expected, wanted, key)
            if wanted is None:
                drop.add(rid)
        if name in self.step.order:
            _expected, target = self._turn(*self.step.order[name])
            now = _reorder(now, [r for r in target if id(r) in here or id(r) in add], drop)
        seen = set()
        for r in now:
            state = self._wanted_state(name, r)
            if state[key] in seen:
                raise Refused("there is another {} '{}' now".format(
                    "molecule" if name == "molecules" else "calculation", state[key]))
            seen.add(state[key])
        return now

    def _wanted_state(self, name, rec):
        entry = self.step.records.get(name, {}).get(id(rec))
        if entry is not None:
            wanted = self._turn(entry[1], entry[2])[1]
            if wanted is not None:
                return wanted
        return vars(rec)

    def _check_record(self, name, rec, expected, wanted, key):
        current = vars(rec)
        if name == "planned_calcs":
            job = current.get("job_id")
            if job and (job != expected.get("job_id")
                        or wanted is not None and job != wanted.get("job_id")):
                raise Refused("the calculation of '{}' with '{}' has been {} since".format(
                    rec.molecule_filename, rec.recipe_name,
                    "run" if job == "local" else "submitted (job {})".format(job)))
            if job and wanted is None and self.back:
                raise Refused("the calculation of '{}' has a job ({})".format(
                    rec.molecule_filename, job))
        for f in set(current) | set(expected):
            if name == "planned_calcs" and f in _BUILT:
                continue
            if current.get(f) != expected.get(f):
                raise Refused("{} has been changed since".format(_name(current, key)))
        if name == "planned_calcs" or wanted is None or self.step.moves:
            why = self.busy(rec)
            if why:
                raise Refused(why, later=True)

    def _check_links(self, final):
        """No calculation may lose its molecule or the one it starts from, and no
        submitted one the name its files have."""
        def links(mols, calcs, state):
            names = {state("molecules", m)["filename"] for m in mols}
            ids = {state("planned_calcs", c)["id"] for c in calcs}
            lost = {}
            for c in calcs:
                s = state("planned_calcs", c)
                if s["molecule_filename"] not in names:
                    lost[id(c)] = "the calculation with '{}' needs the molecule '{}'".format(
                        s["recipe_name"], s["molecule_filename"])
                elif s.get("parent_id") and s["parent_id"] not in ids:
                    lost[id(c)] = "a calculation of '{}' starts from its geometry".format(
                        s["molecule_filename"])
            return lost
        was = links(self.project.molecules, self.project.planned_calcs,
                    lambda _n, r: vars(r))
        will = links(final["molecules"], final["planned_calcs"], self._wanted_state)
        for rid, why in will.items():
            if rid not in was:
                raise Refused(why)
        renamed = {}
        for rec, before, after in self.step.records.get("molecules", {}).values():
            if before and after and before["filename"] != after["filename"]:
                expected, _wanted = self._turn(before, after)
                renamed[expected["filename"]] = rec
        for c in final["planned_calcs"]:
            if c.job_id and c.molecule_filename in renamed:
                raise Refused("'{}' has submitted calculations, whose files carry its name"
                              .format(c.molecule_filename))

    def _check_files(self):
        moved_from = {self._turn(*pair)[0] for pair in self.step.moves}
        for old, new in self.step.moves:
            now, wanted = self._turn(old, new)
            if not os.path.isfile(now):
                raise Refused("{} is not there any more".format(_short(now)))
            if self.back and os.path.exists(wanted) and wanted not in moved_from:
                raise Refused("{} exists again".format(_short(wanted)))
        for path, (before, after, gone) in self.step.files.items():
            expected, wanted = self._turn(before, after)
            if wanted is None and not gone:
                continue                    # the file stays, nothing to run over
            now = read_bytes(path)
            if expected is None:
                # Undone before, so the file may still be there as it was made.
                fine = now is None or _same_content(path, now, wanted)
            elif now is None:
                fine = True                 # there is nothing to run over
            else:
                fine = _same_content(path, now, expected)
            if not fine:
                raise Refused("{} has been changed since".format(_short(path)))

    # ----------------------------------------------------------------- files

    def _move_files(self):
        if not self.step.moves:
            return
        tag = ".undo-{}.tmp".format(uuid.uuid4().hex[:8])
        pairs = [self._turn(old, new) for old, new in self.step.moves]

        def rename(a, b):
            os.replace(a, b)
            self._rollback.append(lambda: os.replace(b, a))
        for now, _wanted in pairs:          # first aside, so that names can be swapped
            rename(now, now + tag)
        for now, wanted in pairs:
            rename(now + tag, wanted)
        if self.back:
            for path, data in self.step.run_over.items():
                if not os.path.exists(path):
                    _write_bytes(path, data)

    def _write_files(self):
        for path, (before, after, gone) in self.step.files.items():
            _expected, wanted = self._turn(before, after)
            now = read_bytes(path)
            if wanted is None:
                if gone and now is not None:
                    os.remove(path)
                    self._rollback.append(lambda p=path, d=now: _write_bytes(p, d))
            elif now != wanted:
                _write_bytes(path, wanted)
                if now is not None:
                    self._rollback.append(lambda p=path, d=now: _write_bytes(p, d))


def _reorder(now, target, drop):
    # type: (list, list, set) -> list
    """`target` in its order, and everything else that is in the list now right
    behind the row it stands behind now."""
    known = {id(r) for r in target}
    out, behind, last = [], {}, None
    for r in now:
        if id(r) in known:
            last = id(r)
        elif id(r) not in drop:
            behind.setdefault(last, []).append(r)
    out.extend(behind.get(None, []))
    for r in target:
        out.append(r)
        out.extend(behind.get(id(r), []))
    return out


def _name(state, key):
    if key == "filename":
        return "'{}'".format(state.get("filename"))
    return "the calculation of '{}' with '{}'".format(
        state.get("molecule_filename"), state.get("recipe_name"))


def _short(path):
    return os.path.join(os.path.basename(os.path.dirname(path)), os.path.basename(path))
