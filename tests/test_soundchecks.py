"""KeepCool's own checks of sounds, made on signals made here, so that what is right can be said without a recording.

These need NumPy, SciPy, soundfile and pyloudnorm, so they are skipped where those are not installed (the checks run in the audio environment;
see keepcool/audio.py). How rules turn the checks on and how a round runs them is in test_soundrules.py, with a stand-in for the environment.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
    import soundfile
    from audiolab import measures, settings, soundchecks

    LIBRARIES = True
except ImportError:  # pragma: no cover
    LIBRARIES = False

from keepcool import checks, formats, ownchecks

needs_libraries = unittest.skipUnless(LIBRARIES, "NumPy, SciPy, soundfile and pyloudnorm are not installed here")

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
RATE = 48000


def sine(frequency: float, seconds: float = 1.0, amplitude: float = 0.5) -> "np.ndarray":
    return amplitude * np.sin(2 * np.pi * frequency * np.arange(int(round(seconds * RATE))) / RATE)


def quiet(seconds: float) -> "np.ndarray":
    return np.zeros(int(round(seconds * RATE)))


def noise(seconds: float, seed: int, amplitude: float = 0.3) -> "np.ndarray":
    return amplitude * np.random.default_rng(seed).standard_normal(int(round(seconds * RATE)))


def faded(x: "np.ndarray", seconds: float = 0.02) -> "np.ndarray":
    """The same sound with a fade in and a fade out, so that it begins and ends on silence."""
    count = int(seconds * RATE)
    ramp = np.linspace(0.0, 1.0, count)
    y = x.copy()
    y[:count] *= ramp
    y[-count:] *= ramp[::-1]
    return y


def square(frequency: float, seconds: float = 1.0) -> "np.ndarray":
    """A square wave at full scale, as a chiptune effect makes it: its runs of equal samples are half its period, and it is not clipped."""
    return np.where(sine(frequency, seconds, 1.0, ) >= 0, 1.0, -1.0)


def flat_top(seconds: float) -> "np.ndarray":
    """A sine that is cut flat at full scale for this long, in each of two places: clipping."""
    top = np.ones(int(round(seconds * RATE)))
    return np.concatenate([sine(100, 0.1, 0.5), top, sine(100, 0.1, 0.5)[::-1] * -1, -top, sine(100, 0.1, 0.5)])


def burst(seed: int, seconds: float = 0.5) -> "np.ndarray":
    """A noise that dies away: a hit."""
    return noise(seconds, seed, 0.6) * np.exp(-np.arange(int(seconds * RATE)) / (0.08 * RATE))


@needs_libraries
class Case(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()

    def wav(self, x: "np.ndarray", name: str) -> Path:
        path = self.root / f"{name}.wav"
        soundfile.write(str(path), x, RATE, subtype="FLOAT")
        return path

    def check(self, name: str, x: "np.ndarray", with_: "dict | None" = None, **item: object) -> "list[dict]":
        """The marks that one check gives to one sound that this signal makes, with what the item says of its sound."""
        sound = {"file": str(self.wav(x, "one")), "subject": "one", **item}
        result = self.run_job({"one": sound}, [{"rule": "r-1", "check": name, "with": with_ or {}, "items": ["one"]}])[0]
        self.assertNotIn("problem", result)
        self.assertNotIn("problems", result, result.get("problems"))
        return result["items"].get("one", [])

    def run_job(self, sounds: dict, requests: "list[dict]") -> "list[dict]":
        return soundchecks.run({"sounds": sounds, "requests": requests})["results"]

    def said(self, marks: "list[dict]") -> str:
        return " | ".join(mark["text"] for mark in marks)


class TheTables(Case):
    def test_the_names_and_the_parameters_are_the_ones_the_rules_may_use(self) -> None:
        on_sounds = {name: entry for name, entry in ownchecks.REGISTRY.items() if entry.looks_at == ownchecks.SOUNDS and name != checks.PROVENANCE_CHECK}  # that one needs no samples, and checks.py runs it
        self.assertEqual(set(soundchecks.CHECKS), set(on_sounds))
        self.assertEqual(set(soundchecks.DEFAULTS), set(on_sounds))
        for name, entry in on_sounds.items():
            self.assertEqual(set(entry.params), set(soundchecks.DEFAULTS[name]), name)
            self.assertTrue(set(entry.required) <= set(entry.params))

    def test_a_default_is_inside_the_range_that_a_rule_may_give(self) -> None:
        for name, defaults in soundchecks.DEFAULTS.items():
            for key, value in defaults.items():
                kind = ownchecks.REGISTRY[name].params[key]
                if value is None:
                    continue
                with self.subTest(check=name, parameter=key):
                    if kind[0] in ("number", "integer"):
                        self.assertTrue(kind[1] <= value <= kind[2])
                    elif kind[0] == "boolean":
                        self.assertIsInstance(value, bool)

    def test_the_starter_rules_that_are_on_by_default_run_with_what_they_say(self) -> None:
        starters = [entry for entry in __import__("keepcool").rules.starter("en") if entry["default"] and "kinds" in entry]
        self.assertEqual(len(starters), 5)  # four that look at the samples and the provenance one, which checks.py runs
        for entry in starters:
            self.assertEqual(ownchecks.problems(entry["acts"]["keepcool"], entry["acts"].get("with")), [])
            self.assertEqual(entry["kinds"], ["audio"])


class Duration(Case):
    def test_between_a_minimum_and_a_maximum(self) -> None:
        self.assertEqual(self.check("sound-duration", sine(440, 1.0), {"min_s": 0.5, "max_s": 2}), [])
        short = self.check("sound-duration", sine(440, 0.2), {"min_s": 0.5})
        self.assertIn("under the minimum", self.said(short))
        self.assertEqual(short[0]["measures"]["duration_s"], 0.2)
        self.assertIn("over the maximum", self.said(self.check("sound-duration", sine(440, 3.0), {"max_s": 2})))

    def test_without_them_it_is_the_duration_the_item_says_with_a_tolerance(self) -> None:
        self.assertEqual(self.check("sound-duration", sine(440, 1.05), **sound_only(duration=1.0)), [])
        marks = self.check("sound-duration", sine(440, 1.3), {"tolerance": 0.1}, **sound_only(duration=1.0))
        self.assertIn("the item says 1 s", self.said(marks))
        self.assertEqual(self.check("sound-duration", sine(440, 1.3), {"tolerance": 0.5}, **sound_only(duration=1.0)), [])

    def test_with_neither_it_is_a_problem_of_the_item(self) -> None:
        result = self.run_job({"one": {"file": str(self.wav(sine(440), "one"))}}, [{"rule": "r-1", "check": "sound-duration", "with": {}, "items": ["one"]}])[0]
        self.assertEqual(result["items"], {})
        self.assertIn("nothing to compare", result["problems"]["one"])


def sound_only(**about: object) -> dict:
    """What an item says of its sound, as the keyword arguments of check()."""
    return about


class Levels(Case):
    def test_true_peak_over_a_ceiling_is_marked_and_under_it_is_not(self) -> None:
        self.assertEqual(self.check("sound-true-peak", sine(440, 1, 0.5)), [])
        marks = self.check("sound-true-peak", sine(440, 1, 0.95))
        self.assertIn("over the ceiling of -1 dBTP", self.said(marks))
        self.assertGreater(marks[0]["measures"]["true_peak_dbtp"], -1.0)
        self.assertEqual(self.check("sound-true-peak", sine(440, 1, 0.95), {"ceiling_dbtp": 0}), [])

    def test_a_run_of_clipped_samples_longer_than_the_limit(self) -> None:
        clipped = np.clip(sine(440, 1, 3.0), -1.0, 1.0)
        marks = self.check("sound-clipping", clipped, {"threshold": 0.999, "most_run": 3})
        self.assertGreater(marks[0]["measures"]["longest_run_samples"], 30)
        self.assertEqual(self.check("sound-clipping", clipped, {"most_run": 200}), [])
        self.assertEqual(self.check("sound-clipping", sine(440, 1, 0.9)), [])

    def test_a_run_is_of_one_sign_so_a_square_wave_is_not_one_long_run(self) -> None:
        for frequency in (100, 440, 2000):
            with self.subTest(frequency=frequency):
                found = measures.clipping(square(frequency).reshape(-1, 1), RATE, settings.resolve(None))
                half = RATE / frequency / 2
                self.assertAlmostEqual(found["longest_run_samples"], half, delta=1.5)
                self.assertAlmostEqual(found["longest_run_ms"], 1000 / frequency / 2, delta=0.1)
                self.assertEqual(self.check("sound-clipping", square(frequency), {"most_run_ms": 8}), [])
        self.assertTrue(self.check("sound-clipping", square(440)))  # by samples, with the default of 3, a square wave is marked: the rule that is stricter says so
        marks = self.check("sound-clipping", square(440), {"most_run": 3})
        self.assertLess(marks[0]["measures"]["longest_run_samples"], 60)

    def test_the_limit_may_be_a_time_and_a_sine_cut_flat_for_ten_milliseconds_is_marked(self) -> None:
        marks = self.check("sound-clipping", flat_top(0.010), {"most_run_ms": 8})
        self.assertAlmostEqual(marks[0]["measures"]["longest_run_ms"], 10, delta=0.5)
        self.assertIn("more than 8 ms", marks[0]["text"])
        self.assertEqual(self.check("sound-clipping", flat_top(0.010), {"most_run_ms": 12}), [])
        self.assertEqual(self.check("sound-clipping", flat_top(0.004), {"most_run_ms": 8}), [])

    def test_the_starter_rule_does_not_mark_a_square_wave_at_full_scale(self) -> None:
        for frequency in (100, 440, 2000):
            with self.subTest(frequency=frequency):
                self.assertEqual(TheStarterOnes.starter(self, "sounds-clipping", square(frequency)), [])

    def test_a_loud_sine_that_reaches_full_scale_is_not_clipped(self) -> None:
        self.assertEqual(self.check("sound-clipping", sine(100, 1, 1.0), {"most_run": 32}), [])  # a few samples at the top of each wave

    def test_the_whole_sound_under_a_level(self) -> None:
        self.assertIn("digital silence", self.said(self.check("sound-near-silence", quiet(1))))
        self.assertIn("nearly silent", self.said(self.check("sound-near-silence", sine(440, 1, 0.0001))))
        self.assertEqual(self.check("sound-near-silence", sine(440, 1, 0.1)), [])
        self.assertEqual(self.check("sound-near-silence", sine(440, 1, 0.0001), {"peak_db": -90}), [])

    def test_the_mean_of_the_samples(self) -> None:
        self.assertEqual(self.check("sound-dc-offset", sine(440)), [])
        marks = self.check("sound-dc-offset", sine(440) + 0.1)
        self.assertAlmostEqual(marks[0]["measures"]["dc_offset"], 0.1, places=3)
        self.assertEqual(self.check("sound-dc-offset", sine(440) + 0.1, {"most": 0.2}), [])
        self.assertTrue(self.check("sound-dc-offset", sine(440) - 0.1))  # on either side of zero

    def test_loudness_against_a_target_in_lufs(self) -> None:
        x = sine(440, 1.0, 0.1)
        lufs = measures.measure_data(x.reshape(-1, 1), RATE, settings.resolve(None))["loudness_lufs"]
        self.assertEqual(self.check("sound-loudness", x, {"target": lufs + 1}), [])
        marks = self.check("sound-loudness", x, {"target": lufs + 10})
        self.assertEqual((marks[0]["measures"]["unit"], marks[0]["measures"]["loudness"]), ("LUFS", lufs))
        self.assertEqual(self.check("sound-loudness", x, {"target": lufs + 10, "tolerance": 12}), [])

    def test_without_a_target_it_is_the_loudness_the_item_says(self) -> None:
        x = sine(440, 1.0, 0.1)
        lufs = measures.measure_data(x.reshape(-1, 1), RATE, settings.resolve(None))["loudness_lufs"]
        self.assertEqual(self.check("sound-loudness", x, **sound_only(loudness=lufs)), [])
        self.assertTrue(self.check("sound-loudness", x, **sound_only(loudness=lufs - 8)))
        result = self.run_job({"one": {"file": str(self.wav(x, "one"))}}, [{"rule": "r-1", "check": "sound-loudness", "with": {}, "items": ["one"]}])[0]
        self.assertIn("no target", result["problems"]["one"])

    def test_a_sound_too_short_for_lufs_is_judged_by_its_active_rms(self) -> None:
        x = sine(440, 0.2, 0.1)
        rms = measures.measure_data(x.reshape(-1, 1), RATE, settings.resolve(None))["active_rms_dbfs"]
        self.assertEqual(self.check("sound-loudness", x, {"target": -10, "target_rms_db": rms}), [])
        marks = self.check("sound-loudness", x, {"target": rms, "target_rms_db": rms + 12})
        self.assertEqual((marks[0]["measures"]["unit"], marks[0]["measures"]["loudness"]), ("dBFS active RMS", rms))


class Time(Case):
    def silent_ends(self) -> "np.ndarray":
        return np.concatenate([quiet(0.3), sine(440, 0.5), quiet(0.8), sine(440, 0.5), quiet(0.4)])

    def test_silences_at_the_head_the_tail_and_inside(self) -> None:
        said = self.said(self.check("sound-silences", self.silent_ends()))
        for where in ("at the head", "at the tail", "inside"):
            self.assertIn(where, said)

    def test_only_the_limits_that_are_given_are_looked_at(self) -> None:
        self.assertEqual(self.check("sound-silences", self.silent_ends(), {"inner_s": 1.0}), [])
        marks = self.check("sound-silences", self.silent_ends(), {"inner_s": 0.5})
        self.assertEqual(len(marks), 1)
        self.assertAlmostEqual(marks[0]["measures"]["inner_silence_s"], 0.8, places=2)
        self.assertAlmostEqual(marks[0]["measures"]["inner_silence_at_s"], 0.8, places=2)

    def test_a_silence_shorter_than_the_default_minimum_is_seen_when_the_limit_is_smaller(self) -> None:
        x = np.concatenate([sine(440, 0.3), quiet(0.04), sine(440, 0.3)])
        self.assertEqual(self.check("sound-silences", x), [])
        self.assertTrue(self.check("sound-silences", x, {"inner_s": 0.01}))

    def test_a_sound_that_is_silent_all_through_is_marked_once(self) -> None:
        marks = self.check("sound-silences", quiet(1))
        self.assertEqual(len(marks), 1)
        self.assertTrue(marks[0]["measures"]["all_silent"])

    def test_a_click_at_the_start_or_at_the_end(self) -> None:
        self.assertEqual(self.check("sound-edges", faded(sine(440))), [])
        click = faded(sine(440))
        click[0] = 0.8
        marks = self.check("sound-edges", click)
        self.assertEqual(len(marks), 1)
        self.assertIn("start_peak_dbfs", marks[0]["measures"])
        self.assertIn("of the start", marks[0]["text"])
        stops = sine(440, 0.5, 0.8)  # 220 whole waves, with a fade in and none out
        stops[:960] *= np.linspace(0.0, 1.0, 960)
        marks = self.check("sound-edges", stops)
        self.assertEqual([("end_peak_dbfs" in mark["measures"]) for mark in marks], [True])
        self.assertEqual(self.check("sound-edges", stops, {"level_db": 0}), [])

    def test_the_time_to_half_the_peak(self) -> None:
        self.assertEqual(self.check("sound-attack", burst(1)), [])
        slow = sine(440, 1.0, 0.5) * np.linspace(0.0, 1.0, RATE)
        marks = self.check("sound-attack", slow)
        self.assertGreater(marks[0]["measures"]["attack_ms"], 400)
        self.assertEqual(self.check("sound-attack", slow, {"most_ms": 900}), [])

    def test_a_loop_with_a_jump_at_the_joint_and_one_without(self) -> None:
        whole = sine(110, 0.5, 0.8)  # 55 whole waves: the end meets the start
        cut = sine(110, 0.5 + 0.25 / 110, 0.8)  # a quarter of a wave more: the end is at the top of a wave, the start at zero
        self.assertEqual(self.check("sound-loop-seam", whole, **sound_only(loop=True)), [])
        marks = self.check("sound-loop-seam", cut, **sound_only(loop=True))
        self.assertGreater(marks[0]["measures"]["steps"], 5)
        self.assertGreater(marks[0]["measures"]["jump"], 0.7)

    def test_a_sound_that_is_not_a_loop_is_skipped_unless_the_rule_says_every(self) -> None:
        cut = sine(110, 0.5 + 0.25 / 110, 0.8)
        result = self.run_job({"one": {"file": str(self.wav(cut, "one"))}}, [{"rule": "r-1", "check": "sound-loop-seam", "with": {}, "items": ["one"]}])[0]
        self.assertEqual((result["items"], list(result["skipped"])), ({}, ["one"]))
        self.assertTrue(self.check("sound-loop-seam", cut, {"every": True}))
        self.assertEqual(self.check("sound-loop-seam", cut, {"every": True, "most_steps": 500}), [])

    def test_noise_that_loops_is_not_marked_for_being_noise(self) -> None:
        for seed in range(5):
            with self.subTest(seed=seed):
                self.assertEqual(self.check("sound-loop-seam", noise(1.0, seed), **sound_only(loop=True)), [])


class Edges(Case):
    """sound-edges with a window of samples or of a share of the duration, and a level for each end."""

    def rising(self) -> "np.ndarray":
        """A sound that starts from exact zero and is at about -50 dBFS five samples later: a hit that begins at once, with no fade."""
        x = burst(3, 0.5)
        x[:5] = np.array([0.0, 0.1, 0.2, 0.3, 0.4]) * 10 ** (-50 / 20)
        x[5:] = np.maximum(np.abs(x[5:]), 0.01) * np.sign(x[5:])
        x[-200:] *= np.linspace(1.0, 0.0, 200)
        x[-1] = 0.0
        return x

    def test_the_first_sample_alone_passes_a_sound_that_starts_from_zero_and_rises_at_once(self) -> None:
        x = self.rising()
        self.assertTrue(self.check("sound-edges", x, {"ms": 0.1, "level_db": -60}))  # the old window of 5 samples sees the rise
        self.assertEqual(self.check("sound-edges", x, {"samples": 1, "level_db": -60}), [])
        self.assertEqual(self.check("sound-edges", x, {"samples": 1, "start_level_db": -60, "end_level_db": -80}), [])

    def test_a_window_may_be_shorter_than_a_tenth_of_a_millisecond(self) -> None:
        x = self.rising()
        x[0] = 0.5
        marks = self.check("sound-edges", x, {"ms": 0.001, "level_db": -60})
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["measures"]["window_samples"], 1)
        self.assertIn("start_peak_dbfs", marks[0]["measures"])

    def test_the_two_ends_have_their_own_levels(self) -> None:
        x = self.rising()
        x[-1] = 5e-4  # -66 dBFS
        self.assertEqual(self.check("sound-edges", x, {"samples": 1, "level_db": -60}), [])
        marks = self.check("sound-edges", x, {"samples": 1, "start_level_db": -60, "end_level_db": -80})
        self.assertEqual([("end_peak_dbfs" in mark["measures"]) for mark in marks], [True])
        self.assertEqual(marks[0]["measures"]["level_db"], -80)
        self.assertIn("-80", marks[0]["text"])
        self.assertEqual(self.check("sound-edges", x, {"samples": 1, "end_level_db": -60}), [])  # level_db (-30) is left for the start, which is silent
        starts = self.rising()
        starts[0] = 0.01  # -40 dBFS
        self.assertEqual([("start_peak_dbfs" in mark["measures"]) for mark in self.check("sound-edges", starts, {"samples": 1, "start_level_db": -60, "end_level_db": 0})], [True])

    def test_the_tail_may_be_a_share_of_the_duration(self) -> None:
        x = self.rising()
        x[-int(0.03 * len(x)) - 50 : -int(0.03 * len(x))] = 0.01  # a bump in the last 3 percent, at -40 dBFS, that ends before the last sample
        x[-int(0.03 * len(x)) :] = 0.0
        self.assertEqual(self.check("sound-edges", x, {"samples": 1, "level_db": -60}), [])  # the last sample is silent
        marks = self.check("sound-edges", x, {"percent": 5, "only": "end", "level_db": -60})
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["measures"]["window_samples"], int(len(x) * 0.05))
        self.assertEqual(marks[0]["measures"]["percent"], 5)
        self.assertIn("5% of the duration", marks[0]["text"])
        self.assertEqual(self.check("sound-edges", x, {"percent": 2, "only": "end", "level_db": -60}), [])

    def test_only_one_end_may_be_looked_at(self) -> None:
        x = self.rising()
        x[0], x[-1] = 0.5, 0.5
        self.assertEqual(len(self.check("sound-edges", x, {"samples": 1})), 2)
        for end in ("start", "end"):
            self.assertEqual([("%s_peak_dbfs" % end) in mark["measures"] for mark in self.check("sound-edges", x, {"samples": 1, "only": end})], [True])

    def test_one_window_only_is_allowed(self) -> None:
        result = self.run_job({"one": {"file": str(self.wav(self.rising(), "one"))}}, [{"rule": "r-1", "check": "sound-edges", "with": {"ms": 1, "samples": 1}, "items": ["one"]}])[0]
        self.assertIn("at most one", result["problem"])

    def test_a_window_longer_than_the_sound_says_the_window_that_was_used(self) -> None:
        x = np.full(100, 0.5)
        marks = self.check("sound-edges", x, {"samples": 1000})
        self.assertIn("the whole sound (100 samples)", marks[0]["text"])
        self.assertEqual(marks[0]["measures"]["window_samples"], 100)

    def test_the_old_parameters_say_what_they_said(self) -> None:
        x = faded(sine(440))
        x[:3] = 0.5
        for old in ({"ms": 1.0, "level_db": -30}, {"ms": 1.0}, {"level_db": -30}, {}):
            with self.subTest(old=old):
                marks = self.check("sound-edges", x, old)
                self.assertEqual([("start_peak_dbfs" in mark["measures"]) for mark in marks], [True])
                self.assertEqual(marks[0]["measures"]["ms"], old.get("ms", 1.0))
                self.assertEqual(marks[0]["measures"]["window_samples"], 48)
                self.assertIn("within 1 ms of the start", marks[0]["text"])


class Attack(Case):
    def hit(self) -> "np.ndarray":
        return burst(2, 0.4)

    def test_from_the_start_a_silence_at_the_head_counts(self) -> None:
        x = np.concatenate([quiet(0.030), self.hit()])
        marks = self.check("sound-attack", x, {"most_ms": 10})
        self.assertAlmostEqual(marks[0]["measures"]["attack_ms"], 30, delta=1.0)
        self.assertEqual(self.check("sound-attack", self.hit(), {"most_ms": 10}), [])

    def test_from_the_onset_it_does_not(self) -> None:
        x = np.concatenate([quiet(0.030), self.hit()])
        self.assertEqual(self.check("sound-attack", x, {"most_ms": 10, "onset_db": -50}), [])
        slow = np.concatenate([quiet(0.030), sine(440, 1.0, 0.5) * np.linspace(0.0, 1.0, RATE)])
        marks = self.check("sound-attack", slow, {"most_ms": 400, "onset_db": -50})
        self.assertIn("from the onset", marks[0]["text"])
        self.assertGreater(marks[0]["measures"]["onset_ms"], 30)  # -50 dBFS is 0.0032 of full scale, which the ramp reaches a few milliseconds after it starts
        self.assertLess(marks[0]["measures"]["onset_ms"], 45)
        self.assertGreater(marks[0]["measures"]["attack_ms"], 400)
        self.assertLess(marks[0]["measures"]["attack_ms"], 560)

    def test_a_second_and_louder_hit_is_out_of_the_window_of_the_peak(self) -> None:
        first = burst(5, 0.25) * 0.4
        x = np.concatenate([first, quiet(0.05), self.hit()])  # the second hit starts at 0.3 s
        marks = self.check("sound-attack", x, {"most_ms": 10, "onset_db": -50})
        self.assertGreater(marks[0]["measures"]["attack_ms"], 250)  # half of the loudest peak comes with the second hit
        self.assertEqual(self.check("sound-attack", x, {"most_ms": 10, "onset_db": -50, "peak_window_ms": 150}), [])
        self.assertTrue(self.check("sound-attack", x, {"most_ms": 10}))

    def test_a_window_for_the_peak_needs_an_onset_or_it_would_hide_a_slow_attack(self) -> None:
        slow = np.concatenate([quiet(0.2), np.linspace(0.0, 0.5, int(0.2 * RATE)) * sine(440, 0.2, 1.0)])
        self.assertTrue(self.check("sound-attack", slow, {"most_ms": 10}))
        result = self.run_job({"one": {"file": str(self.wav(slow, "one"))}}, [{"rule": "r-1", "check": "sound-attack", "with": {"most_ms": 10, "peak_window_ms": 150}, "items": ["one"]}])[0]
        self.assertIn('"peak_window_ms" needs "onset_db"', result["problem"])
        self.assertTrue(self.check("sound-attack", slow, {"most_ms": 10, "onset_db": -50, "peak_window_ms": 150}))

    def test_a_sound_that_never_rises_over_the_onset_level_is_marked(self) -> None:
        marks = self.check("sound-attack", sine(440, 0.5, 0.001), {"onset_db": -50})
        self.assertIn("never rises over", marks[0]["text"])
        self.assertEqual(self.check("sound-attack", sine(440, 0.5, 0.001), {"onset_db": -70, "most_ms": 50}), [])

    def test_a_silent_sound_is_still_skipped(self) -> None:
        result = self.run_job({"one": {"file": str(self.wav(quiet(0.5), "one"))}}, [{"rule": "r-1", "check": "sound-attack", "with": {"onset_db": -50}, "items": ["one"]}])[0]
        self.assertEqual((result["items"], list(result["skipped"])), ({}, ["one"]))


class SilencesAndClipping(Case):
    def three_pauses(self, length: float) -> "np.ndarray":
        return np.concatenate([quiet(length), sine(440, 0.4), quiet(length), sine(440, 0.4), quiet(length)])

    def test_the_silences_added_together_may_be_limited(self) -> None:
        x = self.three_pauses(0.3)
        marks = self.check("sound-silences", x, {"total_s": 0.5})
        self.assertEqual(len(marks), 1)  # a total alone brings no limit on the head, the tail or the inside
        self.assertAlmostEqual(marks[0]["measures"]["total_silence_s"], 0.9, places=2)
        self.assertEqual(marks[0]["measures"]["silences"], 3)
        self.assertIn("add up to", marks[0]["text"])
        self.assertEqual(self.check("sound-silences", x, {"total_s": 1.0}), [])

    def test_the_total_comes_with_the_longest_when_both_are_asked(self) -> None:
        x = self.three_pauses(0.3)
        said = self.said(self.check("sound-silences", x, {"total_s": 0.5, "inner_s": 0.2}))
        self.assertIn("inside", said)
        self.assertIn("add up to", said)

    def test_silences_under_min_s_are_not_seen_alone_or_in_the_total(self) -> None:
        x = self.three_pauses(0.04)
        self.assertEqual(self.check("sound-silences", x, {"total_s": 0.1}), [])  # a total alone sees from 100 ms
        self.assertTrue(self.check("sound-silences", x, {"total_s": 0.1, "min_s": 0.02}))
        self.assertEqual(self.check("sound-silences", x, {"total_s": 0.1, "min_s": 0.05}), [])
        self.assertEqual(self.check("sound-silences", self.three_pauses(0.3), {"total_s": 0.5, "min_s": 0.5}), [])

    def test_a_silent_sound_is_one_mark_for_a_total_too(self) -> None:
        self.assertEqual(len(self.check("sound-silences", quiet(1), {"total_s": 0.2})), 1)

    def test_runs_of_any_sign_are_counted_when_asked(self) -> None:
        x = sine(440, 0.2, 0.5)
        x[2000:2005] = [0.95, -0.95, 0.95, -0.95, 0.95]
        with_ = {"threshold": 0.9, "most_run": 2}
        self.assertEqual(self.check("sound-clipping", x, with_), [])  # no two neighbours of one sign
        marks = self.check("sound-clipping", x, {**with_, "any_sign": True})
        self.assertEqual(marks[0]["measures"]["longest_run_samples"], 5)
        self.assertNotIn("of one sign", marks[0]["text"])
        self.assertEqual(self.check("sound-clipping", x, {**with_, "most_run": 5, "any_sign": True}), [])

    def test_the_measure_of_a_run_of_any_sign(self) -> None:
        x = np.array([0.0, 1.0, -1.0, -1.0, 1.0, 0.0, 1.0, 0.0]).reshape(-1, 1)
        found = measures.clipping(x, RATE, {"clip_threshold": 0.999})
        self.assertEqual((found["longest_run_samples"], found["longest_run_any_sign_samples"], found["clipped_samples"]), (2, 4, 5))

    def test_samples_at_full_scale_are_counted_wherever_they_are(self) -> None:
        x = sine(100, 1.0, 0.5)
        x[::100] = 1.0  # 480 isolated samples
        marks = self.check("sound-clipping", x, {"most_clipped": 200})
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["measures"]["clipped_samples"], 480)
        self.assertIn("in a row or not", marks[0]["text"])
        self.assertEqual(self.check("sound-clipping", x, {"most_clipped": 480}), [])  # more than, not as many as

    def test_the_count_is_the_mean_of_the_channels_as_a_whole_file_peak_count_is(self) -> None:
        x = np.full((2000, 2), 0.1)
        x[:101] = 1.0  # 101 frames at full scale in both channels: 202 samples
        path = self.root / "stereo.wav"
        soundfile.write(str(path), x, RATE, subtype="FLOAT")
        run = lambda limit: self.run_job({"one": {"file": str(path)}}, [{"rule": "r-1", "check": "sound-clipping", "with": {"most_clipped": limit}, "items": ["one"]}])[0]["items"]
        self.assertEqual(run(200), {})
        marks = run(100)["one"]
        self.assertEqual((marks[0]["measures"]["clipped_samples"], marks[0]["measures"]["clipped_per_channel"]), (202, 101))

    def test_a_count_alone_looks_at_no_run_so_a_short_flat_top_is_not_marked(self) -> None:
        x = sine(100, 1.0, 0.5)
        x[1000:1016] = 1.0  # 16 in a row, as a loud piece may have
        self.assertTrue(self.check("sound-clipping", x))  # with nothing said, a run over 3 is marked
        self.assertEqual(self.check("sound-clipping", x, {"most_clipped": 200}), [])
        said = self.said(self.check("sound-clipping", x, {"most_clipped": 10, "most_run": 20}))
        self.assertIn("in a row or not", said)
        self.assertNotIn("in a row (", said)
        self.assertEqual(len(self.check("sound-clipping", x, {"most_clipped": 10, "most_run": 5})), 2)


class Format(Case):
    def written(self, x: "np.ndarray", name: str, rate: int = RATE, subtype: str = "PCM_24", format: str = "WAV") -> Path:
        path = self.root / name
        soundfile.write(str(path), x, rate, subtype=subtype, format=format)
        return path

    def format_marks(self, path: Path, with_: dict) -> "list[dict]":
        result = self.run_job({"one": {"file": str(path)}}, [{"rule": "r-1", "check": "sound-format", "with": with_, "items": ["one"]}])[0]
        self.assertNotIn("problem", result)
        self.assertNotIn("problems", result, result.get("problems"))
        return result["items"].get("one", [])

    def test_a_file_in_the_asked_format_is_not_marked(self) -> None:
        path = self.written(sine(440, 0.2), "a.wav")
        self.assertEqual(self.format_marks(path, {"container": "WAV", "sample_rate": 48000, "channels": 1, "bit_depth": 24, "encoding": "pcm"}), [])
        self.assertEqual(self.format_marks(path, {"container": "wav"}), [])  # the case of the name does not matter

    def test_a_wav_with_the_extensible_header_is_a_wav(self) -> None:
        for name, container in (("x.wav", "WAVEX"), ("y.wav", "WAV")):
            path = self.written(sine(440, 0.2), name, format=container)
            with self.subTest(container=container):
                self.assertEqual(self.format_marks(path, {"container": "WAV", "sample_rate": 48000, "channels": 1, "bit_depth": 24, "encoding": "pcm"}), [])
                self.assertEqual(self.format_marks(path, {"container": "WAVEX"}), [])
        self.assertEqual(soundfile.info(str(self.root / "x.wav")).format, "WAVEX")  # the file really is the one that the check must not mark
        marks = self.format_marks(self.written(sine(440, 0.2), "z.flac", format="FLAC", subtype="PCM_24"), {"container": "WAV"})
        self.assertEqual(marks[0]["measures"]["format"], "FLAC")

    def test_each_difference_is_told_and_all_of_them_in_one_mark(self) -> None:
        path = self.written(np.stack([sine(440, 0.2), sine(440, 0.2)], axis=1), "b.flac", rate=44100, subtype="PCM_16", format="FLAC")
        marks = self.format_marks(path, {"container": "WAV", "sample_rate": 48000, "channels": 1, "bit_depth": 24})
        self.assertEqual(len(marks), 1)
        for said in ("FLAC, not WAV", "44100 Hz, not 48000 Hz", "2 channels, not 1", "16 bits, not 24"):
            self.assertIn(said, marks[0]["text"])
        self.assertEqual((marks[0]["measures"]["format"], marks[0]["measures"]["sample_rate"], marks[0]["measures"]["wanted_sample_rate"]), ("FLAC", 44100, 48000))
        self.assertTrue(formats.measures_ok(marks[0]["measures"]))

    def test_what_is_not_asked_is_not_looked_at(self) -> None:
        path = self.written(sine(440, 0.2), "c.wav", rate=22050, subtype="PCM_16")
        self.assertEqual(self.format_marks(path, {"container": "WAV", "channels": 1}), [])
        self.assertIn("22050", self.said(self.format_marks(path, {"sample_rate": 48000})))

    def test_pcm_and_float_are_told_apart_at_one_bit_depth(self) -> None:
        path = self.written(sine(440, 0.2), "d.wav", subtype="FLOAT")
        self.assertEqual(self.format_marks(path, {"bit_depth": 32, "encoding": "float"}), [])
        self.assertIn("float, not pcm", self.said(self.format_marks(path, {"bit_depth": 32, "encoding": "pcm"})))

    def test_a_compressed_file_has_no_bit_depth(self) -> None:
        path = self.written(sine(440, 0.5), "e.ogg", subtype="VORBIS", format="OGG")
        self.assertEqual(self.format_marks(path, {"container": "OGG"}), [])
        self.assertIn("no fixed bit depth", self.said(self.format_marks(path, {"bit_depth": 16})))
        self.assertIn("compressed", self.said(self.format_marks(path, {"encoding": "pcm"})))

    def test_it_reads_the_header_only_so_more_channels_than_are_measured_can_be_told(self) -> None:
        path = self.written(np.zeros((4800, 3)), "f.wav")
        self.assertIn("3 channels, not 1", self.said(self.format_marks(path, {"channels": 1})))
        result = self.run_job({"one": {"file": str(path)}}, [{"rule": "r-1", "check": "sound-near-silence", "with": {}, "items": ["one"]}])[0]
        self.assertIn("3 channels", result["problems"]["one"])  # the others cannot read it

    def test_a_missing_file_and_a_file_that_is_not_sound_are_problems_of_the_item(self) -> None:
        text = self.root / "g.wav"
        text.write_text("not sound", encoding="utf-8")
        for name, path in (("missing", self.root / "none.wav"), ("text", text)):
            with self.subTest(file=name):
                result = self.run_job({"one": {"file": str(path)}}, [{"rule": "r-1", "check": "sound-format", "with": {"channels": 1}, "items": ["one"]}])[0]
                self.assertIn("one", result["problems"])
                self.assertEqual(result["items"], {})

    def test_a_rule_that_asks_nothing_cannot_be_run(self) -> None:
        result = self.run_job({"one": {"file": str(self.written(sine(440, 0.2), "h.wav"))}}, [{"rule": "r-1", "check": "sound-format", "with": {}, "items": ["one"]}])[0]
        self.assertIn("at least one of", result["problem"])


class Pitch(Case):
    def test_a_tone_in_its_band_is_not_marked(self) -> None:
        self.assertEqual(self.check("sound-pitch", sine(440), {"around_hz": 440, "semitones": 1}), [])
        self.assertEqual(self.check("sound-pitch", sine(440), {"between_hz": [400, 480]}), [])

    def test_a_tone_out_of_the_band_is_marked_with_where_it_is(self) -> None:
        marks = self.check("sound-pitch", sine(440), {"around_hz": 523.25, "semitones": 1})
        self.assertIn("semitones under the band", self.said(marks))
        self.assertAlmostEqual(marks[0]["measures"]["f0_median_hz"], 440, delta=2)
        self.assertIn("over the band", self.said(self.check("sound-pitch", sine(880), {"between_hz": [400, 480]})))

    def test_a_band_above_the_usual_range_is_looked_for_there(self) -> None:
        self.assertEqual(self.check("sound-pitch", sine(1500, 0.5), {"around_hz": 1500, "semitones": 1}), [])

    def test_a_pitch_that_wanders_is_marked_by_its_spread(self) -> None:
        phase = 2 * np.pi * np.cumsum(np.linspace(400, 560, RATE)) / RATE
        marks = self.check("sound-pitch", 0.5 * np.sin(phase), {"between_hz": [380, 600], "most_spread": 2})
        self.assertIn("wanders", self.said(marks))
        self.assertGreater(marks[0]["measures"]["spread_semitones"], 2)
        self.assertEqual(self.check("sound-pitch", 0.5 * np.sin(phase), {"between_hz": [380, 600], "most_spread": 12}), [])

    def test_noise_has_no_steady_pitch(self) -> None:
        self.assertIn("no steady pitch", self.said(self.check("sound-pitch", noise(1.0, 3), {"around_hz": 440})))

    def test_a_voice_in_the_band_of_the_settings_has_the_pitch_measure_gives_it(self) -> None:
        phase = 2 * np.pi * np.cumsum(np.linspace(85.0, 46.0, RATE)) / RATE  # a low voice that creaks down under 50 Hz
        x = 0.3 * sum(np.sin(k * phase) / k for k in range(1, 20))
        measured = measures.measure_file(self.wav(x, "one"), settings.resolve(None), True)["pitch"]  # the same file the check reads
        marks = self.check("sound-pitch", x, {"around_hz": 200, "semitones": 1})
        self.assertIn("under the band", self.said(marks))
        self.assertEqual(marks[0]["measures"]["f0_median_hz"], measured["f0_median_hz"])
        self.assertEqual(marks[0]["measures"]["f0_p10_hz"], measured["f0_p10_hz"])

    def test_one_of_around_and_between_is_needed(self) -> None:
        result = self.run_job({"one": {"file": str(self.wav(sine(440), "one"))}}, [{"rule": "r-1", "check": "sound-pitch", "with": {}, "items": ["one"]}])[0]
        self.assertIn("exactly one of around_hz and between_hz", result["problem"])


class Variants(Case):
    def alike(self, sounds: "dict[str, np.ndarray]", with_: "dict | None" = None, subjects: "dict[str, str] | None" = None) -> "dict":
        entries = {name: {"file": str(self.wav(x, name)), "subject": (subjects or {}).get(name, "hit")} for name, x in sounds.items()}
        result = self.run_job(entries, [{"rule": "r-1", "check": "sound-variants", "with": with_ or {}, "items": list(entries)}])[0]
        self.assertNotIn("problem", result)
        return result["items"]

    def test_a_copy_with_a_little_noise_is_too_like_the_first(self) -> None:
        first = burst(1)
        copy = first * 0.9 + noise(0.5, 9, 0.003)
        found = self.alike({"a": first, "b": copy})
        self.assertEqual(list(found), ["b"])  # the later one is marked, and names the other
        self.assertEqual(found["b"][0]["measures"]["other"], "a")
        self.assertGreater(found["b"][0]["measures"]["correlation"], 0.95)
        self.assertIn("too like a", found["b"][0]["text"])

    def test_two_hits_of_the_same_noise_that_differ_are_different_enough(self) -> None:
        self.assertEqual(self.alike({"a": burst(1), "b": burst(2)}), {})

    def test_another_tone_is_different_enough(self) -> None:
        self.assertEqual(self.alike({"a": burst(1), "b": faded(sine(300, 0.5))}), {})

    def test_the_three_measures_are_each_able_to_make_them_different(self) -> None:
        first = burst(1)
        copy = first * 0.9
        late = np.concatenate([quiet(0.1), copy[: -len(quiet(0.1))]])
        self.assertEqual(list(self.alike({"a": first, "b": copy})), ["b"])
        # The time of the peak, from where the sound begins to sound: a hit and the same hit played backwards have the same bands, and differ in where the peak is.
        loose = {"most_correlation": 0.0, "least_spectral_db": 60}
        backwards = first[::-1].copy()
        self.assertEqual(self.alike({"a": first, "b": backwards}, {**loose, "least_peak_ms": 10}), {})
        self.assertEqual(list(self.alike({"a": first, "b": backwards}, {**loose, "least_peak_ms": 1000})), ["b"])
        self.assertEqual(list(self.alike({"a": first, "b": late}, {**loose, "least_peak_ms": 10})), ["b"])  # only later: the same sound
        # The spectrum: the same noise with its highs taken away is another sound when the spectrum counts.
        from scipy import signal

        dull = signal.sosfilt(signal.butter(4, 800, fs=RATE, output="sos"), first)
        loose = {"most_correlation": 0.0, "least_peak_ms": 10000}
        self.assertEqual(self.alike({"a": first, "b": dull}, {**loose, "least_spectral_db": 0.5}), {})
        self.assertEqual(list(self.alike({"a": first, "b": dull}, {**loose, "least_spectral_db": 60})), ["b"])
        # The correlation: unrelated noise is alike only when correlation is let pass.
        loose = {"least_spectral_db": 60, "least_peak_ms": 10000}
        self.assertEqual(self.alike({"a": burst(1), "b": burst(2)}, {**loose, "most_correlation": 0.9}), {})
        self.assertEqual(list(self.alike({"a": burst(1), "b": burst(2)}, {**loose, "most_correlation": 0.0})), ["b"])

    def blip(self) -> "np.ndarray":
        t = np.arange(int(0.25 * RATE)) / RATE
        return 0.5 * np.exp(-t / 0.04) * (np.sin(2 * np.pi * 700 * t) + 0.4 * np.sin(2 * np.pi * 2100 * t))

    def test_the_same_sound_a_few_milliseconds_later_or_with_silence_after_it_is_a_copy(self) -> None:
        first = self.blip()
        for name, other in (
            ("2 ms later", np.concatenate([quiet(0.002), first])),
            ("5 ms later", np.concatenate([quiet(0.005), first])),
            ("silence at the tail", np.concatenate([first, quiet(0.5)])),
            ("both", np.concatenate([quiet(0.004), first, quiet(0.3)])),
        ):
            with self.subTest(copy=name):
                found = self.alike({"a": first, "b": other})
                self.assertEqual(list(found), ["b"], found)
                self.assertGreater(found["b"][0]["measures"]["correlation"], 0.99)
                self.assertLess(found["b"][0]["measures"]["spectral_distance_db"], 1.0)

    def test_a_noise_floor_under_the_sound_does_not_hide_a_copy(self) -> None:
        first = self.blip()
        for floor_db in (-90, -75, -60):
            with self.subTest(floor_db=floor_db):
                amplitude = 10 ** (floor_db / 20)
                a = np.concatenate([first, quiet(0.2)]) + noise(0.45, 5, amplitude)
                b = np.concatenate([quiet(0.005), first, quiet(0.4)]) + noise(0.655, 6, amplitude)
                self.assertEqual(list(self.alike({"a": a, "b": b})), ["b"])

    def test_two_variants_that_really_differ_are_not_marked_whatever_is_around_them(self) -> None:
        first = self.blip()
        t = np.arange(len(first)) / RATE
        other_pitch = 0.5 * np.exp(-t / 0.04) * (np.sin(2 * np.pi * 400 * t) + 0.4 * np.sin(2 * np.pi * 1200 * t))
        swell = 0.5 * np.sin(np.pi * t / t[-1]) ** 2 * (np.sin(2 * np.pi * 700 * t) + 0.4 * np.sin(2 * np.pi * 2100 * t))  # the same tones, but they rise and fall
        for name, other in (("another pitch", other_pitch), ("another envelope", swell)):
            for around in (lambda x: x, lambda x: np.concatenate([quiet(0.005), x, quiet(0.5)]) + noise(0.755, 8, 0.0003)):
                with self.subTest(variant=name):
                    self.assertEqual(self.alike({"a": first, "b": around(other)}), {})

    def test_the_bands_that_count_are_the_ones_near_the_strongest_and_that_is_a_parameter(self) -> None:
        first = self.blip()
        marked = self.alike({"a": first, "b": first * 0.5}, {"band_range_db": 20})
        self.assertEqual(list(marked), ["b"])

    def test_only_sounds_of_the_same_subject_are_compared(self) -> None:
        first = burst(1)
        self.assertEqual(self.alike({"a": first, "b": first * 0.9}, subjects={"b": "another"}), {})

    def test_sounds_at_other_sample_rates_are_compared_at_one(self) -> None:
        t = np.arange(RATE // 2) / RATE
        first = np.exp(-t / 0.08) * (np.sin(2 * np.pi * 300 * t) + 0.5 * np.sin(2 * np.pi * 900 * t))  # nothing above 12 kHz, so half the rate loses nothing
        path = self.root / "slow.wav"
        soundfile.write(str(path), first[::2] * 0.9, RATE // 2, subtype="FLOAT")
        entries = {"a": {"file": str(self.wav(first, "a")), "subject": "hit"}, "b": {"file": str(path), "subject": "hit"}}
        found = self.run_job(entries, [{"rule": "r-1", "check": "sound-variants", "with": {"least_spectral_db": 60}, "items": ["a", "b"]}])[0]["items"]
        self.assertEqual(list(found), ["b"])

    def test_silence_is_never_taken_for_a_copy(self) -> None:
        self.assertEqual(self.alike({"a": quiet(0.5), "b": quiet(0.5)}), {})


class WhatGoesWrong(Case):
    def test_a_file_that_cannot_be_read_is_a_problem_of_that_item_and_the_others_are_checked(self) -> None:
        broken = self.root / "broken.wav"
        broken.write_bytes(b"this is not a sound")
        entries = {"good": {"file": str(self.wav(np.clip(sine(440, 1, 3.0), -1, 1), "good"))}, "bad": {"file": str(broken)}, "gone": {"file": str(self.root / "gone.wav")}}
        results = self.run_job(entries, [{"rule": "r-1", "check": "sound-clipping", "with": {}, "items": ["good", "bad", "gone"]}, {"rule": "r-2", "check": "sound-dc-offset", "with": {}, "items": ["bad"]}])
        self.assertEqual(list(results[0]["items"]), ["good"])
        self.assertEqual(set(results[0]["problems"]), {"bad", "gone"})
        self.assertIn("not a sound that can be read", results[0]["problems"]["bad"])
        self.assertIn("no such file", results[0]["problems"]["gone"])
        self.assertEqual(set(results[1]["problems"]), {"bad"})

    def test_a_surprise_in_one_sound_is_the_problem_of_that_sound_only(self) -> None:
        def check(sound: "soundchecks.Sound", p: dict) -> "list":
            if sound.id == "bad":
                raise MemoryError("cannot allocate")
            return [("seen", {"id": sound.id})]

        entries = {name: {"file": str(self.wav(sine(440, 1, 0.5), name)), "subject": name} for name in ("good", "bad", "also")}
        with mock.patch.dict(soundchecks.SINGLE, {"sound-near-silence": check}):
            results = self.run_job(entries, [{"rule": "r-1", "check": "sound-near-silence", "with": {}, "items": ["good", "bad", "also"]}, {"rule": "r-2", "check": "sound-dc-offset", "with": {"most": 0}, "items": ["bad"]}])
        self.assertEqual(sorted(results[0]["items"]), ["also", "good"])
        self.assertEqual(list(results[0]["problems"]), ["bad"])
        self.assertIn("MemoryError", results[0]["problems"]["bad"])
        self.assertNotIn("problems", results[1])  # the other checks on the same sound are still done

    def test_a_surprise_while_comparing_variants_is_a_problem_of_the_sounds_and_not_of_the_job(self) -> None:
        entries = {name: {"file": str(self.wav(burst(1), name)), "subject": "hit"} for name in ("a", "b")}
        with mock.patch.object(soundchecks, "correlation", side_effect=MemoryError("no room")):
            result = self.run_job(entries, [{"rule": "r-1", "check": "sound-variants", "with": {}, "items": ["a", "b"]}])[0]
        self.assertEqual(sorted(result["problems"]), ["a", "b"])

    def test_a_request_that_cannot_be_run_says_so_and_the_others_go_on(self) -> None:
        entries = {"one": {"file": str(self.wav(sine(440, 1, 0.0001), "one"))}}
        results = self.run_job(
            entries,
            [
                {"rule": "r-1", "check": "sound-shimmer", "with": {}, "items": ["one"]},
                {"rule": "r-2", "check": "sound-dc-offset", "with": {"colour": 1}, "items": ["one"]},
                {"rule": "r-3", "check": "sound-near-silence", "with": {}, "items": ["one"]},
            ],
        )
        self.assertIn("not a check of KeepCool on sounds", results[0]["problem"])
        self.assertIn('"colour" is not a parameter', results[1]["problem"])
        self.assertEqual(list(results[2]["items"]), ["one"])

    def test_the_same_job_gives_the_same_answer_and_marks_carry_plain_numbers(self) -> None:
        entries = {"one": {"file": str(self.wav(np.clip(sine(440, 1, 3.0), -1, 1) + 0.1, "one"))}}
        requests = [{"rule": f"r-{n}", "check": name, "with": {}, "items": ["one"]} for n, name in enumerate(("sound-clipping", "sound-dc-offset", "sound-true-peak", "sound-edges"))]
        first, again = self.run_job(entries, requests), self.run_job(entries, requests)
        self.assertEqual(json.dumps(first), json.dumps(again))
        for result in first:
            for marks in result["items"].values():
                for mark in marks:
                    self.assertTrue(formats.measures_ok(mark["measures"]), mark)

    def test_a_job_that_is_not_one_is_refused(self) -> None:
        for job in ({}, {"sounds": [], "requests": []}, {"sounds": {}, "requests": "x"}):
            with self.subTest(job=job), self.assertRaises(ValueError):
                soundchecks.run(job)

    def test_it_runs_as_the_command_of_the_environment_says(self) -> None:
        job = self.root / "job.json"
        job.write_text(json.dumps({"sounds": {"one": {"file": str(self.wav(sine(440, 1, 0.0001), "one"))}}, "requests": [{"rule": "r-1", "check": "sound-near-silence", "with": {}, "items": ["one"]}]}), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "audiolab", "check", str(job)], cwd=PLUGIN, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertIn("nearly silent", answer["results"][0]["items"]["one"][0]["text"])
        bad = subprocess.run([sys.executable, "-m", "audiolab", "check", str(job.with_name("none.json"))], cwd=PLUGIN, capture_output=True, text=True, check=False)
        self.assertEqual(bad.returncode, 1)
        self.assertIn('"error"', bad.stdout)


class TheStarterOnes(Case):
    """The starter checks that are always on, with the thresholds of their rules, on sounds that a game has approved."""

    def starter(self, key: str, x: "np.ndarray | None" = None) -> "list[dict]":
        from keepcool import rules

        entry = next(one for one in rules.starter("en") if one["starter"] == key)
        return self.check(entry["acts"]["keepcool"], self.current if x is None else x, entry["acts"].get("with"))

    def passes(self, x: "np.ndarray") -> "list[str]":
        self.current = x
        return [key for key in ("sounds-clipping", "sounds-near-silence", "sounds-dc-offset", "sounds-long-silence") if self.starter(key)]

    def test_ordinary_sounds_are_not_marked(self) -> None:
        for name, x in (("hit", burst(1)), ("tone", faded(sine(440))), ("loud tone", sine(100, 1, 1.0)), ("quiet ambience", noise(2.0, 4, 0.01)), ("pause of two seconds", np.concatenate([sine(440, 0.5), quiet(2.0), sine(440, 0.5)]))):
            with self.subTest(sound=name):
                self.assertEqual(self.passes(x), [])

    def test_evident_defects_are_marked(self) -> None:
        self.assertEqual(self.passes(flat_top(0.010)), ["sounds-clipping"])
        self.assertEqual(self.passes(quiet(1)), ["sounds-near-silence", "sounds-long-silence"])
        self.assertEqual(self.passes(sine(440, 1, 0.3) + 0.2), ["sounds-dc-offset"])
        self.assertEqual(self.passes(np.concatenate([sine(440, 0.5), quiet(6.0), sine(440, 0.5)])), ["sounds-long-silence"])
