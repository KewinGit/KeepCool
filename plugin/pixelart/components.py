"""Connected pieces of a mask, and the small moves of a mask, with numpy."""

from __future__ import annotations

import numpy as np


def components(mask: np.ndarray, eight: bool = False) -> "tuple[np.ndarray, int]":
    """Labels the connected pieces of a boolean mask: 0 where the mask is False, 1..count elsewhere, numbered by where each starts (top, then left).

    A piece is joined by its sides, or also by its corners if eight. The mask is cut into runs along its rows and the runs of one row
    are joined with those of the next, so the work grows with the number of runs, not of pixels.
    """
    height, width = mask.shape
    padded = np.zeros((height, width + 2), np.int8)
    padded[:, 1:-1] = mask
    step = np.diff(padded, axis=1)
    start_rows, starts = np.nonzero(step == 1)
    _, ends = np.nonzero(step == -1)
    count = len(starts)
    labels = np.zeros((height, width), np.int32)
    if not count:
        return labels, 0
    parent = list(range(count))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(start_rows, np.arange(height + 1)).tolist()
    s, e = starts.tolist(), ends.tolist()
    reach = 1 if eight else 0
    for row in range(height - 1):
        i, i_end, j, j_end = first[row], first[row + 1], first[row + 1], first[row + 2]
        while i < i_end and j < j_end:
            if s[i] < e[j] + reach and s[j] < e[i] + reach:
                a, b = find(i), find(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    names: "dict[int, int]" = {}
    rows = start_rows.tolist()
    for run in range(count):
        root = find(run)
        label = names.setdefault(root, len(names) + 1)
        labels[rows[run], s[run] : e[run]] = label
    return labels, len(names)


def moved(array: np.ndarray, dy: int, dx: int, fill: "int | float | bool" = 0) -> np.ndarray:
    """The array shifted so that result[y, x] is array[y + dy, x + dx], with fill where that is outside."""
    result = np.full_like(array, fill)
    height, width = array.shape[:2]
    ys, yd = (slice(0, height - dy), slice(dy, height)) if dy >= 0 else (slice(-dy, height), slice(0, height + dy))
    xs, xd = (slice(0, width - dx), slice(dx, width)) if dx >= 0 else (slice(-dx, width), slice(0, width + dx))
    if abs(dy) < height and abs(dx) < width:
        result[ys, xs] = array[yd, xd]
    return result


SIDES = ((-1, 0), (1, 0), (0, -1), (0, 1))
AROUND = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


def grown(mask: np.ndarray, times: int = 1, eight: bool = False) -> np.ndarray:
    """The mask made larger by that many pixels, by the sides or also the corners."""
    result = mask
    for _ in range(times):
        result = result | np.logical_or.reduce([moved(result, dy, dx, False) for dy, dx in (AROUND if eight else SIDES)])
    return result


def box_sums(array: np.ndarray, radius: int) -> np.ndarray:
    """For each pixel the sum of array over the square of that radius around it (less at the border). array has two or three axes."""
    padded = np.pad(array, [(radius + 1, radius)] * 2 + [(0, 0)] * (array.ndim - 2))
    total = padded.cumsum(axis=0).cumsum(axis=1)
    side = 2 * radius + 1
    return total[side:, side:] - total[:-side, side:] - total[side:, :-side] + total[:-side, :-side]
