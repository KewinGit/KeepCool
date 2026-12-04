"""The checks of a project: what the commands of its rules find on a round, before a person sees it.

A rule may act as a check (see rules.py) in two ways: {"as": "check", "command": "<name of a command in keepcool.json>"}
runs a command of the project, and {"as": "check", "keepcool": "<name of a check of KeepCool>", "with": {...}} runs one of
the checks of KeepCool itself (below). A command is run once for every active rule that holds for something in the round, with these in place
of the words in braces in its line:

    {round}   the folder of the round, where round.json and the pictures are (it must not write there)
    {rule}    the id of the rule it is run for, such as r-001
    {out}     an empty folder of its own, where it writes checks.json

and it says which items do not pass:

    {"items": {"red-potion-1": "two objects",
               "walk": {"text": "the arm jumps", "frame": 2},
               "knight": ["no shield", {"text": "no helmet"}]}}

Each item is told by its id, as round.json has it, and only items of the round that the rule holds for may
be named: a rule of a family or of a subject cannot mark an item of another. A text has 1 to 300
characters. A frame counts from 0 in the animation, and must be one that it has. {"items": {}} says that
all pass. A command that writes no checks.json at all has not said that: that is a problem of its own.

What came out is written to keepcool/rounds/<round>/checks.json (format "checks"), one entry for each
rule: {"rule", "command", "state", "items"}, with "problem" when the state is not "done". The states are
done, not approved (the command has not been approved on this machine, so it did not run), failed (it
ended badly, or what it wrote cannot be used), missing (it wrote nothing) and not run (a check of KeepCool itself
that could not run here, see below). A check that does not come
out does not stop the others, and run again replaces the file. A check only marks: nothing is hidden, and
the person judges.

KeepCool's own checks look at the frames of the animations of the round, as they are in it (the reduced ones, if the round was
reduced), and are listed in ownchecks.py; what each does is in pixelart/framechecks.py. Some of them (part-disappears, part-jump,
parts-detached, part-colour, part-flip, point-distance, in pixelart/partchecks.py) also use the parts and named points that a project
gives for an animation (parts.py); they are never on by default, and an animation that has none, or whose parts do not fit its frames,
gets a problem of its own saying that the check did not run for it, while the other animations keep their marks. A rule that acts as one
holds, for this, for the animations it holds for; a round with none runs nothing of them. Some starter rules are on by default (rules.defaults()): they
count as rules of every project that has not decided otherwise, so they run in a project that never took them. All the checks of
KeepCool of a round are run in one call into the environment of the pixel art chain (pixel.py), which is where Pillow and numpy are.
Where that is not set up, each of them is "not run", with the problem saying why and how to set it up; it never raises. The entry has
"keepcool:<name>" as its command. Marks come back in the same form as those of a command and go through the same checks.

    python kc.py check --round <round>            runs the checks, says what came out, exit 1 if one did not
    python kc.py check --round <round> --rules    says the active rules that hold for the round, runs nothing

Both take --project (the folder of the project, by default the current one) and --home (the .keepcool
folder of the user, if not the usual one). Nothing here opens a window or a browser.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from . import formats, inside, pixel, recipes, rounds, rules, trust

#: The longest text of a mark, in characters.
MOST_TEXT = 300

#: The largest checks.json that is read, in bytes.
MOST_BYTES = 5_000_000

#: What the id of a rule that a project has not taken, and that is on by default, starts with (rules.defaults()).
DEFAULT_PREFIX = "starter-"

#: How many problems of one file are told.
MOST_PROBLEMS = 5


class ChecksError(ValueError):
    """The checks cannot be run or read as asked. The message says why."""


def _round(project: Path, name: str) -> "tuple[Path, dict]":
    """The folder and the document of a round of the project."""
    folder = project / "keepcool" / "rounds" / name
    if not isinstance(name, str) or not name or rounds.slug(name) != name or not (folder / "round.json").is_file():
        raise ChecksError(f"there is no round {name!r} in {project.name}.")
    return folder, rounds.read(folder)


def holding(project: "str | Path", round_name: str) -> "list[dict]":
    """The active rules that hold for something in the round, widest first, each with the items it holds for.

    {"id", "text", "scope", "how" (prompt, check or guidance), "acts", "items": [ids], and "command" for a check}.
    """
    project = Path(project).resolve()
    _, document = _round(project, round_name)
    every = rules.with_defaults(project)
    items: "dict[str, list[str]]" = {}
    animations = {item["id"] for item in document["items"] if item.get("type") == "animation" and item.get("frames")}
    for item in document["items"]:
        style = item.get("style") if isinstance(item.get("style"), str) else None
        subject = item.get("subject") if isinstance(item.get("subject"), str) else None
        for rule in rules.applying(every, style=style, family=document["family"], subject=subject, drawn_by_code=False):
            if "keepcool" in rule["acts"] and item["id"] not in animations:
                continue  # the checks of KeepCool look at the frames of an animation
            items.setdefault(rule["id"], []).append(item["id"])
    levels = formats.RULE_LEVELS
    held = sorted((rule for rule in every if rule["id"] in items), key=lambda rule: levels.index(rule["scope"]["level"]))
    found = []
    for rule in held:
        one = {"id": rule["id"], "text": rule["text"], "scope": rule["scope"], "how": rule["acts"]["as"], "acts": rule["acts"], "items": items[rule["id"]]}
        if rule["acts"]["as"] == "check":
            if "keepcool" in rule["acts"]:
                one["keepcool"] = rule["acts"]["keepcool"]
            else:
                one["command"] = rule["acts"]["command"]
        if rule.get("default"):
            one["default"] = True
        found.append(one)
    return found


# Running


def run(project: "str | Path", round_name: str, allowed: "Callable[[dict], bool]", home: "str | Path | None" = None) -> dict:
    """Runs the check of every active rule that holds for the round, and writes and returns what came out.

    allowed says whether a command of the project may run, as for rounds.create(). home is the .keepcool folder of the user, where the
    environment of the pixel art chain is, for the checks of KeepCool. The result is {"round", "at", "checks": [...]}, the content of checks.json.
    """
    project = Path(project).resolve()
    folder, document = _round(project, round_name)
    path = project / "keepcool" / "keepcool.json"
    declared = formats.read(path, "config").get("commands", {}) if path.is_file() else {}
    known = {item["id"]: item for item in document["items"]}
    held = [rule for rule in holding(project, round_name) if rule["how"] == "check"]
    own = _own(project, folder, document, [rule for rule in held if "keepcool" in rule], known, home)
    done = [own[rule["id"]] if "keepcool" in rule else _one(project, folder, rule, declared, known, allowed) for rule in held]
    outcome = {"round": round_name, "at": formats.timestamp(), "checks": done}
    formats.write(inside.place(project, folder / "checks.json"), "checks", outcome)
    return outcome


def _one(project: Path, folder: Path, rule: dict, declared: dict, known: "dict[str, dict]", allowed: "Callable[[dict], bool]") -> dict:
    """The check of one rule: its command run, what it wrote read. Whatever goes wrong is the state of this check only."""
    entry: dict = {"rule": rule["id"], "command": rule["command"], "state": "failed", "items": {}}
    command = declared.get(rule["command"])
    if command is None:
        entry["problem"] = f'keepcool.json declares no command "{rule["command"]}"'
        return entry
    work = Path(tempfile.mkdtemp(prefix="keepcool-check-")).resolve()
    try:
        rounds.run_command(command, project, work, allowed, round=str(folder), rule=rule["id"])
        marks, problem = _read(work / "checks.json", rule["items"], known)
        if problem is None:
            entry["state"], entry["items"] = "done", marks
        else:
            entry["state"] = "missing" if marks is None else "failed"
            entry["problem"] = problem
    except rounds.NotAllowed as error:
        entry["state"], entry["problem"] = "not approved", str(error)
    except (rounds.RoundError, OSError, ValueError) as error:
        entry["problem"] = str(error)
    finally:
        rounds._remove_tree(work)
    return entry


# KeepCool's own checks


def _animations(project: Path, folder: Path, document: dict) -> "tuple[dict[str, dict], dict[str, str]]":
    """What the checks of KeepCool are given of each animation of the round: its subject, the files of its frames, the palette of its style if it has one.

    An animation with a parts file also has the path of it ("parts"), or why there is none ("parts_problem"); see _parts_of(). And, for each
    animation that cannot be given (a frame that is not a file of the round any more), why: it is a problem of that item.
    """
    root = folder.resolve()
    found: "dict[str, dict]" = {}
    missing: "dict[str, str]" = {}
    for item in document["items"]:
        if item.get("type") != "animation" or not item.get("frames"):
            continue
        files = []
        for frame in item["frames"]:
            path = (root / frame["file"]).resolve()
            if root not in path.parents or not path.is_file():
                files = []
                missing[item["id"]] = f"the frame {frame['file']} is not a file of the round, so the animation was not checked"
                break
            files.append(str(path))
        if not files:
            continue
        palette = None
        if isinstance(item.get("style"), str):
            try:
                palette = [list(_rgb(text)) for text in recipes.load_style(project, item["style"]).get("palette", [])] or None
            except (recipes.RecipeError, ValueError):
                palette = None  # a style that cannot be read has no palette to check against
        found[item["id"]] = {"subject": item.get("subject"), "frames": files, "palette": palette, **_parts_of(root, item)}
    return found, missing


def _parts_of(root: Path, item: dict) -> dict:
    """What the checks on named parts and points are given of an animation: the path of its parts file inside the round, or why there is none.

    {} for an animation that has no parts file. The file itself is read and checked where the checks run.
    """
    name = item.get("parts")
    if name is None:
        return {}
    if not formats.is_project_path(name):
        return {"parts_problem": f"its parts file {formats._brief(name)} is not a path inside the round, so the checks on parts did not run"}
    try:
        path = (root / name).resolve()
    except (OSError, RuntimeError, ValueError):
        return {"parts_problem": f"its parts file {name} is not a path that can be used, so the checks on parts did not run"}
    if root not in path.parents or not path.is_file():
        return {"parts_problem": f"its parts file {name} is not a file of the round, so the checks on parts did not run"}
    return {"parts": str(path)}


def _rgb(text: str) -> "tuple[int, int, int]":
    """#rrggbb or #rgb as three bytes. ValueError if it is neither."""
    digits = text[1:] if isinstance(text, str) and text.startswith("#") else ""
    if len(digits) == 3:
        digits = "".join(each * 2 for each in digits)
    if len(digits) != 6 or any(each not in "0123456789abcdefABCDEF" for each in digits):
        raise ValueError(f"{text!r} is not a colour")
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


def _own(project: Path, folder: Path, document: dict, held: "list[dict]", known: "dict[str, dict]", home: "str | Path | None") -> "dict[str, dict]":
    """The checks of KeepCool of the rules in held, all run in one call into the environment of the pixel art chain: {rule id: entry}.

    Whatever goes wrong is the state of the checks, never an exception: not run if the environment is not there, failed if the run or
    what it said is not usable.
    """
    entries = {rule["id"]: {"rule": rule["id"], "command": f"keepcool:{rule['keepcool']}", "state": "failed", "items": {}} for rule in held}
    if not held:
        return entries
    animations, missing = _animations(project, folder, document)
    job = {"animations": animations, "requests": [{"rule": rule["id"], "check": rule["keepcool"], "with": rule["acts"].get("with", {}), "items": [name for name in rule["items"] if name in animations]} for rule in held]}
    try:
        answer = pixel.run_own_checks(job, home)
    except pixel.PixelError as error:
        state = "not run" if not pixel.status(home)["ready"] else "failed"
        for entry in entries.values():
            entry["state"] = state
            entry["problem"] = (
                f"the checks of KeepCool on frames need the pixel art environment, which is not ready here ({error}). Set it up with: python kc.py pixel setup (it says what it would install; add --yes to do it), or python kc.py pixel use --python PATH"
                if state == "not run"
                else str(error)
            )
        return entries
    said = {result.get("rule"): result for result in answer.get("results", []) if isinstance(result, dict)}
    for rule in held:
        result = said.get(rule["id"])
        entry = entries[rule["id"]]
        if result is None:
            entry["problem"] = "the pixel art environment did not answer for this rule"
        elif result.get("problem"):
            entry["problem"] = str(result["problem"])
        else:
            marks, problem = _judge({"items": result.get("items", {})}, rule["items"], known)
            if problem is None:
                entry["state"], entry["items"] = "done", marks
                # The animations that could not be looked at are told, and the marks of the others stay: done, with a problem that names them.
                unseen = {**{name: why for name, why in missing.items() if name in rule["items"]}, **{name: str(why) for name, why in (result.get("problems") or {}).items()}}
                if unseen:
                    entry["problem"] = "; ".join(why if why.startswith(f"{name}:") else f"{name}: {why}" for name, why in unseen.items())
            else:
                entry["problem"] = problem
    return entries


def _read(path: Path, may: "list[str]", known: "dict[str, dict]") -> "tuple[dict | None, str | None]":
    """(marks, None) for a checks.json that is sound; (None, problem) if there is none, ({}, problem) if it is not usable."""
    if not path.exists() and not path.is_symlink():
        return None, "the command ended without writing checks.json in the folder it was given"
    if path.is_symlink() or not path.is_file():
        return {}, "checks.json is not a file"
    if path.stat().st_size > MOST_BYTES:
        return {}, f"checks.json is too big: {MOST_BYTES} bytes at most"
    try:
        said = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        return {}, "checks.json is not text in UTF-8"
    except (ValueError, RecursionError) as error:
        return {}, f"checks.json is not valid JSON ({error})"
    return _judge(said, may, known)


def _judge(said: Any, may: "list[str]", known: "dict[str, dict]") -> "tuple[dict, str | None]":
    """(marks, None) for what a check said if it is sound, ({}, problem) if it is not. said is what checks.json holds."""
    if not isinstance(said, dict) or not isinstance(said.get("items"), dict):
        return {}, 'checks.json must be an object with "items": an object that has, for each item that does not pass, what is wrong'
    marks: "dict[str, list[dict]]" = {}
    problems: "list[str]" = []
    for identifier, value in said["items"].items():
        if identifier not in known:
            problems.append(f'"{identifier}" is not an item of this round')
        elif identifier not in may:
            problems.append(f'"{identifier}" is not an item this rule holds for')
        else:
            found = _marks(identifier, value, known[identifier], problems)
            if found:
                marks[identifier] = found
    if problems:
        shown = problems[:MOST_PROBLEMS] + (["and more"] if len(problems) > MOST_PROBLEMS else [])
        return {}, "checks.json: " + "; ".join(shown)
    return marks, None


def _writable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _marks(identifier: str, value: Any, item: dict, problems: "list[str]") -> "list[dict]":
    """The marks of one item, as a list of {"text", "frame"?}; what is wrong with them is added to problems."""
    many = value if isinstance(value, list) else [value]
    found = []
    for one in many:
        said = {"text": one} if isinstance(one, str) else one
        if not isinstance(said, dict) or not isinstance(said.get("text"), str) or not said["text"].strip():
            problems.append(f'"{identifier}": each mark is a text, or an object with a "text" that is not empty')
        elif not _writable(said["text"]):
            problems.append(f'"{identifier}": a text has half a character in it (a lone surrogate), which cannot be kept')
        elif len(said["text"]) > MOST_TEXT:
            problems.append(f'"{identifier}": a text has {MOST_TEXT} characters at most, and this one {len(said["text"])}')
        elif "frame" not in said:
            found.append({"text": said["text"]})
        else:
            frame, frames = said["frame"], item.get("frames") or []
            if type(frame) is not int or not 0 <= frame < len(frames):
                problems.append(f'"{identifier}": the frame {json.dumps(frame)} is not one of its {len(frames)} frames (they count from 0)' if frames else f'"{identifier}": it has no frames, so no frame can be told')
            else:
                found.append({"text": said["text"], "frame": frame})
    return found


# For the page


def for_page(project: "str | Path", round_name: str) -> "dict[str, list[dict]]":
    """The marks of the last run, as the page of the round shows them: {"<item id>": [{"text", "frame"?}]}.

    Each text starts with the text of its rule. Only checks that came out count, and only rules that are
    still active. Nothing if the checks were not run. A checks.json that cannot be read is an error, not "all pass".
    """
    project = Path(project).resolve()
    path = project / "keepcool" / "rounds" / round_name / "checks.json"
    if not path.is_file():
        return {}
    stored = formats.read(path, "checks")
    if stored["round"] != round_name:
        raise ChecksError(f"{path.parent.name}/checks.json holds the checks of the round {stored['round']!r}, not of {round_name!r}: run the checks of this round again.")
    active = {rule["id"]: rule for rule in rules.with_defaults(project) if rule["state"] == "active"}
    told: "dict[str, list[dict]]" = {}
    for entry in stored["checks"]:
        rule = active.get(entry["rule"])
        if rule is None or entry["state"] != "done":
            continue
        for identifier, marks in entry["items"].items():
            for mark in marks:
                told.setdefault(identifier, []).append({"text": f"{rule['text'].rstrip(' .')}: {mark['text']}", **({"frame": mark["frame"]} if "frame" in mark else {})})
    return told


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """Runs the checks of a round and says what came out, or says which rules hold for it."""
    parser = argparse.ArgumentParser(prog="python kc.py check", description="The checks of the rules on a round.")
    parser.add_argument("--project", default=".", help="the folder of the project")
    parser.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
    parser.add_argument("--round", required=True, help="the round, such as potions-02")
    parser.add_argument("--rules", action="store_true", help="only say the active rules that hold for the round, and run nothing")
    options = parser.parse_args(arguments)
    try:
        if options.rules:
            print(json.dumps(holding(options.project, options.round)))
            return 0
        home = Path(options.home) if options.home else None
        outcome = run(options.project, options.round, trust.allowed(options.project, home), home)
    except (OSError, ValueError) as error:  # FormatError, RulesError, RoundError and ChecksError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(outcome))
    # A check on by default that could not run (the pixel art environment is not set up) is not a failure of the round: the project did not
    # ask for it. One line says so. One that the project took (it is in rules.json) is a failure like any other.
    unasked = [entry for entry in outcome["checks"] if entry["state"] == "not run" and entry["rule"].startswith(DEFAULT_PREFIX)]
    bad = [entry for entry in outcome["checks"] if entry["state"] != "done" and entry not in unasked]
    for entry in bad:
        print(f"keepcool: the check of {entry['rule']} ({entry['command']}) is {entry['state']}: {' '.join(entry.get('problem', '').split())}", file=sys.stderr)
    for entry in outcome["checks"]:
        if entry["state"] == "done" and entry.get("problem"):
            print(f"keepcool: the check of {entry['rule']} ({entry['command']}) could not look at everything: {' '.join(entry['problem'].split())}", file=sys.stderr)
    if unasked:
        print(f"keepcool: {len(unasked)} checks of KeepCool that are on by default did not run: the pixel-art environment is not set up (python kc.py pixel setup)", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
