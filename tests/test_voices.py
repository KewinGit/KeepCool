"""Designing a voice: the recipe that says who speaks and what is said, the job that a command of the project is given for it, the pitch of each candidate
measured against a band, and what is approved and exported of the voice that was chosen.

The command is a small Python script that the test writes into the project: it makes a tone whose pitch depends on the seed (and a provenance), as a voice service
of a project would make speech, so the pitch of each candidate is known beforehand. KeepCool itself never makes a voice speak. The first classes need nothing but
the standard library; the ones that measure a pitch run the real audio program, where its libraries are installed (see tests/test_audiolab.py).
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from keepcool import approvals, audio, checks, export, formats, generate, ownchecks, recipes, rounds, soundexport, soundpage, trust, votes
from keepcool.recipes import RecipeError

from .test_soundexport import Case as ExportCase

LIBRARIES = all(importlib.util.find_spec(name) for name in ("numpy", "scipy", "soundfile", "pyloudnorm"))
needs_libraries = unittest.skipUnless(LIBRARIES, "NumPy, SciPy, soundfile and pyloudnorm are not installed here")

#: The fake voice service: seed 1 speaks at 140 Hz, seed 2 at 180, seed 3 at 220, seed 4 at 260. It writes down the job it was given.
SCRIPT = r'''
import json, math, struct, sys, wave
from pathlib import Path

job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = Path(job["out"])
seen = Path(__file__).parent / "seen"
seen.mkdir(exist_ok=True)
(seen / (job["item"] + ".json")).write_text(json.dumps(job), encoding="utf-8")
frequency, rate = 100 + 40 * job["seed"], 16000
with wave.open(str(out / "voice.wav"), "wb") as made:
    made.setnchannels(1)
    made.setsampwidth(2)
    made.setframerate(rate)
    made.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * frequency * n / rate))) for n in range(int(rate * 0.8))))
(out / "provenance.json").write_text(json.dumps({
    "format": "keepcool/provenance", "version": 2, "generator": "fake-voice", "generator_version": "0.1",
    "parameters": {"description": (job.get("voice") or {}).get("description")}, "seed": job["seed"],
    "layers": [{"source": "a voice service of the project", "file": "tools/make_voice.py", "license": "MIT", "address": "https://example.org/voice"}],
}), encoding="utf-8")
'''

DESCRIPTION = "an old woman, warm, a little hoarse"
TEXT = "Who goes there?"
BAND = {"between_hz": [160, 240]}
RECIPE = {
    "family": "voices",
    "generator": {"command": "make-voice"},
    "voice": {"text": TEXT, "language": "en", "candidates": 4, "band": BAND},
    "subjects": [{"name": "granny", "prompt": "an old woman, warm and tired", "voice": {"description": DESCRIPTION}}],
}


class Case(unittest.TestCase):
    """A project with the script of the fake voice service, its declaration in keepcool.json and a recipe of voices that uses it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "game", self.root / "home"
        (self.project / "keepcool").mkdir(parents=True)
        (self.project / "tools").mkdir()
        (self.project / "tools" / "make_voice.py").write_text(SCRIPT, encoding="utf-8")
        self.line = [sys.executable, "tools/make_voice.py", "{job}"]
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"make-voice": {"run": self.line}}})
        self.recipe(RECIPE)

    def recipe(self, document: dict, name: str = "voices") -> None:
        formats.write(self.project / "keepcool" / "recipes" / f"{name}.json", "recipe", document)

    def approve_command(self) -> None:
        trust._record(self.home, self.project, {"c1": {"run": self.line, "cwd": ".", "name": "make-voice"}}, {"c1": "approve"})

    def seen(self, item: str) -> dict:
        return json.loads((self.project / "tools" / "seen" / f"{item}.json").read_text(encoding="utf-8"))

    def refused(self, *words: str, **changes: object) -> None:
        self.recipe({name: value for name, value in {**RECIPE, **changes}.items() if value is not None}, "bad")
        with self.assertRaises(RecipeError) as caught:
            recipes.plan(self.project, "bad")
        for word in words:
            self.assertIn(word, str(caught.exception))

    def make(self) -> Path:
        """Every candidate made by the command, and the folder of the round they are in."""
        self.approve_command()
        made = generate.plan(self.project, "voices", home=self.home)
        result = generate.run(self.project, made["id"], made["images"], home=self.home, say=lambda text: None)
        self.assertFalse(result["stopped"], result)
        [name] = sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir())
        return self.project / "keepcool" / "rounds" / name


class TheRecipeSaysWhoSpeaksAndWhatIsSaid(Case):
    def test_the_number_of_candidates_gives_the_seeds_and_each_job_says_the_voice(self) -> None:
        jobs = recipes.plan(self.project, "voices")
        self.assertEqual([(job["item"], job["seed"], job["variant"]) for job in jobs], [(f"granny-{n}", n, n) for n in (1, 2, 3, 4)])
        self.assertEqual(jobs[0]["sound"], {"genre": "voice", "voice": {"description": DESCRIPTION, "text": TEXT, "language": "en", "candidates": 4, "band": BAND}})

    def test_a_subject_says_who_speaks_and_the_recipe_the_line_and_a_subject_may_change_either(self) -> None:
        self.recipe(
            {
                **RECIPE,
                "subjects": [
                    {"name": "granny", "prompt": "an old woman", "voice": {"description": DESCRIPTION}},
                    {"name": "child", "prompt": "a child", "voice": {"description": "a small child, bright", "text": "I found it!", "band": {"around_hz": 300, "semitones": 4}}},
                ],
            }
        )
        jobs = recipes.plan(self.project, "voices")
        self.assertEqual(len(jobs), 8)
        granny, child = jobs[0]["sound"]["voice"], jobs[4]["sound"]["voice"]
        self.assertEqual((granny["description"], granny["text"], granny["band"]), (DESCRIPTION, TEXT, BAND))
        self.assertEqual((child["description"], child["text"], child["band"], child["language"]), ("a small child, bright", "I found it!", {"around_hz": 300, "semitones": 4}, "en"))

    def test_seeds_may_be_given_instead_of_the_number_if_they_are_as_many(self) -> None:
        self.recipe({**RECIPE, "seeds": [7, 8, 9, 10]}, "seeded")
        self.assertEqual([job["seed"] for job in recipes.plan(self.project, "seeded")], [7, 8, 9, 10])
        self.refused("says 4 candidates and the subject has 2 seeds", seeds=[1, 2])

    def test_a_recipe_of_voices_is_checked_and_written_in_version_2(self) -> None:
        self.assertEqual(recipes.check(self.project, "voices")["problems"], [])
        self.assertEqual(json.loads((self.project / "keepcool" / "recipes" / "voices.json").read_text(encoding="utf-8"))["version"], 2)

    def test_the_description_and_the_text_are_required(self) -> None:
        self.refused('"description" must be a text with something in it', subjects=[{"name": "granny", "prompt": "x"}])
        self.refused('"text" must be a text with something in it', voice={"description": DESCRIPTION, "candidates": 4})
        self.refused('"description" must be a text with something in it', voice={**RECIPE["voice"], "description": "  "}, subjects=[{"name": "granny", "prompt": "x"}])  # type: ignore[dict-item]

    def test_the_other_fields_are_checked(self) -> None:
        for voice, words in (
            ({"language": "english"}, '"language" must be a language tag'),
            ({"candidates": 0}, 'from 1 to 32, found 0'),
            ({"candidates": 2.5}, 'from 1 to 32, found 2.5'),
            ({"loud": True}, '"loud" is not a field of a voice'),
            ({"band": [100, 200]}, '"band" must be an object'),
        ):
            with self.subTest(voice=voice):
                self.refused(words, voice={**RECIPE["voice"], **voice})  # type: ignore[dict-item]

    def test_the_band_is_in_hertz_or_in_semitones_around_a_centre(self) -> None:
        good = ({"between_hz": [100, 200]}, {"around_hz": 150}, {"around_hz": 150, "semitones": 4}, {"around_hz": 150, "semitones": 4, "most_spread": 7}, {"between_hz": [100, 200], "most_spread": 12})
        for band in good:
            with self.subTest(band=band):
                self.assertEqual(formats.voice_problems({"description": "d", "text": "t", "band": band}, "voice"), [])
        bad = (
            ({}, "exactly one of"),
            ({"between_hz": [100, 200], "around_hz": 150}, "exactly one of"),
            ({"between_hz": [200, 100]}, "the first under the second"),
            ({"between_hz": [10, 100]}, "20 to 5000"),
            ({"around_hz": 6000}, "from 20 to 5000"),
            ({"around_hz": 150, "semitones": -1}, "from 0 to 48"),
            ({"around_hz": 150, "width": 3}, '"width" is not a parameter'),
            ({"between_hz": 100}, "two numbers"),
        )
        for band, words in bad:
            with self.subTest(band=band):
                found = formats.voice_problems({"description": "d", "text": "t", "band": band}, "voice")
                self.assertTrue(any(words in problem and problem.startswith('voice: "band"') for problem in found), found)

    def test_the_band_in_hertz_is_what_the_check_of_pitch_reads(self) -> None:
        self.assertEqual(formats.voice_band_hz({"between_hz": [100, 200]}), (100.0, 200.0))
        low, high = formats.voice_band_hz({"around_hz": 200, "semitones": 12})
        self.assertEqual((round(low, 6), round(high, 6)), (100.0, 400.0))
        low, high = formats.voice_band_hz({"around_hz": 200})  # one semitone each way, as the check has it
        self.assertEqual((round(low, 2), round(high, 2)), (188.77, 211.89))

    def test_a_voice_is_for_a_command_and_says_so_for_a_workflow(self) -> None:
        self.refused('"voice" is for a recipe made by a command', generator=None, workflow="sound-effect")

    def test_the_genre_of_a_voice_is_voice(self) -> None:
        self.refused('is of the genre "voice", and this one says "effect"', genre="effect")
        self.recipe({**RECIPE, "genre": "voice"}, "said")
        self.assertEqual(recipes.plan(self.project, "said")[0]["sound"]["genre"], "voice")

    def test_a_command_recipe_of_the_genre_voice_without_a_voice_is_a_recipe_of_sounds_as_before(self) -> None:
        self.recipe({"family": "voices", "generator": {"command": "make-voice"}, "genre": "voice", "subjects": [{"name": "granny", "prompt": "x"}], "seeds": [3, 4]}, "plain")
        jobs = recipes.plan(self.project, "plain")
        self.assertEqual([(job["seed"], job["sound"]) for job in jobs], [(3, {"genre": "voice"}), (4, {"genre": "voice"})])
        self.assertEqual(recipes.check(self.project, "plain")["problems"], [])

    def test_two_long_names_with_one_slug_in_a_recipe_with_candidates_only_are_planned(self) -> None:
        names = ["a very long name of a character that goes on and on and on, the first", "a very long name of a character that goes on and on and on, the second"]
        self.recipe({**RECIPE, "subjects": [{"name": name, "prompt": "x", "voice": {"description": "d"}} for name in names]}, "long")
        self.assertEqual(len(recipes.plan(self.project, "long")), 8)
        self.assertEqual(recipes.check(self.project, "long")["problems"], [])

    def test_the_approval_of_a_series_of_voices_is_the_recipe_saying_series(self) -> None:
        self.recipe({**RECIPE, "series": 2}, "series")
        self.assertEqual({job["sound"]["series"] for job in recipes.plan(self.project, "series")}, {2})


class TheCommandIsGivenTheVoice(Case):
    def test_the_job_has_the_voice_at_the_top_in_version_2_and_not_in_the_sound_of_the_recipe(self) -> None:
        self.make()
        job = self.seen("granny-3")
        self.assertEqual((job["format"], job["version"]), ("keepcool/soundjob", 2))
        self.assertEqual(job["voice"], {"description": DESCRIPTION, "text": TEXT, "language": "en", "candidates": 4, "band": BAND})
        self.assertEqual(job["recipe"]["sound"], {"genre": "voice"})
        self.assertEqual((job["subject"], job["variant"], job["seed"]), ("granny", 3, 3))
        formats.loads(json.dumps(job), "job.json", "soundjob")

    def test_each_candidate_has_its_own_seed_and_provenance(self) -> None:
        folder = self.make()
        items = rounds.read(folder)["items"]
        self.assertEqual([(item["id"], item["origin"]["seed"], item["provenance"]["seed"]) for item in items], [(f"granny-{n}", n, n) for n in (1, 2, 3, 4)])
        self.assertEqual({item["sound"]["voice"]["description"] for item in items}, {DESCRIPTION})

    def test_a_job_that_is_not_a_voice_is_still_version_1_and_has_no_voice(self) -> None:
        self.recipe({"family": "beeps", "generator": {"command": "make-voice"}, "genre": "effect", "subjects": [{"name": "beep", "prompt": "a beep"}], "seeds": [1]}, "beeps")
        self.approve_command()
        made = generate.plan(self.project, "beeps", home=self.home)
        generate.run(self.project, made["id"], made["images"], home=self.home, say=lambda text: None)
        job = self.seen("beep-1")
        self.assertEqual(job["version"], 1)
        self.assertNotIn("voice", job)

    def test_a_job_file_of_version_1_still_reads(self) -> None:
        old = {"format": "keepcool/soundjob", "version": 1, "item": "a-1", "subject": "a", "variant": 1, "seed": 1, "recipe": {}, "prompt": "p", "negative": "", "rules": [], "out": "/x"}
        self.assertEqual(formats.loads(json.dumps(old), "old.json", "soundjob")["version"], 2)


class TheVoiceThatWasChosen(ExportCase):
    """The export of an approved voice, with the stand-in for the audio program that test_soundexport.py has."""

    VOICE = {"description": DESCRIPTION, "text": TEXT, "language": "en"}

    def test_the_description_has_who_speaks_and_what_is_said(self) -> None:
        self.approve("voices", "Granny", genre="voice", voice={**self.VOICE, "candidates": 4, "band": BAND})
        told = self.exported("--family", "voices", "--to", "game/audio")
        self.assertEqual(told["sounds"][0]["subjects"], ["Granny"])
        [variant] = self.description("voices")["sounds"]["Granny"]["variants"]
        self.assertEqual((variant["genre"], variant["voice"]), ("voice", self.VOICE), "what the round was asked for, not what only concerned the round")
        self.assertNotIn("pitch", variant, "a round whose page was never opened has no measures, and none is made up")

    def test_a_sound_that_is_no_voice_has_neither_field(self) -> None:
        self.approve("sfx", "door", genre="effect", voice=self.VOICE)
        self.exported("--family", "sfx", "--to", "game/audio")
        [variant] = self.description()["sounds"]["door"]["variants"]
        self.assertNotIn("voice", variant)
        self.assertNotIn("pitch", variant)

    def test_the_pitch_of_a_voice_with_no_description_is_exported_too(self) -> None:
        pitch = {"median_hz": 180.0, "p10_hz": 150.0, "p90_hz": 210.0, "voiced": 0.8}
        self.assertEqual(soundexport._voice_fields({"genre": "voice"}, {"pitch": pitch})["pitch"]["median_hz"], 180.0)
        self.assertNotIn("voice", soundexport._voice_fields({"genre": "voice"}, {"pitch": pitch}))

    def test_every_voice_of_a_series_says_it(self) -> None:
        self.approve("voices", "Crowd", count=2, series=2, genre="voice", voice=self.VOICE)
        self.exported("--family", "voices", "--to", "game/audio")
        variants = self.description("voices")["sounds"]["Crowd"]["variants"]
        self.assertEqual([variant["voice"] for variant in variants], [self.VOICE, self.VOICE])

    def test_the_pitch_is_the_one_measured_with_its_spread_worked_out_if_the_measures_lack_it(self) -> None:
        about = {"genre": "voice", "voice": self.VOICE}
        pitch = {"median_hz": 180.0, "p10_hz": 150.0, "p90_hz": 210.0, "voiced": 0.8}
        found = soundexport._voice_fields(about, {"pitch": pitch})
        self.assertEqual(found["pitch"], {"median_hz": 180.0, "p10_hz": 150.0, "p90_hz": 210.0, "spread_semitones": 5.825, "voiced_fraction": 0.8})
        self.assertEqual(soundexport._voice_fields(about, {"pitch": {**pitch, "spread_semitones": 5.9}})["pitch"]["spread_semitones"], 5.9)
        self.assertEqual(soundexport._voice_fields(about, None), {"voice": self.VOICE})
        self.assertEqual(soundexport._voice_fields({"genre": "effect", "voice": self.VOICE}, {"pitch": pitch}), {})

    def test_a_description_that_says_the_voice_wrongly_is_not_written(self) -> None:
        variant = {"file": "a.sounds/x.ogg", "sha256": "0" * 64, "format": "ogg", "duration_s": 1.0, "sample_rate": 22050, "channels": 1, "loop": False, "genre": "voice", "loudness": {"method": "lufs", "level": -20.0, "target": None, "limited": False}, "true_peak_dbfs": -6.0, "seed": 1, "provenance": None, "notes": []}
        self.assertEqual(formats._sound_variant_problems("v", {**variant, "voice": self.VOICE, "pitch": {"median_hz": 180.0, "voiced_fraction": 0.9}}), [])
        for changes in ({"voice": {"description": "d"}}, {"voice": "granny"}, {"pitch": {"median_hz": "high"}}, {"pitch": {"loudness": 3}}):
            with self.subTest(changes=changes):
                self.assertTrue(formats._sound_variant_problems("v", {**variant, **changes}))


@needs_libraries
class Measured(Case):
    """The candidates measured by the real audio program: this Python is the environment."""

    def setUp(self) -> None:
        super().setUp()
        audio.use(self.home, sys.executable)
        self.folder = self.make()
        self.outcome = checks.run(self.project, self.folder.name, lambda command: True, self.home)
        self.measures = soundpage.prepare(self.project, self.folder, rounds.read(self.folder), self.home)

    def band_entry(self) -> dict:
        return next(entry for entry in self.outcome["checks"] if entry["rule"] == checks.RECIPE_BAND)

    def test_the_pitch_of_each_candidate_is_measured_with_its_spread_and_voiced_fraction(self) -> None:
        assert self.measures is not None
        self.assertTrue(self.measures["ready"], self.measures)
        for number in (1, 2, 3, 4):
            pitch = self.measures["items"][f"granny-{number}"]["measures"]["pitch"]
            self.assertAlmostEqual(pitch["median_hz"], 100 + 40 * number, delta=3)
            self.assertLess(pitch["spread_semitones"], 1.0, "a steady tone has hardly any spread")
            self.assertGreater(pitch["voiced"], 0.9)

    def test_the_recipe_band_acts_as_the_check_of_pitch_and_marks_the_candidates_out_of_it(self) -> None:
        entry = self.band_entry()
        self.assertEqual((entry["command"], entry["state"]), ("keepcool:sound-pitch", "done"))
        self.assertEqual(sorted(entry["items"]), ["granny-1", "granny-4"])
        low, high = entry["items"]["granny-1"][0], entry["items"]["granny-4"][0]
        self.assertIn("semitones under the band of 160", low["text"])
        self.assertIn("semitones over the band of 160", high["text"])
        self.assertAlmostEqual(low["measures"]["f0_median_hz"], 140, delta=3)
        self.assertEqual((low["measures"]["band_low_hz"], low["measures"]["band_high_hz"]), (160.0, 240.0))

    def test_a_mark_hides_nothing_and_the_page_is_given_it_with_the_rule(self) -> None:
        self.assertEqual([item["id"] for item in rounds.read(self.folder)["items"]], [f"granny-{n}" for n in (1, 2, 3, 4)])
        told = checks.for_page(self.project, self.folder.name)
        self.assertTrue(told["granny-1"][0]["text"].startswith("The band of pitch of the voice recipe: the pitch is"))
        self.assertNotIn("granny-2", told)
        self.assertEqual([rule["id"] for rule in checks.holding(self.project, self.folder.name) if rule.get("recipe")], [checks.RECIPE_BAND])

    def test_a_band_that_says_no_spread_does_not_mark_the_spread_of_speech(self) -> None:
        self.assertEqual(ownchecks.problems("sound-pitch", {"most_spread": checks.UNLIMITED_SPREAD, **BAND}), [], "the largest spread of the check is what a recipe's band starts from")

    def test_a_voice_is_approved_with_its_description_its_text_its_language_and_its_measures(self) -> None:
        told = self.store("granny-2")
        self.assertEqual((told["stored"], told["problems"]), (["voices/granny-2"], []))
        [entry] = formats.read(self.project / "keepcool" / "registry.json", "registry")["approved"]
        sound = entry["sound"]
        self.assertEqual((sound["genre"], sound["voice"]), ("voice", {"description": DESCRIPTION, "text": TEXT, "language": "en"}))
        self.assertEqual(sorted(sound["measures"]), ["active_rms_dbfs", "duration_s", "loudness_lufs", "pitch", "true_peak_dbfs"])
        self.assertAlmostEqual(sound["measures"]["pitch"]["median_hz"], 180, delta=3)
        self.assertIn("spread_semitones", sound["measures"]["pitch"])
        self.assertEqual((sound["provenance"]["generator"], sound["provenance"]["seed"]), ("fake-voice", 2))

    def test_the_checks_tell_the_pitch_of_every_voice_in_its_band_or_out(self) -> None:
        self.assertEqual(sorted(self.outcome["pitch"]), [f"granny-{n}" for n in (1, 2, 3, 4)])
        self.assertAlmostEqual(self.outcome["pitch"]["granny-2"]["median_hz"], 180, delta=3)
        self.assertIn("spread_semitones", self.outcome["pitch"]["granny-2"])
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["pitch"], self.outcome["pitch"])

    def test_a_voice_measured_before_the_spread_was_kept_is_shown_with_it(self) -> None:
        path = self.folder / "listening" / "listening.json"
        kept = formats.read(path, "listening")
        for entry in kept["items"].values():
            del entry["measures"]["pitch"]["spread_semitones"]
        formats.write(path, "listening", kept)
        again = soundpage.prepare(self.project, self.folder, rounds.read(self.folder), self.home)
        assert again is not None
        self.assertIn("spread_semitones", again["items"]["granny-2"]["measures"]["pitch"])

    def test_a_candidate_out_of_the_band_is_approved_all_the_same(self) -> None:
        told = self.store("granny-1")
        self.assertEqual((told["stored"], told["problems"]), (["voices/granny-1"], []))

    def test_one_voice_is_approved_for_a_subject(self) -> None:
        told = self.store("granny-2", "granny-3")
        self.assertEqual(told["stored"], [], "nothing says which one is meant, so none is kept")
        self.assertEqual(sorted(problem["item"] for problem in told["problems"]), ["granny-2", "granny-3"])
        self.assertIn('"granny-2", "granny-3"', told["problems"][0]["problem"])
    def test_a_candidate_whose_file_is_gone_does_not_make_the_other_one_refused(self) -> None:
        [item] = [each for each in rounds.read(self.folder)["items"] if each["id"] == "granny-2"]
        (self.folder / item["file"]).unlink()
        told = self.store("granny-2")
        self.assertEqual((told["stored"], [problem["item"] for problem in told["problems"]]), ([], ["granny-2"]))
    def test_the_export_carries_the_voice_and_its_pitch_so_that_the_sample_can_be_the_reference_of_a_voice_service(self) -> None:
        self.store("granny-2")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = export.main(["--project", str(self.project), "--home", str(self.home), "--family", "voices", "--to", "game/audio"])
        self.assertEqual((code, err.getvalue()), (0, ""), err.getvalue())
        document = formats.read(self.project / "game" / "audio" / "voices.sounds.json", "sounds")
        [variant] = document["sounds"]["granny"]["variants"]
        self.assertEqual(variant["voice"], {"description": DESCRIPTION, "text": TEXT, "language": "en"})
        self.assertEqual(sorted(variant["pitch"]), ["median_hz", "p10_hz", "p90_hz", "spread_semitones", "voiced_fraction"])
        self.assertAlmostEqual(variant["pitch"]["median_hz"], 180, delta=3)
        self.assertGreater(variant["pitch"]["voiced_fraction"], 0.9)
        self.assertTrue((self.project / "game" / "audio" / variant["file"]).is_file(), "the reference sample is the file that is exported")

    def store(self, *approved: str) -> dict:
        answers = [{"id": name, "choice": "like", "approved": True} for name in approved]
        formats.write(self.folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": self.folder.name, "kind": "choose", "items": answers}})
        votes.write(self.project, self.folder)
        return approvals.store(self.project, self.folder.name)


if __name__ == "__main__":
    unittest.main()
