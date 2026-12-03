"""The page where a rule is decided: building it, opening it, what it takes, what is waiting, and collecting the answers."""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, pages, proposals, review, rounds, rules
from keepcool.proposals import ProposalError, ProposalServer

from .pictures_for_tests import GREEN, png, wav
from .proposals_for_tests import AFTER, BEFORE, CHECK, FAMILY, GUIDANCE, PROJECT, PROMPT, SENT, STYLE, garden, learning, propose
from .test_review import call

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
DOOR = PLUGIN / "kc.py"

ACCEPT = {"rule": {"decision": "accept"}}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.project = garden(self.root)
        self.document = propose(self.project)
        self.rounds = self.project / "keepcool" / "rounds"
        self.votes = self.project / "keepcool" / "votes"
        self.page_folder = self.project / "keepcool" / "proposals" / "r-002"

    def build(self, proposal_id: str = "r-002") -> "tuple[Path, list[str]]":
        return proposals.build(self.project, proposal_id, proposals.read(self.project, proposal_id), title="Proposed rule")

    def view(self) -> dict:
        return formats.read(self.page_folder / "data.json", "ruleview")

    def edit_round(self, name: str, change: Any) -> None:
        document = rounds.read(self.rounds / name)
        change(document)
        formats.write(self.rounds / name / "round.json", "round", document)

    def serve(self, proposal_id: str = "r-002") -> ProposalServer:
        """The page of a proposal served in this process, so that it can be asked and answered."""
        self.build(proposal_id)
        server = ProposalServer(proposal=proposals.read(self.project, proposal_id), proposal_id=proposal_id, project=self.project, title="Proposed rule", home=self.home)
        server.start()
        thread = threading.Thread(target=server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.stop)
        return server

    def submit(self, server: ProposalServer, answers: dict) -> "tuple[int, dict]":
        code = call(server.url)[1]["code"]
        return call(server.url, "POST", "api/submit", {"code": code, "answers": answers})

    def sent(self, answers: dict, proposal_id: str = "r-002") -> ProposalServer:
        server = self.serve(proposal_id)
        self.assertEqual(self.submit(server, answers)[0], 200)
        return server


class Reading(Case):
    def test_a_proposal_is_read_back_as_it_was_written(self) -> None:
        found = proposals.read(self.project, "r-002")
        self.assertEqual((found["rule"], found["scopes"], found["taste"][0]["id"], found["state"]), ("r-002", [FAMILY, PROJECT, STYLE], "g1", "waiting"))

    def test_what_is_not_the_id_of_a_proposal_is_refused(self) -> None:
        for name in ("../r-002", "r-2", "x-001", "r-002\n", "", "R-002", "r-002.json", "r-002/.."):
            with self.subTest(name=name), self.assertRaisesRegex(ProposalError, "not the id of a proposal"):
                proposals.read(self.project, name)

    def test_a_proposal_that_is_not_there_is_told(self) -> None:
        with self.assertRaisesRegex(ProposalError, "no proposal r-009"):
            proposals.read(self.project, "r-009")

    def test_a_proposal_of_taste_alone_is_sound(self) -> None:
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)
        found = proposals.read(self.project, "t-001")
        self.assertNotIn("rule", found)

    def test_a_proposal_that_is_not_written_as_it_should_is_refused_with_what_is_wrong(self) -> None:
        wrong = {
            "a scope of a place that is not": ({"scopes": [{"level": "galaxy"}]}, "scopes"),
            "an act that is not": ({"acts": [{"as": "dance"}]}, "acts"),
            "a rule without scopes": ({"scopes": []}, "at least one"),
            "a rule without ways to act": ({"acts": []}, "at least one"),
            "evidence twice": ({"evidence": [{"round": "plants-01", "item": "sway"}] * 2}, "twice"),
            "evidence without an item": ({"evidence": [{"round": "plants-01"}]}, "needs a"),
            "a contradiction without its text": ({"contradicts": [{"rule": "r-001"}]}, "text"),
            "taste without its after": ({"taste": [{"id": "g1", "file": "style.md", "field": "petals", "before": ""}]}, "after"),
            "taste with an id twice": ({"taste": [{"id": "g1", "file": "a", "field": "b", "before": "", "after": "c"}] * 2}, "twice"),
            "a rule that is not an id": ({"rule": "rule-2"}, "id of the proposal"),
            "nothing to decide": ({"id": "t-001", "rule": None, "taste": []}, "needs something"),
        }
        propose(self.project)
        path = self.project / "keepcool" / "proposals" / "r-002.json"
        sound = json.loads(path.read_text(encoding="utf-8"))
        for what, (changes, message) in wrong.items():
            with self.subTest(what):
                document = {name: value for name, value in {**sound, **changes}.items() if value is not None}
                path.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    proposals.read(self.project, "r-002")

    def test_a_file_that_is_not_a_proposal_at_all_is_refused_by_its_format(self) -> None:
        path = self.project / "keepcool" / "proposals" / "r-002.json"
        for what, fields, message in (("no guess", {"state": "waiting", "rule": "r-002"}, "guess"), ("a state that does not exist", {"guess": "x", "state": "maybe"}, "state"), ("an array", None, "object")):
            with self.subTest(what):
                path.write_text(json.dumps([1] if fields is None else {"format": "keepcool/proposal", "version": 1, **fields}), encoding="utf-8")
                with self.assertRaisesRegex(formats.FormatError, message):
                    proposals.read(self.project, "r-002")


class Building(Case):
    def test_the_view_has_what_the_page_shows(self) -> None:
        folder, notes = self.build()
        self.assertEqual((folder, notes), (self.page_folder, []))
        view = self.view()
        self.assertEqual((view["proposal"], view["project"], view["language"], view["guess"]), ("r-002", "garden", "en", self.document["guess"]))
        self.assertEqual(view["rule"], {"id": "r-002", "text": "Petals are never darker than the leaves."})
        self.assertEqual((view["scopes"], view["acts"]), ([FAMILY, PROJECT, STYLE], [PROMPT, GUIDANCE, CHECK]))
        self.assertEqual(view["taste"], [{"id": "g1", "file": "style.md", "field": "petals", "before": BEFORE, "after": AFTER}])
        self.assertEqual(view["contradicts"], [{"rule": "r-001", "why": self.document["contradicts"][0]["text"], "text": "Every flower stands on its own stem."}])
        self.assertNotIn(str(self.project), (self.page_folder / "data.json").read_text(encoding="utf-8"))

    def test_the_page_files_are_the_ones_of_this_page_and_the_shared_ones(self) -> None:
        self.build()
        self.assertEqual((self.page_folder / "index.html").read_bytes(), (proposals.RULE_ASSETS / "index.html").read_bytes())
        self.assertEqual((self.page_folder / "rule.js").read_bytes(), (proposals.RULE_ASSETS / "rule.js").read_bytes())
        for shared in ("kit.js", "sync.js", "big.js", "motion.js", "texts.js", "page.css"):
            self.assertEqual((self.page_folder / shared).read_bytes(), (pages.ASSETS / shared).read_bytes())

    def test_evidence_comes_from_the_round_with_its_frames_and_how_long_each_lasts(self) -> None:
        self.build()
        first, moving, other = self.view()["evidence"]
        self.assertEqual((first["kept"], first["file"], first["type"], first["name"]), ("round", "evidence/e1.png", "image", "red-flower"))
        self.assertEqual((self.page_folder / "evidence" / "e1.png").read_bytes(), (self.rounds / "plants-01" / "images" / "red-flower-1.png").read_bytes())
        self.assertEqual((moving["kept"], [frame["ms"] for frame in moving["frames"]]), ("round", [40, 40, 40]))
        self.assertNotIn("file", moving)
        for number, frame in enumerate(moving["frames"]):
            self.assertEqual((self.page_folder / frame["file"]).read_bytes(), (self.rounds / "plants-01" / "images" / "sway" / f"{number:03d}.png").read_bytes())
        self.assertEqual((other["round"], other["item"], other["kept"]), ("plants-02", "blue-flower-1", "round"))

    def test_a_sound_is_told_as_a_sound(self) -> None:
        (self.rounds / "plants-02" / "images" / "rustle.wav").write_bytes(wav())
        self.edit_round("plants-02", lambda document: document["items"][0].update(file="images/rustle.wav"))
        self.build()
        self.assertEqual(self.view()["evidence"][2]["type"], "audio")

    def test_without_the_round_the_thumbnail_kept_with_the_votes_is_used(self) -> None:
        shutil.rmtree(self.rounds / "plants-01")
        self.build()
        first, moving, other = self.view()["evidence"]
        self.assertEqual((first["kept"], first["file"], first["name"]), ("thumbnail", "evidence/e1.png", "red-flower"))
        self.assertEqual((self.page_folder / "evidence" / "e1.png").read_bytes(), (self.votes / "plants-01" / "red-flower-1.png").read_bytes())
        self.assertEqual((moving["kept"], moving["file"]), ("thumbnail", "evidence/e2.png"))
        self.assertEqual(other["kept"], "round")

    def test_without_the_round_and_the_thumbnail_only_the_name_is_left(self) -> None:
        shutil.rmtree(self.rounds / "plants-01")
        shutil.rmtree(self.votes / "plants-01")
        _, notes = self.build()
        first, moving, _ = self.view()["evidence"]
        self.assertEqual((first["kept"], first["name"], "file" in first, "frames" in first), ("none", "red-flower", False, False))
        self.assertEqual((moving["kept"], moving["name"]), ("none", "sway"))
        self.assertEqual(notes, [])  # a round that was cleaned away is not a fault

    def test_what_is_not_anywhere_has_the_name_of_its_item(self) -> None:
        propose(self.project, evidence=[{"round": "plants-07", "item": "lost-flower"}])
        self.build()
        self.assertEqual(self.view()["evidence"], [{"round": "plants-07", "item": "lost-flower", "name": "lost-flower", "kept": "none"}])

    def test_names_that_leave_their_folder_are_never_followed(self) -> None:
        secret = self.project / "secret.png"
        secret.write_bytes(png(GREEN, 3, 3))
        for name in ("../../../secret.png", "..\\..\\..\\secret.png", str(secret), "images/../../../../secret.png", "images/missing\0.png"):
            with self.subTest(file=name):
                self.edit_round("plants-02", lambda document, name=name: document["items"][0].update(file=name))
                _, notes = self.build()
                shown = self.view()["evidence"][2]
                self.assertEqual((shown["kept"], "file" in shown), ("none", False))
                if os.name == "nt" or "\\" not in name:  # elsewhere a backslash is a letter like the others, and that name is one of a file that is not there
                    self.assertTrue(any("plants-02/blue-flower-1" in note for note in notes), notes)
                self.assertEqual([path for path in (self.page_folder / "evidence").rglob("*") if path.is_file() and path.read_bytes() == secret.read_bytes()], [])

    def test_frames_that_leave_their_folder_or_have_no_sound_duration_are_left_out_and_told(self) -> None:
        secret = self.project / "secret.png"
        secret.write_bytes(png(GREEN, 3, 3))
        for what, change in (
            ("a frame outside", lambda frames: frames[1].update(file="../../../secret.png")),
            ("a duration of nothing", lambda frames: frames[0].update(ms=0)),
            ("a duration that is not a number", lambda frames: frames[0].update(ms="40")),
            ("a duration that is a boolean", lambda frames: frames[0].update(ms=True)),
            ("a duration of a day", lambda frames: frames[0].update(ms=86_400_000)),
            ("a frame that is not an object", lambda frames: frames.__setitem__(0, "000.png")),
        ):
            with self.subTest(what):
                self.edit_round("plants-01", lambda document, change=change: change(next(item for item in document["items"] if item["id"] == "sway")["frames"]))
                _, notes = self.build()
                moving = self.view()["evidence"][1]
                self.assertEqual((moving["kept"], "frames" in moving), ("thumbnail", False), what)  # the votes kept a small picture of it
                self.assertTrue(any("plants-01/sway" in note for note in notes), (what, notes))

    def test_a_thumbnail_that_leaves_the_votes_folder_is_never_followed(self) -> None:
        secret = self.project / "secret.png"
        secret.write_bytes(png(GREEN, 3, 3))
        shutil.rmtree(self.rounds / "plants-01")
        for name in ("../../secret.png", str(secret), "red-flower-1.png", "plants-01/../../../secret.png"):
            with self.subTest(thumbnail=name):
                document = formats.read(self.votes / "plants-01.json", "votes")
                next(item for item in document["items"] if item["id"] == "red-flower-1")["thumbnail"] = name
                formats.write(self.votes / "plants-01.json", "votes", document)
                _, notes = self.build()
                shown = self.view()["evidence"][0]
                self.assertEqual((shown["kept"], "file" in shown), ("none", False))
                self.assertEqual([path for path in (self.page_folder / "evidence").rglob("*") if path.is_file() and path.read_bytes() == secret.read_bytes()], [])
                self.assertEqual(bool(notes), name != "red-flower-1.png")  # a plain name in the wrong place is only not there

    def test_a_link_out_of_the_round_is_not_followed(self) -> None:
        secret = self.project / "secret.png"
        secret.write_bytes(png(GREEN, 3, 3))
        try:
            (self.rounds / "plants-02" / "images" / "link.png").symlink_to(secret)
        except OSError:
            self.skipTest("this system does not make links without a privilege")
        self.edit_round("plants-02", lambda document: document["items"][0].update(file="images/link.png"))
        _, notes = self.build()
        self.assertEqual(self.view()["evidence"][2]["kept"], "none")
        self.assertTrue(notes)

    def test_a_round_that_is_not_named_as_a_round_is_not_looked_for(self) -> None:
        for name in ("../plants-02", "plants-02/..", "Plants 02", "plants-02/"):
            with self.subTest(round=name):
                propose(self.project, evidence=[{"round": name, "item": "blue-flower-1"}])
                _, notes = self.build()
                self.assertEqual(self.view()["evidence"][0]["kept"], "none")
                self.assertTrue(any("not the name of a round" in note for note in notes), notes)

    def test_a_round_or_votes_that_cannot_be_read_are_told_and_nothing_fails(self) -> None:
        (self.rounds / "plants-02" / "round.json").write_text("{not json", encoding="utf-8")
        (self.votes / "plants-01.json").write_text("[1]", encoding="utf-8")
        shutil.rmtree(self.rounds / "plants-01")
        _, notes = self.build()
        self.assertEqual([one["kept"] for one in self.view()["evidence"]], ["none", "none", "none"])
        self.assertEqual(len(notes), 3)
        self.assertTrue(all(("cannot be read" in note or "not valid" in note or "expected" in note) for note in notes), notes)

    def test_building_again_leaves_nothing_of_the_earlier_evidence(self) -> None:
        self.build()
        (self.page_folder / "evidence" / "old.png").write_bytes(png())
        (self.page_folder / "evidence" / "e2" / "007.png").write_bytes(png())
        self.build()
        self.assertEqual(sorted(path.name for path in (self.page_folder / "evidence").rglob("*") if path.is_file()), ["000.png", "001.png", "002.png", "e1.png", "e3.png"])

    def test_a_contradiction_with_a_rule_that_is_not_there_says_only_why(self) -> None:
        propose(self.project, contradicts=[{"rule": "r-044", "text": "it says the opposite"}])
        self.build()
        self.assertEqual(self.view()["contradicts"], [{"rule": "r-044", "why": "it says the opposite"}])

    def test_the_language_and_the_reasons_of_the_project_are_used(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it", "reasons": ["bent stem"]}})
        self.build()
        self.assertEqual((self.view()["language"], self.view()["reasons"]), ("it", ["bent stem"]))
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"reasons": "bent stem"}})
        with self.assertRaisesRegex(ProposalError, "reasons"):
            self.build()

    def test_a_page_of_taste_alone_has_no_rule(self) -> None:
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)
        self.build("t-001")
        view = formats.read(self.project / "keepcool" / "proposals" / "t-001" / "data.json", "ruleview")
        self.assertEqual((view.get("rule"), view["evidence"], view["contradicts"], len(view["taste"])), (None, [], [], 1))


class Answers(Case):
    def problem(self, answers: Any, **changes: Any) -> "str | None":
        return proposals.answer_problem({**proposals.read(self.project, "r-002"), **changes}, answers)

    def test_what_the_page_offers_is_taken(self) -> None:
        for answers in (
            ACCEPT,
            {"rule": {"decision": "accept", "scope": PROJECT, "acts": GUIDANCE}},
            {"rule": {"decision": "accept", "scope": FAMILY, "acts": PROMPT, "not_evidence": []}},
            {"rule": {"decision": "change", "text": "Petals are pale.", "scope": STYLE}},
            {"rule": {"decision": "change", "text": "x" * 2000}},
            {"rule": {"decision": "other", "defect": "the stem is bent"}},
            {"rule": {"decision": "none"}},
            {"rule": {"decision": "none", "why": "it is a matter of taste", "not_evidence": []}},
            {"rule": {"decision": "accept", "not_evidence": [{"round": "plants-01", "item": "sway"}, {"round": "plants-02", "item": "blue-flower-1"}]}},
            {"taste": {"g1": {"decision": "accept"}}},
            {"taste": {"g1": {"decision": "change", "after": "Petals are pale."}}},
            {"taste": {"g1": {"decision": "change", "after": "x" * 20000}}},
            {"taste": {"g1": {"decision": "none"}}},
            {"rule": {"decision": "none"}, "taste": {"g1": {"decision": "accept"}}},
            {"rule": {"decision": "accept"}, "taste": {}},
        ):
            with self.subTest(answers=str(answers)[:60]):
                self.assertIsNone(self.problem(answers))

    def test_what_the_page_does_not_offer_is_refused(self) -> None:
        seen = {"round": "plants-01", "item": "sway"}
        wrong = {
            "answers that are not an object": ([ACCEPT], "must be an object"),
            "something else than rule and taste": ({**ACCEPT, "note": "x"}, "nothing called 'note'"),
            "nothing decided": ({}, "Nothing is decided"),
            "nothing decided, with an empty taste": ({"taste": {}}, "Nothing is decided"),
            "the rule as a word": ({"rule": "accept"}, "must be an object"),
            "no decision about the rule": ({"rule": {}}, "must be one of"),
            "an unknown decision": ({"rule": {"decision": "maybe"}}, "must be one of"),
            "a decision that is not a text": ({"rule": {"decision": ["accept"]}}, "must be one of"),
            "a decision that is none of the values": ({"rule": {"decision": None}}, "must be one of"),
            "a change without its text": ({"rule": {"decision": "change"}}, "write its new text"),
            "a change with a text of spaces": ({"rule": {"decision": "change", "text": "  \n"}}, "write its new text"),
            "a change with a text that is not a text": ({"rule": {"decision": "change", "text": 5}}, "write its new text"),
            "a change with too long a text": ({"rule": {"decision": "change", "text": "x" * 2001}}, "at most 2000"),
            "a text with an accept": ({"rule": {"decision": "accept", "text": "x"}}, "no 'text'"),
            "a scope that is not offered": ({"rule": {"decision": "accept", "scope": {"level": "family", "name": "trees"}}}, "did not offer that scope"),
            "a scope that is not an object": ({"rule": {"decision": "accept", "scope": "project"}}, "did not offer that scope"),
            "a scope with a list": ({"rule": {"decision": "accept", "scope": [PROJECT]}}, "did not offer that scope"),
            "acts that are not offered": ({"rule": {"decision": "accept", "acts": {"as": "check", "command": "other"}}}, "did not offer that acts"),
            "acts of the wrong way": ({"rule": {"decision": "change", "text": "x", "acts": {"as": "guidance", "extra": 1}}}, "did not offer that acts"),
            "a scope with another place": ({"rule": {"decision": "other", "defect": "x", "scope": PROJECT}}, "no 'scope'"),
            "acts with no rule": ({"rule": {"decision": "none", "acts": GUIDANCE}}, "no 'acts'"),
            "another defect without saying which": ({"rule": {"decision": "other"}}, "say which"),
            "another defect that is blank": ({"rule": {"decision": "other", "defect": " "}}, "say which"),
            "another defect that is too long": ({"rule": {"decision": "other", "defect": "x" * 2001}}, "say which"),
            "a defect with an accept": ({"rule": {"decision": "accept", "defect": "x"}}, "no 'defect'"),
            "a reason with an accept": ({"rule": {"decision": "accept", "why": "x"}}, "no 'why'"),
            "a reason that is not a text": ({"rule": {"decision": "none", "why": 3}}, "reason must be a text"),
            "a reason that is too long": ({"rule": {"decision": "none", "why": "x" * 2001}}, "reason must be a text"),
            "evidence that was not shown": ({"rule": {"decision": "accept", "not_evidence": [{"round": "plants-01", "item": "green-flower-1"}]}}, "did not show"),
            "evidence from a round that was not shown": ({"rule": {"decision": "accept", "not_evidence": [{"round": "plants-09", "item": "sway"}]}}, "did not show"),
            "evidence twice": ({"rule": {"decision": "accept", "not_evidence": [seen, dict(seen)]}}, "twice"),
            "evidence that is not a list": ({"rule": {"decision": "accept", "not_evidence": seen}}, "must be a list"),
            "evidence that is not a pair": ({"rule": {"decision": "accept", "not_evidence": [{"round": "plants-01"}]}}, "a round and an item"),
            "evidence with more than a pair": ({"rule": {"decision": "accept", "not_evidence": [{**seen, "why": "x"}]}}, "a round and an item"),
            "evidence that is a text": ({"rule": {"decision": "accept", "not_evidence": ["plants-01/sway"]}}, "a round and an item"),
            "evidence that is not made of texts": ({"rule": {"decision": "accept", "not_evidence": [{"round": 1, "item": 2}]}}, "a round and an item"),
            "taste that is not an object": ({"taste": ["g1"]}, "must be an object"),
            "a direction of taste that was not shown": ({"taste": {"g2": {"decision": "accept"}}}, "no direction of taste 'g2'"),
            "a decision about taste that is not one": ({"taste": {"g1": {"decision": "approve"}}}, "must be one of"),
            "a decision about taste as a word": ({"taste": {"g1": "accept"}}, "must be one of"),
            "taste with something else": ({"taste": {"g1": {"decision": "accept", "note": "x"}}}, "nothing called 'note'"),
            "a change of taste without its text": ({"taste": {"g1": {"decision": "change"}}}, "new text"),
            "a change of taste with a blank text": ({"taste": {"g1": {"decision": "change", "after": "\n"}}}, "new text"),
            "a change of taste with too long a text": ({"taste": {"g1": {"decision": "change", "after": "x" * 20001}}}, "new text"),
            "a new text that is not a change": ({"taste": {"g1": {"decision": "accept", "after": "x"}}}, "Only a change"),
            "a new text with a no": ({"taste": {"g1": {"decision": "none", "after": "x"}}}, "Only a change"),
        }
        for what, (answers, message) in wrong.items():
            with self.subTest(what):
                self.assertRegex(self.problem(answers) or "", message)

    def test_a_proposal_of_taste_alone_takes_no_answer_about_a_rule(self) -> None:
        taste_only = {"guess": "x", "state": "waiting", "taste": [{"id": "g1", "file": "style.md", "field": "petals", "before": "", "after": "a"}]}
        self.assertRegex(proposals.answer_problem(taste_only, ACCEPT) or "", "no rule to decide")
        self.assertIsNone(proposals.answer_problem(taste_only, {"taste": {"g1": {"decision": "accept"}}}))
        self.assertRegex(proposals.answer_problem(taste_only, {}) or "", "Nothing is decided")

    def test_the_server_refuses_what_the_page_does_not_offer_and_writes_nothing(self) -> None:
        server = self.serve()
        status, body = self.submit(server, {"rule": {"decision": "accept", "scope": {"level": "project", "name": "x"}}})
        self.assertEqual(status, 400)
        self.assertIn("did not offer that scope", body["error"])
        self.assertFalse((self.page_folder / "answers.json").exists())
        self.assertEqual(call(server.url)[1]["state"], "open")
        self.assertEqual(self.submit(server, {})[0], 400)
        self.assertEqual(self.submit(server, {"taste": {"g9": {"decision": "none"}}})[0], 400)

    def test_the_server_takes_the_rule_undecided_when_taste_is_decided_and_the_other_way_round(self) -> None:
        for answers in ({"taste": {"g1": {"decision": "accept"}}}, ACCEPT):
            with self.subTest(answers=answers):
                if (self.page_folder / "answers.json").exists():
                    (self.page_folder / "answers.json").unlink()
                server = self.serve()
                self.assertEqual(self.submit(server, answers)[0], 200)
                self.assertEqual(formats.read(self.page_folder / "answers.json", "answers")["answers"], answers)
                server.stop()

    def test_the_answers_that_were_sent_are_told_to_whoever_comes_later(self) -> None:
        server = self.serve()
        code = call(server.url)[1]["code"]
        said = {"rule": {"decision": "none", "why": "not now"}}
        self.assertEqual(call(server.url, "POST", "api/submit", {"code": code, "answers": said})[0], 200)
        status, body = call(server.url, "POST", "api/submit", {"code": code, "answers": ACCEPT})
        self.assertEqual((status, body["state"], body["answers"]), (409, "sent", said))
        self.assertEqual(call(server.url)[1]["answers"], said)


class Served(Case):
    """The page opened as a process of its own, as the command does."""

    def setUp(self) -> None:
        super().setUp()
        self.processes: "list[subprocess.Popen[bytes]]" = []
        self.urls: "list[str]" = []
        self.addCleanup(self.end_servers)

    def end_servers(self) -> None:
        for url in self.urls:
            with contextlib.suppress(OSError, ValueError, KeyError):
                state = call(url)[1]
                if state["state"] == "open":
                    call(url, "POST", "api/cancel", {"code": state["code"]})
        for process in self.processes:
            process.returncode = None  # open_page let go of it on purpose; here it is awaited
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(20)

    def open(self, proposal_id: str = "r-002", **options: Any) -> dict:
        real = subprocess.Popen

        def noting(*arguments: Any, **keywords: Any) -> "subprocess.Popen[bytes]":
            process = real(*arguments, **keywords)
            self.processes.append(process)
            return process

        settings: dict = dict(home=self.home, linger_s=0)
        settings.update(options)
        with mock.patch.object(subprocess, "Popen", noting):
            opened = proposals.open_page(self.project, proposal_id, **settings)
        self.urls.append(opened["url"])
        return opened

    def page(self, name: str, state: str, **more: Any) -> Path:
        document = {"id": name, "title": f"title of {name}", "kind": "rule", "url": "http://127.0.0.1:9/", "state": state, "project": str(self.project), "answers": str(self.page_folder / "answers.json"), "created": SENT, "updated": SENT}
        document.update(more)
        path = self.home / "pages" / f"{name}.json"
        formats.write(path, "page", document)
        return path


class Opening(Served):
    def test_the_page_is_served_by_a_process_of_its_own(self) -> None:
        opened = self.open()
        self.assertEqual(set(opened), {"url", "id", "page_file"})
        state = call(opened["url"])[1]
        self.assertEqual((state["page"], state["state"], state["kind"], state["title"]), (opened["id"], "open", "rule", "Proposed rule r-002"))
        self.assertEqual(formats.read(opened["page_file"], "page")["kind"], "rule")
        self.assertEqual(self.view()["proposal"], "r-002")
        self.assertEqual(len(list((self.home / "logs").glob("r-002-*.log"))), 1)
        self.processes[0].returncode = None
        self.assertIsNone(self.processes[0].poll())  # it goes on after open_page has returned

    def test_the_title_and_the_lead_go_into_the_page(self) -> None:
        opened = self.open(title="Petals", lead="Decide about the petals.")
        self.assertEqual(call(opened["url"])[1]["title"], "Petals")
        self.assertEqual((self.view()["title"], self.view()["lead"]), ("Petals", "Decide about the petals."))

    def test_a_proposal_of_taste_alone_is_titled_as_such(self) -> None:
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)
        self.assertEqual(call(self.open("t-001")["url"])[1]["title"], "Direction of taste t-001")

    def test_a_page_that_is_alive_is_given_back_and_nothing_starts(self) -> None:
        first = self.open()
        self.assertEqual(self.open(), first)
        self.assertEqual(len(self.processes), 1)

    def test_a_page_whose_server_is_gone_is_opened_again_from_its_draft(self) -> None:
        old = self.page("p-old", "open")
        draft = {"rule": {"decision": "accept"}, "scope": 1}
        formats.write(self.home / "drafts" / "p-old.json", "draft", {"page": "p-old", "revision": 3, "saved": SENT, "draft": draft})
        opened = self.open()
        self.assertNotEqual(opened["id"], "p-old")
        self.assertEqual(call(opened["url"])[1]["draft"], draft)
        self.assertEqual(formats.read(old, "page")["state"], "cancelled")
        kept = formats.read(self.home / "drafts" / f"{opened['id']}.json", "draft")
        self.assertEqual((kept["page"], kept["draft"]), (opened["id"], draft))

    def test_the_page_of_a_round_with_the_same_name_is_not_taken_for_this_one(self) -> None:
        other = self.page("p-round", "open", kind="choose")
        self.open()
        self.assertEqual(formats.read(other, "page")["state"], "open")

    def test_what_was_left_out_of_the_page_is_told(self) -> None:
        (self.rounds / "plants-02" / "round.json").write_text("{not json", encoding="utf-8")
        opened = self.open()
        self.assertEqual(len(opened["notes"]), 1)
        self.assertIn("plants-02/blue-flower-1", opened["notes"][0])

    def test_the_server_that_runs_is_the_one_that_checks_the_answers(self) -> None:
        opened = self.open()
        state = call(opened["url"])[1]
        refused = call(opened["url"], "POST", "api/submit", {"code": state["code"], "answers": {"rule": {"decision": "accept", "acts": {"as": "dance"}}}})
        self.assertEqual(refused[0], 400)
        accepted = call(opened["url"], "POST", "api/submit", {"code": state["code"], "answers": ACCEPT})
        self.assertEqual(accepted[0], 200)

    def test_a_proposal_that_is_not_waiting_is_refused(self) -> None:
        propose(self.project, state="answered")
        with self.assertRaisesRegex(ProposalError, "not waiting for an answer: it is answered"):
            self.open()
        self.assertEqual(self.processes, [])

    def test_a_proposal_that_is_not_there_is_refused(self) -> None:
        for name in ("r-009", "../r-002"):
            with self.subTest(name=name), self.assertRaises(ProposalError):
                self.open(name)
        self.assertEqual(self.processes, [])

    def test_a_rule_that_is_not_proposed_is_refused(self) -> None:
        rules.decide(self.project, "r-002", "active")
        with self.assertRaisesRegex(ProposalError, "is active, not proposed"):
            self.open()
        self.assertFalse(self.page_folder.exists())

    def test_a_rule_that_is_not_in_the_rules_is_refused(self) -> None:
        rules.save(self.project, [rule for rule in rules.load(self.project) if rule["id"] != "r-002"])
        with self.assertRaisesRegex(ProposalError, "not in rules.json"):
            self.open()

    def test_a_proposal_whose_answers_are_there_is_refused_and_says_what_to_do(self) -> None:
        self.page_folder.mkdir(parents=True)
        formats.write(self.page_folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": ACCEPT})
        with self.assertRaisesRegex(ProposalError, "collect them \\(python kc.py proposal collect r-002\\)"):
            self.open()
        self.assertEqual(self.processes, [])

    def test_a_server_that_ends_at_once_is_told_with_what_it_wrote(self) -> None:
        with mock.patch.object(review, "_launch", side_effect=review.ReviewError("the page server did not open the page")), self.assertRaisesRegex(ValueError, "did not open"):
            proposals.open_page(self.project, "r-002", home=self.home)

    def test_a_draft_that_cannot_be_read_stops_the_server_with_a_line_that_says_so(self) -> None:
        broken = self.root / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-m", "keepcool.proposals", "serve", "r-002", "--title", "t", "--project", str(self.project), "--home", str(self.home), "--draft-from", str(broken)],
            capture_output=True, text=True, cwd=PLUGIN, timeout=60, check=False,
        )
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("the draft to start from cannot be read", done.stderr)


class Command(Case):
    def run_door(self, *arguments: str) -> "subprocess.CompletedProcess[str]":
        environment = {**os.environ, "HOME": str(self.root), "USERPROFILE": str(self.root)}
        return subprocess.run([sys.executable, str(DOOR), "proposal", *arguments, "--project", str(self.project), "--home", str(self.home)], capture_output=True, text=True, env=environment, timeout=60, check=False)

    def test_the_door_lists_the_command(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, check=False)
        self.assertIn("proposal", done.stderr)

    def test_nothing_waiting_is_an_empty_list(self) -> None:
        done = self.run_door("waiting")
        self.assertEqual((done.returncode, json.loads(done.stdout)), (0, []))

    def test_what_cannot_be_done_is_one_line_that_says_why(self) -> None:
        for arguments in (("open", "r-009"), ("collect", "r-002"), ("open", "nonsense")):
            with self.subTest(arguments=arguments):
                done = self.run_door(*arguments)
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                self.assertTrue(done.stderr.startswith("keepcool: "), done.stderr)
                self.assertEqual(len(done.stderr.strip().splitlines()), 1)

    def test_an_id_is_needed(self) -> None:
        self.assertEqual(self.run_door("open").returncode, 2)


class Collecting(Case):
    def test_the_answers_are_checked_handed_to_learning_and_told(self) -> None:
        calls = learning(self)
        answers = {"rule": {"decision": "change", "text": "Petals are pale.", "scope": PROJECT, "acts": GUIDANCE, "not_evidence": [{"round": "plants-01", "item": "sway"}]}, "taste": {"g1": {"decision": "change", "after": "Stems are green."}}}
        self.sent(answers)
        told = proposals.collect(self.project, "r-002", self.home)
        self.assertEqual(calls, [(self.project, "r-002", answers)])
        self.assertEqual((told["proposal"], told["applied"], told["result"]), ("r-002", True, {"applied": True}))
        self.assertEqual(told["rule"], {"id": "r-002", **answers["rule"]})
        self.assertEqual(told["taste"], [{"id": "g1", "file": "style.md", "field": "petals", "decision": "change", "after": "Stems are green."}])
        self.assertEqual(told["not_decided"], {"rule": False, "taste": []})
        json.dumps(told)
        self.assertEqual(self.page_states(), ["collected"])
        self.assertEqual(proposals.waiting(self.project, self.home), [])

    def test_what_was_left_undecided_is_told(self) -> None:
        calls = learning(self)
        self.sent({"taste": {"g1": {"decision": "none"}}})
        told = proposals.collect(self.project, "r-002", self.home)
        self.assertNotIn("rule", told)
        self.assertEqual((told["not_decided"], calls[0][2]), ({"rule": True, "taste": []}, {"taste": {"g1": {"decision": "none"}}}))
        propose(self.project, "t-002", rule=None, scopes=None, acts=None, evidence=None, contradicts=None, taste=[{"id": "a", "file": "f", "field": "x", "before": "", "after": "1"}, {"id": "b", "file": "f", "field": "y", "before": "", "after": "2"}])
        self.sent({"taste": {"a": {"decision": "accept"}}}, "t-002")
        self.assertEqual(proposals.collect(self.project, "t-002", self.home)["not_decided"], {"rule": False, "taste": ["b"]})

    def test_a_decided_rule_always_says_which_evidence_was_not_relevant(self) -> None:
        calls = learning(self)
        self.sent(ACCEPT)
        told = proposals.collect(self.project, "r-002", self.home)
        self.assertEqual(calls[0][2], {"rule": {"decision": "accept", "not_evidence": []}})
        self.assertEqual(told["rule"]["not_evidence"], [])

    def test_collecting_a_proposal_of_taste_alone(self) -> None:
        calls = learning(self)
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)
        self.sent({"taste": {"g1": {"decision": "accept"}}}, "t-001")
        told = proposals.collect(self.project, "t-001", self.home)
        self.assertEqual((calls[0][1], calls[0][2], "rule" in told), ("t-001", {"taste": {"g1": {"decision": "accept"}}}, False))

    def test_collecting_twice_is_refused_and_applies_nothing_twice(self) -> None:
        calls = learning(self)
        self.sent(ACCEPT)
        proposals.collect(self.project, "r-002", self.home)
        with self.assertRaisesRegex(ProposalError, "collected already: nothing was changed"):
            proposals.collect(self.project, "r-002", self.home)
        self.assertEqual(len(calls), 1)

    def test_a_page_that_is_still_open_or_closed_without_answers_has_nothing_to_collect(self) -> None:
        calls = learning(self)
        server = self.serve()
        with self.assertRaisesRegex(ProposalError, "still open"):
            proposals.collect(self.project, "r-002", self.home)
        call(server.url, "POST", "api/cancel", {"code": call(server.url)[1]["code"]})
        with self.assertRaisesRegex(ProposalError, "ended as cancelled"):
            proposals.collect(self.project, "r-002", self.home)
        propose(self.project, "t-005", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)
        with self.assertRaisesRegex(ProposalError, "no page of t-005 was sent"):
            proposals.collect(self.project, "t-005", self.home)
        self.assertEqual(calls, [])

    def test_answers_that_are_not_what_the_page_offers_are_not_applied(self) -> None:
        calls = learning(self)
        self.sent(ACCEPT)
        formats.write(self.page_folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"rule": {"decision": "accept", "scope": {"level": "project", "name": "sneaky"}}}})
        with self.assertRaisesRegex(ProposalError, "nothing was applied: This page did not offer that scope"):
            proposals.collect(self.project, "r-002", self.home)
        self.assertEqual((calls, self.page_states()), ([], ["sent"]))
        self.assertEqual(len(proposals.waiting(self.project, self.home)), 1)

    def test_learning_that_refuses_leaves_the_page_waiting_to_be_collected(self) -> None:
        learning(self)
        proposals.learning.answer = mock.Mock(side_effect=ValueError("the rule is not proposed any more"))  # type: ignore[attr-defined]
        self.sent(ACCEPT)
        with self.assertRaisesRegex(ValueError, "not proposed any more"):
            proposals.collect(self.project, "r-002", self.home)
        self.assertEqual(self.page_states(), ["sent"])
        self.assertEqual(len(proposals.waiting(self.project, self.home)), 1)

    def test_a_proposal_whose_answers_were_applied_already_only_closes_its_page(self) -> None:
        calls = learning(self)
        self.sent(ACCEPT)
        propose(self.project, state="answered")  # learning did its part, and what marks the page failed
        told = proposals.collect(self.project, "r-002", self.home)
        self.assertEqual((told["applied"], calls, self.page_states()), (False, [], ["collected"]))

    def test_two_collectors_do_the_work_once(self) -> None:
        calls = learning(self)
        self.sent(ACCEPT)
        results: "list[Any]" = []

        def one() -> None:
            try:
                results.append(proposals.collect(self.project, "r-002", self.home))
            except ProposalError as error:
                results.append(error)

        threads = [threading.Thread(target=one) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual((len(calls), sorted(type(result).__name__ for result in results)), (1, ["ProposalError", "dict"]))

    def page_states(self) -> "list[str]":
        return [formats.read(path, "page")["state"] for path in sorted((self.home / "pages").glob("*.json"))]


class Waiting(Served):
    def test_only_the_answered_and_not_collected_pages_of_proposals_of_this_project_are_listed(self) -> None:
        self.page("p-sent", "sent")
        for number, state in enumerate(("open", "collected", "cancelled", "expired")):
            self.page(f"p-{number}", state)
        self.page("p-round", "sent", kind="choose", answers=str(self.rounds / "plants-02" / "answers.json"))
        other = self.root / "other"
        (other / "keepcool").mkdir(parents=True)
        self.page("p-theirs", "sent", project=str(other), answers=str(other / "keepcool" / "proposals" / "r-044" / "answers.json"))
        found = proposals.waiting(self.project, self.home)
        self.assertEqual([(one["proposal"], one["title"], one["answers"]) for one in found], [("r-002", "title of p-sent", str(self.page_folder / "answers.json"))])

    def test_the_review_of_rounds_leaves_the_page_of_a_proposal_alone(self) -> None:
        path = self.page("p-sent", "sent")
        self.assertEqual(review.waiting(self.project, self.home), [])
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})
        self.assertEqual(formats.read(path, "page")["state"], "sent")

    def test_the_command_lists_what_is_waiting(self) -> None:
        self.page("p-sent", "sent")
        done = subprocess.run([sys.executable, str(DOOR), "proposal", "waiting", "--project", str(self.project), "--home", str(self.home)], capture_output=True, text=True, check=False)
        self.assertEqual([one["proposal"] for one in json.loads(done.stdout)], ["r-002"])


if __name__ == "__main__":
    unittest.main()
