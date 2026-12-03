"""Step 2, subject: how many separate large pieces are left once the ground is gone.

A piece is a group of pixels that are opaque enough ("alpha_min") and touch, by a side or a corner. A piece is large when it is at
least "share" of the largest one (0.05); smaller bits are counted apart, as specks. Several large pieces are a warning that names their
boxes (the first 50 at most): a generator that was asked for one potion and drew two, or a potion and its shadow. Dust, the bits that are less than "dust" of
the largest piece (0.0005: in a picture of 1000 pixels a side, a grain of some ten pixels), becomes clear: it is ground that was not taken
away, and one grain in a corner would be taken for a part of the subject and make it small and off centre. 0 keeps it. Nothing else
is thrown away unless "keep" is "largest": then every other piece, large or small, becomes clear (with the soft pixels around them).

For an animation each frame is counted, and the warning names the frames.

Settings: alpha_min (128), share (0.05), dust (0.0005), keep ("all" or "largest").
"""

from __future__ import annotations

import numpy as np

from .components import components, grown
from .errors import ChainError

DEFAULTS = {"alpha_min": 128, "share": 0.05, "dust": 0.0005, "keep": "all"}
_SHOWN = 4

#: The boxes of this many large pieces are found and given at most: a box costs a look at the whole picture, and a picture of dots has thousands of pieces.
MOST_BOXES = 50


def pieces_of(frame: np.ndarray, alpha_min: int) -> "tuple[np.ndarray, np.ndarray, int]":
    """The labels of the pieces, the area of each (index 0 is the clear part), and how many there are."""
    labels, count = components(frame[..., 3] >= alpha_min, eight=True)
    return labels, np.bincount(labels.ravel(), minlength=count + 1), count


def box_of(labels: np.ndarray, number: int) -> "list[int]":
    ys, xs = np.nonzero(labels == number)
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def apply(frames: "list[np.ndarray]", settings: dict, context: dict) -> "tuple[list[np.ndarray], dict, list[str]]":
    options = {**DEFAULTS, **settings}
    if options["keep"] not in ("all", "largest"):
        raise ChainError('subject: "keep" must be "all" or "largest"')
    result, counts, specks, dust, warnings, several = [], [], [], [], [], {}
    for position, frame in enumerate(frames):
        labels, areas, count = pieces_of(frame, int(options["alpha_min"]))
        largest = int(areas[1:].max()) if count else 0
        large = (np.flatnonzero(areas[1:] >= float(options["share"]) * largest) + 1).tolist() if count else []
        counts.append(len(large))
        grains = set((np.flatnonzero(areas[1:] < float(options["dust"]) * largest) + 1).tolist()) if count else set()
        specks.append(count - len(large) - len(grains))
        dust.append(len(grains))
        if len(large) > 1:
            several[position] = ([box_of(labels, number) for number in large[:MOST_BOXES]], len(large))
        kept = [int(np.argmax(areas[1:])) + 1] if options["keep"] == "largest" and count else [number for number in range(1, count + 1) if number not in grains]
        if len(kept) < count:
            frame = frame.copy()
            stays = np.isin(labels, kept)
            dropped = grown((labels > 0) & ~stays, 2, eight=True) & ~grown(stays, 2, eight=True)
            dropped |= (labels > 0) & ~stays
            frame[dropped] = 0
        result.append(frame)
    for position, (boxes, pieces) in several.items():
        where = f"frame {position + 1}: " if len(frames) > 1 else ""
        shown = ", ".join(f"[{b[0]}, {b[1]}, {b[2]}, {b[3]}]" for b in boxes[:_SHOWN]) + (f" and {pieces - _SHOWN} more" if pieces > _SHOWN else "")
        action = "the largest was kept" if options["keep"] == "largest" else 'nothing was thrown away; set "keep": "largest" to keep only the largest'
        warnings.append(f"{where}{pieces} separate pieces (boxes as left, top, right, bottom: {shown}); {action}")
    numbers: dict = {name: each[0] if len(frames) == 1 else each for name, each in (("pieces", counts), ("specks", specks), ("dust", dust))}
    if several:
        numbers["boxes"] = several[0][0] if len(frames) == 1 else {str(k + 1): v[0] for k, v in several.items()}
    return result, numbers, warnings
