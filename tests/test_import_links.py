"""Import calcs keeps constraints, scans and the links between calculations (B4)."""

import os

import pytest

from orca_workbench.core import discovery, geomspec as G
from orca_workbench.core import inputs as inputs_mod
from orca_workbench.core.project import Project

from test_run_folders import put

HEAD = "# a recipe\n! HF STO-3G Opt\n"
TAIL = "\n%pal nprocs 2 end\n\n"
XYZ = "* xyz 0 1\n  O   0.00000000   0.00000000   0.10000000\n*\n"


@pytest.mark.parametrize("spec", [
    {"constraints": [{"type": "D", "atoms": [0, 1, 2, 3], "value": 0.0},
                     {"type": "A", "atoms": [0, 1, 2], "value": 125.0}], "scans": []},
    {"constraints": [{"type": "B", "atoms": [0, 1]},
                     {"type": "C", "atoms": [0, 1, 2, 3, 7]}], "scans": []},
    {"constraints": [{"type": "C", "atoms": [4]}],
     "scans": [{"type": "B", "atoms": [0, 1], "start": 1.5, "end": 3.0, "steps": 10},
               {"type": "D", "atoms": [0, 1, 2, 3], "start": -180.0, "end": 180.0, "steps": 13}]},
])
@pytest.mark.parametrize("own", ["", "%geom\n  MaxIter 200\nend\n"])
def test_round_trip(spec, own):
    plain = HEAD + own + TAIL + XYZ
    text = inputs_mod.add_geom_block(plain, G.build_geom_inner(spec))
    assert text != plain
    back, complete = G.read_spec(text)
    assert complete and back == spec
    assert G.without_spec(text) == plain


def test_other_ways_to_write_it():
    read = lambda body: G.read_spec("! Opt\n%GEOM {} end\n* xyz 0 1\n*\n".format(body))
    assert read("constraints {b 0 1 1.25 c} { D 3 2 1 0 C } end") == ({"constraints": [
        {"type": "B", "atoms": [0, 1], "value": 1.25},
        {"type": "D", "atoms": [3, 2, 1, 0]}], "scans": []}, True)
    assert read("scan\n a 0 1 2 = 90, 1.2e2, 4\n end")[0]["scans"] == [
        {"type": "A", "atoms": [0, 1, 2], "start": 90.0, "end": 120.0, "steps": 4}]
    # a comment is not a constraint
    assert read("constraints # { B 0 1 C }\n end") == (G.empty_spec(), True)
    assert G.read_spec("! Opt\n* xyz 0 1\n*\n") == (G.empty_spec(), True)
    # what a spec cannot hold is reported, not guessed
    for body in ("constraints { B 0 * C } end", "scan\n B 0 1 [1.0 1.2 1.5]\n end",
                 "constraints { B 0 1 1.2 C } { x } end"):
        assert read(body)[1] is False


def test_constraints_of_the_recipe_are_not_doubled():
    mine = {"constraints": [{"type": "B", "atoms": [0, 1]}, {"type": "B", "atoms": [2, 3]}],
            "scans": []}
    its = {"constraints": [{"type": "B", "atoms": [0, 1]}], "scans": []}
    assert G.minus(mine, its)["constraints"] == [{"type": "B", "atoms": [2, 3]}]
    assert G.minus(its, its) is None


def write(folder, mol, kind, keywords, coords, geom="", prov=""):
    """calcs/<mol>/config/<kind>/HF/<mol>.inp below `folder`, as the app builds it."""
    rundir = os.path.join(str(folder), "calcs", mol, "config", kind, "HF")
    text = "! HF STO-3G {}\n%pal nprocs 2 end\n\n{}\n".format(keywords, coords)
    text = inputs_mod.add_geom_block(text, geom)
    if prov:
        text = ("# >>> Orcastrator provenance (auto-generated) >>>\n# OWB molecule: {}\n"
                "# OWB geometry_source: {}\n# <<< Orcastrator provenance <<<\n\n").format(
                    mol, prov) + text
    put(rundir, mol + ".inp", text)


def import_all(folder, recipes=()):
    proj = Project(path=os.path.join(str(folder), "p.orcast"))
    s = discovery.import_dir(proj, str(folder), existing_recipes=list(recipes))
    by = {(c.molecule_filename, c.rundir.split("/")[-2]): c for c in proj.planned_calcs}
    return s, by


def angle(v):
    return G.build_geom_inner({"constraints": [{"type": "A", "atoms": [0, 1, 2], "value": v}]})


FAR = "* xyzfile 0 1 /work/someone/calcs/{0}/config/OPT/HF/{0}.xyz"


def test_import_keeps_constraints_and_links(tmp_path):
    for mol, v in (("a", 120), ("b", 130)):
        write(tmp_path, mol, "OPT", "Opt", XYZ, angle(v))
        write(tmp_path, mol, "FREQ", "Freq MOREAD\n" + '%moinp "/work/someone/calcs/{0}/config'
              '/OPT/HF/{0}.gbw"'.format(mol), FAR.format(mol))
    s, by = import_all(tmp_path)
    assert s["with_constraints"] == 2 and s["linked"] == 2 and not s["errors"]
    for mol, v in (("a", 120.0), ("b", 130.0)):
        opt, freq = by[mol, "OPT"], by[mol, "FREQ"]
        assert opt.geom_spec["constraints"] == [{"type": "A", "atoms": [0, 1, 2], "value": v}]
        assert freq.parent_id == opt.id and freq.geometry_source == "parent:" + opt.id
        assert freq.orbital_source == "parent:" + opt.id and freq.geom_spec is None
    # one recipe for both molecules, usable for others: nothing of one molecule in it
    assert len(s["new_recipes"]) == 2
    for r in s["new_recipes"].values():
        assert inputs_mod.COORDS_PLACEHOLDER in r.template
        for word in ("onstraints", "%geom", "moinp", "MOREAD", "/work/"):
            assert word not in r.template


def test_link_from_the_provenance_when_the_geometry_is_embedded(tmp_path):
    write(tmp_path, "a", "OPT", "Opt", XYZ, prov="initial")
    write(tmp_path, "a", "FREQ", "Freq", XYZ, prov="parent:0123456789ab")
    write(tmp_path, "b", "FREQ", "Freq", XYZ, prov="parent:0123456789ac")
    s, by = import_all(tmp_path)
    assert by["a", "FREQ"].parent_id == by["a", "OPT"].id
    # its OPT is not there: it stays with the geometry in the file, and that is said
    assert by["b", "FREQ"].parent_id is None
    assert by["b", "FREQ"].geometry_source.startswith("file:")
    assert s["linked"] == 1 and len(s["errors"]) == 1 and "calcs/b/" in s["errors"][0]


def test_own_keywords_and_constraints_next_to_a_known_recipe(tmp_path):
    recipe = inputs_mod.Recipe(
        name="MY OPT", calctype="OPT", method_label="HF", variant="",
        template="! HF STO-3G Opt\n%geom\n  Constraints\n    { B 0 1 C }\n  end\nend\n"
                 + inputs_mod.COORDS_PLACEHOLDER + "\n")
    inner = G.build_geom_inner({"constraints": [{"type": "B", "atoms": [0, 1]},
                                                {"type": "B", "atoms": [1, 2], "value": 1.5}]})
    write(tmp_path, "a", "OPT", "Opt UseSym", XYZ, inner)
    s, by = import_all(tmp_path, [recipe])
    c = by["a", "OPT"]
    assert c.recipe_name == "MY OPT" and c.extra_keywords == "UseSym"
    assert c.geom_spec["constraints"] == [{"type": "B", "atoms": [1, 2], "value": 1.5}]
    assert not s["new_recipes"]


def test_import_in_the_window_says_so_without_a_box(gui, tmp_path, monkeypatch):
    from orca_workbench.ui import calculations_tab as tab_mod
    write(tmp_path / "ext", "a", "OPT", "Opt", XYZ, angle(120))
    write(tmp_path / "ext", "a", "FREQ", "Freq", FAR.format("a"))
    monkeypatch.setattr(tab_mod.filedialog, "askdirectory", lambda **k: str(tmp_path / "ext"))
    tab = gui.calculations
    tab.on_import_calcs()
    text = tab.notices.text("import")
    assert "Imported 2 calculation(s) and 1 new molecule(s)" in text
    assert "1 have constraints" in text and "1 are linked" in text
    assert not gui.boxes.seen
    assert [tab.tree.item(i, "values")[3] for i in tab.tree.get_children("")].count("OPT a") == 1
    # The recipes made from the inputs belong to this project, not to the program.
    own = os.path.join(gui.project.root(), "recipes")
    assert len(os.listdir(own)) == 2 and "recipes" in gui.project.recipe_dirs
    gui.app.reload_recipes()
    for c in gui.project.planned_calcs:
        recipe = gui.app.get_recipe(c.recipe_name)
        assert os.path.dirname(recipe.source_path) == own


def test_recipes_beside_the_calculations_come_along(gui, tmp_path, monkeypatch):
    """They were known until the program was closed; then: "recipe missing"."""
    from orca_workbench.core.inputs import Recipe, save_recipe
    from orca_workbench.ui import calculations_tab as tab_mod
    write(tmp_path / "ext", "a", "OPT", "Opt", XYZ)
    folder = str(tmp_path / "ext" / "recipes")
    save_recipe(Recipe("THEIRS", "OPT", "HF", "! HF Opt\n\n!!##COORDS_SEC##!!\n"), folder)
    monkeypatch.setattr(tab_mod.filedialog, "askdirectory", lambda **k: str(tmp_path / "ext"))
    for _ in range(2):                                  # a second time changes nothing
        gui.calculations.on_import_calcs()
        own = os.path.join(gui.project.root(), "recipes")
        assert len(os.listdir(own)) == len(os.listdir(folder)) == 1
    assert "recipes" in gui.project.recipe_dirs
    gui.app.reload_recipes()                            # as when the project is opened
    assert gui.app.get_recipe("THEIRS") is not None
