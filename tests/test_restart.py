"""Restarting a stopped calculation from its .out (core.restart), the scan
table the plot reads (orca_parser.parse_relaxed_scan), and the restart history
in the project file. Offline: the outputs are written here, shaped like the
real xTB scan outputs of Zn_bc_Deacon (2026-12-14).

Run:  python -m pytest tests/test_restart.py -q
"""

from orca_workbench.core import orca_parser
from orca_workbench.core import restart as R
from orca_workbench.core.project import PlannedCalc, Project

BANNER = ("         *               RELAXED SURFACE SCAN STEP   {}               *\n"
          "         *                                                           *\n"
          "         *           {}  : {:.8f}           *\n"
          "         *************************************************************\n")
ANGLE = "Angle (  0,   1,   2)"


def geometry(shift=0.0):
    return ("---------------------------------\n"
            "CARTESIAN COORDINATES (ANGSTROEM)\n"
            "---------------------------------\n"
            "  Zn    {:.6f}    0.000000    0.000000\n"
            "  O      1.950000    0.000000    0.000000\n"
            "  C      2.600000    1.100000   -0.200000\n\n").format(shift)


def scan_out(steps, coord=ANGLE, cycles=3, tail=""):
    """steps: [(number, value, converged)]. Energy of step n's last cycle: -125 - n/1000."""
    text = "ORCA input echo\n" + geometry() + "\n"
    for n, value, converged in steps:
        text += BANNER.format(n, coord, value)
        for c in range(1, cycles + 1):
            text += "GEOMETRY OPTIMIZATION CYCLE   {}\n".format(c) + geometry(n + c / 10.0)
            text += "FINAL SINGLE POINT ENERGY      {:.12f}\n".format(-125.0 - n / 1000.0 - c / 1e6)
        if converged:
            text += "                    ***        THE OPTIMIZATION HAS CONVERGED     ***\n"
    return text + tail


SCAN = {"type": "A", "atoms": [0, 1, 2], "start": 115, "end": 160, "steps": 10}


def spec(*scans, **kw):
    return {"constraints": kw.get("constraints", []), "scans": list(scans)}


# ------------------------------------------------------------------ scans

def test_a_scan_cut_during_step_4_keeps_3_points_and_runs_7():
    text = scan_out([(1, 115, True), (2, 120, True), (3, 125, True), (4, 130, False)])
    plan = R.plan_restart(text, spec(SCAN))
    assert plan.kind == "scan"
    assert plan.kept == [(115.0, -125.001003), (120.0, -125.002003), (125.0, -125.003003)]
    (new,) = plan.scans
    assert (new["start"], new["end"], new["steps"]) == (130.0, 160.0, 7)
    assert new["atoms"] == [0, 1, 2] and new["type"] == "A"
    assert plan.atoms[0] == ("Zn", 4.3, 0.0, 0.0)          # step 4, cycle 3
    assert plan.lines[0].startswith("scan keeps 3 converged point(s) and runs steps 4-10 "
                                    "(130 to 160, 7 points) from the last complete geometry")


def test_a_scan_cut_right_after_a_step_converged_goes_on_with_the_next():
    text = scan_out([(1, 115, True), (2, 120, True)])
    plan = R.plan_restart(text, spec(SCAN))
    assert len(plan.kept) == 2
    assert (plan.scans[0]["start"], plan.scans[0]["steps"]) == (125.0, 8)


def test_one_point_left_becomes_a_constrained_optimisation():
    steps = [(n, 115 + 5 * (n - 1), True) for n in range(1, 10)]
    plan = R.plan_restart(scan_out(steps), spec(SCAN, constraints=[{"type": "B", "atoms": [0, 1]}]))
    assert plan.kind == "scan" and plan.scans == []
    assert plan.constraints == [{"type": "B", "atoms": [0, 1]},
                                {"type": "A", "atoms": [0, 1, 2], "value": 160.0}]
    assert "the last point, 160, as a constrained optimisation" in plan.lines[0]


def test_a_finished_scan_has_nothing_to_restart():
    steps = [(n, 115 + 5 * (n - 1), True) for n in range(1, 11)]
    plan = R.plan_restart(scan_out(steps), spec(SCAN))
    assert plan.kind == "skip" and "all 10 scan points converged" in plan.reason


def test_a_scan_that_does_not_match_the_settings_is_refused():
    text = scan_out([(1, 115, True), (2, 125, False)])      # settings say 120
    plan = R.plan_restart(text, spec(SCAN))
    assert plan.kind == "skip"
    assert "scan step 2 in the .out is at {}  : 125.00000000".format(ANGLE) in plan.reason
    assert "puts it at 120" in plan.reason


def test_dihedral_180_and_minus_180_are_the_same_value():
    dih = {"type": "D", "atoms": [3, 2, 1, 0], "start": 0, "end": 180, "steps": 13}
    steps = [(n, -180.0 if n == 13 else 15 * (n - 1), n < 13) for n in range(1, 14)]
    plan = R.plan_restart(scan_out(steps, coord="Dihedral (  3,   2,   1,   0)"), spec(dih))
    assert plan.kind == "scan" and len(plan.kept) == 12
    assert plan.constraints[-1]["value"] == 180.0


def test_a_scan_over_two_coordinates_is_not_continued():
    other = {"type": "B", "atoms": [0, 1], "start": 1.9, "end": 2.3, "steps": 3}
    plan = R.plan_restart(scan_out([(1, 115, False)]), spec(SCAN, other))
    assert plan.kind == "skip" and "2 coordinates" in plan.reason


def test_a_step_that_did_not_converge_is_left_out_and_said():
    text = scan_out([(1, 115, True), (2, 120, False), (3, 125, True), (4, 130, False)])
    plan = R.plan_restart(text, spec(SCAN))
    assert [v for v, _ in plan.kept] == [115.0, 125.0]
    assert "step(s) 2 did not converge: left out" in plan.lines


# ------------------------------------------------------- other calculations

def test_an_optimisation_restarts_from_its_last_geometry():
    text = "".join("GEOMETRY OPTIMIZATION CYCLE   {}\n".format(c) + geometry(c) for c in (1, 2, 3))
    plan = R.plan_restart(text, None)
    assert plan.kind == "geometry" and plan.atoms[0][1] == 3.0
    assert "3 optimisation cycle(s) run" in plan.lines[0]


def test_a_cut_off_geometry_is_passed_over():
    text = ("GEOMETRY OPTIMIZATION CYCLE   1\n" + geometry(1.0)
            + "GEOMETRY OPTIMIZATION CYCLE   2\n" + geometry(2.0)[:-40])
    atoms, skipped = R.last_geometry(text)
    assert atoms[0][1] == 1.0 and skipped
    assert "a later one was cut off" in R.plan_restart(text, None).lines[0]


def test_a_freq_starts_again_from_the_beginning():
    text = "ORCA input echo\n" + geometry() + "\nVIBRATIONAL FREQUENCIES (partial)\n"
    plan = R.plan_restart(text, None)
    assert plan.kind == "scratch" and plan.atoms is None


def test_a_scan_out_without_scan_settings_is_refused():
    plan = R.plan_restart(scan_out([(1, 115, False)]), None)
    assert plan.kind == "skip" and "no scan settings" in plan.reason


def test_read_out_drops_zero_bytes(tmp_path):
    p = tmp_path / "x.out"
    p.write_bytes(b"abc\0\0def" + b"\0" * 100)
    assert R.read_out(str(p)) == "abcdef"


def test_planned_values():
    assert R.planned_values(SCAN) == [115.0 + 5 * i for i in range(10)]
    assert R.planned_values({"start": 2.0, "end": 2.0, "steps": 1}) == [2.0]


# ---------------------------------------------------------- the whole curve

def test_joined_points_put_the_kept_ones_first():
    history = [{"kept_points": [[115.0, -1.0], [120.0, -2.0]]},
               {"kept_points": [[125.0, -3.0]]}, {"kind": "geometry"}]
    now = [{"coordinate": 130.0, "energy": -4.0}]
    assert [p["coordinate"] for p in R.joined_scan_points(history, now)] == [115, 120, 125, 130]
    assert R.joined_scan_points(None, now) == now


def test_the_scan_plot_reads_the_actual_energy_table():
    out = ("The Calculated Surface using the 'Actual Energy'\n"
           " 115.00000000 -125.03212346\n 120.00000000 -125.03167041\n\n"
           "The Calculated Surface using the SCF energy\n"
           " 115.00000000   0.00000000\n 120.00000000   0.00000000\n\n")
    pts = orca_parser.parse_relaxed_scan(out)
    assert [p["energy"] for p in pts] == [-125.03212346, -125.03167041]
    zero_last = out.replace("'Actual Energy'", "MP2 energy")
    assert orca_parser.parse_relaxed_scan(zero_last)[0]["energy"] == -125.03212346


# ---------------------------------------------------------- the project file

def test_restart_history_is_saved_only_when_there_is_one():
    plain = PlannedCalc(id="a", molecule_filename="m", recipe_name="r")
    again = PlannedCalc(id="b", molecule_filename="m", recipe_name="r",
                        restarts=[{"job_id": "41059763", "kept_points": [[115.0, -1.0]]}])
    d = Project(molecules=[], planned_calcs=[plain, again]).to_dict()
    assert "restarts" not in d["planned_calcs"][0]
    assert d["planned_calcs"][1]["restarts"][0]["job_id"] == "41059763"
    back = Project.from_dict(d)
    assert back.planned_calcs[0].restarts is None
    assert back.planned_calcs[1].restarts == again.restarts


def test_a_field_from_a_newer_version_is_dropped_not_refused():
    c = PlannedCalc.from_dict({"id": "a", "molecule_filename": "m", "recipe_name": "r",
                               "something_new": 1})
    assert c.id == "a" and not hasattr(c, "something_new")


# ------------------------------------------- the old run is no longer the calc's

def _restarted_calc(tmp_path):
    run = tmp_path / "calcs" / "m" / "opt"
    run.mkdir(parents=True)
    (run / "m-41059763.out").write_text("old run, cut off by the power cut\n")
    (run / "m-41059763.err").write_text("")
    (run / "m.inp").write_text("! XTB Opt\n")
    calc = PlannedCalc(id="a", molecule_filename="m", recipe_name="r", exported=True,
                       rundir="calcs/m/opt", restarts=[{"job_id": "41059763", "kind": "geometry"}])
    return run, calc


def test_a_queued_restart_does_not_show_the_old_output(tmp_path):
    from orca_workbench.core import slurm_runtime
    run, calc = _restarted_calc(tmp_path)
    assert calc.replaced_job_ids() == {"41059763"}
    assert slurm_runtime.find_output_file(str(run), "m", "41100000",
                                          replaced=calc.replaced_job_ids()) is None
    assert slurm_runtime.find_output_file(str(run), "m", "41100000").endswith("m-41059763.out")
    (run / "m-41100000.out").write_text("new run\n")
    assert slurm_runtime.find_output_file(str(run), "m", "41100000",
                                          replaced=calc.replaced_job_ids()).endswith("m-41100000.out")


def test_detect_jobs_does_not_link_the_old_run_again(tmp_path):
    from orca_workbench.core import discovery
    run, calc = _restarted_calc(tmp_path)
    project = Project(path=str(tmp_path / "p.orcast"), planned_calcs=[calc])
    assert discovery.unlinked_with_output(project) == []        # no prompt at open
    summary = discovery.relink_project(project)
    assert calc.job_id is None and summary["changed"] == 0
    (run / "m-41100000.out").write_text("new run\n")             # the restart ran outside the app
    discovery.relink_project(project)
    assert calc.job_id == "41100000"


# --- a calc that starts from its parent's geometry waits for that parent ---

def _tab_stub(parent_done, tmp_path):
    from types import SimpleNamespace
    parent = SimpleNamespace(id="opt1", name="OPT x")
    child = SimpleNamespace(id="freq1", geometry_source="parent:opt1", geom_spec=None,
                            molecule_filename="x")
    out = tmp_path / "x-2.out"
    out.write_text("ORCA finished by error termination in SCF RESPONSE\n", encoding="utf-8")
    states = {"opt1": ("done", "done", True, False) if parent_done
              else ("error in output", "error", False, False),
              "freq1": ("error in output", "error", False, False)}
    project = SimpleNamespace(calc_by_id=lambda i: {"opt1": parent, "freq1": child}.get(i))
    stub = SimpleNamespace(app=SimpleNamespace(project=project),
                           _own_state=lambda c: states[c.id],
                           _out_path=lambda c: str(out),
                           _short=lambda c: c.name)
    return stub, child


def test_a_freq_on_a_crashed_optimisation_is_not_restarted(tmp_path):
    from orca_workbench.ui.calculations_tab import CalculationsTab
    stub, child = _tab_stub(parent_done=False, tmp_path=tmp_path)
    plan = CalculationsTab._restart_plan(stub, child)
    assert plan.kind == "skip"
    assert "OPT x" in plan.reason and "restart that one first" in plan.reason


def test_a_freq_on_a_finished_optimisation_starts_again(tmp_path):
    from orca_workbench.ui.calculations_tab import CalculationsTab
    stub, child = _tab_stub(parent_done=True, tmp_path=tmp_path)
    plan = CalculationsTab._restart_plan(stub, child)
    assert plan.kind == "scratch"
