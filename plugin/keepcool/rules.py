"""The rules of a project: what a rule is, how it is proposed and decided, where it holds, and the file that shows it.

KeepCool lets a person choose among pictures and turns repeated rejections into rules. The rules of a project
are the file keepcool/rules.json, and nothing else: every other place that mentions a rule is built from it.
A rule is:

    {"id": "r-001", "text": "One subject per image.", "state": "proposed",
     "scope": {"level": "project"},
     "acts": {"as": "prompt", "prompt": "a single subject", "negative": "two subjects"},
     "defect": "two objects",
     "evidence": [{"round": "potions-02", "item": "red-potion-1"}],
     "origin": "rejects", "created": "2026-01-31T09:00:00Z",
     "history": [{"at": "2026-01-31T09:00:00Z", "state": "proposed", "why": "..."}]}

- "state" is proposed (waiting for a person to decide), active (it holds), rejected (the person said no)
  or retired (it held once, it does not now). Proposed goes to active or rejected; active to retired;
  retired back to active; rejected back to proposed, but only when new evidence is brought.
- "scope" says where it holds: the whole project, a style ({"level": "style", "name": "icons-16"}), a family
  of subjects, or one subject (which may say its family). Wider scopes come first wherever rules are listed.
- "acts" says how it works: "prompt" adds words to the prompt and/or to the negative prompt of the
  generator; "check" runs a command that the project declares in keepcool.json ({"as": "check", "command": name}) or
  one of the checks of KeepCool itself ({"as": "check", "keepcool": name, "with": {...}}, see ownchecks.py); "guidance"
  is advice that only a reader applies.
- "kinds" says which kinds of item the rule holds for: a list of "image", "animation" and "audio" (the types of the items of a round).
  A rule with no "kinds" holds for pictures and animations, as every rule did before sounds, and never for a sound. "genres" ("music",
  "effect", "voice", "ambience") limits a rule that holds for sounds to some of them: it holds for a sound whose genre is known and
  listed, and for no other. "classes" (names the project gives to sorts of sounds: "impact", "ui"; the "class" of a sound, see formats.sound_problems)
  limits it the same way, by the class of the sound, and a sound with no class is not held by a rule that lists classes. Genres and classes together
  are both required. A check of KeepCool on sounds holds for sounds only (see ownchecks.py). applying() and prompt_parts() take
  the kind (and genre, and class) asked for, so that what a rule says about pictures never reaches a sound, and the other way round.
- "defect" is the short name of what the rule prevents, such as "two objects". Two rules about the same
  defect in the same place would say the same thing, so may_propose() refuses to start the second.
- "evidence" lists the rejected items the rule comes from; "origin" says how it was thought of.

Some starter rules are on by default (see defaults()): a project that has no rule with their key is held to them
without having taken them, and takes them (to change their parameters, or switch them off by retiring them) with
accept_starter(). They are checks of KeepCool itself, which only mark, so a project that never heard of them
is not changed by them.

The rules also exist as a Markdown file for people, by default keepcool/rules.md. It is generated: it is
rewritten from the rules whenever they are saved, and a file in that place that was not generated here is
never written over. Fields of a rule that this module does not know are kept as they are.

Standard library only.
"""

from __future__ import annotations

import contextlib
import copy
import os
import re
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import formats, inside, locks

STATES = formats.RULE_STATES
LANGUAGES = formats.LANGUAGES

#: Each state, and the states a rule may go to from it.
STEPS = {
    "proposed": ("active", "rejected"),
    "active": ("retired",),
    "retired": ("active",),
    "rejected": ("proposed",),
}

#: What decide() may replace along with the step. The rest of a rule is its history, which only grows.
CHANGEABLE = ("text", "scope", "acts", "defect", "evidence", "kinds", "genres", "classes")

#: What a rule with no "kinds" holds for.
PICTURES = formats.PICTURE_KINDS

#: Wider scopes first, wherever rules are listed.
_ORDER = {level: place for place, level in enumerate(formats.RULE_LEVELS)}

STARTER_FILE = Path(__file__).with_name("starter_rules.json")

#: The first line of the readable file. A file that starts with one of these was generated here, and may be replaced.
_NOTICES = {
    "en": "> Generated from rules.json. Do not edit by hand: changes are lost the next time the rules change.",
    "it": "> Generato da rules.json. Non modificare a mano: le modifiche si perdono alla prossima variazione delle regole.",
}

_WORDS = {
    "en": {
        "title": "Rules", "none": "No active rules.", "project": "Project", "style": "Styles", "family": "Families", "subject": "Subjects",
        "prompt": "prompt", "negative": "negative prompt", "both": "prompt and negative prompt", "check": 'check "{}"', "guidance": "guidance",
        "from_one": "from 1 rejection", "from_many": "from {} rejections",
        "rejects": "from rejections that were not recorded", "note": "from a note", "guide": "from a guide",
        "starter": "from the starter rules", "history": "from the history of the project",
        "unlisted": "Not listed:", "proposed": ("proposed", "proposed"), "rejected": ("rejected", "rejected"), "retired": ("retired", "retired"),
        "own": 'check "{}" of KeepCool',
        "for": "for {}", "image": "images", "animation": "animations", "audio": "sounds", "genres": "genres {}", "classes": "classes {}",
    },
    "it": {
        "title": "Regole", "none": "Nessuna regola attiva.", "project": "Progetto", "style": "Stili", "family": "Famiglie", "subject": "Soggetti",
        "prompt": "prompt", "negative": "prompt negativo", "both": "prompt e prompt negativo", "check": 'controllo "{}"', "guidance": "indicazione",
        "from_one": "da 1 scarto", "from_many": "da {} scarti",
        "rejects": "da scarti non registrati", "note": "da una nota", "guide": "da una guida",
        "starter": "dalle regole iniziali", "history": "dalla cronologia del progetto",
        "unlisted": "Non elencate:", "proposed": ("proposta", "proposte"), "rejected": ("rifiutata", "rifiutate"), "retired": ("ritirata", "ritirate"),
        "own": 'controllo "{}" di KeepCool',
        "for": "per {}", "image": "immagini", "animation": "animazioni", "audio": "suoni", "genres": "generi {}", "classes": "classi {}",
    },
}


class RulesError(ValueError):
    """The rules cannot be read, changed or written as asked. The message says what to fix."""


def _now() -> str:
    return formats.timestamp()


# Reading and writing


def check_rule(rule: Any) -> "list[str]":
    """Everything wrong with one rule, in words; an empty list if it is fine.

    This is the check that the rules file goes through whenever it is read or written, so a rule
    that passes here is one the file accepts. Every problem is listed, not only the first.
    Fields the check does not know are fine. Two rules with the same id are a problem of the
    file, not of one rule, and are refused when the file is read or saved.
    """
    return formats.rule_problems(rule)


def _project(project: "str | Path") -> Path:
    """The project as a path. A NUL in it cannot be the name of a folder, and the system would answer with a crash."""
    if "\0" in str(project):
        raise RulesError("the path of the project has a NUL character in it.")
    return Path(project)


def _json_path(project: "str | Path") -> Path:
    return _project(project) / "keepcool" / "rules.json"


@contextlib.contextmanager
def _alone(project: "str | Path") -> Iterator[None]:
    """One program at a time reads the rules, changes them and writes them again: otherwise one of two changes is lost.

    The rollback of a failed save happens inside it too, so it can only put back what this program wrote.
    """
    path = inside.place(project, _json_path(project))
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with locks.alone(path):
            yield
    except locks.Busy as error:
        raise RulesError(str(error)) from None


def load(project: "str | Path") -> "list[dict]":
    """The rules of the project, in the order of the file. An empty list if the project has none yet.

    A file that is not a sound rules file raises formats.FormatError.
    """
    path = _json_path(project)
    return formats.read(path, "rules")["rules"] if path.is_file() else []


def save(project: "str | Path", rules: "list[dict]") -> None:
    """Writes rules.json and, next to it or where keepcool.json says, the readable file.

    Everything is checked before anything is written: the rules, the place of the readable file, and
    whether that place holds a file that was not generated here (RulesError). If the readable file
    then cannot be written, rules.json is put back as it was, so the two never disagree.
    The readable file is touched only when its content changes. Fields of rules.json that are not
    the rules, which a person or another tool may have added, stay where they are.

    Only one program writes at a time. A program that reads the rules, changes them and saves them
    again, as add() and decide() do, holds the lock for the whole round, which save() alone cannot.
    """
    with _alone(project):
        _save(project, rules)


def _save(project: "str | Path", rules: "list[dict]") -> None:
    """save() for who holds the lock already."""
    project = _project(project)
    _refuse_malformed(rules)
    config = _config(project)
    target = _readable_path(project, config)
    _refuse_hand_written(target)
    content = readable(rules, _language(config)).encode("utf-8")
    path = inside.place(project, _json_path(project))
    before = path.read_bytes() if path.is_file() else None
    others: dict = {}
    if before is not None:
        with contextlib.suppress(formats.FormatError, OSError):
            others = {name: value for name, value in formats.read(path, "rules").items() if name not in ("format", "version", "rules")}
    formats.write(path, "rules", {**others, "rules": rules})
    try:
        if target.exists() and os.path.samefile(target, path):  # a name that led to nothing before: on Windows RULES~1.JSO is rules.json from the moment it is there
            raise RulesError(f'"folders" in keepcool.json says {target.name!r} for the readable rules: it cannot be rules.json itself.')
        if not target.is_file() or target.read_bytes() != content:
            formats._replace(target, content)
    except BaseException:
        try:
            if before is None:
                path.unlink()
            else:
                formats._replace(path, before)
        except OSError:
            pass  # the first error is the one to report
        raise


def _refuse_malformed(rules: Any) -> None:
    if not isinstance(rules, list):
        raise RulesError(f"the rules must be a list, found {formats._spell(rules)}.")
    problem = formats.rules_problem({"rules": rules})
    if problem:
        raise RulesError(problem + ".")


def _config(project: Path) -> dict:
    path = _project(project) / "keepcool" / "keepcool.json"
    return formats.read(path, "config") if path.is_file() else {}


def _language(config: dict) -> str:
    """The language of the pages of the project, which the readable file speaks too. English if none, or none known."""
    language = config.get("pages", {}).get("language")
    return language if language in LANGUAGES else "en"


def _readable_path(project: Path, config: dict) -> Path:
    """Where the readable file goes: keepcool/rules.md, or "folders": {"rules": ...} of keepcool.json. Always inside the project."""
    root = project.resolve()
    where = config.get("folders", {}).get("rules", "keepcool/rules.md")
    problem = None
    if not isinstance(where, str) or not where.strip():
        problem = "it must be the path of a file"
    elif Path(where).is_absolute() or Path(where).drive or where.startswith(("/", "\\")):
        problem = "it must be a path inside the project, not an absolute one"
    elif ":" in where:
        problem = "it cannot have a colon in it: on Windows that names a stream of another file"
    elif any(part not in (".", "..") and part != part.rstrip(". ") for part in re.split(r"[\\/]", where)):
        problem = "no name in it can end with a dot or a space: Windows drops them, and the file is another one"
    else:
        try:
            target = inside.place(root, root / where).resolve()
        except inside.Outside as error:
            problem = str(error).rstrip(".")
        else:
            if target == root:
                problem = "it must be a file inside the project"
            elif target == _json_path(root).resolve():
                problem = "it cannot be rules.json itself"
            else:
                return target
    raise RulesError(f'"folders" in keepcool.json says {where!r} for the readable rules: {problem}.')


def _refuse_hand_written(target: Path) -> None:
    """Whatever is at target must have been generated here, or not be there at all."""
    if target.is_dir():
        raise RulesError(f"{target}: this is a folder, and the readable rules need a file.")
    if not target.exists():
        return
    longest = max(len(notice.encode("utf-8")) for notice in _NOTICES.values())
    with open(target, "rb") as handle:
        head = handle.read(longest)
    if not any(head.startswith(notice.encode("utf-8")) for notice in _NOTICES.values()):
        raise RulesError(
            f"{target}: this file was not generated from rules.json (it does not start with the notice that says so), "
            f'so it is not written over, and rules.json is not written either. Move it, or give another file under "folders": {{"rules": ...}} in keepcool.json.'
        )


# Proposing and deciding


def add(
    project: "str | Path",
    *,
    text: str,
    scope: dict,
    acts: dict,
    defect: str,
    origin: str,
    evidence: "Iterable[dict]" = (),
    state: str = "proposed",
    kinds: "list[str] | None" = None,
    genres: "list[str] | None" = None,
    classes: "list[str] | None" = None,
) -> dict:
    """Adds a rule with the next id, saves, and returns it. RulesError if it would not pass check_rule().

    kinds, genres and classes say which kinds of item, which genres and which classes of sound the rule holds for; None leaves the field out (pictures and animations).

    Ids go up and are never reused: the next one follows the highest there is, retired rules included,
    which stay in the file. Evidence is kept without repeats, in order. Whether the rule is worth proposing
    at all is may_propose()'s question, not asked here.
    """
    with _alone(project):
        rules = load(project)
        made = _make(rules, text=text, scope=scope, acts=acts, defect=defect, origin=origin, evidence=evidence, state=state, kinds=kinds, genres=genres, classes=classes)
        _save(project, rules + [made])
    return made


def add_all(project: "str | Path", entries: "list[dict]", *, origin: str, why: str, extra: dict) -> "tuple[list[dict], list[dict]]":
    """Adds several active rules in one go: all of them or none. Returns the new ones, and those that were there already.

    A rule is there already if one of the same origin, with the same extra fields, has the same text and scope,
    so that doing it again after a crash adds nothing.
    """
    added: "list[dict]" = []
    already: "list[dict]" = []
    with _alone(project):
        rules = load(project)
        for entry in entries:
            twin = next((rule for rule in rules if rule["origin"] == origin and rule["text"] == entry["text"] and rule["scope"] == entry["scope"] and all(rule.get(name) == value for name, value in extra.items())), None)
            if twin:
                already.append(twin)
            else:
                added.append(_make(rules + added, state="active", why=why, extra=extra, origin=origin, evidence=[], **entry))
        if added:
            _save(project, rules + added)
    return added, already


def _make(rules: "list[dict]", *, state: str, why: "str | None" = None, extra: "dict | None" = None, **fields: Any) -> dict:
    """A new rule, with the next id after those of rules and the history of its birth, checked."""
    now = _now()
    line = {"at": now, "state": state, **({"why": why} if why else {})}
    made: dict = {
        "id": _next_id(rules),
        "text": fields["text"],
        "state": state,
        "scope": copy.deepcopy(fields["scope"]),
        "acts": copy.deepcopy(fields["acts"]),
        "defect": fields["defect"],
        "evidence": _unique(fields["evidence"]),
        "origin": fields["origin"],
        "created": now,
        "history": [line],
        **{name: copy.deepcopy(fields[name]) for name in ("kinds", "genres", "classes") if fields.get(name) is not None},
        **(extra or {}),
    }
    problems = check_rule(made)
    if problems:
        raise RulesError("this rule cannot be added: " + "; ".join(problems) + ".")
    return made


def _next_id(rules: "list[dict]") -> str:
    highest = 0
    for rule in rules:
        found = re.fullmatch(r"r-([0-9]+)", str(rule.get("id")))
        if found and len(found.group(1).lstrip("0")) <= 15:  # a longer one is no id that was made here, and cannot be met by the next
            highest = max(highest, int(found.group(1)))
    return f"r-{highest + 1:03d}"


def _key(entry: Any) -> Any:
    """What makes one piece of evidence the same as another: the round and the item."""
    if isinstance(entry, dict) and isinstance(entry.get("round"), str) and isinstance(entry.get("item"), str):
        return (entry["round"], entry["item"])
    return None


def _unique(evidence: Any) -> "list[Any]":
    """A copy of the evidence without repeats, in order. What is not evidence is kept, for check_rule() to name."""
    try:
        entries = list(evidence)
    except TypeError:
        raise RulesError(f'"evidence" must be a list of {{"round": ..., "item": ...}}, found {formats._spell(evidence)}.') from None
    kept, found = [], set()
    for entry in entries:
        key = _key(entry)
        if key is None or key not in found:
            kept.append(copy.deepcopy(entry))
        found.add(key)
    return kept


def decide(project: "str | Path", identifier: str, state: str, why: "str | None" = None, **changes: Any) -> dict:
    """Moves a rule to a new state, writes a line in its history, saves, and returns the rule.

    The steps are those of STEPS: any other is refused. A rejected rule comes back to proposed only if
    changes brings evidence it did not have. changes may also replace the text, scope, acts, defect, evidence, kinds,
    genres and classes, so that a rule is reworded or widened by the same decision that confirms it. Nothing is
    saved if anything is refused. What is added to the evidence of a rejected rule goes after what it had, so that
    what was said no to is remembered.
    """
    if not isinstance(state, str) or state not in STATES:
        raise RulesError(f"{formats._show(state)} is not a state of a rule: the states are {', '.join(STATES)}.")
    unknown = [name for name in changes if name not in CHANGEABLE]
    if unknown:
        raise RulesError(f"{', '.join(unknown)} cannot be changed here: only {', '.join(CHANGEABLE)} can.")
    if why is not None and not formats._has_text(why):
        raise RulesError('"why" must be a text with something in it.')
    with _alone(project):
        rules = load(project)
        position = next((place for place, rule in enumerate(rules) if rule["id"] == identifier), None)
        if position is None and isinstance(identifier, str) and identifier.startswith("starter-"):
            raise RulesError(
                f"{identifier} is a starter rule that is on by default, and is not a rule of the project yet, so there is nothing to decide on. "
                f"Take it first (setup accept --rule {identifier[len('starter-'):]}), then decide on the rule it becomes: retire it to switch it off."
            )
        if position is None:
            raise RulesError(f"there is no rule {formats._show(identifier)}. The rules are: {', '.join(rule['id'] for rule in rules) or 'none'}.")
        before = rules[position]
        if state not in STEPS[before["state"]]:
            raise RulesError(
                f"rule {identifier} is {before['state']} and cannot go to {state}. "
                f"From {before['state']} it can go to: {', '.join(STEPS[before['state']])}."
            )
        after = copy.deepcopy(before)
        for name, value in changes.items():
            after[name] = _unique(value) if name == "evidence" else copy.deepcopy(value)
            if name == "evidence" and (before["state"], state) == ("rejected", "proposed"):
                after[name] = _unique([*before.get("evidence", []), *after[name]])
        problems = check_rule(after)
        if problems:
            raise RulesError(f"rule {identifier} would not be sound: " + "; ".join(problems) + ".")
        if (before["state"], state) == ("rejected", "proposed"):
            known = {_key(entry) for entry in before.get("evidence", [])}
            if all(_key(entry) in known for entry in after.get("evidence", [])):
                raise RulesError(
                    f"rule {identifier} was rejected: it can be proposed again only with evidence it did not have. "
                    f"Pass evidence with at least one rejection that is not among its own."
                )
        after["state"] = state
        after["history"] = [*after["history"], {"at": _now(), "state": state, **({"why": why} if why else {})}]
        rules[position] = after
        _save(project, rules)
    return after


def _normal(defect: str) -> str:
    return defect.strip().casefold()


def _same_scope(one: dict, other: dict) -> bool:
    """The same place. A subject that does not say its family is taken for the one of that name in any family."""
    if one["level"] != other["level"]:
        return False
    if one["level"] == "project":
        return True
    if one["name"] != other["name"]:
        return False
    return one["level"] != "subject" or not one.get("family") or not other.get("family") or one["family"] == other["family"]


def _covers(wide: dict, narrow: dict) -> bool:
    """Whether a rule of scope wide holds wherever one of scope narrow would: the same place, the project, or the family of a subject."""
    if wide["level"] == "project" or _same_scope(wide, narrow):
        return True
    return wide["level"] == "family" and narrow["level"] == "subject" and narrow.get("family") == wide["name"]


def _covers_sounds(rule: dict, genres: "Iterable[str | None] | None", classes: "Iterable[str | None] | None") -> bool:
    """Whether a rule holds for every sound that a new rule would hold for, as far as genres and classes go.

    A rule that lists none of a field covers any sound; one that lists some covers the new rule only if the new one is limited to some of those
    (None among them stands for a sound whose genre or class is not known, which no list covers) and not if it is for every sound (None itself).
    """
    for name, wanted in (("genres", genres), ("classes", classes)):
        listed = rule.get(name)
        if listed and (wanted is None or any(each is None or each not in listed for each in wanted)):
            return False
    return True


def may_propose(
    rules: "list[dict]",
    defect: str,
    scope: dict,
    evidence: "Iterable[dict]",
    kinds: "Iterable[str] | None" = None,
    genres: "Iterable[str | None] | None" = None,
    classes: "Iterable[str | None] | None" = None,
) -> bool:
    """Whether a new rule about this defect, here, with this evidence, would say something new.

    False if an active rule has the same defect and the same scope or a wider one (the project is wider
    than a style, a family or a subject; a family is wider than its subjects); if a proposed rule has the
    same defect and scope, which is already waiting; or if a rejected one with the same defect and scope has
    seen all this evidence already, so the person has said no to it. Retired rules never stand in the way.
    Defects are compared ignoring case and the spaces around them. Only rules for the same kinds of item stand in the way: what is said about
    sounds does not say anything about pictures (kinds None is pictures and animations, as a rule with no "kinds" is). Among sounds, a rule stands in the
    way only if it holds for all the sounds the new one would: genres and classes are those of the new rule (None: for every sound) or of the sounds it
    comes from, and a rule limited to the class "impact" does not stand in the way of one for "ui" (see _covers_sounds()).
    """
    problems = formats.scope_problems(scope)
    if problems:
        raise RulesError("; ".join(problems) + ".")
    try:
        entries = list(evidence)
    except TypeError:
        raise RulesError(f'"evidence" must be a list of {{"round": ..., "item": ...}}, found {formats._spell(evidence)}.') from None
    if any(_key(entry) is None for entry in entries):
        raise RulesError('every piece of "evidence" must be {"round": ..., "item": ...}, both texts.')
    wanted, brought = _normal(defect), {_key(entry) for entry in entries}
    same_kinds = frozenset(kinds or PICTURES)
    for rule in rules:
        if _normal(rule["defect"]) != wanted or frozenset(rule.get("kinds") or PICTURES) != same_kinds or not _covers_sounds(rule, genres, classes):
            continue
        if rule["state"] == "active" and _covers(rule["scope"], scope):
            return False
        if rule["state"] == "proposed" and _same_scope(rule["scope"], scope):
            return False
        if rule["state"] == "rejected" and _same_scope(rule["scope"], scope) and brought <= {_key(entry) for entry in rule.get("evidence", [])}:
            return False
    return True


# Where rules hold


def applying(
    rules: "list[dict]",
    *,
    style: "str | None" = None,
    family: "str | None" = None,
    subject: "str | None" = None,
    drawn_by_code: bool = False,
    kind: "str | None" = None,
    genre: "str | None" = None,
    any_genre: bool = False,
    sound_class: "str | None" = None,
) -> "list[dict]":
    """The active rules that hold for a style, a family and a subject, and for a kind of item (and a genre and a class of sound), widest first.

    kind is "image", "animation" or "audio", as an item of a round says; None is a picture of any kind, which is what every caller that
    draws pictures asks for, so that a rule about sounds never reaches them. genre and sound_class are the genre and the class of the sound, None if
    it has none or it is not known; any_genre asks for the rules of every genre and class of sound (to show what holds for sounds in general). See holds_for().

    The rules of the whole project always hold. A rule of a style, a family or a subject holds when the
    name matches; a rule of a subject that names its family holds unless family says another. Within a level
    the order of rules is kept. Rules that act on the prompt do not hold for what is drawn by code, which has
    no prompt; checks and guidance still do.
    """
    holding = []
    for rule in rules:
        if rule["state"] != "active" or (drawn_by_code and rule["acts"]["as"] == "prompt") or not holds_for(rule, kind, genre, any_genre, sound_class):
            continue
        scope = rule["scope"]
        level, name = scope["level"], scope.get("name")
        if level == "project" or (level == "style" and name == style) or (level == "family" and name == family):
            holding.append(rule)
        elif level == "subject" and name == subject and (not scope.get("family") or family is None or scope["family"] == family):
            holding.append(rule)
    return sorted(holding, key=lambda rule: _ORDER[rule["scope"]["level"]])  # sorted() is stable


def holds_for(rule: dict, kind: "str | None" = None, genre: "str | None" = None, any_genre: bool = False, sound_class: "str | None" = None) -> bool:
    """Whether a rule holds for this kind of item and, if it is a sound, this genre and this class. Only the kind, the genre and the class are looked at.

    A rule with no "kinds" holds for images and animations. kind None is a picture of any kind: the rule holds if it holds for one of them.
    A rule that lists genres holds for a sound of one of them, and for no sound of an unknown genre (genre None), unless any_genre. A rule that lists
    classes holds for a sound of one of them, and for no sound without a class, unless any_genre. A rule that lists both needs both to fit.
    """
    kinds = rule.get("kinds") or PICTURES
    if kind is None:
        return any(each in PICTURES for each in kinds)
    if kind not in kinds:
        return False
    if kind != "audio" or any_genre:
        return True
    genres, classes = rule.get("genres"), rule.get("classes")
    return not (genres and genre not in genres) and not (classes and sound_class not in classes)


def item_genre(item: dict) -> "str | None":
    """The genre of the sound of an item of a round (item["sound"]["genre"]), or None if it does not say or says a genre that is not known."""
    sound = item.get("sound") if isinstance(item, dict) else None
    genre = sound.get("genre") if isinstance(sound, dict) else None
    return genre if isinstance(genre, str) and genre in formats.RULE_GENRES else None


def item_class(item: dict) -> "str | None":
    """The class of the sound of an item of a round (item["sound"]["class"]), or None if it does not say or says something that is not a class name."""
    sound = item.get("sound") if isinstance(item, dict) else None
    named = sound.get("class") if isinstance(sound, dict) else None
    return named if isinstance(named, str) and formats.class_problem(named) is None else None


def prompt_parts(rules: "list[dict]", kind: "str | None" = None, genre: "str | None" = None, sound_class: "str | None" = None) -> "tuple[list[str], list[str]]":
    """What the rules that act on the prompt add to it and to the negative prompt, without repeats, in order.

    Meant for the answer of applying(); the state of a rule is not looked at here, but the kind (and genre and class) is, as in applying(): without
    one, only what the rules of pictures say is taken, so that what is said about sounds is never added to the prompt of a picture, and
    asking for "audio" takes only what is said about sounds.
    """
    added: "tuple[list[str], list[str]]" = ([], [])
    for rule in rules:
        if rule["acts"]["as"] != "prompt" or not holds_for(rule, kind, genre, sound_class=sound_class):
            continue
        for words, name in zip(added, ("prompt", "negative")):
            piece = rule["acts"].get(name, "").strip()
            if piece and piece not in words:
                words.append(piece)
    return added


# The readable file


def _escaped(text: Any) -> str:
    """Text for one line of Markdown, with nothing in it that Markdown would take for syntax."""
    return re.sub(r"([\\`*_\[\]<>|#&~])", r"\\\1", " ".join(str(text).split()))


def readable(rules: "list[dict]", language: str) -> str:
    """The active rules as Markdown, in Italian ("it") or English ("en"). The same rules give the same text.

    It starts with the notice that the file is generated. The active rules follow, grouped by where they
    hold (project, styles, families, subjects), each with its text, how it acts and how many rejections it
    comes from. Proposed, rejected and retired rules are not listed, only counted on the last line.
    """
    if language not in LANGUAGES:
        raise RulesError(f"{formats._show(language)} is not a language of the rules: they come in {', '.join(LANGUAGES)}.")
    _refuse_malformed(rules)
    words = _WORDS[language]
    active = [rule for rule in rules if rule["state"] == "active"]
    blocks = [_NOTICES[language], f"# {words['title']}"]
    if not active:
        blocks.append(words["none"])
    groups: "dict[str, dict[Any, list[dict]]]" = {level: {} for level in formats.RULE_LEVELS}
    for rule in active:
        scope = rule["scope"]
        place = (scope.get("name", ""), scope.get("family", "")) if scope["level"] == "subject" else scope.get("name", "")
        groups[scope["level"]].setdefault(place, []).append(rule)
    for level in formats.RULE_LEVELS:
        if not groups[level]:
            continue
        blocks.append(f"## {words[level]}")
        for place in sorted(groups[level], key=lambda place: (str(place).casefold(), str(place))):
            if level != "project":
                name, family = place if level == "subject" else (place, "")
                blocks.append(f"### {_escaped(name)}" + (f" ({_escaped(family)})" if family else ""))
            blocks.append("\n".join(f"- **{_escaped(rule['text'])}** ({_how(rule, words)}; {_where(rule, words)}{_for(rule, words)})" for rule in groups[level][place]))
    counts = [
        f"{number} {words[state][0 if number == 1 else 1]}"
        for state in ("proposed", "rejected", "retired")
        if (number := sum(rule["state"] == state for rule in rules))
    ]
    if counts:
        blocks.append(f"{words['unlisted']} {', '.join(counts)}.")
    return "\n\n".join(blocks) + "\n"


def _how(rule: dict, words: dict) -> str:
    acts = rule["acts"]
    if acts["as"] == "check":
        return words["own"].format(_escaped(acts["keepcool"])) if "keepcool" in acts else words["check"].format(_escaped(acts["command"]))
    if acts["as"] == "guidance":
        return words["guidance"]
    both = formats._has_text(acts.get("prompt")) and formats._has_text(acts.get("negative"))
    return words["both"] if both else words["prompt" if formats._has_text(acts.get("prompt")) else "negative"]


def _for(rule: dict, words: dict) -> str:
    """"; for sounds, genres effect, voice": what the rule holds for, when it is not the pictures and animations that a rule holds for by default."""
    if not rule.get("kinds"):
        return ""
    said = f"; {words['for'].format(', '.join(words[kind] for kind in rule['kinds']))}"
    said += f", {words['genres'].format(', '.join(rule['genres']))}" if rule.get("genres") else ""
    return said + (f", {words['classes'].format(', '.join(rule['classes']))}" if rule.get("classes") else "")


def _where(rule: dict, words: dict) -> str:
    """How many rejections the rule comes from or, if none are recorded, how it came about."""
    number = len(rule.get("evidence", []))
    return words["from_one"] if number == 1 else words["from_many"].format(number) if number else words[rule["origin"]]


# The starter rules


def _starter_file() -> dict:
    return formats.read(STARTER_FILE, "starter")


def _checked_language(language: str) -> str:
    if language not in LANGUAGES:
        raise RulesError(f"{formats._show(language)} is not a language of the starter rules: they come in {', '.join(LANGUAGES)}.")
    return language


def starter(language: str) -> "list[dict]":
    """The starter rules in a language ("en" or "it"): general rules for people who draw sprites and icons.

    Each is ready to go into add(), apart from its id, state and dates: text, scope, acts, defect, evidence,
    origin "starter", "starter", the key that names it in the starter file, "default": whether it is on by default, and "kinds", "genres" and "classes" if the entry says them. The words that go into
    prompts are English in both languages, as the generators read them.
    """
    language = _checked_language(language)
    return [
        {
            "text": entry["text"][language],
            "scope": copy.deepcopy(entry.get("scope", {"level": "project"})),
            "acts": copy.deepcopy(entry["acts"]),
            "defect": entry["defect"][language],
            "evidence": [],
            "origin": "starter",
            "starter": entry["key"],
            "default": entry.get("default", False),
            **{name: list(entry[name]) for name in ("kinds", "genres", "classes") if name in entry},
        }
        for entry in _starter_file()["rules"]
    ]


def defaults(project: "str | Path", rules: "list[dict] | None" = None) -> "list[dict]":
    """The starter rules that are on by default for this project: those whose key no rule of the project has.

    A rule that has the key, in any state (retired and rejected too), is the project's decision, and these leave it alone: this is how
    a project switches one off or changes its parameters. What is returned are active rules of the project's scope,
    in the language of the project, each with the id "starter-<key>" (no rule of the file has an id like that), "starter" and "default": True.
    They are not in rules.json and are never written there by this module, except when the project takes one with accept_starter().
    rules are the rules of the project, if the caller has read them already.
    """
    project = _project(project)
    taken = {rule.get("starter") for rule in (load(project) if rules is None else rules) if isinstance(rule.get("starter"), str)}
    return [
        {
            "id": f"starter-{entry['starter']}",
            "text": entry["text"],
            "state": "active",
            "scope": entry["scope"],
            "acts": entry["acts"],
            "defect": entry["defect"],
            "evidence": [],
            "origin": "starter",
            "starter": entry["starter"],
            "default": True,
            **{name: entry[name] for name in ("kinds", "genres", "classes") if name in entry},
        }
        for entry in starter(_language(_config(project)))
        if entry["default"] and entry["starter"] not in taken
    ]


def with_defaults(project: "str | Path") -> "list[dict]":
    """The rules of the project followed by the starter rules that are on by default for it (defaults()). For reading only: never save this."""
    found = load(project)
    return found + defaults(project, found)


def accept_starter(project: "str | Path", keys: "Iterable[str]") -> "list[dict]":
    """Adds the starter rules with these keys as active rules, in the language of the project, and returns the new ones.

    A rule is added once: a key that is repeated, or that the project has taken before (even if that rule is
    retired now), is ignored. A starter rule that is on by default is not taken until it is here, so this is how a project
    that wants to change its parameters, or to switch it off, gets a rule of its own to change or retire (decide()). A key that is not in the starter file refuses the whole call, and nothing is added.
    """
    known = {rule["starter"]: rule for rule in starter(_language(_config(Path(project))))}
    try:
        chosen = list(keys)
    except TypeError:
        raise RulesError(f"the keys must be a list of starter rules, found {formats._spell(keys)}.") from None
    for key in chosen:
        if not isinstance(key, str) or key not in known:
            raise RulesError(f"{formats._show(key)} is not a starter rule. The keys are: {', '.join(known)}.")
    with _alone(project):
        rules = load(project)
        taken = {rule.get("starter") for rule in rules if isinstance(rule.get("starter"), str)}
        added: "list[dict]" = []
        for key in dict.fromkeys(chosen):
            if key in taken:
                continue
            template = known[key]
            fields = {name: template[name] for name in ("text", "scope", "acts", "defect", "evidence", "origin", "kinds", "genres", "classes") if name in template}
            added.append(_make(rules + added, state="active", why="a starter rule, accepted", extra={"starter": key}, **fields))
        if added:
            _save(project, rules + added)
    return added
