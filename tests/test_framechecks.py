"""The checks of KeepCool on the frames of animations: small pixel art animations drawn here, clean ones that must get no marks with the
defaults, and the same with one defect planted, which must be marked on the right frame. Then the whole way: a round, the rules, the real
environment (this Python, which has Pillow and numpy here) and checks.json.

These need Pillow and numpy, so they are skipped where those are not installed.
"""

import json
import re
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
from pixelart import framechecks

WIDTH, HEIGHT = 24, 16
HEAD, BODY, LEGS, SWORD, OTHER, GROUND = (240, 200, 160), (200, 30, 30), (40, 60, 200), (180, 180, 190), (10, 200, 10), (30, 30, 30)
FLOOR = 12  # the row of the feet of the figure


def figure(x: int, y: int = 3, step: int = 0) -> "dict[tuple[int, int], tuple[int, int, int]]":
    """A knight of 5 by 10 pixels with a sword on its right, from its left column x; its legs open and close with step."""
    pixels: "dict[tuple[int, int], tuple[int, int, int]]" = {}
    for row in range(2):
        for column in (2, 3):
            pixels[(x + column, y + row)] = HEAD
    for row in range(2, 7):
        for column in range(1, 5):
            pixels[(x + column, y + row)] = BODY
    for row in range(2, 6):
        pixels[(x + 5, y + row)] = SWORD
    for row in range(7, 10):
        for column in ((1, 4) if step % 2 == 0 else (2, 3)):
            pixels[(x + column, y + row)] = LEGS
    return pixels


def draw(pixels: "dict[tuple[int, int], tuple[int, int, int]]", opaque: bool = False) -> np.ndarray:
    frame = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
    if opaque:
        frame[...] = (*GROUND, 255)
    for (x, y), colour in pixels.items():
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            frame[y, x] = (*colour, 255)
    return frame


def walk(count: int = 8, opaque: bool = False) -> "list[dict]":
    """The pixels of each frame of a figure that walks one pixel to the right at each frame."""
    return [figure(2 + index, step=index) for index in range(count)]


def arrays(frames: "list[dict]", opaque: bool = False) -> "list[np.ndarray]":
    return [draw(frame, opaque) for frame in frames]


def write(folder: Path, name: str, images: "list[np.ndarray]") -> "list[str]":
    """The frames as PNG files in a folder of their own; their paths."""
    folder = folder / name
    folder.mkdir(parents=True, exist_ok=True)
    found = []
    for index, image in enumerate(images):
        path = folder / f"{index:02d}.png"
        path.write_bytes(pictures.write_png(pictures.Picture(image.shape[1], image.shape[0], image.tobytes())))
        found.append(str(path))
    return found


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def look(self, check: str, animations: "dict[str, list[np.ndarray]]", only: "str | None" = None, palette: "list | None" = None, **parameters: object) -> "dict[str, list[dict]]":
        """The marks of one check on these animations (by id), run as the environment runs it, by id of animation."""
        job = {
            "animations": {name: {"subject": name, "frames": write(self.root, name, images), "palette": palette} for name, images in animations.items()},
            "requests": [{"rule": "r-001", "check": check, "with": parameters, "items": [only] if only else list(animations)}],
        }
        answer = json.loads(json.dumps(framechecks.run(job)))
        self.assertEqual(len(answer["results"]), 1)
        self.assertNotIn("problem", answer["results"][0], answer)
        self.skipped = answer["results"][0]["skipped"]
        return answer["results"][0]["items"]

    def frames_of(self, marks: "list[dict]") -> "list[int | None]":
        return [mark.get("frame") for mark in marks]


class Clean(Case):
    def test_clean_animations_get_no_marks_with_the_defaults(self) -> None:
        for opaque in (False, True):
            clean = {"knight-walk": arrays(walk(), opaque)}
            for check in ("silhouette-jump", "colours", "stray-pixels"):
                with self.subTest(check=check, opaque=opaque):
                    self.assertEqual(self.look(check, clean), {})

    def test_a_still_figure_a_two_frame_animation_and_one_frame_get_no_marks_either(self) -> None:
        for count in (1, 2, 3):
            with self.subTest(frames=count):
                still = {"idle": arrays([figure(5)] * count)}
                for check in ("silhouette-jump", "colours", "stray-pixels"):
                    self.assertEqual(self.look(check, still), {})

    def test_the_ground_and_the_mirror_say_nothing_when_all_is_right(self) -> None:
        right = arrays(walk())
        left = [frame[:, ::-1].copy() for frame in right]
        self.assertEqual(self.look("ground", {"knight-walk": right}, row=FLOOR), {})
        self.assertEqual(self.look("mirror", {"right": right, "left": left}, pairs=[["right", "left"]]), {})

    def test_an_animation_with_nothing_in_it_is_not_marked(self) -> None:
        empty = {"nothing": [np.zeros((HEIGHT, WIDTH, 4), np.uint8)] * 4}
        for check in ("silhouette-jump", "colours", "stray-pixels"):
            self.assertEqual(self.look(check, empty), {})
        self.assertEqual(self.look("ground", empty, row=0), {})


class SilhouetteJump(Case):
    def test_a_frame_that_jumps_away_and_comes_back_is_marked_alone(self) -> None:
        frames = walk()
        frames[4] = figure(14, step=4)
        marks = self.look("silhouette-jump", {"w": arrays(frames)})["w"]
        self.assertEqual(self.frames_of(marks), [4])
        self.assertRegex(marks[0]["text"], r"frame 4 jumps away: it is 9 px from frame 3 and 7 px from frame 5")

    def test_a_jump_that_stays_is_marked_on_the_frame_after_it_with_the_distance(self) -> None:
        frames = walk(4) + [figure(14 + index, step=index) for index in range(4)]
        marks = self.look("silhouette-jump", {"w": arrays(frames)})["w"]
        self.assertEqual(self.frames_of(marks), [4])
        self.assertEqual(marks[0]["text"], "the silhouette moves 9 px between frames 3 and 4")

    def test_a_frame_that_covers_the_whole_picture_is_marked_for_how_little_it_overlaps(self) -> None:
        frames = arrays(walk())
        frames[3] = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
        frames[3][..., :3], frames[3][..., 3] = BODY, 255
        marks = self.look("silhouette-jump", {"w": frames})["w"]
        self.assertEqual(self.frames_of(marks), [3])
        self.assertRegex(marks[0]["text"], r"overlaps only \d+% with the one of frame 2 and \d+% with the one of frame 4")

    def test_an_empty_frame_among_frames_with_something_is_marked_and_does_not_make_a_jump(self) -> None:
        frames = arrays(walk())
        frames[3][...] = 0
        marks = self.look("silhouette-jump", {"w": frames})["w"]
        self.assertEqual(marks, [{"text": "frame 3 has no silhouette, and the others have one", "frame": 3}])

    def test_a_stray_pixel_does_not_make_the_figure_seem_to_move(self) -> None:
        frames = walk()
        frames[5][(22, 1)] = OTHER
        self.assertEqual(self.look("silhouette-jump", {"w": arrays(frames)}), {})

    def test_the_parameters_change_what_is_marked(self) -> None:
        frames = walk()
        frames[4] = figure(7, step=4)  # 2 px from frame 3 and from frame 5, which are 2 px apart: a small hop, 0.4 of the box
        self.assertEqual(self.look("silhouette-jump", {"w": arrays(frames)}), {})
        self.assertEqual(self.frames_of(self.look("silhouette-jump", {"w": arrays(frames)}, shift=0.3)["w"]), [4])
        self.assertEqual(self.look("silhouette-jump", {"w": arrays(walk())}, shift=0.1)["w"][0]["frame"], 1)  # one pixel is a fifth of the width of the box

    def test_it_works_on_the_ground_colour_when_there_is_no_clear_pixel(self) -> None:
        frames = walk()
        frames[4] = figure(14, step=4)
        self.assertEqual(self.frames_of(self.look("silhouette-jump", {"w": arrays(frames, opaque=True)})["w"]), [4])

    def test_a_figure_that_covers_two_corners_does_not_turn_the_picture_inside_out(self) -> None:
        frames = []
        for width in range(4, 10):
            frame = draw({}, opaque=True)
            frame[:, :width] = (*BODY, 255)  # a wall that grows one pixel at a time, from the left edge
            frames.append(frame)
        for check in ("silhouette-jump", "colours", "stray-pixels"):
            self.assertEqual(self.look(check, {"w": frames}), {}, check)


class Opaque(Case):
    """Pixel art on a dark ground with no clear pixel: nothing of the ground may be taken for the figure."""

    PALETTE = [list(colour) for colour in (HEAD, BODY, LEGS, SWORD)]

    def noisy(self) -> "list[np.ndarray]":
        generator = np.random.default_rng(7)
        frames = arrays(walk(), opaque=True)
        for frame in frames:
            ground = (frame[..., :3] == GROUND).all(axis=-1)
            touched = ground & (generator.random(ground.shape) < 0.01)
            frame[..., :3][touched] = np.array(GROUND) + generator.choice([-1, 1], size=(int(touched.sum()), 3))
        return frames

    def test_clean_frames_on_a_dark_ground_with_the_palette_of_the_style_get_no_marks(self) -> None:
        for check in ("silhouette-jump", "colours", "stray-pixels"):
            self.assertEqual(self.look(check, {"w": arrays(walk(), opaque=True)}, palette=self.PALETTE), {}, check)

    def test_a_little_noise_in_the_ground_is_not_stray_pixels_nor_new_colours_nor_a_jump(self) -> None:
        frames = self.noisy()
        self.assertTrue(any((frame[..., :3] != GROUND).any(axis=-1).sum() > 35 for frame in frames))  # there is more than the 35 pixels of the figure: the noise is there
        for check in ("silhouette-jump", "colours", "stray-pixels"):
            self.assertEqual(self.look(check, {"w": frames}, palette=self.PALETTE), {}, check)

    def test_the_colours_are_those_of_the_figure_only(self) -> None:
        frames = arrays(walk(), opaque=True)
        frames[3][5, 5] = (*OTHER, 255)  # inside the figure
        marks = self.look("colours", {"w": frames}, palette=self.PALETTE)["w"]
        self.assertEqual(self.frames_of(marks), [3, 3])  # a colour that only frame 3 has, and one outside the palette


class Colours(Case):
    def test_a_colour_that_only_one_middle_frame_has_is_marked_on_that_frame(self) -> None:
        frames = walk()
        for point in ((5, 6), (5, 7), (6, 7)):
            frames[3][point] = OTHER
        marks = self.look("colours", {"w": arrays(frames)})["w"]
        self.assertEqual(self.frames_of(marks), [3])
        self.assertIn("#0ac80a", marks[0]["text"])
        self.assertIn("3 pixels", marks[0]["text"])

    def test_a_colour_in_the_first_or_last_frame_or_in_two_frames_is_not(self) -> None:
        for where in ((0,), (7,), (3, 4)):
            frames = walk()
            for index in where:
                for step in range(4):  # a patch of 4 pixels: more than a few
                    frames[index][(4 + index + step % 2, 5 + step // 2)] = OTHER
            with self.subTest(frames=where):
                self.assertEqual(self.look("colours", {"w": arrays(frames)}), {})

    def test_a_few_pixels_of_it_elsewhere_are_forgiven_and_more_are_not(self) -> None:
        frames = walk()
        for step in range(6):
            frames[3][(5 + step % 3, 5 + step // 3)] = OTHER  # a patch of 6 pixels in frame 3
        frames[6][(8, 6)] = OTHER  # and one pixel in frame 6
        self.assertEqual(self.frames_of(self.look("colours", {"w": arrays(frames)})["w"]), [3])  # the one pixel elsewhere is forgiven, the six are not
        self.assertEqual(self.look("colours", {"w": arrays(frames)}, elsewhere=0), {})
        self.assertEqual(self.frames_of(self.look("colours", {"w": arrays(frames)}, elsewhere=6)["w"]), [3, 6])

    def test_more_colours_than_the_most_is_marked_on_that_frame(self) -> None:
        frames = arrays(walk())
        for index in range(12):
            frames[2][index + 3, 20] = (index * 20 + 3, 50, 90, 255)
        marks = self.look("colours", {"w": frames}, most_colours=8)["w"]
        self.assertIn(2, self.frames_of(marks))
        self.assertTrue(any("has 16 colours, more than the 8" in mark["text"] for mark in marks))

    def test_what_is_not_pixel_art_is_skipped_with_no_marks(self) -> None:
        frames = arrays(walk())
        for index in range(70):
            frames[3][index // 24 + 13, index % 24] = (index * 3 + 1, 7, 9, 255)
        self.assertEqual(self.look("colours", {"w": frames}), {})
        self.assertIn("w", self.skipped)
        self.assertNotEqual(self.look("colours", {"w": frames}, pixel_art_up_to=100, most_colours=30), {})

    def test_colours_outside_the_palette_of_the_style_are_marked_in_every_frame_that_has_them(self) -> None:
        palette = [list(colour) for colour in (HEAD, BODY, SWORD)]  # the blue legs are not in it
        marks = self.look("colours", {"w": arrays(walk())}, palette=palette)["w"]
        self.assertEqual(self.frames_of(marks), list(range(8)))
        self.assertIn("not in the palette of the style (#283cc8)", marks[0]["text"])
        whole = [list(colour) for colour in (HEAD, BODY, SWORD, LEGS)]
        self.assertEqual(self.look("colours", {"w": arrays(walk())}, palette=whole), {})
        near = [[c + 3 for c in colour] for colour in (HEAD, BODY, SWORD, LEGS)]
        self.assertEqual(self.look("colours", {"w": arrays(walk())}, palette=near), {})  # within the 4 of the distance
        self.assertNotEqual(self.look("colours", {"w": arrays(walk())}, palette=near, palette_distance=2), {})


class StrayPixels(Case):
    def test_a_pixel_apart_from_the_figure_is_marked_with_its_place(self) -> None:
        frames = walk()
        frames[5][(22, 1)] = OTHER
        marks = self.look("stray-pixels", {"w": arrays(frames)})["w"]
        self.assertEqual(self.frames_of(marks), [5])
        self.assertIn("1 stray pixel apart", marks[0]["text"])
        self.assertIn("(22, 1)", marks[0]["text"])

    def test_a_pixel_that_touches_the_figure_by_a_corner_is_part_of_it(self) -> None:
        frames = walk()
        frames[5][(2 + 5 + 6, 3 + 6)] = SWORD  # diagonal to the last pixel of the sword (x 12, row 8)
        self.assertEqual(self.look("stray-pixels", {"w": arrays(frames)}), {})

    def test_a_piece_larger_than_the_size_is_a_part_not_a_stray(self) -> None:
        frames = walk()
        for point in ((20, 1), (21, 1), (22, 1)):
            frames[5][point] = OTHER
        self.assertEqual(self.look("stray-pixels", {"w": arrays(frames)}), {})
        self.assertEqual(self.frames_of(self.look("stray-pixels", {"w": arrays(frames)}, size=3)["w"]), [5])

    def test_a_pixel_that_is_in_every_frame_is_a_detail_and_not_a_stray(self) -> None:
        frames = walk()
        for frame in frames:
            frame[(22, 1)] = OTHER
        self.assertEqual(self.look("stray-pixels", {"w": arrays(frames)}), {})

    def test_two_strays_in_a_frame_are_one_mark_that_counts_them(self) -> None:
        frames = walk()
        frames[2][(22, 1)] = OTHER
        frames[2][(22, 14)] = OTHER
        marks = self.look("stray-pixels", {"w": arrays(frames)})["w"]
        self.assertEqual(len(marks), 1)
        self.assertIn("2 stray pixels", marks[0]["text"])

    def test_a_figure_that_is_itself_tiny_is_left_alone(self) -> None:
        dot = {(5, 5): BODY, (6, 5): BODY}
        self.assertEqual(self.look("stray-pixels", {"w": arrays([dot, dot, dot])}), {})


class Mirror(Case):
    def pair(self) -> "tuple[list[np.ndarray], list[np.ndarray]]":
        right = arrays(walk())
        return right, [frame[:, ::-1].copy() for frame in right]

    def test_the_frame_that_is_not_the_mirror_is_marked_on_the_second_animation_only(self) -> None:
        right, left = self.pair()
        left[2] = draw(figure(10, step=2))[:, ::-1].copy()  # a figure that is not where the mirror would have it
        marks = self.look("mirror", {"right": right, "left": left}, pairs=[["right", "left"]])
        self.assertEqual(list(marks), ["left"])
        self.assertEqual(self.frames_of(marks["left"]), [2])
        self.assertIn("not the mirror of frame 2 of right", marks["left"][0]["text"])

    def test_a_small_difference_is_within_the_tolerance_and_a_larger_one_is_not(self) -> None:
        right, left = self.pair()
        left[4][6, left[4].shape[1] - 1 - 7] = (*OTHER, 255)  # one pixel of the body
        self.assertEqual(self.look("mirror", {"right": right, "left": left}, pairs=[["right", "left"]]), {})
        self.assertEqual(self.frames_of(self.look("mirror", {"right": right, "left": left}, pairs=[["right", "left"]], tolerance=0.0)["left"]), [4])

    def test_a_colour_that_differs_is_a_difference(self) -> None:
        right, left = self.pair()
        left[1][left[1][..., 3] > 0, :3] = OTHER
        self.assertEqual(self.frames_of(self.look("mirror", {"right": right, "left": left}, pairs=[["right", "left"]])["left"]), [1])

    def test_animations_with_other_numbers_of_frames_are_told_with_no_frame(self) -> None:
        right, left = self.pair()
        marks = self.look("mirror", {"right": right, "left": left[:6]}, pairs=[["right", "left"]])["left"]
        self.assertEqual(self.frames_of(marks), [None])
        self.assertIn("6 frames", marks[0]["text"])
        self.assertIn("has 8", marks[0]["text"])

    def test_pairs_are_found_by_subject_too_and_what_is_not_there_is_left_alone(self) -> None:
        right, left = self.pair()
        left[0] = draw(figure(9))
        job = {
            "animations": {
                "a-1": {"subject": "knight-right", "frames": write(self.root, "a-1", right), "palette": None},
                "a-2": {"subject": "knight-left", "frames": write(self.root, "a-2", left), "palette": None},
            },
            "requests": [{"rule": "r-1", "check": "mirror", "with": {"pairs": [["knight-right", "knight-left"], ["ghost", "a-1"]]}, "items": ["a-1", "a-2"]}],
        }
        result = framechecks.run(job)["results"][0]
        self.assertNotIn("problem", result)
        self.assertEqual({name: self.frames_of(marks) for name, marks in result["items"].items()}, {"a-2": [0]})


class Ground(Case):
    def test_a_pixel_below_the_row_marks_its_frame_with_the_count_and_the_lowest_row(self) -> None:
        frames = walk()
        frames[6][(3, 14)] = OTHER
        frames[6][(3, 15)] = OTHER
        marks = self.look("ground", {"w": arrays(frames)}, row=FLOOR)["w"]
        self.assertEqual(self.frames_of(marks), [6])
        self.assertEqual(marks[0]["text"], "frame 6 has 2 silhouette pixels below the ground (row 12), down to row 15")

    def test_the_row_itself_is_the_ground_and_a_row_outside_the_picture_marks_nothing(self) -> None:
        self.assertEqual(self.look("ground", {"w": arrays(walk())}, row=FLOOR), {})
        self.assertEqual(self.frames_of(self.look("ground", {"w": arrays(walk())}, row=FLOOR - 1)["w"]), list(range(8)))
        self.assertEqual(self.look("ground", {"w": arrays(walk())}, row=HEIGHT + 5), {})


class Job(Case):
    def test_at_most_twenty_marks_for_an_animation_and_one_more_that_says_how_many_are_left(self) -> None:
        marks = self.look("ground", {"w": arrays([figure(5)] * 30)}, row=0)["w"]
        self.assertEqual(len(marks), framechecks.MOST_MARKS + 1)
        self.assertEqual(marks[-1], {"text": "and 10 more marks that are not told here"})
        self.assertEqual(self.frames_of(marks[:-1]), list(range(20)))

    def test_a_request_that_cannot_be_run_says_why_and_the_others_are_run(self) -> None:
        folder = write(self.root, "w", arrays(walk()))
        job = {
            "animations": {"w": {"subject": "w", "frames": folder, "palette": None}},
            "requests": [
                {"rule": "r-1", "check": "shimmer", "with": {}, "items": ["w"]},
                {"rule": "r-2", "check": "ground", "with": {}, "items": ["w"]},
                {"rule": "r-3", "check": "stray-pixels", "with": {"colour": 1}, "items": ["w"]},
                {"rule": "r-4", "check": "ground", "with": {"row": 0}, "items": ["w"]},
            ],
        }
        results = {result["rule"]: result for result in framechecks.run(job)["results"]}
        self.assertIn("shimmer", results["r-1"]["problem"])
        self.assertIn("row", results["r-2"]["problem"])
        self.assertIn("colour", results["r-3"]["problem"])
        self.assertNotIn("problem", results["r-4"])
        self.assertTrue(results["r-4"]["items"])

    def test_a_picture_that_cannot_be_read_is_the_problem_of_its_animation_only_and_the_others_keep_their_marks(self) -> None:
        files = write(self.root, "odd", arrays(walk(3)))
        Path(files[1]).write_bytes(b"not a picture")
        job = {"animations": {"odd": {"subject": "odd", "frames": files, "palette": None}, "v": {"subject": "v", "frames": write(self.root, "v", arrays(walk())), "palette": None}}, "requests": [{"rule": "r-1", "check": "ground", "with": {"row": 0}, "items": ["odd", "v"]}]}
        result = framechecks.run(job)["results"][0]
        self.assertNotIn("problem", result)
        self.assertEqual(list(result["problems"]), ["odd"])
        self.assertEqual(list(result["items"]), ["v"])  # the other animation was still looked at, and has its marks
        self.assertEqual(len(result["items"]["v"]), 8)

    def test_every_animation_is_let_go_when_done_with_but_not_the_one_a_mirror_still_needs(self) -> None:
        right = arrays(walk())
        left = [frame[:, ::-1].copy() for frame in right]
        loads = []
        real = framechecks.pictures.load
        with mock.patch.object(framechecks.pictures, "load", side_effect=lambda path: (loads.append(path), real(path))[1]):
            job = {
                "animations": {name: {"subject": name, "frames": write(self.root, name, images), "palette": None} for name, images in (("right", right), ("left", left), ("other", right))},
                "requests": [{"rule": "r-1", "check": "mirror", "with": {"pairs": [["right", "left"]]}, "items": ["right", "left", "other"]}, {"rule": "r-2", "check": "ground", "with": {"row": 99}, "items": ["right", "left", "other"]}],
            }
            result = framechecks.run(job)
        self.assertEqual([each["items"] for each in result["results"]], [{}, {}])
        self.assertEqual(len(loads), 24)  # each of the three read once, though the first was needed again by the mirror: it was kept until then

    def test_a_big_frame_with_thousands_of_specks_is_looked_at_in_a_couple_of_seconds(self) -> None:
        import time

        frame = np.zeros((1024, 1024, 4), np.uint8)
        frame[200:800, 200:800] = (*BODY, 255)
        for y in range(2, 190, 6):
            for x in range(2, 1020, 6):
                frame[y, x] = (*OTHER, 255)
        other = frame.copy()
        other[:190, :1020] = np.roll(other[:190, :1020], 3, axis=1)  # the specks are not at the same place in the other frame
        files = write(self.root, "big", [frame, other])
        job = {"animations": {"big": {"subject": "big", "frames": files, "palette": None}}, "requests": [{"rule": "r-1", "check": "stray-pixels", "with": {}, "items": ["big"]}]}
        began = time.monotonic()
        result = framechecks.run(job)["results"][0]
        self.assertLess(time.monotonic() - began, 3.0)
        self.assertIn("stray pixels", result["items"]["big"][0]["text"])

    def test_the_names_of_the_checks_and_their_parameters_are_the_ones_the_rules_may_use(self) -> None:
        on_frames = {name: entry for name, entry in ownchecks.REGISTRY.items() if entry.looks_at != ownchecks.SOUNDS}  # the checks on sounds are run by audiolab: see test_soundchecks.py
        self.assertEqual(set(framechecks.CHECKS), set(on_frames))
        self.assertEqual(set(framechecks.DEFAULTS), set(on_frames))
        for name, entry in on_frames.items():
            self.assertEqual(set(entry.params), set(framechecks.DEFAULTS[name]), name)
            self.assertTrue(set(entry.required) <= set(entry.params))

    def test_the_answer_of_the_environment_is_the_last_json_line(self) -> None:
        files = write(self.root, "w", arrays(walk(3)))
        path = self.root / "job.json"
        path.write_text(json.dumps({"animations": {"w": {"subject": "w", "frames": files}}, "requests": [{"rule": "r-1", "check": "ground", "with": {"row": 0}, "items": ["w"]}]}), encoding="utf-8")
        code, text = pixel._run([sys.executable, "-m", "pixelart", "check", str(path)], 120, cwd=pixel.PLUGIN)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(pixel._last_json(text)["results"][0]["items"]["w"]), 3)


class Whole(unittest.TestCase):
    """A round of two animations, the rules of the project, this Python as the environment: what the rules say, in checks.json."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project, self.home = self.root / "game", self.root / "home"
        right = walk()
        planted = walk()
        planted[4] = figure(14, step=4)  # jumps
        for point in ((5, 6), (5, 7)):
            planted[3][point] = OTHER  # a colour that only frame 3 has
        planted[6][(22, 1)] = BODY  # a stray pixel (of a colour that other frames have, so that it is only a stray)
        planted[6][(3, 14)] = BODY
        art = self.project / "art"
        mirrored = arrays(right)
        left = [frame[:, ::-1].copy() for frame in mirrored]
        left[2] = draw(figure(11, step=2))[:, ::-1].copy()
        sources = []
        for name, images in (("knight-walk", arrays(right)), ("knight-run", arrays(planted)), ("knight-right", mirrored), ("knight-left", left)):
            sources.append({"id": name, "subject": name, "frames": [{"file": f"{name}/{index:02d}.png", "ms": 80} for index in range(len(images))], "family": "knights", "style": "tiny"})
            write(art, name, images)
        formats.write(art / "sources.json", "sources", {"items": sources})
        formats.write(self.project / "keepcool" / "styles" / "tiny.json", "style", {"prompt": "tiny", "palette": [list_hex(colour) for colour in (HEAD, BODY, LEGS, SWORD, OTHER)]})
        self.folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="knights")
        self.round = rounds.read(self.folder)["round"]
        pixel.use(self.home, sys.executable)

    def run_checks(self) -> "tuple[dict, int]":
        """The outcome, and how many times the environment was called for the checks."""
        calls = []
        real = pixel._run

        def counting(arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
            calls.append(arguments)
            return real(arguments, timeout, cwd)

        with mock.patch.object(pixel, "_run", side_effect=counting):
            outcome = checks.run(self.project, self.round, lambda command: True, self.home)
        return outcome, len([call for call in calls if "check" in call])

    def test_the_defaults_mark_the_planted_defects_on_their_frames_and_leave_the_clean_animation_alone(self) -> None:
        outcome, calls = self.run_checks()
        self.assertEqual(calls, 1)  # one call for the round: not one for each rule, animation or frame
        found = {entry["command"]: entry for entry in outcome["checks"]}
        self.assertEqual({entry["state"] for entry in outcome["checks"]}, {"done"})
        jump = found["keepcool:silhouette-jump"]["items"]
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in jump.items()}, {"knight-run": [4], "knight-left": [2]})  # the figure of the mirror that is not where it should be is a jump too
        colours = found["keepcool:colours"]["items"]
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in colours.items()}, {"knight-run": [3]})
        stray = found["keepcool:stray-pixels"]["items"]
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in stray.items()}, {"knight-run": [6]})
        self.assertEqual(formats.read(self.folder / "checks.json", "checks")["checks"], outcome["checks"])
        shown = checks.for_page(self.project, self.round)
        self.assertEqual(sorted(shown), ["knight-left", "knight-run"])  # the clean animation has no mark; the mirrored figure that is not where it should be is a jump
        self.assertEqual(len(shown["knight-run"]), 3)

    def test_the_rules_that_declare_pairs_or_the_row_turn_the_other_checks_on(self) -> None:
        pairs = rules.add(self.project, text="Left is the mirror of right.", scope={"level": "family", "name": "knights"}, acts={"as": "check", "keepcool": "mirror", "with": {"pairs": [["knight-right", "knight-left"]]}}, defect="mirror", origin="note", state="active")["id"]
        ground = rules.add(self.project, text="Feet on the ground.", scope={"level": "project"}, acts={"as": "check", "keepcool": "ground", "with": {"row": FLOOR}}, defect="ground", origin="note", state="active")["id"]
        outcome, calls = self.run_checks()
        self.assertEqual(calls, 1)
        by_rule = {entry["rule"]: entry for entry in outcome["checks"]}
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in by_rule[pairs]["items"].items()}, {"knight-left": [2]})
        self.assertEqual({name: [mark["frame"] for mark in marks] for name, marks in by_rule[ground]["items"].items()}, {"knight-run": [6]})

    def test_a_project_that_switched_one_off_and_one_that_changed_its_parameters_are_held_to_that(self) -> None:
        stray, jump = rules.accept_starter(self.project, ["frames-stray-pixels", "frames-silhouette-jump"])
        rules.decide(self.project, stray["id"], "retired")
        rules.decide(self.project, jump["id"], "retired")
        outcome, _ = self.run_checks()
        self.assertEqual(sorted(entry["command"] for entry in outcome["checks"]), ["keepcool:colours"])
        looser = rules.add(self.project, text="Jumps, loosely.", scope={"level": "project"}, acts={"as": "check", "keepcool": "silhouette-jump", "with": {"shift": 5, "overlap": 0}}, defect="jump", origin="note", state="active")["id"]
        outcome, _ = self.run_checks()
        self.assertEqual([entry["items"] for entry in outcome["checks"] if entry["rule"] == looser], [{}])  # with its own, looser parameters, nothing is a jump

    def test_a_clean_round_is_all_done_and_no_marks(self) -> None:
        # a round with only the clean animation
        art = self.project / "clean"
        write(art, "knight-walk", arrays(walk()))
        formats.write(art / "sources.json", "sources", {"items": [{"id": "knight-walk", "subject": "knight-walk", "frames": [{"file": f"knight-walk/{index:02d}.png", "ms": 80} for index in range(8)], "family": "knights", "style": "tiny"}]})
        folder = rounds.create(self.project, kind="choose", source={"folder": "clean"}, family="knights")
        outcome = checks.run(self.project, rounds.read(folder)["round"], lambda command: True, self.home)
        self.assertEqual([(entry["state"], entry["items"]) for entry in outcome["checks"]], [("done", {})] * 3)


def list_hex(colour: "tuple[int, int, int]") -> str:
    return "#%02x%02x%02x" % colour


if __name__ == "__main__":
    unittest.main()
