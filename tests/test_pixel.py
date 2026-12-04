"""The pixel art chain, the part that needs nothing but the standard library: the settings, the environment, what goes in and out.

The program that does the work (pixelart, which needs Pillow and numpy) is replaced here by a stand-in for the environment, which answers
as it does: its versions, and a job that it did, with a small picture written for each. tests/test_pixelart.py runs the real one.
"""

import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from keepcool import formats, parts, pixel, rounds
from keepcool.pixel import PixelError

from .links_for_tests import junction, link_folder
from .pictures_for_tests import RED, gif, png

DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"
REQUIREMENTS = Path(__file__).resolve().parent.parent / "plugin" / "pixelart" / "requirements.txt"
GREEN_PNG = png(b"\0\xff\0\xff")
REAL_RUN = pixel._run  # before any test puts the stand-in in its place


class Stand:
    """What a Python of the environment does when it is asked for versions, for a venv, for pip, or for a job of the chain."""

    def __init__(self, home: Path) -> None:
        self.home, self.calls, self.jobs = home, [], []
        self.isolated: "list[bool]" = []  # for each call: whether it was run with -I
        self.cwds: "list[Path | None]" = []
        self.versions = {"python": "3.12.4", "pillow": pixel.PINNED["pillow"], "numpy": pixel.PINNED["numpy"]}
        self.refuse: "set[str]" = set()
        self.warnings: "dict[str, list[str]]" = {}
        self.fail_pip = False
        self.on_job: "Callable[[], None] | None" = None  # called when a job comes, before it is answered

    def __call__(self, arguments: "list[str]", timeout: int, cwd: "Path | None" = None) -> "tuple[int, str]":
        self.isolated.append("-I" in arguments)
        self.cwds.append(cwd)
        arguments = [word for word in arguments if word != "-I"]
        self.calls.append(list(arguments))
        if arguments[1:4] == ["-m", "pixelart", "versions"]:
            return 0, "noise\n" + json.dumps(self.versions) + "\n"
        if arguments[1:3] == ["-m", "venv"]:
            env = Path(arguments[3])
            python = pixel._python_of(env)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"")
            (env / "pyvenv.cfg").write_text("home = elsewhere\n")
            return 0, ""
        if arguments[1:3] == ["-m", "pip"]:
            return (1, "no network") if self.fail_pip else (0, "installed")
        if arguments[1:4] == ["-m", "pixelart", "run"]:
            job = json.loads(Path(arguments[4]).read_text(encoding="utf-8"))
            self.jobs.append(job)
            if self.on_job:
                self.on_job()
            results = []
            for picture in job["pictures"]:
                if picture["name"] in self.refuse:
                    results.append({"name": picture["name"], "files": [], "numbers": {}, "warnings": [], "refused": "no grid here"})
                    continue
                files = []
                for frame in picture["frames"]:
                    target = Path(job["out"]) / frame["name"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(GREEN_PNG)
                    files.append({"name": frame["name"], "file": str(target)})
                results.append({"name": picture["name"], "files": files, "numbers": {step: {"did": True} for step in job["only"]}, "warnings": self.warnings.get(picture["name"], []), "refused": None})
            return 0, json.dumps({"pictures": results})
        raise AssertionError(f"unexpected call {arguments}")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.project, self.home, self.pictures, self.out = (self.root / name for name in ("project", "home", "pictures", "out"))
        for folder in (self.project / "keepcool" / "styles", self.project / "keepcool" / "recipes", self.home, self.pictures):
            folder.mkdir(parents=True)
        self.stand = Stand(self.home)
        patch = mock.patch.object(pixel, "_run", self.stand)
        patch.start()
        self.addCleanup(patch.stop)

    def style(self, name: str = "flat", **fields: object) -> Path:
        path = self.project / "keepcool" / "styles" / f"{name}.json"
        formats.write(path, "style", {"prompt": "flat colours", **fields})
        return path

    def recipe(self, name: str = "potions", **fields: object) -> None:
        data = {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "red potion", "prompt": "a red potion"}], "seeds": [1], **fields}
        formats.write(self.project / "keepcool" / "recipes" / f"{name}.json", "recipe", data)

    def picture(self, name: str = "red-potion-1.png", content: bytes = png(RED)) -> Path:
        path = self.pictures / name
        path.write_bytes(content)
        return path

    def environment(self) -> None:
        """This machine has a Python for the chain (the stand-in answers for it)."""
        formats.write(self.home / "config.json", "machine", {"pixel": {"python": str(self.root / "python")}})

    def process(self, files: "list[object] | None" = None, **more: object) -> dict:
        arguments = {"project": self.project, "style": "flat", "family": "potions", "subject": "red potion", "files": files if files is not None else [self.picture()], "out": self.out, "home": self.home, "allowed": lambda command: False}
        arguments.update(more)
        return pixel.process(**arguments)  # type: ignore[arg-type]


ON = {"size": {"height": 32}, "steps": {"reduce": {}}}


class SettingsInFiles(Case):
    def test_a_style_a_recipe_and_a_subject_may_have_pixel_settings(self) -> None:
        self.style(pixel=ON)
        self.recipe(pixel={"size": {"width": 16, "height": 16}}, subjects=[{"name": "red potion", "prompt": "p", "pixel": {"margin": 1}}])

    def test_what_is_wrong_is_said_and_the_file_is_not_written(self) -> None:
        wrong = {
            "a setting that does not exist": ({"colour": 1}, '"colour"'),
            "a size with no side": ({"size": {}}, "size"),
            "a side of nothing": ({"size": {"height": 0}}, "from 1 to"),
            "a side that is a text": ({"size": {"height": "32"}}, "whole number"),
            "an unknown side": ({"size": {"depth": 3}}, "size"),
            "a negative margin": ({"margin": -1}, "margin"),
            "a margin with a side that is not one": ({"margin": {"middle": 1}}, "margin"),
            "an anchor that is not": ({"anchor": "left"}, "anchor"),
            "a step that is not": ({"steps": {"shine": True}}, "no step"),
            "a step that is a number": ({"steps": {"reduce": 3}}, "true, false or an object"),
            "an option that is not": ({"steps": {"background": {"colour": 1}}}, 'no option "colour"'),
            "a tolerance out of range": ({"steps": {"background": {"tolerance": 5}}}, "tolerance"),
            "a colour that is not": ({"steps": {"background": {"colours": ["red"]}}}, "#c0392b"),
            "a keep that is not": ({"steps": {"subject": {"keep": "none"}}}, "keep"),
            "a command that has more": ({"steps": {"reduce": {"command": "x", "method": "grid"}}}, "alone"),
            "a palette with two ways": ({"steps": {"palette": {"count": 4, "colours": ["#fff"]}}}, "only one"),
            "a palette with none": ({"steps": {"palette": {}}}, "only one"),
            "materials that are empty": ({"steps": {"palette": {"materials": {"cloth": []}}}}, "materials"),
            "an outline that is not": ({"steps": {"clean": {"outline": "black"}}}, "outline"),
            "a method that is a number": ({"steps": {"reduce": {"method": 3}}}, "method"),
            "methods with a key that is not": ({"methods": {"best": "grid"}}, "methods"),
            "a family in a family": ({"families": {"icons": {"families": {}}}}, "families"),
            "pixel that is not an object": ("yes", "object"),
        }
        for name, (pixel_settings, word) in wrong.items():
            with self.subTest(name):
                with self.assertRaises(formats.FormatError) as caught:
                    self.style(name="wrong", pixel=pixel_settings)
                self.assertIn(word, str(caught.exception))
                self.assertFalse((self.project / "keepcool" / "styles" / "wrong.json").exists())

    def test_in_a_recipe_and_a_subject_too(self) -> None:
        with self.assertRaises(formats.FormatError) as caught:
            self.recipe(pixel={"margin": "a"})
        self.assertIn("margin", str(caught.exception))
        with self.assertRaises(formats.FormatError) as caught:
            self.recipe(subjects=[{"name": "red potion", "prompt": "p", "pixel": {"anchor": "up"}}])
        self.assertIn('"subjects"[0]', str(caught.exception))

    def test_every_step_may_be_off_on_or_a_command(self) -> None:
        self.style(pixel={"steps": {"background": False, "subject": True, "reduce": {"method": {"command": "shrink"}}, "palette": {"colours": "style"}, "clean": {"command": "tidy"}}})

    def test_the_machine_config_says_the_python_as_a_text(self) -> None:
        with self.assertRaises(formats.FormatError):
            formats.write(self.home / "config.json", "machine", {"pixel": {"python": 3}})

    def test_what_the_chain_made_is_listed_by_path_and_hash(self) -> None:
        for bad in ({"../x.png": "a" * 64}, {"a.png": "xyz"}, {"/a.png": "a" * 64}):
            with self.subTest(bad), self.assertRaises(formats.FormatError):
                formats.write(self.home / "made.json", "pixelmade", {"files": bad})


class Merging(Case):
    def settings(self, **more: object) -> dict:
        arguments = {"style": "flat", "family": "potions", "subject": "red potion", **more}
        return pixel.settings_for(self.project, **arguments)[0]  # type: ignore[arg-type]

    def test_nothing_is_on_unless_a_style_or_recipe_says_so(self) -> None:
        self.style()
        self.assertEqual(self.settings(), {})
        self.environment()
        done = self.process()
        self.assertFalse(done["applied"])
        self.assertEqual(done["files"], [str(self.pictures / "red-potion-1.png")])
        self.assertEqual((self.stand.calls, self.stand.jobs, self.out.exists()), ([], [], False))

    def test_a_step_that_is_not_there_or_false_does_not_run(self) -> None:
        self.style(pixel={"size": {"height": 8}, "steps": {"background": False}})
        self.environment()
        self.assertFalse(self.process()["applied"])

    def test_the_narrower_word_wins_and_objects_are_merged(self) -> None:
        self.style(
            pixel={
                "size": {"height": 32},
                "margin": 1,
                "steps": {"reduce": {"method": "average", "colours": 2}, "palette": {"count": 8}, "clean": {"outline": "darker"}},
                "families": {"potions": {"size": {"height": 24}, "steps": {"reduce": {"method": "dominant"}}}, "icons": {"size": {"height": 16}}},
            }
        )
        self.recipe(
            pixel={"steps": {"palette": False, "clean": {"isolated": False}}, "families": {"potions": {"margin": 2}}},
            subjects=[{"name": "red potion", "prompt": "p", "pixel": {"size": {"height": 12}}}, {"name": "blue potion", "prompt": "p", "pixel": {"size": {"height": 99}}}],
        )
        merged = self.settings()
        self.assertEqual(merged["size"], {"height": 12})  # the subject
        self.assertEqual(merged["margin"], 2)  # the family in the recipe
        self.assertEqual(merged["steps"]["reduce"], {"method": "dominant", "colours": 2})  # the family in the style; the rest stays
        self.assertIs(merged["steps"]["palette"], False)  # replaced, not merged
        self.assertEqual(merged["steps"]["clean"], {"outline": "darker", "isolated": False})
        self.assertNotIn("families", merged)
        self.assertEqual(self.settings(subject="blue-potion")["size"], {"height": 99})  # the subject is found by its slug
        self.assertEqual(self.settings(subject=None)["size"], {"height": 24})
        self.assertEqual(self.settings(family="icons", subject=None)["size"], {"height": 16})
        self.assertEqual(self.settings(family="icons", subject=None)["steps"]["reduce"], {"method": "average", "colours": 2})

    def test_a_command_replaces_a_step_whole_and_is_replaced_whole(self) -> None:
        self.style(pixel={"steps": {"reduce": {"method": "grid", "min_cell": 4}}})
        self.recipe(pixel={"steps": {"reduce": {"method": {"command": "shrink"}}}})
        self.assertEqual(self.settings()["steps"]["reduce"], {"method": {"command": "shrink"}, "min_cell": 4})  # a method that is a command is still the "method" option
        self.style(pixel={"steps": {"reduce": {"command": "shrink"}}})
        self.recipe(pixel={"steps": {"reduce": {"method": "average"}}})
        self.assertEqual(self.settings()["steps"]["reduce"], {"method": "average"})

    def test_the_recipes_that_apply_are_those_of_the_family_and_the_style(self) -> None:
        self.style(pixel={"size": {"height": 32}})
        self.recipe("a-potions", pixel={"margin": 1})
        self.recipe("b-other-style", style="sharp", pixel={"margin": 5})
        self.recipe("c-other-family", family="creatures", pixel={"margin": 6})
        self.recipe("d-any-style", pixel={"anchor": "top"})
        merged = self.settings(subject=None)
        self.assertEqual((merged["margin"], merged["anchor"]), (1, "top"))
        self.assertEqual(self.settings(recipe="b-other-style", subject=None)["margin"], 5)  # asked for by name

    def test_a_recipe_that_cannot_be_read_is_told_and_does_not_stop_the_rest(self) -> None:
        self.style(pixel={"size": {"height": 32}})
        (self.project / "keepcool" / "recipes" / "broken.json").write_text("{ nope")
        merged, notes = pixel.settings_for(self.project, "flat", "potions", None)
        self.assertEqual(merged["size"], {"height": 32})
        self.assertTrue(any("broken" in note for note in notes))

    def test_a_style_that_is_not_there_is_an_error_in_words(self) -> None:
        with self.assertRaises(PixelError) as caught:
            pixel.settings_for(self.project, "missing", "potions")
        self.assertIn("missing", str(caught.exception))


class TheChoiceOfAMethod(Case):
    def test_it_is_written_in_the_style_for_a_family_and_nothing_else_of_the_style_changes(self) -> None:
        path = self.style(parameters={"steps": 20}, palette=["#fff"], pixel={"size": {"height": 32}, "steps": {"palette": {"count": 4}}})
        before = formats.read(path, "style")
        done = pixel.choose(self.project, "flat", "dominant", "icons")
        after = formats.read(path, "style")
        self.assertEqual(after["pixel"]["methods"], {"families": {"icons": "dominant"}})
        self.assertEqual(done["before"], None)
        for field in ("prompt", "parameters", "palette"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(after["pixel"]["size"], {"height": 32})
        self.assertEqual(after["pixel"]["steps"], before["pixel"]["steps"])
        pixel.choose(self.project, "flat", "grid")  # for all
        pixel.choose(self.project, "flat", "average", "creatures")
        said = formats.read(path, "style")["pixel"]["methods"]
        self.assertEqual(said, {"families": {"icons": "dominant", "creatures": "average"}, "default": "grid"})
        self.assertEqual(pixel.choose(self.project, "flat", "average", "icons")["before"], "dominant")

    def test_a_method_that_does_not_exist_is_refused_and_the_style_left_alone(self) -> None:
        path = self.style()
        before = path.read_bytes()
        with self.assertRaises(PixelError) as caught:
            pixel.choose(self.project, "flat", "magic")
        self.assertIn("average, dominant, grid", str(caught.exception))
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaises(PixelError):
            pixel.choose(self.project, "nostyle", "grid")

    def test_the_choice_comes_before_the_method_of_the_step_and_an_argument_before_the_choice(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {"method": "average"}}, "methods": {"default": "grid", "families": {"potions": "dominant"}}})
        self.environment()
        self.process()
        self.assertEqual(self.stand.jobs[-1]["method"], "dominant")
        self.process(family="icons")
        self.assertEqual(self.stand.jobs[-1]["method"], "grid")
        self.process(method="average")
        self.assertEqual(self.stand.jobs[-1]["method"], "average")
        with self.assertRaises(PixelError):
            self.process(method="magic")

    def test_a_choice_replaces_a_command_that_reduces(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {"method": {"command": "shrink"}}}, "methods": {"default": "dominant"}})
        self.environment()
        self.process()
        self.assertEqual(self.stand.jobs[-1]["only"], ["reduce"])


class TheEnvironment(Case):
    def test_requirements_pin_what_the_code_says_and_give_a_hash_for_every_file(self) -> None:
        text = REQUIREMENTS.read_text()
        pins = dict(re.findall(r"^([a-z]+)==([0-9.]+) \\$", text, re.MULTILINE))
        self.assertEqual(pins, pixel.PINNED)
        for block in re.split(r"\n(?=[a-z]+==)", text.split("\n\n", 1)[1].strip()):
            hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", block)
            self.assertGreater(len(hashes), 10, block[:40])
            self.assertEqual(len(hashes), len(set(hashes)))
            self.assertEqual(len([line for line in block.splitlines() if line.strip()]), len(hashes) + 1)  # nothing in it but the pin and its hashes

    def test_setup_without_yes_says_what_would_be_installed_and_does_nothing(self) -> None:
        done = pixel.setup(self.home / "fresh")
        self.assertEqual(self.stand.calls, [])
        self.assertFalse((self.home / "fresh").exists())
        self.assertEqual((done["done"], done["ready"]), (False, False))
        self.assertEqual({item["package"]: item["version"] for item in done["would_install"]}, pixel.PINNED)
        self.assertIn("pypi.org", done["from"])
        self.assertGreater(done["download_mb"], 0)
        self.assertGreater(done["disk_mb"], done["download_mb"])
        self.assertEqual(done["into"], str(self.home / "fresh" / "env"))
        self.assertIn("--yes", done["asking"])

    def test_setup_with_yes_makes_a_venv_and_installs_there_with_hashes_and_nowhere_else(self) -> None:
        done = pixel.setup(self.home, yes=True)
        env = self.home / "env"
        python = str(pixel._python_of(env))
        self.assertEqual(self.stand.calls[0][:3], [sys.executable, "-m", "venv"])
        install = next(call for call in self.stand.calls if call[1:3] == ["-m", "pip"])
        self.assertEqual(install[0], python)  # pip of the new environment, not of the Python that is in use
        for word in ("install", "--require-hashes", "--only-binary", ":all:", "-r", str(REQUIREMENTS)):
            self.assertIn(word, install)
        self.assertEqual(install[install.index("--only-binary") + 1], ":all:")
        self.assertFalse([call for call in self.stand.calls if call[0] == sys.executable and "pip" in call])
        self.assertTrue(done["ready"] and done["done"])
        marker = formats.read(env / "keepcool-env.json", "pixelenv")
        self.assertEqual((marker["pillow"], marker["numpy"]), (pixel.PINNED["pillow"], pixel.PINNED["numpy"]))
        self.assertEqual(pixel.in_use(self.home), (python, "environment"))
        again = pixel.setup(self.home, yes=True)
        self.assertFalse(again["done"])
        self.assertTrue(again["ready"])
        self.assertEqual(len([call for call in self.stand.calls if call[1:3] == ["-m", "pip"]]), 1)

    def test_a_failed_install_says_why_and_leaves_no_mark_of_a_working_environment(self) -> None:
        self.stand.fail_pip = True
        with self.assertRaises(PixelError) as caught:
            pixel.setup(self.home, yes=True)
        self.assertIn("no network", str(caught.exception))
        self.assertIsNone(pixel.in_use(self.home))

    def test_libraries_of_other_versions_than_asked_are_refused(self) -> None:
        self.stand.versions["numpy"] = "1.0.0"
        with self.assertRaises(PixelError) as caught:
            pixel.setup(self.home, yes=True)
        self.assertIn("numpy 1.0.0", str(caught.exception))
        self.assertIsNone(pixel.in_use(self.home))

    def test_a_folder_that_is_not_an_environment_is_not_used(self) -> None:
        (self.home / "env").mkdir()
        (self.home / "env" / "mine.txt").write_text("x")
        with self.assertRaises(PixelError):
            pixel.setup(self.home, yes=True)
        self.assertEqual(self.stand.calls, [])
        self.assertTrue((self.home / "env" / "mine.txt").exists())

    def test_status_says_what_is_there(self) -> None:
        self.assertFalse(pixel.status(self.home)["ready"])
        self.assertIn("pixel setup", pixel.status(self.home)["problem"])
        pixel.setup(self.home, yes=True)
        found = pixel.status(self.home)
        self.assertEqual((found["ready"], found["source"], found["numpy"], found["python_version"]), (True, "environment", pixel.PINNED["numpy"], "3.12.4"))

    def test_status_says_why_a_python_cannot_be_used(self) -> None:
        self.environment()
        with mock.patch.object(pixel, "_run", return_value=(1, "ModuleNotFoundError: No module named 'numpy'")):
            found = pixel.status(self.home)
        self.assertFalse(found["ready"])
        self.assertIn("numpy", found["problem"])

    def test_use_keeps_a_python_in_the_machine_config_and_nothing_else_moves(self) -> None:
        formats.write(self.home / "config.json", "machine", {"projects": [{"path": "/work/game", "models": []}], "load": {"wait_above_gpu_percent": 50}})
        python = self.root / "mypython"
        python.write_bytes(b"")
        done = pixel.use(self.home, str(python))
        self.assertEqual((done["ready"], done["source"], done["python"]), (True, "machine config", str(python)))
        document = formats.read(self.home / "config.json", "machine")
        self.assertEqual(document["pixel"], {"python": str(python)})
        self.assertEqual(document["projects"], [{"path": "/work/game", "models": []}])
        self.assertEqual(document["load"], {"wait_above_gpu_percent": 50})
        pixel.setup(self.home, yes=True)
        self.assertEqual(pixel.in_use(self.home)[1], "machine config")  # the one that was said wins over the environment
        pixel.use(self.home, None)
        self.assertEqual(pixel.in_use(self.home)[1], "environment")
        self.assertNotIn("pixel", formats.read(self.home / "config.json", "machine"))

    def test_a_python_that_cannot_do_the_work_is_not_kept(self) -> None:
        python = self.root / "mypython"
        python.write_bytes(b"")
        with mock.patch.object(pixel, "_run", return_value=(1, "No module named 'PIL'")):
            with self.assertRaises(PixelError) as caught:
                pixel.use(self.home, str(python))
        self.assertIn("Pillow", str(caught.exception))
        self.assertFalse((self.home / "config.json").exists())
        with self.assertRaises(PixelError):
            pixel.use(self.home, str(self.root / "nothing"))
        self.stand.versions["python"] = "3.9.1"
        with self.assertRaises(PixelError) as caught:
            pixel.use(self.home, str(python))
        self.assertIn("3.10", str(caught.exception))

    def test_a_program_of_the_environment_starts_with_nothing_that_says_where_python_or_pip_look_or_install(self) -> None:
        with mock.patch.dict(os.environ, {"PIP_USER": "1", "PIP_TARGET": "/x", "PYTHONPATH": "/evil", "PYTHONHOME": "/x", "KEEP": "me"}):
            environment = pixel._clean_environment()
        self.assertEqual(environment.get("KEEP"), "me")
        for name in ("PIP_USER", "PIP_TARGET", "PYTHONPATH", "PYTHONHOME"):
            self.assertNotIn(name, environment)


class RunningThroughTheStandIn(Case):
    def setUp(self) -> None:
        super().setUp()
        self.environment()
        self.style(pixel={"size": {"height": 32}, "steps": {"background": {}, "reduce": {"method": "dominant"}, "palette": {"count": 8}, "clean": {}}})

    def test_the_small_picture_has_the_name_of_the_large_one_and_the_large_one_is_named(self) -> None:
        large = self.picture("red-potion-1.png")
        done = self.process([large])
        small = self.out / "red-potion-1.png"
        self.assertEqual(done["files"], [str(small)])
        self.assertEqual(done["large"], [str(large)])
        self.assertTrue(done["applied"])
        self.assertEqual(small.read_bytes(), GREEN_PNG)
        self.assertEqual(done["numbers"]["red-potion-1.png"], {step: {"did": True} for step in ("background", "reduce", "palette", "clean")})
        job = self.stand.jobs[0]
        self.assertEqual(job["only"], ["background", "reduce", "palette", "clean"])
        self.assertEqual(job["settings"]["size"], {"height": 32})
        self.assertEqual(job["settings"]["steps"]["palette"], {"count": 8})
        self.assertEqual(job["pictures"][0]["frames"][0]["file"], str(large))
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), [pixel.MARKER, "red-potion-1.png"])

    def test_a_picture_of_another_kind_of_file_is_a_png_when_made_small(self) -> None:
        done = self.process([self.picture("a.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 100), self.picture("b.png")])
        self.assertEqual([Path(name).name for name in done["files"]], ["a.png", "b.png"])
        self.assertEqual([Path(name).name for name in done["large"]], ["a.jpg", "b.png"])

    def test_a_folder_is_an_animation_in_natural_order_and_goes_through_together(self) -> None:
        walk = self.pictures / "walk"
        walk.mkdir()
        for number in (10, 2, 1):
            (walk / f"{number}.png").write_bytes(png(RED))
        (walk / "notes.txt").write_text("not a picture")
        (walk / ".hidden.png").write_bytes(png(RED))
        done = self.process([walk])
        self.assertEqual([Path(name).relative_to(self.out).as_posix() for name in done["files"]], ["walk/1.png", "walk/2.png", "walk/10.png"])
        self.assertEqual([Path(name).name for name in done["large"]], ["1.png", "2.png", "10.png"])
        self.assertEqual(len(self.stand.jobs), 1)
        self.assertEqual(len(self.stand.jobs[0]["pictures"]), 1)  # one picture with three frames: they are decided together

    def test_a_picture_that_was_refused_is_not_in_the_files_and_the_warnings_say_it(self) -> None:
        self.stand.refuse = {"b.png"}
        self.stand.warnings = {"a.png": ["two pieces"]}
        done = self.process([self.picture("a.png"), self.picture("b.png")])
        self.assertEqual([Path(name).name for name in done["files"]], ["a.png"])
        self.assertEqual(done["large"], [str(self.pictures / "a.png")])
        self.assertEqual(done["refused"], {"b.png": "no grid here"})
        self.assertIn("a.png: two pieces", done["warnings"])
        self.assertTrue(any("b.png" in text and "left large" in text and "no grid here" in text for text in done["warnings"]))
        self.assertNotIn("b.png", done["numbers"])
        self.assertFalse((self.out / "b.png").exists())

    def test_nothing_is_written_when_every_picture_is_refused(self) -> None:
        self.stand.refuse = {"a.png"}
        done = self.process([self.picture("a.png")])
        self.assertEqual(done["files"], [])
        self.assertFalse(self.out.exists())

    def test_without_an_environment_it_says_what_to_do(self) -> None:
        (self.home / "config.json").unlink()
        with self.assertRaises(PixelError) as caught:
            self.process()
        self.assertIn("pixel setup", str(caught.exception))

    def test_the_temporary_work_is_cleaned_up(self) -> None:
        with mock.patch("tempfile.tempdir", str(self.root)):
            self.process()
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith("keepcool-pixel-")], [])


class WhatGoesIn(Case):
    def setUp(self) -> None:
        super().setUp()
        self.environment()
        self.style(pixel=ON)

    def refused(self, files: "list[object]", word: str) -> None:
        with self.assertRaises(PixelError) as caught:
            self.process(files)
        self.assertIn(word, str(caught.exception))
        self.assertEqual(self.stand.jobs, [])
        self.assertFalse(self.out.exists())

    def test_what_is_not_a_picture_is_refused_whatever_its_name(self) -> None:
        self.refused([self.picture("fake.png", b"MZ not a picture at all")], "not a PNG, JPEG or WebP")
        self.refused([self.picture("fake.jpg", b"<html>")], "not a PNG, JPEG or WebP")

    def test_a_gif_and_a_drawing_are_refused(self) -> None:
        self.refused([self.picture("a.png", gif((0, 10)))], "gif")
        self.refused([self.picture("a.png", b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"></svg>')], "svg")

    def test_a_file_that_is_not_there_or_is_a_folder_of_nothing(self) -> None:
        self.refused([self.pictures / "nothing.png"], "no such file")
        (self.pictures / "empty").mkdir()
        self.refused([self.pictures / "empty"], "no picture")
        self.refused([], "no picture")

    def test_a_file_that_is_too_large_is_refused_before_it_is_read(self) -> None:
        with mock.patch.object(pixel, "MOST_FILE_BYTES", 10):
            self.refused([self.picture()], "larger than")

    def test_a_link_is_not_followed(self) -> None:
        target = self.picture("real.png")
        link = self.pictures / "link.png"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("this system does not make links")
        self.refused([link], "link")
        folder = self.pictures / "frames"
        folder.mkdir()
        (folder / "1.png").write_bytes(png(RED))
        os.symlink(target, folder / "2.png")
        self.refused([folder], "link")

    def test_two_files_that_would_get_the_same_name_are_refused(self) -> None:
        self.refused([self.picture("a.png"), self.picture("a.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 100)], "would both be written as a.png")

    def test_a_name_that_a_file_cannot_have_is_refused(self) -> None:
        with mock.patch.object(pixel, "_inputs", return_value=[{"name": "x", "animation": False, "frames": [{"path": self.picture(), "name": "con.png"}]}]):
            with self.assertRaises(PixelError):
                self.process()


class WhatGoesOut(Case):
    def setUp(self) -> None:
        super().setUp()
        self.environment()
        self.style(pixel=ON)

    def test_a_file_that_the_chain_did_not_make_is_never_written_over(self) -> None:
        self.out.mkdir()
        mine = self.out / "red-potion-1.png"
        mine.write_bytes(b"somebody's picture")
        with self.assertRaises(PixelError) as caught:
            self.process()
        self.assertIn("did not make it", str(caught.exception))
        self.assertEqual(mine.read_bytes(), b"somebody's picture")

    def test_a_file_that_it_made_is_replaced_by_the_next_run(self) -> None:
        self.process()
        target = self.out / "red-potion-1.png"
        target.write_bytes(b"x")  # changed by somebody
        with self.assertRaises(PixelError):
            self.process()
        self.assertEqual(target.read_bytes(), b"x")
        target.unlink()
        self.process()
        self.process()  # its own, unchanged: fine
        self.assertEqual(target.read_bytes(), GREEN_PNG)

    def test_one_that_is_in_the_way_stops_all_of_them_before_any_is_written(self) -> None:
        self.out.mkdir()
        (self.out / "b.png").write_bytes(b"theirs")
        with self.assertRaises(PixelError):
            self.process([self.picture("a.png"), self.picture("b.png")])
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), ["b.png"])

    def test_the_large_picture_is_never_the_target(self) -> None:
        large = self.picture("a.png")
        with self.assertRaises(PixelError):
            self.process([large], out=self.pictures)
        self.assertEqual(large.read_bytes(), png(RED))

    def test_a_folder_or_a_link_in_the_way_is_refused(self) -> None:
        (self.out / "a.png").mkdir(parents=True)
        with self.assertRaises(PixelError) as caught:
            self.process([self.picture("a.png")])
        self.assertIn("folder", str(caught.exception))
        real = self.root / "real-out"
        real.mkdir()
        link = self.root / "link-out"
        try:
            os.symlink(real, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this system does not make links")
        with self.assertRaises(PixelError) as caught:
            self.process(out=link)
        self.assertIn("link", str(caught.exception))
        self.assertEqual(list(real.iterdir()), [])

    def test_a_list_that_is_damaged_is_said_and_nothing_is_written(self) -> None:
        self.out.mkdir()
        (self.out / pixel.MARKER).write_text("{ nope")
        with self.assertRaises(PixelError) as caught:
            self.process()
        self.assertIn("another folder", str(caught.exception))
        self.assertFalse((self.out / "red-potion-1.png").exists())


class ACommandOfTheProjectInTheChain(Case):
    def setUp(self) -> None:
        super().setUp()
        self.environment()
        tools = self.project / "tools"
        tools.mkdir()
        (tools / "copy.py").write_text("import shutil, sys, pathlib\nsrc = pathlib.Path(sys.argv[1])\nshutil.copy(src, pathlib.Path(sys.argv[2]) / src.name)\n")
        self.commands = {"copy": {"run": [sys.executable, "tools/copy.py", "{file}", "{out}"]}, "nothing": {"run": [sys.executable, "-c", "pass"]}}
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": self.commands})
        self.style(pixel={"size": {"height": 32}, "steps": {"background": {"command": "copy"}, "reduce": {"method": "average"}, "clean": {}}})

    def test_the_steps_around_it_are_run_by_the_chain_in_stretches_and_the_command_gets_the_picture(self) -> None:
        large = self.picture("a.png")
        done = self.process([large], allowed=lambda command: command == self.commands["copy"])
        self.assertEqual([job["only"] for job in self.stand.jobs], [["reduce", "clean"]])
        given = self.stand.jobs[0]["pictures"][0]["frames"][0]["file"]
        self.assertNotEqual(given, str(large))  # what the command wrote, not the large picture
        self.assertTrue(given.endswith("a.png"))
        self.assertEqual(done["numbers"]["a.png"]["background"], {"command": "copy"})
        self.assertEqual(done["large"], [str(large)])

    def test_a_command_that_nobody_approved_does_not_run_and_the_message_says_what_to_do(self) -> None:
        with self.assertRaises(PixelError) as caught:
            self.process([self.picture("a.png")])
        self.assertIn("not been approved", str(caught.exception))
        self.assertIn("background", str(caught.exception))
        self.assertEqual(self.stand.jobs, [])

    def test_a_command_that_the_project_does_not_have_is_named(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"background": {"command": "ghost"}}})
        with self.assertRaises(PixelError) as caught:
            self.process([self.picture("a.png")], allowed=lambda command: True)
        self.assertIn("ghost", str(caught.exception))
        self.assertIn("copy", str(caught.exception))

    def test_a_command_that_writes_no_picture_is_told(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"background": {"command": "nothing"}}})
        with self.assertRaises(PixelError) as caught:
            self.process([self.picture("a.png")], allowed=lambda command: True)
        self.assertIn("one picture", str(caught.exception))

    def test_a_method_that_is_a_command_stands_in_for_the_reduction_and_the_rest_goes_on_after_it(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {"method": {"command": "copy"}}, "palette": {"count": 4}}})
        self.process([self.picture("a.png")], allowed=lambda command: True)
        self.assertEqual([job["only"] for job in self.stand.jobs], [["palette"]])

    def test_a_command_is_run_without_a_shell_and_only_as_it_is_written(self) -> None:
        with mock.patch.object(rounds, "run_command", wraps=rounds.run_command) as run:
            self.process([self.picture("a.png")], allowed=lambda command: True)
        command, project = run.call_args.args[0], run.call_args.args[1]
        self.assertEqual(command, self.commands["copy"])
        self.assertEqual(Path(project), self.project)
        self.assertEqual(run.call_args.kwargs["step"], "background")


class Comparing(Case):
    def setUp(self) -> None:
        super().setUp()
        self.environment()

    def compare(self, **more: object) -> dict:
        arguments = {"project": self.project, "style": "flat", "family": "potions", "subject": None, "files": [self.picture()], "out": self.out, "home": self.home, "allowed": lambda command: False}
        arguments.update(more)
        return pixel.compare(**arguments)  # type: ignore[arg-type]

    def test_each_method_gets_a_folder_with_the_pictures_and_the_style_is_not_changed(self) -> None:
        path = self.style(pixel={"size": {"height": 32}, "steps": {"palette": {"count": 4}}})
        before = path.read_bytes()
        done = self.compare()
        self.assertEqual(sorted(done["methods"]), ["average", "dominant", "grid"])
        for name, found in done["methods"].items():
            self.assertEqual(found["folder"], str(self.out / name))
            self.assertEqual(found["files"], [str(self.out / name / "red-potion-1.png")])
        self.assertEqual([job["method"] for job in self.stand.jobs], ["average", "dominant", "grid"])
        for job in self.stand.jobs:
            self.assertEqual(job["only"], ["reduce", "palette"])  # the reduction is on even though the style did not name it
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(done["large"], [str(self.pictures / "red-potion-1.png")])

    def test_some_methods_only(self) -> None:
        self.style(pixel={"size": {"height": 32}})
        self.assertEqual(sorted(self.compare(which=["grid", "average"])["methods"]), ["average", "grid"])
        with self.assertRaises(PixelError):
            self.compare(which=["magic"])

    def test_a_method_that_needs_a_size_is_left_out_and_says_so(self) -> None:
        self.style(pixel={"steps": {"palette": {"count": 4}}})
        done = self.compare()
        self.assertEqual(sorted(done["methods"]), ["grid"])
        self.assertEqual(sorted(done["skipped"]), ["average", "dominant"])
        self.assertIn("size", done["skipped"]["average"])

    def test_a_refused_picture_is_told_under_the_method(self) -> None:
        self.style(pixel={"size": {"height": 32}})
        self.stand.refuse = {"red-potion-1.png"}
        done = self.compare(which=["grid"])
        self.assertEqual(done["methods"]["grid"]["files"], [])
        self.assertIn("red-potion-1.png", done["methods"]["grid"]["refused"])

    def test_a_style_without_pixel_settings_is_told_what_to_add(self) -> None:
        self.style()
        with self.assertRaises(PixelError) as caught:
            self.compare()
        self.assertIn("size", str(caught.exception))

    def test_a_reduction_that_is_a_command_is_set_aside_for_the_methods(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {"method": {"command": "shrink"}}}})
        self.compare(which=["average"])
        self.assertEqual(self.stand.jobs[0]["settings"]["steps"]["reduce"], {})


class Again(Case):
    """The pictures of a round made small once more, from their large versions, with no drawing: a new round."""

    def setUp(self) -> None:
        super().setUp()
        self.environment()
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {"method": "dominant"}}})
        art = self.project / "art"
        art.mkdir()
        self.big = png(b"\0\0\xff\xff", 8, 8)
        (art / "potion.png").write_bytes(png(RED))
        (art / "potion-big.png").write_bytes(self.big)
        (art / "vial.png").write_bytes(png(RED, 6, 6))
        (art / "gem.png").write_bytes(png(RED, 5, 5))
        for number in (1, 2):
            (art / f"walk-{number}.png").write_bytes(png(RED))
        origin = {"style": "flat", "plan": "plan-20261231093000-0a1b"}
        formats.write(
            art / "sources.json",
            "sources",
            {
                "items": [
                    {"id": "potion", "subject": "potion", "family": "potions", "file": "potion.png", "large": "potion-big.png", "title": "A potion", "origin": origin},
                    {"id": "vial", "subject": "vial", "family": "potions", "file": "vial.png", "origin": origin},
                    {"id": "gem", "subject": "gem", "family": "potions", "file": "gem.png", "origin": origin},
                    {"id": "walk", "subject": "walk", "family": "potions", "frames": [{"file": "walk-1.png", "ms": 90}, {"file": "walk-2.png", "ms": 110}], "origin": origin},
                ]
            },
        )
        self.first = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions", label="first")

    def again(self, **more: object) -> dict:
        arguments = {"project": self.project, "round_name": "potions-01", "home": self.home, "allowed": lambda command: False}
        arguments.update(more)
        return pixel.again(**arguments)  # type: ignore[arg-type]

    def items(self, name: str) -> "dict[str, dict]":
        return {item["id"]: item for item in rounds.read(self.project / "keepcool" / "rounds" / name)["items"]}

    def test_a_new_round_has_the_same_items_with_the_small_pictures_made_from_the_large_ones(self) -> None:
        old_bytes = (self.first / "round.json").read_bytes()
        done = self.again()
        self.assertEqual((done["round"], done["of"], done["made"], done["refused"]), ("potions-02", "potions-01", 3, []))
        self.assertIn("new round", done["note"])
        new = rounds.read(self.project / "keepcool" / "rounds" / "potions-02")
        self.assertEqual([item["id"] for item in new["items"]], ["potion", "vial", "gem", "walk"])
        self.assertEqual((new["kind"], new["family"]), ("choose", "potions"))
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        items = {item["id"]: item for item in new["items"]}
        self.assertEqual((folder / items["potion"]["file"]).read_bytes(), GREEN_PNG)
        self.assertEqual((folder / items["potion"]["large"]).read_bytes(), self.big)
        self.assertEqual(items["potion"]["title"], "A potion")
        self.assertEqual((folder / items["vial"]["large"]).read_bytes(), png(RED, 6, 6))  # it had no large one: the picture it had is the large one now
        self.assertEqual((folder / items["vial"]["file"]).read_bytes(), GREEN_PNG)
        self.assertEqual(items["potion"]["origin"]["pixel"]["steps"], ["reduce"])
        self.assertEqual(items["potion"]["origin"]["pixel"]["method"], "dominant")
        self.assertEqual((items["potion"]["origin"]["again"], items["potion"]["origin"]["plan"]), ({"of": "potions-01"}, "plan-20261231093000-0a1b"))
        self.assertEqual([frame["ms"] for frame in items["walk"]["frames"]], [90, 110])
        self.assertEqual([entry["item"] for entry in done["skipped"]], ["walk"])
        self.assertEqual((self.first / "round.json").read_bytes(), old_bytes)

    def test_the_chain_is_given_the_large_pictures_and_not_the_small_ones(self) -> None:
        given: "dict[str, bytes]" = {}

        def look() -> None:
            for picture in self.stand.jobs[-1]["pictures"]:
                given[picture["name"]] = Path(picture["frames"][0]["file"]).read_bytes()

        self.stand.on_job = look
        self.again()
        self.assertEqual(given, {"potion.png": self.big, "vial.png": png(RED, 6, 6), "gem.png": png(RED, 5, 5)})

    def test_a_picture_that_the_chain_refuses_comes_over_as_it_was(self) -> None:
        self.stand.refuse = {"gem.png"}
        done = self.again()
        self.assertEqual((done["made"], done["refused"]), (2, [{"item": "gem", "why": "no grid here"}]))
        folder = self.project / "keepcool" / "rounds" / "potions-02"
        gem = self.items("potions-02")["gem"]
        self.assertEqual((folder / gem["file"]).read_bytes(), png(RED, 5, 5))
        self.assertNotIn("large", gem)
        self.assertNotIn("pixel", gem["origin"])

    def test_the_method_asked_for_is_the_one_used(self) -> None:
        self.again(method="average")
        self.assertEqual(self.stand.jobs[0]["method"], "average")

    def test_the_method_that_a_person_chose_is_the_one_used_without_one_asked_for(self) -> None:
        self.style(pixel={"size": {"height": 32}, "steps": {"reduce": {}}, "methods": {"default": "grid"}})
        self.again()
        self.assertEqual(self.stand.jobs[0]["method"], "grid")

    def test_a_round_whose_pictures_have_no_pixel_art_on_makes_no_round(self) -> None:
        self.style()
        with self.assertRaises(PixelError) as caught:
            self.again()
        self.assertIn("not on", str(caught.exception))
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").iterdir()], ["potions-01"])

    def test_without_an_environment_it_says_what_to_do_and_makes_no_round(self) -> None:
        (self.home / "config.json").unlink()
        with self.assertRaises(PixelError) as caught:
            self.again()
        self.assertIn("pixel setup", str(caught.exception))
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").iterdir()], ["potions-01"])

    def test_a_round_that_is_not_there_is_told(self) -> None:
        for name in ("potions-09", "../potions-01", ""):
            with self.assertRaises(PixelError) as caught:
                self.again(round_name=name)
            self.assertIn("no round", str(caught.exception))

    def test_a_command_of_the_project_runs_only_if_it_is_approved(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"tiny": {"run": [sys.executable, "-c", "pass"]}}})
        self.style(pixel={"size": {"height": 32}, "steps": {"background": {"command": "tiny"}, "reduce": {}}})
        with self.assertRaises(PixelError) as caught:
            self.again()
        self.assertIn("not been approved", str(caught.exception))
        self.assertEqual([path.name for path in (self.project / "keepcool" / "rounds").iterdir()], ["potions-01"])

    def test_the_command_line_does_it_and_says_it_in_json(self) -> None:
        out, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
            code = pixel.main(["again", "--project", str(self.project), "--round", "potions-01", "--method", "average", "--home", str(self.home)])
        self.assertEqual((code, error.getvalue()), (0, ""))
        self.assertEqual(json.loads(out.getvalue())["round"], "potions-02")
        self.assertEqual(self.stand.jobs[0]["method"], "average")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(error):
            self.assertEqual(pixel.main(["again", "--project", str(self.project), "--round", "nope", "--home", str(self.home)]), 1)
        self.assertIn("no round", error.getvalue())


    def second_round(self, items: "list[dict]") -> str:
        art = self.project / "art2"
        art.mkdir()
        (art / "potion.png").write_bytes(png(RED))
        (art / "still.gif").write_bytes(gif((0, 10)))
        formats.write(art / "sources.json", "sources", {"items": items})
        return rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions").name

    def test_a_gif_in_the_round_does_not_stop_the_other_pictures(self) -> None:
        origin = {"style": "flat"}
        name = self.second_round([
            {"id": "potion", "subject": "potion", "family": "potions", "file": "potion.png", "origin": origin},
            {"id": "still", "subject": "still", "family": "potions", "file": "still.gif", "origin": origin},
        ])
        done = self.again(round_name=name)
        self.assertEqual((done["made"], done["refused"]), (1, []))
        self.assertEqual([entry["item"] for entry in done["skipped"]], ["still"])
        self.assertEqual(sorted(self.items(done["round"])), ["potion", "still"])

    def round_with_parts(self) -> str:
        """A round of a still and an animation of two 4 by 4 frames that has its parts."""
        art = self.project / "art2"
        art.mkdir()
        (art / "potion.png").write_bytes(png(RED))
        for number in (1, 2):
            (art / f"walk-{number}.png").write_bytes(png(RED))
        (art / "walk.parts.json").write_text(json.dumps({"format": "keepcool/parts", "version": 1, "parts": ["head"], "frames": [{"size": [4, 4], "masks": {"head": [1, 2]}}] * 2}), encoding="utf-8")
        origin = {"style": "flat"}
        formats.write(art / "sources.json", "sources", {"items": [
            {"id": "potion", "subject": "potion", "family": "potions", "file": "potion.png", "origin": origin},
            {"id": "walk", "subject": "walk", "family": "potions", "frames": [{"file": "walk-1.png"}, {"file": "walk-2.png"}], "parts": "walk.parts.json", "origin": origin},
        ]})
        return rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions").name

    def test_the_parts_of_an_animation_come_over_with_its_frames_which_are_as_they_were(self) -> None:
        name = self.round_with_parts()
        done = self.again(round_name=name)
        old, new = (self.project / "keepcool" / "rounds" / each for each in (name, done["round"]))
        before, after = self.items(name)["walk"], self.items(done["round"])["walk"]
        self.assertEqual((new / after["parts"]).read_bytes(), (old / before["parts"]).read_bytes())
        self.assertEqual((new / after["parts"]).parent, (new / after["frames"][0]["file"]).parent)
        found = parts.load(new, after)
        assert found is not None
        self.assertEqual(found.names, ("head",))
        self.assertTrue(parts.fits(found, [(4, 4), (4, 4)]))

    def test_parts_that_are_gone_from_the_old_round_are_said_so_and_no_round_is_made(self) -> None:
        name = self.round_with_parts()
        folder = self.project / "keepcool" / "rounds" / name
        (folder / self.items(name)["walk"]["parts"]).unlink()
        with self.assertRaises(PixelError) as caught:
            self.again(round_name=name)
        self.assertIn('the parts of "walk" are not in the round any more', str(caught.exception))
        self.assertEqual(sorted(path.name for path in (self.project / "keepcool" / "rounds").iterdir()), ["potions-01", name])

    def test_what_made_a_picture_is_still_said_after_it_is_made_small_again(self) -> None:
        name = self.second_round([{"id": "potion", "subject": "potion", "family": "potions", "file": "potion.png", "origin": {"style": "flat"}}])
        folder = self.project / "keepcool" / "rounds" / name
        document = rounds.read(folder)
        document["items"][0]["origin"].update({"from": "command", "run": "python make.py", "name": "maker"})
        formats.write(folder / "round.json", "round", document)
        done = self.again(round_name=name)
        origin = self.items(done["round"])["potion"]["origin"]
        self.assertEqual((origin["from"], origin["run"], origin["name"]), ("command", "python make.py", "maker"))
        self.assertEqual(origin["again"], {"of": name})

    def test_the_large_picture_of_one_item_is_not_the_picture_of_another_that_is_named_like_it(self) -> None:
        origin = {"style": "flat"}
        art = self.project / "art2"
        art.mkdir()
        (art / "a.png").write_bytes(png(RED))
        (art / "a-big.png").write_bytes(png(RED, 8, 8))
        (art / "a-large.png").write_bytes(png(RED, 5, 5))
        (art / "ok.png").write_bytes(png(RED))
        formats.write(art / "sources.json", "sources", {"items": [
            {"id": "a", "subject": "a", "family": "potions", "file": "a.png", "large": "a-big.png", "origin": origin},
            {"id": "a-large", "subject": "b", "family": "potions", "file": "a-large.png", "origin": origin},
            {"id": "ok", "subject": "ok", "family": "potions", "file": "ok.png", "origin": origin},
        ]})
        name = rounds.create(self.project, kind="choose", source={"folder": "art2"}, family="potions").name
        self.stand.refuse = {"a.png", "a-large.png"}  # both are carried over as they were: the names of their kept files must differ
        done = self.again(round_name=name)
        folder = self.project / "keepcool" / "rounds" / done["round"]
        items = self.items(done["round"])
        self.assertEqual((folder / items["a"]["large"]).read_bytes(), png(RED, 8, 8))
        self.assertEqual((folder / items["a-large"]["file"]).read_bytes(), png(RED, 5, 5))


class TheCommandLine(Case):
    def kc(self, *arguments: str) -> "tuple[int, str, str]":
        import subprocess

        done = subprocess.run([sys.executable, str(DOOR), "pixel", *arguments], capture_output=True, text=True, timeout=120, check=False)
        return done.returncode, done.stdout, done.stderr

    def test_the_door_knows_the_command(self) -> None:
        import subprocess

        done = subprocess.run([sys.executable, str(DOOR)], capture_output=True, text=True, check=False)
        self.assertIn("pixel", done.stderr)

    def test_methods_are_listed_without_numpy(self) -> None:
        code, out, _ = self.kc("methods")
        self.assertEqual(code, 0)
        listed = {item["name"]: item for item in json.loads(out)["methods"]}
        self.assertEqual(sorted(listed), ["average", "dominant", "grid"])
        self.assertFalse(listed["grid"]["fixed_size"])
        self.assertTrue(all(item["available"] and item["needs"] == [] for item in listed.values()))

    def test_setup_without_yes_installs_nothing(self) -> None:
        code, out, _ = self.kc("setup", "--home", str(self.home / "fresh"))
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["done"])
        self.assertFalse((self.home / "fresh").exists())

    def test_status_before_and_an_error_in_words(self) -> None:
        code, out, _ = self.kc("status", "--home", str(self.home))
        self.assertEqual((code, json.loads(out)["ready"]), (0, False))
        code, out, error = self.kc("choose", "--project", str(self.project), "--style", "nostyle", "--method", "grid")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("nostyle", error)

    def test_choose_through_the_door(self) -> None:
        path = self.style()
        code, out, _ = self.kc("choose", "--project", str(self.project), "--style", "flat", "--family", "icons", "--method", "dominant")
        self.assertEqual(code, 0)
        self.assertEqual(formats.read(path, "style")["pixel"]["methods"], {"families": {"icons": "dominant"}})
        self.assertEqual(json.loads(out)["method"], "dominant")

    def test_main_runs_in_process_too(self) -> None:
        self.style(pixel=ON)
        self.environment()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pixel.main(["run", "--project", str(self.project), "--style", "flat", "--family", "potions", "--in", str(self.picture()), "--out", str(self.out), "--home", str(self.home)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["files"], [str(self.out / "red-potion-1.png")])


class Hardening(Case):
    """What a project, a folder of pictures or a crash must not be able to do to the chain."""

    def setUp(self) -> None:
        super().setUp()
        self.environment()
        self.style(pixel=ON)

    def test_setup_runs_python_isolated_and_away_from_the_project(self) -> None:
        pixel.setup(self.home / "fresh", yes=True)
        seen = 0
        for call, isolated, cwd in zip(self.stand.calls, self.stand.isolated, self.stand.cwds):
            if call[1:3] in (["-m", "venv"], ["-m", "pip"]):
                seen += 1
                self.assertTrue(isolated, call)  # a venv.py or pip.py in the folder it runs from must not be imported
                self.assertEqual(cwd, pixel.PLUGIN, call)
        self.assertEqual(seen, 2)

    def test_the_answer_of_the_chain_is_read_however_long_the_output_is(self) -> None:
        code = "import json; print('x' * 100); print('y' * 200000); print(json.dumps({'pictures': ['z' * 100000]}))"
        code_exit, text = REAL_RUN([sys.executable, "-c", code], 60)
        self.assertEqual(code_exit, 0)
        self.assertEqual(len(pixel._last_json(text)["pictures"][0]), 100000)

    def test_two_animations_with_the_folders_of_one_name_are_refused_and_not_one_of_them_lost(self) -> None:
        for where, frame in (("a", "1.png"), ("b", "2.png")):
            (self.pictures / where / "walk").mkdir(parents=True)
            (self.pictures / where / "walk" / frame).write_bytes(png(RED))
        with self.assertRaises(PixelError) as caught:
            self.process([self.pictures / "a" / "walk", self.pictures / "b" / "walk"])
        self.assertIn("walk", str(caught.exception))
        self.assertEqual(self.stand.jobs, [])

    def test_a_crash_between_two_pictures_does_not_block_the_folder_for_good(self) -> None:
        first, second = self.picture("a.png"), self.picture("b.png")
        made = []
        real = formats._create

        def breaks(path: Path, content: bytes) -> None:
            if str(path).endswith(".png"):
                made.append(path)
                if len(made) == 2:
                    raise OSError("the disk is full")
            real(path, content)

        with mock.patch.object(formats, "_create", breaks):
            with self.assertRaises(OSError):
                self.process([first, second])
        self.assertTrue((self.out / "a.png").is_file())
        self.process([first, second])  # the picture that was written is this chain's own: it says nothing about "did not make it"
        self.assertTrue((self.out / "b.png").is_file())

    def _stop_after_the_first_picture(self, files: "list[Path]") -> None:
        made = []
        real = formats._create

        def breaks(path: Path, content: bytes) -> None:
            if str(path).endswith(".png"):
                made.append(path)
                if len(made) == 2:
                    raise OSError("the disk is full")
            real(path, content)

        with mock.patch.object(formats, "_create", breaks):
            with self.assertRaises(OSError):
                self.process(files)

    def test_a_stop_and_then_other_pictures_do_not_block_the_folder_for_good(self) -> None:
        first, second, third = self.picture("a.png"), self.picture("b.png"), self.picture("c.png")
        self._stop_after_the_first_picture([first, second])
        self.process([third])  # other pictures are asked for: the list of what was about to be written is replaced
        self.process([first, second])  # the picture that was written before the stop is still this chain's own
        self.assertTrue((self.out / "b.png").is_file())

    def test_two_stops_in_a_row_do_not_block_the_folder_for_good(self) -> None:
        first, second = self.picture("a.png"), self.picture("b.png")
        self._stop_after_the_first_picture([first, second])
        changed = self.picture("a.png", GREEN_PNG)
        real_create, real_replace = formats._create, formats._replace

        def breaks_at_once(real: "Callable[[Path, bytes], None]") -> "Callable[[Path, bytes], None]":
            def write(path: Path, content: bytes) -> None:
                if str(path).endswith(".png"):
                    raise OSError("the disk is full")
                real(path, content)

            return write

        with mock.patch.object(formats, "_create", breaks_at_once(real_create)), mock.patch.object(formats, "_replace", breaks_at_once(real_replace)):
            with self.assertRaises(OSError):
                self.process([changed, second])  # stops before the file that is there is replaced
        self.process([first, second])
        self.assertTrue((self.out / "b.png").is_file())

    def test_a_folder_of_pictures_that_is_a_link_is_not_read(self) -> None:
        real = self.root / "real"
        real.mkdir()
        (real / "1.png").write_bytes(png(RED))
        link_folder(real, self.pictures / "walk")
        with self.assertRaises(PixelError) as caught:
            self.process([self.pictures / "walk"])
        self.assertIn("link", str(caught.exception))

    def test_a_junction_to_a_folder_of_pictures_is_not_read_either(self) -> None:
        real = self.root / "real"
        real.mkdir()
        (real / "1.png").write_bytes(png(RED))
        junction(real, self.pictures / "walk")
        with self.assertRaises(PixelError) as caught:
            self.process([self.pictures / "walk"])
        self.assertIn("link", str(caught.exception))

    def test_a_picture_whose_name_has_a_digit_that_int_does_not_read_is_no_trace(self) -> None:
        folder = self.pictures / "walk"
        folder.mkdir()
        for name in (chr(0xB2) + "1.png", "2.png"):
            (folder / name).write_bytes(png(RED))
        done = self.process([folder])
        self.assertEqual(len(done["files"]), 2)

    def test_pictures_are_not_written_through_a_link_in_the_project(self) -> None:
        outside = self.root / "elsewhere"
        outside.mkdir()
        for make in (link_folder, junction):
            with self.subTest(make=make.__name__):
                place = self.project / f"art-{make.__name__}"
                make(outside, place)
                with self.assertRaises(PixelError):
                    self.process(out=place / "small")  # the link is above the folder
                with self.assertRaises(PixelError):
                    self.process(out=place)  # and it is the folder itself
                self.assertEqual(list(outside.iterdir()), [])

    def test_an_animation_folder_that_is_a_junction_in_out_is_not_written_through(self) -> None:
        outside = self.root / "elsewhere"
        outside.mkdir()
        (self.pictures / "walk").mkdir()
        (self.pictures / "walk" / "1.png").write_bytes(png(RED))
        self.out.mkdir()
        junction(outside, self.out / "walk")
        with self.assertRaises(PixelError):
            self.process([self.pictures / "walk"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_the_ids_of_a_round_that_are_not_names_stay_out_of_the_paths_of_again(self) -> None:
        art = self.project / "art"
        art.mkdir()
        (art / "potion.png").write_bytes(png(RED))
        formats.write(art / "sources.json", "sources", {"items": [{"id": "potion", "subject": "potion", "family": "potions", "file": "potion.png", "origin": {"style": "flat", "plan": "plan-20261231093000-0a1b"}}]})
        made = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="potions", label="first")
        document = json.loads((made / "round.json").read_text(encoding="utf-8"))
        document["items"][0]["id"] = "../../../escape"
        (made / "round.json").write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises((PixelError, formats.FormatError)):
            pixel.again(self.project, made.name, self.home, lambda command: False)
        self.assertFalse(list(self.root.glob("**/escape*")))



class TheDigestOfTheSettings(unittest.TestCase):
    """A digest says what the chain does, so that writing out what it does anyway (a default) is not a change."""

    BASE = {"size": {"height": 24}, "margin": 1, "steps": {"background": {}, "subject": {"keep": "largest"}, "reduce": {"method": "average"}, "clean": {}}}

    def digest(self, **changes: object) -> str:
        return pixel.settings_digest({**self.BASE, **changes}, "potions")

    def test_a_default_written_out_is_not_a_change(self) -> None:
        base = {"size": {"height": 24}, "steps": {"reduce": True}}
        same = (
            {"anchor": "bottom"},
            {"margin": 0},
            {"margin": {"left": 0, "top": 0, "right": 0, "bottom": 0}},
            {"margin": {}},
            {"steps": {"reduce": {"method": "average"}}},
            {"steps": {"reduce": {"alpha_threshold": 128, "colours": 3}}},
            {"steps": {"reduce": {"min_coverage": 0.5, "min_cell": 3, "max_cell": 64}}},
        )
        for more in same:
            with self.subTest(more=more):
                self.assertEqual(pixel.settings_digest({**base, **more}, "potions"), pixel.settings_digest(base, "potions"))
        steps = {"background": True, "subject": {"keep": "all", "share": 0.05}, "reduce": {}, "clean": {"outline": False, "isolated": True}}
        written = {**base, "steps": {"background": {"tolerance": 0.07, "soft": 2}, "subject": {}, "reduce": {"method": "average"}, "clean": True}}
        self.assertEqual(pixel.settings_digest({**base, "steps": steps}, "potions"), pixel.settings_digest(written, "potions"))

    def test_what_is_not_the_default_is_a_change(self) -> None:
        base = {"size": {"height": 24}, "steps": {"reduce": True}}
        other = (
            {"anchor": "top"},
            {"margin": 1},
            {"margin": {"left": 0, "top": 0, "right": 0, "bottom": 2}},
            {"steps": {"reduce": {"method": "dominant"}}},
            {"steps": {"reduce": {"colours": 4}}},
            {"steps": {"reduce": True, "clean": {"outline": True}}},
            {"steps": {"reduce": True, "background": {"tolerance": 0.2}}},
            {"size": {"height": 25}},
        )
        seen = {pixel.settings_digest(base, "potions")}
        for more in other:
            with self.subTest(more=more):
                found = pixel.settings_digest({**base, **more}, "potions")
                self.assertNotIn(found, seen)
                seen.add(found)

    def test_a_step_that_a_command_does_is_not_filled_in(self) -> None:
        one = {"steps": {"reduce": True, "clean": {"command": "tidy"}}}
        self.assertNotEqual(pixel.settings_digest(one, "potions"), pixel.settings_digest({"steps": {"reduce": True, "clean": {}}}, "potions"))
        self.assertEqual(pixel.settings_digest(one, "potions"), pixel.settings_digest({**one, "margin": 0}, "potions"))


class TheTable(unittest.TestCase):
    def test_it_needs_nothing_and_says_what_each_method_is(self) -> None:
        from pixelart import catalogue

        for name, method in catalogue.METHODS.items():
            self.assertEqual(name, method.name)
            self.assertRegex(method.run, r"^[a-z_.]+:[a-z_]+$")
            self.assertTrue(method.description)
        self.assertEqual([name for name, method in catalogue.METHODS.items() if not method.fixed_size], ["grid"])
        self.assertTrue(catalogue.METHODS["grid"].learn)
        self.assertNotIn("numpy", sys.modules.get("pixelart.catalogue").__dict__)  # type: ignore[union-attr]

    def test_a_method_that_needs_a_library_of_others_says_which_and_is_unavailable_without_it(self) -> None:
        from pixelart import catalogue

        method = catalogue.Method("other", "a method of somebody else", "pixelart.reduce:run_average", needs=("no_such_library_for_keepcool",), licence="MIT")
        self.assertEqual(catalogue.missing(method), ["no_such_library_for_keepcool"])
        with mock.patch.dict(catalogue.METHODS, {"other": method}):
            found = {item["name"]: item for item in catalogue.listing()}["other"]
        self.assertEqual((found["available"], found["needs"], found["licence"]), (False, ["no_such_library_for_keepcool"], "MIT"))

    def test_the_files_of_the_chain_are_the_ones_the_door_and_the_docs_name(self) -> None:
        root = Path(__file__).resolve().parent.parent / "plugin"
        for name in ("__init__", "__main__", "catalogue", "background", "subject", "reduce", "palette", "clean", "chain", "colour", "pictures", "components", "errors"):
            self.assertTrue((root / "pixelart" / f"{name}.py").is_file(), name)
        self.assertTrue(stat.S_ISREG((root / "pixelart" / "requirements.txt").stat().st_mode))


if __name__ == "__main__":
    unittest.main()
