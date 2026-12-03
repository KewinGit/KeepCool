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
field of the project's own, which is kept. Without sources.json the names speak:

- "red-potion-2.png" is another try at the subject "red-potion";
- a file in a subfolder belongs to the subject named like the subfolder;
- a subfolder whose pictures are named with a number only, or "frame" and a number, is an animation.

An animation ends up as separate frames with their milliseconds, wherever it comes from: a list of
files, a sheet cut into pieces, or a GIF taken apart.

A round is a folder, keepcool/rounds/<family>-<number>, with round.json and copies of the files, so
that it stays the same when the project moves on. Every item carries its origin: the command or the
folder, and the commit of the project. For what a command draws, the round also lists the changes not
committed yet. Git is only read.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import formats, pictures

#: What each extension must really be inside, and the type of item it makes.
FILES = {
    ".png": ("png", "image"),
    ".gif": ("gif", "image"),
    ".jpg": ("jpeg", "image"),
    ".jpeg": ("jpeg", "image"),
    ".webp": ("webp", "image"),
    ".svg": ("svg", "image"),
    ".wav": ("wav", "audio"),
    ".ogg": ("ogg", "audio"),
    ".mp3": ("mp3", "audio"),
}

DEFAULT_MS = 100
LONGEST_MS = 60_000
COMMAND_TIMEOUT_S = 900
THUMBNAIL_SIDE = 256

_TRY = re.compile(r"(?:[-_ .](?:v|s|seed)?\d+|\(\d+\)|\d+)$", re.IGNORECASE)
_RESERVED = re.compile(r"con|prn|aux|nul|(?:com|lpt)\d")  # Windows keeps these names for its devices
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
    id: "str | None" = None
    extra: dict = field(default_factory=dict)


# Where a round comes from


def read_folder(folder: "str | Path", family: "str | None" = None) -> "list[Item]":
    """What a folder offers: the items of its sources.json or, without one, what the names say."""
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise RoundError(f"{folder}: there is no such folder.")
    listed = folder / "sources.json"
    items = _listed(folder, formats.read(listed, "sources")["items"]) if listed.is_file() else _named(folder)
    if not items:
        raise RoundError(f"{folder}: nothing to show. The files taken are: {', '.join(sorted(FILES))}.")
    for item in items:
        item.family = item.family or family
    return items


def _named(folder: Path) -> "list[Item]":
    """The items of a folder without a list."""
    items: "list[Item]" = []
    for here, subfolders, names in os.walk(folder):
        subfolders[:] = sorted(name for name in subfolders if not name.startswith("."))
        place = Path(here)
        files = [place / name for name in sorted(names, key=_natural) if not name.startswith(".") and Path(name).suffix.lower() in FILES]
        numbered = [_FRAME.match(path.stem) for path in files]
        if place != folder and len(files) > 1 and all(numbered) and all(FILES[path.suffix.lower()][1] == "image" for path in files):
            in_order = sorted(files, key=lambda path: int(_FRAME.match(path.stem).group(1)))  # type: ignore[union-attr]
            items.append(Item(subject=place.name, family=None, type="animation", frames=[(_checked(path), DEFAULT_MS) for path in in_order]))
            continue
        for path in files:
            subject = place.name if place != folder else _TRY.sub("", path.stem) or path.stem
            items.append(Item(subject=subject, family=None, type=FILES[path.suffix.lower()][1], file=_checked(path)))
    return items


def _listed(folder: Path, entries: "list[dict]") -> "list[Item]":
    """The items of a sources.json. Every problem is told together with the position of its item."""
    items, problems = [], []
    for position, entry in enumerate(entries):
        try:
            items.append(_entry(folder, entry))
        except RoundError as error:
            problems.append(f"item {position}: {error}")
    if problems:
        raise RoundError(f"{folder / 'sources.json'}: " + "; ".join(problems))
    return items


_KNOWN = ("id", "subject", "family", "file", "frames", "sheet", "ms", "type")


def _entry(folder: Path, entry: dict) -> Item:
    """One item of a sources.json."""
    for name in ("id", "subject", "family", "title", "scene"):
        if name in entry and (not isinstance(entry[name], str) or not entry[name].strip()):
            raise RoundError(f'"{name}" must be a text that is not empty')
    given = [name for name in ("file", "frames", "sheet") if name in entry]
    if len(given) != 1:
        raise RoundError('one of "file", "frames" and "sheet" is needed, and only one')
    extra = {name: value for name, value in entry.items() if name not in _KNOWN}
    item = Item(subject="", family=entry.get("family"), type="animation", id=entry.get("id"), extra=extra)
    if "file" in entry:
        item.file = _inside(folder, entry["file"])
        item.type = FILES[item.file.suffix.lower()][1]
        first = item.file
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
    return item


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


def _inside(folder: Path, name: Any, image: bool = False) -> Path:
    """A file named in a list: it must be there, and stay inside the folder of the list."""
    if not isinstance(name, str) or not name.strip():
        raise RoundError('"file" must be the name of a file')
    path = (folder / name.replace("\\", "/")).resolve()
    if not path.is_relative_to(folder):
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
        found = pictures.kind_of(opened.read(64))
    expected = FILES[path.suffix.lower()][0]
    if found != expected:
        raise RoundError(f"{path.name}: the name says {expected}, the content does not")
    return path


# Commands of the project


def run_command(command: dict, project: "str | Path", out: Path, allowed: "Callable[[dict], bool]") -> None:
    """Runs a command of the project, which writes its files into out. allowed says whether it may run.

    A command is {"run": ["python", "tools/draw.py", "{out}"], "cwd": "tools"}: the program and its
    arguments one by one, with no shell in between, and the folder to run in if it is not the root of
    the project. "{out}" becomes the folder to write into, which is also in KEEPCOOL_OUT.
    """
    check_command(command)
    project = Path(project).resolve()
    if not allowed(command):
        raise NotAllowed(f"this command has not been approved on this machine: {json.dumps(command['run'])}")
    where = (project / command.get("cwd", ".")).resolve()
    if not where.is_relative_to(project) or not where.is_dir():
        raise RoundError(f'"cwd" must be a folder of the project, found {json.dumps(command.get("cwd"))}')
    arguments = [part.replace("{out}", str(out)) for part in command["run"]]
    program = shutil.which(arguments[0], path=None) or arguments[0]  # on Windows, finds also what ends in .cmd
    try:
        done = subprocess.run(
            [program, *arguments[1:]],
            cwd=where,
            env={**os.environ, "KEEPCOOL_OUT": str(out)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=COMMAND_TIMEOUT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        raise RoundError(f"the command could not start: {error}") from None
    except subprocess.TimeoutExpired:
        raise RoundError(f"the command was still running after {COMMAND_TIMEOUT_S} seconds and was stopped") from None
    if done.returncode:
        said = done.stdout.decode("utf-8", "replace").strip()[-2000:]
        raise RoundError(f"the command ended with {done.returncode}." + (f" It said:\n{said}" if said else " It said nothing."))


def check_command(command: Any) -> None:
    """Refuses a command that is not written as run_command() wants it."""
    if not isinstance(command, dict) or set(command) - {"run", "cwd"}:
        raise RoundError('a command is an object with "run" and, if needed, "cwd"')
    run = command.get("run")
    if not isinstance(run, list) or not run or not all(isinstance(part, str) and "\0" not in part for part in run) or not run[0].strip():
        raise RoundError('"run" must be a list of texts: the program, then its arguments one by one')
    if not isinstance(command.get("cwd", ""), str):
        raise RoundError('"cwd" must be a folder of the project')


# Making a round


def create(
    project: "str | Path",
    *,
    kind: str,
    source: dict,
    family: "str | None" = None,
    label: "str | None" = None,
    allowed: "Callable[[dict], bool]" = lambda command: False,
) -> Path:
    """Makes a round and returns its folder.

    source is {"folder": path, "family": ...} or {"command": {...}, "name": ..., "family": ...}. If
    the items are of several families, family says which one the round is about.
    """
    project = Path(project).resolve()
    if kind not in formats.ROUND_KINDS:
        raise RoundError(f'"{kind}" is not a kind of round. The kinds are: {", ".join(formats.ROUND_KINDS)}.')
    rounds = project / "keepcool" / "rounds"
    rounds.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".making-", dir=rounds))
    try:
        if "command" in source:
            made = work / "made"
            made.mkdir()
            run_command(source["command"], project, made, allowed)
            items, root = read_folder(made, source.get("family")), made
            told: dict = {"from": "command", "run": source["command"]["run"]}
            if source.get("name"):
                told["name"] = source["name"]
        else:
            root = (project / source["folder"]).resolve()
            items = read_folder(root, source.get("family"))
            told = {"from": "folder", "path": _shown(root, project)}
        items, family = _of_one_family(items, family)
        commit, changed = _git(project)
        if commit:
            told["commit"] = commit
        ready = work / "ready"
        ready.mkdir()
        document: dict = {"kind": kind, "family": family, "created": formats.timestamp()}
        if label:
            document["label"] = label
        document["source"] = told
        if told["from"] == "command":
            document["uncommitted"] = changed
        document["items"] = _copy(items, root, ready, {**told, **({"uncommitted": True} if changed and told["from"] == "command" else {})})
        return _place(project, ready, document)
    finally:
        shutil.rmtree(work, ignore_errors=True)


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


def _copy(items: "list[Item]", root: Path, ready: Path, origin: dict) -> "list[dict]":
    """Copies the files of the items into the round and returns the items as round.json has them."""
    taken: "set[str]" = set()
    written = []
    for item in items:
        first = item.file or (item.frames[0][0] if item.frames else item.sheet["file"])  # type: ignore[index]
        own = first.relative_to(root)
        name = item.id or (item.subject if item.type == "animation" else str(own.with_suffix("")))
        identifier = _free(slug(name) or "item", taken)
        entry: dict = {"id": identifier, "type": item.type, "subject": item.subject, **item.extra}
        try:
            frames = _frames(item)
        except pictures.PictureError as error:
            raise RoundError(f"{own.as_posix()}: {error}") from None
        if item.file is not None:
            entry["file"] = f"images/{identifier}{item.file.suffix.lower()}"
            _put(ready / entry["file"], item.file)
        if frames:
            entry["type"] = "animation"
            entry["frames"] = []
            for position, (content, suffix, ms) in enumerate(frames):
                path = f"images/{identifier}/{position:03d}{suffix}"
                _put(ready / path, content)
                entry["frames"].append({"file": path, "ms": ms})
        given = item.extra.get("origin")
        entry["origin"] = {**(given if isinstance(given, dict) else {}), **origin, "file": own.as_posix()}
        written.append(entry)
    return written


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
            return [(pictures.write_png(picture), ".png", ms) for picture, ms in frames]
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
                os.rename(ready, target)
                return target
            except OSError:
                if not target.exists():
                    raise
        number += 1


def _last_number(project: Path, stem: str) -> int:
    """The highest number a family has got to, in the rounds and in the votes, which stay when a round is cleaned away."""
    numbers = [0]
    for folder in ("rounds", "votes"):
        for path in (project / "keepcool" / folder).glob(f"{stem}-*"):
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
    return [(1, int(part), "") if part.isdigit() else (0, 0, part.lower()) for part in re.split(r"(\d+)", name) if part]


def _shown(path: Path, project: Path) -> str:
    """A folder as a file of the project may name it: relative if it is in the project, its bare name if it is not."""
    return path.relative_to(project).as_posix() if path.is_relative_to(project) else path.name


def _git(project: Path) -> "tuple[str | None, list[str]]":
    """The commit of the project and what is not committed, outside the keepcool folder. Nothing, without git."""

    def ask(*arguments: str) -> "str | None":
        try:
            done = subprocess.run(
                ["git", "-C", str(project), "-c", "core.quotepath=off", *arguments],
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},  # asking must not touch the index
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None

    commit = ask("rev-parse", "HEAD")
    if not commit:
        return None, []
    status = ask("status", "--porcelain", "-z", "--no-renames", "--", ".", ":(exclude,top)keepcool", ":(exclude)keepcool") or ""
    return commit.strip(), sorted(line[3:] for line in status.split("\0") if len(line) > 3)


# Afterwards


def read(folder: "str | Path") -> dict:
    """The document of a round."""
    return formats.read(Path(folder) / "round.json", "round")


def thumbnail(folder: "str | Path", item: dict, frame: int = 0) -> "bytes | None":
    """A small PNG of an item, for the votes: of one frame, if it moves. None for what cannot be drawn here."""
    names = [entry["file"] for entry in item.get("frames", [])] or ([item["file"]] if item.get("file") else [])
    if not names:
        return None
    path = Path(folder) / names[frame if 0 <= frame < len(names) else 0]
    try:
        data = path.read_bytes()
        picture = pictures.read(data)
    except (OSError, pictures.PictureError):
        return None
    if pictures.kind_of(data[:16]) == "png" and max(picture.width, picture.height) <= THUMBNAIL_SIDE:
        return data
    return pictures.write_png(pictures.shrink(picture, THUMBNAIL_SIDE))


def source_of(project: "str | Path", name: str) -> dict:
    """A source declared in keepcool.json, ready for create()."""
    config = formats.read(Path(project) / "keepcool" / "keepcool.json", "config")
    sources = config.get("sources", {})
    declared = sources.get(name)
    if not isinstance(declared, dict):
        raise RoundError(f'no source named "{name}" in keepcool.json. There are: {", ".join(sorted(sources)) or "none"}.')
    if ("folder" in declared) == ("command" in declared):
        raise RoundError(f'the source "{name}" needs a "folder" or a "command", and only one.')
    if "folder" in declared:
        return dict(declared)
    command = config.get("commands", {}).get(declared["command"])
    if command is None:
        raise RoundError(f'the source "{name}" uses the command "{declared["command"]}", which keepcool.json does not declare.')
    return {**declared, "command": command, "name": declared["command"]}


def main(arguments: "list[str] | None" = None) -> int:
    """Makes a round from the command line and says, in JSON, where it is."""
    parser = argparse.ArgumentParser(prog="python -m keepcool.rounds", description="Makes a round of things to judge.")
    parser.add_argument("--project", default=".", help="the folder of the project")
    parser.add_argument("--kind", required=True, choices=formats.ROUND_KINDS)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--source", help="a source declared in keepcool.json")
    origin.add_argument("--folder", help="a folder of files")
    parser.add_argument("--family", help="the family of the round")
    parser.add_argument("--label", help="a few words about this round")
    options = parser.parse_args(arguments)
    try:
        if options.source:
            source = source_of(options.project, options.source)
        else:
            source = {"folder": str(Path(options.folder).resolve()), "family": options.family}
        folder = create(options.project, kind=options.kind, source=source, family=options.family, label=options.label)
        document = read(folder)
    except (OSError, formats.FormatError, RoundError) as error:
        print(f"keepcool: no round was made: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"round": document["round"], "folder": str(folder), "items": len(document["items"]), "uncommitted": document.get("uncommitted", [])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
