"""The methods that make a large picture small, in one table.

Every method has the same shape: a picture and settings in, a picture and numbers out. The table says what each is, and where its
code is as "module:function", resolved only when it is used, so that this file needs nothing (KeepCool itself reads it, without
numpy). To add a method: write the function and add a line here; nothing else changes.

A method that needs a library of somebody else (none of the present ones does) says which in needs, as the names to import, and
its licence in licence; it works only where that library is installed, which is done in the separate environment and only after a yes.
"""

from __future__ import annotations

import importlib
import importlib.util
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Method:
    """One way to make a picture small.

    run(picture, size, settings, learned) -> (picture, numbers): picture is an array of height, width and four bytes (RGBA, straight
    alpha); size is (width, height) of the picture to make, or None for a method that finds its own size (fixed_size False).
    learn(pictures, settings) -> learned, if there is one, looks at all the frames of an animation once, before any of them is
    reduced, so that they are all reduced the same way (it may raise Refused). Both are named "module:function" in the package.
    """

    name: str
    description: str
    run: str
    fixed_size: bool = True
    learn: "str | None" = None
    needs: "tuple[str, ...]" = ()
    licence: "str | None" = None


METHODS: "dict[str, Method]" = {
    method.name: method
    for method in (
        Method(
            "average",
            "area average of the large picture in linear light, colours weighted by how opaque they are: smooth, and blends outline and fill where they meet",
            "pixelart.reduce:run_average",
        ),
        Method(
            "dominant",
            "the colour that most of each area has (a small k-means in OKLab): outlines and fills stay what they are instead of mixing",
            "pixelart.reduce:run_dominant",
        ),
        Method(
            "grid",
            "finds the squares that are already drawn in the picture (their size and where they start) and makes each one a pixel; refuses a picture that has no grid",
            "pixelart.reduce:run_grid",
            fixed_size=False,
            learn="pixelart.reduce:learn_grid",
        ),
    )
}


def load(function: str) -> Callable:
    """The function that a "module:function" names."""
    module, _, name = function.partition(":")
    return getattr(importlib.import_module(module), name)


def missing(method: Method) -> "list[str]":
    """The libraries of others that the method needs and this environment does not have."""
    return [name for name in method.needs if importlib.util.find_spec(name) is None]


def listing() -> "list[dict]":
    """What each method is, for people and for pages. "available" is False when a library it needs is not here."""
    return [
        {
            "name": method.name,
            "description": method.description,
            "fixed_size": method.fixed_size,
            "needs": list(method.needs),
            "licence": method.licence,
            "available": not missing(method),
        }
        for method in METHODS.values()
    ]
