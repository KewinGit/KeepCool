"""Drawing with ComfyUI: the plan that a person says yes to, the run that draws exactly that, and the redoing of what did not pass.

Three commands, all printing JSON (progress goes to stderr, one line for each picture):

- plan: says what a recipe would draw now and writes it as keepcool/generated/<plan id>/plan.json. Nothing is asked of a server.
  The plan has the subjects that have no approved picture yet (or those named, or all of them), what changed since the last round
  of the family, how many pictures that is ("images"), how many at most with the redoing ("at_most": the first drawing and two
  passes of redoing for each subject, so three times the pictures), how long it takes (from the seconds that each picture took in
  the earlier rounds of the same workflow and size, which the origins keep; unknown if there are none), the models that are not on
  this machine, and the rules that add words. It also has a fingerprint of everything the drawing depends on: the recipe, the
  styles, the workflow, the rules, the models and the jobs as they come out of them.
- run: draws the plan, after a yes. The yes is the number of pictures that the person was shown, and it is refused if it is not
  the number in the plan, or if what would be drawn now is not what the plan says any more (the fingerprints differ): a yes covers
  exactly what was shown. Then the server is started if it is not running (and it is said if this run started it), the models
  are asked of the server, the card is waited for when the limits of the machine say so, and the jobs go one at a time: the next
  is sent when the one before it is done, so that there is never more than one of ours waiting, and never more than two even
  when an earlier run left one behind. Each job carries the name of the plan (and the label), because a round gets its number
  only at the end. Each picture is fetched into the folder of the plan, and the state is written after each (state.json), so
  that a run that was stopped goes on from there: what was made is not made again, and a job that is still in the queue of the
  server is waited for, not sent a second time. At the end the folder has a sources.json with the origin of every picture (what
  recipes.origin_of says, with the plan, the version of ComfyUI and the seconds the picture took), and rounds.create makes the
  round from it, of the kind of the plan and the family of the recipe.
- redo: draws again only some items of a round that nobody has seen, each with something changed (words added to the prompt or to
  the negative prompt, or a new seed), with the recipe, the workflow and the rest as they were, and makes the round that takes its
  place (rounds.create with replaces and redone). The other items come over as they are, with the same files and the same origins.
  What was done is in the origin of each redone item. The pictures of all the passes of a plan together never go over the "at_most"
  of the plan, and a subject is redone twice at most, as rounds.py insists.

A job that fails is told with its reason and the others go on; the round has the pictures that were made, and the result says
what failed. A job that ran out of video memory gets the memory freed once and is tried again, then told. A job that the server lost
(it was restarted, or the queue cleared) is sent again once. A server that stops answering ends the run, with the state kept.
One yes to N pictures never sends more than N jobs, but for the sending again of a job that the server itself says ended badly, was removed
or was interrupted (or lost, once). An item whose job may have ended well keeps the number of its job in the state for good: a picture that
cannot be fetched (it is tried three times), or a job that nobody can follow (the history cannot be read, and the job is not in the queue), is
told as not had, and every later run of the plan looks for that job first, and takes the picture if it is there; it is never drawn again for
the same yes. A run that has nothing left to send and made nothing says so in plain words.
Ctrl-C and SIGTERM cancel the jobs of ours that are waiting or running and keep what is there, and the result says how to go on.

Two runs of the same plan cannot go at once: the run puts its process in the state while it draws (the process number and the
moment the system says it began, as server.py does for the server), and a second one finds it there and is refused at once.
The claim is made with the lock of the state held, and only for that moment, because a lock held for the whole run would keep
anything else out of the file for just as long. A run that was killed leaves a claim of a process that is gone, which counts for nothing.

Pixel art: if the settings of a job (pixel.settings_for: its style, family, subject and recipe) turn the chain on, the pictures of a pass
are made small once, after the last of them is drawn (so the graphics card is free, and a server that is to be stopped is stopped first) and
before the round is made. The drawn picture stays in the folder of the pass and is the "large" of the item; the small one is written in
pass-N/small and is its "file". What was applied is in origin["pixel"]. A picture that the chain refuses, a chain that fails, a project command
that nobody approved, an environment that is not set up: the round is made all the same, with the picture as it was drawn, and the result's
"pixel" ({"made", "refused": [{"item", "why"}], "warnings"}) says what happened. The plan has a fingerprint of these settings ("pixel"), and notes
it if the environment is not there. A plan made before this existed has none, and holds as long as the chain is off.

The server is stopped at the end only if this run started it, its queue is empty, and keep_server is not true. The default is to
keep it when the round will probably be drawn again: always after a run, and after a redo while a redone subject has a pass left.
The skill stops it with "comfy stop" when the round is done.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import secrets
import signal
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import comfy, formats, inside, locks, models, pixel, recipes, remote, rounds, rules, server, trust, votes

#: The folder of the plans, in the keepcool folder of the project. It is kept out of git (see setup.py).
FOLDER = "generated"

#: What a plan allows with the redoing: the first drawing, and two more passes for each subject.
PASSES_ALLOWED = 1 + rounds.MOST_PASSES

#: How many of our jobs may wait in the queue of the server, and how often a full queue is looked at again.
MOST_WAITING = 2
ROOM_POLL_S = 2.0

#: A job that cannot be followed (the server answered badly) is looked at again this often, this many times, before it is taken out of the queue and called failed.
LOOK_AGAIN_S = 2.0
MOST_LOOKS = 3
#: How many runs in a row may find the same job neither in the queue (which could be read) nor in a readable history before its picture is told as lost (it is looked for again at every later run all the same).
MOST_UNSURE_RUNS = 3

#: How many of the latest seconds-per-picture of the earlier rounds the estimate is made from.
SAMPLES = 30

_LONGEST_LABEL = 200


class GenerateError(ValueError):
    """What was asked cannot be done as asked. The message says why, and what to do."""


class _Stopped(Exception):
    """The run cannot go on and keeps what it has: the server is gone, or the card stays busy. The message says why."""


def _say(text: str) -> None:
    print(f"keepcool: {text}", file=sys.stderr, flush=True)


def _project(project: "str | Path") -> Path:
    try:
        path = Path(project).resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise GenerateError(f"{project}: there is no such folder.")


def _plan_folder(root: Path, plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not formats.PLAN_ID.match(plan_id):
        raise GenerateError(f"{formats._show(plan_id)} is not the id of a plan: it looks like plan-20261231093000-0a1b, and the command that makes a plan says it.")
    return inside.place(root, root / "keepcool" / FOLDER / plan_id)  # no link on the way: a plan folder that leads elsewhere is not written through


def _put(root: Path, path: Path, kind: str, document: Any) -> None:
    """A file of the run (the state, the sources), written only if no link is on the way to it."""
    formats.write(inside.place(root, path), kind, document)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _copy(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _text(value: Any, what: str) -> "str | None":
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > _LONGEST_LABEL or "\0" in value:
        raise GenerateError(f"the {what} is a few words, up to {_LONGEST_LABEL} characters, found {formats._show(value)}.")
    return value.strip()


# What is true of a plan


def _essence(job: dict) -> dict:
    """A job without what depends on the rounds there are now (what changed, since which round), which is not what is drawn."""
    return {name: value for name, value in job.items() if name not in ("changes", "since")}


def _pixel_of(root: Path, job: dict, memo: "dict | None" = None) -> dict:
    """The pixel art settings that apply to a job if they turn the chain on, else {}: what is not on is not part of what is drawn.

    Settings that cannot be read count as off here (the recipe was read already, so this is rare): a picture is never lost for them.
    """
    key = (job["style"], job["family"], job["subject"], job["recipe"]["name"])
    if memo is not None and key in memo:
        return memo[key]
    try:
        settings, _ = pixel.settings_for(root, *key)
    except (pixel.PixelError, formats.FormatError, OSError):
        settings = {}
    settings = settings if pixel.is_on(settings, job["family"]) else {}
    if memo is not None:
        memo[key] = settings
    return settings


def _parts(root: Path, jobs: "list[dict]") -> "dict[str, str]":
    """The fingerprints of what a drawing depends on, each apart, so that a plan that is not true can say what changed."""
    memo: dict = {}
    styles = {name: recipes.sha256_of(root / "keepcool" / "styles" / f"{name}.json") for name in sorted({job["style"] for job in jobs if job["style"]})}
    return {
        "recipe": _digest(sorted({job["recipe"]["sha256"] for job in jobs})),
        "style": _digest(styles),
        "workflow": _digest(sorted({job["workflow"]["sha256"] for job in jobs})),
        "rules": _digest([[job["item"], job["rules"]] for job in jobs]),
        "models": _digest(sorted({name for job in jobs for name in job["models"]})),
        "jobs": _digest([_essence(job) for job in jobs]),
        "pixel": _digest([[job["item"], _pixel_of(root, job, memo)] for job in jobs]),
    }


_PARTS_SAY = {
    "recipe": "the recipe",
    "style": "a style",
    "workflow": "the workflow",
    "rules": "the rules that add words",
    "models": "the models it needs",
    "jobs": "the pictures themselves (words, parameters, seeds)",
    "pixel": "the pixel art settings",
}


def _fresh(root: Path, recipe: str, subjects: "list[str]") -> "list[dict]":
    """The jobs of the subjects as the recipe would make them now, whether or not they have an approved picture."""
    return recipes.describe(root, recipe, subjects, only_missing=False)["jobs"]


def _estimate(root: Path, jobs: "list[dict]", at_most: int) -> dict:
    """How long the drawing takes, from the seconds that the pictures of the same workflow and size took before.

    Each kind of job (workflow and size) is estimated by the median of what the pictures like it took in the rounds of the family,
    the latest SAMPLES of them. If there is no such picture for some kind, the time is unknown, and it is said so.
    """
    seen: "dict[tuple, list[float]]" = {}
    folder = root / "keepcool" / "rounds"
    entries = []
    try:
        for entry in folder.iterdir():
            if (entry / "round.json").is_file():
                entries.append(entry)
    except OSError:
        entries = []
    documents = []
    for entry in entries:
        try:
            documents.append(rounds.read(entry))
        except (formats.FormatError, OSError):
            continue
    documents.sort(key=lambda document: document["number"])
    family = jobs[0]["family"]
    for document in documents:
        if document["family"] != family:
            continue
        for item in document["items"]:
            origin = item.get("origin")
            if not isinstance(origin, dict) or not isinstance(origin.get("workflow"), dict) or not isinstance(origin.get("parameters"), dict):
                continue
            took = origin.get("seconds")
            if type(took) in (int, float) and took > 0:
                seen.setdefault(_kind_of_job(origin), []).append(float(took))
    total, used = 0.0, {}
    for job in jobs:
        found = seen.get(_kind_of_job(job), [])[-SAMPLES:]
        if not found:
            return {"seconds_per_image": None, "samples": 0, "total_s": None, "at_most_s": None}
        total += statistics.median(found)
        used[_kind_of_job(job)] = len(found)
    each = total / len(jobs)
    return {"seconds_per_image": round(each, 2), "samples": sum(used.values()), "total_s": round(total, 2), "at_most_s": round(each * at_most, 2)}


def _kind_of_job(job: dict) -> tuple:
    """What a picture takes its time from: the workflow, and the size."""
    parameters = job["parameters"]
    size = [parameters.get(name) if type(parameters.get(name)) in (int, float) else None for name in ("width", "height")]  # an old round may say anything
    return (job["workflow"].get("sha256"), *size)


def _models_info(root: Path, jobs: "list[dict]", home: "str | Path | None", models_folder: "str | Path | None") -> dict:
    """The models the jobs need, and which of them this machine does not have: {"needed", "missing", "unlisted", "notes"}.

    "unlisted" are models that the workflow loads and keepcool.json does not list, so nothing is known of them here. If the models
    of this machine cannot be looked at (no models folder is known, say), that is a note and "missing" is empty: it is not known.
    """
    needed = list(dict.fromkeys(name for job in jobs for name in job["models"]))
    info: dict = {"needed": needed, "missing": [], "unlisted": [], "notes": []}
    if not needed:
        return info
    if models_folder is None and remote.in_use(home):
        info["notes"].append("The models are on the other machine, and were not looked at for this plan: python kc.py remote models list says which are there.")
        return info
    try:
        report = models.report(root, home=home, models_folder=models_folder)
    except (models.ModelsError, formats.FormatError, OSError) as error:
        info["notes"].append(f"The models of this machine could not be looked at, so which are missing is not known: {error}")
        return info
    by_file = {entry["file"]: entry for entry in report["models"] if entry.get("file")}
    for name in needed:
        entry = by_file.get(name)
        if entry is None:
            info["unlisted"].append(name)
        elif entry["state"] != "there":
            info["missing"].append({"file": name, "state": entry["state"], "bytes": entry.get("bytes"), "to_download": entry.get("to_download"), "can_download": entry.get("can_download")})
    info["notes"] += report.get("notes", [])
    return info


def _rules_adding_words(jobs: "list[dict]") -> "list[dict]":
    """The rules that put words in the prompts, once each: what they add, and for which subjects."""
    found: "dict[str, dict]" = {}
    for job in jobs:
        for rule in job["rules"]:
            entry = found.setdefault(rule["id"], {"id": rule["id"], "scope": rule["scope"], **{name: rule[name] for name in ("prompt", "negative") if name in rule}, "subjects": []})
            if job["subject"] not in entry["subjects"]:
                entry["subjects"].append(job["subject"])
    return list(found.values())


def plan(
    project: "str | Path",
    recipe: str,
    *,
    subjects: "list[str] | None" = None,
    include_approved: bool = False,
    kind: str = "choose",
    label: "str | None" = None,
    home: "str | Path | None" = None,
    models_folder: "str | Path | None" = None,
) -> dict:
    """Plans the drawing of a recipe, writes the plan, and returns it (with "path", and the jobs short: the file has them whole).

    The subjects are those named, or else all of the recipe; the ones that have an approved picture are left out unless
    include_approved. kind is the kind of the round that comes of it. Nothing is asked of a server. A recipe that is not sound is
    a RecipeError that says everything wrong; nothing to draw is a GenerateError.
    """
    root = _project(project)
    if kind not in formats.ROUND_KINDS:
        raise GenerateError(f'"{kind}" is not a kind of round. The kinds are: {", ".join(formats.ROUND_KINDS)}.')
    label = _text(label, "label")
    found = recipes.describe(root, recipe, subjects, only_missing=not include_approved)
    jobs = found["jobs"]
    if not jobs:
        raise GenerateError("there is nothing to draw: every subject asked for has an approved picture already. Name a subject with --subject, or ask for --all, to draw it again.")
    names = list(dict.fromkeys(job["subject"] for job in jobs))
    images = len(jobs)
    at_most = images * PASSES_ALLOWED
    parts = _parts(root, jobs)
    info = _models_info(root, jobs, home, models_folder)
    document: dict = {
        "id": "",
        "created": formats.timestamp(),
        "recipe": recipe,
        "family": found["family"],
        "kind": kind,
        "subjects": names,
        "images": images,
        "at_most": at_most,
        "digest": _digest(parts),
        "digests": parts,
        "jobs": jobs,
        "estimate": _estimate(root, jobs, at_most),
        "models": info,
        "rules": _rules_adding_words(jobs),
        "changes": found["changes"],
        "missing": found["missing"],
        "notes": [*found["notes"], *_pixel_notes(root, jobs, home)],
    }
    if label:
        document["label"] = label
    folder = _make_folder(root, document)
    formats.create(folder / "plan.json", "plan", document)
    return {**{name: value for name, value in document.items() if name != "jobs"}, "jobs": [{"item": job["item"], "subject": job["subject"], "seed": job["seed"]} for job in jobs], "path": str(folder / "plan.json")}


def _pixel_notes(root: Path, jobs: "list[dict]", home: "str | Path | None") -> "list[str]":
    """What a person should know before saying yes: the chain is on for this recipe, and cannot run on this machine yet."""
    memo: dict = {}
    if any(_pixel_of(root, job, memo) for job in jobs) and pixel.in_use(home) is None:
        return [_NO_PIXEL_ENVIRONMENT + " Until then each picture goes into the round as it is drawn, and python kc.py pixel again makes them small afterwards."]
    return []


#: The words for a recipe that has the pixel art chain on, on a machine that has no environment for it.
_NO_PIXEL_ENVIRONMENT = "pixel art is on for this recipe and its environment is not set up: run python kc.py pixel setup (it says what it would install and how much, and installs nothing without a yes)."


def _make_folder(root: Path, document: dict) -> Path:
    """The folder of a new plan, which gives the plan its id: the time, and four digits so that two plans of one second differ."""
    parent = inside.place(root, root / "keepcool" / FOLDER)
    parent.mkdir(parents=True, exist_ok=True)
    while True:
        identifier = f"plan-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"
        try:
            (parent / identifier).mkdir()
        except FileExistsError:
            continue
        document["id"] = identifier
        return parent / identifier


def read_plan(project: "str | Path", plan_id: str) -> dict:
    """A plan that was made, checked."""
    folder = _plan_folder(_project(project), plan_id)
    try:
        return formats.read(folder / "plan.json", "plan")
    except FileNotFoundError:
        raise GenerateError(f"there is no plan {plan_id} in this project. Make one with the plan command.") from None


def _check_true(root: Path, document: dict) -> "list[dict]":
    """The jobs as they would be made now, if they are what the plan says; otherwise a GenerateError that says what changed."""
    try:
        jobs = _fresh(root, document["recipe"], document["subjects"])
        parts = _parts(root, jobs)
    except (recipes.RecipeError, formats.FormatError, rules.RulesError, OSError) as error:
        raise GenerateError(f"the plan {document['id']} is not what would be drawn now: {error} Make a new plan and show it again.") from None
    legacy = "pixel" not in document["digests"]  # a plan made before the chain was part of drawing: its jobs had none
    chain_now = legacy and parts.pop("pixel") != _digest([[job["item"], {}] for job in jobs])
    changed = [name for name in parts if parts[name] != document["digests"].get(name)] + (["pixel"] if chain_now else [])
    if changed or _digest(parts) != document["digest"] or [job["item"] for job in jobs] != [job["item"] for job in document["jobs"]]:
        what = ", ".join(_PARTS_SAY.get(name, name) for name in changed) or "the pictures themselves"
        raise GenerateError(f"the plan {document['id']} is not what would be drawn now: {what} changed since it was made. A yes covers exactly what was shown, so make a new plan and show it again.")
    return jobs


# The state of a run


def _client_name(plan_id: str) -> str:
    """The name that the jobs of a plan carry as clients of the server: the same in every run of it, so that a run that goes on knows its own jobs."""
    return "g" + hashlib.sha256(plan_id.encode("utf-8")).hexdigest()[:12]


def _alive(runner: dict) -> bool:
    """Whether the process in a claim is still the one that made it: same number, and it began at the same moment."""
    began = server.process_began(runner["pid"])
    return began is not None and (not runner["began"] or began == runner["began"])


@contextlib.contextmanager
def _claimed(root: Path, state_path: Path, plan_id: str) -> Iterator[dict]:
    """The state of the run with this process put in it as the one that draws; gives it up at the end.

    The check and the claim are made with the lock of the file held, and only that: the lock is not held while drawing, which
    takes as long as the plan does. A claim of a process that is gone is no claim. GenerateError if another run holds it.
    """
    token = secrets.token_hex(8)
    inside.place(root, state_path)
    try:
        with locks.alone(state_path):
            try:
                state = formats.read(state_path, "run")
            except FileNotFoundError:
                state = {"plan": plan_id, "client": _client_name(plan_id), "passes": []}
            if state.get("client") != _client_name(plan_id):
                raise GenerateError(f"the state of the plan {plan_id} (its state.json) names a client that is not the plan's: its jobs are not believed. Nothing was sent to the server. Delete the file to start the plan over, or make a new plan.")
            runner = state.get("runner")
            if runner is not None and _alive(runner):
                raise GenerateError(f"another run of the plan {plan_id} is drawing now (process {runner['pid']}). Wait for it, or stop it, and run this again: it goes on from where that one is.")
            state["runner"] = {"pid": os.getpid(), "began": server.process_began(os.getpid()) or "", "token": token}
            _put(root, state_path, "run", state)
    except locks.Busy as error:
        raise GenerateError(str(error)) from None
    try:
        yield state
    finally:
        with contextlib.suppress(OSError, formats.FormatError):
            with locks.alone(state_path):
                latest = formats.read(state_path, "run")
                if (latest.get("runner") or {}).get("token") == token:
                    del latest["runner"]
                    _put(root, state_path, "run", latest)


@contextlib.contextmanager
def _terminating() -> Iterator[None]:
    """SIGTERM ends a run the way Ctrl-C does, so that both cancel what is waiting and keep what is there."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def ended(number: int, frame: Any) -> None:
        raise KeyboardInterrupt

    try:
        before = signal.signal(signal.SIGTERM, ended)
    except (ValueError, OSError):
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _committed(one: dict) -> int:
    """How many pictures a pass takes from the yes: all of its items, or, if it was given up, those that were settled."""
    if one["state"] == "abandoned":
        return sum(1 for each in one["items"] if each["state"] in ("done", "failed"))
    return len(one["items"])


# Drawing


class _Painter:
    """One pass of a run, being drawn: the jobs one at a time, the state kept after each, the pictures fetched into the folder of the pass."""

    def __init__(self, root: Path, folder: Path, state: dict, state_path: Path, one: dict, client: comfy.Comfy, round_name: str, home: "str | Path | None", say: "Callable[[str], None]", pause_s: float) -> None:
        self.root, self.folder, self.state, self.state_path, self.one = root, folder, state, state_path, one
        self.client, self.round_name, self.home, self.say, self.pause_s = client, round_name, home, say, pause_s
        self.jobs = {job["item"]: job for job in one["jobs"]}
        self.workflows: "dict[str, dict]" = {}
        self.version: "str | None" = None
        self.ended: "str | None" = None  # how the history says that a job ended badly, after ended_badly

    def save(self) -> None:
        _put(self.root, self.state_path, "run", self.state)

    def workflow_of(self, job: dict) -> dict:
        name = job["workflow"]["name"]
        if name not in self.workflows:
            workflow, found = recipes.load_workflow(self.root, name)
            if found["sha256"] != job["workflow"]["sha256"]:
                raise GenerateError(f'the workflow "{name}" is not the one that this pass was made with: it changed.')
            self.workflows[name] = workflow
        return self.workflows[name]

    def draw(self) -> None:
        """Draws what is waiting, and what is in the queue of the server from before. Raises KeyboardInterrupt, _Stopped."""
        try:
            self.version = self.client.version().version
        except comfy.ComfyError:
            self.version = None
        items = self.one["items"]
        todo = [each for each in items if each["state"] in ("waiting", "queued") or (each["state"] == "failed" and self.one.get("retry"))]
        for place, each in enumerate(todo):
            if each["state"] == "failed":  # an item that kept the number of its job is not drawn again: its job is looked for first
                each.update(state="queued" if each.get("job") else "waiting")
                if each["state"] == "waiting":
                    each["attempts"] = 0
                for name in ("reason", "freed", "lost"):
                    each.pop(name, None)
            self.make(each)
            if self.pause_s > 0 and place < len(todo) - 1:
                self.say(f"waiting {self.pause_s:g} seconds before the next picture")
                time.sleep(self.pause_s)

    def make(self, each: dict) -> None:
        job = self.jobs[each["item"]]
        resumed = each["state"] == "queued"
        looks = 0
        while True:
            try:
                if each["state"] != "queued":
                    self.room()
                    self.card()
                    resumed = self.send(job, each)
                self.client.wait(each["job"])
                self.collect(each, None if resumed else round(time.time() - each["submitted"], 2))
                return
            except comfy.Failed as failure:
                if failure.out_of_memory and not each.get("freed"):
                    each["freed"] = True
                    self.forget_job(each)
                    self.free()
                    continue
                self.fail(each, str(failure))
                return
            except comfy.Lost as lost:
                if each.get("lost"):
                    self.fail(each, f"{lost} It was lost twice.")
                    return
                each["lost"] = True
                self.forget_job(each)
                self.say(f"the job of {each['item']} was lost by the server: sending it again once")
            except comfy.Interrupted as interrupted:
                self.fail(each, str(interrupted))
                return
            except comfy.Refused as refused:
                self.fail(each, str(refused))
                return
            except comfy.Unreachable as gone:
                self.save()
                raise _Stopped(str(gone)) from None
            except (comfy.ComfyError, recipes.RecipeError) as error:
                if each["state"] == "queued" and each.get("job"):  # the job goes on at the server whatever it answered: look again, and take it out before calling it failed
                    if looks < MOST_LOOKS:
                        looks += 1
                        self.say(f"the server could not be asked about {each['item']} ({error}): looking again")
                        time.sleep(LOOK_AGAIN_S)
                        continue
                    self.settle(each, error, sure=not resumed)
                    return
                self.fail(each, str(error))
                return

    def settle(self, each: dict, error: Exception, sure: bool) -> None:
        """A job that cannot be followed, after looking again: fails the item if the job certainly ended badly or is out of the queue (it may be sent again), otherwise leaves it as sent, with its job number, and stops the run.

        A job that is found nowhere (the queue could be read, the history could not) counts as one run in a row of that; MOST_UNSURE_RUNS of them tell the picture as not had, and the run goes on with the others.
        What could not be read is said. A run that could not read the queue counts for nothing.
        """
        found = self.look_for(each, sure)
        if found == "out":
            self.fail(each, self.ended or str(error))
            return
        item = each["item"]
        if found == "gone":
            each["unsure"] = each.get("unsure", 0) + 1
            if each["unsure"] >= MOST_UNSURE_RUNS:
                self.fail(each, f"the job of this picture was found {MOST_UNSURE_RUNS} runs in a row neither in the queue of the server nor in a history that could be read ({error}), so nobody can tell whether it ended well. It is told as lost, and nothing is sent again for it, so as not to draw it twice for one yes. Every later run of this plan looks for that job first; if the picture is still wanted and the server never has it, a new plan draws it again after a new yes.", keep_job=True)
                return
            what = f"it is not in the queue, and the history could not be read ({error}), so it may have ended well"
            then = f"(after {MOST_UNSURE_RUNS} runs in a row like this, the picture is told as lost)"
        elif found == "well":
            what = "its history says that it ended well now, but it could not be followed just before"
            then = "(the picture is fetched first)"
        else:
            what = f"the queue could not be read, or the job could not be taken out of it ({error})"
            then = "(this does not count towards lost)"
        self.save()
        raise _Stopped(f"the server cannot say what became of the job of {item}: {what}. Nothing was drawn again for it, so as not to draw it twice for one yes. Run the same command again: it looks for that job first {then}.") from None

    def look_for(self, each: dict, sure: bool = False) -> str:
        """Where the job of an item is, when it could not be followed: "out" (it was removed or interrupted, or the history says that it ended badly, and then self.ended says how), "gone" (the queue could be read and has no such job, and the history says nothing), "well" (the history says that it ended well), or "unread" (the queue could not be read, or the job is there and could not be taken out).

        Only "out" frees the item to be sent again: a job that is no longer in the queue and that no readable history speaks of may have ended well in the meantime. sure: this run sent the job just now.
        """
        self.ended = None
        ours = sure or self.is_ours(each)
        if ours is None:
            return "unread"
        if ours:
            try:
                done = self.client.cancel(each["job"])
            except comfy.ComfyError:
                return "unread"
            if done in (comfy.REMOVED, comfy.INTERRUPTED):
                return "out"
            if done == comfy.LEFT_ALONE:
                return "unread"
        try:
            self.client.wait(each["job"], timeout_s=0, poll_s=0)  # the job is not in the queue: this is one look at the history (and at the queue, once more), no waiting
        except (comfy.Failed, comfy.Interrupted) as failure:
            self.ended = str(failure)
            return "out"
        except comfy.ComfyError:
            return "gone"
        return "well"

    def is_ours(self, each: dict) -> "bool | None":
        """Whether the server has a job with this id that this plan sent for this item: the id in a state file is not enough to touch a job. None if the queue could not be read."""
        try:
            queue = self.client.queue()
        except comfy.ComfyError:
            return None
        return any(there.id == each["job"] and there.ours and there.item == each["item"] for there in (*queue.running, *queue.pending))

    def forget_job(self, each: dict) -> None:
        each.pop("unsure", None)
        each.pop("job", None)
        each.pop("submitted", None)
        each["state"] = "waiting"
        self.save()

    def room(self) -> None:
        """Waits until fewer than MOST_WAITING of our jobs are waiting in the queue."""
        while True:
            try:
                waiting = [job for job in self.client.queue().pending if job.ours]
            except comfy.Unreachable as gone:
                raise _Stopped(str(gone)) from None
            if len(waiting) < MOST_WAITING:
                return
            time.sleep(ROOM_POLL_S)

    def card(self) -> None:
        """Waits while the card is busy by the limits of the machine config; stops the run if it stays busy."""
        if remote.in_use(self.home):  # the card that server.load would look at is the one of this machine, not the one that draws
            return
        done = server.wait_until_free(self.home, say=self.say)
        if not done["free"]:
            raise _Stopped(f"the graphics card stayed busy for {done['waited_s']:g} seconds: {done['why']}")

    def send(self, job: dict, each: dict) -> bool:
        """Sends the job of an item, or takes the one that the server has already, from a run that was killed after sending it. True if the server had it."""
        try:
            queue = self.client.queue()
        except comfy.Unreachable as gone:
            raise _Stopped(str(gone)) from None
        for there in (*queue.running, *queue.pending):
            if there.ours and there.round == self.round_name and there.item == job["item"]:
                each.update(state="queued", job=there.id)
                self.save()
                return True
        filled = recipes.fill(self.workflow_of(job), job)
        try:
            identifier = self.client.submit(filled, round=self.round_name, project=self.root, item=job["item"])
        except comfy.Unreachable as gone:
            raise _Stopped(str(gone)) from None
        each.update(state="queued", job=identifier, submitted=time.time(), attempts=each.get("attempts", 0) + 1)
        self.save()
        return False

    def free(self) -> None:
        try:
            asked = self.client.free()
        except comfy.ComfyError:
            asked = False
        self.say("the video memory ran out: it was freed, and the picture is tried once more" if asked else "the video memory ran out, and could not be freed now (the queue is not empty): trying once more")

    def collect(self, each: dict, seconds: "float | None") -> None:
        """Fetches the picture of a job that ended well: tried up to MOST_LOOKS times, with a short pause. A picture that cannot be had is told as not had, and keeps its job."""
        why: "comfy.ComfyError | None" = None
        for tried in range(MOST_LOOKS):
            if tried:
                self.say(f"{each['item']}: its picture could not be had ({why}): looking again")
                time.sleep(LOOK_AGAIN_S)
            try:
                saved = self.client.pictures(each["job"])
                if not saved:
                    self.fail(each, "ComfyUI finished the job and saved no picture. The workflow needs a Save node.", keep_job=True)
                    return
                chosen = picture_to_keep(saved)
                if len(saved) > 1 and not tried:
                    each["saved"] = len(saved)
                    self.say(f"{each['item']}: the job saved {len(saved)} pictures; the one of {chosen.title!r} is kept and the others are not fetched")
                inside.place(self.root, self.folder)
                target = self.client.download(chosen, self.folder)
                break
            except comfy.Unreachable:
                raise
            except comfy.ComfyError as error:  # the job ended well and its picture cannot be had: that is the fate of this picture, not a reason to send the job again or to stop the others
                why = error
        else:
            self.fail(each, f"the job ended well at the server, but its picture could not be had ({why}). The server may have it in its own output folder. Its job number is kept, so a later run of this plan fetches it first and does not draw it again.", keep_job=True)
            return
        each.update(state="done", file=target.relative_to(self.folder.resolve().parent).as_posix())
        each.pop("unsure", None)
        if seconds is not None:
            each["seconds"] = seconds
        each.pop("job", None)
        each.pop("submitted", None)
        self.save()
        made = sum(1 for one in self.one["items"] if one["state"] == "done")
        self.say(f"{made} of {len(self.one['items'])} made: {each['item']}" + (f" ({seconds:g} s)" if seconds is not None else ""))

    def reduce(self, drawing_is_over: "Callable[[], None]") -> None:
        """Makes the pictures that were drawn small, if the pixel art settings of their jobs turn the chain on: once for the pass, after the last
        picture (the graphics card is free by then) and before the round is made. drawing_is_over is called just before the chain is first run.

        A picture that the chain cannot make small, or a chain that cannot run, never loses the picture: it goes into the round as it was drawn,
        and the pass says so (its "pixel": the warnings, and on each item the reason, in "pixel_refused"). What is there from an earlier run
        (an item with its small picture) is not made again; what was refused is tried again.
        """
        memo: dict = {}
        groups: "dict[str, tuple[dict, dict, list[dict]]]" = {}
        for each in self.one["items"]:
            job = self.jobs[each["item"]]
            settings = _pixel_of(self.root, job, memo) if each["state"] == "done" else {}
            if settings and not (each.get("small") and (self.folder.parent / each["small"]).is_file()):
                groups.setdefault(_digest([job["family"], settings]), (job, settings, []))[2].append(each)
        if not groups:
            return
        warnings = self.one.setdefault("pixel", {"warnings": []})["warnings"]
        if pixel.in_use(self.home) is None:
            if _NO_PIXEL_ENVIRONMENT_RUN not in warnings:
                warnings.append(_NO_PIXEL_ENVIRONMENT_RUN)
            self.save()
            return
        drawing_is_over()
        allowed = trust.allowed(self.root, Path(self.home) if self.home is not None else None)
        for job, settings, pending in groups.values():
            self.say(f"making {len(pending)} pictures small")
            try:
                made = pixel.process(self.root, job["style"], job["family"], job["subject"], [self.folder / Path(each["file"]).name for each in pending], self.folder / "small", self.home, allowed, settings=settings)
            except (pixel.PixelError, formats.FormatError, rounds.RoundError, OSError) as error:
                for each in pending:
                    each["pixel_refused"] = str(error)
                self.say(f"the pictures could not be made small and stay as they were drawn: {error}")
                self.save()
                continue
            small = {Path(name).stem: name for name in made["files"]}
            for each in pending:
                name = Path(each["file"]).name
                if name in made["refused"] or Path(name).stem not in small:
                    each["pixel_refused"] = made["refused"].get(name) or "the chain made no picture of it"
                    continue
                each.pop("pixel_refused", None)
                each["small"] = Path(small[Path(name).stem]).relative_to(self.folder.parent).as_posix()
                each["pixel"] = {**pixel.applied(settings, job["family"]), "numbers": _copy(made["numbers"].get(name, {}))}
            warnings.extend(text for text in made["warnings"] if text not in warnings)
            self.save()

    def fail(self, each: dict, reason: str, keep_job: bool = False) -> None:
        """The item is told as failed. With keep_job its job may have ended well (its picture could not be had): the number stays in the state, and a later run looks for that job first instead of sending another."""
        each.update(state="failed", reason=reason)
        each.pop("submitted", None)
        if not keep_job:
            each.pop("job", None)
            each.pop("unsure", None)
        self.save()
        self.say(f"{each['item']} failed: {reason}")

    def cancel(self) -> None:
        """Takes our jobs that are waiting or running out of the server, and puts their items back to waiting. A job that has finished in the meantime stays queued: it is collected when the run goes on."""
        for each in self.one["items"]:
            if each["state"] == "queued" and each.get("job") and self.is_ours(each):
                try:
                    outcome = self.client.cancel(each["job"])
                except comfy.ComfyError:
                    continue
                if outcome in (comfy.REMOVED, comfy.INTERRUPTED):
                    self.forget_job(each)


#: What a run says when the chain is on and this machine has no environment for it (the plan said so already).
_NO_PIXEL_ENVIRONMENT_RUN = "pixel art is on for this recipe and its environment is not set up, so the pictures went into the round as they were drawn: run python kc.py pixel setup, then python kc.py pixel again on the round to make them small."


def _origin(job: dict, each: dict, plan_id: str, version: "str | None", extra: "dict | None" = None) -> dict:
    origin = recipes.origin_of(job)
    origin["plan"] = plan_id
    if each.get("small"):
        origin["pixel"] = each["pixel"]
    if version:
        origin["comfyui"] = version
    if "seconds" in each:
        origin["seconds"] = each["seconds"]
    origin.update(extra or {})
    return origin


def _round_name(plan_id: str, number: int, label: "str | None") -> str:
    """The name that the jobs of a pass carry on the server: the plan (and the pass after the first), and the label."""
    return plan_id + ("" if number == 1 else f"-pass{number}") + (f" {label}" if label else "")


def _make_pass(state: dict, document: dict, action: str, jobs: "list[dict]", extra: dict) -> dict:
    one = {"number": len(state["passes"]) + 1, "action": action, "state": "running", "started": formats.timestamp(), "items": [{"item": job["item"], "seed": job["seed"], "state": "waiting"} for job in jobs], "jobs": jobs, **extra}
    if document.get("label"):
        one["label"] = document["label"]
    state["passes"].append(one)
    return one


def _server(home: "str | Path | None", say: "Callable[[str], None]", recipe: str, root: Path) -> "tuple[comfy.Comfy, bool, int | None]":
    """The server, started if there was none, whether it was started by this call, and, for a server on another machine that was started now, its pid over there.

    GenerateError if the server lacks something that the recipe needs.
    """
    pid_there: "int | None" = None
    try:
        if remote.in_use(home):
            began = remote.start(home)
            client, started = comfy.Comfy(began["address"]), bool(began["started"])
            pid_there = began.get("pid") if started and type(began.get("pid")) is int else None
        else:
            client, started = server.ensure(home)
    except (server.ServerError, comfy.ComfyError, formats.FormatError, OSError) as error:
        raise GenerateError(str(error)) from None
    say("ComfyUI was not running: it was started for this run" if started else "ComfyUI is running already: it is used as it is")
    problems = recipes.check(root, recipe, client.address)
    if not problems["ok"]:
        raise GenerateError(f'ComfyUI at {client.address} cannot draw the recipe "{recipe}": ' + " | ".join(problems["problems"]))
    return client, started, pid_there


def _end_server(home: "str | Path | None", one: dict, keep: bool, say: "Callable[[str], None]", token: "str | None" = None) -> dict:
    """Stops the server if this run started it, its queue is empty and it is not to be kept; says what was done and why."""
    started = bool(one.get("server", {}).get("started"))
    if not started:
        return {"started_by_this_run": False, "stopped": False, "why": "this run did not start it"}
    if keep:
        return {"started_by_this_run": True, "stopped": False, "why": "kept for the redoing; stop it with the comfy stop command when the round is done"}
    mine = one.get("server", {})
    if "remote_pid" in mine:  # a server on another machine: the one that this run started is the one that the other machine says has this pid, and was started by KeepCool
        try:
            there = remote.status(home)["kc"] or {}
        except (server.ServerError, formats.FormatError, OSError):
            there = {}
        comfy_there = there.get("comfy") if there.get("ok") else None
        if mine["remote_pid"] is None or not isinstance(comfy_there, dict) or not comfy_there.get("started_by_keepcool") or comfy_there.get("pid") != mine["remote_pid"]:
            return {"started_by_this_run": True, "stopped": False, "why": "the other machine does not say that the server there is the one that this run started, so it was left alone"}
    elif mine.get("pid") is None and mine.get("by") != token:  # which server it was is not known (a remote one, or a state from elsewhere), and this is not the run that started it
        return {"started_by_this_run": True, "stopped": False, "why": "it is not known which server this run started, so it was left alone"}
    if mine.get("pid") is not None:
        now = server.read_record(server._home(home)) or {}
        if (now.get("pid"), now.get("began")) != (mine["pid"], mine.get("began")):
            return {"started_by_this_run": True, "stopped": False, "why": "the server that this run started is not the one that is there now, so it was left alone"}
    try:
        done = remote.stop(home)["server"] if remote.in_use(home) else server.stop(home)
    except server.ServerError as error:
        return {"started_by_this_run": True, "stopped": False, "why": str(error)}
    if not done.get("stopped"):
        return {"started_by_this_run": True, "stopped": False, "why": str(done.get("reason") or "the server was not stopped")}
    say("ComfyUI, which this run started, was stopped")
    return {"started_by_this_run": True, "stopped": True, "why": "this run started it, its queue was empty and it was not to be kept"}


def _finish(root: Path, folder: Path, document: dict, one: dict, painter: _Painter, entries: "list[dict]", create: dict, home: "str | Path | None", resumed: bool) -> "str | None":
    """Makes the round of a pass from the pictures that were made. Returns its name, or None if no picture was made."""
    if not any(each["state"] == "done" for each in one["items"]):
        one["state"] = "stopped"
        one["retry"] = True
        painter.save()
        return None
    _put(root, folder / "sources.json", "sources", {"items": entries, "plan": document["id"], "created": formats.timestamp()})
    one.pop("replaced_round", None)  # what an earlier run of this pass replaced is not what this one does: it is told again below if this round replaces one
    try:
        made_round = _round_made(root, document, one) if resumed else None
        if made_round is None:
            source = {"folder": str(folder), "family": document["family"]}
            before = _round_of_less(root, document, one) if resumed else None
            if before is not None:
                try:
                    made_round = rounds.create(root, kind=document["kind"], source=source, family=document["family"], label=document.get("label"), home=home, replaces=before.name, **create)
                    one["replaced_round"] = before.name
                    painter.say(f"a run that stopped had made the round {before.name} without the pictures that were made since: the new round takes its place")
                except rounds.RoundError as error:  # it cannot be replaced (somebody has seen it, say): it stays, and the new one is made beside it
                    painter.say(f"the round {before.name}, made by a run that stopped, cannot be replaced ({str(error).strip()}), so it stays as it is and the new round with all the pictures is made beside it")
            if made_round is None:
                made_round = rounds.create(root, kind=document["kind"], source=source, family=document["family"], label=document.get("label"), home=home, **create)
        if one["action"] == "run" and not one.get("replaced_round"):  # a run that stopped before its state was saved still replaced the round that the round it found says
            with contextlib.suppress(formats.FormatError, OSError):
                if isinstance(replaces := rounds.read(made_round).get("replaces"), str):
                    one["replaced_round"] = replaces
    except (rounds.RoundError, formats.FormatError, OSError) as error:
        one["state"] = "stopped"
        painter.save()
        raise GenerateError(f"the pictures are in {folder}, but the round could not be made: {error} Run the same command again to try the round once more.") from None
    one.update(state="done", round=made_round.name, finished=formats.timestamp())
    one.pop("retry", None)
    painter.save()
    return made_round.name


def _round_made(root: Path, document: dict, one: dict) -> "Path | None":
    """The round of this pass, if an earlier run made it and stopped before the state said so: it is not made a second time."""
    done = {each["item"] for each in one["items"] if each["state"] == "done"}
    for entry, made, origins in _rounds_with_origins(root):
        if one["action"] == "run":
            same = set(origins) == done and all(origin.get("plan") == document["id"] and "pass" not in origin for origin in origins.values())
        else:
            same = made.get("replaces") == one.get("of") and done <= set(origins) and all(origins[name].get("plan") == document["id"] and origins[name].get("pass") == one["number"] for name in done)
        if same:
            return entry
    return None


def _round_of_less(root: Path, document: dict, one: dict) -> "Path | None":
    """The round of a run (not of a redo) that an earlier run made with only some of the pictures that are done now, and stopped before the state said so; None if there is none."""
    if one["action"] != "run":
        return None
    done = {each["item"] for each in one["items"] if each["state"] == "done"}
    found = list(_rounds_with_origins(root))
    replaced = {made["replaces"] for _, made, _ in found if isinstance(made.get("replaces"), str)}  # a round that another one took the place of is not the one to replace: that one is, or what the person did to it (a redo) would be undone
    best: "tuple[int, Path] | None" = None
    for entry, made, origins in found:
        if entry.name in replaced:
            continue
        if origins and set(origins) < done and all(origin.get("plan") == document["id"] and "pass" not in origin for origin in origins.values()) and (best is None or len(origins) > best[0]):
            best = (len(origins), entry)
    return best[1] if best else None


def _is_of_a_run(origins: "dict[str, dict]") -> bool:
    """Whether a round has pictures, all of them drawn by a run (not redone) of one plan."""
    return bool(origins) and all("pass" not in origin for origin in origins.values()) and len({origin.get("plan") for origin in origins.values()}) == 1


def _round_that_took_the_place(root: Path, name: str) -> str:
    """The round to go on from, for a redo that names this one: the round of a run that went on and made the round again with more pictures, as many times as that happened; else the same name.

    Only a round that a run made and another run of the same plan made again with all of its pictures and more is passed over: what a redo replaced is not (the redo is the person's).
    """
    found = list(_rounds_with_origins(root))
    seen = {name}
    here = next((origins for entry, _, origins in found if entry.name == name), {})
    while _is_of_a_run(here):
        later = [(entry.name, origins) for entry, made, origins in found if made.get("replaces") == name and entry.name not in seen and _is_of_a_run(origins) and set(here) < set(origins) and {origin.get("plan") for origin in origins.values()} == {origin.get("plan") for origin in here.values()}]
        if not later:
            break
        name, here = max(later)
        seen.add(name)
    return name


def _refuse_a_round_of_less(root: Path, folder: Path, earlier: dict, plan_id: str) -> None:
    """A run that stopped after it made its round, with more pictures made since, has not yet made the round that replaces this one: redoing now would leave those pictures out of the round and a second round beside the one that the run makes."""
    state = _read_state(inside.place(root, folder / "state.json"))
    first = next((one for one in (state or {}).get("passes", []) if one["action"] == "run"), None)
    if first is None or first["state"] == "done":
        return
    origins = {item["id"]: item.get("origin") for item in earlier["document"]["items"] if isinstance(item.get("origin"), dict)}
    done = {each["item"] for each in first["items"] if each["state"] == "done"}
    if _is_of_a_run(origins) and set(origins) < done:
        raise GenerateError(f'the round "{earlier["name"]}" was made by a run of the plan {plan_id} that stopped, and {len(done) - len(origins)} more pictures were made since: run the plan again first, so that the round with all the pictures takes its place, and then redo.')


def _rounds_with_origins(root: Path) -> "Iterator[tuple[Path, dict, dict[str, dict]]]":
    """Every round of the project that can be read, as (its folder, its document, the origin of each item that has one)."""
    try:
        names = sorted(entry for entry in (root / "keepcool" / "rounds").iterdir() if (entry / "round.json").is_file())
    except OSError:
        return
    for entry in names:
        try:
            made = rounds.read(entry)
        except (formats.FormatError, OSError):
            continue
        yield entry, made, {item["id"]: item.get("origin") for item in made["items"] if isinstance(item.get("origin"), dict)}


def _server_left(one: dict, why: str) -> dict:
    return {"started_by_this_run": bool(one.get("server", {}).get("started")), "stopped": False, "why": why}


def _stopped_result(one: dict, why: str, how: str) -> dict:
    return {
        "stopped": True,
        "why": why,
        "pass": one["number"],
        "made": sum(1 for each in one["items"] if each["state"] == "done"),
        "failed": [{"item": each["item"], "reason": each.get("reason", "")} for each in one["items"] if each["state"] == "failed"],
        "waiting": sum(1 for each in one["items"] if each["state"] in ("waiting", "queued")),
        "round": None,
        "server": _server_left(one, "the run is not finished, so the server is left as it is"),
        "to_go_on": how,
    }


def _files_of(each: dict) -> dict:
    """The "file" (and "large") of an item of a sources.json, from where the pass folder has its pictures: the small one and the drawn one, or only the drawn one."""
    drawn = Path(each["file"])
    if each.get("small"):
        return {"file": Path(each["small"]).relative_to(drawn.parent).as_posix(), "large": drawn.name}
    return {"file": drawn.name}


def _pixel_told(one: dict) -> dict:
    """What the chain did in a pass: how many pictures it made small, which it could not (the item and why), and what it warned of."""
    return {
        "made": sum(1 for each in one["items"] if each.get("small")),
        "refused": [{"item": each["item"], "why": each["pixel_refused"]} for each in one["items"] if each.get("pixel_refused") and each["state"] == "done"],
        "warnings": list(one["pixel"]["warnings"]),
    }


def _drawn(one: dict, name: "str | None", extra: dict) -> dict:
    return {
        "stopped": False,
        "pass": one["number"],
        "action": one["action"],
        "round": name,
        "made": sum(1 for each in one["items"] if each["state"] == "done"),
        "asked": len(one["items"]),
        "failed": [{"item": each["item"], "reason": each.get("reason", "")} for each in one["items"] if each["state"] == "failed"],
        "seconds": round(sum(each.get("seconds", 0) for each in one["items"]), 2),
        **({"pixel": _pixel_told(one)} if "pixel" in one else {}),
        **({"replaced_round": one["replaced_round"]} if one.get("replaced_round") else {}),
        **extra,
    }


def _go(
    root: Path,
    folder: Path,
    document: dict,
    action: str,
    prepare: "Callable[[dict], tuple[dict, list[dict], dict]]",
    entries: "Callable[[dict, dict], list[dict]]",
    create: "Callable[[dict], dict]",
    keep: "bool | None",
    keep_when_auto: bool,
    home: "str | Path | None",
    pause_s: float,
    say: "Callable[[str], None]",
    how_to_go_on: str,
) -> dict:
    """The common course of a run and of a redo: claim, find or make the pass, connect, draw, make the round, end the server.

    prepare(state) says which pass this is: the one that is there to be resumed (or {}), the jobs of a new one and its extra fields.
    entries(pass, {"version"}) gives the items of sources.json, and create(pass) the arguments of rounds.create that are the pass's own.
    """
    state_path = folder / "state.json"
    with _claimed(root, state_path, document["id"]) as state:
        existing, jobs, extra = prepare(state)
        if existing and existing["state"] == "done":
            return {**_drawn(existing, existing.get("round"), {}), "already_done": True}
        resumed = bool(existing)
        one = existing or _make_pass(state, document, action, jobs, extra)
        one["state"] = "running"
        if resumed:
            one["retry"] = True
        _put(root, state_path, "run", state)
        pass_folder = inside.place(root, folder / f"pass-{one['number']}")
        pass_folder.mkdir(exist_ok=True)
        began = time.monotonic()
        ended: "list[dict]" = []

        def end_server() -> None:
            """The pictures are drawn: ComfyUI is not needed for what comes next, so it goes now if it is to go, and does not wait for the chain."""
            if not ended:
                ended.append(_end_server(home, one, keep_when_auto if keep is None else keep, say, state["runner"]["token"]))

        with server.drawing(home), _terminating():
            painter = None
            try:
                client, started, pid_there = _server(home, say, document["recipe"], root)
                if started and remote.in_use(home):
                    one["server"] = {"started": True, "remote_pid": pid_there, "by": state["runner"]["token"]}  # the pid is the one over there: it is checked with the other machine at the end
                elif started:
                    record = server.read_record(server._home(home)) or {}
                    one["server"] = {"started": True, "pid": record.get("pid"), "began": record.get("began"), "by": state["runner"]["token"]}  # which server it was: another one that is there days later is not this run's to stop
                client.client = _client_name(document["id"])
                painter = _Painter(root, pass_folder, state, state_path, one, client, _round_name(document["id"], one["number"], document.get("label")), home, say, pause_s)
                painter.save()
                painter.draw()
                painter.reduce(end_server)
                name = _finish(root, pass_folder, document, one, painter, entries(one, {"version": painter.version}), create(one), home, resumed)
            except KeyboardInterrupt:
                if painter is not None:
                    painter.cancel()
                one["state"] = "stopped"
                one["retry"] = True
                _put(root, state_path, "run", state)
                return _stopped_result(one, "it was interrupted (Ctrl-C or SIGTERM): what was made is kept, and what was waiting or running was taken out of the queue of ComfyUI", how_to_go_on)
            except _Stopped as reason:
                one["state"] = "stopped"
                one["retry"] = True
                _put(root, state_path, "run", state)
                return _stopped_result(one, str(reason), how_to_go_on)
            except GenerateError:
                if one["state"] == "running":
                    one["state"] = "stopped"
                _put(root, state_path, "run", state)
                raise
        result = _drawn(one, name, {"folder": str(pass_folder), "resumed": resumed, "wall_s": round(time.monotonic() - began, 1)})
        if name is None:
            not_had = sum(1 for each in one["items"] if each["state"] == "failed" and each.get("job"))
            result.update(stopped=True, why="no picture was made", to_go_on=how_to_go_on, server=_server_left(one, "the run is not finished, so the server is left as it is"))
            if not_had and not any(each["state"] == "failed" and not each.get("job") for each in one["items"]):  # nothing is left to send: a run of the same plan cannot help more than it did
                result.update(
                    why=f"no picture was made: {not_had} {'picture' if not_had == 1 else 'pictures'} could not be had. The server may have {'it' if not_had == 1 else 'them'} in its own output folder.",
                    to_go_on=f"a new plan (python kc.py generate plan --project <project> --recipe {document['recipe']}) draws {'it' if not_had == 1 else 'them'} again, after a new yes.",
                )
        else:
            result["server"] = ended[0] if ended else _end_server(home, one, keep_when_auto if keep is None else keep, say, state["runner"]["token"])
        _put(root, state_path, "run", state)
        result["spent"] = sum(_committed(each) for each in state["passes"])
        result["at_most"] = document["at_most"]
        return result


def run(
    project: "str | Path",
    plan_id: str,
    images: int,
    *,
    home: "str | Path | None" = None,
    keep_server: "bool | None" = None,
    pause_s: float = 0.0,
    say: "Callable[[str], None]" = _say,
) -> dict:
    """Draws a plan that a person said yes to, and makes its round. See the top of this file.

    images is the number the person was shown. A run that was stopped goes on from where it was: ask again with the same
    arguments. Returns what was made, what failed and why, the round, and what was done with the server; with "stopped" true
    if it ended without the round, and then "to_go_on" says what to run.
    """
    root = _project(project)
    folder = _plan_folder(root, plan_id)
    document = read_plan(root, plan_id)
    if type(images) is not int or images != document["images"]:
        raise GenerateError(
            f"the plan {plan_id} is for {document['images']} images (at most {document['at_most']} with the redoing) and {formats._show(images)} was given. A yes covers exactly what was shown: "
            f"run it with --images {document['images']} if that is what was agreed to, or make a new plan."
        )
    if pause_s < 0:
        raise GenerateError("the pause between two pictures is a number of seconds, not less than 0.")
    state_path = inside.place(root, folder / "state.json")
    state_now = _read_state(state_path)
    first = next((one for one in (state_now or {}).get("passes", []) if one["action"] == "run"), None)
    if first is not None and first["state"] == "done":
        return {**_drawn(first, first.get("round"), {}), "already_done": True}
    jobs = _check_true(root, document)

    def prepare(state: dict) -> "tuple[dict, list[dict], dict]":
        there = next((one for one in state["passes"] if one["action"] == "run"), None)
        if there:
            _same_jobs(there, jobs, document["id"])
        return (there or {}), [_copy(job) for job in jobs], {}

    def entries(one: dict, extra: dict) -> "list[dict]":
        return [
            {"id": each["item"], "subject": job["subject"], "family": document["family"], **_files_of(each), "origin": _origin(job, each, document["id"], extra["version"])}
            for each in one["items"]
            if each["state"] == "done"
            for job in [next(job for job in one["jobs"] if job["item"] == each["item"])]
        ]

    how = f"run the same command again: generate run --project <project> --plan {plan_id} --images {images}"
    return _go(root, folder, document, "run", prepare, entries, lambda one: {}, keep_server, True, home, pause_s, say, how)


def picture_to_keep(saved: "list[comfy.Saved]") -> "comfy.Saved":
    """Of what a job saved, the picture of the node titled save; the first of all if no node has that title. A workflow may save a mask or a preview too."""
    return next((one for one in saved if one.title.strip().casefold() == "save"), saved[0])


def _same_jobs(one: dict, jobs: "list[dict]", plan_id: str, seeds: bool = True) -> None:
    """A pass that is resumed must be the pass that the yes covered: state.json is a file of the project, and what it says is not believed on its own."""

    def told(entries: Any) -> "list[tuple[str, str]] | None":
        if not isinstance(entries, list) or not all(isinstance(entry, dict) and isinstance(entry.get("item"), str) for entry in entries):
            return None
        return [(entry["item"], _digest({name: value for name, value in _essence(entry).items() if seeds or name != "seed"})) for entry in entries]

    if told(one.get("jobs")) != told(jobs) or [each.get("item") for each in one.get("items", [])] != [job["item"] for job in jobs]:
        raise GenerateError(f"the state of the plan {plan_id} (its state.json) has a pass that is not the one that was agreed to: its pictures are not those of the plan. Nothing was sent to the server. Delete the file to start the plan over, or make a new plan.")


def _read_state(path: Path) -> "dict | None":
    try:
        return formats.read(path, "run")
    except FileNotFoundError:
        return None


# Redoing


def _split(pairs: "list[str] | None", option: str, words: str) -> "dict[str, str]":
    found: "dict[str, str]" = {}
    for text in pairs or []:
        identifier, equals, said = text.partition("=")
        if not equals or not identifier.strip() or not said.strip():
            raise GenerateError(f"--{option} wants ITEM={words}: the id of an item, an equals sign and the words, found {text!r}.")
        if identifier.strip() in found:
            raise GenerateError(f'--{option} names "{identifier.strip()}" twice.')
        found[identifier.strip()] = said.strip()
    return found


def _again(root: Path, origin: dict, item: str) -> dict:
    """The job that made an item, rebuilt from its origin, with the nodes of the recipe: only if the recipe and the workflow are what they were."""
    for name in ("recipe", "workflow"):
        if not isinstance(origin.get(name), dict) or not isinstance(origin[name].get("name"), str) or not isinstance(origin[name].get("sha256"), str):
            raise GenerateError(f'"{item}" does not say which {name} drew it, so it cannot be drawn again with the same.')
    for name in ("subject", "family", "seed", "prompt", "negative", "parameters", "models", "rules"):
        if name not in origin:
            raise GenerateError(f'the origin of "{item}" has no "{name}", so it cannot be drawn again with the same.')
    try:
        now = recipes.describe(root, origin["recipe"]["name"], [origin["subject"]], only_missing=False)["jobs"]
        found = recipes.load_workflow(root, origin["workflow"]["name"])[1]
    except (recipes.RecipeError, formats.FormatError, rules.RulesError, OSError) as error:
        raise GenerateError(f'"{item}" cannot be drawn again: {error}') from None
    if now[0]["recipe"]["sha256"] != origin["recipe"]["sha256"] or found["sha256"] != origin["workflow"]["sha256"]:
        raise GenerateError(f'"{item}" cannot be drawn again with the same recipe and workflow: the recipe "{origin["recipe"]["name"]}" or the workflow "{origin["workflow"]["name"]}" changed since it was drawn. Make a plan for the recipe as it is now.')
    return {
        "item": item,
        "subject": origin["subject"],
        "seed": origin["seed"],
        "style": origin.get("style"),
        "family": origin["family"],
        "prompt": origin["prompt"],
        "negative": origin["negative"],
        "rules": origin["rules"],
        "parameters": origin["parameters"],
        "models": origin["models"],
        "workflow": origin["workflow"],
        "recipe": origin["recipe"],
        "nodes": now[0]["nodes"],
    }


def _add_words(text: str, more: str, item: str, which: str) -> "tuple[str, str]":
    """The words with the new ones added, and the ones that were added: a phrase that the words have already is not added again."""
    words = recipes._phrases(text)
    new = recipes._added(words, more)
    if not new:
        raise GenerateError(f'"{item}" has all the words given for the {which} already, so adding them would draw the same picture.')
    return ", ".join(words), ", ".join(new)


def redo(
    project: "str | Path",
    round_name: str,
    redone: "dict[str, str]",
    *,
    how: "dict[str, str] | None" = None,
    prompt: "dict[str, str] | None" = None,
    negative: "dict[str, str] | None" = None,
    new_seed: "list[str] | None" = None,
    images: "int | None" = None,
    home: "str | Path | None" = None,
    keep_server: "bool | None" = None,
    pause_s: float = 0.0,
    say: "Callable[[str], None]" = _say,
) -> dict:
    """Draws again some items of a round that nobody has seen, each with a change, and makes the round that replaces it. See the top of this file.

    redone says why each item is redone (item id to words). Each needs a change: words for the prompt or for the negative prompt,
    or a new seed. images, if given, must be the number of items. The pictures of all the passes of the plan, this one included, may
    not go over the "at_most" of the plan. The same command again goes on with a pass that was stopped.
    """
    root = _project(project)
    how, prompt, negative, new_seed = how or {}, prompt or {}, negative or {}, list(new_seed or [])
    earlier = _earlier(root, round_name, redone, home)
    took_place = _round_that_took_the_place(root, round_name)
    if took_place != round_name:  # a run that stopped made this round without all its pictures, and the run that went on made a round with them: that is the one to redo
        say(f"the round {round_name} was made by a run that stopped, and the run that went on made the round {took_place} with all the pictures in its place: {took_place} is the one that is redone")
        round_name = took_place
        earlier = _earlier(root, round_name, redone, home)
    try:
        votes._refuse_names(earlier["document"])  # round.json may have been written by hand: its ids go into paths below
    except votes.VotesError as error:
        raise GenerateError(str(error)) from None
    wanted = rounds._wanted({identifier: {"why": why, **({"how": how[identifier]} if identifier in how else {})} for identifier, why in redone.items()})
    try:
        passes = rounds._passes(earlier, wanted)
    except rounds.RoundError as error:
        raise GenerateError(str(error)) from None
    for name, given in (("--how", how), ("--prompt", prompt), ("--negative", negative)):
        stray = [identifier for identifier in given if identifier not in wanted]
        if stray:
            raise GenerateError(f"{name} names {', '.join(stray)}, which --redone does not: say why it is redone first.")
    stray = [identifier for identifier in new_seed if identifier not in wanted]
    if stray:
        raise GenerateError(f"--new-seed names {', '.join(stray)}, which --redone does not: say why it is redone first.")
    bare = [identifier for identifier in wanted if identifier not in prompt and identifier not in negative and identifier not in new_seed]
    if bare:
        raise GenerateError(f"nothing is changed for {', '.join(bare)}: with the same words and the same seed the same picture comes out. Give --prompt, --negative or --new-seed for each.")
    if images is not None and images != len(wanted):
        raise GenerateError(f"{len(wanted)} items are to be redone and --images says {images}.")
    if pause_s < 0:
        raise GenerateError("the pause between two pictures is a number of seconds, not less than 0.")
    items = {item["id"]: item for item in earlier["document"]["items"]}
    plans = {(items[identifier].get("origin") or {}).get("plan") for identifier in wanted}
    if len(plans) != 1 or not isinstance(next(iter(plans)), str) or not formats.PLAN_ID.match(next(iter(plans))):
        raise GenerateError(f'the items to redo must have been drawn by one plan of KeepCool, and their origins say {", ".join(sorted(str(each) for each in plans))}. A picture that came from elsewhere is not drawn again here.')
    plan_id = next(iter(plans))
    document = read_plan(root, plan_id)
    folder = _plan_folder(root, plan_id)
    _refuse_a_round_of_less(root, folder, earlier, plan_id)
    jobs, changed = [], {}
    for identifier in wanted:
        job = _again(root, items[identifier]["origin"], identifier)
        change: dict = {}
        if identifier in prompt:
            job["prompt"], change["prompt"] = _add_words(job["prompt"], prompt[identifier], identifier, "prompt")
        if identifier in negative:
            job["negative"], change["negative"] = _add_words(job["negative"], negative[identifier], identifier, "negative prompt")
        if identifier in new_seed:
            seed = job["seed"]
            while seed == job["seed"]:
                seed = secrets.randbelow(2**32)
            change["seed"] = {"from": job["seed"], "to": seed}
            job["seed"] = seed
        jobs.append(job)
        changed[identifier] = change
    request = _digest({"round": round_name, "redone": wanted, "prompt": prompt, "negative": negative, "new_seed": sorted(new_seed)})
    the_wanted = wanted

    def prepare(state: dict) -> "tuple[dict, list[dict], dict]":
        for one in state["passes"]:
            if one["action"] == "redo" and one.get("of") == round_name and one["state"] in ("running", "stopped"):
                if one.get("digest") == request:
                    _same_jobs(one, jobs, plan_id, seeds=False)
                    return one, [], {}
                one["state"] = "abandoned"
            elif one["action"] == "redo" and one.get("of") == round_name and one["state"] == "done" and one.get("digest") == request:
                _same_jobs(one, jobs, plan_id, seeds=False)
                return one, [], {}
        spent = sum(_committed(each) for each in state["passes"])
        if spent + len(jobs) > document["at_most"]:
            raise GenerateError(
                f"the plan {plan_id} allows {document['at_most']} pictures with the redoing, {spent} are used, and this would make {len(jobs)} more. "
                "A yes covers exactly what was shown: make a new plan for what is still wrong."
            )
        return {}, _copy(jobs), {"of": round_name, "digest": request, "changes": changed, "redone": the_wanted}

    def made_from(one: dict) -> "dict[str, dict]":
        return {each["item"]: each for each in one["items"] if each["state"] == "done"}

    def entries(one: dict, extra: dict) -> "list[dict]":
        made = made_from(one)
        out = []
        kept_folder = folder / f"pass-{one['number']}" / "kept"
        for identifier, old in items.items():
            if identifier in made:
                job = next(job for job in one["jobs"] if job["item"] == identifier)
                out.append({**_carried(old), "id": identifier, "subject": job["subject"], "family": document["family"], **_files_of(made[identifier]),
                            "origin": _origin(job, made[identifier], plan_id, extra["version"], {"pass": one["number"], "changed": _told(one["changes"][identifier], wanted[identifier])})})
            else:
                out.append(_kept(root, earlier["folder"], old, kept_folder, document["family"]))
        return out

    def create(one: dict) -> dict:
        made = made_from(one)
        return {"replaces": round_name, "redone": {identifier: {**wanted[identifier], "how": wanted[identifier].get("how") or _how(one["changes"][identifier])} for identifier in wanted if identifier in made}}

    keep = any(number < rounds.MOST_PASSES for number in passes.values())
    how_to_go_on = "run the same redo again, with the same arguments: it goes on from where it was"
    return _go(root, folder, document, "redo", prepare, entries, create, keep_server, keep, home, pause_s, say, how_to_go_on)


def _earlier(root: Path, round_name: str, redone: "dict[str, str]", home: "str | Path | None") -> dict:
    if not redone:
        raise GenerateError("say which items to redo, and why: --redone ITEM=why for each.")
    try:
        return rounds._replaceable(root, round_name, home)
    except (rounds.RoundError, formats.FormatError, OSError) as error:
        raise GenerateError(str(error)) from None


def _told(change: dict, said: dict) -> dict:
    """What an origin says of a redone item: what was changed, why, and how it was said to be done."""
    told = dict(change)
    told["why"] = said["why"]
    return told


def _how(change: dict) -> str:
    parts = []
    if "prompt" in change:
        parts.append(f"added to the prompt: {change['prompt']}")
    if "negative" in change:
        parts.append(f"added to the negative prompt: {change['negative']}")
    if "seed" in change:
        parts.append(f"new seed {change['seed']['to']} instead of {change['seed']['from']}")
    return "; ".join(parts)


def _carried(old: dict) -> dict:
    """What an item of the round says besides its picture and its origin: its title and whatever else the project put there."""
    return {name: value for name, value in old.items() if name not in ("id", "type", "subject", "file", "frames", "large", "origin", "before")}


def _kept(root: Path, round_folder: Path, old: dict, into: Path, family: str) -> dict:
    """An item that is not redone, as it was: its files copied next to the new pictures, its origin as it was."""

    def copied(name: str, prefix: str = "") -> str:
        source = (round_folder / name).resolve()
        if not source.is_relative_to(round_folder.resolve()) or not source.is_file():
            raise GenerateError(f'the file of "{old["id"]}" is not in the round any more: {name}.')
        if source.suffix.lower() not in rounds.FILES:
            raise GenerateError(f'the file of "{old["id"]}" is not a kind of file that a round has: {name}.')
        target = into / f"{old['id']}-{prefix}{Path(name).name}" if "frames" not in old else into / old["id"] / Path(name).name
        inside.copy(root, source, target)
        return target.relative_to(into.parent).as_posix()

    entry = {**_carried(old), "id": old["id"], "subject": old["subject"], "family": family}
    if old.get("frames"):
        entry["frames"] = [{"file": copied(frame["file"]), "ms": frame["ms"]} for frame in old["frames"]]
    else:
        entry["file"] = copied(old["file"])
        if old.get("large"):
            entry["large"] = copied(old["large"], "large-")  # its name differs from the small one's, whose folder it no longer is
    if isinstance(old.get("origin"), dict):
        entry["origin"] = {name: value for name, value in old["origin"].items() if name != "file"}
    return entry


# The command


def _flags(options: argparse.Namespace) -> "bool | None":
    return True if options.keep_server else False if options.stop_server else None


def main(arguments: "list[str] | None" = None) -> int:
    """Plans a drawing, draws a plan that was agreed to, draws again what did not pass. Says, in JSON, what it did."""
    parser = argparse.ArgumentParser(prog="python kc.py generate", description="Draw with ComfyUI: a plan, a run of it after a yes, and a redoing.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("plan", "say what a recipe would draw, how many pictures, how long, and what is missing, and write the plan"),
        ("run", "draw a plan, after a yes: the number of pictures must be the one in the plan"),
        ("redo", "draw again some items of a round that nobody has seen, each with a change, and make the round that replaces it"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "plan":
            one.add_argument("--recipe", required=True, help="the name of the recipe")
            one.add_argument("--subject", action="append", dest="subjects", help="plan only this subject; may be repeated")
            one.add_argument("--all", action="store_true", help="plan the subjects that have an approved picture as well")
            one.add_argument("--kind", default="choose", choices=formats.ROUND_KINDS, help="the kind of the round that comes of it (default choose)")
            one.add_argument("--label", help="a few words about this plan; the round and the jobs carry them")
            one.add_argument("--models-folder", help="the models folder of ComfyUI, if the machine config does not say")
            continue
        if action == "run":
            one.add_argument("--plan", required=True, help="the id of the plan")
            one.add_argument("--images", required=True, type=int, help="the number of pictures that the person said yes to: it must be the one in the plan")
        else:
            one.add_argument("--round", required=True, help="the round to draw again some of, which nobody has seen")
            one.add_argument("--redone", action="append", default=[], metavar="ITEM=WHY", help="an item to draw again, and why; repeat for each")
            one.add_argument("--how", action="append", default=[], metavar="ITEM=WHAT", help="what is done about an item, in words; said for it from what changes if not given")
            one.add_argument("--prompt", action="append", default=[], metavar="ITEM=WORDS", help="words to add to the prompt of an item")
            one.add_argument("--negative", action="append", default=[], metavar="ITEM=WORDS", help="words to add to the negative prompt of an item")
            one.add_argument("--new-seed", action="append", default=[], metavar="ITEM", help="draw an item with another seed")
            one.add_argument("--images", type=int, help="the number of items to draw again, if it is to be checked")
        one.add_argument("--pause-s", type=float, default=0.0, help="seconds to wait between two pictures, to let the machine rest")
        keep = one.add_mutually_exclusive_group()
        keep.add_argument("--keep-server", action="store_true", help="leave ComfyUI running at the end, even if this run started it")
        keep.add_argument("--stop-server", action="store_true", help="stop ComfyUI at the end if this run started it and its queue is empty, even if the round may be redone")
    options = parser.parse_args(arguments)
    try:
        if options.action == "plan":
            result = plan(options.project, options.recipe, subjects=options.subjects, include_approved=options.all, kind=options.kind, label=options.label, home=options.home, models_folder=options.models_folder)
        elif options.action == "run":
            result = run(options.project, options.plan, options.images, home=options.home, keep_server=_flags(options), pause_s=options.pause_s)
        else:
            result = redo(
                options.project,
                options.round,
                _split(options.redone, "redone", "why"),
                how=_split(options.how, "how", "what"),
                prompt=_split(options.prompt, "prompt", "words"),
                negative=_split(options.negative, "negative", "words"),
                new_seed=options.new_seed,
                images=options.images,
                home=options.home,
                keep_server=_flags(options),
                pause_s=options.pause_s,
            )
    except (OSError, formats.FormatError, rules.RulesError, recipes.RecipeError, rounds.RoundError, GenerateError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 1 if result.get("stopped") or result.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
