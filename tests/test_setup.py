"""Setting up a project and this machine, and cleaning away the rounds that are done with.

Cleaning deletes files, so most of what is here is about what must never be deleted: a round nobody voted, a round whose
page is open, a round that a later one corrects, anything that is not a round, and anything that a link points to.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import approvals, formats, locks, rounds, rules, setup, votes

from .links_for_tests import junction
from .pictures_for_tests import RED, png

ROOT = Path(__file__).resolve().parent.parent
DOOR = ROOT / "plugin" / "kc.py"
SKILL = ROOT / "plugin" / "skills" / "kc-setup" / "SKILL.md"
NOW = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def link_dir(link: Path, target: Path) -> None:
    """A link to a folder: a symbolic one, or on Windows a junction, which needs no privilege. Skips the test if neither can be made."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, creationflags=NO_WINDOW, check=False)
        if done.returncode == 0:
            return
    raise unittest.SkipTest("this system does not make links to folders")


def snapshot(root: Path) -> "tuple[dict, set]":
    """Every file under root with its content and time, and every folder: to see that nothing moved."""
    files, folders = {}, set()
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_dir():
            folders.add(relative)
        else:
            files[relative] = (path.read_bytes(), path.stat().st_mtime_ns)
    return files, folders


def depth() -> int:
    """How many calls deep the program is now."""
    frame, count = sys._getframe(), 0
    while frame:
        frame, count = frame.f_back, count + 1
    return count


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "game"
        self.project.mkdir()
        self.keepcool = self.project / "keepcool"
        self.rounds = self.keepcool / "rounds"

    # A project that is set up, with rounds of any kind of state.

    def set_up(self, language: str = "en") -> None:
        setup.create(self.project, language=language, home=self.home)

    def make_round(self, name: str, *, kind: str = "choose", created: str = "2026-01-01T00:00:00Z", corrects: "str | None" = None, pictures: "dict[str, int] | None" = None) -> Path:
        folder = self.rounds / name
        folder.mkdir(parents=True)
        document: dict = {"round": name, "kind": kind, "family": "potions", "number": 1, "created": created, "items": []}
        if corrects:
            document["corrects"] = corrects
        formats.write(folder / "round.json", "round", document)
        for relative, size in (pictures or {"red.png": 100, "more/blue.png": 50}).items():
            (folder / relative).parent.mkdir(parents=True, exist_ok=True)
            (folder / relative).write_bytes(b"x" * size)
        return folder

    def vote(self, name: str, sent: "str | None" = "2026-01-02T00:00:00Z") -> Path:
        path = self.keepcool / "votes" / f"{name}.json"
        document: dict = {"round": name, "kind": "choose", "items": []}
        if sent:
            document["sent"] = sent
        formats.write(path, "votes", document)
        return path

    def page(self, name: str, state: str = "open", project: "Path | None" = None, round_name: "str | None" = None) -> Path:
        path = self.home / "pages" / f"p-{name}-{state}.json"
        folder = self.rounds / (round_name or name)
        formats.write(
            path,
            "page",
            {"id": path.stem, "title": "t", "kind": "choose", "url": "http://127.0.0.1:5000/", "state": state, "project": str(project or self.project), "answers": str(folder / "answers.json")},
        )
        return path

    def weight(self, **options: Any) -> "dict[str, dict]":
        return {entry["name"]: entry for entry in setup.weight(self.project, home=self.home, now=NOW, **options)}

    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = setup.main(list(arguments))
        return code, out.getvalue(), err.getvalue()


class Create(Case):
    def test_it_makes_only_what_is_needed(self) -> None:
        made = setup.create(self.project, language="it", home=self.home)
        config = formats.read(self.keepcool / "keepcool.json", "config")
        self.assertEqual(config["pages"], {"language": "it"})
        self.assertEqual(config["rounds_without_approval"], 3)
        self.assertEqual(rules.load(self.project), [])
        self.assertEqual((self.keepcool / ".gitignore").read_text(encoding="utf-8").splitlines(), ["rounds/", "proposals/*/", "generated/"])
        for empty in ("styles", "recipes", "workflows", "scenes", "votes", "approved", "rounds"):
            self.assertFalse((self.keepcool / empty).exists(), empty)
        self.assertEqual(made["already"], [])
        self.assertIn("keepcool/keepcool.json", made["made"])
        self.assertIn("keepcool/rules.json", made["made"])
        self.assertIn("keepcool/.gitignore", made["made"])

    def test_english_unless_told_otherwise(self) -> None:
        setup.create(self.project, home=self.home)
        self.assertEqual(formats.read(self.keepcool / "keepcool.json", "config")["pages"], {"language": "en"})

    def test_a_language_the_plugin_does_not_have_is_refused_and_nothing_is_written(self) -> None:
        with self.assertRaisesRegex(setup.SetupError, "xx"):
            setup.create(self.project, language="xx", home=self.home)
        self.assertEqual(snapshot(self.project), ({}, set()))
        self.assertFalse(self.home.exists())

    def test_run_again_it_changes_nothing_and_says_what_was_there(self) -> None:
        first = setup.create(self.project, language="it", home=self.home)
        before = (snapshot(self.project), snapshot(self.home))
        second = setup.create(self.project, language="it", home=self.home)
        self.assertEqual((snapshot(self.project), snapshot(self.home)), before)
        self.assertEqual(second["made"], [])
        self.assertEqual(sorted(second["already"]), sorted(first["made"]))

    def test_a_config_that_exists_is_not_rewritten_and_a_different_language_is_said(self) -> None:
        formats.write(self.keepcool / "keepcool.json", "config", {"sources": {"a": {"folder": "x"}}, "pages": {"language": "it"}})
        before = (self.keepcool / "keepcool.json").read_bytes()
        done = setup.create(self.project, language="en", home=self.home)
        self.assertEqual((self.keepcool / "keepcool.json").read_bytes(), before)
        self.assertIn("keepcool/keepcool.json", done["already"])
        self.assertTrue(any("it" in note for note in done["notes"]))

    def test_a_config_that_cannot_be_read_stops_it_with_nothing_written(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / "keepcool.json").write_text("{not json", encoding="utf-8")
        before = (snapshot(self.project), self.home.exists())
        with self.assertRaises(formats.FormatError):
            setup.create(self.project, home=self.home)
        self.assertEqual((snapshot(self.project), self.home.exists()), before)

    def test_while_another_setup_of_the_project_is_at_work_it_waits(self) -> None:
        self.keepcool.mkdir()
        with locks.alone(self.keepcool / "keepcool.json"), mock.patch.object(locks, "WAIT_S", 0.2), self.assertRaises(locks.Busy):
            setup.create(self.project, home=self.home)
        self.assertEqual(list(self.keepcool.iterdir()), [])

    def test_rules_that_cannot_be_read_stop_it_with_nothing_written(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / "rules.json").write_text("[]", encoding="utf-8")
        before = snapshot(self.project)
        with self.assertRaises(formats.FormatError):
            setup.create(self.project, home=self.home)
        self.assertEqual(snapshot(self.project), before)
        self.assertFalse(self.home.exists())

    def test_a_readable_rules_file_that_is_not_generated_stops_it_with_nothing_written(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / "rules.md").write_text("my own notes\n", encoding="utf-8")
        before = snapshot(self.project)
        with self.assertRaises(rules.RulesError):
            setup.create(self.project, home=self.home)
        self.assertEqual(snapshot(self.project), before)
        self.assertFalse(self.home.exists())

    def test_a_machine_config_that_cannot_be_read_stops_it_with_nothing_written_in_the_project(self) -> None:
        self.home.mkdir()
        (self.home / "config.json").write_text("nope", encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            setup.create(self.project, home=self.home)
        self.assertEqual(snapshot(self.project), ({}, set()))
        self.assertEqual((self.home / "config.json").read_text(encoding="utf-8"), "nope")

    def test_the_rules_that_exist_are_not_touched(self) -> None:
        self.set_up()
        rules.accept_starter(self.project, [rules.starter("en")[0]["starter"]])
        before = (self.keepcool / "rules.json").read_bytes()
        setup.create(self.project, home=self.home)
        self.assertEqual((self.keepcool / "rules.json").read_bytes(), before)

    def test_the_project_must_be_a_folder_that_exists(self) -> None:
        for where in (self.root / "nowhere", self.root / "file.txt"):
            (self.root / "file.txt").write_text("x", encoding="utf-8")
            with self.subTest(where=where.name), self.assertRaises(setup.SetupError):
                setup.create(where, home=self.home)
        self.assertFalse((self.root / "nowhere").exists())
        self.assertFalse(self.home.exists())

    def test_a_file_where_a_folder_should_be_and_the_other_way_round_stops_it_with_nothing_written(self) -> None:
        (self.project / "keepcool").write_text("a file", encoding="utf-8")
        with self.assertRaises(setup.SetupError):
            setup.create(self.project, home=self.home)
        (self.project / "keepcool").unlink()
        (self.keepcool / "keepcool.json").mkdir(parents=True)
        with self.assertRaises(setup.SetupError):
            setup.create(self.project, home=self.home)
        self.assertEqual(snapshot(self.project), ({}, {"keepcool", str(Path("keepcool") / "keepcool.json")}))
        self.assertFalse(self.home.exists())

    def test_a_setup_that_fails_does_not_leave_the_folder_it_made(self) -> None:
        with mock.patch.object(setup.rules, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            setup.create(self.project, home=self.home)
        self.assertFalse(self.keepcool.exists() and (self.keepcool / "rules.json").exists())
        self.assertFalse(self.home.exists())

    def test_ignore_file_keeps_its_lines_and_gets_the_new_one(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / ".gitignore").write_bytes(b"cache/\n*.tmp")  # no newline at the end
        setup.create(self.project, home=self.home)
        self.assertEqual((self.keepcool / ".gitignore").read_text(encoding="utf-8").splitlines(), ["cache/", "*.tmp", "rounds/", "proposals/*/", "generated/"])

    def test_ignore_file_that_has_the_line_already_is_not_doubled(self) -> None:
        for existing in ("rounds/\nproposals/*/\ngenerated/\n", "/rounds/\n/proposals/*/\n/generated/\n", "x\nrounds/  \nproposals/*\ngenerated\n", "x\r\nrounds/\r\nproposals/*/\r\ngenerated/\r\n"):
            with self.subTest(existing=existing):
                (self.keepcool).mkdir(exist_ok=True)
                (self.keepcool / ".gitignore").write_bytes(existing.encode())
                done = setup.create(self.project, home=self.home)
                self.assertEqual((self.keepcool / ".gitignore").read_bytes(), existing.encode())
                self.assertIn("keepcool/.gitignore", done["already"])

    def test_ignore_file_with_windows_line_ends_gets_the_same(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / ".gitignore").write_bytes(b"cache/\r\n")
        setup.create(self.project, home=self.home)
        self.assertEqual((self.keepcool / ".gitignore").read_bytes(), b"cache/\r\nrounds/\r\nproposals/*/\r\ngenerated/\r\n")

    def test_a_file_that_has_only_the_rounds_line_gets_the_other_one(self) -> None:
        self.keepcool.mkdir()
        (self.keepcool / ".gitignore").write_bytes(b"rounds/\n")
        done = setup.create(self.project, home=self.home)
        self.assertEqual((self.keepcool / ".gitignore").read_bytes(), b"rounds/\nproposals/*/\ngenerated/\n")
        self.assertIn("keepcool/.gitignore", done["made"])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_the_page_of_a_proposal_stays_out_of_git_and_its_file_goes_in(self) -> None:
        setup.create(self.project, home=self.home)
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        for name, ignored in (("proposals/r-007/data.json", True), ("proposals/r-007/evidence/e1.png", True), ("proposals/r-007.json", False), ("proposals/t-001.json", False), ("rounds/plants-01/round.json", True), ("votes/plants-01.json", False), ("generated/plan-20260131093000-0a1b/plan.json", True), ("generated/plan-20260131093000-0a1b/pass-1/a.png", True)):
            with self.subTest(name=name):
                done = subprocess.run(["git", "check-ignore", "-q", f"keepcool/{name}"], cwd=self.project, check=False)
                self.assertEqual(done.returncode == 0, ignored)

    def test_nothing_else_is_written_into_the_project_or_the_home(self) -> None:
        self.set_up()
        files = {path for path in snapshot(self.project)[0]}
        self.assertEqual(files, {str(Path("keepcool") / name) for name in ("keepcool.json", "rules.json", "rules.md", ".gitignore")})
        self.assertEqual(set(snapshot(self.home)[0]), {"config.json"})


class Machine(Case):
    def read(self) -> dict:
        return formats.read(self.home / "config.json", "machine")

    def test_the_project_is_added_once(self) -> None:
        self.set_up()
        setup.create(self.project, home=self.home)
        self.assertEqual(self.read()["projects"], [{"path": str(self.project), "models": []}])

    def test_the_same_folder_under_another_spelling_is_the_same_project(self) -> None:
        self.set_up()
        setup.create(self.root / "game" / ".." / "game", home=self.home)
        self.assertEqual(len(self.read()["projects"]), 1)

    def test_other_projects_and_other_fields_are_left_as_they_are(self) -> None:
        self.home.mkdir()
        other = {"path": str(self.root / "other"), "models": ["m.safetensors"], "mine": 1}
        formats.write(self.home / "config.json", "machine", {"comfyui": {"folder": "x"}, "projects": [other]})
        self.set_up()
        document = self.read()
        self.assertEqual(document["projects"][0], other)
        self.assertEqual(document["comfyui"], {"folder": "x"})
        self.assertEqual(len(document["projects"]), 2)

    def test_many_setups_at_once_lose_nothing(self) -> None:
        projects = []
        for number in range(8):
            folder = self.root / f"game-{number}"
            folder.mkdir()
            projects.append(folder)
        failures: "list[BaseException]" = []
        barrier = threading.Barrier(len(projects))

        def go(folder: Path) -> None:
            try:
                barrier.wait(10)
                setup.create(folder, home=self.home)
            except BaseException as error:  # reported below, from the main thread
                failures.append(error)

        threads = [threading.Thread(target=go, args=(folder,)) for folder in projects]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(failures, [])
        self.assertEqual(sorted(entry["path"] for entry in self.read()["projects"]), sorted(str(folder) for folder in projects))

    def test_many_setups_of_the_same_project_at_once_add_it_once(self) -> None:
        failures: "list[BaseException]" = []
        barrier = threading.Barrier(6)

        def go() -> None:
            try:
                barrier.wait(10)
                setup.create(self.project, home=self.home)
            except BaseException as error:
                failures.append(error)

        threads = [threading.Thread(target=go) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(failures, [])
        self.assertEqual(len(self.read()["projects"]), 1)


class Weight(Case):
    def setUp(self) -> None:
        super().setUp()
        self.set_up()

    def test_no_rounds_folder_means_no_rounds(self) -> None:
        self.assertEqual(self.weight(), {})

    def test_what_a_round_weighs_and_what_it_is(self) -> None:
        folder = self.make_round("potions-01", pictures={"red.png": 100, "more/blue.png": 50})
        entry = self.weight()["potions-01"]
        self.assertEqual(entry["files"], 3)  # the two pictures and round.json
        self.assertEqual(entry["bytes"], 150 + (folder / "round.json").stat().st_size)
        self.assertEqual((entry["kind"], entry["created"]), ("choose", "2026-01-01T00:00:00Z"))
        self.assertFalse(entry["voted"])
        self.assertIsNone(entry["voted_at"])
        self.assertFalse(entry["open"])

    def test_weighing_deletes_nothing(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        before = snapshot(self.project)
        self.assertTrue(self.weight()["potions-01"]["cleanable"])
        self.assertEqual(snapshot(self.project), before)

    def test_voted_long_ago_is_cleanable(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01", sent="2026-01-02T00:00:00Z")
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["voted"], entry["voted_at"], entry["cleanable"]), (True, "2026-01-02T00:00:00Z", True))

    def test_voted_not_long_ago_is_not_cleanable_and_the_days_are_a_parameter(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01", sent="2026-02-10T00:00:00Z")  # 19 days before NOW
        self.assertFalse(self.weight()["potions-01"]["cleanable"])
        self.assertTrue(self.weight(days=10)["potions-01"]["cleanable"])
        self.assertFalse(self.weight(days=19.5)["potions-01"]["cleanable"])

    def test_a_vote_dated_in_the_future_is_not_old(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01", sent="2027-01-01T00:00:00Z")
        self.assertFalse(self.weight(days=0)["potions-01"]["cleanable"])

    def test_days_must_be_a_number_that_is_not_negative(self) -> None:
        for days in (-1, "30", None, float("nan"), True):
            with self.subTest(days=days), self.assertRaises(setup.SetupError):
                setup.weight(self.project, home=self.home, now=NOW, days=days)

    def test_a_round_nobody_voted_is_not_cleanable(self) -> None:
        self.make_round("potions-01", created="2020-01-01T00:00:00Z")
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["voted"], entry["cleanable"]), (False, False))
        self.assertIn("vote", entry["why_not"])

    def test_the_time_of_a_vote_without_a_sent_time_is_the_time_of_the_file(self) -> None:
        self.make_round("potions-01")
        path = self.vote("potions-01", sent=None)
        long_ago = datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp()
        os.utime(path, (long_ago, long_ago))
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["voted_at"], entry["cleanable"]), ("2026-01-05T00:00:00Z", True))

    def test_a_votes_file_that_is_not_sound_or_is_for_another_round_does_not_count(self) -> None:
        self.make_round("potions-01")
        self.make_round("potions-02")
        (self.keepcool / "votes").mkdir()
        (self.keepcool / "votes" / "potions-01.json").write_text("{broken", encoding="utf-8")
        formats.write(self.keepcool / "votes" / "potions-02.json", "votes", {"round": "potions-01", "kind": "choose", "items": [], "sent": "2026-01-02T00:00:00Z"})
        found = self.weight()
        self.assertEqual([found[name]["voted"] for name in ("potions-01", "potions-02")], [False, False])
        self.assertEqual([found[name]["cleanable"] for name in ("potions-01", "potions-02")], [False, False])

    def test_a_page_that_is_open_or_sent_keeps_the_round(self) -> None:
        for state in ("open", "sent"):
            with self.subTest(state=state):
                self.make_round("potions-01")
                self.vote("potions-01")
                path = self.page("potions-01", state)
                entry = self.weight()["potions-01"]
                self.assertEqual((entry["open"], entry["cleanable"]), (True, False))
                self.assertIn("page", entry["why_not"])
                path.unlink()
                setup._remove_tree(self.rounds / "potions-01")

    def test_a_page_that_is_closed_does_not(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        for state in ("collected", "expired", "cancelled"):
            self.page("potions-01", state)
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["open"], entry["cleanable"]), (False, True))

    def test_a_page_of_another_project_or_another_round_does_not_count(self) -> None:
        self.make_round("potions-01")
        self.make_round("potions-02")
        self.vote("potions-01")
        self.page("potions-01", "open", project=self.root / "elsewhere")
        self.page("potions-02", "open")
        found = self.weight()
        self.assertEqual((found["potions-01"]["open"], found["potions-02"]["open"]), (False, True))

    def test_a_page_that_cannot_be_read_may_be_the_page_of_any_round_and_keeps_them_all(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        (self.home / "pages").mkdir(parents=True)
        (self.home / "pages" / "p-folder.json").mkdir()  # not a page file at all
        self.assertTrue(self.weight()["potions-01"]["cleanable"])
        for content in ("{", "[]"):
            with self.subTest(content=content):
                (self.home / "pages" / "p-broken.json").write_text(content, encoding="utf-8")
                entry = self.weight()["potions-01"]
                self.assertFalse(entry["cleanable"])
                self.assertIn("p-broken.json", entry["why_not"])
                with self.assertRaisesRegex(setup.SetupError, "p-broken.json"):
                    setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)

    def test_a_page_whose_project_is_written_in_another_way_keeps_the_round_too(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        self.page("potions-01", "open", project=self.root / "game" / ".." / "game")
        self.assertFalse(self.weight()["potions-01"]["cleanable"])

    def test_a_round_with_something_approved_is_kept_until_that_is_in_the_registry(self) -> None:
        folder = self.make_round("potions-01", pictures={"red.png": 1, "blue.png": 1})
        for name in ("red", "blue"):
            (folder / f"{name}.png").write_bytes(png(RED))
        items = [{"id": name, "type": "image", "subject": name, "file": f"{name}.png"} for name in ("red", "blue")]
        formats.write(folder / "round.json", "round", {**formats.read(folder / "round.json", "round"), "items": items})
        formats.write(folder / "answers.json", "answers", {"page": "p", "sent": "2026-01-02T00:00:00Z", "answers": {"round": "potions-01", "items": [{"id": name, "choice": "like", "approved": True} for name in ("red", "blue")]}})
        votes.write(self.project, folder)
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["voted"], entry["cleanable"]), (True, False))
        self.assertIn("approve store", entry["why_not"])
        before = snapshot(self.project)
        with self.assertRaisesRegex(setup.SetupError, "approve store"):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.project), before)
        approvals.store(self.project, "potions-01")
        self.assertTrue(self.weight()["potions-01"]["cleanable"])
        registry = self.keepcool / "registry.json"
        document = formats.read(registry, "registry")
        formats.write(registry, "registry", {**document, "approved": document["approved"][:1]})
        self.assertIn("1 approved", self.weight()["potions-01"]["why_not"])
        registry.write_text("{", encoding="utf-8")
        self.assertIn("registry.json", self.weight()["potions-01"]["why_not"])

    def test_a_round_that_a_later_round_corrects_is_kept_until_that_one_is_voted(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        self.make_round("potions-02", corrects="potions-01")
        entry = self.weight()["potions-01"]
        self.assertFalse(entry["cleanable"])
        self.assertIn("potions-02", entry["why_not"])
        self.vote("potions-02")
        self.assertTrue(self.weight()["potions-01"]["cleanable"])

    def test_a_round_that_cannot_be_read_is_listed_and_never_cleanable(self) -> None:
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        (folder / "round.json").write_text("{broken", encoding="utf-8")
        entry = self.weight()["potions-01"]
        self.assertEqual((entry["kind"], entry["created"], entry["cleanable"]), (None, None, False))
        self.assertGreater(entry["bytes"], 0)
        self.assertIn("round.json", entry["why_not"])

    def test_a_folder_without_round_json_is_listed_and_never_cleanable(self) -> None:
        (self.rounds / "stray").mkdir(parents=True)
        (self.rounds / "stray" / "notes.txt").write_text("keep me", encoding="utf-8")
        self.vote("stray")
        entry = self.weight()["stray"]
        self.assertEqual((entry["files"], entry["cleanable"]), (1, False))

    def test_a_round_that_names_itself_otherwise_is_not_cleanable(self) -> None:
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        formats.write(folder / "round.json", "round", {"round": "potions-09", "kind": "choose", "family": "potions", "number": 1, "created": "2026-01-01T00:00:00Z", "items": []})
        self.assertFalse(self.weight()["potions-01"]["cleanable"])

    def test_a_round_that_is_not_voted_and_cannot_be_read_may_correct_and_so_keeps_the_others(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01")
        stray = self.make_round("potions-02")
        (stray / "round.json").write_text("{broken", encoding="utf-8")
        entry = self.weight()["potions-01"]
        self.assertFalse(entry["cleanable"])
        self.assertIn("potions-02", entry["why_not"])
        self.vote("potions-02")  # voted, so it cannot be waiting for anything
        self.assertTrue(self.weight()["potions-01"]["cleanable"])

    def test_what_is_not_a_round_is_not_listed(self) -> None:
        self.make_round("potions-01")
        (self.rounds / ".making-abc").mkdir()
        (self.rounds / ".cleaning-potions-00-abc").mkdir()
        (self.rounds / "a-file.txt").write_text("x", encoding="utf-8")
        self.assertEqual(list(self.weight()), ["potions-01"])

    def test_the_rounds_come_in_the_order_of_their_names(self) -> None:
        for name in ("potions-10", "potions-02", "potions-01"):
            self.make_round(name)
        self.assertEqual([entry["name"] for entry in setup.weight(self.project, home=self.home, now=NOW)], ["potions-01", "potions-02", "potions-10"])

    def test_a_link_to_a_folder_inside_a_round_is_not_followed(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "big.bin").write_bytes(b"y" * 5000)
        folder = self.make_round("potions-01", pictures={"red.png": 10})
        link_dir(folder / "link", outside)
        entry = self.weight()["potions-01"]
        self.assertEqual(entry["bytes"], 10 + (folder / "round.json").stat().st_size)
        self.assertEqual(entry["files"], 2)

    def test_a_link_in_place_of_a_round_is_not_a_round(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.rounds.mkdir(parents=True)
        link_dir(self.rounds / "potions-01", outside)
        self.assertEqual(self.weight(), {})

    def test_a_junction_in_place_of_a_round_is_not_a_round(self) -> None:
        outside = self.make_round("potions-01")
        self.vote("potions-01")
        shutil.move(outside, self.root / "outside")
        junction(self.root / "outside", self.rounds / "potions-01")
        self.assertEqual(self.weight(), {})
        with self.assertRaises(setup.SetupError):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertTrue((self.root / "outside" / "round.json").is_file())

    def test_a_link_in_place_of_the_rounds_folder_is_not_followed(self) -> None:
        outside = self.root / "outside"
        (outside / "potions-01").mkdir(parents=True)
        link_dir(self.rounds, outside)
        self.assertEqual(self.weight(), {})


class Clean(Case):
    def setUp(self) -> None:
        super().setUp()
        self.set_up()

    def done(self, *names: str) -> None:
        for name in names:
            self.make_round(name)
            self.vote(name)

    def test_it_deletes_exactly_the_rounds_asked(self) -> None:
        self.done("potions-01", "potions-02", "potions-03")
        result = setup.clean(self.project, ["potions-01", "potions-03"], home=self.home, now=NOW)
        self.assertEqual([entry["name"] for entry in result["cleaned"]], ["potions-01", "potions-03"])
        self.assertGreater(result["cleaned"][0]["bytes"], 0)
        self.assertEqual(sorted(path.name for path in self.rounds.iterdir()), ["potions-02"])
        self.assertTrue((self.keepcool / "votes" / "potions-01.json").exists(), "the votes stay: they are the record")

    def test_a_name_asked_twice_is_cleaned_once(self) -> None:
        self.done("potions-01")
        result = setup.clean(self.project, ["potions-01", "potions-01"], home=self.home, now=NOW)
        self.assertEqual(len(result["cleaned"]), 1)

    def test_if_one_is_not_cleanable_nothing_is_deleted_and_it_says_which_and_why(self) -> None:
        self.done("potions-01")
        self.make_round("potions-02")  # not voted
        before = snapshot(self.project)
        with self.assertRaises(setup.SetupError) as raised:
            setup.clean(self.project, ["potions-01", "potions-02"], home=self.home, now=NOW)
        self.assertIn("potions-02", str(raised.exception))
        self.assertIn("vote", str(raised.exception))
        self.assertNotIn("potions-01", str(raised.exception))
        self.assertEqual(snapshot(self.project), before)

    def test_a_round_with_an_open_page_is_not_deleted(self) -> None:
        self.done("potions-01")
        self.page("potions-01")
        before = snapshot(self.project)
        with self.assertRaisesRegex(setup.SetupError, "page"):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.project), before)

    def test_a_voted_round_that_is_too_recent_is_not_deleted(self) -> None:
        self.make_round("potions-01")
        self.vote("potions-01", sent="2026-02-25T00:00:00Z")
        with self.assertRaises(setup.SetupError):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertTrue((self.rounds / "potions-01").exists())
        setup.clean(self.project, ["potions-01"], home=self.home, now=NOW, days=2)
        self.assertFalse((self.rounds / "potions-01").exists())

    def test_names_that_are_not_rounds_are_refused_and_nothing_outside_is_touched(self) -> None:
        self.done("potions-01")
        (self.keepcool / "precious").mkdir()
        (self.keepcool / "precious" / "file.txt").write_text("keep", encoding="utf-8")
        (self.rounds / "a-file.txt").write_text("keep", encoding="utf-8")
        (self.rounds / ".making-abc").mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("keep", encoding="utf-8")
        names = ["", ".", "..", "../precious", "..\\precious", "potions-01/..", "potions-01/more", str(outside), str(self.rounds / "potions-01"), "a-file.txt", ".making-abc", "potions-99", "potions-01\0", "rounds", 5, None, ["potions-01"]]
        before = snapshot(self.root)
        for name in names:
            with self.subTest(name=name), self.assertRaises(setup.SetupError):
                setup.clean(self.project, [name], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.root), before)

    def test_names_must_be_a_list(self) -> None:
        self.done("potions-01")
        with self.assertRaises(setup.SetupError):
            setup.clean(self.project, "potions-01", home=self.home, now=NOW)  # type: ignore[arg-type]
        self.assertTrue((self.rounds / "potions-01").exists())

    def test_a_round_that_cannot_be_read_is_not_deleted(self) -> None:
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        (folder / "round.json").unlink()
        with self.assertRaises(setup.SetupError):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertTrue(folder.exists())

    def test_read_only_files_and_folders_are_deleted_too(self) -> None:
        folder = self.make_round("potions-01", pictures={"locked.png": 10, "inner/deep/also.png": 10})
        self.vote("potions-01")
        os.chmod(folder / "locked.png", stat.S_IREAD)
        os.chmod(folder / "inner" / "deep" / "also.png", stat.S_IREAD)
        if os.name == "posix":
            os.chmod(folder / "inner" / "deep", stat.S_IREAD | stat.S_IEXEC)
            os.chmod(folder / "inner", stat.S_IREAD | stat.S_IEXEC)
        setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(list(self.rounds.iterdir()), [])

    def test_a_link_inside_a_round_is_removed_and_what_it_points_to_stays(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("keep", encoding="utf-8")
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        link_dir(folder / "link", outside)
        setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(list(self.rounds.iterdir()), [])
        self.assertEqual((outside / "file.txt").read_text(encoding="utf-8"), "keep")

    def test_a_link_to_a_file_inside_a_round_is_removed_and_the_file_stays(self) -> None:
        target = self.root / "target.txt"
        target.write_text("keep", encoding="utf-8")
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        try:
            os.symlink(target, folder / "link.txt")
        except (OSError, NotImplementedError):
            self.skipTest("this system does not make links to files")
        setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(list(self.rounds.iterdir()), [])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_a_link_that_has_the_name_of_a_round_is_refused(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("keep", encoding="utf-8")
        self.rounds.mkdir(parents=True)
        link_dir(self.rounds / "potions-01", outside)
        self.vote("potions-01")
        with self.assertRaises(setup.SetupError):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertTrue((outside / "file.txt").exists())

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows thing")
    def test_a_junction_inside_a_round_is_not_followed(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("keep", encoding="utf-8")
        folder = self.make_round("potions-01")
        self.vote("potions-01")
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "junction"), str(outside)], capture_output=True, creationflags=NO_WINDOW, check=False)
        self.assertEqual(done.returncode, 0, done.stdout)
        entry = self.weight()["potions-01"]
        self.assertEqual(entry["files"], 3)
        setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(list(self.rounds.iterdir()), [])
        self.assertEqual((outside / "file.txt").read_text(encoding="utf-8"), "keep")

    def test_the_folder_is_renamed_first_so_a_half_deleted_round_is_never_seen(self) -> None:
        self.done("potions-01")
        seen: "list[Any]" = []
        real = setup._remove_file

        def spy(path: Path) -> None:
            seen.append((sorted(item.name for item in self.rounds.iterdir()), self.weight()))
            real(path)

        with mock.patch.object(setup, "_remove_file", spy):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertTrue(seen)
        for names, listed in seen:
            self.assertEqual(listed, {})
            self.assertTrue(all(name.startswith(".cleaning-") for name in names))

    def test_what_cannot_be_deleted_now_is_hidden_and_removed_next_time(self) -> None:
        self.done("potions-01", "potions-02")
        with mock.patch.object(setup, "_remove_file", side_effect=PermissionError("held open")):
            result = setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertEqual(result["leftovers"], 1)
        self.assertEqual(sorted(self.weight()), ["potions-02"])
        left = [path for path in self.rounds.iterdir() if path.name.startswith(".cleaning-")]
        self.assertEqual(len(left), 1)
        result = setup.clean(self.project, [], home=self.home, now=NOW)
        self.assertEqual(result["cleaned"], [])
        self.assertEqual(sorted(path.name for path in self.rounds.iterdir()), ["potions-02"])

    def test_the_next_clean_removes_leftovers_but_only_those(self) -> None:
        self.done("potions-01")
        (self.rounds / ".cleaning-old-abc" / "deep").mkdir(parents=True)
        (self.rounds / ".cleaning-old-abc" / "deep" / "x.png").write_bytes(b"x")
        (self.rounds / ".making-abc").mkdir()
        (self.rounds / "plain.txt").write_text("keep", encoding="utf-8")
        setup.clean(self.project, [], home=self.home, now=NOW)
        self.assertEqual(sorted(path.name for path in self.rounds.iterdir()), [".making-abc", "plain.txt", "potions-01"])

    def test_a_leftover_that_is_a_link_is_not_followed(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("keep", encoding="utf-8")
        self.rounds.mkdir(parents=True)
        link_dir(self.rounds / ".cleaning-linked-abc", outside)
        setup.clean(self.project, [], home=self.home, now=NOW)
        self.assertEqual((outside / "file.txt").read_text(encoding="utf-8"), "keep")

    def test_if_a_rename_fails_the_ones_done_are_put_back_and_nothing_is_deleted(self) -> None:
        self.done("potions-01", "potions-02", "potions-03")
        real, calls = os.rename, []

        def flaky(source: Any, target: Any) -> None:
            calls.append(source)
            if len(calls) == 2:
                raise PermissionError("in use")
            real(source, target)

        before = snapshot(self.project)
        with mock.patch.object(setup.os, "rename", flaky), self.assertRaises(setup.SetupError):
            setup.clean(self.project, ["potions-01", "potions-02", "potions-03"], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.project), before)

    def test_a_second_clean_does_not_delete_what_the_first_is_about_to_put_back(self) -> None:
        self.done("potions-01", "potions-02")
        real, calls, second = os.rename, [], []

        def clean() -> None:
            try:
                second.append(setup.clean(self.project, [], home=self.home, now=NOW))
            except OSError as error:
                second.append(error)

        def flaky(source: Any, target: Any) -> None:
            calls.append(source)
            if len(calls) == 2:
                thread = threading.Thread(target=clean)
                thread.start()
                thread.join(30)
                raise PermissionError("in use")
            real(source, target)

        before = snapshot(self.project)
        with mock.patch.object(locks, "WAIT_S", 0.2), mock.patch.object(setup.os, "rename", flaky), self.assertRaisesRegex(setup.SetupError, "nothing was deleted"):
            setup.clean(self.project, ["potions-01", "potions-02"], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.project), before)
        self.assertIsInstance(second[0], locks.Busy)

    def test_a_round_that_could_not_be_put_back_is_put_back_by_the_next_clean(self) -> None:
        self.done("potions-01", "potions-02")
        before = snapshot(self.project)
        real, calls = os.rename, []

        def stuck(source: Any, target: Any) -> None:
            calls.append(source)
            if len(calls) >= 2:
                raise PermissionError("in use")
            real(source, target)

        with mock.patch.object(setup.os, "rename", stuck), self.assertRaisesRegex(setup.SetupError, "potions-01 could not be put back"):
            setup.clean(self.project, ["potions-01", "potions-02"], home=self.home, now=NOW)
        self.assertEqual(list(self.weight()), ["potions-02"])
        done = setup.clean(self.project, [], home=self.home, now=NOW)
        self.assertEqual((done["cleaned"], done["leftovers"]), ([], 0))
        self.assertEqual(snapshot(self.project), before)

    def test_a_round_set_aside_stays_aside_if_its_name_is_taken_now(self) -> None:
        self.done("potions-01")
        (self.rounds / "potions-02").mkdir()  # an empty folder is a place that is taken too
        for name in ("potions-01", "potions-02"):
            (self.rounds / ".aside-abc" / name).mkdir(parents=True)
            (self.rounds / ".aside-abc" / name / "x.png").write_bytes(b"x")
        before = snapshot(self.project)
        self.assertEqual(setup.clean(self.project, [], home=self.home, now=NOW)["leftovers"], 1)
        self.assertEqual(snapshot(self.project), before)

    def test_clean_says_which_rounds_it_put_back_and_which_it_could_not(self) -> None:
        self.done("potions-01")
        (self.rounds / "potions-02").mkdir()  # the name is taken, so that one cannot be put back
        for name in ("potions-01", "potions-02", "potions-03"):
            (self.rounds / ".aside-abc" / name).mkdir(parents=True)
            (self.rounds / ".aside-abc" / name / "x.png").write_bytes(b"x")
        shutil.rmtree(self.rounds / "potions-01")
        result = setup.clean(self.project, [], home=self.home, now=NOW)
        self.assertEqual((result["put_back"], result["not_put_back"]), (["potions-01", "potions-03"], ["potions-02"]))
        self.assertEqual(result["leftovers"], 1)

    def test_a_new_round_does_not_take_the_number_of_one_that_a_stopped_clean_left_aside(self) -> None:
        self.set_up()
        (self.rounds / ".aside-abc" / "potions-01").mkdir(parents=True)  # the votes of it are not here: another branch, say
        pictures = self.root / "pictures"
        pictures.mkdir()
        (pictures / "a.png").write_bytes(png(RED))
        made = rounds.create(self.project, kind="choose", source={"folder": str(pictures), "family": "potions"}, family="potions", home=self.home)
        self.assertEqual(made.name, "potions-02")
        self.assertEqual(setup.clean(self.project, [], home=self.home, now=NOW)["leftovers"], 0)
        self.assertTrue((self.rounds / "potions-01").is_dir())

    def test_the_rounds_are_all_condemned_in_one_step(self) -> None:
        self.done("potions-01", "potions-02")
        before = snapshot(self.project)
        real, calls = os.rename, []

        def last(source: Any, target: Any) -> None:
            calls.append(source)
            if len(calls) == 3:
                raise PermissionError("in use")
            real(source, target)

        with mock.patch.object(setup.os, "rename", last), self.assertRaisesRegex(setup.SetupError, "nothing was deleted"):
            setup.clean(self.project, ["potions-01", "potions-02"], home=self.home, now=NOW)
        self.assertEqual(snapshot(self.project), before)

    def test_the_permissions_of_what_a_link_leads_to_are_not_changed(self) -> None:
        self.done("potions-01")
        outside = self.root / "outside"
        outside.mkdir()
        link_dir(self.rounds / "potions-01" / "link", outside)
        changed: "list[str]" = []
        real = os.unlink

        def refusing(path: Any, **more: Any) -> None:
            if os.path.basename(path) == "link":
                raise PermissionError("refused")
            real(path, **more)

        with mock.patch.object(setup.os, "unlink", refusing), mock.patch.object(setup.os, "rmdir", side_effect=PermissionError("refused")), mock.patch.object(setup.os, "chmod", lambda path, mode: changed.append(os.path.basename(path))):
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        self.assertNotIn("link", changed)

    def test_deep_folders_are_walked_without_recursion(self) -> None:
        folder = self.make_round("potions-01", pictures={"x.png": 1})
        self.vote("potions-01")
        deep = folder
        for _ in range(45):
            deep = deep / "d"
        deep.mkdir(parents=True)
        (deep / "bottom.png").write_bytes(b"x")
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(depth() + 35)
        try:
            setup.clean(self.project, ["potions-01"], home=self.home, now=NOW)
        finally:
            sys.setrecursionlimit(old)
        self.assertEqual(list(self.rounds.iterdir()), [])


class Starter(Case):
    def test_it_lists_the_starter_rules_in_the_language_of_the_project_with_those_accepted_marked(self) -> None:
        self.set_up("it")
        listed = setup.starter(self.project)
        self.assertEqual([entry["key"] for entry in listed], [entry["starter"] for entry in rules.starter("it")])
        self.assertEqual(listed[0]["text"], rules.starter("it")[0]["text"])
        self.assertTrue(all(entry["accepted"] is entry["default"] for entry in listed))  # only what is on by default is held without being taken
        setup.accept(self.project, [listed[1]["key"]])
        again = setup.starter(self.project)
        self.assertEqual([entry["accepted"] for entry in again], [index == 1 or entry["default"] for index, entry in enumerate(again)])

    def test_without_a_setup_the_rules_come_in_english(self) -> None:
        self.assertEqual(setup.starter(self.project)[0]["text"], rules.starter("en")[0]["text"])

    def test_accepting_adds_active_rules_once(self) -> None:
        self.set_up()
        keys = [entry["key"] for entry in setup.starter(self.project)][:2]
        added = setup.accept(self.project, keys)
        self.assertEqual([rule["starter"] for rule in added], keys)
        self.assertEqual(setup.accept(self.project, keys), [])
        self.assertEqual([rule["state"] for rule in rules.load(self.project)], ["active", "active"])

    def test_a_key_that_is_not_a_starter_rule_refuses_everything(self) -> None:
        self.set_up()
        key = setup.starter(self.project)[0]["key"]
        with self.assertRaises(rules.RulesError):
            setup.accept(self.project, [key, "nonsense"])
        self.assertEqual(rules.load(self.project), [])

    def test_a_project_that_was_not_set_up_gets_no_rules(self) -> None:
        with self.assertRaisesRegex(setup.SetupError, "create"):
            setup.accept(self.project, [setup.starter(self.project)[0]["key"]])
        self.assertEqual(snapshot(self.project), ({}, set()))


class Main(Case):
    def test_create_prints_what_was_made_as_json(self) -> None:
        code, out, err = self.run_main("create", "--project", str(self.project), "--home", str(self.home), "--language", "it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("keepcool/keepcool.json", json.loads(out)["made"])
        self.assertEqual(formats.read(self.keepcool / "keepcool.json", "config")["pages"]["language"], "it")

    def test_a_failure_is_one_line_on_stderr_and_exit_code_1(self) -> None:
        code, out, err = self.run_main("create", "--project", str(self.root / "nowhere"), "--home", str(self.home))
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("keepcool: "))
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_weight_and_clean(self) -> None:
        self.set_up()
        self.make_round("potions-01")
        self.vote("potions-01", sent="2020-01-01T00:00:00Z")
        code, out, _ = self.run_main("weight", "--project", str(self.project), "--home", str(self.home))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)[0]["cleanable"])
        code, out, _ = self.run_main("clean", "--project", str(self.project), "--home", str(self.home), "--round", "potions-01")
        self.assertEqual((code, [entry["name"] for entry in json.loads(out)["cleaned"]]), (0, ["potions-01"]))
        self.assertFalse((self.rounds / "potions-01").exists())

    def test_what_an_interrupted_clean_left_aside_is_told_and_a_clean_of_nothing_puts_it_back(self) -> None:
        self.set_up()
        self.make_round("potions-01")
        self.make_round("potions-02")
        (self.rounds / ".aside-abc").mkdir()
        (self.rounds / "potions-01").rename(self.rounds / ".aside-abc" / "potions-01")
        self.assertEqual(setup.set_aside(self.project), ["potions-01"])
        code, out, err = self.run_main("weight", "--project", str(self.project), "--home", str(self.home))
        self.assertEqual((code, [entry["name"] for entry in json.loads(out)]), (0, ["potions-02"]))
        self.assertIn("potions-01", err)
        code, out, _ = self.run_main("clean", "--project", str(self.project), "--home", str(self.home))
        self.assertEqual((code, json.loads(out)["cleaned"]), (0, []))
        self.assertTrue((self.rounds / "potions-01" / "round.json").is_file())
        code, out, err = self.run_main("weight", "--project", str(self.project), "--home", str(self.home))
        self.assertEqual(([entry["name"] for entry in json.loads(out)], err), (["potions-01", "potions-02"], ""))

    def test_clean_that_is_refused_says_why_on_stderr(self) -> None:
        self.set_up()
        self.make_round("potions-01")
        code, out, err = self.run_main("clean", "--project", str(self.project), "--home", str(self.home), "--round", "potions-01")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("potions-01", err)
        self.assertTrue((self.rounds / "potions-01").exists())

    def test_clean_of_no_round_deletes_nothing(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = setup.main(["clean", "--project", str(self.project), "--home", str(self.home)])
        self.assertEqual((code, json.loads(out.getvalue())["cleaned"]), (0, []))

    def test_starter_and_accept(self) -> None:
        self.set_up()
        code, out, _ = self.run_main("starter", "--project", str(self.project))
        listed = json.loads(out)
        self.assertEqual(code, 0)
        key = listed[0]["key"]
        code, out, _ = self.run_main("accept", "--project", str(self.project), "--rule", key)
        self.assertEqual((code, [rule["starter"] for rule in json.loads(out)["added"]]), (0, [key]))
        code, out, _ = self.run_main("starter", "--project", str(self.project))
        self.assertTrue(json.loads(out)[0]["accepted"])
        code, out, err = self.run_main("accept", "--project", str(self.project), "--rule", "nonsense")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("nonsense", err)

    def test_the_door_reaches_it(self) -> None:
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run(
                [sys.executable, str(DOOR), "setup", "weight", "--project", str(self.project), "--home", str(self.home)],
                cwd=elsewhere,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                creationflags=NO_WINDOW,
            )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"))


class Skill(unittest.TestCase):
    def setUp(self) -> None:
        self.text = SKILL.read_text(encoding="utf-8")

    def test_it_has_a_name_and_a_description_that_says_when_to_use_it(self) -> None:
        head = self.text.split("---")[1]
        self.assertIn("name: kc-setup", head)
        description = next(line for line in head.splitlines() if line.startswith("description:"))
        self.assertIn("Use when", description)

    def test_it_calls_the_door_for_every_command_and_never_deletes_without_a_yes(self) -> None:
        for command in ("setup create", "setup starter", "setup accept", "setup weight", "setup clean"):
            self.assertIn(command, self.text)
        self.assertIn("CLAUDE_PLUGIN_ROOT", self.text)
        self.assertRegex(self.text.lower(), r"only after a yes|never delete")

    def test_it_is_short_and_has_no_machine_paths(self) -> None:
        self.assertLess(len(self.text.splitlines()), 110)
        self.assertNotRegex(self.text, r"[A-Za-z]:[\\/]Users|/home/")


if __name__ == "__main__":
    unittest.main()
