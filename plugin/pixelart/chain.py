"""The chain: the steps, in order, over the frames of each picture, and the files they write.

A job (see __main__.py) lists pictures; a picture is one frame, or the frames of an animation, which go through every step together.
The steps and what they do are in background.py, subject.py, reduce.py, palette.py and clean.py; each is
apply(frames, settings, context) -> (frames, numbers, warnings). A step that is not in "steps" of the settings, or is false there,
does not run; "only" says which of them this run may do (the others are run by someone else, such as a command of the project that
stands in for one).

The settings are the ones a style or a recipe writes under "pixel", merged: size, margin, anchor, steps. See keepcool/pixel.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from . import background, clean, palette, pictures, reduce, subject
from .errors import ChainError, Refused

STEPS = {"background": background, "subject": subject, "reduce": reduce, "palette": palette, "clean": clean}


def step_settings(settings: dict, name: str) -> "dict | None":
    """The settings of a step, or None if it is off: absent, false and null are off, true is on with the defaults."""
    value = (settings.get("steps") or {}).get(name)
    if value is None or value is False:
        return None
    if value is True:
        return {}
    if not isinstance(value, dict):
        raise ChainError(f'steps.{name} must be an object, true or false, found {value!r}')
    return value


def run_picture(frames: "list[np.ndarray]", settings: dict, only: "list[str] | None", method: "str | None") -> "tuple[list[np.ndarray], dict, list[str]]":
    """The frames of one picture through the steps. Raises Refused if a step will not go on."""
    context: dict = {"chain": settings, "method": method}
    numbers: dict = {}
    warnings: "list[str]" = []
    for name, module in STEPS.items():
        step = step_settings(settings, name)
        if (only is not None and name not in only) or step is None:
            continue
        frames, said, told = module.apply(frames, step, context)
        numbers[name] = said
        warnings += told
    return frames, numbers, warnings


def run(job: dict) -> dict:
    """Does a job: reads each picture, runs the steps, writes the small pictures into the folder of the job. Returns what happened to each."""
    out = Path(job["out"])
    settings = job.get("settings") or {}
    results = []
    for picture in job["pictures"]:
        files = picture["frames"]
        for entry in files:
            pictures.size_of(entry["file"])
        pictures.check_set([pictures.size_of(entry["file"]) for entry in files], picture["name"])
        frames = [pictures.load(entry["file"]) for entry in files]
        result: dict = {"name": picture["name"], "files": [], "numbers": {}, "warnings": [], "refused": None}
        try:
            frames, result["numbers"], result["warnings"] = run_picture(frames, settings, job.get("only"), job.get("method"))
        except Refused as refusal:
            result["refused"] = str(refusal)
            results.append(result)
            continue
        for entry, small in zip(files, frames):
            target = out / entry["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            pictures.save(target, small)
            result["files"].append({"name": entry["name"], "file": os.fspath(target)})
        results.append(result)
    return {"pictures": results}
