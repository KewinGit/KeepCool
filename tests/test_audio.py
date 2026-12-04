"""Sounds, the part that needs nothing but the standard library: the environment, what goes in and what comes out.

The program that does the work (audiolab, which needs NumPy, SciPy, soundfile and pyloudnorm) is replaced here by a stand-in for the
environment, which answers as it does. tests/test_audiolab.py runs the real one.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from keepcool import audio, formats
from keepcool.audio import AudioError

DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"
REQUIREMENTS = Path(__file__).resolve().parent.parent / "plugin" / "audiolab" / "requirements.txt"


class Stand:
    """What a Python of the environment does when it is asked for versions, for a venv, for pip, or for a job."""

    def __init__(self) -> None:
        self.calls: "list[list[str]]" = []
        self.jobs: "list[tuple[str, dict]]" = []
        self.cwds: "list[Path | None]" = []
        self.isolated: "list[bool]" = []
        self.versions = {**audio.PINNED, "python": "3.12.4", "libsndfile": "1.2.2", "mp3": True}
        self.fail_pip = False
        self.answer: "Callable[[str, dict], dict]" = lambda command, job: {"results": [{"name": item["name"], "file": item["file"], "ok": True} for item in job["files"]]}

    def __call__(self, arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
        self.isolated.append("-I" in arguments)
        self.cwds.append(cwd)
        arguments = [word for word in arguments if word != "-I"]
        self.calls.append(list(arguments))
        if arguments[1:4] == ["-m", "audiolab", "versions"]:
            return 0, "noise\n" + json.dumps(self.versions) + "\n"
        if arguments[1:4] == ["-m", "audiolab", "defaults"]:
            return 0, json.dumps({"settings": {"target_lufs": {"default": -18.0}}}) + "\n"
        if arguments[1:3] == ["-m", "venv"]:
            env = Path(arguments[3])
            python = audio._python_of(env)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"")
            (env / "pyvenv.cfg").write_text("home = elsewhere\n")
            return 0, ""
        if arguments[1:3] == ["-m", "pip"]:
            return (1, "no network") if self.fail_pip else (0, "installed")
        if arguments[1:3] == ["-m", "audiolab"] and arguments[3] in ("measure", "listen"):
            job = json.loads(Path(arguments[4]).read_text(encoding="utf-8"))
            self.jobs.append((arguments[3], job))
            return 0, "warning on the way\n" + json.dumps(self.answer(arguments[3], job)) + "\n"
        raise AssertionError(f"unexpected call {arguments}")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.stand = Stand()
        patch = mock.patch.object(audio, "_run", self.stand)
        patch.start()
        self.addCleanup(patch.stop)

    def chdir(self) -> None:
        """Work from the folder of the test, and go back before it is deleted (a folder that is the working directory cannot be removed)."""
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def environment(self) -> None:
        """This machine has a Python for sounds (the stand-in answers for it)."""
        formats.write(self.home / "config.json", "machine", {"audio": {"python": str(self.root / "python")}})


class TheEnvironment(Case):
    def test_requirements_pin_what_the_code_says_and_give_a_hash_for_every_file(self) -> None:
        text = REQUIREMENTS.read_text()
        pins = dict(re.findall(r"^([a-z]+)==([0-9.]+) \\$", text, re.MULTILINE))
        self.assertEqual({name: pins.pop(name) for name in audio.PINNED}, audio.PINNED)
        self.assertEqual(sorted(pins), ["cffi", "pycparser"])  # what soundfile needs, and nothing else: no torch, no librosa
        for block in re.split(r"\n(?=[a-z]+==)", "\n".join(line for line in text.splitlines() if not line.startswith("#")).strip()):
            hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", block)
            self.assertGreaterEqual(len(hashes), 1, block[:40])
            self.assertEqual(len(hashes), len(set(hashes)))
            self.assertEqual(len([line for line in block.splitlines() if line.strip()]), len(hashes) + 1)  # nothing in it but the pin and its hashes

    def test_setup_without_yes_says_what_would_be_installed_and_does_nothing(self) -> None:
        done = audio.setup(self.home / "fresh")
        self.assertEqual(self.stand.calls, [])
        self.assertFalse((self.home / "fresh").exists())
        self.assertEqual((done["done"], done["ready"]), (False, False))
        self.assertEqual({item["package"]: item["version"] for item in done["would_install"]}, audio.PINNED)
        self.assertIn("pypi.org", done["from"])
        self.assertGreater(done["disk_mb"], done["download_mb"])
        self.assertEqual(done["into"], str(self.home / "fresh" / "env-audio"))
        self.assertIn("--yes", done["asking"])

    def test_setup_with_yes_makes_a_venv_and_installs_there_with_hashes_and_nowhere_else(self) -> None:
        done = audio.setup(self.home, yes=True)
        env = self.home / "env-audio"
        python = str(audio._python_of(env))
        self.assertEqual(self.stand.calls[0][:3], [sys.executable, "-m", "venv"])
        install = next(call for call in self.stand.calls if call[1:3] == ["-m", "pip"])
        self.assertEqual(install[0], python)
        for word in ("install", "--require-hashes", "--only-binary", ":all:", "-r", str(REQUIREMENTS)):
            self.assertIn(word, install)
        self.assertEqual(install[install.index("--only-binary") + 1], ":all:")
        self.assertFalse([call for call in self.stand.calls if call[0] == sys.executable and "pip" in call])
        self.assertTrue(done["ready"] and done["done"])
        marker = formats.read(env / "keepcool-env.json", "audioenv")
        self.assertEqual({name: marker[name] for name in audio.PINNED}, audio.PINNED)
        self.assertEqual(marker["libsndfile"], "1.2.2")
        self.assertEqual(audio.in_use(self.home), (python, "environment"))
        self.assertFalse((self.home / "env").exists())  # the environment of the pixel art chain is another one
        again = audio.setup(self.home, yes=True)
        self.assertFalse(again["done"])
        self.assertEqual(len([call for call in self.stand.calls if call[1:3] == ["-m", "pip"]]), 1)

    def test_a_failed_install_says_why_and_leaves_no_mark_of_a_working_environment(self) -> None:
        self.stand.fail_pip = True
        with self.assertRaises(AudioError) as caught:
            audio.setup(self.home, yes=True)
        self.assertIn("no network", str(caught.exception))
        self.assertIsNone(audio.in_use(self.home))

    def test_libraries_of_other_versions_than_asked_are_refused(self) -> None:
        self.stand.versions["scipy"] = "1.0.0"
        with self.assertRaises(AudioError) as caught:
            audio.setup(self.home, yes=True)
        self.assertIn("scipy 1.0.0", str(caught.exception))
        self.assertIsNone(audio.in_use(self.home))

    def test_a_folder_that_is_not_an_environment_is_not_used(self) -> None:
        (self.home / "env-audio").mkdir()
        (self.home / "env-audio" / "mine.txt").write_text("x")
        with self.assertRaises(AudioError):
            audio.setup(self.home, yes=True)
        self.assertEqual(self.stand.calls, [])
        self.assertTrue((self.home / "env-audio" / "mine.txt").exists())

    def test_status_says_what_is_there_and_whether_mp3_can_be_written(self) -> None:
        self.assertFalse(audio.status(self.home)["ready"])
        self.assertIn("audio setup", audio.status(self.home)["problem"])
        audio.setup(self.home, yes=True)
        found = audio.status(self.home)
        self.assertEqual((found["ready"], found["source"], found["soundfile"], found["mp3"]), (True, "environment", audio.PINNED["soundfile"], True))

    def test_status_says_which_library_a_python_lacks(self) -> None:
        self.environment()
        with mock.patch.object(audio, "_run", return_value=(1, "ModuleNotFoundError: No module named 'pyloudnorm'")):
            found = audio.status(self.home)
        self.assertFalse(found["ready"])
        self.assertIn("pyloudnorm", found["problem"])

    def test_use_keeps_a_python_in_the_machine_config_and_nothing_else_moves(self) -> None:
        formats.write(self.home / "config.json", "machine", {"pixel": {"python": "/work/pixel"}, "load": {"wait_above_gpu_percent": 50}})
        python = self.root / "mypython"
        python.write_bytes(b"")
        done = audio.use(self.home, str(python))
        self.assertEqual((done["ready"], done["source"]), (True, "machine config"))
        document = formats.read(self.home / "config.json", "machine")
        self.assertEqual(document["audio"], {"python": str(python)})
        self.assertEqual(document["pixel"], {"python": "/work/pixel"})  # the other environment is not touched
        self.assertEqual(document["load"], {"wait_above_gpu_percent": 50})
        audio.setup(self.home, yes=True)
        self.assertEqual(audio.in_use(self.home)[1], "machine config")
        audio.use(self.home, None)
        self.assertEqual(audio.in_use(self.home)[1], "environment")
        self.assertNotIn("audio", formats.read(self.home / "config.json", "machine"))
        self.assertEqual(formats.read(self.home / "config.json", "machine")["pixel"], {"python": "/work/pixel"})

    def test_a_python_that_cannot_do_the_work_is_not_kept(self) -> None:
        python = self.root / "mypython"
        python.write_bytes(b"")
        with mock.patch.object(audio, "_run", return_value=(1, "No module named 'soundfile'")):
            with self.assertRaises(AudioError) as caught:
                audio.use(self.home, str(python))
        self.assertIn("soundfile", str(caught.exception))
        self.assertFalse((self.home / "config.json").exists())
        with self.assertRaises(AudioError):
            audio.use(self.home, str(self.root / "nothing"))
        self.stand.versions["python"] = "3.9.1"
        with self.assertRaises(AudioError) as caught:
            audio.use(self.home, str(python))
        self.assertIn("3.10", str(caught.exception))

    def test_a_python_without_wheels_for_the_pinned_libraries_is_said_before_anything_is_made(self) -> None:
        self.assertIsNone(audio._version_problem((3, 10, 0)))
        self.assertIsNone(audio._version_problem((3, 13, 5)))
        for version in ((3, 9, 1), (3, 14, 0)):
            problem = audio._version_problem(version)
            self.assertIn("3.10 to 3.13", problem)
            self.assertIn("audio use --python", problem)
        with mock.patch.object(audio, "_version_problem", return_value="no wheels for this one"):
            with self.assertRaises(AudioError) as caught:
                audio.setup(self.home, yes=True)
        self.assertIn("no wheels", str(caught.exception))
        self.assertEqual(self.stand.calls, [])
        self.assertEqual(audio.setup(self.home)["works_with"], "Python 3.10 to 3.13")

    def test_the_machine_config_refuses_a_python_that_is_not_a_path(self) -> None:
        with self.assertRaises(formats.FormatError):
            formats.write(self.home / "config.json", "machine", {"audio": {"python": ""}})

    def test_a_program_of_the_environment_starts_with_nothing_that_says_where_python_or_pip_look_or_install(self) -> None:
        with mock.patch.dict(os.environ, {"PIP_USER": "1", "PYTHONPATH": "/evil", "KEEP": "me"}):
            environment = audio._clean_environment()
        self.assertEqual(environment.get("KEEP"), "me")
        self.assertNotIn("PIP_USER", environment)
        self.assertNotIn("PYTHONPATH", environment)

    def test_setup_runs_python_isolated_and_away_from_the_project(self) -> None:
        audio.setup(self.home, yes=True)
        for call, isolated, cwd in zip(self.stand.calls, self.stand.isolated, self.stand.cwds):
            self.assertEqual(cwd, audio.PLUGIN, call)
            if call[1:3] in (["-m", "venv"], ["-m", "pip"]):
                self.assertTrue(isolated, call)


class WhatGoesIn(Case):
    def test_without_an_environment_the_work_says_what_to_do(self) -> None:
        with self.assertRaises(AudioError) as caught:
            audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertIn("audio setup", str(caught.exception))

    def test_paths_are_made_absolute_and_named_because_the_program_runs_from_the_plugin_folder(self) -> None:
        self.environment()
        self.chdir()
        audio.measure(["relative.wav", {"file": "b.wav", "name": "mine"}], {"silence_min_ms": 50}, pitch=True, home=self.home)
        command, job = self.stand.jobs[0]
        self.assertEqual(command, "measure")
        self.assertEqual(job["files"], [{"file": str(self.root / "relative.wav"), "name": "relative.wav"}, {"file": str(self.root / "b.wav"), "name": "mine"}])
        self.assertEqual((job["settings"], job["pitch"]), ({"silence_min_ms": 50}, True))
        self.assertEqual(self.stand.cwds[-1], audio.PLUGIN)

    def test_pitch_is_off_unless_asked(self) -> None:
        self.environment()
        audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertIs(self.stand.jobs[0][1]["pitch"], False)

    def test_the_folder_of_the_copies_is_absolute_too(self) -> None:
        self.environment()
        self.chdir()
        audio.listening_copies([str(self.root / "a.wav")], "copies", home=self.home)
        command, job = self.stand.jobs[0]
        self.assertEqual((command, job["out"]), ("listen", str(self.root / "copies")))

    def test_a_call_with_no_sounds_is_refused(self) -> None:
        self.environment()
        for bad in ([], [{"name": "x"}], [""]):
            with self.assertRaises(AudioError, msg=str(bad)):
                audio.measure(bad, home=self.home)
        self.assertEqual(self.stand.jobs, [])

    def test_the_job_file_is_not_left_behind(self) -> None:
        self.environment()
        before = set(Path(tempfile.gettempdir()).glob("keepcool-audio-*"))
        audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("keepcool-audio-*")), before)


class WhatComesOut(Case):
    def test_the_answer_is_the_last_line_that_is_json(self) -> None:
        self.environment()
        found = audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertEqual([item["name"] for item in found["results"]], ["a.wav"])

    def test_an_error_of_the_program_is_told_in_its_words(self) -> None:
        self.environment()
        self.stand.answer = lambda command, job: {"error": 'setting "x" is not a setting'}
        with self.assertRaises(AudioError) as caught:
            audio.measure([str(self.root / "a.wav")], {"x": 1}, home=self.home)
        self.assertIn("is not a setting", str(caught.exception))

    def test_a_program_that_says_nothing_readable_is_told_with_what_it_said(self) -> None:
        self.environment()
        with mock.patch.object(audio, "_run", return_value=(1, "Traceback: boom")):
            with self.assertRaises(AudioError) as caught:
                audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertIn("boom", str(caught.exception))

    def test_a_problem_of_one_file_is_in_the_answer_and_not_an_error(self) -> None:
        self.environment()
        self.stand.answer = lambda command, job: {"results": [{"name": "a", "ok": False, "problem": "this is not a sound that can be read"}]}
        found = audio.measure([str(self.root / "a.wav")], home=self.home)
        self.assertFalse(found["results"][0]["ok"])


class TheCommandLine(Case):
    def test_the_door_knows_the_command(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, check=False)
        self.assertIn("audio", done.stderr)

    def test_setup_without_yes_installs_nothing(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR), "audio", "setup", "--home", str(self.home / "fresh")], capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(done.returncode, 0)
        self.assertFalse(json.loads(done.stdout)["done"])
        self.assertFalse((self.home / "fresh").exists())

    def test_an_error_is_told_in_words_on_stderr(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR), "audio", "measure", "--in", "a.wav", "--home", str(self.home)], capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("audio setup", done.stderr)

    def test_main_runs_in_process_too(self) -> None:
        self.environment()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = audio.main(["measure", "--in", str(self.root / "a.wav"), "--pitch", "--settings", '{"silence_min_ms": 30}', "--home", str(self.home)])
        self.assertEqual(code, 0)
        self.assertEqual(self.stand.jobs[0][1]["settings"], {"silence_min_ms": 30})
        self.assertIs(self.stand.jobs[0][1]["pitch"], True)
        with contextlib.redirect_stdout(out):
            code = audio.main(["listen", "--in", str(self.root / "a.wav"), "--out", str(self.root / "c"), "--home", str(self.home)])
        self.assertEqual(code, 0)
        self.assertEqual(self.stand.jobs[1][0], "listen")

    def test_settings_that_are_not_an_object_are_refused(self) -> None:
        for bad in ("[1]", "nonsense"):
            with self.assertRaises(AudioError):
                audio._settings(bad)


if __name__ == "__main__":
    unittest.main()
