"""A project is somebody else's files: a link in it must never lead what KeepCool writes to another place.

Each test plants a link where one of the modules writes, does what makes it write there, and looks at the folder the
link leads to: nothing in it may have changed. The person is told, and the link stays where it is.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import approvals, checks, formats, guide, learning, locks, models, pages, pageserver, pixel, proposals, rounds, rules, scenes, setup, votes

from .links_for_tests import link, link_folder
from .pictures_for_tests import BLUE, gif, png
from .proposals_for_tests import GUIDANCE, SENT, garden, propose
from .test_review import call

MARKS = {"marks": [{"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}], "text": "brighter"}


def snapshot(root: Path) -> "dict[str, Any]":
    """Everything under root: what each file holds, and the permissions of each thing."""
    found: "dict[str, Any]" = {}
    for path in sorted(root.rglob("*")):
        found[path.relative_to(root).as_posix()] = (path.read_bytes() if path.is_file() else None, path.stat().st_mode)
    return found


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.project = garden(self.root)
        self.keepcool = self.project / "keepcool"
        self.round = self.keepcool / "rounds" / "plants-02"
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.mine = self.outside / "mine.txt"
        self.mine.write_text("mine", encoding="utf-8")
        self.new = self.outside / "new.txt"  # where a link that leads to nothing yet leads
        self.before = snapshot(self.outside)

    def refused(self, action: Any, *arguments: Any, **options: Any) -> None:
        """The action is refused in words that a person is shown, and nothing outside has changed."""
        with self.assertRaises((OSError, ValueError)):
            action(*arguments, **options)
        self.untouched()

    def untouched(self) -> None:
        self.assertEqual(snapshot(self.outside), self.before)

    def config(self, **fields: Any) -> None:
        formats.write(self.keepcool / "keepcool.json", "config", fields)

    def answer(self, *items: dict) -> None:
        """Answers to plants-02, which is not voted yet."""
        formats.write(self.round / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": "plants-02", "kind": "choose", "items": list(items)}})


class AGuide(Case):
    def bring(self) -> None:
        guide.bring(self.project, {"guide": "style.md", "section": "Rules", "rules": [{"text": "One flower.", "scope": {"level": "project"}, "acts": GUIDANCE, "defect": "two"}]})

    def test_the_copy_of_the_guide_is_not_written_through_a_link(self) -> None:
        for target in (self.new, self.mine):
            with self.subTest(target=target.name):
                (self.project / "style.md").write_text("# Rules\n\necho hello\n", encoding="utf-8")
                before = rules.load(self.project)
                link(target, self.keepcool / "guide-before-import.md")
                self.refused(self.bring)
                self.assertEqual(rules.load(self.project), before)
                self.assertIn("echo hello", (self.project / "style.md").read_text(encoding="utf-8"))
                (self.keepcool / "guide-before-import.md").unlink()

    def test_a_guide_that_is_a_link_is_not_written(self) -> None:
        (self.outside / "theirs.md").write_text("# Rules\n\n- one\n", encoding="utf-8")
        self.before = snapshot(self.outside)
        link(self.outside / "theirs.md", self.project / "style.md")
        self.refused(self.bring)


class ASetup(Case):
    def setUp(self) -> None:
        super().setUp()
        shutil.rmtree(self.keepcool)

    def test_the_files_it_makes_are_not_made_through_links(self) -> None:
        for name in (".gitignore", "keepcool.json", "rules.json", "rules.md"):
            for target in (self.new, self.mine):
                with self.subTest(name=name, target=target.name):
                    link(target, self.keepcool / name)
                    self.refused(setup.create, self.project, home=self.home)
                    self.assertEqual([path.name for path in self.keepcool.iterdir()], [name])
                    (self.keepcool / name).unlink()

    def test_a_folder_that_is_a_link_is_refused_wherever_it_leads(self) -> None:
        (self.project / "elsewhere").mkdir()
        for target in (self.outside, self.project / "elsewhere"):
            with self.subTest(target=target.name):
                link_folder(target, self.keepcool)
                self.refused(setup.create, self.project, home=self.home)
                self.assertEqual(list((self.project / "elsewhere").iterdir()), [])
                self.keepcool.unlink() if self.keepcool.is_symlink() else self.keepcool.rmdir()

    def test_the_project_itself_may_be_reached_through_a_link(self) -> None:
        link_folder(self.project, self.root / "short")
        setup.create(self.root / "short", home=self.home)
        rules.add(self.root / "short", text="One flower.", scope={"level": "project"}, acts=GUIDANCE, defect="two", origin="note")
        self.assertEqual(sorted(path.name for path in self.keepcool.iterdir()), [".gitignore", "keepcool.json", "rules.json", "rules.md"])
        self.assertEqual(len(rules.load(self.project)), 1)


class AnOldRound(Case):
    """What cleaning deletes is inside the project."""

    def test_the_rounds_of_another_project_are_not_this_project_s(self) -> None:
        self.answer()
        votes.write(self.project, self.round)
        other = self.root / "other"
        other.mkdir()
        link_folder(self.keepcool, other / "keepcool")
        before = snapshot(self.project)
        self.assertEqual(setup.weight(other, home=self.home, days=0), [])
        with self.assertRaises(setup.SetupError):
            setup.clean(other, ["plants-02"], days=0, home=self.home)
        self.assertEqual(snapshot(self.project), before)

    def test_what_an_earlier_cleaning_left_is_not_looked_for_through_a_link(self) -> None:
        (self.outside / ".cleaning-old-abc").mkdir()
        (self.outside / "rounds" / ".cleaning-old-abc").mkdir(parents=True)
        self.before = snapshot(self.outside)
        shutil.rmtree(self.keepcool / "rounds")
        link_folder(self.outside, self.keepcool / "rounds")
        self.refused(setup.clean, self.project, [], home=self.home)
        shutil.move(self.keepcool, self.root / "moved")
        link_folder(self.outside, self.keepcool)
        self.refused(setup.clean, self.project, [], home=self.home)


class APage(Case):
    def build(self) -> None:
        pages.build(self.project, self.round, title="t")

    def test_the_files_of_the_page_are_not_written_through_links(self) -> None:
        for name in ("page.js", "data.json"):
            for target in (self.new, self.mine):
                with self.subTest(name=name, target=target.name):
                    link(target, self.round / name)
                    self.refused(self.build)
                    (self.round / name).unlink()
        self.build()

    def test_a_round_that_is_a_link_is_refused(self) -> None:
        shutil.move(self.round, self.outside / "theirs")
        self.before = snapshot(self.outside)
        link_folder(self.outside / "theirs", self.round)
        self.refused(self.build)

    def test_the_answers_are_not_written_through_a_link_that_came_while_the_page_was_open(self) -> None:
        self.build()
        page = pageserver.PageServer(page_dir=self.round, title="t", kind="choose", project=self.project, answers=self.round / "answers.json", home=self.home)
        page.start()
        self.addCleanup(page._close_servers)
        link(self.new, self.round / "answers.json")
        with self.assertRaises(OSError):
            page.change("submit", {"code": page.code, "answers": {"round": "plants-02"}})
        self.untouched()
        self.assertEqual(page.state, "open")

    def test_a_page_does_not_open_on_answers_that_are_a_link(self) -> None:
        self.build()
        link(self.new, self.round / "answers.json")
        page = pageserver.PageServer(page_dir=self.round, title="t", kind="choose", project=self.project, answers=self.round / "answers.json", home=self.home)
        self.addCleanup(page._close_servers)
        self.refused(page.start)


class TheVotes(Case):
    def test_the_votes_and_the_small_pictures_are_not_written_through_links(self) -> None:
        for name, target in (("plants-02.json", self.new), ("plants-02", self.outside), ("plants-02/blue-flower-1.png", self.new), ("plants-02/blue-flower-1.png", self.mine)):
            with self.subTest(name=name, target=target.name):
                self.answer({"id": "blue-flower-1", "choice": "reject"})
                place = self.keepcool / "votes" / name
                (link_folder if target is self.outside else link)(target, place)
                self.refused(votes.write, self.project, self.round)
                place.unlink() if place.is_symlink() else place.rmdir()

    def test_a_votes_folder_that_is_a_link_is_refused(self) -> None:
        self.answer({"id": "blue-flower-1", "choice": "reject"})
        shutil.rmtree(self.keepcool / "votes")
        link_folder(self.outside, self.keepcool / "votes")
        self.refused(votes.write, self.project, self.round)

    def test_the_marked_picture_is_not_written_through_a_link(self) -> None:
        for name, target in (("marked", self.outside), ("marked/blue-flower-1.png", self.new), ("marked/blue-flower-1.png", self.mine)):
            with self.subTest(name=name, target=target.name):
                self.answer({"id": "blue-flower-1", "choice": "almost", "almost": MARKS})
                place = self.round / name
                (link_folder if target is self.outside else link)(target, place)
                self.refused(votes.write, self.project, self.round)
                place.unlink() if place.is_symlink() else place.rmdir()


class AScene(Case):
    def setUp(self) -> None:
        super().setUp()
        (self.project / "meadow.png").write_bytes(png(BLUE, 8, 8))
        self.config(scenes={"plants": "meadow"})

    def places(self) -> dict:
        return scenes.places(self.project, self.round, lambda command: True)

    def test_a_picture_of_the_project_is_not_copied_through_a_link(self) -> None:
        formats.write(self.keepcool / "scenes" / "meadow.json", "scene", {"type": "image", "file": "meadow.png", "x": 1, "y": 1})
        for name, target in (("places", self.outside), ("places/meadow", self.outside), ("places/meadow/meadow.png", self.new), ("places/meadow/meadow.png", self.mine)):
            with self.subTest(name=name, target=target.name):
                place = self.round / name
                (link_folder if target is self.outside else link)(target, place)
                self.refused(self.places)
                place.unlink() if place.is_symlink() else place.rmdir()

    def test_what_a_command_draws_is_not_copied_through_a_link(self) -> None:
        (self.project / "one.png").write_bytes(png(BLUE, 8, 8))
        (self.project / "moving.gif").write_bytes(gif((0, 8), (1, 8)))
        script = self.project / "draw.py"
        script.write_text("import shutil, sys\nshutil.copy('one.png', sys.argv[1] + '/blue-flower-1.png')\nshutil.copy('moving.gif', sys.argv[1] + '/blue-flower-2.gif')\n", encoding="utf-8")
        self.config(scenes={"plants": "meadow"}, commands={"draw": {"run": [sys.executable, "draw.py", "{out}"]}})
        formats.write(self.keepcool / "scenes" / "meadow.json", "scene", {"type": "command", "command": "draw"})
        for name, target in (("places", self.outside), ("places/meadow/blue-flower-1.png", self.mine), ("places/meadow/blue-flower-2.gif", self.new), ("places/meadow/blue-flower-2", self.outside)):
            with self.subTest(name=name, target=target.name):
                place = self.round / name
                (link_folder if target is self.outside else link)(target, place)
                self.refused(self.places)
                place.unlink() if place.is_symlink() else place.rmdir()
        self.assertEqual(sorted(self.places()), ["blue-flower-1", "blue-flower-2"])


class WhatWasApproved(Case):
    def setUp(self) -> None:
        super().setUp()
        self.answer({"id": "blue-flower-1", "choice": "like", "approved": True})
        votes.write(self.project, self.round)

    def test_the_pictures_are_not_kept_through_a_link(self) -> None:
        for name in ("approved", "approved/plants"):
            with self.subTest(name=name):
                link_folder(self.outside, self.keepcool / name)
                self.refused(approvals.store, self.project, "plants-02")
                place = self.keepcool / name
                place.unlink() if place.is_symlink() else place.rmdir()

    def test_the_registry_is_not_written_through_a_link(self) -> None:
        link(self.new, self.keepcool / "registry.json")
        self.refused(approvals.store, self.project, "plants-02")
        self.assertFalse((self.keepcool / "approved").exists())

    def test_what_a_stopped_run_left_is_not_cleared_through_a_link(self) -> None:
        (self.outside / ".kc-dead.tmp").mkdir()
        (self.outside / ".kc-dead.tmp" / "item.png").write_bytes(b"theirs")
        self.before = snapshot(self.outside)
        link_folder(self.outside, self.keepcool / "approved" / "others")
        link_folder(self.outside / ".kc-dead.tmp", self.keepcool / "approved" / "plants" / ".kc-linked.tmp")
        approvals.store(self.project, "plants-02")
        self.untouched()

    def test_a_folder_that_is_a_link_is_not_taken_over_though_it_holds_the_same_files(self) -> None:
        approvals.store(self.project, "plants-02")
        (self.keepcool / "registry.json").unlink()
        kept = self.keepcool / "approved" / "plants" / "blue-flower-1"
        shutil.move(kept, self.outside / "same")
        self.before = snapshot(self.outside)
        link_folder(self.outside / "same", kept)
        self.assertEqual(approvals.store(self.project, "plants-02")["stored"], ["plants/blue-flower-1-2"])
        self.untouched()

    def test_the_hook_is_not_run_where_its_result_cannot_be_written_down(self) -> None:
        approvals.store(self.project, "plants-02")
        self.config(hook="carry", commands={"carry": {"run": [sys.executable, "-c", "open('ran', 'w')"]}})
        shutil.move(self.keepcool / "registry.json", self.outside / "registry.json")
        self.before = snapshot(self.outside)
        link(self.outside / "registry.json", self.keepcool / "registry.json")
        self.refused(approvals.carry, self.project, ["plants/blue-flower-1"], lambda command: True)
        self.assertFalse((self.project / "ran").exists())

    def test_the_work_folders_of_old_hooks_are_not_removed_through_a_link(self) -> None:
        approvals.store(self.project, "plants-02")
        self.config(hook="carry", commands={"carry": {"run": [sys.executable, "-c", ""]}})
        os.utime(self.outside, (1, 1))
        link_folder(self.outside, self.keepcool / ".carrying-old")
        approvals.carry(self.project, ["plants/blue-flower-1"], lambda command: True)
        self.untouched()


class TheRules(Case):
    def test_the_rules_and_the_readable_file_are_not_written_through_links(self) -> None:
        for name, target in (("rules.json", self.new), ("rules.md", self.new), ("rules.md", self.mine), ("rules.md", self.project / "docs" / "rules.md")):
            with self.subTest(name=name, target=target.name):
                kept = rules.load(self.project)
                (self.keepcool / name).unlink()
                link(target, self.keepcool / name)
                self.refused(rules.save, self.project, kept)
                self.assertFalse((self.project / "docs").exists())
                (self.keepcool / name).unlink()
                rules.save(self.project, kept)

    def test_no_lock_is_taken_through_a_link(self) -> None:
        shutil.move(self.keepcool, self.outside / "theirs")
        self.before = snapshot(self.outside)
        link_folder(self.outside / "theirs", self.keepcool)
        taken: "list[Path]" = []
        real = locks._opened

        def noting(lock: Path) -> int:
            taken.append(lock)
            return real(lock)

        with mock.patch.object(locks, "_opened", noting):
            self.refused(rules.add, self.project, text="x", scope={"level": "project"}, acts=GUIDANCE, defect="y", origin="note")
            self.refused(learning.propose, self.project, {"guess": "x", "taste": []})
            self.refused(approvals.store, self.project, "plants-01")
        self.assertEqual(taken, [])


class Learning(Case):
    def test_a_taste_is_not_changed_through_a_link(self) -> None:
        (self.outside / "theirs.json").write_text(json.dumps({"prompt": "bold"}), encoding="utf-8")
        self.before = snapshot(self.outside)
        taste = {"id": "g1", "file": "keepcool/styles/theirs.json", "field": "prompt", "before": "bold", "after": "thin"}
        link_folder(self.outside, self.keepcool / "styles")
        self.refused(learning.propose, self.project, {"guess": "x", "taste": [taste]})
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None, taste=[taste])
        told = learning.answer(self.project, "t-001", {"taste": {"g1": {"decision": "accept"}}})
        self.assertEqual((told["taste"], len(told["problems"])), ({"g1": "stale"}, 1))
        self.untouched()

    def test_a_proposal_is_not_written_through_a_link(self) -> None:
        (self.keepcool / "styles").mkdir()
        (self.keepcool / "styles" / "a.json").write_text(json.dumps({"prompt": "bold"}), encoding="utf-8")
        taste = {"id": "g1", "file": "keepcool/styles/a.json", "field": "prompt", "before": "bold", "after": "thin"}
        link_folder(self.outside, self.keepcool / "proposals")
        self.refused(learning.propose, self.project, {"guess": "x", "taste": [taste]})

    def test_an_answer_is_not_written_through_a_link(self) -> None:
        propose(self.project)
        path = self.keepcool / "proposals" / "r-002.json"
        shutil.move(path, self.outside / "r-002.json")
        self.before = snapshot(self.outside)
        link(self.outside / "r-002.json", path)
        self.refused(learning.answer, self.project, "r-002", {"rule": {"decision": "none"}})

    def test_the_hypotheses_are_not_written_through_a_link(self) -> None:
        path = self.keepcool / "votes" / "plants-01.json"
        shutil.move(path, self.outside / "plants-01.json")
        self.before = snapshot(self.outside)
        link(self.outside / "plants-01.json", path)
        self.refused(learning.record, self.project, "plants-01", {"sorted": {"verdict": ["good"]}})


class AProposal(Case):
    def setUp(self) -> None:
        super().setUp()
        propose(self.project)
        self.page = self.keepcool / "proposals" / "r-002"

    def build(self) -> "list[str]":
        return proposals.build(self.project, "r-002", proposals.read(self.project, "r-002"), title="t")[1]

    def test_the_page_is_not_written_through_a_link(self) -> None:
        link_folder(self.outside, self.page)
        self.refused(self.build)

    def test_the_files_of_the_page_are_not_written_through_links(self) -> None:
        for name in ("index.html", "data.json"):
            for target in (self.new, self.mine):
                with self.subTest(name=name, target=target.name):
                    link(target, self.page / name)
                    self.refused(self.build)
                    (self.page / name).unlink()

    def test_the_evidence_is_not_copied_nor_cleared_through_a_link(self) -> None:
        (self.outside / "e1.png").write_bytes(b"theirs")
        self.before = snapshot(self.outside)
        link_folder(self.outside, self.page / "evidence")
        self.assertTrue(self.build())
        self.untouched()


class TheChecks(Case):
    def test_what_the_checks_found_is_not_written_through_a_link(self) -> None:
        for target in (self.new, self.mine):
            with self.subTest(target=target.name):
                link(target, self.round / "checks.json")
                self.refused(checks.run, self.project, "plants-02", lambda command: True)
                (self.round / "checks.json").unlink()


class Generation(Case):
    def test_a_starter_model_is_not_listed_through_a_link(self) -> None:
        (self.keepcool / "keepcool.json").unlink(missing_ok=True)
        formats.write(self.outside / "keepcool.json", "config", {})
        self.before = snapshot(self.outside)
        link(self.outside / "keepcool.json", self.keepcool / "keepcool.json")
        self.refused(models.add, self.project, models.starter()["models"][0]["key"])

    def test_a_method_is_not_chosen_in_a_style_that_is_a_link(self) -> None:
        formats.write(self.outside / "flat.json", "style", {"prompt": "flat"})
        self.before = snapshot(self.outside)
        link(self.outside / "flat.json", self.keepcool / "styles" / "flat.json")
        self.refused(pixel.choose, self.project, "flat", "dominant")


class ANewRound(Case):
    def make(self) -> None:
        rounds.create(self.project, kind="choose", source={"folder": "art-two"}, family="plants")

    def test_a_round_is_not_made_through_a_link(self) -> None:
        shutil.rmtree(self.keepcool / "rounds")
        link_folder(self.outside, self.keepcool / "rounds")
        self.refused(self.make)

    def test_nor_through_the_folder_of_keepcool(self) -> None:
        shutil.rmtree(self.keepcool)
        link_folder(self.outside, self.keepcool)
        self.refused(self.make)

    def test_an_old_work_folder_that_is_a_link_is_not_removed(self) -> None:
        os.utime(self.outside, (1, 1))
        link_folder(self.outside, self.keepcool / "rounds" / ".making-old")
        self.make()
        self.untouched()

    def test_a_name_taken_by_a_link_that_leads_to_nothing_is_not_used(self) -> None:
        link(self.new, self.keepcool / "rounds" / "plants-03")
        self.make()
        self.assertTrue((self.keepcool / "rounds" / "plants-04").is_dir())
        self.untouched()


if __name__ == "__main__":
    unittest.main()
