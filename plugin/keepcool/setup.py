"""Setting up a project and this machine for KeepCool, and cleaning away the rounds that are done with.

A project that uses KeepCool has a folder, keepcool/, with its settings (keepcool.json), its rules (rules.json) and a
.gitignore that keeps the rounds and the folders of generation out of git: a round is a copy of the pictures that were judged,
and the votes, which are in git, are what lasts. create() makes only what is needed, so that a project that is set up twice is not changed,
and adds the project to the list of projects in config.json, in the .keepcool folder of the user.

The rounds pile up, so weight() says what each one takes and which can go: a round is cleanable when it was voted
more than 30 days ago, no page of it is open, what was approved in it is in the registry, and no later round that corrects
it is waiting for its own vote.
Nothing is deleted unless clean() is asked for those very rounds by name. Because that deletes files, it checks every
name before it touches anything, deletes nothing if one name is wrong, and never follows a link or a Windows junction.
The rounds are first moved into a hidden folder, ".aside-<random>", which weight() does not list and from which they go
back if one of them cannot be moved. When all are there, that folder is renamed to ".cleaning-<random>", in one step, and
only then deleted: so a round that is half deleted is never seen as a round, and one that could not go back, or that a
stopped clean() left aside, is put back by the next clean(). What could not be deleted is tried again by the next one.
Only one clean() of a project is at work at a time.

The starter rules are the general rules that rules.py offers to a new project: starter() lists them, accept() takes
the ones a person chose.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import approvals, formats, inside, locks, pages, rounds, rules
from .trust import default_home

#: A round is cleanable when it was voted more than this many days ago.
DAYS = 30

#: The lines that keep the rounds, the folders of the pages of proposals and the folders of generation (a plan, the state of its run
#: and the pictures it fetched) out of git, each with the other ways of writing the same thing. The file of a proposal
#: (proposals/<id>.json) is not ignored: it is part of the history of the rules.
_IGNORED = (
    ("rounds/", ("rounds/", "/rounds/", "rounds", "/rounds")),
    ("proposals/*/", ("proposals/*/", "/proposals/*/", "proposals/*", "/proposals/*")),
    ("generated/", ("generated/", "/generated/", "generated", "/generated")),
)

#: A page file says "open" until the person answers and "sent" until the answers are collected: both keep their round.
_LIVE_PAGES = ("open", "sent")


class SetupError(ValueError):
    """Something cannot be done as asked. The message says what, and what to do."""


# The project and the machine


def create(project: "str | Path", *, language: "str | None" = None, home: "str | Path | None" = None) -> dict:
    """Sets up a project and this machine. Says what was made and what was there already.

    The project's keepcool folder gets keepcool.json (generation and pixel art off, the language of the pages, three
    rounds without approval), rules.json (no rules yet) and .gitignore with a line for rounds/, one for the folders of the pages of proposals and one for generated/. Anything that is there is
    kept as it is: a line already in .gitignore is not added again, and a keepcool.json that exists is not rewritten
    (if it speaks another language than the one asked, a note says so). The language is "en" or "it", "en" if none.
    Then the project is added to the list in config.json of the .keepcool folder of the user (home), once.

    Before anything is written, everything that is there is read, so that a file that cannot be read, or a readable rules
    file that was not generated here, stops the whole thing with nothing written (formats.FormatError, rules.RulesError).
    The result is {"project", "made", "already", "notes"}, where made and already list files by name.
    """
    root = _project(project)
    home = Path(home) if home is not None else default_home()
    if language is not None and language not in formats.LANGUAGES:
        raise SetupError(f"{formats._show(language)} is not a language of KeepCool: the languages are {', '.join(formats.LANGUAGES)}.")
    folder = root / "keepcool"
    names = {"config": folder / "keepcool.json", "rules": folder / "rules.json", "ignore": folder / ".gitignore"}
    for path in (folder, *names.values()):
        inside.place(root, path)
        if path.exists() and path.is_dir() != (path is folder):
            raise SetupError(f"{path}: this is not {'a folder' if path is folder else 'a file'}, and KeepCool needs {'a folder' if path is folder else 'a file'} here.")
    _read_machine(home)  # one that cannot be read stops the setup before the project is touched

    made: "list[str]" = []
    already: "list[str]" = []
    notes: "list[str]" = []
    new_folder = not folder.exists()
    folder.mkdir(exist_ok=True)
    try:
        # Two setups of one project at once would read and replace the same files, so one at a time.
        with locks.alone(names["config"]):
            _set_up_project(root, names, language, made, already, notes)
    except BaseException:
        if new_folder:
            try:
                folder.rmdir()  # still empty if nothing was written: then nothing was made
            except OSError:
                pass
        raise
    (made if _register(root, home) else already).append("machine config: this project is listed")
    return {"project": str(root), "made": made, "already": already, "notes": notes}


def _set_up_project(root: Path, names: "dict[str, Path]", language: "str | None", made: "list[str]", already: "list[str]", notes: "list[str]") -> None:
    """What create() does inside the project, with the lock held: read everything, then write what is missing."""
    config = formats.read(names["config"], "config") if names["config"].is_file() else None
    wanted = {"pages": {"language": language or "en"}, "rounds_without_approval": 3}
    if names["rules"].is_file():
        rules.load(root)
    else:
        rules._refuse_hand_written(rules._readable_path(root, config or wanted))
    _read_text(names["ignore"])  # all is read before anything is written, so that a file that is not sound stops it with nothing changed

    def record(label: str, was_there: bool) -> None:
        (already if was_there else made).append(label)

    if config is None:
        try:
            formats.create(names["config"], "config", wanted)
            record("keepcool/keepcool.json", False)
        except formats.AlreadyThere:  # somebody made it a moment ago
            record("keepcool/keepcool.json", True)
    else:
        record("keepcool/keepcool.json", True)
        found = config.get("pages", {}).get("language") if isinstance(config.get("pages"), dict) else None
        if language is not None and found != language:
            notes.append(f'keepcool/keepcool.json says the language of the pages is {formats._show(found)}, not "{language}": it was left as it is.')
    if names["rules"].is_file():
        record("keepcool/rules.json", True)
    else:
        rules.save(root, [])
        record("keepcool/rules.json", False)
    record("keepcool/.gitignore", not _add_ignore(root, names["ignore"]))


def _project(project: "str | Path") -> Path:
    path = Path(project).resolve()
    if not path.is_dir():
        raise SetupError(f"{path}: the project must be a folder that exists.")
    return path


def _read_text(path: Path) -> "str | None":
    """The text of a file, None if it is not there. Exactly as it is: line ends are kept."""
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        raise SetupError(f"{path}: this file is not UTF-8 text, so a line cannot be added to it.") from None


def _add_ignore(root: Path, path: Path) -> bool:
    """Adds the lines that keep the rounds, the pages of proposals and the folders of generation out of git, unless the file has them. True if any was added."""
    text = _read_text(path) or ""
    present = {line.strip() for line in text.splitlines()}
    missing = [line for line, forms in _IGNORED if not present.intersection(forms)]
    if not missing:
        return False
    end = "\r\n" if "\r\n" in text else "\n"
    gap = "" if not text or text.endswith("\n") else end
    inside.write(root, path, (text + gap + "".join(line + end for line in missing)).encode("utf-8"))
    return True


def _read_machine(home: Path) -> "dict | None":
    try:
        return formats.read(home / "config.json", "machine")
    except FileNotFoundError:
        return None


def _same_place(one: Any, other: "str | Path") -> bool:
    return isinstance(one, str) and os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def _register(project: Path, home: Path) -> bool:
    """Puts the project in the list of this machine, once, whatever else is there. True if it was added."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    with locks.alone(path):  # read, add and write again: two setups at once must not lose each other's project
        document = _read_machine(home) or {}
        projects = list(document.get("projects", []))
        if any(_same_place(entry.get("path"), project) for entry in projects):
            return False
        formats.write(path, "machine", {**document, "projects": [*projects, {"path": str(project), "models": []}]})
        return True


# The weight of the rounds


def weight(project: "str | Path", *, days: float = DAYS, home: "str | Path | None" = None, now: "datetime | None" = None) -> "list[dict]":
    """What each round of the project takes, and whether it can be cleaned away. Nothing is changed.

    A round is a folder of keepcool/rounds: links, hidden folders and files are not rounds. For each one, in the order of
    the names: "name", "bytes" and "files" (what is in it; a link is not followed), "kind" and "created" (from round.json,
    None if it cannot be read), "voted" and "voted_at" (from the votes file of the same name: it must be a sound one for
    this round; if it says no "sent" time, the time of the file counts), "open" (a page of this round in the pages folder
    of home is still "open" or "sent") and "cleanable", with "why_not" saying why it is not.

    Cleanable: round.json can be read; voted more than days days before now; no page of it open; everything approved in it
    is in the registry, which keeps its pictures; and no other round that corrects it and has not been voted itself. What
    cannot be read keeps the round as well: a page file, which may be of any round, the registry, or a round that has not
    been voted, which might correct this one.
    """
    if isinstance(days, bool) or not isinstance(days, (int, float)) or math.isnan(days) or days < 0:
        raise SetupError(f"days must be a number that is not negative, found {formats._show(days)}.")
    root = _project(project)
    home = Path(home) if home is not None else default_home()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise SetupError("now must be a time that knows its offset from UTC.")
    try:
        folder = inside.place(root, root / "keepcool" / "rounds")
    except inside.Outside:
        return []
    if not folder.is_dir():
        return []
    live, unreadable = _live_rounds(home, root)
    stored = _stored(root)
    found = []
    for name in sorted(entry.name for entry in _scan(folder) if not entry.name.startswith(".") and _is_round_folder(entry)):
        place = folder / name
        size, files = _measure(place)
        found.append({"name": name, "bytes": size, "files": files, **_what_it_is(place, name), **_votes(root, name), "open": os.path.normcase(os.path.realpath(place)) in live})
    for entry in found:  # all are weighed before any is trimmed: each one looks at the others
        reasons = _why_not(entry, [other for other in found if other is not entry], days, now) + _not_stored(entry, stored)
        if unreadable:
            reasons.append(f"{', '.join(unreadable)} in the folder of the pages cannot be read, so it may be the page of this round: move it away if it is not a page that is waiting")
        entry["why_not"] = "; ".join(reasons) or None
        entry["cleanable"] = entry["why_not"] is None
    return [{name: entry[name] for name in ("name", "bytes", "files", "kind", "created", "voted", "voted_at", "open", "cleanable", "why_not")} for entry in found]


def _scan(folder: Path) -> "list[os.DirEntry[str]]":
    try:
        with os.scandir(folder) as scanner:
            return list(scanner)
    except OSError:
        return []


def _is_round_folder(entry: "os.DirEntry[str]") -> bool:
    return not inside.is_link(entry.path) and entry.is_dir(follow_symlinks=False)


def _measure(folder: Path) -> "tuple[int, int]":
    """The bytes and the number of files under a folder. A link counts for nothing and is not entered."""
    size = files = 0
    pending = [folder]
    while pending:
        for entry in _scan(pending.pop()):
            if inside.is_link(entry.path):
                continue
            if entry.is_dir(follow_symlinks=False):
                pending.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                try:
                    size += entry.stat(follow_symlinks=False).st_size
                    files += 1
                except OSError:
                    pass
    return size, files


def _what_it_is(place: Path, name: str) -> dict:
    """What round.json says of the round; if it cannot say, why not."""
    try:
        document = rounds.read(place)
        if document["round"] != name:
            raise formats.FormatError(f'it says it is the round "{document["round"]}"')
    except (OSError, formats.FormatError):
        return {"kind": None, "created": None, "readable": False, "corrects": None}
    return {"kind": document["kind"], "created": document["created"], "readable": True, "corrects": document.get("corrects")}


def _votes(project: Path, name: str) -> dict:
    """Whether the round was voted, and when, from keepcool/votes/<name>.json."""
    path = project / "keepcool" / "votes" / f"{name}.json"
    try:
        document = formats.read(path, "votes")
        if document["round"] != name:
            raise formats.FormatError("this is the votes of another round")
        when = document.get("sent") or formats.timestamp(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))
    except (OSError, formats.FormatError, ValueError, OverflowError):
        return {"voted": False, "voted_at": None, "approved": []}
    return {"voted": True, "voted_at": when, "approved": [item.get("id") for item in document["items"] if item.get("approved") is True]}


def _live_rounds(home: Path, project: Path) -> "tuple[set[str], list[str]]":
    """The folders of the rounds of this project that a page of the user, still open, is waiting on; and the names of the
    page files that cannot be read, any of which may be such a page."""
    live, unreadable = set(), []
    for path in sorted((home / "pages").glob("*.json")):
        try:
            page = formats.read(path, "page")
        except (OSError, formats.FormatError):
            if path.is_file():  # not a folder, and not gone meanwhile
                unreadable.append(path.name)
            continue
        if page["state"] in _LIVE_PAGES and _same_place(page["project"], project):
            live.add(os.path.normcase(os.path.realpath(Path(page["answers"]).parent)))
    return live, unreadable


def _stored(project: Path) -> "set[tuple[str, str]] | None":
    """The items whose pictures the registry keeps, each as its round and its id. None if the registry cannot be read."""
    try:
        return {pair for entry in approvals._load(project)["approved"] for pair in approvals.members_of(entry)}  # every sound of a series is kept
    except (OSError, formats.FormatError):
        return None


def _not_stored(entry: dict, stored: "set[tuple[str, str]] | None") -> "list[str]":
    """What was approved in a round and is nowhere else: with the round, its pictures would be lost."""
    if not entry["approved"]:
        return []
    if stored is None:
        return ["keepcool/registry.json cannot be read, so it is not known whether what was approved in it is kept"]
    left = sum((entry["name"], identifier) not in stored for identifier in entry["approved"])
    return [f"{left} approved in it {'is' if left == 1 else 'are'} not in the registry yet (python kc.py approve store --round {entry['name']})"] if left else []


def _why_not(entry: dict, others: "list[dict]", days: float, now: datetime) -> "list[str]":
    """Why a round must stay; empty if its votes, its page and the other rounds let it go."""
    reasons = []
    if not entry["readable"]:
        reasons.append("its round.json cannot be read, so it is not known what this folder is")
    if not entry["voted"]:
        reasons.append("it has not been voted")
    else:
        voted = datetime.strptime(entry["voted_at"], formats.TIMESTAMP).replace(tzinfo=timezone.utc)
        if not now - voted > timedelta(days=days):
            reasons.append(f"it was voted less than {days:g} days ago")
    if entry["open"]:
        reasons.append("its page is still open")
    for other in others:
        if other["voted"]:
            continue
        if other["corrects"] == entry["name"]:
            reasons.append(f"{other['name']} corrects it and has not been voted yet")
        elif not other["readable"]:
            reasons.append(f"{other['name']} cannot be read and has not been voted, so it may correct this round")
    return reasons


# Cleaning


def clean(project: "str | Path", names: "list[str]", *, days: float = DAYS, home: "str | Path | None" = None, now: "datetime | None" = None) -> dict:
    """Deletes exactly these rounds, each only if it is cleanable now. Returns {"cleaned", "leftovers", "put_back", "not_put_back", "bytes"}.

    If a name is not a round, or one round cannot go, SetupError says which and why, and nothing is deleted. The rounds
    are moved aside before they are deleted, and if one cannot be moved those that were are put back. What could not be
    deleted after that stays hidden under a ".cleaning-" name, is counted in "leftovers", and is tried again by the next
    call, which also removes the leftovers of earlier ones, whatever the names are (they may be empty), and puts back the
    rounds that were left aside and never condemned. What cannot be put back is counted in "leftovers" too: "put_back" names the rounds that were put back,
    and "not_put_back" those that could not be (a round of the same name is there already, or a program holds the files).
    """
    if not isinstance(names, (list, tuple)):
        raise SetupError(f"the rounds to clean must be a list of names, found {formats._spell(names)}.")
    for name in names:
        if not isinstance(name, str):
            raise SetupError(f"{formats._show(name)} is not the name of a round: a name is a text.")
    asked = list(dict.fromkeys(names))
    root = _project(project)
    try:
        folder = inside.place(root, root / "keepcool" / "rounds")
    except inside.Outside as error:
        raise SetupError(f"nothing was deleted: {error}") from None
    if not folder.is_dir():
        return _clean_alone(root, folder, asked, days, home, now)  # there is nothing to clean, nor to lock
    with locks.alone(folder):
        return _clean_alone(root, folder, asked, days, home, now)


def _clean_alone(root: Path, folder: Path, asked: "list[str]", days: float, home: "str | Path | None", now: "datetime | None") -> dict:
    """clean() for who holds the lock of the rounds."""
    aside = [Path(entry.path) for entry in _scan(folder) if entry.name.startswith(".aside-") and _is_round_folder(entry)]
    restored: "list[str]" = []
    stuck: "list[str]" = []
    leftovers = 0
    for place in aside:
        there = [entry.name for entry in _scan(place)]
        left = _put_back(place)
        leftovers += bool(left)
        stuck += left
        restored += [name for name in there if name not in left]
    found = {entry["name"]: entry for entry in weight(root, days=days, home=home, now=now)}
    unknown = [name for name in asked if name not in found]
    if unknown:
        raise SetupError(f"nothing was deleted: {', '.join(formats._show(name) for name in unknown)} is not a round of this project. The rounds are: {', '.join(found) or 'none'}.")
    kept = [f"{name}: {found[name]['why_not']}" for name in asked if not found[name]["cleanable"]]
    if kept:
        raise SetupError("nothing was deleted. " + "; ".join(kept) + ".")
    leftovers += _sweep(folder)
    if asked:
        leftovers += bool(_remove_tree(_put_aside(folder, asked)))
    return {"cleaned": [{key: found[name][key] for key in ("name", "bytes", "files")} for name in asked], "leftovers": leftovers, "put_back": sorted(restored), "not_put_back": sorted(stuck), "bytes": sum(found[name]["bytes"] for name in asked)}


def set_aside(project: "str | Path") -> "list[str]":
    """The names of the rounds that an interrupted clean() left aside: weight() does not list them, and the next clean() puts them back."""
    root = _project(project)
    try:
        folder = inside.place(root, root / "keepcool" / "rounds")
    except inside.Outside:
        return []
    if not folder.is_dir():
        return []
    return sorted(one.name for entry in _scan(folder) if entry.name.startswith(".aside-") and _is_round_folder(entry) for one in _scan(Path(entry.path)) if _is_round_folder(one))


def _put_aside(folder: Path, names: "list[str]") -> Path:
    """Moves the rounds into a hidden folder, all or none, and gives that folder the name of what is to be deleted."""
    mark = secrets.token_hex(4)
    aside, condemned = folder / f".aside-{mark}", folder / f".cleaning-{mark}"
    what = "the rounds"
    try:
        os.mkdir(aside)
        for name in names:
            what = f"the round {name}"
            os.rename(folder / name, aside / name)
        what = "the rounds"
        os.rename(aside, condemned)
    except OSError as error:
        stuck = _put_back(aside)
        left = f" {', '.join(stuck)} could not be put back: the next clean tries again." if stuck else ""
        raise SetupError(f"nothing was deleted: {what} could not be set aside ({error.strerror or error}). Is a program using the files?{left}") from None
    return condemned


def _put_back(aside: Path) -> "list[str]":
    """Moves the rounds that were set aside back to their place. Returns the names of those that could not be moved."""
    stuck = []
    for entry in _scan(aside):
        place = aside.parent / entry.name
        if os.path.lexists(place) or not _try(lambda path: os.rename(path, place), Path(entry.path)):
            stuck.append(entry.name)
    if not stuck:
        _try(os.rmdir, aside)
    return stuck


def _sweep(folder: Path) -> int:
    """Removes what earlier cleanings could not. Returns how many of them are still there."""
    left = 0
    for entry in _scan(folder):
        if not entry.name.startswith(".cleaning-"):
            continue
        if inside.is_link(entry.path):
            left += not _try(_remove_link, Path(entry.path))
        elif entry.is_dir(follow_symlinks=False):
            left += bool(_remove_tree(Path(entry.path)))
    return left


def _try(action: Any, path: Path) -> bool:
    try:
        action(path)
        return True
    except OSError:
        return False


def _remove_tree(folder: Path) -> int:
    """Deletes a folder and all that is in it, also what is read-only. Returns how many things could not be deleted.

    A link, or a junction, is removed itself and never entered. It is one walk with a list, not a recursion, so that a folder
    nested deeper than Python's limit is no problem.
    """
    if inside.is_link(folder):
        return 0 if _try(_remove_link, folder) else 1
    failed, found = 0, []
    pending = [folder]
    while pending:
        place = pending.pop()
        found.append(place)
        _try(_make_writable, place)
        for entry in _scan(place):
            path = Path(entry.path)
            if inside.is_link(path):
                failed += not _try(_remove_link, path)
            elif entry.is_dir(follow_symlinks=False):
                pending.append(path)
            else:
                failed += not _try(_remove_file, path)
    for place in reversed(found):  # what was found last is deepest
        if not _try(os.rmdir, place) and not (_try(_make_writable, place) and _try(os.rmdir, place)):
            failed += 1
    return failed


def _make_writable(path: Path) -> None:
    os.chmod(path, stat.S_IRWXU)


def _remove_file(path: Path) -> None:
    try:
        os.unlink(path)
    except PermissionError:  # read-only on Windows
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def _remove_link(path: Path) -> None:
    """Removes the link and only that: a link to a folder is a file on POSIX and, on Windows, a folder to remove empty.

    It is never made writable first, as a file is: that would change what it leads to.
    """
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


# The starter rules


def starter(project: "str | Path") -> "list[dict]":
    """The starter rules in the language of the project, each with "accepted": the project holds it already.

    A rule that is on by default ("default": true) counts as accepted unless the project decided otherwise (it has a rule with that key,
    in any state), and "in_rules" says whether such a rule is in rules.json. "on" says whether it holds now: an active rule, or a default the
    project has not taken; a rule that was retired is off, though it is still accepted. Accepting one that is not there writes it, so that its
    parameters can be changed or it can be retired.
    """
    root = _project(project)
    language = pages.preferences(root).get("language")
    held = rules.load(root)
    taken = {rule.get("starter") for rule in held}
    active = {rule.get("starter") for rule in held if rule["state"] == "active"}
    return [
        {
            "key": entry["starter"],
            "text": entry["text"],
            "defect": entry["defect"],
            "scope": entry["scope"],
            "acts": entry["acts"],
            "default": entry["default"],
            "in_rules": entry["starter"] in taken,
            "accepted": entry["starter"] in taken or entry["default"],
            "on": entry["starter"] in active or (entry["default"] and entry["starter"] not in taken),
        }
        for entry in rules.starter(language if language in formats.LANGUAGES else "en")
    ]


def accept(project: "str | Path", keys: "list[str]") -> "list[dict]":
    """Takes the starter rules with these keys, as active rules, and returns the new ones. See rules.accept_starter()."""
    root = _project(project)
    if not (root / "keepcool" / "keepcool.json").is_file():
        raise SetupError('this project has no keepcool/keepcool.json yet: run "setup create" first.')
    if not isinstance(keys, (list, tuple)):
        raise SetupError(f"the keys must be a list, found {formats._spell(keys)}.")
    return rules.accept_starter(root, keys)


def main(arguments: "list[str] | None" = None) -> int:
    """Sets up a project, weighs and cleans its rounds, offers the starter rules. Says, in JSON, what happened."""
    parser = argparse.ArgumentParser(prog="python kc.py setup", description="Prepare a project and this machine, see what the rounds weigh, clean them.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("create", "make what a project needs, and list it on this machine"),
        ("weight", "say what each round takes and which can be cleaned away"),
        ("clean", "delete rounds, only those that can be cleaned"),
        ("starter", "list the starter rules, those taken already marked"),
        ("accept", "take starter rules"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        if action in ("create", "weight", "clean"):
            one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "create":
            one.add_argument("--language", choices=formats.LANGUAGES, help="the language of the pages and the rules; en if none")
        if action in ("weight", "clean"):
            one.add_argument("--days", type=float, default=DAYS, help=f"a round is cleanable when it was voted more than this many days ago (default {DAYS})")
        if action == "clean":
            one.add_argument("--round", action="append", default=[], dest="rounds", help="a round to delete; may be repeated. With none, what an interrupted cleaning left aside is put back, and nothing else is done")
        if action == "accept":
            one.add_argument("--rule", action="append", required=True, dest="keys", help="the key of a starter rule; may be repeated")
    options = parser.parse_args(arguments)
    home = getattr(options, "home", None)
    try:
        if options.action == "create":
            result: Any = create(options.project, language=options.language, home=home)
        elif options.action == "weight":
            result = weight(options.project, days=options.days, home=home)
            left = set_aside(options.project)
            if left:
                print(f"keepcool: an interrupted cleaning left aside {len(left)} round{'s' if len(left) > 1 else ''} ({', '.join(left)}): run setup clean with no --round to put {'them' if len(left) > 1 else 'it'} back", file=sys.stderr)
        elif options.action == "clean":
            result = clean(options.project, options.rounds, days=options.days, home=home)
        elif options.action == "starter":
            result = starter(options.project)
        else:
            result = {"added": [{"id": rule["id"], "starter": rule["starter"], "text": rule["text"]} for rule in accept(options.project, options.keys)]}
    except (OSError, formats.FormatError, rules.RulesError, SetupError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
