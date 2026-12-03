"""The review of a round: its page opened as a server of its own, the answers collected afterwards."""

import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import checks, formats, pages, review, rounds, rules, votes
from keepcool.review import ReviewError

from .pictures_for_tests import BLUE, GREEN, RED, png

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
DOOR = PLUGIN / "kc.py"
SENT = "2026-01-31T09:30:00Z"


def call(url: str, method: str = "GET", path: str = "api/state", body: "dict | None" = None) -> "tuple[int, dict]":
    """One request to a page server, by its address."""
    port = int(url.rstrip("/").rsplit(":", 1)[1])
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        data = None if body is None else json.dumps(body).encode()
        connection.request(method, "/" + path, body=data, headers={"Content-Type": "application/json"} if body else {})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class Case(unittest.TestCase):
    kind = "choose"

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "garden"
        self.home = self.root / "home"
        art = self.project / "art"
        art.mkdir(parents=True)
        for name, colour in (("red-1.png", RED), ("green-1.png", GREEN), ("blue-1.png", BLUE)):
            (art / name).write_bytes(png(colour, 16, 16))
        self.folder = rounds.create(self.project, kind=self.kind, source={"folder": "art"}, family="plants")
        self.round = rounds.read(self.folder)["round"]
        self.answers = self.folder / "answers.json"
        self.processes: "list[subprocess.Popen[bytes]]" = []
        self.urls: "list[str]" = []
        self.addCleanup(self.end_servers)

    def end_servers(self) -> None:
        """Every server a test started is cancelled and awaited, so that nothing holds a file of the folder."""
        for url in self.urls:
            with contextlib.suppress(OSError, ValueError, KeyError):
                state = call(url)[1]
                if state["state"] == "open":
                    call(url, "POST", "api/cancel", {"code": state["code"]})
        for process in self.processes:
            process.returncode = None  # open_page let go of it on purpose; here it is awaited
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(20)

    def noting(self) -> Any:
        """While it lasts, the processes that are started are noted down."""
        real = subprocess.Popen

        def popen(*arguments: Any, **keywords: Any) -> "subprocess.Popen[bytes]":
            process = real(*arguments, **keywords)
            self.processes.append(process)
            return process

        return mock.patch.object(subprocess, "Popen", popen)

    def open(self, **options: Any) -> dict:
        """open_page, with the processes it starts noted down."""
        settings: dict = dict(title="Garden plants", home=self.home, linger_s=0)
        settings.update(options)
        name = settings.pop("round_name", self.round)
        with self.noting():
            opened = review.open_page(self.project, name, **settings)
        self.urls.append(opened["url"])
        return opened

    def page(self, name: str, state: str, **more: Any) -> Path:
        """A page file as a server leaves it, for the tests that need no server."""
        document = {"id": name, "title": f"title of {name}", "kind": self.kind, "url": "http://127.0.0.1:9/", "state": state, "project": str(self.project), "answers": str(self.answers), "created": "2026-01-31T09:00:00Z", "updated": SENT}
        document.update(more)
        path = self.home / "pages" / f"{name}.json"
        formats.write(path, "page", document)
        return path

    def answer(self, *items: dict, folder: "Path | None" = None, **more: Any) -> None:
        folder = folder or self.folder
        document = rounds.read(folder)
        formats.write(folder / "answers.json", "answers", {"page": "p-1", "sent": SENT, "answers": {"round": document["round"], "kind": document["kind"], "items": list(items), **more}})

    def voted(self) -> Path:
        return self.project / "keepcool" / "votes" / f"{self.round}.json"


class Opening(Case):
    def test_the_page_is_served_by_a_process_of_its_own(self) -> None:
        opened = self.open()
        self.assertEqual(set(opened), {"url", "id", "page_file"})
        state = call(opened["url"])[1]
        self.assertEqual((state["page"], state["state"], state["kind"], state["title"]), (opened["id"], "open", "choose", "Garden plants"))
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "open")
        self.assertTrue((self.folder / "index.html").is_file())
        self.assertEqual(len(list((self.home / "logs").glob("*.log"))), 1)
        self.assertEqual(len(self.processes), 1)
        self.processes[0].returncode = None  # open_page let go of it on purpose; here it is asked
        self.assertIsNone(self.processes[0].poll())  # it goes on after open_page has returned

    def test_the_lead_goes_into_the_page(self) -> None:
        self.open(lead="Which one is closest?")
        self.assertEqual(formats.read(self.folder / "data.json", "view")["lead"], "Which one is closest?")

    def test_a_page_that_is_alive_is_given_back_and_nothing_starts(self) -> None:
        first = self.open()
        second = self.open()
        self.assertEqual(second, first)
        self.assertEqual(len(self.processes), 1)

    def test_a_page_whose_server_is_gone_is_opened_again_from_its_draft(self) -> None:
        old = self.page("p-old", "open")
        draft = {"choices": {"red-1": "like"}}
        formats.write(self.home / "drafts" / "p-old.json", "draft", {"page": "p-old", "revision": 3, "saved": SENT, "draft": draft})
        opened = self.open()
        self.assertNotEqual(opened["id"], "p-old")
        self.assertEqual(call(opened["url"])[1]["draft"], draft)
        self.assertEqual(formats.read(old, "page")["state"], "cancelled")
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "open")

    def test_the_new_page_keeps_the_draft_too_in_case_it_is_lost_as_well(self) -> None:
        self.page("p-old", "open")
        draft = {"choices": {"red-1": "like"}}
        formats.write(self.home / "drafts" / "p-old.json", "draft", {"page": "p-old", "revision": 3, "saved": SENT, "draft": draft})
        opened = self.open()
        kept = formats.read(self.home / "drafts" / f"{opened['id']}.json", "draft")
        self.assertEqual((kept["page"], kept["draft"]), (opened["id"], draft))

    def test_a_draft_that_cannot_be_read_is_not_a_reason_to_fail(self) -> None:
        self.page("p-old", "open")
        (self.home / "drafts").mkdir(parents=True)
        (self.home / "drafts" / "p-old.json").write_text("{not json", encoding="utf-8")
        opened = self.open()
        self.assertIsNone(call(opened["url"])[1]["draft"])

    def test_a_page_whose_server_is_gone_and_left_no_draft_opens_empty(self) -> None:
        old = self.page("p-old", "open")
        opened = self.open()
        self.assertIsNone(call(opened["url"])[1]["draft"])
        self.assertEqual(formats.read(old, "page")["state"], "cancelled")

    def test_a_page_of_another_round_is_left_alone(self) -> None:
        other = self.page("p-other", "open", answers=str(self.folder.parent / "plants-99" / "answers.json"))
        self.open()
        self.assertEqual(formats.read(other, "page")["state"], "open")

    def test_a_page_that_took_another_server_s_place_is_not_the_same_page(self) -> None:
        other = rounds.read(rounds.create(self.project, kind=self.kind, source={"folder": "art"}, family="plants"))["round"]
        elsewhere = self.open(round_name=other)
        # a page file of this round that points at the server of the other one, but says it is another page
        self.page("p-liar", "open", url=elsewhere["url"])
        opened = self.open()
        self.assertNotIn(opened["id"], (elsewhere["id"], "p-liar"))
        self.assertEqual(formats.read(self.home / "pages" / "p-liar.json", "page")["state"], "cancelled")

    def test_a_round_already_voted_is_refused(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})
        votes.write(self.project, self.folder)
        with self.assertRaisesRegex(ReviewError, "voted already"):
            review.open_page(self.project, self.round, title="t", home=self.home)
        self.assertEqual(self.processes, [])

    def test_a_round_whose_answers_are_there_is_refused(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})
        self.page("p-1", "sent")
        with self.assertRaisesRegex(ReviewError, "answers are already there"):
            review.open_page(self.project, self.round, title="t", home=self.home)
        self.assertEqual(formats.read(self.answers, "answers")["page"], "p-1")

    def test_answers_that_no_page_of_this_person_wrote_are_set_aside_and_do_not_stop_the_round(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})  # it came with the project, say
        for name, state in (("p-1", "cancelled"), ("p-2", "open")):
            self.page(name, state, answers=str(self.folder.parent / "plants-98" / "answers.json"))
        before = self.answers.read_bytes()
        opened = self.open()
        self.assertFalse(self.answers.exists())
        self.assertEqual([path.read_bytes() for path in self.folder.glob("answers-*.json")], [before])
        code = call(opened["url"])[1]["code"]
        self.assertEqual(call(opened["url"], "POST", "api/submit", {"code": code, "answers": {"round": self.round, "kind": "choose", "items": []}})[0], 200)
        self.assertEqual([one["page"] for one in review.collect(self.project, self.home)["collected"]], [opened["id"]])

    def test_answers_that_are_set_aside_are_told_in_the_result(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})
        opened = self.open()
        aside = list(self.folder.glob("answers-set-aside-*.json"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(opened["set_aside"], str(aside[0]))

    def test_answers_that_were_moved_are_put_back_if_the_page_cannot_be_made(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})
        before = self.answers.read_bytes()
        with mock.patch("keepcool.review.pages.build", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.open()
        self.assertEqual((self.answers.read_bytes(), list(self.folder.glob("answers-set-aside-*.json"))), (before, []))

    def test_answers_that_cannot_be_put_back_are_told_where_they_are(self) -> None:
        self.answer({"id": "red-1", "choice": "like"})
        real = os.rename
        calls: "list[int]" = []

        def rename(source: object, target: object) -> None:
            calls.append(1)
            if len(calls) > 1:
                raise OSError("locked")
            real(source, target)

        with mock.patch("keepcool.review.pages.build", side_effect=OSError("disk full")), mock.patch("keepcool.review.os.rename", rename):
            with self.assertRaisesRegex(ReviewError, "answers-set-aside-"):
                self.open()

    def test_answers_that_arrive_while_the_page_is_being_opened_are_not_set_aside(self) -> None:
        first = self.open()
        code = call(first["url"])[1]["code"]
        real, done = review._alive, []

        def alive(document: dict) -> bool:
            if not done:  # the person presses Send just after the server was asked, and the server ends
                done.append(1)
                self.assertEqual(call(first["url"], "POST", "api/submit", {"code": code, "answers": {"round": self.round, "kind": "choose", "items": []}})[0], 200)
                deadline = time.monotonic() + 20
                while real(document) and time.monotonic() < deadline:
                    time.sleep(0.05)
                return False
            return real(document)

        with mock.patch.object(review, "_alive", alive), self.assertRaisesRegex(ReviewError, "answers are already there"):
            self.open()
        self.assertTrue(self.answers.exists())
        self.assertEqual(list(self.folder.glob("answers-set-aside-*.json")), [])
        self.assertEqual(formats.read(first["page_file"], "page")["state"], "sent")
        self.assertEqual([one["page"] for one in review.collect(self.project, self.home)["collected"]], [first["id"]])

    def test_two_opens_at_once_give_the_same_page(self) -> None:
        real, gate = review._launch, threading.Barrier(2)
        opened: "list[Any]" = []
        started: "list[Any]" = []

        def slowly(*arguments: Any) -> dict:
            started.append(arguments)
            time.sleep(0.5)
            return real(*arguments)

        def one() -> None:
            gate.wait(10)
            try:
                opened.append(review.open_page(self.project, self.round, title="t", home=self.home, linger_s=0))
            except BaseException as error:  # noqa: BLE001 - reported by the test
                opened.append(error)

        with self.noting(), mock.patch.object(review, "_launch", slowly):
            threads = [threading.Thread(target=one) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.urls += [page["url"] for page in opened if isinstance(page, dict)]
        self.assertEqual((len(opened), len(started)), (2, 1), opened)
        self.assertEqual(opened[0], opened[1])

    def test_a_round_that_could_be_answered_and_never_collected_is_not_opened(self) -> None:
        document = rounds.read(self.folder)
        first = document["items"][0]
        for items, words in (([*document["items"], first], f"{first['id']}.*twice"), ([{**first, "id": "../x"}], "not the id")):
            with self.subTest(words=words):
                formats.write(self.folder / "round.json", "round", {**document, "items": items})
                with self.assertRaisesRegex(ValueError, words):
                    self.open()
        self.assertEqual(self.processes, [])

    def test_the_draft_of_the_newest_page_that_is_gone_is_the_one_that_is_kept(self) -> None:
        for name in ("p-20260101-old", "p-20260202-new"):
            self.page(name, "open")
            formats.write(self.home / "drafts" / f"{name}.json", "draft", {"page": name, "revision": 1, "saved": SENT, "draft": {"from": name}})
        self.assertEqual(call(self.open()["url"])[1]["draft"], {"from": "p-20260202-new"})

    def test_a_proxy_does_not_come_between_a_page_and_this_machine(self) -> None:
        first = self.open()
        proxies = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, proxies):
            self.assertEqual(self.open(), first)

    def test_a_round_that_is_not_there_is_refused(self) -> None:
        for name in ("plants-77", "../garden", ""):
            with self.subTest(name=name), self.assertRaisesRegex(ReviewError, "no round"):
                review.open_page(self.project, name, title="t", home=self.home)

    def test_a_round_without_a_page_yet_is_refused(self) -> None:
        folder = rounds.create(self.project, kind="explore", source={"folder": "art"}, family="more")
        with mock.patch.object(pages, "KINDS", ("choose",)), self.assertRaisesRegex(rounds.RoundError, "no page yet"):
            review.open_page(self.project, rounds.read(folder)["round"], title="t", home=self.home)

    def test_a_server_that_ends_at_once_is_told_with_what_it_wrote(self) -> None:
        with mock.patch.object(review, "_server_command", return_value=[sys.executable, "-c", "import sys; print('keepcool: no port'); sys.exit(3)"]):
            with self.assertRaisesRegex(ReviewError, "no port"):
                review.open_page(self.project, self.round, title="t", home=self.home)

    def test_a_server_that_says_nothing_is_stopped_after_the_wait(self) -> None:
        with mock.patch.object(review, "_server_command", return_value=[sys.executable, "-c", "import time; time.sleep(60)"]), mock.patch.object(review, "START_WAIT_S", 0.5):
            started = time.monotonic()
            with self.assertRaisesRegex(ReviewError, "did not say where"):
                review.open_page(self.project, self.round, title="t", home=self.home)
            self.assertLess(time.monotonic() - started, 10)

    def test_a_first_line_that_is_not_the_address_is_told(self) -> None:
        with mock.patch.object(review, "_server_command", return_value=[sys.executable, "-c", "print('hello')"]):
            with self.assertRaisesRegex(ReviewError, "hello"):
                review.open_page(self.project, self.round, title="t", home=self.home)

    def test_the_project_is_not_changed_by_opening(self) -> None:
        self.open()
        self.assertFalse(self.voted().exists())
        self.assertFalse((self.project / "keepcool" / "votes").exists())


class Starting(unittest.TestCase):
    def test_on_windows_the_process_has_no_window_and_a_group_of_its_own_and_leaves_the_job_if_it_may(self) -> None:
        first, second = review._attempts(windows=True)
        wanted = 0x08000000 | 0x00000200
        self.assertEqual(first["creationflags"], wanted | 0x01000000)
        self.assertEqual(second["creationflags"], wanted)
        for attempt in (first, second):
            self.assertFalse(attempt["creationflags"] & 0x00000008, "a detached process and a hidden window do not go together")
            self.assertNotIn("start_new_session", attempt)

    def test_elsewhere_the_process_has_a_session_of_its_own(self) -> None:
        self.assertEqual(review._attempts(windows=False), [{"start_new_session": True}])

    def test_a_job_that_does_not_let_a_process_leave_is_done_without(self) -> None:
        seen: "list[dict]" = []

        def popen(command: Any, **keywords: Any) -> str:
            seen.append(keywords)
            if keywords["creationflags"] & 0x01000000:
                raise PermissionError("access denied")
            return "process"

        with mock.patch.object(subprocess, "Popen", popen), tempfile.TemporaryFile() as log:
            made = review._start(["x"], log, review._attempts(windows=True))
        self.assertEqual(made, "process")
        self.assertEqual([bool(keywords["creationflags"] & 0x01000000) for keywords in seen], [True, False])
        self.assertEqual(seen[1]["stdin"], subprocess.DEVNULL)

    def test_another_failure_is_not_hidden_by_trying_again(self) -> None:
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError("no python")), tempfile.TemporaryFile() as log:
            with self.assertRaises(FileNotFoundError):
                review._start(["x"], log, review._attempts(windows=True))


class Draft(unittest.TestCase):
    def run_server(self, *more: str) -> "subprocess.CompletedProcess[str]":
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "page").mkdir()
        (root / "page" / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(root / "page"), "--title", "t", "--kind", "choose"]
        command += ["--project", str(root), "--answers", str(root / "answers.json"), "--home", str(root / "home"), *more]
        self.root = root
        return subprocess.run(command, cwd=PLUGIN, capture_output=True, text=True, timeout=30, check=False)

    def test_a_draft_file_that_is_not_there_is_told_and_nothing_opens(self) -> None:
        done = self.run_server("--draft-from", "missing.json")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("keepcool:", done.stderr)
        self.assertFalse((self.root / "home" / "pages").exists())

    def test_a_file_that_is_no_draft_is_told(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        wrong = Path(folder.name) / "d.json"
        formats.write(wrong, "answers", {"page": "p", "sent": SENT, "answers": {}})
        done = self.run_server("--draft-from", str(wrong))
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("keepcool:", done.stderr)


class Waiting(Case):
    def test_only_pages_that_were_answered_are_waiting(self) -> None:
        self.page("p-1", "sent")
        self.page("p-2", "open")
        self.page("p-3", "collected")
        self.page("p-4", "cancelled")
        self.answer({"id": "red-1", "choice": "like"})
        found = review.waiting(self.project, self.home)
        self.assertEqual(found, [{"page": "p-1", "title": "title of p-1", "kind": "choose", "round": self.round, "sent": SENT, "answers": str(self.answers)}])

    def test_the_pages_of_other_projects_are_not_there_not_even_their_titles(self) -> None:
        other = self.root / "other"
        (other / "keepcool" / "rounds" / "x-01").mkdir(parents=True)
        self.page("p-mine", "sent")
        self.page("p-theirs", "sent", project=str(other), answers=str(other / "keepcool" / "rounds" / "x-01" / "answers.json"), title="a secret title")
        for found in (review.waiting(self.project, self.home), review.status(self.project, self.home)):
            self.assertEqual([page.get("page", page.get("id")) for page in found], ["p-mine"])
            self.assertNotIn("secret", json.dumps(found))

    @unittest.skipUnless(os.name == "nt", "paths differ by case only on Windows")
    def test_a_project_written_in_another_case_is_the_same_project_on_windows(self) -> None:
        self.page("p-1", "sent", project=str(self.project).swapcase())
        self.assertEqual([page["page"] for page in review.waiting(self.project, self.home)], ["p-1"])

    def test_a_page_that_is_not_about_a_round_is_not_waiting(self) -> None:
        self.page("p-trust", "sent", kind="trust", answers=str(self.home / "trust" / "ab12" / "answers.json"))
        self.assertEqual(review.waiting(self.project, self.home), [])

    def test_a_page_file_that_cannot_be_read_does_not_stop_the_others(self) -> None:
        self.page("p-1", "sent")
        (self.home / "pages" / "p-broken.json").write_text("{not json", encoding="utf-8")
        self.assertEqual([page["page"] for page in review.waiting(self.project, self.home)], ["p-1"])

    def test_without_a_home_there_is_nothing(self) -> None:
        self.assertEqual((review.waiting(self.project, self.home), review.status(self.project, self.home)), ([], []))


#: A page server that stops for a long time once the answers are written and before its page file says so.
STOPS_BETWEEN = """
import sys, time
from keepcool import formats, pageserver
real = formats.write

def write(path, kind, data):
    if kind == "page" and data["state"] == "sent":
        print("between the two", flush=True)
        time.sleep(120)
    real(path, kind, data)

formats.write = write
sys.exit(pageserver.main(sys.argv[1:]))
"""


class AServerThatDied(Case):
    """The machine stops after the answers are written and before the page file says that they were sent."""

    def die_between(self) -> dict:
        real = review._server_command

        def command(*arguments: Any) -> "list[str]":
            line = real(*arguments)
            self.assertEqual(line[1:3], ["-m", "keepcool.pageserver"])
            return [line[0], "-c", STOPS_BETWEEN, *line[3:]]

        with mock.patch.object(review, "_server_command", command):
            opened = self.open()
        code = call(opened["url"])[1]["code"]
        body = {"code": code, "answers": {"round": self.round, "kind": "choose", "items": [{"id": "red-1", "choice": "like"}]}}

        def send() -> None:
            with contextlib.suppress(OSError, ValueError, http.client.HTTPException):
                call(opened["url"], "POST", "api/submit", body)

        sender = threading.Thread(target=send)
        sender.start()
        (log,) = (self.home / "logs").glob("*.log")
        deadline = time.monotonic() + 20
        while b"between the two" not in log.read_bytes():
            self.assertLess(time.monotonic(), deadline, "the server never got between the two writes")
            time.sleep(0.05)
        self.processes[0].returncode = None
        self.processes[0].kill()
        self.processes[0].wait(20)
        sender.join(20)
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "open")
        self.assertEqual(formats.read(self.answers, "answers")["page"], opened["id"])
        return opened

    def test_its_answers_are_waiting_and_are_collected_once(self) -> None:
        opened = self.die_between()
        with self.assertRaisesRegex(ReviewError, "collect them"):
            self.open()
        self.assertEqual([page["page"] for page in review.waiting(self.project, self.home)], [opened["id"]])
        done = review.collect(self.project, self.home)
        self.assertEqual(([one["page"] for one in done["collected"]], done["problems"]), ([opened["id"]], []))
        self.assertEqual({item["id"]: item.get("choice") for item in formats.read(self.voted(), "votes")["items"]}["red-1"], "like")
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "collected")
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})

    def test_a_page_whose_server_answers_is_still_its_own(self) -> None:
        opened = self.open()
        formats.write(self.answers, "answers", {"page": opened["id"], "sent": SENT, "answers": {"round": self.round, "kind": "choose", "items": []}})
        self.assertEqual(review.waiting(self.project, self.home), [])
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})

    def test_answers_of_another_page_are_not_taken_for_those_of_this_one(self) -> None:
        self.page("p-2", "open")
        self.answer({"id": "red-1", "choice": "like"})  # they say p-1
        self.assertEqual(review.waiting(self.project, self.home), [])
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})
        self.assertFalse(self.voted().exists())


class Collecting(Case):
    def items(self) -> "list[dict]":
        marks = [{"type": "rectangle", "x0": 0.1, "y0": 0.1, "x1": 0.6, "y1": 0.6}]
        return [
            {"id": "red-1", "choice": "like", "approved": True},
            {"id": "green-1", "choice": "reject", "reasons": ["dull"]},
            {"id": "blue-1", "choice": "almost", "almost": {"marks": marks, "text": "bluer sky"}},
        ]

    def test_the_answers_become_the_votes_and_the_page_is_collected(self) -> None:
        page = self.page("p-1", "sent")
        self.answer(*self.items(), note="more like the first")
        done = review.collect(self.project, self.home)
        self.assertEqual(done["problems"], [])
        (one,) = done["collected"]
        self.assertEqual(one["round"], self.round)
        self.assertEqual(one["counts"], {"liked": 1, "approved": 1, "rejected": 1, "almost": 1})
        self.assertEqual((one["note"], one["votes"], one["page"]), ("more like the first", str(self.voted()), "p-1"))
        (correction,) = one["corrections"]
        self.assertEqual((correction["id"], correction["text"]), ("blue-1", "bluer sky"))
        self.assertTrue(Path(correction["marked"]).is_file())
        self.assertEqual(Path(correction["marked"]), self.project / "keepcool" / "rounds" / self.round / "marked" / "blue-1.png")
        self.assertEqual(formats.read(self.voted(), "votes")["note"], "more like the first")
        self.assertEqual(formats.read(page, "page")["state"], "collected")
        self.assertEqual(review.waiting(self.project, self.home), [])

    def test_an_almost_without_marks_is_a_correction_too_but_has_no_picture(self) -> None:
        self.page("p-1", "sent")
        self.answer({"id": "blue-1", "choice": "almost", "almost": {"marks": [], "text": "bluer"}})
        (one,) = review.collect(self.project, self.home)["collected"]
        self.assertEqual(one["corrections"], [{"id": "blue-1", "subject": "blue", "text": "bluer"}])

    def test_collecting_twice_does_nothing_the_second_time(self) -> None:
        self.page("p-1", "sent")
        self.answer(*self.items())
        review.collect(self.project, self.home)
        before = self.voted().read_bytes()
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})
        self.assertEqual(self.voted().read_bytes(), before)

    def test_votes_that_are_there_with_the_same_time_only_mark_the_page(self) -> None:
        page = self.page("p-1", "sent")
        self.answer(*self.items())
        votes.write(self.project, self.folder)
        before = self.voted().read_bytes()
        done = review.collect(self.project, self.home)
        self.assertEqual((len(done["collected"]), done["problems"]), (1, []))
        self.assertEqual(self.voted().read_bytes(), before)
        self.assertEqual(formats.read(page, "page")["state"], "collected")

    def test_votes_that_are_there_from_another_time_are_a_problem_and_left_as_they_are(self) -> None:
        page = self.page("p-1", "sent")
        self.answer(*self.items())
        votes.write(self.project, self.folder)
        formats.write(self.answers, "answers", {"page": "p-1", "sent": "2026-02-01T10:00:00Z", "answers": {"round": self.round, "kind": "choose", "items": []}})
        before = self.voted().read_bytes()
        done = review.collect(self.project, self.home)
        self.assertEqual(done["collected"], [])
        self.assertEqual(len(done["problems"]), 1)
        self.assertIn(self.round, done["problems"][0]["problem"])
        self.assertEqual(self.voted().read_bytes(), before)
        self.assertEqual(formats.read(page, "page")["state"], "sent")

    def test_answers_that_are_missing_are_told_and_the_page_is_left(self) -> None:
        page = self.page("p-1", "sent")
        done = review.collect(self.project, self.home)
        self.assertEqual((done["collected"], len(done["problems"])), ([], 1))
        self.assertEqual(done["problems"][0]["page"], "p-1")
        self.assertEqual(formats.read(page, "page")["state"], "sent")

    def test_answers_that_are_damaged_are_told_and_the_page_is_left(self) -> None:
        page = self.page("p-1", "sent")
        self.answers.write_text("{not json", encoding="utf-8")
        done = review.collect(self.project, self.home)
        self.assertEqual(len(done["problems"]), 1)
        self.assertEqual(formats.read(page, "page")["state"], "sent")
        self.assertFalse(self.voted().exists())

    def test_one_that_fails_does_not_stop_the_others(self) -> None:
        second = rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="trees")
        self.page("p-1", "sent")  # no answers: fails
        formats.write(self.home / "pages" / "p-2.json", "page", {"id": "p-2", "title": "Trees", "kind": "verdict", "url": "http://127.0.0.1:9/", "state": "sent", "project": str(self.project), "answers": str(second / "answers.json")})
        self.answer({"id": "red-1", "choice": "like"}, folder=second)
        done = review.collect(self.project, self.home)
        self.assertEqual([one["round"] for one in done["collected"]], ["trees-01"])
        self.assertEqual([problem["page"] for problem in done["problems"]], ["p-1"])

    def test_answers_that_a_page_would_not_have_written_are_a_problem(self) -> None:
        page = self.page("p-1", "sent")
        self.answer({"id": "nothing-like-it", "choice": "like"})
        done = review.collect(self.project, self.home)
        self.assertEqual(len(done["problems"]), 1)
        self.assertEqual(formats.read(page, "page")["state"], "sent")

    def test_the_pages_of_other_projects_are_never_collected(self) -> None:
        other = self.root / "other"
        (other / "keepcool").mkdir(parents=True)
        page = self.page("p-theirs", "sent", project=str(other))
        self.answer({"id": "red-1", "choice": "like"})
        self.assertEqual(review.collect(self.project, self.home), {"collected": [], "problems": []})
        self.assertEqual(formats.read(page, "page")["state"], "sent")
        self.assertFalse(self.voted().exists())

    def test_two_collectors_at_once_write_the_votes_once_and_collect_the_page_once(self) -> None:
        self.page("p-1", "sent")
        self.answer(*self.items())
        gate = threading.Barrier(2)
        results: "list[dict]" = []
        failures: "list[BaseException]" = []

        def collector() -> None:
            try:
                gate.wait(10)
                results.append(review.collect(self.project, self.home))
            except BaseException as error:  # noqa: BLE001 - reported by the test
                failures.append(error)

        threads = [threading.Thread(target=collector) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(failures, [])
        self.assertEqual(sum(len(done["collected"]) for done in results), 1)
        self.assertEqual([done["problems"] for done in results], [[], []])
        self.assertEqual(formats.read(self.voted(), "votes")["round"], self.round)
        self.assertEqual(formats.read(self.home / "pages" / "p-1.json", "page")["state"], "collected")


class Status(Case):
    def test_each_page_of_the_project_with_its_state_and_whether_an_open_one_answers(self) -> None:
        opened = self.open()
        self.page("p-old", "cancelled")
        self.page("p-gone", "open", answers=str(self.folder.parent / "plants-98" / "answers.json"))
        found = {page["id"]: page for page in review.status(self.project, self.home)}
        self.assertEqual(set(found), {opened["id"], "p-old", "p-gone"})
        self.assertEqual((found[opened["id"]]["state"], found[opened["id"]]["alive"]), ("open", True))
        self.assertEqual((found["p-gone"]["state"], found["p-gone"]["alive"]), ("open", False))
        self.assertEqual(found["p-old"]["state"], "cancelled")
        self.assertNotIn("alive", found["p-old"])
        self.assertEqual(found[opened["id"]]["round"], self.round)


class BeforeTheEyes(Case):
    """What the page shows of the checks and of what was redone, which is all made before the person comes."""

    def tools(self) -> None:
        """A project that draws flowers with a command, and a check that finds the red ones."""
        tools = self.project / "tools"
        tools.mkdir()
        for name, colour in (("red", RED), ("green", GREEN), ("stump", BLUE)):
            (tools / f"{name}.png").write_bytes(png(colour, 16, 16))
        (tools / "colour.txt").write_text("red", encoding="utf-8")
        (tools / "draw.py").write_text(
            "import shutil, sys\nfrom pathlib import Path\nhere = Path(__file__).parent\nout = Path(sys.argv[1])\n"
            "shutil.copy(here / (here.joinpath('colour.txt').read_text().strip() + '.png'), out / 'flower.png')\n"
            "shutil.copy(here / 'stump.png', out / 'stump.png')\n",
            encoding="utf-8",
        )
        (tools / "look.py").write_text(
            "import json, sys\nfrom pathlib import Path\nfolder, out = Path(sys.argv[1]), Path(sys.argv[2])\n"
            "red = (Path(__file__).parent / 'red.png').read_bytes()\nfound = {}\n"
            "for item in json.loads((folder / 'round.json').read_text())['items']:\n"
            "    if item['id'] == 'stump':\n        found['stump'] = 'still too small'\n"
            "    elif (folder / item['file']).read_bytes() == red:\n        found[item['id']] = 'red'\n"
            "(out / 'checks.json').write_text(json.dumps({'items': found}))\n",
            encoding="utf-8",
        )
        formats.write(
            self.project / "keepcool" / "keepcool.json",
            "config",
            {
                "commands": {"draw": {"run": [sys.executable, "tools/draw.py", "{out}"]}, "look": {"run": [sys.executable, "tools/look.py", "{round}", "{out}"]}},
                "sources": {"garden": {"command": "draw", "family": "plants"}},
                "pages": {"language": "en"},
            },
        )
        rules.add(self.project, text="Flowers are not red.", scope={"level": "family", "name": "plants"}, acts={"as": "check", "command": "look"}, defect="red flower", origin="note", state="active")

    def data(self, name: str) -> dict:
        return formats.read(self.project / "keepcool" / "rounds" / name / "data.json", "view")

    def test_the_checks_that_were_run_are_in_the_page_and_the_ones_that_were_not_run_are_not_made_up(self) -> None:
        self.tools()
        rules.add(self.project, text="Plants are green.", scope={"level": "project"}, acts={"as": "check", "command": "look"}, defect="not green", origin="note", state="active")
        source = rounds.source_of(self.project, "garden")
        name = rounds.read(rounds.create(self.project, kind="choose", source=source, allowed=lambda command: True))["round"]
        self.open(round_name=name)
        self.assertNotIn("checks", self.data(name))  # opening does not run them
        self.assertFalse((self.project / "keepcool" / "rounds" / name / "checks.json").exists())

    def test_a_rule_marks_an_item_the_drawing_is_corrected_and_the_new_round_has_it_redone(self) -> None:
        self.tools()
        yes = lambda command: True  # noqa: E731
        source = rounds.source_of(self.project, "garden")
        first = rounds.read(rounds.create(self.project, kind="choose", source=source, allowed=yes))["round"]
        outcome = checks.run(self.project, first, yes)
        self.assertEqual([(entry["state"], sorted(entry["items"])) for entry in outcome["checks"]], [("done", ["flower", "stump"])])
        said = checks.for_page(self.project, first)["flower"][0]["text"]
        self.assertEqual(said, "Flowers are not red: red")
        (self.project / "tools" / "colour.txt").write_text("green", encoding="utf-8")  # the project's drawing is corrected
        folder = rounds.create(self.project, kind="choose", source=source, allowed=yes, replaces=first, redone={"flower": {"why": said, "how": "painted green"}}, home=self.home)
        second = rounds.read(folder)["round"]
        checks.run(self.project, second, yes)
        self.open(round_name=second)
        data = self.data(second)
        self.assertEqual(data["checks"], {"stump": [{"text": "Flowers are not red: still too small"}]})
        self.assertEqual([(entry["id"], entry["why"], entry["how"], entry["pass"], entry["file"]) for entry in data["redone"]], [("flower", said, "painted green", 1, "redone/1/flower.png")])
        self.assertEqual((folder / "redone" / "1" / "flower.png").read_bytes(), (self.project / "tools" / "red.png").read_bytes())  # the old version is kept
        self.assertEqual((folder / "images" / "flower.png").read_bytes(), (self.project / "tools" / "green.png").read_bytes())  # and the new one is shown
        self.assertEqual(rounds.read(folder)["replaces"], first)

    def test_the_marks_of_a_round_are_in_the_page_when_it_is_opened(self) -> None:
        self.tools()
        name = rounds.read(rounds.create(self.project, kind="choose", source=rounds.source_of(self.project, "garden"), allowed=lambda command: True))["round"]
        checks.run(self.project, name, lambda command: True)
        self.open(round_name=name)
        self.assertEqual(sorted(self.data(name)["checks"]), ["flower", "stump"])
        self.assertNotIn("redone", self.data(name))


class FromAnotherProcess(Case):
    """The way it is used: a process opens the page and ends, the answer goes to the server that lives on, another process collects."""

    def door(self, *arguments: str) -> "subprocess.CompletedProcess[str]":
        with tempfile.TemporaryDirectory() as elsewhere:
            return subprocess.run([sys.executable, str(DOOR), "review", *arguments, "--project", str(self.project), "--home", str(self.home)], cwd=elsewhere, capture_output=True, text=True, timeout=60, check=False)

    def test_open_in_one_process_answer_the_server_collect_in_another(self) -> None:
        done = self.door("open", "--round", self.round, "--title", "Garden plants", "--linger-s", "0")
        self.assertEqual(done.returncode, 0, done.stderr)
        opened = json.loads(done.stdout)
        self.urls.append(opened["url"])
        self.assertEqual(set(opened), {"url", "id", "page_file"})
        state = call(opened["url"])[1]  # the process that opened it is gone, and the page is not
        self.assertEqual(state["state"], "open")
        self.assertEqual(json.loads(self.door("waiting").stdout), [])
        self.assertEqual(json.loads(self.door("status").stdout)[0]["alive"], True)
        marks = [{"type": "line", "x0": 0, "y0": 0, "x1": 1, "y1": 1}]
        answers = {"round": self.round, "kind": "choose", "items": [{"id": "red-1", "choice": "like", "approved": True}, {"id": "blue-1", "choice": "almost", "almost": {"marks": marks, "text": "bluer"}}], "note": "nearly"}
        status, sent = call(opened["url"], "POST", "api/submit", {"code": state["code"], "answers": answers})
        self.assertEqual((status, sent["state"]), (200, "sent"))
        waiting = json.loads(self.door("waiting").stdout)
        self.assertEqual([(page["round"], page["kind"]) for page in waiting], [(self.round, "choose")])
        collected = self.door("collect")
        self.assertEqual(collected.returncode, 0, collected.stderr)
        (one,) = json.loads(collected.stdout)["collected"]
        self.assertEqual((one["counts"]["liked"], one["counts"]["almost"], one["note"]), (1, 1, "nearly"))
        self.assertEqual(Path(one["corrections"][0]["marked"]).name, "blue-1.png")
        self.assertEqual(formats.read(self.voted(), "votes")["note"], "nearly")
        self.assertEqual(json.loads(self.door("waiting").stdout), [])
        self.assertEqual(self.door("open", "--round", self.round, "--title", "again").returncode, 1)

    def test_a_failure_is_one_clear_line_and_an_exit_code(self) -> None:
        done = self.door("open", "--round", "plants-77", "--title", "t")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertEqual(len(done.stderr.strip().splitlines()), 1)
        self.assertTrue(done.stderr.startswith("keepcool:"))

    def test_a_problem_in_collecting_is_told_on_stderr_and_in_the_exit_code(self) -> None:
        self.page("p-1", "sent")
        done = self.door("collect")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["collected"], [])
        self.assertIn("p-1", done.stderr)

    def test_without_a_command_the_usage_is_told(self) -> None:
        self.assertEqual(self.door().returncode, 2)


if __name__ == "__main__":
    unittest.main()
