"""The measures and the listening copies of a page of sounds: made once, cached, never in place of an original, and told when there is no way to make them.

The first classes use a stand-in for the audio program that answers as it does (a copy is a file in the folder asked for, named after the sound and
in the format asked for; a sound it cannot read is a problem of that sound); the last one runs the real program, where its libraries are installed.
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import audio, formats, pages, review, rounds, soundpage

from .pictures_for_tests import RED, png, tone

HOME_IN_USE = ("python", "machine config")


class FakeProgram:
    """What audio.measure and audio.listening_copies say, with the same shape: a copy is a file made in the folder, and what cannot be read is a problem."""

    def __init__(self) -> None:
        self.measured: "list[tuple[list[str], bool]]" = []
        self.copied: "list[tuple[list[str], dict]]" = []
        self.broken: "set[str]" = set()

    def measure(self, files: "list[dict]", settings: "dict | None" = None, pitch: bool = False, home: object = None) -> dict:
        self.measured.append(([entry["name"] for entry in files], pitch))
        results = []
        for entry in files:
            if entry["name"] in self.broken:
                results.append({"name": entry["name"], "file": entry["file"], "ok": False, "problem": "it cannot be read"})
                continue
            found = {"name": entry["name"], "file": entry["file"], "ok": True, "duration_s": 1.5, "loudness_lufs": -14.2, "active_rms_dbfs": -13.0, "true_peak_dbfs": -0.8}
            if pitch:
                found["pitch"] = {"f0_median_hz": 182.0, "f0_p10_hz": 150.0, "f0_p90_hz": 210.0, "voiced_fraction": 0.7}
            results.append(found)
        return {"results": results}

    def listening_copies(self, files: "list[dict]", out: "str | Path", settings: "dict | None" = None, home: object = None) -> dict:
        self.copied.append(([entry["name"] for entry in files], dict(settings or {})))
        kind = "wav" if (settings or {}).get("format") == "wav" else "mp3"
        results = []
        for entry in files:
            if entry["name"] in self.broken:
                results.append({"name": entry["name"], "file": entry["file"], "ok": False, "problem": "it cannot be read"})
                continue
            target = Path(out) / f"{entry['name']}.{kind}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"a copy of " + Path(entry["file"]).read_bytes()[:20])
            results.append({"name": entry["name"], "file": entry["file"], "ok": True, "out_file": str(target), "format": kind, "reached": {"level": -18.0, "true_peak_dbfs": -3.0}, "limited": False})
        return {"results": results}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        art = self.project / "art"
        art.mkdir(parents=True)
        items = [
            {"file": "theme.wav", "subject": "theme", "sound": {"genre": "music", "loop": True, "duration": 1}},
            {"file": "hit.wav", "subject": "hit", "sound": {"genre": "effect"}},
            {"file": "cry.wav", "subject": "cry", "sound": {"genre": "voice"}},
        ]
        for item in items:
            (art / item["file"]).write_bytes(tone(0.3))
        (art / "red.png").write_bytes(png(RED))
        items.append({"file": "red.png", "subject": "red"})
        formats.write(art / "sources.json", "sources", {"items": items})
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx")
        self.program = FakeProgram()
        for name, effect in (("measure", self.program.measure), ("listening_copies", self.program.listening_copies), ("in_use", lambda home=None: HOME_IN_USE)):
            patch = mock.patch.object(audio, name, side_effect=effect)
            patch.start()
            self.addCleanup(patch.stop)

    def prepare(self) -> "dict | None":
        return soundpage.prepare(self.project, self.folder, rounds.read(self.folder))

    def originals(self) -> "dict[str, bytes]":
        return {path.name: path.read_bytes() for path in sorted((self.folder / "images").glob("*.wav"))}


class Making(Case):
    def test_each_sound_has_its_measures_and_a_copy_next_to_the_round_and_never_in_place_of_the_original(self) -> None:
        before = self.originals()
        made = self.prepare()
        assert made is not None
        self.assertEqual((made["ready"], made["target"], sorted(made["items"])), (True, -18.0, ["cry", "hit", "theme"]))
        hit = made["items"]["hit"]
        self.assertEqual(hit["measures"], {"duration_s": 1.5, "loudness_lufs": -14.2, "active_rms_dbfs": -13.0, "true_peak_dbfs": -0.8})
        self.assertEqual(hit["copy"], {"file": "listening/hit.mp3", "format": "mp3", "level": -18.0, "limited": False})
        self.assertTrue((self.folder / "listening" / "hit.mp3").is_file())
        self.assertEqual(self.originals(), before, "the originals are as they were")
        self.assertEqual(rounds.read(self.folder)["items"][1]["file"], "images/hit.wav", "the round still says its own file")

    def test_only_a_voice_has_its_pitch_looked_for(self) -> None:
        made = self.prepare()
        assert made is not None
        self.assertEqual(made["items"]["cry"]["measures"]["pitch"], {"median_hz": 182.0, "p10_hz": 150.0, "p90_hz": 210.0, "voiced": 0.7, "spread_semitones": 5.825})
        self.assertNotIn("pitch", made["items"]["hit"]["measures"])
        self.assertEqual(sorted((sorted(names), pitch) for names, pitch in self.program.measured), [(["cry"], True), (["hit", "theme"], False)])

    def test_a_loop_has_a_copy_that_a_lossy_encoder_has_not_padded(self) -> None:
        made = self.prepare()
        assert made is not None
        self.assertEqual((made["items"]["theme"]["copy"]["format"], made["items"]["theme"]["copy"]["file"]), ("wav", "listening/theme.wav"))
        self.assertEqual(made["items"]["hit"]["copy"]["format"], "mp3")
        self.assertEqual(sorted((sorted(names), settings) for names, settings in self.program.copied), [(["cry", "hit"], {}), (["theme"], {"format": "wav"})])

    def test_a_round_of_pictures_only_has_nothing_to_say(self) -> None:
        art = self.root / "pictures"
        art.mkdir()
        (art / "a.png").write_bytes(png(RED))
        folder = rounds.create(self.project, kind="choose", source={"folder": "../pictures"}, family="flowers")
        self.assertIsNone(soundpage.prepare(self.project, folder, rounds.read(folder)))


class TheSoundThatWasMadeAgain(Case):
    def corrected(self) -> None:
        """A round that corrects another: its item says the sound it replaced, kept in the round."""
        document = rounds.read(self.folder)
        item = next(each for each in document["items"] if each["id"] == "hit")
        (self.folder / "before").mkdir()
        (self.folder / "before" / "hit.wav").write_bytes(tone(0.5))
        item["before"] = {"round": "sfx-00", "file": "before/hit.wav", "almost": {"marks": [], "text": "x"}}
        formats.write(self.folder / "round.json", "round", document)

    def test_the_earlier_sound_has_its_measures_and_a_copy_at_the_same_loudness(self) -> None:
        self.corrected()
        made = self.prepare()
        assert made is not None
        self.assertEqual(made["items"]["hit-before"]["copy"], {"file": "listening/hit-before.mp3", "format": "mp3", "level": -18.0, "limited": False})
        self.assertTrue((self.folder / "listening" / "hit-before.mp3").is_file())
        self.assertEqual((self.folder / "before" / "hit.wav").read_bytes(), tone(0.5), "the earlier sound itself is not changed")
        self.program.copied.clear()
        self.assertEqual(self.prepare(), made)
        self.assertEqual(self.program.copied, [], "kept, like the others")

    def test_a_round_that_corrects_nothing_has_no_earlier_sound_in_its_list(self) -> None:
        made = self.prepare()
        assert made is not None
        self.assertEqual([name for name in made["items"] if name.endswith("-before")], [])


class Keeping(Case):
    def test_what_was_made_is_made_once(self) -> None:
        first = self.prepare()
        calls = (len(self.program.measured), len(self.program.copied))
        again = self.prepare()
        self.assertEqual(again, first)
        self.assertEqual((len(self.program.measured), len(self.program.copied)), calls, "the audio program was not asked again")
        kept = formats.read(self.folder / "listening" / "listening.json", "listening")
        self.assertEqual((kept["target"], sorted(kept["items"])), (-18.0, ["cry", "hit", "theme"]))
        self.assertEqual(len(kept["items"]["hit"]["sha256"]), 64)

    def test_a_sound_that_changed_is_made_again_and_the_others_are_not(self) -> None:
        self.prepare()
        self.program.measured.clear()
        self.program.copied.clear()
        (self.folder / "images" / "hit.wav").write_bytes(tone(0.4))
        self.prepare()
        self.assertEqual(([names for names, _ in self.program.measured], [names for names, _ in self.program.copied]), ([["hit"]], [["hit"]]))

    def test_a_copy_that_is_gone_is_made_again(self) -> None:
        self.prepare()
        self.program.copied.clear()
        (self.folder / "listening" / "cry.mp3").unlink()
        self.prepare()
        self.assertEqual([names for names, _ in self.program.copied], [["cry"]])

    def test_a_list_that_cannot_be_read_is_not_believed(self) -> None:
        self.prepare()
        (self.folder / "listening" / "listening.json").write_text("{", encoding="utf-8")
        self.program.copied.clear()
        made = self.prepare()
        assert made is not None
        self.assertEqual((made["ready"], len(self.program.copied)), (True, 2))


class WhenItCannotBeMade(Case):
    def test_without_the_audio_environment_there_are_no_copies_and_it_says_why(self) -> None:
        with mock.patch.object(audio, "in_use", return_value=None):
            made = self.prepare()
        assert made is not None
        self.assertEqual((made["ready"], made["items"], made["environment"]), (False, {}, False))
        self.assertIn("audio setup", made["why"])
        self.assertFalse((self.folder / "listening").exists(), "nothing was written")

    def test_a_program_that_fails_is_told_and_does_not_stop_the_page(self) -> None:
        with mock.patch.object(audio, "measure", side_effect=audio.AudioError("it ended with 1")):
            made = self.prepare()
        assert made is not None
        self.assertEqual((made["ready"], made["environment"]), (False, True), "the environment is there: it is the program that failed")
        self.assertIn("it ended with 1", made["why"])

    def test_a_sound_that_cannot_be_read_has_its_problem_and_the_others_go_on(self) -> None:
        self.program.broken.add("hit")
        made = self.prepare()
        assert made is not None
        self.assertEqual((made["ready"], sorted(made["items"]), made["problems"]), (True, ["cry", "theme"], {"hit": "it cannot be read"}))

    def test_a_sound_whose_copy_failed_still_shows_its_measures(self) -> None:
        self.program.listening_copies = lambda files, out, settings=None, home=None: {"results": [{"name": entry["name"], "file": entry["file"], "ok": False, "problem": "no room"} for entry in files]}  # type: ignore[method-assign]
        with mock.patch.object(audio, "listening_copies", side_effect=self.program.listening_copies):
            made = self.prepare()
        assert made is not None
        self.assertEqual((made["items"]["hit"].get("copy"), made["items"]["hit"]["measures"]["duration_s"], made["problems"]["hit"]), (None, 1.5, "no room"))
        self.assertEqual(formats.read(self.folder / "listening" / "listening.json", "listening")["items"], {}, "half of a sound is made again next time")


class TheDataOfThePage(Case):
    def test_the_page_is_given_what_was_made_next_to_the_checks_with_their_measures(self) -> None:
        made = self.prepare()
        pages.build(self.project, self.folder, title="Sounds", checks={"hit": [{"text": "Too long: 3 s", "measures": {"duration_s": 3.0}}]}, sounds=made)
        data = json.loads((self.folder / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(data["sounds"]["items"]["hit"]["copy"]["file"], "listening/hit.mp3")
        self.assertEqual(data["checks"]["hit"][0]["measures"], {"duration_s": 3.0})
        self.assertTrue(formats.read(self.folder / "data.json", "view")["sounds"]["ready"])

    def test_opening_the_page_makes_them_and_a_round_of_pictures_has_no_sounds_part(self) -> None:
        home = self.root / "home"
        with mock.patch.object(review, "_launch", return_value={"url": "http://127.0.0.1:1/", "id": "p-1", "page_file": "x"}):
            review.open_page(self.project, self.folder.name, title="Sounds", home=home)
        data = formats.read(self.folder / "data.json", "view")
        self.assertEqual(sorted(data["sounds"]["items"]), ["cry", "hit", "theme"])


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("numpy", "scipy", "soundfile", "pyloudnorm")), "the audio libraries are not installed in this Python")
class WithTheRealProgram(unittest.TestCase):
    """The same, with the program that does the work: a copy is at the loudness asked, a loop's is lossless, and the original is not touched."""

    def test_a_round_is_measured_and_given_copies_at_one_loudness(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        project, home = root / "game", root / "home"
        art = project / "art"
        art.mkdir(parents=True)
        (art / "loud.wav").write_bytes(tone(1.0))
        (art / "loop.wav").write_bytes(tone(1.0))
        formats.write(art / "sources.json", "sources", {"items": [{"file": "loud.wav", "subject": "loud", "sound": {"genre": "effect"}}, {"file": "loop.wav", "subject": "loop", "sound": {"genre": "music", "loop": True}}]})
        round_folder = rounds.create(project, kind="choose", source={"folder": "art"}, family="sfx")
        audio.use(home, sys.executable)
        before = {path.name: path.read_bytes() for path in (round_folder / "images").glob("*.wav")}
        made = soundpage.prepare(project, round_folder, rounds.read(round_folder), home)
        assert made is not None and made["ready"], made
        loud = made["items"]["loud"]
        self.assertAlmostEqual(loud["measures"]["duration_s"], 1.0, places=2)
        self.assertEqual(loud["copy"]["format"] in ("mp3", "wav"), True)
        self.assertAlmostEqual(loud["copy"]["level"], -18.0, delta=0.6)
        self.assertEqual(made["items"]["loop"]["copy"]["format"], "wav")
        self.assertEqual({path.name: path.read_bytes() for path in (round_folder / "images").glob("*.wav")}, before)
        self.assertTrue((round_folder / loud["copy"]["file"]).is_file())
        again = soundpage.prepare(project, round_folder, rounds.read(round_folder), home)
        self.assertEqual(again, made)


if __name__ == "__main__":
    unittest.main()
