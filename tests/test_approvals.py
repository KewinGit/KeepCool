"""What happens to approved pictures: kept in the project, listed, and carried into the product by the project's hook."""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from keepcool import approvals, formats, locks, rounds, trust, votes
from keepcool.approvals import ApprovalError, NotApproved

from .links_for_tests import link_folder, short_name
from .pictures_for_tests import BLUE, GREEN, RED, png, wav

NOW = "2026-02-01T10:00:00Z"

HOOK = """
import json, os, pathlib, shutil, sys

file, large, ident, subject, family, out = sys.argv[1:7]
with open("hook-log.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"file": file, "large": large, "id": ident, "subject": subject, "family": family, "out": out, "empty": not os.listdir(out), "variable": os.environ.get("KEEPCOOL_ID")}) + "\\n")
if os.environ.get("HOOK_FAIL_ON") == subject:
    print("the hook broke on " + subject)
    sys.exit(3)
mode, tag = os.environ.get("HOOK_MODE", "ok"), os.environ.get("HOOK_TAG", "")
product = pathlib.Path(out) / "product.json"
if mode == "ok":
    target = pathlib.Path("art-in-game") / (ident.replace("/", "-") + tag + ".png")
    target.parent.mkdir(exist_ok=True)
    source = pathlib.Path(file)
    shutil.copyfile(source if source.is_file() else next(source.iterdir()), target)
    product.write_text(json.dumps({"paths": [target.as_posix()]}))
elif mode == "outside":
    pathlib.Path("../outside.png").write_bytes(b"x")
    product.write_text(json.dumps({"paths": ["../outside.png"]}))
elif mode == "absolute":
    product.write_text(json.dumps({"paths": [str(pathlib.Path("hook-log.jsonl").resolve())]}))
elif mode == "missing":
    product.write_text(json.dumps({"paths": ["art-in-game/not-there.png"]}))
elif mode == "nonsense":
    product.write_text("this is not json")
elif mode == "shape":
    product.write_text(json.dumps({"paths": "art-in-game/one.png"}))
elif mode == "many":
    for name in ("a.png", "b.png"):
        pathlib.Path(name).write_bytes(b"x")
    product.write_text(json.dumps({"paths": ["a.png", "b.png"]}))
"""


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "game"
        self.home = self.root / "home"
        self.art = {
            "potion-1.png": png(RED),
            "potion-2.png": png(GREEN, 6, 6),
            "cry.wav": wav(),
            "swing/1.png": png(RED, 2, 2),
            "swing/2.png": png(GREEN, 2, 2),
        }
        for name, content in self.art.items():
            (self.project / "art" / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / "art" / name).write_bytes(content)
        self.folder = self.make_round()

    def make_round(self) -> Path:
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions")

    def vote(self, folder: Path, *approved: str, rejected: "tuple[str, ...]" = ()) -> None:
        items = [{"id": name, "choice": "like", "approved": True} for name in approved] + [{"id": name, "choice": "reject"} for name in rejected]
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"round": folder.name, "kind": "choose", "items": items}})
        votes.write(self.project, folder)

    def edit_round(self, folder: Path, item: str, **changes: object) -> None:
        document = rounds.read(folder)
        next(entry for entry in document["items"] if entry["id"] == item).update(changes)
        formats.write(folder / "round.json", "round", document)

    def add_large(self, folder: Path, item: str, content: "bytes | None" = None) -> bytes:
        content = content or png(BLUE, 32, 32)
        (folder / "images" / f"{item}-large.png").write_bytes(content)
        self.edit_round(folder, item, large=f"images/{item}-large.png")
        return content

    def store(self, name: "str | None" = None) -> dict:
        with mock.patch.object(formats, "timestamp", return_value=NOW):
            return approvals.store(self.project, self.folder.name if name is None else name)

    def registry(self) -> "list[dict]":
        path = self.project / "keepcool" / "registry.json"
        return formats.read(path, "registry")["approved"] if path.exists() else []

    def tree(self, root: "Path | None" = None) -> "dict[str, bytes]":
        root = root or self.project / "keepcool" / "approved"
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()} if root.exists() else {}

    def config(self, **config: object) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", config)


class Storing(Case):
    def setUp(self) -> None:
        super().setUp()
        self.large = self.add_large(self.folder, "potion-1")
        self.vote(self.folder, "potion-1", "swing", rejected=("potion-2",))

    def test_exactly_the_approved_items_are_kept_byte_for_byte(self) -> None:
        told = self.store()
        self.assertEqual(
            self.tree(),
            {
                "potions/potion-1/item.png": self.art["potion-1.png"],
                "potions/potion-1/large.png": self.large,
                "potions/swing/frames/000.png": self.art["swing/1.png"],
                "potions/swing/frames/001.png": self.art["swing/2.png"],
            },
        )
        self.assertEqual(told["stored"], ["potions/potion-1", "potions/swing"])
        self.assertEqual((told["kept"], told["problems"]), ([], []))

    def test_the_registry_says_what_each_one_is_and_where_it_came_from(self) -> None:
        self.store()
        document = rounds.read(self.folder)
        origins = {item["id"]: item["origin"] for item in document["items"]}
        where = "keepcool/approved/potions"
        self.assertEqual(
            self.registry(),
            [
                {
                    "id": "potions/potion-1",
                    "family": "potions",
                    "subject": "potion",
                    "type": "image",
                    "round": "potions-01",
                    "item": "potion-1",
                    "files": {"file": f"{where}/potion-1/item.png", "large": f"{where}/potion-1/large.png"},
                    "origin": origins["potion-1"],
                    "approved": NOW,
                    "product": None,
                },
                {
                    "id": "potions/swing",
                    "family": "potions",
                    "subject": "swing",
                    "type": "animation",
                    "round": "potions-01",
                    "item": "swing",
                    "files": {"frames": [{"file": f"{where}/swing/frames/000.png", "ms": 100}, {"file": f"{where}/swing/frames/001.png", "ms": 100}]},
                    "origin": origins["swing"],
                    "approved": NOW,
                    "product": None,
                },
            ],
        )

    def test_a_sound_is_kept_like_a_picture(self) -> None:
        folder = self.make_round()
        self.vote(folder, "cry")
        self.store(folder.name)
        self.assertEqual(self.tree()["potions/cry/item.wav"], self.art["cry.wav"])

    def test_a_second_run_adds_nothing_and_loses_nothing(self) -> None:
        self.store()
        before = (self.tree(), (self.project / "keepcool" / "registry.json").read_bytes())
        told = self.store()
        self.assertEqual((self.tree(), (self.project / "keepcool" / "registry.json").read_bytes()), before)
        self.assertEqual((told["stored"], told["kept"]), ([], ["potions/potion-1", "potions/swing"]))

    def test_an_entry_is_recognised_by_its_round_and_item_not_by_its_id(self) -> None:
        self.store()
        document = formats.read(self.project / "keepcool" / "registry.json", "registry")
        document["approved"][0]["id"] = "potions/renamed"
        formats.write(self.project / "keepcool" / "registry.json", "registry", document)
        self.store()
        self.assertEqual([entry["id"] for entry in self.registry()], ["potions/renamed", "potions/swing"])
        self.assertEqual(len(self.tree()), 4)

    def test_nothing_is_un_approved_by_itself(self) -> None:
        self.store()
        (self.project / "keepcool" / "votes" / "potions-01.json").unlink()
        self.vote_again_without_approval()
        before = self.tree()
        self.store()
        self.assertEqual((len(self.registry()), self.tree()), (2, before))

    def vote_again_without_approval(self) -> None:
        self.vote(self.folder, rejected=("potion-1", "swing"))

    def test_another_round_may_approve_another_picture_of_the_same_subject(self) -> None:
        self.store()
        second = self.make_round()
        self.vote(second, "potion-1")
        self.store(second.name)
        self.assertEqual([(entry["id"], entry["round"]) for entry in self.registry()], [("potions/potion-1", "potions-01"), ("potions/swing", "potions-01"), ("potions/potion-1-2", "potions-02")])
        self.assertEqual(self.tree()["potions/potion-1-2/item.png"], self.art["potion-1.png"])
        third = self.make_round()
        self.vote(third, "potion-1")
        self.store(third.name)
        self.assertEqual(self.registry()[-1]["id"], "potions/potion-1-3")

    def test_the_family_is_a_name_fit_for_a_folder(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="Potions & Pots / Big")
        self.vote(folder, "potion-1")
        self.store(folder.name)
        self.assertEqual(self.registry()[-1]["id"], "potions-pots-big/potion-1")
        self.assertEqual(self.registry()[-1]["family"], "Potions & Pots / Big")

    def test_a_round_that_was_not_voted_or_is_gone_or_is_no_name_is_refused(self) -> None:
        other = self.make_round()
        with self.assertRaisesRegex(ApprovalError, "not been voted"):
            self.store(other.name)
        for name in ("../potions-01", "potions-01/..", "", "Potions-01"):
            with self.subTest(name=name), self.assertRaisesRegex(ApprovalError, "not the name of a round"):
                self.store(name)
        rounds._remove_tree(self.folder)
        with self.assertRaisesRegex(ApprovalError, "cleaned away"):
            self.store()
        self.assertEqual((self.registry(), self.tree()), ([], {}))

    def test_a_round_with_nothing_approved_keeps_nothing(self) -> None:
        other = self.make_round()
        self.vote(other, rejected=("potion-1",))
        told = self.store(other.name)
        self.assertEqual((told["stored"], self.registry(), self.tree()), ([], [], {}))


class WhatIsWrongInTheRound(Case):
    def setUp(self) -> None:
        super().setUp()
        self.vote(self.folder, "potion-1", "potion-2", "swing")

    def only_the_others(self, wrong: str, words: str) -> dict:
        told = self.store()
        self.assertEqual([entry["id"] for entry in self.registry()], [f"potions/{name}" for name in ("potion-1", "potion-2", "swing") if name != wrong])
        self.assertEqual([problem["item"] for problem in told["problems"]], [wrong])
        self.assertIn(words, told["problems"][0]["problem"])
        self.assertFalse((self.project / "keepcool" / "approved" / "potions" / wrong).exists())
        return told

    def test_a_path_that_leaves_the_round_is_told_and_the_others_go_on(self) -> None:
        (self.project / "secret.png").write_bytes(png(BLUE))
        for name in ("../../../secret.png", "../../../../secret.png", "images/../../potion-2.png", "images\\..\\..\\..\\secret.png", str(self.project / "secret.png"), "C:/secret.png", "/secret.png", "\\\\host\\share\\secret.png"):
            with self.subTest(path=name):
                self.edit_round(self.folder, "potion-2", file=name)
                self.only_the_others("potion-2", "round")
                self.reset()

    def reset(self) -> None:
        (self.project / "keepcool" / "registry.json").unlink(missing_ok=True)
        rounds._remove_tree(self.project / "keepcool" / "approved")

    def test_a_link_that_leads_out_of_the_round_is_not_followed(self) -> None:
        (self.project / "secret.png").write_bytes(png(BLUE))
        link = self.folder / "images" / "linked.png"
        try:
            os.symlink(self.project / "secret.png", link)
        except (OSError, NotImplementedError):
            self.skipTest("this system makes no symbolic links for this user")
        self.edit_round(self.folder, "potion-2", file="images/linked.png")
        self.only_the_others("potion-2", "round")

    def test_a_frame_that_leaves_the_round_loses_the_whole_animation(self) -> None:
        (self.project / "secret.png").write_bytes(png(BLUE))
        self.edit_round(self.folder, "swing", frames=[{"file": "images/swing/000.png", "ms": 100}, {"file": "../../../secret.png", "ms": 100}])
        self.only_the_others("swing", "round")

    def test_a_large_picture_that_leaves_the_round_loses_the_item(self) -> None:
        (self.project / "secret.png").write_bytes(png(BLUE))
        self.edit_round(self.folder, "potion-2", large="../../../secret.png")
        self.only_the_others("potion-2", "round")

    def test_a_file_that_is_gone_is_told_and_the_others_go_on(self) -> None:
        (self.folder / "images" / "potion-2.png").unlink()
        self.only_the_others("potion-2", "gone")

    def test_a_frame_or_a_large_picture_that_is_gone_loses_the_item(self) -> None:
        (self.folder / "images" / "swing" / "001.png").unlink()
        self.only_the_others("swing", "gone")
        self.reset()
        self.edit_round(self.folder, "potion-2", large="images/nothing.png")
        (self.folder / "images" / "swing" / "001.png").write_bytes(png(GREEN, 2, 2))
        self.only_the_others("potion-2", "gone")

    def test_a_large_picture_is_a_picture(self) -> None:
        (self.folder / "images" / "potion-2-large.wav").write_bytes(wav())
        self.edit_round(self.folder, "potion-2", large="images/potion-2-large.wav")
        self.only_the_others("potion-2", "not a kind of file")

    def test_a_kind_of_file_that_is_not_taken_is_refused(self) -> None:
        (self.folder / "images" / "potion-2.exe").write_bytes(b"MZ")
        self.edit_round(self.folder, "potion-2", file="images/potion-2.exe")
        self.only_the_others("potion-2", "not a kind of file")

    def test_an_item_the_round_does_not_have_is_told(self) -> None:
        document = rounds.read(self.folder)
        document["items"] = [item for item in document["items"] if item["id"] != "swing"]
        formats.write(self.folder / "round.json", "round", document)
        self.only_the_others("swing", "has no item")

    def test_an_item_without_any_file_is_told(self) -> None:
        document = rounds.read(self.folder)
        del next(item for item in document["items"] if item["id"] == "potion-2")["file"]
        formats.write(self.folder / "round.json", "round", document)
        self.only_the_others("potion-2", "no file")

    def test_an_id_that_is_not_a_name_for_a_folder_is_told(self) -> None:
        for name in ("../escape", "a/b", "Big", ".", "", "x\0y"):
            with self.subTest(item=name):
                self.edit_round(self.folder, "potion-2", id=name)
                self.vote_unchanged_but_for(name)

    def vote_unchanged_but_for(self, name: str) -> None:
        document = formats.read(self.project / "keepcool" / "votes" / "potions-01.json", "votes")
        next(item for item in document["items"] if item["id"] == "potion-2")["id"] = name
        formats.write(self.project / "keepcool" / "votes" / "potions-01.json", "votes", document)
        told = self.store()
        self.assertEqual(sorted(entry["item"] for entry in self.registry()), ["potion-1", "swing"])
        self.assertEqual(len(told["problems"]), 1)
        self.assertEqual(self.tree().keys() & {"potions/escape/item.png"}, set())
        self.assertFalse((self.project / "escape").exists())
        self.reset()
        document = formats.read(self.project / "keepcool" / "votes" / "potions-01.json", "votes")
        next(item for item in document["items"] if item["id"] == name)["id"] = "potion-2"
        formats.write(self.project / "keepcool" / "votes" / "potions-01.json", "votes", document)
        self.edit_round(self.folder, name, id="potion-2")


class Where(Case):
    def setUp(self) -> None:
        super().setUp()
        self.vote(self.folder, "potion-1")

    def test_they_may_be_kept_elsewhere_in_the_project(self) -> None:
        self.config(folders={"approved": "art/approved"})
        self.store()
        self.assertEqual(self.tree(self.project / "art" / "approved"), {"potions/potion-1/item.png": self.art["potion-1.png"]})
        self.assertEqual(self.registry()[0]["files"], {"file": "art/approved/potions/potion-1/item.png"})
        self.assertFalse((self.project / "keepcool" / "approved").exists())

    def test_other_folders_of_the_config_are_no_concern_of_this(self) -> None:
        self.config(folders={"rounds": "keepcool/rounds"})
        self.store()
        self.assertEqual(list(self.tree()), ["potions/potion-1/item.png"])

    def test_a_folder_that_leaves_the_project_or_is_not_for_this_is_refused(self) -> None:
        for where in ("../elsewhere", "art/../../elsewhere", "/elsewhere", "C:/elsewhere", "\\elsewhere", ".", "", "keepcool/rounds/here", "keepcool/Votes", "keepcool", "KeepCool/.", ".git/approved", ".GIT/approved", "art/.Git", 3, "a\0b"):
            with self.subTest(where=where):
                self.config(folders={"approved": where})
                with self.assertRaisesRegex(ApprovalError, '"folders"'):
                    self.store()
                self.assertEqual((self.registry(), self.tree()), ([], {}))
        self.assertFalse((self.root / "elsewhere").exists())

    def test_a_link_that_leads_out_of_the_project_is_refused(self) -> None:
        (self.root / "elsewhere").mkdir()
        try:
            os.symlink(self.root / "elsewhere", self.project / "linked", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system makes no symbolic links for this user")
        self.config(folders={"approved": "linked/approved"})
        with self.assertRaisesRegex(ApprovalError, '"folders"'):
            self.store()
        self.assertEqual(list((self.root / "elsewhere").iterdir()), [])

    def test_the_pictures_never_go_among_the_rounds(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="rounds")
        self.vote(folder, "potion-1")
        self.config(folders={"approved": "keepcool"})
        before = self.tree(self.project / "keepcool" / "rounds")
        with self.assertRaisesRegex(ApprovalError, '"folders"'):
            self.store(folder.name)
        self.assertEqual(self.tree(self.project / "keepcool" / "rounds"), before)

    def test_the_folder_of_git_is_refused_by_its_short_name_and_through_a_link(self) -> None:
        (self.project / ".git").mkdir()
        names = []
        with contextlib.suppress(unittest.SkipTest):
            names.append(short_name(self.project / ".git").name)
        with contextlib.suppress(unittest.SkipTest):
            link_folder(self.project / ".git", self.project / "linked")
            names.append("linked")
        for name in names:
            with self.subTest(name=name):
                self.config(folders={"approved": f"{name}/approved"})
                with self.assertRaisesRegex(ApprovalError, '"folders"'):
                    self.store()
        self.assertEqual(list((self.project / ".git").iterdir()), [])

    def test_a_family_with_no_name_does_not_stop_the_store(self) -> None:
        formats.write(self.folder / "round.json", "round", {**rounds.read(self.folder), "family": "  "})
        self.assertEqual(self.store()["stored"], ["family/potion-1"])
        self.assertEqual([(entry["family"], entry["files"]["file"]) for entry in self.registry()], [("family", "keepcool/approved/family/potion-1/item.png")])

    def test_a_folder_that_is_a_file_is_told(self) -> None:
        (self.project / "keepcool").mkdir(exist_ok=True)
        (self.project / "keepcool" / "approved").write_bytes(b"in the way")
        with self.assertRaises(OSError):
            self.store()
        self.assertEqual(self.registry(), [])


class Crashing(Case):
    """A crash at any step leaves nothing or the whole entry, and the next run finishes the work."""

    def setUp(self) -> None:
        super().setUp()
        self.add_large(self.folder, "potion-1")
        self.vote(self.folder, "potion-1", "swing")
        self.store()
        self.finished = (self.tree(), (self.project / "keepcool" / "registry.json").read_bytes())
        self.forget()

    def forget(self) -> None:
        (self.project / "keepcool" / "registry.json").unlink(missing_ok=True)
        rounds._remove_tree(self.project / "keepcool" / "approved")

    def count(self) -> "dict[str, int]":
        counted = {"_copy_file": 0, "_publish": 0}

        def counting(name: str) -> object:
            original = getattr(approvals, name)

            def count_one(*arguments: object) -> object:
                counted[name] += 1
                return original(*arguments)  # type: ignore[operator]

            return count_one

        with contextlib.ExitStack() as stack:
            for name in counted:
                stack.enter_context(mock.patch.object(approvals, name, counting(name)))
            self.store()
        self.forget()
        return dict(counted)

    def whole(self) -> None:
        """Every entry there is has all its files, and every folder of the approved ones has its entry."""
        entries = self.registry()
        for entry in entries:
            where = entry["files"]
            paths = [where["file"]] if "file" in where else [frame["file"] for frame in where["frames"]]
            for path in paths + ([where["large"]] if "large" in where else []):
                self.assertTrue((self.project / path).is_file(), path)

    def crash_at(self, seam: str, number: int, hard: bool) -> None:
        calls = {"n": 0}
        if seam == "registry":
            original = formats.write

            def failing(path: object, kind: object, data: object) -> None:
                if kind == "registry":
                    raise KeyboardInterrupt("the machine stopped")
                original(path, kind, data)  # type: ignore[arg-type]

            patches = [mock.patch.object(approvals.formats, "write", failing)]
        else:
            original = getattr(approvals, seam)

            def failing(*arguments: object) -> object:  # type: ignore[misc]
                calls["n"] += 1
                if calls["n"] == number:
                    raise KeyboardInterrupt("the machine stopped")
                return original(*arguments)

            patches = [mock.patch.object(approvals, seam, failing)]
        if hard:
            patches.append(mock.patch.object(approvals, "_forget", lambda folder: None))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with self.assertRaises(KeyboardInterrupt):
                self.store()
        self.whole()
        if not hard:
            self.assertEqual((self.registry(), self.tree()), ([], {}), "a crash that is told leaves nothing behind")
        self.store()
        self.assertEqual((self.tree(), (self.project / "keepcool" / "registry.json").read_bytes()), self.finished)

    def test_a_crash_at_every_copy_publication_and_at_the_registry(self) -> None:
        counted = self.count()
        self.assertGreaterEqual(counted["_copy_file"], 4)
        self.assertEqual(counted["_publish"], 2)
        for hard in (False, True):
            for seam in ("_copy_file", "_publish"):
                for number in range(1, counted[seam] + 1):
                    with self.subTest(seam=seam, number=number, hard=hard):
                        self.forget()
                        self.crash_at(seam, number, hard)
            with self.subTest(seam="registry", hard=hard):
                self.forget()
                self.crash_at("registry", 0, hard)

    def test_a_crash_after_the_first_round_leaves_what_was_stored_before(self) -> None:
        self.store()
        second = self.make_round()
        self.vote(second, "potion-2")
        with mock.patch.object(approvals.formats, "write", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.store(second.name)
        self.assertEqual((self.tree(), (self.project / "keepcool" / "registry.json").read_bytes()), self.finished)

    def test_a_folder_left_by_a_crash_is_taken_over_if_it_is_the_same(self) -> None:
        self.store()
        (self.project / "keepcool" / "registry.json").unlink()
        self.store()
        self.assertEqual((self.tree(), (self.project / "keepcool" / "registry.json").read_bytes()), self.finished)

    def test_a_folder_that_holds_other_files_is_never_written_over(self) -> None:
        mine = self.project / "keepcool" / "approved" / "potions" / "potion-1"
        mine.mkdir(parents=True)
        (mine / "item.png").write_bytes(b"somebody's own file")
        (mine / "notes.txt").write_bytes(b"and a note")
        self.store()
        self.assertEqual((mine / "item.png").read_bytes(), b"somebody's own file")
        self.assertEqual((mine / "notes.txt").read_bytes(), b"and a note")
        self.assertEqual([entry["id"] for entry in self.registry()], ["potions/potion-1-2", "potions/swing"])
        self.assertEqual(self.tree()["potions/potion-1-2/item.png"], self.art["potion-1.png"])

    def test_a_folder_with_the_same_names_and_other_bytes_is_not_taken_over(self) -> None:
        mine = self.project / "keepcool" / "approved" / "potions" / "potion-1"
        mine.mkdir(parents=True)
        for name in ("item.png", "large.png"):
            (mine / name).write_bytes(b"somebody's own file")
        self.store()
        self.assertEqual(self.registry()[0]["id"], "potions/potion-1-2")
        self.assertEqual((mine / "item.png").read_bytes(), b"somebody's own file")

    def test_a_folder_with_the_same_files_and_more_is_not_taken_over(self) -> None:
        self.store()
        (self.project / "keepcool" / "registry.json").unlink()
        (self.project / "keepcool" / "approved" / "potions" / "potion-1" / "notes.txt").write_bytes(b"a note")
        self.store()
        self.assertEqual(self.registry()[0]["id"], "potions/potion-1-2")

    def test_what_a_crash_left_while_copying_is_cleared_on_the_next_run(self) -> None:
        stale = self.project / "keepcool" / "approved" / "potions" / ".kc-dead.tmp"
        stale.mkdir(parents=True)
        (stale / "item.png").write_bytes(b"half")
        mine = self.project / "keepcool" / "approved" / "potions" / ".my-own-hidden-folder"
        mine.mkdir()
        self.store()
        self.assertFalse(stale.exists())
        self.assertTrue(mine.is_dir(), "only what this module made is cleared")
        self.assertEqual(set(self.tree()) - set(self.finished[0]), set())


class AtTheSameTime(Case):
    def slowly(self) -> "contextlib.AbstractContextManager[object]":
        original = approvals._copy_file

        def slow(*arguments: object) -> object:
            time.sleep(0.05)
            return original(*arguments)  # type: ignore[arg-type]

        return mock.patch.object(approvals, "_copy_file", slow)

    def together(self, *rounds_to_store: str) -> "list[BaseException]":
        problems: "list[BaseException]" = []
        barrier = threading.Barrier(len(rounds_to_store))

        def work(name: str) -> None:
            try:
                barrier.wait(10)
                approvals.store(self.project, name)
            except BaseException as error:
                problems.append(error)

        with self.slowly():
            threads = [threading.Thread(target=work, args=(name,)) for name in rounds_to_store]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        return problems

    def test_two_stores_of_two_rounds_lose_nothing(self) -> None:
        second = self.make_round()
        self.vote(self.folder, "potion-1", "potion-2")
        self.vote(second, "potion-1", "swing")
        self.assertEqual(self.together(self.folder.name, second.name), [])
        found = sorted(entry["id"] for entry in self.registry())
        self.assertEqual(found, ["potions/potion-1", "potions/potion-1-2", "potions/potion-2", "potions/swing"])
        for entry in self.registry():
            self.assertTrue((self.project / entry["files"].get("file", entry["files"].get("frames", [{}])[0].get("file", "none"))).is_file())
        self.assertEqual(len(self.tree()), 5)

    def test_two_stores_of_the_same_round_make_one_entry_each(self) -> None:
        self.vote(self.folder, "potion-1", "swing")
        self.assertEqual(self.together(self.folder.name, self.folder.name, self.folder.name), [])
        self.assertEqual(sorted(entry["id"] for entry in self.registry()), ["potions/potion-1", "potions/swing"])
        self.assertEqual(len(self.tree()), 3)


class Listing(Case):
    def setUp(self) -> None:
        super().setUp()
        self.vote(self.folder, "potion-1", "potion-2", "swing")
        self.store()
        self.other = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="Swords")
        self.vote(self.other, "swing")
        self.store(self.other.name)

    def ids(self, **filters: str) -> "list[str]":
        return [entry["id"] for entry in approvals.listing(self.project, **filters)]

    def test_everything_without_a_filter_and_nothing_without_a_registry(self) -> None:
        self.assertEqual(self.ids(), ["potions/potion-1", "potions/potion-2", "potions/swing", "swords/swing"])
        self.assertEqual(approvals.listing(self.root), [])

    def test_by_family_by_subject_and_both(self) -> None:
        self.assertEqual(self.ids(family="swords"), ["swords/swing"])
        self.assertEqual(self.ids(family="Swords"), ["swords/swing"])
        self.assertEqual(self.ids(subject="potion"), ["potions/potion-1", "potions/potion-2"])
        self.assertEqual(self.ids(subject="Swing"), ["potions/swing", "swords/swing"])
        self.assertEqual(self.ids(family="potions", subject="swing"), ["potions/swing"])
        self.assertEqual(self.ids(family="nobody"), [])


class Hooked(Case):
    """A project with a hook that a person approved, and three pictures kept."""

    def setUp(self) -> None:
        super().setUp()
        self.add_large(self.folder, "potion-1")
        self.vote(self.folder, "potion-1", "potion-2", "swing")
        self.store()
        (self.project / "hook.py").write_text(HOOK, encoding="utf-8")
        self.command = {"run": [sys.executable, "hook.py", "{file}", "{large}", "{id}", "{subject}", "{family}", "{out}"]}
        self.declare(self.command)
        self.approve()

    def declare(self, command: "dict | None", **more: object) -> None:
        commands = {"carry-to-game": command} if command else {}
        self.config(commands=commands, **({"hook": "carry-to-game"} if command else {}), **more)

    def approve(self, command: "dict | None" = None) -> None:
        command = command or self.command
        trust._record(self.home, self.project, {"c1": {"run": command["run"], "cwd": ".", "name": "carry-to-game"}}, {"c1": "approve"})

    def carry(self, *ids: str, **environment: str) -> dict:
        with mock.patch.dict(os.environ, environment), mock.patch.object(formats, "timestamp", return_value=NOW):
            return approvals.carry(self.project, list(ids), trust.allowed(self.project, self.home))

    def calls(self) -> "list[dict]":
        path = self.project / "hook-log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def entry(self, name: str) -> dict:
        return next(entry for entry in self.registry() if entry["id"] == name)



class Carrying(Hooked):
    def test_the_hook_runs_once_per_entry_and_says_where_each_went(self) -> None:
        told = self.carry("potions/potion-1", "potions/swing")
        self.assertEqual(self.entry("potions/potion-1")["product"], {"at": NOW, "paths": ["art-in-game/potions-potion-1.png"]})
        self.assertEqual(self.entry("potions/swing")["product"], {"at": NOW, "paths": ["art-in-game/potions-swing.png"]})
        self.assertIsNone(self.entry("potions/potion-2")["product"])
        self.assertEqual([item["id"] for item in told["carried"]], ["potions/potion-1", "potions/swing"])
        self.assertEqual(told["problems"], [])
        self.assertEqual((self.project / "art-in-game" / "potions-potion-1.png").read_bytes(), self.art["potion-1.png"])
        self.assertEqual(len(self.calls()), 2)

    def test_the_placeholders_are_what_the_entry_is(self) -> None:
        self.carry("potions/potion-1", "potions/swing")
        picture, animation = self.calls()
        kept = self.project / "keepcool" / "approved" / "potions"
        self.assertEqual((Path(picture["file"]), Path(picture["large"])), (kept / "potion-1" / "item.png", kept / "potion-1" / "large.png"))
        self.assertEqual((picture["id"], picture["subject"], picture["family"], picture["variable"]), ("potions/potion-1", "potion", "potions", "potions/potion-1"))
        self.assertEqual((Path(animation["file"]), animation["large"]), (kept / "swing" / "frames", ""))
        for call in (picture, animation):
            self.assertTrue(call["empty"], "the folder to write into is empty")
            self.assertFalse(Path(call["out"]).exists(), "and is gone afterwards")

    def test_a_value_is_never_searched_for_placeholders(self) -> None:
        document = formats.read(self.project / "keepcool" / "registry.json", "registry")
        document["approved"][0]["subject"] = "{out} {id} {file}"
        formats.write(self.project / "keepcool" / "registry.json", "registry", document)
        self.carry("potions/potion-1")
        self.assertEqual(self.calls()[0]["subject"], "{out} {id} {file}")

    def test_without_a_product_the_entry_says_only_that_it_was_carried(self) -> None:
        self.carry("potions/potion-1", HOOK_MODE="none")
        self.assertEqual(self.entry("potions/potion-1")["product"], {"at": NOW, "paths": []})

    def test_carried_again_the_new_product_replaces_the_old_one_which_goes_to_earlier(self) -> None:
        self.carry("potions/potion-1")
        with mock.patch.object(formats, "timestamp", return_value="2026-02-02T10:00:00Z"):
            with mock.patch.dict(os.environ, {"HOOK_TAG": "-b"}):
                approvals.carry(self.project, ["potions/potion-1"], trust.allowed(self.project, self.home))
        self.assertEqual(
            self.entry("potions/potion-1")["product"],
            {"at": "2026-02-02T10:00:00Z", "paths": ["art-in-game/potions-potion-1-b.png"], "earlier": [{"at": NOW, "paths": ["art-in-game/potions-potion-1.png"]}]},
        )
        with mock.patch.object(formats, "timestamp", return_value="2026-02-03T10:00:00Z"):
            with mock.patch.dict(os.environ, {"HOOK_TAG": "-c"}):
                approvals.carry(self.project, ["potions/potion-1"], trust.allowed(self.project, self.home))
        product = self.entry("potions/potion-1")["product"]
        self.assertEqual((product["at"], [old["at"] for old in product["earlier"]]), ("2026-02-03T10:00:00Z", [NOW, "2026-02-02T10:00:00Z"]))
        self.assertNotIn("earlier", product["earlier"][0])

    def test_it_runs_only_for_the_entries_named(self) -> None:
        self.carry("potions/swing")
        self.assertEqual([call["id"] for call in self.calls()], ["potions/swing"])

    def test_nothing_named_runs_nothing(self) -> None:
        with self.assertRaisesRegex(ApprovalError, "named"):
            self.carry()
        self.assertEqual(self.calls(), [])

    def test_an_id_that_no_entry_has_is_told(self) -> None:
        told = self.carry("potions/nothing", "potions/swing")
        self.assertEqual(([problem["id"] for problem in told["problems"]], [item["id"] for item in told["carried"]]), (["potions/nothing"], ["potions/swing"]))
        self.assertEqual([call["id"] for call in self.calls()], ["potions/swing"])

    def test_it_does_not_run_unless_a_person_approved_this_line(self) -> None:
        trust._record(self.home, self.project, {"c1": {"run": self.command["run"], "cwd": ".", "name": "carry-to-game"}}, {"c1": "reject"})
        with self.assertRaises(NotApproved):
            self.carry("potions/potion-1")
        self.assertEqual((self.calls(), self.entry("potions/potion-1")["product"]), ([], None))

    def test_it_does_not_run_if_nobody_was_ever_asked(self) -> None:
        (self.home / "approved.json").unlink()
        with self.assertRaises(NotApproved):
            self.carry("potions/potion-1")
        self.assertEqual(self.calls(), [])

    def test_a_changed_line_asks_again(self) -> None:
        changed = {"run": [*self.command["run"], "extra"]}
        self.declare(changed)
        with self.assertRaises(NotApproved):
            self.carry("potions/potion-1")
        self.assertEqual(self.calls(), [])
        self.approve(changed)
        self.assertEqual(len(self.carry("potions/potion-1")["carried"]), 1)

    def test_a_hook_that_names_no_command_or_none_is_told(self) -> None:
        self.declare(None)
        with self.assertRaisesRegex(ApprovalError, "no hook"):
            self.carry("potions/potion-1")
        self.config(hook="not-declared", commands={})
        with self.assertRaisesRegex(ApprovalError, "not-declared"):
            self.carry("potions/potion-1")
        self.config(hook="carry-to-game", commands={"carry-to-game": {"run": "python"}})
        with self.assertRaisesRegex(ApprovalError, "carry-to-game"):
            self.carry("potions/potion-1")
        self.assertEqual(self.calls(), [])

    def test_a_failure_is_told_and_the_others_go_on_and_its_entry_is_unchanged(self) -> None:
        self.carry("potions/potion-1")
        before = self.entry("potions/potion-1")
        told = self.carry("potions/potion-1", "potions/swing", "potions/potion-2", HOOK_FAIL_ON="potion", HOOK_TAG="-x")
        self.assertEqual([item["id"] for item in told["carried"]], ["potions/swing"])
        self.assertEqual([problem["id"] for problem in told["problems"]], ["potions/potion-1", "potions/potion-2"])
        self.assertIn("the hook broke on potion", told["problems"][0]["problem"])
        self.assertEqual(self.entry("potions/potion-1"), before)
        self.assertIsNone(self.entry("potions/potion-2")["product"])
        self.assertEqual(self.entry("potions/swing")["product"]["paths"], ["art-in-game/potions-swing-x.png"])

    def test_what_the_hook_says_that_cannot_be_believed_changes_nothing(self) -> None:
        for mode, words in (
            ("outside", "inside the project"),
            ("absolute", "inside the project"),
            ("missing", "not there"),
            ("nonsense", "product.json"),
            ("shape", "paths"),
        ):
            with self.subTest(mode=mode):
                before = self.registry()
                told = self.carry("potions/potion-1", HOOK_MODE=mode)
                self.assertEqual((told["carried"], [problem["id"] for problem in told["problems"]]), ([], ["potions/potion-1"]))
                self.assertIn(words, told["problems"][0]["problem"])
                self.assertEqual(self.registry(), before)

    def test_a_path_through_a_link_that_leads_out_of_the_project_is_refused(self) -> None:
        (self.root / "elsewhere").mkdir()
        (self.root / "elsewhere" / "x.png").write_bytes(b"x")
        try:
            os.symlink(self.root / "elsewhere", self.project / "link", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system makes no symbolic links for this user")
        script = HOOK.replace('elif mode == "missing":', 'elif mode == "link":\n    product.write_text(json.dumps({"paths": ["link/x.png"]}))\nelif mode == "missing":')
        (self.project / "hook.py").write_text(script, encoding="utf-8")
        told = self.carry("potions/potion-1", HOOK_MODE="link")
        self.assertIn("inside the project", told["problems"][0]["problem"])
        self.assertIsNone(self.entry("potions/potion-1")["product"])

    def test_what_one_hook_says_wrongly_does_not_lose_what_the_others_did(self) -> None:
        script = HOOK + 'elif mode == "bad" and subject == "potion":\n    shutil.copyfile("said.txt", product)\n'
        (self.project / "hook.py").write_text(script, encoding="utf-8")
        for says, words in (
            ('{"paths": ["."]}', "the project itself"),
            ('{"paths": ["./"]}', "the project itself"),
            ('{"paths": [""]}', "inside the project"),
            ("[" * 100_000, "not JSON"),
            ('{"paths": ["\\ud800"]}', ""),
            ('{"paths": ["' + "a" * 1_000_001 + '"]}', "too large"),
        ):
            with self.subTest(says=says[:20]):
                (self.project / "said.txt").write_text(says, encoding="utf-8")
                for name in ("potions/potion-1", "potions/swing"):
                    self.forget_product(name)
                told = self.carry("potions/potion-1", "potions/swing", HOOK_MODE="bad")
                self.assertEqual(([problem["id"] for problem in told["problems"]], [item["id"] for item in told["carried"]]), (["potions/potion-1"], ["potions/swing"]))
                self.assertIsNone(self.entry("potions/potion-1")["product"])
                self.assertIsNotNone(self.entry("potions/swing")["product"])
                self.assertIn(words, told["problems"][0]["problem"])

    def forget_product(self, name: str) -> None:
        path = self.project / "keepcool" / "registry.json"
        document = formats.read(path, "registry")
        next(entry for entry in document["approved"] if entry["id"] == name)["product"] = None
        formats.write(path, "registry", document)

    def test_a_hook_that_stops_the_run_does_not_lose_what_the_ones_before_did(self) -> None:
        original = approvals.rounds.run_command

        def stopped(*arguments: object, **more: str) -> None:
            if more["id"] == "potions/swing":
                raise SystemExit(143)
            original(*arguments, **more)  # type: ignore[arg-type]

        with mock.patch.object(approvals.rounds, "run_command", stopped), self.assertRaises(SystemExit):
            self.carry("potions/potion-1", "potions/swing", "potions/potion-2")
        self.assertIsNotNone(self.entry("potions/potion-1")["product"])
        self.assertIsNone(self.entry("potions/swing")["product"])

    def test_a_result_that_cannot_be_written_down_is_told_and_the_others_go_on(self) -> None:
        original, holding = approvals.rounds.run_command, []

        def with_the_lock_taken(*arguments: object, **more: str) -> None:
            original(*arguments, **more)  # type: ignore[arg-type]
            while holding:
                holding.pop().__exit__(None, None, None)
            if more["id"] == "potions/potion-1":  # somebody else writes the registry while this one wants to
                held = locks.alone(self.project / "keepcool" / "registry.json")
                held.__enter__()
                holding.append(held)

        with mock.patch.object(locks, "WAIT_S", 0.3), mock.patch.object(approvals.rounds, "run_command", with_the_lock_taken):
            told = self.carry("potions/potion-1", "potions/swing")
        self.assertEqual(([problem["id"] for problem in told["problems"]], [item["id"] for item in told["carried"]]), (["potions/potion-1"], ["potions/swing"]))
        self.assertIn("the hook ran", told["problems"][0]["problem"])
        self.assertIsNone(self.entry("potions/potion-1")["product"])

    def test_a_work_folder_of_a_hook_that_is_at_work_is_left_and_an_old_one_is_removed(self) -> None:
        new, old = (self.project / "keepcool" / f".carrying-{name}" for name in ("new", "old"))
        for folder in (new, old):
            folder.mkdir()
        os.utime(old, (1, 1))
        self.carry("potions/potion-1")
        self.assertEqual((new.is_dir(), old.exists()), (True, False))

    def test_a_product_with_several_paths_is_kept_in_order(self) -> None:
        self.carry("potions/potion-1", HOOK_MODE="many")
        self.assertEqual(self.entry("potions/potion-1")["product"]["paths"], ["a.png", "b.png"])

    def test_a_file_that_was_removed_from_the_approved_ones_is_told(self) -> None:
        (self.project / "keepcool" / "approved" / "potions" / "potion-1" / "item.png").unlink()
        told = self.carry("potions/potion-1", "potions/swing")
        self.assertEqual(([problem["id"] for problem in told["problems"]], [item["id"] for item in told["carried"]]), (["potions/potion-1"], ["potions/swing"]))

    def test_what_another_store_wrote_while_the_hook_ran_is_not_lost(self) -> None:
        second = self.make_round()
        self.vote(second, "potion-2")
        original = approvals.rounds.run_command

        def meanwhile(*arguments: object, **more: object) -> None:
            if not (self.project / "meanwhile").exists():
                (self.project / "meanwhile").write_bytes(b"")
                self.store(second.name)
            original(*arguments, **more)  # type: ignore[arg-type]

        with mock.patch.object(approvals.rounds, "run_command", meanwhile):
            self.carry("potions/potion-1")
        self.assertEqual(len(self.registry()), 4)
        self.assertIsNotNone(self.entry("potions/potion-1")["product"])


class FromTheCommandLine(Hooked):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(formats, "timestamp", return_value=NOW):
            code = approvals.main([arguments[0], "--project", str(self.project), *arguments[1:]])
        return code, out.getvalue(), err.getvalue()

    def test_store_says_in_json_what_it_kept(self) -> None:
        other = self.make_round()
        self.vote(other, "potion-1")
        code, out, err = self.run_main("store", "--round", other.name)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"round": "potions-02", "stored": ["potions/potion-1-2"], "kept": [], "problems": [], "earlier": {"potions/potion-1-2": ["potions/potion-1", "potions/potion-2"]}})
        code, out, err = self.run_main("store", "--round", other.name)
        self.assertEqual((code, json.loads(out)["kept"]), (0, ["potions/potion-1-2"]))

    def test_store_that_could_not_keep_something_fails_in_one_line_and_still_says_the_rest(self) -> None:
        (self.folder / "images" / "potion-1.png").unlink()
        self.store_after_clean()
        code, out, err = self.run_main("store", "--round", self.folder.name)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["problems"][0]["item"], "potion-1")
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertTrue(err.startswith("keepcool: "))

    def store_after_clean(self) -> None:
        (self.project / "keepcool" / "registry.json").unlink()
        rounds._remove_tree(self.project / "keepcool" / "approved")

    def test_list_says_the_entries_with_filters(self) -> None:
        code, out, err = self.run_main("list", "--family", "potions", "--subject", "swing")
        self.assertEqual((code, err, [entry["id"] for entry in json.loads(out)]), (0, "", ["potions/swing"]))
        code, out, _ = self.run_main("list")
        self.assertEqual(len(json.loads(out)), 3)

    def test_carry_by_id_and_by_round(self) -> None:
        code, out, err = self.run_main("carry", "--home", str(self.home), "--id", "potions/swing", "--id", "potions/potion-2")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([item["id"] for item in json.loads(out)["carried"]], ["potions/swing", "potions/potion-2"])
        code, out, _ = self.run_main("carry", "--home", str(self.home), "--round", self.folder.name)
        self.assertEqual((code, len(json.loads(out)["carried"])), (0, 3))

    def test_carry_needs_something_named_and_a_yes(self) -> None:
        code, out, err = self.run_main("carry", "--home", str(self.home))
        self.assertEqual((code, out), (2, ""))
        code, out, err = self.run_main("carry", "--home", str(self.root / "nobody"), "--id", "potions/swing")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("approve", err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.calls(), [])

    def test_a_registry_that_cannot_be_read_is_told_and_left_as_it_is(self) -> None:
        path = self.project / "keepcool" / "registry.json"
        path.write_text("{ not json", encoding="utf-8")
        for arguments in (("list",), ("store", "--round", self.folder.name), ("carry", "--id", "potions/swing", "--home", str(self.home))):
            with self.subTest(arguments=arguments):
                code, out, err = self.run_main(*arguments)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("registry.json", err)
                self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(path.read_text(encoding="utf-8"), "{ not json")

    def test_a_round_that_was_not_voted_is_told_in_one_line(self) -> None:
        other = self.make_round()
        code, out, err = self.run_main("store", "--round", other.name)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not been voted", err)

    def test_the_one_door_leads_here(self) -> None:
        from importlib import import_module

        kc = import_module("kc")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = kc.main(["approve", "list", "--project", str(self.project)])
        self.assertEqual((code, len(json.loads(out.getvalue()))), (0, 3))


if __name__ == "__main__":
    unittest.main()
