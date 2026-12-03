"""The rules of a style guide, imported once: what comes in, what leaves the guide, what is refused."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import formats, guide, rules
from keepcool.rules import RulesError

GUIDE = """# The look of the garden

Soft light, few colours.

## Palette

Twelve greens.

## Rules

- One flower per picture.
- No shadows on the ground.

### For the icons

- A dark line all around.

```
## Rules
```

## Story

It began with a seed.
"""

ONE = {"text": "One flower per picture.", "scope": {"level": "project"}, "acts": {"as": "prompt", "prompt": "a single flower"}, "defect": "two objects"}
TWO = {"text": "A dark line all around.", "scope": {"level": "style", "name": "icons"}, "acts": {"as": "guidance"}, "defect": "no outline"}
POINTER = "The rules are in [rules.md](../keepcool/rules.md), which is generated from them: they are not written here."


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "garden"
        self.guide = self.project / "docs" / "style.md"
        self.guide.parent.mkdir(parents=True)
        self.guide.write_bytes(GUIDE.encode("utf-8"))
        self.document: dict = {"guide": "docs/style.md", "section": "Rules", "rules": [ONE, TWO]}

    def refused(self, *words: str, **changes: object) -> None:
        before = self.guide.read_bytes()
        with self.assertRaises(RulesError) as caught:
            guide.bring(self.project, {**self.document, **changes})
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertEqual((self.guide.read_bytes(), rules.load(self.project)), (before, []))


class Bring(Case):
    def test_the_rules_come_in_and_the_chapter_becomes_a_pointer(self) -> None:
        answer = guide.bring(self.project, self.document)
        self.assertEqual(answer, {"added": ["r-001", "r-002"], "already": [], "readable": "keepcool/rules.md", "copy": "keepcool/guide-before-import.md"})
        first, second = rules.load(self.project)
        self.assertEqual((first["state"], first["origin"], first["guide"], first["text"], first["acts"]), ("active", "guide", "docs/style.md", ONE["text"], ONE["acts"]))
        self.assertEqual(second["scope"], TWO["scope"])
        self.assertIn("docs/style.md", first["history"][0]["why"])
        after = self.guide.read_text(encoding="utf-8")
        self.assertEqual(after, GUIDE[: GUIDE.index("- One flower")] + POINTER + "\n\n" + GUIDE[GUIDE.index("## Story") :])
        self.assertIn("One flower per picture.", (self.project / "keepcool" / "rules.md").read_text(encoding="utf-8"))
        self.assertEqual((self.project / "keepcool" / "guide-before-import.md").read_text(encoding="utf-8"), GUIDE)

    def test_showing_says_everything_and_writes_nothing(self) -> None:
        shown = guide.show(self.project, self.document)
        self.assertEqual([rule["text"] for rule in shown["rules"]], [ONE["text"], TWO["text"]])
        self.assertIn("No shadows on the ground.", shown["leaves_the_guide"])
        self.assertIn("A dark line all around.", shown["leaves_the_guide"])
        self.assertNotIn("Story", shown["leaves_the_guide"])
        self.assertEqual(shown["pointer"], POINTER)
        self.assertFalse((self.project / "keepcool").exists())
        self.assertEqual(self.guide.read_text(encoding="utf-8"), GUIDE)

    def test_a_rule_about_the_same_defect_is_pointed_out(self) -> None:
        rules.add(self.project, text="Only one thing.", scope={"level": "project"}, acts={"as": "guidance"}, defect="Two objects ", origin="note", state="active")
        shown = guide.show(self.project, self.document)
        self.assertEqual([rule.get("same_defect") for rule in shown["rules"]], [["r-001"], None])

    def test_without_a_section_the_guide_stays_as_it_is(self) -> None:
        answer = guide.bring(self.project, {"guide": "docs/style.md", "rules": [ONE]})
        self.assertEqual((answer["added"], "copy" in answer), (["r-001"], False))
        self.assertEqual(self.guide.read_text(encoding="utf-8"), GUIDE)
        self.assertFalse((self.project / "keepcool" / "guide-before-import.md").exists())

    def test_the_last_chapter_windows_lines_and_a_byte_order_mark(self) -> None:
        self.guide.write_bytes("# Guide\r\n\r\n# Rules ##\r\n- one\r\n- two".encode("utf-8-sig"))
        guide.bring(self.project, self.document)
        self.assertEqual(self.guide.read_bytes(), f"# Guide\r\n\r\n# Rules ##\r\n\r\n{POINTER}\r\n".encode("utf-8-sig"))

    def test_the_chapter_can_be_the_first_line_of_a_file_with_a_byte_order_mark(self) -> None:
        self.guide.write_bytes("# Rules\n- one\n".encode("utf-8-sig"))
        guide.bring(self.project, self.document)
        self.assertEqual(self.guide.read_bytes(), f"# Rules\n\n{POINTER}\n".encode("utf-8-sig"))

    def test_the_pointer_speaks_the_language_of_the_project_and_finds_the_file_anywhere(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it"}, "folders": {"rules": "docs/my rules.md"}})
        guide.bring(self.project, self.document)
        self.assertIn("Le regole sono in [my rules.md](<my rules.md>)", self.guide.read_text(encoding="utf-8"))

    def test_headings_that_are_underlined_are_headings_too(self) -> None:
        text = "Garden\n======\n\nRules\n-----\n\n- one\n- two\n---\nmore of two\n\nOn the\nstory\n-------\n\nA seed.\n\nEnd\n===\n"
        self.guide.write_bytes(text.encode("utf-8"))
        shown = guide.show(self.project, self.document)["leaves_the_guide"]
        self.assertEqual(shown.strip(), "- one\n- two\n---\nmore of two")
        guide.bring(self.project, self.document)
        self.assertEqual(self.guide.read_bytes().decode("utf-8"), f"Garden\n======\n\nRules\n-----\n\n{POINTER}\n\nOn the\nstory\n-------\n\nA seed.\n\nEnd\n===\n")

    def test_a_chapter_that_starts_with_one_kind_of_heading_may_end_with_the_other(self) -> None:
        for text, kept in (
            ("# Rules\n- one\n\nStory\n=====\nseed\n", "Story\n=====\nseed\n"),
            ("Rules\n=====\n- one\n\nBelow\n---\n- two\n\n# Story\nseed\n", "# Story\nseed\n"),
            ("## Rules\n- one\n\nStory\n-\nseed\n", "Story\n-\nseed\n"),
        ):
            with self.subTest(text=text):
                self.guide.write_bytes(text.encode("utf-8"))
                shown = guide.show(self.project, self.document)["leaves_the_guide"]
                self.assertTrue(shown.lstrip("\n").startswith("- one"))
                self.assertTrue(text.endswith(shown.strip("\n") + "\n\n" + kept))

    def test_a_line_under_something_else_is_not_the_line_of_a_heading(self) -> None:
        inside = "- one\nand more\n---\n\n> quoted\n---\n\n    code\n---\n\n***\n---\n\n~~~\nStory\n-----\n~~~\n"
        self.guide.write_bytes(("## Rules\n" + inside + "## Story\nseed\n").encode("utf-8"))
        self.assertEqual(guide.show(self.project, self.document)["leaves_the_guide"], inside.strip("\n"))

    def test_a_longer_fence_is_closed_only_by_one_as_long(self) -> None:
        inside = "- one\n\n````\n```\n## Story\n```\n````\n"
        self.guide.write_bytes(("## Rules\n" + inside + "## End\nseed\n").encode("utf-8"))
        self.assertEqual(guide.show(self.project, self.document)["leaves_the_guide"], inside.strip("\n"))

    def test_an_edit_made_while_the_rules_come_in_is_not_lost(self) -> None:
        real, edited = rules.add_all, GUIDE.replace("It began with a seed.", "It began with a leaf.")

        def meanwhile(*arguments: object, **more: object) -> object:
            done = real(*arguments, **more)  # type: ignore[arg-type]
            self.guide.write_bytes(edited.encode("utf-8"))
            return done

        with mock.patch.object(rules, "add_all", meanwhile), self.assertRaisesRegex(RulesError, "again"):
            guide.bring(self.project, self.document)
        self.assertEqual(self.guide.read_bytes().decode("utf-8"), edited)
        self.assertEqual(guide.bring(self.project, self.document)["already"], ["r-001", "r-002"])
        after = self.guide.read_text(encoding="utf-8")
        self.assertIn("It began with a leaf.", after)
        self.assertNotIn("No shadows", after)
        self.assertEqual((self.project / "keepcool" / "guide-before-import.md").read_bytes().decode("utf-8"), edited)

    def test_done_twice_it_changes_nothing_more(self) -> None:
        guide.bring(self.project, self.document)
        before = self.guide.read_bytes(), rules.load(self.project)
        answer = guide.bring(self.project, self.document)
        self.assertEqual((answer["added"], answer["already"]), ([], ["r-001", "r-002"]))
        self.assertEqual((self.guide.read_bytes(), rules.load(self.project)), before)

    def test_stopped_in_the_middle_it_is_finished_by_doing_it_again(self) -> None:
        real = formats._replace

        def failing(path: Path, content: bytes) -> None:
            if Path(path) == self.guide:
                raise OSError("the disk is full")
            real(path, content)

        with mock.patch.object(formats, "_replace", failing), self.assertRaises(OSError):
            guide.bring(self.project, self.document)
        self.assertEqual(len(rules.load(self.project)), 2)
        self.assertEqual(guide.bring(self.project, self.document)["already"], ["r-001", "r-002"])
        self.assertNotIn("No shadows", self.guide.read_text(encoding="utf-8"))
        self.assertEqual((self.project / "keepcool" / "guide-before-import.md").read_text(encoding="utf-8"), GUIDE)
        self.assertEqual(len(rules.load(self.project)), 2)


class Refused(Case):
    def test_another_guide_or_another_copy(self) -> None:
        guide.bring(self.project, {"guide": "docs/style.md", "rules": [ONE]})
        (self.project / "docs" / "other.md").write_text("# Rules\n- a\n", encoding="utf-8")
        with self.assertRaises(RulesError) as caught:
            guide.bring(self.project, {**self.document, "guide": "docs/other.md"})
        self.assertIn("done once", str(caught.exception))
        (self.project / "keepcool" / "guide-before-import.md").write_text("something else", encoding="utf-8")
        with self.assertRaises(RulesError):
            guide.bring(self.project, self.document)
        self.assertEqual(self.guide.read_text(encoding="utf-8"), GUIDE)
        self.assertEqual((self.project / "keepcool" / "guide-before-import.md").read_text(encoding="utf-8"), "something else")
        self.assertEqual(len(rules.load(self.project)), 1)

    def test_a_section_that_is_not_there_once(self) -> None:
        self.refused("Colours", "0 times", "Palette", section="Colours")
        self.refused("heading", section=7)
        self.guide.write_text(GUIDE + "\n## Rules\n- again\n", encoding="utf-8")
        self.refused("2 times")
        for empty in ("# Rules", "# Rules\n\n# Story\n"):
            self.guide.write_text(empty, encoding="utf-8")
            self.refused("nothing under")

    def test_every_wrong_rule_is_told_and_nothing_comes_in(self) -> None:
        self.refused("rule 0", "rule 2", rules=[{**ONE, "acts": {"as": "magic"}}, TWO, {**TWO, "scope": {}}])
        self.refused("state", rules=[{**ONE, "state": "active"}])
        self.refused("twice", rules=[ONE, TWO, ONE])
        self.refused("empty", rules=[])
        self.refused("list", rules="all of them")

    def test_a_guide_that_is_not_one(self) -> None:
        outside = self.project.parent / "outside.md"
        outside.write_text("# Rules\n- a\n", encoding="utf-8")
        (self.project / "notes.txt").write_text("# Rules\n- a\n", encoding="utf-8")
        for name in ("../outside.md", str(outside), "docs/none.md", "notes.txt", "", None, "docs/style.md\0", "C:style.md"):
            with self.subTest(name):
                self.refused("", guide=name)
        self.guide.write_bytes(b"# Rules\n\xff\xfe\n")
        self.refused("UTF-8")

    def test_a_guide_in_the_folder_of_git(self) -> None:
        (self.project / ".git").mkdir()
        (self.project / ".git" / "style.md").write_text(GUIDE, encoding="utf-8")
        self.refused("git", guide=".git/style.md")
        self.refused("git", guide="docs/../.git/style.md")

    def test_the_readable_rules_are_not_a_guide(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"folders": {"rules": "docs/style.md"}})
        self.refused("readable")


class CommandLine(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guide.main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def test_show_and_import(self) -> None:
        document = self.project / "found.json"
        document.write_text(json.dumps(self.document), encoding="utf-8")
        code, out, _ = self.run_main("show", "--project", str(self.project), "--document", str(document))
        self.assertEqual((code, len(json.loads(out)["rules"])), (0, 2))
        self.assertEqual(rules.load(self.project), [])
        code, out, _ = self.run_main("import", "--project", str(self.project), "--document", str(document))
        self.assertEqual((code, json.loads(out)["added"]), (0, ["r-001", "r-002"]))

    def test_what_is_wrong_is_one_line(self) -> None:
        document = self.project / "found.json"
        for content in ("{", "[1]", "{}", "[" * 100000):
            document.write_text(content, encoding="utf-8")
            code, out, err = self.run_main("import", "--project", str(self.project), "--document", str(document))
            self.assertEqual((code, out, err.count("\n")), (1, "", 1))
        code, _, err = self.run_main("import", "--project", str(self.project), "--document", str(self.project / "none.json"))
        self.assertEqual((code, err.startswith("keepcool: nothing was imported")), (1, True))
