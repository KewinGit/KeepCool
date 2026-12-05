"""Generation: the plan, the run after a yes, and the redoing, against the fake ComfyUI."""

import _thread
import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import typing
import unittest
import uuid
from pathlib import Path
from unittest import mock

from keepcool import comfy, formats, generate, inside, parts, pictures, pixel, recipes, rounds, server
from keepcool.comfy import Comfy
from keepcool.generate import GenerateError

from . import fake_comfy
from .fake_comfy import FakeComfy
from .links_for_tests import junction, link, link_folder
from .pictures_for_tests import png
from .test_checks import front_matter
from .test_pixel import GREEN_PNG, Stand

OLD_COMFYUI = "0.3.10"  # a ComfyUI before 0.3.45, which gives a job an id of its own
ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
DOOR = PLUGIN / "kc.py"

#: A node that takes a text and does nothing else, standing in for the encoder of the prompt in the workflow of these tests.
TEXT_NODE = {"required": {"text": ("STRING", {})}, "outputs": ["CONDITIONING"], "output_node": False, "category": "conditioning"}

WORKFLOW = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "alpha.safetensors"}, "_meta": {"title": "checkpoint"}},
    "2": {"class_type": "TextNode", "inputs": {"text": "a picture"}, "_meta": {"title": "prompt"}},
    "3": {"class_type": "TextNode", "inputs": {"text": ""}, "_meta": {"title": "negative"}},
    "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}, "_meta": {"title": "latent"}},
    "5": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "latent_image": ["4", 0], "seed": 0, "steps": 5}, "_meta": {"title": "sampler"}},
    "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": "x"}, "_meta": {"title": "save"}},
}


class Fake(FakeComfy):
    """The fake server, with ways to make a job of an item fail, or the server forget its jobs, as the real one may."""

    def __init__(self) -> None:
        self.explode: "dict[str, list[str | None]]" = {}  # item: what each of its submissions does in turn ("oom", "error", or None for fine)
        self.forget_after: "list[int]" = []  # the Nth submission (from 1) is lost: the server is restarted soon after it took it
        self.taken = 0
        self.waiting_when_taken: "list[int]" = []
        super().__init__()

    def _accept(self, data: dict) -> "tuple[int, dict]":
        item = ((data.get("extra_data") or {}).get("keepcool") or {}).get("item")
        with self.lock:
            self.waiting_when_taken.append(len(self.heap) + len(self.running))
            self.taken += 1
            number = self.taken
        how = self.explode.get(item)
        if how:
            kind = how.pop(0)
            if kind:
                prompt = copy.deepcopy(data["prompt"])
                for node in prompt.values():
                    if node["class_type"] == "KSampler":
                        node.clear()
                        node.update(class_type="Explode", inputs={"how": kind})
                data = {**data, "prompt": prompt}
        answer = super()._accept(data)
        if number in self.forget_after:
            threading.Timer(0.05, self.restart).start()
        return answer

    def made(self, item: str) -> int:
        """How many times a job of this item ended well."""
        return sum(1 for entry in list(self.history.values()) if entry["status"]["status_str"] == "success" and (entry["prompt"][3].get("keepcool") or {}).get("item") == item)  # the jobs of other clients have no item

    def asked_for(self) -> "list[str]":
        return [entry["prompt"][3]["keepcool"]["item"] for entry in sorted(self.history.values(), key=lambda entry: entry["prompt"][0])]

    def holds(self, job: str) -> bool:
        """Whether the job with this id is waiting or running: one that a client is still sending is not, until the server has read it."""
        with self.lock:
            return any(entry[1] == job for entry in (*self.heap, *self.running.values()))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.project, self.home = base / "game", base / "home"
        (self.project / "keepcool").mkdir(parents=True)
        self.home.mkdir()
        patch = mock.patch.dict(fake_comfy.NODES, {"TextNode": TEXT_NODE})
        patch.start()
        self.addCleanup(patch.stop)
        self.fake = Fake()
        self.addCleanup(self.fake.stop)
        self.started = False
        self.down_s = 2.0
        self.client_options: "dict[str, object]" = {}  # more settings of the client of the server, for a test
        self.said: "list[str]" = []
        for target, effect in (
            ("keepcool.generate.server.ensure", self.ensure),
            ("keepcool.generate.server.wait_until_free", lambda *args, **options: self.free),
            ("keepcool.generate.server.stop", lambda *args, **options: self.stopped.append(args) or {"stopped": True}),
        ):
            patcher = mock.patch(target, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.free = {"free": True, "known": False, "waited_s": 0.0, "why": None, "load": None}
        self.stopped: "list[tuple]" = []
        self.put("styles", "flat", {"prompt": "flat colours", "negative": "photo"}, "style")
        self.put("workflows", "fake", WORKFLOW)
        self.recipe()

    def ensure(self, home: "str | Path | None" = None, **options: object) -> "tuple[Comfy, bool]":
        return Comfy(self.fake.address, poll_s=0.02, settle_s=0.05, lost_polls=2, lost_s=0.2, down_s=self.down_s, request_s=5, **self.client_options), self.started

    def put(self, folder: str, name: str, document: dict, kind: "str | None" = None) -> Path:
        path = self.project / "keepcool" / folder / f"{name}.json"
        if kind:
            formats.write(path, kind, document)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document, indent=2), encoding="utf-8")
        return path

    def recipe(self, **changes: object) -> Path:
        document = {
            "family": "potions",
            "style": "flat",
            "workflow": "fake",
            "subjects": [{"name": "red potion", "prompt": "a red potion"}, {"name": "blue potion", "prompt": "a blue potion"}],
            "seeds": [1, 2],
            "parameters": {"width": 512, "height": 512, "steps": 5, "checkpoint": "alpha.safetensors"},
        }
        return self.put("recipes", "potions", {**document, **changes}, "recipe")

    def rule(self, identifier: str, **acts: object) -> dict:
        return {"id": identifier, "text": f"rule {identifier}", "defect": f"defect {identifier}", "state": "active", "origin": "note", "scope": {"level": "project"}, "acts": {"as": "prompt", **acts}, "created": "2026-01-31T09:00:00Z", "history": []}

    def plan(self, **options: object) -> dict:
        options.setdefault("home", self.home)
        return generate.plan(self.project, "potions", **options)  # type: ignore[arg-type]

    def run_it(self, made: dict, **options: object) -> dict:
        options.setdefault("home", self.home)
        options.setdefault("say", self.said.append)
        return generate.run(self.project, made["id"], made["images"], **options)  # type: ignore[arg-type]

    def drawn(self, **options: object) -> "tuple[dict, dict]":
        """A plan and its run, ending well."""
        made = self.plan()
        result = self.run_it(made, **options)
        self.assertFalse(result["stopped"], result)
        return made, result

    def redo_it(self, round_name: str, redone: dict, **options: object) -> dict:
        options.setdefault("home", self.home)
        options.setdefault("say", self.said.append)
        return generate.redo(self.project, round_name, redone, **options)  # type: ignore[arg-type]

    def _stopped_after_the_round(self, made: dict) -> None:
        """The state as a run that stopped between making the round and saving the state would have left it."""
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        state = formats.read(path, "run")
        one = state["passes"][0]
        one.update(state="running")
        for name in ("round", "finished"):
            one.pop(name, None)
        formats.write(path, "run", state)

    def state(self, made: dict) -> dict:
        return formats.read(self.project / "keepcool" / "generated" / made["id"] / "state.json", "run")

    def round(self, name: str) -> dict:
        return rounds.read(self.project / "keepcool" / "rounds" / name)

    def refused(self, call: "object", *words: str) -> str:
        with self.assertRaises(GenerateError) as caught:
            call()  # type: ignore[operator]
        for word in words:
            self.assertIn(word, str(caught.exception))
        return str(caught.exception)


class Planning(Case):
    def test_it_says_what_would_be_drawn_and_writes_it_where_the_project_keeps_generated_things(self) -> None:
        made = self.plan(label="first try")
        self.assertEqual((made["images"], made["at_most"], made["subjects"], made["family"], made["kind"], made["label"]), (4, 12, ["red potion", "blue potion"], "potions", "choose", "first try"))
        self.assertEqual(made["missing"], {"count": 2, "subjects": ["red potion", "blue potion"]})
        self.assertEqual(made["changes"]["new"], ["red potion", "blue potion"])
        self.assertEqual([job["item"] for job in made["jobs"]], ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"])
        written = self.project / "keepcool" / "generated" / made["id"] / "plan.json"
        self.assertEqual(made["path"], str(written))
        again = formats.read(written, "plan")
        self.assertEqual((again["images"], again["digest"], again["jobs"][0]["prompt"]), (4, made["digest"], "flat colours, a red potion"))

    def test_the_time_is_unknown_until_pictures_of_that_workflow_and_size_took_some(self) -> None:
        self.assertEqual(self.plan()["estimate"], {"seconds_per_image": None, "samples": 0, "total_s": None, "at_most_s": None})
        self.fake.delay = 0.05
        self.drawn()
        later = self.plan(include_approved=True)["estimate"]
        self.assertEqual(later["samples"], 4)
        self.assertGreater(later["seconds_per_image"], 0)
        self.assertAlmostEqual(later["total_s"], later["seconds_per_image"] * 4, delta=0.05)
        self.assertAlmostEqual(later["at_most_s"], later["seconds_per_image"] * 12, delta=0.1)

    def test_a_picture_of_another_size_is_not_a_sample_for_this_one(self) -> None:
        self.drawn()
        self.recipe(parameters={"width": 768, "height": 512, "steps": 5, "checkpoint": "alpha.safetensors"})
        self.assertIsNone(self.plan(include_approved=True)["estimate"]["seconds_per_image"])

    def test_the_subjects_that_have_an_approved_picture_are_left_out_unless_asked_for(self) -> None:
        formats.write(
            self.project / "keepcool" / "registry.json",
            "registry",
            {"approved": [{"id": "potions/red-potion", "family": "potions", "subject": "red potion", "type": "image", "round": "potions-01", "item": "red-potion-1", "files": {"file": "a.png"}, "origin": {"from": "folder"}, "approved": "2026-01-31T09:30:00Z"}]},
        )
        self.assertEqual(self.plan()["subjects"], ["blue potion"])
        self.assertEqual(self.plan(include_approved=True)["images"], 4)
        self.assertEqual(self.plan(subjects=["red potion"], include_approved=True)["images"], 2)

    def test_with_nothing_to_draw_there_is_no_plan(self) -> None:
        formats.write(
            self.project / "keepcool" / "registry.json",
            "registry",
            {"approved": [{"id": f"potions/{name}", "family": "potions", "subject": f"{name} potion", "type": "image", "round": "potions-01", "item": f"{name}-potion-1", "files": {"file": "a.png"}, "origin": {"from": "folder"}, "approved": "2026-01-31T09:30:00Z"} for name in ("red", "blue")]},
        )
        self.refused(self.plan, "nothing to draw", "--all")
        self.assertFalse((self.project / "keepcool" / "generated").exists())

    def test_the_rules_that_add_words_are_listed_with_the_subjects_they_touch(self) -> None:
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [self.rule("r-001", prompt="sharp edges", negative="blur")]})
        made = self.plan()
        self.assertEqual(made["rules"], [{"id": "r-001", "scope": {"level": "project"}, "prompt": "sharp edges", "negative": "blur", "subjects": ["red potion", "blue potion"]}])

    def test_models_that_this_machine_lacks_are_listed(self) -> None:
        report = {"models": [{"file": "alpha.safetensors", "state": "missing", "bytes": 100, "to_download": 100, "can_download": True}], "notes": []}
        with mock.patch("keepcool.generate.models.report", return_value=report):
            found = self.plan()["models"]
        self.assertEqual((found["needed"], found["unlisted"], [each["file"] for each in found["missing"]]), (["alpha.safetensors"], [], ["alpha.safetensors"]))
        with mock.patch("keepcool.generate.models.report", return_value={"models": [], "notes": []}):
            self.assertEqual(self.plan()["models"]["unlisted"], ["alpha.safetensors"])

    def test_models_that_cannot_be_looked_at_are_a_note_and_not_a_failure(self) -> None:
        found = self.plan()["models"]  # this machine has no models folder written down
        self.assertEqual(found["missing"], [])
        self.assertIn("could not be looked at", found["notes"][0])

    def test_nothing_is_asked_of_a_server(self) -> None:
        self.plan()
        self.assertEqual(self.fake.requests, [])

    def test_a_kind_that_is_not_one_and_a_label_that_is_not_words_are_refused(self) -> None:
        self.refused(lambda: self.plan(kind="dance"), '"dance"', "explore, choose, verdict")
        self.refused(lambda: self.plan(label=" "), "label")
        self.refused(lambda: self.plan(label="x" * 300), "label")

    def test_a_subject_the_recipe_does_not_have_is_told(self) -> None:
        with self.assertRaises(recipes.RecipeError):
            self.plan(subjects=["green potion"])

    def test_two_plans_are_two_folders(self) -> None:
        self.assertNotEqual(self.plan()["id"], self.plan()["id"])

    def test_the_plan_that_is_printed_has_the_jobs_short_and_the_file_has_them_whole(self) -> None:
        made = self.plan()
        self.assertEqual(made["jobs"][0], {"item": "red-potion-1", "subject": "red potion", "seed": 1})
        self.assertIn("workflow", generate.read_plan(self.project, made["id"])["jobs"][0])

    def test_the_folder_is_out_of_git_once_the_project_is_set_up(self) -> None:
        from keepcool import setup

        setup.create(self.project, home=self.home)
        made = self.plan()
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        for name in ("plan.json", "state.json", "pass-1/a.png"):
            done = subprocess.run(["git", "check-ignore", "-q", f"keepcool/generated/{made['id']}/{name}"], cwd=self.project, check=False)
            self.assertEqual(done.returncode, 0, name)


class Running(Case):
    def test_a_whole_turn_draws_the_plan_and_makes_the_round(self) -> None:
        self.fake.delay = 0.02  # so that the time a picture took is more than the moment that a look takes
        made = self.plan(label="first try")
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"], result["asked"], result["failed"], result["round"], result["pass"]), (False, 4, 4, [], "potions-01", 1))
        document = self.round("potions-01")
        self.assertEqual((document["kind"], document["family"], document["label"], [item["id"] for item in document["items"]]), ("choose", "potions", "first try", ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"]))
        first = document["items"][0]
        origin = first["origin"]
        self.assertEqual((origin["plan"], origin["comfyui"], origin["subject"], origin["seed"], origin["recipe"]["name"], origin["workflow"]["name"]), (made["id"], "0.4.2", "red potion", 1, "potions", "fake"))
        self.assertGreater(origin["seconds"], 0)
        self.assertEqual(origin["prompt"], "flat colours, a red potion")
        self.assertTrue((self.project / "keepcool" / "rounds" / "potions-01" / first["file"]).is_file())
        folder = self.project / "keepcool" / "generated" / made["id"]
        sources = formats.read(folder / "pass-1" / "sources.json", "sources")
        self.assertEqual((sources["plan"], len(sources["items"]), sources["items"][0]["origin"]["plan"]), (made["id"], 4, made["id"]))
        self.assertEqual(len(list((folder / "pass-1").glob("*.png"))), 4)
        self.assertEqual((self.state(made)["passes"][0]["state"], self.state(made)["passes"][0]["round"], "runner" in self.state(made)), ("done", "potions-01", False))
        self.assertEqual(len(self.said), 4 + 1, self.said)  # one line for each picture, and what was done about the server

    def test_the_jobs_carry_the_name_of_the_plan_and_the_label(self) -> None:
        made = self.plan(label="first try")
        self.run_it(made)
        names = {entry["prompt"][3]["keepcool"]["round"] for entry in self.fake.history.values()}
        self.assertEqual(names, {f"{made['id']} first try"})
        clients = {entry["prompt"][3]["client_id"] for entry in self.fake.history.values()}
        self.assertEqual(len(clients), 1)
        self.assertTrue(next(iter(clients)).startswith("keepcool-" + generate._client_name(made["id"]) + "-"))

    def test_the_jobs_go_one_at_a_time(self) -> None:
        self.drawn()
        self.assertEqual(max(self.fake.waiting_when_taken), 0, "a job was sent while another was still there")

    def test_a_number_that_is_not_the_one_in_the_plan_is_refused_and_nothing_is_sent(self) -> None:
        made = self.plan()
        for images in (3, 5, 12, 0, True):
            with self.subTest(images=images):
                self.refused(lambda: generate.run(self.project, made["id"], images, home=self.home), "4 images", "at most 12", "--images 4")
        self.assertEqual((self.fake.requests, self.fake.executions), ([], []))
        self.assertFalse((self.project / "keepcool" / "generated" / made["id"] / "state.json").exists())

    def test_a_plan_that_is_not_true_any_more_is_refused_and_says_what_changed(self) -> None:
        cases = {
            "the recipe": lambda: self.recipe(seeds=[1, 3]),
            "the pictures themselves": lambda: self.recipe(subjects=[{"name": "red potion", "prompt": "a very red potion"}, {"name": "blue potion", "prompt": "a blue potion"}]),
            "a style": lambda: self.put("styles", "flat", {"prompt": "flat colours, bold", "negative": "photo"}, "style"),
            "the workflow": lambda: self.put("workflows", "fake", {**WORKFLOW, "5": {**WORKFLOW["5"], "inputs": {**WORKFLOW["5"]["inputs"], "steps": 9}}}),
            "the rules that add words": lambda: formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [self.rule("r-001", prompt="sharp")]}),
        }
        files = {name: self.project / "keepcool" / folder for name, folder in (("recipe", "recipes/potions.json"), ("style", "styles/flat.json"), ("workflow", "workflows/fake.json"), ("rules", "rules.json"))}
        for words, change in cases.items():
            with self.subTest(changed=words):
                before = {name: path.read_bytes() if path.exists() else None for name, path in files.items()}
                made = self.plan()
                change()
                self.refused(lambda: self.run_it(made), "not what would be drawn now", words, "make a new plan")
                self.assertEqual(self.fake.requests, [])
                for name, path in files.items():  # the next case starts from what the first started from
                    if before[name] is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(before[name])

    def test_a_recipe_that_is_gone_makes_the_plan_untrue_too(self) -> None:
        made = self.plan()
        (self.project / "keepcool" / "recipes" / "potions.json").unlink()
        self.refused(lambda: self.run_it(made), "not what would be drawn now", "no recipe")

    def test_models_that_the_server_lacks_stop_the_run_before_any_job(self) -> None:
        made = self.plan()
        self.fake.models = ["beta.safetensors"]
        self.refused(lambda: self.run_it(made), "alpha.safetensors", "beta.safetensors")
        self.assertEqual(self.fake.executions, [])

    def test_the_server_that_this_run_started_is_told(self) -> None:
        self.started = True
        _, result = self.drawn()
        self.assertEqual(result["server"]["started_by_this_run"], True)
        self.assertIn("was not running", self.said[0])
        self.said.clear()
        self.started = False
        self.drawn()
        self.assertIn("is running already", self.said[0])

    def test_the_card_is_waited_for_before_each_picture_and_a_card_that_stays_busy_ends_the_run_with_what_there_is(self) -> None:
        made = self.plan()
        seen = []
        busy = {"free": False, "known": True, "waited_s": 600.0, "why": "the card is working at 90%", "load": None}

        def card(home: object = None, **options: object) -> dict:
            seen.append(home)
            return self.free if len(seen) <= 2 else busy

        with mock.patch("keepcool.generate.server.wait_until_free", side_effect=card):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"], result["waiting"], result["round"]), (True, 2, 2, None))
        self.assertIn("graphics card stayed busy", result["why"])
        self.assertIn("working at 90%", result["why"])
        self.assertEqual(seen, [self.home] * 3)
        self.assertIn("--plan " + made["id"], result["to_go_on"])
        self.assertEqual(self.state(made)["passes"][0]["state"], "stopped")

    def test_a_pause_is_made_between_two_pictures_and_not_after_the_last(self) -> None:
        made = self.plan(subjects=["red potion"])
        began = time.monotonic()
        result = self.run_it(made, pause_s=0.3)
        self.assertGreaterEqual(time.monotonic() - began, 0.3)
        self.assertEqual(sum("waiting 0.3 seconds" in line for line in self.said), 1)
        self.assertEqual(result["made"], 2)
        self.refused(lambda: self.run_it(self.plan(), pause_s=-1), "pause")

    def test_two_of_our_jobs_waiting_hold_the_next_back(self) -> None:
        made = self.plan(subjects=["red potion"])
        client = generate._client_name(made["id"])
        for _ in range(3):  # one runs, two wait: the gate holds them
            self.fake.enqueue({"1": {"class_type": "Hold", "inputs": {}}}, client_id=f"keepcool-{client}-left", extra={"keepcool": {"round": "before", "project": "p", "item": "x"}})
        with mock.patch.object(generate, "ROOM_POLL_S", 0.05):
            worker = threading.Thread(target=lambda: self.run_it(made))
            worker.start()
            time.sleep(0.5)
            sent = [path for method, path in self.fake.requests if (method, path) == ("POST", "/prompt")]
            self.assertEqual(sent, [], "the run sent a job with two of ours waiting")  # the three that wait were put in the queue without HTTP
            self.fake.gate.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.fake.made("red-potion-1"), 1)

    def test_a_job_that_fails_is_told_with_its_reason_and_the_others_go_on(self) -> None:
        self.fake.explode["red-potion-2"] = ["error"]
        made = self.plan()
        result = self.run_it(made)
        self.assertEqual((result["made"], result["round"], [each["item"] for each in result["failed"]]), (3, "potions-01", ["red-potion-2"]))
        self.assertIn("did not like its input", result["failed"][0]["reason"])
        self.assertEqual([item["id"] for item in self.round("potions-01")["items"]], ["red-potion-1", "blue-potion-1", "blue-potion-2"])
        self.assertTrue(any("red-potion-2 failed" in line for line in self.said))
        self.assertEqual([each["state"] for each in self.state(made)["passes"][0]["items"]], ["done", "failed", "done", "done"])

    def test_a_workflow_that_the_server_refuses_fails_each_job_with_its_words_and_makes_no_round(self) -> None:
        self.fake.refuse = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation", "details": "", "extra_info": {}}, "node_errors": {}}
        result = self.run_it(self.plan(subjects=["red potion"]))
        self.assertEqual((result["stopped"], result["round"], result["made"], len(result["failed"])), (True, None, 0, 2))
        self.assertIn("did not accept the workflow", result["failed"][0]["reason"])

    def test_out_of_memory_frees_the_memory_once_and_tries_that_job_again(self) -> None:
        self.fake.explode["red-potion-1"] = ["oom", None]
        made, result = self.drawn()
        self.assertEqual((result["made"], result["failed"]), (4, []))
        self.assertEqual(len(self.fake.free_calls), 1)
        self.assertEqual(self.fake.made("red-potion-1"), 1)
        self.assertTrue(any("ran out" in line for line in self.said))

    def test_out_of_memory_twice_is_told(self) -> None:
        self.fake.explode["red-potion-1"] = ["oom", "oom"]
        result = self.run_it(self.plan())
        self.assertEqual(len(self.fake.free_calls), 1, "the memory is freed once, not each time")
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]]), (3, ["red-potion-1"]))
        self.assertIn("video memory", result["failed"][0]["reason"])

    def test_a_job_the_server_lost_is_not_sent_again_and_the_others_go_on(self) -> None:
        self.fake.delay = 0.1
        self.fake.forget_after = [2]
        made, result = self.drawn()
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]], result["not_had"]), (3, ["red-potion-2"], ["red-potion-2"]))
        self.assertIn("output folder", result["failed"][0]["reason"])
        self.assertIn("new plan", result["failed"][0]["reason"])
        self.assertEqual([each["attempts"] for each in self.state(made)["passes"][0]["items"]], [1, 1, 1, 1], "every job was sent once")  # the server forgot its history, so only the state knows

    def test_jobs_that_the_server_lost_one_after_the_other_are_all_told(self) -> None:
        self.fake.delay = 0.1
        self.fake.forget_after = [1, 2]
        result = self.run_it(self.plan(subjects=["red potion"]))
        self.assertEqual((result["stopped"], result["made"], result["not_had"], self.fake.taken), (True, 0, ["red-potion-1", "red-potion-2"], 2))

    def test_a_server_that_stops_answering_ends_the_run_and_keeps_the_state(self) -> None:
        made = self.plan()
        first = {"done": False}

        def say(line: str) -> None:
            self.said.append(line)
            if "1 of 4" in line and not first["done"]:
                first["done"] = True
                self.fake.stop()

        self.down_s = 0.3
        result = self.run_it(made, say=say)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["made"], 1)
        self.assertEqual(self.state(made)["passes"][0]["items"][0]["state"], "done")

    def test_all_that_failed_makes_no_round_and_a_new_run_tries_the_failed_ones_again(self) -> None:
        for item in ("red-potion-1", "red-potion-2"):
            self.fake.explode[item] = ["error"]
        made = self.plan(subjects=["red potion"])
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["round"], result["made"], len(result["failed"])), (True, None, 0, 2))
        self.assertEqual(self.state(made)["passes"][0]["state"], "stopped")
        self.assertFalse((self.project / "keepcool" / "rounds").exists() and any((self.project / "keepcool" / "rounds").iterdir()))
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["round"], later["made"], later["resumed"]), (False, "potions-01", 2, True))

    def test_a_run_that_is_done_is_told_so_and_makes_nothing_again(self) -> None:
        made, result = self.drawn()
        before = len(self.fake.executions)
        again = self.run_it(made)
        self.assertEqual((again["already_done"], again["round"], again["made"]), (True, "potions-01", 4))
        self.assertEqual(len(self.fake.executions), before)
        self.assertEqual(len(list((self.project / "keepcool" / "rounds").iterdir())), 1)

    def test_a_round_that_could_not_be_made_leaves_the_pictures_and_is_tried_again_by_the_next_run(self) -> None:
        made = self.plan(subjects=["red potion"])
        with mock.patch("keepcool.generate.rounds.create", side_effect=rounds.RoundError("no luck")):
            self.refused(lambda: self.run_it(made), "no luck", "again")
        self.assertEqual(self.state(made)["passes"][0]["state"], "stopped")
        before = len(self.fake.executions)
        result = self.run_it(made)
        self.assertEqual((result["round"], len(self.fake.executions)), ("potions-01", before))


class PixelArt(Case):
    """The pixel art chain as a part of drawing: the picture that is drawn stays as the large one, and the round has the small one."""

    ON = {"size": {"height": 2}, "steps": {"reduce": {"method": "dominant"}}}

    def setUp(self) -> None:
        super().setUp()
        self.stand = Stand(self.home)
        patch = mock.patch.object(pixel, "_run", self.stand)
        patch.start()
        self.addCleanup(patch.stop)
        self.environment()
        self.style(pixel=self.ON)

    def environment(self) -> None:
        formats.write(self.home / "config.json", "machine", {"pixel": {"python": str(self.home / "python")}})

    def style(self, **more: object) -> None:
        self.put("styles", "flat", {"prompt": "flat colours", "negative": "photo", **more}, "style")

    def items(self, name: str) -> "dict[str, dict]":
        return {item["id"]: item for item in self.round(name)["items"]}

    def test_the_small_picture_is_the_file_of_the_item_and_the_drawn_one_is_kept_as_its_large_one(self) -> None:
        made, result = self.drawn()
        self.assertEqual(result["pixel"], {"made": 4, "refused": [], "warnings": []})
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        for item in self.round("potions-01")["items"]:
            self.assertEqual((folder / item["file"]).read_bytes(), GREEN_PNG)
            self.assertNotEqual((folder / item["large"]).read_bytes(), GREEN_PNG)
            self.assertEqual(item["origin"]["pixel"], {"method": "dominant", "steps": ["reduce"], "settings": pixel.settings_digest(self.ON, "potions"), "numbers": {"reduce": {"did": True}}, "used": self.ON})
        pass_folder = self.project / "keepcool" / "generated" / made["id"] / "pass-1"
        self.assertEqual(len(list((pass_folder / "small").glob("*.png"))), 4)
        self.assertEqual(len(list(pass_folder.glob("*.png"))), 4)  # the drawn ones are where they were
        self.assertEqual(len(self.stand.jobs), 1)  # once for the pass, not once for each picture
        self.assertEqual(len(self.stand.jobs[0]["pictures"]), 4)
        plan_folder = pass_folder.parent
        by_id = {item["id"]: item for item in self.round("potions-01")["items"]}
        for each in self.state(made)["passes"][0]["items"]:
            self.assertTrue(each["small"].startswith("pass-1/small/"))
            self.assertEqual((folder / by_id[each["item"]]["large"]).read_bytes(), (plan_folder / each["file"]).read_bytes())
            self.assertEqual((folder / by_id[each["item"]]["file"]).read_bytes(), (plan_folder / each["small"]).read_bytes())

    def test_a_small_folder_that_is_a_junction_is_not_written_through_and_the_pictures_stay_as_drawn(self) -> None:
        outside = self.project.parent / "elsewhere"
        outside.mkdir()
        made = self.plan()
        junction(outside, self.project / "keepcool" / "generated" / made["id"] / "pass-1" / "small")
        result = self.run_it(made)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(len(result["pixel"]["refused"]), 4)
        self.assertEqual(result["made"], 4)

    def test_the_chain_runs_after_the_last_picture_is_drawn_and_before_the_round_is_made(self) -> None:
        order: "list[str]" = []
        real = rounds.create
        self.stand.on_job = lambda: order.append(f"chain after {len(self.fake.history)} drawn")
        with mock.patch("keepcool.generate.rounds.create", side_effect=lambda *a, **k: order.append("round") or real(*a, **k)):
            self.drawn()
        self.assertEqual(order, ["chain after 4 drawn", "round"])

    def test_the_server_that_this_run_started_is_stopped_before_the_chain_runs(self) -> None:
        self.started = True
        self.stand.on_job = lambda: self.assertEqual(len(self.stopped), 1)
        made, result = self.drawn(keep_server=False)
        self.assertEqual((len(self.stand.jobs), result["server"]["stopped"]), (1, True))

    def test_with_nothing_on_nothing_is_changed(self) -> None:
        for pixel_settings in ({}, {"size": {"height": 2}}, {"size": {"height": 2}, "steps": {"reduce": False}}):
            with self.subTest(pixel_settings):
                self.style(**({"pixel": pixel_settings} if pixel_settings else {}))
                folder = self.project / "keepcool" / "rounds"
                shutil.rmtree(folder, ignore_errors=True)
                shutil.rmtree(self.project / "keepcool" / "generated", ignore_errors=True)
                made, result = self.drawn()
                self.assertNotIn("pixel", result)
                for item in self.round(result["round"])["items"]:
                    self.assertNotIn("large", item)
                    self.assertNotIn("pixel", item["origin"])
        self.assertEqual(self.stand.jobs, [])

    def test_a_picture_that_the_chain_refuses_goes_in_as_it_was_drawn_and_the_result_says_so(self) -> None:
        self.stand.refuse = {"keepcool-red-potion-2_00001_.png"}
        made, result = self.drawn()
        self.assertEqual(result["pixel"]["made"], 3)
        self.assertEqual(result["pixel"]["refused"], [{"item": "red-potion-2", "why": "no grid here"}])
        self.assertTrue(any("keepcool-red-potion-2_00001_.png" in text and "no grid here" in text for text in result["pixel"]["warnings"]), result["pixel"])
        items = self.items(result["round"])
        self.assertNotIn("large", items["red-potion-2"])
        self.assertNotIn("pixel", items["red-potion-2"]["origin"])
        self.assertNotEqual((self.project / "keepcool" / "rounds" / "potions-01" / items["red-potion-2"]["file"]).read_bytes(), GREEN_PNG)
        self.assertIn("large", items["red-potion-1"])

    def test_the_warnings_of_the_chain_are_in_the_result(self) -> None:
        self.stand.warnings = {"keepcool-red-potion-1_00001_.png": ["two pieces"]}
        made, result = self.drawn()
        self.assertIn("keepcool-red-potion-1_00001_.png: two pieces", result["pixel"]["warnings"])

    def test_a_chain_that_fails_as_a_whole_does_not_lose_the_pictures(self) -> None:
        with mock.patch("keepcool.generate.pixel.process", side_effect=pixel.PixelError("the program broke")):
            made, result = self.drawn()
        self.assertEqual((result["round"], result["made"], result["pixel"]["made"]), ("potions-01", 4, 0))
        self.assertEqual(sorted(entry["item"] for entry in result["pixel"]["refused"]), ["blue-potion-1", "blue-potion-2", "red-potion-1", "red-potion-2"])
        self.assertIn("the program broke", result["pixel"]["refused"][0]["why"])
        self.assertTrue(all("large" not in item for item in self.round("potions-01")["items"]))

    def test_a_plan_says_that_the_environment_is_missing_and_the_round_is_still_made_with_one_clear_message(self) -> None:
        (self.home / "config.json").unlink()
        made = self.plan()
        self.assertTrue(any("pixel art is on" in note and "python kc.py pixel setup" in note for note in made["notes"]), made["notes"])
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"], result["round"]), (False, 4, "potions-01"))
        self.assertEqual((result["pixel"]["made"], result["pixel"]["refused"]), (0, []))
        self.assertEqual(len(result["pixel"]["warnings"]), 1)
        self.assertIn("pixel setup", result["pixel"]["warnings"][0])
        self.assertTrue(all("large" not in item for item in self.round("potions-01")["items"]))

    def test_a_plan_with_the_environment_ready_has_no_such_note(self) -> None:
        self.assertFalse(any("environment" in note for note in self.plan()["notes"]))

    def test_a_command_of_the_project_that_nobody_approved_does_not_run_and_the_pictures_are_kept(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"tiny": {"run": [sys.executable, "-c", "pass"]}}})
        self.style(pixel={"size": {"height": 2}, "steps": {"background": {"command": "tiny"}, "reduce": {}}})
        made, result = self.drawn()
        self.assertEqual(result["pixel"]["made"], 0)
        self.assertIn("not been approved", result["pixel"]["refused"][0]["why"])
        self.assertEqual(result["made"], 4)
        self.assertEqual(self.stand.jobs, [])

    def test_a_yes_given_to_a_plan_does_not_hold_after_the_pixel_settings_changed(self) -> None:
        made = self.plan()
        self.style(pixel={**self.ON, "size": {"height": 3}})
        message = self.refused(lambda: self.run_it(made), "pixel art")
        self.assertIn("make a new plan", message)
        self.assertEqual(len(self.fake.executions), 0)

    def test_nor_after_the_chain_was_turned_on_or_off_or_another_method_was_chosen(self) -> None:
        self.style()
        made = self.plan()
        self.style(pixel=self.ON)
        self.refused(lambda: self.run_it(made), "pixel art")
        self.style(pixel={**self.ON, "methods": {"default": "average"}})
        again = self.plan()
        self.style(pixel={**self.ON, "methods": {"default": "dominant"}})
        self.refused(lambda: self.run_it(again), "pixel art")

    def test_the_settings_of_a_recipe_count_too(self) -> None:
        self.style()
        self.recipe(pixel=self.ON)
        made, result = self.drawn()
        self.assertEqual(result["pixel"]["made"], 4)

    def test_a_plan_made_before_the_pixel_art_was_there_still_reads_and_runs(self) -> None:
        self.style()
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "plan.json"
        document = formats.read(path, "plan")
        parts = {name: value for name, value in document["digests"].items() if name != "pixel"}
        formats.write(path, "plan", {**document, "digests": parts, "digest": generate._digest(parts)})
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (False, 4))
        self.assertNotIn("pixel", result)

    def test_such_a_plan_does_not_hold_if_the_chain_is_on_now(self) -> None:
        self.style()
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "plan.json"
        document = formats.read(path, "plan")
        parts = {name: value for name, value in document["digests"].items() if name != "pixel"}
        formats.write(path, "plan", {**document, "digests": parts, "digest": generate._digest(parts)})
        self.style(pixel=self.ON)
        self.refused(lambda: self.run_it(made), "pixel art")

    def test_a_run_that_stopped_after_the_chain_goes_on_without_making_the_small_pictures_again(self) -> None:
        made = self.plan(subjects=["red potion"])
        with mock.patch("keepcool.generate.rounds.create", side_effect=rounds.RoundError("no luck")):
            self.refused(lambda: self.run_it(made), "no luck")
        self.assertEqual(len(self.stand.jobs), 1)
        before = len(self.fake.executions)
        result = self.run_it(made)
        self.assertEqual((result["round"], len(self.fake.executions), len(self.stand.jobs)), ("potions-01", before, 1))
        self.assertEqual(result["pixel"]["made"], 2)
        for item in self.round("potions-01")["items"]:
            self.assertIn("large", item)

    def test_a_run_that_stopped_before_the_chain_ran_makes_it_when_it_goes_on(self) -> None:
        self.fake.explode["red-potion-2"] = ["error"]
        made = self.plan(subjects=["red potion"])
        result = self.run_it(made)
        self.assertEqual((result["made"], len(result["failed"])), (1, 1))
        self.assertEqual(result["pixel"]["made"], 1)
        self.assertIn("large", self.round("potions-01")["items"][0])

    def test_redoing_passes_the_redone_item_through_the_chain_and_keeps_the_others_as_they_were(self) -> None:
        made, first = self.drawn()
        old = self.items(first["round"])
        self.stand.jobs.clear()
        result = self.redo_it(first["round"], {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((result["round"], result["pixel"]["made"]), ("potions-02", 1))
        self.assertEqual(len(self.stand.jobs), 1)
        self.assertEqual(len(self.stand.jobs[0]["pictures"]), 1)
        new = self.items("potions-02")
        base_old, base_new = self.project / "keepcool" / "rounds" / first["round"], self.project / "keepcool" / "rounds" / "potions-02"
        for kept in ("red-potion-2", "blue-potion-1", "blue-potion-2"):
            self.assertEqual((base_new / new[kept]["file"]).read_bytes(), (base_old / old[kept]["file"]).read_bytes())
            self.assertEqual((base_new / new[kept]["large"]).read_bytes(), (base_old / old[kept]["large"]).read_bytes(), kept)
            self.assertEqual(new[kept]["origin"]["pixel"], old[kept]["origin"]["pixel"])
        redone = new["red-potion-1"]
        self.assertEqual((base_new / redone["file"]).read_bytes(), GREEN_PNG)
        self.assertNotEqual((base_new / redone["large"]).read_bytes(), (base_old / old["red-potion-1"]["large"]).read_bytes())
        self.assertEqual(redone["origin"]["pixel"]["steps"], ["reduce"])
        self.assertEqual(redone["origin"]["pass"], 2)

    def test_a_redone_item_that_the_chain_refuses_has_no_large_picture_of_the_old_one(self) -> None:
        made, first = self.drawn()
        self.stand.refuse = {"keepcool-red-potion-1_00002_.png"}
        result = self.redo_it(first["round"], {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual([entry["item"] for entry in result["pixel"]["refused"]], ["red-potion-1"])
        again = self.items("potions-02")["red-potion-1"]
        self.assertNotIn("large", again)
        self.assertNotEqual((self.project / "keepcool" / "rounds" / "potions-02" / again["file"]).read_bytes(), GREEN_PNG)

    def test_the_state_of_a_run_says_the_small_picture_as_a_path_inside_the_folder_of_the_plan(self) -> None:
        made, result = self.drawn()
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        state = formats.read(path, "run")
        state["passes"][0]["items"][0]["small"] = "../outside.png"
        with self.assertRaises(formats.FormatError) as caught:
            formats.write(path, "run", state)
        self.assertIn("small", str(caught.exception))

    def test_an_item_with_both_pictures_is_approved_with_both(self) -> None:
        from keepcool import approvals

        made, first = self.drawn()
        item = self.items(first["round"])["red-potion-1"]
        folder = self.project / "keepcool" / "rounds" / first["round"]
        document = {"round": first["round"], "family": "potions", "kind": "choose"}
        plan = approvals._plan(self.project, folder.resolve(), {**document, "items": [item]}, {"id": "red-potion-1"})
        self.assertEqual(sorted(name for _, name in plan["copies"]), ["item.png", "large.png"])
        self.assertEqual(set(plan["files"]), {"file", "large"})


class PixelArtEndToEnd(Case):
    """The real chain, in the Python that is running the tests, if it has Pillow and numpy."""

    def setUp(self) -> None:
        try:
            import numpy  # noqa: F401
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow and numpy are not installed here")
        super().setUp()
        formats.write(self.home / "config.json", "machine", {"pixel": {"python": sys.executable}})
        self.put("styles", "flat", {"prompt": "flat colours", "negative": "photo", "pixel": {"size": {"height": 2}, "steps": {"reduce": {"method": "dominant"}}}}, "style")

    def test_a_drawn_picture_comes_out_small_with_the_large_one_beside_it(self) -> None:
        made, result = self.drawn()
        self.assertEqual((result["pixel"]["made"], result["pixel"]["refused"]), (4, []), result["pixel"])
        folder = self.project / "keepcool" / "rounds" / "potions-01"
        for item in self.round("potions-01")["items"]:
            small, large = pictures.read_png((folder / item["file"]).read_bytes()), pictures.read_png((folder / item["large"]).read_bytes())
            self.assertEqual((small.width, small.height, large.width, large.height), (2, 2, 4, 4))
            self.assertEqual(item["origin"]["pixel"]["method"], "dominant")


class Stopping(Case):
    def test_ctrl_c_in_the_middle_keeps_what_is_there_and_the_next_run_goes_on_from_there(self) -> None:
        self.fake.delay = 0.15
        made = self.plan()
        one_made, first_over = threading.Event(), threading.Event()

        def say(line: str) -> None:
            self.said.append(line)
            if line.startswith("1 of 4 made"):
                one_made.set()

        def ctrl_c() -> None:
            # Ctrl-C comes when a picture is made and the job of another one runs at the server, not at a moment of the clock: on a loaded machine the
            # first picture alone can take longer than any wait chosen beforehand. The lock of the server is held while the interrupt goes in, so that
            # the job cannot end meanwhile: the run is surely still drawing when it is told to stop, and a later run is never interrupted.
            if not one_made.wait(60):
                return
            while not first_over.is_set():
                with self.fake.lock:
                    if self.fake.running and not first_over.is_set():
                        _thread.interrupt_main()
                        return
                time.sleep(0.005)

        threading.Thread(target=ctrl_c, daemon=True).start()
        try:
            result = self.run_it(made, say=say)
        finally:
            first_over.set()
        self.assertTrue(result["stopped"], result)
        self.assertIn("interrupted", result["why"])
        self.assertIn("--plan " + made["id"], result["to_go_on"])
        self.assertGreaterEqual(result["made"], 1)
        self.assertLess(result["made"], 4)
        time.sleep(0.3)
        self.assertTrue(not self.fake.heap and not self.fake.running, "a job of ours was left in the queue")
        saved = self.state(made)["passes"][0]
        self.assertEqual(saved["state"], "stopped")
        self.assertEqual(sum(each["state"] == "done" for each in saved["items"]), result["made"])
        self.assertTrue(all("job" not in each for each in saved["items"] if each["state"] == "waiting"))
        self.assertNotIn("runner", self.state(made))
        self.fake.delay = 0
        done_before = {each["item"]: each["file"] for each in saved["items"] if each["state"] == "done"}
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["round"], later["made"], later["resumed"]), (False, "potions-01", 4, True))
        for item in ("red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"):
            self.assertEqual(self.fake.made(item), 1, f"{item} was made again")
        after = {each["item"]: each["file"] for each in self.state(made)["passes"][0]["items"]}
        self.assertEqual({item: after[item] for item in done_before}, done_before)

    def test_a_stop_before_the_job_got_to_the_server_lets_the_next_run_send_it(self) -> None:
        made = self.plan()
        real = Comfy.submit

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2":  # Ctrl-C after the number of the job was written in the state, before a byte of the request left
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))
        self.assertNotIn("may be made all the same", result["why"])
        state = self.state(made)
        self.assertEqual(state["passes"][0]["items"][1], {"item": "red-potion-2", "seed": 2, "state": "waiting", "attempts": 1})
        [entry] = [entry for entry in state["sent"] if entry["item"] == "red-potion-2"]
        self.assertIn("never got to the server", entry["out"])
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []))
        self.assertEqual(self.fake.asked_for(), ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"])

    def test_a_stop_just_after_the_server_took_the_job_takes_it_out_and_the_next_run_draws_it_once(self) -> None:
        self.stopped_just_after_the_server_took_the_job()

    def test_a_server_that_gives_its_own_ids_has_the_job_that_was_being_sent_taken_out_too(self) -> None:
        # An older ComfyUI keeps the job under an id of its own: the number that was sent is nowhere, and the job is found by its round and item.
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI
        self.stopped_just_after_the_server_took_the_job()
        self.assertEqual(len(self.fake.history), 3)  # the job that was taken out, and the two pictures

    def stopped_just_after_the_server_took_the_job(self) -> None:
        """A run stopped once the server has the job of red-potion-2 and before the run reads the answer, and the run after it."""
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}])
        made = self.plan()
        real = Comfy.submit

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] != "red-potion-2":
                return real(client, *args, **options)  # type: ignore[arg-type]
            self.fake.delay = 60  # this job runs until it is stopped, so that the run finds it at the server whenever it looks
            real(client, *args, **options)  # type: ignore[arg-type]
            raise KeyboardInterrupt  # the server has the job, and the answer is not read yet: as far as the run knows, it may not have gone out

        with mock.patch.object(Comfy, "submit", submit):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))
        self.assertIn("taken out of the queue", result["why"])
        self.assertTrue(not self.fake.heap and not self.fake.running, "a job of ours was left in the queue")
        self.assertEqual(self.state(made)["passes"][0]["items"][1]["state"], "waiting")
        self.fake.delay = 0
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 2, []))
        self.assertEqual((self.fake.made("red-potion-1"), self.fake.made("red-potion-2")), (1, 1))

    def test_a_stop_while_the_number_is_in_the_list_and_not_yet_in_the_item_lets_the_next_run_send_it(self) -> None:
        made = self.plan()
        real = generate._Painter.reserve

        def reserve(painter: generate._Painter, each: dict) -> "str | None":
            if each["item"] != "red-potion-2":
                return real(painter, each)
            generate._sent(painter.state).append({"pass": painter.one["number"], "item": each["item"], "job": str(uuid.uuid4())})
            raise KeyboardInterrupt  # before the item has the number too

        with mock.patch.object(generate._Painter, "reserve", reserve):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))
        self.assertNotIn("may be made all the same", result["why"])
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertEqual((entry.get("cut"), "never got to the server" in entry["out"]), (True, True))
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []))
        self.assertEqual(self.fake.asked_for(), ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"])

    def test_a_stop_while_the_server_cannot_be_asked_keeps_the_job_as_sent_and_asks_nothing_more(self) -> None:
        made = self.plan()
        real, mine = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2":
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        real_ours = generate._Painter.is_ours

        def is_ours(painter: generate._Painter, each: dict) -> "bool | None":
            mine.append(each["item"])
            return real_ours(painter, each)

        with mock.patch.object(Comfy, "submit", submit), mock.patch.object(Comfy, "has", lambda client, job: None), mock.patch.object(generate._Painter, "is_ours", is_ours):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))
        self.assertIn("1 job was sent and may be made all the same", result["why"])
        item = self.state(made)["passes"][0]["items"][1]
        self.assertEqual((item["state"], bool(item.get("job"))), ("queued", True))
        self.assertNotIn("red-potion-2", mine, "a server that could not say whether it has the job was asked once more")
        self.assertTrue(any(line.startswith("red-potion-2: the run was stopped while its job was being sent") for line in self.said), self.said)

    def test_a_job_that_got_to_the_server_after_the_stop_looked_for_it_is_followed_and_not_sent_again(self) -> None:
        made = self.plan()
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2" and not held:
                held.append((client, args, options))  # the request is still on its way when the stopped run looks for it
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        client, args, options = held[0]
        real(client, *args, **options)  # type: ignore[arg-type]  # and gets there now
        with mock.patch.object(Comfy, "has", lambda client, job: None):
            unsure = self.run_it(made)
        self.assertTrue(unsure["stopped"], unsure)
        self.assertIn("cannot say whether the job of red-potion-2", unsure["why"])
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []))
        self.assertEqual(sorted(self.fake.asked_for()), ["blue-potion-1", "blue-potion-2", "red-potion-1", "red-potion-2"])
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        self.assertNotIn("out", entry)
        self.assertTrue(any("got to the server after all" in line for line in self.said), self.said)

    def test_a_job_that_got_to_a_server_that_gives_its_own_ids_after_the_stop_and_ended_is_fetched_and_not_sent_again(self) -> None:
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI
        made = self.plan()
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2" and not held:
                held.append((client, args, options))
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        [entry] = [entry for entry in self.state(made)["sent"] if entry["item"] == "red-potion-2"]
        client, args, options = held[0]
        real(client, *args, **options)  # type: ignore[arg-type]  # it gets there now, under an id of the server's own
        deadline = time.monotonic() + 30
        while self.fake.made("red-potion-2") < 1 and time.monotonic() < deadline:  # it has ended before the next run: it is in the history, and no more in the queue
            time.sleep(0.02)
        self.assertEqual(self.fake.made("red-potion-2"), 1)
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"], later["spent"]), (False, 4, [], 4))
        self.assertEqual(self.fake.made("red-potion-2"), 1)
        [found] = [one for one in self.state(made)["sent"] if one["item"] == "red-potion-2"]
        self.assertNotEqual(found["job"], entry["job"])  # the id that the server gave it took the place of the number that was sent
        self.assertNotIn("out", found)

    def test_a_server_that_keeps_the_numbers_is_remembered_so_that_its_whole_history_is_never_needed_after_a_stop(self) -> None:
        made = self.plan()
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2" and not held:
                held.append(options)
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertEqual((first["stopped"], first["made"]), (True, 1))
        self.fake.override["/history"] = (500, b"{}")  # the history as a whole cannot be had: a long one is more than one answer may be
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)
        self.assertFalse(any("drawn a second time" in line for line in self.said), self.said)  # has() of its number is enough on such a server
        self.assertEqual(self.state(made)["honours"], {self.fake.address: "0.4.2"})  # red-potion-1 was answered under the number that was sent, and the state says so, with the version

    def held_while_sending(self, made: dict, item: str = "red-potion-2") -> "typing.Callable[[], None]":
        """A run stopped while the job of an item was being sent, and its request held on the way: what is returned delivers it now, and waits until the job ended."""
        real, held = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == item and not held:
                held.append((client, args, options))
                raise KeyboardInterrupt
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            result = self.run_it(made)
        self.assertTrue(result["stopped"], result)

        def deliver() -> None:
            client, args, options = held[0]
            real(client, *args, **options)  # type: ignore[arg-type]
            deadline = time.monotonic() + 30
            while self.fake.made(item) < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(self.fake.made(item), 1)

        return deliver

    def others_ran(self, count: int, size: int = 0) -> None:
        """Jobs of another client of the server (its own page, say) that ended after those of the run, each with size bytes of a graph that came with it."""
        with self.fake.lock:
            for _ in range(count):
                job = str(uuid.uuid4())
                self.fake.history[job] = {"prompt": [len(self.fake.history), job, {}, {"client_id": "somebody-else", "extra_pnginfo": {"workflow": "x" * size}}, []], "outputs": {}, "status": {"status_str": "success", "completed": True, "messages": []}}

    def stopped_after_the_first_picture(self, made: dict) -> None:
        def say(line: str) -> None:
            self.said.append(line)
            if "1 of 4 made" in line:
                raise KeyboardInterrupt

        result = self.run_it(made, say=say)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))

    def test_a_cut_job_pushed_out_of_the_newest_entries_of_an_older_server_is_drawn_again_within_the_yes_and_the_run_says_so(self) -> None:
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI
        made = self.plan()
        self.held_while_sending(made)()
        self.others_ran(comfy.RECENT_HISTORY)  # from the page of ComfyUI, before the next run
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 2)  # the one that got there after the stop is not found any more
        self.assertEqual(later["spent"], 5)  # the job that was cut counts, and the plan's limit holds
        self.assertLessEqual(later["spent"], made["at_most"])
        warned = [line for line in self.said if "drawn a second time" in line]
        self.assertEqual(len(warned), 1, self.said)
        self.assertIn("An up-to-date ComfyUI keeps the numbers", warned[0])
        [entry] = [one for one in self.state(made)["sent"] if one["item"] == "red-potion-2" and "out" in one]
        self.assertIn("drawn a second time", entry["out"])
        self.assertNotIn("cut", entry)

    def test_newest_entries_of_an_older_server_too_long_to_be_read_do_not_stop_the_run_and_it_says_so(self) -> None:
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI
        self.client_options["max_answer"] = 200_000
        made = self.plan()
        self.held_while_sending(made, "red-potion-1")
        self.others_ran(1, 300_000)  # a job of the page of ComfyUI, with a large graph
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertTrue(any("which are too long to be read" in line and "drawn a second time" in line for line in self.said), self.said)

    def test_a_stop_on_the_first_job_with_a_history_too_long_to_read_leaves_the_job_to_the_next_run(self) -> None:
        self.client_options["max_answer"] = 200_000
        self.others_ran(1, 300_000)  # a job of the page of ComfyUI, with a large graph, before the first run
        made = self.plan()
        self.held_while_sending(made, "red-potion-1")  # it never gets there
        [entry] = [one for one in self.state(made)["sent"] if one["item"] == "red-potion-1"]
        self.assertTrue(entry.get("cut"), entry)  # the server said that it does not have the number: the next run decides
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"], later.get("not_had", [])), (False, 4, [], []), later)
        self.assertEqual(self.fake.made("red-potion-1"), 1)

    def test_a_job_that_got_there_after_a_stop_whose_history_was_too_long_to_read_is_found_by_its_number(self) -> None:
        self.client_options["max_answer"] = 200_000
        self.others_ran(1, 300_000)
        made = self.plan()
        self.held_while_sending(made, "red-potion-1")()  # it gets there after the look, and ends
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"], later.get("not_had", [])), (False, 4, [], []), later)
        self.assertEqual(self.fake.made("red-potion-1"), 1)
        self.assertFalse(any("drawn a second time" in line for line in self.said), self.said)

    def test_an_answer_of_5xx_with_a_history_too_long_to_read_leaves_the_job_to_a_later_run(self) -> None:
        self.client_options["max_answer"] = 200_000
        self.fake.comfyui_version = OLD_COMFYUI  # a server of a version that keeps the numbers can say for certain that the job is not there, whatever its history
        self.others_ran(1, 300_000)
        made = self.plan()
        real, faults = Comfy.submit, []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-1" and not faults:
                faults.append(options)
                raise comfy.ServerFault("ComfyUI answered the sending with status 502.", 502)  # a proxy in front of it, and the job did not get there
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        [entry] = [one for one in self.state(made)["sent"] if one["item"] == "red-potion-1"]
        self.assertTrue(entry.get("cut"), entry)
        self.assertIn("history could not be read", entry["out"])

    def test_an_earlier_job_of_the_item_that_failed_does_not_hide_the_one_that_a_stop_cut_on_an_older_server(self) -> None:
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI
        self.fake.explode["red-potion-2"] = ["oom"]  # its first job runs out of memory and is sent again at once: the state knows the first, under the number the server gave it
        made = self.plan()
        real, tries, held = Comfy.submit, [], []

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] == "red-potion-2":
                tries.append(options)
                if len(tries) == 2:
                    held.append((client, args, options))
                    raise KeyboardInterrupt  # the second job is cut by a stop, its request still on its way
            return real(client, *args, **options)  # type: ignore[arg-type]

        with mock.patch.object(Comfy, "submit", submit):
            first = self.run_it(made)
        self.assertTrue(first["stopped"], first)
        client, args, options = held[0]
        real(client, *args, **options)  # type: ignore[arg-type]  # it gets there after the look, and ends
        deadline = time.monotonic() + 30
        while self.fake.made("red-potion-2") < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)
        self.assertFalse(any("drawn a second time" in line for line in self.said), self.said)

    def held_on_the_first_send(self, made: dict) -> "typing.Callable[[], None]":
        """The first run of a plan, stopped while its first job was being sent: no earlier send of the plan could have shown whether the server keeps the numbers."""
        deliver = self.held_while_sending(made, "red-potion-1")
        self.assertNotIn("honours", self.state(made))
        return deliver

    def test_a_modern_server_has_the_job_that_the_first_stop_cut_found_by_its_number_with_no_search_of_the_history(self) -> None:
        made = self.plan()
        deliver = self.held_on_the_first_send(made)
        deliver()  # the request gets there after the look, under the number that was sent
        searched = []
        real = generate._Painter.under_another_number
        with mock.patch.object(generate._Painter, "under_another_number", lambda *args, **options: searched.append(1) or real(*args, **options)):
            later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(searched, [])
        self.assertEqual(self.fake.made("red-potion-1"), 1)
        self.assertTrue(any("got to the server after all" in line for line in self.said), self.said)
        self.assertFalse(any("older ComfyUI" in line or "drawn a second time" in line for line in self.said), self.said)

    def test_a_modern_server_that_does_not_have_the_job_that_the_first_stop_cut_gets_it_sent_again_with_no_warning(self) -> None:
        made = self.plan()
        self.held_on_the_first_send(made)  # the request never gets there
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-1"), 1)
        self.assertFalse(any("older ComfyUI" in line or "drawn a second time" in line or "has not shown" in line for line in self.said), self.said)
        [entry] = [one for one in self.state(made)["sent"] if one["item"] == "red-potion-1" and "out" in one]
        self.assertNotIn("second time", entry["out"])

    def test_a_modern_server_whose_history_cannot_be_read_does_not_stop_the_run_after_a_stop_that_cut_a_job(self) -> None:
        self.client_options["max_answer"] = 200_000
        self.others_ran(1, 300_000)  # a history that is too long to be read
        made = self.plan()
        self.held_on_the_first_send(made)
        searched = []
        real = generate._Painter.under_another_number
        with mock.patch.object(generate._Painter, "under_another_number", lambda *args, **options: searched.append(1) or real(*args, **options)):
            later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(searched, [])
        self.assertFalse(any("older ComfyUI" in line for line in self.said), self.said)

    def test_an_old_version_is_searched_for_the_cut_job_and_warned_of_the_limit_on_the_first_send(self) -> None:
        self.fake.comfyui_version = OLD_COMFYUI  # keeps the numbers as far as the fake goes, but the version does not say so
        made = self.plan()
        self.held_on_the_first_send(made)
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertTrue(any("older ComfyUI" in line and "drawn a second time" in line for line in self.said), self.said)

    def test_a_version_that_cannot_be_read_is_not_trusted_on_the_first_send(self) -> None:
        self.fake.override["/system_stats"] = (500, b"{}")  # no version, as on a server that does not say it
        made = self.plan()
        self.held_on_the_first_send(made)
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertTrue(any("older ComfyUI" in line and "drawn a second time" in line for line in self.said), self.said)

    def test_an_odd_version_is_not_trusted_and_an_answer_of_this_run_beats_the_version(self) -> None:
        painter = generate._Painter.__new__(generate._Painter)
        painter.kept, painter.state, painter.pool, painter.current, painter.client = {}, {}, None, None, mock.Mock(address="here")
        for version, trusted in (("0.3.45", True), ("0.3.44", False), ("0.4.2-dev", False), ("nightly", False), (None, False)):
            painter.version = version
            self.assertEqual(painter.honours(), trusted, version)
        painter.version, painter.kept = "0.4.2", {"here": False}  # the server answered a sending under another number
        self.assertFalse(painter.honours())
        painter.kept, painter.state = {}, {"ignores": {"here": "0.4.2"}}  # an earlier run saw that at this version
        self.assertFalse(painter.honours())
        painter.version = "0.4.3"  # updated since: asked again
        self.assertTrue(painter.honours())

    def test_a_server_that_answered_under_another_number_is_not_trusted_by_its_version_in_the_next_run(self) -> None:
        # A gateway that rebuilds the request without the number, or a fork that reports the version of the ComfyUI it was made from: the version is recent, the numbers are not kept.
        self.fake.own_ids = True  # the version stays the recent one that the fake says
        made = self.plan()
        deliver = self.held_while_sending(made)  # red-potion-1 was answered under a number of the server's own; red-potion-2 is cut
        self.assertEqual(self.state(made)["ignores"], {self.fake.address: "0.4.2"})
        self.assertNotIn(self.fake.address, self.state(made).get("honours", {}))
        deliver()  # it gets there after the look, under an id of the server's own
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"], later["spent"]), (False, 4, [], 4), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)  # found by its round and item, and not drawn twice
        self.assertFalse(any("drawn a second time" in line for line in self.said), self.said)

    def test_an_answer_under_another_number_with_no_version_to_note_leaves_what_an_earlier_run_noted(self) -> None:
        self.fake.own_ids = True
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        self.assertEqual(self.state(made)["ignores"], {self.fake.address: "0.4.2"})
        self.fake.override["/system_stats"] = (500, b"{}")  # the version cannot be read in this run
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"]), (False, 4))
        self.assertEqual(self.state(made)["ignores"], {self.fake.address: "0.4.2"})

    def test_a_server_that_keeps_the_numbers_again_is_forgotten_as_one_that_ignores_them(self) -> None:
        self.fake.own_ids = True
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        self.assertEqual(self.state(made)["ignores"], {self.fake.address: "0.4.2"})
        self.fake.own_ids = False  # a gateway taken away
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"]), (False, 4))
        self.assertEqual(self.state(made).get("ignores", {}), {})
        self.assertEqual(self.state(made)["honours"], {self.fake.address: "0.4.2"})

    def test_a_note_of_the_first_form_with_no_version_is_not_trusted(self) -> None:
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        formats.write(path, "run", {**formats.read(path, "run"), "honours": [self.fake.address]})  # as the first form of the note was written
        self.fake.own_ids, self.fake.comfyui_version = True, OLD_COMFYUI  # an older ComfyUI, of a version that the note does not say
        self.held_while_sending(made)()
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)

    def test_a_note_is_not_trusted_when_the_version_of_the_server_cannot_be_read(self) -> None:
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        self.fake.own_ids = True
        self.fake.override["/system_stats"] = (500, b"{}")  # an older ComfyUI at the same address, whose version cannot be had
        self.held_while_sending(made)()
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)

    def test_a_stop_takes_out_the_job_of_an_older_server_put_at_the_address_of_one_that_kept_the_numbers(self) -> None:
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        self.fake.own_ids, self.fake.comfyui_version = True, "0.3.10"  # an older ComfyUI at the same address
        real = Comfy.submit

        def submit(client: Comfy, *args: object, **options: object) -> str:
            if options["item"] != "red-potion-2":
                return real(client, *args, **options)  # type: ignore[arg-type]
            self.fake.delay = 60  # it runs until it is stopped
            real(client, *args, **options)  # type: ignore[arg-type]
            raise KeyboardInterrupt  # the server has the job under an id of its own, and the answer is not read yet

        with mock.patch.object(Comfy, "submit", submit):
            second = self.run_it(made)
        self.assertIn("taken out of the queue", second["why"])
        self.assertTrue(not self.fake.heap and not self.fake.running, "a job of ours was left in the queue")
        self.fake.delay = 0
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)

    def test_what_a_run_before_learnt_of_a_server_is_not_trusted_when_its_version_is_another(self) -> None:
        made = self.plan()
        self.stopped_after_the_first_picture(made)
        self.fake.own_ids, self.fake.comfyui_version = True, "0.3.10"  # an older ComfyUI at the same address
        self.held_while_sending(made)()  # the job gets there after the look, under an id of its own, and ends
        later = self.run_it(made)
        self.assertEqual((later["stopped"], later["made"], later["failed"]), (False, 4, []), later)
        self.assertEqual(self.fake.made("red-potion-2"), 1)

    def test_a_server_that_stops_keeping_the_numbers_is_forgotten(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            self.said.append(line)
            if "1 of 4 made" in line:
                self.fake.own_ids = True  # changed for an older ComfyUI between two jobs

        result = self.run_it(made, say=say)
        self.assertEqual((result["stopped"], result["made"]), (False, 4))
        self.assertEqual(self.state(made)["honours"], {})

    def test_a_stop_between_two_pictures_leaves_nothing_in_the_queue_and_goes_on(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            self.said.append(line)
            if "2 of 4" in line:
                raise KeyboardInterrupt

        result = self.run_it(made, say=say)
        self.assertEqual((result["stopped"], result["made"], result["waiting"]), (True, 2, 2))
        self.assertEqual(len(self.fake.executions), 2)
        later = self.run_it(made)
        self.assertEqual((later["round"], later["made"], len(self.fake.executions)), ("potions-01", 4, 4))

    def test_sigterm_ends_a_run_as_ctrl_c_does(self) -> None:
        import signal

        made = self.plan(subjects=["red potion"])
        before = signal.getsignal(signal.SIGTERM)
        sent = {"done": False}

        def say(line: str) -> None:
            if not sent["done"] and "1 of 2" in line:
                sent["done"] = True
                signal.raise_signal(signal.SIGTERM)

        result = self.run_it(made, say=say)
        self.assertEqual((result["stopped"], result["made"]), (True, 1))
        self.assertIn("interrupted", result["why"])
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, "the handler that was there is put back")

    def test_a_run_that_was_killed_goes_on_without_making_again_what_is_there_or_queueing_a_job_twice(self) -> None:
        self.fake.delay = 0.25
        made = self.plan()
        configure = server.configure(self.home, address=self.fake.address, wait_above_gpu_percent=0, wait_below_free_vram_mb=0)
        self.assertEqual(configure.address, self.fake.address)
        command = [sys.executable, str(DOOR), "generate", "run", "--project", str(self.project), "--plan", made["id"], "--images", "4", "--home", str(self.home)]
        state_path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        killed = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            end = time.monotonic() + 60
            while time.monotonic() < end:
                try:
                    items = formats.read(state_path, "run")["passes"][0]["items"]
                except (FileNotFoundError, formats.FormatError, IndexError):
                    items = []
                # "queued" is written a moment before the job goes out, so that the yes counts it first: a run killed in that moment leaves a job that the
                # server never got, and that picture is told as not had, which is another case. The run is killed once the server holds the job, and with
                # the lock of the server held until the process is gone, so that the job cannot end meanwhile and the run cannot be sending the next one.
                with self.fake.lock:
                    if any(each["state"] == "done" for each in items) and any(each["state"] == "queued" and self.fake.holds(each["job"]) for each in items):
                        killed.kill()
                        killed.wait()
                        break
                time.sleep(0.02)
            else:
                self.fail("the run never had a picture done and its next job in the queue of the server")
        finally:
            killed.kill()
            killed.communicate()
        saved = formats.read(state_path, "run")
        self.assertIn("runner", saved)  # the claim of a process that is gone
        self.fake.delay = 0
        done = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual((result["round"], result["made"], result["resumed"]), ("potions-01", 4, True))
        for item in ("red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"):
            self.assertEqual(self.fake.made(item), 1, f"{item} was made more than once")
        self.assertEqual(len(self.fake.asked_for()), 4)

    def test_two_runs_of_one_plan_at_once_the_second_is_refused_at_once(self) -> None:
        self.fake.delay = 0.1
        made = self.plan()
        outcome: "dict[str, object]" = {}
        worker = threading.Thread(target=lambda: outcome.update(first=self.run_it(made)))
        worker.start()
        state_path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        end = time.monotonic() + 20
        while time.monotonic() < end and not (state_path.exists() and "runner" in formats.read(state_path, "run")):
            time.sleep(0.01)
        began = time.monotonic()
        self.refused(lambda: self.run_it(made), "another run", "drawing now")
        self.assertLess(time.monotonic() - began, 5, "the second run waited for the first")
        worker.join(60)
        self.assertEqual(outcome["first"]["round"], "potions-01")  # type: ignore[index]
        self.assertEqual(len(self.fake.asked_for()), 4)

    def test_the_claim_of_a_process_that_is_gone_counts_for_nothing(self) -> None:
        made = self.plan(subjects=["red potion"])
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        formats.write(
            self.project / "keepcool" / "generated" / made["id"] / "state.json",
            "run",
            {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [], "runner": {"pid": gone.pid, "began": "1", "token": "x"}},
        )
        self.assertEqual(self.run_it(made)["round"], "potions-01")

    def test_the_claim_of_a_live_process_is_a_claim_and_a_pid_that_was_reused_is_not(self) -> None:
        import os

        made = self.plan(subjects=["red potion"])
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        here = {"pid": os.getpid(), "began": server.process_began(os.getpid()) or "", "token": "x"}
        formats.write(path, "run", {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [], "runner": here})
        self.refused(lambda: self.run_it(made), "another run")
        if here["began"]:
            formats.write(path, "run", {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [], "runner": {**here, "began": here["began"] + "0"}})
            self.assertEqual(self.run_it(made)["round"], "potions-01")


class Believing(Case):
    def test_a_state_with_the_client_name_of_another_program_is_refused_and_nothing_is_sent(self) -> None:
        made = self.plan()
        jobs = generate.read_plan(self.project, made["id"])["jobs"]
        items = [{"item": job["item"], "seed": job["seed"], "state": "queued", "job": "x1"} for job in jobs]
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        formats.write(path, "run", {"plan": made["id"], "client": "otherprogram", "passes": [{"number": 1, "action": "run", "state": "stopped", "items": items, "jobs": jobs}]})
        self.refused(lambda: self.run_it(made), "client")
        self.assertEqual(len(self.fake.history), 0)

    def test_a_server_that_answers_badly_for_long_does_not_make_the_picture_be_drawn_twice(self) -> None:
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}], seeds=[1])
        made = self.plan()
        self.fake.delay = 0.4
        real, failing, queues = Comfy._get, [True], [0]

        def get(client: Comfy, path: str) -> object:
            if failing[0] and path.startswith("/queue"):
                queues[0] += 1
            if failing[0] and (path.startswith("/history/") or (path.startswith("/queue") and queues[0] > 2)):
                raise comfy.ComfyError("The server answered with status 500, not 200.")
            return real(client, path)

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01), mock.patch.object(Comfy, "_get", get):
            first = self.run_it(made)
        self.assertTrue(first["stopped"], first)
        self.assertEqual(self.state(made)["passes"][0]["items"][0]["state"], "queued")
        failing[0] = False
        time.sleep(1.0)
        second = self.run_it(made)
        self.assertEqual((len(self.fake.history), second["made"]), (1, 1))

    def test_a_resumed_run_makes_a_round_in_place_of_the_one_a_stopped_run_made_without_the_failed_picture(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, first = self.drawn()
        self.assertEqual((first["round"], first["made"], len(first["failed"])), ("potions-01", 3, 1))
        self._stopped_after_the_round(made)
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], second["replaced_round"]), ("potions-02", 4, "potions-01"))
        self.assertEqual(self.round("potions-02")["replaces"], "potions-01")
        self.assertEqual(len(self.round("potions-02")["items"]), 4)
        self.assertTrue(any("potions-01" in line for line in self.said))
        self.assertEqual(len(list((self.project / "keepcool" / "rounds").iterdir())), 2)
        again = self.run_it(made)
        self.assertEqual((again["round"], again["already_done"]), ("potions-02", True))

    def test_a_round_that_was_replaced_is_found_again_if_the_run_stops_once_more(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        self.run_it(made)
        self._stopped_after_the_round(made)
        third = self.run_it(made)
        self.assertEqual((third["round"], len(list((self.project / "keepcool" / "rounds").iterdir()))), ("potions-02", 2))

    def test_a_round_that_replaced_another_is_the_one_that_a_third_run_replaces(self) -> None:
        self.fake.explode["red-potion-2"] = ["error"]
        self.fake.explode["blue-potion-2"] = ["error", "error"]
        made, first = self.drawn()
        self.assertEqual((first["round"], first["made"]), ("potions-01", 2))
        self._stopped_after_the_round(made)
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], second["replaced_round"]), ("potions-02", 3, "potions-01"))
        self._stopped_after_the_round(made)
        third = self.run_it(made)
        self.assertEqual((third["round"], third["made"], third["replaced_round"]), ("potions-03", 4, "potions-02"))
        self.assertEqual(self.round("potions-03")["replaces"], "potions-02")

    def test_a_round_that_a_redo_replaced_is_not_replaced_again_by_the_resumed_run(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, first = self.drawn()
        redone = self.redo_it(first["round"], {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual(self.round(redone["round"])["replaces"], first["round"])
        self._stopped_after_the_round(made)
        again = self.run_it(made)
        self.assertEqual(again["made"], 4)
        self.assertNotEqual(self.round(again["round"]).get("replaces"), first["round"])
        self.assertIsNone(again.get("replaced_round"))

    def test_the_round_that_a_run_replaced_is_told_even_if_the_run_stopped_before_it_was_saved(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        self.run_it(made)
        self._stopped_after_the_round(made)
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        state = formats.read(path, "run")
        state["passes"][0].pop("replaced_round", None)  # the run stopped before the state was saved with it
        formats.write(path, "run", state)
        third = self.run_it(made)
        self.assertEqual((third["round"], third["replaced_round"]), ("potions-02", "potions-01"))

    def test_a_round_that_cannot_be_replaced_for_another_reason_than_having_been_seen_does_not_say_it_was_seen(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        with mock.patch.object(generate.rounds, "create", side_effect=[generate.rounds.RoundError("the page file of potions-01 cannot be read"), Path("potions-02")]):
            with contextlib.suppress(Exception):
                self.run_it(made)
        said = [line for line in self.said if "potions-01" in line and "stays" in line]
        self.assertTrue(said, self.said)
        self.assertNotIn("has been seen", said[0])
        self.assertIn("cannot be read", said[0])

    def test_a_resumed_run_that_cannot_make_more_than_the_round_has_finishes_that_round(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error", "error"]
        made, first = self.drawn()
        self._stopped_after_the_round(made)
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], len(self.fake.history) >= 3), ("potions-01", 3, True))
        self.assertEqual(len(list((self.project / "keepcool" / "rounds").iterdir())), 1)

    def test_a_round_that_replaces_nothing_does_not_say_it_replaced_the_round_of_an_earlier_run(self) -> None:
        self.fake.explode["blue-potion-1"] = ["error", "error"]
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        second = self.run_it(made)
        self.assertEqual(second["replaced_round"], "potions-01")
        self._stopped_after_the_round(made)
        (self.project / "keepcool" / "rounds" / second["round"] / "answers.json").write_text("{}", encoding="utf-8")  # somebody has seen it: it cannot be replaced
        third = self.run_it(made)
        self.assertEqual(third["round"], "potions-03")
        self.assertNotIn("replaced_round", third)
        self.assertNotIn("replaces", self.round("potions-03"))

    def test_a_round_that_somebody_has_seen_is_not_replaced_and_the_new_one_is_made_beside_it(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        (self.project / "keepcool" / "rounds" / "potions-01" / "answers.json").write_text("{}", encoding="utf-8")
        second = self.run_it(made)
        self.assertEqual((second["round"], second.get("replaced_round")), ("potions-02", None))
        self.assertNotIn("replaces", self.round("potions-02"))
        self.assertTrue(any("potions-01" in line and "seen" in line for line in self.said))

    def test_a_plan_whose_state_was_deleted_makes_a_round_of_the_new_pictures(self) -> None:
        made, first = self.drawn()
        folder = self.project / "keepcool" / "generated" / made["id"]
        (folder / "state.json").unlink()
        shutil.rmtree(folder / "pass-1")
        second = self.run_it(made)
        self.assertNotEqual(second["round"], first["round"])
        self.assertEqual(len(self.round(second["round"])["items"]), 4)


class TheServer(Case):
    def test_the_server_this_run_started_is_kept_by_default_after_a_run_and_stopped_if_asked(self) -> None:
        self.started = True
        _, result = self.drawn()
        self.assertEqual((result["server"]["stopped"], self.stopped), (False, []))
        self.assertIn("comfy stop", result["server"]["why"])
        made = self.plan()
        result = self.run_it(made, keep_server=False)
        self.assertEqual((result["server"]["stopped"], len(self.stopped)), (True, 1))

    def test_a_server_that_this_run_did_not_start_is_never_stopped(self) -> None:
        self.started = False
        made = self.plan()
        result = self.run_it(made, keep_server=False)
        self.assertEqual((result["server"]["started_by_this_run"], result["server"]["stopped"], self.stopped), (False, False, []))

    def test_keep_server_wins(self) -> None:
        self.started = True
        result = self.run_it(self.plan(), keep_server=True)
        self.assertEqual((result["server"]["stopped"], self.stopped), (False, []))

    def test_a_server_that_has_jobs_is_not_stopped_and_the_run_says_so(self) -> None:
        self.started = True
        with mock.patch("keepcool.generate.server.stop", side_effect=server.ServerError("The server has jobs: 1 running")):
            result = self.run_it(self.plan(), keep_server=False)
        self.assertEqual((result["server"]["stopped"], "has jobs" in result["server"]["why"]), (False, True))

    def test_a_server_started_by_a_run_that_was_stopped_is_still_that_runs_to_stop(self) -> None:
        self.started = True
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        with mock.patch("keepcool.generate.server.read_record", return_value={"pid": 4242, "began": "then"}):
            first = self.run_it(made, say=say, keep_server=False)
            self.assertTrue(first["stopped"])
            self.assertEqual(self.stopped, [], "a run that is not finished does not stop the server")
            self.started = False  # it is running now, and this run did not start it: the first one did
            later = self.run_it(made, keep_server=False)
        self.assertEqual((later["server"]["started_by_this_run"], later["server"]["stopped"]), (True, True))

    def test_a_server_whose_process_is_not_known_is_only_stopped_by_the_run_that_started_it(self) -> None:
        self.started = True  # a remote server has no process of this machine: the record that is read has no pid
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        first = self.run_it(made, say=say, keep_server=False)
        self.assertTrue(first["stopped"])
        self.started = False  # days later it is a server that another session started
        later = self.run_it(made, keep_server=False)
        self.assertEqual((later["server"]["stopped"], self.stopped), (False, []))
        self.assertIn("left alone", later["server"]["why"])

    def _far_away(self, started_there: "list[bool]", status_there: dict) -> "contextlib.ExitStack":
        """A ComfyUI on another machine: remote.start says whether it started one and its pid there, and remote.status what that machine says now."""
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("keepcool.generate.remote.in_use", return_value=True))
        stack.enter_context(mock.patch("keepcool.generate.remote.start", side_effect=lambda home: {"address": self.fake.address, "started": started_there[0], "pid": 777 if started_there[0] else None}))
        stack.enter_context(mock.patch("keepcool.generate.remote.status", side_effect=lambda home: {"kc": {"ok": True, "comfy": status_there}}))
        stack.enter_context(mock.patch("keepcool.generate.remote.stop", side_effect=lambda home: self.stopped.append(home) or {"server": {"stopped": True}}))
        return stack

    def test_a_remote_server_is_stopped_by_a_resumed_run_only_if_the_other_machine_says_it_is_the_one_that_was_started(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        started_there = [True]
        there = {"started_by_keepcool": True, "pid": 777}
        with self._far_away(started_there, there):
            first = self.run_it(made, say=say, keep_server=False)
            self.assertTrue(first["stopped"])
            self.assertEqual(self.state(made)["passes"][0]["server"]["remote_pid"], 777)
            started_there[0] = False  # days later: the server is running, and this run did not start it
            there["pid"] = 888  # the other machine has started another one since
            other = self.run_it(made, keep_server=False)
        self.assertEqual((other["server"]["stopped"], self.stopped), (False, []))
        self.assertIn("left alone", other["server"]["why"])

    def test_a_server_started_on_the_other_machine_replaces_the_one_that_was_recorded_for_this_machine(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        self.started = True
        with mock.patch("keepcool.generate.server.read_record", return_value={"pid": 4242, "began": "then"}):
            self.assertTrue(self.run_it(made, say=say, keep_server=False)["stopped"])
        self.assertEqual(self.state(made)["passes"][0]["server"]["pid"], 4242)
        with self._far_away([True], {"started_by_keepcool": True, "pid": 777}):
            later = self.run_it(made, keep_server=False)
        self.assertEqual(self.state(made)["passes"][0]["server"].get("pid"), None)
        self.assertEqual((later["server"]["stopped"], len(self.stopped)), (True, 1), later["server"])

    def test_a_server_started_on_this_machine_replaces_the_one_that_was_recorded_for_the_other_machine(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        with self._far_away([True], {"started_by_keepcool": True, "pid": 777}):
            self.assertTrue(self.run_it(made, say=say, keep_server=False)["stopped"])
        self.assertEqual(self.state(made)["passes"][0]["server"]["remote_pid"], 777)
        self.started = True
        record = {"pid": 4242, "began": "then"}
        with mock.patch("keepcool.generate.server.read_record", return_value=record):
            later = self.run_it(made, keep_server=False)
        self.assertNotIn("remote_pid", self.state(made)["passes"][0]["server"])
        self.assertEqual((later["server"]["stopped"], len(self.stopped)), (True, 1), later["server"])

    def test_a_remote_server_that_the_other_machine_confirms_is_stopped_by_the_resumed_run(self) -> None:
        made = self.plan()

        def say(line: str) -> None:
            if "1 of 4" in line:
                raise KeyboardInterrupt

        started_there = [True]
        with self._far_away(started_there, {"started_by_keepcool": True, "pid": 777}):
            self.assertTrue(self.run_it(made, say=say, keep_server=False)["stopped"])
            started_there[0] = False
            later = self.run_it(made, keep_server=False)
        self.assertEqual((later["server"]["started_by_this_run"], later["server"]["stopped"], len(self.stopped)), (True, True, 1))

    def test_a_remote_server_whose_pid_was_not_told_is_left_alone_and_so_is_one_that_was_not_started_by_keepcool(self) -> None:
        for started_pid, there in ((None, {"started_by_keepcool": True, "pid": 777}), (777, {"started_by_keepcool": False, "pid": 777})):
            made = self.plan(subjects=["red potion"]) if started_pid is None else self.plan(subjects=["blue potion"])
            with self._far_away([True], there), mock.patch("keepcool.generate.remote.start", side_effect=lambda home: {"address": self.fake.address, "started": True, "pid": started_pid}):
                result = self.run_it(made, keep_server=False)
            self.assertEqual((result["server"]["stopped"], self.stopped), (False, []))

    def test_a_state_that_says_a_server_was_started_without_saying_which_is_not_believed(self) -> None:
        made = self.plan()
        jobs = generate.read_plan(self.project, made["id"])["jobs"]
        items = [{"item": job["item"], "seed": job["seed"], "state": "waiting"} for job in jobs]
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        formats.write(path, "run", {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [{"number": 1, "action": "run", "state": "stopped", "server": {"started": True}, "items": items, "jobs": jobs}]})
        result = self.run_it(made, keep_server=False)
        self.assertEqual((result["server"]["stopped"], self.stopped), (False, []))

    def test_a_server_that_cannot_be_started_is_a_refusal_with_the_reason(self) -> None:
        made = self.plan()
        with mock.patch("keepcool.generate.server.ensure", side_effect=server.ServerError("ComfyUI ended before it answered")):
            self.refused(lambda: self.run_it(made), "ended before it answered")
        self.assertEqual(self.state(made)["passes"][0]["state"], "stopped")


class Redoing(Case):

    def test_a_redo_of_a_round_that_a_resumed_run_replaced_goes_on_from_the_round_that_has_all_the_pictures(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, first = self.drawn()
        self.assertEqual((first["round"], first["made"]), ("potions-01", 3))
        self._stopped_after_the_round(made)
        self.assertEqual(self.run_it(made)["round"], "potions-02")
        redone = self.redo_it("potions-01", {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((redone["round"], redone["made"]), ("potions-03", 1))
        new = self.round("potions-03")
        self.assertEqual((new["replaces"], [item["id"] for item in new["items"]]), ("potions-02", ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"]))
        self.assertTrue(any("potions-01" in line and "potions-02" in line for line in self.said), self.said)
        self.assertEqual(sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir()), ["potions-01", "potions-02", "potions-03"])
        again = self.redo_it("potions-01", {"red-potion-1": "dark"}, new_seed=["red-potion-1"])  # the same command again is the same redo
        self.assertEqual((again["round"], again.get("already_done")), ("potions-03", True))

    def test_a_redo_of_the_partial_round_names_an_item_that_only_the_resumed_run_made(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        self.run_it(made)
        redone = self.redo_it("potions-01", {"blue-potion-2": "wrong shape"}, prompt={"blue-potion-2": "round bottle"})
        self.assertEqual((redone["round"], self.round("potions-03")["replaces"]), ("potions-03", "potions-02"))

    def test_a_redo_of_a_round_that_was_made_whole_is_not_sent_to_another_round(self) -> None:
        made, first = self.drawn()
        self.redo_it(first["round"], {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual(self.round("potions-02")["replaces"], "potions-01")
        self.assertFalse(any("took the place" in line for line in self.said))

    def test_a_redo_of_a_round_that_a_run_that_stopped_made_without_the_pictures_of_since_is_refused_until_the_run_is_resumed(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        made, _ = self.drawn()
        self._stopped_after_the_round(made)
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        state = formats.read(path, "run")
        item = next(each for each in state["passes"][0]["items"] if each["item"] == "blue-potion-2")  # what the stopped run went on to make
        done = next(each for each in state["passes"][0]["items"] if each["state"] == "done")
        item.update({key: value for key, value in done.items() if key not in ("item", "seed")})
        formats.write(path, "run", state)
        with self.assertRaises(generate.GenerateError) as caught:
            self.redo_it("potions-01", {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertIn("run the plan again", str(caught.exception))
        self.assertEqual(sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir()), ["potions-01"])
    def first_round(self) -> "tuple[dict, str]":
        made, result = self.drawn()
        return made, result["round"]

    def test_a_whole_turn_draws_again_the_items_asked_for_and_makes_the_round_that_replaces_the_first(self) -> None:
        made, name = self.first_round()
        old = self.round(name)
        result = self.redo_it(name, {"red-potion-1": "too dark", "blue-potion-2": "wrong shape"}, how={"red-potion-1": "brighter"}, prompt={"red-potion-1": "bright, glowing"}, new_seed=["blue-potion-2"])
        self.assertEqual((result["stopped"], result["made"], result["failed"], result["round"], result["pass"], result["action"]), (False, 2, [], "potions-02", 2, "redo"))
        self.assertEqual(result["spent"], 6)
        new = self.round("potions-02")
        self.assertEqual((new["replaces"], [item["id"] for item in new["items"]]), (name, [item["id"] for item in old["items"]]))
        redone = {entry["id"]: entry for entry in new["redone"]}
        self.assertEqual(set(redone), {"red-potion-1", "blue-potion-2"})
        self.assertEqual((redone["red-potion-1"]["why"], redone["red-potion-1"]["how"], redone["red-potion-1"]["pass"]), ("too dark", "brighter", 1))
        self.assertIn("new seed", redone["blue-potion-2"]["how"])
        self.assertTrue((self.project / "keepcool" / "rounds" / "potions-02" / redone["red-potion-1"]["file"]).is_file())
        old_by_id, new_by_id = {item["id"]: item for item in old["items"]}, {item["id"]: item for item in new["items"]}
        for kept in ("red-potion-2", "blue-potion-1"):
            same = lambda item: {key: value for key, value in item["origin"].items() if key not in ("from", "path", "file", "commit")}  # noqa: E731
            self.assertEqual(same(new_by_id[kept]), same(old_by_id[kept]), kept)
            self.assertEqual((self.project / "keepcool" / "rounds" / "potions-02" / new_by_id[kept]["file"]).read_bytes(), (self.project / "keepcool" / "rounds" / name / old_by_id[kept]["file"]).read_bytes())
        again = new_by_id["red-potion-1"]["origin"]
        self.assertEqual((again["prompt"], again["seed"], again["pass"], again["plan"]), ("flat colours, a red potion, bright, glowing", 1, 2, made["id"]))
        self.assertEqual(again["changed"], {"prompt": "bright, glowing", "why": "too dark"})
        seed = new_by_id["blue-potion-2"]["origin"]
        self.assertEqual(seed["changed"]["seed"]["from"], 2)
        self.assertEqual(seed["seed"], seed["changed"]["seed"]["to"])
        self.assertNotEqual(seed["seed"], 2)
        self.assertEqual(seed["prompt"], old_by_id["blue-potion-2"]["origin"]["prompt"])
        self.assertEqual(self.fake.made("red-potion-1"), 2)
        self.assertEqual(self.fake.made("red-potion-2"), 1)
        self.assertEqual([entry["prompt"][3]["keepcool"]["round"] for entry in self.fake.history.values()][-2:], [f"{made['id']}-pass2"] * 2)

    def with_an_animation_that_has_parts(self, name: str) -> None:
        """Adds to a round, as it is on disk, an animation of two 4 by 4 frames with its parts file."""
        folder = self.project / "keepcool" / "rounds" / name
        (folder / "images" / "walk").mkdir()
        for number in (0, 1):
            (folder / "images" / "walk" / f"{number:03d}.png").write_bytes(png())
        (folder / "images" / "walk" / "parts.json").write_text(json.dumps({"format": "keepcool/parts", "version": 1, "parts": ["head"], "frames": [{"size": [4, 4], "masks": {"head": [1, 2]}}] * 2}), encoding="utf-8")
        document = self.round(name)
        document["items"].append({"id": "walk", "type": "animation", "subject": "walk", "frames": [{"file": f"images/walk/{number:03d}.png", "ms": 80} for number in (0, 1)], "parts": "images/walk/parts.json"})
        formats.write(folder / "round.json", "round", document)

    def test_a_redo_of_a_still_keeps_the_parts_of_an_animation_of_the_round(self) -> None:
        _, name = self.first_round()
        self.with_an_animation_that_has_parts(name)
        self.redo_it(name, {"red-potion-1": "too dark"}, prompt={"red-potion-1": "bright"})
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        walk = {item["id"]: item for item in self.round("potions-02")["items"]}["walk"]
        found = parts.load(folder, walk)
        assert found is not None
        self.assertTrue(parts.fits(found, [(4, 4), (4, 4)]))
        self.assertEqual((folder / walk["parts"]).parent, (folder / walk["frames"][0]["file"]).parent)

    def test_a_redo_says_when_the_parts_of_an_animation_are_gone_from_the_round(self) -> None:
        _, name = self.first_round()
        self.with_an_animation_that_has_parts(name)
        (self.project / "keepcool" / "rounds" / name / "images" / "walk" / "parts.json").unlink()
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "too dark"}, prompt={"red-potion-1": "bright"}), 'the parts of "walk"', "not in the round any more")

    def test_the_old_round_is_not_touched(self) -> None:
        _, name = self.first_round()
        before = (self.project / "keepcool" / "rounds" / name / "round.json").read_bytes()
        self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((self.project / "keepcool" / "rounds" / name / "round.json").read_bytes(), before)

    def test_each_item_needs_a_change_and_every_option_names_an_item_that_is_redone(self) -> None:
        _, name = self.first_round()
        executed = len(self.fake.executions)
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark", "blue-potion-1": "dark"}, new_seed=["red-potion-1"]), "nothing is changed for blue-potion-1")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, prompt={"blue-potion-1": "bright"}), "--prompt names blue-potion-1")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, negative={"blue-potion-1": "dull"}), "--negative names blue-potion-1")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, how={"blue-potion-1": "x"}, new_seed=["red-potion-1"]), "--how names blue-potion-1")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["blue-potion-1"]), "--new-seed names blue-potion-1")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"], images=2), "1 items are to be redone and --images says 2")
        self.refused(lambda: self.redo_it(name, {}), "say which items")
        self.refused(lambda: self.redo_it(name, {"nothing-9": "dark"}, new_seed=["nothing-9"]), "nothing-9")
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, prompt={"red-potion-1": "flat colours"}), "has all the words")
        self.assertEqual(len(self.fake.executions), executed)

    def test_words_are_added_to_the_negative_prompt_and_a_phrase_that_is_there_is_not_added_twice(self) -> None:
        _, name = self.first_round()
        self.redo_it(name, {"red-potion-1": "blurry"}, negative={"red-potion-1": "Photo, blur"})
        origin = {item["id"]: item for item in self.round("potions-02")["items"]}["red-potion-1"]["origin"]
        self.assertEqual((origin["negative"], origin["changed"]["negative"]), ("photo, blur", "blur"))

    def test_a_round_that_was_seen_is_not_replaced_and_nothing_is_drawn(self) -> None:
        _, name = self.first_round()
        (self.project / "keepcool" / "votes").mkdir()
        formats.write(self.project / "keepcool" / "votes" / f"{name}.json", "votes", {"round": name, "kind": "choose", "items": []})
        executed = len(self.fake.executions)
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"]), "voted")
        self.assertEqual(len(self.fake.executions), executed)

    def test_a_subject_is_redone_twice_and_the_third_is_refused_before_any_drawing(self) -> None:
        _, name = self.first_round()
        second = self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])["round"]
        third = self.redo_it(second, {"red-potion-1": "dark again"}, new_seed=["red-potion-1"])["round"]
        self.assertEqual({entry["id"]: entry["pass"] for entry in self.round(third)["redone"]}, {"red-potion-1": 2})
        executed = len(self.fake.executions)
        self.refused(lambda: self.redo_it(third, {"red-potion-1": "still dark"}, new_seed=["red-potion-1"]), "2 times already")
        self.assertEqual(len(self.fake.executions), executed)

    def test_the_pictures_of_all_the_passes_never_go_over_what_the_plan_allows(self) -> None:
        made = self.plan(subjects=["red potion"])  # 2 images, at most 6
        real = generate.read_plan  # a plan file cannot say a ceiling that is not its images times 3, so the ceiling is lowered where the plan is read
        with mock.patch.object(generate, "read_plan", lambda *arguments, **keywords: {**real(*arguments, **keywords), "at_most": 3}):
            name = self.run_it(made)["round"]
            executed = len(self.fake.executions)
            self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark", "red-potion-2": "dark"}, new_seed=["red-potion-1", "red-potion-2"]), "allows 3 pictures", "2 are used", "2 more")
            self.assertEqual(len(self.fake.executions), executed)
            result = self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((result["spent"], result["at_most"]), (3, 3))

    def test_a_redo_that_was_stopped_goes_on_and_makes_only_what_is_left(self) -> None:
        _, name = self.first_round()
        executed = len(self.fake.executions)

        def say(line: str) -> None:
            self.said.append(line)
            if "1 of 2" in line:
                raise KeyboardInterrupt

        both = {"red-potion-1": "dark", "blue-potion-1": "dark"}
        first = self.redo_it(name, both, new_seed=list(both), say=say)
        self.assertEqual((first["stopped"], first["made"], first["waiting"]), (True, 1, 1))
        self.assertIn("same redo", first["to_go_on"])
        later = self.redo_it(name, both, new_seed=list(both))
        self.assertEqual((later["round"], later["made"], later["resumed"]), ("potions-02", 2, True))
        self.assertEqual(len(self.fake.executions), executed + 2)
        self.assertEqual(later["spent"], 6, "a pass that is gone on with is not counted twice")
        again = self.redo_it(name, both, new_seed=list(both))
        self.assertEqual((again["already_done"], again["round"]), (True, "potions-02"))
        self.assertEqual(len(self.fake.executions), executed + 2)

    def test_a_different_redo_of_the_same_round_gives_up_the_one_that_was_stopped(self) -> None:
        made, name = self.first_round()

        def say(line: str) -> None:
            if "1 of 2" in line:
                raise KeyboardInterrupt

        both = {"red-potion-1": "dark", "blue-potion-1": "dark"}
        self.redo_it(name, both, new_seed=list(both), say=say)
        result = self.redo_it(name, {"red-potion-2": "dark"}, new_seed=["red-potion-2"])
        self.assertEqual((result["round"], result["made"]), ("potions-02", 1))
        states = [(one["action"], one["state"]) for one in self.state(made)["passes"]]
        self.assertEqual(states, [("run", "done"), ("redo", "abandoned"), ("redo", "done")])
        self.assertEqual(result["spent"], 4 + 1 + 1, "what the given-up pass settled still counts")

    def test_a_job_that_fails_in_a_redo_leaves_that_item_as_it_was(self) -> None:
        _, name = self.first_round()
        self.fake.explode["red-potion-1"] = ["error"]
        result = self.redo_it(name, {"red-potion-1": "dark", "blue-potion-1": "dark"}, new_seed=["red-potion-1", "blue-potion-1"])
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]], result["round"]), (1, ["red-potion-1"], "potions-02"))
        new = self.round("potions-02")
        self.assertEqual([entry["id"] for entry in new["redone"]], ["blue-potion-1"])
        self.assertEqual({item["id"]: item for item in new["items"]}["red-potion-1"]["origin"]["seed"], 1)

    def test_nothing_made_in_a_redo_makes_no_round(self) -> None:
        _, name = self.first_round()
        self.fake.explode["red-potion-1"] = ["error"]
        result = self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((result["stopped"], result["round"], len(result["failed"])), (True, None, 1))
        self.assertEqual(sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir()), [name])

    def test_a_picture_that_a_plan_did_not_draw_is_not_drawn_again(self) -> None:
        folder = self.project / "art"
        folder.mkdir()
        (folder / "red-potion.png").write_bytes(png())
        name = rounds.create(self.project, kind="choose", source={"folder": str(folder), "family": "potions"}, home=self.home).name
        self.refused(lambda: self.redo_it(name, {"red-potion": "dark"}, new_seed=["red-potion"]), "drawn by one plan")

    def test_a_recipe_or_workflow_that_changed_since_the_picture_was_drawn_is_refused(self) -> None:
        _, name = self.first_round()
        self.recipe(seeds=[1, 2, 3])
        self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"]), "changed since it was drawn", "plan for the recipe as it is now")
        self.assertEqual(len(self.fake.executions), 4)

    def test_the_server_is_kept_while_a_subject_has_a_pass_left_and_stopped_at_the_last(self) -> None:
        self.started = True
        _, name = self.first_round()
        second = self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((second["server"]["stopped"], self.stopped), (False, []))
        third = self.redo_it(second["round"], {"red-potion-1": "dark"}, new_seed=["red-potion-1"])
        self.assertEqual((third["server"]["stopped"], len(self.stopped)), (True, 1))


class Malformed(Case):
    def test_a_plan_that_is_not_there_or_not_an_id(self) -> None:
        self.refused(lambda: generate.run(self.project, "plan-20260101000000-abcd", 1, home=self.home), "no plan plan-20260101000000-abcd")
        for plan_id in ("../../etc", "plan-1", "", None):
            with self.subTest(plan=plan_id):
                self.refused(lambda: generate.run(self.project, plan_id, 1, home=self.home), "not the id of a plan")  # type: ignore[arg-type]

    def test_a_plan_file_that_is_not_sound_is_refused_and_named(self) -> None:
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "plan.json"
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            self.run_it(made)
        self.assertIn("plan.json", str(caught.exception))
        path.write_text(json.dumps({"format": "keepcool/plan", "version": 1}), encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            self.run_it(made)
        self.assertIn('"id" is missing', str(caught.exception))

    def test_a_state_file_that_is_not_sound_is_refused_and_named_and_left_alone(self) -> None:
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        path.write_text('{"format": "keepcool/run", "version": 1, "plan": 5}', encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            self.run_it(made)
        self.assertIn("state.json", str(caught.exception))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"format": "keepcool/run", "version": 1, "plan": 5}')
        self.assertEqual(self.fake.requests, [])

    def test_a_state_of_another_version_is_refused(self) -> None:
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        path.write_text(json.dumps({"format": "keepcool/run", "version": 9, "plan": made["id"], "client": "a", "passes": []}), encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            self.run_it(made)
        self.assertIn("Update the KeepCool plugin", str(caught.exception))

    def test_a_folder_that_is_not_a_project(self) -> None:
        self.refused(lambda: generate.plan(self.project / "missing", "potions"), "no such folder")
        self.refused(lambda: generate.run(self.project / "missing", "plan-20260101000000-abcd", 1), "no such folder")

    def test_a_redo_of_a_round_that_is_not_there(self) -> None:
        self.refused(lambda: self.redo_it("potions-09", {"a": "b"}, new_seed=["a"]), "no round")

    def test_a_workflow_that_is_not_the_one_of_the_pass_is_refused_when_it_is_loaded(self) -> None:
        made = self.plan(subjects=["red potion"])
        painter = mock.Mock(spec=generate._Painter)
        painter.root, painter.workflows = self.project, {}
        job = generate.read_plan(self.project, made["id"])["jobs"][0]
        self.put("workflows", "fake", {**WORKFLOW, "5": {**WORKFLOW["5"], "inputs": {**WORKFLOW["5"]["inputs"], "steps": 9}}})
        self.refused(lambda: generate._Painter.workflow_of(painter, job), "changed")


class Drawing(Case):
    def test_a_run_says_that_it_draws_for_as_long_as_it_does(self) -> None:
        made = self.plan()
        seen: "list[int]" = []
        real = generate._Painter.draw

        def draw(painter: generate._Painter) -> None:
            seen.append(len(list((self.home / server.DRAWING).glob("*.json"))))
            real(painter)

        with mock.patch.object(generate._Painter, "draw", draw):
            self.run_it(made)
        self.assertEqual((seen, list((self.home / server.DRAWING).glob("*.json"))), ([1], []))


class Hardening(Case):
    """What a project, a state file or a server that answers badly must not be able to make a run do."""

    def outside(self) -> Path:
        folder = self.project.parent / "elsewhere"
        folder.mkdir(exist_ok=True)
        return folder

    def second_save(self) -> None:
        """A workflow that saves a picture of the mask too, from a node with a lower id than the one that is titled save."""
        flow = {**WORKFLOW, "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": "mask"}, "_meta": {"title": "debug-mask"}}, "7": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": "x"}, "_meta": {"title": "save"}}}
        self.put("workflows", "fake", flow)

    def test_a_round_that_is_redone_cannot_put_a_file_outside_the_project_through_the_id_of_an_item(self) -> None:
        made, name = self.drawn()[0], "potions-01"
        path = self.project / "keepcool" / "rounds" / name / "round.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["items"][1]["id"] = "../" * 6 + "escaped"
        path.write_text(json.dumps(document), encoding="utf-8")
        asked = len(self.fake.requests)
        with self.assertRaises(GenerateError):
            self.redo_it(name, {"red-potion-1": "too dark"}, prompt={"red-potion-1": "bright"})
        self.assertEqual([each.name for each in self.project.parent.glob("escaped*")], [])
        self.assertEqual(len(self.fake.requests), asked)

    def test_a_link_for_the_folder_of_the_plans_is_not_followed_by_a_plan_or_a_run(self) -> None:
        outside = self.outside()
        for make in (link_folder, junction):
            with self.subTest(make=make.__name__):
                place = self.project / "keepcool" / "generated"
                shutil.rmtree(place, ignore_errors=True)
                make(outside, place)
                with self.assertRaises(OSError):
                    self.plan()
                self.assertEqual(list(outside.iterdir()), [])
                place.unlink() if place.is_symlink() else place.rmdir()

    def test_a_link_for_a_folder_of_a_pass_is_not_followed_and_nothing_is_drawn(self) -> None:
        outside = self.outside()
        made = self.plan()
        link_folder(outside, self.project / "keepcool" / "generated" / made["id"] / "pass-1")
        with self.assertRaises(OSError):
            self.run_it(made)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_state_file_that_is_a_link_is_not_written_through(self) -> None:
        outside = self.outside()
        made = self.plan()
        target = outside / "state.json"
        target.write_text("mine", encoding="utf-8")
        link(target, self.project / "keepcool" / "generated" / made["id"] / "state.json")
        with self.assertRaises(OSError):
            self.run_it(made)
        self.assertEqual(target.read_text(encoding="utf-8"), "mine")

    def test_the_jobs_of_a_pass_in_the_state_are_the_jobs_of_the_plan_and_no_others(self) -> None:
        made = self.plan()
        plan = generate.read_plan(self.project, made["id"])
        jobs = plan["jobs"] + [{**plan["jobs"][0], "item": "extra-1", "seed": 99}]
        one = {"number": 1, "action": "run", "state": "stopped", "started": formats.timestamp(), "retry": True, "items": [{"item": job["item"], "seed": job["seed"], "state": "waiting"} for job in jobs], "jobs": jobs}
        formats.write(self.project / "keepcool" / "generated" / made["id"] / "state.json", "run", {"plan": made["id"], "client": "gsomebodyelse", "passes": [one]})
        self.refused(lambda: self.run_it(made), "state")
        self.assertEqual((self.fake.requests, self.fake.executions), ([], []))

    def test_a_job_that_the_server_cannot_be_asked_about_once_is_looked_at_again_and_the_picture_is_drawn_once(self) -> None:
        real = Comfy.wait
        calls: "list[str]" = []

        def flaky(client: Comfy, job: str, *arguments: object, **options: object) -> str:
            calls.append(job)
            if len(calls) == 1:
                raise generate.comfy.ComfyError("The server answered with status 500.")
            return real(client, job, *arguments, **options)

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01, create=True), mock.patch.object(Comfy, "wait", flaky):
            made, result = self.drawn()
        self.assertEqual(result["failed"], [])
        self.assertEqual(self.fake.made("red-potion-1"), 1)

    def test_a_job_that_cannot_be_followed_is_taken_out_of_the_queue_before_it_is_called_failed(self) -> None:
        cancelled: "list[str]" = []
        real = Comfy.cancel

        def watched(client: Comfy, job: str) -> str:
            cancelled.append(job)
            return real(client, job)

        def broken(client: Comfy, job: str, *arguments: object, **options: object) -> str:
            raise generate.comfy.ComfyError("The server answered with status 500.")

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01, create=True), mock.patch.object(Comfy, "wait", broken), mock.patch.object(Comfy, "cancel", watched):
            result = self.run_it(self.plan())
        self.assertTrue(result["stopped"])
        self.assertGreaterEqual(len(cancelled), 1)

    def test_a_job_that_ended_while_the_server_could_not_be_asked_stays_queued_and_is_not_drawn_again(self) -> None:
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}], seeds=[1])
        made = self.plan()
        real, failing = Comfy._get, [True]

        def get(client: Comfy, path: str) -> object:
            if failing[0] and path.startswith("/history/"):
                raise comfy.ComfyError("The server answered with status 500, not 200.")
            return real(client, path)

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.4), mock.patch.object(Comfy, "_get", get):
            first = self.run_it(made)
        self.assertTrue(first["stopped"], first)
        self.assertEqual(first["failed"], [])
        self.assertEqual(self.state(made)["passes"][0]["items"][0]["state"], "queued")
        failing[0] = False
        second = self.run_it(made)
        self.assertEqual((len(self.fake.history), second["made"]), (1, 1))

    def test_a_picture_that_ended_well_and_cannot_be_fetched_fails_at_once_with_the_true_reason_and_the_others_go_on(self) -> None:
        real = Comfy._call

        def call(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
            if path.startswith("/view") and "red-potion-1" in path:
                return 404, b""
            return real(client, method, path, *arguments, **options)

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01), mock.patch.object(Comfy, "_call", call):
            made, result = self.drawn()
        self.assertFalse(result.get("stopped"), result)
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]]), (3, ["red-potion-1"]))
        self.assertIn("does not give", result["failed"][0]["reason"])
        self.assertFalse([line for line in self.said if "could not be asked" in line], self.said)
        self.assertEqual(len(self.fake.history), 4)  # nothing was sent again

    def _history_cannot_be_read(self, *names: str, only: "str | None" = None) -> "tuple[dict, list[bool]]":
        """A plan of one picture for each name, and a server whose history cannot be read (of the job of the item only, if given) while the list says so."""
        self.recipe(subjects=[{"name": name, "prompt": f"a {name}"} for name in names or ("red potion",)], seeds=[1])
        failing, sent = [True], {}
        real_get, real_submit = Comfy._get, Comfy.submit

        def submit(client: Comfy, workflow: dict, **options: object) -> str:
            sent[options["item"]] = real_submit(client, workflow, **options)
            return sent[options["item"]]

        def get(client: Comfy, path: str) -> object:
            if failing[0] and path.startswith("/history/") and (only is None or path.rsplit("/", 1)[1] == sent.get(only)):
                raise comfy.ComfyError("The server answered with status 500, not 200.")
            return real_get(client, path)

        for patch in (mock.patch.object(Comfy, "_get", get), mock.patch.object(Comfy, "submit", submit), mock.patch.object(generate, "LOOK_AGAIN_S", 0.01)):
            patch.start()
            self.addCleanup(patch.stop)
        return self.plan(), failing

    def test_a_job_that_is_not_in_the_queue_and_whose_history_cannot_be_read_stays_queued_and_is_never_drawn_twice(self) -> None:
        made, failing = self._history_cannot_be_read()
        for _ in range(2):
            result = self.run_it(made)
            self.assertTrue(result["stopped"], result)
            self.assertEqual((self.state(made)["passes"][0]["items"][0]["state"], len(self.fake.history)), ("queued", 1))
        self.assertTrue(any("cannot say" in line or "not be asked" in line for line in self.said), self.said)
        failing[0] = False
        third = self.run_it(made)
        self.assertEqual((third["made"], len(self.fake.history)), (1, 1))

    def test_a_job_that_is_found_like_that_in_three_runs_in_a_row_is_told_as_lost_and_is_not_drawn_again(self) -> None:
        made, failing = self._history_cannot_be_read()
        for _ in range(3):
            self.run_it(made)
        (item,) = self.state(made)["passes"][0]["items"]
        self.assertEqual(item["state"], "failed")
        self.assertIn("lost", item["reason"])
        self.assertIn("new plan", item["reason"])
        self.assertTrue(item["job"], "the number of the job is kept for ever")
        failing[0] = False
        again = self.run_it(made)  # a lost picture is looked for again at every later run, and taken if the server has it
        self.assertEqual((again["made"], len(self.fake.history)), (1, 1))

    def test_a_picture_that_is_told_as_lost_and_still_cannot_be_found_is_not_drawn_in_any_later_run_either(self) -> None:
        made, failing = self._history_cannot_be_read()
        results = [self.run_it(made) for _ in range(6)]
        self.assertEqual(len(self.fake.history), 1)
        last = results[-1]
        self.assertTrue(last["stopped"])
        self.assertIn("1 picture could not be had", last["why"])
        self.assertIn("output folder", last["why"])
        self.assertLess(last["to_go_on"].index("same command again"), last["to_go_on"].index("generate plan"))

    def test_a_run_that_could_not_read_the_queue_does_not_count_towards_lost_and_says_what_it_could_not_read(self) -> None:
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}], seeds=[1])
        made = self.plan()
        real, failing, sent = Comfy._get, [False], []

        def get(client: Comfy, path: str) -> object:
            if failing[0] and (path.startswith("/history/") or path.startswith("/queue")):
                raise comfy.ComfyError("The server answered with status 502, not 200.")
            return real(client, path)

        real_submit = Comfy.submit

        def submit(client: Comfy, *arguments: object, **options: object) -> str:
            sent.append(real_submit(client, *arguments, **options))
            failing[0] = True
            return sent[-1]

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01), mock.patch.object(Comfy, "_get", get), mock.patch.object(Comfy, "submit", submit):
            results = [self.run_it(made) for _ in range(4)]
            self.assertTrue(all(each["stopped"] for each in results), results)
            (item,) = self.state(made)["passes"][0]["items"]
            self.assertEqual((item["state"], item.get("job")), ("queued", sent[0]))
            self.assertIn("queue", results[-1]["why"])
            self.assertNotIn("not in the queue", results[-1]["why"])
            failing[0] = False
            third = self.run_it(made)
        self.assertEqual((third["made"], len(self.fake.history)), (1, 1))

    def _view_fails(self, *items: str, times: "int | None" = None) -> "list[int]":
        """The fetching of the finished picture of these items (all if none) is answered 404, this many times (always if None). Returns the count of the answers given."""
        real, count = Comfy._call, [0]

        def call(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
            if path.startswith("/view") and (not items or any(name in path for name in items)) and (times is None or count[0] < times):
                count[0] += 1
                return 404, b""
            return real(client, method, path, *arguments, **options)

        for patch in (mock.patch.object(Comfy, "_call", call), mock.patch.object(generate, "LOOK_AGAIN_S", 0.01)):
            patch.start()
            self.addCleanup(patch.stop)
        return count

    def test_one_failed_fetch_of_a_finished_picture_is_tried_again_and_nothing_is_drawn_twice(self) -> None:
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}], seeds=[1])
        self._view_fails(times=1)
        made, result = self.drawn()
        self.assertEqual((result["made"], len(self.fake.history)), (1, 1))

    def test_a_picture_that_cannot_be_fetched_in_three_tries_is_told_as_not_had_and_keeps_its_job_for_a_later_run_to_fetch_first(self) -> None:
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}], seeds=[1])
        count = self._view_fails(times=3)
        made = self.plan()
        first = self.run_it(made)
        self.assertEqual(count[0], 3)
        self.assertTrue(first["stopped"], first)
        self.assertIn("1 picture could not be had", first["why"])
        (item,) = self.state(made)["passes"][0]["items"]
        self.assertEqual(item["state"], "failed")
        self.assertTrue(item["job"])
        second = self.run_it(made)
        self.assertEqual((second["made"], second["stopped"], len(self.fake.history)), (1, False, 1))

    def test_a_picture_that_is_never_given_is_never_drawn_again_however_many_runs_there_are(self) -> None:
        self._view_fails()
        made = self.plan()
        for _ in range(3):
            result = self.run_it(made)
            self.assertTrue(result["stopped"], result)
            self.assertEqual(len(self.fake.history), 4)
        self.assertIn("4 pictures could not be had", result["why"])
        self.assertIn("generate plan", result["to_go_on"])

    def test_a_picture_that_is_not_given_while_the_others_are_makes_the_round_without_it_and_no_job_is_sent_again(self) -> None:
        self._view_fails("red-potion-1")
        made, result = self.drawn()
        self.assertEqual((result["made"], [each["item"] for each in result["failed"]], len(self.fake.history)), (3, ["red-potion-1"], 4))
        self.assertEqual(self.run_it(made)["already_done"], True)
        self.assertEqual(len(self.fake.history), 4)

    def test_a_job_that_is_told_as_lost_does_not_block_the_other_pictures(self) -> None:
        made, _ = self._history_cannot_be_read("red potion", "blue potion", only="red-potion-1")
        results = [self.run_it(made) for _ in range(3)]
        self.assertEqual(results[0]["stopped"], True)
        self.assertEqual((results[2]["made"], [each["item"] for each in results[2]["failed"]], len(self.fake.history)), (1, ["red-potion-1"], 2))

    def test_a_job_that_is_not_in_the_queue_and_that_the_history_says_ended_badly_is_out_and_its_picture_fails(self) -> None:
        self.fake.explode["red-potion-1"] = ["error"]
        real, first = Comfy.wait, []

        def wait(client: Comfy, job: str, *arguments: object, **options: object) -> str:
            first.append(job) if not first else None
            if options.get("timeout_s") is None and job == first[0]:  # the first job only, and only the waiting for it: the look at its history afterwards is real
                raise comfy.ComfyError("The server answered with status 500, not 200.")
            return real(client, job, *arguments, **options)

        with mock.patch.object(generate, "LOOK_AGAIN_S", 0.01), mock.patch.object(Comfy, "wait", wait):
            result = self.run_it(self.plan())
        self.assertFalse(result.get("stopped"), result)
        self.assertEqual(len(self.fake.history), 4)

    def test_a_job_that_is_not_ours_is_not_taken_out_of_the_queue_when_the_run_is_stopped(self) -> None:
        made = self.plan()
        plan = generate.read_plan(self.project, made["id"])
        one = {"number": 1, "action": "run", "state": "stopped", "started": formats.timestamp(), "retry": True, "items": [{"item": job["item"], "seed": job["seed"], "state": "queued", "job": "someone-elses-job"} for job in plan["jobs"]], "jobs": plan["jobs"]}
        formats.write(self.project / "keepcool" / "generated" / made["id"] / "state.json", "run", {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [one]})
        cancelled: "list[str]" = []
        with mock.patch.object(Comfy, "cancel", side_effect=lambda job: cancelled.append(job) or "removed"):
            painter = generate._Painter(self.project, self.project, {}, self.project / "x", one, Comfy(self.fake.address), "name", self.home, self.said.append, 0)
            painter.save = lambda: None  # type: ignore[method-assign]
            painter.cancel()
        self.assertEqual(cancelled, [])

    def test_the_server_that_a_run_started_is_not_stopped_when_the_one_that_runs_now_is_another(self) -> None:
        self.started = True
        before = {"pid": 10, "began": "a", "address": "x", "log": "y"}
        records = iter([before, {**before, "pid": 11, "began": "b"}, {**before, "pid": 11, "began": "b"}])
        with mock.patch("keepcool.generate.server.read_record", side_effect=lambda home: next(records)):
            result = self.run_it(self.plan(), keep_server=False)
        self.assertFalse(result["server"]["stopped"])
        self.assertEqual(self.stopped, [])

    def test_a_server_that_is_not_stopped_is_not_said_to_be_stopped(self) -> None:
        self.started = True
        with mock.patch("keepcool.generate.server.stop", return_value={"stopped": False, "reason": "the process that KeepCool started is gone"}):
            result = self.run_it(self.plan(), keep_server=False)
        self.assertFalse(result["server"]["stopped"])
        self.assertIn("gone", result["server"]["why"])

    def test_the_picture_of_the_node_titled_save_is_kept_and_not_the_one_of_a_node_with_a_lower_id(self) -> None:
        self.second_save()
        made, result = self.drawn()
        names = [item["file"] for item in self.round("potions-01")["items"]]
        self.assertTrue(all("mask" not in name for name in names), names)

    def test_a_job_that_saved_more_than_one_picture_says_so(self) -> None:
        self.second_save()
        self.drawn()
        self.assertTrue(any("2 pictures" in line for line in self.said), self.said)

    def test_a_run_that_stopped_after_the_round_was_made_does_not_make_a_second_round_of_the_same_pictures(self) -> None:
        made = self.plan()
        real = rounds.create

        def then_stops(*arguments: object, **options: object) -> Path:
            real(*arguments, **options)  # type: ignore[arg-type]
            raise KeyboardInterrupt

        with mock.patch.object(rounds, "create", then_stops):
            first = self.run_it(made)
        self.assertTrue(first["stopped"])
        second = self.run_it(made)
        self.assertEqual(second["round"], "potions-01")
        self.assertEqual(sorted(each.name for each in (self.project / "keepcool" / "rounds").iterdir()), ["potions-01"])

    def test_a_round_with_a_width_that_is_not_a_number_does_not_stop_the_plan(self) -> None:
        self.drawn()
        path = self.project / "keepcool" / "rounds" / "potions-01" / "round.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["items"][0]["origin"]["parameters"]["width"] = []
        path.write_text(json.dumps(document), encoding="utf-8")
        self.plan(include_approved=True)



class CommandLine(Case):
    def command(self, *arguments: str) -> "tuple[int, str, str]":
        out, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
            code = generate.main(["--help"] if not arguments else [arguments[0], "--project", str(self.project), "--home", str(self.home), *arguments[1:]])
        return code, out.getvalue(), error.getvalue()

    def test_the_door_lists_the_command_and_gives_its_help(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("door", DOOR)
        assert spec is not None and spec.loader is not None
        door = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(door)
        self.assertIn("generate", door.COMMANDS)
        done = subprocess.run([sys.executable, str(DOOR), "generate", "--help"], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0)
        for word in ("plan", "run", "redo"):
            self.assertIn(word, done.stdout)

    def test_a_plan_a_run_and_a_redo_through_the_command_line(self) -> None:
        code, out, error = self.command("plan", "--recipe", "potions", "--subject", "red potion", "--label", "cli", "--kind", "verdict")
        self.assertEqual((code, error), (0, ""))
        made = json.loads(out)
        self.assertEqual((made["images"], made["kind"], made["label"]), (2, "verdict", "cli"))
        code, out, error = self.command("run", "--plan", made["id"], "--images", "3")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("--images 2", error)
        code, out, error = self.command("run", "--plan", made["id"], "--images", "2", "--keep-server")
        self.assertEqual(code, 0, error)
        result = json.loads(out)
        self.assertEqual((result["round"], result["made"]), ("potions-01", 2))
        self.assertEqual(self.round("potions-01")["kind"], "verdict")
        code, out, error = self.command("redo", "--round", "potions-01", "--redone", "red-potion-1=too dark", "--how", "red-potion-1=brighter", "--prompt", "red-potion-1=bright", "--new-seed", "red-potion-2", "--redone", "red-potion-2=odd", "--images", "2", "--stop-server")
        self.assertEqual(code, 0, error)
        self.assertEqual((json.loads(out)["round"], json.loads(out)["made"]), ("potions-02", 2))

    def test_a_failure_in_a_run_is_exit_code_1_and_the_json_says_what(self) -> None:
        self.fake.explode["red-potion-1"] = ["error"]
        made = json.loads(self.command("plan", "--recipe", "potions", "--subject", "red potion")[1])
        code, out, error = self.command("run", "--plan", made["id"], "--images", "2")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["failed"][0]["item"], "red-potion-1")

    def test_mistakes_in_the_arguments_are_words_and_not_a_trace(self) -> None:
        code, out, error = self.command("plan", "--recipe", "missing")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("keepcool:", error)
        code, out, error = self.command("redo", "--round", "potions-01", "--redone", "no equals sign")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("--redone wants ITEM=why", error)
        code, out, error = self.command("redo", "--round", "potions-01", "--redone", "a=b", "--redone", "a=c")
        self.assertIn('names "a" twice', error)
        for arguments in (("run", "--images", "2"), ("run", "--plan", "x", "--images", "2", "--keep-server", "--stop-server")):  # the plan is not given; two ways to say what to do with the server
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                generate.main(list(arguments))


class Texts(unittest.TestCase):
    """The skill and the agent are texts that Claude Code reads: what they name must be there."""

    def test_the_agent_is_a_file_that_claude_code_reads_and_does_what_the_commands_say(self) -> None:
        path = PLUGIN / "agents" / "kc-painter.md"
        agent = front_matter(path)
        self.assertEqual(set(agent), {"name", "description", "tools", "model"})
        self.assertEqual((agent["name"], agent["model"]), ("kc-painter", "haiku"))
        self.assertEqual(agent["tools"].split(", "), ["Bash", "Read"])
        self.assertTrue(agent["description"].startswith('"') and agent["description"].endswith('"') and '"' not in agent["description"][1:-1])
        text = path.read_text(encoding="utf-8")
        for words in ("generate run", "generate redo", "--images", "to_go_on"):
            self.assertIn(words, text)

    def test_the_description_of_the_skill_is_quoted_if_it_has_a_colon(self) -> None:
        for name, value in front_matter(PLUGIN / "skills" / "kc-generate" / "SKILL.md").items():
            if not value.startswith('"'):
                self.assertNotIn(": ", value, f"{name} has a colon and a space and is not quoted")
        self.assertEqual(front_matter(PLUGIN / "skills" / "kc-generate" / "SKILL.md")["name"], "kc-generate")

    def test_every_command_and_option_the_texts_call_is_there(self) -> None:
        import importlib.util
        import re

        spec = importlib.util.spec_from_file_location("door", DOOR)
        assert spec is not None and spec.loader is not None
        door = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(door)
        out = io.StringIO()
        helps = {}
        for action in ("plan", "run", "redo"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                generate.main([action, "--help"])
            helps[action] = out.getvalue()
        for path in (PLUGIN / "skills" / "kc-generate" / "SKILL.md", PLUGIN / "agents" / "kc-painter.md", PLUGIN / "skills" / "kc-setup" / "SKILL.md"):
            text = path.read_text(encoding="utf-8")
            for name in set(re.findall(r'kc\.py" (\w+)', text)):
                self.assertIn(name, door.COMMANDS, f"{path.name} calls {name}")
            for action, options in re.findall(r"generate (plan|run|redo)([^\n]*)", text):
                for option in re.findall(r"(--[a-z-]+)", options):
                    self.assertIn(option, helps[action], f"{path.name}: generate {action} has no {option}")

    def test_the_skill_knows_the_steps_it_hands_to_the_others(self) -> None:
        text = (PLUGIN / "skills" / "kc-generate" / "SKILL.md").read_text(encoding="utf-8")
        for words in ("recipe check", "models list", "generate plan", "kc-painter", "kc-review", "kc-reviewer", "generate redo", "comfy stop", "retouch", "kc-setup", "yes"):
            self.assertIn(words, text)
        setup = (PLUGIN / "skills" / "kc-setup" / "SKILL.md").read_text(encoding="utf-8")
        for words in ("comfy status", "comfy config", "models starter", "models add", "image generation"):
            self.assertIn(words, setup)


if __name__ == "__main__":
    unittest.main()
