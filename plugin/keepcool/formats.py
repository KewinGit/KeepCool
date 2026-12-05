"""Every KeepCool data file is read and written here.

A data file is a JSON object that starts with two fields:

    {"format": "keepcool/rules", "version": 1, ...}

"format" says which kind of file it is, so a file handed to the wrong reader is refused
instead of being half understood. "version" is the version of that kind's layout: a whole
number that goes up only when an older reader would misread the file. Fields a reader does
not know are kept as they are, so adding one needs no new version.

This module checks the envelope and the top-level fields of each kind; the module that owns
a kind checks what is inside its lists. A file that cannot be read or written as asked
raises FormatError, with a message written for the person who has to fix it.

Standard library only.
"""

from __future__ import annotations

import errno
import itertools
import json
import math
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urlsplit

from . import ownchecks

PREFIX = "keepcool/"

T = TypeVar("T")

#: On Windows a file cannot be replaced while another program holds it open, as a tool polling the
#: page files does for an instant, nor read while it is being replaced: both are tried again for
#: about a second.
_REPLACE_TRIES = 20
_REPLACE_WAIT_S = 0.05

#: The one way a time is written in a data file: UTC, to the second. Two of these compare as text.
TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"


def timestamp(moment: "datetime | None" = None) -> str:
    """A time as data files carry it, like 2026-01-31T09:30:00Z. Now, if no time is given."""
    if moment is None:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("a time without a zone cannot go into a data file: pass one that knows its offset from UTC")
    return moment.astimezone(timezone.utc).strftime(TIMESTAMP)


def _is_timestamp(value: Any) -> bool:
    try:
        # Formatting it back refuses what strptime lets through, such as a month without its zero.
        return isinstance(value, str) and datetime.strptime(value, TIMESTAMP).strftime(TIMESTAMP) == value
    except ValueError:
        return False


_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,  # not isinstance: in Python True is an int
    "number": lambda v: type(v) in (int, float),
    "boolean": lambda v: type(v) is bool,
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
    "timestamp": _is_timestamp,  # after "string": a value is named by the first type that fits it
    "array or object": lambda v: isinstance(v, (list, dict)),  # last: a list or an object is named by its own type
}

_EXPECTED = {"timestamp": "a UTC time like 2026-01-31T09:30:00Z", "array or object": "an array or an object"}


class FormatError(ValueError):
    """A data file cannot be read or written as asked."""


class AlreadyThere(FileExistsError):
    """create() found something at the path itself. A parent that is a file is a NotADirectoryError instead."""


@dataclass(frozen=True)
class Kind:
    """One kind of data file: its name, its current version and its top-level fields.

    required and optional map a field to its JSON type. choices lists the values a string
    field may take. object_lists names the array fields whose elements must be objects.
    check looks at a whole document that passed the other checks and returns a problem, or
    None. upgrades maps a version to the function that turns a document of that version into
    the next one, so an old file is brought up one step at a time.
    """

    name: str
    version: int
    required: dict[str, str] = field(default_factory=dict)
    optional: dict[str, str] = field(default_factory=dict)
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)
    object_lists: tuple[str, ...] = ()
    check: Callable[[dict], "str | None"] | None = None
    upgrades: dict[int, Callable[[dict], dict]] = field(default_factory=dict)
    needs_current: "Callable[[dict], bool] | None" = None  # whether a document to write uses what only the current version has; if not, the one before is written
    version_for: "Callable[[dict], int] | None" = None  # for a kind that grew in more than one step: the oldest version that can say what a document says (it replaces needs_current)

    def written_version(self, document: dict) -> int:
        """The version a file of this kind is written in: the oldest that can say what the document says, so that a machine with an older KeepCool still reads it."""
        if self.version_for is not None:
            return self.version_for(document)
        if self.needs_current is None or self.needs_current(document):
            return self.version
        return self.version - 1

    @property
    def format(self) -> str:
        return PREFIX + self.name


ROUND_KINDS = ("explore", "choose", "verdict")


def _rules_need_two(document: dict) -> bool:
    """Version 2 of the rules is only needed by a rule that acts as a check of KeepCool itself."""
    return any(isinstance(rule, dict) and isinstance(rule.get("acts"), dict) and "keepcool" in rule["acts"] for rule in document.get("rules", []) if isinstance(document.get("rules"), list))


def _rules_version(document: dict) -> int:
    """The oldest version of the rules that can say what a document says.

    4 if a rule says which classes of sound it holds for ("classes"), else 3 if it says which kinds of item ("kinds", "genres"), else 2 if one acts
    as a check of KeepCool itself, else 1, so that a machine with an older KeepCool still reads a file that does not use what is new. A rule with "classes"
    is written in version 4 so that an older KeepCool refuses the file: it would read the rule, not know the field, and hold it for every sound.
    """
    rules = document.get("rules")
    if isinstance(rules, list) and any(isinstance(rule, dict) and "classes" in rule for rule in rules):
        return 4
    if isinstance(rules, list) and any(isinstance(rule, dict) and ("kinds" in rule or "genres" in rule) for rule in rules):
        return 3
    return 2 if _rules_need_two(document) else 1


def _checks_need_two(document: dict) -> bool:
    """Version 2 of the checks is only needed by a check that was not run."""
    return any(isinstance(entry, dict) and entry.get("state") == "not run" for entry in document.get("checks", []) if isinstance(document.get("checks"), list))

#: image: a still picture with a point and a scale. row: between pictures that exist already. command: drawn by
#: a command of the project.
SCENE_TYPES = ("image", "row", "command")
SCENE_ANCHORS = ("bottom", "center", "top-left")

#: open: waiting for the person. sent: answered, the answers are waiting to be collected.
#: collected: the answers went into the project. expired and cancelled: closed with no answer.
PAGE_STATES = ("open", "sent", "collected", "expired", "cancelled")

#: How a check of a rule went. done: the command ran and said what it found. not approved: the command has not been
#: approved on this machine, so it did not run. failed: it ran and failed, or what it wrote is not usable. missing: it
#: ended without writing checks.json. not run: a check of KeepCool itself could not be run here (the pixel art environment
#: is not set up), and the problem says why and what to do.
CHECK_STATES = ("done", "not approved", "failed", "missing", "not run")


def _local_address(document: dict) -> "str | None":
    """Pages are served on this machine only, so a page file never points anywhere else."""
    url = document["url"]
    try:
        parts = urlsplit(url)
        local = (
            parts.scheme == "http"
            and parts.hostname in ("127.0.0.1", "localhost")
            and parts.username is None
            and parts.password is None
            and (parts.port is None or parts.port > 0)  # reading the port refuses one that is not a number
            and not any(character <= " " for character in url)
        )
    except ValueError:
        local = False
    return None if local else f'field "url" must be a plain http address on 127.0.0.1 or localhost, found {json.dumps(url)}'


#: The states a rule goes through, the places it may hold, the ways it acts and where it comes from.
RULE_STATES = ("proposed", "active", "rejected", "retired")
RULE_LEVELS = ("project", "style", "family", "subject")
RULE_ACTS = ("prompt", "check", "guidance")
RULE_ORIGINS = ("rejects", "note", "guide", "starter", "history")

#: The kinds of item a rule may hold for (the types of the items of a round, see rounds.py), and the kinds that a rule with no "kinds" holds for.
RULE_KINDS = ("image", "animation", "audio")
PICTURE_KINDS = ("image", "animation")
#: The genres of a sound, which a rule that holds for sounds may be limited to.
RULE_GENRES = ("music", "effect", "voice", "ambience")

#: The class of a sound is a name the project chooses ("impact", "ui", "stinger"): a short name of letters, digits, "-" and "_", as the names of the parts of
#: an animation are. A rule that holds for sounds may be limited to some classes ("classes").
_CLASS_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")

#: The languages the texts of the starter rules, and the readable file of the rules, come in.
LANGUAGES = ("en", "it")

_RULE_ID = re.compile(r"r-[0-9]{3,}\Z")  # \Z and not $: $ would let a trailing newline through


def _show(value: Any) -> str:
    """A value as it stands in a message: JSON where it has a JSON form."""
    try:
        return json.dumps(value, ensure_ascii=False, default=repr)
    except (ValueError, RecursionError):
        return repr(value)


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def scope_problems(scope: Any) -> list[str]:
    """What is wrong with the scope of a rule, which says where it holds: the project, a style, a family or a subject."""
    if not isinstance(scope, dict):
        return [f'field "scope" must be an object, found {_spell(scope)}']
    level = scope.get("level")
    if level not in RULE_LEVELS:
        return [f'field "scope" needs a "level", one of: {", ".join(RULE_LEVELS)}; found {_show(level)}']
    problems = []
    if level == "project":
        if "name" in scope:
            problems.append('field "scope" of the whole project has no "name"')
    elif not _has_text(scope.get("name")):
        problems.append(f'field "scope" needs a "name", the name of the {level}')
    if level == "subject" and "family" in scope and not _has_text(scope["family"]):
        problems.append('field "scope" has a "family" that is not a name')
    return problems


def acts_problems(acts: Any) -> list[str]:
    """What is wrong with the way a rule acts: on the prompt, as a check (by a command of the project, or by one of KeepCool's own) or as guidance."""
    if not isinstance(acts, dict):
        return [f'field "acts" must be an object, found {_spell(acts)}']
    way = acts.get("as")
    if way not in RULE_ACTS:
        return [f'field "acts" needs an "as", one of: {", ".join(RULE_ACTS)}; found {_show(way)}']
    problems = []
    if way == "prompt":
        for name in ("prompt", "negative"):
            if name in acts and not isinstance(acts[name], str):
                problems.append(f'field "acts": "{name}" must be a text, found {_spell(acts[name])}')
        if not problems and not (_has_text(acts.get("prompt")) or _has_text(acts.get("negative"))):
            problems.append('field "acts" as a prompt needs a prompt or a negative prompt with some text')
    elif way == "check":
        if ("command" in acts) == ("keepcool" in acts):
            problems.append('field "acts" as a check needs exactly one of "command" (the name of a command in keepcool.json) and "keepcool" (the name of a check of KeepCool)')
        elif "command" in acts:
            problems += ['field "acts": "with" goes with "keepcool", not with "command"'] if "with" in acts else []
            problems += [] if _has_text(acts["command"]) else ['field "acts" as a check needs a "command": the name of a command in keepcool.json']
        else:
            problems += ownchecks.problems(acts["keepcool"], acts.get("with"))
    return problems


def class_problem(value: Any) -> "str | None":
    """What is wrong with the class of a sound, in words, or None: a name of 1 to 40 letters, digits, "-" and "_"."""
    if isinstance(value, str) and _CLASS_NAME.match(value):
        return None
    return f"must be a name of 1 to 40 letters, digits, - and _, found {_show(value)}"


def kinds_problems(rule: Any) -> list[str]:
    """What is wrong with the "kinds", "genres" and "classes" of a rule, which say what sort of item it holds for, and how they fit the way it acts.

    A rule with none of them holds for pictures and animations. "genres" and "classes" go with sounds: they need "audio" among the kinds. "classes" is a
    list of class names (see class_problem), none twice. A check of KeepCool
    on sounds holds for sounds only, and one on frames never for sounds.
    """
    if not isinstance(rule, dict):
        return []
    problems: list[str] = []
    for name, choices in (("kinds", RULE_KINDS), ("genres", RULE_GENRES)):
        if name not in rule:
            continue
        value = rule[name]
        if not (isinstance(value, list) and value and all(isinstance(each, str) and each in choices for each in value) and len(set(value)) == len(value)):
            problems.append(f'field "{name}" must be a list with one or more of: {", ".join(choices)}, none twice; found {_show(value)}')
    if "classes" in rule:
        value = rule["classes"]
        if not (isinstance(value, list) and value and all(class_problem(each) is None for each in value) and len(set(value)) == len(value)):
            problems.append(f'field "classes" must be a list with one or more class names (1 to 40 letters, digits, - and _), none twice; found {_show(value)}')
    kinds = rule.get("kinds")
    for name in ("genres", "classes"):
        if not problems and name in rule and not (isinstance(kinds, list) and "audio" in kinds):
            problems.append(f'field "{name}" goes with sounds: "kinds" must say "audio" for it')
    acts = rule.get("acts")
    if not problems and isinstance(acts, dict) and acts.get("as") == "check" and acts.get("keepcool") in ownchecks.REGISTRY:
        name = acts["keepcool"]
        if ownchecks.REGISTRY[name].looks_at == ownchecks.SOUNDS:
            if kinds != ["audio"]:
                problems.append(f'the check of KeepCool "{name}" looks at sounds: the rule needs "kinds": ["audio"]')
        elif isinstance(kinds, list) and "audio" in kinds:
            problems.append(f'the check of KeepCool "{name}" looks at the frames of animations, not at sounds: "kinds" cannot say "audio" for it')
    return problems


def rule_problems(rule: Any) -> list[str]:
    """Everything wrong with one rule, in words; empty if it is fine. See rules.py for what a rule is."""
    if not isinstance(rule, dict):
        return [f"a rule must be an object, found {_spell(rule)}"]
    problems: list[str] = []
    if "id" not in rule:
        problems.append('field "id" is missing')
    elif not (isinstance(rule["id"], str) and _RULE_ID.match(rule["id"])):
        problems.append(f'field "id" must be "r-" and at least three digits, like "r-001", found {_show(rule["id"])}')
    for name in ("text", "defect"):
        if name not in rule:
            problems.append(f'field "{name}" is missing')
        elif not _has_text(rule[name]):
            problems.append(f'field "{name}" must be a text with something in it, found {_show(rule[name])}')
    for name, choices in (("state", RULE_STATES), ("origin", RULE_ORIGINS)):
        if name not in rule:
            problems.append(f'field "{name}" is missing')
        elif rule[name] not in choices or not isinstance(rule[name], str):
            problems.append(f'field "{name}" is {_show(rule[name])}, expected one of: {", ".join(choices)}')
    for name, check in (("scope", scope_problems), ("acts", acts_problems)):
        problems += check(rule[name]) if name in rule else [f'field "{name}" is missing']
    if "evidence" in rule:
        problems += _evidence_problems(rule["evidence"])
    problems += kinds_problems(rule)
    if "created" not in rule:
        problems.append('field "created" is missing')
    elif not _is_timestamp(rule["created"]):
        problems.append(f'field "created" must be {_spell_type("timestamp")}, found {_show(rule["created"])}')
    if "history" not in rule:
        problems.append('field "history" is missing')
    else:
        problems += _history_problems(rule["history"])
    return problems


def _evidence_problems(evidence: Any) -> list[str]:
    """The rejections a rule comes from: each one a round and an item of it, none twice."""
    if not isinstance(evidence, list):
        return [f'field "evidence" must be an array, found {_spell(evidence)}']
    problems, seen = [], set()
    for position, entry in enumerate(evidence):
        where = f'field "evidence"[{position}]'
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object, found {_spell(entry)}")
            continue
        bad = [name for name in ("round", "item") if not _has_text(entry.get(name))]
        problems += [f'{where} needs a "{name}", the name of a {"round" if name == "round" else "item of it"}' for name in bad]
        if not bad:
            key = (entry["round"], entry["item"])
            if key in seen:
                problems.append(f"{where} appears twice")
            seen.add(key)
    return problems


def _history_problems(history: Any) -> list[str]:
    if not isinstance(history, list):
        return [f'field "history" must be an array, found {_spell(history)}']
    problems = []
    for position, line in enumerate(history):
        where = f'field "history"[{position}]'
        if not isinstance(line, dict):
            problems.append(f"{where} must be an object, found {_spell(line)}")
            continue
        if not _is_timestamp(line.get("at")):
            problems.append(f'{where} needs an "at", {_spell_type("timestamp")}, found {_show(line.get("at"))}')
        if line.get("state") not in RULE_STATES or not isinstance(line.get("state"), str):
            problems.append(f'{where} needs a "state", one of: {", ".join(RULE_STATES)}; found {_show(line.get("state"))}')
        if "why" in line and not isinstance(line["why"], str):
            problems.append(f'{where}: "why" must be a text, found {_spell(line["why"])}')
    return problems


def _label(position: int, name: Any, usable: bool) -> str:
    """How a message names a rule: by its id (or key) if that is usable, else by its place in the list."""
    return _show(name) if usable else f'"rules"[{position}]'


def _twice(found: "dict[Any, list[int]]", noun: str) -> list[str]:
    return [
        f'{noun} {_show(name)} is used {"twice" if len(places) == 2 else f"{len(places)} times"}, in '
        + " and ".join(f'"rules"[{place}]' for place in places)
        for name, places in found.items()
        if len(places) > 1
    ]


def rules_problem(document: dict) -> "str | None":
    """Each rule is sound and no two have the same id."""
    problems, ids = [], {}
    for position, rule in enumerate(document["rules"]):
        identifier = rule.get("id") if isinstance(rule, dict) else None
        found = rule_problems(rule)
        if found:
            problems.append(f"rule {_label(position, identifier, isinstance(identifier, str) and bool(_RULE_ID.match(identifier)))}: " + "; ".join(found))
        if isinstance(rule, dict) and isinstance(rule.get("id"), str):
            ids.setdefault(rule["id"], []).append(position)
    problems += _twice(ids, "rule id")
    return "; ".join(problems) or None


def _marks_problems(where: str, items: Any) -> list[str]:
    """The marks of a check: each item id has a list of objects with a text and, if wanted, the frame it is about."""
    if not isinstance(items, dict):
        return [f'{where} "items" must be an object, found {_spell(items)}']
    problems = []
    for name, marks in items.items():
        if not _has_text(name):
            problems.append(f'{where} has a mark whose item id is not a text')
        elif not isinstance(marks, list):
            problems.append(f'{where} "items": the marks of {_show(name)} must be an array, found {_spell(marks)}')
        else:
            for position, mark in enumerate(marks):
                if not isinstance(mark, dict) or not _has_text(mark.get("text")):
                    problems.append(f'{where} "items": mark {position} of {_show(name)} needs a "text", found {_show(mark)}')
                elif "frame" in mark and (type(mark["frame"]) is not int or mark["frame"] < 0):
                    problems.append(f'{where} "items": the "frame" of mark {position} of {_show(name)} must be a whole number from 0 up, found {_show(mark["frame"])}')
                elif "measures" in mark and not measures_ok(mark["measures"]):
                    problems.append(f'{where} "items": the "measures" of mark {position} of {_show(name)} must be an object of at most {MOST_MEASURES} numbers, texts, true, false or null, found {_brief(mark["measures"])}')
    return problems


#: The most numbers that a mark may carry as the measures that led to it.
MOST_MEASURES = 30


def measures_ok(value: Any) -> bool:
    """Whether the measures of a mark are what a mark may carry: a small object of plain values (numbers that are finite, texts, booleans, null)."""
    return (
        isinstance(value, dict)
        and len(value) <= MOST_MEASURES
        and all(isinstance(key, str) and (each is None or isinstance(each, (str, bool)) or (type(each) in (int, float) and math.isfinite(each))) for key, each in value.items())
    )


def checks_problem(document: dict) -> "str | None":
    """Each check says which rule and which command it is, how it went and what it marked."""
    problems = []
    for position, entry in enumerate(document["checks"]):
        where = f'"checks"[{position}]'
        found = [f'{where}: field "{name}" is missing or is not a text' for name in ("rule", "command") if not _has_text(entry.get(name))]
        if entry.get("state") not in CHECK_STATES or not isinstance(entry.get("state"), str):
            found.append(f'{where}: field "state" is {_show(entry.get("state"))}, expected one of: {", ".join(CHECK_STATES)}')
        if "problem" in entry and not isinstance(entry["problem"], str):
            found.append(f'{where}: field "problem" must be a text, found {_spell(entry["problem"])}')
        found += _marks_problems(where + ":", entry.get("items"))
        problems += found
    return "; ".join(problems) or None


def _redone_problems(position: int, entry: dict) -> list[str]:
    """One picture that was redone before the person saw it: what it was, why it was redone, and which pass it was."""
    where = f'"redone"[{position}]'
    problems = [f'{where}: field "{name}" is missing or is not a text' for name in ("id", "subject", "type", "why") if not _has_text(entry.get(name))]
    problems += [f'{where}: field "{name}" must be a text, found {_spell(entry[name])}' for name in ("how", "title") if name in entry and not isinstance(entry[name], str)]
    if entry.get("pass") not in (1, 2) or type(entry.get("pass")) is not int:
        problems.append(f'{where}: field "pass" must be 1 or 2, found {_show(entry.get("pass"))}')
    frames = entry.get("frames")
    if ("file" in entry) == ("frames" in entry):
        problems.append(f'{where}: it needs a "file" or "frames", and only one')
    elif "file" in entry and not is_project_path(entry["file"]):
        problems.append(f'{where}: "file" must be a path inside the round, found {_show(entry["file"])}')
    elif "frames" in entry and not (isinstance(frames, list) and frames and all(isinstance(frame, dict) and is_project_path(frame.get("file")) for frame in frames)):
        problems.append(f'{where}: "frames" must be a list of objects, with at least one, each with a "file" that is a path inside the round')
    return problems


def round_problem(document: dict) -> "str | None":
    """What a round says of the pictures it replaced and redone: each one whole, and where the parts of an animation are."""
    problems: list[str] = []
    for position, entry in enumerate(document.get("redone", [])):
        problems += _redone_problems(position, entry)
    for position, item in enumerate(document["items"]):
        if isinstance(item, dict) and "parts" in item and not is_project_path(item["parts"]):
            problems.append(f'"items"[{position}]: "parts" must be a path inside the round, found {_brief(item["parts"])}')
        if isinstance(item, dict):
            for name, found in (("sound", sound_problems), ("provenance", provenance_problems)):
                if name in item and item.get("type") == "audio":  # on any other item they are the project's own fields, and are kept as they are
                    problems += found(item[name], f'"items"[{position}]: "{name}"')
    return "; ".join(problems) or None


#: What a parts file may hold. See parts_problem().
_PART_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
MOST_PARTS = 64
MOST_POINTS = 64
MOST_PARTS_FRAMES = 1000
MOST_PARTS_PIXELS = 16 * 1024 * 1024  # the most a picture may have anywhere in KeepCool (see pictures.MAX_PIXELS)
_MOST_PARTS_PROBLEMS = 10  # a file of a thousand frames, all wrong, is not worth a message of a thousand lines


def _brief(value: Any) -> str:
    """A value as it stands in a message, cut short: a mask can be very long."""
    if isinstance(value, str):
        value = value[:61]  # cut before it is written out: the value may be as big as the file
    elif isinstance(value, list) and len(value) > 8:
        value = [*value[:8], "..."]
    elif isinstance(value, dict) and len(value) > 4:
        value = {**{key: value[key] for key in itertools.islice(value, 4)}, "...": "..."}
    text = _show(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _whole_numbers(value: Any, count: int, least: int = 0) -> bool:
    """Whether a value is a list of exactly count whole numbers, none below least. A boolean is not a number here."""
    return isinstance(value, list) and len(value) == count and all(type(number) is int and number >= least for number in value)


class _Problems:
    """The problems found in a file, of which only the first few are kept: the rest is counted, so a file that is wrong everywhere costs no memory."""

    def __init__(self) -> None:
        self.told: list[str] = []
        self.count = 0

    def add(self, text: str) -> None:
        self.count += 1
        if len(self.told) < _MOST_PARTS_PROBLEMS:
            self.told.append(text)

    def text(self) -> "str | None":
        more = self.count - len(self.told)
        return "; ".join(self.told + ([f"{more} more problems"] if more else [])) or None


def _parts_frame_problems(position: int, frame: Any, names: "set[str]", points_seen: "set[str]", problems: _Problems) -> None:
    """Adds what is wrong with one frame of a parts file: its size, the run-length encoding of each mask, and its points."""
    where = f'"frames"[{position}]'
    if not isinstance(frame, dict):
        problems.add(f"{where} must be an object, found {_spell(frame)}")
        return
    size = frame.get("size")
    if not _whole_numbers(size, 2, least=1):
        problems.add(f'{where}: "size" must be [width, height], two whole numbers from 1 up, found {_brief(size)}')
        return
    width, height = size
    if width * height > MOST_PARTS_PIXELS:
        problems.add(f'{where}: "size" {_brief(size)} has more than {MOST_PARTS_PIXELS} pixels')
        return
    masks = frame.get("masks", {})
    if not isinstance(masks, dict):
        problems.add(f'{where}: "masks" must be an object, found {_spell(masks)}')
        masks = {}
    for name, runs in masks.items():
        if name not in names:
            problems.add(f'{where}: "masks" has {_brief(name)}, which is not in "parts"')
        elif not isinstance(runs, list) or not all(type(run) is int and run >= 0 for run in runs):
            problems.add(f'{where}: the mask of "{name}" must be a list of whole numbers from 0 up (the runs), found {_brief(runs)}')
        elif sum(runs) > width * height:
            problems.add(f'{where}: the runs of "{name}" add up to more than the {width * height} pixels of the frame')
    points = frame.get("points", {})
    if not isinstance(points, dict):
        problems.add(f'{where}: "points" must be an object, found {_spell(points)}')
        points = {}
    for name, point in points.items():
        if not _PART_NAME.fullmatch(name):
            problems.add(f'{where}: the point name {_brief(name)} must be 1 to 40 letters, digits, "-" or "_"')
            continue
        if len(points_seen) <= MOST_POINTS:  # one past the most is enough to say there are too many
            points_seen.add(name)
        if not _whole_numbers(point, 2) or not (point[0] < width and point[1] < height):
            problems.add(f'{where}: the point "{name}" must be [x, y], whole numbers inside the frame ({width} by {height} pixels, from 0), found {_brief(point)}')


def parts_problem(document: dict) -> "str | None":
    """What is wrong inside a parts file: the names, and each frame's size, masks and points. The first few problems are told, the rest is counted.

    The names are 1 to 40 letters (A to Z, no accents), digits, "-" or "_". A mask is a run-length encoding over the pixels of
    the frame, row by row: runs alternate outside, inside, outside... and start with outside, so a mask that starts inside
    starts with 0. The runs may add up to less than the pixels of the frame: the rest is outside.
    """
    problems = _Problems()
    listed = document["parts"]
    names: "set[str]" = set()
    for position, name in enumerate(listed):
        if not isinstance(name, str) or not _PART_NAME.fullmatch(name):
            problems.add(f'"parts"[{position}] must be 1 to 40 letters, digits, "-" or "_", found {_brief(name)}')
        elif name in names:
            problems.add(f'"parts"[{position}]: "{name}" is listed twice')
        else:
            names.add(name)
    if len(listed) > MOST_PARTS:
        problems.add(f"there are {len(listed)} parts, and {MOST_PARTS} is the most")
    frames = document["frames"]
    if not frames:
        problems.add('"frames" needs at least one frame: one for each frame of the animation')
    elif len(frames) > MOST_PARTS_FRAMES:
        problems.add(f'"frames" has {len(frames)} frames, and {MOST_PARTS_FRAMES} is the most')
    points_seen: "set[str]" = set()
    for position, frame in enumerate(frames[:MOST_PARTS_FRAMES]):
        _parts_frame_problems(position, frame, names, points_seen, problems)
    if len(points_seen) > MOST_POINTS:
        problems.add(f"there are more than {MOST_POINTS} points with different names, and {MOST_POINTS} is the most")
    return problems.text()


def is_project_path(value: Any) -> bool:
    """A text that names a place inside a project: relative, no drive, no NUL, and no way up out of the folder."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and "\0" not in value
        and ":" not in value
        and not value.startswith(("/", "\\"))
        and ".." not in value.replace("\\", "/").split("/")
    )


def _paths_problem(where: str, paths: Any) -> "str | None":
    if not isinstance(paths, list) or not all(is_project_path(path) for path in paths):
        return f'{where} "paths" must be a list of paths inside the project, found {_show(paths)}'
    return None


def _product_problems(product: Any) -> list[str]:
    """What a hook made of an approved picture: when, where it went, and what was there before."""
    if not isinstance(product, dict):
        return [f'field "product" must be an object or null, found {_spell(product)}']
    problems = []
    for where, one in (('"product"', product), *((f'"product": "earlier"[{place}]', old) for place, old in enumerate(product.get("earlier", [])))):
        if not isinstance(one, dict):
            problems.append(f'field "product": "earlier" must be a list of objects, found {_show(one)}')
            continue
        if not _is_timestamp(one.get("at")):
            problems.append(f'field {where} needs an "at", {_spell_type("timestamp")}, found {_show(one.get("at"))}')
        problem = _paths_problem(f"field {where}:", one.get("paths"))
        if problem:
            problems.append(problem)
        if "earlier" in one and not isinstance(one["earlier"], list):
            problems.append(f'field "product": "earlier" must be an array, found {_spell(one["earlier"])}')
    return problems


def _series_files_problems(series: Any) -> list[str]:
    """The members of an approved series of sounds: each says which item of the round it is and where its file is kept."""
    if not isinstance(series, list) or not series or not all(isinstance(one, dict) and _has_text(one.get("item")) and is_project_path(one.get("file")) for one in series):
        return ['field "files": "series" must be a list of objects, with at least one, each with an "item" and a "file" that is a path inside the project, and maybe the "round" it comes from']
    if not all("round" not in one or _has_text(one["round"]) for one in series):
        return ['field "files": the "round" of a sound of a series must be a text']
    found = [problem for one in series for problem in _stored_sound_problems({name: one[name] for name in ("measures", "provenance") if name in one}, f'field "files": the sound {_show(one["item"])} of a series', ("measures", "provenance"))]
    if found:
        return found
    if len({one["item"] for one in series}) != len(series):
        return ['field "files": "series" names the same item twice']
    return []


def _series_problems(entry: dict) -> list[str]:
    """An entry that is a series says how many sounds were asked for, which items they are and, if it took the place of earlier series, which."""
    problems = []
    members = entry["files"].get("series") if isinstance(entry.get("files"), dict) else None
    if type(entry.get("series")) is not int or entry["series"] < 2:
        problems.append(f'field "series" must be a whole number of at least 2, found {_show(entry.get("series"))}')
    if not isinstance(members, list):
        problems.append('field "series" needs "files" to have a "series"')
    elif entry.get("items") != [one.get("item") for one in members if isinstance(one, dict)]:
        problems.append('field "items" must list the items of "files": "series", in the same order')
    if "replaces" in entry and not (isinstance(entry["replaces"], list) and all(_has_text(one) for one in entry["replaces"])):
        problems.append(f'field "replaces" must be a list of ids of entries, found {_show(entry["replaces"])}')
    return problems


def _files_problems(files: Any) -> list[str]:
    """The files kept of an approved item: one file or the frames of an animation, and maybe a large one."""
    if not isinstance(files, dict):
        return [f'field "files" must be an object, found {_spell(files)}']
    problems = []
    frames = files.get("frames")
    if sum(name in files for name in ("file", "frames", "series")) != 1:
        problems.append('field "files" needs a "file", "frames" or "series", and only one')
    elif "series" in files:
        problems += _series_files_problems(files["series"])
    elif "file" in files and not is_project_path(files["file"]):
        problems.append(f'field "files": "file" must be a path inside the project, found {_show(files["file"])}')
    elif "frames" in files and not (
        isinstance(frames, list) and frames and all(isinstance(frame, dict) and is_project_path(frame.get("file")) for frame in frames)
    ):
        problems.append('field "files": "frames" must be a list of objects, with at least one, each with a "file" that is a path inside the project')
    elif "frames" in files and not all("ms" not in frame or (_number(frame["ms"]) and frame["ms"] > 0) for frame in frames):
        # Any positive number: a round takes a decimal, and a registry written before GIF times were cut may hold more than LONGEST_FRAME_MS.
        problems.append('field "files": the "ms" of a frame must be a number above 0')
    if "large" in files and not is_project_path(files["large"]):
        problems.append(f'field "files": "large" must be a path inside the project, found {_show(files["large"])}')
    if "parts" in files and not is_project_path(files["parts"]):
        problems.append(f'field "files": "parts" must be a path inside the project, found {_show(files["parts"])}')
    return problems


#: What an approved sound keeps of what a round measured: numbers or null, and for a voice its pitch, an object of the same.
STORED_MEASURES = ("duration_s", "loudness_lufs", "active_rms_dbfs", "true_peak_dbfs", "pitch")
STORED_PITCH = ("median_hz", "p10_hz", "p90_hz", "voiced", "spread_semitones")  # the spread (10th to 90th percentile, in semitones) was added after the others: an entry without it still reads
STORED_VOICE = ("description", "text", "language")


def stored_measures_problems(measures: Any, where: str) -> list[str]:
    """What is wrong with the measures kept for an approved sound: an object of STORED_MEASURES, each a number or null (silence has no level),
    "pitch" an object of STORED_PITCH of the same."""
    if not isinstance(measures, dict):
        return [f"{where} must be an object, found {_spell(measures)}"]
    problems = []
    for name, value in measures.items():
        if name not in STORED_MEASURES:
            problems.append(f'{where}: "{name}" is not one of {", ".join(STORED_MEASURES)}')
        elif name == "pitch":
            if not isinstance(value, dict) or any(key not in STORED_PITCH or not (value[key] is None or _number(value[key])) for key in value):
                problems.append(f'{where}: "pitch" must be an object with {", ".join(STORED_PITCH)}, each a number or null, found {_brief(value)}')
        elif not (value is None or _number(value)):
            problems.append(f'{where}: "{name}" must be a number or null, found {_show(value)}')
    return problems


def _stored_sound_problems(sound: Any, where: str, parts: "tuple[str, ...]") -> list[str]:
    """What an approved sound says of itself: from "genre" (one of GENRES), "class" (a name), "loop" (true or false), "voice", "measures" and "provenance", as far as parts allows."""
    if not isinstance(sound, dict):
        return [f"{where} must be an object, found {_spell(sound)}"]
    problems = [f'{where}: "{name}" is not a field here ({", ".join(parts)})' for name in sound if name not in parts]
    if "genre" in sound and sound["genre"] not in GENRES:
        problems.append(f'{where}: "genre" must be one of {", ".join(GENRES)}, found {_show(sound["genre"])}')
    if "class" in sound and (found := class_problem(sound["class"])):
        problems.append(f'{where}: "class" {found}')
    if "loop" in sound and type(sound["loop"]) is not bool:
        problems.append(f'{where}: "loop" must be true or false, found {_show(sound["loop"])}')
    if "measures" in sound:
        problems += stored_measures_problems(sound["measures"], f'{where}: "measures"')
    if "provenance" in sound:
        problems += provenance_problems(sound["provenance"], f'{where}: "provenance"')
    if "voice" in sound:
        problems += stored_voice_problems(sound["voice"], f'{where}: "voice"')
    return problems


def stored_voice_problems(voice: Any, where: str) -> list[str]:
    """What an approved voice keeps of what it was made from: its description and its text, and its language if it had one."""
    if not isinstance(voice, dict):
        return [f"{where} must be an object, found {_spell(voice)}"]
    problems = [f'{where}: "{name}" is not one of {", ".join(STORED_VOICE)}' for name in voice if name not in STORED_VOICE]
    problems += [f'{where}: "{name}" must be a text with something in it, found {_brief(voice.get(name))}' for name in ("description", "text") if not _has_text(voice.get(name))]
    if "language" in voice and not (isinstance(voice["language"], str) and _LANGUAGE_TAG.match(voice["language"])):
        problems.append(f'{where}: "language" must be a language tag such as "en", found {_show(voice["language"])}')
    return problems


def _entry_problems(entry: dict) -> list[str]:
    problems = [f'field "{name}" is missing or is not a text' for name in ("id", "family", "subject", "type", "round", "item") if not _has_text(entry.get(name))]
    problems += _files_problems(entry["files"]) if "files" in entry else ['field "files" is missing']
    if not _is_timestamp(entry.get("approved")):
        problems.append(f'field "approved" must be {_spell_type("timestamp")}, found {_show(entry.get("approved"))}')
    if "origin" in entry and not isinstance(entry["origin"], dict):
        problems.append(f'field "origin" must be an object, found {_spell(entry["origin"])}')
    if isinstance(entry.get("files"), dict) and "series" in entry["files"]:
        problems += _series_problems(entry)
    elif "series" in entry or "items" in entry or "replaces" in entry:
        problems.append('fields "series", "items" and "replaces" belong to an entry whose "files" has a "series"')
    frames = entry["files"].get("frames") if isinstance(entry.get("files"), dict) else None
    problems += animation_fields_problems(entry, len(frames) if isinstance(frames, list) else None)
    if "sound" in entry:
        if entry.get("type") != "audio":
            problems.append('field "sound" belongs to an entry whose "type" is "audio"')
        else:
            series = isinstance(entry.get("files"), dict) and "series" in entry["files"]
            # A series is made of sounds that were measured and came from somewhere each: those are said by each member, and the entry says what they share.
            problems += _stored_sound_problems(entry["sound"], 'field "sound"', ("genre", "class", "loop", "voice") if series else ("genre", "class", "loop", "voice", "measures", "provenance"))
    if entry.get("product") is not None:
        problems += _product_problems(entry["product"])
    return problems


def _registry_version(document: dict) -> int:
    """The oldest version of the registry that can say what this one says: 4 if the sound of an entry (or the sound that the members of a series share) has a
    "class" or a "voice", 3 if an entry says what its sound is (genre, loop, measures, provenance), 2 if one is a series of sounds, else 1. A registry of pictures
    is still written as version 1, so that an older KeepCool reads it. The two fields of version 4 are the ones an older KeepCool cannot read: it refuses the file
    by its version ("Update the KeepCool plugin") and not with a message about a field, which would look like a broken file."""
    entries = [entry for entry in document.get("approved", []) if isinstance(entry, dict)] if isinstance(document.get("approved"), list) else []
    if any(isinstance(entry.get("sound"), dict) and ("class" in entry["sound"] or "voice" in entry["sound"]) for entry in entries):
        return 4
    if any("sound" in entry for entry in entries):
        return 3
    return 2 if any(isinstance(entry.get("files"), dict) and "series" in entry["files"] for entry in entries) else 1


def registry_problem(document: dict) -> "str | None":
    """Each approved picture is whole, and no id, and no item of a round, is there twice."""
    problems, ids, items = [], {}, {}
    replaced = {old for entry in document["approved"] if isinstance(entry.get("replaces"), list) for old in entry["replaces"]}  # a series that another took the place of stays, with its sounds, which the new one may carry
    for position, entry in enumerate(document["approved"]):
        found = _entry_problems(entry)
        if found:
            problems.append(f"entry {_label(position, entry.get('id'), _has_text(entry.get('id')))}: " + "; ".join(found))
        if _has_text(entry.get("id")):
            ids.setdefault(entry["id"], []).append(position)
        if _has_text(entry.get("round")) and entry.get("id") not in replaced:
            if isinstance(entry.get("files"), dict) and isinstance(entry["files"].get("series"), list):  # a sound of a series may come from the round that was corrected
                members = [(one.get("round", entry["round"]), one.get("item")) for one in entry["files"]["series"] if isinstance(one, dict)]
            else:
                members = [(entry["round"], entry.get("item"))]
            for member_round, member in members:
                if _has_text(member) and _has_text(member_round):
                    items.setdefault(f"{member_round}/{member}", []).append(position)
    problems += _twice(ids, "registry id") + _twice(items, "the item of a round")
    return "; ".join(problems) or None


#: What a person decided about a combination that changed (keepcool/combinations.json).
CHANGE_DECISIONS = ("kept", "rejected")


def combinations_problem(document: dict) -> "str | None":
    """Each decision names the family, the combination it is about (the fingerprints of the model files, the workflow, the version of ComfyUI), what was decided, when, and in which round."""
    problems = []
    for position, decision in enumerate(document["decisions"]):
        found = [f'field "{name}" is missing or is not a text' for name in ("family", "round") if not _has_text(decision.get(name))]
        if decision.get("decision") not in CHANGE_DECISIONS:
            found.append(f'field "decision" must be one of {", ".join(CHANGE_DECISIONS)}, found {_show(decision.get("decision"))}')
        if not _is_timestamp(decision.get("decided")):
            found.append(f'field "decided" must be {_spell_type("timestamp")}, found {_show(decision.get("decided"))}')
        combination = decision.get("combination")
        if not isinstance(combination, dict):
            found.append(f'field "combination" must be an object, found {_spell(combination)}')
        else:
            models = combination.get("models")
            if not isinstance(models, dict) or not all(_has_text(name) and (sha is None or _has_text(sha)) for name, sha in models.items()):
                found.append('"combination" needs "models": an object of model file names, each with its fingerprint or null')
            if not _has_text(combination.get("workflow")):
                found.append('"combination" needs "workflow": the SHA-256 of the workflow, as a text')
            if "comfyui" in combination and not _has_text(combination["comfyui"]):
                found.append('"comfyui" of "combination" must be a text')
        if found:
            problems.append(f"decision {position}: " + "; ".join(found))
    return "; ".join(problems) or None


def _remote_models_problem(document: dict) -> "str | None":
    """Each model is a text of the form folder/file; none twice."""
    seen: "set[str]" = set()
    for position, name in enumerate(document["models"]):
        if not isinstance(name, str) or not name.strip():
            return f'"models" item {position} must be a text like "checkpoints/model.safetensors" (folder/file), found {_spell(name)}'
        if name in seen:
            return f'"models" has {_show(name)} twice'
        seen.add(name)
    return None


def _starter_problem(document: dict) -> "str | None":
    """Each starter rule has a key, its texts in every language and a way to act; no key twice."""
    problems, keys = [], {}
    for position, rule in enumerate(document["rules"]):
        found = []
        if not _has_text(rule.get("key")):
            found.append('field "key" is missing: it names the rule, like "plain-background"')
        else:
            keys.setdefault(rule["key"], []).append(position)
        for name in ("text", "defect"):
            value = rule.get(name)
            if not isinstance(value, dict):
                found.append(f'field "{name}" must be an object with one text per language, found {_spell(value)}')
                continue
            found += [f'field "{name}" needs a text in "{language}"' for language in LANGUAGES if not _has_text(value.get(language))]
        found += acts_problems(rule.get("acts"))
        found += kinds_problems(rule)
        if "default" in rule and rule["default"] is not True and rule["default"] is not False:
            found.append(f'field "default" must be true or false, found {_show(rule["default"])}')
        elif rule.get("default") and not (isinstance(rule.get("acts"), dict) and "keepcool" in rule["acts"]):
            found.append('a rule that is on by default must act as a check of KeepCool ("keepcool" in "acts"): no other kind of rule is applied to a project that did not take it')
        if "scope" in rule:
            found += scope_problems(rule["scope"])
        if found:
            problems.append(f"starter rule {_label(position, rule.get('key'), _has_text(rule.get('key')))}: " + "; ".join(found))
    problems += _twice(keys, "starter key")
    return "; ".join(problems) or None


#: What a person may say of an item of a round.
VOTE_CHOICES = ("like", "reject", "almost")

#: The parts into which Claude sorts the note of a round, and the longest text one of them may hold.
SORTED_PARTS = ("verdict", "reasons", "rules", "taste", "other", "page")
LONGEST_SORTED = 2000

#: Who wrote a hypothesis: Claude, or a person who put it in their own words.
HYPOTHESIS_AUTHORS = ("claude", "person")

#: waiting: the page has not been answered. answered: what the person decided has been applied.
PROPOSAL_STATES = ("waiting", "answered")

_PROPOSAL_ID = re.compile(r"[rt]-[0-9]{3,}\Z")


def _short_text(value: Any) -> bool:
    return _has_text(value) and len(value) <= LONGEST_SORTED


def _item_problems(position: int, item: dict) -> list[str]:
    where = f'"items"[{position}]'
    problems = []
    if not isinstance(item.get("id"), str):
        problems.append(f'{where} needs an "id", a text')
    if "choice" in item and item["choice"] not in VOTE_CHOICES:
        problems.append(f'{where}: "choice" is {_show(item["choice"])}, expected one of: {", ".join(VOTE_CHOICES)}')
    if "reasons" in item and not (isinstance(item["reasons"], list) and all(isinstance(reason, str) for reason in item["reasons"])):
        problems.append(f'{where}: "reasons" must be a list of texts, found {_show(item["reasons"])}')
    if "origin" in item and not isinstance(item["origin"], dict):
        problems.append(f'{where}: "origin" must be an object, found {_spell(item["origin"])}')
    return problems


def _hypothesis_problems(position: int, hypothesis: dict) -> list[str]:
    where = f'"hypotheses"[{position}]'
    problems = []
    if not _short_text(hypothesis.get("text")):
        problems.append(f'{where}: field "text" must be a text with something in it, at most {LONGEST_SORTED} characters')
    if type(hypothesis.get("confirmed")) is not bool:
        problems.append(f'{where}: field "confirmed" must be true or false, found {_show(hypothesis.get("confirmed"))}')
    if "defect" in hypothesis and not _has_text(hypothesis["defect"]):
        problems.append(f'{where}: field "defect" must be a text with something in it, found {_show(hypothesis["defect"])}')
    if "items" in hypothesis:
        items = hypothesis["items"]
        if not (isinstance(items, list) and all(_has_text(item) for item in items)):
            problems.append(f'{where}: field "items" must be a list of item ids, found {_show(items)}')
        elif len(set(items)) != len(items):
            problems.append(f'{where}: field "items" has an id twice')
    if "at" in hypothesis and not _is_timestamp(hypothesis["at"]):
        problems.append(f'{where}: field "at" must be {_spell_type("timestamp")}, found {_show(hypothesis["at"])}')
    if "by" in hypothesis and hypothesis["by"] not in HYPOTHESIS_AUTHORS:
        problems.append(f'{where}: field "by" is {_show(hypothesis["by"])}, expected one of: {", ".join(HYPOTHESIS_AUTHORS)}')
    return problems


def _sorted_problems(parts: dict) -> list[str]:
    """What is wrong with the way Claude sorted the note of a round: six optional parts, each made of short texts."""
    problems = [f'field "sorted" has "{name}", which is not one of its parts: {", ".join(SORTED_PARTS)}' for name in parts if name not in SORTED_PARTS]
    for name in SORTED_PARTS:
        if name not in parts:
            continue
        where = f'field "sorted": "{name}"'
        pieces = parts[name]
        if not isinstance(pieces, list):
            problems.append(f"{where} must be an array, found {_spell(pieces)}")
            continue
        for position, piece in enumerate(pieces):
            place = f"{where}[{position}]"
            if name in ("reasons", "rules"):
                if not isinstance(piece, dict):
                    problems.append(f"{place} must be an object, found {_spell(piece)}")
                    continue
                if not _short_text(piece.get("text")):
                    problems.append(f'{place} needs a "text", a text with something in it, at most {LONGEST_SORTED} characters')
                if name == "reasons" and not (isinstance(piece.get("items"), list) and all(_has_text(item) for item in piece["items"])):
                    problems.append(f'{place} needs "items", a list of item ids')
                if name == "rules":
                    if "defect" in piece and not _has_text(piece["defect"]):
                        problems.append(f'{place}: "defect" must be a text with something in it, found {_show(piece["defect"])}')
                    if "proposed" in piece and not _has_text(piece["proposed"]):
                        problems.append(f'{place}: "proposed" must be the id of a rule, found {_show(piece["proposed"])}')
            elif not _short_text(piece):
                problems.append(f"{place} must be a text with something in it, at most {LONGEST_SORTED} characters, found {_show(piece)[:40]}")
    return problems


def votes_problem(document: dict) -> "str | None":
    """Each item has an id and says a real choice, each hypothesis is whole, and what Claude sorted has its six parts."""
    problems, seen = [], {}
    for position, item in enumerate(document["items"]):
        problems += _item_problems(position, item)
        if isinstance(item.get("id"), str):
            seen[item["id"]] = seen.get(item["id"], 0) + 1
    problems += [f"item id {_show(name)} is used twice" if number == 2 else f"item id {_show(name)} is used {number} times" for name, number in seen.items() if number > 1]
    for position, hypothesis in enumerate(document.get("hypotheses", [])):
        problems += _hypothesis_problems(position, hypothesis)
    if "sorted" in document:
        problems += _sorted_problems(document["sorted"])
    return "; ".join(problems) or None


#: What a model file may be. A checkpoint saved in the old pickled way (.ckpt, .pt, .pth, .bin) can run code when ComfyUI
#: loads it, so those are never downloaded; .safetensors and .gguf hold numbers only.
MODEL_EXTENSIONS = (".safetensors", ".gguf")
UNSAFE_EXTENSIONS = (".ckpt", ".pt", ".pth", ".bin")

#: The fields that describe a model in keepcool.json: where it goes, where it comes from, what it must be and its licence.
MODEL_FIELDS = ("file", "folder", "url", "page", "sha256", "bytes", "license")

_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_NAME_CHARACTERS = re.compile(r'[<>:"|?*\\/\x00-\x1f\x7f]')
_RESERVED_NAME = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?\Z", re.IGNORECASE)
_LONGEST_NAME = 200


def name_problem(name: Any) -> "str | None":
    """What is wrong with one name in a path, a file or a folder: it must be the same thing on every system."""
    if not isinstance(name, str) or not name:
        return f"must be a text with something in it, found {_show(name)}"
    if _NAME_CHARACTERS.search(name):
        return f'{_show(name)} has a character that cannot be in a name here: a separator, ":", one of < > " | ? *, or a control character'
    if name != name.strip() or name.endswith("."):
        return f"{_show(name)} starts or ends with a space, or ends with a dot, which Windows drops, so it is not the name it looks like"
    if _RESERVED_NAME.match(name):
        return f"{_show(name)} is a name that Windows keeps for devices"
    if len(name) > _LONGEST_NAME:
        return f"is longer than {_LONGEST_NAME} characters"
    return None


def model_file_problem(file: Any) -> "str | None":
    """A model file is one plain name, and a kind of file that holds numbers and cannot run code."""
    problem = name_problem(file)
    if problem:
        return problem
    lowered = file.lower()
    for extension in UNSAFE_EXTENSIONS:
        if lowered.endswith(extension):
            return (
                f"is a {extension} file, which can run code when it is loaded: KeepCool does not download these. "
                "Look for a " + " or ".join(MODEL_EXTENSIONS) + " version of the model"
            )
    if not lowered.endswith(MODEL_EXTENSIONS):
        return "must end in " + " or ".join(MODEL_EXTENSIONS) + f", found {_show(file)}"
    return None


def model_folder_problem(folder: Any) -> "str | None":
    """A model folder is a path inside the models folder: plain names, separated by "/", none of them a way up or out."""
    if not isinstance(folder, str) or not folder:
        return f"must be a text with something in it, like \"checkpoints\", found {_show(folder)}"
    if "\\" in folder:
        return f'must use "/" between names, found {_show(folder)}'
    for name in folder.split("/"):
        problem = name_problem(name) if name else f'{_show(folder)} has an empty name in it: a "/" at the start or the end, or two in a row'
        if problem:
            return problem
    return None


def _address_problem(value: Any, schemes: "tuple[str, ...]") -> "str | None":
    if not isinstance(value, str):
        return f"must be a text, found {_spell(value)}"
    try:
        parts = urlsplit(value)
        parts.port  # reading the port refuses one that is not a number
        usable = (
            parts.scheme in schemes
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and not any(character <= " " or character == "\x7f" for character in value)
        )
    except ValueError:
        usable = False
    if usable:
        return None
    starts = " or ".join(scheme + "://" for scheme in schemes)
    return f"must be an address that starts with {starts}, names a host, and has no name, password or space in it, found {_show(value)}"


def _license_problems(license: Any) -> list[str]:
    if not isinstance(license, dict):
        return [f'field "license" must be an object, found {_spell(license)}']
    problems = []
    if not _has_text(license.get("name")):
        problems.append('field "license" needs a "name", like "openrail++"')
    if "url" in license:
        problem = _address_problem(license["url"], ("https", "http"))
        problems += [f'field "license": "url" {problem}'] if problem else []
    if "commercial" in license and license["commercial"] is not None and type(license["commercial"]) is not bool:
        problems.append(f'field "license": "commercial" must be true, false or null (not known), found {_show(license["commercial"])}')
    return problems


def model_problems(entry: Any, *, schemes: "tuple[str, ...]" = ("https",), complete: bool = False) -> list[str]:
    """Everything wrong with one model a project needs, in words; empty if it is fine.

    A model has a file and a folder. What is needed to download it, and to know that what was downloaded is the model, is
    the url, the sha256 and the size in bytes; the licence says what may be done with what it makes. These are optional
    here, because a model that a person placed by hand needs none of them, unless complete is true. schemes are the
    schemes a url may start with.
    """
    if not isinstance(entry, dict):
        return [f"a model must be an object, found {_spell(entry)}"]
    problems = []
    for name, check in (("file", model_file_problem), ("folder", model_folder_problem)):
        if name not in entry:
            problems.append(f'field "{name}" is missing')
        elif check(entry[name]):
            problems.append(f'field "{name}" {check(entry[name])}')
    for name in ("url", "page"):
        if name in entry and _address_problem(entry[name], schemes if name == "url" else ("https", "http")):
            problems.append(f'field "{name}" {_address_problem(entry[name], schemes if name == "url" else ("https", "http"))}')
    if "sha256" in entry and not (isinstance(entry["sha256"], str) and _SHA256.match(entry["sha256"])):
        problems.append(f'field "sha256" must be 64 hexadecimal digits, found {_show(entry["sha256"])}')
    if "bytes" in entry and not (type(entry["bytes"]) is int and entry["bytes"] > 0):
        problems.append(f'field "bytes" must be a whole number of bytes, more than 0, found {_show(entry["bytes"])}')
    if "license" in entry:
        problems += _license_problems(entry["license"])
    if complete:
        problems += [f'field "{name}" is missing' for name in ("url", "sha256", "bytes", "license") if name not in entry]
    return problems


def _starter_models_problem(document: dict) -> "str | None":
    """Each starter model is complete, has a key that names it, and no key is there twice."""
    problems, keys = [], {}
    for position, entry in enumerate(document["models"]):
        found = [] if _has_text(entry.get("key")) else ['field "key" is missing: it names the model, like "sdxl-base"']
        if _has_text(entry.get("key")):
            keys.setdefault(entry["key"], []).append(position)
        found += model_problems(entry, complete=True)
        if "about" in entry and not isinstance(entry["about"], str):
            found.append(f'field "about" must be a text, found {_spell(entry["about"])}')
        if found:
            problems.append(f"starter model {_label(position, entry.get('key'), _has_text(entry.get('key')))}: " + "; ".join(found))
    problems += [f'starter key {_show(key)} is used {len(places)} times' for key, places in keys.items() if len(places) > 1]
    return "; ".join(problems) or None


def _known_models_problem(document: dict) -> "str | None":
    """Each model that this machine knows says where it is and what was computed of it; no model is there twice."""
    problems, seen = [], {}
    for position, entry in enumerate(document["models"]):
        found = [f'field "{name}" {problem}' for name, check in (("file", name_problem), ("folder", model_folder_problem)) if (problem := check(entry.get(name)))]
        if not (isinstance(entry.get("sha256"), str) and _SHA256.match(entry["sha256"])):
            found.append(f'field "sha256" must be 64 hexadecimal digits, found {_show(entry.get("sha256"))}')
        for name in ("bytes", "mtime_ns"):
            if not (type(entry.get(name)) is int and entry[name] >= 0):
                found.append(f'field "{name}" must be a whole number from 0 up, found {_show(entry.get(name))}')
        if type(entry.get("downloaded")) is not bool:
            found.append(f'field "downloaded" must be true or false, found {_show(entry.get("downloaded"))}')
        if "downloaded_at" in entry and not _is_timestamp(entry["downloaded_at"]):
            found.append(f'field "downloaded_at" must be {_spell_type("timestamp")}, found {_show(entry["downloaded_at"])}')
        if found:
            problems.append(f'"models"[{position}]: ' + "; ".join(found))
        elif (entry["folder"], entry["file"]) in seen:
            problems.append(f'"models"[{position}] is {_show(entry["folder"] + "/" + entry["file"])} again, the same as "models"[{seen[(entry["folder"], entry["file"])]}]')
        else:
            seen[(entry["folder"], entry["file"])] = position
    return "; ".join(problems) or None


def _config_problem(document: dict) -> "str | None":
    """The counts of rounds, which are asked for as a whole number of at least one, and what the project says of its export."""
    problems = [
        f'field "{name}" must be at least 1, found {document[name]}' for name in ("rule_after", "rounds_without_approval") if name in document and document[name] < 1
    ]
    if "export" in document:
        problems += _export_config_problems(document["export"])
    return "; ".join(problems) or None


#: The limits of load in the machine config: the card is busy when it uses more than this percent, or has less than this much
#: video memory (in MiB) left for ComfyUI. A limit of 0 is switched off.
LOAD_LIMITS = ("wait_above_gpu_percent", "wait_below_free_vram_mb")


def _limit_problems(load: dict) -> list[str]:
    problems = []
    for name in LOAD_LIMITS:
        if name not in load:
            continue
        value = load[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (name == "wait_above_gpu_percent" and value > 100):
            problems.append(f'"load" field "{name}" must be a number from 0 {"to 100" if name == "wait_above_gpu_percent" else "up"} (0 switches it off), found {_show(value)}')
    return problems


def _command_problems(where: str, command: Any) -> list[str]:
    """A command is a list of arguments, the program first: it is run as it stands, never through a shell."""
    if not isinstance(command, list) or not command or not all(isinstance(part, str) and part and "\0" not in part for part in command) or not command[0].strip():
        return [f'{where} must be a list of arguments, the program first, each a text that is not empty, found {_show(command)}']
    return []


#: What may not be in a path or a host that is put into a command line for another machine: quotes, the characters that cmd.exe
#: or a shell reads, and control characters. A name that has any is refused, not quoted, so that nothing is left to a quoting rule.
_REMOTE_FORBIDDEN = set("\"'%!^&|<>") | {chr(code) for code in range(32)} | {"\x7f"}
_SSH_HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@-]{0,254}")
REMOTE_SYSTEMS = ("windows", "posix")


def remote_path_problem(name: str, value: Any) -> "str | None":
    if not _has_text(value) or any(character in _REMOTE_FORBIDDEN for character in value) or len(value) > 1000:
        return f'"remote" field "{name}" must be a path with no quote, %, !, ^, &, |, <, > or line break in it, found {_show(value)}'
    return None


def remote_problems(remote: dict) -> list[str]:
    """What is wrong with the "remote" of the machine config: the other machine that ComfyUI is on, reached with ssh.

    The host is what ssh is given as the name of the machine: it may be user@host, and it may never start with "-", or it would be read as an option.
    """
    problems = []
    host = remote.get("host")
    if not isinstance(host, str) or not _SSH_HOST.fullmatch(host):
        problems.append(f'"remote" field "host" must be the name of an ssh host or user@host (letters, digits and . _ - @ only, not starting with "-"), found {_show(host)}')
    for name in ("python", "kc"):
        problems += [found] if (found := remote_path_problem(name, remote.get(name))) else []
    if remote.get("ssh") is not None:
        problems += [found] if (found := remote_path_problem("ssh", remote["ssh"])) else []
    for name in ("port", "local_port"):
        if name in remote and (type(remote[name]) is not int or not 1 <= remote[name] <= 65535):
            problems.append(f'"remote" field "{name}" must be a port from 1 to 65535, found {_show(remote[name])}')
    if "system" in remote and remote["system"] not in REMOTE_SYSTEMS:
        problems.append(f'"remote" field "system" must be one of {", ".join(REMOTE_SYSTEMS)}, found {_show(remote["system"])}')
    return problems


#: The name of a server in the list "servers" of the machine config: it is part of the names of the files that remember what was started.
SERVER_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
#: What an entry of that list may have: a server on this machine has "url" (and may have "start_command"), one on another machine has "remote".
SERVER_FIELDS = ("name", "url", "start_command", "remote", "load", "before")


def server_port(entry: dict) -> "int | None":
    """The port that a server of the list uses on this machine: its own for one on this machine, the end of its tunnel for one on another. None if it cannot be told."""
    if isinstance(entry.get("remote"), dict):
        port = entry["remote"].get("local_port", 8188)
        return port if type(port) is int else None
    try:
        return urlsplit(entry["url"].strip()).port or 80
    except (KeyError, AttributeError, ValueError):
        return None


def servers_problems(servers: list) -> list[str]:
    """What is wrong with the list "servers" of the machine config: ComfyUI servers in an order of priority, each on this machine or on another.

    Each has a name (letters, digits, - and _; no name twice, whatever the case), is either on this machine ("url", and perhaps "start_command") or on
    another ("remote", with what the "remote" of the config says, and its own port for the tunnel), and may have its own "load" limits. Two servers may not
    use the same port of this machine, because the one that answers there would be taken for both.
    """
    problems: list[str] = []
    names: "dict[str, int]" = {}
    ports: "dict[int, str]" = {}
    if sum(1 for entry in servers if isinstance(entry, dict) and entry.get("before") is True) > 1:
        problems.append('"before" is on more than one server of "servers": only one was the server of the config before the list')
    for position, entry in enumerate(servers):
        if not isinstance(entry, dict):
            problems.append(f'"servers"[{position}] must be an object, found {_spell(entry)}')
            continue
        name = entry.get("name")
        where = f'"servers"[{position}]' + (f" ({name})" if isinstance(name, str) else "")
        if not isinstance(name, str) or not SERVER_NAME.match(name):
            problems.append(f'{where}: "name" must be 1 to 32 letters, digits, - and _, found {_show(name)}')
        else:
            if name.casefold() in names:
                problems.append(f'{where}: the name "{name}" is used twice (names are the same whatever their case)')
            names[name.casefold()] = position
        problems += [f'{where}: field "{field_name}" is not one of {", ".join(SERVER_FIELDS)}' for field_name in entry if field_name not in SERVER_FIELDS]
        if ("url" in entry) == ("remote" in entry):
            problems.append(f'{where}: a server is on this machine ("url") or on another ("remote"), and has exactly one of the two')
        elif "url" in entry:
            if not _has_text(entry["url"]):
                problems.append(f'{where}: "url" must be the address of ComfyUI, like http://127.0.0.1:8188, found {_show(entry["url"])}')
            if entry.get("start_command") is not None:
                problems += _command_problems(f'{where}: "start_command"', entry["start_command"])
        else:
            if not isinstance(entry["remote"], dict):
                problems.append(f'{where}: "remote" must be an object, found {_spell(entry["remote"])}')
            else:
                problems += [f"{where}: {problem}" for problem in remote_problems(entry["remote"])]
            if "start_command" in entry:
                problems.append(f'{where}: a server on another machine has no "start_command" here: KeepCool over there starts it')
        if "before" in entry and entry["before"] is not True:
            problems.append(f'{where}: "before" is true when this is the server that the config named before it had a list, and is left out otherwise, found {_show(entry["before"])}')
        if "load" in entry:
            if isinstance(entry["load"], dict):
                problems += [f"{where}: {problem}" for problem in _limit_problems(entry["load"])]
            else:
                problems.append(f'{where}: "load" must be an object, found {_spell(entry["load"])}')
        port = server_port(entry)
        if port is not None:
            if port in ports:
                problems.append(f"{where}: port {port} of this machine is the one of {ports[port]} as well, and two servers cannot share it (give the tunnel of one of them another local port)")
            else:
                ports[port] = name if isinstance(name, str) else where
    return problems


def _machine_problem(document: dict) -> "str | None":
    """What the machine config says of ComfyUI and of the load limits. Other fields, and other keys inside these, are left alone."""
    problems = []
    comfyui = document.get("comfyui")
    if isinstance(comfyui, dict):
        if "url" in comfyui and not _has_text(comfyui["url"]):
            problems.append(f'"comfyui" field "url" must be the address of ComfyUI, like http://127.0.0.1:8188, found {_show(comfyui["url"])}')
        if comfyui.get("start_command") is not None:
            problems += _command_problems('"comfyui" field "start_command"', comfyui["start_command"])
    if isinstance(document.get("load"), dict):
        problems += _limit_problems(document["load"])
    if isinstance(document.get("remote"), dict):
        problems += remote_problems(document["remote"])
    if isinstance(document.get("servers"), list):
        problems += servers_problems(document["servers"])
    pixel = document.get("pixel")
    if isinstance(pixel, dict) and pixel.get("python") is not None and (not _has_text(pixel["python"]) or "\0" in pixel["python"]):
        problems.append(f'"pixel" field "python" must be the path of a Python, found {_show(pixel["python"])}')
    audio = document.get("audio")
    if isinstance(audio, dict) and audio.get("python") is not None and (not _has_text(audio["python"]) or "\0" in audio["python"]):
        problems.append(f'"audio" field "python" must be the path of a Python, found {_show(audio["python"])}')
    return "; ".join(problems) or None


def _pixelmade_problem(document: dict) -> "str | None":
    """The files made: each a relative path inside the folder, and the SHA-256 of what was written."""
    problems = [
        f"{_show(name)} is not a path inside the folder, or its hash is not a SHA-256 in hex"
        for name, digest in document["files"].items()
        if not (isinstance(name, str) and is_project_path(name) and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest))
    ]
    return "; ".join(problems) or None


def _server_problem(document: dict) -> "str | None":
    """The server that KeepCool started: a process that can be told from another one that came to have the same number."""
    problems = []
    if document["pid"] < 1:
        problems.append(f'field "pid" must be a process number of 1 or more, found {document["pid"]}')
    problems += _command_problems('field "command"', document["command"])
    return "; ".join(problems) or None


def _once(entries: "list[Any]", where: str) -> list[str]:
    """What is wrong with a list in which no entry may come twice."""
    seen, problems = set(), []
    for entry in entries:
        key = json.dumps(entry, sort_keys=True, default=repr)
        if key in seen:
            problems.append(f'field "{where}" has {_show(entry)} twice')
        seen.add(key)
    return problems


def proposal_problem(document: dict) -> "str | None":
    """A proposal is whole: a rule or taste to propose, the scopes and ways to act on offer, and the evidence behind it."""
    problems = []
    identifier = document["id"]
    if not _PROPOSAL_ID.match(identifier):
        problems.append(f'field "id" must be "r-" or "t-" and at least three digits, like "r-007", found {_show(identifier)}')
    elif "rule" in document and not identifier.startswith("r-"):
        problems.append('field "rule" is there but the id is not a rule id: a proposal of taste alone has no "rule"')
    elif "rule" in document and document["rule"] != identifier:
        problems.append(f'field "rule" must be the id of the proposal, "{identifier}", found {_show(document["rule"])}')
    elif "rule" not in document and identifier.startswith("r-"):
        problems.append(f'field "rule" is missing: "{identifier}" is the id of a rule')
    if not _has_text(document["guess"]):
        problems.append('field "guess" must be a text with something in it')
    if "rule" in document:
        for name in ("scopes", "acts"):
            if not document[name]:
                problems.append(f'field "{name}" needs at least one: the first is the one the rule has')
    elif not document["taste"]:
        problems.append('a proposal without a "rule" needs something in "taste"')
    for position, scope in enumerate(document["scopes"]):
        problems += [f'"scopes"[{position}]: {problem}' for problem in scope_problems(scope)]
    for position, acts in enumerate(document["acts"]):
        problems += [f'"acts"[{position}]: {problem}' for problem in acts_problems(acts)]
    problems += _once(document["scopes"], "scopes")
    problems += _once(document["acts"], "acts")
    problems += _evidence_problems(document["evidence"])
    for position, line in enumerate(document["contradicts"]):
        problems += [f'"contradicts"[{position}]: field "{name}" must be a text with something in it' for name in ("rule", "text") if not _has_text(line.get(name))]
    names: "dict[str, int]" = {}
    for position, entry in enumerate(document["taste"]):
        where = f'"taste"[{position}]'
        if not _has_text(entry.get("id")):
            problems.append(f'{where}: field "id" must be a text with something in it')
        else:
            names[entry["id"]] = names.get(entry["id"], 0) + 1
        if not is_project_path(entry.get("file")):
            problems.append(f'{where}: field "file" must be a path inside the project, found {_show(entry.get("file"))}')
        if not _has_text(entry.get("field")):
            problems.append(f'{where}: field "field" must be a text with something in it')
        if not isinstance(entry.get("before"), str):
            problems.append(f'{where}: field "before" must be a text, found {_show(entry.get("before"))}')
        if not _has_text(entry.get("after")):
            problems.append(f'{where}: field "after" must be a text with something in it')
    problems += [f'field "taste": the id {_show(name)} is used twice' for name, number in names.items() if number > 1]
    if document["state"] == "answered" and "answer" not in document:
        problems.append('field "answer" is missing: an answered proposal says what was decided')
    return "; ".join(problems) or None


# Styles and recipes

#: The parameters of a picture that a style, a recipe or a subject may set by name, and the sizes that are taken for sane.
PARAMETER_NAMES = ("width", "height", "steps", "cfg", "sampler", "scheduler", "denoise", "checkpoint", "image", "mask")

#: What a sound recipe may say beyond the picture parameters (they go to the music workflows; see recipes.py): the tempo, the key
#: ("D minor"), the time signature (2, 3, 4 or 6 beats), the lyrics ("[Instrumental]" for none), the language of the lyrics, and which
#: model of the family draws it: "sft" (slow, the best) or "turbo" (few steps).
#: They have this meaning only in a recipe whose workflow saves sounds, and only when the recipe does not link a node under the same name in "nodes":
#: in a recipe of pictures, or when linked, such a name is the recipe's own. The keys and the languages are the choices of the music encoder.
SOUND_PARAMETERS = ("bpm", "key", "time_signature", "lyrics", "language", "variant")
BPM_RANGE = (10, 300)
TIME_SIGNATURES = (2, 3, 4, 6)
VARIANTS = ("sft", "turbo")
MUSIC_KEYS = tuple(f"{root} {quality}" for quality in ("major", "minor") for root in ("C", "C#", "Db", "D", "D#", "Eb", "E", "F", "F#", "Gb", "G", "G#", "Ab", "A", "A#", "Bb", "B"))
MUSIC_LANGUAGES = tuple("ar az bg bn ca cs da de el en es fa fi fr he hi hr ht hu id is it ja ko la lt ms ne nl no pa pl pt ro ru sa sk sr sv sw ta te th tl tr uk ur vi yue zh".split()) + ("unknown",)

#: The workflows that come with KeepCool and save sounds: a recipe on one of them is written in version 2 of the recipe format.
SOUND_WORKFLOWS = ("music", "sound-effect")

#: What a sound is. A recipe says it in these fields (all optional, and a recipe that says any of them is a recipe of sounds); an item of a
#: round carries the same under "sound", for the rules that look at what kind of sound it is. genre: what it is for; class: the name that the project gives
#: to a sort of sounds that it judges alike ("impact", "ui"), which rules may be limited to; duration: the length in
#: seconds that is asked of the generator and expected of the sound; loop: whether it is made to be played in a loop; loudness: the target in
#: LUFS; series: how many variants of a subject are approved together (a game picks one at random each time), where without it the variants
#: are alternatives and one of them is approved; voice: for a voice made by a command of the project, who speaks and what is said (see voice_problems).
GENRES = ("music", "effect", "voice", "ambience")
SOUND_KEYS = ("genre", "class", "duration", "loop", "loudness", "series", "voice")
MOST_SOUND_SECONDS = 1000
LOUDNESS_RANGE = (-70.0, 0.0)
MOST_SERIES = 64
#: The most video memory that a recipe may say it needs ("vram_gb"), in GiB: far above any card, so a typo (a number of MiB) is refused.
MOST_VRAM_GB = 1024
SMALLEST_SIDE, LARGEST_SIDE, SIDE_MULTIPLE = 64, 8192, 8
MOST_STEPS = 10_000
MOST_CFG = 100
LARGEST_SEED = 2**64 - 1
MOST_SEEDS = 1000


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def parameter_problem(name: str, value: Any) -> "str | None":
    """What is wrong with the value of one parameter, in words, or None. A name that is not in PARAMETER_NAMES names an input of a node
    that the recipe links, and takes any single value: a text, a number or true or false."""
    seen = f'"{name}" must be %s, found {_show(value)}'
    if name in ("width", "height"):
        if type(value) is not int or not SMALLEST_SIDE <= value <= LARGEST_SIDE or value % SIDE_MULTIPLE:
            return seen % f"a whole number of pixels from {SMALLEST_SIDE} to {LARGEST_SIDE}, a multiple of {SIDE_MULTIPLE}"
    elif name == "steps":
        if type(value) is not int or not 1 <= value <= MOST_STEPS:
            return seen % f"a whole number from 1 to {MOST_STEPS}"
    elif name == "cfg":
        if not _number(value) or not 0 <= value <= MOST_CFG:
            return seen % f"a number from 0 to {MOST_CFG}"
    elif name == "denoise":
        if not _number(value) or not 0 <= value <= 1:
            return seen % "a number from 0 to 1"
    elif name in PARAMETER_NAMES:
        if not _has_text(value):
            return seen % "a text with something in it"
    elif not (_number(value) or isinstance(value, (str, bool))):
        return seen % "a text, a number or true or false"
    return None


def parameters_problems(parameters: Any, where: str, nodes: "dict | None" = None) -> list[str]:
    """What is wrong with the parameters of a style, a recipe or a subject: an object of names with sound values.

    Where the nodes that the recipe links are known (nodes is given), a name that is neither a parameter nor one of them is a problem.
    """
    if not isinstance(parameters, dict):
        return [f"{where} must be an object, found {_spell(parameters)}"]
    problems = []
    for name, value in parameters.items():
        if nodes is not None and name not in PARAMETER_NAMES and name not in SOUND_PARAMETERS and name not in nodes:  # a musical name is looked at by recipes.py, which knows the workflow
            problems.append(f'{where}: "{name}" is not a parameter ({", ".join(PARAMETER_NAMES)}) and no node of the recipe is linked under that name in "nodes"')
            continue
        problem = parameter_problem(name, value)
        if problem:
            problems.append(f"{where}: {problem}")
    return problems


def seeds_problems(seeds: Any, where: str) -> list[str]:
    """Seeds are a list of whole numbers, none twice, or {"from": first, "count": how many}."""
    if isinstance(seeds, list):
        if not seeds:
            return [f"{where} must have at least one seed"]
        if len(seeds) > MOST_SEEDS:
            return [f"{where} has {len(seeds)} seeds, at most {MOST_SEEDS}"]
        bad = [seed for seed in seeds if type(seed) is not int or not 0 <= seed <= LARGEST_SEED]
        if bad:
            return [f"{where} must be whole numbers from 0 to {LARGEST_SEED}, found {_show(bad[0])}"]
        if len(set(seeds)) != len(seeds):
            return [f"{where} has a seed twice"]
        return []
    if not isinstance(seeds, dict):
        return [f'{where} must be a list of seeds or {{"from": 1, "count": 8}}, found {_spell(seeds)}']
    problems = [f'{where} has "{name}", which is not "from" or "count"' for name in seeds if name not in ("from", "count")]
    first, count = seeds.get("from"), seeds.get("count")
    if type(first) is not int or not 0 <= first <= LARGEST_SEED:
        problems.append(f'{where} needs a "from": the first seed, a whole number from 0 to {LARGEST_SEED}, found {_show(first)}')
    if type(count) is not int or not 1 <= count <= MOST_SEEDS:
        problems.append(f'{where} needs a "count": how many seeds, a whole number from 1 to {MOST_SEEDS}, found {_show(count)}')
    if not problems and first + count - 1 > LARGEST_SEED:
        problems.append(f"{where} goes past the largest seed, {LARGEST_SEED}")
    return problems


def _linked_problems(nodes: Any) -> list[str]:
    """The nodes a recipe links by title: each name has the title of a node and the input of it that the name sets."""
    if not isinstance(nodes, dict):
        return [f'field "nodes" must be an object, found {_spell(nodes)}']
    problems = []
    for name, link in nodes.items():
        if not isinstance(link, dict) or not _has_text(link.get("title")) or not _has_text(link.get("input")):
            problems.append(f'field "nodes": "{name}" must be {{"title": the title of a node, "input": the name of an input of it}}, found {_show(link)}')
    return problems


def sound_parameter_problems(parameters: dict, nodes: "dict | None", where: str) -> list[str]:
    """What is wrong with the musical parameters (SOUND_PARAMETERS) of a recipe of sounds: those that the recipe links under "nodes" are left alone."""
    problems = []
    for name in SOUND_PARAMETERS:
        if name not in parameters or (nodes and name in nodes):
            continue
        value, seen = parameters[name], f'{where}: "{name}" must be %s, found {_show(parameters[name])}'
        if name == "bpm" and (type(value) is not int or not BPM_RANGE[0] <= value <= BPM_RANGE[1]):
            problems.append(seen % f"a whole number of beats a minute from {BPM_RANGE[0]} to {BPM_RANGE[1]}")
        elif name == "key" and value not in MUSIC_KEYS:
            problems.append(seen % f'one of the keys of the music encoder ({", ".join(MUSIC_KEYS)})')
        elif name == "time_signature" and (type(value) not in (int, str) or str(value) not in {str(each) for each in TIME_SIGNATURES}):
            problems.append(seen % f"the number of beats of a bar: {', '.join(str(each) for each in TIME_SIGNATURES)}")
        elif name == "language" and value not in MUSIC_LANGUAGES:
            problems.append(seen % f'one of the languages of the music encoder ({", ".join(MUSIC_LANGUAGES)})')
        elif name == "variant" and value not in VARIANTS:
            problems.append(seen % f"one of {', '.join(VARIANTS)}")
        elif name == "lyrics" and not _has_text(value):
            problems.append(seen % "a text with something in it")
    return problems


def sound_problems(sound: Any, where: str) -> list[str]:
    """What is wrong with what a sound says of itself: an object with some of SOUND_KEYS, each sound. Nothing is required, so that a recipe or a
    list of a project says only what it knows; a field that is not one of SOUND_KEYS is a problem, because a typo would be silently ignored."""
    if not isinstance(sound, dict):
        return [f"{where} must be an object, found {_spell(sound)}"]
    problems = [f'{where}: "{name}" is not a field of a sound ({", ".join(SOUND_KEYS)})' for name in sound if name not in SOUND_KEYS]
    if "genre" in sound and sound["genre"] not in GENRES:
        problems.append(f'{where}: "genre" must be one of {", ".join(GENRES)}, found {_show(sound["genre"])}')
    if "class" in sound and (found := class_problem(sound["class"])):
        problems.append(f'{where}: "class" {found}')
    if "duration" in sound and not (_number(sound["duration"]) and 0 < sound["duration"] <= MOST_SOUND_SECONDS):
        problems.append(f'{where}: "duration" must be a number of seconds above 0 and up to {MOST_SOUND_SECONDS}, found {_show(sound["duration"])}')
    if "loop" in sound and type(sound["loop"]) is not bool:
        problems.append(f'{where}: "loop" must be true or false, found {_show(sound["loop"])}')
    if "loudness" in sound and not (_number(sound["loudness"]) and LOUDNESS_RANGE[0] <= sound["loudness"] <= LOUDNESS_RANGE[1]):
        problems.append(f'{where}: "loudness" must be a number of LUFS from {LOUDNESS_RANGE[0]:g} to {LOUDNESS_RANGE[1]:g}, found {_show(sound["loudness"])}')
    if "series" in sound and not (type(sound["series"]) is int and 1 <= sound["series"] <= MOST_SERIES):
        problems.append(f'{where}: "series" must be a whole number from 1 to {MOST_SERIES} (how many variants are approved together), found {_show(sound["series"])}')
    if "voice" in sound:
        problems += voice_problems(sound["voice"], f'{where}: "voice"')
    return problems


#: What a voice says of itself (the "voice" of a sound): who speaks ("description"), the line that every candidate says ("text"), the language of the line if
#: it matters to the voice service ("language", a tag such as "en" or "pt-BR"), how many candidates a round has ("candidates") and, for the recipe's own check of
#: the pitch, the band the median pitch should fall in ("band", written as the "with" of the check sound-pitch: "between_hz": [low, high], or "around_hz" and
#: "semitones"; "most_spread" too). A voice is made by a command of the project: KeepCool never runs a voice model, and never makes a voice speak.
VOICE_KEYS = ("description", "text", "language", "candidates", "band")
MOST_VOICE_TEXT = 2000
MOST_CANDIDATES = 32
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}\Z")


def voice_problems(voice: Any, where: str) -> list[str]:
    """What is wrong with a voice: an object with a description and a text (both required, as they are what a candidate is made from and measured against),
    and, if it says them, a language, a number of candidates and a band of pitch."""
    if not isinstance(voice, dict):
        return [f"{where} must be an object, found {_spell(voice)}"]
    problems = [f'{where}: "{name}" is not a field of a voice ({", ".join(VOICE_KEYS)})' for name in voice if name not in VOICE_KEYS]
    for name, what in (("description", "who speaks: age, timbre, character"), ("text", "the line that every candidate says")):
        value = voice.get(name)
        if not _has_text(value) or len(value) > MOST_VOICE_TEXT:
            problems.append(f'{where}: "{name}" must be a text with something in it ({what}) of at most {MOST_VOICE_TEXT} characters, found {_brief(value)}')
    if "language" in voice and not (isinstance(voice["language"], str) and _LANGUAGE_TAG.match(voice["language"])):
        problems.append(f'{where}: "language" must be a language tag such as "en" or "pt-BR", found {_show(voice["language"])}')
    if "candidates" in voice and not (type(voice["candidates"]) is int and 1 <= voice["candidates"] <= MOST_CANDIDATES):
        problems.append(f'{where}: "candidates" must be a whole number from 1 to {MOST_CANDIDATES}, found {_show(voice["candidates"])}')
    if "band" in voice:
        problems += ownchecks.pitch_band_problems(voice["band"], f'{where}: "band"')
    return problems


def voice_band_hz(band: dict) -> "tuple[float, float]":
    """The band of a voice in Hz, (low, high), from "between_hz" or from "around_hz" plus or minus "semitones" (1 if not said), as the check sound-pitch reads it."""
    if "between_hz" in band:
        return float(band["between_hz"][0]), float(band["between_hz"][1])
    factor = 2 ** (band.get("semitones", 1.0) / 12.0)
    return band["around_hz"] / factor, band["around_hz"] * factor


def pitch_spread(p10_hz: Any, p90_hz: Any) -> "float | None":
    """The spread of a pitch in semitones between its 10th and its 90th percentile; None if either is missing or not above 0."""
    if not (_number(p10_hz) and _number(p90_hz)) or p10_hz <= 0 or p90_hz < p10_hz:
        return None
    return round(12.0 * math.log2(p90_hz / p10_hz), 3)


#: How a sound says where it came from, under "provenance" in the item of a round (and, for a sound that a command of the project made or that
#: sits in a folder, in a file of the kind "provenance": see read_provenance()). The shape is open on purpose: what is common to every way of making
#: a sound is "version" (of this shape) and "generator" (who made it, a name); the rest depends on the generator, and a generator that is not known
#: here is only checked for those two and for the fields that every shape shares. For "comfyui": the workflow (its name, and its SHA-256 if known),
#: the model files it loaded (each with its SHA-256 if it was known), the parameters it was given, the seed, and the words it was asked with. For a
#: command of the project, a folder or any other maker: "generator_version", the "parameters" and "seed" it used, and the "layers" it put the sound
#: together from, each {"source", "file", "license", "address"}, which say whose sound it is and where it was had.
#:
#: A layer says which kind it is, under "kind": "made" (the maker produced it itself: a synthesis, a procedural layer, a recording made for the project) or
#: "taken" (it comes from somewhere else: a sample library, a download). A made layer is complete with its "source" and "license"; a taken one also needs the
#: "file" it was taken from and the "address" where it was had. A layer with no "kind" is taken, as every layer was before the kind existed.
#:
#: Version 1 had the generator and the shape of "comfyui". Version 2 adds "generator_version" and "layers"; version 3 adds the "kind" of a layer. What was
#: valid in an earlier version is valid in the later ones, and a provenance that does not use the new fields is still written as the earlier version, so
#: that an older KeepCool reads it.
PROVENANCE_VERSION = 3
LAYER_FIELDS = ("source", "file", "license", "address")
LAYER_KINDS = ("made", "taken")
LAYER_FIELDS_OF = {"made": ("source", "license"), "taken": LAYER_FIELDS}
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def provenance_version(provenance: dict) -> int:
    """The oldest version of the provenance that can say what this one says: 3 if a layer says its kind, 2 if it has layers or the version of its generator, else 1."""
    if _says_kind(provenance):
        return 3
    return 2 if "layers" in provenance or "generator_version" in provenance else 1


def _says_kind(provenance: dict) -> bool:
    """Whether a layer of the provenance says "made" or "taken": any other "kind" in a layer is a field of somebody else's, which is kept and not looked at."""
    layers = provenance.get("layers")
    return isinstance(layers, list) and any(isinstance(layer, dict) and layer.get("kind") in LAYER_KINDS for layer in layers)


def relabeled(provenance: Any) -> Any:
    """The provenance as it is written down: version 3 if a layer says "made" or "taken" and the label says an earlier version (the kind has a meaning only in
    version 3, so what says it is that version whatever it was labelled), otherwise the provenance itself. Applied at every entry of a provenance into a round."""
    if isinstance(provenance, dict) and type(provenance.get("version")) is int and provenance["version"] in (1, 2) and _says_kind(provenance):
        return {**provenance, "version": 3}
    return provenance


def _layers_problems(layers: Any, where: str, kinds: bool = True) -> list[str]:
    """The layers of a sound: a list of objects, each field that is there a text, and a "kind" that is there one of LAYER_KINDS. That a layer says all it
    needs for its kind is not a problem of the shape but a gap that a check marks (provenance_gaps), so that a sound with a layer that says too little is
    still taken into a round."""
    if not isinstance(layers, list) or not all(isinstance(layer, dict) for layer in layers):
        return [f'{where}: "layers" must be a list of objects {{"kind", "source", "file", "license", "address"}}, found {_show(layers)}']
    problems = [
        f'{where}: "{name}" of layer {position} must be a text, found {_show(layer[name])}'
        for position, layer in enumerate(layers, 1)
        for name in (*LAYER_FIELDS, *(("kind",) if kinds else ()))
        if name in layer and not isinstance(layer[name], str)
    ]
    problems += [
        f'{where}: "kind" of layer {position} must be one of {", ".join(LAYER_KINDS)}, found {_show(layer["kind"])}'
        for position, layer in enumerate(layers, 1)
        if kinds and isinstance(layer.get("kind"), str) and layer["kind"] not in LAYER_KINDS
    ]
    return problems


def provenance_problems(provenance: Any, where: str = 'field "provenance"') -> list[str]:
    """What is wrong with the provenance of a sound. A later version, or another generator, adds fields: they are kept and not looked at."""
    if not isinstance(provenance, dict):
        return [f"{where} must be an object, found {_spell(provenance)}"]
    problems = []
    version = provenance.get("version")
    if type(version) is not int or version < 1:
        problems.append(f'{where}: "version" must be a whole number from 1 up, found {_show(version)}')
    elif version > PROVENANCE_VERSION:
        problems.append(f'{where}: written in version {version} of the provenance, but this KeepCool reads up to version {PROVENANCE_VERSION}. Update the KeepCool plugin')
    if not _has_text(provenance.get("generator")):
        problems.append(f'{where}: "generator" must be a text with something in it (who made the sound), found {_show(provenance.get("generator"))}')
    elif provenance["generator"] == "comfyui":
        workflow = provenance.get("workflow")
        if not (isinstance(workflow, dict) and _has_text(workflow.get("name")) and ("sha256" not in workflow or (isinstance(workflow["sha256"], str) and _SHA.match(workflow["sha256"])))):
            problems.append(f'{where}: "workflow" must be {{"name": the workflow, "sha256": its fingerprint if known}}, found {_show(workflow)}')
        models = provenance.get("models")
        if not (isinstance(models, list) and all(isinstance(each, dict) and _has_text(each.get("file")) and ("sha256" not in each or (isinstance(each["sha256"], str) and _SHA.match(each["sha256"]))) for each in models)):
            problems.append(f'{where}: "models" must be a list of {{"file": the model file, "sha256": its fingerprint if known}}, found {_show(models)}')
        if not isinstance(provenance.get("parameters"), dict):
            problems.append(f'{where}: "parameters" must be an object, found {_show(provenance.get("parameters"))}')
        if type(provenance.get("seed")) is not int or not 0 <= provenance["seed"] <= LARGEST_SEED:
            problems.append(f'{where}: "seed" must be a whole number from 0 to {LARGEST_SEED}, found {_show(provenance.get("seed"))}')
    else:  # the other makers say these only if they have them; a seed that is there must be one
        if "parameters" in provenance and not isinstance(provenance["parameters"], dict):
            problems.append(f'{where}: "parameters" must be an object, found {_show(provenance["parameters"])}')
        if "seed" in provenance and (type(provenance["seed"]) is not int or not 0 <= provenance["seed"] <= LARGEST_SEED):
            problems.append(f'{where}: "seed" must be a whole number from 0 to {LARGEST_SEED}, found {_show(provenance["seed"])}')
    for name in ("prompt", "negative", "comfyui", "generator_version"):
        if name in provenance and not isinstance(provenance[name], str):
            problems.append(f'{where}: "{name}" must be a text, found {_show(provenance[name])}')
    if "layers" in provenance:
        problems += _layers_problems(provenance["layers"], where, kinds=provenance.get("version") == PROVENANCE_VERSION or _says_kind(provenance))  # an earlier version has no kind to judge
    return problems


def provenance_gaps(provenance: Any, by_command: bool = False) -> list[str]:
    """What a provenance lacks to say where a sound came from, in words, one entry for each thing missing; empty if it is complete.

    Every provenance has a generator. Of "comfyui" the workflow (its name), the model files (at least one) and the seed are needed. Of any other maker
    (a command of the project, a folder) at least one layer, and every layer says what its kind needs (LAYER_FIELDS_OF): source and licence for a layer that
    the maker made itself, and also the file and the address for one taken from somewhere (a layer that does not say its kind is taken). A sound that a
    command of the project made (by_command: the job gave it a seed) must say that seed too. This is what the check "sound-provenance" marks; it is not
    what makes a provenance valid (provenance_problems), so a sound with gaps is still taken and judged.
    """
    if not isinstance(provenance, dict):
        return ["provenance"]
    gaps = []
    generator = provenance.get("generator")
    if not _has_text(generator):
        gaps.append("generator")
    if generator == "comfyui":
        workflow = provenance.get("workflow")
        if not (isinstance(workflow, dict) and _has_text(workflow.get("name"))):
            gaps.append("workflow")
        if not (isinstance(provenance.get("models"), list) and provenance["models"]):
            gaps.append("models")
        if type(provenance.get("seed")) is not int:
            gaps.append("seed")
        return gaps
    if by_command and type(provenance.get("seed")) is not int:
        gaps.append("seed")
    layers = provenance.get("layers")
    if not (isinstance(layers, list) and layers):
        return [*gaps, "layers"]
    for position, layer in enumerate(layers, 1):
        if not isinstance(layer, dict):
            gaps.append(f"layer {position}")
            continue
        named = layer["source"] if _has_text(layer.get("source")) else (layer["file"] if _has_text(layer.get("file")) else None)
        needed = LAYER_FIELDS_OF[layer["kind"]] if layer.get("kind") in LAYER_KINDS else LAYER_FIELDS
        gaps += [f"layer {position}{f' ({named})' if named else ''}: {name}" for name in needed if not _has_text(layer.get(name))]
    return gaps


def provenance_file_problem(document: dict) -> "str | None":
    """A file of the kind "provenance": the provenance of a sound, with the envelope of a data file around it. Its "version" is the version of the shape."""
    found = provenance_problems({name: value for name, value in document.items() if name != "format"}, "the provenance")
    return "; ".join(found) or None


def read_provenance(path: "str | os.PathLike[str]") -> dict:
    """The provenance in a file of the kind "provenance", as an item of a round carries it (without the envelope's "format"). FormatError if it is not sound."""
    found = {name: value for name, value in read(path, "provenance").items() if name != "format"}
    found["version"] = provenance_version(found)  # read() brings it up to the current version; what it says is what the oldest version can say, as when it is written
    return found


def _sound_fields(document: dict) -> dict:
    """The fields of a recipe or of one of its subjects that say what sound it is."""
    return {name: document[name] for name in SOUND_KEYS if name in document}


def _recipe_needs_two(document: dict) -> bool:
    """Version 2 of the recipe is only needed by a recipe of sounds. Whether a recipe makes sounds is decided by its workflow (see recipes.py), which a
    project may have written itself; the ones that come with KeepCool are known here, and a recipe on any other is written in version 1, which reads as well."""
    return document.get("workflow") in SOUND_WORKFLOWS or "generator" in document


#: A recipe of sounds may be made by a command of the project instead of a workflow of ComfyUI: {"generator": {"command": "<name of a command of keepcool.json>"}}.
#: The command is the one that rounds and checks already have (a line, and the folder it runs in), approved once on a machine like any other (trust.py).
def generator_problems(generator: Any) -> list[str]:
    """What is wrong with the "generator" of a recipe: an object that names one command of keepcool.json, and nothing else."""
    if not isinstance(generator, dict):
        return [f'field "generator" must be an object like {{"command": "make-sfx"}}, found {_spell(generator)}']
    problems = [f'field "generator" has "{name}", which is not "command"' for name in generator if name != "command"]
    if not _has_text(generator.get("command")) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", generator["command"]):
        problems.append(f'field "generator" needs a "command": the name of a command declared in keepcool.json (letters, digits, dots, dashes and underscores), found {_show(generator.get("command"))}')
    return problems


def style_problem(document: dict) -> "str | None":
    """A style has the words it adds to a prompt, and may add words to the negative, parameters and a palette."""
    problems = parameters_problems(document["parameters"], 'field "parameters"') if "parameters" in document else []
    if "palette" in document and not all(_has_text(colour) for colour in document["palette"]):
        problems.append(f'field "palette" must be a list of colours written as texts, found {_show(document["palette"])}')
    if "pixel" in document:
        problems += pixel_problems(document["pixel"])
    return "; ".join(problems) or None


def _subject_problems(position: int, subject: dict, nodes: "dict | None") -> list[str]:
    where = f'"subjects"[{position}]'
    problems = [f'{where}: field "{name}" is missing or is not a text with something in it' for name in ("name", "prompt") if not _has_text(subject.get(name))]
    if "negative" in subject and not isinstance(subject["negative"], str):
        problems.append(f'{where}: field "negative" must be a text, found {_spell(subject["negative"])}')
    if "style" in subject and not _has_text(subject["style"]):
        problems.append(f'{where}: field "style" must be the name of a style, found {_show(subject["style"])}')
    if "seeds" in subject:
        problems += seeds_problems(subject["seeds"], f'{where}: field "seeds"')
    if "parameters" in subject:
        problems += parameters_problems(subject["parameters"], f'{where}: field "parameters"', nodes)
    if "pixel" in subject:
        problems += pixel_problems(subject["pixel"], f'{where}: field "pixel"')
    return problems


def _says_candidates(document: dict, subject: dict) -> bool:
    """Whether the recipe or the subject says how many candidates a voice has, which is then how many seeds it needs (1, 2, ...)."""
    return any(isinstance(source.get("voice"), dict) and "candidates" in source["voice"] for source in (subject, document))


def recipe_problem(document: dict) -> "str | None":
    """A recipe says its family and workflow, and has subjects that are whole, no name twice, and seeds for each of them."""
    problems = [f'field "{name}" must be a text with something in it' for name in ("family", "workflow") if name in document and not _has_text(document[name])]
    if "generator" in document:
        problems += generator_problems(document["generator"])
    if "generator" in document and "workflow" in document:
        problems.append('a recipe is made by a workflow of ComfyUI ("workflow") or by a command of the project ("generator"), not both')
    elif "generator" not in document and "workflow" not in document:
        problems.append('a recipe needs a "workflow" of ComfyUI, or a "generator" (a command of the project that makes the sounds)')
    if "style" in document and not _has_text(document["style"]):
        problems.append(f'field "style" must be the name of a style, found {_show(document["style"])}')
    nodes = document.get("nodes", {})
    if "nodes" in document:
        problems += _linked_problems(nodes)
        nodes = nodes if isinstance(nodes, dict) else {}
    named = None if "generator" in document else nodes  # the parameters of a command are its own: any name is fine, where a workflow has places for the names it knows
    if "parameters" in document:
        problems += parameters_problems(document["parameters"], 'field "parameters"', named)
    if "seeds" in document:
        problems += seeds_problems(document["seeds"], 'field "seeds"')
    if "pixel" in document:
        problems += pixel_problems(document["pixel"])
    if "models" in document and not all(_has_text(name) for name in document["models"]):
        problems.append(f'field "models" must be a list of file names, found {_show(document["models"])}')
    if "vram_gb" in document and not (_number(document["vram_gb"]) and 0 < document["vram_gb"] <= MOST_VRAM_GB):
        problems.append(f'field "vram_gb" must be a number of GiB of video memory, more than 0 and at most {MOST_VRAM_GB}, found {_show(document["vram_gb"])}')
    if not document["subjects"]:
        problems.append('field "subjects" needs at least one subject')
    names: "dict[Any, list[int]]" = {}
    for position, subject in enumerate(document["subjects"]):
        problems += _subject_problems(position, subject, named)
        if _has_text(subject.get("name")):
            names.setdefault(subject["name"].strip().casefold(), []).append(position)
        if "seeds" not in subject and "seeds" not in document and not _says_candidates(document, subject):
            problems.append(f'"subjects"[{position}]: no seeds: the subject or the recipe needs "seeds" (or, for a voice, "candidates")')
    problems += [
        f'subject {_show(document["subjects"][places[0]]["name"])} is used {"twice" if len(places) == 2 else f"{len(places)} times"}, in ' + " and ".join(f'"subjects"[{place}]' for place in places)
        for places in names.values()
        if len(places) > 1
    ]
    return "; ".join(problems) or None


# Generation: the plan that a person said yes to, and the run that follows it

#: The id of a plan: the time it was made, and four hexadecimal digits so that two made in the same second differ. It is the name of its folder.
PLAN_ID = re.compile(r"plan-[0-9]{14}-[0-9a-f]{4}\Z")
_CLIENT_NAME = re.compile(r"[A-Za-z0-9]{1,32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")

#: What one pass of a run is (the first one draws what the plan says, each later one draws again some items of a round), where it is, and where each of its items is.
PASS_ACTIONS = ("run", "redo")

#: How many drawings of a subject a plan allows, the first one and the redoing (it is generate.PASSES_ALLOWED), and so what its "at_most" is for each image.
PLAN_PASSES = 3
PASS_STATES = ("running", "stopped", "done", "abandoned")
ITEM_STATES = ("waiting", "queued", "done", "failed")


def plan_problem(document: dict) -> "str | None":
    """A plan is whole: its id, as many jobs as it says it has images, a ceiling that is not under them, and the fingerprints that a yes is checked against."""
    problems = []
    if not PLAN_ID.match(document["id"]):
        problems.append(f'field "id" must be "plan-", fourteen digits, a dash and four hexadecimal digits, found {_show(document["id"])}')
    images, at_most = document["images"], document["at_most"]
    if images < 1:
        problems.append(f'field "images" must be at least 1, found {images}')
    elif len(document["jobs"]) != images:
        problems.append(f'field "images" says {images} and "jobs" has {len(document["jobs"])}')
    if at_most != images * PLAN_PASSES:
        problems.append(f'field "at_most" is {at_most}, and it is the images times the passes a plan allows: {images} images times {PLAN_PASSES}')
    if not all(_has_text(subject) for subject in document["subjects"]):
        problems.append('field "subjects" must be a list of names, each a text with something in it')
    items: "dict[Any, int]" = {}
    for position, job in enumerate(document["jobs"]):
        items[job.get("item")] = items.get(job.get("item"), 0) + 1
        if not _has_text(job.get("item")) or type(job.get("seed")) is not int:
            problems.append(f'"jobs"[{position}] needs an "item" that is a text and a "seed" that is a whole number')
    problems += [f'the item {_show(name)} is in "jobs" {number} times' for name, number in items.items() if number > 1]
    for name, value in (("digest", document["digest"]), *(("digests." + part, each) for part, each in document["digests"].items())):
        if not isinstance(value, str) or not _DIGEST.match(value):
            problems.append(f'field "{name}" must be a SHA-256 in hex, found {_show(value)}')
    return "; ".join(problems) or None


def _pass_problems(position: int, one: dict) -> list[str]:
    where = f'"passes"[{position}]'
    problems = []
    if one.get("number") != position + 1 or type(one.get("number")) is not int:
        problems.append(f'{where}: "number" must be {position + 1}, the passes being numbered from 1 in order, found {_show(one.get("number"))}')
    for name, choices in (("action", PASS_ACTIONS), ("state", PASS_STATES)):
        if one.get(name) not in choices:
            problems.append(f'{where}: "{name}" must be one of {", ".join(choices)}, found {_show(one.get(name))}')
    for name in ("label", "round", "started", "finished", "digest", "of"):
        if name in one and not isinstance(one[name], str):
            problems.append(f'{where}: "{name}" must be a text, found {_show(one[name])}')
    if "servers" in one and not (isinstance(one["servers"], dict) and all(_has_text(name) and isinstance(each, dict) for name, each in one["servers"].items())):
        problems.append(f'{where}: "servers" must be an object that has, for each server that this run started, an object, found {_show(one["servers"])}')
    jobs = one.get("jobs")
    if not isinstance(jobs, list) or not all(isinstance(each, dict) and _has_text(each.get("item")) for each in jobs):
        problems.append(f'{where}: "jobs" must be a list of jobs, each an object with an "item" that is a text' + (f", found {_show(jobs)}" if not isinstance(jobs, list) else ""))
    items = one.get("items")
    if not isinstance(items, list) or not all(isinstance(each, dict) for each in items):
        return problems + [f'{where}: "items" must be a list of objects']
    for number, each in enumerate(items):
        there = f'{where} "items"[{number}]'
        if not _has_text(each.get("item")):
            problems.append(f'{there}: "item" must be a text with something in it')
        if each.get("state") not in ITEM_STATES:
            problems.append(f'{there}: "state" must be one of {", ".join(ITEM_STATES)}, found {_show(each.get("state"))}')
        for name in ("file", "small"):
            if name in each and not is_project_path(each[name]):
                problems.append(f'{there}: "{name}" must be a path inside the folder of the plan, found {_show(each[name])}')
        for name in ("job", "reason"):
            if name in each and not isinstance(each[name], str):
                problems.append(f'{there}: "{name}" must be a text, found {_show(each[name])}')
        if "seed" in each and type(each["seed"]) is not int:
            problems.append(f'{there}: "seed" must be a whole number, found {_show(each["seed"])}')
        for name in ("server", "version"):  # the server of the list that took the job, and the version of ComfyUI that drew the picture
            if name in each and not _has_text(each[name]):
                problems.append(f'{there}: "{name}" must be a text with something in it, found {_show(each[name])}')
        if each.get("state") == "done" and "file" not in each:
            problems.append(f'{there}: an item that is done says its "file"')
    return problems


def run_problem(document: dict) -> "str | None":
    """The state of a run: the plan it belongs to, the name its jobs carry on the server, and where each item of each pass is."""
    problems = []
    if not PLAN_ID.match(document["plan"]):
        problems.append(f'field "plan" must be the id of a plan, found {_show(document["plan"])}')
    if not _CLIENT_NAME.match(document["client"]):
        problems.append(f'field "client" must be 1 to 32 letters and digits, found {_show(document["client"])}')
    runner = document.get("runner")
    if runner is not None and not (type(runner.get("pid")) is int and isinstance(runner.get("began"), str) and _has_text(runner.get("token"))):
        problems.append('field "runner" must say the "pid" (a whole number), when the process "began" (a text) and a "token" (a text)')
    for position, one in enumerate(document["passes"]):
        problems += _pass_problems(position, one)
    for position, entry in enumerate(document.get("sent", [])):
        if type(entry.get("pass")) is not int or entry["pass"] < 1 or not _has_text(entry.get("item")) or not isinstance(entry.get("job"), str) or not isinstance(entry.get("out", ""), str) or not isinstance(entry.get("server", ""), str) or entry.get("cut", True) is not True:
            problems.append(f'"sent"[{position}] must say the "pass" (a whole number from 1), the "item" and the "job" that was sent (texts), and may say in "out" (a text) why it surely made nothing, in "server" (a text) which server of the list it was sent to, and with "cut" (true) that a stop came while it was being sent')
    honours = document.get("honours", {})
    if isinstance(honours, dict):  # each server and the version of ComfyUI it had then
        wrong = not all(_has_text(one) for one in [*honours, *honours.values()])
    else:  # the first form, a list of the servers alone: it is read, and not trusted without a version
        wrong = not all(_has_text(one) for one in honours) or len(set(honours)) != len(honours)
    if wrong:
        problems.append('field "honours" must give, for each server that kept the number of a job that was sent to it (by its name in the list, or by its address), the version of ComfyUI it had then (texts)')
    ignores = document.get("ignores", {})
    if not isinstance(ignores, dict) or not all(_has_text(one) for one in [*ignores, *ignores.values()]):
        problems.append('field "ignores" must give, for each server that answered a job that was sent to it under another number, the version of ComfyUI it had then (texts)')
    return "; ".join(problems) or None


def methodsview_problem(document: dict) -> "str | None":
    """The page that compares the methods: each picture has a cell for every method, a picture made small or the reason there is none, and every file is inside the page."""
    problems = []
    names = [each.get("name") for each in document["methods"]]
    if not all(_has_text(name) for name in names) or len(set(names)) != len(names):
        problems.append('"methods" must name each method once')
    if not all(_has_text(each.get("description")) for each in document["methods"]):
        problems.append('each of the "methods" needs a "description"')
    for position, subject in enumerate(document["subjects"]):
        there = f'"subjects"[{position}]'
        if not all(_has_text(subject.get(name)) for name in ("id", "name")) or not (isinstance(subject.get("original"), str) and is_project_path(subject["original"])):
            problems.append(f'{there}: needs an "id", a "name" and the "original", a file of the page')
        cells = subject.get("cells")
        if not isinstance(cells, list) or [cell.get("method") if isinstance(cell, dict) else object() for cell in cells] != names:
            problems.append(f'{there}: "cells" must have one cell for each method, in the order of "methods"')
            continue
        for cell in cells:
            if ("file" in cell) == ("refused" in cell):
                problems.append(f'{there}: the cell of {cell["method"]} says either its "file" or why it was "refused"')
            elif "file" in cell and not (isinstance(cell["file"], str) and is_project_path(cell["file"])):
                problems.append(f'{there}: the "file" of {cell["method"]} must be a file of the page')
            elif "refused" in cell and not _has_text(cell["refused"]):
                problems.append(f'{there}: the reason {cell["method"]} refused must be a text')
            elif any(name in cell and (type(cell[name]) is not int or cell[name] < 1) for name in ("w", "h", "c")):
                problems.append(f'{there}: the size and the colours of {cell["method"]} must be whole numbers')
    return "; ".join(problems) or None


#: What a style or a recipe may say about the pixel art chain, under "pixel". Each step has its options, each with the rule its value follows.
PIXEL_STEPS = ("background", "subject", "reduce", "palette", "clean")
PIXEL_ANCHORS = ("bottom", "center", "top")
_PIXEL_OPTIONS: "dict[str, dict[str, tuple]]" = {
    "background": {
        "tolerance": ("number", 0.001, 1),
        "uniform": ("number", 0.1, 1),
        "colours": ("hexes",),
        "max_colours": ("integer", 1, 8),
        "holes": ("boolean",),
        "soft": ("integer", 0, 8),
        "min_hole": ("integer", 1, 100000),
    },
    "subject": {"alpha_min": ("integer", 1, 255), "share": ("number", 0, 1), "dust": ("number", 0, 0.05), "keep": ("choice", ("all", "largest"))},
    "reduce": {
        "method": ("method",),
        "alpha_threshold": ("alpha",),
        "colours": ("integer", 1, 16),
        "min_coverage": ("number", 0.01, 1),
        "min_cell": ("number", 2, 64),
        "max_cell": ("number", 3, 256),
        "min_confidence": ("number", 0, 1),
    },
    "palette": {"colours": ("hexes_or_style",), "materials": ("materials",), "count": ("integer", 1, 256), "dither": ("boolean",), "zone": ("integer", 1, 64)},
    "clean": {"isolated": ("boolean",), "edges": ("boolean",), "outline": ("outline",), "darker_by": ("number", 0.05, 1), "same_within": ("number", 0, 0.5)},
}
_HEX_COLOUR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")
MOST_PIXEL_SIDE = 2048


def _is_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX_COLOUR.match(value))


def _pixel_value_problem(where: str, rule: tuple, value: Any) -> "str | None":
    kind = rule[0]
    if kind in ("number", "integer"):
        ok = (type(value) is int or (kind == "number" and type(value) is float and math.isfinite(value))) and rule[1] <= value <= rule[2]
        return None if ok else f'{where} must be {"a whole number" if kind == "integer" else "a number"} from {rule[1]} to {rule[2]}, found {_show(value)}'
    if kind == "boolean":
        return None if type(value) is bool else f"{where} must be true or false, found {_show(value)}"
    if kind == "choice":
        return None if value in rule[1] else f'{where} must be one of {", ".join(rule[1])}, found {_show(value)}'
    if kind == "alpha":
        ok = value is None or (type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 255)
        return None if ok else f"{where} must be a number from 0 to 255, or null to keep the alpha as it comes, found {_show(value)}"
    if kind in ("hexes", "hexes_or_style"):
        if kind == "hexes_or_style" and value == "style":
            return None
        ok = isinstance(value, list) and bool(value) and all(_is_hex(item) for item in value)
        or_style = ', or "style" for the palette of the style' if kind == "hexes_or_style" else ""
        return None if ok else f"{where} must be a list of colours written like #c0392b{or_style}, found {_show(value)}"
    if kind == "materials":
        ok = isinstance(value, dict) and bool(value) and all(_has_text(name) and isinstance(group, list) and bool(group) and all(_is_hex(item) for item in group) for name, group in value.items())
        return None if ok else f"{where} must say each material with a list of colours, like {{\"cloth\": [\"#c0392b\"]}}, found {_show(value)}"
    if kind == "outline":
        return None if value is False or value == "darker" or _is_hex(value) else f'{where} must be false, "darker" or a colour like #202020, found {_show(value)}'
    if kind == "method":
        if isinstance(value, dict):
            return None if set(value) == {"command"} and _has_text(value["command"]) else f'{where} may also be {{"command": the name of a command of the project}}, found {_show(value)}'
        return None if _has_text(value) else f"{where} must be the name of a method, found {_show(value)}"
    return None


def _pixel_step_problems(where: str, name: str, step: Any) -> list[str]:
    """One step: false (off), true (on, as it is), {"command": the name of a command of the project} (a command takes its place), or its options."""
    if step is True or step is False or step is None:
        return []
    if not isinstance(step, dict):
        return [f"{where} must be true, false or an object, found {_show(step)}"]
    if "command" in step:
        return [] if set(step) == {"command"} and _has_text(step["command"]) else [f'{where}: a command is written alone, {{"command": the name of a command of the project}}']
    problems = []
    options = _PIXEL_OPTIONS[name]
    for key, value in step.items():
        if key not in options:
            problems.append(f'{where} has no option "{key}"; the options of {name} are {", ".join(options)}')
            continue
        problem = _pixel_value_problem(f'{where} option "{key}"', options[key], value)
        if problem:
            problems.append(problem)
    if name == "palette" and len([key for key in ("colours", "materials", "count") if key in step]) != 1:
        problems.append(f'{where} needs one of "colours", "materials" and "count", and only one')
    return problems


def pixel_problems(pixel: Any, where: str = 'field "pixel"', nested: bool = True) -> list[str]:
    """What is wrong with the settings of the pixel art chain of a style, a recipe or a subject.

    size (width and height, one or both, each up to MOST_PIXEL_SIDE), margin (a number of pixels, or left, top, right and bottom), anchor, steps
    (each of PIXEL_STEPS), methods ({"default": name, "families": {family: name}}: the method the person chose), and families, which says
    all of this again for a family (not inside a family).
    """
    if not isinstance(pixel, dict):
        return [f"{where} must be an object, found {_show(pixel)}"]
    problems = []
    for key in pixel:
        if key not in ("size", "margin", "anchor", "steps", "methods") + (("families",) if nested else ()):
            problems.append(f'{where} has no setting "{key}"')
    size = pixel.get("size")
    if "size" in pixel:
        if not isinstance(size, dict) or not size or set(size) - {"width", "height"}:
            problems.append(f'{where} "size" must be {{"height": 32}} or {{"width": 32, "height": 32}}, found {_show(size)}')
        else:
            problems += [f'{where} "size" {name} must be a whole number from 1 to {MOST_PIXEL_SIDE}, found {_show(value)}' for name, value in size.items() if type(value) is not int or not 1 <= value <= MOST_PIXEL_SIDE]
    margin = pixel.get("margin")
    if "margin" in pixel:
        sides = ("left", "top", "right", "bottom")
        if type(margin) is int:
            ok = 0 <= margin <= 256
        else:
            ok = isinstance(margin, dict) and not set(margin) - set(sides) and all(type(value) is int and 0 <= value <= 256 for value in margin.values())
        if not ok:
            problems.append(f'{where} "margin" must be a number of pixels, or an object with {", ".join(sides)}, found {_show(margin)}')
    if "anchor" in pixel and pixel["anchor"] not in PIXEL_ANCHORS:
        problems.append(f'{where} "anchor" must be one of {", ".join(PIXEL_ANCHORS)}, found {_show(pixel["anchor"])}')
    if "steps" in pixel:
        steps = pixel["steps"]
        if not isinstance(steps, dict):
            problems.append(f'{where} "steps" must be an object, found {_show(steps)}')
        else:
            for name, step in steps.items():
                if name not in PIXEL_STEPS:
                    problems.append(f'{where} "steps" has no step "{name}"; the steps are {", ".join(PIXEL_STEPS)}')
                else:
                    problems += _pixel_step_problems(f'{where} step "{name}"', name, step)
    if "methods" in pixel:
        methods = pixel["methods"]
        if not isinstance(methods, dict) or set(methods) - {"default", "families"}:
            problems.append(f'{where} "methods" must be {{"default": a method, "families": {{a family: a method}}}}, found {_show(methods)}')
        else:
            if "default" in methods and not _has_text(methods["default"]):
                problems.append(f'{where} "methods" "default" must be the name of a method, found {_show(methods["default"])}')
            families = methods.get("families", {})
            if not isinstance(families, dict) or not all(_has_text(name) and _has_text(method) for name, method in families.items()):
                problems.append(f'{where} "methods" "families" must say a method for each family, found {_show(families)}')
    if "families" in pixel:
        families = pixel["families"]
        if not isinstance(families, dict):
            problems.append(f'{where} "families" must be an object, found {_show(families)}')
        else:
            for name, inside in families.items():
                problems += pixel_problems(inside, f'{where} family "{name}"', nested=False)
    return problems


# What the export of an animation needs: the fields a project writes on its items, the "export" section of the config, and the sheet.

#: The longest name a signal may have, and the longest time one frame of a sheet may stay (the same as a round allows).
LONGEST_SIGNAL = 64
LONGEST_FRAME_MS = 60_000

#: The most columns a sheet may be asked to have.
MOST_COLUMNS = 1024

#: The descriptions of a sheet that an export may write next to it, for tools that read sprite sheets (see sheetformats.py).
EXPORT_FORMATS = ("godot", "aseprite")


def export_formats_problem(value: Any) -> "str | None":
    """What is wrong with a list of the formats to write next to the sheet (the "formats" of the export section); None if it is fine. The list may be empty."""
    if not isinstance(value, list) or not all(isinstance(one, str) for one in value):
        return f"must be a list of names from {', '.join(EXPORT_FORMATS)}, found {_brief(value)}"
    unknown = [one for one in value if one not in EXPORT_FORMATS]
    if unknown:
        return f"has {_brief(unknown[0])}, which is not one of {', '.join(EXPORT_FORMATS)}"
    if len(set(value)) != len(value):
        return "names a format twice"
    return None


def _signal_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= LONGEST_SIGNAL and not any(ord(letter) < 32 or ord(letter) == 127 for letter in value)


def animation_fields_problems(entry: dict, count: "int | None") -> list[str]:
    """What is wrong with "loop" and "signals", the fields a project may write on an animation for the export; empty if they are fine or not there.

    "loop" is true or false. "signals" is a list of {"frame", "name"}: a frame of the animation, counted from 0, and a short text
    for what the product should do there. count is the number of frames; None means the entry is not an animation, which has neither field.
    """
    problems: list[str] = []
    if ("loop" in entry or "signals" in entry) and count is None:
        return ['"loop" and "signals" go with an animation, and this is not one']
    if "loop" in entry and type(entry["loop"]) is not bool:
        problems.append(f'field "loop" must be true or false, found {_show(entry["loop"])}')
    if "signals" in entry:
        signals = entry["signals"]
        if not isinstance(signals, list):
            problems.append(f'field "signals" must be an array, found {_spell(signals)}')
        else:
            for position, signal in enumerate(signals):
                where = f'field "signals"[{position}]'
                if not isinstance(signal, dict):
                    problems.append(f"{where} must be an object like {{\"frame\": 3, \"name\": \"hit\"}}, found {_show(signal)}")
                    continue
                if type(signal.get("frame")) is not int or not 0 <= signal["frame"] < (count or 0):
                    problems.append(f'{where}: "frame" must be a whole number from 0 to {(count or 0) - 1} (the animation has {count} frames), found {_show(signal.get("frame"))}')
                if not _signal_name(signal.get("name")):
                    problems.append(f'{where}: "name" must be a text of 1 to {LONGEST_SIGNAL} characters, with no control characters, found {_brief(signal.get("name"))}')
    return problems


#: What the export of approved sounds may be asked: the file format (OGG Vorbis, MP3 or WAV), the bits of a WAV, mono or stereo, a sample rate, and a
#: target loudness with the true-peak ceiling that the gain may not pass (see soundexport.py). The ceiling is -1 dBTP when not said.
SOUND_FORMATS = ("ogg", "mp3", "wav")
SOUND_BITS = (16, 24)
SOUND_CHANNELS = ("mono", "stereo")
SOUND_RATES = (8000, 192000)
DEFAULT_CEILING_DB = -1.0
SOUND_EXPORT_KEYS = ("format", "bits", "channels", "sample_rate", "target_lufs", "true_peak_ceiling_db")


def sound_export_problems(sounds: Any, where: str = '"export": "sounds"') -> list[str]:
    """What is wrong with what is asked of the export of sounds (the "sounds" of the export section, and the same after the command line has changed it)."""
    if not isinstance(sounds, dict):
        return [f"{where} must be an object, found {_spell(sounds)}"]
    problems = [f'{where}: "{name}" is not one of {", ".join(SOUND_EXPORT_KEYS)}' for name in sounds if name not in SOUND_EXPORT_KEYS]
    if "format" in sounds and sounds["format"] not in SOUND_FORMATS:
        problems.append(f'{where}: "format" must be one of {", ".join(SOUND_FORMATS)}, found {_brief(sounds["format"])}')
    if "bits" in sounds:
        if sounds["bits"] not in SOUND_BITS or type(sounds["bits"]) is not int:
            problems.append(f'{where}: "bits" must be 16 or 24, found {_brief(sounds["bits"])}')
        elif sounds.get("format", "ogg") != "wav":
            problems.append(f'{where}: "bits" is for "format": "wav", the others are lossy and have no bit depth')
    if "channels" in sounds and sounds["channels"] not in SOUND_CHANNELS:
        problems.append(f'{where}: "channels" must be "mono" or "stereo", found {_brief(sounds["channels"])}')
    if "sample_rate" in sounds and not (type(sounds["sample_rate"]) is int and SOUND_RATES[0] <= sounds["sample_rate"] <= SOUND_RATES[1]):
        problems.append(f'{where}: "sample_rate" must be a whole number of Hz from {SOUND_RATES[0]} to {SOUND_RATES[1]}, found {_brief(sounds["sample_rate"])}')
    if "target_lufs" in sounds and not (_number(sounds["target_lufs"]) and LOUDNESS_RANGE[0] <= sounds["target_lufs"] <= LOUDNESS_RANGE[1]):
        problems.append(f'{where}: "target_lufs" must be a number from {LOUDNESS_RANGE[0]:g} to {LOUDNESS_RANGE[1]:g}, found {_brief(sounds["target_lufs"])}')
    if "true_peak_ceiling_db" in sounds:
        if not (_number(sounds["true_peak_ceiling_db"]) and -30 <= sounds["true_peak_ceiling_db"] <= 0):
            problems.append(f'{where}: "true_peak_ceiling_db" must be a number from -30 to 0, found {_brief(sounds["true_peak_ceiling_db"])}')
        elif "target_lufs" not in sounds:
            problems.append(f'{where}: "true_peak_ceiling_db" limits the gain that "target_lufs" asks for, and there is no target')
    return problems


def _export_config_problems(export: Any) -> list[str]:
    """The "export" section of keepcool.json: "to" (a folder inside the project), "columns", "formats", "sounds" and "on_approval"."""
    if not isinstance(export, dict):
        return [f'field "export" must be an object, found {_spell(export)}']
    problems = []
    if "to" in export:
        to = export["to"]
        names = [part for part in to.replace("\\", "/").split("/") if part not in ("", ".")] if is_project_path(to) else []
        if not names:
            problems.append(f'"export": "to" must be a folder inside the project, written as a relative path and not the project itself, found {_brief(to)}')
        elif names[0].rstrip(". ").casefold() == "keepcool":  # the same rule as export.py, which also looks at the folder on the disk
            problems.append('"export": "to" must not be in keepcool/, which holds what KeepCool keeps: name another folder')
    if "columns" in export and not (type(export["columns"]) is int and 1 <= export["columns"] <= MOST_COLUMNS):
        problems.append(f'"export": "columns" must be a whole number from 1 to {MOST_COLUMNS}, found {_brief(export["columns"])}')
    if "formats" in export and (problem := export_formats_problem(export["formats"])):
        problems.append(f'"export": "formats" {problem}')
    if "sounds" in export:
        problems += sound_export_problems(export["sounds"])
    if "on_approval" in export and type(export["on_approval"]) is not bool:
        problems.append(f'"export": "on_approval" must be true or false, found {_brief(export["on_approval"])}')
    if export.get("on_approval") is True and "to" not in export:
        problems.append('"export": "on_approval" needs a "to", the folder the sheets and the sounds are written in')
    return problems


def sheet_problem(document: dict) -> "str | None":
    """A sheet is whole: a cell, a place for its origin inside it, and animations whose frames are cells in rows of their own."""
    problems = []
    cell, columns, origin = document["cell"], document["columns"], document["origin"]
    if not _whole_numbers(cell, 2, 1):
        problems.append(f'field "cell" must be [width, height], two whole numbers of at least 1, found {_brief(cell)}')
    if columns < 1:
        problems.append(f'field "columns" must be at least 1, found {columns}')
    if not _whole_numbers(origin, 2) or (_whole_numbers(cell, 2, 1) and not (origin[0] < cell[0] and origin[1] < cell[1])):
        problems.append(f'field "origin" must be [x, y], a point inside the cell, found {_brief(origin)}')
    if not isinstance(document["image"], str) or not document["image"].strip() or "/" in document["image"] or "\\" in document["image"]:
        problems.append(f'field "image" must be the name of a file, with no folder, found {_brief(document["image"])}')
    seen: "dict[int, str]" = {}
    for name, animation in document["animations"].items():
        where = f'animation "{name}"'
        if not isinstance(animation, dict):
            problems.append(f"{where} must be an object, found {_spell(animation)}")
            continue
        frames = animation.get("frames")
        if not (isinstance(frames, list) and frames and all(isinstance(frame, dict) for frame in frames)):
            problems.append(f'{where}: "frames" must be a list of objects, with at least one')
            continue
        for position, frame in enumerate(frames):
            cell_index, ms = frame.get("cell"), frame.get("ms")
            if type(cell_index) is not int or cell_index < 0:
                problems.append(f'{where}: frame {position} needs a "cell", a whole number from 0, found {_brief(cell_index)}')
            elif cell_index in seen:
                problems.append(f'{where}: frame {position} is in cell {cell_index}, which is already the cell of a frame of "{seen[cell_index]}"')
            else:
                seen[cell_index] = name
            if type(ms) is not int or not 1 <= ms <= LONGEST_FRAME_MS:
                problems.append(f'{where}: frame {position} needs "ms", a whole number from 1 to {LONGEST_FRAME_MS}, found {_brief(ms)}')
            if type(cell_index) is int and type(animation.get("start")) is int and cell_index != animation["start"] + position:
                problems.append(f'{where}: frame {position} must be in cell {animation["start"] + position} (its "start" plus {position}), found {cell_index}')
        start = animation.get("start")
        if type(start) is not int or start != frames[0].get("cell") or (columns >= 1 and start % columns):
            problems.append(f'{where}: "start" must be the cell of its first frame, and the first cell of a row, found {_brief(start)}')
        if type(animation.get("loop")) is not bool:
            problems.append(f'{where}: "loop" must be true or false, found {_brief(animation.get("loop"))}')
        if not isinstance(animation.get("signals"), list):
            problems.append(f'{where}: "signals" must be an array')
        else:
            problems += [f"{where}: {problem}" for problem in animation_fields_problems(animation, len(frames))]
    return "; ".join(problems) or None


#: The pitch of an exported voice: the median and the 10th and 90th percentile of the fundamental in Hz, the spread between the last two in semitones, and the
#: fraction of the active frames that had a pitch.
EXPORTED_PITCH = ("median_hz", "p10_hz", "p90_hz", "spread_semitones", "voiced_fraction")


def _sound_variant_problems(where: str, variant: Any) -> list[str]:
    if not isinstance(variant, dict):
        return [f"{where} must be an object, found {_spell(variant)}"]
    problems = []
    if not is_project_path(variant.get("file")):
        problems.append(f'{where}: "file" must be a path relative to this file, found {_brief(variant.get("file"))}')
    if not (isinstance(variant.get("sha256"), str) and _SHA.fullmatch(variant["sha256"])):
        problems.append(f'{where}: "sha256" must be the SHA-256 of the file, 64 lowercase hexadecimal digits, found {_brief(variant.get("sha256"))}')
    if variant.get("format") not in SOUND_FORMATS:
        problems.append(f'{where}: "format" must be one of {", ".join(SOUND_FORMATS)}, found {_brief(variant.get("format"))}')
    if not (_number(variant.get("duration_s")) and variant["duration_s"] > 0):
        problems.append(f'{where}: "duration_s" must be a number of seconds above 0, found {_brief(variant.get("duration_s"))}')
    if type(variant.get("sample_rate")) is not int or variant["sample_rate"] < 1:
        problems.append(f'{where}: "sample_rate" must be a whole number above 0, found {_brief(variant.get("sample_rate"))}')
    if variant.get("channels") not in (1, 2) or type(variant.get("channels")) is not int:
        problems.append(f'{where}: "channels" must be 1 or 2, found {_brief(variant.get("channels"))}')
    if type(variant.get("loop")) is not bool:
        problems.append(f'{where}: "loop" must be true or false, found {_brief(variant.get("loop"))}')
    if variant.get("genre") is not None and variant["genre"] not in GENRES:
        problems.append(f'{where}: "genre" must be one of {", ".join(GENRES)} or null, found {_brief(variant.get("genre"))}')
    if "class" in variant and (found := class_problem(variant["class"])):  # only a sound that has a class says it, so that the file of a project that uses none is as it was
        problems.append(f'{where}: "class" {found}')
    loudness = variant.get("loudness")
    if not isinstance(loudness, dict) or loudness.get("method") not in ("lufs", "active-rms", None) or not (loudness.get("level") is None or _number(loudness.get("level"))):
        problems.append(f'{where}: "loudness" must be {{"method": "lufs" or "active-rms", "level": a number, "target": ..., "limited": ...}}, found {_brief(loudness)}')
    else:
        if not (loudness.get("target") is None or _number(loudness.get("target"))):
            problems.append(f'{where}: the "target" of "loudness" must be a number or null, found {_brief(loudness.get("target"))}')
        if type(loudness.get("limited")) is not bool:
            problems.append(f'{where}: the "limited" of "loudness" must be true or false, found {_brief(loudness.get("limited"))}')
    if not (variant.get("true_peak_dbfs") is None or _number(variant.get("true_peak_dbfs"))):
        problems.append(f'{where}: "true_peak_dbfs" must be a number or null, found {_brief(variant.get("true_peak_dbfs"))}')
    if not (variant.get("seed") is None or (type(variant.get("seed")) is int and 0 <= variant["seed"] <= LARGEST_SEED)):
        problems.append(f'{where}: "seed" must be a whole number or null, found {_brief(variant.get("seed"))}')
    if variant.get("provenance") is not None:
        problems += provenance_problems(variant["provenance"], f'{where}: "provenance"')
    if "voice" in variant:
        problems += stored_voice_problems(variant["voice"], f'{where}: "voice"')
    if "pitch" in variant:
        pitch = variant["pitch"]
        if not isinstance(pitch, dict) or any(name not in EXPORTED_PITCH or not (value is None or _number(value)) for name, value in pitch.items()):
            problems.append(f'{where}: "pitch" must be an object with {", ".join(EXPORTED_PITCH)}, each a number or null, found {_brief(pitch)}')
    if not (isinstance(variant.get("notes"), list) and all(isinstance(note, str) for note in variant["notes"])):
        problems.append(f'{where}: "notes" must be a list of texts')
    return problems


def sounds_problem(document: dict) -> "str | None":
    """The description of the exported sounds of a family is whole: the folder they are in, and for each subject its variants."""
    problems = []
    for name in ("family", "folder"):
        if not _has_text(document.get(name)):
            problems.append(f'field "{name}" must be a text with something in it, found {_brief(document.get(name))}')
    if _has_text(document.get("folder")) and (not is_project_path(document["folder"]) or "/" in document["folder"] or "\\" in document["folder"]):
        problems.append(f'field "folder" must be the name of a folder with no path, found {_brief(document["folder"])}')
    if "encoding" in document and not isinstance(document["encoding"], dict):
        problems.append(f'field "encoding" must be an object, found {_spell(document["encoding"])}')
    seen: "set[str]" = set()
    for subject, one in document["sounds"].items():
        where = f'sound "{subject}"'
        if not isinstance(one, dict) or type(one.get("series")) is not bool or not (isinstance(one.get("variants"), list) and one["variants"]):
            problems.append(f'{where} must be {{"series": true or false, "variants": [at least one]}}')
            continue
        if not one["series"] and len(one["variants"]) != 1:
            problems.append(f"{where} is not a series and has {len(one['variants'])} variants")
        for position, variant in enumerate(one["variants"]):
            problems += _sound_variant_problems(f"{where}, variant {position}", variant)
            name = variant.get("file") if isinstance(variant, dict) else None
            if isinstance(name, str):
                if name.casefold() in seen:
                    problems.append(f'{where}, variant {position}: the file {name} is the file of another variant')
                seen.add(name.casefold())
    return "; ".join(problems) or None


KINDS: dict[str, Kind] = {
    kind.name: kind
    for kind in (
        # keepcool/keepcool.json in the project: what is switched on, where things are, the commands it declares.
        Kind(
            "config",
            1,
            optional={
                "folders": "object",
                "models": "array",
                "commands": "object",
                "sources": "object",
                "scenes": "object",
                "pages": "object",
                "thumbnails": "boolean",
                "rounds_without_approval": "integer",
                "rule_after": "integer",
                "hook": "string",
                "export": "object",
            },
            check=_config_problem,
        ),
        # config.json in the user's .keepcool folder: where ComfyUI is, how to start it, when to wait, local projects. "servers" is a list of ComfyUI
        # servers in an order of priority (see servers.py): a config without it names exactly one server, with "comfyui" or with "remote", and reads as before.
        Kind("machine", 1, optional={"comfyui": "object", "load": "object", "projects": "array", "models_folder": "string", "pixel": "object", "audio": "object", "remote": "object", "servers": "array"}, object_lists=("projects", "servers"), check=_machine_problem),
        # server.json in the user's .keepcool folder: the ComfyUI that KeepCool started. "began" is what the system says of the
        # moment the process began, kept as a text that is only compared (it is empty if the system would not say).
        Kind(
            "server",
            1,
            required={"pid": "integer", "began": "string", "started": "timestamp", "address": "string", "log": "string", "command": "array"},
            check=_server_problem,
        ),
        # tunnel.json in the user's .keepcool folder: the ssh process that KeepCool opened to reach ComfyUI on another machine, told from
        # another process that came to have its number by the moment it began, as the server is.
        Kind(
            "tunnel",
            1,
            required={"pid": "integer", "began": "string", "started": "timestamp", "host": "string", "port": "integer", "local_port": "integer", "log": "string", "command": "array"},
            check=_server_problem,
        ),
        # drawing/<pid>-<random>.json in the user's .keepcool folder: a run that is drawing now, so that nobody stops the server under it. It is
        # told from another process that came to have its number by the moment it began, as the server is.
        Kind("drawing", 1, required={"pid": "integer", "began": "string", "started": "timestamp"}),
        # models-for-remote.json in the user's .keepcool folder: the models that were downloaded for a project of another machine, as "folder/file" names, so that "unused" does not offer them for deletion.
        Kind("remote_models", 1, required={"models": "array"}, check=_remote_models_problem),
        # approved.json in the user's .keepcool folder: the commands of projects that a person has said yes or no to.
        Kind("approved", 1, required={"commands": "array"}, object_lists=("commands",)),
        # data.json next to the page where commands are approved: the commands, with what each is for.
        Kind(
            "trustview",
            1,
            required={"title": "string", "project": "string", "folder": "string", "language": "string", "commands": "array"},
            object_lists=("commands",),
        ),
        # keepcool/rules.json in the project: the only source of the rules.
        # Version 2: a rule may act as a check of KeepCool itself ({"as": "check", "keepcool": name, "with": {...}}), which a reader of version 1 would refuse.
        # A file with no such rule is still written in version 1. Version 3: a rule may say which kinds of item and genres of sound it holds for ("kinds", "genres").
        # Version 4: a rule may say which classes of sound it holds for ("classes"); an older reader would hold it for every sound, so it refuses the file.
        Kind("rules", 4, required={"rules": "array"}, object_lists=("rules",), check=rules_problem, upgrades={1: lambda document: document, 2: lambda document: document, 3: lambda document: document}, version_for=_rules_version),
        # starter_rules.json in the plugin: rules for people who start a project, each with its texts in every language.
        Kind("starter", 1, required={"rules": "array"}, object_lists=("rules",), check=_starter_problem),
        # keepcool/scenes/<name>.json in the project: where an item is seen next to the graphics that exist already.
        Kind(
            "scene",
            1,
            required={"type": "string"},
            optional={
                "file": "string",
                "x": "number",
                "y": "number",
                "scale": "number",
                "anchor": "string",
                "files": "array",
                "position": "integer",
                "gap": "integer",
                "command": "string",
            },
            choices={"type": SCENE_TYPES, "anchor": SCENE_ANCHORS},
        ),
        # keepcool/rounds/<round>/round.json in the project, outside git: what is shown and where each item comes from, and
        # which round it replaced and what was redone before it was shown.
        Kind(
            "round",
            1,
            required={"round": "string", "kind": "string", "family": "string", "number": "integer", "created": "timestamp", "items": "array"},
            optional={
                "label": "string",
                "corrects": "string",
                "source": "object",
                "uncommitted": "array",
                "uncommitted_unknown": "boolean",
                "replaces": "string",
                "redone": "array",
            },
            choices={"kind": ROUND_KINDS},
            object_lists=("items", "redone"),
            check=round_problem,
        ),
        # keepcool/rounds/<round>/checks.json in the project: what the checks of the rules found on the items of a round.
        # Version 2: the state "not run" (a check of KeepCool itself that could not run here). A file with no such state is still written in version 1.
        Kind("checks", 2, required={"round": "string", "at": "timestamp", "checks": "array"}, optional={"pitch": "object"}, object_lists=("checks",), check=checks_problem, upgrades={1: lambda document: document}, needs_current=_checks_need_two),
        # data.json next to the page of a round: all the page needs to show it.
        Kind(
            "view",
            1,
            required={"title": "string", "project": "string", "language": "string", "round": "object"},
            optional={"lead": "string", "reasons": "array", "places": "object", "checks": "object", "redone": "array", "decided": "object", "sounds": "object", "earlier": "object"},
            object_lists=("redone",),
        ),
        # keepcool/votes/<round>.json in the project: what the person chose, and the unconfirmed hypotheses on the rejects.
        Kind(
            "votes",
            1,
            required={"round": "string", "kind": "string", "items": "array"},
            optional={"family": "string", "note": "string", "sent": "timestamp", "hypotheses": "array", "sorted": "object"},
            choices={"kind": ROUND_KINDS},
            object_lists=("items", "hypotheses"),
            check=votes_problem,
        ),
        # keepcool/proposals/<rule id>.json in the project: what is offered to a person for a rule (and for the taste of a
        # style or recipe), with the evidence, and later what the person decided. A proposal of taste alone is "t-001", ...
        Kind(
            "proposal",
            1,
            required={
                "id": "string",
                "guess": "string",
                "state": "string",
                "created": "timestamp",
                "scopes": "array",
                "acts": "array",
                "evidence": "array",
                "contradicts": "array",
                "taste": "array",
            },
            optional={"rule": "string", "proposed": "object", "pending": "object", "answer": "object", "answered": "timestamp"},
            choices={"state": PROPOSAL_STATES},
            object_lists=("scopes", "acts", "evidence", "contradicts", "taste"),
            check=proposal_problem,
        ),
        # keepcool/registry.json in the project: the approved images, where they come from, where they ended up.
        # Version 3 is written when an entry of a sound says what the sound is (its "sound": genre, loop, and for a single sound its measures and its provenance;
        # a member of a series has its own measures and provenance); the version before is written for a registry that does not need it.
        # Version 4 is written when that sound says its "class" or its "voice", which an older KeepCool would refuse by the name of the field.
        Kind("registry", 4, required={"approved": "array"}, object_lists=("approved",), check=registry_problem, upgrades={1: lambda document: document, 2: lambda document: document, 3: lambda document: document}, version_for=_registry_version),
        # listening/listening.json in the folder of a round of sounds: the measures and the listening copy that the page shows for each sound, kept so that they are made once.
        Kind("listening", 1, required={"items": "object"}, optional={"target": "number"}),
        # <family>.json in the folder the project exports to: the sheet picture of a family of approved animations, and where each frame and signal is in it.
        Kind("sheet", 1, required={"image": "string", "cell": "array", "columns": "integer", "origin": "array", "animations": "object"}, check=sheet_problem),
        # <family>.sounds.json in the folder the project exports to: the approved sounds of a family, as files, with what was measured on each as written
        # (see soundexport.py): the folder, and for each subject its variants (one, or the members of a series).
        Kind("sounds", 1, required={"family": "string", "folder": "string", "sounds": "object"}, optional={"encoding": "object"}, check=sounds_problem),
        # keepcool/combinations.json in the project: what a person decided about each combination that changed (model files, workflow, version of
        # ComfyUI) once the pictures it drew were shown next to the approved ones: kept or rejected, when, and in which round.
        Kind("combinations", 1, required={"decisions": "array"}, object_lists=("decisions",), check=combinations_problem),
        # pages/<id>.json in the user's .keepcool folder: one file per open page, rewritten whole at every change of
        # state, so that another tool can list the pages and show them elsewhere.
        Kind(
            "page",
            1,
            required={
                "id": "string",
                "title": "string",
                "kind": "string",
                "url": "string",
                "state": "string",
                "project": "string",
                "answers": "string",
            },
            optional={"created": "timestamp", "updated": "timestamp", "expires": "timestamp"},
            choices={"state": PAGE_STATES},
            check=_local_address,
        ),
        # keepcool/styles/<name>.json in the project: the words, the negative words, the parameters and the palette of a style.
        # "pixel" is what the style says of the pixel art chain (off unless it is there).
        Kind("style", 1, required={"prompt": "string"}, optional={"negative": "string", "parameters": "object", "palette": "array", "pixel": "object"}, check=style_problem),
        # keepcool/recipes/<name>.json in the project: what to draw. The family, the style and the workflow it uses, the subjects
        # (each may differ from the recipe), the seeds, the parameters, the nodes of the workflow it links by title, the models.
        # Version 2 also has the "generator": a command of the project that makes the sounds in place of a workflow ("workflow" is then not there).
        # Version 2: a recipe of sounds (its workflow saves sounds), which may say what kind of sound it makes ("genre", "duration", "loop", "loudness", "series";
        # see sound_problems, which recipes.py applies). Those fields are not checked here, because on a recipe of pictures they are the project's own.
        # A recipe on another workflow is still written in version 1, so that a machine with an older KeepCool reads the recipes of pictures.
        Kind(
            "recipe",
            2,
            required={"family": "string", "subjects": "array"},
            optional={"workflow": "string", "generator": "object", "style": "string", "seeds": "array or object", "parameters": "object", "nodes": "object", "models": "array", "pixel": "object", "vram_gb": "number"},
            object_lists=("subjects",),
            check=recipe_problem,
            upgrades={1: lambda document: document},
            needs_current=_recipe_needs_two,
        ),
        # keepcool/generated/<plan id>/plan.json in the project, outside git: what would be drawn, how many pictures and at most how many with the
        # redoing, how long, what is missing, and the fingerprints that tell whether it is still what a person said yes to.
        Kind(
            "plan",
            1,
            required={
                "id": "string",
                "created": "timestamp",
                "recipe": "string",
                "family": "string",
                "kind": "string",
                "subjects": "array",
                "images": "integer",
                "at_most": "integer",
                "digest": "string",
                "digests": "object",
                "jobs": "array",
                "estimate": "object",
                "models": "object",
            },
            optional={"label": "string", "rules": "array", "changes": "object", "missing": "object", "notes": "array", "compare": "object", "servers": "object"},
            choices={"kind": ROUND_KINDS},
            object_lists=("jobs", "rules"),
            check=plan_problem,
        ),
        # keepcool/generated/<plan id>/state.json in the project, outside git: how far the drawing of a plan got, pass by pass, so that a run
        # that was stopped goes on from there. "runner" is the process that is drawing now, if one is, and "sent" every job that was ever sent for
        # the plan, which is what a yes is counted by: an entry is written before the job is sent and is never taken away. "honours" gives the servers
        # that answered a sending with the number that was sent, which an older ComfyUI does not do (by their name in the list, or by the address),
        # each with the version of ComfyUI it had then; a list of the servers alone is the first form of it. "ignores" is the contrary, the servers that answered
        # a sending under another number, each with its version then: such a server is not trusted by its version in the runs after.
        Kind("run", 1, required={"plan": "string", "client": "string", "passes": "array"}, optional={"runner": "object", "sent": "array", "honours": "array or object", "ignores": "object"}, object_lists=("passes", "sent"), check=run_problem),
        # keepcool-env.json inside the separate environment of the pixel art chain (<.keepcool>/env): what was installed there and when.
        Kind(
            "pixelenv",
            1,
            required={"python": "string", "pillow": "string", "numpy": "string", "made": "timestamp", "requirements": "string"},
        ),
        # keepcool-env.json inside the separate environment of sounds (<.keepcool>/env-audio): what was installed there and when.
        Kind(
            "audioenv",
            1,
            required={"python": "string", "numpy": "string", "scipy": "string", "soundfile": "string", "pyloudnorm": "string", "libsndfile": "string", "made": "timestamp", "requirements": "string"},
        ),
        # .keepcool-pixel.json in a folder that the pixel art chain wrote into: the pictures it made there, by the SHA-256 of what it wrote, so
        # that a later run knows its own files from a file of somebody else and from one that somebody changed.
        Kind("pixelmade", 1, required={"files": "object"}, check=_pixelmade_problem),
        # starter_models.json in the plugin: models to offer to a project, each complete: where to get it, what it must be.
        Kind("starter_models", 1, required={"models": "array"}, object_lists=("models",), check=_starter_models_problem),
        # models.json in the user's .keepcool folder: the models known on this machine, with the fingerprint computed once, the
        # size and time of the file when it was computed, and whether KeepCool downloaded it.
        Kind("models", 1, required={"models": "array"}, object_lists=("models",), check=_known_models_problem),
        # The list a project command may write next to its images: subject, family, frames with their durations, scene.
        Kind("sources", 1, required={"items": "array"}, object_lists=("items",)),
        # <sound>.provenance.json next to a sound of a folder, and provenance.json in the folder that a command writes a sound into: where the sound came from.
        # The version is the version of the shape (see provenance_problems): 2 adds the generator's version and the layers, 3 the kind of a layer, and a file of an earlier version still reads.
        Kind(
            "provenance",
            3,
            required={"generator": "string"},
            optional={"generator_version": "string", "parameters": "object", "seed": "integer", "layers": "array", "workflow": "object", "models": "array", "prompt": "string", "negative": "string", "comfyui": "string"},
            object_lists=("layers",),
            check=provenance_file_problem,
            upgrades={1: lambda document: document, 2: lambda document: document},
            version_for=lambda document: provenance_version(document),
        ),
        # The one file that a command of the project is given for each sound it makes: the contract between KeepCool and the command (see soundcommand.py).
        # The version is the version of the contract. Version 2 adds "voice" (who speaks, what is said), which only the job of a voice has: a job of any other sound
        # is still written as version 1, so that a command written for version 1 sees what it always saw.
        Kind(
            "soundjob",
            2,
            required={"item": "string", "subject": "string", "variant": "integer", "seed": "integer", "recipe": "object", "prompt": "string", "negative": "string", "rules": "array", "out": "string"},
            optional={"voice": "object"},
            object_lists=("rules",),
            upgrades={1: lambda document: document},
            version_for=lambda document: 2 if "voice" in document else 1,
        ),
        # parts.json next to the frames of an animation in a project, and copied into its round: the full mask of every named part and the
        # named points of each frame, which the project provides (KeepCool never works them out). Read by parts.py.
        Kind("parts", 1, required={"parts": "array", "frames": "array"}, object_lists=("frames",), check=parts_problem),
        # drafts/<page id>.json in the user's .keepcool folder: the choices not sent yet, as the page server last got them.
        Kind("draft", 1, required={"page": "string", "revision": "integer", "saved": "timestamp", "draft": "object"}),
        # The answers of a page, written once by its server where the page file says, when the person sends them.
        Kind("answers", 1, required={"page": "string", "sent": "timestamp", "answers": "object"}),
        # data.json next to the page of a proposal: all the page needs to show it.
        Kind(
            "ruleview",
            1,
            required={"title": "string", "project": "string", "language": "string", "proposal": "string", "guess": "string"},
            optional={"lead": "string", "rule": "object", "scopes": "array", "acts": "array", "evidence": "array", "contradicts": "array", "taste": "array", "reasons": "array"},
            object_lists=("scopes", "acts", "evidence", "contradicts", "taste"),
        ),
        # data.json next to the page where the methods of reduction to pixel art are compared: the pictures each method made, or why it refused them.
        Kind(
            "methodsview",
            1,
            required={"title": "string", "project": "string", "language": "string", "style": "string", "subjects": "array", "methods": "array"},
            optional={"lead": "string", "family": "string", "round": "string", "size": "object", "skipped": "object", "place": "object", "notes": "array", "refused": "object", "again": "boolean"},
            object_lists=("subjects", "methods"),
            check=methodsview_problem,
        ),
    )
}


def read(path: "str | os.PathLike[str]", kind: "str | Kind") -> dict:
    """The document in path, checked, and brought up to the current version if it is older.

    The file itself is never rewritten. A missing file raises FileNotFoundError as usual.
    """
    kind, path = _kind(kind), Path(path)
    try:
        text = _patiently(lambda: path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise FormatError(f"{path}: not valid JSON (the file is not UTF-8 text).") from None
    except ValueError as error:  # a path that no file can have, such as one with a NUL in it
        raise FormatError(f"{path}: not valid JSON ({error}).") from None
    return loads(text, path, kind)


def loads(data: "bytes | str", name: "str | os.PathLike[str]", kind: "str | Kind") -> dict:
    """What read() does with the content of a file that was read already (its bytes, or its text): checked, and brought up to the current version.

    name stands for the file in the messages, so a caller may tell it as the person who wrote it knows it.
    """
    kind, path = _kind(kind), name
    try:
        document = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data, parse_constant=_no_constant)
    except json.JSONDecodeError as error:
        raise FormatError(f"{path}: not valid JSON (line {error.lineno}, column {error.colno}: {error.msg}).") from None
    except UnicodeDecodeError:
        raise FormatError(f"{path}: not valid JSON (the file is not UTF-8 text).") from None
    except ValueError as error:
        raise FormatError(f"{path}: not valid JSON ({error}).") from None
    except RecursionError:
        raise FormatError(f"{path}: not valid JSON (lists or objects nested too deeply).") from None
    if not isinstance(document, dict):
        raise FormatError(f"{path}: expected a JSON object at the top level, found {_spell(document)}.")
    document = _current(path, document, kind)
    _refuse(path, _problems(document, kind))
    return document


def write(path: "str | os.PathLike[str]", kind: "str | Kind", data: dict) -> None:
    """Writes data as a file of this kind: checked first, then the whole file in one move.

    The envelope is added here. Data that already carries one, because it was read from a
    file, must carry the envelope of this kind and of the current version.
    """
    path = Path(path)
    _replace(path, _content(path, kind, data))


def create(path: "str | os.PathLike[str]", kind: "str | Kind", data: dict) -> None:
    """Like write(), for a file that must not be there yet: if it is, AlreadyThere (a FileExistsError), and it stays as it was.

    Of many programs that create the same file at the same moment, exactly one succeeds.
    """
    path = Path(path)
    _create(path, _content(path, kind, data))


def _content(path: Path, kind: "str | Kind", data: dict) -> bytes:
    """The bytes of a data file, with its envelope. Everything is checked here, before any file is touched."""
    kind = _kind(kind)
    if not isinstance(data, dict):
        raise FormatError(f"{path}: the data to write must be an object, found {_spell(data)}.")
    if data.get("format", kind.format) != kind.format:
        raise FormatError(f'{path}: refusing to write a "{data["format"]}" document as "{kind.format}".')
    if "version" in data and (type(data["version"]) is not int or data["version"] != kind.version):
        raise FormatError(
            f"{path}: refusing to write version {json.dumps(data['version'])} of the {kind.name} format: "
            f"this KeepCool writes version {kind.version}."
        )
    try:
        strange_key = _key_that_is_not_text(data)
    except RecursionError:
        raise FormatError(f"{path}: the data cannot be written as JSON (lists or objects nested too deeply).") from None
    if strange_key:
        raise FormatError(f"{path}: {strange_key}.")
    document = {"format": kind.format, "version": kind.written_version(data)}
    document.update((name, value) for name, value in data.items() if name not in document)
    _refuse(path, _problems(document, kind))
    try:
        # Encoded here too: half a surrogate pair reads fine and cannot be written.
        return (json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise FormatError(f"{path}: the data cannot be written as JSON ({error}).") from None


def _kind(kind: "str | Kind") -> Kind:
    """The Kind for a name. A Kind passes through, so a caller may bring one of its own."""
    if isinstance(kind, Kind):
        return kind
    if kind not in KINDS:
        raise FormatError(f'"{kind}" is not a kind of KeepCool file. The kinds are: {", ".join(sorted(KINDS))}.')
    return KINDS[kind]


def _key_that_is_not_text(value: Any, where: str = "") -> "str | None":
    """JSON keys are text. json.dumps would turn 1 into "1", and two keys could become one without a word."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if not isinstance(key, str):
                return f"{where or 'the document'} has the key {key!r}, which is not a string"
            problem = _key_that_is_not_text(inner, f'{where}["{key}"]' if where else f'"{key}"')
            if problem:
                return problem
    elif isinstance(value, (list, tuple)):
        for position, inner in enumerate(value):
            problem = _key_that_is_not_text(inner, f"{where}[{position}]")
            if problem:
                return problem
    return None


def _no_constant(name: str) -> None:
    """Refuses NaN and Infinity, which Python's json reads although JSON has no such values."""
    raise ValueError(f"{name} is not a JSON value")


def _spell(value: Any) -> str:
    """The JSON type of a value, with its article: "an array", "a string", "null"."""
    name = next((name for name, fits in _TYPES.items() if fits(value)), type(value).__name__)
    if name == "null":
        return name
    return ("an " if name[0] in "aeio" else "a ") + name


def _refuse(path: Path, problems: list[str]) -> None:
    """Raises one FormatError that names the file and lists every problem found in it."""
    if problems:
        raise FormatError(f"{path}: " + "; ".join(problems) + ".")


def _current(path: Path, document: dict, kind: Kind) -> dict:
    """Checks the envelope and brings an older document up to the current version."""
    found = document.get("format")
    if found is None:
        raise FormatError(f'{path}: no "format" field, so this is not a KeepCool {kind.name} file (expected "{kind.format}").')
    if found != kind.format:
        raise FormatError(f'{path}: this is a {json.dumps(found)} file, expected "{kind.format}".')
    if "version" not in document:
        raise FormatError(f'{path}: no "version" field: a {kind.name} file says which version of the format it uses.')
    version = document["version"]
    if type(version) is not int or version < 1:
        raise FormatError(f'{path}: the "version" field must be a whole number from 1 up, found {json.dumps(version)}.')
    if version > kind.version:
        raise FormatError(
            f"{path}: written in version {version} of the {kind.name} format, but this KeepCool reads up to "
            f"version {kind.version}. Update the KeepCool plugin; the file was left as it is."
        )
    while version < kind.version:
        step = kind.upgrades.get(version)
        if step is None:
            raise FormatError(
                f"{path}: version {version} of the {kind.name} format is no longer readable by this KeepCool "
                f"(current version: {kind.version})."
            )
        try:
            upgraded = step(dict(document))
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
            raise FormatError(
                f"{path}: this {kind.name} file cannot be brought from version {version} to version {version + 1} "
                f"({type(error).__name__}: {error}). The file was left as it is."
            ) from error
        if not isinstance(upgraded, dict):
            raise FormatError(
                f"{path}: bringing this {kind.name} file from version {version} to version {version + 1} "
                f"did not give a document."
            )
        version += 1
        document = {**upgraded, "format": kind.format, "version": version}
    return document


def _problems(document: dict, kind: Kind) -> list[str]:
    """Everything wrong with the top-level fields of a document, in words; empty if it is fine.

    All the problems are collected, not just the first, so a file is fixed in one pass.
    """
    problems = [f'required field "{name}" is missing' for name in kind.required if name not in document]
    for name, expected in {**kind.required, **kind.optional}.items():
        if name not in document:
            continue
        value = document[name]
        if not _TYPES[expected](value):
            problems.append(f'field "{name}" must be {_spell_type(expected)}, found {_spell(value)}')
        elif name in kind.choices and value not in kind.choices[name]:
            problems.append(f'field "{name}" is "{value}", expected one of: {", ".join(kind.choices[name])}')
        elif name in kind.object_lists:
            problems += [
                f'"{name}"[{position}] must be an object, found {_spell(element)}'
                for position, element in enumerate(value)
                if not isinstance(element, dict)
            ]
    if not problems and kind.check:
        problem = kind.check(document)
        if problem:
            problems.append(problem)
    return problems


def _spell_type(name: str) -> str:
    """A declared type as an error message names it: "an array", "a UTC time like ..."."""
    return _EXPECTED.get(name) or ("an " if name[0] in "aeio" else "a ") + name


def _replace(path: Path, content: bytes) -> None:
    """The whole file in one move: a reader finds the old file or the new one, never a piece of either."""
    path = Path(os.path.realpath(path))  # a link goes on pointing at the file, which is the one replaced
    temporary = _temporary(path, content)
    try:
        if os.name == "posix" and path.exists():
            shutil.copymode(path, temporary)  # a file that is replaced keeps the permissions it had
        _patiently(lambda: os.replace(temporary, path))
    except BaseException:
        _discard(temporary)
        raise


#: What a disk says when it has no hard links at all, as some memory cards and network folders do.
_NO_LINKS = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK}


def _create(path: Path, content: bytes) -> None:
    """The whole file in one move, which fails with AlreadyThere if something has that name already."""
    path = Path(os.path.realpath(path))
    temporary = _temporary(path, content)
    try:
        try:
            if os.name == "nt":
                _patiently(lambda: os.rename(temporary, path))  # on Windows, unlike elsewhere, a rename never replaces
                return
            try:
                os.link(temporary, path)
            except OSError as error:
                if error.errno not in _NO_LINKS:
                    raise
                _write_without_links(path, content)
        except FileExistsError:
            raise AlreadyThere(errno.EEXIST, "the file is already there", str(path)) from None
        _discard(temporary)
    except BaseException:
        _discard(temporary)
        raise


def _write_without_links(path: Path, content: bytes) -> None:
    """Still one winner, but for an instant a reader may find a file that is not whole yet."""
    out = open(path, "xb")  # FileExistsError here means the file was there: it is not ours to remove
    try:
        with out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        _discard(path)  # this call made it, so a half-written one must not stay
        raise


def _temporary(path: Path, content: bytes) -> Path:
    """The content, safely on disk under another name next to where it has to go."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except FileExistsError:  # some folder on the way is a file
        raise NotADirectoryError(errno.ENOTDIR, "not a folder", str(path.parent)) from None
    temporary = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")
    # os.open and not tempfile: the new file gets the permissions any new file gets here, not the
    # owner-only ones of a temporary file, which the move would then leave on the data file.
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        _discard(temporary)
        raise
    return temporary


def _patiently(attempt: Callable[[], T]) -> T:
    """What attempt() gives, tried again for about a second while another program holds the file."""
    for _ in range(_REPLACE_TRIES - 1):
        try:
            return attempt()
        except PermissionError:
            time.sleep(_REPLACE_WAIT_S)
    return attempt()


def _discard(temporary: Path) -> None:
    try:
        os.unlink(temporary)
    except OSError:
        pass
