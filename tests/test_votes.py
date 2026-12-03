"""From the answers of a page to the votes of a round: what is kept, what is refused, the small pictures."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import formats, pictures, rounds, votes
from keepcool.votes import VotesError

from .pictures_for_tests import BLUE, GREEN, RED, gif, png, solid, wav


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        art = self.project / "art"
        art.mkdir(parents=True)
        for name, content in (("a-1.png", png(RED)), ("a-2.png", png(GREEN, 600, 300)), ("cry.wav", wav()), ("swing.gif", gif((0, 8), (1, 8)))):
            (art / name).write_bytes(content)
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions")

    def answer(self, *items: dict, **more: object) -> Path:
        path = self.folder / "answers.json"
        formats.write(path, "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": "potions-01", "kind": "choose", "items": list(items), **more}})
        return path

    def write(self, *items: dict, **more: object) -> dict:
        self.answer(*items, **more)
        self.target = votes.write(self.project, self.folder)
        return formats.read(self.target, "votes")

    def by_id(self, document: dict) -> "dict[str, dict]":
        return {item["id"]: item for item in document["items"]}


class Kept(Case):
    def test_every_item_is_there_with_what_was_said_of_it(self) -> None:
        marks = [{"type": "rectangle", "x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 1}, {"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}]
        document = self.write(
            {"id": "a-1", "choice": "like", "approved": True},
            {"id": "a-2", "choice": "reject", "reasons": ["style", "dull glass"]},
            {"id": "swing", "choice": "almost", "almost": {"marks": marks, "text": "the blade turns", "reasons": ["anatomy"], "frame": 1}, "frames": [{"frame": 0, "note": "here"}, {"frame": 1}]},
            note="brighter",
        )
        self.assertEqual(self.target, self.project / "keepcool" / "votes" / "potions-01.json")
        self.assertEqual({name: document[name] for name in ("round", "kind", "family", "sent", "note", "hypotheses")}, {"round": "potions-01", "kind": "choose", "family": "potions", "sent": "2026-01-31T09:30:00Z", "note": "brighter", "hypotheses": []})
        items = self.by_id(document)
        self.assertEqual(list(items), ["a-1", "a-2", "cry", "swing"])
        self.assertEqual((items["a-1"]["choice"], items["a-1"]["approved"]), ("like", True))
        self.assertEqual((items["a-2"]["choice"], items["a-2"]["reasons"], "approved" in items["a-2"]), ("reject", ["style", "dull glass"], False))
        self.assertEqual((items["cry"]["type"], items["cry"]["subject"], "choice" in items["cry"]), ("audio", "cry", False))
        self.assertEqual(items["swing"]["almost"], {"marks": marks, "text": "the blade turns", "reasons": ["anatomy"], "frame": 1})
        self.assertEqual(items["swing"]["frames"], [{"frame": 0, "note": "here"}, {"frame": 1}])
        self.assertEqual(items["a-1"]["origin"]["file"], "a-1.png")

    def test_nothing_chosen_is_an_answer_too(self) -> None:
        document = self.write()
        self.assertEqual([item.get("choice") for item in document["items"]], [None] * 4)
        self.assertNotIn("note", document)

    def test_a_round_is_voted_once(self) -> None:
        self.write({"id": "a-1", "choice": "like"})
        before = self.target.read_bytes()
        self.answer({"id": "a-1", "choice": "reject"})
        with self.assertRaises(FileExistsError):
            votes.write(self.project, self.folder)
        self.assertEqual(self.target.read_bytes(), before)


class Thumbnails(Case):
    def test_rejects_leave_a_small_picture_and_the_others_do_not(self) -> None:
        items = self.by_id(self.write({"id": "a-1", "choice": "like"}, {"id": "a-2", "choice": "reject"}, {"id": "cry", "choice": "reject"}))
        self.assertEqual(items["a-2"]["thumbnail"], "potions-01/a-2.png")
        small = (self.target.parent / items["a-2"]["thumbnail"]).read_bytes()
        self.assertEqual(pictures.read_png(small), solid(GREEN, 256, 128))
        self.assertEqual([path.name for path in (self.target.parent / "potions-01").iterdir()], ["a-2.png"])
        self.assertNotIn("thumbnail", items["cry"])

    def test_of_what_moves_the_frame_marked_first_is_kept(self) -> None:
        items = self.by_id(self.write({"id": "swing", "choice": "reject", "frames": [{"frame": 1}]}))
        self.assertEqual(pictures.read_png((self.target.parent / items["swing"]["thumbnail"]).read_bytes()), solid(GREEN, 2, 2))

    def test_the_project_can_do_without(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"thumbnails": False})
        items = self.by_id(self.write({"id": "a-2", "choice": "reject"}))
        self.assertNotIn("thumbnail", items["a-2"])
        self.assertFalse((self.target.parent / "potions-01").exists())


class Corrections(Case):
    """From "almost right" to a new round with only what was corrected, before and after."""

    MARKS = [{"type": "rectangle", "x0": 0, "y0": 0, "x1": 1, "y1": 1}]

    def test_what_is_almost_right_leaves_a_copy_with_its_marks(self) -> None:
        items = self.by_id(self.write({"id": "a-1", "choice": "almost", "almost": {"marks": self.MARKS, "text": "thicker"}}, {"id": "a-2", "choice": "almost", "almost": {"marks": []}}, {"id": "cry", "choice": "almost", "almost": {"marks": self.MARKS}}))
        marked = pictures.read_png((self.project / "keepcool" / items["a-1"]["marked"]).read_bytes())
        self.assertEqual((marked.width, marked.height), (512, 512))
        self.assertEqual(marked.pixels[:4], b"\xff\xb2\x1f\xff", "the mark")
        self.assertEqual(marked.pixels[(256 * 512 + 256) * 4 :][:4], RED, "the picture under it")
        self.assertNotIn("marked", items["a-2"])
        self.assertNotIn("marked", items["cry"])

    def correct(self, **options: object) -> Path:
        return rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="potions", corrects="potions-01", **options)  # type: ignore[arg-type]

    def test_the_corrected_round_has_only_what_was_almost_right_with_what_it_was(self) -> None:
        self.write({"id": "a-1", "choice": "almost", "almost": {"marks": self.MARKS, "text": "thicker"}}, {"id": "swing", "choice": "almost", "almost": {"marks": self.MARKS, "frame": 1}}, {"id": "a-2", "choice": "like"})
        (self.project / "art" / "a-1.png").write_bytes(png(BLUE))
        folder = self.correct()
        document = rounds.read(folder)
        self.assertEqual((document["round"], document["corrects"], [item["id"] for item in document["items"]]), ("potions-02", "potions-01", ["a-1", "swing"]))
        first, swing = document["items"]
        self.assertEqual((folder / first["file"]).read_bytes(), png(BLUE))
        self.assertEqual((folder / first["before"]["file"]).read_bytes(), png(RED))
        self.assertEqual((first["before"]["round"], first["before"]["almost"]["text"]), ("potions-01", "thicker"))
        self.assertEqual([pictures.read_png((folder / frame["file"]).read_bytes()) for frame in swing["before"]["frames"]], [solid(RED, 2, 2), solid(GREEN, 2, 2)])
        self.assertEqual((swing["before"]["frames"][1]["ms"], swing["before"]["almost"]["frame"]), (80, 1))

    def test_the_copy_with_marks_is_of_the_frame_that_was_marked(self) -> None:
        for frame, colour in ((0, RED), (1, GREEN)):
            with self.subTest(frame=frame):
                self.setUp()
                items = self.by_id(self.write({"id": "swing", "choice": "almost", "almost": {"marks": self.MARKS, "frame": frame}}))
                marked = pictures.read_png((self.project / "keepcool" / items["swing"]["marked"]).read_bytes())
                self.assertEqual(marked.pixels[(256 * 512 + 256) * 4 :][:4], colour)

    def test_a_line_is_drawn_from_its_first_point_to_its_second(self) -> None:
        mark = {"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}
        items = self.by_id(self.write({"id": "a-1", "choice": "almost", "almost": {"marks": [mark]}}))
        marked = pictures.read_png((self.project / "keepcool" / items["a-1"]["marked"]).read_bytes())
        at = lambda x, y: marked.pixels[(y * 512 + x) * 4 :][:4]  # noqa: E731
        self.assertEqual([at(0, 0), at(256, 256), at(511, 511)], [b"\xff\xb2\x1f\xff"] * 3)
        self.assertEqual([at(511, 0), at(0, 511)], [RED, RED])

    def test_a_round_that_cannot_be_corrected_is_refused(self) -> None:
        with self.assertRaisesRegex(rounds.RoundError, "has not been voted"):
            self.correct()
        self.write({"id": "a-1", "choice": "like"})
        with self.assertRaisesRegex(rounds.RoundError, "nothing was almost right"):
            self.correct()
        with self.assertRaisesRegex(rounds.RoundError, "not the name of a round"):
            rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="potions", corrects="../potions-01")

    def test_if_nothing_to_correct_is_there_it_is_told(self) -> None:
        self.write({"id": "a-1", "choice": "almost", "almost": {"marks": self.MARKS}})
        (self.project / "art" / "a-1.png").unlink()
        with self.assertRaisesRegex(rounds.RoundError, "none of the items to correct is here: a-1"):
            self.correct()
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").iterdir()], ["potions-01"])

    def test_a_file_cleaned_away_is_told(self) -> None:
        self.write({"id": "a-1", "choice": "almost", "almost": {"marks": self.MARKS}})
        (self.folder / "images" / "a-1.png").unlink()
        with self.assertRaisesRegex(rounds.RoundError, "not there any more"):
            self.correct()


class Refused(Case):
    def test_what_a_page_would_not_write_is_refused_and_nothing_is_kept(self) -> None:
        mark = {"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}
        wrong = (
            [{"id": "unknown", "choice": "like"}],
            [{"id": ["a-1"], "choice": "like"}],
            [{"choice": "like"}],
            [{"id": "a-1", "choice": "like"}, {"id": "a-1", "choice": "reject"}],
            [{"id": "a-1", "choice": "love"}],
            [{"id": "a-1", "choice": ["like"]}],
            [{"id": "a-1", "choice": "reject", "approved": True}],
            [{"id": "a-1", "approved": True}],
            [{"id": "a-1", "choice": "like", "approved": "yes"}],
            [{"id": "a-1", "choice": "reject", "reasons": "style"}],
            [{"id": "a-1", "choice": "reject", "reasons": [3]}],
            [{"id": "a-1", "choice": "reject", "reasons": ["x" * 5000]}],
            [{"id": "a-1", "choice": "almost", "almost": {"marks": [{**mark, "x1": 1.5}]}}],
            *([{"id": "a-1", "choice": "almost", "almost": {"marks": [{**mark, place: -0.1}]}}] for place in ("x0", "y0", "x1", "y1")),
            [{"id": "a-1", "choice": "almost", "almost": {"marks": [{**mark, "y0": -1}]}}],
            [{"id": "a-1", "choice": "almost", "almost": {"marks": [{**mark, "type": "circle"}]}}],
            [{"id": "a-1", "choice": "almost", "almost": {"marks": [{**mark, "x0": True}]}}],
            [{"id": "a-1", "choice": "almost", "almost": "here"}],
            [{"id": "a-1", "choice": "almost", "almost": {"marks": [mark], "frame": 0}}],
            [{"id": "swing", "choice": "almost", "almost": {"marks": [mark], "frame": 2}}],
            [{"id": "swing", "frames": [{"frame": -1}]}],
            [{"id": "swing", "frames": [{"note": "which one?"}]}],
            [{"id": "swing", "frames": {"frame": 0}}],
        )
        for items in wrong:
            with self.subTest(items=items):
                self.answer(*items)
                with self.assertRaises(VotesError):
                    votes.write(self.project, self.folder)
        self.assertFalse((self.project / "keepcool" / "votes").exists())

    def test_a_round_is_not_written_over_even_if_its_votes_appear_while_writing(self) -> None:
        self.write({"id": "a-1", "choice": "like"})
        before = self.target.read_bytes()
        self.answer({"id": "a-1", "choice": "reject"})
        real = Path.exists
        with mock.patch.object(Path, "exists", lambda path: False if path == self.target else real(path)), self.assertRaises(FileExistsError):
            votes.write(self.project, self.folder)
        self.assertEqual(self.target.read_bytes(), before)

    def test_the_answers_of_another_round_are_refused(self) -> None:
        self.answer(round="potions-02")
        with self.assertRaisesRegex(VotesError, "potions-02"):
            votes.write(self.project, self.folder)
        for more in ({"items": "all"}, {"items": ["a-1"]}, {"note": 3}):
            with self.subTest(more=more):
                path = self.answer()
                document = formats.read(path, "answers")
                document["answers"].update(more)
                formats.write(path, "answers", document)
                with self.assertRaises(VotesError):
                    votes.write(self.project, self.folder)


class NamesFromTheRound(Case):
    """The round file may have been written by hand or by another program: what it names must stay in its folders."""

    def change(self, **document: object) -> None:
        changed = rounds.read(self.folder)
        changed.update(document)
        formats.write(self.folder / "round.json", "round", changed)

    def test_an_id_that_leaves_its_folder_is_refused_and_nothing_is_written(self) -> None:
        hero = self.project / "art" / "hero.png"
        hero.write_bytes(png(BLUE))
        items = rounds.read(self.folder)["items"]
        items[0]["id"] = "../../../art/hero"
        self.change(items=items)
        self.answer({"id": "../../../art/hero", "choice": "reject"})
        with self.assertRaises(VotesError):
            votes.write(self.project, self.folder)
        self.assertEqual(hero.read_bytes(), png(BLUE))
        self.assertFalse((self.project / "keepcool" / "votes").exists())

    def test_an_id_that_is_not_a_plain_name_is_refused_not_a_crash(self) -> None:
        for identifier in (["a-1"], "a\0b", None, 5, "", "A-1", "a/b", "a\\b", ".."):
            with self.subTest(identifier=identifier):
                items = rounds.read(self.folder)["items"]
                if identifier is None:
                    del items[0]["id"]
                else:
                    items[0]["id"] = identifier
                self.change(items=items)
                self.answer()
                with self.assertRaises(VotesError):
                    votes.write(self.project, self.folder)
                self.assertFalse((self.project / "keepcool" / "votes").exists())

    def test_a_round_name_that_leaves_the_votes_folder_is_refused(self) -> None:
        self.change(round="../../outside")
        self.answer(round="../../outside")
        with self.assertRaises(VotesError):
            votes.write(self.project, self.folder)
        self.assertFalse((self.project / "outside.json").exists())
        self.assertFalse((self.project / "keepcool" / "votes").exists())

    def test_a_picture_outside_the_round_is_not_copied_with_marks(self) -> None:
        secret = self.project.parent / "secret.png"
        secret.write_bytes(png(BLUE))
        items = rounds.read(self.folder)["items"]
        items[0]["frames"] = [{"file": "../../../../secret.png", "ms": 10}]
        self.change(items=items)
        done = self.write({"id": "a-1", "choice": "almost", "almost": {"marks": Corrections.MARKS}})
        self.assertNotIn("marked", self.by_id(done)["a-1"])
        self.assertFalse((self.folder / "marked").exists())

    def test_frames_not_written_as_a_round_writes_them_are_refused_not_a_crash(self) -> None:
        for frames in ("x", 3, [1], [{}], [{"file": 7, "ms": 10}], [{"file": ["a"], "ms": 10}]):
            with self.subTest(frames=frames):
                items = rounds.read(self.folder)["items"]
                items[0]["frames"] = frames
                self.change(items=items)
                self.answer({"id": "a-1", "choice": "almost", "almost": {"marks": Corrections.MARKS}})
                with self.assertRaises((VotesError, formats.FormatError)):
                    votes.write(self.project, self.folder)
                self.assertFalse((self.project / "keepcool" / "votes").exists())


if __name__ == "__main__":
    unittest.main()
