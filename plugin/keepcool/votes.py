"""From the answers of a page to the votes of a round, in the project.

The votes of a round are one file, keepcool/votes/<round>.json, that goes into git. It has every item of
the round with what the person said of it, which may be nothing, and where the item came from, because
the round itself is not in git and may be cleaned away. An item is:

    {"id": ..., "type": ..., "subject": ..., "choice": "like" | "reject" | "almost", "approved": true,
     "reasons": [...], "almost": {"marks": [...], "text": ..., "reasons": [...], "frame": ...},
     "frames": [{"frame": ..., "note": ...}], "note": ..., "thumbnail": "<round>/<id>.png", "origin": {...}}

with only the fields that say something. The "hypotheses" on the rejects are written later, by Claude,
and stay apart from what the person said.

The answers of a round that holds pictures drawn again beside approved ones (an origin that says "compare") may also say "change": "kept" or
"rejected", the one answer about the new combination of model files, workflow and ComfyUI. It is checked here and recorded when the answers are
collected (review.py, beforeafter.record); the votes file does not repeat it.

Of each reject a small picture is kept next to the votes, unless keepcool.json says "thumbnails": false. Of
what is almost right, a copy with the marks drawn on it goes into the round, in marked/<id>.png, for who has
to correct it: "marked" in the vote says where.

Standard library only.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import formats, inside, pictures, rounds

CHOICES = ("like", "reject", "almost")
LONGEST_TEXT = 4000


class VotesError(ValueError):
    """The answers are not those of this round, or not written as a page writes them."""


def is_name(name: Any) -> bool:
    """Whether a round or an item is named as a round names them: a slug, with the number that tells two of a name apart at the end.

    Names go into the paths of files, so anything else (a path, a NUL, a name that is not a text) is not one.
    """
    if not isinstance(name, str) or not name:
        return False
    base = re.sub(r"-\d+$", "", name)
    return rounds.slug(name) == name or (bool(base) and rounds.slug(base) == base)


def _refuse_names(document: dict) -> None:
    """The round file may have been written by hand: its names stay out of paths unless they are plain, none is there twice, and its frames are lists of files."""
    if not is_name(document["round"]):
        raise VotesError(f"{document['round']!r} is not the name of a round: lowercase letters, digits and dashes.")
    seen: "set[str]" = set()
    for item in document["items"]:
        if not is_name(item.get("id")):
            raise VotesError(f"{item.get('id')!r} is not the id of an item: lowercase letters, digits and dashes.")
        if item["id"] in seen:
            raise VotesError(f"{item['id']!r} is the id of an item twice in this round.")
        seen.add(item["id"])
        frames = item.get("frames", [])
        if not isinstance(frames, list) or not all(isinstance(frame, dict) and isinstance(frame.get("file"), str) for frame in frames):
            raise VotesError(f"the item {item['id']!r} has frames that are not a list of files.")


def compared(items: "list[dict]") -> "list[dict]":
    """The items that were drawn again to be shown next to an approved picture: their origin says "compare"."""
    return [item for item in items if isinstance(item.get("origin"), dict) and isinstance(item["origin"].get("compare"), dict)]


def write(project: "str | Path", folder: "str | Path", answers_file: "str | Path | None" = None) -> Path:
    """Writes the votes of a round from its answers. FileExistsError if the round has been voted already."""
    project = Path(project).resolve()
    folder = inside.place(project, folder)
    document = rounds.read(folder)
    _refuse_names(document)
    received = formats.read(answers_file or folder / "answers.json", "answers")
    said = _checked(received["answers"], document)
    target = inside.place(project, project / "keepcool" / "votes" / f"{document['round']}.json")
    if target.exists():
        raise FileExistsError(f"{target}: this round has been voted already.")
    votes: dict = {"round": document["round"], "kind": document["kind"], "family": document["family"], "sent": received["sent"]}
    if received["answers"].get("note"):
        votes["note"] = received["answers"]["note"]
    votes["items"] = []
    for item in document["items"]:
        entry = {name: item[name] for name in ("id", "type", "subject", "title") if name in item}
        entry.update(said.get(item["id"], {}))
        if entry.get("choice") == "reject" and _wants_thumbnails(project):
            frames = entry.get("frames", [])
            small = rounds.thumbnail(folder, item, frames[0]["frame"] if frames else 0)
            if small:
                path = target.with_suffix("") / f"{item['id']}.png"
                inside.write(project, path, small)
                entry["thumbnail"] = path.relative_to(target.parent).as_posix()
        if entry.get("choice") == "almost":
            marked = _marked(project, folder, item, entry.get("almost", {}))
            if marked:
                entry["marked"] = marked
        if item.get("origin"):
            entry["origin"] = item["origin"]
        votes["items"].append(entry)
    votes["hypotheses"] = []
    formats.create(target, "votes", votes)
    return target


def _marked(project: Path, folder: Path, item: dict, almost: dict) -> "str | None":
    """Draws the marks on a copy of the picture, large enough to see them. None for what cannot be drawn here."""
    frames = item.get("frames", [])
    name = frames[almost.get("frame", 0)]["file"] if frames else item.get("file")
    if not name or not almost.get("marks"):
        return None
    try:
        path = (folder / name).resolve()
        if not isinstance(name, str) or not path.is_relative_to(folder.resolve()):
            return None
        picture = pictures.read(path.read_bytes())
    except (OSError, RuntimeError, ValueError, pictures.PictureError):
        return None
    times = max(1, 512 // max(picture.width, picture.height))
    target = folder / "marked" / f"{item['id']}.png"
    inside.write(project, target, pictures.write_png(pictures.draw_marks(pictures.enlarge(picture, times), almost["marks"])))
    return f"rounds/{folder.name}/marked/{target.name}"


def _wants_thumbnails(project: Path) -> bool:
    path = project / "keepcool" / "keepcool.json"
    return not path.is_file() or formats.read(path, "config").get("thumbnails", True)


def _checked(answers: dict, document: dict) -> "dict[str, dict]":
    """What was said of each item, by id. Anything a page would not have written is refused."""
    if answers.get("round") != document["round"]:
        raise VotesError(f"these are the answers of the round {answers.get('round')!r}, not of {document['round']!r}.")
    known = {item["id"]: item for item in document["items"]}
    entries = answers.get("items")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise VotesError('"items" must be a list of objects.')
    if not isinstance(answers.get("note", ""), str):
        raise VotesError('"note" must be a text.')
    if "change" in answers:
        if answers["change"] not in formats.CHANGE_DECISIONS:
            raise VotesError(f'"change" must be one of {", ".join(formats.CHANGE_DECISIONS)}.')
        if not compared(document["items"]):
            raise VotesError('"change" answers the question about redrawn pictures, and this round has none.')
    said: "dict[str, dict]" = {}
    for entry in entries:
        identifier = entry.get("id")
        if not isinstance(identifier, str) or identifier not in known:
            raise VotesError(f"the round has no item {identifier!r}.")
        if identifier in said:
            raise VotesError(f"there are two answers about {identifier!r}.")
        try:
            said[identifier] = _entry(entry, known[identifier])
        except VotesError as error:
            raise VotesError(f"{identifier}: {error}") from None
    return said


def _entry(entry: dict, item: dict) -> dict:
    """What was said of one item, with only the fields that say something."""
    kept: dict = {}
    choice = entry.get("choice")
    if choice is not None:
        if choice not in CHOICES:
            raise VotesError(f"{choice!r} is not a choice")
        kept["choice"] = choice
    if entry.get("approved"):
        if entry["approved"] is not True or choice != "like":
            raise VotesError("only what is liked can be approved")
        kept["approved"] = True
    if entry.get("reasons"):
        kept["reasons"] = _texts(entry["reasons"])
    if entry.get("almost") is not None:
        kept["almost"] = _almost(entry["almost"], item)
    if entry.get("note"):
        kept["note"] = _text(entry["note"])
    if entry.get("frames"):
        kept["frames"] = [_frame(flag, item) for flag in _objects(entry["frames"])]
    return kept


def _almost(almost: Any, item: dict) -> dict:
    """The marks drawn on an item that is almost right. Places go from 0 to 1 across the picture."""
    if not isinstance(almost, dict):
        raise VotesError('"almost" must be an object')
    marks = []
    for mark in _objects(almost.get("marks", [])):
        places: "dict[str, Any]" = {name: mark.get(name) for name in ("x0", "y0", "x1", "y1")}
        if mark.get("type") not in ("rectangle", "line") or not all(type(place) in (int, float) and 0 <= place <= 1 for place in places.values()):
            raise VotesError("a mark is a rectangle or a line inside the picture")
        marks.append({"type": mark["type"], **places})
    kept: dict = {"marks": marks}
    if almost.get("text"):
        kept["text"] = _text(almost["text"])
    if almost.get("reasons"):
        kept["reasons"] = _texts(almost["reasons"])
    if almost.get("frame") is not None:
        kept["frame"] = _position(almost["frame"], item)
    return kept


def _frame(flag: dict, item: dict) -> dict:
    kept: dict = {"frame": _position(flag.get("frame"), item)}
    if flag.get("note"):
        kept["note"] = _text(flag["note"])
    return kept


def _position(value: Any, item: dict) -> int:
    if type(value) is not int or not 0 <= value < len(item.get("frames", [])):
        raise VotesError(f"it has no frame {value!r}")
    return value


def _objects(value: Any) -> "list[dict]":
    if not isinstance(value, list) or not all(isinstance(element, dict) for element in value):
        raise VotesError("expected a list of objects")
    return value


def _texts(value: Any) -> "list[str]":
    if not isinstance(value, list):
        raise VotesError("expected a list of texts")
    return [_text(element) for element in value]


def _text(value: Any) -> str:
    if not isinstance(value, str) or len(value) > LONGEST_TEXT:
        raise VotesError(f"expected a text of at most {LONGEST_TEXT} characters")
    return value
