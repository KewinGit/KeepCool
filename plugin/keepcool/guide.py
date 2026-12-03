"""Takes the rules out of a style guide that a project already has, once.

Before KeepCool, the rules of a project are often a chapter of its style guide. Claude reads the guide and
writes what it understood in a document; the person sees the whole list and says one yes to it. Then the rules
go into rules.json, which is from that moment their only source, and the chapter of the guide becomes a line
that points to the readable file made from it. The rest of the guide stays as it is. The document is:

    {"guide": "docs/style.md", "section": "Rules",
     "rules": [{"text": "...", "scope": {"level": "project"}, "acts": {"as": "guidance"}, "defect": "..."}]}

"section" is the text of the heading of that chapter, which ends at the next heading that is not below it. A heading is
a line that starts with "#", or a text with a line of "=" or "-" under it.
Without it the guide is not touched. A copy of the guide as it was is kept in keepcool/guide-before-import.md.

show() says what an import would do, with the whole text that would leave the guide, so that nothing is lost
by mistake. bring() does it. After a crash, or if the guide was edited while the rules came in, bring() can be
repeated: what is already done is not done twice.
Old votes are not imported: the rules that came from them are in the guide.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from . import formats, inside, rules
from .rules import RulesError

LONGEST_GUIDE = 2_000_000

_BYTE_ORDER_MARK = "\N{ZERO WIDTH NO-BREAK SPACE}"
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_BREAK = re.compile(r"^ {0,3}([*_-])[ \t]*(?:\1[ \t]*){2,}$")
_LIST_OR_QUOTE = re.compile(r"^ {0,3}(?:>|(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|$))")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

_POINTER = {
    "en": "The rules are in [{name}]({link}), which is generated from them: they are not written here.",
    "it": "Le regole sono in [{name}]({link}), che nasce da loro: qui non si scrivono.",
}


def show(project: "str | Path", document: dict) -> dict:
    """What bring() would do. Nothing is written.

    The answer is {"rules": [{..., "already": id?, "same_defect": [ids]}], "leaves_the_guide": text or None,
    "pointer": text or None}: "already" names the rule an earlier import made from the same entry, and
    "same_defect" the rules that are about the same defect in the same place, which the person may want to look at.
    """
    project = Path(project).resolve()
    plan = _plan(project, document)
    return {
        "guide": document["guide"],
        "rules": plan["rules"],
        "leaves_the_guide": plan["section"],
        "pointer": plan["pointer"] if plan["section"] is not None else None,
        "readable": plan["readable"],
    }


def bring(project: "str | Path", document: dict) -> dict:
    """Makes the rules active and puts the pointer in the place of the chapter. Nothing is written if anything is refused.

    The copy of the guide comes first, then the rules, then the guide: whatever happens in between, no text is
    lost and repeating the import finishes it.
    """
    project = Path(project).resolve()
    plan = _plan(project, document)
    copy = inside.place(project, project / "keepcool" / "guide-before-import.md")
    if plan["section"] is not None:
        if copy.is_file() and copy.read_bytes() != plan["before"]:
            raise RulesError(f"{copy}: a guide was imported before, and this is its copy. Move it away if this is another guide.")
        if not copy.is_file():
            inside.write(project, copy, plan["before"])
    entries = [{name: rule[name] for name in ("text", "scope", "acts", "defect")} for rule in plan["rules"]]
    added, already = rules.add_all(project, entries, origin="guide", why=f"from the guide {document['guide']}, accepted", extra={"guide": document["guide"]})
    if plan["section"] is not None:
        if plan["path"].read_bytes() != plan["before"]:
            copy.unlink(missing_ok=True)  # nothing has left the guide, and doing it again makes a copy of the guide as it is now
            raise RulesError(f"{document['guide']}: somebody edited it while the rules came in. They are in, and the guide was left as it is: look at it, and import again to take the chapter out.")
        inside.write(project, plan["path"], plan["after"])
    answer: dict = {"added": [rule["id"] for rule in added], "already": [rule["id"] for rule in already], "readable": plan["readable"]}
    if plan["section"] is not None:
        answer["copy"] = copy.relative_to(project).as_posix()
    return answer


def _plan(project: Path, document: Any) -> dict:
    """Everything bring() needs, checked."""
    if not isinstance(document, dict) or not isinstance(document.get("rules"), list) or not all(isinstance(entry, dict) for entry in document["rules"]):
        raise RulesError('the document must be an object with "guide" and "rules", a list of objects.')
    if not document["rules"]:
        raise RulesError('"rules" is empty: there is nothing to import.')
    path = _guide(project, document.get("guide"))
    existing = rules.load(project)
    earlier = [rule for rule in existing if rule.get("origin") == "guide"]
    if any(rule.get("guide") != document["guide"] for rule in earlier):
        raise RulesError("this project has already imported a guide, and that is done once. Propose the new rules one by one.")
    listed: "list[dict]" = []
    problems: "list[str]" = []
    now = formats.timestamp()
    for position, entry in enumerate(document["rules"]):
        given = {name: entry.get(name) for name in ("text", "scope", "acts", "defect")}
        wrong = [f'"{name}" is not a field of a rule here' for name in entry if name not in given]
        wrong += rules.check_rule({"id": "r-001", "state": "active", "evidence": [], "origin": "guide", "created": now, "history": [{"at": now, "state": "active"}], **given})
        problems += [f"rule {position}: {problem}" for problem in wrong]
        if wrong:
            continue
        if any((one["text"], one["scope"]) == (given["text"], given["scope"]) for one in listed):
            problems.append(f"rule {position}: the same rule is in the list twice")
        twin = next((rule for rule in earlier if (rule["text"], rule["scope"]) == (given["text"], given["scope"])), None)
        same = [rule["id"] for rule in existing if rule is not twin and rule["state"] in ("active", "proposed") and rules._normal(rule["defect"]) == rules._normal(given["defect"]) and rules._same_scope(rule["scope"], given["scope"])]
        listed.append({**given, **({"already": twin["id"]} if twin else {}), **({"same_defect": same} if same else {})})
    if problems:
        raise RulesError("; ".join(problems) + ".")
    config = rules._config(project)
    readable = rules._readable_path(project, config)
    if path == readable:
        raise RulesError(f"{document['guide']}: this is the readable file that is made from the rules, not a guide.")
    plan: dict = {"rules": listed, "path": path, "section": None, "pointer": None, "readable": readable.relative_to(project).as_posix()}
    if document.get("section") is None:
        return plan
    if not isinstance(document["section"], str) or not document["section"].strip():
        raise RulesError('"section" must be the text of a heading of the guide.')
    plan["pointer"] = _POINTER[rules._language(config)].format(name=readable.name, link=_link(path, readable))
    plan["before"] = path.read_bytes()
    text = _decoded(path, plan["before"])
    start, end = _section(text, document["section"].strip(), path)
    if text[start:end].strip() != plan["pointer"]:
        newline = "\r\n" if "\r\n" in text else "\n"
        plan["section"] = text[start:end].strip("\r\n")
        plan["after"] = (text[:start] + newline + plan["pointer"] + newline + (newline + text[end:] if text[end:] else "")).encode("utf-8")
    return plan


def _guide(project: Path, name: Any) -> Path:
    if not isinstance(name, str) or not name.strip() or "\0" in name or ":" in name or name.startswith(("/", "\\")):
        raise RulesError('"guide" must be the relative path of a file of the project.')
    try:
        path = inside.place(project, project / name.replace("\\", "/")).resolve()
    except inside.Outside as error:
        raise RulesError(str(error)) from None
    if not path.is_file():
        raise RulesError(f"{name}: there is no such file in the project.")
    if path.suffix.lower() not in (".md", ".markdown"):
        raise RulesError(f"{name}: only a guide in Markdown can be imported.")
    if path.stat().st_size > LONGEST_GUIDE:
        raise RulesError(f"{name}: too long for a guide.")
    return path


def _decoded(path: Path, content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        raise RulesError(f"{path}: not a text in UTF-8, so it is not touched.") from None


def _section(text: str, title: str, path: Path) -> "tuple[int, int]":
    """Where the content of a chapter begins and ends. Headings inside code do not count."""
    headings = []  # level, text, where its line starts, where the next line starts
    fence, place = None, 0
    lines: "list[str]" = []  # of the paragraph under way, which is a heading if it ends with a line of = or -
    began, other = 0, False  # where that paragraph began; whether what is under way is a list or a quote, which is no such paragraph
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text):
        bare = line.rstrip("\r\n").lstrip(_BYTE_ORDER_MARK)
        mark = _FENCE.match(bare)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence) and not bare.strip().strip(fence[0]):
                fence = None
        elif mark:
            fence, lines, other = mark.group(1), [], False
        elif lines and (under := _UNDERLINE.match(bare)):
            headings.append((1 if under.group(1)[0] == "=" else 2, " ".join(lines), began, place + len(line)))
            lines = []
        else:
            found = _HEADING.match(bare)
            if found:
                headings.append((len(found.group(1)), (found.group(2) or "").strip(), place, place + len(line)))
            if found or not bare.strip() or _BREAK.match(bare):
                lines, other = [], False
            elif _LIST_OR_QUOTE.match(bare):
                lines, other = [], True
            elif not other and (lines or not bare.startswith(("    ", "\t"))):  # a line that starts further in is code, unless it goes on a paragraph
                began = began if lines else place
                lines.append(bare.strip())
        place += len(line)
    chosen = [position for position, heading in enumerate(headings) if heading[1] == title]
    if len(chosen) != 1:
        raise RulesError(f'{path}: the heading "{title}" is there {len(chosen)} times, and it must be there once. The headings are: {", ".join(heading[1] for heading in headings) or "none"}.')
    level, _, _, start = headings[chosen[0]]
    end = next((heading[2] for heading in headings[chosen[0] + 1 :] if heading[0] <= level), len(text))
    if not text[start:end].strip():
        raise RulesError(f'{path}: there is nothing under "{title}".')
    return start, end


def _link(guide: Path, readable: Path) -> str:
    link = Path(os.path.relpath(readable, guide.parent)).as_posix()
    return f"<{link}>" if re.search(r"[\s()]", link) else link


def main(arguments: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(prog="kc.py guide", description="Takes the rules out of a style guide, once.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, words in (("show", "say what an import would do"), ("import", "do it, after the person has said yes")):
        command = commands.add_parser(name, help=words)
        command.add_argument("--project", default=".", help="the folder of the project")
        command.add_argument("--document", required=True, help="the JSON file with the guide and its rules; - for the standard input")
    options = parser.parse_args(arguments)
    try:
        content = sys.stdin.buffer.read() if options.document == "-" else Path(options.document).read_bytes()
        try:
            document = json.loads(content.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            raise RulesError(f"{options.document}: not a JSON file.") from None
        answer = (show if options.command == "show" else bring)(options.project, document)
    except (OSError, formats.FormatError, RulesError) as error:
        print(f"keepcool: nothing was imported: {error}", file=sys.stderr)
        return 1
    print(json.dumps(answer, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
