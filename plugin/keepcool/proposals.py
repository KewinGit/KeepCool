"""The page where a person decides about what Claude proposes: a rule, a direction of taste, or both.

Another module (learning) makes the proposals and applies the answers. A proposal is a file of the project,
keepcool/proposals/<id>.json, with the id "r-007" for a rule (which may come with directions of taste) and
"t-001" for taste alone:

    {"id": "r-007", "rule": "r-007", "guess": "...", "scopes": [...], "acts": [...], "state": "waiting",
     "evidence": [{"round": "potions-02", "item": "red-potion-1"}],
     "contradicts": [{"rule": "r-003", "text": "why they cannot both hold"}],
     "taste": [{"id": "g1", "file": "keepcool/styles/icons.json", "field": "prompt", "before": "...", "after": "..."}]}

The rule itself is in rules.json (state "proposed"), and scopes and acts list what the person may choose
among, the ones the rule has first. The page of a proposal is built in keepcool/proposals/<id>/, which does not go
into git, and served by a process of its own as the pages of the rounds are:

    python kc.py proposal open <id> [--title <title>] [--lead <text>]
    python kc.py proposal waiting      the proposals whose page was answered and not collected yet
    python kc.py proposal collect <id> checks the answers and hands them to learning.answer(), which applies them

Every command takes --project (the folder of the project, by default the current one) and --home (the
.keepcool folder of the user, if not the usual one), and says in JSON what Claude has to read. Nothing here opens a
window or a browser.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from . import formats, inside, learning, locks, pages, review, rounds, rules, trust
from .pageserver import PageServer, _seconds, run

#: The kind of the page file of a proposal.
KIND = "rule"

RULE_ASSETS = pages.ASSETS / "rule"

#: What a person may decide about the rule and about each direction of taste.
RULE_DECISIONS = ("accept", "change", "other", "none")
TASTE_DECISIONS = ("accept", "change", "none")

#: The longest text of a rule, of a defect, of a reason; and the longest text of a direction of taste, which is a part of a document.
MOST_TEXT = 2000
MOST_AFTER = 20000

#: A frame lasts at least a millisecond (a page that plays zero would never move on) and at most a minute.
LONGEST_FRAME_MS = 60000

PICTURES = frozenset({".png", ".gif", ".jpg", ".jpeg", ".webp"})
SOUNDS = frozenset({".wav", ".flac", ".ogg", ".opus", ".mp3"})

_ID = re.compile(r"[rt]-[0-9]{3,}\Z")  # \Z and not $: $ would let a trailing newline through


class ProposalError(ValueError):
    """The page cannot be opened or the answers cannot be collected, for a reason that is told in the message."""


# What is on file


def folder_of(project: "str | Path", proposal_id: str) -> Path:
    """The folder of the page of a proposal: next to its file, with the same name without the extension."""
    return Path(project).resolve() / "keepcool" / "proposals" / proposal_id


def read(project: "str | Path", proposal_id: str) -> dict:
    """The proposal, checked. ProposalError if there is none or it is not written as it should be."""
    if not isinstance(proposal_id, str) or not _ID.match(proposal_id):
        raise ProposalError(f"{proposal_id!r} is not the id of a proposal: it is like r-007 (a rule) or t-001 (taste only).")
    project = Path(project).resolve()
    path = folder_of(project, proposal_id).with_suffix(".json")
    try:
        document = formats.read(path, "proposal")
    except FileNotFoundError:
        raise ProposalError(f"there is no proposal {proposal_id} in {project.name}.") from None
    if document["id"] != proposal_id:
        raise ProposalError(f"{path.name}: it says it is the proposal {document['id']!r}.")
    return document


# What the page may send


def _is_text(value: Any, most: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= most


def answer_problem(proposal: dict, answers: Any) -> "str | None":
    """What is wrong with the answers of the page of this proposal, in words for the person; None if they are sound.

    Only what the page offers is taken: a decision it has, a scope and a way of acting it listed, evidence it
    showed, a direction of taste it had. What is not decided is absent. The rule may be left undecided if at least
    one direction of taste is decided, and the other way round; an answer that decides nothing is refused.
    """
    if not isinstance(answers, dict):
        return "The answers must be an object."
    extra = sorted(set(answers) - {"rule", "taste"})
    if extra:
        return f"The answers have nothing called {', '.join(map(repr, extra))}."
    taste = answers.get("taste", {})
    if "rule" in answers:
        problem = _rule_problem(proposal, answers["rule"]) if "rule" in proposal else "This page has no rule to decide."
        if problem:
            return problem
    problem = _taste_problem(proposal, taste)
    if problem:
        return problem
    if "rule" not in answers and not taste:
        return "Nothing is decided: decide at least one thing before sending."
    return None


def _rule_problem(proposal: dict, rule: Any) -> "str | None":
    if not isinstance(rule, dict):
        return "The answer about the rule must be an object."
    decision = rule.get("decision")
    if not isinstance(decision, str) or decision not in RULE_DECISIONS:
        return f"The decision about the rule must be one of: {', '.join(RULE_DECISIONS)}."
    wording = {"accept": {"scope", "acts"}, "change": {"text", "scope", "acts"}, "other": {"defect"}, "none": {"why"}}[decision]
    extra = sorted(set(rule) - wording - {"decision", "not_evidence"})
    if extra:
        return f"With {decision!r} the answer about the rule has no {', '.join(map(repr, extra))}."
    if decision == "change" and not _is_text(rule.get("text"), MOST_TEXT):
        return f"To change the rule, write its new text, at most {MOST_TEXT} characters."
    if decision == "other" and not _is_text(rule.get("defect"), MOST_TEXT):
        return f"To say that the defect is another one, say which, in at most {MOST_TEXT} characters."
    if "why" in rule and (not isinstance(rule["why"], str) or len(rule["why"]) > MOST_TEXT):
        return f"The reason must be a text of at most {MOST_TEXT} characters."
    for name, offered_in in (("scope", "scopes"), ("acts", "acts")):
        if name in rule and rule[name] not in proposal.get(offered_in, []):
            return f"This page did not offer that {name}."
    offered = {(entry["round"], entry["item"]) for entry in proposal.get("evidence", [])}
    marked = rule.get("not_evidence", [])
    if not isinstance(marked, list):
        return "The evidence that is not relevant must be a list."
    seen: "set[tuple]" = set()
    for entry in marked:
        if not isinstance(entry, dict) or set(entry) != {"round", "item"} or not all(isinstance(value, str) for value in entry.values()):
            return "Each piece of evidence that is not relevant is a round and an item."
        key = (entry["round"], entry["item"])
        if key not in offered:
            return f"This page did not show the evidence {key[0]}/{key[1]}."
        if key in seen:
            return f"The evidence {key[0]}/{key[1]} is there twice."
        seen.add(key)
    return None


def _taste_problem(proposal: dict, taste: Any) -> "str | None":
    if not isinstance(taste, dict):
        return "The answers about the directions of taste must be an object."
    offered = {entry["id"] for entry in proposal.get("taste", [])}
    for key, one in taste.items():
        if key not in offered:
            return f"This page has no direction of taste {key!r}."
        if not isinstance(one, dict) or not isinstance(one.get("decision"), str) or one["decision"] not in TASTE_DECISIONS:
            return f"The decision about the direction of taste {key!r} must be one of: {', '.join(TASTE_DECISIONS)}."
        extra = sorted(set(one) - {"decision", "after"})
        if extra:
            return f"The answer about {key!r} has nothing called {', '.join(map(repr, extra))}."
        if one["decision"] == "change" and not _is_text(one.get("after"), MOST_AFTER):
            return f"To change the direction of taste {key!r}, write the new text, at most {MOST_AFTER} characters."
        if one["decision"] != "change" and "after" in one:
            return f"Only a change has a new text: {key!r}."
    return None


class ProposalServer(PageServer):
    """The server of the page of a proposal. It takes only what the page offers."""

    def __init__(self, *, proposal: dict, proposal_id: str, project: "str | Path", **options: Any) -> None:
        self._proposal = proposal
        folder = folder_of(project, proposal_id)
        super().__init__(page_dir=folder, kind=KIND, project=project, answers=folder / "answers.json", **options)

    def problem_with(self, answers: dict) -> "str | None":
        return answer_problem(self._proposal, answers)


# Building the page


def _inside(root: Path, name: Any, suffixes: "frozenset[str]") -> "Path | None":
    """The file that a name written in a round or in the votes points at, if it is there. None if it is gone.

    A name that is not a plain path inside root, or of a kind that is not served, is a ValueError that says why:
    what is read from those files is never trusted to stay where it should.
    """
    if not isinstance(name, str) or not name or "\0" in name:
        raise ValueError(f"{formats._show(name)} is not the name of a file")
    try:
        base = root.resolve()
        path = (base / name).resolve()
        if not path.is_relative_to(base):
            raise ValueError(f"{name!r} leaves its folder")
        if path.suffix.lower() not in suffixes:
            raise ValueError(f"{name!r} is not a kind of file the page shows")
        return path if path.is_file() else None
    except (OSError, RuntimeError):
        return None


def _name_of(item: Any, default: str) -> str:
    if isinstance(item, dict):
        for field in ("title", "subject"):
            if isinstance(item.get(field), str) and item[field].strip():
                return item[field]
    return default


def _from_round(project: Path, target: Path, key: str, entry: dict, notes: "list[str]") -> "dict | None":
    """The item of a round that is still there: its name and its frames, with how long each lasts, or its file. None if it is not there."""
    name, item_id = entry["round"], entry["item"]
    where = f"evidence {name}/{item_id}"
    root = project / "keepcool" / "rounds"
    folder = root / name
    if rounds.slug(name) != name:
        notes.append(f"{where}: {name!r} is not the name of a round, so there is no picture")
        return None
    try:
        if not folder.resolve().is_relative_to(root.resolve()):
            raise ValueError("the round is not in the rounds folder")
        document = rounds.read(folder)
    except FileNotFoundError:
        return None  # a round that was cleaned away: the thumbnail of the votes, if there is one
    except (OSError, ValueError) as error:  # FormatError is a ValueError
        notes.append(f"{where}: the round cannot be read ({error}), so there is no picture")
        return None
    item = next((one for one in document["items"] if one.get("id") == item_id), None)
    if item is None:
        return None
    shown: dict = {"name": _name_of(item, item_id)}
    try:
        frames = item.get("frames")
        if isinstance(frames, list) and frames:
            sources = []
            for frame in frames:
                if not isinstance(frame, dict) or type(frame.get("ms")) is not int or not 1 <= frame["ms"] <= LONGEST_FRAME_MS:
                    raise ValueError("a frame needs a file and how long it lasts, in milliseconds")
                sources.append((_inside(folder, frame.get("file"), PICTURES), frame["ms"]))
            if all(source is not None for source, _ in sources):
                copied = []
                for position, (source, ms) in enumerate(sources):
                    assert source is not None  # all() said so
                    destination = f"evidence/{key}/{position:03d}{source.suffix.lower()}"
                    inside.copy(project, source, target / destination)
                    copied.append({"file": destination, "ms": ms})
                shown["frames"] = copied
                return shown
        source = _inside(folder, item.get("file"), PICTURES | SOUNDS) if item.get("file") is not None else None
        if source is not None:
            destination = f"evidence/{key}{source.suffix.lower()}"
            inside.copy(project, source, target / destination)
            shown.update(file=destination, type="audio" if source.suffix.lower() in SOUNDS else "image")
    except OSError as error:
        notes.append(f"{where}: its picture cannot be copied ({error})")
    except ValueError as error:
        notes.append(f"{where}: {error}, so there is no picture from the round")
    return shown


def _from_votes(project: Path, target: Path, key: str, entry: dict, notes: "list[str]") -> "dict | None":
    """The thumbnail that is kept next to the votes of the round, if there is one."""
    name, item_id = entry["round"], entry["item"]
    where = f"evidence {name}/{item_id}"
    if rounds.slug(name) != name:
        return None
    root = project / "keepcool" / "votes"
    try:
        voted = formats.read(root / f"{name}.json", "votes")
        found = next((one for one in voted["items"] if one.get("id") == item_id), None)
        if found is None:
            return None
        shown: dict = {"name": _name_of(found, item_id)}
        source = _inside(root, found.get("thumbnail"), frozenset({".png"})) if found.get("thumbnail") is not None else None
        if source is None:
            return shown
        inside.copy(project, source, target / f"evidence/{key}.png")
        shown.update(file=f"evidence/{key}.png", type="image")
        return shown
    except FileNotFoundError:
        return None
    except OSError as error:
        notes.append(f"{where}: its thumbnail cannot be copied ({error})")
    except ValueError as error:  # FormatError is a ValueError
        notes.append(f"{where}: {error}, so there is no thumbnail")
    return None


def _evidence(project: Path, target: Path, entries: "list[dict]", notes: "list[str]") -> "list[dict]":
    """Each piece of evidence with what can be shown of it: from its round if that is still there, else the thumbnail
    kept next to the votes, else only its name. Whatever is wrong in those files is left out and told in notes."""
    shutil.rmtree(target / "evidence", ignore_errors=True)  # the page of an earlier opening; a link is left where it is, and copying through it is refused
    shown = []
    for number, entry in enumerate(entries, 1):
        key = f"e{number}"
        from_round = _from_round(project, target, key, entry, notes)
        if from_round and ("file" in from_round or "frames" in from_round):
            found, kept = from_round, "round"
        else:
            from_votes = _from_votes(project, target, key, entry, notes)
            if from_votes and "file" in from_votes:
                found, kept = from_votes, "thumbnail"
            else:
                found, kept = {"name": (from_round or from_votes or {}).get("name") or entry["item"]}, "none"
        shown.append({"round": entry["round"], "item": entry["item"], **found, "kept": kept})
    return shown


def build(project: "str | Path", proposal_id: str, document: dict, *, title: str, lead: "str | None" = None, language: "str | None" = None) -> "tuple[Path, list[str]]":
    """Writes the page of a proposal in its folder, and returns the folder and what was left out and why."""
    project = Path(project).resolve()
    folder = inside.place(project, folder_of(project, proposal_id))
    wanted = pages.preferences(project)
    reasons = wanted.get("reasons", [])
    if not isinstance(reasons, list) or not all(isinstance(reason, str) and reason.strip() for reason in reasons):
        raise ProposalError('"reasons" under "pages" in keepcool.json must be a list of texts.')
    every_rule = rules.load(project)
    view: dict = {"title": title, "project": project.name, "language": language or wanted.get("language") or "en", "proposal": proposal_id, "guess": document["guess"], "reasons": reasons}
    if lead:
        view["lead"] = lead
    if "rule" in document:
        mine = next((rule for rule in every_rule if rule["id"] == document["rule"]), None)
        assert mine is not None  # open_page looked
        view["rule"] = {"id": mine["id"], "text": mine["text"]}
        view["scopes"], view["acts"] = document["scopes"], document["acts"]
    folder.mkdir(parents=True, exist_ok=True)
    notes: "list[str]" = []
    view["evidence"] = _evidence(project, folder, document.get("evidence", []), notes)
    others = {rule["id"]: rule["text"] for rule in every_rule}
    view["contradicts"] = [{"rule": one["rule"], "why": one["text"], **({"text": others[one["rule"]]} if one["rule"] in others else {})} for one in document.get("contradicts", [])]
    view["taste"] = [{name: one[name] for name in ("id", "file", "field", "before", "after")} for one in document.get("taste", [])]
    for asset in sorted((*pages.ASSETS.iterdir(), *RULE_ASSETS.iterdir())):  # the page of the proposal comes last, over index.html
        if asset.is_file():
            inside.copy(project, asset, folder / asset.name)
    formats.write(inside.place(project, folder / "data.json"), "ruleview", view)
    return folder, notes


# Opening


def open_page(project: "str | Path", proposal_id: str, *, title: "str | None" = None, lead: "str | None" = None, home: "str | Path | None" = None, linger_s: float = 600) -> dict:
    """Opens the page of a proposal and returns {"url", "id", "page_file"}, and "notes" if something was left out of it.

    The server lives on its own, so the page stays open after this call and after the session. A page of this
    proposal that is open and answers is returned as it is. One that is marked open and whose server is gone is
    closed as cancelled, and the new page starts from its draft.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    document = read(project, proposal_id)
    folder = folder_of(project, proposal_id)
    answers = folder / "answers.json"
    if document["state"] != "waiting":
        raise ProposalError(f"{proposal_id} is not waiting for an answer: it is {document['state']}.")
    if "rule" in document:
        mine = next((rule for rule in rules.load(project) if rule["id"] == document["rule"]), None)
        if mine is None:
            raise ProposalError(f"{proposal_id} is about the rule {document['rule']}, which is not in rules.json.")
        if mine["state"] != "proposed":
            raise ProposalError(f"{proposal_id} is about the rule {document['rule']}, which is {mine['state']}, not proposed: there is nothing to decide.")
        if (problem := learning.rule_problem(document, mine)) is not None:
            raise ProposalError(problem)
    if answers.exists():
        raise ProposalError(f"the answers are already there for {proposal_id}: collect them (python kc.py proposal collect {proposal_id}).")
    gone = []
    for path, page in review._pages(project, home):
        if page["kind"] == KIND and page["state"] == "open" and review._same(page["answers"], answers):
            if review._alive(page):
                return {"url": page["url"], "id": page["id"], "page_file": str(path)}
            gone.append((path, page))
    title = title or (f"Proposed rule {document['rule']}" if "rule" in document else f"Direction of taste {proposal_id}")
    _, notes = build(project, proposal_id, document, title=title, lead=lead)
    draft = review._draft_of(home, [page["id"] for _, page in gone])
    command = [sys.executable, "-m", "keepcool.proposals", "serve", proposal_id, "--title", title, "--project", str(project), "--home", str(home), "--linger-s", str(linger_s)]
    if draft is not None:
        command += ["--draft-from", str(draft)]
    opened = review._launch(command, home / "logs" / f"{proposal_id}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log")
    if draft is not None:
        # The new page keeps the draft too, in case this server is also lost before the person changes anything.
        with contextlib.suppress(OSError, formats.FormatError):
            old = formats.read(draft, "draft")
            formats.write(home / "drafts" / f"{opened['id']}.json", "draft", {"page": opened["id"], "revision": 1, "saved": old["saved"], "draft": old["draft"]})
    for path, page in gone:
        with contextlib.suppress(OSError, formats.FormatError):
            formats.write(path, "page", {**page, "state": "cancelled", "updated": formats.timestamp()})
    return {**opened, **({"notes": notes} if notes else {})}


def _serve(project: "str | Path", proposal_id: str, *, title: str, home: "Path | None", linger_s: float, draft_from: "str | None") -> int:
    """The process of the server of a page that is open: what open_page starts."""
    draft = None
    if draft_from:
        try:
            draft = formats.read(draft_from, "draft")["draft"]
        except (OSError, formats.FormatError) as error:
            print(f"keepcool: the draft to start from cannot be read: {error}", file=sys.stderr)
            return 1
    return run(ProposalServer(proposal=read(project, proposal_id), proposal_id=proposal_id, project=project, title=title, home=home, linger_s=linger_s, draft=draft))


# What is waiting, and collecting it


def waiting(project: "str | Path", home: "str | Path | None" = None) -> "list[dict]":
    """The proposals of this project whose page was answered and whose answers have not been collected."""
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    return [
        {"proposal": review._round_of(page), "title": page["title"], "sent": review._answers_time(page), "answers": page["answers"]}
        for _, page in review._pages(project, home)
        if page["state"] == "sent" and page["kind"] == KIND
    ]


def collect(project: "str | Path", proposal_id: str, home: "str | Path | None" = None) -> dict:
    """Checks the answers of a proposal, has learning apply them, marks the page collected, and says what was decided.

    Collecting a proposal whose page was collected already is refused, and so is one whose page is still open or was
    closed with no answer. Two collectors at the same time do the work once: the second finds the page collected.
    Answers that are not what the page offers are refused, and nothing is applied.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    document = read(project, proposal_id)
    answers_file = folder_of(project, proposal_id) / "answers.json"
    of_this = [(path, page) for path, page in review._pages(project, home) if page["kind"] == KIND and review._same(page["answers"], answers_file)]
    sent = [path for path, page in of_this if page["state"] == "sent"]
    if not sent:
        states = sorted({page["state"] for _, page in of_this})
        if "collected" in states:
            raise ProposalError(f"{proposal_id} was collected already: nothing was changed.")
        if "open" in states:
            raise ProposalError(f"the page of {proposal_id} is still open: nothing was sent yet.")
        raise ProposalError(f"no page of {proposal_id} was sent" + (f" (it ended as {', '.join(states)})." if states else "."))
    path = sent[-1]
    with locks.alone(path):
        page = formats.read(path, "page")
        if page["state"] != "sent":
            raise ProposalError(f"{proposal_id} was collected already: nothing was changed.")
        told = _collect_one(project, proposal_id, document, answers_file)
        formats.write(path, "page", {**page, "state": "collected", "updated": formats.timestamp()})
    return told


def _collect_one(project: Path, proposal_id: str, document: dict, answers_file: Path) -> dict:
    received = formats.read(answers_file, "answers")
    answers = received["answers"]
    problem = answer_problem(document, answers)
    if problem:
        raise ProposalError(f"the answers of {proposal_id} are not what its page offers, so nothing was applied: {problem}")
    told: dict = {"proposal": proposal_id, "sent": received["sent"], **_what_was_decided(document, answers)}
    if document["state"] != "waiting":  # the answers were applied, and what marks the page failed: nothing to apply twice
        return {**told, "applied": False, "note": f"{proposal_id} is {document['state']} already: its answers were applied before."}
    result = learning.answer(project, proposal_id, _with_evidence(answers))
    told["applied"] = True
    if isinstance(result, dict):
        with contextlib.suppress(TypeError, ValueError):
            json.dumps(result)
            told["result"] = result
    return told


def _with_evidence(answers: dict) -> dict:
    """The answers as learning takes them: a decided rule always says which evidence was not relevant, if none, an empty list."""
    if "rule" not in answers:
        return answers
    return {**answers, "rule": {**answers["rule"], "not_evidence": list(answers["rule"].get("not_evidence", []))}}


def _what_was_decided(document: dict, answers: dict) -> dict:
    """What Claude has to read: the decision about the rule, each direction of taste, and what was left undecided."""
    told: dict = {}
    if "rule" in answers:
        told["rule"] = {"id": document["rule"], **_with_evidence(answers)["rule"]}
    shown = {one["id"]: one for one in document.get("taste", [])}
    said = answers.get("taste", {})
    told["taste"] = [{"id": key, "file": shown[key]["file"], "field": shown[key]["field"], **one} for key, one in said.items()]
    told["not_decided"] = {"rule": "rule" in document and "rule" not in answers, "taste": [key for key in shown if key not in said]}
    return told


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """Opens the page of a proposal, says what is waiting, or collects the answers of a proposal."""
    parser = argparse.ArgumentParser(prog="python kc.py proposal", description="The page where a rule, or a direction of taste, is decided, and its answers.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("open", "opens the page of a proposal as a server of its own and says where it is"),
        ("waiting", "lists the proposals whose page was answered and not collected yet"),
        ("collect", "checks the answers of a proposal, applies them and says what was decided"),
        ("serve", argparse.SUPPRESS),  # what open starts: not for people
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action != "waiting":
            one.add_argument("id", help="the proposal, such as r-007 or t-001")
        if action in ("open", "serve"):
            one.add_argument("--title", required=action == "serve", help="the title of the page")
            one.add_argument("--linger-s", type=_seconds, default=600, help="seconds the server stays after the page closes")
        if action == "open":
            one.add_argument("--lead", help="a line under the title that says what is asked")
        if action == "serve":
            one.add_argument("--draft-from", help="a draft file of an earlier page of this proposal: its draft is where this page starts")
    options = parser.parse_args(arguments)
    home = Path(options.home) if options.home else None
    try:
        if options.action == "serve":
            return _serve(options.project, options.id, title=options.title, home=home, linger_s=options.linger_s, draft_from=options.draft_from)
        if options.action == "open":
            print(json.dumps(open_page(options.project, options.id, title=options.title, lead=options.lead, home=home, linger_s=options.linger_s)))
        elif options.action == "waiting":
            print(json.dumps(waiting(options.project, home)))
        else:
            print(json.dumps(collect(options.project, options.id, home)))
    except (OSError, ValueError) as error:  # FormatError, RulesError, ReviewError and ProposalError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
