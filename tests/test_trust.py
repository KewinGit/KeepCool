"""Commands of a project run only after a person has read them in a page and said yes; a changed one asks again."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, rounds, trust

from .pictures_for_tests import png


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


if __name__ == "__main__":
    unittest.main()
