"""A client of ComfyUI: send a workflow, wait for it, fetch what it saved, and keep it from doing harm.

Everything goes through the server's own HTTP interface and nothing else, with the standard library only. The server
may be another program that happens to listen on the port, so no answer is believed before it has been checked: its
type, its size, its numbers, the names in it. What does not fit is a ComfyError that says so, not a crash further on.

Requests are sent without any proxy from the environment, redirects are not followed, every request has a time limit,
and so does the size of every answer. Only an address on this machine is accepted, unless the caller says that the
server is remote.

Waiting is done by asking again, not by a web socket. A web socket needs a library that is not in the standard one, and
it is lost when the connection drops, so what happened meanwhile has to be found out from the history anyway. Asking the
history and the queue every second or so costs nothing and survives a dropped connection, a restart of the proxy in
front of the server, and a sleeping laptop.

Each job carries the name of its round, twice: in the extra data of the job, under "keepcool", and in the client id,
which starts with "keepcool-". The server keeps both with the job and gives them back in its queue and its history, so
the jobs of KeepCool can be told from the others, and ours from those of another KeepCool.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import quote, urlencode, urlsplit

from . import pictures

#: The hosts that mean this machine.
HOSTS = ("127.0.0.1", "::1", "localhost")

#: The most that is read of one answer, of a picture, of a file sent up, of a workflow sent.
MAX_ANSWER = 16 * 1024 * 1024
MAX_PICTURE = 64 * 1024 * 1024
MAX_SOUND = 256 * 1024 * 1024  # ten minutes of stereo FLAC at 48 kHz are about 100 MB
MAX_UPLOAD = 64 * 1024 * 1024
MAX_WORKFLOW = 8 * 1024 * 1024

#: How many of the newest entries of the history finished() reads. It looks for a job that this client sent a moment before, or that a run that was
#: stopped was sending: only the jobs that other clients ran after it can be newer, and fifty of them is a long use of the server between a stop and the
#: next run; a job pushed further back is not found. The whole history is not read: a server that is also used from its own page keeps hundreds of
#: entries, each with its workflow, which can be more than MAX_ANSWER, and an answer over that is an error. Fifty entries with workflows of 200 KB are
#: about 10 MiB. A server that does not know max_items gives the whole history.
RECENT_HISTORY = 50
#: How many of the newest entries are asked instead when they are longer than what is read of one answer (the graph that the page of ComfyUI keeps
#: with each job it sends can make an entry large).
SMALLER_PAGES = (10, 1)

#: The most entries read of a queue or of a list of choices; a server with more is not one to trust.
MAX_ENTRIES = 100_000

#: How long one request may take, in seconds. A whole answer may take ten times that.
REQUEST_S = 30.0
_WHOLE_ANSWER_TIMES = 10

#: How often a job is looked up, how long a connection may stay down before it is given up, how many polls in a row
#: and for how long the job must be found nowhere before it is called lost, and how long to let a server finish a
#: request whose answer never came before looking for its effect.
POLL_S = 1.0
DOWN_S = 60.0
LOST_POLLS = 3
LOST_S = 3.0
SETTLE_S = 0.5

#: What a downloaded file may be: the pictures, or (download_sound) the sounds; never the drawings, which can carry a script.
PICTURE_KINDS = ("png", "gif", "jpeg", "webp")
SOUND_KINDS = ("flac", "wav", "ogg", "mp3")
_EXTENSIONS = {
    "png": (".png",), "gif": (".gif",), "jpeg": (".jpg", ".jpeg"), "webp": (".webp",),
    "flac": (".flac",), "wav": (".wav",), "ogg": (".ogg", ".opus"), "mp3": (".mp3",),  # Opus is kept in an Ogg file, and its first bytes say Ogg
}

#: The kinds of place where the server keeps a file; "temp" is its folder of throw-away previews.
SOUND_EXTENSIONS = tuple(sorted({extension for kind in SOUND_KINDS for extension in _EXTENSIONS[kind]}))
_PLACES = ("output", "input", "temp")
_NAME_LIMIT = 100
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)
_CLIENT = re.compile(r"^[A-Za-z0-9]{1,32}$")
_REFUSED_SHOWN = 10


class ComfyError(Exception):
    """Something went wrong with ComfyUI; the message says what, and what to do about it."""


class Unreachable(ComfyError):
    """Nobody answers at the address, or the connection keeps failing."""


class TooLarge(ComfyError):
    """An answer is longer than what is read of one: a history with many large entries, say, or not ComfyUI."""


class NotSent(Unreachable):
    """Nobody took the connection, so not one byte of the request went out: the server cannot have done what was asked."""


class Refused(ComfyError):
    """The server did not accept the workflow. problems lists what it found wrong, node by node."""

    def __init__(self, message: str, problems: "list[NodeProblem] | None" = None) -> None:
        super().__init__(message)
        self.problems = problems or []


class Rejected(ComfyError):
    """The server answered the sending with a status of 4xx (other than the 400 that is a refusal of the workflow): it did not accept the job, and nothing was queued. The status is in the message."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class ServerFault(ComfyError):
    """The server answered the sending with a status that is neither 200 nor a 4xx (a 5xx, say, or an error of a proxy in front of ComfyUI): the job may have been queued all the same, so it is looked for with has() before anything is decided. The status is in the message."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class Failed(ComfyError):
    """The job started and then failed. Says where, what went wrong, and whether the video memory ran out."""

    def __init__(self, message: str, *, node_id: "str | None" = None, node_title: "str | None" = None, node_type: "str | None" = None,
                 exception_type: "str | None" = None, exception_message: "str | None" = None, out_of_memory: bool = False) -> None:
        super().__init__(message)
        self.node_id = node_id
        self.node_title = node_title
        self.node_type = node_type
        self.exception_type = exception_type
        self.exception_message = exception_message
        self.out_of_memory = out_of_memory


class Interrupted(ComfyError):
    """The job was stopped while it ran: from ComfyUI itself, by somebody else, or by cancel()."""


class Lost(ComfyError):
    """The job is neither in the queue nor in the history: the server was restarted, or somebody cleared it."""


class TimedOut(ComfyError):
    """The job did not finish in the time given. It is still queued or running: cancel() it if it is not wanted."""


class _Dropped(Exception):
    """A request that did not get an answer: nobody listening, the connection cut, or too slow."""


class _NeverSent(_Dropped):
    """A request that did not go out at all, because there was no connection to send it on."""


@dataclass(frozen=True)
class NodeProblem:
    """One thing the server found wrong in a workflow it refused."""

    node_id: "str | None"
    title: "str | None"
    class_type: "str | None"
    input: "str | None"
    message: str

    def words(self) -> str:
        where = "the workflow" if self.node_id is None else f"node {self.node_id}"
        if self.title and self.class_type and self.title != self.class_type:
            where += f" '{self.title}' ({self.class_type})"
        elif self.title or self.class_type:
            where += f" '{self.title or self.class_type}'"
        if self.input:
            where += f", input '{self.input}'"
        return f"{where}: {self.message}"


@dataclass(frozen=True)
class ServerInfo:
    """The version of ComfyUI and its first device, in bytes of video memory."""

    version: str
    device: "str | None"
    vram_total: "int | None"
    vram_free: "int | None"


# The first release of ComfyUI whose POST /prompt keeps a "prompt_id" given in the request instead of drawing a new one: 0.3.45. The change is
# commit 260a5ca5d9997bfa1cec5a4922cb066187e6daf0 of github.com/comfyanonymous/ComfyUI ("Allow the prompt request to specify the prompt ID", pull request
# 8189, 2025-07-14), which reads `prompt_id = str(json_data.get("prompt_id", uuid.uuid4()))` in server.py. The tag v0.3.44 does not contain it and v0.3.45
# (comfyui_version.py: `__version__ = "0.3.45"`) is the first that does. A server of this version or a later one answers for certain whether a job under a number
# KeepCool gave is there; an older one gives its own numbers.
PROMPT_ID_KEPT_FROM = (0, 3, 45)

_PLAIN_VERSION = re.compile(r"v?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?")


def keeps_prompt_ids(version: "str | None") -> bool:
    """Whether a ComfyUI of this version, as /system_stats says it, keeps the prompt_id that a job is sent with (PROMPT_ID_KEPT_FROM).

    Only a plain dotted number is read ("0.3.45", "v0.4"): anything else (a missing version, a suffix such as "-dev" or "rc1", a fork's own scheme, a
    number with too many parts) is not trusted, because a wrong yes would make a run say with certainty that a job is not there when it may be.
    """
    if not isinstance(version, str):
        return False
    found = _PLAIN_VERSION.fullmatch(version.strip())
    if found is None:
        return False
    return tuple(int(part or 0) for part in found.groups()) >= PROMPT_ID_KEPT_FROM


@dataclass(frozen=True)
class QueuedJob:
    """A job in the queue. round, project and item are known only for jobs that KeepCool sent; ours is true if this client sent it."""

    id: str
    number: float
    ours: bool
    round: "str | None"
    project: "str | None"
    item: "str | None"


@dataclass(frozen=True)
class Queue:
    """What the server is doing (running) and what waits (pending, first to run first)."""

    running: "list[QueuedJob]" = field(default_factory=list)
    pending: "list[QueuedJob]" = field(default_factory=list)

    def empty(self) -> bool:
        return not self.running and not self.pending


class Saved(NamedTuple):
    """A file a job saved: the node that saved it, that node's title, and where the server keeps the file."""

    node: str
    title: str
    filename: str
    subfolder: str
    type: str


#: What cancel() did: removed (it was waiting), interrupted (it was running and ours), left alone (it is running and somebody else's), not queued (not in the queue: finished, or lost).
REMOVED, INTERRUPTED, LEFT_ALONE, NOT_QUEUED = "removed", "interrupted", "left alone", "not queued"


def _text(value: Any, limit: int = 300) -> str:
    """A string from the server made harmless to print: no control characters, not too long. Anything that is not a string is empty."""
    if not isinstance(value, str):
        return ""
    value = _CONTROL.sub(" ", value).strip()
    return value if len(value) <= limit else value[: limit - 3] + "..."


def _number(value: Any) -> "int | float | None":
    """The value if it is a finite number that is not a boolean, else None."""
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return value
    return None


def _count(value: Any, what: str) -> int:
    number = _number(value)
    if number is None or number < 0:
        raise ComfyError(f"The server gave {what} as {_text(repr(value), 40)}, which is not a size. It may not be ComfyUI.")
    return int(number)


def _job_id(job: Any) -> str:
    if not isinstance(job, str) or not 0 < len(job) <= 200 or _CONTROL.search(job):
        raise ValueError(f"A job id is a short text without control characters, not {job!r}.")
    return job


def _natural(text: str) -> "list[Any]":
    return [(0, int(part)) if part.isdecimal() else (1, part) for part in re.split(r"(\d+)", text)]  # isdecimal, not isdigit: "\xb2" is a digit that int() cannot read


def safe_name(name: Any, kind: "str | None" = None) -> str:
    """A file name that is safe to create anywhere: no folders, nothing the file system treats as special, no longer than
    needed. If the kind of the content is given, the extension is made to agree with it."""
    name = _text(name, 1000).replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*]', "_", name).strip(" .")
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem or len(extension) > 8:
        stem, extension = name, ""
    stem = stem.strip(" .") or ("sound" if kind in SOUND_KINDS else "picture")
    if _WINDOWS_RESERVED.match(stem):
        stem = "_" + stem
    stem = stem[:_NAME_LIMIT]
    extension = "." + extension if extension else ""
    if kind is not None and extension.lower() not in _EXTENSIONS.get(kind, ()):
        extension = _EXTENSIONS[kind][0]
    return stem + extension


class Comfy:
    """The client. address is like "http://127.0.0.1:8188": http only, no user name, no query, and a host of this machine
    (127.0.0.1, ::1 or localhost) unless remote is true.

    client names this installation in the client ids of its jobs (letters and digits); without it every Comfy object is
    a client of its own, and the jobs of another one count as somebody else's. The other arguments are the limits above.
    """

    def __init__(self, address: str, *, remote: bool = False, client: "str | None" = None, request_s: float = REQUEST_S, poll_s: float = POLL_S,
                 down_s: float = DOWN_S, lost_polls: int = LOST_POLLS, lost_s: float = LOST_S, settle_s: float = SETTLE_S, max_answer: int = MAX_ANSWER, max_picture: int = MAX_PICTURE, max_sound: int = MAX_SOUND) -> None:
        self.address, self._host, self._port = self._check_address(address, remote)
        if client is None:
            client = secrets.token_hex(4)
        elif not _CLIENT.match(client):
            raise ValueError("The name of a client is 1 to 32 letters and digits.")
        self.client = client
        self.request_s = request_s
        self.poll_s = poll_s
        self.down_s = down_s
        self.lost_polls = lost_polls
        self.lost_s = lost_s
        self.settle_s = settle_s
        self.max_answer = max_answer
        self.max_picture = max_picture
        self.max_sound = max_sound
        #: What the server said about the last workflow it accepted: outputs it left out because they could not run, in words.
        self.warnings: "list[str]" = []

    @staticmethod
    def _check_address(address: Any, remote: bool) -> "tuple[str, str, int]":
        problem = None
        host = port = None
        try:
            parts = urlsplit(address.strip())
            port = parts.port
            host = parts.hostname
            if parts.scheme != "http":
                problem = "only addresses that start with http:// are used"
            elif not host:
                problem = "there is no host in it"
            elif parts.username is not None or parts.password is not None:
                problem = "a user name or password does not belong in it"
            elif parts.query or parts.fragment or parts.path not in ("", "/"):
                problem = "it must be only the host and the port"
            elif host.lower() not in HOSTS and not remote:
                problem = "it is not this machine; pass remote=True only if that server is meant"
        except (AttributeError, ValueError):
            problem = "it is not an address"
        if problem:
            raise ComfyError(f"The address {_text(str(address), 100)!r} cannot be used: {problem}. Use something like http://127.0.0.1:8188.")
        host = host.lower()
        port = port or 80
        shown = f"[{host}]" if ":" in host else host
        return f"http://{shown}:{port}", host, port

    # ---- the wire

    def _request(self, method: str, path: str, body: "bytes | None" = None, headers: "dict[str, str] | None" = None, limit: "int | None" = None) -> "tuple[int, bytes]":
        """One request, one connection. Raises _Dropped if there is no answer, ComfyError if it is not an answer to believe."""
        limit = self.max_answer if limit is None else limit
        connection = http.client.HTTPConnection(self._host, self._port, timeout=self.request_s)
        try:
            try:
                connection.connect()
            except OSError as error:
                raise _NeverSent(str(error) or type(error).__name__) from None
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise ComfyError(f"The server at {self.address} answered {path} with a redirect. ComfyUI does not do that; something else may be listening on this port.")
            length = response.getheader("Content-Length")
            if length is not None and length.isdecimal() and int(length) > limit:
                raise TooLarge(f"The server at {self.address} announced an answer of {int(length)} bytes to {path}, more than the {limit} that are read. It may not be ComfyUI.")
            deadline = time.monotonic() + self.request_s * _WHOLE_ANSWER_TIMES
            chunks, size = [], 0
            while True:
                chunk = response.read(min(65536, limit + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > limit:
                    raise TooLarge(f"The server at {self.address} gave more than {limit} bytes for {path}. It may not be ComfyUI.")
                if time.monotonic() > deadline:
                    raise _Dropped("the answer is coming too slowly")
            return response.status, b"".join(chunks)
        except (OSError, http.client.HTTPException) as error:
            raise _Dropped(str(error) or type(error).__name__) from None
        finally:
            connection.close()

    def _call(self, method: str, path: str, body: "bytes | None" = None, headers: "dict[str, str] | None" = None, limit: "int | None" = None) -> "tuple[int, bytes]":
        try:
            return self._request(method, path, body, headers, limit)
        except _Dropped as error:
            why = f"it did not answer within {self.request_s:g} seconds" if "timed out" in str(error) else _text(str(error), 100)
            raise (NotSent if isinstance(error, _NeverSent) else Unreachable)(f"Nobody answers at {self.address} ({why}). Start ComfyUI, check the address and the port, then try again.") from None

    def _post(self, path: str, payload: Any) -> "tuple[int, bytes]":
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise ComfyError(f"What is sent to ComfyUI cannot be written as JSON: {_text(str(error), 100)}.") from None
        if len(body) > MAX_WORKFLOW:
            raise ComfyError(f"What is sent to ComfyUI is {len(body)} bytes, more than the {MAX_WORKFLOW} allowed.")
        return self._call("POST", path, body, {"Content-Type": "application/json"})

    def _parse(self, path: str, data: bytes, kind: type = dict) -> Any:
        def refuse_constant(name: str) -> Any:
            raise ValueError(name)

        try:
            value = json.loads(data.decode("utf-8"), parse_constant=refuse_constant)
        except (ValueError, RecursionError):
            raise ComfyError(f"The server at {self.address} answered {path} with something that is not JSON. It may not be ComfyUI: check the address and the port.") from None
        if not isinstance(value, kind):
            raise ComfyError(f"The server at {self.address} answered {path} with a {type(value).__name__} where ComfyUI gives a {kind.__name__}. It may not be ComfyUI.")
        return value

    def _get(self, path: str) -> dict:
        status, data = self._call("GET", path)
        if status != 200:
            raise ComfyError(f"The server at {self.address} answered {path} with status {status}, not 200. Is it ComfyUI, and is it a recent version?")
        return self._parse(path, data)

    # ---- the server

    def version(self) -> ServerInfo:
        """The version of ComfyUI and the first device it uses, with its total and free video memory."""
        data = self._get("/system_stats")
        system, devices = data.get("system"), data.get("devices")
        version = _text(system.get("comfyui_version") if isinstance(system, dict) else None, 40)
        if not version or not isinstance(devices, list):
            raise ComfyError(f"The server at {self.address} does not describe itself the way ComfyUI does. Check the address and the port.")
        device = devices[0] if devices and isinstance(devices[0], dict) else None
        if device is None:
            return ServerInfo(version, None, None, None)
        total = _count(device["vram_total"], "its video memory") if "vram_total" in device else None
        free = _count(device["vram_free"], "its free video memory") if "vram_free" in device else None
        return ServerInfo(version, _text(device.get("name"), 200) or None, total, free)

    def queue(self) -> Queue:
        """The jobs that run and wait now. Pending jobs come in the order they will run (the server gives them in no order)."""
        data = self._get("/queue")
        out = []
        for key in ("queue_running", "queue_pending"):
            entries = data.get(key)
            if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
                raise ComfyError(f"The queue of the server at {self.address} is not what ComfyUI gives. It may not be ComfyUI.")
            out.append(sorted((self._queued(entry) for entry in entries), key=lambda job: job.number))
        return Queue(*out)

    def _queued(self, entry: Any) -> QueuedJob:
        number = _number(entry[0]) if isinstance(entry, list) and len(entry) >= 2 else None
        if number is None or not isinstance(entry[1], str) or not 0 < len(entry[1]) <= 200:
            raise ComfyError(f"The queue of the server at {self.address} has an entry that is not a job of ComfyUI. It may not be ComfyUI.")
        extra = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
        mine = extra.get("keepcool") if isinstance(extra.get("keepcool"), dict) else {}
        client = extra.get("client_id")
        ours = isinstance(client, str) and client.startswith(f"keepcool-{self.client}-")
        return QueuedJob(_text(entry[1], 200), number, ours, _text(mine.get("round")) or None, _text(mine.get("project"), 500) or None, _text(mine.get("item")) or None)

    def _history(self, job: str) -> "dict | None":
        """The history entry of a job, or None if the server does not have it."""
        data = self._get(f"/history/{quote(job, safe='')}")
        entry = data.get(job)
        if entry is None:
            return None
        if not isinstance(entry, dict):
            raise ComfyError(f"The history of the server at {self.address} is not what ComfyUI gives. It may not be ComfyUI.")
        return entry

    def _where(self, job: str) -> "tuple[str | None, Any]":
        """Where a job is: ("done", entry), ("running", 0), ("pending", jobs ahead) or (None, None). The history is read first and again
        last, because a job only moves forward: one that finishes between the two reads is in the history the second time."""
        entry = self._history(job)
        if entry is not None:
            return "done", entry
        queue = self.queue()
        for found in queue.running:
            if found.id == job:
                return "running", 0
        for position, found in enumerate(queue.pending):
            if found.id == job:
                return "pending", len(queue.running) + position
        entry = self._history(job)
        return ("done", entry) if entry is not None else (None, None)

    # ---- sending

    def submit(self, workflow: "dict[str, dict]", *, round: str, project: "str | os.PathLike[str]", item: "str | None", job: "str | None" = None, once: bool = False) -> str:
        """Queues a workflow (API format: node id to {"class_type", "inputs", "_meta"}) and returns the id of the job.

        The job carries the round, the project and the item in its extra data, and the round in its client id.
        Refused if the server finds the workflow wrong.

        The id is chosen here and sent with the workflow, because the answer to the request may be lost after the server
        has queued the job. The server does not notice a repeated id: it would queue the job twice, and the second run
        would overwrite the first in its history. So after a lost answer nothing is sent again until the queue and the
        history have been searched for the id; only a job found nowhere is sent again. What can still go wrong: a request
        that the server is still working on when it is looked for, which is queued a moment later, and then twice. The
        wait before looking (settle_s) makes that unlikely, not impossible.

        job is the id to send, for a caller that has written it down before; a new one if not given. With once the workflow is
        sent one time whatever happens, and nothing is looked for: NotSent if it surely did not go out, Refused if the server
        did not accept it, and any other ComfyError if nobody can tell. The id that comes back is the one to follow the job by:
        a server that does not honour the id sent (an older one) answers with its own."""
        self._check_workflow(workflow)
        project = os.fspath(project)
        for name, value in (("round", round), ("project", project)):
            if not isinstance(value, str) or not 0 < len(value) <= 500:
                raise ValueError(f"The {name} of a job is a text of 1 to 500 characters.")
        if item is not None and (not isinstance(item, str) or not 0 < len(item) <= 500):
            raise ValueError("The item of a job is a text of 1 to 500 characters, or None.")
        job = str(uuid.uuid4()) if job is None else _job_id(job)
        kept = re.sub(r"[^A-Za-z0-9._-]", "_", round)[:60]
        payload = {
            "prompt": workflow,
            "prompt_id": job,
            "client_id": f"keepcool-{self.client}-{kept}",
            "extra_data": {"keepcool": {"round": round, "project": project, "item": item}},
        }
        if once:
            return self._accepted(job, *self._post("/prompt", payload), workflow, own_id=True)
        give_up = time.monotonic() + self.down_s
        for attempt in range(3):
            try:
                status, data = self._post("/prompt", payload)
            except Unreachable:
                if self._queued_anyway(job, give_up):
                    self.warnings = []
                    return job
                if attempt == 2 or time.monotonic() > give_up:
                    raise
                continue
            return self._accepted(job, status, data, workflow)
        raise AssertionError("unreachable")

    def _queued_anyway(self, job: str, give_up: float) -> bool:
        """After a request without an answer: true if the server has the job after all. Waits for the server to be reachable, up to give_up."""
        while True:
            time.sleep(self.settle_s)
            try:
                where, _ = self._where(job)
                return where is not None
            except Unreachable:
                if time.monotonic() > give_up:
                    return False
                time.sleep(self.poll_s)

    def finished(self, round: str, item: str) -> "list[str]":
        """The ids of the jobs among the newest RECENT_HISTORY entries of the history of the server that were sent by this client for this round and item, every
        one of them: for a server that does not honour the id that was sent, which has its own for a job that already ended. Fewer entries are asked when they
        are longer than what is read of one answer (SMALLER_PAGES). ComfyError if they cannot be read; TooLarge if even one entry is longer than that.
        """
        last: "TooLarge | None" = None
        for asked in (RECENT_HISTORY, *SMALLER_PAGES):
            try:
                return self._mine(self._get(f"/history?max_items={asked}"), round, item)
            except TooLarge as error:
                last = error
        assert last is not None
        raise last

    def _mine(self, page: dict, round: str, item: str) -> "list[str]":
        """The ids of the jobs of a page of the history that were sent by this client for this round and item."""
        found = []
        for job, entry in page.items():
            prompt = entry.get("prompt") if isinstance(entry, dict) else None
            extra = prompt[3] if isinstance(prompt, list) and len(prompt) > 3 and isinstance(prompt[3], dict) else {}
            mine = extra.get("keepcool") if isinstance(extra.get("keepcool"), dict) else {}
            client = extra.get("client_id")
            if isinstance(job, str) and mine.get("round") == round and mine.get("item") == item and isinstance(client, str) and client.startswith(f"keepcool-{self.client}-"):
                found.append(job)
        return found

    def has(self, job: str) -> "bool | None":
        """Whether the server has a job, in its queue or its history, after the wait that lets a request it is still working on be queued (settle_s): looked for once. None if the queue or the history cannot be read, which is not an answer."""
        time.sleep(self.settle_s)
        try:
            return self._where(job)[0] is not None
        except ComfyError:
            return None

    @staticmethod
    def _check_workflow(workflow: Any) -> None:
        if not isinstance(workflow, dict) or not workflow:
            raise ValueError("A workflow is a dict of node id to node, and not empty.")
        for node_id, node in workflow.items():
            if not isinstance(node_id, str) or not isinstance(node, dict) or not isinstance(node.get("class_type"), str) or not isinstance(node.get("inputs"), dict):
                raise ValueError(f"Node {node_id!r} of the workflow is not {{'class_type': ..., 'inputs': {{...}}}}.")

    def _accepted(self, job: str, status: int, data: bytes, workflow: dict, own_id: bool = False) -> str:
        if status == 400:
            raise self._refusal(self._parse("/prompt", data), workflow)
        if 400 < status < 500:
            raise Rejected(f"The server at {self.address} answered the workflow with status {status}, so it did not accept the job and nothing was queued. Look at the ComfyUI window for the reason.", status)
        if status != 200:
            raise ServerFault(f"The server at {self.address} answered the workflow with status {status}, not 200 or 400. Look at the ComfyUI window for the reason.", status)
        answer = self._parse("/prompt", data)
        if own_id:
            try:
                job = _job_id(answer.get("prompt_id"))
            except ValueError:
                raise ComfyError(f"The server at {self.address} did not say under which id it queued the workflow. It may not be ComfyUI.") from None
        if answer.get("prompt_id") != job:
            raise ComfyError(f"The server at {self.address} queued the workflow under another id than the one sent. It may not be ComfyUI.")
        left_out = answer.get("node_errors")
        self.warnings = [problem.words() for problem in self._problems({}, left_out, workflow)][:_REFUSED_SHOWN] if isinstance(left_out, dict) else []
        return job

    def _refusal(self, answer: dict, workflow: dict) -> Refused:
        error = answer.get("error")
        node_errors = answer.get("node_errors")
        problems = self._problems(error if isinstance(error, dict) else {}, node_errors if isinstance(node_errors, dict) else {}, workflow)
        lead = _text(error.get("message") if isinstance(error, dict) else error, 200) or "no reason given"
        shown = "; ".join(problem.words() for problem in problems[:_REFUSED_SHOWN])
        more = f" (and {len(problems) - _REFUSED_SHOWN} more)" if len(problems) > _REFUSED_SHOWN else ""
        return Refused(f"ComfyUI did not accept the workflow: {lead}." + (f" {shown}{more}." if shown else "") + " Change what it names (a model that is not installed is the usual cause: see available()) and send it again.", problems)

    def _problems(self, error: dict, node_errors: dict, workflow: dict) -> "list[NodeProblem]":
        out = []
        for node_id, found in list(node_errors.items())[:200]:
            if not isinstance(found, dict) or not isinstance(node_id, str):
                continue
            class_type = _text(found.get("class_type"), 100) or None
            title = self._title(workflow, node_id)
            for each in (found.get("errors") if isinstance(found.get("errors"), list) else [])[:50]:
                if not isinstance(each, dict):
                    continue
                extra = each.get("extra_info") if isinstance(each.get("extra_info"), dict) else {}
                message = _text(each.get("message"), 200)
                details = _text(each.get("details"), 300)
                out.append(NodeProblem(_text(node_id, 100), title, class_type, _text(extra.get("input_name"), 100) or None, f"{message}: {details}" if message and details else message or details or "no reason given"))
        if not out and error:
            extra = error.get("extra_info") if isinstance(error.get("extra_info"), dict) else {}
            node_id = _text(extra.get("node_id"), 100) or None
            class_type = _text(extra.get("class_type"), 100) or None
            if node_id or class_type:
                out.append(NodeProblem(node_id, _text(extra.get("node_title"), 100) or class_type, class_type, None, _text(error.get("message"), 300) or "no reason given"))
        return out

    # ---- waiting

    def wait(self, job: str, progress: "Callable[[dict], None] | None" = None, timeout_s: "float | None" = None, poll_s: "float | None" = None) -> str:
        """Waits for a job to finish and returns its id. Asks the history and the queue again and again (see the top of this
        file for why not a web socket). progress, if given, is called after every look with {"state": "pending" or "running", "ahead": jobs in front, "waited_s": ...}.

        Raises Failed if the job failed, Interrupted if it was stopped, Lost if it is nowhere (a restart of the server, or
        somebody cleared the queue or the history; it also happens to a job that was removed from the queue),
        Unreachable if the connection stayed down for down_s seconds, TimedOut after timeout_s.

        A connection that drops for a moment is asked again. A job that has left the queue and is not yet in the history (a
        proxy or an older server may show such a moment, the real one moves a job from the queue to the history in one step)
        has to be found nowhere for lost_polls looks in a row and for lost_s seconds before it is called lost."""
        job = _job_id(job)
        poll_s = self.poll_s if poll_s is None else poll_s
        started = time.monotonic()
        down_since = None
        missing, missing_since = 0, 0.0
        while True:
            attempt = time.monotonic()
            try:
                where, found = self._where(job)
                down_since = None
            except Unreachable:
                down_since = down_since or attempt  # counted from the start of the first attempt that failed: a refused connection can take seconds to be told on some systems
                if time.monotonic() - down_since >= self.down_s:
                    raise Unreachable(f"ComfyUI at {self.address} has not answered for {self.down_s:g} seconds, so the job is not followed any more. It may still be running there. Start ComfyUI again if it stopped, then look at its queue.") from None
                self._sleep_or_time_out(poll_s, started, timeout_s, job)
                continue
            if where == "done":
                return self._outcome(job, found)
            if where is None:
                missing += 1
                missing_since = missing_since or time.monotonic()
                if missing >= self.lost_polls and time.monotonic() - missing_since >= self.lost_s:
                    raise Lost(f"The job {job} is not in the queue or in the history of {self.address}. ComfyUI was probably restarted, or somebody cleared its queue or history, or removed the job. Send the workflow again.")
            else:
                missing, missing_since = 0, 0.0
                if progress is not None:
                    progress({"state": where, "ahead": found, "waited_s": time.monotonic() - started})
            self._sleep_or_time_out(poll_s, started, timeout_s, job)

    @staticmethod
    def _sleep_or_time_out(poll_s: float, started: float, timeout_s: "float | None", job: str) -> None:
        if timeout_s is not None and time.monotonic() - started + poll_s > timeout_s:
            raise TimedOut(f"The job {job} did not finish within {timeout_s:g} seconds. It is still in ComfyUI: wait longer, or cancel it.")
        time.sleep(poll_s)

    def _outcome(self, job: str, entry: dict) -> str:
        status = entry.get("status")
        if not isinstance(status, dict) or not isinstance(status.get("messages"), list):
            raise ComfyError(f"The history of {self.address} has the job {job} without saying how it ended. It may not be ComfyUI.")
        events = {}
        for message in status["messages"][:1000]:
            if isinstance(message, list) and len(message) == 2 and isinstance(message[0], str) and isinstance(message[1], dict):
                events.setdefault(message[0], message[1])
        if "execution_interrupted" in events:
            raise Interrupted(f"The job {job} was stopped while it ran, from ComfyUI or by somebody else. Send it again if it is still wanted.")
        if "execution_error" in events:
            raise self._failure(events["execution_error"], entry)
        if status.get("status_str") == "success" and status.get("completed") is True:
            return job
        raise Failed(f"ComfyUI says the job {job} failed and does not say why. Look at its window.")

    def _failure(self, event: dict, entry: dict) -> Failed:
        node_id = _text(event.get("node_id"), 100) or None
        node_type = _text(event.get("node_type"), 100) or None
        kind = _text(event.get("exception_type"), 200) or None
        message = _text(str(event.get("exception_message") or "").split("\n")[0], 300)
        memory = (kind or "").endswith("OutOfMemoryError") or "out of memory" in message.lower()
        prompt = entry.get("prompt")
        workflow = prompt[2] if isinstance(prompt, list) and len(prompt) > 2 and isinstance(prompt[2], dict) else {}
        title = self._title(workflow, node_id) if node_id else node_type
        where = f"node {node_id} '{title}'" if node_id and title else (f"node {node_id}" if node_id else "a node")
        if memory:
            words = f"ComfyUI ran out of video memory at {where}. Make the picture smaller, or ask for fewer at a time, or free the memory (free()) and try again."
        else:
            words = f"The job failed at {where}: {kind or 'an error'}: {message or 'no message'}. The workflow or one of the models it uses is probably at fault."
        return Failed(words, node_id=node_id, node_title=title, node_type=node_type, exception_type=kind, exception_message=message or None, out_of_memory=memory)

    # ---- what a job saved

    def pictures(self, job: str, *, temp: bool = False) -> "list[Saved]":
        """What the job saved, as (node id, node title, filename, subfolder, type). The previews, which the server keeps
        in its throw-away folder (type "temp", what a Preview node makes), are left out unless temp is true. The sounds
        (the "audio" of a node's outputs) are not here: see sounds()."""
        return self._saved_by(job, temp, "picture")

    def sounds(self, job: str, *, temp: bool = False) -> "list[Saved]":
        """What the job saved as sound: the "audio" entries of the outputs of its nodes, in the same form as pictures(), and only those whose
        file has the extension of a known kind of sound (.flac, .wav, .ogg, .opus or .mp3). Download them with download_sound()."""
        return self._saved_by(job, temp, "sound")

    def _saved_by(self, job: str, temp: bool, noun: str) -> "list[Saved]":
        job = _job_id(job)
        entry = self._history(job)
        if entry is None:
            raise ComfyError(f"The history of {self.address} does not have the job {job} (any more). Its {noun}s cannot be found; send the workflow again.")
        outputs = entry.get("outputs")
        if not isinstance(outputs, dict):
            raise ComfyError(f"The history of {self.address} has the job {job} without its outputs. It may not be ComfyUI.")
        prompt = entry.get("prompt")
        workflow = prompt[2] if isinstance(prompt, list) and len(prompt) > 2 and isinstance(prompt[2], dict) else {}
        out = []
        for node_id in sorted((key for key in outputs if isinstance(key, str)), key=_natural):
            node = outputs[node_id]
            if not isinstance(node, dict):
                continue
            title = self._title(workflow, node_id)
            for key, files in node.items():
                if (key == "audio") != (noun == "sound"):
                    continue
                for each in files if isinstance(files, list) else []:
                    saved = self._saved(node_id, title, each)
                    if saved is not None and (temp or saved.type != "temp") and (noun == "picture" or os.path.splitext(saved.filename)[1].lower() in SOUND_EXTENSIONS):
                        out.append(saved)
        return out

    @staticmethod
    def _title(workflow: dict, node_id: str) -> str:
        node = workflow.get(node_id)
        meta = node.get("_meta") if isinstance(node, dict) else None
        title = _text(meta.get("title"), 100) if isinstance(meta, dict) else ""
        return title or (_text(node.get("class_type"), 100) if isinstance(node, dict) else "") or _text(node_id, 100)

    @staticmethod
    def _saved(node_id: str, title: str, each: Any) -> "Saved | None":
        if not isinstance(each, dict):
            return None
        filename, subfolder, place = each.get("filename"), each.get("subfolder", ""), each.get("type")
        if not isinstance(filename, str) or not filename or len(filename) > 255 or _CONTROL.search(filename) or "/" in filename or "\\" in filename or filename in (".", "..") or not isinstance(subfolder, str) or subfolder.startswith(("/", "\\")) or ".." in re.split(r"[\\/]", subfolder) or not isinstance(subfolder, str) or len(subfolder) > 255 or _CONTROL.search(subfolder) or place not in _PLACES:
            return None
        return Saved(_text(node_id, 100), title, filename, subfolder, place)

    def download(self, picture: "Saved | tuple", into: "str | os.PathLike[str]") -> Path:
        """Fetches a picture into a folder and returns the path of the file. The content must be a picture (PNG, GIF, JPEG or
        WebP, by its first bytes, not by what the server says); the name is made safe and agrees with the content; the file is
        never put outside the folder and never over a file that is already there: it gets (2), (3)... in its name instead."""
        return self._fetch(picture, into, "picture", PICTURE_KINDS, self.max_picture)

    def download_sound(self, sound: "Saved | tuple", into: "str | os.PathLike[str]") -> Path:
        """Fetches a sound into a folder, with the same care as download(): it must be one of the tuples that sounds() gives; its
        extension must be a known one (.flac, .wav, .ogg, .opus, .mp3) and the content must be the kind of sound that the extension says,
        by its first bytes and not by what the server says; no more than max_sound bytes are read; the name is made safe; the file is
        never put outside the folder and never over a file that is already there."""
        return self._fetch(sound, into, "sound", SOUND_KINDS, self.max_sound)

    def _fetch(self, picture: "Saved | tuple", into: "str | os.PathLike[str]", noun: str, allowed: "tuple[str, ...]", limit: int) -> Path:
        if not isinstance(picture, tuple) or len(picture) != 5 or not all(isinstance(part, str) for part in picture):
            raise ValueError(f"A {noun} to download is one of the tuples that {noun}s() gives.")
        _, _, filename, subfolder, place = picture
        if place not in _PLACES:
            raise ValueError(f"A {noun} is of type output, input or temp, not {place!r}.")
        extension = os.path.splitext(filename)[1].lower()
        if noun == "sound" and extension not in SOUND_EXTENSIONS:
            raise ComfyError(f"The file {_text(filename, 100)!r} does not have the extension of a sound ({', '.join(SOUND_EXTENSIONS)}), so it was not fetched.")
        query = urlencode({"filename": filename, "subfolder": subfolder, "type": place})
        status, data = self._call("GET", f"/view?{query}", limit=limit)
        if status != 200:
            raise ComfyError(f"The server at {self.address} does not give {_text(filename, 100)!r} (status {status}). The file may have been deleted from its folder: send the workflow again.")
        kind = pictures.kind_of(data[:2200])
        if kind not in allowed:
            raise ComfyError(f"What the server at {self.address} gave for {_text(filename, 100)!r} is not a {noun} ({'FLAC, WAV, Ogg or MP3' if noun == 'sound' else 'PNG, GIF, JPEG or WebP'}), so it was not saved.")
        if noun == "sound" and extension not in _EXTENSIONS[kind]:
            raise ComfyError(f"The file {_text(filename, 100)!r} says {extension[1:]} and its content is {kind}, so it was not saved.")
        folder = Path(into)
        folder.mkdir(parents=True, exist_ok=True)
        folder = folder.resolve()
        name = safe_name(filename, kind)
        stem, extension = os.path.splitext(name)
        for number in range(1, 10_000):
            target = folder / (name if number == 1 else f"{stem} ({number}){extension}")
            if target.parent != folder:
                raise ComfyError(f"The name of the {noun} would put it outside its folder.")
            try:
                with open(target, "xb") as file:
                    file.write(data)
            except FileExistsError:
                continue
            return target
        raise ComfyError(f"There are too many files called like {name!r} in {folder}.")

    # ---- the rest

    def upload(self, path: "str | os.PathLike[str]") -> str:
        """Sends a file to the input folder of the server and returns the name under which the server has it, with its
        subfolder if it has one ("sub/name.png"), as a node that loads an image wants it. The server never overwrites:
        a file of that name with other content is saved as "name (1).png", so the name that comes back is the one to use."""
        path = Path(path)
        if not path.is_file():
            raise ComfyError(f"{path} is not a file, so it cannot be sent to ComfyUI.")
        if path.stat().st_size > MAX_UPLOAD:
            raise ComfyError(f"{path} is larger than the {MAX_UPLOAD} bytes that are sent to ComfyUI.")
        content = path.read_bytes()
        boundary = "keepcool" + secrets.token_hex(16)
        while boundary.encode() in content:
            boundary = "keepcool" + secrets.token_hex(16)
        name = safe_name(path.name)
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"\r\n\r\n{value}\r\n'.encode() for field_name, value in (("type", "input"), ("overwrite", "false"))]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + content + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        status, data = self._call("POST", "/upload/image", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        if status != 200:
            raise ComfyError(f"The server at {self.address} did not take the file {name!r} (status {status}).")
        answer = self._parse("/upload/image", data)
        saved, subfolder = answer.get("name"), answer.get("subfolder", "")
        if (not isinstance(saved, str) or not saved or len(saved) > 255 or _CONTROL.search(saved) or "/" in saved or "\\" in saved or saved in (".", "..")
                or not isinstance(subfolder, str) or len(subfolder) > 255 or _CONTROL.search(subfolder) or subfolder.startswith(("/", "\\")) or ".." in re.split(r"[\\/]", subfolder)):
            raise ComfyError(f"The server at {self.address} answered the upload with a name that cannot be used. It may not be ComfyUI.")
        return f"{subfolder.replace(chr(92), '/')}/{saved}" if subfolder else saved

    def cancel(self, job: str) -> str:
        """Stops a job and says what was done: REMOVED if it was waiting (any waiting job is removed), INTERRUPTED if it was
        the running one and ours, LEFT_ALONE if it is running but somebody else sent it, NOT_QUEUED if it is not in the queue.

        The running job is interrupted with its id, which the server checks against what it runs: if the job has finished
        by then and another has begun, the other is left alone. Older servers ignore the id and interrupt whatever runs;
        for them the queue is looked at first, so what can still go wrong is only a job that ends in the moments between
        the look and the interrupt, and the next one is stopped instead."""
        job = _job_id(job)
        queue = self.queue()
        for waiting in queue.pending:
            if waiting.id == job:
                status, _ = self._post("/queue", {"delete": [job]})
                if status != 200:
                    raise ComfyError(f"The server at {self.address} did not remove the job from its queue (status {status}).")
                return REMOVED
        for running in queue.running:
            if running.id == job:
                if not running.ours:
                    return LEFT_ALONE
                status, _ = self._post("/interrupt", {"prompt_id": job})
                if status != 200:
                    raise ComfyError(f"The server at {self.address} did not interrupt the job (status {status}).")
                return INTERRUPTED
        return NOT_QUEUED

    def free(self) -> bool:
        """Asks the server to unload its models and free the video memory, if its queue is empty. Says whether it asked: with
        a job running or waiting it does nothing and returns False. The server frees the memory between two jobs, a moment
        after the request, and does not say when it is done."""
        if not self.queue().empty():
            return False
        status, _ = self._post("/free", {"unload_models": True, "free_memory": True})
        if status != 200:
            raise ComfyError(f"The server at {self.address} did not free its memory (status {status}).")
        return True

    def limits(self, class_type: str, input: str) -> "tuple[float | None, float | None]":
        """The least and the most that the server accepts for a number input of a node class, as it declares them (None where it declares none)."""
        if not isinstance(class_type, str) or not class_type or len(class_type) > 200:
            raise ValueError("The class of a node is a short text.")
        data = self._get(f"/object_info/{quote(class_type, safe='')}")
        node = data.get(class_type)
        if not isinstance(node, dict):
            raise ComfyError(f"ComfyUI at {self.address} has no node of the class {_text(class_type, 100)!r}.")
        sections = node.get("input") if isinstance(node.get("input"), dict) else {}
        for section in ("required", "optional"):
            group = sections.get(section)
            spec = group.get(input) if isinstance(group, dict) else None
            if spec is not None:
                options = spec[1] if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict) else {}
                return _number(options.get("min")), _number(options.get("max"))
        raise ComfyError(f"The node {_text(class_type, 100)!r} has no input called {_text(input, 100)!r}.")

    def available(self, class_type: str, input: str) -> "list[str]":
        """The values the server offers for an input of a node class, such as the models of "CheckpointLoaderSimple" for "ckpt_name"."""
        if not isinstance(class_type, str) or not class_type or len(class_type) > 200:
            raise ValueError("The class of a node is a short text.")
        data = self._get(f"/object_info/{quote(class_type, safe='')}")
        node = data.get(class_type)
        if not isinstance(node, dict):
            raise ComfyError(f"ComfyUI at {self.address} has no node of the class {_text(class_type, 100)!r}. A custom node may be missing: install it, restart ComfyUI, and try again.")
        sections = node.get("input") if isinstance(node.get("input"), dict) else {}
        for section in ("required", "optional"):
            group = sections.get(section)
            spec = group.get(input) if isinstance(group, dict) else None
            if spec is None:
                continue
            first = spec[0] if isinstance(spec, list) and spec else None
            if first == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
                first = spec[1].get("options")
            if not isinstance(first, list) or len(first) > MAX_ENTRIES:
                raise ComfyError(f"The input {_text(input, 100)!r} of {_text(class_type, 100)!r} is not a list of choices, so there is nothing to offer for it.")
            return [_text(value, 500) for value in first if isinstance(value, str)]
        raise ComfyError(f"The node {_text(class_type, 100)!r} has no input called {_text(input, 100)!r}.")
