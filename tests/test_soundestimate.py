"""The estimate of time of a recipe whose work is a command of the project: it is made from the seconds of the earlier sounds of the same command and length."""

from __future__ import annotations

import unittest

from keepcool import generate, rounds

from .test_soundcommand import RECIPE, Case


class EstimateOfACommand(Case):
    def test_there_is_none_until_a_round_of_that_command_and_length_took_some_time(self) -> None:
        self.assertEqual(self.plan()["estimate"], {"seconds_per_image": None, "samples": 0, "total_s": None, "at_most_s": None})
        self.approve()
        self.made()
        later = self.plan(include_approved=True)["estimate"]
        self.assertEqual(later["samples"], 2)
        self.assertGreater(later["seconds_per_image"], 0)
        self.assertAlmostEqual(later["total_s"], later["seconds_per_image"] * 2, delta=0.02)
        self.assertAlmostEqual(later["at_most_s"], later["seconds_per_image"] * 6, delta=0.05)

    def test_a_sound_of_another_length_or_another_command_is_not_a_sample(self) -> None:
        self.approve()
        self.made()
        self.recipe({**RECIPE, "duration": 3.0}, "longer")
        self.assertIsNone(self.plan("longer", include_approved=True)["estimate"]["seconds_per_image"])
        self.recipe({**RECIPE, "generator": {"command": "make-other"}}, "other")
        self.declare_both()
        self.assertIsNone(self.plan("other", include_approved=True)["estimate"]["seconds_per_image"])

    def test_a_round_made_before_commands_kept_their_seconds_gives_no_sample(self) -> None:
        self.approve()
        made, result = self.made()
        folder = self.project / "keepcool" / "rounds" / result["round"]
        document = rounds.read(folder)
        for item in document["items"]:
            item["origin"].pop("seconds", None)
        from keepcool import formats

        formats.write(folder / "round.json", "round", document)
        self.assertIsNone(self.plan(include_approved=True)["estimate"]["seconds_per_image"])

    def test_an_odd_round_does_not_break_the_plan(self) -> None:
        self.approve()
        made, result = self.made()
        folder = self.project / "keepcool" / "rounds" / result["round"]
        from keepcool import formats

        for odd in ({"workflow": "x"}, {"sound": {"duration": [1]}}, {"sound": {"duration": True}}):
            with self.subTest(odd=odd):
                document = rounds.read(folder)
                document["items"][0]["origin"].update(odd)
                formats.write(folder / "round.json", "round", document)
                self.assertIsInstance(self.plan(include_approved=True)["estimate"], dict)

    def declare_both(self) -> None:
        from keepcool import formats

        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": {"make-sfx": {"run": self.line}, "make-other": {"run": [*self.line, "--other"]}}})


if __name__ == "__main__":
    unittest.main()
