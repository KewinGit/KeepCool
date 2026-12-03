"""The page where the methods of reduction are compared: opening it, what it takes, what is waiting, and collecting the answers."""

import contextlib
import json
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, methods, pixel, rounds, setup
from keepcool.methods import MethodsError

from .links_for_tests import link
from .pictures_for_tests import BLUE, RED, png
from .test_pixel import GREEN_PNG, Stand
from .test_review import call

SENT = "2026-01-31T09:30:00Z"
CHOOSE = {"decision": "choose", "method": "dominant", "scope": "family"}


def view_of(**changes: Any) -> dict:
    """What a page shows, as data.json says it: two pictures, three methods, and the grid refusing the second picture."""
    cells = lambda refuses: [{"method": "average", "file": "average/a.png"}, {"method": "dominant", "file": "dominant/a.png"}, {"method": "grid", **({"refused": "no grid"} if refuses else {"file": "grid/a.png"})}]  # noqa: E731
    document = {
        "title": "Which method of reduction?",
        "project": "game",
        "language": "en",
        "style": "flat",
        "family": "potions",
        "round": "potions-01",
        "subjects": [{"id": "a", "name": "a", "original": "original/a.png", "cells": cells(False)}, {"id": "b", "name": "b", "original": "original/b.png", "cells": cells(True)}],
        "methods": [{"name": name, "description": name} for name in ("average", "dominant", "grid")],
    }
    return {**document, **changes}


class Answers(unittest.TestCase):
    def test_what_the_page_offers_is_taken(self) -> None:
        view = view_of()
        for answers in (CHOOSE, {**CHOOSE, "scope": "style", "note": "a bit dark"}, {"decision": "none"}, {"decision": "none", "note": "none of them keeps the outline"}):
            with self.subTest(answers=answers):
                self.assertIsNone(methods.answer_problem(view, answers))

    def test_what_it_did_not_offer_is_refused(self) -> None:
        view = view_of()
        wrong = {
            "an answer that is not an object": ([CHOOSE], "must be an object"),
            "no decision": ({}, "decision"),
            "a decision it does not have": ({"decision": "maybe"}, "decision"),
            "a method it did not show": ({**CHOOSE, "method": "magic"}, "did not show"),
            "a method that is not a text": ({**CHOOSE, "method": ["average"]}, "did not show"),
            "no method": ({"decision": "choose", "scope": "style"}, "did not show"),
            "a scope it has not": ({**CHOOSE, "scope": "galaxy"}, "scope"),
            "no scope": ({"decision": "choose", "method": "average"}, "scope"),
            "a method with none": ({"decision": "none", "method": "average"}, "nothing called"),
            "a field it has not": ({**CHOOSE, "extra": 1}, "nothing called"),
            "a note that is not a text": ({**CHOOSE, "note": 3}, "note"),
            "a note with nothing in it": ({**CHOOSE, "note": "  "}, "note"),
            "a note that is too long": ({**CHOOSE, "note": "x" * (methods.MOST_TEXT + 1)}, "note"),
        }
        for what, (answers, message) in wrong.items():
            with self.subTest(what):
                self.assertIn(message, methods.answer_problem(view, answers) or "")

    def test_a_method_that_made_no_picture_is_not_one_to_choose(self) -> None:
        view = view_of(methods=[{"name": "average", "description": "a"}])
        self.assertIn("did not show", methods.answer_problem(view, {**CHOOSE, "method": "grid"}) or "")

    def test_without_a_family_only_the_style_is_there_to_choose(self) -> None:
        view = {name: value for name, value in view_of().items() if name != "family"}
        self.assertIn("scope", methods.answer_problem(view, CHOOSE) or "")
        self.assertIsNone(methods.answer_problem(view, {**CHOOSE, "scope": "style"}))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "project", self.root / "home"
        for name in ("keepcool/styles", "keepcool/recipes", "art"):
            (self.project / name).mkdir(parents=True)
        self.home.mkdir()
        self.stand = Stand(self.home)
        patch = mock.patch.object(pixel, "_run", self.stand)
        patch.start()
        self.addCleanup(patch.stop)
        formats.write(self.home / "config.json", "machine", {"pixel": {"python": str(self.root / "python")}})
        self.style_file = self.project / "keepcool" / "styles" / "flat.json"
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}}})
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {})
        self.big = png(BLUE, 8, 8)
        art = self.project / "art"
        (art / "potion.png").write_bytes(png(RED))
        (art / "potion-big.png").write_bytes(self.big)
        (art / "vial.png").write_bytes(png(RED, 6, 6))
        for number in (1, 2):
            (art / f"walk-{number}.png").write_bytes(png(RED))
        formats.write(
            art / "sources.json",
            "sources",
            {
                "items": [
                    {"id": "potion", "subject": "red potion", "family": "potions", "file": "potion.png", "large": "potion-big.png"},
                    {"id": "vial", "subject": "vial", "family": "potions", "file": "vial.png"},
                    {"id": "walk", "subject": "walk", "family": "potions", "frames": [{"file": "walk-1.png", "ms": 90}, {"file": "walk-2.png", "ms": 110}]},
                ]
            },
        )
        rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions")

    def page_folder(self, compare_id: str) -> Path:
        return self.project / "keepcool" / "generated" / f"compare-{compare_id}" / "page"

    def view(self, compare_id: str) -> dict:
        return formats.read(self.page_folder(compare_id) / "data.json", "methodsview")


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

    def open(self, **options: Any) -> dict:
        real = subprocess.Popen

        def noting(*arguments: Any, **keywords: Any) -> "subprocess.Popen[bytes]":
            process = real(*arguments, **keywords)
            self.processes.append(process)
            return process

        settings: dict = dict(family="potions", round_name="potions-01", home=self.home, linger_s=0)
        settings.update(options)
        with mock.patch.object(subprocess, "Popen", noting):
            opened = methods.open_page(self.project, "flat", **settings)
        self.urls.append(opened["url"])
        return opened

    def send(self, answers: dict, **options: Any) -> dict:
        opened = self.open(**options)
        status, body = call(opened["url"], "POST", "api/submit", {"code": call(opened["url"])[1]["code"], "answers": answers})
        self.assertEqual(status, 200, body)
        return opened


class Opening(Served):
    def test_the_pictures_of_a_round_are_made_small_with_each_method_and_the_page_is_served_by_a_process_of_its_own(self) -> None:
        opened = self.open()
        self.assertEqual(set(opened), {"url", "id", "page_file", "refused"})
        self.assertEqual(opened["refused"], {})
        state = call(opened["url"])[1]
        self.assertEqual((state["page"], state["state"], state["kind"]), (opened["id"], "open", "methods"))
        self.assertEqual(formats.read(opened["page_file"], "page")["kind"], "methods")
        compare_id = Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")
        view = self.view(compare_id)
        self.assertEqual([one["name"] for one in view["methods"]], ["average", "dominant", "grid"])
        self.assertEqual([subject["id"] for subject in view["subjects"]], ["potion", "vial"])  # an animation is left out
        folder = self.page_folder(compare_id)
        potion = view["subjects"][0]
        self.assertEqual((folder / potion["original"]).read_bytes(), self.big)  # the large picture, not the small one
        self.assertEqual((folder / view["subjects"][1]["original"]).read_bytes(), png(RED, 6, 6))  # an item with no large picture: its file
        for cell in potion["cells"]:
            self.assertEqual((cell["w"], cell["h"], cell["c"]), (4, 4, 1))
            self.assertEqual((folder / cell["file"]).read_bytes(), GREEN_PNG)
        self.assertEqual((view["style"], view["family"], view["round"], view["size"]), ("flat", "potions", "potions-01", {"height": 32}))
        for name in ("index.html", "methods.js", "page.js", "texts.js", "page.css"):
            self.assertTrue((folder / name).is_file(), name)
        self.assertIn("methods.js", (folder / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(len(list((self.home / "logs").glob("compare-*.log"))), 1)

    def test_the_style_is_not_written(self) -> None:
        before = self.style_file.read_bytes()
        self.open()
        self.assertEqual(self.style_file.read_bytes(), before)

    def test_a_picture_that_a_method_refused_says_why_in_its_cell_and_in_the_answer_of_the_command(self) -> None:
        self.stand.refuse = {"vial.png"}
        opened = self.open()
        self.assertEqual(opened["refused"], {name: {"vial.png": "no grid here"} for name in ("average", "dominant", "grid")})
        compare_id = Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")
        cells = self.view(compare_id)["subjects"][1]["cells"]
        self.assertEqual([cell["refused"] for cell in cells], ["no grid here"] * 3)

    def test_files_of_the_project_are_compared_and_at_most_the_number_asked_for(self) -> None:
        opened = self.open(round_name=None, files=[str(self.project / "art" / "potion.png"), str(self.project / "art" / "vial.png")], most=1)
        compare_id = Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")
        view = self.view(compare_id)
        self.assertEqual([subject["id"] for subject in view["subjects"]], ["potion"])
        self.assertNotIn("round", view)

    def test_a_round_whose_items_have_no_large_picture_is_compared_by_their_files(self) -> None:
        (self.project / "art2").mkdir()
        (self.project / "art2" / "gem.png").write_bytes(png(RED, 5, 5))
        formats.write(self.project / "art2" / "sources.json", "sources", {"items": [{"id": "gem", "subject": "gem", "family": "potions", "file": "gem.png"}]})
        rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions")
        opened = self.open(round_name="potions-02")
        compare_id = Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")
        self.assertEqual(self.view(compare_id)["subjects"][0]["id"], "gem")

    def test_a_page_that_is_alive_is_given_back_and_nothing_starts_again(self) -> None:
        first = self.open()
        self.assertEqual(self.open(), first)
        self.assertEqual(len(self.processes), 1)

    def test_a_page_whose_server_is_gone_is_opened_again_from_its_draft(self) -> None:
        first = self.open()
        state = call(first["url"])[1]
        call(first["url"], "POST", "api/draft", {"code": state["code"], "draft": {"method": "grid"}})
        page = formats.read(first["page_file"], "page")
        call(first["url"], "POST", "api/cancel", {"code": state["code"]})
        formats.write(first["page_file"], "page", {**page, "state": "open"})  # as if the machine had stopped before the server said so
        self.processes[0].returncode = None
        self.processes[0].wait(20)
        again = self.open()
        self.assertNotEqual(again["id"], first["id"])
        self.assertEqual(call(again["url"])[1]["draft"], {"method": "grid"})
        self.assertEqual(formats.read(first["page_file"], "page")["state"], "cancelled")

    def test_what_cannot_be_compared_is_told(self) -> None:
        outside = self.root / "outside.png"
        outside.write_bytes(png(RED))
        (self.project / "art" / "real.png").write_bytes(png(RED))
        cases = {
            "no pictures": (dict(round_name=None), "--round"),
            "both a round and files": (dict(files=[str(self.project / "art" / "real.png")]), "--round"),
            "a round that is not there": (dict(round_name="potions-09"), "no round"),
            "a round that is not a name": (dict(round_name="../x"), "not the name"),
            "a file outside the project": (dict(round_name=None, files=[str(outside)]), "not inside the project"),
            "a file that is not there": (dict(round_name=None, files=[str(self.project / "art" / "none.png")]), "no such file"),
            "a file that is not a picture": (dict(round_name=None, files=[str(self.project / "art" / "sources.json")]), "not a PNG"),
            "no pictures wanted": (dict(most=0), "--most"),
        }
        for what, (options, message) in cases.items():
            with self.subTest(what), self.assertRaisesRegex(MethodsError, message):
                methods.open_page(self.project, "flat", **{"family": "potions", "round_name": "potions-01", "home": self.home, **options})
        with self.assertRaisesRegex(MethodsError, "no style called"):
            methods.open_page(self.project, "none", round_name="potions-01", home=self.home)

    def test_a_picture_that_is_a_link_is_refused(self) -> None:
        link(self.root / "outside.png", self.project / "art" / "linked.png")
        (self.root / "outside.png").write_bytes(png(RED))
        with self.assertRaisesRegex(MethodsError, "link"):
            methods.open_page(self.project, "flat", files=[str(self.project / "art" / "linked.png")], home=self.home)

    def test_a_style_that_is_a_link_is_refused_before_anything_is_made(self) -> None:
        elsewhere = self.root / "elsewhere.json"
        elsewhere.write_bytes(self.style_file.read_bytes())
        link(elsewhere, self.project / "keepcool" / "styles" / "linked.json")
        with self.assertRaisesRegex(MethodsError, "link"):
            methods.open_page(self.project, "linked", round_name="potions-01", home=self.home)
        self.assertEqual(self.stand.jobs, [])
        self.assertFalse((self.project / "keepcool" / "generated").exists())

    def test_without_the_environment_of_the_chain_it_says_what_to_do(self) -> None:
        (self.home / "config.json").unlink()
        with self.assertRaisesRegex(MethodsError, "pixel setup"):
            methods.open_page(self.project, "flat", round_name="potions-01", home=self.home)

    def test_when_every_picture_is_refused_by_every_method_no_page_opens(self) -> None:
        self.stand.refuse = {"potion.png", "vial.png"}
        with self.assertRaisesRegex(MethodsError, "no method made a picture"):
            methods.open_page(self.project, "flat", round_name="potions-01", home=self.home)
        self.assertEqual(list((self.home / "pages").glob("*.json")) if (self.home / "pages").exists() else [], [])

    def test_a_comparison_that_was_answered_and_not_collected_is_not_opened_again(self) -> None:
        self.send(CHOOSE)
        with self.assertRaisesRegex(MethodsError, "collect them"):
            methods.open_page(self.project, "flat", family="potions", round_name="potions-01", home=self.home)


class Collecting(Served):
    def collected_style(self) -> dict:
        return formats.read(self.style_file, "style")["pixel"].get("methods", {})

    def test_the_server_takes_only_what_the_page_offers(self) -> None:
        opened = self.open()
        code = call(opened["url"])[1]["code"]
        for answers in ({"decision": "choose", "method": "magic", "scope": "family"}, {"decision": "choose", "method": "grid", "scope": "galaxy"}, {"method": "grid"}):
            status, body = call(opened["url"], "POST", "api/submit", {"code": code, "answers": answers})
            self.assertEqual(status, 400, answers)
        self.assertFalse(list(self.project.glob("keepcool/generated/*/page/answers.json")))
        self.assertEqual(call(opened["url"])[1]["state"], "open")

    def test_a_method_for_the_family_is_kept_in_the_style_and_the_next_step_is_told(self) -> None:
        opened = self.send({**CHOOSE, "note": "the outline is better"})
        self.assertEqual(self.collected_style(), {})  # nothing is written before it is collected
        self.assertEqual([entry["id"] for entry in methods.waiting(self.project, self.home)], [self.waiting_id_of(opened)])
        done = methods.collect(self.project, home=self.home)
        self.assertEqual(done["problems"], [])
        told = done["collected"][0]
        self.assertEqual((told["decision"], told["method"], told["scope"], told["note"], told["next"]), ("choose", "dominant", "family", "the outline is better", "pixel again --round potions-01"))
        self.assertEqual((told["chosen"]["family"], told["chosen"]["method"]), ("potions", "dominant"))
        self.assertEqual(self.collected_style(), {"families": {"potions": "dominant"}})
        self.assertEqual(methods.waiting(self.project, self.home), [])
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "collected")

    def test_a_method_for_the_whole_style_is_the_default(self) -> None:
        self.send({"decision": "choose", "method": "average", "scope": "style"})
        methods.collect(self.project, home=self.home)
        self.assertEqual(self.collected_style(), {"default": "average"})

    def test_none_is_good_changes_nothing_and_says_the_note(self) -> None:
        self.send({"decision": "none", "note": "the shield is too dark"})
        before = self.style_file.read_bytes()
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual((told["decision"], told["note"], told["next"]), ("none", "the shield is too dark", None))
        self.assertNotIn("method", told)
        self.assertEqual(self.style_file.read_bytes(), before)

    def test_a_second_collect_changes_nothing(self) -> None:
        opened = self.send(CHOOSE)
        methods.collect(self.project, None, self.home)
        after = self.style_file.read_bytes()
        self.assertEqual(methods.collect(self.project, home=self.home), {"collected": [], "problems": []})
        with self.assertRaisesRegex(MethodsError, "collected already"):
            methods.collect(self.project, self.waiting_id_of(opened), self.home)
        self.assertEqual(self.style_file.read_bytes(), after)

    def waiting_id_of(self, opened: dict) -> str:
        return Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")

    def test_a_page_that_is_open_or_closed_without_answers_has_nothing_to_collect(self) -> None:
        opened = self.open()
        compare_id = self.waiting_id_of(opened)
        with self.assertRaisesRegex(MethodsError, "still open"):
            methods.collect(self.project, compare_id, self.home)
        call(opened["url"], "POST", "api/cancel", {"code": call(opened["url"])[1]["code"]})
        with self.assertRaisesRegex(MethodsError, "ended as cancelled"):
            methods.collect(self.project, compare_id, self.home)
        with self.assertRaisesRegex(MethodsError, "not the id"):
            methods.collect(self.project, "../x", self.home)
        with self.assertRaisesRegex(MethodsError, "no comparison"):
            methods.collect(self.project, "00000000", self.home)

    def test_answers_forged_in_the_file_are_not_applied(self) -> None:
        opened = self.send(CHOOSE)
        compare_id = self.waiting_id_of(opened)
        before = self.style_file.read_bytes()
        answers = self.page_folder(compare_id) / "answers.json"
        for forged in ({"decision": "choose", "method": "magic", "scope": "family"}, {"decision": "choose", "method": "grid", "scope": "x"}, {"decision": "reset"}):
            formats.write(answers, "answers", {"page": opened["id"], "sent": SENT, "answers": forged})
            with self.assertRaisesRegex(MethodsError, "nothing was applied"):
                methods.collect(self.project, compare_id, self.home)
        self.assertEqual(self.style_file.read_bytes(), before)
        self.assertEqual(len(methods.waiting(self.project, self.home)), 1)
        done = methods.collect(self.project, home=self.home)  # without an id the failure is told and the others go on
        self.assertEqual((done["collected"], len(done["problems"])), ([], 1))

    def test_a_style_that_became_a_link_is_not_written_through_and_the_page_stays_waiting(self) -> None:
        opened = self.send(CHOOSE)
        elsewhere = self.root / "elsewhere.json"
        elsewhere.write_bytes(self.style_file.read_bytes())
        self.style_file.unlink()
        link(elsewhere, self.style_file)
        before = elsewhere.read_bytes()
        with self.assertRaisesRegex(MethodsError, "nothing was changed"):
            methods.collect(self.project, self.waiting_id_of(opened), self.home)
        self.assertEqual(elsewhere.read_bytes(), before)
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "sent")

    def test_a_comparison_collected_can_be_opened_again_under_a_new_number(self) -> None:
        first = self.send(CHOOSE)
        methods.collect(self.project, home=self.home)
        second = self.open()
        self.assertEqual(self.waiting_id_of(second), self.waiting_id_of(first) + "-2")

    def test_the_command_line_opens_waits_and_collects(self) -> None:
        opened = self.open()
        call(opened["url"], "POST", "api/submit", {"code": call(opened["url"])[1]["code"], "answers": CHOOSE})
        for arguments, key in ((["waiting"], None), (["collect"], "collected")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(methods.main([*arguments, "--project", str(self.project), "--home", str(self.home)]), 0)
            said = json.loads(out.getvalue())
            self.assertEqual(len(said if key is None else said[key]), 1)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(methods.main(["collect", "--id", "zzzz", "--project", str(self.project), "--home", str(self.home)]), 1)
        self.assertIn("not the id", errors.getvalue())


class AmongTheOtherPages(Served):
    def test_the_weight_of_the_rounds_does_not_take_this_page_for_a_round(self) -> None:
        opened = self.open()
        weights = {entry["name"]: entry for entry in setup.weight(self.project, home=self.home)}
        self.assertEqual(sorted(weights), ["potions-01"])
        self.assertFalse(weights["potions-01"]["open"])
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "open")

    def test_the_command_is_among_those_of_the_door(self) -> None:
        door = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"
        done = subprocess.run([sys.executable, str(door), "methods", "waiting", "--project", str(self.project), "--home", str(self.home)], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, json.loads(done.stdout)), (0, []))


if __name__ == "__main__":
    unittest.main()
