"""The export of approved animations: one sheet and one JSON of KeepCool's for each family."""

import contextlib
import io
import json
import struct
import zlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, export, formats, pictures, rounds, votes
from keepcool.pictures import Picture

from .pictures_for_tests import BLUE, CLEAR, GREEN, RED, gif, png


def pixel(picture: Picture, x: int, y: int) -> bytes:
    start = (y * picture.width + x) * 4
    return picture.pixels[start : start + 4]


def parts_file(*frames: dict) -> dict:
    """A parts file of one part with no masks; each frame is {"size": [w, h], "points": {...}}."""
    return {"format": "keepcool/parts", "version": 1, "parts": ["body"], "frames": list(frames)}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        self.art = self.project / "art"
        self.art.mkdir(parents=True)
        self.turn = 0

    def animation(self, subject: str, *frames: "tuple[bytes, ...]", parts: "dict | None" = None, ms: int = 100, **fields: object) -> dict:
        """An item of sources.json: the frames are (PNG bytes,) and are written in art/<subject>/."""
        listed = []
        for position, (content, *_) in enumerate(frames):
            (self.art / subject).mkdir(exist_ok=True)
            (self.art / subject / f"{position}.png").write_bytes(content)
            listed.append({"file": f"{subject}/{position}.png", "ms": ms})
        item: dict = {"id": subject, "subject": subject, "frames": listed, **fields}
        if parts is not None:
            (self.art / f"{subject}.parts.json").write_text(json.dumps(parts), encoding="utf-8")
            item["parts"] = f"{subject}.parts.json"
        return item

    def still(self, subject: str, content: "bytes | None" = None) -> dict:
        (self.art / f"{subject}.png").write_bytes(content or png(RED))
        return {"id": subject, "subject": subject, "file": f"{subject}.png"}

    def round_of(self, family: str, *items: dict) -> Path:
        formats.write(self.art / "sources.json", "sources", {"items": list(items)})
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family=family)

    def approve(self, family: str, *items: dict) -> dict:
        """A round of these items, every one approved, and what approvals.store() says."""
        folder = self.round_of(family, *items)
        answers = [{"id": rounds.slug(item["id"]), "choice": "like", "approved": True} for item in items]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": answers}})
        votes.write(self.project, folder)
        return approvals.store(self.project, folder.name)

    def configure(self, **section: object) -> None:
        (self.project / "keepcool").mkdir(exist_ok=True)
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"export": section})

    def cli(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = export.main(["--project", str(self.project), *arguments])
        return code, out.getvalue(), err.getvalue()

    def exported(self, *arguments: str) -> dict:
        code, out, err = self.cli(*arguments)
        self.assertEqual((code, err), (0, ""), err)
        return json.loads(out)

    def sheet(self, folder: str, family: str) -> "tuple[dict, Picture]":
        base = self.project / folder
        return formats.read(base / f"{family}.json", "sheet"), pictures.read_png((base / f"{family}.png").read_bytes())


class Layout(Case):
    def test_frames_of_different_sizes_are_put_on_one_origin(self) -> None:
        # The origins are the bottom centres: (3, 3) of a 6 by 4 frame and (2, 5) of a 4 by 6 one.
        self.approve("knight", self.animation("walk", (png(RED, 6, 4),), (png(GREEN, 4, 6),)))
        self.exported("--family", "knight", "--to", "out")
        document, image = self.sheet("out", "knight")
        self.assertEqual((document["cell"], document["origin"], document["columns"], document["image"]), ([6, 6], [3, 5], 2, "knight.png"))
        self.assertEqual((image.width, image.height), (12, 6))
        first, second = document["animations"]["walk"]["frames"]
        self.assertEqual((first, second), ({"cell": 0, "ms": 100}, {"cell": 1, "ms": 100}))
        # The 6 by 4 frame has its origin at (3, 5) of the cell: it covers x 0-5, y 2-5.
        self.assertEqual([pixel(image, x, y) for x, y in ((0, 2), (5, 5), (0, 1), (5, 1))], [RED, RED, CLEAR, CLEAR])
        # The 4 by 6 frame, in cell 1, covers x 1-4, y 0-5.
        self.assertEqual([pixel(image, 6 + x, y) for x, y in ((1, 0), (4, 5), (0, 0), (5, 0), (0, 5))], [GREEN, GREEN, CLEAR, CLEAR, CLEAR])

    def test_the_origin_of_a_frame_is_its_point_in_the_parts_where_it_has_one(self) -> None:
        # Frame 0 says its origin is the top left corner; frame 1 has no point, so its bottom centre (2, 2) counts.
        parts = parts_file({"size": [4, 3], "points": {"origin": [0, 0]}}, {"size": [4, 3], "points": {}})
        self.approve("knight", self.animation("walk", (png(RED, 4, 3),), (png(GREEN, 4, 3),), parts=parts))
        self.exported("--all", "--to", "out")
        document, image = self.sheet("out", "knight")
        self.assertEqual((document["cell"], document["origin"]), ([6, 5], [2, 2]))
        self.assertEqual([pixel(image, x, y) for x, y in ((2, 2), (5, 4), (1, 2), (2, 1))], [RED, RED, CLEAR, CLEAR])
        self.assertEqual([pixel(image, 6 + x, y) for x, y in ((0, 0), (3, 2), (4, 2), (0, 3))], [GREEN, GREEN, CLEAR, CLEAR])

    def test_the_parts_travel_with_the_approval(self) -> None:
        parts = parts_file({"size": [4, 3], "points": {"origin": [1, 1]}})
        self.approve("knight", self.animation("walk", (png(RED, 4, 3),), parts=parts))
        files = approvals.listing(self.project)[0]["files"]
        self.assertEqual(json.loads((self.project / files["parts"]).read_text(encoding="utf-8"))["frames"][0]["points"], {"origin": [1, 1]})

    def test_every_animation_starts_a_row_and_subjects_are_in_alphabetical_order(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),), (png(GREEN),), (png(BLUE),)), self.animation("attack", (png(GREEN),), (png(RED),)))
        self.exported("--all", "--to", "out", "--columns", "2")
        document, image = self.sheet("out", "knight")
        self.assertEqual(list(document["animations"]), ["attack", "walk"])
        self.assertEqual(document["columns"], 2)
        attack, walk = document["animations"]["attack"], document["animations"]["walk"]
        self.assertEqual((attack["start"], [frame["cell"] for frame in attack["frames"]]), (0, [0, 1]))
        self.assertEqual((walk["start"], [frame["cell"] for frame in walk["frames"]]), (2, [2, 3, 4]))
        self.assertEqual((image.width, image.height), (2 * 4, 3 * 4))
        self.assertEqual([pixel(image, 0, 0), pixel(image, 4, 0), pixel(image, 0, 4), pixel(image, 4, 4), pixel(image, 0, 8), pixel(image, 4, 8)], [GREEN, RED, RED, GREEN, BLUE, CLEAR])

    def test_the_next_animation_starts_at_the_next_row_not_the_next_cell(self) -> None:
        self.approve("knight", self.animation("a", (png(RED),), (png(GREEN),), (png(BLUE),)), self.animation("b", (png(RED),)))
        self.exported("--all", "--to", "out", "--columns", "2")
        animations = self.sheet("out", "knight")[0]["animations"]
        self.assertEqual((animations["a"]["start"], animations["b"]["start"]), (0, 4))

    def test_a_gif_frame_longer_than_a_round_allows_is_cut_to_it(self) -> None:
        (self.art / "blink.gif").write_bytes(gif((0, 10000), (1, 5)))
        self.approve("knight", {"id": "blink", "subject": "blink", "file": "blink.gif"})
        self.exported("--all", "--to", "out")
        self.assertEqual([frame["ms"] for frame in self.sheet("out", "knight")[0]["animations"]["blink"]["frames"]], [60000, 50])

    def test_a_row_is_no_wider_than_the_longest_animation(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),), (png(GREEN),)))
        self.exported("--all", "--to", "out")
        self.assertEqual(self.sheet("out", "knight")[0]["columns"], 2)
        self.exported("--all", "--to", "out", "--columns", "1")
        document, image = self.sheet("out", "knight")
        self.assertEqual((document["columns"], image.width, image.height), (1, 4, 8))

    def test_the_latest_approved_animation_of_a_subject_is_the_one_exported_and_stills_are_not(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)), self.still("shield"))
        self.approve("knight", self.animation("walk", (png(BLUE),)))
        self.exported("--all", "--to", "out")
        document, image = self.sheet("out", "knight")
        self.assertEqual(list(document["animations"]), ["walk"])
        self.assertEqual(pixel(image, 0, 0), BLUE)

    def test_a_frame_that_is_not_a_png_or_gif_stops_the_export_and_names_it(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        entry = approvals.listing(self.project)[0]
        (self.project / entry["files"]["frames"][0]["file"]).write_bytes(b"\xff\xd8\xff\xe0" + bytes(32))
        code, _, err = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("walk", err)
        self.assertIn("JPEG", err)
        self.assertFalse((self.project / "out").exists())

    def test_parts_that_no_longer_fit_the_frames_stop_the_export(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED, 4, 3),), parts=parts_file({"size": [4, 3], "points": {"origin": [0, 0]}})))
        entry = approvals.listing(self.project)[0]
        (self.project / entry["files"]["parts"]).write_text(json.dumps(parts_file({"size": [5, 3], "points": {}})), encoding="utf-8")
        code, _, err = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("frame 0", err)


class LoopAndSignals(Case):
    def test_what_the_project_wrote_reaches_the_json(self) -> None:
        signals = [{"frame": 1, "name": "hit"}, {"frame": 0, "name": "whoosh"}]
        self.approve("knight", self.animation("attack", (png(),), (png(),), loop=False, signals=signals), self.animation("walk", (png(),)))
        self.exported("--all", "--to", "out")
        document, _ = self.sheet("out", "knight")
        self.assertEqual((document["animations"]["attack"]["loop"], document["animations"]["attack"]["signals"]), (False, signals))
        self.assertEqual((document["animations"]["walk"]["loop"], document["animations"]["walk"]["signals"]), (True, []))

    def test_a_round_refuses_a_signal_outside_the_animation_or_without_a_name(self) -> None:
        for bad in ([{"frame": 2, "name": "hit"}], [{"frame": -1, "name": "hit"}], [{"frame": True, "name": "hit"}], [{"frame": 0, "name": ""}], [{"frame": 0, "name": "x" * 65}], [{"frame": 0, "name": "a\nb"}], [{"frame": 0}], ["hit"], "hit"):
            with self.subTest(signals=bad), self.assertRaisesRegex(rounds.RoundError, "signals"):
                self.round_of("knight", self.animation("walk", (png(),), (png(),), signals=bad))

    def test_a_round_refuses_a_loop_that_is_not_true_or_false(self) -> None:
        with self.assertRaisesRegex(rounds.RoundError, "loop"):
            self.round_of("knight", self.animation("walk", (png(),), loop="no"))

    def test_a_still_has_no_loop(self) -> None:
        with self.assertRaisesRegex(rounds.RoundError, "animation"):
            self.round_of("knight", {**self.still("shield"), "loop": True})

    def test_a_round_that_was_changed_by_hand_keeps_the_item_from_being_stored(self) -> None:
        folder = self.round_of("knight", self.animation("walk", (png(),)))
        document = rounds.read(folder)
        document["items"][0]["signals"] = [{"frame": 5, "name": "hit"}]
        formats.write(folder / "round.json", "round", document)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": [{"id": "walk", "choice": "like", "approved": True}]}})
        votes.write(self.project, folder)
        answer = approvals.store(self.project, folder.name)
        self.assertEqual(answer["stored"], [])
        self.assertIn("signals", answer["problems"][0]["problem"])


class TheSheetKind(Case):
    def document(self) -> dict:
        return {
            "image": "k.png",
            "cell": [4, 4],
            "columns": 2,
            "origin": [2, 3],
            "animations": {"walk": {"start": 0, "frames": [{"cell": 0, "ms": 100}, {"cell": 1, "ms": 100}], "loop": True, "signals": [{"frame": 1, "name": "step"}]}},
        }

    def refused(self, document: dict, *words: str) -> None:
        with self.assertRaises(formats.FormatError) as caught:
            formats.write(self.root / "x.json", "sheet", document)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_a_good_document_is_written_and_read_back(self) -> None:
        formats.write(self.root / "x.json", "sheet", self.document())
        self.assertEqual(formats.read(self.root / "x.json", "sheet")["animations"]["walk"]["start"], 0)

    def test_what_is_wrong_is_named(self) -> None:
        def changed(path: "tuple[str, ...]", value: object) -> dict:
            document = self.document()
            target = document
            for name in path[:-1]:
                target = target[name]
            target[path[-1]] = value
            return document

        walk = ("animations", "walk")
        for path, value, word in (
            (("cell",), [0, 4], "cell"),
            (("origin",), [4, 0], "origin"),
            (("columns",), 0, "columns"),
            (("image",), "a/b.png", "image"),
            ((*walk, "start"), 1, "start"),
            ((*walk, "frames"), [], "frames"),
            ((*walk, "loop"), "yes", "loop"),
            ((*walk, "signals"), [{"frame": 2, "name": "x"}], "signals"),
            ((*walk, "frames"), [{"cell": 0, "ms": 100}, {"cell": 0, "ms": 100}], "already"),
            ((*walk, "frames"), [{"cell": 0, "ms": 0}], "ms"),
            ((*walk, "frames"), [{"cell": 0, "ms": 100}, {"cell": 2, "ms": 100}], "must be in cell 1"),
        ):
            with self.subTest(path=path):
                self.refused(changed(path, value), word)

    def test_two_animations_cannot_share_a_cell(self) -> None:
        document = self.document()
        document["animations"]["run"] = {"start": 0, "frames": [{"cell": 0, "ms": 50}], "loop": True, "signals": []}
        self.refused(document, "already")

    def test_an_export_section_with_a_bad_field_is_refused(self) -> None:
        for section, word in (({"to": "../out"}, "to"), ({"to": "/out"}, "to"), ({"to": "."}, "to"), ({"to": "keepcool/x"}, "keepcool/"), ({"to": "keepcool."}, "keepcool/"), ({"columns": 0}, "columns"), ({"columns": "8"}, "columns"), ({"on_approval": "yes"}, "on_approval"), ({"on_approval": True}, "needs a")):
            with self.subTest(section=section), self.assertRaisesRegex(formats.FormatError, word):
                formats.write(self.root / "keepcool.json", "config", {"export": section})


class Commands(Case):
    def test_the_same_approved_pictures_give_the_same_bytes(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED, 6, 4),), (png(GREEN, 4, 6),)), self.animation("idle", (png(BLUE),)))
        self.exported("--all", "--to", "one")
        self.exported("--all", "--to", "two")
        for name in ("knight.png", "knight.json"):
            self.assertEqual((self.project / "one" / name).read_bytes(), (self.project / "two" / name).read_bytes())
        self.assertNotIn(b"tIME", (self.project / "one" / "knight.png").read_bytes())
        before = (self.project / "one" / "knight.png").read_bytes()
        self.exported("--all", "--to", "one")
        self.assertEqual((self.project / "one" / "knight.png").read_bytes(), before)

    def test_a_family_or_all_of_them(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.approve("mage", self.animation("cast", (png(GREEN),)))
        self.approve("props", self.still("barrel"))
        answer = self.exported("--family", "mage", "--to", "out")
        self.assertEqual([one["family"] for one in answer["exported"]], ["mage"])
        self.assertEqual(sorted(path.name for path in (self.project / "out").iterdir()), ["mage.aseprite.json", "mage.json", "mage.png", "mage.tres"])
        self.assertNotIn("skipped", answer)
        answer = self.exported("--all", "--to", "all")
        self.assertEqual([one["family"] for one in answer["exported"]], ["knight", "mage"])
        self.assertEqual(answer["skipped"], ["props"])
        self.assertEqual(answer["exported"][0]["animations"], ["walk"])
        self.assertEqual(answer["exported"][0]["image"], "all/knight.png")
        self.assertEqual(sorted(path.name for path in (self.project / "all").iterdir()), ["knight.aseprite.json", "knight.json", "knight.png", "knight.tres", "mage.aseprite.json", "mage.json", "mage.png", "mage.tres"])

    def test_the_family_is_found_by_its_name_or_the_name_of_its_folder(self) -> None:
        self.approve("Dark Knight", self.animation("walk", (png(RED),)))
        for name in ("Dark Knight", "dark-knight"):
            with self.subTest(name=name):
                self.assertEqual(self.exported("--family", name, "--to", "out")["exported"][0]["image"], "out/dark-knight.png")

    def test_the_configuration_gives_the_folder_and_the_columns(self) -> None:
        self.configure(to="sheets/art", columns=1)
        self.approve("knight", self.animation("walk", (png(RED),), (png(GREEN),)))
        answer = self.exported("--all")
        self.assertEqual((answer["exported"][0]["image"], answer["exported"][0]["columns"]), ("sheets/art/knight.png", 1))
        self.exported("--all", "--to", "other", "--columns", "2")
        self.assertEqual(self.sheet("other", "knight")[0]["columns"], 2)

    def test_without_a_folder_the_command_says_so(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        code, out, err = self.cli("--all")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("--to", err)

    def test_a_destination_outside_the_project_is_refused(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        for where in ("../out", str(self.root / "out"), "keepcool/sheets", "keepcool", "keepcool.", "keepcool./sheets", "keepcool /sheets", "Keepcool/x", ".", "a/../../out"):
            with self.subTest(where=where):
                code, out, err = self.cli("--all", "--to", where)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("keepcool: "), err)
        self.assertFalse((self.root / "out").exists())

    def test_a_destination_through_a_link_is_refused(self) -> None:
        from .links_for_tests import link_folder

        self.approve("knight", self.animation("walk", (png(RED),)))
        (self.root / "elsewhere").mkdir()
        link_folder(self.project / "linked", self.root / "elsewhere")
        code, _, err = self.cli("--all", "--to", "linked/sheets")
        self.assertEqual(code, 1)
        self.assertIn("link", err)
        self.assertEqual(list((self.root / "elsewhere").iterdir()), [])

    def test_nothing_approved_says_so(self) -> None:
        code, out, err = self.cli("--all", "--to", "out")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no animation or sound is approved", err)
        self.assertFalse((self.project / "out").exists())

    def test_a_family_of_stills_or_one_that_is_not_there_says_so(self) -> None:
        self.approve("props", self.still("barrel"))
        code, _, err = self.cli("--family", "props", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("no approved animation", err)
        code, _, err = self.cli("--family", "ghosts", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn('"ghosts"', err)
        self.assertFalse((self.project / "out").exists())

    def test_one_family_that_cannot_be_exported_leaves_the_others_unwritten(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.approve("mage", self.animation("cast", (png(GREEN),)))
        entry = approvals.listing(self.project, "mage")[0]
        (self.project / entry["files"]["frames"][0]["file"]).write_bytes(b"not a picture")
        code, _, _ = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertFalse((self.project / "out").exists())

    def test_columns_out_of_range_are_refused(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        for columns in ("0", "1025", "-1"):
            with self.subTest(columns=columns):
                code, out, err = self.cli("--all", "--to", "out", "--columns", columns)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("columns", err)
        self.assertFalse((self.project / "out").exists())

    def test_the_folder_of_keepcool_is_never_written_in_whatever_it_is_called(self) -> None:
        self.approve("registry", self.animation("walk", (png(RED),)))
        before = (self.project / "keepcool" / "registry.json").read_bytes()
        for where in ("keepcool.", "keepcool"):
            code, _, _ = self.cli("--family", "registry", "--to", where)
            self.assertEqual(code, 1)
        self.assertEqual((self.project / "keepcool" / "registry.json").read_bytes(), before)
        self.assertEqual(len(approvals.listing(self.project)), 1)

    def test_a_json_of_the_project_that_is_not_a_sheet_is_not_replaced(self) -> None:
        self.approve("sources", self.animation("walk", (png(RED),)))
        before = (self.art / "sources.json").read_bytes()
        code, _, err = self.cli("--family", "sources", "--to", "art")
        self.assertEqual(code, 1)
        self.assertIn("art/sources.json", err)
        self.assertEqual((self.art / "sources.json").read_bytes(), before)
        self.assertFalse((self.art / "sources.png").exists())

    def test_a_picture_of_the_project_with_the_name_of_the_sheet_is_not_replaced(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        (self.project / "out").mkdir()
        (self.project / "out" / "knight.png").write_bytes(b"mine")
        code, _, err = self.cli("--all", "--to", "out")
        self.assertEqual(code, 1)
        self.assertIn("out/knight.png", err)
        self.assertEqual((self.project / "out" / "knight.png").read_bytes(), b"mine")
        self.assertFalse((self.project / "out" / "knight.json").exists())

    def test_times_are_rounded_and_kept_between_1_and_60000_so_a_sheet_is_always_valid(self) -> None:
        self.approve("aknight", self.animation("walk", (png(RED),), (png(GREEN),), (png(BLUE),), (png(RED),)))
        self.approve("mage", self.animation("cast", (png(GREEN),)))
        path = self.project / "keepcool" / "registry.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for frame, ms in zip(document["approved"][0]["files"]["frames"], (70000, 100.5, 0.2, 100.4)):
            frame["ms"] = ms
        path.write_text(json.dumps(document), encoding="utf-8")
        self.assertEqual(len(approvals.listing(self.project)), 2)  # an old registry with such times still loads
        self.exported("--all", "--to", "out")
        walk = self.sheet("out", "aknight")[0]["animations"]["walk"]
        self.assertEqual([frame["ms"] for frame in walk["frames"]], [60000, 101, 1, 100])
        self.assertTrue((self.project / "out" / "mage.json").is_file())

    def test_the_colour_chunks_of_the_frames_are_kept_only_if_they_all_have_the_same(self) -> None:
        def with_srgb(data: bytes) -> bytes:
            body = b"\0"
            chunk = struct.pack(">I", 1) + b"sRGB" + body + struct.pack(">I", zlib.crc32(b"sRGB" + body))
            return data[:33] + chunk + data[33:]

        self.approve("knight", self.animation("walk", (with_srgb(png(RED)),), (with_srgb(png(GREEN)),)))
        self.exported("--all", "--to", "same")
        self.assertEqual(pictures.colour_chunks((self.project / "same" / "knight.png").read_bytes()), [(b"sRGB", b"\0")])
        self.approve("mage", self.animation("cast", (with_srgb(png(RED)),), (png(GREEN),)))
        self.exported("--family", "mage", "--to", "mixed")
        self.assertEqual(pictures.colour_chunks((self.project / "mixed" / "mage.png").read_bytes()), [])

    def test_the_registry_refuses_signals_and_times_that_cannot_be_exported(self) -> None:
        self.approve("knight", self.animation("walk", (png(RED),)))
        path = self.project / "keepcool" / "registry.json"
        good = path.read_text(encoding="utf-8")
        for change, word in (
            (lambda entry: entry.update(signals=[{"frame": 9, "name": "x"}]), "signals"),
            (lambda entry: entry.update(loop="yes"), "loop"),
            (lambda entry: entry["files"]["frames"][0].update(ms=0), "ms"),
            (lambda entry: entry["files"]["frames"][0].update(ms=-5), "ms"),
            (lambda entry: entry["files"]["frames"][0].update(ms="100"), "ms"),
            (lambda entry: entry["files"]["frames"][0].update(ms=True), "ms"),
        ):
            with self.subTest(word=word):
                document = json.loads(good)
                change(document["approved"][0])
                path.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaisesRegex(formats.FormatError, word):
                    formats.read(path, "registry")
        path.write_text(good, encoding="utf-8")

    def test_the_door_knows_the_command(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("door", Path(export.__file__).parent.parent / "kc.py")
        door = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(door)  # type: ignore[union-attr]
        self.assertIn("export", door.COMMANDS)


class OnApproval(Case):
    def test_an_approval_exports_the_family_by_itself_when_the_project_says_so(self) -> None:
        self.configure(to="sheets", on_approval=True)
        answer = self.approve("knight", self.animation("walk", (png(RED),)), self.still("shield"))
        self.assertEqual([one["image"] for one in answer["export"]["exported"]], ["sheets/knight.png"])
        self.assertEqual(self.sheet("sheets", "knight")[0]["animations"]["walk"]["start"], 0)

    def test_only_the_families_that_got_an_animation_are_exported(self) -> None:
        self.configure(to="sheets", on_approval=True)
        self.approve("knight", self.animation("walk", (png(RED),)))
        answer = self.approve("props", self.still("barrel"))
        self.assertNotIn("export", answer)
        self.assertEqual(sorted(path.name for path in (self.project / "sheets").iterdir()), ["knight.aseprite.json", "knight.json", "knight.png", "knight.tres"])

    def test_it_is_the_same_sheet_as_the_command_makes(self) -> None:
        self.configure(to="sheets", on_approval=True)
        self.approve("knight", self.animation("walk", (png(RED),)))
        self.exported("--all", "--to", "by-hand")
        self.assertEqual((self.project / "sheets" / "knight.json").read_bytes(), (self.project / "by-hand" / "knight.json").read_bytes())
        self.assertEqual((self.project / "sheets" / "knight.png").read_bytes(), (self.project / "by-hand" / "knight.png").read_bytes())

    def test_without_the_switch_nothing_is_exported(self) -> None:
        self.configure(to="sheets")
        answer = self.approve("knight", self.animation("walk", (png(RED),)))
        self.assertNotIn("export", answer)
        self.assertFalse((self.project / "sheets").exists())

    def test_a_store_that_has_nothing_new_exports_nothing(self) -> None:
        self.configure(to="sheets", on_approval=True)
        self.approve("knight", self.animation("walk", (png(RED),)))
        with mock.patch.object(export, "run", side_effect=AssertionError("exported again")):
            folder = next((self.project / "keepcool" / "rounds").iterdir())
            self.assertEqual(approvals.store(self.project, folder.name)["stored"], [])

    def test_an_export_that_fails_does_not_undo_the_approval(self) -> None:
        self.configure(to="sheets", on_approval=True)
        with mock.patch.object(export, "run", side_effect=export.ExportError("the disk is full")):
            answer = self.approve("knight", self.animation("walk", (png(RED),)))
        self.assertEqual(answer["export_problem"], "the disk is full")
        self.assertEqual(len(answer["stored"]), 1)
        self.assertEqual(len(approvals.listing(self.project)), 1)


if __name__ == "__main__":
    unittest.main()
