"""The export of sounds as the audio program does it: channels, sample rate, one gain under a ceiling, three formats, and bytes that do not depend on the process.

These need NumPy, SciPy, soundfile and pyloudnorm, so they are skipped where those are not installed (the program runs in its own environment; see
keepcool/audio.py). Signals are made in the tests, so what the right answer is can be said without a recording.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import numpy as np
    import soundfile
    from audiolab import exporting, measures, oggpages, settings
    from audiolab.errors import JobError

    LIBRARIES = True
except ImportError:  # pragma: no cover
    LIBRARIES = False

needs_libraries = unittest.skipUnless(LIBRARIES, "NumPy, SciPy, soundfile and pyloudnorm are not installed here")

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
RATE = 48000
MP3 = LIBRARIES and bool(soundfile.check_format("MP3", "MPEG_LAYER_III"))
VORBIS = LIBRARIES and bool(soundfile.check_format("OGG", "VORBIS"))


def sine(frequency: float, seconds: float = 1.0, amplitude: float = 1.0, rate: int = RATE) -> "np.ndarray":
    return amplitude * np.sin(2 * np.pi * frequency * np.arange(int(round(seconds * rate))) / rate)


def reference_crc(page: bytes) -> int:
    """The CRC of an Ogg page, worked out bit by bit as the specification says (not the table of the code that is tested)."""
    value = 0
    for byte in page:
        value ^= byte << 24
        for _ in range(8):
            value = ((value << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if value & 0x80000000 else (value << 1) & 0xFFFFFFFF
    return value


def pages_of(data: bytes) -> "list[dict]":
    """Every page of an Ogg file, with the serial number it says and whether its CRC is the right one."""
    found, at = [], 0
    while at < len(data):
        assert data[at : at + 4] == b"OggS", f"no page at {at}"
        count = data[at + 26]
        end = at + 27 + count + sum(data[at + 27 : at + 27 + count])
        stored = struct.unpack_from("<I", data, at + 22)[0]
        zeroed = data[at : at + 22] + bytes(4) + data[at + 26 : end]
        found.append({"serial": struct.unpack_from("<I", data, at + 14)[0], "crc_ok": reference_crc(zeroed[:22] + bytes(4) + zeroed[26:]) == stored, "sequence": struct.unpack_from("<I", data, at + 18)[0]})
        at = end
    return found


@needs_libraries
class Case(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        self.settings = settings.resolve(None)

    def sound(self, x: "np.ndarray", name: str = "a", rate: int = RATE, subtype: str = "FLOAT") -> Path:
        path = self.root / f"{name}.wav"
        soundfile.write(str(path), x, rate, subtype=subtype)
        return path

    def options(self, **changed: object) -> dict:
        return exporting.options_of({"format": "wav", **changed})

    def export(self, path: Path, name: str = "x", **changed: object) -> dict:
        return exporting.export_one({"name": name, "file": str(path)}, self.out, self.options(**changed), self.settings)

    def read(self, result: dict) -> "tuple[np.ndarray, int]":
        data, rate = soundfile.read(result["out_file"], dtype="float64", always_2d=True)
        return data, rate


class TheOptions(Case):
    def test_what_is_not_an_option_or_is_out_of_range_is_refused(self) -> None:
        for bad in ({"format": "flac"}, {"format": "wav", "bits": 8}, {"format": "wav", "channels": 3}, {"format": "wav", "rate": 100}, {"format": "wav", "target_lufs": 5}, {"format": "wav", "loudness": -16}, {"format": "wav", "true_peak_ceiling_db": "low"}):
            with self.assertRaises(JobError, msg=str(bad)):
                exporting.options_of(bad)
        with self.assertRaises(JobError):
            exporting.options_of(None)

    def test_the_defaults_are_16_bits_the_sounds_own_channels_and_rate_no_target_and_a_ceiling_of_minus_one(self) -> None:
        self.assertEqual(exporting.options_of({"format": "wav"}), {"format": "wav", "bits": 16, "channels": None, "rate": None, "target_lufs": None, "true_peak_ceiling_db": -1.0})

    def test_the_names_of_a_job_are_safe_and_differ(self) -> None:
        for names in (["a", "a"], ["../x"], ["a b"]):
            with self.assertRaises(JobError, msg=str(names)):
                exporting.run({"files": [{"name": name, "file": "x.wav"} for name in names], "out": str(self.out), "options": {"format": "wav"}}, self.settings)
        with self.assertRaises(JobError):
            exporting.run({"files": [{"name": "a", "file": "x.wav"}], "out": str(self.root / "nothing"), "options": {"format": "wav"}}, self.settings)


class TheChangesToASound(Case):
    def test_a_stereo_sound_is_mono_by_averaging_and_a_mono_sound_is_stereo_by_copying(self) -> None:
        x = sine(440, 0.5, 0.5)
        stereo = self.sound(np.column_stack([x, np.zeros_like(x)]), "left")
        result = self.export(stereo, "m", bits=24, channels=1)
        data, _ = self.read(result)
        self.assertEqual((result["channels"], data.shape[1]), (1, 1))
        self.assertLess(float(np.max(np.abs(data[:, 0] - x / 2))), 1e-6)
        mono = self.sound(x, "mono")
        result = self.export(mono, "s", bits=24, channels=2)
        data, _ = self.read(result)
        self.assertEqual(result["channels"], 2)
        self.assertTrue(np.array_equal(data[:, 0], data[:, 1]))
        self.assertLess(float(np.max(np.abs(data[:, 0] - x))), 1e-6)

    def test_a_sound_that_has_the_channels_and_the_rate_asked_for_is_only_written_again(self) -> None:
        x = sine(440, 0.5, 0.5)
        result = self.export(self.sound(x), bits=24, channels=1, rate=RATE)
        data, rate = self.read(result)
        self.assertEqual((rate, result["sample_rate"], len(data)), (RATE, RATE, len(x)))
        self.assertLess(float(np.max(np.abs(data[:, 0] - x))), 1e-6)
        self.assertEqual((result["gain_db"], result["limited"], result["target"]), (0.0, False, None))

    def test_resampling_keeps_the_length_and_the_pitch_and_is_always_the_same(self) -> None:
        x = sine(1000, 1.0, 0.5, 44100)
        path = self.sound(x, "cd", 44100)
        first = self.export(path, "a", bits=24, rate=22050)
        second = self.export(path, "b", bits=24, rate=22050)
        data, rate = self.read(first)
        self.assertEqual((rate, len(data)), (22050, 22050))
        self.assertEqual(Path(first["out_file"]).read_bytes(), Path(second["out_file"]).read_bytes())
        spectrum = np.abs(np.fft.rfft(data[:, 0] * np.hanning(len(data))))
        self.assertAlmostEqual(float(np.argmax(spectrum)) * rate / len(data), 1000.0, delta=2.0)
        self.assertAlmostEqual(float(np.sqrt(np.mean(data**2))), float(np.sqrt(np.mean(x**2))), delta=0.01)

    def test_nothing_else_is_done_to_the_sound_without_a_target(self) -> None:
        x = sine(300, 0.5, 0.9) * np.linspace(1, 0.1, int(0.5 * RATE))
        result = self.export(self.sound(x), bits=24)
        data, _ = self.read(result)
        self.assertLess(float(np.max(np.abs(data[:, 0] - x))), 1e-6)  # no limiter, no normalising: the samples are the sound's own
        self.assertEqual(result["gain_db"], 0.0)

    def test_samples_past_full_scale_are_cut_and_the_note_says_how_many(self) -> None:
        x = sine(440, 0.2, 1.5)
        result = self.export(self.sound(x), bits=16)
        data, _ = self.read(result)
        self.assertLessEqual(float(np.max(np.abs(data))), 1.0)
        self.assertTrue(any("went past full scale" in note for note in result["notes"]))


class TheLoudness(Case):
    def quiet(self, level: float = 0.05) -> "np.ndarray":
        return sine(440, 2.0, level) + sine(1250, 2.0, level / 2)

    def test_a_quiet_sound_is_brought_up_to_the_target_by_one_gain_and_nothing_else(self) -> None:
        x = self.quiet()
        result = self.export(self.sound(x), bits=24, target_lufs=-20.0)
        data, _ = self.read(result)
        self.assertAlmostEqual(result["level"], -20.0, delta=0.15)
        self.assertFalse(result["limited"])
        gain = 10 ** (result["gain_db"] / 20)
        self.assertLess(float(np.max(np.abs(data[:, 0] - x * gain))), 1e-4)  # the same samples, times one number
        self.assertLessEqual(result["true_peak_dbfs"], -1.0)
        self.assertEqual(result["method"], "lufs")

    def test_a_sound_that_is_louder_than_the_target_is_brought_down_to_it(self) -> None:
        x = self.quiet(0.4)
        before = measures.measure_data(x.reshape(-1, 1), RATE, self.settings)["loudness_lufs"]
        result = self.export(self.sound(x), target_lufs=-30.0)
        self.assertGreater(before, -30.0)
        self.assertLess(result["gain_db"], 0)
        self.assertAlmostEqual(result["level"], -30.0, delta=0.15)
        self.assertFalse(result["limited"])

    def test_a_loud_transient_stops_the_gain_at_the_ceiling_and_the_sound_says_it_stopped_short(self) -> None:
        x = self.quiet(0.02)
        x[24000] = 0.5  # one click: the true peak is high where the loudness is low
        result = self.export(self.sound(x), bits=24, target_lufs=-14.0, true_peak_ceiling_db=-3.0)
        self.assertTrue(result["limited"])
        self.assertLessEqual(result["true_peak_dbfs"], -3.0 + 1e-6)
        self.assertGreater(result["true_peak_dbfs"], -3.2)  # as far as the ceiling allows, not less
        self.assertLess(result["level"], -14.0 - 0.2)
        self.assertTrue(any("stopped short" in note for note in result["notes"]))
        written, _ = self.read(result)
        self.assertAlmostEqual(20 * math.log10(measures.true_peak(written)), result["true_peak_dbfs"], delta=0.01)  # what is told is what the file has

    def test_a_sound_too_short_for_lufs_is_brought_to_the_target_by_its_active_rms(self) -> None:
        x = sine(600, 0.2, 0.05)
        result = self.export(self.sound(x), bits=24, target_lufs=-20.0)
        self.assertEqual(result["method"], "active-rms")
        self.assertAlmostEqual(result["level"], -20.0, delta=0.15)
        self.assertTrue(any("active RMS" in note for note in result["notes"]))

    def test_silence_is_written_as_it_is(self) -> None:
        result = self.export(self.sound(np.zeros(RATE)), target_lufs=-16.0)
        self.assertEqual((result["gain_db"], result["limited"], result["level"], result["true_peak_dbfs"]), (0.0, False, None, None))

    @unittest.skipUnless(MP3, "this libsndfile cannot write MP3")
    def test_a_lossy_encoder_is_measured_as_written_and_never_ends_over_the_ceiling(self) -> None:
        x = self.quiet(0.3)
        x[1000:1003] = 0.9
        path = self.sound(x)
        for kind in ("mp3", "ogg") if VORBIS else ("mp3",):
            result = exporting.export_one({"name": kind, "file": str(path)}, self.out, exporting.options_of({"format": kind, "target_lufs": -10.0, "true_peak_ceiling_db": -1.0}), self.settings)
            written, rate = soundfile.read(result["out_file"], dtype="float64", always_2d=True)
            self.assertLessEqual(20 * math.log10(measures.true_peak(written)), -1.0 + 1e-6, kind)
            self.assertEqual(result["true_peak_dbfs"], round(20 * math.log10(measures.true_peak(written)), 3))

    @unittest.skipUnless(MP3, "this libsndfile cannot write MP3")
    def test_a_rate_that_mp3_has_no_place_for_is_brought_to_48_khz_and_the_note_says_it(self) -> None:
        result = exporting.export_one({"name": "m", "file": str(self.sound(sine(500, 0.5, 0.2)))}, self.out, exporting.options_of({"format": "mp3", "rate": 44101}), self.settings)
        self.assertEqual(result["sample_rate"], 48000)
        self.assertTrue(any("48000" in note for note in result["notes"]))


@unittest.skipUnless(VORBIS, "this libsndfile cannot write OGG Vorbis")
class TheOggSerial(Case):
    def encode(self, name: str) -> Path:
        path = self.root / name
        soundfile.write(str(path), sine(330, 0.5, 0.4), RATE, format="OGG", subtype="VORBIS")
        return path

    def test_libsndfile_picks_a_serial_number_at_random(self) -> None:
        a, b = self.encode("a.ogg"), self.encode("b.ogg")
        self.assertNotEqual({page["serial"] for page in pages_of(a.read_bytes())}, {page["serial"] for page in pages_of(b.read_bytes())})

    def test_the_rewritten_file_has_the_serial_asked_for_in_every_page_and_the_right_crc_and_still_decodes(self) -> None:
        for name in ("a.ogg", "b.ogg"):
            original = (self.root / name) if (self.root / name).exists() else self.encode(name)
            data = original.read_bytes()
            self.assertTrue(all(page["crc_ok"] for page in pages_of(data)), "the encoder's own pages have a CRC that the reference agrees with")
            rewritten = oggpages.rewrite_serials(data, 0xDEADBEEF)
            found = pages_of(rewritten)
            self.assertGreater(len(found), 2)
            self.assertEqual({page["serial"] for page in found}, {0xDEADBEEF})
            self.assertTrue(all(page["crc_ok"] for page in found))
            self.assertEqual([page["sequence"] for page in found], [page["sequence"] for page in pages_of(data)])
            path = self.root / f"re-{name}"
            path.write_bytes(rewritten)
            before, _ = soundfile.read(str(original), dtype="float64")
            after, rate = soundfile.read(str(path), dtype="float64")
            self.assertTrue(np.array_equal(before, after))
            self.assertEqual(rate, RATE)

    def test_the_check_of_the_crc_in_these_tests_does_see_a_damaged_page(self) -> None:
        data = bytearray(oggpages.rewrite_serials(self.encode("a.ogg").read_bytes(), 7))
        data[-5] ^= 0xFF
        self.assertFalse(all(page["crc_ok"] for page in pages_of(bytes(data))))

    def test_the_crc_is_the_one_of_the_specification(self) -> None:
        for data in (b"", b"a", bytes(range(256)) * 3):
            self.assertEqual(oggpages.crc(data), reference_crc(data))

    def test_a_chained_file_keeps_its_streams_apart(self) -> None:
        both = self.encode("a.ogg").read_bytes() + self.encode("b.ogg").read_bytes()
        serials = [page["serial"] for page in pages_of(oggpages.rewrite_serials(both, 100))]
        self.assertEqual(sorted(set(serials)), [100, 101])
        self.assertEqual(serials, sorted(serials))

    def test_what_is_not_an_ogg_file_is_refused_and_not_guessed_at(self) -> None:
        for bad in (b"", b"RIFF" + bytes(40), self.encode("a.ogg").read_bytes()[:-3]):
            with self.assertRaises(ValueError):
                oggpages.rewrite_serials(bad, 1)

    def test_the_serial_comes_from_the_parts_and_the_boundaries_between_them_count(self) -> None:
        self.assertEqual(oggpages.serial_from(b"ab", b"c"), oggpages.serial_from(b"ab", b"c"))
        self.assertNotEqual(oggpages.serial_from(b"ab", b"c"), oggpages.serial_from(b"a", b"bc"))


class LongSounds(Case):
    """The Vorbis encoder of libsndfile overflows the stack when it gets half a million frames in one call: a sound is handed to it in blocks."""

    def long_sound(self, seconds: float, rate: int = 48000) -> Path:
        x = sine(220, seconds, 0.3, rate) + sine(1700, seconds, 0.1, rate)
        return self.sound(x, f"long{int(seconds)}", rate)

    def test_a_sound_of_15_and_60_seconds_is_written_in_every_format_and_reads_back_whole(self) -> None:
        for seconds in (15.0, 60.0):
            path = self.long_sound(seconds)
            for kind in ["ogg", "wav"] + (["mp3"] if MP3 else []):
                result = exporting.export_one({"name": f"{kind}{int(seconds)}", "file": str(path)}, self.out, exporting.options_of({"format": kind, "target_lufs": -20.0}), self.settings)
                data, rate = soundfile.read(result["out_file"], dtype="float64", always_2d=True)
                self.assertEqual(rate, RATE)
                self.assertAlmostEqual(len(data) / rate, seconds, delta=0.1, msg=kind)
                self.assertAlmostEqual(result["level"], -20.0, delta=0.2, msg=kind)

    def test_a_sound_of_five_minutes_is_written_as_ogg(self) -> None:
        result = exporting.export_one({"name": "music", "file": str(self.long_sound(300.0, 22050))}, self.out, exporting.options_of({"format": "ogg"}), self.settings)
        self.assertAlmostEqual(result["duration_s"], 300.0, delta=0.1)

    def test_a_long_ogg_is_the_same_bytes_every_time_and_its_pages_are_whole(self) -> None:
        path = self.long_sound(15.0)
        first = exporting.export_one({"name": "a", "file": str(path)}, self.out, exporting.options_of({"format": "ogg"}), self.settings)
        second = exporting.export_one({"name": "b", "file": str(path)}, self.out, exporting.options_of({"format": "ogg"}), self.settings)
        one = Path(first["out_file"]).read_bytes()
        self.assertEqual(one, Path(second["out_file"]).read_bytes())
        self.assertTrue(all(page["crc_ok"] for page in pages_of(one)))


class TheSameBytes(Case):
    """The same sound and options give the same file, in two processes (a fresh Python each, so nothing is shared)."""

    def run_job(self, path: Path, kind: str, out: Path, **options: object) -> bytes:
        job = self.root / f"job-{out.name}.json"
        out.mkdir()
        job.write_text(json.dumps({"files": [{"name": "s", "file": str(path)}], "out": str(out), "options": {"format": kind, **options}}), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "audiolab", "export", str(job)], cwd=PLUGIN, capture_output=True, text=True, timeout=300, check=False)
        answer = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertTrue(answer["results"][0]["ok"], answer)
        return Path(answer["results"][0]["out_file"]).read_bytes()

    def test_wav_ogg_and_mp3_are_the_same_bytes_in_two_processes(self) -> None:
        x = np.column_stack([self.base(), self.base() * 0.5])
        path = self.sound(x, "stereo", 44100)
        kinds = ["wav"] + (["ogg"] if VORBIS else []) + (["mp3"] if MP3 else [])
        for kind in kinds:
            options = {"target_lufs": -16.0, "channels": 1, "rate": 32000 if kind != "wav" else 22050}
            first = self.run_job(path, kind, self.root / f"one-{kind}", **options)
            second = self.run_job(path, kind, self.root / f"two-{kind}", **options)
            self.assertEqual(first, second, kind)
            self.assertGreater(len(first), 1000)
        if VORBIS:
            data = self.run_job(path, "ogg", self.root / "three-ogg")
            self.assertTrue(all(page["crc_ok"] for page in pages_of(data)))
            self.assertEqual(len({page["serial"] for page in pages_of(data)}), 1)

    def test_another_sound_or_other_options_give_another_serial_so_two_files_are_not_mistaken_for_one(self) -> None:
        if not VORBIS:
            self.skipTest("this libsndfile cannot write OGG Vorbis")
        a = self.sound(self.base(), "a", 44100)
        b = self.sound(self.base() * 0.5, "b", 44100)

        def serial(data: bytes) -> int:
            return pages_of(data)[0]["serial"]

        self.assertNotEqual(serial(self.run_job(a, "ogg", self.root / "o1")), serial(self.run_job(b, "ogg", self.root / "o2")))
        self.assertNotEqual(serial(self.run_job(a, "ogg", self.root / "o3")), serial(self.run_job(a, "ogg", self.root / "o4", channels=2)))

    @staticmethod
    def base() -> "np.ndarray":
        return sine(440, 1.0, 0.4, 44100) * np.linspace(1, 0.2, 44100)


if __name__ == "__main__":
    unittest.main()
