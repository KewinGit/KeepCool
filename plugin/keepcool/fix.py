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
    python kc.py fix retouch --project . --round R --item I --images N [--prompt WORDS] [--negative WORDS] [--denoise 0.6]
                             [--grow 24] [--feather 12] [--seed N] [--keep-server | --stop-server] [--home H]
        draws the marked part again, N pictures (1 to 4), and makes the round that corrects R with them, which shows each next to
        what it was.

The origin of a file is found by its SHA-256 among the items of the rounds and the approved pictures of the project; a file nobody
knows has the origin {"from": "file", "path": ...}. The marks are of a picture of the round: places from 0 to 1 across it, as the
pages write them; here they are told in pixels.

The mask is white where the picture is to change: the marks (a box as it is, a line as a stroke) grown by "grow" pixels, then a soft edge
of "feather" pixels outward. It is written as a PNG whose red, green and blue are the mask and whose alpha is its opposite, so that
the retouch workflow reads it whichever channel its mask node is set to. A picture whose sides are not multiples of 8 (which the model
wants) is padded by repeating its edge, and cut back afterwards.

A picture whose large version was kept (pixel art) is not retouched: the small one would no longer be what the large one says. Nothing
is written in the project but through inside.py, and a picture is read as it is, never through a link.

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
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import approvals, comfy, formats, generate, inside, pictures, recipes, remote, review, rounds, server
from . import votes as votes_module

#: How many pictures a correction draws, at most, whatever is asked.
MOST_IMAGES = 4

#: The largest file of a round that is read to be compared with a picture.
MOST_BYTES = 100 * 1024 * 1024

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
    """A picture of the project that can be corrected: its path and its kind. FixError for anything else, in plain words."""
    where = os.path.abspath(name)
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


def mask_of(width: int, height: int, marks: "list[dict]", grow: int = DEFAULT_GROW, feather: int = DEFAULT_FEATHER) -> bytes:
    """The mask of the marks, a byte for each pixel, row after row: 255 where the picture is to change, 0 where it must not.

    A box is filled and a line is a stroke; both are grown by grow pixels (with round corners), and feather pixels more fall off
    from 255 to 0. Where two marks meet the larger value counts. Whatever lies outside the picture is cut off, a mark that is
    all outside it too.
    """
    if grow < 0 or feather < 0:
        raise FixError("grow and feather are numbers of pixels, not less than 0.")
    mask = bytearray(width * height)
    reach = grow + feather
    for mark in _scaled(marks, width, height):
        x0, y0, x1, y1 = mark["x0"], mark["y0"], mark["x1"], mark["y1"]
        left, right, top, bottom = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        for y in range(max(0, math.floor(top - reach)), min(height - 1, math.ceil(bottom + reach)) + 1):
            for x in range(max(0, math.floor(left - reach)), min(width - 1, math.ceil(right + reach)) + 1):
                if mark["type"] == "rectangle":
                    distance = math.hypot(max(left - x, 0, x - right), max(top - y, 0, y - bottom))
                else:
                    distance = _from_segment(x, y, x0, y0, x1, y1)
                if distance <= grow:
                    value = 255
                elif feather and distance < reach:
                    value = round(255 * (reach - distance) / feather)
                else:
                    continue
                if value > mask[y * width + x]:
                    mask[y * width + x] = value
    return bytes(mask)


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
        item, almost = items[vote["id"]], vote.get("almost") or {}
        one: dict = {"id": vote["id"], "subject": item["subject"]}
        marks = almost.get("marks") or []
        frame = almost.get("frame", 0)
        size = None
        try:
            picture = pictures.read(_file_of(folder, item, frame).read_bytes())
            size = (picture.width, picture.height)
        except (FixError, OSError, pictures.PictureError, IndexError):
            pass
        if size:
            one["size"] = list(size)
            one["marks"] = pixel_marks(marks, *size)
        else:
            one["marks"] = marks
        if "frame" in almost:
            one["frame"] = frame
        if almost.get("text"):
            one["text"] = almost["text"]
        if almost.get("reasons"):
            one["reasons"] = almost["reasons"]
        if vote.get("marked"):
            one["marked"] = str(root / "keepcool" / vote["marked"])
        origin = item.get("origin") or {}
        one["how"], one["why"] = _how(item, origin, bool(marks) and size is not None, retouch)
        if one["how"] == "command":
            one["command"] = {name: origin[name] for name in ("name", "run") if name in origin}
        found.append(one)
    try:
        where = recipes.load_workflow(root, "retouch")[1]
    except (recipes.RecipeError, formats.FormatError, OSError):
        where = None
    return {"round": round_name, "kind": document["kind"], "family": document["family"], "retouch_workflow": where, "items": found}


def _how(item: dict, origin: dict, marked: bool, retouch: "str | None") -> "tuple[str, str]":
    """How an item can be corrected, and why that way."""
    if _drawn_by_comfy(origin):
        if item.get("frames"):
            return "redo", "ComfyUI drew it, and an animation is drawn again, not retouched"
        if item.get("large"):
            return "redo", "ComfyUI drew it, but its large version was kept and a retouch would leave the small one different from it"
        if not marked:
            return "redo", "ComfyUI drew it, and nothing is marked that a mask can be made of: change the words or the seed"
        if retouch:
            return "redo", f"ComfyUI drew it, but it cannot be retouched: {retouch}"
        return "retouch", "ComfyUI drew it, and only the marked part is drawn again"
    if origin.get("from") == "command":
        return "command", "a command of the project made it: change what it runs, with the marked picture in front"
    return "file", "nobody knows how it was made: edit the file by hand, or ask"


# Retouching


def _job(origin: dict, item_id: str, seed: int, prompt: str, negative: str, denoise: float, image: str, mask: str, workflow: dict) -> dict:
    parameters = {name: origin["parameters"][name] for name in _KEPT if name in origin["parameters"]}
    parameters.update(denoise=denoise, image=image, mask=mask)
    return {"item": item_id, "seed": seed, "prompt": prompt, "negative": negative, "parameters": parameters, "workflow": workflow}


def _words(text: str, more: "str | None", which: str) -> str:
    """The words with the new phrases added, none twice."""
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
    """
    if type(images) is not int or not 1 <= images <= MOST_IMAGES:
        raise FixError(f"--images is how many pictures are drawn, from 1 to {MOST_IMAGES}: {images!r} was given.")
    if not isinstance(denoise, (int, float)) or isinstance(denoise, bool) or not 0 < denoise <= 1:
        raise FixError("--denoise is how far the marked part may move from what it was, above 0 and at most 1.")
    if seed is not None and (type(seed) is not int or not 0 <= seed <= formats.LARGEST_SEED - images):
        raise FixError(f"--seed is a whole number from 0 to {formats.LARGEST_SEED - images}.")
    if confirmed is not True:
        raise FixError(f"a retouch draws {images} new picture(s) with the workflow of this project: ask the person if they want that many, and only when they have said yes pass --yes-from-person.")
    root = _project(project)
    folder, document, voted = _answered(root, round_name, home)
    item = next((each for each in document["items"] if each["id"] == item_id), None)
    vote = next((each for each in voted["items"] if each.get("id") == item_id), None)
    if item is None:
        raise FixError(f'the round "{round_name}" has no item "{item_id}".')
    if vote is None or vote.get("choice") != "almost":
        raise FixError(f'"{item_id}" was not marked "almost" in "{round_name}", so there is nothing to correct.')
    marks = (vote.get("almost") or {}).get("marks") or []
    if not marks:
        raise FixError(f'"{item_id}" is "almost" but has no mark: with nothing to make a mask of, draw it again with generate redo.')
    origin = item.get("origin") or {}
    if item.get("frames"):
        raise FixError(f'"{item_id}" is an animation: it is not retouched, only drawn again.')
    if item.get("large"):
        raise FixError(f'"{item_id}" has a large version that was kept, and a retouch of the small picture would no longer be what the large one says: correct the large picture and make the small one again.')
    if not _drawn_by_comfy(origin):
        raise FixError(f'"{item_id}" was not drawn by ComfyUI as far as its origin says, so it is not retouched: see "how" in fix show.')
    problem = _retouch_problem(root)
    if problem:
        raise FixError(f"cannot retouch: {problem}.")
    sent = _file_of(folder, item, 0).read_bytes()
    if sent[:8] == b"\x89PNG\r\n\x1a\n" and sent[24:25] == b"\x10":
        raise FixError(f'"{item_id}" is a PNG with 16 bits for each colour: it would come back with 8, everywhere, and not the original outside the mask. Make it 8 bits first.')
    original = pictures.read(sent)
    mask = mask_of(original.width, original.height, marks, grow, feather)
    if not any(mask):
        raise FixError("the marks leave nothing of the picture to change.")
    flat, flat_mask = pad(original, mask)
    workflow, found = recipes.load_workflow(root, "retouch")
    first = secrets.randbelow(2**32) if seed is None else seed
    seeds = [first + number for number in range(images)]
    words, bad = _words(origin["prompt"], prompt, "prompt"), _words(origin.get("negative", ""), negative, "negative prompt")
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
            return _draw(root, folder, round_name, document, item, origin, marks, original, mask, flat, flat_mask, seeds, words, bad, denoise, grow, feather, found, filled, client, started, keep_server, home, say)
    finally:
        if started and keep_server is False:
            ended = generate._end_server(home, {"server": {"started": True}}, False, say)
            if not ended["stopped"]:
                say(f"ComfyUI could not be stopped: {ended['why']}")


def _draw(root, folder, round_name, document, item, origin, marks, original, mask, flat, flat_mask, seeds, words, bad, denoise, grow, feather, found, filled, client, started, keep_server, home, say) -> dict:  # noqa: ANN001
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
    for number, seed in enumerate(seeds):
        identifier = identifiers[number]
        job = _job(origin, identifier, seed, words, bad, denoise, names[0], names[1], found)
        queued = None
        try:
            queued = client.submit(recipes.fill(_workflow(root), job), round=round_name, project=root, item=identifier)
            client.wait(queued)
            saved = client.pictures(queued)
            if not saved:
                raise FixError("ComfyUI finished the job and saved no picture. The workflow needs a Save node.")
            fetched = client.download(generate.picture_to_keep(saved), inside.place(root, work / "fetched"))
            result = pictures.read(fetched.read_bytes())
            if (result.width, result.height) != (flat.width, flat.height):
                raise FixError(f"the picture that came back is {result.width} by {result.height} pixels and what was sent is {flat.width} by {flat.height}.")
            result = pictures.crop(result, 0, 0, original.width, original.height)
            inside.write(root, work / f"{identifier}.png", pictures.write_png(compose(original, result, mask)))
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
            **{name: value for name, value in origin.items() if name not in ("plan", "seconds", "uncommitted", "commit", "from", "path", "file")},
            "seed": seed,
            "prompt": words,
            "negative": bad,
            "parameters": _job(origin, identifier, seed, words, bad, denoise, names[0], names[1], found)["parameters"],
            "workflow": found,
            "models": recipes.models_needed(filled),
            "retouch": {"round": round_name, "item": item["id"], "denoise": denoise, "grow": grow, "feather": feather, "marks": marks, "corrected": origin.get("seed")},
        }
        entries.append({"id": identifier, "subject": item["subject"], "family": document["family"], "file": f"{identifier}.png", **({"title": item["title"]} if item.get("title") else {}), "candidate_of": item["id"], "origin": retouched})
        say(f"{len(made)} of {len(seeds)} made: {identifier}")
    if not made:
        raise FixError("no picture was made: " + "; ".join(f"seed {each['seed']}: {each['reason']}" for each in failed))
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
        "next": f'open its page: review open --round {corrected.name} --title "..."; it shows each picture next to what it was',
    }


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
            one.add_argument("--prompt", help="words to add to the prompt")
            one.add_argument("--negative", help="words to add to the negative prompt")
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
                options.project, options.round, options.item, options.images, prompt=options.prompt, negative=options.negative, denoise=options.denoise,
                grow=options.grow, feather=options.feather, seed=options.seed, keep_server=False if options.stop_server else None, confirmed=options.yes_from_person, home=home,
            )
        print(json.dumps(result))
    except (OSError, ValueError) as error:  # FixError, RoundError, FormatError, ReviewError and RecipeError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
