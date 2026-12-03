"""One writer at a time: a lock is held by the system, so it is never guessed at and never outlives its program."""

import contextlib
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from keepcool import locks

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PLUGIN = Path(locks.__file__).resolve().parent.parent


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.path = self.folder / "list.json"
        self.lock = self.folder / "list.json.lock"

    def program(self, code: str) -> "subprocess.Popen[str]":
        """Another program, which may say one line when it is ready and waits for its input to end."""
        environment = {**os.environ, "PYTHONPATH": str(PLUGIN)}
        start = f"import sys, os, pathlib; from keepcool import locks; path = pathlib.Path({str(self.path)!r}); "
        process = subprocess.Popen([sys.executable, "-c", start + code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment, creationflags=NO_WINDOW)

        def end() -> None:
            process.kill()
            process.wait(10)
            for stream in (process.stdin, process.stdout):
                if stream:
                    with contextlib.suppress(OSError):
                        stream.close()

        self.addCleanup(end)
        return process

    def refused(self) -> OSError:
        """What is raised by asking for the lock while somebody else has it."""
        with mock.patch.object(locks, "WAIT_S", 0.2), self.assertRaises(OSError) as caught:
            with locks.alone(self.path):
                self.fail("the lock was not ours")
        return caught.exception


class Alone(Case):
    def test_the_lock_is_there_while_one_writes_and_gone_after(self) -> None:
        with locks.alone(self.path):
            self.assertTrue(self.lock.exists())
        self.assertFalse(self.lock.exists())

    def test_a_second_writer_waits_for_the_first(self) -> None:
        order: "list[str]" = []
        started = threading.Event()

        def second() -> None:
            started.wait(5)
            with locks.alone(self.path):
                order.append("second")

        thread = threading.Thread(target=second)
        thread.start()
        with locks.alone(self.path):
            started.set()
            thread.join(0.3)
            order.append("first")
        thread.join(10)
        self.assertEqual(order, ["first", "second"])
        self.assertFalse(self.lock.exists())

    def test_those_who_wait_do_not_all_ask_at_the_same_pace(self) -> None:
        pauses: "list[float]" = []
        with locks.alone(self.path), mock.patch.object(locks.time, "sleep", pauses.append):
            self.refused()
        self.assertGreater(len(set(pauses[:200])), 1, "with one pace for all, the same one may come too late every time")
        self.assertLessEqual(max(pauses), 0.02)
        self.assertGreater(min(pauses), 0)

    def test_the_lock_is_released_when_the_work_fails(self) -> None:
        with self.assertRaises(RuntimeError), locks.alone(self.path):
            raise RuntimeError("boom")
        self.assertFalse(self.lock.exists())
        with locks.alone(self.path):
            pass

    def test_a_lock_that_stays_is_given_up_with_an_error_that_is_not_one_of_a_connection(self) -> None:
        with locks.alone(self.path):
            error = self.refused()
            self.assertIn("list.json", str(error))
            self.assertNotIsInstance(error, (TimeoutError, ConnectionError), "a page server takes those for a browser that is gone")
            self.assertTrue(self.lock.exists(), "somebody else's lock is not removed")
        with locks.alone(self.path):
            pass

    def test_a_folder_that_is_not_there_is_told_at_once(self) -> None:
        with self.assertRaises(FileNotFoundError), locks.alone(self.folder / "nowhere" / "list.json"):
            pass

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs a folder that this user cannot write in")
    def test_a_folder_that_cannot_be_written_in_is_told_at_once(self) -> None:
        self.folder.chmod(0o500)
        self.addCleanup(self.folder.chmod, 0o700)
        with mock.patch.object(locks.time, "sleep", side_effect=AssertionError("there is nothing to wait for")):
            with self.assertRaises(PermissionError), locks.alone(self.path):
                pass

    def test_a_link_in_the_place_of_the_lock_is_not_followed(self) -> None:
        elsewhere = self.folder / "elsewhere.txt"
        try:
            os.symlink(elsewhere, self.lock)
        except (OSError, NotImplementedError):
            self.skipTest("this system does not let the test make a link")
        with mock.patch.object(locks, "WAIT_S", 0.2), self.assertRaises(OSError), locks.alone(self.path):
            pass
        self.assertFalse(elsewhere.exists())


class Staleness(Case):
    """Nothing is guessed from the age of a lock file."""

    def test_a_lock_file_left_behind_is_taken_at_once(self) -> None:
        self.lock.write_text("")
        with mock.patch.object(locks, "WAIT_S", 0), locks.alone(self.path):
            pass
        self.assertFalse(self.lock.exists())

    def test_a_writer_that_is_slow_keeps_its_lock(self) -> None:
        with locks.alone(self.path):
            os.utime(self.lock, (1, 1))
            self.refused()
            self.assertTrue(self.lock.exists())

    @unittest.skipIf(os.name == "nt", "Windows does not let an open file be removed")
    def test_the_lock_file_of_somebody_else_is_not_removed(self) -> None:
        with locks.alone(self.path):
            self.lock.unlink()  # by hand, say: whoever comes next makes a new one
            other = locks._taken(self.lock)
        self.assertTrue(self.lock.exists())
        self.refused()
        locks._let_go(other, self.lock)
        self.assertFalse(self.lock.exists())

    def test_a_program_that_dies_frees_its_lock(self) -> None:
        other = self.program("held = locks.alone(path); held.__enter__(); print('held', flush=True); sys.stdin.read()")
        self.assertEqual(other.stdout.readline().strip(), "held")
        self.refused()
        other.kill()
        other.wait(10)
        with mock.patch.object(locks, "WAIT_S", 2), locks.alone(self.path):
            pass
        self.assertFalse(self.lock.exists())


class Many(Case):
    """Writers that come and go: each reads a number, adds one and writes it back."""

    def count(self) -> int:
        return int(self.path.read_text())

    def test_threads_of_one_program_lose_nothing_and_leave_nothing(self) -> None:
        self.path.write_text("0")
        failed: list = []

        def add() -> None:
            try:
                for _ in range(15):
                    with locks.alone(self.path):
                        self.path.write_text(str(self.count() + 1))
            except BaseException as error:
                failed.append(error)

        threads = [threading.Thread(target=add) for _ in range(6)]
        with mock.patch.object(locks, "WAIT_S", 60):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual((failed, self.count()), ([], 90))
        self.assertEqual(os.listdir(self.folder), ["list.json"])

    def test_programs_lose_nothing_and_leave_nothing(self) -> None:
        self.path.write_text("0")
        code = "locks.WAIT_S = 60; print('ready', flush=True); sys.stdin.read()\nfor _ in range(25):\n    with locks.alone(path):\n        path.write_text(str(int(path.read_text()) + 1))"
        programs = [self.program(code) for _ in range(4)]
        for program in programs:
            self.assertEqual(program.stdout.readline().strip(), "ready")
        for program in programs:
            program.stdin.close()
        for program in programs:
            self.assertEqual(program.wait(60), 0)
        self.assertEqual(self.count(), 100)
        self.assertEqual(os.listdir(self.folder), ["list.json"])

    def test_a_lock_that_was_removed_while_it_was_waited_for_is_not_mistaken_for_the_one_that_counts(self) -> None:
        inside, most, failed = [], [], []

        def work(times: int) -> None:
            try:
                for _ in range(times):
                    with locks.alone(self.path):
                        inside.append(1)
                        most.append(len(inside))
                        inside.pop()
            except BaseException as error:
                failed.append(error)

        threads = [threading.Thread(target=work, args=(60,)) for _ in range(4)]
        with mock.patch.object(locks, "WAIT_S", 60), mock.patch.object(locks.time, "sleep", lambda seconds: None):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual((failed, set(most), len(most)), ([], {1}, 240))


if __name__ == "__main__":
    unittest.main()
