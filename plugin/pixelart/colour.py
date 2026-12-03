"""Colours: sRGB bytes, linear light, and OKLab, where the distance between two colours is close to what an eye sees.

OKLab is the colour space of Björn Ottosson (2020). The matrices here are the ones he published, in the post that presents it, under the MIT licence.
"""

from __future__ import annotations

import re

import numpy as np

from .errors import ChainError

_BYTES = np.arange(256) / 255.0
_LINEAR = np.where(_BYTES <= 0.04045, _BYTES / 12.92, ((_BYTES + 0.055) / 1.055) ** 2.4)

_TO_LMS = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566], [0.0883024619, 0.2817188376, 0.6299787005]])
_LMS_TO_LAB = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099], [0.0259040371, 0.7827717662, -0.8086757660]])
_LAB_TO_LMS = np.array([[1.0, 0.3963377774, 0.2158037573], [1.0, -0.1055613458, -0.0638541728], [1.0, -0.0894841775, -1.2914855480]])
_LMS_TO_RGB = np.array([[4.0767416621, -3.3077115913, 0.2309699292], [-1.2684380046, 2.6097574011, -0.3413193965], [-0.0041960863, -0.7034186147, 1.7076147010]])

_HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def to_linear(rgb: np.ndarray) -> np.ndarray:
    """Bytes (any shape) to light, 0 to 1, as float64."""
    return _LINEAR[rgb]


def to_bytes(linear: np.ndarray) -> np.ndarray:
    """Light, 0 to 1 (outside is cut), to sRGB bytes."""
    value = np.clip(linear, 0.0, 1.0)
    encoded = np.where(value <= 0.0031308, value * 12.92, 1.055 * np.power(value, 1 / 2.4) - 0.055)
    return np.rint(encoded * 255).astype(np.uint8)


def linear_to_lab(linear: np.ndarray) -> np.ndarray:
    return np.cbrt(linear @ _TO_LMS.T) @ _LMS_TO_LAB.T


def lab_to_linear(lab: np.ndarray) -> np.ndarray:
    return ((lab @ _LAB_TO_LMS.T) ** 3) @ _LMS_TO_RGB.T


def to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB bytes of shape (..., 3) to OKLab, float64."""
    return linear_to_lab(to_linear(rgb))


def from_lab(lab: np.ndarray) -> np.ndarray:
    """OKLab to sRGB bytes, the nearest that fit."""
    return to_bytes(lab_to_linear(lab))


def pack(rgb: np.ndarray) -> np.ndarray:
    """Bytes (..., 3) as one whole number each, 0xRRGGBB."""
    rgb = rgb.astype(np.uint32)
    return (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]


def unpack(keys: np.ndarray) -> np.ndarray:
    keys = np.asarray(keys, dtype=np.uint32)
    return np.stack([(keys >> 16) & 255, (keys >> 8) & 255, keys & 255], axis=-1).astype(np.uint8)


def parse_hex(text: object, where: str = "a colour") -> "tuple[int, int, int]":
    """#rrggbb or #rgb as three bytes."""
    if not isinstance(text, str) or not _HEX.match(text):
        raise ChainError(f"{where} must be written like #c0392b, found {text!r}")
    digits = text[1:]
    if len(digits) == 3:
        digits = "".join(d * 2 for d in digits)
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


def hex_of(rgb: "np.ndarray | tuple[int, int, int]") -> str:
    r, g, b = (int(v) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def distance(lab: np.ndarray, other: np.ndarray) -> np.ndarray:
    """The distance in OKLab between each colour of lab and one other colour (or colours of the same shape)."""
    return np.sqrt(((lab - other) ** 2).sum(axis=-1))


def nearest(lab: np.ndarray, palette_lab: np.ndarray) -> "tuple[np.ndarray, np.ndarray]":
    """For each colour of lab (n, 3) the number of the nearest colour of the palette (m, 3) and its distance. A tie goes to the first."""
    best = np.zeros(len(lab), np.int64)
    gap = np.full(len(lab), np.inf)
    for number in range(len(palette_lab)):
        d = ((lab - palette_lab[number]) ** 2).sum(axis=1)
        closer = d < gap
        best[closer], gap[closer] = number, d[closer]
    return best, np.sqrt(gap)


def kmeans(points: np.ndarray, weights: np.ndarray, k: int, rounds: int = 12) -> "tuple[np.ndarray, np.ndarray]":
    """A k-means of weighted points (n, 3) that always gives the same answer: the labels (n) and the centres (k, 3).

    The first centre is the heaviest point, each next one the point that is farthest from the centres so far (distance squared times
    weight, so that a few stray points do not win); a tie goes to the first point. Then the centres are moved to the mean of their points
    for a number of rounds, or until they stop moving. A centre left with no point stays where it is.
    """
    n = len(points)
    k = max(1, min(k, n))
    chosen = [int(np.argmax(weights))]
    gap = ((points - points[chosen[0]]) ** 2).sum(axis=1)
    while len(chosen) < k:
        pick = int(np.argmax(gap * weights))
        if gap[pick] <= 0:
            break
        chosen.append(pick)
        gap = np.minimum(gap, ((points - points[pick]) ** 2).sum(axis=1))
    centres = points[chosen].copy()
    labels = np.zeros(n, np.int64)
    for _ in range(rounds):
        labels, _ = nearest(points, centres)
        moved = centres.copy()
        for number in range(len(centres)):
            inside = labels == number
            if inside.any():
                moved[number] = (points[inside] * weights[inside, None]).sum(axis=0) / weights[inside].sum()
        if np.allclose(moved, centres, atol=1e-7):
            break
        centres = moved
    labels, _ = nearest(points, centres)
    return labels, centres
