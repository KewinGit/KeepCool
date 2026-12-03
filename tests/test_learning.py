"""Learning from the answers of a page: what Claude is given, what it writes down, the rules that come from repeated rejections."""

import contextlib
import copy
import io
import itertools
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from keepcool import formats, learning, locks, rules
from keepcool.learning import LearningError

from .pictures_for_tests import png

DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"

PROJECT = {"level": "project"}
FAMILY = {"level": "family", "name": "potions"}
STYLE = {"level": "style", "name": "icons-16"}
PROMPT = {"as": "prompt", "prompt": "a single subject", "negative": "two subjects"}
GUIDANCE = {"as": "guidance"}


def seen(round_: str, item: str) -> dict:
    return {"round": round_, "item": item}


def reject(identifier: str, *, subject: "str | None" = None, reasons: "list[str] | None" = None, style: "str | None" = None, **more: object) -> dict:
    """An item of the votes that the person rejected."""
    origin: dict = {"from": "folder", "path": "art", "file": f"{identifier}.png"}
    if style:
        origin["style"] = style
    item: dict = {"id": identifier, "type": "image", "subject": subject or identifier, "choice": "reject", "origin": origin}
    if reasons is not None:
        item["reasons"] = reasons
    item.update(more)
    return item


def like(identifier: str, *, subject: "str | None" = None, approved: bool = False, **more: object) -> dict:
    item: dict = {"id": identifier, "type": "image", "subject": subject or identifier, "choice": "like", "origin": {"from": "folder", "file": f"{identifier}.png"}}
    if approved:
        item["approved"] = True
    item.update(more)
    return item


def hypothesis(defect: str, *items: str, confirmed: bool = False, **more: object) -> dict:
    return {"defect": defect, "text": f"Because of {defect}.", "items": list(items), "confirmed": confirmed, "at": "2026-02-01T10:00:00Z", "by": "claude", **more}


def make_rule(identifier: str = "r-001", *, defect: str = "two objects", scope: "dict | None" = None, state: str = "active", since: str = "2026-02-10T00:00:00Z", evidence: "list[dict] | None" = None, acts: "dict | None" = None, **more: object) -> dict:
    made: dict = {
        "id": identifier,
        "text": f"Rule about {defect}.",
        "state": state,
        "scope": scope or PROJECT,
        "acts": acts or GUIDANCE,
        "defect": defect,
        "evidence": evidence or [],
        "origin": "rejects",
        "created": "2026-02-09T00:00:00Z",
        "history": [{"at": "2026-02-09T00:00:00Z", "state": "proposed"}],
    }
    if state != "proposed":
        made["history"].append({"at": since, "state": state})
    made.update(more)
    return made


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        (self.project / "keepcool").mkdir(parents=True)
        base = datetime(2026, 3, 1, 8, 0, 0, tzinfo=timezone.utc)
        moments = (formats.timestamp(base + timedelta(seconds=number)) for number in itertools.count())
        self.moments = moments
        for module in (learning, rules):
            patch = mock.patch.object(module, "_now", lambda: next(moments))
            patch.start()
            self.addCleanup(patch.stop)
        self.sent = itertools.count(1)

    def votes_path(self, round_name: str) -> Path:
        return self.project / "keepcool" / "votes" / f"{round_name}.json"

    def vote(self, round_name: str, *items: dict, family: str = "potions", kind: str = "choose", sent: "str | None" = None, thumbnails: bool = True, **more: object) -> Path:
        """Writes the votes of a round, as review collect would, with a small picture for each reject."""
        items = tuple(copy.deepcopy(item) for item in items)
        for item in items:
            if item.get("choice") == "reject" and thumbnails:
                path = self.votes_path(round_name).with_suffix("") / f"{item['id']}.png"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(png())
                item["thumbnail"] = f"{round_name}/{item['id']}.png"
        document = {"round": round_name, "kind": kind, "family": family, "sent": sent or f"2026-02-{next(self.sent):02d}T09:00:00Z", "items": list(items), "hypotheses": []}
        document.update(more)
        formats.write(self.votes_path(round_name), "votes", document)
        return self.votes_path(round_name)

    def read_votes(self, round_name: str) -> dict:
        return formats.read(self.votes_path(round_name), "votes")

    def set_rules(self, *made: dict) -> None:
        rules.save(self.project, list(made))

    def config(self, **settings: object) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", settings)

    def three_rejects(self, defect: str = "two objects", style: "str | None" = "icons-16") -> None:
        """Three images of the family potions, in two rounds, all taken for the same defect."""
        self.vote(
            "potions-01",
            reject("a-1", subject="red potion", style=style),
            reject("a-2", subject="blue potion", style=style),
            like("a-3"),
            hypotheses=[hypothesis(defect, "a-1", "a-2")],
        )
        self.vote("potions-02", reject("b-1", subject="red potion", style=style), like("b-2"), hypotheses=[hypothesis(defect, "b-1")])


class Show(Case):
    def test_it_gives_what_claude_needs_to_look_at_a_voted_round(self) -> None:
        self.vote(
            "potions-01",
            reject("a-1", subject="red potion", reasons=["style", "dull glass"], style="icons-16", frames=[{"frame": 0, "note": "the outline"}]),
            reject("a-5", subject="green potion"),
            like("a-2", subject="blue potion", approved=True),
            like("a-3"),
            {"id": "a-4", "type": "image", "subject": "gold potion", "choice": "almost", "almost": {"marks": [], "text": "fix the handle", "reasons": ["anatomy"]}, "marked": "rounds/potions-01/marked/a-4.png"},
            {"id": "a-6", "type": "image", "subject": "silent"},
            note="Too dark, all of them.",
            hypotheses=[hypothesis("dark glass", "a-1")],
            sorted={"verdict": ["Too dark."]},
        )
        self.set_rules(
            make_rule("r-001", scope=PROJECT),
            make_rule("r-002", scope=FAMILY),
            make_rule("r-003", scope={"level": "family", "name": "swords"}),
            make_rule("r-004", scope=STYLE),
            make_rule("r-005", scope={"level": "style", "name": "icons-32"}),
            make_rule("r-006", scope={"level": "subject", "name": "red potion"}),
            make_rule("r-007", scope=PROJECT, state="proposed"),
            make_rule("r-008", scope=PROJECT, state="retired"),
        )
        told = learning.show(self.project, "potions-01")
        self.assertEqual((told["round"], told["kind"], told["family"], told["note"]), ("potions-01", "choose", "potions", "Too dark, all of them."))
        thumbnail = self.project / "keepcool" / "votes" / "potions-01" / "a-1.png"
        self.assertEqual(
            told["rejects"][0],
            {"id": "a-1", "subject": "red potion", "reasons": ["style", "dull glass"], "frames": [{"frame": 0, "note": "the outline"}], "thumbnail": str(thumbnail), "style": "icons-16", "family": "potions"},
        )
        self.assertEqual([item["id"] for item in told["rejects"]], ["a-1", "a-5"])
        self.assertEqual((told["rejects"][1]["reasons"], told["rejects"][1]["frames"], "style" in told["rejects"][1]), ([], [], False))
        self.assertTrue(thumbnail.is_file())
        self.assertEqual(told["almost"], [{"id": "a-4", "subject": "gold potion", "text": "fix the handle", "reasons": ["anatomy"], "marked": str(self.project / "keepcool" / "rounds" / "potions-01" / "marked" / "a-4.png")}])
        self.assertEqual(told["likes"], [{"id": "a-2", "subject": "blue potion"}, {"id": "a-3", "subject": "a-3"}])
        self.assertEqual(told["approved"], [{"id": "a-2", "subject": "blue potion"}])
        self.assertEqual(told["hypotheses"], [hypothesis("dark glass", "a-1")])
        self.assertEqual(told["sorted"], {"verdict": ["Too dark."]})
        self.assertEqual([rule["id"] for rule in told["rules"]], ["r-001", "r-004", "r-002"])
        self.assertEqual(told["rules"][0], {"id": "r-001", "text": "Rule about two objects.", "defect": "two objects", "scope": PROJECT, "acts": GUIDANCE})

    def test_a_reject_without_its_small_picture_has_no_thumbnail(self) -> None:
        self.vote("potions-01", reject("a-1"), thumbnails=False)
        self.assertNotIn("thumbnail", learning.show(self.project, "potions-01")["rejects"][0])
        self.vote("potions-02", reject("b-1"))
        self.votes_path("potions-02").with_suffix("").joinpath("b-1.png").unlink()
        self.assertNotIn("thumbnail", learning.show(self.project, "potions-02")["rejects"][0])

    def test_a_round_that_is_not_voted_is_told(self) -> None:
        with self.assertRaisesRegex(LearningError, "potions-09.*no votes"):
            learning.show(self.project, "potions-09")

    def test_a_name_that_is_not_a_round_is_refused_before_any_file_is_looked_for(self) -> None:
        for name in ("../x", "a/b", "", "a\\b", ".", "x\0y"):
            with self.subTest(name=name), self.assertRaisesRegex(LearningError, "not the name of a round"):
                learning.show(self.project, name)

    def test_votes_that_are_not_written_as_they_should_are_told(self) -> None:
        self.votes_path("potions-01").parent.mkdir(parents=True)
        self.votes_path("potions-01").write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(LearningError, "potions-01.json"):
            learning.show(self.project, "potions-01")

    def test_rules_that_hold_for_an_unknown_family_are_the_project_ones(self) -> None:
        self.vote("potions-01", reject("a-1"), family="potions")
        self.set_rules(make_rule("r-001", scope=PROJECT))
        self.assertEqual([rule["id"] for rule in learning.show(self.project, "potions-01")["rules"]], ["r-001"])

    def test_a_thumbnail_that_points_out_of_the_folder_of_the_votes_is_not_given(self) -> None:
        secret = self.project / "keepcool" / "secret.png"
        secret.write_bytes(png())
        self.vote("potions-01", reject("a-1", thumbnail="../secret.png"), thumbnails=False)
        self.assertNotIn("thumbnail", learning.show(self.project, "potions-01")["rejects"][0])
        self.assertEqual(learning.history(self.project)["families"][0]["subjects"][0]["rejected"][0].get("thumbnail"), None)

    def test_a_project_without_rules_gives_none(self) -> None:
        self.vote("potions-01", reject("a-1"))
        self.assertEqual(learning.show(self.project, "potions-01")["rules"], [])


    def test_a_marked_copy_outside_the_keepcool_folder_is_not_given(self) -> None:
        outside = str(self.project.parent / "elsewhere.png")
        almost = {"marks": [], "text": "fix it"}
        self.vote(
            "potions-01",
            {"id": "a-1", "type": "image", "subject": "one", "choice": "almost", "almost": almost, "marked": "../../elsewhere.png"},
            {"id": "a-2", "type": "image", "subject": "two", "choice": "almost", "almost": almost, "marked": outside},
            {"id": "a-3", "type": "image", "subject": "three", "choice": "almost", "almost": almost, "marked": "rounds/potions-01/marked/a-3.png"},
        )
        told = learning.show(self.project, "potions-01")
        self.assertEqual(["marked" in entry for entry in told["almost"]], [False, False, True])


class Record(Case):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.vote("potions-01", reject("a-1", subject="red potion"), reject("a-2"), like("a-3"), note="Too dark.")

    def document(self, **changes: object) -> dict:
        made: dict = {
            "hypotheses": [{"defect": "two objects", "text": "There are two potions in each.", "items": ["a-1", "a-2"]}],
            "sorted": {"verdict": ["Too dark."], "reasons": [{"items": ["a-1"], "text": "The glass is dull."}], "rules": [{"text": "Always a bright glass.", "defect": "dull glass"}], "taste": ["Prefers bright colours."], "other": ["Wants a round in blue."], "page": ["The enlarged view is cut."]},
        }
        made.update(changes)
        return made

    def test_hypotheses_and_sorting_are_written_unconfirmed_with_the_time(self) -> None:
        told = learning.record(self.project, "potions-01", self.document())
        stored = self.read_votes("potions-01")
        self.assertEqual(len(stored["hypotheses"]), 1)
        one = stored["hypotheses"][0]
        self.assertEqual({name: one[name] for name in ("defect", "text", "items", "confirmed", "by")}, {"defect": "two objects", "text": "There are two potions in each.", "items": ["a-1", "a-2"], "confirmed": False, "by": "claude"})
        self.assertTrue(formats._is_timestamp(one["at"]))
        self.assertEqual(stored["sorted"], self.document()["sorted"])
        self.assertEqual((told["round"], told["hypotheses"], told["sorted"]), ("potions-01", 1, ["verdict", "reasons", "rules", "taste", "other", "page"]))

    def test_nothing_the_person_said_is_touched(self) -> None:
        before = self.read_votes("potions-01")
        learning.record(self.project, "potions-01", self.document())
        after = self.read_votes("potions-01")
        for document in (before, after):
            document.pop("hypotheses"), document.pop("sorted", None)
        self.assertEqual(after, before)
        self.assertEqual(after["note"], "Too dark.")

    def test_the_same_item_may_be_in_more_than_one_hypothesis(self) -> None:
        learning.record(self.project, "potions-01", {"hypotheses": [{"defect": "two objects", "text": "x", "items": ["a-1"]}, {"defect": "dull glass", "text": "y", "items": ["a-1", "a-2"]}]})
        self.assertEqual([one["items"] for one in self.read_votes("potions-01")["hypotheses"]], [["a-1"], ["a-1", "a-2"]])

    def refuses(self, document: object, *words: str) -> None:
        before = self.path.read_bytes()
        with self.assertRaises(LearningError) as caught:
            learning.record(self.project, "potions-01", document)  # type: ignore[arg-type]
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before, "nothing is written when a document is refused")
        self.assertEqual(list(self.path.parent.glob("*.lock")), [])

    def hypotheses(self, **changes: object) -> dict:
        return {"hypotheses": [{"defect": "two objects", "text": "x", "items": ["a-1"], **changes}]}

    def test_what_is_not_a_good_hypothesis_is_refused(self) -> None:
        self.refuses(self.hypotheses(items=["a-1", "ghost"]), "ghost")
        self.refuses(self.hypotheses(items=["a-3"]), "a-3", "not rejected")
        self.refuses(self.hypotheses(items=[]), "items")
        self.refuses(self.hypotheses(items="a-1"), "items")
        self.refuses(self.hypotheses(items=["a-1", "a-1"]), "twice")
        self.refuses(self.hypotheses(defect=""), "defect")
        self.refuses(self.hypotheses(defect="   "), "defect")
        self.refuses(self.hypotheses(defect=3), "defect")
        self.refuses(self.hypotheses(defect="x" * 101), "defect")
        self.refuses(self.hypotheses(text=""), "text")
        self.refuses(self.hypotheses(text="x" * 2001), "text")
        self.refuses(self.hypotheses(confirmed=True), "confirmed")
        self.refuses(self.hypotheses(at="2026-01-01T00:00:00Z"), "at")
        self.refuses({"hypotheses": ["two objects"]}, "hypotheses")
        self.refuses({"hypotheses": {"defect": "x"}}, "hypotheses")
        self.refuses({"hypotheses": [{"defect": "x", "text": "y"}]}, "items")

    def test_what_is_not_a_good_sorting_is_refused(self) -> None:
        for sorted_ in (
            {"mood": ["x"]},
            {"verdict": "dark"},
            {"verdict": [3]},
            {"verdict": [""]},
            {"verdict": ["x" * 2001]},
            {"page": [None]},
            {"taste": "bright"},
            {"reasons": [{"text": "x"}]},
            {"reasons": [{"items": ["a-1"]}]},
            {"reasons": [{"items": ["ghost"], "text": "x"}]},
            {"reasons": [{"items": "a-1", "text": "x"}]},
            {"reasons": [{"items": ["a-1"], "text": "x", "more": 1}]},
            {"reasons": ["x"]},
            {"rules": [{"defect": "d"}]},
            {"rules": [{"text": "x", "defect": ""}]},
            {"rules": [{"text": "x", "proposed": "r-001"}]},
            {"rules": ["x"]},
            [],
            "x",
        ):
            with self.subTest(sorted=sorted_):
                self.refuses({"sorted": sorted_}, "sorted")

    def test_a_text_of_exactly_the_longest_size_is_taken(self) -> None:
        learning.record(self.project, "potions-01", {"sorted": {"other": ["x" * 2000]}})
        self.assertEqual(self.read_votes("potions-01")["sorted"]["other"], ["x" * 2000])

    def test_a_reason_may_name_any_item_of_the_round(self) -> None:
        learning.record(self.project, "potions-01", {"sorted": {"reasons": [{"items": ["a-3"], "text": "Liked for its colours."}]}})
        self.assertEqual(self.read_votes("potions-01")["sorted"]["reasons"][0]["items"], ["a-3"])

    def test_nothing_else_can_be_written_by_this_door(self) -> None:
        for document in ({"note": "x"}, {"items": []}, {"choice": "like"}, {"hypotheses": [], "family": "x"}, {}, [], "x", None):
            with self.subTest(document=document):
                self.refuses(document)
        self.refuses({"hypotheses": [{"defect": "x", "text": "y", "items": ["a-1"], "note": "z"}]}, "note")
        self.refuses({"hypotheses": [{"defect": "x", "text": "y", "items": ["a-1"], "confirmed": False, "by": "person"}]}, "confirmed")

    def test_a_round_without_votes_cannot_be_recorded(self) -> None:
        with self.assertRaisesRegex(LearningError, "potions-09.*no votes"):
            learning.record(self.project, "potions-09", self.document())
        self.assertFalse(self.votes_path("potions-09").exists())

    def test_recording_again_replaces_what_claude_wrote_before(self) -> None:
        learning.record(self.project, "potions-01", self.document())
        learning.record(self.project, "potions-01", {"hypotheses": [{"defect": "shadow", "text": "z", "items": ["a-2"]}], "sorted": {"verdict": ["Fine."]}})
        stored = self.read_votes("potions-01")
        self.assertEqual([one["defect"] for one in stored["hypotheses"]], ["shadow"])
        self.assertEqual(stored["sorted"], {"verdict": ["Fine."]})

    def test_a_confirmed_hypothesis_is_never_replaced(self) -> None:
        stored = self.read_votes("potions-01")
        stored["hypotheses"] = [hypothesis("two objects", "a-1", confirmed=True), hypothesis("dull glass", "a-2")]
        formats.write(self.path, "votes", stored)
        learning.record(self.project, "potions-01", {"hypotheses": [{"defect": "shadow", "text": "z", "items": ["a-2"]}]})
        self.assertEqual([(one["defect"], one["confirmed"]) for one in self.read_votes("potions-01")["hypotheses"]], [("two objects", True), ("shadow", False)])
        learning.record(self.project, "potions-01", {"hypotheses": []})
        self.assertEqual([one["defect"] for one in self.read_votes("potions-01")["hypotheses"]], ["two objects"])

    def test_a_part_that_is_not_in_the_document_is_left_as_it_was(self) -> None:
        learning.record(self.project, "potions-01", self.document())
        learning.record(self.project, "potions-01", {"sorted": {"verdict": ["Changed."]}})
        stored = self.read_votes("potions-01")
        self.assertEqual(len(stored["hypotheses"]), 1)
        learning.record(self.project, "potions-01", {"hypotheses": []})
        stored = self.read_votes("potions-01")
        self.assertEqual((stored["hypotheses"], stored["sorted"]), ([], {"verdict": ["Changed."]}))

    def test_a_rule_already_proposed_from_a_note_keeps_its_mark_when_the_same_text_comes_again(self) -> None:
        learning.record(self.project, "potions-01", {"sorted": {"rules": [{"text": "Always a bright glass."}, {"text": "No shadows."}]}})
        stored = self.read_votes("potions-01")
        stored["sorted"]["rules"][0]["proposed"] = "r-004"
        formats.write(self.path, "votes", stored)
        learning.record(self.project, "potions-01", {"sorted": {"rules": [{"text": "No shadows."}, {"text": "Always a bright glass.", "defect": "dull glass"}]}})
        self.assertEqual(self.read_votes("potions-01")["sorted"]["rules"], [{"text": "No shadows."}, {"text": "Always a bright glass.", "defect": "dull glass", "proposed": "r-004"}])

    def test_it_waits_for_somebody_else_who_is_writing_and_leaves_the_file_alone(self) -> None:
        before = self.path.read_bytes()
        holding, done = threading.Event(), threading.Event()

        def hold() -> None:
            with locks.alone(self.path):
                holding.set()
                done.wait(20)

        somebody = threading.Thread(target=hold)
        somebody.start()
        try:
            self.assertTrue(holding.wait(10))
            with mock.patch.object(locks, "WAIT_S", 0.2), self.assertRaises(OSError):
                learning.record(self.project, "potions-01", self.document())
            self.assertEqual(self.path.read_bytes(), before)
        finally:
            done.set()
            somebody.join(10)
        learning.record(self.project, "potions-01", self.document())
        self.assertTrue(self.read_votes("potions-01")["hypotheses"])

    def test_two_that_record_at_once_leave_one_whole_answer(self) -> None:
        errors = []

        def work(defect: str) -> None:
            try:
                learning.record(self.project, "potions-01", {"hypotheses": [{"defect": defect, "text": "x", "items": ["a-1"]}]})
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=work, args=(f"defect {number}",)) for number in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.read_votes("potions-01")["hypotheses"]), 1)

    def test_the_file_of_a_wrong_name_is_not_the_votes_of_that_round(self) -> None:
        stored = self.read_votes("potions-01")
        stored["round"] = "potions-07"
        formats.write(self.path, "votes", stored)
        with self.assertRaisesRegex(LearningError, "potions-07"):
            learning.record(self.project, "potions-01", self.document())


class Defects(Case):
    def names(self, told: dict) -> "list[str]":
        return [one["defect"] for one in told["defects"]]

    def scope_of(self, told: dict, defect: str, level: str) -> dict:
        found = [one for one in told["defects"] if one["defect"] == defect][0]["scopes"]
        return next(scope for scope in found if scope["scope"]["level"] == level)

    def test_images_rejected_for_the_same_defect_are_counted_by_family_and_by_style(self) -> None:
        self.three_rejects()
        told = learning.defects(self.project)
        self.assertEqual(self.names(told), ["two objects"])
        family = self.scope_of(told, "two objects", "family")
        self.assertEqual(family["scope"], FAMILY)
        self.assertEqual(family["number"], 3)
        self.assertEqual(family["items"], [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")])
        self.assertEqual(family["rounds"], ["potions-01", "potions-02"])
        self.assertEqual(family["thumbnails"], [str(self.project / "keepcool" / "votes" / name) for name in ("potions-01/a-1.png", "potions-01/a-2.png", "potions-02/b-1.png")])
        style = self.scope_of(told, "two objects", "style")
        self.assertEqual((style["scope"], style["number"], style["items"]), (STYLE, 3, family["items"]))
        self.assertEqual(told["problems"], [])

    def test_the_families_are_kept_apart_and_a_style_gathers_several_families(self) -> None:
        self.vote("potions-01", reject("a-1", style="icons-16"), hypotheses=[hypothesis("two objects", "a-1")])
        self.vote("swords-01", reject("s-1", style="icons-16"), family="swords", hypotheses=[hypothesis("two objects", "s-1")])
        told = learning.defects(self.project)
        scopes = {(scope["scope"]["level"], scope["scope"]["name"]): scope["number"] for scope in told["defects"][0]["scopes"]}
        self.assertEqual(scopes, {("family", "potions"): 1, ("family", "swords"): 1, ("style", "icons-16"): 2})

    def test_the_family_of_the_origin_wins_over_that_of_the_round(self) -> None:
        item = reject("a-1")
        item["origin"]["family"] = "bottles"
        self.vote("potions-01", item, hypotheses=[hypothesis("two objects", "a-1")])
        self.assertEqual(self.scope_of(learning.defects(self.project), "two objects", "family")["scope"]["name"], "bottles")

    def test_an_item_with_no_style_has_no_style_scope_and_a_round_with_no_family_no_family_scope(self) -> None:
        self.vote("potions-01", reject("a-1"), hypotheses=[hypothesis("two objects", "a-1")])
        self.assertEqual([scope["scope"]["level"] for scope in learning.defects(self.project)["defects"][0]["scopes"]], ["family"])
        document = self.read_votes("potions-01")
        del document["family"]
        formats.write(self.votes_path("potions-01"), "votes", document)
        self.assertEqual(learning.defects(self.project)["defects"], [])

    def test_the_ready_made_reasons_count_by_their_codes_other_does_not_and_a_projects_own_count_by_their_text(self) -> None:
        self.vote("potions-01", reject("a-1", reasons=["background", "other"]), reject("a-2", reasons=["Dull glass", "multiple"]), reject("a-3", reasons=["other"]))
        self.vote("potions-02", reject("b-1", reasons=["dull  glass"]), reject("b-2", reasons=["background"]))
        told = learning.defects(self.project)
        counts = {one["defect"]: self.scope_of(told, one["defect"], "family")["number"] for one in told["defects"]}
        self.assertEqual(counts, {"background": 2, "Dull glass": 2, "multiple": 1})

    def test_names_are_compared_ignoring_case_and_spaces_and_hypotheses_and_reasons_join(self) -> None:
        self.vote("potions-01", reject("a-1"), reject("a-2", reasons=["Two Objects"]), hypotheses=[hypothesis("two objects", "a-1"), hypothesis("  TWO   objects ", "a-2")])
        told = learning.defects(self.project)
        self.assertEqual(self.names(told), ["two objects"])
        self.assertEqual(self.scope_of(told, "two objects", "family")["items"], [seen("potions-01", "a-1"), seen("potions-01", "a-2")])

    def test_an_image_counts_once_per_defect_but_once_for_each_of_its_defects(self) -> None:
        self.vote("potions-01", reject("a-1", reasons=["background", "background"]), hypotheses=[hypothesis("background", "a-1"), hypothesis("Background", "a-1"), hypothesis("shadow", "a-1")])
        told = learning.defects(self.project)
        counts = {one["defect"]: self.scope_of(told, one["defect"], "family")["number"] for one in told["defects"]}
        self.assertEqual(counts, {"background": 1, "shadow": 1})

    def test_only_rejected_images_count(self) -> None:
        self.vote("potions-01", like("a-1", reasons=["background"]), reject("a-2"), {"id": "a-3", "choice": "almost", "reasons": ["shadow"], "almost": {"marks": [], "reasons": ["shadow"]}}, hypotheses=[hypothesis("background", "a-1", "a-2")])
        told = learning.defects(self.project)
        self.assertEqual(self.scope_of(told, "background", "family")["items"], [seen("potions-01", "a-2")])
        self.assertEqual(self.names(told), ["background"])

    def test_the_rounds_are_in_the_order_they_were_answered(self) -> None:
        self.vote("potions-10", reject("z-1"), sent="2026-01-01T00:00:00Z", hypotheses=[hypothesis("shadow", "z-1")])
        self.vote("potions-02", reject("b-1"), sent="2026-01-02T00:00:00Z", hypotheses=[hypothesis("shadow", "b-1")])
        self.assertEqual(self.scope_of(learning.defects(self.project), "shadow", "family")["rounds"], ["potions-10", "potions-02"])

    def test_the_filters_keep_what_was_asked(self) -> None:
        self.three_rejects()
        self.vote("swords-01", reject("s-1", style="icons-32"), family="swords", hypotheses=[hypothesis("two objects", "s-1"), hypothesis("shadow", "s-1")])
        self.assertEqual([(one["scope"]["level"], one["scope"]["name"]) for one in learning.defects(self.project, family="swords")["defects"][0]["scopes"]], [("family", "swords")])
        self.assertEqual(self.names(learning.defects(self.project, style="icons-32")), ["shadow", "two objects"])
        self.assertEqual(self.names(learning.defects(self.project, defect=" Shadow ")), ["shadow"])
        self.assertEqual(learning.defects(self.project, family="nobody")["defects"], [])
        both = learning.defects(self.project, family="potions", style="icons-16")["defects"][0]["scopes"]
        self.assertEqual({scope["scope"]["level"] for scope in both}, {"family", "style"})

    def test_a_votes_file_written_by_others_that_is_not_sound_is_told_and_skipped(self) -> None:
        self.three_rejects()
        folder = self.votes_path("x").parent
        (folder / "broken-01.json").write_text("{nope", encoding="utf-8")
        (folder / "alien-01.json").write_text(json.dumps({"format": "keepcool/rules", "version": 1, "rules": []}), encoding="utf-8")
        formats.write(folder / "stranger-01.json", "votes", {"round": "other-01", "kind": "choose", "items": []})
        (folder / "notes.txt").write_text("hello", encoding="utf-8")
        told = learning.defects(self.project)
        self.assertEqual(self.scope_of(told, "two objects", "family")["number"], 3)
        self.assertEqual(sorted(problem["file"] for problem in told["problems"]), ["alien-01.json", "broken-01.json", "stranger-01.json"])
        self.assertTrue(all(problem["problem"] for problem in told["problems"]))

    def test_a_project_with_no_votes_has_nothing(self) -> None:
        self.assertEqual(learning.defects(self.project), {"defects": [], "problems": []})

    def test_a_hypothesis_that_names_an_item_not_there_is_ignored_and_one_without_a_defect_too(self) -> None:
        self.vote("potions-01", reject("a-1"), hypotheses=[hypothesis("shadow", "ghost"), {"text": "old style hypothesis", "confirmed": False}])
        self.assertEqual(learning.defects(self.project)["defects"], [])


class Settings(Case):
    def test_rule_after_is_three_unless_the_project_says_otherwise(self) -> None:
        self.assertEqual(learning.threshold(self.project), 3)
        self.config(rule_after=5)
        self.assertEqual(learning.threshold(self.project), 5)
        self.config(rule_after=1)
        self.assertEqual(learning.threshold(self.project), 1)

    def test_less_than_one_is_refused_by_the_format(self) -> None:
        self.config(**{})
        path = self.project / "keepcool" / "keepcool.json"
        path.write_text(json.dumps({"format": "keepcool/config", "version": 1, "rule_after": 0}), encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            learning.threshold(self.project)


class Due(Case):
    def entry(self, told: dict, defect: str = "two objects") -> dict:
        return next(one for one in told["defects"] if one["defect"] == defect)

    def test_a_defect_that_reached_three_images_is_due_with_both_scopes_when_the_images_are_the_same(self) -> None:
        self.three_rejects()
        told = learning.due(self.project)
        self.assertEqual(told["threshold"], 3)
        self.assertEqual(len(told["defects"]), 1)
        one = told["defects"][0]
        self.assertEqual((one["defect"], one["origin"], one["number"]), ("two objects", "rejects", 3))
        self.assertEqual(one["scopes"], [STYLE, FAMILY])
        self.assertEqual(one["evidence"], [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")])
        self.assertEqual(one["rounds"], ["potions-01", "potions-02"])
        self.assertEqual(len(one["thumbnails"]), 3)

    def test_two_images_are_not_enough_and_the_setting_moves_the_line(self) -> None:
        self.vote("potions-01", reject("a-1"), reject("a-2"), hypotheses=[hypothesis("shadow", "a-1", "a-2")])
        self.assertEqual(learning.due(self.project)["defects"], [])
        self.config(rule_after=2)
        self.assertEqual(self.entry(learning.due(self.project), "shadow")["number"], 2)
        self.config(rule_after=1)
        self.assertEqual(self.entry(learning.due(self.project), "shadow")["number"], 2)

    def test_different_images_for_a_style_and_a_family_are_two_entries(self) -> None:
        self.vote("potions-01", reject("a-1", style="icons-16"), reject("a-2", style="icons-16"), reject("a-3"), hypotheses=[hypothesis("shadow", "a-1", "a-2", "a-3")])
        self.config(rule_after=2)
        told = learning.due(self.project)
        self.assertEqual(sorted((one["number"], [scope["level"] for scope in one["scopes"]]) for one in told["defects"]), [(2, ["style"]), (3, ["family"])])

    def test_what_an_active_or_waiting_rule_already_says_is_not_due_again(self) -> None:
        self.three_rejects()
        for state, scope in (("active", PROJECT), ("active", FAMILY), ("proposed", FAMILY)):
            with self.subTest(state=state, scope=scope["level"]):
                self.set_rules(make_rule("r-001", scope=scope, state=state))
                told = learning.due(self.project)
                self.assertEqual([one["scopes"] for one in told["defects"]], [[STYLE]] if scope == FAMILY else [])
        self.set_rules(make_rule("r-001", scope=FAMILY), make_rule("r-002", scope=STYLE))
        self.assertEqual(learning.due(self.project)["defects"], [])

    def test_a_retired_rule_does_not_stand_in_the_way(self) -> None:
        self.three_rejects()
        self.set_rules(make_rule("r-001", scope=PROJECT, state="retired"))
        self.assertEqual(len(learning.due(self.project)["defects"]), 1)

    def test_a_rule_rejected_with_all_this_evidence_is_not_due_but_new_evidence_makes_it_due(self) -> None:
        self.three_rejects()
        evidence = [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")]
        self.set_rules(make_rule("r-001", scope=FAMILY, state="rejected", evidence=evidence), make_rule("r-002", scope=STYLE, state="rejected", evidence=evidence))
        self.assertEqual(learning.due(self.project)["defects"], [])
        self.vote("potions-03", reject("c-1", style="icons-16"), hypotheses=[hypothesis("two objects", "c-1")])
        self.assertEqual(self.entry(learning.due(self.project))["number"], 4)

    def test_a_rule_dictated_in_a_note_is_due_at_once_until_it_is_proposed(self) -> None:
        self.vote("potions-01", reject("a-1"), sorted={"rules": [{"text": "Always a bright glass.", "defect": "dull glass"}, {"text": "No shadows.", "proposed": "r-001"}, {"text": "Thin lines."}]})
        told = learning.due(self.project)
        self.assertEqual(told["defects"], [])
        self.assertEqual(
            told["notes"],
            [
                {"origin": "note", "round": "potions-01", "index": 0, "family": "potions", "text": "Always a bright glass.", "defect": "dull glass"},
                {"origin": "note", "round": "potions-01", "index": 2, "family": "potions", "text": "Thin lines."},
            ],
        )

    def test_nothing_is_due_in_an_empty_project(self) -> None:
        self.assertEqual(learning.due(self.project), {"threshold": 3, "defects": [], "notes": [], "returning": [], "problems": []})

    def test_a_defect_of_an_active_rule_found_again_in_the_latest_round_of_its_family_is_returning(self) -> None:
        self.vote("potions-01", reject("a-1"), hypotheses=[hypothesis("two objects", "a-1")], sent="2026-02-01T09:00:00Z")
        self.vote("potions-02", reject("b-1"), reject("b-2", reasons=["Two Objects"]), reject("b-3"), like("b-4"), sent="2026-02-12T09:00:00Z", hypotheses=[hypothesis("two objects", "b-1"), hypothesis("shadow", "b-3")])
        self.vote("swords-01", reject("s-1"), family="swords", sent="2026-02-13T09:00:00Z", hypotheses=[hypothesis("two objects", "s-1")])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"), make_rule("r-002", defect="shadow", scope={"level": "family", "name": "swords"}, since="2026-02-10T00:00:00Z"))
        told = learning.due(self.project)
        self.assertEqual(told["returning"], [{"rule": "r-001", "defect": "two objects", "family": "potions", "round": "potions-02", "items": ["b-1", "b-2"]}])

    def test_a_defect_found_before_the_rule_was_active_is_not_returning(self) -> None:
        self.vote("potions-01", reject("a-1"), hypotheses=[hypothesis("two objects", "a-1")], sent="2026-02-01T09:00:00Z")
        self.set_rules(make_rule("r-001", scope=PROJECT, since="2026-02-10T00:00:00Z"))
        self.assertEqual(learning.due(self.project)["returning"], [])
        self.set_rules(make_rule("r-001", scope=PROJECT, since="2026-02-01T09:00:00Z"))
        self.assertEqual(len(learning.due(self.project)["returning"]), 1)

    def test_only_active_rules_come_back_and_only_where_they_hold(self) -> None:
        self.vote("potions-01", reject("a-1", style="icons-16", subject="red potion"), reject("a-2", style="icons-32", subject="blue potion"), sent="2026-02-12T09:00:00Z", hypotheses=[hypothesis("two objects", "a-1", "a-2")])
        self.set_rules(
            make_rule("r-001", scope=STYLE),
            make_rule("r-002", scope={"level": "style", "name": "icons-99"}),
            make_rule("r-003", scope=PROJECT, state="retired"),
            make_rule("r-004", scope=PROJECT, state="proposed"),
            make_rule("r-005", scope={"level": "subject", "name": "blue potion"}),
        )
        self.assertEqual([(one["rule"], one["items"]) for one in learning.due(self.project)["returning"]], [("r-001", ["a-1"]), ("r-005", ["a-2"])])

    def test_a_votes_file_that_is_not_sound_is_told_and_the_rest_goes_on(self) -> None:
        self.three_rejects()
        (self.votes_path("x").parent / "bad-01.json").write_text("[]", encoding="utf-8")
        told = learning.due(self.project)
        self.assertEqual(len(told["defects"]), 1)
        self.assertEqual([problem["file"] for problem in told["problems"]], ["bad-01.json"])


class Propose(Case):
    def setUp(self) -> None:
        super().setUp()
        self.three_rejects()
        self.styles = self.project / "keepcool" / "styles"
        self.styles.mkdir()
        self.style_file = self.styles / "icons-16.json"
        self.style_file.write_text(json.dumps({"name": "icons-16", "look": {"outline": "bold lines", "colours": ["flat", "bright"]}}, indent=2), encoding="utf-8")

    def document(self, **changes: object) -> dict:
        made: dict = {
            "text": "One subject per image.",
            "defect": "two objects",
            "origin": "rejects",
            "guess": "The generator draws a second potion when the prompt says potions.",
            "scopes": [FAMILY, STYLE],
            "acts": [PROMPT, GUIDANCE],
            "evidence": [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")],
        }
        made.update(changes)
        return made

    def taste(self, **changes: object) -> dict:
        return {"id": "k1", "file": "keepcool/styles/icons-16.json", "field": "look.outline", "before": "bold lines", "after": "thin lines", **changes}

    def stays_as_it_was(self, document: object, *words: str) -> None:
        rules_before = (self.project / "keepcool" / "rules.json").read_bytes() if (self.project / "keepcool" / "rules.json").exists() else None
        votes_before = {path.name: path.read_bytes() for path in self.votes_path("x").parent.glob("*.json")}
        with self.assertRaises(LearningError) as caught:
            learning.propose(self.project, document)  # type: ignore[arg-type]
        for word in words:
            self.assertIn(word, str(caught.exception))
        rules_after = (self.project / "keepcool" / "rules.json").read_bytes() if (self.project / "keepcool" / "rules.json").exists() else None
        self.assertEqual(rules_after, rules_before)
        self.assertEqual({path.name: path.read_bytes() for path in self.votes_path("x").parent.glob("*.json")}, votes_before)
        self.assertFalse((self.project / "keepcool" / "proposals").exists())
        self.assertEqual(list((self.project / "keepcool").glob("*.lock")), [])

    def test_a_rule_is_proposed_and_a_proposal_file_is_written(self) -> None:
        told = learning.propose(self.project, self.document(contradicts=[], taste=[self.taste()]))
        self.assertEqual(told["proposal"], "r-001")
        rule = rules.load(self.project)[0]
        self.assertEqual((rule["id"], rule["state"], rule["scope"], rule["acts"], rule["defect"], rule["origin"], rule["text"]), ("r-001", "proposed", FAMILY, PROMPT, "two objects", "rejects", "One subject per image."))
        self.assertEqual(rule["evidence"], self.document()["evidence"])
        self.assertEqual(told["rule"]["id"], "r-001")
        path = self.project / "keepcool" / "proposals" / "r-001.json"
        self.assertEqual(told["file"], str(path))
        stored = formats.read(path, "proposal")
        self.assertEqual(
            {name: stored[name] for name in ("id", "rule", "guess", "scopes", "acts", "evidence", "contradicts", "taste", "state")},
            {"id": "r-001", "rule": "r-001", "guess": self.document()["guess"], "scopes": [FAMILY, STYLE], "acts": [PROMPT, GUIDANCE], "evidence": self.document()["evidence"], "contradicts": [], "taste": [self.taste()], "state": "waiting"},
        )
        self.assertTrue(formats._is_timestamp(stored["created"]))
        self.assertEqual(list((self.project / "keepcool").glob("*.lock")), [])

    def test_the_next_proposal_gets_the_next_id(self) -> None:
        learning.propose(self.project, self.document())
        self.vote("potions-03", reject("c-1"), reject("c-2"), reject("c-3"), hypotheses=[hypothesis("shadow", "c-1", "c-2", "c-3")])
        told = learning.propose(self.project, self.document(defect="shadow", text="No shadows.", evidence=[seen("potions-03", n) for n in ("c-1", "c-2", "c-3")], scopes=[FAMILY]))
        self.assertEqual(told["proposal"], "r-002")

    def test_what_makes_a_rule_unsound_is_refused_and_nothing_is_written(self) -> None:
        for changes, words in (
            ({"text": ""}, ("text",)),
            ({"defect": " "}, ("defect",)),
            ({"scopes": []}, ("scopes",)),
            ({"scopes": [{"level": "world"}]}, ("scopes",)),
            ({"scopes": [FAMILY, FAMILY]}, ("scopes", "twice")),
            ({"scopes": "family"}, ("scopes",)),
            ({"acts": []}, ("acts",)),
            ({"acts": [{"as": "magic"}]}, ("acts",)),
            ({"origin": "dream"}, ("origin",)),
            ({"origin": "starter"}, ("origin",)),
            ({"guess": ""}, ("guess",)),
            ({"evidence": "a-1"}, ("evidence",)),
            ({"mood": "x"}, ("mood",)),
        ):
            with self.subTest(changes=changes):
                self.stays_as_it_was(self.document(**changes), *words)

    def test_evidence_must_be_real_rejected_items_of_real_votes(self) -> None:
        good = self.document()["evidence"]
        for evidence, words in (
            (good[:2] + [seen("potions-09", "a-1")], ("potions-09",)),
            (good[:2] + [seen("potions-01", "ghost")], ("ghost",)),
            (good[:2] + [seen("potions-01", "a-3")], ("a-3", "not rejected")),
            (good[:2] + [{"round": "potions-01"}], ("evidence",)),
            (good + [good[0]], ("twice",)),
        ):
            with self.subTest(evidence=evidence):
                self.stays_as_it_was(self.document(evidence=evidence), *words)

    def test_the_evidence_must_be_enough_for_the_threshold(self) -> None:
        self.stays_as_it_was(self.document(evidence=self.document()["evidence"][:2]), "3", "at least")
        self.config(rule_after=2)
        learning.propose(self.project, self.document(evidence=self.document()["evidence"][:2]))

    def test_the_evidence_must_belong_where_the_rule_will_hold(self) -> None:
        self.vote("swords-01", reject("s-1"), reject("s-2"), reject("s-3"), family="swords", hypotheses=[hypothesis("two objects", "s-1", "s-2", "s-3")])
        self.stays_as_it_was(self.document(evidence=[seen("swords-01", n) for n in ("s-1", "s-2", "s-3")]), "swords", "potions")
        self.stays_as_it_was(self.document(scopes=[{"level": "style", "name": "icons-32"}]), "icons-32")
        self.stays_as_it_was(self.document(scopes=[{"level": "subject", "name": "red potion"}]), "subject")

    def test_a_rule_that_is_in_the_project_already_or_waiting_is_not_proposed_again(self) -> None:
        for state, scope in (("active", PROJECT), ("active", FAMILY), ("proposed", FAMILY)):
            with self.subTest(state=state, scope=scope["level"]):
                self.set_rules(make_rule("r-001", scope=scope, state=state))
                self.stays_as_it_was(self.document(), "r-001")
        (self.project / "keepcool" / "rules.json").unlink()

    def test_a_proposal_stopped_before_its_file_is_finished_by_proposing_again(self) -> None:
        real = formats.write

        def failing(path: "Path | str", kind: str, document: dict) -> None:
            if kind == "proposal":
                raise OSError("the disk is full")
            real(path, kind, document)

        with mock.patch.object(formats, "write", failing), self.assertRaises(OSError):
            learning.propose(self.project, self.document())
        self.assertEqual([rule["state"] for rule in rules.load(self.project)], ["proposed"])
        with self.assertRaises(LearningError):  # not the same proposal
            learning.propose(self.project, self.document(text="Something else."))
        self.assertEqual(learning.propose(self.project, self.document())["proposal"], "r-001")
        self.assertEqual(len(rules.load(self.project)), 1)
        with self.assertRaises(LearningError):  # now it is whole, and waiting
            learning.propose(self.project, self.document())

    def test_a_rule_the_person_rejected_comes_back_only_with_new_evidence(self) -> None:
        old = self.document()["evidence"]
        self.set_rules(make_rule("r-001", scope=FAMILY, state="rejected", evidence=old))
        self.stays_as_it_was(self.document(scopes=[FAMILY]), "rejected")
        self.vote("potions-03", reject("c-1", style="icons-16"), hypotheses=[hypothesis("two objects", "c-1")])
        told = learning.propose(self.project, self.document(scopes=[FAMILY], evidence=old + [seen("potions-03", "c-1")]))
        self.assertEqual(told["proposal"], "r-002")

    def test_a_proposal_names_the_active_rules_it_contradicts(self) -> None:
        self.set_rules(make_rule("r-001", defect="shadow", scope=PROJECT), make_rule("r-002", defect="flat", scope=PROJECT, state="retired"))
        told = learning.propose(self.project, self.document(contradicts=[{"rule": "r-001", "text": "It asks for deep shadows."}]))
        self.assertEqual(formats.read(self.project / "keepcool" / "proposals" / "r-003.json", "proposal")["contradicts"], [{"rule": "r-001", "text": "It asks for deep shadows."}])
        self.assertEqual(told["proposal"], "r-003")
        for bad in ([{"rule": "r-002", "text": "x"}], [{"rule": "r-099", "text": "x"}], [{"rule": "r-001"}], [{"rule": "r-001", "text": ""}], ["r-001"], "r-001"):
            with self.subTest(bad=bad):
                self.vote("potions-09", reject("z-1"))
                self.stays_as_it_was_after(bad)

    def stays_as_it_was_after(self, contradicts: object) -> None:
        before = (self.project / "keepcool" / "rules.json").read_bytes()
        with self.assertRaises(LearningError) as caught:
            learning.propose(self.project, self.document(defect="another one", contradicts=contradicts))
        self.assertIn("contradicts", str(caught.exception))
        self.assertEqual((self.project / "keepcool" / "rules.json").read_bytes(), before)

    def test_a_note_may_dictate_a_rule_without_evidence_and_marks_the_line_of_the_note(self) -> None:
        learning.record(self.project, "potions-01", {"sorted": {"rules": [{"text": "Always a bright glass.", "defect": "dull glass"}]}})
        document = {"text": "Always a bright glass.", "defect": "dull glass", "origin": "note", "guess": "The person asked for it.", "scopes": [FAMILY], "acts": [PROMPT], "evidence": [], "note": {"round": "potions-01", "index": 0}}
        told = learning.propose(self.project, document)
        self.assertEqual(told["rule"]["origin"], "note")
        self.assertEqual(self.read_votes("potions-01")["sorted"]["rules"][0]["proposed"], told["proposal"])
        self.assertEqual(learning.due(self.project)["notes"], [])
        self.stays_as_it_was_after_note(document)

    def stays_as_it_was_after_note(self, document: dict) -> None:
        with self.assertRaises(LearningError):
            learning.propose(self.project, {**document, "scopes": [STYLE]})

    def test_a_note_that_is_not_there_or_is_not_a_rule_or_not_from_a_note_is_refused(self) -> None:
        learning.record(self.project, "potions-01", {"sorted": {"rules": [{"text": "x", "defect": "dull glass"}]}})
        document = {"text": "x", "defect": "dull glass", "origin": "note", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT], "evidence": []}
        for note in ({"round": "potions-01", "index": 1}, {"round": "potions-01", "index": -1}, {"round": "potions-09", "index": 0}, {"round": "potions-01"}, {"index": 0}, "potions-01", {"round": "potions-01", "index": True}):
            with self.subTest(note=note):
                self.stays_as_it_was({**document, "note": note}, "note")
        self.stays_as_it_was({**document, "origin": "rejects", "note": {"round": "potions-01", "index": 0}}, "note")

    def test_a_note_does_not_need_the_threshold_but_what_it_names_must_be_real(self) -> None:
        document = {"text": "Thin lines.", "defect": "thick lines", "origin": "note", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT]}
        self.stays_as_it_was({**document, "evidence": [seen("potions-01", "ghost")]}, "ghost")
        learning.propose(self.project, {**document, "evidence": [seen("potions-01", "a-1")]})

    def test_a_note_cannot_ask_again_for_what_was_rejected_nor_for_what_waits(self) -> None:
        document = {"text": "Thin lines.", "defect": "thick lines", "origin": "note", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT], "evidence": []}
        self.set_rules(make_rule("r-001", defect="thick lines", scope=FAMILY, state="rejected"))
        self.stays_as_it_was(document, "rejected")
        self.set_rules(make_rule("r-001", defect="thick lines", scope=FAMILY, state="proposed"))
        self.stays_as_it_was(document, "waiting")

    def test_a_note_may_dictate_what_an_active_rule_covers_since_it_is_the_person_who_speaks(self) -> None:
        self.set_rules(make_rule("r-001", defect="thick lines", scope=PROJECT))
        told = learning.propose(self.project, {"text": "Thin lines.", "defect": "thick lines", "origin": "note", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT], "evidence": []})
        self.assertEqual(told["proposal"], "r-002")

    def test_a_rule_that_comes_from_the_history_needs_the_threshold_of_rejections(self) -> None:
        self.vote("potions-04", like("l-1"), like("l-2"), like("l-3"), like("l-4"))
        liked = [seen("potions-04", name) for name in ("l-1", "l-2", "l-3", "l-4")]
        self.stays_as_it_was(self.document(origin="history", evidence=liked), "not rejected")
        self.stays_as_it_was(self.document(origin="history", evidence=[]), "3", "at least")
        self.stays_as_it_was(self.document(origin="history", evidence=self.document()["evidence"][:2]), "3", "at least")
        told = learning.propose(self.project, self.document(origin="history"))
        self.assertEqual(told["rule"]["origin"], "history")

    def test_a_proposal_of_taste_alone_has_no_rule(self) -> None:
        told = learning.propose(self.project, {"guess": "The outlines read heavy.", "taste": [self.taste()]})
        self.assertEqual((told["proposal"], told["rule"]), ("t-001", None))
        self.assertFalse((self.project / "keepcool" / "rules.json").exists())
        stored = formats.read(self.project / "keepcool" / "proposals" / "t-001.json", "proposal")
        self.assertNotIn("rule", stored)
        self.assertEqual((stored["scopes"], stored["acts"], stored["evidence"]), ([], [], []))
        self.assertEqual(learning.propose(self.project, {"guess": "again", "taste": [self.taste(id="k2", field="look.colours.1", before="bright", after="soft")]})["proposal"], "t-002")

    def test_a_rule_and_taste_together_use_the_rule_id_and_taste_ids_may_repeat_across_proposals(self) -> None:
        learning.propose(self.project, {"guess": "x", "taste": [self.taste()]})
        told = learning.propose(self.project, self.document(taste=[self.taste()]))
        self.assertEqual(told["proposal"], "r-001")

    def test_a_proposal_of_neither_a_rule_nor_taste_is_refused(self) -> None:
        self.stays_as_it_was({"guess": "x"}, "taste")
        self.stays_as_it_was({"guess": "x", "taste": []}, "taste")
        self.stays_as_it_was({"taste": [self.taste()]}, "guess")
        self.stays_as_it_was({"guess": "x", "taste": [self.taste()], "defect": "d"}, "text")

    def test_the_taste_must_name_a_text_that_is_there_exactly(self) -> None:
        other = self.project / "keepcool" / "recipes"
        other.mkdir()
        (other / "bright.json").write_text(json.dumps({"steps": [{"prompt": "bright"}], "note": 5}), encoding="utf-8")
        outside = self.project / "keepcool" / "secret.json"
        outside.write_text(json.dumps({"look": {"outline": "bold lines"}}), encoding="utf-8")
        (self.styles / "broken.json").write_text("{nope", encoding="utf-8")
        for change, words in (
            ({"before": "Bold lines"}, ("before", "bold lines")),
            ({"field": "look.shadow"}, ("look.shadow",)),
            ({"field": "look.colours"}, ("text",)),
            ({"field": "look"}, ("text",)),
            ({"field": "look.colours.7"}, ("look.colours.7",)),
            ({"field": ""}, ("field",)),
            ({"field": "look..outline"}, ("field",)),
            ({"file": "keepcool/styles/nothing.json"}, ("nothing.json",)),
            ({"file": "keepcool/secret.json"}, ("styles", "recipes")),
            ({"file": "keepcool/styles/../secret.json"}, ("file",)),
            ({"file": "../keepcool/styles/icons-16.json"}, ("file",)),
            ({"file": "/etc/passwd"}, ("file",)),
            ({"file": "keepcool/styles"}, ("styles",)),
            ({"file": "keepcool/styles/broken.json"}, ("broken.json",)),
            ({"file": "keepcool/styles/icons-16.json", "id": ""}, ("id",)),
            ({"after": ""}, ("after",)),
            ({"after": "x" * 4001}, ("after",)),
            ({"after": 3}, ("after",)),
            ({"extra": 1}, ("extra",)),
        ):
            with self.subTest(change=change):
                self.stays_as_it_was({"guess": "x", "taste": [self.taste(**change)]}, *words)
        self.stays_as_it_was({"guess": "x", "taste": [self.taste(file="keepcool/recipes/bright.json", field="note", before="5", after="y")]}, "text")
        self.stays_as_it_was({"guess": "x", "taste": [self.taste(), self.taste()]}, "twice")
        self.stays_as_it_was({"guess": "x", "taste": self.taste()}, "taste")
        learning.propose(self.project, {"guess": "x", "taste": [self.taste(file="keepcool/recipes/bright.json", field="steps.0.prompt", before="bright", after="softer")]})

    def test_a_link_that_leaves_the_project_through_the_styles_folder_is_refused(self) -> None:
        elsewhere = self.project.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "x.json").write_text(json.dumps({"a": "b"}), encoding="utf-8")
        link = self.styles / "out"
        try:
            link.symlink_to(elsewhere, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system does not make links")
        self.stays_as_it_was({"guess": "x", "taste": [self.taste(file="keepcool/styles/out/x.json", field="a", before="b")]}, "inside")


class Answer(Case):
    def setUp(self) -> None:
        super().setUp()
        self.three_rejects()
        self.styles = self.project / "keepcool" / "styles"
        self.styles.mkdir()
        self.style_file = self.styles / "icons-16.json"
        self.original = {"name": "icons-16", "look": {"outline": "bold lines", "colours": ["flat", "bright"]}}
        self.style_file.write_text(json.dumps(self.original, indent=2), encoding="utf-8")
        self.evidence = [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")]
        self.taste = {"id": "k1", "file": "keepcool/styles/icons-16.json", "field": "look.outline", "before": "bold lines", "after": "thin lines"}

    def propose(self, *, taste: bool = True, **changes: object) -> str:
        document: dict = {
            "text": "One subject per image.",
            "defect": "two objects",
            "origin": "rejects",
            "guess": "A second potion appears.",
            "scopes": [FAMILY, STYLE],
            "acts": [PROMPT, GUIDANCE],
            "evidence": self.evidence,
            "taste": [self.taste] if taste else [],
        }
        document.update(changes)
        return learning.propose(self.project, document)["proposal"]

    def rule(self, identifier: str = "r-001") -> dict:
        return next(rule for rule in rules.load(self.project) if rule["id"] == identifier)

    def proposal(self, identifier: str = "r-001") -> dict:
        return formats.read(self.project / "keepcool" / "proposals" / f"{identifier}.json", "proposal")

    def style(self) -> dict:
        return json.loads(self.style_file.read_text(encoding="utf-8"))

    def confirmed(self) -> "dict[str, list[bool]]":
        return {name: [one["confirmed"] for one in self.read_votes(name)["hypotheses"]] for name in ("potions-01", "potions-02")}

    def test_accepting_activates_the_rule_and_confirms_the_hypotheses_of_its_evidence(self) -> None:
        self.vote("potions-05", reject("e-1"), hypotheses=[hypothesis("shadow", "e-1")])
        formats.write(self.votes_path("potions-01"), "votes", {**self.read_votes("potions-01"), "hypotheses": [hypothesis("two objects", "a-1", "a-2"), hypothesis("dull glass", "a-1")]})
        identifier = self.propose()
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        rule = self.rule()
        self.assertEqual((rule["state"], rule["text"], rule["scope"], rule["acts"], rule["evidence"]), ("active", "One subject per image.", FAMILY, PROMPT, self.evidence))
        self.assertEqual([line["state"] for line in rule["history"]], ["proposed", "active"])
        self.assertEqual(self.confirmed(), {"potions-01": [True, False], "potions-02": [True]})
        self.assertEqual([one["confirmed"] for one in self.read_votes("potions-05")["hypotheses"]], [False])
        self.assertEqual(self.style()["look"]["outline"], "thin lines")
        self.assertEqual(self.style()["look"]["colours"], ["flat", "bright"])
        stored = self.proposal()
        self.assertEqual(stored["state"], "answered")
        self.assertTrue(formats._is_timestamp(stored["answered"]))
        self.assertEqual(stored["answer"]["rule"], {"decision": "accept"})
        self.assertNotIn("pending", stored)
        self.assertEqual((told["proposal"], told["rule"]["state"], told["taste"], told["problems"]), ("r-001", "active", {"k1": "applied"}, []))
        self.assertEqual(told["confirmed"], 2)

    def test_the_person_may_take_images_out_of_the_evidence(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "accept", "not_evidence": [seen("potions-02", "b-1")]}})
        self.assertEqual(self.rule()["evidence"], self.evidence[:2])
        self.assertEqual(self.confirmed(), {"potions-01": [True], "potions-02": [False]})

    def test_a_hypothesis_is_confirmed_when_any_of_its_images_stays_in_the_evidence(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "accept", "not_evidence": [seen("potions-01", "a-1")]}})
        self.assertEqual(self.confirmed()["potions-01"], [True])

    def test_changing_the_words_the_place_the_way_and_the_defect(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "change", "text": "Only one potion.", "scope": STYLE, "acts": GUIDANCE, "defect": "duplicates", "why": "Better said."}})
        rule = self.rule()
        self.assertEqual((rule["state"], rule["text"], rule["scope"], rule["acts"], rule["defect"], rule["history"][-1]["why"]), ("active", "Only one potion.", STYLE, GUIDANCE, "duplicates", "Better said."))
        self.assertEqual([one["defect"] for one in self.read_votes("potions-01")["hypotheses"]], ["duplicates"])
        self.assertEqual(self.confirmed(), {"potions-01": [True], "potions-02": [True]})

    def test_what_is_not_among_the_offers_or_not_allowed_is_refused_and_nothing_is_done(self) -> None:
        identifier = self.propose()
        votes_before = self.votes_path("potions-01").read_bytes()
        for rule_answer, taste_answer, words in (
            ({"decision": "accept", "scope": {"level": "project"}}, None, ("scope",)),
            ({"decision": "accept", "scope": {"level": "style", "name": "icons-32"}}, None, ("scope",)),
            ({"decision": "accept", "acts": {"as": "guidance", "extra": 1}}, None, ("acts",)),
            ({"decision": "accept", "text": "New words."}, None, ("text", "change")),
            ({"decision": "change", "text": ""}, None, ("text",)),
            ({"decision": "change", "text": "x" * 4001}, None, ("text",)),
            ({"decision": "maybe"}, None, ("decision",)),
            ({"decision": "accept", "not_evidence": [seen("potions-01", "a-3")]}, None, ("not_evidence",)),
            ({"decision": "accept", "not_evidence": seen("potions-01", "a-1")}, None, ("not_evidence",)),
            ({"decision": "none", "not_evidence": [seen("potions-01", "a-1")]}, None, ("not_evidence",)),
            ({"decision": "accept", "defect": ""}, None, ("defect",)),
            ({"decision": "none", "why": ""}, None, ("why",)),
            ({"decision": "accept", "why": 3}, None, ("why",)),
            ({"decision": "accept", "colour": "red"}, None, ("colour",)),
            ("accept", None, ("rule",)),
            ({"decision": "accept"}, {"k9": {"decision": "accept"}}, ("k9",)),
            ({"decision": "accept"}, {"k1": {"decision": "accept", "after": "x"}}, ("after", "change")),
            ({"decision": "accept"}, {"k1": {"decision": "change"}}, ("after",)),
            ({"decision": "accept"}, {"k1": {"decision": "change", "after": ""}}, ("after",)),
            ({"decision": "accept"}, {"k1": {"decision": "maybe"}}, ("decision",)),
            ({"decision": "accept"}, {"k1": "accept"}, ("k1",)),
            ({"decision": "accept"}, "accept", ("taste",)),
        ):
            with self.subTest(rule=rule_answer, taste=taste_answer):
                answers: dict = {"rule": rule_answer}
                if taste_answer is not None:
                    answers["taste"] = taste_answer
                with self.assertRaises(LearningError) as caught:
                    learning.answer(self.project, identifier, answers)
                for word in words:
                    self.assertIn(word, str(caught.exception))
                self.assertEqual(self.rule()["state"], "proposed")
                self.assertEqual(self.proposal()["state"], "waiting")
                self.assertNotIn("pending", self.proposal())
                self.assertEqual(self.votes_path("potions-01").read_bytes(), votes_before)
                self.assertEqual(self.style(), self.original)
        with self.assertRaisesRegex(LearningError, "rule"):
            learning.answer(self.project, identifier, {"taste": {}})
        with self.assertRaisesRegex(LearningError, "answers"):
            learning.answer(self.project, identifier, [])  # type: ignore[arg-type]
        with self.assertRaisesRegex(LearningError, "mood"):
            learning.answer(self.project, identifier, {"rule": {"decision": "none"}, "mood": 1})

    def test_the_offered_scope_and_acts_may_be_chosen(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "accept", "scope": STYLE, "acts": GUIDANCE}})
        self.assertEqual((self.rule()["scope"], self.rule()["acts"]), (STYLE, GUIDANCE))

    def test_another_defect_rejects_the_rule_and_names_it_and_the_hypotheses_follow_a_person_who_wrote_it(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "other", "defect": "wobbly outline", "why": "It is the line, not the count."}})
        rule = self.rule()
        self.assertEqual(rule["state"], "rejected")
        self.assertEqual(rule["history"][-1]["why"], "another defect: wobbly outline. It is the line, not the count.")
        self.assertEqual(rule["evidence"], self.evidence)
        hypotheses = self.read_votes("potions-01")["hypotheses"]
        self.assertEqual((hypotheses[0]["defect"], hypotheses[0]["confirmed"], hypotheses[0]["by"], hypotheses[0]["text"]), ("wobbly outline", True, "person", "It is the line, not the count."))
        self.assertEqual(self.confirmed()["potions-02"], [True])
        self.assertEqual(self.proposal()["state"], "answered")

    def test_another_defect_that_the_person_did_not_name_changes_no_hypothesis(self) -> None:
        self.config(rule_after=1)
        identifier = self.propose(taste=False)
        before = self.votes_path("potions-01").read_bytes()
        learning.answer(self.project, identifier, {"rule": {"decision": "other", "why": "Something else."}})
        self.assertEqual(self.rule()["history"][-1]["why"], "another defect: Something else.")
        self.assertEqual(self.votes_path("potions-01").read_bytes(), before)
        identifier = self.propose(taste=False, defect="shadow", text="No shadows.", evidence=[seen("potions-02", "b-1")], scopes=[FAMILY])
        self.assertEqual(identifier, "r-002")

    def test_another_defect_with_nothing_said_is_still_a_no(self) -> None:
        identifier = self.propose(taste=False)
        learning.answer(self.project, identifier, {"rule": {"decision": "other"}})
        self.assertEqual(self.rule()["history"][-1]["why"], "another defect: not named")

    def test_no_rejects_the_rule_with_the_reason_and_leaves_the_hypotheses(self) -> None:
        self.config(rule_after=1)
        identifier = self.propose(taste=False)
        before = self.votes_path("potions-01").read_bytes()
        learning.answer(self.project, identifier, {"rule": {"decision": "none", "why": "It is fine as it is."}})
        self.assertEqual((self.rule()["state"], self.rule()["history"][-1]["why"]), ("rejected", "It is fine as it is."))
        self.assertEqual(self.votes_path("potions-01").read_bytes(), before)
        identifier = self.propose(taste=False, defect="shadow", text="No shadows.", evidence=[seen("potions-02", "b-1")], scopes=[FAMILY])
        learning.answer(self.project, identifier, {"rule": {"decision": "none"}})
        self.assertEqual(self.rule("r-002")["history"][-1]["why"], "the person said no")

    def test_taste_changes_only_what_it_says_and_only_if_the_text_is_still_there(self) -> None:
        identifier = self.propose()
        learning.answer(self.project, identifier, {"rule": {"decision": "none"}, "taste": {"k1": {"decision": "change", "after": "hairline"}}})
        self.assertEqual(self.style(), {**self.original, "look": {"outline": "hairline", "colours": ["flat", "bright"]}})
        self.assertEqual(self.style_file.read_text(encoding="utf-8"), json.dumps(self.original, indent=2).replace('"bold lines"', '"hairline"'))  # the layout of the file is kept, not written afresh

    def test_a_place_in_a_list_is_changed_by_its_position(self) -> None:
        identifier = learning.propose(self.project, {"guess": "x", "taste": [{"id": "k2", "file": "keepcool/styles/icons-16.json", "field": "look.colours.1", "before": "bright", "after": "soft"}]})["proposal"]
        learning.answer(self.project, identifier, {"taste": {"k2": {"decision": "accept"}}})
        self.assertEqual(self.style()["look"]["colours"], ["flat", "soft"])

    def test_taste_that_was_changed_meanwhile_is_told_and_the_rest_is_kept(self) -> None:
        identifier = self.propose()
        self.style_file.write_text(json.dumps({**self.original, "look": {"outline": "medium", "colours": []}}), encoding="utf-8")
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        self.assertEqual(self.rule()["state"], "active")
        self.assertEqual(told["taste"], {"k1": "stale"})
        self.assertEqual(len(told["problems"]), 1)
        self.assertIn("look.outline", told["problems"][0])
        self.assertEqual(self.style()["look"]["outline"], "medium")
        self.assertEqual(self.proposal()["answer"]["problems"], told["problems"])

    def test_taste_whose_file_went_away_is_told(self) -> None:
        identifier = self.propose()
        self.style_file.unlink()
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        self.assertEqual(told["taste"], {"k1": "stale"})
        self.assertEqual(self.rule()["state"], "active")

    def test_taste_not_answered_or_refused_is_left_alone(self) -> None:
        self.config(rule_after=1)
        identifier = self.propose()
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}})
        self.assertEqual((told["taste"], self.style()), ({"k1": "skipped"}, self.original))
        identifier = self.propose(defect="shadow", text="No shadows.", evidence=[seen("potions-02", "b-1")], scopes=[FAMILY])
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "none"}}})
        self.assertEqual((told["taste"], self.style()), ({"k1": "skipped"}, self.original))

    def test_a_proposal_of_taste_alone_is_answered_without_a_rule(self) -> None:
        identifier = learning.propose(self.project, {"guess": "x", "taste": [self.taste]})["proposal"]
        told = learning.answer(self.project, identifier, {"taste": {"k1": {"decision": "accept"}}})
        self.assertEqual((told["rule"], told["taste"]), (None, {"k1": "applied"}))
        self.assertEqual(self.style()["look"]["outline"], "thin lines")
        self.assertEqual(self.proposal(identifier)["state"], "answered")
        other = learning.propose(self.project, {"guess": "x", "taste": [{**self.taste, "before": "thin lines", "after": "x"}]})["proposal"]
        with self.assertRaisesRegex(LearningError, "rule"):
            learning.answer(self.project, other, {"rule": {"decision": "accept"}, "taste": {}})

    def test_answering_twice_is_refused_and_changes_nothing(self) -> None:
        identifier = self.propose()
        learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        before = [path.read_bytes() for path in (self.project / "keepcool").rglob("*.json")]
        with self.assertRaisesRegex(LearningError, "answered already"):
            learning.answer(self.project, identifier, {"rule": {"decision": "none"}})
        self.assertEqual([path.read_bytes() for path in (self.project / "keepcool").rglob("*.json")], before)

    def test_a_proposal_that_is_not_there_is_told(self) -> None:
        for name in ("r-009", "../x", "", "r-1/../x"):
            with self.subTest(name=name), self.assertRaises(LearningError):
                learning.answer(self.project, name, {"rule": {"decision": "none"}})

    def test_a_rule_that_is_no_longer_proposed_makes_the_answer_refused(self) -> None:
        identifier = self.propose(taste=False)
        rules.decide(self.project, "r-001", "active")
        with self.assertRaisesRegex(LearningError, "r-001.*active"):
            learning.answer(self.project, identifier, {"rule": {"decision": "none"}})

    def test_a_crash_half_way_is_mended_by_the_same_answer_again(self) -> None:
        identifier = self.propose()
        answers = {"rule": {"decision": "accept", "not_evidence": [seen("potions-02", "b-1")]}, "taste": {"k1": {"decision": "accept"}}}
        with mock.patch.object(learning, "_set_field", side_effect=OSError("disk full")), self.assertRaises(OSError):
            learning.answer(self.project, identifier, answers)
        self.assertEqual(self.rule()["state"], "active")
        self.assertEqual(self.proposal()["state"], "waiting")
        self.assertIn("pending", self.proposal())
        self.assertEqual(self.style(), self.original)
        told = learning.answer(self.project, identifier, answers)
        self.assertEqual(told["taste"], {"k1": "applied"})
        self.assertEqual([line["state"] for line in self.rule()["history"]], ["proposed", "active"])
        self.assertEqual(self.rule()["evidence"], self.evidence[:2])
        self.assertEqual(self.confirmed(), {"potions-01": [True], "potions-02": [False]})
        self.assertEqual(self.style()["look"]["outline"], "thin lines")
        stored = self.proposal()
        self.assertEqual((stored["state"], "pending" in stored), ("answered", False))

    def test_a_crash_after_the_taste_but_before_the_end_is_mended_too(self) -> None:
        identifier = self.propose()
        answers = {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}}
        with mock.patch.object(learning, "_finish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            learning.answer(self.project, identifier, answers)
        self.assertEqual(self.style()["look"]["outline"], "thin lines")
        told = learning.answer(self.project, identifier, answers)
        self.assertEqual(told["taste"], {"k1": "applied"}, "the field holds the new text already: it is done, not stale")
        self.assertEqual(told["problems"], [])
        self.assertEqual([line["state"] for line in self.rule()["history"]], ["proposed", "active"])

    def test_a_crash_after_the_rule_was_rejected_is_mended_too(self) -> None:
        identifier = self.propose(taste=False)
        answers = {"rule": {"decision": "other", "defect": "wobbly outline", "why": "No."}}
        with mock.patch.object(learning, "_confirm", side_effect=OSError("disk full")), self.assertRaises(OSError):
            learning.answer(self.project, identifier, answers)
        self.assertEqual(self.rule()["state"], "rejected")
        learning.answer(self.project, identifier, answers)
        self.assertEqual([line["state"] for line in self.rule()["history"]], ["proposed", "rejected"])
        self.assertEqual(self.proposal()["state"], "answered")

    def test_after_a_crash_another_answer_is_refused(self) -> None:
        identifier = self.propose()
        with mock.patch.object(learning, "_set_field", side_effect=OSError("disk full")), self.assertRaises(OSError):
            learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        with self.assertRaisesRegex(LearningError, "half"):
            learning.answer(self.project, identifier, {"rule": {"decision": "none"}})

    def test_the_taste_may_hold_text_with_other_content_kept_whole(self) -> None:
        self.style_file.write_text(json.dumps({"name": "ícones", "look": {"outline": "bold lines", "n": 1.5, "ok": True, "nothing": None}}, ensure_ascii=False), encoding="utf-8")
        identifier = learning.propose(self.project, {"guess": "x", "taste": [self.taste]})["proposal"]
        learning.answer(self.project, identifier, {"taste": {"k1": {"decision": "accept"}}})
        self.assertEqual(self.style(), {"name": "ícones", "look": {"outline": "thin lines", "n": 1.5, "ok": True, "nothing": None}})


    # What the files of a project may hold that answer() has to meet without being the proposer's own.

    def edit_rule(self, **changes: object) -> None:
        rules.save(self.project, [{**rule, **changes} if rule["id"] == "r-001" else rule for rule in rules.load(self.project)])

    def unchanged_after_refusal(self, identifier: str, answers: dict, *words: str) -> None:
        files = {path: path.read_bytes() for path in (self.project / "keepcool").rglob("*.json")}
        with self.assertRaises(LearningError) as caught:
            learning.answer(self.project, identifier, answers)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual({path: path.read_bytes() for path in (self.project / "keepcool").rglob("*.json")}, files)

    def test_the_proposal_keeps_the_rule_as_it_was_proposed(self) -> None:
        identifier = self.propose(taste=False)
        self.assertEqual(self.proposal(identifier)["proposed"], {"text": "One subject per image.", "scope": FAMILY, "acts": PROMPT, "defect": "two objects"})

    def test_a_rule_changed_after_it_was_proposed_is_not_decided_on(self) -> None:
        identifier = self.propose()
        for changes in ({"text": "Draw nothing at all."}, {"acts": GUIDANCE}, {"scope": STYLE}, {"defect": "wobbly outline"}):
            with self.subTest(changes=changes):
                before = {name: self.rule()[name] for name in changes}
                self.edit_rule(**changes)
                self.unchanged_after_refusal(identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}}, "r-001", "changed", next(iter(changes)))
                self.assertEqual((self.rule()["state"], self.proposal()["state"]), ("proposed", "waiting"))
                self.edit_rule(**before)
        learning.answer(self.project, identifier, {"rule": {"decision": "accept"}})  # as proposed again, it is decided
        self.assertEqual(self.rule()["state"], "active")

    def test_the_page_of_a_rule_changed_after_it_was_proposed_is_not_opened(self) -> None:
        from keepcool import proposals

        identifier = self.propose(taste=False)
        self.edit_rule(text="Draw nothing at all.")
        with mock.patch.object(proposals.review, "_launch", side_effect=AssertionError("a page must not be opened")), self.assertRaisesRegex(proposals.ProposalError, "changed"):
            proposals.open_page(self.project, identifier, home=self.project.parent / "home")

    def test_a_record_of_a_half_done_answer_does_not_stop_a_rule_that_nothing_was_done_to(self) -> None:
        identifier = self.propose(taste=False)
        stored = self.proposal(identifier)
        formats.write(self.project / "keepcool" / "proposals" / f"{identifier}.json", "proposal", {**stored, "pending": {"answers": {"rule": {"decision": "accept"}, "taste": {}}, "defect": "two objects"}})
        told = learning.answer(self.project, identifier, {"rule": {"decision": "none", "why": "No."}})
        self.assertEqual((told["rule"]["state"], self.rule()["state"], self.proposal(identifier)["state"]), ("rejected", "rejected", "answered"))

    def test_a_record_of_a_half_done_answer_that_is_not_sound_is_told_not_a_crash(self) -> None:
        identifier = self.propose(taste=False)
        answers = {"rule": {"decision": "accept"}}
        learning.answer(self.project, identifier, answers)
        stored = self.proposal(identifier)
        waiting = {key: value for key, value in stored.items() if key not in ("answer", "answered")}
        for pending in ({"answers": {"rule": {"decision": "accept"}, "taste": {}}}, {"answers": 3, "defect": None}, {"defect": "x"}, {"answers": {"rule": {"decision": "accept"}, "taste": {}}, "defect": 4}):
            with self.subTest(pending=pending):
                formats.write(self.project / "keepcool" / "proposals" / f"{identifier}.json", "proposal", {**waiting, "state": "waiting", "pending": pending})
                self.unchanged_after_refusal(identifier, answers, identifier)

    def test_a_record_of_a_half_done_answer_does_not_bring_a_retired_rule_back(self) -> None:
        identifier = self.propose(taste=False)
        answers = {"rule": {"decision": "accept"}}
        learning.answer(self.project, identifier, answers)
        rules.decide(self.project, "r-001", "retired", "It does not help.")
        stored = self.proposal(identifier)
        waiting = {key: value for key, value in stored.items() if key not in ("answer", "answered")}
        formats.write(self.project / "keepcool" / "proposals" / f"{identifier}.json", "proposal", {**waiting, "state": "waiting", "pending": {"answers": {"rule": {"decision": "accept"}, "taste": {}}, "defect": "two objects"}})
        self.unchanged_after_refusal(identifier, answers, "retired")
        self.assertEqual(self.rule()["state"], "retired")

    def test_a_proposal_of_a_rule_that_is_active_does_not_crash_a_no(self) -> None:
        identifier = self.propose(taste=False)
        rules.decide(self.project, "r-001", "active")
        with self.assertRaisesRegex(LearningError, "active"):
            learning.answer(self.project, identifier, {"rule": {"decision": "none"}})

    def test_a_damaged_votes_file_does_not_stop_the_answer_after_the_rule_is_active(self) -> None:
        identifier = self.propose(taste=False)
        self.votes_path("potions-02").write_text("{oops", encoding="utf-8")
        formats.write(self.votes_path("potions-01"), "votes", {**self.read_votes("potions-01"), "hypotheses": [hypothesis("two objects", "a-1")]})
        told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}})
        self.assertEqual((told["rule"]["state"], self.proposal(identifier)["state"], told["confirmed"]), ("active", "answered", 1))

    def test_evidence_with_a_path_for_a_round_does_not_reach_outside_the_votes(self) -> None:
        identifier = self.propose(taste=False)
        outside = self.project.parent / "outside"
        self.edit_rule(evidence=[*self.rule()["evidence"], {"round": "../../../outside", "item": "x"}])
        (self.project.parent / "outside.json.lock").write_text("not ours", encoding="utf-8")
        touched = []
        real = locks.alone

        @contextlib.contextmanager
        def watching(path: object):  # type: ignore[no-untyped-def]
            touched.append(Path(str(path)).resolve())
            with real(path):
                yield

        with mock.patch.object(locks, "alone", watching):
            told = learning.answer(self.project, identifier, {"rule": {"decision": "accept"}})
        self.assertEqual((told["rule"]["state"], self.proposal(identifier)["state"]), ("active", "answered"))
        self.assertTrue(all(path.is_relative_to(self.project) for path in touched), touched)
        self.assertEqual((self.project.parent / "outside.json.lock").read_text(encoding="utf-8"), "not ours")
        self.assertFalse(outside.exists())

    def test_propose_and_answer_do_their_writing_under_the_lock_of_learning(self) -> None:
        held: "list[bool]" = []

        @contextlib.contextmanager
        def lock(project: object):  # type: ignore[no-untyped-def]
            held.append(True)
            try:
                yield
            finally:
                held.pop()

        def inside(real: "object") -> "object":
            def wrapper(*arguments: object, **options: object) -> object:
                self.assertTrue(held, "written outside the lock")
                return real(*arguments, **options)  # type: ignore[operator]

            return wrapper

        with mock.patch.object(learning, "_learning_lock", lock), mock.patch.object(rules, "add", inside(rules.add)):
            identifier = self.propose()
        with mock.patch.object(learning, "_learning_lock", lock), mock.patch.object(rules, "decide", inside(rules.decide)), mock.patch.object(learning, "_set_field", inside(learning._set_field)):
            learning.answer(self.project, identifier, {"rule": {"decision": "accept"}, "taste": {"k1": {"decision": "accept"}}})
        self.assertEqual(held, [])


    # A change of taste changes one text in the file, and nothing else in it.

    def write_style(self, text: str) -> bytes:
        raw = text.encode("utf-8")
        self.style_file.write_bytes(raw)
        return raw

    def answer_taste(self) -> dict:
        identifier = learning.propose(self.project, {"guess": "x", "taste": [self.taste]})["proposal"]
        return learning.answer(self.project, identifier, {"taste": {"k1": {"decision": "accept"}}})

    def test_the_rest_of_the_file_stays_as_it_was_byte_for_byte(self) -> None:
        raw = self.write_style('\ufeff{\r\n    "name": "icons-16",\r\n    "n": 1e2,\r\n    "big": 12345678901234567890123,\r\n    "look": {"outline": "old", "outline": "bold lines", "colours": ["flat", "bright"]}\r\n}\r\n')
        told = self.answer_taste()
        self.assertEqual(told["taste"], {"k1": "applied"})
        self.assertEqual(self.style_file.read_bytes(), raw.replace(b'"outline": "bold lines"', b'"outline": "thin lines"'))

    def test_a_text_with_quotes_lines_and_letters_is_written_so_that_it_reads_back_the_same(self) -> None:
        words = 'a "quoted" line\nand a second, \\ and é and 😀'
        self.taste["after"] = words
        self.write_style('{"look": {"outline": "bold lines"}, "outline": "bold lines"}')
        self.taste["field"] = "look.outline"
        self.answer_taste()
        self.assertEqual(json.loads(self.style_file.read_text(encoding="utf-8")), {"look": {"outline": words}, "outline": "bold lines"})

    def test_a_text_in_a_list_is_found_by_its_position(self) -> None:
        raw = self.write_style('{"look": {"colours": ["flat", ["bold lines"], {"x": "bold lines"}]}}')
        self.taste["field"] = "look.colours.1.0"
        self.answer_taste()
        self.assertEqual(self.style_file.read_bytes(), raw.replace(b'["bold lines"]', b'["thin lines"]'))

    def test_a_change_that_would_alter_anything_else_is_refused_and_nothing_is_written(self) -> None:
        raw = self.write_style('{"look": {"outline": "bold lines", "n": 1e2}}')
        parsed = json.loads(raw)
        for wrong in ({"look": {"outline": "bold lines", "n": 100}}, {"look": {"outline": "bold lines", "n": 1e2, "more": 1}}):
            with self.subTest(wrong=wrong), self.assertRaises(LearningError):
                learning._set_field(self.style_file, raw, wrong, ["look", "outline"], "thin lines")
            self.assertEqual(self.style_file.read_bytes(), raw)
        self.assertEqual(parsed["look"]["outline"], "bold lines")

    def test_a_file_nested_too_deeply_to_read_is_told_and_not_a_crash(self) -> None:
        self.write_style("[" * 200_000)
        with self.assertRaisesRegex(LearningError, "nested"):
            learning.propose(self.project, {"guess": "x", "taste": [self.taste]})
        self.style_file.write_text(json.dumps(self.original), encoding="utf-8")
        identifier = learning.propose(self.project, {"guess": "x", "taste": [self.taste]})["proposal"]
        self.write_style("[" * 200_000)
        told = learning.answer(self.project, identifier, {"taste": {"k1": {"decision": "accept"}}})
        self.assertEqual(told["taste"], {"k1": "stale"})
        self.assertEqual(len(told["problems"]), 1)


class Effect(Case):
    def rounds_of(self, defect: str, counts: "list[tuple[str, int, int]]") -> None:
        """Rounds with some images judged, a number of them rejected for the defect: (sent, judged, rejected)."""
        for number, (sent, judged, rejected) in enumerate(counts, 1):
            items = [reject(f"i-{number}-{n}") if n < rejected else like(f"i-{number}-{n}") for n in range(judged)]
            hypotheses = [hypothesis(defect, *[item["id"] for item in items if item["choice"] == "reject"])] if rejected else []
            self.vote(f"potions-{number:02d}", *items, sent=sent, hypotheses=hypotheses)

    def one(self) -> dict:
        told = learning.effect(self.project)
        self.assertEqual(len(told["rules"]), 1)
        return told["rules"][0]

    def test_a_rule_whose_defect_is_rejected_less_since_it_holds_is_helping(self) -> None:
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 3), ("2026-02-05T09:00:00Z", 4, 2), ("2026-02-11T09:00:00Z", 4, 1), ("2026-02-12T09:00:00Z", 4, 0)])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        one = self.one()
        self.assertEqual((one["rule"], one["defect"], one["scope"], one["active_since"], one["verdict"]), ("r-001", "two objects", FAMILY, "2026-02-10T00:00:00Z", "helping"))
        self.assertEqual(one["before"], {"rounds": ["potions-01", "potions-02"], "judged": 8, "rejected": 5, "share": 0.625})
        self.assertEqual(one["after"], {"rounds": ["potions-03", "potions-04"], "judged": 8, "rejected": 1, "share": 0.125})

    def test_a_share_that_did_not_go_down_is_not_helping(self) -> None:
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 2), ("2026-02-11T09:00:00Z", 4, 2), ("2026-02-12T09:00:00Z", 4, 3)])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        self.assertEqual(self.one()["verdict"], "not helping")

    def test_a_defect_that_was_never_rejected_says_nothing_about_the_rule(self) -> None:
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 0), ("2026-02-11T09:00:00Z", 4, 0), ("2026-02-12T09:00:00Z", 4, 0)])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        self.assertEqual(self.one()["verdict"], "never rejected")
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 0), ("2026-02-11T09:00:00Z", 4, 1), ("2026-02-12T09:00:00Z", 4, 0)])
        self.assertEqual(self.one()["verdict"], "not helping")

    def test_less_than_two_later_rounds_is_too_early(self) -> None:
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 4), ("2026-02-11T09:00:00Z", 4, 0)])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        self.assertEqual(self.one()["verdict"], "too early")

    def test_nothing_before_is_too_early_as_well(self) -> None:
        self.rounds_of("two objects", [("2026-02-11T09:00:00Z", 4, 4), ("2026-02-12T09:00:00Z", 4, 0), ("2026-02-13T09:00:00Z", 4, 0)])
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        one = self.one()
        self.assertEqual((one["verdict"], one["before"]["share"], one["before"]["rounds"]), ("too early", None, []))

    def test_only_rounds_that_judged_something_of_the_scope_count(self) -> None:
        self.rounds_of("two objects", [("2026-02-01T09:00:00Z", 4, 3)])
        self.vote("potions-90", {"id": "n-1", "type": "image", "subject": "n"}, sent="2026-02-12T09:00:00Z")
        self.vote("swords-01", reject("s-1"), family="swords", sent="2026-02-12T09:00:00Z", hypotheses=[hypothesis("two objects", "s-1")])
        self.vote("potions-91", like("l-1"), sent="2026-02-13T09:00:00Z")
        self.vote("potions-92", like("l-2"), sent="2026-02-14T09:00:00Z")
        self.set_rules(make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z"))
        one = self.one()
        self.assertEqual(one["after"], {"rounds": ["potions-91", "potions-92"], "judged": 2, "rejected": 0, "share": 0.0})
        self.assertEqual(one["verdict"], "helping")

    def test_the_scope_of_the_rule_is_respected(self) -> None:
        self.vote("potions-01", reject("a-1", style="icons-16"), reject("a-2", style="icons-32"), like("a-3", style="icons-16"), sent="2026-02-01T09:00:00Z", hypotheses=[hypothesis("two objects", "a-1", "a-2")])
        self.set_rules(make_rule("r-001", scope=STYLE, since="2026-02-10T00:00:00Z"))
        one = self.one()
        self.assertEqual((one["before"]["judged"], one["before"]["rejected"]), (1, 1))

    def test_only_active_rules_are_looked_at_and_no_rules_no_effects(self) -> None:
        self.set_rules(make_rule("r-001", state="proposed"), make_rule("r-002", state="retired"), make_rule("r-003", state="rejected"))
        self.assertEqual(learning.effect(self.project), {"rules": [], "problems": []})
        self.assertEqual(learning.effect(self.project.parent), {"rules": [], "problems": []})

    def test_the_time_of_activation_is_the_latest_time_it_became_active(self) -> None:
        made = make_rule("r-001", scope=FAMILY, since="2026-02-10T00:00:00Z")
        made["history"] += [{"at": "2026-02-15T00:00:00Z", "state": "retired"}, {"at": "2026-02-20T00:00:00Z", "state": "active"}]
        self.set_rules(made)
        self.assertEqual(self.one()["active_since"], "2026-02-20T00:00:00Z")

    def test_a_votes_file_that_is_not_sound_is_told(self) -> None:
        self.votes_path("x").parent.mkdir(parents=True, exist_ok=True)
        self.votes_path("bad-01").write_text("{", encoding="utf-8")
        self.set_rules(make_rule("r-001"))
        self.assertEqual([problem["file"] for problem in learning.effect(self.project)["problems"]], ["bad-01.json"])


class SubjectsWithoutApproval(Case):
    def round(self, number: int, *items: dict, kind: str = "choose") -> None:
        self.vote(f"potions-{number:02d}", *items, kind=kind)

    def test_a_subject_judged_in_the_last_three_rounds_with_nothing_approved_is_told(self) -> None:
        for number in (1, 2, 3):
            self.round(number, reject("a", subject="red potion"), like("b", subject="blue potion", approved=number == 2))
        told = learning.subjects_without_approval(self.project)
        self.assertEqual(told, {"limit": 3, "subjects": [{"family": "potions", "subject": "red potion", "rounds": ["potions-01", "potions-02", "potions-03"]}], "problems": []})

    def test_only_the_last_rounds_count_and_an_earlier_approval_does_not_help(self) -> None:
        self.round(1, like("a", subject="red potion", approved=True))
        for number in (2, 3, 4):
            self.round(number, reject("a", subject="red potion"))
        self.assertEqual(learning.subjects_without_approval(self.project)["subjects"][0]["rounds"], ["potions-02", "potions-03", "potions-04"])
        self.round(5, like("a", subject="red potion", approved=True))
        self.assertEqual(learning.subjects_without_approval(self.project)["subjects"], [])

    def test_fewer_rounds_than_the_limit_say_nothing(self) -> None:
        self.round(1, reject("a", subject="red potion"))
        self.round(2, reject("a", subject="red potion"))
        self.assertEqual(learning.subjects_without_approval(self.project)["subjects"], [])

    def test_the_limit_is_the_setting_of_the_project(self) -> None:
        self.config(rounds_without_approval=2)
        self.round(1, reject("a", subject="red potion"))
        self.round(2, reject("a", subject="red potion"))
        told = learning.subjects_without_approval(self.project)
        self.assertEqual((told["limit"], len(told["subjects"])), (2, 1))

    def test_a_round_that_did_not_judge_the_subject_or_is_of_another_kind_does_not_count(self) -> None:
        self.round(1, reject("a", subject="red potion"))
        self.round(2, {"id": "a", "type": "image", "subject": "red potion"})
        self.round(3, reject("a", subject="red potion"), kind="verdict")
        self.round(4, reject("a", subject="red potion"), kind="explore")
        self.assertEqual(learning.subjects_without_approval(self.project)["subjects"], [])
        self.round(5, reject("a", subject="red potion"))
        self.assertEqual(learning.subjects_without_approval(self.project)["subjects"][0]["rounds"], ["potions-01", "potions-03", "potions-05"])

    def test_a_subject_of_another_family_is_another_subject(self) -> None:
        for number in (1, 2, 3):
            self.round(number, reject("a", subject="red"))
        self.vote("swords-01", like("s", subject="red", approved=True), family="swords")
        self.assertEqual(len(learning.subjects_without_approval(self.project)["subjects"]), 1)

    def test_a_votes_file_that_is_not_sound_is_told(self) -> None:
        self.votes_path("x").parent.mkdir(parents=True, exist_ok=True)
        self.votes_path("bad-01").write_text("{", encoding="utf-8")
        self.assertEqual([problem["file"] for problem in learning.subjects_without_approval(self.project)["problems"]], ["bad-01.json"])


class History(Case):
    def test_everything_liked_and_rejected_by_family_and_subject_with_origins_and_notes(self) -> None:
        a1 = reject("a-1", subject="red potion", reasons=["shadow"])
        a1["origin"].update({"prompt": "a red potion", "seed": 7, "models": ["sdxl"], "run": ["python", "draw.py"]})
        self.vote("potions-01", a1, like("a-2", subject="red potion", approved=True), like("a-3", subject="blue potion"), note="Too dark.", hypotheses=[hypothesis("dark glass", "a-1")], sorted={"verdict": ["Dark."]})
        self.vote("swords-01", reject("s-1", subject="long sword"), {"id": "s-2", "type": "image", "subject": "long sword", "choice": "almost"}, family="swords")
        self.vote("potions-02", reject("b-1", subject="red potion"))
        told = learning.history(self.project)
        self.assertEqual([one["family"] for one in told["families"]], ["potions", "swords"])
        potions = {one["subject"]: one for one in told["families"][0]["subjects"]}
        self.assertEqual(sorted(potions), ["blue potion", "red potion"])
        red = potions["red potion"]
        self.assertEqual([(one["round"], one["item"]) for one in red["rejected"]], [("potions-01", "a-1"), ("potions-02", "b-1")])
        self.assertEqual(
            red["rejected"][0],
            {
                "round": "potions-01",
                "item": "a-1",
                "reasons": ["shadow"],
                "hypotheses": ["dark glass"],
                "origin": {"from": "folder", "file": "a-1.png", "prompt": "a red potion", "seed": 7, "models": ["sdxl"]},
                "thumbnail": str(self.project / "keepcool" / "votes" / "potions-01" / "a-1.png"),
            },
        )
        self.assertEqual(red["liked"], [{"round": "potions-01", "item": "a-2", "approved": True, "origin": {"from": "folder", "file": "a-2.png"}}])
        self.assertEqual(potions["blue potion"]["liked"][0]["approved"], False)
        self.assertEqual(potions["blue potion"]["rejected"], [])
        self.assertEqual([item["item"] for item in told["families"][1]["subjects"][0]["rejected"]], ["s-1"])
        self.assertEqual(told["families"][1]["subjects"][0]["liked"], [])
        self.assertEqual(told["notes"], [{"round": "potions-01", "family": "potions", "sent": "2026-02-01T09:00:00Z", "note": "Too dark.", "sorted": {"verdict": ["Dark."]}}])
        self.assertEqual(told["problems"], [])

    def test_nothing_is_a_rule_here(self) -> None:
        self.vote("potions-01", like("a-1"), like("a-2"), like("a-3"), like("a-4"))
        learning.history(self.project)
        self.assertFalse((self.project / "keepcool" / "rules.json").exists())
        self.assertEqual(learning.due(self.project)["defects"], [])

    def test_a_project_with_no_votes_and_a_file_that_is_not_sound(self) -> None:
        self.assertEqual(learning.history(self.project), {"families": [], "notes": [], "problems": []})
        self.votes_path("x").parent.mkdir(parents=True, exist_ok=True)
        self.votes_path("bad-01").write_text("[1]", encoding="utf-8")
        self.assertEqual([problem["file"] for problem in learning.history(self.project)["problems"]], ["bad-01.json"])


class Door(Case):
    def run_main(self, *arguments: str, stdin: str = "") -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = learning.main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def test_every_command_prints_json_for_claude_to_read(self) -> None:
        self.three_rejects()
        project = ["--project", str(self.project)]
        for arguments, key in (
            (["show", "--round", "potions-01", *project], "rejects"),
            (["defects", *project], "defects"),
            (["defects", "--family", "potions", "--style", "icons-16", "--defect", "two objects", *project], "defects"),
            (["due", *project], "defects"),
            (["effect", *project], "rules"),
            (["subjects", *project], "subjects"),
            (["history", *project], "families"),
        ):
            with self.subTest(arguments=arguments[0]):
                code, out, err = self.run_main(*arguments)
                self.assertEqual((code, err), (0, ""))
                self.assertIn(key, json.loads(out))

    def test_record_and_propose_read_their_document_from_a_file_or_from_the_input(self) -> None:
        self.three_rejects()
        project = ["--project", str(self.project)]
        document = self.project.parent / "record.json"
        document.write_text(json.dumps({"hypotheses": [{"defect": "x", "text": "y", "items": ["a-1"]}]}), encoding="utf-8")
        code, out, err = self.run_main("record", "--round", "potions-01", "--file", str(document), *project)
        self.assertEqual((code, err, json.loads(out)["hypotheses"]), (0, "", 1))
        code, out, err = self.run_main("record", "--round", "potions-01", "--file", "-", *project, stdin=json.dumps({"sorted": {"verdict": ["Dark."]}}))
        self.assertEqual((code, err), (0, ""))
        proposal = {"text": "t", "defect": "two objects", "origin": "rejects", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT], "evidence": [seen("potions-01", "a-1"), seen("potions-01", "a-2"), seen("potions-02", "b-1")]}
        code, out, err = self.run_main("propose", "--file", "-", *project, stdin=json.dumps(proposal))
        self.assertEqual((code, err, json.loads(out)["proposal"]), (0, "", "r-001"))
        # Accepting is for the page alone: no command takes the answers from a document.
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_main("answer", "--id", "r-001", "--file", "-", *project, stdin=json.dumps({"rule": {"decision": "accept"}}))
        self.assertEqual(rules.load(self.project)[0]["state"], "proposed")

    def test_an_active_rule_is_taken_out_of_use_with_a_reason(self) -> None:
        self.set_rules(make_rule("r-001", scope=FAMILY, state="active"), make_rule("r-002", defect="shadow", scope=FAMILY, state="proposed"))
        code, out, _ = self.run_main("retire", "--id", "r-001", "--why", "It did not help.", "--project", str(self.project))
        self.assertEqual((code, json.loads(out)["rule"]["state"]), (0, "retired"))
        self.assertEqual(rules.load(self.project)[0]["history"][-1]["why"], "It did not help.")
        code, out, err = self.run_main("retire", "--id", "r-002", "--why", "x", "--project", str(self.project))
        self.assertEqual((code, out, "r-002" in err), (1, "", True))

    def test_a_failure_is_one_clear_line_on_stderr_and_nothing_on_stdout(self) -> None:
        project = ["--project", str(self.project)]
        for arguments, stdin in (
            (["show", "--round", "potions-09", *project], ""),
            (["record", "--round", "potions-09", "--file", "-", *project], "{}"),
            (["record", "--round", "potions-09", "--file", "-", *project], "{not json"),
            (["record", "--round", "potions-09", "--file", str(self.project / "missing.json"), *project], ""),
            (["propose", "--file", "-", *project], "[1]"),
            (["retire", "--id", "r-001", "--why", "x", *project], ""),
            (["due", "--project", str(self.project / "nowhere" / "deeper" / "x\0y")], ""),
        ):
            with self.subTest(arguments=arguments[:2]):
                code, out, err = self.run_main(*arguments, stdin=stdin)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("keepcool: "), err)
                self.assertEqual(len(err.strip().splitlines()), 1)

    def test_a_command_that_is_not_there_or_arguments_that_are_missing_exit_with_2(self) -> None:
        for arguments in ([], ["dance"], ["show"], ["retire", "--id", "r-001"]):
            with self.subTest(arguments=arguments):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                    learning.main(arguments)
                self.assertEqual(caught.exception.code, 2)

    def test_the_door_of_the_plugin_knows_learn(self) -> None:
        self.three_rejects()
        done = subprocess.run([sys.executable, str(DOOR), "learn", "due", "--project", str(self.project)], capture_output=True, text=True, timeout=60, check=False, cwd=self.project.parent)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout)["defects"][0]["defect"], "two objects")
        listing = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, timeout=60, check=False, cwd=self.project.parent)
        self.assertIn("learn", listing.stderr)


if __name__ == "__main__":
    unittest.main()
