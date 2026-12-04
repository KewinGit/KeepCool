"""The local server behind a page: its files, the host check, the draft, one final submission, the page file."""

import contextlib
import errno
import gc
import http.client
import io
import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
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


@contextlib.contextmanager
def unclosed_sockets() -> Any:
    """The ResourceWarnings about sockets left open that arise inside the block, as a list filled when it ends."""
    seen: list = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield seen
        gc.collect()
    seen.extend(str(warning.message) for warning in caught if issubclass(warning.category, ResourceWarning))


#: The policies the page and the other files are served with, spelled out so that a change shows up here.
PAGE_POLICY = "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
FILE_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"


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

    def make_page(self, **options: object) -> PageServer:
        """A page that is not started yet."""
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
        return PageServer(**settings)

    def open_page(self, **options: object) -> PageServer:
        page = self.make_page(**options)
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

    def test_every_way_a_machine_says_it_has_no_ipv6_gives_the_page_on_ipv4_alone(self) -> None:
        for code in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
            with self.subTest(errno=errno.errorcode[code]):
                with mock.patch.object(pageserver, "_Server6", side_effect=OSError(code, "no IPv6 here")):
                    page = self.open_page(answers=self.root / "round" / f"answers-{code}.json")
                self.assertEqual(len(page._servers), 1)
                self.assertEqual(self.call("GET", "/api/state", page=page)[1]["page"], page.id)

    def test_sockets_are_closed_when_no_port_is_free_on_both_addresses(self) -> None:
        created: list = []
        real_init = pageserver._Server.__init__

        def spying(server: Any, *arguments: Any, **keywords: Any) -> None:
            real_init(server, *arguments, **keywords)
            created.append(server)

        page = self.make_page(answers=self.root / "round" / "answers-2.json")
        taken = OSError(errno.EADDRINUSE, "::1 is taken")
        with mock.patch.object(pageserver._Server, "__init__", spying), mock.patch.object(pageserver, "_Server6", side_effect=taken):
            with self.assertRaises(OSError):
                page.start()
        self.assertEqual(len(created), pageserver.PORT_TRIES)
        self.assertEqual([server.socket.fileno() for server in created], [-1] * len(created))
        with unclosed_sockets() as seen:
            with mock.patch.object(pageserver, "_Server6", side_effect=taken):
                with self.assertRaises(OSError):
                    self.make_page(answers=self.root / "round" / "answers-3.json").start()
        self.assertEqual(seen, [])

    def test_sockets_are_closed_when_the_page_file_cannot_be_written(self) -> None:
        page = self.make_page(answers=self.root / "round" / "answers-2.json")
        with mock.patch.object(formats, "write", side_effect=PermissionError("the pages folder is locked")):
            with self.assertRaises(PermissionError):
                page.start()
        self.assertEqual([server.socket.fileno() for server in page._servers], [-1] * len(page._servers))
        self.assertEqual([end.fileno() for end in page._bell], [-1, -1])

    def test_sockets_are_closed_when_the_pair_for_stopping_cannot_be_made(self) -> None:
        page = self.make_page(answers=self.root / "round" / "answers-2.json")
        with mock.patch.object(socket, "socketpair", side_effect=OSError(errno.EMFILE, "too many open files")):
            with self.assertRaises(OSError):
                page.start()
        self.assertTrue(page._servers)
        self.assertEqual([server.socket.fileno() for server in page._servers], [-1] * len(page._servers))
        self.assertFalse(page.page_file.exists())

    def test_sockets_are_closed_when_serving_ends(self) -> None:
        page = self.open_page(answers=self.root / "round" / "answers-2.json")
        page.stop()
        self.threads[page.id].join(5)
        self.assertFalse(self.threads[page.id].is_alive())
        self.assertEqual([server.socket.fileno() for server in page._servers], [-1] * len(page._servers))
        self.assertEqual([end.fileno() for end in page._bell], [-1, -1])
        with self.assertRaises(OSError):
            self.call("GET", "/api/state", page=page)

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
                self.assertIn("default-src", policy)
                self.assertNotIn("http:", policy)
                self.assertNotIn("https:", policy)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
                self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                self.assertEqual(response.getheader("X-Frame-Options"), "SAMEORIGIN")
                self.assertEqual(response.getheader("Cross-Origin-Resource-Policy"), "same-origin")

    def test_the_page_has_its_policy_and_every_other_file_a_strict_one(self) -> None:
        (self.page_dir / "picture.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', encoding="utf-8")
        (self.page_dir / "data.json").write_text("{}", encoding="utf-8")
        (self.page_dir / "style.css").write_text("body {}", encoding="utf-8")
        (self.page_dir / "sound.wav").write_bytes(b"RIFF")
        for path in ("/", "/index.html"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[2].getheader("Content-Security-Policy"), PAGE_POLICY)
        for path in ("/picture.svg", "/data.json", "/style.css", "/sound.wav", "/app.js", "/art/one.png", "/api/state", "/missing"):
            with self.subTest(path=path):
                response = self.call("GET", path)[2]
                self.assertEqual(response.getheader("Content-Security-Policy"), FILE_POLICY)
        status, body, response = self.call("GET", "/picture.svg")  # still served as itself, for the page to use as an image
        self.assertEqual((status, response.getheader("Content-Type")), (200, "image/svg+xml"))
        self.assertIn(b"<svg", body)

    def test_a_name_with_a_colon_is_not_found(self) -> None:
        for path in ("/C:app.js", "/c:app.js", "/%43:app.js", "/art/C:one.png", "/app.js:stream", "/app.js::$DATA", "/C:/app.js", "/:app.js"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 404)
        self.assertEqual(self.call("GET", "/app.js")[0], 200)
        try:
            (self.page_dir / "odd:name.js").write_text("1", encoding="utf-8")
        except OSError:  # a system that does not allow a colon in a name has no such file to hide
            return
        self.assertEqual(self.call("GET", "/odd:name.js")[0], 404)
        self.assertEqual(self.call("GET", "/odd%3aname.js")[0], 404)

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
        for host in ("example.com", "127.0.0.1.example.com", "localhost.example.com:8000", "attacker@127.0.0.1", "[::1]", "", "localhost/x", "127.0.0.1/", "127.0.0.1:80/a", "localhost?x", "localhost#x"):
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


class OpenedAgain(Case):
    def test_a_page_opened_again_starts_from_the_draft_it_is_given(self) -> None:
        page = self.open_page(draft={"red-potion-1": "like"}, answers=self.root / "round" / "answers-2.json")
        seen = self.call("GET", "/api/state", page=page)[1]
        self.assertEqual((seen["draft"], seen["revision"], bool(seen["saved"])), ({"red-potion-1": "like"}, 1, True))
        self.assertEqual(self.call("POST", "/api/draft", {"code": page.code, "draft": {"red-potion-1": "reject"}}, page=page)[1]["revision"], 2)


    def test_the_draft_it_is_given_is_on_disk_before_anything_changes(self) -> None:
        page = self.open_page(draft={"red-potion-1": "like"}, answers=self.root / "round" / "answers-2.json")
        on_disk = formats.read(self.home / "drafts" / f"{page.id}.json", "draft")
        self.assertEqual((on_disk["page"], on_disk["revision"], on_disk["draft"]), (page.id, 1, {"red-potion-1": "like"}))
        self.assertEqual(on_disk["saved"], page.view()["saved"])

    def test_a_page_that_cannot_open_leaves_no_draft(self) -> None:
        page = self.make_page(draft={"red-potion-1": "like"}, answers=self.root / "round" / "answers-2.json")
        with mock.patch.object(page, "_page_document", side_effect=OSError("no")), self.assertRaises(OSError):
            page.start()
        self.assertEqual([path for path in (self.home / "drafts").glob("*")], [])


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


class Sending(Case):
    """Answers are given under limits that fit a slow browser and a connection that has died."""

    size = 40 * 1024 * 1024  # more than the buffers on the way hold, so that the sending really waits for the reader

    def fetch(self, path: str, *, pause: float, piece: int, first_pause: float = 0.0) -> "tuple[bytes, bytes]":
        """What a client that reads slowly gets: the head and the body, as far as they came."""
        received = bytearray()
        with socket.create_connection(("127.0.0.1", self.page.port), timeout=20) as client:
            client.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            time.sleep(first_pause)
            try:
                while True:
                    data = client.recv(piece)
                    if not data:
                        break
                    received += data
                    time.sleep(pause)
            except OSError:  # cut by the server
                pass
        head, _, body = bytes(received).partition(b"\r\n\r\n")
        return head, body

    def test_a_slow_download_goes_on_while_the_reader_keeps_reading(self) -> None:
        (self.page_dir / "big.wav").write_bytes(b"\0" * self.size)
        # Neither limit lasts as long as the download: only the silence between two pieces and the time to make the answer count.
        with mock.patch.object(pageserver, "SILENT_S", 0.4), mock.patch.object(pageserver, "REQUEST_S", 0.6):
            head, body = self.fetch("/big.wav", pause=0.05, piece=1024 * 1024)
        self.assertIn(b" 200 ", head.split(b"\r\n")[0])
        self.assertEqual(len(body), self.size)

    def test_a_download_that_nobody_reads_is_cut_after_the_silence_limit(self) -> None:
        (self.page_dir / "big.wav").write_bytes(b"\0" * self.size)
        with mock.patch.object(pageserver, "SILENT_S", 0.4):
            _, body = self.fetch("/big.wav", pause=0, piece=1024 * 1024, first_pause=1.2)
        self.assertLess(len(body), self.size)
        for _ in range(100):
            if self.page.connections() == 0:
                break
            time.sleep(0.05)
        self.assertEqual(self.page.connections(), 0)

    def test_the_time_for_the_request_is_over_for_a_connection_that_says_nothing(self) -> None:
        # Not the silence limit, which is long: the time of the whole request, which a silent connection must not outlast.
        with mock.patch.object(pageserver, "REQUEST_S", 0.5):
            started = time.monotonic()
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=5) as silent:
                self.assertEqual(silent.recv(1), b"")
            self.assertLess(time.monotonic() - started, 3)

    def test_the_time_for_the_request_is_over_for_a_request_that_stops_half_way(self) -> None:
        with mock.patch.object(pageserver, "REQUEST_S", 0.5):
            started = time.monotonic()
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=5) as half:
                half.sendall(b"POST /api/draft HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
                self.assertEqual(half.recv(1), b"")
            self.assertLess(time.monotonic() - started, 3)


class Limits(Case):
    def test_the_limits_have_the_names_and_the_order_of_magnitude_the_page_needs(self) -> None:
        self.assertEqual(pageserver.MAX_BODY, 1024 * 1024)
        self.assertEqual(pageserver.DISCARD_UP_TO, 16 * 1024 * 1024)
        self.assertTrue(5 <= pageserver.SILENT_S <= 120, pageserver.SILENT_S)
        self.assertTrue(60 <= pageserver.REQUEST_S <= 600, pageserver.REQUEST_S)
        self.assertEqual(pageserver.SEND_S, 900)
        self.assertTrue(16 <= pageserver.MAX_CONNECTIONS <= 256, pageserver.MAX_CONNECTIONS)
        self.assertTrue(1 <= pageserver.LAST_ANSWERS_S <= 30, pageserver.LAST_ANSWERS_S)
        self.assertTrue(60 <= pageserver.RECORD_WITHIN_S <= 3600, pageserver.RECORD_WITHIN_S)
        self.assertTrue(5 <= pageserver.PORT_TRIES <= 100, pageserver.PORT_TRIES)
        self.assertEqual(pageserver.RETRY_PAGE_FILE_S, 2)
        self.assertTrue(pageserver.SILENT_S < pageserver.REQUEST_S < pageserver.SEND_S)
        self.assertTrue(all(server.request_queue_size >= 64 for server in self.page._servers))

    def sized(self, size: int) -> bytes:
        """A draft as JSON that is exactly this many bytes long."""
        empty = json.dumps({"code": self.page.code, "draft": {"filler": ""}}).encode()
        body = json.dumps({"code": self.page.code, "draft": {"filler": "x" * (size - len(empty))}}).encode()
        self.assertEqual(len(body), size)
        return body

    def test_a_body_of_exactly_the_largest_size_is_taken_and_one_byte_more_is_not(self) -> None:
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(self.call("POST", "/api/draft", raw=self.sized(pageserver.MAX_BODY), headers=json_type)[0], 200)
        status, body, _ = self.call("POST", "/api/draft", raw=self.sized(pageserver.MAX_BODY + 1), headers=json_type)
        self.assertEqual(status, 413)
        self.assertEqual(self.state()["revision"], 1)

    def test_a_body_too_large_is_thrown_away_only_up_to_the_cap(self) -> None:
        with mock.patch.object(pageserver, "MAX_BODY", 1024), mock.patch.object(pageserver, "DISCARD_UP_TO", 64 * 1024):
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=0.7) as client:
                client.sendall(b"POST /api/draft HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 10485760\r\n\r\n")
                client.sendall(b"x" * (64 * 1024))  # all the server will read; the rest never comes
                answer = client.recv(100)  # the answer comes at once, and not after a wait for the rest
        self.assertIn(b" 413 ", answer.split(b"\r\n")[0])

    @unittest.skipUnless(has_ipv6(), "no IPv6 on this machine")
    def test_the_two_addresses_share_the_limit_on_connections(self) -> None:
        def connect(address: str) -> socket.socket:
            connection = socket.create_connection((address, self.page.port), timeout=5)
            connection.sendall(b"GET /api/state HTTP/1.1\r\n")  # begun, never finished
            return connection

        with mock.patch.object(pageserver, "MAX_CONNECTIONS", 3):
            held = [connect("127.0.0.1"), connect("::1"), connect("127.0.0.1")]
            for connection in held:
                self.addCleanup(connection.close)
            for _ in range(100):
                if self.page.connections() == 3:
                    break
                time.sleep(0.02)
            self.assertEqual(self.page.connections(), 3)
            for address in ("127.0.0.1", "::1"):
                with self.subTest(address=address):
                    connection = http.client.HTTPConnection(address, self.page.port, timeout=5)
                    self.addCleanup(connection.close)
                    with self.assertRaises((OSError, http.client.HTTPException)):
                        connection.request("GET", "/api/state")
                        connection.getresponse()


class Housekeeping(Case):
    def test_the_accept_loop_never_waits_for_the_lock_of_the_page(self) -> None:
        with self.page._lock:  # as a disk that refuses a write holds it, for a second
            time.sleep(0.6)  # the loop goes round more than once meanwhile
            connection = http.client.HTTPConnection("127.0.0.1", self.page.port, timeout=2)
            self.addCleanup(connection.close)
            connection.request("GET", "/app.js")
            self.assertEqual(connection.getresponse().status, 200)

    def test_the_housekeeping_is_a_thread_of_its_own_that_serve_ends(self) -> None:
        names = lambda: [thread.name for thread in threading.enumerate() if "housekeeping" in thread.name]  # noqa: E731
        self.assertEqual(len(names()), 1)
        self.page.stop()
        self.threads[self.page.id].join(5)
        self.assertEqual(names(), [])

    def test_the_page_file_is_tried_again_in_the_background_but_not_at_every_beat(self) -> None:
        attempts: list = []

        def disk_refuses(path: Any, kind: Any, data: dict) -> None:
            attempts.append(time.monotonic())
            raise PermissionError("the pages folder is locked")

        with mock.patch.object(formats, "write", side_effect=disk_refuses):
            self.assertEqual(self.call("POST", "/api/cancel", self.signed())[0], 200)
            time.sleep(1.3)
            self.assertLessEqual(len(attempts), 2)  # the one that closed the page, and perhaps one more
            self.page.tick()  # asked for directly, it tries at once
            self.assertGreaterEqual(len(attempts), 2)

    def test_the_background_try_does_not_hold_the_lock_while_the_disk_is_slow(self) -> None:
        real_write = formats.write
        slow = threading.Event()
        release = threading.Event()
        calls: list = []

        def disk(path: Any, kind: Any, data: dict) -> None:
            if kind != "page":
                return real_write(path, kind, data)
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("the pages folder is locked")
            slow.set()
            release.wait(10)
            real_write(path, kind, data)

        self.addCleanup(release.set)
        with mock.patch.object(pageserver, "RETRY_PAGE_FILE_S", 0.2), mock.patch.object(formats, "write", side_effect=disk):
            self.assertEqual(self.call("POST", "/api/cancel", self.signed())[0], 200)
            self.assertTrue(slow.wait(5), "the page file was not tried again")
            seen: list = []
            asker = threading.Thread(target=lambda: seen.append(self.page.view()))
            asker.start()
            asker.join(2)
            self.assertFalse(asker.is_alive(), "view() waits for a write that holds the lock")
            release.set()
        self.assertEqual(seen[0]["state"], "cancelled")

    def test_the_page_file_is_never_written_again_once_it_has_been_written_after_closing(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        written = self.page_file()
        collected = {key: value for key, value in written.items() if key not in ("format", "version")}
        collected["state"] = "collected"  # what whoever collects the answers does
        formats.write(self.page.page_file, "page", collected)
        before = self.page.page_file.read_bytes()
        self.clock.now += self.lifetime_s * 2
        for _ in range(3):
            self.page.tick()
            time.sleep(0.3)  # and the thread of its own goes round meanwhile
        self.assertEqual(self.page.page_file.read_bytes(), before)
        self.assertEqual(self.page_file()["state"], "collected")

    def test_the_time_is_checked_by_every_change_and_every_look_without_the_help_of_tick(self) -> None:
        for what in ("view", "change"):
            with self.subTest(what=what):
                page = self.make_page(answers=self.root / "round" / f"answers-{what}.json")
                page.start()  # never served, so nothing ticks
                self.addCleanup(page.stop)
                self.clock.now += self.lifetime_s
                if what == "view":
                    self.assertEqual(page.view()["state"], "expired")
                else:
                    status, body = page.change("submit", {"code": page.code, "answers": {"a": 1}})
                    self.assertEqual((status, body["state"]), (409, "expired"))
                self.assertFalse(page.answers_file.exists())
                self.assertEqual(formats.read(page.page_file, "page")["state"], "expired")
                self.clock.now -= self.lifetime_s


class Stopping(Case):
    def test_a_server_that_is_stopped_closes_its_open_page_as_cancelled(self) -> None:
        self.call("POST", "/api/draft", self.signed(draft={"a": 1}))
        self.page.stop()
        self.threads[self.page.id].join(5)
        self.assertFalse(self.threads[self.page.id].is_alive())
        self.assertEqual(self.page_file()["state"], "cancelled")
        self.assertEqual(self.page.state, "cancelled")
        self.assertFalse(self.answers.exists())

    def test_a_server_that_ends_by_an_error_closes_its_open_page_as_cancelled(self) -> None:
        page = self.make_page(answers=self.root / "round" / "answers-2.json")
        page.start()
        with mock.patch.object(selectors.DefaultSelector, "select", side_effect=RuntimeError("the selector broke")):
            with self.assertRaises(RuntimeError):
                page.serve()
        self.assertEqual(formats.read(page.page_file, "page")["state"], "cancelled")
        self.assertEqual([server.socket.fileno() for server in page._servers], [-1] * len(page._servers))

    def test_a_page_already_closed_is_not_closed_again_when_the_server_stops(self) -> None:
        self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.page.stop()
        self.threads[self.page.id].join(5)
        self.assertEqual(self.page_file()["state"], "sent")

    def test_a_request_half_sent_when_the_server_stops_cannot_submit_afterwards(self) -> None:
        body = json.dumps(self.signed(answers={"who": "late"})).encode()
        half = len(body) // 2
        with mock.patch.object(pageserver, "LAST_ANSWERS_S", 0.3):
            with socket.create_connection(("127.0.0.1", self.page.port), timeout=5) as client:
                client.sendall(b"POST /api/submit HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n")
                client.sendall(f"Content-Length: {len(body)}\r\n\r\n".encode() + body[:half])
                for _ in range(100):
                    if self.page.connections() == 1:
                        break
                    time.sleep(0.02)
                self.page.stop()
                self.threads[self.page.id].join(5)
                self.assertFalse(self.threads[self.page.id].is_alive())
                try:
                    client.sendall(body[half:])
                    answer = b""
                    while True:
                        data = client.recv(4096)
                        if not data:
                            break
                        answer += data
                except OSError:
                    answer = b""
        self.assertNotIn(b" 200 ", answer.split(b"\r\n")[0])
        self.assertFalse(self.answers.exists())
        self.assertEqual(self.page_file()["state"], "cancelled")

    def test_stopping_before_serving_makes_serve_return_at_once(self) -> None:
        with unclosed_sockets() as seen:
            page = self.make_page(answers=self.root / "round" / "answers-2.json")
            page.start()
            page.stop()
            started = time.monotonic()
            page.serve()
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(formats.read(page.page_file, "page")["state"], "cancelled")
            self.assertEqual([server.socket.fileno() for server in page._servers], [-1] * len(page._servers))
            del page
        self.assertEqual(seen, [])

    def test_the_file_of_a_cancelled_page_is_tried_for_a_moment(self) -> None:
        real_write = formats.write
        refusals: list = []

        def disk_refuses_twice(path: Any, kind: Any, data: dict) -> None:
            if kind == "page" and len(refusals) < 2:
                refusals.append(1)
                raise PermissionError("the pages folder is locked")
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=disk_refuses_twice):
            self.page.stop()
            self.threads[self.page.id].join(10)
        self.assertEqual(len(refusals), 2)
        self.assertEqual(self.page_file()["state"], "cancelled")
        self.assertTrue(self.page.recorded)

    def test_a_file_of_a_cancelled_page_that_cannot_be_written_is_said_not_to_be(self) -> None:
        real_write = formats.write

        def disk_refuses(path: Any, kind: Any, data: dict) -> None:
            if kind == "page":
                raise PermissionError("the pages folder is locked")
            real_write(path, kind, data)

        with mock.patch.object(pageserver, "CANCEL_WRITE_S", 0.3), mock.patch.object(formats, "write", side_effect=disk_refuses):
            self.page.stop()
            self.threads[self.page.id].join(10)
        self.assertFalse(self.threads[self.page.id].is_alive())
        self.assertFalse(self.page.recorded)
        self.assertEqual(self.page_file()["state"], "open")


class DiskTrouble(Case):
    """A disk that refuses a write is a 500 that tells nothing, and the page stays open and able to take the next try."""

    refusal = OSError(errno.ENOSPC, "No space left on device: the secret folder", "the secret folder")

    def assert_says_nothing(self, status: int, body: Any) -> None:
        text = json.dumps(body)
        self.assertEqual(status, 500)
        self.assertEqual(set(body), {"error"})
        for inside in (self.page.code, "secret", "space", "Errno", "OSError", str(self.home), str(self.answers), "Traceback"):
            self.assertNotIn(inside, text)

    def test_a_draft_that_cannot_be_written_is_a_500_and_the_page_stays_open(self) -> None:
        real_write = formats.write

        def refuse_drafts(path: Any, kind: Any, data: dict) -> None:
            if kind == "draft":
                raise self.refusal
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=refuse_drafts):
            status, body, _ = self.call("POST", "/api/draft", self.signed(draft={"a": 1}))
        self.assert_says_nothing(status, body)
        seen = self.state()
        self.assertEqual((seen["state"], seen["revision"], seen["draft"]), ("open", 0, None))
        self.assertEqual(self.call("POST", "/api/draft", self.signed(draft={"a": 2}))[1]["revision"], 1)
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 3}))[0], 200)

    def test_answers_that_cannot_be_written_are_a_500_and_the_page_stays_open(self) -> None:
        with mock.patch.object(formats, "create", side_effect=self.refusal):
            status, body, _ = self.call("POST", "/api/submit", self.signed(answers={"a": 1}))
        self.assert_says_nothing(status, body)
        self.assertEqual(self.state()["state"], "open")
        self.assertEqual(self.page_file()["state"], "open")
        self.assertFalse(self.answers.exists())
        self.assertEqual(self.call("POST", "/api/submit", self.signed(answers={"a": 2}))[0], 200)
        self.assertEqual(formats.read(self.answers, "answers")["answers"], {"a": 2})

    def test_a_parent_of_the_answers_that_is_a_file_is_a_500_and_not_answers_that_are_there(self) -> None:
        page = self.open_page(answers=self.root / "round" / "file" / "answers.json")
        (self.root / "round" / "file").write_text("not a folder", encoding="utf-8")
        status, body, _ = self.call("POST", "/api/submit", {"code": page.code, "answers": {"a": 1}}, page=page)
        self.assertEqual(status, 500)
        self.assertNotIn("already there", json.dumps(body))
        self.assertEqual(self.call("GET", "/api/state", page=page)[1]["state"], "open")

    def test_a_draft_that_is_there_already_is_not_mistaken_for_answers_that_are(self) -> None:
        real_write = formats.write

        def draft_in_the_way(path: Any, kind: Any, data: dict) -> None:
            if kind == "draft":
                raise formats.AlreadyThere(errno.EEXIST, "in the way", str(path))
            real_write(path, kind, data)

        with mock.patch.object(formats, "write", side_effect=draft_in_the_way):
            self.assertEqual(self.call("POST", "/api/draft", self.signed(draft={"a": 1}))[0], 500)


class SendingMore(Case):
    """A page whose sending does something more: that step and the answers file are made both or neither."""

    def open_failing(self, *errors: "BaseException | None") -> PageServer:
        """A page whose extra step raises these errors, one for each time it is sent."""
        left = list(errors)
        self.written: list = []

        class More(PageServer):
            def once_written(self, answers: dict) -> None:
                test.written.append(formats.read(self.answers_file, "answers")["answers"])
                error = left.pop(0)
                if error is not None:
                    raise error

        test = self
        with mock.patch.dict(globals(), {"PageServer": More}):
            return self.open_page(answers=self.root / "round" / "answers-3.json")

    def send(self, page: PageServer) -> "tuple[int, Any]":
        return self.call("POST", "/api/submit", {"code": page.code, "answers": {"a": 1}}, page=page)[:2]

    def test_it_comes_after_the_answers_are_on_disk(self) -> None:
        page = self.open_failing(None)
        self.assertEqual(self.send(page)[0], 200)
        self.assertEqual((self.written, page.state), ([{"a": 1}], "sent"))

    def test_if_it_fails_the_answers_are_taken_back_and_the_page_can_be_sent_again(self) -> None:
        page = self.open_failing(PermissionError("locked"), formats.FormatError("damaged"), RuntimeError("boom"), None)
        for status in (500, 400, 500):
            self.assertEqual(self.send(page)[0], status)
            self.assertEqual((page.answers_file.exists(), page.state), (False, "open"))
        self.assertEqual(self.send(page)[0], 200)
        self.assertTrue(page.answers_file.exists())

    def test_it_is_not_called_if_the_answers_cannot_be_written(self) -> None:
        page = self.open_failing()
        page.answers_file.write_text("{}", encoding="utf-8")
        self.assertEqual(self.send(page)[0], 409)
        self.assertEqual(self.written, [])
        self.assertEqual(page.answers_file.read_text(encoding="utf-8"), "{}", "answers that were there are never taken back")

    def test_a_disk_that_times_out_is_not_a_browser_that_is_gone(self) -> None:
        page = self.open_failing(TimeoutError("the disk"), ConnectionResetError("the network folder"))
        for _ in range(2):
            status, body = self.send(page)
            self.assertEqual((status, page.state), (500, "open"))
            self.assertIn("Nothing was changed", body["error"])


class Strange(Case):
    """What a browser would never send, and a program might."""

    json_type = {"Content-Type": "application/json"}

    def test_a_code_that_cannot_be_encoded_is_a_wrong_code(self) -> None:
        for what, field in (("draft", "draft"), ("submit", "answers"), ("cancel", "unused")):
            with self.subTest(what=what):
                raw = ('{"code": "%sud83d", "%s": {}}' % (chr(92), field)).encode("ascii")
                self.assertEqual(self.call("POST", f"/api/{what}", raw=raw, headers=self.json_type)[0], 403)
        self.assertEqual(self.state()["state"], "open")

    def test_data_nested_too_deeply_is_a_400_for_drafts_and_answers_alike(self) -> None:
        for depth in (sys.getrecursionlimit() + 100, 100_000):
            for what, field in (("draft", "draft"), ("submit", "answers")):
                with self.subTest(what=what, depth=depth):
                    nested = "[" * depth + "]" * depth
                    raw = ('{"code": %s, "%s": {"x": %s}}' % (json.dumps(self.page.code), field, nested)).encode("ascii")
                    status, body, _ = self.call("POST", f"/api/{what}", raw=raw, headers=self.json_type)
                    self.assertEqual(status, 400, body)
        self.assertEqual((self.state()["state"], self.state()["revision"]), ("open", 0))
        self.assertFalse(self.answers.exists())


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


class Ending(unittest.TestCase):
    """How the command ends when nobody sends the answers: by a signal, by a closed output, by a bad option."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "page").mkdir()
        (self.root / "page" / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        self.arguments = ["--page-dir", str(self.root / "page"), "--title", "t", "--kind", "verdict", "--project", str(self.root)]
        self.arguments += ["--answers", str(self.root / "answers.json"), "--home", str(self.root / "home")]

    def page_file_state(self) -> str:
        (page_file,) = (self.root / "home" / "pages").iterdir()
        return formats.read(page_file, "page")["state"]

    def deliver(self, number: int, printed: io.StringIO, delay: float = 0.0) -> threading.Thread:
        """Does what the system does on a signal, from another thread, once the command has said where the page is."""

        def run() -> None:
            for _ in range(500):
                if "\n" in printed.getvalue():
                    break
                time.sleep(0.01)
            time.sleep(delay)
            signal.getsignal(number)(number, None)

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def test_a_signal_ends_the_command_with_the_page_cancelled(self) -> None:
        names = [name for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)]
        self.assertIn("SIGTERM", names)
        for name in names:
            number = getattr(signal, name)
            with self.subTest(signal=name):
                shutil_home = self.root / "home"
                if shutil_home.exists():
                    import shutil

                    shutil.rmtree(shutil_home)
                before = signal.getsignal(number)
                printed = io.StringIO()
                self.deliver(number, printed)
                with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
                    code = pageserver.main(self.arguments)
                self.assertEqual(code, 0)
                self.assertEqual(self.page_file_state(), "cancelled")
                self.assertFalse((self.root / "answers.json").exists())
                self.assertEqual(signal.getsignal(number), before, "the handler is given back when the command ends")

    def test_a_signal_with_a_disk_that_refuses_the_page_file_fails_with_the_usual_line(self) -> None:
        real_write = formats.write
        written: list = []

        def only_the_first_write_works(path: Any, kind: Any, data: dict) -> None:
            if written:
                raise PermissionError("the pages folder is locked")
            written.append(path)
            real_write(path, kind, data)

        printed, complaint = io.StringIO(), io.StringIO()
        self.deliver(signal.SIGTERM, printed)
        with mock.patch.object(formats, "write", side_effect=only_the_first_write_works), mock.patch.object(pageserver, "CANCEL_WRITE_S", 0.3):
            with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complaint):
                self.assertEqual(pageserver.main(self.arguments), 1)
        self.assertIn("cancelled", complaint.getvalue())
        self.assertIn(str(written[0]), complaint.getvalue())

    def test_an_output_that_is_closed_before_the_first_line_ends_the_page_the_same_way(self) -> None:
        class Broken(io.StringIO):
            def write(self, text: str) -> int:
                raise BrokenPipeError(errno.EPIPE, "nobody reads this")

        closed = io.StringIO()
        closed.close()
        for output in (closed, Broken()):
            with self.subTest(output=type(output).__name__):
                shutil_home = self.root / "home"
                if shutil_home.exists():
                    import shutil

                    shutil.rmtree(shutil_home)
                started = time.monotonic()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                    code = pageserver.main(self.arguments)
                self.assertEqual(code, 0)
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(self.page_file_state(), "cancelled")

    def test_a_port_that_is_not_a_port_is_refused_with_a_message(self) -> None:
        for value in ("-1", "65536", "99999", "http", "1.5"):
            with self.subTest(port=value):
                complaint = io.StringIO()
                with contextlib.redirect_stderr(complaint), self.assertRaises(SystemExit) as stopped:
                    pageserver.main([*self.arguments, "--port", value])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn("--port", complaint.getvalue())
                self.assertIn("65535", complaint.getvalue())
        self.assertFalse((self.root / "home").exists())

    def test_the_ends_of_the_range_of_ports_are_ports(self) -> None:
        self.assertEqual((pageserver._port("0"), pageserver._port("65535")), (0, 65535))

    def test_a_real_signal_ends_the_command_with_the_page_cancelled(self) -> None:
        if os.name == "nt":
            flags, kinds = subprocess.CREATE_NEW_PROCESS_GROUP, [("SIGBREAK", signal.CTRL_BREAK_EVENT)]
        else:
            flags, kinds = 0, [(name, getattr(signal, name)) for name in ("SIGINT", "SIGTERM", "SIGHUP")]
        plugin = Path(__file__).resolve().parent.parent / "plugin"
        for name, number in kinds:
            with self.subTest(signal=name):
                home = self.root / f"home-{name}"
                arguments = [*self.arguments[:-2], "--answers", str(self.root / f"answers-{name}.json"), "--home", str(home)]
                command = [sys.executable, "-m", "keepcool.pageserver", *arguments]
                process = subprocess.Popen(command, cwd=plugin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=flags)
                self.addCleanup(lambda process=process: (process.kill() if process.poll() is None else None, process.communicate()))
                json.loads(process.stdout.readline())  # type: ignore[union-attr]
                try:
                    process.send_signal(number)
                except (OSError, ValueError) as error:
                    self.skipTest(f"this system cannot send {name} here: {error}")
                self.assertEqual(process.wait(20), 0)
                (page_file,) = (home / "pages").iterdir()
                self.assertEqual(formats.read(page_file, "page")["state"], "cancelled")


class NamesAsOnDisk(unittest.TestCase):
    """A file is served only under the names its folders list, also where the disk does not tell case apart."""

    def test_only_the_names_the_folders_list_are_the_names_of_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "art").mkdir()
            (root / "art" / "one.png").write_bytes(b"x")
            self.assertTrue(pageserver._written_as_on_disk(root, root / "art" / "one.png"))
            self.assertFalse(pageserver._written_as_on_disk(root, root / "art" / "ONE.png"))
            self.assertFalse(pageserver._written_as_on_disk(root, root / "Art" / "one.png"))

    def test_a_folder_that_cannot_be_listed_holds_no_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            with mock.patch.object(pageserver.os, "listdir", side_effect=PermissionError(13, "Permission denied")):
                self.assertFalse(pageserver._written_as_on_disk(root, root / "index.html"))


if __name__ == "__main__":
    unittest.main()
