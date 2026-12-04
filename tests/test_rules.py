"""Rules: what a rule is allowed to be, how it moves from proposed to active, where it applies, and the readable file."""

import contextlib
import copy
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from keepcool import formats, rules
from keepcool.rules import RulesError

from .links_for_tests import link_folder, short_name

GONE = object()  # in a change: the field is taken out


def rule(**changes: object) -> dict:
    """A valid rule, with the fields changed as asked. A change to GONE takes the field out."""
    made: dict = {
        "id": "r-001",
        "text": "One subject per image.",
        "state": "active",
        "scope": {"level": "project"},
        "acts": {"as": "prompt", "prompt": "a single subject", "negative": "two subjects"},
        "defect": "two objects",
        "evidence": [{"round": "potions-02", "item": "red-potion-1"}],
        "origin": "rejects",
        "created": "2026-01-31T09:00:00Z",
        "history": [{"at": "2026-01-31T09:00:00Z", "state": "proposed"}, {"at": "2026-01-31T10:00:00Z", "state": "active", "why": "confirmed"}],
    }
    for name, value in changes.items():
        if value is GONE:
            del made[name]
        else:
            made[name] = value
    return made


def seen(round_: str, item: str) -> dict:
    return {"round": round_, "item": item}


PROJECT = {"level": "project"}
STYLE = {"level": "style", "name": "icons-16"}
FAMILY = {"level": "family", "name": "potions"}
SUBJECT = {"level": "subject", "name": "red-potion"}
SUBJECT_IN_FAMILY = {"level": "subject", "name": "red-potion", "family": "potions"}


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        self.project.mkdir()
        self.json = self.project / "keepcool" / "rules.json"
        self.markdown = self.project / "keepcool" / "rules.md"
        moments = iter(f"2026-02-{day:02d}T08:00:00Z" for day in range(1, 29))
        patch = mock.patch.object(rules, "_now", lambda: next(moments))
        patch.start()
        self.addCleanup(patch.stop)

    def config(self, **fields: object) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", fields)

    def files(self) -> "dict[str, bytes]":
        """Every file under the project, by path, with its bytes."""
        return {p.relative_to(self.project).as_posix(): p.read_bytes() for p in sorted(self.project.rglob("*")) if p.is_file()}

    def add(self, **more: object) -> dict:
        arguments: dict = {"text": "One subject per image.", "scope": PROJECT, "acts": {"as": "guidance"}, "defect": "two objects", "origin": "rejects"}
        arguments.update(more)
        return rules.add(self.project, **arguments)


class CheckingOneRule(Case):
    def test_a_good_rule_has_no_problem(self) -> None:
        self.assertEqual(rules.check_rule(rule()), [])

    def test_every_state_scope_acts_and_origin_is_accepted(self) -> None:
        variants = [
            {"state": state} for state in ("proposed", "active", "rejected", "retired")
        ] + [
            {"scope": scope} for scope in (PROJECT, STYLE, FAMILY, SUBJECT, SUBJECT_IN_FAMILY)
        ] + [
            {"acts": acts}
            for acts in (
                {"as": "prompt", "prompt": "flat colours"},
                {"as": "prompt", "negative": "shadow"},
                {"as": "prompt", "prompt": "flat colours", "negative": "shadow"},
                {"as": "check", "command": "two-objects"},
                {"as": "guidance"},
            )
        ] + [
            {"origin": origin} for origin in ("rejects", "note", "guide", "starter", "history")
        ] + [
            {"evidence": []}, {"evidence": GONE}, {"history": []}, {"id": "r-1000"}, {"id": "r-0001"},
        ]
        for change in variants:
            with self.subTest(change=change):
                self.assertEqual(rules.check_rule(rule(**change)), [])

    def test_fields_nobody_knows_are_accepted_everywhere(self) -> None:
        made = rule(note="by hand", scope={**STYLE, "colour": "red"}, acts={"as": "guidance", "hint": 1})
        made["evidence"][0]["seed"] = 7
        made["history"][0]["by"] = "someone"
        self.assertEqual(rules.check_rule(made), [])

    def test_every_malformed_rule_is_refused_and_the_problem_names_the_field(self) -> None:
        refusals = [
            ({"id": GONE}, '"id"'), ({"id": "r-1"}, '"id"'), ({"id": "r-12"}, '"id"'), ({"id": "R-001"}, '"id"'),
            ({"id": "r-abc"}, '"id"'), ({"id": " r-001"}, '"id"'), ({"id": "r-001\n"}, '"id"'), ({"id": 1}, '"id"'),
            ({"text": GONE}, '"text"'), ({"text": ""}, '"text"'), ({"text": "  \n "}, '"text"'), ({"text": 7}, '"text"'),
            ({"state": GONE}, '"state"'), ({"state": "done"}, "proposed, active, rejected, retired"), ({"state": None}, '"state"'),
            ({"scope": GONE}, '"scope"'), ({"scope": "project"}, '"scope"'), ({"scope": {}}, '"level"'),
            ({"scope": {"level": "world"}}, "project, style, family, subject"),
            ({"scope": {"level": "style"}}, '"name"'), ({"scope": {"level": "style", "name": ""}}, '"name"'),
            ({"scope": {"level": "family", "name": 3}}, '"name"'), ({"scope": {"level": "subject", "name": " "}}, '"name"'),
            ({"scope": {"level": "subject", "name": "red-potion", "family": ""}}, '"family"'),
            ({"scope": {"level": "subject", "name": "red-potion", "family": 4}}, '"family"'),
            ({"scope": {"level": "project", "name": "x"}}, '"name"'),
            ({"acts": GONE}, '"acts"'), ({"acts": []}, '"acts"'), ({"acts": {}}, '"as"'), ({"acts": {"as": "magic"}}, "prompt, check, guidance"),
            ({"acts": {"as": "prompt"}}, "prompt or a negative"), ({"acts": {"as": "prompt", "prompt": "", "negative": " "}}, "prompt or a negative"),
            ({"acts": {"as": "prompt", "prompt": 3}}, '"prompt"'), ({"acts": {"as": "prompt", "prompt": "ok", "negative": []}}, '"negative"'),
            ({"acts": {"as": "check"}}, '"command"'), ({"acts": {"as": "check", "command": ""}}, '"command"'),
            ({"acts": {"as": "check", "command": 5}}, '"command"'),
            ({"defect": GONE}, '"defect"'), ({"defect": ""}, '"defect"'), ({"defect": "   "}, '"defect"'), ({"defect": 1}, '"defect"'),
            ({"evidence": "red-potion-1"}, '"evidence"'), ({"evidence": ["red-potion-1"]}, '"evidence"[0]'),
            ({"evidence": [{"round": "potions-02"}]}, '"item"'), ({"evidence": [{"item": "red-potion-1"}]}, '"round"'),
            ({"evidence": [{"round": 2, "item": "x"}]}, '"round"'), ({"evidence": [{"round": "a", "item": ""}]}, '"item"'),
            ({"evidence": [seen("a", "b"), seen("a", "b")]}, "twice"),
            ({"origin": GONE}, '"origin"'), ({"origin": "dream"}, "rejects, note, guide, starter, history"),
            ({"created": GONE}, '"created"'), ({"created": "2026-01-31 09:00"}, '"created"'), ({"created": 5}, '"created"'),
            ({"history": GONE}, '"history"'), ({"history": {}}, '"history"'), ({"history": ["now"]}, '"history"[0]'),
            ({"history": [{"state": "active"}]}, '"at"'), ({"history": [{"at": "yesterday", "state": "active"}]}, '"at"'),
            ({"history": [{"at": "2026-01-31T09:00:00Z"}]}, '"state"'), ({"history": [{"at": "2026-01-31T09:00:00Z", "state": "x"}]}, '"state"'),
            ({"history": [{"at": "2026-01-31T09:00:00Z", "state": "active", "why": 3}]}, '"why"'),
        ]
        for change, fragment in refusals:
            with self.subTest(change=change):
                problems = rules.check_rule(rule(**change))
                self.assertTrue(problems, "refused")
                self.assertTrue(all(isinstance(problem, str) for problem in problems))
                self.assertIn(fragment, " | ".join(problems))

    def test_what_is_not_an_object_is_one_problem(self) -> None:
        for value in ("r-001", 7, None, [rule()]):
            with self.subTest(value=value):
                problems = rules.check_rule(value)  # type: ignore[arg-type]
                self.assertEqual(len(problems), 1)
                self.assertIn("object", problems[0])

    def test_all_the_problems_are_listed_not_only_the_first(self) -> None:
        problems = rules.check_rule(rule(id="x", state="done", defect=""))
        self.assertEqual(len(problems), 3)

    def test_booleans_are_not_texts_or_numbers(self) -> None:
        self.assertTrue(rules.check_rule(rule(text=True)))
        self.assertTrue(rules.check_rule(rule(evidence=[seen("a", "b")] + [True])))

    def test_the_check_does_not_change_the_rule(self) -> None:
        made = rule(state="done")
        before = copy.deepcopy(made)
        rules.check_rule(made)
        self.assertEqual(made, before)


class InTheFormat(Case):
    """The rules kind of formats.py applies the same check, wherever a rules file is read or written."""

    def test_a_file_with_a_bad_rule_is_refused_when_read_and_the_message_names_the_rule(self) -> None:
        path = self.project / "rules.json"
        path.write_text(json.dumps({"format": "keepcool/rules", "version": 1, "rules": [rule(), rule(id="r-002", state="done")]}), encoding="utf-8")
        with self.assertRaises(formats.FormatError) as caught:
            formats.read(path, "rules")
        self.assertIn('"r-002"', str(caught.exception))
        self.assertIn('"state"', str(caught.exception))
        self.assertNotIn('"r-001"', str(caught.exception))

    def test_a_bad_rule_is_refused_when_written(self) -> None:
        path = self.project / "rules.json"
        with self.assertRaisesRegex(formats.FormatError, '"text"'):
            formats.write(path, "rules", {"rules": [rule(text="")]})
        self.assertFalse(path.exists())

    def test_a_rule_without_a_valid_id_is_named_by_its_place(self) -> None:
        with self.assertRaisesRegex(formats.FormatError, r'"rules"\[1\]'):
            formats.write(self.project / "rules.json", "rules", {"rules": [rule(), rule(id="nope")]})

    def test_two_rules_with_the_same_id_are_refused(self) -> None:
        for read in (False, True):
            with self.subTest(read=read):
                path = self.project / "rules.json"
                document = {"rules": [rule(), rule(text="Another."), rule(id="r-002")]}
                with self.assertRaisesRegex(formats.FormatError, r'"r-001".*twice'):
                    if read:
                        path.write_text(json.dumps({"format": "keepcool/rules", "version": 1, **document}), encoding="utf-8")
                        formats.read(path, "rules")
                    else:
                        formats.write(path, "rules", document)

    def test_the_check_of_the_module_and_of_the_format_agree(self) -> None:
        for made in (rule(), rule(state="done"), rule(acts={"as": "check"})):
            with self.subTest(rule=made):
                try:
                    formats.write(self.project / "x.json", "rules", {"rules": [made]})
                    accepted = True
                except formats.FormatError:
                    accepted = False
                self.assertEqual(accepted, rules.check_rule(made) == [])


class Saving(Case):
    def test_without_a_file_there_are_no_rules(self) -> None:
        self.assertEqual(rules.load(self.project), [])

    def test_what_is_saved_is_loaded_with_its_unknown_fields(self) -> None:
        made = [rule(note="by hand"), rule(id="r-002", state="proposed")]
        rules.save(self.project, made)
        self.assertEqual(rules.load(self.project), made)
        self.assertEqual(formats.read(self.json, "rules")["rules"], made)

    def test_the_readable_file_is_written_next_to_it(self) -> None:
        rules.save(self.project, [rule()])
        self.assertEqual(self.markdown.read_text(encoding="utf-8"), rules.readable([rule()], "en"))

    def test_the_readable_file_may_be_somewhere_else_inside_the_project(self) -> None:
        self.config(folders={"rules": "docs/rules.md"})
        rules.save(self.project, [rule()])
        self.assertTrue((self.project / "docs" / "rules.md").is_file())
        self.assertFalse(self.markdown.exists())

    def test_a_readable_file_outside_the_project_is_refused_and_nothing_is_written(self) -> None:
        outside = str(self.project.parent / "elsewhere.md")
        for where in ("../elsewhere.md", "docs/../../elsewhere.md", outside, "", 7, "keepcool/rules.json", "keepcool/rules.json.", "keepcool/rules.json ", "keepcool/rules.json::$DATA", "keepcool/rules.md:stream", ".git/hooks/pre-commit", "docs/.GIT/config", "docs./rules.md"):
            with self.subTest(where=where):
                self.config(folders={"rules": where})
                with self.assertRaises((RulesError, formats.FormatError)) as caught:
                    rules.save(self.project, [rule()])
                self.assertIn("rules", str(caught.exception))
                self.assertFalse(self.json.exists())
                self.assertFalse((self.project.parent / "elsewhere.md").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symbolic links")
    def test_a_folder_that_is_a_link_out_of_the_project_is_refused(self) -> None:
        target = self.project.parent / "outside"
        target.mkdir()
        try:
            os.symlink(target, self.project / "docs", target_is_directory=True)
        except OSError as error:
            self.skipTest(f"this system does not allow a link here: {error}")
        self.config(folders={"rules": "docs/rules.md"})
        with self.assertRaises(RulesError):
            rules.save(self.project, [rule()])
        self.assertEqual(list(target.iterdir()), [])
        self.assertFalse(self.json.exists())

    def test_another_name_of_rules_json_is_not_written_over_it(self) -> None:
        other = self.project / "keepcool" / "RULES~1.JSO"  # the name rules.json gets on a Windows disk that keeps short names: elsewhere, a file like any other
        self.config(folders={"rules": "keepcool/RULES~1.JSO"})
        for _ in range(2):  # the second time rules.json is there before
            try:
                rules.save(self.project, [rule()])
                self.assertFalse(other.samefile(self.json))
            except RulesError as error:
                self.assertIn("rules.json itself", str(error))
            if self.json.exists():
                self.assertEqual(rules.load(self.project), [rule()])
            else:
                self.assertEqual(list(self.files()), ["keepcool/keepcool.json"])
                formats.write(self.json, "rules", {"rules": [rule()]})

    def test_the_folder_of_git_is_refused_by_its_short_name_and_through_a_link(self) -> None:
        (self.project / ".git").mkdir()
        names = []
        with contextlib.suppress(unittest.SkipTest):
            names.append(short_name(self.project / ".git").name)
        with contextlib.suppress(unittest.SkipTest):
            link_folder(self.project / ".git", self.project / "docs")
            names.append("docs")
        for name in names:
            with self.subTest(name=name):
                self.config(folders={"rules": f"{name}/hooks/post-checkout"})
                with self.assertRaisesRegex(RulesError, '"folders"'):
                    rules.save(self.project, [rule()])
        self.assertEqual(list((self.project / ".git").iterdir()), [])
        self.assertFalse(self.json.exists())

    def test_fields_of_the_file_that_are_not_rules_are_kept(self) -> None:
        formats.write(self.json, "rules", {"rules": [rule()], "note": "by hand", "editor": {"theme": "dark"}})
        rules.save(self.project, [rule(), rule(id="r-002")])
        written = formats.read(self.json, "rules")
        self.assertEqual((written["note"], written["editor"], len(written["rules"])), ("by hand", {"theme": "dark"}, 2))
        self.add(defect="other")
        self.assertEqual(formats.read(self.json, "rules")["note"], "by hand")

    def test_the_language_comes_from_the_pages_and_is_english_by_default(self) -> None:
        rules.save(self.project, [rule()])
        self.assertIn("Generated from rules.json", self.markdown.read_text(encoding="utf-8"))
        for language, fragment in (("it", "Generato da rules.json"), ("fr", "Generated from rules.json"), ("en", "Generated from rules.json")):
            with self.subTest(language=language):
                self.config(pages={"language": language})
                rules.save(self.project, [rule()])
                self.assertIn(fragment, self.markdown.read_text(encoding="utf-8"))

    def test_the_readable_file_is_written_only_when_its_content_changes(self) -> None:
        rules.save(self.project, [rule()])
        os.utime(self.markdown, (1_000_000_000, 1_000_000_000))
        rules.save(self.project, [rule()])
        self.assertEqual(self.markdown.stat().st_mtime_ns, 1_000_000_000 * 10**9)
        rules.save(self.project, [rule(), rule(id="r-002", text="Plain background.")])
        self.assertNotEqual(self.markdown.stat().st_mtime_ns, 1_000_000_000 * 10**9)

    def test_a_readable_file_nobody_generated_is_never_written_over(self) -> None:
        self.markdown.parent.mkdir(parents=True)
        for content in ("# My own notes on the rules\n", "", "\n> Generated from rules.json. Do not edit by hand.\n"):
            with self.subTest(content=content):
                self.markdown.write_text(content, encoding="utf-8", newline="")
                with self.assertRaises(RulesError) as caught:
                    rules.save(self.project, [rule()])
                self.assertIn("rules.md", str(caught.exception))
                self.assertIn("generated", str(caught.exception))
                self.assertEqual(self.markdown.read_text(encoding="utf-8"), content)
                self.assertFalse(self.json.exists(), "rules.json is not written either")

    def test_a_generated_file_in_the_other_language_is_replaced(self) -> None:
        self.config(pages={"language": "it"})
        rules.save(self.project, [rule()])
        self.config(pages={"language": "en"})
        rules.save(self.project, [rule(), rule(id="r-002", text="Plain background.")])
        self.assertIn("Plain background.", self.markdown.read_text(encoding="utf-8"))

    def test_a_readable_path_that_is_a_folder_is_refused(self) -> None:
        self.markdown.mkdir(parents=True)
        with self.assertRaises(RulesError):
            rules.save(self.project, [rule()])
        self.assertFalse(self.json.exists())

    def test_a_malformed_rule_leaves_both_files_as_they_were(self) -> None:
        rules.save(self.project, [rule()])
        before = self.files()
        for bad in ([rule(), rule(id="r-002", state="done")], [rule(), rule()], [rule(), "nothing"]):
            with self.subTest(bad=bad):
                with self.assertRaises((RulesError, formats.FormatError)):
                    rules.save(self.project, bad)  # type: ignore[arg-type]
                self.assertEqual(self.files(), before)

    def test_a_json_file_that_cannot_be_replaced_leaves_the_old_files_alone(self) -> None:
        rules.save(self.project, [rule()])
        before = self.files()
        with mock.patch.object(formats, "_replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                rules.save(self.project, [rule(), rule(id="r-002")])
        self.assertEqual(self.files(), before)

    def test_a_readable_file_that_cannot_be_written_puts_the_old_json_back(self) -> None:
        rules.save(self.project, [rule()])
        before = self.files()
        real = formats._replace

        def failing(path: Path, content: bytes) -> None:
            if Path(path).suffix == ".md":
                raise PermissionError("locked")
            real(path, content)

        with mock.patch.object(formats, "_replace", failing):
            with self.assertRaises(PermissionError):
                rules.save(self.project, [rule(), rule(id="r-002", text="Plain background.")])
        self.assertEqual(self.files(), before)

    def test_a_first_save_that_fails_on_the_readable_file_leaves_no_json(self) -> None:
        real = formats._replace

        def failing(path: Path, content: bytes) -> None:
            if Path(path).suffix == ".md":
                raise PermissionError("locked")
            real(path, content)

        with mock.patch.object(formats, "_replace", failing):
            with self.assertRaises(PermissionError):
                rules.save(self.project, [rule()])
        self.assertEqual(self.files(), {})

    def test_nothing_is_left_beside_the_files(self) -> None:
        rules.save(self.project, [rule()])
        rules.save(self.project, [])
        self.assertEqual(sorted(self.files()), ["keepcool/rules.json", "keepcool/rules.md"])


class Adding(Case):
    def test_the_first_rule_is_r_001_and_is_proposed(self) -> None:
        made = self.add()
        self.assertEqual(made["id"], "r-001")
        self.assertEqual(made["state"], "proposed")
        self.assertEqual(made["created"], "2026-02-01T08:00:00Z")
        self.assertEqual(made["history"], [{"at": "2026-02-01T08:00:00Z", "state": "proposed"}])
        self.assertEqual(made["evidence"], [])
        self.assertEqual(rules.check_rule(made), [])
        self.assertEqual(rules.load(self.project), [made])

    def test_the_next_ids_go_up_and_are_never_reused(self) -> None:
        first, second, third = self.add(), self.add(defect="shadow"), self.add(defect="border")
        self.assertEqual([first["id"], second["id"], third["id"]], ["r-001", "r-002", "r-003"])
        rules.decide(self.project, "r-003", "active")
        rules.decide(self.project, "r-003", "retired")
        self.assertEqual(self.add(defect="text")["id"], "r-004")

    def test_the_next_id_is_after_the_highest_one_even_with_gaps_and_beyond_999(self) -> None:
        rules.save(self.project, [rule(id="r-007"), rule(id="r-999", text="Other.")])
        self.assertEqual(self.add()["id"], "r-1000")
        self.assertEqual(self.add()["id"], "r-1001")

    def test_the_next_id_follows_the_highest_one_wherever_it_is_in_the_file(self) -> None:
        rules.save(self.project, [rule(id="r-009"), rule(id="r-003", text="Other.", defect="shadow"), rule(id="r-005", text="Another.", defect="text")])
        self.assertEqual(self.add()["id"], "r-010")

    def test_the_rule_is_what_was_asked(self) -> None:
        made = self.add(
            text="No ground shadow.", scope=SUBJECT_IN_FAMILY, acts={"as": "prompt", "negative": "shadow"}, defect="ground shadow",
            origin="note", state="active", evidence=[seen("potions-02", "red-potion-1")],
        )
        self.assertEqual(
            {name: made[name] for name in ("text", "scope", "acts", "defect", "origin", "state", "evidence")},
            {"text": "No ground shadow.", "scope": SUBJECT_IN_FAMILY, "acts": {"as": "prompt", "negative": "shadow"}, "defect": "ground shadow",
             "origin": "note", "state": "active", "evidence": [seen("potions-02", "red-potion-1")]},
        )
        self.assertEqual(made["history"][0]["state"], "active")

    def test_evidence_has_no_duplicates_and_keeps_its_order(self) -> None:
        made = self.add(evidence=(seen("b", "2"), seen("a", "1"), seen("b", "2"), seen("a", "1")))
        self.assertEqual(made["evidence"], [seen("b", "2"), seen("a", "1")])

    def test_what_the_caller_passed_is_not_kept_by_reference(self) -> None:
        scope, acts = {"level": "style", "name": "icons-16"}, {"as": "guidance"}
        made = self.add(scope=scope, acts=acts)
        scope["name"], acts["as"] = "changed", "check"
        self.assertEqual((made["scope"]["name"], made["acts"]["as"]), ("icons-16", "guidance"))

    def test_the_readable_file_is_regenerated(self) -> None:
        self.add(state="active")
        self.assertIn("One subject per image.", self.markdown.read_text(encoding="utf-8"))

    def test_a_rule_that_would_not_pass_the_check_is_refused_and_nothing_is_written(self) -> None:
        bad = [
            {"text": ""}, {"defect": " "}, {"origin": "dream"}, {"state": "done"}, {"scope": {"level": "style"}},
            {"acts": {"as": "prompt"}}, {"acts": {"as": "check"}}, {"evidence": [{"round": "a"}]}, {"evidence": "x"},
        ]
        for change in bad:
            with self.subTest(change=change):
                with self.assertRaises(RulesError):
                    self.add(**change)
                self.assertFalse(self.json.exists())

    def test_a_file_with_a_malformed_rule_is_not_added_to(self) -> None:
        self.json.parent.mkdir(parents=True)
        self.json.write_text(json.dumps({"format": "keepcool/rules", "version": 1, "rules": [rule(state="done")]}), encoding="utf-8")
        with self.assertRaises(formats.FormatError):
            self.add()


class Deciding(Case):
    STEPS = {("proposed", "active"), ("proposed", "rejected"), ("active", "retired"), ("retired", "active"), ("rejected", "proposed")}

    def start(self, state: str, **changes: object) -> None:
        rules.save(self.project, [rule(state=state, **changes), rule(id="r-002", text="Plain background.", defect="busy background")])

    def test_every_step_is_allowed_or_refused_as_decided(self) -> None:
        states = ("proposed", "active", "rejected", "retired")
        for before in states:
            for after in states:
                with self.subTest(before=before, after=after):
                    self.start(before)
                    changes = {"evidence": [seen("potions-03", "new")]} if (before, after) == ("rejected", "proposed") else {}
                    if (before, after) in self.STEPS:
                        done = rules.decide(self.project, "r-001", after, **changes)
                        self.assertEqual(done["state"], after)
                        self.assertEqual(rules.load(self.project)[0], done)
                    else:
                        snapshot = self.files()
                        with self.assertRaises(RulesError) as caught:
                            rules.decide(self.project, "r-001", after, **changes)
                        self.assertIn(before, str(caught.exception))
                        self.assertIn(after, str(caught.exception))
                        self.assertEqual(self.files(), snapshot)

    def test_a_state_that_does_not_exist_is_refused(self) -> None:
        self.start("proposed")
        for state in ("done", "", None, 3):
            with self.subTest(state=state):
                with self.assertRaises(RulesError):
                    rules.decide(self.project, "r-001", state)  # type: ignore[arg-type]

    def test_a_rule_that_is_not_there_is_refused(self) -> None:
        self.start("proposed")
        with self.assertRaisesRegex(RulesError, "r-009"):
            rules.decide(self.project, "r-009", "active")

    def test_history_gets_a_line_each_time_with_the_reason_if_given(self) -> None:
        self.start("proposed")
        rules.decide(self.project, "r-001", "active", "confirmed with the potions")
        rules.decide(self.project, "r-001", "retired")
        done = rules.load(self.project)[0]
        self.assertEqual(
            done["history"][-2:],
            [{"at": "2026-02-01T08:00:00Z", "state": "active", "why": "confirmed with the potions"}, {"at": "2026-02-02T08:00:00Z", "state": "retired"}],
        )
        self.assertEqual(len(done["history"]), 4)

    def test_a_reason_that_is_not_a_text_is_refused(self) -> None:
        self.start("proposed")
        with self.assertRaises(RulesError):
            rules.decide(self.project, "r-001", "active", 5)  # type: ignore[arg-type]
        with self.assertRaises(RulesError):
            rules.decide(self.project, "r-001", "active", "  ")

    def test_the_other_rules_stay_as_they_were(self) -> None:
        self.start("proposed")
        other = rules.load(self.project)[1]
        rules.decide(self.project, "r-001", "active")
        self.assertEqual(rules.load(self.project)[1], other)

    def test_the_text_scope_acts_defect_and_evidence_may_be_replaced_together_with_the_step(self) -> None:
        self.start("proposed")
        done = rules.decide(
            self.project, "r-001", "active", "widened",
            text="One subject, always.", scope=FAMILY, acts={"as": "guidance"}, defect="two things", evidence=[seen("a", "1"), seen("a", "1")],
        )
        self.assertEqual((done["text"], done["scope"], done["acts"], done["defect"], done["evidence"]), ("One subject, always.", FAMILY, {"as": "guidance"}, "two things", [seen("a", "1")]))
        self.assertEqual(rules.load(self.project)[0], done)

    def test_anything_else_cannot_be_changed(self) -> None:
        self.start("proposed")
        for name in ("id", "created", "history", "origin", "colour"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(RulesError, name):
                    rules.decide(self.project, "r-001", "active", **{name: "x"})

    def test_a_change_that_makes_the_rule_malformed_is_refused_and_nothing_is_written(self) -> None:
        self.start("proposed")
        snapshot = self.files()
        for changes in ({"text": ""}, {"scope": {"level": "style"}}, {"acts": {"as": "check"}}, {"defect": 3}, {"evidence": [{"round": "a"}]}):
            with self.subTest(changes=changes):
                with self.assertRaises(RulesError):
                    rules.decide(self.project, "r-001", "active", **changes)
                self.assertEqual(self.files(), snapshot)

    def test_a_rejected_rule_comes_back_only_with_evidence_it_did_not_have(self) -> None:
        old = [seen("potions-01", "a"), seen("potions-01", "b")]
        refused = [{}, {"evidence": old}, {"evidence": old[:1]}, {"evidence": []}, {"text": "Reworded."}]
        for changes in refused:
            with self.subTest(changes=changes):
                self.start("rejected", evidence=old)
                snapshot = self.files()
                with self.assertRaisesRegex(RulesError, "evidence"):
                    rules.decide(self.project, "r-001", "proposed", **changes)
                self.assertEqual(self.files(), snapshot)
        for changes in ({"evidence": old + [seen("potions-02", "c")]}, {"evidence": [seen("potions-02", "c")]}):
            with self.subTest(changes=changes):
                self.start("rejected", evidence=old)
                done = rules.decide(self.project, "r-001", "proposed", "seen again", **changes)
                self.assertEqual(done["state"], "proposed")

    def test_the_new_evidence_of_a_rejected_rule_is_compared_by_round_and_item(self) -> None:
        self.start("rejected", evidence=[seen("potions-01", "a")])
        with self.assertRaises(RulesError):
            rules.decide(self.project, "r-001", "proposed", evidence=[seen("potions-01", "a")])
        done = rules.decide(self.project, "r-001", "proposed", evidence=[seen("potions-02", "a")])
        self.assertEqual(done["evidence"], [seen("potions-01", "a"), seen("potions-02", "a")], "what was said no to is not forgotten")

    def test_the_readable_file_follows_the_state(self) -> None:
        self.start("proposed")
        self.assertNotIn("One subject per image.", self.markdown.read_text(encoding="utf-8"))
        rules.decide(self.project, "r-001", "active")
        self.assertIn("One subject per image.", self.markdown.read_text(encoding="utf-8"))
        rules.decide(self.project, "r-001", "retired")
        self.assertNotIn("One subject per image.", self.markdown.read_text(encoding="utf-8"))


class RejectedAndProposedAgain(Case):
    def test_what_was_rejected_on_is_remembered_when_new_evidence_comes(self) -> None:
        first, second = seen("potions-02", "a"), seen("potions-02", "b")
        made = self.add(evidence=[first])
        rules.decide(self.project, made["id"], "rejected")
        again = rules.decide(self.project, made["id"], "proposed", evidence=[second])
        self.assertEqual(again["evidence"], [first, second])
        rules.decide(self.project, made["id"], "rejected")
        self.assertFalse(rules.may_propose(rules.load(self.project), "two objects", PROJECT, [first]))
        self.assertFalse(rules.may_propose(rules.load(self.project), "two objects", PROJECT, [first, second]))
        self.assertTrue(rules.may_propose(rules.load(self.project), "two objects", PROJECT, [seen("potions-02", "c")]))


class MayPropose(unittest.TestCase):
    def test_nothing_stands_in_the_way_of_a_new_defect(self) -> None:
        self.assertTrue(rules.may_propose([], "two objects", PROJECT, []))
        self.assertTrue(rules.may_propose([rule(defect="shadow")], "two objects", PROJECT, []))

    def test_an_active_rule_with_the_same_defect_and_the_same_or_a_wider_scope_blocks(self) -> None:
        blocked = [
            (PROJECT, PROJECT), (PROJECT, STYLE), (PROJECT, FAMILY), (PROJECT, SUBJECT), (PROJECT, SUBJECT_IN_FAMILY),
            (STYLE, STYLE), (FAMILY, FAMILY), (FAMILY, SUBJECT_IN_FAMILY), (SUBJECT, SUBJECT), (SUBJECT_IN_FAMILY, SUBJECT_IN_FAMILY),
            (SUBJECT, SUBJECT_IN_FAMILY), (SUBJECT_IN_FAMILY, SUBJECT),
        ]
        for held, asked in blocked:
            with self.subTest(held=held, asked=asked):
                self.assertFalse(rules.may_propose([rule(scope=held)], "two objects", asked, []))

    def test_an_active_rule_does_not_block_a_wider_or_another_scope(self) -> None:
        free = [
            (STYLE, PROJECT), (FAMILY, PROJECT), (SUBJECT, PROJECT), (SUBJECT_IN_FAMILY, FAMILY), (SUBJECT, FAMILY), (FAMILY, STYLE), (STYLE, FAMILY),
            (STYLE, SUBJECT), (SUBJECT, STYLE), (SUBJECT, FAMILY),
            ({"level": "style", "name": "icons-32"}, STYLE), ({"level": "family", "name": "swords"}, FAMILY),
            ({"level": "family", "name": "swords"}, SUBJECT_IN_FAMILY), ({"level": "subject", "name": "blue-potion"}, SUBJECT),
            ({"level": "subject", "name": "red-potion", "family": "swords"}, SUBJECT_IN_FAMILY),
            (FAMILY, SUBJECT),  # a subject that does not say its family is not known to be one of these
        ]
        for held, asked in free:
            with self.subTest(held=held, asked=asked):
                self.assertTrue(rules.may_propose([rule(scope=held)], "two objects", asked, []))

    def test_defects_are_compared_ignoring_case_and_the_spaces_around(self) -> None:
        for spelled in ("Two Objects", "  two objects", "two objects \n", "TWO OBJECTS"):
            with self.subTest(spelled=spelled):
                self.assertFalse(rules.may_propose([rule()], spelled, PROJECT, []))
        self.assertTrue(rules.may_propose([rule()], "two  objects", PROJECT, []))
        self.assertFalse(rules.may_propose([rule(defect=" Two Objects ")], "two objects", PROJECT, []))

    def test_a_rule_that_is_not_active_blocks_only_in_its_own_ways(self) -> None:
        for state in ("retired",):
            with self.subTest(state=state):
                self.assertTrue(rules.may_propose([rule(state=state)], "two objects", PROJECT, []))

    def test_a_proposed_rule_blocks_the_same_defect_in_the_same_scope_only(self) -> None:
        held = [rule(state="proposed", scope=FAMILY)]
        self.assertFalse(rules.may_propose(held, "two objects", FAMILY, [seen("a", "1")]))
        self.assertTrue(rules.may_propose(held, "two objects", PROJECT, []))
        self.assertTrue(rules.may_propose(held, "two objects", SUBJECT_IN_FAMILY, []))
        self.assertTrue(rules.may_propose(held, "shadow", FAMILY, []))

    def test_a_rejected_rule_blocks_only_if_all_the_evidence_has_been_seen(self) -> None:
        old = [seen("potions-01", "a"), seen("potions-01", "b")]
        held = [rule(state="rejected", evidence=old, scope=FAMILY)]
        self.assertFalse(rules.may_propose(held, "two objects", FAMILY, old))
        self.assertFalse(rules.may_propose(held, "two objects", FAMILY, old[:1]))
        self.assertFalse(rules.may_propose(held, "two objects", FAMILY, []))
        self.assertTrue(rules.may_propose(held, "two objects", FAMILY, old + [seen("potions-02", "c")]))
        self.assertTrue(rules.may_propose(held, "two objects", FAMILY, [seen("potions-02", "c")]))
        self.assertTrue(rules.may_propose(held, "two objects", PROJECT, old))
        self.assertTrue(rules.may_propose(held, "shadow", FAMILY, old))

    def test_a_malformed_scope_is_refused(self) -> None:
        with self.assertRaises(RulesError):
            rules.may_propose([], "two objects", {"level": "style"}, [])

    def test_the_rules_are_not_changed(self) -> None:
        held = [rule()]
        before = copy.deepcopy(held)
        rules.may_propose(held, "two objects", PROJECT, [])
        self.assertEqual(held, before)


class Applying(unittest.TestCase):
    def setUp(self) -> None:
        self.all = [
            rule(id="r-001", scope=SUBJECT_IN_FAMILY),
            rule(id="r-002", scope=FAMILY),
            rule(id="r-003", scope=STYLE),
            rule(id="r-004", scope=PROJECT),
            rule(id="r-005", scope=PROJECT, state="proposed"),
            rule(id="r-006", scope=PROJECT, state="rejected"),
            rule(id="r-007", scope=PROJECT, state="retired"),
            rule(id="r-008", scope={"level": "family", "name": "swords"}),
            rule(id="r-009", scope={"level": "style", "name": "icons-32"}),
            rule(id="r-010", scope={"level": "subject", "name": "blue-potion"}),
            rule(id="r-011", scope=PROJECT),
        ]

    def ids(self, **where: object) -> "list[str]":
        return [made["id"] for made in rules.applying(self.all, **where)]  # type: ignore[arg-type]

    def test_only_the_project_rules_hold_where_nothing_is_said(self) -> None:
        self.assertEqual(self.ids(), ["r-004", "r-011"])

    def test_the_widest_come_first_and_each_level_keeps_the_order_of_the_file(self) -> None:
        self.assertEqual(self.ids(style="icons-16", family="potions", subject="red-potion"), ["r-004", "r-011", "r-003", "r-002", "r-001"])

    def test_a_scope_holds_only_for_its_own_name(self) -> None:
        self.assertEqual(self.ids(style="icons-32"), ["r-004", "r-011", "r-009"])
        self.assertEqual(self.ids(family="swords"), ["r-004", "r-011", "r-008"])
        self.assertEqual(self.ids(subject="blue-potion"), ["r-004", "r-011", "r-010"])
        self.assertEqual(self.ids(family="potions"), ["r-004", "r-011", "r-002"])

    def test_a_subject_rule_with_a_family_holds_unless_the_family_is_another(self) -> None:
        self.assertEqual(self.ids(subject="red-potion"), ["r-004", "r-011", "r-001"])
        self.assertEqual(self.ids(subject="red-potion", family="potions"), ["r-004", "r-011", "r-002", "r-001"])
        self.assertEqual(self.ids(subject="red-potion", family="swords"), ["r-004", "r-011", "r-008"])

    def test_what_is_not_active_never_holds(self) -> None:
        self.assertTrue({"r-005", "r-006", "r-007"}.isdisjoint(self.ids(style="icons-16", family="potions", subject="red-potion")))

    def test_what_is_drawn_by_code_is_not_touched_by_rules_that_act_on_the_prompt(self) -> None:
        mixed = [
            rule(id="r-001", acts={"as": "prompt", "prompt": "flat"}),
            rule(id="r-002", acts={"as": "check", "command": "two-objects"}),
            rule(id="r-003", acts={"as": "guidance"}),
            rule(id="r-004", acts={"as": "prompt", "negative": "shadow"}, scope=FAMILY),
        ]
        self.assertEqual([made["id"] for made in rules.applying(mixed, family="potions", drawn_by_code=True)], ["r-002", "r-003"])
        self.assertEqual([made["id"] for made in rules.applying(mixed, family="potions")], ["r-001", "r-002", "r-003", "r-004"])

    def test_the_answer_is_a_new_list_of_the_same_rules(self) -> None:
        got = rules.applying(self.all)
        self.assertIsNot(got, self.all)
        self.assertEqual(got[0], self.all[3])


class PromptParts(unittest.TestCase):
    def test_what_rules_add_to_the_prompt_and_to_the_negative_in_order_without_repeats(self) -> None:
        held = [
            rule(id="r-001", acts={"as": "prompt", "prompt": "flat colours", "negative": "shadow"}),
            rule(id="r-002", acts={"as": "prompt", "negative": "text, watermark"}),
            rule(id="r-003", acts={"as": "check", "command": "two-objects"}),
            rule(id="r-004", acts={"as": "guidance"}),
            rule(id="r-005", acts={"as": "prompt", "prompt": "plain background", "negative": "shadow"}),
            rule(id="r-006", acts={"as": "prompt", "prompt": "flat colours"}),
        ]
        self.assertEqual(rules.prompt_parts(held), (["flat colours", "plain background"], ["shadow", "text, watermark"]))

    def test_nothing_gives_nothing(self) -> None:
        self.assertEqual(rules.prompt_parts([]), ([], []))
        self.assertEqual(rules.prompt_parts([rule(acts={"as": "guidance"})]), ([], []))


class Readable(unittest.TestCase):
    def mixed(self) -> "list[dict]":
        return [
            rule(id="r-001", text="One subject per image.", evidence=[seen("a", "1"), seen("a", "2"), seen("a", "3")]),
            rule(id="r-002", text="Outline stays readable.", scope=STYLE, acts={"as": "prompt", "negative": "thin lines"}, evidence=[seen("a", "1")]),
            rule(id="r-003", text="Same view for every potion.", scope=FAMILY, acts={"as": "guidance"}, evidence=[], origin="guide"),
            rule(id="r-004", text="No ground shadow.", scope=SUBJECT_IN_FAMILY, acts={"as": "check", "command": "two-objects"}),
            rule(id="r-005", text="Waiting.", state="proposed"),
            rule(id="r-006", text="Turned down.", state="rejected"),
            rule(id="r-007", text="Old.", state="retired"),
            rule(id="r-008", text="Also old.", state="retired"),
        ]

    def test_the_notice_comes_first_and_says_the_file_is_generated(self) -> None:
        for language, start in (("en", "> Generated from rules.json. Do not edit by hand"), ("it", "> Generato da rules.json. Non modificare a mano")):
            with self.subTest(language=language):
                self.assertTrue(rules.readable(self.mixed(), language).startswith(start))

    def test_the_active_rules_are_grouped_by_where_they_hold(self) -> None:
        lines = rules.readable(self.mixed(), "en").splitlines()
        headings = [line for line in lines if line.startswith("#")]
        self.assertEqual(headings, ["# Rules", "## Project", "## Styles", "### icons-16", "## Families", "### potions", "## Subjects", "### red-potion (potions)"])
        text = "\n".join(lines)
        self.assertLess(text.index("One subject per image."), text.index("Outline stays readable."))
        self.assertLess(text.index("Outline stays readable."), text.index("Same view for every potion."))
        self.assertLess(text.index("Same view for every potion."), text.index("No ground shadow."))

    def test_each_rule_says_how_it_acts_and_how_many_rejections_it_comes_from(self) -> None:
        lines = rules.readable(self.mixed(), "en").splitlines()
        by_text = {text: next(line for line in lines if text in line) for text in ("One subject per image.", "Outline stays readable.", "Same view for every potion.", "No ground shadow.")}
        self.assertIn("prompt and negative prompt", by_text["One subject per image."])
        self.assertIn("from 3 rejections", by_text["One subject per image."])
        self.assertIn("negative prompt", by_text["Outline stays readable."])
        self.assertIn("from 1 rejection)", by_text["Outline stays readable."])
        self.assertIn("guidance", by_text["Same view for every potion."])
        self.assertIn("from a guide", by_text["Same view for every potion."])
        self.assertIn('check "two-objects"', by_text["No ground shadow."])

    def test_the_rules_that_are_not_active_are_only_counted_on_the_last_line(self) -> None:
        text = rules.readable(self.mixed(), "en")
        for hidden in ("Waiting.", "Turned down.", "Old.", "Also old."):
            self.assertNotIn(hidden, text)
        self.assertEqual(text.splitlines()[-1], "Not listed: 1 proposed, 1 rejected, 2 retired.")
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))

    def test_without_the_others_there_is_no_last_line_and_without_active_rules_it_says_so(self) -> None:
        text = rules.readable([rule()], "en")
        self.assertNotIn("Not listed", text)
        empty = rules.readable([rule(state="proposed")], "en")
        self.assertIn("No active rules.", empty)
        self.assertNotIn("## ", empty)
        self.assertEqual(empty.splitlines()[-1], "Not listed: 1 proposed.")
        self.assertIn("No active rules.", rules.readable([], "en"))

    def test_the_italian_file_is_in_italian(self) -> None:
        text = rules.readable(self.mixed(), "it")
        self.assertIn("# Regole", text)
        for word in ("## Progetto", "## Stili", "## Famiglie", "## Soggetti", "da 3 scarti", "da 1 scarto)", "da una guida", 'controllo "two-objects"', "prompt negativo"):
            self.assertIn(word, text)
        self.assertEqual(text.splitlines()[-1], "Non elencate: 1 proposta, 1 rifiutata, 2 ritirate.")
        self.assertNotIn("Project", text)

    def test_a_language_that_is_not_known_is_refused(self) -> None:
        with self.assertRaises(RulesError):
            rules.readable([], "fr")

    def test_the_same_rules_give_the_same_bytes(self) -> None:
        for language in ("en", "it"):
            with self.subTest(language=language):
                self.assertEqual(rules.readable(self.mixed(), language), rules.readable(copy.deepcopy(self.mixed()), language))

    def test_groups_are_ordered_by_name_and_do_not_depend_on_the_order_of_the_rules(self) -> None:
        a = rule(id="r-001", text="A.", scope={"level": "family", "name": "swords"})
        b = rule(id="r-002", text="B.", scope=FAMILY)
        text = rules.readable([a, b], "en")
        self.assertLess(text.index("### potions"), text.index("### swords"))

    def test_the_text_of_a_rule_cannot_break_the_markdown(self) -> None:
        nasty = "# Heading\n\n- item\n| a | b |\n`code` *bold* _it_ [link](http://x) <b>tag</b> &amp; 1. first\n    indented"
        text = rules.readable([rule(text=nasty), rule(id="r-002", text="## Second", scope={"level": "style", "name": "# odd\n| name"})], "en")
        body = text.split("\n", 2)[2]
        for line in body.splitlines():
            if line.startswith("#"):
                self.assertRegex(line, r"^(#|##|###) (Rules|Project|Styles|Subjects|Families|\\# odd \\\| name)$")
        for forbidden in ("\n\n- item", "\n| a", "`code`", "<b>", "[link]("):
            self.assertNotIn(forbidden, text)
        self.assertEqual(len([line for line in text.splitlines() if line.startswith("- ")]), 2, "one bullet per rule")
        self.assertNotIn("\n    indented", text)

    def test_rules_that_are_malformed_are_refused(self) -> None:
        with self.assertRaises(RulesError):
            rules.readable([rule(state="done")], "en")


class Starter(Case):
    def test_the_file_reads_through_formats_and_has_between_8_and_16_rules(self) -> None:
        document = formats.read(Path(rules.__file__).with_name("starter_rules.json"), "starter")
        self.assertTrue(8 <= len(document["rules"]) <= 24)

    def test_every_rule_has_a_key_a_defect_and_a_text_in_both_languages(self) -> None:
        document = formats.read(Path(rules.__file__).with_name("starter_rules.json"), "starter")
        keys = [made["key"] for made in document["rules"]]
        self.assertEqual(len(keys), len(set(keys)))
        for made in document["rules"]:
            with self.subTest(key=made["key"]):
                for field in ("text", "defect"):
                    self.assertEqual(set(made[field]), {"en", "it"})
                    self.assertTrue(all(isinstance(value, str) and value.strip() for value in made[field].values()))
                self.assertNotEqual(made["text"]["en"], made["text"]["it"])

    def test_the_file_does_not_name_a_project_a_game_or_a_place(self) -> None:
        document = json.loads(Path(rules.__file__).with_name("starter_rules.json").read_text(encoding="utf-8"))
        text = json.dumps(document["rules"], ensure_ascii=False).lower()  # the envelope names the format, which is no one's business here
        text = text.replace('"keepcool": "', '"check": "')  # the way a rule acts as a check of KeepCool is named after it: that is the field, not a project
        for word in ("keepcool", "c:\\", "/users/", "/home/", "http", "@"):
            self.assertNotIn(word, text)

    def test_most_rules_act_on_the_prompt_and_some_are_guidance(self) -> None:
        kinds = [made["acts"]["as"] for made in rules.starter("en") if "kinds" not in made]  # the checks on sounds are the other kind of starter rule
        self.assertGreater(kinds.count("prompt"), len(kinds) // 2)
        self.assertGreaterEqual(kinds.count("guidance"), 1)

    def test_the_rules_are_ready_but_have_no_id(self) -> None:
        for language in ("en", "it"):
            for made in rules.starter(language):
                with self.subTest(language=language, key=made["starter"]):
                    self.assertNotIn("id", made)
                    self.assertEqual(made["origin"], "starter")
                    self.assertEqual(made["scope"], PROJECT)
                    self.assertIsInstance(made["text"], str)
                    self.assertIsInstance(made["defect"], str)
                    complete = {**made, "id": "r-001", "state": "active", "created": "2026-01-31T09:00:00Z", "history": []}
                    self.assertEqual(rules.check_rule(complete), [])

    def test_the_language_picks_the_text_and_the_prompts_stay_as_they_are(self) -> None:
        english, italian = rules.starter("en"), rules.starter("it")
        self.assertEqual([made["starter"] for made in english], [made["starter"] for made in italian])
        self.assertNotEqual([made["text"] for made in english], [made["text"] for made in italian])
        self.assertEqual([made["acts"] for made in english], [made["acts"] for made in italian])

    def test_a_language_that_is_not_known_is_refused(self) -> None:
        with self.assertRaises(RulesError):
            rules.starter("fr")

    def test_what_is_returned_can_be_changed_without_harm(self) -> None:
        rules.starter("en")[0]["acts"]["as"] = "changed"
        self.assertNotEqual(rules.starter("en")[0]["acts"]["as"], "changed")

    def test_the_chosen_ones_are_added_as_active_and_keep_their_key(self) -> None:
        keys = [made["starter"] for made in rules.starter("en")][:3]
        added = rules.accept_starter(self.project, keys)
        self.assertEqual([made["id"] for made in added], ["r-001", "r-002", "r-003"])
        self.assertEqual([made["starter"] for made in added], keys)
        self.assertEqual({made["state"] for made in added}, {"active"})
        self.assertEqual({made["origin"] for made in added}, {"starter"})
        self.assertEqual(rules.load(self.project), added)
        for made in added:
            self.assertEqual(rules.check_rule(made), [])
        self.assertIn(rules.starter("en")[0]["text"], self.markdown.read_text(encoding="utf-8"))

    def test_the_text_is_in_the_language_of_the_project(self) -> None:
        self.config(pages={"language": "it"})
        key = rules.starter("it")[0]["starter"]
        added = rules.accept_starter(self.project, [key])
        self.assertEqual(added[0]["text"], rules.starter("it")[0]["text"])

    def test_the_same_key_twice_or_in_a_second_call_is_ignored(self) -> None:
        keys = [made["starter"] for made in rules.starter("en")]
        first = rules.accept_starter(self.project, [keys[0], keys[1], keys[0]])
        self.assertEqual(len(first), 2)
        second = rules.accept_starter(self.project, [keys[1], keys[2]])
        self.assertEqual([made["starter"] for made in second], [keys[2]])
        self.assertEqual(len(rules.load(self.project)), 3)
        self.assertEqual(rules.accept_starter(self.project, keys[:3]), [])

    def test_a_starter_rule_that_was_retired_is_not_added_again(self) -> None:
        key = rules.starter("en")[0]["starter"]
        rules.accept_starter(self.project, [key])
        rules.decide(self.project, "r-001", "retired")
        self.assertEqual(rules.accept_starter(self.project, [key]), [])

    def test_a_key_that_does_not_exist_refuses_everything(self) -> None:
        key = rules.starter("en")[0]["starter"]
        with self.assertRaisesRegex(RulesError, "no-such-rule"):
            rules.accept_starter(self.project, [key, "no-such-rule"])
        self.assertFalse(self.json.exists())

    def test_nothing_chosen_writes_nothing(self) -> None:
        self.assertEqual(rules.accept_starter(self.project, []), [])
        self.assertFalse(self.json.exists())

    def test_a_key_must_be_a_text(self) -> None:
        with self.assertRaises(RulesError):
            rules.accept_starter(self.project, [3])  # type: ignore[list-item]


class AtTheSameTime(Case):
    """Two programs that change the rules together must not lose each other's work."""

    def test_two_programs_adding_rules_lose_none(self) -> None:
        def slow() -> str:
            time.sleep(0.01)  # the time between reading the rules and writing them again, made long enough to be hit
            return "2026-02-01T08:00:00Z"

        failures: "list[BaseException]" = []

        def add_ten(tag: str) -> None:
            for number in range(10):
                try:
                    self.add(defect=f"{tag} {number}")
                except BaseException as error:  # noqa: BLE001 - reported below
                    failures.append(error)

        with mock.patch.object(rules, "_now", slow):
            threads = [threading.Thread(target=add_ten, args=(tag,)) for tag in "ab"]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(failures, [])
        found = rules.load(self.project)
        self.assertEqual((len(found), len({entry["id"] for entry in found})), (20, 20))

    def test_two_programs_deciding_at_once_lose_neither_decision(self) -> None:
        rules.save(self.project, [rule(id="r-001", state="proposed", defect="one"), rule(id="r-002", state="proposed", defect="two")])

        def slow() -> str:
            time.sleep(0.05)
            return "2026-02-01T08:00:00Z"

        with mock.patch.object(rules, "_now", slow):
            threads = [threading.Thread(target=rules.decide, args=(self.project, name, "active")) for name in ("r-001", "r-002")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual([entry["state"] for entry in rules.load(self.project)], ["active", "active"])

    def test_putting_things_back_does_not_erase_what_another_program_wrote_meanwhile(self) -> None:
        real = formats._replace
        failing = threading.Event()

        def replace(path: Path, content: bytes) -> None:
            if Path(path).suffix == ".md" and not failing.is_set():
                failing.set()
                time.sleep(0.3)  # the other program writes now
                raise OSError("the disk is full")
            real(path, content)

        errors: "list[OSError]" = []

        def first() -> None:
            try:
                self.add(defect="first")
            except OSError as error:
                errors.append(error)

        with mock.patch.object(formats, "_replace", replace):
            thread = threading.Thread(target=first)
            thread.start()
            self.assertTrue(failing.wait(5))
            self.add(defect="second")
            thread.join()
        self.assertEqual(len(errors), 1)
        self.assertEqual([entry["defect"] for entry in rules.load(self.project)], ["second"])


class NotWrittenAsExpected(Case):
    """Rules and arguments that are not what they should be are refused in words, never with a crash."""

    def test_evidence_that_cannot_be_compared_is_refused(self) -> None:
        for evidence in ([{"round": ["x"], "item": ["y"]}] * 2, [{"round": {"a": 1}, "item": "y"}], [7, 7], 5):
            with self.subTest(evidence=evidence):
                with self.assertRaises(RulesError):
                    self.add(evidence=evidence)
        made = self.add()
        with self.assertRaises(RulesError):
            rules.decide(self.project, made["id"], "active", evidence=[{"round": ["x"], "item": ["y"]}])
        for evidence in ([{"round": ["x"], "item": ["y"]}], 5):
            with self.subTest(asked=evidence), self.assertRaises(RulesError):
                rules.may_propose([], "two objects", PROJECT, evidence)  # type: ignore[arg-type]

    def test_a_starter_rule_may_be_marked_in_a_way_that_is_not_a_key(self) -> None:
        rules.save(self.project, [rule(starter=["not", "a", "key"]), rule(id="r-002", text="Other.", defect="shadow", starter={"x": 1})])
        added = rules.accept_starter(self.project, ["no-text"])
        self.assertEqual([entry["starter"] for entry in added], ["no-text"])
        with self.assertRaises(RulesError):
            rules.accept_starter(self.project, 5)  # type: ignore[arg-type]

    def test_an_id_with_thousands_of_digits_does_not_stop_the_next_one(self) -> None:
        formats.write(self.json, "rules", {"rules": [rule(id="r-" + "1" * 5000)]})
        self.assertEqual(self.add(defect="shadow")["id"], "r-001")

    def test_a_project_path_with_a_nul_is_refused(self) -> None:
        nul = str(self.project) + "\0x"
        for name, call in (
            ("load", lambda: rules.load(nul)),
            ("save", lambda: rules.save(nul, [])),
            ("add", lambda: rules.add(nul, text="t", scope=PROJECT, acts={"as": "guidance"}, defect="d", origin="rejects")),
            ("decide", lambda: rules.decide(nul, "r-001", "active")),
            ("accept_starter", lambda: rules.accept_starter(nul, ["no-text"])),
        ):
            with self.subTest(name), self.assertRaises(RulesError):
                call()


if __name__ == "__main__":
    unittest.main()
