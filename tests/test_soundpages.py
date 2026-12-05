"""The page of a round of sounds, in a real browser: how a sound is heard, what is read next to it, "almost", and the approval of a series.

Needs Playwright with its Chromium; without it these tests are skipped. The listening copies are made by hand here (a copy is a sound in the folder
"listening" of the round, which is what the audio program makes); that the real program makes them is tested in test_soundpage.py.
"""

import unittest
from pathlib import Path
from typing import Any

from keepcool import approvals, formats, pages, review, rounds, votes

from .pictures_for_tests import tone
from .test_pages import DESK, PHONE, SIZES, Case

MEASURES = {
    "theme": {"duration_s": 1.2, "loudness_lufs": -14.2, "active_rms_dbfs": -13.0, "true_peak_dbfs": -0.8},
    "door-1": {"duration_s": 0.4, "loudness_lufs": -21.5, "active_rms_dbfs": -20.0, "true_peak_dbfs": -6.1},
    "door-2": {"duration_s": 0.5, "loudness_lufs": -19.0, "active_rms_dbfs": -18.0, "true_peak_dbfs": -0.1},
    "door-3": {"duration_s": 0.6, "loudness_lufs": -22.0, "active_rms_dbfs": -21.0, "true_peak_dbfs": -9.0},
    "door-4": {"duration_s": 0.4, "loudness_lufs": -20.0, "active_rms_dbfs": -19.0, "true_peak_dbfs": -5.0},
    "cry": {"duration_s": 0.8, "loudness_lufs": -17.0, "active_rms_dbfs": -16.0, "true_peak_dbfs": -2.0, "pitch": {"median_hz": 182.0, "p10_hz": 150.0, "p90_hz": 210.0, "voiced": 0.7}},
}

#: Where to touch the tile of a sound without touching its player, which lies over the middle of it.
CORNER = {"x": 8, "y": 8}

#: Remembers how a loop is started: through a source node of Web Audio with its loop on, and not through the loop of an audio element.
WATCH = """
window.__started = [];
const start = AudioBufferSourceNode.prototype.start;
AudioBufferSourceNode.prototype.start = function (...args) { window.__started.push({ loop: this.loop, seconds: this.buffer.duration }); return start.apply(this, args); };
"""


class SoundCase(Case):
    kind = "choose"
    series = 3
    doors = 3
    ready = True
    environment = False  # when not ready: whether the audio environment is there (and the program failed) or is missing
    earlier: "dict | None" = None
    before = False  # the first door is a correction of an earlier sound
    picture = False  # and the round has a picture too
    identical = False  # the first door is a redone sound whose file is the one it replaced

    def list(self, art: Path, items: "list[dict]") -> None:
        kept = [item for item in items if item.get("file") == "red-flower-1.png"] if self.picture else []
        del items[:]  # only sounds, and at most one picture: the page tests of pictures are in test_pages.py
        items.extend(kept)
        sounds = [("theme", "theme", {"genre": "music", "loop": True, "duration": 1.2}), ("cry", "cry", {"genre": "voice"})]
        sounds += [(f"door-{number}", "door", {"genre": "effect", **({"series": self.series} if self.series else {})}) for number in range(1, self.doors + 1)]
        for name, subject, sound in sounds:
            (art / f"{name}.wav").write_bytes(tone(1.2 if name == "theme" else 0.4))
            items.append({"file": f"{name}.wav", "subject": subject, "sound": sound, **({"origin": {"identical": True}} if self.identical and name == "door-1" else {})})
        super().list(art, items)

    def sounds(self) -> dict:
        """What soundpage.prepare makes, with the copies written where it puts them."""
        found: dict = {}
        (self.folder / "listening").mkdir(exist_ok=True)
        for name, measures in MEASURES.items():
            if not (self.folder / "images" / f"{name}.wav").exists():
                continue
            (self.folder / "listening" / f"{name}.wav").write_bytes(tone(1.2 if name == "theme" else 0.4))
            found[name] = {"measures": measures, "copy": {"file": f"listening/{name}.wav", "format": "wav", "level": -18.0, "limited": name == "door-3"}}
        return {"ready": True, "target": -18.0, "items": found}

    def build(self) -> None:
        marks = {"door-2": [{"text": "True peak: -0.1 dBTP is over the ceiling of -1", "measures": {"true_peak_dbfs": -0.1, "ceiling_dbtp": -1.0}}]}
        found = self.sounds()
        if self.before:
            document = rounds.read(self.folder)
            door = next(item for item in document["items"] if item["id"] == "door-1")
            (self.folder / "before").mkdir(exist_ok=True)
            (self.folder / "before" / "door-1.wav").write_bytes(tone(0.4))
            (self.folder / "listening" / "door-1-before.wav").write_bytes(tone(0.4))
            door["before"] = {"round": "sfx-00", "file": "before/door-1.wav", "almost": {"marks": [], "text": "less boomy"}}
            formats.write(self.folder / "round.json", "round", document)
            found["items"]["door-1-before"] = {"measures": MEASURES["door-1"], "copy": {"file": "listening/door-1-before.wav", "format": "wav", "level": -18.0, "limited": False}}
        off = {"ready": False, "target": -18.0, "items": {}, "why": "boom", **({"environment": True} if self.environment else {})}
        pages.build(self.project, self.folder, title="Doors", checks=marks, sounds=found if self.ready else off, earlier=self.earlier)

    def open(self, size: dict = DESK) -> Any:
        page = super().open(size)
        self.fetched: "list[str]" = []
        page.on("request", lambda request: self.fetched.append(request.url.replace(self.server.url, "")))
        return page

    def watching(self, size: dict = DESK) -> Any:
        """The page, with what starts a Web Audio source remembered. It has to be there before the page's own scripts."""
        context = self.browser.new_context(**size)
        self.addCleanup(context.close)
        context.add_init_script(WATCH)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("console", lambda message: self.problems.append(message.text) if message.type in ("error", "warning") else None)
        page.on("pageerror", lambda error: self.problems.append(str(error)))
        self.fetched = []
        page.on("request", lambda request: self.fetched.append(request.url.replace(self.server.url, "")))
        page.goto(self.server.url)
        page.wait_for_selector(".bar-actions .btn, .sentbanner")
        return page


class Hearing(SoundCase):
    def test_a_redone_sound_that_is_the_one_it_replaced_says_so_next_to_it_and_the_others_do_not(self) -> None:
        self.identical = True
        self.doCleanups()
        self.setUp()
        page = self.open()
        self.assertIn("Identical to the one it replaces", page.locator('.tile[data-id="door-1"] .same').text_content())
        self.assertEqual(page.locator('.tile[data-id="door-2"] .same').count(), 0)
        self.assertEqual(page.locator(".same").count(), 1)

    def test_a_sound_is_played_from_its_copy_at_the_common_loudness_and_the_page_says_so(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.assertIn("-18 LUFS", page.locator(".levelnote").text_content())
                self.assertIn("the same loudness", page.locator(".levelnote").text_content())
                tile = page.locator('.tile[data-id="door-1"]')
                self.assertEqual(tile.locator(".slevel").count(), 0, "what is the same for all is said once, at the top")
                self.assertIn("could not be raised", page.locator('.tile[data-id="door-3"] .slevel').text_content())
                tile.locator(".btn.sound").click()
                tile.locator(".btn.sound[aria-pressed=true]").wait_for()
                self.assertIn("listening/door-1.wav", self.fetched)
                self.assertNotIn("images/door-1.wav", self.fetched, "the original is not what is played")
                self.no_sideways_scroll(page)

    def test_without_the_audio_environment_the_original_is_played_and_the_page_says_so(self) -> None:
        self.ready = False
        self.doCleanups()
        self.setUp()
        page = self.open()
        self.assertIn("not set up", page.locator(".levelnote").text_content())
        tile = page.locator('.tile[data-id="door-1"]')
        self.assertIn("as it is", tile.locator(".slevel").text_content())
        tile.locator(".btn.sound").click()
        tile.locator(".btn.sound[aria-pressed=true]").wait_for()
        self.assertIn("images/door-1.wav", self.fetched)
        self.assertEqual([url for url in self.fetched if url.startswith("listening/")], [])

    def test_when_the_program_failed_the_page_says_that_and_why_and_not_that_nothing_is_installed(self) -> None:
        self.ready, self.environment = False, True
        self.doCleanups()
        self.setUp()
        text = self.open().locator(".levelnote").text_content()
        self.assertIn("the audio program failed: boom", text)
        self.assertNotIn("not set up", text)

    def test_a_copy_that_cannot_be_fetched_is_given_up_for_the_original(self) -> None:
        (self.folder / "listening" / "door-2.wav").unlink()
        page = self.open()
        tile = page.locator('.tile[data-id="door-2"]')
        tile.locator(".btn.sound").click()
        tile.locator(".btn.sound[aria-pressed=true]").wait_for()
        self.assertEqual([url for url in self.fetched if "door-2" in url], ["listening/door-2.wav", "images/door-2.wav"])
        self.problems[:] = [problem for problem in self.problems if "404" not in problem]  # the browser says the copy is not there, and that is what this is about

    def test_a_loop_is_started_with_its_loop_on_in_web_audio_and_not_with_the_loop_of_an_audio_element(self) -> None:
        page = self.watching()
        tile = page.locator('.tile[data-id="theme"]')
        button = tile.locator(".btn.sound")
        self.assertEqual(button.get_attribute("data-loop"), "web-audio")
        button.click()
        button.locator("xpath=self::*[@aria-pressed='true']").wait_for()
        page.wait_for_function("window.__started.length === 1")
        started = page.evaluate("window.__started")
        self.assertEqual(started[0]["loop"], True)
        self.assertAlmostEqual(started[0]["seconds"], 1.2, places=1)
        self.assertIn("listening/theme.wav", self.fetched)
        self.assertEqual(page.locator("audio").count(), 0)
        tile.locator(".btn.sound", has_text="Pass 2").wait_for()  # it goes round: the seam is heard again and again
        button.click()
        button.locator("xpath=self::*[@aria-pressed='false']").wait_for()

    def test_a_sound_that_is_not_a_loop_does_not_use_web_audio(self) -> None:
        page = self.watching()
        tile = page.locator('.tile[data-id="door-1"]')
        tile.locator(".btn.sound").click()
        tile.locator(".btn.sound[aria-pressed=true]").wait_for()
        self.assertEqual(page.evaluate("window.__started"), [])
        self.assertIsNone(tile.locator(".btn.sound").get_attribute("data-loop"))


class Reading(SoundCase):
    def test_the_measures_and_the_marks_with_their_numbers_are_next_to_each_sound(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                text = page.locator('.tile[data-id="theme"] .sinfo').text_content()
                for expected in ("Length", "1.2 s", "-14.2 LUFS", "-0.8 dBTP", "Loop"):
                    self.assertIn(expected, text)
                self.assertNotIn("Pitch", text)
                self.assertIn("182 Hz (150–210)", page.locator('.tile[data-id="cry"] .sinfo').text_content())
                marked = page.locator('.tile[data-id="door-2"] .marks .mk')
                self.assertEqual(marked.count(), 1)
                self.assertIn("is over the ceiling", marked.text_content())
                self.assertIn("true peak dbfs -0.1", marked.locator(".mkm").text_content())
                self.assertEqual(page.locator('.tile[data-id="door-1"] .marks').count(), 0)
                box = marked.bounding_box()
                self.assertLessEqual(box["x"] + box["width"], size["viewport"]["width"] + 1)
                self.no_sideways_scroll(page)


class ReadingInAVerdict(SoundCase):
    kind = "verdict"

    def test_the_same_is_read_on_the_card_of_a_sound(self) -> None:
        page = self.open(PHONE)
        card = page.locator('.card[data-id="door-2"]')
        self.assertIn("-19 LUFS", card.locator(".sinfo").text_content())
        self.assertEqual(card.locator(".marks .mk").count(), 1)
        self.assertIn("-18 LUFS", page.locator(".levelnote").text_content())
        self.no_sideways_scroll(page)


class ReadingInAnExploration(SoundCase):
    kind = "explore"

    def test_the_same_is_read_under_the_shape_of_a_sound_and_a_loop_is_told_on_it(self) -> None:
        page = self.open(PHONE)
        card = page.locator('.snd[data-id="door-2"]')
        self.assertIn("-19 LUFS", card.locator(".sinfo").text_content())
        self.assertEqual(card.locator(".marks .mk").count(), 1)
        page.locator('.snd[data-id="theme"] .wave small', has_text="Loop").wait_for()
        self.no_sideways_scroll(page)


class AlmostForSounds(SoundCase):
    def test_almost_is_a_note_and_it_is_sent_with_the_choice(self) -> None:
        page = self.open()
        tile = page.locator('.tile[data-id="door-1"]')
        tile.locator("[data-a=almost]").click()
        tile.locator(".anote input").fill("less echo at the end")
        page.locator(".bar-count", has_text="1 almost").wait_for()
        self.saved(page)
        answers = self.send(page, "Send as it is")
        self.assertEqual(self.said(answers), {"door-1": {"choice": "almost", "almost": {"marks": [], "text": "less echo at the end"}}})
        target = votes.write(self.project, self.folder)
        self.assertEqual({item["id"]: item for item in formats.read(target, "votes")["items"]}["door-1"]["almost"]["text"], "less echo at the end")
        told = review._told(self.project, {"id": "p-1", "title": "Doors"}, formats.read(target, "votes"))
        self.assertEqual(told["corrections"], [{"id": "door-1", "subject": "door", "type": "audio", "text": "less echo at the end"}])
        self.assertEqual(sorted(rounds._almost_right(self.project, self.folder.name)), ["door-1"])

    def test_taking_almost_back_takes_the_note_away(self) -> None:
        page = self.open()
        tile = page.locator('.tile[data-id="door-1"]')
        tile.locator("[data-a=almost]").click()
        tile.locator(".anote input").fill("x")
        tile.locator("[data-a=almost]").click()
        self.assertEqual(tile.locator(".anote").count(), 0)
        tile.locator("[data-a=almost]").click()
        self.assertEqual(tile.locator(".anote input").input_value(), "")

    def test_in_the_large_view_almost_has_its_note_too(self) -> None:
        page = self.open()
        page.locator('.tile[data-id="door-1"] .pic').focus()
        page.keyboard.press("Enter")
        big = page.locator(".ov.big")
        big.wait_for()
        big.locator("[data-v=almost]").click()
        big.locator(".anote input").fill("shorter")
        self.saved(page)
        big.locator(".x").click()
        self.assertEqual(page.locator('.tile[data-id="door-1"]').get_attribute("data-v"), "almost")
        self.assertEqual(page.locator('.tile[data-id="door-1"] .anote input').input_value(), "shorter")


class AlmostInAVerdict(SoundCase):
    kind = "verdict"

    def test_a_sound_has_almost_too_and_no_drawing(self) -> None:
        page = self.open(PHONE)
        card = page.locator('.card[data-id="door-3"]')
        self.assertEqual(card.locator(".acts button").count(), 3)
        card.locator("[data-a=almost]").click()
        card.locator(".anote input").fill("softer")
        self.saved(page)
        answers = self.send(page, "Send")
        self.assertEqual(self.said(answers)["door-3"], {"choice": "almost", "almost": {"marks": [], "text": "softer"}})
        self.assertEqual(page.locator(".ov.big").count(), 0, "nothing was opened to draw on")


class ASeriesIsApprovedTogether(SoundCase):
    doors = 4

    def go_to_the_approval(self, page: Any, doors: "tuple[str, ...]") -> None:
        for name in doors:
            page.locator(f'.tile[data-id="{name}"] .pic').click(position=CORNER)
        page.locator(".bar-actions .btn.primary", has_text="Next: approve").click()

    def test_the_page_says_how_many_are_expected_and_how_many_are_chosen_and_allows_no_more(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.assertIn("Series of 3", page.locator(".subj", has_text="Door").first.locator(".series").text_content())
                self.go_to_the_approval(page, ("door-1", "door-2", "door-3", "door-4"))
                line = page.locator(".series[role=status]")
                self.assertEqual(line.text_content(), "Series of 3: 3 are approved together · 0 of 3 chosen")
                picks = page.locator(".sndtile .pic.wide")
                self.assertEqual(picks.count(), 4)
                for number in range(3):
                    picks.nth(number).click(position=CORNER)
                self.assertIn("3 of 3 chosen", line.text_content())
                picks.nth(3).click(position=CORNER)
                page.locator(".sheet", has_text="approved together").wait_for()
                page.locator(".sheet .primary").click()
                self.assertIn("3 of 3 chosen", line.text_content())
                self.assertEqual(page.locator(".bar-actions .btn.primary").text_content(), "Send · 3 approved")
                picks.nth(0).click(position=CORNER)
                self.assertIn("2 of 3 chosen", line.text_content())
                picks.nth(3).click(position=CORNER)
                self.assertIn("3 of 3 chosen", line.text_content())
                self.no_sideways_scroll(page)

    def test_the_series_is_recorded_whole(self) -> None:
        page = self.open()
        self.go_to_the_approval(page, ("door-1", "door-2", "door-3", "door-4"))
        for number in (0, 1, 3):
            page.locator(".sndtile .pic.wide").nth(number).click(position=CORNER)
        answers = self.send(page, "Send · 3 approved")
        self.assertEqual(sorted(name for name, said in self.said(answers).items() if said.get("approved")), ["door-1", "door-2", "door-4"])
        votes.write(self.project, self.folder)
        approvals.store(self.project, self.folder.name)
        series = [entry for entry in approvals.listing(self.project) if "series" in entry["files"]]
        self.assertEqual([(entry["subject"], entry["items"], entry["series"]) for entry in series], [("door", ["door-1", "door-2", "door-4"], 3)])


class ACorrectionOfASeries(SoundCase):
    kind = "verdict"
    doors = 1
    earlier = {"door": 2}
    before = True

    def test_the_page_counts_the_sounds_approved_already_and_plays_the_earlier_sound_at_the_same_loudness(self) -> None:
        page = self.open(PHONE)
        line = page.locator('.card[data-id="door-1"] .series')
        self.assertEqual(line.text_content(), "Series of 3: 3 are approved together · 2 of 3 chosen")
        page.locator('.card[data-id="door-1"] [data-a=approve]').click()
        self.assertEqual(line.text_content(), "Series of 3: 3 are approved together · 3 of 3 chosen")
        self.assertIn("less boomy", page.locator('.card[data-id="door-1"] .sbefore').text_content())
        before = page.locator('.card[data-id="door-1"] .sbefore .btn.sound')
        before.click()
        before.locator("xpath=self::*[@aria-pressed='true']").wait_for()
        self.assertIn("listening/door-1-before.wav", self.fetched)
        self.assertNotIn("before/door-1.wav", self.fetched, "the earlier sound is not heard louder or quieter than the new one")
        self.no_sideways_scroll(page)


class TheLargeViewHoldsASeriesToo(SoundCase):
    kind = "verdict"
    doors = 4
    picture = True

    def test_a_sound_cannot_be_approved_there_when_the_series_has_no_place_left(self) -> None:
        page = self.open()
        for number in (1, 2, 3):
            page.locator(f'.card[data-id="door-{number}"] [data-a=approve]').click()
        page.locator('.card[data-id="red-flower-1"] [data-a=inspect]').click()
        big = page.locator(".ov.big")
        big.wait_for()
        for _ in range(6):  # the picture, the loop, the voice, three doors, and the fourth
            big.locator(".snav.r").click()
        big.locator(".big-title strong", has_text="Door").wait_for()
        self.assertEqual(big.locator(".big-title small").text_content(), "try 4 · 7 of 7")
        big.locator("[data-v=approve]").click()
        page.locator(".sheet", has_text="approved together").wait_for()
        page.locator(".sheet .primary").click()
        self.assertEqual(big.locator("[data-v=approve]").get_attribute("aria-pressed"), "false")
        big.locator(".x").click()
        self.assertEqual(page.locator('.card[data-id="door-4"]').get_attribute("data-v"), None)
        self.assertEqual(page.locator('.card[data-id="door-4"] .series').text_content(), "Series of 3: 3 are approved together · 3 of 3 chosen")


class ASeriesInAVerdict(SoundCase):
    kind = "verdict"
    doors = 4

    def test_a_series_is_held_to_its_size_and_all_good_approves_no_more_than_it_has_room_for(self) -> None:
        page = self.open()
        self.assertEqual(page.locator('.card[data-id="door-1"] .series').text_content(), "Series of 3: 3 are approved together · 0 of 3 chosen")
        page.locator(".vgo").click()
        page.locator(".sheet .primary").click()
        page.locator(".sheet", has_text="was not approved").wait_for()
        page.locator(".sheet .primary").click()
        self.assertEqual(page.locator('.card[data-id="door-1"] .series').text_content(), "Series of 3: 3 are approved together · 3 of 3 chosen")
        self.assertEqual(page.locator(".card[data-v=approve]").count(), 3 + 2)  # three doors, the loop and the voice
        page.locator('.card[data-id="door-4"] [data-a=approve]').click()
        page.locator(".sheet", has_text="approved together").wait_for()


class Candidates(SoundCase):
    """Three candidates of one voice (and no series): one of them is approved, as with a radio button."""

    doors = 1
    series = 0

    def list(self, art: Path, items: "list[dict]") -> None:
        super().list(art, items)
        for name in ("cry-2", "cry-3"):
            (art / f"{name}.wav").write_bytes(tone(0.4))
            items.append({"file": f"{name}.wav", "subject": "cry", "sound": {"genre": "voice"}})
        formats.write(art / "sources.json", "sources", {"items": items})


class ApprovingACandidateOfAVoice(Candidates):
    def test_approving_one_takes_the_approval_away_from_the_others_of_its_subject(self) -> None:
        page = self.open()
        for name in ("cry", "cry-2", "cry-3"):
            page.locator(f'.tile[data-id="{name}"] .pic').click(position=CORNER)
        page.locator(".bar-actions .btn.primary", has_text="Next: approve").click()
        picks = page.locator(".sndtile .pic.wide")
        self.assertEqual(picks.count(), 3)
        picks.nth(0).click(position=CORNER)
        picks.nth(2).click(position=CORNER)
        self.assertEqual([picks.nth(number).get_attribute("aria-pressed") for number in range(3)], ["false", "false", "true"])
        self.assertEqual(page.locator(".bar-actions .btn.primary").text_content(), "Send · 1 approved")
        answers = self.send(page, "Send · 1 approved")
        self.assertEqual(sorted(name for name, said in self.said(answers).items() if said.get("approved")), ["cry-3"])


class ApprovingACandidateOfAVoiceInAVerdict(Candidates):
    kind = "verdict"

    def test_approving_one_takes_the_approval_away_from_the_others_and_all_good_approves_one_for_a_subject(self) -> None:
        page = self.open()
        page.locator('.card[data-id="cry-2"] [data-a=approve]').click()
        page.locator('.card[data-id="cry-3"] [data-a=approve]').click()
        self.assertEqual(page.locator('.card[data-id="cry-2"]').get_attribute("data-v"), None)
        self.assertEqual(page.locator('.card[data-id="cry-3"]').get_attribute("data-v"), "approve")
        page.locator(".vgo").click()
        page.locator(".sheet .primary").click()
        page.locator(".sheet", has_text="only one candidate of a voice is approved").wait_for()
        page.locator(".sheet .primary").click()
        self.assertEqual(page.locator('.card[data-id="cry"]').get_attribute("data-v"), None)
        self.assertEqual(page.locator(".card[data-id^=cry][data-v=approve]").count(), 1)


class ReadingAVoice(SoundCase):
    """A voice is read against what was asked of it: who speaks, its pitch with the spread and the voiced fraction, and the band that its recipe states."""

    band: dict = {"between_hz": [150, 250]}
    shown = "150–250 Hz"

    def list(self, art: Path, items: "list[dict]") -> None:
        super().list(art, items)
        cry = next(item for item in items if item["subject"] == "cry")
        cry["sound"] = {"genre": "voice", "voice": {"description": "an old woman, warm", "text": "Who goes there?", "band": self.band}}
        formats.write(art / "sources.json", "sources", {"items": items})

    def sounds(self) -> dict:
        found = super().sounds()
        measures = found["items"]["cry"]["measures"]
        found["items"]["cry"]["measures"] = {**measures, "pitch": {**measures["pitch"], "spread_semitones": 5.825}}
        return found

    def test_the_pitch_its_spread_the_band_and_who_was_asked_for_are_next_to_the_voice(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                text = page.locator('.tile[data-id="cry"] .sinfo').text_content()
                for expected in ("Voice asked for: an old woman, warm", "Pitch", "182 Hz (150–210)", "Spread", "5.83 semitones", "Voiced", "70%", "Band", self.shown):
                    self.assertIn(expected, text)
                self.assertNotIn("Band", page.locator('.tile[data-id="theme"] .sinfo').text_content(), "a sound that is no voice has no band")
                self.no_sideways_scroll(page)

    def test_the_band_and_the_voice_are_there_without_the_audio_environment_too(self) -> None:
        self.ready = False
        self.doCleanups()
        self.setUp()
        text = self.open().locator('.tile[data-id="cry"] .sinfo').text_content()
        self.assertIn(self.shown, text)
        self.assertIn("an old woman, warm", text)
        self.assertNotIn("Pitch", text, "nothing was measured")


class ReadingAVoiceWithABandInSemitones(ReadingAVoice):
    band = {"around_hz": 200, "semitones": 12}
    shown = "100–400 Hz"


if __name__ == "__main__":
    unittest.main()
