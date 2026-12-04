"""KeepCool's own checks on the named parts and points of an animation: what each marks, and how the parts file is read here.

These are the checks of ownchecks.py that need more than the frames: for each frame, the full mask of every named part and the named
points that the project gives in a parts file (the format "keepcool/parts", see keepcool/parts.py). A rule turns each of them on, naming
the parts or points and the threshold; none is on by default. They run in the same call per round as the checks on frames alone
(framechecks.py, which dispatches to the table CHECKS below), and only mark: the person judges.

- part-disappears: "part", "min_pixels" (1). A frame where the part has fewer than min_pixels pixels while a neighbouring frame has at
  least that many: the first and the last frame without it are marked (the frames where the defect is), each with the neighbour that
  has it.
- part-jump: "part" or "point" (exactly one), "most_px" (6). The centre of the part (the mean of its pixels), or the point, moves further
  than most_px between neighbouring frames; the second frame is marked. A frame where the part is empty or the point is missing says
  nothing about the pairs it is in.
- parts-detached: "parts" ([a, b]), "min_contact" (1). A frame where fewer than min_contact pixels of the two parts overlap or touch
  (pixels of one that are the same as, or next to, even by a corner, a pixel of the other; those of both are counted).
- part-colour: "part", "most_new" (2). Colours of the own pixels of a part (its mask, where the frame is not clear and no other part
  covers it) that no other frame has among its own pixels of that part, in more than most_new pixels together. Not for animations with
  fewer than 3 frames (a colour is in one frame only by chance there), nor with more than 64 colours in a frame (not pixel art): no marks.
- part-flip: "part", "most_degrees" (45). The main axis of the part (from the second moments of its mask, angles modulo 180) turns by
  more than most_degrees between neighbouring frames. A mask that is a point or about as wide as it is long has no axis, and says nothing.
- point-distance: "points" ([a, b]), "most_change_px" (2). The distance between the two points in a frame differs by more than
  most_change_px from its median over the frames that have both; not looked at with fewer than 3 of them.

An animation with no parts file, or whose parts do not fit its frames (another number of frames, or another size: pixel art reduction
changes it), or a rule that names a part or point that the file does not have, is not looked at: the check raises a ChainError that says
why, which framechecks.py makes a problem of that animation only. A frame number counts from 0.

The parts file is read as foreign input: its size is limited before it is read, the shape of what is needed is checked here (the round
checked it fully when it took the file in), and a mask is decoded when asked for and not kept.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Callable

import numpy as np

from . import pictures
from .errors import ChainError

#: The most a parts file may weigh (as in keepcool/parts.py).
MAX_BYTES = 32 * 1024 * 1024

#: Animations with more colours in a frame than this are not pixel art, and part-colour skips them.
PIXEL_ART_UP_TO = 64

#: What each check uses when a rule does not say. None is "not given".
DEFAULTS: "dict[str, dict]" = {
    "part-disappears": {"part": None, "min_pixels": 1},
    "part-jump": {"part": None, "point": None, "most_px": 6},
    "parts-detached": {"parts": None, "min_contact": 1},
    "part-colour": {"part": None, "most_new": 2},
    "part-flip": {"part": None, "most_degrees": 45},
    "point-distance": {"points": None, "most_change_px": 2},
}

#: A mask whose second moments are this close to round (smaller over larger) has no main axis.
_ROUND = 0.8

Mark = "tuple[int | None, str]"


class Skipped(Exception):
    """A check that does not apply to this animation: no marks, and why."""


def _number(value: float) -> str:
    """A number as it is said: one digit after the point at most, and none if it is whole."""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def complete(name: str, settings: dict) -> None:
    """Raises ChainError if what a request gives is not enough for the check: a part or point that is needed and not named."""
    if name == "part-jump":
        if (settings["part"] is None) == (settings["point"] is None):
            raise ChainError("part-jump: give exactly one of the part and the point")
    else:
        for key in ("part", "parts", "points"):
            if key in settings and settings[key] is None:
                raise ChainError(f'{name}: "{key}" is needed')


# The parts file


class Data:
    """The parts file of an animation, as far as these checks need it: names, and for each frame its size, runs of masks and points."""

    def __init__(self, names: "list[str]", frames: "list[dict]") -> None:
        self.names = names
        self.frames = frames
        self.points = {point for frame in frames for point in frame["points"]}

    def mask(self, frame: int, part: str) -> np.ndarray:
        """The mask of a part in a frame: height by width, True inside. A part with no mask in the frame is empty there."""
        width, height = self.frames[frame]["size"]
        flat = np.zeros(width * height, bool)
        at = 0
        for position, run in enumerate(self.frames[frame]["masks"].get(part, ())):
            if position % 2:
                flat[at : at + run] = True
            at += run
        return flat.reshape(height, width)


def _shaped(document: Any) -> "Data":
    """The data of a parts document, or ChainError if it is not shaped as these checks need."""
    bad = ChainError("the parts file is not as the format says (see keepcool/parts), so the check did not run")
    if not isinstance(document, dict) or document.get("format") != "keepcool/parts" or not isinstance(document.get("parts"), list) or not isinstance(document.get("frames"), list):
        raise bad
    names = document["parts"]
    if not all(isinstance(name, str) for name in names):
        raise bad
    frames = []
    for frame in document["frames"]:
        size = frame.get("size") if isinstance(frame, dict) else None
        masks, points = (frame.get("masks", {}), frame.get("points", {})) if isinstance(frame, dict) else (None, None)
        if not (isinstance(size, list) and len(size) == 2 and all(type(each) is int and each >= 1 for each in size) and size[0] * size[1] <= 16 * 1024 * 1024 and isinstance(masks, dict) and isinstance(points, dict)):
            raise bad
        for runs in masks.values():
            if not (isinstance(runs, list) and all(type(run) is int and run >= 0 for run in runs) and sum(runs) <= size[0] * size[1]):
                raise bad
        for point in points.values():  # inside the frame, as the format says: a point far outside would overflow the arithmetic
            if not (isinstance(point, list) and len(point) == 2 and all(type(each) is int for each in point) and 0 <= point[0] < size[0] and 0 <= point[1] < size[1]):
                raise bad
        frames.append({"size": (size[0], size[1]), "masks": masks, "points": {name: (xy[0], xy[1]) for name, xy in points.items()}})
    return Data(names, frames)


def read(animation: Any) -> Data:
    """The parts of an animation, checked to fit its frames. ChainError, in words, if it has none or they cannot be used."""
    if getattr(animation, "parts_problem", None):
        raise ChainError(animation.parts_problem)
    kept = getattr(animation, "parts_data", None)  # read and checked once for all the requests that need it; Animation.release() lets it go
    if kept is not None:
        return kept
    path = getattr(animation, "parts_path", None)
    if not path:
        raise ChainError("it has no parts file, which this check needs (the project gives one next to the frames)")
    try:
        if not os.path.isfile(path):
            raise ChainError("its parts file is not there, so the check did not run")
        with open(path, "rb") as opened:
            raw = opened.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ChainError(f"its parts file is too big ({MAX_BYTES} bytes is the most), so the check did not run")
        data = _shaped(json.loads(raw.decode("utf-8-sig")))
    except ChainError:
        raise
    except (OSError, ValueError, RecursionError):
        raise ChainError("its parts file cannot be read, so the check did not run") from None
    sizes = [pictures.size_of(file) for file in animation.files]
    if len(data.frames) != len(sizes):
        raise ChainError(f"the parts file has {_plural(len(data.frames), 'frame', 'frames')} and the animation has {len(sizes)}, so the parts do not fit and the check did not run")
    for position, (frame, size) in enumerate(zip(data.frames, sizes)):
        if frame["size"] != tuple(size):
            raise ChainError(f"the parts are for frames of {frame['size'][0]} by {frame['size'][1]} pixels and frame {position} is {size[0]} by {size[1]} (a pixel art reduction changes the size), so the parts do not fit and the check did not run")
    animation.parts_data = data
    return data


def _named(data: Data, parts: "list[str]" = (), points: "list[str]" = ()) -> None:  # type: ignore[assignment]
    """ChainError if the file does not have a part or a point that the rule names."""
    for part in parts:
        if part not in data.names:
            raise ChainError(f'the parts file has no part "{part}" (it has: {", ".join(data.names) or "none"})')
    for point in points:
        if point not in data.points:
            raise ChainError(f'the parts file has no point "{point}" in any frame (it has: {", ".join(sorted(data.points)) or "none"})')


# part-disappears


def part_disappears(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, part, least = read(animation), settings["part"], settings["min_pixels"]
    _named(data, [part])
    area = [int(data.mask(frame, part).sum()) for frame in range(len(data.frames))]
    marks: "list[Mark]" = []
    for frame, size in enumerate(area):
        if size >= least:
            continue
        before = area[frame - 1] if frame > 0 and area[frame - 1] >= least else None
        after = area[frame + 1] if frame + 1 < len(area) and area[frame + 1] >= least else None
        if before is not None and after is not None:
            marks.append((frame, f"the {part} is {size} px in frame {frame}, under the {least} px it needs, and {before} px in frame {frame - 1} and {after} px in frame {frame + 1}"))
        elif before is not None:
            marks.append((frame, f"the {part} disappears in frame {frame}: {size} px, and {before} px in frame {frame - 1}"))
        elif after is not None:
            came = "back" if any(each >= least for each in area[:frame]) else "appears"
            marks.append((frame, f"the {part} is missing in frame {frame} ({size} px) and {came} in frame {frame + 1} ({after} px)"))
    return marks


# part-jump


def _centre(mask: np.ndarray) -> "tuple[float, float] | None":
    ys, xs = np.nonzero(mask)
    return (float(xs.mean()), float(ys.mean())) if len(xs) else None


def part_jump(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, part, point = read(animation), settings["part"], settings["point"]
    _named(data, [part] if part else [], [point] if point else [])
    where: "list[tuple[float, float] | None]" = [
        _centre(data.mask(frame, part)) if part else (data.frames[frame]["points"].get(point)) for frame in range(len(data.frames))  # type: ignore[misc]
    ]
    what = f"the {part}" if part else f"the point {point}"
    marks: "list[Mark]" = []
    for frame in range(1, len(where)):
        one, other = where[frame - 1], where[frame]
        if one is None or other is None:
            continue
        distance = math.hypot(other[0] - one[0], other[1] - one[1])
        if distance > settings["most_px"]:
            marks.append((frame, f"{what} moves {_number(distance)} px between frames {frame - 1} and {frame}"))
    return marks


# parts-detached


def _grown(mask: np.ndarray) -> np.ndarray:
    """The mask and every pixel next to it, by a side or a corner."""
    padded = np.pad(mask, 1)
    height, width = mask.shape
    grown = np.zeros_like(mask)
    for dy in range(3):
        for dx in range(3):
            grown |= padded[dy : dy + height, dx : dx + width]
    return grown


def parts_detached(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, (first, second), least = read(animation), settings["parts"], settings["min_contact"]
    _named(data, [first, second])
    marks: "list[Mark]" = []
    for frame in range(len(data.frames)):
        one, other = data.mask(frame, first), data.mask(frame, second)
        touching = int(((one & _grown(other)) | (other & _grown(one))).sum())
        if touching < least:
            empty = [name for name, mask in ((first, one), (second, other)) if not mask.any()]
            why = f" (the {' and the '.join(empty)} {'is' if len(empty) == 1 else 'are'} empty there)" if empty else ""
            marks.append((frame, f"the {first} and the {second} touch in {touching} px in frame {frame}, under the {least} px they need{why}"))
    return marks


# part-colour


def _own_colours(frame: np.ndarray, own: np.ndarray) -> "dict[int, int]":
    seen = frame[own][:, :3].astype(np.int64)
    packed = (seen[:, 0] << 16) | (seen[:, 1] << 8) | seen[:, 2]
    values, number = np.unique(packed, return_counts=True)
    return {int(value): int(count) for value, count in zip(values, number)}


def part_colour(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, part = read(animation), settings["part"]
    _named(data, [part])
    if len(data.frames) < 3:
        return []
    frames = animation.frames
    counts: "list[dict[int, int]]" = []
    for index, frame in enumerate(frames):
        opaque = frame[..., 3] > 0
        if len(_own_colours(frame, opaque)) > PIXEL_ART_UP_TO:
            raise Skipped(f"a frame has more than {PIXEL_ART_UP_TO} colours, so this is not pixel art")
        others = np.zeros(opaque.shape, bool)
        for name in data.names:
            if name != part and name in data.frames[index]["masks"]:
                others |= data.mask(index, name)
        counts.append(_own_colours(frame, data.mask(index, part) & opaque & ~others))
    seen_in: "dict[int, int]" = {}
    for each in counts:
        for colour in each:
            seen_in[colour] = seen_in.get(colour, 0) + 1
    marks: "list[Mark]" = []
    for frame, each in enumerate(counts):
        alone = sorted(colour for colour in each if seen_in[colour] == 1)
        pixels = sum(each[colour] for colour in alone)
        if pixels > settings["most_new"]:
            shown = ", ".join(f"#{colour:06x}" for colour in alone[:3]) + (f" and {len(alone) - 3} more" if len(alone) > 3 else "")
            marks.append((frame, f"the {part} has {_plural(len(alone), 'colour', 'colours')} in frame {frame} that it has in no other frame ({shown}, {_plural(pixels, 'pixel', 'pixels')})"))
    return marks


# part-flip


def _axis(mask: np.ndarray) -> "float | None":
    """The direction of the main axis of a mask, in degrees from 0 up to but not including 180, or None if it has none (too small, or round)."""
    ys, xs = np.nonzero(mask)
    if len(xs) < 2:
        return None
    dx, dy = xs - xs.mean(), ys - ys.mean()
    xx, yy, xy = float((dx * dx).mean()), float((dy * dy).mean()), float((dx * dy).mean())
    spread = math.hypot((xx - yy) / 2, xy)
    larger, smaller = (xx + yy) / 2 + spread, (xx + yy) / 2 - spread
    if larger <= 1e-9 or smaller / larger > _ROUND:
        return None
    return (math.degrees(0.5 * math.atan2(2 * xy, xx - yy))) % 180


def part_flip(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, part = read(animation), settings["part"]
    _named(data, [part])
    axes = [_axis(data.mask(frame, part)) for frame in range(len(data.frames))]
    marks: "list[Mark]" = []
    for frame in range(1, len(axes)):
        one, other = axes[frame - 1], axes[frame]
        if one is None or other is None:
            continue
        turn = abs(other - one) % 180
        turn = min(turn, 180 - turn)
        if turn > settings["most_degrees"]:
            marks.append((frame, f"the {part} turns {_number(turn)} degrees between frames {frame - 1} and {frame}"))
    return marks


# point-distance


def point_distance(animation: Any, settings: dict, _context: dict) -> "list[Mark]":
    data, (first, second) = read(animation), settings["points"]
    _named(data, points=[first, second])
    found: "dict[int, float]" = {}
    for frame, entry in enumerate(data.frames):
        if first in entry["points"] and second in entry["points"]:
            (ax, ay), (bx, by) = entry["points"][first], entry["points"][second]
            found[frame] = math.hypot(ax - bx, ay - by)
    if len(found) < 3:
        return []
    middle = float(np.median(list(found.values())))
    return [
        (frame, f"the distance between the {first} and the {second} is {_number(distance)} px in frame {frame}, and {_number(middle)} px in the median of the animation")
        for frame, distance in found.items()
        if abs(distance - middle) > settings["most_change_px"]
    ]


CHECKS: "dict[str, Callable[[Any, dict, dict], list[Mark]]]" = {
    "part-disappears": part_disappears,
    "part-jump": part_jump,
    "parts-detached": parts_detached,
    "part-colour": part_colour,
    "part-flip": part_flip,
    "point-distance": point_distance,
}
