"""Recipes: styles, recipes and workflows, the words of a prompt, workflows filled by title, plans and checks."""

import contextlib
import copy
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from keepcool import formats, recipes, rounds
from keepcool.recipes import RecipeError

from . import fake_comfy
from .fake_comfy import FakeComfy
from .pictures_for_tests import png

DOOR = Path(__file__).resolve().parent.parent / "plugin" / "kc.py"

#: The nodes of ComfyUI that the workflows of the plugin use, as its source says them: for each class the inputs (the type of what
#: is wired in, or None for a value set by hand) and the types of its outputs. A workflow that names another class or input would be
#: refused by a real server, which this suite cannot ask.
REAL_NODES = {
    "CheckpointLoaderSimple": ({"ckpt_name": None}, ["MODEL", "CLIP", "VAE"]),
    "CLIPTextEncode": ({"text": None, "clip": "CLIP"}, ["CONDITIONING"]),
    "EmptyLatentImage": ({"width": None, "height": None, "batch_size": None}, ["LATENT"]),
    "KSampler": (
        {"model": "MODEL", "seed": None, "steps": None, "cfg": None, "sampler_name": None, "scheduler": None, "positive": "CONDITIONING", "negative": "CONDITIONING", "latent_image": "LATENT", "denoise": None},
        ["LATENT"],
    ),
    "VAEDecode": ({"samples": "LATENT", "vae": "VAE"}, ["IMAGE"]),
    "SaveImage": ({"images": "IMAGE", "filename_prefix": None}, []),
    "LoadImage": ({"image": None}, ["IMAGE", "MASK"]),
    "LoadImageMask": ({"image": None, "channel": None}, ["MASK"]),
    "VAEEncode": ({"pixels": "IMAGE", "vae": "VAE"}, ["LATENT"]),
    "SetLatentNoiseMask": ({"samples": "LATENT", "mask": "MASK"}, ["LATENT"]),
}


def bundled(name: str) -> dict:
    return json.loads((recipes.WORKFLOWS / f"{name}.json").read_text(encoding="utf-8"))


def job(**changes: object) -> dict:
    """A job as plan() makes it, written by hand, for the tests that fill a workflow."""
    made = {
        "item": "red-potion-1",
        "subject": "red potion",
        "seed": 1,
        "style": None,
        "family": "potions",
        "prompt": "a red potion",
        "negative": "blurry",
        "rules": [],
        "parameters": {},
        "models": [],
        "workflow": {"name": "text-to-image", "sha256": "0" * 64},
        "recipe": {"name": "potions", "sha256": "1" * 64},
        "nodes": {},
    }
    made.update(changes)
    return made


def node(workflow: dict, title: str) -> dict:
    return next(each for each in workflow.values() if each.get("_meta", {}).get("title") == title)


class Case(unittest.TestCase):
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
            path.write_text(json.dumps(document, indent=2), encoding="utf-8")
        return path

    def style(self, name: str = "flat", **fields: object) -> Path:
        return self.put("styles", name, {"prompt": "flat colours", "negative": "photo", **fields}, "style")

    def recipe(self, name: str = "potions", without: "tuple[str, ...]" = (), **changes: object) -> Path:
        document = {
            "family": "potions",
            "style": "flat",
            "workflow": "text-to-image",
            "subjects": [{"name": "red potion", "prompt": "a red potion"}, {"name": "blue potion", "prompt": "a blue potion"}],
            "seeds": [1, 2],
        }
        return self.put("recipes", name, {key: value for key, value in {**document, **changes}.items() if key not in without}, "recipe")

    def workflow(self, name: str, document: dict) -> Path:
        return self.put("workflows", name, document)

    def rule(self, identifier: str, level: str = "project", name: "str | None" = None, state: str = "active", **acts: object) -> dict:
        scope: dict = {"level": level, **({"name": name} if name else {})}
        made = {
            "id": identifier,
            "text": f"rule {identifier}",
            "defect": f"defect {identifier}",
            "state": state,
            "origin": "note",
            "scope": scope,
            "acts": {"as": "prompt", **acts},
            "created": "2026-01-31T09:00:00Z",
            "history": [],
        }
        return made

    def rules(self, *rule_list: dict) -> None:
        formats.write(self.project / "keepcool" / "rules.json", "rules", {"rules": list(rule_list)})

    def plan(self, recipe: str = "potions", **options: object) -> "list[dict]":
        return recipes.plan(self.project, recipe, **options)

    def refused(self, *words: str) -> "contextlib.AbstractContextManager":
        outer = self

        class Expect:
            def __enter__(self) -> "Expect":
                return self

            def __exit__(self, kind, error, trace) -> bool:  # type: ignore[no-untyped-def]
                outer.assertIsNotNone(error, "a RecipeError was expected")
                outer.assertIsInstance(error, RecipeError)
                for word in words:
                    outer.assertIn(word, str(error))
                return True

        return Expect()


class StarterWorkflows(Case):
    def test_they_come_with_the_plugin_and_are_listed_as_such(self) -> None:
        listed = recipes.listing(self.project)["workflows"]
        self.assertEqual(sorted((each["name"], each["source"]) for each in listed), [("music", "plugin"), ("retouch", "plugin"), ("sound-effect", "plugin"), ("text-to-image", "plugin")])

    def test_each_node_is_a_class_of_comfyui_with_its_inputs_and_wires_of_the_right_type(self) -> None:
        for name in ("text-to-image", "retouch"):
            workflow = bundled(name)
            for node_id, each in workflow.items():
                with self.subTest(workflow=name, node=node_id, kind=each["class_type"]):
                    self.assertIn(each["class_type"], REAL_NODES)
                    inputs, _ = REAL_NODES[each["class_type"]]
                    self.assertEqual(set(each["inputs"]), set(inputs), "every input of the node is there, and none that the node does not have")
                    for input_name, value in each["inputs"].items():
                        if isinstance(value, list):
                            source, slot = value
                            outputs = REAL_NODES[workflow[source]["class_type"]][1]
                            self.assertLess(slot, len(outputs))
                            self.assertEqual(outputs[slot], inputs[input_name])
                        else:
                            self.assertIsNone(inputs[input_name], f"{input_name} is set by hand, so no wire is expected")

    def test_the_roles_are_titles_and_each_is_used_once(self) -> None:
        for name, roles in (("text-to-image", {"prompt", "negative", "latent", "sampler", "save"}), ("retouch", {"prompt", "negative", "sampler", "save", "image", "mask"})):
            titles = recipes._titles(bundled(name))
            with self.subTest(workflow=name):
                self.assertLessEqual(roles, set(titles))
                self.assertEqual([title for title, ids in titles.items() if len(ids) > 1], [])

    def test_text_to_image_is_filled_in_every_place_it_has(self) -> None:
        parameters = {"width": 832, "height": 1216, "steps": 25, "cfg": 6.5, "sampler": "euler", "scheduler": "normal", "denoise": 1, "checkpoint": "mine.safetensors"}
        filled = recipes.fill(bundled("text-to-image"), job(parameters=parameters, seed=2**64 - 1))
        self.assertEqual(node(filled, "prompt")["inputs"]["text"], "a red potion")
        self.assertEqual(node(filled, "negative")["inputs"]["text"], "blurry")
        self.assertEqual({key: value for key, value in node(filled, "latent")["inputs"].items()}, {"width": 832, "height": 1216, "batch_size": 1})
        sampler = node(filled, "sampler")["inputs"]
        self.assertEqual((sampler["seed"], sampler["steps"], sampler["cfg"], sampler["sampler_name"], sampler["scheduler"], sampler["denoise"]), (2**64 - 1, 25, 6.5, "euler", "normal", 1))
        self.assertEqual(node(filled, "save")["inputs"]["filename_prefix"], "keepcool-red-potion-1")
        self.assertEqual(node(filled, "checkpoint")["inputs"]["ckpt_name"], "mine.safetensors")
        self.assertEqual(sampler["model"], ["1", 0], "the wires are as they were")

    def test_what_the_recipe_does_not_say_stays_as_the_workflow_has_it(self) -> None:
        filled = recipes.fill(bundled("text-to-image"), job())
        self.assertEqual(node(filled, "latent")["inputs"], {"width": 1024, "height": 1024, "batch_size": 1})
        self.assertEqual(node(filled, "sampler")["inputs"]["steps"], 30)

    def test_retouch_takes_the_picture_and_the_mask_and_keeps_denoise_for_the_recipe(self) -> None:
        workflow = bundled("retouch")
        filled = recipes.fill(workflow, job(parameters={"image": "hero.png", "mask": "hero-mask.png", "denoise": 0.45}))
        self.assertEqual(node(filled, "image")["inputs"]["image"], "hero.png")
        self.assertEqual(node(filled, "mask")["inputs"]["image"], "hero-mask.png")
        self.assertEqual(node(filled, "sampler")["inputs"]["denoise"], 0.45)
        self.assertIn("SetLatentNoiseMask", node(workflow, "noise-mask")["_meta"]["note"], "the reason for the choice is in the workflow")
        self.assertIn("VAEEncodeForInpaint", node(workflow, "noise-mask")["_meta"]["note"])

    def test_retouch_without_its_picture_or_with_a_size_it_has_no_place_for_is_refused(self) -> None:
        with self.refused('node titled "image"', 'no "image" parameter'):
            recipes.fill(bundled("retouch"), job(parameters={"mask": "m.png"}))
        with self.refused('no node is titled "latent"', '"width"'):
            recipes.fill(bundled("retouch"), job(parameters={"image": "a.png", "mask": "a.png", "width": 512}))

    def test_a_picture_for_a_workflow_that_has_no_image_is_refused(self) -> None:
        with self.refused('no node is titled "image"'):
            recipes.fill(bundled("text-to-image"), job(parameters={"image": "a.png"}))


class Words(Case):
    def test_the_style_comes_first_then_the_subject_then_the_rules_and_no_phrase_twice(self) -> None:
        holding = [self.rule("r-001", prompt="clean edges, flat colours", negative="smudges")]
        prompt, given = recipes.build_words("flat colours, thick outline", "a red potion, Thick Outline", holding, "prompt")
        self.assertEqual(prompt, "flat colours, thick outline, a red potion, clean edges")
        self.assertEqual(given, [{"id": "r-001", "scope": {"level": "project"}, "words": "clean edges"}])
        negative, given = recipes.build_words("photo", "", holding, "negative")
        self.assertEqual((negative, [entry["words"] for entry in given]), ("photo, smudges", ["smudges"]))

    def test_a_comma_inside_brackets_does_not_split_a_phrase(self) -> None:
        self.assertEqual(recipes._phrases("(red, round:1.2), a  bottle ,, [x, y], z"), ["(red, round:1.2)", "a bottle", "[x, y]", "z"])
        prompt, _ = recipes.build_words("(red, round:1.2)", "(RED, round:1.2), red, (red, round:1.3)", [], "prompt")
        self.assertEqual(prompt, "(red, round:1.2), red, (red, round:1.3)", "a phrase that differs only in case is the same, one with another weight is not")

    def test_a_rule_that_gives_nothing_new_is_not_named(self) -> None:
        holding = [self.rule("r-001", prompt="flat colours"), self.rule("r-002", prompt="glow")]
        prompt, given = recipes.build_words("flat colours", "x", holding, "prompt")
        self.assertEqual((prompt, [entry["id"] for entry in given]), ("flat colours, x, glow", ["r-002"]))

    def test_rules_that_do_not_act_on_the_prompt_add_nothing(self) -> None:
        holding = [{**self.rule("r-001"), "acts": {"as": "guidance"}}, {**self.rule("r-002"), "acts": {"as": "check", "command": "look"}}]
        self.assertEqual(recipes.build_words(None, "x", holding, "prompt"), ("x", []))

    def test_nothing_at_all_is_an_empty_text(self) -> None:
        self.assertEqual(recipes.build_words(None, "", [], "negative"), ("", []))

    def test_the_work_grows_with_the_number_of_phrases_and_not_with_its_square(self) -> None:
        calls = []
        real = recipes._same
        with mock.patch.object(recipes, "_same", lambda phrase: calls.append(1) or real(phrase)):
            prompt, _ = recipes.build_words(None, ", ".join(f"word {number}" for number in range(2000)) + ", WORD 5", [], "prompt")
        self.assertEqual(prompt.count(","), 1999)
        self.assertLess(len(calls), 20 * 2000)


class Jobs(Case):
    def test_there_is_a_job_for_each_subject_and_seed_with_a_stable_id(self) -> None:
        self.style()
        self.recipe()
        jobs = self.plan()
        self.assertEqual([each["item"] for each in jobs], ["red-potion-1", "red-potion-2", "blue-potion-1", "blue-potion-2"])
        self.assertEqual(self.plan(), jobs, "the same recipe makes the same plan")
        first = jobs[0]
        self.assertEqual((first["subject"], first["seed"], first["style"], first["family"]), ("red potion", 1, "flat", "potions"))
        self.assertEqual((first["prompt"], first["negative"]), ("flat colours, a red potion", "photo"))

    def test_the_id_of_an_item_keeps_the_seed_even_when_the_name_of_the_subject_is_long(self) -> None:
        self.style()
        name = "a tall glass bottle with a red healing potion and a cork stopper"
        self.recipe(subjects=[{"name": name, "prompt": "a bottle"}], seeds=[1, 2])
        items = [each["item"] for each in self.plan()]
        self.assertEqual(len(set(items)), 2)
        self.assertTrue(all(len(item) <= 60 for item in items), items)
        self.assertEqual([item.rsplit("-", 1)[1] for item in items], ["1", "2"])
        self.assertEqual([rounds.slug(item) for item in items], items, "an id is its own slug, so a round keeps it as it is")

    def test_two_long_subjects_that_start_alike_get_different_ids_and_a_short_one_keeps_its_id(self) -> None:
        self.style()
        start = "a tall glass bottle with a red healing potion and a cork "  # 57 letters as an id: only what comes after is told apart, and the seed takes some of it
        names = [start + "oak stopper", start + "ash stopper", "red potion"]
        self.recipe(subjects=[{"name": name, "prompt": "a bottle"} for name in names], seeds=[22, 333])
        items = [each["item"] for each in self.plan()]
        self.assertEqual(len(set(items)), 6, items)
        self.assertTrue(all(len(item) <= 60 and rounds.slug(item) == item for item in items), items)
        self.assertEqual(items[4:], ["red-potion-22", "red-potion-333"])
        self.assertEqual(items, [each["item"] for each in self.plan()], "the same names make the same ids")

    def test_a_workflow_that_is_too_big_is_refused_without_reading_it(self) -> None:
        path = self.workflow("text-to-image", {})
        with path.open("wb") as handle:
            handle.truncate(recipes.comfy.MAX_WORKFLOW + 1)
        with mock.patch.object(recipes, "_read", side_effect=AssertionError("the file was read")), self.refused("more than a workflow can be"):
            recipes.load_workflow(self.project, "text-to-image")

    def test_the_job_says_which_workflow_and_which_recipe_by_the_hash_of_their_files(self) -> None:
        self.style()
        path = self.recipe()
        first = self.plan()[0]
        self.assertEqual(first["recipe"], {"name": "potions", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        bundled_file = recipes.WORKFLOWS / "text-to-image.json"
        self.assertEqual(first["workflow"], {"name": "text-to-image", "sha256": hashlib.sha256(bundled_file.read_bytes()).hexdigest()})

    def test_a_workflow_of_the_project_wins_over_the_one_of_the_plugin(self) -> None:
        self.style()
        self.recipe()
        own = bundled("text-to-image")
        node(own, "sampler")["inputs"]["steps"] = 99
        path = self.workflow("text-to-image", own)
        self.assertEqual(self.plan()[0]["workflow"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual([(each["name"], each["source"]) for each in recipes.listing(self.project)["workflows"]], [("text-to-image", "project"), ("music", "plugin"), ("retouch", "plugin"), ("sound-effect", "plugin")])

    def test_seeds_may_be_a_range_and_a_subject_may_have_its_own(self) -> None:
        self.style()
        self.recipe(seeds={"from": 10, "count": 3}, subjects=[{"name": "red potion", "prompt": "a", "seeds": [7]}, {"name": "blue potion", "prompt": "b"}])
        self.assertEqual([each["item"] for each in self.plan()], ["red-potion-7", "blue-potion-10", "blue-potion-11", "blue-potion-12"])

    def test_the_narrowest_word_wins_for_the_parameters_and_the_style(self) -> None:
        self.style("flat", parameters={"steps": 10, "cfg": 5, "width": 512})
        self.style("sketch", prompt="pencil lines", negative="colour", parameters={"steps": 12})
        self.recipe(parameters={"steps": 20, "height": 768}, subjects=[{"name": "red potion", "prompt": "a", "parameters": {"steps": 30}}, {"name": "blue potion", "prompt": "b", "style": "sketch"}], seeds=[1])
        red, blue = self.plan()
        self.assertEqual(red["parameters"], {"steps": 30, "cfg": 5, "width": 512, "height": 768})
        self.assertEqual((red["style"], red["prompt"], red["negative"]), ("flat", "flat colours, a", "photo"))
        self.assertEqual(blue["parameters"], {"steps": 20, "height": 768}, "its own style brings its own parameters, and the recipe still outweighs it")
        self.assertEqual((blue["style"], blue["prompt"], blue["negative"]), ("sketch", "pencil lines, b", "colour"))

    def test_a_recipe_without_a_style_has_only_the_words_of_its_subjects(self) -> None:
        self.recipe(without=("style",), subjects=[{"name": "red potion", "prompt": "a red potion", "negative": "label"}], seeds=[3])
        job_ = self.plan()[0]
        self.assertEqual((job_["style"], job_["prompt"], job_["negative"]), (None, "a red potion", "label"))

    def test_the_rules_of_the_style_the_family_and_the_subject_add_their_words_and_are_named(self) -> None:
        self.style()
        self.recipe()
        self.rules(
            self.rule("r-001", prompt="clean edges"),
            self.rule("r-002", "style", "flat", prompt="no gradients", negative="glow"),
            self.rule("r-003", "style", "sketch", prompt="pencil"),
            self.rule("r-004", "family", "potions", negative="text"),
            self.rule("r-005", "family", "creatures", prompt="fur"),
            self.rule("r-006", "subject", "red potion", prompt="deep red"),
            self.rule("r-007", prompt="proposed words", state="proposed"),
        )
        red, _, blue, _ = self.plan()
        self.assertEqual(red["prompt"], "flat colours, a red potion, clean edges, no gradients, deep red")
        self.assertEqual(red["negative"], "photo, glow, text")
        self.assertEqual(blue["prompt"], "flat colours, a blue potion, clean edges, no gradients")
        self.assertEqual(
            [(each["id"], each.get("prompt"), each.get("negative")) for each in red["rules"]],
            [("r-001", "clean edges", None), ("r-002", "no gradients", "glow"), ("r-004", None, "text"), ("r-006", "deep red", None)],
        )
        self.assertEqual(red["rules"][1]["scope"], {"level": "style", "name": "flat"})

    def test_the_models_are_what_the_workflow_loads_and_the_recipe_adds(self) -> None:
        self.style()
        self.recipe(parameters={"checkpoint": "mine.safetensors"}, models=["lora.safetensors", "mine.safetensors"])
        self.assertEqual(self.plan()[0]["models"], ["mine.safetensors", "lora.safetensors"])

    def test_a_job_is_plain_data_and_its_origin_says_how_the_picture_was_made(self) -> None:
        self.style()
        self.recipe()
        first = self.plan()[0]
        json.dumps(first)
        origin = recipes.origin_of(first)
        for name in ("family", "subject", "seed", "style", "prompt", "negative", "rules", "parameters", "models", "workflow", "recipe"):
            self.assertEqual(origin[name], first[name])
        self.assertNotIn("from", origin, "a round says where the files came from, and its word is the one that stays")
        json.dumps(origin)

    def test_two_subjects_that_make_the_same_ids_are_refused(self) -> None:
        self.style()
        self.recipe(subjects=[{"name": "Red Potion", "prompt": "a"}, {"name": "red-potion", "prompt": "b"}])
        with self.refused("make the same ids", "red-potion"):
            self.plan()

    def test_a_subject_with_no_letters_has_no_id(self) -> None:
        self.style()
        self.recipe(subjects=[{"name": "???", "prompt": "a"}])
        with self.refused("no letters or digits"):
            self.plan()

    def test_an_empty_prompt_is_refused_before_anything_is_drawn(self) -> None:
        self.recipe(without=("style",), subjects=[{"name": "x", "prompt": ","}])
        with self.refused("prompt", "something in it"):
            self.plan()

    def test_a_parameter_of_a_style_that_no_node_takes_is_refused_by_name(self) -> None:
        self.style(parameters={"strength": 0.5})
        self.recipe()
        with self.refused('style flat', '"strength"', "no node of the recipe is linked"):
            self.plan()

    def test_a_parameter_of_a_style_goes_to_the_node_that_the_recipe_links(self) -> None:
        workflow = bundled("text-to-image")
        workflow["20"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "flat.safetensors", "strength_model": 1.0}, "_meta": {"title": "style lora"}}
        workflow["5"]["inputs"]["model"] = ["20", 0]
        self.workflow("with-lora", workflow)
        self.style(parameters={"strength": 0.7})
        self.recipe(workflow="with-lora", nodes={"strength": {"title": "style lora", "input": "strength_model"}})
        first = self.plan()[0]
        self.assertEqual(first["models"], ["sd_xl_base_1.0.safetensors", "flat.safetensors"])
        filled = recipes.fill(workflow, first)
        self.assertEqual(node(filled, "style lora")["inputs"]["strength_model"], 0.7)


class Selecting(Case):
    def setUp(self) -> None:
        super().setUp()
        self.style()
        self.recipe()

    def approve(self, subject: str, family: str = "potions") -> None:
        entry = {"id": f"{family}/{subject}", "family": family, "subject": subject, "type": "image", "round": "potions-01", "item": subject, "files": {"file": "keepcool/approved/x.png"}, "approved": "2026-01-31T09:30:00Z", "product": None}
        path = self.project / "keepcool" / "registry.json"
        found = formats.read(path, "registry")["approved"] if path.is_file() else []
        formats.write(path, "registry", {"approved": [*found, entry]})

    def test_the_subjects_asked_for_are_the_only_ones_drawn(self) -> None:
        self.assertEqual({each["subject"] for each in self.plan(subjects=["blue potion"])}, {"blue potion"})
        self.assertEqual({each["subject"] for each in self.plan(subjects=["Blue-Potion", "red potion"])}, {"blue potion", "red potion"}, "by name or by what its id says")

    def test_a_subject_that_is_not_in_the_recipe_is_refused_with_those_that_are(self) -> None:
        with self.refused('"dragon"', "red potion, blue potion"):
            self.plan(subjects=["dragon"])

    def test_a_subject_with_an_approved_picture_is_left_out_unless_all_are_asked_for(self) -> None:
        self.approve("Red Potion")
        self.assertEqual({each["subject"] for each in self.plan()}, {"blue potion"})
        self.assertEqual({each["subject"] for each in self.plan(only_missing=False)}, {"red potion", "blue potion"})

    def test_only_an_approved_picture_of_the_same_family_counts(self) -> None:
        self.approve("red potion", family="creatures")
        self.assertEqual({each["subject"] for each in self.plan()}, {"red potion", "blue potion"})

    def test_how_many_are_missing_is_counted_over_the_subjects_asked_for(self) -> None:
        self.approve("red potion")
        self.assertEqual(recipes.describe(self.project, "potions")["missing"], {"count": 1, "subjects": ["blue potion"]})
        self.assertEqual(recipes.describe(self.project, "potions", ["red potion"])["missing"], {"count": 0, "subjects": []})
        self.assertEqual(recipes.describe(self.project, "potions", only_missing=False)["missing"]["count"], 1)

    LONG = "the very long name of a potion that is red and round and shines in the dark of the cave "

    def two_long_names(self) -> "tuple[str, str]":
        first, second = self.LONG + "one", self.LONG + "two"
        self.assertEqual(rounds.slug(first), rounds.slug(second))  # they shorten to the same name
        self.recipe(subjects=[{"name": first, "prompt": "p"}, {"name": second, "prompt": "q"}])
        return first, second

    def test_of_two_subjects_that_shorten_to_the_same_name_the_approval_of_one_is_not_the_approval_of_the_other(self) -> None:
        first, second = self.two_long_names()
        self.approve(first)
        self.assertEqual({each["subject"] for each in self.plan()}, {second})
        self.assertEqual(recipes.describe(self.project, "potions")["missing"], {"count": 1, "subjects": [second]})
        self.approve(second)
        self.assertEqual(self.plan(), [])

    def test_of_two_subjects_that_shorten_to_the_same_name_an_approval_that_names_only_the_short_name_cannot_tell_and_the_pair_is_refused_in_words(self) -> None:
        first, second = self.two_long_names()
        self.approve(rounds.slug(first))
        with self.refused("approved picture", "which of them", "make the same ids"):
            self.plan()

    def test_an_approved_picture_of_a_long_name_that_is_not_in_the_recipe_is_not_one_of_the_names_that_shorten_to_the_same(self) -> None:
        first, second = self.LONG + "one", self.LONG + "two"
        self.approve(first)
        self.recipe(subjects=[{"name": second, "prompt": "q"}])
        self.assertEqual({each["subject"] for each in self.plan()}, {second})
        third = self.LONG + "six"
        self.recipe(subjects=[{"name": second, "prompt": "q"}, {"name": third, "prompt": "q"}])
        self.assertEqual({each["subject"] for each in self.plan()}, {second, third})
        self.assertEqual({each["subject"] for each in self.plan(only_missing=False)}, {second, third})

    def test_the_short_form_of_a_long_name_counts_for_the_only_subject_that_shortens_to_it(self) -> None:
        self.recipe(subjects=[{"name": self.LONG + "one", "prompt": "p"}])
        self.approve(rounds.slug(self.LONG))
        self.assertEqual(self.plan(), [])

    def test_a_name_that_is_written_otherwise_is_still_the_same_name(self) -> None:
        for name, kept in (("red potion", "Red Potion"), (self.LONG + "one", (self.LONG + "one").title()), (self.LONG + "one", (self.LONG + "one").replace(" ", "-"))):
            with self.subTest(name=name):
                (self.project / "keepcool" / "registry.json").unlink(missing_ok=True)
                self.recipe(subjects=[{"name": name, "prompt": "p"}])
                self.approve(kept)
                self.assertEqual(self.plan(), [])

    def test_a_registry_that_cannot_be_read_is_told_in_words(self) -> None:
        (self.project / "keepcool" / "registry.json").write_text("{", encoding="utf-8")
        with self.refused("registry.json", "not valid JSON"):
            self.plan()


class Earlier(Case):
    """What changed since the last round of the family: found in the origins of the pictures of the rounds there are."""

    def setUp(self) -> None:
        super().setUp()
        self.style()
        self.recipe(seeds=[1])

    def draw_round(self, family: str = "potions", names: "list[str] | None" = None, mark: bool = True) -> str:
        """A round with a picture for each of the subjects of the plan now, each with the origin of its job."""
        art = self.project / "art"
        art.mkdir(exist_ok=True)
        items = []
        for each in recipes.plan(self.project, "potions", only_missing=False):
            if names is not None and each["subject"] not in names:
                continue
            (art / f"{each['item']}.png").write_bytes(png())
            entry = {"subject": each["subject"], "file": f"{each['item']}.png"}
            if mark:
                entry["origin"] = recipes.origin_of(each)
            items.append(entry)
        formats.write(art / "sources.json", "sources", {"items": items})
        return rounds.create(self.project, kind="choose", source={"folder": "art"}, family=family).name

    def described(self, **options: object) -> dict:
        return recipes.describe(self.project, "potions", **options)

    def test_with_no_round_every_subject_is_new(self) -> None:
        found = self.described()
        self.assertEqual(found["changes"], {"since": None, "new": ["red potion", "blue potion"], "changed": {}, "same": [], "gone": []})
        self.assertEqual([each["changes"] for each in found["jobs"]], [["new subject"], ["new subject"]])

    def test_a_recipe_that_did_not_change_has_nothing_new(self) -> None:
        name = self.draw_round()
        found = self.described()
        self.assertEqual(found["changes"], {"since": name, "new": [], "changed": {}, "same": ["red potion", "blue potion"], "gone": []})
        self.assertEqual({each["since"] for each in found["jobs"]}, {name})
        self.assertEqual([each["changes"] for each in found["jobs"]], [[], []])

    def test_a_new_subject_is_told_apart_from_one_that_was_drawn(self) -> None:
        self.draw_round()
        self.recipe(seeds=[1], subjects=[{"name": "red potion", "prompt": "a red potion"}, {"name": "blue potion", "prompt": "a blue potion"}, {"name": "green potion", "prompt": "a green potion"}])
        self.assertEqual(self.described()["changes"]["new"], ["green potion"])

    def test_a_subject_that_is_no_longer_in_the_recipe_is_gone(self) -> None:
        self.draw_round()
        self.recipe(seeds=[1], subjects=[{"name": "red potion", "prompt": "a red potion"}])
        self.assertEqual(self.described()["changes"]["gone"], ["blue potion"])

    def test_each_kind_of_change_is_named(self) -> None:
        self.draw_round()
        self.style("flat", prompt="flat colours and fine lines", negative="photo")
        self.assertEqual(self.described()["changes"]["changed"], {"red potion": ["prompt"], "blue potion": ["prompt"]})
        self.style()
        self.recipe(seeds=[1], parameters={"steps": 12}, subjects=[{"name": "red potion", "prompt": "a red potion", "negative": "label"}, {"name": "blue potion", "prompt": "a blue potion", "style": "flat"}], models=["extra.safetensors"])
        changed = self.described()["changes"]["changed"]
        self.assertEqual(changed["red potion"], ["negative", "models", "parameters"])
        self.assertEqual(changed["blue potion"], ["models", "parameters"])

    def test_a_changed_workflow_is_told_by_its_hash_and_the_style_by_its_name(self) -> None:
        self.draw_round()
        own = bundled("text-to-image")
        node(own, "sampler")["inputs"]["cfg"] = 3.0
        self.workflow("text-to-image", own)
        self.assertEqual(self.described()["changes"]["changed"]["red potion"], ["workflow"])
        self.style("sketch", prompt="flat colours", negative="photo")
        self.recipe(seeds=[1], style="sketch")
        self.assertEqual(set(self.described()["changes"]["changed"]["red potion"]), {"style", "workflow"})

    def test_the_comparison_is_with_the_latest_round_that_has_the_subject(self) -> None:
        self.draw_round(names=["red potion", "blue potion"])
        self.style("flat", prompt="flat colours, fine lines", negative="photo")
        second = self.draw_round(names=["red potion"])
        found = self.described()
        self.assertEqual(found["changes"]["since"], second)
        self.assertEqual(found["changes"]["same"], ["red potion"])
        self.assertEqual(found["changes"]["changed"], {"blue potion": ["prompt"]})
        self.assertEqual({each["subject"]: each["since"] for each in found["jobs"]}, {"red potion": second, "blue potion": "potions-01"})

    def test_only_rounds_of_the_family_and_pictures_made_by_a_recipe_count(self) -> None:
        self.draw_round(family="creatures")
        self.assertEqual(self.described()["changes"]["new"], ["red potion", "blue potion"])
        self.draw_round(mark=False)
        self.assertEqual(self.described()["changes"]["new"], ["red potion", "blue potion"], "a picture that says nothing of how it was made is not compared with")

    def test_a_round_that_cannot_be_read_is_said_and_the_rest_goes_on(self) -> None:
        self.draw_round()
        broken = self.project / "keepcool" / "rounds" / "potions-99"
        broken.mkdir()
        (broken / "round.json").write_text("{", encoding="utf-8")
        found = self.described()
        self.assertEqual(found["changes"]["same"], ["red potion", "blue potion"])
        self.assertTrue(any("potions-99" in note and "not valid JSON" in note for note in found["notes"]), found["notes"])


class Describing(Case):
    def test_everything_wrong_is_said_in_one_go(self) -> None:
        self.recipe(style="missing", subjects=[{"name": "red potion", "prompt": "a"}, {"name": "blue potion", "prompt": "b", "style": "also-missing"}])
        workflow = bundled("text-to-image")
        workflow["4"]["_meta"]["title"] = "canvas"
        self.workflow("text-to-image", workflow)
        self.rules()
        (self.project / "keepcool" / "rules.json").write_text("{", encoding="utf-8")
        with self.refused('there is no style called "missing"', "also-missing", "rules.json", "not valid JSON"):
            self.plan()

    def test_a_problem_that_all_subjects_have_is_said_once_with_their_names(self) -> None:
        self.style()
        self.recipe(parameters={"width": 512})
        workflow = bundled("text-to-image")
        del workflow["4"]
        workflow["5"]["inputs"]["latent_image"] = ["99", 0]
        self.workflow("text-to-image", workflow)
        try:
            self.plan()
        except RecipeError as error:
            self.assertEqual(str(error).count('no node is titled "latent"'), 1)
            self.assertIn("subjects: red potion, blue potion", str(error))
        else:
            self.fail("a RecipeError was expected")

    def test_a_recipe_cannot_send_a_batch_size_to_a_node_because_one_job_is_one_picture(self) -> None:
        self.style()
        self.recipe(nodes={"batch_size": {"title": "latent", "input": "batch_size"}})
        with self.refused("batch_size", "one picture"):
            self.plan()

    def test_a_workflow_that_makes_more_pictures_in_another_place_is_warned_about_in_the_notes(self) -> None:
        self.style()
        self.recipe()
        quiet = recipes.describe(self.project, "potions")
        self.assertEqual(quiet["notes"], [])
        workflow = bundled("text-to-image")
        workflow["90"] = {"class_type": "RepeatLatentBatch", "inputs": {"samples": ["4", 0], "amount": 64}, "_meta": {"title": "more"}}
        workflow["91"] = {"class_type": "SomeLatent", "inputs": {"batch_size": 8}}
        workflow["92"] = {"class_type": "RepeatLatentBatch", "inputs": {"samples": ["4", 0], "amount": 1}}
        self.workflow("text-to-image", workflow)
        found = recipes.describe(self.project, "potions")
        self.assertEqual(len(found["notes"]), 2, found["notes"])
        self.assertTrue(any("node 90" in note and '"amount"' in note and "64" in note for note in found["notes"]), found["notes"])
        self.assertTrue(any("node 91" in note and '"batch_size"' in note for note in found["notes"]), found["notes"])
        self.assertEqual(len(found["jobs"]), 4, "a warning does not stop the plan")

    def test_a_subject_not_asked_for_does_not_stop_the_others_but_is_noted(self) -> None:
        self.style()
        self.recipe(subjects=[{"name": "red potion", "prompt": "a"}, {"name": "blue potion", "prompt": "b", "parameters": {"image": "x.png"}}])  # a picture that text-to-image has no place for
        found = recipes.describe(self.project, "potions", ["red potion"])
        self.assertEqual({each["subject"] for each in found["jobs"]}, {"red potion"})
        self.assertTrue(any("blue potion" in note and 'no node is titled "image"' in note for note in found["notes"]), found["notes"])
        with self.refused("blue potion", 'no node is titled "image"'):
            self.plan()


class Filling(Case):
    def fill(self, workflow: "dict | None" = None, **changes: object) -> dict:
        return recipes.fill(workflow if workflow is not None else bundled("text-to-image"), job(**changes))

    def test_the_workflow_given_is_not_changed(self) -> None:
        workflow = bundled("text-to-image")
        before = copy.deepcopy(workflow)
        filled = self.fill(workflow, parameters={"steps": 5}, seed=9)
        self.assertEqual(workflow, before)
        self.assertIsNot(filled["5"]["inputs"], workflow["5"]["inputs"])
        self.assertEqual(filled["5"]["inputs"]["seed"], 9)

    def test_a_missing_title_is_told_with_the_titles_there_are(self) -> None:
        workflow = bundled("text-to-image")
        workflow["4"]["_meta"]["title"] = "canvas"
        with self.refused('no node is titled "latent"', '"canvas"', '"prompt"', '"sampler"'):
            self.fill(workflow, parameters={"width": 512})

    def test_a_workflow_that_has_no_latent_needs_none_if_the_recipe_gives_no_size(self) -> None:
        workflow = bundled("text-to-image")
        workflow["4"]["_meta"]["title"] = "canvas"
        self.assertEqual(self.fill(workflow)["4"]["inputs"]["width"], 1024)

    def test_a_title_used_twice_is_told_with_the_nodes_that_have_it(self) -> None:
        workflow = bundled("text-to-image")
        workflow["3"]["_meta"]["title"] = "prompt"
        with self.refused('2 nodes are titled "prompt"', "2, 3", "and it must be one"):
            self.fill(workflow)

    def test_a_title_the_job_does_not_use_may_be_used_twice_and_one_it_uses_may_not(self) -> None:
        workflow = bundled("text-to-image")
        workflow["60"] = copy.deepcopy(workflow["6"])
        self.assertEqual(node(self.fill(workflow), "sampler")["inputs"]["seed"], 1)
        workflow["61"] = copy.deepcopy(workflow["4"])
        with self.refused('2 nodes are titled "latent"'):
            self.fill(workflow)

    def test_an_input_that_is_wired_is_never_written_over(self) -> None:
        workflow = bundled("text-to-image")
        workflow["30"] = {"class_type": "PrimitiveString", "inputs": {"value": "from somewhere"}, "_meta": {"title": "text source"}}
        workflow["2"]["inputs"]["text"] = ["30", 0]
        before = copy.deepcopy(workflow)
        with self.refused('input "text"', "wired to node 30", "never written over"):
            self.fill(workflow)
        self.assertEqual(workflow, before)

    def test_a_wired_size_or_seed_is_refused_as_well(self) -> None:
        for title, name, parameters in (("latent", "width", {"width": 512}), ("sampler", "seed", {})):
            workflow = bundled("text-to-image")
            node(workflow, title)["inputs"][name] = ["30", 0]
            with self.subTest(name=name), self.refused(f'input "{name}"', "wired"):
                self.fill(workflow, parameters=parameters)

    def test_everything_wrong_is_listed_in_one_go(self) -> None:
        workflow = bundled("text-to-image")
        workflow["4"]["_meta"]["title"] = "canvas"
        node(workflow, "sampler")["inputs"]["steps"] = ["30", 0]
        with self.refused('workflow "text-to-image"', 'no node is titled "latent"', 'input "steps"', "wired"):
            self.fill(workflow, parameters={"width": 512, "steps": 5})

    def test_a_node_without_the_input_is_told_with_the_inputs_it_has(self) -> None:
        workflow = bundled("text-to-image")
        del node(workflow, "sampler")["inputs"]["denoise"]
        with self.refused('KSampler', 'no input "denoise"', "its inputs are: model, seed"):
            self.fill(workflow, parameters={"denoise": 0.5})

    def test_the_advanced_sampler_takes_a_noise_seed_and_has_no_denoise(self) -> None:
        workflow = bundled("text-to-image")
        sampler = node(workflow, "sampler")
        sampler["class_type"] = "KSamplerAdvanced"
        inputs = sampler["inputs"]
        del inputs["seed"], inputs["denoise"]
        inputs.update(add_noise="enable", noise_seed=0, start_at_step=0, end_at_step=10000, return_with_leftover_noise="disable")
        filled = self.fill(workflow, seed=77, parameters={"steps": 12, "cfg": 5, "sampler": "euler", "scheduler": "normal"})
        self.assertEqual((node(filled, "sampler")["inputs"]["noise_seed"], node(filled, "sampler")["inputs"]["steps"]), (77, 12))
        with self.refused("KSamplerAdvanced", 'no input "denoise"'):
            self.fill(workflow, parameters={"denoise": 1})

    def test_a_sampler_made_of_several_nodes_is_reached_through_the_nodes_of_the_recipe(self) -> None:
        workflow = bundled("text-to-image")
        sampler = node(workflow, "sampler")
        sampler["class_type"] = "SamplerCustom"
        sampler["inputs"] = {"model": ["1", 0], "add_noise": True, "noise_seed": 0, "cfg": 7.0, "positive": ["2", 0], "negative": ["3", 0], "sampler": ["8", 0], "sigmas": ["9", 0], "latent_image": ["4", 0]}
        workflow["8"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}, "_meta": {"title": "pick sampler"}}
        workflow["9"] = {"class_type": "BasicScheduler", "inputs": {"model": ["1", 0], "scheduler": "simple", "steps": 20, "denoise": 1.0}, "_meta": {"title": "sigmas"}}
        parameters = {"cfg": 4.5, "steps": 12, "sampler": "dpmpp_2m", "scheduler": "karras", "denoise": 0.8}
        with self.refused("SamplerCustom", 'no input "steps"', 'no input "sampler_name"', 'no input "scheduler"', 'no input "denoise"'):
            self.fill(workflow, parameters=parameters)
        nodes = {
            "steps": {"title": "sigmas", "input": "steps"},
            "scheduler": {"title": "sigmas", "input": "scheduler"},
            "denoise": {"title": "sigmas", "input": "denoise"},
            "sampler": {"title": "pick sampler", "input": "sampler_name"},
        }
        filled = self.fill(workflow, parameters=parameters, nodes=nodes, seed=5)
        self.assertEqual(node(filled, "sigmas")["inputs"], {"model": ["1", 0], "scheduler": "karras", "steps": 12, "denoise": 0.8})
        self.assertEqual(node(filled, "pick sampler")["inputs"]["sampler_name"], "dpmpp_2m")
        self.assertEqual({key: node(filled, "sampler")["inputs"][key] for key in ("noise_seed", "cfg")}, {"noise_seed": 5, "cfg": 4.5})

    def test_a_noise_node_of_its_own_takes_the_seed_and_the_sampler_role_is_then_not_needed(self) -> None:
        workflow = bundled("text-to-image")
        workflow["5"]["_meta"]["title"] = "guided sampler"
        workflow["10"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": 0}, "_meta": {"title": "noise"}}
        filled = self.fill(workflow, seed=31, nodes={"seed": {"title": "noise", "input": "noise_seed"}})
        self.assertEqual(node(filled, "noise")["inputs"]["noise_seed"], 31)
        self.assertEqual(node(filled, "guided sampler")["inputs"]["seed"], 0, "the node that was not asked is left alone")
        with self.refused('no node is titled "sampler"', "seed"):
            self.fill(workflow)

    def test_a_node_the_recipe_links_must_be_there_once_and_have_the_input(self) -> None:
        nodes = {"strength": {"title": "lora", "input": "strength_model"}}
        with self.refused('no node is titled "lora"', "linked"):
            self.fill(parameters={"strength": 0.5}, nodes=nodes)

    def test_a_linked_value_must_be_of_the_kind_the_input_holds(self) -> None:
        workflow = bundled("text-to-image")
        workflow["30"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "a.safetensors", "strength_model": 1.0}, "_meta": {"title": "lora"}}
        with self.refused('input "lora_name"', "holds a text", "is a number"):
            self.fill(workflow, parameters={"lora": 3}, nodes={"lora": {"title": "lora", "input": "lora_name"}})
        filled = self.fill(workflow, parameters={"lora": "b.safetensors"}, nodes={"lora": {"title": "lora", "input": "lora_name"}})
        self.assertEqual(node(filled, "lora")["inputs"]["lora_name"], "b.safetensors")

    def test_a_parameter_that_nobody_takes_is_refused(self) -> None:
        with self.refused('"mystery"', "no node of the recipe is linked"):
            self.fill(parameters={"mystery": 1})

    def test_the_checkpoint_goes_to_the_one_node_that_has_a_ckpt_name(self) -> None:
        workflow = bundled("text-to-image")
        workflow["40"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "other.safetensors"}, "_meta": {"title": "refiner"}}
        with self.refused("2 nodes with an input ckpt_name", '"refiner"', '"checkpoint" under "nodes"'):
            self.fill(workflow, parameters={"checkpoint": "x.safetensors"})
        filled = self.fill(workflow, parameters={"checkpoint": "x.safetensors"}, nodes={"checkpoint": {"title": "refiner", "input": "ckpt_name"}})
        self.assertEqual((node(filled, "refiner")["inputs"]["ckpt_name"], node(filled, "checkpoint")["inputs"]["ckpt_name"]), ("x.safetensors", "sd_xl_base_1.0.safetensors"))
        del workflow["1"], workflow["40"]
        with self.refused("no node with an input ckpt_name"):
            self.fill(workflow, parameters={"checkpoint": "x.safetensors"})

    def test_a_prompt_in_the_two_texts_of_the_sdxl_encoder(self) -> None:
        workflow = bundled("text-to-image")
        encoder = node(workflow, "prompt")
        encoder["class_type"] = "CLIPTextEncodeSDXL"
        del encoder["inputs"]["text"]
        encoder["inputs"].update(text_g="", text_l="")
        filled = self.fill(workflow)
        self.assertEqual((encoder["inputs"], node(filled, "prompt")["inputs"]["text_g"], node(filled, "prompt")["inputs"]["text_l"]), (encoder["inputs"], "a red potion", "a red potion"))
        del encoder["inputs"]["text_l"]
        with self.refused('"text" or both "text_g" and "text_l"'):
            self.fill(workflow)

    def test_the_save_node_must_have_a_prefix(self) -> None:
        workflow = bundled("text-to-image")
        save = node(workflow, "save")
        save["class_type"] = "PreviewImage"
        del save["inputs"]["filename_prefix"]
        with self.refused("PreviewImage", 'no input "filename_prefix"'):
            self.fill(workflow)

    def test_one_picture_to_a_job_whatever_the_workflow_asked(self) -> None:
        workflow = bundled("text-to-image")
        node(workflow, "latent")["inputs"]["batch_size"] = 4
        self.assertEqual(node(self.fill(workflow), "latent")["inputs"]["batch_size"], 1)

    def test_values_that_are_not_sound_are_refused(self) -> None:
        for change, words in (
            ({"seed": -1}, '"seed"'),
            ({"seed": 2**64}, '"seed"'),
            ({"seed": True}, '"seed"'),
            ({"seed": 1.0}, '"seed"'),
            ({"prompt": "  "}, '"prompt"'),
            ({"negative": None}, '"negative"'),
            ({"item": ""}, '"item"'),
            ({"parameters": {"width": 1020}}, "multiple of 8"),
            ({"parameters": {"height": 32}}, '"height"'),
            ({"parameters": {"width": 8200}}, '"width"'),
            ({"parameters": {"width": 512.0}}, '"width"'),
            ({"parameters": {"steps": 0}}, '"steps"'),
            ({"parameters": {"steps": True}}, '"steps"'),
            ({"parameters": {"cfg": 101}}, '"cfg"'),
            ({"parameters": {"cfg": float("nan")}}, '"cfg"'),
            ({"parameters": {"denoise": 1.2}}, '"denoise"'),
            ({"parameters": {"sampler": ""}}, '"sampler"'),
            ({"parameters": {"scheduler": 4}}, '"scheduler"'),
        ):
            with self.subTest(change=change), self.refused(words):
                self.fill(**change)

    def test_a_job_that_lacks_a_part_is_refused(self) -> None:
        broken = job()
        del broken["seed"]
        with self.refused('no "seed"'):
            recipes.fill(bundled("text-to-image"), broken)
        with self.refused("a job is an object"):
            recipes.fill(bundled("text-to-image"), [])  # type: ignore[arg-type]

    def test_a_workflow_that_is_not_in_the_api_format_is_refused(self) -> None:
        for bad in ({}, [], {"1": {"class_type": "KSampler"}}, {"1": {"inputs": {}}}, {"nodes": [{"id": 1}], "links": []}):
            with self.subTest(bad=bad), self.refused("API format"):
                recipes.fill(bad, job())  # type: ignore[arg-type]

    def test_the_result_is_a_workflow_that_the_client_would_send(self) -> None:
        from keepcool.comfy import Comfy

        Comfy._check_workflow(self.fill(parameters={"width": 640, "height": 960, "steps": 3}))


class Loaders(Case):
    def test_the_models_are_those_of_the_loaders_then_those_of_the_recipe_each_once(self) -> None:
        workflow = {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.safetensors"}, "_meta": {"title": "x"}},
            "2": {"class_type": "LoraLoader", "inputs": {"model": ["1", 0], "clip": ["1", 1], "lora_name": "b.safetensors", "strength_model": 1}, "_meta": {"title": "y"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": "c.safetensors"}, "_meta": {"title": "z"}},
            "4": {"class_type": "UNETLoader", "inputs": {"unet_name": "d.safetensors", "weight_dtype": "default"}, "_meta": {"title": "w"}},
            "5": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": "e.safetensors", "clip_name2": "a.safetensors", "type": "sdxl"}, "_meta": {"title": "v"}},
            "6": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "f.pth"}, "_meta": {"title": "u"}},
            "7": {"class_type": "SomethingElse", "inputs": {"model_name": "not a loader"}, "_meta": {"title": "t"}},
            "8": {"class_type": "LoraLoader", "inputs": {"lora_name": ["9", 0]}, "_meta": {"title": "s"}},
        }
        self.assertEqual(recipes.models_needed(workflow, {"models": ["g.safetensors", "a.safetensors"]}), ["a.safetensors", "b.safetensors", "c.safetensors", "d.safetensors", "e.safetensors", "f.pth", "g.safetensors"])
        self.assertEqual(recipes.models_needed(workflow), ["a.safetensors", "b.safetensors", "c.safetensors", "d.safetensors", "e.safetensors", "f.pth"])

    def test_the_starter_workflows_name_the_checkpoint_of_sdxl_base(self) -> None:
        for name in ("text-to-image", "retouch"):
            self.assertEqual(recipes.models_needed(bundled(name), None), ["sd_xl_base_1.0.safetensors"])


class BadFiles(Case):
    def test_a_name_that_leaves_the_folder_is_not_a_name(self) -> None:
        for name in ("../x", "a/b", "a\\b", "", " x", ".hidden", "x" * 101):
            with self.subTest(name=name), self.refused("not the name of"):
                recipes.load_recipe(self.project, name)
        with self.refused("not the name of a workflow"):
            recipes.workflow_path(self.project, "../../etc/passwd")

    def test_a_recipe_that_is_not_there_names_those_that_are(self) -> None:
        self.recipe("one")
        self.recipe("two")
        with self.refused('no recipe called "three"', "one, two"):
            recipes.load_recipe(self.project, "three")

    def test_a_workflow_that_is_not_there_names_those_that_are(self) -> None:
        self.workflow("mine", bundled("text-to-image"))
        with self.refused('no workflow called "nope"', "mine, music, retouch, sound-effect, text-to-image"):
            recipes.load_workflow(self.project, "nope")

    def test_a_workflow_file_that_cannot_be_used_is_told_in_words(self) -> None:
        folder = self.project / "keepcool" / "workflows"
        folder.mkdir()
        for text, words in (
            (b"{", "not valid JSON"),
            (b'{"1": NaN}', "not valid JSON"),
            (b"\xff\xfe\x00", "not UTF-8"),
            (b"[1]", "a workflow is an object"),
            (b'{"1": {"class_type": "A", "inputs": {}, "_meta": {"title": 3}}}', '"_meta"'),
            (b"[" * 100000 + b"]" * 100000, "nested too deeply"),
        ):
            (folder / "bad.json").write_bytes(text)
            with self.subTest(text=text[:20]), self.refused("bad.json", words):
                recipes.load_workflow(self.project, "bad")

    def test_a_recipe_or_a_style_with_something_wrong_is_told_with_its_file(self) -> None:
        path = self.recipe()
        document = json.loads(path.read_text(encoding="utf-8"))
        document["seeds"] = []
        path.write_text(json.dumps(document), encoding="utf-8")
        with self.refused("potions.json", "at least one seed"):
            recipes.load_recipe(self.project, "potions")
        self.put("styles", "bad", {"format": "keepcool/rules", "version": 1})
        with self.refused("bad.json", "keepcool/rules", "keepcool/style"):
            recipes.load_style(self.project, "bad")

    def test_a_project_folder_that_is_not_there_is_refused(self) -> None:
        with self.refused("no such folder"):
            recipes.plan(self.project / "missing", "potions")
        with self.refused("NUL"):
            recipes.plan("a\0b", "potions")


class Listing(Case):
    def test_what_there_is_with_what_is_wrong_with_a_file(self) -> None:
        self.style()
        self.recipe()
        self.put("recipes", "broken", {"nothing": True})
        self.put("styles", "worse", {"format": "keepcool/style", "version": 1})
        (self.project / "keepcool" / "styles" / "notes.txt").write_text("x", encoding="utf-8")
        found = recipes.listing(self.project)
        self.assertEqual(found["recipes"][1], {"name": "potions", "family": "potions", "style": "flat", "workflow": "text-to-image", "subjects": 2})
        self.assertEqual(found["recipes"][0]["name"], "broken")
        self.assertIn('no "format" field', found["recipes"][0]["problem"])
        self.assertEqual([each["name"] for each in found["styles"]], ["flat", "worse"])
        self.assertIn('"prompt" is missing', found["styles"][1]["problem"])

    def test_a_project_with_nothing_lists_only_the_workflows_of_the_plugin(self) -> None:
        found = recipes.listing(self.project)
        self.assertEqual((found["recipes"], found["styles"]), ([], []))


class Checking(Case):
    def setUp(self) -> None:
        super().setUp()
        self.style()
        self.recipe()

    def test_a_sound_recipe_has_no_problems(self) -> None:
        self.assertEqual(recipes.check(self.project, "potions"), {"recipe": "potions", "ok": True, "problems": [], "warnings": [], "subjects": 2})

    def test_a_recipe_that_cannot_be_read_is_a_problem_not_a_crash(self) -> None:
        found = recipes.check(self.project, "nowhere")
        self.assertFalse(found["ok"])
        self.assertIn('no recipe called "nowhere"', found["problems"][0])

    def test_all_the_problems_are_found_without_a_server(self) -> None:
        self.recipe(style="gone", workflow="vanished")
        found = recipes.check(self.project, "potions")
        self.assertEqual(len(found["problems"]), 2, found["problems"])
        self.assertIn('no style called "gone"', found["problems"][1] + found["problems"][0])
        self.assertIn('no workflow called "vanished"', found["problems"][0] + found["problems"][1])

    def test_a_workflow_that_cannot_be_filled_is_a_problem_with_the_subjects(self) -> None:
        self.recipe(parameters={"width": 512})
        workflow = bundled("text-to-image")
        workflow["4"]["_meta"]["title"] = "canvas"
        self.workflow("text-to-image", workflow)
        found = recipes.check(self.project, "potions")
        self.assertFalse(found["ok"])
        self.assertEqual(len(found["problems"]), 1)
        self.assertIn("(subjects: red potion, blue potion)", found["problems"][0])

    def test_a_model_that_the_list_of_the_project_does_not_name_is_a_warning(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": [{"file": "other.safetensors"}, "plain.safetensors"]})
        found = recipes.check(self.project, "potions")
        self.assertTrue(found["ok"])
        self.assertEqual(len(found["warnings"]), 1)
        self.assertIn("sd_xl_base_1.0.safetensors", found["warnings"][0])
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": [{"file": "sd_xl_base_1.0.safetensors"}]})
        self.assertEqual(recipes.check(self.project, "potions")["warnings"], [])

    def test_a_project_with_no_list_of_models_says_nothing_of_them(self) -> None:
        self.assertEqual(recipes.check(self.project, "potions")["warnings"], [])
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {})
        self.assertEqual(recipes.check(self.project, "potions")["warnings"], [])

    def test_a_configuration_that_cannot_be_read_is_a_problem(self) -> None:
        (self.project / "keepcool" / "keepcool.json").write_text("{", encoding="utf-8")
        found = recipes.check(self.project, "potions")
        self.assertFalse(found["ok"])
        self.assertIn("keepcool.json", found["problems"][0])


class AskingTheServer(Case):
    def setUp(self) -> None:
        super().setUp()
        self.style()
        self.recipe(parameters={"checkpoint": "alpha.safetensors", "sampler": "dpmpp_2m", "scheduler": "karras"})
        sampler = {
            **fake_comfy.NODES["KSampler"],
            "required": {**fake_comfy.NODES["KSampler"]["required"], "sampler_name": ("COMBO", {"choices": ["euler", "dpmpp_2m"]}), "scheduler": ("COMBO", {"choices": ["normal", "karras"]})},
        }
        patch = mock.patch.dict(fake_comfy.NODES, {"KSampler": sampler})
        patch.start()
        self.addCleanup(patch.stop)
        self.fake = FakeComfy()
        self.addCleanup(self.fake.stop)

    def test_a_server_that_has_everything_adds_no_problem(self) -> None:
        self.assertEqual(recipes.check(self.project, "potions", self.fake.address)["problems"], [])

    def test_a_model_the_server_lacks_is_a_problem_that_names_what_it_has(self) -> None:
        self.recipe(parameters={"checkpoint": "missing.safetensors", "sampler": "dpmpp_2m", "scheduler": "karras"})
        found = recipes.check(self.project, "potions", self.fake.address)
        self.assertFalse(found["ok"])
        self.assertEqual(len(found["problems"]), 1, found["problems"])
        for word in ("missing.safetensors", "ckpt_name", "CheckpointLoaderSimple", "alpha.safetensors, beta.safetensors"):
            self.assertIn(word, found["problems"][0])

    def test_a_sampler_or_a_scheduler_the_server_lacks_is_a_problem(self) -> None:
        self.recipe(parameters={"checkpoint": "alpha.safetensors", "sampler": "ddim", "scheduler": "exponential"})
        problems = recipes.check(self.project, "potions", self.fake.address)["problems"]
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("'ddim'" in problem or '"ddim"' in problem for problem in problems))
        self.assertTrue(any("exponential" in problem for problem in problems))

    def test_a_node_class_the_server_does_not_have_is_a_problem_said_once(self) -> None:
        workflow = bundled("text-to-image")
        workflow["30"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "x.safetensors", "strength_model": 1.0}, "_meta": {"title": "lora"}}
        self.workflow("with-lora", workflow)
        self.recipe(workflow="with-lora", parameters={"checkpoint": "alpha.safetensors", "sampler": "dpmpp_2m", "scheduler": "karras"})
        problems = recipes.check(self.project, "potions", self.fake.address)["problems"]
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("LoraLoaderModelOnly", problems[0])

    def test_a_server_that_does_not_answer_is_a_problem_and_not_a_crash(self) -> None:
        address = self.fake.address
        self.fake.stop()
        found = recipes.check(self.project, "potions", address)
        self.assertFalse(found["ok"])
        self.assertEqual(len(found["problems"]), 1, found["problems"])

    def test_an_address_that_is_not_this_machine_is_a_problem(self) -> None:
        found = recipes.check(self.project, "potions", "http://203.0.113.9:8188")
        self.assertFalse(found["ok"])
        self.assertIn("203.0.113.9", found["problems"][0])
        self.assertEqual(self.fake.requests, [])

    def test_with_nothing_to_ask_about_the_server_is_not_asked(self) -> None:
        self.recipe(workflow="vanished")
        found = recipes.check(self.project, "potions", self.fake.address)
        self.assertEqual(len(found["problems"]), 1)
        self.assertIn("the server was not asked", found["warnings"][0])
        self.assertEqual(self.fake.requests, [])


class CommandLine(Case):
    def run_main(self, *arguments: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = recipes.main([arguments[0], "--project", str(self.project), *arguments[1:]])
        return code, out.getvalue(), err.getvalue()

    def setUp(self) -> None:
        super().setUp()
        self.style()
        self.recipe()

    def test_list_says_what_there_is(self) -> None:
        code, out, _ = self.run_main("list")
        self.assertEqual(code, 0)
        self.assertEqual([each["name"] for each in json.loads(out)["recipes"]], ["potions"])

    def test_plan_says_the_jobs_the_changes_and_what_is_missing(self) -> None:
        code, out, _ = self.run_main("plan", "potions", "--subject", "red potion")
        found = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual([each["item"] for each in found["jobs"]], ["red-potion-1", "red-potion-2"])
        self.assertEqual(found["missing"], {"count": 1, "subjects": ["red potion"]})
        self.assertEqual(found["changes"]["new"], ["red potion", "blue potion"])

    def test_plan_all_includes_the_subjects_that_are_approved(self) -> None:
        formats.write(
            self.project / "keepcool" / "registry.json",
            "registry",
            {"approved": [{"id": "potions/red", "family": "potions", "subject": "red potion", "type": "image", "round": "potions-01", "item": "red", "files": {"file": "keepcool/approved/x.png"}, "approved": "2026-01-31T09:30:00Z", "product": None}]},
        )
        self.assertEqual(len(json.loads(self.run_main("plan", "potions")[1])["jobs"]), 2)
        self.assertEqual(len(json.loads(self.run_main("plan", "potions", "--all")[1])["jobs"]), 4)

    def test_a_plan_that_cannot_be_made_is_one_line_on_stderr_and_exit_1(self) -> None:
        self.recipe(workflow="vanished")
        code, out, err = self.run_main("plan", "potions")
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("keepcool: "))
        self.assertEqual(err.count("\n"), 1)
        self.assertIn("vanished", err)

    def test_check_prints_what_it_found_and_the_exit_code_says_whether_it_is_fine(self) -> None:
        code, out, _ = self.run_main("check", "potions")
        self.assertEqual((code, json.loads(out)["ok"]), (0, True))
        self.recipe(workflow="vanished")
        code, out, _ = self.run_main("check", "potions")
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_the_door_knows_the_command(self) -> None:
        done = subprocess.run([sys.executable, str(DOOR), "recipe", "list", "--project", str(self.project)], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([each["name"] for each in json.loads(done.stdout)["workflows"]], ["music", "retouch", "sound-effect", "text-to-image"])


class ItemIds(unittest.TestCase):
    SHARED = "a very long name of a subject that goes on and on and on, far past the sixty characters of an id, "

    def document(self, *names: str, seeds: "list[int] | None" = None) -> dict:
        return {"seeds": seeds or [7], "subjects": [{"name": name, "prompt": "p"} for name in names]}

    def ids(self, document: dict) -> "list[str]":
        whole = recipes._whole_names(document)
        return [recipes._item_id(subject["name"], seed, subject["name"] in whole) for subject in document["subjects"] for seed in recipes._seeds(document["seeds"])]

    def test_two_long_names_that_differ_only_after_the_cut_get_different_ids_and_the_first_keeps_the_id_it_always_had(self) -> None:
        document = self.document(self.SHARED + "with a red hat", self.SHARED + "with a blue hat")
        first, second = self.ids(document)
        self.assertEqual(recipes._subject_ids(document), [])
        self.assertNotEqual(first, second)
        for one in (first, second):
            self.assertLessEqual(len(one), 60)
            self.assertTrue(one.endswith("-7"))
        self.assertEqual(first, recipes._item_id(self.SHARED + "with a red hat", 7))
        self.assertEqual(second.split("-")[-2], hashlib.sha256((self.SHARED + "with a blue hat").encode("utf-8")).hexdigest()[:6])

    def test_the_ids_of_a_long_name_are_the_same_as_those_of_the_versions_before(self) -> None:
        name = "the very long name of a potion that is red and round and shines in the dark of the cave one"
        slug = rounds.slug(name)
        mark = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:6]
        self.assertEqual(recipes._item_id(name, 1), slug[: 60 - 2 - len(mark) - 1].strip("-") + "-" + mark + "-1")
        self.assertEqual(recipes._item_id("Red Potion", 3), "red-potion-3")

    def test_two_short_names_with_the_same_slug_or_the_same_name_twice_are_still_a_problem(self) -> None:
        for names in (("Red Potion", "red potion"), ("Red Potion", "Red Potion"), (self.SHARED + "a", self.SHARED + "b", self.SHARED + "b")):
            with self.subTest(names=names):
                self.assertEqual(len(recipes._subject_ids(self.document(*names))), 1)

    def test_two_long_names_that_are_cut_for_some_seeds_only_are_a_problem(self) -> None:
        # the slug is 58 long: the id fits with a one digit seed and is cut with a two digit one, so the whole name cannot tell the two apart for both
        self.assertEqual(len(recipes._subject_ids(self.document("A" * 58, "a" * 58, seeds=[1, 10]))), 1)

    def test_a_short_name_is_its_slug_and_the_seed(self) -> None:
        self.assertEqual(recipes._item_id("Red Potion", 3), "red-potion-3")


if __name__ == "__main__":
    unittest.main()
