"""Parts and named points of the frames of an animation: what a project provides, and the reader for it.

Some checks need, for each frame, the full mask of every named part (head, torso, sword: whatever names the project uses, also
the pixels that are covered) and named points (shoulder, hand, origin). The project provides them in a file of the format
"keepcool/parts" (see formats.py); KeepCool never works them out. The file goes next to the frames of the animation, and
rounds.py copies it into the round, so that it stays the same when the project moves on:

    {"format": "keepcool/parts", "version": 1,
     "parts": ["head", "torso", "sword"],
     "frames": [{"size": [w, h], "masks": {"head": [1, 2, 9]}, "points": {"shoulder": [1, 2]}}, ...]}

There is one entry in "frames" for each frame of the animation, in order. A mask is a run-length encoding over the w by h
pixels, row by row: a list of runs, alternating outside, inside, outside... and starting with outside, that add up to at most
w times h (the rest is outside). A part that a frame has no mask for is empty in that frame. A point may be missing from
some frames.

This module guarantees that what it gives back was checked: sizes, runs and points are as formats.parts_problem() says, a file
of more than MAX_BYTES is not read, and a mask is always w times h bytes, 0 outside and 1 inside. Masks are decoded
when they are asked for, one part of one frame at a time, and none is kept, so reading a file costs what the file weighs and
not what its pictures do.

Standard library only.
"""

from __future__ import annotations

import os
import types
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import formats

#: The most a parts file may weigh. A project's file is foreign, and is read whole.
MAX_BYTES = 32 * 1024 * 1024


class PartsError(ValueError):
    """A parts file cannot be used. The message names the file and says what is wrong."""


def read_bytes(path: "str | os.PathLike[str]", name: "str | None" = None) -> bytes:
    """The bytes of a parts file, read once. PartsError if it is not there, is not a file, or is more than MAX_BYTES.

    name stands for the file in the messages, as whoever wrote it knows it; the path if not given.
    """
    shown = name or str(path)
    try:
        if not os.path.isfile(path):
            raise PartsError(f"{shown}: there is no such file.")
        with open(path, "rb") as opened:
            data = opened.read(MAX_BYTES + 1)  # one more byte than allowed, so that a file that grows meanwhile is still caught
    except OSError as error:
        raise PartsError(f"{shown}: the file cannot be read ({error.strerror or error}).") from None
    if len(data) > MAX_BYTES:
        raise PartsError(f"{shown}: the file is too big ({MAX_BYTES} bytes is the most).")
    return data


def parse(data: bytes, name: "str | os.PathLike[str]") -> dict:
    """The document in the bytes of a parts file, checked. PartsError if it is not as the format says. name stands for the file."""
    if len(data) > MAX_BYTES:
        raise PartsError(f"{name}: the file is too big ({MAX_BYTES} bytes is the most).")
    try:
        return formats.loads(data, name, "parts")
    except formats.FormatError as error:
        raise PartsError(str(error)) from None


def read_file(path: "str | os.PathLike[str]") -> dict:
    """The document of a parts file, checked. PartsError if it is not there, is too big, or is not as the format says."""
    return parse(read_bytes(path), path)


def _frames_word(count: int) -> str:
    return f"{count} frame" + ("" if count == 1 else "s")


def mismatch(document: dict, sizes: "Sequence[Sequence[int]]") -> "str | None":
    """Why a checked parts file does not go with frames of these (width, height) sizes, in order, or None if it does.

    Tells the first difference only: the number of frames, or the first frame whose size is not the one the file says.
    """
    listed = document["frames"]
    if len(listed) != len(sizes):
        return f"the parts file has {_frames_word(len(listed))} and the animation has {len(sizes)}: it needs one for each frame"
    for position, (entry, size) in enumerate(zip(listed, sizes)):
        if tuple(entry["size"]) != tuple(size):
            return f"frame {position}: the parts file says {entry['size'][0]} by {entry['size'][1]} pixels and the frame is {size[0]} by {size[1]}"
    return None


class Frame:
    """The parts and points of one frame: size is (width, height), points maps a name to (x, y), mask(name) is the mask of a part."""

    __slots__ = ("size", "points", "_runs", "_names")

    def __init__(self, size: "tuple[int, int]", points: "Mapping[str, tuple[int, int]]", runs: "dict[str, list[int]]", names: "frozenset[str]") -> None:
        self.size = size
        self.points = types.MappingProxyType(dict(points))
        self._runs = runs
        self._names = names

    def mask(self, part: str) -> bytes:
        """The mask of a part, width times height bytes in row-major order: 0 outside the part, 1 inside.

        A part that is listed but has no mask in this frame is empty there (all 0). A name that is not in the file's list of parts
        is a KeyError: it is not an empty mask, it is a mistake of whoever asks.

        The mask is made again at each call and nothing of it is kept here: a file may have a thousand big frames and sixty-four
        parts, and what was decoded and kept would be gigabytes. Decoding is a run of slice copies, which is cheap; a check that
        uses a mask many times keeps it itself.
        """
        if part not in self._names:
            raise KeyError(part)
        return _decode(self.size[0] * self.size[1], self._runs.get(part, ()))


def _decode(total: int, runs: "Sequence[int]") -> bytes:
    """The run-length encoding as bytes: runs alternate outside and inside, starting with outside; what they do not cover is outside."""
    out = bytearray(total)
    at = 0
    for position, run in enumerate(runs):
        if position % 2:
            out[at : at + run] = b"\1" * run
        at += run
    return bytes(out)


class Parts:
    """The parts of an animation: names, in the order of the file, and frames, one for each frame of the animation."""

    __slots__ = ("names", "frames")

    def __init__(self, names: "tuple[str, ...]", frames: "tuple[Frame, ...]") -> None:
        self.names = names
        self.frames = frames


def load(round_dir: "str | os.PathLike[str]", item: Any) -> "Parts | None":
    """The parts of an item of a round, or None if the item has none. PartsError if it says it has and they cannot be used.

    The file is the "parts" of the item, a path inside the round. If the item lists its frames, there must be as many entries.
    """
    if not isinstance(item, dict) or "parts" not in item:
        return None
    who = f'the item "{item.get("id")}"'
    name = item["parts"]
    if not formats.is_project_path(name):  # before the file system is asked anything: a name such as //host/share/x would make Windows connect to a machine
        raise PartsError(f'{who}: "parts" must be a path inside the round, written as a relative path, found {formats._brief(name)}.')
    try:
        root = Path(round_dir).resolve()
        path = (root / name).resolve()
    except (OSError, RuntimeError, ValueError):
        raise PartsError(f"{who}: {name}: not a path that can be used.") from None
    if not path.is_relative_to(root):
        raise PartsError(f"{who}: {name} is outside the round.")
    try:
        document = read_file(path)
    except PartsError as error:
        raise PartsError(f"{who}: {error}") from None
    frames = item.get("frames")
    if isinstance(frames, list) and frames and len(frames) != len(document["frames"]):
        raise PartsError(f"{who}: the parts file has {_frames_word(len(document['frames']))} and the animation has {len(frames)}.")
    names = tuple(document["parts"])
    return Parts(names, tuple(Frame((entry["size"][0], entry["size"][1]), {point: (xy[0], xy[1]) for point, xy in entry.get("points", {}).items()}, entry.get("masks", {}), frozenset(names)) for entry in document["frames"]))


def fits(found: Parts, sizes: "Sequence[Sequence[int]]") -> bool:
    """Whether the parts still have the size of the frames given, one (width, height) for each frame, in order.

    Pixel art reduction can change the size of the frames; parts drawn for the old size then say nothing about the new
    pictures, and a check that needs them must say that it did not run rather than compare what does not match.
    """
    if len(found.frames) != len(sizes):
        return False
    return all(isinstance(size, (list, tuple)) and len(size) == 2 and tuple(size) == frame.size for frame, size in zip(found.frames, sizes))
