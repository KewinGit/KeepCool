"""Step 5, clean: the small things that make a small picture look unfinished.

In this order:

1. edges (true by default): the alpha becomes 0 or 255 (from 128 up is opaque); then the jagged single pixels of the outline go: an opaque
   pixel that has one opaque neighbour by its sides, and sits on a flat edge (the two pixels beside that neighbour are opaque too), is a bump
   one pixel wide and is made clear. The tip of a one-pixel line is not a bump, and stays.
2. isolated (true by default): a pixel with no neighbour of its colour (within "same_within", 0.03 in OKLab, which is hardly to be told apart: a
   smooth shading is not made of isolated pixels) among the eight around it takes the colour that most of them
   have (a tie goes to the colour with the smaller value); clear counts as a colour, so a speck on the ground goes, and so does a one-pixel
   hole in the subject. It is done once, all pixels deciding from the picture as it was. A pixel at the edge of the picture counts only the
   neighbours it has.
3. outline (false by default): a colour, "#hex", or "darker": a ring of one pixel is put round the subject, on the clear pixels that touch it
   by their sides. "darker" gives each pixel of the ring a shade of its neighbours (their mean, in OKLab, with the lightness at "darker_by"
   of what it was, 0.5), and if the picture has a palette, the nearest colour of it. A ring pixel that would fall outside the picture is not
   drawn, and the numbers say how many; leave a margin of one pixel in the size.
"""

from __future__ import annotations

import numpy as np

from . import colour
from .components import AROUND, SIDES, moved
from .errors import ChainError

DEFAULTS = {"isolated": True, "edges": True, "outline": False, "darker_by": 0.5, "same_within": 0.03}
_CLEAR = 1 << 24  # a key that no colour has: 0xRRGGBB is below it


def apply(frames: "list[np.ndarray]", settings: dict, context: dict) -> "tuple[list[np.ndarray], dict, list[str]]":
    options = {**DEFAULTS, **settings}
    result, numbers = [], {"soft_alpha_fixed": 0, "bumps_removed": 0, "isolated_fixed": 0, "outline_added": 0, "outline_cut": 0}
    warnings: "list[str]" = []
    outline = options["outline"]
    if outline not in (False, None, "darker") and not (isinstance(outline, str) and outline.startswith("#")):
        raise ChainError('clean: "outline" must be false, a colour like #202020, or "darker"')
    for frame in frames:
        frame = frame.copy()
        if options["edges"]:
            numbers["soft_alpha_fixed"] += _hard_alpha(frame)
            numbers["bumps_removed"] += _bumps(frame)
        if options["isolated"]:
            numbers["isolated_fixed"] += _isolated(frame, float(options["same_within"]))
        if outline:
            added, cut = _outline(frame, outline, float(options["darker_by"]), context.get("palette"))
            numbers["outline_added"] += added
            numbers["outline_cut"] += cut
        result.append(frame)
    if numbers["outline_cut"]:
        warnings.append(f"the outline was cut by the edge of the picture in {numbers['outline_cut']} places: leave a margin of one pixel")
    if not outline:
        del numbers["outline_added"], numbers["outline_cut"]
    return result, numbers, warnings


def _hard_alpha(frame: np.ndarray) -> int:
    alpha = frame[..., 3]
    soft = (alpha > 0) & (alpha < 255)
    opaque = alpha >= 128
    frame[..., 3] = np.where(opaque, 255, 0)
    frame[~opaque] = 0
    return int(soft.sum())


def _bumps(frame: np.ndarray) -> int:
    solid = frame[..., 3] > 0
    bump = np.zeros_like(solid)
    for dy, dx in SIDES:
        beside = ((dy, 1), (dy, -1)) if dx == 0 else ((1, dx), (-1, dx))  # the two pixels next to the one neighbour, on its side
        only = moved(solid, dy, dx, False)
        for other in SIDES:
            if other != (dy, dx):
                only &= ~moved(solid, *other, False)
        for place in beside:
            only &= moved(solid, *place, False)
        bump |= solid & only
    frame[bump] = 0
    return int(bump.sum())


def _keys(frame: np.ndarray) -> np.ndarray:
    return np.where(frame[..., 3] > 0, colour.pack(frame[..., :3]).astype(np.int64), _CLEAR)


def _isolated(frame: np.ndarray, within: float) -> int:
    height, width = frame.shape[:2]
    keys = _keys(frame)
    solid = frame[..., 3] > 0
    lab = np.where(solid[..., None], colour.to_lab(frame[..., :3]), 100.0)  # clear is far from every colour, and equal to itself
    same = np.zeros((height, width), np.int64)
    exists = np.zeros((height, width), np.int64)
    for dy, dx in AROUND:
        other = moved(lab, dy, dx, -100.0)
        near = np.sqrt(((other - lab) ** 2).sum(axis=-1)) <= within
        same += near
        exists += moved(keys, dy, dx, -1) >= 0
    loose = np.argwhere((same == 0) & (exists > 0))
    fixed = 0
    for y, x in loose:
        counts: "dict[int, int]" = {}
        for dy, dx in AROUND:
            if 0 <= y + dy < height and 0 <= x + dx < width:
                key = int(keys[y + dy, x + dx])
                counts[key] = counts.get(key, 0) + 1
        winner = min(counts, key=lambda key: (-counts[key], key))
        if winner == _CLEAR:
            frame[y, x] = 0
        else:
            frame[y, x] = (winner >> 16 & 255, winner >> 8 & 255, winner & 255, 255)
        fixed += 1
    return fixed


def _outline(frame: np.ndarray, how: str, darker_by: float, palette: "np.ndarray | None") -> "tuple[int, int]":
    height, width = frame.shape[:2]
    solid = frame[..., 3] > 0
    padded = np.pad(solid, 1)
    ring = np.zeros_like(padded)
    for dy, dx in SIDES:
        ring |= moved(padded, dy, dx, False)
    ring &= ~padded
    cut = int((ring[0].sum() + ring[-1].sum() + ring[:, 0].sum() + ring[:, -1].sum()))
    ring = ring[1:-1, 1:-1]
    places = np.argwhere(ring)
    if how != "darker":
        colour_rgb = np.array(colour.parse_hex(how, 'clean: "outline"'), np.uint8)
        frame[ring] = (*colour_rgb, 255)
        return len(places), cut
    lab = colour.to_lab(frame[..., :3])
    for y, x in places:
        neighbours = [(y + dy, x + dx) for dy, dx in SIDES if 0 <= y + dy < height and 0 <= x + dx < width and solid[y + dy, x + dx]]
        mean = np.mean([lab[p] for p in neighbours], axis=0)
        mean[0] *= darker_by
        rgb = colour.from_lab(mean)
        if palette is not None and len(palette):
            rgb = palette[int(colour.nearest(colour.to_lab(rgb)[None], colour.to_lab(palette))[0][0])]
        frame[y, x] = (*rgb, 255)
    return len(places), cut
