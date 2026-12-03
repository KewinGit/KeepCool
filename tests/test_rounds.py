"""Rounds made from a folder and from a command: what is in them, where it comes from, what is refused."""

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from keepcool import formats, pictures, rounds
from keepcool.rounds import NotAllowed, RoundError

from .pictures_for_tests import BLUE, GREEN, RED, gif, png, side_by_side, solid, wav


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)

    def put(self, name: str, content: "bytes | str" = b"") -> Path:
        path = self.art / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content or png())
        return path

    def listed(self, *items: dict, folder: "Path | None" = None) -> None:
        formats.write((folder or self.art) / "sources.json", "sources", {"items": list(items)})

    def make(self, **options: object) -> dict:
        settings: dict = {"kind": "choose", "source": {"folder": "art"}, "family": "potions", **options}
        self.folder = rounds.create(self.project, **settings)
        return rounds.read(self.folder)

    def refused(self, *words: str, **options: object) -> None:
        """No round is made, nothing is left behind, and the message has these words."""
        with self.assertRaises(RoundError) as caught:
            self.make(**options)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual(list((self.project / "keepcool" / "rounds").glob("*")), [])


class FromNames(Case):
    def test_names_give_subjects_and_tries(self) -> None:
        for name in ("red-potion-10.png", "red-potion-2.png", "Blue Vial_00003.png", "flask.png", "shield v2.png", "potion(4).png"):
            self.put(name)
        self.put("notes.txt", "not shown")
        self.put(".hidden.png")
        document = self.make()
        self.assertEqual(
            [(item["id"], item["subject"], item["type"]) for item in document["items"]],
            [
                ("blue-vial-00003", "Blue Vial", "image"),
                ("flask", "flask", "image"),
                ("potion-4", "potion", "image"),
                ("red-potion-2", "red-potion", "image"),
                ("red-potion-10", "red-potion", "image"),
                ("shield-v2", "shield", "image"),
            ],
        )
        for item in document["items"]:
            self.assertEqual((self.folder / item["file"]).read_bytes(), png())

    def test_a_subfolder_is_a_subject_and_numbered_pictures_are_an_animation(self) -> None:
        self.put("knight/one.png")
        self.put("knight/two.png")
        self.put("walk/frame_10.png", png(BLUE))
        self.put("walk/frame_2.png", png(GREEN))
        self.put("walk/frame_1.png", png(RED))
        document = self.make()
        self.assertEqual([(item["id"], item["subject"], item["type"]) for item in document["items"]], [("knight-one", "knight", "image"), ("knight-two", "knight", "image"), ("walk", "walk", "animation")])
        frames = document["items"][2]["frames"]
        self.assertEqual([frame["ms"] for frame in frames], [100, 100, 100])
        self.assertEqual([(self.folder / frame["file"]).read_bytes() for frame in frames], [png(RED), png(GREEN), png(BLUE)])

    def test_a_gif_that_moves_is_taken_apart_and_one_that_does_not_is_a_picture(self) -> None:
        self.put("swing.gif", gif((0, 8), (1, 12)))
        self.put("still.gif", gif((2, 8)))
        still, swing = self.make()["items"]
        self.assertEqual((still["type"], "frames" in still), ("image", False))
        self.assertEqual((swing["type"], [frame["ms"] for frame in swing["frames"]]), ("animation", [80, 120]))
        first = pictures.read_png((self.folder / swing["frames"][0]["file"]).read_bytes())
        self.assertEqual(first, solid(RED, 2, 2))
        self.assertEqual((self.folder / swing["file"]).read_bytes(), gif((0, 8), (1, 12)))

    def test_sounds_and_drawings_come_too(self) -> None:
        self.put("cry-1.wav", wav())
        self.put("logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>")
        cry, logo = self.make()["items"]
        self.assertEqual((cry["type"], cry["subject"], cry["file"]), ("audio", "cry", "images/cry-1.wav"))
        self.assertEqual((logo["type"], logo["file"]), ("image", "images/logo.svg"))

    def test_two_files_with_the_same_name_get_two_ids(self) -> None:
        self.put("potion.png", png(RED))
        self.put("Potion.gif", gif((0, 8)))
        items = self.make()["items"]
        self.assertEqual(sorted(item["id"] for item in items), ["potion", "potion-2"])
        self.assertEqual(len({item["file"] for item in items}), 2)

    def test_a_file_that_is_not_what_its_name_says_is_refused(self) -> None:
        self.put("potion.png", "<html>not a picture</html>")
        self.refused("potion.png", "png")

    def test_a_damaged_moving_picture_is_refused_by_name(self) -> None:
        self.put("swing.gif", gif((0, 8), (1, 12))[:-6])
        self.refused("swing.gif", "cut short")

    def test_nothing_to_show_is_refused(self) -> None:
        self.put("notes.txt", "nothing here")
        self.refused("nothing to show")
        self.refused("no such folder", source={"folder": "elsewhere"})


class FromList(Case):
    def test_frames_sheets_and_what_the_project_adds(self) -> None:
        for name, colour in (("w1.png", RED), ("w2.png", GREEN)):
            self.put(name, png(colour))
        self.put("run.png", side_by_side(RED, GREEN, BLUE))
        self.listed(
            {"id": "Walk N", "subject": "knight", "frames": [{"file": "w1.png", "ms": 80}, {"file": "w2.png", "ms": 120.4}], "scene": "meadow", "weight": 3},
            {"subject": "knight", "title": "Run", "sheet": {"file": "run.png", "columns": 3}, "ms": [10, 20, 30]},
            {"subject": "knight", "sheet": {"file": "run.png", "columns": 3, "frames": 2}, "ms": 50},
        )
        walk, run, short = self.make()["items"]
        self.assertEqual((walk["id"], walk["type"], walk["subject"], walk["scene"], walk["weight"]), ("walk-n", "animation", "knight", "meadow", 3))
        self.assertEqual([frame["ms"] for frame in walk["frames"]], [80, 120])
        self.assertEqual((run["id"], run["title"], [frame["ms"] for frame in run["frames"]]), ("knight", "Run", [10, 20, 30]))
        cut = [pictures.read_png((self.folder / frame["file"]).read_bytes()) for frame in run["frames"]]
        self.assertEqual(cut, [solid(RED), solid(GREEN), solid(BLUE)])
        self.assertEqual((short["id"], [frame["ms"] for frame in short["frames"]]), ("knight-2", [50, 50]))

    def test_a_sheet_is_cut_row_after_row(self) -> None:
        top, bottom = pictures.read_png(side_by_side(RED, GREEN)), pictures.read_png(side_by_side(BLUE, RED))
        self.put("sheet.png", pictures.write_png(pictures.Picture(8, 8, top.pixels + bottom.pixels)))
        self.listed({"subject": "a", "sheet": {"file": "sheet.png", "columns": 2, "rows": 2}})
        (item,) = self.make()["items"]
        cut = [pictures.read_png((self.folder / frame["file"]).read_bytes()) for frame in item["frames"]]
        self.assertEqual(cut, [solid(RED), solid(GREEN), solid(BLUE), solid(RED)])

    def test_without_a_subject_the_name_of_the_file_speaks(self) -> None:
        self.put("red-potion-2.png")
        self.listed({"file": "red-potion-2.png"})
        (item,) = self.make()["items"]
        self.assertEqual((item["id"], item["subject"]), ("red-potion-2", "red-potion"))

    def test_the_family_of_the_round(self) -> None:
        self.put("a.png")
        self.put("b.png")
        self.listed({"file": "a.png", "family": "icons"}, {"file": "b.png", "family": "creatures"})
        self.refused("creatures, icons", family=None)
        self.refused("creatures, icons", family="doors")
        document = self.make(family="creatures")
        self.assertEqual((document["round"], [item["id"] for item in document["items"]]), ("creatures-01", ["b"]))
        self.listed({"file": "a.png", "family": "icons"})
        self.assertEqual(self.make(family=None)["family"], "icons")
        self.listed({"file": "a.png"})
        self.assertEqual(self.make(family=None, source={"folder": "art", "family": "doors"})["family"], "doors")

    def test_what_is_wrong_is_told_with_its_position(self) -> None:
        self.put("ok.png")
        self.put("cry.wav", wav())
        (self.project / "secret.png").write_bytes(png())
        wrong = (
            ({"subject": "a"}, "only one"),
            ({"file": "ok.png", "frames": []}, "only one"),
            ({"file": "../secret.png"}, "outside"),
            ({"file": "..\\secret.png"}, "outside"),
            ({"file": str(self.project / "secret.png")}, "outside"),
            ({"file": "missing.png"}, "no such file"),
            ({"file": 7}, "name of a file"),
            ({"file": "sources.json"}, "not a kind of file"),
            ({"frames": []}, "at least one"),
            ({"frames": [{"file": "ok.png", "ms": 0}]}, "from 1 to"),
            ({"frames": [{"file": "ok.png", "ms": True}]}, "from 1 to"),
            ({"frames": [{"file": "ok.png", "ms": float(10**9)}]}, "from 1 to"),
            ({"frames": [{"file": "cry.wav"}]}, "not a picture"),
            ({"sheet": {"file": "ok.png"}}, "columns"),
            ({"sheet": {"file": "ok.png", "columns": 2, "frames": 3}}, "from 1 to 2"),
            ({"sheet": {"file": "ok.png", "columns": 2}, "ms": [10]}, "1 values for 2"),
            ({"file": "ok.png", "subject": " "}, "subject"),
            ({"file": "ok.png", "family": 3}, "family"),
        )
        for entry, words in wrong:
            with self.subTest(entry=entry):
                self.listed({"file": "ok.png"}, entry)
                self.refused("item 1", words)

    def test_a_sheet_that_does_not_divide_is_refused(self) -> None:
        self.put("run.png", png(width=10))
        self.listed({"sheet": {"file": "run.png", "columns": 3}})
        self.refused("run.png", "3 columns")

    def test_a_name_windows_keeps_for_itself_is_avoided(self) -> None:
        for text, expected in (("con", "con-"), ("COM1", "com1-"), ("console", "console"), ("Pozione Più Bella!", "pozione-piu-bella"), ("日本", "")):
            with self.subTest(text=text):
                self.assertEqual(rounds.slug(text), expected)
        self.put("日本.png")
        self.assertEqual(self.make()["items"][0]["id"], "item")


class Numbers(Case):
    def test_rounds_of_a_family_are_numbered(self) -> None:
        self.put("a.png")
        self.assertEqual(self.make(label="first try")["round"], "potions-01")
        second = self.make()
        self.assertEqual((second["round"], second["number"], self.folder.name, "label" in second), ("potions-02", 2, "potions-02", False))
        self.assertEqual(self.make(family="Potions rare")["round"], "potions-rare-01")
        self.assertEqual(rounds.read(self.project / "keepcool" / "rounds" / "potions-01")["label"], "first try")

    def test_a_number_already_voted_is_not_used_again(self) -> None:
        self.put("a.png")
        (self.project / "keepcool" / "votes").mkdir(parents=True)
        (self.project / "keepcool" / "votes" / "potions-07.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.make()["round"], "potions-08")

    def test_rounds_made_at_once_get_different_numbers(self) -> None:
        self.put("a.png")
        together, made = threading.Barrier(6), []

        def make() -> None:
            together.wait(5)
            made.append(rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions").name)

        threads = [threading.Thread(target=make) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(made), [f"potions-{number:02d}" for number in range(1, 7)])
        self.assertEqual(sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir()), sorted(made))

    def test_an_unknown_kind_is_refused(self) -> None:
        self.put("a.png")
        with self.assertRaisesRegex(RoundError, "explore, choose, verdict"):
            self.make(kind="vote")

    def test_the_round_stays_when_the_project_moves_on(self) -> None:
        path = self.put("a.png", png(RED))
        item = self.make()["items"][0]
        path.write_bytes(png(BLUE))
        self.assertEqual((self.folder / item["file"]).read_bytes(), png(RED))


@unittest.skipUnless(shutil.which("git"), "no git on this machine")
class Origin(Case):
    def git(self, *arguments: str) -> str:
        done = subprocess.run(["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def test_every_item_says_where_it_comes_from(self) -> None:
        self.put("sub/a.png")
        self.put(".gitignore", "*.tmp\n")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        commit = self.git("rev-parse", "HEAD")
        document = self.make()
        self.assertEqual(document["source"], {"from": "folder", "path": "art", "commit": commit})
        self.assertEqual(document["items"][0]["origin"], {"from": "folder", "path": "art", "commit": commit, "file": "sub/a.png"})

    def test_a_folder_elsewhere_is_named_without_its_place_on_the_machine(self) -> None:
        elsewhere = self.project.parent / "downloads"
        elsewhere.mkdir()
        (elsewhere / "a.png").write_bytes(png())
        document = self.make(source={"folder": str(elsewhere)})
        self.assertEqual(document["source"], {"from": "folder", "path": "downloads"})
        self.assertNotIn(str(self.project.parent), json.dumps(document))

    def test_changes_not_committed_are_told_for_what_a_command_draws(self) -> None:
        self.put("a.png")
        (self.project / "draw.py").write_text("print(1)", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        command = {"run": [sys.executable, "-c", "import os, shutil; shutil.copy('art/a.png', os.environ['KEEPCOOL_OUT'])"]}
        source = {"command": command, "name": "draw"}
        clean = self.make(source=source, allowed=lambda command: True)
        self.assertEqual((clean["uncommitted"], "uncommitted" in clean["items"][0]["origin"]), ([], False))
        (self.project / "draw.py").write_text("print(2)", encoding="utf-8")
        (self.project / "più nuovo.py").write_text("", encoding="utf-8")
        (self.project / "keepcool" / "rules.json").write_text("{}", encoding="utf-8")
        index = (self.project / ".git" / "index").read_bytes()
        changed = self.make(source=source, allowed=lambda command: True)
        self.assertEqual(changed["uncommitted"], ["draw.py", "più nuovo.py"])
        self.assertTrue(changed["items"][0]["origin"]["uncommitted"])
        self.assertEqual((self.project / ".git" / "index").read_bytes(), index, "git is only read")
        self.assertNotIn("uncommitted", self.make())

    def test_a_project_without_git_still_has_rounds(self) -> None:
        self.put("a.png")
        self.assertNotIn("commit", self.make()["source"])

    def test_what_the_list_says_about_the_origin_is_kept(self) -> None:
        self.put("a.png")
        self.listed({"file": "a.png", "origin": {"seed": 11, "model": "some-model", "from": "somewhere"}})
        origin = self.make()["items"][0]["origin"]
        self.assertEqual((origin["seed"], origin["model"], origin["from"]), (11, "some-model", "folder"))


class FromCommand(Case):
    """The command of these tests is this Python, told to write files where KeepCool says."""

    DRAW = "import sys, os, json, pathlib; out = pathlib.Path(sys.argv[1]); assert out == pathlib.Path(os.environ['KEEPCOOL_OUT']); "

    def command(self, code: str, **more: object) -> dict:
        return {"run": [sys.executable, "-c", self.DRAW + code, "{out}"], **more}

    def draw(self, code: str, **more: object) -> dict:
        return self.make(source={"command": self.command(code, **more), "name": "draw", "family": "potions"}, family=None, allowed=lambda command: True)

    def test_a_round_from_a_command_that_writes_a_list(self) -> None:
        content = png(GREEN)
        listed = {"format": "keepcool/sources", "version": 1, "items": [{"subject": "red potion", "frames": [{"file": "a.png", "ms": 40}, {"file": "a.png", "ms": 60}]}]}
        document = self.draw(f"(out / 'a.png').write_bytes({content!r}); (out / 'sources.json').write_text({json.dumps(listed)!r})")
        self.assertEqual((document["round"], document["family"], document["source"]["from"], document["source"]["name"]), ("potions-01", "potions", "command", "draw"))
        (item,) = document["items"]
        self.assertEqual((item["id"], item["type"], [frame["ms"] for frame in item["frames"]]), ("red-potion", "animation", [40, 60]))
        self.assertEqual((self.folder / item["frames"][1]["file"]).read_bytes(), content)
        self.assertEqual((item["origin"]["from"], item["origin"]["run"][-1]), ("command", "{out}"))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["images", "round.json"])
        self.assertEqual([path.name for path in self.folder.parent.iterdir()], ["potions-01"])

    def test_a_round_from_a_command_without_a_list(self) -> None:
        document = self.draw(f"(out / 'vial-1.png').write_bytes({png()!r})")
        self.assertEqual([(item["id"], item["subject"]) for item in document["items"]], [("vial-1", "vial")])

    def test_a_command_nobody_approved_does_not_run(self) -> None:
        marker = self.project / "it-ran"
        command = self.command(f"pathlib.Path({str(marker)!r}).write_text('x')")
        with self.assertRaises(NotAllowed):
            rounds.create(self.project, kind="choose", source={"command": command}, family="potions")
        asked: list = []
        with self.assertRaises(NotAllowed):
            rounds.create(self.project, kind="choose", source={"command": command}, family="potions", allowed=lambda seen: bool(asked.append(seen)))
        self.assertFalse(marker.exists())
        self.assertEqual(asked, [command], "what is approved is the command as the project wrote it")
        self.assertEqual(list((self.project / "keepcool" / "rounds").iterdir()), [])

    def test_a_command_that_fails_says_what_it_said(self) -> None:
        source = {"command": self.command("print('no brush found'); sys.exit(3)")}
        self.refused("ended with 3", "no brush found", source=source, allowed=lambda command: True)

    def test_a_command_that_never_ends_is_stopped(self) -> None:
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 0.5):
            self.refused("still running", source={"command": self.command("import time; time.sleep(30)")}, allowed=lambda command: True)

    def test_a_command_that_is_not_there_is_told(self) -> None:
        self.refused("could not start", source={"command": {"run": ["keepcool-no-such-program"]}}, allowed=lambda command: True)

    def test_the_folder_to_run_in_stays_in_the_project(self) -> None:
        (self.project / "tools").mkdir()
        document = self.draw(f"(out / (pathlib.Path.cwd().name + '.png')).write_bytes({png()!r})", cwd="tools")
        self.assertEqual(document["items"][0]["id"], "tools")
        for cwd in ("..", "missing", str(self.project.parent)):
            with self.subTest(cwd=cwd), self.assertRaisesRegex(RoundError, "folder of the project"):
                self.draw("pass", cwd=cwd)

    def test_a_command_not_written_as_it_should_is_refused(self) -> None:
        for command in ("python draw.py", {"run": "python draw.py"}, {"run": []}, {"run": [""]}, {"run": ["python", 3]}, {"run": ["a\0b"]}, {"run": ["python"], "shell": True}, {"run": ["python"], "cwd": 3}, None):
            with self.subTest(command=command), self.assertRaises(RoundError):
                rounds.check_command(command)
        rounds.check_command({"run": ["python", "draw.py"], "cwd": "tools"})


class Thumbnails(Case):
    def test_a_small_copy_of_what_can_be_drawn(self) -> None:
        self.put("big.png", png(GREEN, 600, 300))
        self.put("cry.wav", wav())
        self.put("logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>")
        self.put("small.png", png(RED, 16, 16))
        self.put("swing.gif", gif((0, 8), (1, 12)))
        big, cry, logo, small, swing = self.make()["items"]
        shrunk = rounds.thumbnail(self.folder, big)
        self.assertEqual(pictures.read_png(shrunk or b""), solid(GREEN, 256, 128))
        self.assertEqual(rounds.thumbnail(self.folder, small), png(RED, 16, 16))
        self.assertEqual(pictures.read_png(rounds.thumbnail(self.folder, swing, frame=1) or b""), solid(GREEN, 2, 2))
        self.assertEqual(pictures.read_png(rounds.thumbnail(self.folder, swing, frame=9) or b""), solid(RED, 2, 2))
        self.assertIsNone(rounds.thumbnail(self.folder, cry))
        self.assertIsNone(rounds.thumbnail(self.folder, logo))
        (self.folder / big["file"]).unlink()
        self.assertIsNone(rounds.thumbnail(self.folder, big))


class Command(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rounds.main(["--project", str(self.project), *arguments])
        return code, out.getvalue(), err.getvalue()

    def declare(self, **config: object) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", config)

    def test_a_round_from_a_folder_and_from_a_declared_source(self) -> None:
        self.put("a.png")
        code, out, _ = self.run_main("--kind", "verdict", "--folder", str(self.art), "--family", "potions")
        self.assertEqual((code, json.loads(out)["round"], json.loads(out)["items"]), (0, "potions-01", 1))
        self.declare(sources={"doors": {"folder": "art", "family": "doors"}})
        code, out, _ = self.run_main("--kind", "explore", "--source", "doors", "--label", "two words")
        document = rounds.read(json.loads(out)["folder"])
        self.assertEqual((code, document["round"], document["kind"], document["label"]), (0, "doors-01", "explore", "two words"))

    def test_what_is_wrong_is_said_and_nothing_is_made(self) -> None:
        self.declare(sources={"none": {"family": "x"}, "both": {"folder": "a", "command": "b"}, "lost": {"command": "lost"}, "drawn": {"command": "draw", "family": "x"}}, commands={"draw": {"run": ["python", "draw.py"]}})
        for name, words in (("none", "only one"), ("both", "only one"), ("lost", "does not declare"), ("drawn", "not been approved"), ("other", "both, drawn, lost, none")):
            with self.subTest(name):
                code, out, err = self.run_main("--kind", "choose", "--source", name)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(words, err)


if __name__ == "__main__":
    unittest.main()
