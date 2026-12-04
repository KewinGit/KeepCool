"""Starting and stopping ComfyUI, and waiting for the graphics card.

The server in these tests is a small program (STUB) started for real, as a process, that serves the fake of ComfyUI on the
port it is given. Nothing here starts the real ComfyUI or asks the real card: the PATH holds only the folder of the test,
where a fake nvidia-smi may be put, and the place where Comfy Desktop would be is a folder of the test, or nowhere.
"""

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import venv
from pathlib import Path
from unittest import mock

from keepcool import formats, server
from keepcool.comfy import Comfy, ComfyError
from keepcool.server import ServerError

from .fake_comfy import FakeComfy

ROOT = Path(__file__).resolve().parent.parent
DOOR = ROOT / "plugin" / "kc.py"
ON_WINDOWS = sys.platform == "win32"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: The program that stands for ComfyUI: it says what it was given, and serves the fake on the port it was told.
STUB = '''
import argparse, sys, time
sys.path.insert(0, __ROOT__)
parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--mode", default="serve")
parser.add_argument("--starts")
parser.add_argument("--no-models", action="store_true")
options, rest = parser.parse_known_args()
if options.starts:
    with open(options.starts, "a") as starts:
        starts.write("start\\n")
print("stub: given", sys.argv[1:], flush=True)
if options.mode == "exit":
    print("boom: the models folder is missing", flush=True)
    sys.exit(3)
if options.mode == "silent":
    time.sleep(600)
from tests import fake_comfy
real = fake_comfy.ThreadingHTTPServer
fake_comfy.ThreadingHTTPServer = lambda address, handler: real(("127.0.0.1", options.port), handler)
fake = fake_comfy.FakeComfy()
if options.no_models:
    fake.models = []
print("stub: listening", flush=True)
while True:
    time.sleep(1)
'''

#: A nvidia-smi that says what the file next to it says, and what it was asked.
SMI = '''
import json, sys, time
state = json.load(open(__STATE__))
with open(__CALLS__, "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if state.get("sleep"):
    time.sleep(state["sleep"])
query = [argument for argument in sys.argv[1:] if argument.startswith("--query")][0]
if state.get("code") and ("gpu" in query or state.get("apps_fail")):
    print(state.get("say", "failed"))
    sys.exit(state["code"])
print(state["gpu"] if "query-gpu" in query else state.get("apps", ""))
'''

HOLD = {"1": {"class_type": "Hold", "inputs": {}}}


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def until(check: "object", seconds: float = 10.0, what: str = "something") -> None:
    end = time.monotonic() + seconds
    while not check():  # type: ignore[operator]
        if time.monotonic() > end:
            raise AssertionError(f"waited too long for {what}")
        time.sleep(0.02)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        environment = mock.patch.dict(os.environ, {"PATH": str(self.bin)})  # no nvidia-smi but the fake
        environment.start()
        self.addCleanup(environment.stop)
        desktop = mock.patch.object(server, "_desktop_folders", return_value=None)  # never the real Comfy Desktop
        self.desktop = desktop.start()
        self.addCleanup(desktop.stop)
        desktop2 = mock.patch.object(server, "_desktop2_folders", return_value=None)  # nor the real Comfy Desktop 2
        self.desktop2 = desktop2.start()
        self.addCleanup(desktop2.stop)
        comfy_cli = mock.patch.object(server, "_comfy_cli_folders", return_value=None)  # nor the real comfy-cli
        self.comfy_cli = comfy_cli.start()
        self.addCleanup(comfy_cli.stop)
        self.stub = self.root / "stub.py"
        self.stub.write_text(STUB.replace("__ROOT__", repr(str(ROOT))), encoding="utf-8")
        self.starts = self.root / "starts.txt"
        self.sleepers: "list[subprocess.Popen]" = []
        self.addCleanup(self.end_all)

    def end_all(self) -> None:
        """Ends every process a test started: the server of the record, and the stand-ins."""
        with contextlib.suppress(OSError, formats.FormatError):
            record = server.read_record(self.home)
            if record is not None and server.is_alive(record):
                server._kill_tree(record["pid"])
                until(lambda: not server.is_alive(record), 10, "the server to end")
        for child in list(server._children):
            with contextlib.suppress(OSError):
                server._kill_tree(child.pid)
                child.wait(10)
        for one in self.sleepers:
            with contextlib.suppress(OSError):
                server._kill_tree(one.pid)
                one.wait(10)
            if one.stdout:
                one.stdout.close()
        server._reap()

    def command(self, port: int, *more: str) -> "list[str]":
        return [sys.executable, str(self.stub), "--port", str(port), "--starts", str(self.starts), *more]

    def configure(self, port: int, *more: str) -> str:
        """Writes the machine config for a stub on this port, and returns the address."""
        address = f"http://127.0.0.1:{port}"
        server.configure(self.home, address=address, start_command=self.command(port, *more))
        return address

    def assertNotListening(self, address: str) -> None:
        self.assertFalse(server._listening(Comfy(address)), f"something still listens at {address}")

    def started_count(self) -> int:
        return len(self.starts.read_text().split()) if self.starts.exists() else 0

    def sleeper(self) -> "subprocess.Popen":
        one = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.sleepers.append(one)
        until(lambda: server.process_began(one.pid) is not None, 10, "the process to be there")
        return one

    def fake_server(self) -> FakeComfy:
        """A ComfyUI that is already running in this process, and the machine config pointing at it."""
        fake = FakeComfy()
        self.addCleanup(fake.stop)
        self.addCleanup(fake.gate.set)
        server.configure(self.home, address=fake.address)
        return fake

    def put_smi(self, **state: object) -> None:
        """A nvidia-smi on the PATH that says this: gpu (the line of the card), apps (the lines of the programs), code, say, sleep."""
        script, path, calls = self.root / "smi.py", self.root / "smi.json", self.root / "smi-calls.txt"
        script.write_text(SMI.replace("__STATE__", repr(str(path))).replace("__CALLS__", repr(str(calls))), encoding="utf-8")
        path.write_text(json.dumps(state), encoding="utf-8")
        if ON_WINDOWS:
            (self.bin / "nvidia-smi.cmd").write_text(f'@"{sys.executable}" -S "{script}" %*\r\n', encoding="utf-8")
        else:
            program = self.bin / "nvidia-smi"
            program.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "{script}" "$@"\n', encoding="utf-8")
            program.chmod(0o755)
        self.smi_state = path

    def smi_calls(self) -> "list[list[str]]":
        calls = self.root / "smi-calls.txt"
        return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []

    def say(self, **state: object) -> None:
        self.smi_state.write_text(json.dumps(state), encoding="utf-8")


class Processes(Case):
    def test_a_process_has_a_moment_it_began_that_does_not_change(self) -> None:
        mine = server.process_began(os.getpid())
        self.assertTrue(mine)
        self.assertEqual(mine, server.process_began(os.getpid()))
        one = self.sleeper()
        self.assertNotEqual(server.process_began(one.pid), mine)
        self.assertEqual(server.process_began(one.pid), server.process_began(one.pid))

    def test_a_process_that_is_gone_began_never(self) -> None:
        one = self.sleeper()
        one.kill()
        until(lambda: server.process_began(one.pid) is None, 10, "the process to be gone")  # also before it is collected
        one.wait(10)
        self.assertIsNone(server.process_began(one.pid))

    def test_numbers_that_are_no_process_began_never(self) -> None:
        for pid in (0, -1, 2**31 - 2, True, "12", None, 1.5):
            with self.subTest(pid=pid):
                self.assertIsNone(server.process_began(pid))  # type: ignore[arg-type]

    def test_a_number_used_again_by_another_program_is_not_the_server(self) -> None:
        one = self.sleeper()
        record = {"pid": one.pid, "began": "not the moment it began"}
        self.assertFalse(server.is_alive(record))
        self.assertTrue(server.is_alive({"pid": one.pid, "began": server.process_began(one.pid)}))
        self.assertFalse(server.is_alive({"pid": one.pid, "began": ""}))

    def test_the_children_of_a_process_are_found(self) -> None:
        parent = subprocess.Popen(
            [sys.executable, "-c", "import subprocess, sys, time\nc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\nprint(c.pid, flush=True)\ntime.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=NO_WINDOW,
        )
        self.sleepers.append(parent)
        child = int(parent.stdout.readline())  # type: ignore[union-attr]
        found = server.descendants(server.parent_table(), parent.pid)
        self.assertIn(child, found)
        self.assertNotIn(parent.pid, found)
        self.assertNotIn(os.getpid(), found)
        server._kill_tree(parent.pid)
        until(lambda: server.process_began(child) is None and server.process_began(parent.pid) is None, 10, "the whole tree to end")

    def test_descendants_of_a_table(self) -> None:
        table = {10: 1, 11: 10, 12: 11, 13: 10, 20: 2, 21: 20, 1: 10}  # 1 and 10 are each other's parent: a table that is wrong must not loop
        self.assertEqual(server.descendants(table, 10), {1, 11, 12, 13})
        self.assertEqual(server.descendants(table, 20), {21})
        self.assertEqual(server.descendants(table, 99), set())

    def test_the_stat_of_a_linux_process_is_read_after_its_last_bracket(self) -> None:
        fields = "S 100 100 100 0 -1 4194304 1 0 0 0 0 0 0 0 20 0 1 0 987654 1000 1 18446744073709551615"
        self.assertEqual(server.parse_linux_stat(f"4242 (python3) {fields}\n"), ("S", 100, 987654))
        self.assertEqual(server.parse_linux_stat(f"4242 (a b) c) {fields}\n"), ("S", 100, 987654))
        self.assertEqual(server.parse_linux_stat(f"4242 (x) Z {fields[2:]}")[0], "Z")
        for bad in ("", "nothing", "4242 (x) S 1", "4242 (x) " + "S x " + "0 " * 30):
            with self.subTest(bad=bad):
                self.assertIsNone(server.parse_linux_stat(bad))


class Config(Case):
    def test_without_a_config_the_defaults_stand(self) -> None:
        config = server.settings(self.home)
        self.assertEqual((config.address, config.start_command), ("http://127.0.0.1:8188", None))
        self.assertEqual((config.wait_above_gpu_percent, config.wait_below_free_vram_mb), (60, 2048))
        self.assertFalse(self.home.exists())

    def test_what_is_written_is_read_back_and_the_rest_is_kept(self) -> None:
        formats.write(self.root / "other.json", "machine", {})
        self.home.mkdir()
        formats.write(self.home / "config.json", "machine", {"projects": [{"path": "/work/game", "models": ["a"]}], "comfyui": {"folder": "x"}})
        models = self.root / "models"
        models.mkdir()
        done = server.configure(self.home, address="http://localhost:8001", start_command=["python", "main.py", "--port", "8001"], wait_above_gpu_percent=0, wait_below_free_vram_mb=4096, models_folder=models)
        self.assertEqual(done, server.settings(self.home))
        self.assertEqual(done.as_dict(), {"address": "http://localhost:8001", "start_command": ["python", "main.py", "--port", "8001"], "models_folder": str(models.resolve()), "wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 4096})
        document = formats.read(self.home / "config.json", "machine")
        self.assertEqual(document["projects"], [{"path": "/work/game", "models": ["a"]}])
        self.assertEqual(document["comfyui"]["folder"], "x")
        self.assertFalse((self.home / "config.json.lock").exists())

    def test_a_models_folder_that_is_not_there_is_refused_and_one_from_here_is_written_whole(self) -> None:
        with self.assertRaisesRegex(ServerError, "no folder"):
            server.configure(self.home, models_folder=self.root / "nowhere")
        self.assertFalse((self.home / "config.json").exists())
        here = self.root / "here"
        here.mkdir()
        before = os.getcwd()
        os.chdir(self.root)
        try:
            written = server.configure(self.home, models_folder="here").models_folder
        finally:
            os.chdir(before)
        self.assertEqual(written, str(here.resolve()))
        self.assertEqual(server.configure(self.home, address="http://127.0.0.1:9000").models_folder, written)

    def test_one_thing_at_a_time_leaves_the_others(self) -> None:
        server.configure(self.home, address="http://127.0.0.1:9000", start_command=["a"])
        server.configure(self.home, wait_above_gpu_percent=10)
        done = server.configure(self.home)
        self.assertEqual((done.address, done.start_command, done.wait_above_gpu_percent, done.wait_below_free_vram_mb), ("http://127.0.0.1:9000", ["a"], 10, 2048))
        self.assertIsNone(server.configure(self.home, no_start_command=True).start_command)

    def test_an_address_that_is_not_this_machine_or_not_an_address_is_refused_and_nothing_is_written(self) -> None:
        for address in ("http://example.com:8188", "https://127.0.0.1:8188", "127.0.0.1:8188", "http://user:pw@127.0.0.1:8188", "http://127.0.0.1:8188/path", ""):
            with self.subTest(address=address):
                with self.assertRaises(ComfyError):
                    server.configure(self.home, address=address)
        self.assertFalse((self.home / "config.json").exists())

    def test_a_limit_that_is_not_a_number_in_range_is_refused(self) -> None:
        for name, value in (("wait_above_gpu_percent", 101), ("wait_above_gpu_percent", -1), ("wait_below_free_vram_mb", -1), ("wait_below_free_vram_mb", float("nan")), ("wait_above_gpu_percent", True), ("wait_below_free_vram_mb", "2048")):
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(ServerError, name):
                    server.configure(self.home, **{name: value})  # type: ignore[arg-type]
        self.assertFalse((self.home / "config.json").exists())

    def test_a_start_command_and_no_start_command_together_make_no_sense(self) -> None:
        with self.assertRaisesRegex(ServerError, "both"):
            server.configure(self.home, start_command=["a"], no_start_command=True)

    def test_a_config_somebody_wrote_badly_is_told_in_words_and_not_overwritten(self) -> None:
        self.home.mkdir()
        bad = json.dumps({"format": "keepcool/machine", "version": 1, "comfyui": {"start_command": "python main.py"}})
        (self.home / "config.json").write_text(bad, encoding="utf-8")
        for call in (lambda: server.settings(self.home), lambda: server.configure(self.home, address="http://127.0.0.1:1"), lambda: server.status(self.home), lambda: server.start(self.home)):
            with self.assertRaisesRegex(formats.FormatError, "start_command"):
                call()
        self.assertEqual((self.home / "config.json").read_text(encoding="utf-8"), bad)

    def test_two_writers_at_once_lose_nothing(self) -> None:
        errors = []

        def write(number: int) -> None:
            try:
                server.configure(self.home, **({"wait_above_gpu_percent": number} if number % 2 else {"wait_below_free_vram_mb": number}))
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=write, args=(number,)) for number in range(1, 9)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        done = server.settings(self.home)
        self.assertIn(done.wait_above_gpu_percent, (1, 3, 5, 7))
        self.assertIn(done.wait_below_free_vram_mb, (2, 4, 6, 8))


class DesktopStructure(Case):
    """What the server inside Comfy Desktop needs, as the app leaves it. The folders here are made by the test."""

    def setUp(self) -> None:
        super().setUp()
        self.appdata, self.local = self.root / "appdata", self.root / "local"
        self.base = self.root / "base"
        self.app = self.local / "Programs" / "ComfyUI" / "resources" / "ComfyUI"
        self.options = ["--listen", "--port", "--base-directory", "--extra-model-paths-config", "--output-directory", "--input-directory", "--user-directory", "--front-end-root", "--database-url"]
        self.make()

    def make(self) -> None:
        (self.appdata / "ComfyUI").mkdir(parents=True, exist_ok=True)
        (self.appdata / "ComfyUI" / "config.json").write_text(json.dumps({"installState": "installed", "basePath": str(self.base)}), encoding="utf-8")
        (self.appdata / "ComfyUI" / "extra_models_config.yaml").write_text("comfyui_desktop:\n  base_path: x\n", encoding="utf-8")
        (self.base / ".venv" / "Scripts").mkdir(parents=True, exist_ok=True)
        (self.base / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
        (self.app / "comfy").mkdir(parents=True, exist_ok=True)
        (self.app / "main.py").write_text("print('server')\n", encoding="utf-8")
        (self.app / "web_custom_versions" / "desktop_app").mkdir(parents=True, exist_ok=True)
        self.declare(self.options)

    def declare(self, options: "list[str]") -> None:
        lines = ["parser = argparse.ArgumentParser()"] + [f'parser.add_argument("{option}", type=str, help="Overrides --base-directory and --port.")' for option in options]
        lines.append('parser.add_argument(\n    "--front-end-root",\n    type=str)' if "--front-end-root" in options and False else "")
        (self.app / "comfy" / "cli_args.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def build(self, port: int = 8000) -> "tuple[list[str] | None, Path | None, list[str]]":
        return server.desktop_command(port, self.appdata, self.local)

    def test_the_arguments_are_the_ones_the_app_gives_and_the_server_listens_here_only(self) -> None:
        command, folder, missing = self.build(8123)
        self.assertEqual(missing, [])
        self.assertEqual(folder, self.base)
        self.assertEqual(command, [
            str(self.base / ".venv" / "Scripts" / "python.exe"), str(self.app / "main.py"),
            "--user-directory", str(self.base / "user"), "--input-directory", str(self.base / "input"), "--output-directory", str(self.base / "output"),
            "--front-end-root", str(self.app / "web_custom_versions" / "desktop_app"), "--base-directory", str(self.base),
            "--database-url", "sqlite:///" + (self.base / "user" / "comfyui.db").as_posix(),
            "--extra-model-paths-config", str(self.appdata / "ComfyUI" / "extra_models_config.yaml"),
            "--listen", "127.0.0.1", "--port", "8123",
        ])

    def test_the_base_directory_is_always_there(self) -> None:
        self.assertIn("--base-directory", self.build()[0])  # type: ignore[operator]

    def test_a_convenience_the_server_no_longer_has_is_left_out(self) -> None:
        self.declare([option for option in self.options if option not in ("--database-url", "--user-directory")])
        command, _, missing = self.build()
        self.assertEqual(missing, [])
        self.assertNotIn("--database-url", command)  # type: ignore[arg-type]
        self.assertNotIn("--user-directory", command)  # type: ignore[arg-type]
        self.assertIn("--base-directory", command)  # type: ignore[arg-type]

    def test_an_option_that_is_needed_and_gone_is_missing_and_nothing_is_built(self) -> None:
        for option in ("--base-directory", "--front-end-root", "--extra-model-paths-config", "--listen", "--port"):
            with self.subTest(option=option):
                self.declare([other for other in self.options if other != option])
                command, folder, missing = self.build()
                self.assertEqual((command, folder), (None, None))
                self.assertEqual(len(missing), 1)
                self.assertIn(option, missing[0])

    def test_an_option_only_mentioned_in_a_help_text_is_not_an_option(self) -> None:
        self.declare([option for option in self.options if option != "--port"])  # every line above still says "--port" in its help
        self.assertIn("--port", self.build()[2][0])

    def test_an_option_after_a_short_name_or_on_its_own_line_is_found(self) -> None:
        (self.app / "comfy" / "cli_args.py").write_text(
            'parser.add_argument("--listen", type=str)\nparser.add_argument("-p", "--port", type=int)\nparser.add_argument("--base-directory")\nparser.add_argument(\n    "--front-end-root",\n    type=str,\n)\n'
            'parser.add_argument("--extra-model-paths-config")\n', encoding="utf-8")
        self.assertEqual(self.build()[2], [])

    def test_each_thing_that_is_missing_is_named(self) -> None:
        cases = {
            "the configuration of Comfy Desktop": self.appdata / "ComfyUI" / "config.json",
            "the server of the app": self.app / "main.py",
            "the extra model paths": self.appdata / "ComfyUI" / "extra_models_config.yaml",
            "the Python of ComfyUI": self.base / ".venv" / "Scripts" / "python.exe",
            "the list of the options": self.app / "comfy" / "cli_args.py",
        }
        for words, path in cases.items():
            with self.subTest(words=words):
                self.make()
                path.unlink()
                command, folder, missing = self.build()
                self.assertIsNone(command)
                self.assertTrue(any(words in line and str(path) in line for line in missing), missing)

    def test_everything_that_is_missing_comes_in_one_answer(self) -> None:
        for path in (self.app / "main.py", self.appdata / "ComfyUI" / "extra_models_config.yaml"):
            path.unlink()
        self.assertEqual(len(self.build()[2]), 2)

    def test_a_configuration_that_cannot_be_read_is_told_and_not_a_crash(self) -> None:
        for text in ("", "not json", "[]", "null", '{"basePath": 5}', '{"basePath": ""}', '{"basePath": "' + str(self.root / "nowhere").replace("\\", "/") + '"}', "[" * 100000):
            with self.subTest(text=text[:20]):
                (self.appdata / "ComfyUI" / "config.json").write_text(text, encoding="utf-8")
                command, folder, missing = self.build()
                self.assertIsNone(command)
                self.assertTrue(any("config.json" in line or "base folder" in line for line in missing), missing)

    def test_a_base_folder_without_python_is_the_problem_of_the_python(self) -> None:
        (self.base / ".venv" / "Scripts" / "python.exe").unlink()
        self.assertIn("the Python of ComfyUI", self.build()[2][0])


class Start(Case):
    def test_nothing_answers_and_nothing_is_started_where_there_is_no_command_and_no_app(self) -> None:
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}")  # not the usual port: a ComfyUI may answer there
        with self.assertRaises(ServerError) as caught:
            server.start(self.home, wait_s=1)
        self.assertIn("--start-command", str(caught.exception))
        self.assertIn("--address", str(caught.exception))
        self.assertFalse((self.home / "server.json").exists())
        self.assertFalse((self.home / "comfyui.log").exists())

    def test_a_server_that_answers_is_used_and_no_second_one_is_started(self) -> None:
        fake = self.fake_server()
        server.configure(self.home, start_command=self.command(free_port()))
        done = server.start(self.home, wait_s=1)
        self.assertEqual((done["started"], done["address"], done["pid"]), (False, fake.address, None))
        self.assertEqual(done["how"], "already running")
        self.assertEqual(done["version"], "0.4.2")
        self.assertEqual(self.started_count(), 0)
        self.assertFalse((self.home / "server.json").exists())

    def test_another_program_on_the_port_is_not_taken_for_comfyui(self) -> None:
        fake = self.fake_server()
        fake.override["/system_stats"] = (200, b'{"hello": "this is a web page"}')
        server.configure(self.home, start_command=self.command(free_port()))
        with self.assertRaisesRegex(ServerError, "not ComfyUI"):
            server.start(self.home, wait_s=1)
        self.assertEqual(self.started_count(), 0)

    def test_a_command_that_names_no_program_starts_nothing(self) -> None:
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}", start_command=["no-such-program-anywhere", "--port", "1"])
        with self.assertRaisesRegex(ServerError, "no-such-program-anywhere"):
            server.start(self.home, wait_s=1)
        self.assertFalse((self.home / "server.json").exists())

    def test_it_starts_the_server_with_the_command_and_remembers_it(self) -> None:
        port = free_port()
        address = self.configure(port)
        done = server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual((done["started"], done["address"], done["warnings"]), (True, address, []))
        self.assertEqual(done["how"], "the start command of the machine config")
        record = server.read_record(self.home)
        self.assertEqual((record["pid"], record["address"], record["log"], record["command"]), (done["pid"], address, str(self.home / "comfyui.log"), self.command(port)))
        self.assertEqual(record["began"], server.process_began(record["pid"]))
        self.assertTrue(record["began"])
        self.assertEqual(Comfy(address).version().version, "0.4.2")
        self.assertIn("stub: listening", (self.home / "comfyui.log").read_text())
        self.assertFalse((self.home / "server.json.lock").exists())

    def test_asked_again_it_uses_the_server_and_starts_no_second(self) -> None:
        self.configure(free_port())
        first = server.start(self.home, wait_s=30, poll_s=0.05)
        second = server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual((first["started"], second["started"]), (True, False))
        self.assertEqual((second["pid"], second["how"]), (first["pid"], "already running (started by KeepCool)"))
        self.assertEqual(self.started_count(), 1)

    def test_two_sessions_at_once_make_one_server(self) -> None:
        self.configure(free_port())
        results: "list[dict]" = []
        errors: "list[BaseException]" = []

        def ask() -> None:
            try:
                results.append(server.start(self.home, wait_s=60, poll_s=0.05))
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=ask) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.started_count(), 1)
        self.assertEqual(sorted(result["started"] for result in results), [False, False, False, True])
        self.assertEqual(len({result["pid"] for result in results}), 1)

    def test_a_server_that_is_still_loading_is_waited_for_and_not_started_again(self) -> None:
        port = free_port()
        self.configure(port, "--mode", "silent")
        with self.assertRaisesRegex(ServerError, "(?s)does not answer at .* after 1 seconds.*still running.*stub: given") as caught:
            server.start(self.home, wait_s=1, poll_s=0.05)
        self.assertIn("run the start command again", str(caught.exception))
        pid = server.read_record(self.home)["pid"]
        self.assertTrue(server.is_alive(server.read_record(self.home)))
        with self.assertRaisesRegex(ServerError, "does not answer"):
            server.start(self.home, wait_s=0.5, poll_s=0.05)
        self.assertEqual((self.started_count(), server.read_record(self.home)["pid"]), (1, pid))

    def test_a_server_that_ends_is_reported_with_what_its_log_says_and_forgotten(self) -> None:
        self.configure(free_port(), "--mode", "exit")
        with self.assertRaises(ServerError) as caught:
            server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertRegex(str(caught.exception), "ended with the code 3 before it answered")
        self.assertIn("boom: the models folder is missing", str(caught.exception))
        self.assertFalse((self.home / "server.json").exists())

    def test_a_server_that_another_session_started_and_that_ends_while_waited_for_is_reported(self) -> None:
        one = self.sleeper()
        address = self.configure(free_port())
        formats.write(self.home / "server.json", "server", {"pid": one.pid, "began": server.process_began(one.pid), "started": formats.timestamp(), "address": address, "log": str(self.root / "theirs.log"), "command": ["x"]})
        (self.root / "theirs.log").write_text("out of memory, giving up\n", encoding="utf-8")
        threading.Timer(0.5, lambda: server._kill_tree(one.pid)).start()
        with self.assertRaisesRegex(ServerError, "(?s)ended before it answered.*out of memory, giving up"):
            server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual(self.started_count(), 0)
        self.assertIsNone(server.read_record(self.home))

    def test_a_server_whose_beginning_the_system_would_not_say_is_started_with_a_warning_and_never_stopped_later(self) -> None:
        self.configure(free_port())
        with mock.patch.object(server, "process_began", return_value=None):
            done = server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual(len(done["warnings"]), 1)
        self.assertIn("will not stop it", done["warnings"][0])
        self.assertEqual(server.read_record(self.home)["began"], "")
        self.assertFalse(server.stop(self.home)["stopped"])
        self.assertTrue(server.status(self.home)["running"])

    def test_a_record_of_a_process_that_is_gone_does_not_stop_a_new_start(self) -> None:
        port = free_port()
        address = self.configure(port)
        formats.write(self.home / "server.json", "server", {"pid": 2**31 - 2, "began": "123", "started": formats.timestamp(), "address": address, "log": "x", "command": ["x"]})
        done = server.start(self.home, wait_s=30, poll_s=0.05)
        self.assertTrue(done["started"])
        self.assertNotEqual(server.read_record(self.home)["pid"], 2**31 - 2)

    def test_a_server_of_ours_that_is_alive_at_another_address_is_not_joined_by_a_second(self) -> None:
        self.configure(free_port())
        server.start(self.home, wait_s=30, poll_s=0.05)
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}")
        with self.assertRaisesRegex(ServerError, "started a server earlier"):
            server.start(self.home, wait_s=1)
        self.assertEqual(self.started_count(), 1)

    def test_the_log_is_replaced_at_each_start_and_the_one_before_is_kept(self) -> None:
        port = free_port()
        self.configure(port)
        server.start(self.home, wait_s=30, poll_s=0.05)
        server.stop(self.home)
        first = (self.home / "comfyui.log").read_text()
        server.configure(self.home, start_command=self.command(port, "--no-models"))
        server.start(self.home, wait_s=30, poll_s=0.05)
        server.stop(self.home)
        server.start(self.home, wait_s=30, poll_s=0.05)
        server.stop(self.home)
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), ["comfyui.log", "comfyui.log.1", "config.json"])
        self.assertIn("--no-models", (self.home / "comfyui.log.1").read_text())
        self.assertNotEqual((self.home / "comfyui.log").read_text(), first)
        self.assertEqual((self.home / "comfyui.log").read_text().count("stub: given"), 1)

    def test_the_server_outlives_the_session_that_started_it(self) -> None:
        self.configure(free_port())
        done = subprocess.run([sys.executable, str(DOOR), "comfy", "start", "--home", str(self.home), "--wait", "60"], capture_output=True, text=True, timeout=90, check=False, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0, done.stderr)
        started = json.loads(done.stdout)
        self.assertTrue(started["started"])
        time.sleep(0.5)  # the session is over by now: the server must still be there
        self.assertTrue(server.is_alive(server.read_record(self.home)))
        self.assertTrue(server.status(self.home)["running"])

    def test_ensure_can_be_asked_to_start_nothing(self) -> None:
        address = self.configure(free_port())
        with mock.patch.object(server, "start", side_effect=AssertionError("it was started")):
            with self.assertRaises(ServerError) as caught:
                server.ensure(self.home, start_it=False)
            self.assertIn("not running", str(caught.exception))
            with mock.patch.object(server, "_answering", return_value=object()):
                comfy, started = server.ensure(self.home, start_it=False)
        self.assertEqual((comfy.address, started), (address, False))

    def test_ensure_gives_a_client_and_says_whether_it_started_the_server(self) -> None:
        address = self.configure(free_port())
        comfy, started = server.ensure(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual((comfy.address, started, comfy.version().version), (address, True, "0.4.2"))
        comfy, started = server.ensure(self.home, wait_s=30, poll_s=0.05)
        self.assertEqual((comfy.address, started), (address, False))


@unittest.skipUnless(ON_WINDOWS, "Comfy Desktop is a Windows program")
class DesktopStart(DesktopStructure):
    """The server inside Comfy Desktop, started for real from a folder made like the app's, with a virtual environment of its own."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        cls.venv = Path(cls.folder.name) / "venv"
        venv.create(cls.venv, with_pip=False)  # its python.exe is a launcher that starts the real interpreter as a child, as the one of the app does

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def make(self) -> None:
        super().make()
        shutil_copy = __import__("shutil").copytree
        shutil_copy(self.venv, self.base / ".venv", dirs_exist_ok=True)
        (self.app / "main.py").write_text(self.stub.read_text(encoding="utf-8"), encoding="utf-8")

    def point_at_the_app(self, port: int) -> None:
        self.desktop.return_value = (self.appdata, self.local)
        server.configure(self.home, address=f"http://127.0.0.1:{port}")

    def test_it_starts_the_server_of_the_app_with_the_base_directory_and_stops_it_with_its_children(self) -> None:
        port = free_port()
        self.point_at_the_app(port)
        done = server.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual((done["started"], done["how"]), (True, "the server inside Comfy Desktop"))
        self.assertEqual(done["warnings"], [])
        log = (self.home / "comfyui.log").read_text()
        self.assertIn("--base-directory", log)
        self.assertIn(str(self.base).replace("\\", "\\\\"), log)  # the log shows the list of arguments, so the backslashes are doubled
        self.assertIn("'--listen', '127.0.0.1'", log)
        pid = done["pid"]
        everything = {pid, *server.descendants(server.parent_table(), pid)}
        self.assertGreaterEqual(len(everything), 2)  # the launcher, and the interpreter it started
        server.stop(self.home)
        until(lambda: all(server.process_began(one) is None for one in everything), 10, "the launcher and its child to end")
        self.assertNotListening(f"http://127.0.0.1:{port}")

    def test_a_server_that_offers_no_checkpoint_is_started_with_a_warning(self) -> None:
        port = free_port()
        self.point_at_the_app(port)
        (self.app / "main.py").write_text(self.stub.read_text(encoding="utf-8").replace('options.no_models', 'True'), encoding="utf-8")
        done = server.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual(len(done["warnings"]), 1)
        self.assertIn("no checkpoint", done["warnings"][0])

    def test_a_structure_that_changed_starts_nothing_and_asks_for_the_command(self) -> None:
        self.point_at_the_app(free_port())
        (self.app / "main.py").unlink()
        with self.assertRaises(ServerError) as caught:
            server.start(self.home, wait_s=1)
        self.assertIn("main.py", str(caught.exception))
        self.assertIn("--start-command", str(caught.exception))
        self.assertFalse((self.home / "server.json").exists())

    def test_the_start_command_of_the_machine_comes_before_the_app(self) -> None:
        port = free_port()
        self.point_at_the_app(port)
        (self.app / "main.py").unlink()  # the app is no use, and the command does not need it
        server.configure(self.home, start_command=self.command(port))
        self.assertEqual(server.start(self.home, wait_s=60, poll_s=0.1)["how"], "the start command of the machine config")


class DesktopAddress(Case):
    def test_the_server_of_the_app_is_only_started_on_the_address_of_this_machine_by_number(self) -> None:
        self.desktop.return_value = (self.root / "a", self.root / "b")
        (self.root / "a" / "ComfyUI").mkdir(parents=True)
        (self.root / "a" / "ComfyUI" / "config.json").write_text("{}", encoding="utf-8")  # the app is installed (broken or not), so the address is what counts
        server.configure(self.home, address="http://[::1]:9999")
        with self.assertRaisesRegex(ServerError, "only started on 127.0.0.1"):
            server.start(self.home, wait_s=1)

    def test_a_system_without_the_app_has_no_folders_for_it(self) -> None:
        with mock.patch.object(server, "_ON_WINDOWS", False):
            self.desktop.stop() if False else None
        self.assertIsNone(server._desktop_folders())  # patched to nothing in these tests, and on this system it is only looked for on Windows


class Process(Case):
    """How the server is created: on Windows with CREATE_NO_WINDOW and nothing else, elsewhere in a session of its own."""

    def spawn(self, on_windows: bool) -> dict:
        calls = []

        class Child:
            pid = 4242

            def poll(self) -> None:
                return None

        def popen(arguments: list, **options: object) -> Child:
            calls.append((arguments, options))
            return Child()

        self.home.mkdir()
        with mock.patch.object(server, "_ON_WINDOWS", on_windows), mock.patch.object(server, "_NO_WINDOW", 0x08000000), mock.patch.object(server.subprocess, "Popen", popen):
            try:
                server._spawn(self.home, ["program", "--port", "1"], self.root)
            finally:
                server._children.clear()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["program", "--port", "1"])
        return calls[0][1]

    def test_on_windows_it_is_no_window_and_never_detached(self) -> None:
        options = self.spawn(True)
        self.assertEqual(options["creationflags"], 0x08000000)
        self.assertNotIn("start_new_session", options)

    def test_elsewhere_it_has_a_session_of_its_own(self) -> None:
        options = self.spawn(False)
        self.assertIs(options["start_new_session"], True)
        self.assertNotIn("creationflags", options)

    def test_it_reads_nothing_and_writes_its_output_to_the_log_with_errors_in_it(self) -> None:
        options = self.spawn(False)
        self.assertEqual((options["stdin"], options["stderr"], options["cwd"]), (subprocess.DEVNULL, subprocess.STDOUT, self.root))
        self.assertEqual(options["stdout"].name, str(self.home / "comfyui.log"))
        self.assertEqual(options["env"]["PYTHONUNBUFFERED"], "1")


class Stop(Case):
    def serve(self, *more: str) -> dict:
        self.configure(free_port(), *more)
        return server.start(self.home, wait_s=30, poll_s=0.05)

    def test_it_stops_the_server_it_started_when_the_queue_is_empty(self) -> None:
        started = self.serve()
        done = server.stop(self.home)
        self.assertEqual((done["stopped"], done["pid"]), (True, started["pid"]))
        self.assertIsNone(server.process_began(started["pid"]))
        self.assertIsNone(server.read_record(self.home))
        self.assertFalse((self.home / "server.json.lock").exists())
        self.assertNotListening(started["address"])

    def test_it_does_not_stop_a_server_while_another_run_draws_with_an_empty_queue(self) -> None:
        started = self.serve()
        other = self.sleeper()
        folder = self.home / server.DRAWING
        folder.mkdir()
        for name, pid, began in (("other", other.pid, server.process_began(other.pid)), ("gone", 999999, "1"), ("recycled", os.getppid(), "1")):
            formats.write(folder / f"{name}.json", "drawing", {"pid": pid, "began": began, "started": formats.timestamp()})
        (folder / "odd.json").write_text("not json", encoding="utf-8")
        with server.drawing(self.home):  # this process is not in its own way
            self.assertEqual(server.others_drawing(self.home), [other.pid])
            with self.assertRaisesRegex(ServerError, f"process {other.pid}"):
                server.stop(self.home)
        self.assertTrue(server.is_alive(server.read_record(self.home)))
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["odd.json", "other.json"])  # what is gone left nothing
        server._kill_tree(other.pid)
        other.wait(10)
        with server.drawing(self.home):
            self.assertTrue(server.stop(self.home)["stopped"])
        self.assertNotListening(started["address"])

    def test_it_never_stops_a_server_with_jobs_in_the_queue(self) -> None:
        started = self.serve()
        comfy = Comfy(started["address"])
        comfy.submit(HOLD, round="r1", project="p", item=None)
        until(lambda: comfy.queue().running, 10, "the job to run")
        comfy.submit(HOLD, round="r2", project="p", item=None)
        with self.assertRaisesRegex(ServerError, r"1 running and 1 waiting \(2 from KeepCool, 0 from other programs\)"):
            server.stop(self.home)
        self.assertTrue(server.is_alive(server.read_record(self.home)))
        self.assertEqual(comfy.version().version, "0.4.2")

    def test_the_jobs_of_other_programs_count_too(self) -> None:
        started = self.serve()
        other = Comfy(started["address"])
        status, _ = other._post("/prompt", {"prompt": HOLD, "prompt_id": "abc", "client_id": "somebody-else"})
        self.assertEqual(status, 200)
        with self.assertRaisesRegex(ServerError, "0 from KeepCool, 1 from other programs"):
            server.stop(self.home)
        self.assertTrue(server.is_alive(server.read_record(self.home)))

    def test_a_server_whose_queue_cannot_be_read_is_not_stopped(self) -> None:
        self.configure(free_port(), "--mode", "silent")
        with self.assertRaises(ServerError):
            server.start(self.home, wait_s=0.5, poll_s=0.05)
        with self.assertRaisesRegex(ServerError, "(?s)cannot be read.*so it is not stopped"):
            server.stop(self.home)
        self.assertTrue(server.is_alive(server.read_record(self.home)))

    def test_there_is_no_way_to_force_it(self) -> None:
        for arguments in (["stop", "--force"], ["stop", "-f"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                server.main(arguments)
        self.assertNotIn("force", " ".join(server.stop.__code__.co_varnames))

    def test_with_nothing_recorded_nothing_is_stopped_even_if_a_server_answers(self) -> None:
        fake = self.fake_server()
        with self.assertRaisesRegex(ServerError, "has not started a server"):
            server.stop(self.home)
        self.assertEqual(fake.requests, [])

    def test_a_record_of_a_process_that_is_gone_is_only_removed(self) -> None:
        address = self.configure(free_port())
        formats.write(self.home / "server.json", "server", {"pid": 2**31 - 2, "began": "123", "started": formats.timestamp(), "address": address, "log": "x", "command": ["x"]})
        done = server.stop(self.home)
        self.assertEqual(done["stopped"], False)
        self.assertIn("is gone", done["reason"])
        self.assertIsNone(server.read_record(self.home))

    def test_a_number_that_another_program_has_now_is_never_stopped(self) -> None:
        one = self.sleeper()
        address = self.configure(free_port())
        formats.write(self.home / "server.json", "server", {"pid": one.pid, "began": "the moment the server began", "started": formats.timestamp(), "address": address, "log": "x", "command": ["x"]})
        done = server.stop(self.home)
        self.assertFalse(done["stopped"])
        self.assertIn("another program", done["reason"])
        self.assertIsNone(one.poll())
        self.assertIsNotNone(server.process_began(one.pid))
        self.assertIsNone(server.read_record(self.home))

    def test_a_record_that_could_not_tell_the_moment_stops_nothing(self) -> None:
        one = self.sleeper()
        address = self.configure(free_port())
        formats.write(self.home / "server.json", "server", {"pid": one.pid, "began": "", "started": formats.timestamp(), "address": address, "log": "x", "command": ["x"]})
        self.assertFalse(server.stop(self.home)["stopped"])
        self.assertIsNone(one.poll())

    def test_a_record_that_is_not_sound_is_told_in_words(self) -> None:
        self.home.mkdir()
        (self.home / "server.json").write_text('{"format": "keepcool/server", "version": 1, "pid": "12"}', encoding="utf-8")
        with self.assertRaisesRegex(formats.FormatError, '"pid"'):
            server.stop(self.home)


class Free(Case):
    def test_the_memory_is_freed_when_the_queue_is_empty(self) -> None:
        fake = self.fake_server()
        self.assertEqual(server.free(self.home), {"freed": True, "reason": None})
        self.assertEqual(len(fake.free_calls), 1)

    def test_the_memory_is_not_freed_while_there_is_a_job(self) -> None:
        fake = self.fake_server()
        fake.enqueue(HOLD)
        until(lambda: fake.running, 10, "the job to run")
        done = server.free(self.home)
        self.assertEqual(done["freed"], False)
        self.assertIn("queue is not empty", done["reason"])
        self.assertEqual(fake.free_calls, [])

    def test_with_no_server_there_is_nothing_to_free(self) -> None:
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}")
        with self.assertRaisesRegex(ServerError, "nothing to free"):
            server.free(self.home)


class Status(Case):
    def test_nothing_answers(self) -> None:
        address = f"http://127.0.0.1:{free_port()}"
        server.configure(self.home, address=address)
        done = server.status(self.home)
        self.assertEqual((done["address"], done["running"], done["started_by_keepcool"], done["queue"]), (address, False, False, None))
        self.assertFalse(done["load"]["known"])

    def test_a_server_that_somebody_else_started(self) -> None:
        fake = self.fake_server()
        fake.enqueue(HOLD)
        until(lambda: fake.running, 10, "the job to run")
        fake.enqueue(HOLD, extra={"keepcool": {"round": "r1", "project": "p"}})
        done = server.status(self.home)
        self.assertEqual((done["running"], done["started_by_keepcool"], done["pid"], done["version"]), (True, False, None, "0.4.2"))
        self.assertEqual(done["queue"], {"running": 1, "pending": 1, "keepcool": 1, "others": 1})
        json.dumps(done)

    def test_a_server_that_keepcool_started(self) -> None:
        started = self.configure(free_port())
        pid = server.start(self.home, wait_s=30, poll_s=0.05)["pid"]
        done = server.status(self.home)
        self.assertEqual((done["running"], done["started_by_keepcool"], done["pid"], done["address"]), (True, True, pid, started))
        self.assertEqual(done["queue"], {"running": 0, "pending": 0, "keepcool": 0, "others": 0})
        self.assertEqual(done["log"], str(self.home / "comfyui.log"))

    def test_another_program_on_the_port_is_said_and_not_called_comfyui(self) -> None:
        fake = self.fake_server()
        fake.override["/system_stats"] = (200, b"[]")
        done = server.status(self.home)
        self.assertEqual((done["running"], done["other_program"]), (False, True))
        self.assertIn("not ComfyUI", done["problem"])

    def test_a_queue_that_cannot_be_read_is_said(self) -> None:
        fake = self.fake_server()
        fake.override["/queue"] = (200, b'{"queue_running": 5, "queue_pending": []}')
        done = server.status(self.home)
        self.assertEqual((done["running"], done["queue"]), (True, None))
        self.assertIn("queue", done["queue_problem"])

    def test_the_load_of_the_card_is_in_it(self) -> None:
        self.fake_server()
        self.put_smi(gpu="12, 3000, 24576", apps="")
        self.assertEqual(server.status(self.home)["load"]["used_mb"], 3000)


class WithoutServerShare(Case):
    """For the tests of the card alone: what ComfyUI holds is nothing, unless a test asks for the real thing with self.real_share()."""

    def setUp(self) -> None:
        super().setUp()
        self.share = mock.patch.object(server, "_comfyui_share", return_value=(0.0, False, set()))
        self.share.start()
        self.addCleanup(self.share.stop)

    def real_share(self) -> None:
        self.share.stop()


class LoadOfTheCard(WithoutServerShare):
    GAME = "4321, C:\\Games\\Big Game\\game.exe, 6000\n77, C:\\Apps\\browser.exe, [N/A]\n"

    def test_without_nvidia_smi_the_load_is_not_known(self) -> None:
        now = server.load(self.home)
        self.assertFalse(now.known)
        self.assertIn("nvidia-smi is not there", now.why_unknown)
        self.assertIsNone(now.busy_because(server.settings(self.home)))

    def test_the_numbers_and_the_programs_are_read(self) -> None:
        self.put_smi(gpu="35, 8000, 24576\n", apps=self.GAME)
        now = server.load(self.home)
        self.assertEqual((now.known, now.gpu_percent, now.used_mb, now.total_mb), (True, 35, 8000, 24576))
        self.assertEqual(now.programs, [server.Program(4321, "game.exe", 6000), server.Program(77, "browser.exe", None)])
        self.assertEqual(now.free_for_comfyui_mb, 24576 - 8000)
        for call in self.smi_calls():
            self.assertIn("--format=csv,noheader,nounits", call)

    def test_what_nvidia_smi_cannot_say_is_not_believed(self) -> None:
        for gpu in ("N/A, N/A, N/A", "35, 8000", "35, 8000, 24576, 1", "120, 5, 10", "10, 30000, 24576", "10, 5, 0", "x, y, z", "-5, 5, 10", "nan, 5, 10", "", "No devices were found"):
            with self.subTest(gpu=gpu):
                self.put_smi(gpu=gpu, apps="")
                now = server.load(self.home)
                self.assertFalse(now.known)
                self.assertIn("nvidia-smi", now.why_unknown)

    def test_a_nvidia_smi_that_fails_is_not_a_crash(self) -> None:
        self.put_smi(gpu="", code=9, say="NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.")
        now = server.load(self.home)
        self.assertFalse(now.known)
        self.assertIn("ended with 9", now.why_unknown)
        self.assertIn("couldn't communicate", now.why_unknown)

    def test_a_nvidia_smi_that_does_not_answer_in_time_is_given_up(self) -> None:
        self.put_smi(gpu="35, 8000, 24576", sleep=1)
        with mock.patch.object(server, "SMI_TIMEOUT_S", 0.3):
            now = server.load(self.home)
        self.assertFalse(now.known)
        self.assertIn("did not answer within 0.3 seconds", now.why_unknown)

    def test_the_programs_are_a_help_and_not_a_need(self) -> None:
        self.put_smi(gpu="35, 8000, 24576", apps="", code=5, say="no list", apps_fail=True)
        self.say(gpu="35, 8000, 24576", code=0)
        self.assertTrue(server.load(self.home).known)

    def test_lines_about_programs_that_are_not_lines_about_programs_are_left_out(self) -> None:
        self.put_smi(gpu="35, 8000, 24576", apps="No running processes found\nabc, x, 5\n12, only two\n13, \"a, b.exe\", 40\n")
        self.assertEqual(server.load(self.home).programs, [server.Program(13, "a, b.exe", 40)])

    def test_busy_by_memory_and_busy_by_use_are_told_with_who(self) -> None:
        self.put_smi(gpu="20, 23000, 24576", apps=self.GAME)
        why = server.load(self.home).busy_because(server.settings(self.home))
        self.assertIn("only 1576 MiB of video memory are free for ComfyUI, and it needs 2048", why)
        self.assertIn("game.exe (process 4321, 6000 MiB)", why)
        self.assertIn("browser.exe (process 77)", why)
        self.say(gpu="90, 1000, 24576", apps="")
        why = server.load(self.home).busy_because(server.settings(self.home))
        self.assertIn("working at 90%, above the 60% allowed", why)
        self.assertIn("names no program", why)

    def test_a_card_within_the_limits_is_not_busy(self) -> None:
        self.put_smi(gpu="60, 22528, 24576", apps="")  # 60 is not above 60, and 2048 MiB free is not below 2048
        self.assertIsNone(server.load(self.home).busy_because(server.settings(self.home)))

    def test_a_limit_of_zero_is_switched_off(self) -> None:
        self.put_smi(gpu="99, 24500, 24576", apps="")
        config = server.settings(self.home)
        now = server.load(self.home)
        self.assertIsNotNone(now.busy_because(config))
        server.configure(self.home, wait_above_gpu_percent=0)
        self.assertNotIn("working at", now.busy_because(server.settings(self.home)))
        server.configure(self.home, wait_below_free_vram_mb=0)
        self.assertIsNone(now.busy_because(server.settings(self.home)))

    def test_the_memory_held_by_our_own_idle_comfyui_is_not_busy(self) -> None:
        self.real_share()
        fake = self.fake_server()
        held = 22000 * 1024 * 1024
        fake.override["/system_stats"] = (200, json.dumps({"system": {"comfyui_version": "0.4.2"}, "devices": [{"name": "g", "vram_total": 25769803776, "vram_free": 1, "torch_vram_total": held}]}).encode())
        self.put_smi(gpu="0, 23000, 24576", apps="")  # 1576 MiB are free, which is little, but all but 1000 MiB of what is used is ComfyUI's
        now = server.load(self.home)
        self.assertEqual((now.held_by_comfyui_mb, now.free_for_comfyui_mb), (22000, 24576 - 23000 + 22000))
        self.assertIsNone(now.busy_because(server.settings(self.home)))
        fake.stop()
        self.assertIsNotNone(server.load(self.home).busy_because(server.settings(self.home)))  # the same numbers with nobody to hold it: somebody else has it

    def test_what_comfyui_says_it_holds_cannot_make_up_memory_that_is_not_used(self) -> None:
        self.real_share()
        fake = self.fake_server()
        fake.override["/system_stats"] = (200, json.dumps({"system": {"comfyui_version": "0.4.2"}, "devices": [{"name": "g", "torch_vram_total": 10**15}]}).encode())
        self.put_smi(gpu="0, 1000, 24576", apps="")
        now = server.load(self.home)
        self.assertEqual((now.held_by_comfyui_mb, now.free_for_comfyui_mb), (1000, 24576))

    def test_without_torch_numbers_it_is_the_difference_that_ComfyUI_gives(self) -> None:
        self.real_share()
        fake = self.fake_server()
        fake.override["/system_stats"] = (200, json.dumps({"system": {"comfyui_version": "0.4.2"}, "devices": [{"name": "g", "vram_total": 10 * 1024**3, "vram_free": 4 * 1024**3}]}).encode())
        self.put_smi(gpu="0, 7000, 24576", apps="")
        self.assertEqual(server.load(self.home).held_by_comfyui_mb, 6144)

    def test_the_use_of_the_card_is_not_held_against_it_while_comfyui_has_jobs(self) -> None:
        self.real_share()
        fake = self.fake_server()
        self.put_smi(gpu="95, 5000, 24576", apps="")
        self.assertIn("working at 95%", server.load(self.home).busy_because(server.settings(self.home)))
        fake.enqueue(HOLD)
        until(lambda: fake.running, 10, "the job to run")
        now = server.load(self.home)
        self.assertTrue(now.comfyui_has_jobs)
        self.assertIsNone(now.busy_because(server.settings(self.home)))

    def test_the_processes_of_the_server_that_keepcool_started_are_not_named_as_busy(self) -> None:
        self.real_share()
        parent = subprocess.Popen(
            [sys.executable, "-c", "import subprocess, sys, time\nc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\nprint(c.pid, flush=True)\ntime.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=NO_WINDOW,
        )
        self.sleepers.append(parent)
        child = int(parent.stdout.readline())  # type: ignore[union-attr]
        self.home.mkdir()
        formats.write(self.home / "server.json", "server", {"pid": parent.pid, "began": server.process_began(parent.pid), "started": formats.timestamp(), "address": "http://127.0.0.1:1", "log": "x", "command": ["x"]})
        self.put_smi(gpu="0, 9000, 24576", apps=f"{parent.pid}, python.exe, 10\n{child}, python.exe, 5000\n55, game.exe, 3000\n")
        self.assertEqual([one.name for one in server.load(self.home).programs], ["game.exe"])


class Clock:
    """Time that passes only when the test sleeps, and what happens then."""

    def __init__(self, on_sleep: "object" = None) -> None:
        self.now = 0.0
        self.slept: "list[float]" = []
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.slept))  # type: ignore[operator]


class WaitForTheCard(WithoutServerShare):
    def wait(self, clock: Clock, told: "list[str]", **options: float) -> dict:
        return server.wait_until_free(self.home, say=told.append, sleep=clock.sleep, clock=clock, **options)

    def test_a_free_card_is_not_waited_for(self) -> None:
        self.put_smi(gpu="10, 2000, 24576", apps="")
        clock, told = Clock(), []
        done = self.wait(clock, told)
        self.assertEqual((done["free"], done["known"], done["waited_s"], clock.slept, told), (True, True, 0.0, [], []))

    def test_without_nvidia_smi_it_says_the_load_is_not_known_and_does_not_wait(self) -> None:
        clock, told = Clock(), []
        done = self.wait(clock, told)
        self.assertEqual((done["free"], done["known"], clock.slept, told), (True, False, [], []))
        self.assertIn("nvidia-smi is not there", done["why"])

    def test_a_busy_card_is_waited_for_with_one_line_when_it_begins(self) -> None:
        self.put_smi(gpu="90, 9000, 24576", apps="4321, C:\\Games\\game.exe, 6000\n")
        clock = Clock(lambda number: self.say(gpu="10, 2000, 24576", apps="") if number == 3 else None)
        told: "list[str]" = []
        done = self.wait(clock, told, at_most_s=100, poll_s=5)
        self.assertEqual((done["free"], done["known"], done["waited_s"], clock.slept), (True, True, 15.0, [5, 5, 5]))
        self.assertEqual(len(told), 1)
        self.assertIn("The graphics card is busy", told[0])
        self.assertIn("game.exe (process 4321, 6000 MiB)", told[0])
        self.assertIn("Waiting up to 100 seconds", told[0])

    def test_it_gives_up_after_the_time_given(self) -> None:
        self.put_smi(gpu="90, 9000, 24576", apps="")
        clock, told = Clock(), []
        done = self.wait(clock, told, at_most_s=12, poll_s=5)
        self.assertEqual((done["free"], done["known"]), (False, True))
        self.assertIn("working at 90%", done["why"])
        self.assertLessEqual(done["waited_s"], 12)
        self.assertLessEqual(clock.now, 12)
        self.assertEqual(len(told), 1)

    def test_with_both_limits_at_zero_the_card_is_not_asked(self) -> None:
        server.configure(self.home, wait_above_gpu_percent=0, wait_below_free_vram_mb=0)
        self.put_smi(gpu="100, 24576, 24576", apps="")
        clock, told = Clock(), []
        done = self.wait(clock, told)
        self.assertEqual((done["free"], done["load"], self.smi_calls()), (True, None, []))
        self.assertIn("switched off", done["why"])

    def test_the_idle_comfyui_of_ours_does_not_hold_the_wait(self) -> None:
        self.real_share()
        fake = self.fake_server()
        fake.override["/system_stats"] = (200, json.dumps({"system": {"comfyui_version": "0.4.2"}, "devices": [{"name": "g", "vram_total": 1, "vram_free": 1, "torch_vram_total": 23000 * 1024 * 1024}]}).encode())
        self.put_smi(gpu="0, 23500, 24576", apps="")
        clock, told = Clock(), []
        self.assertEqual((self.wait(clock, told)["free"], clock.slept), (True, []))


class Commands(Case):
    def run_command(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = server.main([*arguments, "--home", str(self.home)] if arguments[0] != "config" or True else list(arguments))
        return code, out.getvalue(), err.getvalue()

    def test_config_writes_and_prints_what_it_read_back(self) -> None:
        code, out, _ = self.run_command("config", "--address", "http://127.0.0.1:8200", "--start-command", '["python", "main.py", "--port", "8200"]', "--wait-above-gpu-percent", "75")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"address": "http://127.0.0.1:8200", "start_command": ["python", "main.py", "--port", "8200"], "models_folder": None, "wait_above_gpu_percent": 75, "wait_below_free_vram_mb": 2048})
        code, out, _ = self.run_command("config")
        self.assertEqual(json.loads(out)["address"], "http://127.0.0.1:8200")
        code, out, _ = self.run_command("config", "--no-start-command")
        self.assertIsNone(json.loads(out)["start_command"])

    def test_a_start_command_is_a_json_list_and_nothing_else(self) -> None:
        for text in ("python main.py", "{}", "[]", '["python", 3]', '[""]', "[", '"python"'):
            with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                server.main(["config", "--home", str(self.home), "--start-command", text])
        self.assertFalse((self.home / "config.json").exists())

    def test_a_wrong_address_is_one_line_on_stderr_and_exit_1(self) -> None:
        code, out, err = self.run_command("config", "--address", "http://example.com:8188")
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("keepcool: "))
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_status_prints_json(self) -> None:
        self.fake_server()
        code, out, _ = self.run_command("status")
        self.assertEqual((code, json.loads(out)["running"]), (0, True))

    def test_start_prints_json_and_a_failure_is_exit_1_with_the_reason(self) -> None:
        self.configure(free_port())
        code, out, _ = self.run_command("start", "--wait", "30")
        self.assertEqual((code, json.loads(out)["started"]), (0, True))
        server.stop(self.home)
        self.configure(free_port(), "--mode", "exit")
        code, out, err = self.run_command("start", "--wait", "30")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("boom", err)

    def test_stop_and_free(self) -> None:
        self.configure(free_port())
        server.start(self.home, wait_s=30, poll_s=0.05)
        code, out, _ = self.run_command("free")
        self.assertEqual((code, json.loads(out)["freed"]), (0, True))
        code, out, _ = self.run_command("stop")
        self.assertEqual((code, json.loads(out)["stopped"]), (0, True))
        code, out, err = self.run_command("stop")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("has not started a server", err)

    def test_free_with_a_job_is_exit_1_and_says_why(self) -> None:
        fake = self.fake_server()
        fake.enqueue(HOLD)
        until(lambda: fake.running, 10, "the job to run")
        code, out, _ = self.run_command("free")
        self.assertEqual((code, json.loads(out)["freed"]), (1, False))

    def test_wait_prints_json_and_gives_up_with_exit_1_and_one_line_on_stderr(self) -> None:
        self.put_smi(gpu="95, 20000, 24576", apps="")
        code, out, err = self.run_command("wait", "--at-most", "0.3", "--poll", "0.1")
        self.assertEqual((code, json.loads(out)["free"]), (1, False))
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("The graphics card is busy", err)
        self.put_smi(gpu="5, 2000, 24576", apps="")
        code, out, err = self.run_command("wait", "--at-most", "1")
        self.assertEqual((code, json.loads(out)["free"], err), (0, True, ""))

    def test_the_door_knows_the_command(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR), "comfy", "config", "--home", str(self.home)], capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["address"], "http://127.0.0.1:8188")
        listed = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL)
        self.assertIn("comfy", listed.stderr)


class TheSourceOfTheCommand(unittest.TestCase):
    def test_the_start_command_is_read_from_the_machine_config_and_from_nowhere_else(self) -> None:
        source = (ROOT / "plugin" / "keepcool" / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("keepcool.json", source)
        self.assertNotIn('"config")', source)  # the file of a project is kind "config": it is never read here
        self.assertNotIn("DETACHED_PROCESS", source.replace("never with DETACHED_PROCESS", "").replace("With DETACHED_PROCESS", ""))
        self.assertIn("shell", source)
        self.assertNotIn("shell=True", source)


class AskingPs(unittest.TestCase):
    """ps, which tells when a process began on macOS and the BSDs, is asked where the system keeps it."""

    @unittest.skipUnless(os.path.isfile("/bin/ps"), "a system with /bin/ps")
    def test_ps_answers_even_with_a_path_that_does_not_hold_it(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": ""}):
            said = server._ps(["-o", "pid=", "-p", str(os.getpid())])
        self.assertEqual(said.strip(), str(os.getpid()))

    def test_a_process_that_ps_shows_as_ended_began_never(self) -> None:
        cases = {
            "Ss   Fri Dec  4 12:07:32 2026  ": "Fri Dec 4 12:07:32 2026",
            "Z    Fri Dec  4 12:07:32 2026": None,  # ended, not collected yet: listed by ps, but no process
            "Z+   Fri Dec  4 12:07:32 2026": None,
            "": None,
            "S": None,
        }
        for said, began in cases.items():
            with self.subTest(said=said), mock.patch.object(server, "_ps", return_value=said):
                self.assertEqual(server._began_ps(4242), began)

    def test_a_ps_that_cannot_be_run_says_nothing_and_raises_nothing(self) -> None:
        with mock.patch.object(server.subprocess, "run", side_effect=FileNotFoundError(2, "No such file or directory", "ps")):
            self.assertEqual(server._ps(["-A", "-o", "pid=,ppid="]), "")


if __name__ == "__main__":
    unittest.main()
