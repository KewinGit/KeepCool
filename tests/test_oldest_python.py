"""Every file must be readable by the oldest Python that KeepCool asks for (3.10), and the machines that run the tests have newer ones.

Two things are looked for: the grammar, through ast with that version, and what ast does not tell, the f-strings. From 3.12 an
f-string can use its own quotes again inside its braces, and a backslash there: an older Python stops at the import.
"""

import ast
import io
import sys
import token
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLDEST = (3, 10)
FILES = sorted([*ROOT.glob("plugin/**/*.py"), *ROOT.glob("tests/**/*.py")])


def newer_f_strings(source: str) -> "list[str]":
    """What an f-string does that only Python 3.12 reads, one line for each, with its place. Needs 3.12 to look."""
    found, open_quotes = [], []
    for each in tokenize.generate_tokens(io.StringIO(source).readline):
        place = f"line {each.start[0]}"
        if each.type == token.FSTRING_START:
            quotes = each.string.lstrip("rRbBfFuU")
            if any(quotes[0] == outer[0] and (len(outer) == 1 or len(quotes) == 3) for outer in open_quotes):
                found.append(f"{place}: an f-string inside another uses the same quotes")
            open_quotes.append(quotes)
        elif each.type == token.FSTRING_END:
            open_quotes.pop()
        elif open_quotes and each.type == token.STRING:
            quotes = each.string.lstrip("rRbBfFuU")
            if any(quotes[0] == outer[0] and (len(outer) == 1 or quotes[:3] == outer) for outer in open_quotes):
                found.append(f"{place}: a string inside the braces of an f-string uses its quotes")
            if "\\" in each.string:
                found.append(f"{place}: a backslash inside the braces of an f-string")
        elif open_quotes and each.type == token.COMMENT:
            found.append(f"{place}: a comment inside the braces of an f-string")
    return found


class OldestPython(unittest.TestCase):
    def test_every_file_keeps_to_the_grammar(self) -> None:
        self.assertTrue(FILES)
        for path in FILES:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                ast.parse(path.read_text(encoding="utf-8"), feature_version=OLDEST)

    @unittest.skipIf(sys.version_info < (3, 12), "only 3.12 and later tell the parts of an f-string apart")
    def test_every_f_string_can_be_read(self) -> None:
        for path in FILES:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                self.assertEqual(newer_f_strings(path.read_text(encoding="utf-8")), [])

    @unittest.skipIf(sys.version_info < (3, 12), "only 3.12 and later tell the parts of an f-string apart")
    def test_what_only_a_newer_python_reads_is_found(self) -> None:
        for source in ("f'{a['b']}'", 'f"{", ".join(a)}"', "f'a{', b' if c else ''}'", "f'{f'{a}'}'", 'f"{a!r:{"x"}}"', "f'{a(\"\\n\")}'"):
            with self.subTest(source=source):
                self.assertNotEqual(newer_f_strings(source), [])
        for source in ("f'{a[\"b\"]}'", 'f"{a}" "b"', "f'it is {a}\\n'", 'f"""{a["b"]}"""', "f'{a}' + 'b'"):
            with self.subTest(source=source):
                self.assertEqual(newer_f_strings(source), [])


if __name__ == "__main__":
    unittest.main()
