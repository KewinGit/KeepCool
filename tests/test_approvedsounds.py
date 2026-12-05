"""What the registry keeps of an approved sound: its genre, whether it is a loop, its measures and where it came from; and that registries written before still read."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, formats, rounds, votes

from .pictures_for_tests import png, RED, tone

WHEN = "2026-02-01T10:00:00Z"
PROVENANCE = {"version": 1, "generator": "a tool", "seed": 7, "parameters": {"size": 3}}
MEASURES = {"duration_s": 0.5, "loudness_lufs": -21.4, "active_rms_dbfs": -20.0, "true_peak_dbfs": -3.1}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        self.length = 0.3

    def round(self, items: "list[dict]", **more: str) -> Path:
        for item in items:
            if item["file"].endswith(".png"):
                (self.art / item["file"]).write_bytes(png(RED))
            else:
                (self.art / item["file"]).write_bytes(tone(self.length + len(item["file"]) / 100))
        formats.write(self.art / "sources.json", "sources", {"items": items})
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx", **more)

    def store(self, folder: Path, *approved: str) -> dict:
        items = [{"id": name, "choice": "like", "approved": True} for name in approved]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": items}})
        votes.write(self.project, folder)
        with mock.patch.object(formats, "timestamp", return_value=WHEN):
            return approvals.store(self.project, folder.name)

    def measured(self, folder: Path, name: str, measures: dict, changed: bool = False) -> None:
        """What the page of the round writes when it is opened: the measures of a sound, with the SHA-256 of the file they were made from."""
        item = next(item for item in rounds.read(folder)["items"] if item["id"] == name)
        digest = hashlib.sha256((folder / item["file"]).read_bytes() + (b"x" if changed else b"")).hexdigest()
        path = folder / "listening" / "listening.json"
        found = formats.read(path, "listening")["items"] if path.is_file() else {}
        formats.write(path, "listening", {"target": -18.0, "items": {**found, name: {"sha256": digest, "measures": measures, "copy": {"file": f"listening/{name}.mp3"}}}})

    def registry(self) -> "list[dict]":
        return formats.read(self.project / "keepcool" / "registry.json", "registry")["approved"]

    def written_version(self) -> int:
        return json.loads((self.project / "keepcool" / "registry.json").read_text(encoding="utf-8"))["version"]


class ASingleSound(Case):
    def test_the_entry_says_the_genre_the_loop_the_measures_and_the_provenance_of_its_round(self) -> None:
        folder = self.round([{"file": "wind.wav", "subject": "wind", "sound": {"genre": "ambience", "loop": True}, "provenance": PROVENANCE}])
        self.measured(folder, "wind", {**MEASURES, "unknown": 1})
        self.assertEqual(self.store(folder, "wind")["problems"], [])
        [entry] = self.registry()
        self.assertEqual(entry["sound"], {"genre": "ambience", "loop": True, "measures": MEASURES, "provenance": PROVENANCE})
        self.assertEqual(self.written_version(), 3)

    def test_the_class_of_the_sound_is_kept_and_a_sound_with_none_has_none(self) -> None:
        folder = self.round([{"file": "hit.wav", "subject": "hit", "sound": {"genre": "effect", "class": "impact"}}, {"file": "tick.wav", "subject": "tick", "sound": {"genre": "effect"}}])
        self.assertEqual(self.store(folder, "hit", "tick")["problems"], [])
        by_subject = {entry["subject"]: entry for entry in self.registry()}
        self.assertEqual(by_subject["hit"]["sound"], {"genre": "effect", "class": "impact", "loop": False})
        self.assertEqual(by_subject["tick"]["sound"], {"genre": "effect", "loop": False})
        self.assertEqual(self.written_version(), 4)  # a class is a field an older KeepCool cannot read: it refuses the file by its version

    def test_a_registry_is_version_3_without_class_or_voice_and_4_with_either(self) -> None:
        folder = self.round([{"file": "tick.wav", "subject": "tick", "sound": {"genre": "effect"}}])
        self.store(folder, "tick")
        self.assertEqual(self.written_version(), 3)
        more = self.round([{"file": "hello.wav", "subject": "hello", "sound": {"genre": "voice", "voice": {"description": "calm", "text": "hi"}}}])
        self.store(more, "hello")
        self.assertEqual(self.written_version(), 4)
        self.assertEqual(self.registry()[-1]["sound"]["voice"], {"description": "calm", "text": "hi"})

    def test_a_registry_of_version_3_with_a_voice_written_before_still_reads(self) -> None:
        entry = {"id": "voices/granny", "family": "voices", "subject": "granny", "type": "audio", "round": "voices-01", "item": "granny", "files": {"file": "keepcool/approved/voices/granny/item.wav"}, "approved": WHEN, "product": None, "sound": {"genre": "voice", "loop": False, "voice": {"description": "old", "text": "hello"}}}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "registry.json"
        path.write_text(json.dumps({"format": "keepcool/registry", "version": 3, "approved": [entry]}), encoding="utf-8")
        self.assertEqual(formats.read(path, "registry")["approved"], [entry])

    def test_a_series_that_shares_a_class_is_written_as_version_4(self) -> None:
        folder = self.round([{"file": f"door-{n}.wav", "subject": "door", "sound": {"genre": "effect", "class": "impact", "series": 2}} for n in (1, 2)])
        self.store(folder, "door-1", "door-2")
        self.assertEqual(self.written_version(), 4)

    def test_a_voice_keeps_its_pitch(self) -> None:
        folder = self.round([{"file": "hello.wav", "subject": "hello", "sound": {"genre": "voice"}}])
        pitch = {"median_hz": 180.5, "p10_hz": 150.0, "p90_hz": 240.0, "voiced": 0.8}
        self.measured(folder, "hello", {**MEASURES, "pitch": pitch})
        self.store(folder, "hello")
        self.assertEqual(self.registry()[0]["sound"]["measures"]["pitch"], {**pitch, "spread_semitones": 8.137})  # worked out from the percentiles when the measures were made without it

    def test_what_the_round_does_not_say_is_not_made_up_and_a_sound_is_not_a_loop_unless_said(self) -> None:
        folder = self.round([{"file": "tick.wav", "subject": "tick"}])
        self.store(folder, "tick")
        self.assertEqual(self.registry()[0]["sound"], {"loop": False})

    def test_measures_of_another_file_are_not_taken_for_this_ones(self) -> None:
        folder = self.round([{"file": "hit.wav", "subject": "hit", "sound": {"genre": "effect"}}])
        self.measured(folder, "hit", MEASURES, changed=True)
        self.store(folder, "hit")
        self.assertNotIn("measures", self.registry()[0]["sound"])

    def test_a_round_whose_page_was_never_opened_has_no_measures_and_is_approved_all_the_same(self) -> None:
        folder = self.round([{"file": "hit.wav", "subject": "hit", "sound": {"genre": "effect"}, "provenance": PROVENANCE}])
        told = self.store(folder, "hit")
        self.assertEqual((told["stored"], told["problems"]), (["sfx/hit"], []))
        self.assertEqual(self.registry()[0]["sound"], {"genre": "effect", "loop": False, "provenance": PROVENANCE})

    def test_a_picture_entry_is_what_it_was_and_a_registry_of_pictures_is_still_version_1(self) -> None:
        folder = self.round([{"file": "tree.png", "subject": "tree"}])
        self.store(folder, "tree")
        [entry] = self.registry()
        self.assertNotIn("sound", entry)
        self.assertEqual(self.written_version(), 1)


class ASeries(Case):
    def test_each_member_keeps_its_own_measures_and_provenance_and_the_entry_what_they_share(self) -> None:
        items = [{"file": f"door-{n}.wav", "subject": "door", "sound": {"genre": "effect", "series": 2}, "provenance": {**PROVENANCE, "seed": n}} for n in (1, 2)]
        folder = self.round(items)
        self.measured(folder, "door-1", {**MEASURES, "duration_s": 0.31})
        self.measured(folder, "door-2", {**MEASURES, "duration_s": 0.32})
        self.store(folder, "door-1", "door-2")
        [entry] = self.registry()
        self.assertEqual(entry["sound"], {"genre": "effect", "loop": False})
        first, second = entry["files"]["series"]
        self.assertEqual((first["measures"]["duration_s"], second["measures"]["duration_s"]), (0.31, 0.32))
        self.assertEqual((first["provenance"]["seed"], second["provenance"]["seed"]), (1, 2))
        self.assertEqual(self.written_version(), 3)

    def test_a_sound_added_to_a_series_by_a_correction_keeps_the_measures_of_the_ones_already_there(self) -> None:
        items = [{"file": f"door-{n}.wav", "subject": "door", "sound": {"genre": "effect", "series": 3}, "provenance": {**PROVENANCE, "seed": n}} for n in (1, 2, 3)]
        first = self.round(items)
        self.measured(first, "door-1", {**MEASURES, "duration_s": 0.31})
        self.measured(first, "door-2", {**MEASURES, "duration_s": 0.32})
        answers = [{"id": name, "choice": "like", "approved": True} for name in ("door-1", "door-2")] + [{"id": "door-3", "choice": "almost", "almost": {"marks": [], "text": "less boomy"}}]
        formats.write(first / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": first.name, "kind": "choose", "items": answers}})
        votes.write(self.project, first)
        with mock.patch.object(formats, "timestamp", return_value=WHEN):
            approvals.store(self.project, first.name)
        for stray in self.art.glob("door-[12].wav"):
            stray.unlink()
        second = self.round([{**items[2], "provenance": {**PROVENANCE, "seed": 33}}], corrects=first.name)
        self.measured(second, "door-3", {**MEASURES, "duration_s": 0.5})
        done = self.store(second, "door-3")
        self.assertEqual(done["problems"], [])
        series = self.registry()[-1]
        self.assertEqual([member["measures"]["duration_s"] for member in series["files"]["series"]], [0.31, 0.32, 0.5])
        self.assertEqual([member["provenance"]["seed"] for member in series["files"]["series"]], [1, 2, 33])
        self.assertEqual(series["sound"], {"genre": "effect", "loop": False})

    def test_a_series_keeps_the_class_its_members_share(self) -> None:
        items = [{"file": f"door-{n}.wav", "subject": "door", "sound": {"genre": "effect", "class": "impact", "series": 2}} for n in (1, 2)]
        folder = self.round(items)
        self.store(folder, "door-1", "door-2")
        [entry] = self.registry()
        self.assertEqual(entry["sound"], {"genre": "effect", "class": "impact", "loop": False})
        self.assertIsNone(formats.registry_problem({"approved": [entry]}))


class WhatTheFormatAccepts(Case):
    def entry(self, **changes: object) -> dict:
        found = {
            "id": "sfx/hit",
            "family": "sfx",
            "subject": "hit",
            "type": "audio",
            "round": "sfx-01",
            "item": "hit",
            "files": {"file": "keepcool/approved/sfx/hit/item.wav"},
            "approved": WHEN,
            "product": None,
            "sound": {"genre": "effect", "loop": False, "measures": MEASURES, "provenance": PROVENANCE},
        }
        return {**found, **changes}

    def problem(self, entry: dict) -> "str | None":
        return formats.registry_problem({"approved": [entry]})

    def test_a_good_entry_is_accepted_and_one_that_says_nothing_of_its_sound_is_too(self) -> None:
        self.assertIsNone(self.problem(self.entry()))
        self.assertIsNone(self.problem(self.entry(sound={"genre": "effect", "class": "ui", "loop": False})))
        without = self.entry()
        del without["sound"]
        self.assertIsNone(self.problem(without))

    def test_what_is_wrong_with_the_sound_of_an_entry_is_said(self) -> None:
        for sound, words in (
            ({"genre": "noise"}, "genre"),
            ({"loop": "yes"}, "loop"),
            ({"class": "two words"}, '"class" must be a name'),
            ({"class": 3}, '"class" must be a name'),
            ({"measures": {"loudness_lufs": "loud"}}, "loudness_lufs"),
            ({"measures": {"volume": 3}}, "volume"),
            ({"measures": {"pitch": {"median_hz": "high"}}}, "pitch"),
            ({"measures": [1]}, "measures"),
            ({"provenance": {"generator": ""}}, "generator"),
            ({"colour": "red"}, "colour"),
        ):
            with self.subTest(sound):
                self.assertIn(words, self.problem(self.entry(sound=sound)) or "")

    def test_only_a_sound_has_a_sound_and_the_members_of_a_series_have_their_own_measures(self) -> None:
        self.assertIn('"type" is "audio"', self.problem(self.entry(type="image")))
        series = {"series": [{"item": "a", "file": "keepcool/a.wav", "measures": MEASURES}, {"item": "b", "file": "keepcool/b.wav", "provenance": PROVENANCE}]}
        self.assertIsNone(self.problem(self.entry(files=series, series=2, items=["a", "b"], sound={"genre": "effect", "loop": False})))
        self.assertIn("measures", self.problem(self.entry(files=series, series=2, items=["a", "b"])) or "")  # the entry of a series says what they share, and no more
        bad = {"series": [{"item": "a", "file": "keepcool/a.wav", "measures": {"loudness_lufs": "x"}}, {"item": "b", "file": "keepcool/b.wav"}]}
        self.assertIn("loudness_lufs", self.problem(self.entry(files=bad, series=2, items=["a", "b"], sound={"loop": False})) or "")

    def test_registries_of_version_1_and_2_are_read_as_they_were_and_rewritten_in_the_version_they_need(self) -> None:
        old = self.entry()
        del old["sound"]
        picture = {**old, "id": "pics/tree", "family": "pics", "subject": "tree", "type": "image", "round": "pics-01", "item": "tree", "files": {"file": "keepcool/approved/pics/tree/item.png"}}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "registry.json"
        for version, entries in ((1, [picture]), (2, [picture, {**old, "files": {"series": [{"item": "a", "file": "a.wav"}, {"item": "b", "file": "b.wav"}]}, "series": 2, "items": ["a", "b"]}])):
            path.write_text(json.dumps({"format": "keepcool/registry", "version": version, "approved": entries}), encoding="utf-8")
            read = formats.read(path, "registry")
            self.assertEqual((read["version"], read["approved"]), (4, entries), "brought up to the current version, with the entries as they were")
            formats.write(path, "registry", read)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], version, "and written as the oldest version that can say it")
        formats.write(path, "registry", {"approved": [picture, self.entry(id="sfx/new", item="new", round="sfx-02")]})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], 3)

    def test_a_registry_of_a_newer_version_is_refused_with_the_way_out(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "registry.json"
        path.write_text(json.dumps({"format": "keepcool/registry", "version": 5, "approved": []}), encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            formats.read(path, "registry")
        self.assertIn("Update the KeepCool plugin", str(caught.exception))


class TheSoundsDocument(unittest.TestCase):
    def variant(self, **changes: object) -> dict:
        found = {
            "file": "sfx.sounds/door.ogg",
            "sha256": "ab" * 32,
            "format": "ogg",
            "duration_s": 0.5,
            "sample_rate": 48000,
            "channels": 1,
            "loop": False,
            "genre": "effect",
            "loudness": {"method": "lufs", "level": -16.0, "target": -16.0, "limited": False},
            "true_peak_dbfs": -3.0,
            "gain_db": 2.0,
            "seed": 5,
            "provenance": PROVENANCE,
            "notes": [],
        }
        return {**found, **changes}

    def problem(self, **changes: object) -> "str | None":
        return formats.sounds_problem({"family": "sfx", "folder": "sfx.sounds", "sounds": {"door": {"series": False, "variants": [self.variant(**changes)]}}})

    def test_a_whole_description_is_accepted(self) -> None:
        self.assertIsNone(self.problem())
        self.assertIsNone(self.problem(genre=None, seed=None, provenance=None, true_peak_dbfs=None, loudness={"method": None, "level": None, "target": None, "limited": False}))

    def test_the_class_of_a_variant_is_optional_and_a_name(self) -> None:
        self.assertIsNone(self.problem(**{"class": "impact"}))
        for bad in ("two words", "", 3, None):
            with self.subTest(bad=bad):
                self.assertIn('"class" must be a name', self.problem(**{"class": bad}) or "")

    def test_each_thing_that_is_wrong_is_said(self) -> None:
        for changes, words in (
            ({"file": "../door.ogg"}, '"file"'),
            ({"sha256": "xyz"}, "sha256"),
            ({"format": "flac"}, '"format"'),
            ({"duration_s": 0}, "duration_s"),
            ({"sample_rate": 0}, "sample_rate"),
            ({"channels": 3}, "channels"),
            ({"loop": 1}, '"loop"'),
            ({"genre": "noise"}, "genre"),
            ({"loudness": {"method": "lufs", "level": "x", "target": None, "limited": False}}, "loudness"),
            ({"loudness": {"method": "lufs", "level": 1.0, "target": None, "limited": "no"}}, "limited"),
            ({"true_peak_dbfs": "high"}, "true_peak_dbfs"),
            ({"seed": -1}, "seed"),
            ({"notes": "none"}, "notes"),
            ({"provenance": {"generator": 3}}, "generator"),
        ):
            with self.subTest(changes):
                self.assertIn(words, self.problem(**changes) or "")

    def test_a_sound_that_is_not_a_series_has_one_variant_and_two_variants_do_not_share_a_file(self) -> None:
        two = formats.sounds_problem({"family": "sfx", "folder": "sfx.sounds", "sounds": {"door": {"series": False, "variants": [self.variant(), self.variant()]}}})
        self.assertIn("is not a series and has 2 variants", two)
        series = formats.sounds_problem({"family": "sfx", "folder": "sfx.sounds", "sounds": {"door": {"series": True, "variants": [self.variant(), self.variant()]}}})
        self.assertIn("is the file of another variant", series)
        self.assertIn("folder", formats.sounds_problem({"family": "sfx", "folder": "a/b", "sounds": {}}) or "")


if __name__ == "__main__":
    unittest.main()
