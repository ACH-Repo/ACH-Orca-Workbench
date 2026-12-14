"""The windowed launcher (`orca-workbench-gui`) and starting programs without a
console window (core.procs, __main__._gui). Offline: nothing is really launched.

Run:  python -m pytest tests/test_procs.py -q
"""

import io
import os
import subprocess
import sys

import pytest

import orca_workbench.__main__ as M
from orca_workbench.core import coords
from orca_workbench.core import local_runner as LR
from orca_workbench.core import procs

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _no_log_mode_leaks():
    """give_output_a_home sets LOG_ENV in os.environ (as it must); undo it."""
    old = os.environ.pop(procs.LOG_ENV, None)
    yield
    os.environ.pop(procs.LOG_ENV, None)
    if old is not None:
        os.environ[procs.LOG_ENV] = old


# --------------------------------------------------------------------- hidden()

def test_hidden_on_windows_asks_for_no_console_window():
    assert procs.hidden("win32") == {"creationflags": 0x08000000}


@pytest.mark.parametrize("plat", ["linux", "darwin"])
def test_hidden_elsewhere_changes_nothing(plat):
    assert procs.hidden(plat) == {}


_SENTINEL = {"creationflags": 12345}


def test_a_local_orca_job_starts_hidden(tmp_path, monkeypatch):
    seen = {}

    class _P(object):
        def poll(self):
            return None

    def fake_popen(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return _P()

    monkeypatch.setattr(procs, "hidden", lambda platform=None: dict(_SENTINEL))
    monkeypatch.setattr(LR.subprocess, "Popen", fake_popen)
    r = LR.LocalRunner(str(tmp_path / "orca.exe"))
    r.submit("c1", str(tmp_path / "w.inp"), str(tmp_path / "w.out"), str(tmp_path))
    r.poll()
    assert seen["kw"]["creationflags"] == 12345
    assert seen["cmd"][1] == "w.inp"
    r._close(r._jobs["c1"])


def test_the_openbabel_worker_starts_hidden(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["kw"] = kw
        return type("R", (), {"returncode": 0, "stdout": b'{"ok": true, "structures": []}',
                              "stderr": b""})()

    monkeypatch.setattr(procs, "hidden", lambda platform=None: dict(_SENTINEL))
    monkeypatch.setattr(coords.subprocess, "run", fake_run)
    coords._read_with_openbabel(str(tmp_path / "x.cdx"), "cdx")
    assert seen["kw"]["creationflags"] == 12345


# --------------------------------------------------------------------------- log

def test_log_sits_beside_the_config(tmp_path):
    assert procs.log_path(str(tmp_path)) == str(tmp_path / ".orca_workbench.log")


def test_open_log_appends_a_header_and_starts_over_when_big(tmp_path):
    path = str(tmp_path / "app.log")
    with open(path, "w") as f:
        f.write("x" * 50)
    fh = procs.open_log(["proj.orcast"], path=path, max_bytes=10)
    fh.write("hello\n")
    fh.close()
    assert open(path + ".1").read() == "x" * 50          # the old one kept once
    text = open(path).read()
    assert "Orcastrator" in text and "proj.orcast" in text and "hello" in text


def test_missing_streams_get_the_log_and_present_ones_are_kept(monkeypatch):
    buf = io.StringIO()
    buf.name = "the.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert procs.give_output_a_home([], opener=lambda argv: buf) == "the.log"
    assert sys.stdout is buf and sys.stderr is buf
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert procs.give_output_a_home([], opener=lambda argv: pytest.fail("opened")) is None


def test_start_detached_gets_its_own_session_and_no_terminal():
    seen = {}

    def fake_popen(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return type("P", (), {"pid": 42})()

    log = io.StringIO()
    procs.start_detached(["py", "-m", "orca_workbench", "a.orcast"], log=log, popen=fake_popen)
    assert seen["cmd"] == ["py", "-m", "orca_workbench", "a.orcast"]
    assert seen["kw"]["start_new_session"] is True
    assert seen["kw"]["stdin"] is subprocess.DEVNULL
    assert seen["kw"]["stdout"] is log and seen["kw"]["stderr"] is log
    # the child knows its output is the log, and writes it unbuffered
    assert seen["kw"]["env"][procs.LOG_ENV]
    assert seen["kw"]["env"]["PYTHONUNBUFFERED"] == "1"
    assert procs.LOG_ENV not in os.environ          # set for the child only


def test_open_log_names_the_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fh = procs.open_log(["x.orcast"], path=str(tmp_path / "a.log"))
    fh.close()
    assert "in folder: {}".format(str(tmp_path)) in open(str(tmp_path / "a.log")).read()


def test_notes_go_to_the_log_only_in_log_mode(monkeypatch):
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.delenv(procs.LOG_ENV, raising=False)
    procs.note("opening project")
    assert err.getvalue() == ""
    monkeypatch.setenv(procs.LOG_ENV, "/home/u/.orca_workbench.log")
    procs.note("opening project")
    assert err.getvalue().endswith("  opening project\n")


def test_crash_log_writes_to_the_log_and_answers_usr1(monkeypatch):
    import faulthandler
    calls = []
    monkeypatch.setattr(faulthandler, "enable", lambda **kw: calls.append(("enable", kw)))
    monkeypatch.setattr(faulthandler, "register",
                        lambda sig, **kw: calls.append(("register", sig, kw)), raising=False)
    monkeypatch.setattr(procs.signal, "SIGUSR1", 10, raising=False)
    log = io.StringIO()
    monkeypatch.setattr(sys, "stderr", log)
    assert procs.arm_crash_log() is True
    assert calls[0] == ("enable", {"file": log, "all_threads": True})
    assert calls[1] == ("register", 10, {"file": log, "all_threads": True})


def test_crash_log_without_a_real_file_is_skipped(monkeypatch):
    import faulthandler

    def no_fd(**kw):
        raise ValueError("no fileno")
    monkeypatch.setattr(faulthandler, "enable", no_fd)
    assert procs.arm_crash_log() is False


def test_a_pythonw_start_enters_log_mode(monkeypatch):
    buf = io.StringIO()
    buf.name = "the.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.delenv(procs.LOG_ENV, raising=False)
    procs.give_output_a_home([], opener=lambda argv: buf)
    assert procs.in_log_mode() and os.environ[procs.LOG_ENV] == "the.log"


# --------------------------------------------------------------------- _gui()

def _no_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(M, "_cli", lambda: calls.append(list(sys.argv[1:])))
    return calls


def test_gui_on_linux_detaches_and_gives_the_prompt_back(monkeypatch, capsys):
    calls = _no_cli(monkeypatch)
    started = {}

    def fake_start(cmd, log=None, popen=None):
        started["cmd"] = cmd
        return type("P", (), {"pid": 7})()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":12.0")
    monkeypatch.setattr(sys, "argv", ["orca-workbench-gui", "run.orcast"])
    monkeypatch.setattr(procs, "start_detached", fake_start)
    with pytest.raises(SystemExit) as e:
        M._gui()
    assert e.value.code == 0
    assert started["cmd"] == [sys.executable, "-m", "orca_workbench", "run.orcast"]
    assert calls == []                                    # not run in this terminal
    assert "can be closed" in capsys.readouterr().out


def test_gui_without_a_display_runs_in_front_so_the_error_is_seen(monkeypatch):
    calls = _no_cli(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(sys, "argv", ["orca-workbench-gui", "run.orcast"])
    monkeypatch.setattr(procs, "start_detached",
                        lambda *a, **k: pytest.fail("detached without a display"))
    M._gui()
    assert calls == [["run.orcast"]]


@pytest.mark.parametrize("flag", ["--version", "--help", "--execute_project"])
def test_gui_never_detaches_a_command_line_flag(monkeypatch, flag):
    calls = _no_cli(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":12.0")
    monkeypatch.setattr(sys, "argv", ["orca-workbench-gui", flag])
    monkeypatch.setattr(procs, "start_detached",
                        lambda *a, **k: pytest.fail("detached a headless flag"))
    M._gui()
    assert calls == [[flag]]


def test_gui_on_windows_without_console_writes_to_the_log(monkeypatch):
    calls = _no_cli(monkeypatch)
    buf = io.StringIO()
    buf.name = "the.log"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["orca-workbench-gui"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(procs, "open_log", lambda argv=None: buf)
    M._gui()
    assert calls == [[]] and sys.stdout is buf and sys.stderr is buf


def test_a_startup_failure_without_console_is_logged_and_shown(monkeypatch):
    buf = io.StringIO()
    buf.name = "the.log"
    shown = []

    def boom():
        raise RuntimeError("no display")

    monkeypatch.setattr(M, "_cli", boom)
    monkeypatch.setattr(M, "_tell_startup_failure", shown.append)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["orca-workbench-gui"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(procs, "open_log", lambda argv=None: buf)
    with pytest.raises(SystemExit) as e:
        M._gui()
    assert e.value.code == 1
    assert "RuntimeError: no display" in buf.getvalue()
    assert shown == ["the.log"]


@pytest.mark.filterwarnings("ignore:.*found in sys.modules")
def test_pythonw_dash_m_takes_the_windowed_road(monkeypatch):
    import runpy
    seen = []
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "argv", ["orca_workbench", "--version"])
    monkeypatch.setattr(procs, "give_output_a_home",
                        lambda argv=None, opener=None: seen.append(argv) or "the.log")
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    out = io.StringIO()
    monkeypatch.setattr("builtins.print", lambda *a, **k: out.write(" ".join(map(str, a))))
    with pytest.raises(SystemExit):
        runpy.run_module("orca_workbench", run_name="__main__")
    assert seen == [["--version"]] and "Orcastrator" in out.getvalue()


def test_both_commands_are_declared():
    text = open(os.path.join(_REPO, "pyproject.toml"), encoding="utf-8").read()
    assert 'orca-workbench = "orca_workbench.__main__:_cli"' in text
    gui = text.split("[project.gui-scripts]", 1)[1].split("[", 1)[0]
    assert 'orca-workbench-gui = "orca_workbench.__main__:_gui"' in gui


# ------------------------------------------------------------ taskbar identity

def test_windows_taskbar_id_is_orcastrators_own():
    from orca_workbench.ui import app as appmod
    seen = []
    shell32 = type("S", (), {"SetCurrentProcessExplicitAppUserModelID":
                             staticmethod(seen.append)})()
    assert appmod._set_windows_taskbar_id("win32", shell32) is True
    assert seen == ["ACH.Orcastrator"]
    assert appmod._set_windows_taskbar_id("linux", shell32) is False
    assert seen == ["ACH.Orcastrator"]
