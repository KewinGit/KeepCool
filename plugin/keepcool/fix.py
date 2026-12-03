"""Correcting one picture outside a round: mark what is wrong, then have it corrected the way it was made.

A person marks a picture with a box or a line and says why ("almost", in the pages of a round). What happens next depends on how the picture
was made, which its origin says:

- ComfyUI drew it, and the workflow "retouch" can be used: only the marked part is drawn again (retouch). The marks become a mask, the
  picture and the mask go to the server, and what comes back is put on the original only inside the mask, pixel for pixel: the encoder
  of the model changes the whole picture a little, and a correction must not.
- ComfyUI drew it and there is nothing to make a mask of, or no retouch workflow that fits: it is drawn again with other words or another
  seed (the redo of generate).
- A command of the project drew it: Claude gets the marked part and the command, and changes what the command runs ("command").
- Nobody knows how it was made: Claude edits the file or asks ("file").

    python kc.py fix open --project . (--image PATH | --approved ID) [--title T] [--home H]
        makes a round of that one picture (or animation) with the origin it has, and opens its page, where the person marks it.
    python kc.py fix show --project . --round R
        after review collect: what is marked, where (in pixels), the words, and how it can be corrected.
    python kc.py fix retouch --project . --round R --item I --images N [--prompt WORDS | --whole-prompt WORDS]
                             [--negative WORDS | --whole-negative WORDS] [--denoise 0.6] [--grow 24] [--feather 12] [--seed N]
                             [--keep-server | --stop-server] [--home H]
        draws the marked part again, N pictures (1 to 4), and makes the round that corrects R with them, which shows each next to
        what it was. --prompt and --negative add to the words the picture was made with; --whole-prompt and --whole-negative are used instead of them.

The origin of a file is found by its SHA-256 among the items of the rounds and the approved pictures of the project; a file nobody
knows has the origin {"from": "file", "path": ...}. The marks are of a picture of the round: places from 0 to 1 across it, as the
pages write them; here they are told in pixels.

The mask is white where the picture is to change: the marks (a box as it is, a line as a stroke) grown by "grow" pixels, then a soft edge
of "feather" pixels outward. It is written as a PNG whose red, green and blue are the mask and whose alpha is its opposite, so that
the retouch workflow reads it whichever channel its mask node is set to. A picture whose sides are not multiples of 8 (which the model
wants) is padded by repeating its edge, and cut back afterwards.

A picture whose large version was kept (pixel art) is retouched there: the marks, which are on the small picture, are brought to the large one (the numbers of the
reduction in its origin say where each small pixel came from), the large picture is retouched as any other, and the chain is run again on the results with the settings the
picture had, so that each new try has a small picture and the retouched large one. Outside the marks (grown by one small pixel) the new small picture is the old one, when the
two have the same size. If the marks cannot be brought to the large picture (an old round whose numbers lack the place of the subject, marks on the margin, a large picture that
is not a PNG, the chain off or its environment missing) the picture stays "redo" and "show" says why. The colour chunks of a PNG (gAMA, cHRM, sRGB, iCCP, cICP) are kept in what
is retouched. Nothing is written in the project but through inside.py, and a picture is read as it is, never through a link.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import secrets
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import approvals, comfy, formats, generate, inside, pictures, pixel, recipes, remote, review, rounds, server, trust
from . import votes as votes_module

#: How many pictures a correction draws, at most, whatever is asked.
MOST_IMAGES = 4

#: The largest file of a round that is read to be compared with a picture.
MOST_BYTES = 100 * 1024 * 1024

#: The most marks of one answer that are worked with, once those that lie inside another are joined to it; and the most that are looked at to join them.
MOST_MARKS = 100
_MOST_MARKS_LOOKED_AT = 1000

#: What the new small picture and the old one must have in common for the old one to be the same picture at the same place.
_PLACE = ("from", "subject_box", "drawn", "placed_at", "to", "scale", "cell", "phase", "first_cell_at", "cells")

#: The model works on pictures whose sides are multiples of this.
SIDE_MULTIPLE = 8

DEFAULT_DENOISE = 0.6
DEFAULT_GROW = 24
DEFAULT_FEATHER = 12

#: The room, in pixels, that a line is given when its place is told as a box.
LINE_MARGIN = 4

#: The pictures that can be marked and put together here: the ones pictures.read() can read.
_READABLE = {"png": ".png", "gif": ".gif"}

#: The parameters of the origin that the retouch workflow has a place for.
_KEPT = ("checkpoint", "steps", "cfg", "sampler", "scheduler")

#: The titles the retouch workflow must have for a job to be filled.
_TITLES = ("prompt", "negative", "image", "mask", "sampler", "save")


class FixError(ValueError):
    """A picture cannot be opened or corrected. The message says what to change."""


def _say(text: str) -> None:
    print(f"keepcool: {text}", file=sys.stderr)


def _project(project: "str | Path") -> Path:
    try:
        path = Path(project).resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise FixError(f"{project}: there is no such folder.")


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# What a picture is, and where it came from


def _picture_file(project: Path, name: str) -> "tuple[Path, str]":
    """A picture of the project that can be corrected: its path and its kind. FixError for anything else, in plain words.

    A name that is not absolute is looked for in the project first (the folder that --project says, as everything else is), and in the current folder if it is not there.
    The project may be reached through a link: it is the folder the person named, and what counts is what is below it.
    """
    if "\0" in name:
        raise FixError("a path with a NUL character in it is not a picture of the project.")
    given = Path(name)
    wanted = given if given.is_absolute() or not (project / given).exists() else project / given
    where = os.path.abspath(wanted)
    if inside._below(project, Path(where)) is None:
        raise FixError(f"{name}: this is outside the project, so it is not corrected here. Put a copy of it in the project first.")
    try:
        found = inside.place(project, where)
    except inside.Outside as error:
        raise FixError(f"{name}: {error}") from None
    if not found.is_file():
        raise FixError(f"{name}: there is no such file.")
    with open(found, "rb") as opened:
        kind = pictures.kind_of(opened.read(rounds._LOOK))
    if kind not in _READABLE:
        raise FixError(f"{name}: " + ("this is not a picture." if kind is None else f"this is a {kind} file, and only PNG and GIF pictures can be marked and corrected here."))
    return found, kind


def _round_file(folder: Path, name: Any) -> Path:
    """A file that round.json names: a regular file inside the folder of the round, no link, not a network or device name, not huge. ValueError otherwise."""
    path = folder / name if isinstance(name, str) else None
    if path is None or not formats.is_project_path(name) or inside.is_link(path) or not path.resolve().is_relative_to(folder.resolve()) or not path.is_file() or path.stat().st_size > MOST_BYTES:
        raise ValueError(f"{name}: not a file inside the round")
    return path


def known_origin(project: Path, content: bytes) -> "dict | None":
    """What the project knows of a picture with exactly this content: {"origin", "subject", "family", "found", "large"}, or None.

    "large" is the path of the large version that was kept with it (pixel art), or None.

    The approved pictures are looked at first, then the items of the rounds, the newest round first.
    """
    wanted = _digest(content)
    try:
        approved = approvals.listing(project)
    except (approvals.ApprovalError, formats.FormatError, OSError):
        approved = []
    for entry in approved:
        names = [entry.get("files", {}).get("file")] + [frame.get("file") for frame in entry.get("files", {}).get("frames", [])]
        for name in names:
            try:
                same = isinstance(name, str) and _digest(approvals._file_in(project, name).read_bytes()) == wanted
            except (ValueError, OSError):
                same = False
            if same:
                return {"origin": entry.get("origin") or {}, "subject": entry["subject"], "family": entry["family"], "found": f"approved {entry['id']}", "large": _large_of(lambda name: approvals._file_in(project, name), entry.get("files", {}).get("large"))}
    folders = sorted((project / "keepcool" / "rounds").glob("*/round.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    for path in folders:
        try:
            document = rounds.read(path.parent)
        except (formats.FormatError, OSError):
            continue
        for item in document["items"]:
            names = [item.get("file")] + [frame.get("file") for frame in item.get("frames") or [] if isinstance(frame, dict)]
            for name in names:
                try:
                    same = isinstance(name, str) and _digest(_round_file(path.parent, name).read_bytes()) == wanted
                except (ValueError, OSError):
                    same = False
                if same:
                    return {"origin": item.get("origin") or {}, "subject": item["subject"], "family": document["family"], "found": f"round {document['round']} item {item['id']}", "large": _large_of(lambda name: _round_file(path.parent, name), item.get("large"))}
    return None


def _large_of(find: "Callable[[Any], Path]", name: Any) -> "Path | None":
    """The path of a kept large picture, or None if there is none or it cannot be used."""
    if not name:
        return None
    try:
        return find(name)
    except (ValueError, OSError):
        return None


# Opening


def open_picture(
    project: "str | Path",
    *,
    image: "str | None" = None,
    approved: "str | None" = None,
    title: "str | None" = None,
    home: "str | Path | None" = None,
    open_page: "Callable[..., dict]" = review.open_page,
) -> dict:
    """Makes a verdict round of one picture (or animation) with its real origin and opens its page. Returns the page and the round.

    An approved item brings its own origin, subject and family. A file is looked for by its content among the rounds and the approved
    pictures; one that nobody knows has the origin {"from": "file", "path": ...}. The family of the round is that of the item, or "fix".
    """
    if (image is None) == (approved is None):
        raise FixError("say which picture: --image PATH or --approved ID, one of them.")
    root = _project(project)
    item: dict
    files: "list[tuple[str, bytes]]" = []
    if approved is not None:
        entry = next((each for each in approvals.listing(root) if each["id"] == approved), None)
        if entry is None:
            raise FixError(f'the registry has no approved item "{approved}".')
        item = {"subject": entry["subject"], "family": entry["family"], "origin": entry.get("origin") or {}}
        listed = entry["files"]
        try:
            if listed.get("frames"):
                item["frames"] = []
                for position, frame in enumerate(listed["frames"]):
                    content = approvals._file_in(root, frame["file"]).read_bytes()
                    suffix = _suffix(content, frame["file"])
                    files.append((f"{position:03d}{suffix}", content))
                    item["frames"].append({"file": f"{position:03d}{suffix}", "ms": frame["ms"]})
            else:
                content = approvals._file_in(root, listed["file"]).read_bytes()
                files.append((f"picture{_suffix(content, listed['file'])}", content))
                item["file"] = files[0][0]
                if listed.get("large"):
                    kept = approvals._file_in(root, listed["large"])
                    files.append((f"large{kept.suffix.lower()}", kept.read_bytes()))
                    item["large"] = files[-1][0]
        except (ValueError, OSError) as error:
            raise FixError(f'the approved item "{approved}" cannot be opened: {error}') from None
        shown = entry["subject"]
    else:
        assert image is not None
        path, kind = _picture_file(root, image)
        content = path.read_bytes()
        files.append((f"picture{_READABLE[kind]}", content))
        known = known_origin(root, content)
        if known:
            item = {"subject": known["subject"], "family": known["family"], "origin": known["origin"], "file": files[0][0]}
            if known.get("large"):
                files.append((f"large{known['large'].suffix.lower()}", known["large"].read_bytes()))
                item["large"] = files[-1][0]
        else:
            subject = rounds._TRY.sub("", path.stem) or path.stem
            item = {"subject": subject, "family": None, "origin": {"from": "file", "path": path.relative_to(root).as_posix()}, "file": files[0][0]}
        shown = item["subject"]
    family = (item.pop("family", None) or "").strip() or "fix"
    item = {"id": rounds.slug(shown) or "picture", "family": family, **item}
    folder = root / "keepcool" / "generated" / f"fix-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    for name, content in files:
        inside.write(root, folder / name, content)
    document = {"items": [item], "created": formats.timestamp()}
    formats.write(inside.place(root, folder / "sources.json"), "sources", document)
    made = rounds.create(root, kind="verdict", source={"folder": folder.relative_to(root).as_posix(), "family": family}, family=family, label=title, home=home)
    _restore_origins(root, made, {item["id"]: item["origin"]})
    opened = open_page(
        root,
        made.name,
        title=title or f"What is wrong with {shown}?",
        lead='Draw a box or a line on what is wrong, say why, and choose "almost". Nothing is changed until you send your answer.',
        home=home,
    )
    return {**opened, "round": made.name, "item": item["id"], "origin": item["origin"]}


def _suffix(content: bytes, name: str) -> str:
    kind = pictures.kind_of(content[: rounds._LOOK])
    return _READABLE.get(kind or "", Path(name).suffix.lower() or ".png")


def _restore_origins(project: Path, folder: Path, given: "dict[str, dict]") -> None:
    """A round says "from folder" of every item; what an item says of itself (a command, a file, ComfyUI) wins over that."""
    path = inside.place(project, folder / "round.json")
    document = rounds.read(folder)
    for item in document["items"]:
        told = {name: value for name, value in given.get(item["id"], {}).items() if name != "file"}
        if told:
            item["origin"] = {**item["origin"], **told}
    formats.write(path, "round", document)


# What a mark is, in pixels


def _scaled(marks: "list[dict]", width: int, height: int) -> "list[dict]":
    """The marks in pixels, as draw_marks() places them: 0 is the first pixel and 1 the last."""
    return [
        {"type": mark["type"], "x0": mark["x0"] * (width - 1), "y0": mark["y0"] * (height - 1), "x1": mark["x1"] * (width - 1), "y1": mark["y1"] * (height - 1)}
        for mark in marks
    ]


def pixel_marks(marks: "list[dict]", width: int, height: int) -> "list[dict]":
    """Where the marks are: each as its box [left, top, right, bottom] in pixels of the picture, inside it.

    A line is told as its box with LINE_MARGIN pixels of room round it, and also with its two ends.
    """
    told = []
    for mark in _scaled(marks, width, height):
        left, right = sorted((mark["x0"], mark["x1"]))
        top, bottom = sorted((mark["y0"], mark["y1"]))
        margin = LINE_MARGIN if mark["type"] == "line" else 0
        one: dict = {"type": mark["type"], "box": [max(0, math.floor(left - margin)), max(0, math.floor(top - margin)), min(width - 1, math.ceil(right + margin)), min(height - 1, math.ceil(bottom + margin))]}
        if mark["type"] == "line":
            one["from"], one["to"] = [round(mark["x0"]), round(mark["y0"])], [round(mark["x1"]), round(mark["y1"])]
        told.append(one)
    return told


def joined(marks: "list[dict]") -> "list[dict]":
    """The marks with those that lie inside a rectangle of the others, and those that are there twice, taken out: what they mark is marked already.

    A mark is inside a rectangle if its two ends are, which is to say its box. FixError if there are more than MOST_MARKS left (or far more than that to start with).
    """
    if len(marks) > _MOST_MARKS_LOOKED_AT:
        raise FixError(f"{len(marks)} marks: the page makes a few, and at most {MOST_MARKS} are worked with.")
    boxes = [(min(mark["x0"], mark["x1"]), min(mark["y0"], mark["y1"]), max(mark["x0"], mark["x1"]), max(mark["y0"], mark["y1"])) for mark in marks]
    kept = []
    for number, mark in enumerate(marks):
        covered = False
        for other, (left, top, right, bottom) in enumerate(boxes):
            if other == number:
                continue
            if marks[other] == mark and other < number:
                covered = True
            elif marks[other]["type"] == "rectangle" and left <= boxes[number][0] and top <= boxes[number][1] and right >= boxes[number][2] and bottom >= boxes[number][3]:
                same = boxes[other] == boxes[number]
                covered = covered or not same or mark["type"] == "line" or other < number
        if not covered:
            kept.append(mark)
    if len(kept) > MOST_MARKS:
        raise FixError(f"{len(kept)} marks that are not one inside another: at most {MOST_MARKS} are worked with. Mark fewer, larger parts.")
    return kept


def checked_marks(almost: Any, item: dict) -> "list[dict]":
    """The marks of an answer, checked as the votes check them (a votes file may have been written by hand), and joined (see joined()). FixError if they cannot be used."""
    try:
        marks = votes_module._almost(almost if almost is not None else {}, item)["marks"]
    except votes_module.VotesError as error:
        raise FixError(f"the marks of the answer cannot be used: {error}") from None
    return joined(marks)


def mask_of(width: int, height: int, marks: "list[dict]", grow: int = DEFAULT_GROW, feather: int = DEFAULT_FEATHER) -> bytes:
    """The mask of the marks, a byte for each pixel, row after row: 255 where the picture is to change, 0 where it must not.

    A box is filled and a line is a stroke; both are grown by grow pixels (with round corners), and feather pixels more fall off
    from 255 to 0. Where two marks meet the larger value counts. Whatever lies outside the picture is cut off, a mark that is
    all outside it too.
    """
    if grow < 0 or feather < 0:
        raise FixError("grow and feather are numbers of pixels, not less than 0.")
    return _mask(width, height, _scaled(marks, width, height), grow, feather)


def _mask(width: int, height: int, marks: "list[dict]", grow: int, feather: int) -> bytes:
    """mask_of() for marks that are told in pixels (the first pixel is 0, the last is width - 1) and not from 0 to 1.

    A row of a box is filled from where the grown box starts to where it ends in one move and only its soft edge is worked out pixel by pixel,
    and a line looks only at the pixels of each row that its stroke can reach, so that one mark over a large picture is not a loop over all of it.
    """
    mask = bytearray(width * height)
    reach = grow + feather

    def put(row: int, x: int, distance: float) -> None:
        if distance <= grow:
            value = 255
        elif feather and distance < reach:
            value = round(255 * (reach - distance) / feather)
        else:
            return
        if value > mask[row + x]:
            mask[row + x] = value

    for mark in marks:
        x0, y0, x1, y1 = mark["x0"], mark["y0"], mark["x1"], mark["y1"]
        left, right, top, bottom = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        box = mark["type"] == "rectangle"
        for y in range(max(0, math.floor(top - reach)), min(height - 1, math.ceil(bottom + reach)) + 1):
            row = y * width
            if box:
                across = _inside_distance(y, top, bottom)
                if across > reach:
                    continue
                first, last = max(0, math.floor(left - reach)), min(width - 1, math.ceil(right + reach))
                filled = _filled(left, right, across, grow, first, last)
            else:
                span = _stroke_columns(x0, y0, x1, y1, y, reach, width)
                if span is None:
                    continue
                (first, last), filled = span, None
            if filled:
                mask[row + filled[0] : row + filled[1] + 1] = b"\xff" * (filled[1] - filled[0] + 1)
            for x in (*range(first, filled[0] if filled else last + 1), *(range(filled[1] + 1, last + 1) if filled else ())):
                put(row, x, math.hypot(max(left - x, 0, x - right), across) if box else _from_segment(x, y, x0, y0, x1, y1))
    return bytes(mask)


def _inside_distance(y: int, top: float, bottom: float) -> float:
    """How far a row is from the rows of a box, 0 inside it."""
    return max(top - y, 0, y - bottom)


def _filled(left: float, right: float, across: float, grow: int, first: int, last: int) -> "tuple[int, int] | None":
    """The first and last pixel of a row (between first and last) that are within grow of a box, the row being across away from it; None if there is none."""
    if across > grow:
        return None
    room = math.sqrt(max(0.0, grow * grow - across * across))
    start, end = max(first, math.ceil(left - room)), min(last, math.floor(right + room))

    def near(x: int) -> bool:
        return math.hypot(max(left - x, 0, x - right), across) <= grow

    while start > first and near(start - 1):  # the root is not exact to the last bit, and the pixel that is on the edge must be the one the distance says
        start -= 1
    while start <= end and not near(start):
        start += 1
    while end < last and near(end + 1):
        end += 1
    while end >= start and not near(end):
        end -= 1
    return (start, end) if start <= end else None


def _stroke_columns(x0: float, y0: float, x1: float, y1: float, y: int, reach: float, width: int) -> "tuple[int, int] | None":
    """The first and last pixel of a row that a stroke can reach (a pixel more at each end, for the last bit of rounding); None if it cannot reach the row."""
    dy = y1 - y0
    if dy == 0:
        if abs(y0 - y) > reach:
            return None
        low, high = min(x0, x1), max(x0, x1)
    else:
        near, far = sorted(((y - reach - y0) / dy, (y + reach - y0) / dy))
        near, far = max(near, 0.0), min(far, 1.0)
        if near > far:
            return None
        low, high = sorted((x0 + (x1 - x0) * near, x0 + (x1 - x0) * far))
    first, last = max(0, math.floor(low - reach) - 1), min(width - 1, math.ceil(high + reach) + 1)
    return (first, last) if first <= last else None


def _from_segment(x: float, y: float, x0: float, y0: float, x1: float, y1: float) -> float:
    """How far the point is from the segment."""
    dx, dy = x1 - x0, y1 - y0
    length = dx * dx + dy * dy
    along = 0.0 if not length else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length))
    return math.hypot(x - (x0 + along * dx), y - (y0 + along * dy))


def mask_picture(mask: bytes, width: int, height: int) -> pictures.Picture:
    """The mask as a picture: white where to change, and the same as the alpha turned round (clear where to change)."""
    out = bytearray()
    for value in mask:
        out += bytes((value, value, value, 255 - value))
    return pictures.Picture(width, height, bytes(out))


def compose(original: pictures.Picture, made: pictures.Picture, mask: bytes) -> pictures.Picture:
    """The original, with what was made put over it by the mask: outside it every pixel is the original's, to the last bit.

    Where the mask is 255 the pixel is the made one's, in between the two are mixed. The alpha is the original's everywhere.
    """
    if (original.width, original.height) != (made.width, made.height) or len(mask) != original.width * original.height:
        raise FixError(f"the picture that came back is {made.width} by {made.height} pixels and the original is {original.width} by {original.height}.")
    before, after, out = original.pixels, made.pixels, bytearray(original.pixels)
    for place, value in enumerate(mask):
        if value:
            at = place * 4
            for channel in range(3):
                out[at + channel] = after[at + channel] if value == 255 else (before[at + channel] * (255 - value) + after[at + channel] * value + 127) // 255
    return pictures.Picture(original.width, original.height, bytes(out))


def pad(picture: pictures.Picture, mask: bytes) -> "tuple[pictures.Picture, bytes]":
    """The picture and its mask made to have sides that are multiples of 8, by repeating the last column and the last row."""
    width, height = -(-picture.width // SIDE_MULTIPLE) * SIDE_MULTIPLE, -(-picture.height // SIDE_MULTIPLE) * SIDE_MULTIPLE
    if (width, height) == (picture.width, picture.height):
        return picture, mask
    rows, mask_rows = [], []
    for y in range(height):
        source = min(y, picture.height - 1)
        row = picture.pixels[source * picture.width * 4 : (source + 1) * picture.width * 4]
        rows.append(row + row[-4:] * (width - picture.width))
        mask_rows.append((mask[source * picture.width : (source + 1) * picture.width] if y < picture.height else bytes(picture.width)) + bytes(width - picture.width))
    return pictures.Picture(width, height, b"".join(rows)), b"".join(mask_rows)


# A picture that was made small: the marks are brought to the large one


def _grid_lines(length: int, size: float, start: float) -> "list[tuple[int, int]]":
    """The cells along one side of a picture that the grid method cut: the same lines as pixelart/reduce.py draws (a cell is from line to line, the thin ones at the two ends are left out)."""
    found = sorted({0, length, *(min(length, max(0, int(round(start + step * size)))) for step in range(-1, int(length / size) + 3))})
    return [(near, far) for near, far in zip(found[:-1], found[1:]) if far - near >= 0.5 * size]


def _pair(numbers: dict, name: str) -> "tuple[int, int]":
    value = numbers.get(name)
    if not (isinstance(value, list) and len(value) == 2 and all(type(each) is int and each >= 0 for each in value)):
        raise FixError(f'the numbers of its reduction have "{name}" as {value!r}, and the chain writes two whole numbers there.')
    return value[0], value[1]


def reduction_of(origin: Any) -> dict:
    """The numbers of the reduce step of a picture that was made small, checked, or FixError saying what is missing (and so that it is to be redone).

    These say where each pixel of the small picture came from in the large one: "from" (the large), "subject_box" (the part that was cut: in the large picture, or in
    the grid of small pixels for the grid method, as "subject_box_in" says), "drawn" (the size of the subject on the small canvas), "placed_at" (its corner there)
    and "to" (the canvas); for the grid method also "cell", "phase", "first_cell_at" and "cells".
    """
    said = origin.get("pixel") if isinstance(origin, dict) else None
    numbers = ((said.get("numbers") or {}).get("reduce") if isinstance(said, dict) and isinstance(said.get("numbers"), dict) else None)
    if not isinstance(numbers, dict):
        raise FixError("its origin has no numbers of how it was made small, so a place of the small picture cannot be told in the large one")
    if "command" in numbers:
        raise FixError("a command of the project made it small, and what that command did to the places is not known")
    lacking = [name for name in ("from", "subject_box", "subject_box_in", "drawn", "placed_at", "to") if name not in numbers]
    if lacking:
        raise FixError(f"the numbers of how it was made small lack {', '.join(lacking)}, so a place of the small picture cannot be told in the large one (a round made before the chain kept them)")
    box = numbers["subject_box"]
    if not (isinstance(box, list) and len(box) == 4 and all(type(each) is int and each >= 0 for each in box) and box[0] < box[2] and box[1] < box[3]):
        raise FixError(f'the numbers of its reduction have "subject_box" as {box!r}, and the chain writes a box of whole numbers there.')
    if numbers["subject_box_in"] not in ("large", "small"):
        raise FixError('the numbers of its reduction say that the box of the subject is in "' + str(numbers["subject_box_in"]) + '", and the chain writes large or small there.')
    (wide, high), (across, down), (px, py), (cw, ch) = (_pair(numbers, name) for name in ("from", "drawn", "placed_at", "to"))
    if not (across and down and px + across <= cw and py + down <= ch):
        raise FixError("the numbers of its reduction put the subject partly outside the small picture.")
    if numbers["subject_box_in"] == "large":
        if box[2] > wide or box[3] > high:
            raise FixError("the numbers of its reduction put the box of the subject outside the large picture.")
        return numbers
    for name in ("cell", "phase", "first_cell_at", "cells"):
        if name not in numbers:
            raise FixError(f"the numbers of how the grid made it small lack {name}, so a place of the small picture cannot be told in the large one.")
    cell, phase = numbers["cell"], numbers["phase"]
    if not (isinstance(cell, (int, float)) and not isinstance(cell, bool) and cell > 0 and isinstance(phase, list) and len(phase) == 2 and all(isinstance(each, (int, float)) and not isinstance(each, bool) for each in phase)):
        raise FixError("the numbers of the grid are not what the chain writes.")
    columns, rows = _grid_lines(wide, cell, phase[0]), _grid_lines(high, cell, phase[1])
    if [len(columns), len(rows)] != list(_pair(numbers, "cells")) or list(_pair(numbers, "first_cell_at")) != [columns[0][0], rows[0][0]] or box[2] > len(columns) or box[3] > len(rows) or [box[2] - box[0], box[3] - box[1]] != [across, down]:
        raise FixError("the numbers of the grid do not agree with each other, so the cells of the large picture cannot be found.")
    return numbers


def _axes(numbers: dict) -> "tuple[Callable[[int, int], tuple[float, float] | None], Callable[[int, int], tuple[float, float] | None]]":
    """For each direction a function: the small pixels from the first to the last (both counted) -> where they come from in the large picture, (from, to) with to not counted, or None if none of them is on the subject."""
    wide, high = numbers["from"]
    drawn, placed, box = numbers["drawn"], numbers["placed_at"], numbers["subject_box"]
    if numbers["subject_box_in"] == "small":
        lines = [_grid_lines(wide, numbers["cell"], numbers["phase"][0]), _grid_lines(high, numbers["cell"], numbers["phase"][1])]

    def make(side: int) -> "Callable[[int, int], tuple[float, float] | None]":
        def span(first: int, last: int) -> "tuple[float, float] | None":
            first, last = max(first, placed[side]), min(last, placed[side] + drawn[side] - 1)
            if first > last:
                return None
            if numbers["subject_box_in"] == "small":
                cells = lines[side]
                return cells[first - placed[side] + box[side]][0], cells[last - placed[side] + box[side]][1]
            long = box[side + 2] - box[side]
            return box[side] + (first - placed[side]) * long / drawn[side], box[side] + (last + 1 - placed[side]) * long / drawn[side]

        return span

    return make(0), make(1)


def marked_cells(marks: "list[dict]", width: int, height: int) -> "list[tuple[int, int, int, int]]":
    """The small pixels the marks cover, as rectangles of pixels (left, top, right, bottom, all counted): a box is the pixels from its first corner to its last, a line the pixels it goes through, as the marked picture shows them."""
    cells: "set[tuple[int, int, int, int]]" = set()

    def nearest(value: float, side: int) -> int:
        return min(side - 1, max(0, math.floor(value + 0.5)))

    for mark in _scaled(marks, width, height):
        x0, y0, x1, y1 = mark["x0"], mark["y0"], mark["x1"], mark["y1"]
        if mark["type"] == "rectangle":
            cells.add((nearest(min(x0, x1), width), nearest(min(y0, y1), height), nearest(max(x0, x1), width), nearest(max(y0, y1), height)))
            continue
        steps = max(1, round(max(abs(x1 - x0), abs(y1 - y0))))
        for step in range(steps + 1):
            x, y = nearest(x0 + (x1 - x0) * step / steps, width), nearest(y0 + (y1 - y0) * step / steps, height)
            cells.add((x, y, x, y))
    return sorted(cells)


def large_marks(numbers: dict, marks: "list[dict]", small: "tuple[int, int]") -> dict:
    """The marks of a small picture brought to the large one it was made from: {"marks": [boxes of the large picture, in pixels, as _mask() has them], "zone": a byte for each small pixel, 1 inside the marks grown by one small pixel}.

    A mark that lies on the margin of the small picture, where there was no subject, has no place in the large one and is left out. FixError if none is left.
    """
    width, height = small
    across, down = _axes(numbers)
    wide, high = numbers["from"]
    zone = bytearray(width * height)
    found: "list[dict]" = []
    for left, top, right, bottom in marked_cells(marks, width, height):
        for row in range(max(0, top - 1), min(height - 1, bottom + 1) + 1):
            start = row * width
            zone[start + max(0, left - 1) : start + min(width - 1, right + 1) + 1] = b"\x01" * (min(width - 1, right + 1) - max(0, left - 1) + 1)
        sideways, upright = across(left, right), down(top, bottom)
        if sideways is None or upright is None:
            continue
        box = {"type": "rectangle"}
        for name, (low, high_), side in (("x", sideways, wide), ("y", upright, high)):
            first = min(side - 1, max(0, math.ceil(low - 0.5)))
            box[name + "0"], box[name + "1"] = first, min(side - 1, max(first, math.ceil(high_ - 0.5) - 1))
        if box not in found:
            found.append(box)
    if not found:
        raise FixError("the marks are on the margin of the small picture, where the large one had no subject: there is nothing of the large picture that they mark.")
    return {"marks": found, "zone": bytes(zone)}


def _png_size(data: bytes) -> "tuple[int, int]":
    if data[12:16] != b"IHDR" or len(data) < 24:
        raise FixError("the large picture has no header.")
    return struct.unpack(">II", data[16:24])


def _large_job(root: Path, folder: Path, document: dict, item: dict, origin: dict, marks: "list[dict]", small: "tuple[int, int]", home: "str | Path | None") -> dict:
    """What the retouch of an item that has a large picture needs, or FixError saying what is missing, in words that end up as the reason it is redone.

    The large picture (a PNG, as large as the numbers say), the marks brought to it, the small pixels that are marked, the settings of the chain that the item had,
    the method it was made small with, and the old numbers. Nothing is sent anywhere and nothing is written.
    """
    large = _large_of(lambda name: _round_file(folder, name), item.get("large"))
    if large is None:
        raise FixError(f'the large picture of "{item["id"]}" is not in the round any more')
    data = large.read_bytes()
    if pictures.kind_of(data[:16]) != "png":
        raise FixError(f'the large picture of "{item["id"]}" is not a PNG, and only a PNG can be retouched here')
    numbers = reduction_of(origin)
    if _png_size(data) != tuple(numbers["from"]):
        raise FixError(f"the large picture is {' by '.join(map(str, _png_size(data)))} pixels and the small one was made from one of {' by '.join(map(str, numbers['from']))}: it is not the picture the numbers tell of.")
    if small != tuple(numbers["to"]):
        raise FixError(f"the small picture is {' by '.join(map(str, small))} pixels and the numbers say {' by '.join(map(str, numbers['to']))}: it is not the picture the numbers tell of.")
    said = origin["pixel"]
    method = said.get("method") if isinstance(said.get("method"), str) else None
    if pixel.in_use(home) is None:
        raise FixError("the pixel art chain has no environment on this machine (Pillow and numpy), and a retouched large picture has to be made small again: run pixel setup, which says what it would install, or pixel use --python PATH")
    try:
        settings, _ = pixel.settings_for(root, origin.get("style") if isinstance(origin.get("style"), str) else None, document["family"], item["subject"], (origin.get("recipe") or {}).get("name") if isinstance(origin.get("recipe"), dict) else None)
    except (pixel.PixelError, formats.FormatError, OSError) as error:
        raise FixError(f"the settings of the pixel art chain for this picture cannot be read: {error}") from None
    if not pixel.is_on(settings, document["family"], method):
        raise FixError("the pixel art chain is not on for this picture any more (its style and recipe turn no step on), so a retouched large picture could not be made small again")
    return {"data": data, "numbers": numbers, "settings": settings, "method": method, **large_marks(numbers, marks, small)}


# What is marked in a round that was answered


def _answered(project: Path, round_name: str, home: "str | Path | None") -> "tuple[Path, dict, dict]":
    """The folder of the round, its document and its votes. FixError, with what to do, if the round has no votes yet."""
    if not round_name or rounds.slug(round_name) != round_name:
        raise FixError(f"{round_name!r} is not the name of a round.")
    folder = project / "keepcool" / "rounds" / round_name
    if not (folder / "round.json").is_file():
        raise FixError(f'there is no round "{round_name}" in this project.')
    votes = project / "keepcool" / "votes" / f"{round_name}.json"
    if not votes.is_file():
        waiting = any(entry["round"] == round_name for entry in review.waiting(project, home))
        raise FixError(f'the answers of "{round_name}" have not been collected: run review collect first.' if waiting else f'"{round_name}" has not been answered yet: its page is still open, or was never opened.')
    document = rounds.read(folder)
    try:
        votes_module._refuse_names(document)  # round.json may have been written by hand, and the ids of its items go into the paths of what is drawn
    except votes_module.VotesError as error:
        raise FixError(f"the round {round_name} cannot be used: {error}") from None
    return folder, document, formats.read(votes, "votes")


def _file_of(folder: Path, item: dict, frame: int) -> Path:
    frames = item.get("frames") or []
    name = frames[frame]["file"] if frames else item.get("file")
    path = (folder / name).resolve() if isinstance(name, str) else None
    if path is None or not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise FixError(f'the picture of "{item.get("id")}" is not in the round any more.')
    return path


def _retouch_problem(project: Path) -> "str | None":
    """Why the workflow "retouch" cannot be used, in words; None if it can."""
    try:
        workflow, _ = recipes.load_workflow(project, "retouch")
    except (recipes.RecipeError, formats.FormatError, OSError) as error:
        return str(error)
    titles = recipes._titles(workflow)
    lacking = [name for name in _TITLES if len(titles.get(name, [])) != 1]
    if lacking:
        return f'the workflow "retouch" has no node (or more than one) titled {", ".join(lacking)}'
    if sum("ckpt_name" in node["inputs"] for node in workflow.values()) != 1:
        return 'the workflow "retouch" has not exactly one node with a ckpt_name'
    return None


def _drawn_by_comfy(origin: Any) -> bool:
    return isinstance(origin, dict) and isinstance(origin.get("workflow"), dict) and isinstance(origin.get("parameters"), dict) and isinstance(origin.get("prompt"), str) and isinstance(origin.get("seed"), int)


def show(project: "str | Path", round_name: str, home: "str | Path | None" = None) -> dict:
    """For each item marked almost right: where, what was said, the marked picture, and how it can be corrected."""
    root = _project(project)
    folder, document, voted = _answered(root, round_name, home)
    items = {item["id"]: item for item in document["items"]}
    found = []
    retouch = _retouch_problem(root)
    for vote in voted["items"]:
        if vote.get("choice") != "almost" or vote.get("id") not in items:
            continue
        item = items[vote["id"]]
        one: dict = {"id": vote["id"], "subject": item["subject"]}
        origin = item.get("origin") or {}
        try:
            almost = vote.get("almost") or {}
            marks = checked_marks(almost, item)
        except FixError as error:  # the votes are a file that may have been written by hand
            one.update(marks=[], problem=str(error))
            one["how"], one["why"] = _how(item, origin, False, retouch)
            found.append(one)
            continue
        frame = almost.get("frame", 0)
        size, picture = None, None
        try:
            picture = pictures.read(_file_of(folder, item, frame).read_bytes())
            size = (picture.width, picture.height)
        except (FixError, OSError, pictures.PictureError, IndexError):
            pass
        warnings: "list[str]" = []
        if size:
            one["size"] = list(size)
            one["marks"] = pixel_marks(marks, *size)
            if picture is not None and marks and _all_clear(picture, one["marks"]):
                warnings.append("the marked part is clear, with no pixel in it: a correction changes the colours inside the marks and never the transparency, so a part that is missing cannot be added there. Mark the part that is next to the gap, or draw the picture again")
        else:
            one["marks"] = marks
        if "frame" in almost:
            one["frame"] = frame
        if almost.get("text"):
            one["text"] = almost["text"]
        if _drawn_by_comfy(origin):
            one["words"] = {"prompt": origin["prompt"], "negative": origin.get("negative", "")}
        if almost.get("reasons"):
            one["reasons"] = almost["reasons"]
        if vote.get("marked"):
            one["marked"] = str(root / "keepcool" / vote["marked"])
        large_problem = None
        if item.get("large") and marks and size and not item.get("frames") and _drawn_by_comfy(origin):
            try:
                job = _large_job(root, folder, document, item, origin, marks, size, home)
                one["on_large"] = {"size": list(job["numbers"]["from"]), "count": len(job["marks"]), "boxes": [[mark["x0"], mark["y0"], mark["x1"], mark["y1"]] for mark in job["marks"][:20]]}
            except FixError as error:
                large_problem = str(error)
        one["how"], one["why"] = _how(item, origin, bool(marks) and size is not None, retouch, large_problem)
        if one["how"] == "command":
            one["command"] = {name: origin[name] for name in ("name", "run") if name in origin}
        if warnings:
            one["warnings"] = warnings
        found.append(one)
    try:
        where = recipes.load_workflow(root, "retouch")[1]
    except (recipes.RecipeError, formats.FormatError, OSError):
        where = None
    return {"round": round_name, "kind": document["kind"], "family": document["family"], "retouch_workflow": where, "items": found}


def _all_clear(picture: pictures.Picture, boxes: "list[dict]") -> bool:
    """Whether every pixel inside the boxes (left, top, right, bottom, all counted) has no alpha at all."""
    for one in boxes:
        left, top, right, bottom = one["box"]
        for row in range(top, bottom + 1):
            if any(picture.pixels[(row * picture.width + left) * 4 + 3 : (row * picture.width + right) * 4 + 4 : 4]):
                return False
    return True


def _how(item: dict, origin: dict, marked: bool, retouch: "str | None", large_problem: "str | None" = None) -> "tuple[str, str]":
    """How an item can be corrected, and why that way."""
    if _drawn_by_comfy(origin):
        if item.get("frames"):
            return "redo", "ComfyUI drew it, and an animation is drawn again, not retouched"
        if not marked:
            return "redo", "ComfyUI drew it, and nothing is marked that a mask can be made of: change the words or the seed"
        if retouch:
            return "redo", f"ComfyUI drew it, but it cannot be retouched: {retouch}"
        if item.get("large"):
            if large_problem:
                return "redo", f"ComfyUI drew it and its large version was kept, but the marks cannot be brought to it: {large_problem}"
            return "retouch", "ComfyUI drew it and its large version was kept: the marks are brought to the large picture, only the marked part of that is drawn again, and it is made small again (outside the marks the small picture stays as it is)"
        return "retouch", "ComfyUI drew it, and only the marked part is drawn again"
    if origin.get("from") == "command":
        return "command", "a command of the project made it: change what it runs, with the marked picture in front"
    return "file", "nobody knows how it was made: edit the file by hand, or ask"


# Retouching


def _job(origin: dict, item_id: str, seed: int, prompt: str, negative: str, denoise: float, image: str, mask: str, workflow: dict) -> dict:
    parameters = {name: origin["parameters"][name] for name in _KEPT if name in origin["parameters"]}
    parameters.update(denoise=denoise, image=image, mask=mask)
    return {"item": item_id, "seed": seed, "prompt": prompt, "negative": negative, "parameters": parameters, "workflow": workflow}


def _words(text: str, more: "str | None", whole: "str | None", which: str) -> str:
    """The words with the new phrases added, none twice; or the whole new words, if they are given, instead of the old ones."""
    if whole is not None:
        if more is not None:
            raise FixError(f"the {which} is either added to or written whole, not both.")
        if not whole.strip():
            raise FixError(f"the whole {which} is empty.")
        return whole.strip()
    if not more:
        return text
    words = recipes._phrases(text)
    if not recipes._added(words, more):
        raise FixError(f"the {which} has all the words given already, so adding them changes nothing.")
    return ", ".join(words)


def retouch(
    project: "str | Path",
    round_name: str,
    item_id: str,
    images: int,
    *,
    prompt: "str | None" = None,
    negative: "str | None" = None,
    whole_prompt: "str | None" = None,
    whole_negative: "str | None" = None,
    denoise: float = DEFAULT_DENOISE,
    grow: int = DEFAULT_GROW,
    feather: int = DEFAULT_FEATHER,
    seed: "int | None" = None,
    keep_server: "bool | None" = None,
    confirmed: bool = False,
    home: "str | Path | None" = None,
    say: "Callable[[str], None]" = _say,
) -> dict:
    """Draws again the marked part of an item, images times (1 to 4), and makes the round that corrects round_name with the results.

    The marks in the votes file prove nothing about who asked (a project can ship them), so confirmed must be True: the caller
    passes it only after the person said yes, in the conversation, to this number of pictures. The number is never more than
    MOST_IMAGES, and the result says how many were made. Each picture is the original outside the mask. keep_server False stops the
    server at the end if this run started it; the default leaves it as it is.

    An item that has a large picture (pixel art) is retouched on that: the marks are brought to it, grow and feather are pixels of the large picture,
    and each retouched large picture is made small again by the chain, with the settings the item had; the new item has the small picture as its
    file and the retouched one as its large. Outside the marks (grown by one small pixel) the small picture is the old one when it has the size of
    the old one. A try that the chain refuses goes in with the retouched large picture as its file and says why. Everything that can be seen to be
    missing for this (the numbers of the reduction, the environment of the chain, its settings) is told before anything is sent to the server.
    """
    if type(images) is not int or not 1 <= images <= MOST_IMAGES:
        raise FixError(f"--images is how many pictures are drawn, from 1 to {MOST_IMAGES}: {images!r} was given.")
    if not isinstance(denoise, (int, float)) or isinstance(denoise, bool) or not 0 < denoise <= 1:
        raise FixError("--denoise is how far the marked part may move from what it was, above 0 and at most 1.")
    if seed is not None and (type(seed) is not int or not 0 <= seed <= formats.LARGEST_SEED - images):
        raise FixError(f"--seed is a whole number from 0 to {formats.LARGEST_SEED - images}.")
    if confirmed is not True:
        raise FixError(f"a retouch draws {images} new picture(s) with the workflow of this project: ask the person if they want that many, and only when they have said yes pass --yes-from-person.")
    if type(grow) is not int or type(feather) is not int or grow < 0 or feather < 0:
        raise FixError("grow and feather are numbers of pixels, whole and not less than 0.")
    root = _project(project)
    folder, document, voted = _answered(root, round_name, home)
    item = next((each for each in document["items"] if each["id"] == item_id), None)
    vote = next((each for each in voted["items"] if each.get("id") == item_id), None)
    if item is None:
        raise FixError(f'the round "{round_name}" has no item "{item_id}".')
    if vote is None or vote.get("choice") != "almost":
        raise FixError(f'"{item_id}" was not marked "almost" in "{round_name}", so there is nothing to correct.')
    marks = checked_marks(vote.get("almost") or {}, item)
    if not marks:
        raise FixError(f'"{item_id}" is "almost" but has no mark: with nothing to make a mask of, draw it again with generate redo.')
    origin = item.get("origin") or {}
    if item.get("frames"):
        raise FixError(f'"{item_id}" is an animation: it is not retouched, only drawn again.')
    if not _drawn_by_comfy(origin):
        raise FixError(f'"{item_id}" was not drawn by ComfyUI as far as its origin says, so it is not retouched: see "how" in fix show.')
    problem = _retouch_problem(root)
    if problem:
        raise FixError(f"cannot retouch: {problem}.")
    small = _file_of(folder, item, 0)
    job = None
    if item.get("large"):
        small_picture = pictures.read(small.read_bytes())
        try:
            job = _large_job(root, folder, document, item, origin, marks, (small_picture.width, small_picture.height), home)
        except FixError as error:
            raise FixError(f'"{item_id}" has a large version that was kept, and it cannot be retouched there ({error}): draw it again with generate redo.') from None
        sent = job["data"]
    else:
        sent = small.read_bytes()
    if sent[:8] == b"\x89PNG\r\n\x1a\n" and sent[24:25] == b"\x10":
        raise FixError(f'"{item_id}" is a PNG with 16 bits for each colour: it would come back with 8, everywhere, and not the original outside the mask. Make it 8 bits first.')
    warnings: "list[str]" = []

    def warn(text: str) -> None:
        warnings.append(text)
        say(text)

    colour = pictures.colour_chunks(sent, warn)
    original = pictures.read(sent)
    mask = _mask(original.width, original.height, job["marks"], grow, feather) if job else mask_of(original.width, original.height, marks, grow, feather)
    if not any(mask):
        raise FixError("the marks leave nothing of the picture to change.")
    flat, flat_mask = pad(original, mask)
    workflow, found = recipes.load_workflow(root, "retouch")
    first = secrets.randbelow(2**32) if seed is None else seed
    seeds = [first + number for number in range(images)]
    words, bad = _words(origin["prompt"], prompt, whole_prompt, "prompt"), _words(origin.get("negative", ""), negative, whole_negative, "negative prompt")
    try:
        filled = recipes.fill(workflow, _job(origin, item_id, seeds[0], words, bad, denoise, "image.png", "mask.png", found))
    except recipes.RecipeError as error:
        raise FixError(f"cannot retouch with the origin of this picture: {error}") from None
    try:
        client, started = (remote.ensure if remote.in_use(home) else server.ensure)(home)
    except (server.ServerError, comfy.ComfyError, formats.FormatError, OSError) as error:
        raise FixError(f"ComfyUI cannot be reached or started: {error}") from None
    say("ComfyUI was not running: it was started for this correction" if started else "ComfyUI is running already: it is used as it is")
    try:
        with server.drawing(home):
            return _draw(root, folder, round_name, document, item, origin, marks, original, mask, flat, flat_mask, seeds, words, bad, denoise, grow, feather, found, filled, client, started, keep_server, home, say, job, colour, warnings, small)
    finally:
        if started and keep_server is False:
            ended = generate._end_server(home, {"server": {"started": True}}, False, say)
            if not ended["stopped"]:
                say(f"ComfyUI could not be stopped: {ended['why']}")


def _draw(root, folder, round_name, document, item, origin, marks, original, mask, flat, flat_mask, seeds, words, bad, denoise, grow, feather, found, filled, client, started, keep_server, home, say, job, colour, warnings, small) -> dict:  # noqa: ANN001
    """The part of retouch() that talks to the server and makes the round."""
    problems = recipes._server_problems(client.address, [filled])
    if problems:
        raise FixError(f"ComfyUI at {client.address} cannot do this retouch: " + " | ".join(problems))
    done = server.wait_until_free(home, say=say)
    if not done["free"]:
        raise FixError(f"the graphics card stayed busy for {done['waited_s']:g} seconds: {done['why']}")
    token = secrets.token_hex(3)
    work = root / "keepcool" / "generated" / f"fix-{round_name}-{item['id']}-{token}"
    inside.write(root, work / "image.png", pictures.write_png(flat))
    inside.write(root, work / "mask.png", pictures.write_png(mask_picture(flat_mask, flat.width, flat.height)))
    try:
        names = (client.upload(work / "image.png"), client.upload(work / "mask.png"))
    except comfy.Unreachable as gone:
        raise FixError(f"ComfyUI stopped answering: {gone}") from None
    except comfy.ComfyError as error:
        raise FixError(f"ComfyUI did not take the picture: {error}") from None
    made, failed, entries = [], [], []
    identifiers = _try_ids(item["id"], {each["id"] for each in document["items"]}, len(seeds))
    where = "large/" if job else ""  # the retouched picture of a try: the file of the item, or the large one of it when the chain makes it small
    for number, seed in enumerate(seeds):
        identifier = identifiers[number]
        job_of_try = _job(origin, identifier, seed, words, bad, denoise, names[0], names[1], found)
        queued = None
        try:
            queued = client.submit(recipes.fill(_workflow(root), job_of_try), round=round_name, project=root, item=identifier)
            client.wait(queued)
            saved = client.pictures(queued)
            if not saved:
                raise FixError("ComfyUI finished the job and saved no picture. The workflow needs a Save node.")
            fetched = client.download(generate.picture_to_keep(saved), inside.place(root, work / "fetched"))
            result = pictures.read(fetched.read_bytes())
            if (result.width, result.height) != (flat.width, flat.height):
                raise FixError(f"the picture that came back is {result.width} by {result.height} pixels and what was sent is {flat.width} by {flat.height}.")
            result = pictures.crop(result, 0, 0, original.width, original.height)
            inside.write(root, work / where / f"{identifier}.png", pictures.write_png(compose(original, result, mask), colour))
        except KeyboardInterrupt:  # Ctrl-C: the job that was sent is not left in the queue of the server
            if queued is not None:
                with contextlib.suppress(comfy.ComfyError):
                    client.cancel(queued)
            raise
        except comfy.Unreachable as gone:
            failed.append({"seed": seed, "reason": str(gone)})
            break
        except (comfy.ComfyError, recipes.RecipeError, FixError, pictures.PictureError, OSError) as error:
            failed.append({"seed": seed, "reason": str(error)})
            say(f"seed {seed} failed: {error}")
            continue
        made.append(seed)
        retouched = {
            **{name: value for name, value in origin.items() if name not in ("plan", "seconds", "uncommitted", "commit", "from", "path", "file", "pixel")},
            "seed": seed,
            "prompt": words,
            "negative": bad,
            "parameters": job_of_try["parameters"],
            "workflow": found,
            "models": recipes.models_needed(filled),
            "retouch": {"round": round_name, "item": item["id"], "denoise": denoise, "grow": grow, "feather": feather, "marks": marks, "corrected": origin.get("seed"), **({"on": "large"} if job else {})},
        }
        entries.append({"id": identifier, "subject": item["subject"], "family": document["family"], "file": f"{where}{identifier}.png", **({"title": item["title"]} if item.get("title") else {}), "candidate_of": item["id"], "origin": retouched})
        say(f"{len(made)} of {len(seeds)} made: {identifier}")
    if not made:
        raise FixError("no picture was made: " + "; ".join(f"seed {each['seed']}: {each['reason']}" for each in failed))
    small_said = _made_small(root, work, entries, document, item, small, job, home, say, warnings) if job else None
    formats.write(inside.place(root, work / "sources.json"), "sources", {"items": entries, "created": formats.timestamp()})
    corrected = rounds.create(root, kind=document["kind"], source={"folder": work.relative_to(root).as_posix(), "family": document["family"]}, family=document["family"], corrects=round_name, only=[item["id"]], home=home)
    _restore_origins(root, corrected, {each["id"]: each["origin"] for each in entries})
    return {
        "round": corrected.name,
        "corrects": round_name,
        "item": item["id"],
        "asked": len(seeds),
        "made": len(made),
        "at_most": MOST_IMAGES,
        "failed": failed,
        "seeds": made,
        "server": {"started_by_this_run": started, "left_running": not (started and keep_server is False)},
        **({"pixel": small_said} if small_said is not None else {}),
        **({"warnings": warnings} if warnings else {}),
        "next": f'open its page: review open --round {corrected.name} --title "..."; it shows each picture next to what it was',
    }


def _made_small(root: Path, work: Path, entries: "list[dict]", document: dict, item: dict, small: Path, job: dict, home: "str | Path | None", say: "Callable[[str], None]", warnings: "list[str]") -> dict:
    """Makes the retouched large pictures of the tries small again, once for all of them, and puts the results in the entries: file (the small picture), large, and origin["pixel"].

    The chain is run with the settings the item had and the method it was made small with, and only if the project approves what it would run (as everywhere). A try that
    the chain refuses, or all of them if it cannot run, keeps the retouched large picture as its file, with "pixel_refused" saying why and a warning in the result. Outside
    the marks (grown by one small pixel) the new small picture is the old one if the two are the same size; if not, the new one is kept as it is and the result says so.
    Returns {"made": [ids], "stitched": [ids], "moved": [{"item", "why"}], "kept_new": [{"item", "why"}], "refused": [{"item", "why"}]}.
    """
    family, method = document["family"], job["method"]
    old_data = small.read_bytes()
    old = pictures.read(old_data)
    old_colour = pictures.colour_chunks(old_data)
    report: dict = {"made": [], "stitched": [], "moved": [], "kept_new": [], "refused": []}
    say(f"making {len(entries)} retouched large picture(s) small again")
    try:
        done = pixel.process(root, None, family, item["subject"], [work / "large" / f"{entry['id']}.png" for entry in entries], work / "chain", home, trust.allowed(root, Path(home) if home else None), method, settings=job["settings"])
        if not done.get("applied"):
            raise pixel.PixelError("the chain is not on for it")
    except (pixel.PixelError, formats.FormatError, rounds.RoundError, OSError) as error:
        done = {"files": [], "numbers": {}, "warnings": [], "refused": {}, "failure": str(error)}
    for text in done["warnings"]:
        if text not in warnings:
            warnings.append(text)
    made_files = {Path(name).stem: Path(name) for name in done["files"]}
    for entry in entries:
        name = f"{entry['id']}.png"
        why = done.get("failure") or done["refused"].get(name) or (None if entry["id"] in made_files else "the chain made no picture of it")
        if why:
            entry["pixel_refused"] = why
            report["refused"].append({"item": entry["id"], "why": why})
            warnings.append(f"{entry['id']}: the chain did not make the retouched large picture small ({why}), so the large picture is the picture of this try")
            continue
        new_data = made_files[entry["id"]].read_bytes()
        new = pictures.read(new_data)
        numbers = done["numbers"].get(name, {})
        if (new.width, new.height) == (old.width, old.height):
            moved = [each for each in _PLACE if (job["numbers"].get(each)) != (numbers.get("reduce") or {}).get(each)]
            new_data = pictures.write_png(_outside_marks(old, new, job["zone"]), old_colour)
            report["stitched"].append(entry["id"])
            if moved:
                report["moved"].append({"item": entry["id"], "why": f"outside the marks it is the old small picture, but the subject is not at the same place as before ({', '.join(moved)} changed), so the join may show"})
        else:
            report["kept_new"].append({"item": entry["id"], "why": f"the new small picture is {new.width} by {new.height} pixels and the old one {old.width} by {old.height} (the subject changed shape), so it is left as the chain made it and the part outside the marks is not the old one"})
        inside.write(root, work / "small" / name, new_data)
        entry["file"], entry["large"] = f"small/{name}", f"large/{name}"
        entry["origin"]["pixel"] = {**pixel.applied(job["settings"], family, method), "numbers": numbers}
        report["made"].append(entry["id"])
    for each in report["moved"] + report["kept_new"]:
        warnings.append(f"{each['item']}: {each['why']}")
    return report


def _outside_marks(old: pictures.Picture, new: pictures.Picture, zone: bytes) -> pictures.Picture:
    """The new small picture, but with the pixel of the old one wherever the zone has none."""
    out = bytearray(new.pixels)
    for place, inside_the_marks in enumerate(zone):
        if not inside_the_marks:
            out[place * 4 : place * 4 + 4] = old.pixels[place * 4 : place * 4 + 4]
    return pictures.Picture(new.width, new.height, bytes(out))


def _try_ids(identifier: str, taken: "set[str]", count: int) -> "list[str]":
    """The ids of the new tries: the id of the item, then <id>-2, <id>-3 ... that no item of the round has, short enough to fit with the number."""
    found = [identifier]
    number = 2
    while len(found) < count:
        candidate = f"{identifier[:50]}-{number}"
        number += 1
        if candidate not in taken and candidate not in found:
            found.append(candidate)
    return found


def _workflow(project: Path) -> dict:
    return recipes.load_workflow(project, "retouch")[0]


# The command


def main(arguments: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(prog="python kc.py fix", description="Correcting one picture: mark what is wrong, then correct it the way it was made.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("open", "makes a round of one picture and opens the page where it is marked"),
        ("show", "after review collect: where the marks are and how each picture can be corrected"),
        ("retouch", "draws the marked part again with ComfyUI and makes the round that corrects the old one"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "open":
            which = one.add_mutually_exclusive_group(required=True)
            which.add_argument("--image", help="a picture of the project")
            which.add_argument("--approved", help="the id of an approved item of the registry")
            one.add_argument("--title", help="the title of the page")
        else:
            one.add_argument("--round", required=True, help="the round that was answered")
        if action == "retouch":
            one.add_argument("--item", required=True, help="the item marked almost right")
            one.add_argument("--images", type=int, required=True, help=f"how many pictures to draw, 1 to {MOST_IMAGES}")
            for name in ("prompt", "negative"):
                words = one.add_mutually_exclusive_group()
                words.add_argument(f"--{name}", help=f"words to add to the {name} the picture was made with")
                words.add_argument(f"--whole-{name}", help=f"the {name} to use instead of the one the picture was made with")
            one.add_argument("--denoise", type=float, default=DEFAULT_DENOISE, help="how far the marked part may move from what it was, up to 1")
            one.add_argument("--grow", type=int, default=DEFAULT_GROW, help="pixels the marks are made larger by")
            one.add_argument("--feather", type=int, default=DEFAULT_FEATHER, help="pixels of soft edge round the marked part")
            one.add_argument("--seed", type=int, help="the first seed; the others follow it")
            one.add_argument("--yes-from-person", action="store_true", help="the person has said yes, in the conversation, to this many pictures (required)")
            stop = one.add_mutually_exclusive_group()
            stop.add_argument("--keep-server", action="store_true", help="leave ComfyUI running (the default)")
            stop.add_argument("--stop-server", action="store_true", help="stop ComfyUI at the end if this command started it")
    options = parser.parse_args(arguments)
    home = Path(options.home) if options.home else None
    try:
        if options.action == "open":
            result = open_picture(options.project, image=options.image, approved=options.approved, title=options.title, home=home)
        elif options.action == "show":
            result = show(options.project, options.round, home)
        else:
            result = retouch(
                options.project, options.round, options.item, options.images, prompt=options.prompt, negative=options.negative,
                whole_prompt=options.whole_prompt, whole_negative=options.whole_negative, denoise=options.denoise,
                grow=options.grow, feather=options.feather, seed=options.seed, keep_server=False if options.stop_server else None, confirmed=options.yes_from_person, home=home,
            )
        print(json.dumps(result))
    except (OSError, ValueError) as error:  # FixError, RoundError, FormatError, ReviewError and RecipeError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
