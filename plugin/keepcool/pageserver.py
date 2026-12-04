"""The local server behind one KeepCool page.

One server serves one page, on this machine only, from the moment the page opens until the
person sends the answers, or the page expires or is cancelled; then it stays a little longer,
to tell a late visitor what happened, and ends.

What it guarantees:

- It listens on 127.0.0.1 and answers only requests addressed to 127.0.0.1 or localhost, on any
  port: through a tunnel the port is another one, and a page of another site that points a name
  of its own at this machine gets nothing, not even to read. Where there is IPv6 it holds the same
  port on ::1 as well, so that no other program can answer in its place when a browser takes
  "localhost" to mean ::1.
- A connection that says nothing, a request that never ends, an answer nobody reads or too many
  connections at once do not stop it: they are cut or turned away. A slow download is not one of
  them: as long as the reader keeps taking pieces, it goes on.
- Every address is fixed and the page uses relative ones, so the page works under any prefix.
  It serves the files of the page folder and nothing else, whole, and sends a policy that keeps
  the page from loading anything from elsewhere.
- Changing something takes the page code, which travels in the JSON body and never in a header.
- The draft kept is the last one that arrived, in memory and on disk.
- One final submission: the first wins and is written once; whoever comes later is told what
  was sent. Answers that are already on disk, whoever wrote them, are never written over.
- The page has a file in the pages folder of the user's .keepcool folder. While the page is open
  only this server writes it, once more when the page closes, and never again after that: from
  there on it belongs to whoever collects the answers. The server does not end before that last
  write, unless the disk refuses it for a long time; then the command says so and fails.
- A server that is stopped (the command is interrupted or terminated, or its output is closed
  before it said where the page is) does not leave its page open for ever: the page is closed
  as "cancelled", and its file says so.
- What time does (a page that expires, a page file written again) is done by a thread of its own,
  so that a disk that is slow never keeps the server from taking connections.

The addresses, all relative to wherever the page is mounted:

    GET  ./            index.html; any other path is a file of the page folder
    GET  api/state     the page as it is now: its state and, while it is open, the code and the draft
    POST api/draft     {"code": ..., "draft": {...}}     ->  {"revision": n, "saved": time}
    POST api/submit    {"code": ..., "answers": {...}}   ->  {"state": "sent", "sent": time}
    POST api/cancel    {"code": ...}                     ->  {"state": "cancelled"}

A POST carries JSON, sent as application/json. The answers are 200; 400 (not what was asked);
403 (wrong code, or a request that comes from elsewhere); 409 (the page is closed: the answer
says how and, if it was sent, what was sent; or, with state "open", the file for the answers
is already there); 413 (too large) and 415 (not JSON).

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import io
import json
import os
import secrets
import selectors
import signal
import socket
import socketserver
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from . import formats, inside

HOSTS = ("127.0.0.1", "localhost")
MAX_BODY = 1024 * 1024

#: A body announced as too large is read and thrown away up to this size, for a moment, before the
#: answer: an answer sent while the browser is still sending never arrives, the connection just breaks.
DISCARD_UP_TO = 16 * 1024 * 1024

#: How long serve() waits, at the end, for the answers still being written. Without the wait the
#: process could end under the very request that closed the page, and "Send" would look failed.
LAST_ANSWERS_S = 5

#: A connection that says nothing for this long is closed, and so is one that takes nothing of what is
#: sent to it for this long. A step of its own: a download that goes on, piece by piece, is not silent.
SILENT_S = 30

#: Reading a request and making the answer must take no longer than this, from the moment the
#: connection was made. A connection that is still at it is closed.
REQUEST_S = 120

#: Sending the answer, which starts when it is made, may take this long as a whole.
SEND_S = 900

#: An answer is sent in pieces of this many bytes, each under its own SILENT_S.
SEND_PIECE = 64 * 1024

#: Connections open at the same time, on both addresses together. Two browsers on a page full of images stay far below.
MAX_CONNECTIONS = 64

#: Connections waiting to be taken, before the system turns the next ones away.
QUEUE_SIZE = 64

#: How often the thread of its own looks at the time and at the connections.
BEAT_S = 0.25

#: A page file that could not be written is tried again by that thread no more often than this.
RETRY_PAGE_FILE_S = 2

#: How long a page closed because the server stops goes on trying to write its page file.
CANCEL_WRITE_S = 3

#: How long a closed page goes on trying to write its page file before the server gives up.
RECORD_WITHIN_S = 600

#: How many ports to try before concluding that none is free on both 127.0.0.1 and ::1.
PORT_TRIES = 20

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
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
}

#: Everything the page loads comes from the page itself.
POLICY = "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"

#: Everything that is not the page: a script, a style, a picture or a sound is used by the page and
#: runs nothing of its own. Opened on its own, an SVG with a script inside does nothing.
FILE_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"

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
        return parts.hostname in HOSTS and parts.username is None and parts.password is None and not (parts.path or parts.query or parts.fragment)
    except ValueError:
        return False


class _Connections:
    """The connections being served, and until when each may last: what lets the server refuse the ones in excess and cut the endless."""

    def __init__(self) -> None:
        self._until: "dict[socket.socket, float]" = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._until)

    def enter(self, connection: socket.socket) -> bool:
        """Takes the connection in, unless there are too many already. It has REQUEST_S to be read and answered."""
        with self._lock:
            if len(self._until) >= MAX_CONNECTIONS:
                return False
            self._until[connection] = time.monotonic() + REQUEST_S
            return True

    def sending(self, connection: socket.socket) -> None:
        """The answer is made and goes out now: the connection has SEND_S more, from here."""
        with self._lock:
            if connection in self._until:
                self._until[connection] = time.monotonic() + SEND_S

    def left(self, connection: socket.socket) -> float:
        """Seconds before the connection is over; nothing, for one that is not being served any more."""
        with self._lock:
            return self._until.get(connection, 0.0) - time.monotonic()

    def leave(self, connection: socket.socket) -> None:
        with self._lock:
            self._until.pop(connection, None)

    def cut_overdue(self) -> None:
        """Ends the connections that have lasted too long: the thread reading or writing there gets an error and stops.

        A thread that is waiting on its socket also stops by itself, at its own deadline (see _Stream):
        on Windows, shutting a socket down does not wake a thread that is waiting to read from it.
        """
        with self._lock:
            now = time.monotonic()
            overdue = [connection for connection, until in self._until.items() if now >= until]
        for connection in overdue:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:  # it ended by itself in the meantime
                pass


class _Stream(io.RawIOBase):
    """One direction of a connection, with the limits of the server: each step waits for SILENT_S at most, and never past the end of the connection.

    A socket with a timeout sends or receives as a whole under it: sendall(), for a big answer, would
    stop after SILENT_S even if the reader keeps reading. So the answer goes in pieces, each its own wait.
    """

    def __init__(self, connection: socket.socket, connections: _Connections) -> None:
        super().__init__()
        self._connection, self._connections = connection, connections
        self.patience: "float | None" = None  # seconds of silence to put up with; SILENT_S if None

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return True

    def _wait_at_most(self) -> None:
        left = self._connections.left(self._connection)
        if left <= 0:
            raise TimeoutError("this connection has lasted as long as it may")
        self._connection.settimeout(min(SILENT_S if self.patience is None else self.patience, left))

    def readinto(self, buffer: Any) -> int:
        self._wait_at_most()
        return self._connection.recv_into(buffer)

    def write(self, data: Any) -> int:
        view = memoryview(data).cast("B")
        for start in range(0, len(view), SEND_PIECE):
            self._wait_at_most()
            self._connection.sendall(view[start : start + SEND_PIECE])
        return len(view)


class _Server(ThreadingHTTPServer):
    """The server on 127.0.0.1."""

    daemon_threads = True
    request_queue_size = QUEUE_SIZE
    #: Reusing the address or the port would let two servers share it, each getting some of the requests.
    allow_reuse_address = False
    allow_reuse_port = False
    timeout = 0  # handle_request() is called when there is a connection to take, so it never waits

    def __init__(self, address: "tuple[str, int]", handler: type, connections: _Connections) -> None:
        self.connections = connections
        super().__init__(address, handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if self.connections.enter(request):
            super().process_request(request, client_address)
        else:
            super().shutdown_request(request)

    def shutdown_request(self, request: Any) -> None:
        self.connections.leave(request)
        super().shutdown_request(request)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Says nothing. The default prints a traceback for every connection a client drops; a server
        started with its error stream on a pipe that nobody reads would fill it, block, and never end."""

    def server_bind(self) -> None:
        """Takes the port for this server alone, also on Windows, where a second program could share it."""
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        # HTTPServer would also look up a name for the address, which can take seconds and serves nothing here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), int(self.server_address[1])


class _Server6(_Server):
    """The same on ::1, which "localhost" can also mean."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


def _no_ipv6(error: OSError) -> bool:
    """True if ::1 could not be taken because this machine does not have it, so nobody else can take it either."""
    return error.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT)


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
        draft: "dict | None" = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.page_dir = Path(page_dir).resolve()
        self.title, self.kind = title, kind
        self.project = Path(project).resolve()
        self.answers_file = Path(answers).parent.resolve() / Path(answers).name  # the file itself is not followed, should it be a link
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
        self._draft = draft  # what was already chosen, when a page is opened again after its server ended
        self._revision = 1 if draft is not None else 0
        self._saved: "str | None" = formats.timestamp() if draft is not None else None
        self._sent: "dict | None" = None
        self._created = self._expires = self._updated = 0.0
        self._closed_at: "float | None" = None
        self._refused: "OSError | None" = None
        self._connections = _Connections()
        self._servers: "list[_Server]" = []
        self._serving = False
        self._stop = threading.Event()  # stop() was called
        self._finished = threading.Event()  # serve() is over: the page is, or serve() is leaving
        self._bell: "tuple[socket.socket, ...]" = ()  # stop() writes to the first, and serve(), listening to the second, stops waiting
        self._answering = 0
        self._idle = threading.Condition()
        self._last_try = 0.0  # when the page file was last written, or tried, after the page closed

    def start(self) -> None:
        """Takes a port and writes the page file. Nothing is written if the page cannot open."""
        if not (self.page_dir / "index.html").is_file():
            raise FileNotFoundError(f"{self.page_dir}: no index.html, so there is no page to serve.")
        if os.path.lexists(self.answers_file):
            raise FileExistsError(f"{self.answers_file}: the answers are already there, and a page never writes over them.")
        self._servers = self._listen()
        try:
            self._bell = socket.socketpair()
            self.port = self._servers[0].server_port
            self.url = f"http://127.0.0.1:{self.port}/"
            self._created = self._updated = self._clock()
            self._expires = self._created + self.lifetime_s
            if self._draft is not None:  # on disk from the start, in case this server too is lost before the first change
                formats.write(self.draft_file, "draft", {"page": self.id, "revision": self._revision, "saved": self._saved, "draft": self._draft})
            formats.write(self.page_file, "page", self._page_document())
        except BaseException:
            self._close_servers()
            with contextlib.suppress(OSError):
                self.draft_file.unlink()
            raise

    def _listen(self) -> "list[_Server]":
        """The servers on 127.0.0.1 and, where it exists, ::1, on one port: the one asked for if it is free."""
        handler = _handler_for(self)
        wanted = self.port
        for _ in range(PORT_TRIES):
            try:
                first = _Server(("127.0.0.1", wanted), handler, self._connections)
            except OSError:
                if not wanted:
                    raise
                wanted = 0  # the port asked for is taken: any other will do
                continue
            try:
                return [first, _Server6(("::1", first.server_port), handler, self._connections)]
            except OSError as error:
                if _no_ipv6(error):
                    return [first]
                first.server_close()
                wanted = 0
        raise OSError("no port is free on both 127.0.0.1 and ::1")

    def serve(self) -> None:
        """Serves until stop(), or until the page has been closed for linger_s seconds and its file says so.

        However it ends, a page still open is closed as cancelled, and its file says so.
        """
        assert self._servers, "start() comes first"
        self._serving = True
        keeper = threading.Thread(target=self._keep_house, name="keepcool-housekeeping", daemon=True)
        try:
            keeper.start()
            if not self._stop.is_set():  # stop() may have come before serve(): then there is nothing to wait for
                with selectors.DefaultSelector() as arrivals:
                    arrivals.register(self._bell[1], selectors.EVENT_READ)
                    for server in self._servers:
                        arrivals.register(server, selectors.EVENT_READ, server)
                    # Only taking connections is done here, so that nothing a disk does can keep one waiting.
                    while not (self._stop.is_set() or self._finished.is_set()):
                        for key, _ in arrivals.select(BEAT_S):
                            if key.data is not None:
                                key.data.handle_request()
        finally:
            self._finished.set()
            self._close_servers()  # no new connections
            if keeper.ident is not None:
                keeper.join()
            self._cancel_if_open()  # from here on a request that was half sent finds the page closed
            with self._idle:  # the answers under way are given time to finish
                self._idle.wait_for(lambda: self._answering == 0, timeout=LAST_ANSWERS_S)

    def _keep_house(self) -> None:
        """The thread of its own: the time, the connections that last too long, the page file that was refused."""
        try:
            while not self._finished.is_set():
                self._housekeeping(at_once=False)
                if self._over():
                    break
                self._finished.wait(BEAT_S)
        finally:
            self._finished.set()
            self._ring()  # so that serve() does not wait for its next beat

    def _over(self) -> bool:
        """True once the page has been closed for long enough, with its file written or not to be hoped for any more."""
        with self._lock:
            if self._closed_at is None:
                return False
            late = self._clock() - (self._closed_at + self.linger_s)
            return late >= 0 and (self._refused is None or late >= RECORD_WITHIN_S)

    def _close_servers(self) -> None:
        for server in self._servers:
            server.server_close()
        for end in self._bell:
            end.close()

    def _ring(self) -> None:
        """Wakes serve() from where it waits for a connection."""
        try:
            self._bell[0].send(b"x")
        except (OSError, IndexError):  # serve() has already ended, or there is nobody to wake
            pass

    def _cancel_if_open(self) -> None:
        """A server that ends leaves no page open: it is closed as cancelled, and its file is tried for a moment."""
        with self._lock:
            if self.state != "open":
                return
            self._close("cancelled")
        give_up = time.monotonic() + CANCEL_WRITE_S
        while self._refused is not None and time.monotonic() < give_up:
            time.sleep(0.1)
            self._write_page_file_again()

    @property
    def recorded(self) -> bool:
        """True if the page file says what the server knows."""
        return self._refused is None

    @property
    def refused(self) -> "OSError | None":
        """Why the page file could not be written, if it could not."""
        return self._refused

    def connections(self) -> int:
        """How many connections are open now."""
        return len(self._connections)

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
        """Ends the server at once, whatever the state of the page: serve() closes it as cancelled if it is open.

        Called before serve(), it makes serve() return as soon as it is called. It touches no lock,
        so that a signal handler can call it.
        """
        self._stop.set()
        if self._serving:
            self._ring()
        else:
            self._close_servers()

    def tick(self) -> None:
        """What time does by itself: the page expires, and a page file that could not be written is tried again at once."""
        self._housekeeping(at_once=True)

    def _housekeeping(self, at_once: bool) -> None:
        self._connections.cut_overdue()
        with self._lock:
            self._expire_if_due()
        if self._refused is not None and (at_once or time.monotonic() - self._last_try >= RETRY_PAGE_FILE_S):
            self._write_page_file_again()

    def _write_page_file_again(self) -> None:
        """Another try at the page file of a page that is closed, outside the lock: the disk may be slow.

        What the file says cannot change any more, so a try that is made while the lock is free is as good as any other.
        """
        with self._lock:
            if self._refused is None:
                return
            document = self._page_document()
            self._last_try = time.monotonic()
        try:
            formats.write(self.page_file, "page", document)
        except OSError as error:
            self._refused = error
        else:
            self._refused = None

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
        try:
            right = isinstance(code, str) and secrets.compare_digest(code.encode("utf-8"), self.code.encode("utf-8"))
        except UnicodeEncodeError:  # half a surrogate pair reads fine and is nobody's code
            right = False
        if not right:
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
            if what == "submit":
                problem = self.problem_with(content)
                if problem:
                    return 400, {"error": problem}
            try:
                if what == "draft":
                    revision = self._revision + 1
                    formats.write(self.draft_file, "draft", {"page": self.id, "revision": revision, "saved": now, "draft": content})
                    self._draft, self._revision, self._saved = content, revision, now
                    return 200, {"revision": revision, "saved": now}
                try:
                    # The answers first, then the state: if the machine stops in between, nothing says "sent" without answers.
                    if self.answers_file.is_relative_to(self.project):  # the page may have waited for days, and the project changed meanwhile
                        inside.place(self.project, self.answers_file)
                    formats.create(self.answers_file, "answers", {"page": self.id, "sent": now, "answers": content})
                except formats.AlreadyThere:
                    return 409, {"error": "The answers of this round are already there, and they are never written over. Nothing was sent.", "state": "open"}
                try:
                    self.once_written(content)
                except BaseException:
                    with contextlib.suppress(OSError):
                        formats._patiently(self.answers_file.unlink)  # this very call made it
                    raise
            except formats.FormatError as error:
                return 400, {"error": f"This cannot be saved: {error}"}
            self._sent = {"sent": now, "answers": content}
            self._close("sent")
            return 200, {"state": "sent", "sent": now}

    def problem_with(self, answers: dict) -> "str | None":
        """For a page that takes only certain answers: what is wrong with these, or None."""
        return None

    def once_written(self, answers: dict) -> None:
        """For a page whose sending does something more. Called when the answers are on disk, before the page
        counts as sent; if it raises, the answers are removed again and the page is not sent."""

    def _expire_if_due(self) -> None:
        if self.state == "open" and self._clock() >= self._expires:
            self._close("expired")

    def _close(self, state: str) -> None:
        """The one step out of "open". Called with the lock held."""
        self.state = state
        self._closed_at = self._updated = self._clock()
        self._record()

    def _record(self) -> None:
        """Writes the page file. If the disk refuses, the housekeeping tries again: what was decided stays decided."""
        self._last_try = time.monotonic()
        try:
            formats.write(self.page_file, "page", self._page_document())
            self._refused = None
        except OSError as error:
            self._refused = error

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

        def setup(self) -> None:
            # Instead of the usual files of a socket: these keep to the limits of the connection at every step.
            self.connection = self.request
            self.rfile = io.BufferedReader(_Stream(self.request, page._connections))
            self.wfile = _Stream(self.request, page._connections)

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
                except (TimeoutError, ConnectionError):  # nobody is there any more, or too late: nothing to answer
                    self.close_connection = True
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
            self.rfile.raw.patience = 1  # type: ignore[attr-defined]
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
            try:
                status, answer = page.change(what, body)
            except (TimeoutError, ConnectionError) as error:  # of a disk far away, say: the browser is still there, and gets an answer
                raise OSError(str(error)) from error
            self._json(status, answer)

        def _file(self, path: str) -> None:
            """A file of the page folder, whole. Anything that is not exactly one of them is not found."""
            name = unquote(path).lstrip("/") or "index.html"
            # A colon is a drive on Windows ("C:app.js" is "app.js" of the folder), or a stream of the file.
            if not path.startswith("/") or "\\" in name or "\0" in name or ":" in name:
                return self._json(404, {"error": "Not found."})
            wanted = Path(os.path.normpath(page.page_dir / name))
            try:
                found = wanted.resolve(strict=True)
            except (OSError, ValueError):
                return self._json(404, {"error": "Not found."})
            kind = TYPES.get(found.suffix.lower())
            # A file is served under its one true name: not through a link, another case, a short name or a
            # trailing dot, which Windows would accept. So a page that works here works on every system.
            if kind is None or str(found) != str(wanted) or not found.is_file() or not found.is_relative_to(page.page_dir) or not _written_as_on_disk(page.page_dir, found):
                return self._json(404, {"error": "Not found."})
            self._send(200, kind, found.read_bytes())

        def _json(self, status: int, answer: dict) -> None:
            """An answer of the server itself, as JSON."""
            self._send(status, "application/json; charset=utf-8", json.dumps(answer, ensure_ascii=False).encode("utf-8"))

        def _send(self, status: int, kind: str, content: bytes) -> None:
            """Every answer leaves from here, with the headers that keep the page to itself."""
            page._connections.sending(self.connection)  # the answer is made: sending has its own time
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Content-Security-Policy", POLICY if kind.startswith("text/html") else FILE_POLICY)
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


def _written_as_on_disk(root: Path, found: Path) -> bool:
    """Whether every name from root down to found is written as its folder holds it.

    On a disk that does not tell case apart, as on macOS, INDEX.HTML opens index.html, and resolve() keeps the case it was
    given, so comparing paths does not see it. The names the folder lists do.
    """
    folder = root
    for part in found.relative_to(root).parts:
        try:
            if part not in os.listdir(folder):
                return False
        except OSError:
            return False
        folder = folder / part
    return True


def _seconds(text: str) -> float:
    """A number of seconds from the command line. Not a number, or endless, and the server could never end."""
    value = float(text)
    if not 0 <= value <= 366 * 86400:  # also refuses nan, which is neither below nor above anything
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of seconds between 0 and a year")
    return value


def _port(text: str) -> int:
    """A port number from the command line: 0, for any free one, up to 65535."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a port number, which is a whole number from 0 to 65535") from None
    if not 0 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"{text!r} is not a port number, which is a whole number from 0 to 65535")
    return value


@contextlib.contextmanager
def _ending_on(page: PageServer) -> Any:
    """While it lasts, a signal that asks the command to end (the interrupt, the termination, the hang-up or, on
    Windows, the break) stops the page server, which ends cleanly instead of leaving its page open."""
    previous: dict = {}

    def stop(number: int, frame: Any) -> None:
        page.stop()

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        number = getattr(signal, name, None)  # not every system has every one
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, stop)
        except (ValueError, OSError):  # not the main thread, or a signal this system does not let a program take
            pass
    try:
        yield
    finally:
        for number, handler in previous.items():
            if handler is not None:
                signal.signal(number, handler)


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
    parser.add_argument("--port", type=_port, default=0, help="the port to ask for; another one is taken if it is busy")
    parser.add_argument("--lifetime-s", type=_seconds, default=72 * 3600, help="seconds before an unanswered page expires")
    parser.add_argument("--linger-s", type=_seconds, default=600, help="seconds the server stays after the page closes")
    parser.add_argument("--draft-from", help="a draft file (drafts/<page id>.json of an earlier page): its draft is where this page starts")
    options = parser.parse_args(arguments)
    draft = None
    if options.draft_from:
        try:
            draft = formats.read(options.draft_from, "draft")["draft"]
        except (OSError, formats.FormatError) as error:
            print(f"keepcool: the draft to start from cannot be read: {error}", file=sys.stderr)
            return 1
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
        draft=draft,
    )
    return run(page)


def run(page: PageServer) -> int:
    """Opens a page, says where it is in one line of JSON, and serves it to its end. The exit code of the command."""
    with _ending_on(page):
        try:
            page.start()
        except (OSError, formats.FormatError) as error:
            print(f"keepcool: the page cannot open: {error}", file=sys.stderr)
            return 1
        try:
            print(json.dumps({"id": page.id, "url": page.url, "page_file": str(page.page_file)}), flush=True)
        except (OSError, ValueError):  # nobody reads this any more: no one will ever open the page
            page.stop()
        try:
            page.serve()
        except KeyboardInterrupt:  # where the signal could not be taken
            pass
    if not page.recorded:
        print(f"keepcool: the page ended as {page.state}, but {page.page_file} could not be written and may say otherwise: {page.refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
