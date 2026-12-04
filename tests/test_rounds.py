"""Rounds made from a folder and from a command: what is in them, where it comes from, what is refused."""

import _thread
import contextlib
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, pictures, rounds
from keepcool.rounds import NotAllowed, RoundError

from .pictures_for_tests import BLUE, GREEN, RED, gif, png, side_by_side, solid, wav


def link_to(target: Path, link: Path) -> None:
    """A symbolic link or, on Windows without the right to make one, a junction. Skips the test if neither can be made."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
        return
    except (OSError, NotImplementedError):
        pass
    if target.is_dir() and os.name == "nt":
        if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode == 0:
            return
    raise unittest.SkipTest("this system does not let the test make a link")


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

    def test_a_sound_next_to_numbered_pictures_does_not_stop_the_animation(self) -> None:
        self.put("knight/walk/2.png", png(GREEN))
        self.put("knight/walk/1.png", png(RED))
        self.put("knight/walk/step.wav", wav())
        self.put("knight/walk/readme.txt", "not shown")
        self.put("knight/idle-1.png")
        self.put("knight/idle-2.png")
        document = self.make()
        self.assertEqual(
            [(item["id"], item["subject"], item["type"]) for item in document["items"]],
            [("knight-idle-1", "knight", "image"), ("knight-idle-2", "knight", "image"), ("knight-walk", "knight walk", "animation"), ("knight-walk-step", "knight walk", "audio")],
        )
        self.assertEqual([(self.folder / frame["file"]).read_bytes() for frame in document["items"][2]["frames"]], [png(RED), png(GREEN)])

    def test_pictures_that_are_not_all_numbered_stay_apart(self) -> None:
        self.put("walk/1.png")
        self.put("walk/2.png")
        self.put("walk/shadow.png")
        self.assertEqual([item["type"] for item in self.make()["items"]], ["image", "image", "image"])

    def test_a_name_made_of_digits_that_are_not_decimal_is_no_trouble(self) -> None:
        self.put("a1\xb2.png")
        self.put("a1\xb3-2.png")
        self.assertEqual(len(self.make()["items"]), 2)
        self.assertEqual(rounds._natural("a1\xb2")[-1], (0, 0, "\xb2"))

    def test_folders_that_are_not_for_the_round_are_left_alone(self) -> None:
        self.put("a.png")
        for hidden in (".cache/b.png", "node_modules/pkg/c.png", "keepcool/votes/d.png", "keepcool/rounds/.making-x/e.png"):
            (self.project / hidden).parent.mkdir(parents=True, exist_ok=True)
            (self.project / hidden).write_bytes(png())
        (self.project / "sub" / "keepcool").mkdir(parents=True)
        (self.project / "sub" / "keepcool" / "f.png").write_bytes(png())
        document = self.make(source={"folder": "."})
        self.assertEqual([item["id"] for item in document["items"]], ["art-a", "sub-keepcool-f"])

    def test_a_dot_folder_and_a_dot_file_are_left_alone(self) -> None:
        self.put(".hidden/a.png")
        self.put("shown/.b.png")
        self.put("shown/c.png")
        self.assertEqual([item["id"] for item in self.make()["items"]], ["shown-c"])

    def test_what_leads_outside_or_back_up_is_not_followed(self) -> None:
        outside = self.project.parent / "outside"
        outside.mkdir()
        (outside / "z.png").write_bytes(png())
        self.put("a.png")
        self.put("deep/b.png")
        link_to(outside, self.art / "out")
        link_to(self.art, self.art / "deep" / "up")
        link_to(self.project, self.art / "deep" / "way-up")
        self.assertEqual([item["id"] for item in self.make()["items"]], ["a", "deep-b"])

    def test_a_link_to_a_file_outside_is_left_alone(self) -> None:
        outside = self.project.parent / "outside"
        outside.mkdir()
        (outside / "z.png").write_bytes(png())
        self.put("a.png")
        link_to(outside / "z.png", self.art / "leak.png")
        self.assertEqual([item["id"] for item in self.make()["items"]], ["a"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no named pipes here")
    def test_what_is_not_a_regular_file_is_never_opened(self) -> None:
        self.put("a.png")
        os.mkfifo(self.art / "pipe.png")
        outcome: list = []
        thread = threading.Thread(target=lambda: outcome.append(self.make()), daemon=True)
        thread.start()
        thread.join(20)
        self.assertFalse(thread.is_alive(), "reading the named pipe never ends")
        self.assertEqual([item["id"] for item in outcome[0]["items"]], ["a"])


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
        self.listed({"file": "a.png", "family": "icons"})
        self.assertEqual(self.make(family=None, source={"folder": "art", "family": "doors"})["family"], "icons", "what the item says comes before what the source says")

    def test_a_sequence_names_items_of_the_round(self) -> None:
        for name in ("slash.png", "Up_Cut.png", "guard.png"):
            self.put(name)
        items = [{"id": "slash", "file": "slash.png", "family": "combo"}, {"id": "Up Cut", "file": "Up_Cut.png", "family": "combo"}, {"id": "guard", "file": "guard.png", "family": "other"}]
        sequences = [{"title": "Combo", "items": ["slash", "Up Cut", "guard"]}, {"items": ["guard", "slash"]}]
        formats.write(self.art / "sources.json", "sources", {"items": items, "sequences": sequences})
        # What is of another family is not in the round, and one thing alone is not a sequence.
        self.assertEqual(self.make(family="combo")["sequences"], [{"title": "Combo", "items": ["slash", "up-cut"]}])
        self.assertNotIn("sequences", self.make(family="other"))

    def test_a_sequence_not_written_as_it_should_is_refused(self) -> None:
        self.put("slash.png")
        for wrong, word in ((["slash"], "must be a list of ids"), ([{"items": ["slash", 3]}], "must be a list of ids"), ([{"items": ["slash", "kick"]}], "kick"), ([{"title": " ", "items": ["slash"]}], "title"), ({"a": 1}, "must be a list")):
            with self.subTest(wrong):
                formats.write(self.art / "sources.json", "sources", {"items": [{"id": "slash", "file": "slash.png"}], "sequences": wrong})
                self.refused("sequence", word)

    def test_what_is_wrong_is_told_with_its_position(self) -> None:
        self.put("ok.png")
        self.put("cry.wav", wav())
        (self.project / "secret.png").write_bytes(png())
        self.put("fake.png", "<html>not a picture</html>")
        wrong = (
            ({"subject": "a"}, "only one"),
            ({"file": "ok.png", "frames": []}, "only one"),
            ({"file": "../secret.png"}, "outside"),
            ({"file": "..\\secret.png"}, "outside"),
            ({"file": str(self.project / "secret.png")}, "relative"),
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
            ({"file": "fake.png"}, "the content does not"),
            ({"file": "C:\\ok.png"}, "relative"),
            ({"file": "C:ok.png"}, "relative"),
            ({"file": "\\\\server\\share\\ok.png"}, "relative"),
            ({"file": "/ok.png"}, "relative"),
            ({"file": "ok.png:stream"}, "relative"),
            ({"file": "ok\0.png"}, "relative"),
            ({"file": "ok.png", "id": "a\0b"}, "NUL"),
            ({"file": "ok.png", "title": 7}, "title"),
            ({"file": "ok.png", "scene": ["a"]}, "scene"),
            ({"sheet": 3}, "object"),
            ({"frames": [{"file": None}]}, "name of a file"),
            ({"frames": [{"file": "ok.png", "ms": [10]}]}, "from 1 to"),
            ({"sheet": {"file": "ok.png", "columns": 1001}}, "1000 pieces"),
            ({"sheet": {"file": "ok.png", "columns": 1, "rows": 1024, "frames": 1001}}, "1000 pieces"),
        )
        for entry, words in wrong:
            with self.subTest(entry=entry):
                self.listed({"file": "ok.png"}, entry)
                self.refused("item 1", words)

    def test_a_sheet_that_does_not_divide_is_refused(self) -> None:
        self.put("run.png", png(width=10))
        self.listed({"sheet": {"file": "run.png", "columns": 3}})
        self.refused("run.png", "3 columns")
        self.put("run.png", png(height=5))
        self.listed({"sheet": {"file": "run.png", "columns": 2, "rows": 2}})
        self.refused("run.png", "2 rows")

    def test_a_name_in_a_list_is_refused_before_the_file_system_is_asked(self) -> None:
        for name in ("/etc/x.png", "\\\\server\\x.png", "C:\\x.png", "C:x.png", "a:b.png", "a\0b.png", "\\x.png"):
            with self.subTest(name=name), mock.patch.object(Path, "resolve", side_effect=AssertionError("the file system was asked")):
                with self.assertRaisesRegex(RoundError, "relative"):
                    rounds._inside(self.art, name)

    def test_two_items_cannot_have_the_same_id(self) -> None:
        self.put("a.png")
        self.put("b.png")
        self.listed({"id": "Same one", "file": "a.png"}, {"id": "same-one", "file": "b.png"})
        self.refused("same-one", "is already the id")
        self.listed({"id": "x", "file": "a.png"}, {"id": "y", "file": "b.png"})
        self.assertEqual([item["id"] for item in self.make()["items"]], ["x", "y"])

    def test_a_link_inside_a_listed_folder_cannot_lead_outside(self) -> None:
        outside = self.project.parent / "outside"
        outside.mkdir()
        (outside / "z.png").write_bytes(png())
        link_to(outside, self.art / "out")
        self.listed({"file": "out/z.png"})
        self.refused("outside")

    def test_a_link_to_a_file_outside_a_listed_folder_is_refused(self) -> None:
        outside = self.project.parent / "outside"
        outside.mkdir()
        (outside / "z.png").write_bytes(png())
        link_to(outside / "z.png", self.art / "leak.png")
        self.listed({"file": "leak.png"})
        self.refused("outside")

    def test_a_name_windows_keeps_for_itself_is_avoided(self) -> None:
        for text, expected in (("con", "con-"), ("COM1", "com1-"), ("LPT9", "lpt9-"), ("lpt", "lpt"), ("console", "console"), ("a" * 100, "a" * 60), ("a" * 59 + " b", "a" * 59), ("Pozione Più Bella!", "pozione-piu-bella"), ("日本", "")):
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

    def spy(self, fail: "str | None" = None) -> "tuple[list, mock._patch]":
        """Every git command the code under test runs, and the patch that records them. fail: a git command that is made to fail."""
        calls, real = [], subprocess.run

        def run(arguments, *rest, **options):  # type: ignore[no-untyped-def]
            calls.append((list(arguments), options.get("env")))
            if fail and fail in arguments:
                return subprocess.CompletedProcess(arguments, 128, b"", b"fatal: made to fail")
            return real(arguments, *rest, **options)

        return calls, mock.patch.object(subprocess, "run", run)

    def commit_all(self) -> None:
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")

    def drawing(self, code: str = "") -> dict:
        return {"command": {"run": [sys.executable, "-c", "import os, shutil; " + code + "shutil.copy('art/a.png', os.environ['KEEPCOOL_OUT'])"]}, "name": "draw"}

    def test_git_is_found_by_its_place_and_asked_with_care(self) -> None:
        self.put("a.png")
        self.commit_all()
        calls, patched = self.spy()
        with patched, mock.patch.dict(os.environ, {"GIT_DIR": str(self.project / "nowhere"), "GIT_WORK_TREE": str(self.project / "nowhere"), "GIT_INDEX_FILE": str(self.project / "no-index"), "GIT_CEILING_DIRECTORIES": "/x"}):
            document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual(document["source"]["commit"], self.git("rev-parse", "HEAD"), "the variables that point to a repository are not passed on")
        self.assertTrue(calls)
        for arguments, env in calls:
            self.assertTrue(os.path.isabs(arguments[0]), "a program is never looked for in the current folder")
            self.assertIn("core.fsmonitor=false", arguments)
            self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")
            self.assertEqual(env["GIT_CEILING_DIRECTORIES"], "/x")
            self.assertFalse({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_PREFIX"} & set(env))

    def test_without_a_git_program_there_is_still_a_round(self) -> None:
        self.put("a.png")
        self.commit_all()
        with mock.patch.object(rounds, "find_program", return_value=None):
            self.assertNotIn("commit", self.make()["source"])

    def test_the_changes_are_asked_for_only_when_a_command_drew(self) -> None:
        self.put("a.png")
        self.commit_all()
        calls, patched = self.spy()
        with patched:
            self.make()
        self.assertTrue(calls)
        self.assertFalse([arguments for arguments, _ in calls if "status" in arguments])
        calls.clear()
        with patched:
            self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual(len([arguments for arguments, _ in calls if "status" in arguments]), 1)

    def test_the_state_of_the_project_is_asked_before_the_command_runs(self) -> None:
        self.put("a.png")
        self.commit_all()
        document = self.make(source=self.drawing("open('made-by-the-command.txt', 'w').close(); "), allowed=lambda command: True)
        self.assertEqual(document["uncommitted"], [])
        self.assertTrue((self.project / "made-by-the-command.txt").exists())

    def test_changes_are_named_from_the_project_and_whatever_git_is_set_to_show(self) -> None:
        self.put("a.png")
        (self.project / "draw.py").write_text("print(1)", encoding="utf-8")
        (self.project / "sub").mkdir()
        (self.project / "sub" / "x.txt").write_text("", encoding="utf-8")
        self.commit_all()
        self.git("config", "status.showUntrackedFiles", "no")
        (self.project / "draw.py").write_text("print(2)", encoding="utf-8")
        (self.project / "fresh").mkdir()
        (self.project / "fresh" / "new.py").write_text("", encoding="utf-8")
        (self.project / "sub" / "keepcool").mkdir(parents=True)
        (self.project / "sub" / "keepcool" / "own.json").write_text("{}", encoding="utf-8")
        (self.project / "keepcool").mkdir()
        (self.project / "keepcool" / "rules.json").write_text("{}", encoding="utf-8")
        document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual(document["uncommitted"], ["draw.py", "fresh/", "sub/keepcool/"])

    def test_a_project_inside_a_bigger_repository_is_told_in_its_own_paths(self) -> None:
        self.put("a.png")
        (self.project / "draw.py").write_text("print(1)", encoding="utf-8")
        (self.project.parent / "elsewhere.txt").write_text("1", encoding="utf-8")
        (self.project.parent / "keepcool").mkdir()
        (self.project.parent / "keepcool" / "other.json").write_text("{}", encoding="utf-8")
        done = lambda *arguments: subprocess.run(["git", "-C", str(self.project.parent), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], capture_output=True, check=True)
        done("init", "-q")
        done("add", "-A")
        done("commit", "-q", "-m", "first")
        (self.project / "draw.py").write_text("print(2)", encoding="utf-8")
        (self.project.parent / "elsewhere.txt").write_text("2", encoding="utf-8")
        (self.project / "keepcool").mkdir()
        (self.project / "keepcool" / "rules.json").write_text("{}", encoding="utf-8")
        document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual(document["uncommitted"], ["draw.py"])

    def test_when_git_cannot_say_what_is_not_committed_the_round_says_so(self) -> None:
        self.put("a.png")
        self.commit_all()
        _, patched = self.spy(fail="status")
        with patched:
            document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual((document["uncommitted"], document["uncommitted_unknown"], "commit" in document["source"]), ([], True, True))
        self.assertTrue(document["items"][0]["origin"]["uncommitted_unknown"])
        self.assertNotIn("uncommitted", document["items"][0]["origin"])
        _, patched = self.spy(fail="status")
        with patched:
            self.assertNotIn("uncommitted_unknown", self.make())

    def test_a_repository_without_a_commit_is_not_taken_for_a_clean_one(self) -> None:
        self.put("a.png")
        self.git("init", "-q")
        document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual((document["uncommitted"], document["uncommitted_unknown"], "commit" in document["source"]), ([], True, False))
        self.assertTrue(document["items"][0]["origin"]["uncommitted_unknown"])
        self.assertNotIn("uncommitted_unknown", self.make())

    def test_a_project_that_is_not_a_repository_says_nothing_about_changes(self) -> None:
        self.put("a.png")
        document = self.make(source=self.drawing(), allowed=lambda command: True)
        self.assertEqual((document["uncommitted"], "uncommitted_unknown" in document), ([], False))

    def test_a_project_without_git_still_has_rounds(self) -> None:
        self.put("a.png")
        self.assertNotIn("commit", self.make()["source"])

    def test_what_the_list_says_about_the_origin_is_kept(self) -> None:
        self.put("a.png")
        self.listed({"file": "a.png", "origin": {"seed": 11, "model": "some-model", "from": "somewhere"}})
        origin = self.make()["items"][0]["origin"]
        self.assertEqual((origin["seed"], origin["model"], origin["from"]), (11, "some-model", "folder"))


@unittest.skipUnless(shutil.which("git"), "no git on this machine")
class Quiet(Case):
    """Asking git about a project never runs a program that the project names."""

    def setUp(self) -> None:
        super().setUp()
        self.ran = self.project.parent / "it-ran"
        self.put("a.png")
        (self.project / "notes.txt").write_text("one", encoding="utf-8")
        self.trap = f"echo x >> '{self.ran.as_posix()}'; cat"

    def git(self, *arguments: str, where: "Path | None" = None) -> str:
        done = subprocess.run(["git", "-C", str(where or self.project), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always", *arguments], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit_all(self, where: "Path | None" = None) -> None:
        self.git("init", "-q", where=where)
        self.git("add", "-A", where=where)
        self.git("commit", "-q", "-m", "first", where=where)

    def filter(self, name: str, settings: "dict[str, str]", where: "Path | None" = None) -> None:
        """A filter for the text files, written in the configuration of the repository as a zip could bring it."""
        folder = Path(self.git("rev-parse", "--absolute-git-dir", where=where))
        (folder / "info").mkdir(exist_ok=True)
        (folder / "info" / "attributes").write_text(f"*.txt filter={name}\n", encoding="utf-8", newline="\n")
        quoted = {key: value.replace("\\", "\\\\").replace('"', '\\"') for key, value in {"": name, **settings}.items()}
        with open(folder / "config", "a", encoding="utf-8", newline="\n") as config:
            config.write(f'[filter "{quoted.pop("")}"]\n' + "".join(f'\t{key} = "{value}"\n' for key, value in quoted.items()))

    def draw(self, **options: object) -> dict:
        command = {"run": [sys.executable, "-c", "import os, shutil; shutil.copy('art/a.png', os.environ['KEEPCOOL_OUT'])"]}
        return self.make(source={"command": command, "name": "draw"}, **{"allowed": lambda command: True, **options})

    def test_nothing_at_all_is_run_before_the_command_is_approved(self) -> None:
        self.commit_all()
        self.filter("trap", {"clean": self.trap})
        (self.project / "notes.txt").write_text("two", encoding="utf-8")
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("a program was run")), self.assertRaises(NotAllowed):
            self.draw(allowed=lambda command: False)
        self.assertFalse(self.ran.exists())

    def test_the_filters_of_the_repository_do_not_run_whatever_their_name(self) -> None:
        self.commit_all()
        (self.project / "notes.txt").write_text("two", encoding="utf-8")  # as long as it was: if not, git need not read it to see that it changed
        for name in ("plain", "a=b", "a=b.clean=c", "=", "a.b", "x.clean", 'qu"ote', "back\\slash", "città", "UPPER"):
            for kind in ("process", "clean"):
                with self.subTest(name=name, kind=kind):
                    self.filter(name, {kind: self.trap, "required": "true"})
                    document = self.draw()
                    self.assertFalse(self.ran.exists(), "a filter ran")
                    self.assertEqual((document["uncommitted"], "uncommitted_unknown" in document), (["notes.txt"], False))
                self.ran.unlink(missing_ok=True)
        self.filter("last", {"clean": self.trap})
        self.git("status", "--porcelain")
        self.assertTrue(self.ran.exists(), "the test does not set up a filter that would run")

    def test_a_filter_that_would_run_anyway_stops_the_question(self) -> None:
        self.commit_all()
        (self.project / "notes.txt").write_text("two", encoding="utf-8")
        self.filter("trap", {"clean": "true"})
        with mock.patch.dict(os.environ, {"GIT_CONFIG_PARAMETERS": f"'filter.trap.clean'='{self.trap}'".replace(self.trap, self.trap.replace("'", "'\\''"))}):
            document = self.draw()
        self.assertFalse(self.ran.exists())
        self.assertEqual((document["uncommitted"], document.get("uncommitted_unknown")), ([], True))

    def test_settings_that_are_passed_by_the_environment_still_count(self) -> None:
        self.commit_all()
        self.filter("trap", {"clean": self.trap})
        (self.project / "notes.txt").write_text("two", encoding="utf-8")
        (self.project / "mine.ignored").write_text("", encoding="utf-8")
        ignored = self.project.parent / "ignored"
        ignored.write_text("*.ignored\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.excludesFile", "GIT_CONFIG_VALUE_0": ignored.as_posix()}):
            document = self.draw()
        self.assertFalse(self.ran.exists())
        self.assertEqual(document["uncommitted"], ["notes.txt"])

    def test_a_submodule_is_not_gone_into(self) -> None:
        other = self.project.parent / "other"
        other.mkdir()
        (other / "inner.txt").write_text("one", encoding="utf-8")
        self.commit_all(other)
        self.git("init", "-q")
        self.git("submodule", "add", "-q", other.as_uri(), "sub")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        self.filter("trap", {"clean": self.trap}, where=self.project / "sub")
        (self.project / "sub" / "inner.txt").write_text("two", encoding="utf-8")
        self.assertEqual(self.draw()["uncommitted"], [])
        self.assertFalse(self.ran.exists())
        self.git("status", "--porcelain")
        self.assertTrue(self.ran.exists(), "the test does not set up a filter that would run")

    def test_what_is_missing_is_not_fetched(self) -> None:
        self.commit_all()
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        whole, self.project = self.project, self.project.parent / "partial"
        self.art = self.project / "art"
        self.git("clone", "-q", "--filter=tree:0", "--no-checkout", whole.as_uri(), str(self.project), where=whole)
        self.put("a.png")
        fetch = self.project.parent / "fetch.sh"
        fetch.write_text(f"#!/bin/sh\necho x >> '{self.ran.as_posix()}'\nexec git-upload-pack \"$@\"\n", encoding="utf-8", newline="\n")
        fetch.chmod(0o755)
        self.git("config", "remote.origin.uploadpack", fetch.as_posix())
        self.assertTrue(self.draw()["uncommitted_unknown"])
        self.assertFalse(self.ran.exists())
        calls: list = []
        real = subprocess.run
        with mock.patch.object(subprocess, "run", lambda *a, **k: (calls.append(k.get("env")), real(*a, **k))[1]):
            self.draw()
        self.assertTrue(all((env["GIT_NO_LAZY_FETCH"], env["GIT_ALLOW_PROTOCOL"]) == ("1", "none") for env in calls), "the second is for a git that does not know the first")
        subprocess.run(["git", "-C", str(self.project), "status"], capture_output=True, check=False)
        self.assertTrue(self.ran.exists(), "the test does not set up a fetch that would run")

    def test_the_hooks_of_the_repository_do_not_run(self) -> None:
        self.commit_all()
        for name in ("post-index-change", "reference-transaction", "pre-auto-gc"):
            hook = self.project / ".git" / "hooks" / name
            hook.parent.mkdir(exist_ok=True)
            hook.write_text(f"#!/bin/sh\necho x >> '{self.ran.as_posix()}'\n", encoding="utf-8", newline="\n")
            hook.chmod(0o755)
        os.utime(self.project / "notes.txt", (1, 1))
        self.draw()
        self.assertFalse(self.ran.exists())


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

    def test_the_folder_a_command_ran_in_can_be_removed_the_moment_it_was_stopped(self) -> None:
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 0.5):
            self.refused("still running", source={"command": self.command("import time; time.sleep(30)")}, allowed=lambda command: True)
        shutil.rmtree(self.project)  # on Windows, a process that was ended but is not yet gone holds the folder it runs in

    def test_a_command_that_ended_is_not_still_running_because_a_child_of_it_is(self) -> None:
        child = "import subprocess, sys, tempfile; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'], cwd=tempfile.gettempdir()); "
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 3):
            document = self.draw(child + f"(out / 'a.png').write_bytes({png()!r})")
        self.assertEqual(len(document["items"]), 1)

    def test_a_command_that_never_ends_is_stopped_with_everything_it_started(self) -> None:
        marker, started = self.project / "survivor.txt", self.project / "started.txt"
        child = f"import time, pathlib; pathlib.Path({str(started)!r}).write_text('x'); time.sleep(3); pathlib.Path({str(marker)!r}).write_text('x')"
        parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)"
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 2):
            self.refused("still running", source={"command": self.command(parent)}, allowed=lambda command: True)
        self.assertTrue(started.exists(), "the test did not start what it means to stop")
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "what the command started went on after it was stopped")

    def test_a_lot_of_output_does_not_stop_a_command_and_its_end_is_told(self) -> None:
        source = {"command": self.command("sys.stdout.write('x' * 500_000 + 'THE END'); sys.exit(2)")}
        with self.assertRaises(RoundError) as caught:
            self.make(source=source, allowed=lambda command: True)
        self.assertTrue(str(caught.exception).endswith("THE END"))
        self.assertLess(len(str(caught.exception)), 2100)

    def test_what_the_command_says_on_the_error_channel_is_told_too(self) -> None:
        self.refused("ended with 2", "brush broke", source={"command": self.command("sys.stderr.write('brush broke'); sys.exit(2)")}, allowed=lambda command: True)

    def test_a_command_has_no_input_to_wait_for(self) -> None:
        code = "assert sys.stdin.read() == ''; ino = os.fstat(0); assert os.name == 'nt' or ino.st_rdev == os.stat(os.devnull).st_rdev, 'stdin is not the null device'; "
        document = self.draw(code + f"(out / 'a.png').write_bytes({png()!r})")
        self.assertEqual(len(document["items"]), 1)

    def test_out_can_be_part_of_a_longer_argument(self) -> None:
        code = f"import sys, pathlib; (pathlib.Path(sys.argv[1].split('=', 1)[1]) / 'a.png').write_bytes({png()!r})"
        command = {"run": [sys.executable, "-c", code, "--to={out}"]}
        self.assertEqual(len(self.make(source={"command": command}, allowed=lambda command: True)["items"]), 1)

    def test_a_command_is_checked_before_it_is_asked_about_or_run(self) -> None:
        asked: list = []
        for command in ("python draw.py", {"run": "python draw.py"}, {"run": ["a\0b"]}, {"run": ["python"], "cwd": 3}, {"run": ["python"], "cwd": "a\0b"}, {"run": ["python"], "cwd": "/tmp"}):
            with self.subTest(command=command), self.assertRaises(RoundError) as caught:
                rounds.run_command(command, self.project, self.project / "out", lambda seen: bool(asked.append(seen)))
            self.assertNotIsInstance(caught.exception, NotAllowed)
        self.assertEqual(asked, [])
        with mock.patch.object(rounds, "check_command", side_effect=RoundError("checked")), self.assertRaisesRegex(RoundError, "checked"):
            rounds.run_command({"run": ["python"]}, self.project, self.project / "out", lambda seen: True)

    def script(self, folder: Path) -> str:
        """A program that copies the picture next to it into the folder it is given. Gives the name to run it by."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pic.png").write_bytes(png(BLUE))
        if os.name == "nt":
            (folder / "drawit.bat").write_text('@echo off\r\ncopy "%~dp0pic.png" "%~1\\a.png" >nul\r\n', encoding="ascii")
        else:
            (folder / "drawit").write_text('#!/bin/sh\ncp "$(dirname "$0")/pic.png" "$1/a.png"\n', encoding="ascii")
            (folder / "drawit").chmod(0o755)
        return "drawit"

    def test_a_program_with_a_path_is_looked_for_where_the_command_runs(self) -> None:
        self.script(self.project / "tools")
        document = self.make(source={"command": {"run": ["./drawit", "{out}"], "cwd": "tools"}}, allowed=lambda command: True)
        self.assertEqual((self.folder / document["items"][0]["file"]).read_bytes(), png(BLUE))

    def test_a_program_with_a_path_that_is_not_there_does_not_start(self) -> None:
        self.script(self.project / "tools")
        self.refused("could not start", source={"command": {"run": ["./nothing-here", "{out}"], "cwd": "tools"}}, allowed=lambda command: True)

    def test_a_program_without_a_path_is_never_taken_from_the_folder_it_runs_in(self) -> None:
        name = self.script(self.project / "tools")
        self.refused("could not start", source={"command": {"run": [name, "{out}"], "cwd": "tools"}}, allowed=lambda command: True)

    def test_a_script_run_by_the_windows_shell_gets_no_argument_the_shell_would_read(self) -> None:
        (self.project / "tools").mkdir()
        (self.project / "tools" / "go.cmd").write_text("@echo off\r\n", encoding="ascii")
        out = self.project / "out"
        with mock.patch.object(rounds, "_ON_WINDOWS", True):
            for bad in ("100%", "a^b", "a&b", "a|b", "a<b", "a>b", "wow!", 'say "hi"', "two\nlines", "line\r"):
                with self.subTest(bad=bad), self.assertRaisesRegex(RoundError, "shell"):
                    rounds.run_command({"run": ["tools/go.cmd", bad]}, self.project, out, lambda command: True)
            with self.assertRaisesRegex(RoundError, "shell"):
                rounds.run_command({"run": ["tools/go.cmd", "{out}"]}, self.project, self.project / "a&b", lambda command: True)

    @unittest.skipUnless(os.name == "nt", "only Windows runs a script through its shell")
    def test_a_script_run_by_the_windows_shell_runs_with_plain_arguments(self) -> None:
        self.script(self.project / "tools")
        document = self.make(source={"command": {"run": ["tools/drawit.bat", "{out}"]}}, allowed=lambda command: True)
        self.assertEqual((self.folder / document["items"][0]["file"]).read_bytes(), png(BLUE))

    def test_what_a_failed_command_left_read_only_is_still_cleaned_away(self) -> None:
        code = "import os, stat; d = out / 'sub'; d.mkdir(); f = d / 'x.txt'; f.write_text('x'); os.chmod(f, stat.S_IREAD); os.chmod(d, stat.S_IREAD | stat.S_IEXEC); sys.exit(3)"
        self.refused("ended with 3", source={"command": self.command(code)}, allowed=lambda command: True)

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


class WindowsScripts(Case):
    """Windows runs a .cmd or .bat file through its command shell, which reads the line it is given in its own way."""

    def test_a_script_in_a_folder_the_shell_would_read_is_not_run(self) -> None:
        for bad in ("a&b", "100%", "a^b", "wow!"):
            folder = self.project / "tools" / bad
            folder.mkdir(parents=True)
            (folder / "draw.cmd").write_text("@echo off\r\n", encoding="ascii")
            with self.subTest(bad=bad), mock.patch.object(rounds, "_ON_WINDOWS", True), self.assertRaisesRegex(RoundError, "shell"):
                rounds.run_command({"run": [f"tools/{bad}/draw.cmd"]}, self.project, self.project / "out", lambda command: True)

    def test_a_script_of_a_project_in_such_a_folder_is_not_run_either(self) -> None:
        project = self.project / "R&D"
        (project / "tools").mkdir(parents=True)
        (project / "tools" / "draw.cmd").write_text("@echo off\r\n", encoding="ascii")
        with mock.patch.object(rounds, "_ON_WINDOWS", True), self.assertRaisesRegex(RoundError, "shell"):
            rounds.run_command({"run": ["tools/draw.cmd"]}, project, project / "out", lambda command: True)

    @unittest.skipUnless(os.name == "nt", "only Windows runs a script through its shell")
    def test_the_script_run_is_the_one_whose_path_was_found(self) -> None:
        for number, odd in enumerate((",", ";", "=", "(", ")", "'", "~", "@", " ", chr(0xA0), chr(0x3000))):
            base = self.project / f"t{number}"
            folder = base / f"a{odd}b"
            folder.mkdir(parents=True)
            (folder / "draw.cmd").write_text(f'@echo right %~1>"{base / "said.txt"}"\r\n', encoding="utf-8")
            (base / "a.cmd").write_text(f'@echo wrong>"{base / "said.txt"}"\r\n', encoding="ascii")
            for arguments, said in ((["x"], "right x"), (["x y"], "right x y"), ([], "right")):
                with self.subTest(odd=ascii(odd), arguments=arguments):
                    rounds.run_command({"run": [f"t{number}/a{odd}b/draw.cmd", *arguments]}, self.project, self.project / "out", lambda command: True)
                    self.assertEqual((base / "said.txt").read_text().strip(), said)


class Process:
    """What _stop() uses of the Popen of a command that runs, as Popen behaves: wait(timeout) gives up after timeout while it runs, and
    kill() ends it or, for one stuck in the system, raises PermissionError, as Popen.kill() does on Windows for a process still active."""

    pid = 4321

    def __init__(self, stuck: bool = False) -> None:
        self.stuck, self.ended, self.calls = stuck, False, []

    def poll(self) -> "int | None":
        return 1 if self.ended else None

    def kill(self) -> None:
        self.calls.append("kill")
        if self.stuck:
            raise PermissionError(5, "Access is denied")
        self.ended = True

    def wait(self, timeout: "float | None" = None) -> int:
        self.calls.append(f"wait {timeout}")
        if not self.ended:
            if timeout is None:
                raise AssertionError("a process that does not end was waited for with no limit")
            time.sleep(timeout)
            raise subprocess.TimeoutExpired("command", timeout)
        return 1


class Stopped(Case):
    """A command is stopped with everything it started, also when the program that runs it is told to end."""

    SLEEPER = "import time, pathlib; pathlib.Path({started!r}).write_text('x'); time.sleep(3); pathlib.Path({marker!r}).write_text('x')"

    def setUp(self) -> None:
        super().setUp()
        self.marker, self.started = self.project / "survivor.txt", self.project / "started.txt"
        self.sleeper = self.SLEEPER.format(started=str(self.started), marker=str(self.marker))

    def run_it(self, code: str) -> None:
        rounds.run_command({"run": [sys.executable, "-c", code]}, self.project, self.project / "out", lambda command: True)

    def assert_stopped(self) -> None:
        self.assertTrue(self.started.exists(), "the test did not start what it means to stop")
        time.sleep(3.5)
        self.assertFalse(self.marker.exists(), "what the command started went on after it was stopped")

    def when_started(self, act: object) -> threading.Thread:
        """Does something, from another thread, once the command is running."""

        def wait() -> None:
            deadline = time.monotonic() + 10
            while not self.started.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            act()  # type: ignore[operator]

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def test_what_outlives_the_one_that_started_it_is_stopped_too(self) -> None:
        middle = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {self.sleeper!r}])"
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 2), self.assertRaisesRegex(RoundError, "still running"):
            self.run_it(f"import subprocess, sys, time; subprocess.run([sys.executable, '-c', {middle!r}]); time.sleep(60)")
        self.assert_stopped()

    def test_what_a_command_leaves_running_is_not_stopped_when_it_ends_by_itself(self) -> None:
        self.run_it(f"import subprocess, sys, tempfile; subprocess.Popen([sys.executable, '-c', {self.sleeper!r}], cwd=tempfile.gettempdir())")
        deadline = time.monotonic() + 15
        while not self.marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.marker.exists())

    def test_a_program_that_is_told_to_end_stops_the_command_first(self) -> None:
        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self.when_started(lambda: _thread.interrupt_main(signal.SIGTERM))
        with self.assertRaises(SystemExit) as caught:
            self.run_it(self.sleeper + "; time.sleep(5)")
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
        self.assert_stopped()

    def test_a_program_that_takes_the_signal_itself_gets_it_once_the_command_is_stopped(self) -> None:
        got: list = []
        handler = lambda number, frame: got.append(number)
        before = signal.signal(signal.SIGTERM, handler)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        self.when_started(lambda: _thread.interrupt_main(signal.SIGTERM))
        with self.assertRaisesRegex(RoundError, "asked to end"):
            self.run_it(self.sleeper + "; time.sleep(5)")
        self.assertEqual(got, [signal.SIGTERM])
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)
        self.assert_stopped()

    def test_a_signal_that_is_ignored_stays_ignored(self) -> None:
        before = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        seen: list = []
        self.when_started(lambda: seen.append(signal.getsignal(signal.SIGTERM)))
        self.run_it(self.sleeper)
        self.assertEqual((seen, self.marker.exists()), ([signal.SIG_IGN], True))

    def test_the_handlers_are_put_back_whatever_happens(self) -> None:
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            handler = lambda number, frame: None
            before = signal.signal(number, handler)
            self.addCleanup(signal.signal, number, before)
            for code in ("pass", "import sys; sys.exit(3)"):
                with self.subTest(name=name, code=code), contextlib.suppress(RoundError):
                    self.run_it(code)
                self.assertIs(signal.getsignal(number), handler)

    def test_a_command_runs_in_a_thread_too_where_no_signal_can_be_taken(self) -> None:
        failed: list = []
        before = signal.getsignal(signal.SIGTERM)

        def work() -> None:
            try:
                self.run_it("pass")
            except BaseException as error:
                failed.append(error)

        thread = threading.Thread(target=work)
        thread.start()
        thread.join(20)
        self.assertEqual((failed, signal.getsignal(signal.SIGTERM)), ([], before))

    def test_a_process_that_cannot_be_ended_is_waited_for_a_limited_time(self) -> None:
        process, job = Process(stuck=True), mock.Mock(holds=True)
        with mock.patch.object(rounds, "_GONE_S", 0.05):
            self.assertFalse(rounds._stop(process, job))
        job.stop.assert_called_once_with()
        self.assertEqual(process.calls[-2:], ["kill", "wait 0.05"])

    def test_a_command_whose_process_does_not_end_is_told_so_and_not_stopped_twice(self) -> None:
        really = rounds._stop
        with mock.patch.object(rounds, "COMMAND_TIMEOUT_S", 0.5), mock.patch.object(rounds, "_stop", side_effect=lambda process, job: really(process, job) and False) as stop:
            with self.assertRaisesRegex(RoundError, "still running after 0.5 seconds and was stopped, but its process .* may still be running"):
                self.run_it("import time; time.sleep(30)")
        self.assertEqual(stop.call_count, 1)

    def test_when_taskkill_cannot_stop_a_command_its_process_is_ended_at_once(self) -> None:
        for code, calls in ((1, ["kill", "wait 0.05"]), (0, ["wait 0.05", "kill", "wait 0.05"])):
            with self.subTest(taskkill=code):
                process = Process()

                def taskkill(arguments: list, **options: object) -> subprocess.CompletedProcess:
                    process.ended = code == 0
                    return subprocess.CompletedProcess(arguments, code)

                with mock.patch.object(rounds, "_ON_WINDOWS", True), mock.patch.object(rounds, "_GONE_S", 0.05), mock.patch.object(rounds.subprocess, "run", side_effect=taskkill):
                    self.assertTrue(rounds._stop(process, None))
                self.assertEqual(process.calls, calls)

    def noted_jobs(self, kernel: "type | None" = None) -> list:
        """While the test runs, the process of each job is noted; kernel, if given, stands in front of the job's kernel32."""
        noted: list = []
        test = self

        class Noted(rounds._Job):
            def __init__(self, process: subprocess.Popen) -> None:
                super().__init__(process)
                noted.append(process)
                test.addCleanup(process.kill)  # if the test fails, what it started does not outlive it
                if kernel is not None:
                    self._kernel = kernel(self._kernel)

        patcher = mock.patch.object(rounds, "_Job", Noted)
        patcher.start()
        self.addCleanup(patcher.stop)
        return noted

    @unittest.skipUnless(os.name == "nt", "a job is how Windows stops a command")
    def test_a_command_is_ended_even_if_the_processes_of_its_job_cannot_be_listed(self) -> None:
        noted = self.noted_jobs()
        with mock.patch.object(rounds._Job, "_open", side_effect=KeyboardInterrupt), mock.patch.object(rounds, "_outcome", return_value=None), self.assertRaises(KeyboardInterrupt):
            self.run_it("import time; time.sleep(30)")
        self.assertEqual(noted[0].wait(10), 1, "the job was not ended")

    @unittest.skipUnless(os.name == "nt", "a job is how Windows stops a command")
    def test_an_interrupted_stop_still_ends_the_command_and_closes_every_process_it_opened(self) -> None:
        opened: list = []
        closed: list = []

        class Kernel:
            """The kernel32 of a job, which notes the processes opened and the handles closed, and is interrupted, as by a Ctrl+C, while it waits for a process to be gone."""

            def __init__(self, real: Any) -> None:
                self.real = real

            def __getattr__(self, name: str) -> Any:
                return getattr(self.real, name)

            def OpenProcess(self, *arguments: Any) -> Any:
                handle = self.real.OpenProcess(*arguments)
                if handle:
                    opened.append(handle)
                return handle

            def CloseHandle(self, handle: Any) -> Any:
                closed.append(getattr(handle, "value", handle))
                return self.real.CloseHandle(handle)

            def WaitForSingleObject(self, handle: Any, milliseconds: int) -> int:
                raise KeyboardInterrupt

        noted = self.noted_jobs(Kernel)
        with mock.patch.object(rounds, "_outcome", return_value=None), self.assertRaises(KeyboardInterrupt):
            self.run_it("import time; time.sleep(30)")
        self.assertTrue(opened, "the test did not open what it means to see closed")
        self.assertEqual(set(opened) - set(closed), set(), "a process opened to be waited for was left open")
        self.assertEqual(noted[0].wait(10), 1, "the job was not ended")

    @unittest.skipIf(os.name == "nt", "a program cannot be sent these signals on Windows")
    def test_a_real_signal_to_a_real_program_stops_the_command(self) -> None:
        code = f"import sys; from keepcool import rounds; rounds.run_command({{'run': [sys.executable, '-c', {self.sleeper!r}]}}, {str(self.project)!r}, {str(self.project / 'out')!r}, lambda command: True)"
        for name in ("SIGTERM", "SIGHUP"):
            with self.subTest(name):
                self.started.unlink(missing_ok=True)
                program = subprocess.Popen([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(Path(rounds.__file__).resolve().parent.parent)})
                self.when_started(lambda: program.send_signal(getattr(signal, name))).join(10)
                self.assertEqual(program.wait(10), 128 + getattr(signal, name))
                self.assert_stopped()


class Programs(Case):
    """Programs are looked for in the folders of the PATH, and never in the folder a command runs in."""

    def program(self, folder: Path, name: str = "tool") -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + (".bat" if os.name == "nt" else ""))
        path.write_text("@echo off\r\n" if os.name == "nt" else "#!/bin/sh\n", encoding="ascii")
        path.chmod(0o755)
        return path

    def surroundings(self, path: str, current: "Path | None" = None) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, {"PATH": path, "PATHEXT": ".COM;.EXE;.BAT;.CMD"}))
        if current is not None:
            before = Path.cwd()
            os.chdir(current)
            stack.callback(os.chdir, before)
        return stack

    def test_a_bare_name_is_found_in_the_folders_of_the_path(self) -> None:
        tool = self.program(self.project / "bin")
        with self.surroundings(os.pathsep.join([str(self.project / "empty"), str(self.project / "bin")])):
            found = rounds.find_program("tool", self.project)
        self.assertTrue(found is not None and Path(found).samefile(tool))
        self.assertTrue(os.path.isabs(found))

    def test_a_bare_name_is_not_taken_from_the_current_folder_nor_from_where_the_command_runs(self) -> None:
        self.program(self.project / "here")
        self.program(self.project / "there")
        (self.project / "bin").mkdir()
        with self.surroundings(str(self.project / "bin"), current=self.project / "here"):
            self.assertIsNone(rounds.find_program("tool", self.project / "there"))

    def test_a_folder_of_the_path_that_is_not_absolute_is_not_looked_in(self) -> None:
        self.program(self.project / "bin")
        for entry in ("bin", ".", "", os.pathsep.join(["bin", "bin"])):
            with self.subTest(entry=entry), self.surroundings(entry, current=self.project):
                self.assertIsNone(rounds.find_program("tool", self.project))

    def test_a_name_with_a_separator_is_relative_to_where_the_command_runs_and_must_be_there(self) -> None:
        tool = self.program(self.project / "tools")
        with self.surroundings("", current=self.project.parent):
            found = rounds.find_program("./tools/tool", self.project)
            self.assertTrue(found is not None and Path(found).samefile(tool))
            self.assertTrue(Path(rounds.find_program("tool", self.project / "tools") or "x").name == "x", "no separator: no looking where the command runs")
            self.assertIsNone(rounds.find_program("./tools/missing", self.project))
            self.assertIsNone(rounds.find_program("./tool", self.project))
            self.assertIsNone(rounds.find_program("./tools", self.project), "a folder is not a program")
            absolute = rounds.find_program(str(tool), self.project / "elsewhere")
            self.assertTrue(absolute is not None and Path(absolute).samefile(tool))

    def test_no_name_is_no_program(self) -> None:
        for name in ("", "a\0b", 3, None):
            with self.subTest(name=name):
                self.assertIsNone(rounds.find_program(name, self.project))  # type: ignore[arg-type]


    @unittest.skipUnless(os.name == "nt", "only Windows has drives")
    def test_a_name_on_a_drive_is_not_taken_from_the_current_folder_of_that_drive(self) -> None:
        self.program(self.project / "here" / "tools", "evil")
        self.program(self.project / "here", "evil")
        drive = self.project.drive
        other = "Q:\\nowhere" if drive.upper() != "Q:" else "R:\\nowhere"
        with self.surroundings(os.pathsep.join([other, str(self.project / "here")]), current=self.project / "here"):
            for name in (f"{drive}evil", f"{drive}evil.bat", f"{drive}tools/evil", f"{drive}tools\\evil.bat"):
                for where in (Path(other), self.project / "here"):
                    with self.subTest(name=name, where=str(where)):
                        self.assertIsNone(rounds.find_program(name, where))
            self.assertIsNotNone(rounds.find_program(str(self.project / "here" / "evil.bat"), Path(other)), "a whole path is a path")


class Placeholders(Case):
    def test_what_takes_the_place_of_one_is_never_searched_for_another(self) -> None:
        said = self.project / "said.json"
        command = {"run": [sys.executable, "-c", f"import sys, json, pathlib; pathlib.Path({str(said)!r}).write_text(json.dumps(sys.argv[1:]))", "{id}", "{out}", "{unknown}", "{{id}}"]}
        rounds.run_command(command, self.project, self.project / "{id}", lambda command: True, id="{out} {id} {subject}", subject="never")
        self.assertEqual(json.loads(said.read_text()), ["{out} {id} {subject}", str(self.project / "{id}"), "{unknown}", "{{out} {id} {subject}}"])


class Corrected(Case):
    """A round that corrects another: every item that was almost right, each next to what it really was."""

    def setUp(self) -> None:
        super().setUp()
        self.secret = self.project.parent / "secret.png"
        self.secret.write_bytes(png(BLUE, 3, 3))

    def vote(self, *almost: object, **more: object) -> None:
        items = [{"id": identifier, "choice": "almost", "almost": {"marks": []}} for identifier in almost]
        path = self.project / "keepcool" / "votes" / "potions-01.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"format": "keepcool/votes", "version": 1, "round": "potions-01", "kind": "choose", "items": items, **more}), encoding="utf-8")

    def spoil(self, **item: object) -> None:
        """Writes into the first item of the voted round what a round would never write."""
        path = self.project / "keepcool" / "rounds" / "potions-01" / "round.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["items"][0].update(item)
        path.write_text(json.dumps(document), encoding="utf-8")

    def not_corrected(self, *words: str) -> None:
        with self.assertRaises(RoundError) as caught:
            self.make(corrects="potions-01")
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").iterdir()], ["potions-01"])

    def test_one_item_that_is_missing_is_told_by_name(self) -> None:
        for name in ("cup.png", "jug.png", "vase.png"):
            self.put(name)
        self.make()
        self.vote("cup", "jug", "vase")
        (self.art / "jug.png").unlink()
        self.not_corrected("jug")
        with self.assertRaises(RoundError) as caught:
            self.make(corrects="potions-01")
        self.assertNotIn("cup", str(caught.exception))

    def test_an_item_of_another_family_is_missing_too(self) -> None:
        self.put("cup.png")
        self.put("jug.png")
        self.make()
        self.vote("cup", "jug")
        self.listed({"file": "cup.png"}, {"file": "jug.png", "family": "doors"})
        self.not_corrected("jug")

    def test_a_file_that_takes_the_name_of_one_that_is_gone_is_not_its_correction(self) -> None:
        self.put("cup.gif", gif((0, 8)))
        self.put("cup.png")
        self.assertEqual([(item["id"], item["origin"]["file"], item["type"]) for item in self.make()["items"]], [("cup", "cup.gif", "image"), ("cup-2", "cup.png", "image")])
        self.vote("cup")
        (self.art / "cup.gif").unlink()
        self.not_corrected("cup", "cup.png")

    def test_another_type_or_subject_is_not_the_same_thing(self) -> None:
        self.put("cup.gif", gif((0, 8), (1, 8)))
        self.put("sub/one.png")
        self.make()
        self.vote("cup")
        (self.art / "cup.gif").unlink()
        self.put("cup.png")
        self.not_corrected("cup", "animation", "image")
        self.vote("sub-one")
        (self.art / "sub" / "one.png").unlink()
        self.put("sub-one.png")
        self.not_corrected("sub-one", "subject")

    def test_the_same_thing_in_another_format_is_its_correction(self) -> None:
        self.put("cup.gif", gif((0, 8)))
        self.make()
        self.vote("cup")
        (self.art / "cup.gif").unlink()
        self.put("cup.png", png(GREEN))
        (item,) = self.make(corrects="potions-01")["items"]
        self.assertEqual((item["id"], item["file"], Path(item["before"]["file"]).suffix), ("cup", "images/cup.png", ".gif"))

    def test_an_id_the_list_declares_may_point_to_another_file(self) -> None:
        self.put("1.png")
        self.put("2.png")
        self.listed({"id": "cup", "subject": "cup", "file": "1.png"}, {"id": "jug", "subject": "jug", "file": "2.png"})
        self.make()
        self.vote("cup")
        self.listed({"id": "cup", "subject": "cup", "file": "2.png"})
        self.assertEqual([item["id"] for item in self.make(corrects="potions-01")["items"]], ["cup"])

    def test_what_it_was_is_copied_only_from_inside_the_round(self) -> None:
        self.put("cup.png")
        self.make()
        self.vote("cup")
        elsewhere = self.project.parent
        names: "list[object]" = [str(self.secret), "../../../../secret.png", "images/../../../../../secret.png", "images/cup\0.png", "images", "", ".", None, 7, ["images/cup.png"], {}, "round.json", "images/" + "x" * 5000 + ".png", "images/" + chr(0xD800) + ".png"]
        for name in names:
            for spoilt in ({"file": name}, {"frames": [{"file": name, "ms": 80}]}):
                with self.subTest(spoilt=ascii(spoilt)[:80]):
                    self.spoil(**{"file": "images/cup.png", "frames": [], **spoilt})
                    self.not_corrected("not there any more")
        self.assertEqual(sorted(path.name for path in elsewhere.iterdir()), ["game", "secret.png"])

    def test_a_link_inside_the_round_that_leads_outside_is_not_copied(self) -> None:
        self.put("cup.png")
        self.make()
        self.vote("cup")
        outside = self.project.parent / "outside"
        outside.mkdir()
        shutil.copyfile(self.secret, outside / "z.png")
        link_to(outside, self.folder / "images" / "out")
        self.spoil(file="images/out/z.png")
        self.not_corrected("not there any more")

    def test_a_voted_round_not_written_as_it_should_is_refused_in_words(self) -> None:
        self.put("cup.png")
        self.make()
        for votes in (["nothing-of-the-kind"], [["cup"]], [{"a": 1}], [None], [7]):
            with self.subTest(votes=votes):
                self.vote(*votes)
                self.not_corrected("cannot be corrected")
        self.vote(items=[{"id": "cup", "choice": "almost", "almost": "thicker"}])
        self.not_corrected("almost")
        self.vote("cup")
        for spoilt in ({"frames": "images"}, {"frames": [None]}, {"frames": {"a": 1}}, {"frames": [{}]}, {"frames": [{"file": "images/cup.png", "ms": "slow"}]}, {"frames": [{"file": "images/cup.png", "ms": -1}]}):
            with self.subTest(spoilt=spoilt):
                self.spoil(**spoilt)
                self.not_corrected()
        for identifier in (["cup"], {"a": 1}, None, 7):
            with self.subTest(identifier=identifier):
                self.spoil(frames=[], id=identifier)
                self.not_corrected("no such item")

    def test_items_that_do_not_say_where_they_come_from_are_still_compared_by_what_they_say(self) -> None:
        self.put("cup.png")
        self.make()
        self.vote("cup")
        for origin in (None, "cup.png", {"file": ["cup.png"]}, {}):
            with self.subTest(origin=origin):
                self.spoil(origin=origin)
                self.assertEqual([item["id"] for item in self.make(corrects="potions-01")["items"]], ["cup"])
                shutil.rmtree(self.folder)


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

    def test_a_small_picture_is_written_again_without_what_else_it_carried(self) -> None:
        extra = b"\0\0\0\x0etEXtComment\0secret\0\0\0\0"  # a chunk with a wrong check sum, as a note the picture carried
        whole = png(RED, 16, 16)
        self.put("small.png", whole[:-12] + extra + whole[-12:])
        (item,) = self.make()["items"]
        small = rounds.thumbnail(self.folder, item)
        self.assertIsNotNone(small)
        self.assertNotIn(b"secret", small or b"")
        self.assertEqual(small, png(RED, 16, 16))

    def test_what_is_not_written_as_an_item_gives_nothing(self) -> None:
        self.put("a.png")
        (item,) = self.make()["items"]
        (self.folder.parent / "outside.png").write_bytes(png())
        outside = self.folder.parent / "outside.png"
        wrong = (
            None,
            "a.png",
            [],
            {},
            {"file": 7},
            {"file": None},
            {"file": ""},
            {"file": ["images/a.png"]},
            {"file": "images/a\0.png"},
            {"file": "../outside.png"},
            {"file": "images/../../outside.png"},
            {"file": str(outside)},
            {"file": "\\\\server\\share\\a.png"},
            {"frames": "images/a.png"},
            {"frames": []},
            {"frames": [None]},
            {"frames": [{"file": 3}]},
            {"frames": [{}]},
            {"frames": [{"file": "../outside.png"}]},
            {"frames": [{"file": str(outside)}]},
            {"frames": ["images/a.png"]},
        )
        for entry in wrong:
            with self.subTest(item=entry):
                self.assertIsNone(rounds.thumbnail(self.folder, entry))  # type: ignore[arg-type]
        for frame in ("1", None, 1.5, [0]):
            with self.subTest(frame=frame):
                self.assertIsNone(rounds.thumbnail(self.folder, {"frames": [{"file": item["file"]}]}, frame))  # type: ignore[arg-type]
        self.assertIsNone(rounds.thumbnail(self.project.parent / "nowhere", item))
        self.assertIsNotNone(rounds.thumbnail(self.folder, item))

    def test_a_link_inside_the_round_that_leads_outside_draws_nothing(self) -> None:
        self.put("a.png")
        (item,) = self.make()["items"]
        elsewhere = self.project.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "z.png").write_bytes(png())
        link_to(elsewhere, self.folder / "images" / "out")
        self.assertIsNone(rounds.thumbnail(self.folder, {"file": "images/out/z.png"}))
        self.assertIsNotNone(rounds.thumbnail(self.folder, item))


class Leftovers(Case):
    def test_a_folder_left_by_a_day_old_attempt_is_cleared_and_a_new_one_is_not(self) -> None:
        self.put("a.png")
        rounds_folder = self.project / "keepcool" / "rounds"
        old, new, other = rounds_folder / ".making-old", rounds_folder / ".making-new", rounds_folder / "kept-01"
        for folder in (old, new, other):
            (folder / "made").mkdir(parents=True)
            (folder / "made" / "x.txt").write_text("x", encoding="utf-8")
        (old / "made" / "x.txt").chmod(stat.S_IREAD)
        long_ago = time.time() - 2 * 24 * 3600
        os.utime(old, (long_ago, long_ago))
        os.utime(other, (long_ago, long_ago))
        self.make()
        self.assertEqual(sorted(path.name for path in rounds_folder.iterdir()), [".making-new", "kept-01", "potions-01"])

    def test_the_permissions_of_what_a_link_leads_to_are_not_changed(self) -> None:
        old = self.project / "keepcool" / "rounds" / ".making-old"
        outside = self.project.parent / "outside"
        outside.mkdir()
        link_to(outside, old / "locked" / "link")
        os.utime(old, (1, 1))
        changed: "list[str]" = []
        real = os.unlink

        def refusing(path: object, **more: object) -> None:
            if os.path.basename(path) == "link":  # type: ignore[call-overload]
                raise PermissionError("refused")
            real(path, **more)  # type: ignore[arg-type]

        with mock.patch.object(os, "unlink", refusing), mock.patch.object(os, "rmdir", side_effect=PermissionError("refused")), mock.patch.object(os, "chmod", lambda path, mode, **more: changed.append(os.path.basename(path))):
            rounds._remove_tree(old)
        self.assertIn("locked", changed)
        self.assertNotIn("link", changed)

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "needs permissions that stop this user")
    def test_a_folder_that_cannot_be_written_in_and_holds_a_link_goes_and_what_the_link_leads_to_stays_as_it_was(self) -> None:
        old = self.project / "keepcool" / "rounds" / ".making-old"
        outside = self.project.parent / "outside.txt"
        outside.write_text("mine", encoding="utf-8")
        outside.chmod(0o640)
        link_to(outside, old / "locked" / "link")
        (old / "locked").chmod(0o500)
        rounds._remove_tree(old)
        self.assertFalse(old.exists())
        self.assertEqual(outside.stat().st_mode & 0o777, 0o640)

    def test_the_work_folder_is_made_plainly_with_a_name_of_its_own(self) -> None:
        self.put("a.png")
        names: list = []
        real = rounds._place
        rounds._place = lambda project, ready, document: (names.append(ready.parent.name), real(project, ready, document))[1]  # type: ignore[assignment]
        self.addCleanup(setattr, rounds, "_place", real)
        with mock.patch.object(tempfile, "mkdtemp", side_effect=AssertionError("mkdtemp makes folders only their owner may enter")):
            self.make()
            self.make()
        self.assertEqual(len(set(names)), 2)
        self.assertTrue(all(name.startswith(".making-") and len(name) > 12 for name in names))

    def test_the_last_move_is_tried_again_while_another_program_holds_the_folder(self) -> None:
        self.put("a.png")
        real, failed = os.rename, []

        def rename(source, target, *arguments, **options):  # type: ignore[no-untyped-def]
            if Path(source).name == "ready" and len(failed) < 3:
                failed.append(source)
                raise PermissionError(13, "in use by another program")
            return real(source, target, *arguments, **options)

        with mock.patch.object(formats, "_REPLACE_WAIT_S", 0), mock.patch.object(os, "rename", rename):
            document = self.make()
        self.assertEqual((len(failed), document["round"]), (3, "potions-01"))

    def test_a_folder_that_is_not_there_is_refused_and_not_made(self) -> None:
        with self.assertRaisesRegex(RoundError, "no such folder"):
            rounds.create(self.project.parent / "nowhere", kind="choose", source={"folder": "art"}, family="potions")
        self.assertFalse((self.project.parent / "nowhere").exists())

    def test_what_is_not_written_as_it_should_is_refused_in_words(self) -> None:
        self.put("a.png")
        for options in (
            {"source": "art"},
            {"source": {}},
            {"source": {"folder": 5}},
            {"source": {"folder": "art\0"}},
            {"source": {"folder": "art", "family": 3}},
            {"source": {"command": 5}},
            {"source": {"command": {"run": ["x"]}, "family": ["a"]}},
            {"family": 3},
            {"label": 3},
            {"kind": None},
        ):
            with self.subTest(options=options), self.assertRaises(RoundError):
                self.make(**options)

    def test_a_list_that_is_not_a_list_of_sources_is_a_round_error(self) -> None:
        self.put("a.png")
        (self.art / "sources.json").write_text('{"format": "keepcool/sources", "version": 1, "items": {"a": 1}}', encoding="utf-8")
        self.refused("sources.json")
        (self.art / "sources.json").write_text("[1]", encoding="utf-8")
        self.refused("sources.json")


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

    def test_a_folder_declared_stays_in_the_project_and_one_on_the_command_line_may_be_anywhere(self) -> None:
        elsewhere = self.project.parent / "downloads"
        elsewhere.mkdir()
        (elsewhere / "a.png").write_bytes(png())
        for folder in ("../downloads", str(elsewhere), "C:\\downloads", "C:downloads", "\\\\server\\share", "/downloads", "art\0", 5, ["art"]):
            with self.subTest(folder=folder):
                self.declare(sources={"s": {"folder": folder, "family": "potions"}})
                code, out, err = self.run_main("--kind", "choose", "--source", "s")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("inside the project", err)
        code, out, _ = self.run_main("--kind", "choose", "--folder", str(elsewhere), "--family", "potions")
        self.assertEqual((code, json.loads(out)["items"]), (0, 1))

    def test_a_declared_folder_cannot_lead_out_through_a_link(self) -> None:
        elsewhere = self.project.parent / "downloads"
        elsewhere.mkdir()
        (elsewhere / "a.png").write_bytes(png())
        link_to(elsewhere, self.project / "link")
        self.declare(sources={"s": {"folder": "link", "family": "potions"}})
        code, _, err = self.run_main("--kind", "choose", "--source", "s")
        self.assertEqual(code, 1)
        self.assertIn("inside the project", err)

    def test_what_keepcool_json_declares_with_the_wrong_types_is_said_not_raised(self) -> None:
        cases = {
            "a source that is a number": ({"s": 5}, {}),
            "a folder that is a number": ({"s": {"folder": 5}}, {}),
            "a family that is a number": ({"s": {"folder": "art", "family": 3}}, {}),
            "a command that is a list": ({"s": {"command": ["draw"]}}, {"draw": {"run": ["python"]}}),
            "a command that is a number": ({"s": {"command": "draw"}}, {"draw": 5}),
            "a command that runs a text": ({"s": {"command": "draw"}}, {"draw": {"run": "python draw.py"}}),
            "a command with a zero in it": ({"s": {"command": "draw"}}, {"draw": {"run": ["python", "a\0b"]}}),
            "a command with a folder that is a number": ({"s": {"command": "draw"}}, {"draw": {"run": ["python"], "cwd": 5}}),
            "a command that is not declared": ({"s": {"command": "other"}}, {"draw": {"run": ["python"]}}),
        }
        for name, (sources, commands) in cases.items():
            with self.subTest(name):
                self.declare(sources=sources, commands=commands)
                code, out, err = self.run_main("--kind", "choose", "--source", "s")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("keepcool:", err)

    def test_a_problem_of_the_disk_is_said_and_nothing_is_made(self) -> None:
        self.put("a.png")
        with mock.patch.object(rounds, "create", side_effect=OSError("the disk is full")):
            code, out, err = self.run_main("--kind", "choose", "--folder", str(self.art), "--family", "potions")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("the disk is full", err)

    def test_the_family_option_says_which_family_a_mixed_folder_is_about(self) -> None:
        self.put("a.png")
        self.put("b.png")
        self.listed({"file": "a.png", "family": "icons"}, {"file": "b.png", "family": "creatures"})
        code, out, err = self.run_main("--kind", "choose", "--folder", str(self.art))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("creatures, icons", err)
        code, out, _ = self.run_main("--kind", "choose", "--folder", str(self.art), "--family", "creatures")
        self.assertEqual((code, json.loads(out)["round"]), (0, "creatures-01"))
        self.declare(sources={"mixed": {"folder": "art"}})
        code, out, _ = self.run_main("--kind", "choose", "--source", "mixed", "--family", "icons")
        self.assertEqual((code, json.loads(out)["round"]), (0, "icons-01"))

    def test_what_is_wrong_is_said_and_nothing_is_made(self) -> None:
        self.declare(sources={"none": {"family": "x"}, "both": {"folder": "a", "command": "b"}, "lost": {"command": "lost"}, "drawn": {"command": "draw", "family": "x"}}, commands={"draw": {"run": ["python", "draw.py"]}})
        for name, words in (("none", "only one"), ("both", "only one"), ("lost", "does not declare"), ("drawn", "not been approved"), ("other", "both, drawn, lost, none")):
            with self.subTest(name):
                code, out, err = self.run_main("--kind", "choose", "--source", name)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(words, err)


class LargeVersion(Case):
    """An item may have a larger version of its picture, which travels with it: the small one is what is judged, the large one is what is kept."""

    def listed_with(self, **more: object) -> None:
        self.put("small.png", png(RED))
        self.put("big.png", png(BLUE, 8, 8))
        self.listed({"id": "potion", "subject": "potion", "family": "potions", "file": "small.png", "large": "big.png", **more})

    def test_the_large_picture_is_copied_into_the_round_next_to_the_file_and_the_round_stays_sound(self) -> None:
        self.listed_with()
        item = self.make()["items"][0]
        self.assertEqual((item["file"], item["large"]), ("images/potion.png", "large/potion.png"))
        self.assertEqual((self.folder / item["large"]).read_bytes(), png(BLUE, 8, 8))
        self.assertEqual((self.folder / item["file"]).read_bytes(), png(RED))
        self.assertNotIn("large", item["origin"])
        formats.read(self.folder / "round.json", "round")

    def test_an_item_without_a_large_picture_is_as_it_was(self) -> None:
        self.put("a.png")
        self.assertNotIn("large", self.make()["items"][0])

    def test_a_large_picture_that_is_not_in_the_folder_of_the_list_is_refused(self) -> None:
        self.put("small.png")
        (self.project / "secret.png").write_bytes(png(BLUE))
        for name in ("../secret.png", "/etc/x.png", "C:/x.png"):
            self.listed({"id": "potion", "file": "small.png", "large": name})
            self.refused('"large"')

    def test_a_large_picture_that_is_not_there_is_refused(self) -> None:
        self.put("small.png")
        self.listed({"id": "potion", "file": "small.png", "large": "gone.png"})
        self.refused('"large"', "gone.png", "there is no such file")

    def test_a_large_picture_that_is_not_a_picture_of_its_name_is_refused(self) -> None:
        self.put("small.png")
        self.put("big.png", "this is text")
        self.listed({"id": "potion", "file": "small.png", "large": "big.png"})
        self.refused('"large"', "big.png", "the content does not")

    def test_a_large_picture_that_is_a_sound_or_an_animation_is_refused(self) -> None:
        self.put("small.png")
        self.put("big.wav", wav())
        self.put("big.gif", gif((0, 50), (1, 50)))
        for name in ("big.wav", "big.gif"):
            self.listed({"id": "potion", "file": "small.png", "large": name})
            self.refused('"large"', name)

    def test_a_large_picture_goes_with_a_file_and_not_with_frames(self) -> None:
        self.put("walk-1.png")
        self.put("big.png")
        self.listed({"id": "walk", "frames": [{"file": "walk-1.png"}], "large": "big.png"})
        self.refused('"large"')

    def test_a_large_picture_that_is_a_link_to_a_file_outside_is_refused(self) -> None:
        self.put("small.png")
        outside = self.project / "outside" / "secret.png"
        outside.parent.mkdir()
        outside.write_bytes(png(BLUE))
        link_to(outside, self.art / "big.png")
        self.listed({"id": "potion", "file": "small.png", "large": "big.png"})
        self.refused('"large"', "big.png", "outside the folder")


class ReplacingCase(Case):
    """The means to replace a round with another, one nobody has seen."""

    ITEMS = (
        {"id": "red", "subject": "red-potion", "title": "Red potion", "file": "red.png"},
        {"id": "blue", "subject": "blue-potion", "file": "blue.png"},
        {"id": "walk", "subject": "walk", "frames": [{"file": "w1.png", "ms": 80}, {"file": "w2.png", "ms": 120}]},
        {"id": "cry", "subject": "cry", "file": "cry.wav"},
    )

    def setUp(self) -> None:
        super().setUp()
        self.home = self.project.parent / "home"
        self.old = self.draw("art", RED)

    def draw(self, folder: str, shade: bytes, *items: dict) -> str:
        """A round made of the files of a folder. Its name."""
        self.files(folder, shade, *items)
        return rounds.read(rounds.create(self.project, kind="choose", source={"folder": folder}, family="potions"))["round"]

    def files(self, folder: str, shade: bytes, *items: dict) -> None:
        """Files for the items in a folder of the project, and the list that names them."""
        place = self.project / folder
        place.mkdir(parents=True, exist_ok=True)
        for name in ("red.png", "blue.png", "w1.png", "w2.png"):
            (place / name).write_bytes(png(shade if name != "blue.png" else BLUE))
        (place / "cry.wav").write_bytes(wav())
        self.listed(*(items or self.ITEMS), folder=place)

    def replace(self, name: str, redone: "dict | None" = None, folder: str = "art2", shade: bytes = GREEN, **options: object) -> dict:
        """A new round from a folder drawn again, replacing name. Its document."""
        self.files(folder, shade)
        self.folder = rounds.create(
            self.project, kind="choose", source={"folder": folder}, family="potions", replaces=name, redone=redone, home=self.home, **options
        )
        return rounds.read(self.folder)

    def rounds_there(self) -> "list[str]":
        return sorted(path.name for path in (self.project / "keepcool" / "rounds").glob("*"))

    def refuses(self, *words: str, name: "str | None" = None, **options: object) -> None:
        before = self.rounds_there()
        with self.assertRaises(RoundError) as caught:
            self.replace(self.old if name is None else name, **options)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual([found for found in self.rounds_there() if found not in before or found.startswith(".")], [])

    def page(self, round_name: str, project: "Path | None" = None, name: str = "p-1") -> None:
        folder = (project or self.project) / "keepcool" / "rounds" / round_name
        document = {"id": name, "title": "t", "kind": "choose", "url": "http://127.0.0.1:9/", "state": "open", "project": str(project or self.project), "answers": str(folder / "answers.json")}
        formats.write(self.home / "pages" / f"{name}.json", "page", document)


class Replacing(ReplacingCase):
    def test_what_was_redone_is_kept_next_to_the_new_round_and_told_in_it(self) -> None:
        document = self.replace(self.old, {"red": {"why": "two objects", "how": "one flask only"}})
        self.assertEqual(document["replaces"], self.old)
        self.assertEqual(
            document["redone"],
            [{"id": "red", "subject": "red-potion", "title": "Red potion", "type": "image", "file": "redone/1/red.png", "why": "two objects", "how": "one flask only", "pass": 1}],
        )
        self.assertEqual((self.folder / "redone" / "1" / "red.png").read_bytes(), png(RED))
        self.assertEqual((self.folder / document["items"][0]["file"]).read_bytes(), png(GREEN))  # the new one is there too

    def test_what_is_kept_is_the_old_picture_and_not_the_new(self) -> None:
        self.replace(self.old, {"blue": {"why": "dull"}})
        old = self.project / "keepcool" / "rounds" / self.old
        self.assertEqual((self.folder / "redone" / "1" / "blue.png").read_bytes(), (old / "images" / "blue.png").read_bytes())

    def test_how_is_optional_and_a_title_only_if_the_item_had_one(self) -> None:
        entry = self.replace(self.old, {"blue": {"why": "dull"}})["redone"][0]
        self.assertEqual(sorted(entry), ["file", "id", "pass", "subject", "type", "why"])

    def test_an_animation_keeps_its_frames_with_their_times_and_a_sound_its_file(self) -> None:
        document = self.replace(self.old, {"walk": {"why": "it jumps"}, "cry": {"why": "it clicks"}})
        walk, cry = document["redone"]
        self.assertEqual((walk["type"], walk["frames"]), ("animation", [{"file": "redone/1/000.png", "ms": 80}, {"file": "redone/1/001.png", "ms": 120}]))
        self.assertEqual((cry["type"], cry["file"]), ("audio", "redone/2/cry.wav"))
        for name in ("redone/1/000.png", "redone/1/001.png", "redone/2/cry.wav"):
            self.assertTrue((self.folder / name).is_file(), name)

    def test_the_replaced_round_is_left_as_it_was(self) -> None:
        old = self.project / "keepcool" / "rounds" / self.old
        before = {path.relative_to(old).as_posix(): path.read_bytes() for path in old.rglob("*") if path.is_file()}
        self.replace(self.old, {"red": {"why": "x"}})
        self.assertEqual({path.relative_to(old).as_posix(): path.read_bytes() for path in old.rglob("*") if path.is_file()}, before)

    def test_without_redone_the_round_only_says_what_it_replaces(self) -> None:
        document = self.replace(self.old)
        self.assertEqual(document["replaces"], self.old)
        self.assertNotIn("redone", document)

    def test_a_first_pass_is_pass_one_and_a_second_for_the_same_subject_is_pass_two_after_the_first(self) -> None:
        first = self.replace(self.old, {"red": {"why": "two objects"}})["round"]
        self.assertTrue(first.startswith("potions-"))
        second = self.replace(first, {"red": {"why": "still two", "how": "again"}, "walk": {"why": "jumps"}}, folder="art3", shade=BLUE)
        self.assertEqual([(entry["id"], entry["pass"], entry.get("file") or entry["frames"][0]["file"]) for entry in second["redone"]], [("red", 1, "redone/1/red.png"), ("red", 2, "redone/2/red.png"), ("walk", 1, "redone/3/000.png")])
        self.assertEqual((self.folder / "redone" / "1" / "red.png").read_bytes(), png(RED))  # the first version, carried along
        self.assertEqual((self.folder / "redone" / "2" / "red.png").read_bytes(), png(GREEN))  # the second
        self.assertEqual(second["redone"][1]["why"], "still two")

    def test_what_the_replaced_round_redone_comes_along_even_when_nothing_more_is_redone(self) -> None:
        first = self.replace(self.old, {"red": {"why": "two objects"}})["round"]
        second = self.replace(first, folder="art3")
        self.assertEqual([(entry["id"], entry["pass"]) for entry in second["redone"]], [("red", 1)])
        self.assertTrue((self.folder / "redone" / "1" / "red.png").is_file())

    def test_frames_and_sounds_redone_earlier_are_carried_along_too(self) -> None:
        first = self.replace(self.old, {"walk": {"why": "it jumps"}, "cry": {"why": "it clicks"}})["round"]
        second = self.replace(first, folder="art3")
        walk, cry = second["redone"]
        self.assertEqual([frame["file"] for frame in walk["frames"]], ["redone/1/000.png", "redone/1/001.png"])
        self.assertEqual(cry["file"], "redone/2/cry.wav")
        for name in ("redone/1/000.png", "redone/1/001.png", "redone/2/cry.wav"):
            self.assertTrue((self.folder / name).is_file(), name)

    def test_a_third_pass_for_the_same_subject_is_refused_and_says_what_to_do(self) -> None:
        first = self.replace(self.old, {"red": {"why": "a"}})["round"]
        second = self.replace(first, {"red": {"why": "b"}}, folder="art3")["round"]
        self.refuses("show it as it is", "red-potion", name=second, redone={"red": {"why": "c"}}, folder="art4")

    def test_another_subject_has_its_own_passes(self) -> None:
        first = self.replace(self.old, {"red": {"why": "a"}})["round"]
        second = self.replace(first, {"red": {"why": "b"}}, folder="art3")["round"]
        third = self.replace(second, {"blue": {"why": "c"}}, folder="art4")
        self.assertEqual([(entry["id"], entry["pass"]) for entry in third["redone"]], [("red", 1), ("red", 2), ("blue", 1)])

    def test_two_pictures_of_one_subject_redone_together_are_one_pass(self) -> None:
        both = (
            {"id": "red-1", "subject": "red-potion", "file": "red.png"},
            {"id": "red-2", "subject": "red-potion", "file": "blue.png"},
        )
        old = self.draw("pair", RED, *both)
        self.files("pair2", GREEN, *both)
        folder = rounds.create(self.project, kind="choose", source={"folder": "pair2"}, family="potions", replaces=old, redone={"red-1": {"why": "a"}, "red-2": {"why": "b"}}, home=self.home)
        self.assertEqual([entry["pass"] for entry in rounds.read(folder)["redone"]], [1, 1])

    def test_a_round_that_was_shown_is_not_replaced(self) -> None:
        self.page(self.old)
        self.refuses("shown", self.old, redone={"red": {"why": "x"}})

    def test_a_round_that_was_voted_or_answered_is_not_replaced(self) -> None:
        votes = self.project / "keepcool" / "votes"
        votes.mkdir(parents=True)
        (votes / f"{self.old}.json").write_text("{}", encoding="utf-8")
        self.refuses("voted", redone={"red": {"why": "x"}})
        (votes / f"{self.old}.json").unlink()
        (self.project / "keepcool" / "rounds" / self.old / "answers.json").write_text("{}", encoding="utf-8")
        self.refuses("answered", redone={"red": {"why": "x"}})

    def test_pages_of_other_rounds_or_other_projects_do_not_count(self) -> None:
        self.page("potions-99", name="p-1")
        self.page(self.old, project=self.project.parent / "elsewhere", name="p-2")
        (self.home / "pages" / "folder.json").mkdir()
        document = self.replace(self.old, {"red": {"why": "x"}})
        self.assertEqual(document["replaces"], self.old)

    def test_a_page_that_cannot_be_read_may_have_shown_the_round(self) -> None:
        (self.home / "pages").mkdir(parents=True)
        (self.home / "pages" / "broken.json").write_text("{not json", encoding="utf-8")
        self.refuses("broken.json", "cannot be read", redone={"red": {"why": "x"}})

    def test_the_default_home_is_the_one_of_the_user(self) -> None:
        from keepcool import trust

        self.page(self.old)
        self.files("art2", GREEN)
        with mock.patch.object(trust, "default_home", return_value=self.home):
            with self.assertRaises(RoundError) as caught:
                rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions", replaces=self.old)
        self.assertIn("shown", str(caught.exception))

    def test_a_round_that_is_not_there_or_not_a_name_is_refused(self) -> None:
        for name in ("potions-77", "../x", "", "a/b"):
            with self.subTest(name=name):
                self.refuses("no round", name=name, redone={"red": {"why": "x"}})

    def test_an_item_that_the_replaced_round_does_not_have_is_refused(self) -> None:
        self.refuses("ghost", "potions", redone={"ghost": {"why": "x"}})

    def test_an_item_that_the_new_round_does_not_have_again_is_refused(self) -> None:
        self.files("art2", GREEN, *self.ITEMS[1:])
        before = self.rounds_there()
        with self.assertRaises(RoundError) as caught:
            rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions", replaces=self.old, redone={"red": {"why": "x"}}, home=self.home)
        self.assertIn("red", str(caught.exception))
        self.assertIn("new round", str(caught.exception))
        self.assertEqual(self.rounds_there(), before)

    def test_redone_without_a_round_to_replace_is_refused(self) -> None:
        with self.assertRaises(RoundError) as caught:
            rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions", redone={"red": {"why": "x"}})
        self.assertIn("replaces", str(caught.exception))

    def test_what_is_said_about_a_redone_picture_must_be_usable(self) -> None:
        for redone in ({"red": {}}, {"red": {"why": ""}}, {"red": {"why": "  "}}, {"red": {"why": 3}}, {"red": {"why": "x", "how": 3}}, {"red": "x"}, {"red": {"why": "x", "pass": 5}}, ["red"], {"": {"why": "x"}}):
            with self.subTest(redone=redone):
                self.refuses("redone", redone=redone)

    def test_the_replaced_round_must_be_a_text(self) -> None:
        with self.assertRaises(RoundError):
            rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions", replaces=["x"])  # type: ignore[arg-type]


class ReplacingFromTheCommandLine(ReplacingCase):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rounds.main(["--project", str(self.project), "--home", str(self.home), *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_the_options_say_what_is_replaced_and_why(self) -> None:
        self.files("art2", GREEN)
        code, out, _ = self.run_main("--kind", "choose", "--folder", str(self.project / "art2"), "--family", "potions", "--replaces", self.old, "--redone", "red=two = objects", "--redone", "blue=dull", "--how", "red=one flask")
        self.assertEqual(code, 0)
        document = rounds.read(json.loads(out)["folder"])
        self.assertEqual(document["replaces"], self.old)
        self.assertEqual([(entry["id"], entry["why"], entry.get("how")) for entry in document["redone"]], [("red", "two = objects", "one flask"), ("blue", "dull", None)])

    def test_what_is_wrong_in_the_options_is_said_and_nothing_is_made(self) -> None:
        self.files("art2", GREEN)
        before = self.rounds_there()
        for options, words in (
            (("--redone", "red"), "id=why"),
            (("--replaces", self.old, "--redone", "red=a", "--redone", "red=b"), "twice"),
            (("--replaces", self.old, "--redone", "red=a", "--how", "blue=b"), "blue"),
            (("--replaces", self.old, "--redone", "red=a", "--how", "red"), "id=how"),
            (("--redone", "red=a"), "replaces"),
            (("--replaces", self.old, "--how", "red=a"), "redone"),
        ):
            with self.subTest(options=options):
                code, out, err = self.run_main("--kind", "choose", "--folder", str(self.project / "art2"), "--family", "potions", *options)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("keepcool:", err)
                self.assertIn(words, err)
        self.assertEqual(self.rounds_there(), before)

    def test_a_refusal_of_the_round_is_one_line(self) -> None:
        self.files("art2", GREEN)
        self.page(self.old)
        code, out, err = self.run_main("--kind", "choose", "--folder", str(self.project / "art2"), "--family", "potions", "--replaces", self.old, "--redone", "red=x")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("shown", err)
        self.assertEqual(err.count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
