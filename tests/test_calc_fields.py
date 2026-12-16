"""Editing one or several calculations at a time (core/calc_fields.py)."""

from orca_workbench.core import calc_fields as F
from orca_workbench.core.project import PlannedCalc


def calc(i, mol, recipe, cat="gen", parent=None, **kw):
    return PlannedCalc(id=i, molecule_filename=mol, recipe_name=recipe, category=cat,
                       parent_id=parent, geometry_source="parent:" + parent if parent else
                       "initial", **kw)


def kind_of(c):
    return c.recipe_name.split("-")[0].upper()


def test_common_and_left_out():
    assert F.common(["a", "a"]) == "a" and F.common(["a", None]) is F.DIFFERS
    assert F.left_out_text([], 3) == ""
    assert F.left_out_text(["finished"], 1) == "This one is finished, so it cannot be changed."
    assert F.left_out_text(["finished", "running", "finished"], 5) == \
        "Changes go to 2 of the 5 selected. Left out: 2 finished and 1 running."
    assert F.left_out_text(["finished"], 5) == \
        "Changes go to 4 of the 5 selected. Left out: 1 finished."
    assert F.left_out_text(["finished"] * 2, 2) == "None of these can be changed: 2 finished."


def test_sources_of_one_calculation():
    every = [calc("f", "a", "freq"), calc("o", "a", "opt"), calc("o2", "a", "opt", "x"),
             calc("n", "a", "nmr", parent="f"), calc("b", "b", "opt")]
    options = F.source_options(every[:1], every, kind_of)
    # not itself, not what follows it, no other molecule; optimisations first
    assert [t for t, _m in options] == ["OPT  opt  (gen)", "OPT  opt  (x)"]
    assert F.chosen_option(options, {"f": "o2"}) == "OPT  opt  (x)"
    assert F.chosen_option(options, {"f": None}) == ""
    assert F.chosen_option(options, {"f": "gone"}) is F.DIFFERS


def test_sources_of_several_prefer_their_own_category():
    every = [calc("o1", "a", "opt", "x"), calc("o2", "a", "opt"), calc("o3", "b", "opt"),
             calc("f1", "a", "freq"), calc("f2", "b", "freq"), calc("f3", "c", "freq")]
    options = F.source_options(every[3:], every, kind_of)
    assert options == [("OPT  opt  (for 2 of 3)", {"f1": "o2", "f2": "o3"})]
    assert F.chosen_option(options, {"f1": "o2", "f2": "o3"}) == options[0][0]
    assert F.chosen_option(options, {"f1": "o1", "f2": "o3"}) is F.DIFFERS


def test_a_condition_counts_as_a_link():
    """Else a calculation could wait for one that waits for it."""
    f = calc("f", "a", "freq")
    n = calc("n", "a", "nmr", gate={"source": "f", "predicate": "terminated_ok"})
    assert F.followers(f, [f, n]) == {"n"}
    assert F.source_options([f], [f, n], kind_of) == []


def test_geometry_source():
    c = calc("f", "a", "freq", parent="o", orbital_source="parent:o")
    F.set_geometry(c, "parent", "o2")
    assert (c.parent_id, c.geometry_source, c.orbital_source) == ("o2", "parent:o2", "parent:o2")
    F.set_geometry(c, "file", path="x.xyz")
    assert (c.parent_id, c.geometry_source, c.orbital_source) == (None, "file:x.xyz", None)
    assert F.geometry_mode(c) == "file"
    c.parent_id = "o"               # a restart from a file that still waits for its OPT
    F.set_geometry(c, "file", path="y.xyz")
    assert c.parent_id == "o"
    F.set_geometry(c, "initial")
    assert F.geometry_mode(c) == "initial"


def test_which_calculation_a_condition_asks_about():
    options = [("OPT  opt  (gen)", {"n": "o"}), ("FREQ  freq  (gen)", {"n": "f"})]
    assert F.option_for_condition(options, "no_imaginary_freqs", {"n": "o"}).startswith("FREQ")
    assert F.option_for_condition(options, "terminated_ok", {"n": "o"}).startswith("OPT")
    assert F.option_for_condition([], "terminated_ok", {"n": None}) is None
