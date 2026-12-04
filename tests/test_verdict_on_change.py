"""The verdict on the changed combination: one answer for a round that holds pictures drawn again next to approved ones, recorded per combination and remembered."""

import threading
import unittest
from pathlib import Path
from typing import Any

from unittest import mock

from keepcool import beforeafter, formats, generate, pages, review, rounds, server, votes
from keepcool.pageserver import PageServer
from keepcool.votes import VotesError

from .pictures_for_tests import GREEN, RED, png
from .test_beforeafter import Case, sha
from .test_pages import Case as PageCase

SENT = "2026-03-01T10:00:00Z"


def combination(model: bytes = b"alpha, the second", workflow: str = "w" * 64, **more: Any) -> dict:
    return {"models": {"alpha.safetensors": sha(model)}, "workflow": workflow, **more}


class Recorded(Case):
    """What the collecting of the answers writes down in keepcool/combinations.json."""

    def drawn_again(self) -> dict:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        return result

    def answered(self, result: dict, items: "list[dict] | None" = None, **more: object) -> dict:
        """The page of the round sent, as the server leaves it, and its answers collected; what collecting says."""
        folder = self.folder_of(result["round"])
        document = rounds.read(folder)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": items or [], **more}})
        formats.write(self.home / "pages" / "p-1.json", "page", {"id": "p-1", "title": "Potions", "kind": document["kind"], "url": "http://127.0.0.1:9/", "state": "sent", "project": str(self.project), "answers": str(folder / "answers.json"), "updated": SENT})
        done = review.collect(self.project, self.home)
        self.assertEqual(done["problems"], [], done)
        return done["collected"][0]

    def decisions(self) -> "list[dict]":
        path = self.project / "keepcool" / "combinations.json"
        return formats.read(path, "combinations")["decisions"] if path.is_file() else []

    def test_a_kept_answer_is_recorded_for_the_combination_that_drew_the_pictures(self) -> None:
        result = self.drawn_again()
        told = self.answered(result, change="kept")
        origin = next(item for item in self.round(result["round"])["items"] if item["id"] == "blue-potion-2")["origin"]
        self.assertEqual(self.decisions(), [{"family": "potions", "combination": {"models": {"alpha.safetensors": sha(b"alpha, the second")}, "workflow": origin["workflow"]["sha256"], "comfyui": "0.4.2"}, "decision": "kept", "decided": SENT, "round": result["round"]}])
        self.assertEqual(told["change"], {"answer": "kept", "recorded": 1, "approved": 0, "of": 2})

    def test_a_rejected_answer_is_recorded_as_rejected(self) -> None:
        result = self.drawn_again()
        self.answered(result, change="rejected")
        self.assertEqual([each["decision"] for each in self.decisions()], ["rejected"])

    def test_a_round_with_no_answer_to_the_question_records_nothing(self) -> None:
        result = self.drawn_again()
        told = self.answered(result)
        self.assertEqual(told["change"], {"answer": None, "recorded": 0, "approved": 0, "of": 2, "decided": None})
        self.assertFalse((self.project / "keepcool" / "combinations.json").exists())

    def test_the_combinations_file_that_cannot_be_read_leaves_the_page_to_collect_and_the_next_try_records(self) -> None:
        result = self.drawn_again()
        path = self.project / "keepcool" / "combinations.json"
        path.write_text("{not json", encoding="utf-8")
        folder = self.folder_of(result["round"])
        document = rounds.read(folder)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": [], "change": "kept"}})
        formats.write(self.home / "pages" / "p-1.json", "page", {"id": "p-1", "title": "Potions", "kind": document["kind"], "url": "http://127.0.0.1:9/", "state": "sent", "project": str(self.project), "answers": str(folder / "answers.json"), "updated": SENT})
        first = review.collect(self.project, self.home)
        self.assertEqual((first["collected"], len(first["problems"])), ([], 1))
        self.assertEqual(len(review.waiting(self.project, self.home)), 1)
        path.unlink()
        second = review.collect(self.project, self.home)
        self.assertEqual(second["problems"], [])
        self.assertEqual([each["decision"] for each in self.decisions()], ["kept"])

    def test_the_redrawn_pictures_that_were_approved_are_counted_so_that_a_contradiction_can_be_told(self) -> None:
        result = self.drawn_again()
        told = self.answered(result, change="rejected", items=[{"id": "blue-potion-2", "choice": "like", "approved": True}])
        self.assertEqual((told["change"]["answer"], told["change"]["approved"], told["change"]["of"]), ("rejected", 1, 2))

    def test_a_round_made_from_one_that_was_decided_says_what_was_decided_and_asks_nothing(self) -> None:
        first = self.drawn_again()
        self.answered(first, change="rejected")
        voted = formats.read(self.project / "keepcool" / "votes" / f"{first['round']}.json", "votes")
        self.assertEqual(beforeafter.decided_for_items(self.project, "potions", voted["items"]), {"decision": "rejected", "decided": SENT, "round": first["round"]})
        folder = pages.build(self.project, self.folder_of(first["round"]), title="Potions")  # as the page of the redo round is built, from the same items
        self.assertEqual(formats.read(folder / "data.json", "view")["decided"]["decision"], "rejected")

    def test_a_round_whose_combination_was_not_decided_is_asked(self) -> None:
        result = self.drawn_again()
        folder = pages.build(self.project, self.folder_of(result["round"]), title="Potions")
        self.assertNotIn("decided", formats.read(folder / "data.json", "view"))
        voted_items = rounds.read(self.folder_of(result["round"]))["items"]
        self.assertIsNone(beforeafter.decided_for_items(self.project, "potions", voted_items))

    def test_a_round_that_asked_nothing_says_nothing_of_a_change(self) -> None:
        self.approved_set()
        made = self.plan()
        result = self.run_it(made)
        self.assertNotIn("change", self.answered(result))

    def test_an_answer_about_a_change_in_a_round_that_has_none_is_refused(self) -> None:
        self.approved_set()
        made = self.plan()
        result = self.run_it(made)
        folder = self.folder_of(result["round"])
        document = rounds.read(folder)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": [], "change": "kept"}})
        with self.assertRaisesRegex(VotesError, "this round has none"):
            votes.write(self.project, folder)
        self.assertFalse((self.project / "keepcool" / "combinations.json").exists())

    def test_only_kept_and_rejected_are_answers(self) -> None:
        result = self.drawn_again()
        folder = self.folder_of(result["round"])
        document = rounds.read(folder)
        for wrong in ("maybe", True, None, ""):
            with self.subTest(wrong):
                formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": [], "change": wrong}})
                with self.assertRaisesRegex(VotesError, "kept"):
                    votes.write(self.project, folder)
                (folder / "answers.json").unlink()

    def test_collecting_the_same_answers_again_records_nothing_more(self) -> None:
        result = self.drawn_again()
        self.answered(result, change="kept")
        voted = formats.read(self.project / "keepcool" / "votes" / f"{result['round']}.json", "votes")
        self.assertEqual(beforeafter.record(self.project, voted, "kept", SENT), [])
        self.assertEqual(len(self.decisions()), 1)

    def test_it_is_recorded_from_the_votes_when_the_round_has_been_cleaned_away(self) -> None:
        result = self.drawn_again()
        folder = self.folder_of(result["round"])
        document = rounds.read(folder)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": [], "change": "kept"}})
        votes.write(self.project, folder)
        import shutil

        shutil.rmtree(folder)
        voted = formats.read(self.project / "keepcool" / "votes" / f"{result['round']}.json", "votes")
        self.assertEqual(len(beforeafter.record(self.project, voted, "kept", SENT)), 1)

    def test_two_combinations_in_one_round_are_each_recorded(self) -> None:
        origin = {"models": ["alpha.safetensors"], "fingerprints": {"alpha.safetensors": "a" * 64}, "workflow": {"name": "fake", "sha256": "1" * 64}, "comfyui": "0.4.2", "compare": {"entry": "potions/x"}}
        other = {**origin, "fingerprints": {"alpha.safetensors": "b" * 64}}
        voted = {"round": "potions-05", "kind": "verdict", "family": "potions", "items": [{"id": "x", "origin": origin}, {"id": "y", "origin": other}, {"id": "z", "origin": {**origin, "compare": {"entry": "potions/z"}}}, {"id": "plain", "origin": {**{k: v for k, v in origin.items() if k != "compare"}, "fingerprints": {"alpha.safetensors": "c" * 64}}}]}
        added = beforeafter.record(self.project, voted, "rejected", SENT)
        self.assertEqual([each["combination"]["models"] for each in added], [{"alpha.safetensors": "a" * 64}, {"alpha.safetensors": "b" * 64}])


class Remembered(Case):
    """A decided combination is not proposed again; a rejected one is warned of and drawn all the same."""

    def decide(self, answer: str, *, round_name: str = "potions-02", **changes: Any) -> None:
        """Records what a person decided about the combination that draws now (the checkpoint changed once)."""
        self.change_the_checkpoint()
        made = self.plan()
        origin = self.items(self.run_it(made)["round"])["blue-potion-2"]["origin"]
        voted = {"round": round_name, "kind": "verdict", "family": "potions", "items": [{"id": "blue-potion-2", "origin": origin}]}
        beforeafter.record(self.project, voted, answer, SENT)
        self.assertEqual(len(formats.read(self.project / "keepcool" / "combinations.json", "combinations")["decisions"]), 1)

    def test_a_kept_combination_is_not_proposed_again_and_the_plan_says_nothing_of_it(self) -> None:
        self.approved_set()
        self.decide("kept")
        made = self.plan()
        self.assertNotIn("compare", made)
        self.assertEqual(made["subjects"], ["green potion"])
        self.assertFalse([note for note in made["notes"] if "rejected" in note])

    def test_a_later_change_is_compared_with_the_approved_pictures_again_after_a_kept_one(self) -> None:
        self.approved_set()
        self.decide("kept")
        self.checkpoint.write_bytes(b"alpha, the third")
        made = self.plan()
        self.assertEqual(made["compare"]["changed"]["models"][0]["now"], sha(b"alpha, the third"))
        self.assertEqual(made["compare"]["changed"]["models"][0]["was"], [sha(b"alpha, the first")])  # compared with the approved pictures, not with the kept combination

    def test_a_rejected_combination_is_not_proposed_again_but_the_plan_warns_and_draws(self) -> None:
        self.approved_set()
        self.decide("rejected", round_name="potions-07")
        made = self.plan()
        self.assertNotIn("compare", made)
        self.assertEqual((made["images"], made["subjects"]), (2, ["green potion"]))  # drawn all the same
        warnings = [note for note in made["notes"] if "rejected" in note]
        self.assertEqual(len(warnings), 1)
        self.assertIn("2026-03-01", warnings[0])
        self.assertIn("potions-07", warnings[0])
        self.assertEqual(self.run_it(made)["stopped"], False)

    def test_the_warning_is_made_when_the_person_declined_the_pictures_to_compare_too(self) -> None:
        self.approved_set()
        self.decide("rejected")
        self.assertEqual(len([note for note in self.plan(compare=False)["notes"] if "rejected" in note]), 1)

    def test_a_plan_that_draws_with_another_combination_is_not_warned(self) -> None:
        self.approved_set()
        self.decide("rejected")
        self.checkpoint.write_bytes(b"alpha, the third")
        made = self.plan()
        self.assertFalse([note for note in made["notes"] if "rejected" in note])
        self.assertIn("compare", made)

    def test_a_workflow_or_a_version_that_is_not_the_one_decided_is_another_combination(self) -> None:
        self.approved_set()
        self.decide("rejected")
        self.assertFalse([note for note in self.plan(version="0.5.0")["notes"] if "rejected" in note])
        self.assertEqual(len([note for note in self.plan(version="0.4.2")["notes"] if "rejected" in note]), 1)

    def test_a_version_that_cannot_be_asked_makes_the_warning_a_maybe_that_says_how_to_find_out(self) -> None:
        self.approved_set()
        self.decide("rejected")
        with mock.patch.object(generate.server, "ensure", side_effect=server.ServerError("ComfyUI is not running at http://127.0.0.1:8188.")):
            notes = [note for note in self.plan()["notes"] if "rejected" in note]
        self.assertEqual(len(notes), 1)
        self.assertIn("may draw", notes[0])
        self.assertIn("comfy start", notes[0])
        self.assertNotIn("may draw", [note for note in self.plan(version="0.4.2")["notes"] if "rejected" in note][0])

    def test_the_version_of_the_server_is_asked_once_for_a_plan(self) -> None:
        self.approved_set()
        self.decide("rejected")
        self.checkpoint.write_bytes(b"alpha, the third")
        with mock.patch.object(generate, "_asked_version", return_value=("0.4.2", None)) as asked:
            self.plan()
        self.assertEqual(asked.call_count, 1)

    def test_the_latest_decision_is_the_latest_by_time_decided_and_not_by_the_order_of_collecting(self) -> None:
        self.approved_set()
        self.decide("rejected")
        path = self.project / "keepcool" / "combinations.json"
        document = formats.read(path, "combinations")
        earlier = {**document["decisions"][0], "decision": "kept", "decided": "2026-01-01T00:00:00Z", "round": "potions-00"}
        formats.write(path, "combinations", {"decisions": [*document["decisions"], earlier]})  # collected later, decided earlier
        self.assertEqual(len([note for note in self.plan()["notes"] if "rejected" in note]), 1)

    def test_the_latest_decision_about_a_combination_is_the_one_that_counts(self) -> None:
        self.approved_set()
        self.decide("rejected")
        path = self.project / "keepcool" / "combinations.json"
        document = formats.read(path, "combinations")
        formats.write(path, "combinations", {"decisions": [*document["decisions"], {**document["decisions"][0], "decision": "kept", "round": "potions-09"}]})
        self.assertFalse([note for note in self.plan()["notes"] if "rejected" in note])

    def test_what_was_decided_for_another_family_is_not_asked(self) -> None:
        self.approved_set()
        self.decide("rejected")
        path = self.project / "keepcool" / "combinations.json"
        document = formats.read(path, "combinations")
        formats.write(path, "combinations", {"decisions": [{**each, "family": "weapons"} for each in document["decisions"]]})
        made = self.plan()
        self.assertIn("compare", made)
        self.assertFalse([note for note in made["notes"] if "rejected" in note])

    def test_a_project_without_changes_json_proposes_as_before_and_writes_nothing(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        self.assertEqual([each["item"] for each in made["compare"]["pictures"]], ["blue-potion-2", "red-potion-2"])
        self.assertFalse([note for note in made["notes"] if "rejected" in note])
        self.assertFalse((self.project / "keepcool" / "combinations.json").exists())

    def test_a_changes_file_that_cannot_be_read_is_a_note_and_the_plan_is_made(self) -> None:
        self.approved_set()
        (self.project / "keepcool" / "combinations.json").write_text("{not json", encoding="utf-8")
        made = self.plan()
        self.assertTrue([note for note in made["notes"] if "could not be" in note])
        self.assertGreater(made["images"], 0)


class Combinations(unittest.TestCase):
    def test_what_the_current_side_does_not_know_says_nothing(self) -> None:
        record = combination(comfyui="0.4.2")
        self.assertTrue(beforeafter.matches(record, {**record, "comfyui": "0.4.2"}))
        self.assertTrue(beforeafter.matches(record, {k: v for k, v in record.items() if k != "comfyui"}))
        self.assertTrue(beforeafter.matches(record, {**record, "models": {"alpha.safetensors": None}}))

    def test_what_the_record_does_not_know_is_matched_only_by_the_same_gap(self) -> None:
        unread = {**combination(), "models": {"alpha.safetensors": None}}  # recorded where the model file could not be read
        self.assertTrue(beforeafter.matches(unread, unread))
        self.assertFalse(beforeafter.matches(unread, combination()))  # a file that can be read now is not the one that was decided
        without_version = combination()  # recorded with no version of ComfyUI
        self.assertTrue(beforeafter.matches(without_version, combination()))
        self.assertFalse(beforeafter.matches(without_version, combination(comfyui="0.4.2")))

    def test_another_model_file_fingerprint_workflow_or_version_is_another_combination(self) -> None:
        known = combination(comfyui="0.4.2")
        self.assertFalse(beforeafter.matches(known, {**known, "models": {"alpha.safetensors": sha(b"other")}}))
        self.assertFalse(beforeafter.matches(known, {**known, "models": {**known["models"], "beta.safetensors": None}}))
        self.assertFalse(beforeafter.matches(known, {**known, "workflow": "x" * 64}))
        self.assertFalse(beforeafter.matches(known, {**known, "comfyui": "0.5.0"}))

    def test_an_origin_without_the_workflow_or_the_models_has_no_combination(self) -> None:
        self.assertIsNone(beforeafter.combination_of({"models": ["a"]}))
        self.assertIsNone(beforeafter.combination_of({"workflow": {"sha256": "1" * 64}}))
        self.assertEqual(beforeafter.combination_of({"models": ["a"], "workflow": {"sha256": "1" * 64}}), {"models": {"a": None}, "workflow": "1" * 64})


class Setup(PageCase):
    """A round that holds a picture drawn again beside an approved one, a corrected one and a new one."""

    kind = "verdict"

    def list(self, art: Path, items: "list[dict]") -> None:
        (art / "old").mkdir()
        (art / "old" / "flower.png").write_bytes(png(RED, 16, 16))
        (art / "old" / "leaf.png").write_bytes(png(RED, 16, 16))
        (art / "flower.png").write_bytes(png(GREEN, 16, 16))
        (art / "leaf.png").write_bytes(png(GREEN, 16, 16))
        (art / "fresh.png").write_bytes(png(GREEN, 16, 16))
        again = {"entry": "plants/flower", "round": "plants-01", "item": "flower", "changed": ["models"]}
        formats.write(art / "sources.json", "sources", {"items": [
            {"file": "flower.png", "subject": "flower", "origin": {"seed": 3, "compare": again}, "before": {"file": "old/flower.png", "round": "plants-01", "entry": "plants/flower"}},
            {"file": "leaf.png", "subject": "leaf", "before": {"file": "old/leaf.png"}},  # corrected, not drawn again after a change
            {"file": "fresh.png", "subject": "fresh"},
        ]})

    def build(self) -> None:
        pages.build(self.project, self.folder, title="Garden plants")

    def serve(self, folder: Path) -> None:
        """A server for another round of the project, which the page of the test then opens."""
        self.server = PageServer(page_dir=folder, title="Garden plants", kind="verdict", project=self.project, answers=folder / "answers.json", home=self.root / "home2")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)
        self.answers = folder / "answers.json"


class Whole(unittest.TestCase):
    def test_a_decision_that_is_not_whole_is_refused(self) -> None:
        import tempfile

        good = {"family": "potions", "combination": combination(), "decision": "kept", "decided": SENT, "round": "potions-01"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "combinations.json"
            formats.write(path, "combinations", {"decisions": [good]})
            for change in ({"decision": "maybe"}, {"decided": "yesterday"}, {"round": ""}, {"family": 3}, {"combination": {"models": {}}}, {"combination": {"workflow": "w", "models": {"a": 7}}}, {"combination": []}):
                with self.subTest(change), self.assertRaises(formats.FormatError):
                    formats.write(path, "combinations", {"decisions": [{**good, **change}]})
            self.assertEqual(formats.read(path, "combinations")["decisions"], [good])


class Changed(Setup):
    def test_the_question_is_asked_once_for_the_round_and_the_pair_is_labelled_as_a_change(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".chg").count(), 1)
        self.assertEqual(page.locator(".chg h2").text_content(), "Does the change hold?")
        self.assertIn("a model file", page.locator(".chg p").first.text_content())
        self.assertEqual(page.locator(".chg .btn").all_text_contents(), ["Yes, it holds", "No, it does not hold"])
        meta = page.locator('.card[data-id="flower"] .meta').text_content()
        self.assertIn("after the change", meta)
        self.assertNotIn("corrected", meta)
        self.assertIn("Before and after the change", page.locator('.card[data-id="flower"] .cmp').text_content())
        self.assertIn("corrected", page.locator('.card[data-id="leaf"] .meta').text_content())
        self.assertNotIn("after the change", page.locator('.card[data-id="leaf"] .meta').text_content())
        self.assertNotIn("Before and after the change", page.locator('.card[data-id="leaf"] .cmp').text_content())

    def test_the_large_view_names_the_two_sides_of_the_change(self) -> None:
        page = self.open()
        page.locator('.card[data-id="flower"] .cmp').click()
        page.locator(".duo figcaption").nth(1).wait_for()
        self.assertEqual(page.locator(".duo figcaption").all_text_contents(), ["before the change", "after the change"])
        page.keyboard.press("Escape")
        page.locator('.card[data-id="leaf"] .cmp').click()
        page.locator(".duo figcaption").nth(1).wait_for()
        self.assertEqual(page.locator(".duo figcaption").all_text_contents(), ["before", "after"])

    def test_yes_is_sent_as_kept_and_no_as_rejected(self) -> None:
        for button, expected in (("Yes, it holds", "kept"), ("No, it does not hold", "rejected")):
            with self.subTest(button):
                if button != "Yes, it holds":
                    self.doCleanups()
                    self.setUp()
                page = self.open()
                page.locator(".chg .btn", has_text=button).click()
                self.assertEqual(page.locator(".chg .btn[aria-pressed=true]").text_content(), button)
                answers = self.send(page, "Send")
                self.assertEqual(answers["change"], expected)
                self.assertIn("The change", page.locator(".sentchange").text_content())

    def test_the_question_can_be_taken_back_and_is_not_sent_unanswered(self) -> None:
        page = self.open()
        page.locator(".chg .btn", has_text="Yes").click()
        page.locator(".chg .btn", has_text="Yes").click()
        self.assertEqual(page.locator(".chg .btn[aria-pressed=true]").count(), 0)
        self.assertNotIn("change", self.send(page, "Send"))

    def test_clearing_my_choices_clears_the_answer_too(self) -> None:
        page = self.open()
        page.locator(".chg .btn", has_text="Yes").click()
        page.locator(".det summary").click()
        page.locator(".linkbtn", has_text="Clear my choices").click()
        page.locator(".sheet .primary").click()
        page.wait_for_selector(".chg")
        self.assertEqual(page.locator(".chg .btn[aria-pressed=true]").count(), 0)
        self.assertNotIn("change", self.send(page, "Send"))

    def test_a_hand_written_compare_that_is_not_an_object_is_no_change_and_asks_nothing(self) -> None:
        art = self.project / "art"
        formats.write(art / "sources.json", "sources", {"items": [{"file": "flower.png", "subject": "flower", "origin": {"seed": 3, "compare": "yes"}, "before": {"file": "old/flower.png"}}]})
        folder = rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="plants")
        pages.build(self.project, folder, title="Garden plants")
        self.server.stop()
        self.serve(folder)
        page = self.open()
        self.assertEqual(page.locator(".chg").count(), 0)
        self.assertIn("corrected", page.locator(".card .meta").text_content())
        self.assertNotIn("change", self.send(page, "Send"))

    def test_the_answer_is_found_again_with_the_draft(self) -> None:
        page = self.open()
        page.locator(".chg .btn", has_text="No").click()
        self.saved(page)
        page.reload()
        page.wait_for_selector(".chg")
        self.assertEqual(page.locator(".chg .btn[aria-pressed=true]").text_content(), "No, it does not hold")

    def test_a_round_that_draws_nothing_again_has_no_question(self) -> None:
        art = self.project / "art"
        formats.write(art / "sources.json", "sources", {"items": [{"file": "fresh.png", "subject": "fresh"}, {"file": "leaf.png", "subject": "leaf", "before": {"file": "old/leaf.png"}}]})
        folder = rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="plants")
        pages.build(self.project, folder, title="Garden plants")
        self.server.stop()
        self.serve(folder)
        page = self.open()
        self.assertEqual(page.locator(".chg").count(), 0)
        self.assertEqual(page.locator(".card").count(), 2)


class DecidedBefore(Setup):
    """The page of a round made from one whose combination was decided: the pairs show, nothing is asked."""

    def list(self, art: Path, items: "list[dict]") -> None:
        super().list(art, items)
        document = formats.read(art / "sources.json", "sources")
        origin = {"models": ["alpha.safetensors"], "fingerprints": {"alpha.safetensors": "a" * 64}, "workflow": {"name": "fake", "sha256": "1" * 64}, "comfyui": "0.4.2"}
        document["items"][0]["origin"].update(origin)
        formats.write(art / "sources.json", "sources", document)
        record = {"family": "plants", "combination": beforeafter.combination_of(origin), "decision": "kept", "decided": SENT, "round": "plants-02"}
        formats.write(self.project / "keepcool" / "combinations.json", "combinations", {"decisions": [record]})

    def test_the_pairs_show_and_the_question_is_not_asked_again(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".chg .btn").count(), 0)
        self.assertIn("kept on 2026-03-01, round plants-02", page.locator(".chg").text_content())
        self.assertIn("after the change", page.locator('.card[data-id="flower"] .meta').text_content())
        self.assertNotIn("change", self.send(page, "Send"))


class ChangedInItalian(Setup):
    def configure(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it"}})

    def test_the_question_is_in_the_language_of_the_page(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".chg h2").text_content(), "Il cambiamento regge?")
        self.assertIn("dopo il cambiamento", page.locator('.card[data-id="flower"] .meta').text_content())


class ChangedInAChoose(Setup):
    kind = "choose"

    def test_a_round_of_choosing_asks_it_too_in_its_first_step(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".chg").count(), 1)
        page.locator(".chg .btn", has_text="Yes").click()
        self.assertEqual(self.send(page, "Send as it is")["change"], "kept")



if __name__ == "__main__":
    unittest.main()
