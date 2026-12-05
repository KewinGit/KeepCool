"""Rounds: the pictures, animations and sounds that a person is asked to judge together.

A round starts from a source, which is one of two things:

- a folder of files;
- a command of the project that writes files into an empty folder. It runs only if whoever calls
  create() says that this command may run.

If the folder holds a file named sources.json (format "keepcool/sources"), that file says what
there is. One item:

    {"subject": "knight", "family": "creatures", "file": "knight.png"}
    {"subject": "knight-walk", "frames": [{"file": "walk-01.png", "ms": 80}, ...], "scene": "meadow"}
    {"subject": "knight-walk", "sheet": {"file": "walk.png", "columns": 6, "rows": 1}, "ms": 80}

with, if wanted, an "id", a "title" to show, "ms" (one number, or one per frame) for a sheet, and any
field of the project's own, which is kept. A sound may say what it is, `"sound": {"genre": "music", "class": "stinger", "duration": 30, "loop": true,
"loudness": -16, "series": 3}` (only the fields that are known; see formats.sound_problems), and where it came from, under "provenance"
(formats.provenance_problems); both are checked, and both go into round.json as they are. A sound made by a recipe has them from the recipe. A sound of a folder
may also have its provenance in a file next to it, named like the sound with ".provenance.json" in place of its extension (hit.wav, hit.provenance.json), with or
without a sources.json; an item of the list that says its own "provenance" does not read it. Next to the items, "sequences" says which of them are also seen
one after the other, named by their id:

    "sequences": [{"title": "Combo", "items": ["slash", "backslash", "uppercut"]}]

Without sources.json the names speak:

- "red-potion-2.png" is another try at the subject "red-potion";
- a file in a subfolder belongs to the subject named like the subfolder;
- a subfolder whose pictures are named with a number only, or "frame" and a number, is an animation,
  and the sounds or other files next to them are items of that subject;
- the subject of a file in nested subfolders is the path of its folder, with spaces: "knight walk" for
  knight/walk.

The pieces of an animation may come with the parts of a character and its named points (head, torso, sword; shoulder, hand,
origin), which checks that look at one part or one point need, and which the project provides: KeepCool never works them
out. They are optional. They are one JSON file of the format "keepcool/parts" (see parts.py), with one entry for each frame, in
order: its "size" [width, height], its "masks" (for each part, the pixels it covers, also those that are hidden, as a
run-length encoding over the pixels row by row: a list of runs that alternate outside, inside, outside... starting with
outside) and its "points" ({"hand": [x, y]}; a point may be missing from some frames). Where to put the file:

- in sources.json, an animation item says "parts": "walk.parts.json", a path inside the folder of the list, with no "..";
- without sources.json, a file named parts.json in the subfolder that holds the numbered frames is the parts of that animation;
- a command writes the same things into its folder.

The file is checked when the round is made: a file that is not as the format says, a different number of entries from the
frames, or a size that is not the size of its frame, stop the round, with the item and the problem told. "parts" on an item that
is not an animation is an error too. The file is copied into the round next to the frames (images/<id>/parts.json), and the
item in round.json says it: "parts": "images/<id>/parts.json". parts.load() reads it back.

An animation ends up as separate frames with their milliseconds, wherever it comes from: a list of
files, a sheet cut into pieces, or a GIF taken apart.

A round is a folder, keepcool/rounds/<family>-<number>, with round.json and copies of the files, so
that it stays the same when the project moves on. Every item carries its origin: the command or the
folder, and the commit of the project. For what a command draws, the round also lists the changes not
committed yet, as git saw them before the command ran; if git cannot say, the round says that it
cannot ("uncommitted_unknown") instead of listing nothing. Git is only read.

A round may replace one that no person has seen yet (create(replaces=...)): what was wrong with some
of its pictures was found before they were shown, the project made them again, and the new round has the
new ones. The old versions are kept in the folder redone/ of the new round, and round.json lists them
with why each was redone and which pass it was (at most two for a subject: after that the picture is
shown as it is, with its marks). A round that was shown, answered or voted is never replaced.

Only files that really are in the source folder are taken: a link, or a Windows junction, that leads
out of it or back up to a folder above is not followed, and neither are hidden folders, node_modules
and the keepcool folder of the project. A command runs without a shell (a Windows script that needs one is given
plain arguments only), and a program is looked for only in the folders of the PATH (see find_program()),
never in the folder the command runs in.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator

from . import formats, inside, parts, pictures

#: What each extension must really be inside, and the type of item it makes.
FILES = {
    ".png": ("png", "image"),
    ".gif": ("gif", "image"),
    ".jpg": ("jpeg", "image"),
    ".jpeg": ("jpeg", "image"),
    ".webp": ("webp", "image"),
    ".svg": ("svg", "image"),
    ".wav": ("wav", "audio"),
    ".flac": ("flac", "audio"),
    ".ogg": ("ogg", "audio"),
    ".opus": ("ogg", "audio"),  # Opus lives in an Ogg container, and its first bytes say Ogg
    ".mp3": ("mp3", "audio"),
}

DEFAULT_MS = 100
LONGEST_MS = 60_000
COMMAND_TIMEOUT_S = 900

#: How many times the same subject is redone before a person sees it. After that it is shown as it is.
MOST_PASSES = 2
THUMBNAIL_SIDE = 256

#: A folder left by an attempt that was never finished is cleared away when it is older than this.
OLD_WORK_S = 24 * 3600

#: How many bytes of a file are looked at to know what it is: enough for pictures.kind_of() to see into a drawing.
_LOOK = 2100

_ON_WINDOWS = os.name == "nt"

#: The Windows flag of a process that is started and waits to be let go (see _Job).
_CREATE_SUSPENDED = 0x00000004

#: How often the wait for a command looks at whether it has to be stopped.
_BEAT_S = 0.2

#: What the Windows command shell reads as its own when it runs a .cmd or .bat file, whatever the program asks for.
_SHELL_CHARACTERS = '%^&|<>!"\r\n'

#: The variables with which git is told where a repository is. Passed on, they would make it ask about another one.
_GIT_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)

_TRY = re.compile(r"(?:[-_ .](?:v|s|seed)?\d+|\(\d+\)|\d+)$", re.IGNORECASE)
_RESERVED = re.compile(r"con|prn|aux|nul|(?:com|lpt)\d")  # Windows keeps these names for its devices
_PLACEHOLDER = re.compile(r"\{([a-z]+)\}")  # all replaced in one go: what one becomes is never searched for another
_FRAME = re.compile(r"^(?:frame|f)?[-_ ]?(\d+)$", re.IGNORECASE)


class RoundError(ValueError):
    """A round cannot be made. The message says what to change."""


class NotAllowed(RoundError):
    """The command of a source has not been approved on this machine."""


@dataclass
class Item:
    """One thing to judge, before it is copied into a round. Paths are still those of the source."""

    subject: str
    family: "str | None"
    type: str
    file: "Path | None" = None
    frames: "list[tuple[Path, int]]" = field(default_factory=list)
    sheet: "dict | None" = None
    large: "Path | None" = None  # a larger version of the picture of file, which travels with the item
    before: "dict | None" = None  # a picture to show next to this one, from a source that says "before": {"file": Path, "large": Path | None, "round", "entry"}
    id: "str | None" = None
    extra: dict = field(default_factory=dict)
    parts: "Path | None" = None  # the parts and points of the frames of an animation, in the format of parts.py
    place: str = ""  # where a list put the item ("item 3"), for the messages about it
    parts_name: str = ""  # the parts file as the list or the folder wrote it, for the messages about it


# Where a round comes from


def read_folder(folder: "str | Path", family: "str | None" = None, skip: "str | Path | None" = None) -> "list[Item]":
    """What a folder offers: the items of its sources.json or, without one, what the names say.

    skip is a folder that is not walked into when there is no list, such as the keepcool folder of the project.
    """
    try:
        folder = Path(folder).resolve()
        skipped = Path(skip).resolve() if skip is not None else None
    except (OSError, RuntimeError, ValueError):
        raise RoundError(f"{folder}: there is no such folder.") from None
    if not folder.is_dir():
        raise RoundError(f"{folder}: there is no such folder.")
    listed = folder / "sources.json"
    try:
        items = _listed(folder, formats.read(listed, "sources")["items"]) if listed.is_file() else _named(folder, skipped)
    except formats.FormatError as error:
        raise RoundError(str(error)) from None
    if not items:
        raise RoundError(f"{folder}: nothing to show. The files taken are: {', '.join(sorted(FILES))}.")
    for item in items:
        item.family = item.family or family
    return items


def _named(folder: Path, skipped: "Path | None") -> "list[Item]":
    """The items of a folder without a list."""
    items: "list[Item]" = []
    for here, subfolders, names in os.walk(folder):
        place = Path(here)
        place_now = _resolved(place)
        if place_now is None:
            continue
        listed_folders = list(subfolders)
        subfolders[:] = sorted(name for name in subfolders if _worth_walking(place / name, folder, place_now, skipped))
        files = [place / name for name in sorted(names, key=_natural) if not name.startswith(".") and Path(name).suffix.lower() in FILES and _regular(place / name, folder)]
        subject = " ".join(place.relative_to(folder).parts)
        pictures_here = [path for path in files if FILES[path.suffix.lower()][1] == "image"]
        if place != folder and len(pictures_here) > 1 and all(_FRAME.match(path.stem) for path in pictures_here):
            in_order = sorted(pictures_here, key=lambda path: int(_FRAME.match(path.stem).group(1)))  # type: ignore[union-attr]
            animation = Item(subject=subject, family=None, type="animation", frames=[(_checked(path), DEFAULT_MS) for path in in_order])
            # Looked for by the name the walk gives, so that it is the same on every system (Windows and macOS would match "Parts.JSON" otherwise).
            # A folder that is not an animation may have a file of this name for other reasons, and it is left alone.
            if "parts.json" in names or "parts.json" in listed_folders:
                beside = place / "parts.json"
                if "parts.json" not in names or not _regular(beside, folder):
                    raise RoundError(f'"{subject}": parts.json is next to the frames, and it is not a file of this folder (it is a folder, or a link that leads out of it or nowhere)')
                animation.parts, animation.parts_name = beside, "parts.json"
            items.append(animation)
            files = [path for path in files if path not in pictures_here]
        for path in files:
            items.append(_beside(Item(subject=subject if place != folder else _TRY.sub("", path.stem) or path.stem, family=None, type=FILES[path.suffix.lower()][1], file=_checked(path)), folder))
    return items


#: What a file with the provenance of a sound is called, next to the sound: "hit.wav" has "hit.provenance.json".
PROVENANCE_SUFFIX = ".provenance.json"


def provenance_file(sound: Path) -> Path:
    """Where the provenance of a sound that sits in a folder is, if it has one: next to it, with the name of the sound and ".provenance.json" in place of its extension."""
    return sound.with_name(sound.stem + PROVENANCE_SUFFIX)


def _beside(item: Item, folder: Path) -> Item:
    """The provenance of a sound, read from the file next to it, if the item has none of its own (a list that says it wins) and the file is there.

    The file is of the kind "provenance" and is read as a file of the folder: a link that leads out of it is not followed. A file that is not sound is a
    problem of the round, told with the sound it is for, because a provenance that is silently left out would look like a sound that has none.
    """
    if item.type != "audio" or item.file is None or "provenance" in item.extra:
        return item
    beside = provenance_file(item.file)
    if not _regular(beside, folder):
        return item
    try:
        item.extra["provenance"] = formats.read_provenance(beside)
    except formats.FormatError as error:
        raise RoundError(str(error)) from None
    return item


def _resolved(path: Path) -> "Path | None":
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):  # a link that leads round in circles
        return None


def _worth_walking(path: Path, root: Path, parent: Path, skipped: "Path | None") -> bool:
    """Whether to go into a subfolder: not hidden, not node_modules, not the folder to skip, and really inside the root.

    A link (or junction) that leads outside, or to the folder it is in or one above, is not followed:
    that would show other people's files, or never end.
    """
    if path.name.startswith(".") or path.name.lower() == "node_modules":
        return False
    real = _resolved(path)
    if real is None or not real.is_relative_to(root) or parent.is_relative_to(real):
        return False
    return skipped is None or real != skipped


def _regular(path: Path, root: Path) -> bool:
    """Whether a file found while walking is a regular file that really lies inside the root (not a link to elsewhere)."""
    real = _resolved(path)
    return real is not None and real.is_relative_to(root) and real.is_file()


def _listed(folder: Path, entries: "list[dict]") -> "list[Item]":
    """The items of a sources.json. Every problem is told together with the position of its item."""
    items, problems = [], []
    for position, entry in enumerate(entries):
        try:
            items.append(_entry(folder, entry))
            items[-1].place = f"item {position}"
        except RoundError as error:
            problems.append(f"item {position}: {error}")
    ids: "dict[str, int]" = {}
    for position, item in enumerate(items):
        if item.id is not None:
            name = slug(item.id) or item.id  # two ids that end up as the same name are the same id
            if name in ids:
                problems.append(f'item {position}: the id "{item.id}" is already the id of item {ids[name]}, and an id is for one item only')
            ids.setdefault(name, position)
    if problems:
        raise RoundError(f"{folder / 'sources.json'}: " + "; ".join(problems))
    return items


_KNOWN = ("id", "subject", "family", "file", "frames", "sheet", "ms", "type", "large", "parts", "before")

#: What a larger version of a picture may be: a still that pixel art is made from, so not an animation, a drawing or a sound.
LARGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


def _entry(folder: Path, entry: dict) -> Item:
    """One item of a sources.json."""
    for name in ("id", "subject", "family", "title", "scene"):
        if name in entry and (not isinstance(entry[name], str) or not entry[name].strip() or "\0" in entry[name]):
            raise RoundError(f'"{name}" must be a text that is not empty and has no NUL character in it')
    given = [name for name in ("file", "frames", "sheet") if name in entry]
    if len(given) != 1:
        raise RoundError('one of "file", "frames" and "sheet" is needed, and only one')
    extra = {name: value for name, value in entry.items() if name not in _KNOWN}
    item = Item(subject="", family=entry.get("family"), type="animation", id=entry.get("id"), extra=extra)
    if "large" in entry and "file" not in entry:
        raise RoundError('"large" goes with a "file", and not with "frames" or a "sheet"')
    if "file" in entry:
        item.file = _inside(folder, entry["file"])
        item.type = FILES[item.file.suffix.lower()][1]
        first = item.file
        if "large" in entry:
            item.large = _large(folder, entry["large"])
    elif "frames" in entry:
        frames = entry["frames"]
        if not isinstance(frames, list) or not frames or not all(isinstance(frame, dict) for frame in frames):
            raise RoundError('"frames" must be a list of objects, with at least one')
        item.frames = [(_inside(folder, frame.get("file"), image=True), _ms(frame.get("ms", entry.get("ms", DEFAULT_MS)))) for frame in frames]
        first = item.frames[0][0]
    else:
        item.sheet = _sheet(folder, entry["sheet"], entry.get("ms", DEFAULT_MS))
        first = item.sheet["file"]
    item.subject = (entry.get("subject") or _TRY.sub("", first.stem) or first.stem).strip()
    if "provenance" not in entry:
        item = _beside(item, folder)  # a sound of a list may have its provenance in a file next to it
    for name, problems_of in (("sound", formats.sound_problems), ("provenance", formats.provenance_problems)):
        if name in entry and item.type == "audio":  # what a sound says of itself, and where it came from: the rules read the first, so it is looked at here; on a picture it is the project's own field
            found = problems_of(entry[name], f'"{name}"')
            if found:
                raise RoundError("; ".join(found))
    if item.type == "audio" and "provenance" in item.extra:
        item.extra["provenance"] = formats.relabeled(item.extra["provenance"])  # the label says what the layers say, whoever wrote it
    if "parts" in entry:
        if item.file is not None and item.file.suffix.lower() != ".gif":
            raise RoundError('"parts" goes with an animation, and this item is not an animation')
        item.parts, item.parts_name = _parts_file(folder, entry["parts"]), entry["parts"]
    if "before" in entry:
        item.before = _given_before(folder, entry["before"], item.type)
    return item


def _parts_file(folder: Path, name: Any) -> Path:
    """The parts file an item of a list names: a file of the folder of the list, whose name has no "..". Its content is looked at when the round is copied."""
    try:
        if not isinstance(name, str) or not name.strip():
            raise RoundError("it must be the name of a file")
        _relative(name)
        if ".." in name.replace("\\", "/").split("/"):
            raise RoundError(f"{name}: no \"..\" in the name of a file, which must stay inside the folder of the list")
        path = _resolved(folder / name.replace("\\", "/"))
        if path is None or not path.is_relative_to(folder):
            raise RoundError(f"{name}: outside the folder of the list")
        if not path.is_file():
            raise RoundError(f"{name}: there is no such file")
        return path
    except RoundError as error:
        raise RoundError(f'"parts": {error}') from None


def _given_before(folder: Path, given: Any, kind: str) -> dict:
    """What a source says an item was before: {"file", "large"?, "round"?, "entry"?}, the pictures being files of the folder of the list.

    It is for a picture drawn again to be shown next to the one it is drawn again from (rounds.py copies both into the round, where the
    page shows them as the "before" of the item). Only a still can have it: a picture next to a picture.
    """
    if kind != "image":
        raise RoundError('"before" goes with a picture, and not with an animation or a sound')
    if not isinstance(given, dict) or "file" not in given:
        raise RoundError('"before" must be an object with the "file" of what the item was before')
    unknown = sorted(name for name in given if name not in ("file", "large", "round", "entry"))
    if unknown:
        raise RoundError(f'"before" has {", ".join(unknown)}, which it does not take: "file", "large", "round" and "entry"')
    found: dict = {"file": _inside(folder, given["file"], image=True)}
    if "large" in given:
        found["large"] = _large(folder, given["large"])
    for name in ("round", "entry"):
        if name in given:
            if not isinstance(given[name], str) or not given[name].strip() or "\0" in given[name]:
                raise RoundError(f'"before": "{name}" must be a text that is not empty and has no NUL character in it')
            found[name] = given[name]
    return found


def _large(folder: Path, name: Any) -> Path:
    """The larger version of a picture: a picture in the folder of the list, checked as the picture is."""
    try:
        path = _inside(folder, name, image=True)
        if path.suffix.lower() not in LARGE_SUFFIXES:
            raise RoundError(f"{name}: a larger version is a PNG, JPEG or WebP picture")
    except RoundError as error:
        raise RoundError(f'"large": {error}') from None
    return path


def _sheet(folder: Path, sheet: Any, ms: Any) -> dict:
    """A sprite sheet: its file, how it is divided, and how long each piece stays."""
    if not isinstance(sheet, dict):
        raise RoundError('"sheet" must be an object')
    columns, rows = sheet.get("columns"), sheet.get("rows", 1)
    for name, value in (("columns", columns), ("rows", rows)):
        if type(value) is not int or not 1 <= value <= 1024:
            raise RoundError(f'"{name}" of the sheet must be a whole number from 1 up')
    count = sheet.get("frames", columns * rows)
    if type(count) is not int or not 1 <= count <= columns * rows:
        raise RoundError(f'"frames" of the sheet must be a whole number from 1 to {columns * rows}')
    if count > pictures.MAX_PIECES:
        raise RoundError(f"a sheet is cut into {pictures.MAX_PIECES} pieces at most, and this one into {count}")
    if isinstance(ms, list):
        if len(ms) != count:
            raise RoundError(f'"ms" has {len(ms)} values for {count} frames')
        durations = [_ms(value) for value in ms]
    else:
        durations = [_ms(ms)] * count
    path = _inside(folder, sheet.get("file"), image=True)
    if path.suffix.lower() != ".png":
        raise RoundError(f"{path.name}: a sheet can be cut only if it is a PNG")
    return {"file": path, "columns": columns, "rows": rows, "durations": durations}


def _ms(value: Any) -> int:
    if type(value) not in (int, float) or not 1 <= value <= LONGEST_MS:
        raise RoundError(f'"ms" must be a number from 1 to {LONGEST_MS}, found {json.dumps(value, default=str)}')
    return round(value)


def _relative(name: str) -> None:
    """Refuses a name that is not a relative path: a drive letter, a ':' anywhere, a leading slash or backslash, a NUL.

    It looks at the text only, so that nothing is asked of the file system before the name is known to be fit.
    """
    if "\0" in name or ":" in name or name.startswith(("/", "\\")):
        raise RoundError(f"{name!r}: a file is named by a relative path inside the folder of the list: no drive, no ':', no slash or backslash at the start")


def _inside(folder: Path, name: Any, image: bool = False) -> Path:
    """A file named in a list: it must be there, and stay inside the folder of the list."""
    if not isinstance(name, str) or not name.strip():
        raise RoundError('"file" must be the name of a file')
    _relative(name)
    path = _resolved(folder / name.replace("\\", "/"))
    if path is None or not path.is_relative_to(folder):
        raise RoundError(f"{name}: outside the folder of the list")
    if not path.is_file():
        raise RoundError(f"{name}: there is no such file")
    if path.suffix.lower() not in FILES:
        raise RoundError(f"{name}: not a kind of file taken here ({', '.join(sorted(FILES))})")
    if image and FILES[path.suffix.lower()][1] != "image":
        raise RoundError(f"{name}: not a picture")
    return _checked(path)


def _checked(path: Path) -> Path:
    """The same path, if the file inside is what its name says."""
    with open(path, "rb") as opened:
        found = pictures.kind_of(opened.read(_LOOK))
    expected = FILES[path.suffix.lower()][0]
    if found != expected:
        raise RoundError(f"{path.name}: the name says {expected}, the content does not")
    return path


# Programs and commands of the project


def find_program(name: str, where: "str | Path") -> "str | None":
    """The program a command names, as a full path, or None if there is none.

    A name with a separator ("tools/draw") is relative to where, the folder the command runs in, and must
    exist there. A bare name ("python", "git") is looked for only in the absolute folders of the PATH, with
    the extensions of PATHEXT on Windows: never in the current folder, nor in where, which Windows would
    otherwise search first, so that a file dropped into a project cannot take the place of a tool.
    """
    if not isinstance(name, str) or not name or "\0" in name:
        return None
    if Path(name).drive and not Path(name).root:  # "C:tool" on Windows: in whatever folder is the current one on that drive
        return None
    extensions = [extension.lower() for extension in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if extension] if _ON_WINDOWS else []
    if any(separator and separator in name for separator in (os.sep, os.altsep)):
        return _program_at(Path(where) / name, extensions, needs_to_run=False)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if folder and Path(folder).is_absolute():
            found = _program_at(Path(folder) / name, extensions, needs_to_run=True)
            if found:
                return found
    return None


def _program_at(path: Path, extensions: "list[str]", needs_to_run: bool) -> "str | None":
    """path as a program: itself or, on Windows, with an extension of PATHEXT; it must be a file, and on a system with permissions, one that can be run."""
    candidates = [path] if not extensions or path.suffix.lower() in extensions else []
    candidates += [path.with_name(path.name + extension) for extension in extensions]
    for candidate in candidates:
        try:
            if candidate.is_file() and (not needs_to_run or _ON_WINDOWS or os.access(candidate, os.X_OK)):
                return os.path.normpath(os.path.abspath(candidate))
        except (OSError, ValueError):
            continue
    return None


def run_command(command: dict, project: "str | Path", out: Path, allowed: "Callable[[dict], bool]", **more: str) -> None:
    """Runs a command of the project, which writes its files into out. allowed says whether it may run.

    A command is {"run": ["python", "tools/draw.py", "{out}"], "cwd": "tools"}: the program and its
    arguments one by one, with no shell in between, and the folder to run in if it is not the root of
    the project. "{out}" becomes the folder to write into, which is also in KEEPCOOL_OUT; what is given in
    more becomes "{name}" and KEEPCOOL_NAME in the same way. The program is found by find_program(). On Windows a .cmd or .bat file is run by the command shell whatever is
    done, so neither its path nor any argument may have something that the shell would read as its own.

    The command has no input, and it is stopped, with everything it started, if it is still running after
    COMMAND_TIMEOUT_S seconds, or if this program is told to end meanwhile (see _told_to_end()). What it
    leaves running after it has ended is not chased: it is the command's own business.
    """
    _may_run(command, allowed)
    project = Path(project).resolve()
    where = _resolved(project / command.get("cwd", "."))
    if where is None or not where.is_relative_to(project) or not where.is_dir():
        raise RoundError(f'"cwd" must be a folder of the project, found {json.dumps(command.get("cwd"))}')
    given = {"out": str(out), **more}
    arguments = [_PLACEHOLDER.sub(lambda match: given.get(match.group(1), match.group(0)), part) for part in command["run"]]
    program = find_program(arguments[0], where)
    if program is None:
        raise RoundError(f"the command could not start: there is no program {json.dumps(arguments[0])} (a name without a folder is looked for in the PATH only)")
    line: "str | list[str]" = [program, *arguments[1:]]
    if _ON_WINDOWS and program.lower().endswith((".cmd", ".bat")):
        for what, text in (("its path", program), *(("the argument", argument) for argument in arguments[1:])):
            if any(character in text for character in _SHELL_CHARACTERS):
                raise RoundError(
                    f"{Path(program).name} is a script that Windows runs through its command shell, which would read part of {what} {json.dumps(text)} "
                    f"as its own commands (the characters % ^ & | < > ! \" and line breaks are such). Run a program instead, or leave these characters out."
                )
        line = " ".join([f'"{program}"', *([subprocess.list2cmdline(arguments[1:])] if arguments[1:] else [])])  # in quotes whatever it has in it: without them "a,b" is "a" to the shell, which would run another script
    group: "dict[str, Any]" = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | _CREATE_SUSPENDED} if _ON_WINDOWS else {"start_new_session": True}
    with tempfile.TemporaryFile() as said, _told_to_end() as told_to_end:  # a file and not a pipe: a child that outlives the command would hold a pipe open
        try:
            process = subprocess.Popen(
                line,
                cwd=where,
                env={**os.environ, **{f"KEEPCOOL_{name.upper()}": value for name, value in given.items()}},
                stdin=subprocess.DEVNULL,
                stdout=said,
                stderr=subprocess.STDOUT,
                **group,
            )
        except (OSError, ValueError) as error:
            raise RoundError(f"the command could not start: {error}") from None
        job = None
        stopped = False  # _stop() has done all it could: it is not done again
        try:
            job = _Job(process) if _ON_WINDOWS else None
            code = _outcome(process, told_to_end)
            if code is None:
                gone = _stop(process, job)
                stopped = True
                why = "the command was stopped, because this program was asked to end" if told_to_end else f"the command was still running after {COMMAND_TIMEOUT_S} seconds and was stopped"
                raise RoundError(why if gone else f"{why}, but its process ({process.pid}) had not ended {_GONE_S:g} seconds later and may still be running")
        except BaseException:
            if not stopped and process.poll() is None:
                _stop(process, job)
            raise
        finally:
            if job is not None:
                job.close()
        if code:
            said.seek(0, os.SEEK_END)
            said.seek(max(0, said.tell() - 8000))
            told = said.read().decode("utf-8", "replace").strip()[-2000:]
            raise RoundError(f"the command ended with {code}." + (f" It said:\n{told}" if told else " It said nothing."))


def _may_run(command: Any, allowed: "Callable[[dict], bool]") -> None:
    """Refuses a command that is not written as it should be, or that nobody has approved."""
    check_command(command)
    if not allowed(command):
        raise NotAllowed(f"this command has not been approved on this machine: {json.dumps(command['run'])}")


def _outcome(process: "subprocess.Popen[bytes]", told_to_end: "list[int]") -> "int | None":
    """Waits for a command: the code it ended with, or None if it has to be stopped, being late or because this program was told to end."""
    deadline = time.monotonic() + COMMAND_TIMEOUT_S
    while not told_to_end and time.monotonic() < deadline:
        try:
            return process.wait(timeout=_BEAT_S)
        except subprocess.TimeoutExpired:
            continue
    return process.poll()


@contextlib.contextmanager
def _told_to_end() -> "Iterator[list[int]]":
    """While a command runs, a signal that tells this program to end (a termination, a hang-up or, on Windows, a break)
    is put in the list this gives, instead of ending the program on the spot and leaving the command behind.

    Afterwards the handlers are put back as they were, and the signal has its effect: a program that takes it gets it
    again, and another one ends with SystemExit, which lets it clean up, and with the code that a shell shows for that
    signal. One that is ignored stays so. Only the main thread can do this: in another one, signals are left alone.
    """
    told: "list[int]" = []
    previous: dict = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)  # not every system has every one
            if number is not None and signal.getsignal(number) not in (signal.SIG_IGN, None):
                previous[number] = signal.signal(number, lambda number, frame: told.append(number))
    try:
        yield told
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if told and previous[told[0]] is signal.SIG_DFL:
            raise SystemExit(128 + told[0])
        if told:
            signal.raise_signal(told[0])


#: How long to wait, after a command was stopped, for its processes to be gone: milliseconds, unless the machine is very busy.
_GONE_S = 5.0

#: The rights on a process that are enough to wait for its end and to ask which job it is in (SYNCHRONIZE, PROCESS_QUERY_LIMITED_INFORMATION).
_WAIT_RIGHTS = 0x00100000 | 0x1000


class _Job:
    """A Windows job: a process and all that it starts, whoever has ended in between, as a process group is elsewhere.

    The process must have been started suspended. It is put in the job and only then let go, so nothing that it
    starts can be outside. Closing the job ends nothing. If Windows refuses the job, holds is False.
    """

    def __init__(self, process: "subprocess.Popen[bytes]") -> None:
        import ctypes  # only Windows comes here

        self._kernel = ctypes.WinDLL("kernel32")
        self._kernel.CreateJobObjectW.restype = self._kernel.OpenProcess.restype = ctypes.c_void_p  # a handle is as long as a pointer
        handle = ctypes.c_void_p(int(process._handle))  # type: ignore[attr-defined]
        self._job = ctypes.c_void_p(self._kernel.CreateJobObjectW(None, None))
        self.holds = bool(self._job and self._kernel.AssignProcessToJobObject(self._job, handle))
        if ctypes.WinDLL("ntdll").NtResumeProcess(handle) < 0:
            self.close()
            raise RoundError("the command could not start: Windows did not let it go on")

    def stop(self) -> None:
        """Ends everything in the job, and returns once all of it is gone, or after _GONE_S seconds at most.

        Gone means that Windows has signalled the process. A process that is going down closes its handles, among them the
        one of the folder it runs in, at its very end: after the job has stopped counting it as active, and after it has an
        exit code. Neither says that the folder is free, so each process is opened before the job is ended and waited for;
        one that the job starts meanwhile is looked for again until the job counts none.
        """
        import ctypes

        deadline = time.monotonic() + _GONE_S
        handles: "dict[int, Any]" = {}
        try:
            try:
                self._open(handles)
            finally:  # ended even if its processes could not be listed: they are then only not waited for
                self._kernel.TerminateJobObject(self._job, 1)
            accounting = ctypes.create_string_buffer(48)  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: four 8-byte times, then four 4-byte counts, the third of which is ActiveProcesses
            while time.monotonic() < deadline and self._kernel.QueryInformationJobObject(self._job, 1, accounting, len(accounting), None) and int.from_bytes(accounting.raw[40:44], "little"):
                self._open(handles)
                time.sleep(0.01)
            for handle in handles.values():
                self._kernel.WaitForSingleObject(handle, max(0, int((deadline - time.monotonic()) * 1000)))
        finally:  # also when the wait is interrupted (a Ctrl+C): a handle left open would keep its process until this program ends
            for handle in handles.values():
                self._kernel.CloseHandle(handle)

    def _open(self, handles: "dict[int, Any]") -> None:
        """Opens each process that is in the job now and not yet in handles, which maps a process id to a handle to wait on."""
        import ctypes

        room = 64
        while True:

            class Listed(ctypes.Structure):  # JOBOBJECT_BASIC_PROCESS_ID_LIST with room for this many ids
                _fields_ = [("assigned", ctypes.c_uint32), ("listed", ctypes.c_uint32), ("ids", ctypes.c_size_t * room)]

            found = Listed()
            if self._kernel.QueryInformationJobObject(self._job, 3, ctypes.byref(found), ctypes.sizeof(found), None) or found.assigned <= room or room > 4096:
                break
            room = found.assigned * 2  # the job grew while it was read
        for identifier in found.ids[: min(found.listed, room)]:
            if identifier in handles:
                continue
            handle = ctypes.c_void_p(self._kernel.OpenProcess(_WAIT_RIGHTS, False, identifier))
            if not handle.value:
                continue
            handles[identifier] = handle  # at once: stop() closes what is in there, whatever happens next
            inside = ctypes.c_int(0)
            if not (self._kernel.IsProcessInJob(handle, self._job, ctypes.byref(inside)) and inside.value):  # the id was given meanwhile to another process
                self._kernel.CloseHandle(handles.pop(identifier))

    def close(self) -> None:
        if self._job:
            self._kernel.CloseHandle(self._job)
            self._job.value = None


def _stop(process: "subprocess.Popen[bytes]", job: "_Job | None") -> bool:
    """Stops a command and everything it started: the whole job on Windows, the whole process group elsewhere. Says whether the command's own process is gone.

    Returns once the folder the command ran in can be removed, or after a few seconds at most. On Windows a process holds
    that folder until it is quite gone, which the job waits for (see _Job.stop); the command's own process is waited for
    before kill(), since Popen.kill() takes the exit code of a process that is still going down for its end, and then
    Popen.wait() does not wait. Elsewhere a folder can be removed while a process still runs in it. A process that cannot
    be ended (one stuck in the system, which Windows says is still active and refuses to end) is not waited for longer:
    then the answer is False.
    """
    ended = True  # what was done ends the command's own process, which is then waited for before kill()
    if job is not None and job.holds:
        job.stop()
    elif _ON_WINDOWS:  # the next best: what has lost the one that started it is not found
        taskkill = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "taskkill.exe"
        try:
            ended = subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ended = False
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)  # it leads a session of its own (see run_command)
        except OSError:
            pass
    if _ON_WINDOWS and ended:
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_GONE_S)
    try:
        process.kill()
    except OSError:  # on Windows also the refusal to end a process that is stuck: it is waited for a limited time below
        pass
    try:
        process.wait(timeout=_GONE_S)
    except subprocess.TimeoutExpired:
        return False
    return True


def check_command(command: Any) -> None:
    """Refuses a command that is not written as run_command() wants it."""
    if not isinstance(command, dict) or set(command) - {"run", "cwd"}:
        raise RoundError('a command is an object with "run" and, if needed, "cwd"')
    run = command.get("run")
    if not isinstance(run, list) or not run or not all(_is_text(part) for part in run) or not run[0].strip():
        raise RoundError('"run" must be a list of texts: the program, then its arguments one by one (no NUL and no half of a surrogate pair)')
    cwd = command.get("cwd", "")
    if not _is_text(cwd) or ":" in cwd or cwd.startswith(("/", "\\")):
        raise RoundError('"cwd" must be a folder of the project, written as a relative path')


def _is_text(value: Any) -> bool:
    """Whether a value is a text that a file can hold and a program can be given: no NUL, and no half of a surrogate pair, which JSON can spell."""
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


# Making a round


def create(
    project: "str | Path",
    *,
    kind: str,
    source: dict,
    family: "str | None" = None,
    label: "str | None" = None,
    corrects: "str | None" = None,
    only: "list[str] | None" = None,
    allowed: "Callable[[dict], bool]" = lambda command: False,
    replaces: "str | None" = None,
    redone: "dict | None" = None,
    home: "str | Path | None" = None,
) -> Path:
    """Makes a round and returns its folder.

    source is {"folder": path, "family": ...} or {"command": {...}, "name": ..., "family": ...}. If
    the items are of several families, family says which one the round is about.

    corrects is the name of a voted round: the new one has only the items that were almost right there,
    found by their id, each with what it was before and what was asked. All of them must be there, and be
    what they were: a missing one, or another thing that has taken its id, is refused by name. only, with corrects, limits that to
    the ids it lists (a correction of one item of a round that has several almost right ones); an id that is not almost right there is refused.

    replaces is the name of a round that nobody has seen, that this one takes the place of. redone says,
    for the ids of some of its items, {"why": what was wrong, "how": what was done about it (optional)}:
    each of those is kept as it was in redone/ of the new round, which must have the same ids again. A
    subject is redone twice at most, over all the rounds that replaced one another. home is the .keepcool
    folder of the user, where the pages that were opened are found; the usual one if not given.
    """
    if kind not in formats.ROUND_KINDS:
        raise RoundError(f'"{kind}" is not a kind of round. The kinds are: {", ".join(formats.ROUND_KINDS)}.')
    if not isinstance(source, dict) or not (isinstance(source.get("folder"), str) or isinstance(source.get("command"), dict)):
        raise RoundError('a source is an object with a "folder" or a "command", written as text and as an object')
    for name, value in (("family", family), ("label", label), ("corrected round", corrects), ("replaced round", replaces), ("family of the source", source.get("family"))):
        if value is not None and not isinstance(value, str):
            raise RoundError(f"the {name} must be a text")
    wanted = _wanted(redone)
    if wanted and replaces is None:
        raise RoundError('what was redone is told for the round it replaces: say which with "replaces"')
    project = _project(project)
    earlier = _replaceable(project, replaces, home) if replaces is not None else None
    passes = _passes(earlier, wanted) if earlier else {}
    asked = _almost_right(project, corrects) if corrects else None
    if asked is not None and only is not None:
        lacking = sorted(name for name in only if name not in asked)
        if lacking:
            raise RoundError(f'the round "{corrects}" has no item that was almost right with the id: {", ".join(lacking)}')
        asked = {name: value for name, value in asked.items() if name in only}
    rounds = inside.place(project, project / "keepcool" / "rounds")
    rounds.mkdir(parents=True, exist_ok=True)
    _clear_old(rounds)
    work = _make_work(rounds)
    try:
        by_command = "command" in source
        if by_command:
            _may_run(source["command"], allowed)  # before anything is run, git too
        commit, changed, unknown = _git(project, by_command)  # before the command: what it ran against, not what it made
        if by_command:
            made = work / "made"
            made.mkdir()
            run_command(source["command"], project, made, allowed)
            items, root = read_folder(made, source.get("family"), skip=project / "keepcool"), made
            told: dict = {"from": "command", "run": source["command"]["run"]}
            if source.get("name"):
                told["name"] = source["name"]
        else:
            if "\0" in source["folder"]:
                raise RoundError("the folder of the source has a NUL character in it")
            root = _resolved(project / source["folder"]) or project
            items = read_folder(root, source.get("family"), skip=project / "keepcool")
            told = {"from": "folder", "path": _shown(root, project)}
        items, family = _of_one_family(items, family)
        if commit:
            told["commit"] = commit
        ready = work / "ready"
        ready.mkdir()
        document: dict = {"kind": kind, "family": family, "created": formats.timestamp()}
        if label:
            document["label"] = label
        document["source"] = told
        origin = dict(told)
        if by_command:
            document["uncommitted"] = changed
            if unknown:
                document["uncommitted_unknown"] = True
                origin["uncommitted_unknown"] = True
            if changed:
                origin["uncommitted"] = True
        document["items"] = _copy(items, root, ready, origin, asked)
        sequences = _sequences(root, {entry["id"] for entry in document["items"]})
        if sequences:
            document["sequences"] = sequences
        if corrects:
            document["corrects"] = corrects
        if earlier:
            document["replaces"] = replaces
            kept = _keep(earlier, wanted, passes, ready, {item["id"] for item in document["items"]})
            if kept:
                document["redone"] = kept
        return _place(project, ready, document)
    finally:
        _remove_tree(work)


def _project(project: "str | Path") -> Path:
    """The folder of the project, which must be there: a name mistyped would otherwise become a folder."""
    try:
        path = Path(project).resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise RoundError(f"{project}: there is no such folder.")


def _wanted(redone: Any) -> "dict[str, dict]":
    """What was said about each redone item, as {"why": ..., "how": ...} with "how" only if there is some."""
    if redone is None:
        return {}
    if not isinstance(redone, dict):
        raise RoundError('redone must say, for the id of each item, {"why": what was wrong} and, if wanted, "how": what was done')
    wanted = {}
    for identifier, said in redone.items():
        if not isinstance(identifier, str) or not identifier.strip():
            raise RoundError("redone names an item by its id, which is a text")
        if not isinstance(said, dict) or set(said) - {"why", "how"}:
            raise RoundError(f'redone: what is said about "{identifier}" must be {{"why": ..., "how": ...}}, and nothing else')
        for name in ("why", "how"):
            if name in said and not isinstance(said[name], str):
                raise RoundError(f'redone: the "{name}" of "{identifier}" must be a text')
        if not said.get("why", "").strip():
            raise RoundError(f'redone: "{identifier}" needs a "why", the words that say what was wrong with it')
        wanted[identifier] = {"why": said["why"].strip()}
        if said.get("how", "").strip():
            wanted[identifier]["how"] = said["how"].strip()
    return wanted


def _replaceable(project: Path, name: str, home: "str | Path | None") -> dict:
    """The round that a new one may replace, as {"folder", "name", "document"}: one that nobody has seen.

    A round is seen when it has a page in the pages folder of home, answers, or votes.
    """
    folder = project / "keepcool" / "rounds" / name
    if not name or slug(name) != name or not (folder / "round.json").is_file():
        raise RoundError(f'there is no round "{name}" in this project to replace')
    if (project / "keepcool" / "votes" / f"{name}.json").exists():
        raise RoundError(f'the round "{name}" has been voted already: only a round that nobody has seen is replaced')
    if (folder / "answers.json").exists():
        raise RoundError(f'the round "{name}" has been answered already: only a round that nobody has seen is replaced')
    from . import trust  # here, because trust needs this module to be whole

    pages = (Path(home) if home is not None else trust.default_home()) / "pages"
    here = os.path.normcase(os.path.realpath(folder))
    for path in sorted(pages.glob("*.json")):
        try:
            answers = formats.read(path, "page")["answers"]
        except (OSError, formats.FormatError):
            if path.is_file():  # not a folder, and not gone meanwhile
                raise RoundError(f'{path.name} in the folder of the pages cannot be read, so it may be a page of the round "{name}", and only a round that nobody has seen is replaced: move it away if it is not a page') from None
            continue
        if os.path.normcase(os.path.realpath(Path(answers).parent)) == here:
            raise RoundError(f'the round "{name}" has been shown already (it has a page): only a round that nobody has seen is replaced')
    return {"folder": folder, "name": name, "document": read(folder)}


def _passes(earlier: dict, wanted: "dict[str, dict]") -> "dict[str, int]":
    """The pass of each redone item: one more than the highest pass its subject had, and never more than two."""
    items = {item.get("id"): item for item in earlier["document"]["items"]}
    done: "dict[str, int]" = {}
    for entry in earlier["document"].get("redone", []):
        done[entry["subject"]] = max(done.get(entry["subject"], 0), entry["pass"])
    passes = {}
    for identifier in wanted:
        if identifier not in items:
            raise RoundError(f'the round "{earlier["name"]}" has no item "{identifier}" to redo. Its items are: {", ".join(sorted(str(name) for name in items)) or "none"}')
        subject = items[identifier]["subject"]
        passes[identifier] = done.get(subject, 0) + 1
        if passes[identifier] > MOST_PASSES:
            raise RoundError(f'"{subject}" was redone {MOST_PASSES} times already: show it as it is, with its marks')
    return passes


def _keep(earlier: dict, wanted: "dict[str, dict]", passes: "dict[str, int]", ready: Path, ids: "set[str]") -> "list[dict]":
    """Copies into redone/ the files of what was redone before and of what is redone now, and lists them all.

    The earlier ones come first, in their places. Every item that is redone now must be in the new round too.
    """
    missing = [identifier for identifier in wanted if identifier not in ids]
    if missing:
        raise RoundError(f'the new round does not have "{missing[0]}" again, so there is nothing to show instead of the redone one')
    folder = earlier["folder"].resolve()

    def copied(name: Any, to: str, who: str) -> str:
        path = _resolved(folder / name) if isinstance(name, str) and "\0" not in name else None
        if path is None or not path.is_relative_to(folder) or not path.is_file():
            raise RoundError(f'{who}: its file in the round "{earlier["name"]}" is not there any more')
        _put(ready / to, path)
        return to

    kept, used = [], 0
    for entry in earlier["document"].get("redone", []):
        one = dict(entry)
        if "file" in one:
            one["file"] = copied(one["file"], one["file"], entry["id"])
        else:
            one["frames"] = [{**frame, "file": copied(frame["file"], frame["file"], entry["id"])} for frame in one["frames"]]
        for name in [one["file"]] if "file" in one else [frame["file"] for frame in one["frames"]]:
            found = re.match(r"redone/(\d+)/", name)
            used = max(used, int(found.group(1)) if found else 0)
        kept.append(one)
    items = {item["id"]: item for item in earlier["document"]["items"]}
    for identifier, said in wanted.items():
        used += 1
        item = items[identifier]
        one: dict = {"id": identifier, "subject": item["subject"]}
        if isinstance(item.get("title"), str):
            one["title"] = item["title"]
        one["type"] = item["type"]
        if item.get("frames"):
            one["frames"] = [
                {"file": copied(frame["file"], f"redone/{used}/{position:03d}{Path(frame['file']).suffix}", identifier), "ms": frame["ms"]} for position, frame in enumerate(item["frames"])
            ]
        else:
            one["file"] = copied(item.get("file"), f"redone/{used}/{Path(str(item.get('file'))).name}", identifier)
        one.update(said)
        one["pass"] = passes[identifier]
        kept.append(one)
    return kept


def _almost_right(project: Path, name: str) -> "dict[str, dict]":
    """The items that were almost right in a voted round, by id: each with its folder, its item and its vote."""
    if slug(name) != name:
        raise RoundError(f"{name!r} is not the name of a round")
    folder = project / "keepcool" / "rounds" / name
    votes = project / "keepcool" / "votes" / f"{name}.json"
    if not votes.is_file() or not (folder / "round.json").is_file():
        raise RoundError(f'the round "{name}" cannot be corrected: it has not been voted, or it has been cleaned away')
    items = {item["id"]: item for item in read(folder)["items"] if isinstance(item.get("id"), str)}
    found = {}
    try:
        voted = formats.read(votes, "votes")["items"]
    except formats.FormatError as error:
        raise RoundError(f'the round "{name}" cannot be corrected: {error}') from None
    for vote in voted:
        if vote.get("choice") != "almost":
            continue
        identifier, almost = vote.get("id"), vote.get("almost") or {}
        if not isinstance(identifier, str) or identifier not in items:
            raise RoundError(f'the round "{name}" cannot be corrected: its votes say that {json.dumps(identifier)} was almost right, and it has no such item')
        if not isinstance(almost, dict):
            raise RoundError(f'the round "{name}" cannot be corrected: in its votes, "almost" of {json.dumps(identifier)} must be an object')
        others = {_came_from(item) for other, item in items.items() if other != identifier}
        found[identifier] = {"folder": folder, "round": name, "item": items[identifier], "almost": almost, "others": others}
    if not found:
        raise RoundError(f'in the round "{name}" nothing was almost right')
    return found


def _came_from(item: dict) -> "str | None":
    """The file of the source that an item of a round came from, if the item says it."""
    origin = item.get("origin")
    name = origin.get("file") if isinstance(origin, dict) else None
    return name if isinstance(name, str) else None


def _same_thing(asked: dict, entry: dict, by_name: bool) -> None:
    """Refuses, as the correction of an item, something that only has its id: of another type or subject, or the file of another item of that round.

    by_name says that the id was made from a name, and so can pass from a file that is gone to another one. An id that
    the list of the source declares goes where the list says.
    """
    old, round_name = asked["item"], asked["round"]
    for name in ("type", "subject"):
        if name in old and old[name] != entry[name]:
            raise RoundError(f'{entry["id"]}: what has this id now is not what was almost right in the round "{round_name}": its {name} was {json.dumps(old[name])} and is {json.dumps(entry[name])}')
    came_from = entry["origin"]["file"]
    if by_name and came_from != _came_from(old) and came_from in asked["others"]:
        raise RoundError(f'{entry["id"]}: what was almost right in the round "{round_name}" is not here, and {came_from}, which was another item there, has taken its id')


def _before(asked: dict, ready: Path, identifier: str) -> dict:
    """What a corrected item was, copied next to it, with the marks and the words of who asked for the correction."""
    old, folder = asked["item"], asked["folder"]
    before: dict = {"round": asked["round"], "almost": asked["almost"]}

    def copied(name: Any, to: str) -> str:
        path = _resolved(folder / name) if _is_text(name) else None
        if path is None or not path.is_relative_to(folder.resolve()) or not os.path.isfile(path) or path.suffix.lower() not in FILES:
            raise RoundError(f'{identifier}: its file in the round "{asked["round"]}" is not there any more')
        _put(ready / (to + path.suffix), path)
        return to + path.suffix

    frames = old.get("frames") or []
    if not isinstance(frames, list) or not all(isinstance(frame, dict) for frame in frames):
        raise RoundError(f'{identifier}: its "frames" in the round "{asked["round"]}" must be a list of objects')
    if frames:
        before["frames"] = [{"file": copied(frame.get("file"), f"before/{identifier}/{position:03d}"), "ms": _ms(frame.get("ms"))} for position, frame in enumerate(frames)]
    else:
        before["file"] = copied(old.get("file"), f"before/{identifier}")
    return before


def _before_of(given: dict, ready: Path, identifier: str) -> dict:
    """What a source said an item was before, copied next to it as what a corrected item was: before/<id>.<ext>, and before/<id>-large.<ext>."""
    before: dict = {name: given[name] for name in ("round", "entry") if name in given}
    for name, to in (("file", f"before/{identifier}"), ("large", f"before/{identifier}-large")):
        if name in given:
            _put(ready / (to + given[name].suffix.lower()), given[name])
            before[name] = to + given[name].suffix.lower()
    return before


def _make_work(rounds: Path) -> Path:
    """A new folder with a random name for the round while it is made: a plain mkdir, so that it has the permissions any folder of the project has."""
    for _ in range(10):
        work = rounds / f".making-{secrets.token_hex(8)}"
        try:
            work.mkdir()
        except FileExistsError:
            continue
        return work.resolve()
    raise RoundError(f"{rounds}: no name was free for a work folder")


def _clear_old(rounds: Path) -> None:
    """Removes the work folders that an attempt that was stopped left behind more than a day ago."""
    limit = time.time() - OLD_WORK_S
    for old in rounds.glob(".making-*"):
        try:
            if old.is_dir() and not inside.is_link(old) and old.stat().st_mtime < limit:
                _remove_tree(old)
        except OSError:
            pass


def _remove_tree(folder: Path) -> None:
    """Removes a folder and what is in it, also what has been made read-only. What cannot be removed stays."""

    def unlock(function: Callable[[str], Any], location: str, *_: Any) -> None:
        for target in (location, os.path.dirname(location)):
            if Path(target).is_relative_to(folder) and not inside.is_link(target):  # through a link, what it leads to would be changed
                try:
                    os.chmod(target, stat.S_IRWXU)
                except OSError:
                    pass
        try:
            function(location)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=unlock)
    else:
        shutil.rmtree(folder, onerror=unlock)


def _of_one_family(items: "list[Item]", family: "str | None") -> "tuple[list[Item], str]":
    """The items of the family asked for, or of the only one there is."""
    found = sorted({item.family for item in items if item.family})
    if family is None:
        if len(found) != 1:
            raise RoundError("say which family the round is about" + (f": there are {', '.join(found)}." if found else "."))
        family = found[0]
    chosen = [item for item in items if item.family in (None, family)]
    if not chosen:
        raise RoundError(f'nothing of the family "{family}". There are: {", ".join(found)}.')
    return chosen, family


def _copy(items: "list[Item]", root: Path, ready: Path, origin: dict, asked: "dict[str, dict] | None" = None) -> "list[dict]":
    """Copies the files of the items into the round and returns the items as round.json has them.

    asked, if given, says which items were to be corrected: only those go in, with what they were before.
    """
    taken: "set[str]" = set()
    found: "set[str]" = set()
    written = []
    held: "list[tuple[Path, bytes]]" = []  # the parts files, as they were read and checked, to be written when nothing is wrong
    trouble: "list[str]" = []  # what is wrong with the parts of each item, told together
    for item in items:
        first = item.file or (item.frames[0][0] if item.frames else item.sheet["file"])  # type: ignore[index]
        own = first.relative_to(root)
        name = item.id or (item.subject if item.type == "animation" else str(own.with_suffix("")))
        identifier = _free(slug(name) or "item", taken)
        key = identifier
        if asked is not None:
            tried = item.extra.get("candidate_of")  # one of several new tries at an item that was almost right: it says whose, and that wins over the id
            if isinstance(tried, str) and tried in asked:
                key = tried
            elif identifier not in asked:
                continue
            found.add(key)
        entry: dict = {"id": identifier, "type": item.type, "subject": item.subject, **item.extra}
        if asked is not None:
            entry["before"] = _before(asked[key], ready, identifier)
        elif item.before is not None:
            entry["before"] = _before_of(item.before, ready, identifier)
        try:
            frames = _frames(item)
        except pictures.PictureError as error:
            raise RoundError(f"{own.as_posix()}: {error}") from None
        fields = formats.animation_fields_problems(item.extra, len(frames) if frames else None)  # "loop" and "signals", which the export reads
        if fields:
            trouble.append(f'{own.as_posix()}: ' + "; ".join(fields))
        if item.file is not None:
            entry["file"] = f"images/{identifier}{item.file.suffix.lower()}"
            _put(ready / entry["file"], item.file)
        if item.large is not None:
            entry["large"] = f"large/{identifier}{item.large.suffix.lower()}"
            _put(ready / entry["large"], item.large)
        if frames:
            entry["type"] = "animation"
            entry["frames"] = []
            for position, (content, suffix, ms) in enumerate(frames):
                path = f"images/{identifier}/{position:03d}{suffix}"
                _put(ready / path, content)
                entry["frames"].append({"file": path, "ms": ms})
        if item.parts is not None:
            try:
                held.append((ready / "images" / identifier / "parts.json", _check_parts(item, frames)))
            except RoundError as error:
                trouble.append(str(error))
            entry["parts"] = f"images/{identifier}/parts.json"
        given = item.extra.get("origin")
        entry["origin"] = {**(given if isinstance(given, dict) else {}), **origin, "file": own.as_posix()}
        if asked is not None:
            _same_thing(asked[key], entry, by_name=item.id is None)
        written.append(entry)
    missing = sorted(set(asked or ()) - found)
    if missing:
        raise RoundError(("some of the items to correct are not here: " if written else "none of the items to correct is here: ") + ", ".join(missing))
    if trouble:
        listed = root / "sources.json"
        raise RoundError((f"{listed}: " if listed.is_file() else "") + "; ".join(trouble))
    for target, content in held:
        _put(target, content)
    return written


def _check_parts(item: Item, frames: "list[tuple[Path | bytes, str, int]]") -> bytes:
    """The bytes of the parts file of an animation, read once and checked against the frames: the same number of entries, and each size the real size of its frame.

    The checks that will use the parts compare them pixel by pixel with the frames. Any problem is a RoundError that names the
    item, as a list tells its items ("item 3"), and the file as it was written there.
    """
    who = f'{item.place + " " if item.place else ""}"{item.subject}"'
    if not frames:
        raise RoundError(f'{who}: "parts" goes with an animation, and this item is not an animation (a GIF of one frame is a picture)')
    sizes = []
    for position, (content, _, _) in enumerate(frames):
        try:
            seen = pictures.read(content if isinstance(content, bytes) else content.read_bytes())
        except (OSError, pictures.PictureError) as error:
            raise RoundError(f"{who}: frame {position}: its size cannot be told ({error}), so the parts cannot be matched to it") from None
        sizes.append((seen.width, seen.height))
    try:
        data = parts.read_bytes(item.parts, item.parts_name)  # type: ignore[arg-type]
        problem = parts.mismatch(parts.parse(data, item.parts_name), sizes)
    except parts.PartsError as error:
        raise RoundError(f"{who}: {error}") from None
    if problem:
        raise RoundError(f"{who}: parts {json.dumps(item.parts_name)}: {problem}")
    return data


def _sequences(root: Path, here: "set[str]") -> "list[dict]":
    """The sequences the list of the source declares, with only the items that are in the round, named as the round names them.

    What is left of a sequence is kept if at least two of its items are here: a round may be about one
    family, or only about what has to be corrected. A name that is of no item of the list is refused.
    """
    listed = root / "sources.json"
    if not listed.is_file():
        return []
    source = formats.read(listed, "sources")
    declared = source.get("sequences", [])
    if not isinstance(declared, list):
        raise RoundError(f'{listed}: "sequences" must be a list.')
    named = {slug(entry["id"]) for entry in source["items"] if isinstance(entry.get("id"), str)}
    found = []
    for position, sequence in enumerate(declared):
        where = f"{listed}: sequence {position}"
        names = sequence.get("items") if isinstance(sequence, dict) else None
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise RoundError(f'{where}: "items" must be a list of ids.')
        title = sequence.get("title")
        if title is not None and (not isinstance(title, str) or not title.strip()):
            raise RoundError(f'{where}: "title" must be a text that is not empty.')
        unknown = [name for name in names if slug(name) not in named]
        if unknown:
            raise RoundError(f"{where}: no item of the list has the id {', '.join(unknown)}.")
        kept = [slug(name) for name in names if slug(name) in here]
        if len(kept) > 1:
            found.append({**({"title": title} if title else {}), "items": kept})
    return found


def _frames(item: Item) -> "list[tuple[Path | bytes, str, int]]":
    """The frames of an animation, each with its extension and its milliseconds. Empty for what does not move."""
    if item.frames:
        return [(path, path.suffix.lower(), ms) for path, ms in item.frames]
    if item.sheet:
        sheet = pictures.read_png(item.sheet["file"].read_bytes())
        columns, rows = item.sheet["columns"], item.sheet["rows"]
        if sheet.width % columns or sheet.height % rows:
            raise pictures.PictureError(f"{sheet.width} by {sheet.height} pixels cannot be divided into {columns} columns and {rows} rows")
        width, height = sheet.width // columns, sheet.height // rows
        pieces = []
        for position, ms in enumerate(item.sheet["durations"]):
            piece = pictures.crop(sheet, position % columns * width, position // columns * height, width, height)
            pieces.append((pictures.write_png(piece), ".png", ms))
        return pieces
    if item.file is not None and item.file.suffix.lower() == ".gif":
        frames = pictures.read_gif(item.file.read_bytes())
        if len(frames) > 1:
            return [(pictures.write_png(picture), ".png", min(ms, LONGEST_MS)) for picture, ms in frames]  # a GIF may say more than a round allows
    return []


def _put(path: Path, content: "Path | bytes") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        shutil.copyfile(content, path)


def _place(project: Path, ready: Path, document: dict) -> Path:
    """Gives the round its number and moves it to its place. Two rounds made at once get two numbers."""
    stem = slug(document["family"]) or "round"
    rounds = project / "keepcool" / "rounds"
    number = _last_number(project, stem) + 1
    while True:
        name = f"{stem}-{number:02d}"
        target = rounds / name
        if not target.exists():
            formats.write(ready / "round.json", "round", {"round": name, "number": number, **document})
            try:
                formats._patiently(partial(os.rename, ready, target))  # another program (a virus scanner, an indexer) may hold the folder for a moment
                return target
            except OSError:
                if not target.exists():
                    raise
        number += 1


def _last_number(project: Path, stem: str) -> int:
    """The highest number a family has got to, in the rounds and in the votes, which stay when a round is cleaned away.

    A round that a clean() that stopped left in a hidden ".aside-" folder counts too: it goes back to its place by the next clean(), and a new round must not have taken its name.
    """
    numbers = [0]
    for pattern in ("rounds/" + f"{stem}-*", "votes/" + f"{stem}-*", "rounds/.aside-*/" + f"{stem}-*"):
        for path in (project / "keepcool").glob(pattern):
            match = re.fullmatch(re.escape(stem) + r"-(\d+)(?:\.json)?", path.name)
            if match:
                numbers.append(int(match.group(1)))
    return max(numbers)


def slug(text: str) -> str:
    """A name fit for a file, an address and any system: lowercase letters and digits with dashes, 60 at most."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    name = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:60].strip("-")
    return f"{name}-" if _RESERVED.fullmatch(name) else name


def _free(name: str, taken: "set[str]") -> str:
    candidate, number = name, 2
    while candidate in taken:
        candidate, number = f"{name}-{number}", number + 1
    taken.add(candidate)
    return candidate


def _natural(name: str) -> "list[Any]":
    """Sorts "try-10" after "try-2"."""
    return [(1, int(part), "") if part.isdecimal() else (0, 0, part.lower()) for part in re.split(r"(\d+)", name) if part]


def _shown(path: Path, project: Path) -> str:
    """A folder as a file of the project may name it: relative if it is in the project, its bare name if it is not."""
    return path.relative_to(project).as_posix() if path.is_relative_to(project) else path.name


def _git(project: Path, with_changes: bool) -> "tuple[str | None, list[str], bool]":
    """The commit of the project and, if asked, what is not committed outside its keepcool folder, and whether that is not known.

    The changes are told as paths from the project, also when the project is a folder of a bigger
    repository. They are not known when git cannot say, or when there is a repository with no commit yet:
    then the list is empty and the third value is True. Without git, or outside a repository, there is
    nothing to tell: (None, [], False).

    A repository can name programs for git to run, and it came with the project: none of them is run. This
    costs some precision. A file that goes through a filter (as with Git LFS) is compared without it, so one
    that git has to read again may be told as changed when it is not. Submodules are not looked into, so
    nothing is told of them. What is missing from a partial clone is not fetched, so there the changes may
    not be known. If a filter cannot be turned off, the changes are not asked for, and are not known.
    """
    program = find_program("git", project)
    if program is None or program.lower().endswith((".cmd", ".bat")):
        return None, [], False
    environment = {name: value for name, value in os.environ.items() if name not in _GIT_REPOSITORY_VARIABLES}
    environment["GIT_OPTIONAL_LOCKS"] = "0"  # asking must not touch the index, nor run the hook that comes after touching it
    environment["GIT_NO_LAZY_FETCH"] = "1"
    environment["GIT_ALLOW_PROTOCOL"] = "none"  # no protocol has this name: for a git that does not know the line above

    def ask(*arguments: str, fine: "tuple[int, ...]" = (0,)) -> "str | None":
        try:
            done = subprocess.run(
                [program, "-C", str(project), "-c", "core.quotepath=off", "-c", "core.fsmonitor=false", *arguments],
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        return done.stdout.decode("utf-8", "replace") if done.returncode in fine else None

    def filters() -> "dict[str, str] | None":
        """The settings of the filters, as they count: the last value of each. None if git cannot say."""
        listed = ask("config", "-z", "--get-regexp", r"^filter\.", fine=(0, 1))  # 1: there is none
        return None if listed is None else {name: value for name, _, value in (entry.partition("\n") for entry in listed.split("\0") if entry)}

    def without_filters() -> bool:
        """Turns every filter off for what is asked from here on, and says whether they are off.

        They go through the environment and not through -c, which ends a name at its first "=". A git too old to
        read them there, or a name that does not come through, is found out by asking again.
        """
        found = filters()
        count = int(environment.get("GIT_CONFIG_COUNT") or 0)
        for name in sorted({key.rpartition(".")[0] for key in found or ()}):
            for setting, value in (("clean", ""), ("process", ""), ("required", "false")):
                environment[f"GIT_CONFIG_KEY_{count}"], environment[f"GIT_CONFIG_VALUE_{count}"] = f"{name}.{setting}", value
                count += 1
        environment["GIT_CONFIG_COUNT"] = str(count)
        left = filters() if found else found
        return left is not None and not any(value and key.endswith((".clean", ".process")) for key, value in left.items())

    commit = ask("rev-parse", "HEAD")
    if not commit:
        inside = ask("rev-parse", "--is-inside-work-tree")
        return None, [], bool(with_changes and inside and inside.strip() == "true")
    if not with_changes:
        return commit.strip(), [], False
    prefix = ask("rev-parse", "--show-prefix")
    status = ask("status", "--porcelain", "-z", "--no-renames", "--untracked-files=normal", "--ignore-submodules=all", "--", ".", ":(exclude)keepcool") if without_filters() else None
    if prefix is None or status is None:
        return commit.strip(), [], True
    prefix = prefix.rstrip("\r\n")
    return commit.strip(), sorted(line[3:].removeprefix(prefix) for line in status.split("\0") if len(line) > 3), False


# Afterwards


def read(folder: "str | Path") -> dict:
    """The document of a round."""
    return formats.read(Path(folder) / "round.json", "round")


def thumbnail(folder: "str | Path", item: dict, frame: int = 0) -> "bytes | None":
    """A small PNG of an item, for the votes: of one frame, if it moves. None for what cannot be drawn here.

    The picture is always written again, also when it is small already, so that nothing else the file
    carried (a note, a thumbnail of its own) goes into the votes. Anything not written as a round writes
    its items gives None.
    """
    if not isinstance(item, dict) or type(frame) is not int:
        return None
    frames = item.get("frames")
    if isinstance(frames, list) and frames:
        names = [entry.get("file") if isinstance(entry, dict) else None for entry in frames]
    else:
        names = [item.get("file")]
    name = names[frame if 0 <= frame < len(names) else 0]
    if not isinstance(name, str) or not name or "\0" in name:
        return None
    try:
        root = Path(folder).resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            return None
        picture = pictures.read(path.read_bytes())
    except (OSError, RuntimeError, ValueError, pictures.PictureError):
        return None
    return pictures.write_png(pictures.shrink(picture, THUMBNAIL_SIDE))


def source_of(project: "str | Path", name: str) -> dict:
    """A source declared in keepcool.json, ready for create()."""
    project = Path(project)
    config = formats.read(project / "keepcool" / "keepcool.json", "config")
    sources = config.get("sources", {})
    declared = sources.get(name)
    if not isinstance(declared, dict):
        raise RoundError(f'no source named "{name}" in keepcool.json. There are: {", ".join(sorted(sources)) or "none"}.')
    if ("folder" in declared) == ("command" in declared):
        raise RoundError(f'the source "{name}" needs a "folder" or a "command", and only one.')
    if declared.get("family") is not None and not isinstance(declared["family"], str):
        raise RoundError(f'the "family" of the source "{name}" must be a text.')
    if "folder" in declared:
        folder = declared["folder"]
        if not isinstance(folder, str) or not _stays_in(project, folder):
            raise RoundError(f'the "folder" of the source "{name}" must be a relative path to a folder inside the project, found {json.dumps(folder)}.')
        return dict(declared)
    commands = config.get("commands", {})
    called = declared["command"]
    if not isinstance(called, str):
        raise RoundError(f'the source "{name}" must name its command as a text.')
    command = commands.get(called)
    if command is None:
        raise RoundError(f'the source "{name}" uses the command "{called}", which keepcool.json does not declare.')
    check_command(command)
    return {**declared, "command": command, "name": called}


def _stays_in(project: Path, folder: str) -> bool:
    """Whether a folder written in keepcool.json is a relative path that, links followed, stays in the project."""
    if "\0" in folder or ":" in folder or folder.startswith(("/", "\\")):
        return False
    real, base = _resolved(project / folder.replace("\\", "/")), _resolved(project)
    return real is not None and base is not None and real.is_relative_to(base)


def _said(redone: "list[str]", how: "list[str]") -> "dict[str, dict]":
    """The "id=why" and "id=how" of the command line as what create() takes for redone."""

    def pairs(texts: "list[str]", option: str, words: str) -> "dict[str, str]":
        found: "dict[str, str]" = {}
        for text in texts:
            identifier, equals, said = text.partition("=")
            if not equals or not identifier.strip():
                raise RoundError(f"--{option} wants id={words}: the id of an item, an equals sign and the words, found {text!r}")
            if identifier in found:
                raise RoundError(f'--{option} names "{identifier}" twice')
            found[identifier] = said
        return found

    whys, hows = pairs(redone, "redone", "why"), pairs(how, "how", "how")
    for identifier in hows:
        if identifier not in whys:
            raise RoundError(f'--how names "{identifier}", which --redone does not: say why it was redone first')
    return {identifier: {"why": why, **({"how": hows[identifier]} if identifier in hows else {})} for identifier, why in whys.items()}


def main(arguments: "list[str] | None" = None) -> int:
    """Makes a round from the command line and says, in JSON, where it is."""
    parser = argparse.ArgumentParser(prog="python -m keepcool.rounds", description="Makes a round of things to judge.")
    parser.add_argument("--project", default=".", help="the folder of the project")
    parser.add_argument("--kind", required=True, choices=formats.ROUND_KINDS)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--source", help="a source declared in keepcool.json")
    origin.add_argument("--folder", help="a folder of files, which may be anywhere")
    parser.add_argument("--corrects", help="the round this one corrects: only what was almost right there, next to what it was before")
    parser.add_argument("--family", help="the family of the round")
    parser.add_argument("--label", help="a few words about this round")
    parser.add_argument("--replaces", help="the round that nobody has seen, that this one takes the place of")
    parser.add_argument("--redone", action="append", default=[], metavar="ID=WHY", help="an item of the replaced round that was redone, and why; repeat for each")
    parser.add_argument("--how", action="append", default=[], metavar="ID=HOW", help="what was done about a redone item; repeat for each")
    parser.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
    options = parser.parse_args(arguments)
    try:
        redone = _said(options.redone, options.how)
        if options.source:
            source = source_of(options.project, options.source)
        else:
            source = {"folder": str(Path(options.folder).resolve()), "family": options.family}
        from . import trust  # here, because trust needs this module to be whole

        folder = create(
            options.project,
            kind=options.kind,
            source=source,
            family=options.family,
            label=options.label,
            corrects=options.corrects,
            allowed=trust.allowed(options.project),
            replaces=options.replaces,
            redone=redone,
            home=options.home,
        )
        document = read(folder)
    except (OSError, formats.FormatError, RoundError) as error:
        print(f"keepcool: no round was made: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"round": document["round"], "folder": str(folder), "items": len(document["items"]), "uncommitted": document.get("uncommitted", [])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
