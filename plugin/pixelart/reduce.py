"""Step 3, reduce: the subject is fitted to a canvas and made small, by one of the methods of catalogue.py.

Fitting is the same for every method. The box of the subject is the box of everything that is opaque enough, in all the frames together,
so that an animation keeps its frames in place; it is scaled, aspect kept, to the room that the canvas leaves inside its margins; it
stands on the ground line (the bottom margin) and is centred between the sides. With only a height (or only a width) in "size", the
other side follows from the box. Settings of the chain: size, margin (a number, or left, right, top, bottom), anchor (bottom, center, top).
A method that finds its own size (grid) is run on the whole picture first and the small result is what is cropped and placed, on a canvas
just large enough with the margins: "size" is then only a limit, and there is a warning if the result passes it.

The numbers say enough to map a point of the small picture back to the large one (kc-fix does it to retouch the large picture where the small one was marked): "from" (the large
picture), "subject_box" (the box that was cut, in the large picture for a fixed size and in the small whole-picture grid for a method that finds its own size, which "subject_box_in"
says), "drawn" (the size of the subject on the small canvas), "placed_at" (where its corner is on the canvas), "to" (the canvas), and for the grid also "cell", "phase", "first_cell_at" and "cells".

The three methods all take (picture, size, settings, learned) and give (picture, numbers); the picture is RGBA with straight alpha.
Their settings are the ones of the "reduce" step: alpha_threshold (128: a pixel is opaque if its alpha reaches it; null keeps the alpha
that comes out of the method), colours (dominant: how many clusters of colour are looked for in an area, 3), min_coverage (dominant and
grid: how much of an area must be opaque for its pixel to be, 0.5), min_cell, max_cell, min_confidence (grid: 3, 64, 0.2: measured on real pictures, those drawn in squares give 0.22 to 0.44 and those that are not give 0.12 at most).
"""

from __future__ import annotations

import math

import numpy as np

from . import catalogue, colour
from .errors import ChainError, Refused

_BOX_ALPHA = 8
_LARGEST_RESULT = 2048
DEFAULTS = {"method": "average", "alpha_threshold": 128, "colours": 3, "min_coverage": 0.5, "min_cell": 3.0, "max_cell": 64.0, "min_confidence": 0.2}


def apply(frames: "list[np.ndarray]", settings: dict, context: dict) -> "tuple[list[np.ndarray], dict, list[str]]":
    options = {**DEFAULTS, **settings}
    chain = context["chain"]
    name = context.get("method") or options["method"]
    if name not in catalogue.METHODS:
        raise ChainError(f'reduce: there is no method "{name}"; the methods are: {", ".join(catalogue.METHODS)}')
    method = catalogue.METHODS[name]
    lacking = catalogue.missing(method)
    if lacking:
        raise ChainError(f'reduce: the method "{name}" needs {", ".join(lacking)}, which is not installed in this environment')
    run, learn = catalogue.load(method.run), catalogue.load(method.learn) if method.learn else None
    learned = learn(frames, options) if learn else {}
    warnings: "list[str]" = []
    numbers: dict = {"method": name, "from": [frames[0].shape[1], frames[0].shape[0]]}
    if method.fixed_size:
        box = _box(frames)
        plan = _plan(chain, box)
        small, per_frame = [], []
        for frame in frames:
            piece = frame[box[1] : box[3], box[0] : box[2]]
            made, said = run(piece, (plan["width"], plan["height"]), options, learned)
            small.append(made)
            per_frame.append(said)
        result = [_placed(made, plan) for made in small]
        numbers.update({"subject_box": box, "subject_box_in": "large", "scale": round(plan["scale"], 4), "drawn": [plan["width"], plan["height"]], "placed_at": list(_offset(small[0].shape, plan))})
    else:
        pictures, per_frame = [], []
        for frame in frames:
            made, said = run(frame, None, options, learned)
            pictures.append(made)
            per_frame.append(said)
        box = _box(pictures)
        pieces = [made[box[1] : box[3], box[0] : box[2]] for made in pictures]
        plan, note = _plan_whole(chain, box)
        if note:
            warnings.append(note)
        result = [_placed(piece, plan) for piece in pieces]
        numbers.update({"subject_box": box, "subject_box_in": "small", "scale": 1, "drawn": [plan["width"], plan["height"]], "placed_at": list(_offset(pieces[0].shape, plan))})
    numbers["to"] = [result[0].shape[1], result[0].shape[0]]
    numbers.update(_merged(per_frame))
    return result, numbers, warnings


def _merged(per_frame: "list[dict]") -> dict:
    """The numbers of the frames as the numbers of the picture: one frame says its own, several say the same where they agree and a list where they differ."""
    if len(per_frame) == 1:
        return per_frame[0]
    merged: dict = {}
    for key in per_frame[0]:
        values = [said[key] for said in per_frame]
        merged[key] = values[0] if all(value == values[0] for value in values) else values
    return merged


def _box(frames: "list[np.ndarray]") -> "list[int]":
    """The smallest box, left, top, right, bottom (excluded), that holds everything that is opaque enough in every frame."""
    seen = np.zeros(frames[0].shape[:2], bool)
    for frame in frames:
        seen |= frame[..., 3] >= _BOX_ALPHA
    if not seen.any():
        raise ChainError("reduce: nothing is left of the picture to make small (everything is clear)")
    ys, xs = np.nonzero(seen)
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def _margins(chain: dict) -> "tuple[int, int, int, int]":
    margin = chain.get("margin", 0)
    if isinstance(margin, dict):
        return tuple(int(margin.get(side, 0)) for side in ("left", "top", "right", "bottom"))  # type: ignore[return-value]
    return (int(margin),) * 4  # type: ignore[return-value]


def _plan(chain: dict, box: "list[int]") -> dict:
    """The canvas, and where on it the subject goes and how large it is drawn, for a method with a fixed size."""
    size = chain.get("size") or {}
    if not size:
        raise ChainError('reduce: the size is missing: say it in "size", like {"height": 32}')
    left, top, right, bottom = _margins(chain)
    box_width, box_height = box[2] - box[0], box[3] - box[1]
    height, width = size.get("height"), size.get("width")
    inner_h = None if height is None else int(height) - top - bottom
    inner_w = None if width is None else int(width) - left - right
    if (inner_h is not None and inner_h < 1) or (inner_w is not None and inner_w < 1):
        raise ChainError("reduce: the margins leave no room in the size")
    if inner_h is not None and inner_w is not None:
        scale = min(inner_w / box_width, inner_h / box_height)
    else:
        scale = inner_h / box_height if inner_h is not None else inner_w / box_width  # type: ignore[operator]
    drawn_w, drawn_h = max(1, round(box_width * scale)), max(1, round(box_height * scale))
    if inner_h is not None:
        drawn_h = min(drawn_h, inner_h)
    if inner_w is not None:
        drawn_w = min(drawn_w, inner_w)
    canvas_w = int(width) if width is not None else drawn_w + left + right
    canvas_h = int(height) if height is not None else drawn_h + top + bottom
    if max(canvas_w, canvas_h) > _LARGEST_RESULT:
        raise ChainError(f"reduce: a size of {canvas_w} by {canvas_h} is not small: at most {_LARGEST_RESULT} on a side")
    return {"width": drawn_w, "height": drawn_h, "canvas": (canvas_w, canvas_h), "margin": (left, top, right, bottom), "anchor": chain.get("anchor", "bottom"), "scale": scale}


def _plan_whole(chain: dict, box: "list[int]") -> "tuple[dict, str | None]":
    """The same for a method that has made its own size: the canvas is just large enough for the result and the margins, and "size" is only a limit, which is warned about if it is passed.

    A method like this decides how large a pixel is by what it finds in the picture, so scaling it to a size would undo what it is for.
    """
    left, top, right, bottom = _margins(chain)
    width, height = box[2] - box[0], box[3] - box[1]
    need_w, need_h = width + left + right, height + top + bottom
    size = chain.get("size") or {}
    canvas_w, canvas_h = need_w, need_h
    note = None
    if (size.get("width") and need_w > int(size["width"])) or (size.get("height") and need_h > int(size["height"])):
        note = f"the squares that were found make a picture of {need_w} by {need_h} with the margins, larger than the size asked; it is kept as it is, nothing was scaled"
    return {"width": width, "height": height, "canvas": (canvas_w, canvas_h), "margin": (left, top, right, bottom), "anchor": chain.get("anchor", "bottom"), "scale": 1.0}, note


def _offset(shape: "tuple[int, ...]", plan: dict) -> "tuple[int, int]":
    """Where the corner of the small subject (height, width, ...) is on the canvas: centred between the sides, standing on the bottom margin (or centred, or at the top)."""
    canvas_w, canvas_h = plan["canvas"]
    left, top, right, bottom = plan["margin"]
    height, width = shape[:2]
    x = left + (canvas_w - left - right - width) // 2
    y = {"bottom": canvas_h - bottom - height, "top": top, "center": top + (canvas_h - top - bottom - height) // 2}[plan["anchor"]]
    return x, y


def _placed(small: np.ndarray, plan: dict) -> np.ndarray:
    """The small subject on a clear canvas, where _offset() says."""
    canvas_w, canvas_h = plan["canvas"]
    result = np.zeros((canvas_h, canvas_w, 4), np.uint8)
    height, width = small.shape[:2]
    x, y = _offset(small.shape, plan)
    result[y : y + height, x : x + width] = small
    return result


# Average


def _area_weights(source: int, target: int) -> np.ndarray:
    """A matrix (target, source): how much of each source pixel falls in each target pixel when the line of source pixels is stretched or squeezed to the target; each row adds to 1."""
    edges = np.arange(target + 1) * (source / target)
    low = np.maximum(edges[:-1, None], np.arange(source)[None, :])
    high = np.minimum(edges[1:, None], np.arange(1, source + 1)[None, :])
    return np.clip(high - low, 0, None) / (source / target)


def run_average(picture: np.ndarray, size: "tuple[int, int]", settings: dict, learned: dict) -> "tuple[np.ndarray, dict]":
    """The area average: light, not the bytes, is averaged, and each colour counts as much as it is opaque, so a pixel at the edge does not take a dark halo from the clear part."""
    height, width = picture.shape[:2]
    target_w, target_h = size
    down, across = _area_weights(height, target_h), _area_weights(width, target_w)
    rows = []
    for row in range(target_h):
        used = np.flatnonzero(down[row])
        part = picture[used[0] : used[-1] + 1]
        alpha = part[..., 3:4] / 255.0
        premultiplied = np.concatenate([colour.to_linear(part[..., :3]) * alpha, alpha], axis=-1)
        rows.append(across @ np.tensordot(down[row, used[0] : used[-1] + 1], premultiplied, axes=(0, 0)))
    mixed = np.stack(rows)
    coverage = mixed[..., 3]
    opaque_enough = coverage > 1e-9
    light = np.where(opaque_enough[..., None], mixed[..., :3] / np.maximum(coverage, 1e-9)[..., None], 0.0)
    result = np.zeros((target_h, target_w, 4), np.uint8)
    result[..., :3] = colour.to_bytes(light)
    threshold = settings.get("alpha_threshold")
    if threshold is None or threshold is False:
        result[..., 3] = np.rint(coverage * 255).astype(np.uint8)
        kept = coverage > 0
    else:
        kept = coverage * 255 >= float(threshold)
        result[..., 3] = np.where(kept, 255, 0)
    result[~kept] = 0
    return result, {"opaque_pixels": int(kept.sum())}


# Dominant


def _cells(length: int, count: int) -> "list[tuple[int, int]]":
    """The ranges of source pixels that each of count target pixels covers: never empty, and meeting the next one."""
    scale = length / count
    return [(min(int(math.floor(i * scale)), length - 1), min(max(int(math.floor(i * scale)) + 1, int(math.ceil((i + 1) * scale))), length)) for i in range(count)]


def dominant_colour(rgb: np.ndarray, clusters: int) -> "tuple[int, int, int]":
    """The colour of the largest group among the pixels of rgb (n, 3 bytes): the pixels are grouped by a small k-means in OKLab and the group's mean is returned."""
    keys, counts = np.unique(colour.pack(rgb), return_counts=True)
    colours = colour.unpack(keys)
    if len(keys) == 1:
        return tuple(int(v) for v in colours[0])  # type: ignore[return-value]
    lab = colour.to_lab(colours)
    weights = counts.astype(np.float64)
    if colour.distance(lab, np.average(lab, axis=0, weights=weights)).max() < 0.02:  # one colour with a little noise
        return tuple(int(v) for v in colour.from_lab(np.average(lab, axis=0, weights=weights)))  # type: ignore[return-value]
    labels, centres = colour.kmeans(lab, weights, clusters)
    mass = np.bincount(labels, weights=weights, minlength=len(centres))
    best = int(np.argmax(mass))
    inside = labels == best
    return tuple(int(v) for v in colour.from_lab(np.average(lab[inside], axis=0, weights=weights[inside])))  # type: ignore[return-value]


def _threshold(settings: dict) -> int:
    value = settings.get("alpha_threshold")
    return 1 if value is None or value is False else max(1, int(value))


def run_dominant(picture: np.ndarray, size: "tuple[int, int]", settings: dict, learned: dict) -> "tuple[np.ndarray, dict]":
    """Each small pixel is the dominant colour of the area of the large picture that it covers, and is clear when too little of that area is opaque."""
    height, width = picture.shape[:2]
    target_w, target_h = size
    rows, columns = _cells(height, target_h), _cells(width, target_w)
    result = np.zeros((target_h, target_w, 4), np.uint8)
    threshold, needed, clusters = _threshold(settings), float(settings["min_coverage"]), int(settings["colours"])
    for y, (top, bottom) in enumerate(rows):
        for x, (left, right) in enumerate(columns):
            block = picture[top:bottom, left:right].reshape(-1, 4)
            solid = block[:, 3] >= threshold
            if solid.sum() >= needed * len(block) and solid.any():
                result[y, x, :3] = dominant_colour(block[solid, :3], clusters)
                result[y, x, 3] = 255
    return result, {"opaque_pixels": int((result[..., 3] > 0).sum())}


# Grid


def _profiles(frames: "list[np.ndarray]") -> "tuple[np.ndarray, np.ndarray]":
    """How much the picture changes at each line between two columns (and two rows), added over the frames: entry j is the line between j and j+1."""
    height, width = frames[0].shape[:2]
    across, down = np.zeros(width - 1), np.zeros(height - 1)
    for frame in frames:
        for top in range(0, height, 256):
            block = frame[top : min(top + 257, height)]
            alpha = block[..., 3:4] / 255.0
            feature = np.concatenate([colour.to_lab(block[..., :3]) * alpha, alpha], axis=-1)
            rows = min(256, height - top)
            across += np.sqrt(((feature[:rows, 1:] - feature[:rows, :-1]) ** 2).sum(axis=-1)).sum(axis=0)
            if len(feature) > 1:
                down[top : top + len(feature) - 1] += np.sqrt(((feature[1:] - feature[:-1]) ** 2).sum(axis=-1)).sum(axis=1)
    return across, down


def _scan(profile: np.ndarray, sizes: np.ndarray) -> "tuple[np.ndarray, np.ndarray]":
    """For each cell size the best score of a grid of that size, and where it starts.

    The score is the share of the change that falls exactly on the lines, less what a grid of that size would catch by chance (a small
    grid has many lines and catches much), over what is left of 1: a grid that is right scores near 1, and one that is half the right size
    scores less, having twice the lines for the same change.
    """
    lines = len(profile)
    sharp = profile
    total = sharp.sum()
    recall, phase = np.zeros(len(sizes)), np.zeros(len(sizes))
    for number, size in enumerate(sizes):
        starts = np.arange(0, size, 0.5)
        places = np.rint(starts[:, None] + np.arange(0, int((lines + 1) / size) + 2)[None, :] * size).astype(np.int64) - 1
        found = np.where((places >= 0) & (places < lines), sharp[np.clip(places, 0, lines - 1)], 0.0).sum(axis=1)
        best = int(np.argmax(found))
        recall[number], phase[number] = found[best] / total, starts[best]
    chance = np.minimum(0.9, 2.0 / sizes)  # what a grid of that size catches of a picture whose changes are everywhere
    return (recall - chance) / (1 - chance), phase


def _cleaned(profile: np.ndarray) -> np.ndarray:
    """The profile less the level of noise that every line has: one and a half times what the quietest fifth of the lines show."""
    return np.maximum(profile - 1.5 * np.percentile(profile, 20), 0.0)


def _window_share(profile: np.ndarray, size: float, start: float) -> "tuple[float, float]":
    """How much of the change is within a pixel or so of the lines of the grid, and how much a grid with no relation to the picture would catch."""
    reach = int(min(3, size / 12))
    near = np.zeros(len(profile), bool)
    for line in np.rint(start + np.arange(0, int((len(profile) + 1) / size) + 2) * size).astype(np.int64) - 1:
        near[max(0, line - reach) : max(0, line + reach + 1)] = True
    return float(profile[near].sum() / profile.sum()), (2 * reach + 1) / size


def learn_grid(frames: "list[np.ndarray]", settings: dict) -> dict:
    """Finds the size of the squares and where they start, in both directions, from where the picture changes.

    The change of the picture is measured along every line between two columns and between two rows (OKLab and alpha, over all the frames
    together). A grid of a given cell size and start is good if most of that change is on its lines, so every cell size from min_cell to
    max_cell, by a twentieth of a pixel, is tried at every start, by half a pixel, and the sizes that are best are kept. A size that is twice
    the true one has half the lines in the right place; one that is half the true one has them all, and more: so among the best candidates (sizes
    next to each other are one candidate, represented by its best) the largest is taken. The confidence is how much of the change is within reach of the lines of the grid, beyond what any grid would
    catch by chance, 0 to 1 (the lower of the two directions). Below min_confidence the picture is refused.
    """
    height, width = frames[0].shape[:2]
    low = float(settings["min_cell"])
    high = min(float(settings["max_cell"]), min(width, height) / 4)
    if high < low:
        raise Refused(f"the picture is too small to hold squares of {low} pixels or more: {width} by {height}")
    sizes = np.arange(int(round(low * 20)), int(high * 20) + 1) / 20.0
    across, down = _profiles(frames)
    across, down = _cleaned(across), _cleaned(down)
    if across.sum() <= 0 and down.sum() <= 0:
        raise Refused('the changes in the picture are even everywhere (it is flat, or only noise), so no grid can be found. This is not a picture that was drawn in squares: try "average" or "dominant" with a size')
    found = []
    for profile in (across, down):
        found.append(_scan(profile, sizes) if profile.sum() > 0 else None)
    weights = [across.sum(), down.sum()]
    usable = [i for i in (0, 1) if found[i] is not None and weights[i] >= 0.01 * max(weights)]
    recall = sum(found[i][0] * weights[i] for i in usable) / sum(weights[i] for i in usable)  # type: ignore[index]
    best = recall.max()
    good = np.flatnonzero(recall >= best - 0.02)
    runs = np.split(good, np.flatnonzero(np.diff(good) > 1) + 1)  # sizes next to each other are one candidate: its best
    # Sizes whose scores are the same to two places are equally good: the one nearest to a whole number is taken, as drawn pictures are most often scaled by a whole number.
    pick = int(max((max(run, key=lambda i: (round(float(recall[i]), 2), -abs(sizes[i] - round(sizes[i])))) for run in runs), key=lambda i: sizes[i]))
    size = float(sizes[pick])
    starts, confidence = [0.0, 0.0], []
    for i, profile in enumerate((across, down)):
        if found[i] is None:
            continue
        starts[i] = float(found[i][1][pick])  # type: ignore[index]
        if i in usable:
            share, chance = _window_share(profile, size, starts[i])
            confidence.append(min(1.0, max(0.0, (share - chance) / (1 - chance))))
    value = float(min(confidence))
    learned = {"size": size, "phase": starts, "confidence": round(value, 3), "image": (width, height)}
    if len(usable) == 1:
        learned["note"] = "only one direction has edges"
    if value < float(settings["min_confidence"]):
        raise Refused(
            f"no grid of squares was found in the picture: the best is squares of about {size:g} pixels, but only {value:.0%} sure, and {float(settings['min_confidence']):.0%} is needed. "
            'This is not a picture that was drawn in squares (or it is too blurred): try "average" or "dominant" with a size'
        )
    return learned


def _lines(length: int, size: float, start: float) -> "list[tuple[int, int]]":
    """The cells along one side: from line to line of the grid, the thin ones at the two ends (less than half a cell) left out."""
    marks = sorted({0, length, *(min(length, max(0, int(v))) for v in np.rint(start + np.arange(-1, int(length / size) + 3) * size))})
    cells = [(a, b) for a, b in zip(marks[:-1], marks[1:]) if b - a >= 0.5 * size]
    return cells


def run_grid(picture: np.ndarray, size: None, settings: dict, learned: dict) -> "tuple[np.ndarray, dict]":
    """Each square of the grid becomes one pixel: its dominant colour, taken from the middle of the square (the edges of a square carry the blur and the noise of its neighbours)."""
    height, width = picture.shape[:2]
    columns = _lines(width, learned["size"], learned["phase"][0])
    rows = _lines(height, learned["size"], learned["phase"][1])
    result = np.zeros((len(rows), len(columns), 4), np.uint8)
    threshold, needed, clusters = _threshold(settings), float(settings["min_coverage"]), int(settings["colours"])
    trim = int(learned["size"] * 0.2) if learned["size"] >= 5 else 0
    for y, (top, bottom) in enumerate(rows):
        for x, (left, right) in enumerate(columns):
            block = picture[top + trim : max(top + trim + 1, bottom - trim), left + trim : max(left + trim + 1, right - trim)].reshape(-1, 4)
            solid = block[:, 3] >= threshold
            if solid.sum() >= needed * len(block) and solid.any():
                result[y, x, :3] = dominant_colour(block[solid, :3], clusters)
                result[y, x, 3] = 255
    first = (columns[0][0], rows[0][0])
    return result, {"cell": round(learned["size"], 3), "phase": [round(v, 3) for v in learned["phase"]], "confidence": learned["confidence"], "cells": [len(columns), len(rows)], "first_cell_at": list(first)}
