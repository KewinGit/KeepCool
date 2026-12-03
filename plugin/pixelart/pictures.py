"""Reading and writing pictures, as hostile input: nothing is decoded before its size is known and found acceptable."""

from __future__ import annotations

import os
import warnings
from pathlib import Path

import numpy as np
from PIL import Image

from .errors import PictureError

#: A picture is refused above these, before a pixel is decoded: the file in bytes, the pixels, the longest side, and for an animation the frames and all pixels together.
MAX_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 24_000_000
MAX_SIDE = 12_000
MAX_FRAMES = 300
MAX_TOTAL_PIXELS = 24_000_000  # the frames are held at once, each with copies (the grid method and the steps make several): about 100 bytes a pixel

#: What may be opened. Pillow knows many more kinds of file, some of which are risky and none of which a generator makes.
FORMATS = ("PNG", "JPEG", "WEBP")

# Pillow itself refuses a picture of more than twice this and warns above it; both are made errors below.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def size_of(path: "str | Path") -> "tuple[int, int]":
    """Width and height of a picture, read from its header only. Refuses what is too large or is not a picture of a kind accepted."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_BYTES:
            raise PictureError(f"{path.name}: the file is larger than {MAX_BYTES // (1024 * 1024)} MiB")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path, formats=FORMATS) as opened:
                width, height = opened.size
                frames = getattr(opened, "n_frames", 1)
    except PictureError:
        raise
    except Image.DecompressionBombError:
        raise PictureError(f"{path.name}: the picture has far too many pixels") from None
    except Image.DecompressionBombWarning:
        raise PictureError(f"{path.name}: the picture has more than {MAX_PIXELS} pixels") from None
    except Image.UnidentifiedImageError:
        raise PictureError(f"{path.name}: this is not a PNG, JPEG or WebP picture") from None
    except (OSError, SyntaxError, ValueError, EOFError) as error:
        raise PictureError(f"{path.name}: cannot be read ({error})") from None
    if frames > 1:
        raise PictureError(f"{path.name}: this picture has several frames; give the frames as separate pictures")
    if width < 1 or height < 1 or width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
        raise PictureError(f"{path.name}: {width} by {height} pixels is too large (at most {MAX_SIDE} on a side and {MAX_PIXELS} pixels)")
    return width, height


def load(path: "str | Path") -> np.ndarray:
    """The picture as an array of height, width and four bytes (RGBA, straight alpha). Where it is clear, the colour is zero, so that what was hidden does not count."""
    path = Path(path)
    size_of(path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path, formats=FORMATS) as opened:
                opened.load()
                if opened.mode.startswith("I"):  # whole numbers, 16 bits, grey: scaled to bytes
                    numbers = np.asarray(opened, dtype=np.float64)
                    grey = np.clip(np.rint(numbers / (257.0 if numbers.max() > 255 else 1.0)), 0, 255).astype(np.uint8)
                    array = np.stack([grey, grey, grey, np.full_like(grey, 255)], axis=-1)
                else:
                    array = np.array(opened.convert("RGBA"), dtype=np.uint8)
    except (OSError, SyntaxError, ValueError, EOFError, MemoryError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise PictureError(f"{path.name}: cannot be read ({error})") from None
    array[array[..., 3] == 0] = 0
    return array


def save(path: "str | Path", array: np.ndarray) -> None:
    """A PNG with nothing in it but the pixels, so that the same pixels are always the same bytes."""
    Image.fromarray(np.ascontiguousarray(array, dtype=np.uint8)).save(path, format="PNG", compress_level=9, optimize=False)


def check_set(sizes: "list[tuple[int, int]]", name: str) -> None:
    """The frames of one animation together: not too many, not too heavy, all the same size."""
    if len(sizes) > MAX_FRAMES:
        raise PictureError(f"{name}: {len(sizes)} frames; at most {MAX_FRAMES}")
    if sum(w * h for w, h in sizes) > MAX_TOTAL_PIXELS:
        raise PictureError(f"{name}: the frames together have more than {MAX_TOTAL_PIXELS} pixels")
    if len(set(sizes)) > 1:
        raise PictureError(f"{name}: the frames are not all the same size ({', '.join(f'{w}x{h}' for w, h in sorted(set(sizes)))})")


def remove_quietly(path: "str | Path") -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
