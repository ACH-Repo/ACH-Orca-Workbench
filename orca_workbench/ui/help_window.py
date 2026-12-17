"""A window with help text: a heading, an introduction, sections of short points.

`sections` is a list of (title, points). A point is a string, or a pair
(row tag, text) that is shown with the colour such a row has in the tables.
"""

import tkinter as tk
from tkinter import ttk

from orca_workbench.core import theme
from orca_workbench.ui.shortcuts import bind_mousewheel


def show_help(parent, title, heading, intro, sections, outro=""):
    # type: (tk.Misc, str, str, str, list, str) -> tk.Toplevel
    win = tk.Toplevel(parent)
    win.title(title)
    win.geometry("{}x{}".format(          # in points, so it grows with the UI scale
        int(win.winfo_fpixels("510p")),
        min(int(win.winfo_fpixels("470p")), win.winfo_screenheight() - 120)))
    ttk.Label(win, text=heading, font=("TkDefaultFont", 12, "bold")).pack(
        anchor=tk.W, padx=14, pady=(12, 2))
    ttk.Button(win, text="Close", command=win.destroy).pack(side=tk.BOTTOM, pady=8)
    body = ttk.Frame(win)
    body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=(14, 0), pady=4)
    canvas = tk.Canvas(body, highlightthickness=0)
    bar = ttk.Scrollbar(body, orient=tk.VERTICAL, command=canvas.yview)
    canvas.configure(yscrollcommand=bar.set)
    bar.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    inner = ttk.Frame(canvas)
    item = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    flowing = []     # (label, what is left of its text): they follow the window's width

    def resized(event):
        canvas.itemconfigure(item, width=event.width)
        for label, used in flowing:
            label.configure(wraplength=max(200, event.width - used))
    canvas.bind("<Configure>", resized)

    def paragraph(text, pady):
        label = ttk.Label(inner, text=text, justify=tk.LEFT)
        label.pack(anchor=tk.W, padx=4, pady=pady)
        flowing.append((label, 16))

    skin = theme.get_skin(theme.active_skin_id())
    paragraph(intro, (4, 2))
    for head, points in sections:
        ttk.Label(inner, text=head, font=("TkDefaultFont", 10, "bold")).pack(
            anchor=tk.W, padx=4, pady=(10, 2))
        for point in points:
            line = ttk.Frame(inner)
            line.pack(fill=tk.X, padx=14, pady=1)
            if isinstance(point, tuple):
                tag, text = point
                tk.Label(line, text="      ", borderwidth=1, relief=tk.SOLID,
                         background=skin["tags"].get(tag) or skin["surface"]).pack(
                             side=tk.LEFT, anchor=tk.N, padx=(0, 8), pady=1)
                used = 78
            else:
                text, used = point, 50
                ttk.Label(line, text="-").pack(side=tk.LEFT, anchor=tk.N, padx=(0, 6))
            label = ttk.Label(line, text=text, justify=tk.LEFT)
            label.pack(side=tk.LEFT, anchor=tk.N)
            flowing.append((label, used))
    if outro:
        paragraph(outro, (8, 10))
    bind_mousewheel(inner, canvas)
    bind_mousewheel(canvas, canvas)
    win.bind("<Escape>", lambda e: win.destroy())
    return win


TABLES_AND_KEYS = [
    ("In every table", [
        "Click selects a row. Ctrl+click adds or removes one, Shift+click and Shift+Up/Down "
        "select a range, Ctrl+A selects all.",
        "A click on a column heading sorts by that column, a second click turns the order "
        "round, and a third one brings back the table's own order (in Recipes, the one by name).",
        "Ctrl+Z undoes and Ctrl+Y (or Ctrl+Shift+Z) redoes what was done to the rows of "
        "Molecules, Recipes and Calculations: add, paste, remove, edit, move. The Edit menu says "
        "what would be undone, the line at the bottom what was.",
        "Jobs are never undone. A row whose calculation was submitted or run since stays as it "
        "is, and Ctrl+Z says so. Deleted run folders do not come back either.",
        "In a text field, Ctrl+Z undoes the typing in that field.",
        "Delete removes the selected rows.",
        "The keys work as soon as the pointer is over the table.",
    ]),
    ("Molecules: colours", [
        ("ok", "It has coordinates and can be calculated."),
        ("pending", "It has no coordinates yet. Press Generate XYZ, or double-click it to draw "
                    "them."),
        ("nocharge", "Its charge is not known (? in column Q), so it is not built. Press Set "
                     "charges... above the table, or type it in on the right."),
        ("check", "Please look at it: its SMILES no longer fits the geometry (outdated)."),
        ("failed", "No coordinates could be made from its SMILES. Select it to read why."),
        ("locked", "Locked by you. It cannot be changed or removed, and a double-click only shows "
                   "it."),
    ]),
    ("Molecules: mouse and keys", [
        "Double-click opens the molecule in the 3D editor (MoloM, Avogadro, ...). Save there "
        "with Ctrl+S, and the new geometry appears here by itself. Without an editor, e.g. on "
        "the gateway, it is only shown.",
        "Right-click has the rest: only look at the geometry, or change the 2D structure.",
        "With several rows selected, charge, multiplicity and comment are changed for all of "
        "them at once. \"(different)\" means that they differ; a field you leave alone stays as "
        "it is. Locked molecules are left out.",
        "Ctrl+Enter makes coordinates from the SMILES of the selected rows.",
        "Ctrl+C copies the selected molecules. Ctrl+V adds them again as new rows with files of "
        "their own, here or in another Orcastrator window: geometry, charge, multiplicity, "
        "SMILES and comment, but not the lock and no calculations.",
        "Ctrl+V also adds other text from the clipboard: a list of SMILES (one per line, with or "
        "without a name) or the text of an .xyz file. What was copied last counts.",
        "Ctrl+L, or a click in the Lock column, locks and unlocks.",
        "Drag a row, or press Alt+Up / Alt+Down, to move it. The molecules are then numbered "
        "000, 001, ... again, unless one of them has a built calculation. Not "
        "possible after sorting by a column.",
    ]),
    ("Molecules: charge and multiplicity", [
        "The charge comes from the comment line of the .xyz file if it is given there, else "
        "from the SMILES. If neither says it, you are asked when you add a single file; several "
        "come in yellow, and the line above the table opens a window for all their charges.",
        "Multiplicity 1 means that all electrons are paired. 2 is one unpaired electron (a "
        "radical such as CH3 or NO2), 3 is two with parallel spins (such as O2), and so on.",
        "You can change both at any time; what does not fit the number of electrons is pointed "
        "out below the fields.",
    ]),
    ("Molecules: when a metal complex gets no coordinates", [
        "RDKit does not know every metal. Enter the SMILES with a metal it knows, often Mg, "
        "under \"Coord-gen SMILES\" and press Generate XYZ. Then open the molecule in the 3D "
        "editor and put the real metal back. The optimisation corrects the bond lengths.",
    ]),
    ("Calculations: colours", [
        ("notbuilt", "Planned. The status says what is missing, if anything is."),
        ("waiting", "Waits for another calculation to finish."),
        ("built", "Its input is written; it has not been submitted."),
        ("running", "Queued or running."),
        ("done", "Finished normally."),
        ("error", "ORCA reported an error."),
        ("interrupted", "Stopped before it was finished."),
        ("skipped", "Will not run: a condition was not met, or the calculation before it failed."),
        ("check", "Same molecule, recipe and category as another calculation, so it would replace "
                  "the files of that one. The line above the table can give it a category of "
                  "its own."),
    ]),
    ("Calculations: adding", [
        "Add... opens one window for everything: choose molecules on the left, recipes on the "
        "right, and every molecule gets every recipe. What is selected on the Molecules or the "
        "Calculations tab is chosen already; with nothing selected it is all molecules.",
        "\"After each OPT\" adds a follow-up, e.g. a FREQ, that starts from the geometry of "
        "that optimisation.",
        "The list below shows what will be added. What exists already has no tick. Click a row, "
        "or press Space, to change the tick; one that exists gets a category of its own then.",
        "By keyboard: type a part of the recipe's name, then press Enter. The last choice of "
        "recipe, category and follow-up is remembered.",
        "Derive... is the same window, with the selected calculations as the start. A FREQ or a "
        "single point passes on the geometry it was calculated at.",
    ]),
    ("Calculations: editing one or several", [
        "The section on the right changes every selected calculation: recipe, category, "
        "geometry, orbitals, constraints, extra keywords, and the condition to run at all.",
        "\"(different)\" means that they differ. Only what you change is written, to all of them, "
        "and one Ctrl+Z takes it back.",
        "Finished, queued and running ones are left out, and the line at the top of the section "
        "says how many. One that stopped with an error can be changed; build it again after that.",
        "Constraints / scan... works for several optimisations too. Tick \"one each\" to give "
        "each of them its own value, typed in or pasted as a column from a table. The grey "
        "numbers are the present ones.",
        "\"Paste from an input\" in that window takes the constraints out of the text of an ORCA "
        "input on the clipboard.",
    ]),
    ("Calculations: mouse and keys", [
        "Double-click shows the progress of the SCF and of the geometry.",
        "Right-click has plots, geometries, constraints, reports on failures and restarts.",
        "Ctrl+C and then Ctrl+V adds a follow-up to each selected calculation. The new rows are "
        "selected, so that their recipe can be chosen on the right.",
        "Building or submitting never replaces a finished result without a question. If in "
        "doubt, press \"Leave it out\".",
        "Ctrl+Enter submits them, or runs them on this computer where there is no SLURM.",
        "F5 asks SLURM for the state of the jobs.",
    ]),
    ("Macros", [
        "A macro is a short Python file that adds molecules and calculations, or changes "
        "planned ones. Macro > New macro... starts from an example with comments.",
        "Macro > Run macro... shows its text, then what it would change. Nothing changes "
        "before Apply, and one Ctrl+Z takes all of it back. A macro cannot submit.",
        "The preview protects the project that is open in the window, not your files: code in "
        "a macro that writes or deletes files does so as soon as it runs, also with your save "
        "file and results. Read it first, or let an AI agent check it.",
        "An AI agent can write one for you. Give it the two texts under Macro > Copy project "
        "summary and Copy guide for AI agents. Select the molecules first whose atoms it has to "
        "know.",
    ]),
    ("Recipes", [
        "Changes are saved at once. Double-click opens the file in the text editor.",
        "Ctrl+C copies the selected recipes. Ctrl+V pastes them into the folder \"recipes\" "
        "beside the project file. They belong to this project and go along with it.",
        "The line !!##COORDS_SEC##!! is replaced by the charge, the multiplicity and the "
        "coordinates of the molecule. The number of cores is read from the line %pal nprocs.",
        "Calc type, method and variant are the names of the folders a calculation is written "
        "to: calcs/<molecule>/<category>/<type>/<method>/<variant>.",
    ]),
]


def show_tables_and_keys(parent):
    # type: (tk.Misc) -> tk.Toplevel
    return show_help(
        parent, "Tables and keys", "Tables and keys",
        "What the colours of the rows mean, and what the mouse and the keyboard do. Some keys "
        "can be changed under Settings > Keyboard shortcuts.", TABLES_AND_KEYS)


NODE_GRAPHS = [
    ("Adding & wiring", [
        "Palette buttons / F3: add a node (F3 searches every type; try typing what you want "
        "to DO, e.g. 'align').",
        "With one node selected, a palette button puts the new node to the right of it, "
        "connects it where the pins fit, and selects it. So Molecules, Optimize, Frequencies, "
        "Report, pressed one after another, make a finished chain.",
        "Drag output pin -> input pin: wire them. Dropping on an occupied SINGLE input "
        "REPLACES its old wire.",
        "Geometry inputs on calculation nodes (and on Combine / Filter) take SEVERAL wires: "
        "everything arriving is merged into one molecule list, so one Optimize can serve "
        "three branches. Each molecule still gets its own calculation, resolved along the "
        "branch it came in on.",
        "Drag a CONNECTED input pin: pick the wire up - re-plug it elsewhere, or drop it on "
        "empty space to delete it.",
        "Drop an unconnected node onto a wire: splice it in between.",
        "Drop a new wire on empty space: pick a new node to connect.",
        '"V": connect the two selected nodes.',
        "\"J\" / \"L\" / \"K\": cut the selection's input / output / all wires.",
    ]),
    ("Selecting & moving", [
        "Click / Ctrl+click: select / multi-select.",
        "Drag empty space: box-select. Ctrl+A: select all. Alt+A: clear the selection.",
        "Ctrl+C / Ctrl+V: copy / paste the selected nodes (with their internal wires).",
        "Drag a node: move it.",
        'Scroll: zoom. Middle/right-drag: pan. "0": reset view. Home: show all nodes (also '
        "with a right-click on empty space).",
        "After a node is added, the view zooms out by itself until all of them fit, but not "
        "below 60 %, where the titles can just be read. Then it moves to the new node.",
    ]),
    ("Tidying (Blueprint-style)", [
        '"Q": straighten the selection (wires run straight) AND space it evenly from left '
        "to right.",
        "Shift+W / Shift+S: align top / bottom edges.",
        "Shift+A / Shift+D: align left / right edges.",
        "Right after Q / Shift+WASD: the ARROW keys tune the spacing (Left/Right = "
        "horizontal gap, Up/Down = vertical) until you click.",
        '"C": frame the selection. "T": add a comment note.',
        "Ctrl+V with an image on the clipboard (or right-click > Paste image): drop a "
        "picture on the canvas - a sketch, a spectrum, a screenshot. The file is copied into "
        "the project's WORKFLOW_IMG folder, so the graph stays portable; drag its corner to "
        "resize, double-click to open it full size.",
    ]),
    ("Running", [
        "Generate only (grey): expand to calcs, don't launch.",
        "Run pipeline (amber): launch automatically; keep app open.",
        "Submit unattended (green): hand to SLURM; app can close.",
        "Refresh (blue, F5): update status + show result buttons.",
        "Select a node first: run only that network.",
    ]),
    ("Good to know", [
        "Ctrl+Z / Ctrl+Y: undo / redo graph edits. The calculations made by Generate are undone "
        "on the Calculations tab.",
        "A node that has run locks its recipe and can't be deleted (delete its calcs first). "
        "Report nodes stay editable.",
        "A Combine that feeds a calculation must have a NAME, a charge and a multiplicity: "
        "the merged molecule is named after it, so a name you chose keeps re-runs pointing "
        "at the same results instead of making new molecules. The editor walks you to the "
        "empty box.",
        "Only geometries a calculation actually runs on appear in the Molecules tab. "
        "Intermediate Transform steps are written to TRANSFORM/ as files you can inspect, "
        "but aren't added as molecules.",
    ]),
]


def show_node_graphs(parent):
    # type: (tk.Misc) -> tk.Toplevel
    return show_help(
        parent, "Node graphs - help", "Workflow node graph editor",
        "Build a pipeline by adding nodes and wiring their pins. The graph runs from left to "
        "right: what comes out of a node goes into the nodes it is connected to.", NODE_GRAPHS,
        "The editor borrows its feel and several of its keys from Unreal Engine 5's Blueprints "
        "and from KNIME.")
