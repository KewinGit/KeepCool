"""The client of ComfyUI, against a small fake of the real server (see fake_comfy.py for where it differs)."""

import copy
import http.client
import json
import os
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from keepcool import comfy
from keepcool.comfy import Comfy, ComfyError, Failed, Interrupted, Lost, Refused, TimedOut, Unreachable

from .fake_comfy import FakeComfy
from .pictures_for_tests import RED, png, solid


def workflow(prefix: str = "out", *, seed: int = 1, model: str = "alpha.safetensors", steps: int = 20, boom: "str | None" = None, preview: bool = False) -> dict:
    """A workflow of the usual shape: a model, an empty picture, a sampler, a Save node. boom makes the sampler fail ("error" or "oom")."""
    sampler = {"class_type": "Explode", "inputs": {"how": boom}, "_meta": {"title": "The Sampler"}} if boom else {
        "class_type": "KSampler", "inputs": {"model": ["1", 0], "latent_image": ["2", 0], "seed": seed, "steps": steps}, "_meta": {"title": "The Sampler"}}
    out = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": model}, "_meta": {"title": "Load model"}},
        "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}, "_meta": {"title": "Empty"}},
        "3": sampler,
        "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": prefix}, "_meta": {"title": "Save it"}},
    }
    if preview:
        out["5"] = {"class_type": "PreviewImage", "inputs": {"images": ["3", 0]}, "_meta": {"title": "Look"}}
    return out


def holding() -> dict:
    """A workflow that runs until the gate of the fake is opened."""
    return {"1": {"class_type": "Hold", "inputs": {}}}


def raw(fake: FakeComfy, method: str, path: str, body: "object | None" = None) -> "tuple[int, bytes]":
    """A request to the fake the way another program would make it."""
    connection = http.client.HTTPConnection("127.0.0.1", fake.port, timeout=5)
    try:
        connection.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def posts(fake: FakeComfy, path: str) -> int:
    return sum(1 for method, found in fake.requests if method == "POST" and found == path)


class WithFake(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeComfy()
        self.addCleanup(self.fake.stop)
        self.addCleanup(self.fake.gate.set)
        self.comfy = self.client()

    def client(self, **options: object) -> Comfy:
        settings = dict(poll_s=0.01, settle_s=0.01, down_s=1.0, lost_s=0.1, request_s=5.0)
        settings.update(options)
        return Comfy(self.fake.address, **settings)  # type: ignore[arg-type]

    def until(self, check: "object", seconds: float = 5.0) -> None:
        end = time.monotonic() + seconds
        while not check():  # type: ignore[operator]
            self.assertLess(time.monotonic(), end, "waited too long for the fake")
            time.sleep(0.005)

    def run_job(self, flow: "dict | None" = None, **options: object) -> str:
        job = self.comfy.submit(flow or workflow(), round=options.get("round", "r1"), project="p", item="i")  # type: ignore[arg-type]
        return self.comfy.wait(job)

    def running(self, job: str) -> bool:
        return any(item[1] == job for item in list(self.fake.running.values()))


class TestAddress(unittest.TestCase):
    def test_this_machine_in_its_three_names(self) -> None:
        self.assertEqual(Comfy("http://127.0.0.1:8188").address, "http://127.0.0.1:8188")
        self.assertEqual(Comfy("http://localhost:8188/").address, "http://localhost:8188")
        self.assertEqual(Comfy("http://[::1]:8188").address, "http://[::1]:8188")
        self.assertEqual(Comfy("  http://LOCALHOST:9  ").address, "http://localhost:9")

    def test_another_machine_only_when_it_is_meant(self) -> None:
        for address in ("http://192.0.2.20:8188", "http://example.com:8188", "http://localhost.example.com:8188", "http://0.0.0.0:8188"):
            with self.assertRaises(ComfyError, msg=address) as caught:
                Comfy(address)
            self.assertIn("remote=True", str(caught.exception))
        self.assertEqual(Comfy("http://192.0.2.20:8188", remote=True).address, "http://192.0.2.20:8188")

    def test_what_is_not_an_address_of_a_server_is_refused_even_for_a_remote_one(self) -> None:
        for address in ("https://127.0.0.1:8188", "ftp://127.0.0.1", "127.0.0.1:8188", "http://user:pw@127.0.0.1:8188", "http://user@127.0.0.1:8188", "http://127.0.0.1:8188/?x=1",
                        "http://127.0.0.1:8188/api", "http://127.0.0.1:8188/#x", "http://127.0.0.1:notaport", "http://127.0.0.1:99999", "http://", "", None, 8188):
            with self.assertRaises(ComfyError, msg=repr(address)) as caught:
                Comfy(address, remote=True)  # type: ignore[arg-type]
            self.assertIn("http://127.0.0.1:8188", str(caught.exception), "the message shows what to write")

    def test_the_client_name_is_letters_and_digits(self) -> None:
        Comfy("http://127.0.0.1:8188", client="Desk1")
        for name in ("", "a b", "a-b", "x" * 33, "é"):
            with self.assertRaises(ValueError, msg=name):
                Comfy("http://127.0.0.1:8188", client=name)


class TestTheWire(WithFake):
    def test_no_proxy_from_the_environment_is_used(self) -> None:
        # A proxy that nobody listens to: if it were used, the request would fail.
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}):
            self.assertEqual(self.comfy.version().version, "0.4.2")

    def test_a_redirect_is_not_followed(self) -> None:
        other = FakeComfy()
        self.addCleanup(other.stop)
        self.fake.override["/system_stats"] = (302, b"", {"Location": other.address + "/system_stats"})
        with self.assertRaises(ComfyError) as caught:
            self.comfy.version()
        self.assertIn("redirect", str(caught.exception))
        self.assertEqual(other.requests, [], "the other server was never asked")

    def test_a_request_has_a_time_limit(self) -> None:
        self.fake.slow_answers = 0.6
        started = time.monotonic()
        with self.assertRaises(Unreachable) as caught:
            self.client(request_s=0.1).version()
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertIn("did not answer within 0.1 seconds", str(caught.exception))

    def test_an_answer_that_announces_too_much_is_not_read(self) -> None:
        self.fake.override["/system_stats"] = (200, b"[" + b"0," * 50000 + b"0]")
        with self.assertRaises(ComfyError) as caught:
            self.client(max_answer=1000).version()
        self.assertIn("announced", str(caught.exception))

    def test_an_answer_that_does_not_say_its_size_is_cut_off_too(self) -> None:
        self.fake.override["/system_stats"] = (200, b"[" + b"0," * 50000 + b"0]", {"X-No-Length": ""})
        with self.assertRaises(ComfyError) as caught:
            self.client(max_answer=1000).version()
        self.assertIn("more than 1000 bytes", str(caught.exception))

    def test_the_limit_on_a_picture_is_its_own(self) -> None:
        job = self.run_job()
        saved = self.comfy.pictures(job)[0]
        with TemporaryDirectory() as folder:
            with self.assertRaises(ComfyError):
                self.client(max_picture=20).download(saved, folder)
            self.assertEqual(os.listdir(folder), [])
            self.client(max_answer=20).download(saved, folder)  # the limit of the other answers does not apply

    def test_nobody_listening_is_unreachable_in_words(self) -> None:
        self.fake.stop()
        with self.assertRaises(Unreachable) as caught:
            self.comfy.version()
        self.assertIn("Nobody answers at " + self.fake.address, str(caught.exception))
        self.assertIn("Start ComfyUI", str(caught.exception))

    def test_something_that_is_not_json(self) -> None:
        for body in (b"<html>hello</html>", b"", b"\xff\xfe", b'{"queue_running": NaN, "queue_pending": []}', b'{"queue_running": Infinity, "queue_pending": []}', b"[" * 100000):
            self.fake.override["/queue"] = (200, body)
            with self.assertRaises(ComfyError, msg=body[:20]) as caught:
                self.comfy.queue()
            self.assertIn("not JSON", str(caught.exception))

    def test_an_answer_that_is_not_ok_is_not_believed(self) -> None:
        self.fake.override["/queue"] = (503, b'{"queue_running": [], "queue_pending": []}')
        with self.assertRaises(ComfyError) as caught:
            self.comfy.queue()
        self.assertIn("503", str(caught.exception))

    def test_wrong_types_in_the_queue(self) -> None:
        good = [0, "id", {}, {}, []]
        for body in ([], {"queue_running": "x", "queue_pending": []}, {"queue_running": [], "queue_pending": {}}, {"queue_running": []}, {"queue_running": [5], "queue_pending": []},
                     {"queue_running": [["0", "id"]], "queue_pending": []}, {"queue_running": [[True, "id"]], "queue_pending": []}, {"queue_running": [[0, 7]], "queue_pending": []},
                     {"queue_running": [[0, ""]], "queue_pending": []}, {"queue_running": [[0, "x" * 300]], "queue_pending": []}, {"queue_running": [[0]], "queue_pending": []},
                     {"queue_running": [], "queue_pending": [good[:1]]}):
            self.fake.override["/queue"] = (200, json.dumps(body).encode())
            with self.assertRaises(ComfyError, msg=body):
                self.comfy.queue()

    def test_what_the_queue_says_about_a_job_is_made_harmless(self) -> None:
        extra = {"keepcool": {"round": "r\x1b[31m" + "x" * 1000, "project": 5, "item": None}, "client_id": ["keepcool-x"]}
        self.fake.override["/queue"] = (200, json.dumps({"queue_running": [[0, "id", {}, extra, []]], "queue_pending": []}).encode())
        job = self.comfy.queue().running[0]
        self.assertNotIn("\x1b", job.round or "")
        self.assertLessEqual(len(job.round or ""), 300)
        self.assertIsNone(job.project)
        self.assertIsNone(job.item)
        self.assertFalse(job.ours)

    def test_wrong_types_in_the_description_of_the_server(self) -> None:
        for body in ([], {"system": {"comfyui_version": 5}, "devices": []}, {"system": {"comfyui_version": "1"}, "devices": "x"}, {"system": [], "devices": []},
                     {"system": {"comfyui_version": "1"}, "devices": [{"name": "g", "vram_total": "lots"}]}, {"system": {"comfyui_version": "1"}, "devices": [{"name": "g", "vram_free": -5}]},
                     {"system": {"comfyui_version": "1"}, "devices": [{"name": "g", "vram_total": True}]}, {"system": {"comfyui_version": "1"}, "devices": [{"name": "g", "vram_total": float("inf")}]}):
            self.fake.override["/system_stats"] = (200, json.dumps(body).replace("Infinity", "1e999").encode())
            with self.assertRaises(ComfyError, msg=body):
                self.comfy.version()


class TestVersion(WithFake):
    def test_version_and_device(self) -> None:
        info = self.comfy.version()
        self.assertEqual((info.version, info.device, info.vram_total, info.vram_free), ("0.4.2", "cuda:0 Fake GPU : native", 25769803776, 24000000000))

    def test_a_server_with_no_device_is_still_described(self) -> None:
        self.fake.override["/system_stats"] = (200, json.dumps({"system": {"comfyui_version": "9.9"}, "devices": []}).encode())
        info = self.comfy.version()
        self.assertEqual((info.version, info.device, info.vram_total), ("9.9", None, None))


class TestKeepsPromptIds(unittest.TestCase):
    def test_a_plain_version_from_0_3_45_on_keeps_the_ids(self) -> None:
        for version in ("0.3.45", "v0.3.45", " 0.3.46 ", "0.3.100", "0.4", "0.4.2", "1.0.0", "12.1.7"):
            self.assertTrue(comfy.keeps_prompt_ids(version), version)

    def test_an_older_or_odd_version_is_not_trusted(self) -> None:
        for version in ("0.3.44", "0.3.9", "0.2.99", "0.3", "0", "", "nightly", "0.4.2-dev", "0.4.0rc1", "0.4.2.1", "0.3.45 (fork)", "1e9.0.0", "-1.0.0", "0.3.45\n0.1.0", None, 5):
            self.assertFalse(comfy.keeps_prompt_ids(version), repr(version))  # type: ignore[arg-type]


class TestSubmit(WithFake):
    def test_the_job_carries_its_round_project_and_item(self) -> None:
        job = self.comfy.submit(workflow(), round="cats 2/up", project="my project", item="cat-3")
        self.comfy.wait(job)
        prompt = json.loads(raw(self.fake, "GET", f"/history/{job}")[1])[job]["prompt"]
        self.assertEqual(prompt[1], job, "the id that was chosen here is the one the server uses")
        self.assertEqual(prompt[3]["keepcool"], {"round": "cats 2/up", "project": "my project", "item": "cat-3"})
        self.assertTrue(prompt[3]["client_id"].startswith("keepcool-" + self.comfy.client + "-"))
        self.assertNotIn("/", prompt[3]["client_id"])
        self.assertNotIn(" ", prompt[3]["client_id"])
        self.assertIn("cats", prompt[3]["client_id"])

    def test_a_path_can_be_the_project_and_the_item_can_be_none(self) -> None:
        job = self.comfy.submit(workflow(), round="r", project=Path("a") / "b", item=None)
        self.comfy.wait(job)
        extra = json.loads(raw(self.fake, "GET", f"/history/{job}")[1])[job]["prompt"][3]["keepcool"]
        self.assertEqual(extra, {"round": "r", "project": os.path.join("a", "b"), "item": None})

    def test_the_workflow_given_is_not_changed(self) -> None:
        flow = workflow()
        before = copy.deepcopy(flow)
        self.run_job(flow)
        self.assertEqual(flow, before)

    def test_every_job_has_an_id_of_its_own(self) -> None:
        ids = {self.comfy.submit(workflow(seed=i), round="r", project="p", item="i") for i in range(4)}
        self.assertEqual(len(ids), 4)

    def test_an_unknown_model_is_refused_with_the_node_and_the_input(self) -> None:
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(workflow(model="gamma.safetensors"), round="r", project="p", item="i")
        problem = caught.exception.problems[0]
        self.assertEqual((problem.node_id, problem.title, problem.class_type, problem.input), ("1", "Load model", "CheckpointLoaderSimple", "ckpt_name"))
        self.assertIn("not in list", problem.message)
        words = str(caught.exception)
        for part in ("node 1 'Load model' (CheckpointLoaderSimple)", "input 'ckpt_name'", "gamma.safetensors", "available()"):
            self.assertIn(part, words)
        self.assertTrue(self.comfy.queue().empty(), "a refused workflow is not queued")

    def test_every_node_that_is_wrong_is_named(self) -> None:
        flow = workflow(steps=0)
        flow["2"]["inputs"]["width"] = 10 ** 6
        flow["1"]["inputs"].pop("ckpt_name")
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(flow, round="r", project="p", item="i")
        found = {(problem.node_id, problem.input) for problem in caught.exception.problems}
        self.assertEqual(found, {("1", "ckpt_name"), ("2", "width"), ("3", "steps")})
        messages = " ".join(problem.message for problem in caught.exception.problems)
        for part in ("Required input is missing", "bigger than max", "smaller than min"):
            self.assertIn(part, messages)

    def test_a_node_class_the_server_does_not_have(self) -> None:
        flow = workflow()
        flow["3"] = {"class_type": "FancyCustomSampler", "inputs": {}, "_meta": {"title": "Fancy"}}
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(flow, round="r", project="p", item="i")
        problem = caught.exception.problems[0]
        self.assertEqual((problem.node_id, problem.title, problem.class_type), ("3", "Fancy", "FancyCustomSampler"))
        self.assertIn("not found", problem.message)

    def test_a_workflow_with_no_output_is_refused_in_words(self) -> None:
        flow = workflow()
        del flow["4"]
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertIn("no outputs", str(caught.exception))

    def test_a_title_missing_from_the_workflow_is_the_class(self) -> None:
        flow = workflow(steps=0)
        del flow["3"]["_meta"]
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertEqual(caught.exception.problems[0].title, "KSampler")

    def test_only_the_first_problems_are_told(self) -> None:
        flow = {str(i): {"class_type": "EmptyLatentImage", "inputs": {"width": 1, "height": 1, "batch_size": 1}} for i in range(30)}
        flow["save"] = {"class_type": "SaveImage", "inputs": {"images": ["0", 0], "filename_prefix": "x"}}
        flow["save2"] = {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "x"}}
        flow["0"]["inputs"] = {}
        flow["1"]["inputs"] = {}
        with self.assertRaises(Refused) as caught:
            self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertGreaterEqual(len(caught.exception.problems), 6)

    def test_a_refusal_in_a_shape_that_is_not_the_real_one(self) -> None:
        for body in (b"nonsense", b"[]", b'{"error": 5}', b'{"error": {"message": 7}, "node_errors": []}', b'{"error": {}, "node_errors": {"1": {"errors": "x"}, "2": 5, "3": {"errors": [5]}}}'):
            self.fake.override["/prompt"] = (400, body)
            with self.assertRaises(ComfyError, msg=body) as caught:
                self.comfy.submit(workflow(), round="r", project="p", item="i")
            self.assertIsInstance(caught.exception, (Refused, ComfyError))

    def test_other_statuses_are_not_taken_for_a_refusal(self) -> None:
        for status in (404, 500, 204):
            self.fake.override["/prompt"] = (status, b"")
            with self.assertRaises(ComfyError) as caught:
                self.comfy.submit(workflow(), round="r", project="p", item="i")
            self.assertNotIsInstance(caught.exception, Refused)
            self.assertIn(str(status), str(caught.exception))

    def test_an_answer_with_another_job_id_is_not_believed(self) -> None:
        for answer in ({"prompt_id": "other", "number": 1, "node_errors": {}}, {"number": 1}, []):
            self.fake.override["/prompt"] = (200, json.dumps(answer).encode())
            with self.assertRaises(ComfyError):
                self.comfy.submit(workflow(), round="r", project="p", item="i")

    def test_an_output_the_server_left_out_is_a_warning(self) -> None:
        flow = workflow()
        flow["8"] = {"class_type": "KSampler", "inputs": {"model": ["1", 0], "latent_image": ["2", 0], "seed": 1}, "_meta": {"title": "Broken sampler"}}
        flow["9"] = {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "never"}}
        job = self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertEqual(len(self.comfy.warnings), 1)
        self.assertIn("Broken sampler", self.comfy.warnings[0])
        self.assertIn("steps", self.comfy.warnings[0])
        self.comfy.wait(job)
        self.assertEqual([saved.node for saved in self.comfy.pictures(job)], ["4"], "the output that could run ran")
        self.run_job(workflow(seed=2))
        self.assertEqual(self.comfy.warnings, [], "the warnings are those of the last workflow")

    def test_what_is_not_a_workflow_is_not_sent(self) -> None:
        for bad in ({}, [], None, {"1": []}, {"1": {"inputs": {}}}, {"1": {"class_type": "SaveImage"}}, {"1": {"class_type": 5, "inputs": {}}}, {1: {"class_type": "SaveImage", "inputs": {}}}):
            with self.assertRaises(ValueError, msg=bad):
                self.comfy.submit(bad, round="r", project="p", item="i")  # type: ignore[arg-type]
        for kwargs in ({"round": ""}, {"round": "x" * 501}, {"project": ""}, {"item": ""}, {"round": 5}):
            options = {"round": "r", "project": "p", "item": "i", **kwargs}
            with self.assertRaises(ValueError, msg=kwargs):
                self.comfy.submit(workflow(), **options)  # type: ignore[arg-type]
        self.assertEqual(posts(self.fake, "/prompt"), 0)

    def test_a_workflow_that_cannot_be_written_as_json_is_not_sent(self) -> None:
        flow = workflow()
        flow["2"]["inputs"]["width"] = float("nan")
        with self.assertRaises(ComfyError):
            self.comfy.submit(flow, round="r", project="p", item="i")
        flow["2"]["inputs"]["width"] = object()
        with self.assertRaises(ComfyError):
            self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertEqual(posts(self.fake, "/prompt"), 0)

    def test_a_workflow_that_is_too_large_is_not_sent(self) -> None:
        flow = workflow()
        flow["4"]["inputs"]["filename_prefix"] = "x" * (comfy.MAX_WORKFLOW + 1)
        with self.assertRaises(ComfyError):
            self.comfy.submit(flow, round="r", project="p", item="i")
        self.assertEqual(posts(self.fake, "/prompt"), 0)

    def test_a_job_that_is_sent_once_has_the_number_it_was_given(self) -> None:
        self.assertEqual(self.comfy.submit(workflow(), round="r1", project="p", item="i", job="my-number", once=True), "my-number")
        self.comfy.wait("my-number")

    def test_a_job_that_is_sent_once_is_not_sent_again_when_the_answer_is_lost_even_if_the_server_forgot_it(self) -> None:
        self.fake.drop_after_taking = 1
        with self.assertRaises(Unreachable) as caught:
            self.comfy.submit(workflow(), round="r1", project="p", item="i", once=True)
        self.assertNotIsInstance(caught.exception, comfy.NotSent)
        self.assertEqual(posts(self.fake, "/prompt"), 1)

    def test_a_job_that_is_sent_once_is_followed_by_the_number_that_the_server_gives(self) -> None:
        for answer, number in ((b'{"prompt_id": "theirs", "node_errors": {}}', "theirs"), (b'{"node_errors": {}}', None), (b'{"prompt_id": ""}', None), (b'{"prompt_id": 7}', None)):
            self.fake.override["/prompt"] = (200, answer)
            with self.subTest(answer=answer):
                if number:
                    self.assertEqual(self.comfy.submit(workflow(), round="r1", project="p", item="i", job="mine", once=True), number)
                else:
                    with self.assertRaises(ComfyError):
                        self.comfy.submit(workflow(), round="r1", project="p", item="i", job="mine", once=True)

    def test_a_request_to_a_port_where_nobody_listens_surely_did_not_go_out(self) -> None:
        self.fake.stop()
        with self.assertRaises(comfy.NotSent):
            self.comfy.submit(workflow(), round="r1", project="p", item="i", once=True)

    def test_a_lost_answer_does_not_queue_the_job_twice(self) -> None:
        self.fake.drop_after_taking = 1  # the server queues the job and the connection is cut with no answer
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.comfy.wait(job)
        self.assertEqual(posts(self.fake, "/prompt"), 1, "nothing was sent again")
        self.assertEqual(len(self.fake.executions), 1)

    def test_a_lost_answer_of_a_job_that_was_not_taken_sends_it_again(self) -> None:
        self.fake.hangups = 1  # cut before the server read the request
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.comfy.wait(job)
        self.assertEqual(posts(self.fake, "/prompt"), 2)
        self.assertEqual(self.fake.executions, [job])

    def test_a_lost_answer_of_a_job_that_already_finished(self) -> None:
        # The job was taken, run and is in the history by the time the client looks: still not sent again.
        self.fake.drop_after_taking = 1
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.until(lambda: job in self.fake.history)
        self.assertEqual(self.fake.executions, [job])

    def test_the_server_that_stays_down_is_unreachable_and_not_asked_for_ever(self) -> None:
        self.fake.hangups = 10 ** 6
        started = time.monotonic()
        with self.assertRaises(Unreachable):
            self.client(down_s=0.2).submit(workflow(), round="r", project="p", item="i")
        self.assertLess(time.monotonic() - started, 3)
        self.assertLess(posts(self.fake, "/prompt"), 5)
        self.assertEqual(self.fake.executions, [])


class TestNaturalOrder(unittest.TestCase):
    def test_a_name_with_a_digit_that_is_not_a_decimal_one_is_put_in_order_and_does_not_fail(self) -> None:
        self.assertEqual(sorted(["a10", "a2"], key=comfy._natural), ["a2", "a10"])
        comfy._natural("\xb21.png")


class TestQueue(WithFake):
    def test_a_running_job_and_the_waiting_ones(self) -> None:
        first = self.comfy.submit(holding(), round="hold", project="proj", item="one")
        self.until(lambda: self.running(first))
        second = self.comfy.submit(workflow(), round="r2", project="proj", item="two")
        queue = self.comfy.queue()
        self.assertEqual([job.id for job in queue.running], [first])
        self.assertEqual([job.id for job in queue.pending], [second])
        self.assertEqual((queue.running[0].round, queue.running[0].project, queue.running[0].item, queue.running[0].ours), ("hold", "proj", "one", True))
        self.assertEqual((queue.pending[0].round, queue.pending[0].item, queue.pending[0].ours), ("r2", "two", True))
        self.assertFalse(queue.empty())

    def test_a_job_of_somebody_else_is_not_ours(self) -> None:
        self.fake.enqueue(holding(), client_id="somebody-else")
        self.until(lambda: self.fake.running)
        job = self.comfy.queue().running[0]
        self.assertFalse(job.ours)
        self.assertEqual((job.round, job.project, job.item), (None, None, None))

    def test_a_job_of_another_keepcool_has_its_round_but_is_not_ours(self) -> None:
        other = self.client()
        job = other.submit(holding(), round="theirs", project="elsewhere", item="x")
        self.until(lambda: self.running(job))
        seen = self.comfy.queue().running[0]
        self.assertEqual((seen.round, seen.project, seen.ours), ("theirs", "elsewhere", False))
        self.assertTrue(other.queue().running[0].ours)

    def test_the_same_client_name_is_the_same_client(self) -> None:
        one, two = self.client(client="Shared1"), self.client(client="Shared1")
        job = one.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertTrue(two.queue().running[0].ours)

    def test_a_job_that_only_looks_like_ours_is_not(self) -> None:
        self.fake.enqueue(holding(), client_id="keepcool-" + self.comfy.client[:-1])
        self.until(lambda: self.fake.running)
        self.assertFalse(self.comfy.queue().running[0].ours)
        self.fake.enqueue(holding(), client_id="x" + "keepcool-" + self.comfy.client + "-r")
        self.assertFalse(self.comfy.queue().pending[0].ours)

    def test_pending_jobs_come_in_the_order_they_will_run(self) -> None:
        self.fake.enqueue(holding())
        self.until(lambda: self.fake.running)
        ids = [self.fake.enqueue(workflow(seed=i), front=(i == 4)) for i in range(5)]
        numbers = [item[0] for item in json.loads(raw(self.fake, "GET", "/queue")[1])["queue_pending"]]
        self.assertNotEqual(numbers, sorted(numbers), "the real server gives the heap as it is, which is not in order")
        pending = self.comfy.queue().pending
        self.assertEqual([job.number for job in pending], sorted(numbers))
        self.assertEqual(pending[0].id, ids[4], "a job sent to the front runs first")

    def test_an_empty_queue(self) -> None:
        queue = self.comfy.queue()
        self.assertEqual((queue.running, queue.pending), ([], []))
        self.assertTrue(queue.empty())


class TestWait(WithFake):
    def test_a_job_that_succeeds(self) -> None:
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.assertEqual(self.comfy.wait(job), job)

    def test_progress_tells_waiting_then_running(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        seen = []

        def progress(state: dict) -> None:
            seen.append(state)
            if state["state"] == "pending" and len(seen) == 3:
                self.fake.gate.set()

        self.comfy.wait(job, progress=progress)
        self.assertEqual(seen[0]["state"], "pending")
        self.assertEqual(seen[0]["ahead"], 1)
        self.assertIn("waited_s", seen[0])
        self.assertTrue(all(state["state"] in ("pending", "running") for state in seen))

    def test_a_job_that_runs_is_reported_as_running(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        seen = []

        def progress(state: dict) -> None:
            seen.append(state["state"])
            self.fake.gate.set()

        self.comfy.wait(job, progress=progress)
        self.assertEqual(seen[0], "running")

    def test_a_job_that_fails_says_where_and_why(self) -> None:
        job = self.comfy.submit(workflow(boom="error"), round="r", project="p", item="i")
        with self.assertRaises(Failed) as caught:
            self.comfy.wait(job)
        failure = caught.exception
        self.assertEqual((failure.node_id, failure.node_title, failure.node_type, failure.exception_type), ("3", "The Sampler", "Explode", "RuntimeError"))
        self.assertEqual(failure.exception_message, "the node did not like its input")
        self.assertFalse(failure.out_of_memory)
        for part in ("node 3 'The Sampler'", "RuntimeError", "did not like"):
            self.assertIn(part, str(failure))

    def test_running_out_of_video_memory_is_told_apart(self) -> None:
        job = self.comfy.submit(workflow(boom="oom"), round="r", project="p", item="i")
        with self.assertRaises(Failed) as caught:
            self.comfy.wait(job)
        failure = caught.exception
        self.assertTrue(failure.out_of_memory)
        self.assertEqual(failure.exception_type, "torch.OutOfMemoryError")
        self.assertIn("video memory", str(failure))
        self.assertIn("free()", str(failure))

    def test_the_other_names_of_the_same_error_count_as_memory_too(self) -> None:
        for kind, message in (("torch.cuda.OutOfMemoryError", "x"), ("RuntimeError", "CUDA out of memory.")):
            job = self.comfy.submit(workflow(boom="error", seed=hash(kind) % 1000), round="r", project="p", item="i")
            self.until(lambda: job in self.fake.history)
            event = self.fake.history[job]["status"]["messages"][-1][1]
            event["exception_type"], event["exception_message"] = kind, message
            with self.assertRaises(Failed, msg=kind) as caught:
                self.comfy.wait(job)
            self.assertTrue(caught.exception.out_of_memory, kind)
        job = self.comfy.submit(workflow(boom="error"), round="r", project="p", item="i")
        with self.assertRaises(Failed) as caught:
            self.comfy.wait(job)
        self.assertFalse(caught.exception.out_of_memory)

    def test_a_failure_the_server_does_not_explain(self) -> None:
        job = self.run_job()
        self.fake.history[job]["status"] = {"status_str": "error", "completed": False, "messages": []}
        with self.assertRaises(Failed) as caught:
            self.comfy.wait(job)
        self.assertIn("does not say why", str(caught.exception))

    def test_a_job_interrupted_by_somebody_else(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertEqual(raw(self.fake, "POST", "/interrupt", {})[0], 200)
        with self.assertRaises(Interrupted) as caught:
            self.comfy.wait(job)
        self.assertNotIsInstance(caught.exception, Failed)
        self.assertIn("stopped", str(caught.exception))

    def test_a_job_cancelled_here_is_interrupted(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertEqual(self.comfy.cancel(job), comfy.INTERRUPTED)
        with self.assertRaises(Interrupted):
            self.comfy.wait(job)

    def test_a_job_lost_when_the_server_restarts(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.fake.restart()
        started = time.monotonic()
        with self.assertRaises(Lost) as caught:
            self.comfy.wait(job)
        self.assertGreaterEqual(time.monotonic() - started, 0.1, "not called lost at the first look")
        self.assertIn("restarted", str(caught.exception))
        self.assertIn(job, str(caught.exception))

    def test_a_job_removed_from_the_queue_by_somebody_else_is_lost(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        raw(self.fake, "POST", "/queue", {"delete": [job]})
        with self.assertRaises(Lost):
            self.comfy.wait(job)

    def test_a_job_that_was_never_there_is_lost(self) -> None:
        with self.assertRaises(Lost):
            self.comfy.wait("nobody-sent-this")

    def test_the_polls_in_a_row_are_counted(self) -> None:
        looks = []
        original = self.comfy._where
        self.comfy._where = lambda job: (looks.append(1), original(job))[1]  # type: ignore[method-assign]
        client = self.client(lost_polls=5, lost_s=0)
        client._where = self.comfy._where  # type: ignore[method-assign]
        with self.assertRaises(Lost):
            client.wait("nobody-sent-this")
        self.assertEqual(len(looks), 5)

    def test_a_job_that_has_left_the_queue_and_is_not_yet_in_the_history(self) -> None:
        self.fake.gap_s = 0.15  # longer than the polls in a row are, so only the time it takes saves the job
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.assertEqual(self.client(lost_polls=3, lost_s=0.6).wait(job), job)
        self.assertEqual(self.comfy.pictures(job)[0].node, "4")

    def test_the_gap_is_real_in_the_fake(self) -> None:
        self.fake.gap_s = 0.2
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")

        def in_the_gap() -> bool:  # nothing running is true as well before the worker takes the job, which is waiting in the queue then
            with self.fake.lock:
                return not any(entry[1] == job for entry in (*self.fake.heap, *self.fake.running.values())) and job not in self.fake.history

        self.until(in_the_gap)
        self.assertTrue(self.comfy.queue().empty())
        self.assertEqual(json.loads(raw(self.fake, "GET", f"/history/{job}")[1]), {}, "in neither the queue nor the history")
        self.until(lambda: job in self.fake.history)

    def test_a_job_that_finishes_between_the_two_looks_is_found(self) -> None:
        # The history is read first and last: a job that moves from running to done in between is not called lost.
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        original = self.comfy.queue

        def queue_then_finish() -> object:
            found = original()
            self.fake.gate.set()
            self.until(lambda: job in self.fake.history)
            return type(found)()  # as if the job had already gone when the queue was read

        self.comfy.queue = queue_then_finish  # type: ignore[method-assign]
        self.comfy.lost_polls, self.comfy.lost_s = 1, 0
        self.assertEqual(self.comfy.wait(job), job)

    def test_a_connection_that_drops_for_a_moment_is_asked_again(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.fake.hangups = 4
        threading.Timer(0.15, self.fake.gate.set).start()
        self.assertEqual(self.comfy.wait(job), job)
        self.assertEqual(self.fake.hangups, 0, "the drops were met and got over")

    def test_a_connection_that_stays_down_is_unreachable_after_a_set_time(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.fake.hangups = 10 ** 6
        started = time.monotonic()
        with self.assertRaises(Unreachable) as caught:
            self.client(down_s=0.3).wait(job)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn("not answered for 0.3 seconds", str(caught.exception))
        self.assertIn("still be running", str(caught.exception))

    def test_a_drop_does_not_count_a_job_as_missing(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.fake.hangups = 50
        threading.Timer(0.3, self.fake.gate.set).start()
        client = self.client(down_s=5, lost_polls=1, lost_s=0)
        self.assertEqual(client.wait(job), job)

    def test_the_time_limit_of_the_wait(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        started = time.monotonic()
        with self.assertRaises(TimedOut) as caught:
            self.comfy.wait(job, timeout_s=0.15)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("still in ComfyUI", str(caught.exception))
        self.assertTrue(any(found.id == job for found in self.comfy.queue().running + self.comfy.queue().pending), "the job was not touched")

    def test_the_polling_interval_is_a_parameter(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        before = len(self.fake.requests)
        threading.Timer(0.3, self.fake.gate.set).start()
        self.comfy.wait(job, poll_s=0.1)
        self.assertLess(len(self.fake.requests) - before, 3 * 3 * 2 + 6, "about three polls, not hundreds")

    def test_a_history_that_does_not_say_how_the_job_ended(self) -> None:
        job = self.run_job()
        for status in (None, "done", {"status_str": "success"}, {"messages": "x"}):
            self.fake.history[job]["status"] = status
            with self.assertRaises(ComfyError, msg=status):
                self.comfy.wait(job)

    def test_odd_messages_in_the_history_are_ignored(self) -> None:
        job = self.run_job()
        self.fake.history[job]["status"]["messages"] = [5, [], ["execution_error"], ["x", 1], [3, {}], ["execution_start", {}]] + self.fake.history[job]["status"]["messages"]
        self.assertEqual(self.comfy.wait(job), job)

    def test_a_job_id_has_to_be_a_short_text(self) -> None:
        for bad in ("", None, 5, "x" * 201, "a\nb"):
            with self.assertRaises(ValueError, msg=bad):
                self.comfy.wait(bad)  # type: ignore[arg-type]

    def test_a_job_with_a_strange_id_is_found(self) -> None:
        job = "a b/c?d#e%f"
        self.fake.enqueue(workflow())  # warms nothing: the id below is chosen by whoever sends it
        status, body = self.fake._accept({"prompt": workflow(seed=9), "prompt_id": job, "extra_data": {}})
        self.assertEqual(status, 200)
        self.assertEqual(self.comfy.wait(job), job)


class TestPictures(WithFake):
    def test_what_a_job_saved(self) -> None:
        job = self.run_job(workflow("sub/dir/pic"))
        self.assertEqual(self.comfy.pictures(job), [("4", "Save it", "pic_00001_.png", "sub/dir", "output")])

    def test_it_is_a_tuple_of_five(self) -> None:
        saved = self.comfy.pictures(self.run_job())[0]
        node, title, filename, subfolder, kind = saved
        self.assertEqual((node, title, filename, subfolder, kind), ("4", "Save it", "out_00001_.png", "", "output"))
        self.assertEqual(len(saved), 5)

    def test_the_previews_are_left_out_unless_asked(self) -> None:
        job = self.run_job(workflow(preview=True))
        self.assertEqual([saved.node for saved in self.comfy.pictures(job)], ["4"])
        with_previews = self.comfy.pictures(job, temp=True)
        self.assertEqual([(saved.node, saved.title, saved.type) for saved in with_previews], [("4", "Save it", "output"), ("5", "Look", "temp")])

    def test_the_nodes_come_in_the_natural_order(self) -> None:
        flow = workflow()
        for number in (10, 9, 100):
            flow[str(number)] = {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": f"n{number}"}}
        self.assertEqual([saved.node for saved in self.comfy.pictures(self.run_job(flow))], ["4", "9", "10", "100"])

    def test_the_title_is_the_class_if_there_is_no_title(self) -> None:
        flow = workflow()
        del flow["4"]["_meta"]
        self.assertEqual(self.comfy.pictures(self.run_job(flow))[0].title, "SaveImage")

    def test_what_is_not_a_file_is_skipped(self) -> None:
        job = self.run_job()
        self.fake.history[job]["outputs"]["7"] = {"images": [
            {"filename": "../x.png", "subfolder": "", "type": "output"}, {"filename": "a/b.png", "subfolder": "", "type": "output"}, {"filename": "..", "subfolder": "", "type": "output"},
            {"filename": 5, "subfolder": "", "type": "output"}, "text", None, {"filename": "ok.png", "subfolder": "../..", "type": "output"}, {"filename": "ok.png", "subfolder": "/etc", "type": "output"},
            {"filename": "ok.png", "subfolder": "", "type": "weird"}, {"filename": "ok.png", "subfolder": 3, "type": "output"}, {"filename": "ok\n.png", "subfolder": "", "type": "output"},
            {"filename": "", "subfolder": "", "type": "output"}, {"filename": "fine.png", "type": "output"}],
            "animated": [False], "text": ["words"]}
        self.fake.history[job]["outputs"]["8"] = "nonsense"
        found = [(saved.node, saved.filename) for saved in self.comfy.pictures(job)]
        self.assertEqual(found, [("4", "out_00001_.png"), ("7", "fine.png")])

    def test_files_of_other_kinds_of_output_are_listed_too(self) -> None:
        job = self.run_job()
        self.fake.history[job]["outputs"]["6"] = {"gifs": [{"filename": "clip.gif", "subfolder": "", "type": "output"}]}
        self.assertIn("clip.gif", [saved.filename for saved in self.comfy.pictures(job)])

    def test_a_job_the_history_no_longer_has(self) -> None:
        job = self.run_job()
        raw(self.fake, "POST", "/history", {"clear": True})
        with self.assertRaises(ComfyError) as caught:
            self.comfy.pictures(job)
        self.assertIn("send the workflow again", str(caught.exception))

    def test_a_history_without_outputs(self) -> None:
        job = self.run_job()
        self.fake.history[job]["outputs"] = []
        with self.assertRaises(ComfyError):
            self.comfy.pictures(job)


class TestDownload(WithFake):
    def setUp(self) -> None:
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.into = Path(folder.name) / "round" / "pictures"

    def test_the_picture_arrives_as_it_is(self) -> None:
        saved = self.comfy.pictures(self.run_job(workflow("sub/pic")))[0]
        path = self.comfy.download(saved, self.into)
        self.assertEqual(path, self.into.resolve() / "pic_00001_.png")
        self.assertEqual(path.read_bytes(), self.fake.files[("output", "sub", "pic_00001_.png")])

    def test_a_picture_is_never_put_over_a_file(self) -> None:
        saved = self.comfy.pictures(self.run_job())[0]
        self.into.mkdir(parents=True)
        (self.into / "out_00001_.png").write_bytes(b"mine")
        first = self.comfy.download(saved, self.into)
        second = self.comfy.download(saved, self.into)
        self.assertEqual((self.into / "out_00001_.png").read_bytes(), b"mine")
        self.assertEqual([first.name, second.name], ["out_00001_ (2).png", "out_00001_ (3).png"])

    def test_a_file_that_is_not_a_picture_is_refused_and_not_kept(self) -> None:
        for content in (b"MZ\x90\x00 an executable", b"<html><script>alert(1)</script></html>", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', b"", b"RIFF\0\0\0\0WAVE"):
            self.fake.put_file("output", "", "x.png", content)  # named like a picture, and served as one
            with self.assertRaises(ComfyError, msg=content[:20]) as caught:
                self.comfy.download(("1", "t", "x.png", "", "output"), self.into)
            self.assertIn("not a picture", str(caught.exception))
        self.assertEqual(os.listdir(self.into) if self.into.exists() else [], [])

    def test_the_content_decides_not_the_name_or_the_type_the_server_gives(self) -> None:
        self.fake.put_file("output", "", "notes.txt", png())  # served as text/plain
        path = self.comfy.download(("1", "t", "notes.txt", "", "output"), self.into)
        self.assertEqual(path.name, "notes.png")
        self.assertEqual(path.read_bytes(), png())

    def test_every_kind_of_picture_is_accepted(self) -> None:
        from .pictures_for_tests import gif

        samples = {"a.png": png(), "b.gif": gif((0, 10)), "c.jpg": b"\xff\xd8\xff\xe0" + b"\0" * 20, "d.webp": b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 20}
        for name, content in samples.items():
            self.fake.put_file("output", "", name, content)
            self.assertEqual(self.comfy.download(("1", "t", name, "", "output"), self.into).name, name)

    def test_a_name_with_a_folder_in_it_stays_in_the_folder(self) -> None:
        self.fake.put_file("output", "", "evil.png", png())
        path = self.comfy.download(("1", "t", "dir/evil.png", "", "output"), self.into)
        self.assertEqual(path.parent, self.into.resolve())

    def test_the_name_is_made_safe(self) -> None:
        for given, kind, expected in (
            ("a:b?c*.png", "png", "a_b_c_.png"), ("CON.png", "png", "_CON.png"), ("nul", "png", "_nul.png"), ("pic.exe", "png", "pic.png"), ("pic", "gif", "pic.gif"),
            ("..\\..\\x.png", "png", "x.png"), ("/etc/passwd", "png", "passwd.png"), ("a.JPG", "jpeg", "a.JPG"), ("a.png", "jpeg", "a.jpg"), ("name. ", "png", "name.png"),
            ("", "png", "picture.png"), ("...", "png", "picture.png"), ("x\x00y\n.png", "png", "x y.png"), ('q"uote.png', "png", "q_uote.png"), (".png", "png", "png.png"),
            ("a" * 300 + ".png", "png", "a" * 100 + ".png"), ("a.verylongextension", "png", "a.verylongextension.png"), (None, "png", "picture.png")):
            self.assertEqual(comfy.safe_name(given, kind), expected, repr(given))
        self.assertEqual(comfy.safe_name("a:b.png"), "a_b.png")

    def test_the_folder_is_made_if_it_is_missing(self) -> None:
        saved = self.comfy.pictures(self.run_job())[0]
        self.assertFalse(self.into.exists())
        self.assertTrue(self.comfy.download(saved, self.into).is_file())

    def test_a_file_the_server_no_longer_has(self) -> None:
        saved = self.comfy.pictures(self.run_job())[0]
        self.fake.files.clear()
        with self.assertRaises(ComfyError) as caught:
            self.comfy.download(saved, self.into)
        self.assertIn("404", str(caught.exception))

    def test_a_picture_in_a_subfolder_and_one_in_the_input_folder(self) -> None:
        self.fake.put_file("input", "refs", "ref.png", png())
        path = self.comfy.download(("1", "t", "ref.png", "refs", "input"), self.into)
        self.assertEqual(path.read_bytes(), png())

    def test_a_subfolder_that_leaves_its_folder_is_not_followed(self) -> None:
        self.fake.put_file("output", "", "x.png", png())
        with self.assertRaises(ComfyError):
            self.comfy.download(("1", "t", "x.png", "../..", "output"), self.into)

    def test_what_is_not_a_picture_tuple(self) -> None:
        for bad in ("x.png", ("1", "t", "x.png", "", "output", "extra"), ("1", "t", "x.png", "", 5), ["1", "t", "x.png", "", "output"], ("1", "t", "x.png", "", "weird")):
            with self.assertRaises(ValueError, msg=bad):
                self.comfy.download(bad, self.into)  # type: ignore[arg-type]

    def test_a_picture_that_is_the_wrong_size_for_nothing(self) -> None:
        self.fake.put_file("output", "", "big.png", png(RED, 64, 64))
        self.assertEqual(self.comfy.download(("1", "t", "big.png", "", "output"), self.into).read_bytes(), png(RED, 64, 64))
        self.assertEqual(solid().width, 4)


class TestUpload(WithFake):
    def setUp(self) -> None:
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def file(self, name: str, content: bytes) -> Path:
        path = self.folder / name
        path.write_bytes(content)
        return path

    def test_the_name_the_server_has_is_given_back(self) -> None:
        name = self.comfy.upload(self.file("ref.png", png()))
        self.assertEqual(name, "ref.png")
        self.assertEqual(self.fake.files[("input", "", "ref.png")], png())

    def test_the_server_never_overwrites(self) -> None:
        self.assertEqual(self.comfy.upload(self.file("ref.png", png(RED))), "ref.png")
        other = png(b"\0\xff\0\xff")
        self.assertEqual(self.comfy.upload(self.file("ref.png", other)), "ref (1).png", "other content under the same name is renamed, and the name to use comes back")
        self.assertEqual(self.fake.files[("input", "", "ref.png")], png(RED))
        self.assertEqual(self.fake.files[("input", "", "ref (1).png")], other)

    def test_the_same_content_is_not_saved_twice(self) -> None:
        self.comfy.upload(self.file("ref.png", png()))
        self.assertEqual(self.comfy.upload(self.file("ref.png", png())), "ref.png")
        self.assertEqual(len(self.fake.files), 1)

    def test_a_subfolder_comes_before_the_name(self) -> None:
        self.fake.override["/upload/image"] = (200, json.dumps({"name": "x.png", "subfolder": "sub", "type": "input"}).encode())
        self.assertEqual(self.comfy.upload(self.file("x.png", png())), "sub/x.png")

    def test_a_name_that_could_do_harm_is_not_believed(self) -> None:
        for answer in ({"name": "../x.png", "subfolder": ""}, {"name": "a/b.png", "subfolder": ""}, {"name": "a\\b.png", "subfolder": ""}, {"name": "", "subfolder": ""}, {"name": "..", "subfolder": ""},
                       {"name": 5, "subfolder": ""}, {"subfolder": "x"}, {"name": "x.png", "subfolder": "../.."}, {"name": "x.png", "subfolder": "/etc"}, {"name": "x.png", "subfolder": 4},
                       {"name": "x\n.png", "subfolder": ""}, {"name": "x" * 300, "subfolder": ""}):
            self.fake.override["/upload/image"] = (200, json.dumps(answer).encode())
            with self.assertRaises(ComfyError, msg=answer):
                self.comfy.upload(self.file("x.png", png()))

    def test_an_upload_that_fails(self) -> None:
        self.fake.override["/upload/image"] = (400, b"")
        with self.assertRaises(ComfyError) as caught:
            self.comfy.upload(self.file("x.png", png()))
        self.assertIn("400", str(caught.exception))

    def test_what_is_not_a_file_is_not_sent(self) -> None:
        for path in (self.folder, self.folder / "missing.png"):
            with self.assertRaises(ComfyError):
                self.comfy.upload(path)
        self.assertEqual(posts(self.fake, "/upload/image"), 0)

    def test_a_file_that_is_too_large_is_not_sent(self) -> None:
        with mock.patch.object(comfy, "MAX_UPLOAD", 10):
            with self.assertRaises(ComfyError):
                self.comfy.upload(self.file("x.png", png()))
        self.assertEqual(posts(self.fake, "/upload/image"), 0)

    def test_a_file_name_that_would_break_the_request_is_cleaned(self) -> None:
        # Such a name cannot be made on every system, so the part that makes it safe is shown by itself, and the rest by a name that is only odd.
        for given in ('we"ird\r\nname.png', 'a"; filename="b.png', "x\x00.png"):
            cleaned = comfy.safe_name(given)
            self.assertFalse({'"', "\r", "\n", "\x00", ";"} & set(cleaned.replace(";", "")), cleaned)
        name = self.comfy.upload(self.file("odd name; (1).png", png()))
        self.assertEqual(name, "odd name; (1).png")
        self.assertEqual(len(self.fake.files), 1)

    def test_the_content_may_contain_anything_even_what_looks_like_a_boundary(self) -> None:
        content = b"--keepcool\r\n\r\n--\r\n" + png() + b"\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\noutput\r\n"
        name = self.comfy.upload(self.file("tricky.png", content))
        self.assertEqual(self.fake.files[("input", "", name)], content)
        self.assertEqual(len([key for key in self.fake.files if key[0] == "output"]), 0, "it went where it was meant to")

    def test_the_name_given_back_is_good_for_a_node_that_loads_it(self) -> None:
        name = self.comfy.upload(self.file("ref.png", png()))
        flow = {"1": {"class_type": "LoadImage", "inputs": {"image": name}}, "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "loaded"}}}
        self.assertTrue(self.comfy.pictures(self.run_job(flow)))
        flow["1"]["inputs"]["image"] = "never-sent.png"
        with self.assertRaises(Refused):
            self.comfy.submit(flow, round="r", project="p", item="i")


class TestCancel(WithFake):
    def test_a_waiting_job_is_removed(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        job = self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.assertEqual(self.comfy.cancel(job), comfy.REMOVED)
        self.assertEqual(self.comfy.queue().pending, [])
        self.assertEqual(self.fake.interrupts, [], "nothing was interrupted")
        self.assertEqual(len(self.fake.running), 1, "the running job goes on")

    def test_a_waiting_job_of_somebody_else_is_removed_too(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        job = self.fake.enqueue(workflow(), client_id="other")
        self.assertEqual(self.comfy.cancel(job), comfy.REMOVED)

    def test_only_the_job_named_is_removed(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        keep = self.comfy.submit(workflow(seed=1), round="r", project="p", item="i")
        drop = self.comfy.submit(workflow(seed=2), round="r", project="p", item="i")
        self.comfy.cancel(drop)
        self.assertEqual([job.id for job in self.comfy.queue().pending], [keep])

    def test_the_running_job_that_is_ours_is_interrupted_by_its_id(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertEqual(self.comfy.cancel(job), comfy.INTERRUPTED)
        self.assertEqual(self.fake.interrupts, [job])
        self.until(lambda: job in self.fake.history)
        self.assertEqual(self.fake.history[job]["status"]["messages"][-1][0], "execution_interrupted")

    def test_the_running_job_of_somebody_else_is_left_alone(self) -> None:
        job = self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        self.assertEqual(self.comfy.cancel(job), comfy.LEFT_ALONE)
        self.assertEqual(self.fake.interrupts, [])
        self.assertEqual(posts(self.fake, "/interrupt"), 0)
        time.sleep(0.05)
        self.assertTrue(self.running(job))

    def test_the_running_job_of_another_keepcool_is_left_alone(self) -> None:
        other = self.client()
        job = other.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertEqual(self.comfy.cancel(job), comfy.LEFT_ALONE)
        self.assertEqual(posts(self.fake, "/interrupt"), 0)

    def test_an_older_server_that_ignores_the_id_is_never_asked_to_stop_what_is_not_ours(self) -> None:
        self.fake.ignore_interrupt_id = True
        job = self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        self.assertEqual(self.comfy.cancel(job), comfy.LEFT_ALONE)
        self.assertEqual(self.fake.interrupts, [])
        self.assertTrue(self.running(job))

    def test_a_job_that_is_not_in_the_queue_is_not_touched(self) -> None:
        job = self.run_job()
        other = self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.running(other))
        self.assertEqual(self.comfy.cancel(job), comfy.NOT_QUEUED)
        self.assertEqual(self.comfy.cancel("unknown"), comfy.NOT_QUEUED)
        self.assertEqual((posts(self.fake, "/interrupt"), posts(self.fake, "/queue")), (0, 0))
        self.assertTrue(self.running(other), "the job that runs is not the one asked for, so it goes on")

    def test_the_server_stops_only_the_job_it_is_told_to(self) -> None:
        # A property of the real server that cancel() relies on, kept true in the fake.
        job = self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        raw(self.fake, "POST", "/interrupt", {"prompt_id": "somebody-else's"})
        time.sleep(0.05)
        self.assertTrue(self.running(job))
        raw(self.fake, "POST", "/interrupt", {"prompt_id": job})
        self.until(lambda: job in self.fake.history)

    def test_a_server_that_does_not_do_it(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.fake.override["/interrupt"] = (500, b"")
        with self.assertRaises(ComfyError):
            self.comfy.cancel(job)
        self.fake.override.pop("/interrupt")
        waiting = self.comfy.submit(workflow(), round="r", project="p", item="i")
        original = self.comfy.queue
        self.fake.override["/queue"] = (500, b"")  # the delete is a POST to the same path; the look at the queue is made before it
        self.comfy.queue = original  # type: ignore[method-assign]
        with mock.patch.object(Comfy, "queue", return_value=comfy.Queue([], [comfy.QueuedJob(waiting, 5, True, None, None, None)])):
            with self.assertRaises(ComfyError):
                self.comfy.cancel(waiting)

    def test_a_bad_job_id(self) -> None:
        for bad in ("", None, "a\nb"):
            with self.assertRaises(ValueError):
                self.comfy.cancel(bad)  # type: ignore[arg-type]


class TestFree(WithFake):
    def test_with_an_empty_queue_it_asks(self) -> None:
        self.assertTrue(self.comfy.free())
        self.assertEqual(self.fake.free_calls, [{"unload_models": True, "free_memory": True}])

    def test_with_a_job_running_it_does_nothing(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        self.assertFalse(self.comfy.free())
        self.assertEqual(posts(self.fake, "/free"), 0)

    def test_with_a_job_waiting_it_does_nothing(self) -> None:
        self.fake.enqueue(holding(), client_id="other")
        self.until(lambda: self.fake.running)
        self.comfy.submit(workflow(), round="r", project="p", item="i")
        self.assertFalse(self.comfy.free())
        self.assertEqual(posts(self.fake, "/free"), 0)

    def test_after_the_job_is_done_it_asks(self) -> None:
        self.run_job()
        self.assertTrue(self.comfy.free())

    def test_a_server_that_does_not_do_it(self) -> None:
        self.fake.override["/free"] = (500, b"")
        with self.assertRaises(ComfyError):
            self.comfy.free()


class TestAvailable(WithFake):
    def test_the_models_on_offer(self) -> None:
        self.assertEqual(self.comfy.available("CheckpointLoaderSimple", "ckpt_name"), ["alpha.safetensors", "beta.safetensors"])

    def test_the_newer_way_of_telling_a_list_of_choices(self) -> None:
        self.fake.combo_style = "modern"
        self.assertEqual(self.comfy.available("CheckpointLoaderSimple", "ckpt_name"), ["alpha.safetensors", "beta.safetensors"])

    def test_the_list_follows_the_server(self) -> None:
        self.fake.models.append("gamma.safetensors")
        self.assertIn("gamma.safetensors", self.comfy.available("CheckpointLoaderSimple", "ckpt_name"))
        self.fake.models.clear()
        self.assertEqual(self.comfy.available("CheckpointLoaderSimple", "ckpt_name"), [])

    def test_a_class_the_server_does_not_have(self) -> None:
        with self.assertRaises(ComfyError) as caught:
            self.comfy.available("NoSuchNode", "x")
        self.assertIn("custom node", str(caught.exception))

    def test_an_input_the_node_does_not_have_or_that_is_not_a_choice(self) -> None:
        with self.assertRaises(ComfyError):
            self.comfy.available("CheckpointLoaderSimple", "nothing")
        with self.assertRaises(ComfyError) as caught:
            self.comfy.available("EmptyLatentImage", "width")
        self.assertIn("not a list of choices", str(caught.exception))

    def test_what_is_not_a_name_is_not_asked(self) -> None:
        for bad in ("", None, "x" * 201):
            with self.assertRaises(ValueError):
                self.comfy.available(bad, "x")  # type: ignore[arg-type]
        self.assertEqual([path for _, path in self.fake.requests if path.startswith("/object_info")], [])

    def test_the_class_is_quoted_in_the_request(self) -> None:
        with self.assertRaises(ComfyError):
            self.comfy.available("a/../../system_stats?x=1", "x")
        self.assertNotIn("/system_stats", [path for _, path in self.fake.requests])

    def test_odd_values_in_the_list(self) -> None:
        body = {"X": {"input": {"required": {"a": [["one", 2, None, "three\x1b[0m", ["nested"]]]}}}}
        self.fake.override["/object_info/X"] = (200, json.dumps(body).encode())
        self.assertEqual(self.comfy.available("X", "a"), ["one", "three [0m"])
        for spec in ("text", [], [5], ["COMBO"], ["COMBO", {"options": "no"}], [None]):
            body["X"]["input"]["required"]["a"] = spec
            self.fake.override["/object_info/X"] = (200, json.dumps(body).encode())
            with self.assertRaises(ComfyError, msg=spec):
                self.comfy.available("X", "a")

    def test_the_optional_inputs_are_looked_at_too(self) -> None:
        body = {"X": {"input": {"required": {}, "optional": {"b": [["x", "y"]]}}}}
        self.fake.override["/object_info/X"] = (200, json.dumps(body).encode())
        self.assertEqual(self.comfy.available("X", "b"), ["x", "y"])

    def test_nonsense(self) -> None:
        for body in ([], {"X": []}, {"X": {"input": []}}, {"X": {"input": {"required": []}}}):
            self.fake.override["/object_info/X"] = (200, json.dumps(body).encode())
            with self.assertRaises(ComfyError, msg=body):
                self.comfy.available("X", "a")


class TestFinished(WithFake):
    def test_only_the_newest_entries_of_the_history_are_read_so_that_a_long_history_does_not_stop_it(self) -> None:
        # A server that is also used from its own page keeps hundreds of entries, each with its workflow: the whole history is more than one answer may be.
        theirs = self.fake.enqueue(workflow("theirs"), client_id="somebody-else", extra={"notes": "x" * 4000})
        self.until(lambda: theirs in self.fake.history)
        with self.fake.lock:
            for number in range(comfy.RECENT_HISTORY + 20):
                self.fake.history[f"theirs-{number}"] = copy.deepcopy(self.fake.history[theirs])
        mine = self.comfy.submit(workflow(), round="r1", project="p", item="i")
        self.comfy.wait(mine)
        size = len(json.dumps(self.fake.history[theirs]))
        small = self.client(max_answer=(comfy.RECENT_HISTORY + 10) * size, client=self.comfy.client)  # the same client, which finished() looks for the jobs of
        with self.assertRaises(ComfyError):
            small._get("/history")  # the whole history is over what is read of one answer
        self.assertEqual(small.finished("r1", "i"), [mine])
        self.assertEqual(small.finished("r1", "other"), [])

    def others_ran(self, count: int, size: int = 0) -> None:
        """Jobs of another client that ended after those of this test, each with size bytes of a graph that came with it."""
        with self.fake.lock:
            for _ in range(count):
                job = f"theirs-{len(self.fake.history)}"
                self.fake.history[job] = {"prompt": [len(self.fake.history), job, {}, {"client_id": "somebody-else", "extra_pnginfo": {"workflow": "x" * size}}, []], "outputs": {}, "status": {"status_str": "success", "completed": True, "messages": []}}

    def history_reads(self) -> int:
        return sum(1 for method, path in self.fake.requests if (method, path) == ("GET", "/history"))

    def test_every_job_of_the_item_among_the_newest_is_given_and_one_pushed_out_of_them_is_not(self) -> None:
        first, second = self.run_job(), self.run_job(workflow(seed=2))
        self.assertEqual(self.comfy.finished("r1", "i"), [first, second])  # an earlier one does not hide a later one
        self.others_ran(comfy.RECENT_HISTORY - 1)
        self.assertEqual(self.comfy.finished("r1", "i"), [second])
        self.others_ran(1)
        self.assertEqual(self.comfy.finished("r1", "i"), [])

    def test_a_server_that_does_not_know_max_items_gives_its_whole_history_in_one_answer(self) -> None:
        self.fake.whole_history = True
        mine = self.run_job()
        self.others_ran(comfy.RECENT_HISTORY * 2)
        before = self.history_reads()
        self.assertEqual(self.comfy.finished("r1", "i"), [mine])
        self.assertEqual(self.history_reads() - before, 1)

    def test_newest_entries_longer_than_an_answer_are_asked_again_fewer(self) -> None:
        self.others_ran(comfy.RECENT_HISTORY, 20_000)
        mine = self.run_job()
        small = self.client(max_answer=15 * 20_000, client=self.comfy.client)  # ten entries fit, fifty do not
        self.assertEqual(small.finished("r1", "i"), [mine])

    def test_one_entry_longer_than_an_answer_is_too_large(self) -> None:
        self.others_ran(1, 50_000)
        small = self.client(max_answer=40_000, client=self.comfy.client)
        with self.assertRaises(comfy.TooLarge):
            small.finished("r1", "i")


class TestTheFake(WithFake):
    """The fake has to keep the habits of the real server that the client relies on: these would fail if it stopped."""

    def test_the_history_gives_its_newest_entries_when_max_items_is_asked(self) -> None:
        jobs = [self.run_job(workflow(seed=seed)) for seed in (1, 2, 3)]
        self.assertEqual(list(json.loads(raw(self.fake, "GET", "/history?max_items=2")[1])), jobs[1:])
        self.assertEqual(list(json.loads(raw(self.fake, "GET", "/history?max_items=5")[1])), jobs)
        self.assertEqual(json.loads(raw(self.fake, "GET", "/history?max_items=0")[1]), {})

    def test_the_real_order_of_the_messages_and_their_fields(self) -> None:
        job = self.run_job()
        status = self.fake.history[job]["status"]
        self.assertEqual([name for name, _ in status["messages"]], ["execution_start", "execution_cached", "execution_success"])
        self.assertEqual((status["status_str"], status["completed"]), ("success", True))
        self.assertEqual(self.fake.history[job]["status"]["messages"][1][1]["nodes"], [])
        for _, data in status["messages"]:
            self.assertEqual(data["prompt_id"], job)
            self.assertIsInstance(data["timestamp"], int)

    def test_the_second_time_the_nodes_are_cached(self) -> None:
        self.run_job()
        job = self.run_job()
        self.assertEqual(self.fake.history[job]["status"]["messages"][1][1]["nodes"], ["1", "2", "3", "4"])
        self.assertTrue(self.comfy.pictures(job), "what a cached output node saved is still reported")

    def test_an_error_has_the_fields_of_the_real_one_and_the_job_is_an_error(self) -> None:
        job = self.run_job_failing()
        status = self.fake.history[job]["status"]
        self.assertEqual([name for name, _ in status["messages"]], ["execution_start", "execution_cached", "execution_error"])
        self.assertEqual((status["status_str"], status["completed"]), ("error", False))
        data = status["messages"][-1][1]
        for key in ("prompt_id", "node_id", "node_type", "executed", "exception_message", "exception_type", "traceback", "current_inputs", "current_outputs", "timestamp"):
            self.assertIn(key, data)
        self.assertEqual(data["executed"], [], "the nodes done before the one that failed")

    def run_job_failing(self) -> str:
        job = self.comfy.submit(workflow(boom="oom"), round="r", project="p", item="i")
        with self.assertRaises(Failed):
            self.comfy.wait(job)
        return job

    def test_an_interrupted_job_is_an_error_with_its_own_message(self) -> None:
        job = self.comfy.submit(holding(), round="r", project="p", item="i")
        self.until(lambda: self.running(job))
        raw(self.fake, "POST", "/interrupt", {})
        self.until(lambda: job in self.fake.history)
        status = self.fake.history[job]["status"]
        self.assertEqual((status["status_str"], status["completed"], status["messages"][-1][0]), ("error", False, "execution_interrupted"))
        self.assertEqual(set(status["messages"][-1][1]) - {"timestamp"}, {"prompt_id", "node_id", "node_type", "executed"})

    def test_an_interrupt_that_nothing_waits_for_is_forgotten_when_the_next_job_starts(self) -> None:
        raw(self.fake, "POST", "/interrupt", {})
        self.assertEqual(self.run_job(), self.fake.executions[-1])

    def test_the_extra_data_and_client_id_come_back_in_the_queue_and_the_history(self) -> None:
        job = self.fake.enqueue(holding(), client_id="c1", extra={"mine": 1})
        self.until(lambda: self.fake.running)
        item = json.loads(raw(self.fake, "GET", "/queue")[1])["queue_running"][0]
        self.assertEqual(len(item), 5)
        self.assertEqual((item[1], item[3]["client_id"], item[3]["mine"]), (job, "c1", 1))
        self.assertIn("create_time", item[3])
        self.fake.gate.set()
        self.until(lambda: job in self.fake.history)
        self.assertEqual(json.loads(raw(self.fake, "GET", f"/history/{job}")[1])[job]["prompt"][3]["client_id"], "c1")

    def test_a_repeated_prompt_id_is_not_noticed(self) -> None:
        for _ in range(2):
            status, _ = self.fake._accept({"prompt": workflow(seed=5), "prompt_id": "same"})
            self.assertEqual(status, 200)
        self.until(lambda: len(self.fake.executions) == 2)

    def test_the_numbers_go_up_and_start_again_after_a_restart(self) -> None:
        one = self.fake._accept({"prompt": workflow(), "prompt_id": "a"})[1]["number"]
        two = self.fake._accept({"prompt": workflow(), "prompt_id": "b"})[1]["number"]
        self.assertEqual((one, two), (0, 1))
        self.fake.restart()
        self.assertEqual(self.fake._accept({"prompt": workflow(), "prompt_id": "c"})[1]["number"], 0)

    def test_a_restart_forgets_everything(self) -> None:
        job = self.run_job()
        self.fake.enqueue(holding())
        self.until(lambda: self.fake.running)
        self.fake.restart()
        self.assertTrue(self.comfy.queue().empty())
        self.assertEqual(json.loads(raw(self.fake, "GET", f"/history/{job}")[1]), {})
        self.assertEqual(self.run_job(workflow(seed=3)), self.fake.executions[-1], "and it works again")

    def test_the_validation_error_has_the_real_shape_and_status(self) -> None:
        status, body = raw(self.fake, "POST", "/prompt", {"prompt": workflow(model="nope")})
        data = json.loads(body)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["type"], "prompt_outputs_failed_validation")
        entry = data["node_errors"]["1"]
        self.assertEqual((entry["class_type"], entry["dependent_outputs"]), ("CheckpointLoaderSimple", ["4"]))
        self.assertEqual(set(entry["errors"][0]), {"type", "message", "details", "extra_info"})
        self.assertEqual(entry["errors"][0]["extra_info"]["input_name"], "ckpt_name")
        status, body = raw(self.fake, "POST", "/prompt", {})
        self.assertEqual((status, json.loads(body)["error"]["type"]), (400, "no_prompt"))

    def test_view_refuses_what_the_real_one_refuses(self) -> None:
        self.fake.put_file("output", "", "x.png", png())
        self.assertEqual(raw(self.fake, "GET", "/view?filename=x.png")[0], 200)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=../x.png")[0], 400)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=/x.png")[0], 400)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=x.png&subfolder=../..")[0], 403)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=x.png&type=weird")[0], 400)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=missing.png")[0], 404)
        self.assertEqual(raw(self.fake, "GET", "/view")[0], 404)
        self.assertEqual(raw(self.fake, "GET", "/view?filename=x.png&type=temp")[0], 404)

    def test_the_save_node_counts_up_and_the_preview_is_temporary(self) -> None:
        self.run_job(workflow("many", seed=1, preview=True))
        self.run_job(workflow("many", seed=2))
        self.assertIn(("output", "", "many_00001_.png"), self.fake.files)
        self.assertIn(("output", "", "many_00002_.png"), self.fake.files)
        self.assertEqual([key[0] for key in self.fake.files if key[2].startswith("ComfyUI_temp_")], ["temp"])

    def test_the_queue_and_history_can_be_cleared(self) -> None:
        self.fake.enqueue(holding())
        self.until(lambda: self.fake.running)
        for seed in range(3):
            self.fake.enqueue(workflow(seed=seed))
        raw(self.fake, "POST", "/queue", {"clear": True})
        self.assertEqual(self.comfy.queue().pending, [])
        done = self.fake.enqueue(workflow(seed=7))
        self.fake.gate.set()
        self.until(lambda: done in self.fake.history)
        raw(self.fake, "POST", "/history", {"delete": [done]})
        self.assertNotIn(done, self.fake.history)
        raw(self.fake, "POST", "/history", {"clear": True})
        self.assertEqual(self.fake.history, {})

    def test_the_description_of_the_server_and_of_a_node(self) -> None:
        stats = json.loads(raw(self.fake, "GET", "/system_stats")[1])
        self.assertEqual({"system", "devices"}, set(stats))
        self.assertTrue({"name", "type", "vram_total", "vram_free"} <= set(stats["devices"][0]))
        info = json.loads(raw(self.fake, "GET", "/object_info/SaveImage")[1])["SaveImage"]
        self.assertTrue(info["output_node"])
        self.assertEqual(json.loads(raw(self.fake, "GET", "/object_info/Unknown")[1]), {})
        self.assertIn("KSampler", json.loads(raw(self.fake, "GET", "/object_info")[1]))

    def test_the_fake_can_be_busy_with_somebody_elses_job(self) -> None:
        other = self.fake.enqueue(holding(), client_id="other")
        mine = self.comfy.submit(workflow(), round="r", project="p", item="i")
        time.sleep(0.05)
        self.assertEqual([job.id for job in self.comfy.queue().pending], [mine])
        self.fake.gate.set()
        self.assertEqual(self.comfy.wait(mine), mine)
        self.assertIn(other, self.fake.history)


if __name__ == "__main__":
    unittest.main()
