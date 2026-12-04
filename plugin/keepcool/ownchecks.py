"""The checks of KeepCool itself: the names a rule may use to act as one, and what each may be given.

A rule acts as a check of KeepCool with {"as": "check", "keepcool": "<name>", "with": {...}}, instead of
{"as": "check", "command": "<name of a command of the project>"}: exactly one of the two. What the checks do is in
pixelart/framechecks.py, which needs Pillow and numpy and so runs in the environment of the pixel art chain; here
is only what has to be known without it, so that a rule is checked when it is written. A test keeps the two tables
in step. More checks are more entries in REGISTRY, with their run in the environment (or, for a check that needs no
pictures, here).

"with" is optional unless a check needs something that has no default (the pairs of a mirror, the row of the ground). What a
parameter means, and its default, is told in framechecks.py.

Standard library only; it imports nothing of KeepCool, so that formats.py can use it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

#: Where a check gets its frames from. "frames": the frames of an animation, as they are in the round.
FRAMES = "frames"


@dataclass(frozen=True)
class Own:
    """One check of KeepCool: its name, what it looks at, what it may be given and what it must be given."""

    name: str
    looks_at: str
    summary: str
    params: "dict[str, tuple]" = field(default_factory=dict)
    required: "tuple[str, ...]" = ()


#: Each parameter is ("integer", least, most), ("number", least, most) or ("pairs",).
REGISTRY: "dict[str, Own]" = {
    entry.name: entry
    for entry in (
        Own("silhouette-jump", FRAMES, "the silhouette moves or changes too much between two neighbouring frames", {"shift": ("number", 0.01, 10), "overlap": ("number", 0, 1)}),
        Own(
            "colours",
            FRAMES,
            "a colour that only one frame has, too many colours in a frame, colours outside the palette of the style",
            {"most_colours": ("integer", 1, 4096), "elsewhere": ("integer", 0, 1000), "palette_distance": ("integer", 0, 255), "pixel_art_up_to": ("integer", 1, 4096)},
        ),
        Own("stray-pixels", FRAMES, "a few pixels apart from the silhouette", {"size": ("integer", 1, 64)}),
        Own("mirror", FRAMES, "frames of an animation that are not the mirror of those of another", {"pairs": ("pairs",), "tolerance": ("number", 0, 1)}, required=("pairs",)),
        Own("ground", FRAMES, "silhouette pixels below the row of the ground", {"row": ("integer", 0, 100000)}, required=("row",)),
    )
}

#: The most pairs a mirror may declare.
MOST_PAIRS = 100


def _shown(value: Any) -> str:
    return repr(value)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def problems(name: Any, given: Any) -> "list[str]":
    """What is wrong with the name of a check of KeepCool and the "with" given to it, in words; empty if it is fine. given None is "with" left out."""
    if not _text(name) or name not in REGISTRY:
        return [f'field "acts": "keepcool" must be the name of a check of KeepCool, one of: {", ".join(REGISTRY)}; found {_shown(name)}']
    if given is None:
        given = {}
    if not isinstance(given, dict):
        return [f'field "acts": "with" must be an object, found {_shown(given)}']
    entry, found = REGISTRY[name], []
    for key, value in given.items():
        kind = entry.params.get(key)
        if kind is None:
            found.append(f'field "acts": "{key}" is not a parameter of {name}' + (f" (they are {', '.join(entry.params)})" if entry.params else " (it has none)"))
        elif kind[0] == "pairs":
            found += _pairs_problems(value)
        elif kind[0] == "integer" and not (type(value) is int and kind[1] <= value <= kind[2]):
            found.append(f'field "acts": "{key}" of {name} must be a whole number from {kind[1]} to {kind[2]}, found {_shown(value)}')
        elif kind[0] == "number" and not (type(value) in (int, float) and math.isfinite(value) and kind[1] <= value <= kind[2]):
            found.append(f'field "acts": "{key}" of {name} must be a number from {kind[1]} to {kind[2]}, found {_shown(value)}')
    found += [f'field "acts": {name} needs "{key}" in "with"' for key in entry.required if key not in given]
    return found


def _pairs_problems(value: Any) -> "list[str]":
    if not isinstance(value, list) or not value or len(value) > MOST_PAIRS:
        return [f'field "acts": "pairs" must be a list of 1 to {MOST_PAIRS} pairs, [name, its mirror], found {_shown(value)}']
    bad = [pair for pair in value if not (isinstance(pair, list) and len(pair) == 2 and all(_text(each) for each in pair) and pair[0] != pair[1])]
    if bad:
        return [f'field "acts": each of "pairs" must be two different names of animations (an id or a subject), [name, its mirror], found {_shown(bad[0])}']
    return []
