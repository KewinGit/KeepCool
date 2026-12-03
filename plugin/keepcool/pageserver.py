"""The local server behind one KeepCool page.

One server serves one page, on this machine only, from the moment the page opens until the
person sends the answers, or the page expires or is cancelled; then it stays a little longer,
to tell a late visitor what happened, and ends.

What it guarantees:

- It listens on 127.0.0.1 and answers only requests addressed to 127.0.0.1 or localhost, on any
  port: through a tunnel the port is another one, and a page of another site that points a name
  of its own at this machine gets nothing, not even to read.
- Every address is fixed and the page uses relative ones, so the page works under any prefix.
  It serves the files of the page folder and nothing else, whole, and sends a policy that keeps
  the page from loading anything from elsewhere.
- Changing something takes the page code, which travels in the JSON body and never in a header.
- The draft kept is the last one that arrived, in memory and on disk.
- One final submission: the first wins and is written once; whoever comes later is told what
  was sent.
- The page has a file in the pages folder of the user's .keepcool folder. While the page is open
  only this server writes it, once more when the page closes, and never again after that: from
  there on it belongs to whoever collects the answers.

The addresses, all relative to wherever the page is mounted:

    GET  ./            index.html; any other path is a file of the page folder
    GET  api/state     the page as it is now: its state and, while it is open, the code and the draft
    POST api/draft     {"code": ..., "draft": {...}}     ->  {"revision": n, "saved": time}
    POST api/submit    {"code": ..., "answers": {...}}   ->  {"state": "sent", "sent": time}
    POST api/cancel    {"code": ...}                     ->  {"state": "cancelled"}

A POST carries JSON, sent as application/json. The answers are 200; 400 (not what was asked);
403 (wrong code, or a request that comes from elsewhere); 409 (the page is closed: the answer
says how and, if it was sent, what was sent); 413 (too large) and 415 (not JSON).

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from . import formats

HOSTS = ("127.0.0.1", "localhost")
MAX_BODY = 1024 * 1024

#: A body announced as too large is read and thrown away up to this size, for a moment, before the
#: answer: an answer sent while the browser is still sending never arrives, the connection just breaks.
DISCARD_UP_TO = 16 * 1024 * 1024

#: How long serve() waits, at the end, for the answers still being written. Without the wait the
#: process could end under the very request that closed the page, and "Send" would look failed.
LAST_ANSWERS_S = 5

#: Only these kinds of file are served. A name that ends otherwise is not found.
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".gif": "image/gif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
}

#: Everything the page loads comes from the page itself.
POLICY = "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"

_CLOSED = {
    "sent": "This page was already sent.",
    "expired": "This page has expired.",
    "cancelled": "This page was closed.",
}


def _utc(seconds: float) -> str:
    return formats.timestamp(datetime.fromtimestamp(seconds, timezone.utc))


def _this_machine(host: "str | None") -> bool:
    """True if the Host header names this machine. The port may be any: a tunnel changes it."""
    if not host:
        return False
    try:
        parts = urlsplit("//" + host)
        parts.port  # refuses a port that is not a number
        return parts.hostname in HOSTS and parts.username is None and parts.password is None and not parts.path
    except ValueError:
        return False


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    #: Reusing the address would let two servers share a port on Windows, each getting some of the requests.
    allow_reuse_address = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Says nothing. The default prints a traceback for every connection a client drops; a server
        started with its error stream on a pipe that nobody reads would fill it, block, and never end."""

    def server_bind(self) -> None:
        """Takes the port for this server alone, also on Windows, where a second program could share it."""
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class PageServer:
    """One page: its folder, its state, its files on disk. start() opens it, serve() runs it."""

    def __init__(
        self,
        *,
        page_dir: "str | Path",
        title: str,
        kind: str,
        project: "str | Path",
        answers: "str | Path",
        home: "str | Path | None" = None,
        port: int = 0,
        lifetime_s: float = 72 * 3600,
        linger_s: float = 600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.page_dir = Path(page_dir).resolve()
        self.title, self.kind = title, kind
        self.project = Path(project).resolve()
        self.answers_file = Path(answers).resolve()
        self.home = Path(home) if home is not None else Path.home() / ".keepcool"
        self.lifetime_s, self.linger_s = lifetime_s, linger_s
        self._clock = clock
        self.id = "p-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock())) + "-" + secrets.token_hex(3)
        self.code = secrets.token_urlsafe(24)
        self.page_file = self.home / "pages" / f"{self.id}.json"
        self.draft_file = self.home / "drafts" / f"{self.id}.json"
        self.port = port
        self.url = ""
        self.state = "open"
        self._lock = threading.Lock()  # one change at a time: draft, submission, cancelling, expiry
        self._draft: "dict | None" = None
        self._revision = 0
        self._saved: "str | None" = None
        self._sent: "dict | None" = None
        self._created = self._expires = self._updated = 0.0
        self._closed_at: "float | None" = None
        self._unrecorded = False
        self._httpd: "_Server | None" = None
        self._serving = False
        self._stop = threading.Event()
        self._answering = 0
        self._idle = threading.Condition()

    def start(self) -> None:
        """Takes a port and writes the page file. Nothing is written if the page cannot open."""
        if not (self.page_dir / "index.html").is_file():
            raise FileNotFoundError(f"{self.page_dir}: no index.html, so there is no page to serve.")
        if self.answers_file.exists():
            raise FileExistsError(f"{self.answers_file}: the answers are already there, and a page never writes over them.")
        handler = _handler_for(self)
        try:
            self._httpd = _Server(("127.0.0.1", self.port), handler)
        except OSError:
            if not self.port:
                raise
            self._httpd = _Server(("127.0.0.1", 0), handler)  # the port asked for is taken: any other will do
        self._httpd.timeout = 0.25
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._created = self._updated = self._clock()
        self._expires = self._created + self.lifetime_s
        try:
            formats.write(self.page_file, "page", self._page_document())
        except BaseException:
            self._httpd.server_close()
            raise

    def serve(self) -> None:
        """Serves until stop(), or until the page has been closed for linger_s seconds."""
        assert self._httpd is not None, "start() comes first"
        self._serving = True
        try:
            while not self._stop.is_set():
                self._httpd.handle_request()  # comes back after a quarter of a second at most
                self.tick()
                if self._closed_at is not None and self._clock() >= self._closed_at + self.linger_s:
                    break
        finally:
            self._httpd.server_close()  # no new connections; the answers under way are given time to finish
            with self._idle:
                self._idle.wait_for(lambda: self._answering == 0, timeout=LAST_ANSWERS_S)

    @contextlib.contextmanager
    def answering(self) -> Any:
        """Marks a request as being answered, from the moment it is read to the last byte sent back.

        The request threads are daemons, so that a stuck connection cannot keep the process alive;
        this count is what lets serve() wait for the ones that are really finishing.
        """
        with self._idle:
            self._answering += 1
        try:
            yield
        finally:
            with self._idle:
                self._answering -= 1
                self._idle.notify_all()

    def stop(self) -> None:
        self._stop.set()
        if self._httpd is not None and not self._serving:
            self._httpd.server_close()

    def tick(self) -> None:
        """What time does by itself: the page expires, and a page file that could not be written is tried again."""
        with self._lock:
            self._expire_if_due()
            if self._unrecorded:
                self._record()

    def view(self) -> dict:
        """What the page is told when it asks. The code is there only while it can still be used."""
        with self._lock:
            self._expire_if_due()
            seen: dict = {"page": self.id, "title": self.title, "kind": self.kind, "state": self.state, "expires": _utc(self._expires)}
            if self.state == "open":
                seen.update(code=self.code, draft=self._draft, revision=self._revision, saved=self._saved)
            elif self._sent:
                seen.update(self._sent)
            return seen

    def change(self, what: str, body: dict) -> "tuple[int, dict]":
        """A draft, the submission or the cancelling: the HTTP status and the answer."""
        code = body.get("code")
        if not isinstance(code, str) or not secrets.compare_digest(code.encode("utf-8"), self.code.encode("utf-8")):
            return 403, {"error": "The page code is missing or wrong. Reload the page."}
        with self._lock:
            self._expire_if_due()
            if self.state != "open":
                return 409, {"error": _CLOSED[self.state], "state": self.state, **(self._sent or {})}
            now = _utc(self._clock())
            if what == "cancel":
                self._close("cancelled")
                return 200, {"state": "cancelled"}
            content = body.get("draft" if what == "draft" else "answers")
            if not isinstance(content, dict):
                return 400, {"error": f'The "{"draft" if what == "draft" else "answers"}" field must be an object.'}
            try:
                if what == "draft":
                    revision = self._revision + 1
                    formats.write(self.draft_file, "draft", {"page": self.id, "revision": revision, "saved": now, "draft": content})
                    self._draft, self._revision, self._saved = content, revision, now
                    return 200, {"revision": revision, "saved": now}
                # The answers first, then the state: if the machine stops in between, nothing says "sent" without answers.
                formats.write(self.answers_file, "answers", {"page": self.id, "sent": now, "answers": content})
            except formats.FormatError as error:
                return 400, {"error": f"This cannot be saved: {error}"}
            self._sent = {"sent": now, "answers": content}
            self._close("sent")
            return 200, {"state": "sent", "sent": now}

    def _expire_if_due(self) -> None:
        if self.state == "open" and self._clock() >= self._expires:
            self._close("expired")

    def _close(self, state: str) -> None:
        """The one step out of "open". Called with the lock held."""
        self.state = state
        self._closed_at = self._updated = self._clock()
        self._record()

    def _record(self) -> None:
        """Writes the page file. If the disk refuses, tick() tries again: what was decided stays decided."""
        try:
            formats.write(self.page_file, "page", self._page_document())
            self._unrecorded = False
        except OSError:
            self._unrecorded = True

    def _page_document(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "url": self.url,
            "state": self.state,
            "project": str(self.project),
            "answers": str(self.answers_file),
            "created": _utc(self._created),
            "updated": _utc(self._updated),
            "expires": _utc(self._expires),
        }


def _from_another_site(headers: Any) -> bool:
    """True if a browser says the request was made by a page of another origin.

    Following a link to the page from anywhere is fine, and so is a program that sends no such
    header. A frame, a script, an image or a fetch started by another site is not.
    """
    site = (headers.get("Sec-Fetch-Site") or "").lower()
    if site not in ("cross-site", "same-site"):
        return False
    followed_a_link = (headers.get("Sec-Fetch-Mode") or "").lower() == "navigate" and (headers.get("Sec-Fetch-Dest") or "").lower() == "document"
    return not followed_a_link


def _handler_for(page: PageServer) -> type:
    """The request handler of one page. http.server makes a new one for every request."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "KeepCool"
        sys_version = ""
        timeout = 30  # a connection that says nothing does not hold a thread for ever

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self._answer("GET")

        def do_HEAD(self) -> None:
            self._answer("HEAD")

        def do_POST(self) -> None:
            self._answer("POST")

        def _other(self) -> None:
            self._answer("OTHER")

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other

        def _answer(self, method: str) -> None:
            """Routes the request. Whatever goes wrong inside becomes a 500 that says nothing about the inside."""
            with page.answering():
                try:
                    self._route(method)
                except Exception:
                    try:
                        self._json(500, {"error": "The page server could not do this. Nothing was changed; try again."})
                    except OSError:
                        pass

        def _route(self, method: str) -> None:
            """Who may ask comes first, then what is asked: the state, a change, or a file of the page."""
            body = self._body()
            if body is None:
                return self._json(413, {"error": "The request is too large."})
            if not _this_machine(self.headers.get("Host")):
                return self._json(403, {"error": "This page is served on this machine only."})
            if _from_another_site(self.headers):
                return self._json(403, {"error": "This page does not answer other sites."})
            path = self.path.split("?", 1)[0].split("#", 1)[0]
            if path == "/api/state":
                return self._json(200, page.view()) if method in ("GET", "HEAD") else self._json(405, {"error": "Read only."})
            if path in ("/api/draft", "/api/submit", "/api/cancel"):
                if method != "POST":
                    return self._json(405, {"error": "This takes a POST."})
                return self._change(path.rsplit("/", 1)[1], body)
            if method == "OTHER":
                return self._json(405, {"error": "Not allowed."})
            if method == "POST":
                return self._json(404, {"error": "Not found."})
            self._file(path)

        def _body(self) -> "bytes | None":
            """The body, read before anything else so that an early no still reaches the browser. None if too large."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > MAX_BODY:
                self._discard(min(length, DISCARD_UP_TO))
                return None
            return self.rfile.read(length) if length > 0 else b""

        def _discard(self, amount: int) -> None:
            """Throws away what the client is sending, waiting one second at most for each piece."""
            self.connection.settimeout(1)
            try:
                while amount > 0:
                    piece = self.rfile.read(min(amount, 65536))
                    if not piece:
                        break
                    amount -= len(piece)
            except OSError:  # the client stopped sending, or left
                pass

        def _change(self, what: str, raw: bytes) -> None:
            """A POST that changes the page. Only JSON sent as JSON: a form of another site cannot send that."""
            kind = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind != "application/json":
                return self._json(415, {"error": 'Send JSON, with the "application/json" content type.'})
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):
                return self._json(400, {"error": "The body is not valid JSON."})
            if not isinstance(body, dict):
                return self._json(400, {"error": "The body must be a JSON object."})
            self._json(*page.change(what, body))

        def _file(self, path: str) -> None:
            """A file of the page folder, whole. Anything that is not exactly one of them is not found."""
            name = unquote(path).lstrip("/") or "index.html"
            if not path.startswith("/") or "\\" in name or "\0" in name:
                return self._json(404, {"error": "Not found."})
            wanted = Path(os.path.normpath(page.page_dir / name))
            try:
                found = wanted.resolve(strict=True)
            except (OSError, ValueError):
                return self._json(404, {"error": "Not found."})
            kind = TYPES.get(found.suffix.lower())
            # A file is served under its one true name: not through a link, another case, a short name or a
            # trailing dot, which Windows would accept. So a page that works here works on every system.
            if kind is None or str(found) != str(wanted) or not found.is_file() or not found.is_relative_to(page.page_dir):
                return self._json(404, {"error": "Not found."})
            self._send(200, kind, found.read_bytes())

        def _json(self, status: int, answer: dict) -> None:
            """An answer of the server itself, as JSON."""
            self._send(status, "application/json; charset=utf-8", json.dumps(answer, ensure_ascii=False).encode("utf-8"))

        def _send(self, status: int, kind: str, content: bytes) -> None:
            """Every answer leaves from here, with the headers that keep the page to itself."""
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Content-Security-Policy", POLICY)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

    return Handler


def _seconds(text: str) -> float:
    """A number of seconds from the command line. Not a number, or endless, and the server could never end."""
    value = float(text)
    if not 0 <= value <= 366 * 86400:  # also refuses nan, which is neither below nor above anything
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of seconds between 0 and a year")
    return value


def main(arguments: "list[str] | None" = None) -> int:
    """Opens one page and serves it. The first line printed says, in JSON, where the page is."""
    parser = argparse.ArgumentParser(
        prog="python -m keepcool.pageserver",
        description="Serves one KeepCool page on this machine until it is sent, expires or is cancelled.",
    )
    parser.add_argument("--page-dir", required=True, help="the folder with index.html and the files of the page")
    parser.add_argument("--title", required=True)
    parser.add_argument("--kind", required=True, help="what the page is for, such as explore, choose or verdict")
    parser.add_argument("--project", required=True, help="the folder of the project the page belongs to")
    parser.add_argument("--answers", required=True, help="the file the answers are written to; it must not exist yet")
    parser.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
    parser.add_argument("--port", type=int, default=0, help="the port to ask for; another one is taken if it is busy")
    parser.add_argument("--lifetime-s", type=_seconds, default=72 * 3600, help="seconds before an unanswered page expires")
    parser.add_argument("--linger-s", type=_seconds, default=600, help="seconds the server stays after the page closes")
    options = parser.parse_args(arguments)
    page = PageServer(
        page_dir=options.page_dir,
        title=options.title,
        kind=options.kind,
        project=options.project,
        answers=options.answers,
        home=options.home,
        port=options.port,
        lifetime_s=options.lifetime_s,
        linger_s=options.linger_s,
    )
    try:
        page.start()
    except (OSError, formats.FormatError) as error:
        print(f"keepcool: the page cannot open: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"id": page.id, "url": page.url, "page_file": str(page.page_file)}), flush=True)
    try:
        page.serve()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
