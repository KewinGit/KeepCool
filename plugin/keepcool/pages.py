"""Puts together the page of a round, in the folder of the round itself.

The page is plain HTML and JavaScript, copied from the pages folder of the plugin next to the pictures,
plus data.json: the round, the words of its head and the preferences the project has declared under
"pages" in keepcool.json:

    "pages": {"language": "it", "reasons": ["dull glass", "stick shape"]}

The same folder is then served by keepcool.pageserver.

Standard library only.
"""

from __future__ import annotations

from pathlib import Path

from . import formats, inside, rounds

ASSETS = Path(__file__).resolve().parent / "pages"

#: The rounds this version has a page for.
KINDS = ("choose", "explore", "verdict")


def preferences(project: "str | Path") -> dict:
    """The "pages" part of keepcool.json. Empty, if the project has not declared any."""
    path = Path(project) / "keepcool" / "keepcool.json"
    return formats.read(path, "config").get("pages", {}) if path.is_file() else {}


def _without_picture(entry: dict) -> dict:
    """A redone sound is listed with its words and no file: there is nothing to look at."""
    if entry.get("type") != "audio":
        return entry
    return {name: value for name, value in entry.items() if name not in ("file", "frames")}


def build(
    project: "str | Path",
    folder: "str | Path",
    *,
    title: str,
    lead: "str | None" = None,
    language: "str | None" = None,
    places: "dict | None" = None,
    checks: "dict | None" = None,
    redone: "list | None" = None,
    sounds: "dict | None" = None,
    earlier: "dict | None" = None,
) -> Path:
    """Writes the page of a round into its folder, which is returned ready to be served.

    checks is {"<item id>": [{"text": ..., "frame": ...}]}: what the checks of the rules found. redone
    lists what was redone before the person saw it; if it is not given, it is what the round says. earlier is, for a round that corrects another, how many sounds of each series are approved already (approvals.series_so_far), which count towards the N. sounds is what soundpage.prepare made of the
    sounds of the round (their measures and the listening copies, or why there are none): the page shows it next to each sound.
    """
    project = Path(project).resolve()
    folder = inside.place(project, folder)
    document = rounds.read(folder)
    if document["kind"] not in KINDS:
        raise rounds.RoundError(f'there is no page yet for a round of kind "{document["kind"]}".')
    wanted = preferences(project)
    reasons = wanted.get("reasons", [])
    if not isinstance(reasons, list) or not all(isinstance(reason, str) and reason.strip() for reason in reasons):
        raise rounds.RoundError('"reasons" under "pages" in keepcool.json must be a list of texts.')
    view: dict = {
        "title": title,
        "project": project.name,
        "language": language or wanted.get("language") or "en",
        "round": document,
        "reasons": reasons,
    }
    if lead:
        view["lead"] = lead
    redone = [_without_picture(entry) for entry in (document.get("redone", []) if redone is None else redone)]
    for name, value in (("places", places), ("checks", checks), ("redone", redone), ("sounds", sounds), ("earlier", earlier)):
        if value:
            view[name] = value
    from . import beforeafter  # here, not at the top: beforeafter reaches pixel and trust, which use this module

    try:  # pictures drawn again beside approved ones, whose combination a person decided already: the page shows the pairs and does not ask again
        decided = beforeafter.decided_for_items(project, document.get("family"), document["items"])
    except (formats.FormatError, OSError):
        decided = None
    if decided:
        view["decided"] = decided
    for asset in sorted(ASSETS.iterdir()):
        if asset.is_file():
            inside.copy(project, asset, folder / asset.name)
    formats.write(inside.place(project, folder / "data.json"), "view", view)
    return folder
