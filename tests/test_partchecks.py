"""The checks of KeepCool on named parts and points: small synthetic animations with a parts file, clean ones that must get no marks and the
same with one defect planted, which must be marked on the right frame. Then what happens without parts, with parts that do not fit or
name something the file does not have, the rules that turn the checks on, and the whole way through a round with this Python as the environment.

These need Pillow and numpy, so they are skipped where those are not installed.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:  # pragma: no cover
    raise unittest.SkipTest("Pillow and numpy are not installed here")

from keepcool import checks, formats, ownchecks, pictures, pixel, rounds, rules
from pixelart import framechecks, partchecks

WIDTH, HEIGHT = 24, 16
HEAD, BODY, SWORD, ODD, GROUND = (240, 200, 160), (200, 30, 30), (180, 180, 190), (10, 200, 10), (30, 30, 30)
COLOURS = {"head": HEAD, "torso": BODY, "sword": SWORD}


def rect(x: int, y: int, width: int, height: int) -> "set[tuple[int, int]]":
    return {(x + dx, y + dy) for dx in range(width) for dy in range(height)}


def figure(x: int, y: int = 2) -> dict:
    """A knight that stands at x: its parts (sets of pixels) and points. The head sits on the torso and the sword is held against its side."""
    return {
        "parts": {"torso": rect(x + 1, y + 4, 4, 5), "head": rect(x + 2, y + 2, 2, 2), "sword": rect(x + 5, y + 3, 1, 5)},
        "points": {"shoulder": (x + 4, y + 4), "hand": (x + 5, y + 5)},
        "colours": {},
    }


def walk(count: int = 6) -> "list[dict]":
    return [figure(2 + index) for index in range(count)]


def picture(frame: dict) -> np.ndarray:
    """The pixels of a frame: the parts in their colours, the head over the torso; "colours" says other colours for some pixels."""
    image = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
    for name in ("torso", "sword", "head"):
        for x, y in frame["parts"].get(name, ()):
            image[y, x] = (*COLOURS[name], 255)
    for (x, y), colour in frame["colours"].items():
        image[y, x] = (*colour, 255)
    return image


def runs(pixels: "set[tuple[int, int]]") -> "list[int]":
    """The run-length encoding of a mask of this frame size: outside, inside, outside, ..."""
    flat = np.zeros(WIDTH * HEIGHT, bool)
    for x, y in pixels:
        flat[y * WIDTH + x] = True
    found, current, length = [], False, 0
    for each in flat:
        if bool(each) == current:
            length += 1
        else:
            found.append(length)
            current, length = bool(each), 1
    found.append(length)
    return found


def parts_file(frames: "list[dict]", size: "tuple[int, int]" = (WIDTH, HEIGHT)) -> dict:
    return {
        "format": "keepcool/parts",
        "version": 1,
        "parts": ["head", "torso", "sword"],
        "frames": [{"size": list(size), "masks": {name: runs(pixels) for name, pixels in frame["parts"].items() if pixels}, "points": {name: list(xy) for name, xy in frame["points"].items()}} for frame in frames],
    }


def write_frames(folder: Path, name: str, frames: "list[dict]") -> "list[str]":
    folder = folder / name
    folder.mkdir(parents=True, exist_ok=True)
    found = []
    for index, frame in enumerate(frames):
        image = picture(frame)
        path = folder / f"{index:02d}.png"
        path.write_bytes(pictures.write_png(pictures.Picture(image.shape[1], image.shape[0], image.tobytes())))
        found.append(str(path))
    return found


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def animation(self, name: str, frames: "list[dict]", parts: "dict | None | str" = "own") -> dict:
        """The job's entry for an animation: its frames and, unless parts is None, a parts file (the one of the frames, or the document given)."""
        entry: dict = {"subject": name, "frames": write_frames(self.root, name, frames), "palette": None}
        if parts is not None:
            document = parts_file(frames) if parts == "own" else parts
            path = self.root / name / "parts.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            entry["parts"] = str(path)
        return entry

    def look(self, check: str, animations: "dict[str, dict] | list[dict]", **parameters: object) -> dict:
        """The whole result of the environment for one request of one check, on one animation (id "a") or the animations given by id."""
        entries = animations if isinstance(animations, dict) else {"a": animations[0]}
        job = {"animations": entries, "requests": [{"rule": "r-001", "check": check, "with": parameters, "items": list(entries)}]}
        answer = json.loads(json.dumps(framechecks.run(job)))
        self.assertEqual(len(answer["results"]), 1)
        return answer["results"][0]

    def marks(self, check: str, frames: "list[dict]", **parameters: object) -> "list[dict]":
        """The marks of one check on an animation with its own parts file; none of the other answers may have said anything."""
        result = self.look(check, [self.animation("a", frames)], **parameters)
        self.assertNotIn("problem", result)
        self.assertEqual((result.get("problems", {}), result["skipped"]), ({}, {}))
        return result["items"].get("a", [])

    @staticmethod
    def at(marks: "list[dict]") -> "list[int | None]":
        return [mark.get("frame") for mark in marks]


# the settings of every check on a clean walk
CLEAN = {
    "part-disappears": {"part": "head", "min_pixels": 4},
    "part-jump": {"part": "head"},
    "parts-detached": {"parts": ["head", "torso"]},
    "part-colour": {"part": "torso"},
    "part-flip": {"part": "sword"},
    "point-distance": {"points": ["shoulder", "hand"]},
}


class Clean(Case):
    def test_a_clean_walk_gets_no_marks_from_any_check(self) -> None:
        for check, settings in CLEAN.items():
            with self.subTest(check=check):
                self.assertEqual(self.marks(check, walk(), **settings), [])

    def test_a_point_with_the_other_form_of_part_jump_is_clean_too(self) -> None:
        self.assertEqual(self.marks("part-jump", walk(), point="hand"), [])

    def test_one_frame_and_two_frames_get_no_marks(self) -> None:
        for count in (1, 2):
            for check, settings in CLEAN.items():
                with self.subTest(check=check, frames=count):
                    self.assertEqual(self.marks(check, walk(count), **settings), [])


class PartDisappears(Case):
    def test_the_first_and_the_last_frame_without_the_part_are_marked_each_with_its_neighbour(self) -> None:
        frames = walk(8)
        for index in (3, 4):
            frames[index]["parts"]["head"] = set()
        marks = self.marks("part-disappears", frames, part="head", min_pixels=4)
        self.assertEqual(self.at(marks), [3, 4])
        self.assertEqual(marks[0]["text"], "the head disappears in frame 3: 0 px, and 4 px in frame 2")
        self.assertEqual(marks[1]["text"], "the head is missing in frame 4 (0 px) and back in frame 5 (4 px)")

    def test_a_part_that_is_missing_at_the_start_appears_and_is_not_said_to_be_back(self) -> None:
        frames = walk()
        frames[0]["parts"]["head"] = set()
        marks = self.marks("part-disappears", frames, part="head", min_pixels=4)
        self.assertEqual(self.at(marks), [0])
        self.assertEqual(marks[0]["text"], "the head is missing in frame 0 (0 px) and appears in frame 1 (4 px)")

    def test_a_part_that_is_gone_for_one_frame_is_marked_once_with_both_neighbours(self) -> None:
        frames = walk()
        frames[2]["parts"]["head"] = rect(5, 4, 1, 1)
        marks = self.marks("part-disappears", frames, part="head", min_pixels=4)
        self.assertEqual(self.at(marks), [2])
        self.assertIn("1 px in frame 2", marks[0]["text"])
        self.assertIn("4 px in frame 1 and 4 px in frame 3", marks[0]["text"])

    def test_a_point_outside_the_frame_or_far_beyond_any_number_is_a_problem_of_the_animation_and_not_a_crash(self) -> None:
        for where in ([10**400, 5], [10**300, 5], [-1, 0], [WIDTH, 0], [0, HEIGHT]):
            frames = walk()
            document = parts_file(frames)
            document["frames"][2]["points"]["hand"] = where
            for check, settings in (("part-jump", {"point": "hand"}), ("point-distance", {"points": ["shoulder", "hand"]})):
                with self.subTest(where=str(where)[:12], check=check):
                    result = self.look(check, [self.animation("a", frames, parts=document)], **settings)
                    self.assertEqual(result["items"], {})
                    self.assertIn("not as the format says", result["problems"]["a"])

    def test_arithmetic_that_overflows_in_one_animation_does_not_stop_the_others(self) -> None:
        planted = walk()
        planted[3]["parts"]["head"] = set()
        with mock.patch.object(partchecks, "part_jump", side_effect=OverflowError("too big")), mock.patch.dict(framechecks.CHECKS, {"part-jump": partchecks.part_jump}):
            result = self.look("part-jump", {"x": self.animation("x", walk()), "y": self.animation("y", planted)}, part="head")
        self.assertEqual(sorted(result["problems"]), ["x", "y"])
        self.assertNotIn("problem", result)

    def test_the_threshold_decides_what_gone_is(self) -> None:
        frames = walk()
        frames[2]["parts"]["head"] = rect(5, 4, 3, 1)
        self.assertEqual(self.at(self.marks("part-disappears", frames, part="head", min_pixels=4)), [2])
        self.assertEqual(self.marks("part-disappears", frames, part="head", min_pixels=3), [])

    def test_a_part_that_was_never_there_is_not_a_part_that_disappears(self) -> None:
        frames = walk()
        for frame in frames:
            frame["parts"]["head"] = set()
        self.assertEqual(self.marks("part-disappears", frames, part="head", min_pixels=1), [])

    def test_the_default_is_a_part_with_no_pixel_at_all(self) -> None:
        frames = walk()
        frames[2]["parts"]["head"] = rect(5, 4, 1, 1)
        self.assertEqual(self.marks("part-disappears", frames, part="head"), [])
        frames[2]["parts"]["head"] = set()
        self.assertEqual(self.at(self.marks("part-disappears", frames, part="head")), [2])


class PartJump(Case):
    def test_a_part_that_jumps_is_marked_when_it_goes_and_when_it_is_back_with_the_distance(self) -> None:
        frames = walk()
        frames[3]["parts"]["head"] = {(x + 6, y) for x, y in frames[3]["parts"]["head"]}  # 7 px from the head of frame 2, and 5 from the one of frame 4
        marks = self.marks("part-jump", frames, part="head", most_px=4)
        self.assertEqual(self.at(marks), [3, 4])
        self.assertEqual(marks[0]["text"], "the head moves 7 px between frames 2 and 3")
        self.assertEqual(marks[1]["text"], "the head moves 5 px between frames 3 and 4")

    def test_the_number_is_the_distance_of_the_centres(self) -> None:
        frames = walk()
        frames[3]["parts"]["head"] = {(x + 3, y + 4) for x, y in frames[3]["parts"]["head"]}  # 3 right and 4 down: 5 px, on top of the 1 px that the walk does
        marks = self.marks("part-jump", frames, part="head", most_px=4)
        self.assertEqual(marks[0]["text"], "the head moves 5.7 px between frames 2 and 3")

    def test_the_threshold_is_the_rule_s(self) -> None:
        self.assertEqual(self.at(self.marks("part-jump", walk(), part="head", most_px=0.5)), [1, 2, 3, 4, 5])
        self.assertEqual(self.marks("part-jump", walk(), part="head", most_px=1), [])

    def test_a_point_that_jumps_is_marked_with_the_distance(self) -> None:
        frames = walk()
        frames[2]["points"]["hand"] = (frames[2]["points"]["hand"][0] + 4, frames[2]["points"]["hand"][1] + 3)
        marks = self.marks("part-jump", frames, point="hand", most_px=3)
        self.assertEqual(self.at(marks), [2, 3])
        self.assertEqual(marks[0]["text"], "the point hand moves 5.8 px between frames 1 and 2")

    def test_a_point_that_is_missing_from_a_frame_is_not_a_jump(self) -> None:
        frames = walk()
        del frames[2]["points"]["hand"]
        frames[3]["points"]["hand"] = (frames[3]["points"]["hand"][0] + 1, frames[3]["points"]["hand"][1])
        self.assertEqual(self.marks("part-jump", frames, point="hand", most_px=2), [])

    def test_a_part_that_is_empty_in_a_frame_says_nothing_about_its_pairs(self) -> None:
        frames = walk()
        frames[2]["parts"]["head"] = set()
        self.assertEqual(self.marks("part-jump", frames, part="head", most_px=2), [])

    def test_exactly_one_of_a_part_and_a_point(self) -> None:
        for settings in ({}, {"part": "head", "point": "hand"}):
            with self.subTest(settings=settings):
                result = self.look("part-jump", [self.animation("a", walk())], **settings)
                self.assertIn("exactly one", result["problem"])


class PartsDetached(Case):
    def test_the_frame_where_two_parts_come_apart_is_marked_and_the_others_are_not(self) -> None:
        frames = walk()
        frames[4]["parts"]["sword"] = {(x + 3, y) for x, y in frames[4]["parts"]["sword"]}
        marks = self.marks("parts-detached", frames, parts=["sword", "torso"])
        self.assertEqual(self.at(marks), [4])
        self.assertEqual(marks[0]["text"], "the sword and the torso touch in 0 px in frame 4, under the 1 px they need")

    def test_touching_by_a_corner_counts_and_so_does_an_overlap(self) -> None:
        frames = walk()
        frames[1]["parts"]["sword"] = {(x, y - 4) for x, y in frames[1]["parts"]["sword"]}  # its last pixel is next to the top corner of the torso, by the corner
        frames[3]["parts"]["sword"] = {(x - 1, y) for x, y in frames[3]["parts"]["sword"]}  # on the torso
        self.assertEqual(self.marks("parts-detached", frames, parts=["sword", "torso"]), [])

    def test_the_contact_is_counted_in_pixels_of_both_parts(self) -> None:
        marks = self.marks("parts-detached", walk(), parts=["sword", "torso"], min_contact=11)
        self.assertEqual(self.at(marks), [0, 1, 2, 3, 4, 5])
        self.assertIn("touch in 10 px in frame 0", marks[0]["text"])  # 5 pixels of the sword and 5 of the torso
        self.assertEqual(self.marks("parts-detached", walk(), parts=["sword", "torso"], min_contact=10), [])

    def test_the_order_of_the_two_parts_does_not_matter(self) -> None:
        frames = walk()
        frames[4]["parts"]["sword"] = {(x + 3, y) for x, y in frames[4]["parts"]["sword"]}
        self.assertEqual(self.at(self.marks("parts-detached", frames, parts=["torso", "sword"])), [4])

    def test_a_part_that_is_empty_has_no_contact_and_it_is_said(self) -> None:
        frames = walk()
        frames[2]["parts"]["sword"] = set()
        marks = self.marks("parts-detached", frames, parts=["sword", "torso"])
        self.assertEqual(self.at(marks), [2])
        self.assertIn("the sword is empty there", marks[0]["text"])


class PartColour(Case):
    def test_a_colour_that_only_one_frame_has_in_a_part_is_marked(self) -> None:
        frames = walk()
        frames[3]["colours"] = {(x, y): ODD for x, y in sorted(frames[3]["parts"]["torso"])[:4]}
        marks = self.marks("part-colour", frames, part="torso")
        self.assertEqual(self.at(marks), [3])
        self.assertEqual(marks[0]["text"], "the torso has 1 colour in frame 3 that it has in no other frame (#0ac80a, 4 pixels)")

    def test_the_threshold_is_the_pixels_beyond_which_it_is_marked(self) -> None:
        frames = walk()
        frames[3]["colours"] = {(x, y): ODD for x, y in sorted(frames[3]["parts"]["torso"])[:4]}
        self.assertEqual(self.marks("part-colour", frames, part="torso", most_new=4), [])
        self.assertEqual(self.at(self.marks("part-colour", frames, part="torso", most_new=3)), [3])

    def test_a_colour_that_two_frames_have_is_not_marked(self) -> None:
        frames = walk()
        for index in (2, 3):
            frames[index]["colours"] = {(x, y): ODD for x, y in sorted(frames[index]["parts"]["torso"])[:4]}
        self.assertEqual(self.marks("part-colour", frames, part="torso"), [])

    def test_a_colour_that_another_part_has_is_not_this_part_s_and_the_other_part_s_pixels_are_not_counted(self) -> None:
        frames = walk()
        pixels = sorted(frames[3]["parts"]["head"])  # the odd pixels are in the torso's mask and also in the head's, in one frame only: they are of both, so of neither
        frames[3]["parts"]["torso"] = frames[3]["parts"]["torso"] | set(pixels)
        frames[3]["colours"] = {pixel_: ODD for pixel_ in pixels}
        self.assertEqual(self.marks("part-colour", frames, part="torso"), [])
        self.assertEqual(self.marks("part-colour", frames, part="head"), [])

    def test_the_pixels_of_a_part_that_are_clear_in_the_frame_are_not_its_own(self) -> None:
        frames = walk()
        frames[3]["parts"]["torso"] = frames[3]["parts"]["torso"] | rect(15, 10, 3, 3)  # in the mask, and clear in the frame
        self.assertEqual(self.marks("part-colour", frames, part="torso"), [])

    def test_two_frames_are_too_few_for_a_colour_to_be_in_one_frame_only(self) -> None:
        frames = walk(2)
        frames[1]["colours"] = {(x, y): ODD for x, y in sorted(frames[1]["parts"]["torso"])[:4]}
        self.assertEqual(self.marks("part-colour", frames, part="torso"), [])

    def test_an_animation_that_is_not_pixel_art_is_skipped_with_no_marks(self) -> None:
        frames = walk()
        entry = self.animation("a", frames)
        for index, path in enumerate(entry["frames"]):
            image = picture(frames[index])
            for number, (x, y) in enumerate(sorted(frames[index]["parts"]["torso"])):
                image[y, x] = (number * 3 % 256, 10, number * 7 % 256, 255)
            image[10:14, 0:20] = [[(a * 4 % 256, b * 20 % 256, (a + b) % 256, 255) for a in range(20)] for b in range(4)]
            Path(path).write_bytes(pictures.write_png(pictures.Picture(WIDTH, HEIGHT, image.tobytes())))
        result = self.look("part-colour", [entry], part="torso", most_new=0)
        self.assertEqual(result["items"], {})
        self.assertIn("not pixel art", result["skipped"]["a"])


class PartFlip(Case):
    def test_a_part_that_turns_over_is_marked_when_it_does_and_when_it_is_back(self) -> None:
        frames = walk()
        frames[3]["parts"]["sword"] = rect(7, 5, 5, 1)  # lying down
        marks = self.marks("part-flip", frames, part="sword", most_degrees=45)
        self.assertEqual(self.at(marks), [3, 4])
        self.assertEqual(marks[0]["text"], "the sword turns 90 degrees between frames 2 and 3")

    def test_the_threshold_is_the_rule_s(self) -> None:
        frames = walk()
        frames[3]["parts"]["sword"] = {(x + 2 - y + 3, y) for x, y in frames[3]["parts"]["sword"]}  # a slant of 45 degrees
        self.assertEqual(self.at(self.marks("part-flip", frames, part="sword", most_degrees=30)), [3, 4])
        self.assertEqual(self.marks("part-flip", frames, part="sword", most_degrees=50), [])

    def test_angles_are_taken_modulo_180_so_that_slanting_one_way_and_the_other_is_a_small_turn(self) -> None:
        frames = walk()
        slant = [(0, 0), (1, 0), (2, 0), (3, 0), (4, 1), (5, 1), (6, 1), (7, 1)]  # about 7 degrees one way
        frames[2]["parts"]["sword"] = {(x + 4, y + 4) for x, y in slant}
        frames[3]["parts"]["sword"] = {(x + 4, 5 - y + 4) for x, y in slant}  # and the other, which is 173 degrees, 14 apart
        marks = self.marks("part-flip", frames, part="sword", most_degrees=45)
        self.assertEqual(self.at(marks), [2, 4])  # the two turns to and from the vertical sword are marked; the one between the slants is not
        self.assertEqual(self.marks("part-flip", frames[2:4], part="sword", most_degrees=45), [])

    def test_a_part_that_has_no_axis_says_nothing(self) -> None:
        frames = walk()
        frames[2]["parts"]["head"] = rect(5, 4, 3, 3)  # a square
        frames[3]["parts"]["head"] = {(5, 4), (6, 5)}
        self.assertEqual(self.marks("part-flip", frames, part="head", most_degrees=10), [])
        frames[1]["parts"]["head"] = {(5, 4)}  # a single pixel
        self.assertEqual(self.marks("part-flip", frames, part="head", most_degrees=10), [])


class PointDistance(Case):
    def test_the_frame_where_the_distance_is_not_what_it_is_everywhere_else_is_marked(self) -> None:
        frames = walk()
        frames[3]["points"]["hand"] = (frames[3]["points"]["hand"][0] + 4, frames[3]["points"]["hand"][1])
        marks = self.marks("point-distance", frames, points=["shoulder", "hand"], most_change_px=2)
        self.assertEqual(self.at(marks), [3])
        self.assertEqual(marks[0]["text"], "the distance between the shoulder and the hand is 5.1 px in frame 3, and 1.4 px in the median of the animation")

    def test_the_threshold_is_the_rule_s(self) -> None:
        frames = walk()
        frames[3]["points"]["hand"] = (frames[3]["points"]["hand"][0] + 4, frames[3]["points"]["hand"][1])
        self.assertEqual(self.marks("point-distance", frames, points=["shoulder", "hand"], most_change_px=4), [])
        self.assertEqual(self.at(self.marks("point-distance", frames, points=["shoulder", "hand"], most_change_px=3.5)), [3])

    def test_frames_that_lack_one_of_the_points_are_left_out_and_two_frames_are_too_few(self) -> None:
        frames = walk()
        del frames[2]["points"]["hand"]
        frames[3]["points"]["hand"] = (frames[3]["points"]["hand"][0] + 4, frames[3]["points"]["hand"][1])
        self.assertEqual(self.at(self.marks("point-distance", frames, points=["shoulder", "hand"], most_change_px=2)), [3])
        for index in (0, 1, 4):
            del frames[index]["points"]["hand"]
        self.assertEqual(self.marks("point-distance", frames, points=["shoulder", "hand"], most_change_px=0), [])


class WhatCannotBeLookedAt(Case):
    def test_an_animation_with_no_parts_gets_a_problem_of_its_own_and_the_others_keep_their_marks(self) -> None:
        planted = walk()
        planted[3]["parts"]["head"] = set()
        result = self.look("part-disappears", {"bare": self.animation("bare", walk(), parts=None), "planted": self.animation("planted", planted)}, part="head", min_pixels=4)
        self.assertNotIn("problem", result)
        self.assertEqual(list(result["items"]), ["planted"])
        self.assertEqual(list(result["problems"]), ["bare"])
        self.assertIn("no parts file", result["problems"]["bare"])

    def test_parts_for_another_number_of_frames_or_other_sizes_do_not_fit_and_say_so(self) -> None:
        frames = walk()
        for name, document, words in (
            ("count", parts_file(frames[:4]), "has 4 frames and the animation has 6"),
            ("size", {**parts_file(frames), "frames": [{"size": [12, 8], "masks": {}, "points": {}}] * 6}, "12 by 8"),
        ):
            with self.subTest(name):
                result = self.look("part-jump", [self.animation("a", frames, parts=document)], part="head")
                self.assertEqual(result["items"], {})
                self.assertIn(words, result["problems"]["a"])
                self.assertIn("did not run", result["problems"]["a"])

    def test_a_part_or_a_point_that_the_file_does_not_have_is_a_problem_of_that_animation(self) -> None:
        for check, settings, words in (
            ("part-disappears", {"part": "tail"}, 'no part "tail"'),
            ("parts-detached", {"parts": ["head", "tail"]}, 'no part "tail"'),
            ("part-jump", {"point": "elbow"}, 'no point "elbow"'),
            ("point-distance", {"points": ["hand", "elbow"]}, 'no point "elbow"'),
        ):
            with self.subTest(check=check):
                result = self.look(check, [self.animation("a", walk())], **settings)
                self.assertEqual(result["items"], {})
                self.assertIn(words, result["problems"]["a"])

    def test_a_parts_file_that_is_not_as_the_format_says_is_a_problem_and_not_a_crash(self) -> None:
        for document in ({"format": "keepcool/parts"}, [], {"format": "keepcool/parts", "parts": ["head"], "frames": [{"size": [24, 16], "masks": {"head": [999999]}}] * 6}):
            with self.subTest(document=str(document)[:40]):
                result = self.look("part-jump", [self.animation("a", walk(), parts=document)], part="head")
                self.assertEqual(result["items"], {})
                self.assertIn("not as the format says", result["problems"]["a"])

    def test_a_job_that_leaves_the_parts_out_or_names_a_missing_file_is_a_problem_too(self) -> None:
        entry = self.animation("a", walk(), parts=None)
        entry["parts"] = str(self.root / "nothing.json")
        self.assertIn("not there", self.look("part-jump", [entry], part="head")["problems"]["a"])
        entry = self.animation("a", walk(), parts=None)
        entry["parts_problem"] = "its parts file x is not a file of the round"
        self.assertEqual(self.look("part-jump", [entry], part="head")["problems"]["a"], "its parts file x is not a file of the round")


class Naming(unittest.TestCase):
    """What a rule may say of these checks, and that the table of the rules and the one of the environment agree."""

    @staticmethod
    def problems(name: str, **given: object) -> "list[str]":
        return formats.acts_problems({"as": "check", "keepcool": name, "with": given})

    def test_the_settings_of_a_clean_walk_and_the_documented_ones_are_valid(self) -> None:
        for check, settings in CLEAN.items():
            self.assertEqual(self.problems(check, **settings), [], check)
        self.assertEqual(self.problems("part-jump", point="hand", most_px=2.5), [])
        self.assertEqual(self.problems("part-flip", part="sword", most_degrees=30), [])
        self.assertEqual(self.problems("point-distance", points=["shoulder", "hand"], most_change_px=1.5), [])

    def test_what_a_check_needs_must_be_given(self) -> None:
        for check, key in (("part-disappears", "part"), ("part-colour", "part"), ("part-flip", "part"), ("parts-detached", "parts"), ("point-distance", "points")):
            self.assertIn(key, " ".join(formats.acts_problems({"as": "check", "keepcool": check, "with": {}})), check)
        self.assertIn("exactly one", " ".join(self.problems("part-jump")))
        self.assertIn("exactly one", " ".join(self.problems("part-jump", part="head", point="hand")))

    def test_names_thresholds_and_parameters_of_another_check_are_refused(self) -> None:
        for check, given in (
            ("part-disappears", {"part": ""}),
            ("part-disappears", {"part": "two words"}),
            ("part-disappears", {"part": 3}),
            ("part-disappears", {"part": "head", "min_pixels": 0}),
            ("part-disappears", {"part": "head", "min_pixels": 1.5}),
            ("part-jump", {"part": "head", "most_px": -1}),
            ("part-jump", {"point": "hand", "most_px": True}),
            ("part-jump", {"part": "head", "most_degrees": 3}),
            ("parts-detached", {"parts": ["head"]}),
            ("parts-detached", {"parts": ["head", "head"]}),
            ("parts-detached", {"parts": "head,torso"}),
            ("parts-detached", {"parts": ["head", "torso"], "min_contact": 0}),
            ("part-colour", {"part": "head", "most_new": -1}),
            ("part-flip", {"part": "sword", "most_degrees": 91}),
            ("point-distance", {"points": ["a", "b"], "most_change_px": "2"}),
            ("point-distance", {"points": ["a", "b c"]}),
        ):
            with self.subTest(check=check, given=given):
                self.assertTrue(self.problems(check, **given))

    def test_the_two_tables_have_the_same_checks_and_parameters_and_none_of_these_is_on_by_default(self) -> None:
        names = set(partchecks.CHECKS)
        self.assertEqual(names, set(CLEAN))
        self.assertTrue(names <= set(ownchecks.REGISTRY))
        for name in names:
            entry = ownchecks.REGISTRY[name]
            self.assertEqual(set(entry.params), set(partchecks.DEFAULTS[name]), name)
            self.assertTrue(set(entry.required) | set(entry.either) <= set(entry.params))
            self.assertEqual(entry.looks_at, ownchecks.PARTS)
        self.assertFalse(names & {rule["acts"]["keepcool"] for rule in rules.starter("en") if rule["default"]})

    def test_a_rule_that_names_one_is_accepted_into_the_rules_of_a_project(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        added = rules.add(Path(folder.name), text="The head stays on.", scope={"level": "family", "name": "knights"}, acts={"as": "check", "keepcool": "part-disappears", "with": {"part": "head", "min_pixels": 4}}, defect="the head vanishes", origin="note", state="active")
        self.assertEqual(added["acts"]["with"]["part"], "head")


class Whole(unittest.TestCase):
    """A round of three animations, two with the parts file the project gave and one without, the rules of the project, this Python as the environment."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "game", self.root / "home"
        art = self.project / "art"
        planted = walk()
        planted[3]["parts"]["head"] = set()
        planted[4]["parts"]["sword"] = {(x + 3, y) for x, y in planted[4]["parts"]["sword"]}
        jog = walk()
        jog[2]["parts"]["head"] = set()
        sources = []
        for name, frames, has_parts in (("knight-walk", planted, True), ("knight-idle", walk(), False), ("knight-jog", jog, True)):
            write_frames(art, name, frames)
            item = {"id": name, "subject": name, "frames": [{"file": f"{name}/{index:02d}.png", "ms": 80} for index in range(len(frames))], "family": "knights"}
            if has_parts:
                (art / f"{name}.parts.json").write_text(json.dumps(parts_file(frames)), encoding="utf-8")
                item["parts"] = f"{name}.parts.json"
            sources.append(item)
        formats.write(art / "sources.json", "sources", {"items": sources})
        self.rule_head = rules.add(self.project, text="The head stays on.", scope={"level": "family", "name": "knights"}, acts={"as": "check", "keepcool": "part-disappears", "with": {"part": "head", "min_pixels": 4}}, defect="head", origin="note", state="active")["id"]
        self.rule_sword = rules.add(self.project, text="The sword is held.", scope={"level": "project"}, acts={"as": "check", "keepcool": "parts-detached", "with": {"parts": ["sword", "torso"]}}, defect="sword", origin="note", state="active")["id"]
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="knights")
        self.round = rounds.read(self.folder)["round"]
        pixel.use(self.home, sys.executable)

    def test_rules_turn_the_checks_on_and_the_marks_are_in_checks_json_with_a_problem_for_the_animation_without_parts(self) -> None:
        calls = []
        real = pixel._run

        def counting(arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
            calls.append(arguments)
            return real(arguments, timeout, cwd)

        with mock.patch.object(pixel, "_run", side_effect=counting):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual(len([call for call in calls if "check" in call]), 1)
        by_rule = {entry["rule"]: entry for entry in outcome["checks"]}
        head, sword = by_rule[self.rule_head], by_rule[self.rule_sword]
        self.assertEqual((head["state"], sword["state"]), ("done", "done"))
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in head["items"].items()}, {"knight-walk": [3], "knight-jog": [2]})
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in sword["items"].items()}, {"knight-walk": [4]})
        for entry in (head, sword):
            self.assertIn("knight-idle: ", entry["problem"])
            self.assertIn("no parts file", entry["problem"])
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], outcome["checks"])
        self.assertEqual(len(checks.for_page(self.project, self.round)["knight-walk"]), 2)

    def test_a_parts_file_that_is_gone_from_the_round_is_a_problem_of_that_animation_only(self) -> None:
        (self.folder / "images" / "knight-walk" / "parts.json").unlink()
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        head = next(entry for entry in outcome["checks"] if entry["rule"] == self.rule_head)
        self.assertEqual(head["state"], "done")
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in head["items"].items()}, {"knight-jog": [2]})
        self.assertIn("knight-walk: its parts file images/knight-walk/parts.json is not a file of the round", head["problem"])

    def test_a_parts_file_that_is_a_link_out_of_the_round_is_not_followed(self) -> None:
        outside = self.root / "outside.json"
        outside.write_text((self.folder / "images" / "knight-jog" / "parts.json").read_text(encoding="utf-8"), encoding="utf-8")
        mine = self.folder / "images" / "knight-walk" / "parts.json"
        mine.unlink()
        try:
            mine.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("links cannot be made here")
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        head = next(entry for entry in outcome["checks"] if entry["rule"] == self.rule_head)
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in head["items"].items()}, {"knight-jog": [2]})
        self.assertIn("knight-walk: its parts file images/knight-walk/parts.json is not a file of the round", head["problem"])

    def test_the_checks_on_parts_are_not_on_unless_a_rule_says_so(self) -> None:
        for rule in (self.rule_head, self.rule_sword):
            rules.decide(self.project, rule, "retired")
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        self.assertEqual({entry["command"] for entry in outcome["checks"]}, {"keepcool:silhouette-jump", "keepcool:colours", "keepcool:stray-pixels"})

    def test_parts_that_stopped_fitting_the_frames_are_a_problem_of_the_animation_and_the_round_goes_on(self) -> None:
        document = json.loads((self.folder / "images" / "knight-walk" / "parts.json").read_text(encoding="utf-8"))
        document["frames"] = [{**frame, "size": [12, 8], "masks": {}, "points": {}} for frame in document["frames"]]  # as if the frames had been reduced
        (self.folder / "images" / "knight-walk" / "parts.json").write_text(json.dumps(document), encoding="utf-8")
        outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        head = next(entry for entry in outcome["checks"] if entry["rule"] == self.rule_head)
        self.assertEqual((head["state"], list(head["items"])), ("done", ["knight-jog"]))  # the other animation keeps its mark
        self.assertIn("knight-walk: ", head["problem"])
        self.assertIn("12 by 8", head["problem"])


if __name__ == "__main__":
    unittest.main()
