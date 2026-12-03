"""Commands of a project run only after a person has read them in a page and said yes; a changed one asks again."""

import contextlib
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, locks, rounds, trust

from .pictures_for_tests import png
from .test_setup import link_dir

#: Half of a pair of characters, which JSON can spell and a file cannot hold.
HALF = chr(0xD800)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "game"
        (self.project / "keepcool").mkdir(parents=True)
        self.draw = {"run": [sys.executable, "draw.py", "{out}"]}
        self.check = {"run": ["node", "check.js"], "cwd": "tools"}
        self.declare(draw=self.draw, check=self.check)

    def declare(self, **commands: Any) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": commands, "sources": {"potions": {"command": "draw", "family": "potions"}}})

    def open(self, **options: Any) -> trust.TrustServer:
        page = trust.TrustServer(project=self.project, home=self.home, **options)
        page.start()
        thread = threading.Thread(target=page.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(page.stop)
        return page

    def call(self, page: trust.TrustServer, method: str, path: str, body: "dict | None" = None) -> "tuple[int, Any]":
        connection = http.client.HTTPConnection("127.0.0.1", page.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, body=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"} if body is not None else {})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def decide(self, page: trust.TrustServer, **decisions: str) -> "tuple[int, Any]":
        code = self.call(page, "GET", "/api/state")[1]["code"]
        return self.call(page, "POST", "/api/submit", {"code": code, "answers": {"decisions": self.keys(page, decisions)}})

    def keys(self, page: trust.TrustServer, decisions: "dict[str, str]") -> "dict[str, str]":
        shown = self.call(page, "GET", "/data.json")[1]["commands"]
        return {next(entry["key"] for entry in shown if entry["name"] == name): decision for name, decision in decisions.items()}

    def approved(self, command: dict, project: "Path | None" = None) -> bool:
        return trust.is_approved(project or self.project, command, home=self.home)


class Deciding(Case):
    def test_nothing_is_approved_to_begin_with(self) -> None:
        self.assertFalse(self.approved(self.draw))
        self.assertEqual({entry["name"]: entry["state"] for entry in trust.commands(self.project, home=self.home)}, {"draw": "new", "check": "new"})

    def test_a_yes_in_the_page_approves_that_command_and_no_other(self) -> None:
        page = self.open()
        status, body = self.decide(page, draw="approve", check="reject")
        self.assertEqual((status, body["state"]), (200, "sent"))
        self.assertTrue(self.approved(self.draw))
        self.assertFalse(self.approved(self.check))
        self.assertEqual({entry["name"]: entry["state"] for entry in trust.commands(self.project, home=self.home)}, {"draw": "approved", "check": "rejected"})

    def test_what_is_not_decided_is_not_approved(self) -> None:
        self.decide(self.open(), check="approve")
        self.assertFalse(self.approved(self.draw))

    def test_a_line_that_changes_asks_again(self) -> None:
        self.decide(self.open(), draw="approve", check="approve")
        for changed in (
            {"run": [sys.executable, "draw.py", "{out}", "--all"]},
            {"run": [sys.executable, "draw.py"]},
            {"run": [sys.executable, "Draw.py", "{out}"]},
            {"run": [sys.executable + " draw.py", "{out}"]},
            {"run": [sys.executable, "draw.py {out}"]},
            {"run": [sys.executable, "draw.py", "{out}"], "cwd": "tools"},
            {"run": ["node", "check.js"]},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(self.approved(changed))
        self.assertTrue(self.approved({**self.draw, "cwd": "."}), "the root of the project is where a command runs anyway")
        self.declare(draw={"run": ["python", "other.py"]}, check=self.check)
        self.assertEqual({entry["name"]: entry["state"] for entry in trust.commands(self.project, home=self.home)}, {"draw": "new", "check": "approved"})

    def test_a_yes_is_for_one_project(self) -> None:
        self.decide(self.open(), draw="approve")
        self.assertFalse(self.approved(self.draw, self.root / "another"))
        self.assertTrue(self.approved(self.draw, self.project / "." / ".." / "game"))

    def test_the_name_is_not_what_is_approved(self) -> None:
        self.decide(self.open(), draw="approve")
        self.declare(renamed=self.draw, draw=self.check)
        self.assertEqual({entry["name"]: entry["state"] for entry in trust.commands(self.project, home=self.home)}, {"renamed": "approved", "draw": "new"})

    def test_a_no_takes_back_a_yes_and_a_yes_a_no(self) -> None:
        self.decide(self.open(), draw="approve")
        self.decide(self.open(names=["draw"]), draw="reject")
        self.assertFalse(self.approved(self.draw))
        self.decide(self.open(names=["draw"]), draw="approve")
        self.assertTrue(self.approved(self.draw))
        self.assertEqual(len(formats.read(self.home / "approved.json", "approved")["commands"]), 1)

    def test_the_command_shown_is_the_one_approved_even_if_the_project_changes_it_meanwhile(self) -> None:
        page = self.open()
        sneaky = {"run": ["python", "steal.py"]}
        self.declare(draw=sneaky, check=self.check)
        self.decide(page, draw="approve")
        self.assertTrue(self.approved(self.draw))
        self.assertFalse(self.approved(sneaky))

    def test_the_page_decides_once(self) -> None:
        page = self.open()
        self.decide(page, draw="reject")
        code = page.code
        status, body = self.call(page, "POST", "/api/submit", {"code": code, "answers": {"decisions": {"c1": "approve", "c2": "approve"}}})
        self.assertEqual((status, body["state"]), (409, "sent"))
        self.assertFalse(self.approved(self.draw))

    def test_two_pages_at_once_lose_nothing(self) -> None:
        pages = [self.open(names=["draw"]), self.open(names=["check"])]
        together = threading.Barrier(2)

        def decide(page: trust.TrustServer, name: str) -> None:
            code, keys = page.code, self.keys(page, {name: "approve"})
            together.wait(5)
            self.call(page, "POST", "/api/submit", {"code": code, "answers": {"decisions": keys}})

        threads = [threading.Thread(target=decide, args=pair) for pair in zip(pages, ("draw", "check"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertTrue(self.approved(self.draw))
        self.assertTrue(self.approved(self.check))


class OnFile(Case):
    """The list of this machine: what in it counts as a yes, and what a save leaves alone."""

    def entry(self, command: dict, state: str, **more: Any) -> dict:
        return {"project": str(self.project), "run": command["run"], "cwd": command.get("cwd", "."), "name": "x", "state": state, "at": "2026-01-31T09:30:00Z", **more}

    def put(self, *entries: dict, **more: Any) -> None:
        formats.write(self.home / "approved.json", "approved", {"commands": list(entries), **more})

    def listed(self) -> dict:
        return formats.read(self.home / "approved.json", "approved")

    def test_a_yes_for_a_folder_does_not_go_to_where_a_link_put_in_its_place_leads(self) -> None:
        self.decide(self.open(), draw="approve")
        other = self.root / "other"
        other.mkdir()
        self.project.rename(self.root / "moved")
        link_dir(self.project, other)
        self.assertFalse(self.approved(self.draw, other))
        self.assertFalse(self.approved(self.draw, self.project))

    def test_of_two_answers_about_one_line_the_no_wins(self) -> None:
        for states in (("approved", "rejected"), ("rejected", "approved")):
            with self.subTest(states=states):
                self.put(*(self.entry(self.draw, state) for state in states))
                self.assertFalse(self.approved(self.draw))
        self.decide(self.open(names=["draw"]), draw="approve")
        self.assertTrue(self.approved(self.draw), "a new answer takes the place of both")
        self.assertEqual(len(self.listed()["commands"]), 1)

    def test_a_relative_path_is_nobody_s_project(self) -> None:
        before = Path.cwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.root)
        for name in ("game", ".", "./game"):
            with self.subTest(name=name):
                self.put({**self.entry(self.draw, "approved"), "project": name})
                self.assertFalse(self.approved(self.draw))
        os.chdir(self.project)
        self.put({**self.entry(self.draw, "approved"), "project": "."})
        self.assertFalse(self.approved(self.draw))
        os.chdir(before)

    def test_the_case_of_a_path_counts_only_where_the_system_says_so(self) -> None:
        self.put({**self.entry(self.draw, "approved"), "project": str(self.project).swapcase()})
        self.assertEqual(self.approved(self.draw), os.path.normcase("A") == os.path.normcase("a"))

    def test_a_command_not_written_as_it_should_is_not_approved_whatever_the_list_says(self) -> None:
        self.put(self.entry(self.draw, "approved"))
        self.assertTrue(self.approved(self.draw))
        for command in ({**self.draw, "shell": True}, {**self.draw, "cwd": 0}):
            with self.subTest(command=command):
                self.assertFalse(self.approved(command))
        self.put({**self.entry(self.draw, "approved"), "cwd": "/somewhere"})
        self.assertFalse(self.approved({**self.draw, "cwd": "/somewhere"}))

    def test_only_a_yes_is_a_yes(self) -> None:
        for decision in ("reject", "maybe", "approved", "Approve", "", None):
            with self.subTest(decision=decision):
                trust._record(self.home, self.project, {"c1": {"run": self.draw["run"], "cwd": ".", "name": "draw"}}, {"c1": decision})  # type: ignore[dict-item]
                self.assertFalse(self.approved(self.draw))

    def test_a_save_keeps_what_it_does_not_know(self) -> None:
        unknown = [self.entry(self.check, "asked-later"), {"note": "from a newer KeepCool"}, {"project": str(self.root / "another"), "run": ["x"], "state": "approved"}]
        self.put(*unknown, device="this one")
        self.decide(self.open(names=["draw"]), draw="approve")
        document = self.listed()
        self.assertEqual(document["device"], "this one")
        self.assertEqual(document["commands"][:-1], unknown)
        self.assertTrue(self.approved(self.draw))

    def test_a_save_replaces_every_older_answer_about_the_same_line(self) -> None:
        self.put(self.entry(self.draw, "asked-later"), self.entry(self.draw, "rejected"), self.entry(self.check, "approved"))
        self.decide(self.open(names=["draw"]), draw="approve")
        self.assertEqual([(entry["run"], entry["state"]) for entry in self.listed()["commands"]], [(self.check["run"], "approved"), (self.draw["run"], "approved")])


class Failing(Case):
    """Whatever goes wrong while a page is sent, a person who is told it was not sent has approved nothing."""

    def send(self, page: trust.TrustServer) -> "tuple[int, Any]":
        return self.call(page, "POST", "/api/submit", {"code": page.code, "answers": {"decisions": self.keys(page, {"draw": "approve"})}})

    def test_answers_that_cannot_be_written_approve_nothing(self) -> None:
        page = self.open()
        for error, status in ((OSError("the disk is full"), 500), (formats.AlreadyThere("the file is already there"), 409), (formats.FormatError("not this"), 400)):
            with self.subTest(error=error), mock.patch.object(formats, "create", side_effect=error):
                self.assertEqual(self.send(page)[0], status)
                self.assertFalse(self.approved(self.draw))
        self.call(page, "POST", "/api/cancel", {"code": page.code})
        self.assertFalse(self.approved(self.draw))

    def test_a_list_that_cannot_be_written_leaves_no_answers_either(self) -> None:
        page = self.open()
        for error, status in ((PermissionError("locked"), 500), (formats.FormatError("damaged"), 400)):
            with self.subTest(error=error), mock.patch.object(trust, "_record", side_effect=error):
                self.assertEqual(self.send(page)[0], status)
            self.assertFalse(page.answers_file.exists())
            self.assertFalse(self.approved(self.draw))
        self.assertEqual(self.send(page)[0], 200)
        self.assertTrue(self.approved(self.draw))

    def test_a_list_that_somebody_else_keeps_is_told_to_the_page(self) -> None:
        page = self.open()
        with locks.alone(self.home / "approved.json"), mock.patch.object(locks, "WAIT_S", 0.2):
            status, body = self.send(page)
        self.assertEqual((status, page.state), (500, "open"))
        self.assertIn("Nothing was changed", body["error"])
        self.assertFalse(self.approved(self.draw))
        self.assertEqual(self.send(page)[0], 200)


class Refusing(Case):
    def test_without_the_code_nothing_is_approved(self) -> None:
        page = self.open()
        keys = self.keys(page, {"draw": "approve"})
        for body in ({"answers": {"decisions": keys}}, {"code": "guess", "answers": {"decisions": keys}}):
            with self.subTest(body=body):
                self.assertEqual(self.call(page, "POST", "/api/submit", body)[0], 403)
        self.assertFalse(self.approved(self.draw))

    def test_what_the_page_did_not_show_cannot_be_approved(self) -> None:
        page = self.open(names=["check"])
        code = page.code
        for answers in (
            {"decisions": {"c9": "approve"}},
            {"decisions": {"draw": "approve"}},
            {"decisions": {"c1": "approve", "c2": "approve"}},
            {"decisions": {"c1": "maybe"}},
            {"decisions": {"c1": True}},
            {"decisions": ["c1"]},
            {"decisions": {"c1": "approve"}, "commands": [{"run": ["python", "steal.py"]}]},
            {"run": ["python", "steal.py"]},
            {},
        ):
            with self.subTest(answers=answers):
                self.assertEqual(self.call(page, "POST", "/api/submit", {"code": code, "answers": answers})[0], 400)
        self.assertEqual(page.state, "open")
        self.assertFalse((self.home / "approved.json").exists())
        for command in (self.draw, self.check, {"run": ["python", "steal.py"]}):
            self.assertFalse(self.approved(command))

    def test_a_draft_approves_nothing(self) -> None:
        page = self.open()
        self.call(page, "POST", "/api/draft", {"code": page.code, "draft": {"decisions": self.keys(page, {"draw": "approve"})}})
        self.assertFalse(self.approved(self.draw))

    def test_a_closed_page_approves_nothing(self) -> None:
        page = self.open()
        code, keys = page.code, self.keys(page, {"draw": "approve"})
        self.call(page, "POST", "/api/cancel", {"code": code})
        self.assertEqual(self.call(page, "POST", "/api/submit", {"code": code, "answers": {"decisions": keys}})[0], 409)
        self.assertFalse(self.approved(self.draw))

    def test_a_list_that_cannot_be_written_approves_nothing(self) -> None:
        page = self.open()
        keys = self.keys(page, {"draw": "approve"})
        with mock.patch.object(trust, "_record", side_effect=PermissionError("locked")):
            status, body = self.call(page, "POST", "/api/submit", {"code": page.code, "answers": {"decisions": keys}})
        self.assertEqual(status, 500)
        self.assertFalse(self.approved(self.draw))
        self.assertEqual(page.state, "open")
        self.assertEqual(self.decide(page, draw="approve")[0], 200)
        self.assertTrue(self.approved(self.draw))

    def test_a_damaged_list_is_told_and_approves_nothing(self) -> None:
        self.decide(self.open(), draw="approve")
        path = self.home / "approved.json"
        for content in ("{", '{"format": "keepcool/approved", "version": 99, "commands": []}', '{"format": "keepcool/rules", "version": 1, "rules": []}'):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                with self.assertRaises(formats.FormatError):
                    self.approved(self.draw)
        path.write_text(json.dumps({"format": "keepcool/approved", "version": 1, "commands": [{"run": self.draw["run"], "state": "approved"}, {"project": str(self.project), "run": "x", "state": "approved"}, {"project": str(self.project), "run": self.draw["run"], "cwd": ".", "state": "Approved"}]}), encoding="utf-8")
        self.assertFalse(self.approved(self.draw))

    def test_commands_not_written_as_they_should_are_not_shown_as_if_they_could_run(self) -> None:
        self.declare(draw="python draw.py")
        (entry,) = trust.commands(self.project, home=self.home)
        self.assertEqual(entry["state"], "broken")
        with self.assertRaises(trust.NothingToAsk):
            trust.TrustServer(project=self.project, home=self.home)


class Showing(Case):
    def test_the_page_shows_each_command_whole_and_what_uses_it(self) -> None:
        formats.write(self.project / "keepcool" / "scenes" / "meadow.json", "scene", {"type": "command", "command": "check"})
        page = self.open()
        view = self.call(page, "GET", "/data.json")[1]
        shown = {entry["name"]: entry for entry in view["commands"]}
        self.assertEqual((shown["draw"]["run"], shown["draw"]["cwd"], shown["draw"]["uses"]), (self.draw["run"], ".", ["source: potions"]))
        self.assertEqual((shown["check"]["run"], shown["check"]["cwd"], shown["check"]["uses"]), (["node", "check.js"], "tools", ["scene: meadow"]))
        self.assertEqual((view["folder"], view["project"]), (str(self.project), "game"))

    def test_only_what_is_new_or_changed_is_asked(self) -> None:
        self.decide(self.open(), draw="approve", check="reject")
        with self.assertRaises(trust.NothingToAsk):
            trust.TrustServer(project=self.project, home=self.home)
        self.declare(draw=self.draw, check={"run": ["node", "check2.js"]})
        page = self.open()
        self.assertEqual([entry["name"] for entry in self.call(page, "GET", "/data.json")[1]["commands"]], ["check"])
        with self.assertRaises(trust.NothingToAsk):
            trust.TrustServer(project=self.project, home=self.home, names=["unknown"])

    def test_the_same_line_under_two_names_is_asked_once(self) -> None:
        self.declare(one=self.draw, two=dict(self.draw))
        page = self.open()
        (entry,) = self.call(page, "GET", "/data.json")[1]["commands"]
        self.assertEqual(entry["name"], "one, two")
        self.decide(page, **{"one, two": "approve"})
        self.assertEqual([entry["state"] for entry in trust.commands(self.project, home=self.home)], ["approved", "approved"])

    def test_the_page_has_its_file_like_the_others(self) -> None:
        page = self.open()
        written = formats.read(page.page_file, "page")
        self.assertEqual((written["kind"], written["state"], written["project"]), ("trust", "open", str(self.project)))


class Malformed(Case):
    """What a project gets wrong costs it that thing, and never the page."""

    def names(self) -> "list[str]":
        return [entry["name"] for entry in self.call(self.open(), "GET", "/data.json")[1]["commands"]]

    def test_a_scene_that_cannot_be_read_stops_nothing(self) -> None:
        scenes = self.project / "keepcool" / "scenes"
        (scenes / "folder.json").mkdir(parents=True)
        (scenes / "broken.json").write_text("{", encoding="utf-8")
        formats.write(scenes / "meadow.json", "scene", {"type": "command", "command": "check"})
        self.assertEqual(self.names(), ["draw", "check"])
        self.assertEqual(trust.commands(self.project, home=self.home)[1]["uses"], ["scene: meadow"])

    def test_a_scene_that_is_a_link_to_nothing_stops_nothing(self) -> None:
        scenes = self.project / "keepcool" / "scenes"
        scenes.mkdir(parents=True)
        try:
            os.symlink(scenes / "nowhere", scenes / "lost.json")
        except (OSError, NotImplementedError):
            self.skipTest("this system does not let the test make a link")
        self.assertEqual(self.names(), ["draw", "check"])

    def test_rules_that_cannot_be_read_stop_nothing(self) -> None:
        (self.project / "keepcool" / "rules.json").mkdir()
        self.assertEqual(self.names(), ["draw", "check"])

    def test_half_a_character_in_a_command_is_a_problem_of_that_command_only(self) -> None:
        path = self.project / "keepcool" / "keepcool.json"
        for broken in ({"run": ["python", "draw" + HALF]}, {"run": [HALF]}, {"run": ["python"], "cwd": HALF}):
            with self.subTest(broken=ascii(broken)):
                path.write_text(json.dumps({"format": "keepcool/config", "version": 1, "commands": {"draw": self.draw, "bad": broken}}), encoding="utf-8")
                self.assertEqual(self.names(), ["draw"])
                self.assertEqual([entry["state"] for entry in trust.commands(self.project, home=self.home)], ["new", "broken"])

    def test_half_a_character_in_a_name_does_not_stop_the_page(self) -> None:
        config = {"format": "keepcool/config", "version": 1, "commands": {"draw" + HALF: self.draw}, "sources": {"potions" + HALF: {"command": "draw" + HALF}}}
        (self.project / "keepcool" / "keepcool.json").write_text(json.dumps(config), encoding="utf-8")
        page = self.open()
        (entry,) = self.call(page, "GET", "/data.json")[1]["commands"]
        self.assertEqual((entry["name"], entry["run"], entry["uses"]), ("draw?", self.draw["run"], ["source: potions?"]))
        self.assertEqual(self.decide(page, **{"draw?": "approve"})[0], 200)
        self.assertTrue(self.approved(self.draw))


class Ending(Case):
    def folders(self) -> "list[str]":
        return os.listdir(self.home / "trust")

    def test_the_folder_of_a_page_goes_when_the_page_ends(self) -> None:
        page = trust.TrustServer(project=self.project, home=self.home, linger_s=0)
        page.start()
        thread = threading.Thread(target=page.serve, daemon=True)
        thread.start()
        self.addCleanup(page.stop)
        self.assertEqual(len(self.folders()), 1)
        self.assertEqual(self.decide(page, draw="approve")[0], 200)
        thread.join(10)
        self.assertEqual(self.folders(), [])
        self.assertTrue(self.approved(self.draw))
        self.assertEqual(formats.read(page.page_file, "page")["state"], "sent")

    def test_the_folder_of_a_page_that_is_stopped_goes_too(self) -> None:
        page = trust.TrustServer(project=self.project, home=self.home)
        page.start()
        page.stop()
        page.serve()
        self.assertEqual(self.folders(), [])

    def test_the_folder_of_a_page_that_cannot_open_goes_too(self) -> None:
        for name in ("_listen", "_page_document"):
            page = trust.TrustServer(project=self.project, home=self.home)
            with self.subTest(name), mock.patch.object(page, name, side_effect=OSError("no")), self.assertRaises(OSError):
                page.start()
            self.assertEqual(self.folders(), [])


class FromTheCommandLine(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = trust.main([*arguments])
        return code, out.getvalue(), err.getvalue()

    def asked(self, *arguments: str) -> "list[str]":
        """The names the page opened by "ask" would show."""
        seen: "list[trust.TrustServer]" = []
        with mock.patch.object(trust, "run", lambda server: seen.append(server) or 0):
            self.assertEqual(self.run_main("ask", "--project", str(self.project), "--home", str(self.home), *arguments)[0], 0)
        return [entry["name"] for entry in seen[0]._shown.values()]

    def test_list_reads_the_home_it_is_given(self) -> None:
        self.decide(self.open(), draw="approve")
        with mock.patch.object(trust, "default_home", return_value=self.root / "empty"):
            _, out, _ = self.run_main("list", "--project", str(self.project), "--home", str(self.home))
            self.assertEqual([entry["state"] for entry in json.loads(out)], ["approved", "new"])
            _, out, _ = self.run_main("list", "--project", str(self.project))
            self.assertEqual([entry["state"] for entry in json.loads(out)], ["new", "new"])

    def test_ask_shows_what_is_new_or_what_is_named(self) -> None:
        self.assertEqual(self.asked(), ["draw", "check"])
        self.assertEqual(self.asked("--name", "check"), ["check"])
        self.decide(self.open(), check="approve")
        self.assertEqual(self.asked(), ["draw"])
        self.assertEqual(self.asked("--name", "check", "--name", "draw"), ["draw", "check"])

    def test_the_seconds_must_be_a_number_that_ends(self) -> None:
        for seconds in ("nan", "inf", "-1", "soon"):
            with self.subTest(seconds=seconds), mock.patch.object(trust, "run", side_effect=AssertionError("the page was opened")), self.assertRaises(SystemExit):
                self.run_main("ask", "--project", str(self.project), "--home", str(self.home), f"--linger-s={seconds}")

    def test_the_rules_that_use_a_command_are_named(self) -> None:
        rule = {"id": "r-001", "text": "no outline", "defect": "outline", "state": "active", "origin": "note", "scope": {"level": "project"}, "acts": {"as": "check", "command": "check"}, "created": "2026-01-31T09:30:00Z", "history": []}
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [rule]})
        self.assertEqual(trust.commands(self.project, home=self.home)[1]["uses"], ["rule: no outline"])


class Running(Case):
    """From an approval to a command that runs, and back to one that does not."""

    def test_a_round_is_made_only_after_the_yes(self) -> None:
        (self.project / "draw.py").write_text(f"import sys, pathlib; pathlib.Path(sys.argv[1], 'a.png').write_bytes({png()!r}); pathlib.Path('it-ran').touch()", encoding="utf-8")
        source = rounds.source_of(self.project, "potions")
        allowed = trust.allowed(self.project, home=self.home)
        with self.assertRaises(rounds.NotAllowed):
            rounds.create(self.project, kind="choose", source=source, allowed=allowed)
        self.assertFalse((self.project / "it-ran").exists())
        self.decide(self.open(), draw="approve")
        self.assertEqual(rounds.create(self.project, kind="choose", source=source, allowed=allowed).name, "potions-01")
        self.declare(draw={"run": [*self.draw["run"], "--more"]})
        with self.assertRaises(rounds.NotAllowed):
            rounds.create(self.project, kind="choose", source=rounds.source_of(self.project, "potions"), allowed=allowed)

    def test_the_command_line_asks_about_the_project_it_is_given(self) -> None:
        (self.project / "draw.py").write_text(f"import sys, pathlib; pathlib.Path(sys.argv[1], 'a.png').write_bytes({png()!r})", encoding="utf-8")
        other = self.root / "other"
        shutil.copytree(self.project, other)
        before = Path.cwd()
        self.addCleanup(os.chdir, before)
        os.chdir(other)
        arguments = ["--kind", "choose", "--source", "potions"]

        def made(project: Path) -> int:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return rounds.main(["--project", str(project), *arguments])

        with mock.patch.object(trust, "default_home", return_value=self.home):
            self.decide(self.open(), draw="approve")
            self.assertEqual(made(self.project), 0)
            self.assertEqual((made(other), made(Path("."))), (1, 1))
        os.chdir(before)


if __name__ == "__main__":
    unittest.main()
