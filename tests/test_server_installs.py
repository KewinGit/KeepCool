"""Starting the server of Comfy Desktop 2 and of a comfy-cli workspace, and choosing between them and Comfy Desktop 1.

Every folder here is made by the test, in a temporary folder; the system is a parameter, so one machine tests all three layouts.
Nothing here sees the real installations of the machine that runs the tests: the folders of the three ways are patched in Case.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import venv
from pathlib import Path

from keepcool import server
from keepcool.server import ServerError

from unittest import mock

from .test_server import Case, free_port

OPTIONS = ["--listen", "--port", "--base-directory", "--user-directory", "--database-url", "--input-directory", "--output-directory", "--extra-model-paths-config", "--cpu", "--fast"]


def declare(code: Path, options: "list[str]") -> None:
    """Writes the cli_args.py of a server that declares exactly these options."""
    (code / "comfy").mkdir(parents=True, exist_ok=True)
    lines = ["parser = argparse.ArgumentParser()"] + [f'parser.add_argument("{option}", type=str, help="Overrides --port.")' for option in options]
    (code / "comfy" / "cli_args.py").write_text("\n".join(lines) + "\n", encoding="utf-8")


def python_of(folder: Path, system: str) -> Path:
    return folder / "Scripts" / "python.exe" if system == "win32" else folder / "bin" / "python3"


def make_env(folder: Path, system: str, packages: "dict[str, str] | None" = None, cfg: bool = True) -> Path:
    """A virtual environment in the shape of the system: a Python (an empty file), pyvenv.cfg, and the dist-info of the packages."""
    python = python_of(folder, system)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_bytes(b"")
    if cfg:
        (folder / "pyvenv.cfg").write_text("home = nowhere\n", encoding="utf-8")
    site = folder / "Lib" / "site-packages" if system == "win32" else folder / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    for name, version in (packages or {}).items():
        (site / f"{name}-{version}.dist-info").mkdir()
    return python


class Places(unittest.TestCase):
    """Where the registry and the config.ini are looked for, on each system."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "home"

    def test_windows_looks_in_appdata_for_both_names_and_the_settings_are_in_the_same_folders(self) -> None:
        registry, settings, system = server.desktop2_places("win32", {"APPDATA": str(self.root / "ad")}, self.home)
        self.assertEqual(registry, [self.root / "ad" / "Comfy Desktop", self.root / "ad" / "comfyui-desktop-2"])
        self.assertEqual((settings, system), (registry, "win32"))

    def test_windows_without_appdata_has_no_place(self) -> None:
        self.assertIsNone(server.desktop2_places("win32", {}, self.home))
        self.assertIsNone(server.desktop2_places("win32", {"APPDATA": ""}, self.home))

    def test_macos_looks_in_application_support(self) -> None:
        registry, settings, _ = server.desktop2_places("darwin", {"XDG_DATA_HOME": str(self.root / "x")}, self.home)
        base = self.home / "Library" / "Application Support"
        self.assertEqual(registry, [base / "Comfy Desktop", base / "comfyui-desktop-2"])
        self.assertEqual(settings, registry)

    def test_linux_has_its_own_order_and_a_config_folder_apart(self) -> None:
        registry, settings, _ = server.desktop2_places("linux", {}, self.home)
        self.assertEqual(registry, [self.home / ".local" / "share" / "comfyui-desktop-2", self.home / ".local" / "share" / "Comfy Desktop"])
        self.assertEqual(settings, [self.home / ".config" / "comfyui-desktop-2", self.home / ".config" / "Comfy Desktop"])

    def test_linux_follows_the_xdg_variables_when_they_are_absolute_and_ignores_them_otherwise(self) -> None:
        data, config = self.root / "data", self.root / "config"
        registry, settings, _ = server.desktop2_places("linux", {"XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(config)}, self.home)
        self.assertEqual(registry[0], data / "comfyui-desktop-2")
        self.assertEqual(settings[1], config / "Comfy Desktop")
        registry, settings, _ = server.desktop2_places("linux", {"XDG_DATA_HOME": "relative/data", "XDG_CONFIG_HOME": ""}, self.home)
        self.assertEqual(registry[0], self.home / ".local" / "share" / "comfyui-desktop-2")
        self.assertEqual(settings[0], self.home / ".config" / "comfyui-desktop-2")

    def test_comfy_cli_keeps_its_config_in_a_folder_by_system(self) -> None:
        self.assertEqual(server.comfy_cli_places("linux", self.home), ([self.home / ".config" / "comfy-cli"], self.home, "linux"))
        self.assertEqual(server.comfy_cli_places("darwin", self.home)[0], [self.home / "Library" / "Application Support" / "comfy-cli"])
        self.assertEqual(server.comfy_cli_places("win32", self.home)[0], [self.home / "AppData" / "Local" / "comfy-cli"])


class Launch(unittest.TestCase):
    """The arguments an app keeps for its server, cut down."""

    DECLARED = set(OPTIONS)

    def cut(self, text: str) -> "tuple[list[str], list[str], list[str]]":
        return server._launch_options(text, self.DECLARED)

    def test_port_and_listen_go_without_a_word_with_their_values(self) -> None:
        self.assertEqual(self.cut("--port 8000 --cpu --listen 0.0.0.0 --fast"), (["--cpu", "--fast"], [], []))
        self.assertEqual(self.cut("--port=8000 --listen=0.0.0.0"), ([], [], []))

    def test_every_option_that_starts_with_enable_manager_is_left_out_and_told(self) -> None:
        kept, manager, unknown = self.cut("--enable-manager --enable-manager-legacy-ui --cpu")
        self.assertEqual((kept, manager, unknown), (["--cpu"], ["--enable-manager", "--enable-manager-legacy-ui"], []))

    def test_an_option_the_server_does_not_have_goes_with_its_values_and_the_rest_stays_in_order(self) -> None:
        kept, manager, unknown = self.cut("--fast --gone one two --cpu --input-directory /a/b --alsogone")
        self.assertEqual(kept, ["--fast", "--cpu", "--input-directory", "/a/b"])
        self.assertEqual(unknown, ["--gone one two", "--alsogone"])
        self.assertEqual(manager, [])

    def test_a_value_with_no_option_is_left_out(self) -> None:
        self.assertEqual(self.cut("loose --cpu"), (["--cpu"], [], ["loose"]))

    def test_windows_keeps_the_backslashes_and_takes_one_pair_of_quotes_off(self) -> None:
        kept, _, _ = self.cut('--input-directory "C:\\Some One\\in" --output-directory \'D:\\out\'')
        self.assertEqual(kept, ["--input-directory", "C:\\Some One\\in", "--output-directory", "D:\\out"])

    def test_elsewhere_the_shell_rules_apply(self) -> None:
        kept, _, _ = self.cut("--input-directory '/some one/in' --output-directory \"/x y\"")
        self.assertEqual(kept, ["--input-directory", "/some one/in", "--output-directory", "/x y"])

    def test_a_quote_that_is_never_closed_is_an_error_to_report(self) -> None:
        with self.assertRaises(ValueError):
            self.cut('--cpu "open')

    def test_the_warning_names_what_was_left_out_and_nothing_else(self) -> None:
        self.assertEqual(server._launch_warnings("x", [], []), [])
        said = server._launch_warnings("the thing", ["--enable-manager"], ["--gone 1"])
        self.assertEqual(len(said), 2)
        self.assertIn("--enable-manager", said[0])
        self.assertIn("--gone 1", said[1])
        self.assertIn("the thing", said[0])


    def test_a_quote_in_the_middle_of_a_word_works_and_backslashes_stay(self) -> None:
        kept, _, _ = self.cut('--output-directory="D:\\My Images" --cpu')
        self.assertEqual(kept, ["--output-directory=D:\\My Images", "--cpu"])
        kept, _, _ = self.cut("--input-directory 'C:\\a b'x")
        self.assertEqual(kept, ["--input-directory", "C:\\a bx"])
        kept, _, _ = self.cut("--input-directory C:\\Users\\Someone\\in --output-directory D:\\out\\")
        self.assertEqual(kept, ["--input-directory", "C:\\Users\\Someone\\in", "--output-directory", "D:\\out\\"])

    def test_a_hash_is_not_a_comment(self) -> None:
        self.assertEqual(self.cut("--cpu --input-directory /a#b")[0], ["--cpu", "--input-directory", "/a#b"])

    def test_everything_that_could_pass_for_listen_or_port_is_dropped(self) -> None:
        text = "--list x --liste=x -l x --listen --listen=0.0.0.0 --port=1 --po 2 -p 3 --cpu"
        kept, manager, unknown = self.cut(text)
        self.assertEqual(kept, ["--cpu"])
        self.assertEqual(unknown, ["--list x", "--liste=x", "-l x", "--po 2", "-p 3"])  # what the server does not declare is told; port and listen are not
        self.assertEqual(manager, [])

class Dependencies(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.code = self.root / "code"
        self.code.mkdir()

    def requirements(self, text: str) -> None:
        (self.code / "requirements.txt").write_text(text, encoding="utf-8")

    def check(self, system: str, packages: "dict[str, str]", cfg: bool = True) -> "list[str]":
        python = make_env(self.root / "env", system, packages, cfg)
        return server._pinned_problems(self.code, python, system)

    def test_a_match_says_nothing_on_each_system(self) -> None:
        self.requirements("comfy-aimdo==0.6.0\nnumpy==2.1.0\n")
        for system in ("win32", "linux", "darwin"):
            with self.subTest(system=system):
                shutil.rmtree(self.root / "env", ignore_errors=True)
                self.assertEqual(self.check(system, {"comfy_aimdo": "0.6.0", "numpy": "2.1.0"}), [])

    def test_another_version_is_a_problem_that_names_both(self) -> None:
        self.requirements("comfy-aimdo==0.6.0\n")
        self.assertEqual(self.check("linux", {"comfy_aimdo": "0.3.0"}), ["comfy-aimdo 0.3.0, wanted 0.6.0"])

    def test_a_missing_package_is_a_problem(self) -> None:
        self.requirements("comfy-aimdo==0.6.0\n")
        problems = self.check("win32", {"other": "1"})
        self.assertEqual(len(problems), 1)
        self.assertIn("comfy-aimdo", problems[0])
        self.assertIn("0.6.0", problems[0])

    def test_names_are_compared_as_pep_503_does(self) -> None:
        self.requirements("Comfy.Aimdo==0.6.0\nsome_pkg==1.0\n")
        self.assertEqual(self.check("linux", {"comfy_aimdo": "0.6.0", "Some-Pkg": "1.0"}), [])

    def test_lines_that_are_not_exact_pins_are_ignored(self) -> None:
        self.requirements("# comment\n\nnumpy>=2\nfoo==1.0 ; python_version < '3'\nbar[extra]==1.0\nbaz @ https://x/y.whl\nqux~=1.0\nquux!=1.0\n-r other.txt\nnew<3\nold==1.0 # a note\n")
        self.assertEqual(self.check("linux", {"old": "1.0"}), [])
        shutil.rmtree(self.root / "env")
        self.assertEqual(self.check("linux", {}), ["old is missing, wanted 1.0"])

    def test_without_pyvenv_cfg_or_site_packages_or_requirements_nothing_is_checked(self) -> None:
        self.requirements("a==1\n")
        self.assertEqual(self.check("linux", {}, cfg=False), [])
        shutil.rmtree(self.root / "env")
        python = make_env(self.root / "env", "linux")
        shutil.rmtree(self.root / "env" / "lib")
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), [])
        (self.code / "requirements.txt").unlink()
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), [])

    def test_the_reason_names_three_and_counts_the_rest(self) -> None:
        self.requirements("".join(f"p{n}==1\n" for n in range(5)))
        python = make_env(self.root / "env", "linux")
        reason = server._dependency_reason(self.code, python, "linux", "Advice.")
        self.assertIn("p0", reason)
        self.assertIn("p2", reason)
        self.assertNotIn("p3", reason)
        self.assertIn("and 2 more", reason)
        self.assertTrue(reason.endswith("Advice."))

    def test_no_problem_is_no_reason(self) -> None:
        self.requirements("a==1\n")
        python = make_env(self.root / "env", "linux", {"a": "1"})
        self.assertIsNone(server._dependency_reason(self.code, python, "linux", "x"))


    def test_spellings_of_one_version_are_one_version(self) -> None:
        for have, want in (("1.0.0", "1.0"), ("1.0", "1.0.0"), ("2.0.0rc1", "2.0rc1"), ("2.0.0-rc1", "2.0.0rc1"), ("2.0.0.rc1", "2.0rc1"), ("2.0.0RC1", "2.0.0rc1"),
                           ("1.0.0a1", "1.0.0-alpha.1"), ("1.0b2", "1.0.beta2"), ("2.1.0+cu121", "2.1.0"), ("1.2.3", "1.2.3"), ("1.0.post1", "1.0-post1")):
            with self.subTest(have=have, want=want):
                self.assertTrue(server._same_version(have, want))

    def test_other_versions_are_other_versions(self) -> None:
        for have, want in (("1.0", "1.0.1"), ("2.0.0rc1", "2.0.0"), ("2.0.0rc1", "2.0.0rc2"), ("2.0.0a1", "2.0.0b1"), ("2.1.0", "2.1.0+cu121"),
                           ("2.1.0+cu118", "2.1.0+cu121"), ("1.0.post1", "1.0"), ("10.0", "1.0"), ("1.10", "1.1")):
            with self.subTest(have=have, want=want):
                self.assertFalse(server._same_version(have, want))

    def test_a_spelling_difference_is_no_problem_in_the_check_and_a_real_one_is(self) -> None:
        self.requirements("numpy==2.1\nx==2.0rc1\n")
        self.assertEqual(self.check("linux", {"numpy": "2.1.0", "x": "2.0.0rc1"}), [])
        shutil.rmtree(self.root / "env")
        self.assertEqual(self.check("linux", {"numpy": "2.1.1", "x": "2.0.0rc1"}), ["numpy 2.1.1, wanted 2.1"])

    def test_packages_installed_as_eggs_count(self) -> None:
        self.requirements("old==1.0\nold2==2.0\n")
        python = make_env(self.root / "env", "linux")
        site = self.root / "env" / "lib" / "python3.12" / "site-packages"
        (site / "old-1.0-py3.12.egg-info").mkdir()
        (site / "old2-3.0.egg-info").write_text("", encoding="utf-8")
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), ["old2 3.0, wanted 2.0"])

    def test_with_two_python_folders_the_one_pyvenv_cfg_names_is_read_and_else_the_highest_by_number(self) -> None:
        self.requirements("a==1\n")
        python = make_env(self.root / "env", "linux")
        lib = self.root / "env" / "lib"
        shutil.rmtree(lib / "python3.12")
        (lib / "python3.9" / "site-packages").mkdir(parents=True)
        (lib / "python3.10" / "site-packages" / "a-1.dist-info").mkdir(parents=True)
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), [])  # python3.10 is after python3.9, though it sorts before as text
        (self.root / "env" / "pyvenv.cfg").write_text("home = x\nversion = 3.9.18\n", encoding="utf-8")
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), ["a is missing, wanted 1"])
        (self.root / "env" / "pyvenv.cfg").write_text("home = x\nversion_info = 3.10.1.final.0\n", encoding="utf-8")
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), [])
        (self.root / "env" / "pyvenv.cfg").write_text("home = x\nversion = 3.13.0\n", encoding="utf-8")  # a folder that is not there: the highest
        self.assertEqual(server._pinned_problems(self.code, python, "linux"), [])

class Desktop2(Case):
    """The registry of Comfy Desktop 2, the records in it, and the command that comes out."""

    def setUp(self) -> None:
        super().setUp()
        self.registry = self.root / "registry"
        self.config = self.root / "config"
        self.registry.mkdir()
        self.config.mkdir()
        self.system = "linux"
        self.count = 0

    def install(self, name: str = "ComfyUI", nested: bool = True, options: "list[str] | None" = None, packages: "dict[str, str] | None" = None, **fields: object) -> dict:
        """Makes an installation on disk and returns its record (not yet in the registry)."""
        self.count += 1
        install = self.root / f"installs{self.count}" / name
        code = install / "ComfyUI" if nested else install
        code.mkdir(parents=True)
        (code / "main.py").write_text("print('server')\n", encoding="utf-8")
        declare(code, OPTIONS if options is None else options)
        make_env(code / ".venv", self.system, packages)
        return {"id": f"inst-{self.count}", "name": name, "sourceId": "standalone", "installPath": str(install), "status": "installed", **fields}

    def save(self, *records: object, settings: "object | None" = None, settings_in: "Path | None" = None) -> None:
        (self.registry / "installations.json").write_text(json.dumps(list(records)), encoding="utf-8")
        if settings is not None:
            (settings_in or self.registry).mkdir(parents=True, exist_ok=True)
            ((settings_in or self.registry) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")

    def build(self, port: int = 8123, system: "str | None" = None) -> tuple:
        return server.desktop2_command(port, [self.registry], [self.config], system or self.system)

    def reasons(self) -> str:
        arguments, folder, how, notes = self.build()
        self.assertIsNone(arguments)
        self.assertIsNone(folder)
        return "; ".join(notes)

    def test_without_a_registry_file_it_is_not_installed(self) -> None:
        self.assertIsNone(self.build())

    def test_the_first_folder_that_has_a_registry_is_the_registry(self) -> None:
        second = self.root / "second"
        second.mkdir()
        (second / "installations.json").write_text("[]", encoding="utf-8")
        self.assertEqual(server.desktop2_command(1, [self.registry, second], [self.registry, second], "linux")[1:3], (None, "the server of Comfy Desktop 2"))
        record = self.install()
        self.save(record)
        arguments, folder, how, _ = server.desktop2_command(1, [self.registry, second], [self.registry, second], "linux")
        self.assertEqual(folder, Path(record["installPath"]))
        (self.registry / "installations.json").unlink()
        self.assertIn("lists no installation", server.desktop2_command(1, [self.registry, second], [self.registry, second], "linux")[3][0])

    def test_a_standalone_installation_runs_in_its_own_folder_with_its_own_python(self) -> None:
        record = self.install(name="Mine")
        self.save(record)
        arguments, folder, how, warnings = self.build(8123)
        code = Path(record["installPath"]) / "ComfyUI"
        self.assertEqual(arguments, [str(code / ".venv" / "bin" / "python3"), "-s", str(code / "main.py"), "--listen", "127.0.0.1", "--port", "8123"])
        self.assertEqual((folder, warnings), (Path(record["installPath"]), []))
        self.assertIn("Comfy Desktop 2 installation Mine", how)

    def test_the_python_of_each_system(self) -> None:
        for system, expected in (("win32", Path("Scripts") / "python.exe"), ("darwin", Path("bin") / "python3"), ("linux", Path("bin") / "python3")):
            with self.subTest(system=system):
                self.system = system
                record = self.install()
                self.save(record)
                code = Path(record["installPath"]) / "ComfyUI"
                self.assertEqual(self.build()[0][0], str(code / ".venv" / expected))

    def test_python_falls_back_to_plain_python_then_to_the_default_environment(self) -> None:
        record = self.install()
        code = Path(record["installPath"]) / "ComfyUI"
        python3 = code / ".venv" / "bin" / "python3"
        python3.unlink()
        (code / ".venv" / "bin" / "python").write_bytes(b"")
        self.save(record)
        self.assertEqual(self.build()[0][0], str(code / ".venv" / "bin" / "python"))
        (code / ".venv" / "bin" / "python").unlink()
        self.assertIn("no Python", self.reasons())
        envs = make_env(Path(record["installPath"]) / "envs" / "default", "linux")
        self.assertEqual(self.build()[0][0], str(envs))

    def test_the_environment_of_the_code_comes_before_the_default_one(self) -> None:
        record = self.install()
        make_env(Path(record["installPath"]) / "envs" / "default", "linux")
        self.save(record)
        self.assertIn(".venv", self.build()[0][0])

    def test_the_code_may_be_flat(self) -> None:
        record = self.install(nested=False)
        self.save(record)
        arguments, folder, _, _ = self.build()
        self.assertEqual(arguments[2], str(Path(record["installPath"]) / "main.py"))

    def test_a_nested_folder_without_main_py_is_not_replaced_by_the_flat_one(self) -> None:
        record = self.install(nested=False)
        (Path(record["installPath"]) / "ComfyUI").mkdir()
        self.save(record)
        self.assertIn("main.py", self.reasons())

    def test_an_adopted_installation_uses_the_python_and_the_base_folder_it_adopted(self) -> None:
        base = self.root / "docs" / "ComfyUI"
        python = make_env(base / ".venv", "linux")
        record = self.install(adopted=True, adoptedBaseDir=str(base), adoptedPythonPath=str(python))
        self.save(record)
        arguments, folder, _, _ = self.build(9000)
        code = Path(record["installPath"]) / "ComfyUI"
        self.assertEqual(arguments, [str(python), "-s", str(code / "main.py"), "--base-directory", str(base), "--user-directory", str(base / "user"),
                                     "--database-url", "sqlite:///" + (base / "user" / "comfyui.db").as_posix(), "--listen", "127.0.0.1", "--port", "9000"])

    def test_an_adopted_python_that_is_not_a_file_makes_the_record_unusable(self) -> None:
        record = self.install(adopted=True, adoptedBaseDir=str(self.root), adoptedPythonPath=str(self.root / "nowhere"))
        self.save(record)
        self.assertIn("is not a file", self.reasons())

    def test_an_adopted_record_that_is_not_true_is_a_standalone_one(self) -> None:
        record = self.install(adopted="yes", adoptedBaseDir=str(self.root), adoptedPythonPath=str(self.root / "nowhere"))
        self.save(record)
        self.assertNotIn("--base-directory", self.build()[0])

    def test_an_adopted_record_without_a_base_folder_is_unusable(self) -> None:
        python = make_env(self.root / "adopted", "linux")
        self.save(self.install(adopted=True, adoptedPythonPath=str(python)))
        self.assertIn("base folder", self.reasons())

    def test_the_base_options_only_go_where_the_server_declares_them(self) -> None:
        base = self.root / "b"
        python = make_env(base / ".venv", "linux")
        self.save(self.install(options=["--listen", "--port", "--base-directory"], adopted=True, adoptedBaseDir=str(base), adoptedPythonPath=str(python)))
        arguments = self.build()[0]
        self.assertIn("--base-directory", arguments)
        self.assertNotIn("--user-directory", arguments)
        self.assertNotIn("--database-url", arguments)

    def test_the_record_that_was_used_last_comes_first_whichever_of_the_two_dates_is_later(self) -> None:
        old, stopped, launched, none = self.install("Old", lastLaunchedAt=100), self.install("Stopped", lastLaunchedAt=50, lastStoppedAt=500), self.install("Launched", lastLaunchedAt=400), self.install("None")
        self.save(none, old, launched, stopped)
        self.assertIn("installation Stopped", self.build()[2])
        self.save(none, old, launched)
        self.assertIn("installation Launched", self.build()[2])
        self.save(none, old)
        self.assertIn("installation Old", self.build()[2])

    def test_records_with_no_date_or_a_tie_keep_the_order_of_the_file(self) -> None:
        a, b, c = self.install("A"), self.install("B"), self.install("C")
        self.save(a, b, c)
        self.assertIn("installation A", self.build()[2])
        self.save(self.install("D", lastLaunchedAt=7), self.install("E", lastLaunchedAt=7))
        self.assertIn("installation D", self.build()[2])
        self.save(a, self.install("F", lastLaunchedAt="late", lastStoppedAt=True))  # not numbers: no date at all
        self.assertIn("installation A", self.build()[2])

    def test_a_cloud_record_a_record_without_main_py_and_one_that_is_not_installed_are_passed_over(self) -> None:
        cloud = {"id": "inst-c", "name": "Comfy Cloud", "sourceId": "cloud", "remoteUrl": "https://cloud.example/", "status": "installed", "lastLaunchedAt": 9000}
        broken = self.install("Broken", lastLaunchedAt=8000)
        (Path(broken["installPath"]) / "ComfyUI" / "main.py").unlink()
        updating = self.install("Updating", status="updating", lastLaunchedAt=7000)
        good = self.install("Good", lastLaunchedAt=1)
        self.save(cloud, broken, updating, good)
        arguments, folder, how, _ = self.build()
        self.assertIn("installation Good", how)
        no_status = self.install("NoStatus")
        del no_status["status"]
        self.save(cloud, broken, updating, no_status)
        self.assertIn("installation NoStatus", self.build()[2])

    def test_when_none_is_usable_each_record_is_named_with_its_reason_and_a_cloud_one_is_not(self) -> None:
        cloud = {"id": "inst-c", "name": "Comfy Cloud", "sourceId": "cloud", "remoteUrl": "https://cloud.example/"}
        broken = self.install("Broken")
        (Path(broken["installPath"]) / "ComfyUI" / "main.py").unlink()
        updating = self.install("Updating", status="updating")
        self.save(cloud, broken, updating)
        said = self.reasons()
        self.assertIn("Broken", said)
        self.assertIn("main.py", said)
        self.assertIn("Updating", said)
        self.assertIn("updating", said)
        self.assertNotIn("Comfy Cloud", said)
        self.save(cloud)
        self.assertIn("lists no installation", self.reasons())

    def test_when_the_newest_is_broken_the_next_one_is_used(self) -> None:
        newest = self.install("Newest", lastLaunchedAt=2, packages={})
        (Path(newest["installPath"]) / "ComfyUI" / "requirements.txt").write_text("a==1\n", encoding="utf-8")
        older = self.install("Older", lastLaunchedAt=1)
        self.save(newest, older)
        self.assertIn("installation Older", self.build()[2])

    def test_the_dependency_check_makes_a_record_unusable_with_the_advice(self) -> None:
        record = self.install(packages={"comfy_aimdo": "0.3.0"})
        (Path(record["installPath"]) / "ComfyUI" / "requirements.txt").write_text("comfy-aimdo==0.6.0\n", encoding="utf-8")
        self.save(record)
        said = self.reasons()
        self.assertIn("comfy-aimdo 0.3.0, wanted 0.6.0", said)
        self.assertIn("Open the app once", said)
        (Path(record["installPath"]) / "ComfyUI" / "requirements.txt").write_text("comfy-aimdo==0.3.0\n", encoding="utf-8")
        self.assertIsNotNone(self.build()[0])

    def test_the_environment_of_the_other_python_is_the_one_that_is_checked(self) -> None:
        base = self.root / "shared"
        python = make_env(base / ".venv", "linux", {"comfy_aimdo": "0.3.0"})
        record = self.install(adopted=True, adoptedBaseDir=str(base), adoptedPythonPath=str(python))
        (Path(record["installPath"]) / "ComfyUI" / "requirements.txt").write_text("comfy-aimdo==0.6.0\n", encoding="utf-8")
        self.save(record)
        self.assertIn("wanted 0.6.0", self.reasons())

    def test_a_server_whose_options_cannot_be_read_or_lack_listen_is_unusable(self) -> None:
        record = self.install()
        code = Path(record["installPath"]) / "ComfyUI"
        self.save(record)
        (code / "comfy" / "cli_args.py").unlink()
        self.assertIn("cli_args.py", self.reasons())
        declare(code, ["--port"])
        self.assertIn("--listen", self.reasons())

    def test_the_instance_file_is_found_in_the_registry_folder_then_in_the_settings_folder_and_is_optional(self) -> None:
        record = self.install()
        self.save(record)
        self.assertNotIn("--extra-model-paths-config", self.build()[0])
        (self.config / "instance-model-paths").mkdir()
        in_config = self.config / "instance-model-paths" / (record["id"] + ".yaml")
        in_config.write_text("x: 1\n", encoding="utf-8")
        self.assertEqual(self.build()[0][-6:-4], ["--extra-model-paths-config", str(in_config)])
        (self.registry / "instance-model-paths").mkdir()
        in_registry = self.registry / "instance-model-paths" / (record["id"] + ".yaml")
        in_registry.write_text("x: 1\n", encoding="utf-8")
        self.assertIn(str(in_registry), self.build()[0])
        self.assertNotIn(str(in_config), self.build()[0])

    def test_an_id_that_could_climb_out_of_the_folder_is_not_used_for_the_instance_file(self) -> None:
        record = self.install()
        record["id"] = "../../outside"
        (self.registry / "instance-model-paths").mkdir()
        (self.root / "outside.yaml").write_text("x: 1\n", encoding="utf-8")
        self.save(record)
        self.assertNotIn("--extra-model-paths-config", self.build()[0])

    def test_shared_input_and_output_come_from_the_settings_and_own_ones_from_the_record(self) -> None:
        shared_in, shared_out = str(self.root / "shared-in"), str(self.root / "shared-out")
        own_in, own_out = str(self.root / "own-in"), str(self.root / "own-out")
        settings = {"inputDir": shared_in, "outputDir": shared_out}
        record = self.install(inputDir=own_in, outputDir=own_out, useSharedInput=True, useSharedOutput=False)
        self.save(record, settings=settings)
        arguments = self.build()[0]
        self.assertEqual(arguments[arguments.index("--input-directory") + 1], shared_in)
        self.assertEqual(arguments[arguments.index("--output-directory") + 1], own_out)
        record = self.install(inputDir=own_in, outputDir=own_out)  # nothing said about sharing: shared unless it says no
        self.save(record, settings=settings)
        arguments = self.build()[0]
        self.assertEqual((arguments[arguments.index("--input-directory") + 1], arguments[arguments.index("--output-directory") + 1]), (shared_in, shared_out))
        self.save(record, settings={"inputDir": 5})  # the settings have no usable folder: the record's own
        arguments = self.build()[0]
        self.assertEqual(arguments[arguments.index("--input-directory") + 1], own_in)
        self.save(self.install())  # nothing anywhere
        self.assertNotIn("--input-directory", self.build()[0])
        self.assertNotIn("--output-directory", self.build()[0])

    def test_the_settings_are_read_from_the_settings_folder_then_from_the_registry_folder(self) -> None:
        record = self.install()
        from_registry, from_config = str(self.root / "from-registry"), str(self.root / "from-config")
        self.save(record, settings={"inputDir": from_registry})
        self.assertIn(from_registry, self.build()[0])
        self.save(record, settings={"inputDir": from_config}, settings_in=self.config)
        self.assertIn(from_config, self.build()[0])
        self.assertNotIn(from_registry, self.build()[0])

    def test_launch_arguments_come_after_the_rest_and_before_listen_and_port_and_the_dropped_ones_are_told(self) -> None:
        self.save(self.install(launchArgs="--port 8000 --enable-manager --cpu --gone 1 --fast"))
        arguments, _, _, warnings = self.build(8123)
        self.assertEqual(arguments[arguments.index("--cpu"):], ["--cpu", "--fast", "--listen", "127.0.0.1", "--port", "8123"])
        self.assertEqual(len(warnings), 2)
        self.assertIn("--enable-manager", warnings[0])
        self.assertIn("--gone 1", warnings[1])

    def test_launch_arguments_that_are_not_text_or_cannot_be_split_make_the_record_unusable(self) -> None:
        self.save(self.install(launchArgs=["--cpu"]))
        self.assertIn("launch arguments", self.reasons())
        self.save(self.install(launchArgs='--cpu "open'))
        self.assertIn("launch arguments", self.reasons())

    def test_windows_launch_arguments_are_split_the_windows_way(self) -> None:
        self.system = "win32"
        self.save(self.install(launchArgs='--input-directory "C:\\One Two\\in"'))
        arguments = self.build()[0]
        self.assertEqual(arguments[arguments.index("--input-directory") + 1], "C:\\One Two\\in")

    def test_bad_files_are_reasons_and_never_a_crash(self) -> None:
        path = self.registry / "installations.json"
        for text in ("", "not json", "{}", "null", "5", "[" * 100000, '"text"'):
            with self.subTest(text=text[:12]):
                path.write_text(text, encoding="utf-8")
                self.assertIn("installations.json", self.reasons())
        path.write_bytes(b"\xff\xfe\x00bad")
        self.assertIn("installations.json", self.reasons())
        path.write_text("[" + " " * (1024 * 1024) + "]", encoding="utf-8")
        self.assertIn("far too big", self.reasons())

    def test_bad_settings_make_the_way_unusable_and_a_big_one_too(self) -> None:
        record = self.install()
        for text in ("not json", "[]", "5"):
            with self.subTest(text=text):
                self.save(record)
                (self.registry / "settings.json").write_text(text, encoding="utf-8")
                self.assertIn("settings.json", self.reasons())
        (self.registry / "settings.json").write_text("{" + " " * (1024 * 1024) + "}", encoding="utf-8")
        self.assertIn("far too big", self.reasons())

    def test_records_of_the_wrong_type_and_fields_of_the_wrong_type_do_not_crash(self) -> None:
        good = self.install("Good")
        junk = [5, None, "text", [], {}, {"installPath": 5}, {"installPath": ""}, {"installPath": str(self.root / "gone"), "name": 7}, {"installPath": good["installPath"], "id": 7, "name": ["x"], "lastLaunchedAt": "x", "inputDir": 5, "launchArgs": None, "adopted": 1}]
        self.save(*junk)
        arguments, _, how, _ = self.build()
        self.assertIsNotNone(arguments)
        self.save(*junk[:8])
        self.assertIn("main.py", self.reasons())


    def test_timestamps_that_are_not_usable_numbers_count_as_no_timestamp(self) -> None:
        for bad in (10 ** 400, float("inf"), float("-inf"), float("nan"), True, "9", None, [1]):
            with self.subTest(bad=repr(bad)[:20]):
                first, second = self.install("First", lastLaunchedAt=bad, lastStoppedAt=bad), self.install("Second", lastLaunchedAt=5)
                self.save(first, second)
                self.assertIn("installation Second", self.build()[2])
        self.assertIsNone(server._latest({"lastLaunchedAt": 10 ** 400}))

    def test_a_path_that_is_not_absolute_is_never_used(self) -> None:
        relative = self.install(name="Relative")
        relative["installPath"] = "installs/Relative"
        self.save(relative)
        self.assertIn("not an absolute path", self.reasons())
        base = self.root / "b"
        python = make_env(base / ".venv", "linux")
        self.save(self.install(adopted=True, adoptedBaseDir="docs/ComfyUI", adoptedPythonPath=str(python)))
        self.assertIn("absolute path", self.reasons())
        self.save(self.install(adopted=True, adoptedBaseDir=str(base), adoptedPythonPath="b/.venv/bin/python3"))
        self.assertIn("absolute path", self.reasons())

    def test_an_input_or_output_folder_that_is_not_absolute_is_ignored_with_a_word(self) -> None:
        own = str(self.root / "own-in")
        self.save(self.install(inputDir=own, outputDir="out"), settings={"inputDir": "shared/in", "outputDir": "shared/out"})
        arguments, _, _, warnings = self.build()
        self.assertEqual(arguments[arguments.index("--input-directory") + 1], own)
        self.assertNotIn("--output-directory", arguments)
        self.assertEqual(len(warnings), 3)
        self.assertTrue(all("not an absolute path" in one for one in warnings))

    def test_listen_and_port_are_there_once_and_last_whatever_the_launch_arguments_say(self) -> None:
        self.save(self.install(launchArgs="--list x --liste=x -l x --listen --listen=0.0.0.0 --port=1 --port 2 --cpu"))
        arguments = self.build(8123)[0]
        self.assertEqual(arguments[-5:], ["--cpu", "--listen", "127.0.0.1", "--port", "8123"])
        self.assertEqual((arguments.count("--listen"), arguments.count("--port"), arguments.count("-l")), (1, 1, 0))
        self.assertNotIn("--list", arguments)
        self.assertFalse(any(one.startswith("--liste=") or one.startswith("--port=") for one in arguments))

class ComfyCli(Case):
    def setUp(self) -> None:
        super().setUp()
        self.cli = self.root / "cli"
        self.cli.mkdir()
        self.user = self.root / "user"
        self.system = "linux"

    def workspace(self, name: str, options: "list[str] | None" = None, env: str = ".venv", packages: "dict[str, str] | None" = None, at: "Path | None" = None) -> Path:
        folder = at or self.root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "main.py").write_text("print('server')\n", encoding="utf-8")
        declare(folder, OPTIONS if options is None else options)
        if env:
            make_env(folder / env, self.system, packages)
        return folder

    def ini(self, **values: str) -> None:
        text = "[DEFAULT]\n" + "".join(f"{key} = {value}\n" for key, value in values.items())
        (self.cli / "config.ini").write_text(text, encoding="utf-8")

    def build(self, port: int = 8123) -> tuple:
        return server.comfy_cli_command(port, [self.cli], self.user, self.system)

    def default_folder(self) -> Path:
        return self.user / ("comfy" if self.system == "linux" else "Documents/comfy") / "ComfyUI"

    def test_nothing_there_is_not_installed(self) -> None:
        self.assertIsNone(self.build())

    def test_the_default_folder_alone_is_an_installation_even_without_a_config(self) -> None:
        folder = self.workspace("x", at=self.default_folder())
        arguments, run_in, how, warnings = self.build(7000)
        self.assertEqual(arguments, [str(folder / ".venv" / "bin" / "python3"), str(folder / "main.py"), "--listen", "127.0.0.1", "--port", "7000"])
        self.assertEqual((run_in, warnings), (folder, []))
        self.assertIn(str(folder), how)

    def test_the_default_folder_is_not_the_same_on_each_system(self) -> None:
        for system in ("linux", "darwin", "win32"):
            with self.subTest(system=system):
                self.system = system
                shutil.rmtree(self.user, ignore_errors=True)
                folder = self.workspace("x", at=self.default_folder())
                self.assertEqual(self.build()[1], folder)
        self.assertNotEqual(self.root / "comfy" / "ComfyUI", self.root / "Documents" / "comfy" / "ComfyUI")

    def test_a_config_without_a_workspace_is_installed_but_has_nothing_to_use(self) -> None:
        self.ini(default_workspace=str(self.root / "gone"))
        arguments, folder, _, notes = self.build()
        self.assertIsNone(arguments)
        self.assertIn("no workspace", notes[0])

    def test_the_default_workspace_comes_first_then_the_recent_one_then_the_default_folder(self) -> None:
        default, recent, fallback = self.workspace("d"), self.workspace("r"), self.workspace("f", at=self.default_folder())
        self.ini(default_workspace=str(default), recent_workspace=str(recent))
        self.assertEqual(self.build()[1], default)
        (default / "main.py").unlink()
        self.assertEqual(self.build()[1], recent)
        (recent / "main.py").unlink()
        self.assertEqual(self.build()[1], fallback)
        self.ini(recent_workspace=str(recent))
        (recent / "main.py").write_text("", encoding="utf-8")
        self.assertEqual(self.build()[1], recent)

    def test_the_python_is_in_dot_venv_then_venv_and_without_one_the_reason_says_to_give_a_command(self) -> None:
        folder = self.workspace("w", env="venv")
        self.ini(default_workspace=str(folder))
        self.assertEqual(self.build()[0][0], str(folder / "venv" / "bin" / "python3"))
        make_env(folder / ".venv", "linux")
        self.assertEqual(self.build()[0][0], str(folder / ".venv" / "bin" / "python3"))
        shutil.rmtree(folder / ".venv")
        shutil.rmtree(folder / "venv")
        arguments, _, _, notes = self.build()
        self.assertIsNone(arguments)
        self.assertIn("start command", notes[0])

    def test_windows_has_its_python_in_scripts(self) -> None:
        self.system = "win32"
        folder = self.workspace("w")
        self.ini(default_workspace=str(folder))
        self.assertEqual(self.build()[0][0], str(folder / ".venv" / "Scripts" / "python.exe"))

    def test_the_extras_are_for_the_default_workspace_only_and_are_cut_down(self) -> None:
        default, recent = self.workspace("d"), self.workspace("r")
        self.ini(default_workspace=str(default), recent_workspace=str(recent), default_launch_extras="--cpu --port 1 --enable-manager --gone 2 --fast")
        arguments, _, _, warnings = self.build(8123)
        self.assertEqual(arguments[2:], ["--cpu", "--fast", "--listen", "127.0.0.1", "--port", "8123"])
        self.assertEqual(len(warnings), 2)
        (default / "main.py").unlink()
        arguments, folder, _, warnings = self.build(8123)
        self.assertEqual((folder, arguments[2:], warnings), (recent, ["--listen", "127.0.0.1", "--port", "8123"], []))

    def test_extras_that_cannot_be_split_make_the_way_unusable(self) -> None:
        self.ini(default_workspace=str(self.workspace("d")), default_launch_extras='--cpu "open')
        self.assertIn("cannot be split", self.build()[3][0])

    def test_a_bad_config_is_a_reason_and_not_a_crash(self) -> None:
        path = self.cli / "config.ini"
        for text in ("no section at all\n", "[DEFAULT\nx", "\x00\x01"):
            with self.subTest(text=text[:10]):
                path.write_text(text, encoding="utf-8")
                arguments, _, _, notes = self.build()
                self.assertIsNone(arguments)
                self.assertIn("config.ini", notes[0])
        path.write_bytes(b"\xff\xfe\xfa")
        self.assertIn("config.ini", self.build()[3][0])
        path.write_text("[DEFAULT]\n" + "x = " + "y" * (1024 * 1024) + "\n", encoding="utf-8")
        self.assertIn("far too big", self.build()[3][0])

    def test_a_percent_sign_in_the_config_is_text(self) -> None:
        folder = self.workspace("d")
        self.ini(default_workspace=str(folder), default_launch_extras="--cpu --note 100%")
        self.assertEqual(self.build()[0][2], "--cpu")

    def test_the_dependency_check_applies_here_too_with_its_own_advice(self) -> None:
        folder = self.workspace("d", packages={"comfy_aimdo": "0.3.0"})
        (folder / "requirements.txt").write_text("comfy-aimdo==0.6.0\n", encoding="utf-8")
        self.ini(default_workspace=str(folder))
        arguments, _, _, notes = self.build()
        self.assertIsNone(arguments)
        self.assertIn("comfy-aimdo 0.3.0, wanted 0.6.0", notes[0])
        self.assertIn("comfy update", notes[0])

    def test_options_that_cannot_be_read_or_lack_listen_make_it_unusable(self) -> None:
        folder = self.workspace("d")
        self.ini(default_workspace=str(folder))
        declare(folder, ["--port"])
        self.assertIn("--listen", self.build()[3][0])
        (folder / "comfy" / "cli_args.py").unlink()
        self.assertIn("cli_args.py", self.build()[3][0])


    def test_a_workspace_that_is_not_absolute_is_not_used(self) -> None:
        recent = self.workspace("r")
        self.ini(default_workspace="relative/ws", recent_workspace=str(recent))
        arguments, folder, how, warnings = self.build()
        self.assertEqual(folder, recent)
        self.assertEqual(len(warnings), 1)
        self.assertIn("default_workspace relative/ws is not an absolute path", warnings[0])
        self.ini(default_workspace="relative/ws")
        notes = self.build()[3]
        self.assertIn("not an absolute path", notes[0])

    def test_a_config_in_the_encoding_of_the_platform_is_read(self) -> None:
        folder = self.workspace("Caf\xe9")
        (self.cli / "config.ini").write_bytes(f"[DEFAULT]\ndefault_workspace = {folder}\n".encode("cp1252"))
        with mock.patch.object(server.locale, "getpreferredencoding", return_value="cp1252"):
            self.assertEqual(self.build()[1], folder)
        with mock.patch.object(server.locale, "getpreferredencoding", return_value="utf-8"):
            self.assertIsNone(self.build()[0])  # not in that encoding either: a reason
        (self.cli / "config.ini").write_text(f"[DEFAULT]\ndefault_workspace = {folder}\n", encoding="utf-8")  # utf-8 comes first
        with mock.patch.object(server.locale, "getpreferredencoding", return_value="cp1252"):
            self.assertEqual(self.build()[1], folder)

class Plan(Case):
    """The order of the ways, and what is said when none works. The three installations are made in folders of the test."""

    def setUp(self) -> None:
        super().setUp()
        self.system = server._system()
        server.configure(self.home, address="http://127.0.0.1:8190")
        self.appdata, self.local = self.root / "appdata", self.root / "local"
        self.registry = self.root / "registry"
        self.cli = self.root / "cli"
        self.user = self.root / "user"

    def plan(self) -> tuple:
        return server._plan(server.settings(self.home))

    def make_desktop1(self, usable: bool = True) -> None:
        base = self.root / "base"
        app = self.local / "Programs" / "ComfyUI" / "resources" / "ComfyUI"
        (self.appdata / "ComfyUI").mkdir(parents=True, exist_ok=True)
        (self.appdata / "ComfyUI" / "config.json").write_text(json.dumps({"basePath": str(base)}), encoding="utf-8")
        if usable:
            (self.appdata / "ComfyUI" / "extra_models_config.yaml").write_text("x: 1\n", encoding="utf-8")
            (base / ".venv" / "Scripts").mkdir(parents=True, exist_ok=True)
            (base / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
            (app / "web_custom_versions" / "desktop_app").mkdir(parents=True, exist_ok=True)
            (app / "main.py").write_text("", encoding="utf-8")
            declare(app, ["--listen", "--port", "--base-directory", "--extra-model-paths-config", "--front-end-root"])
        self.desktop.return_value = (self.appdata, self.local)

    def make_desktop2(self, usable: bool = True) -> Path:
        self.registry.mkdir(parents=True, exist_ok=True)
        install = self.root / "d2" / "ComfyUI"
        code = install / "ComfyUI"
        code.mkdir(parents=True, exist_ok=True)
        if usable:
            (code / "main.py").write_text("", encoding="utf-8")
            declare(code, OPTIONS)
            make_env(code / ".venv", self.system)
        (self.registry / "installations.json").write_text(json.dumps([{"id": "inst-1", "name": "Two", "installPath": str(install)}]), encoding="utf-8")
        self.desktop2.return_value = ([self.registry], [self.registry], self.system)
        return code

    def make_cli(self, usable: bool = True) -> Path:
        folder = self.root / "ws"
        folder.mkdir(exist_ok=True)
        self.cli.mkdir(exist_ok=True)
        if usable:
            (folder / "main.py").write_text("", encoding="utf-8")
            declare(folder, OPTIONS)
            make_env(folder / ".venv", self.system)
        (self.cli / "config.ini").write_text(f"[DEFAULT]\ndefault_workspace = {folder}\n", encoding="utf-8")
        self.comfy_cli.return_value = ([self.cli], self.user, self.system)
        return folder

    def test_the_start_command_comes_before_every_way(self) -> None:
        self.make_desktop1()
        self.make_desktop2()
        self.make_cli()
        server.configure(self.home, start_command=[sys.executable, "main.py"])
        how, arguments, folder, checking, warnings = self.plan()
        self.assertEqual((how, checking), ("the start command of the machine config", False))

    def test_comfy_desktop_1_comes_before_the_others_where_it_is_usable(self) -> None:
        self.make_desktop1()
        self.make_desktop2()
        self.make_cli()
        how, _, _, checking, warnings = self.plan()
        self.assertEqual((how, checking, warnings), ("the server inside Comfy Desktop", True, []))

    def test_a_comfy_desktop_1_that_is_broken_falls_through_to_comfy_desktop_2(self) -> None:
        self.make_desktop1(usable=False)
        self.make_desktop2()
        self.assertIn("Comfy Desktop 2 installation Two", self.plan()[0])

    def test_comfy_desktop_2_comes_before_comfy_cli(self) -> None:
        self.make_desktop2()
        self.make_cli()
        how, arguments, folder, checking, _ = self.plan()
        self.assertIn("Comfy Desktop 2 installation Two", how)
        self.assertTrue(checking)

    def test_a_comfy_desktop_2_that_is_broken_falls_through_to_comfy_cli(self) -> None:
        self.make_desktop2(usable=False)
        workspace = self.make_cli()
        how, arguments, folder, checking, _ = self.plan()
        self.assertEqual((folder, checking), (workspace, True))
        self.assertIn("comfy-cli workspace", how)

    def test_the_warnings_of_the_way_come_with_the_plan(self) -> None:
        workspace = self.make_cli()
        (self.cli / "config.ini").write_text(f"[DEFAULT]\ndefault_workspace = {workspace}\ndefault_launch_extras = --enable-manager\n", encoding="utf-8")
        warnings = self.plan()[4]
        self.assertEqual(len(warnings), 1)
        self.assertIn("--enable-manager", warnings[0])

    def test_when_nothing_is_usable_one_message_tells_why_for_each_way_that_is_installed(self) -> None:
        self.make_desktop2(usable=False)
        self.make_cli(usable=False)
        self.make_desktop1(usable=False)
        with self.assertRaises(ServerError) as caught:
            self.plan()
        said = str(caught.exception)
        self.assertIn("Comfy Desktop 2 is installed but cannot be used", said)
        self.assertIn("comfy-cli is installed but cannot be used", said)
        self.assertIn("main.py", said)
        self.assertIn("Comfy Desktop 1 is installed but cannot be used", said)
        self.assertIn("--start-command", said)
        self.assertIn("--address", said)
        self.assertNotIn("..", said)  # each reason ends its own sentence once, even when it ends with advice

    def test_a_way_that_is_not_installed_is_not_mentioned(self) -> None:
        self.make_cli(usable=False)
        with self.assertRaises(ServerError) as caught:
            self.plan()
        self.assertNotIn("Comfy Desktop", str(caught.exception))
        self.assertIn("comfy-cli is installed", str(caught.exception))

    def test_with_nothing_installed_the_message_is_the_old_one(self) -> None:
        with self.assertRaises(ServerError) as caught:
            self.plan()
        self.assertIn("KeepCool has no command to start one on this system", str(caught.exception))
        self.assertNotIn("installed", str(caught.exception))

    def test_folders_that_exist_but_hold_nothing_are_not_an_installation(self) -> None:
        self.registry.mkdir()
        self.cli.mkdir()
        self.desktop2.return_value = ([self.registry], [self.registry], self.system)
        self.comfy_cli.return_value = ([self.cli], self.user, self.system)
        with self.assertRaisesRegex(ServerError, "has no command to start one"):
            self.plan()

    def test_an_address_that_is_not_this_machine_is_refused_for_each_way(self) -> None:
        for name, make in (("Comfy Desktop 2", self.make_desktop2), ("comfy-cli", self.make_cli)):
            with self.subTest(way=name):
                self.desktop2.return_value = self.comfy_cli.return_value = None
                make()
                server.configure(self.home, address="http://[::1]:9999")
                with self.assertRaisesRegex(ServerError, f"{name} is only started on 127.0.0.1"):
                    self.plan()
                server.configure(self.home, address="http://localhost:9999")
                self.assertTrue(self.plan()[3])

    def test_a_remote_address_with_nothing_installed_is_the_old_message(self) -> None:
        server.configure(self.home, address="http://[::1]:9999")
        with self.assertRaisesRegex(ServerError, "no command to start one"):
            self.plan()

    def test_the_port_of_the_address_is_the_port_of_the_command(self) -> None:
        self.make_desktop2()
        server.configure(self.home, address="http://127.0.0.1:8777")
        self.assertEqual(self.plan()[1][-2:], ["--port", "8777"])


    def pins_in_desktop1(self, installed: str, wanted: str) -> None:
        """Gives the requirements of the app of Comfy Desktop 1 a pin, and its environment a package at another version."""
        app = self.local / "Programs" / "ComfyUI" / "resources" / "ComfyUI"
        (app / "requirements.txt").write_text(f"comfy-aimdo=={wanted}\n", encoding="utf-8")
        venv_folder = self.root / "base" / ".venv"
        (venv_folder / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
        (venv_folder / "Lib" / "site-packages" / f"comfy_aimdo-{installed}.dist-info").mkdir(parents=True)

    def test_a_comfy_desktop_1_whose_environment_does_not_meet_its_pins_falls_through_to_desktop_2(self) -> None:
        self.make_desktop1()
        self.pins_in_desktop1("0.3.0", "0.6.0")
        self.make_desktop2()
        self.assertIn("Comfy Desktop 2 installation Two", self.plan()[0])
        (self.root / "d2" / "ComfyUI" / "ComfyUI" / "main.py").unlink()
        with self.assertRaises(ServerError) as caught:
            self.plan()
        self.assertIn("Comfy Desktop 1 is installed but cannot be used", str(caught.exception))
        self.assertIn("comfy-aimdo 0.3.0, wanted 0.6.0", str(caught.exception))

    def test_a_comfy_desktop_1_whose_pins_are_met_is_used(self) -> None:
        self.make_desktop1()
        self.pins_in_desktop1("0.6.0", "0.6.0")
        self.make_desktop2()
        self.assertEqual(self.plan()[0], "the server inside Comfy Desktop")

    def test_a_folder_that_may_not_be_read_makes_that_way_a_reason_and_the_next_is_tried(self) -> None:
        self.make_desktop2()
        workspace = self.make_cli()
        real = Path.is_file

        def deny(path: Path) -> bool:
            if path.name == "installations.json":
                raise PermissionError(13, "denied")
            return real(path)

        with mock.patch.object(Path, "is_file", deny):
            self.assertEqual(self.plan()[2], workspace)
            self.comfy_cli.return_value = None
            with self.assertRaises(ServerError) as caught:
                self.plan()
        self.assertIn("Comfy Desktop 2 may be installed but cannot be used", str(caught.exception))
        self.assertIn("denied", str(caught.exception))
        self.assertIn("--start-command", str(caught.exception))

    def test_under_the_patches_of_these_tests_the_real_folders_of_the_machine_are_never_looked_at(self) -> None:
        """A complete installation sits where each system would have it, and the real functions would find it: the patches are what hides it."""
        home = self.root / "realhome"
        environment = {"APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local"), "HOME": str(home), "USERPROFILE": str(home), "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": ""}
        with mock.patch.dict(os.environ, environment), mock.patch.object(Path, "home", return_value=home):
            places = server.desktop2_places(self.system, os.environ, home)
            self.registry = places[0][0]
            self.make_desktop2()
            self.desktop2.return_value = None  # the patch of Case again
            cli_places = server.comfy_cli_places(self.system, home)
            fallback = home / ("comfy" if self.system == "linux" else "Documents/comfy") / "ComfyUI"
            fallback.mkdir(parents=True)
            (fallback / "main.py").write_text("", encoding="utf-8")
            declare(fallback, OPTIONS)
            make_env(fallback / ".venv", self.system)
            self.assertIsNotNone(server.desktop2_command(1, places[0], places[1], self.system)[0])  # what the real functions would give is usable
            self.assertIsNotNone(server.comfy_cli_command(1, *cli_places)[0])
            with self.assertRaisesRegex(ServerError, "has no command to start one"):
                self.plan()

class RealStart(Case):
    """The server of a fake Comfy Desktop 2 installation and of a fake comfy-cli workspace, started for real, on every system."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        cls.venv = Path(cls.folder.name) / "venv"
        venv.create(cls.venv, with_pip=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def environment(self, folder: Path) -> None:
        shutil.copytree(self.venv, folder, symlinks=True, dirs_exist_ok=True)

    def server_in(self, code: Path) -> None:
        code.mkdir(parents=True, exist_ok=True)
        (code / "main.py").write_text(self.stub.read_text(encoding="utf-8"), encoding="utf-8")
        declare(code, OPTIONS)
        self.environment(code / ".venv")

    def test_a_comfy_desktop_2_installation_is_started_and_stopped_and_its_warnings_are_told(self) -> None:
        registry = self.root / "registry"
        registry.mkdir()
        install = self.root / "install" / "ComfyUI"
        self.server_in(install / "ComfyUI")
        record = {"id": "inst-1", "name": "Real", "installPath": str(install), "status": "installed", "launchArgs": "--port 1 --enable-manager --cpu"}
        (registry / "installations.json").write_text(json.dumps([{"id": "inst-c", "name": "Cloud", "sourceId": "cloud"}, record]), encoding="utf-8")
        self.desktop2.return_value = ([registry], [registry], server._system())
        port = free_port()
        server.configure(self.home, address=f"http://127.0.0.1:{port}")
        done = server.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual(done["started"], True)
        self.assertIn("Comfy Desktop 2 installation Real", done["how"])
        self.assertEqual(len(done["warnings"]), 1)  # the manager only: the server offers a checkpoint
        self.assertIn("--enable-manager", done["warnings"][0])
        log = (self.home / "comfyui.log").read_text()
        self.assertIn("'--listen', '127.0.0.1'", log)
        self.assertIn(f"'--port', '{port}'", log)
        self.assertNotIn("'1'", log)  # the port of launchArgs is not passed on
        server.stop(self.home)
        self.assertNotListening(f"http://127.0.0.1:{port}")

    def test_a_comfy_cli_workspace_is_started(self) -> None:
        config = self.root / "cli"
        config.mkdir()
        workspace = self.root / "workspace"
        self.server_in(workspace)
        (config / "config.ini").write_text(f"[DEFAULT]\ndefault_workspace = {workspace}\ndefault_launch_extras = --cpu\n", encoding="utf-8")
        self.comfy_cli.return_value = ([config], self.root / "nohome", server._system())
        port = free_port()
        server.configure(self.home, address=f"http://127.0.0.1:{port}")
        done = server.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual((done["started"], done["warnings"]), (True, []))
        self.assertIn("comfy-cli workspace", done["how"])
        log = (self.home / "comfyui.log").read_text()
        self.assertIn("'--cpu'", log)
        server.stop(self.home)

    def test_a_server_that_sees_no_checkpoint_is_told_for_these_ways_too(self) -> None:
        config = self.root / "cli"
        config.mkdir()
        workspace = self.root / "workspace"
        self.server_in(workspace)
        (workspace / "main.py").write_text(self.stub.read_text(encoding="utf-8").replace("options.no_models", "True"), encoding="utf-8")
        (config / "config.ini").write_text(f"[DEFAULT]\ndefault_workspace = {workspace}\n", encoding="utf-8")
        self.comfy_cli.return_value = ([config], self.root / "nohome", server._system())
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}")
        done = server.start(self.home, wait_s=60, poll_s=0.1)
        self.assertEqual(len(done["warnings"]), 1)
        self.assertIn("no checkpoint", done["warnings"][0])

    def test_a_way_that_cannot_be_used_starts_nothing(self) -> None:
        registry = self.root / "registry"
        registry.mkdir()
        (registry / "installations.json").write_text("not json", encoding="utf-8")
        self.desktop2.return_value = ([registry], [registry], server._system())
        server.configure(self.home, address=f"http://127.0.0.1:{free_port()}")
        with self.assertRaisesRegex(ServerError, "installations.json"):
            server.start(self.home, wait_s=1)
        self.assertFalse((self.home / "server.json").exists())
        self.assertFalse((self.home / "comfyui.log").exists())


if __name__ == "__main__":
    unittest.main()
