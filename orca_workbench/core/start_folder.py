"""The folder Orcastrator works in when it is started without a project.

An unsaved project is kept in the folder the program was started in. The Windows Start
menu starts programs in C:\\Windows\\System32, where nobody may write; a double-click on
the program starts it in the folder with Python's other programs. Work from there goes
into the folder "Orcastrator" of the user's home directory instead.
"""

import os
import sys
import uuid

NAME = "Orcastrator"


def fallback():
    # type: () -> str
    return os.path.join(os.path.expanduser("~"), NAME)


def can_write(folder):
    # type: (str) -> bool
    """Found out by doing it: os.access says yes to System32. Not with tempfile, which
    on Windows tries two thousand million names where writing is not allowed."""
    path = os.path.join(folder, ".orcastrator_{}.tmp".format(uuid.uuid4().hex[:12]))
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        os.remove(path)
        return True
    except OSError:
        return False


def _within(folder, parent):
    folder, parent = (os.path.normcase(os.path.realpath(p)) for p in (folder, parent))
    return folder == parent or folder.startswith(parent.rstrip(os.sep) + os.sep)


def suits(folder):
    # type: (str) -> bool
    """Whether a project may be kept there."""
    windows = os.environ.get("SystemRoot") if sys.platform == "win32" else None
    if windows and _within(folder, windows):
        return False                    # also for an administrator, who may write there
    program = os.path.dirname(os.path.abspath(sys.argv[0])) if sys.argv and sys.argv[0] else ""
    if program and os.path.normcase(os.path.realpath(folder)) == \
            os.path.normcase(os.path.realpath(program)):
        return False
    return can_write(folder)


def settle():
    # type: () -> str
    """Move to the fallback if the present folder does not suit. Returns the new folder,
    or "" if nothing had to change."""
    try:
        if suits(os.getcwd()):
            return ""
    except OSError:                     # the folder is gone
        pass
    folder = fallback()
    try:
        os.makedirs(folder, exist_ok=True)
        os.chdir(folder)
    except OSError:
        return ""
    return folder
