"""The marketplace entry and the plugin manifest must describe the same plugin."""

import json
import re
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
