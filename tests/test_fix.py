"""Correcting one picture outside a round: where it came from, the mask of the marks, the retouch against the fake ComfyUI, and what is refused."""

import contextlib
import copy
import io
import json
import math
import os
import random
import shutil
import importlib.util
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from typing import Callable
from unittest import mock

from keepcool import approvals, fix, formats, pictures, pixel, rounds, server, votes
from keepcool.comfy import Comfy, Saved, Unreachable
from keepcool.fix import FixError
from keepcool.pictures import Picture

from . import fake_comfy
from .fake_comfy import FakeComfy
from .pictures_for_tests import GREEN, RED, png, solid
from .links_for_tests import link_folder
from .test_generate import TEXT_NODE
from .test_pictures import COLOUR, PROFILE, names_of, png_with
from .test_rounds import link_to

#: A node that loads a mask, standing in for the one of ComfyUI.
MASK_NODE = {"required": {"image": ("COMBO", {"choices": "inputs"}), "channel": ("STRING", {})}, "outputs": ["MASK"], "output_node": False, "category": "mask"}

RETOUCH = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "alpha.safetensors"}, "_meta": {"title": "checkpoint"}},
    "2": {"class_type": "TextNode", "inputs": {"text": "a picture"}, "_meta": {"title": "prompt"}},
    "3": {"class_type": "TextNode", "inputs": {"text": ""}, "_meta": {"title": "negative"}},
    "4": {"class_type": "LoadImage", "inputs": {"image": "x.png"}, "_meta": {"title": "image"}},
    "5": {"class_type": "LoadMask", "inputs": {"image": "x.png", "channel": "alpha"}, "_meta": {"title": "mask"}},
    "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "latent_image": ["4", 0], "mask": ["5", 0], "seed": 0, "steps": 5, "cfg": 7, "denoise": 0.6}, "_meta": {"title": "sampler"}},
    "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "x"}, "_meta": {"title": "save"}},
}

COMFY_ORIGIN = {
    "family": "potions",
    "subject": "red potion",
    "seed": 7,
    "prompt": "a red potion, flat colours",
    "negative": "photo",
    "rules": [],
    "parameters": {"width": 20, "height": 13, "steps": 5, "cfg": 7, "checkpoint": "alpha.safetensors"},
    "models": ["alpha.safetensors"],
    "workflow": {"name": "text-to-image", "sha256": "0" * 64, "source": "plugin"},
    "recipe": {"name": "potions", "sha256": "1" * 64},
}

WIDTH, HEIGHT = 20, 13


def _png_of(width: int, height: int, depth: int, colour_type: int, row: bytes, chunks: "list[tuple[bytes, bytes]]" = ()) -> bytes:  # type: ignore[assignment]
    """A PNG written by hand: the header, the given chunks, then the same row of pixels height times."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, depth, colour_type, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + b"".join(chunk(kind, data) for kind, data in chunks) + chunk(b"IDAT", zlib.compress((b"\x00" + row) * height)) + chunk(b"IEND", b"")


class ZlibWith:
    """zlib as a module sees it, with a decompressobj of its own to watch how much is unpacked."""

    def __init__(self, decompressobj: "Callable[[], object]") -> None:
        self.decompressobj = decompressobj

    def __getattr__(self, name: str) -> object:
        return getattr(zlib, name)


def deep_png(width: int, height: int) -> bytes:
    """A PNG with 16 bits for each colour."""
    return _png_of(width, height, 16, 2, b"\x12\x34\x56\x78\x9a\xbc" * width)


def grey_png(width: int, height: int, level: int, chunks: "list[tuple[bytes, bytes]]" = ()) -> bytes:  # type: ignore[assignment]
    """A PNG of one grey, 8 bits, with the given colour chunks."""
    return _png_of(width, height, 8, 0, bytes([level]) * width, chunks)


def gradient(width: int = WIDTH, height: int = HEIGHT) -> Picture:
    """A picture in which no two neighbours are the same, so that a pixel that moved is seen."""
    return Picture(width, height, b"".join(bytes((x * 11 % 256, y * 17 % 256, (x + y) * 5 % 256, 255)) for y in range(height) for x in range(width)))


def box(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"type": "rectangle", "x0": x0, "y0": y0, "x1": x1, "y1": y1}


def stroke(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"type": "line", "x0": x0, "y0": y0, "x1": x1, "y1": y1}


def at(mask: bytes, width: int, x: int, y: int) -> int:
    return mask[y * width + x]


class Mask(unittest.TestCase):
    def test_a_box_is_white_inside_and_black_outside(self) -> None:
        mask = fix.mask_of(21, 11, [box(0.25, 0.2, 0.75, 0.8)], grow=0, feather=0)  # pixels 5..15 across and 2..8 down
        white = {(x, y) for y in range(11) for x in range(21) if at(mask, 21, x, y) == 255}
        self.assertEqual(white, {(x, y) for x in range(5, 16) for y in range(2, 9)})
        self.assertEqual(set(mask), {0, 255})

    def test_grow_makes_it_larger_by_that_many_pixels_all_round(self) -> None:
        mask = fix.mask_of(21, 21, [box(0.5, 0.5, 0.5, 0.5)], grow=3, feather=0)
        self.assertEqual((at(mask, 21, 10, 10), at(mask, 21, 13, 10), at(mask, 21, 7, 10), at(mask, 21, 10, 13), at(mask, 21, 10, 7)), (255,) * 5)
        self.assertEqual((at(mask, 21, 14, 10), at(mask, 21, 6, 10), at(mask, 21, 10, 14), at(mask, 21, 10, 6)), (0,) * 4)

    def test_the_feather_falls_off_from_white_to_black_beyond_the_grown_part(self) -> None:
        mask = fix.mask_of(41, 11, [box(0.5, 0.5, 0.5, 0.5)], grow=2, feather=4)  # the point is at x 20
        row = [at(mask, 41, x, 5) for x in range(20, 28)]
        self.assertEqual(row[:3], [255, 255, 255])  # 0, 1, 2 pixels away
        self.assertEqual(row[6], 0)  # 6 pixels away is the end of the feather
        self.assertEqual(row[3:6], sorted(row[3:6], reverse=True))
        self.assertTrue(all(0 < value < 255 for value in row[3:6]))

    def test_a_line_is_a_stroke_and_not_the_box_round_it(self) -> None:
        mask = fix.mask_of(21, 21, [stroke(0, 0, 1, 1)], grow=1, feather=0)
        self.assertEqual((at(mask, 21, 10, 10), at(mask, 21, 0, 0), at(mask, 21, 20, 20)), (255, 255, 255))
        self.assertEqual((at(mask, 21, 20, 0), at(mask, 21, 0, 20), at(mask, 21, 15, 5)), (0, 0, 0))

    def test_what_goes_over_the_border_is_cut_off(self) -> None:
        mask = fix.mask_of(10, 10, [box(0.9, 0.9, 1, 1)], grow=30, feather=10)
        self.assertEqual(len(mask), 100)
        self.assertEqual(at(mask, 10, 0, 0), 255)

    def test_a_mark_that_is_all_outside_the_picture_leaves_nothing(self) -> None:
        self.assertEqual(set(fix.mask_of(10, 10, [box(1.5, 1.5, 2, 2)], grow=0, feather=0)), {0})
        self.assertEqual(set(fix.mask_of(10, 10, [box(-2, -2, -1, -1)], grow=3, feather=2)), {0})

    def test_a_mark_that_is_partly_outside_is_the_part_that_is_inside(self) -> None:
        mask = fix.mask_of(10, 10, [box(0.5, 0.5, 2, 2)], grow=0, feather=0)
        self.assertEqual(at(mask, 10, 9, 9), 255)
        self.assertEqual(at(mask, 10, 4, 4), 0)

    def test_the_larger_of_two_marks_counts(self) -> None:
        mask = fix.mask_of(21, 5, [box(0, 0.5, 0, 0.5), box(0.1, 0.5, 0.5, 0.5)], grow=0, feather=0)
        self.assertEqual([at(mask, 21, x, 2) for x in (0, 1, 2, 3, 10, 11)], [255, 0, 255, 255, 255, 0])

    def test_grow_and_feather_cannot_be_negative(self) -> None:
        with self.assertRaises(FixError):
            fix.mask_of(5, 5, [box(0, 0, 1, 1)], grow=-1)

    def test_the_mask_picture_is_white_where_to_change_and_clear_there_too(self) -> None:
        picture = fix.mask_picture(bytes([255, 0, 100]), 3, 1)
        self.assertEqual(picture.pixels, b"\xff\xff\xff\x00" + b"\x00\x00\x00\xff" + b"\x64\x64\x64\x9b")


class Composition(unittest.TestCase):
    def test_outside_the_mask_every_pixel_is_the_originals_and_inside_it_is_the_new_ones(self) -> None:
        original, made = gradient(), solid(GREEN, WIDTH, HEIGHT)
        mask = fix.mask_of(WIDTH, HEIGHT, [box(0.3, 0.3, 0.6, 0.6)], grow=1, feather=3)
        done = fix.compose(original, made, mask)
        for place, value in enumerate(mask):
            pixel = done.pixels[place * 4 : place * 4 + 4]
            if value == 0:
                self.assertEqual(pixel, original.pixels[place * 4 : place * 4 + 4], place)
            elif value == 255:
                self.assertEqual(pixel, GREEN, place)
        self.assertIn(0, mask)
        self.assertIn(255, mask)
        self.assertTrue(any(0 < value < 255 for value in mask))

    def test_in_the_feather_the_two_are_mixed_and_the_alpha_stays_the_originals(self) -> None:
        original = Picture(2, 1, b"\x00\x00\x00\x80" + b"\x00\x00\x00\xff")
        made = Picture(2, 1, b"\xff\xff\xff\xff" * 2)
        done = fix.compose(original, made, bytes([128, 255]))
        self.assertEqual(done.pixels[:4], b"\x80\x80\x80\x80")
        self.assertEqual(done.pixels[4:], b"\xff\xff\xff\xff")

    def test_a_picture_of_another_size_is_refused(self) -> None:
        with self.assertRaises(FixError):
            fix.compose(gradient(), solid(GREEN, WIDTH, HEIGHT + 8), bytes(WIDTH * HEIGHT))

    def test_sides_that_are_not_multiples_of_eight_are_padded_with_the_edge_and_the_mask_with_black(self) -> None:
        original = gradient()
        mask = bytes([255]) * (WIDTH * HEIGHT)
        flat, flat_mask = fix.pad(original, mask)
        self.assertEqual((flat.width, flat.height, len(flat_mask)), (24, 16, 24 * 16))
        self.assertEqual(pictures.crop(flat, 0, 0, WIDTH, HEIGHT), original)
        self.assertEqual(flat.pixels[(WIDTH) * 4 : (WIDTH + 1) * 4], original.pixels[(WIDTH - 1) * 4 : WIDTH * 4])
        self.assertEqual((at(flat_mask, 24, 19, 12), at(flat_mask, 24, 20, 0), at(flat_mask, 24, 0, 13)), (255, 0, 0))

    def test_a_picture_that_fits_is_left_alone(self) -> None:
        original = gradient(16, 8)
        self.assertEqual(fix.pad(original, bytes(128)), (original, bytes(128)))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.base, self.project, self.home = base, base / "game", base / "home"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        (self.project / "keepcool").mkdir(exist_ok=True)
        self.home.mkdir()
        for target, effect in (
            ("keepcool.fix.review.waiting", lambda *args, **options: []),
        ):
            patcher = mock.patch(target, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pages: "list[tuple]" = []

    def page(self, project: Path, round_name: str, **options: object) -> dict:
        self.pages.append((round_name, options))
        return {"url": "http://127.0.0.1:1/", "id": "p-1", "page_file": "x"}

    def open(self, **options: object) -> dict:
        return fix.open_picture(self.project, home=self.home, open_page=self.page, **options)  # type: ignore[arg-type]

    def round_of(self, name: str) -> dict:
        return rounds.read(self.project / "keepcool" / "rounds" / name)


class Opening(Case):
    def put(self, name: str, content: "bytes | None" = None) -> Path:
        path = self.art / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content or png())
        return path

    def test_a_file_that_nobody_knows_has_the_origin_file_and_the_family_fix(self) -> None:
        self.put("lamp-3.png", png(GREEN))
        opened = self.open(image=str(self.art / "lamp-3.png"))
        document = self.round_of(opened["round"])
        self.assertEqual((document["kind"], document["family"], opened["round"]), ("verdict", "fix", "fix-01"))
        item = document["items"][0]
        self.assertEqual((item["subject"], item["origin"]["from"], item["origin"]["path"]), ("lamp", "file", "art/lamp-3.png"))
        self.assertEqual((self.project / "keepcool" / "rounds" / "fix-01" / item["file"]).read_bytes(), png(GREEN))

    def test_the_page_is_opened_with_a_title_and_a_lead_that_ask_to_mark_it(self) -> None:
        self.put("lamp.png")
        opened = self.open(image=str(self.art / "lamp.png"), title="The lamp")
        self.assertEqual((opened["url"], opened["id"]), ("http://127.0.0.1:1/", "p-1"))
        round_name, options = self.pages[0]
        self.assertEqual((round_name, options["title"]), ("fix-01", "The lamp"))
        self.assertIn("almost", options["lead"])

    def test_a_file_that_is_an_item_of_a_round_has_the_origin_that_item_has(self) -> None:
        self.put("source/potion.png", png(GREEN))
        formats.write(self.art / "source" / "sources.json", "sources", {"items": [{"id": "potion", "subject": "red potion", "family": "potions", "file": "potion.png", "origin": COMFY_ORIGIN}]})
        rounds.create(self.project, kind="choose", source={"folder": "art/source"}, family="potions")
        self.put("copy.png", png(GREEN))
        opened = self.open(image=str(self.art / "copy.png"))
        item = self.round_of(opened["round"])["items"][0]
        self.assertEqual((self.round_of(opened["round"])["family"], item["subject"]), ("potions", "red potion"))
        self.assertEqual((item["origin"]["prompt"], item["origin"]["seed"], item["origin"]["workflow"]["name"]), ("a red potion, flat colours", 7, "text-to-image"))

    def approve(self, **more: object) -> None:
        self.put("approved/potions/red-potion/item.png", png(RED))
        entry = {
            "id": "potions/red-potion", "family": "potions", "subject": "red potion", "type": "image", "round": "potions-01", "item": "potion",
            "files": {"file": "art/approved/potions/red-potion/item.png"}, "origin": COMFY_ORIGIN, "approved": "2026-01-31T09:30:00Z", "product": None, **more,
        }
        formats.write(self.project / "keepcool" / "registry.json", "registry", {"approved": [entry]})

    def test_an_approved_item_brings_its_origin_subject_and_family(self) -> None:
        self.approve()
        opened = self.open(approved="potions/red-potion")
        document = self.round_of(opened["round"])
        self.assertEqual((document["family"], document["items"][0]["subject"], document["items"][0]["origin"]["seed"]), ("potions", "red potion", 7))

    def test_an_approved_file_given_as_an_image_is_found_in_the_registry(self) -> None:
        self.approve()
        opened = self.open(image=str(self.art / "approved" / "potions" / "red-potion" / "item.png"))
        self.assertEqual(self.round_of(opened["round"])["items"][0]["origin"]["workflow"]["name"], "text-to-image")

    def test_an_approved_animation_is_opened_with_its_frames(self) -> None:
        self.put("approved/walk/001.png", png(RED))
        self.put("approved/walk/002.png", png(GREEN))
        self.approve(type="animation", subject="walk", id="potions/walk", files={"frames": [{"file": "art/approved/walk/001.png", "ms": 80}, {"file": "art/approved/walk/002.png", "ms": 120}]})
        opened = self.open(approved="potions/walk")
        item = self.round_of(opened["round"])["items"][0]
        self.assertEqual((item["type"], [frame["ms"] for frame in item["frames"]]), ("animation", [80, 120]))

    def test_an_item_that_is_not_in_the_registry_is_refused(self) -> None:
        with self.assertRaises(FixError) as caught:
            self.open(approved="nothing")
        self.assertIn("nothing", str(caught.exception))

    def test_a_picture_outside_the_project_is_refused_and_nothing_is_made(self) -> None:
        elsewhere = self.base / "elsewhere.png"
        elsewhere.write_bytes(png())
        with self.assertRaises(FixError) as caught:
            self.open(image=str(elsewhere))
        self.assertIn("outside the project", str(caught.exception))
        self.assertFalse((self.project / "keepcool" / "rounds").exists())

    def test_a_link_is_refused(self) -> None:
        self.put("real.png")
        link_to(self.art / "real.png", self.art / "link.png")
        with self.assertRaises(FixError) as caught:
            self.open(image=str(self.art / "link.png"))
        self.assertIn("link", str(caught.exception))

    def test_a_folder_that_is_a_link_is_refused_too(self) -> None:
        self.put("real/one.png")
        link_to(self.art / "real", self.art / "alias")
        with self.assertRaises(FixError):
            self.open(image=str(self.art / "alias" / "one.png"))

    def test_a_thing_that_is_not_a_picture_is_refused(self) -> None:
        (self.art / "notes.png").write_text("not a picture", encoding="utf-8")
        with self.assertRaises(FixError) as caught:
            self.open(image=str(self.art / "notes.png"))
        self.assertIn("not a picture", str(caught.exception))

    def test_a_file_that_is_not_there_and_a_folder_are_refused(self) -> None:
        for name in ("missing.png", "."):
            with self.subTest(name=name), self.assertRaises(FixError):
                self.open(image=str(self.art / name))

    def test_one_picture_is_asked_for(self) -> None:
        with self.assertRaises(FixError):
            self.open()
        with self.assertRaises(FixError):
            self.open(image="a.png", approved="b")

    def test_an_approved_item_with_a_large_picture_keeps_it_when_it_is_opened(self) -> None:
        self.put("approved/large.png", png(GREEN, 8, 8))
        self.approve(files={"file": "art/approved/potions/red-potion/item.png", "large": "art/approved/large.png"})
        opened = self.open(approved="potions/red-potion")
        folder = self.project / "keepcool" / "rounds" / opened["round"]
        item = self.round_of(opened["round"])["items"][0]
        self.assertEqual((folder / item["large"]).read_bytes(), png(GREEN, 8, 8))

    def test_a_file_that_a_round_knows_with_its_large_picture_is_opened_with_it(self) -> None:
        self.put("source/potion.png", png(GREEN))
        self.put("source/big.png", png(RED, 8, 8))
        formats.write(self.art / "source" / "sources.json", "sources", {"items": [{"id": "potion", "subject": "red potion", "family": "potions", "file": "potion.png", "large": "big.png", "origin": COMFY_ORIGIN}]})
        rounds.create(self.project, kind="choose", source={"folder": "art/source"}, family="potions")
        self.put("copy.png", png(GREEN))
        opened = self.open(image=str(self.art / "copy.png"))
        item = self.round_of(opened["round"])["items"][0]
        self.assertEqual((self.project / "keepcool" / "rounds" / opened["round"] / item["large"]).read_bytes(), png(RED, 8, 8))

    def test_names_in_a_round_that_lead_outside_it_are_not_read(self) -> None:
        folder = self.project / "keepcool" / "rounds" / "x-01"
        folder.mkdir(parents=True)
        (self.project / "secret.png").write_bytes(png())
        for name in ("//server/share/a.png", "C:/Windows/win.ini", "../../../secret.png", "/etc/passwd", 5):
            with self.subTest(name=name), self.assertRaises(ValueError):
                fix._round_file(folder, name)


if __name__ == "__main__":
    unittest.main()


class Fake(FakeComfy):
    """The fake server, saving a picture as large as the one that was uploaded for the retouch."""

    colour = GREEN
    resize: "tuple[int, int] | None" = None

    def _run(self, kind: str, node: dict, job: str) -> "dict | None":
        found = super()._run(kind, node, job)
        if found and kind == "SaveImage":
            sent = [content for (place, _, name), content in self.files.items() if place == "input" and name.startswith("image")]
            size = self.resize or (lambda picture: (picture.width, picture.height))(pictures.read(sent[-1]))
            image = found["images"][0]
            self.files[("output", image["subfolder"], image["filename"])] = png(self.colour, *size)
        return found


class Voted(Case):
    """A voted round with one picture that is almost right, and a fake ComfyUI to draw it again."""

    MARK = box(0.3, 0.3, 0.6, 0.6)

    def setUp(self) -> None:
        super().setUp()
        for name, node in (("TextNode", TEXT_NODE), ("LoadMask", MASK_NODE)):
            patch = mock.patch.dict(fake_comfy.NODES, {name: node})
            patch.start()
            self.addCleanup(patch.stop)
        self.fake = Fake()
        self.addCleanup(self.fake.stop)
        self.started, self.stopped, self.ended_by_down = False, [], None
        for target, effect in (
            ("keepcool.fix.server.ensure", self.ensure),
            ("keepcool.fix.server.wait_until_free", lambda *args, **options: {"free": True, "waited_s": 0.0, "why": None}),
            ("keepcool.fix.server.stop", lambda *args, **options: self.stopped.append(args) or {"stopped": True}),
        ):
            patcher = mock.patch(target, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)
        workflows = self.project / "keepcool" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "retouch.json").write_text(json.dumps(RETOUCH), encoding="utf-8")
        self.original = gradient()
        self.said: "list[str]" = []

    def ensure(self, home: object = None, **options: object) -> "tuple[Comfy, bool]":
        if self.ended_by_down:
            raise server.ServerError(self.ended_by_down)
        return Comfy(self.fake.address, poll_s=0.02, settle_s=0.05, lost_polls=2, lost_s=0.2, down_s=2.0, request_s=5), self.started

    def make_round(self, origin: "dict | None" = None, marks: "list[dict] | None" = None, choice: str = "almost", **item: object) -> str:
        """Round potions-01 with one item, answered and collected."""
        source = self.art / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "potion.png").write_bytes(pictures.write_png(self.original))
        entry = {"id": "potion", "subject": "red potion", "family": "potions", "file": "potion.png", "origin": COMFY_ORIGIN if origin is None else origin, **item}
        formats.write(source / "sources.json", "sources", {"items": [entry]})
        folder = rounds.create(self.project, kind="verdict", source={"folder": "art/source"}, family="potions")
        fix._restore_origins(self.project, folder, {"potion": entry["origin"]})  # as a round made by a command or ComfyUI has them
        answer = {"id": "potion", "choice": choice}
        if choice == "almost":
            answer["almost"] = {"marks": [self.MARK] if marks is None else marks, "text": "the neck is too wide", "reasons": ["shape"]}
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "verdict", "items": [answer]}})
        votes.write(self.project, folder)
        return folder.name

    def retouch(self, round_name: str = "potions-01", images: int = 1, **options: object) -> dict:
        options.setdefault("home", self.home)
        options.setdefault("say", self.said.append)
        options.setdefault("confirmed", True)
        return fix.retouch(self.project, round_name, "potion", images, **options)  # type: ignore[arg-type]

    def refused(self, *words: str, **options: object) -> None:
        with self.assertRaises(FixError) as caught:
            self.retouch(**options)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual(self.fake.history, {}, "nothing was sent")

    def sent(self) -> "list[dict]":
        return [entry["prompt"][2] for entry in sorted(self.fake.history.values(), key=lambda entry: entry["prompt"][0])]

class Retouch(Voted):
    def test_the_marked_part_is_drawn_again_and_the_rest_is_the_original_pixel_for_pixel(self) -> None:
        self.make_round()
        done = self.retouch(seed=100, grow=1, feather=2)
        self.assertEqual((done["round"], done["corrects"], done["made"], done["asked"]), ("potions-02", "potions-01", 1, 1))
        mask = fix.mask_of(WIDTH, HEIGHT, [self.MARK], 1, 2)
        item = self.round_of("potions-02")["items"][0]
        result = pictures.read((self.project / "keepcool" / "rounds" / "potions-02" / item["file"]).read_bytes())
        for place, value in enumerate(mask):
            pixel = result.pixels[place * 4 : place * 4 + 4]
            if value == 0:
                self.assertEqual(pixel, self.original.pixels[place * 4 : place * 4 + 4], place)
            elif value == 255:
                self.assertEqual(pixel[:3], GREEN[:3], place)
        self.assertIn(0, mask)
        self.assertIn(255, mask)

    def test_the_picture_and_the_mask_are_uploaded_and_the_workflow_has_their_names(self) -> None:
        self.make_round()
        self.retouch(seed=100, prompt="blue glass, a red potion", negative="blurry", denoise=0.5)
        uploaded = {name: content for (place, _, name), content in self.fake.files.items() if place == "input"}
        self.assertEqual(sorted(uploaded), ["image.png", "mask.png"])
        image, mask = pictures.read(uploaded["image.png"]), pictures.read(uploaded["mask.png"])
        self.assertEqual((image.width, image.height, mask.width, mask.height), (24, 16, 24, 16), "padded to a multiple of 8")
        self.assertEqual(pictures.crop(image, 0, 0, WIDTH, HEIGHT), self.original)
        self.assertEqual(set(mask.pixels[0::4]) | set(mask.pixels[1::4]), set(mask.pixels[2::4]) | set(mask.pixels[0::4]))
        self.assertTrue(all(mask.pixels[place + 3] == 255 - mask.pixels[place] for place in range(0, len(mask.pixels), 4)))
        workflow = self.sent()[0]
        self.assertEqual((workflow["4"]["inputs"]["image"], workflow["5"]["inputs"]["image"]), ("image.png", "mask.png"))
        self.assertEqual((workflow["2"]["inputs"]["text"], workflow["3"]["inputs"]["text"]), ("a red potion, flat colours, blue glass", "photo, blurry"))
        sampler = workflow["6"]["inputs"]
        self.assertEqual((sampler["seed"], sampler["denoise"], sampler["steps"], sampler["cfg"]), (100, 0.5, 5, 7))
        self.assertEqual(workflow["1"]["inputs"]["ckpt_name"], "alpha.safetensors")

    def test_a_try_whose_answer_is_lost_is_looked_for_and_never_sent_again(self) -> None:
        self.make_round()
        post, sends = Comfy._post, []

        def losing(client: Comfy, path: str, *arguments: object, **options: object) -> object:
            answer = post(client, path, *arguments, **options)  # type: ignore[arg-type]
            if path != "/prompt":
                return answer
            sends.append(path)
            raise Unreachable("the connection was cut")

        with mock.patch.object(Comfy, "_post", losing), mock.patch.object(Comfy, "_queued_anyway", lambda *arguments: False):
            done = self.retouch(images=2, seed=50)
        self.assertEqual((len(sends), len(self.fake.history), done["made"]), (2, 2, 2))

    def test_whole_words_are_used_instead_of_the_ones_it_was_made_with(self) -> None:
        self.make_round()
        self.assertEqual(fix.show(self.project, "potions-01", self.home)["items"][0]["words"], {"prompt": "a red potion, flat colours", "negative": "photo"})
        self.retouch(seed=100, whole_prompt=" a green potion, flat colours ", whole_negative="red")
        workflow = self.sent()[0]
        self.assertEqual((workflow["2"]["inputs"]["text"], workflow["3"]["inputs"]["text"]), ("a green potion, flat colours", "red"))
        origin = self.round_of("potions-02")["items"][0]["origin"]
        self.assertEqual((origin["prompt"], origin["negative"]), ("a green potion, flat colours", "red"))

    def test_whole_words_that_are_empty_or_given_with_words_to_add_are_refused(self) -> None:
        self.make_round()
        self.refused("empty", whole_prompt="  ")
        self.refused("not both", prompt="green", whole_prompt="a green potion")
        self.refused("not both", negative="red", whole_negative="photo")

    def test_n_pictures_have_n_seeds_and_become_the_new_candidates_next_to_what_it_was(self) -> None:
        self.make_round()
        done = self.retouch(images=3, seed=50)
        self.assertEqual((done["made"], done["asked"], done["at_most"], done["seeds"]), (3, 3, 4, [50, 51, 52]))
        self.assertEqual([each["inputs"]["seed"] for each in (workflow["6"] for workflow in self.sent())], [50, 51, 52])
        document = self.round_of("potions-02")
        self.assertEqual((document["corrects"], document["kind"], [item["id"] for item in document["items"]]), ("potions-01", "verdict", ["potion", "potion-2", "potion-3"]))
        for item in document["items"]:
            self.assertEqual((item["subject"], item["before"]["round"], item["before"]["almost"]["marks"]), ("red potion", "potions-01", [self.MARK]))
            self.assertNotIn("title", item)  # the page shows the subject, with the seed below it
            self.assertEqual((self.project / "keepcool" / "rounds" / "potions-02" / item["before"]["file"]).read_bytes(), pictures.write_png(self.original))

    def test_the_origin_says_how_it_was_made_and_from_what(self) -> None:
        self.make_round()
        self.retouch(seed=9, denoise=0.7, grow=2, feather=3)
        origin = self.round_of("potions-02")["items"][0]["origin"]
        self.assertEqual((origin["seed"], origin["workflow"]["name"], origin["subject"], origin["recipe"]["name"]), (9, "retouch", "red potion", "potions"))
        self.assertEqual(origin["retouch"], {"round": "potions-01", "item": "potion", "denoise": 0.7, "grow": 2, "feather": 3, "marks": [self.MARK], "corrected": 7})
        self.assertEqual(origin["parameters"]["denoise"], 0.7)

    def test_without_a_seed_the_seeds_are_different_ones(self) -> None:
        self.make_round()
        done = self.retouch(images=4)
        self.assertEqual(len(set(done["seeds"])), 4)

    def test_a_picture_that_comes_back_in_another_size_is_not_put_together_with_the_original(self) -> None:
        self.make_round()
        self.fake.resize = (8, 8)
        with self.assertRaises(FixError) as caught:
            self.retouch(images=2)
        self.assertIn("8 by 8", str(caught.exception))
        self.assertEqual(sorted((self.project / "keepcool" / "rounds").iterdir())[-1].name, "potions-01")

    def test_a_try_that_says_whose_it_is_does_not_take_the_place_of_another_item(self) -> None:
        self.make_round()
        folder = self.art / "new"
        folder.mkdir()
        (folder / "a.png").write_bytes(png())
        formats.write(folder / "sources.json", "sources", {"items": [{"id": "potion-2", "subject": "red potion", "family": "potions", "file": "a.png", "candidate_of": "nothing"}]})
        with self.assertRaises(rounds.RoundError):
            rounds.create(self.project, kind="verdict", source={"folder": "art/new"}, family="potions", corrects="potions-01")

    def test_the_server_is_left_running_by_default_and_stopped_if_asked_when_this_run_started_it(self) -> None:
        self.make_round()
        self.started = True
        self.assertTrue(self.retouch(seed=1)["server"]["left_running"])
        self.assertEqual(self.stopped, [])

    def test_stop_server_stops_it_only_if_this_run_started_it(self) -> None:
        self.make_round()
        self.retouch(seed=1, keep_server=False)
        self.assertEqual(self.stopped, [])
        self.started = True
        done = self.retouch(seed=2, keep_server=False)
        self.assertEqual(len(self.stopped), 1)
        self.assertFalse(done["server"]["left_running"])

    def test_the_number_of_pictures_is_from_1_to_4(self) -> None:
        self.make_round()
        for images in (0, 5, -1, True, 2.5):
            with self.subTest(images=images):
                self.refused("1 to 4", images=images)

    def test_a_round_that_was_not_collected_yet_is_refused_and_told_what_to_do(self) -> None:
        self.make_round()
        (self.project / "keepcool" / "votes" / "potions-01.json").unlink()
        with mock.patch("keepcool.fix.review.waiting", return_value=[{"round": "potions-01"}]):
            self.refused("review collect")
        self.refused("not been answered")

    def test_an_item_that_is_not_marked_is_refused(self) -> None:
        self.make_round(choice="like")
        self.refused("not marked")

    def test_an_item_that_is_not_in_the_round_is_refused(self) -> None:
        self.make_round()
        with self.assertRaises(FixError):
            fix.retouch(self.project, "potions-01", "other", 1, confirmed=True, home=self.home)

    def test_almost_with_no_mark_cannot_be_retouched(self) -> None:
        self.make_round(marks=[])
        self.refused("no mark")

    def test_marks_that_leave_nothing_of_the_picture_are_refused(self) -> None:
        self.make_round(marks=[box(0.51, 0.51, 0.52, 0.52)])  # between two pixels of a picture that is 20 by 13
        self.refused("nothing of the picture", grow=0, feather=0)

    def test_a_picture_that_was_not_drawn_by_comfyui_is_refused(self) -> None:
        self.make_round(origin={"from": "file", "path": "art/a.png"})
        self.refused("not drawn by ComfyUI")

    def test_an_item_whose_large_version_is_not_in_the_round_any_more_is_refused(self) -> None:
        self.make_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        document = rounds.read(folder)
        document["items"][0]["large"] = "images/potion-large.png"
        formats.write(folder / "round.json", "round", document)
        self.refused("large")

    def test_an_animation_is_refused(self) -> None:
        self.make_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        document = rounds.read(folder)
        document["items"][0]["frames"] = [{"file": document["items"][0].pop("file"), "ms": 80}]
        formats.write(folder / "round.json", "round", document)
        self.refused("animation")

    def test_comfyui_that_is_down_is_told_in_plain_words(self) -> None:
        self.make_round()
        self.ended_by_down = "nothing listens on port 8188"
        self.refused("ComfyUI", "8188")
        self.assertFalse((self.project / "keepcool" / "rounds" / "potions-02").exists())

    def test_a_checkpoint_the_server_does_not_have_is_told_before_anything_is_sent(self) -> None:
        self.make_round(origin={**COMFY_ORIGIN, "parameters": {**COMFY_ORIGIN["parameters"], "checkpoint": "gamma.safetensors"}})
        self.refused("gamma.safetensors")
        self.assertEqual([name for (place, _, name) in self.fake.files if place == "input"], [], "nothing was uploaded")

    def test_a_retouch_workflow_without_a_title_is_refused(self) -> None:
        self.make_round()
        broken = copy.deepcopy(RETOUCH)
        broken["5"]["_meta"]["title"] = "other"
        (self.project / "keepcool" / "workflows" / "retouch.json").write_text(json.dumps(broken), encoding="utf-8")
        self.refused("mask")

    def test_a_job_that_the_server_refuses_makes_no_round(self) -> None:
        self.make_round()
        self.fake.refuse = {"type": "prompt_outputs_failed_validation", "message": "refused", "details": "", "extra_info": {}}
        with self.assertRaises(FixError) as caught:
            self.retouch()
        self.assertIn("no picture was made", str(caught.exception))
        self.assertFalse((self.project / "keepcool" / "rounds" / "potions-02").exists())

    def test_the_command_prints_json_and_refuses_with_one_line(self) -> None:
        self.make_round()
        out, err = io.StringIO(), io.StringIO()
        arguments = ["retouch", "--project", str(self.project), "--round", "potions-01", "--item", "potion", "--images", "9", "--home", str(self.home)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fix.main(arguments)
        self.assertEqual((code, out.getvalue()), (1, ""))
        self.assertIn("1 to 4", err.getvalue())
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fix.main([*arguments[:-3], "1", "--seed", "5", "--yes-from-person", "--home", str(self.home)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["round"], "potions-02")


class Hardening(Voted):
    def test_the_id_of_an_item_that_is_not_a_name_stays_out_of_the_paths_of_a_retouch(self) -> None:
        name = self.make_round()
        evil = "../../evil"
        for path in (self.project / "keepcool" / "rounds" / name / "round.json", self.project / "keepcool" / "votes" / f"{name}.json"):
            path.write_text(path.read_text(encoding="utf-8").replace('"id": "potion"', f'"id": "{evil}"'), encoding="utf-8")
        with self.assertRaises(FixError):
            fix.retouch(self.project, name, evil, 1, confirmed=True, home=self.home, say=self.said.append)
        self.assertEqual(self.fake.history, {})
        self.assertEqual(list((self.project / "keepcool" / "generated").glob("evil*")), [])

    def test_ctrl_c_while_a_job_is_followed_takes_it_out_of_the_queue(self) -> None:
        self.make_round()
        cancelled: "list[str]" = []
        with mock.patch.object(Comfy, "wait", side_effect=KeyboardInterrupt), mock.patch.object(Comfy, "cancel", side_effect=lambda job: cancelled.append(job) or "removed"):
            with self.assertRaises(KeyboardInterrupt):
                self.retouch(seed=100)
        self.assertEqual(len(cancelled), 1)

    def test_of_what_a_job_saved_the_picture_of_the_node_titled_save_is_the_one_that_counts(self) -> None:
        from keepcool import generate

        saved = [Saved("6", "debug-mask", "mask_00001_.png", "", "output"), Saved("7", "save", "x_00001_.png", "", "output")]
        self.assertEqual(generate.picture_to_keep(saved).filename, "x_00001_.png")
        self.assertEqual(generate.picture_to_keep(saved[:1]).filename, "mask_00001_.png")


class Showing(Voted):
    def show(self) -> dict:
        return fix.show(self.project, "potions-01", self.home)

    def test_the_marks_are_told_in_pixels_with_the_words_and_how_it_can_be_corrected(self) -> None:
        self.make_round(marks=[box(0.25, 0.5, 0.75, 1), stroke(0.5, 0, 0.5, 1)])
        one = self.show()["items"][0]
        self.assertEqual((one["id"], one["size"], one["text"], one["reasons"], one["how"]), ("potion", [20, 13], "the neck is too wide", ["shape"], "retouch"))
        self.assertEqual(one["marks"][0], {"type": "rectangle", "box": [4, 6, 15, 12]})
        self.assertEqual(one["marks"][1]["box"], [5, 0, 14, 12], "a line is its box with some room round it")
        self.assertEqual((one["marks"][1]["from"], one["marks"][1]["to"]), ([10, 0], [10, 12]))
        self.assertTrue(Path(one["marked"]).is_file())
        self.assertTrue(one["marked"].endswith("potions-01\\marked\\potion.png") or one["marked"].endswith("potions-01/marked/potion.png"))

    def test_only_what_was_marked_almost_is_told(self) -> None:
        self.make_round(choice="like")
        self.assertEqual(self.show()["items"], [])

    def test_comfyui_without_a_mark_is_redone(self) -> None:
        self.make_round(marks=[])
        self.assertEqual(self.show()["items"][0]["how"], "redo")

    def test_comfyui_without_a_retouch_workflow_that_fits_is_redone_and_says_why(self) -> None:
        self.make_round()
        (self.project / "keepcool" / "workflows" / "retouch.json").write_text(json.dumps({"1": RETOUCH["1"]}), encoding="utf-8")
        one = self.show()["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("retouch", one["why"])

    def test_a_large_version_without_the_numbers_of_its_reduction_is_redone_and_says_why(self) -> None:
        (self.art / "source").mkdir(parents=True)
        (self.art / "source" / "potion-large.png").write_bytes(pictures.write_png(self.original))
        self.make_round(large="potion-large.png")
        one = self.show()["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("numbers of how it was made small", one["why"])

    def test_a_command_of_the_project_is_told_with_what_it_runs(self) -> None:
        self.make_round(origin={"from": "command", "run": ["python", "draw.py", "--size", "16"], "name": "icons"})
        one = self.show()["items"][0]
        self.assertEqual((one["how"], one["command"]), ("command", {"name": "icons", "run": ["python", "draw.py", "--size", "16"]}))

    def test_a_file_nobody_knows_is_a_file(self) -> None:
        self.make_round(origin={"from": "file", "path": "art/a.png"})
        self.assertEqual(self.show()["items"][0]["how"], "file")

    def test_a_round_that_was_not_collected_is_refused(self) -> None:
        self.make_round()
        (self.project / "keepcool" / "votes" / "potions-01.json").unlink()
        with self.assertRaises(FixError):
            self.show()

    def test_a_round_that_is_not_there_is_refused(self) -> None:
        with self.assertRaises(FixError):
            fix.show(self.project, "nothing-01", self.home)



class Corrections(Voted):
    """Things a retouch must tell, or refuse in words, before it sends anything."""

    def test_a_retouch_on_the_machine_over_there_does_not_wait_for_the_card_of_this_one(self) -> None:
        self.make_round()
        with mock.patch("keepcool.fix.server.wait_until_free") as waited, mock.patch("keepcool.fix.remote.in_use", return_value=True), mock.patch("keepcool.fix.remote.ensure", side_effect=self.ensure):
            done = self.retouch(seed=5)
        self.assertEqual(done["made"], 1)
        waited.assert_not_called()

    def test_a_retouch_here_waits_for_the_card_first(self) -> None:
        self.make_round()
        with mock.patch("keepcool.fix.server.wait_until_free", return_value={"free": True, "waited_s": 0.0, "why": None}) as waited:
            self.assertEqual(self.retouch(seed=5)["made"], 1)
        waited.assert_called_once()

    def test_a_negative_that_is_not_text_is_refused_in_words_and_does_not_crash(self) -> None:
        for negative in (5, ["blurry"], {"a": 1}):
            with self.subTest(negative=negative):
                self.fake.history.clear()
                self.make_round(origin={**COMFY_ORIGIN, "negative": negative})
                fix.show(self.project, "potions-01", self.home)
                for options in ({"negative": "blurry"}, {"whole_negative": "blurry"}, {}):
                    with self.assertRaises(FixError):
                        self.retouch(**options)
                self.assertEqual(self.fake.history, {})
                for path in (self.project / "keepcool").glob("rounds/*"):
                    shutil.rmtree(path)
                for path in (self.project / "keepcool" / "votes").glob("*.json"):
                    path.unlink()

    def test_a_name_of_round_json_is_checked_as_text_before_anything_touches_the_disk(self) -> None:
        self.make_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        touched: "list[str]" = []

        def guarded(real):  # type: ignore[no-untyped-def]
            def check(path, *args, **options):  # type: ignore[no-untyped-def]
                if "server-x" in str(path):
                    touched.append(str(path))
                return real(path, *args, **options)

            return check

        names = ("//server-x/share/a.png", "\\\\server-x\\share\\a.png", "C:\\server-x\\win.ini", "../server-x.png", "")
        with mock.patch("os.stat", guarded(os.stat)), mock.patch("os.lstat", guarded(os.lstat)), mock.patch("os.path.realpath", guarded(os.path.realpath)), mock.patch("os.path.exists", guarded(os.path.exists)):
            for name in names:
                with self.subTest(name), self.assertRaises(FixError):
                    fix._file_of(folder, {"id": "potion", "file": name}, 0)
                with self.subTest(name, frames=True), self.assertRaises(FixError):
                    fix._file_of(folder, {"id": "potion", "frames": [{"file": name}]}, 0)
        self.assertEqual(touched, [])


class Several(Voted):
    """Rounds with several items that were almost right, and the correction of one of them."""

    def make_items(self, ids: "list[str]", large: "list[str]" = ()) -> str:
        source = self.art / "several"
        source.mkdir(parents=True, exist_ok=True)
        entries, answers = [], []
        for name in ids:
            (source / f"{name}.png").write_bytes(pictures.write_png(self.original))
            entry = {"id": name, "subject": f"subject of {name}", "family": "potions", "file": f"{name}.png", "origin": COMFY_ORIGIN}
            if name in large:
                (source / f"{name}-big.png").write_bytes(pictures.write_png(gradient(40, 26)))
                entry["large"] = f"{name}-big.png"
            entries.append(entry)
            answers.append({"id": name, "choice": "almost", "almost": {"marks": [self.MARK], "text": "wrong", "reasons": ["shape"]}})
        formats.write(source / "sources.json", "sources", {"items": entries})
        folder = rounds.create(self.project, kind="verdict", source={"folder": "art/several"}, family="potions")
        fix._restore_origins(self.project, folder, {name: COMFY_ORIGIN for name in ids})
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "verdict", "items": answers}})
        votes.write(self.project, folder)
        return folder.name

    def corrected_ids(self, name: str = "potions-02") -> "list[str]":
        return [item["id"] for item in self.round_of(name)["items"]]

    def test_retouching_one_of_two_items_that_were_almost_right_makes_the_round_of_that_one(self) -> None:
        self.make_items(["potion", "shield"])
        done = self.retouch(images=2, seed=5)
        self.assertEqual((done["made"], self.corrected_ids()), (2, ["potion", "potion-2"]))

    def test_a_new_try_never_takes_the_id_of_another_item_of_the_round(self) -> None:
        self.make_items(["potion", "potion-2"])
        done = self.retouch(images=2, seed=5)
        self.assertEqual((done["made"], self.corrected_ids()), (2, ["potion", "potion-3"]))
        for item in self.round_of("potions-02")["items"]:
            self.assertEqual(item["before"]["almost"]["text"], "wrong")
            before = (self.project / "keepcool" / "rounds" / "potions-02" / item["before"]["file"]).read_bytes()
            self.assertEqual(before, pictures.write_png(self.original))

    def test_the_id_of_sixty_characters_still_has_room_for_the_number_of_a_try(self) -> None:
        name = "a" * 60
        self.make_items([name])
        with mock.patch.object(Voted, "retouch", Voted.retouch):
            done = fix.retouch(self.project, "potions-01", name, 3, seed=5, confirmed=True, home=self.home, say=self.said.append)
        self.assertEqual(done["made"], 3)
        self.assertEqual(len(set(self.corrected_ids())), 3)

    def test_the_large_picture_of_an_item_is_not_overwritten_by_the_picture_of_an_item_named_like_it(self) -> None:
        art = self.art / "named"
        art.mkdir()
        (art / "potion.png").write_bytes(png(RED, 4, 4))
        (art / "potion-big.png").write_bytes(png(GREEN, 8, 8))
        (art / "potion-large.png").write_bytes(png(RED, 5, 5))
        for order in (["potion", "potion-large"], ["potion-large", "potion"]):
            entries = {
                "potion": {"id": "potion", "subject": "a", "family": "potions", "file": "potion.png", "large": "potion-big.png"},
                "potion-large": {"id": "potion-large", "subject": "b", "family": "potions", "file": "potion-large.png"},
            }
            formats.write(art / "sources.json", "sources", {"items": [entries[name] for name in order]})
            folder = rounds.create(self.project, kind="choose", source={"folder": "art/named"}, family="potions")
            items = {item["id"]: item for item in rounds.read(folder)["items"]}
            self.assertEqual((folder / items["potion"]["large"]).read_bytes(), png(GREEN, 8, 8), order)
            self.assertEqual((folder / items["potion-large"]["file"]).read_bytes(), png(RED, 5, 5), order)

    def test_without_the_yes_of_the_person_nothing_is_drawn(self) -> None:
        self.make_round()
        self.refused("yes-from-person", confirmed=False)

    def test_a_sixteen_bit_picture_is_refused_because_it_would_come_back_with_eight(self) -> None:
        import struct
        import zlib

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        row = b"\x00" + b"\x12\x34\x56\x78\x9a\xbc" * WIDTH
        deep = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 16, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * HEIGHT)) + chunk(b"IEND", b"")
        self.make_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        (folder / self.round_of("potions-01")["items"][0]["file"]).write_bytes(deep)
        self.refused("16 bits")

    def test_with_a_remote_set_the_machine_over_there_is_used_and_stopped_and_not_a_local_one(self) -> None:
        self.make_round()
        self.ended_by_down = "the local server must not be asked"
        stopped = []
        client = Comfy(self.fake.address, poll_s=0.02, settle_s=0.05, lost_polls=2, lost_s=0.2, down_s=2.0, request_s=5)
        with mock.patch("keepcool.fix.remote.in_use", return_value=True), mock.patch("keepcool.fix.remote.ensure", return_value=(client, True)), mock.patch("keepcool.generate.remote.in_use", return_value=True), mock.patch(
            "keepcool.generate.remote.stop", side_effect=lambda home: stopped.append(home) or {"server": {"stopped": True}}
        ):
            done = self.retouch(seed=1, keep_server=False)
        self.assertEqual((done["made"], len(stopped), self.stopped), (1, 1, []))


# Marks written by hand, many marks, a big mark, a picture named from another folder


def naive_mask(width: int, height: int, marks: "list[dict]", grow: int, feather: int) -> bytes:
    """What mask_of() did before it looked only at the pixels a mark can reach: every pixel of the box round each mark is asked how far it is."""
    mask = bytearray(width * height)
    reach = grow + feather
    for mark in fix._scaled(marks, width, height):
        x0, y0, x1, y1 = mark["x0"], mark["y0"], mark["x1"], mark["y1"]
        left, right, top, bottom = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        for y in range(max(0, math.floor(top - reach)), min(height - 1, math.ceil(bottom + reach)) + 1):
            for x in range(max(0, math.floor(left - reach)), min(width - 1, math.ceil(right + reach)) + 1):
                distance = math.hypot(max(left - x, 0, x - right), max(top - y, 0, y - bottom)) if mark["type"] == "rectangle" else fix._from_segment(x, y, x0, y0, x1, y1)
                if distance <= grow:
                    value = 255
                elif feather and distance < reach:
                    value = round(255 * (reach - distance) / feather)
                else:
                    continue
                mask[y * width + x] = max(mask[y * width + x], value)
    return bytes(mask)


class FastMask(unittest.TestCase):
    def test_the_mask_is_what_asking_every_pixel_gives_for_marks_of_every_sort(self) -> None:
        generator = random.Random(7)
        for _ in range(60):
            width, height = generator.randint(1, 40), generator.randint(1, 30)
            marks = [(box if generator.random() < 0.5 else stroke)(*sorted((generator.random(), generator.random()))[::generator.choice((1, -1))], *sorted((generator.random(), generator.random()))) for _ in range(generator.randint(1, 3))]
            marks += [box(0, 0, 0, 0), stroke(0, 0.5, 1, 0.5), stroke(0.5, 0, 0.5, 1)][: generator.randint(0, 3)]
            grow, feather = generator.randint(0, 6), generator.choice((0, 0, 1, 5))
            self.assertEqual(fix.mask_of(width, height, marks, grow, feather), naive_mask(width, height, marks, grow, feather), (width, height, marks, grow, feather))

    def test_a_mark_over_the_whole_of_a_large_picture_does_not_ask_every_pixel(self) -> None:
        with mock.patch.object(fix.math, "hypot", wraps=math.hypot) as asked:
            mask = fix.mask_of(2048, 2048, [box(0, 0, 1, 1)], 24, 12)
        self.assertEqual(set(mask), {255})
        self.assertLess(asked.call_count, 2048 * 2048 // 20)

    def test_a_long_line_asks_only_the_pixels_near_it(self) -> None:
        with mock.patch.object(fix, "_from_segment", wraps=fix._from_segment) as asked:
            mask = fix.mask_of(1000, 1000, [stroke(0, 0, 1, 1)], 10, 5)
        self.assertEqual((at(mask, 1000, 500, 500), at(mask, 1000, 900, 100)), (255, 0))
        self.assertLess(asked.call_count, 1000 * 1000 // 10)

    def test_many_strokes_of_every_slope_are_what_asking_every_pixel_gives(self) -> None:
        generator = random.Random(11)
        for _ in range(40):
            width, height = generator.randint(1, 90), generator.randint(1, 70)
            marks = [stroke(generator.random(), generator.random(), generator.random(), generator.random()) for _ in range(generator.randint(1, 6))]
            marks += [stroke(0.2, 0.6, 0.8, 0.6), stroke(0.4, 0.1, 0.4, 0.9), stroke(0.5, 0.5, 0.5, 0.5), stroke(0, 0, 1, 0.02), stroke(1, 1, 0, 0.98)][: generator.randint(0, 5)]
            grow, feather = generator.randint(0, 9), generator.choice((0, 1, 3, 12))
            self.assertEqual(fix.mask_of(width, height, marks, grow, feather), naive_mask(width, height, marks, grow, feather), (width, height, marks, grow, feather))

    def test_a_row_of_a_stroke_that_is_all_inside_it_is_not_asked_pixel_by_pixel(self) -> None:
        with mock.patch.object(fix, "_from_segment", wraps=fix._from_segment) as asked:
            mask = fix.mask_of(1000, 1000, [stroke(0, 0.5, 1, 0.5)], 40, 0)
        self.assertEqual((at(mask, 1000, 500, 500), at(mask, 1000, 500, 539), at(mask, 1000, 500, 541)), (255, 255, 0))
        self.assertLess(asked.call_count, 1000 * 80 // 10)


def old_compose(original: pictures.Picture, made: pictures.Picture, mask: bytes) -> pictures.Picture:
    """What compose() did before it worked a row at a time: every pixel of the mask is looked at, and every channel is worked out for it."""
    before, after, out = original.pixels, made.pixels, bytearray(original.pixels)
    for place, value in enumerate(mask):
        if value:
            at = place * 4
            for channel in range(3):
                out[at + channel] = after[at + channel] if value == 255 else (before[at + channel] * (255 - value) + after[at + channel] * value + 127) // 255
    return pictures.Picture(original.width, original.height, bytes(out))


class FastCompose(unittest.TestCase):
    def test_a_picture_composed_row_by_row_is_the_one_that_every_pixel_gives(self) -> None:
        generator = random.Random(5)
        for _ in range(40):
            width, height = generator.randint(1, 40), generator.randint(1, 30)
            original = pictures.Picture(width, height, generator.randbytes(width * height * 4))
            made = pictures.Picture(width, height, generator.randbytes(width * height * 4))
            kind = generator.choice(("any", "runs", "soft", "none", "whole"))
            if kind == "any":
                mask = generator.randbytes(width * height)
            elif kind == "runs":
                mask = bytes(generator.choice((0, 0, 255, 255, 1, 254, 128)) for _ in range(width * height))
            elif kind == "soft":
                mask = bytes(generator.randint(1, 254) for _ in range(width * height))
            elif kind == "none":
                mask = bytes(width * height)
            else:
                mask = b"\xff" * (width * height)
            new, old = fix.compose(original, made, mask), old_compose(original, made, mask)
            self.assertEqual((new.width, new.height, new.pixels), (old.width, old.height, old.pixels), (kind, width, height))

    def test_the_alpha_of_the_original_is_kept_where_the_mask_is_255(self) -> None:
        original = pictures.Picture(3, 1, bytes([1, 2, 3, 10, 4, 5, 6, 20, 7, 8, 9, 30]))
        made = pictures.Picture(3, 1, bytes([100, 101, 102, 255] * 3))
        done = fix.compose(original, made, bytes([255, 0, 255]))
        self.assertEqual(done.pixels, bytes([100, 101, 102, 10, 4, 5, 6, 20, 100, 101, 102, 30]))


class Joining(unittest.TestCase):
    def test_a_mark_inside_a_box_and_a_mark_that_is_there_twice_are_taken_out(self) -> None:
        big, small, line = box(0.1, 0.1, 0.9, 0.9), box(0.2, 0.2, 0.3, 0.3), stroke(0.2, 0.2, 0.8, 0.5)
        outside = stroke(0.05, 0.05, 0.95, 0.95)
        self.assertEqual(fix.joined([small, big, line, big, outside, outside]), [big, outside])

    def test_two_boxes_that_are_the_same_are_one_and_two_that_overlap_are_two(self) -> None:
        self.assertEqual(fix.joined([box(0, 0, 0.5, 0.5), box(0, 0, 0.5, 0.5)]), [box(0, 0, 0.5, 0.5)])
        self.assertEqual(len(fix.joined([box(0, 0, 0.5, 0.5), box(0.4, 0.4, 0.9, 0.9)])), 2)
        self.assertEqual(fix.joined([box(0.5, 0, 0.1, 1)]), [box(0.5, 0, 0.1, 1)])

    def test_a_line_as_long_as_the_box_that_holds_it_is_inside_the_box(self) -> None:
        self.assertEqual(fix.joined([stroke(0, 0, 1, 1), box(0, 0, 1, 1)]), [box(0, 0, 1, 1)])

    def test_a_line_is_never_a_reason_to_drop_a_box(self) -> None:
        self.assertEqual(fix.joined([box(0.2, 0.2, 0.3, 0.3), stroke(0, 0, 1, 1)]), [box(0.2, 0.2, 0.3, 0.3), stroke(0, 0, 1, 1)])

    def test_a_hundred_marks_are_worked_with_and_a_hundred_and_one_are_not(self) -> None:
        marks = [box(i / 200, 0, i / 200 + 0.001, 0.001) for i in range(101)]
        self.assertEqual(len(fix.joined(marks[:100])), 100)
        with self.assertRaises(FixError) as caught:
            fix.joined(marks)
        self.assertIn("101 marks", str(caught.exception))

    def test_a_thousand_and_more_marks_are_refused_without_comparing_them_all(self) -> None:
        with self.assertRaises(FixError):
            fix.joined([box(0, 0, 0, 0)] * 1001)

    def test_a_hundred_marks_that_are_inside_one_are_one_whatever_their_number(self) -> None:
        marks = [box(0, 0, 1, 1)] + [box(i / 2000, 0.1, i / 2000 + 0.0001, 0.2) for i in range(900)]
        self.assertEqual(fix.joined(marks), [box(0, 0, 1, 1)])


class ByHand(Voted):
    """The votes of a round are a file that a person may have written by hand."""

    def vote_marks(self, marks: object) -> None:
        path = self.project / "keepcool" / "votes" / "potions-01.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["items"][0]["almost"]["marks"] = marks
        path.write_text(json.dumps(document), encoding="utf-8")

    def test_marks_that_are_not_marks_are_refused_in_words_and_nothing_is_sent(self) -> None:
        self.make_round()
        for marks in ([{"type": "rectangle", "x0": 0, "x1": 1, "y1": 1}], ["x"], [{"type": "rectangle", "x0": 1e308, "y0": 0, "x1": 1, "y1": 1}], [{"type": "circle", "x0": 0, "y0": 0, "x1": 1, "y1": 1}], [{"type": "line", "x0": True, "y0": 0, "x1": 1, "y1": 1}], "all", {"a": 1}):
            with self.subTest(marks=marks):
                self.vote_marks(marks)
                self.refused("marks of the answer")

    def test_show_does_not_stop_at_such_marks_and_says_what_is_wrong_with_them(self) -> None:
        self.make_round()
        self.vote_marks([{"type": "line", "x0": 0, "x1": 1, "y1": 1}])
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual((one["marks"], one["how"]), ([], "redo"))
        self.assertIn("a mark is a rectangle or a line", one["problem"])

    def test_more_marks_than_can_be_worked_with_are_refused_before_a_mask_is_made(self) -> None:
        self.make_round()
        self.vote_marks([box(i / 300, 0, i / 300 + 0.001, 0.001) for i in range(150)])
        with mock.patch.object(fix, "_mask") as masked:
            self.refused("150 marks")
        masked.assert_not_called()

    def test_marks_that_lie_inside_another_are_worked_with_as_one(self) -> None:
        self.make_round(marks=[self.MARK, box(0.35, 0.35, 0.5, 0.5), self.MARK])
        done = self.retouch(seed=1)
        origin = self.round_of(done["round"])["items"][0]["origin"]
        self.assertEqual(origin["retouch"]["marks"], [self.MARK])


class Clear(Voted):
    def test_show_says_when_what_is_marked_is_clear_because_a_correction_never_adds_what_is_missing(self) -> None:
        self.original = Picture(WIDTH, HEIGHT, bytes(WIDTH * HEIGHT * 4))
        self.make_round(marks=[box(0.3, 0.3, 0.6, 0.6)])
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(len(one["warnings"]), 1)
        self.assertIn("clear", one["warnings"][0])
        self.assertIn("transparency", one["warnings"][0])

    def test_one_pixel_that_is_not_clear_in_the_marked_part_is_enough_for_no_warning(self) -> None:
        pixels = bytearray(WIDTH * HEIGHT * 4)
        pixels[(6 * WIDTH + 8) * 4 + 3] = 255
        self.original = Picture(WIDTH, HEIGHT, bytes(pixels))
        self.make_round(marks=[box(0.3, 0.3, 0.6, 0.6)])
        self.assertNotIn("warnings", fix.show(self.project, "potions-01", self.home)["items"][0])

    def test_a_picture_that_is_all_there_has_no_warning(self) -> None:
        self.make_round()
        self.assertNotIn("warnings", fix.show(self.project, "potions-01", self.home)["items"][0])


class Naming(Case):
    def put(self, name: str, content: "bytes | None" = None) -> Path:
        path = self.art / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content or png())
        return path

    def test_a_name_that_is_not_absolute_is_a_file_of_the_project_whatever_the_current_folder_is(self) -> None:
        self.put("lamp.png", png(GREEN))
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "art").mkdir()
        (elsewhere / "art" / "lamp.png").write_bytes(png(RED))  # a file of that name in the current folder is not the one
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(elsewhere)
        opened = self.open(image="art/lamp.png")
        item = self.round_of(opened["round"])["items"][0]
        self.assertEqual((self.project / "keepcool" / "rounds" / opened["round"] / item["file"]).read_bytes(), png(GREEN))

    def test_a_name_that_is_not_in_the_project_is_looked_for_in_the_current_folder(self) -> None:
        self.put("lamp.png")
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.art)
        self.assertEqual(self.open(image="lamp.png")["item"], "lamp")

    def test_a_project_that_is_reached_through_a_link_is_the_project_and_not_outside_of_it(self) -> None:
        self.put("lamp.png")
        alias = self.base / "alias"
        link_folder(self.project, alias)
        opened = fix.open_picture(alias, image=str(alias / "art" / "lamp.png"), home=self.home, open_page=self.page)
        self.assertEqual(opened["item"], "lamp")
        self.assertTrue((self.project / "keepcool" / "rounds" / opened["round"]).is_dir())
        relative = fix.open_picture(alias, image="art/lamp.png", home=self.home, open_page=self.page)
        self.assertEqual(relative["item"], "lamp")

    def test_a_name_with_a_nul_character_is_refused_in_words(self) -> None:
        with self.assertRaises(FixError):
            self.open(image="art/la\0mp.png")


# A picture that was made small: where its marks are in the large one


#: A subject of 32 by 20 pixels, cut from a large picture of 40 by 24, drawn 8 by 5 (four large pixels for a small one) on a canvas of 10 by 8, one pixel up from the bottom.
FIXED = {"method": "average", "from": [40, 24], "subject_box": [4, 2, 36, 22], "subject_box_in": "large", "scale": 0.25, "drawn": [8, 5], "placed_at": [1, 2], "to": [10, 8], "opaque_pixels": 40}

#: The grid method on the same size: cells of 4 pixels that start at 1 across and at 0 down (the first column is the thin one that is left out), the subject from cell 1 to 9 across and 0 to 6 down, on the same canvas.
GRID = {"method": "grid", "from": [40, 24], "subject_box": [1, 0, 9, 6], "subject_box_in": "small", "scale": 1, "drawn": [8, 6], "placed_at": [1, 1], "to": [10, 8], "cell": 4.0, "phase": [1.0, 0.0], "confidence": 0.9, "cells": [10, 6], "first_cell_at": [1, 0]}

SMALL = (10, 8)


def cells(x0: int, y0: int, x1: int, y1: int, kind: str = "rectangle", size: "tuple[int, int]" = SMALL) -> dict:
    """A mark from the middle of a small pixel to the middle of another, as the page writes it."""
    return {"type": kind, "x0": x0 / (size[0] - 1), "y0": y0 / (size[1] - 1), "x1": x1 / (size[0] - 1), "y1": y1 / (size[1] - 1)}


def boxes_of(done: dict) -> "list[tuple[int, int, int, int]]":
    return [(mark["x0"], mark["y0"], mark["x1"], mark["y1"]) for mark in done["marks"]]


class Mapping(unittest.TestCase):
    def test_a_box_of_small_pixels_is_the_part_of_the_large_picture_they_were_made_from(self) -> None:
        # Small pixels 3 and 4 across and down. A fixed size: the subject starts at 4 across and 2 down and its small pixel 1 (across) and 2 (down) is its first, so
        # 4 + (3 - 1) * 4 = 12 to 4 + (5 - 1) * 4 = 20 across and 2 + (3 - 2) * 4 = 6 to 2 + (5 - 2) * 4 = 14 down. The grid: its cells start at 1 across (1, 5, 9, 13, 17, 21) and
        # at 0 down (0, 4, 8, 12, 16), and the small pixel 1 across and 1 down is the first cell of the subject, so pixels 3 and 4 are its cells 3 and 4 across (13 to 21) and 2 and 3 down (8 to 16).
        for name, numbers, expected in (("average", FIXED, (12, 6, 19, 13)), ("dominant", {**FIXED, "method": "dominant"}, (12, 6, 19, 13)), ("grid", GRID, (13, 8, 20, 15))):
            with self.subTest(name):
                done = fix.large_marks(fix.reduction_of({"pixel": {"numbers": {"reduce": numbers}}}), [cells(3, 3, 4, 4)], SMALL)
                self.assertEqual(boxes_of(done), [expected])

    def test_the_margins_and_the_anchor_are_in_the_numbers_so_the_pixels_of_the_margin_have_no_place(self) -> None:
        numbers = fix.reduction_of({"pixel": {"numbers": {"reduce": FIXED}}})
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(1, 2, 1, 2)], SMALL)), [(4, 2, 7, 5)], "the first pixel of the subject is its first four by four")
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(8, 6, 8, 6)], SMALL)), [(32, 18, 35, 21)], "and the last one")
        for margin in (cells(0, 0, 0, 7), cells(9, 0, 9, 7), cells(0, 0, 9, 1), cells(0, 7, 9, 7)):
            with self.assertRaises(FixError) as caught:
                fix.large_marks(numbers, [margin], SMALL)
            self.assertIn("margin", str(caught.exception))

    def test_a_mark_that_goes_into_the_margin_is_the_part_that_is_on_the_subject(self) -> None:
        numbers = fix.reduction_of({"pixel": {"numbers": {"reduce": FIXED}}})
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(0, 0, 2, 3)], SMALL)), [(4, 2, 11, 9)])
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(0, 0, 9, 7)], SMALL)), [(4, 2, 35, 21)], "all of the small picture is all of the subject")

    def test_a_mark_at_the_border_of_the_small_picture_and_one_that_is_past_it(self) -> None:
        numbers = fix.reduction_of({"pixel": {"numbers": {"reduce": {**FIXED, "placed_at": [0, 0], "to": [8, 5]}}}})
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(0, 0, 0, 0, size=(8, 5))], (8, 5))), [(4, 2, 7, 5)])
        self.assertEqual(boxes_of(fix.large_marks(numbers, [cells(7, 4, 7, 4, size=(8, 5))], (8, 5))), [(32, 18, 35, 21)])
        self.assertEqual(boxes_of(fix.large_marks(numbers, [{"type": "rectangle", "x0": 0.9, "y0": 0.9, "x1": 1, "y1": 1}], (8, 5))), [(28, 18, 35, 21)], "pixels 6 and 7 across, 4 down")

    def test_a_line_is_the_small_pixels_it_goes_through_each_with_its_own_part_of_the_large_picture(self) -> None:
        numbers = fix.reduction_of({"pixel": {"numbers": {"reduce": FIXED}}})
        done = fix.large_marks(numbers, [cells(1, 2, 4, 2, "line")], SMALL)
        self.assertEqual(boxes_of(done), [(4, 2, 7, 5), (8, 2, 11, 5), (12, 2, 15, 5), (16, 2, 19, 5)])
        diagonal = fix.large_marks(numbers, [cells(2, 3, 4, 5, "line")], SMALL)
        self.assertEqual(boxes_of(diagonal), [(8, 6, 11, 9), (12, 10, 15, 13), (16, 14, 19, 17)])
        self.assertEqual({tuple(mark.values()) for mark in done["marks"]} & {tuple(mark.values()) for mark in diagonal["marks"]}, set())

    def test_the_zone_is_the_marked_pixels_grown_by_one_small_pixel(self) -> None:
        numbers = fix.reduction_of({"pixel": {"numbers": {"reduce": FIXED}}})
        zone = fix.large_marks(numbers, [cells(4, 4, 5, 4)], SMALL)["zone"]
        marked = {(x, y) for y in range(8) for x in range(10) if zone[y * 10 + x]}
        self.assertEqual(marked, {(x, y) for x in range(3, 7) for y in range(3, 6)})
        line = fix.large_marks(numbers, [cells(2, 2, 4, 4, "line")], SMALL)["zone"]
        self.assertEqual({(x, y) for y in range(8) for x in range(10) if line[y * 10 + x]}, {(x, y) for x in range(1, 6) for y in range(1, 6) if any(abs(x - each) <= 1 and abs(y - each) <= 1 for each in (2, 3, 4))})

    def test_the_numbers_of_an_old_round_lack_the_place_of_the_subject_and_it_is_said(self) -> None:
        old = {key: value for key, value in FIXED.items() if key not in ("drawn", "placed_at", "subject_box_in")}
        with self.assertRaises(FixError) as caught:
            fix.reduction_of({"pixel": {"numbers": {"reduce": old}}})
        self.assertIn("subject_box_in, drawn, placed_at", str(caught.exception))
        for origin in ({}, {"pixel": {}}, {"pixel": {"numbers": {}}}, {"pixel": {"numbers": {"reduce": {"command": "mine"}}}}, None):
            with self.subTest(origin=origin), self.assertRaises(FixError):
                fix.reduction_of(origin)

    def test_numbers_that_are_not_what_the_chain_writes_or_do_not_agree_are_refused(self) -> None:
        for change in ({"drawn": [0, 5]}, {"drawn": "8x5"}, {"placed_at": [3, 2]}, {"placed_at": [-1, 2]}, {"subject_box": [4, 2, 36]}, {"subject_box": [4, 2, 4, 22]}, {"subject_box": [4, 2, 41, 22]}, {"subject_box_in": "somewhere"}, {"from": [True, 24]}):
            with self.subTest(change=change), self.assertRaises(FixError):
                fix.reduction_of({"pixel": {"numbers": {"reduce": {**FIXED, **change}}}})
        for change in ({"cells": [11, 6]}, {"first_cell_at": [0, 0]}, {"cell": 5.0}, {"cell": "four"}, {"phase": [1.0]}, {"subject_box": [1, 0, 9, 7]}, {"drawn": [8, 5]}, {"cell": None}):
            with self.subTest(change=change), self.assertRaises(FixError):
                fix.reduction_of({"pixel": {"numbers": {"reduce": {**GRID, **change}}}})
        lacking = {key: value for key, value in GRID.items() if key != "phase"}
        with self.assertRaises(FixError):
            fix.reduction_of({"pixel": {"numbers": {"reduce": lacking}}})

    def test_the_cells_of_the_grid_are_the_ones_the_chain_draws(self) -> None:
        try:
            from pixelart import reduce
        except ImportError:
            self.skipTest("Pillow and numpy are not installed here")
        for length in (24, 40, 97, 160):
            for size in (3.0, 4.0, 4.05, 7.5, 12.35, 13.0):
                for start in (0.0, 0.5, 1.0, size / 2 // 0.5 * 0.5):
                    self.assertEqual(fix._grid_lines(length, size, start), reduce._lines(length, size, start), (length, size, start))


class ManyMarks(unittest.TestCase):
    """Marks that fall on hundreds of small pixels: a line over a whole picture is one of them."""

    SIDE = 1024

    def lines(self, count: int) -> "list[dict]":
        chance = random.Random(1)
        return [{"type": "line", "x0": chance.random(), "y0": 0.0, "x1": chance.random(), "y1": 1.0} for _ in range(count)]

    def numbers(self) -> dict:
        side = self.SIDE
        return fix.reduction_of({"pixel": {"numbers": {"reduce": {"method": "average", "from": [2 * side, 2 * side], "subject_box": [0, 0, 2 * side, 2 * side], "subject_box_in": "large", "scale": 2, "drawn": [side, side], "placed_at": [0, 0], "to": [side, side]}}}})

    def test_a_hundred_lines_over_a_small_picture_of_a_thousand_are_worked_out_with_their_mask_in_a_few_seconds(self) -> None:
        started = time.monotonic()
        found = fix.large_marks(self.numbers(), self.lines(100), (self.SIDE, self.SIDE))
        placed = time.monotonic() - started
        mask = fix._large_mask(2 * self.SIDE, 2 * self.SIDE, found["marks"], 24, 12)
        picture = fix.mask_picture(mask, 2 * self.SIDE, 2 * self.SIDE)
        total = time.monotonic() - started
        self.assertGreater(len(found["marks"]), 50000, "a box for each small pixel the lines go through")
        self.assertEqual(len(set((each["x0"], each["y0"], each["x1"], each["y1"]) for each in found["marks"])), len(found["marks"]))
        self.assertLess(placed, 8.0)
        self.assertLess(total, 20.0)
        self.assertEqual((picture.width, picture.height, len(picture.pixels)), (2 * self.SIDE, 2 * self.SIDE, 4 * len(mask)))

    def test_the_mask_of_many_boxes_is_the_exact_one_where_it_is_white_and_within_a_step_of_it_in_the_soft_edge(self) -> None:
        chance = random.Random(5)
        width, height = 130, 90
        for grow, feather in ((0, 0), (0, 5), (4, 0), (5, 4), (3, 12)):
            boxes = []
            for _ in range(40):
                left, top = chance.randrange(width), chance.randrange(height)
                boxes.append({"type": "rectangle", "x0": left, "y0": top, "x1": min(width - 1, left + chance.randrange(6)), "y1": min(height - 1, top + chance.randrange(6))})
            with self.subTest(grow=grow, feather=feather):
                exact, quick = fix._mask(width, height, boxes, grow, feather), fix._mask_of_boxes(width, height, boxes, grow, feather)
                self.assertEqual(len(quick), len(exact))
                step = 255 / feather + 1 if feather else 0
                for place, (wanted, got) in enumerate(zip(exact, quick)):
                    if wanted == 255 or got == 255:
                        self.assertEqual(wanted, got, (place % width, place // width))
                    else:
                        self.assertLessEqual(abs(wanted - got), step, (place % width, place // width))

    def test_few_boxes_still_have_the_exact_mask_and_many_the_quick_one(self) -> None:
        few = [{"type": "rectangle", "x0": 3, "y0": 3, "x1": 8, "y1": 6}]
        self.assertEqual(fix._large_mask(40, 24, few, 2, 3), fix._mask(40, 24, few, 2, 3))
        many = [{"type": "rectangle", "x0": x, "y0": 2, "x1": x, "y1": 2} for x in range(fix._MANY_BOXES + 1)]
        with mock.patch.object(fix, "_mask_of_boxes", return_value=b"quick") as quick:
            self.assertEqual(fix._large_mask(fix._MANY_BOXES + 1, 24, many, 2, 3), b"quick")
        quick.assert_called_once()


# A picture that was made small, retouched and made small again


def settings_of_the_style() -> dict:
    return {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}}}


class Again(Voted):
    """The item has a small picture of 10 by 8 and the large one of 40 by 24 that it was made from (FIXED); the chain is a stand-in that makes a new small picture of what it is given."""

    def setUp(self) -> None:
        super().setUp()
        self.original = gradient(*SMALL)
        self.large = gradient(40, 24)
        self.new_small: Picture = solid(GREEN, *SMALL)
        self.new_numbers: dict = dict(FIXED)
        self.refuse: "dict[str, str]" = {}
        self.broken: "dict[str, bytes]" = {}  # what the chain wrote, by name, in place of a small picture
        self.interrupt = False
        self.fail: "str | None" = None
        self.calls: "list[dict]" = []
        self.settings = settings_of_the_style()
        for target, effect in (
            ("keepcool.fix.pixel.in_use", lambda home=None: ("python", "test")),
            ("keepcool.fix.pixel.settings_for", lambda *args, **options: self.asked_settings(*args)),
            ("keepcool.fix.pixel.process", self.process),
        ):
            patcher = mock.patch(target, side_effect=effect)
            self.mocks = getattr(self, "mocks", {})
            self.mocks[target] = patcher.start()
            self.addCleanup(patcher.stop)

    def asked_settings(self, *args: object) -> "tuple[dict, list[str]]":
        self.settings_asked = args
        return self.settings, []

    def process(self, project, style, family, subject, files, out, home, allowed, method=None, recipe=None, settings=None):  # noqa: ANN001, ANN201
        self.calls.append({"style": style, "family": family, "subject": subject, "files": [Path(each) for each in files], "out": Path(out), "method": method, "settings": settings, "allowed": allowed})
        if self.interrupt:
            raise KeyboardInterrupt
        if self.fail:
            raise fix.pixel.PixelError(self.fail)
        made = {"files": [], "large": [], "numbers": {}, "warnings": ["a warning of the chain"], "applied": True, "refused": {}}
        Path(out).mkdir(parents=True, exist_ok=True)
        for each in files:
            each = Path(each)
            if each.name in self.refuse:
                made["refused"][each.name] = self.refuse[each.name]
                continue
            (Path(out) / each.name).write_bytes(self.broken.get(each.name) or pictures.write_png(self.new_small))
            made["files"].append(str(Path(out) / each.name))
            made["large"].append(str(each))
            made["numbers"][each.name] = {"reduce": dict(self.new_numbers)}
        return made

    def make_large_round(self, numbers: "dict | None" = None, said: "dict | None" = None, **more: object) -> str:
        """Round potions-01, whose item was made small by the chain: said is added to what its origin says of that."""
        source = self.art / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "potion-big.png").write_bytes(pictures.write_png(self.large))
        origin = {**COMFY_ORIGIN, "style": "pix", "pixel": {"method": "average", "steps": ["reduce"], "numbers": {"reduce": FIXED if numbers is None else numbers}, **(said or {})}}
        return self.make_round(origin=origin, large="potion-big.png", **more)

    def answer(self, round_name: str, marks: "list[dict] | None" = None) -> None:
        """The person marks the item of a round that was made here as almost right, and the answer is collected."""
        folder = self.project / "keepcool" / "rounds" / round_name
        answer = {"id": "potion", "choice": "almost", "almost": {"marks": [self.MARK] if marks is None else marks, "text": "still wrong", "reasons": ["shape"]}}
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "verdict", "items": [answer]}})
        votes.write(self.project, folder)

    MARK = cells(3, 3, 4, 4)

    def item_of(self, name: str = "potions-02", position: int = 0) -> "tuple[dict, Path]":
        folder = self.project / "keepcool" / "rounds" / name
        return rounds.read(folder)["items"][position], folder

    def zone(self) -> "set[tuple[int, int]]":
        return {(x, y) for x in range(2, 6) for y in range(2, 6)}

    def retouched_large_mask(self) -> bytes:
        return fix._mask(40, 24, [{"type": "rectangle", "x0": 12, "y0": 6, "x1": 19, "y1": 13}], 2, 3)

    def test_the_large_picture_is_retouched_where_the_marks_are_and_made_small_again_and_the_rest_of_the_small_one_is_the_old_one(self) -> None:
        self.make_large_round()
        done = self.retouch(seed=100, grow=2, feather=3)
        self.assertEqual((done["round"], done["made"], done["pixel"]["made"], done["pixel"]["refused"], done["pixel"]["stitched"]), ("potions-02", 1, ["potion"], [], ["potion"]))
        item, folder = self.item_of()
        large = pictures.read((folder / item["large"]).read_bytes())
        mask = self.retouched_large_mask()
        self.assertEqual((large.width, large.height), (40, 24))
        for place, value in enumerate(mask):
            pixel = large.pixels[place * 4 : place * 4 + 4]
            if value == 0:
                self.assertEqual(pixel, self.large.pixels[place * 4 : place * 4 + 4], place)
            elif value == 255:
                self.assertEqual(pixel[:3], GREEN[:3], place)
        self.assertIn(255, mask)
        small = pictures.read((folder / item["file"]).read_bytes())
        for y in range(8):
            for x in range(10):
                place = (y * 10 + x) * 4
                self.assertEqual(small.pixels[place : place + 4], GREEN if (x, y) in self.zone() else self.original.pixels[place : place + 4], (x, y))

    def test_the_chain_is_run_once_with_the_settings_and_the_method_the_item_had_on_the_retouched_large_pictures(self) -> None:
        self.make_large_round()
        done = self.retouch(images=2, seed=5)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual((call["style"], call["family"], call["subject"], call["method"]), (None, "potions", "red potion", "average"))
        self.assertEqual(self.settings_asked[1:], ("pix", "potions", "red potion", "potions"), "the style, the family, the subject and the recipe of the item")
        self.assertIs(call["settings"], self.settings)
        self.assertEqual([each.name for each in call["files"]], ["potion.png", "potion-2.png"])
        for each in call["files"]:
            self.assertEqual(pictures.read(each.read_bytes()).width, 40)
        self.assertTrue(call["allowed"]({"run": ["anything"]}) is False, "a command of the project runs only if the project approves it")
        self.assertEqual(done["made"], 2)

    def test_each_try_has_the_small_picture_as_its_file_the_retouched_large_one_as_its_large_and_the_origin_of_the_chain(self) -> None:
        self.make_large_round()
        self.new_numbers = {**FIXED, "opaque_pixels": 41}
        self.retouch(images=2, seed=5)
        document = self.round_of("potions-02")
        self.assertEqual([each["id"] for each in document["items"]], ["potion", "potion-2"])
        for each in document["items"]:
            self.assertTrue(each["file"].startswith("images/") and each["large"].startswith("large/"), each)
            self.assertEqual(pictures.read((self.project / "keepcool" / "rounds" / "potions-02" / each["large"]).read_bytes()).width, 40)
            self.assertEqual(each["origin"]["pixel"], {"method": "average", "steps": ["reduce"], "settings": pixel.settings_digest(self.settings, "potions", "average"), "numbers": {"reduce": self.new_numbers}})
            self.assertEqual(each["origin"]["retouch"]["on"], "large")
            self.assertEqual((each["origin"]["retouch"]["marks"], each["before"]["file"].startswith("before/")), ([self.MARK], True))

    def test_a_try_that_the_chain_refuses_goes_in_with_the_retouched_large_picture_and_a_warning_and_the_others_are_made_small(self) -> None:
        self.make_large_round()
        self.refuse = {"potion.png": "no grid of squares was found"}
        done = self.retouch(images=2, seed=5)
        self.assertEqual(done["made"], 2)
        first, second = self.round_of("potions-02")["items"]
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        self.assertNotIn("large", first)
        self.assertNotIn("pixel", first["origin"])
        self.assertEqual(pictures.read((folder / first["file"]).read_bytes()).width, 40, "its file is the retouched large picture")
        self.assertEqual(first["pixel_refused"], "no grid of squares was found")
        self.assertEqual(done["pixel"]["refused"], [{"item": "potion", "why": "no grid of squares was found"}])
        self.assertTrue(any("no grid of squares was found" in text and text.startswith("potion:") for text in done["warnings"]))
        self.assertIn("large", second)
        self.assertEqual(pictures.read((folder / second["file"]).read_bytes()).width, 10)

    def test_a_chain_that_cannot_run_leaves_every_try_as_the_retouched_large_picture_and_loses_nothing(self) -> None:
        self.make_large_round()
        self.fail = "the pixel art program ended with 1"
        done = self.retouch(images=2, seed=5)
        self.assertEqual(done["made"], 2)
        for each in self.round_of("potions-02")["items"]:
            self.assertEqual((each["pixel_refused"], "large" in each), ("the pixel art program ended with 1", False))
            self.assertEqual(pictures.read((self.project / "keepcool" / "rounds" / "potions-02" / each["file"]).read_bytes()).width, 40)
        self.assertEqual(len(done["warnings"]), 2)

    def test_a_chain_that_is_not_on_any_more_is_said_before_anything_is_sent(self) -> None:
        self.make_large_round()
        self.settings = {"size": {"height": 8}}
        self.refused("not on", "large")

    def test_a_new_small_picture_of_another_size_is_kept_as_the_chain_made_it_and_it_is_said(self) -> None:
        self.make_large_round()
        self.new_small = solid(GREEN, 12, 9)
        done = self.retouch(seed=5)
        item, folder = self.item_of()
        self.assertEqual(pictures.read((folder / item["file"]).read_bytes()), self.new_small)
        self.assertEqual(done["pixel"]["stitched"], [])
        self.assertEqual(len(done["pixel"]["kept_new"]), 1)
        self.assertIn("12 by 9", done["pixel"]["kept_new"][0]["why"])
        self.assertIn("10 by 8", done["pixel"]["kept_new"][0]["why"])
        self.assertTrue(any("changed shape" in text for text in done["warnings"]))

    def test_a_subject_that_moved_inside_the_same_size_is_stitched_and_the_join_is_said_to_possibly_show(self) -> None:
        self.make_large_round()
        self.new_numbers = {**FIXED, "subject_box": [4, 2, 36, 23], "scale": 0.2619}
        done = self.retouch(seed=5)
        self.assertEqual(done["pixel"]["stitched"], ["potion"])
        self.assertEqual(done["pixel"]["kept_new"], [], "its part outside the marks is the old one")
        self.assertIn("subject_box", done["pixel"]["moved"][0]["why"])
        self.assertIn("join may show", done["pixel"]["moved"][0]["why"])
        self.assertTrue(any("join may show" in text for text in done["warnings"]))

    def test_the_colour_information_of_the_small_picture_is_kept_when_the_old_one_is_put_together_with_the_new(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        small = folder / rounds.read(folder)["items"][0]["file"]
        small.write_bytes(png_with(COLOUR, self.original))
        self.retouch(seed=5)
        item, newer = self.item_of()
        self.assertEqual(pictures.colour_chunks((newer / item["file"]).read_bytes()), COLOUR)

    def test_the_colour_information_of_the_large_picture_is_kept_in_the_retouched_one(self) -> None:
        source = self.art / "source"
        source.mkdir(parents=True, exist_ok=True)
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        large = folder / rounds.read(folder)["items"][0]["large"]
        large.write_bytes(png_with(COLOUR, self.large))
        self.retouch(seed=5)
        item, newer = self.item_of()
        self.assertEqual(pictures.colour_chunks((newer / item["large"]).read_bytes()), COLOUR)
        self.assertEqual(names_of((newer / item["large"]).read_bytes())[:6], [b"IHDR", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"cICP"])

    def test_the_marks_of_a_line_are_brought_to_the_large_picture_pixel_by_pixel_in_the_mask(self) -> None:
        self.make_large_round(marks=[cells(2, 3, 4, 3, "line")])
        self.retouch(seed=5, grow=0, feather=0)
        uploaded = {name: content for (place, _, name), content in self.fake.files.items() if place == "input"}
        mask = pictures.read(uploaded["mask.png"])
        white = {(x, y) for y in range(24) for x in range(40) if mask.pixels[(y * 40 + x) * 4] == 255}
        self.assertEqual(white, {(x, y) for x in range(8, 20) for y in range(6, 10)})

    def test_the_picture_that_is_sent_is_the_large_one_with_the_mask_of_the_large_one(self) -> None:
        self.make_large_round()
        self.retouch(seed=5, grow=1, feather=1)
        uploaded = {name: content for (place, _, name), content in self.fake.files.items() if place == "input"}
        image = pictures.read(uploaded["image.png"])
        self.assertEqual((image.width, image.height), (40, 24))
        self.assertEqual(image, self.large)

    def test_the_environment_of_the_chain_that_is_missing_is_said_before_anything_is_sent_or_the_server_is_asked(self) -> None:
        self.make_large_round()
        self.mocks["keepcool.fix.pixel.in_use"].side_effect = lambda home=None: None
        with mock.patch.object(Voted, "ensure") as asked:
            self.refused("environment", "pixel setup")
        asked.assert_not_called()
        self.assertEqual((self.fake.files, self.calls, self.said), ({}, [], []))

    def test_an_item_whose_numbers_lack_the_place_of_the_subject_stays_redo_and_says_why_in_show_and_in_retouch(self) -> None:
        self.make_large_round(numbers={key: value for key, value in FIXED.items() if key not in ("drawn", "placed_at")})
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("drawn, placed_at", one["why"])
        self.refused("large", "drawn, placed_at", "generate redo")

    def test_without_marks_it_stays_redo(self) -> None:
        self.make_large_round(marks=[])
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("nothing is marked", one["why"])
        self.refused("no mark")

    def test_marks_on_the_margin_of_the_small_picture_stay_redo(self) -> None:
        self.make_large_round(marks=[cells(0, 0, 9, 0)])
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("margin", one["why"])
        self.refused("margin")

    def test_a_large_picture_that_is_not_a_png_or_not_the_size_of_the_numbers_stays_redo(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        name = rounds.read(folder)["items"][0]["large"]
        original = (folder / name).read_bytes()
        (folder / name).write_bytes(pictures.write_png(gradient(41, 24)))
        self.assertIn("40 by 24", fix.show(self.project, "potions-01", self.home)["items"][0]["why"])
        self.refused("41 by 24")
        (folder / name).write_bytes(b"\xff\xd8\xff" + original[3:])
        self.assertIn("not a PNG", fix.show(self.project, "potions-01", self.home)["items"][0]["why"])
        self.refused("not a PNG")

    def test_a_small_picture_that_is_not_the_size_of_the_numbers_stays_redo(self) -> None:
        self.make_large_round(numbers={**FIXED, "to": [12, 8]})
        self.assertEqual(fix.show(self.project, "potions-01", self.home)["items"][0]["how"], "redo")
        self.refused("12 by 8")

    def test_show_says_how_the_marks_come_to_the_large_picture_when_it_can_be_retouched(self) -> None:
        self.make_large_round()
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "retouch")
        self.assertEqual(one["on_large"], {"size": [40, 24], "count": 1, "boxes": [[12, 6, 19, 13]]})
        self.assertIn("large", one["why"])

    def test_show_does_not_promise_a_retouch_to_a_chain_that_has_no_environment(self) -> None:
        self.make_large_round()
        self.mocks["keepcool.fix.pixel.in_use"].side_effect = lambda home=None: None
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("pixel setup", one["why"])

    def test_the_server_is_not_asked_for_anything_before_the_marks_are_known_to_be_placed(self) -> None:
        self.make_large_round(marks=[cells(0, 0, 0, 0)])
        with mock.patch.object(Voted, "ensure") as asked:
            self.refused("margin")
        asked.assert_not_called()

    def test_a_picture_that_has_no_large_version_is_retouched_as_before_and_the_chain_is_not_run(self) -> None:
        self.original = gradient()
        self.make_round()
        done = self.retouch(seed=5)
        self.assertEqual((done["made"], self.calls), (1, []))
        self.assertNotIn("pixel", done)

    def test_the_colour_information_of_a_picture_is_kept_and_a_profile_that_is_too_large_is_dropped_with_a_warning(self) -> None:
        self.original = gradient()
        self.make_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        name = rounds.read(folder)["items"][0]["file"]
        (folder / name).write_bytes(png_with(COLOUR, self.original))
        done = self.retouch(seed=5)
        item, newer = self.item_of()
        self.assertEqual(pictures.colour_chunks((newer / item["file"]).read_bytes()), COLOUR)
        self.assertNotIn("warnings", done)
        big = b"p\0\0" + zlib.compress(bytes(4 * 1024 * 1024 + 1))
        (folder / name).write_bytes(png_with([COLOUR[0], (b"iCCP", big), COLOUR[2]], self.original))
        done = self.retouch(seed=5)
        item, newer = self.item_of("potions-03")
        self.assertEqual([each[0] for each in pictures.colour_chunks((newer / item["file"]).read_bytes())], [b"gAMA", b"sRGB"])
        self.assertEqual(len(done["warnings"]), 1)
        self.assertIn("iCCP", done["warnings"][0])
        self.assertIn(done["warnings"][0], self.said)

    # What a retouch remembers of itself: where the subject was, and with which settings

    def test_a_try_whose_subject_moved_says_so_in_its_origin_and_a_later_correction_of_it_is_redo_and_refused_before_anything_is_sent(self) -> None:
        self.make_large_round()
        self.new_numbers = {**FIXED, "subject_box": [4, 2, 36, 23], "scale": 0.2619}
        done = self.retouch(seed=5)
        self.assertEqual(done["pixel"]["stitched"], ["potion"])
        item, _ = self.item_of()
        self.assertIs(item["origin"]["pixel"]["mixed"], True)
        self.answer("potions-02")
        one = fix.show(self.project, "potions-02", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("moved", one["why"])
        sent = len(self.fake.history)
        with self.assertRaises(FixError) as caught:
            self.retouch("potions-02", seed=9)
        self.assertIn("moved", str(caught.exception))
        self.assertEqual(len(self.fake.history), sent, "nothing more was sent")

    def test_a_try_whose_subject_did_not_move_can_be_retouched_again_where_its_numbers_say(self) -> None:
        self.make_large_round()
        self.retouch(seed=5)
        item, _ = self.item_of()
        self.assertNotIn("mixed", item["origin"]["pixel"])
        self.answer("potions-02")
        self.assertEqual(fix.show(self.project, "potions-02", self.home)["items"][0]["how"], "retouch")
        self.assertEqual(self.retouch("potions-02", seed=9)["made"], 1)

    def test_a_small_picture_of_the_chain_that_cannot_be_read_is_a_refused_try_and_the_other_tries_are_kept(self) -> None:
        self.make_large_round()
        self.broken = {"potion.png": b"\xff\xd8\xff\xe0" + bytes(60)}  # a JPEG, which the last step of a chain may well write
        done = self.retouch(images=2, seed=5)
        self.assertEqual((done["made"], done["pixel"]["made"]), (2, ["potion-2"]))
        self.assertEqual([each["item"] for each in done["pixel"]["refused"]], ["potion"])
        self.assertIn("cannot be read", done["pixel"]["refused"][0]["why"])
        first, second = self.round_of("potions-02")["items"]
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        self.assertIn("pixel_refused", first)
        self.assertNotIn("large", first)
        self.assertEqual(pictures.read((folder / first["file"]).read_bytes()).width, 40, "the drawing is kept: its file is the retouched large picture")
        self.assertIn("large", second)

    def test_the_origin_of_a_try_keeps_a_hash_of_the_settings_the_chain_was_run_with(self) -> None:
        self.make_large_round()
        self.retouch(seed=5)
        item, _ = self.item_of()
        found = item["origin"]["pixel"]["settings"]
        self.assertRegex(found, "^[0-9a-f]{64}$")
        self.assertEqual(found, pixel.settings_digest(self.settings, "potions", "average"))
        self.assertEqual(found, pixel.applied(self.settings, "potions")["settings"], "the same whether the method is told or comes from the settings")
        other = {**self.settings, "steps": {**self.settings["steps"], "palette": {"colours": ["#ff0000"]}}}
        self.assertNotEqual(found, pixel.settings_digest(other, "potions", "average"))
        self.assertNotEqual(found, pixel.settings_digest({**self.settings, "size": {"height": 9}}, "potions", "average"))

    def test_settings_that_are_not_the_ones_the_picture_was_made_with_are_warned_of_in_show_and_in_retouch(self) -> None:
        self.make_large_round(said={"settings": pixel.settings_digest(self.settings, "potions", "average")})
        self.settings = {**self.settings, "steps": {**self.settings["steps"], "palette": {"colours": ["#ff0000"]}}}
        shown = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(shown["how"], "retouch")
        self.assertTrue(any("are not the ones this picture was made with" in text for text in shown["warnings"]), shown)
        done = self.retouch(seed=5)
        self.assertTrue(any("are not the ones this picture was made with" in text and "the rest" in text for text in done["warnings"]), done["warnings"])
        self.assertTrue(any("are not the ones this picture was made with" in text for text in self.said))

    def test_the_same_settings_are_not_warned_of(self) -> None:
        self.make_large_round(said={"settings": pixel.settings_digest(self.settings, "potions", "average")})
        self.assertNotIn("warnings", fix.show(self.project, "potions-01", self.home)["items"][0])
        self.assertFalse(any("made with" in text for text in self.retouch(seed=5).get("warnings", [])))

    def test_a_round_from_before_the_hash_is_not_warned_of_whatever_the_settings_are(self) -> None:
        self.make_large_round()
        self.settings = {**self.settings, "steps": {**self.settings["steps"], "palette": {"colours": ["#ff0000"]}}}
        self.assertNotIn("warnings", fix.show(self.project, "potions-01", self.home)["items"][0])
        self.assertFalse(any("made with" in text for text in self.retouch(seed=5).get("warnings", [])))

    def test_a_size_that_changed_in_the_style_is_told_as_that_and_not_as_a_subject_that_changed_shape(self) -> None:
        self.make_large_round(said={"settings": pixel.settings_digest(self.settings, "potions", "average")})
        self.settings = {**self.settings, "size": {"height": 9}}
        self.new_small = solid(GREEN, 12, 9)
        done = self.retouch(seed=5)
        why = done["pixel"]["kept_new"][0]["why"]
        self.assertIn("size", why)
        self.assertIn("changed since this picture was made", why)
        self.assertNotIn("changed shape", why)

    def test_a_method_that_the_catalogue_does_not_have_is_said_before_anything_is_sent(self) -> None:
        self.make_large_round(said={"method": "nonsense"})
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("nonsense", one["why"])
        self.refused("nonsense")
        self.assertEqual(self.calls, [])

    def test_a_command_step_that_the_project_has_not_approved_or_does_not_have_is_said_before_anything_is_sent(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"tidy": {"run": ["python", "tidy.py", "{out}"]}}})
        self.make_large_round()
        for name, words in (("tidy", ("tidy", "approve")), ("missing", ("missing", "keepcool.json"))):
            with self.subTest(name):
                self.settings = {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}, "clean": {"command": name}}}
                one = fix.show(self.project, "potions-01", self.home)["items"][0]
                self.assertEqual(one["how"], "approve" if name == "tidy" else "redo")
                for word in words:
                    self.assertIn(word, one["why"])
                self.refused(*words)
        self.assertEqual(self.calls, [])

    @staticmethod
    def no_unpacking() -> object:
        raise AssertionError("the pixels were unpacked")

    def tamper_large(self, content: bytes) -> None:
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        (folder / rounds.read(folder)["items"][0]["large"]).write_bytes(content)

    def png_with_pixels(self, width: int, height: int, raw: bytes) -> bytes:
        """A PNG whose header says width by height, 8 bits, and whose pixels are raw (already filtered rows)."""

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def test_a_large_picture_that_claims_more_pixels_than_a_picture_may_have_is_refused_before_its_pixels_are_unpacked(self) -> None:
        self.make_large_round()
        side = int(pictures.MAX_PIXELS**0.5) + 1
        self.tamper_large(self.png_with_pixels(side, side, b"\x00" * 100))
        with mock.patch.object(fix, "zlib", ZlibWith(self.no_unpacking)):
            one = fix.show(self.project, "potions-01", self.home)["items"][0]
            self.assertEqual(one["how"], "redo")
            self.assertIn("cannot be read", one["why"])
            self.assertIn("pixels", one["why"])
            self.refused("cannot be read")

    def test_a_large_picture_whose_header_is_not_the_size_of_the_numbers_of_its_reduction_is_refused_before_its_pixels_are_unpacked(self) -> None:
        self.make_large_round()
        self.tamper_large(self.png_with_pixels(41, 24, b"".join(b"\x00" + bytes(41 * 4) for _ in range(24))))
        with mock.patch.object(fix, "zlib", ZlibWith(self.no_unpacking)):
            one = fix.show(self.project, "potions-01", self.home)["items"][0]
            self.assertEqual(one["how"], "redo")
            self.assertIn("numbers", one["why"])
            self.refused("numbers")

    def test_the_pixels_of_a_large_picture_are_unpacked_in_pieces_and_never_past_what_the_header_says(self) -> None:
        self.make_large_round()
        expected = 24 * (1 + 40 * 4)
        self.tamper_large(self.png_with_pixels(40, 24, os.urandom(300 * 1024)))  # a great deal more than its header says, and too much to be read in one piece
        real, calls = zlib.decompressobj, []

        def spy() -> object:
            inner = real()

            class Spy:
                def decompress(self, data: bytes, limit: int = 0) -> bytes:
                    calls.append((len(data), limit))
                    return inner.decompress(data, limit)

                def __getattr__(self, name: str) -> object:
                    return getattr(inner, name)

            return Spy()

        with mock.patch.object(fix, "zlib", ZlibWith(spy)):
            fix.show(self.project, "potions-01", self.home)
        self.assertTrue(calls)
        self.assertTrue(all(0 < limit <= expected + 1 for _, limit in calls), calls)
        self.assertTrue(all(size <= 64 * 1024 for size, _ in calls), calls)

    def test_a_png_with_more_bytes_after_its_pixels_than_its_header_says_is_read_and_one_with_fewer_is_damaged(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        good = (folder / rounds.read(folder)["items"][0]["large"]).read_bytes()
        raw = zlib.decompress(b"".join(good[at + 8 : at + 8 + length] for at, length in self.chunks_of(good, b"IDAT")))
        self.tamper_large(self.png_with_pixels(40, 24, raw + b"\x00\x00\x00"))
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "retouch", one["why"])
        self.tamper_large(self.png_with_pixels(40, 24, raw[:-5]))
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.assertIn("not as many", one["why"])

    @staticmethod
    def chunks_of(data: bytes, wanted: bytes) -> "list[tuple[int, int]]":
        found, at = [], 8
        while at < len(data):
            length, kind = struct.unpack(">I4s", data[at : at + 8])
            if kind == wanted:
                found.append((at, length))
            at += 12 + length
        return found

    def test_a_command_that_only_needs_a_yes_is_told_as_approve_then_retouch_and_not_as_drawing_again(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"tidy": {"run": ["python", "tidy.py", "{out}"]}}})
        self.make_large_round()
        self.settings = {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}, "clean": {"command": "tidy"}}}
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "approve")
        self.assertIn("approve the command, then retouch", one["why"])
        self.assertNotIn("redo", one["why"])
        with self.assertRaises(FixError) as caught:
            self.retouch()
        self.assertIn("approve the command, then retouch", str(caught.exception))
        self.assertNotIn("generate redo", str(caught.exception))
        self.assertEqual(self.fake.history, {}, "nothing was sent")
        self.settings = {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}, "clean": {"command": "missing"}}}
        with self.assertRaises(FixError) as caught:
            self.retouch()
        self.assertIn("generate redo", str(caught.exception), "a command that is not there is not mended by a yes")

    def test_approve_is_said_only_when_a_yes_is_all_that_is_missing_after_looking_at_all_the_steps(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"tidy": {"run": ["python", "tidy.py", "{out}"]}}})
        self.make_large_round()
        names = [name for name in formats.PIXEL_STEPS if name != "reduce"]
        first, second = names[0], names[-1]  # the steps come in this order: the command that needs a yes is met before the one that does not exist
        self.settings = {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}, first: {"command": "tidy"}, second: {"command": "missing"}}}
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo", one["why"])
        self.assertNotIn("approve the command", one["why"])
        with self.assertRaises(FixError) as caught:
            self.retouch()
        self.assertNotIn("approve the command", str(caught.exception))
        self.assertIn("missing", str(caught.exception))
        self.assertEqual(pixel.blocked(self.project, self.settings, "potions", "average", lambda command: False)[1], False)
        self.settings = {"size": {"height": 8}, "steps": {"reduce": {"method": "average"}, first: {"command": "tidy"}, second: {"command": "tidy"}}}
        self.assertEqual(pixel.blocked(self.project, self.settings, "potions", "average", lambda command: False)[1], True)

    def test_the_old_settings_stay_in_the_origin_while_the_old_pixels_are_kept_so_that_the_next_retouch_warns_again(self) -> None:
        old = pixel.settings_digest(self.settings, "potions", "average")
        self.make_large_round(said={"settings": old})
        self.settings = {**self.settings, "steps": {**self.settings["steps"], "palette": {"colours": ["#ff0000"]}}}
        first = self.retouch(seed=5)
        self.assertEqual(first["pixel"]["stitched"], ["potion"])
        self.assertTrue(any("are not the ones this picture was made with" in text for text in first["warnings"]))
        item, _ = self.item_of()
        self.assertEqual(item["origin"]["pixel"]["settings"], old, "most of the picture still has the old look")
        self.answer("potions-02")
        shown = fix.show(self.project, "potions-02", self.home)["items"][0]
        self.assertTrue(any("are not the ones this picture was made with" in text for text in shown["warnings"]), shown)
        second = self.retouch("potions-02", seed=6)
        self.assertTrue(any("are not the ones this picture was made with" in text for text in second["warnings"]), second["warnings"])

    def test_the_new_settings_are_kept_in_the_origin_when_the_new_picture_is_all_there_is(self) -> None:
        self.make_large_round(said={"settings": pixel.settings_digest(self.settings, "potions", "average")})
        self.settings = {**self.settings, "size": {"height": 9}}
        self.new_small = solid(GREEN, 12, 9)
        self.retouch(seed=5)
        item, _ = self.item_of()
        self.assertEqual(item["origin"]["pixel"]["settings"], pixel.settings_digest(self.settings, "potions", "average"))

    # Numbers of a reduction that somebody wrote by hand

    def test_numbers_of_a_grid_that_would_run_for_ever_or_leave_no_cell_are_refused_in_words_at_once(self) -> None:
        for change in (
            {"cell": 1e-9}, {"cell": 1e-320}, {"cell": float("inf")}, {"cell": float("nan")}, {"cell": 10**400}, {"cell": 0.5}, {"cell": 41.0},
            {"phase": [10**400, 0.0]}, {"phase": [float("inf"), 0.0]}, {"phase": [-1.0, 0.0]}, {"phase": [5.0, 0.0]},
            {"from": [10**12, 24]}, {"from": [40, 10**400]}, {"cell": 1000.0, "cells": [0, 0]},
            {"from": [40, 4], "cell": 30.0, "cells": [1, 0], "first_cell_at": [0, 0]},
        ):
            with self.subTest(change=change):
                started = time.monotonic()
                with self.assertRaises(FixError):
                    fix.reduction_of({"pixel": {"numbers": {"reduce": {**GRID, **change}}}})
                self.assertLess(time.monotonic() - started, 1.0)

    def test_show_and_retouch_answer_at_once_for_numbers_that_would_run_for_ever(self) -> None:
        self.make_large_round(numbers={**GRID, "cell": 1e-9})
        started = time.monotonic()
        one = fix.show(self.project, "potions-01", self.home)["items"][0]
        self.assertEqual(one["how"], "redo")
        self.refused("grid")
        self.assertLess(time.monotonic() - started, 5.0)

    # What is said before anything is sent

    def test_a_large_picture_of_sixteen_bits_or_a_damaged_one_is_said_before_anything_is_sent(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        name = rounds.read(folder)["items"][0]["large"]
        original = (folder / name).read_bytes()
        for content, word in ((deep_png(40, 24), "16 bits"), (original[:70], "cannot be read")):
            with self.subTest(word):
                (folder / name).write_bytes(content)
                one = fix.show(self.project, "potions-01", self.home)["items"][0]
                self.assertEqual(one["how"], "redo")
                self.assertIn(word, one["why"])
                self.refused(word)

    def test_a_small_picture_of_sixteen_bits_or_a_damaged_one_is_said_before_anything_is_sent(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        name = rounds.read(folder)["items"][0]["file"]
        original = (folder / name).read_bytes()
        for content, word in ((deep_png(*SMALL), "16 bits"), (original[:40], "cannot be read")):
            with self.subTest(word):
                (folder / name).write_bytes(content)
                one = fix.show(self.project, "potions-01", self.home)["items"][0]
                self.assertEqual(one["how"], "redo")
                if word == "16 bits":
                    self.assertIn(word, one["why"])
                self.refused(word)

    def test_a_grey_profile_is_dropped_from_a_small_grey_picture_that_is_written_as_colour_and_it_is_said(self) -> None:
        self.make_large_round()
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        name = rounds.read(folder)["items"][0]["file"]
        (folder / name).write_bytes(grey_png(*SMALL, 168, [(b"gAMA", struct.pack(">I", 45455)), (b"iCCP", PROFILE)]))
        done = self.retouch(seed=5)
        item, newer = self.item_of()
        self.assertEqual([each[0] for each in pictures.colour_chunks((newer / item["file"]).read_bytes())], [b"gAMA"])
        self.assertTrue(any("grey" in text and "iCCP" in text for text in done["warnings"]), done["warnings"])

    # Ctrl-C while the chain runs

    def test_ctrl_c_while_the_chain_runs_still_makes_the_round_with_the_large_pictures_and_then_raises_again(self) -> None:
        self.make_large_round()
        self.interrupt = True
        with self.assertRaises(KeyboardInterrupt):
            self.retouch(images=2, seed=5)
        items = self.round_of("potions-02")["items"]
        self.assertEqual([each["id"] for each in items], ["potion", "potion-2"])
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        for each in items:
            self.assertIn("interrupted", each["pixel_refused"])
            self.assertNotIn("large", each)
            self.assertEqual(pictures.read((folder / each["file"]).read_bytes()).width, 40)


class RealChain(Voted):
    """The whole of it, with the chain of pixelart run for real in this Python (it needs Pillow and numpy)."""

    STYLE = {"size": {"height": 24}, "margin": 1, "steps": {"background": {}, "subject": {"keep": "largest"}, "reduce": {"method": "average"}, "clean": {}}}

    def setUp(self) -> None:
        if importlib.util.find_spec("PIL") is None or importlib.util.find_spec("numpy") is None:
            self.skipTest("Pillow and numpy are not installed here")
        super().setUp()
        pixel.use(self.home, sys.executable)
        (self.project / "keepcool" / "styles").mkdir()
        formats.write(self.project / "keepcool" / "styles" / "pix.json", "style", {"prompt": "pixel art", "pixel": self.STYLE})
        ground, red = (200, 190, 170, 255), (210, 40, 40, 255)
        rows = []
        for y in range(200):
            rows.append(b"".join(bytes(red if (x - 100) ** 2 + (y - 100) ** 2 <= 70 * 70 else ground) for x in range(200)))
        self.large = Picture(200, 200, b"".join(rows))
        before = self.project / "keepcool" / "made"
        before.mkdir()
        (before / "red.png").write_bytes(pictures.write_png(self.large))
        done = pixel.process(self.project, "pix", "potions", "red potion", [before / "red.png"], before / "small", self.home, lambda command: False)
        self.assertEqual(done["refused"], {})
        self.small_file, self.numbers = Path(done["files"][0]), done["numbers"]["red.png"]
        self.original = pictures.read(self.small_file.read_bytes())

    def test_a_marked_pixel_of_a_picture_that_was_really_made_small_is_made_again_from_its_large_picture_and_the_rest_is_what_it_was(self) -> None:
        source = self.art / "source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "red-big.png").write_bytes(pictures.write_png(self.large))
        applied = {**pixel.applied(self.STYLE, "potions"), "numbers": self.numbers}
        origin = {key: value for key, value in COMFY_ORIGIN.items() if key != "recipe"}
        self.make_round(origin={**origin, "style": "pix", "pixel": applied}, large="red-big.png", marks=[cells(10, 11, 12, 13, size=(self.original.width, self.original.height))])  # three by three: the clean step takes a single pixel of another colour for a speck
        done = self.retouch(seed=3, grow=0, feather=0)
        self.assertEqual(done["pixel"]["made"], ["potion"])
        self.assertEqual(done["pixel"]["refused"], [])
        item = rounds.read(self.project / "keepcool" / "rounds" / "potions-02")["items"][0]
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        small, large = pictures.read((folder / item["file"]).read_bytes()), pictures.read((folder / item["large"]).read_bytes())
        self.assertEqual((large.width, large.height, small.width, small.height), (200, 200, self.original.width, self.original.height))
        self.assertNotEqual(large, self.large)
        reduction = item["origin"]["pixel"]["numbers"]["reduce"]
        self.assertEqual({name: reduction[name] for name in fix._PLACE if name in reduction}, {name: self.numbers["reduce"][name] for name in fix._PLACE if name in reduction})
        for y in range(small.height):
            for x in range(small.width):
                place = (y * small.width + x) * 4
                if abs(x - 11) > 2 or abs(y - 12) > 2:
                    self.assertEqual(small.pixels[place : place + 4], self.original.pixels[place : place + 4], (x, y))
        red, green, blue, alpha = small.pixels[(12 * small.width + 11) * 4 : (12 * small.width + 11) * 4 + 4]
        self.assertEqual(alpha, 255)
        self.assertGreater(green, 2 * max(red, blue), "the marked pixel is made of what was drawn there, which is green")


class WithTheChain(unittest.TestCase):
    """The places that the numbers of the chain give are the places the chain took the pixels from: every pixel of a small picture made of flat squares is the colour of all of its part of the large one."""

    def setUp(self) -> None:
        try:
            from . import test_pixelart
        except unittest.SkipTest:
            self.skipTest("Pillow and numpy are not installed here")
        self.chain = test_pixelart
        self.np = test_pixelart.np

    def every_pixel_is_its_part(self, large: object, small: object, numbers: dict, trim: int = 0) -> int:
        reduction = fix.reduction_of({"pixel": {"numbers": {"reduce": numbers}}})
        height, width = small.shape[:2]  # type: ignore[attr-defined]
        checked = 0
        for y in range(height):
            for x in range(width):
                if small[y, x, 3] == 0:  # type: ignore[index]
                    continue
                mark = fix.large_marks(reduction, [cells(x, y, x, y, size=(width, height))], (width, height))["marks"][0]
                part = large[mark["y0"] + trim : mark["y1"] + 1 - trim, mark["x0"] + trim : mark["x1"] + 1 - trim]  # type: ignore[index]
                self.assertTrue((part == small[y, x]).all(), (x, y, mark))  # type: ignore[index]
                checked += 1
        return checked

    def test_a_fixed_size_with_a_clear_border_round_the_subject(self) -> None:
        sprite = self.chain.sprite(1, 8, 10)
        large = self.np.zeros((58, 70, 4), self.np.uint8)
        large[5:53, 7:67] = self.chain.scaled(sprite, 6)
        for method in ("average", "dominant"):
            with self.subTest(method):
                (made,), numbers, _ = self.chain.run(large, steps={"reduce": {"method": method}}, size={"height": 10}, margin=1, anchor="bottom")
                self.assertEqual((numbers["reduce"]["placed_at"], numbers["reduce"]["drawn"], numbers["reduce"]["to"], numbers["reduce"]["subject_box"]), ([1, 1], [10, 8], [12, 10], [7, 5, 67, 53]))
                self.assertEqual(self.every_pixel_is_its_part(large, made, numbers["reduce"]), 80)
                reduction = fix.reduction_of({"pixel": {"numbers": {"reduce": numbers["reduce"]}}})
                with self.assertRaises(FixError):
                    fix.large_marks(reduction, [cells(0, 0, 11, 0, size=(12, 10))], (12, 10))

    def test_margins_that_are_not_the_same_on_every_side_and_a_subject_that_does_not_fill_the_room(self) -> None:
        sprite = self.chain.sprite(2, 10, 9)
        large = self.np.zeros((70, 70, 4), self.np.uint8)
        large[4:64, 8:62] = self.chain.scaled(sprite, 6)
        for anchor in ("center", "top", "bottom"):
            with self.subTest(anchor):
                (made,), numbers, _ = self.chain.run(large, steps={"reduce": {"method": "average"}}, size={"height": 13, "width": 20}, margin={"left": 2, "top": 1, "right": 3, "bottom": 2}, anchor=anchor)
                self.assertEqual(numbers["reduce"]["drawn"], [9, 10])
                self.assertEqual(numbers["reduce"]["placed_at"], [5, 1])
                self.assertEqual(self.every_pixel_is_its_part(large, made, numbers["reduce"]), 90)

    def test_a_grid_that_starts_in_the_middle_of_a_square(self) -> None:
        small = self.chain.sprite(5)
        large = self.chain.scaled(small, 13)[8:, 5:]
        (made,), numbers, _ = self.chain.run(large, steps={"reduce": {"method": "grid"}}, margin=2, anchor="bottom")
        self.assertEqual((numbers["reduce"]["cell"], numbers["reduce"]["subject_box_in"]), (13.0, "small"))
        self.assertEqual(self.every_pixel_is_its_part(large, made, numbers["reduce"]), int((made[..., 3] > 0).sum()))

    def test_a_grid_whose_subject_has_a_clear_border_and_cells_that_are_not_whole(self) -> None:
        from PIL import Image

        small = self.chain.sprite(6, clear_border=True)
        for large, trim in ((self.chain.scaled(small, 13), 0), (self.np.array(Image.fromarray(small).resize((int(24 * 6.5), int(20 * 6.5)), Image.NEAREST)), 1)):  # squares of 6 and 7 pixels: the line between two is a pixel off
            with self.subTest(width=large.shape[1]):
                (made,), numbers, _ = self.chain.run(large, steps={"reduce": {"method": "grid"}}, margin={"left": 1, "top": 3, "right": 2, "bottom": 1}, anchor="top")
                self.assertGreater(numbers["reduce"]["subject_box"][0], 0, "the box is in the small grid and not at its corner")
                self.assertGreater(self.every_pixel_is_its_part(large, made, numbers["reduce"], trim), 100)
