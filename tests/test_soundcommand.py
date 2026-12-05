"""Sounds made by a command of the project: the recipe, the contract, trust, what is found and what is told, the provenance and its check, and the rule words.

The command is a small Python script that the test writes into the project, which behaves as the recipe's parameter "mode" says: it writes sounds and a provenance,
fails, writes where it should not, writes what is not a sound, or says nothing of where its sound came from. Nothing here asks a server, and the home folder is a
temporary one, as everywhere.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import audio, checks, formats, generate, recipes, rounds, rules, soundcommand, trust
from keepcool.recipes import RecipeError

from .pictures_for_tests import wav
from .test_sounds import EFFECT, MUSIC, NoRuleOfPicturesReachesASound, Project, bundled, node

SCRIPT = r'''
import json, os, struct, sys, wave
from pathlib import Path

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = Path(job["out"])
mode = job["recipe"]["parameters"].get("mode", "good")
seen = Path(__file__).parent / "seen"
seen.mkdir(exist_ok=True)
(seen / (job["item"] + ".json")).write_text(
    json.dumps({"job": job, "argv": sys.argv[1:], "env_job": os.environ.get("KEEPCOOL_JOB"), "env_out": os.environ.get("KEEPCOOL_OUT"), "listing": sorted(each.name for each in out.iterdir())}),
    encoding="utf-8",
)


def sound(path, seed):
    with wave.open(str(path), "wb") as made:
        made.setnchannels(1)
        made.setsampwidth(2)
        made.setframerate(8000)
        made.writeframes(b"".join(struct.pack("<h", int(8000 * ((i * (seed % 7 + 1)) % 100 / 100 - 0.5))) for i in range(800)))


def provenance(**changes):
    document = {
        "format": "keepcool/provenance",
        "version": 2,
        "generator": "fake-sfx",
        "generator_version": "0.1",
        "parameters": {"material": job["recipe"]["parameters"].get("material")},
        "seed": job["seed"],
        "layers": [{"source": "a sound library", "file": "door.wav", "license": "CC0", "address": "https://example.org/sounds/door"}],
    }
    document.update(changes)
    (out / "provenance.json").write_text(json.dumps(document), encoding="utf-8")


if mode == "flaky" and (Path(__file__).parent / "broken").exists():
    mode = "fail"
if mode == "fail":
    (out / "error.json").write_text(json.dumps({"error": "no wood left"}), encoding="utf-8")
    sys.exit(3)
if mode == "fail-silently":
    print("it broke")
    sys.exit(2)
if mode == "fail-surrogate":
    (out / "error.json").write_text('{"error": "bad \\udc80 text"}', encoding="utf-8")
    sys.exit(3)
if mode == "exit0-error":
    sound(out / "door.wav", job["seed"])
    (out / "error.json").write_text(json.dumps({"error": "it was not right"}), encoding="utf-8")
    sys.exit(0)
if mode == "link-out":
    target = out.parent / "elsewhere"
    target.mkdir()
    sound(target / "door.wav", job["seed"])
    out.rmdir()
    try:
        os.symlink(target, out, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(out), str(target)], capture_output=True)
    if not out.exists():
        out.mkdir()  # no link could be made here: nothing is in the folder
    sys.exit(0)
if mode == "swap-parent":
    work = out.parent
    other = work.parent / (work.name + "-x")
    (other / "out").mkdir(parents=True)
    sound(other / "out" / "secret.wav", job["seed"])
    work.rename(work.parent / (work.name + "-moved"))
    try:
        os.symlink(other, work, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(work), str(other)], capture_output=True)
    sys.exit(0 if work.exists() else 77)
if mode == "fail-4":
    print("broke")
    sys.exit(4)
if mode == "outside":
    sound(out.parent / "stray.wav", job["seed"])  # not in its own folder: nothing is in it
    sys.exit(0)
if mode == "wrong-content":
    (out / "door.wav").write_bytes(b"this is not a wav")
elif mode == "wrong-kind":
    (out / "notes.txt").write_text("hello", encoding="utf-8")
    sound(out / "door.wav", job["seed"])
elif mode == "folder":
    (out / "more").mkdir()
    sound(out / "door.wav", job["seed"])
elif mode == "two":
    sound(out / "a.wav", job["seed"])
    sound(out / "b.wav", job["seed"])
elif mode == "nothing":
    pass
elif mode in ("no-seed", "flaky"):
    sound(out / "door.wav", 3)  # the same sound whatever the seed
else:
    sound(out / "door.wav", job["seed"])
if mode in ("good", "folder", "two", "wrong-kind", "no-seed", "flaky"):
    provenance()
elif mode == "partial":
    provenance(layers=[{"source": "a sound library", "file": "door.wav", "license": "CC0"}])
elif mode == "provenance-surrogate":
    (out / "provenance.json").write_text('{"format": "keepcool/provenance", "version": 2, "generator": "a\\udc80b"}', encoding="utf-8")
elif mode in ("provenance-inf", "provenance-nan", "provenance-deep"):
    inner = {"provenance-inf": "1e400", "provenance-nan": "NaN", "provenance-deep": "[" * 1500 + "]" * 1500}[mode]
    (out / "provenance.json").write_text('{"format": "keepcool/provenance", "version": 2, "generator": "x", "parameters": {"x": ' + inner + "}}", encoding="utf-8")
elif mode == "bad-provenance":
    provenance(generator=7)
elif mode == "other-format":
    (out / "provenance.json").write_text(json.dumps({"format": "keepcool/rules", "version": 1}), encoding="utf-8")
'''

RECIPE = {
    "family": "sfx",
    "generator": {"command": "make-sfx"},
    "genre": "effect",
    "duration": 1.5,
    "loudness": -18,
    "parameters": {"material": "wood"},
    "subjects": [{"name": "door", "prompt": "a wooden door closing"}],
    "seeds": [11, 12],
}


class Case(unittest.TestCase):
    """A project with the script of the fake command, its declaration in keepcool.json and a recipe that uses it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "game", self.root / "home"
        (self.project / "keepcool").mkdir(parents=True)
        (self.project / "tools").mkdir()
        (self.project / "tools" / "make_sfx.py").write_text(SCRIPT, encoding="utf-8")
        self.line = [sys.executable, "tools/make_sfx.py", "{job}"]
        self.declare(self.line)
        self.recipe(RECIPE)
        self.said: "list[str]" = []

    def declare(self, line: "list[str]", name: str = "make-sfx") -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {name: {"run": line}}})

    def recipe(self, document: dict, name: str = "sfx") -> None:
        path = self.project / "keepcool" / "recipes" / f"{name}.json"
        formats.write(path, "recipe", document)

    def approve(self, line: "list[str] | None" = None) -> None:
        trust._record(self.home, self.project, {"c1": {"run": line or self.line, "cwd": ".", "name": "make-sfx"}}, {"c1": "approve"})

    def with_modes(self, **modes: str) -> None:
        """A recipe with a subject for each mode (one seed each), named after it, so that the jobs of a run behave differently."""
        self.recipe({**RECIPE, "seeds": [5], "subjects": [{"name": name, "prompt": f"a sound for {name}", "parameters": {"mode": mode}} for name, mode in modes.items()]})

    def plan(self, name: str = "sfx", **options: object) -> dict:
        return generate.plan(self.project, name, home=self.home, **options)  # type: ignore[arg-type]

    def run_it(self, made: dict) -> dict:
        return generate.run(self.project, made["id"], made["images"], home=self.home, say=self.said.append)

    def made(self, name: str = "sfx") -> "tuple[dict, dict]":
        made = self.plan(name)
        return made, self.run_it(made)

    def seen(self, item: str) -> dict:
        return json.loads((self.project / "tools" / "seen" / f"{item}.json").read_text(encoding="utf-8"))

    def round(self, name: str) -> dict:
        return rounds.read(self.project / "keepcool" / "rounds" / name)


class TheRecipeNamesACommand(Case):
    def test_a_job_has_the_line_of_the_command_the_place_of_its_seed_and_no_workflow_or_model(self) -> None:
        jobs = recipes.plan(self.project, "sfx")
        self.assertEqual([(job["item"], job["seed"], job["variant"]) for job in jobs], [("door-11", 11, 1), ("door-12", 12, 2)])
        job = jobs[0]
        self.assertEqual(job["generator"], {"command": "make-sfx", "run": self.line, "cwd": "."})
        self.assertEqual((job["workflow"], job["models"]), (None, []))
        self.assertEqual(job["sound"], {"genre": "effect", "duration": 1.5, "loudness": -18})
        self.assertEqual(job["parameters"], {"material": "wood"})  # a name that no workflow knows is the command's own

    def test_the_origin_of_the_job_says_the_command_as_it_was_and_no_workflow(self) -> None:
        origin = recipes.origin_of(recipes.plan(self.project, "sfx")[1])
        self.assertEqual((origin["generator"]["command"], origin["variant"], origin["seed"], "workflow" in origin), ("make-sfx", 2, 12, False))

    def test_it_is_a_workflow_or_a_command_and_not_both_or_neither(self) -> None:
        for changes, words in (({"workflow": "music"}, "not both"), ({"generator": None}, 'needs a "workflow"')):
            with self.subTest(words=words):
                document = {**RECIPE, **changes}
                document = {name: value for name, value in document.items() if value is not None}
                with self.assertRaises(formats.FormatError) as caught:
                    formats.write(self.project / "keepcool" / "recipes" / "bad.json", "recipe", document)
                self.assertIn(words, str(caught.exception))

    def test_the_generator_names_one_command_and_nothing_else(self) -> None:
        for generator in ("make-sfx", {}, {"command": ""}, {"command": ["python"]}, {"command": "make-sfx", "run": ["x"]}, {"command": "a b"}):
            with self.subTest(generator=generator), self.assertRaises(formats.FormatError):
                formats.write(self.project / "keepcool" / "recipes" / "bad.json", "recipe", {**RECIPE, "generator": generator})

    def test_a_recipe_with_a_command_is_written_in_version_2_and_one_with_a_workflow_that_is_not_for_sounds_in_version_1(self) -> None:
        self.assertEqual(json.loads((self.project / "keepcool" / "recipes" / "sfx.json").read_text(encoding="utf-8"))["version"], 2)
        formats.write(self.project / "keepcool" / "recipes" / "pics.json", "recipe", {"family": "p", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "x"}], "seeds": [1]})
        self.assertEqual(json.loads((self.project / "keepcool" / "recipes" / "pics.json").read_text(encoding="utf-8"))["version"], 1)

    def test_a_command_that_keepcool_json_does_not_declare_is_said_with_the_ones_it_declares(self) -> None:
        self.recipe({**RECIPE, "generator": {"command": "make-music"}}, "other")
        with self.assertRaises(RecipeError) as caught:
            recipes.plan(self.project, "other")
        self.assertIn('"make-music", which keepcool.json does not declare', str(caught.exception))
        self.assertIn("make-sfx", str(caught.exception))

    def test_the_listing_and_the_check_of_recipes_know_a_command(self) -> None:
        self.assertEqual([each for each in recipes.listing(self.project)["recipes"] if each["name"] == "sfx"][0]["generator"], "make-sfx")
        self.assertEqual(recipes.check(self.project, "sfx")["problems"], [])

    def test_a_sound_under_a_second_is_fine_for_a_command(self) -> None:
        self.recipe({**RECIPE, "duration": 0.3}, "short")
        self.assertEqual(recipes.plan(self.project, "short")[0]["sound"]["duration"], 0.3)

    def test_the_trust_page_says_which_recipe_uses_the_command(self) -> None:
        self.assertEqual(trust.commands(self.project, self.home)[0]["uses"], ["recipe: sfx"])

    def test_a_sound_made_by_a_command_is_not_drawn_again_beside_an_approved_one(self) -> None:
        origin = recipes.origin_of(recipes.plan(self.project, "sfx")[0])
        job, why = recipes.again_jobs(self.project, "sfx", [origin])[0]
        self.assertIsNone(job)
        self.assertIn("command", why)


class TheContract(Case):
    def test_the_command_is_given_one_file_with_what_the_contract_says(self) -> None:
        self.approve()
        made, result = self.made()
        self.assertFalse(result["stopped"], result)
        seen = self.seen("door-12")
        job = seen["job"]
        self.assertEqual((job["format"], job["version"]), ("keepcool/soundjob", 1))
        self.assertEqual(job["item"], "door-12")
        self.assertEqual(job["recipe"], {"name": "sfx", "family": "sfx", "sound": {"genre": "effect", "duration": 1.5, "loudness": -18}, "parameters": {"material": "wood"}})
        self.assertEqual((job["subject"], job["variant"], job["seed"]), ("door", 2, 12))
        self.assertEqual((job["prompt"], job["negative"], job["rules"]), ("a wooden door closing", "", []))
        self.assertEqual(sorted(job), ["format", "item", "negative", "out", "prompt", "recipe", "rules", "seed", "subject", "variant", "version"])

    def test_the_file_is_the_argument_and_the_variable_and_the_folder_is_empty_and_the_same_in_both(self) -> None:
        self.approve()
        self.made()
        seen = self.seen("door-11")
        self.assertEqual(seen["argv"], [seen["env_job"]])
        self.assertEqual(seen["env_out"], seen["job"]["out"])
        self.assertEqual(seen["listing"], [])
        self.assertFalse(Path(seen["env_job"]).exists(), "the work folder of the job is gone when it is made")
        self.assertFalse(Path(seen["job"]["out"]).exists())

    def test_the_seed_of_each_job_is_in_the_plan_the_job_the_origin_and_the_provenance(self) -> None:
        self.approve()
        made, _ = self.made()
        self.assertEqual([job["seed"] for job in generate.read_plan(self.project, made["id"])["jobs"]], [11, 12])
        for item in self.round("sfx-01")["items"]:
            self.assertEqual((item["origin"]["seed"], item["provenance"]["seed"]), (int(item["id"].split("-")[1]),) * 2)
            self.assertEqual(self.seen(item["id"])["job"]["seed"], item["origin"]["seed"])

    def test_the_job_file_is_of_a_kind_that_a_tool_can_check(self) -> None:
        self.approve()
        self.made()
        document = self.seen("door-11")["job"]
        formats.loads(json.dumps(document), "job.json", "soundjob")


class Trust(Case):
    def test_a_command_that_nobody_approved_is_not_run_and_the_run_says_how_to_approve_it(self) -> None:
        made = self.plan()
        self.assertTrue(any("not approved on this machine" in note for note in made["notes"]), made["notes"])
        with self.assertRaises(generate.GenerateError) as caught:
            self.run_it(made)
        self.assertIn("not approved", str(caught.exception))
        self.assertIn("python -m keepcool.trust ask", str(caught.exception))
        self.assertFalse((self.project / "tools" / "seen").exists(), "the command did not run")
        self.assertFalse((self.project / "keepcool" / "rounds").exists())

    def test_a_line_that_was_approved_once_is_run_and_the_plan_says_nothing_of_approval(self) -> None:
        self.approve()
        made = self.plan()
        self.assertFalse(any("not approved" in note for note in made["notes"]))
        self.assertFalse(self.run_it(made)["stopped"])

    def test_a_changed_line_is_another_command_and_asks_again(self) -> None:
        self.approve()
        changed = [*self.line, "--loud"]
        self.declare(changed)
        made = self.plan()
        self.assertTrue(any("not approved" in note for note in made["notes"]))
        with self.assertRaises(generate.GenerateError):
            self.run_it(made)
        self.assertFalse((self.project / "tools" / "seen").exists())

    def test_a_rejected_line_is_not_run(self) -> None:
        trust._record(self.home, self.project, {"c1": {"run": self.line, "cwd": ".", "name": "make-sfx"}}, {"c1": "reject"})
        with self.assertRaises(generate.GenerateError):
            self.run_it(self.plan())

    def test_a_plan_is_not_true_any_more_when_the_line_of_its_command_changed(self) -> None:
        self.approve()
        made = self.plan()
        changed = [*self.line, "--loud"]
        self.declare(changed)
        self.approve(changed)
        with self.assertRaises(generate.GenerateError) as caught:
            self.run_it(made)
        self.assertIn("the workflow or the command", str(caught.exception))
        self.assertFalse((self.project / "tools" / "seen").exists())

    def test_the_function_that_runs_a_job_never_starts_an_unapproved_command_either(self) -> None:
        job = recipes.plan(self.project, "sfx")[0]
        into = self.project / "keepcool" / "into"
        into.mkdir()
        with self.assertRaises(rounds.NotAllowed):
            soundcommand.run(job, self.project, lambda command: False, into)
        self.assertFalse((self.project / "tools" / "seen").exists())

    def test_the_command_is_run_without_a_shell_and_a_program_that_is_not_there_fails_the_job_with_the_reason(self) -> None:
        line = ["no-such-program-anywhere", "{job}"]
        self.declare(line)
        self.approve(line)
        result = self.run_it(self.plan())
        self.assertEqual(result["made"], 0)
        self.assertIn("there is no program", result["failed"][0]["reason"])


class WhatIsFound(Case):
    def modes(self, **modes: str) -> dict:
        self.approve()
        self.with_modes(**modes)
        return self.run_it(self.plan())

    def test_a_job_that_fails_is_told_with_its_message_and_the_others_go_on(self) -> None:
        result = self.modes(good="good", broken="fail", quiet="fail-silently")
        self.assertEqual((result["made"], result["asked"], result["stopped"]), (1, 3, False))
        reasons = {each["item"]: each["reason"] for each in result["failed"]}
        self.assertEqual(sorted(reasons), ["broken-5", "quiet-5"])
        self.assertIn("ended with 3", reasons["broken-5"])
        self.assertIn("It said: no wood left", reasons["broken-5"])
        self.assertIn("It said:\nit broke", reasons["quiet-5"])
        self.assertEqual([item["id"] for item in self.round(result["round"])["items"]], ["good-5"])

    def test_a_command_that_writes_outside_its_folder_has_made_no_sound(self) -> None:
        result = self.modes(stray="outside")
        self.assertEqual(result["made"], 0)
        self.assertIn("wrote no sound into its folder", result["failed"][0]["reason"])
        self.assertTrue(result["stopped"])

    def test_what_is_not_a_sound_of_a_kind_that_is_taken_is_refused(self) -> None:
        result = self.modes(text="wrong-kind", more="folder", twice="two", fake="wrong-content", nothing="nothing")
        reasons = {each["item"]: each["reason"] for each in result["failed"]}
        self.assertEqual(result["made"], 0)
        self.assertIn("notes.txt is not a kind of sound that is taken", reasons["text-5"])
        self.assertIn("more is a folder", reasons["more-5"])
        self.assertIn("wrote 2 sounds", reasons["twice-5"])
        self.assertIn("the name says wav, the content does not", reasons["fake-5"])
        self.assertIn("wrote no sound", reasons["nothing-5"])

    def test_a_link_in_its_folder_is_refused_and_not_followed(self) -> None:
        outside = self.root / "elsewhere.wav"
        outside.write_bytes(wav())
        out = self.root / "out"
        out.mkdir()
        try:
            (out / "door.wav").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("this machine does not let a link be made")
        with self.assertRaises(soundcommand.JobFailed) as caught:
            soundcommand._found(out)
        self.assertIn("door.wav is a link", str(caught.exception))

    def test_a_sound_without_provenance_is_taken_and_has_none(self) -> None:
        result = self.modes(bare="nothing-said")
        self.assertEqual(result["made"], 1, result)
        item = self.round(result["round"])["items"][0]
        self.assertNotIn("provenance", item)

    def test_a_provenance_that_is_not_in_the_shape_fails_that_job_only(self) -> None:
        result = self.modes(good="good", wrong="bad-provenance", other="other-format")
        self.assertEqual(result["made"], 1)
        reasons = {each["item"]: each["reason"] for each in result["failed"]}
        self.assertIn('"generator" must be', reasons["wrong-5"])
        self.assertIn("keepcool/rules", reasons["other-5"])

    def test_the_provenance_of_a_command_goes_into_the_item_as_it_was_written_and_the_sound_is_a_file_of_the_round(self) -> None:
        self.approve()
        made, result = self.made()
        item = self.round("sfx-01")["items"][0]
        self.assertEqual(item["type"], "audio")
        self.assertEqual(item["provenance"], {"version": 2, "generator": "fake-sfx", "generator_version": "0.1", "parameters": {"material": "wood"}, "seed": 11, "layers": [{"source": "a sound library", "file": "door.wav", "license": "CC0", "address": "https://example.org/sounds/door"}]})
        self.assertEqual(formats.provenance_problems(item["provenance"]), [])
        self.assertEqual(item["sound"], {"genre": "effect", "duration": 1.5, "loudness": -18})
        self.assertEqual((item["origin"]["generator"]["command"], item["origin"]["variant"]), ("make-sfx", 1))
        self.assertEqual((self.project / "keepcool" / "rounds" / "sfx-01" / item["file"]).read_bytes()[:4], b"RIFF")
        self.assertEqual(result["round"], "sfx-01")

    def test_the_folder_of_the_job_is_gone_when_it_fails_too(self) -> None:
        self.modes(broken="fail")
        self.assertFalse(Path(self.seen("broken-5")["job"]["out"]).exists())


class Hardening(Case):
    def modes(self, **modes: str) -> dict:
        self.approve()
        self.with_modes(**modes)
        return self.run_it(self.plan())

    def test_a_text_that_cannot_be_written_fails_its_job_and_the_next_one_still_runs(self) -> None:
        for bad in ("fail-surrogate", "provenance-surrogate"):
            with self.subTest(mode=bad):
                result = self.modes(a=bad, b="good")
                self.assertEqual((result["made"], result["stopped"]), (1, False), result)
                self.assertEqual([each["item"] for each in result["failed"]], ["a-5"])
                result["failed"][0]["reason"].encode("utf-8")
                state = formats.read(next((self.project / "keepcool" / "generated").glob("*/state.json")), "run")
                self.assertEqual([each["state"] for each in state["passes"][0]["items"]], ["failed", "done"])
                shutil.rmtree(self.project / "keepcool" / "generated")

    def test_a_value_that_cannot_be_written_fails_its_job_and_the_next_one_still_runs(self) -> None:
        for bad in ("provenance-inf", "provenance-nan", "provenance-deep"):
            with self.subTest(mode=bad):
                result = self.modes(a=bad, b="good")
                self.assertEqual((result["made"], result["stopped"], [each["item"] for each in result["failed"]]), (1, False, ["a-5"]), result)
                state = formats.read(next((self.project / "keepcool" / "generated").glob("*/state.json")), "run")
                self.assertEqual([each["state"] for each in state["passes"][0]["items"]], ["failed", "done"])
                shutil.rmtree(self.project / "keepcool" / "generated")

    def test_a_result_that_the_state_refuses_anyway_fails_that_job_and_is_put_back_as_it_was(self) -> None:
        self.approve()
        self.with_modes(a="good", b="good")
        original = soundcommand.run

        def unwritable(job: dict, *args: object, **options: object) -> object:
            made = original(job, *args, **options)
            if job["item"] == "a-5":
                made.provenance = {"version": 2, "generator": "x", "parameters": {"x": float("inf")}}
            return made

        with mock.patch.object(soundcommand, "run", unwritable):
            result = self.run_it(self.plan())
        self.assertEqual((result["made"], result["stopped"], [each["item"] for each in result["failed"]]), (1, False, ["a-5"]), result)
        self.assertIn("could not be kept in the state of the run", result["failed"][0]["reason"])
        state = formats.read(next((self.project / "keepcool" / "generated").glob("*/state.json")), "run")
        first = state["passes"][0]["items"][0]
        self.assertEqual((first["state"], "provenance" in first, "job" in first), ("failed", False, False))
        self.assertEqual([entry.get("out") is not None for entry in state["sent"]], [True, False])
        self.assertFalse(list((self.project / "keepcool" / "generated").glob("*/pass-1/a-5.*")), "the sound that could not be kept is not left behind")

    def test_a_parent_folder_replaced_by_a_link_is_not_followed(self) -> None:
        result = self.modes(a="swap-parent")
        work = Path(self.seen("a-5")["job"]["out"]).parent
        for leftover in (work.with_name(work.name + "-moved"), work.with_name(work.name + "-x"), work):  # what the command made in the temporary folder, which is not ours to leave
            self.addCleanup(shutil.rmtree, leftover, True)
        reason = result["failed"][0]["reason"] if result["failed"] else ""
        if "ended with 77" in reason:
            self.skipTest("this machine does not let a link or a junction be made")
        self.assertEqual(result["made"], 0, result)
        self.assertIn("not the one it was given any more", reason)

    def test_a_failure_says_one_thing_and_not_two(self) -> None:
        result = self.modes(a="fail-4")
        self.assertEqual(result["failed"][0]["reason"].count("It said"), 1, result["failed"])
        silent = soundcommand._told("the command ended with 4. It said nothing.", self.root)
        self.assertEqual(silent, "the command ended with 4. It said nothing.")
        folder = self.root / "o"
        folder.mkdir()
        (folder / "error.json").write_text(json.dumps({"error": "broke"}), encoding="utf-8")
        self.assertEqual(soundcommand._told("the command ended with 4. It said nothing.", folder), "the command ended with 4. It said: broke")

    def test_a_name_with_half_of_a_character_is_told_in_a_text_that_can_be_written(self) -> None:
        class Entry:
            name, path = "bad\udc80.txt", "/nowhere/bad\udc80.txt"

        with mock.patch.object(soundcommand.os, "scandir", return_value=[Entry()]), self.assertRaises(soundcommand.JobFailed) as caught:
            soundcommand._found(Path("/nowhere"))
        str(caught.exception).encode("utf-8")
        self.assertIn("bad?.txt", str(caught.exception))

    def test_an_error_that_the_run_cannot_foresee_is_the_failure_of_that_job_only(self) -> None:
        self.approve()
        self.with_modes(a="good", b="good")
        original = soundcommand.run

        def breaking(job: dict, *args: object, **options: object) -> object:
            if job["item"] == "a-5":
                raise ValueError("something odd")
            return original(job, *args, **options)

        with mock.patch.object(soundcommand, "run", breaking):
            result = self.run_it(self.plan())
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]]), (1, ["a-5"]))
        self.assertIn("something odd", result["failed"][0]["reason"])

    def test_a_folder_replaced_by_a_link_is_not_followed(self) -> None:
        result = self.modes(a="link-out")
        reason = result["failed"][0]["reason"] if result["failed"] else ""
        if "wrote no sound" in reason:
            self.skipTest("this machine does not let a link or a junction be made")
        self.assertEqual(result["made"], 0, result)
        self.assertIn("not the one it was given any more", reason)

    def test_an_error_json_means_a_failure_even_when_the_code_is_0(self) -> None:
        result = self.modes(a="exit0-error", b="good")
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]]), (1, ["a-5"]))
        self.assertIn("ended with 0 but wrote error.json", result["failed"][0]["reason"])
        self.assertIn("It said: it was not right", result["failed"][0]["reason"])

    def test_a_sound_and_a_provenance_over_their_limits_fail_that_job(self) -> None:
        with mock.patch.object(soundcommand, "MOST_SOUND_BYTES", 100):
            result = self.modes(a="good")
        self.assertIn("is too big", result["failed"][0]["reason"])
        shutil.rmtree(self.project / "keepcool" / "generated")
        with mock.patch.object(soundcommand, "MOST_PROVENANCE_BYTES", 50):
            result = self.modes(b="good")
        self.assertIn("provenance of the sound is too big", result["failed"][0]["reason"])

    def test_the_parameters_of_a_command_may_be_named_like_those_of_the_music_encoder_and_stay_apart_from_the_variant(self) -> None:
        parameters = {"key": "Z", "variant": "loud", "bpm": 999, "lyrics": "", "mood": "x"}
        self.recipe({**RECIPE, "parameters": parameters, "seeds": [8, 9]}, "odd")
        jobs = recipes.plan(self.project, "odd")
        self.assertEqual([job["parameters"] for job in jobs], [parameters, parameters])
        self.approve()
        result = self.run_it(self.plan("odd"))
        self.assertEqual(result["made"], 2, result)
        job = self.seen("door-9")["job"]
        self.assertEqual((job["variant"], job["recipe"]["parameters"]["variant"]), (2, "loud"))

    def test_a_provenance_that_says_nothing_of_version_2_stays_version_1_and_one_that_does_is_2(self) -> None:
        path = self.root / "p.provenance.json"
        path.write_text(json.dumps({"format": "keepcool/provenance", "version": 1, "generator": "a person"}), encoding="utf-8")
        self.assertEqual(formats.read_provenance(path), {"version": 1, "generator": "a person"})
        path.write_text(json.dumps({"format": "keepcool/provenance", "version": 2, "generator": "a person", "layers": []}), encoding="utf-8")
        self.assertEqual(formats.read_provenance(path)["version"], 2)


class Redoing(Case):
    def test_a_redo_whose_file_is_the_one_it_replaces_is_said_and_not_refused_and_one_that_changes_it_is_not(self) -> None:
        self.approve()
        self.with_modes(door="no-seed", wall="good")
        made, result = self.made()
        with mock.patch.object(generate.secrets, "randbelow", return_value=1):  # the fake sound depends on the seed only modulo 7: a random seed could land on the same sound
            again = generate.redo(self.project, result["round"], {"door-5": "x", "wall-5": "x"}, new_seed=["door-5", "wall-5"], home=self.home, say=self.said.append)
        self.assertFalse(again["stopped"], again)
        self.assertEqual(list(again["identical"]), ["door-5"])
        self.assertIn("does not use the seed", again["identical"]["door-5"])
        self.assertTrue(any("byte for byte" in line for line in self.said))
        items = {item["id"]: item for item in self.round(again["round"])["items"]}
        self.assertIs(items["door-5"]["origin"]["identical"], True)
        self.assertNotIn("identical", items["wall-5"]["origin"])

    def test_the_same_redo_asked_again_says_it_again_and_words_that_change_nothing_are_said_as_words(self) -> None:
        self.approve()
        self.with_modes(door="no-seed")
        made, result = self.made()
        first = generate.redo(self.project, result["round"], {"door-5": "x"}, prompt={"door-5": "heavier"}, home=self.home, say=self.said.append)
        self.assertIn("does not use the words", first["identical"]["door-5"])
        again = generate.redo(self.project, result["round"], {"door-5": "x"}, prompt={"door-5": "heavier"}, home=self.home, say=self.said.append)
        self.assertTrue(again.get("already_done"), again)
        self.assertEqual(again["identical"], first["identical"])

    def test_an_item_that_failed_in_this_pass_is_not_said_identical_for_an_earlier_one(self) -> None:
        self.approve()
        self.with_modes(door="flaky", wall="good")
        made, result = self.made()
        with mock.patch.object(generate.secrets, "randbelow", return_value=1):
            first = generate.redo(self.project, result["round"], {"door-5": "x"}, new_seed=["door-5"], home=self.home, say=self.said.append)
            self.assertEqual(list(first["identical"]), ["door-5"])
            (self.project / "tools" / "broken").write_text("", encoding="utf-8")
            self.said.clear()
            second = generate.redo(self.project, first["round"], {"door-5": "y", "wall-5": "y"}, prompt={"door-5": "more", "wall-5": "more"}, home=self.home, say=self.said.append)
        self.assertEqual([each["item"] for each in second["failed"]], ["door-5"])
        self.assertNotIn("door-5", second.get("identical", {}))  # wall-5 with the same seed and other words is the same file, and is said
        self.assertFalse(any(line.startswith("door-5 came out") for line in self.said))

    def test_a_correction_changes_the_seed_and_the_words_and_says_both(self) -> None:
        self.approve()
        self.with_modes(door="no-seed")
        made, result = self.made()
        # the text of the sentence for a change of both, which correct() makes
        from unittest import mock as _m

        document = {"round": "r", "items": [{"id": "door-5", "origin": {"identical": True, "pass": 2}}]}
        with _m.patch.object(rounds, "read", return_value=document):
            told = generate._told_identical(self.project, {"round": "r", "pass": 2}, {"door-5": {"seed": {"from": 1, "to": 2}, "prompt": "x"}}, lambda text: None)
        self.assertIn("although the seed and the words changed", told["identical"]["door-5"])

    def test_a_redo_that_changes_the_sound_has_no_field_of_identical_items(self) -> None:
        self.approve()
        made, result = self.made()
        with mock.patch.object(generate.secrets, "randbelow", return_value=1):  # the fake sound depends on the seed only modulo 7
            again = generate.redo(self.project, result["round"], {"door-11": "too short"}, new_seed=["door-11"], home=self.home, say=self.said.append)
        self.assertNotIn("identical", again)

    def test_a_round_is_done_again_the_same_way_with_a_new_seed_and_the_command_is_run_for_it(self) -> None:
        self.approve()
        made, result = self.made()
        again = generate.redo(self.project, result["round"], {"door-11": "too short"}, new_seed=["door-11"], home=self.home, say=self.said.append)
        self.assertFalse(again["stopped"], again)
        document = self.round(again["round"])
        new = next(item for item in document["items"] if item["id"] == "door-11")
        old = next(item for item in document["items"] if item["id"] == "door-12")
        self.assertNotEqual(new["origin"]["seed"], 11)
        self.assertEqual((new["provenance"]["seed"], self.seen("door-11")["job"]["seed"], self.seen("door-11")["job"]["variant"]), (new["origin"]["seed"],) * 2 + (1,))
        self.assertEqual(old["provenance"]["seed"], 12, "what was not redone is as it was")

    def test_a_change_of_the_line_of_the_command_is_what_changed_since_the_last_round(self) -> None:
        self.approve()
        self.made()
        self.assertEqual(recipes.describe(self.project, "sfx")["changes"]["same"], ["door"])
        self.declare([*self.line, "--loud"])
        self.assertEqual(recipes.describe(self.project, "sfx")["changes"]["changed"], {"door": ["generator"]})

    def test_the_words_added_in_a_redo_reach_the_command(self) -> None:
        self.approve()
        made, result = self.made()
        generate.redo(self.project, result["round"], {"door-12": "not heavy"}, prompt={"door-12": "light, thin"}, home=self.home, say=self.said.append)
        self.assertEqual(self.seen("door-12")["job"]["prompt"], "a wooden door closing, light, thin")

    def test_it_is_refused_if_the_line_of_the_command_changed_since(self) -> None:
        self.approve()
        made, result = self.made()
        changed = [*self.line, "--again"]
        self.declare(changed)
        self.approve(changed)
        self.recipe({**RECIPE})  # the recipe is as it was: it is the line that is not
        with self.assertRaises(generate.GenerateError) as caught:
            generate.redo(self.project, result["round"], {"door-11": "x"}, new_seed=["door-11"], home=self.home, say=self.said.append)
        self.assertIn("the line of the command", str(caught.exception))

    def test_the_same_run_goes_on_after_a_stop_and_does_not_make_a_sound_again(self) -> None:
        self.approve()
        made = self.plan()
        original = soundcommand.run
        calls = []

        def stopping(job: dict, *args: object, **options: object) -> object:
            calls.append(job["item"])
            if len(calls) == 2:
                raise KeyboardInterrupt
            return original(job, *args, **options)

        with mock.patch.object(soundcommand, "run", stopping):
            first = self.run_it(made)
        self.assertTrue(first["stopped"])
        self.assertEqual(first["made"], 1)
        second = self.run_it(made)
        self.assertFalse(second["stopped"], second)
        self.assertEqual((second["made"], second["round"]), (2, "sfx-01"))
        self.assertEqual(calls, ["door-11", "door-12"])


class TheReadmeExampleWorks(Case):
    """The example of the README is run as it is written there, through the whole path: recipe, plan, trust, run, round, check."""

    def block(self, language: str, containing: str) -> str:
        """The first fenced block of this language in the section of commands that has these words in it."""
        text = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        text = text[text.index("## Sounds made by a command of the project") :]
        for each in text.split("```")[1::2]:
            if each.startswith(language + "\n") and containing in each:
                return each[len(language) + 1 :]
        raise AssertionError(f"no {language} block with {containing!r} in the README")

    def test_the_command_the_recipe_and_the_script_of_the_readme_make_sounds_with_a_complete_provenance(self) -> None:
        (self.project / "tools" / "make_sfx.py").write_text(self.block("python", "make_sfx"), encoding="utf-8")
        config = formats.loads(self.block("json", '"commands"'), "README config", "config")
        recipe = formats.loads(self.block("json", '"generator"'), "README recipe", "recipe")
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {k: v for k, v in config.items() if k not in ("format", "version")})
        formats.write(self.project / "keepcool" / "recipes" / "beeps.json", "recipe", {k: v for k, v in recipe.items() if k not in ("format", "version")})
        self.approve(config["commands"]["make-sfx"]["run"])
        made = self.plan("beeps")
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"], result["failed"]), (False, 3, []), result)
        items = self.round("beeps-01")["items"]
        self.assertEqual([item["provenance"]["seed"] for item in items], [1, 2, 3])
        for item in items:
            self.assertEqual(formats.provenance_gaps(item["provenance"]), [])
            self.assertEqual(item["provenance"]["parameters"]["mood"], "bright")


class TheProvenanceShape(unittest.TestCase):
    OLD = {"version": 1, "generator": "comfyui", "workflow": {"name": "music", "sha256": "a" * 64}, "models": [{"file": "m.safetensors"}], "parameters": {"bpm": 90}, "seed": 4}
    NEW = {"version": 2, "generator": "fake-sfx", "generator_version": "0.1", "parameters": {}, "seed": 3, "layers": [{"source": "s", "file": "f.wav", "license": "CC0", "address": "https://example.org"}]}

    def test_what_was_valid_stays_valid_and_the_new_shape_is(self) -> None:
        for each in (self.OLD, {"version": 1, "generator": "command", "layers": []}, {"version": 1, "generator": "x"}, self.NEW, {**self.OLD, "version": 2}):
            with self.subTest(each=each):
                self.assertEqual(formats.provenance_problems(each), [])

    def test_a_comfyui_provenance_is_still_written_in_version_1(self) -> None:
        job = {"parameters": {}, "workflow": {"name": "music", "sha256": "a" * 64}, "models": [], "seed": 1, "prompt": "p", "negative": ""}
        self.assertEqual(recipes.provenance_of(job)["version"], 1)
        self.assertEqual(formats.provenance_version(self.OLD), 1)
        self.assertEqual(formats.provenance_version(self.NEW), 2)

    def test_the_new_fields_are_looked_at(self) -> None:
        for name, value in (("layers", "one"), ("layers", [3]), ("generator_version", 2), ("seed", -1), ("parameters", []), ("version", 4)):
            with self.subTest(name=name):
                self.assertTrue(formats.provenance_problems({**self.NEW, name: value}), name)
        for field in formats.LAYER_FIELDS:
            self.assertTrue(formats.provenance_problems({**self.NEW, "layers": [{**self.NEW["layers"][0], field: 5}]}), field)

    def test_a_layer_that_says_too_little_is_still_a_valid_shape_and_a_gap_for_the_check(self) -> None:
        thin = {**self.NEW, "layers": [{"source": "s"}]}
        self.assertEqual(formats.provenance_problems(thin), [])
        self.assertEqual(formats.provenance_gaps(thin), ["layer 1 (s): file", "layer 1 (s): license", "layer 1 (s): address"])

    MADE = {"kind": "made", "source": "synthesised tone", "license": "ours"}
    TAKEN = {"kind": "taken", "source": "a sample library", "file": "door.wav", "license": "CC0", "address": "https://example.org/door"}

    def test_a_kind_means_something_only_in_version_3_and_an_older_provenance_is_judged_as_before(self) -> None:
        for kind in ("sample", 5, ["made"]):
            with self.subTest(kind=kind):
                old = {**self.NEW, "layers": [{"kind": kind, "source": "s", "file": "f", "license": "l", "address": "a"}]}
                self.assertEqual(formats.provenance_problems(old), [])
                self.assertEqual(formats.provenance_version(old), 2)
                self.assertIs(formats.relabeled(old), old)
                self.assertEqual(formats.provenance_gaps(old), [])
        self.assertTrue(formats.provenance_problems({**self.NEW, "version": 3, "layers": [{"kind": "sample", "source": "s"}]}))

    def test_a_provenance_labelled_older_that_says_made_or_taken_is_relabelled_3(self) -> None:
        old = {**self.NEW, "layers": [self.MADE]}
        self.assertEqual(formats.provenance_problems(old), [])
        self.assertEqual(formats.relabeled(old)["version"], 3)
        self.assertEqual(old["version"], 2, "the one that was given is not changed")

    def test_a_layer_says_made_or_taken_and_nothing_else(self) -> None:
        both = {**self.NEW, "version": 3, "layers": [self.MADE, self.TAKEN]}
        self.assertEqual(formats.provenance_problems(both), [])
        self.assertTrue(formats.provenance_problems({**both, "layers": [{**self.MADE, "kind": "borrowed"}]}))
        self.assertTrue(formats.provenance_problems({**both, "layers": [{**self.MADE, "kind": 3}]}))

    def test_the_version_is_3_only_when_a_layer_says_its_kind(self) -> None:
        self.assertEqual(formats.provenance_version({**self.NEW, "layers": [self.MADE]}), 3)
        self.assertEqual(formats.provenance_version(self.NEW), 2)
        self.assertEqual(formats.provenance_version(self.OLD), 1)

    def test_a_made_layer_is_whole_with_its_source_and_licence_and_a_taken_one_needs_the_file_and_the_address_too(self) -> None:
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [self.MADE, self.TAKEN]}), [])
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [{"kind": "made", "source": "tone"}]}), ["layer 1 (tone): license"])
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [{key: value for key, value in self.TAKEN.items() if key != "address"}]}), ["layer 1 (a sample library): address"])
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [{key: value for key, value in self.TAKEN.items() if key != "file"}]}), ["layer 1 (a sample library): file"])

    def test_a_layer_without_a_kind_is_taken_as_it_was_before_the_kind_existed(self) -> None:
        no_kind = {"source": "synthesised tone", "license": "ours"}
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [no_kind]}), ["layer 1 (synthesised tone): file", "layer 1 (synthesised tone): address"])

    def test_a_made_layer_that_says_a_file_and_an_address_anyway_is_whole(self) -> None:
        self.assertEqual(formats.provenance_gaps({**self.NEW, "layers": [{**self.TAKEN, "kind": "made"}]}), [])

    def test_a_command_must_say_its_seed_and_another_maker_need_not(self) -> None:
        no_seed = {key: value for key, value in self.NEW.items() if key != "seed"}
        self.assertEqual(formats.provenance_gaps(no_seed), [])
        self.assertEqual(formats.provenance_gaps(no_seed, by_command=True), ["seed"])
        self.assertEqual(formats.provenance_gaps(self.NEW, by_command=True), [])
        self.assertEqual(formats.provenance_gaps({**no_seed, "layers": []}, by_command=True), ["seed", "layers"])

    def test_files_of_version_2_and_3_are_read_and_a_new_one_is_written_in_the_version_it_needs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "provenance.json"
            plain = [{"source": "s", "file": "f", "license": "l", "address": "a"}]
            for version, layers in ((2, plain), (3, [self.MADE])):
                with self.subTest(version=version):
                    formats.write(path, "provenance", {key: value for key, value in {**self.NEW, "layers": layers}.items() if key != "version"})
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], version)
                    self.assertEqual(formats.read_provenance(path)["layers"], layers)
            path.write_text(json.dumps({"format": "keepcool/provenance", "version": 2, "generator": "g", "layers": [{"source": "s", "file": "f", "license": "l", "address": "a"}]}), encoding="utf-8")
            self.assertEqual(formats.read_provenance(path)["version"], 2)

    def test_the_gaps_of_each_kind_of_generator(self) -> None:
        self.assertEqual(formats.provenance_gaps(self.NEW), [])
        self.assertEqual(formats.provenance_gaps(self.OLD), [])
        self.assertEqual(formats.provenance_gaps({"version": 1, "generator": "comfyui"}), ["workflow", "models", "seed"])
        self.assertEqual(formats.provenance_gaps({**self.OLD, "models": [], "workflow": {"sha256": "a" * 64}}), ["workflow", "models"])
        self.assertEqual(formats.provenance_gaps({"version": 2, "generator": "tool"}), ["layers"])
        self.assertEqual(formats.provenance_gaps({"version": 2, "generator": "tool", "layers": []}), ["layers"])
        self.assertEqual(formats.provenance_gaps({"version": 2, "layers": [{"source": "s", "file": "f", "license": "l", "address": "a"}]}), ["generator"])
        self.assertEqual(formats.provenance_gaps({"version": 2, "generator": "tool", "layers": [{"source": " ", "file": "f", "license": "l", "address": "a"}]}), ["layer 1 (f): source"])
        self.assertEqual(formats.provenance_gaps(None), ["provenance"])

    def test_the_file_kind_reads_versions_1_to_3_and_refuses_a_later_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hit.provenance.json"
            for version, document in ((1, {"generator": "x"}), (2, {"generator": "x", "layers": []}), (3, {"generator": "x", "layers": [{"kind": "made", "source": "s", "license": "l"}]})):
                path.write_text(json.dumps({"format": "keepcool/provenance", "version": version, **document}), encoding="utf-8")
                self.assertEqual(formats.read_provenance(path)["generator"], "x")
            path.write_text(json.dumps({"format": "keepcool/provenance", "version": 4, "generator": "x"}), encoding="utf-8")
            with self.assertRaises(formats.FormatError) as caught:
                formats.read_provenance(path)
            self.assertIn("Update the KeepCool plugin", str(caught.exception))


class TheLabelOfAProvenanceInAList(unittest.TestCase):
    """An item of sources.json that says made or taken under an older label reaches the round labelled 3."""

    def test_the_round_says_version_3(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve() / "game"
            (project / "art").mkdir(parents=True)
            (project / "keepcool").mkdir()
            (project / "art" / "a.wav").write_bytes(wav())
            (project / "art" / "b.wav").write_bytes(wav())
            made = {"version": 2, "generator": "a tool", "layers": [{"kind": "made", "source": "tone", "license": "ours"}]}
            other = {"version": 2, "generator": "a tool", "layers": [{"kind": "sample", "source": "s", "file": "f", "license": "l", "address": "a"}]}
            formats.write(project / "art" / "sources.json", "sources", {"items": [{"id": "a", "file": "a.wav", "family": "x", "provenance": made}, {"id": "b", "file": "b.wav", "family": "x", "provenance": other}]})
            path = rounds.create(project, kind="choose", source={"folder": "art"}, family="x")
            items = {item["id"]: item for item in rounds.read(path)["items"]}
            self.assertEqual(items["a"]["provenance"]["version"], 3)
            self.assertEqual(items["b"]["provenance"], other)


class TheFolderCase(unittest.TestCase):
    """Sounds that sit in a folder say where they came from in their item of sources.json or in a file next to them."""

    FULL = {"version": 2, "generator": "a person", "layers": [{"source": "recorded", "file": "hit.wav", "license": "CC0", "address": "https://example.org/hit"}]}

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        (self.project / "keepcool").mkdir()

    def sidecar(self, name: str, document: "dict | None" = None, version: int = 2) -> None:
        (self.art / f"{name}.provenance.json").write_text(json.dumps({"format": "keepcool/provenance", "version": version, **(document or {k: v for k, v in self.FULL.items() if k != "version"})}), encoding="utf-8")

    def items(self) -> "dict[str, dict]":
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="things")
        return {item["id"]: item for item in rounds.read(folder)["items"]}

    def test_a_file_next_to_the_sound_is_its_provenance_when_the_folder_has_no_list(self) -> None:
        (self.art / "hit.wav").write_bytes(wav())
        (self.art / "bare.wav").write_bytes(wav())
        self.sidecar("hit")
        found = self.items()
        self.assertEqual(found["images/hit"]["provenance"]["layers"][0]["license"], "CC0") if "images/hit" in found else None
        by_subject = {item["subject"]: item for item in found.values()}
        self.assertEqual(by_subject["hit"]["provenance"], self.FULL)
        self.assertNotIn("provenance", by_subject["bare"])
        self.assertEqual(len(found), 2, "the file of provenance is not an item")

    def test_the_same_file_next_to_a_sound_of_a_list_and_the_list_wins_when_it_says_its_own(self) -> None:
        for name in ("hit", "blip"):
            (self.art / f"{name}.wav").write_bytes(wav())
        self.sidecar("hit")
        self.sidecar("blip")
        own = {"version": 1, "generator": "list"}
        formats.write(self.art / "sources.json", "sources", {"items": [{"id": "hit", "file": "hit.wav", "family": "things"}, {"id": "blip", "file": "blip.wav", "family": "things", "provenance": own}]})
        found = self.items()
        self.assertEqual(found["hit"]["provenance"], self.FULL)
        self.assertEqual(found["blip"]["provenance"], own)

    def test_a_list_that_carries_the_provenance_in_its_item_needs_no_file(self) -> None:
        (self.art / "hit.wav").write_bytes(wav())
        formats.write(self.art / "sources.json", "sources", {"items": [{"id": "hit", "file": "hit.wav", "family": "things", "provenance": self.FULL}]})
        self.assertEqual(self.items()["hit"]["provenance"], self.FULL)

    def test_a_file_of_version_1_gives_an_item_of_version_1(self) -> None:
        (self.art / "hit.wav").write_bytes(wav())
        (self.art / "hit.provenance.json").write_text(json.dumps({"format": "keepcool/provenance", "version": 1, "generator": "a person"}), encoding="utf-8")
        self.assertEqual(next(iter(self.items().values()))["provenance"]["version"], 1)

    def test_a_file_of_provenance_that_is_not_sound_stops_the_round_and_says_which(self) -> None:
        (self.art / "hit.wav").write_bytes(wav())
        self.sidecar("hit", {"generator": 3})
        with self.assertRaises(rounds.RoundError) as caught:
            self.items()
        self.assertIn("hit.provenance.json", str(caught.exception))

    def test_the_file_of_a_picture_is_not_looked_for(self) -> None:
        from .pictures_for_tests import png

        (self.art / "rose.png").write_bytes(png())
        self.sidecar("rose")
        self.assertNotIn("provenance", next(iter(self.items().values())))

    def test_a_link_that_leads_out_of_the_folder_is_not_followed(self) -> None:
        (self.art / "hit.wav").write_bytes(wav())
        outside = self.root / "outside.json"
        outside.write_text(json.dumps({"format": "keepcool/provenance", "version": 2, "generator": "x", "layers": []}), encoding="utf-8")
        try:
            (self.art / "hit.provenance.json").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("this machine does not let a link be made")
        self.assertNotIn("provenance", next(iter(self.items().values())))


class TheProvenanceCheck(unittest.TestCase):
    """The starter check "sound-provenance": on for every sound, run without the audio environment, marks and nothing else."""

    FULL = TheFolderCase.FULL
    COMFY = {"version": 1, "generator": "comfyui", "workflow": {"name": "music"}, "models": [{"file": "m.safetensors"}], "parameters": {}, "seed": 1}

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "game", self.root / "home"
        art = self.project / "art"
        art.mkdir(parents=True)
        (self.project / "keepcool").mkdir()
        sounds = {
            "whole": self.FULL,
            "comfy": self.COMFY,
            "nothing": None,
            "no-layers": {"version": 2, "generator": "a tool"},
            "thin": {"version": 2, "generator": "a tool", "layers": [{"source": "recorded", "file": "x.wav"}, {"source": "found", "file": "y.wav", "license": "CC0", "address": "https://example.org"}]},
            "no-models": {**self.COMFY, "models": []},
        }
        items = []
        for name, provenance in sounds.items():
            (art / f"{name}.wav").write_bytes(wav())
            items.append({"id": name, "file": f"{name}.wav", "family": "things", **({"provenance": provenance} if provenance else {})})
        formats.write(art / "sources.json", "sources", {"items": items})
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="things")
        self.name = rounds.read(self.folder)["round"]

    def run_checks(self) -> dict:
        with mock.patch.object(audio, "status", return_value={"ready": False}), mock.patch.object(audio, "check", side_effect=audio.AudioError("no environment")):
            outcome = checks.run(self.project, self.name, lambda command: False, self.home)
        return next(entry for entry in outcome["checks"] if entry["rule"] == "starter-sounds-provenance")

    def test_it_is_a_starter_rule_that_is_on_by_default_for_sounds_only(self) -> None:
        rule = next(each for each in rules.with_defaults(self.project) if each["id"] == "starter-sounds-provenance")
        self.assertEqual((rule["kinds"], rule["acts"], rule["default"]), (["audio"], {"as": "check", "keepcool": "sound-provenance"}, True))
        held = {each["id"]: each for each in checks.holding(self.project, self.name)}
        self.assertEqual(sorted(held["starter-sounds-provenance"]["items"]), sorted(["whole", "comfy", "nothing", "no-layers", "thin", "no-models"]))

    def test_it_runs_where_the_audio_environment_is_not_set_up(self) -> None:
        self.assertEqual(self.run_checks()["state"], "done")

    def test_a_complete_provenance_gets_no_mark_and_an_incomplete_or_missing_one_says_what_is_missing(self) -> None:
        entry = self.run_checks()
        self.assertEqual(sorted(entry["items"]), ["no-layers", "no-models", "nothing", "thin"])
        said = {name: marks[0] for name, marks in entry["items"].items()}
        self.assertEqual(said["nothing"]["text"], "no provenance: nothing says where this sound came from or how it was made")
        self.assertEqual(said["nothing"]["measures"], {"generator": None, "gaps": 1, "missing": "provenance"})
        self.assertEqual(said["no-layers"]["text"], "provenance incomplete, missing: layers")
        self.assertEqual(said["thin"]["text"], "provenance incomplete, missing: layer 1 (recorded): license, layer 1 (recorded): address")
        self.assertEqual(said["thin"]["measures"], {"generator": "a tool", "gaps": 2, "missing": "layer 1 (recorded): license; layer 1 (recorded): address"})
        self.assertEqual(said["no-models"]["text"], "provenance incomplete, missing: models")
        self.assertEqual(said["no-models"]["measures"]["generator"], "comfyui")

    def test_the_marks_look_like_those_of_the_other_checks_on_sounds_and_the_page_shows_them(self) -> None:
        entry = self.run_checks()
        self.assertEqual(entry["command"], "keepcool:sound-provenance")
        for marks in entry["items"].values():
            for mark in marks:
                self.assertTrue(formats.measures_ok(mark["measures"]))
                self.assertLessEqual(len(mark["text"]), checks.MOST_TEXT)
        told = checks.for_page(self.project, self.name)
        self.assertTrue(told["nothing"][0]["text"].startswith("A sound says where it came from"))
        self.assertNotIn("whole", told)

    def test_it_only_marks_the_sounds_are_all_still_in_the_round(self) -> None:
        self.run_checks()
        self.assertEqual(len(rounds.read(self.folder)["items"]), 6)

    def test_a_made_layer_with_no_file_and_no_address_gets_no_mark_and_a_taken_one_without_its_address_does(self) -> None:
        made = {"version": 3, "generator": "a tool", "seed": 1, "layers": [{"kind": "made", "source": "tone", "license": "ours"}]}
        taken = {**made, "layers": [{"kind": "taken", "source": "library", "file": "a.wav", "license": "CC0"}]}
        self.assertEqual(checks._provenance_marks({"provenance": made}), [])
        marks = checks._provenance_marks({"provenance": taken})
        self.assertEqual(marks[0]["text"], "provenance incomplete, missing: layer 1 (library): address")

    def test_a_sound_that_a_command_made_is_marked_without_its_seed_in_the_provenance(self) -> None:
        origin = {"seed": 7, "generator": {"command": "make-sfx", "run": ["x"], "cwd": "."}, "recipe": {"name": "sfx"}}
        provenance = {"version": 3, "generator": "a tool", "layers": [{"kind": "made", "source": "tone", "license": "ours"}]}
        marks = checks._provenance_marks({"provenance": provenance, "origin": origin})
        self.assertEqual((marks[0]["text"], marks[0]["measures"]["missing"]), ("provenance incomplete, missing: seed", "seed"))
        self.assertEqual(checks._provenance_marks({"provenance": {**provenance, "seed": 7}, "origin": origin}), [])
        self.assertEqual(checks._provenance_marks({"provenance": provenance}), [], "a sound of a folder has no seed to say")
        free = {"from": "folder", "generator": {"name": "a synthesiser"}}
        self.assertEqual(checks._provenance_marks({"provenance": provenance, "origin": free}), [], "a free origin with a generator of its own is not a recipe's command")
        self.assertEqual(checks._provenance_marks({"provenance": provenance, "origin": {"from": "command", "run": ["x"]}}), [], "a round source is not a job with a seed")

    def test_many_gaps_are_told_in_part_and_all_are_in_the_measures(self) -> None:
        layers = [{"source": f"s{number}"} for number in range(1, 5)]
        marks = checks._provenance_marks({"provenance": {"version": 2, "generator": "a tool", "layers": layers}})
        self.assertIn("and 6 more", marks[0]["text"])
        self.assertEqual(marks[0]["measures"]["gaps"], 12)

    def test_a_rule_of_the_project_may_turn_it_off_as_it_may_any_starter(self) -> None:
        added = rules.accept_starter(self.project, ["sounds-provenance"])
        rules.decide(self.project, added[0]["id"], "retired")
        self.assertNotIn("starter-sounds-provenance", [entry["id"] for entry in checks.holding(self.project, self.name)])


class RuleWordsReachSounds(Project):
    """The words of the rules that hold for sounds go to the workflows of ComfyUI and to the command, by kind and genre; the rules of pictures never do."""

    PICTURE = NoRuleOfPicturesReachesASound.RULE  # "plain background", no kinds

    def rule(self, identifier: str, prompt: str, negative: str, **more: object) -> dict:
        return {**self.PICTURE, "id": identifier, "text": f"rule {identifier}", "acts": {"as": "prompt", "prompt": prompt, "negative": negative}, **more}

    def write_rules(self, *each: dict) -> None:
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": list(each)})

    def setUp(self) -> None:
        super().setUp()
        self.write_rules(
            self.PICTURE,
            self.rule("r-002", "dry", "reverb, echo", kinds=["audio"]),
            self.rule("r-003", "warm", "harsh", kinds=["audio"], genres=["music"]),
            self.rule("r-004", "both", "", kinds=["audio"], genres=["effect"]),
        )
        self.recipe("tunes", MUSIC)
        self.recipe("sfx", EFFECT)
        self.put("recipes", "pics", {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "a potion"}], "seeds": [1]}, "recipe")

    def test_a_picture_gets_the_picture_rule_and_a_sound_gets_the_sound_rules_of_its_genre(self) -> None:
        self.assertEqual(self.jobs("pics")[0]["prompt"], "a potion, plain background")
        music, effect = self.jobs("tunes")[0], self.jobs("sfx")[0]
        self.assertEqual(music["prompt"], "calm village theme, soft piano, strings, dry, warm")
        self.assertEqual([each["id"] for each in music["rules"]], ["r-002", "r-003"])
        self.assertEqual(effect["prompt"], "a wooden door closing, dry, both")
        self.assertEqual([each["id"] for each in effect["rules"]], ["r-002", "r-004"])
        for job in (music, effect):
            self.assertNotIn("plain background", job["prompt"])
            self.assertNotIn("photo", job["negative"])

    def test_the_words_go_into_the_tags_of_the_music_workflow_and_the_prompt_and_negative_of_the_effect_one(self) -> None:
        music, effect = recipes.fill(bundled("music"), self.jobs("tunes")[0]), recipes.fill(bundled("sound-effect"), self.jobs("sfx")[0])
        self.assertEqual(node(music, "prompt")["inputs"]["tags"], "calm village theme, soft piano, strings, dry, warm")
        self.assertEqual(node(effect, "prompt")["inputs"]["text"], "a wooden door closing, dry, both")
        self.assertEqual(node(effect, "negative")["inputs"]["text"], "music, reverb, echo")
        for filled in (music, effect):
            self.assertNotIn("plain background", json.dumps(filled))
            self.assertNotIn("photo", json.dumps(filled))

    def test_the_negative_words_of_a_rule_are_left_out_where_the_workflow_has_no_negative_and_the_plan_says_so(self) -> None:
        job = self.jobs("tunes")[0]
        self.assertEqual(job["negative"], "")
        self.assertEqual(job["rules"], [{"id": "r-002", "scope": {"level": "project"}, "prompt": "dry"}, {"id": "r-003", "scope": {"level": "project"}, "prompt": "warm"}])
        notes = recipes.describe(self.project, "tunes")["notes"]
        self.assertTrue(any("r-002" in note and "no negative prompt" in note for note in notes), notes)
        self.assertNotIn("reverb", json.dumps(recipes.fill(bundled("music"), job)))

    def test_the_plan_names_the_rules_that_add_words_to_sounds(self) -> None:
        self.assertEqual([each["id"] for each in generate._rules_adding_words(self.jobs("sfx"))], ["r-002", "r-004"])

    def test_a_rule_with_a_genre_does_not_hold_for_a_sound_of_another_genre_or_of_none(self) -> None:
        self.recipe("plain", {"family": "plainsfx", "workflow": "sound-effect", "parameters": EFFECT["parameters"], "subjects": [{"name": "door", "prompt": "a door"}], "seeds": [1]})
        job = self.jobs("plain")[0]
        self.assertEqual([each["id"] for each in job["rules"]], ["r-002"], "no genre: a rule that lists genres needs one")

    def test_a_rule_with_classes_adds_its_words_only_to_the_sounds_of_those_classes(self) -> None:
        self.write_rules(self.rule("r-002", "dry", "", kinds=["audio"]), self.rule("r-010", "punchy", "", kinds=["audio"], classes=["impact"]))
        self.recipe("classy", {"family": "classy", "workflow": "sound-effect", "parameters": EFFECT["parameters"], "genre": "effect",
                               "subjects": [{"name": "hit", "prompt": "a hit", "class": "impact"}, {"name": "click", "prompt": "a click", "class": "ui"}, {"name": "plain", "prompt": "a thing"}], "seeds": [1]})
        hit, click, plain = self.jobs("classy")
        self.assertEqual([each["id"] for each in hit["rules"]], ["r-002", "r-010"])
        self.assertEqual(hit["prompt"], "a hit, dry, punchy")
        for job in (click, plain):
            self.assertEqual([each["id"] for each in job["rules"]], ["r-002"])
            self.assertNotIn("punchy", job["prompt"])

    def test_a_rule_that_only_checks_adds_no_words(self) -> None:
        self.write_rules({**self.rule("r-009", "x", "y", kinds=["audio"]), "acts": {"as": "check", "keepcool": "sound-attack"}})
        self.assertEqual(self.jobs("sfx")[0]["rules"], [])

    def test_a_retired_or_proposed_rule_adds_nothing(self) -> None:
        self.write_rules(self.rule("r-002", "dry", "reverb", kinds=["audio"], state="retired"), self.rule("r-003", "warm", "", kinds=["audio"], state="proposed"))
        self.assertEqual(self.jobs("sfx")[0]["rules"], [])

    def test_a_rule_of_a_subject_holds_for_the_sound_of_that_subject_only(self) -> None:
        self.write_rules(self.rule("r-005", "creaky", "", kinds=["audio"], scope={"level": "subject", "name": "door"}))
        self.recipe("two", {**EFFECT, "subjects": [{"name": "door", "prompt": "a door"}, {"name": "bell", "prompt": "a bell"}], "seeds": [1, 2, 3]})
        found = {job["subject"]: job["prompt"] for job in self.jobs("two") if job["seed"] == 1}
        self.assertEqual(found, {"door": "a door, creaky", "bell": "a bell"})


class RuleWordsReachTheCommand(Case):
    def setUp(self) -> None:
        super().setUp()
        base = NoRuleOfPicturesReachesASound.RULE
        sound = {**base, "id": "r-002", "text": "no reverb", "acts": {"as": "prompt", "prompt": "dry, no reverb", "negative": "reverb"}, "kinds": ["audio"]}
        music = {**base, "id": "r-003", "text": "warm", "acts": {"as": "prompt", "prompt": "warm", "negative": ""}, "kinds": ["audio"], "genres": ["music"]}
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [base, sound, music]})
        self.approve()

    def test_the_prompt_the_negative_and_the_rules_of_the_job_have_the_words_of_the_sound_rules_only(self) -> None:
        made, result = self.made()
        self.assertFalse(result["stopped"], result)
        job = self.seen("door-11")["job"]
        self.assertEqual((job["prompt"], job["negative"]), ("a wooden door closing, dry, no reverb", "reverb"))
        self.assertEqual(job["rules"], [{"id": "r-002", "scope": {"level": "project"}, "prompt": "dry, no reverb", "negative": "reverb"}])
        self.assertNotIn("plain background", json.dumps(job))
        self.assertEqual([each["id"] for each in made["rules"]], ["r-002"])
        origin = self.round("sfx-01")["items"][0]["origin"]
        self.assertEqual((origin["prompt"], [each["id"] for each in origin["rules"]]), ("a wooden door closing, dry, no reverb", ["r-002"]))

    def test_a_rule_for_music_reaches_a_command_that_makes_music_and_not_one_that_makes_effects(self) -> None:
        self.recipe({**RECIPE, "genre": "music"}, "tunes")
        self.assertEqual(recipes.plan(self.project, "tunes")[0]["prompt"], "a wooden door closing, dry, no reverb, warm")
        self.assertEqual(recipes.plan(self.project, "sfx")[0]["prompt"], "a wooden door closing, dry, no reverb")


if __name__ == "__main__":
    unittest.main()
