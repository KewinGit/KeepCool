"""The models a project needs, where they are on this machine, and fetching the ones that are missing.

A project lists the models it needs under "models" in keepcool/keepcool.json: the file, the folder inside the models folder
of ComfyUI, where to download it, the SHA-256 fingerprint and the size it must have, and its licence. The models are kept
once, in the models folder of ComfyUI, and every project uses them from there. The folder comes from "models_folder" in the
config.json of the .keepcool folder of the user, or from the caller.

report() says, for each model of a project, whether it is there, whether it is the file that was declared, what its licence
asks, and how much is left to download. The fingerprint of a big file takes a while to compute, so it is computed once and
kept in models.json, in the .keepcool folder, with the size and time the file had then: it is computed again only if those
change, or when the caller asks for a check.

download() fetches models, and only models whose name and exact size the caller gives as already shown to the person: a yes
cannot cover something other than what was shown. What it does and does not trust:

- The first request goes to the address in keepcool.json, over https only, to the host in that address. Nothing is sent
  that identifies the person: no credentials, no cookies, no proxy from the environment, and an address with a name and a
  password in it is refused.
- A redirect is followed (up to five), because the sites that host models send the file from their storage hosts, but only
  to an https address (never down to http), and without anything added. Any https host may therefore serve the bytes, so
  the bytes are not trusted for where they came from: what decides is the fingerprint declared in keepcool.json, which
  is checked on the whole file before it is moved into place, and a model that is declared without one is not downloaded.
- The size is checked as the file arrives, and the transfer stops as soon as it is more than declared.
- The file is written next to its place, as <name>.<declared sha256>.part. A .part left by an interrupted download is resumed with a Range
  request, and is only read: its name comes from a fingerprint that is public, so another project may have written it, or may
  want it gone. The bytes that come after it go into one new file beside it, whose name says the address and the size they are
  declared with, so that no other project writes into it: <name>.<declared sha256>.<address>.after-<bytes>.part. The two are joined only if
  the fingerprint of both together is right. If it is not, or if the server sends the whole file instead of the rest, the
  new file holds the model from its first byte (<name>.<declared sha256>.<address>.part), and the old one is left for the person to delete.
  The finished file is moved into place only if its fingerprint is right, and never over a file that is there. Where no
  .part was there before, a wrong fingerprint deletes what was downloaded and says so.
- Two downloads of the same file at once: the second waits a little (locks.WAIT_S), then is refused.

unused() says which models KeepCool downloaded that no project of this machine needs any more. It deletes nothing, ever.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from . import formats, inside, locks
from .trust import default_home

#: The schemes a download may use: https only. Tests set this to True to reach a small server on this machine over http;
#: even then only a host that is this machine is reached over http.
ALLOW_LOOPBACK_HTTP = False

_LOOPBACK = ("127.0.0.1", "localhost", "::1")

#: How much is read at a time from the network and from a file being fingerprinted.
CHUNK = 1024 * 1024
HASH_CHUNK = 4 * 1024 * 1024

#: How long one request, or a wait for the next piece, may take; how many redirects are followed; how often a line of
#: progress is written.
REQUEST_S = 30.0
MAX_REDIRECTS = 5
PROGRESS_S = 5.0

#: A download that brings fewer bytes a second than this, over a whole window of this many seconds, is stopped: the time limit of a
#: request is for each piece of the answer, so a server that sends a byte now and then would otherwise hold the download for ever.
SLOW_WINDOW_S = 60.0
SLOWEST_BYTES_PER_S = 10_000

STARTER = Path(__file__).with_name("starter_models.json")

_REDIRECTS = (301, 302, 303, 307, 308)


class ModelsError(ValueError):
    """Something cannot be done as asked. The message says what, and what to do."""


class _CanGoOn(ModelsError):
    """A download that stopped part of the way (cut, or too slow): what there is is kept, and the same command goes on from it."""


def _say(text: str) -> None:
    print(f"keepcool: {text}", file=sys.stderr, flush=True)


def _size(count: "int | None") -> str:
    if count is None:
        return "an unknown size"
    for unit, step in (("GB", 1000**3), ("MB", 1000**2), ("KB", 1000)):
        if count >= step:
            return f"{count / step:.1f} {unit}"
    return f"{count} bytes"


# What a project and this machine say


def _project(project: "str | Path") -> Path:
    path = Path(project).resolve()
    if not path.is_dir():
        raise ModelsError(f"{path}: the project must be a folder that exists.")
    return path


def _schemes() -> "tuple[str, ...]":
    return ("https", "http") if ALLOW_LOOPBACK_HTTP else ("https",)


def _norm(key: str) -> str:
    """A key as a file system compares names: Windows does not tell Model.gguf from model.gguf."""
    return os.path.normcase(key)


def _models_folder(home: Path, given: "str | Path | None") -> Path:
    """The models folder of ComfyUI: the one given, else the one in the config of this machine. It must exist."""
    if given is None:
        try:
            given = formats.read(home / "config.json", "machine").get("models_folder")
        except FileNotFoundError:
            given = None
    if given is None or not str(given).strip():
        raise ModelsError(
            "KeepCool does not know where ComfyUI keeps its models. Give the folder with --models-folder, or write it once with: "
            "python kc.py comfy config --models-folder FOLDER"
        )
    folder = Path(given)
    if not folder.is_absolute():
        raise ModelsError(f"{folder}: the models folder must be a full path, not one that depends on where this runs.")
    if not folder.is_dir():
        raise ModelsError(f"{folder}: the models folder is not a folder that exists.")
    return folder


class _Model:
    """One model a project lists: what it says, what is wrong with it, and where it would be."""

    def __init__(self, raw: Any) -> None:
        self.problems = formats.model_problems(raw, schemes=_schemes())
        self.entry: dict = raw if isinstance(raw, dict) else {}
        # Where a model goes is known only if its file and folder are plain names, whatever else is wrong with the entry.
        usable = isinstance(raw, dict) and not formats.name_problem(raw.get("file")) and not formats.model_folder_problem(raw.get("folder"))
        self.file: "str | None" = raw["file"] if usable else None
        self.folder: "str | None" = raw["folder"] if usable else None
        sha, size = self.entry.get("sha256"), self.entry.get("bytes")
        self.sha256: "str | None" = sha.lower() if isinstance(sha, str) and not formats.model_problems({"file": "a.gguf", "folder": "a", "sha256": sha}) else None
        self.bytes: "int | None" = size if type(size) is int and size > 0 else None

    @property
    def key(self) -> "str | None":
        """The file as it is told in the machine config: folder and name, with "/"."""
        return f"{self.folder}/{self.file}" if self.file is not None else None

    def place(self, models_folder: Path) -> Path:
        assert self.file is not None and self.folder is not None
        return models_folder.joinpath(*self.folder.split("/"), self.file)

    def why_not_downloaded(self) -> "str | None":
        """Why KeepCool will not download it, in a sentence; None if it can."""
        if self.problems:
            return "its entry in keepcool.json is not right: " + "; ".join(self.problems)
        if "url" not in self.entry:
            return "no url is declared, so nobody knows where to get it from"
        if self.sha256 is None:
            return "no fingerprint (sha256) is declared: KeepCool downloads only what it can check, so the fingerprint is needed"
        if self.bytes is None:
            return "no size (bytes) is declared: the person must be shown how much it weighs before it is downloaded"
        return None


def _part_of(place: Path, sha256: "str | None") -> Path:
    """Where the bytes of a download are kept until they are all there: next to the place, and named after the whole fingerprint that is declared (not its first digits: a project may declare any digits it likes).

    A partial file that another program left, or that another project keeps for a model of the same name that declares another
    fingerprint, is not this one, so it is never resumed or deleted.
    """
    return place.with_name(f"{place.name}.{sha256}.part" if sha256 else f"{place.name}.part")


def _new_parts(place: Path, model: _Model, have: int) -> "tuple[Path, Path]":
    """The one new file that a download puts beside a partial file that was there before it: the one for the bytes after it, and the one for the whole model if it has to be started over.

    Only one of the two is there at a time. Both names say the address and the size that the project declares, so a project that declares others never comes to them.
    """
    address = hashlib.sha256(f"{model.entry.get('url')}\n{model.bytes}".encode("utf-8")).hexdigest()[:16]
    return place.with_name(f"{place.name}.{model.sha256}.{address}.after-{have}.part"), place.with_name(f"{place.name}.{model.sha256}.{address}.part")


#: How the name of the file for the bytes after an old partial file ends; without it the name is that of the file for the whole model.
_AFTER = re.compile(r"\.after-[0-9]+\.part\Z")


def _bytes_of(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


def _models_of(root: Path) -> "list[_Model]":
    path = root / "keepcool" / "keepcool.json"
    if not path.is_file():
        raise ModelsError(f'{path}: this project has no keepcool/keepcool.json yet: run "setup create" first.')
    return [_Model(raw) for raw in formats.read(path, "config").get("models", [])]


def _known(home: Path) -> "dict[str, dict]":
    """What this machine remembers of the models it has seen, by key; nothing if it has not seen any."""
    try:
        document = formats.read(home / "models.json", "models")
    except FileNotFoundError:
        return {}
    return {_norm(f"{entry['folder']}/{entry['file']}"): entry for entry in document["models"]}


def _remember(home: Path, items: "list[dict]") -> None:
    """Puts what was computed or done in models.json, in place of what was there for the same file. One writer at a time."""
    if not items:
        return
    home.mkdir(parents=True, exist_ok=True)
    path = home / "models.json"
    with locks.alone(path):
        known = _known(home)
        for item in items:
            key = _norm(f"{item['folder']}/{item['file']}")
            before = known.get(key, {})
            entry = {name: item[name] for name in ("file", "folder", "sha256", "bytes", "mtime_ns")}
            entry["downloaded"] = item.get("downloaded", before.get("downloaded", False))
            when = item.get("downloaded_at", before.get("downloaded_at"))
            if when:
                entry["downloaded_at"] = when
            known[key] = entry
        formats.write(path, "models", {"models": list(known.values())})


def _fingerprint(path: Path, label: str, *after: Path) -> str:
    """The SHA-256 of a file (and of those that come after it, as if they were one), as lowercase hexadecimal. A line of progress every few seconds, for the files that are big."""
    digest, done, last = hashlib.sha256(), 0, time.monotonic()
    for each in (path, *after):
        with open(each, "rb") as source:
            while block := source.read(HASH_CHUNK):
                digest.update(block)
                done += len(block)
                if time.monotonic() - last >= PROGRESS_S:
                    _say(f"{label}: computing the fingerprint, {_size(done)} read")
                    last = time.monotonic()
    return digest.hexdigest()


# What there is


def report(project: "str | Path", *, home: "str | Path | None" = None, models_folder: "str | Path | None" = None, check: bool = False) -> dict:
    """What each model the project needs looks like on this machine. Nothing is changed but what this machine remembers.

    For each model, in the order of keepcool.json: "file", "folder", "state" ("there", "missing", or "not usable" if its entry
    cannot be understood, with "problems"), "bytes" (declared) and "size" (of the file there), "partial" (bytes that an
    interrupted download left, in the .part and in the new file beside it), "fingerprint" ("right" or "wrong" if one is declared and the file is there, else "not
    declared" or null), "sha256" (the one computed, if it was), "license", "warnings" in words (a licence that is not for
    commercial use, or not known; a file that is not the declared one), "can_download" with "why_not" when it cannot, and
    "to_download" (the bytes still to fetch). Also "to_download_bytes" for all of them, and "notes".

    The fingerprint of a file is computed when one is declared, once: the result is remembered with the size and the time
    of modification of the file, and computed again only if either changes. A file of another size than the declared one is
    wrong at once, without computing anything. check=True computes every fingerprint again. The list of the models of this
    project in config.json of the machine is brought up to date.
    """
    root = _project(project)
    home = Path(home) if home is not None else default_home()
    folder = _models_folder(home, models_folder)
    models = _models_of(root)
    known, found, remembered, notes, total = _known(home), [], [], [], 0
    for model in models:
        license = model.entry.get("license") if isinstance(model.entry.get("license"), dict) else None
        item: dict = {
            "file": model.file or (model.entry.get("file") if isinstance(model.entry.get("file"), str) else None),
            "folder": model.folder or (model.entry.get("folder") if isinstance(model.entry.get("folder"), str) else None),
            "state": "not usable",
            "bytes": model.bytes,
            "size": None,
            "partial": None,
            "fingerprint": None,
            "sha256": None,
            "license": license,
            "warnings": _license_warnings(license),
            "problems": list(model.problems),
            "to_download": 0,
        }
        if model.file is not None:
            place = model.place(folder)
            part = _part_of(place, model.sha256)
            if place.is_dir():
                item["problems"].append(f"{place}: this is a folder, and a model is a file")
            elif place.is_file():
                item["state"] = "there"
                _check_file(model, item, place, known, remembered, check)
            else:
                item["state"] = "missing"
                item["partial"] = part.stat().st_size if part.is_file() else None
                if model.bytes is not None and model.sha256 is not None and (item["partial"] or 0) < model.bytes:  # and what a download put beside it
                    rest, whole = _new_parts(place, model, item["partial"] or 0)
                    item["partial"] = _bytes_of(whole) or (item["partial"] or 0) + _bytes_of(rest) or item["partial"]
                if model.bytes is not None:
                    kept = item["partial"] or 0
                    item["to_download"] = model.bytes - (kept if kept <= model.bytes else 0)  # one that is larger than the model is of no use, and is left as it is
                    total += item["to_download"]
                    if kept > model.bytes:
                        notes.append(f"{part}: a partial file of {kept} bytes, more than the {model.bytes} declared for {model.key}. It is left as it is and the download refuses until it is deleted by hand.")
        why = model.why_not_downloaded()
        item["can_download"] = item["state"] == "missing" and why is None
        item["why_not"] = why if item["state"] != "there" else None
        found.append(item)
    unknown_size = sum(1 for item in found if item["state"] == "missing" and item["bytes"] is None)
    if unknown_size:
        notes.append(f"{unknown_size} missing model(s) have no declared size, so the total to download is more than it says.")
    _remember(home, remembered)
    notes += _old_partials(folder, models)
    notes += _other_partials(folder, models)
    notes += _note_in_machine(home, root, [model.key for model in models if model.key])
    return {"project": str(root), "models_folder": str(folder), "models": found, "to_download_bytes": total, "notes": notes}


def _plain_name(name: Any) -> bool:
    """Whether a model file name from a workflow is a relative path that stays under the folder it is looked for in."""
    if not isinstance(name, str) or not name.strip() or "\0" in name or ":" in name or name.startswith(("/", "\\")):
        return False
    return ".." not in re.split(r"[\\/]", name)


def _place_of(name: str, declared: "dict[str, _Model]", folder: Path) -> "tuple[Path, str, str] | None":
    """Where the model file of this name is, the folder (inside the models folder) it is counted in and its own name; None if it is nowhere.

    A name with a folder in it (sdxl/x.safetensors, or SDXL\\x.safetensors as ComfyUI names it on Windows) is counted in the folder with that part added.

    A model that keepcool.json lists is where that says. Any other (a LoRA that the workflow loads, say) is the first of the folders
    of the models folder that has a file of that name, in alphabetical order.
    """
    model = declared.get(name)
    if model is not None and model.file is not None and model.folder is not None:
        return model.place(folder), model.folder, model.file
    if not _plain_name(name):
        return None
    parts = name.replace("\\", "/").split("/")
    try:
        tops = sorted(each for each in folder.iterdir() if each.is_dir())
    except OSError:
        return None
    for top in tops:
        place = top.joinpath(*parts)
        if place.is_file():
            return place, "/".join([top.name, *parts[:-1]]), parts[-1]
    return None


def fingerprints(project: "str | Path", names: "list[str]", *, home: "str | Path | None" = None, models_folder: "str | Path | None" = None) -> "dict[str, str | None]":
    """The SHA-256 of each model file named (as a workflow names it), for the files of this machine; None for one that is not a file here.

    It serves the origin of a picture, which says which model files drew it. The fingerprint of a big file takes a while, so the one that
    this machine remembers (models.json, kept with the size and the time of the file) is used while the file is as it was, and a new one is
    computed, and remembered, only when the file is new or changed. It is the same memory report() uses, whether keepcool.json lists
    the model or not. Nothing is downloaded or changed but that memory. ModelsError if no models folder is known.
    """
    root = _project(project)
    home = Path(home) if home is not None else default_home()
    folder = _models_folder(home, models_folder)
    try:
        declared = {model.file: model for model in _models_of(root) if model.file}
    except ModelsError:
        declared = {}
    known, found, remembered = _known(home), {}, []
    for name in dict.fromkeys(names):
        where = _place_of(name, declared, folder)
        if where is None or not where[0].is_file():
            found[name] = None
            continue
        place, kept_in, own = where
        stat = place.stat()
        before = known.get(_norm(f"{kept_in}/{own}"))
        if before is not None and before["bytes"] == stat.st_size and before["mtime_ns"] == stat.st_mtime_ns:
            found[name] = before["sha256"]
            continue
        found[name] = _fingerprint(place, name)
        if not formats.name_problem(own) and not formats.model_folder_problem(kept_in):  # what the memory cannot hold is computed again next time
            remembered.append({"file": own, "folder": kept_in, "sha256": found[name], "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns})
    _remember(home, remembered)
    return found


def _old_partials(folder: Path, models: "list[_Model]") -> "list[str]":
    """One note for each partial download that an earlier version left next to a model of this project: <name>.part or <name>.<first 8 hexadecimal digits of the fingerprint>.part.

    They are not resumed any more (the name of a partial file now has the whole fingerprint), so they only take room. They are told, with their size, so that the person can delete them; KeepCool never does.
    """
    notes, seen = [], set()
    for model in models:
        if model.file is None:
            continue
        place = model.place(folder)
        old = re.compile(re.escape(place.name) + r"(\.[0-9a-f]{8})?\.part")
        try:
            names = sorted(path for path in place.parent.iterdir() if old.fullmatch(path.name))
        except OSError:
            continue
        for path in names:
            if path in seen or path == _part_of(place, model.sha256) or not path.is_file() or inside.is_link(path):
                continue
            seen.add(path)
            notes.append(f"{path} ({_size(path.stat().st_size)}) is a partial download left by an earlier version of KeepCool. It is not resumed any more, and KeepCool does not delete it: delete it if you do not need it.")
    return notes


def _other_partials(folder: Path, models: "list[_Model]") -> "list[str]":
    """One note for each partial file of a model of this project that no download of it goes on from: the partial file of a model that is in its place, and a new file that a download put beside one (_new_parts) and that is not the one it would use now."""
    notes, seen = [], set()
    for model in models:
        if model.file is None or model.sha256 is None:
            continue
        place = model.place(folder)
        part = _part_of(place, model.sha256)
        rest, whole = _new_parts(place, model, _bytes_of(part))
        used = set() if place.exists() else {part, whole if _bytes_of(whole) else rest}
        named = re.compile(re.escape(f"{place.name}.{model.sha256}") + r"(\.[0-9a-f]{16}(\.after-[0-9]+)?)?\.part")
        try:
            names = sorted(path for path in place.parent.iterdir() if named.fullmatch(path.name))
        except OSError:
            continue
        for path in names:
            if path in seen or path in used or not path.is_file() or inside.is_link(path):
                continue
            seen.add(path)
            notes.append(f"{path} ({_size(path.stat().st_size)}) is a partial download that no download of {model.key} goes on from now (the model is there, or another project or an earlier try left it). KeepCool does not delete it: delete it by hand if you do not need it.")
    return notes


def _license_warnings(license: "dict | None") -> "list[str]":
    if license is None:
        return ["The licence of this model is not known: keepcool.json does not say. Read the page of the model before using what it makes in anything that is sold."]
    name = license.get("name") or "unnamed"
    if license.get("commercial") is False:
        return [f"The licence ({name}) is not for commercial use: what this model makes must not go into anything that is sold."]
    if license.get("commercial") is None:
        return [f"The licence ({name}) does not say if commercial use is allowed: read it before using what this model makes in anything that is sold."]
    return []


def _check_file(model: _Model, item: dict, place: Path, known: "dict[str, dict]", remembered: "list[dict]", check: bool) -> None:
    """Fills the size and the fingerprint of a model that is there. A fingerprint is computed only when it is needed."""
    found = place.stat()
    item["size"] = found.st_size
    if model.sha256 is not None and model.bytes is not None and found.st_size != model.bytes:
        item["fingerprint"] = "wrong"
        item["warnings"].append(f"The file is {found.st_size} bytes and the model is declared as {model.bytes}: it is not the declared model. Do not use it.")
        return
    before = known.get(_norm(model.key or ""))
    fresh = before is not None and before["bytes"] == found.st_size and before["mtime_ns"] == found.st_mtime_ns
    if fresh and not check:
        sha = before["sha256"]
    elif model.sha256 is not None or check:
        sha = _fingerprint(place, item["file"])
        remembered.append({"file": model.file, "folder": model.folder, "sha256": sha, "bytes": found.st_size, "mtime_ns": found.st_mtime_ns})
    else:
        sha = None
    item["sha256"] = sha
    if model.sha256 is None:
        item["fingerprint"] = "not declared"
        item["warnings"].append("keepcool.json declares no fingerprint for this model, so there is no telling if it is the model it should be.")
    elif sha == model.sha256:
        item["fingerprint"] = "right"
    else:
        item["fingerprint"] = "wrong"
        item["warnings"].append("The fingerprint of the file is not the declared one: it is not the declared model. Do not use it.")


def _same_place(one: Any, other: Path) -> bool:
    return isinstance(one, str) and os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def _note_in_machine(home: Path, root: Path, keys: "list[str]") -> "list[str]":
    """Writes the models this project uses in its entry of the project list of this machine, if it has one. Returns notes."""
    path = home / "config.json"
    if not path.is_file():
        return []
    try:
        with locks.alone(path):
            machine = formats.read(path, "machine")
            projects = list(machine.get("projects", []))
            for position, entry in enumerate(projects):
                if _same_place(entry.get("path"), root):
                    if entry.get("models") != keys:
                        projects[position] = {**entry, "models": keys}
                        formats.write(path, "machine", {**machine, "projects": projects})
                    return []
    except (OSError, formats.FormatError) as error:
        return [f"The models of this project could not be written in the list of projects of this machine: {error}"]
    return []


# Downloading


def download(
    project: "str | Path",
    files: "list[str]",
    yes_to: "list[str]",
    *,
    home: "str | Path | None" = None,
    models_folder: "str | Path | None" = None,
) -> "list[dict]":
    """Downloads these models of the project, each only if the yes covers it: yes_to has "NAME=BYTES" for each.

    A name is the file, or "folder/file" if two models of the project have the same file. The yes must name it as it was
    asked for and give exactly the size declared in keepcool.json, which is the size that was shown. Everything is checked
    before anything is downloaded; a ModelsError says what, and nothing was fetched. Then the models are fetched one after
    the other, and a failure stops the rest. Each result: "file", "folder", "state" ("downloaded", "already there", "failed"
    or "not tried"), and "path", "bytes", "sha256" or "problem". See the top of this file for what is trusted and checked.
    """
    root = _project(project)
    home = Path(home) if home is not None else default_home()
    if not files:
        raise ModelsError("say which models to download, with --file NAME.")
    agreed = _agreed(yes_to)
    folder = _models_folder(home, models_folder)
    models = _models_of(root)
    chosen: "list[_Model]" = []
    for name in dict.fromkeys(files):
        model = _find(models, name)
        if model in chosen:
            continue
        why = model.why_not_downloaded()
        if why:
            raise ModelsError(f"nothing was downloaded: {name} cannot be: {why}.")
        if agreed.get(name) != model.bytes:
            said = f"covers {agreed[name]} bytes" if name in agreed else "does not cover it"
            raise ModelsError(
                f"nothing was downloaded: {name} weighs {model.bytes} bytes, and the yes {said}. "
                f'The yes must give the name and the size that were shown to the person, as --yes-to "{name}={model.bytes}".'
            )
        chosen.append(model)
    results: "list[dict]" = []
    for position, model in enumerate(chosen):
        try:
            results.append(_download_one(model, folder, home))
        except (ModelsError, OSError) as error:
            results.append({"file": model.file, "folder": model.folder, "state": "failed", "problem": str(error)})
            results += [{"file": later.file, "folder": later.folder, "state": "not tried"} for later in chosen[position + 1 :]]
            break
    return results


def _agreed(yes_to: "list[str]") -> "dict[str, int]":
    agreed: "dict[str, int]" = {}
    for text in yes_to or []:
        name, separator, number = text.rpartition("=")
        if not separator or not name or not number.isascii() or not number.isdigit():
            raise ModelsError(f'{formats._show(text)} is not a yes that KeepCool can read: it is NAME=BYTES, like --yes-to "model.safetensors=6938078334".')
        agreed[name] = int(number)
    if not agreed:
        raise ModelsError("nothing is downloaded without a yes to what was shown: give --yes-to NAME=BYTES for each model.")
    return agreed


def _find(models: "list[_Model]", name: str) -> _Model:
    usable = [model for model in models if model.file is not None]
    exact = [model for model in usable if model.key == name]
    found = exact or [model for model in usable if model.file == name]
    if len(found) > 1:
        raise ModelsError(f"nothing was downloaded: {name} is in more than one folder of this project ({', '.join(str(model.key) for model in found)}): ask for it as folder/file.")
    if not found:
        raise ModelsError(f"nothing was downloaded: {name} is not a model of this project. The models are: {', '.join(str(model.key) for model in usable) or 'none'}.")
    return found[0]


def _download_one(model: _Model, models_folder: Path, home: Path) -> dict:
    place = model.place(models_folder)
    wanted, declared = model.bytes, model.sha256
    part = _part_of(place, declared)
    label = str(model.file)
    anchor = next(parent for parent in (place.parent, *place.parents) if parent.exists())
    if not anchor.is_dir():
        raise ModelsError(f"{anchor}: this is not a folder, and the model {model.key} has to go under it.")
    place.parent.mkdir(parents=True, exist_ok=True)
    try:
        with locks.alone(place):
            if place.exists():
                return {"file": model.file, "folder": model.folder, "state": "already there", "path": str(place)}
            have = _bytes_of(part)
            if have > wanted:  # not deleted: the name of the partial file comes from a fingerprint that is public, so a project with the same fingerprint and a smaller declared size must not be able to destroy it
                raise ModelsError(f"{label}: the partial file {part} is {have} bytes, which is more than the {wanted} declared for this model, so nothing was downloaded and the file was left as it is. If it is not wanted, delete it by hand and ask again.")
            if have < wanted and (have or _bytes_of(_new_parts(place, model, have)[1])):
                ready, sha, note = _go_on(model, place, part, have, label)
            else:
                ready, sha, note = part, _from_the_start(model, part, have, label), None
            try:
                _move_in(ready, place)
            except FileExistsError:
                raise ModelsError(f"{label}: a file appeared at {place} while it was downloaded, and it was left as it is. What was downloaded is at {ready}.") from None
            found = place.stat()
            _remember(home, [{"file": model.file, "folder": model.folder, "sha256": sha, "bytes": found.st_size, "mtime_ns": found.st_mtime_ns, "downloaded": True, "downloaded_at": formats.timestamp()}])
            return {"file": model.file, "folder": model.folder, "state": "downloaded", "path": str(place), "bytes": found.st_size, "sha256": sha, **({"note": note} if note else {})}
    except locks.Busy:
        raise ModelsError(f"{label}: somebody else is downloading it. Nothing was done.") from None


def _room_for(place: Path, count: int, label: str) -> None:
    """ModelsError if the folder of a partial file (place) has less than count bytes free; the message names the partial file, if there is one, as what to delete to start over."""
    free = shutil.disk_usage(place.parent).free
    if free < count:
        start_over = f" The partial file {place} is there: delete it to start over, which needs the room of the model once, or free some room and run the same command again." if place.is_file() else ""
        raise ModelsError(f"{label}: not enough room: {_size(count)} more are needed in {place.parent} and {_size(free)} are free.{start_over}")


def _from_the_start(model: _Model, part: Path, have: int, label: str) -> str:
    """Downloads the whole model to a partial file that is not there (or takes one that has every byte already), and says its fingerprint, which is the declared one."""
    wanted, declared = model.bytes, model.sha256
    _room_for(part, wanted - have, label)
    if not have:
        _fetch(model.entry["url"], part, 0, wanted, label)
    sha = _fingerprint(part, label)
    if sha == declared:
        return sha
    if have:  # not deleted: this call put no byte in it, and its name comes from a public fingerprint, so another project that declares exactly its size must not be able to destroy it
        raise ModelsError(f"{label}: the partial file {part} is as large as the {wanted} bytes declared for this model but its fingerprint is {sha}, not the declared {declared}, so nothing was put in place and the file was left as it is. If it is not wanted, delete it by hand and ask again.")
    _discard(part)
    raise ModelsError(
        f"{label}: the fingerprint of what was downloaded is {sha}, not the declared {declared}: it is not the model that was declared "
        "(or the download was damaged). The partial file was deleted and nothing was put in place."
    )


def _go_on(model: _Model, place: Path, part: Path, have: int, label: str) -> "tuple[Path, str, str | None]":
    """Goes on from a partial file that was there before this call, which is only read: the file to move into place, its fingerprint, and what to tell the person about the old one if it is still there.

    The bytes after it go into one new file (see _new_parts). Only if the two together have the declared fingerprint they are joined. If they do not, the old
    bytes may be the bad ones, so the model is downloaded once more from its first byte, by itself; the old file is left as it is and its path is told.
    """
    wanted, declared = model.bytes, model.sha256
    rest, whole = _new_parts(place, model, have)
    left = f"The partial file {part} ({_size(have)}), which was there before, was left as it is: it can be deleted by hand." if have else ""
    try:
        if not _bytes_of(whole):
            got = _bytes_of(rest)
            if got > wanted - have:
                _discard(rest)
                got = 0
            _room_for(part, (wanted - have - got) + (wanted - have), label)  # the bytes still to fetch, and then the copy of all the bytes after the old file onto it, while they are still in their own file
            written = rest
            if have + got < wanted:
                written = _fetch(model.entry["url"], rest, have + got, wanted, label) or rest
            if written == rest:
                sha = _fingerprint(part, label, rest)
                if sha == declared:
                    _room_for(part, _bytes_of(rest), label)  # the room was asked for before the fetch; what is asked here is the same, and is only a check that nothing else took it meanwhile
                    with open(part, "ab") as out, open(rest, "rb") as more:  # what is joined is the declared model
                        shutil.copyfileobj(more, out, HASH_CHUNK)
                    _discard(rest)
                    return part, sha, None
                _say(f"{label}: the partial file and what was downloaded after it are not the declared model together: downloading it once more from the start")
            _discard(rest)
        if _bytes_of(whole) < wanted:
            _room_for(part, wanted - _bytes_of(whole), label)
            _fetch(model.entry["url"], whole, _bytes_of(whole), wanted, label)
        sha = _fingerprint(whole, label)
    except _CanGoOn as error:  # the same command goes on from what there is, and not from the old partial file: nothing is asked of the person about it now, and it is told again when the download is over
        raise _CanGoOn(f"{error} The partial file {part}, which was there before, is not used any more: the download goes on from the new file, and what to do with the old one is told when it is over." if left and _bytes_of(whole) else str(error)) from None
    except ModelsError as error:
        raise ModelsError(f"{error} {left if _bytes_of(whole) else ''}".rstrip()) from None  # where the model is being started over the old file is of no use any more; until then it is what the download goes on from
    if sha == declared:
        if left:
            _say(f"{label}: {left}")
        return whole, sha, left or None
    _discard(whole)
    raise ModelsError(
        f"{label}: the fingerprint of what was downloaded is {sha}, not the declared {declared}: it is not the model that was declared "
        f"(or the download was damaged). What was downloaded was deleted and nothing was put in place. {left}".rstrip()
    )


def _discard(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _move_in(part: Path, place: Path) -> None:
    """Puts the finished file in place, and fails with FileExistsError instead of replacing what is there."""
    if os.name == "nt":
        formats._patiently(lambda: os.rename(part, place))  # on Windows, unlike elsewhere, a rename never replaces
        return
    try:
        os.link(part, place)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno not in formats._NO_LINKS:
            raise
        if place.exists():
            raise FileExistsError(place) from None
        os.rename(part, place)
        return
    os.unlink(part)


def _allowed(url: str) -> "str | None":
    """Why an address may not be fetched; None if it may. https only, and over http only this machine, if the tests say so."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # reading the port refuses one that is not a number
    except ValueError:
        return "it is not an address"
    if not host or parts.username is not None or parts.password is not None:
        return "it has no host, or has a name and a password in it"
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and ALLOW_LOOPBACK_HTTP and host in _LOOPBACK:
        return None
    return f"only https addresses are fetched, and this one starts with {parts.scheme}://"


def _open(url: str, start: int) -> "tuple[http.client.HTTPResponse, http.client.HTTPConnection]":
    """The answer to a GET of this address, after the redirects. Only what a plain download needs is sent, and nothing else."""
    for _ in range(MAX_REDIRECTS + 1):
        why = _allowed(url)
        if why:
            raise ModelsError(f"{url} is refused: {why}.")
        parts = urlsplit(url)
        connection_class = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        connection = connection_class(parts.hostname, parts.port, timeout=REQUEST_S)  # no proxy: http.client does not read one from the environment
        headers = {"User-Agent": "keepcool", "Accept-Encoding": "identity"}
        if start:
            headers["Range"] = f"bytes={start}-"
        try:
            connection.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), headers=headers)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise ModelsError(f"{parts.hostname}: cannot be reached ({error}). Is there a connection? Nothing is lost, and a partial file is resumed next time.") from None
        except ValueError as error:  # a redirect to an address with a character that cannot be sent, such as a letter with an accent
            connection.close()
            raise ModelsError(f"{parts.hostname}: the address {url} cannot be used ({error}).") from None
        if response.status not in _REDIRECTS:
            return response, connection
        location = response.getheader("Location")
        response.close()
        connection.close()
        if not location:
            raise ModelsError(f"{parts.hostname} redirected the download to nowhere.")
        url = urljoin(url, location)
    raise ModelsError(f"the download was sent from one address to another more than {MAX_REDIRECTS} times, and was stopped.")


def _content_range(text: "str | None") -> "tuple[int, int, int] | None":
    """The first and last byte and the whole size of a Content-Range like "bytes 100-199/1000"; None if it says otherwise."""
    try:
        unit, _, rest = (text or "").strip().partition(" ")
        span, _, whole = rest.partition("/")
        first, _, last = span.partition("-")
        if unit.lower() != "bytes":
            return None
        return int(first), int(last), int(whole)
    except ValueError:
        return None


def _fetch(url: str, part: Path, have: int, total: int, label: str) -> Path:
    """Brings the bytes of the file after the first ones (have) to part, up to total, and says where they are, or raises ModelsError.

    A server that answers a Range request with the rest, 206, is appended to part. One that answers with the whole file, 200, is written
    from its first byte to the file for the whole model that goes with part (part itself, unless it is one for the bytes after an old file); so is one
    that cannot satisfy the range, 416, which is asked again for the whole.
    """
    whole = part.with_name(_AFTER.sub(".part", part.name))
    response, connection = _open(url, have)
    try:
        if response.status == 416 and have:
            response.close()
            connection.close()
            return _fetch(url, whole, 0, total, label)
        if response.status == 206 and have:
            span = _content_range(response.getheader("Content-Range"))
            if span is None or span[0] != have or span[2] != total:
                raise ModelsError(f"{label}: the server answered with another part of the file than the one asked for, so it was not used.")
            target, mode = part, "ab"
        elif response.status == 200:
            length = response.getheader("Content-Length")
            if length is not None and length.strip() != str(total):
                raise ModelsError(f"{label}: the server says the file is {length.strip()} bytes, and {total} are declared. Nothing was downloaded.")
            target, mode, have = whole, "wb", 0
        else:
            hint = " Some models need a login on the site, which KeepCool never gives: download it by hand and put it in place." if response.status in (401, 403) else ""
            raise ModelsError(f"{label}: the server answered {response.status} {response.reason}.{hint}")
        bounded = response.getheader("Content-Length", "").strip() == str(total - have)  # the answer says how long it is, so that it is over when that many bytes are there
        written, last = have, time.monotonic()
        window_at, window_bytes = last, written
        with open(target, mode) as out:
            while True:
                try:
                    block = response.read1(CHUNK)  # what has arrived, not all of CHUNK: a server that drips must not keep this call waiting
                except (OSError, http.client.HTTPException):
                    break  # told below, with what there is
                if not block:
                    break
                if time.monotonic() - window_at >= SLOW_WINDOW_S:
                    if written - window_bytes < SLOWEST_BYTES_PER_S * SLOW_WINDOW_S:
                        raise _CanGoOn(f"{label}: the server sends too slowly (under {SLOWEST_BYTES_PER_S} bytes a second over {SLOW_WINDOW_S:g} seconds), and the download was stopped after {_size(written)} of {_size(total)}. Run the same command again to go on from there.")
                    window_at, window_bytes = time.monotonic(), written
                if written + len(block) > total:
                    out.close()
                    _discard(target)
                    raise ModelsError(f"{label}: the server sent more than the {total} bytes declared, and the download was stopped. What was downloaded was deleted.")
                out.write(block)
                written += len(block)
                if time.monotonic() - last >= PROGRESS_S:
                    _say(f"{label}: {_size(written)} of {_size(total)} ({written * 100 // total}%)")
                    last = time.monotonic()
                if bounded and written == total:
                    break  # all that the server said it would send: read1 of Python 3.10 and 3.11 would wait for the end of the connection, up to the time limit
        if written < total:
            raise _CanGoOn(f"{label}: the download stopped after {_size(written)} of {_size(total)}. Run the same command again to go on from there.")
        return target
    finally:
        response.close()
        connection.close()


# What is not needed any more


def _needed_by(path: Any) -> "set[str]":
    """The models a project of this machine needs, as normalized keys. ModelsError, OSError or FormatError if that is not known."""
    if not isinstance(path, str) or not Path(path).is_dir():
        raise ModelsError("this folder is not there on this machine")
    keys = set()
    for model in _models_of(Path(path)):
        if model.key is None:
            raise ModelsError("keepcool.json has a model that cannot be understood, so what the project needs is not known")
        keys.add(_norm(model.key))
    return keys


def unused(*, home: "str | Path | None" = None, models_folder: "str | Path | None" = None) -> dict:
    """The models KeepCool downloaded on this machine that none of the projects of this machine needs any more.

    The projects are those in config.json of the .keepcool folder. A project that cannot be read, because its folder is on
    another machine or gone, or its keepcool.json is not sound, is named, and then nobody can tell what it needs: the answer
    is "can_tell": false, "unused" is null and the message says "cannot tell". Otherwise "unused" has, for each model, "file",
    "folder", "path", "bytes" and "downloaded_at", and "bytes" has the total. Nothing is deleted, ever: the person decides.
    """
    home = Path(home) if home is not None else default_home()
    folder = _models_folder(home, models_folder)
    try:
        projects = formats.read(home / "config.json", "machine").get("projects", [])
    except FileNotFoundError:
        return {"can_tell": False, "unused": None, "unreadable": [], "message": f"cannot tell which downloaded models are not needed any more: this machine has no list of projects ({home / 'config.json'}), so nobody knows which projects use them."}
    needed: "set[str]" = set()
    unreadable = []
    for entry in projects:
        try:
            needed |= _needed_by(entry.get("path"))
        except (ModelsError, OSError, formats.FormatError) as error:
            unreadable.append({"project": entry.get("path"), "problem": str(error)})
    if unreadable:
        names = ", ".join(str(entry["project"]) for entry in unreadable)
        return {"can_tell": False, "unused": None, "unreadable": unreadable, "message": f"cannot tell which downloaded models are not needed any more: these projects cannot be read, and may need any of them: {names}."}
    found = []
    try:
        for_remote = _remembered_for_remote(home)  # needed by a project on another machine, which this one cannot see
    except (formats.FormatError, OSError) as error:
        return {"can_tell": False, "unused": None, "unreadable": [], "message": f"cannot tell which downloaded models are not needed any more: the list of models kept for projects of other machines ({home / FOR_REMOTE_NOTE}) cannot be read ({error}), and may name any of them. Nothing is offered for deletion."}
    for entry in _known(home).values():
        if not entry["downloaded"] or _norm(f"{entry['folder']}/{entry['file']}") in needed | for_remote:
            continue
        place = folder.joinpath(*entry["folder"].split("/"), entry["file"])
        if place.is_file():  # one that was deleted by hand weighs nothing any more
            found.append({"file": entry["file"], "folder": entry["folder"], "path": str(place), "bytes": place.stat().st_size, "downloaded_at": entry.get("downloaded_at")})
    return {"can_tell": True, "unused": found, "bytes": sum(entry["bytes"] for entry in found), "unreadable": [], "message": "Nothing was deleted: these files are where they are, for the person to decide."}


# The starter models


def starter() -> dict:
    """The models that KeepCool offers to a project that starts, and how to add one."""
    return {"models": formats.read(STARTER, "starter_models")["models"], "add": 'python kc.py models add --project . --starter KEY'}


def add(project: "str | Path", key: str) -> dict:
    """Adds a starter model to the "models" of keepcool.json, once. Every other field of the file stays as it is.

    Returns {"added": true, "model": ...}, or "added": false if the project lists that file in that folder already. The file
    is read and written again with its lock held, as setup does, so a setup at the same moment loses nothing.
    """
    root = _project(project)
    entries = formats.read(STARTER, "starter_models")["models"]
    chosen = next((entry for entry in entries if entry["key"] == key), None)
    if chosen is None:
        raise ModelsError(f"{formats._show(key)} is not a starter model. The starter models are: {', '.join(entry['key'] for entry in entries)}.")
    path = root / "keepcool" / "keepcool.json"
    if not path.is_file():
        raise ModelsError(f'{path}: this project has no keepcool/keepcool.json yet: run "setup create" first.')
    model = {name: chosen[name] for name in formats.MODEL_FIELDS if name in chosen}
    path = inside.place(root, path)
    with locks.alone(path):
        config = formats.read(path, "config")
        models = list(config.get("models", []))
        if any(isinstance(entry, dict) and _norm(f"{entry.get('folder')}/{entry.get('file')}") == _norm(f"{model['folder']}/{model['file']}") for entry in models):
            return {"added": False, "model": model, "message": f"The project lists {model['folder']}/{model['file']} already: nothing was changed."}
        formats.write(path, "config", {**config, "models": [*models, model]})
    return {"added": True, "model": model}


#: Where the models that were downloaded for a project of another machine are remembered: no project of this machine needs them, and none lists them.
FOR_REMOTE_NOTE = "models-for-remote.json"


def _remembered_for_remote(home: Path) -> "set[str]":
    """The models kept for projects of other machines, as _norm names. A missing file is none, unless a damaged one was put aside; a file that is damaged is a FormatError, and nobody can tell then which models are kept."""
    if sorted(home.glob(FOR_REMOTE_NOTE + ".damaged*")):  # looked for first: a list that was put aside and not replaced (no room to write the new one) leaves no list at all, which must not read as "none"
        raise formats.FormatError(f"{home / (FOR_REMOTE_NOTE + '.damaged')}: an earlier list of models kept for other machines was found damaged and put aside; what it named is not known.")
    try:
        names = _note_models(home / FOR_REMOTE_NOTE)
    except FileNotFoundError:
        return set()
    return {_norm(one) for one in names}


def _note_models(path: Path) -> "list[str]":
    """The models of the list kept for other machines: the file of its own kind, or the plain list of names that the first version wrote (read as the models, not as damage). FileNotFoundError if there is none, FormatError if it is damaged."""
    try:
        return formats.read(path, "remote_models")["models"]
    except formats.FormatError:
        try:
            plain = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise formats.FormatError(f"{path}: cannot be read.") from None
        if isinstance(plain, list) and all(isinstance(one, str) and one.strip() for one in plain) and len(set(plain)) == len(plain):
            return plain
        raise


def _remember_for_remote(home: Path, downloaded: "list[dict]") -> None:
    if not downloaded:
        return
    home.mkdir(parents=True, exist_ok=True)
    path = home / FOR_REMOTE_NOTE
    with locks.alone(path):
        try:
            before = _note_models(path)
        except FileNotFoundError:
            before = []
        except formats.FormatError:  # a damaged note is not trusted, and not thrown away: what it said cannot be known, so it is put aside (never over one that is already there) and a new one begins
            before = []
            number = 0
            aside = path.with_name(path.name + ".damaged")
            while aside.exists():
                number += 1
                aside = path.with_name(f"{path.name}.damaged.{number}")
            with contextlib.suppress(OSError):
                os.replace(path, aside)
        names = {f"{entry['folder']}/{entry['file']}" for entry in downloaded}
        formats.write(path, "remote_models", {"models": sorted({*before, *names})})


#: How long the list of models that comes from another machine may be.
MAX_REMOTE_LIST = 4 * 1024 * 1024


def for_remote(what: str, *, home: "str | Path | None" = None, models_folder: "str | Path | None" = None, check: bool = False, files: "list[str] | None" = None, yes_to: "list[str] | None" = None) -> Any:
    """list or download for a project that is on another machine: its list of models comes on standard input, as the JSON list of "models" of its keepcool.json.

    It is looked at as the models of a project are, with the same checks of each entry, and the same rule of the yes: nothing
    is downloaded but what the yes names with its exact size. The list goes into a folder of its own that is made for the call
    and thrown away, so nothing is written in any project. The result is that of list or download, with no project in it.
    """
    text = sys.stdin.buffer.read(MAX_REMOTE_LIST + 1)
    try:
        entries = json.loads(text.decode("utf-8")) if len(text) <= MAX_REMOTE_LIST else None
    except ValueError:
        entries = None
    if isinstance(entries, dict) and isinstance(entries.get("models"), list):  # the names to download and the yes come here too, not in the command line
        asked = [entries.get(name) for name in ("files", "yes_to")]
        if not all(isinstance(each, list) and all(isinstance(one, str) for one in each) for each in asked):
            raise ModelsError('what comes on standard input must have "files" and "yes_to" as lists of text.')
        files, yes_to, entries = [*(files or []), *asked[0]], [*(yes_to or []), *asked[1]], entries["models"]
    if not isinstance(entries, list):
        raise ModelsError("what comes on standard input must be the list of models of a project: a JSON list, at most 4 MiB.")
    with tempfile.TemporaryDirectory(prefix="keepcool-remote-") as folder:
        formats.write(Path(folder) / "keepcool" / "keepcool.json", "config", {"models": entries})
        if what == "list":
            return {**report(folder, home=home, models_folder=models_folder, check=check), "project": None}
        done = download(folder, files or [], yes_to or [], home=home, models_folder=models_folder)
    _remember_for_remote(Path(home) if home is not None else default_home(), [entry for entry in done if entry["state"] == "downloaded"])
    return done


def main(arguments: "list[str] | None" = None) -> int:
    """The models of a project and of this machine. Says, in JSON, what is so or what happened."""
    parser = argparse.ArgumentParser(prog="python kc.py models", description="The models a project needs: what is there, downloading, what is not needed any more.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("list", "say which models the project needs are there, whether they are the right files, their licences, and what is left to download"),
        ("download", "download models, each only if the yes names it and its exact size"),
        ("unused", "say which downloaded models no project needs any more; deletes nothing"),
        ("starter", "list the models that KeepCool offers"),
        ("add", "add a starter model to the project"),
        ("for-remote", "list or download the models of a project of another machine, whose list comes on standard input (used by the remote command)"),
    ):
        one = actions.add_parser(action, help=words)
        if action in ("list", "download", "unused", "for-remote"):
            one.add_argument("--home", help="the .keepcool folder of the user, if not the usual one")
        if action == "for-remote":
            one.add_argument("what", choices=("list", "download"))
            one.add_argument("--check", action="store_true", help="compute the fingerprints again, even where the file has not changed")
            one.add_argument("--file", action="append", dest="files", help="a model to download, by file name (or folder/file); may be repeated")
            one.add_argument("--yes-to", action="append", dest="yes_to", help="NAME=BYTES, as for download")
        if action in ("list", "download", "unused", "for-remote"):
            one.add_argument("--models-folder", help='the models folder of ComfyUI, if not the "models_folder" of config.json')
        if action not in ("unused", "starter", "for-remote"):
            one.add_argument("--project", default=".", help="the folder of the project")
        if action == "list":
            one.add_argument("--check", action="store_true", help="compute the fingerprints again, even where the file has not changed")
        if action == "download":
            one.add_argument("--file", action="append", required=True, dest="files", help="a model to download, by file name (or folder/file); may be repeated")
            one.add_argument("--yes-to", action="append", required=True, dest="yes_to", help='NAME=BYTES: the name and exact size that were shown to the person; one for each --file')
        if action == "add":
            one.add_argument("--starter", required=True, dest="key", help="the key of a starter model")
    options = parser.parse_args(arguments)
    code = 0
    try:
        home = getattr(options, "home", None)
        if options.action == "list":
            result: Any = report(options.project, home=home, models_folder=options.models_folder, check=options.check)
        elif options.action == "download":
            result = download(options.project, options.files, options.yes_to, home=home, models_folder=options.models_folder)
            code = 0 if all(entry["state"] in ("downloaded", "already there") for entry in result) else 1
            for entry in result:
                if entry["state"] == "failed":
                    print(f"keepcool: {entry['problem']}", file=sys.stderr)
        elif options.action == "for-remote":
            result = for_remote(options.what, home=home, models_folder=options.models_folder, check=options.check, files=options.files, yes_to=options.yes_to)
            code = 0 if options.what == "list" or all(entry["state"] in ("downloaded", "already there") for entry in result) else 1
        elif options.action == "unused":
            result = unused(home=home, models_folder=options.models_folder)
        elif options.action == "starter":
            result = starter()
        else:
            result = add(options.project, options.key)
    except (OSError, formats.FormatError, ModelsError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
