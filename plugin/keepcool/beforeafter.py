"""Before and after: noticing that what draws the pictures changed, and choosing a few approved pictures to draw again.

When the model files, the workflow or the version of ComfyUI that a recipe draws with are not those that drew the approved pictures of its
family, a few of those pictures are drawn again with what is current and shown next to the old ones, so that a person can say whether the
change holds. This module does the recognising and the choosing; generate.py puts the pictures it chooses in the plan, so that the yes of
the person covers them, and draws them.

What it guarantees:

- A picture takes part only if the registry says a recipe of this project drew it from a model (an image whose origin names the recipe,
  the workflow, the seed, the words, the parameters and at least one model file), and its files are there. Animations, and pictures that
  came from a command or a folder of the project, never do.
- A field that an old approval does not have never makes a change: with no fingerprints in its origin the model files count as they were
  (their names are still compared: a recipe that names another checkpoint has changed the model), and with no version of ComfyUI in it the
  version counts as the same. A fingerprint or a version that is not known now says nothing either.
- Two pictures of each family are chosen, the latest approved, of different subjects when there are enough; one picture for each style
  when the pictures that changed have more than one style. Never more than MOST_PER_RUN in a run.
- Only the latest approval of a subject is looked at, and one that a later approval says it was drawn again beside is not: the registry
  keeps old approvals, and a change that was drawn again and approved is not proposed again (is_decided is where a recorded verdict will be asked).
- A picture is drawn again with the seed, the words, the parameters and the style of its origin, and with what is current for the rest
  (recipes.again_jobs says exactly what), so that what differs is what changed.

Standard library only.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any, Callable

from . import formats, inside, pixel, recipes, rounds

#: How many pictures are drawn again for one family, and in one run, at the most.
PER_FAMILY = 2
MOST_PER_RUN = 8


def _usable(root: Path, entry: dict, recipe: str) -> "dict | None":
    """The origin of a registry entry if it is a picture that a recipe drew from a model and that can be drawn again, else None."""
    origin = entry.get("origin")
    files = entry.get("files")
    if entry.get("type") != "image" or not isinstance(origin, dict) or not isinstance(files, dict) or not isinstance(files.get("file"), str):
        return None
    for name in ("recipe", "workflow"):
        if not isinstance(origin.get(name), dict):
            return None
    if origin["recipe"].get("name") != recipe or not isinstance(origin["workflow"].get("sha256"), str):
        return None
    models = origin.get("models")
    if not isinstance(models, list) or not models or not all(isinstance(name, str) for name in models):
        return None
    if not isinstance(origin.get("subject"), str) or type(origin.get("seed")) is not int:
        return None
    if "style" in origin and not isinstance(origin["style"], str):
        return None
    for name in ("file", "large"):
        if name in files:
            try:
                path = inside.place(root, root / files[name]) if isinstance(files[name], str) else None
            except inside.Outside:
                return None
            if path is None or not path.is_file():
                return None
    return origin


def _approved(root: Path, family: str) -> "list[dict]":
    """The approved pictures of the family, oldest first (the order of the registry, which only grows, breaks a tie of times)."""
    path = root / "keepcool" / "registry.json"
    if not path.is_file():
        return []
    entries = formats.read(path, "registry")["approved"]
    wanted = [entry for entry in entries if entry["family"] == family or rounds.slug(entry["family"]) == rounds.slug(family)]
    return sorted(wanted, key=lambda entry: str(entry.get("approved", "")))


def _link(root: Path, entry: dict) -> dict:
    """What a redone picture says of the approved one it is shown next to: the files are those of the registry, from the folder of the project,
    with the SHA-256 of each, so that a file that was changed at the same place is not shown as the picture that was approved."""
    found = {"entry": entry["id"], "round": entry["round"], "item": entry["item"], "file": entry["files"]["file"]}
    if isinstance(entry["files"].get("large"), str):
        found["large"] = entry["files"]["large"]
    for name in ("file", "large"):
        if name in found:
            found[f"{name}_sha256"] = hashlib.sha256((root / found[name]).read_bytes()).hexdigest()
    return found


def is_decided(project: "str | Path", family: str, entry: dict, changes: dict) -> bool:
    """Whether a person already said what they think of this change for this approved picture, so that it is not proposed again.

    Nothing records that yet (what the verdict of a before-and-after decides, and how a kept or rejected combination is written down and
    recalled, is for the task of the verdict), so the answer is always "not decided". It is the one place that record will be asked.
    """
    return False


def _superseded(entries: "list[dict]") -> "set[str]":
    """The ids of the approved pictures that a later approval stands in for: any of the same subject that came after (a change that was drawn
    again for a subject and approved is shown for it), and any that a later approval says in its origin that it was drawn again beside.

    The registry keeps every approval, and only the latest of a subject is what the project has. The entries are oldest first.
    """
    latest: "dict[str, str]" = {}
    gone: "set[str]" = set()
    for entry in entries:
        latest[entry["subject"]] = entry["id"]
        origin = entry.get("origin")
        beside = origin.get("compare") if isinstance(origin, dict) else None
        if isinstance(beside, dict) and isinstance(beside.get("entry"), str):
            gone.add(beside["entry"])
    gone.update(entry["id"] for entry in entries if latest[entry["subject"]] != entry["id"])
    return gone


def _pixel_as_drawn(root: Path, origin: dict, job: dict) -> "str | None":
    """Makes the job small as the approved picture was (job["pixel_settings"]); the reason, in words, if that cannot be done any more.

    A picture whose origin keeps the settings it was made small with is made small with those. A picture that was not made small is not now.
    One whose origin keeps only a fingerprint of the settings can use the settings of today only if they have that fingerprint.
    """
    made = origin.get("pixel")
    if not isinstance(made, dict):
        job["pixel_settings"] = {}
        return None
    if isinstance(made.get("used"), dict):
        job["pixel_settings"] = copy.deepcopy(made["used"])
        return None
    try:
        current, _ = pixel.settings_for(root, job["style"], job["family"], job["subject"], job["recipe"]["name"])
    except (pixel.PixelError, formats.FormatError, OSError):
        current = {}
    if pixel.is_on(current, job["family"]) and pixel.settings_digest(current, job["family"]) == made.get("settings"):
        return None
    return "it was made small with pixel art settings that are not those of the style and the recipe now, and its origin does not keep them, so the same cannot be done again"


def _changes(job: dict, origin: dict, now: "Callable[[list[str]], dict[str, str | None]]", version: "str | None") -> dict:
    """What differs between what draws a picture now (the job) and what drew the approved one (its origin), apart from the rest."""
    found: dict = {}
    before = origin["workflow"]
    if before.get("sha256") != job["workflow"]["sha256"]:
        found["workflow"] = {"name": job["workflow"]["name"], "was": before.get("sha256"), "now": job["workflow"]["sha256"]}
    fingerprints = origin.get("fingerprints") if isinstance(origin.get("fingerprints"), dict) else {}
    models = []
    for name in job["models"]:
        if name not in origin["models"]:
            models.append({"file": name, "was": None, "now": now([name]).get(name)})
        elif name in fingerprints:
            sha = now([name]).get(name)
            if isinstance(sha, str) and sha != fingerprints[name]:
                models.append({"file": name, "was": fingerprints[name], "now": sha})
    models += [{"file": name, "was": fingerprints.get(name), "now": None} for name in origin["models"] if name not in job["models"]]
    if models:
        found["models"] = models
    if isinstance(origin.get("comfyui"), str) and version is not None and origin["comfyui"] != version:
        found["comfyui"] = {"was": origin["comfyui"], "now": version}
    return found


def _summary(changed: "list[dict]") -> dict:
    """What changed for the family, from the pictures it changed for: the models (each once), the workflow, the versions."""
    models: "dict[str, dict]" = {}
    workflow: dict = {}
    versions: "dict[str, str]" = {}
    for each in changed:
        for model in each["changes"].get("models", []):
            models.setdefault(model["file"], {"file": model["file"], "was": [], "now": model["now"]})
            if model["was"] not in models[model["file"]]["was"]:
                models[model["file"]]["was"].append(model["was"])
        if "workflow" in each["changes"]:
            found = each["changes"]["workflow"]
            workflow.setdefault("name", found["name"])
            workflow["now"] = found["now"]
            workflow.setdefault("was", [])
            if found["was"] not in workflow["was"]:
                workflow["was"].append(found["was"])
        if "comfyui" in each["changes"]:
            versions[each["changes"]["comfyui"]["was"]] = each["changes"]["comfyui"]["now"]
    summary: dict = {}
    if models:
        summary["models"] = list(models.values())
    if workflow:
        summary["workflow"] = workflow
    if versions:
        summary["comfyui"] = {"was": sorted(versions), "now": next(iter(versions.values()))}
    return summary


def _chosen(changed: "list[dict]") -> "list[dict]":
    """The pictures to draw again: the latest, two for the family or one for each style if there is more than one, of other subjects first."""
    latest_first = list(reversed(changed))
    styles = list(dict.fromkeys(each["origin"].get("style") for each in latest_first))
    pool: "list[dict]" = []
    if len(styles) > 1:
        for style in styles:
            pool.append(next(each for each in latest_first if each["origin"].get("style") == style))
        pool = sorted(pool, key=latest_first.index)
        wanted = MOST_PER_RUN
    else:
        pool = latest_first
        wanted = PER_FAMILY
    first, second = [], []
    seen: "set[str]" = set()
    for each in pool:
        (second if each["origin"]["subject"] in seen else first).append(each)
        seen.add(each["origin"]["subject"])
    return (first + second)[: min(wanted, MOST_PER_RUN)]


def propose(
    project: "str | Path",
    recipe: str,
    family: str,
    taken: "list[dict]",
    now: "Callable[[list[str]], dict[str, str | None]]",
    version: "Callable[[], tuple[str | None, str | None]]",
) -> dict:
    """The approved pictures of the family to draw again, and what changed: {"jobs", "pictures", "changed", "notes"}; "jobs" is empty if nothing did.

    taken are the jobs that the plan draws anyway: a subject that is among them is not drawn again here. now(names) says the fingerprints
    of the model files of this machine ({name: sha256 or None}); version() the version of the server that will draw and why it is not known if it
    is not: (version, None) or (None, why) (it is asked only if an approved picture says one). The jobs say "compare" (what registry.json says of the approved picture).
    """
    root = Path(project).resolve()
    notes: "list[str]" = []
    drawn = {job["subject"] for job in taken}
    every = _approved(root, family)
    gone = _superseded(every)
    found = [(entry, origin) for entry in every if entry["id"] not in gone and (origin := _usable(root, entry, recipe)) is not None and origin["subject"] not in drawn]
    if not found:
        return {"jobs": [], "pictures": [], "changed": {}, "notes": notes}
    answers = recipes.again_jobs(root, recipe, [origin for _, origin in found])
    running: "str | None" = None
    why_not: "str | None" = None
    asked = False
    changed: "list[dict]" = []
    for (entry, origin), (job, _) in zip(found, answers):
        if job is None:
            continue
        if not asked and isinstance(origin.get("comfyui"), str):
            (running, why_not), asked = version(), True
        found_changes = _changes(job, origin, now, running)
        if found_changes and not is_decided(root, family, entry, found_changes):
            problem = _pixel_as_drawn(root, origin, job)
            if problem:
                notes.append(f"The approved picture {formats._show(entry['id'])} is not drawn again: {problem}.")
                continue
            job["compare"] = _link(root, entry)
            changed.append({"job": job, "entry": entry, "origin": origin, "changes": found_changes})
    if asked and running is None:
        notes.append(f"The version of ComfyUI could not be asked of the server ({why_not}), so it was not compared with the one that drew the approved pictures: start ComfyUI (python kc.py comfy start) and make the plan again to compare it too.")
    seen_items: "set[str]" = {job["item"] for job in taken}
    unique = []
    for each in reversed(changed):  # of two approvals of the same subject and seed, the latest
        if each["job"]["item"] not in seen_items:
            seen_items.add(each["job"]["item"])
            unique.append(each)
    unique.reverse()
    chosen = _chosen(unique)
    return {
        "jobs": [each["job"] for each in chosen],
        "pictures": [{"item": each["job"]["item"], "subject": each["job"]["subject"], "seed": each["job"]["seed"], "style": each["origin"].get("style"), "approved": each["entry"]["id"], "changed": sorted(each["changes"])} for each in chosen],
        "changed": _summary(unique),
        "notes": notes,
    }


def jobs_for(project: "str | Path", recipe: str, entries: "list[str]") -> "list[dict]":
    """The jobs that draw again the approved pictures with these ids, as they are made now (what a plan is checked against before it is drawn).

    RecipeError if one of them is not a picture that can be drawn again any more.
    """
    root = Path(project).resolve()
    by_id: "dict[str, dict]" = {}
    path = root / "keepcool" / "registry.json"
    if path.is_file():
        by_id = {entry["id"]: entry for entry in formats.read(path, "registry")["approved"]}
    wanted = []
    for name in entries:
        entry = by_id.get(name)
        origin = _usable(root, entry, recipe) if entry is not None else None
        if entry is None or origin is None:
            raise recipes.RecipeError(f"the approved picture {formats._show(name)} is not one that can be drawn again any more")
        wanted.append((entry, origin))
    jobs = []
    for (entry, origin), (job, why) in zip(wanted, recipes.again_jobs(root, recipe, [origin for _, origin in wanted])):
        if job is None:
            raise recipes.RecipeError(f"the approved picture {formats._show(entry['id'])} cannot be drawn again: {why}")
        problem = _pixel_as_drawn(root, origin, job)
        if problem:
            raise recipes.RecipeError(f"the approved picture {formats._show(entry['id'])} cannot be drawn again: {problem}")
        job["compare"] = _link(root, entry)
        jobs.append(job)
    return jobs
