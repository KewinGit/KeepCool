"""The marketplace entry and the plugin manifest must describe the same plugin."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from keepcool import formats

ROOT = Path(__file__).resolve().parent.parent


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class Manifests(unittest.TestCase):
    def setUp(self) -> None:
        self.marketplace = load(ROOT / ".claude-plugin" / "marketplace.json")
        self.entries = self.marketplace["plugins"]

    def test_marketplace_lists_exactly_one_plugin(self) -> None:
        self.assertEqual([e["name"] for e in self.entries], ["keepcool"])

    def test_entry_points_at_a_plugin_with_the_same_name(self) -> None:
        entry = self.entries[0]
        self.assertTrue(entry["source"].startswith("./"), "a relative source keeps the repository installable as is")
        manifest = load(ROOT / entry["source"] / ".claude-plugin" / "plugin.json")
        self.assertEqual(manifest["name"], entry["name"])

    def test_plugin_version_is_semver(self) -> None:
        manifest = load(ROOT / self.entries[0]["source"] / ".claude-plugin" / "plugin.json")
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")

    def test_license_matches_the_license_file(self) -> None:
        manifest = load(ROOT / self.entries[0]["source"] / ".claude-plugin" / "plugin.json")
        self.assertEqual(manifest["license"], "MIT")
        self.assertTrue(re.match(r"MIT License", (ROOT / "LICENSE").read_text(encoding="utf-8")))


class ExamplesInTheSkills(unittest.TestCase):
    """What a skill shows as an example is written by Claude as it is, so it must be taken as it is."""

    def fences(self, skill: str) -> "list[str]":
        text = (ROOT / "plugin" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
        return re.findall(r"^ *```\n(.*?)^ *```", text, re.MULTILINE | re.DOTALL)

    def test_the_style_and_the_recipe_of_kc_generate_are_sound_files(self) -> None:
        block = next(each for each in self.fences("kc-generate") if "keepcool/recipes/" in each)
        files = dict(re.findall(r"^keepcool/(styles|recipes)/\w+\.json\n(.*?)(?=^keepcool/|\Z)", block, re.MULTILINE | re.DOTALL))
        self.assertEqual(set(files), {"styles", "recipes"})
        with tempfile.TemporaryDirectory() as folder:
            for place, kind in (("styles", "style"), ("recipes", "recipe")):
                path = Path(folder) / f"{kind}.json"
                path.write_text(files[place], encoding="utf-8")
                formats.read(path, kind)

    def test_the_pixel_part_of_kc_setup_is_sound_in_a_style(self) -> None:
        block = next(each for each in self.fences("kc-setup") if '"pixel"' in each)
        with tempfile.TemporaryDirectory() as folder:
            formats.write(Path(folder) / "style.json", "style", {"prompt": "flat", **json.loads("{" + block + "}")})

    def test_the_command_that_makes_a_round_of_a_folder_names_a_family(self) -> None:
        text = (ROOT / "plugin" / "skills" / "kc-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("--family", re.search(r"round --kind choose[^`]*--folder[^`]*", text)[0])


if __name__ == "__main__":
    unittest.main()
