"""Exports the approved animations of a family as one sheet picture and one JSON file, and its approved sounds as files and one JSON, for the product to read.

For each subject of a family, the latest animation that was approved (see approvals.py; stills are not exported). All of them go
into one PNG, <family>.png, and a file of the kind "sheet" (see formats.py), <family>.json, says where every frame is:

    {"format": "keepcool/sheet", "version": 1, "image": "knight.png", "cell": [24, 32], "columns": 8, "origin": [12, 30],
     "animations": {"knight-walk": {"start": 0, "frames": [{"cell": 0, "ms": 100}, ...], "loop": true,
                                    "signals": [{"frame": 2, "name": "footstep"}]}}}

Layout, the same for the whole family. Each frame has an origin: the point named "origin" in the parts file of its animation, if the
file has that point for that frame, and otherwise the bottom centre of the frame, (width // 2, height - 1). The cell is the smallest
box that holds every frame of the family when all the origins are put on one point, and "origin" in the JSON is where that point is
inside a cell. A frame is drawn in its cell with its origin on that point; the rest of the cell is transparent. Every animation starts
at the first cell of a row, and a row has "columns" cells (the most the project asks for, and no more than the longest animation has).
The cell of frame k of an animation is its "start" plus k.

"loop" and "signals" of an animation are what the project wrote on its item in sources.json ("loop": false, "signals": [{"frame": 3,
"name": "hit"}]), carried through the round and the registry; without them an animation loops and has no signals. Subjects are in
alphabetical order, so approving one more does not move the others.

Next to them go two descriptions of the same sheet for tools that read sprite sheets (sheetformats.py says what is in them): <family>.tres, a
Godot 4 SpriteFrames resource, and <family>.aseprite.json, the data Aseprite writes with --data. The "formats" of the export section (and
--formats) chooses them: none, either or both of "godot" and "aseprite", both if not said. The sheet and its JSON are always written, being
what the others describe. All of them are made and checked first, and then written one after another: each file is replaced in one move, but a failure of the disk in the middle can leave
some files of a family new and others old. A description of a format that is no longer asked for, if an earlier export of the family wrote it, is removed (it would
describe an old sheet); one that is not ours is left alone. Each is replaced only if it is from an earlier export of the family.

The same approved pictures give the same bytes with the same zlib: the PNG has no time in it and is always compressed the same way, but
another build of zlib (zlib-ng, say) may compress the same pixels to other bytes, which decode to the same picture. Nothing is written
unless the whole export is possible (every file is made and checked first), and then each file is replaced in one move (the files of a family one after another, not as a whole). A file that
is there already is replaced only if it is the sheet of the same family from an earlier export. Frames are read with pictures.py, which reads PNG
and GIF; a frame in another kind of file stops the export and says which.

The approved sounds of the family are exported by soundexport.py in the same run, under the same rules about the folder and about files that are not KeepCool's: as sound
files in <family>.sounds/ and one JSON, <family>.sounds.json. Nothing is written until the sheets and the sounds are all made and checked.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
from pathlib import Path
from typing import Any

from . import approvals, formats, inside, parts, pictures, rounds, sheetformats, soundexport

#: How many cells a row has when the project does not say.
DEFAULT_COLUMNS = 16


class ExportError(ValueError):
    """Something is not as it should be for the export. The message says what to change."""

class _Frame:
    """One frame to put in a sheet: its bytes, its size (read from the header, nothing decoded yet), how long it stays and where its origin is."""

    __slots__ = ("data", "size", "ms", "origin")

    def __init__(self, data: bytes, size: "tuple[int, int]", ms: int, origin: "tuple[int, int]") -> None:
        self.data = data
        self.size = size
        self.ms = ms
        self.origin = origin


def run(
    project: "str | Path",
    families: "list[str] | None" = None,
    to: "str | None" = None,
    columns: "int | None" = None,
    formats_to_write: "list[str] | None" = None,
    sounds: "dict | None" = None,
    home: "str | Path | None" = None,
) -> dict:
    """Exports the families named, or all of them if families is None, and says what was written.

    to, columns and formats_to_write, if given, are used in place of the "export" section of keepcool.json ("formats_to_write" is the "formats"
    of the section: a list of sheetformats names, none or both of "godot" and "aseprite"; without it, and without the section's, both are written).
    sounds, if given, changes what the "sounds" of the section says of the export of sounds (the same names: "format", "bits", "channels", "sample_rate",
    "target_lufs", "true_peak_ceiling_db"); home is the .keepcool folder of the user, where the audio environment is looked for, if not the usual one.
    The answer is {"exported": [{"family", "image", "data", "animations", "cell", "columns"}]}, with the paths from the project, and, for
    each format written, "godot" and "aseprite" with the path of its file, and "removed" with the paths of old descriptions that were taken away; for the families that
    have approved sounds "sounds": [{"family", "data", "folder", "subjects", "files", "limited", "removed"}] (see soundexport.py; "limited" lists the sounds that stopped short
    of the target loudness, with the level they reached); and "skipped": [families with neither an approved animation nor a sound] when all families were asked for.
    "sounds_not_exported" says why, when the sounds could not be exported for want of the audio environment and the animations were. ExportError if there is nothing to export or no place to put it.

    Everything is made and checked, the bytes of every file included, before the first file is written; a file that is there already is
    replaced only if it is from an earlier export of the same family (the sheet, the description for each tool and each sound alike).
    """
    project = approvals._project(project)
    config = approvals._config(project)
    section = config.get("export", {})
    where = to if to is not None else section.get("to")
    if where is None:
        raise ExportError('say where to write: --to <a folder inside the project>, or "export": {"to": "..."} in keepcool/keepcool.json.')
    folder = _destination(project, where)
    wide = columns if columns is not None else section.get("columns", DEFAULT_COLUMNS)
    if type(wide) is not int or not 1 <= wide <= formats.MOST_COLUMNS:
        raise ExportError(f"columns must be a whole number from 1 to {formats.MOST_COLUMNS}, found {wide!r}.")
    wanted = formats_to_write if formats_to_write is not None else section.get("formats", list(formats.EXPORT_FORMATS))
    problem = formats.export_formats_problem(wanted)
    if problem:
        raise ExportError(f"the formats to write {problem}.")
    try:
        wanted_sounds = soundexport.options(section.get("sounds"), sounds)
    except soundexport.SoundExportError as error:
        raise ExportError(str(error)) from None
    groups = _groups(approvals._load(project)["approved"])
    chosen, skipped = _choose(groups, families)
    made = []
    for name, entries in chosen:
        if not any(_animation(entry) for entry in entries):
            continue
        image, document = _sheet(project, name, entries, wide)
        picture_path, data_path = _target(project, folder / document["image"]), _target(project, folder / f"{name}.json")
        try:
            content = formats._content(data_path, "sheet", document)  # checks the document too
        except formats.FormatError as error:
            raise ExportError(str(error)) from None
        extras = _descriptions(project, folder, name, document, image, [one for one in formats.EXPORT_FORMATS if one in wanted])
        _may_replace(project, picture_path, data_path, document, extras)
        stale = _stale(project, folder, name, document, [one for one in formats.EXPORT_FORMATS if one not in wanted])
        made.append((entries[-1]["family"], picture_path, image, data_path, content, document, extras, stale))
    made_sounds: "list[dict]" = []
    not_exported = None
    try:
        with_sounds = [(name, [entry for entry in entries if soundexport.is_sound(entry)]) for name, entries in chosen]
        made_sounds = soundexport.make(project, folder, [(name, found) for name, found in with_sounds if found], wanted_sounds, home)
    except soundexport.Unavailable as error:
        if not made:  # nothing else is exported, and a command that did nothing must say so as a failure
            raise ExportError(str(error)) from None
        not_exported = str(error)
    except soundexport.SoundExportError as error:
        raise ExportError(str(error)) from None
    folder.mkdir(parents=True, exist_ok=True)
    answer: dict = {"exported": []}
    for family, picture_path, image, data_path, content, document, extras, stale in made:
        inside.write(project, picture_path, image)
        inside.write(project, data_path, content)
        for _, path, text in extras:
            inside.write(project, path, text)
        for path in stale:
            path.unlink()
        answer["exported"].append(
            {
                "family": family,
                "image": picture_path.relative_to(project).as_posix(),
                "data": data_path.relative_to(project).as_posix(),
                "animations": list(document["animations"]),
                "cell": document["cell"],
                "columns": document["columns"],
                **{kind: path.relative_to(project).as_posix() for kind, path, _ in extras},
                **({"removed": [path.relative_to(project).as_posix() for path in stale]} if stale else {}),
            }
        )
    for one in made_sounds:  # the sounds, then their description, then what is old
        for path, content in one["files"]:
            inside.write(project, path, content)
        inside.write(project, one["json_path"], one["content"])
        for path in one["stale"]:
            path.unlink()
    if made_sounds:
        answer["sounds"] = [one["summary"] for one in made_sounds]
    if not_exported:
        answer["sounds_not_exported"] = not_exported
    if families is None:
        answer["skipped"] = skipped
    return answer


def _target(project: Path, path: Path) -> Path:
    try:
        return inside.place(project, path)
    except inside.Outside as error:
        raise ExportError(str(error)) from None


def _descriptions(project: Path, folder: Path, name: str, document: dict, image: bytes, kinds: "list[str]") -> "list[tuple[str, Path, bytes]]":
    """The files that describe the sheet for other tools, as (the format, the path, the bytes), for the formats asked for."""
    made = []
    for kind in kinds:
        path = _target(project, folder / f"{name}{sheetformats.SUFFIXES[kind]}")
        if kind == sheetformats.GODOT:
            # The uid of a resource that an earlier export wrote stays, for the scenes that name it by uid.
            uid = sheetformats.godot_uid(path.read_bytes()) if path.is_file() and _ours(kind, path, document["image"]) else None
            content = sheetformats.godot_resource(document, uid=uid)
        else:
            content = sheetformats.aseprite_data(document, _header_size(image, "png"))
        made.append((kind, path, content))
    return made


def _stale(project: Path, folder: Path, name: str, document: dict, kinds: "list[str]") -> "list[Path]":
    """The descriptions of formats that are not asked for now and that an earlier export wrote: they describe an old sheet, so they are removed.
    A file of that name that is not ours is left alone."""
    paths = [_target(project, folder / f"{name}{sheetformats.SUFFIXES[kind]}") for kind in kinds]
    return [path for kind, path in zip(kinds, paths) if path.is_file() and _ours(kind, path, document["image"])]


def _may_replace(project: Path, picture: Path, data: Path, document: dict, extras: "list[tuple[str, Path, bytes]]") -> None:
    """Refuses to write over a file that is not from an earlier export of this family: the picture and JSON of its sheet, and each description
    for another tool (a family called "sources" must not take art/sources.json)."""
    if picture.exists() or data.exists():
        try:
            earlier = formats.read(data, "sheet") if data.is_file() else None
        except (OSError, formats.FormatError):
            earlier = None
        if earlier is None or earlier["image"] != document["image"]:
            shown = [path.relative_to(project).as_posix() for path in (picture, data) if path.exists()]
            raise ExportError(f"{' and '.join(shown)} is there already and is not the sheet of an earlier export, so it is not replaced: name another folder.")
    for kind, path, _ in extras:
        if path.exists() and not _ours(kind, path, document["image"]):
            raise ExportError(f"{path.relative_to(project).as_posix()} is there already and is not the {kind} file of an earlier export, so it is not replaced: name another folder.")


def _ours(kind: str, path: Path, image: str) -> bool:
    """True if the file at this path is the description for this tool that an earlier export made for the sheet picture of this name."""
    try:
        content = path.read_bytes() if path.is_file() else b""
    except OSError:
        return False
    check = sheetformats.is_godot_resource_of if kind == sheetformats.GODOT else sheetformats.is_aseprite_data_of
    return check(content, image)


def _destination(project: Path, name: Any) -> Path:
    """The folder to write in: a folder inside the project, not the project itself and not keepcool/, with no link on the way.

    The names are looked at as written, and then the folder as the disk has it, because on Windows "keepcool." and "keepcool " are keepcool.
    """
    if not formats.is_project_path(name):
        raise ExportError(f'{name!r}: the folder to export to must be written as a relative path inside the project, with no "..".')
    names = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
    if not names:
        raise ExportError("the folder to export to must be a folder in the project, not the whole project.")
    if names[0].rstrip(". ").casefold() == "keepcool":
        raise ExportError("keepcool/ holds what KeepCool keeps, not what it exports: name another folder.")
    folder = _target(project, project / Path(*names))
    real, root, kept = (Path(os.path.normcase(os.path.realpath(path))) for path in (folder, project, project / "keepcool"))
    if real == root:
        raise ExportError("the folder to export to must be a folder in the project, not the whole project.")
    if real == kept or kept in real.parents:
        raise ExportError("keepcool/ holds what KeepCool keeps, not what it exports: name another folder.")
    return folder


def _groups(entries: "list[dict]") -> "dict[str, list[dict]]":
    """The approved entries by the name their family has as a file (one family may be written in two ways), in the order they were approved."""
    groups: "dict[str, list[dict]]" = {}
    for entry in entries:
        groups.setdefault(rounds.slug(entry["family"]) or "family", []).append(entry)
    return groups


def _animation(entry: dict) -> bool:
    return "frames" in entry["files"]


def _exported(entry: dict) -> bool:
    """Animations (as a sheet) and sounds (as files) are exported; stills are not."""
    return _animation(entry) or soundexport.is_sound(entry)


def _choose(groups: "dict[str, list[dict]]", families: "list[str] | None") -> "tuple[list[tuple[str, list[dict]]], list[str]]":
    """The groups to export, each as (the name of the family, its entries), and the families that have nothing to export."""
    if families is None:
        chosen = [(name, entries) for name, entries in groups.items() if any(_exported(entry) for entry in entries)]
        if not chosen:
            raise ExportError("no animation or sound is approved yet, so there is nothing to export.")
        return chosen, [name for name in groups if name not in dict(chosen)]
    chosen = []
    for family in dict.fromkeys(families):
        found = [name for name, entries in groups.items() if family == name or rounds.slug(family) == name or any(entry["family"] == family for entry in entries)]
        if not found:
            raise ExportError(f'no picture of the family "{family}" is approved.')
        if not any(_exported(entry) for name in found for entry in groups[name]):
            raise ExportError(f'the family "{family}" has no approved animation or sound: only those are exported, not stills.')
        chosen += [(name, groups[name]) for name in found if (name, groups[name]) not in chosen]
    return chosen, []


def _latest(entries: "list[dict]") -> "list[dict]":
    """The last approved animation of each subject (same subject whatever the case), by subject."""
    last: "dict[str, dict]" = {}
    for entry in entries:
        if _animation(entry):
            last[entry["subject"].strip().casefold()] = entry
    return [last[key] for key in sorted(last)]



def _sheet(project: Path, name: str, entries: "list[dict]", columns: int) -> "tuple[bytes, dict]":
    """The picture (PNG bytes) and the document of one family, laid out; nothing is written.

    The layout is worked out from the sizes in the headers of the files and checked against the most a picture may have; only then
    are the frames decoded, one at a time.
    """
    chosen = _latest(entries)
    loaded = [(entry, _load(project, entry)) for entry in chosen]
    every = [frame for _, frames in loaded for frame in frames]
    left, up = max(frame.origin[0] for frame in every), max(frame.origin[1] for frame in every)
    width = left + max(frame.size[0] - frame.origin[0] for frame in every)
    height = up + max(frame.size[1] - frame.origin[1] for frame in every)
    across = min(columns, max(len(frames) for _, frames in loaded))
    rows = sum(-(-len(frames) // across) for _, frames in loaded)
    if across * width * rows * height > pictures.MAX_PIXELS:
        raise ExportError(f'the sheet of "{name}" would be {across * width} by {rows * height} pixels, more than the {pictures.MAX_PIXELS} the export allows: cells of {width} by {height}, {rows} rows. Fewer columns make it narrower, but not smaller.')
    canvas = bytearray(across * width * rows * height * 4)
    animations: dict = {}
    first = 0
    for entry, frames in loaded:
        for position, frame in enumerate(frames):
            index = first + position
            x, y = index % across * width + left - frame.origin[0], index // across * height + up - frame.origin[1]
            try:
                picture = pictures.read(frame.data)
            except pictures.PictureError as error:
                raise ExportError(f'"{entry["subject"]}" ({entry["id"]}): {error}') from None
            for row in range(picture.height):
                at = ((y + row) * across * width + x) * 4
                canvas[at : at + picture.width * 4] = picture.pixels[row * picture.width * 4 : (row + 1) * picture.width * 4]
        animations[entry["subject"]] = {
            "start": first,
            "frames": [{"cell": first + position, "ms": frame.ms} for position, frame in enumerate(frames)],
            "loop": entry.get("loop", True),
            "signals": [{"frame": signal["frame"], "name": signal["name"]} for signal in entry.get("signals", [])],
        }
        first += -(-len(frames) // across) * across
    colours = [pictures.colour_chunks(frame.data) for frame in every]
    image = pictures.write_png(pictures.Picture(across * width, rows * height, bytes(canvas)), colours[0] if all(one == colours[0] for one in colours) else ())
    document = {"image": f"{name}.png", "cell": [width, height], "columns": across, "origin": [left, up], "animations": animations}
    return image, document


def _sheet_ms(ms: "int | float") -> int:
    """A time of the registry as a sheet has it: a whole number of milliseconds, from 1 to formats.LONGEST_FRAME_MS (halves go up)."""
    return min(max(math.floor(ms + 0.5), 1), formats.LONGEST_FRAME_MS)


def _header_size(data: bytes, kind: str) -> "tuple[int, int]":
    """The (width, height) a PNG or GIF says in its header, without decoding it; (0, 0) if the header is too short to say."""
    if kind == "png":
        return struct.unpack(">II", data[16:24]) if len(data) >= 24 and data[12:16] == b"IHDR" else (0, 0)  # type: ignore[return-value]
    return struct.unpack("<HH", data[6:10]) if len(data) >= 10 else (0, 0)  # type: ignore[return-value]


def _load(project: Path, entry: dict) -> "list[_Frame]":
    """The frames of an approved animation, with the size from the header of each file and the origin from its parts or its bottom centre."""
    who = f'"{entry["subject"]}" ({entry["id"]})'
    try:
        found = []
        for frame in entry["files"]["frames"]:
            data = approvals._file_in(project, frame["file"]).read_bytes()
            kind = pictures.kind_of(data[:16])
            if kind not in ("png", "gif"):
                raise ExportError(f"{frame['file']} is {'a ' + kind.upper() if kind else 'not a picture'}, and the export reads PNG and GIF only")
            size = _header_size(data, kind)
            if not size[0] or not size[1]:
                raise ExportError(f"{frame['file']}: the picture has no size")
            found.append((data, size, _sheet_ms(frame.get("ms", rounds.DEFAULT_MS))))
        points: "list[Any]" = [{}] * len(found)
        if "parts" in entry["files"]:
            document = parts.read_file(approvals._file_in(project, entry["files"]["parts"]))
            problem = parts.mismatch(document, [size for _, size, _ in found])
            if problem:
                raise ExportError(problem)
            points = [one.get("points", {}) for one in document["frames"]]
    except (OSError, ValueError) as error:  # _Problem, PartsError and ExportError are ValueErrors
        raise ExportError(f"{who}: {error}") from None
    return [_Frame(data, size, ms, tuple(point["origin"]) if "origin" in point else (size[0] // 2, size[1] - 1)) for (data, size, ms), point in zip(found, points)]  # type: ignore[misc]


# From the command line


def _number(text: "str | None", name: str, whole: bool) -> "int | float | None":
    """A number of the command line, or None if it was not given; ExportError if it is not a number."""
    if text is None:
        return None
    try:
        return int(text) if whole else float(text)
    except ValueError:
        raise ExportError(f"{name} must be {'a whole number' if whole else 'a number'}, found {text!r}.") from None


def _sound_changes(options: argparse.Namespace) -> dict:
    """What the command line says of the export of sounds, with the names of the "sounds" of the export section; what it does not say is not here."""
    found = {
        "format": options.sound_format,
        "bits": _number(options.bits, "--bits", True),
        "channels": options.channels,
        "sample_rate": _number(options.sample_rate, "--sample-rate", True),
        "target_lufs": _number(options.target_lufs, "--target-lufs", False),
        "true_peak_ceiling_db": _number(options.ceiling, "--ceiling", False),
    }
    return {name: value for name, value in found.items() if value is not None}


def main(arguments: "list[str] | None" = None) -> int:
    """Exports approved animations as a sheet and its JSON, and says in JSON what was written."""
    parser = argparse.ArgumentParser(prog="python kc.py export", description="One sheet picture and one JSON for each family of approved animations, and the approved sounds of each family as files and one JSON.")
    parser.add_argument("--project", default=".", help="the folder of the project")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--family", action="append", help="a family to export; may be repeated")
    which.add_argument("--all", action="store_true", help="every family that has an approved animation or sound")
    parser.add_argument("--to", help='the folder to write in, inside the project; "export": {"to": ...} of keepcool.json if not given')
    parser.add_argument("--columns", type=int, help='cells in a row; "export": {"columns": ...} of keepcool.json, or 16, if not given')
    parser.add_argument("--formats", help='the descriptions to write next to the sheet, from "godot" and "aseprite", separated by commas (--formats= for none); "export": {"formats": [...]} of keepcool.json, or both, if not given')
    for flag, words in (
        ("--sound-format", 'the format of the exported sounds, "ogg", "mp3" or "wav"; "export": {"sounds": {"format": ...}} of keepcool.json, or ogg, if not given'),
        ("--bits", "the bit depth of a WAV, 16 or 24 (16 if not given)"),
        ("--channels", '"mono" (the channels averaged) or "stereo" (a mono sound copied); each sound keeps its own if not given'),
        ("--sample-rate", "the sample rate of the exported sounds, in Hz; each sound keeps its own if not given"),
        ("--target-lufs", "bring each sound to this loudness, in LUFS (the active RMS in dBFS for a sound too short for LUFS), as far as the ceiling allows"),
        ("--ceiling", "the true peak that the gain may not pass, in dBTP, with --target-lufs (-1 if not given)"),
    ):
        parser.add_argument(flag, help=words + '; "export": {"sounds": {...}} of keepcool.json if not given' if flag != "--sound-format" else words)
    parser.add_argument("--home", help="the .keepcool folder of the user, where the audio environment is, if not the usual one")
    try:
        options = parser.parse_args(arguments)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    try:
        chosen = None if options.formats is None else [one.strip() for one in options.formats.split(",") if one.strip()]
        answer = run(options.project, None if options.all else options.family, options.to, options.columns, chosen, _sound_changes(options), options.home)
    except (OSError, formats.FormatError, approvals.ApprovalError, ExportError) as error:
        print(f"keepcool: {' '.join(str(error).split())}", file=sys.stderr)
        return 1
    print(json.dumps(answer))
    if answer.get("sounds_not_exported"):
        print(f"keepcool: the sounds were not exported: {answer['sounds_not_exported']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
