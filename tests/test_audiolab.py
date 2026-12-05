"""The audio program itself: sounds made here from known signals, measured and copied, with what is exact checked exactly.

These need NumPy, SciPy, soundfile and pyloudnorm, so they are skipped where those are not installed (the program runs in its own
environment; see keepcool/audio.py). Signals are made in the tests, so what the right answer is can be said without a recording.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
    import soundfile
    from audiolab import listening, measures, pitch, reading, settings
    from audiolab.errors import JobError, SoundProblem

    LIBRARIES = True
except ImportError:  # pragma: no cover
    LIBRARIES = False  # not raised as a skip of the whole file: "python -m unittest tests.test_audiolab" would call that a failure

needs_libraries = unittest.skipUnless(LIBRARIES, "NumPy, SciPy, soundfile and pyloudnorm are not installed here")

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
RATE = 48000
MP3 = LIBRARIES and bool(soundfile.check_format("MP3", "MPEG_LAYER_III"))


def sine(frequency: float, seconds: float = 1.0, amplitude: float = 1.0, rate: int = RATE, phase: float = 0.0) -> np.ndarray:
    return amplitude * np.sin(2 * np.pi * frequency * np.arange(int(round(seconds * rate))) / rate + phase)


def column(x: np.ndarray) -> np.ndarray:
    return x.reshape(-1, 1)


def silence(seconds: float, rate: int = RATE) -> np.ndarray:
    return np.zeros(int(round(seconds * rate)))


def db(value: float) -> float:
    return 20 * math.log10(value)


@needs_libraries
class Case(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.defaults = settings.resolve(None)

    def wav(self, x: np.ndarray, name: str = "sound.wav", rate: int = RATE, subtype: str = "FLOAT") -> Path:
        path = self.root / name
        soundfile.write(str(path), x, rate, subtype=subtype, format="OGG" if path.suffix == ".ogg" else None)
        return path

    def measure(self, x: np.ndarray, rate: int = RATE, pitch_too: bool = False, **changed: float) -> dict:
        return measures.measure_data(column(x) if x.ndim == 1 else x, rate, settings.resolve(changed), pitch_too)

    def listen(self, files: "list[Path]", out: "Path | None" = None, **changed: object) -> "list[dict]":
        entries = [{"name": path.stem, "file": str(path)} for path in files]
        return listening.copy_all(entries, out or self.root / "copies", settings.resolve(changed))

    @staticmethod
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()


@needs_libraries
class TheSettings(unittest.TestCase):
    def test_every_setting_has_a_default_inside_its_range_and_a_meaning(self) -> None:
        listed = settings.defaults()["settings"]
        self.assertEqual(sorted(listed), sorted(settings.SETTINGS))
        for name, item in listed.items():
            self.assertLessEqual(item["min"], item["default"], name)
            self.assertLessEqual(item["default"], item["max"], name)
            self.assertGreater(len(item["meaning"]), 20, name)
        self.assertEqual(settings.resolve(None)["target_lufs"], -18.0)
        self.assertEqual(settings.resolve({"target_lufs": -16})["target_lufs"], -16.0)

    def test_what_is_not_a_setting_or_is_out_of_range_is_refused(self) -> None:
        for bad in ({"loudnes": 1}, {"target_lufs": "loud"}, {"target_lufs": 5}, {"clip_threshold": True}, {"format": "ogg"}, {"pitch_min_hz": 500, "pitch_max_hz": 400}, {"loudness_min_s": 0.1}):
            with self.assertRaises(JobError, msg=str(bad)):
                settings.resolve(bad)
        with self.assertRaises(JobError):
            settings.resolve([1])


class Reading(Case):
    def check_read(self, path: Path, duration: float = 1.0, channels: int = 1, rate: int = RATE) -> dict:
        found = measures.measure_all([{"name": path.name, "file": str(path)}], self.defaults)[0]
        self.assertTrue(found["ok"], found)
        self.assertAlmostEqual(found["duration_s"], duration, delta=0.06)
        self.assertEqual((found["channels"], found["sample_rate"]), (channels, rate))
        self.assertAlmostEqual(found["active_rms_dbfs"], db(0.5 / math.sqrt(2)) + 3.01 * (channels - 1), delta=1.0)  # the powers of the channels add
        return found

    def test_wav_flac_and_vorbis_are_read(self) -> None:
        x = sine(440, amplitude=0.5)
        for name, kwargs in (("a.wav", {"subtype": "PCM_16"}), ("b.flac", {"subtype": "PCM_16"}), ("c.ogg", {"subtype": "VORBIS"})):
            self.check_read(self.wav(x, name, **kwargs))

    def test_opus_is_read(self) -> None:
        if not soundfile.check_format("OGG", "OPUS"):
            self.skipTest("this libsndfile has no Opus")
        self.check_read(self.wav(sine(440, amplitude=0.5), "d.ogg", subtype="OPUS"))

    def test_mp3_is_read(self) -> None:
        if not MP3:
            self.skipTest("this libsndfile has no MP3")
        self.check_read(self.wav(sine(440, amplitude=0.5), "e.mp3", subtype="MPEG_LAYER_III"))

    def test_stereo_and_other_rates_are_read(self) -> None:
        for rate in (8000, 22050, 44100, 96000):
            stereo = np.stack([sine(300, 1.0, 0.5, rate), sine(500, 1.0, 0.5, rate)], axis=1)
            self.check_read(self.wav(stereo, f"s{rate}.wav", rate), channels=2, rate=rate)

    def test_a_file_that_cannot_be_read_is_its_own_problem_and_the_others_go_on(self) -> None:
        good = self.wav(sine(440, amplitude=0.5), "good.wav")
        text = self.root / "words.wav"
        text.write_text("this is not sound")
        empty = self.wav(np.zeros(0), "empty.wav")
        many = self.wav(np.zeros((4800, 3)), "three.wav")
        cut = self.root / "cut.flac"
        soundfile.write(str(cut), sine(440), RATE, subtype="PCM_16")
        cut.write_bytes(cut.read_bytes()[:60])
        files = [{"name": path.name, "file": str(path)} for path in (text, good, empty, many, cut, self.root / "missing.wav")]
        found = measures.measure_all(files, self.defaults)
        self.assertEqual([item["name"] for item in found], [item["name"] for item in files])  # in order
        self.assertEqual([item["ok"] for item in found], [False, True, False, False, False, False])
        self.assertIn("not a sound", found[0]["problem"])
        self.assertIn("no sound", found[2]["problem"])
        self.assertIn("3 channels", found[3]["problem"])
        self.assertIn("no such file", found[5]["problem"])
        self.assertNotIn("loudness_lufs", found[0])

    def test_a_file_longer_than_the_limit_is_refused_before_it_is_read(self) -> None:
        path = self.wav(sine(440, 3.0), "long.wav", 8000)
        with self.assertRaises(SoundProblem) as caught:
            reading.read(path, settings.resolve({"max_seconds": 1}))
        self.assertIn("more than the 1 s", str(caught.exception))

    def test_values_that_are_not_numbers_are_refused(self) -> None:
        x = sine(440, 0.1)
        x[10] = float("nan")
        with self.assertRaises(SoundProblem):
            reading.read(self.wav(x, "nan.wav"), self.defaults)


class Loudness(Case):
    def test_a_full_scale_997_hz_sine_in_one_channel_reads_minus_3_lufs(self) -> None:
        found = self.measure(sine(997, 2.0))
        self.assertAlmostEqual(found["loudness_lufs"], -3.01, delta=0.1)
        self.assertAlmostEqual(found["active_rms_dbfs"], -3.01, delta=0.01)

    def test_the_level_follows_the_amplitude_exactly(self) -> None:
        for amplitude in (0.5, 0.1, 0.01):
            found = self.measure(sine(997, 2.0, amplitude))
            self.assertAlmostEqual(found["loudness_lufs"], -3.01 + db(amplitude), delta=0.1)
            self.assertAlmostEqual(found["active_rms_dbfs"], -3.0103 + db(amplitude), delta=0.01)
            self.assertAlmostEqual(found["sample_peak_dbfs"], db(amplitude), delta=0.01)

    def test_two_equal_channels_are_3_lu_louder_than_one(self) -> None:
        one = self.measure(sine(997, 2.0, 0.5))["loudness_lufs"]
        both = self.measure(np.stack([sine(997, 2.0, 0.5)] * 2, axis=1))["loudness_lufs"]
        self.assertAlmostEqual(both - one, 3.01, delta=0.05)

    def test_a_sound_under_four_tenths_of_a_second_has_no_loudness_and_has_active_rms(self) -> None:
        found = self.measure(sine(997, 0.3, 0.5))
        self.assertIsNone(found["loudness_lufs"])
        self.assertIn("not defined", found["loudness_note"])
        self.assertAlmostEqual(found["active_rms_dbfs"], -9.03, delta=0.05)
        defined = self.measure(sine(997, 0.5, 0.5))
        self.assertIsNotNone(defined["loudness_lufs"])
        self.assertIsNone(defined["loudness_note"])

    def test_the_minimum_length_can_be_raised(self) -> None:
        self.assertIsNone(self.measure(sine(997, 1.0), loudness_min_s=2.0)["loudness_lufs"])

    def test_the_active_rms_leaves_out_what_is_30_db_under_the_loudest_frame(self) -> None:
        loud = sine(997, 1.0, 0.5)
        quiet = sine(997, 1.0, 0.5 * 10 ** (-50 / 20))  # 50 dB down: not active
        near = sine(997, 1.0, 0.5 * 10 ** (-20 / 20))  # 20 dB down: active
        self.assertAlmostEqual(self.measure(np.concatenate([loud, quiet]))["active_rms_dbfs"], -9.03, delta=0.02)
        mixed = self.measure(np.concatenate([loud, near]))["active_rms_dbfs"]
        self.assertAlmostEqual(mixed, 10 * math.log10((0.125 + 0.125 * 0.01) / 2), delta=0.05)
        self.assertAlmostEqual(self.measure(np.concatenate([loud, quiet]), active_range_db=60)["active_rms_dbfs"], 10 * math.log10((0.125 + 0.125 * 1e-5) / 2), delta=0.05)

    def test_digital_silence_has_no_levels_and_the_answer_is_still_json(self) -> None:
        found = self.measure(silence(1.0))
        for key in ("loudness_lufs", "active_rms_dbfs", "sample_peak_dbfs", "true_peak_dbfs"):
            self.assertIsNone(found[key], key)
        self.assertTrue(found["silence"]["all_silent"])
        json.dumps(found, allow_nan=False)


class Peaks(Case):
    def test_an_inter_sample_peak_shows_in_the_true_peak_and_not_in_the_sample_peak(self) -> None:
        x = sine(RATE / 4, 1.0, 1.0, phase=math.pi / 4)  # every sample is +-0.707, the wave between them reaches 1.0
        found = self.measure(x)
        self.assertAlmostEqual(found["sample_peak_dbfs"], db(math.sqrt(0.5)), delta=0.01)
        self.assertGreater(found["true_peak_dbfs"], found["sample_peak_dbfs"] + 2.5)
        self.assertAlmostEqual(found["true_peak_dbfs"], 0.0, delta=0.3)

    def test_the_true_peak_is_never_under_the_sample_peak(self) -> None:
        x = np.random.default_rng(3).uniform(-0.8, 0.8, 5000)
        found = self.measure(x)
        self.assertGreaterEqual(found["true_peak_dbfs"], found["sample_peak_dbfs"])

    def test_a_long_sound_is_oversampled_in_pieces_without_a_seam(self) -> None:
        x = np.random.default_rng(4).uniform(-0.9, 0.9, 20000)
        whole = measures.true_peak(column(x))
        with mock.patch.object(measures, "_CHUNK", 1000):  # twenty seams
            pieces = measures.true_peak(column(x))
        self.assertAlmostEqual(pieces, whole, places=9)


class Offset(Case):
    def test_dc_offset_is_the_mean_and_keeps_its_sign(self) -> None:
        found = self.measure(sine(440, 1.0, 0.3) + 0.1)["dc_offset"]
        self.assertAlmostEqual(found["offset"], 0.1, delta=1e-4)
        found = self.measure(sine(440, 1.0, 0.3) - 0.05)["dc_offset"]
        self.assertAlmostEqual(found["offset"], -0.05, delta=1e-4)

    def test_of_two_channels_the_offset_is_the_one_furthest_from_zero(self) -> None:
        stereo = np.stack([sine(440, 1.0, 0.3) + 0.02, sine(440, 1.0, 0.3) - 0.08], axis=1)
        found = self.measure(stereo)["dc_offset"]
        self.assertAlmostEqual(found["offset"], -0.08, delta=1e-4)
        self.assertAlmostEqual(found["by_channel"][0], 0.02, delta=1e-4)

    def test_a_clean_sound_has_none_and_does_not_say_minus_zero(self) -> None:
        text = json.dumps(self.measure(sine(440, 1.0, 0.3))["dc_offset"])
        self.assertNotIn("-0.0", text)


class Silences(Case):
    def test_head_tail_and_inner_silences_have_the_right_lengths(self) -> None:
        x = np.concatenate([silence(0.3), sine(440, 1.0, 0.5), silence(0.5), sine(440, 1.0, 0.5), silence(0.7)])
        found = self.measure(x)["silence"]
        self.assertFalse(found["all_silent"])
        self.assertAlmostEqual(found["head_s"], 0.3, places=4)
        self.assertAlmostEqual(found["tail_s"], 0.7, places=4)
        self.assertEqual(len(found["inner"]), 1)
        self.assertAlmostEqual(found["inner"][0]["start_s"], 1.3, delta=0.001)
        self.assertAlmostEqual(found["inner"][0]["length_s"], 0.5, delta=0.001)

    def test_a_gap_shorter_than_the_minimum_is_not_a_silence_and_the_minimum_can_change(self) -> None:
        x = np.concatenate([sine(440, 0.5, 0.5), silence(0.05), sine(440, 0.5, 0.5)])
        self.assertEqual(self.measure(x)["silence"]["inner"], [])
        found = self.measure(x, silence_min_ms=20)["silence"]
        self.assertEqual(len(found["inner"]), 1)
        self.assertAlmostEqual(found["inner"][0]["length_s"], 0.05, delta=0.002)

    def test_a_sound_without_gaps_has_no_silence_even_across_its_zero_crossings(self) -> None:
        found = self.measure(sine(50, 2.0, 0.5))["silence"]
        self.assertEqual((found["head_s"], found["tail_s"], found["inner"]), (0.0, 0.0, []))

    def test_the_threshold_decides_what_is_quiet(self) -> None:
        x = np.concatenate([sine(440, 0.5, 0.5), sine(440, 0.5, 0.001)])  # the second half is at -60 dBFS
        self.assertEqual(self.measure(x, silence_threshold_db=-50)["silence"]["tail_s"], 0.5)
        self.assertEqual(self.measure(x, silence_threshold_db=-70)["silence"]["tail_s"], 0.0)

    def test_a_sound_that_is_all_zeros_is_silent_however_short(self) -> None:
        found = self.measure(silence(0.05))["silence"]  # under silence_min_ms
        self.assertTrue(found["all_silent"])
        self.assertEqual(found["head_s"], 0.05)

    def test_a_silent_sound_is_all_head(self) -> None:
        found = self.measure(silence(1.0))["silence"]
        self.assertTrue(found["all_silent"])
        self.assertEqual((found["head_s"], found["tail_s"], found["inner"]), (1.0, 0.0, []))

    def test_the_loudest_channel_keeps_a_sound_from_being_silent(self) -> None:
        stereo = np.stack([silence(1.0), sine(440, 1.0, 0.5)], axis=1)
        self.assertFalse(self.measure(stereo)["silence"]["all_silent"])


class Clipping(Case):
    def test_full_scale_is_the_files_own(self) -> None:
        x = sine(440, 0.5, 0.5)
        x[100:105] = 1.0  # written to a file, 1.0 becomes the top step of the subtype
        for name, subtype in (("c8.wav", "PCM_U8"), ("c16.wav", "PCM_16")):
            found = measures.measure_all([{"name": name, "file": str(self.wav(x, name, subtype=subtype))}], self.defaults)[0]
            self.assertEqual(found["clipping"]["longest_run_samples"], 5, name)

    def test_the_longest_run_of_consecutive_clipped_samples_is_counted(self) -> None:
        x = sine(440, 0.5, 0.5)
        x[100:105] = 1.0
        x[300:303] = -1.0
        x[500] = 1.0
        found = self.measure(x)["clipping"]
        self.assertEqual(found["longest_run_samples"], 5)
        self.assertEqual(found["clipped_samples"], 9)
        self.assertAlmostEqual(found["longest_run_ms"], 5 * 1000 / RATE, places=3)

    def test_a_run_of_either_sign_is_counted_apart_from_the_run_of_one_sign(self) -> None:
        x = sine(440, 0.5, 0.5)
        x[100:104] = [1.0, -1.0, 1.0, -1.0]
        found = self.measure(x)["clipping"]
        self.assertEqual((found["longest_run_samples"], found["longest_run_any_sign_samples"]), (1, 4))
        self.assertAlmostEqual(found["longest_run_any_sign_ms"], 4 * 1000 / RATE, places=3)

    def test_a_clean_sound_has_none(self) -> None:
        found = self.measure(sine(440, 0.5, 0.5))["clipping"]
        self.assertEqual((found["clipped_samples"], found["longest_run_samples"]), (0, 0))

    def test_the_threshold_decides_and_runs_do_not_join_across_channels(self) -> None:
        x = sine(440, 0.2, 0.5)
        x[10:14] = 0.95
        self.assertEqual(self.measure(x)["clipping"]["longest_run_samples"], 0)
        self.assertEqual(self.measure(x, clip_threshold=0.9)["clipping"]["longest_run_samples"], 4)
        stereo = np.zeros((100, 2))
        stereo[10:13, 0] = 1.0
        stereo[13:16, 1] = 1.0  # side by side in time, but in two channels
        self.assertEqual(measures.clipping(stereo, RATE, self.defaults)["longest_run_samples"], 3)

    def test_a_sound_clipped_from_start_to_end_is_one_run(self) -> None:
        self.assertEqual(measures.clipping(np.ones((50, 1)), RATE, self.defaults)["longest_run_samples"], 50)


class Pitch(Case):
    def semitones(self, found: float, wanted: float) -> float:
        return abs(12 * math.log2(found / wanted))

    def test_a_sine_is_found_within_a_tenth_of_a_semitone_and_is_all_voiced(self) -> None:
        for frequency in (82.4, 110, 220, 440, 880):
            found = self.measure(sine(frequency, 1.0, 0.5), pitch_too=True)["pitch"]
            self.assertLess(self.semitones(found["f0_median_hz"], frequency), 0.1, frequency)
            self.assertLess(self.semitones(found["f0_p10_hz"], frequency), 0.1, frequency)
            self.assertLess(self.semitones(found["f0_p90_hz"], frequency), 0.1, frequency)
            self.assertGreater(found["voiced_fraction"], 0.95, frequency)

    def test_other_sample_rates_give_the_same_pitch(self) -> None:
        for rate in (16000, 22050, 44100, 96000):
            found = pitch.fundamental(sine(330, 1.0, 0.5, rate), rate, self.defaults)
            self.assertLess(self.semitones(found["f0_median_hz"], 330), 0.1, rate)

    def test_a_note_with_harmonics_is_not_found_an_octave_off(self) -> None:
        t = np.arange(RATE) / RATE
        saw = sum(np.sin(2 * np.pi * 200 * k * t) / k for k in range(1, 12)) * 0.3
        found = pitch.fundamental(saw, RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], 200), 0.1)

    def test_noise_is_mostly_not_voiced(self) -> None:
        noise = np.random.default_rng(7).standard_normal(RATE) * 0.1
        found = self.measure(noise, pitch_too=True)["pitch"]
        self.assertLess(found["voiced_fraction"], 0.15)

    def test_silence_round_a_note_does_not_lower_the_voiced_fraction(self) -> None:
        x = np.concatenate([silence(0.5), sine(220, 1.0, 0.5), silence(0.5)])
        found = pitch.fundamental(x, RATE, self.defaults)
        self.assertGreater(found["voiced_fraction"], 0.95)
        self.assertLess(found["frames_active"], 120)

    def test_a_sine_that_slides_has_a_spread(self) -> None:
        t = np.arange(2 * RATE) / RATE
        slide = 0.5 * np.sin(2 * np.pi * (200 * t + 50 * t * t))  # 200 Hz up to 400 Hz
        found = pitch.fundamental(slide, RATE, self.defaults)
        self.assertGreater(found["f0_p90_hz"] / found["f0_p10_hz"], 1.5)
        self.assertGreater(found["f0_median_hz"], 250)
        self.assertLess(found["f0_median_hz"], 350)

    def test_the_threshold_of_voicing_is_a_setting(self) -> None:
        noise = np.random.default_rng(7).standard_normal(RATE) * 0.1
        loose = pitch.fundamental(noise, RATE, settings.resolve({"yin_threshold": 0.9}))
        self.assertGreater(loose["voiced_fraction"], pitch.fundamental(noise, RATE, self.defaults)["voiced_fraction"] + 0.3)

    def test_a_tone_above_the_highest_pitch_is_not_voiced_and_not_an_octave_down(self) -> None:
        found = pitch.fundamental(sine(1700, 1.0, 0.5), RATE, self.defaults)
        self.assertLess(found["voiced_fraction"], 0.1)

    def test_the_range_is_a_setting(self) -> None:
        found = pitch.fundamental(sine(300, 1.0, 0.5), RATE, settings.resolve({"pitch_min_hz": 400, "pitch_max_hz": 1000}))
        self.assertFalse(found["f0_median_hz"] is not None and self.semitones(found["f0_median_hz"], 300) < 1)

    def test_a_sound_shorter_than_two_periods_of_the_lowest_pitch_has_no_pitch_and_pitch_is_off_unless_asked(self) -> None:
        found = pitch.fundamental(sine(440, 0.02, 0.5), RATE, self.defaults)
        self.assertEqual((found["frames_active"], found["voiced_fraction"], found["f0_median_hz"]), (0, None, None))
        self.assertNotIn("pitch", self.measure(sine(440, 1.0, 0.5)))

    @staticmethod
    def voice(f0: np.ndarray, rate: int = RATE, formant: float = 500.0, seed: int = 1) -> np.ndarray:
        """A made voice: a pulse train following f0 (one value per sample), its harmonics falling as 1/k and raised round a formant, and a
        little breath noise. What its pitch is, is known."""
        phase = 2 * np.pi * np.cumsum(f0) / rate
        x = np.zeros(len(f0))
        for k in range(1, 40):
            near = np.exp(-(((k * f0) - formant) / 150.0) ** 2)
            x += np.where(k * f0 < rate / 2.2, (1.0 + 3.0 * near) / k, 0.0) * np.sin(k * phase)
        x += 0.02 * np.random.default_rng(seed).standard_normal(len(f0))
        return 0.3 * x / np.max(np.abs(x))

    def test_a_tone_with_vibrato_keeps_its_median_and_shows_its_swing(self) -> None:
        t = np.arange(2 * RATE) / RATE
        f0 = 220.0 * 2 ** (0.5 * np.sin(2 * np.pi * 5.5 * t) / 12)  # half a semitone either way, 5.5 times a second
        found = pitch.fundamental(0.5 * np.sin(2 * np.pi * np.cumsum(f0) / RATE), RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], 220), 0.1)
        for edge in (found["f0_p10_hz"], found["f0_p90_hz"]):
            self.assertGreater(self.semitones(edge, 220), 0.2)
            self.assertLess(self.semitones(edge, 220), 0.55)
        self.assertGreater(found["voiced_fraction"], 0.95)

    def test_a_low_voice_round_80_hz_is_found_where_it_is(self) -> None:
        f0 = np.linspace(90.0, 76.0, 2 * RATE)  # a creature voice falling from 90 to 76 Hz, with a strong formant at 500 Hz
        found = pitch.fundamental(self.voice(f0), RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], float(np.median(f0))), 0.15)
        self.assertLess(self.semitones(found["f0_p10_hz"], float(np.percentile(f0, 10))), 0.25)
        self.assertLess(self.semitones(found["f0_p90_hz"], float(np.percentile(f0, 90))), 0.25)
        self.assertGreater(found["voiced_fraction"], 0.9)

    def test_a_voice_that_creaks_under_50_hz_is_followed_there(self) -> None:
        f0 = np.concatenate([np.full(RATE, 80.0), np.linspace(80.0, 44.0, RATE)])
        found = pitch.fundamental(self.voice(f0), RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], float(np.median(f0))), 0.25)
        self.assertLess(self.semitones(found["f0_p10_hz"], float(np.percentile(f0, 10))), 0.5)

    def test_a_strong_second_harmonic_is_not_taken_for_the_pitch(self) -> None:
        for fundamental in (110.0, 150.0, 220.0):
            t = np.arange(RATE) / RATE
            x = 0.1 * np.sin(2 * np.pi * fundamental * t) + 0.4 * np.sin(2 * np.pi * 2 * fundamental * t) + 0.1 * np.sin(2 * np.pi * 3 * fundamental * t)
            found = pitch.fundamental(x, RATE, self.defaults)
            self.assertLess(self.semitones(found["f0_median_hz"], fundamental), 0.1, fundamental)

    def test_short_voiced_parts_in_silence_are_found(self) -> None:
        note = sine(150, 0.12, 0.5) * np.hanning(int(0.12 * RATE)) ** 0.25
        x = np.concatenate([silence(0.3), note, silence(0.4), note, silence(0.4), note, silence(0.3)])
        found = pitch.fundamental(x, RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], 150), 0.1)
        self.assertGreater(found["voiced_fraction"], 0.8)
        self.assertGreaterEqual(found["frames_voiced"], 30)

    def test_tones_above_the_band_are_not_found_an_octave_down(self) -> None:
        for frequency in (1050, 1300, 1700, 2500):
            found = pitch.fundamental(sine(frequency, 1.0, 0.5), RATE, self.defaults)
            self.assertEqual(found["frames_voiced"], 0, frequency)

    def test_a_tone_just_above_the_band_is_not_held_at_its_edge(self) -> None:
        for rate in (RATE, 8000):
            for frequency in (1010, 1030, 1050):
                found = pitch.fundamental(sine(frequency, 1.0, 0.5, rate), rate, self.defaults)
                self.assertEqual(found["frames_voiced"], 0, (rate, frequency))
            just_under = pitch.fundamental(sine(990, 1.0, 0.5, rate), rate, self.defaults)
            self.assertLess(self.semitones(just_under["f0_median_hz"], 990), 0.15, rate)
            self.assertGreater(just_under["voiced_fraction"], 0.95, rate)

    def test_a_wider_band_does_not_make_more_frames_voiced(self) -> None:
        t = np.arange(RATE) / RATE
        breathy = 0.2 * np.sin(2 * np.pi * 180 * t) + 0.15 * np.random.default_rng(3).standard_normal(RATE)
        usual = pitch.fundamental(breathy, RATE, self.defaults)
        wide = pitch.fundamental(breathy, RATE, settings.resolve({"pitch_min_hz": 20, "pitch_max_hz": 2000}))  # up to 2000 Hz the search runs at the same reduced rate
        self.assertLess(abs(usual["voiced_fraction"] - wide["voiced_fraction"]), 0.05)
        self.assertLess(self.semitones(usual["f0_median_hz"], wide["f0_median_hz"]), 0.05)

    def test_low_tones_are_found_without_the_pull_of_the_frame_end(self) -> None:
        for frequency in (41.0, 55.0, 82.4, 110.0):
            found = pitch.fundamental(sine(frequency, 1.0, 0.5), RATE, self.defaults)
            self.assertLess(self.semitones(found["f0_median_hz"], frequency), 0.02, frequency)

    def test_a_tone_that_sinks_into_noise_is_followed_while_it_is_there(self) -> None:
        t = np.arange(2 * RATE) / RATE
        sinking = 0.2 * np.sin(2 * np.pi * 200 * t) + np.linspace(0.0, 0.5, 2 * RATE) * np.random.default_rng(3).standard_normal(2 * RATE)
        found = pitch.fundamental(sinking, RATE, self.defaults)
        self.assertGreater(found["voiced_fraction"], 0.45)  # the weak frames after the clear ones are carried by the path (0.33 without it)
        self.assertLess(self.semitones(found["f0_median_hz"], 200), 0.1)

    def test_what_the_candidates_leave_is_shared_the_same_whatever_the_band(self) -> None:
        """A frame is voiced when its candidate is likelier than what is left, spread as over four octaves of bins: a wider band, with more
        bins, must not tip it. The candidates are put in by hand, the same in every frame."""
        def steady(probability: float):  # type: ignore[no-untyped-def]
            def candidates(values, overlap, shortest, longest, weights, lowest, highest, reduced, bins):  # type: ignore[no-untyped-def]
                count = len(values)
                where = np.full(count, int(round(12 * pitch.BINS_PER_SEMITONE * math.log2(200 / lowest))))
                return np.arange(count), where, np.full(count, probability), np.full(count, 200.0), np.ones(count)
            return candidates
        # The share left is 1/480 of what is not voiced, and an unvoiced path may stay at an end of the band, where staying is about twice as
        # likely: a candidate the same in every frame needs about 0.004 to be voiced. With 1/798 (the bins of the band from 20 to 2000 Hz)
        # about 0.0024 would do.
        for probability, voiced in ((0.003, False), (0.01, True)):
            for band in ({}, {"pitch_min_hz": 20, "pitch_max_hz": 2000}):
                with mock.patch.object(pitch, "_candidates", steady(probability)):
                    found = pitch.fundamental(sine(200, 1.0, 0.5), RATE, settings.resolve(band))
                self.assertEqual(found["frames_voiced"] > 0, voiced, (probability, band))

    def test_white_noise_has_no_voiced_frame(self) -> None:
        for seed in range(3):
            noise = np.random.default_rng(seed).standard_normal(RATE) * 0.1
            self.assertEqual(pitch.fundamental(noise, RATE, self.defaults)["frames_voiced"], 0, seed)

    def test_a_frame_always_holds_two_periods_of_the_lowest_pitch(self) -> None:
        found = pitch.fundamental(sine(30, 2.0, 0.5), RATE, settings.resolve({"pitch_min_hz": 20, "pitch_frame_ms": 20}))
        self.assertLess(self.semitones(found["f0_median_hz"], 30), 0.1)

    def test_a_longer_frame_is_a_setting_and_smooths_a_fast_vibrato(self) -> None:
        t = np.arange(2 * RATE) / RATE
        f0 = 220.0 * 2 ** (np.sin(2 * np.pi * 8 * t) / 12)  # a semitone either way, 8 times a second
        tone = 0.5 * np.sin(2 * np.pi * np.cumsum(f0) / RATE)
        usual = pitch.fundamental(tone, RATE, self.defaults)
        long = pitch.fundamental(tone, RATE, settings.resolve({"pitch_frame_ms": 250}))  # two cycles of the vibrato in a frame
        self.assertGreater(self.semitones(usual["f0_p90_hz"], usual["f0_p10_hz"]), 0.6)
        self.assertLess(self.semitones(long["f0_p90_hz"], long["f0_p10_hz"]), 0.2)
        for found in (usual, long):
            self.assertLess(self.semitones(found["f0_median_hz"], 220), 0.1)

    def test_a_tone_shorter_than_a_frame_is_found(self) -> None:
        for frequency in (150, 440, 880):  # 60 ms, a short blip, under the 85 ms of a frame
            found = pitch.fundamental(sine(frequency, 0.06, 0.5), RATE, self.defaults)
            self.assertLess(self.semitones(found["f0_median_hz"], frequency), 0.15, frequency)
            self.assertEqual(found["voiced_fraction"], 1.0, frequency)

    def test_a_hum_far_under_a_voice_is_not_its_pitch(self) -> None:
        voice = np.concatenate([sine(200, 1.0, 0.5), silence(2.0)])
        t = np.arange(len(voice)) / RATE
        for under in (36, 55):  # dB under the voice, out of the active range: the path runs through it, the pitch must not
            hum = np.where(t >= 1.0, 0.5 * 10 ** (-under / 20) * np.sin(2 * np.pi * 50 * t), 0.0)
            found = pitch.fundamental(voice + hum, RATE, self.defaults)
            self.assertLess(self.semitones(found["f0_median_hz"], 200), 0.1, under)
            self.assertLess(self.semitones(found["f0_p10_hz"], 200), 0.1, under)
            self.assertLessEqual(found["frames_voiced"], found["frames_active"], under)
            self.assertEqual(found["voiced_fraction"], round(found["frames_voiced"] / found["frames_active"], 4), under)

    def test_a_sound_with_no_active_frame_has_no_pitch(self) -> None:
        found = pitch.fundamental(sine(220, 1.0, 1e-7), RATE, self.defaults)  # under silence_threshold_db
        self.assertEqual(found, {"f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "voiced_fraction": None, "frames_active": 0, "frames_voiced": 0})

    def test_the_pitch_does_not_leap_an_octave_where_the_fundamental_fades_for_a_moment(self) -> None:
        t = np.arange(2 * RATE) / RATE
        gone = (t > 0.85) & (t < 1.15)
        x = 0.1 * np.where(gone, 0.0, 1.0) * np.sin(2 * np.pi * 150 * t) + 0.4 * np.sin(2 * np.pi * 300 * t)
        found = pitch.fundamental(x, RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_p90_hz"], 150), 0.1)  # a path free to leap would sit at 300 Hz for those 0.3 s
        self.assertGreater(found["voiced_fraction"], 0.95)

    def test_a_weak_subharmonic_does_not_halve_the_pitch(self) -> None:
        """Under a threshold the first trough is the likelier: a 200 Hz tone with a weak 100 Hz under it (cycles that alternate a little,
        as in a creak) stays at 200 Hz. With every trough alike it would be taken for 100 Hz, where the deeper trough is."""
        t = np.arange(2 * RATE) / RATE
        found = pitch.fundamental(0.5 * np.sin(2 * np.pi * 200 * t) + 0.08 * np.sin(2 * np.pi * 100 * t), RATE, self.defaults)
        self.assertLess(self.semitones(found["f0_median_hz"], 200), 0.1)


class Determinism(Case):
    def test_the_same_files_give_the_same_answer(self) -> None:
        noise = np.random.default_rng(5).standard_normal(RATE) * 0.2
        path = self.wav(noise, "noise.wav")
        files = [{"name": "noise", "file": str(path)}]
        first = json.dumps(measures.measure_all(files, self.defaults, True), sort_keys=True)
        second = json.dumps(measures.measure_all(files, self.defaults, True), sort_keys=True)
        self.assertEqual(first, second)

    def test_the_answer_is_the_same_whatever_the_order_of_the_files(self) -> None:
        a, b = self.wav(sine(440, 1.0, 0.5), "a.wav"), self.wav(sine(660, 1.0, 0.2), "b.wav")
        both = measures.measure_all([{"name": "a", "file": str(a)}, {"name": "b", "file": str(b)}], self.defaults)
        reverse = measures.measure_all([{"name": "b", "file": str(b)}, {"name": "a", "file": str(a)}], self.defaults)
        self.assertEqual(both, list(reversed(reverse)))


class ListeningCopies(Case):
    def read_back(self, item: dict) -> "tuple[np.ndarray, int]":
        data, rate, _ = reading.read(item["out_file"], self.defaults)
        return data, rate

    def test_copies_come_to_the_target_whatever_they_were(self) -> None:
        sources = [self.wav(sine(997, 2.0, amplitude), f"s{index}.wav") for index, amplitude in enumerate((0.01, 0.1, 0.5, 0.9))]
        for item in self.listen(sources):
            self.assertTrue(item["ok"], item)
            self.assertFalse(item["limited"])
            data, rate = self.read_back(item)
            self.assertAlmostEqual(measures.integrated_loudness(data, rate, self.defaults)[0], -18.0, delta=0.5)
            self.assertAlmostEqual(item["reached"]["level"], -18.0, delta=0.2)  # as written, MP3 included
            self.assertEqual(item["method"], "lufs")

    def test_a_copy_is_never_raised_past_the_ceiling_and_says_where_it_stopped(self) -> None:
        # Quiet in loudness and sharp in peak: a click on silence. To reach -18 LUFS it would have to go far over 0 dBFS.
        x = silence(2.0)
        x[24000] = 0.5
        x[24001] = -0.5
        x[24002] = 0.5
        peaky = self.wav(x, "click.wav")
        [item] = self.listen([peaky])
        self.assertTrue(item["ok"], item)
        self.assertTrue(item["limited"])
        data, rate = self.read_back(item)
        self.assertLessEqual(db(measures.true_peak(data)), -1.0 + 1e-6)
        self.assertLessEqual(item["reached"]["true_peak_dbfs"], -1.0 + 1e-6)
        self.assertLess(item["reached"]["level"], -18.0)  # it stopped short and says the level it reached (or it could not reach a level at all)
        self.assertTrue(any("stopped short" in note for note in item["notes"]))

    def test_the_ceiling_is_a_setting_and_holds_on_the_file_as_written(self) -> None:
        noise = np.clip(np.random.default_rng(2).standard_normal(RATE) * 0.35, -1, 1)
        path = self.wav(noise, "hot.wav")
        for ceiling in (-1.0, -3.0, -6.0):
            [item] = self.listen([path], self.root / f"c{ceiling}", target_lufs=-6.0, true_peak_ceiling_db=ceiling)
            data, _ = self.read_back(item)
            self.assertLessEqual(db(measures.true_peak(data)), ceiling + 1e-6, ceiling)
            self.assertTrue(item["limited"], ceiling)

    def test_an_encoder_that_overshoots_is_answered_with_less_gain_until_the_file_holds(self) -> None:
        real = listening._write
        calls = []

        def overshooting(target: Path, data: np.ndarray, rate: int, kind: str) -> None:
            calls.append(float(np.max(np.abs(data))))
            real(target, data * (1.5 if len(calls) == 1 else 1.0), rate, kind)  # the first file comes out 3.5 dB hotter than it was given

        noise = np.clip(np.random.default_rng(2).standard_normal(RATE) * 0.35, -1, 1)
        with mock.patch.object(listening, "_write", overshooting):
            [item] = self.listen([self.wav(noise, "hot2.wav")], target_lufs=-6.0)
        self.assertGreater(len(calls), 1)
        data, _ = self.read_back(item)
        self.assertLessEqual(db(measures.true_peak(data)), -1.0 + 1e-6)
        self.assertLess(calls[-1], calls[0])

    def test_a_copy_that_never_holds_is_a_problem_of_that_sound(self) -> None:
        real = listening._write
        always_full_scale = lambda target, data, rate, kind: real(target, data / np.max(np.abs(data)), rate, kind)  # noqa: E731
        with mock.patch.object(listening, "_write", always_full_scale):
            [item] = self.listen([self.wav(sine(997, 2.0, 0.3), "never.wav")], format="wav")
        self.assertFalse(item["ok"])
        self.assertIn("ceiling", item["problem"])

    def test_a_copy_never_lands_on_another_original_of_the_job(self) -> None:
        wav, mp3 = self.wav(sine(440, 1.0, 0.1), "hit.wav"), self.wav(sine(660, 1.0, 0.1), "hit.mp3", subtype="MPEG_LAYER_III") if MP3 else (None, None)
        if not MP3:
            self.skipTest("this libsndfile has no MP3")
        before = self.digest(mp3)
        found = self.listen([wav, mp3], self.root, format="mp3")
        self.assertEqual(self.digest(mp3), before)
        self.assertFalse(found[0]["ok"])
        self.assertIn("a sound of this job", found[0]["problem"])

    def test_a_file_that_this_program_did_not_make_is_not_written_over(self) -> None:
        kind = "mp3" if MP3 else "wav"
        stranger = self.root / "copies" / f"a.{kind}"
        stranger.parent.mkdir()
        stranger.write_bytes(b"somebody else's file")
        [item] = self.listen([self.wav(sine(440, 1.0, 0.1), "a.flac", subtype="PCM_16")], self.root / "copies")
        self.assertFalse(item["ok"])
        self.assertIn("not made by this program", item["problem"])
        self.assertEqual(stranger.read_bytes(), b"somebody else's file")

    def test_a_copy_of_its_own_is_replaced_by_the_next_run_unless_somebody_changed_it(self) -> None:
        path = self.wav(sine(440, 1.0, 0.1), "again.wav")
        [first] = self.listen([path])
        [second] = self.listen([path])
        self.assertTrue(second["ok"], second)
        Path(second["out_file"]).write_bytes(b"edited by hand")
        [third] = self.listen([path])
        self.assertFalse(third["ok"])
        self.assertEqual(Path(first["out_file"]).read_bytes(), b"edited by hand")

    def test_a_failed_copy_leaves_nothing_over_the_ceiling_and_keeps_the_earlier_one(self) -> None:
        path = self.wav(sine(997, 2.0, 0.3), "keep.wav")
        [good] = self.listen([path], format="wav")
        kept = Path(good["out_file"]).read_bytes()
        real = listening._write
        always_full_scale = lambda target, data, rate, kind: real(target, data / np.max(np.abs(data)), rate, kind)  # noqa: E731
        with mock.patch.object(listening, "_write", always_full_scale):
            [bad] = self.listen([path], format="wav")
        self.assertFalse(bad["ok"])
        self.assertEqual(Path(good["out_file"]).read_bytes(), kept)
        self.assertEqual(sorted(p.name for p in (self.root / "copies").iterdir() if p.name.startswith(".writing")), [])

    def test_a_copy_that_comes_out_silent_is_a_problem_of_that_sound(self) -> None:
        real = listening._write
        with mock.patch.object(listening, "_write", lambda target, data, rate, kind: real(target, data * 0.0, rate, kind)):
            [item] = self.listen([self.wav(sine(997, 2.0, 0.3), "mute.wav")], format="wav")
        self.assertFalse(item["ok"])
        self.assertIn("silent", item["problem"])

    def test_short_and_long_stereo_come_to_the_same_level_in_the_same_unit(self) -> None:
        both = lambda seconds: np.stack([sine(997, seconds, 0.05)] * 2, axis=1)  # noqa: E731
        [short, long] = self.listen([self.wav(both(0.3), "s.wav"), self.wav(both(2.0), "l.wav")], format="wav")
        short_data, long_data = self.read_back(short)[0], self.read_back(long)[0]
        rms = lambda data: measures.active_rms_db(data, RATE, self.defaults)  # noqa: E731
        self.assertAlmostEqual(rms(short_data), -18.0, delta=0.3)
        self.assertAlmostEqual(rms(short_data), rms(long_data), delta=0.5)

    def test_a_long_quiet_sound_says_the_true_reason_and_is_measured_the_same_way_after(self) -> None:
        [item] = self.listen([self.wav(sine(997, 3.0, 1e-4), "faint.wav")])  # -80 dBFS: under the absolute gate of BS.1770
        self.assertTrue(item["ok"], item)
        self.assertEqual(item["method"], "active-rms")
        notes = " ".join(item["notes"])
        self.assertNotIn("shorter", notes)
        self.assertIn("gate", notes)
        self.assertAlmostEqual(item["reached"]["level"], -18.0, delta=0.5)

    def test_a_loud_sound_is_brought_down(self) -> None:
        [item] = self.listen([self.wav(sine(997, 2.0, 1.0), "loud.wav")])
        self.assertLess(item["gain_db"], -10)
        self.assertFalse(item["limited"])

    def test_the_originals_are_never_touched(self) -> None:
        path = self.wav(sine(997, 2.0, 0.05), "orig.wav")
        before = (self.digest(path), path.stat().st_mtime_ns)
        [item] = self.listen([path])
        self.assertEqual((self.digest(path), path.stat().st_mtime_ns), before)
        self.assertNotEqual(Path(item["out_file"]), path)
        self.assertEqual(Path(item["out_file"]).parent, self.root / "copies")

    def test_a_copy_that_would_land_on_the_original_is_refused(self) -> None:
        path = self.wav(sine(997, 2.0, 0.05), "same.wav")
        before = self.digest(path)
        [item] = self.listen([path], self.root, format="wav")
        self.assertFalse(item["ok"])
        self.assertIn("a sound of this job", item["problem"])
        self.assertEqual(self.digest(path), before)

    def test_two_sounds_with_one_name_do_not_overwrite_each_other(self) -> None:
        a, b = self.wav(sine(440, 1.0, 0.2), "a.wav"), self.wav(sine(660, 1.0, 0.2), "b.wav")
        found = listening.copy_all([{"name": "same", "file": str(a)}, {"name": "same", "file": str(b)}], self.root / "copies", self.defaults)
        self.assertEqual([item["ok"] for item in found], [True, False])
        self.assertIn("must differ", found[1]["problem"])

    def test_a_name_cannot_lead_out_of_the_folder(self) -> None:
        [item] = listening.copy_all([{"name": "../../escape.wav", "file": str(self.wav(sine(440, 1.0, 0.2)))}], self.root / "copies", self.defaults)
        self.assertEqual(Path(item["out_file"]).parent, self.root / "copies")

    def test_a_short_sound_is_brought_to_the_target_by_its_active_rms(self) -> None:
        [item] = self.listen([self.wav(sine(997, 0.2, 0.05), "short.wav")])
        self.assertEqual(item["method"], "active-rms")
        self.assertAlmostEqual(item["reached"]["level"], -18.0, delta=0.5)
        self.assertTrue(any("BS.1770" in note for note in item["notes"]))

    def test_a_silent_sound_is_copied_as_it_is_and_says_so(self) -> None:
        [item] = self.listen([self.wav(silence(1.0), "none.wav")])
        self.assertTrue(item["ok"])
        self.assertEqual(item["gain_db"], 0.0)
        self.assertIn("silent", item["notes"][0])

    def test_the_format_is_mp3_if_it_can_be_written_else_wav_and_a_wav_can_be_asked_for(self) -> None:
        path = self.wav(sine(997, 2.0, 0.1), "f.wav")
        [auto] = self.listen([path], self.root / "auto")
        self.assertEqual(auto["format"], "mp3" if MP3 else "wav")
        self.assertTrue(auto["out_file"].endswith(auto["format"]))
        [wav] = self.listen([path], self.root / "wav", format="wav")
        self.assertEqual(wav["format"], "wav")
        self.assertEqual(soundfile.info(wav["out_file"]).format, "WAV")

    def test_a_rate_that_mp3_has_no_place_for_is_brought_to_48_khz(self) -> None:
        if not MP3:
            self.skipTest("this libsndfile has no MP3")
        [item] = self.listen([self.wav(sine(997, 2.0, 0.1, 96000), "hi.wav", 96000)], format="mp3")
        self.assertEqual(soundfile.info(item["out_file"]).samplerate, 48000)
        [wav] = self.listen([self.root / "hi.wav"], self.root / "w", format="wav")
        self.assertEqual(soundfile.info(wav["out_file"]).samplerate, 96000)

    def test_channels_are_kept(self) -> None:
        stereo = np.stack([sine(300, 2.0, 0.1), sine(500, 2.0, 0.1)], axis=1)
        [item] = self.listen([self.wav(stereo, "st.wav")])
        self.assertEqual(self.read_back(item)[0].shape[1], 2)

    def test_the_same_copy_is_the_same_bytes_twice(self) -> None:
        noise = np.random.default_rng(9).standard_normal(RATE) * 0.1
        path = self.wav(noise, "n.wav")
        for kind in ("wav", "mp3" if MP3 else "wav"):
            [first] = self.listen([path], self.root / f"one-{kind}", format=kind)
            [second] = self.listen([path], self.root / f"two-{kind}", format=kind)
            self.assertEqual(self.digest(Path(first["out_file"])), self.digest(Path(second["out_file"])), kind)

    def test_a_bad_file_does_not_stop_the_batch_and_no_half_written_file_is_left(self) -> None:
        bad = self.root / "bad.wav"
        bad.write_text("no")
        good = self.wav(sine(440, 1.0, 0.1), "good.wav")
        found = self.listen([bad, good])
        self.assertEqual([item["ok"] for item in found], [False, True])
        self.assertEqual(sorted(path.name for path in (self.root / "copies").iterdir()), [".keepcool-audio.json", Path(found[1]["out_file"]).name])

    def test_a_folder_that_cannot_be_made_is_a_problem_of_the_job(self) -> None:
        blocker = self.root / "file"
        blocker.write_text("x")
        with self.assertRaises(JobError):
            listening.copy_all([{"name": "a", "file": str(self.wav(sine(440)))}], blocker / "inside", self.defaults)

    def test_a_link_in_the_folder_of_the_copies_is_not_written_through(self) -> None:
        folder = self.root / "copies"
        folder.mkdir()
        target = self.root / "precious.txt"
        target.write_text("keep")
        try:
            (folder / "link.mp3" if MP3 else folder / "link.wav").symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("links cannot be made here")
        [item] = listening.copy_all([{"name": "link", "file": str(self.wav(sine(440, 1.0, 0.1)))}], folder, self.defaults)
        self.assertFalse(item["ok"])
        self.assertEqual(target.read_text(), "keep")


class TheProgram(Case):
    def run_program(self, *arguments: str) -> "tuple[int, dict]":
        done = subprocess.run([sys.executable, "-m", "audiolab", *arguments], cwd=PLUGIN, capture_output=True, text=True, timeout=300, check=False)
        return done.returncode, json.loads(done.stdout.strip().splitlines()[-1])

    def job(self, body: dict) -> str:
        path = self.root / "job.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        return str(path)

    def test_measure_answers_in_json_on_the_last_line(self) -> None:
        good = self.wav(sine(440, 1.0, 0.5), "good.wav")
        bad = self.root / "bad.wav"
        bad.write_text("no")
        code, answer = self.run_program("measure", self.job({"files": [{"file": str(good)}, str(bad)], "pitch": True}))
        self.assertEqual(code, 0)
        self.assertEqual([item["name"] for item in answer["results"]], ["good.wav", "bad.wav"])
        self.assertTrue(answer["results"][0]["ok"] and "pitch" in answer["results"][0])
        self.assertFalse(answer["results"][1]["ok"])

    def test_listen_writes_into_the_folder_of_the_job(self) -> None:
        good = self.wav(sine(440, 2.0, 0.5), "good.wav")
        code, answer = self.run_program("listen", self.job({"files": [{"name": "one", "file": str(good)}], "out": str(self.root / "out"), "settings": {"target_lufs": -20}}))
        self.assertEqual(code, 0)
        self.assertTrue(Path(answer["results"][0]["out_file"]).is_file())
        self.assertAlmostEqual(answer["results"][0]["reached"]["level"], -20.0, delta=0.5)

    def test_a_job_that_cannot_be_done_says_why_and_ends_with_1(self) -> None:
        good = self.wav(sine(440, 1.0, 0.5), "good.wav")
        for body in ({"files": [str(good)], "settings": {"nothing": 1}}, {"files": []}, {"files": [{"name": "x"}]}):
            code, answer = self.run_program("measure", self.job(body))
            self.assertEqual(code, 1, body)
            self.assertIn("error", answer)
        code, answer = self.run_program("listen", self.job({"files": [str(good)]}))
        self.assertEqual(code, 1)
        self.assertIn("out", answer["error"])

    def test_versions_and_defaults(self) -> None:
        code, answer = self.run_program("versions")
        self.assertEqual(code, 0)
        self.assertEqual(answer["mp3"], MP3)
        for name in ("python", "numpy", "scipy", "soundfile", "libsndfile", "pyloudnorm"):
            self.assertTrue(answer[name], name)
        code, answer = self.run_program("defaults")
        self.assertEqual(sorted(answer["settings"]), sorted(settings.SETTINGS))


if __name__ == "__main__":
    unittest.main()
