"""Correcting one picture outside a round: where it came from, the mask of the marks, the retouch against the fake ComfyUI, and what is refused."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, fix, formats, pictures, rounds, server, votes
from keepcool.comfy import Comfy, Saved
from keepcool.fix import FixError
from keepcool.pictures import Picture

from . import fake_comfy
from .fake_comfy import FakeComfy
from .pictures_for_tests import GREEN, RED, png, solid
from .test_generate import TEXT_NODE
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
        self.make_round(marks=[])
        path = self.project / "keepcool" / "votes" / "potions-01.json"
        document = formats.read(path, "votes")
        document["items"][0]["almost"]["marks"] = [box(1.5, 1.5, 2, 2)]
        formats.write(path, "votes", document)
        self.refused("nothing of the picture", grow=0, feather=0)

    def test_a_picture_that_was_not_drawn_by_comfyui_is_refused(self) -> None:
        self.make_round(origin={"from": "file", "path": "art/a.png"})
        self.refused("not drawn by ComfyUI")

    def test_an_item_with_a_large_version_is_refused(self) -> None:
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

    def test_a_large_version_makes_it_redone(self) -> None:
        (self.art / "source").mkdir(parents=True)
        (self.art / "source" / "potion-large.png").write_bytes(pictures.write_png(self.original))
        self.make_round(large="potion-large.png")
        self.assertEqual(self.show()["items"][0]["how"], "redo")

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

