"""The door to the commands."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"


class Door(unittest.TestCase):
    def run_door(self, *arguments: str) -> "subprocess.CompletedProcess[str]":
        with tempfile.TemporaryDirectory() as elsewhere:  # it works from any folder
            return subprocess.run([sys.executable, str(DOOR), *arguments], cwd=elsewhere, capture_output=True, text=True, timeout=60, check=False)

    def test_alone_or_with_an_unknown_command_it_lists_the_commands(self) -> None:
        for arguments in ((), ("dance",), ("--help",)):
            with self.subTest(arguments=arguments):
                done = self.run_door(*arguments)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("review", done.stderr)
                self.assertIn("check", done.stderr)

    def test_a_command_gets_its_arguments_and_gives_its_exit_code(self) -> None:
        done = self.run_door("trust", "list", "--project", ".")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"))
        done = self.run_door("round", "--kind", "choose", "--folder", "missing", "--family", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no such folder", done.stderr)


if __name__ == "__main__":
    unittest.main()
