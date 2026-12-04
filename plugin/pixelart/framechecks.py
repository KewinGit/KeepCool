"""KeepCool's own checks of an animation, from its frames (and, for the checks of partchecks.py, its parts file): where they are told, and what each one marks.

A check looks at the frames of one animation as they are in a round (the reduced ones, if the round was reduced) and says, for the
frames that look wrong, one short sentence with the numbers in it. It only marks: the person judges. Nothing here writes anywhere.
The checks, with their parameters and the defaults used when a rule gives none (the names and the ranges the rules may use are the
ones of keepcool/ownchecks.py, which a test keeps in step with this table):

- silhouette-jump: between neighbouring frames the silhouette moves by more than "shift" of the size of its box (the centre of the box, the
  larger of the two directions), or covers less than "overlap" of the union of the two silhouettes (0.5 and 0.15). A frame that is
  away from both its neighbours while they are close to each other is marked alone; so is a frame with nothing in it, among frames that
  have something. A piece of 3 pixels or fewer is not counted as silhouette here, so that a stray pixel does not make the figure seem to move.
- colours: a colour that only one frame in the middle of the animation has, and the others have in "elsewhere" pixels at most together
  (2); a frame with more than "most_colours" colours (48); pixels whose colour is further than "palette_distance" (4, on the channel that
  differs most) from every colour of the palette of the style, when the item has a style with a palette. Animations with more than
  "pixel_art_up_to" colours (64) in a frame are not pixel art, and are skipped with no marks.
- stray-pixels: pieces of "size" pixels or fewer (2), joined by the corners as well as the sides, apart from the main silhouette, unless
  the same pixels are there in every frame (a drawn detail, not noise).
- mirror: "pairs" ([[a, b], ...], by id or subject): the frames of b must be those of a turned over from left to right. A frame is
  marked, on b, when more than "tolerance" (0.05) of what either holds differs.
- ground: "row" (the number of the row of the ground, from the top, counted from 0): a frame with silhouette pixels below it.

The silhouette is the pixels that are not clear; in an animation with no clear pixel at all, the pixels that differ from the colour of the
corners (the most common of the four). A frame number counts from 0. An animation has at most MOST_MARKS marks for each check: the rest
is told in one more mark, which has no frame.

The pictures are read as hostile input (see pictures.py). Run as: python -m pixelart check JOB.json, which answers
{"results": [{"rule", "items": {id: [{"text", "frame"?}]}, "skipped"?: {id: why}, "problems"?: {id: why it could not be looked at}, "problem"?: why the request could not be run at all}]} for the job
{"animations": {id: {"subject", "frames": [path, ...], "palette": [#hex, ...] or null,
                  "parts"?: path of the parts file, for the checks of partchecks.py, "parts_problem"?: why there is none to give}},
 "requests": [{"rule", "check", "with": {...}, "items": [id, ...]}]}.
"""

from __future__ import annotations

import functools
from collections import Counter
from typing import Callable

import numpy as np

from . import colour, partchecks, pictures
from .components import components
from .errors import ChainError

#: The most marks that one animation gets from one request.
MOST_MARKS = 20

#: What each check uses when a rule does not say.
DEFAULTS: "dict[str, dict]" = {
    "silhouette-jump": {"shift": 0.5, "overlap": 0.15},
    "colours": {"most_colours": 48, "elsewhere": 2, "palette_distance": 4, "pixel_art_up_to": 64},
    "stray-pixels": {"size": 2},
    "mirror": {"pairs": [], "tolerance": 0.05},
    "ground": {"row": None},
}

#: A piece of this many pixels or fewer does not count as part of the silhouette when its movement is measured (a stray pixel would
#: stretch the box and say the figure moved); stray-pixels is the check that tells of them.
_NOISE = 3

#: How far a pixel of an opaque animation may be from the colour of the ground and still be ground, on the channel that differs most: a
#: little noise in the ground (a compressed picture) is not a figure.
_GROUND_TOLERANCE = 3

#: How different two colours of a pixel may be, on the channel that differs most, before a mirror says they are not the same.
_SAME_COLOUR = 24

Mark = "tuple[int | None, str]"


class Animation:
    """The frames of one animation, read when first asked for, with what is worked out from them."""

    def __init__(self, identifier: str, entry: dict) -> None:
        self.id = identifier
        self.subject = entry.get("subject") or identifier
        self.files = entry["frames"]
        self.palette = entry.get("palette")
        self.parts_path = entry.get("parts")  # the parts file of the round, for the checks on parts (partchecks.py)
        self.parts_problem = entry.get("parts_problem")

    @functools.cached_property
    def frames(self) -> "list[np.ndarray]":
        sizes = [pictures.size_of(path) for path in self.files]
        pictures.check_set(sizes, self.id)
        return [pictures.load(path) for path in self.files]

    @functools.cached_property
    def masks(self) -> "list[np.ndarray]":
        """The silhouette of each frame: what is not clear or, with no clear pixel in the animation, what is not the ground.

        The ground is one colour for the whole animation: the commonest colour on the borders of all the frames (a figure that
        touches the border or a corner does not change it), and a pixel within _GROUND_TOLERANCE of it, on the channel that differs most, is ground.
        """
        if any((frame[..., 3] == 0).any() for frame in self.frames):
            return [frame[..., 3] > 0 for frame in self.frames]
        height, width = self.frames[0].shape[:2]
        border = np.zeros((height, width), bool)
        border[0], border[-1], border[:, 0], border[:, -1] = True, True, True, True
        seen = np.concatenate([frame[border][:, :3] for frame in self.frames]).astype(np.int64)
        values, number = np.unique((seen[:, 0] << 16) | (seen[:, 1] << 8) | seen[:, 2], return_counts=True)
        top = int(values[number.argmax()])
        ground = np.array([top >> 16, (top >> 8) & 255, top & 255], np.int16)
        return [np.abs(frame[..., :3].astype(np.int16) - ground).max(axis=-1) > _GROUND_TOLERANCE for frame in self.frames]

    def release(self) -> None:
        """Lets go of the pictures and what was worked out from them; they are read again if asked for."""
        for name in ("frames", "masks", "parts_data"):
            self.__dict__.pop(name, None)


def _number(value: float) -> str:
    """A number of pixels as it is said: no more digits than one, and none if it is whole."""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


# silhouette-jump


def _box(mask: np.ndarray) -> "tuple[int, int, int, int] | None":
    ys, xs = np.nonzero(mask)
    return (int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())) if len(ys) else None


def _move(masks: "list[np.ndarray]", one: int, other: int, settings: dict) -> "tuple[bool, float, float, float] | None":
    """Whether the silhouette goes too far between two frames, how far (the centres, in pixels), the share of the box that is, and the overlap. None if one is empty."""
    a, b = _box(masks[one]), _box(masks[other])
    if a is None or b is None:
        return None
    dy = (b[0] + b[1]) / 2 - (a[0] + a[1]) / 2
    dx = (b[2] + b[3]) / 2 - (a[2] + a[3]) / 2
    height, width = ((a[1] - a[0] + 1) + (b[1] - b[0] + 1)) / 2, ((a[3] - a[2] + 1) + (b[3] - b[2] + 1)) / 2
    share = max(abs(dx) / width, abs(dy) / height)
    union = int((masks[one] | masks[other]).sum())
    overlap = int((masks[one] & masks[other]).sum()) / union
    return share > settings["shift"] or overlap < settings["overlap"], float(np.hypot(dx, dy)), share, overlap


def _without_specks(mask: np.ndarray) -> np.ndarray:
    labels, count = components(mask, eight=True)
    if count < 2:
        return mask
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    if sizes[1:].max() <= _NOISE:
        return mask
    return mask & (sizes[labels] > _NOISE)


def silhouette_jump(animation: Animation, settings: dict, _context: dict) -> "list[Mark]":
    masks = [_without_specks(mask) for mask in animation.masks]
    count = len(masks)
    marks: "list[Mark]" = []
    filled = [bool(mask.any()) for mask in masks]
    if any(filled):
        marks += [(frame, f"frame {frame} has no silhouette, and the others have one") for frame in range(count) if not filled[frame]]
    moves = {i: _move(masks, i, i + 1, settings) for i in range(count - 1)}
    flagged = {i for i, said in moves.items() if said and said[0]}
    for frame in range(1, count - 1):
        if frame - 1 in flagged and frame in flagged:
            across = _move(masks, frame - 1, frame + 1, settings)
            if across is not None and not across[0]:
                before, after = moves[frame - 1], moves[frame]
                if before[2] > settings["shift"] or after[2] > settings["shift"]:  # type: ignore[index]
                    marks.append((frame, f"the silhouette of frame {frame} jumps away: it is {_number(before[1])} px from frame {frame - 1} and {_number(after[1])} px from frame {frame + 1}, which are close to each other"))  # type: ignore[index]
                else:
                    marks.append((frame, f"the silhouette of frame {frame} overlaps only {before[3]:.0%} with the one of frame {frame - 1} and {after[3]:.0%} with the one of frame {frame + 1}, which are alike"))  # type: ignore[index]
                flagged -= {frame - 1, frame}
    for i in sorted(flagged):
        said = moves[i]
        if said[2] > settings["shift"]:  # type: ignore[index]
            marks.append((i + 1, f"the silhouette moves {_number(said[1])} px between frames {i} and {i + 1}"))  # type: ignore[index]
        else:
            marks.append((i + 1, f"the silhouette of frame {i + 1} overlaps only {said[3]:.0%} with the one of frame {i}"))  # type: ignore[index]
    return marks


# colours


def _counts(frame: np.ndarray, mask: np.ndarray) -> "dict[int, int]":
    """How many pixels have each colour (as 0xRRGGBB), among those of the silhouette."""
    seen = frame[mask][:, :3].astype(np.int64)
    packed = (seen[:, 0] << 16) | (seen[:, 1] << 8) | seen[:, 2]
    values, number = np.unique(packed, return_counts=True)
    return {int(v): int(n) for v, n in zip(values, number)}


def _hex(value: int) -> str:
    return f"#{value:06x}"


def _listed(colours: "list[str]", most: int = 3) -> str:
    shown = ", ".join(colours[:most])
    return shown + (f" and {len(colours) - most} more" if len(colours) > most else "")


def colours_check(animation: Animation, settings: dict, _context: dict) -> "list[Mark]":
    counts = [_counts(frame, mask) for frame, mask in zip(animation.frames, animation.masks)]
    if any(len(each) > settings["pixel_art_up_to"] for each in counts):
        raise _Skipped(f"a frame has more than {settings['pixel_art_up_to']} colours, so this is not pixel art")
    marks: "list[Mark]" = []
    total = Counter()
    for each in counts:
        total.update(each)
    for frame, each in enumerate(counts):
        if len(each) > settings["most_colours"]:
            marks.append((frame, f"frame {frame} has {len(each)} colours, more than the {settings['most_colours']} that are allowed"))
        if 0 < frame < len(counts) - 1:
            alone = sorted(c for c, n in each.items() if total[c] - n <= settings["elsewhere"])
            if alone:
                pixels = sum(each[c] for c in alone)
                marks.append((frame, f"{_plural(len(alone), 'colour', 'colours')} in frame {frame} that the other frames do not have ({_listed([_hex(c) for c in alone])}, {_plural(pixels, 'pixel', 'pixels')})"))
        if animation.palette:
            allowed = np.array(animation.palette, np.int64)
            outside = []
            for value, number in sorted(each.items()):
                rgb = np.array([value >> 16, (value >> 8) & 255, value & 255], np.int64)
                if int(np.abs(allowed - rgb).max(axis=1).min()) > settings["palette_distance"]:
                    outside.append((value, number))
            if outside:
                marks.append((frame, f"frame {frame} has {_plural(sum(n for _, n in outside), 'pixel', 'pixels')} of colours that are not in the palette of the style ({_listed([_hex(v) for v, _ in outside])})"))
    return marks


_Skipped = partchecks.Skipped  # the checks on parts say the same thing, from their own module


# stray-pixels


def stray_pixels(animation: Animation, settings: dict, _context: dict) -> "list[Mark]":
    masks = animation.masks
    always = np.logical_and.reduce(masks) if len(masks) > 1 else np.zeros_like(masks[0])
    marks: "list[Mark]" = []
    for frame, mask in enumerate(masks):
        labels, count = components(mask, eight=True)
        if count < 2:
            continue
        sizes = np.bincount(labels.ravel(), minlength=count + 1)[1:]
        main = int(sizes.argmax())
        if sizes[main] <= settings["size"]:
            continue
        small = sizes <= settings["size"]
        small[main] = False
        ys, xs = np.nonzero(small[np.maximum(labels, 1) - 1] & (labels > 0))  # the pixels of all the small pieces at once, in reading order
        if not len(ys):
            continue
        piece = labels[ys, xs]
        pieces, first = np.unique(piece, return_index=True)  # the first pixel of a piece in reading order is its top left
        varies = np.bincount(piece, weights=(~always[ys, xs]).astype(np.float64), minlength=count + 1)[pieces] > 0
        found = [(int(sizes[each - 1]), int(xs[at]), int(ys[at])) for each, at, differs in zip(pieces, first, varies) if differs]
        if found:
            pixels = sum(size for size, _, _ in found)
            places = ", ".join(f"({x}, {y})" for _, x, y in found[:3]) + (f" and {len(found) - 3} more" if len(found) > 3 else "")
            marks.append((frame, f"frame {frame} has {_plural(pixels, 'stray pixel', 'stray pixels')} apart from the silhouette, at x, y: {places}"))
    return marks


# mirror


def _which(animations: "dict[str, Animation]", name: str) -> "Animation | None":
    """The animation that a pair names: by id, else by subject if only one has it."""
    if name in animations:
        return animations[name]
    same = [each for each in animations.values() if each.subject == name]
    return same[0] if len(same) == 1 else None


def mirror(animation: Animation, settings: dict, context: dict) -> "list[Mark]":
    marks: "list[Mark]" = []
    for pair in settings["pairs"]:
        second = _which(context["animations"], pair[1])
        if second is not animation:
            continue
        first = _which(context["animations"], pair[0])
        if first is None or first is animation:
            continue
        if len(first.frames) != len(animation.frames):
            marks.append((None, f"{animation.id} has {len(animation.frames)} frames and {first.id}, which it must mirror, has {len(first.frames)}"))
            continue
        for frame, (one, other) in enumerate(zip(first.frames, animation.frames)):
            if one.shape != other.shape:
                marks.append((frame, f"frame {frame} is {other.shape[1]} by {other.shape[0]} px and the one of {first.id} is {one.shape[1]} by {one.shape[0]}, so it cannot be its mirror"))
                continue
            turned = one[:, ::-1].astype(np.int16)
            seen = first.masks[frame][:, ::-1] | animation.masks[frame]
            differs = (first.masks[frame][:, ::-1] ^ animation.masks[frame]) | (seen & (np.abs(turned - other.astype(np.int16)).max(axis=-1) > _SAME_COLOUR))
            share = int(differs.sum()) / max(int(seen.sum()), 1)
            if share > settings["tolerance"]:
                marks.append((frame, f"frame {frame} is not the mirror of frame {frame} of {first.id}: {share:.0%} of its pixels differ ({int(differs.sum())} px)"))
    return marks


# ground


def ground(animation: Animation, settings: dict, _context: dict) -> "list[Mark]":
    row = settings["row"]
    marks: "list[Mark]" = []
    for frame, mask in enumerate(animation.masks):
        ys = np.nonzero(mask[row + 1 :].any(axis=1))[0] if row + 1 < mask.shape[0] else []
        if len(ys):
            pixels = int(mask[row + 1 :].sum())
            marks.append((frame, f"frame {frame} has {_plural(pixels, 'silhouette pixel', 'silhouette pixels')} below the ground (row {row}), down to row {int(ys.max()) + row + 1}"))
    return marks


CHECKS: "dict[str, Callable[[Animation, dict, dict], list[Mark]]]" = {
    "silhouette-jump": silhouette_jump,
    "colours": colours_check,
    "stray-pixels": stray_pixels,
    "mirror": mirror,
    "ground": ground,
    **partchecks.CHECKS,  # the checks on named parts and points; a rule turns each on
}
DEFAULTS.update(partchecks.DEFAULTS)


# The job


def _settings(request: dict) -> dict:
    name = request["check"]
    if name not in CHECKS:
        raise ChainError(f'"{name}" is not a check of KeepCool (they are {", ".join(CHECKS)})')
    given = request.get("with") or {}
    unknown = [key for key in given if key not in DEFAULTS[name]]
    if unknown:
        raise ChainError(f'{name}: "{unknown[0]}" is not a parameter of it (they are {", ".join(DEFAULTS[name])})')
    settings = {**DEFAULTS[name], **given}
    if name == "ground" and type(settings["row"]) is not int:
        raise ChainError("ground: the row of the ground is needed")
    if name in partchecks.CHECKS:
        partchecks.complete(name, settings)
    return settings


def run(job: dict) -> dict:
    """Runs every request of a job, each animation read once. A request that cannot be run says why, and the others are run."""
    animations = {identifier: Animation(identifier, entry) for identifier, entry in job["animations"].items()}
    results = [{"rule": request["rule"], "items": {}, "skipped": {}} for request in job["requests"]]
    prepared: "list[dict | str]" = []
    for request, result in zip(job["requests"], results):
        try:
            prepared.append(_settings(request))
        except ChainError as error:
            prepared.append(str(error))
            result["problem"] = str(error)
    wanted = list(dict.fromkeys(item for request in job["requests"] for item in request["items"]))
    context = {"animations": animations}
    partners = _partners(job["requests"], prepared, animations)
    for position, identifier in enumerate(wanted):
        for request, result, settings in zip(job["requests"], results, prepared):
            if identifier not in request["items"] or isinstance(settings, str):
                continue
            try:
                marks = CHECKS[request["check"]](animations[identifier], settings, context)
            except _Skipped as why:
                result["skipped"][identifier] = str(why)
                continue
            except (ChainError, OSError, ValueError, ArithmeticError) as error:
                result.setdefault("problems", {})[identifier] = str(error)  # this animation only: the others are looked at and keep their marks
                continue
            if marks:
                marks.sort(key=lambda mark: (mark[0] is None, mark[0] or 0))
                shown = [{"text": text, **({"frame": frame} if frame is not None else {})} for frame, text in marks[:MOST_MARKS]]
                if len(marks) > MOST_MARKS:
                    shown.append({"text": f"and {len(marks) - MOST_MARKS} more marks that are not told here"})
                result["items"][identifier] = shown
        later = set(wanted[position + 1 :])
        keep = later | {first for second in later for first in partners.get(second, ())}
        for name, animation in animations.items():
            if name not in keep:
                animation.release()  # the frames of what is done with are not held while the rest is looked at
    return {"results": results}


def _partners(requests: "list[dict]", prepared: "list[dict | str]", animations: "dict[str, Animation]") -> "dict[str, set[str]]":
    """For each animation that a mirror must match, the ids of the animations it is the mirror of (the first of each pair)."""
    found: "dict[str, set[str]]" = {}
    for request, settings in zip(requests, prepared):
        if request["check"] != "mirror" or isinstance(settings, str):
            continue
        for first, second in settings["pairs"]:
            one, other = _which(animations, first), _which(animations, second)
            if one is not None and other is not None:
                found.setdefault(other.id, set()).add(one.id)
    return found
