"""The checks of a project: what the commands of the rules find on a round, before a person sees it."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from keepcool import checks, formats, rounds, rules
from keepcool.checks import ChecksError

from .pictures_for_tests import BLUE, GREEN, RED, png

HEAD = "import json, os, sys\nfrom pathlib import Path\nfolder, rule, out = sys.argv[1:4]\n"


def writes(items: object) -> str:
    """The code of a command that says these items do not pass."""
    return f"json.dump({{'items': {items!r}}}, open(os.path.join(out, 'checks.json'), 'w'))\n"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # The checks of KeepCool that are on by default would add entries to every outcome here, and need the pixel art environment:
        # these tests are about the checks of commands. tests.test_ownchecks is about the others.
        patch = mock.patch.object(rules, "defaults", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "garden"
        self.home = self.root / "home"
        art = self.project / "art"
        art.mkdir(parents=True)
        for name, colour in (("rose.png", RED), ("tulip.png", BLUE), ("w1.png", RED), ("w2.png", GREEN), ("w3.png", BLUE)):
            (art / name).write_bytes(png(colour))
        formats.write(
            art / "sources.json",
            "sources",
            {
                "items": [
                    {"id": "rose", "subject": "rose", "file": "rose.png", "family": "plants"},
                    {"id": "tulip", "subject": "tulip", "file": "tulip.png", "family": "plants"},
                    {"id": "sway", "subject": "sway", "frames": [{"file": f"w{n}.png", "ms": 80} for n in (1, 2, 3)], "family": "plants"},
                ]
            },
        )
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        self.round = rounds.read(self.folder)["round"]
        self.commands: "dict[str, dict]" = {}

    def command(self, name: str, code: str) -> None:
        """A command of the project that runs this code, with the round, the rule and the folder to write in."""
        script = self.project / "tools" / f"{name}.py"
        script.parent.mkdir(exist_ok=True)
        script.write_text(HEAD + code, encoding="utf-8")
        self.commands[name] = {"run": [sys.executable, f"tools/{name}.py", "{round}", "{rule}", "{out}"]}
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": self.commands})

    def rule(self, command: str = "look", *, scope: "dict | None" = None, state: str = "active", acts: "dict | None" = None, text: str = "One flower.") -> str:
        made = rules.add(
            self.project,
            text=text,
            scope=scope or {"level": "project"},
            acts=acts or {"as": "check", "command": command},
            defect=f"defect {len(rules.load(self.project))}",
            origin="note",
            state=state,
        )
        return made["id"]

    def run_checks(self, allowed: object = lambda command: True) -> dict:
        return checks.run(self.project, self.round, allowed)  # type: ignore[arg-type]

    def one(self, outcome: dict, rule: str) -> dict:
        return next(entry for entry in outcome["checks"] if entry["rule"] == rule)

    def checked(self, command: str = "look", **options: object) -> dict:
        """A rule for this command, the checks run, and the entry of that rule."""
        name = self.rule(command, **options)  # type: ignore[arg-type]
        return self.one(self.run_checks(), name)

    def failed(self, code: str, *words: str) -> dict:
        """A command with this code, a rule for it, and a check that fails with these words, marking nothing."""
        self.command("look", code)
        name = self.rule()
        entry = self.one(self.run_checks(), name)
        self.assertEqual((entry["state"], entry["items"]), ("failed", {}), entry)
        for word in words:
            self.assertIn(word, entry["problem"])
        return entry


class Running(Case):
    def test_a_rule_that_marks_an_item_is_told_in_the_outcome_and_in_the_file(self) -> None:
        self.command("look", writes({"rose": "two flowers"}))
        name = self.rule()
        outcome = self.run_checks()
        self.assertEqual(outcome["round"], self.round)
        self.assertEqual(outcome["checks"], [{"rule": name, "command": "look", "state": "done", "items": {"rose": [{"text": "two flowers"}]}}])
        written = formats.read(self.folder / "checks.json", "checks")
        self.assertEqual((written["round"], written["at"], written["checks"]), (self.round, outcome["at"], outcome["checks"]))

    def test_a_mark_may_be_a_text_an_object_with_a_frame_or_a_list_of_both(self) -> None:
        self.command("look", writes({"rose": "plain", "sway": {"text": "it jumps", "frame": 2}, "tulip": ["first", {"text": "second"}]}))
        items = self.checked()["items"]
        self.assertEqual(items, {"rose": [{"text": "plain"}], "sway": [{"text": "it jumps", "frame": 2}], "tulip": [{"text": "first"}, {"text": "second"}]})

    def test_all_pass_is_an_empty_list_of_items(self) -> None:
        self.command("look", writes({}))
        entry = self.checked()
        self.assertEqual((entry["state"], entry["items"]), ("done", {}))
        self.assertNotIn("problem", entry)

    def test_an_item_with_no_marks_is_not_a_mark(self) -> None:
        self.command("look", writes({"rose": []}))
        self.assertEqual(self.checked()["items"], {})

    def test_the_command_gets_the_round_the_rule_and_a_folder_to_write_in(self) -> None:
        code = (
            "env = (os.environ['KEEPCOOL_ROUND'], os.environ['KEEPCOOL_RULE'], os.environ['KEEPCOOL_OUT'])\n"
            "seen = [Path(folder, 'round.json').is_file(), Path(folder, 'images').is_dir(), Path(out).is_dir(), os.listdir(out) == [], env == (folder, rule, out)]\n"
            "json.dump({'items': {'rose': json.dumps([rule, *seen])}}, open(os.path.join(out, 'checks.json'), 'w'))\n"
        )
        self.command("look", code)
        name = self.rule()
        text = self.one(self.run_checks(), name)["items"]["rose"][0]["text"]
        self.assertEqual(json.loads(text), [name, True, True, True, True, True])

    def test_the_folder_to_write_in_is_not_in_the_round_and_is_gone_afterwards(self) -> None:
        self.command(
            "look",
            "inside = Path(out).resolve().is_relative_to(Path(folder).resolve())\n"
            "Path(out, 'big.txt').write_text('x')\n"
            "json.dump({'items': {'rose': out, 'tulip': 'inside' if inside else 'elsewhere'}}, open(os.path.join(out, 'checks.json'), 'w'))\n",
        )
        before = sorted(path.name for path in self.folder.iterdir())
        marks = self.checked()["items"]
        self.assertEqual(marks["tulip"], [{"text": "elsewhere"}])
        self.assertFalse(Path(marks["rose"][0]["text"]).exists())
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), sorted(before + ["checks.json"]))
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").glob(".*")], [])

    def test_the_command_is_not_run_in_the_round_but_where_the_project_says(self) -> None:
        self.command("look", "json.dump({'items': {'rose': os.getcwd()}}, open(os.path.join(out, 'checks.json'), 'w'))\n")
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"look": {"run": [sys.executable, "look.py", "{round}", "{rule}", "{out}"], "cwd": "tools"}}})
        text = self.checked()["items"]["rose"][0]["text"]
        self.assertEqual(Path(text).resolve(), (self.project / "tools").resolve())

    def test_every_rule_runs_its_command_once_with_its_own_id(self) -> None:
        self.command("look", "json.dump({'items': {'rose': 'I am ' + rule}}, open(os.path.join(out, 'checks.json'), 'w'))\n")
        first, second = self.rule(), self.rule(text="Two.")
        outcome = self.run_checks()
        self.assertEqual([(entry["rule"], entry["items"]["rose"][0]["text"]) for entry in outcome["checks"]], [(first, f"I am {first}"), (second, f"I am {second}")])

    def test_a_rule_that_does_not_act_as_a_check_or_is_not_active_does_not_run(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule(acts={"as": "prompt", "prompt": "one flower"})
        self.rule(acts={"as": "guidance"}, text="Keep it calm.")
        self.rule(state="proposed", text="Proposed.")
        retired = self.rule(text="Retired.")
        rules.decide(self.project, retired, "retired")
        self.assertEqual(self.run_checks()["checks"], [])

    def test_a_rule_runs_only_if_it_holds_for_something_in_the_round(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule(scope={"level": "family", "name": "creatures"}, text="Other family.")
        self.rule(scope={"level": "subject", "name": "dragon"}, text="Other subject.")
        self.rule(scope={"level": "style", "name": "icons-16"}, text="Other style.")
        mine = [
            self.rule(scope={"level": "family", "name": "plants"}, text="Plants."),
            self.rule(scope={"level": "subject", "name": "rose"}, text="Roses."),
            self.rule(text="All."),
        ]
        self.assertEqual([entry["rule"] for entry in self.run_checks()["checks"]], [mine[2], mine[0], mine[1]])  # wider first

    def test_a_rule_of_a_subject_marks_only_items_of_that_subject(self) -> None:
        self.command("look", writes({"rose": "fine", "tulip": "not mine"}))
        name = self.rule(scope={"level": "subject", "name": "rose"})
        entry = self.one(self.run_checks(), name)
        self.assertEqual((entry["state"], entry["items"]), ("failed", {}))
        self.assertIn("tulip", entry["problem"])

    def test_a_rule_of_a_family_marks_items_of_the_family_and_the_whole_project_marks_any(self) -> None:
        self.command("look", writes({"rose": "a", "tulip": "b", "sway": "c"}))
        name = self.rule(scope={"level": "family", "name": "plants"})
        self.assertEqual(sorted(self.one(self.run_checks(), name)["items"]), ["rose", "sway", "tulip"])

    def test_what_is_drawn_by_a_command_is_checked_too(self) -> None:
        self.command("draw", "import shutil\nshutil.copy(Path(__file__).parent.parent / 'art' / 'rose.png', os.path.join(out, 'flower.png'))\n")
        self.command("look", writes({"flower": "drawn by code"}))
        folder = rounds.create(self.project, kind="verdict", source={"command": self.commands["draw"], "name": "draw", "family": "plants"}, allowed=lambda command: True)
        name = self.rule()
        outcome = checks.run(self.project, rounds.read(folder)["round"], lambda command: True)
        self.assertEqual(self.one(outcome, name)["items"], {"flower": [{"text": "drawn by code"}]})


class OneThatGoesWrong(Case):
    def test_a_command_that_is_not_approved_does_not_run_and_the_others_do(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.command("other", writes({"tulip": "y"}) + "Path(folder, 'ran').write_text('x')\n")
        first, second = self.rule("other", text="First."), self.rule("look", text="Second.")
        approved = {tuple(self.commands["look"]["run"])}
        outcome = self.run_checks(lambda command: tuple(command["run"]) in approved)
        self.assertEqual((self.one(outcome, first)["state"], self.one(outcome, second)["state"]), ("not approved", "done"))
        self.assertIn("approved", self.one(outcome, first)["problem"])
        self.assertEqual(self.one(outcome, first)["items"], {})
        self.assertFalse((self.folder / "ran").exists())

    def test_a_command_that_ends_badly_is_failed_with_what_it_said_and_the_others_run(self) -> None:
        self.command("look", "print('no brush found')\nsys.exit(3)\n")
        self.command("other", writes({"rose": "x"}))
        bad, good = self.rule("look", text="Bad."), self.rule("other", text="Good.")
        outcome = self.run_checks()
        self.assertEqual(self.one(outcome, bad)["state"], "failed")
        self.assertIn("ended with 3", self.one(outcome, bad)["problem"])
        self.assertIn("no brush found", self.one(outcome, bad)["problem"])
        self.assertEqual(self.one(outcome, good)["state"], "done")

    def test_a_command_that_cannot_start_is_failed(self) -> None:
        self.command("look", "")
        self.commands["look"]["run"][0] = "no-such-program-here"
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": self.commands})
        entry = self.checked()
        self.assertEqual(entry["state"], "failed")
        self.assertIn("no-such-program-here", entry["problem"])

    def test_a_command_that_the_project_does_not_declare_is_failed_and_named(self) -> None:
        self.command("other", "")
        entry = self.checked("look")
        self.assertEqual(entry["state"], "failed")
        self.assertIn('"look"', entry["problem"])

    def test_without_keepcool_json_the_command_is_not_declared_either(self) -> None:
        name = self.rule("look")
        entry = self.one(self.run_checks(), name)
        self.assertEqual((entry["state"], entry["command"]), ("failed", "look"))

    def test_a_command_that_wrote_nothing_is_missing_not_all_clear(self) -> None:
        self.command("look", "pass\n")
        entry = self.checked()
        self.assertEqual((entry["state"], entry["items"]), ("missing", {}))
        self.assertIn("checks.json", entry["problem"])

    def test_a_file_that_is_not_json_is_failed(self) -> None:
        self.failed("Path(out, 'checks.json').write_text('{oops')\n", "checks.json", "JSON")

    def test_a_file_that_is_not_text_is_failed(self) -> None:
        self.failed("Path(out, 'checks.json').write_bytes(b'\\xff\\xfe\\x00')\n", "checks.json")

    def test_a_file_that_is_a_folder_is_failed(self) -> None:
        self.failed("Path(out, 'checks.json').mkdir()\n", "checks.json")

    def test_a_file_that_is_too_big_is_failed(self) -> None:
        self.failed("Path(out, 'checks.json').write_text('{\"items\": {}, \"x\": \"' + 'a' * 6_000_000 + '\"}')\n", "too big")

    def test_what_is_not_the_shape_asked_for_is_failed_and_says_so(self) -> None:
        for code, words in (
            ("Path(out, 'checks.json').write_text('[1]')\n", ("object",)),
            ("Path(out, 'checks.json').write_text('{}')\n", ('"items"',)),
            (writes([]), ('"items"',)),
            (writes({"rose": 3}), ("rose",)),
            (writes({"rose": [3]}), ("rose",)),
            (writes({"rose": {"frame": 1}}), ("rose", "text")),
            (writes({"rose": ""}), ("rose", "text")),
            (writes({"rose": "   "}), ("rose", "text")),
            (writes({"rose": "x" * 301}), ("rose", "300")),
            (writes({"ghost": "x"}), ("ghost",)),
            (writes({"sway": {"text": "x", "frame": 3}}), ("sway", "frame")),
            (writes({"sway": {"text": "x", "frame": -1}}), ("sway", "frame")),
            (writes({"sway": {"text": "x", "frame": True}}), ("sway", "frame")),
            (writes({"sway": {"text": "x", "frame": 1.5}}), ("sway", "frame")),
            (writes({"sway": {"text": "x", "frame": "1"}}), ("sway", "frame")),
            (writes({"rose": {"text": "x", "frame": 0}}), ("rose", "frame")),
        ):
            with self.subTest(code=code):
                self.setUp()
                self.failed(code, *words)

    def test_a_mark_with_half_a_character_fails_its_check_only(self) -> None:
        self.command("look", writes({"rose": "two \ud800 flowers"}))
        self.command("other", writes({"rose": "fine"}))
        bad, good = self.rule("look"), self.rule("other")
        outcome = self.run_checks()  # it must not lose the checks of the other rule, or raise
        self.assertEqual(self.one(outcome, bad)["state"], "failed")
        self.assertIn("half a character", self.one(outcome, bad)["problem"])
        self.assertEqual(self.one(outcome, good)["state"], "done")
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], outcome["checks"])

    def test_a_checks_file_that_is_a_link_is_failed(self) -> None:
        with tempfile.TemporaryDirectory() as probe:
            try:
                (Path(probe) / "link").symlink_to(Path(probe))
            except (OSError, NotImplementedError):
                self.skipTest("this system makes no links without more rights")
        self.failed("Path(out, 'real.json').write_text('{\"items\": {}}')\nPath(out, 'checks.json').symlink_to('real.json')\n", "checks.json", "not a file")

    def test_one_wrong_mark_fails_the_whole_check_and_nothing_of_it_is_kept(self) -> None:
        entry = self.failed(writes({"rose": "fine", "ghost": "x"}), "ghost")
        self.assertEqual(entry["items"], {})

    def test_the_limits_of_what_is_asked_are_the_limits_of_what_is_taken(self) -> None:
        self.command("look", writes({"rose": "x" * 300, "tulip": "y", "sway": {"text": "z", "frame": 2}}))
        entry = self.checked()
        self.assertEqual((entry["state"], len(entry["items"]["rose"][0]["text"])), ("done", 300))
        self.assertEqual(entry["items"]["sway"], [{"text": "z", "frame": 2}])

    def test_a_frame_of_an_animation_from_the_first_to_the_last_is_a_frame(self) -> None:
        self.command("look", writes({"sway": [{"text": "a", "frame": 0}, {"text": "b", "frame": 2}]}))
        self.assertEqual(self.checked()["state"], "done")


class Again(Case):
    def test_run_again_it_replaces_the_file(self) -> None:
        self.command("look", writes({"rose": "x"}))
        name = self.rule()
        self.run_checks()
        self.command("look", writes({}))
        outcome = self.run_checks()
        written = formats.read(self.folder / "checks.json", "checks")
        self.assertEqual(written["checks"], [{"rule": name, "command": "look", "state": "done", "items": {}}])
        self.assertEqual(outcome["checks"], written["checks"])

    def test_a_check_that_fails_the_second_time_does_not_keep_the_marks_of_the_first(self) -> None:
        self.command("look", writes({"rose": "x"}))
        name = self.rule()
        self.run_checks()
        self.command("look", "pass\n")
        self.run_checks()
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"][0]["state"], "missing")
        self.assertEqual(checks.for_page(self.project, self.round), {})
        self.assertTrue(name)

    def test_with_no_rule_that_holds_the_file_says_so(self) -> None:
        outcome = self.run_checks()
        self.assertEqual(outcome["checks"], [])
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], [])

    def test_a_round_that_is_not_there_is_refused_and_nothing_is_written(self) -> None:
        for name in ("plants-77", "../x", "", "a/b"):
            with self.subTest(name=name):
                with self.assertRaises(ChecksError) as caught:
                    checks.run(self.project, name, lambda command: True)
                self.assertIn("no round", str(caught.exception))
        self.assertFalse((self.folder / "checks.json").exists())

    def test_nothing_else_of_the_round_is_changed(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule()
        before = {path.relative_to(self.folder).as_posix(): path.read_bytes() for path in self.folder.rglob("*") if path.is_file()}
        self.run_checks()
        after = {path.relative_to(self.folder).as_posix(): path.read_bytes() for path in self.folder.rglob("*") if path.is_file()}
        self.assertEqual(sorted(set(after) - set(before)), ["checks.json"])
        self.assertEqual({name: content for name, content in after.items() if name != "checks.json"}, before)


class ForThePage(Case):
    def test_the_marks_are_told_with_the_text_of_their_rule(self) -> None:
        self.command("look", writes({"rose": "two flowers", "sway": {"text": "it jumps", "frame": 1}}))
        self.rule(text="One flower.")
        self.run_checks()
        self.assertEqual(
            checks.for_page(self.project, self.round),
            {"rose": [{"text": "One flower: two flowers"}], "sway": [{"text": "One flower: it jumps", "frame": 1}]},
        )

    def test_the_numbers_that_led_to_a_mark_go_to_the_page_with_it(self) -> None:
        self.command("look", writes({"rose": {"text": "too loud", "measures": {"true_peak_dbfs": -0.1, "ceiling_dbtp": -1}}, "sway": "it jumps"}))
        self.rule(text="Quiet.")
        self.run_checks()
        self.assertEqual(
            checks.for_page(self.project, self.round),
            {"rose": [{"text": "Quiet: too loud", "measures": {"true_peak_dbfs": -0.1, "ceiling_dbtp": -1}}], "sway": [{"text": "Quiet: it jumps"}]},
        )

    def test_an_item_that_two_rules_mark_has_both_in_the_order_of_the_rules(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.command("other", writes({"rose": "y"}))
        self.rule("look", text="First.")
        self.rule("other", text="Second.")
        self.run_checks()
        self.assertEqual([mark["text"] for mark in checks.for_page(self.project, self.round)["rose"]], ["First: x", "Second: y"])

    def test_a_rule_that_is_no_longer_active_is_left_out(self) -> None:
        self.command("look", writes({"rose": "x"}))
        name = self.rule()
        self.run_checks()
        rules.decide(self.project, name, "retired")
        self.assertEqual(checks.for_page(self.project, self.round), {})

    def test_checks_that_did_not_come_out_mark_nothing(self) -> None:
        self.command("look", "pass\n")
        self.rule()
        self.run_checks(lambda command: False)
        self.assertEqual(checks.for_page(self.project, self.round), {})

    def test_marks_of_a_check_that_failed_are_not_shown(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule()
        self.run_checks()
        stored = formats.read(self.folder / "checks.json", "checks")
        for state in ("failed", "missing", "not approved"):
            with self.subTest(state=state):
                stored["checks"][0]["state"] = state
                formats.write(self.folder / "checks.json", "checks", stored)
                self.assertEqual(checks.for_page(self.project, self.round), {})

    def test_the_checks_of_another_round_are_not_shown_as_these(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule()
        self.run_checks()
        stored = formats.read(self.folder / "checks.json", "checks")
        formats.write(self.folder / "checks.json", "checks", {**stored, "round": "other-01"})
        with self.assertRaisesRegex(ChecksError, "other-01"):
            checks.for_page(self.project, self.round)

    def test_without_a_file_there_is_nothing_to_tell(self) -> None:
        self.assertEqual(checks.for_page(self.project, self.round), {})

    def test_a_file_that_is_damaged_is_told_and_not_taken_for_all_clear(self) -> None:
        (self.folder / "checks.json").write_text("{oops", encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            checks.for_page(self.project, self.round)

    def test_the_marks_are_what_the_page_wants(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule()
        self.run_checks()
        from keepcool import pages

        pages.build(self.project, self.folder, title="Plants", checks=checks.for_page(self.project, self.round))
        self.assertEqual(formats.read(self.folder / "data.json", "view")["checks"], {"rose": [{"text": "One flower: x"}]})


class Holding(Case):
    def test_the_rules_that_hold_are_told_with_how_they_act_and_what_they_hold_for(self) -> None:
        self.command("look", "")
        check = self.rule("look", text="Check.", scope={"level": "subject", "name": "rose"})
        prompt = self.rule(acts={"as": "prompt", "prompt": "one flower"}, text="Prompt.")
        guidance = self.rule(acts={"as": "guidance"}, text="Guidance.", scope={"level": "family", "name": "plants"})
        self.rule(text="Other.", scope={"level": "family", "name": "creatures"})
        self.rule(text="Proposed.", state="proposed")
        found = checks.holding(self.project, self.round)
        self.assertEqual([(rule["id"], rule["how"]) for rule in found], [(prompt, "prompt"), (guidance, "guidance"), (check, "check")])
        self.assertEqual(found[2]["items"], ["rose"])
        self.assertEqual(found[2]["command"], "look")
        self.assertEqual(found[0]["items"], ["rose", "tulip", "sway"])
        self.assertEqual((found[0]["text"], found[2]["scope"]), ("Prompt.", {"level": "subject", "name": "rose"}))

    def test_an_item_without_a_subject_is_judged_by_its_style_and_family_only(self) -> None:
        self.command("look", "")
        self.rule("look", text="Whole.")
        self.rule("look", text="Of a subject.", scope={"level": "subject", "name": "rose"})
        document = json.loads((self.folder / "round.json").read_text(encoding="utf-8"))
        del document["items"][0]["subject"]
        (self.folder / "round.json").write_text(json.dumps(document), encoding="utf-8")
        found = checks.holding(self.project, self.round)
        self.assertEqual([(rule["text"], rule["items"]) for rule in found], [("Whole.", ["rose", "tulip", "sway"])])

    def test_no_rule_no_list(self) -> None:
        self.assertEqual(checks.holding(self.project, self.round), [])


class Command(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = checks.main(["--project", str(self.project), "--home", str(self.home), *arguments])
        return code, out.getvalue(), err.getvalue()

    def approve(self, *names: str) -> None:
        entries = [{"project": str(self.project), "run": self.commands[name]["run"], "cwd": ".", "state": "approved", "at": formats.timestamp()} for name in names]
        formats.write(self.home / "approved.json", "approved", {"commands": entries})

    def test_the_outcome_is_printed_and_the_exit_code_is_zero_when_all_came_out(self) -> None:
        self.command("look", writes({"rose": "x"}))
        name = self.rule()
        self.approve("look")
        code, out, err = self.run_main("--round", self.round)
        self.assertEqual((code, err), (0, ""))
        printed = json.loads(out)
        self.assertEqual((printed["round"], printed["checks"][0]["rule"], printed["checks"][0]["items"]), (self.round, name, {"rose": [{"text": "x"}]}))
        self.assertTrue((self.folder / "checks.json").is_file())

    def test_a_command_that_nobody_approved_is_one_that_did_not_come_out(self) -> None:
        self.command("look", writes({"rose": "x"}))
        self.rule()
        code, out, _ = self.run_main("--round", self.round)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["checks"][0]["state"], "not approved")

    def test_a_check_that_fails_gives_exit_one_and_the_others_are_still_told(self) -> None:
        self.command("look", "sys.exit(2)\n")
        self.command("other", writes({}))
        self.rule("look", text="A.")
        self.rule("other", text="B.")
        self.approve("look", "other")
        code, out, err = self.run_main("--round", self.round)
        self.assertEqual((code, [entry["state"] for entry in json.loads(out)["checks"]]), (1, ["failed", "done"]))
        self.assertIn("keepcool: the check of r-001 (look) is failed", err)
        self.assertNotIn("r-002", err)

    def test_no_rules_is_not_a_problem(self) -> None:
        code, out, _ = self.run_main("--round", self.round)
        self.assertEqual((code, json.loads(out)["checks"]), (0, []))

    def test_what_is_wrong_is_said_in_one_line(self) -> None:
        for arguments in (("--round", "plants-77"), ("--round", "../x")):
            with self.subTest(arguments=arguments):
                code, out, err = self.run_main(*arguments)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("keepcool: "), err)
                self.assertEqual(err.count("\n"), 1)

    def test_the_rules_are_listed_without_running_anything(self) -> None:
        self.command("look", "Path(folder, 'ran').write_text('x')\n")
        name = self.rule(text="One flower.")
        code, out, _ = self.run_main("--round", self.round, "--rules")
        self.assertEqual(code, 0)
        listed = json.loads(out)
        self.assertEqual([(rule["id"], rule["text"], rule["how"]) for rule in listed], [(name, "One flower.", "check")])
        self.assertEqual(listed[0]["items"], ["rose", "tulip", "sway"])
        self.assertFalse((self.folder / "ran").exists())
        self.assertFalse((self.folder / "checks.json").exists())

    def test_a_round_is_needed(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            checks.main(["--project", str(self.project)])

    def test_the_door_knows_the_command(self) -> None:
        import subprocess

        door = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"
        for rule in rules.accept_starter(self.project, [entry["starter"] for entry in rules.starter("en") if entry["default"]]):
            rules.decide(self.project, rule["id"], "retired")  # the process of the door does not see the patch of defaults(): the project switches them off
        done = subprocess.run([sys.executable, str(door), "check", "--project", str(self.project), "--home", str(self.home), "--round", self.round], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual((done.returncode, json.loads(done.stdout)["checks"]), (0, []))


PLUGIN = Path(__file__).resolve().parent.parent / "plugin"


def front_matter(path: Path) -> "dict[str, str]":
    """The first block of a Markdown file, between two lines of dashes, as name and text."""
    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[0] == "---", "the file must start with a block of dashes"
    end = lines.index("---", 1)
    found = {}
    for line in lines[1:end]:
        name, _, value = line.partition(": ")
        found[name] = value
    return found


class Texts(unittest.TestCase):
    """The agent and the skill are texts that Claude Code reads: what they name must be there."""

    def test_the_agent_is_a_file_that_claude_code_reads(self) -> None:
        agent = front_matter(PLUGIN / "agents" / "kc-reviewer.md")
        self.assertEqual(set(agent), {"name", "description", "tools", "model"})
        self.assertEqual((agent["name"], agent["model"]), ("kc-reviewer", "sonnet"))
        self.assertEqual(agent["tools"].split(", "), ["Read", "Bash", "Glob", "Grep"])

    def test_a_colon_in_a_description_that_is_not_quoted_would_break_the_file(self) -> None:
        for path in ((PLUGIN / "agents" / "kc-reviewer.md"), (PLUGIN / "skills" / "kc-review" / "SKILL.md")):
            with self.subTest(file=path.name):
                for name, value in front_matter(path).items():
                    if not value.startswith('"'):
                        self.assertNotIn(": ", value, f"{name} has a colon and a space and is not quoted")
                    else:
                        self.assertTrue(value.endswith('"') and '"' not in value[1:-1], f"{name} is not quoted well")

    def test_the_agent_asks_for_what_the_command_gives(self) -> None:
        text = (PLUGIN / "agents" / "kc-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("check --project <project> --round <round> --rules", text)
        for word in ("item", "rule", "wrong", "frame"):
            self.assertIn(f'"{word}"', text)

    def test_the_commands_the_skill_calls_are_in_the_door_and_take_the_options_it_gives(self) -> None:
        import importlib.util
        import re

        from keepcool import rounds

        text = (PLUGIN / "skills" / "kc-review" / "SKILL.md").read_text(encoding="utf-8")
        spec = importlib.util.spec_from_file_location("door", PLUGIN / "kc.py")
        assert spec is not None and spec.loader is not None
        door = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(door)
        for name in set(re.findall(r'kc\.py" (\w+)', text)):
            self.assertIn(name, door.COMMANDS)
        for option in ("--replaces", "--redone", "--how"):
            self.assertIn(option, text)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            rounds.main(["--help"])
        for option in ("--replaces", "--redone", "--how"):
            self.assertIn(option, out.getvalue())


if __name__ == "__main__":
    unittest.main()
