"""ComfyUI on another machine: the settings, the ssh calls, the tunnel, the task that keeps the server alive, and generating through it.

Nothing here connects anywhere. The ssh is a small program (fake_ssh.py) that records what it was given and runs the command
of the other machine here, with a home folder of its own, or plays the tunnel by forwarding a port to the server of that home.
The server is a stand-in program that serves the fake of ComfyUI. No scheduled task is made: the runner of schtasks is a fake.
"""

import contextlib
import io
import json
import os
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from keepcool import formats, generate, locks, remote, server
from keepcool.comfy import Comfy
from keepcool.server import ServerError

from . import fake_comfy
from .fake_comfy import FakeComfy
from .test_generate import TEXT_NODE, WORKFLOW

ROOT = Path(__file__).resolve().parent.parent
DOOR = ROOT / "plugin" / "kc.py"
FAKE_SSH = Path(__file__).resolve().parent / "fake_ssh.py"
ON_WINDOWS = sys.platform == "win32"

STUB = '''
import argparse, sys, time
sys.path.insert(0, __ROOT__)
parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
options, rest = parser.parse_known_args()
from tests import fake_comfy
from tests.test_generate import TEXT_NODE
fake_comfy.NODES["TextNode"] = TEXT_NODE
real = fake_comfy.ThreadingHTTPServer
fake_comfy.ThreadingHTTPServer = lambda address, handler: real(("127.0.0.1", options.port), handler)
fake = fake_comfy.FakeComfy()
print("stub: listening", flush=True)
while True:
    time.sleep(1)
'''


#: The ports of the server and of the tunnel of a test, below the ranges that systems hand out by themselves (from 32768 on Linux, from 49152 on Windows
#: and macOS). A port that the system handed out and took back can be handed to any other program a moment later: on a loaded machine, with other tests
#: running, one was, and the server of a test found something else answering on its port before it had started.
PORTS = range(20000, 32768)
#: A port of PORTS is taken by holding the lock of a file named after it here (locks.py), from the moment it is chosen to the end of the test, so that
#: two tests that run at once in two processes never get the same one. The system holds the lock: the ports of a test that was killed are free at once.
TAKEN = Path(tempfile.gettempdir()) / "keepcool-test-ports"


def free_port(case: unittest.TestCase) -> int:
    """A port of PORTS that nothing listens on now and that no other test has, chosen at random; it is the case's until the case ends."""
    TAKEN.mkdir(exist_ok=True)
    for _ in range(1000):
        port = secrets.choice(PORTS)
        lock = TAKEN / f"{port}.lock"
        handle = locks._opened(lock)
        if not (locks._held(handle) and locks._in_place(handle, lock)):
            os.close(handle)
            continue
        with socket.socket() as one:
            try:
                one.bind(("127.0.0.1", port))
            except OSError:
                locks._let_go(handle, lock)
                continue
        case.addCleanup(locks._let_go, handle, lock)
        return port
    raise AssertionError(f"no port of {PORTS} is free")


def until(test, seconds: float, what: str) -> None:
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def answers(port: int) -> bool:
    try:
        Comfy(f"http://127.0.0.1:{port}", request_s=2).version()
        return True
    except Exception:
        return False


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "a" / ".keepcool"  # this machine
        self.b = self.root / "b"  # the home folder of the other machine
        self.bhome = self.b / ".keepcool"
        self.bin = self.root / "bin"
        self.control = self.root / "ssh-state"
        for one in (self.home, self.bhome, self.bin, self.control):
            one.mkdir(parents=True)
        self.port, self.local = free_port(self), free_port(self)
        self.state({"mode": "ok"})
        wrapper = self.root / ("ssh.bat" if ON_WINDOWS else "ssh")
        if ON_WINDOWS:
            wrapper.write_text(f'@"{sys.executable}" "{FAKE_SSH}" %*\r\n', encoding="utf-8")
        else:
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_SSH}" "$@"\n', encoding="utf-8")
            wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
        self.wrapper = wrapper
        environment = mock.patch.dict(os.environ, {"FAKE_SSH_DIR": str(self.control), "PATH": str(self.bin)})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("_desktop_folders", "_desktop2_folders", "_comfy_cli_folders"):  # never the real Comfy Desktop, Comfy Desktop 2 or comfy-cli
            patched = mock.patch.object(server, name, return_value=None)
            patched.start()
            self.addCleanup(patched.stop)
        stub = self.root / "stub.py"
        stub.write_text(STUB.replace("__ROOT__", repr(str(ROOT))), encoding="utf-8")
        server.configure(self.bhome, address=f"http://127.0.0.1:{self.port}", start_command=[sys.executable, str(stub), "--port", str(self.port)])
        self.addCleanup(self.end_all)
        self.configure()

    def configure(self, **changes: object) -> dict:
        options: dict = {"host": "gpu-box", "python": sys.executable, "kc": str(DOOR), "port": self.port, "local_port": self.local, "ssh": str(self.wrapper), "system": "posix", **changes}
        return remote.configure(self.home, **options)

    def state(self, changes: dict) -> None:
        (self.control / "state.json").write_text(json.dumps({"home": str(self.b), "path": str(self.bin), **changes}), encoding="utf-8")

    def calls(self) -> "list[list[str]]":
        path = self.control / "calls.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def tunnels_opened(self) -> int:
        return sum(1 for call in self.calls() if "-N" in call)

    def end_all(self) -> None:
        for home, reader in ((self.home, remote._read_record), (self.bhome, server.read_record)):
            with contextlib.suppress(OSError, formats.FormatError):
                record = reader(home)
                if record is not None:
                    server._kill_tree(record["pid"])
        for child in list(server._children):
            with contextlib.suppress(OSError):
                server._kill_tree(child.pid)
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                child.wait(timeout=10)  # a process that was ended and not waited for is still "running" for Python, which warns when the object is thrown away
        server._children[:] = [child for child in server._children if child.poll() is None]


class Settings(Case):
    def test_hostile_hosts_and_paths_are_refused_and_nothing_is_written(self) -> None:
        before = (self.home / "config.json").read_bytes()
        for host in ("-oProxyCommand=touch-x", "a b", "", "host;x", "host\n", "-x"):
            with self.subTest(host=host), self.assertRaises(formats.FormatError):
                self.configure(host=host)
        for name in ("python", "kc", "ssh"):
            for bad in ('a"b', "a%PATH%", "a!b", "a^b", "a&b", "a|b", "a<b", "a>b", "a\nb"):
                with self.subTest(name=name, bad=bad), self.assertRaises(formats.FormatError):
                    self.configure(**{name: bad})
        with self.assertRaises(formats.FormatError):
            self.configure(system="plan9")
        self.assertEqual((self.home / "config.json").read_bytes(), before)

    def test_config_writes_the_remote_and_the_tunnel_address_and_keeps_the_rest(self) -> None:
        document = formats.read(self.home / "config.json", "machine")
        self.assertEqual(document["remote"], {"host": "gpu-box", "python": sys.executable, "kc": str(DOOR), "port": self.port, "local_port": self.local, "ssh": str(self.wrapper), "system": "posix"})
        self.assertEqual(document["comfyui"]["url"], f"http://127.0.0.1:{self.local}")
        self.assertTrue(remote.in_use(self.home))
        server.configure(self.home, address="http://127.0.0.1:1")
        self.assertFalse(remote.in_use(self.home))  # another address: the server is not the one of the other machine

    def test_the_remote_is_never_read_from_a_project(self) -> None:
        project = self.root / "game"
        (project / "keepcool").mkdir(parents=True)
        bad = {"remote": {"host": "evil", "python": "x", "kc": "y", "ssh": "z"}}
        (project / "keepcool" / "keepcool.json").write_text(json.dumps({"format": "keepcool/config", "version": 1, **bad}), encoding="utf-8")
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.assertIsNone(remote.settings(elsewhere))
        self.assertFalse(remote.in_use(elsewhere))

    def test_the_command_for_the_other_machine_is_quoted_for_its_system(self) -> None:
        windows = remote.Remote("h", r"C:\Program Files\Python\python.exe", r"C:\kc\kc.py", 8188, 8188, None, "windows")
        self.assertEqual(remote.command_line(windows, ["comfy", "status"]), r'call "C:\Program Files\Python\python.exe" C:\kc\kc.py comfy status')
        posix = remote.Remote("h", "/opt/my py/python", "/opt/kc.py", 8188, 8188, None, "posix")
        self.assertEqual(remote.command_line(posix, ["comfy", "status"]), "'/opt/my py/python' /opt/kc.py comfy status")
        self.assertEqual(remote.command_line(posix, ["models", "--file", "a b's.bin"]), "'/opt/my py/python' /opt/kc.py models --file 'a b'\"'\"'s.bin'")
        for bad in ('a"b', "a%b", "a!b", "a^b", "a&b", "a|b", "a<b", "a>b", "a\nb"):
            with self.subTest(bad=bad), self.assertRaises(remote.RemoteError):
                remote.command_line(windows, ["models", "--file", bad])


class Calls(Case):
    def test_status_says_that_ssh_gets_in_and_kc_answers_and_no_tunnel_stands(self) -> None:
        result = remote.status(self.home)
        self.assertTrue(result["ssh"]["ok"], result)
        self.assertTrue(result["kc"]["ok"], result)
        self.assertFalse(result["kc"]["comfy"]["running"])
        self.assertEqual((result["tunnel"]["standing"], result["tunnel"]["answers"]), (False, False))
        call = self.calls()[0]
        self.assertIn("BatchMode=yes", call)
        self.assertTrue(any(part.startswith("ConnectTimeout=") for part in call))
        self.assertEqual(call[call.index("--") + 1], "gpu-box")  # what follows "--" cannot be an option
        self.assertEqual(call[-1], remote.command_line(remote.settings(self.home), ["comfy", "status"]))

    def test_ssh_that_is_refused_is_a_plain_answer_and_not_an_error(self) -> None:
        self.state({"mode": "password"})
        result = remote.status(self.home)
        self.assertFalse(result["ssh"]["ok"])
        self.assertIn("Permission denied", result["ssh"]["problem"])
        self.assertIsNone(result["kc"])

    def test_ssh_that_hangs_ends_at_its_time_limit(self) -> None:
        self.state({"mode": "hang"})
        began = time.monotonic()
        with mock.patch.object(remote, "SSH_S", 1.5):
            result = remote.status(self.home)
        self.assertLess(time.monotonic() - began, 20)
        self.assertFalse(result["ssh"]["ok"])
        self.assertIn("did not answer", result["ssh"]["problem"])

    def test_start_with_ssh_that_is_refused_says_so(self) -> None:
        self.state({"mode": "password"})
        with self.assertRaises(remote.RemoteError) as caught:
            remote.start(self.home, wait_s=5)
        self.assertIn("Permission denied", str(caught.exception))
        self.assertEqual(self.tunnels_opened(), 0)

    def test_what_kc_says_on_the_other_machine_that_is_not_json_is_a_problem_of_kc(self) -> None:
        self.configure(kc=str(self.root / "not-there.py"))
        result = remote.status(self.home)
        self.assertTrue(result["ssh"]["ok"])
        self.assertFalse(result["kc"]["ok"])


class Tunnel(Case):
    def test_start_makes_the_server_start_opens_the_tunnel_and_a_second_start_uses_it(self) -> None:
        first = remote.start(self.home, wait_s=60, poll_s=0.1)
        self.assertTrue(first["started"], first)
        self.assertTrue(first["tunnel"]["opened"])
        self.assertTrue(answers(self.local))
        record = remote._read_record(self.home)
        self.assertEqual(record["began"], server.process_began(record["pid"]))
        tunnel = next(call for call in self.calls() if "-N" in call)
        self.assertIn("ExitOnForwardFailure=yes", tunnel)
        self.assertTrue(any(part.startswith("ServerAliveInterval=") for part in tunnel))
        self.assertEqual(tunnel[tunnel.index("-L") + 1], f"127.0.0.1:{self.local}:127.0.0.1:{self.port}")
        before = len(self.calls())
        second = remote.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual((second["started"], second["tunnel"]["opened"]), (False, False), second)
        self.assertEqual(len(self.calls()), before)  # a tunnel that stands and answers is used: no ssh at all
        self.assertTrue(remote.status(self.home)["tunnel"]["answers"])

    def test_a_tunnel_that_is_gone_is_made_again_without_starting_a_second_server(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        server._kill_tree(record["pid"])
        # Gone means that nothing listens on its port any more: one that does not answer may still hold it (the fake ssh is a script and a program under it).
        until(lambda: not server._listening(Comfy(f"http://127.0.0.1:{self.local}")), 10, "the tunnel to end")
        again = remote.start(self.home, wait_s=60, poll_s=0.1)
        self.assertFalse(again["started"])  # the server on the other machine was running all the time
        self.assertTrue(again["tunnel"]["opened"])
        self.assertTrue(answers(self.local))

    def test_stop_closes_the_tunnel_it_opened_and_stops_the_server_of_the_other_machine(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        done = remote.stop(self.home)
        self.assertTrue(done["tunnel"]["closed"])
        self.assertTrue(done["server"]["stopped"], done)
        until(lambda: server.process_began(record["pid"]) is None, 10, "the tunnel to end")
        self.assertIsNone(remote._read_record(self.home))
        self.assertFalse(answers(self.port))
        self.assertIsNone(server.read_record(self.bhome))

    def test_stop_never_ends_a_process_that_only_has_the_number_of_the_tunnel(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        real = remote._read_record(self.home)
        server._kill_tree(real["pid"])
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (bystander.kill(), bystander.wait(timeout=10)))
        formats.write(self.home / remote.RECORD, "tunnel", {**real, "pid": bystander.pid, "began": "not the moment it began"})
        with contextlib.suppress(remote.RemoteError):
            remote.stop(self.home)
        time.sleep(0.3)
        self.assertIsNone(bystander.poll())
        self.assertIsNone(remote._read_record(self.home))  # the record of what is not ours any more is taken away

    def test_a_server_with_jobs_is_not_stopped_and_says_why(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        workflow = {"1": {"class_type": "Hold", "inputs": {}}}
        request = urllib.request.Request(f"http://127.0.0.1:{self.local}/prompt", data=json.dumps({"prompt": workflow}).encode(), headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=10).read()
        with self.assertRaises(remote.RemoteError) as caught:
            remote.stop(self.home)
        self.assertIn("jobs", str(caught.exception))

    def test_a_local_port_that_is_taken_by_another_program_is_said(self) -> None:
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", self.local))
            taken.listen(1)
            with self.assertRaises(remote.RemoteError) as caught:
                remote.start(self.home, wait_s=20, poll_s=0.1)
        self.assertIn(str(self.local), str(caught.exception))
        self.assertIsNone(remote._read_record(self.home))

    def test_models_are_listed_on_the_other_machine_from_the_list_of_this_project(self) -> None:
        project = self.root / "game"
        (project / "keepcool").mkdir(parents=True)
        entry = {"file": "alpha.safetensors", "folder": "checkpoints", "url": "https://example.org/alpha", "sha256": "a" * 64, "bytes": 10, "license": {"name": "MIT", "commercial_use": True}}
        formats.write(project / "keepcool" / "keepcool.json", "config", {"models": [entry]})
        folder = self.b / "models"
        folder.mkdir()
        server.configure(self.bhome, models_folder=folder)
        result, code = remote.models_of(self.home, "list", project)
        self.assertEqual(code, 0, result)
        self.assertEqual([(each["file"], each["state"]) for each in result["models"]], [("alpha.safetensors", "missing")])
        self.assertEqual(result["models_folder"], str(folder.resolve()))
        self.assertNotIn(str(project), json.dumps(result))
        for arguments in (["models", "list", "--project", str(project), "--home", str(self.home)], ["models", "--home", str(self.home), "list", "--project", str(project)]):
            with self.subTest(arguments=arguments), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(remote.main(arguments), 0)
                self.assertEqual(json.loads(out.getvalue())["models"], result["models"])
        with self.assertRaises(remote.RemoteError) as caught:  # the yes is the one of models.py: the name and the exact size
            remote.models_of(self.home, "download", project, files=["alpha.safetensors"], yes_to=["alpha.safetensors=11"])
        self.assertIn("weighs 10 bytes", str(caught.exception))
        self.assertFalse((folder / "checkpoints" / "alpha.safetensors").exists())
        with self.assertRaises(remote.RemoteError) as caught:
            remote.models_of(self.home, "download", project, files=["alpha.safetensors"], yes_to=[])
        self.assertIn("yes", str(caught.exception))

    def test_what_comes_on_standard_input_to_the_models_of_a_remote_must_be_a_list_of_models(self) -> None:
        for text in ("{}", "not json", "[1, 2"):
            with self.subTest(text=text):
                done = subprocess.run([sys.executable, str(DOOR), "models", "for-remote", "list", "--home", str(self.bhome)], input=text, capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(done.returncode, 1)
                self.assertIn("list of models", done.stderr)
        folder = self.b / "models"
        folder.mkdir()
        server.configure(self.bhome, models_folder=folder)
        done = subprocess.run([sys.executable, str(DOOR), "models", "for-remote", "list", "--home", str(self.bhome)], input=json.dumps([{"file": "../x.ckpt"}, "odd"]), capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([each["state"] for each in json.loads(done.stdout)["models"]], ["not usable", "not usable"])


class AsTask(Case):
    """The task of the Windows scheduler that keeps the server alive when the ssh connection that asked for it is closed."""

    def setUp(self) -> None:
        super().setUp()
        self.python = self.root / "py"
        self.python.mkdir()
        (self.python / "python.exe").write_bytes(b"")
        (self.python / "pythonw.exe").write_bytes(b"")
        for name, value in (("_ON_WINDOWS", True), ("TASK_COMMAND_MAX", 10000)):  # the paths of a test are long; the limit has a test of its own
            patch = mock.patch.object(remote, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.ran: "list[list[str]]" = []
        self.fakes: "list[FakeComfy]" = []

    def runner(self, serve: bool = True, create_ok: bool = True):
        def run(arguments: "list[str]") -> "subprocess.CompletedProcess[str]":
            self.ran.append(arguments)
            if arguments[1] == "/create" and not create_ok:
                return subprocess.CompletedProcess(arguments, 1, "", "ERROR: Access is denied.")
            if arguments[1] == "/run" and serve:
                real = fake_comfy.ThreadingHTTPServer
                with mock.patch.object(fake_comfy, "ThreadingHTTPServer", lambda address, handler: real(("127.0.0.1", self.port), handler)):
                    self.fakes.append(FakeComfy())
                self.addCleanup(self.fakes[-1].stop)
            return subprocess.CompletedProcess(arguments, 0, "SUCCESS", "")

        return run

    def start(self, **options: object) -> dict:
        return remote.start_as_task(self.bhome, wait_s=options.pop("wait_s", 10), poll_s=0.05, runner=options.pop("runner", None) or self.runner(), interpreter=str(self.python / "python.exe"))

    def test_the_task_is_made_run_and_taken_away_with_exactly_these_commands(self) -> None:
        result = self.start()
        self.assertTrue(result["started"] or result["how"], result)
        self.assertEqual([call[1] for call in self.ran], ["/create", "/run", "/delete"])
        self.assertTrue(all(Path(call[0]).name.lower() == "schtasks.exe" for call in self.ran))
        name = self.ran[0][self.ran[0].index("/tn") + 1]
        self.assertRegex(name, r"^KeepCool ComfyUI [0-9a-f]{8}$")
        wanted = subprocess.list2cmdline([str(self.python / "pythonw.exe"), str(DOOR), "comfy", "start", "--home", str(self.bhome), "--wait", "10", "--output", str(self.bhome / remote.TASK_LOG)])
        self.assertEqual(self.ran[0][1:], ["/create", "/tn", name, "/tr", wanted, "/sc", "once", "/st", "00:00"])  # no /f: a task of the person with the same name is never replaced
        self.assertEqual(self.ran[1][1:], ["/run", "/tn", name])
        self.assertEqual(self.ran[2][1:], ["/delete", "/tn", name, "/f"])

    def test_the_task_is_taken_away_also_when_the_server_does_not_start(self) -> None:
        (self.bhome / remote.TASK_LOG).write_text("boom: the models folder is missing\n", encoding="utf-8")
        with self.assertRaises(ServerError) as caught:
            self.start(runner=self.runner(serve=False), wait_s=0.5)
        self.assertIn("boom", str(caught.exception))
        self.assertEqual([call[1] for call in self.ran], ["/create", "/run", "/delete"])

    def test_a_task_that_cannot_be_made_is_said_and_nothing_is_run(self) -> None:
        with self.assertRaises(ServerError) as caught:
            self.start(runner=self.runner(create_ok=False))
        self.assertIn("Access is denied", str(caught.exception))
        self.assertNotIn("/run", [call[1] for call in self.ran])
        self.assertEqual([call[1] for call in self.ran], ["/create"])  # nothing was made, so nothing is removed: a task of the person with that name is not ours to delete

    def test_no_task_has_another_name_and_a_server_that_answers_needs_none(self) -> None:
        self.start()
        self.assertEqual(len({call[call.index("/tn") + 1] for call in self.ran}), 1)  # one name for the three calls, which begins as it always did
        self.ran.clear()
        again = self.start()
        self.assertEqual(self.ran, [])
        self.assertFalse(again["started"])

    def test_a_task_of_the_person_with_the_same_name_is_not_replaced_or_removed_and_two_calls_do_not_share_a_name(self) -> None:
        with self.assertRaises(ServerError):
            self.start(runner=self.runner(create_ok=False))
        first = self.ran[0][self.ran[0].index("/tn") + 1]
        self.assertNotIn("/f", self.ran[0])
        self.assertNotIn("/delete", [call[1] for call in self.ran])
        self.ran.clear()
        self.start(runner=self.runner(), wait_s=10)
        self.assertNotEqual(first, self.ran[0][self.ran[0].index("/tn") + 1])
        self.assertNotEqual(self.ran[0][self.ran[0].index("/tn") + 1], remote.TASK_NAME)

    def test_a_command_that_the_scheduler_cannot_take_is_refused_before_anything_is_made(self) -> None:
        with mock.patch.object(remote, "TASK_COMMAND_MAX", 261), self.assertRaises(ServerError) as caught:
            remote.start_as_task(self.root / ("deep" * 80), wait_s=10, runner=self.runner(), interpreter=str(self.python / "python.exe"))
        self.assertIn("261", str(caught.exception))
        self.assertEqual(self.ran, [])

    def test_the_usual_home_folder_is_left_out_of_the_command(self) -> None:
        with mock.patch.object(remote, "default_home", return_value=self.bhome), mock.patch.object(server, "default_home", return_value=self.bhome):
            remote.start_as_task(None, wait_s=10, poll_s=0.05, runner=self.runner(), interpreter=str(self.python / "python.exe"))
        self.assertNotIn("--home", self.ran[0])
        self.assertNotIn("--home", self.ran[0][self.ran[0].index("/tr") + 1])

    def test_a_system_that_is_not_windows_is_refused_in_plain_words(self) -> None:
        with mock.patch.object(remote, "_ON_WINDOWS", False), self.assertRaises(ServerError) as caught:
            self.start()
        self.assertIn("only on Windows", str(caught.exception))
        self.assertEqual(self.ran, [])

    def test_the_command_has_the_flag_and_the_output_goes_to_a_file_where_there_is_no_console(self) -> None:
        with mock.patch.object(remote, "start_as_task", return_value={"started": True}) as made:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(server.main(["start", "--as-task", "--home", str(self.bhome), "--wait", "7"]), 0)
        self.assertEqual(made.call_args.kwargs["wait_s"], 7)
        self.assertEqual(json.loads(out.getvalue()), {"started": True})
        fake = FakeComfy()
        self.addCleanup(fake.stop)
        server.configure(self.bhome, address=fake.address)
        target = self.root / "out.txt"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdout", sys.stdout), mock.patch.object(sys, "stderr", sys.stderr):
            self.assertEqual(server.main(["start", "--home", str(self.bhome), "--output", str(target)]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["address"], fake.address)


class Review6(Case):
    """What the review of the remote machine found: the tunnel that is cut or taken for another, ssh, names, the task."""

    def test_a_stop_that_the_server_refuses_leaves_the_tunnel_to_the_session_that_is_drawing(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        workflow = {"1": {"class_type": "Hold", "inputs": {}}}
        request = urllib.request.Request(f"http://127.0.0.1:{self.local}/prompt", data=json.dumps({"prompt": workflow}).encode(), headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=10).read()
        with self.assertRaises(remote.RemoteError) as caught:
            remote.stop(self.home)
        self.assertIn("left open", str(caught.exception))
        self.assertEqual(server.process_began(record["pid"]), record["began"])
        self.assertTrue(answers(self.local))
        self.assertEqual(remote._read_record(self.home)["pid"], record["pid"])

    def test_a_stop_closes_the_tunnel_when_the_server_over_there_was_not_started_by_keepcool(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        server.stop(self.bhome)  # somebody ran comfy stop on the other machine: it has no server of KeepCool any more
        done = remote.stop(self.home)
        self.assertTrue(done["tunnel"]["closed"], done)
        self.assertFalse(done["server"]["stopped"])
        self.assertIn("KeepCool has not started a server", done["server"]["reason"])
        until(lambda: server.process_began(record["pid"]) != record["began"], 10, "the tunnel to end")
        self.assertIsNone(remote._read_record(self.home))

    def test_a_stop_closes_the_tunnel_when_the_other_machine_cannot_be_reached_and_says_so(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        self.state({"mode": "password"})
        done = remote.stop(self.home)
        self.assertTrue(done["tunnel"]["closed"], done)
        self.assertFalse(done["server"]["stopped"])
        self.assertIn("gpu-box", done["server"]["reason"])
        until(lambda: server.process_began(record["pid"]) != record["began"], 10, "the tunnel to end")

    def test_a_tunnel_opened_for_the_host_that_was_there_before_is_said_and_closed_by_stop(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        self.configure(host="second-box")
        problem = remote.status(self.home)["tunnel"]["problem"]
        self.assertIn("gpu-box", problem)
        self.assertNotIn("Another program", problem)
        done = remote.stop(self.home)
        self.assertTrue(done["tunnel"]["closed"], done)
        until(lambda: server.process_began(record["pid"]) != record["began"], 10, "the tunnel to end")
        self.assertIsNone(remote._read_record(self.home))

    def test_a_start_after_the_host_changed_closes_the_old_tunnel_and_opens_one_for_the_new_host(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        record = remote._read_record(self.home)
        self.configure(host="second-box")
        result = remote.start(self.home, wait_s=60, poll_s=0.1)
        self.assertTrue(result["tunnel"]["opened"], result)
        until(lambda: server.process_began(record["pid"]) != record["began"], 10, "the old tunnel to end")
        self.assertEqual(remote._read_record(self.home)["host"], "second-box")
        self.assertTrue(answers(self.local))

    def recorded_tunnel(self) -> "subprocess.Popen[bytes]":
        """A process that stands for the ssh of a tunnel, with the record of a tunnel of KeepCool for gpu-box."""
        script = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (script.kill(), script.wait(timeout=10)))
        until(lambda: server.process_began(script.pid) is not None, 10, "the process to begin")
        record = {"pid": script.pid, "began": server.process_began(script.pid), "started": formats.timestamp(), "host": "gpu-box", "port": self.port, "local_port": self.local, "log": "tunnel.log", "command": ["ssh"]}
        formats.write(self.home / remote.RECORD, "tunnel", record)
        return script

    def test_a_tunnel_that_is_closed_has_let_go_of_its_port(self) -> None:
        # The ssh that is run can be a script: the script is the process of the record, and the program under it holds the port and ends a moment later.
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", self.local))
        holder.listen(1)
        self.recorded_tunnel()
        real, looks = server._listening, []

        def listening(comfy: Comfy) -> bool:
            looks.append(real(comfy))
            if looks[-1]:
                holder.close()  # the program under the script lets go of the port once the port was seen held
            return looks[-1]

        with mock.patch.object(server, "_listening", listening):
            closed = remote._close(self.home)
        self.assertTrue(closed["closed"], closed)
        self.assertNotIn("warning", closed)
        self.assertEqual(looks, [True, False])
        self.assertFalse(server._listening(Comfy(f"http://127.0.0.1:{self.local}")))
        self.assertIsNone(remote._read_record(self.home))

    def test_a_port_that_another_program_keeps_is_waited_for_a_limited_time_and_said(self) -> None:
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", self.local))
        holder.listen(64)
        script = self.recorded_tunnel()
        began = time.monotonic()
        with mock.patch.object(remote, "STOP_WAIT_S", 1.0):
            closed = remote._close(self.home)
        self.assertLess(time.monotonic() - began, 20)
        self.assertTrue(closed["closed"], closed)
        self.assertIn(f"port {self.local} of this machine is still taken", closed["warning"])
        self.assertIsNotNone(script.poll())
        self.assertIsNone(remote._read_record(self.home))  # the process of the tunnel is gone: what holds the port is another program

    def test_a_tunnel_whose_process_does_not_end_keeps_its_record_and_is_not_opened_again(self) -> None:
        self.recorded_tunnel()
        record = remote._read_record(self.home)
        with mock.patch.object(server, "_kill_tree", lambda pid: None), mock.patch.object(remote, "STOP_WAIT_S", 0.5):  # told to end, it goes on
            closed = remote._close(self.home)
            self.assertFalse(closed["closed"], closed)
            self.assertIn("is still there", closed["reason"])
            self.assertEqual(remote._read_record(self.home), record)
            with self.assertRaises(remote.RemoteError) as caught:  # it stands and carries nothing
                remote._open_tunnel(self.home, remote.settings(self.home), 5, 0.1)
            self.assertIn("record is kept", str(caught.exception))
            self.assertEqual(remote._read_record(self.home), record)
            self.configure(host="second-box")
            with self.assertRaises(remote.RemoteError) as caught:  # the tunnel for the host of before cannot be closed: nothing is started over there
                remote.start(self.home, wait_s=5, poll_s=0.1)
            self.assertIn("could not be closed", str(caught.exception))
        self.assertEqual(remote._read_record(self.home), record)
        self.assertEqual(self.calls(), [])

    def test_a_program_on_the_local_port_is_not_taken_for_the_comfyui_of_the_other_machine(self) -> None:
        real = fake_comfy.ThreadingHTTPServer
        with mock.patch.object(fake_comfy, "ThreadingHTTPServer", lambda address, handler: real(("127.0.0.1", self.local), handler)):
            local = FakeComfy()
        self.addCleanup(local.stop)
        with self.assertRaises(remote.RemoteError) as caught:
            remote.start(self.home, wait_s=5, poll_s=0.1)
        self.assertIn(str(self.local), str(caught.exception))
        self.assertIn("Another program", str(caught.exception))
        self.assertEqual(self.calls(), [])  # nothing was asked of the other machine, and no tunnel was tried
        result = remote.status(self.home)
        self.assertFalse(result["tunnel"]["answers"])
        self.assertFalse(result["tunnel"]["standing"])
        self.assertIn("Another program", result["tunnel"]["problem"])

    def test_a_tunnel_that_ends_at_once_is_not_hidden_by_a_program_that_answers_on_its_port(self) -> None:
        real = fake_comfy.ThreadingHTTPServer
        with mock.patch.object(fake_comfy, "ThreadingHTTPServer", lambda address, handler: real(("127.0.0.1", self.local), handler)):
            local = FakeComfy()
        self.addCleanup(local.stop)
        with self.assertRaises(remote.RemoteError) as caught:
            remote._open_tunnel(self.home, remote.settings(self.home), 5, 0.1)
        self.assertIn("Another program", str(caught.exception))
        self.assertEqual(self.calls(), [])

    def test_an_ssh_that_is_a_bare_name_is_looked_for_in_the_path_and_never_in_the_current_folder(self) -> None:
        here = self.root / "project"
        here.mkdir()
        (here / "ssh").write_text("x")
        (here / "ssh.exe").write_text("x")
        previous = os.getcwd()
        os.chdir(here)
        self.addCleanup(os.chdir, previous)
        for name in ("ssh", "ssh.exe", "." + os.sep + "ssh", "sub" + os.sep + "ssh"):
            with self.subTest(name=name), self.assertRaises(remote.RemoteError):
                remote._ssh_program(remote.Remote("h", "p", "k", 1, 1, name, "posix"))
        self.assertEqual(remote._ssh_program(remote.Remote("h", "p", "k", 1, 1, str(self.wrapper), "posix")), str(self.wrapper))

    def test_a_name_with_shell_syntax_is_not_put_in_a_command_for_windows(self) -> None:
        windows = remote.Remote("h", r"C:\Program Files (x86)\Python\python.exe", r"C:\kc\kc.py", 8188, 8188, None, "windows")
        self.assertTrue(remote.command_line(windows, ["comfy", "status"]).startswith("call "))  # what the person set is as it was
        for bad in ("a$(ni x).safetensors", "a`b", "a;b", "a(b", "a)b", "a{b", "a}b"):
            with self.subTest(bad=bad), self.assertRaises(remote.RemoteError):
                remote.command_line(windows, ["models", "--file", bad])

    def test_the_names_and_the_yes_of_the_models_go_on_standard_input_and_not_in_the_command(self) -> None:
        project = self.root / "game"
        (project / "keepcool").mkdir(parents=True)
        entry = {"file": "a$(x).safetensors", "folder": "checkpoints", "url": "https://example.org/alpha", "sha256": "a" * 64, "bytes": 10, "license": {"name": "MIT", "commercial_use": True}}
        formats.write(project / "keepcool" / "keepcool.json", "config", {"models": [entry]})
        (self.b / "models").mkdir()
        server.configure(self.bhome, models_folder=self.b / "models")
        with self.assertRaises(remote.RemoteError) as caught:
            remote.models_of(self.home, "download", project, files=["a$(x).safetensors"], yes_to=["a$(x).safetensors=11"])
        self.assertIn("weighs 10 bytes", str(caught.exception))  # the other machine got the name and the yes, and checked them
        command = self.calls()[-1][-1]
        self.assertNotIn("a$(x)", command)
        self.assertNotIn("--file", command)
        self.assertNotIn("--yes-to", command)

    def test_a_slow_answer_does_not_kill_a_tunnel_that_another_session_uses(self) -> None:
        remote.start(self.home, wait_s=60, poll_s=0.1)
        before = remote._read_record(self.home)
        real = remote._answers
        patched = lambda one, ask_s=remote.ASK_S: real(one, ask_s) if ask_s > remote.ASK_S else None  # it does not answer within the quick limit, and does within the long one
        with mock.patch.object(remote, "_answers", patched):
            result = remote._open_tunnel(self.home, remote.settings(self.home), 5, 0.1)
        self.assertEqual(result, {"opened": False, "pid": before["pid"]})
        self.assertEqual(server.process_began(before["pid"]), before["began"])
        self.assertEqual(self.tunnels_opened(), 1)

    def test_the_wait_for_a_busy_card_is_not_made_on_this_machine_when_the_card_is_on_the_other_one(self) -> None:
        painter = object.__new__(generate._Painter)
        painter.home, painter.say = self.home, lambda text: None
        with mock.patch.object(server, "wait_until_free", side_effect=AssertionError("the card of this machine was looked at")):
            painter.card()

    def test_an_ssh_whose_helper_keeps_the_pipes_open_ends_at_its_time_limit(self) -> None:
        helper = self.root / "helper.py"
        helper.write_text("import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'])\n", encoding="utf-8")
        wrapper = self.root / ("ssh2.bat" if ON_WINDOWS else "ssh2")
        if ON_WINDOWS:
            wrapper.write_text(f'@"{sys.executable}" "{helper}" %*\r\n', encoding="utf-8")
        else:
            wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{helper}" "$@"\n', encoding="utf-8")
            wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
        self.configure(ssh=str(wrapper))
        began = time.monotonic()
        with mock.patch.object(remote, "SSH_S", 1.0):
            result = remote.status(self.home)
        self.assertLess(time.monotonic() - began, 9)
        self.assertFalse(result["ssh"]["ok"])


class Generating(Case):
    """A plan and a run of generate, with the address of the tunnel: the server is started and stopped on the other machine."""

    def test_a_run_through_the_tunnel_starts_the_server_over_there_and_stops_it_at_the_end(self) -> None:
        project = self.root / "game"
        (project / "keepcool").mkdir(parents=True)

        def put(folder: str, name: str, document: dict, kind: "str | None" = None) -> None:
            path = project / "keepcool" / folder / f"{name}.json"
            if kind:
                formats.write(path, kind, document)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(document), encoding="utf-8")

        put("styles", "flat", {"prompt": "flat colours", "negative": "photo"}, "style")
        put("workflows", "fake", WORKFLOW)
        put("recipes", "potions", {"family": "potions", "style": "flat", "workflow": "fake", "subjects": [{"name": "red potion", "prompt": "a red potion"}], "seeds": [1, 2],
                                   "parameters": {"width": 512, "height": 512, "steps": 5, "checkpoint": "alpha.safetensors"}}, "recipe")
        made = generate.plan(project, "potions", home=self.home)
        self.assertTrue(any("remote models list" in note for note in made["models"]["notes"]) or not made["models"]["needed"], made["models"])
        said: "list[str]" = []
        result = generate.run(project, made["id"], made["images"], home=self.home, say=said.append, keep_server=False)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made"], 2)
        self.assertEqual((result["server"]["started_by_this_run"], result["server"]["stopped"]), (True, True), result["server"])
        commands = [call[-1] for call in self.calls() if "-N" not in call]
        self.assertTrue(any(" comfy start --wait " in command for command in commands), commands)
        self.assertTrue(any(command.endswith("comfy stop") for command in commands), commands)
        self.assertEqual(self.tunnels_opened(), 1)
        self.assertFalse(answers(self.local))
        self.assertFalse(answers(self.port))
        self.assertIsNone(remote._read_record(self.home))


if __name__ == "__main__":
    unittest.main()
