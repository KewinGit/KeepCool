"""Sounds made by a command of the project: what the command is given, what it must give back, and what KeepCool makes of what it finds.

A recipe of sounds may name a command in place of a workflow of ComfyUI ({"generator": {"command": "make-sfx"}}, see recipes.py): a command declared in
keepcool.json, the same kind that a source of rounds uses. It is run once for each sound (for each subject and each seed), only if a person approved that
very line on this machine (trust.py), without a shell, in the folder it declares, and the program is found as rounds.find_program() finds it. It is the
contract of this module that other people's tools are written against; the README has it for them, with an example. In short:

- The command is given one file, the job, of the kind "soundjob" (format "keepcool/soundjob", version 1 or 2: the version of the contract), by its path: it is
  the argument {job} of the command line, and the variable KEEPCOOL_JOB. A path and not the standard input, because a command line of KeepCool already
  has its places for paths ({out} for the folder, as in a source of rounds), a tool that reads a file needs no special case for it, and the job can be
  kept and looked at when a sound is wrong. The job says: "item" (its id in the round), "recipe" ({"name", "family", "sound", "parameters"}: what the recipe
  says of the sound, as formats.sound_problems() reads it, and the parameters of the recipe, the style and the subject, the narrowest winning; any name is
  allowed, they are the command's own), "subject", "variant" (the place of the seed among those of the subject, from 1), "seed" (a whole number, the same
  for the same sound whenever it is made again), "prompt" and "negative" (the words of the style, the subject and the rules that hold for this sound,
  built as for a picture), "rules" (which rule gave which words: [{"id", "scope", "prompt"?, "negative"?}], so that the command can tell the words of the
  recipe from those of a rule) and "out", the folder to write into, which is also {out} and KEEPCOOL_OUT. A job of a voice (genre "voice") also has "voice", and is
  then of version 2 (a job of any other sound stays version 1, as it was): {"description", "text", "language"?, "candidates"?, "band"?}, what formats.voice_problems()
  reads. The command speaks "text" in the voice that "description" says, and each seed is another candidate; "band" is only told (KeepCool measures the pitch
  itself and marks what is out of the band, it never asks the command to keep to it).
- The command writes into "out", which is empty and its own: exactly one sound, a file of a kind that rounds take (wav, flac, ogg, opus, mp3: the
  content must be what the name says), and, if it can, provenance.json: a file of the kind "provenance" (formats.py) that says who made the sound (the
  "generator" and its "generator_version"), the "parameters" and "seed" it used, and each of the "layers" it put the sound together from, with its
  "kind" ("made" by the command itself, or "taken" from somewhere), "source", "file", "license" and "address" (a URL): a made layer is whole with its source and
  license, a taken one needs the file and the address too. A command must say its "seed", which the job gave it. Nothing else may be there: no folder, no link, no other file, apart from error.json.
- It says an error by ending with another code than 0, and may write error.json, {"error": "what went wrong, for a person"}, which is told in place of what
  it printed. An error.json always means a failure, whatever the code: a command that ends with 0 and has written one has failed, and no sound beside it is used.
- KeepCool tells what is wrong with what it finds, for each sound apart: a sound that could not be made is a failure of its job, which is told with its
  reason, and the other jobs go on. A sound with no provenance, or a provenance that says too little, is not a failure: the sound is taken, and the
  check "sound-provenance" marks what it lacks (checks.py). A provenance that is not in the shape of the kind is a failure, because it cannot be kept.

Standard library only.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import formats, inside, rounds

#: The names that mean something in the folder of a job. Every other file is a sound or a problem.
PROVENANCE_FILE = "provenance.json"
ERROR_FILE = "error.json"

#: The longest message of a command that is told, in characters.
MOST_ERROR_CHARS = 1000

#: The largest error.json that is read, in bytes.
MOST_ERROR_BYTES = 100_000

#: The largest sound that is taken (as for a sound fetched from ComfyUI) and the largest provenance.json, in bytes: the second goes into the state of the run and into
#: the round, which are rewritten whole.
MOST_SOUND_BYTES = 256 * 1024 * 1024
MOST_PROVENANCE_BYTES = 1_000_000

#: How deep the lists and objects of a provenance may be nested: far under what the encoder of the state of the run can follow.
MOST_PROVENANCE_DEPTH = 32


class JobFailed(ValueError):
    """The command did not make this sound. The message says why, in words for a person; the other sounds of the run go on."""


@dataclass
class Made:
    """A sound that a command made: where it is now (in the folder of the pass), and what it said of where it came from (None if it said nothing)."""

    file: Path
    provenance: "dict | None"


def job_document(job: dict, out: Path) -> dict:
    """What the command is given for a job of a recipe: see the top of this file. job is a job of recipes.plan() whose recipe has a generator.

    A voice is told at the top of the job ("voice") and not in "recipe.sound", where the rest of what the recipe says of the sound is: it is what the command
    makes the sound from, not a property of the sound. The kind of file is then written in version 2 of the contract (formats.py); any other job is version 1."""
    sound = {name: value for name, value in job["sound"].items() if name != "voice"}
    return {
        "item": job["item"],
        "recipe": {"name": job["recipe"]["name"], "family": job["family"], "sound": sound, "parameters": job["parameters"]},
        "subject": job["subject"],
        "variant": job["variant"],
        "seed": job["seed"],
        "prompt": job["prompt"],
        "negative": job["negative"],
        "rules": job["rules"],
        "out": str(out),
        **({"voice": job["sound"]["voice"]} if "voice" in job["sound"] else {}),
    }


def run(job: dict, project: "str | Path", allowed: "Callable[[dict], bool]", into: Path) -> Made:
    """Runs the command of a job and takes the sound it made into the folder `into` (a folder of the project), named after the item.

    rounds.NotAllowed if nobody approved the line of the command: it is never run then, and that is not a failure of one job but of all, so it is not
    turned into JobFailed. Everything else that goes wrong with this sound is a JobFailed. The folder the command wrote into is removed in the end.
    """
    command = {"run": list(job["generator"]["run"]), "cwd": job["generator"]["cwd"]}
    work = Path(tempfile.mkdtemp(prefix="keepcool-sound-")).resolve()
    try:
        out = work / "out"
        out.mkdir()
        job_file = work / "job.json"
        try:
            formats.write(job_file, "soundjob", job_document(job, out))
        except formats.FormatError as error:
            raise JobFailed(f"the job could not be written for the command: {_writable(str(error))}") from None
        try:
            rounds.run_command(command, project, out, allowed, job=str(job_file))
        except rounds.NotAllowed:
            raise
        except rounds.RoundError as error:
            raise JobFailed(_told(_writable(str(error)), out)) from None
        # Neither the folder nor the folder that holds it may have been put back as a link to somewhere else (the command could rename the one and link another in its place).
        if inside.is_link(work) or work.resolve() != work or inside.is_link(out) or not out.is_dir() or out.resolve() != work / "out":
            raise JobFailed("the folder of the command is not the one it was given any more (it was replaced by a link or by something else), so nothing in it is taken")
        if (out / ERROR_FILE).exists() or inside.is_link(out / ERROR_FILE):
            said = _error_said(out)
            raise JobFailed("the command ended with 0 but wrote error.json, which says it failed" + (f". It said: {said}" if said else " (and says nothing that can be read)"))
        sound, provenance = _found(out)
        target = into / f"{job['item']}{sound.suffix.lower()}"
        try:
            inside.copy(project, sound, target)
        except (inside.Outside, OSError) as error:
            raise JobFailed(f"the sound could not be put in the folder of the run: {error}") from None
        return Made(target, provenance)
    finally:
        if inside.is_link(work):  # a link in its place is removed as a link, and what it leads to is not touched
            with contextlib.suppress(OSError):
                os.rmdir(work)
        else:
            rounds._remove_tree(work)


def _told(message: str, out: Path) -> str:
    """What went wrong, for a command that ended badly: its own error.json if it wrote one, in place of what it printed."""
    said = _error_said(out)
    if said is None:
        return message
    return message.split(" It said")[0].rstrip(".") + f". It said: {said}"


def _error_said(out: Path) -> "str | None":
    """The "error" of error.json, if the file is there, is a file of the folder, is small and says a text; None if it does not. Never raises: it is a help, not a promise."""
    path = out / ERROR_FILE
    try:
        if inside.is_link(path) or not path.is_file() or path.stat().st_size > MOST_ERROR_BYTES:
            return None
        said = json.loads(path.read_text(encoding="utf-8-sig")).get("error")
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return _writable(" ".join(said.split())[:MOST_ERROR_CHARS]) if isinstance(said, str) and said.strip() else None


def _writable(text: str) -> str:
    """A text as a file can hold it: JSON can spell half of a character (and a file name can be one on some systems), which no file can write, and it becomes "?".

    What a command says goes into the state of the run and into the round; a text that cannot be written there would stop the whole run for one sound."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _found(out: Path) -> "tuple[Path, dict | None]":
    """The sound that a command wrote into its folder, and its provenance if it wrote one; JobFailed, with everything wrong in one go, if it is not as it should be."""
    problems: "list[str]" = []
    sounds: "list[Path]" = []
    try:
        entries = sorted(os.scandir(out), key=lambda entry: entry.name)
    except OSError as error:
        raise JobFailed(f"the folder of the command could not be looked at: {error}") from None
    for entry in entries:
        path = Path(entry.path)
        shown = _writable(entry.name)
        if entry.name in (PROVENANCE_FILE, ERROR_FILE):
            if inside.is_link(path) or not path.is_file():
                problems.append(f"{shown} is not a file of the folder (it is a link or a folder)")
        elif inside.is_link(path):
            problems.append(f"{shown} is a link, and nothing that leads out of the folder is taken")
        elif not path.is_file():
            problems.append(f"{shown} is a folder: the sound and its provenance are files in the folder itself")
        elif path.suffix.lower() in rounds.FILES and rounds.FILES[path.suffix.lower()][1] == "audio":
            sounds.append(path)
        else:
            known = ", ".join(sorted(extension for extension, (_, kind) in rounds.FILES.items() if kind == "audio"))
            problems.append(f"{shown} is not a kind of sound that is taken ({known})")
    if not problems and not sounds:
        problems.append("it ended well and wrote no sound into its folder")
    if len(sounds) > 1:
        problems.append(f"it wrote {len(sounds)} sounds ({', '.join(_writable(each.name) for each in sounds)}), and a job makes one")
    if not problems:
        try:
            if sounds[0].stat().st_size > MOST_SOUND_BYTES:
                problems.append(f"{_writable(sounds[0].name)} is too big: {MOST_SOUND_BYTES} bytes at most")
            else:
                rounds._checked(sounds[0])
        except (rounds.RoundError, OSError) as error:
            problems.append(_writable(str(error)))
    if problems:
        raise JobFailed("the command's folder is not as it should be: " + "; ".join(problems) + ".")
    return sounds[0], _provenance_in(out)


def _provenance_in(out: Path) -> "dict | None":
    """The provenance a command wrote, checked, or None if it wrote none."""
    path = out / PROVENANCE_FILE
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > MOST_PROVENANCE_BYTES:
            raise JobFailed(f"the provenance of the sound is too big: {MOST_PROVENANCE_BYTES} bytes at most")
        provenance = formats.read_provenance(path)
        if _depth(provenance) > MOST_PROVENANCE_DEPTH:
            raise JobFailed(f"the provenance of the sound has lists or objects nested more than {MOST_PROVENANCE_DEPTH} deep")
        # Written exactly as the state of the run and the round will write it: half of a character, a number that is not finite (1e400 reads as one) and nesting that the encoder cannot follow would stop the whole run there.
        json.dumps(provenance, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except JobFailed:
        raise
    except (formats.FormatError, OSError) as error:
        raise JobFailed(f"the provenance of the sound is not in the shape of KeepCool: {_writable(str(error))}") from None
    except UnicodeEncodeError:
        raise JobFailed("the provenance of the sound has a text with half of a character in it (a lone surrogate), which cannot be kept") from None
    except (ValueError, RecursionError):
        raise JobFailed("the provenance of the sound has a number that is not finite (such as 1e400) or is nested too deeply, which cannot be kept") from None
    return provenance


def _depth(value: object, level: int = 1) -> int:
    """How deep the lists and objects of a value are nested; stops looking once it is past the limit, so that no recursion limit is reached."""
    if level > MOST_PROVENANCE_DEPTH or not isinstance(value, (dict, list)):
        return level
    inner = value.values() if isinstance(value, dict) else value
    return max((_depth(each, level + 1) for each in inner), default=level)
