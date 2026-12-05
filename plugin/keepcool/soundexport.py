"""Exports the approved sounds of a family as sound files and one JSON file, for a game to read.

For each subject of a family, the latest approved sound (see approvals.py): a single sound, or, if the latest thing approved for the subject is a series, all the
members of that series. They are written as files of the format the project asked for (OGG Vorbis, MP3 or WAV), into a folder next to the sheets of the family,
<family>.sounds/, and a file of the kind "sounds" (see formats.py), <family>.sounds.json, says what each file is:

    {"format": "keepcool/sounds", "version": 1, "family": "sfx", "folder": "sfx.sounds",
     "encoding": {"format": "ogg", "channels": "mono", "sample_rate": 48000, "target_lufs": -16.0, "true_peak_ceiling_db": -1.0},
     "sounds": {"door": {"series": true, "variants": [
         {"file": "sfx.sounds/door-1.ogg", "sha256": "...", "format": "ogg", "duration_s": 0.82, "sample_rate": 48000, "channels": 1, "loop": false,
          "genre": "effect", "loudness": {"method": "lufs", "level": -16.01, "target": -16.0, "limited": false}, "true_peak_dbfs": -3.2, "gain_db": 2.4,
          "seed": 1234, "provenance": {...}, "notes": []}, ...]}}}

A sound that has a class (the name its recipe gave it, "impact", "ui") says it too, as "class" after "genre"; a sound with none has no such field.

A voice (genre "voice") has two more fields in each variant: "voice", {"description", "text", "language"?} (what it was asked for), and "pitch", {"median_hz",
"p10_hz", "p90_hz", "spread_semitones", "voiced_fraction"} (what was measured), so that the project can use the file as the reference of its own voice service.

What it guarantees, besides what the export of the sheets does (export.py):

- The work on the sound (reading, channels, sample rate, gain, encoding, measuring) is done by the audio environment (audio.py, audiolab/exporting.py), in one call
  for all the sounds of one export. This module only chooses what to export, asks, and puts the result in the folder. Without the environment, the sounds are not
  exported, and the answer says how to set it up (Unavailable).
- Nothing is written into the destination by this module: it makes the files in a temporary folder and in memory, and gives them to export.py, which writes them
  only when everything of the export is made and checked. The temporary folder is removed.
- A file is replaced only if an earlier export wrote it: it is listed, with its SHA-256, in the <family>.sounds.json of the family, and has not been changed since. Any
  other file in the way stops the export before anything is written. A file of an earlier export that this one does not make any more is removed, if it is unchanged.
- A sound is brought to the loudness asked for only by one gain, and never past the true-peak ceiling; what is told of it is measured on the file as written.
  When the target cannot be reached the sound is stopped short, "limited" is true and "level" is the level it reached (the answer of the export lists those too).
- The same approved sounds and the same options give the same bytes, and so the same JSON: nothing in them is a time.

Standard library only; the audio work is the environment's.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from . import approvals, audio, formats, inside, rounds

#: The folder and the file of the description that go next to the sheet of a family, with the name of the family as a file.
FOLDER_SUFFIX = ".sounds"
DATA_SUFFIX = ".sounds.json"

#: What the project is asked for when it says nothing: OGG Vorbis, the channels and the rate of each sound as they are, no change of loudness.
DEFAULT_FORMAT = "ogg"

_CHANNELS = {"mono": 1, "stereo": 2}

#: The names this export gives its files: a slug of the subject (with a number for a member of a series) and the ending of the format. A name of another form in a description is not
#: one of ours, and in particular not the short name that Windows gives to a long one (CREAKI~1.OGG), which would be the same file as one that is written now.
_WRITTEN_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\.(?:ogg|mp3|wav)")


class SoundExportError(ValueError):
    """Something is not as it should be for the export of sounds. The message says what to change."""


class Unavailable(SoundExportError):
    """The sounds cannot be exported on this machine for want of the audio environment; the animations of the same export still can."""


def options(section: "dict | None", changes: "dict | None" = None) -> dict:
    """What the export of sounds is asked for: the "sounds" of the export section, with the changes of the command line over it, checked, as the options of the audio program.

    The options are {"format", "bits", "channels", "rate", "target_lufs", "true_peak_ceiling_db"}; what is not said is OGG, 16 bits, the channels and the rate of each
    sound, no target loudness and a ceiling of -1 dBTP (which only matters with a target).
    """
    changes = {name: value for name, value in (changes or {}).items() if value is not None}
    asked = {**(section or {}), **changes}
    if asked.get("format", DEFAULT_FORMAT) != "wav" and "bits" not in changes:
        asked.pop("bits", None)  # the bit depth of the config is for a WAV; a command line that asks for another format has no use for it
    problems = formats.sound_export_problems(asked, "the export of sounds")
    if problems:
        raise SoundExportError("; ".join(problems))
    return {
        "format": asked.get("format", DEFAULT_FORMAT),
        "bits": asked.get("bits", 16),
        "channels": _CHANNELS[asked["channels"]] if "channels" in asked else None,
        "rate": asked.get("sample_rate"),
        "target_lufs": asked.get("target_lufs"),
        "true_peak_ceiling_db": asked.get("true_peak_ceiling_db", formats.DEFAULT_CEILING_DB),
    }


def is_sound(entry: dict) -> bool:
    """Whether an entry of the registry is a sound that can be exported: a single file or a series, of type "audio"."""
    return entry["type"] == "audio" and ("file" in entry["files"] or "series" in entry["files"])


def latest(entries: "list[dict]") -> "list[dict]":
    """The last approved sound of each subject (same subject whatever the case), by subject; it is a series if that was the last thing approved for it."""
    last: "dict[str, dict]" = {}
    for entry in entries:
        if is_sound(entry):
            last[entry["subject"].strip().casefold()] = entry
    return [last[key] for key in sorted(last)]


class Family:
    """What the export of the sounds of one family is: where its files go, what is asked of each sound, and, once the audio program has run, the bytes."""

    def __init__(self, project: Path, folder: Path, name: str, entries: "list[dict]", wanted: dict) -> None:
        self.project, self.name, self.wanted = project, name, wanted
        self.family = entries[-1]["family"]
        self.folder_name = f"{name}{FOLDER_SUFFIX}"
        self.json_path = _target(project, folder / f"{name}{DATA_SUFFIX}")
        self.where = _target(project, folder / self.folder_name)
        self.subjects: "list[tuple[dict, list[dict]]]" = []  # each entry of the registry with its sounds: {"file", "name" (of the file), "member"}
        self.files: "list[dict]" = []
        taken: "dict[str, str]" = {}
        extension = wanted["format"]
        for entry in latest(entries):
            stem = rounds.slug(entry["subject"]) or "sound"
            members = entry["files"]["series"] if "series" in entry["files"] else [{"file": entry["files"]["file"]}]
            width = len(str(len(members)))
            listed = []
            for number, member in enumerate(members, 1):
                called = f"{stem}-{number:0{width}d}" if "series" in entry["files"] else stem
                if called.casefold() in taken:
                    raise SoundExportError(f'the subjects "{taken[called.casefold()]}" and "{entry["subject"]}" would both be written as {called}.{extension}: rename one of them')
                taken[called.casefold()] = entry["subject"]
                try:
                    source = approvals._file_in(project, member["file"])
                except ValueError as error:
                    raise SoundExportError(f'"{entry["subject"]}" ({entry["id"]}): {error}') from None
                one = {"entry": entry, "member": member, "source": source, "called": called, "path": _target(project, self.where / f"{called}.{extension}"), "index": None}
                listed.append(one)
                self.files.append(one)
            self.subjects.append((entry, listed))

    def relative(self, path: Path) -> str:
        return path.relative_to(self.project).as_posix()


def _target(project: Path, path: Path) -> Path:
    try:
        return inside.place(project, path)
    except inside.Outside as error:
        raise SoundExportError(str(error)) from None


def _ours(family: Family) -> "dict[str, str]":
    """The files of an earlier export of this family, by their path from the folder of the description, each with the SHA-256 it was written with; empty if the
    description that is there (if any) is not the one an earlier export wrote for this family. SoundExportError if something else is where the description goes."""
    path = family.json_path
    if not path.exists():
        return {}
    try:
        earlier = formats.read(path, "sounds") if path.is_file() else None
    except (OSError, formats.FormatError):
        earlier = None
    if earlier is None or earlier["folder"] != family.folder_name:
        raise SoundExportError(f"{family.relative(path)} is there already and is not the description of an earlier export of sounds, so it is not replaced: name another folder.")
    listed = {variant["file"]: variant["sha256"] for one in earlier["sounds"].values() for variant in one["variants"]}
    for name in listed:  # only what this export would have written: <family>.sounds/<name>. Anything else in a file that can be edited is not trusted with a deletion
        parts = name.split("/")
        if len(parts) != 2 or parts[0] != family.folder_name or not _WRITTEN_NAME.fullmatch(parts[1]):
            raise SoundExportError(f"{family.relative(path)} lists {name}, which is not a file of {family.folder_name}/, so it is not taken for the description of an earlier export: name another folder.")
    return listed


def _folder_ok(family: Family) -> None:
    """The folder of the sounds is not there yet or is a real folder: a file with its name would only fail when the writing begins, after other families were written."""
    if (family.where.exists() or family.where.is_symlink()) and (not family.where.is_dir() or inside.is_link(family.where)):
        raise SoundExportError(f"{family.relative(family.where)} is there already and is not a folder, so the sounds cannot be written into it: name another folder.")


def _may_write(family: Family, earlier: "dict[str, str]") -> None:
    """Refuses to write over a file that an earlier export did not write or that has been changed since, before anything is written.

    A file that is already what this export would write is taken as ours: a run that was stopped after the sounds and before their description leaves exactly that.
    """
    for one in family.files:
        path = one["path"]
        if not path.exists() and not path.is_symlink():
            continue
        listed = earlier.get(f"{family.folder_name}/{path.name}")
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            same = digest is not None and digest in (listed, hashlib.sha256(one["bytes"]).hexdigest())
        except OSError:
            same = False
        if not same:
            raise SoundExportError(f"{family.relative(path)} is there already and is not a sound of an earlier export (or was changed since), so it is not replaced: name another folder.")


def _same(a: Path, b: Path) -> bool:
    """Whether two paths are one file on the disk, whatever names they are written with."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _stale(family: Family, earlier: "dict[str, str]") -> "list[Path]":
    """The files an earlier export wrote and this one does not: removed, if they are still what was written."""
    now = {family.relative(one["path"]).casefold() for one in family.files}
    gone = []
    for name, digest in earlier.items():
        path = _target(family.project, family.json_path.parent / name)
        if family.relative(path).casefold() in now or not path.is_file() or any(_same(path, one["path"]) for one in family.files):
            continue
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                gone.append(path)
        except OSError:
            continue
    return gone


def make(project: Path, folder: Path, groups: "list[tuple[str, list[dict]]]", wanted: dict, home: "str | Path | None" = None) -> "list[dict]":
    """Everything the export of the sounds of these families writes, made and checked, and nothing written.

    groups are (the name of the family as a file, its entries of the registry). Each answer is {"family", "json_path", "content" (the bytes of the description), "files":
    [(path, bytes)], "stale": [paths to remove], "summary": what the answer of the export tells of it}. SoundExportError if the sounds cannot be exported (and Unavailable
    if there is no audio environment). Where the files would go is looked at first, before the environment: a link or a junction in place of <family>.sounds, or on the way to it, is refused
    even without the environment, and nothing is written. What is in the folder is looked at once the environment is known to be there; a file in the way is found once the sounds are made
    (it may be what this export would write), and still before anything is written.
    """
    families = [Family(project, folder, name, entries, wanted) for name, entries in groups]
    families = [family for family in families if family.files]
    if not families:
        return []
    if audio.in_use(home) is None:
        raise Unavailable("there is no environment for sounds on this machine, so the sounds are not exported: run audio setup (it says what it would install), or audio use --python PATH, and export again.")
    for family in families:
        _folder_ok(family)
    earlier = {family.name: _ours(family) for family in families}
    work = Path(tempfile.mkdtemp(prefix="keepcool-export-")).resolve()
    try:
        every = [one for family in families for one in family.files]
        for index, one in enumerate(every):
            one["index"] = f"s{index:04d}"
        try:
            answer = audio.export_sounds([{"name": one["index"], "file": str(one["source"])} for one in every], work, wanted, home=home)
        except audio.AudioError as error:
            raise SoundExportError(str(error)) from None
        results = {result["name"]: result for result in answer["results"]}
        bad = [f'"{one["entry"]["subject"]}" ({one["entry"]["id"]}): {results[one["index"]].get("problem", "no answer")}' for one in every if not results.get(one["index"], {}).get("ok")]
        if bad:
            raise SoundExportError("the sounds cannot be exported, and nothing was written: " + "; ".join(bad))
        for one in every:
            made = results[one["index"]]
            written = Path(made["out_file"])
            if written.parent.resolve() != work or not written.is_file():
                raise SoundExportError("the audio program said it wrote a file that is not there")
            one["result"], one["bytes"] = made, written.read_bytes()
    finally:
        for left in work.glob("*"):
            left.unlink()
        work.rmdir()
    for family in families:
        _may_write(family, earlier[family.name])
    return [_made(family, earlier[family.name]) for family in families]


def _voice_fields(about: dict, measures: Any) -> dict:
    """What the description of a voice has besides what every sound has: {"voice": {"description", "text", "language"?}, "pitch": {...}}; nothing for a sound that is no voice.

    The pitch is the one measured when the round's page was opened, on the sound as it was made (a change of loudness or of the format does not move it): the
    median and the 10th and 90th percentile of the fundamental in Hz, the spread between them in semitones, and the voiced fraction. It is left out if the
    sound was never measured (a round whose page was never opened); the voice is not. Each is there whenever the entry has it. A project reads them to use the sample as the reference of its own voice service."""
    if about.get("genre") != "voice":
        return {}
    voice = about.get("voice")
    found: dict = {"voice": {name: voice[name] for name in formats.STORED_VOICE if name in voice}} if isinstance(voice, dict) else {}  # a voice approved before it was kept has a pitch and no description
    pitch = measures.get("pitch") if isinstance(measures, dict) else None
    if isinstance(pitch, dict):
        spread = pitch.get("spread_semitones")
        if spread is None:
            spread = formats.pitch_spread(pitch.get("p10_hz"), pitch.get("p90_hz"))
        found["pitch"] = {"median_hz": pitch.get("median_hz"), "p10_hz": pitch.get("p10_hz"), "p90_hz": pitch.get("p90_hz"), "spread_semitones": spread, "voiced_fraction": pitch.get("voiced")}
    return found


def _made(family: Family, earlier: "dict[str, str]") -> dict:
    sounds: dict = {}
    limited = []
    for entry, listed in family.subjects:
        variants = []
        for one in listed:
            result, member = one["result"], one["member"]
            about = entry.get("sound", {}) if isinstance(entry.get("sound"), dict) else {}
            provenance = member.get("provenance") if "series" in entry["files"] else about.get("provenance")
            loop = about.get("loop") is True
            measures = member.get("measures") if "series" in entry["files"] else about.get("measures")
            notes = list(result["notes"])
            if loop and result["format"] == "mp3":
                notes.append("a loop in MP3 has a little silence at both ends, so it will not repeat without a gap: use ogg or wav for loops")
            variants.append(
                {
                    "file": f"{family.folder_name}/{one['path'].name}",
                    "sha256": hashlib.sha256(one["bytes"]).hexdigest(),
                    "format": result["format"],
                    "duration_s": result["duration_s"],
                    "sample_rate": result["sample_rate"],
                    "channels": result["channels"],
                    "loop": loop,
                    "genre": about.get("genre"),
                    **({"class": about["class"]} if formats.class_problem(about.get("class")) is None else {}),
                    "loudness": {"method": result["method"], "level": result["level"], "target": result["target"], "limited": result["limited"]},
                    "true_peak_dbfs": result["true_peak_dbfs"],
                    "gain_db": result["gain_db"],
                    "seed": provenance["seed"] if isinstance(provenance, dict) and type(provenance.get("seed")) is int else None,
                    "provenance": provenance if isinstance(provenance, dict) else None,
                    "notes": notes,
                    **_voice_fields(about, measures),
                }
            )
            if result["limited"]:
                limited.append({"subject": entry["subject"], "file": variants[-1]["file"], "target": result["target"], "reached": result["level"], "true_peak_dbfs": result["true_peak_dbfs"]})
        sounds[entry["subject"]] = {"series": "series" in entry["files"], "variants": variants}
    wanted = family.wanted
    encoding: dict = {"format": wanted["format"]}
    if wanted["format"] == "wav":
        encoding["bits"] = wanted["bits"]
    for name, value in (("channels", {1: "mono", 2: "stereo"}.get(wanted["channels"])), ("sample_rate", wanted["rate"]), ("target_lufs", wanted["target_lufs"])):
        if value is not None:
            encoding[name] = value
    if wanted["target_lufs"] is not None:
        encoding["true_peak_ceiling_db"] = wanted["true_peak_ceiling_db"]
    document = {"family": family.family, "folder": family.folder_name, "encoding": encoding, "sounds": sounds}
    try:
        content = formats._content(family.json_path, "sounds", document)  # checks the document too
    except formats.FormatError as error:
        raise SoundExportError(str(error)) from None
    stale = _stale(family, earlier)
    summary = {
        "family": family.family,
        "data": family.relative(family.json_path),
        "folder": family.relative(family.where),
        "subjects": list(sounds),
        "files": [family.relative(one["path"]) for entry, listed in family.subjects for one in listed],
        **({"limited": limited} if limited else {}),
        **({"removed": [family.relative(path) for path in stale]} if stale else {}),
    }
    return {"family": family.family, "json_path": family.json_path, "content": content, "files": [(one["path"], one["bytes"]) for entry, listed in family.subjects for one in listed], "stale": stale, "summary": summary}
