"""Rules that say which kinds of item they hold for, and the checks on sounds as a round runs them.

The audio environment is replaced here by an answer made up on the spot (as test_audio.py does), so nothing here needs NumPy: what the checks find
in a sound is tested in test_soundchecks.py, with the real program.
"""

import contextlib
import io
import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from keepcool import audio, checks, formats, learning, ownchecks, rounds, rules

from .pictures_for_tests import RED, png
from .test_learning import FAMILY, PROMPT, Case as LearningCase, reject
from .test_recipes import Case as RecipeCase

SOUND_KEYS = ["sounds-clipping", "sounds-near-silence", "sounds-dc-offset", "sounds-long-silence"]  # the starter checks that run in the audio environment
PROVENANCE_KEY = "sounds-provenance"  # the one that is on by default too and runs without it
SAID = {"version": 2, "generator": "a tool", "layers": [{"source": "a library", "file": "a.wav", "license": "CC0", "address": "https://example.org/a"}]}  # a provenance that says enough


def own(name: str, **parameters: object) -> dict:
    return {"as": "check", "keepcool": name, **({"with": parameters} if parameters else {})}


def made(identifier: str = "r-001", acts: "dict | None" = None, **more: object) -> dict:
    return {
        "id": identifier,
        "text": f"Rule {identifier}.",
        "state": "active",
        "scope": {"level": "project"},
        "acts": acts or {"as": "prompt", "prompt": "bright", "negative": "dull"},
        "defect": f"defect {identifier}",
        "evidence": [],
        "origin": "note",
        "created": "2026-01-31T09:00:00Z",
        "history": [{"at": "2026-01-31T09:00:00Z", "state": "active"}],
        **more,
    }


def wav_bytes(seconds: float = 0.1) -> bytes:
    """A small, true WAV file (a tone of 440 Hz, 16 bit, mono, 8 kHz)."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * n / 8000))) for n in range(int(8000 * seconds))))
    return buffer.getvalue()


class TheFormat(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "rules.json"

    def version(self) -> int:
        return json.loads(self.path.read_text(encoding="utf-8"))["version"]

    def test_a_file_without_kinds_is_written_as_before_and_read_as_the_current_version(self) -> None:
        formats.write(self.path, "rules", {"rules": [made()]})
        self.assertEqual(self.version(), 1)
        formats.write(self.path, "rules", {"rules": [made(acts=own("ground", row=3))]})
        self.assertEqual(self.version(), 2)
        self.assertEqual(formats.read(self.path, "rules")["version"], 4)

    def test_a_file_with_kinds_or_genres_is_version_3(self) -> None:
        formats.write(self.path, "rules", {"rules": [made(kinds=["audio"])]})
        self.assertEqual(self.version(), 3)
        formats.write(self.path, "rules", {"rules": [made(kinds=["audio"], genres=["effect", "voice"])]})
        self.assertEqual(formats.read(self.path, "rules")["rules"][0]["genres"], ["effect", "voice"])

    def test_files_of_version_1_and_2_are_still_read_and_their_rules_hold_for_pictures_only(self) -> None:
        for version in (1, 2):
            with self.subTest(version=version):
                self.path.write_text(json.dumps({"format": "keepcool/rules", "version": version, "rules": [made()]}), encoding="utf-8")
                document = formats.read(self.path, "rules")
                self.assertEqual(document["version"], 4)
                rule = document["rules"][0]
                self.assertNotIn("kinds", rule)
                self.assertEqual([kind for kind in formats.RULE_KINDS if rules.holds_for(rule, kind, "effect")], ["image", "animation"])

    def test_a_file_of_a_newer_version_is_refused(self) -> None:
        self.path.write_text(json.dumps({"format": "keepcool/rules", "version": 5, "rules": []}), encoding="utf-8")
        with self.assertRaisesRegex(formats.FormatError, "version 5"):
            formats.read(self.path, "rules")

    def test_what_a_rule_may_say_of_its_kinds_and_genres(self) -> None:
        for good in ({}, {"kinds": ["audio"]}, {"kinds": ["image", "animation"]}, {"kinds": ["image", "audio"], "genres": ["music"]}, {"kinds": ["audio"], "genres": ["music", "effect", "voice", "ambience"]}):
            with self.subTest(good=good):
                self.assertEqual(rules.check_rule(made(**good)), [])
        for bad in (
            {"kinds": []},
            {"kinds": "audio"},
            {"kinds": ["sound"]},
            {"kinds": ["audio", "audio"]},
            {"kinds": [None]},
            {"kinds": ["audio"], "genres": []},
            {"kinds": ["audio"], "genres": ["noise"]},
            {"kinds": ["audio"], "genres": "music"},
            {"kinds": ["image"], "genres": ["music"]},
            {"genres": ["music"]},
        ):
            with self.subTest(bad=bad):
                self.assertTrue(rules.check_rule(made(**bad)), bad)

    def test_a_file_with_classes_is_version_4_and_older_files_read_the_same_without_them(self) -> None:
        formats.write(self.path, "rules", {"rules": [made(kinds=["audio"], genres=["effect"])]})
        self.assertEqual(self.version(), 3)  # what an older KeepCool reads as before: nothing says classes
        formats.write(self.path, "rules", {"rules": [made(kinds=["audio"], classes=["impact", "ui_2"])]})
        self.assertEqual(self.version(), 4)
        self.assertEqual(formats.read(self.path, "rules")["rules"][0]["classes"], ["impact", "ui_2"])
        for version in (1, 2, 3):
            with self.subTest(version=version):
                self.path.write_text(json.dumps({"format": "keepcool/rules", "version": version, "rules": [made(kinds=["audio"]) if version == 3 else made()]}), encoding="utf-8")
                rule = formats.read(self.path, "rules")["rules"][0]
                self.assertNotIn("classes", rule)
                self.assertEqual(rules.holds_for(rule, "audio", "effect", sound_class="impact"), version == 3)  # as it did before: classes do not matter to a rule that lists none

    def test_what_a_rule_may_say_of_its_classes(self) -> None:
        for good in ({"classes": ["impact"]}, {"classes": ["impact", "ui", "Stinger-2", "a_b"]}, {"classes": ["x" * 40]}, {"genres": ["effect"], "classes": ["impact"]}):
            with self.subTest(good=good):
                self.assertEqual(rules.check_rule(made(kinds=["audio"], **good)), [])
        for bad, words in (
            ({"classes": []}, '"classes" must be a list'),
            ({"classes": "impact"}, '"classes" must be a list'),
            ({"classes": ["impact", "impact"]}, "none twice"),
            ({"classes": ["interface sounds"]}, '"classes" must be a list'),
            ({"classes": [""]}, '"classes" must be a list'),
            ({"classes": [3]}, '"classes" must be a list'),
            ({"classes": ["x" * 41]}, '"classes" must be a list'),
            ({"classes": None}, '"classes" must be a list'),
        ):
            with self.subTest(bad=bad):
                self.assertIn(words, " ".join(rules.check_rule(made(kinds=["audio"], **bad))))
        for bad in ({"classes": ["impact"]}, {"kinds": ["image"], "classes": ["impact"]}, {"kinds": ["animation"], "classes": ["impact"]}):
            with self.subTest(images=bad):
                self.assertIn('field "classes" goes with sounds', " ".join(rules.check_rule(made(**bad))))

    def test_a_class_is_a_name(self) -> None:
        self.assertIsNone(formats.class_problem("impact"))
        for bad in ("", "two words", "a/b", "é", "x" * 41, None, 3, ["a"]):
            with self.subTest(bad=bad):
                self.assertIn("must be a name", formats.class_problem(bad) or "")

    def test_what_a_sound_may_say_of_its_class(self) -> None:
        self.assertEqual(formats.sound_problems({"genre": "effect", "class": "impact"}, "sound"), [])
        self.assertEqual(formats.sound_problems({"class": "ui-1"}, "sound"), [])
        for bad in ("", "two words", 3, None):
            with self.subTest(bad=bad):
                self.assertIn('"class" must be a name', " ".join(formats.sound_problems({"class": bad}, "sound")))

    def test_a_check_on_sounds_holds_for_sounds_and_one_on_frames_never(self) -> None:
        self.assertEqual(rules.check_rule(made(acts=own("sound-clipping"), kinds=["audio"])), [])
        for bad in ({}, {"kinds": ["image"]}, {"kinds": ["audio", "image"]}):
            with self.subTest(bad=bad):
                self.assertIn('"kinds": ["audio"]', " ".join(rules.check_rule(made(acts=own("sound-clipping"), **bad))))
        self.assertEqual(rules.check_rule(made(acts=own("ground", row=3), kinds=["animation"])), [])
        self.assertIn("not at sounds", " ".join(rules.check_rule(made(acts=own("ground", row=3), kinds=["audio"]))))
        self.assertEqual(rules.check_rule(made(acts={"as": "check", "command": "look"}, kinds=["audio"])), [])  # a command of the project may look at sounds

    def test_the_parameters_of_the_checks_on_sounds_are_checked_when_a_rule_is_written(self) -> None:
        for acts in (own("sound-duration", min_s=0.1, max_s=2), own("sound-pitch", between_hz=[100, 200]), own("sound-pitch", around_hz=440, semitones=2), own("sound-loop-seam", every=True), own("sound-variants", most_correlation=0.8)):
            with self.subTest(acts=acts):
                self.assertEqual(formats.acts_problems(acts), [])
        for acts in (
            own("sound-duration", min_s=3, max_s=2),
            own("sound-duration", min_s=-1),
            own("sound-pitch"),
            own("sound-pitch", around_hz=440, between_hz=[100, 200]),
            own("sound-pitch", between_hz=[200, 100]),
            own("sound-pitch", between_hz=[100]),
            own("sound-loop-seam", every="yes"),
            own("sound-clipping", most_run=0),
            own("sound-true-peak", ceiling=-1),
            own("sound-loudness", target=5),
        ):
            with self.subTest(acts=acts):
                self.assertTrue(formats.acts_problems(acts))

    def test_the_finer_parameters_of_edges_attack_silences_clipping_and_format_are_checked_too(self) -> None:
        for acts in (
            own("sound-edges", samples=1, start_level_db=-60, end_level_db=-80),
            own("sound-edges", percent=5, only="end", level_db=-60),
            own("sound-edges", ms=0.001),
            own("sound-attack", onset_db=-50, peak_window_ms=150),
            own("sound-silences", total_s=8, min_s=2, head_s=5),
            own("sound-clipping", any_sign=True, most_run=2),
            own("sound-clipping", most_clipped=200, threshold=0.9943),
            own("sound-format", container="WAV", sample_rate=48000, channels=1, bit_depth=24, encoding="pcm"),
            own("sound-format", channels=2),
            own("sound-format", container="wav", bit_depth=8),
            own("sound-format", container="WAVEX"),
            own("sound-format", container="Ogg", bit_depth=64),
        ):
            with self.subTest(acts=acts):
                self.assertEqual(formats.acts_problems(acts), [])
        for acts in (
            own("sound-edges", ms=1, samples=1),
            own("sound-edges", samples=1, percent=5),
            own("sound-edges", samples=0),
            own("sound-edges", percent=101),
            own("sound-edges", only="middle"),
            own("sound-edges", start_level_db=3),
            own("sound-attack", onset_db=5),
            own("sound-attack", peak_window_ms=0),
            own("sound-clipping", any_sign="yes"),
            own("sound-clipping", most_clipped=-1),
            own("sound-clipping", most_clipped=1.5),
            own("sound-silences", total_s=-1),
            own("sound-format"),
            own("sound-format", container="W AV"),
            own("sound-format", container="WAVE"),
            own("sound-format", container="Vorbis"),
            own("sound-format", container="opus"),
            own("sound-format", bit_depth=7),
            own("sound-format", bit_depth=20),
            own("sound-format", bit_depth=True),
            own("sound-attack", peak_window_ms=150),
            own("sound-format", container=3),
            own("sound-format", encoding="ulaw"),
            own("sound-format", channels=0),
            own("sound-format", sample_rate=48000.5),
        ):
            with self.subTest(acts=acts):
                self.assertTrue(formats.acts_problems(acts))

    def test_the_starter_rules_say_their_kinds_and_a_starter_file_is_checked_for_them(self) -> None:
        for entry in rules.starter("en"):
            if ownchecks.REGISTRY.get(entry["acts"].get("keepcool"), None) and ownchecks.REGISTRY[entry["acts"]["keepcool"]].looks_at == ownchecks.SOUNDS:
                self.assertEqual(entry["kinds"], ["audio"])
            else:
                self.assertNotIn("kinds", entry)
        document = formats.read(rules.STARTER_FILE, "starter")
        document["rules"][-1] = {**document["rules"][-1], "kinds": ["image"]}
        with self.assertRaisesRegex(formats.FormatError, "kinds"):
            formats.write(self.path, "starter", document)

    def test_the_readable_file_says_the_classes_of_a_rule(self) -> None:
        text = rules.readable([made(kinds=["audio"], genres=["effect"], classes=["impact", "ui"]), made("r-002", kinds=["audio"], classes=["bed"])], "en")
        self.assertIn("for sounds, genres effect, classes impact, ui", text)
        self.assertIn("for sounds, classes bed", text)
        self.assertIn("per suoni, classi bed", rules.readable([made(kinds=["audio"], classes=["bed"])], "it"))

    def test_the_readable_file_says_what_a_rule_holds_for(self) -> None:
        text = rules.readable([made(kinds=["audio"], genres=["effect", "voice"]), made("r-002")], "en")
        self.assertIn("for sounds, genres effect, voice", text)
        self.assertEqual(text.count("for sounds"), 1)
        self.assertIn("per suoni, generi effect, voice", rules.readable([made(kinds=["audio"], genres=["effect", "voice"])], "it"))


class Holding(unittest.TestCase):
    def test_a_rule_with_no_kinds_holds_for_pictures_and_animations_and_never_for_a_sound(self) -> None:
        rule = made()
        self.assertEqual([rules.holds_for(rule, kind) for kind in (None, "image", "animation", "audio")], [True, True, True, False])
        self.assertFalse(rules.holds_for(rule, "audio", "effect"))

    def test_a_rule_that_names_kinds_holds_for_those(self) -> None:
        rule = made(kinds=["animation"])
        self.assertEqual([rules.holds_for(rule, kind) for kind in (None, "image", "animation", "audio")], [True, False, True, False])
        sounds = made(kinds=["audio"])
        self.assertEqual([rules.holds_for(sounds, kind) for kind in (None, "image", "animation", "audio")], [False, False, False, True])
        both = made(kinds=["image", "audio"])
        self.assertEqual([rules.holds_for(both, kind) for kind in ("image", "animation", "audio")], [True, False, True])

    def test_a_rule_limited_to_genres_holds_for_a_sound_of_one_of_them_that_is_known(self) -> None:
        rule = made(kinds=["audio"], genres=["effect", "voice"])
        self.assertEqual([rules.holds_for(rule, "audio", genre) for genre in ("effect", "voice", "music", "ambience", None)], [True, True, False, False, False])
        self.assertTrue(rules.holds_for(rule, "audio", None, any_genre=True))
        self.assertTrue(rules.holds_for(made(kinds=["audio"]), "audio", None))  # no genres listed: any sound, whatever it says of its genre

    def test_a_rule_limited_to_classes_holds_for_a_sound_of_one_of_them_and_not_for_one_with_no_class(self) -> None:
        rule = made(kinds=["audio"], classes=["impact", "ui"])
        self.assertEqual([rules.holds_for(rule, "audio", "effect", sound_class=name) for name in ("impact", "ui", "bed", None)], [True, True, False, False])
        self.assertTrue(rules.holds_for(rule, "audio", None, any_genre=True))  # to show what holds for sounds in general
        self.assertTrue(rules.holds_for(made(kinds=["audio"]), "audio", "effect", sound_class=None))  # a rule that lists none is as it was
        self.assertTrue(rules.holds_for(made(kinds=["audio"]), "audio", None, sound_class="impact"))
        self.assertFalse(rules.holds_for(rule, None))  # it is not for pictures

    def test_classes_and_genres_and_kinds_together_all_have_to_fit(self) -> None:
        rule = made(kinds=["audio"], genres=["effect"], classes=["impact"])
        self.assertTrue(rules.holds_for(rule, "audio", "effect", sound_class="impact"))
        self.assertFalse(rules.holds_for(rule, "audio", "music", sound_class="impact"))
        self.assertFalse(rules.holds_for(rule, "audio", "effect", sound_class="ui"))
        self.assertFalse(rules.holds_for(rule, "audio", None, sound_class="impact"))
        self.assertFalse(rules.holds_for(rule, "image", "effect", sound_class="impact"))
        both = made(kinds=["image", "audio"], classes=["impact"])
        self.assertTrue(rules.holds_for(both, "image"))  # classes are about sounds: a picture is not asked
        self.assertFalse(rules.holds_for(both, "audio", sound_class="ui"))

    def test_the_class_of_an_item_is_read_with_care(self) -> None:
        self.assertEqual(rules.item_class({"sound": {"class": "impact"}}), "impact")
        for item in ({}, {"sound": None}, {"sound": "impact"}, {"sound": {}}, {"sound": {"class": None}}, {"sound": {"class": 3}}, {"sound": {"class": "two words"}}, {"sound": ["impact"]}, None):
            with self.subTest(item=item):
                self.assertIsNone(rules.item_class(item))  # type: ignore[arg-type]

    def test_applying_and_the_words_for_a_prompt_take_the_class_into_account(self) -> None:
        plain = made("r-001", kinds=["audio"], acts={"as": "prompt", "prompt": "close"})
        impacts = made("r-002", kinds=["audio"], classes=["impact"], acts={"as": "prompt", "prompt": "punchy", "negative": "tail"})
        every = [plain, impacts]
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio", sound_class="impact")], ["r-001", "r-002"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio", sound_class="ui")], ["r-001"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio")], ["r-001"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio", any_genre=True)], ["r-001", "r-002"])
        self.assertEqual(rules.prompt_parts(every, "audio", sound_class="impact"), (["close", "punchy"], ["tail"]))
        self.assertEqual(rules.prompt_parts(every, "audio", sound_class="ui"), (["close"], []))
        self.assertEqual(rules.prompt_parts(every, "audio"), (["close"], []))

    def test_add_and_decide_keep_the_classes_of_a_rule(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = Path(folder.name)
        added = rules.add(project, text="Impacts are short.", scope={"level": "project"}, acts=own("sound-duration", max_s=1), defect="too long", origin="note", state="proposed", kinds=["audio"], classes=["impact"])
        self.assertEqual((added["kinds"], added["classes"]), (["audio"], ["impact"]))
        self.assertNotIn("genres", added)
        again = rules.decide(project, added["id"], "active", classes=["impact", "ui"])
        self.assertEqual(rules.load(project)[0]["classes"], ["impact", "ui"])
        self.assertEqual(again["classes"], ["impact", "ui"])
        self.assertEqual(json.loads((project / "keepcool" / "rules.json").read_text(encoding="utf-8"))["version"], 4)
        with self.assertRaisesRegex(rules.RulesError, "classes"):
            rules.add(project, text="x", scope={"level": "project"}, acts=own("sound-duration", max_s=1), defect="y", origin="note", kinds=["audio"], classes=["two words"])
        with self.assertRaisesRegex(rules.RulesError, "classes"):
            rules.add(project, text="x", scope={"level": "project"}, acts={"as": "guidance"}, defect="z", origin="note", kinds=["image"], classes=["impact"])
        self.assertEqual(len(rules.load(project)), 1)

    def test_the_genre_of_an_item_is_read_with_care(self) -> None:
        self.assertEqual(rules.item_genre({"sound": {"genre": "music"}}), "music")
        for item in ({}, {"sound": None}, {"sound": "music"}, {"sound": {}}, {"sound": {"genre": None}}, {"sound": {"genre": 3}}, {"sound": {"genre": "jingle"}}, {"sound": ["music"]}, None):
            with self.subTest(item=item):
                self.assertIsNone(rules.item_genre(item))  # type: ignore[arg-type]

    def test_applying_gives_the_rules_of_the_kind_asked_and_pictures_when_none_is(self) -> None:
        picture, sound = made("r-001"), made("r-002", kinds=["audio"])
        effects = made("r-003", kinds=["audio"], genres=["effect"])
        every = [picture, sound, effects]
        self.assertEqual([rule["id"] for rule in rules.applying(every)], ["r-001"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="image")], ["r-001"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio")], ["r-002"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio", genre="effect")], ["r-002", "r-003"])
        self.assertEqual([rule["id"] for rule in rules.applying(every, kind="audio", any_genre=True)], ["r-002", "r-003"])

    def test_the_words_for_a_prompt_go_to_the_kind_that_they_are_for(self) -> None:
        pictures = made("r-001", acts={"as": "prompt", "prompt": "flat colours", "negative": "shadow"})
        sounds = made("r-002", acts={"as": "prompt", "prompt": "short and dry", "negative": "reverb"}, kinds=["audio"])
        effects = made("r-003", acts={"as": "prompt", "prompt": "no music"}, kinds=["audio"], genres=["effect"])
        every = [pictures, sounds, effects]
        self.assertEqual(rules.prompt_parts(rules.applying(every)), (["flat colours"], ["shadow"]))
        self.assertEqual(rules.prompt_parts(rules.applying(every, kind="audio", genre="effect"), "audio", "effect"), (["short and dry", "no music"], ["reverb"]))
        self.assertEqual(rules.prompt_parts(rules.applying(every, kind="audio", genre="voice"), "audio", "voice"), (["short and dry"], ["reverb"]))
        # Asked of a list that nobody filtered, it still takes only what is for its kind.
        self.assertEqual(rules.prompt_parts(every), (["flat colours"], ["shadow"]))
        self.assertEqual(rules.prompt_parts(every, "audio"), (["short and dry"], ["reverb"]))
        self.assertEqual(rules.prompt_parts(every, "audio", "effect"), (["short and dry", "no music"], ["reverb"]))

    def test_add_and_decide_keep_the_kinds_and_genres_of_a_rule(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = Path(folder.name)
        added = rules.add(project, text="Short sounds.", scope={"level": "project"}, acts=own("sound-duration", max_s=2), defect="too long", origin="note", state="proposed", kinds=["audio"], genres=["effect"])
        self.assertEqual((added["kinds"], added["genres"]), (["audio"], ["effect"]))
        again = rules.decide(project, added["id"], "active", genres=["effect", "voice"])
        self.assertEqual((again["kinds"], again["genres"]), (["audio"], ["effect", "voice"]))
        self.assertEqual(rules.load(project)[0]["genres"], ["effect", "voice"])
        with self.assertRaises(rules.RulesError):
            rules.add(project, text="x", scope={"level": "project"}, acts=own("ground", row=1), defect="y", origin="note", kinds=["audio"])
        self.assertEqual(len(rules.load(project)), 1)

    def test_a_starter_rule_that_is_taken_keeps_its_kinds(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        added = rules.accept_starter(Path(folder.name), ["sounds-clipping"])
        self.assertEqual((added[0]["kinds"], added[0]["acts"]["with"]["most_run_ms"]), (["audio"], 8))
        self.assertEqual([rule["starter"] for rule in rules.defaults(Path(folder.name))], ["frames-silhouette-jump", "frames-colours", "frames-stray-pixels", "sounds-near-silence", "sounds-dc-offset", "sounds-long-silence", "sounds-provenance"])


class Learned(LearningCase):
    def sounds(self) -> None:
        self.vote("hits-01", {**reject("h-1", subject="hit"), "type": "audio"}, {**reject("h-2", subject="hit"), "type": "audio"}, {**reject("h-3", subject="hit"), "type": "audio"}, family="effects")

    def document(self, **more: object) -> dict:
        return {"text": "A hit is short.", "defect": "long tail", "origin": "rejects", "guess": "They were all too long.", "scopes": [{"level": "family", "name": "effects"}], "acts": [own("sound-duration", max_s=1)], "evidence": [{"round": "hits-01", "item": name} for name in ("h-1", "h-2", "h-3")], **more}

    def test_a_rule_whose_evidence_is_all_sounds_is_for_sounds(self) -> None:
        self.sounds()
        told = learning.propose(self.project, self.document())
        self.assertEqual(told["rule"]["kinds"], ["audio"])
        self.assertEqual(rules.load(self.project)[0]["kinds"], ["audio"])
        self.assertNotIn("genres", rules.load(self.project)[0])

    def test_a_rule_dictated_in_the_note_of_a_round_of_sounds_is_for_sounds(self) -> None:
        self.sounds()
        learning.record(self.project, "hits-01", {"sorted": {"rules": [{"text": "Sounds are short.", "defect": "long tail"}]}})
        told = learning.propose(self.project, {"text": "Sounds are short.", "defect": "long tail", "origin": "note", "guess": "The person asked.", "scopes": [FAMILY], "acts": [{"as": "guidance"}], "evidence": [], "note": {"round": "hits-01", "index": 0}})
        self.assertEqual(told["rule"]["kinds"], ["audio"])

    def test_a_rule_about_pictures_stays_as_it_was(self) -> None:
        self.three_rejects()
        told = learning.propose(self.project, {"text": "One subject.", "defect": "two objects", "origin": "rejects", "guess": "g", "scopes": [FAMILY], "acts": [PROMPT], "evidence": [{"round": "potions-01", "item": "a-1"}, {"round": "potions-01", "item": "a-2"}, {"round": "potions-02", "item": "b-1"}]})
        self.assertNotIn("kinds", told["rule"])

    def test_the_document_may_say_the_kinds_and_the_genres(self) -> None:
        self.sounds()
        told = learning.propose(self.project, self.document(genres=["effect"]))
        self.assertEqual((told["rule"]["kinds"], told["rule"]["genres"]), (["audio"], ["effect"]))

    def test_the_document_may_say_the_classes_and_they_make_the_rule_one_for_sounds(self) -> None:
        self.sounds()
        told = learning.propose(self.project, self.document(classes=["impact"]))
        self.assertEqual((told["rule"]["kinds"], told["rule"]["classes"]), (["audio"], ["impact"]))
        self.assertEqual(rules.load(self.project)[0]["classes"], ["impact"])
        with self.assertRaisesRegex(learning.LearningError, "classes"):
            learning.propose(self.project, self.document(defect="other defect", classes=["two words"]))

    def test_show_says_the_classes_of_a_rule(self) -> None:
        self.sounds()
        self.set_rules(made("r-002", acts=own("sound-clipping"), kinds=["audio"], classes=["impact"]))
        told = learning.show(self.project, "hits-01")["rules"]
        self.assertEqual([(rule["id"], rule.get("classes")) for rule in told], [("r-002", ["impact"])])

    def test_every_way_of_acting_that_is_offered_must_fit_the_kinds(self) -> None:
        self.sounds()
        with self.assertRaisesRegex(learning.LearningError, "looks at the frames"):
            learning.propose(self.project, self.document(acts=[own("sound-duration", max_s=1), own("ground", row=3)]))
        with self.assertRaisesRegex(learning.LearningError, "kinds"):
            learning.propose(self.project, self.document(kinds=["image"], genres=["music"]))
        self.assertEqual(rules.load(self.project), [])

    def test_show_gives_the_rules_that_hold_for_the_kinds_of_the_round_and_says_theirs(self) -> None:
        self.sounds()
        self.set_rules(made("r-001"), made("r-002", acts=own("sound-clipping"), kinds=["audio"], genres=["effect"]))
        told = learning.show(self.project, "hits-01")["rules"]
        self.assertEqual([(rule["id"], rule.get("kinds"), rule.get("genres")) for rule in told], [("r-002", ["audio"], ["effect"])])
        self.vote("potions-05", reject("p-1"), family="potions")
        self.assertEqual([rule["id"] for rule in learning.show(self.project, "potions-05")["rules"]], ["r-001"])


class Saying(LearningCase):
    """What a rule says is said for its kinds of item: sounds and pictures do not stand in each other's way, and are not counted together."""

    def noise_of(self, round_name: str, *names: str, audio: bool) -> None:
        self.vote(round_name, *({**reject(name, subject=name, reasons=["noise"]), "type": "audio" if audio else "image"} for name in names), family="effects")

    def picture_rule(self, **more: object) -> dict:
        from .test_learning import make_rule

        return make_rule("r-001", defect="noise", scope={"level": "project"}, **more)

    def test_a_rule_stands_in_the_way_only_of_a_rule_for_the_same_kinds(self) -> None:
        picture, sound = made("r-001", defect="noise"), made("r-002", defect="noise", kinds=["audio"])
        project = {"level": "project"}
        self.assertFalse(rules.may_propose([picture], "noise", project, []))
        self.assertTrue(rules.may_propose([picture], "noise", project, [], ["audio"]))
        self.assertFalse(rules.may_propose([sound], "noise", project, [], ["audio"]))
        self.assertTrue(rules.may_propose([sound], "noise", project, []))
        self.assertTrue(rules.may_propose([made("r-003", defect="noise", kinds=["animation"])], "noise", project, []))  # another set of kinds says another thing

    def test_sounds_rejected_for_a_defect_become_due_though_a_picture_rule_has_the_same_defect(self) -> None:
        self.set_rules(self.picture_rule())
        self.noise_of("hits-01", "h-1", "h-2", audio=True)
        self.noise_of("hits-02", "h-3", audio=True)
        due = learning.due(self.project)["defects"]
        self.assertEqual([(entry["defect"], entry.get("kinds"), entry["number"]) for entry in due], [("noise", ["audio"], 3)])
        told = learning.propose(self.project, {"text": "No noise in a sound.", "defect": "noise", "origin": "rejects", "guess": "g", "scopes": [{"level": "family", "name": "effects"}], "acts": [{"as": "guidance"}], "evidence": due[0]["evidence"]})
        self.assertEqual(told["rule"]["kinds"], ["audio"])
        self.assertEqual(learning.due(self.project)["defects"], [])  # and now that rule says it

    def test_sounds_and_pictures_rejected_for_the_same_defect_are_counted_apart(self) -> None:
        self.noise_of("hits-01", "h-1", "h-2", audio=True)
        self.noise_of("pots-01", "p-1", audio=False)
        self.assertEqual(learning.due(self.project)["defects"], [])  # two of each is not three
        self.noise_of("pots-02", "p-2", "p-3", audio=False)
        due = learning.due(self.project)["defects"]
        self.assertEqual([(entry.get("kinds"), entry["number"]) for entry in due], [(None, 3)])
        sounds = [one for one in learning.defects(self.project)["defects"] if one.get("kinds")]
        self.assertEqual(sum(slot["number"] for slot in sounds[0]["scopes"]), 2)

    def classed(self, round_name: str, named: str, *names: str, sent: "str | None" = None) -> None:
        """Sounds of the class `named` (an effect each), rejected for noise."""
        items = [{**reject(name, subject=name, reasons=["noise"]), "type": "audio", "sound": {"genre": "effect", "class": named}} for name in names]
        self.vote(round_name, *items, family="effects", **({"sent": sent} if sent else {}))

    def impact_rule(self, **more: object) -> dict:
        return made("r-001", defect="noise", kinds=["audio"], classes=["impact"], **more)

    def test_a_rule_for_one_class_stands_in_the_way_only_of_a_rule_that_it_covers(self) -> None:
        project, rule = {"level": "project"}, self.impact_rule()
        for classes, genres, free in (
            (["impact"], None, False),  # the same sounds
            (["ui"], None, True),  # other sounds
            (["impact", "ui"], None, True),  # wider than the rule
            (None, None, True),  # every sound
            ([None], None, True),  # sounds with no class, which no list covers
            (["impact", None], None, True),
        ):
            with self.subTest(classes=classes, genres=genres):
                self.assertEqual(rules.may_propose([rule], "noise", project, [], ["audio"], genres, classes), free)
        by_genre = made("r-002", defect="noise", kinds=["audio"], genres=["effect"])
        self.assertFalse(rules.may_propose([by_genre], "noise", project, [], ["audio"], ["effect"], None))
        self.assertTrue(rules.may_propose([by_genre], "noise", project, [], ["audio"], ["music"], None))
        self.assertTrue(rules.may_propose([by_genre], "noise", project, [], ["audio"], None, None))
        for state in ("proposed", "rejected"):  # what is waiting, or was said no to, for one class says nothing of another
            self.assertTrue(rules.may_propose([{**rule, "state": state}], "noise", project, [], ["audio"], None, ["ui"]))

    def test_sounds_of_another_class_than_the_rule_s_become_due(self) -> None:
        self.set_rules(self.impact_rule())
        self.classed("fx-01", "ui", "u-1", "u-2")
        self.classed("fx-02", "ui", "u-3")
        due = learning.due(self.project)["defects"]
        self.assertEqual([(entry["defect"], entry["number"], entry.get("kinds")) for entry in due], [("noise", 3, ["audio"])])
        self.assertEqual(learning.defects(self.project)["defects"][0]["scopes"][0].keys() & {"traits"}, set())  # what is counted for the rules is not told to the person

    def test_sounds_of_the_class_of_the_rule_are_not_due_and_a_mix_with_one_of_another_class_is(self) -> None:
        self.set_rules(self.impact_rule())
        self.classed("fx-01", "impact", "i-1", "i-2", "i-3")
        self.assertEqual(learning.due(self.project)["defects"], [])
        self.classed("fx-02", "ui", "u-1")
        self.assertEqual(len(learning.due(self.project)["defects"]), 1)

    def test_a_rule_for_a_class_can_be_proposed_from_the_rejections_of_another(self) -> None:
        self.set_rules(self.impact_rule())
        self.classed("fx-01", "ui", "u-1", "u-2", "u-3")
        document = {"text": "No noise in interface sounds.", "defect": "noise", "origin": "rejects", "guess": "g", "scopes": [{"level": "family", "name": "effects"}], "acts": [{"as": "guidance"}], "evidence": [{"round": "fx-01", "item": name} for name in ("u-1", "u-2", "u-3")]}
        told = learning.propose(self.project, {**document, "classes": ["ui"]})
        self.assertEqual(told["rule"]["classes"], ["ui"])
        with self.assertRaisesRegex(learning.LearningError, "waiting for a decision"):
            learning.propose(self.project, {**document, "classes": ["ui"], "text": "Again."})  # the rule of its own class is there now

    def test_the_rule_of_the_class_itself_still_stops_a_second_one(self) -> None:
        self.set_rules(self.impact_rule())
        self.classed("fx-01", "impact", "i-1", "i-2", "i-3")
        document = {"text": "Again.", "defect": "noise", "origin": "rejects", "guess": "g", "scopes": [{"level": "family", "name": "effects"}], "acts": [{"as": "guidance"}], "evidence": [{"round": "fx-01", "item": name} for name in ("i-1", "i-2", "i-3")], "classes": ["impact"]}
        with self.assertRaisesRegex(learning.LearningError, "says it already"):
            learning.propose(self.project, document)

    def test_a_defect_comes_back_only_in_the_sounds_the_rule_holds_for(self) -> None:
        self.set_rules(self.impact_rule())
        self.classed("fx-01", "ui", "u-1", sent="2026-02-20T09:00:00Z")
        self.assertEqual(learning.due(self.project)["returning"], [])
        self.classed("fx-02", "impact", "i-1", sent="2026-02-21T09:00:00Z")
        self.assertEqual([(one["rule"], one["items"]) for one in learning.due(self.project)["returning"]], [("r-001", ["i-1"])])

    def test_evidence_of_sounds_and_pictures_together_is_refused_for_one_rule(self) -> None:
        self.noise_of("hits-01", "h-1", "h-2", audio=True)
        self.noise_of("pots-01", "p-1", audio=False)
        document = {"text": "No noise.", "defect": "noise", "origin": "rejects", "guess": "g", "scopes": [{"level": "family", "name": "effects"}], "acts": [{"as": "guidance"}], "evidence": [{"round": "hits-01", "item": "h-1"}, {"round": "hits-01", "item": "h-2"}, {"round": "pots-01", "item": "p-1"}]}
        with self.assertRaisesRegex(learning.LearningError, "sounds and of pictures"):
            learning.propose(self.project, document)
        self.assertEqual(rules.load(self.project), [])


class Recipe(RecipeCase):
    def test_a_recipe_draws_pictures_so_what_a_rule_says_of_animations_or_sounds_is_not_added(self) -> None:
        self.style()
        self.recipe()
        self.rules(self.rule("r-001", prompt="flat"), {**self.rule("r-002", prompt="moving"), "kinds": ["animation"]}, {**self.rule("r-003", prompt="quiet"), "kinds": ["audio"]}, {**self.rule("r-004", prompt="still"), "kinds": ["image"]})
        job = self.plan()[0]
        self.assertEqual([rule["id"] for rule in job["rules"]], ["r-001", "r-004"])
        self.assertNotIn("moving", job["prompt"])
        self.assertIn("still", job["prompt"])


class Round(unittest.TestCase):
    """A round of one picture and sounds, with the audio environment replaced by an answer."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        self.home = self.root / "home"
        art = self.project / "art"
        art.mkdir(parents=True)
        (art / "rose.png").write_bytes(png(RED))
        for name in ("hit", "theme", "blip"):
            (art / f"{name}.wav").write_bytes(wav_bytes())
        formats.write(
            art / "sources.json",
            "sources",
            {
                "items": [
                    {"id": "rose", "subject": "rose", "file": "rose.png", "family": "things"},
                    {"id": "hit", "subject": "hit", "file": "hit.wav", "family": "things", "sound": {"genre": "effect", "class": "impact", "duration": 0.1}, "provenance": SAID},
                    {"id": "theme", "subject": "theme", "file": "theme.wav", "family": "things", "sound": {"genre": "music", "class": "bed", "loop": True, "loudness": -16}, "provenance": SAID},
                    {"id": "blip", "subject": "blip", "file": "blip.wav", "family": "things", "provenance": SAID},
                ]
            },
        )
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="things")
        self.round = rounds.read(self.folder)["round"]
        self.jobs: "list[dict]" = []

    def rule(self, acts: dict, **more: object) -> str:
        return rules.add(self.project, text="A rule.", scope={"level": "project"}, acts=acts, defect=f"defect {len(rules.load(self.project))}", origin="note", state="active", **more)["id"]  # type: ignore[arg-type]

    def environment(self, answer: object = None, ready: bool = True) -> "contextlib.ExitStack":
        def check(job: dict, home: object = None) -> dict:
            self.jobs.append(job)
            if answer is None:
                return {"results": [{"rule": request["rule"], "items": {}} for request in job["requests"]]}
            return answer(job) if callable(answer) else answer  # type: ignore[operator]

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(audio, "check", side_effect=check))
        stack.enter_context(mock.patch.object(audio, "status", return_value={"ready": ready}))
        return stack

    def held(self) -> "dict[str, dict]":
        return {rule["id"]: rule for rule in checks.holding(self.project, self.round)}

    def test_the_starter_checks_on_sounds_hold_for_sounds_only(self) -> None:
        held = self.held()
        self.assertEqual(sorted(held), sorted(f"starter-{key}" for key in [*SOUND_KEYS, PROVENANCE_KEY]))
        for rule in held.values():
            self.assertEqual((rule["items"], rule["kinds"], rule["default"]), (["hit", "theme", "blip"], ["audio"], True))

    def test_a_rule_with_no_kinds_does_not_hold_for_a_sound_and_one_that_names_the_kind_or_the_genre_does(self) -> None:
        prompt = self.rule({"as": "prompt", "prompt": "bright"})
        guidance = self.rule({"as": "guidance"})
        sounds = self.rule({"as": "guidance"}, kinds=["audio"])
        effects = self.rule(own("sound-attack"), kinds=["audio"], genres=["effect"])
        both = self.rule({"as": "guidance"}, kinds=["image", "audio"], genres=["music"])
        held = self.held()
        self.assertEqual((held[prompt]["items"], held[guidance]["items"]), (["rose"], ["rose"]))
        self.assertEqual(held[sounds]["items"], ["hit", "theme", "blip"])
        self.assertEqual(held[effects]["items"], ["hit"])  # the genre of blip is not known, and a rule that lists genres needs it
        self.assertEqual(held[both]["items"], ["rose", "theme"])

    def test_a_rule_with_classes_holds_only_for_the_sounds_of_those_classes(self) -> None:
        impacts = self.rule(own("sound-duration", max_s=0.05), kinds=["audio"], classes=["impact"])
        either = self.rule({"as": "guidance"}, kinds=["audio"], classes=["bed", "impact"])
        nobody = self.rule({"as": "guidance"}, kinds=["audio"], classes=["ui"])
        musical = self.rule({"as": "guidance"}, kinds=["audio"], genres=["music"], classes=["impact"])
        everyone = self.rule({"as": "guidance"}, kinds=["audio"])
        held = self.held()
        self.assertEqual(held[impacts]["items"], ["hit"])
        self.assertEqual(held[either]["items"], ["hit", "theme"])  # blip says no class, and is not held by a rule that lists classes
        self.assertNotIn(nobody, held)
        self.assertNotIn(musical, held)  # the genre and the class both have to fit: hit is an effect, theme is not of the class impact
        self.assertEqual(held[everyone]["items"], ["hit", "theme", "blip"])
        self.assertEqual(held[impacts]["classes"], ["impact"])
        self.assertNotIn("classes", held[everyone])

    def test_the_checks_are_asked_for_the_sounds_of_the_class_and_are_told_the_class_of_each(self) -> None:
        impacts = self.rule(own("sound-duration", max_s=0.05), kinds=["audio"], classes=["impact"])
        beds = self.rule(own("sound-loop-seam", most_steps=3), kinds=["audio"], classes=["bed"])
        every = self.rule(own("sound-true-peak", ceiling_dbtp=-1), kinds=["audio"])
        with self.environment():
            checks.run(self.project, self.round, lambda command: True, self.home)
        job = self.jobs[0]
        self.assertEqual({request["rule"]: request["items"] for request in job["requests"]}[impacts], ["hit"])
        self.assertEqual({request["rule"]: request["items"] for request in job["requests"]}[beds], ["theme"])
        self.assertEqual({request["rule"]: request["items"] for request in job["requests"]}[every], ["hit", "theme", "blip"])
        self.assertEqual((job["sounds"]["hit"]["class"], job["sounds"]["theme"]["class"]), ("impact", "bed"))
        self.assertNotIn("class", job["sounds"]["blip"])

    def test_a_check_that_is_a_command_of_the_project_does_not_hold_for_sounds_unless_asked(self) -> None:
        old = self.rule({"as": "check", "command": "look"})
        new = self.rule({"as": "check", "command": "listen"}, kinds=["audio"])
        held = self.held()
        self.assertEqual((held[old]["items"], held[new]["items"]), (["rose"], ["hit", "theme", "blip"]))

    def test_one_call_of_the_audio_environment_runs_every_check_of_every_sound(self) -> None:
        loops = self.rule(own("sound-loop-seam", most_steps=3), kinds=["audio"])
        effects = self.rule(own("sound-duration", max_s=0.05), kinds=["audio"], genres=["effect"])
        with self.environment():
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual(len(self.jobs), 1)
        job = self.jobs[0]
        self.assertEqual(sorted(job["sounds"]), ["blip", "hit", "theme"])
        self.assertEqual(job["sounds"]["hit"]["genre"], "effect")
        self.assertEqual(job["sounds"]["hit"]["duration"], 0.1)
        self.assertEqual((job["sounds"]["theme"]["loop"], job["sounds"]["theme"]["loudness"]), (True, -16))
        self.assertNotIn("genre", job["sounds"]["blip"])  # an item that says nothing of its sound has no genre (a "sound" that is not an object is refused when the round is made)
        self.assertTrue(Path(job["sounds"]["hit"]["file"]).is_file())
        self.assertEqual({request["rule"]: (request["check"], request["items"], request["with"]) for request in job["requests"]}[effects], ("sound-duration", ["hit"], {"max_s": 0.05}))
        self.assertEqual({request["rule"] for request in job["requests"]}, {loops, effects, *(f"starter-{key}" for key in SOUND_KEYS)})
        self.assertEqual({entry["state"] for entry in outcome["checks"]}, {"done"})
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], outcome["checks"])

    def test_a_round_with_no_sound_never_calls_the_audio_environment(self) -> None:
        stills = self.project / "stills"
        stills.mkdir()
        (stills / "a.png").write_bytes(png(RED))
        name = rounds.read(rounds.create(self.project, kind="choose", source={"folder": "stills"}, family="things"))["round"]
        with self.environment(answer=lambda job: self.fail("nothing to run")):
            self.assertEqual(checks.run(self.project, name, lambda command: True, self.home)["checks"], [])

    def test_the_marks_come_with_the_measures_that_led_to_them_to_the_file_and_the_page(self) -> None:
        answer = {"results": [{"rule": "starter-sounds-clipping", "items": {"hit": [{"text": "40 samples in a row at or above 0.999 of full scale", "measures": {"longest_run_samples": 40, "most_run": 32, "threshold": 0.999}}]}}]}
        with self.environment(answer):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        entry = next(each for each in outcome["checks"] if each["rule"] == "starter-sounds-clipping")
        self.assertEqual((entry["state"], entry["command"]), ("done", "keepcool:sound-clipping"))
        self.assertEqual(entry["items"], {"hit": [{"text": "40 samples in a row at or above 0.999 of full scale", "measures": {"longest_run_samples": 40, "most_run": 32, "threshold": 0.999}}]})
        stored = formats.read(self.folder / "checks.json", "checks")
        self.assertEqual(next(each for each in stored["checks"] if each["rule"] == "starter-sounds-clipping")["items"]["hit"][0]["measures"]["most_run"], 32)
        told = checks.for_page(self.project, self.round)
        self.assertEqual(list(told), ["hit"])
        self.assertTrue(told["hit"][0]["text"].endswith("40 samples in a row at or above 0.999 of full scale"))
        self.assertTrue(told["hit"][0]["text"].startswith("A sound does not clip"))

    def test_measures_that_are_not_plain_numbers_are_refused_like_any_other_bad_mark(self) -> None:
        for measures in ({"deep": {"a": 1}}, {"list": [1, 2]}, {"nan": float("nan")}, [1], "x", {str(n): n for n in range(31)}):
            with self.subTest(measures=measures):
                answer = {"results": [{"rule": "starter-sounds-clipping", "items": {"hit": [{"text": "x", "measures": measures}]}}]}
                with self.environment(answer):
                    outcome = checks.run(self.project, self.round, lambda command: True, self.home)
                entry = next(each for each in outcome["checks"] if each["rule"] == "starter-sounds-clipping")
                self.assertEqual(entry["state"], "failed")
                self.assertIn("measures", entry["problem"])

    def test_a_mark_may_be_made_of_a_text_alone_and_a_file_of_marks_without_measures_is_read(self) -> None:
        answer = {"results": [{"rule": "starter-sounds-clipping", "items": {"hit": ["a text"]}}]}
        with self.environment(answer):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual(next(each for each in outcome["checks"] if each["rule"] == "starter-sounds-clipping")["items"], {"hit": [{"text": "a text"}]})

    def test_a_sound_that_cannot_be_read_is_a_problem_of_that_item_and_the_other_marks_stay(self) -> None:
        answer = {"results": [{"rule": "starter-sounds-clipping", "items": {"hit": [{"text": "clipped", "measures": {"most_run": 32}}]}, "problems": {"theme": "this is not a sound that can be read: unknown format"}}]}
        with self.environment(answer):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        entry = next(each for each in outcome["checks"] if each["rule"] == "starter-sounds-clipping")
        self.assertEqual(entry["state"], "done")
        self.assertEqual(list(entry["items"]), ["hit"])
        self.assertEqual(entry["problem"], "theme: this is not a sound that can be read: unknown format")

    def test_a_file_that_is_no_longer_in_the_round_is_a_problem_of_that_item(self) -> None:
        (self.folder / rounds.read(self.folder)["items"][1]["file"]).unlink()
        with self.environment():
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertNotIn("hit", self.jobs[0]["sounds"])
        entry = next(each for each in outcome["checks"] if each["rule"] == "starter-sounds-clipping")
        self.assertEqual(entry["state"], "done")
        self.assertIn("hit: the sound images/hit.wav is not a file of the round", entry["problem"])
        self.assertTrue(all("hit" not in request["items"] for request in self.jobs[0]["requests"]))

    def test_without_the_audio_environment_the_checks_are_not_run_and_the_result_says_how_to_set_it_up(self) -> None:
        self.rule(own("sound-attack"), kinds=["audio"])
        with mock.patch.object(audio, "status", return_value={"ready": False}), mock.patch.object(audio, "check", side_effect=audio.AudioError("there is no environment for sounds")):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        needing = [entry for entry in outcome["checks"] if entry["rule"] != f"starter-{PROVENANCE_KEY}"]
        self.assertEqual({entry["state"] for entry in needing}, {"not run"})
        for entry in needing:
            self.assertIn("python kc.py audio setup", entry["problem"])
            self.assertEqual(entry["items"], {})
        self.assertEqual(next(entry for entry in outcome["checks"] if entry["rule"] == f"starter-{PROVENANCE_KEY}")["state"], "done")  # it needs no environment
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["version"], 2)  # "not run" is what version 2 of the checks added

    def test_an_environment_that_is_there_and_fails_is_a_failure_with_its_own_words(self) -> None:
        with mock.patch.object(audio, "status", return_value={"ready": True}), mock.patch.object(audio, "check", side_effect=audio.AudioError("the audio program ended with 1")):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual({(entry["state"], entry["problem"]) for entry in outcome["checks"] if entry["rule"] != f"starter-{PROVENANCE_KEY}"}, {("failed", "the audio program ended with 1")})

    def test_the_command_does_not_call_a_default_that_could_not_run_a_failure_and_says_which_environment_is_missing(self) -> None:
        def run_main() -> "tuple[int, str]":
            error = io.StringIO()
            with mock.patch.object(audio, "status", return_value={"ready": False}), mock.patch.object(audio, "check", side_effect=audio.AudioError("none")), contextlib.redirect_stderr(error), contextlib.redirect_stdout(io.StringIO()):
                code = checks.main(["--project", str(self.project), "--round", self.round, "--home", str(self.home)])
            return code, error.getvalue()

        code, text = run_main()
        self.assertEqual(code, 0)
        self.assertEqual(text.strip().splitlines(), ["keepcool: 4 checks of KeepCool that are on by default did not run: the audio environment is not set up (python kc.py audio setup)"])
        self.rule(own("sound-attack"), kinds=["audio"])
        code, text = run_main()
        self.assertEqual(code, 1)  # a check that the project took is a failure like any other
        self.assertIn("sound-attack", text)
        self.assertIn("python kc.py audio setup", text)

    def test_the_rules_command_lists_the_kinds_and_genres_of_each_rule(self) -> None:
        effects = self.rule(own("sound-attack"), kinds=["audio"], genres=["effect"])
        self.assertEqual({key: self.held()[effects][key] for key in ("kinds", "genres", "keepcool", "items")}, {"kinds": ["audio"], "genres": ["effect"], "keepcool": "sound-attack", "items": ["hit"]})
