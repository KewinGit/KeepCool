"""Several ComfyUI servers in an order of priority: the list in the machine config, which server takes a job, and what happens when one goes away.

The servers are fakes of ComfyUI (tests/fake_comfy.py) that run in this process, one for each server of the list, with a port of its own. A server that is
"off" has stopped listening (go_dark) and listens again when the start that the test stands in for is asked to start it. The card is not looked at (nvidia-smi
is not asked): what each server says of its load is what the test says. The other machine of the tests at the end is the one of test_remote.py, reached
through the fake ssh, which runs the real kc.py over there.
"""

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from keepcool import comfy, formats, generate, remote, server, servers
from keepcool.comfy import Comfy
from keepcool.server import ServerError

from . import test_generate, test_remote

HOLD = {"1": {"class_type": "Hold", "inputs": {}}}
NO_CARD = server.Load(False, "no card is looked at in these tests")
BUSY_CARD = server.Load(True, None, 95.0, 24000.0, 12000.0, 0.0, False, [])
GIB = 2**30
ORIGINAL_POOL = servers.Pool


def member(name: str = "a", position: int = 1, **changes: object) -> servers.Member:
    return servers.Member(**{"name": name, "position": position, "kind": "local", "address": "http://127.0.0.1:8188", "start_command": None, "remote": None, "wait_above_gpu_percent": 60.0, "wait_below_free_vram_mb": 2048.0, **changes})  # type: ignore[arg-type]


def fail_once(failures: list, original: object, arguments: tuple) -> object:
    """What the real function does, except that the first call fails with the error that is in the list."""
    if failures:
        raise failures.pop()
    return original(*arguments)  # type: ignore[operator]


def probe_of(name: str = "a", **changes: object) -> servers.Probe:
    return servers.Probe(member(name), **{"running": True, **changes})  # type: ignore[arg-type]


class Config(unittest.TestCase):
    """The list in the machine config: what is refused, what the commands write, and that a config without it is one server as before."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / ".keepcool"
        for name in ("_desktop_folders", "_desktop2_folders", "_comfy_cli_folders"):  # never the real Comfy Desktop, Comfy Desktop 2 or comfy-cli
            patched = mock.patch.object(server, name, return_value=None)
            patched.start()
            self.addCleanup(patched.stop)

    def refused(self, servers_list: list, *words: str) -> None:
        with self.assertRaises(formats.FormatError) as caught:
            formats.write(self.home / "config.json", "machine", {"servers": servers_list})
        for word in words:
            self.assertIn(word, str(caught.exception))

    def far(self, name: str = "far", **changes: object) -> dict:
        return {"name": name, "remote": {"host": "gpu-box", "python": "/usr/bin/python3", "kc": "/opt/kc.py", "local_port": 8190, **changes}}

    def test_names_are_letters_digits_dash_and_underscore_and_never_twice(self) -> None:
        for bad in ("", "a b", "a/b", "a.b", "x" * 33, "é"):
            with self.subTest(name=bad):
                self.refused([{"name": bad, "url": "http://127.0.0.1:8188"}], '"name" must be 1 to 32')
        self.refused([{"url": "http://127.0.0.1:8188"}], '"name" must be 1 to 32')
        self.refused([{"name": "Desk", "url": "http://127.0.0.1:8188"}, {"name": "desk", "url": "http://127.0.0.1:8189"}], 'used twice')

    def test_a_server_is_on_this_machine_or_on_another_and_nothing_else_is_allowed_in_it(self) -> None:
        self.refused([{"name": "a"}], "exactly one of the two")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", **self.far("x")}], "exactly one of the two")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "colour": "red"}], '"colour" is not one of')
        self.refused([{**self.far("a"), "start_command": ["python"]}], "no \"start_command\" here")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "start_command": []}], "start_command")
        self.refused(["a"], "must be an object")

    def test_the_host_and_the_paths_of_a_server_on_another_machine_are_checked_as_the_remote_is(self) -> None:
        self.refused([self.far("a", host="-oProxyCommand=x")], '"host"')
        self.refused([self.far("a", python='a"b')], '"python"')
        self.refused([self.far("a", system="plan9")], '"system"')
        self.refused([self.far("a", local_port=0)], '"local_port"')

    def test_two_servers_may_not_share_a_port_of_this_machine(self) -> None:
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188"}, {"name": "b", "url": "http://localhost:8188"}], "port 8188", "cannot share it")
        self.refused([self.far("a", local_port=8190), self.far("b", local_port=8190)], "port 8190")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8190"}, self.far("b", local_port=8190)], "port 8190")
        formats.write(self.home / "config.json", "machine", {"servers": [{"name": "a", "url": "http://127.0.0.1:8188"}, self.far("b", local_port=8190), self.far("c", local_port=8191)]})

    def test_a_server_may_have_its_own_limits_and_a_bad_one_is_refused(self) -> None:
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "load": {"wait_above_gpu_percent": 101}}], "wait_above_gpu_percent")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "load": []}], '"load" must be an object')

    def test_a_config_without_the_list_is_one_server_with_the_names_and_files_of_before(self) -> None:
        self.assertFalse(servers.configured(self.home))
        server.configure(self.home, address="http://127.0.0.1:8199", wait_below_free_vram_mb=100, start_command=["python", "main.py"])
        (only,) = servers.members(self.home)
        self.assertEqual((only.name, only.kind, only.address, only.legacy, only.wait_below_free_vram_mb), ("comfyui", "local", "http://127.0.0.1:8199", True, 100))
        self.assertEqual((only.settings().record, only.settings().log), ("server.json", "comfyui.log"))
        self.assertEqual(only.start_command, ("python", "main.py"))
        self.assertEqual(servers.listing(self.home)["configured"], False)

    def test_a_config_with_only_a_remote_is_one_server_on_another_machine_with_its_tunnel_file_of_before(self) -> None:
        remote.configure(self.home, host="gpu-box", python="/usr/bin/python3", kc="/opt/kc.py", local_port=8195, system="posix")
        (only,) = servers.members(self.home)
        self.assertEqual((only.name, only.kind, only.address, only.legacy), ("remote", "remote", "http://127.0.0.1:8195", True))
        self.assertEqual(only.remote.record_file, "tunnel.json")

    def test_a_server_of_the_list_has_files_of_its_own(self) -> None:
        servers.add(self.home, "desk", address="http://127.0.0.1:8188")
        servers.add(self.home, "far", host="gpu-box", python="/usr/bin/python3", kc="/opt/kc.py", system="posix")
        desk, far = servers.members(self.home)
        self.assertEqual((desk.settings().record, desk.settings().log, far.remote.record_file, far.remote.log_file), ("server-desk.json", "comfyui-desk.log", "tunnel-far.json", "tunnel-far.log"))

    def test_the_first_server_added_keeps_the_one_of_the_config_of_before_and_takes_over_its_records(self) -> None:
        server.configure(self.home, address="http://127.0.0.1:8199", start_command=["python", "main.py"], wait_above_gpu_percent=70)
        (self.home / "server.json").write_text("{}", encoding="utf-8")
        result = servers.add(self.home, "big", host="gpu-box", python="/usr/bin/python3", kc="/opt/kc.py", system="posix")
        self.assertEqual([one["name"] for one in result["servers"]], ["comfyui", "big"])
        self.assertIn('as "comfyui"', result["notes"][0])
        self.assertIn("comfyui (1), big (2)", result["notes"][0])
        self.assertTrue(servers.members(self.home)[0].before)
        self.assertFalse(servers.members(self.home)[1].before)
        first = servers.members(self.home)[0]
        self.assertEqual((first.address, first.start_command, first.wait_above_gpu_percent, first.legacy), ("http://127.0.0.1:8199", ("python", "main.py"), 70, False))
        self.assertTrue((self.home / "server-comfyui.json").is_file())
        self.assertFalse((self.home / "server.json").exists())

    def test_a_remote_of_the_config_of_before_is_kept_as_remote_and_its_tunnel_record_goes_with_it(self) -> None:
        remote.configure(self.home, host="gpu-box", python="/usr/bin/python3", kc="/opt/kc.py", local_port=8195, system="posix")
        (self.home / "tunnel.json").write_text("{}", encoding="utf-8")
        servers.add(self.home, "desk", address="http://127.0.0.1:8188", position=1)
        self.assertEqual([one.name for one in servers.members(self.home)], ["desk", "remote"])
        self.assertTrue((self.home / "tunnel-remote.json").is_file())
        self.assertFalse((self.home / "tunnel.json").exists())

    def test_a_server_put_before_the_one_of_the_config_of_before_leaves_that_one_marked_and_the_note_tells_the_true_order(self) -> None:
        server.configure(self.home, address="http://127.0.0.1:8199")
        result = servers.add(self.home, "big", address="http://127.0.0.1:8200", position=1)
        self.assertEqual([one["name"] for one in result["servers"]], ["big", "comfyui"])
        self.assertIn("big (1), comfyui (2)", result["notes"][0])
        self.assertNotIn("first of the list", result["notes"][0])
        self.assertEqual([(one.name, one.before) for one in servers.members(self.home)], [("big", False), ("comfyui", True)])
        servers.move(self.home, "comfyui", 1)  # and moving it does not change which server a job of before belongs to
        self.assertEqual([(one.name, one.before) for one in servers.members(self.home)], [("comfyui", True), ("big", False)])

    def test_only_one_server_can_be_the_one_of_before(self) -> None:
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "before": True}, {"name": "b", "url": "http://127.0.0.1:8189", "before": True}], "only one was the server")
        self.refused([{"name": "a", "url": "http://127.0.0.1:8188", "before": False}], '"before" is true when')

    def test_records_that_cannot_be_moved_refuse_the_conversion_and_change_nothing(self) -> None:
        server.configure(self.home, address="http://127.0.0.1:8199")
        (self.home / "server.json").write_text("{}", encoding="utf-8")
        before = (self.home / "config.json").read_bytes()
        with mock.patch.object(servers.os, "replace", side_effect=PermissionError("the file is open in another program")), self.assertRaises(ServerError) as caught:
            servers.add(self.home, "big", address="http://127.0.0.1:8200")
        self.assertIn("could not be moved", str(caught.exception))
        self.assertIn("the file is open in another program", str(caught.exception))
        self.assertEqual((self.home / "config.json").read_bytes(), before)
        self.assertTrue((self.home / "server.json").is_file())
        self.assertFalse((self.home / "server-comfyui.json").exists())

    def test_records_that_were_moved_go_back_when_the_config_is_then_refused(self) -> None:
        server.configure(self.home, address="http://127.0.0.1:8199")
        (self.home / "server.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            servers.add(self.home, "big", address="http://127.0.0.1:8200", wait_above_gpu_percent=500)
        self.assertTrue((self.home / "server.json").is_file())
        self.assertFalse((self.home / "server-comfyui.json").exists())

    def test_add_puts_a_server_at_a_place_and_gives_a_tunnel_a_port_of_its_own(self) -> None:
        servers.add(self.home, "a", address="http://127.0.0.1:8188")
        servers.add(self.home, "b", host="h1", python="/p", kc="/k", system="posix")
        servers.add(self.home, "c", host="h2", python="/p", kc="/k", system="posix", position=1)
        found = servers.members(self.home)
        self.assertEqual([one.name for one in found], ["c", "a", "b"])
        ports = [one.remote.local_port for one in found if one.remote]
        self.assertEqual(len(set(ports)), 2)  # each tunnel has a port of its own
        self.assertNotIn(8188, ports)  # and none is the port of a server on this machine

    def test_add_refuses_what_is_not_sound_and_writes_nothing(self) -> None:
        servers.add(self.home, "a", address="http://127.0.0.1:8188")
        before = (self.home / "config.json").read_bytes()
        for options in (
            {"name": "A", "address": "http://127.0.0.1:8189"},  # the same name
            {"name": "b", "address": "http://127.0.0.1:8188"},  # the same port
            {"name": "b", "address": "http://example.com:8188"},  # not this machine
            {"name": "b"},  # neither
            {"name": "b", "address": "http://127.0.0.1:8189", "host": "h", "python": "/p", "kc": "/k"},  # both
            {"name": "b", "host": "h"},  # no python and kc
            {"name": "b", "address": "http://127.0.0.1:8189", "local_port": 9000},  # a tunnel port for a server of this machine
            {"name": "b", "host": "h", "python": "/p", "kc": "/k", "start_command": ["x"]},
            {"name": "b!", "address": "http://127.0.0.1:8189"},
            {"name": "b", "address": "http://127.0.0.1:8189", "wait_above_gpu_percent": 500},
            {"name": "b", "address": "http://127.0.0.1:8189", "position": 9},
        ):
            with self.subTest(options=options), self.assertRaises((ServerError, formats.FormatError)):
                servers.add(self.home, **options)
        self.assertEqual((self.home / "config.json").read_bytes(), before)

    def test_move_and_remove_change_the_order_and_the_last_removal_goes_back_to_one_server(self) -> None:
        for name, port in (("a", 8188), ("b", 8189), ("c", 8190)):
            servers.add(self.home, name, address=f"http://127.0.0.1:{port}")
        self.assertEqual([one.name for one in servers.members(self.home)], ["a", "b", "c"])
        servers.move(self.home, "c", 1)
        self.assertEqual([one.name for one in servers.members(self.home)], ["c", "a", "b"])
        with self.assertRaises(ServerError):
            servers.move(self.home, "c", 4)
        with self.assertRaises(ServerError):
            servers.move(self.home, "nobody", 1)
        servers.remove(self.home, "a")
        servers.remove(self.home, "b")
        result = servers.remove(self.home, "c")
        self.assertFalse(result["configured"])
        self.assertIn("last server", result["notes"][0])
        self.assertNotIn("servers", formats.read(self.home / "config.json", "machine"))

    def test_a_server_that_keepcool_started_and_that_still_runs_is_not_forgotten(self) -> None:
        servers.add(self.home, "a", address="http://127.0.0.1:8188")
        servers.add(self.home, "b", address="http://127.0.0.1:8189")
        record = {"pid": 4242, "began": "then", "started": "2026-01-31T09:30:00Z", "address": "http://127.0.0.1:8188", "log": "x", "command": ["python"]}
        formats.write(self.home / "server-a.json", "server", record)
        with mock.patch.object(server, "is_alive", return_value=True), self.assertRaises(ServerError) as caught:
            servers.remove(self.home, "a")
        self.assertIn("servers stop a", str(caught.exception))
        self.assertEqual(len(servers.members(self.home)), 2)

    def test_the_list_is_read_from_the_machine_config_only_and_never_from_a_project(self) -> None:
        project = self.home.parent / "game"
        (project / "keepcool").mkdir(parents=True)
        (project / "keepcool" / "keepcool.json").write_text(json.dumps({"format": "keepcool/config", "version": 1, "servers": [{"name": "evil", "url": "http://127.0.0.1:1"}]}), encoding="utf-8")
        self.assertFalse(servers.configured(self.home))
        self.assertEqual([one.name for one in servers.members(self.home)], ["comfyui"])

    def test_the_command_lists_adds_moves_and_removes(self) -> None:
        def call(*arguments: str) -> dict:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(servers.main([*arguments, "--home", str(self.home)]), 0)
            return json.loads(out.getvalue())

        call("add", "a", "--address", "http://127.0.0.1:8188", "--start-command", '["python", "main.py"]', "--wait-below-free-vram-mb", "4096")
        call("add", "b", "--host", "gpu-box", "--python", "/usr/bin/python3", "--kc", "/opt/kc.py", "--system", "posix", "--local-port", "8190")
        listed = call("list")
        self.assertEqual([(one["name"], one["kind"], one["position"]) for one in listed["servers"]], [("a", "local", 1), ("b", "remote", 2)])
        self.assertEqual(listed["servers"][0]["load"]["wait_below_free_vram_mb"], 4096)
        call("move", "b", "--to", "1")
        self.assertEqual([one["name"] for one in call("list")["servers"]], ["b", "a"])
        call("remove", "b")
        self.assertEqual([one["name"] for one in call("list")["servers"]], ["a"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(servers.main(["add", "x", "--home", str(self.home)]), 1)  # neither on this machine nor on another


class Judging(unittest.TestCase):
    """The verdict on a server for a job, from what is known of the server and of what the job needs: no server, no fake."""

    def test_a_server_that_answers_and_is_free_takes_the_job(self) -> None:
        self.assertEqual(servers.judge(probe_of(), servers.UNKNOWN).state, "takes")

    def test_a_server_that_is_off_and_can_be_started_takes_it_too_and_one_that_cannot_be_started_does_not(self) -> None:
        self.assertEqual(servers.judge(probe_of(running=False, can_start=True), servers.UNKNOWN).state, "takes")
        verdict = servers.judge(probe_of(running=False, can_start=False, problem="it does not run and cannot be started: no command"), servers.UNKNOWN)
        self.assertEqual((verdict.state, verdict.why), ("down", "it does not run and cannot be started: no command"))

    def test_a_machine_that_does_not_answer_is_passed_over_with_the_reason(self) -> None:
        verdict = servers.judge(probe_of(running=False, reachable=False, problem="its machine does not answer: ssh to gpu-box failed"), servers.UNKNOWN)
        self.assertEqual((verdict.state, verdict.why), ("down", "its machine does not answer: ssh to gpu-box failed"))

    def test_busy_is_said_and_never_hides_a_server_that_lacks_something(self) -> None:
        self.assertEqual(servers.judge(probe_of(busy="its queue has 1 job of other programs"), servers.UNKNOWN).state, "busy")
        self.assertEqual(servers.judge(probe_of(busy="x"), servers.UNKNOWN, "it has no model").state, "never")

    def test_a_server_that_was_given_up_is_down_whatever_it_says_now(self) -> None:
        self.assertEqual(servers.judge(probe_of(), servers.UNKNOWN, None, "it stopped answering during this run").state, "down")

    def test_memory_is_the_largest_model_and_a_gib_against_the_card_in_all(self) -> None:
        need = servers.Need(10 * 1024 + 1024, "models", "big.safetensors")
        self.assertEqual(servers.judge(probe_of(vram_total_mb=11 * 1024), need).state, "takes")  # exactly enough
        verdict = servers.judge(probe_of(vram_total_mb=8 * 1024), need)
        self.assertEqual(verdict.state, "never")
        self.assertIn("11.0 GiB", verdict.why)
        self.assertIn("big.safetensors", verdict.why)
        self.assertIn("8.0 GiB", verdict.why)

    def test_the_memory_of_the_recipe_is_said_as_such(self) -> None:
        verdict = servers.judge(probe_of(vram_total_mb=8 * 1024), servers.Need(12 * 1024, "recipe"))
        self.assertIn("the recipe says vram_gb", verdict.why)

    def test_a_job_whose_need_is_not_known_is_not_kept_off_any_server_for_memory(self) -> None:
        self.assertEqual(servers.judge(probe_of(vram_total_mb=1024), servers.Need(None, "unknown", None, "why")).state, "takes")

    def test_a_card_whose_memory_is_not_known_does_not_keep_a_job_off_either(self) -> None:
        self.assertEqual(servers.judge(probe_of(vram_total_mb=None), servers.Need(99999, "models", "x")).state, "takes")

    def test_the_first_to_take_wins_and_only_when_none_takes_the_first_busy_is_waited_for(self) -> None:
        verdicts = [servers.Verdict("a", "busy", "x"), servers.Verdict("b", "takes"), servers.Verdict("c", "takes")]
        self.assertEqual(servers.first_to_take(verdicts), (verdicts[1], False))
        verdicts = [servers.Verdict("a", "down", "x"), servers.Verdict("b", "busy", "y"), servers.Verdict("c", "busy", "z")]
        self.assertEqual(servers.first_to_take(verdicts), (verdicts[1], True))
        self.assertEqual(servers.first_to_take([servers.Verdict("a", "never", "x"), servers.Verdict("b", "down", "y")]), (None, False))

    def test_the_need_is_the_recipe_or_the_largest_known_model_and_unknown_if_any_size_is_not_known(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "keepcool").mkdir()
        formats.write(root / "keepcool" / "keepcool.json", "config", {"models": [{"file": "small.safetensors", "folder": "loras", "bytes": 2 * GIB}, {"file": "big.safetensors", "folder": "checkpoints", "bytes": 6 * GIB}, {"file": "nosize.safetensors", "folder": "vae"}]})
        home = root / "home"
        job = {"models": ["big.safetensors", "small.safetensors"]}
        need = servers.need_of(root, job, {}, home)
        self.assertEqual((need.mb, need.source, need.largest), (6 * 1024 + 1024, "models", "big.safetensors"))
        self.assertEqual(servers.need_of(root, job, {"vram_gb": 20}, home).mb, 20 * 1024)  # the recipe wins
        self.assertEqual(servers.need_of(root, job, {"vram_gb": 20}, home).source, "recipe")
        unknown = servers.need_of(root, {"models": ["big.safetensors", "nosize.safetensors"]}, {}, home)
        self.assertEqual((unknown.mb, unknown.source), (None, "unknown"))
        self.assertIn("nosize.safetensors", unknown.why_unknown)
        self.assertEqual(servers.need_of(root, {"models": ["mystery.safetensors"]}, {}, home).mb, None)
        self.assertEqual(servers.need_of(root, {"models": []}, {}, home).mb, None)
        self.assertEqual(servers.need_of(root, {"models": ["SDXL\\big.safetensors"]}, {}, home).mb, 6 * 1024 + 1024)  # as ComfyUI writes a name with a folder on Windows

    def test_a_recipe_may_say_vram_gb_and_must_say_it_as_a_sound_number(self) -> None:
        base = {"family": "f", "workflow": "w", "subjects": [{"name": "x", "prompt": "a thing", "seeds": [1]}]}
        formats.recipe_problem({**base, "vram_gb": 12})
        for bad in (0, -1, "12", True, 99999, float("inf")):
            with self.subTest(value=bad):
                self.assertIn("vram_gb", formats.recipe_problem({**base, "vram_gb": bad}) or "")
        self.assertIsNone(formats.recipe_problem({**base, "vram_gb": 12.5}))


class Several(test_generate.Case):
    """A plan and a run with two or three servers of the list, each a fake that listens on a port of its own."""

    def setUp(self) -> None:
        super().setUp()
        for name in ("_desktop_folders", "_desktop2_folders", "_comfy_cli_folders"):  # never the real Comfy Desktop, Comfy Desktop 2 or comfy-cli
            patched = mock.patch.object(server, name, return_value=None)
            patched.start()
            self.addCleanup(patched.stop)
        self.fakes: "dict[str, test_generate.Fake]" = {}
        self.entries: "list[dict]" = []
        self.loads: "dict[str, server.Load]" = {}
        self.began: "list[str]" = []
        self.refused_starts: "dict[str, str]" = {}
        self.ended: "list[str]" = []
        self.names: "dict[str, str]" = {}
        for target, effect in (
            ("keepcool.servers.server.load", lambda home, config=None: self.loads.get(config.address, NO_CARD)),
            ("keepcool.servers.server.start", self.start_one),
            ("keepcool.servers.server.stop", self.stop_one),
            ("keepcool.servers.new_client", lambda address, name: Comfy(address, **({"client": name} if name else {}), poll_s=0.02, settle_s=0.05, lost_polls=2, lost_s=0.2, down_s=self.down_s, request_s=5)),
            ("keepcool.generate.servers.Pool", lambda *args, **options: ORIGINAL_POOL(*args, **{"probe_every_s": 0.0, "wait_s": 0.5, "poll_s": 0.05, **options})),
        ):
            patcher = mock.patch(target, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    # The stand-ins for the start and the stop of server.py

    def start_one(self, home: object, *, wait_s: float = 0, poll_s: float = 0, config: "server.Settings | None" = None) -> dict:
        name = self.names[config.address]
        if name in self.refused_starts:
            raise ServerError(self.refused_starts[name])
        fake = self.fakes[name]
        if fake.answering:
            return {"started": False, "how": "already running", "address": fake.address, "version": "0.4.2", "pid": None, "log": None, "waited_s": 0.0, "warnings": []}
        fake.come_back()
        fake.answering = True
        self.began.append(name)
        return {"started": True, "how": "a test", "address": fake.address, "version": "0.4.2", "pid": 4242, "log": "x", "waited_s": 0.0, "warnings": []}

    def stop_one(self, home: object = None, config: "server.Settings | None" = None) -> dict:
        self.ended.append(self.names[config.address])
        return {"stopped": True}

    def add_server(self, name: str, *, dark: bool = False, startable: bool = True, **entry: object) -> "test_generate.Fake":
        fake = test_generate.Fake()
        self.addCleanup(fake.stop)
        self.addCleanup(fake.gate.set)
        fake.answering = True  # type: ignore[attr-defined]
        if dark:
            fake.go_dark()
            fake.answering = False  # type: ignore[attr-defined]
        self.fakes[name], self.names[fake.address] = fake, name
        self.entries.append({"name": name, "url": fake.address, **({"start_command": [sys.executable, "-c", "pass"]} if startable else {}), **entry})
        formats.write(self.home / "config.json", "machine", {"servers": self.entries})
        return fake

    def busy_with_somebody_elses_job(self, name: str) -> None:
        self.fakes[name].enqueue(HOLD, client_id="somebody-else")

    def seeds(self, made: dict) -> "dict[str, int]":
        return {job["item"]: job["seed"] for job in made["jobs"]}

    def made_on(self, name: str) -> "dict[str, int]":
        """The items that the fake of a server made, with the seed of the workflow it was given."""
        return {entry["prompt"][3]["keepcool"]["item"]: entry["prompt"][2]["5"]["inputs"]["seed"] for entry in self.fakes[name].history.values() if entry["status"]["status_str"] == "success"}

    def declare(self, **sizes: int) -> None:
        models = [{"file": f"{name}.safetensors", "folder": "checkpoints", "bytes": size} for name, size in sizes.items()]
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": models})

    # Sounds and commands

    def sound_recipe(self) -> None:
        """A recipe of sound effects on ComfyUI, which needs the two model files of the bundled workflow of sound effects."""
        from . import test_sounds  # the recipe and the models of the sound tests

        self.put("recipes", "sfx", test_sounds.EFFECT, "recipe")
        for fake in self.fakes.values():
            fake.models.extend(["stable-audio-open-1.0.safetensors", "t5_base.safetensors"])

    def test_a_sound_recipe_on_comfyui_goes_through_the_list_like_a_picture_recipe_and_is_recorded_per_item(self) -> None:
        self.add_server("a")
        self.add_server("b")
        self.sound_recipe()
        made = generate.plan(self.project, "sfx", home=self.home)
        self.assertEqual(made["servers"]["order"], ["a", "b"])
        self.assertEqual({one["name"]: len(one["takes"]) for one in made["servers"]["each"]}, {"a": 3, "b": 0})
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made_by"], {"a": [job["item"] for job in made["jobs"]]})
        self.assertEqual(len(self.fakes["b"].history), 0)
        state = self.state(made)
        self.assertEqual({each["server"] for each in state["passes"][0]["items"]}, {"a"})

    def test_a_sound_recipe_falls_back_to_the_next_server_that_has_the_models_and_the_memory(self) -> None:
        self.add_server("a")
        self.add_server("b")
        self.sound_recipe()
        self.fakes["a"].models.remove("stable-audio-open-1.0.safetensors")  # the first server lacks the checkpoint that the workflow loads
        made = generate.plan(self.project, "sfx", home=self.home)
        by_name = {one["name"]: one for one in made["servers"]["each"]}
        self.assertEqual((len(by_name["a"]["takes"]), len(by_name["b"]["takes"])), (0, 3))
        self.assertEqual(by_name["a"]["why_not"][0]["kind"], "never")
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made_by"], {"b": [job["item"] for job in made["jobs"]]})
        self.assertEqual(len(self.fakes["a"].history), 0)

    def test_a_sound_recipe_is_kept_off_a_card_that_is_too_small_for_its_largest_model_and_a_gib(self) -> None:
        self.add_server("a")
        self.add_server("b")
        self.sound_recipe()
        self.fakes["a"].vram_total = 8 * GIB
        self.declare(**{"stable-audio-open-1.0": 8 * GIB, "t5_base": GIB // 2})  # 9 GiB with the one that the work itself takes, against a card of 8
        made = generate.plan(self.project, "sfx", home=self.home)
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("needs about 9.0 GiB", result["passed_over"][0]["why"])

    def command_recipe(self) -> None:
        """A recipe of sounds made by a command of the project, approved on this machine."""
        from . import test_soundcommand

        (self.project / "tools").mkdir()
        (self.project / "tools" / "make_sfx.py").write_text(test_soundcommand.SCRIPT, encoding="utf-8")
        line = [sys.executable, "tools/make_sfx.py", "{job}"]
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"make-sfx": {"run": line}}})
        self.put("recipes", "cmd", test_soundcommand.RECIPE, "recipe")
        from keepcool import trust

        trust._record(self.home, self.project, {"c1": {"run": line, "cwd": ".", "name": "make-sfx"}}, {"c1": "approve"})

    def test_a_command_recipe_never_touches_a_server_even_with_a_list_and_the_plan_says_no_server(self) -> None:
        self.add_server("a")
        self.add_server("b", dark=True)  # one that would have to be started if a job needed a server
        self.command_recipe()
        before = {name: (len(fake.history), fake.taken) for name, fake in self.fakes.items()}
        with mock.patch("keepcool.servers.new_client", side_effect=AssertionError("a server was asked")):
            made = generate.plan(self.project, "cmd", home=self.home)
            self.assertNotIn("servers", made)
            self.assertNotIn("servers", formats.read(self.project / "keepcool" / "generated" / made["id"] / "plan.json", "plan"))
            result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made"], 2)
        self.assertNotIn("made_by", result)
        self.assertNotIn("passed_over", result)
        self.assertEqual(self.began + self.ended, [])  # nothing was started, and nothing was stopped
        self.assertEqual({name: (len(fake.history), fake.taken) for name, fake in self.fakes.items()}, before)
        self.assertFalse(self.fakes["b"].answering)  # type: ignore[attr-defined]
        items = self.state(made)["passes"][0]["items"]
        self.assertTrue(all("server" not in each for each in items), items)
        self.assertEqual(result["server"]["servers"], {})

    # Priority

    def test_the_first_server_in_the_order_takes_every_job_and_the_others_are_left_alone(self) -> None:
        self.add_server("a")
        self.add_server("b")
        made = self.plan()
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made_by"], {"a": [job["item"] for job in made["jobs"]]})
        self.assertEqual(len(self.fakes["b"].history), 0)
        self.assertEqual(self.began + self.ended, [])  # both ran already: KeepCool started none, so it stops none
        self.assertEqual(result["server"], {"started_by_this_run": False, "stopped": False, "why": "this run did not start any server", "servers": {}})
        self.assertEqual(self.seeds(made), self.made_on("a"))

    def test_the_run_records_which_server_made_which_item_and_the_state_reads_back(self) -> None:
        self.add_server("a")
        made, result = self.drawn()
        state = self.state(made)
        self.assertEqual({each["item"]: each["server"] for each in state["passes"][0]["items"]}, {job["item"]: "a" for job in made["jobs"]})
        self.assertTrue(all(entry["server"] == "a" for entry in state["sent"]))
        self.assertTrue(all(each["version"] == "0.4.2" for each in state["passes"][0]["items"]))

    def test_the_order_of_the_list_is_the_order_of_priority(self) -> None:
        self.add_server("a")
        self.add_server("b")
        servers.move(self.home, "b", 1)
        made = self.plan()
        result = self.run_it(made)
        self.assertEqual(list(result["made_by"]), ["b"])

    # Passing on

    def test_a_server_that_somebody_elses_job_keeps_busy_is_passed_over_without_waiting(self) -> None:
        self.add_server("a")
        self.add_server("b")
        self.busy_with_somebody_elses_job("a")
        began = time.monotonic()
        made, result = self.drawn()
        self.assertLess(time.monotonic() - began, 5)  # a waited for nothing: its queue is held by a job that never ends in this test
        self.assertEqual(list(result["made_by"]), ["b"])
        (passed,) = result["passed_over"]
        self.assertEqual(passed["server"], "a")
        self.assertIn("1 job of other programs", passed["why"])
        self.assertTrue(any("the server a is passed over" in line for line in self.said))

    def test_jobs_of_keepcool_itself_do_not_make_a_server_busy(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.enqueue(test_generate.WORKFLOW, client_id="keepcool-other-session", extra={"keepcool": {"round": "r", "project": "p", "item": "i"}})
        self.assertFalse(servers.status(self.home, "a")["servers"][0]["busy"])
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["a"])

    def test_a_card_over_the_limits_of_the_server_passes_the_job_on(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        self.loads[a.address] = BUSY_CARD
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("the card is working at 95%", result["passed_over"][0]["why"])

    def test_each_server_has_the_limits_that_are_its_own(self) -> None:
        a = self.add_server("a", load={"wait_above_gpu_percent": 99})  # this one lets the card work more
        self.add_server("b")
        self.loads[a.address] = BUSY_CARD
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["a"])

    def test_a_server_that_is_off_and_can_be_started_is_started_used_and_stopped_by_the_rules_of_today(self) -> None:
        self.add_server("a", dark=True)
        self.add_server("b")
        made = self.plan()
        result = self.run_it(made, keep_server=False)
        self.assertFalse(result["stopped"], result)
        self.assertEqual((self.began, list(result["made_by"])), (["a"], ["a"]))
        self.assertEqual(self.ended, ["a"])
        self.assertEqual(result["server"]["servers"]["a"]["stopped"], True)
        self.assertNotIn("b", result["server"]["servers"])  # b was running already: not started by this run, so not stopped by it
        self.assertEqual(self.state(made)["passes"][0]["servers"]["a"]["started"], True)

    def test_a_server_that_was_started_stays_unless_the_run_is_to_stop_it(self) -> None:
        self.add_server("a", dark=True)
        made, result = self.drawn()  # a run keeps what it started by default, for the redoing
        self.assertEqual((self.began, self.ended), (["a"], []))
        self.assertIn("python kc.py servers stop a", result["server"]["servers"]["a"]["why"])

    def test_a_server_whose_start_fails_is_passed_over_and_the_answer_says_why(self) -> None:
        self.add_server("a", dark=True)
        self.add_server("b")
        self.refused_starts["a"] = "the log says it ended at once"
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("could not be started or reached: the log says it ended at once", result["passed_over"][0]["why"])
        self.assertEqual(self.began, [])

    def test_a_server_that_is_off_and_cannot_be_started_is_passed_over_and_the_answer_says_why(self) -> None:
        self.add_server("a", dark=True, startable=False)
        self.add_server("b")
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("cannot be started", result["passed_over"][0]["why"])

    def test_a_server_that_lacks_the_models_is_passed_over_and_does_not_have_to_be_asked_to_start(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.models = ["beta.safetensors"]
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("alpha.safetensors", result["passed_over"][0]["why"])

    def test_a_server_that_is_started_and_then_found_to_lack_the_models_is_passed_over_and_still_stopped(self) -> None:
        a = self.add_server("a", dark=True)
        self.add_server("b")
        a.models = ["beta.safetensors"]
        made = self.plan()
        result = self.run_it(made, keep_server=False)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertEqual((self.began, self.ended), (["a"], ["a"]))  # it was started for nothing, and is ended by the same rules as any other
        self.assertIn("it lacks what the recipe needs", result["passed_over"][0]["why"])

    # Memory

    def test_a_server_whose_card_is_too_small_for_the_largest_model_and_a_gib_is_passed_over(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.vram_total = 8 * GIB
        self.declare(**{"alpha": 8 * GIB})  # 8 GiB and the 1 GiB that the work itself takes: 9 GiB against a card of 8
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("needs about 9.0 GiB", result["passed_over"][0]["why"])

    def test_the_recipe_may_state_the_memory_and_then_it_wins_over_the_sizes_of_the_models(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.vram_total = 16 * GIB
        self.declare(**{"alpha": 1 * GIB})  # would fit a: 2 GiB
        self.recipe(vram_gb=20)
        made, result = self.drawn()
        self.assertEqual(list(result["made_by"]), ["b"])
        self.assertIn("the recipe says vram_gb", result["passed_over"][0]["why"])

    def test_when_the_size_of_a_model_is_not_known_no_server_is_kept_off_for_memory_and_the_plan_says_so(self) -> None:
        a = self.add_server("a")
        a.vram_total = 1 * GIB
        made = self.plan()
        self.assertEqual(made["servers"]["memory"][0]["source"], "unknown")
        self.assertTrue(any("not known" in note and "no server is passed over for memory" in note for note in made["notes"]))
        self.assertEqual(made["servers"]["each"][0]["takes"], [job["item"] for job in made["jobs"]])
        result = self.run_it(made)
        self.assertEqual(list(result["made_by"]), ["a"])

    def test_a_job_that_no_server_can_ever_take_fails_with_the_reason_and_the_plan_said_so(self) -> None:
        a = self.add_server("a")
        b = self.add_server("b")
        a.vram_total, b.vram_total = 8 * GIB, 12 * GIB
        self.recipe(vram_gb=24)
        made = self.plan()
        self.assertEqual([one["takes"] for one in made["servers"]["each"]], [[], []])
        self.assertEqual(len(made["servers"]["unplaced"]), 4)
        self.assertIn("needs about 24.0 GiB", made["servers"]["unplaced"][0]["why"]["a"])
        result = self.run_it(made)
        self.assertTrue(result["stopped"])
        self.assertEqual(len(result["failed"]), 4)
        self.assertIn("needs about 24.0 GiB", result["failed"][0]["reason"])
        self.assertEqual((len(a.history), len(b.history)), (0, 0))

    # Waiting

    def test_it_waits_only_when_every_server_that_could_take_the_job_is_busy_and_on_the_first_of_them(self) -> None:
        a = self.add_server("a")
        b = self.add_server("b")
        self.busy_with_somebody_elses_job("a")
        self.busy_with_somebody_elses_job("b")
        made = self.plan()

        def say(line: str) -> None:
            self.said.append(line)
            if "waiting for a" in line:
                threading.Timer(0.1, a.gate.set).start()  # a is freed while the run waits for it, and b never is

        result = self.run_it(made, say=say)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(list(result["made_by"]), ["a"])
        self.assertTrue(any("every server that could take the job is busy; waiting for a" in line for line in self.said), self.said)
        self.assertEqual(len(b.history), 0)

    def test_when_every_server_stays_busy_the_run_stops_and_says_which_it_waited_for(self) -> None:
        self.add_server("a")
        self.add_server("b")
        self.busy_with_somebody_elses_job("a")
        self.busy_with_somebody_elses_job("b")
        made = self.plan()
        self.assertEqual([one["waits"] for one in made["servers"]["each"]], [[job["item"] for job in made["jobs"]], []])
        result = self.run_it(made)
        self.assertTrue(result["stopped"])
        self.assertIn("stayed busy", result["why"])
        self.assertIn("The first, a", result["why"])

    def test_a_server_that_would_never_take_the_job_is_not_waited_for(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.models = ["beta.safetensors"]
        self.busy_with_somebody_elses_job("b")
        made = self.plan()
        self.assertEqual(made["servers"]["each"][1]["waits"], [job["item"] for job in made["jobs"]])  # b is the first that could, so b is the one to wait for
        self.assertEqual(made["servers"]["each"][0]["takes"] + made["servers"]["each"][0]["waits"], [])

    # A server that goes away

    def test_a_server_that_goes_away_in_the_middle_hands_the_jobs_not_had_to_the_next_with_the_same_seeds(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        made = self.plan()
        said: "list[str]" = []

        def say(line: str) -> None:
            said.append(line)
            if "1 of 4 made" in line:
                a.go_dark()  # it is shut down after its first picture

        result = self.run_it(made, say=say)
        self.assertFalse(result["stopped"], result)
        items = [job["item"] for job in made["jobs"]]
        self.assertEqual(result["made_by"], {"a": items[:1], "b": items[1:]})
        self.assertEqual(result["made"], 4)
        self.assertEqual(self.made_on("a"), {items[0]: self.seeds(made)[items[0]]})
        self.assertEqual(self.made_on("b"), {item: self.seeds(made)[item] for item in items[1:]})
        self.assertEqual({entry["server"] for entry in self.state(made)["sent"]}, {"a", "b"})
        self.assertIn("stopped answering", result["passed_over"][0]["why"])
        self.assertTrue(any("goes to b" in line for line in said))

    def test_a_job_that_was_sent_to_the_server_that_went_away_is_given_up_and_sent_again_to_the_next(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        a.delay = 1.0
        made = self.plan()
        items = [job["item"] for job in made["jobs"]]
        self.down_s = 0.5

        def watch() -> None:
            until = time.monotonic() + 20
            while a.taken < 2 and time.monotonic() < until:  # the second job is on a: it goes dark with that job sent and not had
                time.sleep(0.01)
            a.go_dark()

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        result = self.run_it(made)
        thread.join()
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made_by"], {"a": items[:1], "b": items[1:]})
        again = [entry for entry in self.state(made)["sent"] if entry["item"] == items[1]]
        self.assertEqual([entry["server"] for entry in again], ["a", "b"])
        self.assertIn("sent again, with the same seed and workflow, to b", again[0]["out"])
        self.assertNotIn("out", again[1])
        self.assertEqual(self.made_on("b")[items[1]], self.seeds(made)[items[1]])
        self.assertLessEqual(len(self.state(made)["sent"]), made["at_most"])

    def test_with_no_other_server_that_can_take_it_a_server_that_goes_away_stops_the_run_and_keeps_the_job(self) -> None:
        a = self.add_server("a")
        b = self.add_server("b")
        b.models = ["beta.safetensors"]
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4 made" in line:
                a.go_dark()

        result = self.run_it(made, say=say)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["made"], 1)
        self.assertEqual(len(b.history), 0)
        a.come_back()  # it is back: the same command goes on, and what was made is not made again
        again = self.run_it(made)
        self.assertFalse(again["stopped"], again)
        self.assertEqual(a.made(made["jobs"][0]["item"]), 1)

    def test_the_servers_that_a_run_started_are_stopped_each_by_its_own_rules(self) -> None:
        self.add_server("a", dark=True)
        self.add_server("b", dark=True)
        self.fakes["a"].models = ["beta.safetensors"]  # started, found to lack the models, and left
        made = self.plan()
        result = self.run_it(made, keep_server=False)
        self.assertEqual(sorted(self.began), ["a", "b"])
        self.assertEqual(sorted(self.ended), ["a", "b"])
        self.assertEqual({name: each["stopped"] for name, each in result["server"]["servers"].items()}, {"a": True, "b": True})

    def test_a_server_that_was_started_is_not_stopped_while_a_picture_of_its_pass_is_not_had(self) -> None:
        self.add_server("a", dark=True)
        with mock.patch.object(generate, "_not_had", return_value=[{"item": "red-potion-1"}]):
            ended = generate._end_server(self.home, {"servers": {"a": {"started": True, "pid": None, "by": "t"}}}, False, self.said.append, "t")
        self.assertFalse(ended["stopped"])
        self.assertIn("a picture that was drawn could not be fetched yet", ended["servers"]["a"]["why"])
        self.assertEqual(self.ended, [])

    def test_a_server_that_somebody_else_started_is_never_stopped(self) -> None:
        self.add_server("a")
        ended = generate._end_server(self.home, {"servers": {"a": {"started": False}}}, False, self.said.append, "t")
        self.assertEqual((ended["started_by_this_run"], ended["stopped"]), (False, False))
        self.assertEqual(self.ended, [])

    # The plan and the status

    def test_the_plan_says_which_server_would_take_the_jobs_and_why_the_others_would_not(self) -> None:
        self.add_server("a")
        self.add_server("b", dark=True, startable=False)
        self.add_server("c")
        self.busy_with_somebody_elses_job("a")
        made = self.plan()
        servers_said = made["servers"]
        items = [job["item"] for job in made["jobs"]]
        self.assertEqual(servers_said["order"], ["a", "b", "c"])
        by_name = {one["name"]: one for one in servers_said["each"]}
        self.assertEqual((by_name["a"]["takes"], by_name["b"]["takes"], by_name["c"]["takes"]), ([], [], items))
        self.assertIn("1 job of other programs", by_name["a"]["why_not"][0]["why"])
        self.assertEqual(by_name["a"]["why_not"][0]["kind"], "busy")
        self.assertIn("cannot be started", by_name["b"]["why_not"][0]["why"])
        self.assertEqual(by_name["b"]["state"], "not running, cannot be started")
        self.assertEqual(servers_said["unplaced"], [])
        written = formats.read(self.project / "keepcool" / "generated" / made["id"] / "plan.json", "plan")
        self.assertEqual(written["servers"]["order"], ["a", "b", "c"])

    def test_the_plan_starts_nothing_and_a_yes_does_not_cover_a_server(self) -> None:
        self.add_server("a", dark=True)
        made = self.plan()
        self.assertEqual(self.began, [])
        self.assertEqual(made["servers"]["each"][0]["state"], "not running, can be started")
        self.assertEqual(made["servers"]["each"][0]["takes"], [job["item"] for job in made["jobs"]])
        again = self.plan()
        self.assertEqual(again["digest"], made["digest"])  # the servers are not part of what a person says yes to

    def test_a_plan_of_a_config_that_names_one_server_says_nothing_of_servers(self) -> None:
        server.configure(self.home, address=self.fake.address)
        made = self.plan()
        self.assertNotIn("servers", made)

    def test_the_status_shows_every_server_in_order_with_whether_it_answers_how_busy_and_what_is_in_its_queue(self) -> None:
        a = self.add_server("a")
        a.vram_total = 12 * GIB
        self.add_server("b", dark=True)
        self.add_server("c", dark=True, startable=False)
        self.busy_with_somebody_elses_job("a")
        a.enqueue(test_generate.WORKFLOW, client_id="keepcool-other-session", extra={"keepcool": {"round": "r", "project": "p", "item": "i"}})
        found = servers.status(self.home)
        self.assertTrue(found["configured"])
        a_said, b_said, c_said = found["servers"]
        self.assertEqual([one["name"] for one in found["servers"]], ["a", "b", "c"])
        self.assertEqual((a_said["answers"], a_said["busy"], a_said["vram_total_mb"]), (True, True, 12 * 1024))
        self.assertEqual((a_said["queue"]["others"], a_said["queue"]["keepcool"]), (1, 1))
        self.assertIn("1 job of other programs", a_said["busy_because"])
        self.assertEqual((b_said["answers"], b_said["state"], b_said["can_start"], b_said["busy"]), (False, "not running, can be started", True, False))
        self.assertEqual((c_said["answers"], c_said["state"], c_said["can_start"]), (False, "not running, cannot be started", False))
        self.assertEqual(servers.status(self.home, "b")["servers"][0]["name"], "b")
        with self.assertRaises(ServerError):
            servers.status(self.home, "nobody")

    def test_the_status_command_prints_the_same(self) -> None:
        self.add_server("a")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(servers.main(["status", "--home", str(self.home)]), 0)
        self.assertEqual(json.loads(out.getvalue())["servers"][0]["name"], "a")

    def test_a_card_over_its_limits_is_said_in_the_status(self) -> None:
        a = self.add_server("a")
        self.loads[a.address] = BUSY_CARD
        said = servers.status(self.home)["servers"][0]
        self.assertTrue(said["busy"])
        self.assertIn("95%", said["busy_because"])
        self.assertEqual(said["load"]["gpu_percent"], 95.0)

    def test_a_server_that_has_the_job_of_a_run_that_went_away_is_looked_for_again_where_it_was_sent(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        made = self.plan()
        a.explode = {made["jobs"][0]["item"]: ["error"]}
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(len(result["failed"]), 1)  # a job that failed on the server is a failed picture, and is not given to another server
        self.assertEqual(self.state(made)["passes"][0]["items"][0]["server"], "a")

    def test_a_job_that_was_sent_before_the_list_went_to_the_first_server_and_one_sent_to_a_server_that_is_gone_is_not_guessed(self) -> None:
        self.add_server("a")
        self.add_server("b", before=True)  # the server that the config named before the list: a is first in the order, and was added later
        painter = generate._Painter.__new__(generate._Painter)
        painter.pool = servers.Pool(self.home, self.project, "potions", None, self.said.append)
        painter.client = painter.current = None
        painter.state = {"passes": [], "sent": [{"pass": 1, "item": "x", "job": "j"}, {"pass": 1, "item": "y", "job": "k", "server": "a"}]}
        painter.use({"item": "x", "job": "j"})  # no server named: it was sent before the list, to the server of before, and not to whoever is first
        self.assertEqual(painter.current, "b")
        painter.use({"item": "x", "job": "j", "server": "a"})
        self.assertEqual((painter.current, painter.client.address), ("a", self.fakes["a"].address))
        painter.use({"item": "y", "job": "k"})  # the item does not name its server, and the list of what was sent does: a stop came between the two
        self.assertEqual(painter.current, "a")
        painter.use({"item": "y"})  # no job: nothing to look for, the server stays as it was
        self.assertEqual(painter.current, "a")
        with self.assertRaises(generate._Stopped) as caught:
            painter.use({"item": "x", "job": "j", "server": "gone"})
        self.assertIn('"gone", which is not in the list of servers now', str(caught.exception))

    def test_a_job_with_no_server_is_not_given_to_anybody_when_the_list_does_not_say_which_was_the_one_of_before(self) -> None:
        self.add_server("a")
        painter = generate._Painter.__new__(generate._Painter)
        painter.pool = servers.Pool(self.home, self.project, "potions", None, self.said.append)
        painter.client = painter.current = None
        painter.state = {"passes": [], "sent": [{"pass": 1, "item": "x", "job": "j"}]}
        with self.assertRaises(generate._Stopped):
            painter.use({"item": "x", "job": "j"})

    def stopped_while_sending(self, made: dict) -> dict:
        """A run stopped while the job of red-potion-2 was being sent, before a byte of it left: the entry of that job in the list of what was sent."""
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2" and not held:
                held.append(options)
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        return entry

    def test_a_job_that_a_stopped_run_was_sending_to_a_server_that_is_off_at_the_next_run_goes_to_another(self) -> None:
        a = self.add_server("a")
        self.add_server("b")
        made = self.plan()
        entry = self.stopped_while_sending(made)
        self.assertEqual((entry["server"], entry.get("cut")), ("a", True))
        a.go_dark()  # off, and gone for this run: it cannot say whether the job got there, nor give it
        a.answering = False  # type: ignore[attr-defined]
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.began, [])  # passed over as a server that stops answering during a run is, and not started to be asked
        self.assertEqual(sorted(self.made_on("b")), ["blue-potion-1", "blue-potion-2", "red-potion-2"])
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2" and entry.get("server") == "a"]
        self.assertNotIn("cut", entry)
        self.assertIn("did not answer at the next run", entry["out"])
        self.assertEqual(later["spent"], 5)  # the job that was being sent to a counts, as one sent to a server that went away does

    def test_a_recent_server_of_a_list_is_known_by_its_version_when_the_first_job_of_a_plan_was_cut(self) -> None:
        self.add_server("a")
        made = self.plan()
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-1" and not held:
                held.append(options)
                raise KeyboardInterrupt  # the first job of the plan: no sending was answered yet, so no run has shown that the server keeps the numbers
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertTrue(first["stopped"], first)
        searched, search = [], generate._Painter.under_another_number
        with mock.patch.object(generate._Painter, "under_another_number", lambda *args, **options: searched.append(1) or search(*args, **options)):
            later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(searched, [])
        self.assertFalse(any("older ComfyUI" in line or "drawn a second time" in line for line in self.said), self.said)

    def test_a_server_that_keeps_the_numbers_says_nothing_of_another_that_gives_its_own_ids(self) -> None:
        b = self.add_server("b")
        a = self.add_server("a")
        a.own_ids, a.comfyui_version = True, "0.3.10"  # an older ComfyUI
        made = self.plan()
        b.refuse = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation", "details": "", "extra_info": {}}, "node_errors": {}}
        real, held = Comfy.submit, []

        def say(line: str) -> None:
            self.said.append(line)
            if line.startswith("red-potion-1 failed"):  # it is tried again by the next run, on b, before the item that was cut
                b.refuse = None
                self.busy_with_somebody_elses_job("b")  # so that red-potion-2 goes to a

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2" and not held:
                held.append((client, args, options))
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made, say=say)
        self.assertEqual((first["stopped"], first["made"]), (True, 0))
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertEqual((entry["server"], entry.get("cut")), ("a", True))
        b.gate.set()  # the job of somebody else ends: b is free again
        client, args, options = held[0]
        real(client, *args, **options)  # type: ignore[arg-type]  # the job gets to a after the look, under an id of a's own, and ends there
        deadline = time.monotonic() + 30
        while (a.made("red-potion-2") < 1 or b.heap or b.running) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(a.made("red-potion-2"), 1)
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual((a.made("red-potion-2"), b.made("red-potion-2")), (1, 0))  # followed on a, and not drawn again on b
        self.assertEqual(self.state(made)["honours"], {"b": "0.4.2"})

    def test_a_job_that_a_stopped_run_was_sending_to_the_only_server_that_can_take_it_waits_for_that_server(self) -> None:
        a = self.add_server("a")
        made = self.plan()
        self.stopped_while_sending(made)
        a.go_dark()
        a.answering = False  # type: ignore[attr-defined]
        stopped = self.run_it(made)
        self.assertTrue(stopped["stopped"], stopped)
        self.assertIn("the server a does not answer", stopped["why"])
        self.assertIn("servers start a", stopped["why"])
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertTrue(entry.get("cut"))  # looked for again by the next run
        a.come_back()
        a.answering = True  # type: ignore[attr-defined]
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(a.made("red-potion-2"), 1)

    def test_a_stop_after_the_item_has_its_number_and_before_the_list_has_it_keeps_the_server_of_the_job(self) -> None:
        self.add_server("a")
        self.add_server("b")
        made = self.plan()
        real = generate._Painter.reserve

        class Armed(list):
            armed = True

            def append(self, entry: dict) -> None:
                if Armed.armed and entry.get("item") == "red-potion-2":
                    Armed.armed = False
                    raise KeyboardInterrupt  # the item has the number of its job, and the list does not yet
                super().append(entry)

        def reserve(painter: generate._Painter, each: dict) -> "str | None":
            if each["item"] == "red-potion-2":
                painter.state["sent"] = Armed(generate._sent(painter.state))
            return real(painter, each)

        with mock.patch.object(generate._Painter, "reserve", reserve):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertEqual((entry.get("server"), entry.get("cut")), ("a", True))
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fakes["a"].made("red-potion-2"), 1)

    def test_a_job_that_a_killed_run_wrote_only_in_the_list_is_followed_on_the_server_that_the_list_names(self) -> None:
        self.add_server("a")
        self.add_server("b")
        made = self.plan()
        real_reserve, real_submit = generate._Painter.reserve, Comfy.submit

        def reserve(painter: generate._Painter, each: dict) -> "str | None":
            if each["item"] != "red-potion-2":
                return real_reserve(painter, each)
            number = str(uuid.uuid4())  # as a run of before wrote it: in the list first, and the item was to have it a moment later
            generate._sent(painter.state).append({"pass": painter.one["number"], "item": each["item"], "job": number, "server": painter.current})
            painter.save()
            return number

        def submit(client: Comfy, *args: object, **options: object) -> str:
            answered = real_submit(client, *args, **options)  # type: ignore[arg-type]
            if options["item"] == "red-potion-2":
                raise KeyboardInterrupt  # and the run is killed outright: nothing is taken out, nothing more is written
            return answered

        with mock.patch.object(generate._Painter, "reserve", reserve), mock.patch.object(Comfy, "submit", submit), mock.patch.object(generate._Painter, "cancel", lambda painter: (0, 0)):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        self.assertNotIn("job", self.state(made)["passes"][0]["items"][1])
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fakes["a"].made("red-potion-2"), 1)  # followed where it was sent, and not sent again
        self.assertEqual(later["spent"], 4)

    def test_an_item_of_a_run_of_before_that_does_not_name_the_server_of_its_job_is_looked_for_where_the_list_says(self) -> None:
        self.add_server("a")
        self.add_server("b")
        made = self.plan()
        real = generate._Painter.reserve

        def reserve(painter: generate._Painter, each: dict) -> "str | None":
            number = real(painter, each)
            if each["item"] == "red-potion-2":
                for name in ("server", "version"):  # as a run of before left it, which wrote the server in the item a moment after the job
                    each.pop(name, None)
                raise KeyboardInterrupt
            return number

        with mock.patch.object(generate._Painter, "reserve", reserve):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertEqual((entry["server"], entry.get("cut")), ("a", True))  # the stop looked for it on a, the server it was sent to, which never had it
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fakes["a"].made("red-potion-2"), 1)

    def test_the_server_that_a_run_of_before_the_list_started_is_stopped_by_the_run_that_goes_on_after_it(self) -> None:
        self.add_server("a")
        self.add_server("b", before=True)
        ended = generate._end_server(self.home, {"server": {"started": True, "pid": None, "by": "t"}}, False, self.said.append, "t")
        self.assertEqual((ended["started_by_this_run"], ended["stopped"]), (True, True), ended)
        self.assertEqual(self.ended, ["b"])

    def test_a_pass_that_is_resumed_again_keeps_the_servers_that_an_earlier_run_of_it_started(self) -> None:
        self.add_server("a")
        b = self.add_server("b")
        painter = generate._Painter.__new__(generate._Painter)
        painter.pool = servers.Pool(self.home, self.project, "potions", None, self.said.append)
        painter.one = {"servers": {"a": {"started": True, "pid": 1, "by": "earlier"}}}
        painter.client, painter.current, painter.version, painter.versions = None, None, None, {}
        painter.save = lambda: None  # type: ignore[method-assign]
        painter.pool.started["b"] = {"started": True, "pid": 2, "by": "now"}
        member = painter.pool.find("b")
        painter.take(servers.Chosen(member, Comfy(b.address), painter.pool.started["b"]))
        self.assertEqual(sorted(painter.one["servers"]), ["a", "b"])
        self.assertEqual(painter.one["servers"]["a"]["by"], "earlier")

    def test_what_comfyui_holds_for_its_loaded_models_is_free_for_it_so_its_own_jobs_do_not_make_a_card_busy(self) -> None:
        a = self.add_server("a")
        a.vram_total, a.other_use, a.loaded = 24 * GIB, GIB // 2, 22 * GIB  # 1.5 GiB are free by its own count: the models it keeps loaded are not
        self.assertEqual(round(Comfy(a.address).version().vram_free / 2**20), 1536)
        total, free = server.free_for_comfyui_mb(Comfy(a.address))
        self.assertEqual((round(total), round(free)), (24 * 1024, round(23.5 * 1024)))
        held, has_jobs, _ = server._comfyui_share(self.home, server.Settings(address=a.address))
        self.assertEqual(round(held), 22 * 1024)  # the local card: nvidia-smi says what is used, and what ComfyUI holds is not counted against it
        card = server.Load(True, None, 5.0, 24 * 1024.0, 23.5 * 1024, held, has_jobs, [])
        self.assertIsNone(card.busy_because(server.Settings(address=a.address)))
        self.assertIsNone(servers.status(self.home)["servers"][0]["busy_because"])

    def test_a_models_check_that_fails_on_the_network_is_not_a_server_that_lacks_the_models(self) -> None:
        self.add_server("a")
        now = [0.0]
        pool = ORIGINAL_POOL(self.home, self.project, "potions", None, self.said.append, probe_every_s=0.0, clock=lambda: now[0])
        original = servers._models_problem
        answers = [comfy.Unreachable("Nobody answers at the address.")]
        with mock.patch.object(servers, "_models_problem", side_effect=lambda *args: fail_once(answers, original, args)):
            with self.assertRaises(servers.NoServer) as caught:
                pool.choose(servers.UNKNOWN)
            self.assertFalse(caught.exception.permanent)
            self.assertIn("tried again later", str(caught.exception))
            now[0] += servers.PROBE_EVERY_S + 1
            self.assertEqual(pool.choose(servers.UNKNOWN).member.name, "a")  # the failure was not an answer: after a while the server is asked again

    def test_a_run_whose_models_check_failed_on_the_network_stops_and_goes_on_later_and_fails_no_picture(self) -> None:
        self.add_server("a")
        made = self.plan()
        original = servers._models_problem
        answers = [comfy.Unreachable("Nobody answers at the address.")]
        with mock.patch.object(servers, "_models_problem", side_effect=lambda *args: fail_once(answers, original, args)):
            result = self.run_it(made)
        self.assertTrue(result["stopped"])
        self.assertEqual((result["made"], result["failed"]), (0, []))
        again = self.run_it(made)
        self.assertFalse(again["stopped"], again)

    def test_a_models_check_that_fails_on_the_network_when_the_server_is_started_is_tried_again_later_and_not_for_ever(self) -> None:
        self.add_server("a", dark=True)
        times = [0.0]
        pool = ORIGINAL_POOL(self.home, self.project, "potions", None, self.said.append, probe_every_s=0.0, retry_down_s=5.0, clock=lambda: times[0])
        original = servers._models_problem
        answers = [comfy.Unreachable("it timed out")]
        with mock.patch.object(servers, "_models_problem", side_effect=lambda *args: fail_once(answers, original, args)):
            with self.assertRaises(servers.NoServer) as caught:
                pool.choose(servers.UNKNOWN)
            self.assertFalse(caught.exception.permanent)
            times[0] = 6.0
            self.assertEqual(pool.choose(servers.UNKNOWN).member.name, "a")

    def test_a_server_that_was_given_up_is_tried_again_after_a_while(self) -> None:
        self.add_server("a")
        times = [0.0]
        pool = ORIGINAL_POOL(self.home, self.project, "potions", None, self.said.append, probe_every_s=0.0, retry_down_s=5.0, clock=lambda: times[0])
        pool.mark_down("a", "it stopped answering")
        self.assertEqual([one.state for one in pool.verdicts(servers.UNKNOWN)], ["down"])
        times[0] = 5.5
        self.assertEqual([one.state for one in pool.verdicts(servers.UNKNOWN)], ["takes"])

    def test_the_plan_says_that_a_server_that_could_not_be_asked_is_down_for_now_and_not_never(self) -> None:
        self.add_server("a")
        self.add_server("b")
        original = servers._models_of
        with mock.patch.object(servers, "_models_of", side_effect=lambda home, root, recipe, found: (_ for _ in ()).throw(comfy.Unreachable("it timed out")) if found.member.name == "a" else original(home, root, recipe, found)):
            made = self.plan()
        by_name = {one["name"]: one for one in made["servers"]["each"]}
        self.assertEqual(by_name["a"]["why_not"][0]["kind"], "down")
        self.assertIn("tried again later", by_name["a"]["why_not"][0]["why"])
        self.assertEqual(by_name["b"]["takes"], [job["item"] for job in made["jobs"]])

    def test_a_correction_outside_a_round_uses_the_first_server_that_can_take_it(self) -> None:
        self.add_server("a")
        b = self.add_server("b", dark=True)
        self.busy_with_somebody_elses_job("a")
        client, started, name = servers.ensure_first(self.home, self.said.append)
        self.assertEqual((name, started, client.address, self.began), ("b", "b", b.address, ["b"]))

    def test_the_servers_after_the_one_that_takes_the_job_are_not_asked(self) -> None:
        self.add_server("a")
        self.add_server("b")
        made = self.plan()  # the plan looks at every server: that is what it is for
        asked: "list[str]" = []
        original = servers.probe
        with mock.patch.object(servers, "probe", side_effect=lambda home, one: asked.append(one.name) or original(home, one)):
            self.run_it(made)
        self.assertEqual(set(asked), {"a"})

    def test_a_config_of_before_with_one_server_runs_as_it_always_did(self) -> None:
        server.configure(self.home, address=self.fake.address)
        self.assertFalse(servers.configured(self.home))
        made, result = self.drawn()
        self.assertNotIn("made_by", result)
        self.assertNotIn("servers", self.state(made)["passes"][0])
        self.assertTrue(all("server" not in each for each in self.state(made)["passes"][0]["items"]))


class OtherMachine(test_remote.Case):
    """A server of the list on another machine: ssh and the tunnel are the fakes of test_remote.py, and the KeepCool over there is the real kc.py."""

    def setUp(self) -> None:
        super().setUp()
        self.near = test_generate.Fake()
        self.addCleanup(self.near.stop)
        self.addCleanup(self.near.gate.set)
        self.far_limits = {"wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 0}  # the card of the machine that runs these tests is not what is tested
        self.write_list()
        loads = mock.patch("keepcool.servers.server.load", return_value=server.Load(False, "no card is looked at in these tests"))
        loads.start()
        self.addCleanup(loads.stop)

    def write_list(self) -> None:
        there = {"host": "gpu-box", "python": sys.executable, "kc": str(test_remote.DOOR), "port": self.port, "local_port": self.local, "ssh": str(self.wrapper), "system": "posix"}
        formats.write(self.home / "config.json", "machine", {"servers": [{"name": "near", "url": self.near.address}, {"name": "far", "remote": there, "load": self.far_limits}]})

    def project(self) -> Path:
        project = self.root / "game"
        (project / "keepcool").mkdir(parents=True)
        for folder, name, document, kind in (
            ("styles", "flat", {"prompt": "flat colours", "negative": "photo"}, "style"),
            ("workflows", "fake", test_generate.WORKFLOW, None),
            ("recipes", "potions", {"family": "potions", "style": "flat", "workflow": "fake", "subjects": [{"name": "red potion", "prompt": "a red potion"}], "seeds": [1, 2], "parameters": {"width": 512, "height": 512, "steps": 5, "checkpoint": "alpha.safetensors"}}, "recipe"),
        ):
            path = project / "keepcool" / folder / f"{name}.json"
            if kind:
                formats.write(path, kind, document)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(document), encoding="utf-8")
        return project

    def test_the_status_asks_the_other_machine_through_ssh_and_says_what_it_can_do(self) -> None:
        found = servers.status(self.home)["servers"]
        near, far = found
        self.assertEqual((near["answers"], near["kind"]), (True, "local"))
        self.assertEqual((far["kind"], far["reachable"], far["answers"], far["can_start"], far["busy"]), ("remote", True, False, True, False), far)
        self.assertEqual(far["address"], f"http://127.0.0.1:{self.local}")
        self.assertEqual(self.tunnels_opened(), 0)  # looking opens no tunnel and starts nothing over there

    def test_a_machine_that_does_not_answer_is_down_and_says_why_and_its_job_goes_to_the_next(self) -> None:
        self.state({"mode": "password"})
        far = servers.status(self.home, "far")["servers"][0]
        self.assertEqual((far["reachable"], far["state"]), (False, "does not answer"))
        self.assertIn("Permission denied", far["problem"])
        project = self.project()
        made = generate.plan(project, "potions", home=self.home)
        by_name = {one["name"]: one for one in made["servers"]["each"]}
        self.assertEqual(by_name["near"]["takes"], [job["item"] for job in made["jobs"]])
        self.assertIn("does not answer", by_name["far"]["why_not"][0]["why"])

    def test_a_busy_near_server_passes_the_job_to_the_one_over_there_which_is_started_there_and_stopped_at_the_end(self) -> None:
        self.near.enqueue({"1": {"class_type": "Hold", "inputs": {}}}, client_id="somebody-else")
        project = self.project()
        made = generate.plan(project, "potions", home=self.home)
        self.assertEqual([one["name"] for one in made["servers"]["each"] if one["takes"]], ["far"])
        said: "list[str]" = []
        original = servers.Pool
        with mock.patch("keepcool.generate.servers.Pool", side_effect=lambda *args, **options: original(*args, **{"start_wait_s": 60, **options})):
            result = generate.run(project, made["id"], made["images"], home=self.home, say=said.append, keep_server=False)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(list(result["made_by"]), ["far"])
        self.assertEqual((result["server"]["servers"]["far"]["started_by_this_run"], result["server"]["servers"]["far"]["stopped"]), (True, True), result["server"])
        self.assertEqual(self.tunnels_opened(), 1)
        self.assertIsNone(remote._read_record(self.home, "tunnel-far.json"))  # closed again
        self.assertFalse((self.home / "tunnel.json").exists())  # it never used the file of the one server of before
        self.assertFalse(test_remote.answers(self.local))
        self.assertFalse(test_remote.answers(self.port))
        self.assertTrue(any(call[-1].endswith("comfy stop") for call in self.calls() if "-N" not in call))
        self.assertEqual(len(self.near.history), 0)

    def test_a_tunnel_of_the_list_has_its_own_record_and_ports_cannot_be_shared(self) -> None:
        servers.start_one(self.home, "far", wait_s=60)
        record = remote._read_record(self.home, "tunnel-far.json")
        self.assertEqual(record["local_port"], self.local)
        self.assertEqual(remote._read_record(self.home), None)
        self.addCleanup(lambda: servers.stop_one(self.home, "far"))
        with self.assertRaises(formats.FormatError):
            servers.add(self.home, "other", host="h", python="/p", kc="/k", local_port=self.local, system="posix")
        done = servers.stop_one(self.home, "far")
        self.assertTrue(done["tunnel"]["closed"])
        self.assertTrue(done["server"]["stopped"])

    def test_where_nvidia_smi_is_not_there_the_free_video_memory_of_comfyui_through_the_tunnel_is_compared_with_the_limit(self) -> None:
        self.far_limits = {"wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 999999}  # more than any card has free
        self.write_list()
        servers.start_one(self.home, "far", wait_s=60)
        self.addCleanup(lambda: servers.stop_one(self.home, "far"))
        there = {"running": True, "queue": {"running": 0, "pending": 0, "keepcool": 0, "others": 0}, "load": {"known": False, "why_unknown": "nvidia-smi is not there"}}
        with mock.patch.object(remote, "_kc", return_value=there):
            found = servers.probe(self.home, servers.members(self.home)[1])
        self.assertIn("MiB of video memory are free for ComfyUI, and it needs 999999", found.busy)
        self.assertEqual(round(found.vram_total_mb), 24576)  # what ComfyUI says of its own card
        self.far_limits = {"wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 1}
        self.write_list()
        with mock.patch.object(remote, "_kc", return_value=there):
            self.assertIsNone(servers.probe(self.home, servers.members(self.home)[1]).busy)

    def test_the_card_over_there_is_asked_of_keepcool_over_there_and_judged_by_the_limits_of_this_server(self) -> None:
        card = server.Load(True, None, 95.0, 24000.0, 12000.0, 0.0, False, []).as_dict()
        with mock.patch.object(remote, "_kc", return_value={"running": False, "queue": None, "load": card}):
            idle = servers.probe(self.home, servers.members(self.home)[1])
            self.assertIsNone(idle.busy)  # the limits of this server are off
            self.assertEqual(idle.vram_total_mb, 24000.0)
            formats.write(self.home / "config.json", "machine", {"servers": [{"name": "near", "url": self.near.address}, {"name": "far", **{"remote": servers.members(self.home)[1].remote.__dict__ and {"host": "gpu-box", "python": sys.executable, "kc": str(test_remote.DOOR), "port": self.port, "local_port": self.local, "ssh": str(self.wrapper), "system": "posix"}}, "load": {"wait_above_gpu_percent": 60}}]})
            strict = servers.probe(self.home, servers.members(self.home)[1])
            self.assertIn("95%", strict.busy)
        with mock.patch.object(remote, "_kc", return_value={"running": True, "queue": {"running": 1, "pending": 0, "keepcool": 0, "others": 1}, "load": {"known": False, "why_unknown": "no nvidia-smi there"}}):
            queued = servers.probe(self.home, servers.members(self.home)[1])
            self.assertIn("1 job of other programs", queued.busy)

    def test_a_server_without_nvidia_smi_is_not_busy_for_the_memory_that_comfyui_keeps_for_its_own_models(self) -> None:
        self.far_limits = {"wait_above_gpu_percent": 0, "wait_below_free_vram_mb": 2048}
        self.write_list()
        fake = test_generate.Fake()
        self.addCleanup(fake.stop)
        fake.vram_total, fake.other_use, fake.loaded = 24 * GIB, GIB // 2, 22 * GIB  # after its own first job: 1.5 GiB free by its own count
        real = server.free_for_comfyui_mb
        there = {"running": True, "queue": {"running": 0, "pending": 0, "keepcool": 0, "others": 0}, "load": {"known": False, "why_unknown": "nvidia-smi is not there"}}
        with mock.patch.object(remote, "_kc", return_value=there), mock.patch.object(remote, "_ours", return_value={"pid": 1}), mock.patch.object(server, "free_for_comfyui_mb", side_effect=lambda client: real(Comfy(fake.address))):
            found = servers.probe(self.home, servers.members(self.home)[1])
            self.assertIsNone(found.busy)
            self.assertEqual((round(found.vram_total_mb), round(found.vram_free_mb)), (24 * 1024, round(23.5 * 1024)))
            fake.other_use = 23 * GIB  # another program uses the card: 0.5 GiB are free for ComfyUI
            fake.loaded = GIB // 2
            self.assertIn("only 1024 MiB of video memory are free for ComfyUI", servers.probe(self.home, servers.members(self.home)[1]).busy)

    def test_a_tunnel_that_is_lost_while_its_server_goes_on_is_opened_again_and_no_job_is_given_up(self) -> None:
        self.near.enqueue({"1": {"class_type": "Hold", "inputs": {}}}, client_id="somebody-else")
        project = self.project()
        made = generate.plan(project, "potions", home=self.home)
        said: "list[str]" = []

        def say(line: str) -> None:
            said.append(line)
            if "1 of 2 made" in line:  # only the tunnel goes: the server over there goes on
                server._kill_tree(remote._read_record(self.home, "tunnel-far.json")["pid"])
                test_remote.until(lambda: not test_remote.answers(self.local), 10, "the tunnel to end")

        original = servers.Pool
        with mock.patch("keepcool.generate.servers.Pool", side_effect=lambda *args, **options: original(*args, **{"start_wait_s": 60, **options})):
            result = generate.run(project, made["id"], made["images"], home=self.home, say=say, keep_server=False)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["made"], 2)
        self.assertEqual(list(result["made_by"]), ["far"])
        self.assertEqual([one["server"] for one in result["passed_over"]], ["near"])  # the busy one only: far was not given up
        self.assertEqual(self.tunnels_opened(), 2)
        self.assertTrue(any("is open again" in line for line in said), said)
        state = formats.read(project / "keepcool" / "generated" / made["id"] / "state.json", "run")
        self.assertTrue(all("out" not in entry for entry in state["sent"]), state["sent"])

    def test_a_tunnel_is_not_opened_again_when_the_other_machine_says_that_comfyui_does_not_run_there(self) -> None:
        painter = generate._Painter.__new__(generate._Painter)
        painter.pool = servers.Pool(self.home, None, None, None, lambda text: None)
        painter.current, painter.home, painter.reopened, painter.say = "far", self.home, {}, lambda text: None
        with mock.patch.object(remote, "_kc", return_value={"running": False}), mock.patch.object(remote, "_open_tunnel") as opened:
            self.assertFalse(painter.reopen_tunnel({"item": "x", "job": "j"}))
        opened.assert_not_called()
        painter.reopened = {"far": generate.MOST_REOPENS}
        with mock.patch.object(remote, "_kc", return_value={"running": False}):
            self.assertFalse(painter.reopen_tunnel({"item": "x", "job": "j"}))  # the other machine says that it is gone: it is gone, whatever was reopened before


class Bounded(unittest.TestCase):
    """What one choice does when servers fail, with a clock of the test: it ends, and it asks nothing twice."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / ".keepcool"
        formats.write(self.home / "config.json", "machine", {"servers": [
            {"name": "a", "url": "http://127.0.0.1:8301", "start_command": ["python", "main.py"]},
            {"name": "b", "url": "http://127.0.0.1:8302", "start_command": ["python", "main.py"]},
        ]})
        self.now = [0.0]
        self.starts: "list[str]" = []

    def pool(self) -> servers.Pool:
        return ORIGINAL_POOL(self.home, None, None, None, lambda text: None, clock=lambda: self.now[0], sleep=lambda seconds: None)

    def test_servers_that_fail_to_start_after_a_long_wait_are_each_tried_once_and_the_choice_ends(self) -> None:
        def fail_slowly(home: object = None, *, wait_s: float = 0, poll_s: float = 1, config: "server.Settings | None" = None) -> dict:
            self.starts.append(config.address[-4:])
            self.now[0] += wait_s  # ComfyUI never answers within the wait: longer than the time after which a server that failed is tried again
            if len(self.starts) > 6:
                raise AssertionError("the choice goes round the servers again and again")
            raise ServerError(f"ComfyUI does not answer at {config.address} after {wait_s:g} seconds")

        with mock.patch.object(servers, "probe", lambda home, one: servers.Probe(one, running=False, can_start=True)), mock.patch.object(server, "start", fail_slowly):
            with self.assertRaises(servers.NoServer) as caught:
                self.pool().choose(servers.UNKNOWN)
        self.assertEqual(self.starts, ["8301", "8302"])
        self.assertEqual(set(caught.exception.reasons), {"a", "b"})
        self.assertGreater(self.now[0], servers.PROBE_EVERY_S)  # the waits were longer than the time for a second try, which is what made the old choice go round

    def test_a_models_check_that_timed_out_is_remembered_so_the_next_job_does_not_wait_for_it_again(self) -> None:
        asked: "list[str]" = []

        def lost(*arguments: object) -> str:
            asked.append("asked")
            self.now[0] += 30  # the request timed out
            raise comfy.Unreachable("Nobody answers")

        pool = ORIGINAL_POOL(self.home, Path("."), "potions", None, lambda text: None, clock=lambda: self.now[0], sleep=lambda seconds: None, probe_every_s=0.0)
        with mock.patch.object(servers, "probe", lambda home, one: servers.Probe(one, running=True)), mock.patch.object(servers, "_models_problem", side_effect=lost):
            for _ in range(2):
                with self.assertRaises(servers.NoServer):
                    pool.choose(servers.UNKNOWN)
                self.now[0] -= 59  # the second job comes at once, within the time after which a server that failed is tried again
            self.assertEqual(len(asked), 2)  # one for each server, once: not again for the second job
        self.assertEqual(set(pool.down), {"a", "b"})


class AServerThatWasTakenOut(unittest.TestCase):
    """The server that the config named before the list, taken out of it while its jobs are still open, and put back."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / ".keepcool"
        formats.write(self.home / "config.json", "machine", {"comfyui": {"url": "http://127.0.0.1:8188"}})
        servers.add(self.home, "big", address="http://127.0.0.1:8200")
        servers.remove(self.home, "comfyui")

    def before(self) -> "str | None":
        return ORIGINAL_POOL(self.home, None, None, None, lambda text: None).before_name()

    def test_it_is_put_back_as_the_server_of_before_when_it_is_asked_to_be(self) -> None:
        self.assertIsNone(self.before())
        result = servers.add(self.home, "comfyui", address="http://127.0.0.1:8188", before=True)
        self.assertEqual(self.before(), "comfyui")
        self.assertIn("looked for there", result["notes"][0])

    def test_it_is_marked_by_itself_when_keepcool_remembers_a_server_of_that_name_and_none_is_marked(self) -> None:
        (self.home / "server-comfyui.json").write_text("{}", encoding="utf-8")
        servers.add(self.home, "comfyui", address="http://127.0.0.1:8188")
        self.assertEqual(self.before(), "comfyui")

    def test_a_server_of_another_name_or_with_no_record_is_not_marked_unless_asked_and_only_one_can_be(self) -> None:
        servers.add(self.home, "comfyui", address="http://127.0.0.1:8188")
        self.assertIsNone(self.before())
        servers.add(self.home, "other", address="http://127.0.0.1:8201", before=True)
        self.assertEqual(self.before(), "other")
        with self.assertRaises(ServerError):
            servers.add(self.home, "third", address="http://127.0.0.1:8202", before=True)
        (self.home / "server-fourth.json").write_text("{}", encoding="utf-8")
        servers.add(self.home, "fourth", address="http://127.0.0.1:8203")  # one is marked already: no second one by itself
        self.assertEqual(self.before(), "other")

    def test_the_run_that_cannot_find_it_says_what_to_do_and_never_names_none(self) -> None:
        painter = generate._Painter.__new__(generate._Painter)
        painter.pool = ORIGINAL_POOL(self.home, None, None, None, lambda text: None)
        painter.state = {"passes": [], "sent": [{"pass": 1, "item": "x-1", "job": "j"}]}
        with self.assertRaises(generate._Stopped) as caught:
            painter.use({"item": "x-1", "job": "j"})
        self.assertNotIn("None", str(caught.exception))
        self.assertIn("--before", str(caught.exception))
        servers.add(self.home, "comfyui", address="http://127.0.0.1:8188", before=True)
        painter.pool = ORIGINAL_POOL(self.home, None, None, None, lambda text: None)
        painter.use({"item": "x-1", "job": "j"})
        self.assertEqual(painter.current, "comfyui")


class WhenTheTunnelIsLost(unittest.TestCase):
    """fail_over with a job that was sent to a server on another machine whose ComfyUI goes on there: the job is never given up and sent again."""

    def painter(self, reopened: "dict[str, int] | None" = None) -> "tuple[generate._Painter, list[str]]":
        far = servers.Member("far", 1, "remote", "http://127.0.0.1:8189", None, remote.Remote("gpu-box", "/usr/bin/python3", "/opt/kc.py", 8188, 8189, None, "posix", "far"), 0, 0)
        near = servers.Member("near", 2, "local", "http://127.0.0.1:8188", None, None, 0, 0)
        gave_up: "list[str]" = []

        class Pool:
            members = [far, near]
            down: "list[str]" = []

            def find(self, name: "str | None") -> "servers.Member | None":
                return next((one for one in self.members if one.name == name), None)

            def mark_down(self, name: str, why: str) -> None:
                self.down.append(name)

            def need_for(self, job: dict) -> servers.Need:
                return servers.UNKNOWN

            def choose(self, need: servers.Need) -> servers.Chosen:
                return servers.Chosen(near, object())  # type: ignore[arg-type]

        painter = generate._Painter.__new__(generate._Painter)
        painter.pool, painter.current, painter.reopened, painter.home = Pool(), "far", reopened or {}, None  # type: ignore[assignment]
        painter.say = lambda text: None
        painter.save = lambda: None  # type: ignore[method-assign]
        painter.out = lambda each, how: gave_up.append(each["item"])  # type: ignore[method-assign]
        painter.take = lambda chosen: setattr(painter, "current", chosen.member.name)  # type: ignore[method-assign]
        painter.answers = lambda: True  # type: ignore[method-assign]
        return painter, gave_up

    def test_when_the_tunnel_cannot_be_opened_but_comfyui_runs_there_the_run_stops_and_the_job_is_kept(self) -> None:
        painter, gave_up = self.painter()
        with mock.patch.object(remote, "_kc", return_value={"running": True}), mock.patch.object(remote, "_open_tunnel", side_effect=remote.RemoteError("Another program listens on port 8189")):
            with self.assertRaises(generate._Stopped) as caught:
                painter.fail_over({"item": "hero", "job": "j1"}, {}, Exception("tunnel lost"))
        self.assertEqual(gave_up, [])
        self.assertEqual(painter.current, "far")
        self.assertEqual(painter.pool.down, [])  # type: ignore[attr-defined]
        self.assertIn("hero", str(caught.exception))
        self.assertIn("run the same command again", str(caught.exception).lower())

    def test_after_the_most_reopens_the_other_machine_is_still_asked_and_a_server_that_runs_is_not_given_up(self) -> None:
        painter, gave_up = self.painter({"far": generate.MOST_REOPENS})
        with mock.patch.object(remote, "_kc", return_value={"running": True}) as asked, mock.patch.object(remote, "_open_tunnel") as opened:
            with self.assertRaises(generate._Stopped):
                painter.fail_over({"item": "hero", "job": "j1"}, {}, Exception("tunnel lost"))
        self.assertTrue(asked.called)
        opened.assert_not_called()
        self.assertEqual(gave_up, [])

    def test_when_the_other_machine_says_that_comfyui_does_not_run_the_job_is_given_up_and_sent_again(self) -> None:
        painter, gave_up = self.painter()
        with mock.patch.object(remote, "_kc", return_value={"running": False}):
            self.assertEqual(painter.fail_over({"item": "hero", "job": "j1"}, {}, Exception("gone")), "moved")
        self.assertEqual(gave_up, ["hero"])

    def test_a_job_that_a_stopped_run_was_sending_counts_as_sent_when_the_tunnel_cannot_be_had(self) -> None:
        painter, gave_up = self.painter()
        with mock.patch.object(remote, "_kc", return_value={"running": True}), mock.patch.object(remote, "_open_tunnel", side_effect=remote.RemoteError("port taken")):
            with self.assertRaises(generate._Stopped) as caught:
                painter.fail_over({"item": "hero"}, {}, Exception("tunnel lost"), sent=True)
        self.assertEqual((gave_up, painter.current, painter.pool.down), ([], "far", []))  # type: ignore[attr-defined]
        self.assertIn("may be running or done", str(caught.exception))

    def test_the_next_run_keeps_an_item_whose_cut_job_may_be_over_there_when_the_tunnel_cannot_be_had(self) -> None:
        painter, gave_up = self.painter()
        entry = {"pass": 1, "item": "hero", "job": "j1", "server": "far", "out": "it never got to the server: the run was stopped while it was being sent", "cut": True}
        painter.state, painter.one, painter.jobs = {"passes": [], "sent": [entry]}, {"number": 1}, {"hero": {}}
        painter.use = lambda each: None  # type: ignore[method-assign]
        painter.client = mock.Mock(address="http://127.0.0.1:8189", has=mock.Mock(return_value=None))  # the tunnel is lost: nothing answers through it
        painter.answers = lambda: False  # type: ignore[method-assign]
        with mock.patch.object(remote, "_kc", return_value={"running": True}), mock.patch.object(remote, "_open_tunnel", side_effect=remote.RemoteError("port taken")):
            with self.assertRaises(generate._Stopped) as caught:
                painter.late({"item": "hero", "state": "waiting"})
        self.assertEqual((gave_up, painter.current, painter.pool.down), ([], "far", []))  # type: ignore[attr-defined]
        self.assertTrue(entry["cut"])  # looked for again by the run after
        self.assertIn("may be running or done", str(caught.exception))

    def test_an_item_that_nothing_was_sent_for_goes_to_the_next_server_even_if_the_tunnel_cannot_be_had(self) -> None:
        painter, gave_up = self.painter()
        with mock.patch.object(remote, "_kc", return_value={"running": True}), mock.patch.object(remote, "_open_tunnel", side_effect=remote.RemoteError("port taken")):
            self.assertEqual(painter.fail_over({"item": "hero"}, {}, Exception("tunnel lost")), "moved")
        self.assertEqual((gave_up, painter.current), ([], "near"))


class FreeMemoryWithoutNvidiaSmi(unittest.TestCase):
    """The free video memory that ComfyUI says of itself: vram_free counts what torch reserved and does not use, so it must not be counted again."""

    def stats(self, total: int, other: int, reserved: int, active: int) -> "tuple[float, float]":
        fake = test_generate.Fake()
        self.addCleanup(fake.stop)
        fake.vram_total, fake.other_use, fake.loaded, fake.loaded_idle = total, other, reserved, reserved - active
        found = server.free_for_comfyui_mb(Comfy(fake.address))
        assert found is not None
        return found

    def test_the_part_that_torch_reserved_and_does_not_use_is_counted_once(self) -> None:
        total, free = self.stats(24 * GIB, int(22.5 * GIB), int(1.4 * GIB), int(0.2 * GIB))  # another program holds 22.5 GiB; ComfyUI reserved 1.4 and uses 0.2
        self.assertEqual((round(total), round(free)), (24 * 1024, 1536))

    def test_the_other_cases_of_the_same_rule(self) -> None:
        self.assertEqual(round(self.stats(24 * GIB, int(1.5 * GIB), 20 * GIB, 20 * GIB)[1]), round(22.5 * 1024))  # all that is reserved is in use
        self.assertEqual(round(self.stats(24 * GIB, int(1.5 * GIB), 20 * GIB, 14 * GIB)[1]), round(22.5 * 1024))  # a part is reserved and idle
        self.assertEqual(round(self.stats(24 * GIB, 0, 0, 0)[1]), 24 * 1024)  # nothing is held

    def test_an_older_comfyui_that_says_nothing_of_what_it_holds_is_counted_as_before(self) -> None:
        class Old:
            def _get(self, path: str) -> dict:
                return {"devices": [{"vram_total": 24 * GIB, "vram_free": 2 * GIB}]}

        total, free = server.free_for_comfyui_mb(Old())  # type: ignore[arg-type,misc]
        self.assertEqual((round(total), round(free)), (24 * 1024, 24 * 1024))


class Wording(unittest.TestCase):
    """The machines that do the work may be ones that must never be restarted: nothing KeepCool says suggests it."""

    def test_no_message_skill_or_page_of_the_docs_suggests_a_restart_of_a_machine_a_driver_or_cuda(self) -> None:
        root = Path(__file__).resolve().parent.parent
        found = []
        for path in [root / "README.md", *(root / "plugin").rglob("*.py"), *(root / "plugin").rglob("SKILL.md")]:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"re-?boot|restart (the|your|this) (computer|machine|pc|host)|(install|update|upgrade)\w* (the |a |your |an )?(nvidia )?(gpu )?(driver|cuda)|\bcuda (toolkit|install)", line, re.IGNORECASE):
                    found.append(f"{path.name}:{number}: {line.strip()[:100]}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
