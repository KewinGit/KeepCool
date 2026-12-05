"""What Claude learns from the answers of a page, and what it may do with it.

A person has chosen and rejected pictures in a page, and wrote a note. This module does not think. It gives
Claude what it needs to look at (show), writes down, checked, what Claude understood (record), counts how
often the same defect was rejected (defects, due), offers the person a rule or a change of taste to decide
on (propose), applies what the person decided (answer), and tells whether a rule helps (effect) and
which subjects never got an approved picture (subjects_without_approval). history gives all that was liked
and rejected, as the material for a look back over the whole project.

Everything is read from, and written to, the files of the project:

- keepcool/votes/<round>.json, of kind "votes", written by votes.py. This module writes into it only
  "hypotheses" and "sorted", under a lock, and never anything the person said. A hypothesis is Claude's guess
  at why some rejected images were rejected: {"defect": "two objects", "text": why, "items": [ids],
  "confirmed": false, "at": time, "by": "claude"}. "sorted" is the note of the round sorted into six parts
  (verdict, reasons, rules, taste, other, page), each a list of short texts.
- keepcool/rules.json, through rules.py: a proposed rule is added there, and decided there.
- keepcool/proposals/<id>.json, of kind "proposal": what was offered to a person for one rule (id "r-007",
  the id of the rule) or for the taste of a style or a recipe alone (id "t-001"), and what was decided.
- keepcool/styles/*.json and keepcool/recipes/*.json: a change of taste is a change of one text in one of them.

A hypothesis never acts by itself. Nothing reads an unconfirmed hypothesis to filter a round, to write a
prompt or to run a check: it is only counted, like the reasons the person gave, to tell Claude that a defect
came back often enough to ask a person about a rule. A hypothesis becomes confirmed only when the person
accepts a rule that is made of it (answer), and a rule is active only when a person has said yes. What is
liked alone never becomes a rule here: a rule needs rejected images.

Places are named as the rest of KeepCool names them. The scope of an image is its family (the one its origin
says, else the one of its round) and its style (the one its origin says, if it says one). A project may set
"rule_after" in keepcool.json: how many rejected images of one defect make a rule worth proposing (3 if it
does not).

A votes file that is not sound, written by somebody else or damaged, never stops the rest: it is listed in
"problems", with its file name and what is wrong, and left alone.

Every command prints JSON on stdout, for Claude to read, or one line that starts with "keepcool:" on stderr
if it fails:

    python kc.py learn show --round <round>
    python kc.py learn record --round <round> --file <document.json | ->
    python kc.py learn defects [--family F] [--style S] [--defect D]
    python kc.py learn due
    python kc.py learn propose --file <document.json | ->
    python kc.py learn retire --id <rule id> --why <text>
    python kc.py learn effect
    python kc.py learn subjects
    python kc.py learn history

Every command takes --project (the folder of the project, by default the current one). Nothing here opens
a window or a browser, starts a process or touches git. There is no command for answer(): what a person decided
about a proposal comes from its page (proposals.py), never from a document that Claude could write.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from . import formats, inside, locks, rounds, rules

#: How many rejected images of one defect make a rule worth proposing, when keepcool.json does not say.
DEFAULT_RULE_AFTER = 3

#: How many rounds a subject may be judged in without a single approval, when keepcool.json does not say.
DEFAULT_ROUNDS_WITHOUT_APPROVAL = 3

#: The ready-made reasons of a page that tell what was wrong. "other" tells nothing and does not count.
REASON_CODES = ("style", "subject", "multiple", "background", "shadow", "details", "anatomy", "colours")

#: The longest name of a defect, and the longest text of a rule or of a taste.
LONGEST_DEFECT = 100
LONGEST_TEXT = 4000

#: What a proposal may be made of, and what a document that proposes one may say.
_PROPOSAL_FIELDS = ("text", "defect", "origin", "guess", "scopes", "acts", "evidence", "contradicts", "taste", "note", "kinds", "genres", "classes")
_RULE_FIELDS = ("text", "defect", "origin", "scopes", "acts")
_TASTE_FIELDS = ("id", "file", "field", "before", "after")
_ORIGINS = ("rejects", "note", "history")
_TASTE_FOLDERS = ("styles", "recipes")

#: The parts of an origin worth showing when looking back: how an image was made, not where the files were.
_ORIGIN_PARTS = ("from", "name", "file", "commit", "style", "prompt", "negative", "seed", "models")

#: What of a rule is kept in its proposal, to tell whether it is still the rule that was offered to the person.
_RULE_OFFER = ("text", "scope", "acts", "defect")

_PROPOSAL_ID = re.compile(r"[rt]-[0-9]{3,}")


class LearningError(ValueError):
    """What is asked cannot be done, for a reason that the message tells."""


def _now() -> str:
    return formats.timestamp()


# Reading the votes


@dataclass
class _Round:
    name: str
    document: dict
    family: "str | None"
    sent: str


@dataclass
class _Judged:
    """One item of a voted round, with what is known about where it belongs and why it was rejected."""

    round: str
    id: str
    subject: str
    choice: "str | None"
    approved: bool
    family: "str | None"
    style: "str | None"
    reasons: "list[str]"
    origin: dict
    raw: dict
    defects: "dict[str, str]" = field(default_factory=dict)
    thumbnail: "Path | None" = None

    def scopes(self) -> "list[dict]":
        found = []
        if self.style:
            found.append({"level": "style", "name": self.style})
        if self.family:
            found.append({"level": "family", "name": self.family})
        return found

    def ref(self) -> dict:
        return {"round": self.round, "item": self.id}


def _normal(name: str) -> str:
    """A name to compare with another: without case, and with any run of spaces taken for one."""
    return " ".join(name.split()).casefold()


def _tidy(name: str) -> str:
    return " ".join(name.split())


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _votes_folder(project: Path) -> Path:
    return project / "keepcool" / "votes"


def _round_name(name: Any) -> str:
    if not isinstance(name, str) or not name or rounds.slug(name) != name:
        raise LearningError(f"{formats._show(name)} is not the name of a round, like potions-02.")
    return name


def _read_votes(path: Path, expected: "str | None" = None) -> dict:
    """The votes in a file. FormatError if it is not a sound votes file, ValueError if it is another round's."""
    document = formats.read(path, "votes")
    if document["round"] != (expected or path.stem):
        raise LearningError(f"{path}: this file holds the votes of the round {document['round']!r}, not of {(expected or path.stem)!r}.")
    return document


def _read_all(project: Path) -> "tuple[list[_Round], list[dict]]":
    """Every sound votes file of the project, oldest answer first, and a line of problems for each that is not."""
    found, problems = [], []
    for path in sorted(_votes_folder(project).glob("*.json")):
        try:
            document = _read_votes(path)
        except (OSError, ValueError) as error:  # FormatError and LearningError are ValueErrors
            problems.append({"file": path.name, "problem": str(error)})
            continue
        family = document.get("family")
        found.append(_Round(document["round"], document, family if _text(family) else None, document.get("sent", "")))
    found.sort(key=lambda one: (one.sent, one.name))
    return found, problems


def _items(project: Path, voted: _Round) -> "list[_Judged]":
    """The items of a round as they are judged: where each belongs, and the defects for which it was rejected."""
    hypotheses = [one for one in voted.document.get("hypotheses", []) if _text(one.get("defect")) and isinstance(one.get("items"), list)]
    folder = _votes_folder(project).resolve()
    judged = []
    for item in voted.document["items"]:
        if not isinstance(item.get("id"), str) or not item["id"]:
            continue
        origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
        family = origin.get("family") if _text(origin.get("family")) else voted.family
        style = origin.get("style") if _text(origin.get("style")) else None
        subject = item.get("subject") if _text(item.get("subject")) else item["id"]
        one = _Judged(voted.name, item["id"], subject, item.get("choice"), item.get("approved") is True, family, style, [r for r in item.get("reasons", []) if isinstance(r, str)], origin, item)
        if one.choice == "reject":
            for hypothesis in hypotheses:
                if one.id in hypothesis["items"]:
                    one.defects.setdefault(_normal(hypothesis["defect"]), _tidy(hypothesis["defect"]))
            for reason in one.reasons:
                if _text(reason) and _normal(reason) != "other":
                    one.defects.setdefault(_normal(reason), _tidy(reason))
            one.thumbnail = _thumbnail(folder, item.get("thumbnail"))
        judged.append(one)
    return judged


def _thumbnail(folder: Path, name: Any) -> "Path | None":
    """The small picture kept next to the votes, if it is there and stays inside the folder of the votes."""
    if not _text(name) or "\0" in name:
        return None
    try:
        path = (folder / name).resolve()
        return path if path.is_file() and path.is_relative_to(folder) else None
    except (OSError, ValueError):
        return None


def _one_round(project: Path, name: str) -> _Round:
    """The votes of one round. LearningError if it has none, or if they are not sound."""
    name = _round_name(name)
    path = _votes_folder(project) / f"{name}.json"
    if not path.is_file():
        raise LearningError(f"the round {name!r} has no votes: it is not answered or not collected yet.")
    try:
        document = _read_votes(path, name)
    except formats.FormatError as error:
        raise LearningError(str(error)) from None
    family = document.get("family")
    return _Round(name, document, family if _text(family) else None, document.get("sent", ""))


@contextlib.contextmanager
def _learning_lock(project: Path) -> Iterator[None]:
    """One proposer or answerer at a time in a project: ids and the writes that follow one another are not shared."""
    path = inside.place(project, project / "keepcool" / "learning")
    path.parent.mkdir(parents=True, exist_ok=True)
    with locks.alone(path):
        yield


def _update_votes(project: Path, name: str, change: "Callable[[dict], bool]") -> None:
    """Reads the votes of a round under the lock of the file, lets change() alter them, and writes them if it says so."""
    path = inside.place(project, _votes_folder(project) / f"{_round_name(name)}.json")
    with locks.alone(path):
        try:
            document = _read_votes(path, name)
        except FileNotFoundError:
            raise LearningError(f"the round {name!r} has no votes: it is not answered or not collected yet.") from None
        if change(document):
            formats.write(path, "votes", document)


def threshold(project: "str | Path") -> int:
    """How many rejected images of one defect make a rule worth proposing: "rule_after" of keepcool.json, 3 if absent."""
    path = Path(project) / "keepcool" / "keepcool.json"
    config = formats.read(path, "config") if path.is_file() else {}
    return config.get("rule_after", DEFAULT_RULE_AFTER)


def _rule_list(project: Path) -> "list[dict]":
    return rules.load(project)


# What Claude is given


def show(project: "str | Path", round_name: str) -> dict:
    """What Claude needs to look at after a person answered a round: the note, the rejects with their small pictures,
    what is almost right, what is liked and approved, the hypotheses already written, the sorting of the note, and
    the active rules that hold for this family (and for the styles that appear in it).
    """
    project = Path(project).resolve()
    voted = _one_round(project, round_name)
    judged = _items(project, voted)
    told: dict = {"round": voted.name, "kind": voted.document["kind"], "family": voted.family, "note": voted.document.get("note", ""), "rejects": [], "almost": [], "likes": [], "approved": []}
    for one in judged:
        if one.choice == "reject":
            entry: dict = {"id": one.id, "subject": one.subject, "reasons": one.reasons, "frames": one.raw.get("frames", [])}
            if one.thumbnail:
                entry["thumbnail"] = str(one.thumbnail)
            for name, value in (("style", one.style), ("family", one.family)):
                if value:
                    entry[name] = value
            told["rejects"].append(entry)
        elif one.choice == "almost":
            asked = one.raw.get("almost", {}) if isinstance(one.raw.get("almost"), dict) else {}
            entry = {"id": one.id, "subject": one.subject}
            if asked.get("text"):
                entry["text"] = asked["text"]
            if asked.get("reasons"):
                entry["reasons"] = asked["reasons"]
            marked = _marked_path(project, one.raw.get("marked"))
            if marked:
                entry["marked"] = str(marked)
            told["almost"].append(entry)
        elif one.choice == "like":
            told["likes"].append({"id": one.id, "subject": one.subject})
            if one.approved:
                told["approved"].append({"id": one.id, "subject": one.subject})
    told["hypotheses"] = voted.document.get("hypotheses", [])
    told["sorted"] = voted.document.get("sorted", {})
    told["rules"] = _rules_for(_rule_list(project), voted.family, sorted({one.style for one in judged if one.style}), sorted({one.raw["type"] for one in judged if one.raw.get("type") in formats.RULE_KINDS}))
    return told


def _marked_path(project: Path, name: Any) -> "Path | None":
    """The marked copy of an image that a person drew on, if its name stays inside the keepcool folder of the project."""
    if not _text(name) or "\0" in name:
        return None
    folder = (project / "keepcool").resolve()
    try:
        path = (folder / name).resolve()
        return path if path.is_relative_to(folder) and path != folder else None
    except (OSError, ValueError):
        return None


def _rules_for(listed: "list[dict]", family: "str | None", styles: "list[str]", kinds: "list[str]" = []) -> "list[dict]":  # noqa: B006 (never changed)
    """The active rules that hold for a family or for one of these styles, widest first, for the kinds of item the round has (pictures if it says none).

    A rule that is limited to some kind of item, some genres or some classes of sound says so ("kinds", "genres", "classes"), so that Claude does not take a rule about sounds
    for one about pictures.
    """
    holding: "set[str]" = set()
    for style in (None, *styles):
        for kind in kinds or [None]:
            holding.update(rule["id"] for rule in rules.applying(listed, style=style, family=family, kind=kind, any_genre=True))
    chosen = [rule for rule in listed if rule["id"] in holding]
    chosen.sort(key=lambda rule: formats.RULE_LEVELS.index(rule["scope"]["level"]))  # a stable sort: the order of the file within a level
    return [{"id": rule["id"], "text": rule["text"], "defect": rule["defect"], "scope": rule["scope"], "acts": rule["acts"], **{name: rule[name] for name in ("kinds", "genres", "classes") if name in rule}} for rule in chosen]


# What Claude writes down


def record(project: "str | Path", round_name: str, document: dict) -> dict:
    """Writes Claude's hypotheses and the sorting of the note into the votes of a round. Nothing else is touched.

    document is {"hypotheses": [{"defect": a short name, "text": why, "items": [ids rejected in this round]}],
    "sorted": {"verdict": [text], "reasons": [{"items": [...], "text": ...}], "rules": [{"text": ..., "defect": ...}],
    "taste": [text], "other": [text], "page": [text]}}. Both parts and all six parts of the sorting are optional,
    but something has to be there. A text is of at most 2000 characters. An id that is not an item of the round,
    or that was not rejected (for a hypothesis), an empty defect and anything else that is not written as
    above refuse the whole document, and nothing is written.

    Each hypothesis is stored unconfirmed, with the time. The same item may be in several. Recording again
    replaces Claude's own earlier unconfirmed hypotheses, if the document has "hypotheses", and the earlier
    sorting, if it has "sorted"; a confirmed hypothesis, which a person confirmed, is never replaced. A rule of
    the sorting that was proposed already keeps its mark ("proposed": the id of the rule) when the same text is sorted again.
    """
    project = Path(project).resolve()
    name = _round_name(round_name)
    if not isinstance(document, dict):
        raise LearningError(f"the document must be an object, found {formats._spell(document)}.")
    unknown = [part for part in document if part not in ("hypotheses", "sorted")]
    if unknown:
        raise LearningError(f"{', '.join(map(repr, unknown))} cannot be written here: only hypotheses and sorted can.")
    if not document:
        raise LearningError('there is nothing to record: the document needs "hypotheses" or "sorted".')
    path = _votes_folder(project) / f"{name}.json"
    if not path.is_file():
        raise LearningError(f"the round {name!r} has no votes: it is not answered or not collected yet.")
    done: dict = {"round": name}

    def change(stored: dict) -> bool:
        items = {item["id"]: item for item in stored["items"] if isinstance(item.get("id"), str)}
        if "hypotheses" in document:
            fresh = _new_hypotheses(document["hypotheses"], items)
            stored["hypotheses"] = [one for one in stored.get("hypotheses", []) if one.get("confirmed") is True] + fresh
            done["hypotheses"] = len(fresh)
        else:
            done["hypotheses"] = 0
        if "sorted" in document:
            stored["sorted"] = _new_sorting(document["sorted"], items, stored.get("sorted", {}))
        done["sorted"] = [part for part in formats.SORTED_PARTS if part in stored.get("sorted", {})] if "sorted" in document else []
        return True

    _update_votes(project, name, change)
    return done


def _checked_text(value: Any, where: str, longest: int) -> str:
    if not _text(value) or len(value) > longest:
        raise LearningError(f"{where} must be a text with something in it, at most {longest} characters.")
    return value


def _only(entry: Any, allowed: "tuple[str, ...]", where: str) -> dict:
    if not isinstance(entry, dict):
        raise LearningError(f"{where} must be an object, found {formats._spell(entry)}.")
    for name in entry:
        if name not in allowed:
            raise LearningError(f"{where}: {name!r} is not written here, only {', '.join(allowed)} are.")
    return entry


def _new_hypotheses(given: Any, items: "dict[str, dict]") -> "list[dict]":
    if not isinstance(given, list):
        raise LearningError(f'"hypotheses" must be a list, found {formats._spell(given)}.')
    made = []
    for position, entry in enumerate(given):
        where = f'"hypotheses"[{position}]'
        _only(entry, ("defect", "text", "items"), where)
        defect = _checked_text(entry.get("defect"), f'{where}: "defect"', LONGEST_DEFECT)
        text = _checked_text(entry.get("text"), f'{where}: "text"', formats.LONGEST_SORTED)
        named = entry.get("items")
        if not isinstance(named, list) or not named or not all(isinstance(one, str) for one in named):
            raise LearningError(f'{where}: "items" must be a list of the ids of rejected items, with at least one.')
        if len(set(named)) != len(named):
            raise LearningError(f'{where}: "items" has an id twice.')
        for identifier in named:
            if identifier not in items:
                raise LearningError(f"{where}: the round has no item {identifier!r}.")
            if items[identifier].get("choice") != "reject":
                raise LearningError(f"{where}: item {identifier!r} is not rejected in this round.")
        made.append({"defect": _tidy(defect), "text": text, "items": list(named), "confirmed": False, "at": _now(), "by": "claude"})
    return made


def _new_sorting(given: Any, items: "dict[str, dict]", before: dict) -> dict:
    if not isinstance(given, dict):
        raise LearningError(f"sorted: must be an object, found {formats._spell(given)}.")
    _only(given, formats.SORTED_PARTS, "sorted")
    longest = formats.LONGEST_SORTED
    kept: dict = {}
    for part, pieces in given.items():
        where = f'sorted: "{part}"'
        if not isinstance(pieces, list):
            raise LearningError(f"{where} must be a list, found {formats._spell(pieces)}.")
        kept[part] = []
        for position, piece in enumerate(pieces):
            place = f"{where}[{position}]"
            if part == "reasons":
                _only(piece, ("items", "text"), place)
                named = piece.get("items")
                if not isinstance(named, list) or not named or not all(isinstance(one, str) for one in named):
                    raise LearningError(f'{place}: "items" must be a list of ids of items of the round, with at least one.')
                for identifier in named:
                    if identifier not in items:
                        raise LearningError(f"{place}: the round has no item {identifier!r}.")
                kept[part].append({"items": list(named), "text": _checked_text(piece.get("text"), f'{place}: "text"', longest)})
            elif part == "rules":
                _only(piece, ("text", "defect"), place)
                one = {"text": _checked_text(piece.get("text"), f'{place}: "text"', longest)}
                if "defect" in piece:
                    one["defect"] = _tidy(_checked_text(piece["defect"], f'{place}: "defect"', LONGEST_DEFECT))
                kept[part].append(one)
            else:
                kept[part].append(_checked_text(piece, place, longest))
    marks = {}
    for one in before.get("rules", []):
        if isinstance(one, dict) and one.get("proposed"):
            marks.setdefault(one.get("text"), one["proposed"])
    for one in kept.get("rules", []):
        if one["text"] in marks:
            one["proposed"] = marks[one["text"]]
    return kept


# What is counted


def _tallies(project: Path, voted: "list[_Round]") -> "dict[tuple[str, bool], dict]":
    """For each defect (by its normal name) and each sort of item (sounds apart from pictures and animations, which a rule does not say the same thing about),
    where it was found: by scope, the images, the rounds, the small pictures. The key is (the normal name, whether it is of sounds)."""
    found: "dict[tuple[str, bool], dict]" = {}
    for one_round in voted:
        for item in _items(project, one_round):
            for name_key, name in item.defects.items():
                key = (name_key, item.raw.get("type") == "audio")
                entry = found.setdefault(key, {"defect": name, "sounds": key[1], "scopes": {}})
                for scope in item.scopes():
                    slot = entry["scopes"].setdefault((scope["level"], scope["name"]), {"scope": scope, "items": [], "rounds": [], "thumbnails": [], "traits": []})
                    slot["items"].append(item.ref())
                    if key[1]:
                        slot["traits"].append((rules.item_genre(item.raw), rules.item_class(item.raw)))  # what a rule limited to genres or classes must cover
                    if one_round.name not in slot["rounds"]:
                        slot["rounds"].append(one_round.name)
                    if item.thumbnail:
                        slot["thumbnails"].append(str(item.thumbnail))
    return found


def _traits(slot: dict) -> "tuple[list[str | None] | None, list[str | None] | None]":
    """The genres and the classes of the sounds of a slot (None for a sound that says none), for rules.may_propose(); (None, None) for pictures."""
    found = slot.get("traits")
    if not found:
        return None, None
    return sorted({genre for genre, _ in found}, key=str), sorted({named for _, named in found}, key=str)


def _slots(entry: dict) -> "list[dict]":
    """The scopes of a defect, style before family, then by name."""
    ordered = sorted(entry["scopes"].items(), key=lambda pair: (formats.RULE_LEVELS.index(pair[0][0]), pair[0][1].casefold(), pair[0][1]))
    return [{**slot, "number": len(slot["items"])} for _, slot in ordered]


def defects(project: "str | Path", *, family: "str | None" = None, style: "str | None" = None, defect: "str | None" = None) -> dict:
    """The images rejected for the same defect, counted within the same family and within the same style.

    The defect of an image is a name that a hypothesis of Claude gives it (confirmed or not), or a ready-made
    reason of the page that the person chose (its code; "other" is not counted), or a reason of the project's
    own (its text). Names are compared ignoring case and the spaces around and between words, and an image counts
    once for a defect, however many times it is named. The answer is {"defects": [{"defect", "scopes": [{"scope",
    "number", "items": [{"round", "item"}], "thumbnails": [paths], "rounds": [names, oldest answer first]}]}],
    "problems": [...]}. family, style and defect keep only what is of that family, style or defect.
    """
    project = Path(project).resolve()
    voted, problems = _read_all(project)
    found = []
    for key, entry in _tallies(project, voted).items():
        if defect is not None and key[0] != _normal(defect):
            continue
        slots = [
            slot
            for slot in _slots(entry)
            if (family is None and style is None)
            or (family is not None and slot["scope"] == {"level": "family", "name": family})
            or (style is not None and slot["scope"] == {"level": "style", "name": style})
        ]
        if slots:
            slots = [{name: value for name, value in slot.items() if name != "traits"} for slot in slots]  # what is counted for the rules, not for the person
            found.append({"defect": entry["defect"], "scopes": slots, **({"kinds": ["audio"]} if entry["sounds"] else {})})
    found.sort(key=lambda one: (-max(slot["number"] for slot in one["scopes"]), _normal(one["defect"])))
    return {"defects": found, "problems": problems}


def due(project: "str | Path") -> dict:
    """What deserves a proposal of a rule now.

    "defects": the defects that reached the threshold ("rule_after") in a family or in a style, and for which
    rules.may_propose() says a rule would say something new. If the same images make a defect due for a style and
    for a family, there is one entry with both scopes ("scopes", the style first). Each is {"defect", "origin":
    "rejects", "number", "scopes", "evidence", "rounds", "thumbnails"}.
    "notes": every rule that a note dictated and that was not proposed yet, with no threshold: {"origin": "note",
    "round", "index", "family", "text", "defect"?}. "returning": the defects of active rules found again in the
    latest round of a family, if that round was answered after the rule became active: {"rule", "defect",
    "family", "round", "items"}, to be told to the person in that round.
    """
    project = Path(project).resolve()
    voted, problems = _read_all(project)
    limit, listed = threshold(project), _rule_list(project)
    entries = []
    for entry in _tallies(project, voted).values():
        groups: "dict[frozenset, list[dict]]" = {}
        for slot in _slots(entry):
            if slot["number"] >= limit and rules.may_propose(listed, entry["defect"], slot["scope"], slot["items"], ["audio"] if entry["sounds"] else None, *_traits(slot)):
                groups.setdefault(frozenset((one["round"], one["item"]) for one in slot["items"]), []).append(slot)
        for slots in groups.values():
            first = slots[0]
            entries.append({"defect": entry["defect"], "origin": "rejects", "number": first["number"], "scopes": [slot["scope"] for slot in slots], "evidence": first["items"], "rounds": first["rounds"], "thumbnails": first["thumbnails"], **({"kinds": ["audio"]} if entry["sounds"] else {})})
    entries.sort(key=lambda one: (-one["number"], _normal(one["defect"]), json.dumps(one["scopes"])))
    notes = []
    for one_round in voted:
        for index, line in enumerate(one_round.document.get("sorted", {}).get("rules", [])):
            if isinstance(line, dict) and not line.get("proposed"):
                said: dict = {"origin": "note", "round": one_round.name, "index": index}
                if one_round.family:
                    said["family"] = one_round.family
                said["text"] = line["text"]
                if line.get("defect"):
                    said["defect"] = line["defect"]
                notes.append(said)
    return {"threshold": limit, "defects": entries, "notes": notes, "returning": _returning(project, voted, listed), "problems": problems}


def _active_since(rule: dict) -> str:
    """When a rule became active the last time: the time of the last line of its history that says so."""
    return max((line["at"] for line in rule["history"] if line["state"] == "active"), default=rule["created"])


def _belongs(scope: dict, item: _Judged) -> bool:
    """Whether a rule of this scope holds for this item."""
    stub = {"state": "active", "scope": scope, "acts": {"as": "guidance"}}
    return bool(rules.applying([stub], style=item.style, family=item.family, subject=item.subject))


def _holds_for(rule: dict, item: _Judged) -> bool:
    """Whether a rule holds for the kind of this item and, for a sound, its genre and class: a rule for impacts does not come back in the rejected sounds of another class."""
    kind = item.raw.get("type") if item.raw.get("type") in formats.RULE_KINDS else None
    return rules.holds_for(rule, kind, rules.item_genre(item.raw), sound_class=rules.item_class(item.raw))


def _returning(project: Path, voted: "list[_Round]", listed: "list[dict]") -> "list[dict]":
    latest: "dict[str, _Round]" = {}
    for one_round in voted:  # oldest first, so the last of a family is the latest
        if one_round.family:
            latest[one_round.family] = one_round
    found = []
    for rule in listed:
        if rule["state"] != "active":
            continue
        since, wanted = _active_since(rule), _normal(rule["defect"])
        for family, one_round in sorted(latest.items()):
            if one_round.sent < since:
                continue
            again = [item.id for item in _items(project, one_round) if wanted in item.defects and _belongs(rule["scope"], item) and _holds_for(rule, item)]
            if again:
                found.append({"rule": rule["id"], "defect": rule["defect"], "family": family, "round": one_round.name, "items": again})
    return found


# Proposing


def _scope_text(scope: dict) -> str:
    return "the project" if scope["level"] == "project" else f"the {scope['level']} {scope['name']!r}"


def _checked_evidence(project: Path, given: Any, voted: "dict[str, _Round | None]") -> "list[tuple[dict, _Judged]]":
    """The evidence as the rejected items of real votes. LearningError for anything else."""
    if not isinstance(given, list):
        raise LearningError(f'"evidence" must be a list of {{"round": ..., "item": ...}}, found {formats._spell(given)}.')
    problems = formats._evidence_problems(given)
    if problems:
        raise LearningError("; ".join(problems) + ".")
    found, seen = [], set()
    for entry in given:
        key = (entry["round"], entry["item"])
        if key in seen:
            raise LearningError(f"the evidence has {entry['round']}/{entry['item']} twice.")
        seen.add(key)
        if entry["round"] not in voted:
            try:
                voted[entry["round"]] = _one_round(project, entry["round"])
            except LearningError:
                voted[entry["round"]] = None
        one_round = voted[entry["round"]]
        if one_round is None:
            raise LearningError(f"the evidence names the round {entry['round']!r}, which has no votes.")
        item = next((one for one in _items(project, one_round) if one.id == entry["item"]), None)
        if item is None:
            raise LearningError(f"the evidence names {entry['item']!r}, which is not an item of the round {entry['round']!r}.")
        if item.choice != "reject":
            raise LearningError(f"the evidence names {entry['round']}/{entry['item']}, which is not rejected.")
        found.append(({"round": entry["round"], "item": entry["item"]}, item))
    return found


def _checked_choices(listed: Any, name: str, problems: "Callable[[Any], list[str]]") -> "list[dict]":
    if not isinstance(listed, list):
        raise LearningError(f'"{name}" must be a list, found {formats._spell(listed)}.')
    for position, one in enumerate(listed):
        found = problems(one)
        if found:
            raise LearningError(f'"{name}"[{position}]: ' + "; ".join(found) + ".")
    unique = []
    for one in listed:
        if one in unique:
            raise LearningError(f'"{name}" has {formats._show(one)} twice.')
        unique.append(one)
    return unique


def _blocker(listed: "list[dict]", defect: str, scope: dict, evidence: "list[dict]", kinds: "list[str] | None" = None, genres: "list[str] | None" = None, classes: "list[str] | None" = None) -> "dict | None":
    """The rule that stops a new one about this defect, here, for these kinds of item (and genres and classes of sound), with this evidence, if there is one."""
    if rules.may_propose(listed, defect, scope, evidence, kinds, genres, classes):
        return None
    return next((rule for rule in listed if not rules.may_propose([rule], defect, scope, evidence, kinds, genres, classes)), None)


def _left_half_way(project: Path, rule: dict, text: str, scope: dict, acts: dict, evidence: "list[dict]") -> bool:
    """Whether a rule waiting for a decision is this very proposal, stopped by a crash before its file was written."""
    if rule["state"] != "proposed" or _proposal_path(project, rule["id"]).exists():
        return False
    return (rule["text"], rule["scope"], rule["acts"], rule["evidence"]) == (text, scope, acts, evidence)


def _proposal_path(project: Path, identifier: str) -> Path:
    return inside.place(project, project / "keepcool" / "proposals" / f"{identifier}.json")


def propose(project: "str | Path", document: dict) -> dict:
    """Proposes a rule to a person, or a change of taste, or both. Returns {"proposal", "file", "rule"}.

    document is {"text", "defect", "origin" ("rejects", "note" or "history"), "guess": why Claude thinks so,
    "scopes": [the scopes offered, the rule's own first], "acts": [the ways to act offered, the rule's own first],
    "evidence": [{"round", "item"}], "contradicts": [{"rule": id, "text": why}], "taste": [{"id", "file", "field",
    "before", "after"}], "note": {"round", "index"}, "kinds": [...], "genres": [...], "classes": [...]}. A proposal of taste alone has only "guess" and "taste".

    "kinds", "genres" and "classes" say which items the rule is for (see rules.py): ["audio"] and, if wanted, some of the genres and classes of sounds. If they are
    not said, a rule whose evidence is all sounds, or that comes from the note of a round of sounds only, is for sounds; any other rule is
    for pictures and animations, as every rule was before sounds. Every way of acting that is offered must fit them (a check of KeepCool on
    frames is not offered for sounds).

    All is checked before anything is written: the evidence must be rejected items of real votes, of the place
    the rule is to hold, and at least as many as the threshold unless the rule comes from a note; so a
    rule from the history, which looks at what was liked as well, still needs the rejected evidence (liked alone is never
    enough). The rule must be allowed by rules.may_propose(); a note, which is a person dictating a rule, is stopped only
    by a rule that is waiting for a decision or that the person rejected, never by one that is active. "contradicts"
    names active rules. Each change of taste names a file inside keepcool/styles or keepcool/recipes and a dotted
    path to a text in it, which must be exactly "before". "note" links the rule to the line of the sorted note
    ("sorted.rules[index]" of that round) that dictated it, which is then marked as proposed.

    The rule is added to rules.json as proposed, and the proposal file is written at once after it. If a crash came
    between the two, proposing the same again finds the rule without its file and goes on with it.
    """
    project = Path(project).resolve()
    if not isinstance(document, dict):
        raise LearningError(f"the proposal must be an object, found {formats._spell(document)}.")
    _only(document, _PROPOSAL_FIELDS, "the proposal")
    if not _text(document.get("guess")):
        raise LearningError('"guess" must be a text with something in it: why Claude thinks so.')
    with _learning_lock(project):
        listed = _rule_list(project)
        has_rule = any(name in document for name in _RULE_FIELDS)
        if has_rule:
            missing = [name for name in _RULE_FIELDS if name not in document]
            if missing:
                raise LearningError(f"a rule needs {', '.join(missing)} as well.")
        taste = _checked_taste(project, document.get("taste", []))
        if not has_rule and not taste:
            raise LearningError('a proposal needs a rule or something in "taste".')
        if not has_rule and ("evidence" in document or "contradicts" in document or "note" in document):
            raise LearningError('a proposal of taste alone has no "evidence", "contradicts" or "note".')
        if has_rule:
            return _propose_rule(project, document, listed, taste)
        return _write_proposal(project, _next_taste_id(project), document["guess"], [], [], [], [], taste, None)


def _propose_rule(project: Path, document: dict, listed: "list[dict]", taste: "list[dict]") -> dict:
    text = _checked_text(document["text"], '"text"', LONGEST_TEXT)
    defect = _checked_text(document["defect"], '"defect"', LONGEST_DEFECT)
    origin = document["origin"]
    if origin not in _ORIGINS:
        raise LearningError(f'"origin" is {formats._show(origin)}, expected one of: {", ".join(_ORIGINS)}.')
    scopes = _checked_choices(document["scopes"], "scopes", formats.scope_problems)
    acts = _checked_choices(document["acts"], "acts", formats.acts_problems)
    if not scopes or not acts:
        raise LearningError('"scopes" and "acts" need at least one each: the first is the one the rule has.')
    marked = _note_line(project, document.get("note"), origin)
    voted: "dict[str, _Round | None]" = {}
    evidence = _checked_evidence(project, document.get("evidence", []), voted)
    held = _checked_kinds(project, document, acts, evidence, marked)
    for scope in scopes:
        for _, item in evidence:
            if not _belongs(scope, item):
                raise LearningError(
                    f"{item.round}/{item.id} is of the family {item.family!r} and the style {item.style!r}, and the rule is offered for {_scope_text(scope)}: "
                    f"the evidence must be of the place where the rule holds ({'the subject is ' + repr(item.subject) if scope['level'] == 'subject' else 'see the scope'})."
                )
    limit = threshold(project)
    if origin != "note" and len(evidence) < limit:
        raise LearningError(f"a rule needs at least {limit} rejected images as evidence, found {len(evidence)}.")
    refs = [ref for ref, _ in evidence]
    contradicts = _checked_contradicts(document.get("contradicts", []), listed)
    blocker = _blocker(listed, defect, scopes[0], refs, held.get("kinds"), held.get("genres"), held.get("classes"))
    if blocker and _left_half_way(project, blocker, text, scopes[0], acts[0], refs):
        made = blocker
    elif blocker and not (origin == "note" and blocker["state"] == "active"):
        said = {"active": "is active and says it already", "proposed": "is waiting for a decision about it", "rejected": "was rejected, and this is all the evidence it has seen"}
        raise LearningError(f"rule {blocker['id']} {said.get(blocker['state'], 'stands in the way')}: a new rule about {defect!r} in {_scope_text(scopes[0])} would say nothing new.")
    else:
        made = rules.add(project, text=text, scope=scopes[0], acts=acts[0], defect=_tidy(defect), origin=origin, evidence=refs, state="proposed", **held)
    told = _write_proposal(project, made["id"], document["guess"], scopes, acts, refs, contradicts, taste, made)
    if marked is not None:
        round_name, index = marked
        _update_votes(project, round_name, lambda stored: stored["sorted"]["rules"][index].__setitem__("proposed", made["id"]) is None)
    return told


def _checked_kinds(project: Path, document: dict, acts: "list[dict]", evidence: "list[tuple[dict, _Judged]]", marked: "tuple[str, int] | None") -> dict:
    """The "kinds", "genres" and "classes" a rule is made with: what the document says or, if it says neither, what the evidence and the note it comes from are.

    {} for a rule of pictures and animations. LearningError if what is said does not fit, or does not fit one of the ways of acting that are offered.
    """
    given: dict = {name: document[name] for name in ("kinds", "genres", "classes") if name in document}
    mixed = {one.raw.get("type") == "audio" for _, one in evidence}
    if len(mixed) == 2 and not given:
        raise LearningError("the evidence is of sounds and of pictures together: a rule says one thing about sounds and another about pictures, so propose them apart (or say \"kinds\" for a rule that is for both).")
    if ("genres" in given or "classes" in given) and "kinds" not in given:
        given["kinds"] = ["audio"]
    if not given:
        seen = {one.raw.get("type") for _, one in evidence}
        if not seen and marked is not None:
            seen = {item.get("type") for item in _one_round(project, marked[0]).document.get("items", []) if isinstance(item, dict)}
        if seen == {"audio"}:
            given["kinds"] = ["audio"]
    for way in acts:
        problems = formats.kinds_problems({**given, "acts": way})
        if problems:
            raise LearningError("; ".join(problems) + ".")
    return given


def _note_line(project: Path, note: Any, origin: str) -> "tuple[str, int] | None":
    """The line of a sorted note that a rule comes from, checked: it must be there, a rule, and not proposed yet."""
    if note is None:
        return None
    if origin != "note":
        raise LearningError('a "note" can only be given for a rule whose origin is "note".')
    if not isinstance(note, dict) or not isinstance(note.get("round"), str) or type(note.get("index")) is not int or set(note) != {"round", "index"}:
        raise LearningError('"note" must be {"round": ..., "index": ...}: the line of the sorted rules the rule comes from.')
    try:
        one_round = _one_round(project, note["round"])
    except LearningError as error:
        raise LearningError(f"the note: {error}") from None
    lines = one_round.document.get("sorted", {}).get("rules", [])
    if not 0 <= note["index"] < len(lines):
        raise LearningError(f"the note of {note['round']} has no rule number {note['index']}.")
    if lines[note["index"]].get("proposed"):
        raise LearningError(f"rule number {note['index']} of the note of {note['round']} was proposed already, as {lines[note['index']]['proposed']}.")
    return note["round"], note["index"]


def _checked_contradicts(given: Any, listed: "list[dict]") -> "list[dict]":
    if not isinstance(given, list):
        raise LearningError(f'"contradicts" must be a list, found {formats._spell(given)}.')
    active = {rule["id"] for rule in listed if rule["state"] == "active"}
    kept = []
    for position, line in enumerate(given):
        where = f'"contradicts"[{position}]'
        if not isinstance(line, dict) or set(line) != {"rule", "text"} or not _text(line["rule"]) or not _text(line["text"]):
            raise LearningError(f'{where} must be {{"rule": id, "text": why}}.')
        if line["rule"] not in active:
            raise LearningError(f"{where}: {line['rule']!r} is not an active rule.")
        kept.append({"rule": line["rule"], "text": _checked_text(line["text"], f'{where}: "text"', LONGEST_TEXT)})
    return kept


def _field_path(field_name: Any) -> "list[str]":
    parts = field_name.split(".") if isinstance(field_name, str) else []
    if not parts or not all(parts):
        raise LearningError(f'"field" must be a dotted path like "look.outline", found {formats._show(field_name)}.')
    return parts


def _step(inside: Any, part: str) -> Any:
    """What is under one name of a path: a key of an object, or a position in a list. KeyError if there is nothing."""
    if isinstance(inside, dict):
        return inside[part]
    if isinstance(inside, list) and part.isdigit():
        return inside[int(part)]
    raise KeyError(part)


def _taste_file(project: Path, name: Any) -> Path:
    """A file of styles or recipes of the project, which must be there and stay inside."""
    if not formats.is_project_path(name):
        raise LearningError(f'"file" must be a path inside the project, found {formats._show(name)}.')
    try:
        path = inside.place(project, project / name).resolve()
    except inside.Outside as error:
        raise LearningError(f"{name}: must be a file inside the project ({error})") from None
    allowed = [(project / "keepcool" / folder).resolve() for folder in _TASTE_FOLDERS]
    if not any(path.is_relative_to(folder) and path != folder for folder in allowed):
        raise LearningError(f"{name}: must be a file inside keepcool/styles or keepcool/recipes of the project.")
    if not path.is_file():
        raise LearningError(f"{name}: there is no such file.")
    return path


def _read_taste_file(path: Path, name: str) -> Any:
    return _parse_taste(path.read_bytes(), name)


def _parse_taste(raw: bytes, name: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except RecursionError:
        raise LearningError(f"{name}: the JSON is nested too deeply to be read.") from None
    except ValueError:  # a UnicodeDecodeError is one too
        raise LearningError(f"{name}: not valid JSON.") from None


def _checked_taste(project: Path, given: Any) -> "list[dict]":
    if not isinstance(given, list):
        raise LearningError(f'"taste" must be a list, found {formats._spell(given)}.')
    kept, names = [], set()
    for position, entry in enumerate(given):
        where = f'"taste"[{position}]'
        _only(entry, _TASTE_FIELDS, where)
        for name in _TASTE_FIELDS:
            if name not in entry:
                raise LearningError(f'{where}: "{name}" is missing.')
        identifier = entry["id"]
        if not _text(identifier):
            raise LearningError(f'{where}: "id" must be a text with something in it.')
        if identifier in names:
            raise LearningError(f'"taste" uses the id {identifier!r} twice.')
        names.add(identifier)
        parts = _field_path(entry["field"])
        path = _taste_file(project, entry["file"])
        inside = _read_taste_file(path, entry["file"])
        try:
            current = inside
            for part in parts:
                current = _step(current, part)
        except (KeyError, IndexError):
            raise LearningError(f'{where}: there is nothing at {entry["field"]!r} in {entry["file"]}.') from None
        if not isinstance(current, str):
            raise LearningError(f'{where}: {entry["field"]!r} in {entry["file"]} is not a text, and only a text can be changed.')
        if not isinstance(entry["before"], str) or current != entry["before"]:
            raise LearningError(f'{where}: {entry["field"]!r} in {entry["file"]} holds {current!r}, not {entry["before"]!r}: "before" must be the text as it is now.')
        _checked_text(entry["after"], f'{where}: "after"', LONGEST_TEXT)
        kept.append({name: entry[name] for name in _TASTE_FIELDS})
    return kept


def _next_taste_id(project: Path) -> str:
    highest = 0
    for path in (project / "keepcool" / "proposals").glob("t-*.json"):
        found = re.fullmatch(r"t-([0-9]+)", path.stem)
        highest = max(highest, int(found.group(1)) if found else 0)
    return f"t-{highest + 1:03d}"


def _write_proposal(project: Path, identifier: str, guess: str, scopes: list, acts: list, evidence: list, contradicts: list, taste: list, rule: "dict | None") -> dict:
    stored: dict = {"id": identifier, "guess": guess, "state": "waiting", "created": _now(), "scopes": scopes, "acts": acts, "evidence": evidence, "contradicts": contradicts, "taste": taste}
    if rule is not None:
        stored["rule"] = identifier
        stored["proposed"] = {name: rule[name] for name in _RULE_OFFER}
    path = _proposal_path(project, identifier)
    formats.write(path, "proposal", stored)
    return {"proposal": identifier, "file": str(path), "rule": rule}


# Answering


def _checked_answers(proposal: dict, answers: Any) -> dict:
    """What a person decided in the page, checked against what was offered. The same answers, as plain data."""
    if not isinstance(answers, dict):
        raise LearningError(f"the answers must be an object, found {formats._spell(answers)}.")
    _only(answers, ("rule", "taste"), "the answers")
    checked: dict = {}
    if "rule" in proposal:
        if "rule" not in answers:
            raise LearningError('the answers need "rule": what was decided about the rule.')
        checked["rule"] = _checked_rule_answer(proposal, answers["rule"])
    elif "rule" in answers:
        raise LearningError(f'{proposal["id"]} has no rule to decide on: the answers cannot have "rule".')
    taste = answers.get("taste", {})
    if not isinstance(taste, dict):
        raise LearningError(f'"taste" must be an object with one answer for each change of taste, found {formats._spell(taste)}.')
    known = {entry["id"] for entry in proposal["taste"]}
    checked["taste"] = {}
    for identifier, one in taste.items():
        if identifier not in known:
            raise LearningError(f"there is no change of taste {identifier!r} in {proposal['id']}.")
        _only(one, ("decision", "after"), f"taste {identifier!r}")
        decision = one.get("decision")
        if decision not in ("accept", "change", "none"):
            raise LearningError(f'taste {identifier!r}: "decision" is {formats._show(decision)}, expected one of: accept, change, none.')
        if decision == "change":
            _checked_text(one.get("after"), f'taste {identifier!r}: "after"', LONGEST_TEXT)
        elif "after" in one:
            raise LearningError(f'taste {identifier!r}: "after" can only be given with the decision "change".')
        checked["taste"][identifier] = dict(one)
    return checked


def _checked_rule_answer(proposal: dict, one: Any) -> dict:
    _only(one, ("decision", "text", "scope", "acts", "defect", "why", "not_evidence"), 'the answer about the rule')
    decision = one.get("decision")
    if decision not in ("accept", "change", "other", "none"):
        raise LearningError(f'the rule: "decision" is {formats._show(decision)}, expected one of: accept, change, other, none.')
    applies = decision in ("accept", "change")
    for name in ("text", "scope", "acts", "not_evidence") + (() if decision == "other" else ("defect",)):
        if name in one and (not applies or (name == "text" and decision != "change")):
            raise LearningError(f'the rule: "{name}" can only be given with the decision {"change" if name == "text" else "accept or change"}, not with {decision}.')
    if "text" in one:
        _checked_text(one["text"], 'the rule: "text"', LONGEST_TEXT)
    for name, offered in (("scope", proposal["scopes"]), ("acts", proposal["acts"])):
        if name in one and one[name] not in offered:
            raise LearningError(f'the rule: "{name}" is not one of those offered: {formats._show(offered)}.')
    if "defect" in one:
        _checked_text(one["defect"], 'the rule: "defect"', LONGEST_DEFECT)
    if "why" in one:
        _checked_text(one["why"], 'the rule: "why"', formats.LONGEST_SORTED)
    if "not_evidence" in one:
        removed = one["not_evidence"]
        if not isinstance(removed, list) or not all(isinstance(entry, dict) and entry in proposal["evidence"] for entry in removed):
            raise LearningError('the rule: "not_evidence" must be a list of images that are in the evidence of the proposal.')
    return dict(one)


def answer(project: "str | Path", identifier: str, answers: dict) -> dict:
    """Applies what a person decided in the page about a proposal. Returns what was done.

    answers is {"rule": {"decision": "accept" | "change" | "other" | "none", "text"?, "scope"?, "acts"?, "defect"?,
    "why"?, "not_evidence": [{"round", "item"}]}, "taste": {"<id>": {"decision": "accept" | "change" | "none", "after"?}}}.
    A proposal of taste alone has no "rule".

    accept and change make the rule active, with the changes given (the scope and the way of acting must be among those
    offered; the text can be given only with change); the images in not_evidence are taken out of its evidence, and the
    hypotheses of the images that stay, about this defect, become confirmed (and take the new name, if the person
    changed the defect). other rejects the rule with the reason "another defect: ..."; if the person wrote the other
    defect, the hypotheses of the evidence get it and are confirmed, as the person's own words. none rejects the rule
    with the reason. A change of taste that is accepted or changed sets the text in the file of the style or recipe, but
    only if the text there is still the one it was proposed to change; if it is not, a problem is told, and nothing
    else is undone. A taste that is not answered is left alone.

    If the rule of rules.json is not the one that was proposed (its text, scope, way of acting or defect were changed
    since), nothing is done and the answer is refused in words: a person decides on what the page showed.
    A proposal is answered once: asking again is refused. The first thing written is the answers themselves, in the
    proposal ("pending"); then each step, each of which gives the same result when repeated; the last is the
    proposal, marked answered. So after a crash the same answers, given again, end in the state a clean run would
    have: other answers are refused until then.
    """
    project = Path(project).resolve()
    if not isinstance(identifier, str) or not _PROPOSAL_ID.fullmatch(identifier):
        raise LearningError(f"{formats._show(identifier)} is not the id of a proposal, like r-007 or t-001.")
    with _learning_lock(project):
        path = _proposal_path(project, identifier)
        if not path.is_file():
            raise LearningError(f"there is no proposal {identifier!r}.")
        proposal = formats.read(path, "proposal")
        if proposal["state"] == "answered":
            raise LearningError(f"{identifier} is answered already: it is not answered twice.")
        checked = _checked_answers(proposal, answers)
        rule: "dict | None" = None
        if "rule" in proposal:
            rule = next((one for one in _rule_list(project) if one["id"] == identifier), None)
            if rule is None:
                raise LearningError(f"the rule {identifier} is not in the rules of the project any more.")
        pending = proposal.get("pending")
        if rule is not None and rule["state"] == "proposed":
            problem = rule_problem(proposal, rule)
            if problem:
                raise LearningError(problem)
            pending = None  # the rule is not decided, so nothing was done, whatever a record of the proposal says
        if pending is None:
            if rule is not None and rule["state"] != "proposed":
                raise LearningError(f"rule {identifier} is {rule['state']}, not waiting for a decision.")
            pending = {"answers": checked, "defect": rule["defect"] if rule else None}
            formats.write(path, "proposal", {**proposal, "pending": pending})
        else:
            _check_pending(identifier, pending, checked, rule)
        results: dict = {"proposal": identifier, "rule": None, "taste": {}, "problems": [], "confirmed": 0}
        if rule is not None:
            results["rule"] = _decide(project, identifier, checked["rule"])
            results["confirmed"] = _confirm_for(project, results["rule"], checked["rule"], pending["defect"])
        for entry in proposal["taste"]:
            decision = checked["taste"].get(entry["id"], {"decision": "none"})
            if decision["decision"] == "none":
                results["taste"][entry["id"]] = "skipped"
                continue
            after = decision.get("after", entry["after"])
            results["taste"][entry["id"]] = _apply_taste(project, entry, after, results["problems"])
        _finish(path, proposal, checked, results)
        return results


def rule_problem(proposal: dict, rule: dict) -> "str | None":
    """In words, what is wrong if the rule of rules.json is not the one that was offered to the person; None if it is.

    The proposal keeps the rule as it was proposed (text, scope, acts and defect). A proposal made before that was kept
    has only the scope and the way of acting to compare, the first of those on offer.
    """
    offered = proposal.get("proposed")
    if not isinstance(offered, dict):
        offered = {"scope": (proposal.get("scopes") or [None])[0], "acts": (proposal.get("acts") or [None])[0]}
    changed = [name for name in _RULE_OFFER if name in offered and offered[name] != rule.get(name)]
    if changed:
        return f"rule {rule['id']} was changed after it was proposed ({', '.join(changed)}): what the person decides on is not what rules.json says now, so nothing was done."
    return None


def _check_pending(identifier: str, pending: Any, checked: dict, rule: "dict | None") -> None:
    """The record of a half-done answer must be sound, say the same as the answers now, and fit the state of the rule."""
    if not isinstance(pending, dict) or not isinstance(pending.get("answers"), dict) or not (pending.get("defect", 0) is None or isinstance(pending.get("defect"), str)):
        raise LearningError(f"{identifier} has a record of a half-done answer that cannot be read, so it was not answered.")
    if pending["answers"] != json.loads(json.dumps(checked)):
        raise LearningError(f"{identifier} was half answered, and the answers were not the same: give the same answers again to finish.")
    if rule is not None:
        wanted = "active" if checked["rule"]["decision"] in ("accept", "change") else "rejected"
        if rule["state"] != wanted:
            raise LearningError(f"rule {identifier} is {rule['state']}, and the answers would make it {wanted}: the half-done answer does not fit, so nothing was done.")


def _decide(project: Path, identifier: str, one: dict) -> dict:
    """The decision about the rule, made if it is not made yet. The rule as it is after."""
    rule = next(rule for rule in _rule_list(project) if rule["id"] == identifier)
    decision = one["decision"]
    if decision in ("accept", "change"):
        if rule["state"] == "active":
            return rule
        changes = {name: one[name] for name in ("text", "scope", "acts", "defect") if name in one}
        if "not_evidence" in one:
            removed = {(entry["round"], entry["item"]) for entry in one["not_evidence"]}
            changes["evidence"] = [entry for entry in rule["evidence"] if (entry["round"], entry["item"]) not in removed]
        return rules.decide(project, identifier, "active", one.get("why"), **changes)
    if rule["state"] == "rejected":
        return rule
    if decision == "other":
        words = [part for part in (one.get("defect"), one.get("why")) if part]
        why = "another defect: " + (". ".join(words) if len(words) == 2 else words[0] if words else "not named")
    else:
        why = one.get("why") or "the person said no"
    return rules.decide(project, identifier, "rejected", why)


def _confirm_for(project: Path, rule: dict, one: dict, original_defect: str) -> int:
    """The hypotheses that the decision confirms or renames. How many are confirmed."""
    decision = one["decision"]
    if decision == "none" or (decision == "other" and not one.get("defect")):
        return 0
    named = _tidy(one["defect"]) if one.get("defect") else None
    names = {_normal(original_defect), _normal(rule["defect"])}
    if named:
        names.add(_normal(named))
    if decision == "other":
        return _confirm(project, rule["evidence"], names, named, one.get("why"), True)
    renamed = named if named and _normal(named) != _normal(original_defect) else None
    return _confirm(project, rule["evidence"], names, renamed, None, False)


def _confirm(project: Path, evidence: "list[dict]", names: "set[str]", rename: "str | None", text: "str | None", person: bool) -> int:
    """Confirms, in the votes, the hypotheses of these images that have one of these defects; may rename them and put the person's words in."""
    by_round: "dict[str, set[str]]" = {}
    for entry in evidence:
        by_round.setdefault(entry["round"], set()).add(entry["item"])
    total = 0
    for name, items in sorted(by_round.items()):
        count = [0]

        def change(stored: dict, items: "set[str]" = items, count: "list[int]" = count) -> bool:
            changed = False
            for hypothesis in stored.get("hypotheses", []):
                if _normal(str(hypothesis.get("defect", ""))) in names and items & set(hypothesis.get("items", [])):
                    count[0] += 1
                    wanted = {"confirmed": True}
                    if rename:
                        wanted["defect"] = rename
                    if person:
                        wanted["by"] = "person"
                    if text:
                        wanted["text"] = text
                    if any(hypothesis.get(key) != value for key, value in wanted.items()):
                        hypothesis.update(wanted)
                        changed = True
            return changed

        try:
            _update_votes(project, name, change)
        except (ValueError, OSError):  # a name that is not a round's, votes that are gone or damaged: there is no hypothesis to confirm
            continue
        total += count[0]
    return total


def _apply_taste(project: Path, entry: dict, after: str, problems: "list[str]") -> str:
    """Sets the text of a change of taste if it is still what it was. "applied", or "stale" with a line in problems."""
    name, parts = entry["file"], _field_path(entry["field"])
    try:
        path = _taste_file(project, name)
        raw = path.read_bytes()
        document = _parse_taste(raw, name)
        parent: Any = document
        for part in parts[:-1]:
            parent = _step(parent, part)
        current = _step(parent, parts[-1])
    except (LearningError, KeyError, IndexError) as error:
        problems.append(f"{entry['id']}: {name} cannot be changed any more ({error if isinstance(error, LearningError) else 'the place is gone'}); it was left as it is.")
        return "stale"
    if current == after:
        return "applied"
    if current != entry["before"]:
        problems.append(f"{entry['id']}: {entry['field']!r} in {name} holds {current!r} now, not {entry['before']!r}: it was left as it is.")
        return "stale"
    try:
        _set_field(path, raw, document, parts, after)
    except LearningError as error:
        problems.append(f"{entry['id']}: {name} was left as it is: {error}")
        return "stale"
    return "applied"


_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.DOTALL)


def _space(text: str, at: int) -> int:
    while text[at] in " \t\r\n":
        at += 1
    return at


def _end_of(text: str, at: int) -> int:
    """Where the value that starts at this place of a sound JSON text ends. Without recursion, so depth does not matter."""
    if text[at] == '"':
        return _JSON_STRING.match(text, at).end()  # type: ignore[union-attr]
    if text[at] in "[{":
        depth = 0
        while True:
            if text[at] == '"':
                at = _JSON_STRING.match(text, at).end()  # type: ignore[union-attr]
                continue
            depth += text[at] in "[{"
            depth -= text[at] in "]}"
            at += 1
            if depth == 0:
                return at
    while at < len(text) and text[at] not in " \t\r\n,]}":
        at += 1
    return at


def _inside_at(text: str, at: int, part: str) -> int:
    """Where the value under one name (or position) of the object (or array) that starts here begins. A repeated key is the last, as json.loads takes it."""
    opening = text[at]
    at = _space(text, at + 1)
    found, position = None, 0
    while text[at] not in "]}":
        key = None
        if opening == "{":
            end = _JSON_STRING.match(text, at).end()  # type: ignore[union-attr]
            key = json.loads(text[at:end])
            at = _space(text, _space(text, end) + 1)
        if (key == part) if opening == "{" else (part.isdigit() and position == int(part)):
            found = at
        position += 1
        at = _space(text, _end_of(text, at))
        if text[at] == ",":
            at = _space(text, at + 1)
    if found is None:
        raise KeyError(part)
    return found


def _set_field(path: Path, raw: bytes, document: Any, parts: "list[str]", after: str) -> None:
    """Puts a text at a path of a style or recipe file, changing nothing else in it, and writes the file in one move.

    The file is not written out again from what was parsed (that turns 1e2 into 100.0, drops a key that is there
    twice and loses the layout): the old text is cut where the old value stands and the new one put in. Before
    anything is written, the new text is parsed and must be the old document with that one text changed.
    """
    text = raw.decode("utf-8-sig")
    try:
        start = _space(text, 0)
        for part in parts:
            start = _inside_at(text, start, part)
        end = _end_of(text, start)
        try:
            after.encode("utf-8")
            new = json.dumps(after, ensure_ascii=False)
        except UnicodeEncodeError:  # half a character cannot be written as it is
            new = json.dumps(after)
        changed = text[:start] + new + text[end:]
        expected = copy.deepcopy(document)
        parent: Any = expected
        for part in parts[:-1]:
            parent = _step(parent, part)
        parent[int(parts[-1]) if isinstance(parent, list) else parts[-1]] = after
        sound = json.dumps(json.loads(changed)) == json.dumps(expected)
    except (KeyError, IndexError, ValueError, RecursionError, AttributeError):
        sound = False
    if not sound:
        raise LearningError("changing only that text would have changed something else in the file, so nothing was written.")
    formats._replace(path, (b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + changed.encode("utf-8"))


def _finish(path: Path, proposal: dict, checked: dict, results: dict) -> None:
    """Marks the proposal as answered, with what was decided and what was told, and takes the half-way record out."""
    stored = {name: value for name, value in proposal.items() if name != "pending"}
    stored.update({"state": "answered", "answered": _now(), "answer": {**checked, "results": results["taste"], "problems": results["problems"]}})
    formats.write(path, "proposal", stored)


# What the rules did


def _share(rounds_: "list[tuple[str, int, int]]") -> dict:
    judged, rejected = sum(one[1] for one in rounds_), sum(one[2] for one in rounds_)
    return {"rounds": [one[0] for one in rounds_], "judged": judged, "rejected": rejected, "share": round(rejected / judged, 3) if judged else None}


def effect(project: "str | Path") -> dict:
    """For each active rule, how often its defect was rejected in its scope before and after it became active.

    The rounds taken are those that judged something of the scope (an item that was liked, rejected or almost right);
    a round is before if it was answered before the rule became active, else after. For each period: the rounds, how
    many items of the scope were judged, how many were rejected for this defect, and the share. The verdict is "helping"
    if there are at least two later rounds and the share fell, "not helping" if there are at least two and it did not go
    down, "too early" otherwise (also when nothing was judged before). A defect that was not rejected before or after
    says nothing about the rule, which may come from a guide or from a note: the verdict is "never rejected".
    """
    project = Path(project).resolve()
    voted, problems = _read_all(project)
    judged_items = [(one_round, _items(project, one_round)) for one_round in voted]
    found = []
    for rule in _rule_list(project):
        if rule["state"] != "active":
            continue
        since, wanted = _active_since(rule), _normal(rule["defect"])
        periods: "dict[str, list[tuple[str, int, int]]]" = {"before": [], "after": []}
        for one_round, items in judged_items:
            inside = [item for item in items if item.choice in formats.VOTE_CHOICES and _belongs(rule["scope"], item)]
            if inside:
                periods["before" if one_round.sent < since else "after"].append((one_round.name, len(inside), sum(item.choice == "reject" and wanted in item.defects for item in inside)))
        before, after = _share(periods["before"]), _share(periods["after"])
        if len(periods["after"]) < 2 or before["share"] is None:
            verdict = "too early"
        elif not before["rejected"] and not after["rejected"]:
            verdict = "never rejected"
        else:
            verdict = "helping" if after["rejected"] / after["judged"] < before["rejected"] / before["judged"] else "not helping"
        found.append({"rule": rule["id"], "defect": rule["defect"], "scope": rule["scope"], "active_since": since, "before": before, "after": after, "verdict": verdict})
    return {"rules": found, "problems": problems}


def subjects_without_approval(project: "str | Path") -> dict:
    """The subjects judged in each of the last N rounds that judged them, and never approved in those rounds.

    Only rounds of kind choose or verdict count, and only those where the subject had an item that the person liked,
    rejected or found almost right. N is "rounds_without_approval" of keepcool.json, 3 if it says nothing. A subject
    with fewer than N such rounds says nothing yet. Subjects of different families are different subjects.
    """
    project = Path(project).resolve()
    path = project / "keepcool" / "keepcool.json"
    config = formats.read(path, "config") if path.is_file() else {}
    limit = config.get("rounds_without_approval", DEFAULT_ROUNDS_WITHOUT_APPROVAL)
    voted, problems = _read_all(project)
    history: "dict[tuple[str, str], list[tuple[str, bool]]]" = {}
    for one_round in voted:
        if one_round.document["kind"] not in ("choose", "verdict"):
            continue
        here: "dict[tuple[str, str], bool]" = {}
        for item in _items(project, one_round):
            if item.choice in formats.VOTE_CHOICES:
                key = (item.family or "", item.subject)
                here[key] = here.get(key, False) or item.approved
        for key, approved in here.items():
            history.setdefault(key, []).append((one_round.name, approved))
    found = [
        {"family": family, "subject": subject, "rounds": [name for name, _ in seen[-limit:]]}
        for (family, subject), seen in sorted(history.items())
        if len(seen) >= limit and not any(approved for _, approved in seen[-limit:])
    ]
    return {"limit": limit, "subjects": found, "problems": problems}


def history(project: "str | Path") -> dict:
    """Everything liked and rejected in all the rounds, by family and subject, with where each image came from.

    The material to look back over a project: for each subject the images liked (and whether approved) and rejected
    (with the reasons, the names of the hypotheses and the small picture), each with the part of its origin that says
    how it was made (the prompt, the seed, the models, when known), and the notes of the rounds with their sorting.
    Nothing here proposes a rule: what was only liked never becomes one.
    """
    project = Path(project).resolve()
    voted, problems = _read_all(project)
    families: "dict[str, dict[str, dict]]" = {}
    notes = []
    for one_round in voted:
        for item in _items(project, one_round):
            if item.choice not in ("like", "reject"):
                continue
            where = families.setdefault(item.family or "", {}).setdefault(item.subject, {"subject": item.subject, "liked": [], "rejected": []})
            entry: dict = {"round": item.round, "item": item.id}
            origin = {name: item.origin[name] for name in _ORIGIN_PARTS if name in item.origin}
            if item.choice == "like":
                where["liked"].append({**entry, "approved": item.approved, "origin": origin})
                continue
            guessed = [_tidy(one["defect"]) for one in one_round.document.get("hypotheses", []) if _text(one.get("defect")) and item.id in one.get("items", [])]
            entry.update({"reasons": item.reasons, "hypotheses": guessed, "origin": origin})
            if item.thumbnail:
                entry["thumbnail"] = str(item.thumbnail)
            where["rejected"].append(entry)
        said = {name: one_round.document[name] for name in ("note", "sorted") if one_round.document.get(name)}
        if said:
            notes.append({"round": one_round.name, "family": one_round.family, "sent": one_round.sent, **said})
    listed = [{"family": family, "subjects": [subjects[name] for name in sorted(subjects)]} for family, subjects in sorted(families.items())]
    return {"families": listed, "notes": notes, "problems": problems}


# The command


def _document(where: str) -> Any:
    """A JSON document from a file, or from the standard input if where is "-"."""
    try:
        text = sys.stdin.read() if where == "-" else Path(where).read_text(encoding="utf-8-sig")
        return json.loads(text)
    except ValueError as error:
        raise LearningError(f"{'the input' if where == '-' else where}: not valid JSON ({error}).") from None


def main(arguments: "list[str] | None" = None) -> int:
    """Gives Claude what it needs after a page was answered, and writes down and applies what it understood."""
    parser = argparse.ArgumentParser(prog="python kc.py learn", description="What the answers of the pages say, and the rules that come from them.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("show", "what Claude needs to look at in a voted round"),
        ("record", "writes Claude's hypotheses and the sorting of the note into the votes of a round"),
        ("defects", "counts the images rejected for the same defect, by family and by style"),
        ("due", "says what deserves a rule now, and which rules see their defect again"),
        ("propose", "proposes a rule and changes of taste to a person"),
        ("retire", "takes an active rule out of use, after the person has said yes"),
        ("effect", "says, for each active rule, whether its defect is rejected less"),
        ("subjects", "lists the subjects judged for some rounds with nothing approved"),
        ("history", "everything liked and rejected, by family and subject"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        if action in ("show", "record"):
            one.add_argument("--round", required=True, help="the round, such as potions-02")
        if action == "retire":
            one.add_argument("--id", required=True, help="the rule, such as r-007")
            one.add_argument("--why", required=True, help="why it is taken out of use")
        if action in ("record", "propose"):
            one.add_argument("--file", required=True, help="the JSON document, or - to read it from the standard input")
        if action == "defects":
            one.add_argument("--family", help="only this family")
            one.add_argument("--style", help="only this style")
            one.add_argument("--defect", help="only this defect")
    options = parser.parse_args(arguments)
    try:
        if options.action == "show":
            told = show(options.project, options.round)
        elif options.action == "record":
            told = record(options.project, options.round, _document(options.file))
        elif options.action == "defects":
            told = defects(options.project, family=options.family, style=options.style, defect=options.defect)
        elif options.action == "due":
            told = due(options.project)
        elif options.action == "propose":
            told = propose(options.project, _document(options.file))
        elif options.action == "retire":
            told = {"rule": rules.decide(options.project, options.id, "retired", options.why)}
        elif options.action == "effect":
            told = effect(options.project)
        elif options.action == "subjects":
            told = subjects_without_approval(options.project)
        else:
            told = history(options.project)
    except (OSError, ValueError) as error:  # FormatError, RulesError and LearningError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(told))
    return 0


if __name__ == "__main__":
    sys.exit(main())
