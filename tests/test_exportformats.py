"""The descriptions an export writes next to the sheet: a Godot 4 SpriteFrames resource and Aseprite's sprite-sheet data.

Besides reading the files back with readers written here from the documented formats, one test loads the resource in a real Godot (headless) when
there is one: the path of the programme is in KEEPCOOL_GODOT, or "godot" is found on the PATH. Without it that test is skipped.
"""

import fractions
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from keepcool import approvals, formats, sheetformats

from .pictures_for_tests import BLUE, GREEN, RED, png
from .test_export import Case, parts_file


def sheet_of(case: Case, folder: str, family: str) -> dict:
    document = formats.read(case.project / folder / f"{family}.json", "sheet")
    return {name: document[name] for name in ("image", "cell", "columns", "origin", "animations")}


def read_aseprite(text: str) -> dict:
    """What the data Aseprite writes with --data --format json-array says, as a sheet: written from the documented format, not from the writer.

    "frames" is a list of {"filename", "frame": {x, y, w, h}, "duration", ...} and "meta" has "image", "size", "frameTags" ({"name", "from", "to",
    "direction", "data"}, "from" and "to" being positions in the list of frames). The cell of a frame is where its rectangle is in the picture.
    """
    data = json.loads(text)
    meta, frames = data["meta"], data["frames"]
    assert isinstance(frames, list), "the array variant has a list of frames"
    extra = meta["keepcool"]
    width, height = extra["cell"]
    assert meta["size"]["w"] == extra["columns"] * width and meta["size"]["h"] % height == 0
    covered = []
    animations = {}
    for tag in meta["frameTags"]:
        assert tag["direction"] == "forward"
        user = json.loads(tag["data"])
        assert ("repeat" in tag) == (not user["loop"]), "a tag that plays once has repeat"
        assert tag.get("repeat", "0") in ("0", "1")
        rows = []
        for position in range(tag["from"], tag["to"] + 1):
            rectangle = frames[position]["frame"]
            assert (rectangle["w"], rectangle["h"]) == (width, height)
            assert rectangle["x"] % width == 0 and rectangle["y"] % height == 0
            assert rectangle["y"] + height <= meta["size"]["h"]
            rows.append({"cell": rectangle["y"] // height * extra["columns"] + rectangle["x"] // width, "ms": frames[position]["duration"]})
            covered.append(position)
        animations[tag["name"]] = {"start": rows[0]["cell"], "frames": rows, "loop": user["loop"], "signals": user["signals"]}
    assert covered == list(range(len(frames))), "every frame is in one tag, in order"
    return {"image": meta["image"], "cell": extra["cell"], "columns": extra["columns"], "origin": extra["origin"], "animations": animations}


def read_resource(text: str) -> dict:
    """The animations of a text SpriteFrames resource as {name: {"speed", "loop", "frames": [(seconds, region)]}}.

    Read from the text of Godot 4's resource files: the sub_resource sections with a region, and the animations array of the [resource] section.
    """
    regions = {name: tuple(int(number) for number in rect.split(",")) for name, rect in re.findall(r'\[sub_resource type="AtlasTexture" id="([^"]+)"\]\natlas = [^\n]+\nregion = Rect2\(([^)]+)\)', text)}
    animations = {}
    for body, loop, name, speed in re.findall(r'\{\n"frames": \[(.*?)\],\n"loop": (true|false),\n"name": &"(.*?)",\n"speed": ([0-9.]+)\n\}', text, re.DOTALL):
        frames = [(fractions.Fraction(duration) / fractions.Fraction(speed), regions[texture]) for duration, texture in re.findall(r'"duration": ([0-9.]+),\n"texture": SubResource\("([^"]+)"\)', body)]
        animations[name] = {"speed": float(speed), "loop": loop == "true", "frames": frames}
    return animations


class WithKnight(Case):
    def knight(self, **section: object) -> None:
        """Two animations of different lengths, sizes, origins, times, signals and loops (cells of two to a row, so one is left empty)."""
        if section:
            self.configure(**section)
        attack = self.animation("attack", (png(RED, 4, 4),), parts=parts_file({"size": [4, 4], "points": {"origin": [1, 3]}}), ms=250, loop=False, signals=[{"frame": 0, "name": "hit"}])
        walk = self.animation("walk", (png(GREEN, 6, 4),), (png(BLUE, 4, 6),), (png(RED, 5, 5),), signals=[{"frame": 1, "name": "step"}, {"frame": 2, "name": "step"}])
        self.approve("knight", attack, walk)
        path = self.project / "keepcool" / "registry.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        walk_entry = next(entry for entry in document["approved"] if entry["subject"] == "walk")
        for frame, ms in zip(walk_entry["files"]["frames"], (100, 120, 40)):
            frame["ms"] = ms
        path.write_text(json.dumps(document), encoding="utf-8")

    def written(self, folder: str = "out", *arguments: str) -> None:
        self.exported("--family", "knight", "--to", folder, "--columns", "2", *arguments)


class Described(WithKnight):
    def test_aseprite_data_says_what_the_sheet_says(self) -> None:
        self.knight()
        self.written()
        text = (self.project / "out" / "knight.aseprite.json").read_text(encoding="utf-8")
        document = sheet_of(self, "out", "knight")
        self.assertEqual(read_aseprite(text), document)
        data = json.loads(text)
        self.assertEqual([tag["name"] for tag in data["meta"]["frameTags"]], ["attack", "walk"])
        # The frames are a list without the empty cell of the first row: walk is at 1 to 3 of the list and in cells 2 to 4.
        self.assertEqual([(tag["from"], tag["to"]) for tag in data["meta"]["frameTags"]], [(0, 0), (1, 3)])
        self.assertEqual([frame["frame"]["x"] // document["cell"][0] for frame in data["frames"]], [0, 0, 1, 0])
        # Readers that look a frame up by its number (Phaser) need the filename to be that number.
        self.assertEqual([frame["filename"] for frame in data["frames"]], ["0", "1", "2", "3"])
        self.assertEqual([tag.get("repeat") for tag in data["meta"]["frameTags"]], ["1", None])
        self.assertEqual((data["meta"]["image"], data["meta"]["format"], data["meta"]["scale"]), ("knight.png", "RGBA8888", "1"))
        self.assertEqual(json.loads(data["meta"]["frameTags"][0]["data"]), {"loop": False, "signals": [{"frame": 0, "name": "hit"}]})

    def test_godot_resource_says_what_the_sheet_says(self) -> None:
        self.knight()
        self.written()
        document = sheet_of(self, "out", "knight")
        text = (self.project / "out" / "knight.tres").read_text(encoding="utf-8")
        self.assertTrue(text.startswith('[gd_resource type="SpriteFrames"'))
        self.assertIn('[ext_resource type="Texture2D" path="knight.png"', text)
        width, height = document["cell"]
        animations = read_resource(text)
        self.assertEqual(list(animations), ["attack", "walk"])
        for name, animation in document["animations"].items():
            found = animations[name]
            self.assertEqual(found["loop"], animation["loop"])
            self.assertEqual([seconds for seconds, _ in found["frames"]], [fractions.Fraction(frame["ms"], 1000) for frame in animation["frames"]])
            self.assertEqual([region for _, region in found["frames"]], [(frame["cell"] % document["columns"] * width, frame["cell"] // document["columns"] * height, width, height) for frame in animation["frames"]])
        self.assertEqual((animations["attack"]["loop"], animations["walk"]["loop"]), (False, True))
        self.assertEqual((animations["attack"]["speed"], animations["walk"]["speed"]), (4.0, 50.0))
        self.assertIn('metadata/keepcool = {"format": "keepcool/sheet", "version": 1, "image": "knight.png", "cell": [6, 6]', text)
        self.assertIn('"attack": {"signals": [{"frame": 0, "name": "hit"}]}', text)
        self.assertIn('"walk": {"signals": [{"frame": 1, "name": "step"}, {"frame": 2, "name": "step"}]}', text)

    def test_durations_and_speed_give_every_frame_its_milliseconds_exactly(self) -> None:
        for times in ([100, 100], [100, 120, 40], [7, 7], [1], [60000], [333, 1000], [250, 750], [3, 5], [999, 1], [83, 42], [8, 16], [4], [125, 250], [2, 1000]):
            with self.subTest(times=times):
                speed, durations = sheetformats.speed_and_durations(times)
                self.assertEqual([fractions.Fraction(duration) * 1000 / speed for duration in durations], times)
                self.assertTrue(type(speed) is int and 1 <= speed <= 120, "the editor of SpriteFrames takes no more than 120")
                self.assertTrue(all(re.fullmatch(r"\d+\.\d{1,2}", one) for one in durations), durations)
        self.assertEqual(sheetformats.speed_and_durations([100, 100, 100]), (10, ["1.0", "1.0", "1.0"]))
        self.assertEqual(sheetformats.speed_and_durations([100, 120, 40]), (50, ["5.0", "6.0", "2.0"]))
        self.assertEqual(sheetformats.speed_and_durations([83, 42, 100]), (10, ["0.83", "0.42", "1.0"]))
        self.assertEqual(sheetformats.speed_and_durations([125, 8]), (10, ["1.25", "0.08"]))

    def test_a_name_with_quotes_or_accents_is_written_as_a_text_of_godot(self) -> None:
        name = 'say "caf\xe9"\\n'
        document = {"image": "k.png", "cell": [4, 4], "columns": 1, "origin": [2, 3], "animations": {name: {"start": 0, "frames": [{"cell": 0, "ms": 100}], "loop": True, "signals": []}}}
        text = sheetformats.godot_resource(document).decode("utf-8")
        self.assertIn('"name": &"say \\"caf\xe9\\"\\\\n"', text)
        self.assertEqual(json.loads(sheetformats.aseprite_data(document, (4, 4)))["meta"]["frameTags"][0]["name"], name)

    def test_the_same_pictures_give_the_same_bytes_for_both(self) -> None:
        self.knight()
        self.written("one")
        self.written("two")
        self.written("one")
        for name in ("knight.tres", "knight.aseprite.json"):
            self.assertEqual((self.project / "one" / name).read_bytes(), (self.project / "two" / name).read_bytes())
        self.assertNotIn(b"\r", (self.project / "one" / "knight.tres").read_bytes())

    def test_the_answer_names_the_files(self) -> None:
        self.knight()
        answer = self.exported("--all", "--to", "out")["exported"][0]
        self.assertEqual((answer["godot"], answer["aseprite"]), ("out/knight.tres", "out/knight.aseprite.json"))
        self.assertEqual(sorted(path.name for path in (self.project / "out").iterdir()), ["knight.aseprite.json", "knight.json", "knight.png", "knight.tres"])

    def test_a_description_of_an_earlier_export_is_replaced_by_the_new_one(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.exported("--all", "--to", "out")
        before = (self.project / "out" / "knight.tres").read_bytes()
        self.approve("knight", self.animation("walk", (png(RED),), (png(BLUE),)))
        self.exported("--all", "--to", "out")
        self.assertNotEqual((self.project / "out" / "knight.tres").read_bytes(), before)
        self.assertEqual(len(read_resource((self.project / "out" / "knight.tres").read_text(encoding="utf-8"))["walk"]["frames"]), 2)
        self.assertEqual(len(json.loads((self.project / "out" / "knight.aseprite.json").read_text(encoding="utf-8"))["frames"]), 2)

    def test_a_resource_saved_again_by_godot_is_still_replaced(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.exported("--all", "--to", "out")
        resaved = '[gd_resource type="SpriteFrames" load_steps=3 format=3 uid="uid://abc"]\n\n[resource]\nmetadata/keepcool = {\n"animations": {},\n"format": "keepcool/sheet",\n"image": "knight.png"\n}\n'
        (self.project / "out" / "knight.tres").write_text(resaved, encoding="utf-8")
        self.exported("--all", "--to", "out")
        self.assertNotEqual((self.project / "out" / "knight.tres").read_text(encoding="utf-8"), resaved)

    def test_a_file_that_is_not_ours_is_not_replaced_and_nothing_is_written(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        mine = {
            "knight.tres": [b'[gd_resource type="SpriteFrames" format=3]\n[resource]\n', b"", b'[gd_resource type="SpriteFrames" format=3]\n[resource]\nmetadata/keepcool = {"format": "keepcool/sheet", "image": "other.png"}\n'],
            "knight.aseprite.json": [b"{}", b"not json", b'{"meta": {"image": "knight.png"}}', b'{"meta": {"image": "other.png", "keepcool": {"format": "keepcool/sheet"}}}', b"[]"],
        }
        for name, contents in mine.items():
            for content in contents:
                with self.subTest(name=name, content=content):
                    folder = self.project / "out"
                    shutil.rmtree(folder, ignore_errors=True)
                    folder.mkdir()
                    (folder / name).write_bytes(content)
                    code, _, err = self.cli("--all", "--to", "out")
                    self.assertEqual(code, 1)
                    self.assertIn(f"out/{name}", err)
                    self.assertEqual([path.name for path in folder.iterdir()], [name])
                    self.assertEqual((folder / name).read_bytes(), content)

    def test_a_folder_with_the_name_of_a_description_is_not_replaced(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        (self.project / "out" / "knight.tres").mkdir(parents=True)
        code, _, err = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("knight.tres", err)
        self.assertFalse((self.project / "out" / "knight.png").exists())

    def test_one_family_with_a_foreign_file_leaves_every_family_unwritten(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.approve("mage", self.animation("cast", (png(GREEN),)))
        (self.project / "out").mkdir()
        (self.project / "out" / "mage.aseprite.json").write_text("{}", encoding="utf-8")
        code, _, err = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("mage.aseprite.json", err)
        self.assertEqual([path.name for path in (self.project / "out").iterdir()], ["mage.aseprite.json"])

    def test_one_family_that_cannot_be_read_leaves_the_descriptions_of_the_others_unwritten(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.approve("mage", self.animation("cast", (png(GREEN),)))
        entry = approvals.listing(self.project, "mage")[0]
        (self.project / entry["files"]["frames"][0]["file"]).write_bytes(b"not a picture")
        self.assertEqual(self.cli("--all", "--to", "out")[0], 1)
        self.assertFalse((self.project / "out").exists())

    def test_the_formats_can_be_chosen_in_the_configuration_or_for_one_run(self) -> None:
        self.knight(to="out", formats=["godot"])
        self.exported("--all")
        self.assertEqual(sorted(path.name for path in (self.project / "out").iterdir()), ["knight.json", "knight.png", "knight.tres"])
        answer = self.exported("--all", "--formats", "aseprite", "--to", "other")["exported"][0]
        self.assertEqual(sorted(path.name for path in (self.project / "other").iterdir()), ["knight.aseprite.json", "knight.json", "knight.png"])
        self.assertNotIn("godot", answer)
        self.exported("--all", "--formats=", "--to", "none")
        self.assertEqual(sorted(path.name for path in (self.project / "none").iterdir()), ["knight.json", "knight.png"])
        self.exported("--all", "--formats", "godot, aseprite", "--to", "both")
        self.assertEqual(len(list((self.project / "both").iterdir())), 4)

    def test_a_format_that_is_not_known_is_refused_before_anything_is_written(self) -> None:
        self.knight()
        for value in ("unity", "godot,godot", "godot,spine"):
            with self.subTest(value=value):
                code, out, err = self.cli("--all", "--to", "out", "--formats", value)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("formats", err)
        self.assertFalse((self.project / "out").exists())
        for section in ({"formats": "godot"}, {"formats": ["unity"]}, {"formats": [1]}, {"formats": ["godot", "godot"]}):
            with self.subTest(section=section), self.assertRaisesRegex(formats.FormatError, "formats"):
                formats.write(self.root / "keepcool.json", "config", {"export": section})
        formats.write(self.root / "keepcool.json", "config", {"export": {"formats": []}})

    def test_a_description_that_is_no_longer_asked_for_is_removed_if_it_is_ours(self) -> None:
        self.knight()
        self.written()
        answer = self.exported("--family", "knight", "--to", "out", "--columns", "2", "--formats", "godot")["exported"][0]
        self.assertEqual(answer["removed"], ["out/knight.aseprite.json"])
        self.assertEqual(sorted(path.name for path in (self.project / "out").iterdir()), ["knight.json", "knight.png", "knight.tres"])
        self.assertNotIn("removed", self.exported("--family", "knight", "--to", "out", "--columns", "2", "--formats", "godot")["exported"][0])
        answer = self.exported("--family", "knight", "--to", "out", "--columns", "2", "--formats=")["exported"][0]
        self.assertEqual(answer["removed"], ["out/knight.tres"])

    def test_a_file_that_is_not_ours_is_left_alone_when_its_format_is_not_asked_for(self) -> None:
        self.knight()
        (self.project / "out").mkdir()
        (self.project / "out" / "knight.aseprite.json").write_text('{"mine": true}', encoding="utf-8")
        (self.project / "out" / "knight.tres").mkdir()
        answer = self.exported("--family", "knight", "--to", "out", "--formats=")["exported"][0]
        self.assertNotIn("removed", answer)
        self.assertEqual((self.project / "out" / "knight.aseprite.json").read_text(encoding="utf-8"), '{"mine": true}')
        self.assertTrue((self.project / "out" / "knight.tres").is_dir())

    def test_nothing_is_removed_when_the_export_stops(self) -> None:
        self.knight()
        self.written()
        (self.project / "out" / "knight.tres").write_text("mine", encoding="utf-8")
        before = (self.project / "out" / "knight.aseprite.json").read_bytes()
        code, _, _ = self.cli("--family", "knight", "--to", "out", "--formats", "godot")
        self.assertEqual(code, 1)
        self.assertEqual((self.project / "out" / "knight.aseprite.json").read_bytes(), before)

    def test_the_uid_of_the_resource_is_kept_when_it_is_written_again(self) -> None:
        self.knight()
        self.written()
        path = self.project / "out" / "knight.tres"
        self.assertIsNone(sheetformats.godot_uid(path.read_bytes()))
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("format=3]", 'format=3 uid="uid://b4k7w2x9q1c3d"]', 1), encoding="utf-8")
        self.written()
        self.assertEqual(sheetformats.godot_uid(path.read_bytes()), "uid://b4k7w2x9q1c3d")
        self.assertEqual(path.read_text(encoding="utf-8").count("uid://"), 1)
        self.assertEqual(path.read_text(encoding="utf-8").replace(' uid="uid://b4k7w2x9q1c3d"', ""), text)

    def test_a_uid_that_is_not_one_of_godot_is_not_copied(self) -> None:
        for bad in ('uid://A"]\n[x', "uid://", "uid://a b"):
            with self.subTest(bad=bad):
                self.assertIsNone(sheetformats.godot_uid(f'[gd_resource type="SpriteFrames" format=3 uid="{bad}"]\n'.encode()))
                with self.assertRaises(ValueError):
                    sheetformats.godot_resource({"image": "k.png", "cell": [4, 4], "columns": 1, "origin": [2, 3], "animations": {}}, uid=bad)

    def test_frames_that_would_need_more_than_120_fps_keep_their_times_at_speed_10(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),), (png(GREEN),)))
        path = self.project / "keepcool" / "registry.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for frame, ms in zip(document["approved"][0]["files"]["frames"], (83, 42)):
            frame["ms"] = ms
        path.write_text(json.dumps(document), encoding="utf-8")
        self.exported("--all", "--to", "out")
        animation = read_resource((self.project / "out" / "knight.tres").read_text(encoding="utf-8"))["walk"]
        self.assertEqual(animation["speed"], 10.0)
        self.assertEqual([seconds for seconds, _ in animation["frames"]], [fractions.Fraction(83, 1000), fractions.Fraction(42, 1000)])

    def test_the_export_on_approval_writes_them_too(self) -> None:
        self.configure(to="sheets", on_approval=True)
        answer = self.approve("knight", self.animation("walk", (png(RED),)))
        self.assertEqual(answer["export"]["exported"][0]["godot"], "sheets/knight.tres")
        self.assertTrue((self.project / "sheets" / "knight.aseprite.json").is_file())


def find_godot() -> "str | None":
    """The Godot programme named in KEEPCOOL_GODOT, or found on the PATH as godot; None if there is none."""
    return os.environ.get("KEEPCOOL_GODOT") or shutil.which("godot")


#: Loads the resources the way a game does, and writes what it finds as JSON, which the test compares with the sheet. The paths to load are in
#: res://godot-todo.json; with the argument "resave" it saves each of them again too, as the editor does.
CHECK_SCRIPT = """extends SceneTree

func _init():
    var todo = JSON.parse_string(FileAccess.get_file_as_string("res://godot-todo.json"))
    var report = {}
    for path in todo:
        var frames = load("res://" + path)
        var found = {}
        for name in frames.get_animation_names():
            var list = []
            for index in frames.get_frame_count(name):
                var texture = frames.get_frame_texture(name, index)
                var region = texture.region
                list.append({
                    "region": [region.position.x, region.position.y, region.size.x, region.size.y],
                    "seconds": frames.get_frame_duration(name, index) / frames.get_animation_speed(name),
                    "atlas": [texture.atlas.get_width(), texture.atlas.get_height()],
                })
            found[str(name)] = {"frames": list, "loop": frames.get_animation_loop(name)}
        report[path] = {"animations": found, "meta": frames.get_meta("keepcool")}
        if "resave" in OS.get_cmdline_user_args():
            ResourceSaver.save(frames, "res://" + path)
    # Written to a file: Godot on Windows is a programme with no console, so what it prints does not reach a pipe.
    var result = FileAccess.open("res://godot-result.json", FileAccess.WRITE)
    result.store_string(JSON.stringify(report))
    result.close()
    quit()
"""


class RealGodot(WithKnight):
    """The resources in a real Godot 4, headless: the engine that will read them says what is in them."""

    def run_godot(self, godot: str, *arguments: str) -> str:
        # Godot keeps its settings and logs in the user's folder; a folder of the test keeps them out of the real one. --headless always: no window.
        home = str(self.root / "godot-home")
        environment = {**os.environ, "APPDATA": home, "LOCALAPPDATA": home, "XDG_DATA_HOME": home, "XDG_CONFIG_HOME": home, "XDG_CACHE_HOME": home, "HOME": home}
        done = subprocess.run([godot, "--headless", "--quiet", "--path", str(self.project), *arguments], capture_output=True, text=True, timeout=240, env=environment, stdin=subprocess.DEVNULL)
        return done.stdout + done.stderr

    def load_in_godot(self, godot: str, paths: "list[str]", *arguments: str) -> dict:
        """What Godot finds in these resources (paths from the project), the way CHECK_SCRIPT says it."""
        (self.project / "godot-todo.json").write_text(json.dumps(paths), encoding="utf-8")
        result = self.project / "godot-result.json"
        result.unlink(missing_ok=True)
        output = self.run_godot(godot, "--script", "res://check.gd", "--", *arguments)
        self.assertTrue(result.is_file(), f"the script of Godot wrote no result: {output}")
        return json.loads(result.read_text(encoding="utf-8"))

    def agree(self, seen: dict, document: dict) -> None:
        """What Godot loaded from a resource is what the sheet document says."""
        width, height = document["cell"]
        columns = document["columns"]
        self.assertEqual(sorted(seen["animations"]), sorted(document["animations"]))
        for name, animation in document["animations"].items():
            found = seen["animations"][name]
            self.assertEqual(found["loop"], animation["loop"], name)
            self.assertEqual(len(found["frames"]), len(animation["frames"]), name)
            for one, frame in zip(found["frames"], animation["frames"]):
                self.assertEqual(one["region"], [frame["cell"] % columns * width, frame["cell"] // columns * height, width, height], name)
                self.assertAlmostEqual(one["seconds"] * 1000, frame["ms"], delta=0.001, msg=name)  # Godot keeps a duration as a 32 bit float
                self.assertEqual(one["atlas"][0], columns * width, name)  # the picture was found, and is the sheet
                self.assertGreater(one["atlas"][1], 0, name)
        meta = seen["meta"]
        self.assertEqual((meta["format"], meta["version"], meta["image"], meta["cell"], meta["origin"]), ("keepcool/sheet", 1, document["image"], document["cell"], document["origin"]))
        self.assertEqual({name: animation["signals"] for name, animation in meta["animations"].items()}, {name: animation["signals"] for name, animation in document["animations"].items()})

    def test_godot_loads_the_resources_with_the_frames_times_loop_and_metadata_of_the_sheet(self) -> None:
        godot = find_godot()
        if not godot:
            self.skipTest("no Godot: set KEEPCOOL_GODOT to the programme, or put godot on the PATH")
        # A Godot that was named or found is a Godot that must work: nothing below skips.
        try:
            version = subprocess.run([godot, "--headless", "--version"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            self.fail(f"{godot} does not run: {error}")
        if version:  # a Godot with no console says nothing here, and the loading below tells whether it works
            self.assertTrue(version.startswith("4."), f"Godot 4 is needed, found {version!r} in {godot}")
        self.knight()
        # The Godot project is the project of KeepCool, and the sheet is deep inside it: the picture is found from the resource wherever they are.
        (self.project / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="export-test"\n', encoding="utf-8")
        where = "assets/sprites/knight"
        self.exported("--family", "knight", "--to", where, "--columns", "2")
        folder = self.project / where
        document = sheet_of(self, where, "knight")
        # Names the sheet of a project could have (a quote, a backslash, a new line), and frames that last 83 and 42 ms: speed 10, durations 0.83 and 0.42.
        odd = {**document, "animations": {'say "hi" back\\slash\nline': {"start": 0, "frames": [{"cell": 0, "ms": 83}, {"cell": 1, "ms": 42}], "loop": True, "signals": [{"frame": 1, "name": 'a "b"\\c'}]}}}
        (folder / "odd.tres").write_bytes(sheetformats.godot_resource(odd))
        (self.project / "check.gd").write_text(CHECK_SCRIPT, encoding="utf-8")
        self.run_godot(godot, "--import")
        paths = [f"{where}/knight.tres", f"{where}/odd.tres"]
        report = self.load_in_godot(godot, paths)
        self.agree(report[paths[0]], document)
        self.agree(report[paths[1]], odd)
        # What the editor does to a resource: it saves it again, in its own layout. The export replaces that file by its own, and keeps its uid.
        original = (folder / "knight.tres").read_bytes()
        self.load_in_godot(godot, paths[:1], "resave")
        saved = (folder / "knight.tres").read_bytes()
        self.assertNotEqual(saved, original, "Godot did not write the resource again")
        self.exported("--family", "knight", "--to", where, "--columns", "2")
        again = (folder / "knight.tres").read_bytes()
        self.assertNotEqual(again, saved)
        self.assertEqual(sheetformats.godot_uid(again), sheetformats.godot_uid(saved))
        self.assertEqual(again.replace(b' uid="' + (sheetformats.godot_uid(again) or "").encode() + b'"', b""), original)
        self.agree(self.load_in_godot(godot, paths[:1])[paths[0]], document)


if __name__ == "__main__":
    unittest.main()
