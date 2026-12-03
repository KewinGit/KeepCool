"""Step 4, palette: every colour of the small picture becomes one of a short list.

Colours are compared in OKLab, where the distance is close to what an eye sees. Three ways to say the list:

- "colours": [#hex, ...]: each pixel takes the nearest of them (a tie goes to the first of the list).
- "materials": {"cloth": [#hex, ...], "metal": [...]}: the colours are in groups, and each part of the picture stays in its group. The
  group of a part is decided by the area, not by the pixel: every pixel is first matched to its nearest colour overall, which belongs to a
  group; then each pixel looks at a square around it (radius "zone", by default an eighth of the shorter side of the picture, at least 1) and
  its group is the one that most pixels of that square have (a tie goes to the first group in the list); only then is its colour the nearest
  of that group. So a mid-tone of the cloth stays cloth even if a colour of the metal happens to be a little nearer.
- "count": N: no palette is given, the picture is limited to N colours. The colours of all the frames are pooled, a k-means in OKLab (the same
  one every time, see colour.kmeans) finds N groups, and each group is given the colour of the picture that is nearest to its centre, so
  no colour is invented. A picture with N colours or fewer is left as it is.

"dither": true mixes the two nearest colours of the palette (of the material, with materials) in the proportion that matches the colour, laid out by
a fixed 4 by 4 ordered pattern, so that the same input is the same output; false (the default) takes the nearest one.

The palette is one for the whole animation: the colours of all its frames are decided together. Clear pixels stay clear.
"""

from __future__ import annotations

import numpy as np

from . import colour
from .components import box_sums
from .errors import ChainError

#: A palette has at most this many colours (and "count" asks for at most this many): more is not pixel art, and the groups of materials are held in an array that grows with their number.
MAX_COLOURS = 256

#: The most numbers that the votes of the zones of the materials may hold at once (height by width by materials), 8 bytes each.
MAX_VOTES = 64_000_000

_BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) + 0.5) / 16


def apply(frames: "list[np.ndarray]", settings: dict, context: dict) -> "tuple[list[np.ndarray], dict, list[str]]":
    given = [name for name in ("colours", "materials", "count") if settings.get(name) not in (None, False)]
    if len(given) != 1:
        raise ChainError('palette: say one of "colours", "materials" and "count"')
    before = _distinct(frames)
    if given[0] == "count":
        count = int(settings["count"])
        if count < 1:
            raise ChainError('palette: "count" must be at least 1')
        if count > MAX_COLOURS:
            raise ChainError(f'palette: "count" is at most {MAX_COLOURS}')
        chosen = _reduced(frames, count)
        groups = None
    elif given[0] == "colours":
        if isinstance(settings["colours"], list) and len(settings["colours"]) > MAX_COLOURS:
            raise ChainError(f'palette: "colours" has {len(settings["colours"])} colours, and {MAX_COLOURS} are the most')
        chosen = np.array([colour.parse_hex(text, 'palette: a colour of "colours"') for text in settings["colours"]], np.uint8)
        groups = None
    else:
        chosen, groups = _material_colours(settings["materials"])
    context["palette"] = chosen
    if not len(chosen):
        raise ChainError("palette: the palette has no colour")
    palette_lab = colour.to_lab(chosen)
    result, moved, distances, by_group = [], 0, [], {}
    for frame in frames:
        made, count_moved, gap, usage = _snap(frame, palette_lab, chosen, groups, settings)
        result.append(made)
        moved += count_moved
        distances.append(gap)
        for name, value in usage.items():
            by_group[name] = by_group.get(name, 0) + value
    numbers = {
        "colours_before": before,
        "colours_after": _distinct(result),
        "palette": len(chosen),
        "pixels_changed": moved,
        "mean_distance": round(float(np.mean(np.concatenate(distances))) if distances and sum(len(d) for d in distances) else 0.0, 4),
    }
    if by_group:
        numbers["materials"] = by_group
    return result, numbers, []


def _distinct(frames: "list[np.ndarray]") -> int:
    """How many different colours the opaque pixels of all the frames have."""
    keys = [colour.pack(frame[..., :3][frame[..., 3] > 0]) for frame in frames]
    return int(len(np.unique(np.concatenate(keys)))) if keys else 0


def _reduced(frames: "list[np.ndarray]", count: int) -> np.ndarray:
    """The colours (n, 3 bytes) that the pictures are limited to: those of the pictures that are nearest to the centres of the k-means groups."""
    keys, counts = np.unique(np.concatenate([colour.pack(frame[..., :3][frame[..., 3] > 0]) for frame in frames]), return_counts=True)
    colours = colour.unpack(keys)
    if len(keys) <= count:
        return colours
    lab = colour.to_lab(colours)
    _, centres = colour.kmeans(lab, counts.astype(np.float64), count)
    found = []
    for centre in centres:
        gap = colour.distance(lab, centre)
        found.append(int(np.argmin(gap)))
    return colours[sorted(set(found))]


def _material_colours(materials: dict) -> "tuple[np.ndarray, np.ndarray]":
    """All the colours of the groups, and the group (0, 1, ...) of each."""
    if not isinstance(materials, dict) or not materials:
        raise ChainError('palette: "materials" must say each material and its colours')
    colours, groups = [], []
    if len(materials) > MAX_COLOURS:
        raise ChainError(f'palette: there are {len(materials)} materials, and {MAX_COLOURS} are the most')
    for number, (name, hexes) in enumerate(materials.items()):
        if not isinstance(hexes, list) or not hexes:
            raise ChainError(f'palette: the material "{name}" needs a list of colours')
        if len(colours) + len(hexes) > MAX_COLOURS:
            raise ChainError(f'palette: the materials have more than {MAX_COLOURS} colours together, and {MAX_COLOURS} are the most')
        for text in hexes:
            colours.append(colour.parse_hex(text, f'palette: a colour of the material "{name}"'))
            groups.append(number)
    return np.array(colours, np.uint8), np.array(groups)


def _snap(frame: np.ndarray, palette_lab: np.ndarray, palette: np.ndarray, groups: "np.ndarray | None", settings: dict) -> "tuple[np.ndarray, int, np.ndarray, dict]":
    height, width = frame.shape[:2]
    solid = frame[..., 3] > 0
    result = frame.copy()
    if not solid.any():
        return result, 0, np.zeros(0), {}
    lab = colour.to_lab(frame[..., :3][solid])
    places = np.argwhere(solid)
    thresholds = _BAYER[places[:, 0] % 4, places[:, 1] % 4] if settings.get("dither") else None
    usage: dict = {}
    if groups is None:
        pick, gap = _choose(lab, palette_lab, thresholds)
    else:
        overall, _ = colour.nearest(lab, palette_lab)
        zone = _zones(solid, groups[overall], int(groups.max()) + 1, settings.get("zone"), height, width)
        pick, gap = np.zeros(len(lab), np.int64), np.zeros(len(lab))
        for group in range(int(groups.max()) + 1):
            inside = zone == group
            if inside.any():
                members = np.flatnonzero(groups == group)
                near, distance = _choose(lab[inside], palette_lab[members], None if thresholds is None else thresholds[inside])
                pick[inside], gap[inside] = members[near], distance
        names = list(settings["materials"])
        usage = {names[group]: int((zone == group).sum()) for group in range(int(groups.max()) + 1) if (zone == group).any()}
    new = palette[pick]
    old = frame[..., :3][solid]
    result[..., :3][solid] = new
    return result, int((new != old).any(axis=1).sum()), gap, usage


def _choose(lab: np.ndarray, palette_lab: np.ndarray, thresholds: "np.ndarray | None") -> "tuple[np.ndarray, np.ndarray]":
    """The colour of the palette for each colour of lab, and how far it is: the nearest, or with thresholds (0 to 1 each) the nearer of the two nearest unless the threshold is below the share of the farther one."""
    nearest, gap = colour.nearest(lab, palette_lab)
    if thresholds is None or len(palette_lab) < 2:
        return nearest, gap
    away = np.sqrt(((lab[:, None, :] - palette_lab[None, :, :]) ** 2).sum(axis=2))
    away[np.arange(len(lab)), nearest] = np.inf
    second = np.argmin(away, axis=1)
    share = gap / (gap + away[np.arange(len(lab)), second])
    use_second = thresholds < share
    return np.where(use_second, second, nearest), np.where(use_second, away[np.arange(len(lab)), second], gap)


def _zones(solid: np.ndarray, group_of_pixel: np.ndarray, groups: int, radius: "int | None", height: int, width: int) -> np.ndarray:
    """For each opaque pixel (in the order of np.nonzero) the group that most opaque pixels in the square around it have."""
    reach = max(1, round(min(height, width) / 8)) if radius is None else int(radius)
    if height * width * groups > MAX_VOTES:
        raise ChainError(f"palette: too many materials for a picture of {width} by {height}: reduce the picture first, or give fewer materials")
    votes = np.zeros((height, width, groups))
    places = np.argwhere(solid)
    votes[places[:, 0], places[:, 1], group_of_pixel] = 1.0
    shares = box_sums(votes, reach)
    return np.argmax(shares[places[:, 0], places[:, 1]], axis=1)
