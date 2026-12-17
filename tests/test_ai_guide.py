"""Every example and command in the guide for AI agents is run here, so that the guide
cannot go out of date. Likewise the example macro and the project summary."""

import inspect
import json
import os
import re
import shlex
import subprocess
import sys

import pytest

import orca_workbench
from orca_workbench.core import coords, inputs, macro, project_summary, rowcopy, workflow
from orca_workbench.core.project import save_project
from orca_workbench.core.macro_run import example
from test_macro import PEROXIDE, World

GUIDE = project_summary.ai_guide()
BLOCKS = [(kind, re.sub(r"(?m)^   ", "", text) if text.startswith("   ") else text)
          for kind, text in re.findall(r"(?ms)^ *```(\w+)\n(.*?)^ *```$", GUIDE)]
FORMATE = [("O", -1.0888, -0.6536, -0.0191), ("C", 0.0023, -0.0244, 0.0),
           ("O", 1.1931, -0.4349, 0.0187), ("H", -0.1067, 1.1128, 0.0005)]
PACKAGED = inputs.load_recipes_from_dir(
    os.path.join(os.path.dirname(orca_workbench.__file__), "data", "recipes"))


def blocks(kind):
    return [text for k, text in BLOCKS if k == kind]


@pytest.fixture
def w(tmp_path, monkeypatch):
    """A folder with the files of the guide, and the recipes of the program."""
    import test_macro
    monkeypatch.setattr(test_macro, "RECIPES", PACKAGED)
    world = World(str(tmp_path))
    (tmp_path / "formic_acid.xyz").write_text(blocks("xyz")[0])
    world.xyz("formate.xyz", FORMATE)
    return world


def test_length_and_characters():
    assert GUIDE.count("\n") <= 250
    GUIDE.encode("ascii")
    assert [k for k, _t in BLOCKS] == ["console", "text", "xyz"] + ["python"] * 5 + ["text"]


def test_the_xyz(w):
    atoms, meta = coords.read_xyz(os.path.join(w.folder, "formic_acid.xyz"))
    assert len(atoms) == 5 and (meta["charge"], meta["multiplicity"]) == (0, 1)


def test_the_complete_macro(w):
    c = w.run(blocks("python")[0], apply=True)
    assert "This adds 2 molecules and 6 calculations" in GUIDE
    assert c.headline() == "2 molecules and 6 calculations added, nothing existing changed"
    assert w.output == "formic_acid 5 atoms\nformate 4 atoms\n" and not w.notes
    assert [m.charge for m in w.project.molecules] == [0, -1]
    assert w.run(blocks("python")[0]).empty
    used = {inputs.Recipe.to_dict(r)["name"]: r for r in PACKAGED}
    opt, freq = used["DEFAULT OPT (B3LYP)"], used["DEFAULT FREQ (B3LYP)"]
    assert opt.method_label == freq.method_label        # the guide says: in pairs


def test_constraints_lookups_and_changes(w):
    w.run(blocks("python")[1], apply=True)
    fixed, scan, stretch = w.project.planned_calcs
    assert [c["type"] for c in fixed.geom_spec["constraints"]] == ["B", "A", "D", "C"]
    assert scan.geom_spec["scans"][0]["steps"] == 13
    assert stretch.geom_spec["scans"][0]["end"] == "current + 0.5"
    assert w.run(blocks("python")[3]).empty
    assert w.output.splitlines()[0].startswith("formic_acid 0 1 ['DEFAULT OPT (B3LYP)'")
    assert w.output.splitlines()[1].startswith("0 O -0.4685")
    c = w.run(blocks("python")[4])
    assert c.headline() == "Nothing added, 1 calculation changed"
    assert "-> B 2 4 held" in c.rows()[0][2] and "TightSCF" in c.rows()[0][2]
    w.run('opt = project.calculations[0]\n' + re.search(
        r"`(opt\.change\(constraints=opt.*?\))`\.", GUIDE).group(1))
    assert w.error is None and len(w.changes.rows()) == 1


def test_a_structure_from_a_scan(w):
    w.molecule("ion", FORMATE, charge=-1)
    w.calc("s", "ion", "DEFAULT OPT (B3LYP)", "finished", category="scan", geom_spec={"scans": [
        {"type": "B", "atoms": [1, 3], "start": 1.1, "end": 1.6, "steps": 6}]})
    folder = "calcs/ion/scan/OPT/B3LYP_def2-TZVPP"
    w.xyz(folder + "/ion.004.xyz", [(e, x, y, z + 1) for e, x, y, z in FORMATE],
          "Coordinates from ORCA-job ion E -189.1")
    c = w.run(blocks("python")[2], apply=True)
    assert w.error is None and not w.notes
    assert c.headline() == "1 molecule and 1 calculation added, nothing existing changed"
    new = w.project.molecules[1]
    assert (new.filename, new.charge, new.charge_unknown) == ("ion_point4", -1, False)
    assert w.run(blocks("python")[2]).empty


def test_the_recipe_to_paste():
    items, _where = rowcopy.split(rowcopy.from_text(blocks("text")[1]), "recipes")
    recipe = inputs.Recipe.from_dict(items[0])
    assert inputs.render_inp(recipe, FORMATE, -1, 1).startswith("! PBE0 D4 def2-SVP Opt")
    for part in recipe.path_parts():
        assert inputs.safe_path_component(part) == part
    assert inputs.COORDS_PLACEHOLDER in GUIDE


def test_the_folder_names(w):
    w.run(blocks("python")[0], apply=True)
    w.run("print(project.calculations[0].folder)")
    assert w.output == "calcs/formic_acid/free/OPT/B3LYP_def2-TZVPP\n"
    assert "calcs/MOLECULE/CATEGORY/TYPE/METHOD/" in blocks("text")[0]


def test_the_commands_for_the_terminal(w):
    """`orca-workbench ...` of the guide, run as it stands there."""
    w.project.path = None
    save_project(w.project, os.path.join(w.folder, "acids.orcast"))
    with open(os.path.join(w.folder, "add_acids.py"), "w") as f:
        f.write(blocks("python")[0])
    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(orca_workbench.__file__)),
               HOME=w.folder, USERPROFILE=w.folder)
    for line in blocks("console")[0].strip().splitlines():
        words = shlex.split(line)
        assert words[0] == "orca-workbench"
        out = subprocess.run([sys.executable, "-m", "orca_workbench"] + words[1:],
                             cwd=w.folder, env=env, capture_output=True, text=True)
        assert out.returncode == 0, out
        assert out.stdout.startswith("2 molecules and 6 calculations added"), out
    usage = subprocess.run([sys.executable, "-m", "orca_workbench", "--help"], env=env,
                           capture_output=True, text=True).stdout
    for flag in set(re.findall(r"--[a-z][a-z_-]+", GUIDE)):
        assert flag in usage, flag
    out = subprocess.run([sys.executable, "-m", "orca_workbench", "--ai-guide"], env=env,
                         capture_output=True, text=True).stdout
    assert out == GUIDE


def _public(cls):
    return {n for n in dir(cls) if not n.startswith("_")}


def test_every_command_is_in_the_guide_and_the_other_way_round():
    table = GUIDE[GUIDE.index("## All commands"):GUIDE.index("Rules, the same")]
    rows = dict(re.findall(r"(?m)^\| `?(project|molecule|calculation|recipe)`? \| (.*) \|$", table))
    commands = {}
    for owner, name, args in re.findall(
            r"`(project|molecule|calculation)\.(\w+)\(([^`]*)\)`", table):
        commands.setdefault(owner, {})[name] = args
    for owner, cls in (("project", macro.Project), ("molecule", macro.Molecule),
                       ("calculation", macro.Calculation), ("recipe", macro.Recipe)):
        listed = {re.match(r"\w+", a).group() for a in re.findall(r"`([^`]+)`", rows[owner])}
        assert listed | set(commands.get(owner, {})) == _public(cls), owner
        for name, args in commands.get(owner, {}).items():
            said = [a.strip() for a in args.split(",")]
            real = [p for p in inspect.signature(getattr(cls, name)).parameters if p != "self"]
            assert [a.split("=")[0] for a in said] == real, name
    for word in macro.STATES:
        assert "`{}`".format(word) in GUIDE
    assert set(re.findall(r'`"(\w+)"`', table)) - {"TightSCF"} == set(workflow.PREDICATES)


def test_the_example_macro(w):
    """It runs as it is, and with the example switched on."""
    assert w.run(example()).empty and w.output.startswith("Molecules: none\nRecipes: ")
    w.xyz("acid.xyz", PEROXIDE)
    w.xyz("base.xyz", FORMATE)
    w.run(re.sub(r"(?m)^# (?=( {4}|for |# ))", "", example()), apply=True)
    assert len(w.project.molecules) == 2 and len(w.project.planned_calcs) == 4


# ------------------------------------------------------------------- the summary

def test_summary(w):
    w.molecule("a", PEROXIDE, comment="made by somebody@example.org " + "x" * 100)
    w.molecule("b", charge_unknown=True, locked=True)
    w.calc("o", "a", "DEFAULT OPT (B3LYP)", "finished", category="x",
           geom_spec={"constraints": [{"type": "B", "atoms": [1, 2], "value": 1.0}]})
    w.calc("f", "a", "DEFAULT FREQ (B3LYP)", category="x", geometry_source="parent:o",
           parent_id="o", extra_keywords="TightSCF", gate={"source": "o",
                                                           "predicate": "terminated_ok"})
    text = project_summary.summary(w.project, PACKAGED, w.states, ["a"], 15, 3000)
    lines = text.splitlines()
    assert "Every job gets 15 cores and 3000 MB memory per core, whatever its recipe says." in lines
    assert any(ln.startswith("a | 0 | 1 | 4 (H2O2) | made by (address) xxx") and
               ln.endswith("xxx...") for ln in lines)
    assert "b | not known | 1 | 3 (H2O) | locked" in lines
    assert "## 2 calculations: 1 finished, 1 planned" in lines
    assert "a | DEFAULT OPT (B3LYP) | x | finished | the molecule | constraints " \
        "[('B', 1, 2, 1)]" in lines
    assert 'a | DEFAULT FREQ (B3LYP) | x | planned | DEFAULT OPT (B3LYP) (x) | keywords ' \
        '"TightSCF"; condition terminated_ok of DEFAULT OPT (B3LYP) (x)' in lines
    assert "DEFAULT OPT (B3LYP) | OPT | B3LYP_def2-TZVPP | 1" in lines
    assert "   1 O     0.0000    0.0000    0.0000  0 2" in lines
    assert "### b" not in text
    # its hints are macros that work
    for code in re.findall(r"in a macro: (.*)", text):
        assert w.run(code.replace("NAME", "a")) is not None, w.error


def test_summary_of_a_large_project(w):
    for i in range(200):
        w.molecule("m%03d" % i)
        w.calc("c%d" % i, "m%03d" % i, "DEFAULT OPT (B3LYP)")
    text = project_summary.summary(w.project, PACKAGED, {}, ["m%03d" % i for i in range(150, 199)])
    assert text.count("\n") < 700 and len(text) < 30000
    assert text.count("\n... and 140 more. All of them, in a macro: for ") == 2
    assert "m199 |" not in text and "m198 | 0" in text      # the selected ones are listed
    for code in re.findall(r"in a macro: (for .*)", text):
        assert w.run(code).empty and len(w.output.splitlines()) == 200


def test_summary_without_anything(w):
    text = project_summary.summary(w.project, [], {})
    assert "## 0 molecules" in text and "No molecule was selected." in text


def test_copied_from_the_menu(gui):
    from orca_workbench.core import config
    from test_windows import add_calc, add_molecule
    config.set_value("usermail", "somebody@example.org")
    config.set_value("default_cores", 12)
    add_molecule(gui, "000")
    add_molecule(gui, "001")
    add_calc(gui, "c", "001")
    gui.app.refresh_all_tabs()
    menu = gui.app.macro_menu
    labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
              if menu.type(i) == "command"]
    assert labels[-2:] == ["Copy project summary", "Copy guide for AI agents"]
    menu.on_copy_summary()
    assert "because no molecule is selected" in gui.app.status_var.get()
    gui.molecules.select_rows(["000"])
    menu.on_copy_summary()
    text = gui.app.root.clipboard_get()
    assert "### 000" in text and "gets 12 cores," in text and "example.org" not in text
    gui.app._select_tab("calculations_tab")
    gui.pump(lambda: gui.app.current_tab() == "calculations_tab")
    gui.calculations.select_rows(["c"])
    menu.on_copy_summary()
    assert "### 001" in gui.app.root.clipboard_get()
    assert gui.app.status_var.get() == "Copied the project summary, with the atoms of 001."
    menu.on_copy_guide()
    assert gui.app.root.clipboard_get() == GUIDE


def test_the_guide_comes_with_the_package():
    here = os.path.dirname(os.path.dirname(orca_workbench.__file__))
    with open(os.path.join(here, "pyproject.toml"), encoding="utf-8") as f:
        patterns = json.loads(re.search(r"(?m)^orca_workbench = (\[.*\])", f.read()).group(1))
    assert "data/*.md" in patterns and "data/*.txt" in patterns
