"""Before and after: a change of the model, the workflow or the server is noticed, and a few approved pictures are drawn again beside the old ones."""

import hashlib
import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from keepcool import beforeafter, formats, generate, models, recipes, rounds
from keepcool.generate import GenerateError

from .pictures_for_tests import BLUE, RED, png
from .test_generate import WORKFLOW
from .test_generate import Case as GenerateCase


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class Folder(unittest.TestCase):
    """The fingerprints of the model files of a machine, which the origin of every picture says."""

    def setUp(self) -> None:
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.project, self.home, self.models = base / "game", base / "home", base / "models"
        (self.project / "keepcool").mkdir(parents=True)
        self.home.mkdir()
        for name, content in (("checkpoints/alpha.safetensors", b"alpha"), ("loras/style.safetensors", b"style")):
            (self.models / name).parent.mkdir(parents=True, exist_ok=True)
            (self.models / name).write_bytes(content)

    def fingerprints(self, *names: str) -> dict:
        return models.fingerprints(self.project, list(names), home=self.home, models_folder=self.models)

    def test_a_checkpoint_and_a_lora_that_keepcool_json_does_not_list_both_have_theirs(self) -> None:
        self.assertEqual(self.fingerprints("alpha.safetensors", "style.safetensors"), {"alpha.safetensors": sha(b"alpha"), "style.safetensors": sha(b"style")})

    def test_a_file_that_is_not_there_and_a_name_that_leaves_the_folder_have_none(self) -> None:
        (self.models.parent / "secret.safetensors").write_bytes(b"outside")
        self.assertEqual(self.fingerprints("gone.safetensors", "../secret.safetensors", "checkpoints/../../secret.safetensors"), {"gone.safetensors": None, "../secret.safetensors": None, "checkpoints/../../secret.safetensors": None})

    def test_a_file_is_not_read_again_while_it_is_as_the_machine_remembers_it(self) -> None:
        self.fingerprints("alpha.safetensors")
        with mock.patch.object(models, "_fingerprint", side_effect=AssertionError("read again")):
            self.assertEqual(self.fingerprints("alpha.safetensors"), {"alpha.safetensors": sha(b"alpha")})

    def test_a_file_that_changed_is_read_again(self) -> None:
        self.fingerprints("alpha.safetensors")
        (self.models / "checkpoints" / "alpha.safetensors").write_bytes(b"another one")
        self.assertEqual(self.fingerprints("alpha.safetensors"), {"alpha.safetensors": sha(b"another one")})

    def test_a_model_that_keepcool_json_lists_uses_the_fingerprint_that_the_report_remembered(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"models": [{"file": "alpha.safetensors", "folder": "checkpoints", "sha256": sha(b"alpha"), "bytes": 5}]})
        models.report(self.project, home=self.home, models_folder=self.models)
        with mock.patch.object(models, "_fingerprint", side_effect=AssertionError("read again")):
            self.assertEqual(self.fingerprints("alpha.safetensors"), {"alpha.safetensors": sha(b"alpha")})


class Case(GenerateCase):
    def setUp(self) -> None:
        super().setUp()
        self.models = self.home.parent / "models"
        self.checkpoint = self.models / "checkpoints" / "alpha.safetensors"
        self.checkpoint.parent.mkdir(parents=True)
        self.checkpoint.write_bytes(b"alpha, the first")
        self.approved: "list[dict]" = []

    def plan(self, **options: object) -> dict:
        options.setdefault("models_folder", self.models)
        return super().plan(**options)

    def folder_of(self, round_name: str) -> Path:
        return self.project / "keepcool" / "rounds" / round_name

    def items(self, round_name: str) -> "dict[str, dict]":
        return {item["id"]: item for item in self.round(round_name)["items"]}

    def approve(self, round_name: str, item_id: str, **origin: object) -> dict:
        """Puts a picture of a round in the registry, as approving it does (by hand: what is under test is what comes after)."""
        item = self.items(round_name)[item_id]
        target = self.project / "keepcool" / "approved" / "potions" / item_id
        target.mkdir(parents=True)
        files = {}
        for name in ("file", "large"):  # every approved picture has its large one, which is the same picture here
            shutil.copyfile(self.folder_of(round_name) / item["file"], target / f"{name}.png")
            files[name] = f"keepcool/approved/potions/{item_id}/{name}.png"
        entry = {"id": f"potions/{item_id}", "family": "potions", "subject": item["subject"], "type": "image", "round": round_name, "item": item_id, "files": files,
                 "origin": {**item["origin"], **origin}, "approved": f"2026-02-{len(self.approved) + 1:02d}T09:30:00Z", "product": None}
        self.approved.append(entry)
        formats.write(self.project / "keepcool" / "registry.json", "registry", {"approved": self.approved})
        return entry

    def approved_set(self) -> dict:
        """A first drawing of the red and the blue potion, whose four pictures are all approved; then the recipe has a green potion too."""
        made = self.plan()
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        for item_id in self.items(result["round"]):
            self.approve(result["round"], item_id)
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}, {"name": "blue potion", "prompt": "a blue potion"}, {"name": "green potion", "prompt": "a green potion"}])
        return {"plan": made, "result": result}

    def save_registry(self) -> None:
        formats.write(self.project / "keepcool" / "registry.json", "registry", {"approved": self.approved})

    def change_the_checkpoint(self) -> None:
        self.checkpoint.write_bytes(b"alpha, the second")


class Recording(Case):
    def test_the_origin_of_a_picture_says_the_fingerprint_of_every_model_file_it_used(self) -> None:
        made = self.plan()
        result = self.run_it(made)
        for item in self.items(result["round"]).values():
            self.assertEqual(item["origin"]["fingerprints"], {"alpha.safetensors": sha(b"alpha, the first")})
            self.assertEqual(item["origin"]["comfyui"], "0.4.2")

    def test_a_machine_that_cannot_say_the_fingerprints_leaves_them_out_and_draws_all_the_same(self) -> None:
        made = self.plan(models_folder=self.models / "nowhere")
        result = self.run_it(made)
        self.assertFalse(result["stopped"], result)
        self.assertNotIn("fingerprints", next(iter(self.items(result["round"]).values()))["origin"])


class Recognising(Case):
    def test_nothing_changed_nothing_is_drawn_again(self) -> None:
        self.approved_set()
        made = self.plan()
        self.assertEqual((made["images"], made["subjects"], "compare" in made), (2, ["green potion"], False))

    def test_a_model_file_that_changed_draws_two_approved_pictures_again_before_the_rest(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        self.assertEqual((made["images"], made["at_most"]), (4, 12))  # the two that are redone count in what the yes covers
        self.assertEqual([job["item"] for job in made["jobs"]], ["blue-potion-2", "red-potion-2", "green-potion-1", "green-potion-2"])
        self.assertEqual([job.get("compare") for job in made["jobs"]], ["potions/blue-potion-2", "potions/red-potion-2", None, None])
        self.assertEqual(made["compare"]["changed"], {"models": [{"file": "alpha.safetensors", "was": [sha(b"alpha, the first")], "now": sha(b"alpha, the second")}]})
        self.assertEqual([(each["item"], each["changed"]) for each in made["compare"]["pictures"]], [("blue-potion-2", ["models"]), ("red-potion-2", ["models"])])
        self.assertEqual(made["kind"], "choose")

    def test_a_plan_of_nothing_but_pictures_drawn_again_is_a_verdict(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan(subjects=["red potion", "blue potion"])
        self.assertEqual((made["images"], made["kind"], made["subjects"]), (2, "verdict", ["blue potion", "red potion"]))

    def test_a_person_who_declines_gets_a_plan_without_them(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan(compare=False)
        self.assertEqual((made["images"], made["subjects"], "compare" in made), (2, ["green potion"], False))

    def test_the_workflow_that_changed_is_told_with_both_fingerprints(self) -> None:
        self.approved_set()
        self.put("workflows", "fake", {**WORKFLOW, "7": {"class_type": "TextNode", "inputs": {"text": "a note"}, "_meta": {"title": "note"}}})
        made = self.plan()
        self.assertEqual(made["compare"]["changed"]["workflow"]["name"], "fake")
        self.assertEqual(len(made["compare"]["changed"]["workflow"]["was"]), 1)
        self.assertNotEqual(made["compare"]["changed"]["workflow"]["was"], [made["compare"]["changed"]["workflow"]["now"]])
        self.assertEqual(made["compare"]["pictures"][0]["changed"], ["workflow"])

    def test_the_version_of_comfyui_that_changed_is_told(self) -> None:
        self.approved_set()
        made = self.plan(version="0.5.0")
        self.assertEqual(made["compare"]["changed"], {"comfyui": {"was": ["0.4.2"], "now": "0.5.0"}})
        self.assertEqual(made["compare"]["pictures"][0]["changed"], ["comfyui"])

    def test_the_version_of_the_server_that_runs_is_the_one_compared(self) -> None:
        self.approved_set()
        self.assertNotIn("compare", self.plan())  # the fake server says 0.4.2, which drew them
        for entry in self.approved:
            entry["origin"]["comfyui"] = "0.3.0"
        self.save_registry()
        self.assertEqual(self.plan()["compare"]["changed"], {"comfyui": {"was": ["0.3.0"], "now": "0.4.2"}})

    def test_the_same_version_is_no_change(self) -> None:
        self.approved_set()
        self.assertNotIn("compare", self.plan(version="0.4.2"))

    def test_a_server_that_is_not_running_says_nothing_of_its_version_and_the_plan_says_so(self) -> None:
        self.approved_set()
        with mock.patch.object(generate, "_running_server", return_value=None):
            made = self.plan()
        self.assertNotIn("compare", made)
        self.assertTrue(any("version" in note for note in made["notes"]), made["notes"])

    def test_an_approval_from_before_the_fingerprints_is_the_baseline(self) -> None:
        self.approved_set()
        for entry in self.approved:
            entry["origin"].pop("fingerprints")
            entry["origin"].pop("comfyui")
        self.save_registry()
        self.change_the_checkpoint()
        self.assertNotIn("compare", self.plan(version="9.9.9"))

    def test_an_old_approval_still_notices_a_model_that_has_another_name(self) -> None:
        self.approved_set()
        for entry in self.approved:
            entry["origin"].pop("fingerprints")
        self.save_registry()
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}, {"name": "green potion", "prompt": "a green potion"}], parameters={"width": 512, "height": 512, "steps": 5, "checkpoint": "beta.safetensors"})
        made = self.plan()
        self.assertEqual(made["compare"]["changed"]["models"][0]["file"], "beta.safetensors")
        self.assertEqual(made["compare"]["changed"]["models"][1]["file"], "alpha.safetensors")

    def test_a_model_that_cannot_be_fingerprinted_now_is_not_a_change(self) -> None:
        self.approved_set()
        self.checkpoint.unlink()
        self.assertNotIn("compare", self.plan())

    def test_pictures_that_no_model_drew_never_take_part(self) -> None:
        self.approved_set()
        entry = self.approved[0]
        entry["origin"] = {"from": "folder"}
        self.approved[1]["type"] = "animation"
        self.approved[1]["files"] = {"frames": [{"file": self.approved[1]["files"]["file"], "ms": 100}]}
        self.approved[2]["origin"] = {**self.approved[2]["origin"], "models": []}
        self.save_registry()
        self.change_the_checkpoint()
        made = self.plan()
        self.assertEqual([each["item"] for each in made["compare"]["pictures"]], ["blue-potion-2"])

    def test_a_picture_whose_file_is_gone_does_not_take_part(self) -> None:
        self.approved_set()
        for entry in self.approved:
            (self.project / entry["files"]["file"]).unlink()
        self.change_the_checkpoint()
        self.assertNotIn("compare", self.plan())

    def test_a_picture_of_another_recipe_or_family_does_not_take_part(self) -> None:
        self.approved_set()
        for entry in self.approved[:3]:
            entry["origin"]["recipe"] = {**entry["origin"]["recipe"], "name": "other"}
        self.approved[3]["family"] = "swords"
        self.save_registry()
        self.change_the_checkpoint()
        self.assertNotIn("compare", self.plan())

    def test_a_subject_that_is_drawn_anyway_is_not_drawn_again_too(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan(subjects=["red potion"], include_approved=True)
        self.assertEqual([job["item"] for job in made["jobs"]], ["blue-potion-2", "blue-potion-1", "red-potion-1", "red-potion-2"])
        self.assertEqual([job.get("compare") is not None for job in made["jobs"]], [True, True, False, False])

    def test_a_subject_that_the_recipe_has_not_any_more_is_not_drawn_again(self) -> None:
        self.approved_set()
        self.recipe(subjects=[{"name": "red potion", "prompt": "a red potion"}, {"name": "green potion", "prompt": "a green potion"}])
        self.change_the_checkpoint()
        made = self.plan()
        self.assertEqual({each["item"] for each in made["compare"]["pictures"]}, {"red-potion-1", "red-potion-2"})


class Choosing(unittest.TestCase):
    def pictures(self, *pairs: "tuple[str, str | None]") -> "list[dict]":
        return [{"origin": {"subject": subject, "style": style}, "name": number} for number, (subject, style) in enumerate(pairs)]

    def names(self, chosen: "list[dict]") -> "list[int]":
        return [each["name"] for each in chosen]

    def test_two_of_the_family_the_latest_of_different_subjects_first(self) -> None:
        found = self.pictures(("a", "flat"), ("a", "flat"), ("b", "flat"), ("a", "flat"))
        self.assertEqual(self.names(beforeafter._chosen(found)), [3, 2])

    def test_two_of_the_same_subject_when_there_are_no_others(self) -> None:
        found = self.pictures(("a", "flat"), ("a", "flat"), ("a", "flat"))
        self.assertEqual(self.names(beforeafter._chosen(found)), [2, 1])

    def test_one_for_each_style_when_there_is_more_than_one(self) -> None:
        found = self.pictures(("a", "flat"), ("b", "flat"), ("c", "pixel"), ("d", "flat"), ("e", "round"))
        self.assertEqual(sorted(self.names(beforeafter._chosen(found))), [2, 3, 4])

    def test_never_more_than_the_most_of_a_run(self) -> None:
        found = self.pictures(*[(f"s{number}", f"style{number}") for number in range(12)])
        self.assertEqual(len(beforeafter._chosen(found)), beforeafter.MOST_PER_RUN)
        self.assertEqual(sorted(self.names(beforeafter._chosen(found))), list(range(4, 12)))


class Drawing(Case):
    def drawn_again(self) -> "tuple[dict, dict]":
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        return made, self.run_it(made)

    def test_the_same_seed_words_and_parameters_are_drawn_with_the_new_model(self) -> None:
        made, result = self.drawn_again()
        self.assertFalse(result["stopped"], result)
        items = self.items(result["round"])
        self.assertEqual(sorted(items), ["blue-potion-2", "green-potion-1", "green-potion-2", "red-potion-2"])
        old, new = self.approved[3]["origin"], items["blue-potion-2"]["origin"]
        for name in ("seed", "prompt", "negative", "parameters", "style", "rules", "subject"):
            self.assertEqual(new[name], old[name], name)
        self.assertEqual((new["recipe"]["name"], new["workflow"], new["models"]), ("potions", old["workflow"], old["models"]))
        self.assertEqual(new["fingerprints"], {"alpha.safetensors": sha(b"alpha, the second")})
        self.assertEqual(old["fingerprints"], {"alpha.safetensors": sha(b"alpha, the first")})
        self.assertEqual(new["compare"], {"entry": "potions/blue-potion-2", "round": "potions-01", "item": "blue-potion-2", "changed": ["models"]})
        self.assertNotIn("compare", items["green-potion-1"]["origin"])

    def test_the_round_shows_each_next_to_the_approved_picture_it_is_drawn_again_from(self) -> None:
        made, result = self.drawn_again()
        items = self.items(result["round"])
        before = items["blue-potion-2"]["before"]
        self.assertEqual(set(before), {"round", "entry", "file", "large"})
        self.assertEqual((before["round"], before["entry"]), ("potions-01", "potions/blue-potion-2"))
        folder = self.folder_of(result["round"])
        self.assertEqual((folder / before["file"]).read_bytes(), (self.project / self.approved[3]["files"]["file"]).read_bytes())
        self.assertNotIn("before", items["green-potion-1"])
        self.assertTrue(before["file"].startswith("before/"))

    def test_the_round_has_the_large_picture_of_the_approved_one_too(self) -> None:
        made, result = self.drawn_again()
        before = self.items(result["round"])["red-potion-2"]["before"]
        self.assertEqual((self.folder_of(result["round"]) / before["large"]).read_bytes(), (self.folder_of("potions-01") / self.items("potions-01")["red-potion-2"]["file"]).read_bytes())

    def test_the_redone_pictures_count_in_what_the_yes_covers(self) -> None:
        made, result = self.drawn_again()
        self.assertEqual((made["images"], result["spent"], result["at_most"]), (4, 4, 12))
        self.refused(lambda: generate.run(self.project, made["id"], 2, home=self.home), "4 images")

    def test_a_plan_is_not_true_if_an_approved_picture_it_would_draw_again_changed(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        sent = len(self.fake.asked_for())
        (self.project / self.approved[3]["files"]["file"]).unlink()
        self.refused(lambda: self.run_it(made), "not what would be drawn now")
        self.assertEqual(len(self.fake.asked_for()), sent)

    def test_a_plan_is_not_true_if_the_approved_picture_was_taken_out_of_the_registry(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        formats.write(self.project / "keepcool" / "registry.json", "registry", {"approved": self.approved[:2]})  # the registry that the plan was checked against
        self.refused(lambda: self.run_it(made), "not what would be drawn now")

    def test_the_same_run_again_draws_nothing_more(self) -> None:
        self.approved_set()
        self.change_the_checkpoint()
        made = self.plan()
        first = self.run_it(made)
        sent = len(self.fake.asked_for())
        again = self.run_it(made)
        self.assertEqual((again["round"], len(self.fake.asked_for())), (first["round"], sent))

    def test_a_picture_that_was_drawn_again_beside_an_approved_one_is_not_redone_with_another_seed(self) -> None:
        made, result = self.drawn_again()
        self.refused(lambda: self.redo_it(result["round"], {"blue-potion-2": "looks wrong"}, new_seed=["blue-potion-2"]), "next to an approved picture")

    def test_the_others_of_such_a_round_are_redone_and_the_pairs_stay(self) -> None:
        made, result = self.drawn_again()
        redone = self.redo_it(result["round"], {"green-potion-1": "looks wrong"}, new_seed=["green-potion-1"])
        self.assertFalse(redone["stopped"], redone)
        items = self.items(redone["round"])
        self.assertEqual(items["blue-potion-2"]["before"]["entry"], "potions/blue-potion-2")
        self.assertEqual((self.folder_of(redone["round"]) / items["blue-potion-2"]["before"]["file"]).read_bytes(), (self.project / self.approved[3]["files"]["file"]).read_bytes())
        self.assertNotIn("before", items["green-potion-1"])


class SourcesWithBefore(unittest.TestCase):
    """What rounds.py does with a "before" in the list of a source."""

    def setUp(self) -> None:
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "project" / "keepcool").mkdir(parents=True)
        self.source = self.root / "project" / "pictures"
        self.source.mkdir()
        (self.source / "new.png").write_bytes(png(RED))
        (self.source / "old.png").write_bytes(png(BLUE))

    def make(self, before: object) -> Path:
        formats.write(self.source / "sources.json", "sources", {"items": [{"id": "red", "subject": "red", "family": "potions", "file": "new.png", "before": before}]})
        return rounds.create(self.root / "project", kind="verdict", source={"folder": str(self.source), "family": "potions"}, family="potions", home=self.root / "home")

    def test_the_old_picture_is_copied_into_the_round_next_to_the_new_one(self) -> None:
        made = self.make({"file": "old.png", "round": "potions-01", "entry": "potions/red"})
        item = rounds.read(made)["items"][0]
        self.assertEqual(item["before"], {"round": "potions-01", "entry": "potions/red", "file": "before/red.png"})
        self.assertEqual((made / "before" / "red.png").read_bytes(), (self.source / "old.png").read_bytes())

    def test_a_before_that_is_not_sound_is_refused(self) -> None:
        for before, words in (("old.png", "must be an object"), ({}, '"file"'), ({"file": "missing.png"}, "missing.png"), ({"file": "../project/pictures/old.png"}, "old.png"), ({"file": "old.png", "almost": {}}, "almost")):
            with self.assertRaises(rounds.RoundError, msg=str(before)) as caught:
                self.make(before)
            self.assertIn(words, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
