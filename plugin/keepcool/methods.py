"""The page where the methods that make a picture small are compared, and one is chosen.

The pictures (the large versions of the items of a round, or files of the project) are made small with each method of the pixel art
chain (pixel.compare), and the page shows one row for each picture: the original, then what each method made of it, or why a method
refused it. Touching a picture chooses the method that made it. The answer is a method, for a family or for a whole style, or "none is
good"; it is written into the style only when somebody collects it, by pixel.choose.

    python kc.py methods open --style S [--family F] (--round R | --in FILE ...) [--most 6]
    python kc.py methods waiting      the pages that were answered and not collected yet
    python kc.py methods collect [--id I]   what was chosen goes into the style; says what was chosen, the note and what to do next

The work is in keepcool/generated/compare-<id>/: what the methods made in made/, and the page, which is served by a process of its own
as the other pages are, in page/. Both are outside git. Every command takes --project (the folder of the project, by default the current
one) and --home (the .keepcool folder of the user, if not the usual one), and says in JSON what Claude has to read. Nothing here opens a
window or a browser.

The methods are those of the table of the pixel art chain (pixelart/catalogue.py): they are the only ones that pixel.choose can keep. A
command of the project that stands in for a step is not a method of the table, so it is not compared here.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from . import formats, inside, locks, pages, pictures, pixel, recipes, review, rounds, scenes, trust, votes
from .pageserver import PageServer, _seconds, run

#: The kind of the page file of this page.
KIND = "methods"

ASSETS = pages.ASSETS / "methods"

#: The most pictures one page compares, and the most a person can ask for.
DEFAULT_MOST = 6
LARGEST_MOST = 24

#: The longest note.
MOST_TEXT = 2000

#: What a person decides: a method, for one family or for the whole style, or that none is good.
DECISIONS = ("choose", "none")
SCOPES = ("family", "style")

#: How long a second person who opens the same comparison waits for the first, who may be making the pictures small: as long as the chain may take.
OPENING_WAIT_S = pixel.CHAIN_TIMEOUT_S + 60

#: The ending of the copy of a picture, from what the file really is (its name may have none, or a wrong one).
SUFFIX_OF = {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}

#: Colours are counted in pictures up to this many pixels; the pictures of the methods are small.
MOST_PIXELS_COUNTED = 1_000_000

#: How the reason of a method that made none of the pictures begins; the page has words for it.
ALL_REFUSED = "it refused every picture"

#: The id of a comparison: eight digits of a hash, and a number if the same comparison was answered before.
_ID = re.compile(r"[0-9a-f]{8}(-[0-9]{1,3})?\Z")  # \Z and not $: $ would let a trailing newline through


class MethodsError(ValueError):
    """The page cannot be opened or the answers cannot be collected, for a reason that is told in the message."""


# What is on file


def folder_of(project: "str | Path", compare_id: str) -> Path:
    """The folder of a comparison, where what the methods made and the page are."""
    return Path(project).resolve() / "keepcool" / "generated" / f"compare-{compare_id}"


def page_folder(project: "str | Path", compare_id: str) -> Path:
    return folder_of(project, compare_id) / "page"


def _checked_id(compare_id: Any) -> str:
    if not isinstance(compare_id, str) or not _ID.match(compare_id):
        raise MethodsError(f"{compare_id!r} is not the id of a comparison: it is eight letters and digits, like 3fa9c01b.")
    return compare_id


def read(project: "str | Path", compare_id: str) -> dict:
    """What the page of a comparison shows, checked. MethodsError if there is none or it is not written as it should be."""
    project = Path(project).resolve()
    path = page_folder(project, _checked_id(compare_id)) / "data.json"
    try:
        return formats.read(path, "methodsview")
    except FileNotFoundError:
        raise MethodsError(f"there is no comparison {compare_id} in {project.name}.") from None


# What the page may send


def _is_text(value: Any, most: int = MOST_TEXT) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= most


def answer_problem(view: dict, answers: Any) -> "str | None":
    """What is wrong with the answers of this page, in words for the person; None if they are sound.

    Only what the page offered is taken: a method that made at least one picture, and for a scope the family only if the page has one.
    "none" says that no method is good and has no method. The note is optional.
    """
    if not isinstance(answers, dict):
        return "The answers must be an object."
    decision = answers.get("decision")
    if not isinstance(decision, str) or decision not in DECISIONS:
        return f"The decision must be one of: {', '.join(DECISIONS)}."
    allowed = {"decision", "note"} | ({"method", "scope"} if decision == "choose" else set())
    extra = sorted(set(answers) - allowed)
    if extra:
        return f"With {decision!r} the answers have nothing called {', '.join(map(repr, extra))}."
    if "note" in answers and not _is_text(answers["note"]):
        return f"The note must be a text of at most {MOST_TEXT} characters."
    if decision == "choose":
        shown = [one["name"] for one in view["methods"]]
        if not isinstance(answers.get("method"), str) or answers["method"] not in shown:
            return "This page did not show that method."
        scopes = SCOPES if view.get("family") else SCOPES[1:]
        if not isinstance(answers.get("scope"), str) or answers["scope"] not in scopes:
            return f"The scope must be one of: {', '.join(scopes)}."
    return None


class MethodsServer(PageServer):
    """The server of the page of a comparison. It takes only what the page offers."""

    def __init__(self, *, view: dict, compare_id: str, project: "str | Path", **options: Any) -> None:
        self._view = view
        folder = page_folder(project, compare_id)
        super().__init__(page_dir=folder, kind=KIND, project=project, answers=folder / "answers.json", **options)

    def problem_with(self, answers: dict) -> "str | None":
        return answer_problem(self._view, answers)


# Which pictures


def _from_round(project: Path, round_name: str) -> "tuple[list[dict], str]":
    """The pictures of a round, and its family: the large version of each item, or its file if it has none. An animation and a sound are left out.

    Each picture says its recipe and its style too, if its origin does, because the settings that apply to it are those that pixel again would use."""
    if not round_name or rounds.slug(round_name) != round_name:
        raise MethodsError(f"{round_name!r} is not the name of a round.")
    folder = inside.place(project, project / "keepcool" / "rounds" / round_name)
    try:
        document = rounds.read(folder)
        votes._refuse_names(document)  # the ids of the items are put in paths below
    except FileNotFoundError:
        raise MethodsError(f"there is no round {round_name!r} in {project.name}.") from None
    except (OSError, ValueError) as error:  # FormatError and VotesError are ValueErrors
        raise MethodsError(f"the round {round_name} cannot be read: {error}") from None
    found = []
    for item in document["items"]:
        name = item.get("large") or item.get("file")
        if item.get("frames") or not isinstance(name, str):
            continue
        path = folder / name
        if not formats.is_project_path(name) or inside.is_link(path) or not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
            continue
        if path.suffix.lower() not in rounds.LARGE_SUFFIXES:
            continue
        origin = item["origin"] if isinstance(item.get("origin"), dict) else {}
        seed = origin.get("seed")
        recipe = (origin.get("recipe") or {}).get("name") if isinstance(origin.get("recipe"), dict) else None
        drawn_with = origin.get("style")
        found.append({"id": item["id"], "path": path, "subject": item.get("subject") or item["id"], **({"seed": seed} if type(seed) is int else {}), **({"recipe": recipe} if isinstance(recipe, str) and rounds.slug(recipe) == recipe else {}), **({"style": drawn_with} if isinstance(drawn_with, str) else {})})
    if not found:
        raise MethodsError(f"the round {round_name} has no picture that can be compared (a still PNG, JPEG or WebP).")
    return found, document["family"]


def _from_files(project: Path, files: "list[str]") -> "list[dict]":
    found = []
    for given in files:
        path = Path(given)
        path = path if path.is_absolute() else Path.cwd() / path
        try:
            inside.place(project, path)  # a file of the project, with no link on the way
        except inside.Outside as error:
            raise MethodsError(str(error)) from None
        if not path.is_file():
            raise MethodsError(f"{given}: there is no such file.")
        found.append({"id": path.stem, "path": path, "subject": path.stem})
    return found


def _checked(chosen: "list[dict]") -> "list[dict]":
    """The pictures, each looked at before anything is made of it: one that can be read as a picture, with what it really is and a digest of what it holds."""
    seen: "set[str]" = set()
    found = []
    for picture in chosen:
        if picture["id"] in seen:
            raise MethodsError(f"two of the pictures are called {picture['id']}: rename one of them.")
        seen.add(picture["id"])
        try:
            pixel._check_picture(picture["path"])
            content = picture["path"].read_bytes()
        except (pixel.PixelError, OSError) as error:
            raise MethodsError(str(error)) from None
        found.append({**picture, "kind": pictures.kind_of(content[:2100]), "digest": hashlib.sha256(content).hexdigest(), "source": picture["path"].name})
    return found


def _staged(project: Path, compare_id: str, chosen: "list[dict]") -> "list[dict]":
    """A copy of each picture in the folder of the comparison, named p1, p2 and so on with the ending of what it really is: whatever its file was called (a # or a % in a name would not be a path on a page), the page and the chain know it by that name."""
    staged = []
    for number, picture in enumerate(chosen, 1):
        stage = f"p{number}"
        try:
            target = inside.place(project, folder_of(project, compare_id) / "input" / f"{stage}{SUFFIX_OF[picture['kind']]}")
            inside.copy(project, picture["path"], target)
        except OSError as error:
            raise MethodsError(str(error)) from None
        staged.append({**picture, "path": target, "stage": stage})
    return staged


def _count_colours(picture: pictures.Picture) -> "int | None":
    if picture.width * picture.height > MOST_PIXELS_COUNTED:
        return None
    pixels = picture.pixels
    return len({pixels[at : at + 4] for at in range(0, len(pixels), 4) if pixels[at + 3]})


def _numbers_of(data: bytes) -> dict:
    """The size and the number of colours of a small picture, if it can be read."""
    try:
        picture = pictures.read_png(data)
    except (pictures.PictureError, ValueError):
        return {}
    numbers = {"w": picture.width, "h": picture.height}
    colours = _count_colours(picture)
    if colours is not None:
        numbers["c"] = colours
    return numbers


# Building the page


def _place_of(project: Path, folder: Path, family: "str | None", notes: "list[str]") -> "dict | None":
    """Where a picture of this family is shown in its place, if the project declares a scene for it that is a picture or a row. A scene drawn by a command of the project is not run here."""
    path = project / "keepcool" / "keepcool.json"
    try:
        config = formats.read(path, "config") if path.is_file() else {}
        name = config.get("scenes", {}).get(family) if family else None
        if not name:
            return None
        if not isinstance(name, str) or rounds.slug(name) != name:
            raise rounds.RoundError(f"{name!r} is not the name of a scene")
        scene = formats.read(project / "keepcool" / "scenes" / f"{name}.json", "scene") if (project / "keepcool" / "scenes" / f"{name}.json").is_file() else None
        if scene is None:
            raise rounds.RoundError(f"the scene {name!r} is not there")
        if scene["type"] == "command":
            notes.append(f'the scene "{name}" is drawn by a command of the project, which is not run here: there is no "in its place" tab')
            return None
        return scenes._places_in(name, [{"id": "picture"}], project, folder, config, lambda command: False)["picture"]
    except (OSError, ValueError) as error:  # FormatError and RoundError are ValueErrors
        notes.append(f"the scene of the family could not be used ({error}): there is no \"in its place\" tab")
        return None


def _build(project: Path, compare_id: str, *, style: str, family: "str | None", round_name: "str | None", chosen: "list[dict]", result: dict, size: "dict | None", title: str, lead: "str | None", notes: "list[str] | None" = None, again: bool = False) -> "tuple[Path, list[str]]":
    """Writes the page: the pictures it shows, data.json and the files of the page. Returns its folder and what was left out and why (notes: what the caller already knows is left out).

    again: whether pixel again will make a new round of these pictures with the choice (the sent page promises one only then)."""
    folder = inside.place(project, page_folder(project, compare_id))
    folder.mkdir(parents=True, exist_ok=True)
    wanted = pages.preferences(project)
    notes = list(notes or [])
    table = pixel._catalogue().METHODS
    made_by = {name: {Path(file).name: Path(file) for file in done["files"]} for name, done in result["methods"].items()}
    shown = [name for name in result["methods"] if made_by[name]]
    subjects = []
    for picture in chosen:
        stage = picture.get("stage", picture["id"])  # the name of its files on the page
        original = f"original/{stage}{picture['path'].suffix.lower()}"
        inside.copy(project, picture["path"], folder / original)
        cells = []
        for name in shown:
            file = made_by[name].get(f"{stage}.png")
            if file is not None:
                content = file.read_bytes()
                target = f"{name}/{stage}.png"
                inside.write(project, folder / target, content)
                cells.append({"method": name, "file": target, **_numbers_of(content)})
            else:
                why = result["methods"][name]["refused"].get(picture["path"].name) or "the chain made no picture of it"
                cells.append({"method": name, "refused": why})
        subjects.append({"id": picture["id"], "name": picture["subject"], **({"seed": picture["seed"]} if "seed" in picture else {}), "original": original, "cells": cells})
    named = {picture["path"].name: picture.get("source", picture["path"].name) for picture in chosen}  # what the chain refused is told by the name the file had
    refused = {name: {named.get(file, file): why for file, why in done["refused"].items()} for name, done in result["methods"].items() if done["refused"]}
    skipped = dict(result["skipped"])
    for name in result["methods"]:
        if name not in shown:  # it has no column, so the page says why
            skipped[name] = f"{ALL_REFUSED}: {next(iter(result['methods'][name]['refused'].values()), 'it made no picture')}"
    view: dict = {
        "title": title,
        "project": project.name,
        "language": wanted.get("language") or "en",
        "style": style,
        "subjects": subjects,
        "methods": [{"name": name, "description": table[name].description} for name in shown],
    }
    for name, value in (("family", family), ("round", round_name), ("lead", lead), ("size", size or None), ("skipped", skipped or None), ("refused", refused or None)):
        if value:
            view[name] = value
    view["again"] = again
    place = _place_of(project, folder, family, notes)
    if place:
        view["place"] = place
    if notes:
        view["notes"] = notes
    for asset in sorted((*pages.ASSETS.iterdir(), *ASSETS.iterdir())):  # the page of the methods comes last, over index.html
        if asset.is_file():
            inside.copy(project, asset, folder / asset.name)
    formats.write(inside.place(project, folder / "data.json"), "methodsview", view)
    return folder, notes


# Opening


def _style_path(project: Path, style: str) -> Path:
    """The file of the style, which choose() will write: it must be one that can be written."""
    try:
        recipes.load_style(project, style)
        return inside.place(project, recipes._located(recipes._project(project), "style", style))
    except recipes.RecipeError as error:
        raise MethodsError(str(error)) from None
    except inside.Outside as error:
        raise MethodsError(f"the style {style} cannot be changed: {error}") from None


def _to_collect(page: dict) -> bool:
    """True if this page of a comparison was answered and not collected.

    It is, too, if the page file says "open", the answers are there, written by this very page, and its server is gone: the machine stopped
    after the answers were written and before the page file could say so (review does the same for the pages of rounds).
    """
    if page["kind"] != KIND:
        return False
    if page["state"] != "open":
        return page["state"] == "sent"
    try:
        answered = formats.read(page["answers"], "answers")["page"] == page["id"]
    except (OSError, formats.FormatError):
        return False
    return answered and not review._alive(page)


def _there(page: dict) -> bool:
    """Whether the folder of the comparison a page file belongs to is still there, with what its page shows."""
    return os.path.isfile(Path(page["answers"]).parent / "data.json")


def _closed_as_gone(path: Path) -> None:
    """The page file of a comparison whose folder was deleted: nothing can be collected from it, so it stops being waited for."""
    with contextlib.suppress(OSError, formats.FormatError), locks.alone(path):
        now = formats.read(path, "page")
        if now["state"] in ("open", "sent"):
            formats.write(path, "page", {**now, "state": "cancelled", "updated": formats.timestamp()})


def _compare_id(project: Path, home: Path, key: str) -> str:
    """The id of this comparison: the same one for the same pictures and settings, so that a page that is open is found again. A new number if the earlier one was answered."""
    base = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    for number in range(1, 1000):
        candidate = base if number == 1 else f"{base}-{number}"
        answers = page_folder(project, candidate) / "answers.json"
        if not os.path.lexists(answers):
            return candidate
        if any(review._same(page["answers"], answers) and _to_collect(page) and _there(page) for _, page in review._pages(project, home)):
            raise MethodsError(f"the answers are already there for the comparison {candidate}: collect them (python kc.py methods collect --id {candidate}).")
    raise MethodsError("there are too many answered comparisons of the same pictures: clean keepcool/generated.")


@contextlib.contextmanager
def _opening(path: Path) -> "Iterator[None]":
    """One who opens at a time: the second waits for the first, as long as the chain may take, and then finds the page of the first."""
    deadline = time.monotonic() + OPENING_WAIT_S
    with contextlib.ExitStack() as stack:
        while True:
            try:
                stack.enter_context(locks.alone(path))
                break
            except locks.Busy:
                if time.monotonic() > deadline:
                    raise MethodsError("another comparison of the same pictures has been opening for too long: try again later.") from None
        yield


def _groups(project: Path, style: str, family: "str | None", chosen: "list[dict]", notes: "list[str]") -> "list[dict]":
    """The pictures grouped by the settings that apply to them, as pixel again groups them: by subject and recipe, so that what is compared is what would be made."""
    groups: "dict[str, dict]" = {}
    for picture in chosen:
        recipe = picture.get("recipe")
        try:
            settings, _ = pixel.settings_for(project, style, family, picture["subject"], recipe)
        except pixel.PixelError as error:
            if not recipe:
                raise MethodsError(str(error)) from None
            notes.append(f"the recipe {recipe} could not be read ({error}): its settings are not used for {picture['subject']}")
            recipe = None
            try:
                settings, _ = pixel.settings_for(project, style, family, picture["subject"], None)
            except pixel.PixelError as again:
                raise MethodsError(str(again)) from None
        group = groups.setdefault(json.dumps(settings, sort_keys=True), {"settings": settings, "subject": picture["subject"], "recipe": recipe, "pictures": []})
        group["pictures"].append(picture)
    return list(groups.values())


def _merged(parts: "list[tuple[dict, list[dict]]]") -> dict:
    """What the comparisons of the groups made, as one: a method that one group could not do says so of the pictures of that group only."""
    table = list(pixel._catalogue().METHODS)
    methods_made: "dict[str, dict]" = {}
    skipped: "dict[str, str]" = {}
    left: "dict[str, dict[str, str]]" = {}
    for result, group_pictures in parts:
        for name, done in result["methods"].items():
            one = methods_made.setdefault(name, {"folder": done["folder"], "files": [], "numbers": {}, "warnings": [], "refused": {}})
            one["files"] += done["files"]
            one["numbers"].update(done["numbers"])
            one["refused"].update(done["refused"])
            one["warnings"] += [text for text in done["warnings"] if text not in one["warnings"]]
        for name, why in result["skipped"].items():
            skipped.setdefault(name, why)
            left.setdefault(name, {}).update({picture["path"].name: why for picture in group_pictures})
    for name, pictures_left in left.items():
        if name in methods_made:  # other groups made it: it has its column, and says why for these
            methods_made[name]["refused"].update(pictures_left)
            del skipped[name]
    return {"methods": {name: methods_made[name] for name in table if name in methods_made}, "skipped": skipped, "large": [], "warnings": []}


def open_page(
    project: "str | Path",
    style: str,
    *,
    family: "str | None" = None,
    round_name: "str | None" = None,
    files: "list[str] | None" = None,
    most: int = DEFAULT_MOST,
    title: "str | None" = None,
    lead: "str | None" = None,
    home: "str | Path | None" = None,
    linger_s: float = 600,
) -> dict:
    """Makes the pictures small with each method and opens the page. Returns {"url", "id", "page_file", "refused"}, and "notes" if something was left out.

    "refused" says, for each method, which pictures it refused and why. The data of the page says too whether pixel again will make a new round ("again"). The server lives on its own, so the page stays open after this call
    and after the session. A page of the same comparison that is open and answers is returned as it is; one that is marked open and whose
    server is gone is closed as cancelled, and the new page starts from its draft. Nothing is written in the style.

    With --round the family is the one of the round (a different one is refused) and the style the one its pictures were drawn with (pictures of
    another style are left out with a note that says how many and which, and it is refused only if none is left; pictures that say no style, as those of a round made from a folder, take the style that is given), and the settings are those that pixel again would use for
    each picture. It is refused if the reduce step is off for every picture, because a choice of method would then change nothing. Of two that
    open the same comparison at once, the second waits and is given the page of the first. The same pictures with other settings, or the same
    names with other pictures in the files, are another comparison; what a person chose in the style is not part of the settings that tell comparisons apart. A page that is
    open for the same pictures and another comparison (the settings changed) is closed when the new one opens, and the new one starts from its draft where it fits.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    if bool(round_name) == bool(files):
        raise MethodsError("say the pictures with --round (a round) or with --in (files of the project), one of the two.")
    if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= LARGEST_MOST:
        raise MethodsError(f"--most must be a whole number from 1 to {LARGEST_MOST}.")
    if family is not None and (not family.strip() or "\0" in family):
        raise MethodsError("the family is not a name.")
    _style_path(project, style)
    home.mkdir(parents=True, exist_ok=True)
    asked = json.dumps([os.path.normcase(str(project)), style, family, round_name, list(files or [])])
    with _opening(home / f"opening-methods-{hashlib.sha256(asked.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}"):
        return _open_alone(project, style, family, round_name, list(files or []), most, title, lead, home, linger_s)


def _open_alone(project: Path, style: str, family: "str | None", round_name: "str | None", files: "list[str]", most: int, title: "str | None", lead: "str | None", home: Path, linger_s: float) -> dict:
    """open_page() for who holds the lock of what was asked."""
    notes: "list[str]" = []
    if round_name:
        found, round_family = _from_round(project, round_name)
        if family is not None and family != round_family:
            raise MethodsError(f"the round {round_name} is of the family {round_family}, not {family}: a method chosen for {family} would not change this round.")
        family = round_family
        other = [picture for picture in found if picture.get("style") not in (None, style)]
        if other:
            drawn_with = sorted({picture["style"] for picture in other})
            found = [picture for picture in found if all(picture is not left for left in other)]
            if not found:
                raise MethodsError(
                    f"the pictures of the round {round_name} were drawn with the style {', '.join(drawn_with)}, not {style}: pixel again uses the settings of the style a picture was drawn with, "
                    f"so a method chosen here for {style} would not change them."
                )
            notes.append(f"{len(other)} {'picture' if len(other) == 1 else 'pictures'} left out: drawn with the style {', '.join(drawn_with)}, not {style}, and pixel again uses the settings of the style a picture was drawn with (compare them with --style {drawn_with[0]})")
    else:
        found = _from_files(project, files)
    if len(found) > most:
        notes.append(f"only the first {most} of {len(found)} pictures are compared" + (f" (--most raises it, up to {LARGEST_MOST})" if most < LARGEST_MOST else ""))
    chosen = _checked(found[:most])
    groups = _groups(project, style, family, chosen, notes)
    reducing = [group for group in groups if pixel.reduces(group["settings"])]
    if not reducing:
        raise MethodsError(
            f'the reduce step is off for these pictures, so a method chosen here would change nothing: turn it on in the style {style} (or in a recipe), for example "pixel": {{"size": {{"height": 32}}, "steps": {{"reduce": true}}}}.'
            + (" If it is on for one family only, give --family." if family is None else "")
        )
    left_out = [picture for group in groups if group not in reducing for picture in group["pictures"]]
    if left_out:
        notes.append(f"{len(left_out)} {'picture' if len(left_out) == 1 else 'pictures'} left out ({', '.join(picture['subject'] for picture in left_out)}): the reduce step is off for {'it' if len(left_out) == 1 else 'them'}, so a method chosen here would not change {'it' if len(left_out) == 1 else 'them'}")
    chosen = [picture for picture in chosen if all(picture is not other for other in left_out)]
    # What a person chose in the style (methods) is not part of the identity: answering another comparison must not turn this one into a new page.
    key = json.dumps(
        [style, family, round_name, [[picture["id"], picture["digest"], picture["subject"], picture.get("recipe")] for picture in chosen], [{name: value for name, value in group["settings"].items() if name != "methods"} for group in reducing]],
        sort_keys=True,
    )
    compare_id = _compare_id(project, home, key)
    # What was asked is not always what was found (the family may come from the round), so whoever opens the same comparison waits here too, under the name that the comparison has.
    with _opening(home / f"opening-methods-id-{compare_id}"):
        return _open_found(project, style, family, round_name, chosen, groups, reducing, notes, compare_id, title, lead, home, linger_s)


def _replaced(project: Path, home: Path, style: str, family: "str | None", round_name: "str | None", chosen: "list[dict]", compare_id: str) -> "list[tuple[Path, dict]]":
    """The pages that are open for these very pictures (the same style, family, round and what the pictures hold) but another comparison, as the settings are other: the new page takes their place."""
    wanted = [[picture["id"], picture["digest"]] for picture in chosen]
    found = []
    for path, page in review._pages(project, home):
        other = _id_of(page)
        if page["kind"] != KIND or page["state"] != "open" or other is None or other == compare_id:
            continue
        try:
            view = read(project, other)
            folder = page_folder(project, other)
            held = [[subject["id"], hashlib.sha256((folder / subject["original"]).read_bytes()).hexdigest()] for subject in view["subjects"] if not inside.is_link(folder / subject["original"])]
        except (MethodsError, OSError, formats.FormatError, KeyError):
            continue
        if (view["style"], view.get("family"), view.get("round")) == (style, family, round_name) and held == wanted and review._alive(page):
            found.append((path, page))
    return found


def _cancel_page(path: Path, page: dict) -> None:
    """Closes a page that is open, as its person would (its server says so in its file), and its draft stays. If its server does not answer, the file is marked."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a page is on this machine, whatever the proxy says
    with contextlib.suppress(OSError, ValueError, KeyError, urllib.error.URLError):
        with opener.open(page["url"] + "api/state", timeout=review.ALIVE_WAIT_S) as answer:
            seen = json.loads(answer.read())
        if seen.get("page") == page["id"] and seen.get("state") == "open":
            request = urllib.request.Request(page["url"] + "api/cancel", data=json.dumps({"code": seen["code"]}).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
            opener.open(request, timeout=review.ALIVE_WAIT_S).close()
    with contextlib.suppress(OSError, formats.FormatError):
        now = formats.read(path, "page")
        if now["state"] == "open":
            formats.write(path, "page", {**now, "state": "cancelled", "updated": formats.timestamp()})


def _open_found(project: Path, style: str, family: "str | None", round_name: "str | None", chosen: "list[dict]", groups: "list[dict]", reducing: "list[dict]", notes: "list[str]", compare_id: str, title: "str | None", lead: "str | None", home: Path, linger_s: float) -> dict:
    """The rest of open_page(), for who holds the lock of this comparison: the page of it that is open, or a new one."""
    answers = page_folder(project, compare_id) / "answers.json"
    gone = []
    for path, page in review._pages(project, home):
        if page["kind"] == KIND and page["state"] == "open" and review._same(page["answers"], answers):
            if review._alive(page):
                try:
                    view = read(project, compare_id)
                except (MethodsError, OSError):  # its folder was deleted while the page was open: what it serves is not there any more
                    gone.append((path, page))
                    continue
                return {"url": page["url"], "id": page["id"], "page_file": str(path), "refused": view.get("refused", {}), **({"notes": view["notes"]} if view.get("notes") else {})}
            gone.append((path, page))
    replaced = _replaced(project, home, style, family, round_name, chosen, compare_id)
    chosen = _staged(project, compare_id, chosen)
    made = inside.place(project, folder_of(project, compare_id) / "made")
    allowed = trust.allowed(project, home)
    parts = []
    try:
        for number, group in enumerate(reducing, 1):
            wanted = [picture for picture in chosen if any(picture["id"] == one["id"] for one in group["pictures"])]
            parts.append((pixel.compare(project, style, family, group["subject"], [picture["path"] for picture in wanted], made / f"g{number}", home, allowed, recipe=group["recipe"]), wanted))
    except (pixel.PixelError, formats.FormatError, recipes.RecipeError, rounds.RoundError, locks.Busy) as error:
        raise MethodsError(str(error)) from None
    result = _merged(parts)
    if not any(done["files"] for done in result["methods"].values()):
        why = "; ".join(f"{name}: {text}" for name, text in result["skipped"].items())
        refused_all = "; ".join(f"{name}: {text}" for done in result["methods"].values() for name, text in done["refused"].items())
        raise MethodsError("no method made a picture" + (f" ({why})" if why else "") + (f" ({refused_all})" if refused_all else "") + ".")
    sizes = {json.dumps(group["settings"].get("size"), sort_keys=True) for group in reducing}
    size = reducing[0]["settings"].get("size") if len(sizes) == 1 and isinstance(reducing[0]["settings"].get("size"), dict) else None
    title = title or "Which method of reduction?"
    again = False
    if round_name:  # worked out now, from what the round and the settings say, so that the sent page promises a new round only if there will be one
        with contextlib.suppress(OSError, ValueError, KeyError):
            again = _effects(project, {"round": round_name, "family": family, "style": style, "subjects": []}, "")[0]
    _, notes = _build(project, compare_id, style=style, family=family, round_name=round_name, chosen=chosen, result=result, size=size, title=title, lead=lead, notes=notes, again=again)
    draft = review._draft_of(home, [page["id"] for _, page in gone] + [page["id"] for _, page in replaced])
    command = [sys.executable, "-m", "keepcool.methods", "serve", compare_id, "--title", title, "--project", str(project), "--home", str(home), "--linger-s", str(linger_s)]
    if draft is not None:
        command += ["--draft-from", str(draft)]
    opened = review._launch(command, home / "logs" / f"compare-{compare_id}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log")
    if draft is not None:
        # The new page keeps the draft too, in case this server is also lost before the person changes anything.
        with contextlib.suppress(OSError, formats.FormatError):
            old = formats.read(draft, "draft")
            formats.write(home / "drafts" / f"{opened['id']}.json", "draft", {"page": opened["id"], "revision": 1, "saved": old["saved"], "draft": old["draft"]})
    for path, page in gone:
        with contextlib.suppress(OSError, formats.FormatError):
            now = formats.read(path, "page")
            if now["state"] == "open":
                formats.write(path, "page", {**now, "state": "cancelled", "updated": formats.timestamp()})
    for path, page in replaced:
        _cancel_page(path, page)
    return {**opened, "refused": read(project, compare_id).get("refused", {}), **({"notes": notes} if notes else {})}


def _serve(project: "str | Path", compare_id: str, *, title: str, home: "Path | None", linger_s: float, draft_from: "str | None") -> int:
    """The process of the server of a page that is open: what open_page starts."""
    draft = None
    if draft_from:
        try:
            draft = formats.read(draft_from, "draft")["draft"]
        except (OSError, formats.FormatError) as error:
            print(f"keepcool: the draft to start from cannot be read: {error}", file=sys.stderr)
            return 1
    return run(MethodsServer(view=read(project, compare_id), compare_id=compare_id, project=project, title=title, home=home, linger_s=linger_s, draft=draft))


# What is waiting, and collecting it


def _id_of(page: dict) -> "str | None":
    """The id of the comparison a page file belongs to, from where its answers are; None if they are not where a comparison puts them."""
    folder = Path(page["answers"]).parent
    name = folder.parent.name
    if folder.name != "page" or not name.startswith("compare-") or not _ID.match(name[len("compare-") :]):
        return None
    return name[len("compare-") :]


def waiting(project: "str | Path", home: "str | Path | None" = None) -> "list[dict]":
    """The comparisons of this project whose page was answered and whose answers have not been collected, the oldest answer first.

    One whose folder was deleted cannot be collected: it is closed, and not listed.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    found = []
    for path, page in review._pages(project, home):
        if page["kind"] != KIND or _id_of(page) is None or not _to_collect(page):
            continue
        if not _there(page):
            _closed_as_gone(path)
            continue
        found.append({"id": _id_of(page), "title": page["title"], "sent": review._answers_time(page), "answers": page["answers"]})
    return sorted(found, key=lambda entry: entry["sent"] or "")


def collect(project: "str | Path", compare_id: "str | None" = None, home: "str | Path | None" = None) -> dict:
    """Keeps in the style what the answers chose, and says what was chosen. Returns {"collected": [...], "problems": [...]}.

    With an id, that comparison: one that was collected already, is still open or was closed with no answer is refused, and so are answers
    that are not what its page offered, with nothing changed. Without it, every comparison that is waiting, the oldest answer first so that
    the latest one is the one that stays, and what fails is told under "problems" and left as it was. Two collectors at the same time do the work once.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    if compare_id is not None:
        return {"collected": [_collect_id(project, _checked_id(compare_id), home)], "problems": []}
    done: "dict[str, list]" = {"collected": [], "problems": []}
    for entry in waiting(project, home):
        try:
            done["collected"].append(_collect_id(project, entry["id"], home))
        except (OSError, ValueError, TimeoutError) as error:
            done["problems"].append({"id": entry["id"], "problem": f"{entry['id']}: {error}"})
    return done


def _collect_id(project: Path, compare_id: str, home: Path) -> dict:
    answers_file = page_folder(project, compare_id) / "answers.json"
    of_this = [(path, page) for path, page in review._pages(project, home) if page["kind"] == KIND and review._same(page["answers"], answers_file)]
    sent = [path for path, page in of_this if _to_collect(page)]
    if sent and not _there(formats.read(sent[-1], "page")):
        _closed_as_gone(sent[-1])
        raise MethodsError(f"the folder of the comparison {compare_id} was deleted, so its answers cannot be applied: its page was closed.")
    view = read(project, compare_id)
    if not sent:
        states = sorted({page["state"] for _, page in of_this})
        if "collected" in states:
            raise MethodsError(f"{compare_id} was collected already: nothing was changed.")
        if "open" in states:
            raise MethodsError(f"the page of {compare_id} is still open: nothing was sent yet.")
        raise MethodsError(f"no page of {compare_id} was sent" + (f" (it ended as {', '.join(states)})." if states else "."))
    path = sent[-1]
    with locks.alone(path):
        page = formats.read(path, "page")
        if not _to_collect(page):
            raise MethodsError(f"{compare_id} was collected already: nothing was changed.")
        told = _collect_one(project, compare_id, view, answers_file)
        formats.write(path, "page", {**page, "state": "collected", "updated": formats.timestamp()})
    return told


def _effects(project: Path, view: dict, method: str) -> "tuple[bool, list[str], str | None]":
    """What the choice of a method would do to the pictures of this comparison, as the next drawing of them would find it.

    Returns whether pixel again can make a round of them small with the reduce step on (always False for a comparison of files, which is not a
    round), what still wins over the choice for some of them, and why pixel again could not work, if it could not.
    """
    family, style = view.get("family"), view["style"]
    if view.get("round"):
        try:
            document = rounds.read(project / "keepcool" / "rounds" / view["round"])
        except (OSError, ValueError):
            return False, [], f"the round {view['round']} cannot be read"
        family = document["family"]
        items = []
        for item in document["items"]:
            origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
            if item.get("frames") or not isinstance(item.get("file"), str) or Path(item.get("large") or item["file"]).suffix.lower() not in rounds.LARGE_SUFFIXES:
                continue
            recipe = (origin.get("recipe") or {}).get("name") if isinstance(origin.get("recipe"), dict) else None
            items.append((item["subject"], origin.get("style") if isinstance(origin.get("style"), str) else None, recipe))
    else:
        items = [(subject["name"], style, None) for subject in view["subjects"]]
    reducing, wins = 0, {}
    for subject, item_style, recipe in items:
        try:
            settings, _ = pixel.settings_for(project, item_style, family, subject, recipe)
        except pixel.PixelError:
            continue
        if not pixel.reduces(settings):
            continue
        reducing += 1
        chosen = pixel.chosen_method(settings, family)
        if chosen != method:
            wins.setdefault(chosen, []).append(subject)
    overridden = [
        f"{', '.join(subjects[:5])}{' and more' if len(subjects) > 5 else ''}: other settings (a recipe, or the choice of the family) still say \"{chosen}\", and they win over the choice"
        if chosen
        else f"{', '.join(subjects[:5])}{' and more' if len(subjects) > 5 else ''}: the settings do not use the choice"
        for chosen, subjects in wins.items()
    ]
    if not view.get("round"):
        return False, overridden, None
    if not reducing:
        return False, overridden, 'pixel again would find the reduce step off for every picture of the round (the items say which style and recipe they come from, and a round made from a folder says neither): turn it on in the style or the recipe, for example "steps": {"reduce": true}'
    return True, overridden, None


def _collect_one(project: Path, compare_id: str, view: dict, answers_file: Path) -> dict:
    received = formats.read(answers_file, "answers")
    answers = received["answers"]
    problem = answer_problem(view, answers)
    if problem:
        raise MethodsError(f"the answers of {compare_id} are not what its page offers, so nothing was applied: {problem}")
    told: dict = {"id": compare_id, "style": view["style"], "family": view.get("family"), "round": view.get("round"), "sent": received["sent"], "decision": answers["decision"], "note": answers.get("note")}
    if answers["decision"] == "none":
        told["next"] = None
        return told
    family = view.get("family") if answers["scope"] == "family" else None
    try:
        # For the whole style, the method the family has of its own goes too: the person was looking at that family, which would otherwise go on with it.
        kept = pixel.choose(project, view["style"], answers["method"], family, clear_family=view.get("family") if family is None else None)
    except (pixel.PixelError, formats.FormatError, recipes.RecipeError, locks.Busy, OSError) as error:  # an Outside is an OSError
        raise MethodsError(f"the method {answers['method']} could not be kept in the style {view['style']}, and nothing was changed: {error}") from None
    told.update(method=answers["method"], scope=answers["scope"], chosen=kept)
    try:
        works, overridden, why = _effects(project, view, answers["method"])
    except (OSError, ValueError, KeyError):  # what the style says now could not be read: the choice is kept, and the next step is not promised
        works, overridden, why = False, [], "what the style and the recipes say now could not be read" if view.get("round") else None
    if overridden:
        told["overridden"] = overridden
    told["next"] = f"pixel again --round {view['round']}" if works else None
    if view.get("round") and not works:
        told["why_no_next"] = why
    return told


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """Opens the page that compares the methods, says what is waiting, or collects the answers."""
    parser = argparse.ArgumentParser(prog="python kc.py methods", description="The page where the methods of reduction to pixel art are compared, and its answers.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("open", "makes the pictures small with each method and opens the page, as a server of its own"),
        ("waiting", "lists the comparisons whose page was answered and not collected yet"),
        ("collect", "keeps the method that was chosen in the style, and says what was chosen"),
        ("serve", argparse.SUPPRESS),  # what open starts: not for people
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "open":
            one.add_argument("--style", required=True, help="the style whose settings make the pictures small")
            one.add_argument("--family", help="the family of the pictures")
            group = one.add_mutually_exclusive_group(required=True)
            group.add_argument("--round", help="a round: the large version of its items is compared")
            group.add_argument("--in", dest="inputs", action="append", help="a picture of the project; may be repeated")
            one.add_argument("--most", type=int, default=DEFAULT_MOST, help=f"at most this many pictures (default {DEFAULT_MOST})")
            one.add_argument("--title", help="the title of the page")
            one.add_argument("--lead", help="a line under the title that says what is asked")
        if action == "collect":
            one.add_argument("--id", help="the comparison; without it, every one that is waiting")
        if action == "serve":
            one.add_argument("id", help="the comparison")
            one.add_argument("--title", required=True, help="the title of the page")
            one.add_argument("--draft-from", help="a draft file of an earlier page of this comparison: its draft is where this page starts")
        if action in ("open", "serve"):
            one.add_argument("--linger-s", type=_seconds, default=600, help="seconds the server stays after the page closes")
    options = parser.parse_args(arguments)
    home = Path(options.home) if options.home else None
    try:
        if options.action == "serve":
            return _serve(options.project, options.id, title=options.title, home=home, linger_s=options.linger_s, draft_from=options.draft_from)
        if options.action == "open":
            print(json.dumps(open_page(options.project, options.style, family=options.family, round_name=options.round, files=options.inputs, most=options.most, title=options.title, lead=options.lead, home=home, linger_s=options.linger_s)))
        elif options.action == "waiting":
            print(json.dumps(waiting(options.project, home)))
        else:
            done = collect(options.project, options.id, home)
            print(json.dumps(done))
            for problem in done["problems"]:
                print(f"keepcool: {problem['problem']} (left as it was)", file=sys.stderr)
            return 1 if done["problems"] else 0
    except (OSError, ValueError) as error:  # FormatError, MethodsError, PixelError and RecipeError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
