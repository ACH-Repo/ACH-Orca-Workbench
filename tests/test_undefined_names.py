"""No module of the app may use a name that nothing defines.

Python finds such a name only when the line runs. In a window that is a button
that does nothing: `_edit_geom_spec` used `extprog_mod` without importing it
from 2026-09-07 on, so the constraints window never opened, and no test ran
that line. This check reads every module without running it:

* a name used anywhere that is neither local, nor defined in the module, nor a
  builtin;
* an attribute of one of our own modules (`coords_mod.read_xyz`) that the
  module does not have;
* a method or attribute called on `self` that no class in the app, and no
  Tkinter base class, defines.

Standard library only, so it runs wherever the tests run.
"""

import ast
import builtins
import importlib
import os
import symtable

import pytest

import orca_workbench

PKG = os.path.dirname(os.path.abspath(orca_workbench.__file__))
ALWAYS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__path__",
    "__loader__", "__builtins__", "__class__", "__module__", "__qualname__",
    "__annotations__"}


def _modules():
    out = []
    for folder, _dirs, names in os.walk(PKG):
        if "__pycache__" in folder:
            continue
        for name in sorted(names):
            if name.endswith(".py"):
                out.append(os.path.join(folder, name))
    return sorted(out)


def undefined_names(source, filename="<text>"):
    """[(line, name), ...] for every name `source` uses and nothing defines."""
    top = symtable.symtable(source, filename, "exec")
    module_names = {s.get_name() for s in top.get_symbols()
                    if s.is_assigned() or s.is_imported() or s.is_namespace()}
    missing = set()

    def walk(table):
        for s in table.get_symbols():
            # `global x` followed by an assignment defines x in the module.
            if table.get_type() != "module" and s.is_declared_global() and s.is_assigned():
                module_names.add(s.get_name())
        for child in table.get_children():
            walk(child)

    def check(table):
        is_top = table.get_type() == "module"
        for s in table.get_symbols():
            name = s.get_name()
            if not s.is_referenced() or name in ALWAYS or name in module_names:
                continue
            if is_top or s.is_global():
                missing.add(name)
        for child in table.get_children():
            check(child)

    walk(top)
    check(top)
    if not missing:
        return []
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if isinstance(node, ast.Name) and node.id in missing \
                and isinstance(node.ctx, ast.Load):
            found.append((node.lineno, node.id))
    return sorted(set(found))


def _our_module_aliases(tree):
    """{local name: module object} for every orca_workbench module the source
    imports, wherever the import stands."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module \
                and node.module.split(".")[0] == "orca_workbench" and not node.level:
            for a in node.names:
                try:
                    mod = importlib.import_module(node.module + "." + a.name)
                except ImportError:
                    continue
                out[a.asname or a.name] = mod
    return out


def missing_module_attributes(source, filename="<text>"):
    """[(line, "alias.name"), ...] where one of our modules lacks `name`."""
    tree = ast.parse(source, filename)
    aliases = _our_module_aliases(tree)
    # A local variable may reuse the alias; then this says nothing about it.
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            aliases.pop(node.id, None)
        elif isinstance(node, ast.arg):
            aliases.pop(node.arg, None)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = aliases.get(node.value.id)
            if mod is not None and not hasattr(mod, node.attr):
                out.append((node.lineno, "{}.{}".format(node.value.id, node.attr)))
    return sorted(set(out))


def _attributes_defined_in_the_app():
    """Every name that could be an attribute of an object in this app: methods,
    class attributes, anything assigned to `<something>.name`, names set through
    setattr(..., "name", ...), and everything Tkinter widgets bring along."""
    import tkinter as tk
    from tkinter import simpledialog, ttk
    names = {"master", "tk", "children"}      # set on every widget by tkinter itself
    for cls in (tk.Tk, tk.Toplevel, tk.Canvas, tk.Text, tk.Listbox, tk.Menu, ttk.Frame, ttk.Treeview,
                ttk.Entry, ttk.Combobox, simpledialog.Dialog, dict, list, object, Exception):
        names.update(dir(cls))
    for path in _modules():
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        names.add(item.name)
                    elif isinstance(item, ast.Assign):
                        for t in item.targets:
                            for n in ast.walk(t):
                                if isinstance(n, ast.Name):
                                    names.add(n.id)
                                    if n.id == "__slots__":
                                        names.update(ast.literal_eval(item.value))
                    elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                        names.add(item.target.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                names.add(node.attr)
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setattr" \
                    and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                names.add(node.args[1].value)
    return names


def missing_self_attributes(source, known, filename="<text>"):
    """[(line, "self.name"), ...] for names on `self` that nothing defines."""
    out = []
    for node in ast.walk(ast.parse(source, filename)):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) \
                and isinstance(node.value, ast.Name) and node.value.id == "self" \
                and node.attr not in known:
            out.append((node.lineno, "self." + node.attr))
    return sorted(set(out))


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


@pytest.mark.parametrize("path", _modules(), ids=lambda p: os.path.relpath(p, PKG))
def test_every_name_is_defined(path):
    src = _read(path)
    assert undefined_names(src, path) == []
    assert missing_module_attributes(src, path) == []


def test_every_self_attribute_is_defined():
    known = _attributes_defined_in_the_app()
    bad = {}
    for path in _modules():
        found = missing_self_attributes(_read(path), known, path)
        if found:
            bad[os.path.relpath(path, PKG)] = found
    assert bad == {}


# ------------------------------------------------ the check itself

def test_the_check_sees_the_bug_it_was_written_for():
    src = ("import os\n"
           "class T:\n"
           "    def edit(self):\n"
           "        return extprog_mod.program_path(os.sep)\n")
    assert undefined_names(src) == [(4, "extprog_mod")]


def test_the_check_accepts_ordinary_code():
    src = ("import os as o\n"
           "from typing import List\n"
           "G = 1\n"
           "def f(a, *b, **c):\n"
           "    global LATER\n"
           "    LATER = a\n"
           "    try:\n"
           "        x = [i for i in b if i]\n"
           "    except ValueError as e:\n"
           "        raise KeyError(e)\n"
           "    def g():\n"
           "        return x, G, LATER, o.sep, __file__, len(c)\n"
           "    return g\n"
           "class A:\n"
           "    k = 1\n"
           "    def m(self):\n"
           "        return super().m(), List\n")
    assert undefined_names(src) == []


def test_module_attribute_check():
    src = ("from orca_workbench.core import coords as c\n"
           "def f():\n"
           "    return c.read_xyz, c.no_such_function\n")
    assert missing_module_attributes(src) == [(3, "c.no_such_function")]


def test_self_attribute_check():
    src = "class A:\n    def f(self):\n        return self.f, self.gone\n"
    assert missing_self_attributes(src, {"f"}) == [(3, "self.gone")]
