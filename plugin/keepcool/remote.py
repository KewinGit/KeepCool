"""ComfyUI on another machine: the project and Claude are here, ComfyUI and the graphics card are there.

Two machines, here called this one and the other one. The "remote" of the machine config names one such machine; a config may also list
several servers, some of them on other machines (servers.py), and then each of those has a Remote of its own, named after it, with
its own tunnel port and its own record and log (tunnel-NAME.json, tunnel-NAME.log), and every function here takes it as "of". Everything
below holds for each of them on its own. This one reaches the other with ssh, with no password (a key), and
ComfyUI there has no password either, so it listens on 127.0.0.1 over there and is reached through a tunnel: an ssh process on
this machine that forwards a port of this machine to the port of ComfyUI on the other, "ssh -N -L 127.0.0.1:LOCAL:127.0.0.1:PORT".
So the address of ComfyUI on this machine is still one on this machine, which is the only kind that comfy.py accepts, and
nothing is open on the network. KeepCool is on both machines: starting ComfyUI and downloading the models are done over there,
by this very program, run through ssh.

The settings are the "remote" of the machine config (config.json of the .keepcool folder of the user, on this machine):
the ssh host, the path of Python and of kc.py on the other machine, the port of ComfyUI there and the port of the tunnel here,
optionally the ssh program, and the system there ("windows", the default, or "posix"). They are written by the config command
and read from that file only: never from a file of a project, because a project can come from anywhere and the host and the
paths are what is run. The host is checked so that it can never be read by ssh as an option, and ssh is given "--" before it.

Every ssh call has BatchMode on (never a question, so a missing key is an error and not a wait), a limit to the time the
connection may take, a limit to the whole call, and no window on Windows. The command for the other machine is built as one
text, as ssh does: for Windows, where the command is run by cmd.exe, with the rules of its command lines, for a system of the
posix kind with shlex. cmd.exe takes away the first and the last quote of a command that starts with a quote, which breaks a
path with a space in it, so the command starts with call. Values that cmd.exe reads in its own way (quotes, %, !, ^, &, |, <, >,
line breaks) are refused, not quoted.

What was opened is remembered in tunnel.json (tunnel-NAME.json for a server of the list): the pid and the moment the process began, as server.json does for the server, so
that only that process is ever ended, and never another one that came to have its number.

Over there a server that was started by an ssh command dies a few seconds after the connection closes, on Windows. So there
the server is started by a task of the Windows scheduler (start_as_task, which "comfy start --as-task" runs): the task is made,
run and removed again, and the server it started goes on. Output has to go to a file, because pythonw has no console.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import formats, locks, models, rounds, server, setup
from .comfy import Comfy, ComfyError
from .server import ServerError
from .trust import default_home

_ON_WINDOWS = sys.platform == "win32"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

RECORD = "tunnel.json"
LOG = "tunnel.log"

#: The only name a task of the scheduler is ever made, run and removed under, and the file where what it runs says what it says.
TASK_NAME = "KeepCool ComfyUI"
TASK_LOG = "comfyui-task.log"
#: schtasks does not take a command to run of more characters than this.
TASK_COMMAND_MAX = 261

#: How long a quick call of ssh may take, how long the connection may take, and how long a list of models may (a fingerprint of a big file takes a while).
SSH_S = 30.0
CONNECT_S = 10
LIST_S = 900.0
DOWNLOAD_S = 6 * 3600.0
ASK_S = 2.0
STOP_WAIT_S = 20.0
_LOG_TAIL = 2000
#: A slow ComfyUI (one that is loading a model) may take this long to answer, and one question to it is asked with this limit before a tunnel that stands is called dead.
SLOW_ASK_S = 20.0
#: Characters that a shell other than cmd.exe acts on, and that no argument for the other machine has.
_SHELL_ACTIVE = set("$`;(){}")


class RemoteError(ServerError):
    """The other machine cannot be reached, or does not do what was asked. The message says why, and what to do."""


@dataclass(frozen=True)
class Remote:
    """The "remote" of the machine config."""

    host: str
    python: str
    kc: str
    port: int = 8188
    local_port: int = 8188
    ssh: "str | None" = None
    system: str = "windows"
    #: The name of the server in the list "servers" of the machine config (see servers.py); empty for the "remote" of a config that names one server.
    name: str = ""

    @property
    def address(self) -> str:
        """Where ComfyUI is on this machine: the end of the tunnel."""
        return f"http://127.0.0.1:{self.local_port}"

    @property
    def record_file(self) -> str:
        """The file of the .keepcool folder that remembers the tunnel: each server of the list has its own, so that the tunnels never take each other's place."""
        return f"tunnel-{self.name}.json" if self.name else RECORD

    @property
    def log_file(self) -> str:
        return f"tunnel-{self.name}.log" if self.name else LOG


# The settings


def settings(home: "str | Path | None" = None) -> "Remote | None":
    """The remote of this machine, None if it has none. A config that is not sound is a FormatError."""
    document = (setup._read_machine(server._home(home)) or {}).get("remote")
    if not isinstance(document, dict):
        return None
    return Remote(document["host"], document["python"], document["kc"], document.get("port", 8188), document.get("local_port", 8188), document.get("ssh"), document.get("system", "windows"))


def configure(
    home: "str | Path | None" = None,
    *,
    host: str,
    python: str,
    kc: str,
    port: int = 8188,
    local_port: int = 8188,
    ssh: "str | None" = None,
    system: str = "windows",
) -> dict:
    """Writes the remote into the machine config, and the address of the tunnel as the address of ComfyUI. A value that is not sound is a FormatError and nothing is written."""
    home = server._home(home)
    wanted = {"host": host, "python": python, "kc": kc, "port": port, "local_port": local_port, "system": system, **({"ssh": ssh} if ssh is not None else {})}
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    try:
        with locks.alone(path):
            document = setup._read_machine(home) or {}
            comfyui = {**(document.get("comfyui") or {}), "url": Remote(host, python, kc, port, local_port).address}
            formats.write(path, "machine", {**document, "remote": wanted, "comfyui": comfyui})
    except TimeoutError as error:
        raise RemoteError(str(error)) from None
    return {"remote": wanted, "address": comfyui["url"]}


def in_use(home: "str | Path | None" = None) -> bool:
    """True if there is a remote and the address of ComfyUI is the end of its tunnel: then the server is started and stopped over there."""
    try:
        found = settings(home)
        if found is None:
            return False
        _, host, port = Comfy._check_address(server.settings(home).address, False)
    except (OSError, formats.FormatError, ComfyError):
        return False
    return host in ("127.0.0.1", "localhost") and port == found.local_port


def _need(home: Path) -> Remote:
    found = settings(home)
    if found is None:
        raise RemoteError('There is no remote on this machine. Write it once with: python kc.py remote config --host HOST --python PATH --kc PATH [--port 8188] [--local-port 8188] [--system windows|posix]')
    return found


# Calls to the other machine


def command_line(remote: Remote, arguments: "list[str]") -> str:
    """The command for the other machine, as one text: its Python, its kc.py and the arguments, quoted for its system."""
    parts = [remote.python, remote.kc, *arguments]
    if remote.system == "posix":
        return shlex.join(parts)
    for part in arguments:  # the shell of ssh on Windows may be PowerShell or bash, which run what is inside $( ) and backticks before anything else
        if any(character in _SHELL_ACTIVE for character in part):
            raise RemoteError(f"{formats._show(part)} cannot be put in a command for Windows: it has a $, a backtick, ;, ( ), {{ or }} in it.")
    for part in parts:
        if not part or any(character in formats._REMOTE_FORBIDDEN for character in part):
            raise RemoteError(f"{formats._show(part)} cannot be put in a command for Windows: it has a quote, %, !, ^, &, |, <, > or a line break in it, or nothing at all.")
    return "call " + subprocess.list2cmdline(parts)


def _ssh_program(remote: Remote) -> str:
    if remote.ssh and Path(remote.ssh).is_absolute():
        return remote.ssh
    # A name without a folder is looked for in the PATH only: Windows would look in the current folder first, which can be a project.
    found = rounds.find_program(remote.ssh or "ssh", Path.home())
    if found is None:
        raise RemoteError('The ssh program is not there (a name without a folder is looked for in the PATH only). Give its path with: python kc.py remote config --ssh PATH ...')
    return found


def _ssh_options(extra: "list[str] | None" = None) -> "list[str]":
    return ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_S}", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", *(extra or [])]


def _said(done: "subprocess.CompletedProcess[bytes]") -> str:
    return " ".join((done.stderr.decode("utf-8", "replace") + " " + done.stdout.decode("utf-8", "replace")).split())[-400:] or "it said nothing"


def _call(remote: Remote, arguments: "list[str]", *, stdin: "bytes | None" = None, timeout: "float | None" = None) -> "subprocess.CompletedProcess[bytes]":
    """One command of kc.py on the other machine. RemoteError if ssh could not do it (it ends with 255 then), or took too long."""
    timeout = SSH_S if timeout is None else timeout
    line = [_ssh_program(remote), *_ssh_options(), "--", remote.host, command_line(remote, arguments)]
    try:
        # No "with": on leaving it the pipes are closed and waited for, and a program that ssh started and that holds them open would keep that going for as long as it lives.
        process = subprocess.Popen(line, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW if _ON_WINDOWS else 0)
        try:
            said, complained = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            server._kill_tree(process.pid)
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                process.communicate(timeout=2)  # the pipes are left to the threads that read them, which end with the program that holds them
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                process.wait(timeout=2)  # the ssh process itself is ended: it is collected, not left for the garbage collector to find still "running"
            raise RemoteError(f"ssh to {remote.host} did not answer within {timeout:g} seconds.") from None
        done = subprocess.CompletedProcess(line, process.returncode, said, complained)
    except (OSError, ValueError) as error:
        raise RemoteError(f"ssh could not be run ({error})") from None
    if done.returncode == 255:
        raise RemoteError(f"ssh to {remote.host} failed: {_said(done)}")
    return done


def _json_of(remote: Remote, done: "subprocess.CompletedProcess[bytes]") -> Any:
    try:
        return json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        raise RemoteError(f"kc.py on {remote.host} did not give JSON ({_said(done)}).") from None


def _kc(remote: Remote, arguments: "list[str]", *, stdin: "bytes | None" = None, timeout: "float | None" = None) -> Any:
    """What a command of kc.py on the other machine says, as JSON. RemoteError, with what it said, if it ended with an error."""
    done = _call(remote, arguments, stdin=stdin, timeout=timeout)
    if done.returncode != 0:
        raise RemoteError(f"kc.py on {remote.host} ended with {done.returncode}: {_said(done)}")
    return _json_of(remote, done)


# The tunnel


def _read_record(home: Path, name: str = RECORD) -> "dict | None":
    try:
        return formats.read(home / name, "tunnel")
    except FileNotFoundError:
        return None


def _forget(home: Path, pid: int, name: str = RECORD) -> None:
    with contextlib.suppress(FileNotFoundError, formats.FormatError, TimeoutError):
        with locks.alone(home / name):
            record = _read_record(home, name)
            if record is not None and record["pid"] == pid:
                (home / name).unlink()


def _ours(home: Path, remote: Remote) -> "dict | None":
    """The record of the tunnel if one that KeepCool opened for this host and these ports is alive, else None."""
    try:
        record = _read_record(home, remote.record_file)
    except formats.FormatError:
        return None
    if record is None or not server.is_alive(record):
        return None
    return record if (record.get("host"), record.get("port"), record.get("local_port")) == (remote.host, remote.port, remote.local_port) else None


def _something_else_listens(remote: Remote) -> "RemoteError | None":
    """The error to raise if a program that is not our tunnel accepts connections on the local port, else None."""
    if not server._listening(Comfy(remote.address, request_s=ASK_S)):
        return None
    return RemoteError(f"Another program than the tunnel of KeepCool listens on port {remote.local_port} of this machine (it may be a ComfyUI of this machine), so it is not taken for the ComfyUI of {remote.host}. Choose another port for the tunnel with: python kc.py remote config --host {remote.host} --python PATH --kc PATH --local-port PORT")


def _answers(remote: Remote, ask_s: float = ASK_S) -> "str | None":
    """The version of ComfyUI if it answers at the end of the tunnel, else None; something that is not ComfyUI there is no answer.

    Whether the one that answers is our tunnel is for the caller to check (_ours).
    """
    try:
        comfy = Comfy(remote.address, request_s=ask_s)
        return comfy.version().version if server._listening(comfy) else None
    except ComfyError:
        return None


def _tail(path: Path) -> str:
    return server._log_tail(path)


def _open_tunnel(home: Path, remote: Remote, wait_s: float, poll_s: float) -> dict:
    """Opens the tunnel, unless one of ours stands and answers, and waits until ComfyUI answers through it."""
    log = home / remote.log_file
    home.mkdir(parents=True, exist_ok=True)
    process: "subprocess.Popen[bytes] | None" = None
    try:
        with locks.alone(home / remote.record_file):  # two sessions that start at once make one tunnel
            record = _read_record(home, remote.record_file)
            if record is not None and server.is_alive(record):
                if _answers(remote) is not None or _answers(remote, SLOW_ASK_S) is not None:  # a ComfyUI that loads a model answers late, and another session may be using this tunnel
                    return {"opened": False, "pid": record["pid"]}
                gone, still = _end(record)  # it stands and does not carry: it is ours, and it is made again
                if not gone:  # forgotten, its process would be nobody's: the record is kept, so that a stop can end it
                    raise RemoteError(f"The tunnel to {remote.host} stands and does not carry ComfyUI, and {still}. Its record is kept, so that a stop ends it: end that process, then start again.")
            if record is not None:
                with contextlib.suppress(FileNotFoundError):
                    (home / remote.record_file).unlink()
            if (found := _something_else_listens(remote)) is not None:  # the answer of a program on the port would be taken for the tunnel while ssh is still failing to open it
                raise found
            line = [_ssh_program(remote), *_ssh_options(["-o", "ExitOnForwardFailure=yes"]), "-N", "-L", f"127.0.0.1:{remote.local_port}:127.0.0.1:{remote.port}", "--", remote.host]
            group: "dict[str, Any]" = {"creationflags": _NO_WINDOW} if _ON_WINDOWS else {"start_new_session": True}
            try:
                with open(log, "wb") as out:
                    server._reap()
                    process = subprocess.Popen(line, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **group)
                    server._children.append(process)
            except (OSError, ValueError) as error:
                raise RemoteError(f"The tunnel could not be opened: {error}") from None
            formats.write(home / remote.record_file, "tunnel", {"pid": process.pid, "began": server.process_began(process.pid) or "", "started": formats.timestamp(), "host": remote.host, "port": remote.port, "local_port": remote.local_port, "log": str(log), "command": line})
    except TimeoutError as error:
        raise RemoteError(str(error)) from None
    end = time.monotonic() + wait_s
    while True:
        if process.poll() is not None:  # first: what answers on the port is not our tunnel if the tunnel is gone
            _forget(home, process.pid, remote.record_file)
            raise RemoteError(f"The tunnel to {remote.host} ended at once with {process.returncode}, so port {remote.local_port} of this machine is not forwarded (another program may use it). Its log ({log}) says:\n{_tail(log)}")
        if _answers(remote) is not None:
            break
        if time.monotonic() > end:
            raise RemoteError(f"ComfyUI does not answer through the tunnel (process {process.pid}, port {remote.local_port}) after {wait_s:g} seconds. The tunnel stays open: run the start command again to go on waiting. Its log ({log}) says:\n{_tail(log)}")
        time.sleep(poll_s)
    return {"opened": True, "pid": process.pid}


def status(home: "str | Path | None" = None, of: "Remote | None" = None) -> dict:
    """Whether ssh gets in, whether kc.py answers over there, and whether the tunnel stands and carries ComfyUI. Never raises for what is wrong over there.

    of is the server of the list "servers" to ask about (servers.py), if it is not the "remote" of a config that names one server.
    """
    home = server._home(home)
    remote = of or _need(home)
    result: dict = {"host": remote.host, "system": remote.system, "ssh": {"ok": False, "problem": None}, "kc": None, "tunnel": {"standing": False, "answers": False, "pid": None, "address": remote.address}}
    try:
        done = _call(remote, ["comfy", "status"])
        result["ssh"]["ok"] = True
        try:
            if done.returncode != 0:
                raise RemoteError(f"it ended with {done.returncode}: {_said(done)}")
            result["kc"] = {"ok": True, "comfy": _json_of(remote, done)}
        except RemoteError as error:
            result["kc"] = {"ok": False, "problem": str(error)}
    except RemoteError as error:
        result["ssh"]["problem"] = str(error)
    record = _read_record(home, remote.record_file)
    ours = _ours(home, remote) is not None
    result["tunnel"].update(standing=ours, pid=record["pid"] if ours else None, answers=ours and _answers(remote) is not None)
    if (old := _other_tunnel(home, remote)) is not None:
        result["tunnel"]["problem"] = f"A tunnel of KeepCool is open for {old.get('host')} (port {old.get('port')}, local port {old.get('local_port')}), not for {remote.host}: it was opened before the settings changed. `remote start` or `remote stop` closes it."
    elif not ours and (found := _something_else_listens(remote)) is not None:
        result["tunnel"]["problem"] = str(found)
    return result


def start(home: "str | Path | None" = None, *, wait_s: float = server.START_WAIT_S, poll_s: float = server.START_POLL_S, of: "Remote | None" = None) -> dict:
    """Makes sure ComfyUI over there answers at the end of the tunnel on this machine, and says what was done.

    A tunnel that stands and answers is used as it is. Otherwise the other machine is asked to start ComfyUI (which it does
    so that it outlives the connection), and then the tunnel is opened and waited for. The result is that of the start of
    server.py, with "tunnel" added. of is the server of the list "servers" to start (servers.py), if it is not the "remote" of a config that names one.
    """
    home = server._home(home)
    remote = of or _need(home)
    record = _ours(home, remote)
    version = _answers(remote) if record is not None else None
    if version is not None:
        pid = record["pid"]
        return {"started": False, "how": "already running", "address": remote.address, "version": version, "waited_s": 0.0, "warnings": [], "tunnel": {"opened": False, "pid": pid}}
    if _other_tunnel(home, remote) is not None:  # opened for the host that was there before: it carries the other machine, and it holds the port
        server.refuse_if_drawing(home)
        closed = _close(home, remote.record_file)
        if not closed["closed"]:
            raise RemoteError(f"The tunnel of KeepCool that was opened for the host that was there before could not be closed: {closed['reason']}.")
        record = None
    if record is None and (found := _something_else_listens(remote)) is not None:
        raise found
    began = time.monotonic()
    arguments = ["comfy", "start", "--wait", f"{wait_s:g}", *(["--as-task"] if remote.system == "windows" else [])]
    there = _kc(remote, arguments, timeout=wait_s + 60)
    tunnel = _open_tunnel(home, remote, max(wait_s - (time.monotonic() - began), 10.0), poll_s)
    return {**there, "address": remote.address, "version": _answers(remote) or there.get("version"), "tunnel": tunnel, "remote": there}


def ensure(home: "str | Path | None" = None, **options: Any) -> "tuple[Comfy, bool]":
    """A client of ComfyUI through the tunnel, and whether the call started the server over there. The same as server.ensure."""
    result = start(home, **options)
    return Comfy(result["address"]), bool(result["started"])


def _other_tunnel(home: Path, remote: Remote) -> "dict | None":
    """The record of a tunnel of KeepCool that is alive but is for another host or other ports than the ones now in the config (it was opened before the host was changed), else None."""
    try:
        record = _read_record(home, remote.record_file)
    except formats.FormatError:
        return None
    if record is None or not server.is_alive(record) or _ours(home, remote) is not None:
        return None
    return record


def stop(home: "str | Path | None" = None, of: "Remote | None" = None) -> dict:
    """Asks the other machine to stop its server, and then closes the tunnel that was opened, and only that process.

    The server over there is stopped by its own rules: only one that KeepCool started, and only with an empty queue. The tunnel
    is left open (RemoteError says why) in two cases only: a run of this machine is drawing, or the other machine says that its
    server has jobs, since a session may be drawing through the tunnel. In every other case the tunnel is closed: when the
    other machine cannot be reached, has no server that KeepCool started or has refused for another reason, the answer says
    so in "server". The note of a run that draws is kept on the machine of the run only: a "comfy stop" typed over there does
    not know of a run that draws from here, so it may stop the server between two pictures. of is the server of the list "servers" to stop (servers.py).
    """
    home = server._home(home)
    remote = of or _need(home)
    server.refuse_if_drawing(home)  # the runs of this machine; the other one looks at its own
    try:
        there = _kc(remote, ["comfy", "stop"])
    except RemoteError as error:
        if server.HAS_JOBS in str(error):
            raise RemoteError(f"The server on {remote.host} was not stopped (the tunnel was left open): {error}") from None
        there = {"stopped": False, "reason": f"the server on {remote.host} was not stopped: {error}"}
    return {"tunnel": _close(home, remote.record_file), "server": there}


def _close(home: Path, name: str = RECORD) -> dict:
    """Ends the process of the tunnel that KeepCool recorded, if it is still the same process, and forgets the record. See _end for when it returns.

    A process that is still there after the wait is not closed, and its record is kept, so that a later stop can end it: forgotten, it would be nobody's.
    A port that is still taken after the process is gone is said in "warning": the tunnel is closed, and what holds the port is another program.
    """
    record = _read_record(home, name)
    closed: dict = {"closed": False, "pid": None}
    if record is None:
        closed["reason"] = "KeepCool opened no tunnel"
    elif not server.is_alive(record):
        _forget(home, record["pid"], name)
        closed.update(pid=record["pid"], reason="the process of the tunnel is gone" + ("; the number belongs to another program now, which was left alone" if server.process_began(record["pid"]) is not None else ""))
    else:
        gone, still = _end(record)
        closed.update(closed=gone, pid=record["pid"])
        if not gone:
            closed["reason"] = f"{still}; its record is kept, so that a stop can end it later"
        else:
            _forget(home, record["pid"], name)
            if still is not None:
                closed["warning"] = still
    return closed


def _end(record: dict) -> "tuple[bool, str | None]":
    """Ends the process of a tunnel and everything it started, and waits, STOP_WAIT_S in all at most, until it is gone and its local port is let go.

    Whether the process is gone, and what is still there after the wait, said for the answer (None if nothing is).

    That the process is gone is not enough. The ssh that was run can be a script, and then the program under it holds the port, and ends a moment
    after the script; and a process whose end the system already tells may still hold its sockets for a moment. Whatever looks at the port right
    after would find it taken: a start refuses to take what listens there for the other machine. server.stop waits for the port of the server for
    the same reason.
    """
    server._kill_tree(record["pid"])
    end = time.monotonic() + STOP_WAIT_S
    while server.process_began(record["pid"]) == record["began"] and time.monotonic() < end:
        time.sleep(0.1)
    if server.process_began(record["pid"]) == record["began"]:
        return False, f"its process ({record['pid']}) is still there {STOP_WAIT_S:g} seconds after it was told to end"
    try:
        port = Comfy(f"http://127.0.0.1:{record['local_port']}", request_s=ASK_S)
    except ComfyError:  # a port that no address can have was never listened on
        return True, None
    while server._listening(port):
        if time.monotonic() >= end:
            return True, f"port {record['local_port']} of this machine is still taken {STOP_WAIT_S:g} seconds after the tunnel ended: another program may be using it"
        time.sleep(0.1)
    return True, None


# The models, which are over there


def models_of(home: "str | Path | None", what: str, project: "str | Path", *, files: "list[str] | None" = None, yes_to: "list[str] | None" = None, check: bool = False) -> "tuple[dict | list, int]":
    """The models of a project of this machine, looked at or downloaded on the other one: its list is sent on standard input.

    what is "list" or "download". The yes is the one of models.py, which is checked over there: the name and the exact size.
    Returns what was said over there, and its exit code. RemoteError if it refused, with what it said.
    """
    remote = _need(server._home(home))
    root = models._project(project)
    path = root / "keepcool" / "keepcool.json"
    if not path.is_file():
        raise RemoteError(f'{path}: this project has no keepcool/keepcool.json yet: run "setup create" first.')
    entries = formats.read(path, "config").get("models", [])
    arguments = ["models", "for-remote", what]
    arguments += ["--check"] if check else []
    # The names of files and the yes go on standard input, not in the command: a name is the text of a project, and a shell over there could act on it.
    sent = {"models": entries, "files": list(files or []), "yes_to": list(yes_to or [])}
    done = _call(remote, arguments, stdin=json.dumps(sent).encode("utf-8"), timeout=LIST_S if what == "list" else DOWNLOAD_S)
    if not done.stdout.strip():
        raise RemoteError(f"kc.py on {remote.host} ended with {done.returncode}: {_said(done)}")
    return _json_of(remote, done), done.returncode


# The server as a task of the scheduler (on Windows, where this is)


def _schtasks(arguments: "list[str]") -> "subprocess.CompletedProcess[str]":
    return subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False, creationflags=_NO_WINDOW)


def start_as_task(
    home: "str | Path | None" = None,
    *,
    wait_s: float = server.START_WAIT_S,
    poll_s: float = server.START_POLL_S,
    runner: "Callable[[list[str]], subprocess.CompletedProcess[str]] | None" = None,
    interpreter: "str | None" = None,
) -> dict:
    """Starts ComfyUI through a task of the Windows scheduler, so that it goes on when the ssh connection that asked is closed.

    A server that answers is used, and no task is made. Otherwise a task named KeepCool ComfyUI and four random bytes in hexadecimal is made (never with /f, so a task of
    the person is never replaced, and only a task that this call made is removed), run with pythonw.exe on kc.py "comfy start", whose output goes to a file in
    the home folder because there is no console, and waited for until the server answers. The task is removed in the end,
    also when the server did not start; the server that it started goes on without it. It is made to start at 00:00 once, which
    has passed, so it never starts by itself. runner takes the whole command line of schtasks; tests give it a fake.
    """
    if not _ON_WINDOWS:
        raise ServerError("--as-task is only on Windows, where a server started over ssh ends with the connection. Elsewhere plain 'comfy start' is enough: the server it starts has a session of its own.")
    home = server._home(home)
    pythonw = Path(interpreter or sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise ServerError(f"{pythonw} is not there: the task needs the Python that has no console window.")
    log = home / TASK_LOG
    command = subprocess.list2cmdline([str(pythonw), str(Path(__file__).resolve().parent.parent / "kc.py"), "comfy", "start", *(["--home", str(home)] if home != default_home() else []), "--wait", f"{wait_s:g}", "--output", str(log)])
    if len(command) > TASK_COMMAND_MAX:
        raise ServerError(f"The command of the task would be {len(command)} characters, and the scheduler takes at most {TASK_COMMAND_MAX}: put KeepCool and the home folder in shorter paths.")
    config = server.settings(home)
    comfy = server._comfy(config.address)
    found = server._answering(comfy)
    if found is not None:
        return server._already(home, config, found)
    run = runner or _schtasks
    schtasks = str(Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "schtasks.exe")
    home.mkdir(parents=True, exist_ok=True)

    def ask(*arguments: str) -> "subprocess.CompletedProcess[str]":
        try:
            return run([schtasks, *arguments])
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ServerError(f"schtasks could not be run ({error})") from None

    warnings: "list[str]" = []
    name = f"{TASK_NAME} {secrets.token_hex(4)}"  # never the name of a task of the person, and never one that another session made
    made = False
    began = time.monotonic()
    try:
        for arguments, what in (
            (("/create", "/tn", name, "/tr", command, "/sc", "once", "/st", "00:00"), "make the task"),
            (("/run", "/tn", name), "run the task"),
        ):
            done = ask(*arguments)
            if done.returncode != 0:
                raise ServerError(f"The scheduler would not {what}: {' '.join((done.stderr + ' ' + done.stdout).split())[:300] or 'it said nothing'}")
            made = made or what == "make the task"
        end = began + wait_s
        while True:
            found = server._answering_while_starting(comfy)
            if found is not None:
                break
            if time.monotonic() > end:
                raise ServerError(f"ComfyUI does not answer at {config.address} after {wait_s:g} seconds. What the task said ({log}):\n{_tail(log)}")
            time.sleep(poll_s)
    finally:
        if made:  # only a task that this call made is taken away
            try:
                if ask("/delete", "/tn", name, "/f").returncode != 0:
                    warnings.append(f'The task "{name}" could not be removed: remove it with schtasks /delete /tn "{name}" /f.')
            except ServerError as error:
                warnings.append(str(error))
    record = server.read_record(home)
    ours = bool(record) and record["address"] == config.address and server.is_alive(record)
    return {"started": True, "how": f'a task of the scheduler, "{name}", removed again', "address": config.address, "version": found.version, "pid": record["pid"] if ours else None, "log": record["log"] if ours else None, "waited_s": round(time.monotonic() - began, 1), "warnings": warnings}


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """ComfyUI on another machine: the settings, whether it can be reached, starting and stopping it, its models. JSON on stdout."""
    parser = argparse.ArgumentParser(prog="python kc.py remote", description="ComfyUI on another machine, reached with ssh and a tunnel.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("config", "write the other machine in the machine config"),
        ("status", "say whether ssh gets in, whether kc.py answers over there and whether the tunnel stands"),
        ("start", "start ComfyUI over there and open the tunnel to it"),
        ("stop", "close the tunnel that was opened and stop the server over there if KeepCool started it"),
        ("models", "the models of a project, over there"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "start":
            one.add_argument("--wait", type=float, default=server.START_WAIT_S, help=f"seconds to wait for ComfyUI to answer (default {server.START_WAIT_S:g})")
        if action == "config":
            one.add_argument("--host", required=True, help="the ssh host of the other machine: a name, or user@name")
            one.add_argument("--python", required=True, dest="python", help="the path of Python on the other machine")
            one.add_argument("--kc", required=True, help="the path of kc.py on the other machine")
            one.add_argument("--port", type=int, default=8188, help="the port of ComfyUI on the other machine (default 8188)")
            one.add_argument("--local-port", type=int, default=8188, help="the port of the tunnel on this machine (default 8188)")
            one.add_argument("--ssh", help="the path of the ssh program, if it is not in the PATH")
            one.add_argument("--system", choices=formats.REMOTE_SYSTEMS, default="windows", help="the system of the other machine (default windows)")
        if action == "models":
            kinds = one.add_subparsers(dest="what", required=True)
            for what in ("list", "download"):
                kind = kinds.add_parser(what)
                kind.add_argument("--project", default=".", help="the folder of the project")
                kind.add_argument("--home", default=argparse.SUPPRESS, help="the .keepcool folder of the user, if not the usual one")
                if what == "list":
                    kind.add_argument("--check", action="store_true", help="compute the fingerprints again")
                else:
                    kind.add_argument("--file", action="append", required=True, dest="files", help="a model to download, by file name (or folder/file); may be repeated")
                    kind.add_argument("--yes-to", action="append", required=True, dest="yes_to", help="NAME=BYTES: the name and exact size that were shown to the person; one for each --file")
    options = parser.parse_args(arguments)
    try:
        code = 0
        if options.action == "config":
            result: Any = configure(options.home, host=options.host, python=options.python, kc=options.kc, port=options.port, local_port=options.local_port, ssh=options.ssh, system=options.system)
        elif options.action == "status":
            from . import servers  # only here: that module needs this one

            result = servers.status(options.home) if servers.configured(options.home) else status(options.home)  # with a list of servers, every one of them in order
        elif options.action == "start":
            result = start(options.home, wait_s=options.wait)
        elif options.action == "stop":
            result = stop(options.home)
        else:
            result, code = models_of(options.home, options.what, options.project, files=getattr(options, "files", None), yes_to=getattr(options, "yes_to", None), check=getattr(options, "check", False))
    except (OSError, formats.FormatError, ComfyError, ServerError, models.ModelsError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
