"""Sounds made with ComfyUI: the recipe fields, the two workflows, the download, and what a round says of a sound.

The fake server answers as the real one does for sound: a saving node puts its file under "audio" in /history, not under "images".
"""

import json
import tempfile
import unittest
from pathlib import Path

from keepcool import comfy, formats, generate, pageserver, pictures, recipes, rounds
from keepcool.comfy import Comfy, ComfyError, Saved
from keepcool.recipes import RecipeError

from .fake_comfy import FakeComfy
from .pictures_for_tests import flac, opus, png, wav
from .test_generate import Case as GenerateCase

#: The nodes of ComfyUI that the workflows of sound use, as its source (nodes.py, comfy_extras/nodes_audio.py and nodes_ace.py) says them: the
#: inputs (the type of what is wired in, or None for a value set by hand) and the types of the outputs.
SOUND_NODES = {
    "UNETLoader": ({"unet_name": None, "weight_dtype": None}, ["MODEL"]),
    "VAELoader": ({"vae_name": None}, ["VAE"]),
    "DualCLIPLoader": ({"clip_name1": None, "clip_name2": None, "type": None, "device": None}, ["CLIP"]),
    "CLIPLoader": ({"clip_name": None, "type": None, "device": None}, ["CLIP"]),
    "CheckpointLoaderSimple": ({"ckpt_name": None}, ["MODEL", "CLIP", "VAE"]),
    "CLIPTextEncode": ({"text": None, "clip": "CLIP"}, ["CONDITIONING"]),
    "TextEncodeAceStepAudio1.5": (
        {"clip": "CLIP", "tags": None, "lyrics": None, "seed": None, "bpm": None, "duration": None, "timesignature": None, "language": None, "keyscale": None,
         "generate_audio_codes": None, "cfg_scale": None, "temperature": None, "top_p": None, "top_k": None, "min_p": None},
        ["CONDITIONING"],
    ),
    "ConditioningZeroOut": ({"conditioning": "CONDITIONING"}, ["CONDITIONING"]),
    "ConditioningStableAudio": ({"positive": "CONDITIONING", "negative": "CONDITIONING", "seconds_start": None, "seconds_total": None}, ["CONDITIONING", "CONDITIONING"]),
    "EmptyAceStep1.5LatentAudio": ({"seconds": None, "batch_size": None}, ["LATENT"]),
    "EmptyLatentAudio": ({"seconds": None, "batch_size": None}, ["LATENT"]),
    "ModelSamplingAuraFlow": ({"model": "MODEL", "shift": None}, ["MODEL"]),
    "KSampler": (
        {"model": "MODEL", "seed": None, "steps": None, "cfg": None, "sampler_name": None, "scheduler": None, "positive": "CONDITIONING", "negative": "CONDITIONING", "latent_image": "LATENT", "denoise": None},
        ["LATENT"],
    ),
    "VAEDecodeAudio": ({"samples": "LATENT", "vae": "VAE"}, ["AUDIO"]),
    "SaveAudio": ({"audio": "AUDIO", "filename_prefix": None}, []),
}

MUSIC = {
    "family": "tunes",
    "workflow": "music",
    "genre": "music",
    "duration": 30,
    "loop": True,
    "loudness": -16,
    "parameters": {"bpm": 96, "key": "A minor", "time_signature": 3, "lyrics": "[Instrumental]", "language": "unknown"},
    "subjects": [{"name": "calm town", "prompt": "calm village theme, soft piano, strings"}, {"name": "fight", "prompt": "fast drums, tense strings", "duration": 45, "loop": False}],
    "seeds": [11, 12],
}

EFFECT = {
    "family": "sfx",
    "workflow": "sound-effect",
    "genre": "effect",
    "duration": 2,
    "loudness": -18,
    "series": 3,
    "parameters": {"checkpoint": "stable-audio-open-1.0.safetensors"},
    "subjects": [{"name": "door", "prompt": "a wooden door closing", "negative": "music"}],
    "seeds": {"from": 1, "count": 3},
}


def bundled(name: str) -> dict:
    return json.loads((recipes.WORKFLOWS / f"{name}.json").read_text(encoding="utf-8"))


def node(workflow: dict, title: str) -> dict:
    return next(each for each in workflow.values() if each.get("_meta", {}).get("title") == title)


def read(document: dict) -> dict:
    return formats.loads(json.dumps({"format": "keepcool/recipe", "version": 2, **document}), "recipe.json", "recipe")


class Project(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "game"
        (self.project / "keepcool").mkdir(parents=True)

    def put(self, folder: str, name: str, document: dict, kind: "str | None" = None) -> Path:
        path = self.project / "keepcool" / folder / f"{name}.json"
        if kind:
            formats.write(path, kind, document)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def recipe(self, name: str = "tunes", base: "dict | None" = None, **changes: object) -> None:
        self.put("recipes", name, {**(base or MUSIC), **changes}, "recipe")

    def jobs(self, name: str = "tunes", **options: object) -> "list[dict]":
        return recipes.plan(self.project, name, **options)


class TheRecipeSaysWhatSoundItMakes(Project):
    def test_the_fields_are_read_on_the_recipe_and_on_a_subject_and_the_subject_wins(self) -> None:
        document = read(MUSIC)
        self.assertEqual((document["genre"], document["duration"], document["loop"], document["loudness"]), ("music", 30, True, -16))
        self.recipe()
        calm, fight = self.jobs()[0], self.jobs()[2]
        self.assertEqual(calm["sound"], {"genre": "music", "duration": 30, "loop": True, "loudness": -16})
        self.assertEqual(fight["sound"], {"genre": "music", "duration": 45, "loop": False, "loudness": -16})

    def test_a_class_is_read_on_the_recipe_and_on_a_subject_and_the_subject_wins(self) -> None:
        self.recipe(**{"class": "stinger"}, subjects=[{"name": "calm town", "prompt": "calm"}, {"name": "fight", "prompt": "drums", "class": "bed"}])
        calm, fight = self.jobs()[0], self.jobs()[2]
        self.assertEqual((calm["sound"]["class"], fight["sound"]["class"]), ("stinger", "bed"))
        self.recipe()
        self.assertNotIn("class", self.jobs()[0]["sound"])  # a recipe that says none is as it was

    def test_a_class_that_is_not_a_name_is_refused_with_the_field_named(self) -> None:
        for value in ("two words", "", 3, ["a"], None):
            with self.subTest(value=value):
                self.refused('"class" must be a name of 1 to 40 letters', **{"class": value})
        self.refused('"class"', subjects=[{"name": "x", "prompt": "y", "class": "no good"}])

    def test_the_class_of_a_picture_recipe_is_the_projects_own(self) -> None:
        self.put("recipes", "pics", {"family": "potions", "workflow": "text-to-image", "class": "two words", "subjects": [{"name": "x", "prompt": "y"}], "seeds": [1]}, "recipe")
        self.put("styles", "plain", {"prompt": "plain"}, "style")
        self.assertNotIn("sound", recipes.plan(self.project, "pics")[0])

    def test_series_is_recorded_and_a_recipe_without_it_has_none(self) -> None:
        self.recipe("sfx", EFFECT)
        self.assertEqual({job["sound"]["series"] for job in self.jobs("sfx")}, {3})
        self.recipe()
        self.assertNotIn("series", self.jobs()[0]["sound"])

    def test_a_recipe_of_sounds_is_written_in_version_two_and_one_of_pictures_stays_in_version_one(self) -> None:
        sound = self.put("recipes", "a", {**MUSIC}, "recipe")
        picture = self.put("recipes", "b", {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "y"}], "seeds": [1]}, "recipe")
        self.assertEqual((json.loads(sound.read_text())["version"], json.loads(picture.read_text())["version"]), (2, 1))
        self.put("recipes", "c", {"family": "tunes", "workflow": "music", "subjects": [{"name": "x", "prompt": "y", "genre": "voice"}], "seeds": [1]}, "recipe")
        self.assertEqual(json.loads((self.project / "keepcool" / "recipes" / "c.json").read_text())["version"], 2, "a subject that says its genre needs version 2 too")

    def test_a_recipe_written_before_still_reads(self) -> None:
        old = {"format": "keepcool/recipe", "version": 1, "family": "potions", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "y"}], "seeds": [1]}
        document = formats.loads(json.dumps(old), "old.json", "recipe")
        self.assertEqual((document["version"], document["family"]), (2, "potions"))
        self.assertNotIn("sound", self.jobs_of_picture(old))

    def jobs_of_picture(self, document: dict) -> dict:
        self.put("recipes", "old", {key: value for key, value in document.items() if key not in ("format", "version")}, "recipe")
        self.put("styles", "plain", {"prompt": "plain"}, "style")
        return recipes.plan(self.project, "old")[0]

    def refused(self, *words: str, base: "dict | None" = None, **changes: object) -> None:
        self.recipe(base=base, **changes)
        with self.assertRaises(RecipeError) as caught:
            self.jobs()
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_what_is_not_a_sound_is_refused_with_the_field_named(self) -> None:
        bad = {
            "genre": ("noise", '"genre" must be one of music, effect, voice, ambience'),
            "duration": (0, '"duration" must be a number of seconds above 0'),
            "loop": ("yes", '"loop" must be true or false'),
            "loudness": (5, '"loudness" must be a number of LUFS from -70 to 0'),
            "series": (0, '"series" must be a whole number from 1 to 64'),
        }
        for name, (value, words) in bad.items():
            with self.subTest(name=name):
                self.refused(words, **{name: value})
        for value in (True, 1001, -3):
            with self.subTest(duration=value):
                self.refused('"duration"', duration=value)
        self.refused('"genre"', subjects=[{"name": "x", "prompt": "y", "genre": "shout"}])

    def test_the_parameters_of_music_are_checked(self) -> None:
        for name, value in (("bpm", 5), ("bpm", True), ("key", "H minor"), ("key", "D"), ("key", "Cb major"), ("key", "E# minor"), ("time_signature", 5), ("language", "English"), ("language", "eng"), ("language", "xx"), ("variant", "fast"), ("lyrics", " ")):
            with self.subTest(name=name, value=value):
                self.refused(f'"{name}" must be', parameters={name: value})
        self.recipe(parameters={"bpm": 120, "key": "F# major", "time_signature": "6", "language": "it", "variant": "turbo", "lyrics": "[Instrumental]"})
        self.assertEqual(self.jobs()[0]["parameters"]["bpm"], 120)
        self.recipe(parameters={"key": "Bb minor", "language": "yue"})
        self.jobs()

    def test_a_series_needs_as_many_variants_as_it_says(self) -> None:
        self.refused("series", "3 and the subject has 2 variants", base=EFFECT, seeds=[1, 2])
        self.recipe("sfx", EFFECT, seeds=[1, 2, 3])
        self.assertEqual(len(self.jobs("sfx")), 3)
        self.refused("series", base=EFFECT, subjects=[{"name": "door", "prompt": "a door", "seeds": [1]}])

    def test_a_sound_shorter_than_a_second_is_shaped_by_the_timing_and_music_is_refused(self) -> None:
        self.refused("shorter than 1 s", duration=0.5)
        self.recipe("sfx", EFFECT, duration=0.5)
        job = self.jobs("sfx")[0]
        filled = recipes.fill(bundled("sound-effect"), job)
        self.assertEqual((node(filled, "latent")["inputs"]["seconds"], node(filled, "timing")["inputs"]["seconds_total"]), (1.0, 0.5))
        self.assertTrue(any("longer than the 0.5 s asked" in note for note in recipes.describe(self.project, "sfx")["notes"]))

    def test_an_audio_workflow_makes_sounds_with_or_without_the_fields(self) -> None:
        plain = {"family": "sfx", "workflow": "sound-effect", "parameters": EFFECT["parameters"], "subjects": [{"name": "door", "prompt": "a door"}], "seeds": [1]}
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [NoRuleOfPicturesReachesASound.RULE]})
        self.put("recipes", "plain", plain, "recipe")
        job = self.jobs("plain")[0]
        self.assertEqual((job["sound"], job["rules"], job["prompt"], job["negative"]), ({}, [], "a door", ""))
        self.assertNotIn("plain background", json.dumps(recipes.fill(bundled("sound-effect"), job)))
        self.put("recipes", "plainmusic", {"family": "t", "workflow": "music", "subjects": [{"name": "x", "prompt": "y"}], "seeds": [1]}, "recipe")
        self.assertEqual(self.jobs("plainmusic")[0]["sound"], {})

    def test_on_a_workflow_of_pictures_the_names_of_the_fields_are_the_projects_own(self) -> None:
        old = {"family": "potions", "workflow": "text-to-image", "loop": "yes", "genre": 3, "series": "many", "subjects": [{"name": "x", "prompt": "a potion", "loop": True, "duration": "long"}], "seeds": [1]}
        path = self.put("recipes", "old", {"format": "keepcool/recipe", "version": 1, **old})
        read_back = formats.read(path, "recipe")
        self.assertEqual((read_back["loop"], read_back["subjects"][0]["loop"]), ("yes", True))
        job = recipes.plan(self.project, "old")[0]
        self.assertNotIn("sound", job)
        self.assertEqual(recipes.describe(self.project, "old")["notes"], [])

    def test_the_musical_names_are_the_projects_own_when_linked_or_in_pictures(self) -> None:
        sampler = {"format": "keepcool/recipe", "version": 1, "family": "potions", "workflow": "text-to-image", "seeds": [1], "subjects": [{"name": "x", "prompt": "a potion"}],
                   "nodes": {"variant": {"title": "sampler", "input": "sampler_name"}, "key": {"title": "prompt", "input": "text"}}, "parameters": {"variant": "euler", "key": "a potion in A minor"}}
        self.put("recipes", "linked", sampler)
        job = recipes.plan(self.project, "linked")[0]
        filled = recipes.fill(bundled("text-to-image"), job)
        self.assertEqual((node(filled, "sampler")["inputs"]["sampler_name"], node(filled, "prompt")["inputs"]["text"]), ("euler", "a potion in A minor"))
        music = {**MUSIC, "nodes": {"variant": {"title": "sampler", "input": "sampler_name"}, "time_signature": {"title": "sampling", "input": "shift"}}, "parameters": {"variant": "euler", "time_signature": 2.5}}
        self.recipe("linkedmusic", music)
        filled = recipes.fill(bundled("music"), self.jobs("linkedmusic")[0])
        self.assertEqual((node(filled, "sampler")["inputs"]["sampler_name"], node(filled, "sampling")["inputs"]["shift"], node(filled, "unet")["inputs"]["unet_name"], node(filled, "prompt")["inputs"]["timesignature"]), ("euler", 2.5, "acestep_v1.5_xl_sft_bf16.safetensors", "4"))
        self.put("recipes", "bare", {"format": "keepcool/recipe", "version": 1, "family": "potions", "workflow": "text-to-image", "seeds": [1], "subjects": [{"name": "x", "prompt": "a potion"}], "parameters": {"bpm": 90}})
        with self.assertRaises(RecipeError) as caught:
            recipes.plan(self.project, "bare")
        self.assertIn('"bpm" is not a parameter', str(caught.exception))

    def test_the_sound_fields_alone_make_a_recipe_of_sounds_and_a_picture_recipe_has_no_sound(self) -> None:
        self.recipe("sfx", EFFECT)
        self.put("recipes", "pics", {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "y"}], "seeds": [1]}, "recipe")
        self.assertNotIn("sound", recipes.plan(self.project, "pics")[0])


class TheProvenanceIsChecked(unittest.TestCase):
    GOOD = {"version": 1, "generator": "comfyui", "workflow": {"name": "music", "sha256": "a" * 64}, "models": [{"file": "m.safetensors", "sha256": "b" * 64}, {"file": "v.safetensors"}],
            "parameters": {"bpm": 90}, "seed": 4, "prompt": "words", "comfyui": "0.4.2"}

    def test_a_whole_one_has_no_problem_and_may_carry_more(self) -> None:
        self.assertEqual(formats.provenance_problems(self.GOOD), [])
        self.assertEqual(formats.provenance_problems({**self.GOOD, "layers": [{"source": "a", "license": "b"}]}), [])

    def test_a_generator_that_is_not_known_needs_only_its_name_and_the_version(self) -> None:
        self.assertEqual(formats.provenance_problems({"version": 1, "generator": "command", "layers": []}), [])
        self.assertTrue(formats.provenance_problems({"version": 1}))
        self.assertTrue(formats.provenance_problems({"generator": "command"}))

    def test_each_part_of_a_comfyui_one_is_looked_at(self) -> None:
        for name, value in (("workflow", {"sha256": "a" * 64}), ("workflow", {"name": "m", "sha256": "xyz"}), ("models", [{"sha256": "a" * 64}]), ("models", "m"), ("parameters", []), ("seed", -1), ("seed", True), ("prompt", 3), ("version", 0)):
            with self.subTest(name=name):
                self.assertTrue(formats.provenance_problems({**self.GOOD, name: value}), name)

    def test_a_newer_version_is_refused_with_what_to_do(self) -> None:
        found = formats.provenance_problems({**self.GOOD, "version": 4})
        self.assertIn("Update the KeepCool plugin", found[0])


class TheWorkflowsAreFilled(Project):
    def test_each_node_is_a_class_of_comfyui_with_its_inputs_and_wires_of_the_right_type(self) -> None:
        for name in ("music", "sound-effect"):
            workflow = bundled(name)
            for node_id, each in workflow.items():
                with self.subTest(workflow=name, node=node_id, kind=each["class_type"]):
                    self.assertIn(each["class_type"], SOUND_NODES)
                    inputs, _ = SOUND_NODES[each["class_type"]]
                    self.assertEqual(set(each["inputs"]), set(inputs))
                    for input_name, value in each["inputs"].items():
                        if isinstance(value, list):
                            outputs = SOUND_NODES[workflow[value[0]]["class_type"]][1]
                            self.assertEqual(outputs[value[1]], inputs[input_name])
                        else:
                            self.assertIsNone(inputs[input_name])

    def test_the_music_graph_is_the_one_known_to_work(self) -> None:
        workflow = bundled("music")
        self.assertEqual(node(workflow, "unet")["inputs"], {"unet_name": "acestep_v1.5_xl_sft_bf16.safetensors", "weight_dtype": "default"})
        self.assertEqual(node(workflow, "text encoders")["inputs"], {"clip_name1": "qwen_0.6b_ace15.safetensors", "clip_name2": "qwen_4b_ace15.safetensors", "type": "ace", "device": "default"})
        encoder = node(workflow, "prompt")["inputs"]
        self.assertEqual((encoder["lyrics"], encoder["timesignature"], encoder["language"], encoder["keyscale"], encoder["generate_audio_codes"], encoder["cfg_scale"], encoder["temperature"], encoder["top_p"], encoder["top_k"], encoder["min_p"]),
                         ("[Instrumental]", "4", "unknown", "D minor", True, 2.0, 0.85, 1.0, 0, 0.0))
        self.assertEqual(node(workflow, "sampling")["inputs"]["shift"], 3.0)
        sampler = node(workflow, "sampler")["inputs"]
        self.assertEqual((sampler["steps"], sampler["cfg"], sampler["sampler_name"], sampler["scheduler"], sampler["denoise"]), (50, 7.0, "euler", "simple", 1.0))
        self.assertEqual(node(workflow, "save")["class_type"], "SaveAudio")

    def test_music_is_filled_in_every_place_it_has(self) -> None:
        self.recipe()
        job = self.jobs()[0]
        filled = recipes.fill(bundled("music"), job)
        encoder = node(filled, "prompt")["inputs"]
        self.assertEqual((encoder["tags"], encoder["bpm"], encoder["keyscale"], encoder["timesignature"], encoder["lyrics"], encoder["language"]), ("calm village theme, soft piano, strings", 96, "A minor", "3", "[Instrumental]", "unknown"))
        self.assertEqual((encoder["duration"], node(filled, "latent")["inputs"]["seconds"]), (30, 30), "the encoder and the latent say the same length")
        self.assertEqual((encoder["seed"], node(filled, "sampler")["inputs"]["seed"]), (11, 11), "the seed is in the encoder and in the sampler")
        self.assertEqual(node(filled, "save")["inputs"]["filename_prefix"], f"keepcool-{job['item']}")
        self.assertEqual(node(filled, "unet")["inputs"]["unet_name"], "acestep_v1.5_xl_sft_bf16.safetensors")
        self.assertEqual(node(filled, "sampler")["inputs"]["steps"], 50)
        self.assertEqual(node(bundled("music"), "prompt")["inputs"]["tags"], "a piece of music", "the workflow itself is not changed")

    def test_the_subject_may_say_another_length(self) -> None:
        self.recipe()
        filled = recipes.fill(bundled("music"), self.jobs()[2])
        self.assertEqual((node(filled, "latent")["inputs"]["seconds"], node(filled, "prompt")["inputs"]["duration"]), (45, 45))

    def test_the_turbo_model_comes_with_what_it_needs_unless_the_recipe_says_otherwise(self) -> None:
        self.recipe(parameters={**MUSIC["parameters"], "variant": "turbo"})
        job = self.jobs()[0]
        self.assertEqual((job["parameters"]["steps"], job["parameters"]["cfg"]), (8, 1.0), "the plan shows what will be asked")
        filled = recipes.fill(bundled("music"), job)
        self.assertEqual((node(filled, "unet")["inputs"]["unet_name"], node(filled, "sampler")["inputs"]["steps"], node(filled, "sampler")["inputs"]["cfg"], node(filled, "prompt")["inputs"]["top_p"]), ("acestep_v1.5_xl_turbo_bf16.safetensors", 8, 1.0, 0.9))
        self.assertIn("acestep_v1.5_xl_turbo_bf16.safetensors", job["models"])
        self.recipe(parameters={**MUSIC["parameters"], "variant": "turbo", "steps": 12})
        self.assertEqual(self.jobs()[0]["parameters"]["steps"], 12)
        self.recipe(parameters={**MUSIC["parameters"], "variant": "sft"})
        self.assertEqual(node(recipes.fill(bundled("music"), self.jobs()[0]), "unet")["inputs"]["unet_name"], "acestep_v1.5_xl_sft_bf16.safetensors")

    def test_sound_effects_are_filled_in_every_place_they_have(self) -> None:
        self.recipe("sfx", EFFECT)
        job = self.jobs("sfx")[1]
        filled = recipes.fill(bundled("sound-effect"), job)
        self.assertEqual((node(filled, "prompt")["inputs"]["text"], node(filled, "negative")["inputs"]["text"]), ("a wooden door closing", "music"))
        self.assertEqual((node(filled, "latent")["inputs"]["seconds"], node(filled, "timing")["inputs"]["seconds_total"], node(filled, "timing")["inputs"]["seconds_start"]), (2, 2, 0.0))
        self.assertEqual((node(filled, "sampler")["inputs"]["seed"], node(filled, "checkpoint")["inputs"]["ckpt_name"]), (2, "stable-audio-open-1.0.safetensors"))
        self.assertEqual(job["models"], ["stable-audio-open-1.0.safetensors", "t5_base.safetensors"])

    def test_the_turbo_variant_has_no_place_in_a_workflow_without_a_unet(self) -> None:
        self.recipe("sfx", EFFECT, parameters={**EFFECT["parameters"], "variant": "turbo"})
        with self.assertRaises(RecipeError) as caught:
            self.jobs("sfx")
        self.assertIn("no node with an input unet_name", str(caught.exception))

    def test_music_with_a_negative_text_and_no_node_for_it_is_told(self) -> None:
        self.recipe(subjects=[{"name": "calm town", "prompt": "calm", "negative": "loud"}])
        with self.assertRaises(RecipeError) as caught:
            self.jobs()
        self.assertIn('no node is titled "negative"', str(caught.exception))

    def test_nothing_is_told_of_pictures_in_the_plan_of_sounds(self) -> None:
        self.recipe()
        plan = recipes.describe(self.project, "tunes")
        self.assertEqual(plan["notes"], [])


class NoRuleOfPicturesReachesASound(Project):
    RULE = {"id": "r-001", "text": "plain", "defect": "busy", "state": "active", "origin": "note", "scope": {"level": "project"}, "acts": {"as": "prompt", "prompt": "plain background", "negative": "photo"}, "created": "2026-01-31T09:00:00Z", "history": []}

    def test_the_rule_reaches_a_picture_and_not_a_sound(self) -> None:
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [self.RULE]})
        self.put("recipes", "pics", {"family": "potions", "workflow": "text-to-image", "subjects": [{"name": "x", "prompt": "a potion"}], "seeds": [1]}, "recipe")
        picture = recipes.plan(self.project, "pics")[0]
        self.assertEqual((picture["prompt"], [each["id"] for each in picture["rules"]]), ("a potion, plain background", ["r-001"]))
        for name, base, workflow in (("tunes", MUSIC, "music"), ("sfx", EFFECT, "sound-effect")):
            self.recipe(name, base)
            job = self.jobs(name)[0]
            self.assertEqual(job["rules"], [], name)
            self.assertNotIn("plain background", job["prompt"])
            self.assertNotIn("photo", job["negative"])
            filled = recipes.fill(bundled(workflow), job)
            self.assertNotIn("plain background", json.dumps(filled), name)
            self.assertNotIn("photo", json.dumps(filled), name)

    def test_the_plan_of_a_sound_says_no_rule_adds_words(self) -> None:
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [self.RULE]})
        self.recipe()
        self.assertEqual(generate._rules_adding_words(self.jobs()), [])


class TheServerLacksAModel(Project):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeComfy()
        self.addCleanup(self.fake.stop)

    def test_stable_audio_is_used_only_when_the_server_has_it_and_the_message_says_where_it_goes(self) -> None:
        self.recipe("sfx", EFFECT)
        found = recipes.check(self.project, "sfx", self.fake.address)
        self.assertFalse(found["ok"])
        text = " ".join(found["problems"])
        self.assertIn("stable-audio-open-1.0.safetensors", text)
        self.assertIn('folder "checkpoints" of the models folder of ComfyUI', text)
        self.assertIn("KeepCool does not download it", text)
        self.fake.models.append("stable-audio-open-1.0.safetensors")
        self.assertTrue(recipes.check(self.project, "sfx", self.fake.address)["ok"])

    def test_a_number_under_what_the_server_declares_is_told_before_anything_is_sent(self) -> None:
        flow = bundled("sound-effect")
        node(flow, "sampler")["inputs"]["steps"] = 0
        self.put("workflows", "short", flow)
        self.recipe("sfx", EFFECT, workflow="short")
        self.fake.models.append("stable-audio-open-1.0.safetensors")
        found = recipes.check(self.project, "sfx", self.fake.address)
        self.assertFalse(found["ok"])
        self.assertIn("accepts steps of KSampler from 1 to 10000, and the workflow has 0", " ".join(found["problems"]))

    def test_a_music_file_that_is_missing_says_its_folder(self) -> None:
        self.recipe()
        self.assertTrue(recipes.check(self.project, "tunes", self.fake.address)["ok"])
        self.fake.sound_models["vae"].clear()
        found = recipes.check(self.project, "tunes", self.fake.address)
        self.assertFalse(found["ok"])
        self.assertIn("ace_1.5_vae.safetensors", found["problems"][0])
        self.assertIn('folder "vae"', found["problems"][0])
        self.assertNotIn("KeepCool does not download", found["problems"][0])


class TheSoundsAreDownloaded(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeComfy()
        self.addCleanup(self.fake.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.into = Path(folder.name) / "got"
        self.comfy = self.client()

    def client(self, **options: object) -> Comfy:
        return Comfy(self.fake.address, poll_s=0.01, settle_s=0.01, down_s=1.0, lost_s=0.1, request_s=5.0, **options)  # type: ignore[arg-type]

    def made(self) -> str:
        """A job of the music workflow that also saves a picture, so that what is told apart is seen."""
        flow = bundled("music")
        flow["11"] = {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "pic"}, "_meta": {"title": "picture"}}
        job = self.comfy.submit(flow, round="r", project="p", item="i")
        return self.comfy.wait(job)

    def test_the_history_tells_the_sound_under_audio_and_the_two_are_not_mixed(self) -> None:
        job = self.made()
        entry = self.fake.history[job]["outputs"]
        self.assertEqual(sorted(entry), ["10", "11"])
        self.assertEqual(list(entry["10"]), ["audio"])
        sounds, pics = self.comfy.sounds(job), self.comfy.pictures(job)
        self.assertEqual([(each.title, each.filename.rpartition(".")[2]) for each in sounds], [("save", "flac")])
        self.assertEqual([(each.title, each.filename.rpartition(".")[2]) for each in pics], [("picture", "png")])

    def test_a_sound_is_fetched_whole_and_a_picture_is_not_taken_for_one(self) -> None:
        job = self.made()
        path = self.comfy.download_sound(self.comfy.sounds(job)[0], self.into)
        self.assertEqual((path.parent, path.suffix, path.read_bytes()[:4]), (self.into.resolve(), ".flac", b"fLaC"))
        self.assertEqual(pictures.kind_of(path.read_bytes()), "flac")
        with self.assertRaises(ComfyError) as caught:
            self.comfy.download(self.comfy.sounds(job)[0], self.into)
        self.assertIn("not a picture", str(caught.exception))
        with self.assertRaises(ComfyError) as caught:
            self.comfy.download_sound(self.comfy.pictures(job)[0], self.into)
        self.assertIn("extension of a sound", str(caught.exception))

    def test_it_is_never_put_over_a_file_that_is_there(self) -> None:
        saved = self.comfy.sounds(self.made())[0]
        first, second = self.comfy.download_sound(saved, self.into), self.comfy.download_sound(saved, self.into)
        self.assertNotEqual(first, second)
        self.assertIn("(2)", second.name)
        self.assertTrue(first.is_file() and second.is_file())

    def test_what_has_an_unsafe_name_or_a_name_that_is_not_a_sound_is_left_out(self) -> None:
        job = self.made()
        fine = self.comfy.sounds(job)
        self.fake.history[job]["outputs"]["10"]["audio"] += [
            {"filename": "../escape.flac", "subfolder": "", "type": "output"},
            {"filename": "sub/escape.flac", "subfolder": "", "type": "output"},
            {"filename": "x.flac", "subfolder": "../up", "type": "output"},
            {"filename": "notes.txt", "subfolder": "", "type": "output"},
            {"filename": "script.exe", "subfolder": "", "type": "output"},
            {"filename": "preview.flac", "subfolder": "", "type": "temp"},
            {"filename": "tune.opus", "subfolder": "", "type": "output"},
        ]
        self.assertEqual([each.filename for each in self.comfy.sounds(job)], [fine[0].filename, "tune.opus"])
        self.assertEqual(len(self.comfy.sounds(job, temp=True)), 3)

    def test_the_extension_and_the_content_must_agree_and_be_a_sound(self) -> None:
        for name, content, words in (
            ("wrong.flac", wav(), "says flac and its content is wav"),
            ("pic.flac", png(), "is not a sound"),
            ("pic.mp3", b"<html>nothing</html>", "is not a sound"),
        ):
            with self.subTest(name=name):
                self.fake.put_file("output", "", name, content)
                with self.assertRaises(ComfyError) as caught:
                    self.comfy.download_sound(Saved("1", "save", name, "", "output"), self.into)
                self.assertIn(words, str(caught.exception))
        with self.assertRaises(ComfyError) as caught:
            self.comfy.download_sound(Saved("1", "save", "evil.exe", "", "output"), self.into)
        self.assertIn("extension of a sound", str(caught.exception))
        self.assertFalse(self.into.exists() and any(self.into.iterdir()), "nothing was written")

    def test_opus_and_mp3_are_taken_by_their_first_bytes(self) -> None:
        self.fake.put_file("output", "", "tune.opus", opus())
        self.fake.put_file("output", "", "a:b.flac", flac())
        self.fake.put_file("output", "", "song.mp3", b"ID3\x04\0\0\0\0\0\0" + bytes(32))
        names = [self.comfy.download_sound(Saved("1", "save", name, "", "output"), self.into).name for name in ("tune.opus", "a:b.flac", "song.mp3")]
        self.assertEqual(names, ["tune.opus", "a_b.flac", "song.mp3"])

    def test_a_sound_larger_than_the_limit_is_not_read(self) -> None:
        saved = self.comfy.sounds(self.made())[0]
        with self.assertRaises(ComfyError) as caught:
            self.client(max_sound=20).download_sound(saved, self.into)
        self.assertIn("more than", str(caught.exception))
        self.assertGreater(comfy.MAX_SOUND, comfy.MAX_PICTURE)

    def test_the_server_that_does_not_have_the_file_any_more_is_told(self) -> None:
        with self.assertRaises(ComfyError) as caught:
            self.comfy.download_sound(Saved("1", "save", "gone.flac", "", "output"), self.into)
        self.assertIn("404", str(caught.exception))

    def test_the_names_of_the_server_are_made_safe(self) -> None:
        self.assertEqual(comfy.safe_name("a:b.flac", "flac"), "a_b.flac")
        self.assertEqual(comfy.safe_name("tune.opus", "ogg"), "tune.opus")
        self.assertEqual(comfy.safe_name("tune.ogg", "ogg"), "tune.ogg")
        self.assertEqual(comfy.safe_name("..\\..\\x.wav", "wav"), "x.wav")


class RoundsKnowTheKindsOfSound(Project):
    def setUp(self) -> None:
        super().setUp()
        self.folder = self.project / "tunes-source"
        self.folder.mkdir()
        self.home = self.project.parent / "home"
        self.home.mkdir()

    def make(self, items: "list[dict]") -> dict:
        for name, content in (("a.flac", flac()), ("b.opus", opus()), ("c.wav", wav()), ("p.png", png())):
            (self.folder / name).write_bytes(content)
        formats.write(self.folder / "sources.json", "sources", {"items": items})
        made = rounds.create(self.project, kind="choose", source={"folder": str(self.folder), "family": "tunes"}, family="tunes", home=self.home)
        return rounds.read(made)

    def test_flac_and_opus_are_sounds_in_a_folder_without_a_list_too(self) -> None:
        for name, content in (("a.flac", flac()), ("b.opus", opus())):
            (self.folder / name).write_bytes(content)
        made = rounds.read(rounds.create(self.project, kind="choose", source={"folder": str(self.folder), "family": "tunes"}, family="tunes", home=self.home))
        self.assertEqual({(item["type"], Path(item["file"]).suffix) for item in made["items"]}, {("audio", ".flac"), ("audio", ".opus")})
        self.assertEqual((pageserver.TYPES[".flac"], pageserver.TYPES[".opus"]), ("audio/flac", "audio/ogg"))

    def test_a_flac_that_says_it_is_something_else_is_refused(self) -> None:
        (self.folder / "x.flac").write_bytes(wav())
        with self.assertRaises(rounds.RoundError) as caught:
            rounds.create(self.project, kind="choose", source={"folder": str(self.folder), "family": "tunes"}, family="tunes", home=self.home)
        self.assertIn("the name says flac", str(caught.exception))

    def test_the_sound_and_the_provenance_of_a_listed_item_go_into_the_round_as_they_are(self) -> None:
        provenance = {"version": 1, "generator": "command", "layers": [{"source": "a", "file": "a.wav", "license": "CC0", "address": "https://example.com/a"}]}
        made = self.make([{"id": "a", "subject": "door", "file": "a.flac", "sound": {"genre": "effect", "loop": False}, "provenance": provenance}, {"id": "b", "subject": "song", "file": "b.opus"}])
        first, second = made["items"]
        self.assertEqual((first["sound"], first["provenance"]), ({"genre": "effect", "loop": False}, provenance))
        self.assertNotIn("sound", second)

    def test_what_is_wrong_in_a_listed_sound_stops_the_round_with_the_item(self) -> None:
        for extra, words in (
            ({"sound": {"genre": "noise"}}, '"genre" must be one of'),
            ({"sound": {"colour": "red"}}, "is not a field of a sound"),
            ({"sound": "loud"}, "must be an object"),
            ({"provenance": {"generator": "command"}}, '"version"'),
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(rounds.RoundError) as caught:
                    self.make([{"id": "a", "subject": "door", "file": "a.flac", **extra}])
                self.assertIn("item 0", str(caught.exception))
                self.assertIn(words, str(caught.exception))

    def test_on_a_picture_sound_and_provenance_are_the_projects_own_fields(self) -> None:
        made = self.make([{"id": "p", "subject": "potion", "file": "p.png", "sound": "click.wav", "provenance": 3}])
        self.assertEqual((made["items"][0]["sound"], made["items"][0]["provenance"]), ("click.wav", 3))
        document = json.loads((self.project / "keepcool" / "rounds" / "tunes-01" / "round.json").read_text(encoding="utf-8"))
        formats.loads(json.dumps(document), "round.json", "round")  # a round written before reads as it did

    def test_a_round_written_with_a_bad_sound_does_not_read(self) -> None:
        made = self.make([{"id": "a", "subject": "door", "file": "a.flac", "sound": {"genre": "effect"}}])
        document = json.loads((self.project / "keepcool" / "rounds" / "tunes-01" / "round.json").read_text(encoding="utf-8"))
        document["items"][0]["sound"]["genre"] = "noise"
        with self.assertRaises(formats.FormatError):
            formats.loads(json.dumps(document), "round.json", "round")
        self.assertEqual(made["items"][0]["sound"], {"genre": "effect"})


class Generating(GenerateCase):
    """A plan and a run of sound recipes, against the fake server: the round has the sounds, what the recipe says of them, and where they came from."""

    def setUp(self) -> None:
        super().setUp()
        self.fake.models.append("stable-audio-open-1.0.safetensors")
        self.put("recipes", "tunes", MUSIC, "recipe")
        self.put("recipes", "sfx", EFFECT, "recipe")

    def plan_of(self, name: str) -> dict:
        return generate.plan(self.project, name, home=self.home)

    def test_a_round_of_music_has_the_sound_the_provenance_and_the_seed_of_each_variant(self) -> None:
        made = self.plan_of("tunes")
        self.assertEqual((made["images"], made["rules"]), (4, []))
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"], result["failed"], result["round"]), (False, 4, [], "tunes-01"))
        document = self.round("tunes-01")
        first, last = document["items"][0], document["items"][3]
        self.assertEqual((first["id"], first["type"], Path(first["file"]).suffix), ("calm-town-11", "audio", ".flac"))
        self.assertEqual(first["sound"], {"genre": "music", "duration": 30, "loop": True, "loudness": -16})
        self.assertEqual(last["sound"], {"genre": "music", "duration": 45, "loop": False, "loudness": -16})
        self.assertEqual((first["origin"]["seed"], document["items"][1]["origin"]["seed"], first["origin"]["sound"]), (11, 12, first["sound"]))
        provenance = first["provenance"]
        self.assertEqual((provenance["version"], provenance["generator"], provenance["seed"], provenance["workflow"]["name"], provenance["comfyui"]), (1, "comfyui", 11, "music", "0.4.2"))
        self.assertEqual(sorted(each["file"] for each in provenance["models"]), sorted(["acestep_v1.5_xl_sft_bf16.safetensors", "ace_1.5_vae.safetensors", "qwen_0.6b_ace15.safetensors", "qwen_4b_ace15.safetensors"]))
        self.assertEqual((provenance["parameters"]["bpm"], provenance["parameters"]["key"], provenance["parameters"]["duration"], provenance["prompt"]), (96, "A minor", 30, "calm village theme, soft piano, strings"))
        self.assertEqual(formats.provenance_problems(provenance), [])
        saved = self.project / "keepcool" / "rounds" / "tunes-01" / first["file"]
        self.assertEqual(saved.read_bytes()[:4], b"fLaC")
        sent = [entry["prompt"][2] for entry in self.fake.history.values()]
        self.assertEqual({node(each, "sampler")["inputs"]["seed"] for each in sent}, {11, 12})

    def test_the_class_goes_to_the_item_the_origin_and_a_sound_made_again(self) -> None:
        self.recipe_of_classes()
        self.run_it(self.plan_of("tunes"))
        items = self.round("tunes-01")["items"]
        self.assertEqual([(item["subject"], item["sound"]["class"], item["origin"]["sound"]["class"]) for item in items], [("calm town", "stinger", "stinger")] * 2 + [("fight", "bed", "bed")] * 2)
        origin = items[2]["origin"]
        again, why = recipes.again_jobs(self.project, origin["recipe"]["name"], [origin])[0]
        self.assertIsNotNone(again, why)
        self.assertEqual(again["sound"]["class"], "bed")

    def recipe_of_classes(self) -> None:
        self.put("recipes", "tunes", {**MUSIC, "class": "stinger", "subjects": [{"name": "calm town", "prompt": "calm village theme"}, {"name": "fight", "prompt": "fast drums", "class": "bed"}]}, "recipe")

    def test_a_series_is_recorded_on_each_sound_of_the_subject(self) -> None:
        made = self.plan_of("sfx")
        self.assertEqual(made["images"], 3)
        self.run_it(made)
        items = self.round("sfx-01")["items"]
        self.assertEqual([item["sound"] for item in items], [{"genre": "effect", "duration": 2, "loudness": -18, "series": 3}] * 3)
        self.assertEqual([item["provenance"]["seed"] for item in items], [1, 2, 3])
        self.assertEqual(items[0]["provenance"]["models"], [{"file": "stable-audio-open-1.0.safetensors"}, {"file": "t5_base.safetensors"}])

    def test_a_short_effect_goes_through_the_server_whole(self) -> None:
        self.put("recipes", "short", {**EFFECT, "duration": 0.5, "series": 1, "seeds": [1]}, "recipe")
        made = self.plan_of("short")
        self.assertTrue(any("longer than the 0.5 s asked" in note for note in made["notes"]), made["notes"])
        result = self.run_it(made)
        self.assertEqual((result["stopped"], result["made"]), (False, 1), result)
        item = self.round(result["round"])["items"][0]
        self.assertEqual((item["type"], item["sound"]["duration"], item["provenance"]["parameters"]["duration"]), ("audio", 0.5, 0.5))
        sent = next(iter(self.fake.history.values()))["prompt"][2]
        self.assertEqual((node(sent, "latent")["inputs"]["seconds"], node(sent, "timing")["inputs"]["seconds_total"]), (1.0, 0.5))

    def test_the_server_refuses_a_sound_under_a_second_as_the_real_one_does(self) -> None:
        flow = bundled("sound-effect")
        node(flow, "latent")["inputs"]["seconds"] = 0.5
        with self.assertRaises(comfy.Refused) as caught:
            Comfy(self.fake.address, request_s=5).submit(flow, round="r", project="p", item="i")
        self.assertIn("smaller than min", " ".join(each.message for each in caught.exception.problems))

    def test_an_audio_workflow_without_fields_makes_sounds_all_the_same(self) -> None:
        self.put("recipes", "plain", {"family": "plainsfx", "workflow": "sound-effect", "parameters": EFFECT["parameters"], "subjects": [{"name": "door", "prompt": "a door"}], "seeds": [1]}, "recipe")
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": [NoRuleOfPicturesReachesASound.RULE]})
        result = self.run_it(self.plan_of("plain"))
        self.assertEqual((result["stopped"], result["made"]), (False, 1), result)
        item = self.round(result["round"])["items"][0]
        self.assertEqual((item["type"], item["sound"], item["origin"]["rules"]), ("audio", {}, []))
        self.assertNotIn("plain background", json.dumps(next(iter(self.fake.history.values()))["prompt"][2]))

    def test_a_sound_is_not_made_small_by_the_pixel_chain_whatever_the_settings(self) -> None:
        self.put("styles", "pixel", {"prompt": "x", "pixel": {"size": {"height": 2}, "steps": {"reduce": {"method": "dominant"}}}}, "style")
        self.put("recipes", "tunes", {**MUSIC, "style": "pixel"}, "recipe")
        made = self.plan_of("tunes")
        self.assertNotIn("pixel", " ".join(made["notes"]))
        self.assertEqual(generate._pixel_of(self.project, generate.read_plan(self.project, made["id"])["jobs"][0]), {})
        self.assertFalse(self.run_it(made)["stopped"])
        self.assertEqual(self.round("tunes-01")["items"][0]["file"][-5:], ".flac")

    def test_the_run_does_not_go_on_without_the_model_that_the_server_lacks(self) -> None:
        self.fake.models.remove("stable-audio-open-1.0.safetensors")
        made = self.plan_of("sfx")
        self.refused(lambda: self.run_it(made), "stable-audio-open-1.0.safetensors", 'folder "checkpoints"')
        self.assertEqual(self.fake.executions, [])

    def test_a_sound_is_made_again_the_same_way_with_its_seed_and_its_kind(self) -> None:
        made = self.plan_of("tunes")
        self.run_it(made)
        origin = self.round("tunes-01")["items"][0]["origin"]
        again, why = recipes.again_jobs(self.project, origin["recipe"]["name"], [origin])[0]
        self.assertIsNotNone(again, why)
        self.assertEqual((again["seed"], again["prompt"], again["sound"], again["parameters"]), (origin["seed"], origin["prompt"], origin["sound"], origin["parameters"]))
        filled = recipes.fill(bundled("music"), again)
        self.assertEqual((node(filled, "prompt")["inputs"]["seed"], node(filled, "prompt")["inputs"]["tags"], node(filled, "latent")["inputs"]["seconds"]), (11, origin["prompt"], 30))

    def test_a_round_of_sounds_is_redone_with_a_new_seed_and_the_item_says_the_new_one(self) -> None:
        made = self.plan_of("tunes")
        self.run_it(made)
        result = self.redo_it("tunes-01", {"calm-town-11": "too long"}, new_seed=["calm-town-11"])
        self.assertFalse(result["stopped"], result)
        document = self.round(result["round"])
        new = next(item for item in document["items"] if item["id"] == "calm-town-11")
        old = next(item for item in document["items"] if item["id"] == "calm-town-12")
        self.assertNotEqual(new["provenance"]["seed"], 11)
        self.assertEqual((new["provenance"]["seed"], new["origin"]["seed"], new["sound"]), (new["origin"]["seed"], new["origin"]["seed"], {"genre": "music", "duration": 30, "loop": True, "loudness": -16}))
        self.assertEqual(old["provenance"]["seed"], 12, "what was not redone is as it was")
        self.assertEqual(old["sound"]["duration"], 30)


if __name__ == "__main__":
    unittest.main()
