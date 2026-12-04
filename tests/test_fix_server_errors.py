"""A server error on the sending of a retouch: the job may have been queued all the same, so it is looked for once."""

import time
from unittest import mock

from keepcool import fix
from keepcool.comfy import Comfy

from .test_fix import Voted


class ServerErrors(Voted):
    def sending_answered(self, status: int, take: bool) -> None:
        """The sending of the job is answered with this status, after the server took it or without it."""
        real = Comfy._post

        def post(client: Comfy, path: str, payload: object) -> "tuple[int, bytes]":
            answer = real(client, path, payload) if take or path != "/prompt" else (200, b"")  # type: ignore[arg-type]
            return (status, b"") if path == "/prompt" else answer

        patch = mock.patch.object(Comfy, "_post", post)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_502_after_which_the_server_has_the_job_is_followed_and_the_job_is_not_lost(self) -> None:
        self.make_round()
        self.sending_answered(502, take=True)
        done = self.retouch(images=2, seed=90)
        self.assertEqual((done["made"], done["failed"]), (2, []))
        time.sleep(0.3)
        self.assertEqual(len(self.fake.history), 2, "the two jobs that were sent are the two that were had")

    def test_a_502_after_which_the_server_has_nothing_is_told_with_its_status(self) -> None:
        self.make_round()
        self.sending_answered(502, take=False)
        with self.assertRaises(fix.FixError) as caught:
            self.retouch(images=2, seed=90)
        self.assertIn("502", str(caught.exception))
        self.assertIn("not accepted", str(caught.exception))
        self.assertEqual(self.fake.history, {})
