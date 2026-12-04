"""Describes an exported sheet for two tools that read sprite sheets: a Godot 4 SpriteFrames resource and Aseprite's sprite-sheet data.

Both are made from the document of the sheet (kind "sheet", see formats.py and export.py) and say the same thing as it does; nothing
here reads or writes a file, and the same document gives the same bytes.

Godot, <family>.tres. A text resource of type SpriteFrames: one animation for each animation of the sheet, named as the subject was written,
each frame an AtlasTexture that is a rectangle (one cell) of the sheet picture. The picture is named by its file name alone, so it is
found next to the resource wherever the folder is in the project. SpriteFrames shows a frame for "duration" / "speed" seconds, with
"speed" in frames per second: of an animation with frames of 100 ms each, speed is 10.0 and every duration 1.0. For each animation, the
speed is 1000 / g and the duration of a frame is its ms / g, where g is the greatest common divisor of the ms of its frames and of 1000
(so both are whole numbers, and duration / speed is the ms of the frame over 1000 up to the rounding of one division). The editor of
SpriteFrames does not take a speed above 120 (it shows 120, and changing the field would make every frame several times longer), so when
1000 / g is more than 120, which happens with frames of 83 ms or 42 ms, the speed is 10.0 and the duration of a frame is its ms / 100,
written with two decimals at most, which is the step the editor has. "loop" is the loop of the sheet. A resource that an earlier export
wrote keeps the uid in its header, so the scenes that name it by uid still find it. What SpriteFrames has no field for goes in the metadata of the resource, metadata/keepcool, which a script reads with
get_meta("keepcool"): the format and its version, the image, the cell, the origin in a cell, and for each animation its signals.

Aseprite, <family>.aseprite.json. The data Aseprite writes with --data, in its array variant (--format json-array): the frames come in a
list in a fixed order, which frameTags count in ("from" and "to" are positions in that list), where the hash variant keys frames by name
and leaves the order to the reader. A frame is the cell of the sheet it is in, with its duration; the animations follow one another in the
list, without the empty cells that complete a row, so a position in the list is not a cell: the rectangle of a frame says which cell it is.
There is one frame tag for each animation, direction "forward", and "repeat": "1" (Aseprite 1.3's text for a tag that plays once) when it
does not loop. The "filename" of a frame is its position in the list as text, "0", "1", ..., as Aseprite writes it with --filename-format
"{frame}", which is what readers that look frames up by number (Phaser's createFromAseprite) expect. Aseprite has no field for origin or
signals, so they go where it keeps free text and unknown fields are passed over: the tag's "data" is a JSON text {"loop": ..., "signals": [...]}
of its animation, and meta.keepcool is {"format", "version", "cell", "columns", "origin"} of the sheet.

Standard library only.
"""

from __future__ import annotations

import functools
import json
import math
import re
from typing import Any

#: What each format is called in the "formats" of the export section, and the file name it gets after the name of the family.
GODOT = "godot"
ASEPRITE = "aseprite"
SUFFIXES = {GODOT: ".tres", ASEPRITE: ".aseprite.json"}

_SHEET_FORMAT = "keepcool/sheet"


def _keepcool_fields(document: dict, version: int) -> dict:
    """What both files say of the sheet that their own fields have no place for, apart from the animations."""
    return {"format": _SHEET_FORMAT, "version": version, "image": document["image"], "cell": list(document["cell"]), "origin": list(document["origin"])}


def _value(value: Any) -> str:
    """A value as Godot's resource files write it: a text in quotes, true or false, whole numbers, arrays and dictionaries."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # the escapes of JSON are escapes of Godot's text too
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_value(key)}: {_value(item)}" for key, item in value.items()) + "}"
    raise TypeError(f"cannot write {type(value).__name__} in a Godot resource")


#: The most frames per second the editor of SpriteFrames takes in the field of the speed.
MOST_SPEED = 120


def speed_and_durations(ms: "list[int]") -> "tuple[int, list[str]]":
    """The speed (frames per second) and the durations, as the text they are written with, that make frame k last ms[k] milliseconds:
    duration / speed * 1000 == ms[k]. The speed is never more than MOST_SPEED."""
    step = math.gcd(functools.reduce(math.gcd, ms), 1000)
    if 1000 // step <= MOST_SPEED:
        return 1000 // step, [f"{one // step}.0" for one in ms]
    # Speed 10, so a duration is ms / 100, which two decimals say exactly ("0.83", "1.2", "1.0").
    return 10, [f"{one // 100}.{one % 100:02d}".removesuffix("0") for one in ms]


_UID = re.compile(r'^\[gd_resource [^\]\n]*? uid="(uid://[a-z0-9]+)"')


def godot_uid(content: bytes) -> "str | None":
    """The uid in the header of a resource, if it has one that looks like Godot's."""
    found = _UID.match(content.decode("utf-8", errors="replace").split("\n", 1)[0])
    return found.group(1) if found else None


def godot_resource(document: dict, version: int = 1, uid: "str | None" = None) -> bytes:
    """The SpriteFrames resource (text, Godot 4) of a sheet document; version is the version of the sheet format.

    uid is the uid of the resource as an earlier file had it (see godot_uid); it goes in the header as it was.
    """
    if uid is not None and not re.fullmatch(r"uid://[a-z0-9]+", uid):
        raise ValueError(f"{uid!r} is not a uid of Godot")
    marked = f' uid="{uid}"' if uid else ""
    width, height = document["cell"]
    columns = document["columns"]
    animations = document["animations"]
    cells = [frame["cell"] for animation in animations.values() for frame in animation["frames"]]
    lines = [
        f'[gd_resource type="SpriteFrames" load_steps={len(cells) + 2} format=3{marked}]',
        "",
        f'[ext_resource type="Texture2D" path={_value(document["image"])} id="1_sheet"]',
        "",
    ]
    for cell in cells:
        lines += [
            f'[sub_resource type="AtlasTexture" id="AtlasTexture_{cell}"]',
            'atlas = ExtResource("1_sheet")',
            f"region = Rect2({cell % columns * width}, {cell // columns * height}, {width}, {height})",
            "",
        ]
    entries = []
    for name, animation in animations.items():
        speed, durations = speed_and_durations([frame["ms"] for frame in animation["frames"]])
        frames = ", ".join(
            f'{{\n"duration": {duration},\n"texture": SubResource("AtlasTexture_{frame["cell"]}")\n}}'
            for frame, duration in zip(animation["frames"], durations)
        )
        loop = "true" if animation["loop"] else "false"
        entries.append(f'{{\n"frames": [{frames}],\n"loop": {loop},\n"name": &{_value(name)},\n"speed": {speed}.0\n}}')
    meta = {**_keepcool_fields(document, version), "animations": {name: {"signals": animation["signals"]} for name, animation in animations.items()}}
    lines += ["[resource]", "animations = [" + ", ".join(entries) + "]", f"metadata/keepcool = {_value(meta)}", ""]
    return "\n".join(lines).encode("utf-8")


def aseprite_data(document: dict, image_size: "tuple[int, int]", version: int = 1) -> bytes:
    """Aseprite's sprite-sheet data (JSON, array variant) of a sheet document, whose picture has the size (width, height)."""
    width, height = document["cell"]
    columns = document["columns"]
    frames: "list[dict]" = []
    tags = []
    for name, animation in document["animations"].items():
        first = len(frames)
        for frame in animation["frames"]:
            cell = frame["cell"]
            frames.append(
                {
                    "filename": str(len(frames)),
                    "frame": {"x": cell % columns * width, "y": cell // columns * height, "w": width, "h": height},
                    "rotated": False,
                    "trimmed": False,
                    "spriteSourceSize": {"x": 0, "y": 0, "w": width, "h": height},
                    "sourceSize": {"w": width, "h": height},
                    "duration": frame["ms"],
                }
            )
        data = json.dumps({"loop": animation["loop"], "signals": animation["signals"]}, ensure_ascii=False, separators=(",", ":"))
        tag = {"name": name, "from": first, "to": len(frames) - 1, "direction": "forward"}
        if not animation["loop"]:
            tag["repeat"] = "1"
        tags.append({**tag, "data": data})
    meta = {
        "app": "KeepCool",
        "version": "1",
        "image": document["image"],
        "format": "RGBA8888",
        "size": {"w": image_size[0], "h": image_size[1]},
        "scale": "1",
        "frameTags": tags,
        "keepcool": {**_keepcool_fields(document, version), "columns": columns},
    }
    del meta["keepcool"]["image"]  # meta.image says it
    return (json.dumps({"frames": frames, "meta": meta}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def is_godot_resource_of(content: bytes, image: str) -> bool:
    """True if these bytes are a resource written by godot_resource() for the sheet picture of this name (an earlier export, or this one saved by Godot)."""
    text = content.decode("utf-8", errors="replace")
    return text.startswith('[gd_resource type="SpriteFrames"') and "metadata/keepcool" in text and f'"format": "{_SHEET_FORMAT}"' in text and f'"image": {_value(image)}' in text


def is_aseprite_data_of(content: bytes, image: str) -> bool:
    """True if these bytes are the data written by aseprite_data() for the sheet picture of this name."""
    try:
        meta = json.loads(content.decode("utf-8"))["meta"]
        return meta["image"] == image and meta["keepcool"]["format"] == _SHEET_FORMAT
    except (ValueError, KeyError, TypeError):
        return False
