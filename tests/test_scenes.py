"""Items shown in their place: a still picture, a row, and what a command of the project draws."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from keepcool import formats, pictures, rounds, scenes
from keepcool.rounds import NotAllowed, RoundError

from .pictures_for_tests import BLUE, GREEN, RED, gif, png, solid, wav


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        for name, content in (("art/new/potion-1.png", png(RED, 8, 8)), ("art/new/potion-2.png", png(GREEN, 8, 8)), ("art/new/pour.gif", gif((0, 8), (1, 8))), ("art/new/plop.wav", wav()), ("art/meadow.png", png(BLUE, 100, 60)), ("art/ring.png", png(GREEN, 4, 6))):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.config(scenes={"potions": "meadow"})
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art/new"}, family="potions")

    def config(self, **config: object) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", config)

    def scene(self, name: str = "meadow", **scene: object) -> None:
        formats.write(self.project / "keepcool" / "scenes" / f"{name}.json", "scene", scene)

    def refused(self, *words: str) -> None:
        with self.assertRaises(RoundError) as caught:
            scenes.places(self.project, self.folder)
        for word in words:
            self.assertIn(word, str(caught.exception))


class Still(Case):
    def test_every_picture_of_the_family_goes_to_the_point(self) -> None:
        self.scene(type="image", file="art/meadow.png", x=50, y=40.5, scale=2, anchor="center")
        found = scenes.places(self.project, self.folder)
        self.assertEqual(sorted(found), ["potion-1", "potion-2", "pour"], "a sound has no place")
        place = found["potion-1"]
        self.assertEqual({name: place[name] for name in ("type", "x", "y", "scale", "anchor")}, {"type": "image", "x": 50, "y": 40.5, "scale": 2, "anchor": "center"})
        self.assertEqual((self.folder / place["file"]).read_bytes(), png(BLUE, 100, 60))

    def test_without_scale_and_anchor_it_stands_as_it_is(self) -> None:
        self.scene(type="image", file="art/meadow.png", x=0, y=0)
        place = scenes.places(self.project, self.folder)["potion-1"]
        self.assertEqual((place["scale"], place["anchor"]), (1, "bottom"))

    def test_an_item_may_have_a_scene_of_its_own_and_a_family_none(self) -> None:
        self.config()
        self.assertEqual(scenes.places(self.project, self.folder), {})
        document = rounds.read(self.folder)
        document["items"][1]["scene"] = "belt"
        formats.write(self.folder / "round.json", "round", document)
        self.scene("belt", type="row", files=["art/ring.png"])
        self.assertEqual(list(scenes.places(self.project, self.folder)), [document["items"][1]["id"]])

    def test_a_project_without_configuration_has_no_places(self) -> None:
        (self.project / "keepcool" / "keepcool.json").unlink()
        self.assertEqual(scenes.places(self.project, self.folder), {})

    def test_what_is_wrong_is_told(self) -> None:
        self.refused("meadow", "keepcool/scenes/meadow.json")
        for scene, words in (
            ({"type": "image", "file": "art/meadow.png", "x": 1}, '"y"'),
            ({"type": "image", "file": "art/missing.png", "x": 1, "y": 1}, "no such file"),
            ({"type": "image", "file": "../outside.png", "x": 1, "y": 1}, "no such file"),
            ({"type": "image", "file": "/art/meadow.png", "x": 1, "y": 1}, "from the root"),
            ({"type": "image", "file": "C:/art/meadow.png", "x": 1, "y": 1}, "from the root"),
            ({"type": "image", "file": "//server/share/a.png", "x": 1, "y": 1}, "from the root"),
            ({"type": "image", "file": "art/new/plop.wav", "x": 1, "y": 1}, "not a picture"),
            ({"type": "image", "file": "art/fake.png", "x": 1, "y": 1}, "the content does not"),
            ({"type": "image", "file": "art/meadow.png", "x": 1, "y": 1, "scale": 0}, '"scale"'),
            ({"type": "row"}, '"files"'),
            ({"type": "row", "files": [3]}, '"files"'),
            ({"type": "row", "files": ["art/ring.png"], "position": 2}, "from 0 to 1"),
            ({"type": "row", "files": ["art/ring.png"], "gap": -1}, '"gap"'),
            ({"type": "command", "command": "none"}, "does not declare"),
        ):
            with self.subTest(scene=scene):
                (self.project / "art" / "fake.png").write_text("<html>", encoding="utf-8")
                self.scene(**scene)
                self.refused("meadow", words)
        self.config(scenes={"potions": "../meadow"})
        self.refused("not the name of a scene")


class Row(Case):
    def test_the_item_goes_between_pictures_that_exist(self) -> None:
        self.scene(type="row", files=["art/ring.png", "art/meadow.png"], position=1, gap=2)
        place = scenes.places(self.project, self.folder)["potion-2"]
        self.assertEqual((place["type"], place["position"], place["gap"]), ("row", 1, 2))
        self.assertEqual([(self.folder / file).read_bytes() for file in place["files"]], [png(GREEN, 4, 6), png(BLUE, 100, 60)])


class Drawn(Case):
    def draw(self, code: str, allowed: bool = True) -> dict:
        code = "import sys, os, json, pathlib; out, made = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]); assert str(made) == os.environ['KEEPCOOL_ROUND']; " + code
        self.config(scenes={"potions": "meadow"}, commands={"draw": {"run": [sys.executable, "-c", code, "{out}", "{round}"]}})
        self.scene(type="command", command="draw")
        return scenes.places(self.project, self.folder, allowed=lambda command: allowed)

    def test_a_command_draws_what_it_wants_to_show(self) -> None:
        found = self.draw(f"items = json.loads((made / 'round.json').read_text())['items']; (out / (items[1]['id'] + '.png')).write_bytes({png(BLUE, 30, 20)!r}); (out / 'pour.gif').write_bytes({gif((0, 8), (2, 12))!r}); (out / 'unknown.png').write_bytes(b'x')")
        self.assertEqual(sorted(found), ["potion-1", "pour"])
        self.assertEqual((self.folder / found["potion-1"]["file"]).read_bytes(), png(BLUE, 30, 20))
        self.assertEqual([frame["ms"] for frame in found["pour"]["frames"]], [80, 120])
        self.assertEqual(pictures.read_png((self.folder / found["pour"]["frames"][1]["file"]).read_bytes()), solid(BLUE, 2, 2))
        self.assertEqual([path.name for path in self.folder.iterdir() if path.name.startswith(".scene-")], [])

    def test_a_command_nobody_approved_does_not_run(self) -> None:
        marker = self.project / "it-ran"
        with self.assertRaises(NotAllowed):
            self.draw(f"pathlib.Path({json.dumps(str(marker))}).write_text('x')", allowed=False)
        self.assertFalse(marker.exists())

    def test_an_item_whose_id_leaves_its_folder_is_refused(self) -> None:
        document = rounds.read(self.folder)
        document["items"][2]["id"] = "../../escape"
        formats.write(self.folder / "round.json", "round", document)
        with self.assertRaisesRegex(RoundError, "escape"):
            self.draw(f"(out / '..' / '..' / 'escape.gif').write_bytes({gif((0, 8), (2, 12))!r})")
        self.assertFalse((self.folder / "escape").exists())
        self.assertEqual([path.name for path in self.folder.iterdir() if path.name.startswith(".scene-")], [])

    def test_a_file_that_is_not_a_picture_is_refused(self) -> None:
        with self.assertRaisesRegex(RoundError, "potion-1.png"):
            self.draw("(out / 'potion-1.png').write_text('<html>')")
        with self.assertRaisesRegex(RoundError, "cut short"):
            self.draw(f"(out / 'pour.gif').write_bytes({gif((0, 8), (2, 12))[:-6]!r})")


if __name__ == "__main__":
    unittest.main()
