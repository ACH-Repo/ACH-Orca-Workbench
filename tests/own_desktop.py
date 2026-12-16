"""A Windows desktop of their own for the windows that tests open.

Withdrawing the main window is not enough: dialogs and tooltips are shown for a
moment, and some take the keyboard focus from whatever the person at the PC is
typing into. Windows on another desktop are ordinary, visible windows for the
program itself, but they never appear on the screen and cannot take the focus.

`move_here()` puts the calling thread there; it has to run before the thread has
made any window. A process started by a test begins on the desktop of the user
again, so one that opens a window must call it too (the name of the desktop is
handed down in the environment).

To watch the tests at work, set ORCASTRATOR_SHOW_TEST_WINDOWS=1. Elsewhere than
on Windows there is nothing to do here.
"""

import os
import sys

NAME = "ORCASTRATOR_TEST_DESKTOP"
SHOW = "ORCASTRATOR_SHOW_TEST_WINDOWS"
_GENERIC_ALL = 0x10000000
_UOI_NAME = 2


def _user32():
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.CreateDesktopW.restype = wintypes.HANDLE
    u.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    u.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    u.GetThreadDesktop.restype = wintypes.HANDLE
    u.GetThreadDesktop.argtypes = [wintypes.DWORD]
    u.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.c_void_p]
    return u


def current():
    # type: () -> str
    """The name of the desktop this thread opens its windows on."""
    import ctypes
    u = _user32()
    name = ctypes.create_unicode_buffer(256)
    thread = ctypes.WinDLL("kernel32").GetCurrentThreadId()
    u.GetUserObjectInformationW(u.GetThreadDesktop(thread), _UOI_NAME, name,
                                ctypes.sizeof(name), None)
    return name.value


def move_here():
    # type: () -> bool
    """Open this thread's windows out of sight from now on. False if it did not
    work; a test must then not open any."""
    if sys.platform != "win32" or os.environ.get(SHOW):
        return True
    u = _user32()
    name = os.environ.setdefault(NAME, "orcastrator-tests-{}".format(os.getpid()))
    if current() == name:
        return True
    # Opens the desktop if it exists. It is gone when the last process that uses
    # it ends, so the handle is kept on purpose.
    desktop = u.CreateDesktopW(name, None, None, 0, _GENERIC_ALL, None)
    return bool(desktop and u.SetThreadDesktop(desktop) and current() == name)
