"""The SessionStart hook: it says that answers are waiting, only for the project it is started in, and never fails a session."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from keepcool import formats

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
HOOKS = PLUGIN / "hooks"
SH = shutil.which("sh")


def entry() -> dict:
    """The one command the hook runs, as Claude Code reads it from hooks.json."""
    document = json.loads((HOOKS / "hooks.json").read_text(encoding="utf-8"))
    (group,) = document["hooks"]["SessionStart"]
    (command,) = group["hooks"]
    return {"matcher": group["matcher"], **command}


class File(unittest.TestCase):
    def test_it_runs_on_startup_and_resume_and_a_script_that_is_there(self) -> None:
        found = entry()
        self.assertEqual(found["type"], "command")
        self.assertEqual(set(found["matcher"].split("|")), {"startup", "resume"})
        self.assertIn('"${CLAUDE_PLUGIN_ROOT}/hooks/session-start.sh"', found["command"])
        self.assertTrue(found["command"].startswith("sh "))
        self.assertTrue((HOOKS / "session-start.sh").is_file())
        self.assertTrue((HOOKS / "session_start.py").is_file())
        self.assertIsInstance(found.get("timeout"), int)

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed")
    def test_the_script_is_clean_for_shellcheck(self) -> None:
        done = subprocess.run(["shellcheck", "-s", "sh", str(HOOKS / "session-start.sh")], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_the_python_file_imports_nothing_of_the_plugin(self) -> None:
        done = subprocess.run([sys.executable, "-X", "importtime", str(HOOKS / "session_start.py")], input="{}", capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0)
        self.assertNotIn("keepcool", done.stderr)


@unittest.skipUnless(SH, "there is no sh here")
class Hook(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.user = self.root / "user"
        self.home = self.user / ".keepcool"
        self.project = self.make_project("garden")
        self.path = os.environ["PATH"]

    def make_project(self, name: str) -> Path:
        project = self.root / name
        (project / "keepcool").mkdir(parents=True)
        formats.write(project / "keepcool" / "keepcool.json", "config", {})
        (project / "src" / "deep").mkdir(parents=True)
        return project

    def page(self, name: str, state: str, project: "Path | None" = None, **more: object) -> None:
        project = project or self.project
        round_name = more.pop("round", "plants-01")
        document = {"id": name, "title": f"title of {name}", "kind": "choose", "url": "http://127.0.0.1:9/", "state": state, "project": str(project), "answers": str(project / "keepcool" / "rounds" / str(round_name) / "answers.json")}
        document.update(more)
        formats.write(self.home / "pages" / f"{name}.json", "page", document)

    def run_hook(self, cwd: "Path | str | None" = None, stdin: "str | None" = None, path: "str | None" = None) -> "subprocess.CompletedProcess[str]":
        """The command of hooks.json, in the environment Claude Code gives it, with the JSON it sends on stdin."""
        if stdin is None:
            stdin = json.dumps({"session_id": "s", "hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd or self.project)})
        environment = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN), "HOME": str(self.user), "USERPROFILE": str(self.user), "PATH": path or self.path}
        return subprocess.run([str(SH), "-c", entry()["command"]], input=stdin, capture_output=True, encoding="utf-8", env=environment, cwd=self.root, timeout=60, check=False)

    def said(self, done: "subprocess.CompletedProcess[str]") -> str:
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        output = json.loads(done.stdout)
        self.assertEqual(set(output), {"hookSpecificOutput"})
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "SessionStart")
        return output["hookSpecificOutput"]["additionalContext"]

    def silent(self, done: "subprocess.CompletedProcess[str]") -> None:
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def fakes(self, **programs: str) -> str:
        """A PATH with these programs in front, each a script of sh."""
        folder = self.root / "fakes"
        folder.mkdir(exist_ok=True)
        for name, body in programs.items():
            (folder / name).write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
            (folder / name).chmod(0o755)
        return str(folder) + os.pathsep + self.path

    def test_answers_that_are_waiting_are_said_with_the_round_and_the_skill(self) -> None:
        self.page("p-1", "sent", round="plants-02")
        text = self.said(self.run_hook())
        self.assertIn("1 round", text)
        self.assertIn("plants-02", text)
        self.assertIn("kc-review", text)

    def test_a_proposal_that_was_answered_is_said_with_its_id_and_the_command_that_collects_it(self) -> None:
        self.page("p-1", "sent", kind="rule", round="r-007")
        text = self.said(self.run_hook())
        self.assertIn("1 proposal", text)
        self.assertIn("r-007", text)
        self.assertIn("proposal collect <id>", text)
        self.assertIn(str(PLUGIN / "kc.py"), text)
        self.assertNotIn("kc-review", text)

    def test_a_comparison_of_methods_that_was_answered_is_said_with_its_id_and_the_command_that_collects_it(self) -> None:
        answers = self.project / "keepcool" / "generated" / "compare-3fa9c01b" / "page" / "answers.json"
        (answers.parent).mkdir(parents=True)
        (answers.parent / "data.json").write_text("{}", encoding="utf-8")  # the folder of the comparison is there
        self.page("p-1", "sent", kind="methods", answers=str(answers))
        text = self.said(self.run_hook())
        self.assertIn("1 comparison", text)
        self.assertIn("3fa9c01b", text)
        self.assertIn("methods collect", text)
        self.assertIn(str(PLUGIN / "kc.py"), text)
        self.assertNotIn("proposal", text)
        self.assertNotIn("kc-review", text)
        self.page("p-2", "collected", kind="methods", answers=str(answers))
        self.page("p-1", "open", kind="methods", answers=str(answers))
        self.silent(self.run_hook())

    def test_a_comparison_whose_answers_are_written_though_its_page_file_says_open_is_said(self) -> None:
        answers = self.project / "keepcool" / "generated" / "compare-3fa9c01b" / "page" / "answers.json"
        answers.parent.mkdir(parents=True)
        (answers.parent / "data.json").write_text("{}", encoding="utf-8")
        self.page("p-1", "open", kind="methods", answers=str(answers))
        self.silent(self.run_hook())  # no answers yet
        formats.write(answers, "answers", {"page": "p-1", "sent": "2026-01-31T09:30:00Z", "answers": {"decision": "none"}})
        self.assertIn("3fa9c01b", self.said(self.run_hook()))
        formats.write(answers, "answers", {"page": "p-9", "sent": "2026-01-31T09:30:00Z", "answers": {"decision": "none"}})  # answers of another page are not this page's
        self.silent(self.run_hook())

    def test_a_comparison_whose_folder_was_deleted_is_not_said(self) -> None:
        answers = self.project / "keepcool" / "generated" / "compare-3fa9c01b" / "page" / "answers.json"
        self.page("p-1", "sent", kind="methods", answers=str(answers))
        self.silent(self.run_hook())

    def test_rounds_and_proposals_are_each_said_once(self) -> None:
        self.page("p-1", "sent", round="plants-02")
        self.page("p-2", "sent", kind="rule", round="t-003")
        self.page("p-3", "sent", kind="rule", round="r-004")
        text = self.said(self.run_hook())
        self.assertIn("1 round of this project was answered", text)
        self.assertIn("2 proposals", text)
        self.assertEqual((text.count("plants-02"), text.count("t-003"), text.count("r-004")), (1, 1, 1))

    def test_a_proposal_that_was_collected_or_is_open_is_not_said(self) -> None:
        self.page("p-1", "collected", kind="rule", round="r-007")
        self.page("p-2", "open", kind="rule", round="r-008")
        other = self.make_project("secret-game")
        self.page("p-3", "sent", project=other, kind="rule", round="r-099")
        self.silent(self.run_hook())

    def test_several_rounds_are_counted_and_named(self) -> None:
        self.page("p-1", "sent", round="plants-02")
        self.page("p-2", "sent", round="trees-01", kind="verdict")
        text = self.said(self.run_hook())
        self.assertIn("2 rounds", text)
        self.assertIn("plants-02", text)
        self.assertIn("trees-01", text)

    def test_from_a_folder_below_the_project_too(self) -> None:
        self.page("p-1", "sent")
        self.assertIn("plants-01", self.said(self.run_hook(cwd=self.project / "src" / "deep")))

    def test_only_a_page_that_was_answered_counts(self) -> None:
        for number, state in enumerate(("open", "collected", "cancelled", "expired")):
            self.page(f"p-{number}", state)
        self.page("p-trust", "sent", kind="trust", round="ab12")
        self.silent(self.run_hook())

    def test_nothing_at_all_is_silence(self) -> None:
        self.silent(self.run_hook())

    def test_other_projects_are_never_named(self) -> None:
        other = self.make_project("secret-game")
        self.page("p-theirs", "sent", project=other, round="hidden-07", title="a secret title")
        self.silent(self.run_hook())
        self.page("p-mine", "sent")
        done = self.run_hook()
        self.said(done)
        self.assertNotIn("hidden-07", done.stdout)
        self.assertNotIn("secret", done.stdout)

    @unittest.skipUnless(os.name == "nt", "paths differ by case only on Windows")
    def test_a_project_written_in_another_case_is_the_same_on_windows(self) -> None:
        self.page("p-1", "sent", project=Path(str(self.project).swapcase()))
        self.assertIn("plants-01", self.said(self.run_hook()))

    def test_a_project_whose_name_is_not_in_ascii_is_found_as_claude_code_writes_it(self) -> None:
        project = self.make_project("jardín über")
        self.page("p-1", "sent", project=project)
        stdin = json.dumps({"cwd": str(project)}, ensure_ascii=False)  # in UTF-8 and not escaped
        self.assertIn("plants-01", self.said(self.run_hook(stdin=stdin)))

    def test_answers_of_a_page_whose_server_died_before_it_could_say_so_are_said_too(self) -> None:
        self.page("p-1", "open", round="plants-02")
        self.page("p-2", "open", round="plants-03")
        for name, page in (("plants-02", "p-1"), ("plants-03", "p-9")):  # the second is of no page
            formats.write(self.project / "keepcool" / "rounds" / name / "answers.json", "answers", {"page": page, "sent": "2026-01-31T09:30:00Z", "answers": {}})
        text = self.said(self.run_hook())
        self.assertIn("plants-02", text)
        self.assertNotIn("plants-03", text)

    def test_many_are_counted_but_only_some_are_named(self) -> None:
        for number in range(13):
            self.page(f"p-{number:02d}", "sent", round=f"plants-{number:02d}")
        text = self.said(self.run_hook())
        self.assertIn("13 rounds", text)
        self.assertIn("plants-09 and 3 more", text)
        self.assertEqual(text.count("plants-"), 10)

    def test_outside_a_project_it_is_silence(self) -> None:
        self.page("p-1", "sent")
        nowhere = self.root / "elsewhere"
        nowhere.mkdir()
        self.silent(self.run_hook(cwd=nowhere))

    def test_whatever_arrives_it_never_fails_the_session(self) -> None:
        self.page("p-1", "sent")
        (self.home / "pages" / "p-broken.json").write_text("{not json", encoding="utf-8")
        (self.home / "pages" / "p-list.json").write_text("[1, 2]", encoding="utf-8")
        (self.home / "pages" / "p-odd.json").write_text(json.dumps({"format": "keepcool/page", "version": 1, "state": "sent", "project": 5, "answers": None}), encoding="utf-8")
        for stdin in ("", "not json", "[]", "null", "{}", '{"cwd": 5}', json.dumps({"cwd": (self.root / "missing").as_posix()})):
            with self.subTest(stdin=stdin):
                done = self.run_hook(stdin=stdin)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("plants-01", self.said(self.run_hook()))  # and the broken files did not hide the good one

    def test_a_pages_folder_that_is_a_file_is_silence(self) -> None:
        self.home.mkdir(parents=True)
        (self.home / "pages").write_text("not a folder", encoding="utf-8")
        self.silent(self.run_hook())

    def test_a_python3_that_only_prints_a_message_is_skipped(self) -> None:
        self.page("p-1", "sent")
        real = Path(sys.executable).as_posix()
        for fake in ("echo 'Python was not found; run without arguments to install from the Microsoft Store'; exit 0", "echo 'Python was not found' >&2; exit 49"):
            with self.subTest(fake=fake):
                path = self.fakes(python3=fake, python=f'exec "{real}" "$@"')
                self.assertIn("plants-01", self.said(self.run_hook(path=path)))

    def test_without_a_working_python_it_is_silence(self) -> None:
        self.page("p-1", "sent")
        path = self.fakes(python3="exit 9", python="echo no", py="exit 3")
        only_sh = str(Path(str(SH)).parent)
        self.silent(self.run_hook(path=path.rsplit(os.pathsep, 1)[0] + os.pathsep + only_sh))

    def test_a_script_that_dies_half_way_is_silence_too(self) -> None:
        self.page("p-1", "sent")
        path = self.fakes(python3='[ "$1" = "-c" ] && exit 0; echo half-written; exit 7')
        self.silent(self.run_hook(path=path))


if __name__ == "__main__":
    unittest.main()
