"""The local server behind a page: its files, the host check, the draft, one final submission, the page file."""

import contextlib
import errno
import http.client
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from keepcool import formats, pageserver
from keepcool.pageserver import PageServer


def has_ipv6() -> bool:
    """True if this machine has ::1, the IPv6 address "localhost" can also mean."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False


class Clock:
    """The time the server sees, moved by hand."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Case(unittest.TestCase):
    lifetime_s = 3600
    linger_s = 60

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.page_dir = self.root / "round" / "page"
        (self.page_dir / "art").mkdir(parents=True)
        (self.page_dir / "index.html").write_text('<!doctype html><title>t</title><script src="app.js"></script>', encoding="utf-8")
        (self.page_dir / "app.js").write_text("fetch('api/state')", encoding="utf-8")
        (self.page_dir / "art" / "one.png").write_bytes(b"\x89PNG not really")
        (self.page_dir / "notes.xyz").write_text("a type the server does not know", encoding="utf-8")
        (self.root / "round" / "secret.txt").write_text("not for the page", encoding="utf-8")
        (self.root / "round" / "secret.json").write_text('"not for the page"', encoding="utf-8")
        self.home = self.root / "home"
        self.answers = self.root / "round" / "answers.json"
        self.clock = Clock()
        self.page = self.open_page()

    def open_page(self, **options: object) -> PageServer:
        settings: dict = dict(
            page_dir=self.page_dir,
            title="Potions, round 2",
            kind="choose",
            project=self.root / "project",
            answers=self.answers,
            home=self.home,
            lifetime_s=self.lifetime_s,
            linger_s=self.linger_s,
            clock=self.clock,
        )
        settings.update(options)
        page = PageServer(**settings)
        page.start()
        thread = threading.Thread(target=page.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(page.stop)
        self.threads = getattr(self, "threads", {})
        self.threads[page.id] = thread
        return page

    def call(self, method: str, path: str, body: object = None, *, page: "PageServer | None" = None, host: "str | None" = None, headers: "dict | None" = None, raw: "bytes | None" = None) -> "tuple[int, Any, http.client.HTTPResponse]":
        """One request on a new connection, as another browser would make it: status, body, response."""
        connection = http.client.HTTPConnection("127.0.0.1", (page or self.page).port, timeout=5)
        self.addCleanup(connection.close)
        send = dict(headers or {})
        if host is not None:
            send["Host"] = host
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            send.setdefault("Content-Type", "application/json")
        connection.request(method, path, body=data, headers=send)
        response = connection.getresponse()
        content = response.read()
        is_json = (response.getheader("Content-Type") or "").startswith("application/json")
        return response.status, (json.loads(content) if is_json and content else content), response

    def signed(self, **body: object) -> dict:
        return {"code": self.page.code, **body}

    def page_file(self, page: "PageServer | None" = None) -> dict:
        return formats.read((page or self.page).page_file, "page")

    def state(self) -> dict:
        status, body, _ = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        return body


class Address(Case):
    """Nobody else can stand at the address of the page, and nobody can fill it up."""

    @unittest.skipUnless(has_ipv6(), "no IPv6 on this machine")
    def test_localhost_is_this_page_on_ipv6_too(self) -> None:
        connection = http.client.HTTPConnection("::1", self.page.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/state", headers={"Host": f"localhost:{self.page.port}"})
        self.assertEqual(json.loads(connection.getresponse().read())["page"], self.page.id)

    @unittest.skipUnless(has_ipv6(), "no IPv6 on this machine")
    def test_a_port_taken_on_ipv6_is_not_used(self) -> None:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as other:
            other.bind(("::1", 0))
            other.listen()
            taken = other.getsockname()[1]
            page = self.open_page(port=taken, answers=self.root / "round" / "answers-2.json")
            self.assertNotEqual(page.port, taken)
            self.assertEqual(self.call("GET", "/api/state", page=page)[1]["page"], page.id)

    def test_a_machine_without_ipv6_still_gets_its_page(self) -> None:
        no_ipv6 = OSError(errno.EADDRNOTAVAIL, "no such address")
        with mock.patch.object(pageserver, "_Server6", side_effect=no_ipv6):
            page = self.open_page(answers=self.root / "round" / "answers-2.json")
        self.assertEqual(self.call("GET", "/api/state", page=page)[1]["page"], page.id)

    def test_another_program_cannot_share_the_port(self) -> None:
        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            if family == socket.AF_INET6 and not has_ipv6():
                continue
            for option in ("SO_REUSEADDR", "SO_REUSEPORT"):
                if not hasattr(socket, option):
                    continue
                with self.subTest(address=address, option=option), socket.socket(family, socket.SOCK_STREAM) as other:
                    other.setsockopt(socket.SOL_SOCKET, getattr(socket, option), 1)
                    with self.assertRaises(OSError):
                        other.bind((address, self.page.port))
                        other.listen()

    def test_a_connection_that_says_nothing_is_closed(self) -> None:
        with mock.patch.object(pageserver, "SILENT_S", 0.2):
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=5) as silent:
                self.assertEqual(silent.recv(1), b"")

    def test_a_request_that_never_ends_is_cut(self) -> None:
        with mock.patch.object(pageserver, "REQUEST_S", 0.5):
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=5) as slow:
                slow.sendall(b"GET /api/state HTTP/1.1\r\n")
                cut = False
                for _ in range(100):  # a header every now and then, so it is never silent for long
                    try:
                        slow.sendall(b"X-More: 1\r\n")
                    except OSError:
                        cut = True
                        break
                    threading.Event().wait(0.05)
                self.assertTrue(cut)

    def test_too_many_connections_are_turned_away_and_the_page_comes_back(self) -> None:
        with mock.patch.object(pageserver, "MAX_CONNECTIONS", 3):
            held = [socket.create_connection(("127.0.0.1", self.page.port), timeout=5) for _ in range(3)]
            for connection in held:
                connection.sendall(b"GET /api/state HTTP/1.1\r\n")  # begun, never finished
            for _ in range(100):
                if self.page.connections() == 3:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(self.page.connections(), 3)
            with self.assertRaises((OSError, http.client.HTTPException)):
                self.call("GET", "/api/state")
            for connection in held:
                connection.close()
            for _ in range(100):
                if self.page.connections() == 0:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(self.call("GET", "/api/state")[0], 200)


class Files(Case):
    def test_the_page_and_its_files_are_served(self) -> None:
        status, body, response = self.call("GET", "/")
        self.assertEqual((status, response.getheader("Content-Type")), (200, "text/html; charset=utf-8"))
        self.assertIn(b"app.js", body)
        self.assertEqual(self.call("GET", "/app.js")[1], b"fetch('api/state')")
        status, body, response = self.call("GET", "/art/one.png")
        self.assertEqual((status, response.getheader("Content-Type"), body), (200, "image/png", b"\x89PNG not really"))

    def test_a_question_mark_and_what_follows_do_not_change_the_file(self) -> None:
        self.assertEqual(self.call("GET", "/app.js?v=2")[1], b"fetch('api/state')")
        self.assertEqual(self.call("GET", "/?from=phone")[0], 200)

    def test_asking_for_the_headers_only_gives_no_body(self) -> None:
        status, body, response = self.call("HEAD", "/app.js")
        self.assertEqual((status, body, response.getheader("Content-Length")), (200, b"", str(len(b"fetch('api/state')"))))

    def test_every_answer_forbids_other_origins_caching_and_sniffing(self) -> None:
        for path in ("/", "/app.js", "/api/state", "/missing"):
            with self.subTest(path=path):
                response = self.call("GET", path)[2]
                policy = response.getheader("Content-Security-Policy") or ""
                self.assertIn("default-src 'self'", policy)
                self.assertNotIn("http:", policy)
                self.assertNotIn("https:", policy)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
                self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                self.assertIn("frame-ancestors 'self'", policy)
                self.assertEqual(response.getheader("X-Frame-Options"), "SAMEORIGIN")
                self.assertEqual(response.getheader("Cross-Origin-Resource-Policy"), "same-origin")

    def test_nothing_outside_the_page_folder_is_served(self) -> None:
        outside = ("/../secret.json", "/%2e%2e/secret.json", "/art/../../secret.json", "/..%5csecret.json", "/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/..%5csecret.txt", "/art/../../secret.txt", "//" + str(self.root / "round" / "secret.txt"), "/" + str(self.root / "round" / "secret.txt"))
        for path in outside:
            with self.subTest(path=path):
                status, body, _ = self.call("GET", path.replace("\\", "%5c").replace(" ", "%20"))
                self.assertEqual(status, 404)
                self.assertNotIn(b"not for the page", body if isinstance(body, bytes) else json.dumps(body).encode())

    def test_folders_missing_files_and_unknown_types_are_not_found(self) -> None:
        for path in ("/art", "/art/", "/missing.html", "/notes.xyz", "/index.html.", "/INDEX.HTML", "/index.html%20", "/art/ONE.png"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 404)

    def test_a_request_for_a_piece_gets_the_whole_file(self) -> None:
        status, body, response = self.call("GET", "/art/one.png", headers={"Range": "bytes=0-3"})
        self.assertEqual((status, body), (200, b"\x89PNG not really"))
        self.assertIsNone(response.getheader("Content-Range"))

    def test_other_methods_are_refused(self) -> None:
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            with self.subTest(method=method):
                self.assertEqual(self.call(method, "/api/draft", self.signed(draft={}))[0], 405)
        self.assertEqual(self.call("POST", "/index.html", self.signed())[0], 404)
        self.assertEqual(self.call("GET", "/api/submit")[0], 405)


class Host(Case):
    def test_this_machine_is_accepted_on_any_port(self) -> None:
        for host in (f"127.0.0.1:{self.page.port}", "127.0.0.1:1", "localhost:54321", "localhost", "LOCALHOST:8000"):
            with self.subTest(host=host):
                self.assertEqual(self.call("GET", "/api/state", host=host)[0], 200)

    def test_any_other_name_is_refused_even_for_reading(self) -> None:
        for host in ("example.com", "127.0.0.1.example.com", "localhost.example.com:8000", "attacker@127.0.0.1", "[::1]", ""):
            for path in ("/", "/api/state"):
                with self.subTest(host=host, path=path):
                    status, body, _ = self.call("GET", path, host=host)
                    self.assertEqual(status, 403)
                    self.assertNotIn(self.page.code.encode(), body if isinstance(body, bytes) else json.dumps(body).encode())

    def test_what_another_site_embeds_or_fetches_is_refused(self) -> None:
        for site in ("cross-site", "same-site"):
            for mode, destination in (("no-cors", "script"), ("navigate", "iframe"), ("cors", "empty"), ("no-cors", "image")):
                for path in ("/", "/app.js", "/api/state"):
                    with self.subTest(site=site, destination=destination, path=path):
                        headers = {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": destination}
                        status, body, _ = self.call("GET", path, headers=headers)
                        self.assertEqual(status, 403)
                        self.assertNotIn(self.page.code.encode(), json.dumps(body).encode())

    def test_a_link_followed_from_anywhere_and_the_page_s_own_requests_are_served(self) -> None:
        followed = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        own = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
        typed = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        self.assertEqual(self.call("GET", "/", headers=followed)[0], 200)
        self.assertEqual(self.call("GET", "/", headers=typed)[0], 200)
        self.assertEqual(self.call("GET", "/api/state", headers=own)[0], 200)
        self.assertEqual(self.call("POST", "/api/draft", self.signed(draft={"a": 1}), headers=own)[0], 200)

    def test_a_request_without_host_is_refused(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.page.port, timeout=5)
        self.addCleanup(connection.close)
        connection.putrequest("GET", "/api/state", skip_host=True)
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 403)

    def test_a_submission_under_another_name_changes_nothing(self) -> None:
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 1}), host="example.com")[0], 403)
        self.assertEqual(self.state()["state"], "open")
        self.assertFalse(self.answers.exists())


class PageFile(Case):
    def test_an_open_page_has_its_file(self) -> None:
        self.assertEqual(self.page.page_file, self.home / "pages" / f"{self.page.id}.json")
        written = self.page_file()
        self.assertEqual(written["url"], f"http://127.0.0.1:{self.page.port}/")
        self.assertEqual(
            {name: written[name] for name in ("id", "title", "kind", "state", "project", "answers")},
            {"id": self.page.id, "title": "Potions, round 2", "kind": "choose", "state": "open", "project": str(self.root / "project"), "answers": str(self.answers)},
        )
        self.assertEqual((written["created"], written["expires"]), ("2027-01-15T08:00:00Z", "2027-01-15T09:00:00Z"))
        self.assertNotIn(self.page.code, self.page.page_file.read_text(encoding="utf-8"))

    def test_a_busy_port_means_another_port_and_the_file_says_which(self) -> None:
        second = self.open_page(port=self.page.port, answers=self.root / "round" / "answers-2.json")
        self.assertNotEqual(second.port, self.page.port)
        self.assertEqual(self.page_file(second)["url"], f"http://127.0.0.1:{second.port}/")
        self.assertEqual(self.call("GET", "/api/state", page=second)[1]["page"], second.id)
        self.assertEqual(self.state()["page"], self.page.id)

    def test_a_page_does_not_open_over_answers_already_given(self) -> None:
        other = self.root / "round" / "answers-3.json"
        other.write_text("{}", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            PageServer(page_dir=self.page_dir, title="t", kind="choose", project=self.root, answers=other, home=self.home, clock=self.clock).start()
        self.assertEqual([p.name for p in (self.home / "pages").iterdir()], [f"{self.page.id}.json"])
        self.assertEqual(other.read_text(encoding="utf-8"), "{}")

    def test_a_page_without_index_does_not_open(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(FileNotFoundError):
            PageServer(page_dir=empty, title="t", kind="choose", project=self.root, answers=self.root / "a.json", home=self.home).start()
        self.assertEqual(len(list((self.home / "pages").iterdir())), 1)


class Draft(Case):
    def test_the_draft_kept_is_the_last_one_that_arrived(self) -> None:
        self.assertEqual((self.state()["draft"], self.state()["revision"]), (None, 0))
        status, body, _ = self.call("POST", "/api/draft", self.signed(draft={"red-potion-1": "like"}))
        self.assertEqual((status, body["revision"]), (200, 1))
        status, body, _ = self.call("POST", "/api/draft", self.signed(draft={"red-potion-1": "reject", "note": "déjà vu"}))
        self.assertEqual((status, body["revision"]), (200, 2))
        seen_elsewhere = self.state()
        self.assertEqual((seen_elsewhere["draft"], seen_elsewhere["revision"]), ({"red-potion-1": "reject", "note": "déjà vu"}, 2))

    def test_the_draft_is_also_on_disk_and_not_among_the_page_files(self) -> None:
        self.call("POST", "/api/draft", self.signed(draft={"red-potion-1": "like"}))
        on_disk = formats.read(self.home / "drafts" / f"{self.page.id}.json", "draft")
        self.assertEqual((on_disk["page"], on_disk["revision"], on_disk["draft"]), (self.page.id, 1, {"red-potion-1": "like"}))
        self.assertEqual([p.name for p in (self.home / "pages").iterdir()], [f"{self.page.id}.json"])

    def test_a_draft_without_the_code_in_the_body_is_refused(self) -> None:
        in_headers = {"X-KeepCool-Code": self.page.code, "Authorization": f"Bearer {self.page.code}", "Cookie": f"code={self.page.code}"}
        attempts = (
            ({"draft": {"a": 1}}, None),
            ({"code": "", "draft": {"a": 1}}, None),
            ({"code": self.page.code + "x", "draft": {"a": 1}}, None),
            ({"code": [self.page.code], "draft": {"a": 1}}, None),
            ({"draft": {"a": 1}}, in_headers),
        )
        for body, headers in attempts:
            with self.subTest(body=body, headers=bool(headers)):
                self.assertEqual(self.call("POST", "/api/draft", body, headers=headers)[0], 403)
        self.assertEqual(self.state()["revision"], 0)
        self.assertFalse((self.home / "drafts").exists())

    def test_a_body_that_is_not_what_is_asked_is_refused(self) -> None:
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(self.call("POST", "/api/draft", raw=b"{not json", headers=json_type)[0], 400)
        self.assertEqual(self.call("POST", "/api/draft", raw=b'["code"]', headers=json_type)[0], 400)
        self.assertEqual(self.call("POST", "/api/draft", self.signed(draft=["a"]))[0], 400)
        self.assertEqual(self.call("POST", "/api/draft", self.signed())[0], 400)
        for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
            with self.subTest(content_type=content_type):
                raw = json.dumps(self.signed(draft={"a": 1})).encode()
                self.assertEqual(self.call("POST", "/api/draft", raw=raw, headers={"Content-Type": content_type})[0], 415)
        self.assertEqual(self.state()["revision"], 0)

    def test_a_body_that_is_too_large_is_told_so(self) -> None:
        too_large = b'{"code": "' + b"x" * (2 * 1024 * 1024) + b'"}'
        status, body, _ = self.call("POST", "/api/draft", raw=too_large, headers={"Content-Type": "application/json"})
        self.assertEqual((status, "too large" in body["error"]), (413, True))
        self.assertEqual(self.state()["revision"], 0)

    def test_a_body_announced_as_huge_is_refused_before_reading_it(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.page.port, timeout=5)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/api/draft")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(64 * 1024 * 1024))
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 413)


class Submission(Case):
    def test_the_answers_are_written_and_the_page_says_sent(self) -> None:
        self.call("POST", "/api/draft", self.signed(draft={"red-potion-1": "like"}))
        self.clock.now += 90
        status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"red-potion-1": "approved"}))
        self.assertEqual((status, body), (200, {"state": "sent", "sent": "2027-01-15T08:01:30Z"}))
        written = formats.read(self.answers, "answers")
        self.assertEqual((written["page"], written["sent"], written["answers"]), (self.page.id, "2027-01-15T08:01:30Z", {"red-potion-1": "approved"}))
        on_file = self.page_file()
        self.assertEqual((on_file["state"], on_file["updated"]), ("sent", "2027-01-15T08:01:30Z"))
        seen = self.state()
        self.assertEqual((seen["state"], seen["answers"], seen["sent"]), ("sent", {"red-potion-1": "approved"}, "2027-01-15T08:01:30Z"))
        self.assertNotIn("code", seen)

    def test_the_second_submission_is_told_what_the_first_one_sent(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"who": "first"}))
        before = self.answers.read_bytes()
        status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"who": "second"}))
        self.assertEqual((status, body["state"], body["answers"]), (409, "sent", {"who": "first"}))
        self.assertEqual(self.answers.read_bytes(), before)

    def test_of_many_submissions_at_once_exactly_one_wins(self) -> None:
        together = threading.Barrier(8)
        results: list = []

        def submit(who: int) -> None:
            together.wait(5)
            status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"who": who}))
            results.append((status, who, body))

        threads = [threading.Thread(target=submit, args=(who,)) for who in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        winners = [who for status, who, _ in results if status == 200]
        self.assertEqual(len(results), 8)
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(formats.read(self.answers, "answers")["answers"], {"who": winners[0]})
        for status, who, body in results:
            if who != winners[0]:
                self.assertEqual((status, body["answers"]), (409, {"who": winners[0]}))

    def test_a_submission_without_the_right_code_changes_nothing(self) -> None:
        for body in ({"answers": {"a": 1}}, {"code": "nope", "answers": {"a": 1}}):
            with self.subTest(body=body):
                self.assertEqual(self.call("POST", "/api/submit", body)[0], 403)
        self.assertEqual(self.call("POST", "/api/submit", {"answers": {"a": 1}}, headers={"X-KeepCool-Code": self.page.code})[0], 403)
        self.assertEqual(self.state()["state"], "open")
        self.assertFalse(self.answers.exists())
        self.assertEqual(self.page_file()["state"], "open")

    def test_answers_that_are_not_an_object_are_refused_and_the_page_stays_open(self) -> None:
        for answers in (["a"], "all good", None):
            with self.subTest(answers=answers):
                self.assertEqual(self.call("POST", "/api/submit", self.signed(answers=answers))[0], 400)
        self.assertEqual(self.state()["state"], "open")
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={}))[0], 200)

    def test_answers_are_safe_even_if_the_page_file_cannot_be_written_just_then(self) -> None:
        real_write = formats.write
        refusals = []

        def disk_refuses_the_page_file_once(path: Any, kind: Any, data: dict) -> None:
            if kind == "page" and not refusals:
                refusals.append(path)
                raise PermissionError("the pages folder is locked")
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=disk_refuses_the_page_file_once):
            self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 1}))[0], 200)
            self.assertEqual(formats.read(self.answers, "answers")["answers"], {"a": 1})
            self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 2}))[0], 409)
            self.page.tick()
        self.assertEqual(len(refusals), 1)
        self.assertEqual(self.page_file()["state"], "sent")

    def test_answers_that_are_already_there_are_never_written_over(self) -> None:
        self.answers.write_text("someone else's", encoding="utf-8")
        status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.assertEqual((status, body["state"]), (409, "open"))
        self.assertIn("already there", body["error"])
        self.assertEqual(self.answers.read_text(encoding="utf-8"), "someone else's")
        self.assertEqual(self.page_file()["state"], "open")
        self.assertEqual(self.call("POST", "/api/draft", self.signed(draft={"a": 1}))[0], 200)

    def test_two_servers_with_the_same_answers_file_keep_the_first_ones(self) -> None:
        second = self.open_page()
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"who": "first"}))[0], 200)
        status, body, _ = self.call("POST", "/api/submit", {"code": second.code, "answers": {"who": "second"}}, page=second)
        self.assertEqual((status, body["state"]), (409, "open"))
        self.assertEqual(formats.read(self.answers, "answers")["answers"], {"who": "first"})

    def test_text_that_cannot_be_stored_is_refused_and_the_page_stays_open(self) -> None:
        half_a_character = '{"code": %s, "%s": {"note": "\\ud83d"}}'
        json_type = {"Content-Type": "application/json"}
        for what, field in (("draft", "draft"), ("submit", "answers")):
            with self.subTest(what=what):
                raw = (half_a_character % (json.dumps(self.page.code), field)).encode("ascii")
                self.assertEqual(self.call("POST", f"/api/{what}", raw=raw, headers=json_type)[0], 400)
        self.assertEqual((self.state()["state"], self.state()["revision"]), ("open", 0))
        self.assertFalse(self.answers.exists())

    def test_no_draft_is_taken_after_the_submission(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"who": "first"}))
        status, body, _ = self.call("POST", "/api/draft", self.signed(draft={"late": True}))
        self.assertEqual((status, body["state"], body["answers"]), (409, "sent", {"who": "first"}))


class Closing(Case):
    def test_past_its_time_the_page_is_expired_and_takes_nothing(self) -> None:
        self.clock.now += self.lifetime_s
        self.assertEqual(self.state()["state"], "expired")
        self.assertNotIn("code", self.state())
        self.assertEqual(self.page_file()["state"], "expired")
        status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.assertEqual((status, body["state"]), (409, "expired"))
        self.assertFalse(self.answers.exists())

    def test_one_second_before_its_time_the_page_still_takes_answers(self) -> None:
        self.clock.now += self.lifetime_s - 1
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 1}))[0], 200)

    def test_the_time_passes_even_if_nobody_asks(self) -> None:
        self.clock.now += self.lifetime_s
        self.page.tick()
        self.assertEqual(self.page_file()["state"], "expired")

    def test_a_page_nobody_visits_expires_by_itself(self) -> None:
        self.clock.now += self.lifetime_s
        for _ in range(100):
            if self.page_file()["state"] != "open":
                break
            threading.Event().wait(0.05)
        self.assertEqual(self.page_file()["state"], "expired")

    def test_a_dropped_connection_prints_nothing(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as printed:
            try:
                raise ConnectionResetError("the client went away")
            except ConnectionResetError:
                self.page._servers[0].handle_error(None, ("127.0.0.1", 1))
        self.assertEqual(printed.getvalue(), "")

    def test_a_cancelled_page_takes_nothing(self) -> None:
        self.assertEqual(self.call("POST", "/api/cancel", {"code": "nope"})[0], 403)
        self.assertEqual(self.page_file()["state"], "open")
        self.assertEqual(self.call("POST", "/api/cancel", self.signed())[0], 200)
        self.assertEqual(self.page_file()["state"], "cancelled")
        status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.assertEqual((status, body["state"]), (409, "cancelled"))
        self.assertEqual(self.call("POST", "/api/cancel", self.signed())[0], 409)

    def test_once_closed_the_page_file_is_never_written_again(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        before = self.page.page_file.read_bytes()
        self.page.linger_s = self.lifetime_s * 10
        self.clock.now += self.lifetime_s * 2
        self.page.tick()
        self.assertEqual(self.state()["state"], "sent")
        self.call("POST", "/api/cancel", self.signed())
        self.assertEqual(self.page.page_file.read_bytes(), before)

    def test_the_server_does_not_end_before_its_page_file_says_how_it_closed(self) -> None:
        self.page.linger_s = 0
        thread = self.threads[self.page.id]
        refuse = threading.Event()
        refuse.set()
        real_write = formats.write

        def disk_refuses(path: Any, kind: Any, data: dict) -> None:
            if kind == "page" and refuse.is_set():
                raise PermissionError("the pages folder is locked")
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=disk_refuses):
            self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 1}))[0], 200)
            thread.join(1)
            self.assertTrue(thread.is_alive(), "the file still says open: the server goes on trying")
            refuse.clear()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.page_file()["state"], "sent")
        self.assertTrue(self.page.recorded)

    def test_the_server_gives_up_on_its_page_file_after_a_while_and_says_so(self) -> None:
        self.page.linger_s = 0
        thread = self.threads[self.page.id]
        real_write = formats.write

        def disk_refuses(path: Any, kind: Any, data: dict) -> None:
            if kind == "page":
                raise PermissionError("the pages folder is locked")
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=disk_refuses):
            self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 1}))[0], 200)
            self.clock.now += pageserver.RECORD_WITHIN_S + 1
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.page.recorded)

    def test_the_server_does_not_end_under_an_answer_still_being_sent(self) -> None:
        self.page.linger_s = 0
        thread = self.threads[self.page.id]
        with self.page.answering():
            self.assertEqual(self.page.change("cancel", self.signed())[0], 200)
            thread.join(1)
            self.assertTrue(thread.is_alive(), "an answer is under way: the server waits for it")
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_the_server_stays_for_a_while_after_closing_and_then_ends(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.clock.now += self.linger_s - 1
        self.assertEqual(self.state()["state"], "sent")
        thread = self.threads[self.page.id]
        self.assertTrue(thread.is_alive())
        self.clock.now += 2
        thread.join(5)
        self.assertFalse(thread.is_alive())
        with self.assertRaises(OSError):
            self.call("GET", "/api/state")


class Command(unittest.TestCase):
    def test_the_command_serves_a_page_and_ends_once_it_is_sent(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "page").mkdir()
        (root / "page" / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(root / "page"), "--title", "Sword swing"]
        command += ["--kind", "verdict", "--project", str(root), "--answers", str(root / "answers.json")]
        command += ["--home", str(root / "home"), "--linger-s", "0"]
        plugin = Path(__file__).resolve().parent.parent / "plugin"
        process = subprocess.Popen(command, cwd=plugin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (process.kill() if process.poll() is None else None, process.communicate()))
        opened = json.loads(process.stdout.readline())  # type: ignore[union-attr]
        self.assertEqual(formats.read(opened["page_file"], "page")["url"], opened["url"])
        port = int(opened["url"].rsplit(":", 1)[1].strip("/"))

        def call(method: str, path: str, body: "dict | None" = None) -> "tuple[int, dict]":
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            data = None if body is None else json.dumps(body).encode()
            connection.request(method, path, body=data, headers={"Content-Type": "application/json"} if body else {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())

        code = call("GET", "/api/state")[1]["code"]
        self.assertEqual(call("POST", "/api/submit", {"code": code, "answers": {"swing": "approved"}})[0], 200)
        self.assertEqual(process.wait(15), 0)
        self.assertEqual(formats.read(root / "answers.json", "answers")["answers"], {"swing": "approved"})
        self.assertEqual(formats.read(opened["page_file"], "page")["state"], "sent")

    def test_a_stuck_connection_does_not_keep_the_command_alive(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "page").mkdir()
        (root / "page" / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(root / "page"), "--title", "t"]
        command += ["--kind", "verdict", "--project", str(root), "--answers", str(root / "answers.json")]
        command += ["--home", str(root / "home"), "--linger-s", "0"]
        plugin = Path(__file__).resolve().parent.parent / "plugin"
        process = subprocess.Popen(command, cwd=plugin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (process.kill() if process.poll() is None else None, process.communicate()))
        opened = json.loads(process.stdout.readline())  # type: ignore[union-attr]
        port = int(opened["url"].rsplit(":", 1)[1].strip("/"))
        stuck = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(stuck.close)
        stuck.sendall(b"POST /api/submit HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{")

        def call(method: str, path: str, body: "dict | None" = None) -> "tuple[int, dict]":
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            data = None if body is None else json.dumps(body).encode()
            connection.request(method, path, body=data, headers={"Content-Type": "application/json"} if body else {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())

        code = call("GET", "/api/state")[1]["code"]
        self.assertEqual(call("POST", "/api/cancel", {"code": code})[0], 200)
        self.assertEqual(process.wait(15), 0)

    def test_the_command_fails_if_the_page_file_never_gets_the_end(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        arguments = ["--page-dir", str(root), "--title", "t", "--kind", "verdict", "--project", str(root)]
        arguments += ["--answers", str(root / "answers.json"), "--home", str(root / "home"), "--lifetime-s", "0", "--linger-s", "0"]
        real_write = formats.write
        written = []

        def only_the_first_write_works(path: Any, kind: Any, data: dict) -> None:
            if written:
                raise PermissionError("the pages folder is locked")
            written.append(path)
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=only_the_first_write_works), mock.patch.object(pageserver, "RECORD_WITHIN_S", 0):
            with contextlib.redirect_stderr(io.StringIO()) as printed, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pageserver.main(arguments), 1)
        self.assertIn("expired", printed.getvalue())
        self.assertIn(str(written[0]), printed.getvalue())

    def test_the_command_refuses_times_that_would_never_end(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        (root / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        plugin = Path(__file__).resolve().parent.parent / "plugin"
        for option, value in (("--linger-s", "nan"), ("--lifetime-s", "inf"), ("--linger-s", "-1"), ("--lifetime-s", "soon")):
            with self.subTest(option=option, value=value):
                command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(root), "--title", "t", "--kind", "verdict"]
                command += ["--project", str(root), "--answers", str(root / "answers.json"), "--home", str(root / "home"), option, value]
                done = subprocess.run(command, cwd=plugin, capture_output=True, text=True, timeout=30)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertFalse((root / "home").exists())

    def test_the_command_says_why_a_page_cannot_open(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(root), "--title", "t", "--kind", "verdict"]
        command += ["--project", str(root), "--answers", str(root / "answers.json"), "--home", str(root / "home")]
        plugin = Path(__file__).resolve().parent.parent / "plugin"
        done = subprocess.run(command, cwd=plugin, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("index.html", done.stderr)
        self.assertFalse((root / "home").exists())


if __name__ == "__main__":
    unittest.main()
