"""Several ComfyUI servers in an order of priority: which one takes a job, and what to do when one goes away.

The machine config (config.json of the .keepcool folder of the user) may list servers, each with a name, in the order in which they
are to be tried:

    "servers": [
      {"name": "desk", "url": "http://127.0.0.1:8188", "start_command": ["python", "main.py"], "load": {"wait_below_free_vram_mb": 4096}},
      {"name": "big", "remote": {"host": "gpu-box", "python": "...", "kc": "...", "port": 8188, "local_port": 8189, "system": "posix"}}
    ]

A server is on this machine ("url", and perhaps "start_command": what the "comfyui" of the config says) or on another one ("remote": what
the "remote" of the config says, with a tunnel port of its own). Each may have its own "load" limits; the "load" of the config is the
default of those that have none. The list is written by the commands of this module (python kc.py servers ...) and, like the "remote",
read from the machine config only, never from a file of a project: the commands and hosts in it are what is run.

A config without the list, with only "comfyui" or only "remote", is exactly one server. It behaves as it always did: nothing here
runs for it but the status and the list, and nothing in it has to be rewritten. The first server added to such a config keeps the old
one in the list, as "comfyui" or "remote", and takes over what KeepCool remembered of it (server.json, tunnel.json).

Which server takes a job. The first in the order for which all of this holds now:

- It answers, or it does not run but can be started (a server that is off and whose machine is reachable is started and used). One whose
  machine does not answer, or that cannot be started, is passed over, and the answer says why.
- It is not busy. Busy is a queue that has jobs of other programs than KeepCool (running or waiting), or a card over the load limits of
  that server. Its own jobs, and those of other KeepCool sessions, never make a server busy, so a round usually stays on one server.
  For a server on another machine the load of the card is asked of KeepCool over there with ssh ("comfy status" says it, with what
  nvidia-smi sees there: the use of the card and the programs on it, which the video memory in /system_stats of ComfyUI does not say). Only if
  nvidia-smi is not there, and the tunnel stands, is the free video memory of /system_stats compared with the limit.
- It has the models that the workflow loads: asked of the server itself, as the check before sending does (a server that is not running
  is asked once it is started, and passed over if it lacks them).
- Its video memory in all is at least what the job needs: the size of the largest model file that the workflow loads, plus 1 GiB, or
  the "vram_gb" of the recipe if it has one, which wins. The size of a model file is the "bytes" that keepcool.json declares for it, or the
  size of the file on this machine. If the size of any file is not known the estimate is unknown, and then no server is passed over for
  memory: the plan says so.

KeepCool does not wait on a busy server when another can take the job. It waits only when every server that could take it is busy, and then
on the first of them in the order. A server that can never take the job (memory, models) is told as such, with the reason, in the plan and
in the answer. The card of a server on this machine is looked at before every job; a server on another machine, which takes a call of ssh, at most every PROBE_EVERY_S seconds.

Servers that KeepCool started are stopped one by one by the rules of server.py and remote.py: only one that KeepCool started, only with
an empty queue, never one that has jobs of somebody else. Each has its own files: server-NAME.json and comfyui-NAME.log for one on this
machine, tunnel-NAME.json and tunnel-NAME.log for the tunnel to one on another. No two servers may share a port of this machine.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import formats, locks, models, recipes, remote, server, setup
from . import comfy
from .comfy import Comfy, ComfyError
from .server import ServerError

_MIB = 1024 * 1024

#: How old what was learned of a server may be before it is looked at again, in seconds: asking a server on another machine takes a call of ssh.
PROBE_EVERY_S = 30.0

#: What a job needs on top of its largest model file, in MiB: the room for the work itself.
HEADROOM_MB = 1024.0

#: The first port of this machine that a tunnel is given when the person does not say one.
FIRST_TUNNEL_PORT = 8189


class NoServer(ServerError):
    """No server of the list can take the job now. The message says, for each, why. permanent is true when none ever can (memory, models): waiting does not help."""

    def __init__(self, message: str, *, permanent: bool = False, reasons: "dict[str, str] | None" = None) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.reasons = reasons or {}


@dataclass(frozen=True)
class Member:
    """One server of the list, as the machine config says it. legacy: the one server of a config that has no list (it keeps the file names of before)."""

    name: str
    position: int
    kind: str  # "local" or "remote"
    address: str
    start_command: "tuple[str, ...] | None"
    remote: "remote.Remote | None"
    wait_above_gpu_percent: float
    wait_below_free_vram_mb: float
    legacy: bool = False
    before: bool = False  # the server that the config named before it had a list: a job that names no server was sent to it

    def settings(self) -> server.Settings:
        """What server.py needs to start, ask and stop it: the address, the start command, the limits and the files that remember it."""
        return server.Settings(
            address=self.address,
            start_command=list(self.start_command) if self.start_command else None,
            wait_above_gpu_percent=self.wait_above_gpu_percent,
            wait_below_free_vram_mb=self.wait_below_free_vram_mb,
            record=server.RECORD if self.legacy else f"server-{self.name}.json",
            log=server.LOG if self.legacy else f"comfyui-{self.name}.log",
        )

    def as_dict(self) -> dict:
        found: dict = {"position": self.position, "name": self.name, "kind": self.kind, "address": self.address}
        if self.remote is not None:
            found["remote"] = {"host": self.remote.host, "system": self.remote.system, "port": self.remote.port, "local_port": self.remote.local_port}
        else:
            found["start_command"] = list(self.start_command) if self.start_command else None
        found["load"] = {"wait_above_gpu_percent": self.wait_above_gpu_percent, "wait_below_free_vram_mb": self.wait_below_free_vram_mb}
        return found


# The list


def _document(home: "str | Path | None") -> dict:
    return setup._read_machine(server._home(home)) or {}


def configured(home: "str | Path | None" = None) -> bool:
    """Whether the machine config has a list of servers. Without one it names exactly one server, and nothing of this module is in the way."""
    return bool(_document(home).get("servers"))


def members(home: "str | Path | None" = None) -> "list[Member]":
    """The servers in their order of priority: those of the list, or the one that a config without a list names. A config that is not sound is a FormatError."""
    home = server._home(home)
    document = _document(home)
    defaults = {name: (document.get("load") or {}).get(name, default) for name, default in server.DEFAULT_LIMITS.items()}
    found: "list[Member]" = []
    for position, entry in enumerate(document.get("servers") or [], 1):
        limits = {**defaults, **(entry.get("load") or {})}
        if "remote" in entry:
            there = entry["remote"]
            tunnel = remote.Remote(there["host"], there["python"], there["kc"], there.get("port", 8188), there.get("local_port", 8188), there.get("ssh"), there.get("system", "windows"), entry["name"])
            found.append(Member(entry["name"], position, "remote", tunnel.address, None, tunnel, **limits, before=entry.get("before") is True))
        else:
            try:
                address = Comfy._check_address(entry["url"], False)[0]
            except ComfyError as error:
                raise ServerError(f'the server "{entry["name"]}" of the machine config: {error}') from None
            command = tuple(entry["start_command"]) if entry.get("start_command") else None
            found.append(Member(entry["name"], position, "local", address, command, None, **limits, before=entry.get("before") is True))
    if found:
        return found
    if remote.in_use(home):
        there = remote.settings(home)
        assert there is not None
        return [Member("remote", 1, "remote", there.address, None, there, **defaults, legacy=True)]
    config = server.settings(home)
    return [Member("comfyui", 1, "local", config.address, tuple(config.start_command) if config.start_command else None, None, config.wait_above_gpu_percent, config.wait_below_free_vram_mb, legacy=True)]


def member(home: "str | Path | None", name: str) -> "Member | None":
    return next((one for one in members(home) if one.name == name), None)


def _need(home: "str | Path | None", name: str) -> Member:
    found = member(home, name)
    if found is None:
        raise ServerError(f'There is no server called "{name}". The servers are: {", ".join(one.name for one in members(home))}. python kc.py servers list says more.')
    return found


def listing(home: "str | Path | None" = None) -> dict:
    """The servers in order, and whether they are a list that was written (configured) or the one server of a config that has none."""
    return {"configured": configured(home), "servers": [one.as_dict() for one in members(home)]}


def _edit(home: "str | Path | None", change: "Callable[[dict], dict]") -> dict:
    """Reads the machine config with its lock held, lets change give the document to write, and writes it: a document that is not sound is a FormatError and nothing is written."""
    home = server._home(home)
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    try:
        with locks.alone(path):
            document = setup._read_machine(home) or {}
            changed = change(document)
            formats.write(path, "machine", changed)
    except TimeoutError as error:
        raise ServerError(str(error)) from None
    return changed


def _legacy_entry(document: dict) -> "dict | None":
    """The one server of a config that has no list, written as an entry of the list; None if the config names none (it says nothing of ComfyUI)."""
    there = document.get("remote")
    comfyui = document.get("comfyui") or {}
    if not isinstance(there, dict) and not (comfyui.get("url") or comfyui.get("start_command")):
        return None
    if isinstance(there, dict):
        try:
            port = Comfy._check_address(comfyui.get("url") or server.DEFAULT_ADDRESS, False)[2]
        except ComfyError:
            port = None
        if port == there.get("local_port", 8188):
            return {"name": "remote", "remote": dict(there)}
    entry: dict = {"name": "comfyui", "url": comfyui.get("url") or server.DEFAULT_ADDRESS}
    if comfyui.get("start_command"):
        entry["start_command"] = list(comfyui["start_command"])
    return entry


def _carry_over(home: Path, name: str, kind: str) -> "list[tuple[Path, Path]]":
    """What KeepCool remembered of the server that the config named before the list (the process it started, the tunnel it opened) is now the record of that server of the list.

    Each record is moved with its own lock held. If one cannot be moved (a program holds the file, say) the ones already moved are put back and ServerError says why:
    the list would otherwise name a record that is not there, and KeepCool would forget a server that it started. Returns what was moved, so that it can be put back.
    """
    moved: "list[tuple[Path, Path]]" = []
    for old, new in (("server.json", f"server-{name}.json"), ("tunnel.json", f"tunnel-{name}.json")):
        if (kind == "remote") == old.startswith("server") or not (home / old).is_file():
            continue
        try:
            with locks.alone(home / old):
                if (home / new).exists():
                    raise ServerError(f"{home / new} is there already, so {home / old} cannot be moved to it.")
                os.replace(home / old, home / new)
            moved.append((home / old, home / new))
        except (OSError, TimeoutError, ServerError) as error:
            _put_back(moved)
            raise ServerError(f"The server of the config of before cannot be put in the list: what KeepCool remembers of it ({old}) could not be moved ({error}). Nothing was changed; close what holds the file, or stop that server, and try again.") from None
    return moved


def _put_back(moved: "list[tuple[Path, Path]]") -> None:
    for old, new in reversed(moved):
        with contextlib.suppress(OSError):
            os.replace(new, old)


def _free_port(entries: "list[dict]") -> int:
    taken = {formats.server_port(entry) for entry in entries}
    port = FIRST_TUNNEL_PORT
    while port in taken:
        port += 1
    return port


def add(
    home: "str | Path | None" = None,
    name: str = "",
    *,
    address: "str | None" = None,
    start_command: "list[str] | None" = None,
    host: "str | None" = None,
    python: "str | None" = None,
    kc: "str | None" = None,
    port: int = 8188,
    local_port: "int | None" = None,
    ssh: "str | None" = None,
    system: str = "windows",
    wait_above_gpu_percent: "float | None" = None,
    wait_below_free_vram_mb: "float | None" = None,
    position: "int | None" = None,
    before: "bool | None" = None,
) -> dict:
    """Adds a server to the list, at the end or at a position (from 1). With an address it is on this machine, with a host it is on another one.

    before marks it as the server that the config named before the list, which the jobs that were sent before it (and name no server) are looked for on: for a server that
    was taken out of the list while such jobs were still open and is put back. None (the default) marks it by itself when no server of the list is marked and KeepCool
    still has a record of a server of this name (server-NAME.json or tunnel-NAME.json); False never marks it.

    The config of before, which named one server, is kept as the first of the list. A server on another machine that is given no local port
    gets the first one that no server of the list uses. Whatever is not sound (a name, a port that is shared, a limit) is a FormatError and nothing is written.
    """
    if (address is None) == (host is None):
        raise ServerError("A server is on this machine (--address, and perhaps --start-command) or on another one (--host, --python and --kc): give one of the two.")
    if host is not None and (python is None or kc is None):
        raise ServerError("A server on another machine needs --host, --python (its Python there) and --kc (its kc.py there).")
    if host is None and (python or kc or ssh or local_port is not None):
        raise ServerError("--python, --kc, --ssh and --local-port are for a server on another machine (--host).")
    if address is not None:
        try:
            address = Comfy._check_address(address, False)[0]  # one of this machine: ComfyUI has no password, so another machine is reached with a tunnel
        except ComfyError as error:
            raise ServerError(str(error)) from None
    elif start_command is not None:
        raise ServerError("A server on another machine has no start command here: KeepCool over there starts it.")
    limits = {key: value for key, value in (("wait_above_gpu_percent", wait_above_gpu_percent), ("wait_below_free_vram_mb", wait_below_free_vram_mb)) if value is not None}
    home_path = server._home(home)
    converted: "list[str]" = []
    marked: "list[str]" = []
    moved: "list[tuple[Path, Path]]" = []

    def change(document: dict) -> dict:
        entries = [dict(one) for one in document.get("servers") or []]
        if not entries and (old := _legacy_entry(document)) is not None:
            old["before"] = True  # its jobs, sent before the list, are looked for on it and on no other
            entries = [old]
            converted.append(old["name"])
        if any(one["name"].casefold() == name.casefold() for one in entries):
            raise ServerError(f'There is a server called "{name}" already: names are the same whatever their case.')
        entry: dict = {"name": name}
        if address is not None:
            entry["url"] = address
            if start_command:
                entry["start_command"] = list(start_command)
        else:
            entry["remote"] = {"host": host, "python": python, "kc": kc, "port": port, "local_port": local_port if local_port is not None else _free_port(entries), "system": system, **({"ssh": ssh} if ssh is not None else {})}
        if limits:
            entry["load"] = limits
        if before is True and any(one.get("before") for one in entries):
            raise ServerError(f'The server "{next(one["name"] for one in entries if one.get("before"))}" is the one of before the list already: only one server was.')
        remembered = any((home_path / each).is_file() for each in (f"server-{name}.json", f"tunnel-{name}.json"))
        if before is True or (before is None and remembered and not any(one.get("before") for one in entries)):
            entry["before"] = True  # its jobs, sent before the list, are looked for on it and on no other
            marked.append(name)
        at = len(entries) if position is None else position - 1
        if not 0 <= at <= len(entries):
            raise ServerError(f"The position must be from 1 to {len(entries) + 1}, found {position}.")
        entries.insert(at, entry)
        if converted:
            old = next(one for one in entries if one.get("before"))
            moved.extend(_carry_over(home_path, old["name"], "remote" if "remote" in old else "local"))
        return {**document, "servers": entries}

    try:
        _edit(home, change)
    except BaseException:
        _put_back(moved)  # the config was not written: what was moved goes back
        raise
    result = listing(home)
    if converted:
        order = ", ".join(f'{one["name"]} ({one["position"]})' for one in result["servers"])
        result["notes"] = [f'The server that the config named before is in the list as "{converted[0]}", and the jobs that were sent to it before the list are looked for there. The order is now: {order}.']
    if marked:
        result["notes"] = [*result.get("notes", []), f'"{marked[0]}" is marked as the server that the config named before the list: the jobs that were sent before it are looked for there.']
    return result


def remove(home: "str | Path | None" = None, name: str = "") -> dict:
    """Takes a server out of the list. A server that KeepCool started and that still runs is not forgotten: stop it first. The last one leaves the list, and the config goes back to naming one server."""
    found = _need(home, name)
    if configured(home) is False:
        raise ServerError("The config has no list of servers: there is nothing to take one out of.")
    if _started_and_alive(server._home(home), found):
        raise ServerError(f'KeepCool started the server "{name}" and it still runs: stop it first with python kc.py servers stop {name}, or it would be left running and forgotten.')

    def change(document: dict) -> dict:
        entries = [one for one in document["servers"] if one["name"] != name]
        changed = {key: value for key, value in document.items() if key != "servers"}
        if entries:
            changed["servers"] = entries
        return changed

    _edit(home, change)
    result = listing(home)
    if not result["configured"]:
        result["notes"] = ['That was the last server of the list: the config names one server again, with its "comfyui" or its "remote" (which may not be the one that was taken out).']
    return result


def move(home: "str | Path | None" = None, name: str = "", to: int = 1) -> dict:
    """Moves a server to another place of the order (from 1)."""
    _need(home, name)
    if not configured(home):
        raise ServerError("The config has no list of servers, so there is no order to change. python kc.py servers add writes the list.")

    def change(document: dict) -> dict:
        entries = list(document["servers"])
        if not 1 <= to <= len(entries):
            raise ServerError(f"The place must be from 1 to {len(entries)}, found {to}.")
        entry = next(one for one in entries if one["name"] == name)
        entries.remove(entry)
        entries.insert(to - 1, entry)
        return {**document, "servers": entries}

    _edit(home, change)
    return listing(home)


def _started_and_alive(home: Path, one: Member) -> bool:
    """Whether KeepCool started a server for this entry (or opened a tunnel to it) whose process is still there."""
    names = [(one.settings().record, server.read_record)]
    if one.remote is not None:
        names.append((one.remote.record_file, remote._read_record))
    for file_name, reader in names:
        try:
            record = reader(home, file_name)
        except (formats.FormatError, OSError):
            continue
        if record is not None and server.is_alive(record):
            return True
    return False


# How a server is now


@dataclass
class Probe:
    """How a server is now, as far as it can be told without starting it."""

    member: Member
    reachable: bool = True  # its machine answers (always for one on this machine)
    running: bool = False  # ComfyUI answers
    can_start: bool = False
    problem: "str | None" = None  # why it cannot be used at all
    busy: "str | None" = None
    vram_total_mb: "float | None" = None
    vram_free_mb: "float | None" = None
    queue: "dict | None" = None
    started_by_keepcool: bool = False
    version: "str | None" = None
    device: "str | None" = None
    load: "dict | None" = None
    asked_at: float = field(default_factory=time.monotonic)

    @property
    def state(self) -> str:
        if not self.reachable:
            return "does not answer"
        if self.running:
            return "answers"
        return "not running, can be started" if self.can_start else "not running, cannot be started"

    def as_dict(self) -> dict:
        return {
            **self.member.as_dict(),
            "state": self.state,
            "answers": self.running,
            "reachable": self.reachable,
            "can_start": self.can_start,
            "started_by_keepcool": self.started_by_keepcool,
            "busy": self.busy is not None,
            "busy_because": self.busy,
            "problem": self.problem,
            "version": self.version,
            "device": self.device,
            "vram_total_mb": None if self.vram_total_mb is None else round(self.vram_total_mb),
            "vram_free_mb": None if self.vram_free_mb is None else round(self.vram_free_mb),
            "queue": self.queue,
            "load": self.load,
        }


def _busy_reasons(queue: "dict | None", load: server.Load, limits: server.Settings) -> "str | None":
    reasons = []
    others = queue.get("others") if isinstance(queue, dict) else 0
    if isinstance(others, int) and others > 0:
        reasons.append(f"its queue has {others} job{'' if others == 1 else 's'} of other programs")
    if (why := load.busy_because(limits)) is not None:
        reasons.append(why)
    return "; ".join(reasons) or None


def _probe_local(home: Path, one: Member, probe: Probe) -> None:
    config = one.settings()
    try:
        comfy_client = server._comfy(config.address)
        info = server._answering(comfy_client)
    except ServerError as error:
        probe.problem = str(error)
        return
    record = server.read_record(home, config.record)
    probe.started_by_keepcool = bool(record) and record["address"] == config.address and server.is_alive(record)
    if info is not None:
        probe.running, probe.version, probe.device = True, info.version, info.device
        if info.vram_total:
            probe.vram_total_mb = info.vram_total / _MIB
            probe.vram_free_mb = None if info.vram_free is None else info.vram_free / _MIB
        try:
            probe.queue = server._queue_counts(comfy_client)
        except ComfyError as error:
            probe.problem = f"its queue could not be read: {error}"
    else:
        try:
            server._plan(config)
            probe.can_start = True
        except ServerError as error:
            probe.problem = f"it does not run and cannot be started: {error}"
    card = server.load(home, config)
    probe.load = card.as_dict()
    if probe.vram_total_mb is None and card.known:
        probe.vram_total_mb, probe.vram_free_mb = card.total_mb, card.free_for_comfyui_mb
    probe.busy = _busy_reasons(probe.queue, card, config)


def _probe_remote(home: Path, one: Member, probe: Probe) -> None:
    tunnel = one.remote
    assert tunnel is not None
    try:
        there = remote._kc(tunnel, ["comfy", "status"])
    except remote.RemoteError as error:
        probe.reachable, probe.problem = False, f"its machine does not answer: {error}"
        return
    if not isinstance(there, dict):
        probe.reachable, probe.problem = False, f"kc.py on {tunnel.host} said something that is not a status"
        return
    probe.can_start = True  # the machine answers, and its KeepCool starts the server; if that fails it is found out then
    probe.running = there.get("running") is True
    probe.started_by_keepcool = there.get("started_by_keepcool") is True
    probe.version = there.get("version") if isinstance(there.get("version"), str) else None
    probe.device = there.get("device") if isinstance(there.get("device"), str) else None
    probe.queue = there.get("queue") if isinstance(there.get("queue"), dict) else None
    card = server.Load.from_dict(there["load"]) if isinstance(there.get("load"), dict) else server.Load(False, "the other machine did not say how the card is")
    probe.load = card.as_dict()
    limits = one.settings()
    if card.known:
        probe.vram_total_mb, probe.vram_free_mb = card.total_mb, card.free_for_comfyui_mb
        probe.busy = _busy_reasons(probe.queue, card, limits)
        return
    probe.busy = _busy_reasons(probe.queue, card, limits)
    if probe.running and remote._ours(home, tunnel) is not None:  # no nvidia-smi over there: what ComfyUI says of its own card, through the tunnel
        stats = server.free_for_comfyui_mb(Comfy(tunnel.address, request_s=remote.ASK_S))
        if stats is None:
            return
        probe.vram_total_mb, probe.vram_free_mb = stats
        if limits.wait_below_free_vram_mb and probe.vram_free_mb < limits.wait_below_free_vram_mb:
            more = f"only {probe.vram_free_mb:.0f} MiB of video memory are free for ComfyUI, and it needs {limits.wait_below_free_vram_mb:g}"
            probe.busy = f"{probe.busy}; {more}" if probe.busy else more


def probe(home: "str | Path | None", one: Member) -> Probe:
    """How a server is now. Nothing is started, and nothing is raised for what is wrong with the server: it is in the answer."""
    home = server._home(home)
    found = Probe(one)
    try:
        (_probe_remote if one.kind == "remote" else _probe_local)(home, one, found)
    except (ServerError, ComfyError, formats.FormatError, OSError) as error:
        found.problem = found.problem or str(error)
    found.asked_at = time.monotonic()
    return found


def status(home: "str | Path | None" = None, name: "str | None" = None) -> dict:
    """Every server in order (or the one named) with: whether it answers, whether it is busy and why, its video memory and KeepCool's own jobs in its queue."""
    home = server._home(home)
    chosen = [_need(home, name)] if name else members(home)
    return {"configured": configured(home), "servers": [probe(home, one).as_dict() for one in chosen]}


# What a job needs, and which server can take it


@dataclass(frozen=True)
class Need:
    """The video memory that a job needs in MiB, where the number comes from ("recipe", "models", or "unknown" with the reason), and the model file that sets it."""

    mb: "float | None" = None
    source: str = "unknown"
    largest: "str | None" = None
    why_unknown: "str | None" = None

    def as_dict(self) -> dict:
        return {"needed_mb": None if self.mb is None else round(self.mb), "source": self.source, "largest_model": self.largest, "why_unknown": self.why_unknown}


UNKNOWN = Need(None, "unknown", None, "nothing is known of what the job loads")


def _same_name(wanted: str, declared: str, folder: "str | None") -> bool:
    wanted = wanted.replace("\\", "/")
    return wanted in (declared, f"{folder}/{declared}" if folder else declared) or wanted.rsplit("/", 1)[-1] == declared


def model_sizes(root: Path, names: "list[str]", home: "str | Path | None" = None, models_folder: "str | Path | None" = None) -> "dict[str, int | None]":
    """The size in bytes of each model file that a workflow names, None where it is not known.

    Known from keepcool.json, which declares the bytes of the models it lists, or else from the file in the models folder of this machine, if it is there.
    """
    declared: "list[tuple[str, str | None, int]]" = []
    try:
        for entry in formats.read(root / "keepcool" / "keepcool.json", "config").get("models", []):
            if isinstance(entry, dict) and isinstance(entry.get("file"), str) and type(entry.get("bytes")) is int and entry["bytes"] > 0:
                declared.append((entry["file"], entry.get("folder") if isinstance(entry.get("folder"), str) else None, entry["bytes"]))
    except (OSError, formats.FormatError):
        pass
    try:
        folder: "Path | None" = models._models_folder(Path(home) if home is not None else server._home(None), models_folder)
    except (models.ModelsError, OSError):
        folder = None
    sizes: "dict[str, int | None]" = {}
    for name in dict.fromkeys(names):
        sizes[name] = next((size for file_name, kept_in, size in declared if _same_name(name, file_name, kept_in)), None)
        if sizes[name] is None and folder is not None:
            with contextlib.suppress(OSError, ValueError):
                where = models._place_of(name, {}, folder)
                if where is not None and where[0].is_file():
                    sizes[name] = where[0].stat().st_size
    return sizes


def need_of(root: Path, job: dict, recipe: "dict | None", home: "str | Path | None" = None, models_folder: "str | Path | None" = None) -> Need:
    """What a job needs of the video memory of a server: the "vram_gb" of the recipe if it says one, else the largest model file it loads plus 1 GiB, else nothing is known."""
    if recipe is not None and "vram_gb" in recipe:
        return Need(recipe["vram_gb"] * 1024.0, "recipe", None)
    names = list(job.get("models") or [])
    if not names:
        return Need(None, "unknown", None, "the workflow loads no model file that KeepCool can see, and the recipe has no vram_gb")
    sizes = model_sizes(root, names, home, models_folder)
    unknown = [name for name, size in sizes.items() if size is None]
    if unknown:
        return Need(None, "unknown", None, f"the size of {unknown[0]} is not known (declare its bytes in keepcool.json, or give the recipe a vram_gb)")
    largest = max(sizes, key=lambda name: sizes[name] or 0)
    return Need((sizes[largest] or 0) / _MIB + HEADROOM_MB, "models", largest)


@dataclass(frozen=True)
class Verdict:
    """Whether a server can take a job now: "takes", "busy" (it could, but it is busy), "never" (memory or models: waiting does not help) or "down" (it cannot be used now)."""

    name: str
    state: str
    why: "str | None" = None


def judge(found: Probe, need: Need, models_problem: "str | None" = None, lost: "str | None" = None) -> Verdict:
    """The verdict on one server for one job. A server that cannot be used is judged first, since nothing else is known of it."""
    name = found.member.name
    if lost is not None:
        return Verdict(name, "down", lost)
    if not found.reachable or (not found.running and not found.can_start):
        return Verdict(name, "down", found.problem or "it does not answer")
    if models_problem:
        return Verdict(name, "never", models_problem)
    if need.mb is not None and found.vram_total_mb is not None and need.mb > found.vram_total_mb:
        how = "the recipe says vram_gb" if need.source == "recipe" else f"{need.largest}, the largest model file, and 1 GiB"
        return Verdict(name, "never", f"the job needs about {need.mb / 1024:.1f} GiB of video memory ({how}), and its card has {found.vram_total_mb / 1024:.1f} GiB")
    if found.busy:
        return Verdict(name, "busy", found.busy)
    return Verdict(name, "takes")


def first_to_take(verdicts: "list[Verdict]") -> "tuple[Verdict | None, bool]":
    """The server a job goes to, and whether it has to wait for it: the first that takes it, else the first that would take it if it were not busy."""
    for state, waits in (("takes", False), ("busy", True)):
        found = next((one for one in verdicts if one.state == state), None)
        if found is not None:
            return found, waits
    return None, False


def _reasons(verdicts: "list[Verdict]") -> "dict[str, str]":
    return {one.name: one.why or one.state for one in verdicts if one.state != "takes"}


def _models_problem(root: Path, recipe: str, address: str) -> "str | None":
    """What the server at this address lacks of what the recipe loads (models, samplers, nodes), in one text; None if it lacks nothing."""
    problems = recipes.check(root, recipe, address, raise_down=True)["problems"]  # comfy.Unreachable if the server does not answer: that says nothing of its models
    return " | ".join(problems) or None


def _models_of(home: Path, root: Path, recipe: str, found: Probe) -> "str | None":
    """What a server that answers lacks of the models of the recipe; None if nothing, or if it cannot be asked (it does not run, or its tunnel is not open): it is asked once it is started."""
    if not found.running:
        return None
    one = found.member
    if one.remote is not None and remote._ours(home, one.remote) is None:
        return None
    return _models_problem(root, recipe, one.address)


def describe(home: "str | Path | None", root: Path, recipe: str, jobs: "list[dict]", models_folder: "str | Path | None" = None) -> dict:
    """For the jobs of a plan: which server would take each of them now, and why the others would not. Nothing is started and nothing is sent.

    A job goes where it would go if it were sent now (see the top of the module). "takes" lists the items of each server, "waits" those that would wait for it
    because every server that could take them is busy, and "why_not" what is wrong with it for the jobs that it does not take for a reason of its own.
    """
    home = server._home(home)
    found = [probe(home, one) for one in members(home)]
    problems: "dict[str, str | None]" = {}
    late: "dict[str, str]" = {}
    for one in found:
        try:
            problems[one.member.name] = _models_of(home, root, recipe, one)
        except comfy.Unreachable as error:  # it answered a moment ago and does not now: it may answer later, which is not the same as lacking the models
            problems[one.member.name] = None
            late[one.member.name] = f"its models could not be asked, so it is tried again later: {error}"
    try:
        document = recipes.load_recipe(root, recipe)[0]
    except (recipes.RecipeError, OSError, formats.FormatError):
        document = None
    each: "dict[str, dict]" = {one.member.name: {**one.as_dict(), "takes": [], "waits": [], "why_not": {}} for one in found}
    unplaced: "list[dict]" = []
    memory: "dict[tuple, dict]" = {}
    notes: "list[str]" = []
    for job in jobs:
        need = need_of(root, job, document, home, models_folder)
        key = (need.mb, need.source, need.largest, need.why_unknown)
        memory.setdefault(key, {**need.as_dict(), "jobs": 0})["jobs"] += 1
        if need.mb is None and need.why_unknown not in notes:
            notes.append(f"The video memory that the jobs need is not known ({need.why_unknown}), so no server is passed over for memory.")
        verdicts = [judge(one, need, problems[one.member.name], late.get(one.member.name)) for one in found]
        chosen, waits = first_to_take(verdicts)
        for verdict in verdicts:
            if verdict.state != "takes" and verdict is not chosen:
                each[verdict.name]["why_not"][verdict.why or verdict.state] = verdict.state
        if chosen is None:
            unplaced.append({"item": job["item"], "why": _reasons(verdicts)})
        else:
            each[chosen.name]["waits" if waits else "takes"].append(job["item"])
    for one in each.values():
        one["why_not"] = [{"why": why, "kind": kind} for why, kind in one["why_not"].items()]
    return {"order": [one.member.name for one in found], "each": list(each.values()), "unplaced": unplaced, "memory": list(memory.values()), "notes": notes}


# The run: choosing a server for each job, and connecting to it


def new_client(address: str, name: "str | None") -> Comfy:
    """A client of the server at this address, whose jobs carry the name of the plan. Tests give this a client with short waits."""
    return Comfy(address, client=name) if name else Comfy(address)


class _Skip(Exception):
    """A server that was to be used cannot be: the message says why."""


@dataclass
class Chosen:
    """The server a job goes to now, and its client."""

    member: Member
    client: Comfy
    started: "dict | None" = None  # what to remember of it if this run started it


class Pool:
    """The servers of the list as one run uses them: probed now and then, started when needed, given up on when they go away.

    recipe is the one whose models the servers are asked for (with root); None for a use that has no recipe (a correction of one picture).
    token marks the servers this run started, as the state of the run does for the one server of before. say tells the person what was passed over.
    """

    def __init__(
        self,
        home: "str | Path | None",
        root: "Path | None",
        recipe: "str | None",
        client_name: "str | None",
        say: "Callable[[str], None]",
        *,
        token: "str | None" = None,
        probe_every_s: "float | None" = None,
        wait_s: float = server.LOAD_WAIT_S,
        poll_s: float = server.LOAD_POLL_S,
        start_wait_s: float = server.START_WAIT_S,
        retry_down_s: "float | None" = None,
        sleep: "Callable[[float], None]" = time.sleep,
        clock: "Callable[[], float]" = time.monotonic,
    ) -> None:
        self.home, self.root, self.recipe, self.client_name, self.say, self.token = server._home(home), root, recipe, client_name, say, token
        self.probe_every_s = PROBE_EVERY_S if probe_every_s is None else probe_every_s
        self.wait_s, self.poll_s, self.start_wait_s, self.sleep, self.clock = wait_s, poll_s, start_wait_s, sleep, clock
        self.retry_down_s = PROBE_EVERY_S if retry_down_s is None else retry_down_s
        self.members = members(self.home)
        self.clients: "dict[str, Comfy]" = {}
        self.started: "dict[str, dict]" = {}  # the servers this run started, with what to remember of them
        self.down: "dict[str, tuple[str, float]]" = {}  # the servers given up on, with why and when: a server that failed is tried again after retry_down_s, so a passing failure does not last for the run
        self.passed_over: "list[dict]" = []
        self._probes: "dict[str, Probe]" = {}
        self._models: "dict[str, str | None]" = {}
        self._told: "set[tuple[str, str]]" = set()
        self._recipe: "dict | None" = None
        self._needs: "dict[tuple, Need]" = {}

    # What a job needs

    def need_for(self, job: dict) -> Need:
        if self.root is None:
            return UNKNOWN
        if self._recipe is None and self.recipe is not None:
            with contextlib.suppress(recipes.RecipeError, OSError, formats.FormatError):
                self._recipe = recipes.load_recipe(self.root, self.recipe)[0]
        key = tuple(job.get("models") or [])
        if key not in self._needs:
            self._needs[key] = need_of(self.root, job, self._recipe, self.home)
        return self._needs[key]

    # What is known of the servers

    def before_name(self) -> "str | None":
        """The server that the config named before it had a list, which a job that names no server was sent to; None if the list does not say."""
        return next((one.name for one in self.members if one.before), None)

    def find(self, name: "str | None") -> "Member | None":
        return next((one for one in self.members if one.name == name), None)

    def probe(self, one: Member, fresh: bool = False) -> Probe:
        found = self._probes.get(one.name)
        if found is None or fresh or self.clock() - found.asked_at >= self.probe_every_s:
            found = self._probes[one.name] = probe(self.home, one)
            found.asked_at = self.clock()
        return found

    def _down_reason(self, name: str) -> "str | None":
        """Why a server is given up on now, None if it is not or if it is time to try it again."""
        found = self.down.get(name)
        if found is None:
            return None
        if self.clock() - found[1] >= self.retry_down_s:
            del self.down[name]
            return None
        return found[0]

    def _models_problem(self, found: Probe) -> "str | None":
        """What this server lacks of the models of the recipe. It is asked once, when it answers (and, for one on another machine, when its tunnel is open): models do not come and go in the middle of a run.

        What the server says is kept. A network error is not an answer: comfy.Unreachable is raised, and nothing is kept.
        """
        name = found.member.name
        if name in self._models or self.root is None or self.recipe is None or not found.running:
            return self._models.get(name)
        if found.member.remote is not None and remote._ours(self.home, found.member.remote) is None:
            return None
        self._models[name] = _models_problem(self.root, self.recipe, found.member.address)
        return self._models[name]

    def verdicts(self, need: Need, fresh: bool = False, failed: "dict[str, str] | None" = None) -> "list[Verdict]":
        """The verdicts on the servers in their order, as far as the first that takes the job: the servers after it are not asked (for one on another machine that is a call of ssh).

        failed is what one choose() has found out already: a server that failed in this call stays down for all of it, however long the failure took, so that each server is tried at most once.
        """
        found: "list[Verdict]" = []
        for one in self.members:
            now = self.probe(one, fresh or one.kind == "local")  # the card of this machine is looked at before every job: a program that began to use it is not given work on top
            try:
                down = (failed or {}).get(one.name) or self._down_reason(one.name)
                verdict = judge(now, need, None if down else self._models_problem(now), down)  # a server that is down is not asked about its models again: that is what may have timed out
            except comfy.Unreachable as error:
                why = f"its models could not be asked, so it is tried again later: {error}"
                self.down[one.name] = (why, self.clock())  # remembered, so that the next job does not wait for the same timeout again
                if failed is not None:
                    failed[one.name] = why
                verdict = Verdict(one.name, "down", why)
            found.append(verdict)
            if verdict.state == "takes":
                break
        return found

    def mark_down(self, name: str, why: str) -> None:
        """Gives a server up for the rest of the run: it went away, or it could not be started."""
        self.down[name] = (why, self.clock())
        self.clients.pop(name, None)
        self._note(name, why)

    def _note(self, name: str, why: str) -> None:
        if (name, why) not in self._told:
            self._told.add((name, why))
            self.passed_over.append({"server": name, "why": why})
            self.say(f"the server {name} is passed over: {why}")

    # Choosing

    def choose(self, need: Need) -> Chosen:
        """The server that a job goes to now, connected (and started if it was off). NoServer if none can take it. It waits only when every server that could take it is busy."""
        failed: "dict[str, str]" = {}  # the servers that failed in this call: each is tried at most once, so that the call ends
        while True:
            verdicts = self.verdicts(need, failed=failed)
            chosen, waits = first_to_take(verdicts)
            if chosen is None:
                reasons = _reasons(verdicts)
                raise NoServer("No server can take this job now: " + "; ".join(f"{name}: {why}" for name, why in reasons.items()) + ".", permanent=all(one.state == "never" for one in verdicts), reasons=reasons)
            for one in verdicts[: verdicts.index(chosen)]:  # the servers before it in the order, which it was passed on from
                self._note(one.name, one.why or one.state)
            one = self.find(chosen.name)
            assert one is not None
            if waits:
                self._wait_for(one)
                continue
            try:
                return self._connect(one)
            except _Skip as why:
                if str(why).startswith("never:"):
                    self._models[one.name] = str(why)[len("never:"):]
                else:
                    self.down[one.name] = (str(why), self.clock())
                    failed[one.name] = str(why)
                self._note(one.name, str(why).removeprefix("never:"))

    def _wait_for(self, one: Member) -> None:
        """Waits while the first server that could take the job is busy: every other that could is busy as well."""
        began = self.clock()
        told = False
        while True:
            found = self.probe(one, fresh=True)
            if not found.busy or not found.reachable:
                return
            if not told:
                told = True
                self.say(f"every server that could take the job is busy; waiting for {one.name} (the first of them): {found.busy}")
            if self.clock() - began + self.poll_s > self.wait_s:
                raise NoServer(f"Every server that could take this job stayed busy for {self.clock() - began:g} seconds. The first, {one.name}: {found.busy}.", reasons={one.name: found.busy})
            self.sleep(self.poll_s)

    def _connect(self, one: Member) -> Chosen:
        """The client of a server, which is started first if it does not run. _Skip with the reason if it cannot be used."""
        known = self.clients.get(one.name)
        if known is not None:
            return Chosen(one, known)
        started: "dict | None" = None
        try:
            if one.remote is not None:
                began = remote.start(self.home, wait_s=self.start_wait_s, of=one.remote)
                address, was_started = began["address"], bool(began["started"])
                if was_started:
                    started = {"started": True, "remote_pid": began.get("pid") if type(began.get("pid")) is int else None, "by": self.token}
            else:
                config = one.settings()
                began = server.start(self.home, wait_s=self.start_wait_s, config=config)
                address, was_started = began["address"], bool(began["started"])
                if was_started:
                    record = server.read_record(self.home, config.record) or {}
                    started = {"started": True, "pid": record.get("pid"), "began": record.get("began"), "by": self.token}
            client = new_client(address, self.client_name)
        except (ServerError, ComfyError, formats.FormatError, OSError) as error:
            raise _Skip(f"it could not be started or reached: {error}") from None
        if started is not None:
            self.started[one.name] = started
            self.say(f"the server {one.name} was not running: it was started for this run")
        try:
            problem = _models_problem(self.root, self.recipe, client.address) if self.root is not None and self.recipe is not None else None
        except comfy.Unreachable as error:
            raise _Skip(f"its models could not be asked, so it is tried again later: {error}") from None
        if problem:
            raise _Skip(f"never:it lacks what the recipe needs: {problem}")
        self.clients[one.name] = client
        return Chosen(one, client, started)

    def client_of(self, name: "str | None") -> "Comfy | None":
        """The client of a server by its name, with nothing started: for a job that was sent to it earlier. None if the list has no such server."""
        one = self.find(name)
        if one is None:
            return None
        if one.name not in self.clients:
            self.clients[one.name] = new_client(one.address, self.client_name)
        return self.clients[one.name]

    def first_running(self) -> "Comfy | None":
        """The client of the first server that answers now, with nothing started."""
        for one in self.members:
            try:
                if one.remote is not None:  # its tunnel stands and carries ComfyUI: no call of ssh is made to look
                    if remote._ours(self.home, one.remote) is None or remote._answers(one.remote) is None:
                        continue
                elif server._answering(server._comfy(one.address)) is None:
                    continue
            except (ServerError, ComfyError, OSError):
                continue
            return self.client_of(one.name)
        return None


def first_running(home: "str | Path | None") -> "Comfy | None":
    """A client of the first server of the order that answers now, if one does: to look for a picture that is not had, which never starts a server."""
    return Pool(home, None, None, None, lambda text: None).first_running()


def models_elsewhere(home: "str | Path | None") -> bool:
    """Whether the models of the servers are on another machine (so that looking at the models folder of this one says nothing of them)."""
    if configured(home):
        return any(one.kind == "remote" for one in members(home))
    return remote.in_use(home)


def ensure_first(home: "str | Path | None", say: "Callable[[str], None]") -> "tuple[Comfy, str | None, str]":
    """For a use with no recipe to check: a client of the first server that can take it, started if it was off, the name of the server if this call started it (else None), and its name."""
    chosen = Pool(home, None, None, None, say).choose(UNKNOWN)
    return chosen.client, chosen.member.name if chosen.started else None, chosen.member.name


# Starting and stopping one by name


def start_one(home: "str | Path | None", name: str, wait_s: float = server.START_WAIT_S) -> dict:
    """Makes sure the server of this name answers, and says what was done (the answer of server.start, or of remote.start for one on another machine)."""
    one = _need(home, name)
    if one.remote is not None:
        return remote.start(home, wait_s=wait_s, of=one.remote)
    return server.start(home, wait_s=wait_s, config=one.settings())


def stop_one(home: "str | Path | None", name: str) -> dict:
    """Stops the server of this name if KeepCool started it and its queue is empty: the rules of server.stop and remote.stop, for this server alone."""
    one = _need(home, name)
    if one.remote is not None:
        return remote.stop(home, of=one.remote)
    return server.stop(home, config=one.settings())


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """The ComfyUI servers in an order of priority: list, add, remove, move, status, start and stop one. JSON on stdout."""
    parser = argparse.ArgumentParser(prog="python kc.py servers", description="ComfyUI servers in an order of priority, on this machine or on others.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("list", "the servers in their order, as the machine config says them"),
        ("status", "every server in order: whether it answers, whether it is busy and why, its video memory, the jobs of KeepCool in its queue"),
        ("add", "add a server to the list: on this machine (--address) or on another (--host)"),
        ("remove", "take a server out of the list"),
        ("move", "move a server to another place of the order"),
        ("start", "start the server of this name (and open its tunnel, if it is on another machine)"),
        ("stop", "stop the server of this name, if KeepCool started it and its queue is empty"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action in ("add", "remove", "move", "start", "stop"):
            one.add_argument("name", help="the name of the server: letters, digits, - and _")
        if action == "status":
            one.add_argument("name", nargs="?", help="only this server")
        if action == "start":
            one.add_argument("--wait", type=float, default=server.START_WAIT_S, help=f"seconds to wait for the server to answer (default {server.START_WAIT_S:g})")
        if action == "move":
            one.add_argument("--to", type=int, required=True, help="the new place, from 1")
        if action == "add":
            one.add_argument("--position", type=int, help="the place in the order, from 1 (default: the end)")
            one.add_argument("--before", action="store_true", default=None, help="this is the server that the config named before it had a list: jobs sent then, which name no server, are looked for on it (marked by itself when KeepCool remembers a server of this name and none is marked)")
            one.add_argument("--address", help="a server on this machine: where ComfyUI listens, like http://127.0.0.1:8188")
            one.add_argument("--start-command", type=server._json_list, help='the command that starts it, a JSON list of arguments: ["python", "main.py", "--port", "8188"]')
            one.add_argument("--host", help="a server on another machine: its ssh host, a name or user@name")
            one.add_argument("--python", help="the path of Python on the other machine")
            one.add_argument("--kc", help="the path of kc.py on the other machine")
            one.add_argument("--port", type=int, default=8188, help="the port of ComfyUI on the other machine (default 8188)")
            one.add_argument("--local-port", type=int, help="the port of the tunnel on this machine, which no other server may use (default: the first free from %d)" % FIRST_TUNNEL_PORT)
            one.add_argument("--ssh", help="the path of the ssh program, if it is not in the PATH")
            one.add_argument("--system", choices=formats.REMOTE_SYSTEMS, default="windows", help="the system of the other machine (default windows)")
            one.add_argument("--wait-above-gpu-percent", type=float, help="this server is busy while its card works above this percent (0: never)")
            one.add_argument("--wait-below-free-vram-mb", type=float, help="this server is busy while less than this many MiB of video memory are free for ComfyUI (0: never)")
    options = parser.parse_args(arguments)
    try:
        if options.action == "list":
            result: Any = listing(options.home)
        elif options.action == "status":
            result = status(options.home, options.name)
        elif options.action == "add":
            result = add(
                options.home,
                options.name,
                address=options.address,
                start_command=options.start_command,
                host=options.host,
                python=options.python,
                kc=options.kc,
                port=options.port,
                local_port=options.local_port,
                ssh=options.ssh,
                system=options.system,
                wait_above_gpu_percent=options.wait_above_gpu_percent,
                wait_below_free_vram_mb=options.wait_below_free_vram_mb,
                position=options.position,
                before=options.before,
            )
        elif options.action == "remove":
            result = remove(options.home, options.name)
        elif options.action == "move":
            result = move(options.home, options.name, options.to)
        elif options.action == "start":
            result = start_one(options.home, options.name, options.wait)
        else:
            result = stop_one(options.home, options.name)
    except (OSError, formats.FormatError, ComfyError, ServerError, models.ModelsError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
