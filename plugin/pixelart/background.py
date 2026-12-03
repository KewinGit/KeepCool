"""Step 1, background: the ground of the large picture, before it is made small.

A generator draws its subject on a ground of one colour, or of a few. The colours of the ground are read from the border of the picture,
every pixel that is near one of them (the distance in OKLab, "tolerance") and joined to the border through pixels like it is ground, and
the ground becomes clear. Ground that is not joined to the border (the inside of a ring, between the legs) stays unless "holes" is on.

The pixels at the foot of the subject, where it is blended with the ground, are not just cut off or kept: for each of them the colour of the
subject next to it is estimated, and its share of the blend (its alpha) from where it lies between that colour and the ground. It is
kept with the colour of the subject and that alpha, so no rim of the ground colour is left, which a cut would leave as a halo once
the picture is small.

If the border is not of one colour, or of the few colours given, to the extent that "uniform" asks, nothing is cut: the picture is left as it
is, with a warning. (A subject that touches the border over more than a tenth of it makes it so: lower "uniform".) A picture that already has some clear pixel is left alone too, and so are all the frames of an animation if one has.
All the frames of an animation share one decision: the colours of the ground are read from all their borders together.

Settings: tolerance (0.07, OKLab distance), uniform (0.9, the share of the border that the ground colours must cover), colours (a list
of #hex, instead of reading them), max_colours (1, how many colours of ground to look for), holes (false), soft (2, how many pixels
from the ground a blend may reach), min_hole (4, pixels, the smallest hole taken away).
"""

from __future__ import annotations

import numpy as np

from . import colour
from .components import box_sums, components, grown
from .errors import ChainError

DEFAULTS = {"tolerance": 0.07, "uniform": 0.9, "colours": None, "max_colours": 1, "holes": False, "soft": 2, "min_hole": 4}


def apply(frames: "list[np.ndarray]", settings: dict, context: dict) -> "tuple[list[np.ndarray], dict, list[str]]":
    options = {**DEFAULTS, **settings}
    if any((frame[..., 3] < 255).any() for frame in frames):
        return frames, {"skipped": "the picture already has transparency"}, []
    tolerance = float(options["tolerance"])
    if tolerance <= 0:
        raise ChainError('background: "tolerance" must be more than 0')
    labs = [colour.to_lab(frame[..., :3]) for frame in frames]
    ring = _ring(frames[0].shape[0], frames[0].shape[1])
    border = np.concatenate([lab[ring] for lab in labs])
    if options["colours"]:
        grounds = np.array([colour.to_lab(np.array(colour.parse_hex(text, 'background: a colour of "colours"'), np.uint8)) for text in options["colours"]])
    else:
        grounds = _read_grounds(border, tolerance, int(options["max_colours"]), float(options["uniform"]))
    coverage = float((_gap(border, grounds) <= tolerance).mean())
    names = [colour.hex_of(colour.from_lab(g)) for g in grounds]
    if coverage < float(options["uniform"]):
        message = (
            f"the border is not uniform enough to tell the ground: {coverage:.0%} of it is within {tolerance} of {len(grounds)} colour(s), {float(options['uniform']):.0%} is needed; "
            'the picture is left as it is. Raise "tolerance" or "max_colours", give "colours", or take the ground out with a command of the project'
        )
        return frames, {"skipped": "the border is not uniform", "coverage": round(coverage, 3), "ground": names}, [message]
    result, removed, soft_pixels, holes = [], 0.0, 0, 0
    for frame, lab in zip(frames, labs):
        made, share, soft, hole = _cut(frame, lab, grounds, options)
        result.append(made)
        removed, soft_pixels, holes = removed + share, soft_pixels + soft, holes + hole
    warnings = []
    if all(not (frame[..., 3] > 0).any() for frame in result):
        return frames, {"skipped": "the ground colour covers the whole picture", "ground": names}, ["the colour of the border covers the whole picture, so nothing was cut; check the tolerance"]
    numbers = {"ground": names, "coverage": round(coverage, 3), "removed": round(removed / len(frames), 4), "soft_pixels": soft_pixels, "holes": holes}
    return result, numbers, warnings


def _ring(height: int, width: int) -> np.ndarray:
    """The pixels of the border, a ring about one in a hundred of the side thick."""
    thick = int(min(8, max(1, round(0.01 * min(height, width)))))
    mask = np.zeros((height, width), bool)
    mask[:thick], mask[-thick:], mask[:, :thick], mask[:, -thick:] = True, True, True, True
    return mask


def _gap(lab: np.ndarray, grounds: np.ndarray) -> np.ndarray:
    """The distance from each colour of lab to the nearest ground."""
    return np.min([colour.distance(lab, ground) for ground in grounds], axis=0)


def _read_grounds(border: np.ndarray, tolerance: float, most: int, uniform: float) -> np.ndarray:
    """The colours of the border: the colour that most of it has, then the one that most of what is left has, until the border is covered or there are as many as asked."""
    found, left = [], border
    for _ in range(max(1, most)):
        cells, counts = np.unique(np.round(left / tolerance), axis=0, return_counts=True)
        seed = left[np.argmax(np.all(np.round(left / tolerance) == cells[np.argmax(counts)], axis=1))]  # a colour of the busiest cell of a grid as coarse as the tolerance
        near = colour.distance(left, seed) <= tolerance
        found.append(left[near].mean(axis=0))
        left = left[~near]
        if len(left) <= (1 - uniform) * len(border):
            break
    return np.array(found)


def _cut(frame: np.ndarray, lab: np.ndarray, grounds: np.ndarray, options: dict) -> "tuple[np.ndarray, float, int, int]":
    tolerance = float(options["tolerance"])
    near = _gap(lab, grounds) <= tolerance
    labels, count = components(near)
    on_border = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    ground = np.isin(labels, on_border[on_border > 0])
    holes = 0
    if options["holes"]:
        inner = near & ~ground
        pieces, number = components(inner)
        sizes = np.bincount(pieces.ravel(), minlength=number + 1)
        big = np.flatnonzero(sizes >= int(options["min_hole"]))
        big = big[big > 0]
        holes = len(big)
        ground = ground | np.isin(pieces, big)
    result = frame.copy()
    soft = 0
    reach = int(options["soft"])
    if reach > 0 and ground.any():
        result, soft = _soften(frame, lab, ground, grounds, reach, tolerance)
    result[ground] = 0
    return result, float(ground.mean()), soft, holes


def _soften(frame: np.ndarray, lab: np.ndarray, ground: np.ndarray, grounds: np.ndarray, reach: int, tolerance: float) -> "tuple[np.ndarray, int]":
    """Gives the pixels that blend the subject with the ground the colour of the subject and the alpha of their share. Returns the picture and how many pixels were changed."""
    result = frame.copy()
    band = grown(ground, reach) & ~ground
    core = ~grown(ground, reach + 1)
    if not band.any() or not core.any():
        return result, 0
    linear = colour.to_linear(frame[..., :3])
    radius = reach + 2
    weight = box_sums(core.astype(np.float64), radius)
    sums = box_sums(linear * core[..., None], radius)
    usable = band & (weight > 0)
    foreground = sums[usable] / weight[usable, None]
    here = linear[usable]
    nearest = np.argmin([colour.distance(lab[usable], ground) for ground in grounds], axis=0)
    ground_linear = colour.lab_to_linear(grounds)[nearest]
    span = foreground - ground_linear
    flat = (span**2).sum(axis=1)
    alpha = np.where(flat > 1e-12, ((here - ground_linear) * span).sum(axis=1) / np.maximum(flat, 1e-12), 1.0)
    alpha = np.clip(alpha, 0.0, 1.0)
    separable = colour.distance(colour.linear_to_lab(foreground), grounds[nearest]) > 2 * tolerance  # a subject of the colour of the ground cannot be told from it
    alpha = np.where(separable, alpha, 1.0)
    alpha = np.where(alpha < 0.03, 0.0, np.where(alpha > 0.97, 1.0, alpha))
    blended = separable & (alpha < 1.0)
    places = np.argwhere(usable)
    rows, cols = places[:, 0], places[:, 1]
    rgb = colour.to_bytes(np.where(blended[:, None], foreground, here))
    result[rows, cols, :3] = rgb
    result[rows, cols, 3] = np.rint(alpha * 255).astype(np.uint8)
    result[rows[alpha == 0.0], cols[alpha == 0.0]] = 0
    return result, int(blended.sum())
