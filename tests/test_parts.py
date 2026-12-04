"""Parts and named points next to the frames of an animation: the file, its checks, its reader, and how a round takes it in."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tracemalloc

from keepcool import formats, parts, rounds
from keepcool.formats import FormatError
from keepcool.rounds import RoundError

from .pictures_for_tests import BLUE, GREEN, RED, gif, png, side_by_side, wav
from .test_rounds import link_to


def document(**changes: object) -> dict:
    """A parts file of two frames of 4 by 3 pixels, as it is written."""
    base: dict = {
        "format": "keepcool/parts",
        "version": 1,
        "parts": ["head", "sword"],
        "frames": [
            {"size": [4, 3], "masks": {"head": [1, 2, 9], "sword": [0, 1]}, "points": {"shoulder": [1, 2], "origin": [0, 0]}},
            {"size": [4, 3], "masks": {"head": [5, 2]}, "points": {"origin": [3, 2]}},
        ],
    }
    return {**base, **changes}


def one_frame(**changes: object) -> dict:
    """A document with one frame of 4 by 3 pixels, the frame having the changes."""
    return document(frames=[{"size": [4, 3], **changes}])


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.path = self.folder / "parts.json"

    def put(self, content: object) -> Path:
        self.path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return self.path

    def refused(self, content: object, *words: str) -> str:
        """Reading the file fails, and the message names the file and has these words."""
        self.put(content)
        with self.assertRaises(parts.PartsError) as caught:
            parts.read_file(self.path)
        message = str(caught.exception)
        for word in (self.path.name, *words):
            self.assertIn(word, message)
        return message

    def accepted(self, content: object) -> None:
        self.put(content)
        parts.read_file(self.path)

    def load(self, content: object, item: "dict | None" = None) -> "parts.Parts":
        """The parts of an item of a round, as the round has them: images/walk/parts.json."""
        folder = self.folder / "round"
        (folder / "images" / "walk").mkdir(parents=True, exist_ok=True)
        (folder / "images" / "walk" / "parts.json").write_text(json.dumps(content), encoding="utf-8")
        found = parts.load(folder, item if item is not None else {"id": "walk", "parts": "images/walk/parts.json"})
        assert found is not None
        return found


class TheFormat(Case):
    def test_the_format_is_declared_with_its_version_like_the_others(self) -> None:
        self.assertEqual((formats.KINDS["parts"].format, formats.KINDS["parts"].version), ("keepcool/parts", 1))

    def test_a_good_file_is_read(self) -> None:
        self.accepted(document())

    def test_it_is_written_and_read_back_by_the_formats_module(self) -> None:
        formats.write(self.path, "parts", {"parts": ["head"], "frames": [{"size": [2, 2], "masks": {"head": [1, 1]}}]})
        self.assertEqual(formats.read(self.path, "parts")["parts"], ["head"])

    def test_a_file_that_says_it_is_something_else_is_refused(self) -> None:
        self.refused({**document(), "format": "keepcool/sources"}, "keepcool/parts")

    def test_a_newer_version_is_refused_and_says_to_update(self) -> None:
        self.refused({**document(), "version": 2}, "version 2", "Update")

    def test_a_file_that_is_not_json_is_refused_with_its_name(self) -> None:
        self.refused("{not json", "not valid JSON")

    def test_a_file_without_a_list_of_parts_or_frames_is_refused(self) -> None:
        for name in ("parts", "frames"):
            stripped = {key: value for key, value in document().items() if key != name}
            self.refused(stripped, f'"{name}" is missing')

    def test_a_file_over_the_limit_is_refused_before_it_is_read(self) -> None:
        self.put(document())
        with mock.patch.object(parts, "MAX_BYTES", self.path.stat().st_size - 1):
            with self.assertRaises(parts.PartsError) as caught:
                parts.read_file(self.path)
        self.assertIn("too big", str(caught.exception))
        with mock.patch.object(parts, "MAX_BYTES", self.path.stat().st_size):
            parts.read_file(self.path)

    def test_the_limit_is_32_mebibytes(self) -> None:
        self.assertEqual(parts.MAX_BYTES, 32 * 1024 * 1024)

    def test_a_file_that_is_missing_is_refused_in_words(self) -> None:
        with self.assertRaises(parts.PartsError) as caught:
            parts.read_file(self.folder / "gone.json")
        self.assertIn("gone.json", str(caught.exception))


class Names(Case):
    def test_good_names(self) -> None:
        for name in ("head", "Torso_2", "left-arm", "a", "x" * 40, "7"):
            with self.subTest(name=name):
                self.accepted(document(parts=[name], frames=[{"size": [1, 1], "masks": {name: [0, 1]}, "points": {name: [0, 0]}}]))

    def test_names_that_are_not_good(self) -> None:
        for name in ("", "has space", "x" * 41, "dot.name", "tête", "a/b", "a\n"):
            with self.subTest(name=name):
                self.refused(document(parts=[name], frames=[{"size": [1, 1]}]), '"parts"[0]')
                self.refused(one_frame(points={name: [0, 0]}), "point")

    def test_a_part_that_is_not_a_text_is_refused(self) -> None:
        for name in (7, None, ["a"], {"a": 1}, True):
            with self.subTest(name=name):
                self.refused(document(parts=[name], frames=[{"size": [1, 1]}]), '"parts"[0]')

    def test_a_part_listed_twice_is_refused(self) -> None:
        self.refused(document(parts=["head", "head"]), '"head"', "twice")

    def test_64_parts_are_fine_and_65_are_too_many(self) -> None:
        self.accepted(document(parts=[f"p{number}" for number in range(64)], frames=[{"size": [1, 1]}]))
        self.refused(document(parts=[f"p{number}" for number in range(65)], frames=[{"size": [1, 1]}]), "64")

    def test_64_different_points_are_fine_and_65_are_too_many(self) -> None:
        self.accepted(one_frame(points={f"q{number}": [0, 0] for number in range(64)}))
        self.refused(one_frame(points={f"q{number}": [0, 0] for number in range(65)}), "64 points")

    def test_the_points_are_counted_over_all_the_frames(self) -> None:
        frames = [{"size": [4, 3], "points": {f"q{number}": [0, 0]}} for number in range(65)]
        self.refused(document(frames=frames), "64 points")

    def test_the_same_point_in_many_frames_is_one_point(self) -> None:
        self.accepted(document(frames=[{"size": [4, 3], "points": {"hand": [0, 0]}} for _ in range(70)]))


class Sizes(Case):
    def test_a_size_that_is_not_two_whole_numbers_from_1_up(self) -> None:
        for size in ([4], [4, 3, 2], [0, 3], [4, -1], [4.0, 3], [True, 3], "4x3", None, {"w": 4, "h": 3}, [4, "3"]):
            with self.subTest(size=size):
                self.refused(document(frames=[{"size": size}]), '"frames"[0]', '"size"')

    def test_a_frame_without_a_size_is_refused(self) -> None:
        self.refused(document(frames=[{"masks": {}}]), '"frames"[0]', '"size"')

    def test_a_frame_that_is_not_an_object_is_refused(self) -> None:
        self.refused(document(frames=[[4, 3]]), '"frames"[0]')

    def test_no_frame_at_all_is_refused(self) -> None:
        self.refused(document(frames=[]), "at least one frame")

    def test_1000_frames_are_fine_and_1001_are_too_many(self) -> None:
        self.accepted(document(frames=[{"size": [1, 1]}] * 1000))
        self.refused(document(frames=[{"size": [1, 1]}] * 1001), "1000")

    def test_a_frame_with_too_many_pixels_is_refused(self) -> None:
        self.accepted(document(frames=[{"size": [4096, 4096]}]))
        self.refused(document(frames=[{"size": [4097, 4096]}]), '"frames"[0]', "pixels")


class Masks(Case):
    def test_a_run_length_encoding_that_fills_the_frame_exactly_is_fine(self) -> None:
        self.accepted(one_frame(masks={"head": [0, 12]}))
        self.accepted(one_frame(masks={"head": [3, 4, 2, 3]}))

    def test_runs_that_go_past_the_frame_are_refused(self) -> None:
        self.refused(one_frame(masks={"head": [0, 13]}), '"frames"[0]', '"head"', "12")
        self.refused(one_frame(masks={"head": [6, 6, 1]}), '"head"')

    def test_an_empty_list_of_runs_is_an_empty_part(self) -> None:
        self.accepted(one_frame(masks={"head": []}))

    def test_a_run_that_is_not_a_whole_number_from_0_up_is_refused(self) -> None:
        for runs in ([-1, 2], [1.5, 2], [1.0], [True, 2], ["1"], [None], [[1]]):
            with self.subTest(runs=runs):
                self.refused(one_frame(masks={"head": runs}), '"head"', "whole")

    def test_a_mask_that_is_not_a_list_is_refused(self) -> None:
        for runs in ("1,2", 5, {"0": 1}, None):
            with self.subTest(runs=runs):
                self.refused(one_frame(masks={"head": runs}), '"head"')

    def test_a_mask_of_a_part_that_is_not_listed_is_refused(self) -> None:
        self.refused(one_frame(masks={"tail": [0, 1]}), '"frames"[0]', '"tail"', '"parts"')

    def test_masks_that_are_not_an_object_are_refused(self) -> None:
        self.refused(one_frame(masks=[[0, 1]]), '"masks"')

    def test_masks_and_points_may_be_left_out(self) -> None:
        self.accepted(one_frame())

    def test_a_part_missing_from_a_frame_is_accepted_and_listed_ones_need_not_appear_anywhere(self) -> None:
        self.accepted(document(parts=["head", "sword", "never-drawn"]))

    def test_the_problem_names_the_frame_that_has_it(self) -> None:
        frames = [{"size": [4, 3]}, {"size": [4, 3]}, {"size": [4, 3], "masks": {"head": [0, 99]}}]
        message = self.refused(document(frames=frames), '"frames"[2]')
        self.assertNotIn('"frames"[1]', message)


class Points(Case):
    def test_points_on_the_edges_are_inside(self) -> None:
        self.accepted(one_frame(points={"a": [0, 0], "b": [3, 2], "c": [0, 2], "d": [3, 0]}))

    def test_points_outside_the_frame_are_refused(self) -> None:
        for point in ([4, 0], [0, 3], [-1, 0], [0, -1], [100, 100]):
            with self.subTest(point=point):
                self.refused(one_frame(points={"hand": point}), '"frames"[0]', '"hand"', "inside")

    def test_points_that_are_not_two_whole_numbers_are_refused(self) -> None:
        for point in ([1], [1, 2, 3], [1.5, 1], [1.0, 1], [True, 1], ["1", 1], "1,1", None, {"x": 1, "y": 1}):
            with self.subTest(point=point):
                self.refused(one_frame(points={"hand": point}), '"hand"')

    def test_points_that_are_not_an_object_are_refused(self) -> None:
        self.refused(one_frame(points=[[1, 1]]), '"points"')

    def test_a_point_may_be_missing_from_some_frames(self) -> None:
        self.accepted(document(frames=[{"size": [4, 3], "points": {"hand": [1, 1]}}, {"size": [4, 3]}]))

    def test_a_point_is_judged_against_the_size_of_its_own_frame(self) -> None:
        frames = [{"size": [8, 8], "points": {"hand": [7, 7]}}, {"size": [4, 3], "points": {"hand": [7, 7]}}]
        message = self.refused(document(frames=frames), '"frames"[1]')
        self.assertNotIn('"frames"[0]', message)

    def test_a_point_and_a_part_may_have_the_same_name(self) -> None:
        self.accepted(document(parts=["hand"], frames=[{"size": [4, 3], "masks": {"hand": [0, 1]}, "points": {"hand": [1, 1]}}]))


class ManyProblems(Case):
    def test_all_the_problems_of_a_file_are_in_one_message_up_to_a_few_and_the_rest_is_counted(self) -> None:
        message = self.refused(document(frames=[{"size": [4, 3], "masks": {"head": [99]}} for _ in range(40)]), '"frames"[0]', "more")
        self.assertLess(len(message), 3000)

    def test_two_problems_are_both_told(self) -> None:
        message = self.refused(document(frames=[{"size": [4, 3], "masks": {"head": [99]}}, {"size": [4, 3], "points": {"hand": [9, 9]}}]), '"frames"[0]', '"frames"[1]')
        self.assertNotIn("more problems", message)


class Reading(Case):
    def test_an_item_without_parts_gives_none(self) -> None:
        self.assertIsNone(parts.load(self.folder, {"id": "walk", "type": "animation", "frames": []}))

    def test_the_names_the_sizes_and_the_points(self) -> None:
        found = self.load(document())
        self.assertEqual(found.names, ("head", "sword"))
        self.assertEqual(len(found.frames), 2)
        self.assertEqual([frame.size for frame in found.frames], [(4, 3), (4, 3)])
        self.assertEqual(found.frames[0].points, {"shoulder": (1, 2), "origin": (0, 0)})
        self.assertEqual(found.frames[1].points, {"origin": (3, 2)})

    def test_a_mask_is_decoded_in_row_major_order_starting_with_outside(self) -> None:
        # 4 by 3 pixels, one run of 1 outside, 2 inside, 9 outside: pixels 1 and 2 of the first row
        found = self.load(document())
        self.assertEqual(found.frames[0].mask("head"), bytes([0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]))
        self.assertEqual(found.frames[1].mask("head"), bytes([0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0]))

    def test_runs_that_stop_short_leave_the_rest_outside(self) -> None:
        found = self.load(document())
        self.assertEqual(found.frames[0].mask("sword"), bytes([1] + [0] * 11))  # [0, 1]: no pixel outside, then one inside

    def test_alternating_runs(self) -> None:
        found = self.load(document(frames=[{"size": [4, 3], "masks": {"head": [1, 2, 3, 1, 1, 2]}}]))
        self.assertEqual(found.frames[0].mask("head"), bytes([0, 1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 0]))

    def test_a_run_of_zero_does_not_move_anything(self) -> None:
        found = self.load(document(frames=[{"size": [4, 3], "masks": {"head": [2, 0, 3, 1]}}]))
        self.assertEqual(found.frames[0].mask("head"), bytes([0, 0, 0, 0, 0, 1] + [0] * 6))

    def test_a_mask_that_starts_inside_and_one_that_fills_the_frame(self) -> None:
        found = self.load(document(frames=[{"size": [4, 3], "masks": {"head": [0, 2], "sword": [0, 12]}}]))
        self.assertEqual(found.frames[0].mask("head"), bytes([1, 1] + [0] * 10))
        self.assertEqual(found.frames[0].mask("sword"), bytes([1] * 12))

    def test_a_part_that_a_frame_does_not_have_is_empty_there(self) -> None:
        found = self.load(document())
        mask = found.frames[1].mask("sword")
        self.assertEqual((len(mask), set(mask)), (12, {0}))

    def test_a_part_that_was_never_listed_is_an_error_and_not_an_empty_mask(self) -> None:
        found = self.load(document())
        with self.assertRaises(KeyError):
            found.frames[0].mask("tail")

    def test_a_mask_does_not_change_when_it_is_asked_for_twice_and_cannot_be_written_to(self) -> None:
        found = self.load(document())
        first = found.frames[0].mask("head")
        self.assertEqual(first, found.frames[0].mask("head"))
        self.assertIsInstance(first, bytes)

    def test_frames_of_different_sizes(self) -> None:
        found = self.load(document(frames=[{"size": [2, 2], "masks": {"head": [3, 1]}}, {"size": [3, 1], "masks": {"head": [1, 1]}}]))
        self.assertEqual([len(frame.mask("head")) for frame in found.frames], [4, 3])
        self.assertEqual(found.frames[0].mask("head"), bytes([0, 0, 0, 1]))
        self.assertEqual(found.frames[1].mask("head"), bytes([0, 1, 0]))

    def test_a_large_frame_is_decoded_whole_and_right(self) -> None:
        side = 512
        found = self.load(document(frames=[{"size": [side, side], "masks": {"head": [side * 10 + 5, side * 3, 7, 1]}}]))
        mask = found.frames[0].mask("head")
        self.assertEqual(len(mask), side * side)
        self.assertEqual(sum(mask), side * 3 + 1)
        self.assertEqual((mask[side * 10 + 4], mask[side * 10 + 5], mask[side * 13 + 4], mask[side * 13 + 5], mask[side * 13 + 12], mask[side * 13 + 13]), (0, 1, 1, 0, 1, 0))

    def test_a_path_that_leaves_the_round_is_refused(self) -> None:
        (self.folder / "outside.json").write_text(json.dumps(document()), encoding="utf-8")
        (self.folder / "round").mkdir()
        for name in ("../outside.json", str(self.folder / "outside.json"), "images/../../outside.json"):
            with self.subTest(name=name), self.assertRaises(parts.PartsError):
                parts.load(self.folder / "round", {"id": "walk", "parts": name})

    def test_a_parts_file_that_is_not_there_is_an_error_naming_the_item(self) -> None:
        (self.folder / "round").mkdir()
        with self.assertRaises(parts.PartsError) as caught:
            parts.load(self.folder / "round", {"id": "walk", "parts": "images/walk/parts.json"})
        self.assertIn("walk", str(caught.exception))

    def test_a_parts_file_that_was_damaged_is_an_error(self) -> None:
        with self.assertRaises(parts.PartsError):
            self.load(document(frames=[{"size": [4, 3], "masks": {"head": [99]}}]))

    def test_a_field_that_is_not_a_path_is_an_error(self) -> None:
        for value in (7, "", ["a"], "a\0b"):
            with self.subTest(value=value), self.assertRaises(parts.PartsError):
                parts.load(self.folder, {"id": "walk", "parts": value})

    def test_the_frame_count_of_the_item_is_checked_when_the_item_says_it(self) -> None:
        item = {"id": "walk", "parts": "images/walk/parts.json", "frames": [{"file": "a.png", "ms": 1}]}
        with self.assertRaises(parts.PartsError) as caught:
            self.load(document(), item)
        self.assertIn("2 frames", str(caught.exception))
        self.assertIn("1", str(caught.exception))
        item["frames"] = item["frames"] * 2
        self.load(document(), item)


class Fitting(Case):
    def test_the_parts_fit_frames_of_the_same_number_and_sizes(self) -> None:
        found = self.load(document())
        self.assertTrue(parts.fits(found, [(4, 3), (4, 3)]))

    def test_sizes_may_come_as_lists_as_json_gives_them(self) -> None:
        found = self.load(document())
        self.assertTrue(parts.fits(found, [[4, 3], [4, 3]]))

    def test_they_do_not_fit_when_one_frame_has_another_size(self) -> None:
        found = self.load(document())
        self.assertFalse(parts.fits(found, [(4, 3), (2, 2)]))
        self.assertFalse(parts.fits(found, [(3, 4), (4, 3)]))

    def test_they_do_not_fit_when_the_count_differs(self) -> None:
        found = self.load(document())
        self.assertFalse(parts.fits(found, [(4, 3)]))
        self.assertFalse(parts.fits(found, [(4, 3)] * 3))
        self.assertFalse(parts.fits(found, []))

    def test_a_reduced_animation_does_not_fit(self) -> None:
        found = self.load(document(frames=[{"size": [32, 32]}] * 3))
        self.assertTrue(parts.fits(found, [(32, 32)] * 3))
        self.assertFalse(parts.fits(found, [(16, 16)] * 3))


class RoundCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)

    def put(self, name: str, content: "bytes | str" = b"") -> Path:
        path = self.art / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content or png())
        return path

    def listed(self, *items: dict) -> None:
        formats.write(self.art / "sources.json", "sources", {"items": list(items)})

    def make(self, **options: object) -> dict:
        settings: dict = {"kind": "verdict", "source": {"folder": "art"}, "family": "creatures", **options}
        self.folder = rounds.create(self.project, **settings)
        return rounds.read(self.folder)

    def refused(self, *words: str, **options: object) -> str:
        with self.assertRaises(RoundError) as caught:
            self.make(**options)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual(list((self.project / "keepcool" / "rounds").glob("*")), [])
        return str(caught.exception)

    def walk(self, name: str = "walk", frames: int = 2, **entry: object) -> dict:
        """Two 4 by 3 frames of a list, as an item of sources.json."""
        for number in range(frames):
            self.put(f"{name}-{number + 1}.png", png(RED if number % 2 else GREEN, 4, 3))
        return {"id": name, "subject": name, "family": "creatures", "frames": [{"file": f"{name}-{number + 1}.png", "ms": 80} for number in range(frames)], **entry}


class FromAList(RoundCase):
    def test_the_parts_file_is_copied_next_to_the_frames_and_the_item_says_where(self) -> None:
        self.put("walk.parts.json", json.dumps(document()))
        item = self.make_listed()
        self.assertEqual(item["parts"], "images/walk/parts.json")
        self.assertEqual((self.folder / item["parts"]).read_bytes(), (self.art / "walk.parts.json").read_bytes())
        self.assertEqual((self.folder / item["parts"]).parent, (self.folder / item["frames"][0]["file"]).parent)
        found = parts.load(self.folder, item)
        assert found is not None
        self.assertEqual(found.names, ("head", "sword"))
        formats.read(self.folder / "round.json", "round")

    def make_listed(self, name: str = "walk.parts.json") -> dict:
        self.listed(self.walk(parts=name))
        return self.make()["items"][0]

    def test_the_round_is_a_snapshot_of_the_parts_too(self) -> None:
        self.put("walk.parts.json", json.dumps(document()))
        item = self.make_listed()
        before = (self.folder / item["parts"]).read_bytes()
        (self.art / "walk.parts.json").write_text(json.dumps(document(parts=["other"], frames=[{"size": [4, 3]}] * 2)), encoding="utf-8")
        self.assertEqual((self.folder / item["parts"]).read_bytes(), before)

    def test_the_path_is_relative_to_the_folder_of_the_list_and_may_go_down(self) -> None:
        self.put("data/walk.json", json.dumps(document()))
        self.assertEqual(self.make_listed("data/walk.json")["parts"], "images/walk/parts.json")

    def test_a_backslash_path_works_like_the_other_files_of_the_list(self) -> None:
        self.put("data/walk.json", json.dumps(document()))
        self.assertEqual(self.make_listed("data\\walk.json")["parts"], "images/walk/parts.json")

    def test_an_item_without_parts_has_none_and_no_file(self) -> None:
        self.listed(self.walk())
        item = self.make()["items"][0]
        self.assertNotIn("parts", item)
        self.assertFalse((self.folder / "images" / "walk" / "parts.json").exists())

    def test_each_animation_has_its_own_parts_also_when_two_items_name_the_same_file(self) -> None:
        self.put("both.json", json.dumps(document()))
        self.put("other.json", json.dumps(document(parts=["tail"], frames=[{"size": [4, 3]}] * 2)))
        self.listed(self.walk("walk", parts="both.json"), self.walk("run", parts="both.json"), self.walk("idle", parts="other.json"), self.walk("sit"))
        items = {item["id"]: item for item in self.make()["items"]}
        self.assertEqual({name: item.get("parts") for name, item in items.items()}, {"walk": "images/walk/parts.json", "run": "images/run/parts.json", "idle": "images/idle/parts.json", "sit": None})
        names = {name: parts.load(self.folder, item).names for name, item in items.items() if "parts" in item}  # type: ignore[union-attr]
        self.assertEqual(names, {"walk": ("head", "sword"), "run": ("head", "sword"), "idle": ("tail",)})

    def test_a_sheet_is_cut_before_the_sizes_are_compared(self) -> None:
        self.put("sheet.png", side_by_side(RED, GREEN, BLUE, width=4, height=3))
        self.put("sheet.json", json.dumps(document(frames=[{"size": [4, 3]}] * 3)))
        self.listed({"id": "walk", "subject": "walk", "family": "creatures", "sheet": {"file": "sheet.png", "columns": 3, "rows": 1}, "parts": "sheet.json"})
        self.assertEqual(self.make()["items"][0]["parts"], "images/walk/parts.json")

    def test_a_sheet_whose_pieces_have_another_size_is_refused(self) -> None:
        self.put("sheet.png", side_by_side(RED, GREEN, width=4, height=3))
        self.put("sheet.json", json.dumps(document(frames=[{"size": [3, 4]}] * 2)))
        self.listed({"id": "walk", "subject": "walk", "family": "creatures", "sheet": {"file": "sheet.png", "columns": 2, "rows": 1}, "parts": "sheet.json"})
        self.refused("walk", "frame 0", "3 by 4", "4 by 3")

    def test_a_gif_that_moves_is_an_animation_and_may_have_parts(self) -> None:
        self.put("blink.gif", gif((0, 10), (1, 10)))
        self.put("blink.json", json.dumps(document(frames=[{"size": [2, 2]}] * 2)))
        self.listed({"id": "blink", "subject": "blink", "family": "creatures", "file": "blink.gif", "parts": "blink.json"})
        item = self.make()["items"][0]
        self.assertEqual((item["type"], item["parts"]), ("animation", "images/blink/parts.json"))

    def test_a_gif_of_one_frame_is_not_an_animation(self) -> None:
        self.put("still.gif", gif((0, 10)))
        self.put("still.json", json.dumps(document(frames=[{"size": [2, 2]}])))
        self.listed({"id": "still", "subject": "still", "family": "creatures", "file": "still.gif", "parts": "still.json"})
        self.refused("item 0", "still", "not an animation")

    def test_parts_of_a_picture_or_a_sound_are_an_error_for_that_item_and_only_it_is_named(self) -> None:
        self.put("a.png")
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk("walk", parts="p.json"), {"id": "icon", "subject": "icon", "family": "creatures", "file": "a.png", "parts": "p.json"})
        message = self.refused("item 1", "not an animation")
        self.assertNotIn("item 0", message)

    def test_frames_that_are_pictures_in_a_gif_count_as_the_frames_of_the_animation(self) -> None:
        self.put("blink.gif", gif((0, 10), (1, 10), (2, 10)))
        self.put("blink.json", json.dumps(document(frames=[{"size": [2, 2]}] * 2)))
        self.listed({"id": "blink", "subject": "blink", "family": "creatures", "file": "blink.gif", "parts": "blink.json"})
        self.refused("blink", "2 frames", "3")

    def test_a_file_name_that_is_not_fit_is_refused_for_its_item(self) -> None:
        self.put("p.json", json.dumps(document()))
        (self.project / "outside.json").write_text(json.dumps(document()), encoding="utf-8")
        for name in ("../outside.json", "art/../p.json", "sub/../p.json", "/etc/p.json", "C:/p.json", "\\p.json", "", "  ", 7, None, ["p.json"], "p\0.json"):
            with self.subTest(name=name):
                self.listed(self.walk(parts=name))
                self.refused("item 0", '"parts"')

    def test_a_file_that_is_not_there_is_refused(self) -> None:
        self.listed(self.walk(parts="gone.json"))
        self.refused("item 0", '"parts"', "gone.json", "no such file")

    def test_a_folder_in_place_of_the_file_is_refused(self) -> None:
        (self.art / "p.json").mkdir()
        self.listed(self.walk(parts="p.json"))
        self.refused("item 0", "p.json")

    def test_a_link_that_leads_out_of_the_folder_is_refused(self) -> None:
        outside = self.project / "outside" / "p.json"
        outside.parent.mkdir()
        outside.write_text(json.dumps(document()), encoding="utf-8")
        link_to(outside, self.art / "p.json")
        self.listed(self.walk(parts="p.json"))
        self.refused("item 0", "outside the folder")

    def test_a_malformed_file_is_refused_with_the_item_and_the_problem(self) -> None:
        self.put("p.json", json.dumps(document(frames=[{"size": [4, 3]}, {"size": [4, 3], "masks": {"head": [0, 99]}}])))
        self.listed(self.walk(parts="p.json"))
        self.refused("item 0", "p.json", '"frames"[1]', '"head"')

    def test_a_file_that_is_not_json_is_refused(self) -> None:
        self.put("p.json", "{oops")
        self.listed(self.walk(parts="p.json"))
        self.refused("item 0", "not valid JSON")

    def test_the_problems_of_several_items_are_told_together(self) -> None:
        self.put("bad.json", "{oops")
        self.listed(self.walk("a", parts="bad.json"), self.walk("b"), self.walk("c", parts="gone.json"))
        message = self.refused("item 2")
        self.assertNotIn("item 1", message)

    def test_a_file_over_the_limit_is_refused(self) -> None:
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk(parts="p.json"))
        with mock.patch.object(parts, "MAX_BYTES", 10):
            self.refused("item 0", "too big")

    def test_a_frame_count_that_differs_is_refused_with_both_numbers(self) -> None:
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk(frames=3, parts="p.json"))
        self.refused("walk", "2 frames", "3")

    def test_a_frame_size_that_differs_is_refused_naming_the_frame_and_both_sizes(self) -> None:
        self.put("p.json", json.dumps(document(frames=[{"size": [4, 3]}, {"size": [5, 5]}])))
        self.listed(self.walk(parts="p.json"))
        message = self.refused("walk", "frame 1", "5 by 5", "4 by 3")
        self.assertNotIn("frame 0", message)

    def test_one_more_pixel_in_a_side_is_enough_to_refuse(self) -> None:
        for size in ([5, 3], [4, 4], [3, 4]):
            with self.subTest(size=size):
                self.put("p.json", json.dumps(document(frames=[{"size": size}] * 2)))
                self.listed(self.walk(parts="p.json"))
                self.refused("frame 0")

    def test_a_frame_that_cannot_be_measured_is_said_so(self) -> None:
        self.put("a.webp", b"RIFF\0\0\0\0WEBPVP8 ")
        self.put("b.png", png())
        self.put("p.json", json.dumps(document(frames=[{"size": [4, 4]}] * 2)))  # b.png is 4 by 4
        self.listed({"id": "walk", "subject": "walk", "family": "creatures", "frames": [{"file": "b.png"}, {"file": "a.webp"}], "parts": "p.json"})
        self.refused("walk", "frame 1", "size")

    def test_nothing_of_the_parts_is_asked_of_an_item_that_has_none(self) -> None:
        self.put("a.webp", b"RIFF\0\0\0\0WEBPVP8 ")
        self.put("b.png", png())
        self.listed({"id": "walk", "subject": "walk", "family": "creatures", "frames": [{"file": "b.png"}, {"file": "a.webp"}]})
        self.assertNotIn("parts", self.make()["items"][0])

    def test_parts_is_not_kept_as_a_field_of_the_project_with_the_name_of_the_source_file(self) -> None:
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk(parts="p.json", mood="calm"))
        item = self.make()["items"][0]
        self.assertEqual((item["parts"], item["mood"]), ("images/walk/parts.json", "calm"))


class Reported(RoundCase):
    """The problems of the parts are told like those of the rest of sources.json: all the items, after the file, as the list wrote them."""

    def test_two_items_that_do_not_fit_are_both_told_after_the_list_with_the_names_as_written(self) -> None:
        self.put("a.json", json.dumps(document()))
        self.put("b.json", json.dumps(document(frames=[{"size": [9, 9]}] * 2)))
        self.listed(self.walk("a", frames=3, parts="a.json"), self.walk("fine"), self.walk("b", parts="b.json"))
        message = self.refused('item 0 "a"', 'item 2 "b"', '"a.json"', '"b.json"', "3", "9 by 9")
        self.assertTrue(message.startswith(str(self.art / "sources.json") + ": "), message)
        self.assertNotIn("item 1", message)
        self.assertNotIn(str(self.art / "a.json"), message)

    def test_a_malformed_file_and_a_misfit_are_told_together(self) -> None:
        self.put("a.json", "{oops")
        self.put("b.json", json.dumps(document()))
        self.listed(self.walk("a", parts="a.json"), self.walk("b", frames=3, parts="b.json"))
        self.refused("item 0", "item 1", "not valid JSON", "2 frames")

    def test_the_parts_file_is_read_once_and_what_is_copied_is_what_was_checked(self) -> None:
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk(parts="p.json"))
        real_parse, original = parts.parse, (self.art / "p.json").read_bytes()

        def parse_then_change(data: bytes, name: object) -> dict:
            found = real_parse(data, name)  # type: ignore[arg-type]
            (self.art / "p.json").write_text("changed after it was checked", encoding="utf-8")
            return found

        with mock.patch.object(parts, "read_bytes", wraps=parts.read_bytes) as read, mock.patch.object(parts, "parse", parse_then_change):
            item = self.make()["items"][0]
        self.assertEqual(read.call_count, 1)
        self.assertEqual((self.folder / item["parts"]).read_bytes(), original)

    def test_no_file_is_written_into_the_round_when_something_is_wrong_with_the_parts(self) -> None:
        self.put("p.json", json.dumps(document()))
        self.listed(self.walk(frames=3, parts="p.json"))
        self.refused("2 frames")


class FromNames(RoundCase):
    def frames(self, folder: str, count: int = 2, size: "tuple[int, int]" = (4, 3)) -> None:
        for number in range(1, count + 1):
            self.put(f"{folder}/{number:02d}.png", png(RED if number % 2 else GREEN, *size))

    def test_a_parts_json_next_to_numbered_frames_is_the_parts_of_that_animation(self) -> None:
        self.frames("knight")
        self.put("knight/parts.json", json.dumps(document()))
        (item,) = self.make()["items"]
        self.assertEqual((item["type"], item["subject"], item["parts"]), ("animation", "knight", "images/knight/parts.json"))
        self.assertEqual((self.folder / item["parts"]).read_bytes(), (self.art / "knight" / "parts.json").read_bytes())
        found = parts.load(self.folder, item)
        assert found is not None
        self.assertEqual(found.names, ("head", "sword"))

    def test_the_parts_file_is_not_an_item_of_its_own_and_the_other_files_of_the_folder_still_are(self) -> None:
        self.frames("knight")
        self.put("knight/parts.json", json.dumps(document()))
        self.put("knight/swing.wav", wav())
        items = self.make()["items"]
        self.assertEqual(sorted((item["subject"], item["type"]) for item in items), [("knight", "animation"), ("knight", "audio")])
        self.assertEqual(sum("parts" in item for item in items), 1)

    def test_animations_in_folders_of_their_own_have_their_own_parts(self) -> None:
        self.frames("knight/walk")
        self.frames("knight/run")
        self.frames("knight/sit")
        self.put("knight/walk/parts.json", json.dumps(document()))
        self.put("knight/run/parts.json", json.dumps(document(parts=["tail"], frames=[{"size": [4, 3]}] * 2)))
        items = {item["subject"]: item for item in self.make()["items"]}
        self.assertEqual(set(items), {"knight walk", "knight run", "knight sit"})
        self.assertEqual(parts.load(self.folder, items["knight walk"]).names, ("head", "sword"))  # type: ignore[union-attr]
        self.assertEqual(parts.load(self.folder, items["knight run"]).names, ("tail",))  # type: ignore[union-attr]
        self.assertNotIn("parts", items["knight sit"])

    def test_a_parts_json_that_is_not_beside_the_frames_is_not_theirs(self) -> None:
        self.frames("knight/walk")
        self.put("knight/parts.json", json.dumps(document()))
        self.put("knight/idle.png")
        self.assertTrue(all("parts" not in item for item in self.make()["items"]))

    def test_a_parts_json_in_a_folder_that_is_no_animation_is_left_alone(self) -> None:
        self.put("potions/red.png")
        self.put("potions/blue.png")
        self.put("potions/parts.json", "{not even json")
        self.assertEqual(len(self.make()["items"]), 2)

    def test_a_malformed_one_is_refused_with_the_animation_and_the_problem(self) -> None:
        self.frames("knight")
        self.put("knight/parts.json", json.dumps(document(frames=[{"size": [4, 3], "points": {"hand": [9, 9]}}] * 2)))
        self.refused("knight", "parts.json", '"hand"')

    def test_a_count_that_differs_is_refused(self) -> None:
        self.frames("knight", count=3)
        self.put("knight/parts.json", json.dumps(document()))
        self.refused("knight", "2 frames", "3")

    def test_a_size_that_differs_is_refused(self) -> None:
        self.frames("knight", size=(5, 5))
        self.put("knight/parts.json", json.dumps(document()))
        self.refused("knight", "frame 0", "4 by 3", "5 by 5")

    def test_the_frames_are_taken_in_their_numeric_order_for_the_parts(self) -> None:
        for number, size in ((2, (4, 3)), (10, (6, 6)), (1, (4, 3))):
            self.put(f"knight/{number}.png", png(RED, *size))
        self.put("knight/parts.json", json.dumps(document(frames=[{"size": [4, 3]}, {"size": [4, 3]}, {"size": [6, 6]}])))
        (item,) = self.make()["items"]
        self.assertEqual(item["parts"], "images/knight/parts.json")

    def test_the_name_is_looked_for_as_it_is_written_on_every_system(self) -> None:
        self.frames("knight")
        self.put("knight/Parts.JSON", json.dumps(document(frames=[{"size": [1, 1]}])))
        (item,) = self.make()["items"]
        self.assertNotIn("parts", item)  # a file of another name is not the parts, and does not stop the round

    def test_a_folder_named_parts_json_next_to_the_frames_is_refused_clearly(self) -> None:
        self.frames("knight")
        (self.art / "knight" / "parts.json").mkdir()
        self.refused("knight", "parts.json", "not a file")

    def test_a_broken_link_named_parts_json_next_to_the_frames_is_refused_clearly(self) -> None:
        self.frames("knight")
        link_to(self.project / "nowhere.json", self.art / "knight" / "parts.json")
        self.refused("knight", "parts.json", "not a file")

    def test_a_link_to_a_file_outside_is_refused(self) -> None:
        self.frames("knight")
        outside = self.project / "outside" / "p.json"
        outside.parent.mkdir()
        outside.write_text(json.dumps(document()), encoding="utf-8")
        link_to(outside, self.art / "knight" / "parts.json")
        self.refused("knight", "parts.json")


class FromCommand(RoundCase):
    DRAW = "import sys, pathlib; out = pathlib.Path(sys.argv[1]); "

    def draw(self, code: str) -> dict:
        command = {"run": [sys.executable, "-c", self.DRAW + code, "{out}"]}
        return self.make(source={"command": command, "name": "draw", "family": "creatures"}, family=None, allowed=lambda command: True)

    def test_a_command_writes_the_parts_in_its_folder_like_a_folder_does(self) -> None:
        code = (
            "(out / 'knight').mkdir(); "
            f"[(out / 'knight' / f'{{n:02d}}.png').write_bytes({png(RED, 4, 3)!r}) for n in (1, 2)]; "
            f"(out / 'knight' / 'parts.json').write_text({json.dumps(document())!r})"
        )
        (item,) = self.draw(code)["items"]
        self.assertEqual(item["parts"], "images/knight/parts.json")
        self.assertIsNotNone(parts.load(self.folder, item))

    def test_a_command_that_lists_them_in_sources_json(self) -> None:
        listed = {"format": "keepcool/sources", "version": 1, "items": [{"id": "walk", "subject": "walk", "frames": [{"file": "a.png"}, {"file": "a.png"}], "parts": "walk.json"}]}
        code = f"(out / 'a.png').write_bytes({png(RED, 4, 3)!r}); (out / 'walk.json').write_text({json.dumps(document())!r}); (out / 'sources.json').write_text({json.dumps(listed)!r})"
        (item,) = self.draw(code)["items"]
        self.assertEqual(item["parts"], "images/walk/parts.json")

    def test_a_command_whose_parts_do_not_fit_makes_no_round(self) -> None:
        code = (
            "(out / 'knight').mkdir(); "
            f"[(out / 'knight' / f'{{n:02d}}.png').write_bytes({png(RED, 4, 3)!r}) for n in (1, 2, 3)]; "
            f"(out / 'knight' / 'parts.json').write_text({json.dumps(document())!r})"
        )
        with self.assertRaises(RoundError) as caught:
            self.draw(code)
        self.assertIn("2 frames", str(caught.exception))
        self.assertEqual(list((self.project / "keepcool" / "rounds").glob("*")), [])


class Hardening(Case):
    def test_runs_that_go_far_past_the_frame_are_refused(self) -> None:
        for runs in ([2**70], [0, 2**70], [2**63, 2**63], [13]):
            with self.subTest(runs=runs):
                self.refused(one_frame(masks={"head": runs}), '"head"')

    def test_a_size_with_enormous_numbers_is_refused(self) -> None:
        self.refused(document(frames=[{"size": [2**70, 2**70]}]), '"frames"[0]', "pixels")

    def test_a_number_of_thousands_of_digits_is_refused_in_words(self) -> None:
        self.refused('{"format": "keepcool/parts", "version": 1, "parts": [], "frames": [{"size": [1, ' + "9" * 6000 + ']}]}', "not valid JSON")

    def test_a_mask_name_that_is_not_listed_goes_into_the_message_cut_short(self) -> None:
        message = self.refused(one_frame(masks={"x" * 100_000: [0, 1]}), '"frames"[0]', "not in")
        self.assertLess(len(message), 400)

    def test_a_huge_value_in_a_message_is_cut_before_it_is_written_out(self) -> None:
        self.assertLess(len(formats._brief(list(range(100_000)))), 100)
        self.assertLess(len(formats._brief({str(number): number for number in range(100_000)})), 100)
        self.assertLess(len(formats._brief("y" * 100_000)), 100)

    def test_problems_are_counted_and_not_piled_up(self) -> None:
        document_ = one_frame(points={f"p{number}": [99, 99] for number in range(200_000)})
        tracemalloc.start()
        try:
            problem = formats.parts_problem(document_)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert problem is not None
        self.assertIn("199991 more problems", problem)
        self.assertEqual(problem.count("must be [x, y]"), 10)
        self.assertLess(peak, 5 * 1024 * 1024)

    def test_a_round_that_names_its_parts_wrongly_is_refused_by_the_format(self) -> None:
        for name in ("//host/share/x.json", r"\\host\share\x.json", r"\\?\C:\x", "C:x.json", "../x.json", "", 7, None, "/x.json"):
            with self.subTest(name=name):
                path = self.folder / "round.json"
                with self.assertRaises(FormatError) as caught:
                    formats.write(path, "round", {"round": "a-01", "kind": "verdict", "family": "a", "number": 1, "created": "2026-01-31T09:30:00Z", "items": [{"id": "walk", "parts": name}]})
                self.assertIn('"parts"', str(caught.exception))
        formats.write(self.folder / "round.json", "round", {"round": "a-01", "kind": "verdict", "family": "a", "number": 1, "created": "2026-01-31T09:30:00Z", "items": [{"id": "walk", "parts": "images/walk/parts.json"}]})

    def test_a_name_that_is_not_fit_is_refused_before_the_file_system_is_asked_anything(self) -> None:
        def never(*arguments: object, **options: object) -> None:
            raise AssertionError("the file system was asked")

        for name in ("//192.0.2.1/share/x.json", r"\\192.0.2.1\share\x.json", r"\\?\C:\x.json", "C:x.json", r"C:\x.json", "/x.json", "../x.json", "images/../../x.json"):
            with self.subTest(name=name):
                with mock.patch.object(Path, "resolve", never), mock.patch("os.path.isfile", never), mock.patch("builtins.open", never), mock.patch("os.stat", never):
                    with self.assertRaises(parts.PartsError):
                        parts.load(self.folder, {"id": "walk", "parts": name})

    def test_a_link_inside_the_round_that_leads_outside_is_refused(self) -> None:
        outside = self.folder / "outside.json"
        outside.write_text(json.dumps(document()), encoding="utf-8")
        link_to(outside, self.folder / "round" / "images" / "walk" / "parts.json")
        with self.assertRaises(parts.PartsError) as caught:
            parts.load(self.folder / "round", {"id": "walk", "parts": "images/walk/parts.json"})
        self.assertIn("outside the round", str(caught.exception))

    def test_a_folder_that_is_a_link_leading_outside_is_refused(self) -> None:
        outside = self.folder / "elsewhere"
        outside.mkdir()
        (outside / "parts.json").write_text(json.dumps(document()), encoding="utf-8")
        (self.folder / "round" / "images").mkdir(parents=True)
        link_to(outside, self.folder / "round" / "images" / "walk")
        with self.assertRaises(parts.PartsError):
            parts.load(self.folder / "round", {"id": "walk", "parts": "images/walk/parts.json"})

    def test_a_mask_is_not_kept_after_it_is_asked_for(self) -> None:
        side = 1024
        found = self.load(document(frames=[{"size": [side, side], "masks": {"head": [0, side * side]}}]))
        frame = found.frames[0]
        frame.mask("head")  # whatever is done once is done
        tracemalloc.start()
        try:
            before, _ = tracemalloc.get_traced_memory()
            for _ in range(5):
                self.assertEqual(sum(frame.mask("head")), side * side)
            after, _ = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(after - before, 100_000)  # a mask is a megabyte

    def test_two_calls_give_the_same_mask(self) -> None:
        found = self.load(document())
        self.assertEqual(found.frames[0].mask("head"), found.frames[0].mask("head"))


class ReadmeExample(unittest.TestCase):
    def test_the_example_of_the_readme_is_a_good_parts_file_that_says_what_the_text_says(self) -> None:
        text = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        found = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
        assert found is not None
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "parts.json"
        path.write_text(found[1], encoding="utf-8")
        read = parts.read_file(path)
        self.assertEqual(read["parts"], ["head", "sword"])
        (Path(folder.name) / "images" / "walk").mkdir(parents=True)
        (Path(folder.name) / "images" / "walk" / "parts.json").write_bytes(path.read_bytes())
        frame = parts.load(Path(folder.name), {"id": "walk", "parts": "images/walk/parts.json"}).frames[0]  # type: ignore[union-attr]
        self.assertEqual(frame.mask("head")[:4], bytes([0, 1, 1, 0]))  # "pixels 1 and 2 of the first row"


if __name__ == "__main__":
    unittest.main()
