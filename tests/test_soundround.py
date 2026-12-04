"""The round of sounds: redrawing before listening, and correcting what was marked almost right after it.

Pictures are redrawn by what marks them before a person sees the round; sounds go the same way, with a new seed, for ComfyUI and for a command of the
project alike. What a person marked "almost" in a round that was voted is made again by correct(), with a new seed and the words of the note.
"""

import contextlib
import importlib.util
import io
import re
import unittest
from pathlib import Path

from keepcool import formats, generate, rounds, votes

from .test_checks import front_matter
from .test_generate import DOOR, PLUGIN
from .test_generate import Case as GenerateCase
from .test_soundcommand import Case as CommandCase
from .test_sounds import EFFECT, MUSIC


def vote(project: Path, round_name: str, *items: dict) -> None:
    """What a person's answers do to a round: its votes, as review collect writes them."""
    folder = project / "keepcool" / "rounds" / round_name
    answers = folder / "answers.json"
    formats.write(answers, "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": round_name, "kind": "choose", "items": list(items)}})
    votes.write(project, folder)


class Sounds(GenerateCase):
    def setUp(self) -> None:
        super().setUp()
        self.fake.models.append("stable-audio-open-1.0.safetensors")
        self.put("recipes", "tunes", MUSIC, "recipe")
        self.put("recipes", "sfx", EFFECT, "recipe")

    def made(self, recipe: str = "sfx") -> "tuple[dict, dict]":
        made = generate.plan(self.project, recipe, home=self.home)
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        return made, result

    def prompt_sent(self, item: str) -> dict:
        """The workflow of the last job that ComfyUI was given for an item."""
        sent = [entry["prompt"] for entry in self.fake.history.values() if entry["prompt"][3]["keepcool"]["item"] == item]
        return sent[-1][2]


class ThePlanCountsTheRedraws(Sounds):
    def test_the_most_a_plan_of_sounds_may_make_is_three_times_the_sounds_as_for_pictures(self) -> None:
        for recipe, images in (("sfx", 3), ("tunes", 4)):
            with self.subTest(recipe):
                made = generate.plan(self.project, recipe, home=self.home)
                self.assertEqual((made["images"], made["at_most"]), (images, images * 3))

    def test_a_sound_is_redrawn_twice_with_a_new_seed_each_time_and_not_a_third(self) -> None:
        made, result = self.made()
        first = self.redo_it(result["round"], {"door-1": "clicks at the start"}, new_seed=["door-1"])
        self.assertFalse(first["stopped"], first)
        second = self.redo_it(first["round"], {"door-1": "still clicks"}, new_seed=["door-1"])
        seeds = [item["origin"]["seed"] for item in self.round(second["round"])["items"] if item["id"] == "door-1"]
        self.assertNotEqual(seeds, [1])
        document = self.round(second["round"])
        self.assertEqual([(entry["id"], entry["pass"]) for entry in document["redone"]], [("door-1", 1), ("door-1", 2)])
        self.assertEqual(document["redone"][0]["type"], "audio")
        self.refused(lambda: self.redo_it(second["round"], {"door-1": "again"}, new_seed=["door-1"]), "redone 2 times already")
        self.assertEqual(self.state(made)["passes"][-1]["number"], 3)

    def test_what_the_redraws_use_is_counted_in_the_ceiling_the_person_said_yes_to(self) -> None:
        made, result = self.made()
        self.redo_it(result["round"], {"door-1": "x", "door-2": "x", "door-3": "x"}, new_seed=["door-1", "door-2", "door-3"])
        again = self.round("sfx-02")
        second = self.redo_it(again["round"], {"door-1": "x", "door-2": "x", "door-3": "x"}, new_seed=["door-1", "door-2", "door-3"])
        self.assertEqual((second["spent"], second["at_most"]), (9, 9))


class TheAlmostRightAreMadeAgain(Sounds):
    def test_a_sound_marked_almost_is_made_again_with_a_new_seed_and_the_note_in_its_words(self) -> None:
        made, result = self.made()
        vote(self.project, result["round"], {"id": "door-1", "choice": "almost", "almost": {"marks": [], "text": "less echo"}}, {"id": "door-2", "choice": "like", "approved": True})
        done = generate.correct(self.project, result["round"], home=self.home, say=self.said.append)
        self.assertFalse(done["stopped"], done)
        document = self.round(done["round"])
        self.assertEqual((document["corrects"], [item["id"] for item in document["items"]]), ("sfx-01", ["door-1"]))
        item = document["items"][0]
        self.assertEqual((item["type"], item["sound"]["series"], item["before"]["almost"]["text"]), ("audio", 3, "less echo"))
        self.assertTrue((self.project / "keepcool" / "rounds" / done["round"] / item["before"]["file"]).is_file(), "the sound that was is kept next to the new one")
        self.assertNotEqual(item["origin"]["seed"], 1)
        self.assertEqual(item["provenance"]["seed"], item["origin"]["seed"])
        self.assertIn("less echo", item["origin"]["prompt"])
        self.assertEqual(item["origin"]["prompt"], self.prompt_sent("door-1")[next(key for key, each in self.prompt_sent("door-1").items() if each["_meta"]["title"] == "prompt")]["inputs"]["text"])
        self.assertEqual(item["origin"]["changed"]["why"], "almost right: less echo")
        self.assertEqual((done["spent"], done["at_most"]), (4, 9), "it counts in what the plan allows")

    def test_words_that_are_given_replace_the_note_in_the_prompt_and_the_note_stays_in_the_reason(self) -> None:
        made, result = self.made()
        vote(self.project, result["round"], {"id": "door-3", "choice": "almost", "almost": {"marks": [], "text": "meno eco"}})
        done = generate.correct(self.project, result["round"], items=["door-3"], prompt={"door-3": "dry, no reverb"}, negative={"door-3": "echo"}, home=self.home, say=self.said.append)
        item = self.round(done["round"])["items"][0]
        self.assertIn("dry, no reverb", item["origin"]["prompt"])
        self.assertNotIn("meno eco", item["origin"]["prompt"])
        self.assertIn("echo", item["origin"]["negative"])
        self.assertIn("meno eco", item["origin"]["changed"]["why"])

    def test_with_no_note_only_the_seed_changes(self) -> None:
        made, result = self.made()
        vote(self.project, result["round"], {"id": "door-2", "choice": "almost"})
        done = generate.correct(self.project, result["round"], home=self.home, say=self.said.append)
        item = self.round(done["round"])["items"][0]
        self.assertEqual(item["origin"]["prompt"], self.round(result["round"])["items"][1]["origin"]["prompt"])
        self.assertNotEqual(item["origin"]["seed"], 2)

    def test_it_is_refused_for_what_was_not_voted_or_not_almost_right(self) -> None:
        made, result = self.made()
        self.refused(lambda: generate.correct(self.project, result["round"], home=self.home), "has not been voted")
        vote(self.project, result["round"], {"id": "door-1", "choice": "almost"}, {"id": "door-2", "choice": "reject"})
        self.refused(lambda: generate.correct(self.project, result["round"], items=["door-2"], home=self.home), "no item that was almost right", "door-2")
        self.refused(lambda: generate.correct(self.project, result["round"], prompt={"door-3": "x"}, home=self.home), "door-3")

    def test_the_same_correction_again_is_not_made_twice(self) -> None:
        made, result = self.made()
        vote(self.project, result["round"], {"id": "door-1", "choice": "almost", "almost": {"marks": [], "text": "x"}})
        first = generate.correct(self.project, result["round"], home=self.home, say=self.said.append)
        before = len(self.fake.history)
        again = generate.correct(self.project, result["round"], home=self.home, say=self.said.append)
        self.assertEqual((again["round"], len(self.fake.history)), (first["round"], before))

    def test_the_ceiling_of_the_plan_holds_for_a_correction_too(self) -> None:
        made, result = self.made()
        self.redo_it(result["round"], {"door-1": "x", "door-2": "x", "door-3": "x"}, new_seed=["door-1", "door-2", "door-3"])
        again = self.redo_it("sfx-02", {"door-1": "x", "door-2": "x", "door-3": "x"}, new_seed=["door-1", "door-2", "door-3"])
        vote(self.project, again["round"], {"id": "door-1", "choice": "almost", "almost": {"marks": [], "text": "x"}})
        self.refused(lambda: generate.correct(self.project, again["round"], home=self.home), "allows 9 pictures", "make a new plan")


class ACommandIsRunAgainToo(CommandCase):
    def test_a_sound_marked_almost_is_a_new_job_of_the_command_with_a_new_seed_and_the_note(self) -> None:
        self.approve()
        made, result = self.made()
        vote(self.project, result["round"], {"id": "door-11", "choice": "almost", "almost": {"marks": [], "text": "lighter"}})
        done = generate.correct(self.project, result["round"], home=self.home, say=self.said.append)
        self.assertFalse(done["stopped"], done)
        document = rounds.read(self.project / "keepcool" / "rounds" / done["round"])
        item = document["items"][0]
        self.assertEqual((document["corrects"], item["id"], item["before"]["almost"]["text"]), ("sfx-01", "door-11", "lighter"))
        job = self.seen("door-11")["job"]
        self.assertEqual((job["prompt"], job["seed"], job["variant"]), ("a wooden door closing, lighter", item["origin"]["seed"], 1))
        self.assertNotEqual(job["seed"], 11)
        self.assertEqual(item["provenance"]["seed"], job["seed"])

    def test_a_marked_sound_is_redrawn_before_listening_with_a_new_job_of_the_command(self) -> None:
        self.approve()
        made, result = self.made()
        again = generate.redo(self.project, result["round"], {"door-12": "clicks"}, new_seed=["door-12"], home=self.home, say=self.said.append)
        document = rounds.read(self.project / "keepcool" / "rounds" / again["round"])
        self.assertEqual(document["replaces"], result["round"])
        self.assertEqual([(entry["id"], entry["pass"]) for entry in document["redone"]], [("door-12", 1)])
        self.assertNotEqual(self.seen("door-12")["job"]["seed"], 12)
        self.assertEqual(generate.plan(self.project, "sfx", home=self.home, subjects=["door"], include_approved=True)["at_most"], 6)


class TheSkillIsSound(unittest.TestCase):
    """The skill and the agents are texts that Claude Code reads: what they name must be there, and the file must read as the others do."""

    def text(self, *parts: str) -> str:
        return PLUGIN.joinpath(*parts).read_text(encoding="utf-8")

    def test_the_front_matter_is_the_one_of_the_other_skills(self) -> None:
        found = front_matter(PLUGIN / "skills" / "kc-sound" / "SKILL.md")
        self.assertEqual((set(found), found["name"]), ({"name", "description"}, "kc-sound"))
        self.assertTrue(found["description"].startswith('"') and found["description"].endswith('"') and '"' not in found["description"][1:-1], "a description with a colon is quoted")
        self.assertEqual(set(front_matter(PLUGIN / "skills" / "kc-generate" / "SKILL.md")), set(found))

    def test_every_command_and_option_it_calls_is_there(self) -> None:
        spec = importlib.util.spec_from_file_location("door", DOOR)
        assert spec is not None and spec.loader is not None
        door = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(door)
        helps = {}
        for action in ("plan", "run", "redo", "correct"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                generate.main([action, "--help"])
            helps[action] = out.getvalue()
        for path in (("skills", "kc-sound", "SKILL.md"), ("agents", "kc-painter.md")):
            text = self.text(*path)
            for name in set(re.findall(r'kc\.py" (\w+)', text)):
                self.assertIn(name, door.COMMANDS, f"{path[-1]} calls {name}")
            for action, options in re.findall(r"generate (plan|run|redo|correct)([^\n]*)", text):
                for option in re.findall(r"(--[a-z-]+)", options):
                    self.assertIn(option, helps[action], f"{path[-1]}: generate {action} has no {option}")

    def test_it_knows_the_steps_it_hands_to_the_others(self) -> None:
        text = self.text("skills", "kc-sound", "SKILL.md")
        for words in ("recipe check", "generate plan", "at_most", "kc-painter", "kc-reviewer", "generate redo", "--new-seed", "generate correct", "review open", "review collect", "approve store", "audio status", "kc-learn", "kc-review", "comfy stop", "series", "loop", "almost"):
            self.assertIn(words, text)

    def test_the_reviewer_knows_how_to_judge_a_sound_by_its_marks_and_when_to_ask_for_a_redo(self) -> None:
        text = self.text("agents", "kc-reviewer.md")
        for words in ('"redo"', "sound-provenance", "measures", "two passes"):
            self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
