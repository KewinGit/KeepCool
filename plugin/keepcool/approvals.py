"""What happens to approved pictures: they are kept in the project, listed, and carried into the product.

When a person approves an item in a round (keepcool/votes/<round>.json), store() copies what the item is made of
out of the round, which is not in git and may be cleaned away, into keepcool/approved/<family>/<id>/ (or where
"folders": {"approved": "..."} of keepcool.json says, inside the project), and writes it down in
keepcool/registry.json, the list of the approved pictures that goes into git. An entry of it is:

    {"id": "potions/red-potion", "family": "potions", "subject": "red potion", "type": "image",
     "round": "potions-02", "item": "red-potion-1",
     "files": {"file": "keepcool/approved/potions/red-potion/item.png", "large": ".../large.png"},
     "origin": {...}, "approved": "2026-01-31T09:30:00Z", "product": null}

An animation has "frames", a list of {"file", "ms"}, in place of "file".

A series of sounds (the recipe says "series": N) is approved together, as one entry whose "files" has a "series" in place of "file": a list of {"item", "file"}, one for
each sound, kept in a folder of their own. The entry also says "series" (N), "items" (the ids of the sounds in the round, in its order), and "replaces", the ids of the
entries of the same subject that this series took the place of, if there were any. A series is whole: it replaces the earlier series of its subject entirely, never
sound by sound, and those entries and their files stay where they are, since nothing is ever deleted here. A registry that has such an entry is version 2 (and 3 if the entries
say what their sounds are, see below); one with pictures only is still version 1.
Fewer than N approved sounds are kept as the series they are, and the answer of store() says so under "short"; more than N is refused, with a problem for the subject. "large" is a second, larger picture of
the item, the one it was before it was reduced, which a round may name in its round.json. The id is the name of
the family and the name of the item, with -2, -3 added to the item when that id is taken: a subject may have more
than one approved picture, and nothing is ever un-approved by itself.

An entry is recognised by its round and its item, so that store() can be run again for the same round: it adds
nothing and loses nothing. The files are copied into a folder of their own first and the folder is moved into
place whole, then the registry is written in one move, so that a crash leaves nothing or the whole entry. What a
crash did leave (a folder with the files and no entry) is taken over by the next run when it holds exactly the
same files, and left alone, whatever it holds, when it does not: files that are there are never written over.
Whoever writes the registry holds a lock on it, so that two at once lose nothing.

The hook is a command of the project, named by "hook" in keepcool.json, that puts an approved picture where the
product wants it. carry() runs it once for each entry that is named, and only if a person approved that very
line (see trust.py). The command may use {file} (the approved file, or the folder of the frames), {large} (empty
if there is none), {id}, {subject}, {family} and {out}, an empty folder where it may write product.json:

    {"paths": ["where/it/went.png", ...]}

The paths are from the project and must be inside it and exist. Without product.json the entry says only that it
was carried. The entry then has "product": {"at": ..., "paths": [...]}; carried again, the new product replaces
the old one, which goes to "earlier". A hook that fails, or says what cannot be believed, changes nothing of its
entry, and the other entries go on.

An animation may also keep its parts file (files.parts, copied from the round: the export reads the points named "origin"
from it) and the "loop" and "signals" its item carried from the project's sources.json; see export.py for what they mean.
An approved sound (an entry of type "audio") keeps what its round said of it, under "sound": {"genre", "class", "loop", "voice", "measures", "provenance"}: the genre, the class and the loop
from the item's "sound", for a voice its "voice" (the description, the text and the language it was asked for), the measures of listening/listening.json of the round (only if they were made from this very file), the provenance of the item. In a series
the entry's "sound" has the genre and the loop, and each member of "files": "series" has its own "measures" and "provenance". An entry with a "sound" makes the
registry version 3; see formats.py.
If keepcool.json says "export": {"on_approval": true, ...}, store() exports the families it stored animations or sounds of.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import formats, inside, locks, rounds, trust

#: A product.json larger than this is not read.
_LONGEST_PRODUCT = 1_000_000

#: The folder a picture is copied into before it is moved to its place: this prefix and this ending, in the folder of its family.
_STAGE = ".kc-"
_STAGE_END = ".tmp"


class ApprovalError(ValueError):
    """Something is not as it should be for what was asked. The message says what to change."""


class NotApproved(ApprovalError):
    """The hook of the project has not been approved by a person on this machine."""


class _Problem(ValueError):
    """What is wrong with one item or one entry, told in the answer while the others go on."""


# Where things are


def _project(project: "str | Path") -> Path:
    try:
        path = Path(project).resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise ApprovalError(f"{project}: there is no such folder.")


def _config(project: Path) -> dict:
    path = project / "keepcool" / "keepcool.json"
    return formats.read(path, "config") if path.is_file() else {}


def _registry_path(project: Path) -> Path:
    return project / "keepcool" / "registry.json"


def _load(project: Path) -> dict:
    """The registry, as the file has it; with no file, an empty one."""
    path = _registry_path(project)
    return formats.read(path, "registry") if path.is_file() else {"approved": []}


def _approved_folder(project: Path, config: dict) -> Path:
    """keepcool/approved, or where "folders" says: a folder inside the project, with no link on the way, that is not for something else."""
    where = config.get("folders", {}).get("approved", "keepcool/approved")

    def refused(why: str) -> ApprovalError:
        return ApprovalError(f'"folders" in keepcool.json says {where!r} for the approved pictures: {why}.')

    if not isinstance(where, str) or not formats.is_project_path(where):
        raise refused("it must be a relative path to a folder inside the project")
    parts = [part for part in where.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts:
        raise refused("it must not be the whole project")
    try:
        folder = inside.place(project, project / Path(*parts)).resolve()
    except inside.Outside as error:
        raise refused(str(error).rstrip(".")) from None
    here = [part.casefold() for part in folder.relative_to(project).parts]
    if here == ["keepcool"]:  # a family called "rounds" would go among the rounds
        raise refused("keepcool itself is not where pictures are kept: name a folder of their own in it")
    for kept_apart in ("rounds", "votes"):
        if here[:2] == ["keepcool", kept_apart]:
            raise refused(f"keepcool/{kept_apart} is not where pictures are kept")
    return folder


def _file_in(project: Path, name: Any) -> Path:
    """A path written in the registry, as a file of the project; _Problem if it does not stay in it or is not there."""
    if not formats.is_project_path(name):
        raise _Problem(f"{name!r}: not a path inside the project")
    path = (project / name.replace("\\", "/")).resolve()
    if not path.is_relative_to(project):
        raise _Problem(f"{name}: not inside the project")
    if not path.exists():
        raise _Problem(f"{name}: it is not there")
    return path


# Keeping what was approved


def store(project: "str | Path", round_name: str) -> dict:
    """Keeps the items approved in a voted round and says what was done.

    The answer is {"round", "stored": [ids], "kept": [ids that were stored before], "problems": [{"item", "problem"}]}, and
    "earlier" if something stored now is of a subject that had approved pictures already: {new id: [ids that stay]}.
    An item that cannot be kept (a file gone, a path that leaves the round) is told in "problems" and the others go
    on. ApprovalError if the round cannot be kept at all: it was not voted, or it has been cleaned away.
    """
    project = _project(project)
    if not isinstance(round_name, str) or not round_name or rounds.slug(round_name) != round_name:
        raise ApprovalError(f"{round_name!r} is not the name of a round.")
    config = _config(project)
    root = _approved_folder(project, config)
    voted = project / "keepcool" / "votes" / f"{round_name}.json"
    if not voted.is_file():
        raise ApprovalError(f'the round "{round_name}" has not been voted, so nothing in it is approved.')
    asked = [item for item in formats.read(voted, "votes")["items"] if item.get("approved") is True]
    answer: dict = {"round": round_name, "stored": [], "kept": [], "problems": []}
    if not asked:
        return answer
    folder = project / "keepcool" / "rounds" / round_name
    if not (folder / "round.json").is_file():
        raise ApprovalError(f'the round "{round_name}" has been cleaned away, and the pictures approved in it with it: they cannot be kept any more.')
    document = rounds.read(folder)
    if document["round"] != round_name:
        raise ApprovalError(f'{folder / "round.json"} is the round "{document["round"]}", not "{round_name}".')
    registry = inside.place(project, _registry_path(project))
    registry.parent.mkdir(parents=True, exist_ok=True)
    with locks.alone(registry):
        _clear_stages(project, root)
        found = _load(project)
        done = {pair: entry["id"] for entry in found["approved"] for pair in members_of(entry)}
        taken = {entry["id"] for entry in found["approved"]}
        planned: "list[tuple[dict, dict]]" = []
        series, loose = _series_of(document, asked)
        crowded = _crowded_voices(document, loose)
        for vote in loose:
            identifier = vote.get("id")
            if (round_name, identifier) in done:
                answer["kept"].append(done[(round_name, identifier)])
                continue
            if identifier in crowded:
                answer["problems"].append({"item": str(identifier), "problem": f'a voice is one of the alternatives of its subject, and {crowded[identifier]} of this round are approved: none of them is kept, because nothing says which one is meant. Approve one candidate for each subject, or make the recipe a series'})
                continue
            try:
                planned.append((vote, _plan(project, folder.resolve(), document, vote)))
            except _Problem as problem:
                answer["problems"].append({"item": str(identifier), "problem": str(problem)})
        for subject, (size, votes_of) in series.items():
            members = [str(vote.get("id")) for vote in votes_of]
            if all((round_name, member) in done for member in members):
                answer["kept"].append(done[(round_name, members[0])])
                continue
            try:
                plan = _plan_series(project, folder.resolve(), document, subject, size, votes_of, _completed(project, found, document, subject))
                planned.append((votes_of[0], plan))
                if len(plan["items"]) < size:  # more than asked is a problem, not a shortfall
                    answer.setdefault("short", {})[subject] = {"asked": size, "approved": len(plan["items"])}
            except _Problem as problem:
                answer["problems"].append({"item": subject, "problem": str(problem)})
        created: "list[Path]" = []
        stage: "Path | None" = None
        new: "list[dict]" = []
        try:
            for vote, plan in planned:
                family = rounds.slug(document["family"]) or "family"
                target, entry_id = _free_place(root, family, plan, taken)
                if plan["adopt"] is None:  # otherwise the folder is there already, with exactly these files
                    stage = inside.place(project, root / family / f"{_STAGE}{secrets.token_hex(6)}{_STAGE_END}")
                    for source, name in plan["copies"]:
                        _copy_file(source, stage / name)
                    _publish(stage, target)
                    created.append(target)
                    stage = None
                made = _entry(project, target, entry_id, document, vote, plan)
                if "series" in plan["files"]:  # a series takes the place of the one before it, whole: none of its sounds stays beside the new ones
                    gone = {old for entry in [*found["approved"], *new] for old in entry.get("replaces", [])}
                    before = [old["id"] for old in found["approved"] if "series" in old["files"] and (old["family"], old["subject"]) == (made["family"], made["subject"]) and old["id"] not in gone]
                    if before:
                        made["replaces"] = before
                new.append(made)
            if new:
                formats.write(registry, "registry", {**found, "approved": [*found["approved"], *new]})
        except BaseException:
            for leftover in (*(path for path in [stage] if path), *created):
                _forget(leftover)
            raise
    answer["stored"] = [entry["id"] for entry in new]
    replaced = {entry["id"]: entry["replaces"] for entry in new if entry.get("replaces")}
    if replaced:
        answer["replaced"] = replaced
    _export_on_approval(project, config, new, answer)
    earlier = {entry["id"]: [old["id"] for old in found["approved"] if (old["family"], old["subject"]) == (entry["family"], entry["subject"])] for entry in new}
    if any(earlier.values()):
        answer["earlier"] = {name: ids for name, ids in earlier.items() if ids}
    return answer


def _crowded_voices(document: dict, votes_of: "list[dict]") -> "dict[str, str]":
    """The candidates of a voice that are approved together with another candidate of the same subject: {id: the ids of all of them, as text}.

    The candidates of a voice are alternatives of one voice, which a project uses as the reference of its own voice service. The page lets one be approved for each
    subject, so several arriving together is not what a person chose (an answer written by hand, say), and KeepCool does not pick one for them: none is kept, and each
    is told. A series of voices (the recipe says "series") is the way to approve several, and is not looked at here."""
    by_subject: "dict[str, list[str]]" = {}
    items = {item.get("id"): item for item in document["items"]}
    for vote in votes_of:
        item = items.get(vote.get("id"), {})
        said = item.get("sound") if isinstance(item.get("sound"), dict) else {}
        if item.get("type") == "audio" and said.get("genre") == "voice" and isinstance(item.get("subject"), str):
            by_subject.setdefault(item["subject"].strip().casefold(), []).append(str(vote.get("id")))
    return {name: ", ".join(f'"{each}"' for each in names) for names in by_subject.values() if len(names) > 1 for name in names}


def _series_of(document: dict, asked: "list[dict]") -> "tuple[dict[str, tuple[int, list[dict]]], list[dict]]":
    """Splits the approved items into the series of sounds (by subject: its size and the votes, in the order of the round) and the rest.

    An item is a member of a series when it is a sound whose round item says "series" is a whole number of at least 2.
    """
    items = {item.get("id"): item for item in document["items"]}
    series: "dict[str, tuple[int, list[dict]]]" = {}
    loose = []
    for vote in asked:
        item = items.get(vote.get("id"), {})
        size = item.get("sound", {}).get("series") if isinstance(item.get("sound"), dict) else None
        if item.get("type") == "audio" and type(size) is int and size >= 2 and isinstance(item.get("subject"), str):
            series.setdefault(item["subject"], (size, []))[1].append(vote)
        else:
            loose.append(vote)
    order = {item.get("id"): place for place, item in enumerate(document["items"])}
    for _, votes_of in series.values():
        votes_of.sort(key=lambda vote: order[vote["id"]])
    return series, loose


def members_of(entry: dict) -> "list[tuple[str, str]]":
    """The (round, item) pairs that an entry of the registry keeps: its item, or every sound of a series (a member says its own round if it came from another)."""
    if "series" not in entry["files"]:
        return [(entry["round"], entry["item"])]
    return [(member.get("round", entry["round"]), member["item"]) for member in entry["files"]["series"]]


def _completed(project: Path, found: dict, document: dict, subject: str) -> "dict | None":
    """The series that a correction round completes: the current one of this subject, if the round that is corrected is where some of its sounds came from.

    A round made by generate correct holds only the sounds that were almost right, so what is approved in it is the rest of the series of the round it corrects, and
    not a series of its own. Any other round makes a series that takes the place of the current one whole.
    """
    corrected = document.get("corrects")
    if not corrected:
        return None
    family = document["family"] if document["family"].strip() else "family"
    gone = {old for entry in found["approved"] for old in entry.get("replaces", [])}
    for entry in reversed(found["approved"]):
        if "series" in entry["files"] and (entry["family"], entry["subject"]) == (family, subject) and entry["id"] not in gone:
            return entry if any(round_name == corrected for round_name, _ in members_of(entry)) else None
    return None


def series_so_far(project: "str | Path", document: dict) -> "dict[str, int]":
    """For the page of a correction round: how many sounds of each series are already approved, in the round that it corrects, and so count towards the N."""
    try:
        found = _load(_project(project))
    except (ApprovalError, OSError, formats.FormatError):
        return {}
    counts: "dict[str, int]" = {}
    for item in document["items"]:
        subject = item.get("subject")
        if isinstance(subject, str) and subject not in counts and isinstance(item.get("sound"), dict) and type(item["sound"].get("series")) is int:
            current = _completed(Path(project), found, document, subject)
            if current:
                counts[subject] = len(current["files"]["series"])
    return counts


def _plan_series(project: Path, folder: Path, document: dict, subject: str, size: int, votes_of: "list[dict]", completing: "dict | None" = None) -> dict:
    """What an approved series is made of: the files of its members, in a folder of their own, and what is told of it. Every member must be keepable.

    completing is the series of the round that is corrected: its sounds stay in the new series (copied from where they are kept), and the sounds approved now
    join them, up to the size. The new series replaces that one, as every new series replaces the one before it, whole.
    """
    copies: "list[tuple[Path, str]]" = []
    members = []
    now = {str(vote.get("id")) for vote in votes_of}
    for old in (completing["files"]["series"] if completing else []):
        if old["item"] in now:  # approved again now: the new one is the one kept
            continue
        source = _file_in(project, old["file"])
        name = f"series/{len(members) + 1:03d}-{old['item']}{source.suffix.lower()}"
        copies.append((source, name))
        members.append({"item": old["item"], "file": name, "round": old.get("round", completing["round"]), **{key: old[key] for key in ("origin", "measures", "provenance") if key in old}})
    if len(members) + len(votes_of) > size:
        raise _Problem(f"a series of {size} was asked for and {len(members) + len(votes_of)} sounds would be approved ({len(members)} earlier): approve {size - len(members)} at the most")
    first: "dict | None" = None
    for vote in votes_of:
        one = _plan(project, folder, document, vote)
        first = first or one
        if "file" not in one["files"]:
            raise _Problem(f'"{one["id"]}" is not a sound with a file')
        source = one["copies"][0][0]
        name = f"series/{len(members) + 1:03d}-{one['id']}{source.suffix.lower()}"
        copies.append((source, name))
        members.append({"item": one["id"], "file": name, **({"origin": one["origin"]} if one["origin"] else {}), **{key: one["sound"][key] for key in ("measures", "provenance") if key in one.get("sound", {})}})
    assert first is not None
    shared = {key: first["sound"][key] for key in ("genre", "class", "loop", "voice") if key in first.get("sound", {})}  # what the sounds of one subject have in common; each member has its own measures and provenance
    return {"id": rounds.slug(subject) or "series", "item": first["item"], "items": [member["item"] for member in members], "copies": copies, "files": {"series": members}, "origin": None, "series": size, "adopt": None, **({"sound": shared} if shared else {})}


def _export_on_approval(project: Path, config: dict, new: "list[dict]", answer: dict) -> None:
    """If the project asked for it ("export": {"on_approval": true}), exports the families whose animations were just stored.

    What happens is told in the answer, under "export" or "export_problem": the pictures are kept whatever the export says.
    """
    wanted = config.get("export", {})
    families = list(dict.fromkeys(entry["family"] for entry in new if "frames" in entry["files"] or entry["type"] == "audio"))
    if not wanted.get("on_approval") or not families:
        return
    from . import export  # here, not at the top: the export reads this module's registry

    try:
        answer["export"] = export.run(project, families=families)
    except (OSError, ValueError) as error:  # ExportError, FormatError, PictureError, ApprovalError
        answer["export_problem"] = _one_line(str(error))


def _plan(project: Path, folder: Path, document: dict, vote: dict) -> dict:
    """What an approved item is made of: the files to copy, where each goes in the entry's folder, and what is told of the item."""
    identifier = vote.get("id")
    if not isinstance(identifier, str) or not identifier or rounds.slug(identifier) != identifier:
        raise _Problem(f"{identifier!r} is not a name fit for a folder")
    item = next((item for item in document["items"] if item.get("id") == identifier), None)
    if item is None:
        raise _Problem(f'the round has no item "{identifier}"')
    for name in ("subject", "type"):
        if not isinstance(item.get(name), str) or not item[name].strip():
            raise _Problem(f'the item has no "{name}" as a text')
    copies: "list[tuple[Path, str]]" = []
    files: dict = {}
    frames = item.get("frames")
    if isinstance(frames, list) and frames:
        files["frames"] = []
        for position, frame in enumerate(frames):
            source = _in_round(folder, frame.get("file") if isinstance(frame, dict) else None, image=True)
            name = f"frames/{position:03d}{source.suffix.lower()}"
            copies.append((source, name))
            files["frames"].append({"file": name, "ms": frame.get("ms", rounds.DEFAULT_MS)})
    elif item.get("file") is not None:
        source = _in_round(folder, item["file"])
        copies.append((source, f"item{source.suffix.lower()}"))
        files["file"] = copies[-1][1]
    else:
        raise _Problem("the item has no file")
    if item.get("large") is not None:
        source = _in_round(folder, item["large"], image=True)
        copies.append((source, f"large{source.suffix.lower()}"))
        files["large"] = copies[-1][1]
    if item.get("parts") is not None:
        if "frames" not in files:
            raise _Problem('"parts" goes with an animation, and this item is not one')
        source = _in_round(folder, item["parts"], suffix=".json")
        copies.append((source, "parts.json"))
        files["parts"] = "parts.json"
    problems = formats.animation_fields_problems(item, len(files["frames"]) if "frames" in files else None)
    if problems:
        raise _Problem("; ".join(problems))
    origin = vote.get("origin") if isinstance(vote.get("origin"), dict) else item.get("origin")
    plan = {"id": identifier, "item": item, "copies": copies, "files": files, "origin": origin, "adopt": None}
    if item["type"] == "audio" and "file" in files:
        plan["sound"] = _sound_of(folder, item, copies[0][0])
    return plan


def _sound_of(folder: Path, item: dict, source: Path) -> dict:
    """What the round says of a sound that is approved: its genre, its class, whether it is a loop, its measures and where it came from (its provenance).

    The genre, the class and the loop are what the item says of itself ("sound" in round.json); the provenance is the one the item carries. The measures are the ones the page of
    the round made when it was opened (listening/listening.json, see soundpage.py), and only if they are of this very file: a sound that was changed since is not
    given the numbers of the one before. A round that was never opened, or opened with no audio environment, has none, and then the entry says no measures.
    """
    said = item.get("sound") if isinstance(item.get("sound"), dict) else {}
    sound: dict = {}
    if said.get("genre") in formats.GENRES:
        sound["genre"] = said["genre"]
    if formats.class_problem(said.get("class")) is None:
        sound["class"] = said["class"]
    sound["loop"] = said.get("loop") is True
    voice = _voice_of(said)
    if voice:
        sound["voice"] = voice
    measures = _measured_in_round(folder, item["id"], source)
    if measures:
        sound["measures"] = measures
    if isinstance(item.get("provenance"), dict):
        sound["provenance"] = item["provenance"]
    return sound


def _voice_of(said: dict) -> dict:
    """What an approved voice keeps of how it was asked for: the description, the text and the language, as the item says them; nothing for a sound that is no voice.

    The band, the number of candidates and the rest of what a recipe says of a voice are about the round that made it, not about the voice that was chosen."""
    voice = said.get("voice") if said.get("genre") == "voice" else None
    kept = {name: voice[name] for name in formats.STORED_VOICE if isinstance(voice, dict) and name in voice}
    return kept if not formats.stored_voice_problems(kept, "voice") else {}


def _measured_in_round(folder: Path, identifier: str, source: Path) -> dict:
    """The measures that listening/listening.json of the round has for this sound, if they were made from this file; else nothing."""
    try:
        made = formats.read(folder / "listening" / "listening.json", "listening")["items"].get(identifier)
        if not isinstance(made, dict) or made.get("sha256") != hashlib.sha256(source.read_bytes()).hexdigest() or not isinstance(made.get("measures"), dict):
            return {}
    except (OSError, formats.FormatError, AttributeError):
        return {}
    kept = {name: made["measures"][name] for name in formats.STORED_MEASURES if name in made["measures"]}
    pitch = kept.get("pitch")
    if isinstance(pitch, dict) and "spread_semitones" not in pitch:  # measures made before the spread was kept
        spread = formats.pitch_spread(pitch.get("p10_hz"), pitch.get("p90_hz"))
        if spread is not None:
            kept["pitch"] = {**pitch, "spread_semitones": spread}
    return kept if not formats.stored_measures_problems(kept, "measures") else {}


def _in_round(folder: Path, name: Any, image: bool = False, suffix: "str | None" = None) -> Path:
    """A file that round.json names: it must be in the folder of the round, links followed, and be there.

    suffix, if given, is the one kind of file wanted (the parts file is ".json", which a picture or a sound is not).
    """
    if not isinstance(name, str) or not name.strip() or "\0" in name or ":" in name or name.startswith(("/", "\\")):
        raise _Problem(f"{name!r}: not a relative path inside the folder of the round")
    path = (folder / name.replace("\\", "/")).resolve()
    if not path.is_relative_to(folder):
        raise _Problem(f"{name}: outside the folder of the round")
    kind = rounds.FILES.get(path.suffix.lower())
    if suffix is not None:
        if path.suffix.lower() != suffix:
            raise _Problem(f"{name}: not a {suffix} file")
    elif kind is None or (image and kind[1] != "image"):
        raise _Problem(f"{name}: not a kind of file kept here ({', '.join(sorted(rounds.FILES))})")
    if not path.is_file():
        raise _Problem(f"{name}: this file is gone from the round")
    return path


def _free_place(root: Path, family: str, plan: dict, taken: "set[str]") -> "tuple[Path, str]":
    """The folder and the id for an item: the first name that no entry has and whose folder is free, or is the same files already."""
    number = 1
    while True:
        name = plan["id"] if number == 1 else f"{plan['id']}-{number}"
        number += 1
        entry_id = f"{family}/{name}"
        target = root / family / name
        if entry_id in taken:
            continue
        if not target.exists() and not target.is_symlink():
            taken.add(entry_id)
            return target, entry_id
        if _holds_exactly(target, plan["copies"]):
            plan["adopt"] = target
            taken.add(entry_id)
            return target, entry_id


def _holds_exactly(folder: Path, copies: "list[tuple[Path, str]]") -> bool:
    """Whether a folder that is there already has these files, byte for byte, and nothing else."""
    if inside.is_link(folder) or not folder.is_dir():
        return False
    try:
        there = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if not path.is_dir() or path.is_symlink()}
        if there != {name for _, name in copies}:
            return False
        return all(not (folder / name).is_symlink() and (folder / name).read_bytes() == source.read_bytes() for source, name in copies)
    except OSError:
        return False


def _entry(project: Path, target: Path, entry_id: str, document: dict, vote: dict, plan: dict) -> dict:
    """The entry of the registry for an item that has been put in its folder."""
    where = target.relative_to(project).as_posix()
    files: dict = {}
    for name, value in plan["files"].items():
        files[name] = [{**frame, "file": f"{where}/{frame['file']}"} for frame in value] if name in ("frames", "series") else f"{where}/{value}"
    item = plan["item"]
    entry = {"id": entry_id, "family": document["family"] if document["family"].strip() else "family", "subject": item["subject"], "type": item["type"], "round": document["round"], "item": plan["items"][0] if "series" in files else plan["id"], "files": files}
    if "series" in files:  # approved together: the entry says how many were asked for and which items they are
        entry["series"] = plan["series"]
        entry["items"] = plan["items"]
    if plan.get("sound"):  # what a sound is, for the export; in a series each member has its own measures and provenance
        entry["sound"] = plan["sound"]
    for name in ("loop", "signals"):  # what the project says of an animation, for the export (checked in _plan)
        if name in item:
            entry[name] = item[name]
    if plan["origin"]:
        entry["origin"] = plan["origin"]
    entry["approved"] = formats.timestamp()
    entry["product"] = None
    return entry


def _copy_file(source: Path, target: Path) -> None:
    """A copy that is on the disk when this returns, and never over a file that is there."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(source, "rb") as reading, open(target, "xb") as writing:
        while chunk := reading.read(1 << 20):
            writing.write(chunk)
        writing.flush()
        os.fsync(writing.fileno())


def _publish(stage: Path, target: Path) -> None:
    """Moves a folder that is whole to its place. Another program may hold it for a moment (a virus scanner, an indexer)."""
    formats._patiently(lambda: os.rename(stage, target))


def _forget(folder: Path) -> None:
    """Removes a folder this module made, and what is in it."""
    rounds._remove_tree(folder)


def _clear_stages(project: Path, root: Path) -> None:
    """Removes the folders that a run that was stopped left half copied. Only the ones this module names are touched, and none through a link."""
    for old in root.glob(f"*/{_STAGE}*{_STAGE_END}"):
        with contextlib.suppress(inside.Outside):
            if inside.place(project, old).is_dir():
                _forget(old)


# Listing


def listing(project: "str | Path", family: "str | None" = None, subject: "str | None" = None) -> "list[dict]":
    """The approved pictures in the order they were approved, of one family and one subject if asked.

    A family is asked for by its name or by the name of its folder; a subject by its name, in any case.
    """
    entries = _load(_project(project))["approved"]
    if family is not None:
        entries = [entry for entry in entries if family in (entry["family"], rounds.slug(entry["family"]))]
    if subject is not None:
        entries = [entry for entry in entries if entry["subject"].strip().lower() == subject.strip().lower()]
    return entries


# Carrying into the product


def carry(project: "str | Path", ids: "list[str]", allowed: "Callable[[dict], bool]") -> dict:
    """Runs the hook of the project once for each entry named and writes down where each went.

    allowed says whether a command may run (trust.allowed(project)). The answer is {"carried": [{"id", "product"}],
    "problems": [{"id", "problem"}]}. NotApproved, before anything runs, if the hook has not been approved.
    """
    project = _project(project)
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ApprovalError("say which entries to carry: the hook runs only for the ones that are named.")
    config = _config(project)
    name = config.get("hook")
    if not isinstance(name, str) or not name:
        raise ApprovalError('this project has no hook: "hook" in keepcool.json is the name of the command that carries what is approved into the product.')
    command = config.get("commands", {}).get(name)
    if command is None:
        raise ApprovalError(f'"hook" says {name!r}, which keepcool.json does not declare under "commands".')
    try:
        rounds.check_command(command)
    except rounds.RoundError as error:
        raise ApprovalError(f"the hook {name!r}: {error}") from None
    if not allowed(command):
        raise NotApproved(f'the hook {name!r} has not been approved on this machine: ask the person first (python kc.py trust ask --name {name}), then carry again.')
    inside.place(project, _registry_path(project))  # before any hook runs: what it does must be written down
    by_id = {entry["id"]: entry for entry in _load(project)["approved"]}
    answer: dict = {"carried": [], "problems": []}
    _clear_work(project)
    for identifier in ids:
        try:
            if identifier not in by_id:
                raise _Problem("no entry has this id")
            paths = _carry_one(project, command, allowed, by_id[identifier])
            try:
                # Each one at once: the next hook may fail in any way, or be stopped, and this one has run.
                product = _write_down(project, identifier, paths)
            except (OSError, ValueError) as error:
                raise _Problem(f"the hook ran, but what it did could not be written down: {error}") from None
            answer["carried"].append({"id": identifier, "product": product})
        except (OSError, ValueError, RuntimeError) as error:  # FormatError, RoundError and _Problem are ValueErrors
            answer["problems"].append({"id": identifier, "problem": str(error)})
    return answer


def _write_down(project: Path, identifier: str, paths: "list[str]") -> dict:
    """Puts what a hook made of an entry into the registry, as it is now. The product the entry has then."""
    registry = inside.place(project, _registry_path(project))
    with locks.alone(registry):
        found = _load(project)
        entry = next((entry for entry in found["approved"] if entry["id"] == identifier), None)
        if entry is None:
            raise _Problem("the entry went from the registry meanwhile")
        entry["product"] = _newer(entry.get("product"), paths)
        formats.write(registry, "registry", found)
    return entry["product"]


def _newer(old: Any, paths: "list[str]") -> dict:
    """A product made now, with the one it replaces, and the ones before it, in "earlier"."""
    product: dict = {"at": formats.timestamp(), "paths": paths}
    if isinstance(old, dict):
        product["earlier"] = [*old.get("earlier", []), {"at": old["at"], "paths": old["paths"]}]
    return product


def _carry_one(project: Path, command: dict, allowed: "Callable[[dict], bool]", entry: dict) -> "list[str]":
    """Runs the hook for one entry and returns the paths it says it wrote."""
    files = entry["files"]
    if "series" in files:
        raise _Problem("this entry is a series of sounds, kept as a whole by approve store: a hook carries one file or the frames of an animation, so a series is not carried")
    if "file" in files:
        main = _file_in(project, files["file"])
    else:
        paths = [_file_in(project, frame["file"]) for frame in files["frames"]]
        main = paths[0].parent
    large = _file_in(project, files["large"]) if "large" in files else None
    work = inside.place(project, project / "keepcool" / f".carrying-{secrets.token_hex(8)}")
    work.mkdir(parents=True)
    try:
        rounds.run_command(command, project, work, allowed, file=str(main), large=str(large or ""), id=entry["id"], subject=entry["subject"], family=entry["family"])
        return _product(project, work / "product.json")
    finally:
        _forget(work)


def _clear_work(project: Path) -> None:
    """Removes the folders of a hook that was stopped more than a day ago."""
    limit = time.time() - rounds.OLD_WORK_S
    for old in (project / "keepcool").glob(".carrying-*"):
        with contextlib.suppress(OSError):
            if old.is_dir() and not inside.is_link(old) and old.stat().st_mtime < limit:
                _forget(old)


def _product(project: Path, path: Path) -> "list[str]":
    """What the hook said it made: the paths of its product.json, each inside the project and there. None given is none made."""
    if not path.is_file():
        return []
    if path.stat().st_size > _LONGEST_PRODUCT:
        raise _Problem("product.json is too large")
    try:
        said = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError, OSError):
        raise _Problem('product.json is not JSON like {"paths": ["where/it/went.png"]}') from None
    paths = said.get("paths", []) if isinstance(said, dict) else None
    if not isinstance(paths, list) or not all(isinstance(one, str) for one in paths):
        raise _Problem('product.json must be an object with "paths", a list of texts')
    kept = []
    for one in paths:
        _file_in(project, one)
        name = "/".join(part for part in one.replace("\\", "/").split("/") if part not in ("", "."))
        if not name:
            raise _Problem(f"{one!r}: this is the project itself, not something in it")
        kept.append(name)
    return kept


# From the command line


def main(arguments: "list[str] | None" = None) -> int:
    """Keeps what a round approved, lists it, or carries it into the product, and says in JSON what happened."""
    parser = argparse.ArgumentParser(prog="python kc.py approve", description="The pictures a person approved: kept, listed, carried into the product.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (("store", "keeps the items approved in a voted round"), ("list", "says, in JSON, which pictures are approved"), ("carry", "runs the hook of the project for the entries named")):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        if action == "store":
            one.add_argument("--round", required=True, help="the name of a voted round")
        elif action == "list":
            one.add_argument("--family", help="only this family")
            one.add_argument("--subject", help="only this subject")
        else:
            which = one.add_mutually_exclusive_group(required=True)
            which.add_argument("--id", action="append", help="the id of an entry; may be repeated")
            which.add_argument("--round", help="every entry that came from this round")
            one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
    try:
        options = parser.parse_args(arguments)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    try:
        if options.action == "list":
            print(json.dumps(listing(options.project, options.family, options.subject)))
            return 0
        if options.action == "store":
            answer, word = store(options.project, options.round), "could not be kept"
        else:
            ids = options.id or [entry["id"] for entry in listing(options.project) if entry["round"] == options.round]
            if not ids:
                raise ApprovalError(f'no approved picture came from the round "{options.round}".')
            home = Path(options.home) if options.home else None
            answer, word = carry(options.project, ids, trust.allowed(_project(options.project), home)), "could not be carried"
    except (OSError, formats.FormatError, ApprovalError, rounds.RoundError) as error:
        print(f"keepcool: {_one_line(str(error))}", file=sys.stderr)
        return 1
    print(json.dumps(answer))
    if answer.get("export_problem"):
        print(f"keepcool: the approved pictures are kept, but the export did not run: {answer['export_problem']}", file=sys.stderr)
    if answer["problems"]:
        told = "; ".join(f"{problem.get('item') or problem.get('id')}: {problem['problem']}" for problem in answer["problems"])
        print(f"keepcool: {len(answer['problems'])} {word}: {_one_line(told)}", file=sys.stderr)
        return 1
    return 0


def _one_line(text: str) -> str:
    return " ".join(text.split())


if __name__ == "__main__":
    sys.exit(main())
