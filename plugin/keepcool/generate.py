"""Drawing with ComfyUI: the plan that a person says yes to, the run that draws exactly that, and the redoing of what did not pass.

Three commands, all printing JSON (progress goes to stderr, one line for each picture):

- plan: says what a recipe would draw now and writes it as keepcool/generated/<plan id>/plan.json. Nothing is started, and a server is asked
  only its version, if one is running; with a list of servers (servers.py) each is asked how it is, and the plan says which would take each job now.
  The plan has the subjects that have no approved picture yet (or those named, or all of them), what changed since the last round
  of the family, how many pictures that is ("images"), how many at most with the redoing ("at_most": the first drawing and two
  passes of redoing for each subject, so three times the pictures), how long it takes (from the seconds that each picture took in
  the earlier rounds of the same workflow and size, which the origins keep; for a sound made by a command of the project, of the same command
  line and duration; unknown if there are none), the models that are not on
  this machine, and the rules that add words. It also has a fingerprint of everything the drawing depends on: the recipe, the
  styles, the workflow, the rules, the models and the jobs as they come out of them.
- run: draws the plan, after a yes. The yes is the number of pictures that the person was shown, and it is refused if it is not
  the number in the plan, or if what would be drawn now is not what the plan says any more (the fingerprints differ): a yes covers
  exactly what was shown. Then the server is started if it is not running (and it is said if this run started it), the models
  are asked of the server, the card is waited for when the limits of the machine say so, and the jobs go one at a time: the next
  is sent when the one before it is done, so that there is never more than one of ours waiting, and never more than two even
  when an earlier run left one behind. Each job carries the name of the plan (and the label), because a round gets its number
  only at the end. Each picture is fetched into the folder of the plan, and the state is written after each (state.json), so
  that a run that was stopped goes on from there: what was made is not made again, and a job that was sent is looked for, not sent
  a second time. At the end the folder has a sources.json with the origin of every picture (what
  recipes.origin_of says, with the plan, the version of ComfyUI and the seconds the picture took), and rounds.create makes the
  round from it, of the kind of the plan and the family of the recipe.
- redo: draws again only some items of a round that nobody has seen, each with something changed (words added to the prompt or to
  the negative prompt, or a new seed), with the recipe, the workflow and the rest as they were, and makes the round that takes its
  place (rounds.create with replaces and redone). The other items come over as they are, with the same files and the same origins.
  What was done is in the origin of each redone item. The jobs of all the passes of a plan together never go over the "at_most"
  of the plan, and a subject is redone twice at most, as rounds.py insists. A redone file that is byte for byte (SHA-256) the file that it replaces is
  not refused: the origin of the item says "identical": true, the page shows a note next to it, and the result has "identical", {item id: a sentence that
  says the change was probably not used by what makes the file (a command that ignores the seed, say)}; the field is absent when no item is identical.

A job that fails is told with its reason and the others go on; the round has the pictures that were made, and the result says
what failed. A job that ran out of video memory gets the memory freed once and is tried again, then told. A server that stops
answering ends the run, with the state kept.

Several servers. When the machine config lists servers (servers.py) the server is not one for the whole run: each job is given, when it is sent, to the first server
of the list that can take it (it answers or can be started, is not busy, has the models, has the video memory), and the run starts the servers it needs, one by one.
The item of the state says which server took it ("server", and the "version" of ComfyUI there), and so does each entry of "sent". A server that stops answering in the
middle of the round is given up for the rest of the run, and a job of it that was sent and not had is given up with the reason ("out" of its entry in "sent") and sent
again, with the same seed and workflow, to the next server that can take it; the run stops only when none can. A server whose tunnel was lost while the other machine says that ComfyUI goes on running there is not given up: the tunnel is opened
again, and if it cannot be, the run stops with the job kept, never sending it again. Each server that this run started is ended by the rules
below, on its own. A config that names one server is run as it always was: the code for the list is not touched.

What a yes covers holds by one rule, in one place (reserve, the only way to send): before a job is sent, its number (chosen here, and sent with it) and that it
was sent are written in the state, under its lock, in a list that only grows. A job is not sent if the list has as many as the "at_most" of the plan, whatever became
of them, nor if it has one for the same item of the same pass that is not surely out: a job is out only when the server says that it ended badly, was removed, was
interrupted or was not accepted, or when it never went out. So a first pass never draws more pictures than were said yes to, and a plan never sends more than its "at_most".

An item whose job may have ended well is never sent again by any run. A picture that cannot be fetched (it is tried three times), a job that nobody can follow, or one
that the server does not know any more (it forgets its jobs when it is restarted) is told as not had ("not_had"), with its number kept. Every later run
of the plan, and the same redo again, look for it: if the server has it now it is fetched, and the round is made again with it, in place of the first if nobody saw
that one and beside it otherwise; a plan that is done sends nothing for that, and starts no server. A redo of a round looks for what the run of its plan did not have, and says to run the plan again first if
it can be had. If it cannot be had, "to_go_on" says what helps: the same command again, which only looks, and then a new plan.
Ctrl-C and SIGTERM cancel the jobs of ours that are waiting or running and keep what is there, and the result says how to go on (the wait to see a job stop is limited to a few seconds).
A job that was being sent when the stop came is looked for once, after the time a request that the server is still working on needs to be queued (and under another
number, for a server that gives its own): if the server has it, it is taken out as the others are; if the server cannot say, it stays as sent, and the next run looks
for it first; if it surely has not, it is out, marked "cut" in the list of what was sent, and the next run looks for it once more, the same way, before it sends the item
again, should the request have got there after the look. With a list of servers, a server that does not answer at all then is passed over as one that stops answering
during a run is: the job cannot be had from it, and the item goes to another server of the list. A server that keeps the numbers that
KeepCool gives (a ComfyUI of version 0.3.45 or later, as it says itself, or one that answered a sending of this or an earlier run under the number sent) is asked for the
job by its number, and the answer is certain. A server that has not shown that it does (an older ComfyUI gives jobs numbers of its own, and a version that cannot be
read is not trusted) is looked through only among its newest entries: a cut job that got there and was pushed out of
them by other jobs is drawn a second time, and the run says so.
An answer of 4xx to the sending of a job means that it was not accepted: it is out, that picture fails with the true status, and a later run may send it again within the "at_most". After an answer of 5xx the server is asked once whether it
has the job (queue and history): if it does, it is followed; if it surely has not, the job counts as not accepted; if that could not be read, the run stops with the true status, the picture is not had, and nothing more is sent in that run.
A server that this run started is never stopped while a picture of its pass is not had, whatever was asked, because ComfyUI forgets its jobs when it stops. When no server could be asked for what is not had (it is not running, or the tunnel is closed),
the result says so and names the command that connects, which is not the same as having looked and found nothing.

Two runs of the same plan cannot go at once: the run puts its process in the state while it draws (the process number and the
moment the system says it began, as server.py does for the server), and a second one finds it there and is refused at once.
The claim is made with the lock of the state held, and only for that moment, because a lock held for the whole run would keep
anything else out of the file for just as long. A run that was killed leaves a claim of a process that is gone, which counts for nothing. A process number means nothing on another machine that has the same project folder, so every write of the state checks, with the lock held,
that the claim in the file is still this run's token: a run whose claim was taken over stops and writes no more, and the list of the jobs that were sent only ever grows (what the file lists and what the run has, together).

Before and after: when the model files, the workflow or the version of ComfyUI that a recipe draws with are not those that drew the approved
pictures of its family (beforeafter.py says how that is told and which pictures are chosen), the plan starts with a few of those pictures, drawn again with the
seed, the words and the parameters of their origin and what is current for the rest. They are jobs of the plan, counted in its "images" and its "at_most", so the
yes covers them; "compare" says what changed and which pictures; compare=False (--no-compare) leaves them out. Each lands in the round with a "before": the
approved picture and its large one, copied into before/ of the round, which the page shows in its compare tab. The origin of every picture says the SHA-256 of each
model file it used ("fingerprints", as the plan had them), and the version of ComfyUI that drew it.

Pixel art: if the settings of a job (pixel.settings_for: its style, family, subject and recipe) turn the chain on, the pictures of a pass
are made small once, after the last of them is drawn (so the graphics card is free, and a server that is to be stopped is stopped first) and
before the round is made. The drawn picture stays in the folder of the pass and is the "large" of the item; the small one is written in
pass-N/small and is its "file". What was applied is in origin["pixel"]. A picture that the chain refuses, a chain that fails, a project command
that nobody approved, an environment that is not set up: the round is made all the same, with the picture as it was drawn, and the result's
"pixel" ({"made", "refused": [{"item", "why"}], "warnings"}) says what happened. The plan has a fingerprint of these settings ("pixel"), and notes
it if the environment is not there. A plan made before this existed has none, and holds as long as the chain is off.

The server is stopped at the end only if this run started it, its queue is empty, and keep_server is not true (with a list of servers, this holds for each server of it). The default is to
keep it when the round will probably be drawn again: always after a run, and after a redo while a redone subject has a pass left.
The skill stops it with "comfy stop" when the round is done.

Correcting: correct() makes again the items of a voted round that were almost right, with a new seed and the person's note added to the prompt, by the same machinery as redo (the same plan,
its ceiling, the recipe and the workflow or command as they were), and makes the round that corrects the voted one (rounds.create with corrects), with only those items.

Sounds: a recipe of sounds (see recipes.py) goes the same way, with the sounds of a job fetched in place of pictures (comfy.sounds() and download_sound()),
and the pixel art chain and the rules that add words to prompts left out. The item of a sound in the round has "sound" (what the recipe says of it) and
"provenance" (recipes.provenance_of), next to its origin, which says the seed and the words, so a sound is drawn again as a picture is: redo, with the same
workflow and recipe, or a new seed.

Sounds by a command: a recipe with a "generator" (recipes.py) is planned and run the same way, but no server is asked or started and nothing is compared with an approved sound (there
are no model files). The plan says which command is run, and that it is not approved yet if it is not; the run refuses to start while a line is not approved (trust.py),
before any sound is made. Each sound is one run of the command (soundcommand.py) with its seed, counted against the yes like a job sent to ComfyUI; a command that fails
fails that sound only, and what it said of where the sound came from goes into the item of the round as its "provenance". A round of such sounds is redone with a new seed or
other words as any other, with the command line as it was when the sound was made (the redo is refused if the line, or the recipe, changed since).

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import statistics
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import beforeafter, comfy, formats, inside, locks, models, pixel, recipes, remote, rounds, rules, servers, server, soundcommand, trust, votes

#: The folder of the plans, in the keepcool folder of the project. It is kept out of git (see setup.py).
FOLDER = "generated"

#: What a plan allows with the redoing: the first drawing, and two more passes for each subject.
PASSES_ALLOWED = 1 + rounds.MOST_PASSES

#: How many of our jobs may wait in the queue of the server, and how often a full queue is looked at again.
MOST_WAITING = 2
ROOM_POLL_S = 2.0

#: How many times a tunnel that was lost is opened again for one server in a run, and how long it is waited for.
MOST_REOPENS = 3
REOPEN_WAIT_S = 30.0

#: A job that cannot be followed (the server answered badly) is looked at again this often, this many times, before it is taken out of the queue and called failed.
LOOK_AGAIN_S = 2.0
MOST_LOOKS = 3
#: How many runs in a row may find the same job neither in the queue (which could be read) nor in a readable history before its picture is told as lost (it is looked for again at every later run all the same).
MOST_UNSURE_RUNS = 3
#: A job that was told to stop is looked at this often, this many times, to see that it really stopped: an interrupt takes effect at the next step of the job.
STOP_LOOKS = 25
STOP_LOOK_S = 0.2
#: ...but never for longer than this many seconds in all, however slowly the server answers each look: a person who pressed Ctrl-C is waiting.
STOP_WAIT_S = 3.0

#: How many of the latest seconds-per-picture of the earlier rounds the estimate is made from.
SAMPLES = 30

_LONGEST_LABEL = 200


class GenerateError(ValueError):
    """What was asked cannot be done as asked. The message says why, and what to do."""


class _Stopped(Exception):
    """The run cannot go on and keeps what it has: the server is gone, or the card stays busy. The message says why."""


class _Gone(_Stopped):
    """The server that a job was to go to, or went to, does not answer. With a list of servers the job is sent again to the next one that can take it; otherwise the run stops."""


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
    """A job without what depends on the rounds there are now (what changed, since which round), which is not what is drawn, and without the fingerprints
    of its model files, which are what the files of this machine were when the plan was made (the origin of its picture says them) and not part of what the yes covers."""
    return {name: value for name, value in job.items() if name not in ("changes", "since", "fingerprints")}


def _pixel_of(root: Path, job: dict, memo: "dict | None" = None) -> dict:
    """The pixel art settings that apply to a job if they turn the chain on, else {}: what is not on is not part of what is drawn.

    Settings that cannot be read count as off here (the recipe was read already, so this is rare): a picture is never lost for them.
    """
    if "pixel_settings" in job:  # a picture drawn again to be shown next to an approved one: what its origin says was done, not what the style says now
        return job["pixel_settings"] if pixel.is_on(job["pixel_settings"], job["family"]) else {}
    if isinstance(job.get("sound"), dict):  # the chain makes pictures small: a sound has nothing for it to do
        return {}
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
        "workflow": _digest(sorted({job["workflow"]["sha256"] if job["workflow"] else _digest(job["generator"]) for job in jobs})),  # what draws: the workflow, or the line of the command
        "rules": _digest([[job["item"], job["rules"]] for job in jobs]),
        "models": _digest(sorted({name for job in jobs for name in job["models"]})),
        "jobs": _digest([_essence(job) for job in jobs]),
        "pixel": _digest([[job["item"], _pixel_of(root, job, memo)] for job in jobs]),
    }


_PARTS_SAY = {
    "recipe": "the recipe",
    "style": "a style",
    "workflow": "the workflow or the command",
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
    A sound made by a command of the project is a kind of its own: the line of the command (its digest) and the duration of the sound.
    A round made before the seconds were recorded for commands has no sample, so its kind is unknown, as it was.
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
            if not isinstance(origin, dict) or not isinstance(origin.get("parameters"), dict):
                continue
            if not isinstance(origin.get("workflow"), dict) and not isinstance(origin.get("generator"), dict):  # drawn by a workflow, or made by a command: nothing else has a time to learn from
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
    if isinstance(job.get("sound"), dict):  # a sound takes its time from how long it is
        length = job["sound"].get("duration")
        size = [length if type(length) in (int, float) else None, None]  # a number, as above: a hand-written round may say a list, which cannot be a key
    return (job["workflow"].get("sha256") if isinstance(job.get("workflow"), dict) else _digest(job["generator"]), *size)  # an origin of a command has no "workflow" at all


def _models_info(root: Path, jobs: "list[dict]", home: "str | Path | None", models_folder: "str | Path | None") -> dict:
    """The models the jobs need, and which of them this machine does not have: {"needed", "missing", "unlisted", "notes"}.

    "unlisted" are models that the workflow loads and keepcool.json does not list, so nothing is known of them here. If the models
    of this machine cannot be looked at (no models folder is known, say), that is a note and "missing" is empty: it is not known.
    """
    needed = list(dict.fromkeys(name for job in jobs for name in job["models"]))
    info: dict = {"needed": needed, "missing": [], "unlisted": [], "notes": []}
    if not needed:
        return info
    if models_folder is None and servers.models_elsewhere(home):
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


def _which_servers(root: Path, recipe: str, jobs: "list[dict]", home: "str | Path | None", models_folder: "str | Path | None") -> "dict | None":
    """For a config that lists servers: which server would take each job now, and why the others would not (servers.describe). None for a config that names one server, whose plan says nothing of it.

    It is what the run would do if it started now, not a promise: the run looks again at every job, and a server that is busy now may not be then. Nothing is started.
    """
    if not servers.configured(home):
        return None
    try:
        return servers.describe(home, root, recipe, jobs, models_folder)
    except (server.ServerError, comfy.ComfyError, formats.FormatError, OSError) as error:
        return {"order": [], "each": [], "unplaced": [], "memory": [], "notes": [f"The servers could not be looked at: {error}"]}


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
    kind: "str | None" = None,
    label: "str | None" = None,
    home: "str | Path | None" = None,
    models_folder: "str | Path | None" = None,
    compare: bool = True,
    version: "str | None" = None,
) -> dict:
    """Plans the drawing of a recipe, writes the plan, and returns it (with "path", and the jobs short: the file has them whole).

    The subjects are those named, or else all of the recipe; the ones that have an approved picture are left out unless
    include_approved. kind is the kind of the round that comes of it ("verdict" if the plan draws nothing but approved pictures again,
    else "choose"). Nothing is asked of a server, but the version of ComfyUI, if one is running.

    If what draws the pictures of the family has changed since the approved ones were drawn (a model file, the workflow, the version
    of ComfyUI), a few approved pictures are drawn again, first, to be shown next to the old ones: they are jobs of the plan like the
    others, counted in its images, and the plan says in "compare" what changed and which pictures. compare=False leaves them out.
    version is the version of ComfyUI to compare, if it is not to be asked of the server that runs. A recipe that is not sound is a
    RecipeError that says everything wrong; nothing to draw is a GenerateError.
    """
    root = _project(project)
    if kind is not None and kind not in formats.ROUND_KINDS:
        raise GenerateError(f'"{kind}" is not a kind of round. The kinds are: {", ".join(formats.ROUND_KINDS)}.')
    label = _text(label, "label")
    found = recipes.describe(root, recipe, subjects, only_missing=not include_approved)
    normal = found["jobs"]
    now, fingerprint_notes = _fingerprinter(root, home, models_folder)
    running = _once(lambda: (version, None) if version is not None else _asked_version(home))  # the version of the server is asked at most once for the whole plan
    by_command = any(job.get("generator") for job in normal)  # a sound made by a command has no model files or workflow to compare, and no server
    proposal, compare_notes = _compare(root, recipe, found["family"], normal, now, running) if compare and not by_command else (None, [])
    again = proposal["jobs"] if proposal else []
    jobs = [*again, *normal]
    if not jobs:
        raise GenerateError("there is nothing to draw: every subject asked for has an approved picture already. Name a subject with --subject, or ask for --all, to draw it again.")
    for job in jobs:
        job["fingerprints"] = {name: sha for name, sha in now(job["models"]).items() if sha}
    names = list(dict.fromkeys(job["subject"] for job in jobs))
    images = len(jobs)
    at_most = images * PASSES_ALLOWED
    parts = _parts(root, jobs)
    info = _models_info(root, jobs, home, models_folder)
    if models_folder is not None:
        info["models_folder"] = str(models_folder)  # the run looks at the model files again, where the plan did
    which = None if by_command else _which_servers(root, recipe, jobs, home, models_folder)  # a command uses no server, so the plan says nothing of them
    document: dict = {
        "id": "",
        "created": formats.timestamp(),
        "recipe": recipe,
        "family": found["family"],
        "kind": kind or ("verdict" if not normal else "choose"),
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
        "notes": [*found["notes"], *compare_notes, *([] if by_command else _rejected_notes(root, found["family"], jobs, now, running)), *fingerprint_notes, *_pixel_notes(root, jobs, home), *_command_notes(root, jobs, home), *(which["notes"] if which else [])],
    }
    if again:
        document["compare"] = {"family": found["family"], "changed": proposal["changed"], "pictures": proposal["pictures"], "most": beforeafter.MOST_PER_RUN}
    if which is not None:
        document["servers"] = which
    if label:
        document["label"] = label
    folder = _make_folder(root, document)
    formats.create(folder / "plan.json", "plan", document)
    return {**{name: value for name, value in document.items() if name != "jobs"}, "jobs": [{"item": job["item"], "subject": job["subject"], "seed": job["seed"], **({"compare": job["compare"]["entry"]} if "compare" in job else {})} for job in jobs], "path": str(folder / "plan.json")}


def _fingerprinter(root: Path, home: "str | Path | None", models_folder: "str | Path | None") -> "tuple[Callable[[list[str]], dict[str, str | None]], list[str]]":
    """A function that says the fingerprints (SHA-256) of the model files named, as this machine has them, and the notes it leaves.

    Each file is looked at once (models.fingerprints uses what the machine remembers while the file is as it was). A file that is not
    here, or that cannot be looked at (the models are on another machine, no models folder is known), has None: its picture says
    nothing of it, and a change of it is not seen.
    """
    memo: "dict[str, str | None]" = {}
    notes: "list[str]" = []
    state = {"usable": not (models_folder is None and servers.models_elsewhere(home))}

    def fingerprints(names: "list[str]") -> "dict[str, str | None]":
        todo = [name for name in dict.fromkeys(names) if name not in memo]
        if todo and state["usable"]:
            try:
                memo.update(models.fingerprints(root, todo, home=home, models_folder=models_folder))
            except models.ModelsError:  # no models folder: _models_info says it
                state["usable"] = False
            except (formats.FormatError, OSError) as error:
                state["usable"] = False
                notes.append(f"The fingerprints of the model files could not be taken, so the pictures do not say them: {error}")
        for name in todo:
            memo.setdefault(name, None)
        return {name: memo[name] for name in names}

    return fingerprints, notes


def _once(function: "Callable[[], Any]") -> "Callable[[], Any]":
    """function, asked at most once: the same answer comes back the next time."""
    memo: list = []

    def once() -> Any:
        if not memo:
            memo.append(function())
        return memo[0]

    return once


def _compare(root: Path, recipe: str, family: str, taken: "list[dict]", now: "Callable[[list[str]], dict[str, str | None]]", running: "Callable[[], tuple[str | None, str | None]]") -> "tuple[dict | None, list[str]]":
    """The approved pictures to draw again because what draws them changed (beforeafter.propose), or None if nothing did, and the notes.

    What cannot be read (the registry, an approved picture) is a note and not a failure: the plan is made without them.
    """
    try:
        found = beforeafter.propose(root, recipe, family, taken, now, running)
    except (recipes.RecipeError, formats.FormatError, OSError) as error:
        return None, [f"The approved pictures could not be compared with what draws now, so none is drawn again: {error}"]
    return (found if found["jobs"] else None), found["notes"]


def _rejected_notes(root: Path, family: str, jobs: "list[dict]", now: "Callable[[list[str]], dict[str, str | None]]", running: "Callable[[], tuple[str | None, str | None]]") -> "list[str]":
    """The warnings for a combination that a person rejected after it was shown next to the approved pictures (beforeafter.rejected_notes). The plan is made all the same.

    What cannot be read (combinations.json) is a note and not a failure.
    """
    try:
        return beforeafter.rejected_notes(root, family, jobs, now, running)
    except (formats.FormatError, OSError) as error:
        return [f"What was decided about earlier changes could not be read, so a rejected combination is not warned of: {error}"]


def _asked_version(home: "str | Path | None") -> "tuple[str | None, str | None]":
    """The version of the ComfyUI that runs and answers, and why it could not be had if it could not (the server is not running, something else answers there, the tunnel is closed)."""
    try:
        if servers.configured(home):
            found = servers.first_running(home)
            if found is None:
                return None, "no server of the list answers"
            client = found
        elif remote.in_use(home):
            tunnel = remote.status(home)["tunnel"]
            if not tunnel["answers"]:
                return None, "the tunnel to the other machine does not answer"
            client = comfy.Comfy(tunnel["address"])
        else:
            client = server.ensure(home, start_it=False)[0]
        return client.version().version, None
    except (server.ServerError, comfy.ComfyError, formats.FormatError, OSError) as error:
        return None, str(error).strip()


def _pixel_notes(root: Path, jobs: "list[dict]", home: "str | Path | None") -> "list[str]":
    """What a person should know before saying yes: the chain is on for this recipe, and cannot run on this machine yet."""
    memo: dict = {}
    if any(_pixel_of(root, job, memo) for job in jobs) and pixel.in_use(home) is None:
        return [_NO_PIXEL_ENVIRONMENT + " Until then each picture goes into the round as it is drawn, and python kc.py pixel again makes them small afterwards."]
    return []


#: The words for a recipe that has the pixel art chain on, on a machine that has no environment for it.
_NO_PIXEL_ENVIRONMENT = "pixel art is on for this recipe and its environment is not set up: run python kc.py pixel setup (it says what it would install and how much, and installs nothing without a yes)."


def _command_notes(root: Path, jobs: "list[dict]", home: "str | Path | None") -> "list[str]":
    """What a person should know before saying yes to sounds that a command makes: which line it runs, and that it is not approved on this machine yet, if it is not."""
    notes = []
    for generator in {_digest(job["generator"]): job["generator"] for job in jobs if job.get("generator")}.values():
        line = " ".join(generator["run"])
        notes.append(f'The sounds are made by the command "{generator["command"]}" ({line}), run once for each sound.')
        if not trust.is_approved(root, {"run": generator["run"], "cwd": generator["cwd"]}, Path(home) if home is not None else None):
            notes.append(f'The command "{generator["command"]}" is not approved on this machine, so the run would not start it: approve it with python -m keepcool.trust ask --project <project> --name {generator["command"]} (it shows the whole line, and nothing runs before a person says yes).')
    return notes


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
        again = [job["compare"]["entry"] for job in document["jobs"] if "compare" in job]
        drawn = list(dict.fromkeys(job["subject"] for job in document["jobs"] if "compare" not in job))
        jobs = beforeafter.jobs_for(root, document["recipe"], again) if again else []  # first, as in the plan
        jobs += _fresh(root, document["recipe"], drawn) if drawn else []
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


def _with_fingerprints(root: Path, jobs: "list[dict]", document: dict, home: "str | Path | None") -> "list[dict]":
    """The jobs as they would be made now, with the fingerprints of their model files as the files are now, which is what the origin of a picture says.

    The files are looked at again here (what this machine remembers makes that cheap). A file that is not the one the plan was made with is a plan that
    is not true any more: GenerateError, which says which file. A file that cannot be looked at now keeps what the plan said of it.
    """
    said = {job["item"]: job.get("fingerprints") or {} for job in document["jobs"]}
    folder = (document["models"] or {}).get("models_folder")
    now, _ = _fingerprinter(root, home, folder)
    changed: "list[str]" = []
    for job in jobs:
        found = now(job["models"])
        for name, sha in found.items():
            if sha and said.get(job["item"], {}).get(name) not in (None, sha) and name not in changed:
                changed.append(name)
        kept = {name: found.get(name) or sha for name, sha in said.get(job["item"], {}).items()}
        job["fingerprints"] = {**{name: sha for name, sha in found.items() if sha}, **kept} if said.get(job["item"]) else {name: sha for name, sha in found.items() if sha}
    if changed:
        raise GenerateError(f"the plan {document['id']} is not what would be drawn now: the model file{'s' if len(changed) > 1 else ''} {', '.join(changed)} {'are' if len(changed) > 1 else 'is'} not the one that the plan was made with. A yes covers exactly what was shown, so make a new plan and show it again.")
    return jobs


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
                raise GenerateError(f"the state of the plan {plan_id} (its state.json) names a client that is not the plan's: its jobs are not believed. Nothing was sent to the server. Make a new plan.")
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
    """How many pictures a pass takes from the yes: all of its items, or, if it was given up, those that were settled and those whose job was sent and is not surely out."""
    if one["state"] == "abandoned":
        return sum(1 for each in one["items"] if each["state"] in ("done", "failed") or each.get("job"))
    return len(one["items"])


def _sent(state: dict) -> "list[dict]":
    """Every job that was ever sent for the plan, as the state lists them: the "pass" and the "item" it was for, its number ("job"), and, once it is sure that it made nothing, why ("out").
    "cut" (true) marks an entry that is out because a stop came while it was being sent and the server did not have it a moment later: the next run looks for it again (late).

    This list is what a yes is counted by. An entry is written before its job is sent, and none is ever taken away. It is made whole here
    from what the items say: a state of before this list has no entries, so its items are counted (the jobs they have, and how often they were tried),
    and an item that has a job, or a picture, always has an entry that is not out.
    """
    old = "sent" not in state
    sent = state.setdefault("sent", [])
    live = {(entry["pass"], entry["item"]) for entry in sent if "out" not in entry}
    for one in state["passes"]:
        for each in one["items"]:
            has_one = bool(each.get("job")) or each["state"] in ("done", "queued")
            tried = each.get("attempts")
            if old and type(tried) is int:
                sent += [{"pass": one["number"], "item": each["item"], "job": "", "out": "it was counted from a state that did not list its jobs"} for _ in range(min(tried, 1000) - has_one)]
            if has_one and (one["number"], each["item"]) not in live:
                sent.append({"pass": one["number"], "item": each["item"], "job": each.get("job", ""), **({"server": each["server"]} if each.get("server") else {})})
    return sent


def _live(sent: "list[dict]", one: dict, each: dict) -> "dict | None":
    """The job of an item of a pass that may have made its picture, or may make it still: one that was sent and is not surely out."""
    return next((entry for entry in sent if entry["pass"] == one["number"] and entry["item"] == each["item"] and "out" not in entry), None)


def _used(state: dict) -> int:
    """How many pictures of what the plan allows are taken: for each pass what it was made for, or the jobs that were sent for it if those are more."""
    sent = _sent(state)
    return sum(max(_committed(one), sum(1 for entry in sent if entry["pass"] == one["number"])) for one in state["passes"])


#: What a run says when the claim in the state file is another run's: it sends nothing more and writes nothing more.
_TAKEN_OVER = "another run of this plan took over from this one (the claim in its state.json is not this run's: it may be on another machine that has the same project folder), so this one sends nothing more and writes nothing more. What was made is kept: run the same command again when the other run is over."


def _latest(state_path: Path, state: dict) -> bool:
    """With the lock of the state file held: whether the claim in the file is this run's. If it is, the jobs that the file lists and this run does not have are added to its list, which only ever grows.

    A claim that is another run's means that the process number of the claim meant nothing to that run (it is on another machine, or the system of the project is another one),
    so two runs went on together: the one that does not hold the claim must not write the state, or send, any more.
    """
    try:
        there = formats.read(state_path, "run")
    except FileNotFoundError:
        return True
    if (there.get("runner") or {}).get("token") != (state.get("runner") or {}).get("token"):
        return False
    mine = _sent(state)
    have: "dict[tuple, int]" = {}
    for entry in mine:
        have[(entry["pass"], entry["item"])] = have.get((entry["pass"], entry["item"]), 0) + 1
    theirs: "dict[tuple, list[dict]]" = {}
    for entry in there.get("sent", []):
        theirs.setdefault((entry["pass"], entry["item"]), []).append(entry)
    for key, entries in theirs.items():
        mine += _copy(entries[have.get(key, 0):])
    return True


def _store(root: Path, state_path: Path, state: dict, quiet: bool = False) -> bool:
    """Writes the state of a run, with the lock of its file held, if the claim in the file is this run's: True. If it is not, _Stopped, or with quiet nothing is written and False."""
    try:
        with locks.alone(state_path):
            if not _latest(state_path, state):
                if quiet:
                    return False
                raise _Stopped(_TAKEN_OVER)
            _put(root, state_path, "run", state)
            return True
    except locks.Busy as error:
        if quiet:
            return False
        raise _Stopped(str(error)) from None


def _not_had(one: dict) -> "list[dict]":
    """The items of a pass whose job was sent, may have made the picture, and could not be had."""
    return [each for each in one.get("items", []) if each["state"] == "failed" and each.get("job")]



# Drawing


#: What is said of a picture whose job the server does not know any more. It may have been made, so it is never drawn again for the same yes.
_NOWHERE = "the job of this picture is neither in the queue nor in the history of ComfyUI, which was probably restarted (or its queue or history was cleared). The picture may have been made before that, so nothing is sent again for it: it may be in the output folder of the server. A new plan draws it again after a new yes."


class _Painter:
    """One pass of a run, being drawn: the jobs one at a time, the state kept after each, the pictures fetched into the folder of the pass."""

    pool: "servers.Pool | None" = None  # set by __init__ when the machine config lists servers

    def __init__(self, root: Path, folder: Path, state: dict, state_path: Path, one: dict, client: "comfy.Comfy | None", round_name: str, home: "str | Path | None", say: "Callable[[str], None]", pause_s: float, at_most: int = 0, pool: "servers.Pool | None" = None) -> None:
        self.root, self.folder, self.state, self.state_path, self.one = root, folder, state, state_path, one
        self.client, self.round_name, self.home, self.say, self.pause_s = client, round_name, home, say, pause_s
        self.pool = pool  # the servers of the list, when the machine config has one: each job is sent to the first that can take it, and to the next if that one goes away
        self.current: "str | None" = None  # the name of the server of the list that self.client is
        self.reopened: "dict[str, int]" = {}  # how many times the tunnel to each server on another machine was opened again, for a tunnel that failed while its server went on
        self.versions: "dict[str, str]" = {}  # the version of ComfyUI of each server of the list used, so that each picture says the one that drew it
        self.jobs = {job["item"]: job for job in one["jobs"]}
        self.workflows: "dict[str, dict]" = {}
        self.at_most = at_most  # the most jobs that may ever be sent for the plan: with none given, none
        self.version: "str | None" = None
        self.locked = False  # reserve holds the lock of the state file
        self.kept: "dict[str, bool]" = {}  # whether each server answered a sending of this run with the number that was sent (see honours)
        self.unread: "comfy.ComfyError | None" = None  # why the history of the server could not be looked through, the last time it could not (under_another_number)
        self.warned = False  # whether this run said that a cut job could only be looked for among the newest entries of the server (late)
        self.ended: "str | None" = None  # how the history says that a job ended badly, after ended_badly
        self.cut: "dict | None" = None  # the item whose job was being sent when a stop came (send): cancel() looks whether the server got it

    def save(self) -> None:
        """Writes the state, if the claim in the file is still this run's (see _latest): _Stopped if it is not."""
        if self.locked:  # reserve holds the lock of the file already, and a lock is not taken twice
            if not _latest(self.state_path, self.state):
                raise _Stopped(_TAKEN_OVER)
            _put(self.root, self.state_path, "run", self.state)
            return
        _store(self.root, self.state_path, self.state)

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
        self.version = None
        if self.client is None and self.pool is None:  # a pass that only puts a picture that was fetched in its round: there is nothing to draw
            return
        if self.client is not None:
            with contextlib.suppress(comfy.ComfyError):
                self.version = self.client.version().version
        items = self.one["items"]
        todo = [each for each in items if each["state"] in ("waiting", "queued") or (each["state"] == "failed" and self.one.get("retry"))]
        for place, each in enumerate(todo):
            if each["state"] == "failed":
                if each.get("job") and self.still_nowhere(each):
                    continue
                each.update(state="queued" if each.get("job") else "waiting")
                for name in ("reason", "freed", "over"):
                    each.pop(name, None)
            self.make(each)
            if self.pause_s > 0 and place < len(todo) - 1:
                self.say(f"waiting {self.pause_s:g} seconds before the next picture")
                time.sleep(self.pause_s)

    def still_nowhere(self, each: dict) -> bool:
        """Whether a job that was told as not had is still neither in the queue nor in the history, both of which could be read: then one look is enough, and it stays not had."""
        self.use(each)
        try:
            nowhere = self.client._where(each["job"])[0] is None and not self.adopt(each)
        except comfy.ComfyError:
            return False
        if nowhere:
            self.not_had(each, _NOWHERE)
        return nowhere

    def make(self, each: dict) -> None:
        """Draws the picture of an item, or looks for the job that was sent for it. An item that has a job is never sent again, unless it is sure that the job made nothing (out)."""
        job = self.jobs[each["item"]]
        if not each.get("job") and (live := _live(_sent(self.state), self.one, each)) is not None:  # the list of what was sent knows better than the item: that job is looked for, on the server the list names
            each.update(state="queued", job=live["job"] or "unknown", **({"server": live["server"]} if live.get("server") else {}))
            self.save()
        elif not each.get("job"):
            self.late(each)
        self.use(each)
        resumed = bool(each.get("job"))
        looks, dropped = 0, False
        while True:
            try:
                if not each.get("job"):
                    if self.pool is not None and not self.pick(job, each):
                        return
                    self.room()
                    self.card()
                    resumed = self.adopt(each)
                    if not resumed and not self.send(job, each):
                        return
                self.client.wait(each["job"])
                self.collect(each, None if resumed else round(time.time() - each["submitted"], 2))
                return
            except _Gone as gone:
                if how := self.fail_over(each, job, gone):
                    resumed = resumed and how == "again"
                    continue
                raise
            except comfy.Failed as failure:
                self.out(each, str(failure))
                if failure.out_of_memory and not each.get("freed"):
                    each["freed"] = True
                    self.free()
                    continue
                self.fail(each, str(failure))
                return
            except comfy.Interrupted as interrupted:
                ours = bool(each.get("taken_out"))
                self.out(each, str(interrupted))
                if ours:  # an earlier run stopped it itself, and did not wait to see it stop
                    continue
                self.fail(each, str(interrupted))
                return
            except comfy.Lost:
                with contextlib.suppress(comfy.ComfyError):
                    if self.adopt(each):
                        continue
                self.not_had(each, _NOWHERE)
                return
            except comfy.Refused as refused:
                self.fail(each, str(refused))
                return
            except comfy.Unreachable as gone:
                if self.pool is not None and not self.answers() and (how := self.fail_over(each, job, gone)):
                    resumed = resumed and how == "again"
                    continue
                if not each.get("job") or not self.answers():
                    self.save()
                    raise _Stopped(str(gone)) from None
                if not dropped:  # the server answers, so it is only this that gets no answer: once more, and then the job counts as one that cannot be followed
                    dropped = True
                    continue
                self.settle(each, gone, sure=not resumed)
                return
            except (comfy.ComfyError, recipes.RecipeError) as error:
                if each.get("job"):  # the job goes on at the server whatever it answered: look again, and take it out before calling it failed
                    if looks < MOST_LOOKS:
                        looks += 1
                        self.say(f"the server could not be asked about {each['item']} ({error}): looking again")
                        time.sleep(LOOK_AGAIN_S)
                        continue
                    self.settle(each, error, sure=not resumed)
                    return
                self.fail(each, str(error))
                return

    def use(self, each: dict) -> None:
        """With a list of servers, makes the server that has the job of an item the one that is asked about it: the one it was sent to, or the first of the list for a job of before the list.

        The server it was sent to is the one the item names, or else the one that the list of what was sent names for that job: a run of before wrote the job in the
        item a moment before its server, and a stop between the two left an item that does not name it.
        """
        if self.pool is None or not each.get("job"):
            return
        name = each.get("server") or next((entry["server"] for entry in _sent(self.state) if entry["job"] == each["job"] and entry.get("server")), None)
        name = name or self.pool.before_name()  # a job with no server was sent before the list, to the server that the config named then, whatever the order is now
        client = self.pool.client_of(name)
        if client is None:
            if name is None:
                raise _Stopped(f'the job of {each["item"]} was sent before the list of servers, to the server that the config named then, and the list does not say which that is. Put that server back with python kc.py servers add NAME --before (and its --address or --host), and run the same command again: it looks for the job there first.')
            raise _Stopped(f'the job of {each["item"]} was sent to the server "{name}", which is not in the list of servers now. Put it back (python kc.py servers add {name} with its --address or --host) and run the same command again: it looks for the job there first.')
        self.client, self.current = client, name

    def take(self, chosen: "servers.Chosen") -> None:
        """Makes the server that a job is given to the one of this painter, and remembers the servers that this run started and the version of each."""
        assert self.pool is not None
        name = chosen.member.name
        self.client, self.current = chosen.client, name
        if name not in self.versions:
            with contextlib.suppress(comfy.ComfyError):
                self.versions[name] = chosen.client.version().version
        if self.version is None:
            self.version = self.versions.get(name)
        if self.pool.started and any(self.one.get("servers", {}).get(started) != info for started, info in self.pool.started.items()):
            self.one["servers"] = {**self.one.get("servers", {}), **_copy(self.pool.started)}  # added to what an earlier run of this pass started: those are stopped too
            self.save()

    def pick(self, job: dict, each: dict) -> bool:
        """Gives the job of an item to the first server of the list that can take it now. False if none ever can (the item fails, and says why); _Stopped if none can now."""
        assert self.pool is not None
        try:
            self.take(self.pool.choose(self.pool.need_for(job)))
        except servers.NoServer as error:
            if error.permanent:
                self.fail(each, str(error))
                return False
            self.save()
            raise _Stopped(str(error)) from None
        return True

    def reopen_tunnel(self, each: dict, sent: bool = False) -> bool:
        """Only the tunnel to a server on another machine failed, and its server goes on: asks the other machine over ssh whether ComfyUI runs there, and if it does opens the tunnel again (a few times in a run).

        True: the tunnel is open again, and a job that was sent there is waited for. False: the server is not on another machine, the other machine says that ComfyUI does not run there (or cannot be asked), or ComfyUI runs there
        but the tunnel cannot be had and nothing was sent for the item: the server is passed over. _Stopped: ComfyUI runs there but the tunnel cannot be had again (or was lost too often) and a job was sent for the item:
        it may be running or done, so it is never given up or sent again. sent: a job may have been sent there for the item although the item has no number now (the one
        that a stopped run was sending, see late), which counts as one that was sent.
        """
        one = self.pool.find(self.current) if self.pool is not None else None
        if one is None or one.remote is None:
            return False
        try:
            there = remote._kc(one.remote, ["comfy", "status"])
        except (server.ServerError, formats.FormatError, OSError):  # RemoteError is a ServerError
            return False
        if not (isinstance(there, dict) and there.get("running") is True):
            return False
        why = f"it was lost {MOST_REOPENS} times in this run" if self.reopened.get(one.name, 0) >= MOST_REOPENS else None
        if why is None:
            self.reopened[one.name] = self.reopened.get(one.name, 0) + 1
            try:
                remote._open_tunnel(server._home(self.home), one.remote, REOPEN_WAIT_S, 1.0)
            except (server.ServerError, formats.FormatError, OSError) as error:
                why = f"it could not be opened again: {str(error)[:200]}"
        if why is None:
            self.say(f"the tunnel to the server {one.name} was lost and ComfyUI goes on running there: the tunnel is open again")
            if self.answers():
                return True
            why = "it is open but ComfyUI does not answer through it"
        if not (each.get("job") or sent):  # nothing was sent for it: it can go to another server
            return False
        self.save()
        raise _Stopped(f"the tunnel to the server {one.name} is lost and {why}, but the other machine says that ComfyUI goes on running there, so the job of {each['item']} may be running or done: it is kept, and nothing is sent again for it. Run the same command again once the tunnel can be had (python kc.py servers start {one.name} opens it): it looks for that job first.")

    def fail_over(self, each: dict, job: dict, why: Exception, sent: bool = False) -> "str | None":
        """The server of the job does not answer. "again" if only its tunnel failed and is open again: go on as before. "moved" if another server of the list can take the job:
        the job that was sent there (it cannot be had from a server that is gone) is given up, with the reason, and is sent again, with the same seed and workflow, to that one.
        None if there is none: the run stops, and the job is looked for again at the next run. sent: as for reopen_tunnel."""
        if self.pool is None or self.current is None:
            return None
        if self.reopen_tunnel(each, sent):
            return "again"
        name = self.current
        self.pool.mark_down(name, f"it stopped answering during this run ({str(why)[:200]})")
        try:
            self.take(self.pool.choose(self.pool.need_for(job)))
        except servers.NoServer:
            return None
        if each.get("job"):
            self.out(each, f"the server {name} stopped answering, so this job is sent again, with the same seed and workflow, to {self.current}")
        self.say(f"the server {name} stopped answering: {each['item']} goes to {self.current}")
        return "moved"

    def settle(self, each: dict, error: Exception, sure: bool) -> None:
        """A job that cannot be followed, after looking again: fails the item if the job certainly ended badly or is out of the queue (it may be sent again), otherwise leaves it as sent, with its job number, and stops the run.

        A job that is found nowhere (the queue could be read, the history could not) counts as one run in a row of that; MOST_UNSURE_RUNS of them tell the picture as not had, and the run goes on with the others.
        What could not be read is said. A run that could not read the queue counts for nothing.
        """
        found = self.look_for(each, sure)
        if found == "out":
            self.out(each, self.ended or str(error))
            self.fail(each, self.ended or str(error))
            return
        item = each["item"]
        if found == "gone":
            each["unsure"] = each.get("unsure", 0) + 1
            if each["unsure"] >= MOST_UNSURE_RUNS:
                self.not_had(each, f"the job of this picture was found {MOST_UNSURE_RUNS} runs in a row neither in the queue of the server nor in a history that could be read ({error}), so nobody can tell whether it ended well. It is told as lost, and nothing is sent again for it, so as not to draw it twice for one yes. Every later run of this plan looks for that job first; if the picture is still wanted and the server never has it, a new plan draws it again after a new yes.")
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
        """Where the job of an item is, when it could not be followed: "out" (it was taken out of the queue, or the history says that it ended badly, and then self.ended says how), "gone" (the queue could be read and has no such job, and the history says nothing), "well" (the history says that it ended well), or "unread" (the queue could not be read, or the job is there and could not be taken out).

        Only "out" frees the item to be sent again: a job that is no longer in the queue and that no readable history speaks of may have ended well in the meantime. sure: this run sent the job just now.
        """
        self.ended = None
        ours = sure or self.is_ours(each)
        if ours is None:
            return "unread"
        if ours:
            try:
                taken = self.take_out(each)
            except comfy.ComfyError:
                return "unread"
            if taken is not None:
                return "out" if taken else "unread"
        try:
            self.client.wait(each["job"], timeout_s=0, poll_s=0)  # the job is not in the queue: this is one look at the history (and at the queue, once more), no waiting
        except (comfy.Failed, comfy.Interrupted) as failure:
            self.ended = str(failure)
            return "out"
        except comfy.ComfyError:
            return "gone"
        return "well"

    def take_out(self, each: dict) -> "bool | None":
        """Takes the job of an item out of the server: True if it surely made nothing, False if it may have, None if it was not in the queue. ComfyError if the server cannot be asked.

        That the server was told to stop it is not enough: it may have ended well just before, so it is looked for afterwards. A job that waited must be nowhere, and one that ran must be told by the history as stopped, which takes a moment.
        """
        done = self.client.cancel(each["job"])
        if done == comfy.NOT_QUEUED:
            return None
        if done == comfy.LEFT_ALONE:
            return False
        each["taken_out"] = done
        self.save()
        give_up = time.monotonic() + STOP_WAIT_S
        for tried in range(STOP_LOOKS):
            if tried:
                if time.monotonic() > give_up:
                    break
                time.sleep(STOP_LOOK_S)
            where, entry = self.client._where(each["job"])
            if where is None:
                return done == comfy.REMOVED
            if where == "done":
                try:
                    self.client._outcome(each["job"], entry)
                except (comfy.Failed, comfy.Interrupted) as ended:
                    self.ended = str(ended)
                    return True
                return False
        return False

    def is_ours(self, each: dict) -> "bool | None":
        """Whether the server has a job with this id that this plan sent for this item: the id in a state file is not enough to touch a job. None if the queue could not be read."""
        try:
            queue = self.client.queue()
        except comfy.ComfyError:
            return None
        return any(there.id == each["job"] and there.ours and there.item == each["item"] for there in (*queue.running, *queue.pending))

    def answers(self) -> bool:
        """Whether the server answers when it is asked for its queue, whatever it says."""
        try:
            self.client.queue()
        except comfy.Unreachable:
            return False
        except comfy.ComfyError:
            pass
        return True

    def out(self, each: dict, how: str, cut: bool = False) -> None:
        """The job of an item surely made nothing: the server says that it ended badly, that it was stopped or that it did not accept it, or it never went out. Only here an item loses the number of its job, and may be sent again.

        cut: the job was being sent when the run was stopped and the server did not have it a moment later, so it is told as out on that look alone (see late).
        """
        if (live := _live(_sent(self.state), self.one, each)) is not None:
            live["out"] = how[:300] or "it made nothing"
            if cut:
                live["cut"] = True
        for name in ("job", "submitted", "unsure", "taken_out"):
            each.pop(name, None)
        each["state"] = "waiting"
        self.save()

    def room(self) -> None:
        """Waits until fewer than MOST_WAITING of our jobs are waiting in the queue."""
        while True:
            try:
                waiting = [job for job in self.client.queue().pending if job.ours]
            except comfy.Unreachable as gone:
                raise _Gone(str(gone)) from None
            if len(waiting) < MOST_WAITING:
                return
            time.sleep(ROOM_POLL_S)

    def card(self) -> None:
        """Waits while the card is busy by the limits of the machine config; stops the run if it stays busy."""
        if self.pool is not None:  # the servers of the list are told apart by how busy they are, which was looked at when the job was given to one
            return
        if remote.in_use(self.home):  # the card that server.load would look at is the one of this machine, not the one that draws
            return
        done = server.wait_until_free(self.home, say=self.say)
        if not done["free"]:
            raise _Stopped(f"the graphics card stayed busy for {done['waited_s']:g} seconds: {done['why']}")

    def adopt(self, each: dict, cut: "dict | None" = None) -> bool:
        """Takes the job that the server has in its queue for this item, under a number that the state does not know: sent by a run that was killed, or kept by a server that gives its own numbers. True if there is one.

        cut: the entry of the job that a stopped run was sending (see late), whose place a job that is found takes.
        """
        sent = _sent(self.state)
        known = {entry["job"] for entry in sent}
        for there in (*(queue := self.client.queue()).running, *queue.pending):
            if there.ours and there.round == self.round_name and there.item == each["item"] and there.id not in known:
                self.found(sent, each, there.id, cut)
                return True
        return False

    def found(self, sent: "list[dict]", each: dict, job: str, cut: "dict | None") -> None:
        """Makes a job that the server has under a number that the state does not know the job of an item. It takes the place of the number in the list that may
        still make the picture, or of the one that was cut (see late), so that the yes is counted once; with neither, it is written in the list."""
        live = cut if cut is not None else _live(sent, self.one, each)
        if live is None:
            sent.append({"pass": self.one["number"], "item": each["item"], "job": job})
        else:
            live["job"] = job
            for name in ("out", "cut"):
                live.pop(name, None)
        each.update(state="queued", job=job)
        self.save()

    def reserve(self, each: dict) -> "str | None":
        """Writes in the state, before a job is sent, the number it will have and that it was sent. None if the yes does not cover one more job, and then the item is told so.

        This is where a yes is counted, and the only place: the jobs ever sent for the plan never go over what the plan says at most, and a pass never has
        more than one job for an item that is not surely out. So a first pass never draws more than the pictures that were said yes to.
        """
        try:
            with locks.alone(self.state_path):
                self.locked = True
                if not _latest(self.state_path, self.state):
                    raise _Stopped(_TAKEN_OVER)
                sent = _sent(self.state)
                if len(sent) >= self.at_most:
                    each["over"] = True
                    self.fail(each, f"it was not sent: {len(sent)} jobs were sent for this plan already, with those that failed, and {self.at_most} is the most that the yes covers. A new plan draws it after a new yes.")
                    return None
                if _live(sent, self.one, each) is not None:
                    raise GenerateError(f"a job was sent for {each['item']} already, and it may have made the picture: nothing was sent.")
                number = str(uuid.uuid4())
                on = {"server": self.current, **({"version": self.versions[self.current]} if self.current in self.versions else {})} if self.pool is not None and self.current else {}  # which server makes the picture, and with which version of ComfyUI
                # The item first, with its server in the same step: a stop before the list has the number leaves an item with a number that the list does not have, which _sent and cancel() count as sent, on the server it names.
                each.update(state="queued", job=number, submitted=time.time(), attempts=each.get("attempts", 0) + 1, **on)
                sent.append({"pass": self.one["number"], "item": each["item"], "job": number, **({"server": self.current} if on else {})})
                self.save()
                return number
        except locks.Busy as error:
            raise _Stopped(str(error)) from None
        finally:
            self.locked = False

    def send(self, job: dict, each: dict) -> bool:
        """Sends the job of an item, once: nothing else sends one. False if the yes does not cover it. Whatever goes wrong afterwards, the item has the number of the job, unless it is sure that the job did not get there.

        A stop (Ctrl-C or SIGTERM) between the writing of the number and the answer of the server leaves the item in self.cut: the job may not have gone out at all, and cancel() looks.
        """
        filled = recipes.fill(self.workflow_of(job), job)
        try:
            number = self.reserve(each)
            if number is None:
                return False
            answered = self.client.submit(filled, round=self.round_name, project=self.root, item=job["item"], job=number, once=True)
        except KeyboardInterrupt:
            self.cut = each
            raise
        except comfy.Refused as refused:
            self.out(each, str(refused))
            raise
        except comfy.NotSent as gone:
            self.out(each, str(gone))
            raise _Gone(str(gone)) from None
        except comfy.Rejected as rejected:  # a 4xx answer: the job was not accepted, whatever the server may say of why, and that picture fails
            self.out(each, str(rejected))
            self.fail(each, str(rejected))
            return False
        except comfy.ServerFault as fault:  # a 5xx answer may come after the job was queued: it is looked for once, and followed if it is there
            return self.after_a_fault(each, number, fault)
        name = self.server_name()
        self.kept[name] = answered == number
        notes = self.state.get("honours")
        notes = notes if isinstance(notes, dict) else {}  # a list, of a state of before, names servers with no version: it is not trusted, and is written again as an object
        version = self.versions.get(name) if self.pool is not None else self.version
        noted = {**notes, name: version} if answered == number and version else {one: then for one, then in notes.items() if one != name}
        changed = noted != self.state.get("honours", {})
        if changed:  # remembered, with the version of ComfyUI, for the runs after this one, which look for a job that a stopped run was sending (late)
            self.state["honours"] = noted
        # The contrary is remembered too, with the version: a server that answered under another number than the one sent (a gateway that rebuilds the request
        # without the number, a fork that reports the version of the ComfyUI it was made from) must not be trusted by that version in the runs after this one.
        ignored = self.state.get("ignores")
        ignored = ignored if isinstance(ignored, dict) else {}
        kept = {one: then for one, then in ignored.items() if one != name}
        if answered == number:
            wrong = kept
        elif version:
            wrong = {**kept, name: version}
        else:  # the version could not be read just now: what an earlier run noted is left as it is
            wrong = ignored
        if wrong != ignored:
            if wrong or "ignores" in self.state:
                self.state["ignores"] = wrong
            changed = True
        if answered != number and (live := _live(_sent(self.state), self.one, each)) is not None:
            live["job"] = each["job"] = answered
            changed = True
        if changed:
            self.save()
        return True

    def server_name(self) -> str:
        """The server of self.client, as the state names it: by its name in the list, or by its address on a machine with no list."""
        return self.current if self.pool is not None and self.current else self.client.address

    def honours(self, remembered: bool = False) -> bool:
        """Whether the server of self.client keeps the number of a job that is sent to it, as its answers in this run showed.

        An older ComfyUI gives a job an id of its own, which a run that lost the answer does not know: there a job is also looked for by its round and item
        (under_another_number). The servers of a list are told apart: one that keeps the number says nothing of the others. What this run saw comes first: a
        sending that was answered under another number than the one sent settles it, whatever the version says. With no sending answered yet, the version of
        ComfyUI that this run read from the server decides when it is one that keeps the numbers (comfy.keeps_prompt_ids), so that the very first sending of a
        plan, or the first after an update, needs no earlier run to have shown it. That reading is this run's own answer from the server in question (it is
        read when the server is chosen and again when it is started), so it is not stale as a note of an earlier run may be, and it is used without asking
        again: a stop must not wait for one more question. remembered: when neither of those settles it, what the state remembers of the runs before counts
        too, but only if the server has the same version of ComfyUI now: another server may be at the same address since (a server on this machine and the
        tunnel to one on another machine can have the same one) or under the same name.

        Two limits of "ignores", accepted: it lives in the state of one plan, so a new plan starts without it and trusts the version until a sending of that plan is
        answered under another number; and it holds only at an equal version, so a gateway in front of a ComfyUI that was updated is trusted by its version again
        until its first answer under another number.
        """
        name = self.server_name()
        if name in self.kept:
            return self.kept[name]
        version = self.version_now() if remembered else self.read_version()  # looking for a job that a stopped run was sending (late) may ask the server, a stop does not
        ignores = self.state.get("ignores")
        if version is not None and isinstance(ignores, dict) and ignores.get(name) == version:
            return False  # an earlier run saw this server, at this version, answer under another number: its version says nothing (send); at another version it is asked again
        if comfy.keeps_prompt_ids(version):
            return True
        notes = self.state.get("honours")
        then = notes.get(name) if remembered and isinstance(notes, dict) else None
        return then is not None and then == version

    def read_version(self) -> "str | None":
        """The version of ComfyUI of the server of self.client, as this run read it when it chose or started that server; None if it has not (and nothing is asked)."""
        return self.versions.get(self.current) if self.pool is not None and self.current else self.version

    def version_now(self) -> "str | None":
        """The version of ComfyUI of the server of self.client, as this run read it, or as it says now; None if it cannot be had.

        With a list of servers a job that a stopped run was sending is looked for before any server is chosen for a job (use() only points at the server it was sent to),
        so this run has not read that server's version yet: what is asked is kept, as take() keeps it.
        """
        known = self.read_version()
        if known is None:
            with contextlib.suppress(comfy.ComfyError):
                known = self.client.version().version
            if known is not None and self.pool is not None and self.current:
                self.versions[self.current] = known
        return known

    def after_a_fault(self, each: dict, number: str, fault: "comfy.ServerFault") -> bool:
        """The server answered the sending with an error that does not say whether the job was queued: the queue and the history are looked at once.

        True if the job is there (it is followed). If both could be read and it is in neither, it was not accepted: it is out and that picture fails, the run goes on.
        If they could not be read, nobody can tell: the picture stays as not had, with its number, and the run stops with the true status, sending nothing more.
        If the server says that it does not have the number and only its history cannot be read (too long, say), the picture fails as not accepted, and the
        job is marked cut: a later run asks for that number once more before it sends the picture again (late).
        """
        self.unread = None
        there = self.client.has(number)
        if there is False and not self.honours():
            there = self.under_another_number(each, unread=False)
        if there:
            self.say(f"{each['item']}: ComfyUI answered the sending with status {fault.status}, but it has the job: it is followed, not sent again")
            return True
        if there is None:
            why = f"{fault} The queue and the history of the server could not be read afterwards, so nobody can tell whether the job of {each['item']} was queued. Nothing was sent again for it, and nothing more is sent in this run: run the same command again, which looks for it first."
            self.not_had(each, why)
            raise _Stopped(why)
        if self.unread is not None:
            why = f"{fault} The server does not have the job under its number, and its history could not be read ({str(self.unread)[:150]}): a later run looks for it once more before it sends it again."
            self.out(each, why, cut=True)
            self.fail(each, why)
            return False
        why = f"{fault} The job is in neither the queue nor the history of the server, so it was not accepted."
        self.out(each, why)
        self.fail(each, why)
        return False

    def under_another_number(self, each: dict, cut: "dict | None" = None, unread: "bool | None" = None) -> "bool | None":
        """For a server that may not honour the number of a job: whether it has a job of this item, waiting, running or ended (among the newest entries of its
        history, Comfy.finished), under a number that the state does not know; it is taken over. None if that could not be looked at (self.unread says why).

        cut: the entry of the job that a stopped run was sending (see late), whose place a job that is found takes. unread: what is answered when the queue
        could be read and the history could not, by a server that answers (self.unread says why): None, nobody can tell; False, for a caller that has the
        server's word that the job is not under its number, and leaves the rest to the next run (cancel, after_a_fault).
        """
        try:
            if self.adopt(each, cut):
                return True
        except comfy.ComfyError as error:
            self.unread = error
            return None
        sent = _sent(self.state)
        known = {entry["job"] for entry in sent}
        try:
            jobs = self.client.finished(self.round_name, each["item"])
        except comfy.Unreachable as error:  # the server went away: nothing is said of the job
            self.unread = error
            return None
        except comfy.ComfyError as error:
            self.unread = error
            return unread
        for job in jobs:  # every job of the item there: one that the state knows (an earlier one that failed) does not hide the one looked for
            if job not in known:
                self.found(sent, each, job, cut)
                return True
        return False

    def free(self) -> None:
        try:
            asked = self.client.free()
        except comfy.ComfyError:
            asked = False
        self.say("the video memory ran out: it was freed, and the picture is tried once more" if asked else "the video memory ran out, and could not be freed now (the queue is not empty): trying once more")

    def collect(self, each: dict, seconds: "float | None") -> None:
        """Fetches the picture of a job that ended well: tried up to MOST_LOOKS times, with a short pause. A picture that cannot be had is told as not had, and keeps its job."""
        why = ""
        sound = isinstance(self.jobs[each["item"]].get("sound"), dict)
        noun = "sound" if sound else "picture"
        for tried in range(MOST_LOOKS):
            if tried:
                self.say(f"{each['item']}: its {noun} could not be had ({why}): looking again")
                time.sleep(LOOK_AGAIN_S)
            try:
                saved = self.client.sounds(each["job"]) if sound else self.client.pictures(each["job"])
                if not saved:
                    self.not_had(each, f"ComfyUI finished the job and saved no {noun}. The workflow needs a {'SaveAudio' if sound else 'Save'} node.")
                    return
                chosen = picture_to_keep(saved)
                if len(saved) > 1 and not tried:
                    each["saved"] = len(saved)
                    self.say(f"{each['item']}: the job saved {len(saved)} {noun}s; the one of {chosen.title!r} is kept and the others are not fetched")
                inside.place(self.root, self.folder)
                target = self.client.download_sound(chosen, self.folder) if sound else self.client.download(chosen, self.folder)
                break
            except comfy.Unreachable:
                if not self.answers():
                    raise
                why = "the server, which answers otherwise, gave no answer when it was asked for it"
            except comfy.ComfyError as error:  # the job ended well and its picture cannot be had: that is the fate of this picture, not a reason to send the job again or to stop the others
                why = re.sub(r"[;:] send the workflow again\.$", "", str(error)).rstrip(".")
        else:
            self.not_had(each, f"the job ended well at the server, but its {noun} could not be had ({why}). The server may have it in its own output folder. Its job number is kept, so the same command again looks for it and does not draw it again.")
            return
        each.update(state="done", file=target.relative_to(self.folder.resolve().parent).as_posix())
        for name in ("unsure", "reason", "job", "submitted", "taken_out"):
            each.pop(name, None)
        if seconds is not None:
            each["seconds"] = seconds
        if self.one["state"] == "done":  # a pass whose round is made: it is made again with this picture, and nothing is sent for it
            self.one.update(state="stopped", reopened=True)
        self.save()
        made = sum(1 for one in self.one["items"] if one["state"] == "done")
        self.say(f"{made} of {len(self.one['items'])} made: {each['item']}" + (f" ({seconds:g} s)" if seconds is not None else ""))

    def look(self, each: dict) -> bool:
        """One look for the job of an item that is not had, which sends nothing and does not wait for a job: True if its picture was fetched."""
        try:
            self.use(each)
        except _Stopped:  # the server it was sent to is not in the list any more: nothing can be looked at
            return False
        try:
            where, entry = self.client._where(each["job"])
            if where != "done":
                return False
            self.client._outcome(each["job"], entry)
            self.collect(each, None)
        except (comfy.Failed, comfy.Interrupted) as ended:
            self.out(each, str(ended))
            self.fail(each, str(ended))
        except comfy.ComfyError:
            pass
        return each["state"] == "done"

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
                each["pixel"] = {**pixel.applied(settings, job["family"]), "numbers": _copy(made["numbers"].get(name, {})), "used": _copy(settings)}
            warnings.extend(text for text in made["warnings"] if text not in warnings)
            self.save()

    def fail(self, each: dict, reason: str) -> None:
        """The item is told as failed: no job of it can have made the picture, and a later run may send it again."""
        each.update(state="failed", reason=reason)
        self.save()
        self.say(f"{each['item']} failed: {reason}")

    def not_had(self, each: dict, reason: str) -> None:
        """The item is told as failed, and keeps its job, which may have ended well: a later run looks for that job, and never sends another."""
        each.pop("submitted", None)
        self.fail(each, reason)

    def late(self, each: dict) -> None:
        """Looks once more, before an item is sent again, for a job that a stopped run was sending for it and that the server did not have a moment later (cut).

        The server may have been still reading the request when cancel() looked, and queued the job afterwards: then it is the job of the item again and is
        followed, and nothing is sent for it a second time. A server that keeps the numbers that KeepCool gives (honours: by its version, or by an answer) has it under its number, or never will. One that
        has not shown that it does (an older ComfyUI gives jobs numbers of its own) is asked for a job of the item under a number that the state does not know,
        waiting, running or ended, among the newest entries of its history only: if it is not there, or they are too long to be read, the item is sent again
        and the run says, once, that a job that got there and was pushed out of them by other jobs is drawn a second time.

        With a list of servers, the server it was being sent to is asked. One that does not answer at all is passed over as one that stops answering during a run
        is (fail_over): the job cannot be had from it, so it stays out and the item goes to another server of the list. _Stopped if the server cannot say, or if it
        does not answer and no other server can take the item now: nothing is sent, and the next run looks again.
        """
        for entry in _sent(self.state):
            if entry["pass"] != self.one["number"] or entry["item"] != each["item"] or not entry.get("cut"):
                continue
            self.use({"item": each["item"], "job": entry["job"], **({"server": entry["server"]} if entry.get("server") else {})})
            name, how, passed, searched = self.current, None, False, False
            self.unread = None
            while True:
                there = self.client.has(entry["job"])
                searched = there is False and not self.honours(remembered=True)
                if searched:  # the job may have got there after the look, under a number of the server's own
                    there = self.under_another_number(each, entry)
                    if there is None and isinstance(self.unread, comfy.TooLarge):  # its newest entries are too long to be read: as if it were not among them
                        there = False
                if there is not None or self.pool is None or self.answers():
                    break
                passed = True
                how = self.fail_over(each, self.jobs[each["item"]], comfy.Unreachable(f"it did not answer when it was asked for the job of {each['item']} that a stopped run was sending to it"), sent=True)
                if how != "again":  # again: only the tunnel to it had failed, and it is open again
                    break
            if how == "moved":
                entry["out"] = f"a run was stopped while it was being sent to the server {name}, which did not answer at the next run, so it was sent again, with the same seed and workflow, to {self.current}"[:300]
                del entry["cut"]
                self.save()
                return
            if there is None and passed and how is None:
                raise _Stopped(f"the server {name} does not answer, so it cannot say whether the job of {each['item']}, which a run that was stopped was sending to it, got there after all, and no other server of the list can take that item now. Nothing was sent for it, so as not to draw it twice for one yes: run the same command again once {name} answers (python kc.py servers start {name} starts it) or another server can take it: it looks for that job first.")
            if there is None:
                raise _Stopped(f"the server cannot say whether the job of {each['item']}, which a run that was stopped was sending, got there after all{': ' + str(self.unread) if self.unread else '.'} Nothing was sent for it, so as not to draw it twice for one yes: run the same command again.")
            entry.pop("cut", None)  # under_another_number() took it off already if the job was found there
            if there is False and searched:
                self.not_found_late(each, entry)
            if there:
                entry.pop("out", None)
                each.update(state="queued", job=entry["job"], **({"server": entry["server"]} if entry.get("server") else {}))
                self.say(f"{each['item']}: the job that a stopped run was sending got to the server after all: it is followed, not sent again")
                self.use(each)
            self.save()
            return

    def not_found_late(self, each: dict, entry: dict) -> None:
        """A job that a stopped run was sending is not among the newest entries of a server that has not shown that it keeps the numbers KeepCool gives, or
        they are too long to be read: the item is sent again, within the yes. The entry of the job says why it may be drawn a second time, and the run says
        it once."""
        too_long = isinstance(self.unread, comfy.TooLarge)
        among = f"among the newest {comfy.RECENT_HISTORY} entries of the server" + (", which are too long to be read" if too_long else "")
        entry["out"] = f"a run was stopped while it was being sent, and it could only be looked for {among}, as the server has not shown that it keeps the numbers that KeepCool gives: if it got there all the same, it is drawn a second time"[:300]
        if not self.warned:
            self.warned = True
            self.say(
                f"{each['item']}: the job that a stopped run was sending is not on the server under its number, and the server has not shown that it keeps the numbers that KeepCool gives "
                f"(an older ComfyUI gives jobs numbers of its own), so it could only be looked for {among}, and {'they could not be read' if too_long else 'it is not there'}. It is sent again: if it had got there, "
                f"the picture is drawn a second time. An up-to-date ComfyUI keeps the numbers, and then this does not happen."
            )

    def cancel(self) -> "tuple[int, int]":
        """Takes our jobs that are waiting or running out of the server, and puts their items back to waiting: how many, and how many others were sent and may be made all the same. One of those stays queued: it is looked for, and collected, when the run goes on.

        The job that was being sent when the stop came (self.cut) may never have gone out: the stop can come after its number was written and before a byte of the
        request left. It is looked for as after an answer of 5xx (after_a_fault): once the time a request that the server is still working on needs to be queued has
        passed (has()), and under another number for a server that has not shown that it keeps the number that is sent. Found, it is taken out like the others. Surely
        not there, it never got there: the item is put back to waiting, and the next run sends it within the same yes (after one more look, see late). Left queued, it
        would be found nowhere by the next run and told as not had, as if the server had forgotten it, and that picture would need a new yes. If the server says
        that it does not have the number and only its history cannot be read (too long, say), it counts as not there now, and the next run decides (late). If
        the server cannot be asked, it stays as sent, and nothing more is asked of it: a server that does not answer would keep the stop waiting for each question.
        """
        taken = left = 0
        cut = self.cut
        if cut is not None and not cut.get("job") and (live := _live(_sent(self.state), self.one, cut)) is not None:  # the stop came after the number was written in the list and before it was in the item
            cut.update(state="queued", job=live["job"], **({"server": live["server"]} if live.get("server") else {}))
        for each in self.one["items"]:
            if each["state"] != "queued" or not each.get("job"):
                continue
            out = False
            try:
                self.use(each)
            except _Stopped:
                left += 1
                continue
            if each is cut:
                self.say(f"{each['item']}: the run was stopped while its job was being sent: looking whether ComfyUI got it")
                self.unread = None
                there = self.client.has(each["job"])
                if there is False and not self.honours():
                    there = self.under_another_number(each, unread=False)
                if there is None:
                    left += 1
                    continue
                if there is False:
                    unread = f"it was not on the server under its number a moment after the stop, and its history could not be read ({str(self.unread)[:150]}): the next run looks for it once more"
                    self.out(each, "it never got to the server: the run was stopped while it was being sent" if self.unread is None else unread, cut=True)
                    continue
            if self.is_ours(each):
                with contextlib.suppress(comfy.ComfyError):
                    out = bool(self.take_out(each))
            if out:
                self.out(each, "it was taken out of the queue when the run was stopped")
                taken += 1
            else:
                left += 1
        return taken, left


class _CommandPainter(_Painter):
    """A pass whose sounds are made by a command of the project (soundcommand.py): one run of the command for each sound, one at a time, with no server.

    What a yes covers is counted as for ComfyUI (reserve(): a job is written in the state before it goes, and never more than the "at_most" of the plan), a sound
    that was made is never made again, and a command that was cut short by a stop is made again, because what it had written was in a folder that is gone.
    """

    def draw(self) -> None:
        """Makes the sounds that are waiting. GenerateError, before any command is run, if one of the lines was not approved on this machine."""
        self.version = None
        items = self.one["items"]
        todo = [each for each in items if each["state"] in ("waiting", "queued") or (each["state"] == "failed" and self.one.get("retry"))]
        allowed = trust.allowed(self.root, Path(self.home) if self.home is not None else None)
        for job in {each["item"]: self.jobs[each["item"]] for each in todo}.values():
            generator = job["generator"]
            if not allowed({"run": generator["run"], "cwd": generator["cwd"]}):
                raise GenerateError(
                    f'the command "{generator["command"]}" ({" ".join(generator["run"])}) is not approved on this machine, so nothing was run. '
                    f"A person approves it with: python -m keepcool.trust ask --project <project> --name {generator['command']}; then run the same command again."
                )
        for place, each in enumerate(todo):
            if each["state"] == "queued":  # a run that was stopped while the command ran: nothing of it is kept
                self.out(each, "the run was stopped while the command was running")
            elif each["state"] == "failed":
                each.update(state="waiting")
                for name in ("reason", "freed", "over"):
                    each.pop(name, None)
            self.make(each, allowed)
            if self.pause_s > 0 and place < len(todo) - 1:
                self.say(f"waiting {self.pause_s:g} seconds before the next sound")
                time.sleep(self.pause_s)

    def make(self, each: dict, allowed: "Callable[[dict], bool]" = lambda command: False) -> None:  # type: ignore[override]
        """Runs the command for one item. What goes wrong with this sound is the failure of this item only, and the others go on."""
        job = self.jobs[each["item"]]
        if self.reserve(each) is None:
            return
        began = time.monotonic()
        try:
            made = soundcommand.run(job, self.root, allowed, self.folder)
        except soundcommand.JobFailed as error:
            self.out(each, soundcommand._writable(str(error)))
            self.fail(each, soundcommand._writable(str(error)))
            return
        except rounds.NotAllowed as error:
            self.out(each, str(error))
            raise GenerateError(str(error)) from None
        except Exception as error:  # whatever went wrong with the output of this sound is the failure of this sound: the others go on (_Stopped and Ctrl-C are not raised in here)
            why = soundcommand._writable(f"the command could not be run for this sound: {error}")
            self.out(each, why)
            self.fail(each, why)
            return
        snapshot = dict(each)
        for name in ("unsure", "reason", "job", "submitted", "taken_out"):
            each.pop(name, None)
        each.update(state="done", file=f"{self.folder.name}/{made.file.name}", seconds=round(time.monotonic() - began, 2))
        if made.provenance is not None:
            each["provenance"] = made.provenance
        try:
            self.save()
        except formats.FormatError as error:  # what the command said cannot be written to the state: this sound fails, as it was, and the others go on
            each.clear()
            each.update(snapshot)
            made.file.unlink(missing_ok=True)
            why = soundcommand._writable(f"what the command made could not be kept in the state of the run: {error}")
            self.out(each, why)
            self.fail(each, why)
            return
        made_so_far = sum(1 for one in self.one["items"] if one["state"] == "done")
        self.say(f"{made_so_far} of {len(self.one['items'])} made: {each['item']} ({each['seconds']:g} s)")

    def cancel(self) -> "tuple[int, int]":
        """A stop while a command runs: the command was stopped with it (rounds.run_command), so the item is simply to be made again. Nothing is taken out of a queue."""
        for each in self.one["items"]:
            if each["state"] == "queued":
                self.out(each, "the run was interrupted while the command was running")
        return 0, 0


#: What a run says when the chain is on and this machine has no environment for it (the plan said so already).
_NO_PIXEL_ENVIRONMENT_RUN = "pixel art is on for this recipe and its environment is not set up, so the pictures went into the round as they were drawn: run python kc.py pixel setup, then python kc.py pixel again on the round to make them small."


def _origin(job: dict, each: dict, plan_id: str, version: "str | None", extra: "dict | None" = None) -> dict:
    origin = recipes.origin_of(job)
    origin["plan"] = plan_id
    if each.get("small"):
        origin["pixel"] = each["pixel"]
    if each.get("version") or version:  # the server that drew it, when there are several, says its own version
        origin["comfyui"] = each.get("version") or version
    if "seconds" in each:
        origin["seconds"] = each["seconds"]
    origin.update(extra or {})
    return origin


def _approved_beside(root: Path, pass_folder: Path, job: dict) -> dict:
    """The "before" of a picture that was drawn again: the files of the approved picture, copied into the folder of the pass (before/), for the round to show next to it."""
    link = job["compare"]
    before: dict = {"round": link["round"], "entry": link["entry"]}
    for name, suffix in (("file", ""), ("large", "-large")):
        if name not in link:
            continue
        try:
            source = inside.place(root, root / link[name])
        except inside.Outside as error:
            raise GenerateError(f'the approved picture {formats._show(link["entry"])} has a file that is not in the project: {error}') from None
        if not source.is_file():
            raise GenerateError(f'the approved picture {formats._show(link["entry"])} has lost its file {link[name]}, so it cannot be shown next to the new one. Make a new plan.')
        if hashlib.sha256(source.read_bytes()).hexdigest() != link.get(f"{name}_sha256"):
            raise GenerateError(f'the approved picture {formats._show(link["entry"])} has another file {link[name]} than the one the plan was made with. Make a new plan.')
        target = pass_folder / "before" / f"{job['item']}{suffix}{source.suffix.lower()}"
        inside.copy(root, source, target)
        before[name] = target.relative_to(pass_folder).as_posix()
    return before


def _round_name(plan_id: str, number: int, label: "str | None") -> str:
    """The name that the jobs of a pass carry on the server: the plan (and the pass after the first), and the label."""
    return plan_id + ("" if number == 1 else f"-pass{number}") + (f" {label}" if label else "")


def _make_pass(state: dict, document: dict, action: str, jobs: "list[dict]", extra: dict) -> dict:
    one = {"number": len(state["passes"]) + 1, "action": action, "state": "running", "started": formats.timestamp(), "items": [{"item": job["item"], "seed": job["seed"], "state": "waiting"} for job in jobs], "jobs": jobs, **extra}
    if document.get("label"):
        one["label"] = document["label"]
    state["passes"].append(one)
    return one


def _pool(home: "str | Path | None", root: Path, document: dict, say: "Callable[[str], None]", token: "str | None" = None) -> "servers.Pool":
    """The servers of the list as this plan uses them. GenerateError if the config cannot be read."""
    try:
        return servers.Pool(home, root, document["recipe"], _client_name(document["id"]), say, token=token)
    except (server.ServerError, formats.FormatError, OSError) as error:
        raise GenerateError(str(error)) from None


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
    """Stops the server if this run started it, its queue is empty and it is not to be kept; says what was done and why.

    With a list of servers (the pass has "servers", or the config has the list) each server that this run started is looked at on its own, by the same rules.
    """
    if "servers" in one or servers.configured(home):
        return _end_servers(home, one, keep, say, token)
    return _end_one(home, None, one.get("server", {}), one, keep, say, token)


def _end_servers(home: "str | Path | None", one: dict, keep: bool, say: "Callable[[str], None]", token: "str | None") -> dict:
    """_end_server for the servers of the list: the answer of each in "servers", and the sum of them."""
    started = {name: mine for name, mine in (one.get("servers") or {}).items() if mine.get("started")}
    if one.get("server", {}).get("started"):  # the server that a run of before the list started: it is the one that the config named then
        try:
            before = next((each.name for each in servers.members(home) if each.before), None)
        except (server.ServerError, formats.FormatError, OSError):
            before = None
        started.setdefault(before or "comfyui", one["server"])
    if not started:
        return {"started_by_this_run": False, "stopped": False, "why": "this run did not start any server", "servers": {}}
    results: "dict[str, dict]" = {}
    for name, mine in started.items():
        try:
            found = servers.member(home, name)
        except (server.ServerError, formats.FormatError, OSError):
            found = None
        if found is None:
            results[name] = {"started_by_this_run": True, "stopped": False, "why": "the server is not in the list of servers any more, so it was left alone"}
        else:
            results[name] = _end_one(home, found, mine, one, keep, say, token)
    return {
        "started_by_this_run": True,
        "stopped": all(each["stopped"] for each in results.values()),
        "why": "; ".join(f"{name}: {each['why']}" for name, each in results.items()),
        "servers": results,
    }


def _end_one(home: "str | Path | None", found: "servers.Member | None", mine: dict, one: dict, keep: bool, say: "Callable[[str], None]", token: "str | None") -> dict:
    """The rules of _end_server for one server: mine is what the pass remembers of it, found the server of the list (None for the one server of a config without a list)."""
    started = bool(mine.get("started"))
    if not started:
        return {"started_by_this_run": False, "stopped": False, "why": "this run did not start it"}
    if keep:
        return {"started_by_this_run": True, "stopped": False, "why": "kept for the redoing; stop it with the comfy stop command when the round is done" if found is None else f"kept for the redoing; stop it with python kc.py servers stop {found.name} when the round is done"}
    if _not_had(one):  # ComfyUI forgets its jobs when it stops, and a picture that was drawn and could not be fetched would be lost: --stop-server does not change that
        return {"started_by_this_run": True, "stopped": False, "why": f"kept, whatever was asked: a picture that was drawn could not be fetched yet ({', '.join(each['item'] for each in _not_had(one))}), and ComfyUI forgets its jobs when it stops. Run the same command again to fetch it; stop ComfyUI afterwards with {_stop_command(home, found)}"}
    if "remote_pid" in mine:  # a server on another machine: the one that this run started is the one that the other machine says has this pid, and was started by KeepCool
        try:
            there = (remote.status(home) if found is None else remote.status(home, of=found.remote))["kc"] or {}
        except (server.ServerError, formats.FormatError, OSError):
            there = {}
        comfy_there = there.get("comfy") if there.get("ok") else None
        if mine["remote_pid"] is None or not isinstance(comfy_there, dict) or not comfy_there.get("started_by_keepcool") or comfy_there.get("pid") != mine["remote_pid"]:
            return {"started_by_this_run": True, "stopped": False, "why": "the other machine does not say that the server there is the one that this run started, so it was left alone"}
    elif mine.get("pid") is None and mine.get("by") != token:  # which server it was is not known (a remote one, or a state from elsewhere), and this is not the run that started it
        return {"started_by_this_run": True, "stopped": False, "why": "it is not known which server this run started, so it was left alone"}
    if mine.get("pid") is not None:
        home_path = server._home(home)
        now = (server.read_record(home_path) if found is None else server.read_record(home_path, found.settings().record)) or {}
        if (now.get("pid"), now.get("began")) != (mine["pid"], mine.get("began")):
            return {"started_by_this_run": True, "stopped": False, "why": "the server that this run started is not the one that is there now, so it was left alone"}
    try:
        if found is None:
            done = remote.stop(home)["server"] if remote.in_use(home) else server.stop(home)
        else:
            done = servers.stop_one(home, found.name)
            done = done["server"] if found.remote is not None else done
    except server.ServerError as error:
        return {"started_by_this_run": True, "stopped": False, "why": str(error)}
    if not done.get("stopped"):
        return {"started_by_this_run": True, "stopped": False, "why": str(done.get("reason") or "the server was not stopped")}
    say("ComfyUI, which this run started, was stopped" if found is None else f"the server {found.name}, which this run started, was stopped")
    return {"started_by_this_run": True, "stopped": True, "why": "this run started it, its queue was empty and it was not to be kept"}


def _stop_command(home: "str | Path | None", found: "servers.Member | None" = None) -> str:
    """The command that stops the server that this run uses: the one of the list by its name, or over the tunnel, or on this machine."""
    if found is not None:
        return f"python kc.py servers stop {found.name}"
    return "python kc.py remote stop" if remote.in_use(home) else "python kc.py comfy stop"


def _connect_command(home: "str | Path | None") -> str:
    """The command that connects to the server (and starts it if it is not running): one of the list by its name, or over the tunnel, or on this machine."""
    if servers.configured(home):
        return "python kc.py servers start NAME (python kc.py servers status says which)"
    return "python kc.py remote start" if remote.in_use(home) else "python kc.py comfy start"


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
        if one["action"] == "redo" and one.get("reopened") and create.get("replaces") == one.get("round"):
            one["replaced_round"] = create["replaces"]
        if one["action"] == "run" and not one.get("replaced_round"):  # a run that stopped before its state was saved still replaced the round that the round it found says
            with contextlib.suppress(formats.FormatError, OSError):
                if isinstance(replaces := rounds.read(made_round).get("replaces"), str):
                    one["replaced_round"] = replaces
    except (rounds.RoundError, formats.FormatError, OSError) as error:
        one["state"] = "stopped"
        painter.save()
        raise GenerateError(f"the pictures are in {folder}, but the round could not be made: {error} Run the same command again to try the round once more.") from None
    one.update(state="done", round=made_round.name, finished=formats.timestamp())
    for name in ("retry", "reopened"):
        one.pop(name, None)
    painter.save()
    return made_round.name


def _round_made(root: Path, document: dict, one: dict) -> "Path | None":
    """The round of this pass, if an earlier run made it and stopped before the state said so: it is not made a second time."""
    done = {each["item"] for each in one["items"] if each["state"] == "done"}
    for entry, made, origins in _rounds_with_origins(root):
        if one["action"] == "run":
            same = set(origins) == done and all(origin.get("plan") == document["id"] and "pass" not in origin for origin in origins.values())
        else:
            same = (made.get("replaces") in (one.get("of"), one.get("round")) or (one.get("corrects") and made.get("corrects") == one.get("of"))) and done <= set(origins) and all(origins[name].get("plan") == document["id"] and origins[name].get("pass") == one["number"] for name in done)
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


def _round_that_took_the_place(root: Path, name: str, found: "list | None" = None) -> str:
    """The round to go on from, for a redo that names this one: the round of a run that went on and made the round again with more pictures, as many times as that happened; else the same name.

    Only a round that a run made and another run of the same plan made again with all of its pictures and more is passed over: what a redo replaced is not (the redo is the person's).
    """
    found = list(_rounds_with_origins(root)) if found is None else found
    seen = {name}
    here = next((origins for entry, _, origins in found if entry.name == name), {})
    while _is_of_a_run(here):
        later = [(entry.name, origins) for entry, made, origins in found if made.get("replaces") == name and entry.name not in seen and _is_of_a_run(origins) and set(here) < set(origins) and {origin.get("plan") for origin in origins.values()} == {origin.get("plan") for origin in here.values()}]
        if not later:
            break
        name, here = max(later)
        seen.add(name)
    return name


def _rounds_taken_over_by(root: Path, name: str) -> "list[str]":
    """The rounds that _round_that_took_the_place leads to this one from: what a redo that was stopped on one of them is found again by, once the run that went on has made this round in its place."""
    found = list(_rounds_with_origins(root))
    return [entry.name for entry, _, _ in found if entry.name != name and _round_that_took_the_place(root, entry.name, found) == name]


def _refuse_a_round_of_less(root: Path, folder: Path, earlier: dict, plan_id: str) -> None:
    """A run that stopped after it made its round, with more pictures made since, has not yet made the round that replaces this one: redoing now would leave those pictures out of the round and a second round beside the one that the run makes."""
    state = _read_state(inside.place(root, folder / "state.json"))
    first = next((one for one in (state or {}).get("passes", []) if one["action"] == "run"), None)
    if first is None or first["state"] == "done":
        return
    origins = {item["id"]: item.get("origin") for item in earlier["document"]["items"] if isinstance(item.get("origin"), dict)}
    done = {each["item"] for each in first["items"] if each["state"] == "done"}
    if _is_of_a_run(origins) and set(origins) < done:
        raise GenerateError(f'the round "{earlier["name"]}" was made by a run of the plan {plan_id}, and {len(done) - len(origins)} more pictures were made or fetched since: run the plan again first, so that the round with all the pictures takes its place, and then redo.')


def _running_server(home: "str | Path | None") -> "comfy.Comfy | None":
    """The server, if it is running: to look for a picture that is not had nothing is started, because a server that starts knows of no job."""
    try:
        if servers.configured(home):
            return servers.first_running(home)
        if remote.in_use(home):
            tunnel = remote.status(home)["tunnel"]
            return comfy.Comfy(tunnel["address"]) if tunnel["answers"] else None
        return server.ensure(home, start_it=False)[0]
    except (server.ServerError, comfy.ComfyError, formats.FormatError, OSError):
        return None


def _look_again(root: Path, folder: Path, document: dict, number: int, home: "str | Path | None", say: "Callable[[str], None]") -> "list[str] | None":
    """Looks once for the pictures that are not had of a pass whose round is made, and fetches those that the server has: which. Sends nothing, and starts no server.

    None if no server could be asked (it is not running, or the tunnel to it is closed): nothing was looked for, which is not the same as looked for and not there.

    If one was fetched the pass is open again ("reopened"): a run of it makes the round again, with that picture.
    """
    client = _running_server(home)
    if client is None:
        return None
    pool = _pool(home, root, document, say) if servers.configured(home) else None
    state_path = folder / "state.json"
    with _claimed(root, state_path, document["id"]) as state:
        one = next((each for each in state["passes"] if each["number"] == number), None)
        if one is None or one["state"] != "done":
            return []
        client.client = _client_name(document["id"])
        pass_folder = inside.place(root, folder / f"pass-{number}")
        pass_folder.mkdir(exist_ok=True)
        painter = _Painter(root, pass_folder, state, state_path, one, client, _round_name(document["id"], number, document.get("label")), home, say, 0, pool=pool)
        try:
            with _terminating():
                return [each["item"] for each in _not_had(one) if painter.look(each)]
        except KeyboardInterrupt:
            raise GenerateError("it was interrupted while it looked for the pictures that are not had. Nothing was sent: run the same command again.") from None


def _run_command(document: dict) -> str:
    return f"generate run --project <project> --plan {document['id']} --images {document['images']}"


def _plan_command(document: dict, subjects: "list[str]") -> str:
    """The command that plans these subjects again, with the options that the plan was made with (that it was made with --all is told by its subjects: one of them has an approved picture)."""
    words = [word for subject in subjects for word in ("--subject", subject)]
    lacking = (document.get("missing") or {}).get("subjects")
    if isinstance(lacking, list) and any(subject not in lacking for subject in document["subjects"]):
        words.append("--all")
    if document["kind"] != "choose":
        words += ["--kind", document["kind"]]
    if document.get("label"):
        words += ["--label", document["label"]]
    return "python kc.py generate plan --project <project> --recipe " + " ".join(shlex.quote(word) for word in [document["recipe"], *words])


def _redo_command(round_name: str, wanted: "dict[str, dict]", changes: "dict[str, dict]", given: "dict[str, dict[str, str]]") -> str:
    """The command of a redo, with the words that were given for it."""
    words = [word for identifier, said in wanted.items() for word in ("--redone", f"{identifier}={said['why']}")]
    for option in ("how", "prompt", "negative"):
        words += [word for identifier, text in given[option].items() for word in (f"--{option}", f"{identifier}={text}")]
    words += [word for identifier, change in changes.items() if "seed" in change for word in ("--new-seed", identifier)]
    return "generate redo --project <project> " + " ".join(shlex.quote(word) for word in ["--round", round_name, *words])


def _what_helps(state: dict, document: dict, one: dict, again: str, unasked: "str | None" = None) -> str:
    """What to do about the pictures of a pass that are not had: first the same command, which only looks for them, and then what draws them again.

    unasked is the command that connects to ComfyUI, if no server could be asked just now: then nothing was looked for, and that is told first.
    """
    missing = _not_had(one)
    it, is_, they = ("it", "is", "it") if len(missing) == 1 else ("them", "are", "they")
    drawn_again = any(each["state"] == "failed" and not each.get("job") for each in one["items"]) and one["state"] != "done"
    first = f"{again} (it only looks for what is missing, and draws nothing{' but what surely was not made' if drawn_again else ''})"
    if unasked:
        first = f"ComfyUI does not answer, so nothing was looked for just now, and the {'picture' if len(missing) == 1 else 'pictures'} may still be there: connect to it with {unasked}, and then {first}"
    gone = f"If ComfyUI does not have {it} any more (it forgets its jobs when it is restarted; the {'picture' if len(missing) == 1 else 'pictures'} may still be in its output folder)"
    if one["action"] == "run":
        subjects = list(dict.fromkeys(job["subject"] for job in one["jobs"] if job["item"] in {each["item"] for each in missing}))
        return f"{first}. {gone}, a new plan draws {it} again, after a new yes: {_plan_command(document, subjects)}"
    left = max(0, document["at_most"] - _used(state))
    if left >= len(missing):
        return f"{first}. {gone}, a redo with another reason or another change draws {it} again: {they} {is_} then counted once more in the {document['at_most']} pictures that the plan allows, of which {left} {'is' if left == 1 else 'are'} left."
    return f"{first}. {gone}, {it if len(missing) == 1 else 'they'} cannot be drawn again for this plan, which allows {document['at_most']} pictures and has {left} left: what is wrong stays in the round to be told there."


def _told_not_had(state: dict, document: dict, one: dict, again: str, unasked: "str | None" = None) -> dict:
    """What a result says when pictures are not had: which, and what helps. Nothing if there is none."""
    missing = _not_had(one)
    return {"not_had": [each["item"] for each in missing], "to_go_on": _what_helps(state, document, one, again, unasked)} if missing else {}


def _already_done(state: dict, document: dict, one: dict, again: str, unasked: "str | None" = None) -> dict:
    return {**_drawn(one, one.get("round"), {}), "already_done": True, **_told_not_had(state, document, one, again, unasked)}


def _look_before_redo(root: Path, earlier: dict, wanted: "dict[str, dict]", home: "str | Path | None", say: "Callable[[str], None]") -> None:
    """Before items of a round are redone, the pictures that the run of its plan did not have are looked for. GenerateError if one is had now (the run makes the round again with it), or if one of them is what is to be redone."""
    items = {item["id"]: item for item in earlier["document"]["items"]}
    for plan_id in sorted({plan for item in items.values() if isinstance(plan := (item.get("origin") or {}).get("plan"), str) and formats.PLAN_ID.match(plan)}):
        try:
            document, folder = read_plan(root, plan_id), _plan_folder(root, plan_id)
            state = _read_state(inside.place(root, folder / "state.json"))
        except (GenerateError, formats.FormatError, OSError):
            continue  # a plan that is not there: what it means for the redo is told further on
        first = next((one for one in (state or {}).get("passes", []) if one["action"] == "run"), None)
        if state is None or first is None or first["state"] != "done" or not _not_had(first):
            continue
        had = _look_again(root, folder, document, first["number"], home, say)
        if had:
            raise GenerateError(f"{', '.join(had)}, which the run of the plan {plan_id} did not have, could be fetched now: run the plan again first ({_run_command(document)}; it draws nothing), so that the round is made again with {'it' if len(had) == 1 else 'them'}, and then redo.")
        lacking = [each["item"] for each in _not_had(first) if each["item"] in wanted and each["item"] not in items]
        if lacking:
            raise GenerateError(f'the round "{earlier["name"]}" does not have {", ".join(lacking)}: a job was sent for it, and the picture is not had. To have it, run the same command again: {_what_helps(state, document, first, _run_command(document), _connect_command(home) if had is None else None)}')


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
        "not_had": [each["item"] for each in _not_had(one)],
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


def _made_by(one: dict) -> "dict[str, list[str]]":
    """With a list of servers: the items that each server made, in the order of the pass."""
    found: "dict[str, list[str]]" = {}
    for each in one["items"]:
        if each["state"] == "done" and each.get("server"):
            found.setdefault(each["server"], []).append(each["item"])
    return found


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
        **({"made_by": _made_by(one)} if any(each.get("server") for each in one["items"]) else {}),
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
    unasked: "str | None" = None,
) -> dict:
    """The common course of a run and of a redo: claim, find or make the pass, connect, draw, make the round, end the server.

    prepare(state) says which pass this is: the one that is there to be resumed (or {}), the jobs of a new one and its extra fields.
    entries(pass, {"version"}) gives the items of sources.json, and create(pass) the arguments of rounds.create that are the pass's own.
    unasked is the command that connects to ComfyUI if the pictures that are not had of a pass that is done could not be looked for for want of a server: the result of that pass says so.
    """
    state_path = folder / "state.json"
    with _claimed(root, state_path, document["id"]) as state:
        existing, jobs, extra = prepare(state)
        if existing and existing["state"] == "done":
            return _already_done(state, document, existing, how_to_go_on, unasked)
        resumed = bool(existing)
        one = existing or _make_pass(state, document, action, jobs, extra)
        by_command = bool(one["jobs"]) and all(job.get("generator") for job in one["jobs"])  # sounds made by a command of the project: no server is asked or started
        _sent(state)  # an older state is counted before anything changes in it
        one["state"] = "running"
        if resumed and not one.get("reopened"):  # a pass that is open again only for a picture that was fetched draws nothing
            one["retry"] = True
        _store(root, state_path, state, quiet=True)
        pass_folder = inside.place(root, folder / f"pass-{one['number']}")
        pass_folder.mkdir(exist_ok=True)
        began = time.monotonic()
        ended: "list[dict]" = []

        def end_server() -> None:
            """The pictures are drawn: ComfyUI is not needed for what comes next, so it goes now if it is to go, and does not wait for the chain."""
            if not ended:
                ended.append(_end_server(home, one, keep_when_auto if keep is None else keep, say, state["runner"]["token"]))

        pool: "servers.Pool | None" = None
        with (contextlib.nullcontext() if by_command else server.drawing(home)), _terminating():
            painter = None
            try:
                pool = None if by_command else (_pool(home, root, document, say, state["runner"]["token"]) if servers.configured(home) else None)
                if by_command:
                    client, started, pid_there = None, False, None
                elif pool is not None:  # each job is given to a server when it is sent: they are started, and ended, one by one
                    client = None
                elif one.get("reopened"):  # nothing is drawn, so no server is needed: one that runs says its version
                    client, started, pid_there = _running_server(home), False, None
                else:
                    client, started, pid_there = _server(home, say, document["recipe"], root)
                if pool is None and started and remote.in_use(home):
                    one["server"] = {"started": True, "remote_pid": pid_there, "by": state["runner"]["token"]}  # the pid is the one over there: it is checked with the other machine at the end
                elif pool is None and started:
                    record = server.read_record(server._home(home)) or {}
                    one["server"] = {"started": True, "pid": record.get("pid"), "began": record.get("began"), "by": state["runner"]["token"]}  # which server it was: another one that is there days later is not this run's to stop
                if client is not None:
                    client.client = _client_name(document["id"])
                painter = (_CommandPainter if by_command else _Painter)(root, pass_folder, state, state_path, one, client, _round_name(document["id"], one["number"], document.get("label")), home, say, pause_s, document["at_most"], pool)
                painter.save()
                painter.draw()
                painter.reduce(end_server)
                name = _finish(root, pass_folder, document, one, painter, entries(one, {"version": painter.version}), create(one), home, resumed)
            except KeyboardInterrupt:
                try:
                    taken, left = painter.cancel() if painter is not None else (0, 0)
                except _Stopped as reason:  # the claim is another run's now: nothing more is done to the jobs or the state
                    one["state"] = "stopped"
                    return _stopped_result(one, str(reason), how_to_go_on)
                one["state"] = "stopped"
                _store(root, state_path, state, quiet=True)
                why = "it was interrupted (Ctrl-C or SIGTERM): what was made is kept" + (", and what was waiting or running was taken out of the queue of ComfyUI" if taken else "")
                return _stopped_result(one, why + (f". {left} {'job was' if left == 1 else 'jobs were'} sent and may be made all the same: the next run looks for {'it' if left == 1 else 'them'} first and does not send {'it' if left == 1 else 'them'} again" if left else ""), how_to_go_on)
            except _Stopped as reason:
                one["state"] = "stopped"
                _store(root, state_path, state, quiet=True)
                return _stopped_result(one, str(reason), how_to_go_on)
            except GenerateError:
                if one["state"] == "running":
                    one["state"] = "stopped"
                _store(root, state_path, state, quiet=True)
                raise
        result = _drawn(one, name, {"folder": str(pass_folder), "resumed": resumed, "wall_s": round(time.monotonic() - began, 1)})
        result.update(_told_not_had(state, document, one, how_to_go_on))
        if pool is not None and pool.passed_over:
            result["passed_over"] = list(pool.passed_over)
        if name is None:
            not_had = len(_not_had(one))
            result.update(stopped=True, why="no picture was made", to_go_on=result.get("to_go_on", how_to_go_on), server=_server_left(one, "the run is not finished, so the server is left as it is"))
            if not_had:
                result["why"] = f"no picture was made: {not_had} {'picture' if not_had == 1 else 'pictures'} could not be had. The server may have {'it' if not_had == 1 else 'them'} in its own output folder."
            elif all(each.get("over") for each in one["items"]):
                subjects = list(dict.fromkeys(job["subject"] for job in one["jobs"]))
                result.update(why="no picture was made, and the jobs that the yes covers were all sent", to_go_on=f"a new plan draws what is missing, after a new yes: {_plan_command(document, subjects)}")
        else:
            result["server"] = ended[0] if ended else _end_server(home, one, keep_when_auto if keep is None else keep, say, state["runner"]["token"])
        _store(root, state_path, state, quiet=True)
        result["spent"] = _used(state)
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
    how = f"run the same command again: {_run_command(document)}"
    reopened = first is not None and bool(first.get("reopened"))
    if first is not None and first["state"] == "done":
        asked = _look_again(root, folder, document, first["number"], home, say) if _not_had(first) else []
        reopened = bool(asked)
        if not reopened:
            state_now = _read_state(state_path) or state_now or {}
            return _already_done(state_now, document, next(one for one in state_now["passes"] if one["action"] == "run"), how, _connect_command(home) if asked is None else None)
    jobs = document["jobs"] if reopened else _with_fingerprints(root, _check_true(root, document), document, home)  # a run that only puts a picture that was fetched in its round draws nothing, so the recipe may have changed since

    def prepare(state: dict) -> "tuple[dict, list[dict], dict]":
        there = next((one for one in state["passes"] if one["action"] == "run"), None)
        if there:
            _same_jobs(there, jobs, document["id"])
        return (there or {}), [_copy(job) for job in jobs], {}

    def entries(one: dict, extra: dict) -> "list[dict]":
        out = []
        for each in one["items"]:
            if each["state"] != "done":
                continue
            job = next(job for job in one["jobs"] if job["item"] == each["item"])
            entry = {"id": each["item"], "subject": job["subject"], "family": document["family"], **_files_of(each)}
            if "compare" in job:  # drawn again to be shown next to the approved picture
                told = next((picture for picture in document.get("compare", {}).get("pictures", []) if picture["item"] == job["item"]), {})
                entry["before"] = _approved_beside(root, folder / f"pass-{one['number']}", job)
                entry["origin"] = _origin(job, each, document["id"], extra["version"], {"compare": {**{name: job["compare"][name] for name in ("entry", "round", "item")}, "changed": told.get("changed", [])}})
            else:
                entry["origin"] = _origin(job, each, document["id"], extra["version"])
            entry.update(recipes.sound_fields(job, extra["version"]))
            if isinstance(each.get("provenance"), dict):  # what a command said of where its sound came from
                entry["provenance"] = each["provenance"]
            out.append(entry)
        return out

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
        raise GenerateError(f"the state of the plan {plan_id} (its state.json) has a pass that is not the one that was agreed to: its pictures are not those of the plan. Nothing was sent to the server. Make a new plan.")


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
    by_command = isinstance(origin.get("generator"), dict)  # made by a command of the project: the line of the command takes the place of the workflow
    for name in ("recipe",) if by_command else ("recipe", "workflow"):
        if not isinstance(origin.get(name), dict) or not isinstance(origin[name].get("name"), str) or not isinstance(origin[name].get("sha256"), str):
            raise GenerateError(f'"{item}" does not say which {name} drew it, so it cannot be drawn again with the same.')
    for name in ("subject", "family", "seed", "prompt", "negative", "parameters", "models", "rules", *(("variant",) if by_command else ())):
        if name not in origin:
            raise GenerateError(f'the origin of "{item}" has no "{name}", so it cannot be drawn again with the same.')
    try:
        now = recipes.describe(root, origin["recipe"]["name"], [origin["subject"]], only_missing=False)["jobs"]
        found = None if by_command else recipes.load_workflow(root, origin["workflow"]["name"])[1]
    except (recipes.RecipeError, formats.FormatError, rules.RulesError, OSError) as error:
        raise GenerateError(f'"{item}" cannot be drawn again: {error}') from None
    if by_command:
        if now[0]["recipe"]["sha256"] != origin["recipe"]["sha256"] or now[0].get("generator") != origin["generator"]:
            raise GenerateError(f'"{item}" cannot be made again with the same recipe and command: the recipe "{origin["recipe"]["name"]}" or the line of the command "{origin["generator"].get("command")}" changed since it was made. Make a plan for the recipe as it is now.')
    elif now[0]["recipe"]["sha256"] != origin["recipe"]["sha256"] or found["sha256"] != origin["workflow"]["sha256"]:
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
        "workflow": None if by_command else origin["workflow"],
        "recipe": origin["recipe"],
        "nodes": now[0]["nodes"],
        **({"generator": _copy(origin["generator"]), "variant": origin["variant"]} if by_command else {}),
        **({"sound": origin["sound"]} if isinstance(origin.get("sound"), dict) else {}),
        **({"fingerprints": dict(origin["fingerprints"])} if isinstance(origin.get("fingerprints"), dict) else {}),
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
    corrects: bool = False,
) -> dict:
    """Draws again some items of a round that nobody has seen, each with a change, and makes the round that replaces it. See the top of this file.

    corrects says that round_name is a round that was voted, and that the items are some that were almost right in it (see correct()): the round that
    is made is then the round that corrects it, with only those items, each next to what it was; there is no limit of two passes, and the plan's own ceiling holds.

    redone says why each item is redone (item id to words). Each needs a change: words for the prompt or for the negative prompt,
    or a new seed. images, if given, must be the number of items. The pictures of all the passes of the plan, this one included, may
    not go over the "at_most" of the plan. The same command again goes on with a pass that was stopped.
    """
    root = _project(project)
    how, prompt, negative, new_seed = how or {}, prompt or {}, negative or {}, list(new_seed or [])
    earlier = _voted_round(root, round_name, redone) if corrects else _earlier(root, round_name, redone, home)
    took_place = round_name if corrects else _round_that_took_the_place(root, round_name)
    if took_place != round_name:  # a run that stopped made this round without all its pictures, and the run that went on made a round with them: that is the one to redo
        say(f"the round {round_name} was made by a run that stopped, and the run that went on made the round {took_place} with all the pictures in its place: {took_place} is the one that is redone")
        round_name = took_place
        earlier = _earlier(root, round_name, redone, home)
    try:
        votes._refuse_names(earlier["document"])  # round.json may have been written by hand: its ids go into paths below
    except votes.VotesError as error:
        raise GenerateError(str(error)) from None
    wanted = rounds._wanted({identifier: {"why": why, **({"how": how[identifier]} if identifier in how else {})} for identifier, why in redone.items()})
    _look_before_redo(root, earlier, wanted, home, say)
    try:
        passes = {} if corrects else rounds._passes(earlier, wanted)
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
    shown_beside = [identifier for identifier in wanted if isinstance((items[identifier].get("origin") or {}).get("compare"), dict)]
    if shown_beside:
        raise GenerateError(f'{", ".join(shown_beside)} {"was" if len(shown_beside) == 1 else "were"} drawn again to be shown next to an approved picture, with its seed and its words, so that only the change shows: a picture like that is not redone with other words or another seed. Say what the person decides about the change, or make a new plan.')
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
        for words, which, name in ((prompt, "prompt", "prompt"), (negative, "negative", "negative prompt")):
            if identifier in words:
                try:
                    job[which], change[which] = _add_words(job[which], words[identifier], identifier, name)
                except GenerateError:
                    if not corrects:
                        raise
                    # A correction always has a new seed, so words that the sound has already are no reason to refuse it.
        if identifier in new_seed:
            seed = job["seed"]
            while seed == job["seed"]:
                seed = secrets.randbelow(2**32)
            change["seed"] = {"from": job["seed"], "to": seed}
            job["seed"] = seed
        jobs.append(job)
        changed[identifier] = change

    def request_for(name: str) -> str:
        return _digest({"round": name, "redone": wanted, "prompt": prompt, "negative": negative, "new_seed": sorted(new_seed)})

    request = request_for(round_name)
    before = {name: request_for(name) for name in _rounds_taken_over_by(root, round_name)}  # a pass of the same redo that was stopped on a round that this one took the place of is the same pass
    the_wanted = wanted
    again_with = f"generate correct --project <project> --round {shlex.quote(round_name)}" + "".join(f" --item {shlex.quote(identifier)}" for identifier in wanted) if corrects else _redo_command(round_name, wanted, changed, {"how": how, "prompt": prompt, "negative": negative})
    how_to_go_on = f"run the same redo again, with the same arguments, and it goes on from where it was: {again_with}"
    state_now = _read_state(inside.place(root, folder / "state.json")) or {"passes": []}
    unasked: "str | None" = None  # the command that connects to ComfyUI, if the pictures that are not had of the same redo could not be looked for for want of a server
    mine = next((one for one in state_now["passes"] if one["action"] == "redo" and one.get("of") == round_name and one["state"] == "done" and one.get("digest") == request), None)
    if mine is not None and _not_had(mine):
        _same_jobs(mine, jobs, plan_id, seeds=False)
        if _look_again(root, folder, document, mine["number"], home, say) is None:
            unasked = _connect_command(home)

    def prepare(state: dict) -> "tuple[dict, list[dict], dict]":
        for one in state["passes"]:
            if one["action"] == "redo" and one["state"] in ("running", "stopped") and one.get("of") in before and one.get("digest") == before[one["of"]]:
                _same_jobs(one, jobs, plan_id, seeds=False)
                one.update(of=round_name, digest=request)  # it goes on, as a pass of the round that took the place of the one it began on
                return one, [], {}
            if one["action"] == "redo" and one.get("of") == round_name and one["state"] in ("running", "stopped"):
                if one.get("digest") == request:
                    _same_jobs(one, jobs, plan_id, seeds=False)
                    return one, [], {}
                one["state"] = "abandoned"
            elif one["action"] == "redo" and one.get("of") == round_name and one["state"] == "done" and one.get("digest") == request:
                _same_jobs(one, jobs, plan_id, seeds=False)
                return one, [], {}
        spent = _used(state)
        if spent + len(jobs) > document["at_most"]:
            drawn = sum(1 for each_pass in state["passes"] for each in each_pass["items"] if each["state"] == "done")
            told = f" ({drawn} drawn, and {spent - drawn} only sent, or stopped before they were drawn, which count all the same)" if spent != drawn else ""
            raise GenerateError(
                f"the plan {plan_id} allows {document['at_most']} pictures with the redoing, {spent} are used{told}, and this would make {len(jobs)} more. "
                "A yes covers exactly what was shown: make a new plan for what is still wrong."
            )
        return {}, _copy(jobs), {"of": round_name, "digest": request, "changes": changed, "redone": the_wanted, **({"corrects": True} if corrects else {})}

    def made_from(one: dict) -> "tuple[dict, dict[str, dict]]":
        """The round that the new one is made from and takes the place of, and the items of the pass that are put in it.

        It is the round that is redone; but a pass that made its round, and is open again for a picture that was fetched since, takes the place of that round, unless it cannot
        (somebody saw it, or another round took its place already).
        """
        made = {each["item"]: each for each in one["items"] if each["state"] == "done"}
        if corrects:  # the round that was voted stays as it is: the new one only has what was corrected
            return earlier, made
        if one.get("reopened") and one.get("round"):
            with contextlib.suppress(rounds.RoundError, formats.FormatError, OSError):
                its_round = rounds._replaceable(root, one["round"], home)
                there = {item["id"]: item.get("origin") for item in its_round["document"]["items"]}
                fresh = {name: each for name, each in made.items() if not (isinstance(there.get(name), dict) and there[name].get("plan") == plan_id and there[name].get("pass") == one["number"])}
                rounds._passes(its_round, {name: wanted[name] for name in fresh})
                if not any(other.get("replaces") == one["round"] for _, other, _ in _rounds_with_origins(root)):
                    return its_round, fresh
        return earlier, made

    def entries(one: dict, extra: dict) -> "list[dict]":
        base, made = made_from(one)
        out = []
        kept_folder = folder / f"pass-{one['number']}" / "kept"
        for identifier, old in ((item["id"], item) for item in base["document"]["items"]):
            if identifier in made:
                job = next(job for job in one["jobs"] if job["item"] == identifier)
                files = _files_of(made[identifier])
                same = {"identical": True} if _same_file(folder / f"pass-{one['number']}" / files["file"], base["folder"] / old["file"] if old.get("file") else None) else {}
                out.append({**_carried(old), "id": identifier, "subject": job["subject"], "family": document["family"], **files,
                            "origin": _origin(job, made[identifier], plan_id, extra["version"], {"pass": one["number"], "changed": _told(one["changes"][identifier], wanted[identifier]), **same}),
                            **recipes.sound_fields(job, extra["version"]), **({"provenance": made[identifier]["provenance"]} if isinstance(made[identifier].get("provenance"), dict) else {})})  # a sound drawn again says its new seed and words, not those of the one it replaces
            elif not corrects:
                out.append(_kept(root, base["folder"], old, kept_folder, document["family"]))
        return out

    def create(one: dict) -> dict:
        base, made = made_from(one)
        if corrects:
            return {"corrects": round_name, "only": [identifier for identifier in wanted if identifier in made]}
        return {"replaces": base["name"], "redone": {identifier: {**wanted[identifier], "how": wanted[identifier].get("how") or _how(one["changes"][identifier])} for identifier in wanted if identifier in made}}

    keep = any(number < rounds.MOST_PASSES for number in passes.values())  # a correction is the last word of the person, so the server is not kept for another one
    result = _go(root, folder, document, "redo", prepare, entries, create, keep_server, keep, home, pause_s, say, how_to_go_on, unasked)
    return _told_identical(root, result, changed, say)


def _same_file(new: Path, old: "Path | None") -> bool:
    """Whether the file that was made is, byte for byte (SHA-256), the file that it takes the place of. A file that cannot be read is not said to be the same."""
    if old is None:
        return False
    try:
        return hashlib.sha256(new.read_bytes()).hexdigest() == hashlib.sha256(old.read_bytes()).hexdigest()
    except OSError:
        return False


def _told_identical(root: Path, result: dict, changed: "dict[str, dict]", say: "Callable[[str], None]") -> dict:
    """Adds to the result of a redo the items that came out identical to the ones they replace: "identical" is {item id: what to make of it}, and the same words are said.

    A redone item is never refused for this, and the round keeps it (its origin says "identical": true, which the page shows next to it). What it says is
    what is most likely: a change that did not change the file was not used by whatever made it. The field is only there if some item is identical, and it is
    read from the round (only the items that this pass made), so a redo that is asked again (and was done) says it again.
    """
    name = result.get("round")
    if not isinstance(name, str):
        return result
    try:
        document = rounds.read(root / "keepcool" / "rounds" / name)
    except (formats.FormatError, OSError):
        return result
    found: "dict[str, str]" = {}
    for item in document["items"]:
        origin = item.get("origin")
        if item["id"] in changed and isinstance(origin, dict) and origin.get("identical") is True and origin.get("pass") == result.get("pass"):  # an item that failed in this pass is kept as an earlier pass left it
            what = changed[item["id"]]
            used = " and ".join(part for part, names in (("the seed", ("seed",)), ("the words", ("prompt", "negative"))) if any(name in what for name in names))
            found[item["id"]] = f"{item['id']} came out byte for byte the same as the one it replaces, although {used} changed: whatever makes it probably does not use {used}."
    if found:
        result["identical"] = found
        for text in found.values():
            say(text)
    return result


def _voted_round(root: Path, round_name: str, redone: "dict[str, str]") -> dict:
    """The voted round whose almost-right items are corrected: {"folder", "name", "document"}, as rounds._replaceable gives the round that is redone."""
    if not redone:
        raise GenerateError("say which items to correct, and why.")
    try:
        rounds._almost_right(root, round_name)  # it is voted and not cleaned away, and has items that were almost right
        folder = root / "keepcool" / "rounds" / round_name
        return {"folder": folder, "name": round_name, "document": rounds.read(folder)}
    except (rounds.RoundError, formats.FormatError, OSError) as error:
        raise GenerateError(str(error)) from None


def correct(
    project: "str | Path",
    round_name: str,
    *,
    items: "list[str] | None" = None,
    prompt: "dict[str, str] | None" = None,
    negative: "dict[str, str] | None" = None,
    home: "str | Path | None" = None,
    keep_server: "bool | None" = None,
    pause_s: float = 0.0,
    say: "Callable[[str], None]" = _say,
) -> dict:
    """Makes again what a person marked as almost right in a voted round, and makes the round that corrects it.

    The items are those of items, or all that were almost right. Each is made again with a new seed, and with the words that the person wrote
    added to its prompt (the note of the vote, as it is, unless prompt says other words for it: the prompt words are in English, and a note may not be);
    negative adds to the negative prompt. It is the redo of this module (the same plan, the same recipe and workflow or command, the same ceiling of the
    plan) on a round that was seen, so that the round it makes is the one that corrects the voted one: rounds.create(corrects=...), with only these items, each
    with what it was before and what was asked. No other yes is needed, because the person asked for it in the page; the plan's "at_most" holds all the same.
    """
    root = _project(project)
    try:
        asked = rounds._almost_right(root, round_name)
    except rounds.RoundError as error:
        raise GenerateError(str(error)) from None
    chosen = list(dict.fromkeys(items)) if items else list(asked)
    lacking = [identifier for identifier in chosen if identifier not in asked]
    if lacking:
        raise GenerateError(f'the round "{round_name}" has no item that was almost right with the id: {", ".join(lacking)}. Those that were: {", ".join(asked)}.')
    words = dict(prompt or {})
    stray = [identifier for identifier in (*words, *(negative or {})) if identifier not in chosen]
    if stray:
        raise GenerateError(f"--prompt and --negative name {', '.join(stray)}, which is not one of the items to correct.")
    for identifier in chosen:
        said = asked[identifier]["almost"].get("text")
        if identifier not in words and isinstance(said, str) and said.strip():
            words[identifier] = said.strip()
    redone = {identifier: "almost right" + (f": {asked[identifier]['almost']['text'].strip()}" if isinstance(asked[identifier]["almost"].get("text"), str) and asked[identifier]["almost"]["text"].strip() else "") for identifier in chosen}
    return redo(root, round_name, redone, prompt=words, negative=negative, new_seed=chosen, home=home, keep_server=keep_server, pause_s=pause_s, say=say, corrects=True)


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
    return {name: value for name, value in old.items() if name not in ("id", "type", "subject", "file", "frames", "large", "origin", "before", "parts")}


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
    if old.get("parts") is not None and old.get("frames"):  # the frames are as they were, so the parts still fit them
        source = (round_folder / old["parts"]).resolve() if formats.is_project_path(old["parts"]) else None
        if source is None or not source.is_relative_to(round_folder.resolve()) or not source.is_file():
            raise GenerateError(f'the parts of "{old["id"]}" are not in the round any more: {old["parts"]}.')
        target = into / old["id"] / "parts.json"
        inside.copy(root, source, target)
        entry["parts"] = target.relative_to(into.parent).as_posix()
    before = old.get("before")
    if isinstance(before, dict) and "file" in before and "almost" not in before and "frames" not in before:  # the approved picture that it was drawn again beside
        entry["before"] = {name: before[name] for name in ("round", "entry") if name in before}
        entry["before"]["file"] = copied(before["file"], "before-")
        if before.get("large"):
            entry["before"]["large"] = copied(before["large"], "before-large-")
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
        ("correct", "make again what was almost right in a round that was voted (a new seed, the person's words added to the prompt), and make the round that corrects it"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "plan":
            one.add_argument("--recipe", required=True, help="the name of the recipe")
            one.add_argument("--subject", action="append", dest="subjects", help="plan only this subject; may be repeated")
            one.add_argument("--all", action="store_true", help="plan the subjects that have an approved picture as well")
            one.add_argument("--kind", choices=formats.ROUND_KINDS, help="the kind of the round that comes of it (default choose; verdict if the plan only draws approved pictures again)")
            one.add_argument("--no-compare", action="store_true", help="do not draw a few approved pictures again to show them next to the old ones, though the model, the workflow or ComfyUI changed")
            one.add_argument("--label", help="a few words about this plan; the round and the jobs carry them")
            one.add_argument("--models-folder", help="the models folder of ComfyUI, if the machine config does not say")
            continue
        if action == "run":
            one.add_argument("--plan", required=True, help="the id of the plan")
            one.add_argument("--images", required=True, type=int, help="the number of pictures that the person said yes to: it must be the one in the plan")
        elif action == "correct":
            one.add_argument("--round", required=True, help="the round that was voted, with items that were almost right")
            one.add_argument("--item", action="append", dest="items", help="an item to correct; all that were almost right if none is given; may be repeated")
            one.add_argument("--prompt", action="append", default=[], metavar="ITEM=WORDS", help="the words to add to the prompt of an item, in English, instead of the note that was written (which is added as it is if this is not given)")
            one.add_argument("--negative", action="append", default=[], metavar="ITEM=WORDS", help="words to add to the negative prompt of an item")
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
            result = plan(options.project, options.recipe, subjects=options.subjects, include_approved=options.all, kind=options.kind, label=options.label, home=options.home, models_folder=options.models_folder, compare=not options.no_compare)
        elif options.action == "run":
            result = run(options.project, options.plan, options.images, home=options.home, keep_server=_flags(options), pause_s=options.pause_s)
        elif options.action == "correct":
            result = correct(options.project, options.round, items=options.items, prompt=_split(options.prompt, "prompt", "words"), negative=_split(options.negative, "negative", "words"), home=options.home, keep_server=_flags(options), pause_s=options.pause_s)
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
