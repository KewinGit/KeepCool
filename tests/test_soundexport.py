"""The export of approved sounds: what is chosen, where it goes, what is never replaced, and what the description says.

The audio program (audiolab, which needs NumPy, SciPy, soundfile and pyloudnorm) is replaced here by a stand-in for the environment, which writes its files where the real
one does, names them as it does and answers as it does; tests/test_audioexport.py runs the real one on signals, and the last class of this file runs the whole export on it
where the libraries are installed.
"""

import contextlib
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, audio, export, formats, rounds, trust, votes

from .pictures_for_tests import png, RED, tone

try:
    import numpy  # noqa: F401
    import pyloudnorm  # noqa: F401
    import scipy  # noqa: F401
    import soundfile  # noqa: F401

    LIBRARIES = True
except ImportError:  # pragma: no cover
    LIBRARIES = False

REAL_RUN = audio._run
DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"
WHEN = "2026-02-01T10:00:00Z"


class Stand:
    """What a Python of the environment does when it is asked for versions, or for an export: files in the folder of the job, and an answer that is the last line."""

    def __init__(self) -> None:
        self.jobs: "list[dict]" = []
        self.limited: "set[str]" = set()  # names (of the files without their ending) that stop short of the target
        self.broken: "dict[str, str]" = {}  # names that are a problem of their own
        self.versions = {**audio.PINNED, "python": "3.12.4", "libsndfile": "1.2.2", "mp3": True}

    def __call__(self, arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
        arguments = [word for word in arguments if word != "-I"]
        if arguments[1:4] == ["-m", "audiolab", "versions"]:
            return 0, json.dumps(self.versions) + "\n"
        if arguments[1:4] == ["-m", "audiolab", "export"]:
            job = json.loads(Path(arguments[4]).read_text(encoding="utf-8"))
            self.jobs.append(job)
            out, options = Path(job["out"]), job["options"]
            results = []
            for entry in job["files"]:
                shown = {"name": entry["name"], "file": entry["file"]}
                parts = Path(entry["file"]).parts  # the folder of an approved sound is named after its item
                if not Path(entry["file"]).is_absolute() or not Path(entry["file"]).is_file():
                    results.append({**shown, "ok": False, "problem": "there is no such file"})
                    continue
                broken = [why for name, why in self.broken.items() if name in parts]
                if broken:
                    results.append({**shown, "ok": False, "problem": broken[0]})
                    continue
                path = out / f"{entry['name']}.{options['format']}"
                path.write_bytes(b"FAKE" + hashlib.sha256(Path(entry["file"]).read_bytes() + json.dumps(options, sort_keys=True).encode()).digest())
                target, limited = options["target_lufs"], any(name in parts for name in self.limited) and options["target_lufs"] is not None
                results.append(
                    {
                        **shown,
                        "ok": True,
                        "out_file": str(path),
                        "format": options["format"],
                        "sample_rate": options["rate"] or 22050,
                        "channels": options["channels"] or 1,
                        "duration_s": 0.5,
                        "method": "lufs",
                        "level": (target - 4.0 if limited else target) if target is not None else -23.5,
                        "source_level": -30.0,
                        "target": target,
                        "gain_db": 6.0 if target is not None else 0.0,
                        "limited": limited,
                        "true_peak_dbfs": options["true_peak_ceiling_db"] if limited else -6.0,
                        "notes": ["stopped short of the target"] if limited else [],
                    }
                )
            return 0, "warning on the way\n" + json.dumps({"results": results}) + "\n"
        raise AssertionError(f"unexpected call {arguments}")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        self.home = self.root / "home"
        self.home.mkdir()
        self.number = 0
        self.stand = Stand()
        patch = mock.patch.object(audio, "_run", self.stand)
        patch.start()
        self.addCleanup(patch.stop)
        formats.write(self.home / "config.json", "machine", {"audio": {"python": str(self.root / "python")}})

    def configure(self, **section: object) -> None:
        (self.project / "keepcool").mkdir(exist_ok=True)
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"export": {"to": "game/audio", **section}})

    def approve(self, family: str, subject: str, count: int = 1, series: "int | None" = None, **sound: object) -> dict:
        """A round with `count` sounds of one subject, all approved, and what approvals.store() says. series makes them a series."""
        items = []
        for _ in range(count):
            self.number += 1
            name = f"{rounds.slug(subject)}-{self.number}.wav"
            (self.art / name).write_bytes(tone(0.2 + self.number / 100))
            items.append({"file": name, "subject": subject, "sound": {"genre": "effect", **({"series": series} if series else {}), **sound}, "provenance": {"version": 1, "generator": "a tool", "seed": self.number, "parameters": {"a": 1}}})
        formats.write(self.art / "sources.json", "sources", {"items": items})
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family=family)
        answers = [{"id": rounds.slug(Path(item["file"]).stem), "choice": "like", "approved": True} for item in items]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": answers}})
        votes.write(self.project, folder)
        with mock.patch.object(formats, "timestamp", return_value=WHEN):
            return approvals.store(self.project, folder.name)

    def cli(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = export.main(["--project", str(self.project), "--home", str(self.home), *arguments])
        return code, out.getvalue(), err.getvalue()

    def exported(self, *arguments: str) -> dict:
        code, out, err = self.cli(*arguments)
        self.assertEqual((code, err), (0, ""), err)
        return json.loads(out)

    def refused(self, *arguments: str) -> str:
        code, out, err = self.cli(*arguments)
        self.assertEqual((code, out), (1, ""), out)
        return err

    @property
    def audio(self) -> Path:
        return self.project / "game" / "audio"

    def files(self, folder: "Path | None" = None) -> "list[str]":
        return sorted(path.relative_to(folder or self.audio).as_posix() for path in (folder or self.audio).rglob("*") if path.is_file()) if (folder or self.audio).exists() else []

    def description(self, family: str = "sfx") -> dict:
        return formats.read(self.audio / f"{family}.sounds.json", "sounds")


class WhatIsExported(Case):
    def test_a_single_sound_is_a_file_and_a_description_that_says_what_it_is(self) -> None:
        self.approve("sfx", "Door slam", loop=False)
        told = self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door-slam.ogg"])
        [one] = told["sounds"]
        self.assertEqual((one["family"], one["data"], one["folder"], one["subjects"], one["files"]), ("sfx", "game/audio/sfx.sounds.json", "game/audio/sfx.sounds", ["Door slam"], ["game/audio/sfx.sounds/door-slam.ogg"]))
        self.assertEqual(told["exported"], [])
        document = self.description()
        self.assertEqual((document["family"], document["folder"], document["encoding"]), ("sfx", "sfx.sounds", {"format": "ogg"}))
        [variant] = document["sounds"]["Door slam"]["variants"]
        self.assertFalse(document["sounds"]["Door slam"]["series"])
        written = (self.audio / variant["file"]).read_bytes()
        self.assertEqual(variant["sha256"], hashlib.sha256(written).hexdigest())
        self.assertEqual((variant["format"], variant["genre"], variant["loop"], variant["seed"]), ("ogg", "effect", False, 1))
        self.assertEqual(variant["provenance"], {"version": 1, "generator": "a tool", "seed": 1, "parameters": {"a": 1}})
        self.assertEqual(variant["loudness"], {"method": "lufs", "level": -23.5, "target": None, "limited": False})

    def test_the_class_of_a_sound_is_in_its_variant_and_a_sound_with_none_has_no_such_field(self) -> None:
        self.approve("sfx", "door", **{"class": "impact"})
        self.approve("sfx", "step")
        self.exported("--family", "sfx", "--to", "game/audio")
        sounds = self.description()["sounds"]
        self.assertEqual(sounds["door"]["variants"][0]["class"], "impact")
        self.assertNotIn("class", sounds["step"]["variants"][0])

    def test_the_class_is_in_every_variant_of_a_series(self) -> None:
        self.approve("sfx", "door", count=2, series=2, **{"class": "impact"})
        self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual([variant["class"] for variant in self.description()["sounds"]["door"]["variants"]], ["impact", "impact"])

    def test_the_latest_approved_sound_of_a_subject_is_the_one_exported(self) -> None:
        self.approve("sfx", "door")
        self.approve("sfx", "Door")
        self.approve("sfx", "step")
        self.exported("--all", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door.ogg", "sfx.sounds/step.ogg"])
        sent = [Path(entry["file"]).parts for entry in self.stand.jobs[0]["files"]]
        self.assertEqual(len(sent), 2)
        self.assertTrue(any("door-2" in parts for parts in sent) and not any("door-1" in parts for parts in sent), sent)
        self.assertEqual(list(self.description()["sounds"]), ["Door", "step"])  # in alphabetical order, as the subject was last written

    def test_the_latest_series_is_exported_with_all_its_members_and_says_it_is_a_series(self) -> None:
        self.approve("sfx", "door", count=3, series=3, loop=False)
        self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door-1.ogg", "sfx.sounds/door-2.ogg", "sfx.sounds/door-3.ogg"])
        one = self.description()["sounds"]["door"]
        self.assertTrue(one["series"])
        self.assertEqual([variant["file"] for variant in one["variants"]], [f"sfx.sounds/door-{n}.ogg" for n in (1, 2, 3)])
        self.assertEqual(len({variant["sha256"] for variant in one["variants"]}), 3)
        self.assertEqual([variant["seed"] for variant in one["variants"]], [1, 2, 3], "each member has its own provenance")

    def test_a_new_series_takes_the_place_of_the_old_whole_and_a_later_single_sound_the_place_of_a_series(self) -> None:
        self.approve("sfx", "door", count=2, series=2)
        self.exported("--family", "sfx", "--to", "game/audio")
        self.approve("sfx", "door", count=2, series=2)
        self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door-1.ogg", "sfx.sounds/door-2.ogg"])
        sent = [Path(entry["file"]).name for entry in self.stand.jobs[-1]["files"]]
        self.assertEqual(len(sent), 2)
        self.approve("sfx", "door")
        told = self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door.ogg"])
        self.assertEqual(sorted(told["sounds"][0]["removed"]), ["game/audio/sfx.sounds/door-1.ogg", "game/audio/sfx.sounds/door-2.ogg"])
        self.assertFalse(self.description()["sounds"]["door"]["series"])

    def test_animations_and_sounds_of_one_family_are_exported_together_and_stills_are_not_exported(self) -> None:
        self.approve("sfx", "door")
        for name in ("a", "b"):
            (self.art / "walk").mkdir(exist_ok=True)
            (self.art / "walk" / f"{name}.png").write_bytes(png(RED))
        formats.write(self.art / "sources.json", "sources", {"items": [{"id": "walk", "subject": "walk", "frames": [{"file": "walk/a.png", "ms": 100}, {"file": "walk/b.png", "ms": 100}]}, {"file": "still.png", "subject": "tree"}]})
        (self.art / "still.png").write_bytes(png(RED))
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx")
        answers = [{"id": item["id"], "choice": "like", "approved": True} for item in rounds.read(folder)["items"]]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": answers}})
        votes.write(self.project, folder)
        approvals.store(self.project, folder.name)
        told = self.exported("--all", "--to", "game/audio")
        self.assertEqual(self.files(), sorted(["sfx.json", "sfx.png", "sfx.sounds.json", "sfx.sounds/door.ogg", "sfx.tres", "sfx.aseprite.json"]))
        self.assertEqual((len(told["exported"]), len(told["sounds"])), (1, 1))

    def test_a_family_of_stills_alone_is_not_exported_and_says_so(self) -> None:
        (self.art / "still.png").write_bytes(png(RED))
        formats.write(self.art / "sources.json", "sources", {"items": [{"file": "still.png", "subject": "tree"}]})
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="trees")
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": [{"id": "still", "choice": "like", "approved": True}]}})
        votes.write(self.project, folder)
        approvals.store(self.project, folder.name)
        self.assertIn("no approved animation or sound", self.refused("--family", "trees", "--to", "game/audio"))
        self.assertIn("nothing to export", self.refused("--all", "--to", "game/audio"))

    def test_a_loop_is_told_as_a_loop_and_in_mp3_the_note_warns_of_the_gap(self) -> None:
        self.approve("sfx", "wind", loop=True, genre="ambience")
        self.exported("--family", "sfx", "--to", "game/audio", "--sound-format", "mp3")
        [variant] = self.description()["sounds"]["wind"]["variants"]
        self.assertEqual((variant["loop"], variant["genre"], variant["format"]), (True, "ambience", "mp3"))
        self.assertTrue(any("gap" in note for note in variant["notes"]))
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/wind.mp3"])

    def test_two_subjects_that_would_be_one_file_name_stop_the_export_before_anything_is_written(self) -> None:
        self.approve("sfx", "red door")
        self.approve("sfx", "red-door")
        self.assertIn("would both be written as red-door.ogg", self.refused("--family", "sfx", "--to", "game/audio"))
        self.assertEqual(self.files(), [])

    def test_an_entry_of_a_registry_written_before_sounds_were_described_is_exported_all_the_same(self) -> None:
        self.approve("sfx", "door")
        path = self.project / "keepcool" / "registry.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for entry in document["approved"]:
            del entry["sound"]
        document["version"] = 2
        path.write_text(json.dumps(document), encoding="utf-8")
        self.exported("--family", "sfx", "--to", "game/audio")
        [variant] = self.description()["sounds"]["door"]["variants"]
        self.assertEqual((variant["loop"], variant["genre"], variant["provenance"], variant["seed"]), (False, None, None, None))


class WhatIsAskedOfTheSounds(Case):
    def test_the_config_says_the_format_the_channels_the_rate_and_the_loudness(self) -> None:
        self.approve("sfx", "door")
        self.configure(sounds={"format": "wav", "bits": 24, "channels": "mono", "sample_rate": 44100, "target_lufs": -16, "true_peak_ceiling_db": -2})
        self.exported("--all")
        self.assertEqual(self.stand.jobs[-1]["options"], {"format": "wav", "bits": 24, "channels": 1, "rate": 44100, "target_lufs": -16, "true_peak_ceiling_db": -2})
        self.assertEqual(self.description()["encoding"], {"format": "wav", "bits": 24, "channels": "mono", "sample_rate": 44100, "target_lufs": -16, "true_peak_ceiling_db": -2})
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door.wav"])

    def test_the_command_line_overrides_the_config_one_option_at_a_time(self) -> None:
        self.approve("sfx", "door")
        self.configure(sounds={"format": "wav", "channels": "mono", "target_lufs": -16})
        self.exported("--all", "--sound-format", "mp3", "--channels", "stereo", "--sample-rate", "32000", "--target-lufs", "-20", "--ceiling", "-3")
        self.assertEqual(self.stand.jobs[-1]["options"], {"format": "mp3", "bits": 16, "channels": 2, "rate": 32000, "target_lufs": -20.0, "true_peak_ceiling_db": -3.0})

    def test_the_bits_of_the_config_are_for_a_wav_and_a_command_line_that_asks_for_another_format_leaves_them(self) -> None:
        self.approve("sfx", "door")
        self.configure(sounds={"format": "wav", "bits": 24})
        self.exported("--all", "--sound-format", "ogg")
        self.assertEqual(self.stand.jobs[-1]["options"]["format"], "ogg")
        self.assertIn("bits", self.refused("--all", "--sound-format", "ogg", "--bits", "24"))

    def test_without_anything_said_it_is_ogg_the_sounds_own_channels_and_rate_and_no_change_of_loudness(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(self.stand.jobs[-1]["options"], {"format": "ogg", "bits": 16, "channels": None, "rate": None, "target_lufs": None, "true_peak_ceiling_db": -1.0})

    def test_what_makes_no_sense_is_refused_before_anything_is_done(self) -> None:
        self.approve("sfx", "door")
        for flags, words in (
            (("--sound-format", "flac"), "format"),
            (("--bits", "24"), "bits"),
            (("--bits", "many", "--sound-format", "wav"), "whole number"),
            (("--channels", "surround"), "channels"),
            (("--sample-rate", "5"), "sample_rate"),
            (("--target-lufs", "loud"), "number"),
            (("--ceiling", "-2"), "no target"),
            (("--target-lufs", "-16", "--ceiling", "3"), "true_peak_ceiling_db"),
        ):
            with self.subTest(flags):
                code, out, err = self.cli("--family", "sfx", "--to", "game/audio", *flags)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(words, err)
        self.assertEqual((self.stand.jobs, self.files()), ([], []))

    def test_a_config_that_asks_for_nonsense_is_refused_when_it_is_read(self) -> None:
        for sounds in ({"format": "flac"}, {"bits": 24}, {"format": "wav", "bits": 8}, {"channels": 5}, {"sample_rate": 1.5}, {"target_lufs": 3}, {"true_peak_ceiling_db": -1}, {"loudness": -16}, "ogg"):
            with self.subTest(sounds):
                with self.assertRaises(formats.FormatError):
                    self.configure(sounds=sounds)

    def test_a_target_that_cannot_be_reached_is_told_with_the_level_reached_in_the_answer_and_in_the_description(self) -> None:
        self.approve("sfx", "boom")
        self.approve("sfx", "tick")
        self.stand.limited = {"boom-1"}
        told = self.exported("--all", "--to", "game/audio", "--target-lufs", "-14")
        [limited] = told["sounds"][0]["limited"]
        self.assertEqual((limited["subject"], limited["target"], limited["reached"], limited["file"]), ("boom", -14.0, -18.0, "sfx.sounds/boom.ogg"))
        self.assertNotIn("tick", json.dumps(told["sounds"][0]["limited"]))
        document = self.description()["sounds"]
        self.assertEqual(document["boom"]["variants"][0]["loudness"], {"method": "lufs", "level": -18.0, "target": -14.0, "limited": True})
        self.assertFalse(document["tick"]["variants"][0]["loudness"]["limited"])
        self.assertTrue(any("stopped short" in note for note in document["boom"]["variants"][0]["notes"]))
        self.assertTrue((self.audio / "sfx.sounds" / "boom.ogg").is_file(), "a sound that stopped short is exported all the same: a check only marks")


class WhatIsNeverReplaced(Case):
    def test_a_file_that_is_not_ours_stops_the_whole_export_and_nothing_is_written(self) -> None:
        self.approve("sfx", "door")
        self.approve("sfx", "step")
        (self.audio / "sfx.sounds").mkdir(parents=True)
        (self.audio / "sfx.sounds" / "step.ogg").write_bytes(b"somebody's own")
        error = self.refused("--family", "sfx", "--to", "game/audio")
        self.assertIn("step.ogg is there already", error)
        self.assertEqual(self.files(), ["sfx.sounds/step.ogg"])
        self.assertEqual((self.audio / "sfx.sounds" / "step.ogg").read_bytes(), b"somebody's own")
        self.assertEqual(len(self.files()), 1, "nothing of the other sounds is written")

    def test_a_description_that_is_not_ours_is_not_replaced(self) -> None:
        self.approve("sfx", "door")
        self.audio.mkdir(parents=True)
        (self.audio / "sfx.sounds.json").write_text('{"mine": true}', encoding="utf-8")
        self.assertIn("sfx.sounds.json is there already", self.refused("--family", "sfx", "--to", "game/audio"))
        self.assertEqual(self.files(), ["sfx.sounds.json"])

    def test_a_sound_of_ours_that_somebody_changed_is_not_replaced_either(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        (self.audio / "sfx.sounds" / "door.ogg").write_bytes(b"edited by hand")
        self.assertIn("was changed since", self.refused("--family", "sfx", "--to", "game/audio"))
        self.assertEqual((self.audio / "sfx.sounds" / "door.ogg").read_bytes(), b"edited by hand")

    def test_the_sheet_of_the_same_export_is_not_written_either_when_a_sound_is_in_the_way(self) -> None:
        self.approve("sfx", "door")
        (self.art / "w").mkdir()
        (self.art / "w" / "a.png").write_bytes(png(RED))
        formats.write(self.art / "sources.json", "sources", {"items": [{"id": "w", "subject": "w", "frames": [{"file": "w/a.png", "ms": 100}]}]})
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx")
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": [{"id": "w", "choice": "like", "approved": True}]}})
        votes.write(self.project, folder)
        approvals.store(self.project, folder.name)
        (self.audio / "sfx.sounds").mkdir(parents=True)
        (self.audio / "sfx.sounds" / "door.ogg").write_bytes(b"not ours")
        self.refused("--all", "--to", "game/audio")
        self.assertEqual(self.files(), ["sfx.sounds/door.ogg"])

    def test_a_problem_of_one_sound_stops_the_export_and_nothing_is_written(self) -> None:
        self.approve("sfx", "door")
        self.approve("sfx", "step")
        self.stand.broken = {"step-2": "it is not sound that can be read"}
        error = self.refused("--family", "sfx", "--to", "game/audio")
        self.assertIn('"step"', error)
        self.assertIn("it is not sound that can be read", error)
        self.assertEqual(self.files(), [])

    def test_the_files_of_an_earlier_export_are_replaced_and_the_same_approvals_give_the_same_bytes(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        first = {name: (self.audio / name).read_bytes() for name in self.files()}
        self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual({name: (self.audio / name).read_bytes() for name in self.files()}, first)

    def test_a_sound_that_is_not_made_any_more_is_removed_if_it_is_still_what_was_written_and_a_file_beside_it_is_left(self) -> None:
        self.approve("sfx", "door", count=2, series=2)
        self.exported("--family", "sfx", "--to", "game/audio")
        (self.audio / "sfx.sounds" / "notes.txt").write_text("mine", encoding="utf-8")
        (self.audio / "sfx.sounds" / "door-2.ogg").write_bytes(b"changed by hand")
        self.approve("sfx", "door")
        told = self.exported("--family", "sfx", "--to", "game/audio")
        self.assertEqual(told["sounds"][0]["removed"], ["game/audio/sfx.sounds/door-1.ogg"])
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door-2.ogg", "sfx.sounds/door.ogg", "sfx.sounds/notes.txt"])

    def test_keepcool_is_refused_as_the_destination_by_name_and_by_where_it_really_is(self) -> None:
        self.approve("sfx", "door")
        for where in ("keepcool", "keepcool/out", "KeepCool/Out", "keepcool./out"):
            with self.subTest(where):
                self.assertIn("keepcool/", self.refused("--family", "sfx", "--to", where))
        self.assertEqual(self.stand.jobs, [])
        self.assertFalse((self.project / "keepcool" / "out").exists())
        with self.assertRaises(formats.FormatError):
            formats.write(self.project / "keepcool" / "keepcool.json", "config", {"export": {"to": "keepcool/out"}})

    def test_a_link_to_keepcool_is_refused_by_where_it_leads(self) -> None:
        self.approve("sfx", "door")
        if os.name == "nt":  # a junction needs no privilege, which a symbolic link does on Windows
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.project / "elsewhere"), str(self.project / "keepcool")], capture_output=True, check=False)
            self.assertEqual(made.returncode, 0, made.stdout)
        else:
            (self.project / "elsewhere").symlink_to(self.project / "keepcool", target_is_directory=True)
        self.assertNotEqual(self.refused("--family", "sfx", "--to", "elsewhere/out"), "")
        self.assertEqual(self.stand.jobs, [])

    def test_the_destination_is_never_outside_the_project_or_the_project_itself(self) -> None:
        self.approve("sfx", "door")
        for where in ("..", "../x", ".", "/tmp/x"):
            with self.subTest(where):
                self.refused("--family", "sfx", "--to", where)
        self.assertEqual(self.stand.jobs, [])


class WhatIsSafeToDelete(Case):
    def test_a_file_that_was_moved_and_listed_by_its_new_path_is_not_taken_for_ours_and_is_not_deleted(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        mine = self.audio / "mine"
        mine.mkdir()
        (self.audio / "sfx.sounds" / "door.ogg").replace(mine / "door.ogg")
        path = self.audio / "sfx.sounds.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["sounds"]["door"]["variants"][0]["file"] = "mine/door.ogg"
        path.write_text(json.dumps(document), encoding="utf-8")
        self.approve("sfx", "step")  # door is still made, and door.ogg is not listed in its folder any more
        self.stand.broken = {}
        error = self.refused("--family", "sfx", "--to", "game/audio")
        self.assertIn("not a file of sfx.sounds/", error)
        self.assertTrue((mine / "door.ogg").is_file())

    def test_a_description_that_names_a_file_by_a_short_name_is_not_trusted_and_nothing_is_removed(self) -> None:
        self.approve("sfx", "creaking door")
        self.exported("--family", "sfx", "--to", "game/audio")
        path = self.audio / "sfx.sounds.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["sounds"]["creaking door"]["variants"][0]["file"] = "sfx.sounds/CREAKI~1.OGG"
        path.write_text(json.dumps(document), encoding="utf-8")
        self.assertIn("not a file of sfx.sounds/", self.refused("--family", "sfx", "--to", "game/audio"))
        self.assertTrue((self.audio / "sfx.sounds" / "creaking-door.ogg").is_file())

    def test_a_description_that_points_at_the_sheet_or_above_the_folder_deletes_nothing(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        (self.audio / "sfx.png").write_bytes(b"sheet")
        path = self.audio / "sfx.sounds.json"
        for bad in ("sfx.png", "sfx.sounds/../sfx.png", "sfx.sounds/a/b.ogg", "../x.ogg"):
            document = json.loads(path.read_text(encoding="utf-8"))
            document["sounds"]["door"]["variants"][0]["file"] = bad
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.subTest(bad):
                self.refused("--family", "sfx", "--to", "game/audio")
                self.assertEqual((self.audio / "sfx.png").read_bytes(), b"sheet")

    def test_a_folder_that_is_a_file_stops_the_export_before_any_family_is_written(self) -> None:
        self.approve("aaa", "door")
        self.approve("bbb", "step")
        self.audio.mkdir(parents=True)
        (self.audio / "bbb.sounds").write_text("a file", encoding="utf-8")
        self.assertIn("is not a folder", self.refused("--all", "--to", "game/audio"))
        self.assertEqual(self.files(), ["bbb.sounds"])

    def test_a_run_that_stopped_after_the_sounds_and_before_their_description_can_be_run_again(self) -> None:
        self.approve("sfx", "door")
        self.exported("--family", "sfx", "--to", "game/audio")
        real = export.inside.write

        def failing(project: Path, path: Path, content: bytes) -> None:
            if str(path).endswith(".sounds.json"):
                raise OSError("the disk is full")
            real(project, path, content)

        with mock.patch.object(export.inside, "write", failing):
            code, out, err = self.cli("--family", "sfx", "--to", "game/audio", "--target-lufs", "-20")
        self.assertEqual(code, 1)
        again = self.exported("--family", "sfx", "--to", "game/audio", "--target-lufs", "-20")
        self.assertEqual(again["sounds"][0]["files"], ["game/audio/sfx.sounds/door.ogg"])
        variant = self.description()["sounds"]["door"]["variants"][0]
        self.assertEqual(variant["sha256"], hashlib.sha256((self.audio / variant["file"]).read_bytes()).hexdigest())


class WithoutTheEnvironment(Case):
    def setUp(self) -> None:
        super().setUp()
        (self.home / "config.json").unlink()

    def test_the_export_of_sounds_says_how_to_set_up_the_environment_and_writes_nothing(self) -> None:
        self.approve("sfx", "door")
        error = self.refused("--family", "sfx", "--to", "game/audio")
        self.assertIn("audio setup", error)
        self.assertEqual(self.files(), [])

    def test_a_foreign_file_in_the_folder_of_the_sounds_does_not_matter_while_the_sounds_cannot_be_exported_anyway(self) -> None:
        self.approve("sfx", "door")
        (self.audio / "sfx.sounds").mkdir(parents=True)
        (self.audio / "sfx.sounds" / "door.ogg").write_bytes(b"not ours")
        self.assertIn("audio setup", self.refused("--family", "sfx", "--to", "game/audio"))

    def test_the_animations_of_the_same_export_still_are_exported_and_the_answer_says_the_sounds_were_not(self) -> None:
        self.approve("sfx", "door")
        (self.art / "w").mkdir()
        (self.art / "w" / "a.png").write_bytes(png(RED))
        formats.write(self.art / "sources.json", "sources", {"items": [{"id": "w", "subject": "w", "frames": [{"file": "w/a.png", "ms": 100}]}]})
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx")
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": [{"id": "w", "choice": "like", "approved": True}]}})
        votes.write(self.project, folder)
        approvals.store(self.project, folder.name)
        code, out, err = self.cli("--all", "--to", "game/audio")
        self.assertEqual(code, 0)
        told = json.loads(out)
        self.assertEqual(len(told["exported"]), 1)
        self.assertIn("audio setup", told["sounds_not_exported"])
        self.assertIn("sounds were not exported", err)
        self.assertNotIn("sounds", told)
        self.assertEqual(self.files(), ["sfx.aseprite.json", "sfx.json", "sfx.png", "sfx.tres"])


class OnApproval(Case):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(trust, "default_home", return_value=self.home)  # approve store has no --home: the usual one is where the environment is looked for
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_sounds_of_a_family_are_exported_when_one_is_approved_if_the_config_says_so(self) -> None:
        self.configure(on_approval=True)
        told = self.approve("sfx", "door")
        self.assertEqual(told["export"]["sounds"][0]["files"], ["game/audio/sfx.sounds/door.ogg"])
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door.ogg"])
        self.approve("sfx", "step")
        self.assertEqual(self.files(), ["sfx.sounds.json", "sfx.sounds/door.ogg", "sfx.sounds/step.ogg"])

    def test_without_the_environment_the_approval_is_kept_and_the_answer_says_why_the_export_did_not_run(self) -> None:
        (self.home / "config.json").unlink()
        self.configure(on_approval=True)
        with mock.patch.object(audio, "in_use", return_value=None):
            told = self.approve("sfx", "door")
        self.assertEqual(told["stored"], ["sfx/door-1"])
        self.assertIn("audio setup", told["export_problem"])
        self.assertEqual(self.files(), [])

    def test_nothing_is_exported_on_approval_if_the_config_does_not_ask_for_it(self) -> None:
        self.configure()
        told = self.approve("sfx", "door")
        self.assertNotIn("export", told)
        self.assertEqual(self.stand.jobs, [])


@unittest.skipUnless(LIBRARIES, "NumPy, SciPy, soundfile and pyloudnorm are not installed here")
class WithTheRealProgram(Case):
    """The whole export on the real audio program: this Python is the environment, and a fresh Python each time is the second process."""

    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(audio, "_run", REAL_RUN)
        patch.start()
        self.addCleanup(patch.stop)
        formats.write(self.home / "config.json", "machine", {"audio": {"python": sys.executable}})

    def test_an_export_to_ogg_mp3_and_wav_decodes_holds_the_ceiling_and_describes_what_it_made(self) -> None:
        import soundfile as sf

        from audiolab import measures, settings

        self.approve("sfx", "door", count=2, series=2, loop=False)
        self.approve("sfx", "hum", loop=True, genre="ambience")
        for kind, extra in (("ogg", []), ("mp3", []), ("wav", ["--bits", "24"])):
            with self.subTest(kind):
                told = self.exported("--family", "sfx", "--to", f"game/{kind}", "--sound-format", kind, "--channels", "stereo", "--sample-rate", "32000", "--target-lufs", "-18", *extra)
                self.assertEqual(len(told["sounds"][0]["files"]), 3)
                document = formats.read(self.project / "game" / kind / "sfx.sounds.json", "sounds")
                for subject, one in document["sounds"].items():
                    for variant in one["variants"]:
                        path = self.project / "game" / kind / variant["file"]
                        data, rate = sf.read(str(path), dtype="float64", always_2d=True)
                        self.assertEqual((data.shape[1], rate, variant["channels"], variant["sample_rate"]), (2, 32000, 2, 32000))
                        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), variant["sha256"])
                        peak = measures.true_peak(data)
                        self.assertLessEqual(20 * math.log10(peak), -1.0 + 1e-6)
                        self.assertEqual(variant["true_peak_dbfs"], round(20 * math.log10(peak), 3))
                        self.assertAlmostEqual(variant["duration_s"], len(data) / rate, places=5)
                self.assertTrue(document["sounds"]["door"]["series"])
                self.assertEqual(document["sounds"]["hum"]["variants"][0]["genre"], "ambience")
        self.assertEqual(settings.resolve(None)["target_lufs"], -18.0)

    def test_two_processes_make_the_same_files_and_the_same_description(self) -> None:
        self.approve("sfx", "door", count=2, series=2)
        made = []
        for kind in ("ogg", "mp3", "wav"):
            for turn in ("one", "two"):
                done = subprocess.run(
                    [sys.executable, str(DOOR), "export", "--project", str(self.project), "--home", str(self.home), "--family", "sfx", "--to", f"game/{turn}-{kind}", "--sound-format", kind, "--target-lufs", "-20"],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
            one, two = (self.project / "game" / f"{turn}-{kind}" for turn in ("one", "two"))
            names = sorted(path.relative_to(one).as_posix() for path in one.rglob("*") if path.is_file())
            self.assertEqual(names, sorted(path.relative_to(two).as_posix() for path in two.rglob("*") if path.is_file()))
            self.assertEqual(len(names), 3)
            for name in names:
                self.assertEqual((one / name).read_bytes(), (two / name).read_bytes(), f"{kind}: {name}")
            made.append(kind)
        self.assertEqual(made, ["ogg", "mp3", "wav"])


if __name__ == "__main__":
    unittest.main()
