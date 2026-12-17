"""The commands of a macro, the comparison of copy and project, and the process of its own."""

import json
import os

import pytest

from orca_workbench.core import coords, inputs, macro, macro_run
from orca_workbench.core.macro_changes import Changes, NotAllowed
from orca_workbench.core.project import Molecule, PlannedCalc, Project, save_project

WATER = [("O", 0.0, 0.0, 0.0), ("H", 0.96, 0.0, 0.0), ("H", -0.24, 0.93, 0.0)]
OH = WATER[:2]
PEROXIDE = [("H", 0.0, 0.9, 0.2), ("O", 0.0, 0.0, 0.0), ("O", 1.45, 0.0, 0.0),
            ("H", 1.45, 0.3, 0.9)]

RECIPES = [inputs.Recipe(n, t, m, "! HF STO-3G {}\n\n!!##COORDS_SEC##!!\n".format(k))
           for n, t, m, k in (("OPT a", "OPT", "a", "Opt"), ("OPT b", "OPT", "b", "Opt"),
                              ("OPT a again", "OPT", "a", "Opt"),
                              ("FREQ a", "FREQ", "a", "Freq"), ("SP a", "SP", "a", ""))]


class World(object):
    def __init__(self, folder):
        self.folder = folder
        self.project = Project(path=os.path.join(folder, "p.orcast"))
        self.states = {}

    def xyz(self, name, atoms, comment=None):
        path = os.path.join(self.folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{}\n{}\n".format(len(atoms), comment if isinstance(comment, str) else
                                      json.dumps(comment) if comment else ""))
            f.writelines("{} {} {} {}\n".format(*a) for a in atoms)
        return path

    def molecule(self, name, atoms=WATER, **kw):
        self.xyz("XYZ_INI/{}.xyz".format(name), atoms)
        m = Molecule(name=name, filename=name, generated=True, gen_status="ok",
                     xyz_path="XYZ_INI/{}.xyz".format(name), **kw)
        self.project.molecules.append(m)
        return m

    def calc(self, cid, mol, recipe, state="planned", **kw):
        c = PlannedCalc(id=cid, molecule_filename=mol, recipe_name=recipe, **kw)
        self.project.planned_calcs.append(c)
        if state != "planned":
            self.states[cid] = state
            c.exported = True
            c.job_id = None if state == "built" else "7"
        return c

    def run(self, source, apply=False):
        """Run it on a copy, as macro_run does. `self.changes`, or `self.error`."""
        copy = Project.from_dict(json.loads(macro_run.fingerprint(self.project)),
                                 path=self.project.path)
        s = macro.Session(copy, RECIPES, self.states, self.folder)
        back = macro.run(source, os.path.join(self.folder, "m.py"), s)
        self.output, self.error, self.notes = back["output"], back["error"], s.notes()
        self.changes = None if self.error else Changes(
            self.project, copy, s.files, {r.name: r.calctype for r in RECIPES}.get)
        if apply:
            assert not self.error, self.error
            self.changes.write_files(self.folder)
            self.changes.put_into(self.project)
        return self.changes

    def fails(self, source, line=None):
        before = macro_run.fingerprint(self.project)
        assert self.run(source) is None
        assert macro_run.fingerprint(self.project) == before
        if line:
            assert self.error["line"] == line
        return self.error["text"]


@pytest.fixture
def w(tmp_path):
    return World(str(tmp_path))


# ---------------------------------------------------------------------- molecules

def test_molecules_from_files(w):
    w.xyz("in/oh.xyz", OH, {"charge": -1, "multiplicity": 1, "comment": "base"})
    w.xyz("in/w.xyz", WATER, "from somewhere")
    w.xyz("in/says.xyz", OH, "charge=-1 from MoloM")
    w.run('''
a = project.add_molecule("in/oh.xyz")
b = project.add_molecule("in/w.xyz", charge=1, comment="cation", name="water cation")
c = project.add_molecule("in/w.xyz")
d = project.add_molecule("in/says.xyz")
print(a.name, a.charge, a.multiplicity, a.comment, len(a.atoms), a.atoms[0][0])
print(b.name, b.charge, b.multiplicity, b.comment, b.locked)
print(c.charge, d.charge, [m.name for m in project.molecules])
''', apply=True)
    assert w.output.splitlines() == [
        "oh -1 1 base 2 O", "water_cation 1 2 cation False",
        "None -1 ['oh', 'water_cation', 'w', 'says']"]
    assert w.changes.headline() == "4 molecules added, nothing existing changed"
    assert w.changes.rows()[:3] == [
        ("new molecule", "oh", "charge -1, multiplicity 1, 2 atoms"),
        ("new molecule", "water_cation", "charge 1, multiplicity 2, 3 atoms"),
        ("new molecule", "w", "charge not known, 3 atoms")]
    assert any("No charge is known for w." in n for n in w.notes)
    assert any("The charge -1 of says was read from the text" in n for n in w.notes)
    m = w.project.molecule_by_filename("w")
    assert m.charge_unknown and m.coords_locked
    atoms, meta = coords.read_xyz(os.path.join(w.folder, m.xyz_path))
    assert len(atoms) == 3 and "charge" not in meta and meta["file_comment"] == "from somewhere"


def test_the_same_molecule_is_not_added_twice(w):
    w.xyz("a.xyz", WATER)
    w.run('project.add_molecule("a.xyz", charge=0)', apply=True)
    assert w.run('print(project.add_molecule("a.xyz", charge=0).name)').empty
    assert w.output == "a\n" and w.notes == [
        "Not added, because it is there already: 1 molecule."]
    assert "with charge 0. Give this one another name" in w.fails(
        'project.add_molecule("a.xyz", charge=2)')
    assert "with multiplicity 1" in w.fails('project.add_molecule("a.xyz", multiplicity=3)')
    w.xyz("in/A.xyz", PEROXIDE)
    assert "would be the same file on Windows" in w.fails('project.add_molecule("in/A.xyz")')
    w.run('print(project.add_molecule("in/A.xyz", name="..").name)')
    assert w.output == "mol\n"
    w.xyz("a.xyz", PEROXIDE)
    assert "already a molecule a, with another geometry" in w.fails(
        'project.add_molecule("a.xyz")')


def test_a_charge_for_one_that_had_none(w):
    w.molecule("a", charge_unknown=True)
    w.calc("c", "a", "OPT a", "built")
    c = w.run('project.add_molecule("XYZ_INI/a.xyz", charge=2)')
    assert c.rows() == [("changed molecule", "a", "charge: not known -> 2"),
                        ("build again", "a",
                         "OPT a (gen): its input was built with the old charge")]
    assert c.headline() == "Nothing added, 1 molecule changed, 1 calculation to be built again"


def test_changing_molecules(w):
    w.molecule("a")
    w.molecule("b", locked=True)
    w.run('''
for m in project.molecules:
    print(m.change(charge=1, comment="ion"))
''', apply=True)
    a, b = w.project.molecules
    assert w.output == "True\nFalse\n" and w.notes == ["Not changed, because it is locked: b."]
    assert (a.charge, a.multiplicity, a.comment) == (1, 2, "ion") and b.charge == 0
    assert w.changes.rows() == [("changed molecule", "a",
                                 "charge: 0 -> 1; comment: none -> ion; multiplicity: 1 -> 2")]
    assert "11 electrons" not in w.fails('project.molecule("a").change(multiplicity=1)')
    assert "Multiplicity 1 is not possible for a with charge 1: 9 electrons need an even one." \
        == w.error["text"]


def test_files_that_do_not_do(w):
    w.xyz("water_neutral.xyz", WATER)
    w.xyz("two.xyz", WATER)
    with open(os.path.join(w.folder, "two.xyz"), "a") as f:
        f.write("2\n\nO 0 0 0\nH 1 0 0\n")
    with open(os.path.join(w.folder, "list.smi"), "w") as f:
        f.write("O water\n")
    assert "Did you mean water_neutral.xyz?" in w.fails(
        'project.add_molecule("water-neutral.xyz")')
    assert "There is no folder" in w.fails('project.add_molecule("no/where.xyz")')
    assert "holds 2 structures. Say which one: structure=0 to 1" in w.fails(
        'project.add_molecule("two.xyz")')
    assert "there is no structure 2" in w.fails('project.add_molecule("two.xyz", structure=2)')
    assert "holds SMILES" in w.fails('project.add_molecule("list.smi")')
    assert "must be a whole number, not '-3'" in w.fails(
        'project.add_molecule("water_neutral.xyz", charge="-3")')
    w.run('print(project.add_molecule("two.xyz", structure=-1, charge=-1).name)')
    assert w.output == "two_conf1\n"


# -------------------------------------------------------------------- calculations

def test_calculations_and_what_follows(w):
    w.molecule("a", PEROXIDE)
    c = w.run('''
mol = project.molecule("a")
opt = mol.add_calc("OPT a", category="x", constraints=[("D", 0, 1, 2, 3, 90), ("B", 1, 2)],
                   keywords="UseSym")
freq = opt.derive("FREQ a", orbitals=True)
sp = opt.derive("SP a", category="y", condition=("no_imaginary_freqs", freq))
scan = mol.add_calc("OPT b", scans=[("B", 1, 2, "current", "current + 0.5", 6)])
print(opt.type, opt.category, opt.state, opt.constraints, opt.keywords, opt.starts_from)
print(freq.starts_from == opt, freq.category, freq.orbitals, freq.folder)
print(sp.condition[0], sp.condition[1] == freq, scan.scans)
print(len(mol.calculations), len(project.calculations), freq)
''', apply=True)
    assert w.output.splitlines() == [
        "OPT x planned [('D', 0, 1, 2, 3, 90.0), ('B', 1, 2)] UseSym None",
        "True x True calcs/a/x/FREQ/a",
        "no_imaginary_freqs True [('B', 1, 2, 'current', 'current + 0.5', 6)]",
        '4 4 <calculation "FREQ a" of a (x)>']
    opt, freq, sp, scan = w.project.planned_calcs
    assert opt.geom_spec == {"constraints": [
        {"type": "D", "atoms": [0, 1, 2, 3], "value": 90.0}, {"type": "B", "atoms": [1, 2]}],
        "scans": []}
    assert freq.orbital_source == freq.geometry_source == "parent:" + opt.id
    assert sp.gate == {"source": freq.id, "predicate": "no_imaginary_freqs"}
    assert [r[0] for r in c.rows()] == ["new OPT", "new FREQ", "new SP", "new OPT"]
    assert c.rows()[0][2] == "OPT a, category x; D 0 1 2 3 = 90, B 1 2 held; UseSym"
    assert c.rows()[1][2] == "FREQ a, category x; starts from its OPT with its orbitals"
    assert "only if its FREQ: No imaginary" in c.rows()[2][2]


def test_run_twice(w):
    w.xyz("a.xyz", PEROXIDE)
    source = '''
mol = project.add_molecule("a.xyz", charge=0)
opt = mol.add_calc("OPT a", constraints=[("B", 1, 2, 1.5)], keywords="UseSym")
opt.derive("FREQ a")
'''
    w.run(source, apply=True)
    for c, state in zip(w.project.planned_calcs, ("finished", "running")):
        c.job_id, w.states[c.id] = "1", state
    assert w.run(source).empty and w.changes.headline() == "Nothing would change"
    assert w.notes == ["Not added, because they are there already: 1 molecule and 2 "
                       "calculations."]
    text = w.fails(source.replace("1.5", "1.6"), line=3)
    assert "is there already, with other constraints. Give the new one another category." in text
    w.states.clear()
    for c in w.project.planned_calcs:
        c.job_id = None
    text = w.fails(source.replace("UseSym", "NoUseSym"), line=3)
    assert "with other keywords. Use .change(...) to change it, or give" in text
    assert "with another start: the molecule" in w.fails(
        'm = project.molecule("a")\nm.add_calc("OPT a")\n'
        'o = m.add_calc("OPT b")\no.derive("OPT a", category="gen")', line=4)
    assert "another recipe" in w.fails('project.molecule("a").add_calc("OPT a again")')
    # what the macro does not mention is not compared
    assert w.run('project.molecule("a").add_calc("OPT a")').empty


def test_finished_and_running_ones_are_not_changed(w):
    w.molecule("a", PEROXIDE)
    for i, state in enumerate(("planned", "built", "running", "finished", "failed", "stopped")):
        w.calc(state, "a", "OPT a", state, category="c%d" % i)
    c = w.run('''
for calc in project.calculations:
    if not calc.change(keywords="UseSym", constraints=("B", 1, 2)):
        print(calc.state)
''', apply=True)
    assert w.output == "running\nfinished\n"
    assert c.headline() == "Nothing added, 4 calculations changed"
    assert w.notes == [
        'Not changed, because it is queued or running: "OPT a" of a (c2).',
        'Not changed, because it is finished: "OPT a" of a (c3).']
    assert [c.extra_keywords for c in w.project.planned_calcs] == \
        ["UseSym", "UseSym", None, None, "UseSym", "UseSym"]
    assert [c.exported for c in w.project.planned_calcs] == [False, False] + [True] * 4
    assert c.rows()[0] == ("changed calculation", "a",
                           "OPT a (c0): keywords: none -> UseSym; constraints: none -> B 1 2 held")


def test_changing_the_rest(w):
    w.molecule("a", PEROXIDE)
    w.calc("o", "a", "OPT a", geom_spec={"constraints": [{"type": "C", "atoms": [0, 1]}]})
    w.calc("f", "a", "FREQ a", geometry_source="parent:o", parent_id="o")
    w.run('''
o, f = project.calculations
o.change(recipe="OPT b", category="new", constraints=None)
f.change(orbitals=True, condition=("terminated_ok", o))
''', apply=True)
    o, f = w.project.planned_calcs
    assert (o.recipe_name, o.category, o.geom_spec) == ("OPT b", "new", None)
    assert f.orbital_source == "parent:o" and f.gate["source"] == "o"
    assert "start from" in w.fails('project.calculations[0].change(orbitals=True)')
    assert "Constraints and scans need an optimisation" in w.fails(
        'project.calculations[0].change(constraints=[("C", 0)], recipe="SP a")')
    assert "cannot wait for" in w.fails(
        'o, f = project.calculations\no.change(condition=("terminated_ok", f))')
    assert "would share its folder" in w.fails('''
o, f = project.calculations
o.derive("OPT a", category="z")
o.change(recipe="OPT a", category="z")''', line=4)


@pytest.mark.parametrize("source, text", [
    ('project.recipe("OPT c")', 'There is no recipe "OPT c". Did you mean "OPT'),
    ('project.recipe("wB97M-V")', 'There is no recipe "wB97M-V". There are 5: "OPT a", "OPT b"'),
    ('project.molecule("aa")', 'There is no molecule "aa". There are 2: "a", "b".'),
    ('m.add_calc("OPT a", constraints=[("B", 0, 9)])',
     "Constraint 1: atom index 9 is out of range (0..3). Atom numbers start at 0"),
    ('m.add_calc("OPT a", constraints=[("X", 0, 9)])', "is no constraint. Write it like"),
    ('m.add_calc("OPT a", constraints=[("B", 1, 2), ("B", 2, 1, 1.5)])',
     "this bond is held already, at another value"),
    ('m.add_calc("OPT a", constraints=[("D", 0, 1, 2)])', "D needs 4 atoms"),
    ('m.add_calc("OPT a", constraints=[("B", 0, 1.0)])', "must be a whole number, not 1.0"),
    ('m.add_calc("OPT a", constraints=[("B", 0, 1, "two")])', "cannot evaluate 'two'"),
    ('m.add_calc("OPT a", scans=[("B", 0, 1, 2)])', "is no scan. Write it like"),
    ('m.add_calc("OPT a", condition="terminated_ok")', "is no condition. Write it like"),
    ('m.add_calc("SP a", constraints=[("B", 0, 1)])', 'but "SP a" is of the type SP'),
    ('m.charge = 3', "charge cannot be set like this. Write .change(charge=...)."),
    ('m.add_calc("OPT a").state = "x"', "state cannot be set like this"),
    ('project.folder = "x"', "folder cannot be set"),
    ('m.add_calc("OPT a", constraint=[])', "unexpected keyword argument 'constraint'"),
    ('nix', "NameError: name 'nix' is not defined"),
])
def test_errors_say_what_to_do(w, source, text):
    w.molecule("a", PEROXIDE)
    w.molecule("b")
    assert text in w.fails('m = project.molecule("a")\n\n' + source, line=3)
    assert w.error["code"] == source


def test_a_constraint_given_twice_is_one(w):
    w.molecule("a", PEROXIDE)
    add = 'm = project.molecule("a")\no = m.add_calc("OPT a")\n' \
          'o.change(constraints=o.constraints + [("B", 1, 2, 1.5)])'
    w.run(add, apply=True)
    assert w.run(add).empty


def test_where_an_error_is(w):
    w.molecule("a")
    w.fails('def f():\n    project.recipe("x")\n\nf()', line=2)
    w.fails('print(1)\nfor x in (1, 2)\n    pass', line=2)
    assert "This is no valid Python" in w.error["text"] and w.output == ""
    w.fails('print("so far")\nimport sys\nsys.exit("not like this")', line=3)
    assert "The macro stopped itself: not like this" in w.error["text"]
    assert w.output == "so far\n"
    assert w.run('raise SystemExit').empty


def test_no_geometry_no_atom_numbers(w):
    w.project.molecules.append(Molecule(name="s", filename="s", smiles="O"))
    w.run('project.molecule("s").add_calc("OPT a")')
    assert len(w.changes.new_calcs) == 1
    assert "Press Generate XYZ" in w.fails(
        'project.molecule("s").add_calc("OPT a", constraints=[("B", 0, 1)])')


# ----------------------------------------------------- what may be taken over

def test_only_what_macros_are_for_is_taken_over(w):
    w.molecule("a")
    w.calc("c", "a", "OPT a")
    copy = 'p = project._session.project\n'
    for source in ('p.molecules.pop()', 'p.planned_calcs[0].job_id = "9"',
                   'p.planned_calcs[0].exported = True', 'p.molecules[0].filename = "b"',
                   'p.molecules[0].xyz_path = "../x"', 'p.molecules *= 2'):
        with pytest.raises(NotAllowed):
            w.run(copy + source)
    with pytest.raises(NotAllowed):
        w.run('project._session.files["../x.xyz"] = b""')


# --------------------------------------------------------- the process of its own

def _run(w, source, stop=False):
    path = os.path.join(w.folder, "macros", "m.py")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    run = macro_run.Run(source, path, w.project, RECIPES, w.states)
    if stop:
        assert run.poll() is None
        run.stop()
    return run.wait()


def test_in_a_process_of_its_own(w):
    w.xyz("macros/a.xyz", PEROXIDE)
    w.xyz("macros/inputs.py", OH)       # no module of the program is replaced by it
    with open(os.path.join(w.folder, "macros", "helper.py"), "w") as f:
        f.write("ANGLE = 111\n")
    save_project(w.project)
    r = _run(w, 'import os, helper\nprint(os.path.basename(os.getcwd()), helper.ANGLE, "\u00e4")\n'
                'project.add_molecule("a.xyz", charge=0).add_calc("OPT a")\n')
    assert r.error is None and r.output == "macros 111 \u00e4\n"
    assert r.changes.headline() == "1 molecule and 1 calculation added, nothing existing changed"
    assert not w.project.molecules and not os.path.exists(os.path.join(w.folder, "XYZ_INI"))
    r.changes.write_files(w.folder)
    r.changes.put_into(w.project)
    assert len(coords.read_xyz(os.path.join(w.folder, "XYZ_INI", "a.xyz"))[0]) == 4


def test_errors_stops_and_crashes_of_the_process(w):
    r = _run(w, 'print("x")\nproject.recipe("OPT c")')
    assert r.changes is None and r.output == "x\n"
    assert r.message().startswith('Line 2: There is no recipe "OPT c".')
    assert r.message().endswith('\n    project.recipe("OPT c")')
    r = _run(w, 'while True:\n    pass', stop=True)
    assert r.message() == "The macro was stopped."
    r = _run(w, 'import os\nos._exit(3)')
    assert "ended without an answer (exit code 3)" in r.message()
    r = _run(w, 'project._session.project.molecules.append(project._session.project)')
    assert r.changes is None and r.error


def test_reading_a_macro_file(tmp_path):
    p = tmp_path / "m.py"
    p.write_bytes("\ufeffprint('\u00e4')\n".encode("utf-8"))
    assert macro_run.read_source(str(p)) == "print('\u00e4')\n"
    p.write_bytes(b"print('\xe4')\n")
    with pytest.raises(ValueError, match="m.py could not be read"):
        macro_run.read_source(str(p))
    with pytest.raises(ValueError):
        macro_run.read_source(str(tmp_path / "no.py"))
