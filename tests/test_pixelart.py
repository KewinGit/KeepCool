"""The pixel art chain itself: pictures drawn here, put through each step and the whole chain, with what is exact checked exactly.

These need Pillow and numpy, so they are skipped where those are not installed (the chain runs in its own environment; see keepcool/pixel.py).
"""

import json
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

try:
    import numpy as np
    from PIL import Image, ImageFilter
except ImportError:  # pragma: no cover
    raise unittest.SkipTest("Pillow and numpy are not installed here")

from keepcool import formats, pixel
from keepcool.pixel import PixelError
from pixelart import catalogue, chain, colour, components, palette, pictures, reduce, subject
from pixelart.errors import ChainError, PictureError, Refused

GROUND = (200, 190, 170)
RED = (210, 40, 40)
PALETTE = np.array([(200, 30, 30), (30, 160, 60), (40, 60, 200), (240, 220, 40), (20, 20, 20)], np.uint8)


def opaque(rgb: "tuple[int, int, int]", height: int, width: int) -> np.ndarray:
    picture = np.zeros((height, width, 4), np.uint8)
    picture[...] = (*rgb, 255)
    return picture


def ball(size: int = 96, radius: float = 28, centre: "tuple[float, float] | None" = None, ground=GROUND, fill=RED, soft: bool = False) -> np.ndarray:
    """A ball on a plain ground. soft: the edge is drawn with 8 by 8 samples per pixel, so that it blends the two."""
    cy, cx = centre or (size / 2, size / 2)
    share = np.zeros((size, size))
    steps = 8 if soft else 1
    for sy in range(steps):
        for sx in range(steps):
            y, x = np.mgrid[0:size, 0:size] + ((sy + 0.5) / steps if soft else 0.5)
            share += np.hypot(y - cy, x - cx) <= radius
    share /= steps * steps
    picture = np.zeros((size, size, 4), np.uint8)
    picture[..., :3] = np.rint(np.array(ground) * (1 - share[..., None]) + np.array(fill) * share[..., None]).astype(np.uint8)
    picture[..., 3] = 255
    return picture


def sprite(seed: int = 1, height: int = 20, width: int = 24, clear_border: bool = False) -> np.ndarray:
    """Cells of five colours, drawn at random; with clear_border, a band of clear cells round them."""
    picture = np.zeros((height, width, 4), np.uint8)
    picture[..., :3] = PALETTE[np.random.default_rng(seed).integers(0, len(PALETTE), (height, width))]
    picture[..., 3] = 255
    if clear_border:
        picture[:3], picture[:, :2], picture[-2:], picture[:, -4:] = 0, 0, 0, 0
    return picture


def scaled(small: np.ndarray, times: int) -> np.ndarray:
    return np.repeat(np.repeat(small, times, axis=0), times, axis=1)


def run(frames: "list[np.ndarray] | np.ndarray", only: "list[str] | None" = None, method: "str | None" = None, **settings: object) -> "tuple[list[np.ndarray], dict, list[str]]":
    frames = [frames] if isinstance(frames, np.ndarray) else frames
    return chain.run_picture(frames, settings, only, method)


def used_colours(frame: np.ndarray) -> "set[tuple[int, int, int]]":
    return {tuple(int(v) for v in rgb) for rgb in frame[..., :3][frame[..., 3] > 0]}


def box_of(frame: np.ndarray) -> "list[int]":
    ys, xs = np.nonzero(frame[..., 3] > 0)
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def bomb(folder: Path, width: int, height: int) -> Path:
    """A PNG whose header says a size and whose data is nothing: what a decompression bomb looks like."""

    def piece(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path = folder / "bomb.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + piece(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + piece(b"IDAT", zlib.compress(b"")) + piece(b"IEND", b""))
    return path


class Colours(unittest.TestCase):
    def test_a_colour_goes_to_oklab_and_back_unchanged(self) -> None:
        rgb = np.random.default_rng(0).integers(0, 256, (500, 3)).astype(np.uint8)
        self.assertTrue(np.array_equal(colour.from_lab(colour.to_lab(rgb)), rgb))

    def test_white_is_one_and_black_is_nought(self) -> None:
        lab = colour.to_lab(np.array([[255, 255, 255], [0, 0, 0]], np.uint8))
        self.assertAlmostEqual(lab[0, 0], 1.0, places=3)
        self.assertAlmostEqual(lab[1, 0], 0.0, places=6)
        self.assertLess(abs(lab[0, 1]) + abs(lab[0, 2]), 1e-3)

    def test_two_greens_are_nearer_to_each_other_than_to_a_red(self) -> None:
        lab = colour.to_lab(np.array([[20, 160, 60], [30, 170, 70], [200, 30, 30]], np.uint8))
        self.assertLess(colour.distance(lab[0], lab[1]), 0.5 * colour.distance(lab[0], lab[2]))

    def test_the_linear_light_of_a_middle_grey(self) -> None:
        self.assertEqual(int(colour.to_bytes(np.array(0.5))), 188)

    def test_colours_are_written_as_hex_and_a_wrong_one_is_said(self) -> None:
        self.assertEqual(colour.parse_hex("#c0392b"), (192, 57, 43))
        self.assertEqual(colour.parse_hex("#fa0"), (255, 170, 0))
        self.assertEqual(colour.hex_of((192, 57, 43)), "#c0392b")
        for bad in ("red", "#12345", "c0392b", 5, None):
            with self.assertRaises(ChainError):
                colour.parse_hex(bad)

    def test_the_nearest_colour_and_a_tie_going_to_the_first(self) -> None:
        palette_lab = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.5, 0, 0]])
        number, gap = colour.nearest(np.array([[0.9, 0, 0], [0.5, 0, 0], [0.25, 0, 0]]), palette_lab)
        self.assertEqual(number.tolist(), [1, 2, 0])  # 0.25 is as near to 0 as to 0.5: the first
        self.assertAlmostEqual(gap[0], 0.1)

    def test_kmeans_is_always_the_same_and_finds_the_groups(self) -> None:
        points = np.concatenate([np.random.default_rng(1).normal(0, 0.01, (30, 3)), np.random.default_rng(2).normal(1, 0.01, (20, 3))])
        weights = np.ones(50)
        first = colour.kmeans(points, weights, 2)
        again = colour.kmeans(points.copy(), weights.copy(), 2)
        self.assertTrue(np.array_equal(first[0], again[0]) and np.array_equal(first[1], again[1]))
        self.assertEqual(sorted(np.bincount(first[0]).tolist()), [20, 30])
        self.assertEqual(len(colour.kmeans(points[:3], weights[:3], 9)[1]), 3)  # not more groups than points


class Pieces(unittest.TestCase):
    def test_pieces_by_the_sides_and_by_the_corners(self) -> None:
        mask = np.zeros((5, 5), bool)
        mask[0, 0] = mask[1, 1] = True  # touch by a corner
        mask[3:5, 3:5] = True
        self.assertEqual(components.components(mask)[1], 3)
        self.assertEqual(components.components(mask, eight=True)[1], 2)

    def test_a_ring_is_one_piece_and_the_labels_are_by_where_they_start(self) -> None:
        mask = np.zeros((9, 9), bool)
        mask[1:8, 1:8] = True
        mask[3:6, 3:6] = False
        mask[0, 8] = True
        labels, count = components.components(mask)
        self.assertEqual(count, 2)
        self.assertEqual(labels[0, 8], 1)  # the first row has it
        self.assertEqual(labels[1, 1], 2)
        self.assertEqual(int((labels == 2).sum()), 49 - 9)

    def test_a_piece_that_only_joins_below_is_joined(self) -> None:
        mask = np.array([[1, 0, 1], [1, 1, 1]], bool)  # a U
        self.assertEqual(components.components(mask)[1], 1)

    def test_nothing_is_no_pieces_and_it_works_on_the_edges(self) -> None:
        self.assertEqual(components.components(np.zeros((3, 4), bool))[1], 0)
        self.assertEqual(components.components(np.ones((1, 1), bool))[1], 1)

    def test_moved_and_grown_and_the_sums_of_a_square(self) -> None:
        mask = np.zeros((5, 5), bool)
        mask[2, 2] = True
        self.assertEqual(int(components.grown(mask, 1).sum()), 5)
        self.assertEqual(int(components.grown(mask, 1, eight=True).sum()), 9)
        self.assertEqual(int(components.grown(mask, 2).sum()), 13)
        self.assertTrue(components.moved(mask, 1, 0, False)[1, 2])
        sums = components.box_sums(np.ones((4, 4)), 1)
        self.assertEqual((sums[0, 0], sums[1, 1], sums[3, 3]), (4, 9, 4))


class Safety(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)

    def png_claiming(self, width: int, height: int) -> Path:
        return bomb(self.root, width, height)

    def test_a_picture_that_claims_too_many_pixels_is_refused_before_anything_is_decoded(self) -> None:
        for size in ((60000, 60000), (30000, 2), (5000, 5000)):
            with self.subTest(size=size), self.assertRaises(PictureError) as caught:
                pictures.load(self.png_claiming(*size))
            self.assertRegex(str(caught.exception), "too large|too many|more than")

    def test_a_limit_that_is_lowered_is_kept(self) -> None:
        pictures.save(self.root / "a.png", opaque(RED, 40, 40))
        with mock.patch.object(pictures, "MAX_PIXELS", 1000):
            with self.assertRaises(PictureError):
                pictures.load(self.root / "a.png")
        with mock.patch.object(pictures, "MAX_BYTES", 10):
            with self.assertRaises(PictureError) as caught:
                pictures.load(self.root / "a.png")
        self.assertIn("larger than", str(caught.exception))

    def test_what_is_not_a_picture_or_is_the_wrong_kind_is_said(self) -> None:
        (self.root / "t.png").write_bytes(b"not a picture")
        with self.assertRaises(PictureError) as caught:
            pictures.load(self.root / "t.png")
        self.assertIn("not a PNG, JPEG or WebP", str(caught.exception))
        Image.new("P", (4, 4)).save(self.root / "a.gif")
        with self.assertRaises(PictureError):
            pictures.load(self.root / "a.gif")
        with self.assertRaises(PictureError):
            pictures.load(self.root / "missing.png")

    def test_a_picture_that_is_cut_short_is_an_error_in_words(self) -> None:
        pictures.save(self.root / "a.png", sprite())
        data = (self.root / "a.png").read_bytes()
        (self.root / "cut.png").write_bytes(data[: len(data) // 2])
        with self.assertRaises(PictureError) as caught:
            pictures.load(self.root / "cut.png")
        self.assertIn("cut.png", str(caught.exception))

    def test_frames_of_an_animation_must_be_the_same_size_and_not_too_many(self) -> None:
        with self.assertRaises(PictureError):
            pictures.check_set([(4, 4), (4, 5)], "walk")
        with self.assertRaises(PictureError):
            pictures.check_set([(1, 1)] * (pictures.MAX_FRAMES + 1), "walk")
        with mock.patch.object(pictures, "MAX_TOTAL_PIXELS", 10), self.assertRaises(PictureError):
            pictures.check_set([(4, 4), (4, 4)], "walk")
        pictures.check_set([(4000, 1000)] * 6, "walk")  # 24 million pixels together: what is held at once, with copies, is some gigabytes
        with self.assertRaises(PictureError):
            pictures.check_set([(4000, 1000)] * 7, "walk")
        pictures.check_set([(4, 4)] * 3, "walk")

    def test_jpeg_and_webp_and_grey_pictures_are_read_as_rgba_and_what_is_hidden_does_not_count(self) -> None:
        Image.new("RGB", (8, 8), RED).save(self.root / "a.jpg", quality=95)
        Image.new("RGB", (8, 8), RED).save(self.root / "a.webp", lossless=True)
        Image.new("L", (8, 8), 77).save(self.root / "g.png")
        Image.fromarray(np.full((8, 8), 40000, np.uint16)).save(self.root / "g16.png")
        for name in ("a.jpg", "a.webp"):
            picture = pictures.load(self.root / name)
            self.assertEqual((picture.shape, int(picture[..., 3].min())), ((8, 8, 4), 255))
            self.assertLess(int(np.abs(picture[..., :3].astype(int) - RED).max()), 6)
        self.assertEqual(pictures.load(self.root / "g.png")[0, 0].tolist(), [77, 77, 77, 255])
        self.assertEqual(pictures.load(self.root / "g16.png")[0, 0].tolist(), [156, 156, 156, 255])  # 40000 of 65535
        hidden = np.zeros((4, 4, 4), np.uint8)
        hidden[..., :3] = 99  # a colour under a clear pixel
        Image.fromarray(hidden).save(self.root / "h.png")
        self.assertEqual(int(pictures.load(self.root / "h.png").max()), 0)

    def test_the_same_pixels_are_always_the_same_bytes(self) -> None:
        pictures.save(self.root / "1.png", sprite())
        pictures.save(self.root / "2.png", sprite())
        self.assertEqual((self.root / "1.png").read_bytes(), (self.root / "2.png").read_bytes())


class Ground(unittest.TestCase):
    def test_a_ball_on_a_plain_ground_keeps_the_ball_and_loses_the_ground_exactly(self) -> None:
        picture = ball()
        (made,), numbers, warnings = run(picture, steps={"background": {}})
        inside = np.hypot(*(np.mgrid[0:96, 0:96] + 0.5 - 48)) <= 28
        self.assertTrue(np.array_equal(made[..., 3] > 0, inside))
        self.assertTrue(np.array_equal(made[inside], picture[inside]))
        self.assertEqual(int(made[~inside].max()), 0)
        self.assertEqual(numbers["background"]["ground"], [colour.hex_of(GROUND)])
        self.assertAlmostEqual(numbers["background"]["removed"], 1 - inside.mean(), places=4)
        self.assertEqual(warnings, [])

    def test_a_noisy_ground_goes_all_the_same(self) -> None:
        picture = ball()
        noise = np.random.default_rng(5).normal(0, 3, picture[..., :3].shape)
        noisy = picture.copy()
        noisy[..., :3] = np.clip(picture[..., :3] + noise, 0, 255).astype(np.uint8)
        (made,), numbers, _ = run(noisy, steps={"background": {}})
        yy, xx = np.mgrid[0:96, 0:96] + 0.5
        distance = np.hypot(yy - 48, xx - 48)
        self.assertEqual(int((made[distance > 30, 3] > 0).sum()), 0)
        self.assertEqual(int((made[distance < 26, 3] < 255).sum()), 0)
        self.assertGreater(numbers["background"]["coverage"], 0.99)

    def test_the_edge_that_blends_the_ball_and_the_ground_leaves_no_halo(self) -> None:
        picture = ball(soft=True, ground=(240, 240, 235), fill=(30, 30, 160))
        blended = int(((picture[..., :3] != (240, 240, 235)).any(axis=2) & (picture[..., :3] != (30, 30, 160)).any(axis=2)).sum())
        self.assertGreater(blended, 60)
        (made,), numbers, _ = run(picture, steps={"background": {}})
        partial = (made[..., 3] > 0) & (made[..., 3] < 255)
        self.assertGreater(int(partial.sum()), 30)
        gap = colour.distance(colour.to_lab(made[..., :3][partial]), colour.to_lab(np.array([30, 30, 160], np.uint8)))
        self.assertLess(float(gap.max()), 0.04)  # every blended pixel has the colour of the ball, not a mix with the pale ground
        area = np.pi * 28**2
        self.assertAlmostEqual(float(made[..., 3].sum()) / 255, area, delta=0.03 * area)
        self.assertGreater(numbers["background"]["soft_pixels"], 30)

    def test_the_same_edge_made_small_has_no_pale_rim(self) -> None:
        picture = ball(soft=True, ground=(250, 250, 250), fill=(20, 20, 20), size=128, radius=50)
        for method in ("average", "dominant"):
            (made,), _, _ = run(picture, size={"height": 16}, steps={"background": {}, "reduce": {"method": method}, "clean": {}})
            self.assertLess(int(made[made[..., 3] > 0][:, :3].max()), 60, method)

    def test_ground_that_is_inside_the_subject_stays_unless_asked(self) -> None:
        picture = ball(size=120, radius=40)
        yy, xx = np.mgrid[0:120, 0:120] + 0.5
        picture[np.hypot(yy - 60, xx - 60) < 15, :3] = GROUND  # a hole in the middle
        (kept,), _, _ = run(picture, steps={"background": {}})
        self.assertEqual(int(kept[60, 60, 3]), 255)
        (cut,), numbers, _ = run(picture, steps={"background": {"holes": True}})
        self.assertEqual(int(cut[60, 60, 3]), 0)
        self.assertEqual(numbers["background"]["holes"], 1)

    def test_a_picture_that_has_transparency_is_left_alone(self) -> None:
        picture = ball()
        picture[:10, :10] = 0
        (made,), numbers, warnings = run(picture, steps={"background": {}})
        self.assertTrue(np.array_equal(made, picture))
        self.assertIn("transparency", numbers["background"]["skipped"])
        self.assertEqual(warnings, [])

    def test_a_border_that_is_not_uniform_is_said_and_the_picture_is_left_as_it_is(self) -> None:
        picture = ball()
        picture[:, :48, :3] = (30, 90, 160)  # two grounds, one half each
        (made,), numbers, warnings = run(picture, steps={"background": {}})
        self.assertTrue(np.array_equal(made, picture))
        self.assertEqual(len(warnings), 1)
        self.assertIn("not uniform", warnings[0])
        self.assertIn("left as it is", warnings[0])
        self.assertLess(numbers["background"]["coverage"], 0.9)
        (two,), numbers, warnings = run(picture, steps={"background": {"max_colours": 2}})
        self.assertEqual((warnings, int(two[0, 0, 3]), int(two[0, 95, 3]), int(two[48, 48, 3])), ([], 0, 0, 255))
        self.assertEqual(len(numbers["background"]["ground"]), 2)

    def test_the_colours_of_the_ground_can_be_given(self) -> None:
        picture = ball()
        picture[:, :48, :3] = (30, 90, 160)
        (made,), numbers, _ = run(picture, steps={"background": {"colours": ["#1e5aa0", "#c8beaa"]}})
        self.assertEqual((int(made[0, 0, 3]), int(made[0, 95, 3])), (0, 0))
        self.assertEqual(len(numbers["background"]["ground"]), 2)

    def test_a_subject_that_touches_the_border_is_not_taken_for_ground(self) -> None:
        picture = ball(centre=(40, 5), radius=25)  # a ball that goes out of the picture
        (made,), numbers, _ = run(picture, steps={"background": {"uniform": 0.8}})
        self.assertEqual(int(made[40, 5, 3]), 255)
        self.assertEqual(int(made[90, 90, 3]), 0)

    def test_a_ground_that_covers_everything_cuts_nothing(self) -> None:
        (made,), numbers, warnings = run(opaque(GROUND, 40, 40), steps={"background": {}})
        self.assertEqual(int(made[..., 3].min()), 255)
        self.assertEqual(len(warnings), 1)
        self.assertIn("whole picture", warnings[0])

    def test_a_tolerance_that_is_not_one_is_said(self) -> None:
        with self.assertRaises(ChainError):
            run(ball(), steps={"background": {"tolerance": 0}})

    def test_the_frames_of_an_animation_share_one_decision(self) -> None:
        one, two = ball(centre=(48, 30)), ball(centre=(48, 66))
        two[:, 48:, :3] = (30, 90, 160)  # a second ground that appears in this frame only, on half of the border
        made, numbers, warnings = run([one, two], steps={"background": {"max_colours": 2}})
        self.assertEqual(len(numbers["background"]["ground"]), 2)  # read from both borders together
        self.assertEqual((int(made[0][0, 0, 3]), int(made[1][0, 0, 3]), int(made[1][0, 95, 3])), (0, 0, 0))
        picture = ball(centre=(48, 30))
        picture[0, 0, 3] = 100
        self.assertEqual(run([picture, ball()], steps={"background": {}})[1]["background"]["skipped"], "the picture already has transparency")  # one frame with transparency: all left


class Pieces2(unittest.TestCase):
    def test_many_separate_dots_take_a_time_that_grows_with_their_number_and_show_a_few_boxes(self) -> None:
        picture = np.zeros((300, 300, 4), np.uint8)
        picture[::2, ::2] = (200, 30, 30, 255)  # 22,500 pieces
        seen = []
        real = subject.box_of
        with mock.patch.object(subject, "box_of", lambda labels, number: seen.append(number) or real(labels, number)):
            began = time.monotonic()
            _, numbers, warnings = subject.apply([picture], {}, {})
            took = time.monotonic() - began
        self.assertLess(took, 3, "it took the square of the number of pieces")
        self.assertEqual(numbers["pieces"], 22500)
        self.assertLessEqual(len(seen), subject.MOST_BOXES)
        self.assertLessEqual(len(numbers["boxes"]), subject.MOST_BOXES)
        self.assertIn("22500 separate pieces", warnings[0])
        self.assertIn(f"and {22500 - 4} more", warnings[0])

    def two_balls(self) -> np.ndarray:
        picture = ball(size=120, radius=20, centre=(40, 35))
        yy, xx = np.mgrid[0:120, 0:120] + 0.5
        picture[np.hypot(yy - 85, xx - 85) <= 14, :3] = (30, 160, 60)
        picture[np.hypot(yy - 10, xx - 110) <= 2, :3] = (240, 220, 40)  # a speck
        return picture

    def test_two_large_pieces_are_a_warning_with_their_boxes_and_nothing_is_thrown_away(self) -> None:
        (made,), numbers, warnings = run(self.two_balls(), steps={"background": {}, "subject": {}})
        self.assertEqual((numbers["subject"]["pieces"], numbers["subject"]["specks"]), (2, 1))
        self.assertEqual(sorted(numbers["subject"]["boxes"]), [[15, 20, 55, 60], [71, 71, 99, 99]])
        self.assertEqual(len(warnings), 1)
        self.assertIn("2 separate pieces", warnings[0])
        self.assertIn("[15, 20, 55, 60]", warnings[0])
        self.assertEqual(int(made[85, 85, 3]), 255)
        self.assertEqual(int(made[10, 110, 3]), 255)

    def test_the_largest_alone_when_asked(self) -> None:
        (made,), numbers, warnings = run(self.two_balls(), steps={"background": {}, "subject": {"keep": "largest"}})
        self.assertEqual((int(made[40, 35, 3]), int(made[85, 85, 3]), int(made[10, 110, 3])), (255, 0, 0))
        self.assertIn("largest was kept", warnings[0])

    def test_one_piece_is_no_warning_and_a_speck_is_not_a_piece(self) -> None:
        picture = ball()
        picture[5:7, 5:7, :3] = (0, 0, 0)
        (made,), numbers, warnings = run(picture, steps={"background": {}, "subject": {}})
        self.assertEqual((numbers["subject"]["pieces"], numbers["subject"]["specks"], numbers["subject"]["dust"], warnings), (1, 1, 0, []))
        self.assertEqual(int(made[5, 5, 3]), 255)

    def test_a_grain_of_ground_in_a_corner_is_dust_and_does_not_make_the_subject_smaller(self) -> None:
        picture = ball(size=200, radius=60)
        clean = run(picture, steps={"background": {}, "subject": {}, "reduce": {"method": "dominant"}}, size={"height": 32})[0][0]
        picture[199, 0:2, :3] = (0, 0, 0)  # two pixels, less than 0.0005 of the 11300 of the ball
        made, numbers, warnings = run(picture, steps={"background": {}, "subject": {}})
        self.assertEqual((numbers["subject"]["pieces"], numbers["subject"]["specks"], numbers["subject"]["dust"], warnings), (1, 0, 1, []))
        self.assertEqual(int(made[0][199, 0, 3]), 0)
        (small,), numbers, _ = run(picture, steps={"background": {}, "subject": {}, "reduce": {"method": "dominant"}}, size={"height": 32})
        self.assertEqual(numbers["reduce"]["subject_box"], [40, 40, 160, 160])
        np.testing.assert_array_equal(small, clean)
        (kept,), numbers, _ = run(picture, steps={"background": {}, "subject": {"dust": 0}})
        self.assertEqual((numbers["subject"]["specks"], numbers["subject"]["dust"], int(kept[199, 0, 3])), (1, 0, 255))

    def test_what_is_large_is_a_share_of_the_largest(self) -> None:
        (_,), numbers, _ = run(self.two_balls(), steps={"background": {}, "subject": {"share": 0.5}})
        self.assertEqual(numbers["subject"]["pieces"], 1)
        with self.assertRaises(ChainError):
            run(self.two_balls(), steps={"subject": {"keep": "some"}})

    def test_in_an_animation_the_frames_with_several_pieces_are_named(self) -> None:
        made, numbers, warnings = run([ball(size=120), self.two_balls(), ball(size=120)], steps={"background": {}, "subject": {}})
        self.assertEqual(numbers["subject"]["pieces"], [1, 2, 1])
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("frame 2: "))


class Fitting(unittest.TestCase):
    def tall(self) -> np.ndarray:
        picture = np.zeros((200, 200, 4), np.uint8)
        picture[40:160, 80:120] = (*RED, 255)  # 40 wide, 120 high
        return picture

    def test_with_only_a_height_the_width_follows_the_subject(self) -> None:
        (made,), numbers, _ = run(self.tall(), size={"height": 12}, steps={"reduce": {}})
        self.assertEqual(made.shape, (12, 4, 4))
        self.assertEqual(numbers["reduce"]["to"], [4, 12])
        self.assertEqual(numbers["reduce"]["subject_box"], [80, 40, 120, 160])
        self.assertEqual(int((made[..., 3] > 0).sum()), 48)
        (wide,), _, _ = run(self.tall(), size={"width": 8}, steps={"reduce": {}})
        self.assertEqual(wide.shape, (24, 8, 4))

    def test_with_both_the_subject_is_fitted_keeps_its_shape_and_stands_on_the_ground_line(self) -> None:
        (made,), numbers, _ = run(self.tall(), size={"width": 32, "height": 32}, margin=2, steps={"reduce": {}})
        self.assertEqual(made.shape, (32, 32, 4))
        self.assertEqual(box_of(made), [11, 2, 20, 30])  # 9 by 28: as wide as a third of the height, in the room of 28, centred, on the bottom margin
        self.assertAlmostEqual(numbers["reduce"]["scale"], 28 / 120, places=3)
        (centred,), _, _ = run(self.tall(), size={"width": 32, "height": 40}, margin={"top": 1, "bottom": 1, "left": 0, "right": 0}, anchor="center", steps={"reduce": {}})
        self.assertEqual(box_of(centred)[1] + box_of(centred)[3], 40)
        (top,), _, _ = run(self.tall(), size={"width": 32, "height": 40}, anchor="top", steps={"reduce": {}})
        self.assertEqual(box_of(top)[1], 0)

    def test_the_numbers_say_where_the_subject_was_cut_and_where_it_stands_on_the_canvas(self) -> None:
        picture = np.zeros((60, 80, 4), np.uint8)
        picture[10:50, 20:60] = (200, 30, 30, 255)
        (made,), numbers, _ = run(picture, steps={"reduce": {"method": "average"}}, size={"height": 12}, margin=1, anchor="bottom")
        said = numbers["reduce"]
        self.assertEqual((said["subject_box"], said["subject_box_in"], said["drawn"], said["to"], said["placed_at"]), ([20, 10, 60, 50], "large", [10, 10], [12, 12], [1, 1]))
        self.assertEqual(box_of(made), [1, 1, 11, 11])

    def test_the_grid_says_its_box_in_the_small_picture_and_where_that_stands_on_the_canvas(self) -> None:
        small = sprite(1, clear_border=True)
        (made,), numbers, _ = run(scaled(small, 13), steps={"reduce": {"method": "grid"}}, margin={"left": 2, "top": 1, "right": 3, "bottom": 1}, anchor="bottom")
        said = numbers["reduce"]
        ys, xs = np.nonzero(small[..., 3])
        self.assertEqual((said["subject_box_in"], said["subject_box"], said["drawn"], said["placed_at"]), ("small", [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1], [made.shape[1] - 5, made.shape[0] - 2], [2, 1]))

    def test_the_margin_is_kept_on_each_side(self) -> None:
        (made,), _, _ = run(self.tall(), size={"height": 20}, margin={"left": 3, "right": 1, "top": 2, "bottom": 4}, steps={"reduce": {}})
        self.assertEqual((made.shape[0], box_of(made)[1], made.shape[0] - box_of(made)[3], box_of(made)[0]), (20, 2, 4, 3))

    def test_a_size_that_cannot_hold_the_margins_or_is_missing_is_said(self) -> None:
        with self.assertRaises(ChainError) as caught:
            run(self.tall(), size={"height": 4}, margin=3, steps={"reduce": {}})
        self.assertIn("margins", str(caught.exception))
        with self.assertRaises(ChainError) as caught:
            run(self.tall(), steps={"reduce": {}})
        self.assertIn("size", str(caught.exception))
        with self.assertRaises(ChainError) as caught:
            run(self.tall(), size={"height": 5000}, steps={"reduce": {}})
        self.assertIn("not small", str(caught.exception))
        with self.assertRaises(ChainError) as caught:
            run(np.zeros((8, 8, 4), np.uint8), size={"height": 4}, steps={"reduce": {}})
        self.assertIn("nothing is left", str(caught.exception))

    def test_a_method_that_does_not_exist_is_said_with_the_ones_that_do(self) -> None:
        with self.assertRaises(ChainError) as caught:
            run(self.tall(), size={"height": 8}, steps={"reduce": {"method": "magic"}})
        self.assertIn("average, dominant, grid", str(caught.exception))

    def test_an_animation_has_one_box_and_one_scale(self) -> None:
        small, large = np.zeros((100, 100, 4), np.uint8), np.zeros((100, 100, 4), np.uint8)
        small[60:80, 40:60] = (*RED, 255)
        large[20:80, 30:70] = (30, 160, 60, 255)
        (a, b), numbers, _ = run([small, large], size={"height": 12}, steps={"reduce": {}})
        self.assertEqual(a.shape, b.shape)
        self.assertEqual(numbers["reduce"]["subject_box"], [30, 20, 70, 80])
        self.assertEqual(box_of(b), [0, 0, 8, 12])
        self.assertEqual(box_of(a), [2, 8, 6, 12])  # drawn at the same scale and in the same place: the small one stays small and low
        self.assertEqual(numbers["reduce"]["to"], [8, 12])

    def test_a_method_can_be_added_to_the_table_and_is_used_without_touching_the_rest(self) -> None:
        with mock.patch.dict(catalogue.METHODS, {"flat": catalogue.Method("flat", "every pixel the same", "tests.test_pixelart:flat_method")}):
            (made,), numbers, _ = run(self.tall(), size={"height": 6}, steps={"reduce": {"method": "flat"}})
        self.assertEqual(numbers["reduce"]["method"], "flat")
        self.assertEqual(numbers["reduce"]["marked"], True)
        self.assertEqual(used_colours(made), {(1, 2, 3)})

    def test_a_method_that_needs_a_library_that_is_not_there_says_so(self) -> None:
        other = catalogue.Method("other", "x", "tests.test_pixelart:flat_method", needs=("no_such_library_for_keepcool",))
        with mock.patch.dict(catalogue.METHODS, {"other": other}), self.assertRaises(ChainError) as caught:
            run(self.tall(), size={"height": 6}, steps={"reduce": {"method": "other"}})
        self.assertIn("no_such_library_for_keepcool", str(caught.exception))


def flat_method(picture: np.ndarray, size: "tuple[int, int]", settings: dict, learned: dict) -> "tuple[np.ndarray, dict]":
    """A method that is not in the package: the shape of every method, a picture and settings in and a picture and numbers out."""
    made = np.zeros((size[1], size[0], 4), np.uint8)
    made[...] = (1, 2, 3, 255)
    return made, {"marked": True}


class Averages(unittest.TestCase):
    def test_flat_squares_made_small_by_their_size_come_back_exactly(self) -> None:
        small = sprite(3, 10, 12)
        (made,), _, _ = run(scaled(small, 7), size={"height": 10}, steps={"reduce": {"method": "average"}})
        self.assertTrue(np.array_equal(made, small))

    def test_the_average_is_of_light_and_not_of_the_numbers(self) -> None:
        picture = np.zeros((1, 2, 4), np.uint8)
        picture[0, 0], picture[0, 1] = (0, 0, 0, 255), (255, 255, 255, 255)
        (made,), _, _ = run(picture, size={"width": 1, "height": 1}, steps={"reduce": {"method": "average"}})
        self.assertEqual(made[0, 0].tolist(), [188, 188, 188, 255])  # not 128

    def test_a_clear_part_does_not_darken_the_colour_of_the_opaque_part(self) -> None:
        picture = np.zeros((10, 10, 4), np.uint8)
        picture[:6] = (255, 0, 0, 255)  # 60% opaque
        made, _ = reduce.run_average(picture, (1, 1), {"alpha_threshold": 128}, {})
        self.assertEqual(made[0, 0].tolist(), [255, 0, 0, 255])  # red, not the dark red that the bytes (255, 0, 0, 0) of the clear part would give

    def test_the_alpha_threshold_decides_and_none_keeps_the_alpha(self) -> None:
        picture = np.zeros((10, 10, 4), np.uint8)
        picture[:6] = (255, 0, 0, 255)
        # the box of the subject is its opaque part, so a size that holds all of the picture is made of the whole: take the method alone
        made, _ = reduce.run_average(picture, (1, 1), {"alpha_threshold": 128}, {})
        self.assertEqual(made[0, 0].tolist(), [255, 0, 0, 255])
        made, _ = reduce.run_average(picture, (1, 1), {"alpha_threshold": 200}, {})
        self.assertEqual(made[0, 0].tolist(), [0, 0, 0, 0])
        made, _ = reduce.run_average(picture, (1, 1), {"alpha_threshold": None}, {})
        self.assertEqual(made[0, 0].tolist(), [255, 0, 0, 153])

    def test_a_size_that_is_not_a_divisor_still_weighs_every_pixel_by_its_area(self) -> None:
        picture = np.zeros((3, 1, 4), np.uint8)
        picture[..., 3] = 255
        picture[:, 0, :3] = [[0], [255], [255]]
        made, _ = reduce.run_average(picture, (1, 2), {"alpha_threshold": 128}, {})
        # the first target pixel covers 1.5 pixels: the black one and half of a white one
        self.assertAlmostEqual(float(colour.to_linear(made[0, 0, 0])), 1 / 3, delta=0.01)
        self.assertEqual(made[1, 0, 0], 255)


class Dominants(unittest.TestCase):
    def test_what_most_of_the_area_has_wins_and_outline_and_fill_do_not_mix(self) -> None:
        picture = np.zeros((10, 10, 4), np.uint8)
        picture[...] = (200, 40, 40, 255)  # the fill
        picture[:3] = (20, 20, 20, 255)  # the outline over 30% of the area
        made, _ = reduce.run_dominant(picture, (1, 1), {"alpha_threshold": 128, "colours": 3, "min_coverage": 0.5}, {})
        self.assertEqual(made[0, 0].tolist(), [200, 40, 40, 255])
        mixed, _ = reduce.run_average(picture, (1, 1), {"alpha_threshold": 128}, {})
        self.assertNotEqual(mixed[0, 0].tolist(), [200, 40, 40, 255])

    def test_flat_squares_come_back_exactly_and_noise_on_them_does_not_change_the_colour_by_much(self) -> None:
        small = sprite(4, 8, 8)
        (made,), _, _ = run(scaled(small, 6), size={"height": 8}, steps={"reduce": {"method": "dominant"}})
        self.assertTrue(np.array_equal(made, small))
        noisy = scaled(small, 6).astype(float)
        noisy[..., :3] += np.random.default_rng(1).normal(0, 4, noisy[..., :3].shape)
        (made,), _, _ = run(np.clip(noisy, 0, 255).astype(np.uint8), size={"height": 8}, steps={"reduce": {"method": "dominant"}, "palette": {"colours": ["#%02x%02x%02x" % tuple(c) for c in PALETTE]}})
        self.assertTrue(np.array_equal(made, small))

    def test_an_area_that_is_mostly_clear_is_clear(self) -> None:
        picture = np.zeros((10, 10, 4), np.uint8)
        picture[:4] = (200, 40, 40, 255)
        made, _ = reduce.run_dominant(picture, (1, 1), {"alpha_threshold": 128, "colours": 3, "min_coverage": 0.5}, {})
        self.assertEqual(made[0, 0].tolist(), [0, 0, 0, 0])


def blurred_ball() -> np.ndarray:
    """A ball with no hard edge anywhere: what a picture with no squares looks like (a ball whose edge is only a little soft still has one line of change, which the grid method may take for squares)."""
    blurred = np.array(Image.fromarray(ball(size=256, radius=90, soft=True)[..., :3]).filter(ImageFilter.GaussianBlur(6)))
    return np.dstack([blurred, np.full(blurred.shape[:2], 255, np.uint8)])


class Grid(unittest.TestCase):
    def test_a_sprite_that_was_made_larger_thirteen_times_comes_back_exactly(self) -> None:
        small = sprite(1, clear_border=True)
        (made,), numbers, warnings = run(scaled(small, 13), steps={"reduce": {"method": "grid"}})
        ys, xs = np.nonzero(small[..., 3])
        self.assertTrue(np.array_equal(made, small[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]))
        self.assertEqual((numbers["reduce"]["cell"], numbers["reduce"]["phase"], numbers["reduce"]["cells"]), (13.0, [0.0, 0.0], [24, 20]))
        self.assertGreaterEqual(numbers["reduce"]["confidence"], 0.9)
        self.assertEqual(warnings, [])

    def test_the_whole_sprite_with_no_clear_cell_is_the_same_picture(self) -> None:
        small = sprite(2)
        (made,), _, _ = run(scaled(small, 13), steps={"reduce": {"method": "grid"}})
        self.assertTrue(np.array_equal(made, small))

    def test_a_picture_that_starts_in_the_middle_of_a_square_gives_the_phase(self) -> None:
        small = sprite(5)
        cut = scaled(small, 13)[8:, 5:]  # 5 columns and 8 rows of the first squares are gone
        (made,), numbers, _ = run(cut, steps={"reduce": {"method": "grid"}})
        self.assertEqual(numbers["reduce"]["cell"], 13.0)
        self.assertEqual(numbers["reduce"]["phase"], [8.0, 5.0])  # the first line is 8 columns and 5 rows in
        self.assertTrue(np.array_equal(made, small[1:]))  # the first row has 5 pixels of 13, less than half, and is left out; the first column has 8 and stays

    def test_blur_and_the_noise_of_a_jpeg_do_not_hide_the_grid(self) -> None:
        small = sprite(1)
        blurred = np.array(Image.fromarray(scaled(small, 13)[..., :3]).filter(ImageFilter.GaussianBlur(1.3))).astype(float)
        blurred += np.random.default_rng(2).normal(0, 4, blurred.shape)
        picture = np.dstack([np.clip(blurred, 0, 255).astype(np.uint8), np.full(blurred.shape[:2], 255, np.uint8)])
        (made,), numbers, _ = run(picture, steps={"reduce": {"method": "grid"}, "palette": {"colours": ["#%02x%02x%02x" % tuple(c) for c in PALETTE]}})
        self.assertEqual(numbers["reduce"]["cell"], 13.0)
        self.assertTrue(np.array_equal(made, small))

    def test_squares_that_are_not_a_whole_number_of_pixels(self) -> None:
        small = sprite(6)
        big = np.array(Image.fromarray(small).resize((int(24 * 6.5), int(20 * 6.5)), Image.NEAREST))
        (made,), numbers, _ = run(big, steps={"reduce": {"method": "grid"}})
        self.assertAlmostEqual(numbers["reduce"]["cell"], 6.5, delta=0.1)
        self.assertEqual(made.shape, small.shape)
        self.assertTrue(np.array_equal(made, small))

    def test_the_size_is_not_asked_of_it_and_is_only_a_limit(self) -> None:
        small = sprite(1, 12, 12)
        (made,), numbers, warnings = run(scaled(small, 10), size={"height": 32}, steps={"reduce": {"method": "grid"}})
        self.assertEqual(made.shape[:2], (12, 12))  # it does not scale the squares up to the size: it decides the size of a pixel
        self.assertEqual(warnings, [])
        (_,), _, warnings = run(scaled(small, 10), size={"height": 8}, steps={"reduce": {"method": "grid"}})
        self.assertEqual(len(warnings), 1)
        self.assertIn("larger than the size", warnings[0])

    def test_a_picture_with_no_squares_is_refused_with_the_confidence_and_what_to_try(self) -> None:
        for name, picture in (("a smooth ball", blurred_ball()), ("noise", np.dstack([np.random.default_rng(3).integers(0, 256, (200, 200, 3)).astype(np.uint8), np.full((200, 200), 255, np.uint8)]))):
            with self.subTest(name), self.assertRaises(Refused) as caught:
                run(picture, steps={"reduce": {"method": "grid"}})
            self.assertRegex(str(caught.exception), "no grid")
            self.assertIn('"average" or "dominant"', str(caught.exception))

    def test_squares_with_noise_inside_them_are_sure_enough_to_be_reduced_by_default(self) -> None:
        small = sprite(1, 16, 16)
        rng = np.random.default_rng(5)
        grain = np.repeat(np.repeat(rng.normal(0, 40, (64, 64, 3)), 2, 0), 2, 1)  # 2 by 2 pixels of noise: edges inside each square of 8
        noisy = scaled(small, 8).astype(float)
        noisy[..., :3] += grain
        picture = np.clip(noisy, 0, 255).astype(np.uint8)
        (made,), numbers, _ = run(picture, steps={"reduce": {"method": "grid"}})
        self.assertTrue(0.2 <= numbers["reduce"]["confidence"] < 0.5, numbers["reduce"]["confidence"])
        self.assertEqual((numbers["reduce"]["cell"], made.shape[:2]), (8.0, (16, 16)))
        with self.assertRaises(Refused):
            run(picture, steps={"reduce": {"method": "grid", "min_confidence": 0.5}})

    def test_smooth_shapes_with_no_squares_are_refused_by_default(self) -> None:
        yy, xx = np.mgrid[0:200, 0:200]
        smooth = np.dstack([(127 + 100 * np.sin(xx / 17.0)).astype(np.uint8), (127 + 100 * np.cos(yy / 23.0)).astype(np.uint8), (xx + yy).astype(np.uint8) // 2, np.full((200, 200), 255, np.uint8)])
        for name, picture in (("smooth waves", smooth), ("a blurred ball", blurred_ball())):
            with self.subTest(name), self.assertRaisesRegex(Refused, "no grid"):
                run(picture, steps={"reduce": {"method": "grid"}})

    def test_a_flat_picture_and_a_tiny_one_are_refused(self) -> None:
        with self.assertRaises(Refused) as caught:
            run(opaque(RED, 64, 64), steps={"reduce": {"method": "grid"}})
        self.assertIn("flat", str(caught.exception))
        with self.assertRaises(Refused):
            run(opaque(RED, 8, 8), steps={"reduce": {"method": "grid"}})

    def test_a_lower_bar_lets_through_what_a_higher_one_refuses(self) -> None:
        blurred = np.array(Image.fromarray(scaled(sprite(1), 13)[..., :3]).filter(ImageFilter.GaussianBlur(2))).astype(float)
        blurred += np.random.default_rng(1).normal(0, 8, blurred.shape)
        picture = np.dstack([np.clip(blurred, 0, 255).astype(np.uint8), np.full(blurred.shape[:2], 255, np.uint8)])
        _, numbers, _ = run(picture, steps={"reduce": {"method": "grid", "min_confidence": 0.0}})
        confidence = numbers["reduce"]["confidence"]
        self.assertLess(confidence, 0.98)  # a blurred, noisy picture is a little less sure than a clean one
        self.assertEqual(numbers["reduce"]["cell"], 13.0)
        with self.assertRaises(Refused) as caught:
            run(picture, steps={"reduce": {"method": "grid", "min_confidence": min(1.0, confidence + 0.01)}})
        self.assertIn("sure", str(caught.exception))

    def test_the_frames_of_an_animation_share_one_grid(self) -> None:
        one, two = sprite(1, 12, 12), sprite(1, 12, 12)
        two[..., :3] = PALETTE[(np.indices((12, 12)).sum(axis=0) % 5)]
        made, numbers, _ = run([scaled(one, 11), scaled(two, 11)], steps={"reduce": {"method": "grid"}})
        self.assertEqual(numbers["reduce"]["cell"], 11.0)  # one answer, not two
        self.assertTrue(np.array_equal(made[0], one) and np.array_equal(made[1], two))


class Palettes(unittest.TestCase):
    def test_a_palette_with_hundreds_of_colours_or_materials_is_refused_before_anything_is_allocated(self) -> None:
        picture = opaque(RED, 16, 16)
        for name, settings in (
            ("colours", {"colours": ["#%06x" % (number * 37) for number in range(300)]}),
            ("materials", {"materials": {f"m{number}": ["#%06x" % (number * 37)] for number in range(300)}}),
            ("one material with many colours", {"materials": {"all": ["#%06x" % (number * 37) for number in range(300)]}}),
            ("count", {"count": 300}),
        ):
            with self.subTest(name), self.assertRaisesRegex(ChainError, "256"):
                run(picture, steps={"palette": settings})
        with mock.patch.object(palette, "MAX_VOTES", 1000), self.assertRaisesRegex(ChainError, "too many materials"):
            run(opaque(RED, 40, 40), steps={"palette": {"materials": {"a": ["#ff0000"], "b": ["#00ff00"]}}})
        (made,), _, _ = run(picture, steps={"palette": {"materials": {f"m{number}": ["#%06x" % (number * 37)] for number in range(256)}}})
        self.assertEqual(made.shape[:2], (16, 16))

    def test_every_colour_becomes_the_nearest_colour_of_the_palette_and_only_those_are_left(self) -> None:
        picture = np.zeros((6, 6, 4), np.uint8)
        picture[..., :3] = np.random.default_rng(1).integers(0, 256, (6, 6, 3))
        picture[..., 3] = 255
        colours = ["#000000", "#ffffff", "#ff0000"]
        (made,), numbers, _ = run(picture, steps={"palette": {"colours": colours}})
        self.assertLessEqual(used_colours(made), {(0, 0, 0), (255, 255, 255), (255, 0, 0)})
        self.assertEqual(numbers["palette"]["palette"], 3)
        self.assertEqual(numbers["palette"]["colours_after"], len(used_colours(made)))
        self.assertGreater(numbers["palette"]["colours_before"], 20)
        want, _ = colour.nearest(colour.to_lab(picture[..., :3].reshape(-1, 3)), colour.to_lab(np.array([(0, 0, 0), (255, 255, 255), (255, 0, 0)], np.uint8)))
        self.assertTrue(np.array_equal(made[..., :3].reshape(-1, 3), np.array([(0, 0, 0), (255, 255, 255), (255, 0, 0)], np.uint8)[want]))

    def test_the_nearest_is_by_how_it_looks_and_not_by_the_numbers(self) -> None:
        # (0, 192, 160) is nearer to (208, 0, 128) by the numbers of RGB, and nearer to (208, 32, 16) by how the two look
        for colours in (["#d02010", "#d00080"], ["#d00080", "#d02010"]):
            (made,), _, _ = run(opaque((0, 192, 160), 1, 1), steps={"palette": {"colours": colours}})
            self.assertEqual(made[0, 0, :3].tolist(), [208, 32, 16])

    def test_clear_pixels_stay_clear_and_the_alpha_stays(self) -> None:
        picture = ball()
        picture[:10] = 0
        (made,), _, _ = run(picture, steps={"palette": {"colours": ["#000000", "#ffffff"]}})
        self.assertTrue(np.array_equal(made[..., 3], picture[..., 3]))
        self.assertEqual(int(made[:10].max()), 0)

    def test_without_a_palette_the_picture_is_limited_to_a_number_of_colours_that_it_has(self) -> None:
        picture = np.zeros((16, 16, 4), np.uint8)
        picture[..., :3] = np.random.default_rng(2).integers(0, 256, (16, 16, 3))
        picture[..., 3] = 255
        (made,), numbers, _ = run(picture, steps={"palette": {"count": 5}})
        self.assertLessEqual(len(used_colours(made)), 5)
        self.assertLessEqual(used_colours(made), used_colours(picture))  # no colour is invented
        (again,), _, _ = run(picture.copy(), steps={"palette": {"count": 5}})
        self.assertTrue(np.array_equal(made, again))
        (untouched,), numbers, _ = run(sprite(), steps={"palette": {"count": 9}})
        self.assertTrue(np.array_equal(untouched, sprite()))
        self.assertEqual(numbers["palette"]["pixels_changed"], 0)

    def test_the_same_palette_for_all_the_frames_of_an_animation(self) -> None:
        base = sprite(1, 10, 10)
        frames = []
        for step in range(4):  # the colours flicker from one frame to the next
            frame = base.copy()
            frame[..., :3] = np.clip(base[..., :3].astype(int) + np.random.default_rng(step).integers(-9, 10, base[..., :3].shape), 0, 255)
            frames.append(frame)
        made, numbers, _ = run(frames, steps={"palette": {"count": 5}})
        everything = set().union(*(used_colours(frame) for frame in made))
        self.assertLessEqual(len(everything), 5)
        self.assertEqual(numbers["palette"]["colours_after"], len(everything))
        for frame in made[1:]:
            self.assertTrue(np.array_equal(frame, made[0]))  # the flicker is gone

    def test_materials_each_part_stays_in_its_material(self) -> None:
        picture = np.zeros((16, 16, 4), np.uint8)
        picture[..., 3] = 255
        picture[:, :8, :3] = (200, 60, 60)  # cloth
        picture[:, 8:, :3] = (120, 120, 130)  # metal
        picture[7, 3, :3] = (150, 100, 110)  # a pixel inside the cloth that is nearer to the metal's colour than to the cloth's
        materials = {"cloth": ["#c83c3c", "#782828"], "metal": ["#787882", "#969696"]}
        (alone,), _, _ = run(picture, steps={"palette": {"colours": ["#c83c3c", "#782828", "#787882", "#969696"]}})
        self.assertEqual(alone[7, 3, :3].tolist(), [120, 120, 130])  # without materials it goes to the metal
        (kept,), numbers, _ = run(picture, steps={"palette": {"materials": materials}})
        self.assertIn(tuple(kept[7, 3, :3].tolist()), {(200, 60, 60), (120, 40, 40)})  # with them it stays cloth
        self.assertEqual(numbers["palette"]["materials"], {"cloth": 128, "metal": 128})
        self.assertEqual(kept[8, 12, :3].tolist(), [120, 120, 130])
        self.assertEqual(sorted(used_colours(kept)), sorted({(200, 60, 60), (120, 120, 130)}))

    def test_a_dither_is_the_same_every_time_and_still_only_the_colours_of_the_palette(self) -> None:
        ramp = np.zeros((8, 32, 4), np.uint8)
        ramp[..., :3] = np.linspace(0, 255, 32).astype(np.uint8)[None, :, None]
        ramp[..., 3] = 255
        settings = {"colours": ["#000000", "#ffffff"], "dither": True}
        (one,), _, _ = run(ramp, steps={"palette": settings})
        (two,), _, _ = run(ramp.copy(), steps={"palette": settings})
        (flat,), _, _ = run(ramp, steps={"palette": {"colours": ["#000000", "#ffffff"]}})
        self.assertTrue(np.array_equal(one, two))
        self.assertLessEqual(used_colours(one), {(0, 0, 0), (255, 255, 255)})
        self.assertFalse(np.array_equal(one, flat))
        self.assertEqual(len({tuple(row.tolist()) for row in (one[..., 0] == 255)}), 4)  # the 4 by 4 pattern: rows differ

    def test_what_is_wrong_with_a_palette_is_said(self) -> None:
        for bad in ({}, {"count": 3, "colours": ["#fff"]}, {"count": 0}, {"colours": ["red"]}, {"materials": {}}, {"materials": {"a": []}}, {"colours": []}):
            with self.subTest(bad), self.assertRaises(ChainError):
                run(ball(), steps={"palette": bad})


class Cleaning(unittest.TestCase):
    def test_an_isolated_pixel_takes_the_colour_of_its_neighbours_and_a_speck_on_the_ground_goes(self) -> None:
        picture = np.zeros((9, 9, 4), np.uint8)
        picture[3:8, 1:8] = (200, 40, 40, 255)
        picture[5, 4] = (20, 20, 220, 255)  # a blue pixel in the red
        picture[0, 3] = (0, 255, 0, 255)  # a green one alone in the clear
        (made,), numbers, _ = run(picture, steps={"clean": {"edges": False}})
        self.assertEqual(made[5, 4].tolist(), [200, 40, 40, 255])
        self.assertEqual(made[0, 3].tolist(), [0, 0, 0, 0])
        self.assertEqual(numbers["clean"]["isolated_fixed"], 2)

    def test_a_hole_of_one_pixel_is_filled_and_two_pixels_of_a_colour_are_not_isolated(self) -> None:
        picture = opaque((200, 40, 40), 7, 7)
        picture[3, 3] = 0
        picture[1, 1:3] = (20, 20, 220, 255)  # two together
        (made,), _, _ = run(picture, steps={"clean": {"edges": False}})
        self.assertEqual(made[3, 3].tolist(), [200, 40, 40, 255])
        self.assertEqual(made[1, 1:3, :3].tolist(), [[20, 20, 220], [20, 20, 220]])

    def test_colours_that_are_hardly_different_are_the_same_colour(self) -> None:
        shade = opaque((200, 40, 40), 6, 6)
        shade[2, 2, 0] = 201
        (made,), numbers, _ = run(shade, steps={"clean": {}})
        self.assertEqual(numbers["clean"]["isolated_fixed"], 0)
        self.assertEqual(made[2, 2, 0], 201)
        shade[2, 2] = (120, 40, 40, 255)
        (made,), numbers, _ = run(shade, steps={"clean": {}})
        self.assertEqual(numbers["clean"]["isolated_fixed"], 1)

    def test_the_alpha_is_only_nought_or_all(self) -> None:
        picture = opaque((200, 40, 40), 6, 6)
        picture[:, 0, 3] = 60
        picture[:, 1, 3] = 140
        (made,), numbers, _ = run(picture, steps={"clean": {"isolated": False}})
        self.assertEqual(sorted(set(made[..., 3].ravel().tolist())), [0, 255])
        self.assertEqual(int(made[0, 0].max()), 0)
        self.assertEqual(made[0, 1, 3], 255)
        self.assertEqual(numbers["clean"]["soft_alpha_fixed"], 12)

    def test_a_bump_of_one_pixel_on_a_flat_edge_goes_and_a_line_of_one_pixel_stays(self) -> None:
        picture = np.zeros((8, 12, 4), np.uint8)
        picture[4:8, 1:8] = (200, 40, 40, 255)  # a block
        picture[3, 4] = (200, 40, 40, 255)  # a bump on its top edge
        picture[0:4, 10] = (200, 40, 40, 255)  # a line, one pixel wide, standing alone
        (made,), numbers, _ = run(picture, steps={"clean": {"isolated": False}})
        self.assertEqual(int(made[3, 4, 3]), 0)
        self.assertEqual(numbers["clean"]["bumps_removed"], 1)
        self.assertTrue(np.array_equal(made[0:4, 10], picture[0:4, 10]))  # the tip of the line is not a bump
        (kept,), numbers, _ = run(picture, steps={"clean": {"isolated": False, "edges": False}})
        self.assertEqual(int(kept[3, 4, 3]), 255)

    def test_an_outline_in_a_colour(self) -> None:
        picture = np.zeros((9, 9, 4), np.uint8)
        picture[3:6, 3:6] = (200, 40, 40, 255)
        (made,), numbers, warnings = run(picture, steps={"clean": {"outline": "#202020"}})
        self.assertEqual(box_of(made), [2, 2, 7, 7])
        self.assertEqual(made[2, 4].tolist(), [32, 32, 32, 255])
        self.assertEqual(int((made[..., 3] > 0).sum()), 9 + 12)  # by the sides, not the corners
        self.assertEqual(made[2, 2].tolist(), [0, 0, 0, 0])
        self.assertEqual((numbers["clean"]["outline_added"], numbers["clean"]["outline_cut"], warnings), (12, 0, []))

    def test_a_darker_outline_is_a_shade_of_what_is_next_to_it_and_of_the_palette_if_there_is_one(self) -> None:
        picture = np.zeros((9, 9, 4), np.uint8)
        picture[3:6, 3:6] = (200, 40, 40, 255)
        (made,), _, _ = run(picture, steps={"clean": {"outline": "darker"}})
        ring = made[2, 4, :3].astype(int)
        self.assertTrue(ring[0] < 200 and ring[0] > ring[1] and ring[1] <= 20)  # darker, and still reddish
        self.assertLess(colour.to_lab(made[2, 4, :3])[0], 0.6 * colour.to_lab(np.array([200, 40, 40], np.uint8))[0] + 0.05)
        (kept,), _, _ = run(picture, steps={"palette": {"colours": ["#c82828", "#300808", "#ffffff"]}, "clean": {"outline": "darker"}})
        self.assertIn(tuple(kept[2, 4, :3].tolist()), {(200, 40, 40), (48, 8, 8), (255, 255, 255)})

    def test_an_outline_that_does_not_fit_is_told(self) -> None:
        picture = np.zeros((5, 5, 4), np.uint8)
        picture[0:3, 0:3] = (200, 40, 40, 255)
        (made,), numbers, warnings = run(picture, steps={"clean": {"outline": "#000000"}})
        self.assertGreater(numbers["clean"]["outline_cut"], 0)
        self.assertEqual(len(warnings), 1)
        self.assertIn("margin", warnings[0])

    def test_an_outline_that_is_not_a_colour_is_said(self) -> None:
        with self.assertRaises(ChainError):
            run(ball(), steps={"clean": {"outline": "black"}})

    def test_a_step_that_is_off_does_nothing_and_a_step_that_is_true_is_on_as_it_is(self) -> None:
        picture = opaque((200, 40, 40), 6, 6)
        picture[3, 3] = (20, 20, 220, 255)
        (off,), numbers, _ = run(picture, steps={"clean": False})
        self.assertTrue(np.array_equal(off, picture) and numbers == {})
        (on,), numbers, _ = run(picture, steps={"clean": True})
        self.assertEqual(on[3, 3].tolist(), [200, 40, 40, 255])


class WholeChain(unittest.TestCase):
    def test_nothing_happens_without_steps(self) -> None:
        picture = ball()
        (made,), numbers, warnings = run(picture, size={"height": 8})
        self.assertTrue(np.array_equal(made, picture))
        self.assertEqual((numbers, warnings), ({}, []))

    def test_each_step_says_numbers(self) -> None:
        steps = {"background": {}, "subject": {}, "reduce": {"method": "dominant"}, "palette": {"count": 4}, "clean": {}}
        (made,), numbers, _ = run(ball(), size={"height": 16}, steps=steps)
        self.assertEqual(list(numbers), ["background", "subject", "reduce", "palette", "clean"])
        self.assertEqual(numbers["reduce"]["to"], [numbers["reduce"]["to"][0], 16])
        self.assertLessEqual(len(used_colours(made)), 4)

    def test_only_says_which_steps_this_run_does(self) -> None:
        steps = {"background": {}, "reduce": {}, "palette": {"count": 4}}
        (made,), numbers, _ = run(ball(), only=["palette"], size={"height": 16}, steps=steps)
        self.assertEqual(list(numbers), ["palette"])
        self.assertEqual(made.shape[:2], (96, 96))

    def test_a_step_that_is_not_an_object_true_or_false_is_said(self) -> None:
        with self.assertRaises(ChainError):
            run(ball(), steps={"clean": 3})

    def test_a_picture_that_a_step_refuses_is_not_written_and_the_others_are(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pictures.save(root / "ball.png", blurred_ball())
            pictures.save(root / "sprite.png", scaled(sprite(1), 13))
            job = {
                "settings": {"steps": {"reduce": {"method": "grid"}}},
                "out": str(root / "out"),
                "pictures": [{"name": name, "frames": [{"file": str(root / name), "name": name}]} for name in ("ball.png", "sprite.png")],
            }
            done = chain.run(job)
            by_name = {picture["name"]: picture for picture in done["pictures"]}
            self.assertIn("no grid", by_name["ball.png"]["refused"])
            self.assertEqual(by_name["ball.png"]["files"], [])
            self.assertIsNone(by_name["sprite.png"]["refused"])
            self.assertEqual(sorted(path.name for path in (root / "out").iterdir()), ["sprite.png"])


class FromTheCommandLine(unittest.TestCase):
    def test_a_job_in_a_file_and_the_answer_in_json(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pictures.save(root / "a.png", ball())
            job = {"settings": {"size": {"height": 8}, "steps": {"background": {}, "reduce": {}}}, "out": str(root / "out"), "pictures": [{"name": "a.png", "frames": [{"file": str(root / "a.png"), "name": "a.png"}]}]}
            (root / "job.json").write_text(json.dumps(job))
            plugin = Path(__file__).resolve().parent.parent / "plugin"
            done = subprocess.run([sys.executable, "-m", "pixelart", "run", str(root / "job.json")], cwd=plugin, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            answer = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertEqual(answer["pictures"][0]["numbers"]["reduce"]["to"][1], 8)
            self.assertTrue((root / "out" / "a.png").is_file())
            for arguments in (["versions"], ["methods"]):
                said = json.loads(subprocess.run([sys.executable, "-m", "pixelart", *arguments], cwd=plugin, capture_output=True, text=True, check=False).stdout.strip().splitlines()[-1])
                self.assertTrue(said)
            (root / "bad.json").write_text(json.dumps({**job, "pictures": [{"name": "x", "frames": [{"file": str(root / "none.png"), "name": "x.png"}]}]}))
            failed = subprocess.run([sys.executable, "-m", "pixelart", "run", str(root / "bad.json")], cwd=plugin, capture_output=True, text=True, check=False)
            self.assertEqual(failed.returncode, 1)
            self.assertIn("none.png", json.loads(failed.stdout.strip().splitlines()[-1])["error"])
            self.assertNotIn("Traceback", failed.stderr)


class WithTheRealEnvironment(unittest.TestCase):
    """The door of KeepCool, with this Python given as the environment (pixel use), the way a person who has Pillow and numpy already would."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.project, self.home, self.pictures, self.out = (self.root / name for name in ("project", "home", "pictures", "out"))
        for folder in (self.project / "keepcool" / "styles", self.home, self.pictures):
            folder.mkdir(parents=True)
        self.status = pixel.use(self.home, sys.executable)
        self.settings = {"size": {"height": 24}, "margin": 1, "steps": {"background": {}, "subject": {"keep": "largest"}, "reduce": {"method": "dominant"}, "palette": {"count": 6}, "clean": {}}}
        self.style(self.settings)

    def style(self, settings: dict) -> None:
        formats.write(self.project / "keepcool" / "styles" / "pix.json", "style", {"prompt": "pixel art", "pixel": settings})

    def process(self, files: list, out: "Path | None" = None, **more: object) -> dict:
        return pixel.process(self.project, "pix", "potions", "red potion", files, out or self.out, self.home, lambda command: False, **more)  # type: ignore[arg-type]

    def test_the_machine_is_in_use_and_says_its_versions(self) -> None:
        self.assertTrue(self.status["ready"])
        self.assertEqual(pixel.status(self.home)["source"], "machine config")

    def test_a_picture_goes_in_large_and_comes_out_small_with_its_name_and_numbers(self) -> None:
        large = self.pictures / "red-potion-1_00001_.png"
        pictures.save(large, ball(size=200, radius=70))
        done = self.process([large])
        small = Path(done["files"][0])
        self.assertEqual((small.name, small.parent), ("red-potion-1_00001_.png", self.out))
        self.assertEqual(done["large"], [str(large)])
        picture = pictures.load(small)
        self.assertEqual(picture.shape[0], 24)
        self.assertEqual(sorted(set(picture[..., 3].ravel().tolist())), [0, 255])
        self.assertLessEqual(len(used_colours(picture)), 6)
        numbers = done["numbers"][large.name]
        self.assertEqual(sorted(numbers), ["background", "clean", "palette", "reduce", "subject"])
        self.assertEqual(numbers["reduce"]["from"], [200, 200])
        self.assertEqual(done["warnings"], [])
        self.assertTrue(large.is_file())  # the large one is kept where it was

    def test_the_same_input_and_settings_are_the_same_bytes_and_the_chain_may_write_its_own_files_again(self) -> None:
        large = self.pictures / "a.png"
        pictures.save(large, ball(size=160, radius=50, soft=True))
        self.process([large])
        first = (self.out / "a.png").read_bytes()
        self.process([large])
        self.assertEqual((self.out / "a.png").read_bytes(), first)
        self.process([large], out=self.root / "elsewhere")
        self.assertEqual((self.root / "elsewhere" / "a.png").read_bytes(), first)

    def test_a_file_in_the_way_is_not_overwritten(self) -> None:
        large = self.pictures / "a.png"
        pictures.save(large, ball())
        self.out.mkdir()
        (self.out / "a.png").write_bytes(b"mine")
        with self.assertRaises(PixelError):
            self.process([large])
        self.assertEqual((self.out / "a.png").read_bytes(), b"mine")

    def test_a_picture_that_is_a_bomb_is_refused_in_words_and_nothing_is_written(self) -> None:
        large = bomb(self.pictures, 60000, 60000)
        with self.assertRaises(PixelError) as caught:
            self.process([large])
        self.assertRegex(str(caught.exception), "too many|too large|more than")
        self.assertFalse(self.out.exists())

    def test_an_animation_goes_through_together_with_one_palette_and_one_size(self) -> None:
        walk = self.pictures / "walk"
        walk.mkdir()
        for number in range(3):
            frame = ball(size=160, radius=40 + 4 * number, centre=(80, 60 + 10 * number))
            frame[..., :3] = np.clip(frame[..., :3].astype(int) + np.random.default_rng(number).integers(-6, 7, frame[..., :3].shape), 0, 255)
            pictures.save(walk / f"{number + 1:02d}.png", frame)
        done = self.process([walk])
        self.assertEqual([Path(name).relative_to(self.out).as_posix() for name in done["files"]], ["walk/01.png", "walk/02.png", "walk/03.png"])
        frames = [pictures.load(name) for name in done["files"]]
        self.assertEqual(len({frame.shape for frame in frames}), 1)
        self.assertLessEqual(len(set().union(*(used_colours(frame) for frame in frames))), 6)
        self.assertEqual(list(done["numbers"]), ["walk"])

    def test_the_chain_is_off_for_a_style_that_does_not_turn_it_on(self) -> None:
        formats.write(self.project / "keepcool" / "styles" / "pix.json", "style", {"prompt": "pixel art"})
        large = self.pictures / "a.png"
        pictures.save(large, ball())
        done = self.process([large])
        self.assertFalse(done["applied"])
        self.assertFalse(self.out.exists())

    def test_comparing_the_methods_makes_a_folder_for_each_and_the_one_that_is_refused_is_told(self) -> None:
        large = self.pictures / "a.png"
        pictures.save(large, blurred_ball())  # no squares anywhere: a ball with a soft edge only is taken for squares at the default bar
        done = pixel.compare(self.project, "pix", "potions", None, [large], self.out, self.home, lambda command: False)
        self.assertEqual(sorted(done["methods"]), ["average", "dominant", "grid"])
        for name in ("average", "dominant"):
            self.assertTrue((self.out / name / "a.png").is_file())
        self.assertEqual(done["methods"]["grid"]["files"], [])
        self.assertIn("a.png", done["methods"]["grid"]["refused"])
        self.assertFalse((self.out / "grid" / "a.png").exists())
        sizes = {name: pictures.load(found["files"][0]).shape for name, found in done["methods"].items() if found["files"]}
        self.assertEqual({shape[0] for shape in sizes.values()}, {24})

    def test_the_method_that_is_asked_for_is_the_one_that_is_used(self) -> None:
        large = self.pictures / "a.png"
        pictures.save(large, ball(size=200, radius=70, soft=True))
        for method in ("average", "dominant"):
            done = self.process([large], out=self.root / method, method=method)
            self.assertEqual(done["numbers"]["a.png"]["reduce"]["method"], method)

    def test_a_project_command_that_stands_in_for_the_background_is_run_once_approved(self) -> None:
        tools = self.project / "tools"
        tools.mkdir()
        (tools / "ground.py").write_text(
            "import sys, pathlib\nfrom PIL import Image\nsrc = pathlib.Path(sys.argv[1])\nimage = Image.open(src).convert('RGBA')\n"
            "image.putpixel((0, 0), (0, 0, 0, 0))\nimage.save(pathlib.Path(sys.argv[2]) / src.name)\n"
        )
        command = {"run": [sys.executable, "tools/ground.py", "{file}", "{out}"]}
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"ground": command}})
        self.style({**self.settings, "steps": {"background": {"command": "ground"}, "reduce": {"method": "average"}}})
        large = self.pictures / "a.png"
        pictures.save(large, ball(size=100, radius=30))
        with self.assertRaises(PixelError) as caught:
            self.process([large])
        self.assertIn("not been approved", str(caught.exception))
        self.assertFalse(self.out.exists())
        done = pixel.process(self.project, "pix", "potions", None, [large], self.out, self.home, lambda asked: asked == command)
        self.assertEqual(done["numbers"]["a.png"]["background"], {"command": "ground"})
        self.assertEqual(pictures.load(done["files"][0]).shape[0], 24)


class TheDefaultsOfTheSteps(unittest.TestCase):
    def test_the_defaults_the_digest_fills_in_are_the_ones_the_steps_have(self) -> None:
        from pixelart import background, clean, reduce, subject as subject_step

        for name, module in (("background", background), ("subject", subject_step), ("reduce", reduce), ("clean", clean)):
            with self.subTest(name):
                found = {key: value for key, value in module.DEFAULTS.items() if key != "method"}
                self.assertEqual(pixel.STEP_DEFAULTS[name], found)
        self.assertEqual(pixel.DEFAULT_METHOD, reduce.DEFAULTS["method"])


if __name__ == "__main__":
    unittest.main()
