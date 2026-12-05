"""What a run does when the server answers badly, when the claim of the run is another's, and what it tells when it cannot look: the cases in which a finished picture could be lost or drawn twice, or a yes could be gone over."""

import _thread
import contextlib
import json
import threading
import time
from unittest import mock

from keepcool import comfy, formats, generate
from keepcool.comfy import Comfy

from .test_one_yes import Case


class Sending(Case):
    def test_a_4xx_answer_to_the_sending_is_a_job_that_was_not_accepted_and_the_next_run_sends_it(self) -> None:
        for status in (401, 403, 404, 429):
            with self.subTest(status=status):
                self.recipe(seeds=[status, status + 1])
                made = self.plan()
                before = self.fake.taken
                self.fake.override["/prompt"] = (status, b"busy")
                result = self.run_it(made)
                self.assertEqual((result["stopped"], self.fake.taken - before, len(result["failed"])), (True, 0, 4))
                for each in result["failed"]:
                    self.assertIn(str(status), each["reason"])
                    self.assertNotIn("restarted", each["reason"])
                self.assertNotIn("not_had", result)
                self.fake.override.pop("/prompt")
                again = self.run_it(made)
                self.assertEqual((again["stopped"], again["made"], self.fake.taken - before, again["spent"]), (False, 4, 4, 8), "the four that failed count, and the four that were drawn")

    def test_a_5xx_answer_after_which_the_server_has_no_job_is_a_job_that_was_not_accepted(self) -> None:
        for status in (500, 503):
            with self.subTest(status=status):
                self.recipe(seeds=[status, status + 1])
                made = self.plan()
                before = self.fake.taken
                self.fake.override["/prompt"] = (status, b"busy")
                result = self.run_it(made)
                self.assertEqual((result["stopped"], self.fake.taken - before, len(result["failed"])), (True, 0, 4))
                self.assertTrue(all(str(status) in each["reason"] and "not accepted" in each["reason"] for each in result["failed"]), result["failed"])
                self.assertNotIn("not_had", result)
                self.fake.override.pop("/prompt")
                again = self.run_it(made)
                self.assertEqual((again["stopped"], again["made"], self.fake.taken - before), (False, 4, 4))

    def test_a_5xx_answer_after_which_the_server_has_the_job_follows_that_job(self) -> None:
        made = self.one_picture()

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                answer = real(client, path, payload)  # type: ignore[operator]
                return (503, b"") if path == "/prompt" else answer

            return post

        self.replace("_post", make)
        result = self.run_it(made)
        self.assertEqual((result["made"], result["stopped"], self.fake.taken), (1, False, 1))
        self.assertTrue(any("503" in line and "followed" in line for line in self.said), self.said)

    def test_a_5xx_answer_after_which_nothing_can_be_looked_at_stops_the_run_and_sends_nothing_more(self) -> None:
        self.recipe(seeds=[1])
        made = self.plan()
        posts = []

        def make(real: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                if path != "/prompt":
                    return real(client, path, payload)  # type: ignore[operator]
                posts.append(payload["prompt_id"])
                self.fake.override["/queue"] = (500, b"")  # the job did not get there, and the queue cannot be read afterwards
                return 503, b""

            return post

        self.replace("_post", make)
        result = self.run_it(made)
        self.assertEqual((result["stopped"], len(posts), self.fake.taken, len(result["not_had"])), (True, 1, 0, 1))
        self.assertIn("503", result["why"])
        self.assertIn("could not be read", result["why"])
        (item,) = [each for each in self.state(made)["passes"][0]["items"] if each["item"] == result["not_had"][0]]
        self.assertEqual((item["state"], item["job"]), ("failed", posts[0]))

    def test_a_5xx_answer_from_a_server_that_gives_its_own_numbers_finds_the_job_it_took_and_ended(self) -> None:
        made = self.one_picture()
        self.fake.drop_after_taking = 0
        self.fake.comfyui_version = "0.3.10"  # a version before the one that keeps the numbers
        real = self.fake._accept
        self.fake._accept = lambda data: real({name: value for name, value in data.items() if name != "prompt_id"})  # type: ignore[method-assign]

        def make(real_post: object) -> object:
            def post(client: Comfy, path: str, payload: dict) -> "tuple[int, bytes]":
                answer = real_post(client, path, payload)  # type: ignore[operator]
                if path == "/prompt":
                    self.settled()  # the job is over before anybody looks for it, under the number that the server gave it
                    return 502, b""
                return answer

            return post

        self.replace("_post", make)
        result = self.run_it(made)
        self.assertEqual((result["made"], self.fake.taken), (1, 1))


class AClaimThatIsAnothers(Case):
    def test_a_run_whose_claim_was_taken_over_writes_nothing_more_and_sends_nothing_more(self) -> None:
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        posts = []

        def make(real: object) -> object:
            def post(client: Comfy, p: str, payload: dict) -> "tuple[int, bytes]":
                if p == "/prompt":
                    posts.append(payload["prompt_id"])
                    if len(posts) == 1:  # a run on another machine, whose claim is written over this one's
                        state = formats.read(path, "run")
                        state["runner"] = {"pid": 1, "began": "", "token": "another"}
                        formats.write(path, "run", state)
                return real(client, p, payload)  # type: ignore[operator]

            return post

        self.replace("_post", make)
        result = self.run_it(made)
        self.assertEqual((result["stopped"], len(posts), self.fake.taken), (True, 1, 1))
        self.assertIn("took over", result["why"])
        state = formats.read(path, "run")
        self.assertEqual(state["runner"]["token"], "another", "the claim of the other run was not written over")

    def test_what_the_file_lists_as_sent_is_added_to_what_the_run_has_and_never_taken_away(self) -> None:
        made = self.plan()
        path = self.project / "keepcool" / "generated" / made["id"] / "state.json"
        self.run_it(made)
        state = formats.read(path, "run")
        mine = {"runner": {"pid": 1, "began": "", "token": "t"}, "sent": [dict(state["sent"][0])], "passes": []}
        there = {**state, "runner": {"pid": 2, "began": "", "token": "t"}, "sent": [dict(entry) for entry in state["sent"]]}
        formats.write(path, "run", there)
        self.assertTrue(generate._latest(path, mine))
        self.assertEqual([entry["job"] for entry in mine["sent"]], [entry["job"] for entry in state["sent"]])
        self.assertFalse(generate._latest(path, {**mine, "runner": {"pid": 1, "began": "", "token": "not-t"}}))


class WhereTheServerIs(Case):
    def test_a_server_that_cannot_be_asked_is_told_apart_from_one_that_does_not_have_the_picture(self) -> None:
        tunnel = {"answers": True, "address": self.fake.address, "standing": True}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("keepcool.generate.remote.in_use", return_value=True))
            stack.enter_context(mock.patch("keepcool.generate.remote.start", side_effect=lambda home: {"address": self.fake.address, "started": False, "pid": None}))
            stack.enter_context(mock.patch("keepcool.generate.remote.status", side_effect=lambda home: {"kc": {"ok": True, "comfy": {"running": True}}, "tunnel": tunnel}))
            made = self.plan()
            failing = self.view_fails("red-potion-1")
            first = self.run_it(made)
            self.assertEqual(first["not_had"], ["red-potion-1"])
            failing[0] = False
            tunnel["answers"] = False  # the laptop slept: the tunnel is gone
            closed = self.run_it(made)
            self.assertEqual(closed["not_had"], ["red-potion-1"])
            self.assertIn("remote start", closed["to_go_on"])
            self.assertIn("nothing was looked for", closed["to_go_on"])
            tunnel["answers"] = True
            self.assertEqual(self.run_it(made)["made"], 4, "with the tunnel open the same command gets the picture")

    def test_the_same_when_no_local_server_runs(self) -> None:
        made = self.plan()
        failing = self.view_fails("red-potion-1")
        self.run_it(made)
        failing[0] = False
        with mock.patch.object(generate, "_running_server", return_value=None):
            closed = self.run_it(made)
        self.assertIn("comfy start", closed["to_go_on"])
        self.assertNotIn("remote start", closed["to_go_on"])

    def test_one_that_was_asked_and_does_not_have_the_picture_says_what_it_said_before(self) -> None:
        made = self.plan()
        self.view_fails("red-potion-1")
        self.run_it(made)
        answer = self.run_it(made)
        self.assertNotIn("nothing was looked for", answer["to_go_on"])


class TheServerIsKept(Case):
    def run_that_started_the_server(self, **options: object) -> dict:
        self.started = True
        with mock.patch.object(generate.server, "read_record", return_value={"pid": 5, "began": "x"}):
            return self.run_it(self.made, **options)

    def test_a_server_that_this_run_started_is_not_stopped_while_a_picture_is_not_had_even_if_asked(self) -> None:
        self.made = self.plan()
        self.view_fails("red-potion-1")
        result = self.run_that_started_the_server(keep_server=False)
        self.assertEqual(result["not_had"], ["red-potion-1"])
        self.assertEqual((self.stopped, result["server"]["stopped"], result["server"]["started_by_this_run"]), ([], False, True))
        self.assertIn("comfy stop", result["server"]["why"])
        self.assertIn("red-potion-1", result["server"]["why"])

    def test_a_redo_that_is_the_last_of_its_subjects_keeps_the_server_while_a_picture_is_not_had(self) -> None:
        made, first = self.drawn()
        redone = self.redo_it(first["round"], {"red-potion-1": "bad", "blue-potion-1": "bad"}, new_seed=["red-potion-1", "blue-potion-1"])
        self.view_fails("red-potion-1")
        self.started = True
        with mock.patch.object(generate.server, "read_record", return_value={"pid": 5, "began": "x"}):
            last = self.redo_it(redone["round"], {"red-potion-1": "bad again", "blue-potion-1": "bad again"}, prompt={"red-potion-1": "shiny", "blue-potion-1": "shiny"})
        self.assertEqual((last["not_had"], self.stopped, last["server"]["stopped"]), (["red-potion-1"], [], False))

    def test_a_server_that_this_run_started_is_still_stopped_when_every_picture_is_had(self) -> None:
        self.made = self.plan()
        result = self.run_that_started_the_server(keep_server=False)
        self.assertEqual((result["server"]["stopped"], len(self.stopped)), (True, 1))


class AStoppedRedo(Case):
    def test_a_stopped_redo_is_found_again_when_the_run_that_went_on_made_the_round_in_its_place(self) -> None:
        failing = self.view_fails("red-potion-2")
        made, first = self.drawn()
        self.assertEqual(first["not_had"], ["red-potion-2"])
        items = {"red-potion-1": "bad", "blue-potion-1": "bad"}

        def redo() -> dict:
            return self.redo_it("potions-01", items, prompt={name: "shiny" for name in items})

        real, calls = generate._Painter.make, [0]

        def make(painter: object, each: dict) -> None:
            calls[0] += 1
            if calls[0] == 2:
                raise KeyboardInterrupt
            return real(painter, each)  # type: ignore[arg-type]

        with mock.patch.object(generate._Painter, "make", make):
            self.assertTrue(redo()["stopped"])
        failing[0] = False  # the server gives the picture that the run lacked
        self.refused(redo, "run the plan again first")
        self.assertFalse(self.run_it(made)["stopped"])
        done = redo()
        self.assertEqual((done["stopped"], done["resumed"]), (False, True))
        self.assertEqual((self.fake.made("red-potion-1"), self.fake.made("blue-potion-1")), (2, 2), "each picture was redone once")
        self.assertEqual([one["state"] for one in self.state(made)["passes"] if one["action"] == "redo"], ["done"], "one pass of the redo, and not two")

    def test_a_redo_that_names_the_round_that_took_the_place_finds_it_too(self) -> None:
        failing = self.view_fails("red-potion-2")
        made, first = self.drawn()
        items = {"red-potion-1": "bad"}
        real, calls = generate._Painter.make, [0]

        def make(painter: object, each: dict) -> None:
            raise KeyboardInterrupt

        with mock.patch.object(generate._Painter, "make", make):
            self.redo_it("potions-01", items, prompt={"red-potion-1": "shiny"})
        failing[0] = False
        self.run_it(made)
        done = self.redo_it("potions-02", items, prompt={"red-potion-1": "shiny"})
        self.assertEqual((done["stopped"], done["resumed"], self.fake.made("red-potion-1")), (False, True, 2))


class Words(Case):
    def test_a_refusal_for_want_of_pictures_says_how_many_were_drawn_and_how_many_were_only_sent(self) -> None:
        made = self.plan(subjects=["red potion"])
        name = self.run_it(made)["round"]
        real = generate.read_plan
        with mock.patch.object(generate, "read_plan", lambda *arguments, **keywords: {**real(*arguments, **keywords), "at_most": 3}):
            stopped = self.fake.explode.setdefault("red-potion-1", ["error"])
            self.assertTrue(stopped)
            self.fake.explode["red-potion-1"] = ["error"]
            self.redo_it(name, {"red-potion-1": "dark"}, new_seed=["red-potion-1"])  # its job fails: it was sent, and not drawn
            message = self.refused(lambda: self.redo_it(name, {"red-potion-1": "dark", "red-potion-2": "dark"}, new_seed=["red-potion-1", "red-potion-2"]), "are used")
        self.assertIn("2 drawn", message)
        self.assertIn("only sent", message)


class WaitingAfterCtrlC(Case):
    def test_the_wait_for_a_job_to_stop_has_a_limit_in_seconds_whatever_the_server_is_slow_to_say(self) -> None:
        self.recipe(seeds=[1])
        made = self.plan(subjects=["red potion"])
        self.fake.delay = 6
        self.fake.slow_answers = 0.25
        real = self.fake._post
        self.fake._post = lambda path, data: (200, b"", "text/plain") if path == "/interrupt" else real(path, data)  # type: ignore[method-assign]  # the job is loading its model: it stops only later
        timer = threading.Timer(1.5, _thread.interrupt_main)
        timer.start()
        self.addCleanup(timer.cancel)
        began = time.monotonic()
        with mock.patch.object(generate, "STOP_WAIT_S", 1.0):
            result = self.run_it(made)
        self.assertTrue(result["stopped"])
        self.assertLess(time.monotonic() - began - 1.5, 5, "the wait after Ctrl-C ended")
