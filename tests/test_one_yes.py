"""One yes never sends more jobs than it says, whatever the server and the run do, and a picture that the server still has is had in the end."""

import contextlib
import json
import os
import random
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from keepcool import comfy, formats, generate, rounds, server
from keepcool.comfy import Comfy
from keepcool.generate import GenerateError

from .pictures_for_tests import png
from .test_generate import Case as GenerateCase
from .test_generate import WORKFLOW

POTION = [{"name": "red potion", "prompt": "a red potion"}]


class Case(GenerateCase):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(generate, "LOOK_AGAIN_S", 0.01)
        patch.start()
        self.addCleanup(patch.stop)

    def one_picture(self) -> dict:
        self.recipe(subjects=POTION, seeds=[1])
        return self.plan()

    def replace(self, name: str, make: object) -> None:
        """Puts a function of the client in place of its own: make gets the real one and gives the new one."""
        patch = mock.patch.object(Comfy, name, make(getattr(Comfy, name)))  # type: ignore[operator]
        patch.start()
        self.addCleanup(patch.stop)

    def view_fails(self, *items: str) -> "list[bool]":
        """The fetching of the pictures of these items (all if none) is answered 404 while the list says so."""
        failing = [True]

        def make(real: object) -> object:
            def call(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
                if failing[0] and path.startswith("/view") and (not items or any(name in path for name in items)):
                    return 404, b""
                return real(client, method, path, *arguments, **options)  # type: ignore[operator]

            return call

        self.replace("_call", make)
        return failing

    def history_fails(self) -> "list[bool]":
        failing = [True]

        def make(real: object) -> object:
            def get(client: Comfy, path: str) -> object:
                if failing[0] and path.startswith("/history/"):
                    raise comfy.ComfyError("The server answered with status 500, not 200.")
                return real(client, path)  # type: ignore[operator]

            return get

        self.replace("_get", make)
        return failing

    def names(self) -> "list[str]":
        return sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir())

    def settled(self) -> None:
        """Waits until the fake server has nothing to do."""
        end = time.monotonic() + 10
        while (self.fake.heap or self.fake.running) and time.monotonic() < end:
            time.sleep(0.01)


class Sending(Case):
    def test_the_number_of_a_job_is_in_the_state_before_the_job_is_sent(self) -> None:
        made, seen = self.one_picture(), []

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                if path == "/prompt":
                    (item,), state = self.state(made)["passes"][0]["items"], self.state(made)
                    seen.append((item["state"], item["job"] == payload["prompt_id"], [entry["job"] for entry in state["sent"]] == [payload["prompt_id"]]))
                return real(client, path, payload)  # type: ignore[operator]

            return post

        self.replace("_post", make)
        self.assertEqual(self.run_it(made)["made"], 1)
        self.assertEqual(seen, [("queued", True, True)])

    def test_the_jobs_that_were_sent_stay_in_the_state_after_their_pictures_are_had(self) -> None:
        made, _ = self.drawn()
        sent = self.state(made)["sent"]
        self.assertEqual(([(entry["pass"], entry["item"]) for entry in sent], any("out" in entry for entry in sent)), ([(1, "red-potion-1"), (1, "red-potion-2"), (1, "blue-potion-1"), (1, "blue-potion-2")], False))
        self.assertEqual(sorted(entry["job"] for entry in sent), sorted(self.fake.history))

    def test_a_server_that_answers_with_another_number_is_followed_by_that_number(self) -> None:
        made = self.one_picture()
        real = self.fake._accept
        self.fake._accept = lambda data: real({name: value for name, value in data.items() if name != "prompt_id"})  # type: ignore[method-assign]
        self.assertEqual((self.run_it(made)["made"], self.fake.taken), (1, 1))
        self.assertEqual([entry["job"] for entry in self.state(made)["sent"]], list(self.fake.history))

    def test_an_answer_to_the_sending_that_is_an_error_of_a_proxy_does_not_send_the_job_again(self) -> None:
        made = self.one_picture()

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                answer = real(client, path, payload)  # type: ignore[operator]
                return (502, b"") if path == "/prompt" else answer

            return post

        self.replace("_post", make)
        result = self.run_it(made)
        self.assertEqual((result["made"], result["stopped"], self.fake.taken), (1, False, 1))

    def test_an_answer_to_the_sending_that_never_comes_does_not_send_the_job_again(self) -> None:
        made = self.one_picture()
        self.fake.drop_after_taking = 1
        result = self.run_it(made)
        self.assertEqual((result["made"], self.fake.taken), (1, 1))

    def test_a_server_that_took_the_job_dropped_the_answer_and_forgot_it_is_not_sent_it_again(self) -> None:
        made = self.one_picture()

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                real(client, path, payload)  # type: ignore[operator]
                if path == "/prompt":
                    self.fake.restart()
                    raise comfy.Unreachable("the connection was cut")
                return 200, b""

            return post

        self.replace("_post", make)
        for _ in range(3):
            result = self.run_it(made)
        self.assertEqual((result["stopped"], self.fake.taken), (True, 1))

    def test_ctrl_c_at_the_moment_of_the_sending_does_not_draw_the_picture_twice(self) -> None:
        made, stops = self.one_picture(), [2]

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                answer = real(client, path, payload)  # type: ignore[operator]
                if path == "/prompt" and stops[0]:
                    stops[0] -= 1
                    self.settled()  # the job has ended when the run looks for it
                    raise KeyboardInterrupt
                return answer

            return post

        self.replace("_post", make)
        first = self.run_it(made)
        self.assertTrue(first["stopped"])
        self.assertNotIn("was taken out of the queue", first["why"])
        self.assertIn("looks for", first["why"])
        self.assertEqual((self.run_it(made)["made"], self.fake.taken), (1, 1))

    def test_a_job_that_could_not_be_sent_at_all_is_sent_by_the_next_run(self) -> None:
        made, dead = self.one_picture(), [True]

        def make(real: object) -> object:
            def request(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
                if dead[0] and path == "/prompt":
                    dead[0] = False
                    raise comfy._NeverSent("connection refused")
                return real(client, method, path, *arguments, **options)  # type: ignore[operator]

            return request

        self.replace("_request", make)
        self.assertTrue(self.run_it(made)["stopped"])
        self.assertEqual((self.run_it(made)["made"], self.fake.taken), (1, 1))

    def test_a_picture_that_fails_every_time_is_not_sent_more_often_than_the_plan_allows(self) -> None:
        made = self.one_picture()
        self.fake.explode["red-potion-1"] = ["error"] * 20
        results = [self.run_it(made) for _ in range(6)]
        self.assertEqual((made["at_most"], self.fake.taken), (3, 3))
        self.assertIn("3 jobs", results[-1]["failed"][0]["reason"])
        self.assertIn("generate plan", results[-1]["to_go_on"])
        self.assertNotIn("same command again", results[-1]["to_go_on"])

    def test_a_job_that_was_interrupted_by_somebody_else_counts_and_is_sent_again_by_the_next_run(self) -> None:
        made = self.one_picture()
        self.fake.delay = 0.6
        timer = threading.Timer(0.5, lambda: setattr(self.fake, "interrupt_flag", True))
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertEqual(len(self.run_it(made)["failed"]), 1)
        self.fake.delay = 0
        self.assertEqual((self.run_it(made)["made"], self.fake.taken, len(self.state(made)["sent"])), (1, 2, 2))

    def test_an_older_state_is_counted_from_what_its_items_say(self) -> None:
        made = self.plan()
        jobs = generate.read_plan(self.project, made["id"])["jobs"]
        items = [
            {"item": jobs[0]["item"], "state": "failed", "attempts": 4, "reason": "x"},
            {"item": jobs[1]["item"], "state": "failed", "attempts": 2, "job": "kept", "reason": "x"},
            {"item": jobs[2]["item"], "state": "waiting", "attempts": 6},
            {"item": jobs[3]["item"], "state": "waiting"},
        ]
        one = {"number": 1, "action": "run", "state": "stopped", "items": items, "jobs": jobs}
        formats.write(self.project / "keepcool" / "generated" / made["id"] / "state.json", "run", {"plan": made["id"], "client": generate._client_name(made["id"]), "passes": [one]})
        result = self.run_it(made)
        self.assertEqual((result["stopped"], self.fake.taken, len(self.state(made)["sent"])), (True, 0, 12))  # 4 + 2 + 6 is the 12 that the plan allows

    def test_a_state_that_lost_the_number_of_a_job_that_was_sent_does_not_send_another(self) -> None:
        made = self.one_picture()
        self.view_fails()
        self.run_it(made)
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        state = formats.read(path, "run")
        state["passes"][0]["items"][0].pop("job")
        formats.write(path, "run", state)
        self.run_it(made)
        self.assertEqual(self.fake.taken, 1)

    def test_a_list_of_sent_jobs_that_is_not_sound_is_refused(self) -> None:
        made = self.one_picture()
        self.run_it(made)
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        for bad in ([{"pass": 1, "item": "red-potion-1"}], [{"pass": 0, "item": "a", "job": "b"}], [{"pass": 1, "item": "", "job": "b"}], [{"pass": 1, "item": "a", "job": "b", "out": 1}], ["x"]):
            document = json.loads(path.read_text(encoding="utf-8"))
            document["sent"] = bad
            with self.subTest(bad=bad), self.assertRaises(formats.FormatError):
                formats.write(path.with_name("other.json"), "run", {name: value for name, value in document.items() if name not in ("format", "kind", "version")})


class NotHad(Case):
    def test_pictures_that_cannot_be_fetched_are_not_drawn_again_after_the_server_restarted(self) -> None:
        self.view_fails()
        made = self.plan()
        for _ in range(4):
            result = self.run_it(made)
            self.settled()
            self.fake.restart()
        self.assertEqual((result["stopped"], self.fake.taken), (True, 4))
        self.assertIn("output folder", result["failed"][0]["reason"])
        self.assertIn("new plan", result["failed"][0]["reason"])

    def test_a_picture_that_was_told_as_lost_is_not_drawn_again_after_the_server_restarted(self) -> None:
        made, failing = self.one_picture(), self.history_fails()
        for _ in range(3):
            self.run_it(made)
        self.fake.restart()
        failing[0] = False
        result = self.run_it(made)
        self.assertEqual((result["made"], self.fake.taken), (0, 1))
        self.assertTrue(self.state(made)["passes"][0]["items"][0]["job"])

    def test_one_picture_whose_fetch_gets_no_answer_does_not_stop_the_others(self) -> None:
        def make(real: object) -> object:
            def request(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
                if path.startswith("/view") and "red-potion-1" in path:
                    raise comfy._Dropped("timed out")
                return real(client, method, path, *arguments, **options)  # type: ignore[operator]

            return request

        self.replace("_request", make)
        result = self.run_it(self.plan())
        self.assertEqual((result["stopped"], result["made"], [each["item"] for each in result["failed"]]), (False, 3, ["red-potion-1"]))
        self.assertNotIn("Start ComfyUI", result["to_go_on"])

    def test_a_fetch_that_gets_no_answer_from_a_server_that_is_gone_still_ends_the_run(self) -> None:
        self.down_s = 0.2

        def make(real: object) -> object:
            def request(client: Comfy, method: str, path: str, *arguments: object, **options: object) -> "tuple[int, bytes]":
                if path.startswith("/view"):
                    self.fake.stop()
                return real(client, method, path, *arguments, **options)  # type: ignore[operator]

            return request

        self.replace("_request", make)
        result = self.run_it(self.plan())
        self.assertEqual((result["stopped"], result["made"], result["waiting"], self.fake.taken), (True, 0, 4, 1))

    def test_redos_that_were_given_up_with_a_job_that_was_sent_never_pass_what_the_plan_allows(self) -> None:
        made = self.one_picture()
        self.run_it(made)
        self.history_fails()
        spent = []
        for turn in range(5):
            with contextlib.suppress(GenerateError):
                self.redo_it("potions-01", {"red-potion-1": f"why {turn}"}, prompt={"red-potion-1": "shiny"})
            spent.append(self.fake.taken)
        self.assertEqual((made["at_most"], spent[-1]), (3, 3), spent)


class AfterTheRound(Case):
    def test_a_picture_that_is_had_later_is_put_in_a_round_that_takes_the_place_of_the_first(self) -> None:
        failing = self.view_fails("red-potion-1")
        made, first = self.drawn()
        self.assertEqual((first["made"], first["not_had"]), (3, ["red-potion-1"]))
        failing[0] = False
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], second["replaced_round"], self.fake.taken), ("potions-02", 4, "potions-01", 4))
        self.assertEqual([item["id"] for item in self.round("potions-02")["items"]], ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"])
        third = self.run_it(made)
        self.assertEqual((third["already_done"], third["round"], third.get("not_had", []), self.names()), (True, "potions-02", [], ["potions-01", "potions-02"]))

    def test_a_picture_that_is_had_after_somebody_saw_the_round_is_put_in_a_round_beside_it(self) -> None:
        failing = self.view_fails("red-potion-1")
        made, _ = self.drawn()
        (self.project / "keepcool" / "rounds" / "potions-01" / "answers.json").write_text("{}", encoding="utf-8")
        failing[0] = False
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], second.get("replaced_round")), ("potions-02", 4, None))
        self.assertNotIn("replaces", self.round("potions-02"))

    def test_a_run_that_only_fetches_draws_nothing_of_what_failed_and_needs_no_recipe_that_is_as_it_was(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        failing = self.view_fails("red-potion-1")
        made, _ = self.drawn()
        failing[0] = False
        self.recipe(seeds=[1, 2, 3])
        second = self.run_it(made)
        self.assertEqual((second["made"], second["round"], [each["item"] for each in second["failed"]], self.fake.taken), (3, "potions-02", ["blue-potion-2"], 4))

    def test_a_run_that_finds_nothing_says_which_are_not_had_and_what_helps(self) -> None:
        self.view_fails("red-potion-1")
        made, _ = self.drawn()
        again = self.run_it(made)
        self.assertEqual((again["already_done"], again["round"], again["not_had"], self.fake.taken), (True, "potions-01", ["red-potion-1"], 4))
        self.assertIn("same command again", again["to_go_on"])
        self.assertIn("draws nothing", again["to_go_on"])
        self.assertIn("generate plan", again["to_go_on"])

    def test_looking_for_what_is_not_had_starts_no_server(self) -> None:
        self.view_fails("red-potion-1")
        made, _ = self.drawn()
        asked = []

        def ensure(*arguments: object, **options: object) -> object:
            asked.append(options.get("start_it", True))
            raise server.ServerError("ComfyUI is not running.")

        with mock.patch.object(generate.server, "ensure", ensure):
            again = self.run_it(made)
        self.assertEqual((again["already_done"], again["not_had"], asked), (True, ["red-potion-1"], [False]))

    def test_on_another_machine_the_server_is_looked_for_at_the_end_of_the_tunnel_if_that_answers(self) -> None:
        for answers in (True, False):
            with mock.patch.object(generate.remote, "in_use", return_value=True), mock.patch.object(generate.remote, "status", return_value={"tunnel": {"answers": answers, "address": "http://127.0.0.1:9"}}):
                client = generate._running_server(self.home)
            self.assertEqual(client and client.address, "http://127.0.0.1:9" if answers else None)

    def test_a_job_that_turns_out_to_have_ended_badly_is_told_so_and_not_sent_by_a_run_that_is_done(self) -> None:
        self.view_fails("red-potion-1")
        made, _ = self.drawn()
        job = next(each["job"] for each in self.state(made)["passes"][0]["items"] if each["item"] == "red-potion-1")
        self.fake.history[job]["status"] = {"status_str": "error", "completed": False, "messages": [["execution_error", {"exception_message": "broken"}]]}
        again = self.run_it(made)
        self.assertEqual((again["already_done"], again.get("not_had", []), self.fake.taken), (True, [], 4))

    def test_a_stop_while_the_round_is_made_again_is_gone_on_with_and_draws_nothing(self) -> None:
        self.fake.explode["blue-potion-2"] = ["error"]
        failing = self.view_fails("red-potion-1")
        made, _ = self.drawn()
        failing[0] = False
        with mock.patch.object(rounds, "create", side_effect=KeyboardInterrupt):
            self.assertTrue(self.run_it(made)["stopped"])
        second = self.run_it(made)
        self.assertEqual((second["round"], second["made"], self.fake.taken), ("potions-02", 3, 4))

    def test_a_redo_looks_for_what_is_not_had_first_and_says_to_run_the_plan_again_when_it_is_had(self) -> None:
        failing = self.view_fails("red-potion-1")
        made, _ = self.drawn()
        failing[0] = False
        said = self.refused(lambda: self.redo_it("potions-01", {"red-potion-2": "dark"}, new_seed=["red-potion-2"]), "red-potion-1", "run the plan again")
        self.assertIn(f"--plan {made['id']} --images 4", said)
        self.assertEqual(self.fake.taken, 4)
        self.assertEqual(self.run_it(made)["round"], "potions-02")
        self.assertEqual(self.redo_it("potions-01", {"red-potion-2": "dark"}, new_seed=["red-potion-2"])["round"], "potions-03")

    def test_a_redo_of_a_picture_that_is_not_had_says_so_and_what_helps(self) -> None:
        self.view_fails("red-potion-1")
        self.drawn()
        self.refused(lambda: self.redo_it("potions-01", {"red-potion-1": "not had"}, new_seed=["red-potion-1"]), "not had", "generate run", "generate plan")
        self.assertEqual(self.fake.taken, 4)

    def test_a_redo_of_the_others_goes_on_when_what_is_not_had_cannot_be_had(self) -> None:
        self.view_fails("red-potion-1")
        self.drawn()
        self.assertEqual(self.redo_it("potions-01", {"red-potion-2": "dark"}, new_seed=["red-potion-2"])["round"], "potions-02")

    def both(self) -> dict:
        return self.redo_it("potions-01", {"red-potion-1": "bad", "blue-potion-1": "bad"}, prompt={"red-potion-1": "shiny", "blue-potion-1": "shiny"})

    def test_the_same_redo_again_fetches_what_was_not_had_and_makes_the_round_again(self) -> None:
        self.drawn()
        failing = self.view_fails("red-potion-1")
        first = self.both()
        self.assertEqual((first["round"], first["made"], first["not_had"], self.fake.taken), ("potions-02", 1, ["red-potion-1"], 6))
        self.assertIn("same redo again", first["to_go_on"])
        again = self.both()
        self.assertEqual((again["already_done"], again["not_had"], self.fake.taken), (True, ["red-potion-1"], 6))
        failing[0] = False
        second = self.both()
        self.assertEqual((second["round"], second["made"], second["replaced_round"], self.fake.taken), ("potions-03", 2, "potions-02", 6))
        new = self.round("potions-03")
        self.assertEqual((new["replaces"], {item["id"]: item["origin"].get("pass") for item in new["items"]}), ("potions-02", {"red-potion-1": 2, "red-potion-2": None, "blue-potion-1": 2, "blue-potion-2": None}))
        third = self.both()
        self.assertEqual((third["already_done"], third["round"], self.names()), (True, "potions-03", ["potions-01", "potions-02", "potions-03"]))

    def test_a_redo_whose_round_was_seen_is_made_again_beside_it(self) -> None:
        self.drawn()
        failing = self.view_fails("red-potion-1")
        self.both()
        (self.project / "keepcool" / "rounds" / "potions-02" / "answers.json").write_text("{}", encoding="utf-8")
        failing[0] = False
        second = self.both()
        self.assertEqual((second["round"], second["made"], second.get("replaced_round"), self.fake.taken), ("potions-03", 2, None, 6))
        self.assertEqual(self.round("potions-03")["replaces"], "potions-01")


class Words(Case):
    def test_when_no_picture_could_be_fetched_the_same_command_is_said_before_a_new_plan(self) -> None:
        failing = self.view_fails()
        made = self.plan()
        said = self.run_it(made)["to_go_on"]
        self.assertLess(said.index(f"--plan {made['id']} --images 4"), said.index("generate plan"))
        self.assertIn("draws nothing", said)
        failing[0] = False
        self.assertEqual((self.run_it(made)["made"], self.fake.taken), (4, 4))

    def test_the_new_plan_that_is_advised_has_the_options_of_the_plan(self) -> None:
        formats.write(self.project / "keepcool" / "registry.json", "registry", {"approved": [{"id": "potions/red-potion", "family": "potions", "subject": "red potion", "type": "image", "round": "potions-01", "item": "red-potion-1", "files": {"file": "a.png"}, "origin": {"from": "folder"}, "approved": "2026-01-31T09:30:00Z"}]})
        self.view_fails()
        said = self.run_it(self.plan(subjects=["red potion"], include_approved=True, kind="verdict", label="a label"))["to_go_on"]
        self.assertIn("--recipe potions --subject 'red potion' --all --kind verdict --label 'a label'", said)
        self.assertNotIn("blue", said)

    def test_a_plan_without_options_is_advised_without_all(self) -> None:
        self.view_fails()
        self.assertNotIn("--all", self.run_it(self.plan())["to_go_on"])

    def test_the_names_in_a_command_that_is_advised_cannot_end_it(self) -> None:
        self.recipe(subjects=[{"name": "it's $(a) potion", "prompt": "x"}], seeds=[1])
        self.view_fails()
        self.assertIn("""--subject 'it'"'"'s $(a) potion'""", self.run_it(self.plan())["to_go_on"])

    def test_what_is_not_had_in_a_redo_is_told_with_the_redo_and_not_with_a_plan(self) -> None:
        self.drawn()
        failing = self.view_fails()
        again = lambda: self.redo_it("potions-01", {"red-potion-1": "too dark"}, prompt={"red-potion-1": "shiny"})  # noqa: E731
        said = again()["to_go_on"]
        self.assertIn("same redo again", said)
        self.assertIn("generate redo --project <project> --round potions-01 --redone 'red-potion-1=too dark' --prompt red-potion-1=shiny", said)
        self.assertNotIn("generate plan", said)
        failing[0] = False
        self.assertEqual((again()["round"], self.fake.taken), ("potions-02", 5))


class Killed(BaseException):
    """The process of a run was killed: nothing more of it happens."""


class Chaos:
    """A server that is a few dicts, asked without a wire, which does what servers do at their worst, by chance from a seed.

    It takes a job and drops the answer, or answers 502, with or without having taken it; it fails a job, runs out of memory, says that
    it cannot read its history or its queue, forgets all when it is restarted, does not give a picture, gives numbers of its own;
    and a request may be the one at which the run is stopped or killed, before or after the server got it.
    """

    def __init__(self, chance: random.Random) -> None:
        self.chance, self.calm = chance, False
        self.own_numbers = chance.random() < 0.15  # an older server, that does not honour the number that is sent
        self.fails, self.stops, self.keeps, self.restarts = (chance.choice(shares) for shares in ((0.05, 0.2, 0.8), (0.0, 0.02, 0.08), (0.05, 0.3, 0.9), (0.0, 0.01, 0.04)))  # each server is bad in its own way
        self.pending: "list[tuple]" = []
        self.running: "tuple | None" = None
        self.interrupted = False
        self.history: "dict[str, dict]" = {}
        self.files: "dict[str, bytes]" = {}
        self.received: "list[tuple[str, str]]" = []  # the round and the item of each job that it got, whatever came of it
        self.made: "dict[tuple[str, str], list[str]]" = {}  # the jobs that made the picture of an item of a pass
        self.count = 0

    def luck(self, share: float) -> bool:
        return not self.calm and self.chance.random() < share

    def restart(self) -> None:
        self.pending, self.running, self.history, self.interrupted = [], None, {}, False

    def step(self) -> None:
        """Time goes on: the job that runs may end, and the next one may begin."""
        if self.running is not None and (self.calm or self.interrupted or self.luck(0.6)):
            (number, job, prompt, extra, outputs), self.running = self.running, None
            mine = extra["keepcool"]
            key = (mine["round"], mine["item"])
            bad = "execution_interrupted" if self.interrupted else "execution_error" if self.luck(self.fails) else None
            self.interrupted = False
            saved = {}
            if bad is None:
                name = f"{mine['item']}-{len(self.files)}.png"
                self.files[name] = png(bytes([len(self.files) % 250, 80, 160, 255]))
                self.made.setdefault(key, []).append(job)
                saved = {"6": {"images": [{"filename": name, "subfolder": "", "type": "output"}]}}
            messages = [["execution_success", {}]] if bad is None else [[bad, {"exception_message": "out of memory" if self.luck(0.3) else "it broke", "exception_type": "RuntimeError"}]]
            self.history[job] = {"prompt": [number, job, prompt, extra, outputs], "outputs": saved, "status": {"status_str": "success" if bad is None else "error", "completed": bad is None, "messages": messages}}
        if self.running is None and self.pending and (self.calm or self.luck(0.8)):
            self.running = self.pending.pop(0)

    def request(self, client: Comfy, method: str, path: str, body: "bytes | None" = None, headers: "dict | None" = None, limit: "int | None" = None) -> "tuple[int, bytes]":
        self.step()
        if self.luck(self.restarts):
            self.restart()
        if self.luck(self.stops):
            raise KeyboardInterrupt if self.chance.random() < 0.6 else Killed
        trouble = self.chance.random() if not self.calm else 1.0
        if trouble < 0.02:
            raise comfy._NeverSent("connection refused")
        if trouble < 0.05:
            raise comfy._Dropped("timed out")  # it went out, and the server did not get it
        if trouble < 0.08:
            return 502, b""
        answer = self.answer(method, urlsplit(path), json.loads(body) if body else {})
        if trouble < 0.12:
            raise comfy._Dropped("the connection was cut")
        if trouble < 0.15:
            return 502, b""
        if trouble < 0.16:
            return 200, b"<html>a proxy</html>"
        if trouble < 0.17 and method == "POST":
            raise KeyboardInterrupt
        if trouble < 0.18 and method == "POST":
            raise Killed
        return answer

    def answer(self, method: str, path: object, data: dict) -> "tuple[int, bytes]":
        def said(value: object) -> "tuple[int, bytes]":
            return 200, json.dumps(value).encode()

        where = path.path  # type: ignore[attr-defined]
        if where == "/system_stats":
            return said({"system": {"comfyui_version": "1"}, "devices": []})
        if where == "/queue" and method == "GET":
            return (500, b"") if self.luck(0.04) else said({"queue_running": [list(self.running)] if self.running else [], "queue_pending": [list(each) for each in self.pending]})
        if where == "/queue":
            self.pending = [each for each in self.pending if each[1] not in data["delete"]]
            return 200, b""
        if where == "/interrupt":
            self.interrupted = bool(self.running and self.running[1] == data["prompt_id"])
            return 200, b""
        if where == "/free":
            return 200, b""
        if where == "/history":
            return (500, b"") if self.luck(0.08) else said({job: entry for job, entry in self.history.items()})
        if where.startswith("/history/"):
            job = where.removeprefix("/history/")
            return (500, b"") if self.luck(0.08) else said({job: self.history[job]} if job in self.history else {})
        if where == "/view":
            content = self.files.get(parse_qs(path.query)["filename"][0])  # type: ignore[attr-defined]
            return (404, b"") if content is None or self.luck(self.keeps) else (200, content)
        assert where == "/prompt", where
        if self.luck(0.04):
            return 400, json.dumps({"error": {"message": "refused"}, "node_errors": {}}).encode()
        self.count += 1
        job = f"own-{self.count}" if self.own_numbers else data["prompt_id"]
        extra = {**data["extra_data"], "client_id": data["client_id"]}
        self.received.append((extra["keepcool"]["round"], extra["keepcool"]["item"]))
        self.pending.append((self.count, job, data["prompt"], extra, ["6"]))
        return said({"prompt_id": job, "number": self.count, "node_errors": {}})


class AtRandom(unittest.TestCase):
    """The rule, against a server at its worst and runs that are stopped anywhere."""

    ROUNDS = 300

    def setUp(self) -> None:
        for patch in (
            mock.patch.object(generate, "LOOK_AGAIN_S", 0),
            mock.patch.object(generate, "STOP_LOOK_S", 0),
            mock.patch.object(generate, "ROOM_POLL_S", 0),
            mock.patch.object(generate.recipes, "check", lambda *arguments: {"ok": True, "problems": []}),
            mock.patch.object(generate.server, "wait_until_free", lambda *arguments, **options: {"free": True}),
            mock.patch.object(rounds, "_git", lambda *arguments: (None, [], False)),
            mock.patch.object(os, "fsync", lambda handle: None),
            mock.patch.object(Comfy, "_request", lambda client, *arguments, **options: self.chaos.request(client, *arguments, **options)),
            mock.patch.object(generate.server, "ensure", lambda *arguments, **options: (Comfy("http://127.0.0.1:1", poll_s=0, settle_s=0, lost_polls=2, lost_s=0, down_s=0), False)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def one_round(self, seed: int, base: Path) -> "tuple[int, int, int]":
        chance = random.Random(seed)
        self.chaos = chaos = Chaos(chance)
        project, home = base / "game", base / "home"
        (project / "keepcool" / "workflows").mkdir(parents=True)
        home.mkdir()
        (project / "keepcool" / "workflows" / "fake.json").write_text(json.dumps(WORKFLOW), encoding="utf-8")
        subjects = [{"name": name, "prompt": f"a {name}"} for name in ("red potion", "blue potion")[: chance.choice((1, 2))]]
        formats.write(project / "keepcool" / "recipes" / "potions.json", "recipe", {"family": "potions", "workflow": "fake", "subjects": subjects, "seeds": [1], "parameters": {"width": 512, "height": 512, "steps": 5, "checkpoint": "alpha.safetensors"}})
        made = generate.plan(project, "potions", home=home, models_folder=base)
        quiet = {"home": home, "say": lambda line: None}

        def run() -> dict:
            return generate.run(project, made["id"], made["images"], **quiet)  # type: ignore[arg-type]

        def check() -> None:
            self.assertLessEqual(len(chaos.received), made["at_most"], f"seed {seed}: more jobs were sent than the plan allows")
            for key, jobs in chaos.made.items():
                self.assertLessEqual(len(jobs), 1, f"seed {seed}: the picture of {key} was made {len(jobs)} times for one yes")

        name = None
        for turn in range(chance.randint(2, 7)):
            try:
                if name is not None and chance.random() < 0.6:
                    items = [item["id"] for item in rounds.read(project / "keepcool" / "rounds" / name)["items"]]
                    item = chance.choice(items)
                    result = generate.redo(project, name, {item: chance.choice(("dark", "odd"))}, prompt={item: "shiny"}, **quiet)  # type: ignore[arg-type]
                else:
                    result = run()
                name = result.get("round") or name
            except (GenerateError, KeyboardInterrupt, Killed):
                pass
            check()
            for _ in range(chance.randint(0, 3)):
                chaos.step()
            if chance.random() < 0.15:
                chaos.restart()
        chaos.calm = True
        for _ in range(20):
            chaos.step()
        for _ in range(3):  # the server is well now: whatever it still has is fetched, and nothing more than the yes is sent
            with contextlib.suppress(GenerateError):
                run()
        check()
        state = formats.read(project / "keepcool" / "generated" / made["id"] / "state.json", "run")
        had = {each["item"]: each for each in state["passes"][0]["items"]}
        for (round_name, item), jobs in chaos.made.items():
            if round_name == made["id"] and jobs[0] in chaos.history and not chaos.own_numbers:
                self.assertEqual(had[item]["state"], "done", f"seed {seed}: the server has the picture of {item}, and it was not collected: {had[item]}")
        for each in had.values():
            if each["state"] == "done":
                self.assertTrue((project / "keepcool" / "generated" / made["id"] / each["file"]).is_file(), seed)
        return len(chaos.received), sum(len(jobs) for jobs in chaos.made.values()), sum(each["state"] == "done" for each in had.values())

    def test_one_yes_never_sends_more_than_it_says_and_what_the_server_has_is_had(self) -> None:
        totals = [0, 0, 0]
        for seed in range(self.ROUNDS):
            base = Path(tempfile.mkdtemp()).resolve()
            try:
                totals = [before + now for before, now in zip(totals, self.one_round(seed, base))]
            finally:
                shutil.rmtree(base, ignore_errors=True)
        received, made, done = totals
        self.assertGreater(done, self.ROUNDS // 2, "the rounds were so bad that they tell nothing")
        self.assertGreater(received, made, "no job ever failed")


if __name__ == "__main__":
    unittest.main()
