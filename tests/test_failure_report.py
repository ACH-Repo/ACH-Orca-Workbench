"""The failure report (core.failure_report): what it reads and how it reports.
Offline: sacct is faked, files are written to tmp_path.

Run:  python -m pytest tests/test_failure_report.py -q
"""

import os
import subprocess

import pytest

from orca_workbench.core import failure_report as FR
from orca_workbench.core import slurm_runtime

SACCT = """41059763|pb_syn_anion|NODE_FAIL|0:0|05:12:33|2-00:00:00|2026-12-11T22:02:03|2026-12-12T03:14:36|cstd01-045||60G
41059763.batch|batch|CANCELLED|0:15|05:12:33||2026-12-11T22:02:03|2026-12-12T03:14:36|cstd01-045|12345K|
41059763.extern|extern|COMPLETED|0:0|05:12:33||2026-12-11T22:02:03|2026-12-12T03:14:36|cstd01-045|0|
41059765|pb_anti_anion|FAILED|1:0|04:00:00|2-00:00:00|2026-12-11T23:00:00|2026-12-12T03:15:10|cstd01-046||60G
"""

ORCA_TAIL = """
--------------------
ORCA SCF HESSIAN
--------------------
   CP-SCF ITERATION   0:      0.001
   CP-SCF ITERATION   1:      0.0001
[file orca_tools/qcmsg.cpp, line 465]:
  .... aborting the run

ORCA finished by error termination in LEANSCF
Calling Command: mpirun -np 48  /opt/orca/orca_leanscf_mpi pb_syn_anion.leanscf.tmp
"""


def _run_with(stdout, rc=0, stderr="", seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, rc, stdout, stderr)
    return run


# --------------------------------------------------------------------- sacct

def test_parse_sacct_keeps_the_job_and_its_steps():
    rec = FR.parse_sacct(SACCT)
    assert set(rec) == {"41059763", "41059765"}
    assert rec["41059763"]["job"]["State"] == "NODE_FAIL"
    assert rec["41059763"]["steps"]["batch"]["MaxRSS"] == "12345K"
    assert rec["41059765"]["job"]["ExitCode"] == "1:0"
    assert rec["41059765"]["steps"] == {}


def test_query_sacct_asks_once_for_numeric_ids_only():
    seen = []
    rec, problem = FR.query_sacct(["41059765", "local", None, "41059763", "41059763"],
                                  run=_run_with(SACCT, seen=seen))
    assert problem is None and "41059763" in rec
    (cmd, kw), = seen
    assert cmd[:4] == ["sacct", "-n", "-P", "-j"] and cmd[4] == "41059763,41059765"
    assert kw["timeout"] == FR.SACCT_TIMEOUT_S


def test_query_sacct_without_any_cluster_job_runs_nothing():
    assert FR.query_sacct(["local", ""], run=lambda *a, **k: pytest.fail("ran")) == ({}, None)


def test_query_sacct_says_why_it_has_nothing():
    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    assert "not available" in FR.query_sacct(["1"], run=missing)[1]
    rec, problem = FR.query_sacct(["1"], run=_run_with("", rc=1, stderr="accounting off"))
    assert rec == {} and "exited with 1" in problem and "accounting off" in problem


# --------------------------------------------------------------------- files

def test_scan_out_reports_zero_bytes_and_progress(tmp_path):
    body = ("GEOMETRY OPTIMIZATION CYCLE 1\nFINAL SINGLE POINT ENERGY -10.5\n" * 3
            + ORCA_TAIL).encode()
    p = tmp_path / "x-1.out"
    p.write_bytes(body + b"\0" * 4096)
    f = FR.scan_out(str(p))
    assert f["exists"] and f["size"] == len(body) + 4096
    assert f["nul_bytes"] == 4096 and f["first_nul"] == len(body)
    assert f["trailing_nul"] == 4096
    assert f["counts"]["opt_cycles"] == 3 and f["counts"]["final_energies"] == 3
    assert f["counts"]["terminated_normally"] == 0
    assert f["has_error"]
    assert any("error termination in LEANSCF" in ln for ln in f["error_lines"])
    assert any("aborting the run" in ln for ln in f["error_lines"])
    assert f["tail"][-1] == "<4096 zero bytes>"


def test_scan_out_counts_across_chunk_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(FR, "CHUNK", 7)          # every marker straddles a boundary
    text = "x\n" + "RELAXED SURFACE SCAN STEP  1\n" * 5 + "**** ORCA TERMINATED NORMALLY ****\n"
    p = tmp_path / "s.out"
    p.write_text(text)
    f = FR.scan_out(str(p))
    assert f["counts"]["scan_steps"] == 5
    assert f["counts"]["terminated_normally"] == 1
    assert f["nul_bytes"] == 0 and f["first_nul"] is None


def test_scan_out_of_a_missing_file(tmp_path):
    assert FR.scan_out(str(tmp_path / "none.out")) == {
        "path": str(tmp_path / "none.out"), "exists": False}
    assert FR.scan_out(None)["exists"] is False


def test_find_err_file(tmp_path):
    (tmp_path / "mol-77.err").write_text("e")
    (tmp_path / "other-78.err").write_text("e")
    assert slurm_runtime.find_err_file(str(tmp_path), "mol", "77").endswith("mol-77.err")
    assert slurm_runtime.find_err_file(str(tmp_path), "mol", "78").endswith("other-78.err")
    assert slurm_runtime.find_err_file(str(tmp_path), "mol", "79") is None


def test_frames_of_a_trajectory(tmp_path):
    frame = "2\nstep\nH 0 0 0\nH 0 0 0.74\n"
    p = tmp_path / "m_trj.xyz"
    p.write_text(frame * 4)
    assert FR.count_xyz_frames(str(p)) == 4
    (tmp_path / "bad.xyz").write_text("not a number\n")
    assert FR.count_xyz_frames(str(tmp_path / "bad.xyz")) is None


def test_input_settings_keeps_method_and_parallel_lines(tmp_path):
    p = tmp_path / "m.inp"
    p.write_text("# comment\n! wB97X-D3 def2-TZVP Freq\n%pal nprocs 48 end\n%maxcore 1000\n"
                 "* xyzfile -2 1 m.xyz\n")
    assert FR.input_settings(str(p)) == ["! wB97X-D3 def2-TZVP Freq", "%pal nprocs 48 end",
                                         "%maxcore 1000"]


# -------------------------------------------------------------------- report

def _two_calcs(tmp_path):
    run1 = tmp_path / "calcs" / "a"
    run1.mkdir(parents=True)
    (run1 / "pb_syn_anion-41059763.out").write_bytes(
        b"FINAL SINGLE POINT ENERGY -5559.894\n" + ORCA_TAIL.encode() + b"\0" * 100)
    (run1 / "pb_syn_anion-41059763.err").write_text(
        "slurmstepd: error: *** JOB 41059763 ON cstd01-045 CANCELLED DUE TO NODE FAILURE ***\n")
    (run1 / "pb_syn_anion.gbw").write_bytes(b"\1" * 2048)
    (run1 / "pb_syn_anion.inp").write_text("! wB97X-D3 Freq\n%pal nprocs 48 end\n")
    run2 = tmp_path / "calcs" / "b"
    run2.mkdir(parents=True)
    a = FR.CalcInfo("FREQ pb_syn_anion", "41059763", "error in output", str(run1),
                    molecule="pb_syn_anion",
                    out_path=str(run1 / "pb_syn_anion-41059763.out"),
                    err_path=str(run1 / "pb_syn_anion-41059763.err"),
                    inp_path=str(run1 / "pb_syn_anion.inp"),
                    extra=[("geometry spec", "(none)")])
    b = FR.CalcInfo("FREQ pb_anti_anion", "41059765",
                    "interrupted - job left the queue before finishing", str(run2),
                    molecule="pb_anti_anion")
    return [a, b]


def test_report_end_to_end(tmp_path):
    calcs = _two_calcs(tmp_path)
    steps = []
    facts, rec, problem = FR.collect(calcs, run=_run_with(SACCT),
                                     progress=lambda i, label: steps.append(label))
    assert steps == ["FREQ pb_syn_anion", "FREQ pb_anti_anion"]
    text = FR.build_report(facts, rec, problem, project_path="/work/p.orcast",
                           app_version="1.7.0", host="gw02", now=0)
    assert text.startswith("Orcastrator 1.7.0 - failure report\n")
    assert "SLURM state:        FAILED x1, NODE_FAIL x1" in text
    assert "SLURM end:          2026-12-12T03:14:36 ... 2026-12-12T03:15:10" in text
    assert ".out with zero bytes: 1 of 2" in text
    assert "no .out at all:     1" in text
    assert "nodes:              cstd01-045, cstd01-046" in text
    assert "== FREQ pb_syn_anion (job 41059763) ==" in text
    assert "SLURM: NODE_FAIL, exit 0:0, ran 05:12:33 of 2-00:00:00" in text
    assert "step batch: CANCELLED, exit 0:15" in text
    assert "ZERO BYTES: 100 in the file" in text and "ends with 100 of them" in text
    assert "CANCELLED DUE TO NODE FAILURE" in text
    assert "files that a resume could use: orbitals (.gbw): 2.0 KB" in text
    assert "input: ! wB97X-D3 Freq  |  %pal nprocs 48 end" in text
    assert "geometry spec: (none)" in text
    assert "progress: 1 finished SCF(s); ORCA TERMINATED NORMALLY: no" in text
    assert "lines that look like errors (last 256 KB of the file):" in text
    assert ".out: none found" in text and ".err: none found" in text


def test_report_without_sacct_says_so(tmp_path):
    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    facts, rec, problem = FR.collect(_two_calcs(tmp_path), run=missing)
    text = FR.build_report(facts, rec, problem, host="pc", now=0)
    assert "SLURM accounting: sacct is not available here" in text
    assert "SLURM state:        (no record) x2" in text


def test_progress_can_stop_early(tmp_path):
    facts, _, _ = FR.collect(_two_calcs(tmp_path), run=_run_with(""),
                             progress=lambda i, label: i == 1)
    assert len(facts) == 1


def test_progress_lists_opt_and_scan_only_when_there(tmp_path):
    out = {"counts": {"opt_cycles": 12, "scan_steps": 3, "final_energies": 14,
                      "terminated_normally": 0}, "last_scf_iterations": 16}
    assert FR._progress_text(out) == (
        "12 optimisation cycle(s); 3 relaxed-scan step(s) started; 14 finished SCF(s); "
        "the last SCF printed 16 iteration(s); ORCA TERMINATED NORMALLY: no")


def test_human_size():
    assert FR.human_size(512) == "512 B"
    assert FR.human_size(2048) == "2.0 KB"
    assert FR.human_size(5 * 1024 ** 3) == "5.0 GB"
    assert FR.human_size(None) == "?"


# ------------------------------------------------------- what a restart can use

SCAN_STEP = ("         *               RELAXED SURFACE SCAN STEP   {}               *\n"
             "         *                                                           *\n"
             "         *           Angle (  0,   1,   2)  : {:.8f}           *\n"
             "         *************************************************************\n")
GEOMETRY = ("---------------------------------\n"
            "CARTESIAN COORDINATES (ANGSTROEM)\n"
            "---------------------------------\n"
            "  Zn     0.000000    0.000000    0.000000\n"
            "  O      1.950000    0.000000    0.000000\n"
            "  C      2.600000    1.100000   -0.200000\n")


def test_scan_out_finds_the_last_scan_step_and_converged_points(tmp_path, monkeypatch):
    monkeypatch.setattr(FR, "CHUNK", 97)         # banners straddle chunk boundaries
    text = ""
    for n, angle in ((1, 115.0), (2, 120.0), (3, 125.0)):
        text += SCAN_STEP.format(n, angle) + "GEOMETRY OPTIMIZATION CYCLE 1\n" + GEOMETRY + "\n"
        if n < 3:
            text += "                    ***        THE OPTIMIZATION HAS CONVERGED     ***\n"
    p = tmp_path / "scan.out"
    p.write_bytes(text.encode() + b"\0" * 300)   # the power cut's zero bytes
    f = FR.scan_out(str(p))
    assert f["counts"]["scan_steps"] == 3 and f["counts"]["opt_converged"] == 2
    assert f["last_scan_step"] == (3, "Angle (  0,   1,   2)  : 125.00000000")
    assert f["last_geometry"] == {"atoms": 3, "complete": True}
    lines = FR._restart_facts(f)
    assert lines == ["scan: step 3 (Angle (  0,   1,   2)  : 125.00000000) was the last "
                     "to start; 2 scan point(s) converged",
                     "last geometry in the .out: 3 atoms, complete"]


def test_last_geometry_cut_off_or_missing():
    assert FR.last_geometry("nothing here") is None
    assert FR.last_geometry(GEOMETRY) == {"atoms": 3, "complete": False}   # file ends in it
    half = GEOMETRY + "  C      2.6000"
    assert FR.last_geometry(half) == {"atoms": 3, "complete": False}
    assert FR.last_geometry(GEOMETRY + "\nlater text") == {"atoms": 3, "complete": True}


def test_input_settings_keeps_the_scan_definition(tmp_path):
    p = tmp_path / "s.inp"
    p.write_text("! XTB Opt\n%geom\n  Scan\n    A 0 1 2 = 115, 160, 10\n  end\n"
                 "  Constraints\n    { B 0 1 C }\n  end\nend\n* xyz -3 1\nZn 0 0 0\n*\n")
    assert FR.input_settings(str(p)) == ["! XTB Opt", "Scan", "A 0 1 2 = 115, 160, 10",
                                         "{ B 0 1 C }"]


def test_status_report_lists_every_calc_and_details_the_unfinished(tmp_path):
    calcs = _two_calcs(tmp_path)
    done = FR.CalcInfo("OPT pb_syn_anion", "41059700", "done - terminated normally",
                       "/nowhere", details=False)
    never = FR.CalcInfo("SP pb_anti_anion", "", "planned", None, details=False)
    steps = []
    facts, rec, problem = FR.collect([done] + calcs + [never], run=_run_with(SACCT),
                                     progress=lambda i, label: steps.append((i, label)))
    assert steps == [(0, "FREQ pb_syn_anion"), (1, "FREQ pb_anti_anion")]
    text = FR.build_report(facts, rec, problem, host="gw02", now=0, title="status report")
    assert text.startswith("Orcastrator ? - status report\n")
    assert "calculations in this report: 4, 2 of them in detail" in text
    assert "state in the app:" in text and "planned x1" in text
    assert ".out with zero bytes: 1 of 2" in text
    assert "OPT pb_syn_anion" in text and "SP pb_anti_anion" in text       # overview lines
    assert "== OPT pb_syn_anion" not in text and "== SP pb_anti_anion" not in text
    assert "== FREQ pb_syn_anion (job 41059763) ==" in text
