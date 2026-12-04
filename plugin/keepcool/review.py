"""Opens the page of a round so that it outlives the session, and brings what was answered into the project.

A page is served by keepcool.pageserver. Here the server is started as a process of its own, which goes on
when the command that started it ends, and when the Claude session ends too: the person answers when
they like, within the three days the page lives. The answers are written by that server, in the round's
folder; what comes into the project (the votes of the round) is done later, by whoever collects them.

    python kc.py review open --round <round> --title <title> [--lead <text>]
    python kc.py review waiting      the pages that were answered and not collected yet
    python kc.py review collect      their answers become the votes of their rounds
    python kc.py review status       every page of the project, and whether an open one still answers

Every command takes --project (the folder of the project, by default the current one) and --home (the
.keepcool folder of the user, if not the usual one), and says in JSON what Claude has to read. Only the
pages of the project asked about are ever listed or touched. Nothing here opens a window or a browser.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import approvals, beforeafter, checks, formats, inside, locks, pages, pageserver, rounds, scenes, soundpage, trust, votes
from .votes import VotesError

#: How long open_page waits for the server to say where the page is, before it gives up and stops it.
START_WAIT_S = 20

#: How long a server has to answer, to be taken for alive.
ALIVE_WAIT_S = 3

#: The pages that have votes to collect: the kinds of round, and not, for example, the page of the commands.
ROUND_KINDS = formats.ROUND_KINDS

#: Windows process creation flags, written out so that they can be checked on any system.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000


class ReviewError(ValueError):
    """The page cannot be opened or the answers cannot be collected, for a reason that is told in the message."""


# Opening


def open_page(project: "str | Path", round_name: str, *, title: str, lead: "str | None" = None, home: "str | Path | None" = None, linger_s: float = 600) -> dict:
    """Opens the page of a round and returns {"url", "id", "page_file"}, and "set_aside" (where) if answers that no page of this home was waiting for were moved away.

    The server lives on its own, so the page stays open after this call and after the session. A page of
    this round that is open and answers is returned as it is. One that is marked open and whose server
    is gone (the machine was restarted) is closed as cancelled, and the new page starts from its draft.
    The page shows what the checks found, if they were run (they are not run here), and the pictures the
    round says were redone before it was shown. linger_s is how long the server stays after the page closes.
    Of two that open the same round at once, the second waits and is given the page of the first.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    if not round_name or rounds.slug(round_name) != round_name or not (project / "keepcool" / "rounds" / round_name / "round.json").is_file():
        raise ReviewError(f"there is no round {round_name!r} in {project.name}.")
    folder = inside.place(project, project / "keepcool" / "rounds" / round_name)
    home.mkdir(parents=True, exist_ok=True)
    with locks.alone(home / f"opening-{hashlib.sha256(os.path.normcase(folder).encode('utf-8', 'surrogatepass')).hexdigest()[:16]}"):
        return _open_alone(project, folder, title, lead, home, linger_s)


def _open_alone(project: Path, folder: Path, title: str, lead: "str | None", home: Path, linger_s: float) -> dict:
    """open_page() for who holds the lock of the round."""
    round_name, answers = folder.name, folder / "answers.json"
    if (project / "keepcool" / "votes" / f"{round_name}.json").exists():
        raise ReviewError(f"{round_name} has been voted already: its page is not opened again.")
    mine = _mine(project, home, answers)
    if answers.exists() and any(_to_collect(page) for _, page in mine):
        raise ReviewError(f"the answers are already there for {round_name}: collect them (python kc.py review collect).")
    gone = []
    for path, page in mine:
        if page["state"] == "open":
            if _alive(page):
                return {"url": page["url"], "id": page["id"], "page_file": str(path)}
            gone.append((path, page))
    document = rounds.read(folder)
    votes._refuse_names(document)  # what is answered must be such that it can be collected
    set_aside = None
    if os.path.lexists(answers):
        # They are of no page that is waiting: they came with the project, say. A page never writes over answers, so they are moved.
        # The pages are read again first: a person may have pressed Send while the servers were asked whether they answer.
        if any(_to_collect(page) for _, page in _mine(project, home, answers)):
            raise ReviewError(f"the answers are already there for {round_name}: collect them (python kc.py review collect).")
        set_aside = folder / f"answers-set-aside-{secrets.token_hex(4)}.json"
        formats._patiently(lambda: os.rename(answers, set_aside))
    try:
        # What the checks found (when they were run, they are not run here) and what was redone go into the page, so that it shows both.
        marks = checks.for_page(project, round_name)
        # The sounds are measured and given a copy at one loudness, once (soundpage.py): the page plays the copies, and says so, or says that it plays the originals.
        pages.build(project, folder, title=title, lead=lead, places=scenes.places(project, folder, trust.allowed(project, home)), checks=marks, redone=document.get("redone"), sounds=soundpage.prepare(project, folder, document, home), earlier=approvals.series_so_far(project, document))
        draft = _draft_of(home, [page["id"] for _, page in gone])
        command = _server_command(folder, title, document["kind"], project, answers, home, linger_s, draft)
        opened = _launch(command, home / "logs" / f"{round_name}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log")
    except Exception as error:
        if set_aside is not None:  # no page came of it, so the answers that were moved go back where they were, or the person is told where they are
            try:
                formats._patiently(lambda: os.rename(set_aside, answers))
            except OSError:
                raise ReviewError(f"the page of {round_name} could not be opened ({error}), and the answers that were there could not be put back: they are in {set_aside}.") from error
        raise
    if draft is not None:
        # The new page keeps the draft too, in case this server is also lost before the person changes anything.
        with contextlib.suppress(OSError, formats.FormatError):
            old = formats.read(draft, "draft")
            formats.write(home / "drafts" / f"{opened['id']}.json", "draft", {"page": opened["id"], "revision": 1, "saved": old["saved"], "draft": old["draft"]})
    for path, page in gone:
        with contextlib.suppress(OSError, formats.FormatError):
            now = formats.read(path, "page")
            if now["state"] == "open":  # one that was answered in the meantime says so, and stays so
                formats.write(path, "page", {**now, "state": "cancelled", "updated": formats.timestamp()})
    if set_aside is not None:
        opened["set_aside"] = str(set_aside)
    return opened


def _server_command(folder: Path, title: str, kind: str, project: Path, answers: Path, home: Path, linger_s: float, draft: "Path | None") -> "list[str]":
    command = [sys.executable, "-m", "keepcool.pageserver", "--page-dir", str(folder), "--title", title, "--kind", kind]
    command += ["--project", str(project), "--answers", str(answers), "--home", str(home), "--linger-s", str(linger_s)]
    if draft is not None:
        command += ["--draft-from", str(draft)]
    return command


def _draft_of(home: Path, identifiers: "list[str]") -> "Path | None":
    """The draft file of the newest of these pages that left a sound one."""
    for identifier in reversed(identifiers):
        path = home / "drafts" / f"{identifier}.json"
        with contextlib.suppress(OSError, formats.FormatError):
            formats.read(path, "draft")
            return path
    return None


def _attempts(windows: "bool | None" = None) -> "list[dict]":
    """How to start the server so that it outlives whoever starts it, most wanted first.

    On Windows: no window, a process group of its own, and out of the job of the caller if that is allowed
    (a job that ends kills what is in it). Never DETACHED_PROCESS: with it, no window is not guaranteed.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return [{"start_new_session": True}]
    wanted = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    return [{"creationflags": wanted | _CREATE_BREAKAWAY_FROM_JOB}, {"creationflags": wanted}]


def _start(command: "list[str]", log: Any, attempts: "list[dict]") -> "subprocess.Popen[bytes]":
    """The process, with nothing to read and its output in the log. The next way is tried if a way is refused."""
    for number, way in enumerate(attempts, 1):
        try:
            return subprocess.Popen(command, cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **way)
        except OSError:
            if number == len(attempts):
                raise
    raise AssertionError("no way to start a process")  # the list was empty


def _launch(command: "list[str]", log_path: Path) -> dict:
    """Starts the server and reads, from its log, the line that says where the page is."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "wb") as log:
        process = _start(command, log, _attempts())
    deadline = time.monotonic() + START_WAIT_S
    while True:
        over = process.poll() is not None
        text = log_path.read_bytes().decode("utf-8", errors="replace")
        if "\n" in text or over:
            break
        if time.monotonic() >= deadline:
            process.kill()
            process.wait(10)
            raise ReviewError(f"the page server did not say where the page is within {START_WAIT_S} seconds, and was stopped. What it wrote: {text.strip() or 'nothing'} (log: {log_path}).")
        time.sleep(0.05)
    try:
        opened = json.loads(text.split("\n", 1)[0])
        if not isinstance(opened, dict) or not all(isinstance(opened.get(name), str) for name in ("url", "id", "page_file")):
            raise ValueError
    except ValueError:
        if not over:
            process.kill()
            process.wait(10)
        raise ReviewError(f"the page server did not open the page. What it wrote: {text.strip() or 'nothing'} (log: {log_path}).") from None
    process.returncode = 0  # it is meant to go on after this command: Popen must not warn that it is still running
    return {"url": opened["url"], "id": opened["id"], "page_file": opened["page_file"]}


def _alive(document: dict) -> bool:
    """True if the server of this page answers, and is the server of this very page."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a page is on this machine, whatever the proxy says
    try:
        with opener.open(document["url"] + "api/state", timeout=ALIVE_WAIT_S) as answer:
            seen = json.loads(answer.read())
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return isinstance(seen, dict) and seen.get("page") == document["id"] and seen.get("state") == "open"


# What is on file


def _same(first: "str | Path", second: "str | Path") -> bool:
    """True if two paths name the same place, which on Windows does not depend on the case."""
    return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))


def _pages(project: Path, home: Path) -> "list[tuple[Path, dict]]":
    """The page files of this project, oldest first. A file that cannot be read is not a page of anybody."""
    found = []
    for path in sorted((home / "pages").glob("*.json")):
        try:
            document = formats.read(path, "page")
        except (OSError, formats.FormatError):
            continue
        if _same(document["project"], project):
            found.append((path, document))
    return found


def _mine(project: Path, home: Path, answers: Path) -> "list[tuple[Path, dict]]":
    """The pages of this project, in this home, whose answers are these."""
    return [(path, page) for path, page in _pages(project, home) if _same(page["answers"], answers)]


def _round_of(document: dict) -> str:
    """A page of a round has its answers in the folder of the round."""
    return Path(document["answers"]).parent.name


def _to_collect(document: dict) -> bool:
    """True if this page of a round was answered and not collected.

    It is, too, if the page file says "open", the answers are there, written by this very page, and its server is gone:
    the machine stopped after the answers were written and before the page file could say so.
    """
    if document["kind"] not in ROUND_KINDS:
        return False
    if document["state"] != "open":
        return document["state"] == "sent"
    try:
        answered = formats.read(document["answers"], "answers")["page"] == document["id"]
    except (OSError, formats.FormatError):
        return False
    return answered and not _alive(document)


def _answers_time(document: dict) -> "str | None":
    try:
        return formats.read(document["answers"], "answers")["sent"]
    except (OSError, formats.FormatError):
        return None


def waiting(project: "str | Path", home: "str | Path | None" = None) -> "list[dict]":
    """The pages of this project that were answered and whose answers have not been collected."""
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    return [
        {"page": document["id"], "title": document["title"], "kind": document["kind"], "round": _round_of(document), "sent": _answers_time(document), "answers": document["answers"]}
        for _, document in _pages(project, home)
        if _to_collect(document)
    ]


def status(project: "str | Path", home: "str | Path | None" = None) -> "list[dict]":
    """Every page of this project: its state and, for one that is open, whether its server answers."""
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    found = []
    for _, document in _pages(project, home):
        one = {"id": document["id"], "title": document["title"], "kind": document["kind"], "round": _round_of(document), "state": document["state"], "url": document["url"]}
        one.update((name, document[name]) for name in ("created", "expires") if name in document)
        if document["state"] == "open":
            one["alive"] = _alive(document)
        found.append(one)
    return found


# Collecting


def collect(project: "str | Path", home: "str | Path | None" = None) -> dict:
    """Writes the votes of every answered page of this project and marks the page collected.

    Returns {"collected": [...], "problems": [...]}. A page that fails is told in "problems" and left as it
    was, and the others go on. Two collectors at the same time do the work once: whoever comes second finds
    the page collected and says nothing about it.
    """
    project = Path(project).resolve()
    home = Path(home) if home is not None else trust.default_home()
    done: "dict[str, list]" = {"collected": [], "problems": []}
    for entry in waiting(project, home):
        path = home / "pages" / f"{entry['page']}.json"
        try:
            with locks.alone(path):
                document = formats.read(path, "page")
                if not _to_collect(document):
                    continue  # another collector has been here
                told = _collect_one(project, document)
                formats.write(path, "page", {**document, "state": "collected", "updated": formats.timestamp()})
            done["collected"].append(told)
        except (OSError, ValueError, TimeoutError) as error:  # FormatError, VotesError and RoundError are ValueErrors
            done["problems"].append({"page": entry["page"], "round": entry["round"], "problem": f"{entry['round']}: {error}"})
    return done


def _collect_one(project: Path, document: dict) -> dict:
    """The votes of one page, written now or found written from these very answers. What they say."""
    folder = project / "keepcool" / "rounds" / _round_of(document)
    received = formats.read(document["answers"], "answers")
    target = project / "keepcool" / "votes" / f"{_round_of(document)}.json"
    try:
        votes.write(project, folder, document["answers"])
    except FileExistsError:
        earlier = formats.read(target, "votes").get("sent")
        if earlier != received["sent"]:
            raise ReviewError(f"its votes are there already, from answers sent at {earlier}, and these were sent at {received['sent']}: nothing was changed.") from None
    voted = formats.read(target, "votes")
    told = _told(project, document, voted)
    if votes.compared(voted["items"]):  # pictures drawn again beside approved ones: the person was asked whether the new combination holds
        answer = received["answers"].get("change")
        again = [item for item in votes.compared(voted["items"]) if item.get("approved")]
        told["change"] = {"answer": answer, "recorded": len(beforeafter.record(project, voted, answer, received["sent"])) if answer else 0, "approved": len(again), "of": len(votes.compared(voted["items"]))}
        if not answer:  # the combination may have been decided in an earlier round that this one was made from
            told["change"]["decided"] = beforeafter.decided_for_items(project, voted.get("family"), voted["items"])
    return told


def _told(project: Path, document: dict, voted: dict) -> dict:
    """What Claude has to know of the votes: the counts, the note, where they are and what was asked to correct."""
    items = voted["items"]
    counts = {
        "liked": sum(item.get("choice") == "like" for item in items),
        "approved": sum(bool(item.get("approved")) for item in items),
        "rejected": sum(item.get("choice") == "reject" for item in items),
        "almost": sum(item.get("choice") == "almost" for item in items),
    }
    corrections = []
    for item in items:
        if item.get("choice") != "almost":
            continue
        one = {"id": item["id"], "subject": item.get("subject"), **({"type": "audio"} if item.get("type") == "audio" else {})}  # a sound has no marks: kc-sound makes it again from the note
        if item.get("almost", {}).get("text"):
            one["text"] = item["almost"]["text"]
        if item.get("marked"):
            one["marked"] = str(project / "keepcool" / item["marked"])
        corrections.append(one)
    return {
        "page": document["id"],
        "round": voted["round"],
        "kind": voted["kind"],
        "title": document["title"],
        "counts": counts,
        "note": voted.get("note"),
        "votes": str(project / "keepcool" / "votes" / f"{voted['round']}.json"),
        "corrections": corrections,
    }


# The command


def main(arguments: "list[str] | None" = None) -> int:
    """Opens the page of a round, or says what is waiting, collects it, or lists the pages."""
    parser = argparse.ArgumentParser(prog="python kc.py review", description="The page of a round, and its answers.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("open", "opens the page of a round as a server of its own and says where it is"),
        ("waiting", "lists the pages that were answered and not collected yet"),
        ("collect", "turns the answers that are waiting into the votes of their rounds"),
        ("status", "lists the pages of the project, and whether the open ones answer"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "open":
            one.add_argument("--round", required=True, help="the round, such as potions-02")
            one.add_argument("--title", required=True, help="the title of the page")
            one.add_argument("--lead", help="a line under the title that says what is asked")
            one.add_argument("--linger-s", type=pageserver._seconds, default=600, help="seconds the server stays after the page closes")
    options = parser.parse_args(arguments)
    home = Path(options.home) if options.home else None
    try:
        if options.action == "open":
            print(json.dumps(open_page(options.project, options.round, title=options.title, lead=options.lead, home=home, linger_s=options.linger_s)))
        elif options.action == "waiting":
            print(json.dumps(waiting(options.project, home)))
        elif options.action == "status":
            print(json.dumps(status(options.project, home)))
        else:
            done = collect(options.project, home)
            print(json.dumps(done))
            for problem in done["problems"]:
                print(f"keepcool: {problem['problem']} (page {problem['page']}, left as it was)", file=sys.stderr)
            return 1 if done["problems"] else 0
    except (OSError, ValueError) as error:  # FormatError, RoundError, VotesError and ReviewError are ValueErrors
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
