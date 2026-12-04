"""A series of sounds, approved together: one entry of the registry that takes the place of the series before it, whole."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, fix, formats, rounds, setup, trust, votes

from .pictures_for_tests import tone, wav

NOW = "2026-02-01T10:00:00Z"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        self.length = 0.3

    def round(self, series: int = 3, count: int = 3, extra: "list[str]" = (), **sound: object) -> Path:  # type: ignore[assignment]
        items = []
        for number in range(1, count + 1):
            (self.art / f"door-{number}.wav").write_bytes(tone(self.length + number / 100))
            items.append({"file": f"door-{number}.wav", "subject": "door", "sound": {"genre": "effect", "series": series, **sound}})
        for name in extra:
            (self.art / f"{name}.wav").write_bytes(wav())
            items.append({"file": f"{name}.wav", "subject": name, "sound": {"genre": "effect"}})
        formats.write(self.art / "sources.json", "sources", {"items": items})
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx")

    def vote(self, folder: Path, *approved: str) -> None:
        items = [{"id": name, "choice": "like", "approved": True} for name in approved]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": items}})
        votes.write(self.project, folder)

    def store(self, folder: Path) -> dict:
        with mock.patch.object(formats, "timestamp", return_value=NOW):
            return approvals.store(self.project, folder.name)

    def registry(self) -> "list[dict]":
        return formats.read(self.project / "keepcool" / "registry.json", "registry")["approved"]

    def written_version(self) -> int:
        return json.loads((self.project / "keepcool" / "registry.json").read_text(encoding="utf-8"))["version"]


class ASeriesIsOneEntry(Case):
    def test_the_sounds_approved_together_are_kept_as_one_series_with_all_their_files(self) -> None:
        folder = self.round(extra=["step"])
        self.vote(folder, "door-1", "door-3", "door-2", "step")
        told = self.store(folder)
        self.assertEqual((told["stored"], told["problems"]), (["sfx/step", "sfx/door"], []))
        series = next(entry for entry in self.registry() if entry["id"] == "sfx/door")
        self.assertEqual((series["series"], series["items"], series["type"], series["subject"]), (3, ["door-1", "door-2", "door-3"], "audio", "door"))
        self.assertEqual([member["item"] for member in series["files"]["series"]], ["door-1", "door-2", "door-3"], "in the order of the round, not of the vote")
        for number, member in enumerate(series["files"]["series"], 1):
            self.assertEqual((self.project / member["file"]).read_bytes(), (self.art / f"door-{number}.wav").read_bytes())
            self.assertEqual(Path(member["file"]).parent.as_posix(), "keepcool/approved/sfx/door/series")
        self.assertEqual(member["origin"]["file"], "door-3.wav")
        self.assertNotIn("file", series["files"])
        plain = next(entry for entry in self.registry() if entry["id"] == "sfx/step")
        self.assertEqual((plain["files"]["file"], "series" in plain), ("keepcool/approved/sfx/step/item.wav", False))
        self.assertEqual(self.written_version(), 3)  # the entries of sounds say what the sound is (see test_approvedsounds.py)

    def test_a_sound_without_a_series_is_approved_as_before_and_the_registry_is_version_3(self) -> None:
        folder = self.round(series=1, count=2)
        self.vote(folder, "door-1", "door-2")
        told = self.store(folder)
        self.assertEqual(told["stored"], ["sfx/door-1", "sfx/door-2"])
        self.assertFalse(any("series" in entry["files"] for entry in self.registry()))
        self.assertEqual(self.written_version(), 3)

    def test_storing_again_changes_nothing(self) -> None:
        folder = self.round()
        self.vote(folder, "door-1", "door-2", "door-3")
        first = self.store(folder)
        before = self.registry()
        again = self.store(folder)
        self.assertEqual((again["stored"], again["kept"], self.registry()), ([], first["stored"], before))

    def test_fewer_than_asked_are_kept_as_the_series_they_are_and_the_answer_says_so(self) -> None:
        folder = self.round()
        self.vote(folder, "door-1", "door-2")
        told = self.store(folder)
        self.assertEqual(told["short"], {"door": {"asked": 3, "approved": 2}})
        self.assertEqual(self.registry()[0]["items"], ["door-1", "door-2"])
        self.assertEqual(self.registry()[0]["series"], 3)

    def test_more_than_asked_is_refused_for_that_subject_and_the_others_go_on(self) -> None:
        folder = self.round(series=2, count=3, extra=["step"])
        self.vote(folder, "door-1", "door-2", "door-3", "step")
        told = self.store(folder)
        self.assertEqual(told["stored"], ["sfx/step"])
        self.assertEqual([(problem["item"], "2" in problem["problem"]) for problem in told["problems"]], [("door", True)])
        self.assertNotIn("short", told, "more than asked is a problem and not a shortfall")
        self.assertEqual(self.tree("door"), [])

    def tree(self, name: str) -> "list[Path]":
        root = self.project / "keepcool" / "approved" / "sfx" / name
        return sorted(root.rglob("*")) if root.exists() else []


class ANewSeriesReplacesTheOneBeforeWhole(Case):
    def test_the_new_series_says_which_it_replaces_and_nothing_is_deleted(self) -> None:
        first = self.round()
        self.vote(first, "door-1", "door-2", "door-3")
        self.store(first)
        self.length = 0.5
        second = self.round()
        self.vote(second, "door-2", "door-3", "door-1")
        told = self.store(second)
        entries = {entry["id"]: entry for entry in self.registry()}
        self.assertEqual(sorted(entries), ["sfx/door", "sfx/door-2"])
        self.assertEqual((entries["sfx/door-2"]["replaces"], "replaces" in entries["sfx/door"]), (["sfx/door"], False))
        self.assertEqual(told["replaced"], {"sfx/door-2": ["sfx/door"]})
        self.assertEqual(told["earlier"], {"sfx/door-2": ["sfx/door"]})
        self.assertTrue(all((self.project / member["file"]).is_file() for entry in entries.values() for member in entry["files"]["series"]), "the old series is still on the disk")
        self.assertNotEqual(entries["sfx/door"]["files"]["series"][0]["file"], entries["sfx/door-2"]["files"]["series"][0]["file"])

    def test_a_third_series_replaces_only_the_one_that_is_still_current(self) -> None:
        for length in (0.3, 0.4, 0.5):
            self.length = length
            folder = self.round()
            self.vote(folder, "door-1", "door-2", "door-3")
            self.store(folder)
        replaces = {entry["id"]: entry.get("replaces") for entry in self.registry()}
        self.assertEqual(replaces, {"sfx/door": None, "sfx/door-2": ["sfx/door"], "sfx/door-3": ["sfx/door-2"]})

    def test_a_series_does_not_replace_what_is_another_subject_or_a_single_approval(self) -> None:
        single = self.round(series=1, count=1)
        self.vote(single, "door-1")
        self.store(single)
        series = self.round()
        self.vote(series, "door-1", "door-2", "door-3")
        told = self.store(series)
        self.assertNotIn("replaced", told)
        self.assertEqual(len(self.registry()), 2)


class ACorrectionCompletesTheSeriesItCorrects(Case):
    """A round made by generate correct holds only the sounds that were almost right: what is approved in it joins the series of the round it corrects."""

    def correction(self, first: Path, *ids: str) -> Path:
        self.length = 0.6
        for number, name in enumerate(ids, 1):
            (self.art / f"{name}.wav").write_bytes(tone(self.length + number / 100))
        formats.write(self.art / "sources.json", "sources", {"items": [{"file": f"{name}.wav", "subject": "door", "sound": {"genre": "effect", "series": 3}} for name in ids]})
        for stray in self.art.glob("door-[12].wav"):
            stray.unlink()
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx", corrects=first.name)

    def almost(self, folder: Path, approved: "list[str]", almost: "list[str]") -> None:
        items = [{"id": name, "choice": "like", "approved": True} for name in approved] + [{"id": name, "choice": "almost", "almost": {"marks": [], "text": "less boomy"}} for name in almost]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": items}})
        votes.write(self.project, folder)

    def test_the_sound_that_was_corrected_joins_the_two_that_were_approved_and_nothing_is_replaced_in_part(self) -> None:
        first = self.round()
        self.almost(first, ["door-1", "door-2"], ["door-3"])
        told = self.store(first)
        self.assertEqual(told["short"], {"door": {"asked": 3, "approved": 2}})
        second = self.correction(first, "door-3")
        self.vote(second, "door-3")
        done = self.store(second)
        self.assertEqual((done["stored"], done["replaced"], "short" in done, done["problems"]), (["sfx/door-2"], {"sfx/door-2": ["sfx/door"]}, False, []))
        series = {entry["id"]: entry for entry in self.registry()}["sfx/door-2"]
        self.assertEqual((series["items"], series["series"], series["round"]), (["door-1", "door-2", "door-3"], 3, second.name))
        self.assertEqual([member.get("round", series["round"]) for member in series["files"]["series"]], [first.name, first.name, second.name])
        self.assertTrue(all((self.project / member["file"]).is_file() for member in series["files"]["series"]))
        older = next(entry for entry in self.registry() if entry["id"] == "sfx/door")
        self.assertEqual((self.project / series["files"]["series"][0]["file"]).read_bytes(), (self.project / older["files"]["series"][0]["file"]).read_bytes(), "the sounds that stay are copied as they were")
        again = self.store(second)
        self.assertEqual((again["stored"], again["kept"]), ([], ["sfx/door-2"]))

    def test_the_page_of_the_correction_counts_the_sounds_already_approved(self) -> None:
        first = self.round()
        self.almost(first, ["door-1", "door-2"], ["door-3"])
        self.store(first)
        second = self.correction(first, "door-3")
        self.assertEqual(approvals.series_so_far(self.project, rounds.read(second)), {"door": 2})
        self.assertEqual(approvals.series_so_far(self.project, rounds.read(first)), {}, "an ordinary round starts from nothing")

    def test_a_correction_cannot_take_a_series_over_its_size(self) -> None:
        first = self.round()
        self.almost(first, ["door-1", "door-2"], ["door-3"])
        self.store(first)
        second = self.correction(first, "door-3")
        self.vote(second, "door-3")
        (self.art / "door-3.wav").write_bytes(tone(0.7))
        formats.write(self.art / "sources.json", "sources", {"items": [{"file": "door-3.wav", "subject": "door", "sound": {"genre": "effect", "series": 2}}]})
        third = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="sfx", corrects=first.name)
        self.vote(third, "door-3")
        told = self.store(third)
        self.assertEqual(told["stored"], [])
        self.assertEqual([problem["item"] for problem in told["problems"]], ["door"])

    def test_a_new_series_from_an_ordinary_round_still_replaces_the_old_one_whole(self) -> None:
        first = self.round()
        self.almost(first, ["door-1", "door-2"], ["door-3"])
        self.store(first)
        self.length = 0.9
        second = self.round()
        self.vote(second, "door-1")
        told = self.store(second)
        entry = next(entry for entry in self.registry() if entry["id"] == "sfx/door-2")
        self.assertEqual((entry["items"], entry["replaces"], told["short"]), (["door-1"], ["sfx/door"], {"door": {"asked": 3, "approved": 1}}))

    def test_a_round_with_a_series_is_not_said_to_have_sounds_that_are_not_stored(self) -> None:
        first = self.round()
        self.vote(first, "door-1", "door-2", "door-3")
        before = setup._not_stored({"name": first.name, "approved": ["door-1", "door-2", "door-3"]}, setup._stored(self.project))
        self.assertEqual(len(before), 1)
        self.store(first)
        self.assertEqual(setup._not_stored({"name": first.name, "approved": ["door-1", "door-2", "door-3"]}, setup._stored(self.project)), [])


class ASeriesIsNotCarriedOrFixed(Case):
    def keep(self) -> None:
        folder = self.round()
        self.vote(folder, "door-1", "door-2", "door-3")
        self.store(folder)

    def test_a_hook_says_that_a_series_is_kept_as_a_whole_and_not_carried(self) -> None:
        self.keep()
        (self.project / "hook.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
        command = {"run": [sys.executable, "hook.py", "{file}"]}
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"carry": command}, "hook": "carry"})
        home = self.project.parent / "home"
        trust._record(home, self.project, {"c1": {"run": command["run"], "cwd": ".", "name": "carry"}}, {"c1": "approve"})
        told = approvals.carry(self.project, ["sfx/door"], trust.allowed(self.project, home))
        self.assertEqual(told["carried"], [])
        self.assertIn("series of sounds", told["problems"][0]["problem"])
        self.assertIn("approve store", told["problems"][0]["problem"])

    def test_fix_says_that_a_series_is_not_a_picture_and_the_command_prints_it_as_a_line(self) -> None:
        self.keep()
        with self.assertRaises(fix.FixError) as caught:
            fix.open_picture(self.project, approved="sfx/door", home=self.project.parent / "home", open_page=lambda *args, **options: {})
        self.assertIn("series of sounds", str(caught.exception))
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = fix.main(["open", "--project", str(self.project), "--approved", "sfx/door", "--home", str(self.project.parent / "home")])
        self.assertEqual(code, 1)
        self.assertTrue(errors.getvalue().startswith("keepcool: "), errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())


class TheListingShowsASeries(Case):
    def test_listing_gives_the_series_as_one_entry(self) -> None:
        folder = self.round()
        self.vote(folder, "door-1", "door-2", "door-3")
        self.store(folder)
        listed = approvals.listing(self.project, subject="door")
        self.assertEqual([entry["id"] for entry in listed], ["sfx/door"])
        self.assertEqual(approvals._load(self.project)["approved"][0]["series"], 3)


if __name__ == "__main__":
    unittest.main()
