"""Recipes: what to draw, and the workflows of ComfyUI filled in to draw it.

A project describes what it wants drawn in three kinds of file, all in its keepcool folder:

- styles/<name>.json: a style, which says {"prompt": ..., "negative": ..., "parameters": {...}, "palette": [...]}. Only the
  prompt is required. The palette is for people and for checks; it is not sent to the generator.
- recipes/<name>.json: a recipe, which says what to draw:

      {"family": "potions", "style": "flat", "workflow": "text-to-image",
       "subjects": [{"name": "red potion", "prompt": "a red potion in a glass bottle", "negative": "...", "style": "...",
                     "seeds": [...], "parameters": {...}}],
       "seeds": [1, 2, 3] or {"from": 1, "count": 8},
       "parameters": {"width": 1024, "height": 1024, "steps": 30, "cfg": 7, "sampler": "dpmpp_2m", "scheduler": "karras",
                      "denoise": 1, "checkpoint": "file name", "image": "file name", "mask": "file name"},
       "nodes": {"strength": {"title": "title of a node", "input": "name of its input"}},
       "models": ["file names that the workflow loads in a way these pages cannot see"]}

- workflows/<name>.json: a workflow in the API format of ComfyUI. A project may have its own; text-to-image and retouch come
  with the plugin. A workflow of the project wins over one of the plugin with the same name.

A subject may differ from the recipe, and the recipe from the style: for the style, the parameters and the seeds the narrowest
word wins (subject, then recipe, then style). The words of a prompt are not replaced but added up, in this order and no word twice:

1. the prompt of the style, 2. the prompt of the subject, 3. what the active rules that act on the prompt add (rules.applying() for
the style, the family and the subject, widest first).

The negative prompt is built the same way. A word is a phrase between commas, not counting the commas inside brackets, so
"(a, b:1.2)" stays whole; two phrases are the same when they differ only in case and spaces. Each job says which rule gave which words,
because the origin of an image records it.

A workflow is filled by the titles of its nodes (the title is _meta.title). Fixed roles, each a node with that title:

- prompt, negative: the text (text, or text_g and text_l in one node).
- latent: width, height, and batch_size, which is always 1: one job is one picture, and its id says which. A recipe cannot link
  batch_size under "nodes", and a plan notes any other input batch_size or amount above 1 that the workflow has.
- sampler: the seed (seed or noise_seed), steps, cfg, sampler_name, scheduler, denoise.
- save: filename_prefix, which is "keepcool-" and the id of the item.
- image, mask: the input "image" of each, a file that ComfyUI has in its input folder.
- the checkpoint has no title of its own: it is the one node with an input ckpt_name.

A recipe can send any parameter, and the seed, to a node of its own choosing under "nodes": {"steps": {"title": "scheduler",
"input": "steps"}}. That is how the parts of a sampler that is made of several nodes (SamplerCustomAdvanced, with its noise, its
sampler, its scheduler and its guider) are reached. What cannot be set is an error before anything is generated, and never
skipped: a title that is missing or used twice, an input the node does not have, an input that is wired to another node (it is
never written over), a parameter that the workflow has no place for, a value that is not sound.

The workflow retouch changes only the part of a picture that a mask names. It encodes the picture and puts the mask on the latent
with SetLatentNoiseMask, rather than encoding with VAEEncodeForInpaint: that node blanks the masked part first, so nothing of the
picture is left there and only a denoise of 1 makes sense, while a retouch wants denoise to say how far the part may move from what it
was. The same reason is written in the workflow itself, in the note of the node (_meta.note, which ComfyUI ignores).

Sounds: a recipe makes sounds when its workflow saves them (saves_sounds(): a SaveAudio, SaveAudioMP3 or SaveAudioOpus node), and only then are its
"genre", "class", "duration", "loop", "loudness" and "series" (on the recipe or on a subject, the subject winning; see formats.sound_problems) and its musical
parameters read; on a recipe of pictures the same names are the project's own. The workflow is one of audio: "music" (ACE-Step 1.5) or "sound-effect"
(Stable Audio Open), or one of the project's own. The roles are the same titles, with these differences:

- prompt: the text (text, or tags, which is what the encoder of music takes) and, in the music workflow, the settings of that encoder: lyrics, bpm, key
  (keyscale), time_signature (timesignature), language, the seed and the duration. The parameter "variant" ("sft" or "turbo") chooses the model file of
  the node with an input unet_name, and the turbo one comes with the steps, the guidance and the top_p that it needs unless the recipe says its own.
- negative: only if the workflow has such a node (the music workflow has none: its negative is the encoder zeroed out). With no node, an empty negative is fine.
- latent: seconds, from the duration; and timing, if the workflow has such a node (Stable Audio), takes the duration as seconds_total.
- The words of a sound come from the style, the subject and the rules, in that order, as for a picture, but the rules are those that hold for sounds: the
  active rules that act on the prompt and name the kind "audio" (and, if they list genres or classes, the genre and the class of the recipe; see rules.applying()). A rule that says
  nothing of kinds is written for pictures ("plain background") and never reaches a sound, so it cannot end up in the tags of a piece of music. Their words
  go where the words of the recipe go (the tags of the music workflow, the prompt of the effect one) and their negative words to the negative prompt where the
  workflow has one; a workflow with none (music) has them left out, and the plan says so.

A recipe made by a command may also be a recipe of voices: its "voice" ({"description", "text", "language", "candidates", "band"}, on the recipe or on a subject, field by
field with the subject winning) says who speaks and what is said, "candidates" stands for the seeds (1 to N), and the job of such a recipe carries it in "sound" (see
formats.voice_problems, soundcommand.py and the README, "Designing a voice").

A job of a sound carries "sound" (what the recipe says), and provenance_of() says where the sound came from, in the shape that formats.provenance_problems
checks; both go into the item of the round (generate.py).

A recipe of sounds may be made by a command of the project in place of a workflow: {"family": "sfx", "generator": {"command": "make-sfx"}, "subjects": [...],
"seeds": [...]}, with no "workflow". The name is that of a command declared in keepcool.json, the same kind of command that a source of rounds uses and that a
person approves once (trust.py). The job then has "generator" ({"command", "run", "cwd"}: the line as it is now), "variant" (the place of its seed among those
of the subject, from 1) and no workflow or models; its parameters are the command's own, so any name is fine. What the command is given and must give back is
in soundcommand.py.

Standard library only.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import comfy, formats, rounds, rules

#: The workflows that come with the plugin.
WORKFLOWS = Path(__file__).with_name("workflows")

ROLES = ("prompt", "negative", "latent", "sampler", "save", "image", "mask")

#: Where each parameter goes: the role whose node takes it (None: the one node with the input) and the inputs it may be.
_TARGETS = {
    "width": ("latent", ("width",)),
    "height": ("latent", ("height",)),
    "steps": ("sampler", ("steps",)),
    "cfg": ("sampler", ("cfg",)),
    "sampler": ("sampler", ("sampler_name",)),
    "scheduler": ("sampler", ("scheduler",)),
    "denoise": ("sampler", ("denoise",)),
    "checkpoint": (None, ("ckpt_name",)),
    "image": ("image", ("image",)),
    "mask": ("mask", ("image",)),
}

#: The musical parameters of a recipe of sounds (formats.SOUND_PARAMETERS), by the settings of the encoder of music, which is the node titled "prompt" in the
#: workflow "music": its text is the "tags" the music is asked for. They are used only in a recipe whose workflow saves sounds, and when not linked under "nodes".
_MUSIC_TARGETS = {
    "bpm": ("prompt", ("bpm",)),
    "key": ("prompt", ("keyscale",)),
    "time_signature": ("prompt", ("timesignature",)),
    "lyrics": ("prompt", ("lyrics",)),
    "language": ("prompt", ("language",)),
}

#: The nodes that save a sound: a recipe whose workflow has one of them makes sounds, whatever else it says. The least a latent of sound may last, in seconds (ComfyUI refuses less).
SAVES_SOUND = ("SaveAudio", "SaveAudioMP3", "SaveAudioOpus")
LEAST_LATENT_SECONDS = 1.0


def saves_sounds(workflow: dict) -> bool:
    """Whether a workflow saves sounds: it has a node that saves audio. This, and not what the recipe says, decides whether a recipe makes sounds."""
    return any(isinstance(node, dict) and node.get("class_type") in SAVES_SOUND for node in workflow.values())

#: The model files of the two variants of the music model (the parameter "variant"), and what the fast one needs that the slow one does not: few
#: steps, no guidance, and a narrower choice of the next sound. A recipe that says its own steps or cfg keeps them.
VARIANT_FILES = {"sft": "acestep_v1.5_xl_sft_bf16.safetensors", "turbo": "acestep_v1.5_xl_turbo_bf16.safetensors"}
TURBO_PARAMETERS = {"steps": 8, "cfg": 1.0}
TURBO_TOP_P = 0.9

#: Where a model file goes, inside the models folder of ComfyUI, by the node that loads it and the input that names it; said when the server lacks it.
MODEL_FOLDERS = {
    ("CheckpointLoaderSimple", "ckpt_name"): "checkpoints",
    ("UNETLoader", "unet_name"): "diffusion_models",
    ("VAELoader", "vae_name"): "vae",
    ("DualCLIPLoader", "clip_name1"): "text_encoders",
    ("DualCLIPLoader", "clip_name2"): "text_encoders",
    ("CLIPLoader", "clip_name"): "text_encoders",
    ("LoraLoader", "lora_name"): "loras",
}

#: Model files that the person has to get for themselves, because a licence must be accepted on the page of the model first: KeepCool never downloads them.
ACCEPT_FIRST = {"stable-audio-open-1.0.safetensors": "Stable Audio Open 1.0, whose licence you accept on its page at Hugging Face before you download the file; KeepCool does not download it"}

#: The inputs of a node that name a file of models, and the ones that name a sampler or a scheduler, for the server to confirm.
_MODEL_INPUT = re.compile(r"(?:ckpt|lora|vae|unet|clip|control_net|style_model|gligen|unclip|diffusion_model|upscale_model)_name[0-9]*\Z")
_CHOICE_INPUTS = ("sampler_name", "scheduler")

#: The inputs that KeepCool fills with numbers, which the server is asked the limits of (see _server_problems).
_FILLED_NUMBERS = ("seconds", "seconds_total", "duration", "bpm", "steps", "cfg", "width", "height", "denoise")

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
_SHOWN = 10

#: The names of the places, for the messages.
_KINDS = {"style": "styles", "recipe": "recipes", "workflow": "workflows"}


class RecipeError(ValueError):
    """A recipe, a style or a workflow cannot be used as asked. The message says what to change."""


# Reading


def _project(project: "str | Path") -> Path:
    if "\0" in str(project):
        raise RecipeError("the path of the project has a NUL character in it.")
    path = Path(project)
    if not path.is_dir():
        raise RecipeError(f"{project}: there is no such folder.")
    return path


def _folder(project: Path, kind: str) -> Path:
    return project / "keepcool" / _KINDS[kind]


def _names(folder: Path) -> "list[str]":
    """The names of the .json files in a folder, sorted; none if there is no folder."""
    try:
        return sorted(path.stem for path in folder.iterdir() if path.suffix == ".json" and path.is_file() and _NAME.match(path.stem))
    except OSError:
        return []


def _shown_names(names: "list[str]") -> str:
    return ", ".join(names[:_SHOWN]) + (f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else "") if names else "none"


def _checked_name(kind: str, name: Any) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise RecipeError(f"{formats._show(name)} is not the name of a {kind}: it is made of letters, digits, dots, dashes and underscores, and starts with a letter or a digit.")
    return name


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise RecipeError(f"{path}: cannot be read ({error.strerror or error}).") from None


def sha256_of(path: "str | Path") -> str:
    """The SHA-256 of a file, in hex: how a recipe or a workflow is told from its changed self."""
    return hashlib.sha256(_read(Path(path))).hexdigest()


def _located(project: Path, kind: str, name: str) -> Path:
    name = _checked_name(kind, name)
    path = _folder(project, kind) / f"{name}.json"
    if not path.is_file():
        raise RecipeError(f'{path}: there is no {kind} called "{name}". There are: {_shown_names(_names(_folder(project, kind)))}.')
    return path


def _read_kind(path: Path, kind: str) -> dict:
    try:
        return formats.read(path, kind)
    except formats.FormatError as error:
        raise RecipeError(str(error)) from None
    except OSError as error:
        raise RecipeError(f"{path}: cannot be read ({error.strerror or error}).") from None


def load_style(project: "str | Path", name: str) -> dict:
    """A style of the project, checked."""
    return _read_kind(_located(_project(project), "style", name), "style")


def load_recipe(project: "str | Path", name: str) -> "tuple[dict, str]":
    """A recipe of the project, checked, and the SHA-256 of its file."""
    path = _located(_project(project), "recipe", name)
    return _read_kind(path, "recipe"), sha256_of(path)


def workflow_path(project: "str | Path", name: str) -> "tuple[Path, str]":
    """Where a workflow is, and whether it is "project" or "plugin": the project's own wins."""
    root = _project(project)
    name = _checked_name("workflow", name)
    own, bundled = _folder(root, "workflow") / f"{name}.json", WORKFLOWS / f"{name}.json"
    if own.is_file():
        return own, "project"
    if bundled.is_file():
        return bundled, "plugin"
    raise RecipeError(f'there is no workflow called "{name}". There are: {_shown_names(sorted({*_names(_folder(root, "workflow")), *_names(WORKFLOWS)}))}.')


def load_generator(project: "str | Path", name: str) -> dict:
    """The command that makes the sounds of a recipe, as keepcool.json declares it now: {"command": name, "run": [...], "cwd": "."}.

    RecipeError if keepcool.json does not declare it or declares it wrongly. Whether a person approved it is another question (trust.py), asked when it is run.
    """
    path = _project(project) / "keepcool" / "keepcool.json"
    try:
        declared = formats.read(path, "config").get("commands", {}) if path.is_file() else {}
    except (formats.FormatError, OSError) as error:
        raise RecipeError(str(error)) from None
    command = declared.get(name)
    if command is None:
        raise RecipeError(f'the recipe makes its sounds with the command "{name}", which keepcool.json does not declare. It declares: {_shown_names(sorted(declared))}.')
    try:
        rounds.check_command(command)
    except rounds.RoundError as error:
        raise RecipeError(f'the command "{name}" of keepcool.json: {error}.') from None
    return {"command": name, "run": list(command["run"]), "cwd": command.get("cwd") or "."}


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON value")


def check_workflow(workflow: Any, where: str = "the workflow") -> None:
    """Whether a workflow has the shape ComfyUI wants: an object of node ids, each a node with a class_type and its inputs."""
    if not isinstance(workflow, dict) or not workflow:
        raise RecipeError(f"{where}: a workflow is an object with a node for each id, found {formats._spell(workflow)}. Is it the API format of ComfyUI, not the one that the editor saves?")
    problems = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str) or not isinstance(node.get("inputs"), dict):
            problems.append(f'node "{node_id}" is not {{"class_type": ..., "inputs": {{...}}}}')
        elif "_meta" in node and not (isinstance(node["_meta"], dict) and ("title" not in node["_meta"] or isinstance(node["_meta"]["title"], str))):
            problems.append(f'node "{node_id}" has a "_meta" that is not {{"title": a text}}')
    if problems:
        raise RecipeError(f"{where}: " + "; ".join(problems[:_SHOWN]) + ("; and more." if len(problems) > _SHOWN else ".") + " Is it the API format of ComfyUI, not the one that the editor saves?")


def load_workflow(project: "str | Path", name: str) -> "tuple[dict, dict]":
    """A workflow by name, and what says which one it was: {"name", "sha256", "source"}, the hash of the file as it is on disk."""
    path, source = workflow_path(project, name)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0  # _read tells what is wrong
    if size > comfy.MAX_WORKFLOW:  # looked at before the file is read: it is the project's, and may be of any size
        raise RecipeError(f"{path}: this file is {size} bytes, more than a workflow can be ({comfy.MAX_WORKFLOW}).")
    data = _read(path)
    if len(data) > comfy.MAX_WORKFLOW:
        raise RecipeError(f"{path}: this file is {len(data)} bytes, more than a workflow can be ({comfy.MAX_WORKFLOW}).")
    try:
        workflow = json.loads(data.decode("utf-8-sig"), parse_constant=_refuse_constant)
    except UnicodeDecodeError:
        raise RecipeError(f"{path}: not valid JSON (not UTF-8 text).") from None
    except ValueError as error:
        raise RecipeError(f"{path}: not valid JSON ({error}).") from None
    except RecursionError:
        raise RecipeError(f"{path}: not valid JSON (lists or objects nested too deeply).") from None
    check_workflow(workflow, str(path))
    return workflow, {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "source": source}


# Words


def _phrases(text: str) -> "list[str]":
    """The phrases of a prompt: what is between commas, except the commas inside brackets."""
    found, depth, start = [], 0, 0
    for place, character in enumerate(text):
        if character in "([{<":
            depth += 1
        elif character in ")]}>":
            depth = max(depth - 1, 0)
        elif character == "," and depth == 0:
            found.append(text[start:place])
            start = place + 1
    found.append(text[start:])
    return [" ".join(phrase.split()) for phrase in found if phrase.strip()]


def _same(phrase: str) -> str:
    return phrase.casefold()


def _added(words: "list[str]", text: str) -> "list[str]":
    """The phrases of text that words does not have yet; they are added to words."""
    new = []
    have = {_same(each) for each in words}
    for phrase in _phrases(text):
        if _same(phrase) not in have:
            have.add(_same(phrase))
            words.append(phrase)
            new.append(phrase)
    return new


def build_words(style: "str | None", subject: str, holding: "list[dict]", field_name: str) -> "tuple[str, list[dict]]":
    """The prompt (field_name "prompt") or the negative one ("negative"): the style, the subject, then the rules, no phrase twice.

    Also says which rule gave which phrases, as [{"id": ..., "scope": ..., "words": "..."}], leaving out a rule that gave none.
    """
    words: "list[str]" = []
    _added(words, style or "")
    _added(words, subject)
    given = []
    for rule in holding:
        if rule["acts"]["as"] != "prompt":
            continue
        new = _added(words, rule["acts"].get(field_name, ""))
        if new:
            given.append({"id": rule["id"], "scope": rule["scope"], "words": ", ".join(new)})
    return ", ".join(words), given


# Filling


def _titles(workflow: dict) -> "dict[str, list[str]]":
    found: "dict[str, list[str]]" = {}
    for node_id, node in workflow.items():
        title = node.get("_meta", {}).get("title") if isinstance(node.get("_meta"), dict) else None
        if isinstance(title, str):
            found.setdefault(title, []).append(node_id)
    return found


def _describe(workflow: dict, node_id: str) -> str:
    node = workflow[node_id]
    title = node.get("_meta", {}).get("title") if isinstance(node.get("_meta"), dict) else None
    return f'node {node_id} {formats._show(title)} ({node["class_type"]})' if title else f"node {node_id} ({node['class_type']})"


def _one_title(workflow: dict, titles: "dict[str, list[str]]", title: str, why: str) -> "tuple[str | None, str | None]":
    """The id of the one node with this title, or the problem, in words."""
    ids = titles.get(title, [])
    if len(ids) == 1:
        return ids[0], None
    there = ", ".join(formats._show(each) for each in sorted(titles)) or "none"
    if not ids:
        return None, f"no node is titled {formats._show(title)}, which {why}; the titles there are: {there}"
    return None, f'{len(ids)} nodes are titled {formats._show(title)} ({", ".join(ids)}), which {why}, and it must be one; the titles there are: {there}'


def _kind_of(value: Any) -> str:
    return "a text" if isinstance(value, str) else "true or false" if isinstance(value, bool) else "a number" if type(value) in (int, float) else "something else"


def _check_job(job: Any) -> None:
    if not isinstance(job, dict):
        raise RecipeError(f"a job is an object, found {formats._spell(job)}.")
    problems = [f'the job has no "{name}"' for name in ("item", "seed", "prompt", "negative", "parameters", "workflow") if name not in job]
    if problems:
        raise RecipeError("; ".join(problems) + ".")
    if not isinstance(job["item"], str) or not job["item"].strip():
        problems.append(f'"item" must be the id of the item, a text, found {formats._show(job["item"])}')
    if type(job["seed"]) is not int or not 0 <= job["seed"] <= formats.LARGEST_SEED:
        problems.append(f'"seed" must be a whole number from 0 to {formats.LARGEST_SEED}, found {formats._show(job["seed"])}')
    if not isinstance(job["prompt"], str) or not job["prompt"].strip():
        problems.append('"prompt" must be a text with something in it: the style and the subject both left it empty')
    if not isinstance(job["negative"], str):
        problems.append(f'"negative" must be a text, found {formats._show(job["negative"])}')
    nodes = job.get("nodes", {})
    problems += formats._linked_problems(nodes) if nodes else []
    if isinstance(nodes, dict) and "batch_size" in nodes:
        problems.append('"batch_size" cannot be sent to a node: one job is one picture, and its batch_size is always 1')
    problems += formats.parameters_problems(job["parameters"], '"parameters"', nodes if isinstance(nodes, dict) else {})
    if problems:
        raise RecipeError("; ".join(problems) + ".")


@dataclass
class _Setting:
    """One value to put into a node: what it is called, the role or title of its node, the inputs it may go to."""

    name: str
    value: Any
    role: "str | None"
    inputs: "tuple[str, ...]"
    linked: bool = False


def _holder(filled: dict, titles: "dict[str, list[str]]", title: str) -> "dict | None":
    """The inputs of the one node with this title, or None if there is none or more than one (which fill() tells where it matters)."""
    ids = titles.get(title, [])
    return filled[ids[0]]["inputs"] if len(ids) == 1 else None


def _settings(job: dict, titles: "dict[str, list[str]]", filled: "dict | None" = None) -> "list[_Setting]":
    nodes = job.get("nodes") or {}
    parameters = job["parameters"]
    sound = job.get("sound") if isinstance(job.get("sound"), dict) else None  # {} is a sound with nothing said of it
    found = [_Setting("prompt", job["prompt"], "prompt", ("text", "text_g"))]
    if sound is None or "negative" in titles or job["negative"].strip():  # a workflow of sounds may have no negative text at all: it zeroes the conditioning out (the words of rules are not built then, see _jobs_of)
        found.append(_Setting("negative", job["negative"], "negative", ("text", "text_g")))
    found.append(_Setting("seed", job["seed"], "sampler", ("seed", "noise_seed")))
    for name, value in parameters.items():
        if sound is not None and name not in nodes and name == "variant":
            found.append(_Setting(name, VARIANT_FILES[value], None, ("unet_name",)))
        elif sound is not None and name not in nodes and name == "time_signature":
            found.append(_Setting(name, str(value), *_MUSIC_TARGETS[name]))  # the node takes it as a text
        elif sound is not None and name not in nodes and name in _MUSIC_TARGETS:
            found.append(_Setting(name, value, *_MUSIC_TARGETS[name]))
        else:
            found.append(_Setting(name, value, *_TARGETS.get(name, (None, ()))))
    if sound is not None and filled is not None:
        encoder = _holder(filled, titles, "prompt")
        if "duration" in sound:
            found.append(_Setting("duration", max(sound["duration"], LEAST_LATENT_SECONDS), "latent", ("seconds",)))  # the shaping (timing) gets the true length
            for role, input_name in (("timing", "seconds_total"), ("prompt", "duration")):  # the places that must say the same length as the latent
                holder = _holder(filled, titles, role)
                if holder is not None and input_name in holder:
                    found.append(_Setting(f"duration of {role}", sound["duration"], role, (input_name,)))
        if encoder is not None and "seed" in encoder:  # the encoder of music has a seed of its own, for the codes it makes
            found.append(_Setting("seed of prompt", job["seed"], "prompt", ("seed",)))
        if parameters.get("variant") == "turbo" and "variant" not in nodes and encoder is not None and "top_p" in encoder and "top_p" not in nodes:
            found.append(_Setting("top_p", TURBO_TOP_P, "prompt", ("top_p",)))
    if "width" in parameters or "height" in parameters or "latent" in titles:
        found.append(_Setting("batch_size", 1, "latent", ("batch_size",)))
    found.append(_Setting("filename_prefix", f"keepcool-{job['item']}", "save", ("filename_prefix",)))
    for each in found:
        if each.name in nodes:
            each.role, each.inputs, each.linked = nodes[each.name]["title"], (nodes[each.name]["input"],), True
    return found


def fill(workflow: dict, job: dict) -> dict:
    """A copy of the workflow with what the job says in its nodes, ready for comfy.Comfy.submit(). The workflow itself is not changed.

    Every value is checked, and what cannot be set is an error that lists everything wrong in one go (RecipeError), so that nothing
    is sent to the server half filled. See the top of this file for the roles and what each takes.
    """
    check_workflow(workflow)
    _check_job(job)
    filled = copy.deepcopy(workflow)
    titles = _titles(filled)
    settings = _settings(job, titles, filled)
    problems: "list[str]" = []
    for role in ("image", "mask"):
        if role in titles and role not in job["parameters"]:
            problems.append(f'the workflow has a node titled "{role}" and the recipe gives no "{role}" parameter: say which file it is')
    needs: "dict[str, list[str]]" = {}
    for each in settings:
        if each.role is not None:
            needs.setdefault(each.role, []).append(each.name)
    for each in settings:
        problem = _put(filled, titles, each, needs)
        if problem and problem not in problems:
            problems.append(problem)
    if problems:
        raise RecipeError(f'workflow "{job["workflow"]["name"] if isinstance(job["workflow"], dict) else job["workflow"]}": ' + "; ".join(problems) + ".")
    return filled


def _put(filled: dict, titles: "dict[str, list[str]]", setting: _Setting, needs: "dict[str, list[str]]") -> "str | None":
    """Puts one value where it goes; the problem, in words, if it cannot go."""
    if setting.role is None and setting.name in ("checkpoint", "variant"):
        ids = [node_id for node_id, node in filled.items() if setting.inputs[0] in node["inputs"]]
        if len(ids) != 1:
            return (
                f'the workflow has no node with an input {setting.inputs[0]}, so the {setting.name} has no place; link another node under "nodes"'
                if not ids
                else f'the workflow has {len(ids)} nodes with an input {setting.inputs[0]} ({", ".join(_describe(filled, each) for each in ids)}): say which one takes "{setting.name}" under "nodes"'
            )
        node_id = ids[0]
    elif setting.role is None:
        return f'"{setting.name}" is not a parameter and no node of the recipe is linked under that name in "nodes"'
    else:
        why = f'is where {" and ".join(formats._show(name) for name in needs[setting.role])} go' + (' (linked in "nodes")' if setting.linked else "")
        node_id, problem = _one_title(filled, titles, setting.role, why)
        if problem:
            return problem
    assert node_id is not None
    inputs = filled[node_id]["inputs"]
    wanted = " or ".join(formats._show(name) for name in setting.inputs)
    if setting.name in ("prompt", "negative") and not setting.linked:
        names = ["text"] if "text" in inputs else ["tags"] if "tags" in inputs else ["text_g", "text_l"] if "text_g" in inputs and "text_l" in inputs else []  # the SDXL encoder has two, the encoder of music has tags
        wanted = '"text" or both "text_g" and "text_l" (or "tags", for music)'
    else:
        names = [name for name in setting.inputs if name in inputs][:1]  # the first of the names it may have: seed, or else noise_seed
    if not names:
        return f'{_describe(filled, node_id)} has no input {wanted}, which {setting.name} needs; its inputs are: {", ".join(inputs) or "none"}'
    for name in names:
        before = inputs[name]
        if isinstance(before, (list, dict)):
            where = f"node {before[0]}" if isinstance(before, list) and before else "something else"
            return f'input "{name}" of {_describe(filled, node_id)} is wired to {where}, and a wired input is never written over: take the wire away, or link the node that holds the value under "nodes"'
        if before is not None and _kind_of(before) != _kind_of(setting.value):
            return f'input "{name}" of {_describe(filled, node_id)} holds {_kind_of(before)}, and {setting.name} is {_kind_of(setting.value)}'
        inputs[name] = setting.value
    return None


def models_needed(workflow: dict, recipe: "dict | None" = None) -> "list[str]":
    """The model files that a workflow names in its loaders (ckpt_name, lora_name, vae_name, unet_name, clip_name...), in the order
    they come, and then those that the recipe lists under "models". Pass the workflow as filled, so that the checkpoint is the one
    the recipe chose. An input that is wired to another node names nothing here."""
    found: "list[str]" = []
    for node in workflow.values():
        for name, value in node["inputs"].items():
            if isinstance(value, str) and value.strip() and (_MODEL_INPUT.match(name) or (name == "model_name" and node["class_type"].endswith("Loader"))) and value not in found:
                found.append(value)
    for name in (recipe or {}).get("models", []):
        if isinstance(name, str) and name not in found:
            found.append(name)
    return found


def _loaded(workflow: dict) -> "list[tuple[str, str, str]]":
    """Each value that the server should know: [(class of the node, input, value)] of the loaders, the samplers and the schedulers."""
    found = []
    for node in workflow.values():
        for name, value in node["inputs"].items():
            if isinstance(value, str) and (_MODEL_INPUT.match(name) or name in _CHOICE_INPUTS or (name == "model_name" and node["class_type"].endswith("Loader"))):
                found.append((node["class_type"], name, value))
    return found


# Planning


def _seeds(seeds: Any) -> "list[int]":
    return list(range(seeds["from"], seeds["from"] + seeds["count"])) if isinstance(seeds, dict) else list(seeds)


def _item_id(subject: str, seed: int, whole: bool = False) -> str:
    """The id of the picture of a subject with a seed: the slug and the seed, and for a name too long for that (an id is 60 at most, and the seed must not be what is cut) the slug cut short, a hash of the slug, and the seed.

    These are the ids that plans have always had, and a plan that was interrupted goes on with them. whole: the hash is of the whole name instead
    of the slug, for a long name whose slug is the one of another long name of the same recipe (see _whole_names).
    """
    tail = f"-{seed}"
    name = rounds.slug(subject)
    if len(name) + len(tail) <= 60:
        return name + tail
    mark = hashlib.sha256((subject if whole else name).encode("utf-8")).hexdigest()[:6]
    return name[: 60 - len(tail) - len(mark) - 1].strip("-") + "-" + mark + tail


def _whole_names(document: dict) -> "set[str]":
    """The long names of a recipe whose ids are made from the whole name: a name that is cut by the slug, and whose slug is that of a name before it, which is different.

    The first of such names keeps the ids that it had before (a plan interrupted earlier must go on), the others are told apart by a hash of the whole name.
    A name that fits in an id is never in it: two of them with the same slug are a problem (see _subject_ids).
    """
    first: "dict[str, str]" = {}
    found: "set[str]" = set()
    for subject in document["subjects"]:
        name = subject["name"]
        slug = rounds.slug(name)
        if first.setdefault(slug, name) != name and all(len(slug) + len(f"-{seed}") > 60 for seed in _seeds_of(document, subject, quiet=True)):
            found.add(name)
    return found


class _Work:
    """A recipe read with everything it needs: its styles, its workflow, the rules, the earlier rounds. Problems are collected."""

    def __init__(self, project: "str | Path", name: str) -> None:
        self.project = _project(project)
        self.name = name
        self.document, self.sha = load_recipe(self.project, name)
        self.problems: "list[tuple[str | None, str]]" = []
        self.notes: "list[str]" = []
        self.workflow: "dict | None" = None
        self.workflow_info: "dict | None" = None
        self.generator: "dict | None" = None
        self.by_command = "generator" in self.document
        try:
            if self.by_command:
                self.generator = load_generator(self.project, self.document["generator"]["command"])
            else:
                self.workflow, self.workflow_info = load_workflow(self.project, self.document["workflow"])
        except RecipeError as error:
            self.problems.append((None, str(error)))
        self._styles: "dict[str, dict | None]" = {}
        try:
            self.rules = rules.load(self.project)
        except (formats.FormatError, OSError) as error:
            self.rules = []
            self.problems.append((None, str(error)))
        for each in self.styles_named():
            self.style(each)

    def styles_named(self) -> "list[str]":
        names = [self.document["style"]] if "style" in self.document else []
        names += [subject["style"] for subject in self.document["subjects"] if "style" in subject]
        return list(dict.fromkeys(names))

    def style(self, name: "str | None") -> "dict | None":
        if name is None:
            return None
        if name not in self._styles:
            try:
                self._styles[name] = load_style(self.project, name)
            except RecipeError as error:
                self._styles[name] = None
                self.problems.append((None, str(error)))
        return self._styles[name]


def _origin_marks(project: Path, family: str) -> "tuple[dict[str, tuple[str, dict]], str | None, list[str]]":
    """The latest origin of each subject of the family that was made by a recipe, found in the rounds there are (by subject), the
    name of the latest round of the family, and what could not be read."""
    last: "dict[str, tuple[str, dict]]" = {}
    notes: "list[str]" = []
    known = []
    folder = project / "keepcool" / "rounds"
    try:
        entries = sorted(entry for entry in folder.iterdir() if (entry / "round.json").is_file())
    except OSError:
        entries = []
    for entry in entries:
        try:
            document = rounds.read(entry)
        except (formats.FormatError, OSError) as error:
            notes.append(f"a round could not be read, so what changed since it is not known: {error}")
            continue
        if document["family"] == family:
            known.append((document["number"], entry.name, document))
    known.sort(key=lambda each: each[0])
    for _, name, document in known:
        for item in document["items"]:
            origin = item.get("origin")
            if isinstance(origin, dict) and isinstance(origin.get("recipe"), dict) and isinstance(item.get("subject"), str):
                last[rounds.slug(item["subject"])] = (name, origin)
    return last, known[-1][1] if known else None, notes


def _approved(project: Path, family: str) -> "list[str]":
    """The subjects, as the registry of the project keeps them, that have an approved picture in this family."""
    path = project / "keepcool" / "registry.json"
    if not path.is_file():
        return []
    try:
        entries = formats.read(path, "registry")["approved"]
    except (formats.FormatError, OSError) as error:
        raise RecipeError(str(error)) from None
    return [entry["subject"] for entry in entries if family == entry["family"] or rounds.slug(family) == rounds.slug(entry["family"])]


def _in_full(name: str) -> str:
    """A name as its id would say it if an id could be as long as it likes: what tells two names that shorten to the same id apart."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def _is_approved(name: str, names: "list[str]", approved: "list[str]") -> bool:
    """Whether a subject of the recipe has an approved picture: the registry has one of its name as its id says it (the slug).

    An id keeps only the beginning of a long name, so two names may shorten to the same one. Where the registry keeps a full name it is the full names
    that are compared, whether the other subject is in the recipe or not. Where it keeps only the short form, and more than one subject of the
    recipe shortens to it, nobody can tell of which one the picture is (that is a RecipeError that says so).
    """
    slug = rounds.slug(name)
    pair = [each for each in dict.fromkeys(names) if rounds.slug(each) == slug]
    kept = [each for each in approved if rounds.slug(each) == slug]
    if name in kept:
        return True
    alike = [each for each in pair if _in_full(each) == _in_full(name)]
    if len(alike) < 2 and any(_in_full(each) == _in_full(name) for each in kept):
        return True
    short = [each for each in kept if each not in pair and _in_full(each) == slug != _in_full(name)]
    if short and len(pair) > 1:
        raise RecipeError(f'the subjects {" and ".join(formats._show(each) for each in pair)} make the same ids ("{slug}-<seed>"), and the registry has an approved picture that says only {formats._show(short[0])}, so it cannot tell which of them it is a picture of. Say it in the recipe by giving one of them a name that differs in its first 60 characters.')
    return bool(short)


def _differences(job: dict, origin: Any) -> "list[str]":
    """What a job says that the origin of the earlier picture of the subject did not: style, prompt, negative, workflow, models, parameters."""
    if not isinstance(origin, dict):
        return ["style", "prompt", "negative", "workflow", "models", "parameters"]
    before = origin.get("workflow")
    pairs = (
        ("style", job["style"], origin.get("style")),
        ("prompt", job["prompt"], origin.get("prompt")),
        ("negative", job["negative"], origin.get("negative")),
        *((("workflow", job["workflow"]["sha256"], before.get("sha256") if isinstance(before, dict) else None),) if job["workflow"] else ()),
        *((("generator", job["generator"], origin.get("generator")),) if job.get("generator") else ()),
        ("models", sorted(job["models"]), sorted(origin["models"]) if isinstance(origin.get("models"), list) else None),
        ("parameters", job["parameters"], origin.get("parameters")),
        ("sound", job.get("sound"), origin.get("sound")),
    )
    return [name for name, now, then in pairs if now != then]


def _jobs_of(work: _Work, subject: dict) -> "list[dict] | None":
    """The jobs of one subject, one for each seed. None if what they need could not be read, which was said in work.problems."""
    document = work.document
    style_name = subject.get("style") or document.get("style")
    style = work.style(style_name)
    if style_name and style is None:
        return None
    seeds = _seeds_of(document, subject)
    nodes = document.get("nodes", {})
    layers = [("style", style.get("parameters", {})) if style else None, ("recipe", document.get("parameters", {})), ("subject", subject.get("parameters", {}))]
    parameters: dict = {}
    for layer in layers:
        if layer is None:
            continue
        found = formats.parameters_problems(layer[1], f'the {layer[0]}{f" {style_name}" if layer[0] == "style" else ""}: "parameters"', None if work.by_command else nodes)  # a command has parameters of its own
        if found:
            raise RecipeError("; ".join(found) + ".")
        parameters.update(layer[1])
    sound = _sound_of(work, subject, parameters, seeds) if work.by_command or (work.workflow is not None and saves_sounds(work.workflow)) else None  # decided by the workflow, or by the command
    if sound is not None and not work.by_command and parameters.get("variant") == "turbo" and "variant" not in nodes:
        for name, value in TURBO_PARAMETERS.items():
            parameters.setdefault(name, value)
    # What a rule says of pictures is not for a sound, and what it says of sounds is not for a picture: each recipe asks for its own kind (and a sound for its genre and class).
    if sound is None:
        holding = rules.applying(work.rules, style=style_name, family=document["family"], subject=subject["name"], kind="image")
    else:
        holding = rules.applying(work.rules, style=style_name, family=document["family"], subject=subject["name"], kind="audio", genre=sound.get("genre"), sound_class=sound.get("class"))
    unheard = [rule for rule in holding if rule["acts"]["as"] == "prompt" and rule["acts"].get("negative")] if sound is not None and not work.by_command and "negative" not in _titles(work.workflow or {}) else []
    if unheard:  # a workflow with no negative prompt (music) cannot take the negative words of a rule: they are left out, and the plan says so
        holding = [{**rule, "acts": {name: value for name, value in rule["acts"].items() if name != "negative"}} if rule in unheard else rule for rule in holding]
        for rule in unheard:
            note = f'the rule {rule["id"]} has negative words, and the workflow "{work.workflow_info["name"] if work.workflow_info else document.get("workflow")}" has no negative prompt: they were left out'
            if note not in work.notes:
                work.notes.append(note)
    prompt, given = build_words(style["prompt"] if style else None, subject["prompt"], holding, "prompt")
    negative, given_negative = build_words(style.get("negative") if style else None, subject.get("negative", ""), holding, "negative")
    by_rule: "dict[str, dict]" = {}
    for entry in given:
        by_rule[entry["id"]] = {"id": entry["id"], "scope": entry["scope"], "prompt": entry["words"]}
    for entry in given_negative:
        by_rule.setdefault(entry["id"], {"id": entry["id"], "scope": entry["scope"]})["negative"] = entry["words"]
    order = {rule["id"]: place for place, rule in enumerate(holding)}  # in the order the rules hold, widest first
    by_rule = dict(sorted(by_rule.items(), key=lambda each: order[each[0]]))
    jobs = []
    for variant, seed in enumerate(seeds, 1):
        jobs.append(
            {
                "item": _item_id(subject["name"], seed, subject["name"] in _whole_names(document)),
                "subject": subject["name"],
                "seed": seed,
                "style": style_name,
                "family": document["family"],
                "prompt": prompt,
                "negative": negative,
                "rules": list(by_rule.values()),
                "parameters": copy.deepcopy(parameters),
                "models": [],
                "workflow": {"name": work.workflow_info["name"], "sha256": work.workflow_info["sha256"]} if work.workflow_info else None,
                "recipe": {"name": work.name, "sha256": work.sha},
                "nodes": copy.deepcopy(nodes),
                **({"sound": copy.deepcopy(sound)} if sound is not None else {}),
                **({"generator": copy.deepcopy(work.generator), "variant": variant} if work.by_command else {}),
            }
        )
    if work.workflow is not None:
        filled = fill(work.workflow, jobs[0])  # all seeds fill the same way: the first shows what is wrong
        models = models_needed(filled, document)
        for note in _more_pictures(filled, work.workflow_info["name"]):
            if note not in work.notes:
                work.notes.append(note)
        for job in jobs:
            job["models"] = list(models)
    return jobs


def _voice_of(document: dict, subject: dict) -> Any:
    """What a subject says of its voice: the "voice" of the recipe with the fields of the subject's own over it, one by one (a recipe says the line once, each subject says who speaks).

    Anything that is not an object is returned as it is, for formats.voice_problems to say what is wrong with it."""
    found: dict = {}
    for source in (document, subject):
        if "voice" not in source:
            continue
        if not isinstance(source["voice"], dict):
            return source["voice"]
        found.update(source["voice"])
    return found or None


def _seeds_of(document: dict, subject: dict, quiet: bool = False) -> "list[int]":
    """The seeds of a subject: its own, the recipe's, or for a voice that says only its number of candidates, 1 to N.

    quiet: a subject whose seeds cannot be told gives none, instead of a RecipeError (the caller is looking at names, and the real problem is told where the jobs are made)."""
    if "seeds" in subject or "seeds" in document:
        return _seeds(subject.get("seeds", document.get("seeds")))
    try:
        return _candidate_seeds(document, subject)
    except RecipeError:
        if quiet:
            return []
        raise


def _candidate_seeds(document: dict, subject: dict) -> "list[int]":
    """The seeds of a voice that says only how many candidates it has: 1, 2, ... up to that number."""
    voice = _voice_of(document, subject)
    count = voice.get("candidates") if isinstance(voice, dict) else None
    if type(count) is not int or not 1 <= count <= formats.MOST_CANDIDATES:
        raise RecipeError(f'the subject {formats._show(subject.get("name"))} has no "seeds", so its voice must say how many "candidates" it has: a whole number from 1 to {formats.MOST_CANDIDATES}, found {formats._show(count)}.')
    return list(range(1, count + 1))


def _sound_of(work: "_Work", subject: dict, parameters: dict, seeds: "list[int]") -> dict:
    """What a subject of a recipe of sounds says of its sound (the subject over the recipe), checked; RecipeError for what cannot be made.

    The fields are read only here, because on a recipe of pictures the same names are the project's own."""
    document = work.document
    sound = {name: value for source in (document, subject) for name, value in formats._sound_fields(source).items()}
    voice = _voice_of(document, subject)
    if voice is not None:
        sound["voice"] = voice
    nodes = document.get("nodes", {})
    problems = _voice_kind_problems(work, sound) + formats.sound_problems(sound, "the sound") + ([] if work.by_command else formats.sound_parameter_problems(parameters, nodes, "parameters"))  # the names of the music encoder are the command's own in a recipe of a command
    if not problems and isinstance(sound.get("voice"), dict) and "candidates" in sound["voice"] and sound["voice"]["candidates"] != len(seeds):
        problems.append(f'the voice says {sound["voice"]["candidates"]} candidates and the subject has {len(seeds)} seeds: say one of them only, or the same number')
    if not problems:
        if "series" in sound and len(seeds) < sound["series"]:
            problems.append(f'"series" is {sound["series"]} and the subject has {len(seeds)} variant{"" if len(seeds) == 1 else "s"} (seeds): a series needs at least as many variants as it says, so give the subject more seeds')
        short = "duration" in sound and sound["duration"] < LEAST_LATENT_SECONDS and not work.by_command  # the least is a limit of ComfyUI, not of a command
        if short and not any(node.get("_meta", {}).get("title") == "timing" for node in work.workflow.values() if isinstance(node, dict) and isinstance(node.get("_meta"), dict)):
            problems.append(f'"duration" is {sound["duration"]} s, and this workflow cannot make a sound shorter than {LEAST_LATENT_SECONDS:g} s (the workflow sound-effect shapes a short one, with its timing node)')
        elif short:
            note = f'subject "{subject["name"]}": ComfyUI makes at least {LEAST_LATENT_SECONDS:g} s, so the file will be longer than the {sound["duration"]} s asked; the sound is shaped to {sound["duration"]} s'
            if note not in work.notes:
                work.notes.append(note)
    if problems:
        raise RecipeError("; ".join(problems) + ".")
    return sound


def _voice_kind_problems(work: "_Work", sound: dict) -> "list[str]":
    """A voice is made by a command of the project (KeepCool has no voice model, and no workflow of ComfyUI for voices): "voice" goes with a recipe that has a
    "generator" and with the genre "voice", which it gives by itself when the recipe says none. A command recipe of the genre "voice" without a "voice" is a recipe of
    sounds like any other (a sound of genre voice: no description, no band, no voice block in the job): the voice design is there when "voice" is."""
    problems = []
    if "voice" in sound and not work.by_command:
        problems.append('"voice" is for a recipe made by a command of the project ("generator"): KeepCool does not make voices with a workflow')
    if "voice" in sound and sound.setdefault("genre", "voice") != "voice":
        problems.append(f'a recipe with a "voice" is of the genre "voice", and this one says {formats._show(sound["genre"])}')
    return problems


def _more_pictures(filled: dict, name: str) -> "list[str]":
    """Where a filled workflow still asks for more than one picture at a time (an input batch_size or amount above 1, written by hand).

    The latent of the recipe is set to 1 by fill(); a job saves its first picture only, so the others would be drawn for nothing.
    """
    found = []
    for node_id, node in filled.items():
        for input_name in ("batch_size", "amount"):
            value = node["inputs"].get(input_name)
            if type(value) in (int, float) and value > 1:
                found.append(f'workflow "{name}": {_describe(filled, node_id)} has "{input_name}" {value}, so a job may draw several pictures, and only the first one it saves is kept')
    return found


def _subject_ids(document: dict) -> "list[str]":
    """The problems of the ids: a subject whose name has no letters or digits, and two subjects that make the same ids."""
    problems, slugs = [], {}
    whole = _whole_names(document)
    for subject in document["subjects"]:
        slug = rounds.slug(subject["name"])
        if not slug:
            problems.append(f'the subject {formats._show(subject["name"])} has no letters or digits in its name, so it has no id')
        slugs.setdefault(slug, []).append(subject["name"])
    for slug, names in slugs.items():
        if slug and len(names) > 1 and (len(set(names)) < len(names) or any(name not in whole for name in names[1:])):
            problems.append(f'the subjects {" and ".join(formats._show(each) for each in names)} make the same ids ("{slug}-<seed>")')
    return problems


def _each_subject(work: _Work) -> "dict[str, list[dict] | None]":
    """The jobs of every subject of the recipe, by name; None for one that has a problem (in work.problems, with its name)."""
    found: "dict[str, list[dict] | None]" = {}
    for message in _subject_ids(work.document):
        work.problems.append((None, message))
    for subject in work.document["subjects"]:
        try:
            found[subject["name"]] = _jobs_of(work, subject)
        except RecipeError as error:
            found[subject["name"]] = None
            work.problems.append((subject["name"], str(error)))
    return found


def _told(problems: "list[tuple[str | None, str]]") -> "list[str]":
    """Problems in words, the same problem of several subjects said once, with the subjects."""
    grouped: "dict[str, list[str]]" = {}
    for subject, message in problems:
        grouped.setdefault(message, [])
        if subject is not None:
            grouped[message].append(subject)
    return [message + (f" (subjects: {', '.join(subjects)})" if subjects else "") for message, subjects in grouped.items()]


def describe(project: "str | Path", recipe: str, subjects: "list[str] | None" = None, only_missing: bool = True) -> dict:
    """What a recipe would draw now, and why: {"recipe", "family", "jobs", "missing", "changes", "notes"}. See plan() for the jobs.

    "missing" says which of the subjects asked for (all, if none is asked for) have no approved picture in the registry yet, and how
    many that is. "changes" compares each subject with the latest picture of it that a recipe made, in the rounds of the family:
    {"since": the latest round of the family, "new": [...], "changed": {subject: [what]}, "same": [...], "gone": [subjects that were
    drawn then and are not in the recipe now]}. Each job carries its own part as "changes" (a list of what differs, or ["new subject"]).
    """
    work = _Work(project, recipe)
    document = work.document
    chosen = _chosen(document, subjects)
    made = _each_subject(work)
    wanted = [name for name in made if name in chosen]
    problems = [(who, message) for who, message in work.problems if who is None or who in wanted]
    if problems:
        raise RecipeError(f'recipe "{recipe}": ' + " | ".join(_told(problems)))
    notes = [f'subject "{who}": {message}' for who, message in work.problems if who is not None and who not in wanted]
    last, latest, unreadable = _origin_marks(work.project, document["family"])
    approved = _approved(work.project, document["family"])
    changes: dict = {"since": latest, "new": [], "changed": {}, "same": [], "gone": []}
    for name, jobs in made.items():
        if jobs is None:
            continue
        marks = last.get(rounds.slug(name))
        if marks is None:
            changes["new"].append(name)
            found = ["new subject"]
        else:
            found = _differences(jobs[0], marks[1])
            if found:
                changes["changed"][name] = found
            else:
                changes["same"].append(name)
        for job in jobs:
            job["changes"], job["since"] = found, marks[0] if marks else None
    drawn = {rounds.slug(name) for name in made}
    changes["gone"] = sorted(origin.get("subject", slug) for slug, (_, origin) in last.items() if slug not in drawn)
    every = [subject["name"] for subject in document["subjects"]]
    absent = [name for name in wanted if not _is_approved(name, every, approved)]
    jobs = [job for name in wanted if (not only_missing or name in absent) for job in made[name] or []]
    return {
        "recipe": recipe,
        "family": document["family"],
        "jobs": jobs,
        "missing": {"count": len(absent), "subjects": absent},
        "changes": changes,
        "notes": [*notes, *work.notes, *unreadable],
    }


def _chosen(document: dict, subjects: "list[str] | None") -> "list[str]":
    names = [subject["name"] for subject in document["subjects"]]
    if subjects is None:
        return names
    chosen = []
    for asked in subjects:
        found = next((name for name in names if name == asked), None) or next((name for name in names if rounds.slug(name) == rounds.slug(asked) and rounds.slug(asked)), None)
        if found is None:
            raise RecipeError(f"the recipe has no subject {formats._show(asked)}. Its subjects are: {', '.join(names)}.")
        if found not in chosen:
            chosen.append(found)
    return chosen


def plan(project: "str | Path", recipe: str, subjects: "list[str] | None" = None, only_missing: bool = True) -> "list[dict]":
    """The jobs to draw, one for each subject and seed, each filled in as far as it can be without a server:

    {"item": the id, "<slug of the subject>-<seed>", "subject", "seed", "style", "family", "prompt", "negative", "rules": [{"id",
    "scope", "prompt"?, "negative"?}] (which rule gave which words), "parameters" (style, recipe and subject, the narrowest winning),
    "models" (the files the workflow loads and the recipe lists), "workflow" and "recipe" ({"name", "sha256"}), "nodes" (what fill()
    needs), "changes" and "since" (see describe())}.

    subjects names the subjects to draw (all if none); only_missing leaves out those that have an approved picture in the registry.
    A recipe that is not sound, or a workflow that cannot be filled for a subject, is a RecipeError that says everything wrong.
    """
    return describe(project, recipe, subjects, only_missing)["jobs"]


def origin_of(job: dict) -> dict:
    """What the origin of the picture of a job says: how it was made. For the "origin" of an item in the sources.json of a round."""
    origin: dict = {"family": job["family"], "subject": job["subject"], "seed": job["seed"]}
    if job["style"]:
        origin["style"] = job["style"]
    origin.update(prompt=job["prompt"], negative=job["negative"], rules=job["rules"], parameters=job["parameters"], models=job["models"], recipe=job["recipe"])
    if job["workflow"] is not None:
        origin["workflow"] = job["workflow"]
    if isinstance(job.get("generator"), dict):
        origin.update(generator=copy.deepcopy(job["generator"]), variant=job["variant"])  # the line of the command as it was: a sound made again is made by that line
    if isinstance(job.get("sound"), dict):
        origin["sound"] = copy.deepcopy(job["sound"])  # a sound drawn again is the same kind of sound
    if job.get("fingerprints"):
        origin["fingerprints"] = dict(job["fingerprints"])  # the SHA-256 of each model file that was used, for those whose file was known
    return origin


def provenance_of(job: dict, version: "str | None" = None) -> dict:
    """Where a sound that a job made came from, in the shape of formats.provenance_problems: the generator, the workflow, the model files it loaded (each with
    its SHA-256 where it was known), the parameters it was given (the duration included), the seed, and the words. version is that of ComfyUI, if known."""
    prints = job.get("fingerprints") or {}
    parameters = copy.deepcopy(job["parameters"])
    if isinstance(job.get("sound"), dict) and "duration" in job["sound"]:
        parameters["duration"] = job["sound"]["duration"]
    provenance: dict = {
        "version": 1,  # it says nothing that the first version of the shape cannot say, so a KeepCool that reads only that one reads it too
        "generator": "comfyui",
        "workflow": dict(job["workflow"]),
        "models": [{"file": name, **({"sha256": prints[name]} if isinstance(prints.get(name), str) else {})} for name in job["models"]],
        "parameters": parameters,
        "seed": job["seed"],
        "prompt": job["prompt"],
    }
    if job["negative"]:
        provenance["negative"] = job["negative"]
    if version:
        provenance["comfyui"] = version
    return provenance


def sound_fields(job: dict, version: "str | None" = None) -> dict:
    """What the item of a round says of a sound that a job made, besides its origin: {"sound", "provenance"}; nothing for a job of pictures."""
    if not isinstance(job.get("sound"), dict):
        return {}
    if isinstance(job.get("generator"), dict):  # a command says where its sound came from itself (soundcommand.py): nothing is made up for it here
        return {"sound": copy.deepcopy(job["sound"])}
    return {"sound": copy.deepcopy(job["sound"]), "provenance": provenance_of(job, version)}


def again_jobs(project: "str | Path", recipe: str, origins: "list[dict]") -> "list[tuple[dict | None, str | None]]":
    """The jobs that draw again the pictures that the origins describe, with what is current now, one answer for each origin, in order.

    Each answer is (job, None) or (None, why not). The job has the seed, the prompt, the negative prompt, the rules and the parameters of
    the origin, the style it was drawn with, and what is current of the rest: the recipe, the workflow (the file of that name as it is now), the
    nodes, and the model files, which are those that the workflow loads now, so that what differs from the origin is only what was changed
    since: the models, the workflow, the version of the server. The checkpoint is the one that the recipe names now (the recipe is the
    place that says which model draws), and every other parameter is the origin's. A subject that the recipe does not have any more, or
    that cannot be filled in, is told as the reason; a recipe that is not sound is a RecipeError.
    """
    work = _Work(project, recipe)
    made = _each_subject(work)
    global_problems = [(who, message) for who, message in work.problems if who is None]
    if global_problems:
        raise RecipeError(f'recipe "{recipe}": ' + " | ".join(_told(global_problems)))
    whole = _whole_names(work.document)
    answers: "list[tuple[dict | None, str | None]]" = []
    for origin in origins:
        subject, seed = origin.get("subject"), origin.get("seed")
        jobs = made.get(subject) if isinstance(subject, str) else None
        if work.by_command:
            answers.append((None, f'the recipe "{recipe}" makes its sounds with a command, which is not run to be shown next to an approved sound'))
            continue
        if jobs is None or work.workflow is None:
            answers.append((None, f'the recipe "{recipe}" has no subject {formats._show(subject)} that can be drawn now'))
            continue
        if type(seed) is not int or not isinstance(origin.get("parameters"), dict) or not all(isinstance(origin.get(name), str) for name in ("prompt", "negative")):
            answers.append((None, "its origin does not say the seed, the words and the parameters it was drawn with"))
            continue
        if isinstance(origin.get("style"), str) and work.style(origin["style"]) is None:
            answers.append((None, f'the style "{origin["style"]}" is not there any more'))
            continue
        job = copy.deepcopy(next((each for each in jobs if each["seed"] == seed), jobs[0]))
        if isinstance(origin.get("sound"), dict):
            job["sound"] = copy.deepcopy(origin["sound"])
        parameters = copy.deepcopy(origin["parameters"])
        if "checkpoint" in job["parameters"]:
            parameters["checkpoint"] = job["parameters"]["checkpoint"]
        else:
            parameters.pop("checkpoint", None)
        job.update(
            item=_item_id(subject, seed, subject in whole),
            seed=seed,
            style=origin.get("style") if isinstance(origin.get("style"), str) else None,
            prompt=origin["prompt"],
            negative=origin["negative"],
            rules=copy.deepcopy(origin["rules"]) if isinstance(origin.get("rules"), list) else [],
            parameters=parameters,
        )
        try:
            job["models"] = models_needed(fill(work.workflow, job), work.document)
        except RecipeError as error:
            answers.append((None, str(error)))
            continue
        answers.append((job, None))
    return answers


# Checking


def _server_problems(address: str, filled: "list[dict]", raise_down: bool = False) -> "list[str]":
    """What the server at address does not have of the models, samplers and schedulers that the filled workflows name.

    A server that does not answer is a problem in the list; with raise_down it is comfy.Unreachable instead, for a caller that must tell a server that lacks something from one that could not be asked.
    """
    try:
        server = comfy.Comfy(address)
    except (ValueError, comfy.ComfyError) as error:
        return [str(error)]
    problems, offered = [], {}
    for workflow in filled:
        for kind, name, value in _loaded(workflow):
            if (kind, name) not in offered:
                try:
                    offered[(kind, name)] = server.available(kind, name)
                except comfy.Unreachable as error:
                    if raise_down:
                        raise
                    return [*problems, str(error)]
                except comfy.ComfyError as error:
                    offered[(kind, name)] = None
                    problems.append(str(error))
            have = offered[(kind, name)]
            if have is not None and value not in have:
                problem = f'ComfyUI at {address} has no {formats._show(value)} for "{name}" of {kind}; it has: {", ".join(have[:_SHOWN])}' + (f" and {len(have) - _SHOWN} more" if len(have) > _SHOWN else "")
                if (kind, name) in MODEL_FOLDERS:
                    problem += f'. The file goes in the folder "{MODEL_FOLDERS[(kind, name)]}" of the models folder of ComfyUI'
                    if value in ACCEPT_FIRST:
                        problem += f". This is {ACCEPT_FIRST[value]}"
                if problem not in problems:
                    problems.append(problem)
    declared: "dict[tuple[str, str], tuple[float | None, float | None]]" = {}
    for workflow in filled:  # the numbers that KeepCool puts in, against the least and the most that the server declares for them
        for node in workflow.values():
            for name in _FILLED_NUMBERS:
                value = node["inputs"].get(name)
                if type(value) not in (int, float):
                    continue
                key = (node["class_type"], name)
                if key not in declared:
                    try:
                        declared[key] = server.limits(*key)
                    except comfy.Unreachable as error:
                        if raise_down:
                            raise
                        return [*problems, str(error)]
                    except comfy.ComfyError:
                        declared[key] = (None, None)  # the server does not say, or has not the node: nothing to compare with
                least, most = declared[key]
                if (least is not None and value < least) or (most is not None and value > most):
                    problem = f'ComfyUI at {address} accepts {name} of {node["class_type"]} from {"no least" if least is None else f"{least:g}"} to {"no most" if most is None else f"{most:g}"}, and the workflow has {value:g}'
                    if problem not in problems:
                        problems.append(problem)
    return problems


def _listed_models(project: Path) -> "list[str] | None":
    """The files named in the list of models of keepcool.json; None if the project has no such list or no keepcool.json."""
    path = project / "keepcool" / "keepcool.json"
    if not path.is_file():
        return None
    config = formats.read(path, "config")
    if "models" not in config:
        return None
    return [each if isinstance(each, str) else each.get("file") for each in config["models"] if isinstance(each, (str, dict))]


def check(project: "str | Path", recipe: str, address: "str | None" = None, raise_down: bool = False) -> dict:
    """Everything wrong with a recipe, its styles and its workflow, in one go and without a server: {"recipe", "ok", "problems",
    "warnings", "subjects"}. A model that the workflow needs and the list of models of keepcool.json does not name is a warning.

    With an address, the server there is asked (comfy.Comfy.available) whether it has each model, sampler and scheduler that the
    filled workflows name; what it lacks is a problem.
    """
    try:
        work = _Work(project, recipe)
    except RecipeError as error:
        return {"recipe": recipe, "ok": False, "problems": [str(error)], "warnings": [], "subjects": 0}
    made = _each_subject(work)
    problems = _told(work.problems)
    warnings: "list[str]" = []
    filled = []
    for subjects in made.values():
        if subjects is not None and work.workflow is not None:
            filled.append(fill(work.workflow, subjects[0]))
    try:
        listed = _listed_models(work.project)
    except (formats.FormatError, OSError) as error:
        listed = None
        problems.append(str(error))
    if listed is not None:
        needed = list(dict.fromkeys(name for workflow in filled for name in models_needed(workflow, work.document)))
        warnings += [f"the list of models of keepcool.json does not name {formats._show(name)}, which the workflow loads" for name in needed if name not in listed]
    if address is not None:
        if not filled:
            warnings.append("the server was not asked: there is no workflow to ask about, because of the problems above")
        else:
            problems += _server_problems(address, filled, raise_down)
    return {"recipe": recipe, "ok": not problems, "problems": problems, "warnings": warnings, "subjects": len(work.document["subjects"])}


def listing(project: "str | Path") -> dict:
    """The styles, recipes and workflows there are: {"recipes": [{"name", "family", "style", "workflow", "subjects"} or {"name", "problem"}],
    "styles": [...], "workflows": [{"name", "source"}]}. A file that cannot be read is listed with its problem, not left out."""
    root = _project(project)
    recipes, styles = [], []
    for name in _names(_folder(root, "recipe")):
        try:
            document, _ = load_recipe(root, name)
            recipes.append({"name": name, "family": document["family"], "style": document.get("style"), **({"generator": document["generator"]["command"]} if "generator" in document else {"workflow": document["workflow"]}), "subjects": len(document["subjects"])})
        except RecipeError as error:
            recipes.append({"name": name, "problem": str(error)})
    for name in _names(_folder(root, "style")):
        try:
            load_style(root, name)
            styles.append({"name": name})
        except RecipeError as error:
            styles.append({"name": name, "problem": str(error)})
    own = _names(_folder(root, "workflow"))
    workflows = [{"name": name, "source": "project"} for name in own] + [{"name": name, "source": "plugin"} for name in _names(WORKFLOWS) if name not in own]
    return {"recipes": recipes, "styles": styles, "workflows": workflows}


def main(arguments: "list[str] | None" = None) -> int:
    """Checks a recipe, plans what it would draw, lists what there is. Says, in JSON, what it found."""
    parser = argparse.ArgumentParser(prog="python kc.py recipe", description="Recipes, styles and workflows of a project.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, words in (
        ("check", "all that is wrong with a recipe, its styles and its workflow, without a server; with --address also what the server lacks"),
        ("plan", "what the recipe would draw now: the jobs, what changed since the last round of the family, how many pictures are missing"),
        ("list", "the recipes, styles and workflows there are"),
    ):
        one = actions.add_parser(action, help=words)
        one.add_argument("--project", default=".", help="the folder of the project")
        if action != "list":
            one.add_argument("name", help="the name of the recipe")
        if action == "check":
            one.add_argument("--address", help="the address of a running ComfyUI, like http://127.0.0.1:8188, to ask which models, samplers and schedulers it has")
        if action == "plan":
            one.add_argument("--subject", action="append", dest="subjects", help="plan only this subject; may be repeated")
            one.add_argument("--all", action="store_true", help="plan the subjects that have an approved picture as well")
    options = parser.parse_args(arguments)
    try:
        if options.action == "list":
            result: Any = listing(options.project)
        elif options.action == "plan":
            result = describe(options.project, options.name, options.subjects, only_missing=not options.all)
        else:
            result = check(options.project, options.name, options.address)
    except (OSError, formats.FormatError, rules.RulesError, RecipeError) as error:
        print(f"keepcool: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
