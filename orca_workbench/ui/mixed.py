"""A text field that stands for several rows at once: it shows DIFFERENT while they
do not agree, makes room when the cursor enters, and shows it again if nothing was
typed."""

DIFFERENT = "(different)"


def make_room(entry, var, differs, show):
    """`differs()`: whether the rows still do. `show(text)` puts text into the field
    without writing it to the rows."""
    def enter(_event):
        if var.get() == DIFFERENT and entry.instate(["!disabled"]):
            show("")

    def leave(_event):
        if entry.instate(["!disabled"]) and differs():
            show(DIFFERENT)
    entry.bind("<FocusIn>", enter, add="+")
    entry.bind("<FocusOut>", leave, add="+")
