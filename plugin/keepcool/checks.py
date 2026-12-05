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

KeepCool's own checks on frames look at the frames of the animations of the round, as they are in it (the reduced ones, if the round was
reduced), and are listed in ownchecks.py; what each does is in pixelart/framechecks.py. Some of them (part-disappears, part-jump,
parts-detached, part-colour, part-flip, point-distance, in pixelart/partchecks.py) also use the parts and named points that a project
gives for an animation (parts.py); they are never on by default, and an animation that has none, or whose parts do not fit its frames,
gets a problem of its own saying that the check did not run for it, while the other animations keep their marks. A rule that acts as one
holds, for this, for the animations it holds for; a round with none runs nothing of them. Some starter rules are on by default (rules.defaults()): they
count as rules of every project that has not decided otherwise, so they run in a project that never took them. All the checks of
KeepCool of a round are run in one call into the environment of the pixel art chain (pixel.py), which is where Pillow and numpy are.
Where that is not set up, each of them is "not run", with the problem saying why and how to set it up; it never raises. The entry has
"keepcool:<name>" as its command. Marks come back in the same form as those of a command and go through the same checks.

The band of pitch that a recipe of voices states acts as the check sound-pitch for its candidates (recipe_bands()): it is not a rule of the project, so it has its own id and is told as a rule that holds for the round, with "recipe": true.

KeepCool's own checks on sounds (the ones whose name starts with "sound-", see ownchecks.py and audiolab/soundchecks.py) look at the sound files
of the items of kind "audio", and hold for sounds only: a rule with no "kinds" never holds for a sound, and a rule that names kinds holds for
the items of those kinds (and, for sounds, of the genres and the classes it lists, if it lists any: they are item["sound"]["genre"] and item["sound"]["class"] in
round.json, which an item may lack). Their starter rules are on by default too. All the checks on sounds of a round are run in one call into the audio environment
(audio.py), which is where NumPy and SciPy are; where that is not set up they are "not run" and the problem says how to set it up (audio setup).
The check "sound-provenance" is the one that needs no environment: it reads what the item says of where the sound came from and is run here, with the standard
library, so it works where the audio environment is not set up. Its starter rule is on by default like the others.
A mark of a check on a sound carries "measures": the numbers that led to it (a true peak, a duration, a correlation), for the page and for the
reviewer, who cannot listen. A sound that cannot be read is a problem of that item, in the "problem" of the entry, and the other sounds are checked.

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

from . import audio, formats, inside, ownchecks, pixel, recipes, rounds, rules, soundpage, trust

#: The longest text of a mark, in characters.
MOST_TEXT = 300

#: The largest checks.json that is read, in bytes.
MOST_BYTES = 5_000_000

#: What the id of a rule that a project has not taken, and that is on by default, starts with (rules.defaults()).
DEFAULT_PREFIX = "starter-"

#: The id of the check that the band of a voice recipe makes (see recipe_bands), for the first band that a round has; the next ones are recipe-band-2, ...
RECIPE_BAND = "recipe-band"

#: A voice does not stay on one note as a tone does, so the check of a recipe's band looks at the median pitch only unless the recipe gives its own most_spread: the
#: largest spread that sound-pitch takes, in semitones, which no pitch exceeds in practice.
UNLIMITED_SPREAD = 48

#: What the command of an entry that is a check of KeepCool on sounds starts with ("keepcool:" and the name of the check).
KEEPCOOL_SOUNDS = "keepcool:sound-"

#: The one check of KeepCool on sounds that looks at what the item says and not at the sound file, and so runs here (see _own_provenance()).
PROVENANCE_CHECK = "sound-provenance"

#: How many gaps of a provenance one mark names; the measures say them all.
MOST_GAPS_TOLD = 6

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

    {"id", "text", "scope", "how" (prompt, check or guidance), "acts", "items": [ids], "kinds", "genres" and "classes" if the rule says them, and "command" or "keepcool" for a check}.
    """
    project = Path(project).resolve()
    _, document = _round(project, round_name)
    every = rules.with_defaults(project)
    items: "dict[str, list[str]]" = {}
    animations = {item["id"] for item in document["items"] if item.get("type") == "animation" and item.get("frames")}
    sounds = {item["id"] for item in document["items"] if item.get("type") == "audio" and item.get("file")}
    for item in document["items"]:
        style = item.get("style") if isinstance(item.get("style"), str) else None
        subject = item.get("subject") if isinstance(item.get("subject"), str) else None
        kind = item["type"] if item.get("type") in formats.RULE_KINDS else None
        for rule in rules.applying(every, style=style, family=document["family"], subject=subject, drawn_by_code=False, kind=kind, genre=rules.item_genre(item), sound_class=rules.item_class(item)):
            if "keepcool" in rule["acts"]:
                looks = ownchecks.REGISTRY[rule["acts"]["keepcool"]].looks_at
                if item["id"] not in (sounds if looks == ownchecks.SOUNDS else animations):
                    continue  # the checks of KeepCool look at the frames of an animation, or at the file of a sound
            items.setdefault(rule["id"], []).append(item["id"])
    levels = formats.RULE_LEVELS
    held = sorted((rule for rule in every if rule["id"] in items), key=lambda rule: levels.index(rule["scope"]["level"]))
    found = []
    for rule in held:
        one = {"id": rule["id"], "text": rule["text"], "scope": rule["scope"], "how": rule["acts"]["as"], "acts": rule["acts"], "items": items[rule["id"]]}
        for name in ("kinds", "genres", "classes"):
            if name in rule:
                one[name] = rule[name]
        if rule["acts"]["as"] == "check":
            if "keepcool" in rule["acts"]:
                one["keepcool"] = rule["acts"]["keepcool"]
            else:
                one["command"] = rule["acts"]["command"]
        if rule.get("default"):
            one["default"] = True
        found.append(one)
    return found + recipe_bands(document)


def recipe_bands(document: dict) -> "list[dict]":
    """The checks that the bands of voice recipes make, in the shape of the rules that hold: one for each distinct band that the voices of the round say.

    A voice recipe may state its own band of pitch (formats.voice_problems), which acts as the check sound-pitch for the candidates that say it: the item says it
    under "sound": {"voice": {"band": ...}}. It is not a rule of the project (nobody confirmed it and rules.json does not have it), so it has an id of its own,
    RECIPE_BAND, and says so ("recipe": true). Like any check it only marks: a candidate out of its band is shown with the mark, and is never held back.
    """
    by_band: "dict[str, tuple[dict, list[str]]]" = {}
    for item in document["items"]:
        voice = item["sound"].get("voice") if item.get("type") == "audio" and item.get("file") and isinstance(item.get("sound"), dict) else None
        band = voice.get("band") if isinstance(voice, dict) else None
        if isinstance(band, dict) and not ownchecks.pitch_band_problems(band, "band"):
            by_band.setdefault(json.dumps(band, sort_keys=True), (band, []))[1].append(item["id"])
    found = []
    for number, (band, items) in enumerate(by_band.values(), 1):
        acts = {"as": "check", "keepcool": "sound-pitch", "with": {"most_spread": UNLIMITED_SPREAD, **band}}
        found.append(
            {
                "id": RECIPE_BAND if number == 1 else f"{RECIPE_BAND}-{number}",
                "text": "The band of pitch of the voice recipe",
                "scope": {"level": "recipe"},
                "how": "check",
                "acts": acts,
                "items": items,
                "kinds": ["audio"],
                "genres": ["voice"],
                "keepcool": "sound-pitch",
                "recipe": True,
            }
        )
    return found


# Running


def run(project: "str | Path", round_name: str, allowed: "Callable[[dict], bool]", home: "str | Path | None" = None) -> dict:
    """Runs the check of every active rule that holds for the round, and writes and returns what came out.

    allowed says whether a command of the project may run, as for rounds.create(). home is the .keepcool folder of the user, where the
    environments of the pixel art chain and of sounds are, for the checks of KeepCool. The result is {"round", "at", "checks": [...]}, the content of checks.json.
    """
    project = Path(project).resolve()
    folder, document = _round(project, round_name)
    path = project / "keepcool" / "keepcool.json"
    declared = formats.read(path, "config").get("commands", {}) if path.is_file() else {}
    known = {item["id"]: item for item in document["items"]}
    held = [rule for rule in holding(project, round_name) if rule["how"] == "check"]
    own_rules = [rule for rule in held if "keepcool" in rule]
    on_sounds = [rule for rule in own_rules if ownchecks.REGISTRY[rule["keepcool"]].looks_at == ownchecks.SOUNDS]
    reads_only_the_item = [rule for rule in on_sounds if rule["keepcool"] == PROVENANCE_CHECK]  # no samples are looked at, so no environment is needed
    own = _own(project, folder, document, [rule for rule in own_rules if rule not in on_sounds], known, home)
    own.update(_own_sounds(folder, document, [rule for rule in on_sounds if rule not in reads_only_the_item], known, home))
    own.update(_own_provenance(document, reads_only_the_item, known))
    done = [own[rule["id"]] if "keepcool" in rule else _one(project, folder, rule, declared, known, allowed) for rule in held]
    outcome = {"round": round_name, "at": formats.timestamp(), "checks": done}
    voices = _voice_pitches(folder, document, home)
    if voices:
        outcome["pitch"] = voices
    formats.write(inside.place(project, folder / "checks.json"), "checks", outcome)
    return outcome


def _voice_pitches(folder: Path, document: dict, home: "str | Path | None") -> "dict[str, dict]":
    """The pitch of every voice of the round, in or out of its band: {item id: {"median_hz", "p10_hz", "p90_hz", "voiced", "spread_semitones"?}}.

    A check only marks what is wrong, so a reader of checks.json (the reviewer, who cannot listen) would see the pitch of the candidates that are out of their band and
    none of the others; this gives it for all, so that it can tell the person how the candidates compare. Nothing is judged by it. Empty if there is no voice, or no
    audio environment, or a sound could not be measured: it is a help, never a failure of the run."""
    root = folder.resolve()
    wanted = []
    for item in document["items"]:
        name = item.get("file")
        said = item.get("sound") if isinstance(item.get("sound"), dict) else {}
        if item.get("type") == "audio" and said.get("genre") == "voice" and formats.is_project_path(name) and (root / name).is_file():
            wanted.append({"name": item["id"], "file": str(root / name)})
    if not wanted:
        return {}
    try:
        answer = audio.measure(wanted, pitch=True, home=home)
    except audio.AudioError:
        return {}
    found = {}
    for result in answer.get("results", []):
        pitch = soundpage.pitch_measures(result) if isinstance(result, dict) and result.get("ok") else None
        if pitch is not None:
            found[result["name"]] = pitch
    return found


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
        _unable(
            entries,
            error,
            pixel.status(home)["ready"],
            f"the checks of KeepCool on frames need the pixel art environment, which is not ready here ({error}). Set it up with: python kc.py pixel setup (it says what it would install; add --yes to do it), or python kc.py pixel use --python PATH",
        )
        return entries
    _marked(held, entries, answer, missing, known, "the pixel art environment")
    return entries


def _unable(entries: "dict[str, dict]", error: Exception, ready: bool, how_to_set_up: str) -> None:
    """Every check of the entries could not run: "not run" if the environment is not there, "failed" if it is and did not do the job."""
    state = "failed" if ready else "not run"
    for entry in entries.values():
        entry["state"] = state
        entry["problem"] = str(error) if ready else how_to_set_up


def _marked(held: "list[dict]", entries: "dict[str, dict]", answer: dict, missing: "dict[str, str]", known: "dict[str, dict]", who: str) -> None:
    """What an environment said, put into the entries of the rules it was asked about, after the same checks as the marks of a command.

    missing says the items that could not be given to it, and why; those, and the ones it could not look at, are told in the problem of the entry,
    while the marks of the other items stay.
    """
    said = {result.get("rule"): result for result in answer.get("results", []) if isinstance(result, dict)}
    for rule in held:
        result = said.get(rule["id"])
        entry = entries[rule["id"]]
        if result is None:
            entry["problem"] = f"{who} did not answer for this rule"
        elif result.get("problem"):
            entry["problem"] = str(result["problem"])
        else:
            marks, problem = _judge({"items": result.get("items", {})}, rule["items"], known)
            if problem is None:
                entry["state"], entry["items"] = "done", marks
                # The items that could not be looked at are told, and the marks of the others stay: done, with a problem that names them.
                unseen = {**{name: why for name, why in missing.items() if name in rule["items"]}, **{name: str(why) for name, why in (result.get("problems") or {}).items()}}
                if unseen:
                    entry["problem"] = "; ".join(why if why.startswith(f"{name}:") else f"{name}: {why}" for name, why in unseen.items())
            else:
                entry["problem"] = problem


def _sounds(folder: Path, document: dict) -> "tuple[dict[str, dict], dict[str, str]]":
    """What the checks on sounds are given of each sound of the round: its file, its subject and what the item says of its sound (genre, class, duration, loudness, loop).

    What the item says is read defensively: a field that is missing or is not what it should be is left out. And, for each sound whose file is not a file of the round
    any more, why: it is a problem of that item.
    """
    root = folder.resolve()
    found: "dict[str, dict]" = {}
    missing: "dict[str, str]" = {}
    for item in document["items"]:
        if item.get("type") != "audio":
            continue
        name = item.get("file")
        path = (root / name).resolve() if formats.is_project_path(name) else None
        if path is None or root not in path.parents or not path.is_file():
            missing[item["id"]] = f"the sound {name} is not a file of the round, so the sound was not checked" if isinstance(name, str) else "the item has no sound file, so the sound was not checked"
            continue
        about = item.get("sound") if isinstance(item.get("sound"), dict) else {}
        entry: dict = {"file": str(path), "subject": item.get("subject") if isinstance(item.get("subject"), str) else None}
        genre = rules.item_genre(item)
        if genre is not None:
            entry["genre"] = genre
        named = rules.item_class(item)
        if named is not None:
            entry["class"] = named
        for key in ("duration", "loudness"):
            if type(about.get(key)) in (int, float) and about[key] == about[key] and abs(about[key]) != float("inf"):
                entry[key] = about[key]
        if about.get("loop") is True:
            entry["loop"] = True
        found[item["id"]] = entry
    return found, missing


def _own_sounds(folder: Path, document: dict, held: "list[dict]", known: "dict[str, dict]", home: "str | Path | None") -> "dict[str, dict]":
    """The checks of KeepCool on sounds of the rules in held, all run in one call into the audio environment: {rule id: entry}.

    As _own(): whatever goes wrong is the state of the checks, never an exception.
    """
    entries = {rule["id"]: {"rule": rule["id"], "command": f"keepcool:{rule['keepcool']}", "state": "failed", "items": {}} for rule in held}
    if not held:
        return entries
    sounds, missing = _sounds(folder, document)
    job = {"sounds": sounds, "requests": [{"rule": rule["id"], "check": rule["keepcool"], "with": rule["acts"].get("with", {}), "items": [name for name in rule["items"] if name in sounds]} for rule in held]}
    try:
        answer = audio.check(job, home)
    except audio.AudioError as error:
        _unable(
            entries,
            error,
            audio.status(home)["ready"],
            f"the checks of KeepCool on sounds need the audio environment, which is not ready here ({error}). Set it up with: python kc.py audio setup (it says what it would install; add --yes to do it), or python kc.py audio use --python PATH",
        )
        return entries
    _marked(held, entries, answer, missing, known, "the audio environment")
    return entries


def _made_by_recipe_command(origin: Any) -> bool:
    """Whether the origin is that of a sound that the command of a recipe made: the round writes the command (its name and line) and the recipe there. The free
    origin that an item of a folder may bring is not that, even if it has a "generator" of its own."""
    generator = origin.get("generator") if isinstance(origin, dict) else None
    return isinstance(generator, dict) and isinstance(generator.get("command"), str) and isinstance(origin.get("recipe"), dict)


def _provenance_marks(item: dict) -> "list[dict]":
    """The mark of a sound that says where it came from too little (formats.provenance_gaps), or none if it says enough.

    The mark has the shape of those of the other checks on sounds: a text, and "measures" with the numbers and names that led to it, so that the page and the
    reviewer, who cannot listen, read it the same way. A sound with no provenance at all is marked too: that is the plainest gap.
    """
    provenance = item.get("provenance")
    if provenance is None:
        return [{"text": "no provenance: nothing says where this sound came from or how it was made", "measures": {"generator": None, "gaps": 1, "missing": "provenance"}}]
    origin = item.get("origin")
    gaps = formats.provenance_gaps(provenance, by_command=_made_by_recipe_command(origin))
    if not gaps:
        return []
    generator = provenance.get("generator") if isinstance(provenance, dict) and isinstance(provenance.get("generator"), str) else None
    told = ", ".join(gaps[:MOST_GAPS_TOLD]) + (f" and {len(gaps) - MOST_GAPS_TOLD} more" if len(gaps) > MOST_GAPS_TOLD else "")
    text = f"provenance incomplete, missing: {told}"
    return [{"text": text[: MOST_TEXT - 3] + "..." if len(text) > MOST_TEXT else text, "measures": {"generator": generator, "gaps": len(gaps), "missing": "; ".join(gaps)[:1000]}}]


def _own_provenance(document: dict, held: "list[dict]", known: "dict[str, dict]") -> "dict[str, dict]":
    """The check "sound-provenance" of the rules in held, run here because it needs only what the items of the round say: {rule id: entry}.

    It goes through the same _marked() as the answer of an environment, so what it writes is read by the page and the reviewer like any other mark.
    It only marks: a sound without provenance, or with an incomplete one, stays in the round, and an approval is never refused for a mark.
    """
    entries = {rule["id"]: {"rule": rule["id"], "command": f"keepcool:{rule['keepcool']}", "state": "failed", "items": {}} for rule in held}
    if not held:
        return entries
    by_id = {item["id"]: item for item in document["items"]}
    answer = {"results": [{"rule": rule["id"], "items": {name: marks for name in rule["items"] if name in by_id and (marks := _provenance_marks(by_id[name]))}} for rule in held]}
    _marked(held, entries, answer, {}, known, "KeepCool")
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
    """The marks of one item, as a list of {"text", "frame"?, "measures"?}; what is wrong with them is added to problems."""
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
        elif "measures" in said and not formats.measures_ok(said["measures"]):
            problems.append(f'"{identifier}": "measures" of a mark must be an object of at most {formats.MOST_MEASURES} numbers, texts, true, false or null')
        elif "frame" not in said:
            found.append({"text": said["text"], **_measures_of(said)})
        else:
            frame, frames = said["frame"], item.get("frames") or []
            if type(frame) is not int or not 0 <= frame < len(frames):
                problems.append(f'"{identifier}": the frame {json.dumps(frame)} is not one of its {len(frames)} frames (they count from 0)' if frames else f'"{identifier}": it has no frames, so no frame can be told')
            else:
                found.append({"text": said["text"], "frame": frame, **_measures_of(said)})
    return found


def _measures_of(said: dict) -> dict:
    """{"measures": ...} if the mark says them, else nothing."""
    return {"measures": dict(said["measures"])} if "measures" in said else {}


# For the page


def for_page(project: "str | Path", round_name: str) -> "dict[str, list[dict]]":
    """The marks of the last run, as the page of the round shows them: {"<item id>": [{"text", "frame"?, "measures"?}]} ("measures" is what a check of a sound found).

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
    for band in recipe_bands(_round(project, round_name)[1]):  # the band of a voice recipe is not a rule of the project, and counts as long as the recipe says it
        active[band["id"]] = band
    told: "dict[str, list[dict]]" = {}
    for entry in stored["checks"]:
        rule = active.get(entry["rule"])
        if rule is None or entry["state"] != "done":
            continue
        for identifier, marks in entry["items"].items():
            for mark in marks:
                told.setdefault(identifier, []).append({"text": f"{rule['text'].rstrip(' .')}: {mark['text']}", **({"frame": mark["frame"]} if "frame" in mark else {}), **({"measures": mark["measures"]} if "measures" in mark else {})})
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
    # A check on by default that could not run (the pixel art or the audio environment is not set up) is not a failure of the round: the project did not
    # ask for it. One line says so. One that the project took (it is in rules.json) is a failure like any other.
    unasked = [entry for entry in outcome["checks"] if entry["state"] == "not run" and entry["rule"].startswith(DEFAULT_PREFIX)]
    bad = [entry for entry in outcome["checks"] if entry["state"] != "done" and entry not in unasked]
    for entry in bad:
        print(f"keepcool: the check of {entry['rule']} ({entry['command']}) is {entry['state']}: {' '.join(entry.get('problem', '').split())}", file=sys.stderr)
    for entry in outcome["checks"]:
        if entry["state"] == "done" and entry.get("problem"):
            print(f"keepcool: the check of {entry['rule']} ({entry['command']}) could not look at everything: {' '.join(entry['problem'].split())}", file=sys.stderr)
    for sounds, words in ((False, "the pixel-art environment is not set up (python kc.py pixel setup)"), (True, "the audio environment is not set up (python kc.py audio setup)")):
        here = [entry for entry in unasked if entry["command"].startswith(KEEPCOOL_SOUNDS) == sounds]
        if here:
            print(f"keepcool: {len(here)} checks of KeepCool that are on by default did not run: {words}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
