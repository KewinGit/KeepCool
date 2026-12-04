"""Starting and stopping ComfyUI, and waiting for the graphics card.

KeepCool asks ComfyUI for pictures, so ComfyUI has to be there. This module starts it when it is not, stops it when KeepCool
started it and nobody is using it, and waits while another program keeps the card busy. Every command prints JSON.

Which server. The address is in the machine config (config.json in the .keepcool folder of the user), http://127.0.0.1:8188
if it says nothing. If a server answers there, it is used, and a second one is never started: not when the first was started
by somebody else, and not when two sessions ask at the same moment. "Answers" means that comfy.Comfy.version() accepts what
it says, so another program on the port is not taken for ComfyUI. This is the server of a config that names one. A config may
also list several servers in an order of priority (servers.py); then each of them is started, asked and stopped by the functions
of this module, given as a Settings that has its own record and log files, and the rules below hold for each of them on its own.

How it is started, in this order:

1. The start command of the machine config, if there is one: a list of arguments, run as it stands, never through a shell.
   It belongs to the person who owns this machine, who wrote it on this machine, so it does not go through the list of
   approved commands of trust.py. For that very reason it must never be read from a file of a project: a project can come
   from anywhere, and a command named in its files would run as soon as the project is opened, with no page and no yes.
   Only the machine config, which no repository holds, is a place for it.
2. Each way below that is installed on this machine, tried in this order; the first that gives a usable command wins. A way
   that is installed but cannot be used (a file is missing or broken, a dependency of the server is not met) is set aside with
   its reason, and the next one is tried. The servers are started without opening the app, listen on 127.0.0.1 only, and
   only an address of this machine is started. Their server is checked once it answers: if it offers no checkpoint, the
   result says so.
   a. Comfy Desktop 1, on Windows. Its folders are read from the configuration of the app (the base folder, in
      %APPDATA%/ComfyUI/config.json), and it is run with the arguments the app gives it. The base folder must be given as
      --base-directory: without it the server starts but sees no model at all (empty lists in its node information, and a
      refusal of every workflow), which looks like a working server.
   b. Comfy Desktop 2, on Windows, macOS and Linux. Its registry (installations.json) lists the installations; the one used
      most recently that has a server, a Python and an environment that meets the pins of its requirements.txt is run from its
      own folder with the arguments of its record (the folders it adopted, its instance file of model paths, its input and
      output folders, its launch arguments).
   c. A comfy-cli workspace, on the same systems: the default workspace of its config.ini, else the most recent one, else
      the default folder, run with its own Python and, for the default workspace, its launch extras.
   If the structure of a way is not what is expected, which an update of the app can bring about, that way is not started: when
   no way works, the message says what is missing in each way that was found, and asks for an address or a start command.
   The arguments of the apps (launch arguments, launch extras) are cut down: --port and --listen are KeepCool's, the manager
   is prepared by the app and not by KeepCool, and an option the server does not declare is left out; the result says which.
   These files are the person's own application data on this machine, like the start command, and never a file of a project:
   for that reason a path in them that is not absolute is never used (it would be taken from the folder of a project).
   The pins (name==version) of the requirements.txt of the server are checked against its environment, in every one of these ways.
3. With none of these installed and no command, nothing is started: the address of a running ComfyUI or a command is needed.

The process. On Windows it is created with CREATE_NO_WINDOW and nothing else, never with DETACHED_PROCESS: the python.exe of
a virtual environment is only a launcher, which starts the real interpreter as a child. With DETACHED_PROCESS the launcher has
no console, Windows then ignores CREATE_NO_WINDOW, and the child gets a console of its own, which Windows 11 opens in a
terminal window: an empty window on the screen, which when closed ends the server. With CREATE_NO_WINDOW alone the launcher has
a hidden console, the child inherits it, and no window appears. Elsewhere it gets a session of its own, so that closing the
terminal of the session that started it does not end it. Either way the server is not tied to the session that started it.

Its output goes to comfyui.log in the .keepcool folder, replaced at each start (the one before is kept as comfyui.log.1).
KeepCool does not make it grow: only what ComfyUI itself writes while it runs does.

What was started is remembered in server.json of that folder (server-NAME.json for the server of a list): the pid, what the system says of the moment the process began,
the address, the log and the command. A process counts as the one started only if both the pid and that moment are the same,
so a number that another program came to have is never taken for it and never stopped. Stopping takes the process and its
children, and only with an empty queue, ours or anybody's: a server that has the jobs of somebody else is never stopped,
and there is no way to force it.

Standard library only.
"""

from __future__ import annotations

import argparse
import configparser
import contextlib
import csv
import json
import locale
import math
import os
import re
import signal
import secrets
import shlex
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from . import formats, locks, rounds, setup
from .comfy import Comfy, ComfyError, Unreachable
from .trust import default_home

_ON_WINDOWS = sys.platform == "win32"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: Where ComfyUI is looked for when the machine config does not say: the port that ComfyUI itself uses (Comfy Desktop uses another).
DEFAULT_ADDRESS = "http://127.0.0.1:8188"

#: The card is busy above this percent of use, or with less than this many MiB of video memory free for ComfyUI.
DEFAULT_LIMITS = {"wait_above_gpu_percent": 60, "wait_below_free_vram_mb": 2048}

#: How long a start waits for the server to answer, how often it asks, and how long one question may take.
START_WAIT_S = 240.0
START_POLL_S = 1.0
ASK_S = 5.0
LISTEN_S = 0.5

#: A stop waits this long for the process to be gone.
STOP_WAIT_S = 20.0

#: How long the load of the card is waited for, and how often it is looked at; and how long nvidia-smi may take.
LOAD_WAIT_S = 600.0
LOAD_POLL_S = 5.0
SMI_TIMEOUT_S = 10.0
_SMI_MAX_OUTPUT = 200_000

#: Of the log, this much is told when a start fails.
LOG_TAIL = 2000

RECORD = "server.json"
DRAWING = "drawing"
LOG = "comfyui.log"
_MIB = 1024 * 1024
_MAX_FOREIGN_FILE = 1024 * 1024

#: How an option is declared in cli_args.py: parser.add_argument("--port", ...), possibly after a short name.
_OPTION = re.compile(r"""add_argument\(\s*(?:["']-[^"'\s]*["']\s*,\s*)*["'](--[\w-]+)["']""")


class ServerError(Exception):
    """ComfyUI cannot be started, stopped or asked as wanted. The message says why, and what to do."""


# The machine config


@dataclass(frozen=True)
class Settings:
    """What the machine config says about ComfyUI, with the defaults where it says nothing."""

    address: str = DEFAULT_ADDRESS
    start_command: "list[str] | None" = None
    wait_above_gpu_percent: float = DEFAULT_LIMITS["wait_above_gpu_percent"]
    wait_below_free_vram_mb: float = DEFAULT_LIMITS["wait_below_free_vram_mb"]
    models_folder: "str | None" = None
    #: The files in the .keepcool folder that remember what was started for this server and where its output goes: one pair for the server of a config
    #: that names one, and one pair for each server of the list "servers" (see servers.py), so that two of them never write into the same file.
    record: str = RECORD
    log: str = LOG

    def as_dict(self) -> dict:
        return {"address": self.address, "start_command": self.start_command, "models_folder": self.models_folder, "wait_above_gpu_percent": self.wait_above_gpu_percent, "wait_below_free_vram_mb": self.wait_below_free_vram_mb}


def _home(home: "str | Path | None") -> Path:
    return Path(home) if home is not None else default_home()


def settings(home: "str | Path | None" = None) -> Settings:
    """The settings of this machine. A config that is not sound is a FormatError that says what is wrong."""
    document = setup._read_machine(_home(home)) or {}
    comfyui, load = document.get("comfyui") or {}, document.get("load") or {}
    return Settings(
        address=comfyui.get("url") or DEFAULT_ADDRESS,
        start_command=list(comfyui["start_command"]) if comfyui.get("start_command") else None,
        models_folder=document.get("models_folder") or None,
        **{name: load.get(name, default) for name, default in DEFAULT_LIMITS.items()},
    )


def configure(
    home: "str | Path | None" = None,
    *,
    address: "str | None" = None,
    start_command: "list[str] | None" = None,
    no_start_command: bool = False,
    wait_above_gpu_percent: "float | None" = None,
    wait_below_free_vram_mb: "float | None" = None,
    models_folder: "str | Path | None" = None,
) -> Settings:
    """Writes what is given into the machine config, and leaves the rest of it as it is. Returns the settings read back.

    The address must be one on this machine: ComfyUI has no password, so it is reached through a tunnel and not across a network.
    The models folder must be there, and is written as a whole path, so that it means the same from any folder. A limit of 0
    switches that limit off. The file is written with its lock held, like the list of projects.
    """
    home = _home(home)
    limits = {"wait_above_gpu_percent": wait_above_gpu_percent, "wait_below_free_vram_mb": wait_below_free_vram_mb}
    if start_command is not None and no_start_command:
        raise ServerError("a start command and no start command cannot both be asked for.")
    if address is not None:
        address = Comfy._check_address(address, False)[0]  # ComfyError, with what is wrong with it
    for name, value in limits.items():
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (name == "wait_above_gpu_percent" and value > 100)):
            raise ServerError(f"{name} must be a number from 0 {'to 100' if name == 'wait_above_gpu_percent' else 'up'} (0 switches it off), found {formats._show(value)}.")
    if models_folder is not None:
        folder = Path(models_folder).expanduser()
        if not folder.is_dir():
            raise ServerError(f"there is no folder {folder}: the models folder is the one where ComfyUI keeps its models, with folders like checkpoints and loras in it.")
        models_folder = str(folder.resolve())
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    try:
        with locks.alone(path):
            document = setup._read_machine(home) or {}
            comfyui, load = dict(document.get("comfyui") or {}), dict(document.get("load") or {})
            if address is not None:
                comfyui["url"] = address
            if start_command is not None:
                comfyui["start_command"] = list(start_command)
            if no_start_command:
                comfyui["start_command"] = None
            load.update({name: value for name, value in limits.items() if value is not None})
            changed = {**document, "comfyui": comfyui, "load": load}
            if models_folder is not None:
                changed["models_folder"] = models_folder
            formats.write(path, "machine", changed)
    except TimeoutError as error:
        raise ServerError(str(error)) from None
    return settings(home)


# Processes


def process_began(pid: int) -> "str | None":
    """What the system says of the moment process pid began, as a text that is only compared; None if there is no such process.

    A process that has ended and has not been collected yet (a zombie) is no process. Windows: the creation time from
    GetProcessTimes. Linux: the start time of /proc/<pid>/stat with the boot id, so that a number from before a restart never
    matches. macOS: the lstart of ps.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
        return None
    try:
        if _ON_WINDOWS:
            return _began_windows(pid)
        if sys.platform.startswith("linux"):
            return _began_linux(pid)
        return _began_ps(pid)
    except (OSError, ValueError):
        return None


def _windows_api() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return ctypes, wintypes, kernel32


def _began_windows(pid: int) -> "str | None":
    ctypes, wintypes, kernel32 = _windows_api()
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # 259: STILL_ACTIVE; a handle to a process that ended still gives its times
            return None
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def parse_linux_stat(text: str) -> "tuple[str, int, int] | None":
    """The state, the parent and the start time (in ticks since boot) from the text of /proc/<pid>/stat, or None if it is not one.

    The name of the program is in brackets and may hold spaces and brackets itself, so what counts starts after the last bracket.
    """
    end = text.rfind(")")
    fields = text[end + 1:].split() if end >= 0 else []
    if len(fields) < 20 or not fields[1].lstrip("-").isdigit() or not fields[19].isdigit():
        return None
    return fields[0], int(fields[1]), int(fields[19])


def _began_linux(pid: int) -> "str | None":
    parsed = parse_linux_stat(Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace"))
    if parsed is None or parsed[0] in ("Z", "X"):
        return None
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        boot = ""
    return f"{boot}:{parsed[2]}"


def _ps(arguments: "list[str]") -> str:
    """What ps says, or nothing if it cannot be asked.

    On macOS and the BSDs ps is always /bin/ps, and that one is used: a PATH without /bin (a hook, a test, a launcher that
    cleans the environment) would otherwise leave KeepCool unable to tell its own server from another process.
    """
    program = "/bin/ps" if os.path.isfile("/bin/ps") else "ps"
    try:
        done = subprocess.run([program, *arguments], stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def _began_ps(pid: int) -> "str | None":
    """When the process began, as ps tells it, or None if there is none or it has ended.

    A process that has ended and has not been collected yet (state Z) is still listed by ps, with the moment it began: it
    counts as gone, as on Linux. The moment is written as before, the words of lstart with single spaces.
    """
    fields = _ps(["-o", "stat=,lstart=", "-p", str(pid)]).split()
    if len(fields) < 2 or fields[0].startswith("Z"):
        return None
    return " ".join(fields[1:])


def parent_table() -> "dict[int, int]":
    """Every process of the system with its parent, as far as it can be read."""
    table: "dict[int, int]" = {}
    if _ON_WINDOWS:
        ctypes, wintypes, kernel32 = _windows_api()

        class Entry(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                        ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("exe", wintypes.WCHAR * 260)]

        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        kernel32.Process32FirstW.restype = kernel32.Process32NextW.restype = wintypes.BOOL
        snapshot = kernel32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return table
        try:
            entry = Entry()
            entry.size = ctypes.sizeof(Entry)
            more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                table[entry.pid] = entry.parent
                more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
    elif sys.platform.startswith("linux"):
        for folder in Path("/proc").iterdir():
            if folder.name.isdigit():
                with contextlib.suppress(OSError):
                    parsed = parse_linux_stat((folder / "stat").read_text(encoding="utf-8", errors="replace"))
                    if parsed:
                        table[int(folder.name)] = parsed[1]
    else:
        for line in _ps(["-A", "-o", "pid=,ppid="]).splitlines():
            parts = line.split()
            if len(parts) == 2 and all(part.isdigit() for part in parts):
                table[int(parts[0])] = int(parts[1])
    return table


def descendants(table: "dict[int, int]", root: int) -> "set[int]":
    """The processes that root started, and those they started, from a table of process to parent."""
    found: "set[int]" = set()
    pending = [root]
    while pending:
        parent = pending.pop()
        for pid, above in table.items():
            if above == parent and pid not in found and pid != root:
                found.add(pid)
                pending.append(pid)
    return found


def _kill_tree(pid: int) -> None:
    """Ends a process and everything it started."""
    if _ON_WINDOWS:
        taskkill = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "taskkill.exe"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(pid)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False, creationflags=_NO_WINDOW)
        return
    try:
        leads = os.getpgid(pid) == pid  # started with a session of its own, so its group is everything it started
    except OSError:
        return
    children = [] if leads else sorted(descendants(parent_table(), pid))
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        for target in (None,) if leads else (pid, *children):
            with contextlib.suppress(OSError):
                if target is None:
                    os.killpg(pid, signal_number)
                else:
                    os.kill(target, signal_number)
        if signal_number == signal.SIGTERM:
            end = time.monotonic() + 5
            while time.monotonic() < end and process_began(pid) is not None:
                time.sleep(0.1)
            if process_began(pid) is None:
                return


# The record of what was started


def read_record(home: Path, name: str = RECORD) -> "dict | None":
    """The record of what KeepCool started, in the file of that name of the .keepcool folder (the one of the server of a config that names one, by default)."""
    try:
        return formats.read(home / name, "server")
    except FileNotFoundError:
        return None


def is_alive(record: dict) -> bool:
    """True if the process of the record is still the one that was started: same pid, and it began at the same moment."""
    return bool(record["began"]) and process_began(record["pid"]) == record["began"]


def _forget(home: Path, pid: int, name: str = RECORD) -> None:
    """Takes the record away if it is still the one of this process."""
    with contextlib.suppress(FileNotFoundError, formats.FormatError, TimeoutError):
        with locks.alone(home / name):
            record = read_record(home, name)
            if record is not None and record["pid"] == pid:
                (home / name).unlink()


# Asking the server


def _comfy(address: str) -> Comfy:
    try:
        return Comfy(address, request_s=ASK_S)
    except ComfyError as error:
        raise ServerError(str(error)) from None


def _listening(comfy: Comfy) -> bool:
    """True if something accepts connections at the address of comfy.

    Asked first, with a short wait, because on Windows a connection to a port where nobody listens is refused only after
    about two seconds, and a start asks several times. A listening socket takes a connection at once, even from a program
    that is busy: a wait this short cannot miss it.
    """
    try:
        with socket.create_connection((comfy._host, comfy._port), timeout=LISTEN_S):
            return True
    except OSError:
        return False


def _answering(comfy: Comfy) -> "Any | None":
    """What the server says of itself, None if nobody listens; something that is not ComfyUI is a ServerError."""
    if not _listening(comfy):
        return None
    try:
        return comfy.version()
    except Unreachable:
        return None
    except ComfyError as error:
        raise ServerError(f"Something answers at {comfy.address}, but it is not ComfyUI ({error}). Another program uses this port: choose another address with the config command, or end that program.") from None


def _queue_counts(comfy: Comfy) -> dict:
    queue = comfy.queue()
    jobs = [*queue.running, *queue.pending]
    return {"running": len(queue.running), "pending": len(queue.pending), "keepcool": sum(1 for job in jobs if job.round), "others": sum(1 for job in jobs if not job.round)}


def status(home: "str | Path | None" = None, config: "Settings | None" = None) -> dict:
    """What is known of ComfyUI: the address, whether it answers, whether KeepCool started it, the queue and the load of the card.

    config is the server asked about, if it is not the one of the machine config that names one (servers.py gives the servers of the list).
    """
    home = _home(home)
    config = config or settings(home)
    comfy = _comfy(config.address)
    record = read_record(home, config.record)
    ours = bool(record) and record["address"] == config.address and is_alive(record)
    result: dict = {"address": config.address, "running": False, "started_by_keepcool": ours, "pid": record["pid"] if ours else None, "log": record["log"] if ours else None}
    try:
        info = _answering(comfy)
    except ServerError as error:
        return {**result, "other_program": True, "problem": str(error), "queue": None, "load": load(home, config).as_dict()}
    if info is None:
        return {**result, "queue": None, "load": load(home, config).as_dict()}
    result.update(running=True, version=info.version, device=info.device)
    try:
        result["queue"] = _queue_counts(comfy)
    except ComfyError as error:
        result.update(queue=None, queue_problem=str(error))
    result["load"] = load(home, config).as_dict()
    return result


# Starting


def desktop_command(port: int, appdata: "str | Path", localappdata: "str | Path") -> "tuple[list[str] | None, Path | None, list[str]]":
    """The command that runs the server inside Comfy Desktop, the folder to run it in, and what is missing if it cannot be made.

    The base folder comes from config.json of the app (%APPDATA%/ComfyUI), its Python is the one in .venv of that folder, the
    server is the main.py inside the app (%LOCALAPPDATA%/Programs/ComfyUI), and the extra model paths are the file the app
    writes. The arguments are the ones the app gives, except that the server listens on 127.0.0.1 and the port asked for. An
    option that the server of this version no longer has (its cli_args.py says which it has) is not guessed: what is needed and
    gone is reported as missing, what is only a convenience (the folders of user, input, output and the database, which the
    base folder implies) is left out.
    """
    appdata, localappdata = Path(appdata), Path(localappdata)
    missing: "list[str]" = []
    base = None
    config_file = appdata / "ComfyUI" / "config.json"
    try:
        if config_file.stat().st_size > _MAX_FOREIGN_FILE:
            raise ValueError("it is far too big")
        found = json.loads(config_file.read_text(encoding="utf-8")).get("basePath")
        if not isinstance(found, str) or not found.strip():
            raise ValueError('it has no "basePath"')
        base = Path(found)
        if not base.is_dir():
            missing.append(f"the base folder {base}, which {config_file} names, is not a folder")
            base = None
    except FileNotFoundError:
        missing.append(f"the configuration of Comfy Desktop, {config_file}")
    except (OSError, ValueError, AttributeError, RecursionError) as error:
        missing.append(f"{config_file}, which cannot be read as the configuration of Comfy Desktop ({str(error)[:100]})")
    app = localappdata / "Programs" / "ComfyUI" / "resources" / "ComfyUI"
    main = app / "main.py"
    if not main.is_file():
        missing.append(f"the server of the app, {main}")
    extra = appdata / "ComfyUI" / "extra_models_config.yaml"
    if not extra.is_file():
        missing.append(f"the extra model paths of the app, {extra}")
    python = base / ".venv" / "Scripts" / "python.exe" if base else None
    if python is not None and not python.is_file():
        missing.append(f"the Python of ComfyUI, {python}")
    front = app / "web_custom_versions" / "desktop_app"
    options = _options_of(app / "comfy" / "cli_args.py")
    if options is None:
        missing.append(f"the list of the options of the server, {app / 'comfy' / 'cli_args.py'}")
    else:
        for needed in ("--base-directory", "--front-end-root", "--extra-model-paths-config", "--listen", "--port"):
            if needed not in options:
                missing.append(f"the option {needed}, which this version of the server does not have any more")
    if options is not None and "--front-end-root" in options and not front.is_dir():
        missing.append(f"the front end of the app, {front}")
    if missing or base is None or python is None or options is None:
        return None, None, missing
    arguments = [str(python), str(main)]
    for option, value in (("--user-directory", base / "user"), ("--input-directory", base / "input"), ("--output-directory", base / "output")):
        if option in options:
            arguments += [option, str(value)]
    arguments += ["--front-end-root", str(front), "--base-directory", str(base)]
    if "--database-url" in options:
        arguments += ["--database-url", "sqlite:///" + (base / "user" / "comfyui.db").as_posix()]
    arguments += ["--extra-model-paths-config", str(extra), "--listen", "127.0.0.1", "--port", str(port)]
    return arguments, base, []


def _options_of(path: Path) -> "set[str] | None":
    """The options a server declares in its cli_args.py, None if that file cannot be read."""
    try:
        if path.stat().st_size > _MAX_FOREIGN_FILE:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return set(_OPTION.findall(text))


def _desktop_folders() -> "tuple[Path, Path] | None":
    """The folders where Comfy Desktop keeps its configuration and its program, on Windows."""
    if not _ON_WINDOWS or not os.environ.get("APPDATA") or not os.environ.get("LOCALAPPDATA"):
        return None
    return Path(os.environ["APPDATA"]), Path(os.environ["LOCALAPPDATA"])


#: Where Comfy Desktop 2 keeps its registry, by folder name: the order in which they are looked for depends on the system.
_DESKTOP2_NAMES = ("Comfy Desktop", "comfyui-desktop-2")
_LOCAL = ("127.0.0.1", "localhost")
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9._+]+)")
_RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class _Unusable(Exception):
    """An installation that cannot be used; the message says why."""


def _foreign_json(path: Path) -> Any:
    """What a JSON file of another program holds. ValueError says why it cannot be read (too big, unreadable, not JSON)."""
    try:
        if path.stat().st_size > _MAX_FOREIGN_FILE:
            raise ValueError("it is far too big")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"{path} cannot be read ({str(error)[:100]})") from None


def _number(value: Any) -> "float | None":
    """A real number from a foreign file (a boolean is not one), or None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:  # an integer of hundreds of digits
            return None
        return number if math.isfinite(number) else None
    return None


def _normal(name: str) -> str:
    """The name of a package as PEP 503 writes it, so that comfy_aimdo, Comfy-Aimdo and comfy.aimdo are one."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _release_and_rest(version: str) -> "tuple[tuple[int, ...], tuple[str, int] | None, str] | None":
    """A version cut into its release numbers, its pre-release tag, and what follows; None if it does not look like one."""
    found = re.fullmatch(r"v?(\d+(?:\.\d+)*)(?:[-_.]?(alpha|beta|preview|pre|rc|a|b|c)[-_.]?(\d*))?(.*)", version)
    if not found:
        return None
    release = [int(one) for one in found.group(1).split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    tag = {"alpha": "a", "beta": "b", "preview": "rc", "pre": "rc", "c": "rc"}.get(found.group(2) or "", found.group(2))
    pre = (tag, int(found.group(3) or 0)) if tag else None
    return tuple(release), pre, re.sub(r"[-_.]+", ".", found.group(4)).strip(".")


def _same_version(installed: str, wanted: str) -> bool:
    """Whether two spellings of a version are the same one: 1.0 and 1.0.0, 2.0rc1 and 2.0.0-rc1. A local part (+cu121) of the
    installed version counts only if the pin has one."""
    have, want = installed.strip().lower(), wanted.strip().lower()
    if "+" not in want:
        have = have.split("+", 1)[0]
    if have == want:
        return True
    left, right = _release_and_rest(have), _release_and_rest(want)
    return left is not None and left == right


def _site_packages(venv_folder: Path, system: str) -> "Path | None":
    """The site-packages of a virtual environment: on Windows Lib/site-packages; elsewhere the lib/pythonX.Y that pyvenv.cfg
    names, else the highest one there is (compared as numbers: python3.10 is after python3.9)."""
    if system == "win32":
        site = venv_folder / "Lib" / "site-packages"
        return site if site.is_dir() else None
    try:
        for line in (venv_folder / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in ("version", "version_info"):
                numbers = re.match(r"\s*(\d+)\.(\d+)", value)
                if numbers and (venv_folder / "lib" / f"python{numbers.group(1)}.{numbers.group(2)}" / "site-packages").is_dir():
                    return venv_folder / "lib" / f"python{numbers.group(1)}.{numbers.group(2)}" / "site-packages"
    except OSError:
        pass

    def numbers_of(path: Path) -> "tuple[int, ...]":
        return tuple(int(one) for one in re.findall(r"\d+", path.parent.name))

    found = [one for one in (venv_folder / "lib").glob("python*/site-packages") if one.is_dir()]
    return max(found, key=numbers_of) if found else None


def _pinned_problems(code: Path, python: Path, system: str) -> "list[str]":
    """The packages that the requirements.txt of the server pins, and that its environment lacks or has in another version.

    Only lines of the exact form name==version count; anything with a marker, an extra, a URL or another comparison is not a pin.
    An environment that is not found (no pyvenv.cfg next to the folder of the Python, no site-packages) is not checked, and
    neither is a requirements file that cannot be read: nothing is said then, because nothing is known.
    """
    try:
        if (code / "requirements.txt").stat().st_size > _MAX_FOREIGN_FILE:
            return []
        lines = (code / "requirements.txt").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    pins: "list[tuple[str, str]]" = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if any(mark in line for mark in ";[@><~!"):
            continue
        found = _PIN.fullmatch(line)
        if found:
            pins.append((found.group(1), found.group(2)))
    venv_folder = python.parent.parent
    if not pins or not (venv_folder / "pyvenv.cfg").is_file():
        return []
    try:
        site = _site_packages(venv_folder, system)
        if site is None:
            return []
        installed: "dict[str, set[str]]" = {}
        for entry in site.iterdir():
            stem = entry.name[: -len(".dist-info")] if entry.name.endswith(".dist-info") else entry.name[: -len(".egg-info")] if entry.name.endswith(".egg-info") else None
            if stem is None:
                continue
            if entry.name.endswith(".egg-info"):
                stem = re.sub(r"-py\d+(?:\.\d+)*$", "", stem)
            name, _, version = stem.rpartition("-")
            if name:
                installed.setdefault(_normal(name), set()).add(version)
    except OSError:
        return []
    problems = []
    for name, wanted in pins:
        have = installed.get(_normal(name))
        if have is None:
            problems.append(f"{name} is missing, wanted {wanted}")
        elif not any(_same_version(one, wanted) for one in have):
            problems.append(f"{name} {sorted(have)[0]}, wanted {wanted}")
    return problems


def _dependency_reason(code: Path, python: Path, system: str, advice: str) -> "str | None":
    problems = _pinned_problems(code, python, system)
    if not problems:
        return None
    more = f" and {len(problems) - 3} more" if len(problems) > 3 else ""
    return f"its environment does not match the requirements of its ComfyUI ({'; '.join(problems[:3])}{more}). {advice}"


def _launch_options(text: str, declared: "set[str]") -> "tuple[list[str], list[str], list[str]]":
    """The arguments that an app keeps for its server, cut down to the ones KeepCool can pass on.

    Returns what is kept, in order; what is left out because the app prepares it before it launches (the manager); and what is
    left out because the server does not declare it. --port and --listen are dropped without a word: KeepCool sets them.
    A ValueError says that the text cannot be split (a quote that is never closed).
    """
    # The same way on every system: quotes work anywhere in a word (--output-directory="D:\My Images"), and a backslash is only a
    # backslash, because the apps write Windows paths into these lines.
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    tokens = list(lexer)
    groups: "list[list[str]]" = []
    stray: "list[str]" = []
    for token in tokens:
        if token.startswith("-"):
            groups.append([token])
        elif groups:
            groups[-1].append(token)
        else:
            stray.append(token)
    kept: "list[str]" = []
    manager: "list[str]" = []
    unknown: "list[str]" = [" ".join(stray)] if stray else []
    for group in groups:
        name = group[0].split("=", 1)[0]
        if name in ("--port", "--listen"):
            continue
        if name.startswith("--enable-manager"):
            manager.append(" ".join(group))
        elif name not in declared:
            unknown.append(" ".join(group))
        else:
            kept += group
    return kept, manager, unknown


def _launch_warnings(source: str, manager: "list[str]", unknown: "list[str]") -> "list[str]":
    """What was left out of the arguments of `source`, in words."""
    said = []
    if manager:
        said.append(f"Left out of the arguments of {source}: {', '.join(manager)} (the app prepares the manager before it launches the server, and KeepCool does not).")
    if unknown:
        said.append(f"Left out of the arguments of {source}: {', '.join(unknown)} (this server does not have such an option).")
    return said


def _server_options(code: Path) -> "set[str]":
    """The options the server in code declares; _Unusable if they cannot be read or --listen and --port are gone."""
    path = code / "comfy" / "cli_args.py"
    options = _options_of(path)
    if options is None:
        raise _Unusable(f"the list of the options of the server, {path}, cannot be read")
    for needed in ("--listen", "--port"):
        if needed not in options:
            raise _Unusable(f"the option {needed}, which this version of the server does not have any more")
    return options


def _absolute(value: Any) -> bool:
    """Whether a path from a foreign file is text and absolute: a relative one would be taken from the folder the program runs
    in, which is a project."""
    return isinstance(value, str) and bool(value) and Path(value).is_absolute()


def _first_file(candidates: "list[Path]") -> "Path | None":
    return next((one for one in candidates if one.is_file()), None)


def _python_in(venv_folder: Path, system: str) -> "list[Path]":
    """Where the Python of a virtual environment is, by system, best first."""
    if system == "win32":
        return [venv_folder / "Scripts" / "python.exe"]
    return [venv_folder / "bin" / "python3", venv_folder / "bin" / "python"]


def desktop2_places(system: str, environ: "dict[str, str] | os._Environ[str]", home: "str | Path") -> "tuple[list[Path], list[Path], str] | None":
    """Where Comfy Desktop 2 keeps its registry and its settings on this system, in the order they are looked for, or None.

    The two lists go together: the settings of the i-th registry folder are in the i-th settings folder, and in the registry
    folder itself if they are not. On Windows and macOS the two are one folder; on Linux the settings follow XDG_CONFIG_HOME.
    """
    home = Path(home)
    if system == "win32":
        if not environ.get("APPDATA"):
            return None
        registry = [Path(environ["APPDATA"]) / name for name in _DESKTOP2_NAMES]
        return registry, list(registry), system
    if system == "darwin":
        registry = [home / "Library" / "Application Support" / name for name in _DESKTOP2_NAMES]
        return registry, list(registry), system

    def xdg(variable: str, fallback: Path) -> Path:
        value = environ.get(variable)
        return Path(value) if value and Path(value).is_absolute() else fallback  # the rule of XDG: a relative path counts for nothing

    names = tuple(reversed(_DESKTOP2_NAMES))
    data, config = xdg("XDG_DATA_HOME", home / ".local" / "share"), xdg("XDG_CONFIG_HOME", home / ".config")
    return [data / name for name in names], [config / name for name in names], system


def comfy_cli_places(system: str, home: "str | Path") -> "tuple[list[Path], Path, str]":
    """The folder where comfy-cli keeps its config.ini on this system, the home folder, and the system."""
    home = Path(home)
    if system == "win32":
        folder = home / "AppData" / "Local" / "comfy-cli"
    elif system == "darwin":
        folder = home / "Library" / "Application Support" / "comfy-cli"
    else:
        folder = home / ".config" / "comfy-cli"
    return [folder], home, system


def _system() -> str:
    return "win32" if _ON_WINDOWS else ("darwin" if sys.platform == "darwin" else "linux")


def _desktop2_folders() -> "tuple[list[Path], list[Path], str] | None":
    """Where Comfy Desktop 2 would be on this machine (see desktop2_places); tests put nothing or a folder of their own here."""
    try:
        return desktop2_places(_system(), os.environ, Path.home())
    except (RuntimeError, KeyError):
        return None


def _comfy_cli_folders() -> "tuple[list[Path], Path, str] | None":
    """Where comfy-cli would keep its configuration on this machine (see comfy_cli_places)."""
    try:
        return comfy_cli_places(_system(), Path.home())
    except (RuntimeError, KeyError):
        return None


def _desktop2_record(port: int, record: dict, settings: dict, dirs: "list[Path]", system: str) -> "tuple[list[str], Path, str, list[str]]":
    """The command for one record of the registry, or _Unusable with the reason. dirs are the folders of the instance files."""
    name = record["name"] if isinstance(record.get("name"), str) and record["name"].strip() else str(record.get("id", "unnamed"))
    status = record.get("status")
    if status is not None and status != "installed":
        raise _Unusable(f"its status is {json.dumps(status)[:40]}, not installed")
    if not _absolute(record["installPath"]):
        raise _Unusable(f"its folder, {record['installPath']}, is not an absolute path")
    install = Path(record["installPath"])
    nested = install / "ComfyUI"
    code = nested if nested.is_dir() else install
    main = code / "main.py"
    if not main.is_file():
        raise _Unusable(f"there is no server (main.py) in {code}")
    adopted = record.get("adopted") is True
    if adopted:
        given = record.get("adoptedPythonPath")
        python = Path(given) if isinstance(given, str) and given else None
        if python is None or not _absolute(given) or not python.is_file():
            raise _Unusable(f"the Python it adopted, {given if isinstance(given, str) else 'none'}, is not a file with an absolute path")
    else:
        python = _first_file(_python_in(code / ".venv", system) + _python_in(install / "envs" / "default", system))
        if python is None:
            raise _Unusable(f"it has no Python in {code / '.venv'} or in {install / 'envs' / 'default'}")
    options = _server_options(code)
    problem = _dependency_reason(code, python, system, "Open the app once so that it prepares the environment, or give a start command.")
    if problem:
        raise _Unusable(problem)
    arguments = [str(python), "-s", str(main)]

    def add(option: str, value: str) -> None:
        if option in options:
            arguments.extend([option, value])

    if adopted:
        base = record.get("adoptedBaseDir")
        if not _absolute(base):
            raise _Unusable("it adopted a Python but names no base folder with an absolute path (adoptedBaseDir)")
        add("--base-directory", base)
        add("--user-directory", str(Path(base) / "user"))
        add("--database-url", "sqlite:///" + (Path(base) / "user" / "comfyui.db").as_posix())
    instance_id = record.get("id")
    if isinstance(instance_id, str) and _RECORD_ID.fullmatch(instance_id):
        for folder in reversed(dirs):
            yaml = folder / "instance-model-paths" / (instance_id + ".yaml")
            if yaml.is_file():
                add("--extra-model-paths-config", str(yaml))
                break
    warnings: "list[str]" = []
    for kind, shared in (("input", "useSharedInput"), ("output", "useSharedOutput")):
        key = kind + "Dir"
        sources = ([("the shared settings", settings.get(key))] if record.get(shared) is not False else []) + [("the installation", record.get(key))]
        for source, wanted in sources:
            if isinstance(wanted, str) and wanted:
                if _absolute(wanted):
                    add(f"--{kind}-directory", wanted)
                    break
                warnings.append(f"The {kind} folder of {source}, {wanted}, is not an absolute path, so it is not used.")
    launch = record.get("launchArgs")
    if launch is not None and not isinstance(launch, str):
        raise _Unusable("its launch arguments (launchArgs) are not text")
    if launch:
        try:
            kept, manager, unknown = _launch_options(launch, options)
        except ValueError as error:
            raise _Unusable(f"its launch arguments cannot be split ({str(error)[:60]})") from None
        arguments += kept
        warnings += _launch_warnings(f"the installation {name}", manager, unknown)
    arguments += ["--listen", "127.0.0.1", "--port", str(port)]
    return arguments, install, f"the server of the Comfy Desktop 2 installation {name}", warnings


def desktop2_command(port: int, registry_dirs: "list[Path]", settings_dirs: "list[Path]", system: str) -> "tuple[list[str] | None, Path | None, str, list[str]] | None":
    """The command that runs the server of a Comfy Desktop 2 installation, without opening the app.

    None if Comfy Desktop 2 is not installed (no installations.json in any of the folders). Otherwise (arguments, folder to run
    in, how, warnings) of the installation used most recently that can be used; or, if none can, arguments and folder are None
    and the last item says why not, installation by installation. Every file of the app is foreign: a bad one is a reason, never
    an exception. Run from the folder of the installation, with the arguments the app gives, except that the server listens on
    127.0.0.1 and the port asked for. An option the server does not declare is left out, not guessed.
    """
    how = "the server of Comfy Desktop 2"
    index = next((i for i, one in enumerate(registry_dirs) if (Path(one) / "installations.json").is_file()), None)
    if index is None:
        return None
    registry = Path(registry_dirs[index])
    own = Path(settings_dirs[index]) if index < len(settings_dirs) else registry
    dirs = [own, registry]  # where settings.json is looked for; the instance files are looked for the other way round
    try:
        records = _foreign_json(registry / "installations.json")
        if not isinstance(records, list):
            raise ValueError(f"{registry / 'installations.json'} is not a list of installations")
        settings: Any = {}
        found = next((one / "settings.json" for one in dirs if (one / "settings.json").is_file()), None)
        if found is not None:
            settings = _foreign_json(found)
            if not isinstance(settings, dict):
                raise ValueError(f"{found} is not a table of settings")
    except ValueError as error:
        return None, None, how, [str(error)]
    local = [(i, one) for i, one in enumerate(records) if isinstance(one, dict) and isinstance(one.get("installPath"), str) and one["installPath"]]
    local.sort(key=lambda pair: (_latest(pair[1]) is None, -(_latest(pair[1]) or 0.0)))
    reasons = []
    for _, record in local:
        try:
            arguments, folder, how, warnings = _desktop2_record(port, record, settings, dirs, system)
        except _Unusable as error:
            reasons.append(f"the installation {record.get('name') if isinstance(record.get('name'), str) else record.get('id', 'unnamed')}: {error}")
            continue
        return arguments, folder, how, warnings
    return None, None, how, reasons or [f"{registry / 'installations.json'} lists no installation on this machine (a cloud one has no server to start)"]


def _latest(record: dict) -> "float | None":
    """When an installation was last launched or stopped, in the milliseconds the app writes, or None if it says neither."""
    values = [one for one in (_number(record.get("lastLaunchedAt")), _number(record.get("lastStoppedAt"))) if one is not None]
    return max(values) if values else None


def comfy_cli_command(port: int, config_dirs: "list[Path]", home: "str | Path", system: str) -> "tuple[list[str] | None, Path | None, str, list[str]] | None":
    """The command that runs the server of a comfy-cli workspace.

    None if comfy-cli is not there (no config.ini, and no ComfyUI in its default folder). Otherwise (arguments, folder, how,
    warnings), or arguments and folder None with the reasons. The workspace is the default one of config.ini, else the
    most recent one, else the default folder, the first of them that has a main.py. The launch extras of config.ini belong to the
    default workspace and are passed only to that one.
    """
    home = Path(home)
    how = "the server of the comfy-cli workspace"
    fallback = home / ("comfy" if system not in ("win32", "darwin") else "Documents/comfy") / "ComfyUI"
    config_file = next((Path(one) / "config.ini" for one in config_dirs if (Path(one) / "config.ini").is_file()), None)
    if config_file is None and not (fallback / "main.py").is_file():
        return None
    values: "dict[str, str]" = {}
    if config_file is not None:
        parser = configparser.ConfigParser(interpolation=None)
        try:
            if config_file.stat().st_size > _MAX_FOREIGN_FILE:
                raise ValueError("it is far too big")
            raw = config_file.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:  # comfy-cli writes the file in the encoding of the platform
                text = raw.decode(locale.getpreferredencoding(False))
            parser.read_string(text)
            values = {key: value.strip().strip("\"'") for key, value in parser.defaults().items()}
        except (OSError, ValueError, configparser.Error) as error:
            return None, None, how, [f"{config_file} cannot be read ({str(error)[:100]})"]
    workspace, is_default = None, False
    skipped: "list[str]" = []
    for key in ("default_workspace", "recent_workspace"):
        if values.get(key) and not _absolute(values[key]):
            skipped.append(f"{key} {values[key]} is not an absolute path")
        elif values.get(key) and (Path(values[key]) / "main.py").is_file():
            workspace, is_default = Path(values[key]), key == "default_workspace"
            break
    if workspace is None and (fallback / "main.py").is_file():
        workspace = fallback
    if workspace is None:
        return None, None, how, [f"no workspace with a main.py: {config_file} names none that has one" + "".join(f" ({one})" for one in skipped) + f", and {fallback} has none"]
    how = f"the server of the comfy-cli workspace {workspace}"
    python = _first_file(_python_in(workspace / ".venv", system) + _python_in(workspace / "venv", system))
    if python is None:
        return None, None, how, [f"the workspace {workspace} has no Python of its own (.venv or venv in it): give a start command"]
    try:
        options = _server_options(workspace)
    except _Unusable as error:
        return None, None, how, [f"the workspace {workspace}: {error}"]
    problem = _dependency_reason(workspace, python, system, "Update the workspace (comfy update, or pip install -r requirements.txt in its environment), or give a start command.")
    if problem:
        return None, None, how, [f"the workspace {workspace}: {problem}"]
    arguments = [str(python), str(workspace / "main.py")]
    warnings: "list[str]" = []
    extras = values.get("default_launch_extras") if is_default else None
    if extras:
        try:
            kept, manager, unknown = _launch_options(extras, options)
        except ValueError as error:
            return None, None, how, [f"the launch extras of {config_file} cannot be split ({str(error)[:60]})"]
        arguments += kept
        warnings = _launch_warnings("the launch extras of comfy-cli", manager, unknown)
    warnings = [f"Not used: {one}." for one in skipped] + warnings
    arguments += ["--listen", "127.0.0.1", "--port", str(port)]
    return arguments, workspace, how, warnings


def _desktop1_way(port: int, folders: "tuple[Path, Path] | None") -> "tuple[list[str] | None, Path | None, str, list[str]] | None":
    """Comfy Desktop 1 in the shape of the other ways: None if it is not installed (no config.json of the app)."""
    how = "the server inside Comfy Desktop"
    if folders is None or not (Path(folders[0]) / "ComfyUI" / "config.json").exists():
        return None
    arguments, base, missing = desktop_command(port, *folders)
    if arguments is None or base is None:
        return None, None, how, ["it is not as KeepCool expects (an update may have changed it). Missing: " + "; ".join(missing)]
    problem = _dependency_reason(Path(folders[1]) / "Programs" / "ComfyUI" / "resources" / "ComfyUI", base / ".venv" / "Scripts" / "python.exe", "win32", "Open the app once so that it prepares the environment, or give a start command.")
    if problem:
        return None, None, how, [problem]
    return arguments, base, how, []


def _plan(config: Settings) -> "tuple[str, list[str], Path, bool, list[str]]":
    """How to start the server: a name for the way, the command, the folder to run it in, whether to check that the server sees
    a checkpoint (every way but the start command of the machine), and the warnings about the way.

    After the start command, each way that is installed on this machine is tried in turn: Comfy Desktop 1, Comfy Desktop 2, comfy-cli.
    The first that gives a command wins; one that is installed and cannot be used is told in the error if none can.
    """
    if config.start_command:
        program = rounds.find_program(config.start_command[0], Path.home())
        if program is None:
            raise ServerError(f"The start command of the machine config names a program that is not there: {json.dumps(config.start_command[0])} (a name without a folder is looked for in the PATH only). Fix it with: python kc.py comfy config --start-command '[...]'")
        return "the start command of the machine config", [program, *config.start_command[1:]], Path.home(), False, []
    asked = (
        "Give the address of a ComfyUI that is running (python kc.py comfy config --address http://127.0.0.1:PORT), or the command that starts one (python kc.py comfy config --start-command '[\"python\", \"main.py\", \"--port\", \"8188\"]')."
    )
    _, host, port = Comfy._check_address(config.address, False)
    desktop1, desktop2, cli = _desktop_folders(), _desktop2_folders(), _comfy_cli_folders()
    ways: "list[tuple[str, Callable[[], Any]]]" = [("Comfy Desktop 1", lambda: _desktop1_way(port, desktop1))]
    if desktop2 is not None:
        ways.append(("Comfy Desktop 2", lambda: desktop2_command(port, *desktop2)))
    if cli is not None:
        ways.append(("comfy-cli", lambda: comfy_cli_command(port, *cli)))
    unusable: "list[str]" = []
    for label, way in ways:
        try:
            found = way()
        except (OSError, ValueError, RecursionError) as error:  # a folder that may not be read, a path that is not one
            unusable.append(f"{label} may be installed but cannot be used: a file or folder could not be read ({str(error)[:100]}).")
            continue
        if found is None:
            continue
        if host not in _LOCAL:
            raise ServerError(f"No ComfyUI answers at {config.address}, and the server of {label} is only started on 127.0.0.1. Use an address with 127.0.0.1, or give a start command. {asked}")
        arguments, folder, how, notes = found
        if arguments is not None and folder is not None:
            return how, arguments, folder, True, notes
        unusable.append(f"{label} is installed but cannot be used: " + "; ".join(note.rstrip(".") for note in notes) + ".")
    if not unusable:
        raise ServerError(f"No ComfyUI answers at {config.address}, and KeepCool has no command to start one on this system. {asked}")
    raise ServerError(f"No ComfyUI answers at {config.address}, and no server was started. " + " ".join(unusable) + f" {asked}")


#: The processes this program started, kept so that Python does not complain, when one is dropped, that it is still running.
_children: "list[subprocess.Popen[bytes]]" = []


def _reap() -> None:
    """Forgets the children that have ended."""
    _children[:] = [child for child in _children if child.poll() is None]


def _spawn(home: Path, arguments: "list[str]", folder: Path, name: str = LOG) -> "subprocess.Popen[bytes]":
    """Starts the process with its output in the log, which is replaced: the one before becomes comfyui.log.1."""
    log = home / name
    if log.exists():
        try:
            os.replace(log, home / (name + ".1"))
        except OSError:
            pass  # the log is opened empty below anyway
    group: "dict[str, Any]" = {"creationflags": _NO_WINDOW} if _ON_WINDOWS else {"start_new_session": True}
    environment = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        with open(log, "wb") as out:
            _reap()
            _children.append(subprocess.Popen(arguments, cwd=folder, env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **group))
            return _children[-1]
    except (OSError, ValueError) as error:
        raise ServerError(f"The server could not be started: {error}") from None


def _log_tail(path: "str | Path") -> str:
    try:
        with open(path, "rb") as log:
            log.seek(0, os.SEEK_END)
            log.seek(max(0, log.tell() - 8000))
            text = log.read().decode("utf-8", "replace").strip()[-LOG_TAIL:]
    except OSError:
        return "the log cannot be read."
    return text or "nothing."


def start(home: "str | Path | None" = None, *, wait_s: float = START_WAIT_S, poll_s: float = START_POLL_S, config: "Settings | None" = None) -> dict:
    """Makes sure a server answers at the address of this machine, and says what was done.

    If one answers already it is used. If KeepCool started one that has not answered yet (another session a moment ago), it is
    waited for. Otherwise one is started, and waited for until it answers: wait_s seconds. The result has "started" (this call
    started it), "how", "address", "version", "pid" and "log" when KeepCool started it, and "warnings". If the server ends, or
    does not answer in time, ServerError says what its log says.

    Two sessions that start at once make one server: the check and the start are done with the lock of the record held, and
    only that (the waiting is not, because a lock held that long would count as left behind by a crash).

    config is the server to start, if it is not the one of the machine config that names one (servers.py gives the servers of the list): it has its own
    record and its own log, so that servers of the list never write into each other's files.
    """
    home = _home(home)
    config = config or settings(home)
    comfy = _comfy(config.address)
    found = _answering(comfy)
    if found is not None:
        return _already(home, config, found)
    home.mkdir(parents=True, exist_ok=True)
    process: "subprocess.Popen[bytes] | None" = None
    checking = False
    plan_warnings: "list[str]" = []
    try:
        with locks.alone(home / config.record):  # a session that was first has recorded its server by now, and that is found below
            record = read_record(home, config.record)
            if record is not None and is_alive(record):
                if record["address"] != config.address:
                    raise ServerError(f"KeepCool started a server earlier (process {record['pid']}), which was to answer at {record['address']} and does not answer there now, and the machine config says {config.address}. Stop it with the stop command, or put that address back.")
                how, pid, began, log = "waited for the server that another session started", record["pid"], record["began"], record["log"]
            else:
                how, arguments, folder, checking, plan_warnings = _plan(config)
                process = _spawn(home, arguments, folder, config.log)
                pid, log = process.pid, str(home / config.log)
                began = process_began(pid) or ""
                formats.write(home / config.record, "server", {"pid": pid, "began": began, "started": formats.timestamp(), "address": config.address, "log": log, "command": arguments})
    except TimeoutError as error:
        raise ServerError(str(error)) from None
    warnings = list(plan_warnings) + ([] if began else ["The system would not say when the server began, so KeepCool cannot tell it from another process later: the stop command will not stop it."])
    started_at = time.monotonic()
    end = started_at + wait_s
    while True:
        found = _answering_while_starting(comfy)
        if found is not None:
            break
        ended = process.poll() is not None if process is not None else (bool(began) and process_began(pid) != began)
        if ended:
            _forget(home, pid, config.record)
            code = f" with the code {process.returncode}" if process is not None else ""
            raise ServerError(f"ComfyUI ended{code} before it answered. Its log ({log}) says:\n{_log_tail(log)}")
        if time.monotonic() > end:
            raise ServerError(f"ComfyUI does not answer at {config.address} after {wait_s:g} seconds. It is still running (process {pid}) and may be loading: run the start command again to go on waiting. Its log ({log}) says:\n{_log_tail(log)}")
        time.sleep(poll_s)
    if checking:
        warnings += _checkpoint_warnings(comfy)
    return {"started": process is not None, "how": how, "address": config.address, "version": found.version, "pid": pid, "log": log, "waited_s": round(time.monotonic() - started_at, 1), "warnings": warnings}


def _answering_while_starting(comfy: Comfy) -> "Any | None":
    """Like _answering, but what is not ComfyUI is no answer yet: a server that is not up may be taking the port."""
    if not _listening(comfy):
        return None
    try:
        return comfy.version()
    except ComfyError:
        return None


def _checkpoint_warnings(comfy: Comfy) -> "list[str]":
    """Comfy Desktop started with the wrong base folder sees no model, and every workflow is then refused: say so at once."""
    try:
        if comfy.available("CheckpointLoaderSimple", "ckpt_name"):
            return []
        return ["The server offers no checkpoint at all. Its base folder may be wrong, or the models are not downloaded yet: nothing can be drawn until a checkpoint is there."]
    except ComfyError as error:
        return [f"Whether the server offers a checkpoint could not be asked: {error}"]


def _already(home: Path, config: Settings, info: Any) -> dict:
    record = read_record(home, config.record)
    ours = bool(record) and record["address"] == config.address and is_alive(record)
    return {"started": False, "how": "already running" + (" (started by KeepCool)" if ours else ""), "address": config.address, "version": info.version, "pid": record["pid"] if ours else None, "log": record["log"] if ours else None, "waited_s": 0.0, "warnings": []}


def ensure(home: "str | Path | None" = None, *, wait_s: float = START_WAIT_S, poll_s: float = START_POLL_S, start_it: bool = True, config: "Settings | None" = None) -> "tuple[Comfy, bool]":
    """A client of the server of this machine, started if there was none, and whether this call started it.

    With start_it false a server that is not running is a ServerError, and nothing is started.
    """
    if not start_it:
        comfy = _comfy((config or settings(_home(home))).address)
        if _answering(comfy) is None:
            raise ServerError(f"ComfyUI is not running at {comfy.address}.")
        return Comfy(comfy.address), False
    result = start(home, wait_s=wait_s, poll_s=poll_s, config=config)
    return Comfy(result["address"]), result["started"]


# Stopping and freeing


@contextlib.contextmanager
def drawing(home: "str | Path | None" = None) -> Iterator[None]:
    """For as long as it lasts, this process is one that draws, and no other process of this machine stops the server under it.

    A run sends its pictures one at a time, so between two of them the queue is empty and says nothing. The note is kept on this
    machine only: when the server is on another machine, a "comfy stop" typed over there does not know of a run that draws from
    here, and between two pictures it may stop the server. The run then stops with the server unreachable, and the same command
    run again goes on from the pictures that are missing.
    """
    folder = _home(home) / DRAWING
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{os.getpid()}-{secrets.token_hex(4)}.json"
    formats.create(path, "drawing", {"pid": os.getpid(), "began": process_began(os.getpid()) or "", "started": formats.timestamp()})
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def others_drawing(home: "str | Path | None" = None) -> "list[int]":
    """The processes, other than this one, that are drawing now. What a process that is gone left behind is removed."""
    found = []
    folder = _home(home) / DRAWING
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            one = formats.read(path, "drawing")
        except (OSError, formats.FormatError):
            continue
        if not one["began"] or process_began(one["pid"]) != one["began"]:
            with contextlib.suppress(OSError):
                path.unlink()
        elif one["pid"] != os.getpid():
            found.append(one["pid"])
    return sorted(set(found))


#: How the refusal to stop a server that has jobs begins: the machine that asks over ssh tells this refusal from any other error by it.
HAS_JOBS = "The server has jobs:"


def refuse_if_drawing(home: "str | Path | None" = None) -> None:
    """ServerError if another process is drawing."""
    others = others_drawing(home)
    if others:
        raise ServerError(f"Another run of KeepCool is drawing (process {', '.join(map(str, others))}), so the server is not stopped. Wait for it, or stop that run first.")


def stop(home: "str | Path | None" = None, config: "Settings | None" = None) -> dict:
    """Stops the server that KeepCool started, and only that one: same pid and same beginning, with its children.

    Not stopped when another run of this machine is drawing (see drawing(); a run that draws from another machine is not known here), when the queue has anything in it, whoever sent it, or when the queue
    cannot be read: a server that cannot be asked may be busy. A record of a process that is gone, or of a number that another program has now, is only removed.
    config is the server of the list to stop, if it is not the one of the machine config that names one.
    """
    home = _home(home)
    name = config.record if config is not None else RECORD
    record = read_record(home, name)
    if record is None:
        raise ServerError("KeepCool has not started a server on this machine (nothing is recorded), so it stops none. A server that somebody else started is theirs to stop.")
    if not is_alive(record):
        _forget(home, record["pid"], name)
        same = process_began(record["pid"]) is not None
        return {"stopped": False, "reason": "the process that KeepCool started is gone" + (f"; process {record['pid']} now is another program, and was left alone" if same else ""), "pid": record["pid"]}
    refuse_if_drawing(home)
    comfy = _comfy(record["address"])
    try:
        counts = _queue_counts(comfy)
    except ComfyError as error:
        raise ServerError(f"The queue of the server at {record['address']} cannot be read ({error}), so it is not stopped: it may be busy, or still starting.") from None
    if counts["running"] or counts["pending"]:
        raise ServerError(f"{HAS_JOBS} {counts['running']} running and {counts['pending']} waiting ({counts['keepcool']} from KeepCool, {counts['others']} from other programs). It is not stopped while it has any.")
    _kill_tree(record["pid"])
    end = time.monotonic() + STOP_WAIT_S
    while process_began(record["pid"]) == record["began"] and time.monotonic() < end:
        time.sleep(0.1)
    if process_began(record["pid"]) == record["began"]:
        raise ServerError(f"The server (process {record['pid']}) is still there {STOP_WAIT_S:g} seconds after it was told to end.")
    while _listening(comfy) and time.monotonic() < end:  # its last threads may hold the port a moment longer, and a start right after would take it for a server that answers
        time.sleep(0.1)
    _forget(home, record["pid"], name)
    return {"stopped": True, "pid": record["pid"], "address": record["address"]}


def free(home: "str | Path | None" = None, config: "Settings | None" = None) -> dict:
    """Unloads the models and frees the video memory, only when the queue is empty."""
    config = config or settings(home)
    comfy = _comfy(config.address)
    if _answering(comfy) is None:
        raise ServerError(f"Nobody answers at {config.address}, so there is nothing to free.")
    try:
        freed = comfy.free()
    except ComfyError as error:
        raise ServerError(str(error)) from None
    return {"freed": freed, "reason": None if freed else "the queue is not empty: the memory is in use"}


# The load of the card


@dataclass(frozen=True)
class Program:
    """A program that uses the card, as nvidia-smi lists it. memory_mb is None where the driver does not say."""

    pid: int
    name: str
    memory_mb: "int | None"


@dataclass(frozen=True)
class Load:
    """How busy the graphics card is, and with whose work.

    held_by_comfyui_mb is what the server answering at the address holds on the card; it is not counted against the card, and
    neither is the use of the processor of the card while that server has jobs. If the load is not known, known is false and
    why_unknown says why.
    """

    known: bool
    why_unknown: "str | None" = None
    gpu_percent: "float | None" = None
    total_mb: "float | None" = None
    used_mb: "float | None" = None
    held_by_comfyui_mb: float = 0.0
    comfyui_has_jobs: bool = False
    programs: "list[Program]" = field(default_factory=list)

    @property
    def free_for_comfyui_mb(self) -> "float | None":
        """What ComfyUI could use: what is free, and what it holds itself."""
        return None if self.total_mb is None or self.used_mb is None else self.total_mb - self.used_mb + min(self.held_by_comfyui_mb, self.used_mb)

    def busy_because(self, config: Settings) -> "str | None":
        """Why the card counts as busy by the limits of config, in words; None if it does not."""
        if not self.known:
            return None
        reasons = []
        if config.wait_below_free_vram_mb and self.free_for_comfyui_mb is not None and self.free_for_comfyui_mb < config.wait_below_free_vram_mb:
            reasons.append(f"only {self.free_for_comfyui_mb:.0f} MiB of video memory are free for ComfyUI, and it needs {config.wait_below_free_vram_mb:g}")
        if config.wait_above_gpu_percent and not self.comfyui_has_jobs and self.gpu_percent is not None and self.gpu_percent > config.wait_above_gpu_percent:
            reasons.append(f"the card is working at {self.gpu_percent:g}%, above the {config.wait_above_gpu_percent:g}% allowed")
        if not reasons:
            return None
        who = ", ".join(f"{program.name} (process {program.pid}{'' if program.memory_mb is None else f', {program.memory_mb} MiB'})" for program in self.programs)
        return "; ".join(reasons) + (f". Programs on the card: {who}" if who else ". nvidia-smi names no program using the card")

    @classmethod
    def from_dict(cls, told: dict) -> "Load":
        """A load as another KeepCool told it with as_dict (over ssh): what is not a number there is not believed, and the load is then not known."""
        def number(name: str) -> "float | None":
            value = told.get(name)
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else None

        if told.get("known") is not True:
            return cls(False, str(told.get("why_unknown") or "the load of the card is not known there"))
        held = number("held_by_comfyui_mb")
        total, used = number("total_mb"), number("used_mb")
        if total is None or used is None:
            return cls(False, "what was told of the card there is not a load")
        return cls(True, None, number("gpu_percent"), total, used, held or 0.0, told.get("comfyui_has_jobs") is True, [])

    def as_dict(self) -> dict:
        return {
            "known": self.known,
            "why_unknown": self.why_unknown,
            "gpu_percent": self.gpu_percent,
            "total_mb": self.total_mb,
            "used_mb": self.used_mb,
            "held_by_comfyui_mb": self.held_by_comfyui_mb,
            "free_for_comfyui_mb": self.free_for_comfyui_mb,
            "comfyui_has_jobs": self.comfyui_has_jobs,
            "programs": [{"pid": program.pid, "name": program.name, "memory_mb": program.memory_mb} for program in self.programs],
        }


def _smi(program: str, query: "list[str]") -> str:
    """The output of nvidia-smi for a query, in no window, with a time limit and a limit to its output; ServerError otherwise."""
    try:
        done = subprocess.run([program, *query, "--format=csv,noheader,nounits"], stdin=subprocess.DEVNULL, capture_output=True, timeout=SMI_TIMEOUT_S, check=False, creationflags=_NO_WINDOW if _ON_WINDOWS else 0)
    except subprocess.TimeoutExpired:
        raise ServerError(f"nvidia-smi did not answer within {SMI_TIMEOUT_S:g} seconds") from None
    except (OSError, ValueError) as error:
        raise ServerError(f"nvidia-smi could not be run ({error})") from None
    said = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0:
        raise ServerError(f"nvidia-smi ended with {done.returncode}: {' '.join((said + done.stderr.decode('utf-8', 'replace')).split())[:200] or 'it said nothing'}")
    if len(said) > _SMI_MAX_OUTPUT:
        raise ServerError("nvidia-smi said far more than it should")
    return said


def _numbers(line: str, count: int) -> "list[float] | None":
    parts = next(csv.reader([line], skipinitialspace=True), [])
    try:
        values = [float(part) for part in parts]
    except ValueError:
        return None
    return values if len(values) == count and all(math.isfinite(value) and value >= 0 for value in values) else None


def read_card(program: str) -> "tuple[float, float, float, list[Program]]":
    """The use in percent, the memory used and the memory total in MiB of the first card, and the programs that use it. ServerError if it cannot be told."""
    lines = [line for line in _smi(program, ["--query-gpu=utilization.gpu,memory.used,memory.total"]).splitlines() if line.strip()]
    card = _numbers(lines[0], 3) if lines else None
    if card is None or card[0] > 100 or card[2] <= 0 or card[1] > card[2]:
        raise ServerError(f"nvidia-smi gave something that is not the use of a card: {' '.join(lines[:1])[:100] or 'nothing'}")
    programs = []
    try:  # what uses the card is a help to the reader, not a need: without it the numbers still stand
        for line in _smi(program, ["--query-compute-apps=pid,process_name,used_memory"]).splitlines():
            parts = next(csv.reader([line], skipinitialspace=True), [])
            if len(parts) == 3 and parts[0].strip().isdigit():
                memory = parts[2].strip()
                programs.append(Program(int(parts[0]), parts[1].strip().replace("\\", "/").rsplit("/", 1)[-1][:100] or "a program", int(memory) if memory.isdigit() else None))
    except ServerError:
        pass
    return card[0], card[1], card[2], programs


def load(home: "str | Path | None" = None, config: "Settings | None" = None) -> Load:
    """How busy the card is now. Not known without nvidia-smi, or when it says something that cannot be believed.

    config is the server whose share of the card is not counted against it, if it is not the one of the machine config that names one.
    """
    home = _home(home)
    program = rounds.find_program("nvidia-smi", Path.home())
    if program is None:
        return Load(False, "nvidia-smi is not there, so the load of the card cannot be known")
    try:
        percent, used, total, programs = read_card(program)
    except ServerError as error:
        return Load(False, str(error))
    held, has_jobs, server_pids = _comfyui_share(home, config)
    return Load(True, None, percent, total, used, min(held, used), has_jobs, [one for one in programs if one.pid not in server_pids])


def _comfyui_share(home: Path, config: "Settings | None" = None) -> "tuple[float, bool, set[int]]":
    """What the server at the address holds on the card in MiB, whether it has jobs, and the processes of the server KeepCool started."""
    config = config or settings(home)
    pids: "set[int]" = set()
    record = read_record(home, config.record)
    if record is not None and is_alive(record):
        pids = {record["pid"], *descendants(parent_table(), record["pid"])}
    comfy = _comfy(config.address)
    if not _listening(comfy):
        return 0.0, False, pids
    try:
        stats = comfy._get("/system_stats")
        device = (stats.get("devices") or [{}])[0]
        held = device.get("torch_vram_total")
        if not isinstance(held, (int, float)) or isinstance(held, bool) or held < 0:
            total, free_now = device.get("vram_total"), device.get("vram_free")
            held = max(0, total - free_now) if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (total, free_now)) else 0
        return float(held) / _MIB, not comfy.queue().empty(), pids
    except (ComfyError, AttributeError, TypeError, IndexError):
        return 0.0, False, pids


def free_for_comfyui_mb(comfy: Comfy) -> "tuple[float, float] | None":
    """The video memory in all, and the video memory that is free for ComfyUI, in MiB, as the server says them in /system_stats; None if it does not say.

    What ComfyUI itself holds counts as free for it, as it does in Load.free_for_comfyui_mb: the models that it keeps loaded are given up for the next job
    when it needs the room. Its vram_free is the free memory of the card plus what torch has reserved and does not use (torch_vram_free), so what is free for
    ComfyUI is vram_free - torch_vram_free + torch_vram_total: the reserved part is counted once. Used where nvidia-smi is not there to look at the card.
    """
    try:
        device = (comfy._get("/system_stats").get("devices") or [{}])[0]
        total, free, held, unused = device.get("vram_total"), device.get("vram_free"), device.get("torch_vram_total"), device.get("torch_vram_free")
    except (ComfyError, AttributeError, IndexError, TypeError):
        return None
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 for value in (total, free)) or total <= 0:
        return None
    used = max(0.0, total - free)
    def is_size(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0

    if is_size(held):
        free = free - (unused if is_size(unused) and unused <= free else 0)  # the part that torch reserved and does not use is in vram_free already
        return total / _MIB, min(total, free + held) / _MIB
    return total / _MIB, (free + used) / _MIB  # an older ComfyUI does not say what it holds: everything that is not free counts as free for it


def wait_until_free(
    home: "str | Path | None" = None,
    *,
    at_most_s: float = LOAD_WAIT_S,
    poll_s: float = LOAD_POLL_S,
    say: "Callable[[str], None] | None" = None,
    sleep: "Callable[[float], None]" = time.sleep,
    clock: "Callable[[], float]" = time.monotonic,
    config: "Settings | None" = None,
) -> dict:
    """Waits while the card is busy by the limits of the machine config, at most at_most_s seconds.

    say is called once, with a line, when the waiting begins. The result has "free" (false if it gave up), "known" (false if
    the load cannot be known: then nothing is waited for), "waited_s", "why" and the last "load". With both limits at 0 nothing
    is asked of the card at all.
    """
    home = _home(home)
    config = config or settings(home)
    if not config.wait_above_gpu_percent and not config.wait_below_free_vram_mb:
        return {"free": True, "known": None, "waited_s": 0.0, "why": "both limits are switched off", "load": None}
    began = clock()
    told = False
    while True:
        now = load(home, config)
        if not now.known:
            return {"free": True, "known": False, "waited_s": round(clock() - began, 1), "why": now.why_unknown, "load": now.as_dict()}
        busy = now.busy_because(config)
        if busy is None:
            return {"free": True, "known": True, "waited_s": round(clock() - began, 1), "why": None, "load": now.as_dict()}
        if not told:
            told = True
            if say:
                say(f"The graphics card is busy: {busy}. Waiting up to {at_most_s:g} seconds.")
        if clock() - began + poll_s > at_most_s:
            return {"free": False, "known": True, "waited_s": round(clock() - began, 1), "why": busy, "load": now.as_dict()}
        sleep(poll_s)


# The command


def _json_list(text: str) -> "list[str]":
    try:
        value = json.loads(text)
    except ValueError:
        raise argparse.ArgumentTypeError('a list of arguments written as JSON, like ["python", "main.py", "--port", "8188"]') from None
    if not isinstance(value, list) or not value or not all(isinstance(part, str) and part for part in value):
        raise argparse.ArgumentTypeError('a list of arguments written as JSON, the program first, each a text that is not empty')
    return value


def main(arguments: "list[str] | None" = None) -> int:
    """Starts and stops ComfyUI, frees its memory, waits for the card, and keeps what is known of the machine. JSON on stdout."""
    parser = argparse.ArgumentParser(prog="python kc.py comfy", description="Start and stop ComfyUI, and wait for the graphics card.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("status", "say whether a server answers, who started it, its queue and the load of the card"),
        ("start", "use the server that answers, or start one and wait for it"),
        ("stop", "stop the server that KeepCool started, if its queue is empty"),
        ("free", "unload the models and free the video memory, if the queue is empty"),
        ("wait", "wait while the card is busy"),
        ("config", "write the address, the start command, the models folder and the limits of load in the machine config"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "start":
            one.add_argument("--wait", type=float, default=START_WAIT_S, help=f"seconds to wait for the server to answer (default {START_WAIT_S:g})")
            one.add_argument("--as-task", action="store_true", help="Windows only: start it through a task of the scheduler, so that it goes on when an ssh connection that asked for it is closed")
            one.add_argument("--output", help="write what is said to this file and not to the console, for a program that has none (pythonw)")
        if action == "wait":
            one.add_argument("--at-most", type=float, default=LOAD_WAIT_S, help=f"give up after this many seconds, with exit code 1 (default {LOAD_WAIT_S:g})")
            one.add_argument("--poll", type=float, default=LOAD_POLL_S, help=f"seconds between two looks at the card (default {LOAD_POLL_S:g})")
        if action == "config":
            one.add_argument("--address", help="where ComfyUI listens, like http://127.0.0.1:8188")
            one.add_argument("--start-command", type=_json_list, help='the command that starts ComfyUI, a JSON list of arguments: ["python", "main.py", "--port", "8188"]')
            one.add_argument("--no-start-command", action="store_true", help="forget the start command")
            one.add_argument("--models-folder", help="the folder where ComfyUI keeps its models")
            one.add_argument("--wait-above-gpu-percent", type=float, help="wait while the card works above this percent (0: never)")
            one.add_argument("--wait-below-free-vram-mb", type=float, help="wait while less than this many MiB of video memory are free for ComfyUI (0: never)")
    options = parser.parse_args(arguments)
    if getattr(options, "output", None):
        with open(options.output, "w", encoding="utf-8", buffering=1) as stream, contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            return _act(options)
    return _act(options)


def _act(options: argparse.Namespace) -> int:
    try:
        code = 0
        if options.action == "status":
            from . import servers  # only here: that module needs this one

            result: Any = servers.status(options.home) if servers.configured(options.home) else status(options.home)  # with a list of servers, every one of them in order
        elif options.action == "start":
            if options.as_task:
                from . import remote  # only here: the module needs this one

                result = remote.start_as_task(options.home, wait_s=options.wait)
            else:
                result = start(options.home, wait_s=options.wait)
        elif options.action == "stop":
            result = stop(options.home)
        elif options.action == "free":
            result = free(options.home)
            code = 0 if result["freed"] else 1
        elif options.action == "wait":
            result = wait_until_free(options.home, at_most_s=options.at_most, poll_s=options.poll, say=lambda line: print(line, file=sys.stderr, flush=True))
            code = 0 if result["free"] else 1
        else:
            result = configure(
                options.home,
                address=options.address,
                start_command=options.start_command,
                no_start_command=options.no_start_command,
                wait_above_gpu_percent=options.wait_above_gpu_percent,
                wait_below_free_vram_mb=options.wait_below_free_vram_mb,
                models_folder=options.models_folder,
            ).as_dict()
    except (OSError, formats.FormatError, ComfyError, ServerError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
