"""The editable SLURM template: a per-machine config override wins over the
packaged default, an explicit path always wins, and required placeholders are
detectable for a save-time warning.

Run:  python -m pytest tests/test_slurm_template.py -q
"""

from orca_workbench.core import slurm, config


def test_explicit_path_wins(tmp_path):
    p = tmp_path / "t.sh"
    p.write_text("EXPLICIT !!##RUNDIR##!!\n", encoding="utf-8")
    assert "EXPLICIT" in slurm.load_template(str(p))


def test_config_override_preferred(monkeypatch):
    monkeypatch.setattr(config, "get",
                        lambda k, d=None: "MY TEMPLATE !!##CORES##!!\n" if k == slurm.CONFIG_KEY else d)
    assert "MY TEMPLATE" in slurm.load_template()


def test_default_used_when_no_override(monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, d=None: "")
    t = slurm.load_template()
    assert "#SBATCH --partition" in t          # the packaged default


def test_default_template_text_has_partition():
    assert "--partition=" in slurm.default_template_text()


def test_missing_required_placeholders():
    assert slurm.missing_required_placeholders("nothing here") == list(slurm.REQUIRED_PLACEHOLDERS)
    full = "x !!##CORES##!! y !!##RUNDIR##!! z !!##INPFILE##!!"
    assert slurm.missing_required_placeholders(full) == []


# --- what the packaged job script does (1.7.0) ---

def test_the_job_script_tells_slurm_how_orca_ended():
    t = slurm.default_template_text()
    assert "ORCA_STATUS=$?" in t
    assert "ORCA TERMINATED NORMALLY" in t                  # an exit 0 after an error
    assert t.rstrip().endswith("exit ${ORCA_STATUS}")


def test_the_job_script_leaves_orca_scratch_files_on_the_node():
    t = slurm.default_template_text()
    assert "${LOCAL_COMPUTE_DIRECTORY}/*.tmp.*" in t


def test_the_packaged_script_has_every_fix():
    assert slurm.missing_fixes(slurm.default_template_text()) == []
    assert slurm.override_missing_fixes(get=lambda k, d=None: "") == []


def test_an_own_script_saved_from_an_older_version_is_pointed_out():
    old = ("#SBATCH --partition=short\n!!##CORES##!! !!##RUNDIR##!! !!##INPFILE##!!\n"
           "  rm --force *.tmp\nwait\n")
    missing = slurm.override_missing_fixes(get=lambda k, d=None: old)
    assert len(missing) == 2
    assert "afterok" in missing[0] and "scratch" in missing[1]


def test_rendering_keeps_the_exit_status_lines():
    out = slurm.render_slurm(slurm.default_template_text(), inp_filename="m.inp",
                             rundir="calcs/m", jobname="m", cores=4, usermail="")
    assert "exit ${ORCA_STATUS}" in out and "!!##" not in out


def test_building_with_an_outdated_own_script_says_so_once(monkeypatch):
    from types import SimpleNamespace
    from orca_workbench.ui import calculations_tab as ct
    monkeypatch.setattr(ct.slurm_mod, "override_missing_fixes", lambda: ["fix A", "fix B"])
    shown = []
    monkeypatch.setattr(ct.messagebox, "showwarning", lambda *a, **k: shown.append(a))
    logged = []
    stub = SimpleNamespace(_log=logged.append)
    ct.CalculationsTab._note_template_fixes(stub)
    ct.CalculationsTab._note_template_fixes(stub)
    assert len(shown) == 1                                   # the window once
    assert sum("fix A" in ln for ln in logged) == 2          # the log every build
