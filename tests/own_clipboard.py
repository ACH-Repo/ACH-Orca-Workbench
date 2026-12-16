"""A clipboard of their own for the windows that tests open.

All desktops of a login share one clipboard, so a desktop of their own
(`own_desktop.py`) is not enough: a test that copies something would replace
what the person at the PC has just copied, and one that pastes would read it.

`install()` gives every Tk made from now on in this process a stand-in. It takes
the place of the two Tcl commands that reach the clipboard, `clipboard` and
`selection ... -selection CLIPBOARD`, so Tk's own Ctrl+C, Ctrl+X and Ctrl+V in
entries and text fields use it as well. The windows of one test run share it, as
real programs share the real one.
"""

import sys

TEXT = []           # the pieces that were appended; [] = nothing was copied

_TCL = r"""
rename ::clipboard ::real_clipboard
rename ::selection ::real_selection
proc ::clipboard {op args} {
    switch -glob -- $op {
        c* { ::own_clipboard clear }
        a* { ::own_clipboard append [lindex $args end] }
        g* {
            if {![::own_clipboard filled]} {
                error "CLIPBOARD selection doesn't exist or form \"STRING\" not defined"
            }
            return [::own_clipboard get]
        }
        default { error "bad option \"$op\": must be append, clear, or get" }
    }
}
proc ::selection {op args} {
    set i [lsearch -exact $args -selection]
    if {$i < 0 || [lindex $args $i+1] ne "CLIPBOARD"} {
        return [uplevel 1 [list ::real_selection $op {*}$args]]
    }
    switch -glob -- $op {
        c* { ::clipboard clear }
        g* { ::clipboard get }
        default { return "" }
    }
}
"""


def _command(op, text=""):
    if op == "clear":
        del TEXT[:]
    elif op == "append":
        TEXT.append(text)
    elif op == "filled":
        return bool(TEXT)
    return "".join(TEXT)


def install():
    """Safe to call more than once."""
    import tkinter
    if getattr(tkinter.Tk, "_own_clipboard", False):
        return
    start = tkinter.Tk.__init__

    def init(self, *args, **kw):
        start(self, *args, **kw)
        self.tk.createcommand("::own_clipboard", _command)
        self.tk.eval(_TCL)

    tkinter.Tk.__init__ = init
    tkinter.Tk._own_clipboard = True
    try:
        from PIL import ImageGrab
        ImageGrab.grabclipboard = lambda: None      # pictures: there are none
    except ImportError:
        pass


def real_changes():
    # type: () -> int
    """How often the real clipboard has been changed since the PC was started.
    Windows counts it; asking changes nothing and reads nothing."""
    if sys.platform != "win32":
        return 0
    import ctypes
    return ctypes.windll.user32.GetClipboardSequenceNumber()
