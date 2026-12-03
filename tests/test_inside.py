"""The one place that says whether what is written lands in the project."""

import os
import tempfile
import unittest
from pathlib import Path

from keepcool import inside
from keepcool.inside import Outside, is_link, place

from .links_for_tests import junction, link, link_folder, short_name


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        (self.project / "keepcool" / "rounds").mkdir(parents=True)
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def refused(self, *parts: str, says: str) -> None:
        with self.assertRaises(Outside) as caught:
            place(self.project, self.project.joinpath(*parts))
        self.assertIn(says, str(caught.exception))


class Place(Case):
    def test_what_is_in_the_project_is_given_back_whether_it_is_there_or_not(self) -> None:
        for name in ("keepcool", "keepcool/rounds", "keepcool/votes/a-01.json", "new/folder/file.txt"):
            with self.subTest(name=name):
                self.assertEqual(place(self.project, self.project / name), self.project / name)
        self.assertEqual(place(self.project, self.project), self.project)

    def test_what_is_not_in_the_project_is_refused(self) -> None:
        for path in (self.outside / "x", self.root / "game-2" / "x", self.project / ".." / "outside" / "x", self.root):
            with self.subTest(path=path), self.assertRaisesRegex(Outside, "not inside"):
                place(self.project, path)
        with self.assertRaises(Outside):
            place(self.project, f"{self.project}/a\0b")

    def test_a_path_that_goes_up_and_comes_back_is_the_place_it_names(self) -> None:
        link_folder(self.outside, self.project / "away")
        self.assertEqual(place(self.project, self.project / "away" / ".." / "x"), self.project / "x")

    def test_a_link_is_refused_at_the_end_and_on_the_way(self) -> None:
        link(self.outside / "nothing", self.project / "lost")
        link(self.outside, self.project / "keepcool" / "votes")
        self.refused("lost", says="link")
        self.refused("keepcool", "votes", says="link")
        self.refused("keepcool", "votes", "new", "x.json", says="link")

    def test_a_link_to_the_same_project_is_refused_too(self) -> None:
        link_folder(self.project / "keepcool" / "rounds", self.project / "rounds")
        link_folder(self.project, self.project / "keepcool" / "again")
        self.refused("rounds", "x", says="link")
        self.refused("keepcool", "again", "x", says="link")

    def test_a_junction_is_a_link(self) -> None:
        junction(self.outside, self.project / "away")
        self.assertTrue(is_link(self.project / "away"))
        self.refused("away", "x", says="link")

    def test_a_file_a_folder_and_nothing_are_not_links(self) -> None:
        (self.project / "file").write_bytes(b"")
        self.assertEqual([is_link(self.project / name) for name in ("file", "keepcool", "nothing")], [False, False, False])

    def test_the_project_may_be_reached_through_a_link(self) -> None:
        link_folder(self.project, self.root / "short")
        self.assertEqual(place(self.root / "short", self.root / "short" / "keepcool" / "x"), self.project / "keepcool" / "x")
        self.assertEqual(place(self.project, self.root / "short" / "keepcool" / "x"), self.project / "keepcool" / "x")
        link_folder(self.outside, self.project / "away")
        with self.assertRaisesRegex(Outside, "link"):
            place(self.project, self.root / "short" / "away" / "x")

    def test_the_project_may_be_named_by_a_short_name(self) -> None:
        longer = self.root / "a game with a long name"
        longer.mkdir()
        self.assertEqual(place(longer, short_name(longer) / "x"), longer / "x")

    def test_the_folder_of_git_is_refused(self) -> None:
        for parts in ((".git",), (".git", "hooks", "pre-commit"), ("module", ".GIT", "config")):
            with self.subTest(parts=parts):
                self.refused(*parts, says="git")
        self.assertEqual(place(self.project, self.project / ".gitignore"), self.project / ".gitignore")

    @unittest.skipUnless(os.name == "nt", "a colon in a name is a stream of another file only on Windows")
    def test_a_name_with_a_colon_is_refused_because_it_is_a_stream_of_another_file(self) -> None:
        for parts in (("rules.json:evil",), ("keepcool", "rounds", "a-01", "round.json:stream"), ("folder:x", "file")):
            with self.subTest(parts=parts):
                self.refused(*parts, says="colon")

    def test_the_folder_of_git_is_refused_by_its_short_name(self) -> None:
        (self.project / ".git").mkdir()
        self.refused(short_name(self.project / ".git").name, "hooks", "pre-commit", says="git")


class Writing(Case):
    def test_a_file_is_written_whole_and_its_folder_made(self) -> None:
        inside.write(self.project, self.project / "a" / "b.txt", b"one")
        inside.copy(self.project, self.project / "a" / "b.txt", self.project / "c.txt")
        inside.write(self.project, self.project / "a" / "b.txt", b"two")
        self.assertEqual(((self.project / "a" / "b.txt").read_bytes(), (self.project / "c.txt").read_bytes()), (b"two", b"one"))
        self.assertEqual(os.listdir(self.project / "a"), ["b.txt"])

    def test_nothing_is_written_through_a_link(self) -> None:
        (self.outside / "theirs").write_bytes(b"theirs")
        for target in ("theirs", "new"):
            link(self.outside / target, self.project / target)
            with self.subTest(target=target), self.assertRaises(Outside):
                inside.write(self.project, self.project / target, b"ours")
        self.assertEqual([(path.name, path.read_bytes()) for path in self.outside.iterdir()], [("theirs", b"theirs")])

    def test_a_file_with_another_name_elsewhere_is_replaced_and_not_written_into(self) -> None:
        (self.outside / "theirs").write_bytes(b"theirs")
        try:
            os.link(self.outside / "theirs", self.project / "ours")
        except OSError:
            self.skipTest("this disk has no hard links")
        inside.write(self.project, self.project / "ours", b"ours")
        self.assertEqual(((self.outside / "theirs").read_bytes(), (self.project / "ours").read_bytes()), (b"theirs", b"ours"))


if __name__ == "__main__":
    unittest.main()
