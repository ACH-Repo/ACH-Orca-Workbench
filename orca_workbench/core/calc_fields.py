"""What one calculation is made of, for editing one or several at a time.

The section "Edit selected calculations" shows one value per field. `common()`
gives it, or DIFFERS. What a calculation starts from or waits for is another
calculation of the same molecule, so for several calculations the choice is a
recipe ("the OPT of each molecule"): `source_options()`.
"""

from typing import Callable, Dict, List, Optional, Tuple

DIFFERS = object()


def common(values):
    # type: (list) -> object
    """The value they all have, or DIFFERS."""
    values = list(values)
    return values[0] if values and all(v == values[0] for v in values) else DIFFERS


def geometry_mode(calc):
    # type: (object) -> str
    """'initial', 'parent' or 'file'."""
    kind = (calc.geometry_source or "initial").split(":", 1)[0]
    return kind if kind in ("parent", "file") else "initial"


def followers(calc, everyone):
    # type: (object, list) -> set
    """Ids of the calculations that come after `calc`, at any distance: those that take
    its geometry and those that wait for a condition on it."""
    out, todo = set(), [calc.id]
    while todo:
        cur = todo.pop()
        for c in everyone:
            if c.id not in out and cur in (c.parent_id, (c.gate or {}).get("source")):
                out.add(c.id)
                todo.append(c.id)
    return out


def source_options(calcs, everyone, kind_of):
    # type: (list, list, Callable) -> List[Tuple[str, Dict[str, str]]]
    """[(text, {id of a calc: id of its source}), ...], the optimisations first.

    For one calculation each other one of its molecule; for several each recipe, and
    then every calculation gets the one of its own molecule, of its own category if
    there is one. The text says if some of them have none."""
    found = {}      # type: Dict[tuple, Dict[str, str]]
    for c in calcs:
        later = followers(c, everyone) | {c.id}
        near = [o for o in everyone
                if o.molecule_filename == c.molecule_filename and o.id not in later]
        near.sort(key=lambda o: o.category != c.category)
        for o in near:
            key = (kind_of(o), o.recipe_name, o.id if len(calcs) == 1 else "")
            found.setdefault(key, {}).setdefault(c.id, o.id)
    by_id = {c.id: c for c in everyone}
    out, seen = [], {}
    for (kind, recipe, one), mapping in sorted(
            found.items(), key=lambda kv: not kv[0][0].upper().startswith("OPT")):
        text = "{}  {}".format(kind, recipe)
        if one:
            text += "  ({})".format(by_id[one].category)
        elif len(mapping) < len(calcs):
            text += "  (for {} of {})".format(len(mapping), len(calcs))
        seen[text] = seen.get(text, 0) + 1
        if seen[text] > 1:
            text += "  no. {}".format(seen[text])
        out.append((text, mapping))
    return out


def chosen_option(options, current):
    # type: (list, Dict[str, Optional[str]]) -> object
    """The text of the option that describes `current` ({id: id of the source or None}),
    "" if none of them has a source, else DIFFERS."""
    if not any(current.values()):
        return ""
    for text, mapping in options:
        if all(mapping.get(i) == source for i, source in current.items()):
            return text
    return DIFFERS


def option_for_condition(options, predicate, current):
    # type: (list, str, Dict[str, Optional[str]]) -> Optional[str]
    """Which calculation a new condition most likely asks about: a FREQ for one about
    frequencies, else the one the geometry comes from."""
    if "freq" in predicate:
        for text, _mapping in options:
            if text.upper().startswith("FREQ"):
                return text
    now = chosen_option(options, current)
    if now not in ("", DIFFERS):
        return now      # type: ignore
    return options[0][0] if options else None


def set_geometry(calc, mode, source=None, path=""):
    # type: (object, str, Optional[str], str) -> None
    """Where the geometry comes from. Without a parent there are no orbitals of one."""
    if mode == "parent" and source:
        if calc.orbital_source:
            calc.orbital_source = "parent:" + source
        calc.parent_id, calc.geometry_source = source, "parent:" + source
        return
    if geometry_mode(calc) == "parent":
        calc.parent_id = calc.orbital_source = None
    calc.geometry_source = "file:" + path if mode == "file" and path else "initial"


def left_out_text(reasons, n_all):
    # type: (List[str], int) -> str
    """Why some of the `n_all` selected ones are not changed. `reasons`: one word for
    each of them, e.g. "finished"."""
    if not reasons:
        return ""
    if n_all == 1:
        return "This one is {}, so it cannot be changed.".format(reasons[0])
    counts = {}      # type: Dict[str, int]
    for r in reasons:
        counts[r] = counts.get(r, 0) + 1
    why = " and ".join("{} {}".format(n, r) for r, n in counts.items())
    if len(reasons) == n_all:
        return "None of these can be changed: {}.".format(why)
    return "Changes go to {} of the {} selected. Left out: {}.".format(
        n_all - len(reasons), n_all, why)
