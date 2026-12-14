"""Running without a console: the windowed launcher, its log, and child programs.

Since 1.7.0 there are two commands, as in the panel plotters: `orca-workbench`
(a console program; `--version`, `--run`, `--execute_project` ... print to it)
and `orca-workbench-gui`, the windowed one a shortcut points at, so no console
window sits beside the app. Both run the same code; `__main__._gui` is the
windowed entry and uses this module.

* **Windows** installs `orca-workbench-gui` as a GUI program (pythonw), so
  there is no console at all. Two consequences are handled here:
  - `sys.stdout` / `sys.stderr` are None, so output and tracebacks would
    vanish (and `sys.stderr.write` would raise). `open_log` gives them a file,
    `~/.orca_workbench.log`, beside the per-user config.
  - A CONSOLE program started from a process without a console gets a NEW
    console window of its own: one per ORCA job, one per orca_plot. `hidden()`
    is the Popen keyword that stops that (`CREATE_NO_WINDOW`). It is passed on
    every start of a program that may be a console program; Windows ignores
    it for GUI programs, and it does nothing elsewhere.
* **Linux** (the gateway) has no such thing as a GUI program: what keeps a
  terminal "alongside" is that the app runs in it. There `orca-workbench-gui`
  starts the app in a session of its own (`start_detached`), output to the
  same log, and gives the prompt back - the terminal can then be closed
  without taking the app with it.

When output goes to the log there is no terminal to watch, so a window that
never appears must still leave a trace (Christian, 2026-12-14: a project start
on the gateway showed no window and the log held only its header line). In
that "log mode" (`LOG_ENV` set) the process writes its output unbuffered,
records native crashes and, on Linux, `kill -USR1 <pid>` writes where every
thread is; `note()` lines mark how far start-up got.

UI-free; I/O is the log file and `subprocess`, both replaceable in tests.
"""

import os
import signal
import subprocess
import sys
import time
from typing import Dict, List, Optional

# The value of subprocess.CREATE_NO_WINDOW (Windows only, so it may be absent).
CREATE_NO_WINDOW = 0x08000000

LOG_NAME = ".orca_workbench.log"
# Set in the environment of a process whose output goes to the log.
LOG_ENV = "ORCA_WORKBENCH_LOG"
LOG_MAX_BYTES = 1000000   # past this, the log starts over and one old copy is kept


def hidden(platform=None):
    # type: (Optional[str]) -> Dict[str, int]
    """Popen/run keyword arguments that start a console program WITHOUT a window
    of its own on Windows; an empty dict everywhere else."""
    if (platform or sys.platform) == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW)}
    return {}


def log_path(home=None):
    # type: (Optional[str]) -> str
    """`~/.orca_workbench.log`, next to `~/.orca_workbench.json`."""
    return os.path.join(home or os.path.expanduser("~"), LOG_NAME)


def open_log(argv=None, path=None, max_bytes=LOG_MAX_BYTES):
    """Open the log for appending (line-buffered, so a crash still leaves what
    came before), with a header line for this start. Past `max_bytes` it is
    moved to `<log>.1` first (replacing an older one)."""
    path = path or log_path()
    try:
        if os.path.getsize(path) > max_bytes:
            os.replace(path, path + ".1")
    except OSError:
        pass
    fh = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    try:
        from orca_workbench import APP_NAME, __version__
    except Exception:          # pragma: no cover - the package is importable
        APP_NAME, __version__ = "Orcastrator", "?"
    fh.write("\n=== {} {} started {}  argv: {}\n    in folder: {}\n".format(
        APP_NAME, __version__, time.strftime("%Y-%m-%d %H:%M:%S"),
        " ".join(argv if argv is not None else sys.argv[1:]) or "(none)", _cwd()))
    return fh


def _cwd():
    try:
        return os.getcwd()
    except OSError:
        return "(unknown)"


def give_output_a_home(argv=None, opener=None):
    """Point a missing sys.stdout / sys.stderr (pythonw) at the log. Returns the
    log's path, or None when both streams exist (a console is there)."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    fh = (opener or open_log)(argv)
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh
    name = getattr(fh, "name", None)
    os.environ[LOG_ENV] = name or "1"
    return name


def in_log_mode():
    # type: () -> bool
    """True when this process's output goes to the log, not a terminal."""
    return bool(os.environ.get(LOG_ENV))


def arm_crash_log():
    # type: () -> bool
    """In log mode: a native crash (a segfault in Tk, X or a chemistry
    library) writes the Python traceback of every thread to the log, and on
    Linux `kill -USR1 <pid>` writes where every thread is, without stopping
    the app. Returns whether the crash record could be armed."""
    import faulthandler
    try:
        faulthandler.enable(file=sys.stderr, all_threads=True)
    except Exception:          # no real file behind stderr
        return False
    usr1 = getattr(signal, "SIGUSR1", None)
    if usr1 is not None and hasattr(faulthandler, "register"):
        try:
            faulthandler.register(usr1, file=sys.stderr, all_threads=True)
        except Exception:
            pass
    return True


def note(message):
    # type: (str) -> None
    """In log mode, a time-stamped line in the log (how far start-up got).
    Does nothing with a terminal, where the window or the shell shows it."""
    if not in_log_mode():
        return
    try:
        sys.stderr.write("{}  {}\n".format(time.strftime("%H:%M:%S"), message))
        sys.stderr.flush()
    except Exception:
        pass


def start_detached(cmd, log=None, popen=None):
    # type: (List[str], object, object) -> object
    """Start `cmd` in a session of its own (Linux/macOS), stdin closed and output
    into the log, so closing the terminal it was started from does not end it.
    Returns the Popen object."""
    log = log if log is not None else open_log(cmd)
    env = dict(os.environ)
    env[LOG_ENV] = getattr(log, "name", None) or "1"
    env["PYTHONUNBUFFERED"] = "1"      # output reaches the log as it happens
    return (popen or subprocess.Popen)(
        cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        start_new_session=True, close_fds=True, env=env)
