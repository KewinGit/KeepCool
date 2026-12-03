"""Scenes: where an item is shown in its place, next to the graphics the project already has.

A scene is a file of the project, keepcool/scenes/<name>.json, of one of three types:

    {"type": "image", "file": "art/meadow.png", "x": 120, "y": 90, "scale": 1, "anchor": "bottom"}
        a still picture, the point of it where the item stands, and how much larger the item is drawn;
        the anchor says which part of the item is on the point: its bottom centre, its centre, its corner
    {"type": "row", "files": ["art/ring.png", "art/coin.png"], "position": 1, "gap": 4}
        the item in a row of pictures that exist already, at that position
    {"type": "command", "command": "draw-in-meadow"}
        a command of the project, declared in keepcool.json, that draws the result: it finds the round in
        {round} (and KEEPCOOL_ROUND) and writes <item id>.png, or a moving <item id>.gif, into {out}

The scene of an item is the one named in its "scene" or, without it, the one that keepcool.json gives to
the family: "scenes": {"potions": "belt"}. Files are named from the root of the project.

The pictures of a scene are copied into the round, and the page puts the item among them: that way an
animation moves in its place too.

Standard library only.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Callable

from . import formats, pictures, rounds, votes
from .rounds import RoundError


def places(project: "str | Path", folder: "str | Path", allowed: "Callable[[dict], bool]" = lambda command: False) -> dict:
    """Where each item of a round is shown, by its id, ready for the page. Items without a scene are not there."""
    project, folder = Path(project).resolve(), Path(folder).resolve()
    document = rounds.read(folder)
    path = project / "keepcool" / "keepcool.json"
    config = formats.read(path, "config") if path.is_file() else {}
    families = config.get("scenes", {})
    wanted: "dict[str, list[dict]]" = {}
    for item in document["items"]:
        name = item.get("scene") or families.get(document["family"])
        if name and item["type"] != "audio":
            if not isinstance(name, str) or rounds.slug(name) != name:
                raise RoundError(f"{name!r} is not the name of a scene: lowercase letters, digits and dashes.")
            wanted.setdefault(name, []).append(item)
    found: dict = {}
    for name, items in wanted.items():
        found.update(_places_in(name, items, project, folder, config, allowed))
    return found


def _places_in(name: str, items: "list[dict]", project: Path, folder: Path, config: dict, allowed: "Callable[[dict], bool]") -> dict:
    """The places of the items that share a scene."""
    path = project / "keepcool" / "scenes" / f"{name}.json"
    if not path.is_file():
        raise RoundError(f'the scene "{name}" is not there: {path.relative_to(project).as_posix()}.')
    scene = formats.read(path, "scene")
    try:
        if scene["type"] == "image":
            place = _image(name, scene, project, folder)
        elif scene["type"] == "row":
            place = _row(name, scene, project, folder)
        else:
            return _drawn(name, scene, items, project, folder, config, allowed)
    except RoundError as error:
        raise type(error)(f'the scene "{name}": {error}') from None  # a command not approved goes on being that
    return {item["id"]: place for item in items}


def _image(name: str, scene: dict, project: Path, folder: Path) -> dict:
    if "file" not in scene or "x" not in scene or "y" not in scene:
        raise RoundError('an image needs "file", "x" and "y"')
    scale = scene.get("scale", 1)
    if not 0 < scale <= 64:
        raise RoundError('"scale" must be more than 0 and at most 64')
    return {"type": "image", "file": _copied(name, scene["file"], project, folder), "x": scene["x"], "y": scene["y"], "scale": scale, "anchor": scene.get("anchor", "bottom")}


def _row(name: str, scene: dict, project: Path, folder: Path) -> dict:
    files = scene.get("files")
    if not files or not all(isinstance(file, str) for file in files):
        raise RoundError('a row needs "files", a list of names')
    position, gap = scene.get("position", len(files)), scene.get("gap", 4)
    if not 0 <= position <= len(files):
        raise RoundError(f'"position" must be from 0 to {len(files)}')
    if not 0 <= gap <= 1000:
        raise RoundError('"gap" must be from 0 to 1000')
    return {"type": "row", "files": [_copied(name, file, project, folder) for file in files], "position": position, "gap": gap}


def _drawn(name: str, scene: dict, items: "list[dict]", project: Path, folder: Path, config: dict, allowed: "Callable[[dict], bool]") -> dict:
    """What a command of the project draws: one file for each item it wants to show."""
    command = config.get("commands", {}).get(scene.get("command"))
    if command is None:
        raise RoundError(f"it uses the command {scene.get('command')!r}, which keepcool.json does not declare")
    found: dict = {}
    with tempfile.TemporaryDirectory(dir=folder, prefix=".scene-") as made:
        out = Path(made).resolve()
        rounds.run_command(command, project, out, allowed, round=str(folder))
        for item in items:
            if not votes.is_name(item["id"]):
                raise RoundError(f"{item['id']!r} is not the id of an item: lowercase letters, digits and dashes.")
            for suffix in (".png", ".gif"):
                path = out / f"{item['id']}{suffix}"
                if path.is_file() and not path.is_symlink():
                    found[item["id"]] = _kept(path, folder / "places" / name, item["id"], folder)
                    break
    return found


def _kept(path: Path, target: Path, identifier: str, folder: Path) -> dict:
    """A drawn file, copied into the round. A GIF that moves is taken apart, like everywhere else."""
    data = path.read_bytes()
    if pictures.kind_of(data[:2048]) != path.suffix[1:]:
        raise RoundError(f"{path.name}: the name says {path.suffix[1:]}, the content does not")
    target.mkdir(parents=True, exist_ok=True)
    try:
        frames = pictures.read_gif(data) if path.suffix == ".gif" else []
    except pictures.PictureError as error:
        raise RoundError(f"{path.name}: {error}") from None
    (target / path.name).write_bytes(data)
    place: dict = {"type": "drawn", "file": (target / path.name).relative_to(folder).as_posix()}
    if len(frames) > 1:
        place["frames"] = []
        (target / identifier).mkdir(exist_ok=True)
        for position, (picture, ms) in enumerate(frames):
            one = target / identifier / f"{position:03d}.png"
            one.write_bytes(pictures.write_png(picture))
            place["frames"].append({"file": one.relative_to(folder).as_posix(), "ms": ms})
    return place


def _copied(name: str, file: str, project: Path, folder: Path) -> str:
    """A picture of the project, copied into the round; its name there."""
    if not file.strip() or "\0" in file or ":" in file or file.startswith(("/", "\\")):
        raise RoundError(f"{file!r}: a file is named from the root of the project")
    path = (project / file.replace("\\", "/")).resolve()
    if not path.is_relative_to(project) or not path.is_file():
        raise RoundError(f"{file}: there is no such file in the project")
    kind = rounds.FILES.get(path.suffix.lower())
    if kind is None or kind[1] != "image":
        raise RoundError(f"{file}: not a picture")
    with open(path, "rb") as opened:
        if pictures.kind_of(opened.read(2048)) != kind[0]:
            raise RoundError(f"{file}: the name says {kind[0]}, the content does not")
    target = folder / "places" / name / f"{rounds.slug(path.relative_to(project).with_suffix('').as_posix())}{path.suffix.lower()}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)
    return target.relative_to(folder).as_posix()
