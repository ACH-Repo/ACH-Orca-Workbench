"""Which projects are open in a window of Orcastrator right now.

Every running app keeps one small file in a folder of the user's home directory, with
the project it has open. Whoever wants to write a project file from outside (a macro
with --apply) asks here first: the app holds the project in memory and would write over
it, or the other way round.

A file of a process that does not run any more counts for nothing and is removed. Of a
process on another computer (the home directory is shared on a cluster) that cannot be
told, so it counts as open.
"""

import json
import os
import socket
import sys

FOLDER = ".orca_workbench_open"


def _folder():
    return os.path.join(os.path.expanduser("~"), FOLDER)


def _same(a, b):
    def key(path):
        return os.path.normcase(os.path.realpath(path))
    return key(a) == key(b)


def running(pid):
    # type: (int) -> bool
    """Whether a process with this number runs on this computer."""
    if sys.platform == "win32":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x00100000, False, pid)         # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5                     # access denied: it is there
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0       # 0: it has ended
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class Marker(object):
    """The file of this process. `set(path)` whenever another project is open."""

    def __init__(self):
        self._path = os.path.join(_folder(), "{}-{}.json".format(
            "".join(c if c.isalnum() or c in "-." else "_" for c in socket.gethostname()),
            os.getpid()))
        self._project = None

    def set(self, project):
        # type: (str) -> None
        """None or "": no project with a file is open. Never raises: without the file only
        the warning is missing."""
        project = os.path.abspath(project) if project else None
        if project == self._project:
            return
        self._project = project
        try:
            if project is None:
                os.remove(self._path)
                return
            os.makedirs(_folder(), exist_ok=True)
            with open(self._path, "w", encoding="utf-8") as f:
                json.dump({"project": project, "host": socket.gethostname(),
                           "pid": os.getpid()}, f)
        except OSError:
            pass


def where_open(project):
    # type: (str) -> str
    """"" if no window has the project open, else who does, for a sentence."""
    try:
        names = os.listdir(_folder())
    except OSError:
        return ""
    for name in names:
        path = os.path.join(_folder(), name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                entry = json.load(f)
            here = entry["host"] == socket.gethostname()
            if here and not running(int(entry["pid"])):
                os.remove(path)
                continue
            if _same(entry["project"], project):
                return "process {}".format(entry["pid"]) if here else \
                    "process {} on {}; if that one is gone, delete {}".format(
                        entry["pid"], entry["host"], path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return ""
