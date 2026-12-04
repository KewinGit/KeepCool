"""The page where the methods of reduction are compared: opening it, what it takes, what is waiting, and collecting the answers."""

import contextlib
import json
import io
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}, "steps": {"reduce": True}}})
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
                    {"id": "potion", "subject": "red potion", "family": "potions", "file": "potion.png", "large": "potion-big.png", "origin": {"style": "flat"}},
                    {"id": "vial", "subject": "vial", "family": "potions", "file": "vial.png", "origin": {"style": "flat"}},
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
        self.stand.refuse = {"p2.png"}  # the pictures are known as p1, p2 to the chain, and told by the names their files had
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
        self.stand.refuse = {"p1.png", "p2.png"}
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
        first = self.send({"decision": "none"})  # a choice would change the settings, which makes another comparison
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

RECIPE = {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "red potion", "prompt": "p"}], "seeds": [1]}


class WhatWinsOverTheChoice(Collecting):
    def write_recipe(self, name: str = "mine", **fields: Any) -> None:
        formats.write(self.project / "keepcool" / "recipes" / f"{name}.json", "recipe", {**RECIPE, **fields})

    def test_a_choice_for_the_whole_style_takes_away_the_method_the_family_has_of_its_own(self) -> None:
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}, "steps": {"reduce": True}, "methods": {"families": {"potions": "average", "swords": "grid"}}}})
        self.send({"decision": "choose", "method": "dominant", "scope": "style"})
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual(self.collected_style(), {"default": "dominant", "families": {"swords": "grid"}})  # the other family keeps its own
        self.assertEqual(told["chosen"]["cleared"], "average")
        settings, _ = pixel.settings_for(self.project, "flat", "potions")
        self.assertEqual(pixel.chosen_method(settings, "potions"), "dominant")
        self.assertNotIn("overridden", told)

    def test_a_choice_for_the_family_does_not_touch_the_default(self) -> None:
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}, "steps": {"reduce": True}, "methods": {"default": "grid"}}})
        self.send(CHOOSE)
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual(self.collected_style(), {"default": "grid", "families": {"potions": "dominant"}})
        self.assertNotIn("cleared", told["chosen"])

    def test_a_recipe_that_still_says_another_method_is_told_in_words(self) -> None:
        self.write_recipe(pixel={"methods": {"families": {"potions": "average"}}})
        self.send(CHOOSE)
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual(len(told["overridden"]), 1)
        self.assertIn('"average"', told["overridden"][0])
        self.assertIn("red potion", told["overridden"][0])

    def test_the_next_step_is_not_promised_when_pixel_again_would_find_the_reduce_step_off(self) -> None:
        (self.project / "art3").mkdir()
        (self.project / "art3" / "gem.png").write_bytes(png(RED, 5, 5))
        formats.write(self.project / "art3" / "sources.json", "sources", {"items": [{"id": "gem", "subject": "gem", "family": "potions", "file": "gem.png"}]})  # a round of a folder says no style
        rounds.create(self.project, kind="choose", source={"folder": "art3"}, family="potions")
        self.send(CHOOSE, round_name="potions-02")
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual(told["chosen"]["method"], "dominant")  # the choice is kept all the same
        self.assertIsNone(told["next"])
        self.assertIn("reduce step", told["why_no_next"])

    def test_the_page_is_refused_when_the_reduce_step_is_off(self) -> None:
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}}})
        with self.assertRaisesRegex(MethodsError, "reduce step is off.*steps"):
            methods.open_page(self.project, "flat", round_name="potions-01", home=self.home)
        self.assertEqual(self.stand.jobs, [])
        self.assertFalse((self.project / "keepcool" / "generated").exists())


class AnAnswerThatWasWritten(Served):
    def end_server_of(self, opened: dict) -> None:
        """As if the machine had stopped after the answers were written and before the page file could say that they were sent."""
        for process in self.processes:
            process.returncode = None
            process.wait(20)
        formats.write(opened["page_file"], "page", {**formats.read(opened["page_file"], "page"), "state": "open"})

    def test_is_found_though_the_page_file_says_open_and_the_server_is_gone(self) -> None:
        opened = self.send(CHOOSE)
        self.end_server_of(opened)
        found = methods.waiting(self.project, self.home)
        self.assertEqual([entry["id"] for entry in found], [Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")])
        with self.assertRaisesRegex(MethodsError, "collect them"):
            methods.open_page(self.project, "flat", family="potions", round_name="potions-01", home=self.home)
        told = methods.collect(self.project, home=self.home)["collected"][0]
        self.assertEqual(told["method"], "dominant")
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "collected")

    def test_is_not_there_while_its_server_is_alive(self) -> None:
        opened = self.open()
        self.assertEqual(methods.waiting(self.project, self.home), [])
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "open")


class Identity(Served):
    def test_two_who_open_at_once_get_the_page_of_the_first(self) -> None:
        self.stand.on_job = lambda: time.sleep(0.6)
        real = subprocess.Popen
        results: "list[dict]" = []

        def noting(*arguments: Any, **keywords: Any) -> "subprocess.Popen[bytes]":
            process = real(*arguments, **keywords)
            self.processes.append(process)
            return process

        def opening() -> None:
            results.append(methods.open_page(self.project, "flat", family="potions", round_name="potions-01", home=self.home, linger_s=0))

        with mock.patch.object(subprocess, "Popen", noting):
            threads = [threading.Thread(target=opening) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.urls += [one["url"] for one in results]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.processes), 1)

    def test_two_who_open_one_with_the_family_and_one_without_get_the_page_of_the_first(self) -> None:
        self.stand.on_job = lambda: time.sleep(0.6)
        real = subprocess.Popen
        results: "list[dict]" = []

        def noting(*arguments: Any, **keywords: Any) -> "subprocess.Popen[bytes]":
            process = real(*arguments, **keywords)
            self.processes.append(process)
            return process

        def opening(family: "str | None") -> None:
            results.append(methods.open_page(self.project, "flat", family=family, round_name="potions-01", home=self.home, linger_s=0))

        with mock.patch.object(subprocess, "Popen", noting):
            threads = [threading.Thread(target=opening, args=(family,)) for family in (None, "potions")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.urls += [one["url"] for one in results]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(len(list((self.home / "pages").glob("*.json"))), 1)

    def test_a_method_that_was_chosen_in_the_style_meanwhile_does_not_make_the_open_page_another_comparison(self) -> None:
        first = self.open()
        pixel.choose(self.project, "flat", "dominant", "potions")  # as collecting another comparison does
        self.assertEqual(self.open(), first)
        self.assertEqual(len(self.processes), 1)

    def test_a_new_page_for_the_same_pictures_closes_the_open_page_it_replaces_and_starts_from_its_draft(self) -> None:
        first = self.open()
        state = call(first["url"])[1]
        call(first["url"], "POST", "api/draft", {"code": state["code"], "draft": {"method": "grid", "note": "keep this"}})
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 64}, "steps": {"reduce": True}}})
        second = self.open()
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(formats.read(first["page_file"], "page")["state"], "cancelled")
        self.assertEqual(call(second["url"])[1]["draft"], {"method": "grid", "note": "keep this"})
        self.assertEqual(formats.read(second["page_file"], "page")["state"], "open")

    def test_a_page_of_other_pictures_is_left_open(self) -> None:
        (self.project / "art" / "gem.png").write_bytes(png(RED, 9, 9))
        first = self.open(round_name=None, files=[str(self.project / "art" / "gem.png")])
        (self.project / "art" / "gem.png").write_bytes(png(BLUE, 9, 9))
        second = self.open(round_name=None, files=[str(self.project / "art" / "gem.png")])
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(formats.read(first["page_file"], "page")["state"], "open")

    def test_a_page_that_is_open_says_again_what_was_refused(self) -> None:
        self.stand.refuse = {"p2.png"}
        first = self.open()
        self.assertTrue(first["refused"])
        self.assertEqual(self.open(), first)

    def test_the_same_pictures_with_other_settings_are_another_comparison(self) -> None:
        first = self.open()
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 64}, "steps": {"reduce": True}}})
        second = self.open()
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(len(self.processes), 2)

    def test_the_same_names_with_other_pictures_are_another_comparison(self) -> None:
        (self.project / "art" / "gem.png").write_bytes(png(RED, 9, 9))
        first = self.open(round_name=None, files=[str(self.project / "art" / "gem.png")])
        (self.project / "art" / "gem.png").write_bytes(png(BLUE, 9, 9))
        self.assertNotEqual(self.open(round_name=None, files=[str(self.project / "art" / "gem.png")])["id"], first["id"])

    def test_a_page_whose_folder_was_deleted_is_opened_again(self) -> None:
        first = self.open()
        shutil.rmtree(self.project / "keepcool" / "generated")
        again = self.open()
        self.assertNotEqual(again["id"], first["id"])
        self.assertEqual(call(again["url"])[1]["state"], "open")
        self.assertTrue((Path(formats.read(again["page_file"], "page")["answers"]).parent / "data.json").is_file())
        self.assertEqual(formats.read(first["page_file"], "page")["state"], "cancelled")

    def test_an_answered_comparison_whose_folder_was_deleted_stops_being_waited_for(self) -> None:
        opened = self.send(CHOOSE)
        self.assertEqual(len(methods.waiting(self.project, self.home)), 1)
        shutil.rmtree(self.project / "keepcool" / "generated")
        self.assertEqual(methods.waiting(self.project, self.home), [])
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "cancelled")


class AFolderThatIsGone(Served):
    def test_collecting_it_by_its_id_says_so_and_closes_the_page(self) -> None:
        opened = self.send(CHOOSE)
        compare_id = Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")
        shutil.rmtree(self.project / "keepcool" / "generated")
        before = self.style_file.read_bytes()
        with self.assertRaisesRegex(MethodsError, "was deleted"):
            methods.collect(self.project, compare_id, self.home)
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "cancelled")
        self.assertEqual(self.style_file.read_bytes(), before)


class WhatThePageShows(Served):
    def view_of_open(self, opened: dict) -> dict:
        return self.view(Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-"))

    def test_with_a_round_the_family_is_the_one_of_the_round(self) -> None:
        opened = self.open(family=None)
        self.assertEqual(self.view_of_open(opened)["family"], "potions")
        with self.assertRaisesRegex(MethodsError, "family potions, not swords"):
            methods.open_page(self.project, "flat", family="swords", round_name="potions-01", home=self.home)

    def test_the_size_of_the_family_is_the_one_that_is_compared(self) -> None:
        formats.write(self.style_file, "style", {"prompt": "x", "pixel": {"size": {"height": 32}, "steps": {"reduce": True}, "families": {"potions": {"size": {"height": 48}}}}})
        opened = self.open(family=None)
        self.assertEqual({job["settings"]["size"]["height"] for job in self.stand.jobs}, {48})
        self.assertEqual(self.view_of_open(opened)["size"], {"height": 48})

    def test_pictures_are_grouped_by_subject_and_recipe_as_pixel_again_does(self) -> None:
        formats.write(self.project / "keepcool" / "recipes" / "mine.json", "recipe", {**RECIPE, "subjects": [{"name": "red potion", "prompt": "p", "pixel": {"size": {"height": 64}}}]})
        opened = self.open(family=None)
        sizes = {tuple(picture["name"] for picture in job["pictures"]): job["settings"]["size"]["height"] for job in self.stand.jobs}
        self.assertEqual(sizes[("p1.png",)], 64)
        self.assertEqual(sizes[("p2.png",)], 32)
        view = self.view_of_open(opened)
        self.assertNotIn("size", view)  # no one size to say in the line under the title
        self.assertEqual([subject["id"] for subject in view["subjects"]], ["potion", "vial"])
        self.assertEqual([len(subject["cells"]) for subject in view["subjects"]], [3, 3])


    def compare_id_of(self, opened: dict) -> str:
        return Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-")

    def test_a_style_that_is_not_the_one_the_pictures_were_drawn_with_is_refused_with_a_round(self) -> None:
        formats.write(self.project / "keepcool" / "styles" / "bold.json", "style", {"prompt": "bold", "pixel": {"size": {"height": 64}, "steps": {"reduce": True}}})
        with self.assertRaisesRegex(MethodsError, "drawn with the style flat, not bold"):
            methods.open_page(self.project, "bold", round_name="potions-01", home=self.home)
        self.assertEqual(self.stand.jobs, [])
        self.assertFalse((self.project / "keepcool" / "generated").exists())

    def test_pictures_that_do_not_say_their_style_take_the_style_that_is_given(self) -> None:
        (self.project / "art3").mkdir()
        (self.project / "art3" / "gem.png").write_bytes(png(RED, 5, 5))
        formats.write(self.project / "art3" / "sources.json", "sources", {"items": [{"id": "gem", "subject": "gem", "family": "potions", "file": "gem.png"}]})
        rounds.create(self.project, kind="choose", source={"folder": "art3"}, family="potions")
        opened = self.open(round_name="potions-02")
        self.assertEqual(self.view(self.compare_id_of(opened))["style"], "flat")

    def test_pictures_of_another_style_than_the_one_compared_are_left_out_with_a_note_and_the_others_are_compared(self) -> None:
        formats.write(self.project / "keepcool" / "styles" / "bold.json", "style", {"prompt": "bold", "pixel": {"size": {"height": 64}, "steps": {"reduce": True}}})
        (self.project / "art3").mkdir()
        for name in ("gem", "ring", "crown"):
            (self.project / "art3" / f"{name}.png").write_bytes(png(RED, 5, 5))
        items = [{"id": name, "subject": name, "family": "potions", "file": f"{name}.png", "origin": {"style": style}} for name, style in (("gem", "flat"), ("ring", "bold"), ("crown", "bold"))]
        formats.write(self.project / "art3" / "sources.json", "sources", {"items": items})
        rounds.create(self.project, kind="choose", source={"folder": "art3"}, family="potions")
        opened = self.open(round_name="potions-02")
        self.assertEqual([subject["id"] for subject in self.view(self.compare_id_of(opened))["subjects"]], ["gem"])
        (note,) = [text for text in opened["notes"] if "left out" in text]
        self.assertIn("2 pictures", note)
        self.assertIn("bold", note)
        self.assertIn("flat", note)
        with self.assertRaisesRegex(MethodsError, "drawn with the style flat, not bold"):  # only when none is left of the style that is compared
            methods.open_page(self.project, "bold", round_name="potions-01", home=self.home)

    def test_the_page_knows_whether_pixel_again_will_work(self) -> None:
        self.assertIs(self.view(self.compare_id_of(self.open()))["again"], True)
        self.assertIs(self.view(self.compare_id_of(self.open(round_name=None, files=[str(self.project / "art" / "potion.png")])))["again"], False)
        (self.project / "art3").mkdir()
        (self.project / "art3" / "gem.png").write_bytes(png(RED, 5, 5))
        formats.write(self.project / "art3" / "sources.json", "sources", {"items": [{"id": "gem", "subject": "gem", "family": "potions", "file": "gem.png"}]})
        rounds.create(self.project, kind="choose", source={"folder": "art3"}, family="potions")
        self.assertIs(self.view(self.compare_id_of(self.open(round_name="potions-02")))["again"], False)  # a round of a folder says no style

    def test_files_with_the_reduce_step_on_for_a_family_only_are_told_to_give_the_family(self) -> None:
        formats.write(self.style_file, "style", {"prompt": "x", "pixel": {"size": {"height": 32}, "families": {"potions": {"steps": {"reduce": True}}}}})
        files = [str(self.project / "art" / "potion.png")]
        with self.assertRaisesRegex(MethodsError, "reduce step is off.*--family"):
            methods.open_page(self.project, "flat", round_name=None, files=files, home=self.home)
        opened = self.open(round_name=None, files=files)  # with the family it opens
        self.assertEqual(self.view(self.compare_id_of(opened))["family"], "potions")


class TheirFiles(Served):
    def test_names_with_a_hash_or_a_percent_or_no_ending_are_shown_under_names_of_the_page(self) -> None:
        art = self.project / "art"
        (art / "sword#1.png").write_bytes(png(RED))
        (art / "100%25.png").write_bytes(png(RED))
        (art / "x.bin").write_bytes(png(RED))
        (art / "noext").write_bytes(png(RED))
        opened = self.open(round_name=None, files=[str(art / name) for name in ("sword#1.png", "100%25.png", "x.bin", "noext")], most=4)
        view = self.view(Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-"))
        folder = self.page_folder(Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-"))
        self.assertEqual([subject["id"] for subject in view["subjects"]], ["sword#1", "100%25", "x", "noext"])
        for position, subject in enumerate(view["subjects"], 1):
            self.assertEqual(subject["original"], f"original/p{position}.png")
            self.assertTrue((folder / subject["original"]).is_file())
            self.assertTrue(all(re.fullmatch(r"[a-z]+/p\d\.png", cell["file"]) and (folder / cell["file"]).is_file() for cell in subject["cells"]))

    def test_the_ending_is_that_of_what_the_file_is(self) -> None:
        (self.project / "art" / "photo.jpg").write_bytes(png(RED))  # a PNG called a JPEG
        opened = self.open(round_name=None, files=[str(self.project / "art" / "photo.jpg")])
        view = self.view(Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-"))
        self.assertEqual(view["subjects"][0]["original"], "original/p1.png")

    def test_when_only_some_of_the_pictures_are_compared_the_page_says_how_many(self) -> None:
        opened = self.open(round_name=None, files=[str(self.project / "art" / "potion.png"), str(self.project / "art" / "vial.png")], most=1)
        self.assertEqual(opened["notes"], ["only the first 1 of 2 pictures are compared (--most raises it, up to 24)"])
        self.assertEqual(self.view(Path(formats.read(opened["page_file"], "page")["answers"]).parent.parent.name.removeprefix("compare-"))["notes"], opened["notes"])


class SeveralAnswers(Collecting):
    def test_the_latest_answer_is_applied_last(self) -> None:
        first = self.send({"decision": "choose", "method": "average", "scope": "style"})  # the first page, answered first
        formats.write(self.style_file, "style", {"prompt": "flat colours", "pixel": {"size": {"height": 32}, "steps": {"reduce": True}, "methods": {"default": "grid"}}})
        later = self.send({"decision": "choose", "method": "dominant", "scope": "style"}, most=1)  # another comparison, opened afterwards, and answered later still
        stamps = {Path(formats.read(each["page_file"], "page")["answers"]).parent.parent.name: each for each in (first, later)}
        for opened, sent in ((first, "2026-03-02T10:00:09Z"), (later, "2026-03-02T10:00:01Z")):  # the order of the pages is not the order of the answers
            answers = Path(formats.read(opened["page_file"], "page")["answers"])
            formats.write(answers, "answers", {**formats.read(answers, "answers"), "sent": sent})
        self.assertEqual(len(stamps), 2)
        self.assertEqual([entry["sent"] for entry in methods.waiting(self.project, self.home)], ["2026-03-02T10:00:01Z", "2026-03-02T10:00:09Z"])
        methods.collect(self.project, home=self.home)
        self.assertEqual(self.collected_style()["default"], "average")  # the one sent last


if __name__ == "__main__":
    unittest.main()
