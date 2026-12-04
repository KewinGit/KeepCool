"""The checks of KeepCool itself as rules: how a rule names one, the starter rules that are on by default, and how a round runs them.

Nothing here needs Pillow or numpy: the environment of the pixel art chain is replaced by an answer made up on the spot. What the checks find
in frames is tested in test_framechecks.py.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import checks, formats, ownchecks, pixel, rounds, rules, setup

from .pictures_for_tests import BLUE, GREEN, RED, png

DEFAULT_KEYS = ["frames-silhouette-jump", "frames-colours", "frames-stray-pixels"]
SOUND_KEYS = ["sounds-clipping", "sounds-near-silence", "sounds-dc-offset", "sounds-long-silence", "sounds-provenance"]  # on by default too, for sounds only (see test_soundchecks.py)


def own(name: str, **parameters: object) -> dict:
    return {"as": "check", "keepcool": name, **({"with": parameters} if parameters else {})}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "garden"
        self.home = self.root / "home"
        art = self.project / "art"
        art.mkdir(parents=True)
        for name, colour in (("rose.png", RED), ("w1.png", RED), ("w2.png", GREEN), ("w3.png", BLUE)):
            (art / name).write_bytes(png(colour))
        formats.write(
            art / "sources.json",
            "sources",
            {
                "items": [
                    {"id": "rose", "subject": "rose", "file": "rose.png", "family": "plants"},
                    {"id": "sway", "subject": "sway", "frames": [{"file": f"w{n}.png", "ms": 80} for n in (1, 2, 3)], "family": "plants", "style": "tiny"},
                ]
            },
        )
        formats.write(self.project / "keepcool" / "styles" / "tiny.json", "style", {"prompt": "tiny", "palette": ["#ff0000", "#0f0"]})
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        self.round = rounds.read(self.folder)["round"]

    def rule(self, acts: dict, *, state: str = "active", scope: "dict | None" = None, text: str = "A rule.") -> str:
        return rules.add(self.project, text=text, scope=scope or {"level": "project"}, acts=acts, defect=f"defect {len(rules.load(self.project))}", origin="note", state=state)["id"]

    def run_with(self, answer: object) -> "tuple[dict, list[dict]]":
        """The checks run with a made-up environment that answers this (a function of the job, or the answer); the outcome, and the jobs it was given."""
        jobs: "list[dict]" = []

        def environment(job: dict, home: object = None) -> dict:
            jobs.append(job)
            return answer(job) if callable(answer) else answer  # type: ignore[operator]

        with mock.patch.object(pixel, "run_own_checks", side_effect=environment):
            return checks.run(self.project, self.round, lambda command: True, self.home), jobs

    @staticmethod
    def entry(outcome: dict, rule: str) -> dict:
        return next(each for each in outcome["checks"] if each["rule"] == rule)


class Naming(unittest.TestCase):
    def problems(self, acts: dict) -> "list[str]":
        return formats.acts_problems(acts)

    def test_a_rule_names_a_check_of_keepcool_with_parameters(self) -> None:
        for acts in (own("silhouette-jump"), own("silhouette-jump", shift=0.3, overlap=0.4), own("ground", row=15), own("mirror", pairs=[["knight-right", "knight-left"]], tolerance=0.1), own("colours", most_colours=16), own("stray-pixels", size=3)):
            with self.subTest(acts=acts):
                self.assertEqual(self.problems(acts), [])

    def test_exactly_one_of_a_command_and_a_check_of_keepcool(self) -> None:
        self.assertEqual(self.problems({"as": "check", "command": "look"}), [])
        for acts in ({"as": "check"}, {"as": "check", "command": "look", "keepcool": "ground"}, {"as": "check", "command": "look", "with": {}}):
            with self.subTest(acts=acts):
                self.assertTrue(self.problems(acts))

    def test_a_name_that_is_not_a_check_is_refused_and_the_names_are_told(self) -> None:
        said = " ".join(self.problems(own("shimmer")))
        for name in ownchecks.REGISTRY:
            self.assertIn(name, said)
        for name in (None, 3, "", " "):
            self.assertTrue(self.problems({"as": "check", "keepcool": name}))

    def test_parameters_that_are_not_the_ones_of_the_check_or_out_of_range_are_refused(self) -> None:
        for acts in (
            own("stray-pixels", shift=1),
            own("silhouette-jump", shift=0),
            own("silhouette-jump", overlap=1.5),
            own("silhouette-jump", shift=True),
            own("colours", most_colours=2.5),
            own("colours", most_colours=0),
            own("stray-pixels", size="2"),
            own("ground", row=-1),
            own("ground", row=True),
            own("mirror", pairs=[], tolerance=0.1),
            own("mirror", pairs=[["a", "a"]]),
            own("mirror", pairs=[["a"]]),
            own("mirror", pairs="a,b"),
            own("mirror", pairs=[["a", ""]]),
            {"as": "check", "keepcool": "colours", "with": [1]},
        ):
            with self.subTest(acts=acts):
                self.assertTrue(self.problems(acts))

    def test_what_has_no_default_must_be_given(self) -> None:
        self.assertIn("pairs", " ".join(self.problems({"as": "check", "keepcool": "mirror"})))
        self.assertIn("row", " ".join(self.problems({"as": "check", "keepcool": "ground", "with": {}})))

    def test_a_rule_file_with_such_a_rule_is_version_2_and_a_version_1_file_is_still_read(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "rules.json"
        rule = {"id": "r-001", "text": "t", "state": "active", "scope": {"level": "project"}, "acts": own("ground", row=3), "defect": "d", "evidence": [], "origin": "note", "created": "2026-01-31T09:00:00Z", "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}]}
        formats.write(path, "rules", {"rules": [rule]})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], 2)  # written as the oldest version that says it: a file with no kinds is not version 3
        old = {"format": "keepcool/rules", "version": 1, "rules": [{**rule, "acts": {"as": "check", "command": "look"}}]}
        path.write_text(json.dumps(old), encoding="utf-8")
        self.assertEqual(formats.read(path, "rules")["version"], 3)  # read as the current one
        self.assertEqual(formats.read(path, "rules")["rules"][0]["acts"], {"as": "check", "command": "look"})

    def test_a_checks_file_of_version_1_is_still_read(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "checks.json"
        path.write_text(json.dumps({"format": "keepcool/checks", "version": 1, "round": "r", "at": "2026-01-31T09:00:00Z", "checks": []}), encoding="utf-8")
        self.assertEqual(formats.read(path, "checks")["version"], 2)
        with self.assertRaises(formats.FormatError):
            formats.write(path, "checks", {"round": "r", "at": "2026-01-31T09:00:00Z", "checks": [{"rule": "r-001", "command": "keepcool:ground", "state": "sleeping", "items": {}}]})


class Defaults(Case):
    def test_a_project_with_no_rules_has_the_three_checks_on_by_default(self) -> None:
        found = rules.defaults(self.project)
        self.assertEqual([rule["starter"] for rule in found], DEFAULT_KEYS + SOUND_KEYS)
        self.assertEqual({rule["acts"]["keepcool"] for rule in found if "kinds" not in rule}, {"silhouette-jump", "colours", "stray-pixels"})
        self.assertEqual({tuple(rule["kinds"]) for rule in found if "kinds" in rule}, {("audio",)})
        for rule in found:
            self.assertEqual((rule["state"], rule["scope"], rule["id"]), ("active", {"level": "project"}, f"starter-{rule['starter']}"))
        self.assertEqual(rules.load(self.project), [])  # nothing is written

    def test_the_other_checks_and_the_prompt_rules_are_not_on_by_default(self) -> None:
        self.assertEqual({entry["starter"] for entry in rules.starter("en") if entry["default"]}, set(DEFAULT_KEYS + SOUND_KEYS))

    def test_a_rule_with_the_key_in_any_state_is_the_decision_of_the_project(self) -> None:
        for state, after in (("active", None), ("proposed", None), ("rejected", None), ("active", "retired")):
            with self.subTest(state=state, after=after):
                folder = tempfile.TemporaryDirectory()
                self.addCleanup(folder.cleanup)
                project = Path(folder.name)
                made = rules.add(project, text="mine", scope={"level": "project"}, acts=own("colours", most_colours=8), defect="d", origin="starter", state=state)
                path = project / "keepcool" / "rules.json"
                document = json.loads(path.read_text(encoding="utf-8"))
                document["rules"][0]["starter"] = "frames-colours"
                path.write_text(json.dumps(document), encoding="utf-8")
                if after:
                    rules.decide(project, made["id"], after)
                self.assertEqual([rule["starter"] for rule in rules.defaults(project)], ["frames-silhouette-jump", "frames-stray-pixels", *SOUND_KEYS])

    def test_accepting_one_gives_the_project_a_rule_of_its_own_that_is_then_changed_or_retired(self) -> None:
        added = rules.accept_starter(self.project, ["frames-colours"])
        self.assertEqual((len(added), added[0]["acts"], added[0]["state"]), (1, {"as": "check", "keepcool": "colours"}, "active"))
        self.assertEqual([rule["starter"] for rule in rules.defaults(self.project)], ["frames-silhouette-jump", "frames-stray-pixels", *SOUND_KEYS])
        rules.decide(self.project, added[0]["id"], "retired")
        self.assertEqual(len(rules.defaults(self.project)), 2 + len(SOUND_KEYS))
        self.assertEqual(rules.accept_starter(self.project, ["frames-colours"]), [])  # taken once: it is not brought back

    def test_the_text_is_in_the_language_of_the_project(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it"}})
        italian = {entry["starter"]: entry["text"] for entry in rules.starter("it")}
        self.assertEqual(rules.defaults(self.project)[0]["text"], italian["frames-silhouette-jump"])

    def test_setup_lists_them_as_taken_and_says_whether_the_project_has_a_rule_for_them(self) -> None:
        listed = {entry["key"]: entry for entry in setup.starter(self.project)}
        for key in DEFAULT_KEYS + SOUND_KEYS:
            self.assertEqual((listed[key]["accepted"], listed[key]["default"], listed[key]["in_rules"]), (True, True, False))
        self.assertEqual((listed["one-subject"]["accepted"], listed["one-subject"]["default"]), (False, False))
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {})
        setup.accept(self.project, ["frames-colours"])
        again = {entry["key"]: entry for entry in setup.starter(self.project)}
        self.assertEqual((again["frames-colours"]["in_rules"], again["frames-colours"]["accepted"]), (True, True))

    def test_setup_says_whether_each_is_on_a_retired_one_is_off(self) -> None:
        on = lambda: {entry["key"]: entry["on"] for entry in setup.starter(self.project)}  # noqa: E731
        self.assertEqual([key for key, value in on().items() if value], DEFAULT_KEYS + SOUND_KEYS)
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {})
        added = setup.accept(self.project, ["frames-colours", "one-subject"])
        self.assertTrue(on()["frames-colours"] and on()["one-subject"])
        for rule in added:
            rules.decide(self.project, rule["id"], "retired")
        self.assertEqual((on()["frames-colours"], on()["one-subject"]), (False, False))
        self.assertTrue(on()["frames-stray-pixels"])
        self.assertEqual(next(entry for entry in setup.starter(self.project) if entry["key"] == "frames-colours")["accepted"], True)

    def test_deciding_on_a_default_that_is_not_taken_says_how_to_change_it(self) -> None:
        with self.assertRaises(rules.RulesError) as caught:
            rules.decide(self.project, "starter-frames-colours", "retired")
        self.assertIn("setup accept --rule frames-colours", str(caught.exception))
        self.assertNotIn("there is no rule", str(caught.exception))
        with self.assertRaisesRegex(rules.RulesError, "there is no rule"):
            rules.decide(self.project, "r-077", "retired")

    def test_the_rule_file_for_people_does_not_list_what_is_not_in_the_file(self) -> None:
        self.rule(own("ground", row=3), text="Feet on the ground.")
        text = rules.readable(rules.load(self.project), "en")
        self.assertIn('check "ground" of KeepCool', text)
        self.assertNotIn("silhouette", text)


class Holding(Case):
    def test_the_defaults_hold_for_animations_only(self) -> None:
        held = {rule["id"]: rule for rule in checks.holding(self.project, self.round)}
        self.assertEqual(sorted(held), sorted(f"starter-{key}" for key in DEFAULT_KEYS))
        for rule in held.values():
            self.assertEqual((rule["items"], rule["how"], rule["default"]), (["sway"], "check", True))
            self.assertIn("keepcool", rule)
            self.assertNotIn("command", rule)

    def test_a_round_with_no_animation_has_no_check_of_keepcool_and_needs_no_environment(self) -> None:
        art = self.project / "stills"
        art.mkdir()
        (art / "a.png").write_bytes(png(RED))
        round_folder = rounds.create(self.project, kind="choose", source={"folder": "stills"}, family="plants")
        name = rounds.read(round_folder)["round"]
        self.assertEqual(checks.holding(self.project, name), [])
        with mock.patch.object(pixel, "run_own_checks", side_effect=AssertionError("nothing to run")):
            self.assertEqual(checks.run(self.project, name, lambda command: True, self.home)["checks"], [])

    def test_a_retired_default_does_not_hold(self) -> None:
        for rule in rules.accept_starter(self.project, ["frames-colours"]):
            rules.decide(self.project, rule["id"], "retired")
        self.assertNotIn("colours", [rule.get("keepcool") for rule in checks.holding(self.project, self.round)])

    def test_the_scope_of_a_rule_of_keepcool_is_kept(self) -> None:
        other = self.rule(own("ground", row=9), scope={"level": "subject", "name": "rose"})
        mine = self.rule(own("ground", row=9), scope={"level": "subject", "name": "sway"})
        held = {rule["id"]: rule["items"] for rule in checks.holding(self.project, self.round)}
        self.assertNotIn(other, held)  # a rose is not an animation
        self.assertEqual(held[mine], ["sway"])


class Running(Case):
    def setUp(self) -> None:
        super().setUp()
        self.keys = [f"starter-{key}" for key in DEFAULT_KEYS]

    def test_all_the_checks_of_keepcool_of_a_round_are_one_call_into_the_environment(self) -> None:
        self.rule(own("ground", row=9))
        self.rule(own("mirror", pairs=[["sway", "other"]]))
        outcome, jobs = self.run_with(lambda job: {"results": [{"rule": request["rule"], "items": {}} for request in job["requests"]]})
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(jobs[0]["requests"]), 5)
        self.assertEqual([entry["state"] for entry in outcome["checks"]], ["done"] * 5)
        self.assertEqual({entry["command"] for entry in outcome["checks"]}, {"keepcool:silhouette-jump", "keepcool:colours", "keepcool:stray-pixels", "keepcool:ground", "keepcool:mirror"})

    def test_the_job_has_the_frames_of_the_animations_the_parameters_and_the_palette_of_the_style(self) -> None:
        made = self.rule(own("ground", row=9))
        _, jobs = self.run_with({"results": []})
        job = jobs[0]
        self.assertEqual(list(job["animations"]), ["sway"])
        one = job["animations"]["sway"]
        self.assertEqual((one["subject"], one["palette"]), ("sway", [[255, 0, 0], [0, 255, 0]]))
        self.assertEqual(len(one["frames"]), 3)
        for path in one["frames"]:
            self.assertTrue(Path(path).is_file())
            self.assertIn(self.folder.resolve(), Path(path).parents)
        request = next(each for each in job["requests"] if each["rule"] == made)
        self.assertEqual(request, {"rule": made, "check": "ground", "with": {"row": 9}, "items": ["sway"]})

    def test_a_style_without_a_palette_or_that_cannot_be_read_gives_none(self) -> None:
        formats.write(self.project / "keepcool" / "styles" / "tiny.json", "style", {"prompt": "tiny"})
        _, jobs = self.run_with({"results": []})
        self.assertIsNone(jobs[0]["animations"]["sway"]["palette"])
        (self.project / "keepcool" / "styles" / "tiny.json").write_text("{", encoding="utf-8")
        _, jobs = self.run_with({"results": []})
        self.assertIsNone(jobs[0]["animations"]["sway"]["palette"])

    def test_marks_come_back_as_those_of_a_command_and_are_written_in_checks_json(self) -> None:
        key = self.keys[0]
        outcome, _ = self.run_with({"results": [{"rule": key, "items": {"sway": [{"text": "the silhouette moves 9 px between frames 1 and 2", "frame": 2}]}}]})
        self.assertEqual(self.entry(outcome, key), {"rule": key, "command": "keepcool:silhouette-jump", "state": "done", "items": {"sway": [{"text": "the silhouette moves 9 px between frames 1 and 2", "frame": 2}]}})
        written = formats.read(self.folder / "checks.json", "checks")
        self.assertEqual(written["checks"], outcome["checks"])
        shown = checks.for_page(self.project, self.round)
        self.assertEqual(len(shown["sway"]), 1)
        self.assertEqual(shown["sway"][0]["frame"], 2)
        self.assertTrue(shown["sway"][0]["text"].startswith("The silhouette of an animation does not jump between neighbouring frames: the silhouette moves"))

    def test_a_mark_that_is_not_sound_fails_that_check_only(self) -> None:
        bad, fine = self.keys[0], self.keys[1]
        outcome, _ = self.run_with(
            {"results": [{"rule": bad, "items": {"sway": [{"text": "x", "frame": 3}]}}, {"rule": fine, "items": {"sway": [{"text": "y", "frame": 0}]}}, {"rule": self.keys[2], "items": {"rose": ["z"]}}]}
        )
        self.assertEqual((self.entry(outcome, bad)["state"], self.entry(outcome, bad)["items"]), ("failed", {}))
        self.assertIn("frame 3", self.entry(outcome, bad)["problem"])
        self.assertEqual(self.entry(outcome, fine)["state"], "done")
        self.assertEqual(self.entry(outcome, self.keys[2])["state"], "failed")  # an item that is not an animation of the rule

    def test_a_request_that_could_not_be_run_is_a_failed_check_with_its_reason(self) -> None:
        outcome, _ = self.run_with({"results": [{"rule": self.keys[0], "items": {}, "problem": "sway: w1.png cannot be read"}]})
        self.assertEqual((self.entry(outcome, self.keys[0])["state"], self.entry(outcome, self.keys[0])["problem"]), ("failed", "sway: w1.png cannot be read"))
        self.assertEqual(self.entry(outcome, self.keys[1])["state"], "failed")  # no answer for it at all
        self.assertIn("did not answer", self.entry(outcome, self.keys[1])["problem"])

    def test_without_the_environment_each_check_is_not_run_and_says_why_and_how_to_set_it_up(self) -> None:
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)  # no environment in this home
        self.assertEqual([entry["state"] for entry in outcome["checks"]], ["not run"] * 3)
        for entry in outcome["checks"]:
            self.assertEqual(entry["items"], {})
            self.assertIn("pixel setup", entry["problem"])
            self.assertIn("pixel use", entry["problem"])
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], outcome["checks"])
        self.assertEqual(checks.for_page(self.project, self.round), {})

    def test_an_environment_that_cannot_run_the_job_is_not_run_if_it_is_not_usable_and_failed_if_it_said_no(self) -> None:
        with mock.patch.object(pixel, "run_own_checks", side_effect=pixel.PixelError("x could not start")), mock.patch.object(pixel, "status", return_value={"ready": False}):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual({entry["state"] for entry in outcome["checks"]}, {"not run"})
        with mock.patch.object(pixel, "run_own_checks", side_effect=pixel.PixelError("job refused")), mock.patch.object(pixel, "status", return_value={"ready": True}):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual({(entry["state"], entry["problem"]) for entry in outcome["checks"]}, {("failed", "job refused")})

    def test_the_checks_of_commands_run_next_to_those_of_keepcool_whatever_happens_to_them(self) -> None:
        script = self.project / "tools" / "look.py"
        script.parent.mkdir()
        script.write_text("import json, os, sys\njson.dump({'items': {'rose': 'two flowers'}}, open(os.path.join(sys.argv[1], 'checks.json'), 'w'))\n", encoding="utf-8")
        import sys

        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"look": {"run": [sys.executable, "tools/look.py", "{out}"]}}})
        made = self.rule({"as": "check", "command": "look"})
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)  # the environment is not there
        self.assertEqual(self.entry(outcome, made)["state"], "done")
        self.assertEqual(self.entry(outcome, made)["items"], {"rose": [{"text": "two flowers"}]})
        self.assertEqual([entry["state"] for entry in outcome["checks"] if entry["rule"] != made], ["not run"] * 3)

    def main(self, *more: str) -> "tuple[int, str, str]":
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = checks.main(["--project", str(self.project), "--home", str(self.home), "--round", self.round, *more])
        return code, out.getvalue(), err.getvalue()

    def test_the_rules_that_hold_say_which_are_checks_of_keepcool_and_which_are_on_by_default(self) -> None:
        code, out, _ = self.main("--rules")
        self.assertEqual((code, [(rule["keepcool"], rule["default"]) for rule in json.loads(out)]), (0, [("silhouette-jump", True), ("colours", True), ("stray-pixels", True)]))

    def test_defaults_that_could_not_run_are_not_a_failure_and_one_line_says_so(self) -> None:
        code, out, err = self.main()
        self.assertEqual(code, 0)
        self.assertEqual([entry["state"] for entry in json.loads(out)["checks"]], ["not run"] * 3)  # checks.json still tells each
        self.assertEqual(err.strip().splitlines(), ["keepcool: 3 checks of KeepCool that are on by default did not run: the pixel-art environment is not set up (python kc.py pixel setup)"])

    def test_a_check_the_project_took_that_could_not_run_is_a_failure_as_before(self) -> None:
        taken = rules.accept_starter(self.project, ["frames-colours"])[0]["id"]
        code, out, err = self.main()
        self.assertEqual(code, 1)
        self.assertIn(f"the check of {taken} (keepcool:colours) is not run", err)
        self.assertIn("2 checks of KeepCool that are on by default did not run", err)
        self.assertNotIn("starter-frames-colours", err)
        explicit = self.rule(own("ground", row=3))
        self.assertIn(explicit, self.main()[2])

    def two_animations(self) -> "tuple[Path, str]":
        art = self.project / "pair"
        art.mkdir()
        for name, colour in (("a1.png", RED), ("a2.png", GREEN), ("b1.png", RED), ("b2.png", GREEN)):
            (art / name).write_bytes(png(colour))
        formats.write(art / "sources.json", "sources", {"items": [{"id": "odd", "subject": "odd", "frames": [{"file": "a1.png", "ms": 80}, {"file": "a2.png", "ms": 80}], "family": "plants"}, {"id": "fine", "subject": "fine", "frames": [{"file": "b1.png", "ms": 80}, {"file": "b2.png", "ms": 80}], "family": "plants"}]})
        folder = rounds.create(self.project, kind="choose", source={"folder": "pair"}, family="plants")
        return folder, rounds.read(folder)["round"]

    def test_an_animation_that_cannot_be_looked_at_is_a_problem_of_its_item_and_the_marks_of_the_others_stay(self) -> None:
        folder, name = self.two_animations()

        def environment(job: dict, home: object = None) -> dict:
            return {"results": [{"rule": each["rule"], "items": {"fine": [{"text": "x", "frame": 1}]}, "problems": {"odd": "odd: a2.png cannot be read (broken)"}} for each in job["requests"]]}

        with mock.patch.object(pixel, "run_own_checks", side_effect=environment):
            outcome = checks.run(self.project, name, lambda command: True, self.home)
        for entry in outcome["checks"]:
            self.assertEqual((entry["state"], list(entry["items"])), ("done", ["fine"]), entry)
            self.assertEqual(entry["problem"], "odd: a2.png cannot be read (broken)")  # the name of the item once, not twice
        self.assertEqual(checks.for_page(self.project, name)["fine"][0]["frame"], 1)

    def test_a_frame_deleted_after_the_round_was_made_is_a_problem_of_that_item_and_not_a_silent_drop(self) -> None:
        folder, name = self.two_animations()
        deleted = next(item["frames"][1]["file"] for item in rounds.read(folder)["items"] if item["id"] == "odd")
        (folder / deleted).unlink()
        seen = []

        def environment(job: dict, home: object = None) -> dict:
            seen.append(sorted(job["animations"]))
            return {"results": [{"rule": each["rule"], "items": {"fine": [{"text": "x"}]}} for each in job["requests"]]}

        with mock.patch.object(pixel, "run_own_checks", side_effect=environment):
            outcome = checks.run(self.project, name, lambda command: True, self.home)
        self.assertEqual(seen, [["fine"]])
        for entry in outcome["checks"]:
            self.assertEqual((entry["state"], list(entry["items"])), ("done", ["fine"]))
            self.assertIn("odd: the frame", entry["problem"])
            self.assertIn(Path(deleted).name, entry["problem"])


class Versions(unittest.TestCase):
    """A file is written in the oldest version that can say what it says, so that a machine with an older KeepCool still reads it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "file.json"

    def version(self) -> int:
        return json.loads(self.path.read_text(encoding="utf-8"))["version"]

    @staticmethod
    def rule(acts: dict) -> dict:
        return {"id": "r-001", "text": "t", "state": "active", "scope": {"level": "project"}, "acts": acts, "defect": "d", "evidence": [], "origin": "note", "created": "2026-01-31T09:00:00Z", "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}]}

    def test_rules_are_version_1_until_a_rule_acts_as_a_check_of_keepcool(self) -> None:
        for acts, expected in (({"as": "guidance"}, 1), ({"as": "check", "command": "look"}, 1), (own("ground", row=2), 2)):
            with self.subTest(acts=acts):
                formats.write(self.path, "rules", {"rules": [self.rule(acts)]})
                self.assertEqual(self.version(), expected)
        formats.write(self.path, "rules", {"rules": []})
        self.assertEqual(self.version(), 1)

    def test_a_file_that_was_read_and_is_written_again_keeps_the_oldest_version_that_fits(self) -> None:
        self.path.write_text(json.dumps({"format": "keepcool/rules", "version": 1, "rules": [self.rule({"as": "guidance"})]}), encoding="utf-8")
        formats.write(self.path, "rules", formats.read(self.path, "rules"))
        self.assertEqual(self.version(), 1)

    def test_checks_are_version_1_until_a_check_was_not_run(self) -> None:
        for state, expected in (("done", 1), ("failed", 1), ("not run", 2)):
            with self.subTest(state=state):
                formats.write(self.path, "checks", {"round": "r", "at": "2026-01-31T09:00:00Z", "checks": [{"rule": "r-001", "command": "keepcool:ground", "state": state, "items": {}}]})
                self.assertEqual(self.version(), expected)
        self.assertEqual(formats.read(self.path, "checks")["version"], 2)  # read, it is the current version either way


if __name__ == "__main__":
    unittest.main()
