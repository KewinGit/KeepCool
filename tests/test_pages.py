"""The pages as a person uses them, in a real browser, on a phone (390 pixels) and on a desk (1440).

Needs Playwright with its Chromium; without it these tests are skipped.
"""

import json
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from keepcool import formats, pages, proposals, rounds, rules, scenes, trust, votes
from keepcool.pageserver import PageServer

from .pictures_for_tests import BLUE, GREEN, RED, png, tone, wav
from .proposals_for_tests import AFTER, BEFORE, CHECK, GUIDANCE, PROJECT, STYLE, garden, propose
from .test_review import call

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None  # type: ignore[assignment]

PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True}
DESK = {"viewport": {"width": 1440, "height": 900}}
SIZES = (("phone", PHONE), ("desk", DESK))

#: Keeps, in window.__pressed, every change of the wave of a sound between playing and not ("hit-2=true"), in the order the page makes them. A sound of
#: these tests lasts 0.4 s, and a wait of Playwright looks at the page again and again, every half second after its first few looks: on a loaded machine
#: a sound can begin and end between two looks. So what was heard is read from this record, not from the page as it is at one moment. The old values of
#: the records give the value after each change, should one callback have several changes of one wave.
PRESSED = """() => {
  window.__pressed = [];
  const now = new Map([...document.querySelectorAll('.snd .wave')].map((wave) => [wave, wave.getAttribute('aria-pressed')]));
  new MutationObserver((records) => records.forEach((record, i) => {
    const wave = record.target;
    if (!wave.matches('.snd .wave')) return;
    const next = records.slice(i + 1).find((other) => other.target === wave);
    const value = next ? next.oldValue : wave.getAttribute('aria-pressed');
    if (now.get(wave) === value) return;
    now.set(wave, value);
    window.__pressed.push(`${wave.closest('.snd').dataset.id}=${value}`);
  })).observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ['aria-pressed'] });
}"""


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
class Case(unittest.TestCase):
    kind = "choose"
    playwright: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        assert sync_playwright is not None
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as error:  # the library is there, the browser is not
            raise unittest.SkipTest(f"no browser: {error}") from None
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "garden"
        art = self.project / "art"
        art.mkdir(parents=True)
        items = []
        for subject, colour in (("red-flower", RED), ("blue-flower", BLUE)):
            for number in (1, 2, 3):
                name = f"{subject}-{number}.png"
                (art / name).write_bytes(png(colour, 16, 16))
                items.append({"file": name, "subject": subject, "origin": {"seed": number * 11}})
        for name, colour in (("s1.png", RED), ("s2.png", GREEN), ("s3.png", BLUE)):
            (art / name).write_bytes(png(colour, 20, 30))
        items.append({"id": "sway", "subject": "sway", "frames": [{"file": f"s{i}.png", "ms": 40} for i in (1, 2, 3)]})
        (art / "rustle.wav").write_bytes(wav())
        items.append({"file": "rustle.wav", "subject": "rustle"})
        self.list(art, items)
        self.configure()
        self.folder = rounds.create(self.project, kind=self.kind, source={"folder": "art"}, family="plants")
        self.build()
        self.answers = self.folder / "answers.json"
        self.server = PageServer(page_dir=self.folder, title="Garden plants", kind=self.kind, project=self.project, answers=self.answers, home=self.root / "home")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)
        self.problems: "list[str]" = []
        self.addCleanup(self.no_problems)

    def list(self, art: Path, items: "list[dict]") -> None:
        formats.write(art / "sources.json", "sources", {"items": items})

    def configure(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "en", "reasons": ["bent stem"]}})

    def build(self) -> None:
        pages.build(self.project, self.folder, title="Garden plants", checks={"sway": [{"text": "The stem jumps", "frame": 2}]}, redone=[{"subject": "Red flower", "file": "images/red-flower-1.png", "why": "two objects"}])

    def open(self, size: dict = DESK) -> Any:
        """The page in a browser of its own. Anything the browser complains about fails the test."""
        context = self.browser.new_context(**size)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("console", lambda message: self.problems.append(message.text) if message.type in ("error", "warning") else None)
        page.on("pageerror", lambda error: self.problems.append(str(error)))
        page.on("request", lambda request: self.problems.append(request.url) if not request.url.startswith((self.server.url, "data:", "blob:")) else None)
        page.goto(self.server.url)
        page.wait_for_selector(".bar-actions .btn, .sentbanner")
        return page

    def no_problems(self) -> None:
        # Reading a canvas over and over is what the tests do, not the page.
        problems = [problem for problem in self.problems if "willReadFrequently" not in problem]
        self.assertEqual(problems, [], "the browser complained")

    def saved(self, page: Any) -> None:
        page.locator(".bar-status", has_text="Draft saved").wait_for()

    def send(self, page: Any, button: str) -> dict:
        page.locator(".bar-actions .btn", has_text=button).click()
        page.locator(".sheet .primary").click()
        page.wait_for_selector(".sentbanner")
        return formats.read(self.answers, "answers")["answers"]

    def said(self, answers: dict) -> "dict[str, dict]":
        return {entry["id"]: {name: value for name, value in entry.items() if name != "id"} for entry in answers["items"]}

    def draw(self, page: Any) -> None:
        box = page.locator(".media .ink").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.25)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.75, box["y"] + box["height"] * 0.5, steps=3)
        page.mouse.up()

    def another_browser(self, page: Any, draft: dict) -> None:
        """What a second browser does: it sends a newer draft to the server. This page is told when it looks again."""
        base = self.server.url.rstrip("/")
        code = json.load(urlopen(base + "/api/state"))["code"]
        urlopen(Request(base + "/api/draft", data=json.dumps({"code": code, "draft": draft}).encode(), headers={"Content-Type": "application/json"})).read()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    def no_sideways_scroll(self, page: Any) -> None:
        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"), "the page is wider than the screen")


class Choose(Case):
    def test_a_whole_round_from_the_first_tap_to_the_votes(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:  # a sent page is over: a new round for the second size
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.no_sideways_scroll(page)

                def tile(identifier: str) -> Any:
                    return page.locator(f'.tile[data-id="{identifier}"]')

                tile("red-flower-1").locator(".pic").click()
                tile("red-flower-2").locator(".pic").click()
                tile("red-flower-2").locator(".pic").click()
                page.locator(".reasons .chip", has_text="out of style").click()
                page.locator(".reasons .chip", has_text="bent stem").click()
                for _ in range(3):
                    tile("red-flower-3").locator(".pic").click()
                tile("blue-flower-1").locator(".pic").click()
                tile("blue-flower-2").locator(".pen").click()
                self.draw(page)
                page.locator(".drawbar input").fill("stem too long")
                page.locator(".drawbar .chip", has_text="shadow").click()
                self.no_sideways_scroll(page)
                page.locator(".drawbar .primary").click()
                self.assertEqual(page.locator(".bar-count").text_content(), "2 liked · 1 rejected · 1 almost")
                self.assertEqual(tile("red-flower-2").locator(".rmark").text_content(), "2 reasons")
                page.locator("#note").fill("brighter, please")
                page.locator(".bar-actions .primary").click()
                self.assertEqual(page.locator(".pic.wide:visible").count(), 2)
                self.no_sideways_scroll(page)
                page.locator(".pic.wide").first.click()
                answers = self.send(page, "1 approved")
                said = self.said(answers)
                self.assertEqual(set(said), {"red-flower-1", "red-flower-2", "blue-flower-1", "blue-flower-2"})
                self.assertEqual(said["red-flower-1"], {"choice": "like", "approved": True})
                self.assertEqual(said["red-flower-2"], {"choice": "reject", "reasons": ["style", "bent stem"]})
                self.assertEqual(said["blue-flower-1"], {"choice": "like"})
                almost = said["blue-flower-2"]["almost"]
                self.assertEqual((said["blue-flower-2"]["choice"], almost["text"], almost["reasons"]), ("almost", "stem too long", ["shadow"]))
                self.assertEqual([(mark["type"], round(mark["x0"], 1), round(mark["y1"], 1)) for mark in almost["marks"]], [("rectangle", 0.2, 0.5)])
                self.assertEqual(answers["note"], "brighter, please")
                self.no_sideways_scroll(page)
                written = formats.read(votes.write(self.project, self.folder), "votes")
                self.assertEqual([item["id"] for item in written["items"] if item.get("approved")], ["red-flower-1"])

    def test_sending_without_approving_approves_nothing_even_if_something_had_been_picked(self) -> None:
        page = self.open()
        page.locator(".pic").first.click()
        page.locator(".bar-actions .primary").click()
        page.locator(".pic.wide").first.click()
        page.locator(".bar-actions .btn", has_text="Back").click()
        self.assertEqual(self.said(self.send(page, "Send as it is")), {"red-flower-1": {"choice": "like"}})

    def test_what_is_no_longer_liked_is_no_longer_approved(self) -> None:
        page = self.open()
        page.locator(".pic").nth(0).click()
        page.locator(".pic").nth(1).click()
        page.locator(".bar-actions .primary").click()
        page.locator(".pic.wide").first.click()
        page.locator(".bar-actions .btn", has_text="Back").click()
        page.locator(".pic:visible").nth(0).click()
        page.locator(".pic:visible").nth(0).click()
        page.locator(".pic:visible").nth(0).click()
        page.locator(".bar-actions .primary").click()
        self.assertEqual(page.locator(".bar-count").text_content(), "0 approved of the 2 you like")

    def test_a_draft_begun_in_a_browser_is_found_in_another(self) -> None:
        first = self.open(PHONE)
        first.locator(".pic").nth(0).click()
        first.locator("#note").fill("from the phone")
        self.saved(first)
        second = self.open(DESK)
        self.assertEqual(second.locator(".bar-count").text_content(), "1 liked · 0 rejected · 0 almost")
        self.assertEqual(second.locator("#note").input_value(), "from the phone")
        second.locator(".pic").nth(1).click()
        self.saved(second)
        first.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        first.locator(".bar-count", has_text="2 liked").wait_for()

    def test_a_draft_survives_a_reload_even_if_the_server_did_not_get_it(self) -> None:
        page = self.open()
        real_change, refusing = self.server.change, [True]
        self.server.change = lambda what, body: (500, {"error": "not now"}) if refusing else real_change(what, body)  # type: ignore[method-assign]
        page.locator(".pic").nth(0).click()
        page.locator(".bar-status", has_text="trying again").wait_for()
        page.reload()
        page.wait_for_selector(".bar-actions .btn")
        self.assertEqual(page.locator(".bar-count").text_content(), "1 liked · 0 rejected · 0 almost")
        self.assertFalse(self.server.draft_file.exists())
        refusing.clear()
        self.saved(page)
        self.problems.clear()  # the browser says, rightly, that requests failed
        self.assertEqual(formats.read(self.server.draft_file, "draft")["draft"]["choices"], {"red-flower-1": "like"})

    def test_a_page_sent_from_elsewhere_shows_what_was_sent(self) -> None:
        late = self.open()
        self.server.change("submit", {"code": self.server.code, "answers": {"round": "plants-01", "kind": "choose", "items": [{"id": "sway", "choice": "reject", "reasons": ["bent stem"]}], "note": "no"}})
        late.locator(".pic").first.click()
        late.wait_for_selector(".sentbanner")
        self.problems.clear()  # the refused draft
        self.assertIn("already been sent", late.locator(".sentbanner").text_content())
        self.assertEqual(late.locator("[data-group=reject] .rif b").all_text_contents(), ["Sway"])
        self.assertIn("bent stem", late.locator("[data-group=reject]").text_content())
        self.assertEqual(late.locator(".bar-actions").count(), 0)
        again = self.open(PHONE)
        self.assertEqual(again.locator(".quote").text_content(), "no")

    def test_an_expired_page_says_so(self) -> None:
        page = self.open()
        self.server.change("cancel", {"code": self.server.code})
        page.locator(".pic").first.click()
        page.wait_for_selector("text=This page was closed")
        self.problems.clear()
        self.assertEqual(page.locator(".pic").count(), 0)

    def test_the_reasons_of_a_picture_low_on_the_screen_are_not_left_behind_the_bar(self) -> None:
        page = self.open({"viewport": {"width": 1280, "height": 420}})
        picture = page.locator('.tile[data-id="blue-flower-1"] .pic')
        picture.evaluate("e => scrollTo(0, scrollY + e.getBoundingClientRect().bottom - innerHeight + 70)")
        picture.click()
        picture.click()
        panel = page.wait_for_selector(".reasons")
        # Two frames later the page has drawn the panel and has seen itself grow, which its observer of the size answers by placing the panel again.
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertTrue(panel.evaluate("e => e.isConnected"), "the panel that opened is the one that stays: it is moved, not built again")
        bar, box = page.locator(".bar").bounding_box(), panel.bounding_box()
        self.assertLessEqual(box["y"] + box["height"], bar["y"])

    def test_what_a_touch_does_is_said_even_under_a_lead_of_its_own(self) -> None:
        self.assertEqual(self.open().locator(".lead, .how").all_text_contents(), ["Tap: like, reject, nothing. Hold to enlarge."])
        document = formats.read(self.folder / "data.json", "view")
        formats.write(self.folder / "data.json", "view", {**document, "lead": "Which flower for the vase?"})
        self.assertEqual(self.open().locator(".lead, .how").all_text_contents(), ["Which flower for the vase?", "Tap: like, reject, nothing. Hold to enlarge."])

    def test_the_large_view_goes_through_the_tries_and_judges(self) -> None:
        page = self.open()
        page.locator(".exp").first.click()
        self.assertEqual(page.locator(".big-title small").text_content(), "seed 11 · 1 of 3")
        self.assertEqual(page.locator(".tabs button").all_text_contents(), ["Large", "Real size"])
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        page.locator(".verd [data-v=reject]").click()
        page.locator(".bigreasons .chip", has_text="colours").click()
        page.locator(".tabs button", has_text="Real size").click()
        page.wait_for_selector("text=Real size: 16 × 16 px")
        self.assertEqual(page.locator(".stage .screen").evaluate("e => [e.offsetWidth, e.offsetHeight]"), [16, 16])
        page.keyboard.press("Escape")
        self.assertEqual(page.locator(".ov").count(), 0)
        self.assertEqual(self.said(self.send(page, "Send as it is")), {"red-flower-3": {"choice": "reject", "reasons": ["colours"]}})

    def test_a_newer_draft_closes_the_large_view_properly(self) -> None:
        page = self.open()
        page.locator(".exp").first.click()
        page.locator(".ov").wait_for()
        self.assertTrue(page.evaluate("document.body.classList.contains('lock')"))
        self.another_browser(page, {"choices": {"red-flower-2": "reject"}})
        page.locator(".ov").wait_for(state="detached")
        self.assertFalse(page.evaluate("document.body.classList.contains('lock')"), "the page can be scrolled again")
        self.assertEqual(page.locator(".bar-count").text_content(), "0 liked · 1 rejected · 0 almost")

    def test_a_drawing_under_way_when_a_newer_draft_arrives_is_kept(self) -> None:
        page = self.open()
        page.locator('.tile[data-id="blue-flower-2"] .pen').click()
        self.draw(page)
        self.another_browser(page, {"choices": {"red-flower-2": "reject"}})
        page.locator(".ov").wait_for(state="detached")
        self.assertFalse(page.evaluate("document.body.classList.contains('lock')"))
        self.assertEqual(page.locator(".bar-count").text_content(), "0 liked · 1 rejected · 1 almost")
        said = self.said(self.send(page, "Send as it is"))
        self.assertEqual(said["red-flower-2"], {"choice": "reject"})
        self.assertEqual((said["blue-flower-2"]["choice"], len(said["blue-flower-2"]["almost"]["marks"])), ("almost", 1))

    def test_a_drawing_without_marks_when_a_newer_draft_arrives_is_not_kept(self) -> None:
        page = self.open()
        page.locator('.tile[data-id="blue-flower-2"] .pen').click()
        page.locator(".ov.drawing").wait_for()
        self.another_browser(page, {"choices": {"red-flower-2": "reject"}})
        page.locator(".ov").wait_for(state="detached")
        self.assertEqual(page.locator(".bar-count").text_content(), "0 liked · 1 rejected · 0 almost")

    def test_a_change_the_server_refused_is_sent_again_without_another_change(self) -> None:
        page = self.open()
        real_change, refusing = self.server.change, [True]
        self.server.change = lambda what, body: (400, {"error": "not now"}) if refusing else real_change(what, body)  # type: ignore[method-assign]
        page.locator(".pic").nth(0).click()
        page.locator(".bar-status", has_text="trying again").wait_for()
        refusing.clear()
        page.locator(".bar-status", has_text="Draft saved").wait_for(timeout=9000)
        self.problems.clear()  # the browser says, rightly, that a request failed
        self.assertEqual(formats.read(self.server.draft_file, "draft")["draft"]["choices"], {"red-flower-1": "like"})

    def test_frames_that_last_no_time_do_not_freeze_the_page(self) -> None:
        document = formats.read(self.folder / "data.json", "view")
        for item in document["round"]["items"]:
            for frame in item.get("frames", []):
                frame["ms"] = 0
        formats.write(self.folder / "data.json", "view", document)
        page = self.open()
        page.wait_for_timeout(500)
        self.assertEqual(page.evaluate("1 + 1"), 2)
        page.locator(".pic").nth(0).click()
        self.assertEqual(page.locator(".bar-count").text_content(), "1 liked · 0 rejected · 0 almost")

    def test_holding_a_picture_enlarges_it_and_judges_nothing(self) -> None:
        page = self.open(PHONE)
        box = page.locator(".pic").first.bounding_box()
        client = page.context.new_cdp_session(page)
        spot = [{"x": box["x"] + 60, "y": box["y"] + 100}]
        client.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": spot})
        page.wait_for_selector(".ov")
        client.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_timeout(600)
        self.assertEqual((page.locator(".ov").count(), page.locator(".tile[data-v]").count()), (1, 0))

    def test_pixels_stay_square_and_large_pictures_fit(self) -> None:
        page = self.open()
        page.locator(".pic canvas.px").first.wait_for()
        width, natural, sharp = page.locator(".pic canvas").first.evaluate("e => [e.offsetWidth, e.width, getComputedStyle(e).imageRendering]")
        self.assertEqual((width % natural, natural, sharp), (0, 16, "pixelated"))
        self.assertGreater(width, natural * 4)

    def test_the_page_is_dark_whatever_the_system_prefers_and_states_can_be_read(self) -> None:
        for scheme in ("light", "dark"):
            with self.subTest(scheme):
                page = self.open({**DESK, "color_scheme": scheme})
                page.locator(".pic").first.click()
                page.locator(".exp").first.click()
                page.locator(".verd [data-v=like]").wait_for()
                brightness = """e => { const of = (text) => { const c = text.match(/[0-9.]+/g).slice(0, 3).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
                    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]; }; const s = getComputedStyle(e); return [of(s.backgroundColor), of(s.color)]; }"""
                back, ink = page.locator("body").evaluate(brightness)
                self.assertLess(back, 0.05)
                self.assertGreater((ink + 0.05) / (back + 0.05), 7)
                for button in ("like",):
                    back, ink = page.locator(f".verd [data-v={button}]").evaluate(brightness)
                    self.assertGreater((max(back, ink) + 0.05) / (min(back, ink) + 0.05), 4.5)

    def test_the_choices_can_be_cleared(self) -> None:
        page = self.open()
        page.locator(".pic").first.click()
        page.locator("details.det summary").click()
        page.locator("details.det .linkbtn").click()
        page.locator(".sheet .primary").click()
        page.locator(".bar-count", has_text="0 liked").wait_for()
        self.assertEqual(page.locator(".tile[data-v]").count(), 0)

    def test_a_click_by_mistake_on_send_can_be_taken_back(self) -> None:
        page = self.open()
        page.locator(".bar-actions .btn", has_text="Send as it is").click()
        page.locator(".sheet .btn", has_text="Cancel").click()
        self.assertFalse(self.answers.exists())
        self.assertEqual(page.locator(".sheet").count(), 0)

    def test_names_of_the_project_are_never_taken_for_markup(self) -> None:
        document = formats.read(self.folder / "data.json", "view")
        document["title"] = document["round"]["items"][0]["title"] = "<img src=x onerror=document.title='broken'>"
        formats.write(self.folder / "data.json", "view", document)
        page = self.open()
        self.assertEqual(page.locator("h1").text_content(), document["title"])
        self.assertNotEqual(page.title(), "broken")


class Explore(Case):
    kind = "explore"

    def list(self, art: Path, items: "list[dict]") -> None:
        for number in (1, 2):
            (art / f"hit-{number}.wav").write_bytes(tone(0.4))
            items.append({"file": f"hit-{number}.wav", "subject": "hit"})
        super().list(art, items)

    def test_sounds_and_pictures_are_judged_and_nothing_is_approved(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.no_sideways_scroll(page)
                hit = page.locator('.snd[data-id="hit-1"]')
                hit.locator(".wave small", has_text="0.4 s").wait_for()
                hit.locator("[data-a=like]").click()
                hit.locator("[data-a=note]").click()
                hit.locator(".snote input").fill("short and dry ")
                other = page.locator('.snd[data-id="hit-2"]')
                other.locator("[data-a=reject]").click()
                picture = page.locator('.tile[data-id="red-flower-1"]')
                picture.locator(".pic").click()
                picture = page.locator('.tile[data-id="red-flower-2"]')
                for expected in ("like", "reject", None, "like", "reject"):
                    picture.locator(".pic").click()
                    self.assertEqual(picture.get_attribute("data-v"), expected)
                page.locator('.tile[data-id="blue-flower-1"] [data-a=note]').click()
                page.locator('.tile[data-id="blue-flower-1"] .snote input').fill("maybe")
                self.assertEqual(page.locator(".bar-count").text_content(), "2 liked · 2 rejected · 6 no choice")
                self.assertEqual(page.locator(".bar-actions .btn").count(), 1)
                self.no_sideways_scroll(page)
                answers = self.send(page, "Send")
                self.assertEqual(
                    self.said(answers),
                    {"hit-1": {"choice": "like", "note": "short and dry"}, "hit-2": {"choice": "reject"}, "red-flower-1": {"choice": "like"}, "red-flower-2": {"choice": "reject"}, "blue-flower-1": {"note": "maybe"}},
                )
                self.no_sideways_scroll(page)
                written = {item["id"]: item for item in formats.read(votes.write(self.project, self.folder), "votes")["items"]}
                self.assertEqual((written["hit-1"]["note"], written["blue-flower-1"]["note"]), ("short and dry", "maybe"))
                self.assertFalse(any(item.get("approved") for item in written.values()))

    def test_one_sound_plays_at_a_time_and_stops_when_touched(self) -> None:
        page = self.open()
        waves = [page.locator(f'.snd[data-id="hit-{number}"] .wave') for number in (1, 2)]
        waves[0].locator("small", has_text="0.4 s").wait_for()
        playing = page.locator(".wave[aria-pressed=true]")
        waves[0].click()
        page.locator('.snd[data-id="hit-1"] .wave[aria-pressed=true]').wait_for()
        waves[1].click()
        page.locator('.snd[data-id="hit-2"] .wave[aria-pressed=true]').wait_for()
        self.assertEqual(playing.count(), 1)
        waves[1].click()
        page.locator('.snd[data-id="hit-2"] .wave[aria-pressed=false]').wait_for()
        self.assertEqual(playing.count(), 0)

    def test_the_sounds_of_a_subject_play_one_after_the_other(self) -> None:
        page = self.open()
        page.locator('.snd[data-id="hit-2"] .wave small', has_text="0.4 s").wait_for()
        page.locator(".allplay").click()
        for number in (1, 2):
            page.locator(f'.snd[data-id="hit-{number}"] .wave[aria-pressed=true]').wait_for()
        page.locator('.snd[data-id="hit-2"] .wave[aria-pressed=false]').wait_for()

    def test_a_sound_that_is_missing_does_not_stop_the_row_and_is_tried_again_later(self) -> None:
        document = formats.read(self.folder / "data.json", "view")
        first = next(item for item in document["round"]["items"] if item["id"] == "hit-1")
        first["file"] = "images/late.wav"
        formats.write(self.folder / "data.json", "view", document)
        page = self.open()
        page.locator('.snd[data-id="hit-2"] .wave small', has_text="0.4 s").wait_for()
        page.evaluate(PRESSED)
        page.locator(".allplay").click()
        self.heard(page, "hit-2=true", "hit-2=false")
        self.assertNotIn("hit-1=true", page.evaluate("window.__pressed"))
        (self.folder / "images" / "late.wav").write_bytes(tone(0.4))  # it turns up
        page.locator('.snd[data-id="hit-1"] .wave').click()
        self.heard(page, "hit-2=true", "hit-2=false", "hit-1=true")
        self.problems.clear()  # the browser says, rightly, that the file was not there

    def heard(self, page: Any, *changes: str) -> None:
        """Waits until the record of PRESSED has these changes, in this order (others may come between them)."""
        page.wait_for_function("(wanted) => { let at = 0; for (const one of wanted) { at = window.__pressed.indexOf(one, at) + 1; if (!at) return false; } return true; }", arg=list(changes))

    def test_a_note_is_found_again_with_the_draft(self) -> None:
        page = self.open()
        page.locator('.snd[data-id="hit-1"] [data-a=note]').click()
        page.locator('.snd[data-id="hit-1"] .snote input').fill("too long")
        self.saved(page)
        again = self.open(PHONE)
        self.assertEqual(again.locator('.snd[data-id="hit-1"] .snote input').input_value(), "too long")


class Sequence(Case):
    kind = "verdict"

    def list(self, art: Path, items: "list[dict]") -> None:
        for name, colour in (("t1.png", GREEN), ("t2.png", RED)):
            (art / name).write_bytes(png(colour, 30, 20))
        for item in items:
            for frame in item.get("frames", []):
                frame["ms"] = 250  # long enough to be seen by a test that looks now and then
        items.append({"id": "bow", "subject": "bow", "frames": [{"file": "t1.png", "ms": 400}, {"file": "t2.png", "ms": 400}]})
        formats.write(art / "sources.json", "sources", {"items": items, "sequences": [{"title": "Sway and bow", "items": ["sway", "bow"]}]})

    def test_it_is_seen_in_a_row_and_each_step_is_judged(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.no_sideways_scroll(page)
                steps = page.locator(".seq .step")
                self.assertEqual([text.split("\n")[0] for text in steps.all_inner_texts()], ["1. Sway", "2. Bow"])
                for step in (0, 1, 0):  # it goes round by itself
                    page.locator(".seq .step.on").filter(has_text=f"{step + 1}.").wait_for()
                size_of = "e => [e.width, e.height]"
                self.assertEqual(page.locator(".seqstage canvas").first.evaluate(size_of), [30, 30])
                page.locator(".seq .pb .btn").first.click()
                steps.nth(1).click()
                self.assertIn("on", steps.nth(1).get_attribute("class").split())
                colour = "e => [...e.getContext('2d').getImageData(15, 25, 1, 1).data]"
                self.assertEqual(page.locator(".seqstage canvas").first.evaluate(colour), [*GREEN])
                page.locator('.card[data-id="bow"] [data-a=reject]').click()
                self.assertEqual(steps.nth(1).get_attribute("data-v"), "reject")
                self.assertIsNone(steps.nth(0).get_attribute("data-v"))
                page.locator('.card[data-id="sway"] [data-a=approve]').click()
                answers = self.send(page, "Send")
                self.assertEqual(self.said(answers), {"sway": {"choice": "like", "approved": True}, "bow": {"choice": "reject"}})


class Wide(Case):
    """Pictures wider than the column they are in."""

    kind = "verdict"

    def list(self, art: Path, items: "list[dict]") -> None:
        for name, colour in (("w1.png", RED), ("w2.png", BLUE)):
            (art / name).write_bytes(png(colour, 700, 180))
        frames = [{"file": f"w{i}.png", "ms": 100} for i in (1, 2)]
        items[:0] = [{"id": f"wide-{i}", "subject": f"wide-{i}", "frames": frames} for i in (1, 2)]
        formats.write(art / "sources.json", "sources", {"items": items, "sequences": [{"items": ["wide-1", "wide-2"]}]})

    def test_they_stay_in_their_column_and_are_not_made_tiny(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                page = self.open(size)
                page.locator(".seqstage canvas:not([width='1'])").first.wait_for()
                page.locator('.card[data-id="wide-2"] canvas:not([width="1"])').first.wait_for()
                page.wait_for_timeout(200)
                self.no_sideways_scroll(page)
                right = page.evaluate("document.querySelector('main').getBoundingClientRect().right")
                for element in page.locator(".card, .card canvas, .seqstage canvas").all():
                    box = element.bounding_box()
                    if box:
                        self.assertLessEqual(box["x"] + box["width"], right + 1)
                stage = page.locator(".seqstage").bounding_box()
                self.assertGreater(page.locator(".seqstage canvas").first.bounding_box()["width"], min(stage["width"] * 0.7, 500))
                self.assertGreater(page.locator('.card[data-id="wide-1"] .play canvas').first.bounding_box()["width"], 250)


class InPlace(Case):
    """Three forms of scene: a point in a picture, a row, and something the project drew."""

    def configure(self) -> None:
        (self.project / "art2").mkdir()
        (self.project / "art2" / "meadow.png").write_bytes(png(GREEN, 1200, 700))
        (self.project / "art2" / "ring.png").write_bytes(png(BLUE, 10, 10))
        formats.write(self.project / "keepcool" / "scenes" / "meadow.json", "scene", {"type": "image", "file": "art2/meadow.png", "x": 1000, "y": 600, "scale": 2})
        formats.write(self.project / "keepcool" / "scenes" / "belt.json", "scene", {"type": "row", "files": ["art2/ring.png", "art2/ring.png"], "position": 1, "gap": 2})
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"scenes": {"plants": "belt"}})

    def build(self) -> None:
        document = rounds.read(self.folder)
        for item in document["items"]:
            if item["id"] in ("red-flower-1", "sway"):
                item["scene"] = "meadow"
        formats.write(self.folder / "round.json", "round", document)
        (self.folder / "drawn.png").write_bytes(png(BLUE, 40, 30))
        places = scenes.places(self.project, self.folder)
        places["red-flower-3"] = {"type": "drawn", "file": "drawn.png"}
        pages.build(self.project, self.folder, title="Garden plants", places=places)

    def drawn(self, page: Any) -> None:
        """Waits until the large view has drawn the scene, which it loads by itself: until then its canvas is one pixel wide, and it is drawn as it is sized."""
        page.locator(".stage canvas.screen:not([width='1'])").wait_for()

    def colours(self, page: Any) -> "list[str]":
        """The colours along the middle of what the large view shows, one after the other."""
        self.drawn(page)
        return page.locator(".stage .screen").evaluate(
            """e => { const row = e.getContext('2d').getImageData(0, e.height - 4, e.width, 1).data, seen = [];
                for (let i = 0; i < row.length; i += 4) { const c = row.slice(i, i + 4).join(); if (seen[seen.length - 1] !== c) seen.push(c); }
                return seen; }"""
        )

    def test_the_three_forms_at_their_real_size(self) -> None:
        red, blue, clear = "255,0,0,255", "0,0,255,255", "0,0,0,0"
        for name, size in SIZES:
            with self.subTest(name):
                page = self.open(size)
                page.locator('.tile[data-id="red-flower-1"] .exp').click()
                page.locator(".tabs button", has_text="In its place").click()
                page.locator(".ctrls", has_text="as large as it really is").wait_for()
                self.drawn(page)
                width, height, shown = page.locator(".stage .screen").evaluate("e => [e.width, e.height, e.offsetWidth]")
                self.assertLess(max(width - size["viewport"]["width"], height - size["viewport"]["height"]), 0)
                self.assertEqual(width, shown, "as large as it really is: a part of the scene, not the whole made small")
                middle = page.locator(".stage .screen").evaluate("e => { const d = e.getContext('2d').getImageData(0, 0, e.width, e.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] === 255) n++; return n; }")
                self.assertEqual(middle, 32 * 32, "sixteen pixels drawn twice as large, all inside what is seen")
                page.keyboard.press("ArrowRight")
                self.assertEqual(self.colours(page), [blue, clear, red, clear, blue])
                page.keyboard.press("ArrowRight")
                self.assertEqual(self.colours(page), [blue])
                page.keyboard.press("Escape")
                page.locator('.tile[data-id="sway"] .exp').click()
                page.locator(".tabs button", has_text="In its place").click()
                self.drawn(page)
                page.locator(".pb .btn").nth(1).click()
                seen = set()
                for _ in range(3):
                    page.locator(".pb .btn").nth(2).click()
                    seen.add(page.locator(".stage .screen").evaluate("e => { const d = e.getContext('2d').getImageData(0, 0, e.width, e.height).data; return [d.some((v, i) => i % 4 === 0 && v === 255), d.some((v, i) => i % 4 === 2 && v === 255)].join(); }"))
                self.assertEqual(seen, {"true,false", "false,false", "false,true"}, "red, green and blue, each in the meadow")
                page.keyboard.press("Escape")

    def test_the_second_step_shows_it_in_its_place(self) -> None:
        page = self.open(PHONE)
        page.locator('.tile[data-id="red-flower-2"] .pic').click()
        page.locator('.tile[data-id="rustle"] .pic').click(position={"x": 10, "y": 60})
        page.locator(".bar-actions .primary").click()
        self.assertEqual(page.locator(".strip canvas.px").count(), 1)
        self.no_sideways_scroll(page)


class Corrected(Case):
    """The whole turn of an "almost": asked in a page, corrected, judged again before and after."""

    def test_from_the_mark_to_the_new_candidate(self) -> None:
        page = self.open()
        page.locator('.tile[data-id="red-flower-1"] .pen').click()
        self.draw(page)
        page.locator(".drawbar input").fill("stem too long")
        page.locator(".drawbar .primary").click()
        self.send(page, "Send as it is")
        votes.write(self.project, self.folder)
        (self.project / "art" / "red-flower-1.png").write_bytes(png(GREEN, 16, 16))
        folder = rounds.create(self.project, kind="verdict", source={"folder": "art"}, family="plants", corrects="plants-01")
        pages.build(self.project, folder, title="Corrected plants")
        self.server = PageServer(page_dir=folder, title="Corrected plants", kind="verdict", project=self.project, answers=folder / "answers.json", home=self.root / "home")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)
        self.answers = folder / "answers.json"
        page = self.open(PHONE)
        self.assertEqual(page.locator(".card").count(), 1)
        self.assertIn("corrected", page.locator(".card .meta").text_content())
        self.assertIn("Asked: stem too long", page.locator(".card .cmp").text_content())
        page.locator(".card .cmp").click()
        self.assertEqual(page.locator(".tabs [aria-selected=true]").text_content(), "Before and after")
        page.keyboard.press("Escape")
        page.locator("[data-a=inspect]").click()
        page.locator(".tabs button", has_text="Before and after").click()
        page.locator(".duo canvas.px").nth(1).wait_for()
        phone = page.viewport_size
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_function("() => { const [a, b] = [...document.querySelectorAll('.duo .screen')].map((e) => e.getBoundingClientRect()); return b.left > a.right; }")
        tops = page.locator(".duo .screen").evaluate_all("list => list.map(e => e.getBoundingClientRect().top)")
        self.assertEqual(tops[0], tops[1], "side by side, the two pictures are at the same height")
        page.set_viewport_size(phone)
        colours = page.locator(".duo .screen").evaluate_all("list => list.map(e => [...e.getContext('2d').getImageData(8, 8, 1, 1).data].join())")
        self.assertEqual(colours, ["255,0,0,255", "0,255,0,255"])
        self.assertIn("Asked: stem too long", page.locator(".ctrls").text_content())
        self.no_sideways_scroll(page)
        page.locator(".verd [data-v=approve]").click()
        page.keyboard.press("Escape")
        self.assertEqual(self.said(self.send(page, "Send")), {"red-flower-1": {"choice": "like", "approved": True}})


class Italian(Case):
    def configure(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it"}})

    def test_the_page_speaks_the_language_of_the_project(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".bar-actions .primary").text_content(), "Avanti: approva")
        self.assertEqual(page.evaluate("document.documentElement.lang"), "it")


class Verdict(Case):
    kind = "verdict"

    def test_a_whole_round_from_the_first_tap_to_the_votes(self) -> None:
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                page = self.open(size)
                self.no_sideways_scroll(page)

                def card(identifier: str) -> Any:
                    return page.locator(f'.card[data-id="{identifier}"]')

                card("red-flower-1").locator("[data-a=approve]").click()
                card("red-flower-2").locator("[data-a=reject]").click()
                card("red-flower-2").locator(".chip", has_text="background").click()
                card("sway").locator(".chk").click()
                card("sway").locator(".fr").nth(2).click()
                card("sway").locator(".flagnote input").fill("it jumps here")
                self.no_sideways_scroll(page)
                card("sway").locator("[data-a=inspect]").click()
                page.locator(".pb .btn").nth(1).click()  # pause
                while page.locator(".info b").text_content() != "Frame 2 of 3":
                    page.locator(".pb .btn").nth(2).click()
                page.locator(".flagbtn").click()
                self.no_sideways_scroll(page)
                page.locator(".verd [data-v=almost]").click()
                self.draw(page)
                page.locator(".drawbar .primary").click()
                page.keyboard.press("Escape")
                self.assertEqual(page.locator(".bar-count").text_content(), "1 approved · 1 rejected · 1 almost · 5 to see")
                said = self.said(self.send(page, "Send"))
                self.assertEqual(said["red-flower-1"], {"choice": "like", "approved": True})
                self.assertEqual(said["red-flower-2"], {"choice": "reject", "reasons": ["background"]})
                self.assertEqual(said["sway"]["frames"], [{"frame": 1}, {"frame": 2, "note": "it jumps here"}])
                self.assertEqual((said["sway"]["choice"], said["sway"]["almost"]["frame"], len(said["sway"]["almost"]["marks"])), ("almost", 1, 1))
                self.assertEqual(len(said), 3)
                written = formats.read(votes.write(self.project, self.folder), "votes")
                self.assertEqual([item["id"] for item in written["items"] if item.get("approved")], ["red-flower-1"])

    def test_all_good_approves_the_rest_after_a_question(self) -> None:
        page = self.open()
        page.locator('.card[data-id="red-flower-2"] [data-a=reject]').click()
        page.locator(".vgo").click()
        self.assertIn("all 7", page.locator(".dlgmsg").text_content())
        self.assertIn("1 of them", page.locator(".dlgline").text_content())
        page.locator(".sheet .btn", has_text="Cancel").click()
        self.assertEqual(page.locator(".card[data-v=approve]").count(), 0)
        page.locator(".vgo").click()
        page.locator(".sheet .primary").click()
        self.assertEqual(page.locator(".card[data-v=approve]").count(), 7)
        said = self.said(self.send(page, "Send"))
        self.assertEqual(sorted(identifier for identifier, entry in said.items() if entry.get("approved")), ["blue-flower-1", "blue-flower-2", "blue-flower-3", "red-flower-1", "red-flower-3", "rustle", "sway"])
        self.assertEqual(said["red-flower-2"], {"choice": "reject"})

    def test_a_newer_draft_closes_the_question_and_nothing_is_sent(self) -> None:
        page = self.open()
        page.locator('.card[data-id="red-flower-1"] [data-a=approve]').click()
        self.saved(page)
        page.locator(".bar-actions .btn", has_text="Send").click()
        page.locator(".sheet .primary").wait_for()
        self.assertIn("1 approved", page.locator(".dlgline").text_content())
        self.another_browser(page, {"choices": {"red-flower-2": "reject"}})
        page.locator(".scrim").wait_for(state="detached")
        self.assertEqual(page.locator(".card[data-v=approve]").count(), 0)
        self.assertEqual(page.locator('.card[data-id="red-flower-2"]').get_attribute("data-v"), "reject")
        self.assertFalse(self.answers.exists(), "the answers described by the question were not sent, and neither were others")
        self.assertEqual(page.locator(".bar-count").text_content(), "0 approved · 1 rejected · 0 almost · 7 to see")
        said = self.said(self.send(page, "Send"))
        self.assertEqual(said, {"red-flower-2": {"choice": "reject"}})

    def test_a_note_that_says_all_is_well_approves_nothing(self) -> None:
        page = self.open()
        page.locator("#note").fill("all good")
        answers = self.send(page, "Send")
        self.assertEqual((answers["items"], answers["note"]), ([], "all good"))

    def test_what_moves_moves_and_stops_when_touched(self) -> None:
        page = self.open()
        card = page.locator('.card[data-id="sway"]')
        card.scroll_into_view_if_needed()
        pixel = "e => [...e.getContext('2d').getImageData(10, 10, 1, 1).data].join()"
        canvas = card.locator(".play canvas").first
        card.locator(".play canvas.px").first.wait_for()
        seen = set()
        for _ in range(60):
            seen.add(canvas.evaluate(pixel))
            page.wait_for_timeout(15)
        self.assertEqual(seen, {"255,0,0,255", "0,255,0,255", "0,0,255,255"})
        card.locator(".play").click()
        now = canvas.evaluate(pixel)
        page.wait_for_timeout(200)
        self.assertEqual(canvas.evaluate(pixel), now)

    def test_frames_one_by_one_and_slowly(self) -> None:
        page = self.open()
        page.locator('.card[data-id="sway"] [data-a=inspect]').click()
        buttons = page.locator(".pb .btn")
        buttons.nth(2).click()
        before = page.locator(".info b").text_content()
        page.wait_for_timeout(200)
        self.assertEqual(page.locator(".info b").text_content(), before, "a step stops the motion")
        self.assertEqual(page.locator(".trio figcaption").count(), 3)
        buttons.nth(0).click()
        self.assertNotEqual(page.locator(".info b").text_content(), before)
        self.assertIn("40 ms", page.locator(".info").text_content())
        buttons.nth(5).click()
        self.assertEqual([button.get_attribute("aria-pressed") for button in buttons.all()[3:]], ["false", "false", "true"])


class Trust(Case):
    """The page where the commands of a project are approved."""

    def open_trust(self, commands: dict, size: dict = PHONE, **config: Any) -> Any:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"commands": commands, **config})
        self.server = trust.TrustServer(project=self.project, home=self.root / "home")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)
        return self.open(size)

    def test_each_command_is_read_whole_and_approved_or_rejected(self) -> None:
        commands = {"draw": {"run": ["python", "tools/draw.py", "two words", "{out}"], "cwd": "tools"}, "check": {"run": ["node", "check.js"]}, "later": {"run": ["node", "later.js"]}}
        page = self.open_trust(commands)
        self.no_sideways_scroll(page)
        card = page.locator(".card", has_text="two words")
        self.assertEqual(card.locator(".argv code").all_text_contents(), ['"python"', '"tools/draw.py"', '"two words"', '"{out}"'])
        self.assertIn('"tools"', card.locator(".meta").first.text_content())
        self.assertTrue(page.locator(".bar-actions .btn").is_disabled())
        card.locator("[data-a=approve]").click()
        page.locator(".card", has_text="check.js").locator("[data-a=reject]").click()
        self.assertEqual(page.locator(".bar-count").text_content(), "1 approved · 1 rejected · 1 to decide")
        self.assertFalse(trust.is_approved(self.project, commands["draw"], self.root / "home"), "nothing is approved before the sending")
        page.locator(".bar-actions .btn").click()
        page.locator(".sheet .primary").click()
        page.locator(".sentbanner").wait_for()
        self.assertEqual([trust.is_approved(self.project, commands[name], self.root / "home") for name in ("draw", "check", "later")], [True, False, False])
        self.assertEqual(page.locator(".card[data-v=approve]").count(), 1)
        self.no_sideways_scroll(page)

    def test_what_would_deceive_the_eye_is_spelt_out(self) -> None:
        hidden, reversing, cyrillic_a = chr(0x200B), chr(0x202E), chr(0x430)
        page = self.open_trust({"draw": {"run": ["python", f"d{cyrillic_a}ta{hidden}.py", f"{reversing}gnp.exe", "più\nriga"]}})
        shown = page.locator(".argv code").all_text_contents()
        self.assertEqual(shown, ['"python"', '"d\\u{430}ta\\u{200b}.py"', '"\\u{202e}gnp.exe"', '"più\\nriga"'])

    def test_a_newer_draft_closes_the_question_and_what_is_sent_is_what_was_shown(self) -> None:
        commands = {"draw": {"run": ["python", "draw.py"]}, "check": {"run": ["node", "check.js"]}}
        page = self.open_trust(commands)
        keys = {name: entry["key"] for name, entry in zip(commands, json.load(urlopen(self.server.url.rstrip("/") + "/data.json"))["commands"])}
        page.locator(".card", has_text="draw.py").locator("[data-a=approve]").click()
        self.saved(page)
        page.locator(".bar-actions .btn").click()
        page.locator(".sheet .primary").wait_for()
        self.assertIn("1 approved", page.locator(".dlgline").text_content())
        self.another_browser(page, {"decisions": {keys["check"]: "reject"}})
        page.locator(".scrim").wait_for(state="detached")
        self.assertEqual(page.locator(".bar-count").text_content(), "0 approved · 1 rejected · 1 to decide")
        self.assertEqual(page.locator(".card[data-v=reject]").count(), 1)
        self.assertFalse(trust.is_approved(self.project, commands["draw"], self.root / "home"))
        self.assertEqual(page.locator(".sentbanner").count(), 0, "nothing was sent")

    def test_look_alike_letters_are_spelt_out_and_accented_ones_are_not(self) -> None:
        line = ["python", "tools/g\u0261n.py", "cur\u217dx", "\uff41bc", "caf\u00e9 \u017e", "\u0131\u0130\u017f\u00d7\u00f7", "e\u0301", "\u00c0\u00d6\u00d8\u00f6\u00f8\u012f\u0132\u017e"]
        page = self.open_trust({"draw": {"run": line}})
        self.assertEqual(page.locator(".argv code").all_text_contents(), [
            '"python"', '"tools/g\\u{261}n.py"', '"cur\\u{217d}x"', '"\\u{ff41}bc"', '"café ž"', '"\\u{131}\\u{130}\\u{17f}\\u{d7}\\u{f7}"', '"e\\u{301}"', '"ÀÖØöøįĲž"',
        ])

    def test_names_and_what_uses_a_command_are_spelt_out_too(self) -> None:
        name = "dr\u202eaw" + "\u0301" * 5
        page = self.open_trust({name: {"run": ["python", "draw.py"]}}, sources={"s\u202ex": {"command": name}})
        self.assertEqual(page.locator(".card-h strong").text_content(), '"dr\\u{202e}aw' + "\\u{301}" * 5 + '"')
        self.assertIn('source: s\\u{202e}x', page.locator(".meta").nth(1).text_content())
        self.assertIn("\\u{202e}aw", page.locator("[data-a=approve]").get_attribute("aria-label"))

    def test_a_name_or_a_use_that_is_long_cannot_push_the_buttons_off_the_page(self) -> None:
        nbsp = "\u00a0"
        for size in (PHONE, DESK):
            with self.subTest(size["viewport"]):
                if size is not PHONE:
                    self.doCleanups()
                    self.setUp()
                long = {"n" * 400: {"run": ["python", "draw.py", "x" * 500]}, nbsp * 300 + "b": {"run": ["python", "other.py"]}}
                page = self.open_trust(long, size, sources={"s" * 400: {"command": "n" * 400}, nbsp * 300: {"command": nbsp * 300 + "b"}})
                width = size["viewport"]["width"]
                for box in page.evaluate("[...document.querySelectorAll('.card, .card button, .card strong, .card .meta, .bar button')].map((e) => { const r = e.getBoundingClientRect(); return [e.className || e.tagName, r.left, r.right]; })"):
                    self.assertTrue(-1 <= box[1] and box[2] <= width + 1, f"{box} is not inside {width} pixels")
                self.assertTrue(page.locator("[data-a=reject]").first.is_visible())
                self.assertLess(len(page.locator(".card-h strong").first.text_content()), 300, "a name is shortened")


class Texts(Case):
    def test_a_language_that_is_not_a_word_list_gets_the_english_words(self) -> None:
        page = self.open()
        for language in ("constructor", "__proto__", "toString", "hasOwnProperty", "valueOf-it"):
            with self.subTest(language):
                words = page.evaluate("(language) => import('./texts.js').then((module) => [module.textsFor(language).send, Object.keys(module.textsFor(language)).length])", language)
                self.assertEqual(words[0], "Send")
                self.assertGreater(words[1], 100)


class Language(Case):
    def test_a_language_written_with_an_underscore_is_still_a_page(self) -> None:
        for language, forward, lang in (("it_IT", "Avanti: approva", "it"), ("xx_YY", "Next: approve", "en"), ("it-IT", "Avanti: approva", "it")):
            with self.subTest(language):
                document = formats.read(self.folder / "data.json", "view")
                document["language"] = language
                formats.write(self.folder / "data.json", "view", document)
                page = self.open()
                self.assertEqual(page.locator(".bar-actions .primary").text_content(), forward)
                self.assertEqual(page.evaluate("document.documentElement.lang"), lang)


class NamedConstructor:
    """An item called "constructor", a name that every object has already: a page that looks things up by name must not find it before it is there."""

    value = "like"

    def list(self, art: Path, items: "list[dict]") -> None:
        (art / "constructor.png").write_bytes(png(GREEN, 16, 16))
        items.append({"id": "constructor", "subject": "constructor", "file": "constructor.png"})
        super().list(art, items)  # type: ignore[misc]

    def judge(self, page: Any) -> None:
        page.locator('[data-id="constructor"] .pic').click()

    def test_it_is_judged_like_any_other(self) -> None:
        page = self.open()
        item = page.locator('[data-id="constructor"]')
        self.assertIsNone(item.get_attribute("data-v"), "nothing was chosen for it")
        self.judge(page)
        self.assertEqual(item.get_attribute("data-v"), self.value)  # type: ignore[attr-defined]
        self.saved(page)  # type: ignore[attr-defined]
        self.assertEqual(formats.read(self.server.draft_file, "draft")["draft"]["choices"], {"constructor": self.value})  # type: ignore[attr-defined]


class ConstructorInChoose(NamedConstructor, Case):
    kind = "choose"


class ConstructorInExplore(NamedConstructor, Case):
    kind = "explore"


class ConstructorInVerdict(NamedConstructor, Case):
    kind = "verdict"
    value = "approve"

    def judge(self, page: Any) -> None:
        page.locator('[data-id="constructor"] [data-a=approve]').click()


class Rule(Case):
    """The page where a proposed rule, and the directions of taste that come with it, are decided."""

    def setUp(self) -> None:  # not the one of a round: a proposal needs a garden of its own, and a server that starts after prepare()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = garden(self.root)
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "en", "reasons": ["bent stem"]}})
        self.proposal_id = "r-002"
        propose(self.project)
        self.problems: "list[str]" = []
        self.addCleanup(self.no_problems)

    def start(self) -> None:
        folder, _ = proposals.build(self.project, self.proposal_id, proposals.read(self.project, self.proposal_id), title="Proposed rule")
        self.answers = folder / "answers.json"
        self.server = proposals.ProposalServer(proposal=proposals.read(self.project, self.proposal_id), proposal_id=self.proposal_id, project=self.project, title="Proposed rule", home=self.root / "home")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)

    def at_both_sizes(self, check: Any, prepare: Any = None) -> None:
        """Runs check(page) on a phone and on a desk, each with a new proposal, since a page that was sent is over."""
        for name, size in SIZES:
            with self.subTest(name):
                if name != SIZES[0][0]:
                    self.doCleanups()
                    self.setUp()
                if prepare:
                    prepare()
                self.start()
                page = self.open(size)
                self.no_sideways_scroll(page)
                check(page)
                self.no_sideways_scroll(page)

    def taste_only(self) -> None:
        self.proposal_id = "t-001"
        propose(self.project, "t-001", rule=None, scopes=None, acts=None, evidence=None, contradicts=None)

    def decide(self, page: Any, name: str) -> None:
        page.locator(f".actions [data-a={name}]").click()

    def count(self, page: Any) -> str:
        return page.locator(".bar-count").text_content()

    def send_it(self, page: Any) -> "tuple[dict, list[str]]":
        """Sends, answering the question, and returns what arrived and the lines the question showed."""
        page.locator(".bar-actions .btn").click()
        lines = page.locator(".sheet .dlgline").all_text_contents()
        page.locator(".sheet .primary").click()
        page.wait_for_selector(".sentbanner")
        return formats.read(self.answers, "answers")["answers"], lines

    def test_accepting_the_rule_as_it_is(self) -> None:
        def check(page: Any) -> None:
            self.assertEqual(page.locator("h1").text_content(), "Same defect in 2 rounds")
            self.assertIn("plants-01 (2), plants-02 (1): 3 rejected", page.locator(".lead").text_content())
            self.assertEqual(page.locator(".ruletext").text_content(), "Petals are never darker than the leaves.")
            self.assertEqual(page.locator(".guess").text_content(), "The petals come out darker than the leaves in every round.")
            self.assertTrue(page.locator(".bar-actions .btn").is_disabled())
            self.assertEqual(self.count(page), "Rule: to decide · Taste: 0 of 1 decided")
            self.decide(page, "accept")
            self.assertEqual(page.locator(".rulebox .state").text_content(), "Rule accepted")
            self.assertIn("holds for family plants · acts as words added to the prompt", page.locator(".rulebox .after p").text_content())
            self.assertEqual(self.count(page), "Rule: accepted · Taste: 0 of 1 decided")
            self.assertEqual(page.evaluate("document.activeElement.textContent"), "Change answer")
            self.assertFalse(page.locator(".bar-actions .btn").is_disabled())
            answers, lines = self.send_it(page)
            self.assertEqual(answers, {"rule": {"decision": "accept", "not_evidence": []}})
            self.assertEqual(lines[0], "Rule accepted")
            self.assertIn("“Petals are never darker than the leaves.”", lines[1])
            self.assertEqual(page.locator(".sentbanner b").text_content(), "Sent.")
            self.assertEqual(page.locator(".actions").count(), 0)  # read only: nothing to press
            self.assertIn("Rule accepted", page.locator(".sentrule").text_content())

        self.at_both_sizes(check)

    def test_the_scope_and_the_way_of_acting_can_be_another_of_those_offered(self) -> None:
        def check(page: Any) -> None:
            self.assertEqual(page.locator(".chips[role=radiogroup] label").all_text_contents(), ["family plants", "project", "style watercolour"])
            options = page.locator(".opts label")
            self.assertEqual([option.locator("b").text_content() for option in options.all()], ["Words added to the prompt", "Guidance for Claude", "Check of the project"])
            self.assertIn("Adds “pale petals” · avoids “dark petals”", options.nth(0).text_content())
            self.assertIn("Command palette", options.nth(2).text_content())
            page.locator(".chips label", has_text="style watercolour").click()
            options.nth(2).click()
            self.decide(page, "accept")
            self.assertIn("holds for style watercolour · acts as check of the project", page.locator(".rulebox .after p").text_content())
            answers, _ = self.send_it(page)
            self.assertEqual(answers["rule"], {"decision": "accept", "scope": STYLE, "acts": CHECK, "not_evidence": []})

        self.at_both_sizes(check)

    def test_changing_the_text_of_the_rule(self) -> None:
        def check(page: Any) -> None:
            self.decide(page, "change")
            area = page.locator("#rule-text")
            self.assertEqual(area.input_value(), "Petals are never darker than the leaves.")
            self.assertEqual(page.evaluate("document.activeElement.id"), "rule-text")
            area.fill("  ")
            self.assertTrue(page.locator(".panel .btn.primary").is_disabled())
            area.fill("Petals are pale.")
            page.locator(".chips label", has_text="project").click()
            page.locator(".panel .btn.primary").click()
            self.assertEqual(page.locator(".rulebox .state").text_content(), "Rule changed and accepted")
            self.assertIn("“Petals are pale.” · holds for project", page.locator(".rulebox .after p").text_content())
            page.locator(".linkbtn", has_text="Change answer").click()  # the answer can be given again: the text written is still there
            self.decide(page, "change")
            self.assertEqual(page.locator("#rule-text").input_value(), "Petals are pale.")
            page.locator(".panel .btn", has_text="Cancel").click()
            self.assertEqual(page.locator(".panel").count(), 0)
            self.assertTrue(page.locator(".bar-actions .btn").is_disabled())
            self.decide(page, "change")
            page.locator(".panel .btn.primary").click()
            answers, _ = self.send_it(page)
            self.assertEqual(answers["rule"], {"decision": "change", "text": "Petals are pale.", "scope": PROJECT, "not_evidence": []})

        self.at_both_sizes(check)

    def test_the_defect_is_another_one(self) -> None:
        def check(page: Any) -> None:
            self.decide(page, "other")
            report = page.locator(".panel .btn.primary")
            self.assertTrue(report.is_disabled(), "it needs words or a reason")
            page.locator(".panel .chip", has_text="bent stem").click()  # a reason of the project, next to the common ones
            self.assertFalse(report.is_disabled())
            page.locator(".panel .chip", has_text="shadow").click()
            page.locator("#defect-text").fill("the stem leans")
            page.locator(".panel .chip", has_text="bent stem").click()  # and off again
            report.click()
            self.assertEqual(page.locator(".rulebox .state").text_content(), "Another defect reported: the stem leans (shadow)")
            self.assertEqual(self.count(page), "Rule: another defect · Taste: 0 of 1 decided")
            answers, _ = self.send_it(page)
            self.assertEqual(answers, {"rule": {"decision": "other", "defect": "the stem leans (shadow)", "not_evidence": []}})

        self.at_both_sizes(check)

    def test_the_defect_can_be_only_a_reason(self) -> None:
        def check(page: Any) -> None:
            self.decide(page, "other")
            page.locator(".panel .chip", has_text="bent stem").click()
            page.locator(".panel .btn.primary").click()
            self.assertEqual(self.send_it(page)[0]["rule"]["defect"], "bent stem")

        self.at_both_sizes(check)

    def test_no_rule_with_and_without_a_reason(self) -> None:
        def check(page: Any) -> None:
            self.decide(page, "none")
            self.assertIn("It will not be proposed again without new evidence.", page.locator(".panel").text_content())
            page.locator("#why-text").fill("it is a matter of taste")
            page.locator(".panel .btn.primary").click()
            self.assertEqual(page.locator(".rulebox .state").text_content(), "No rule. It will not be proposed again without new evidence.")
            self.assertIn("Reason: it is a matter of taste", page.locator(".rulebox .after").text_content())
            self.assertEqual(self.send_it(page)[0], {"rule": {"decision": "none", "why": "it is a matter of taste", "not_evidence": []}})

        self.at_both_sizes(check)

        def without(page: Any) -> None:
            self.decide(page, "none")
            page.locator(".panel .btn.primary").click()
            self.assertEqual(self.send_it(page)[0], {"rule": {"decision": "none", "not_evidence": []}})

        self.doCleanups()
        self.setUp()
        self.start()
        without(self.open(PHONE))

    def test_evidence_is_shown_by_round_and_can_be_marked_not_relevant(self) -> None:
        def prepare() -> None:
            shutil.rmtree(self.project / "keepcool" / "rounds" / "plants-02")  # nothing is left of this one: only its name

        def check(page: Any) -> None:
            self.assertEqual(page.locator(".rgroup h3").all_text_contents(), ["plants-01 · 2 rejected", "plants-02 · 1 rejected"])
            self.assertEqual(page.locator(".rgroup").nth(0).locator(".ev").count(), 2)
            self.assertEqual(page.locator(".ev.nopic b").text_content(), "Blue flower 1")
            page.locator(".ev").first.click()  # large, with two verdicts and nothing else
            self.assertEqual(page.locator(".ov .verd .btn").all_text_contents(), ["Valid evidence", "Not relevant"])
            self.assertEqual(page.locator(".ov .tabs button").all_text_contents(), ["Large", "Real size"])
            self.assertEqual(page.locator(".ov .big-title strong").text_content(), "Red flower")
            page.locator(".ov .verd [data-v=irrelevant]").click()
            page.locator(".ov .snav.r").evaluate("button => button.click()")  # on to the next of its round
            self.assertEqual(page.locator(".ov .big-title strong").text_content(), "Sway")
            page.locator(".ov .verd [data-v=valid]").click()
            page.keyboard.press("Escape")
            self.assertEqual(page.locator(".ov").count(), 0)
            tiles = page.locator(".rgroup").nth(0).locator(".ev")
            self.assertEqual([tiles.nth(0).get_attribute("data-v"), tiles.nth(1).get_attribute("data-v")], ["irrelevant", "valid"])
            self.assertIn("not relevant", tiles.nth(0).get_attribute("aria-label"))
            page.locator(".ev.nopic .btn", has_text="Not relevant").click()
            self.assertEqual(page.locator(".ev.nopic").get_attribute("data-v"), "irrelevant")
            self.decide(page, "accept")
            answers, _ = self.send_it(page)
            self.assertEqual(answers["rule"]["not_evidence"], [{"round": "plants-01", "item": "red-flower-1"}, {"round": "plants-02", "item": "blue-flower-1"}])
            self.assertIn("Marked as not relevant: Red flower, Blue flower 1", page.locator(".sentrule").text_content())

        self.at_both_sizes(check, prepare)

    def test_evidence_that_moves_moves_and_a_verdict_can_be_taken_back(self) -> None:
        page = self.open_rule()
        first = page.locator(".ev canvas").nth(1)
        picture = first.evaluate("canvas => canvas.toDataURL()")
        page.wait_for_function("([canvas, before]) => canvas.toDataURL() !== before", arg=[first.element_handle(), picture])  # the frames play
        page.locator(".ev").nth(0).click()
        page.locator(".ov .verd [data-v=irrelevant]").click()
        page.locator(".ov .verd [data-v=irrelevant]").click()  # the same button again takes it back
        page.keyboard.press("Escape")
        self.assertIsNone(page.locator(".ev").nth(0).get_attribute("data-v"))
        self.decide(page, "accept")
        self.assertEqual(self.send_it(page)[0]["rule"]["not_evidence"], [])

    def open_rule(self, size: dict = DESK) -> Any:
        self.start()
        return self.open(size)

    def test_a_contradiction_with_another_rule_is_a_warning_that_says_what_the_other_says(self) -> None:
        def check(page: Any) -> None:
            warning = page.locator(".warnbox")
            self.assertEqual(warning.count(), 1)
            self.assertTrue(warning.is_visible())
            self.assertEqual(warning.get_attribute("role"), "note")
            self.assertIn("This may contradict the rule r-001", warning.text_content())
            self.assertEqual(warning.locator("q").text_content(), "Every flower stands on its own stem.")
            self.assertIn("A bunch of flowers on one stem is allowed by one and not by the other.", warning.text_content())

        self.at_both_sizes(check)

    def test_a_direction_of_taste_is_a_diff_that_can_be_accepted(self) -> None:
        def check(page: Any) -> None:
            card = page.locator(".taste")
            self.assertEqual(card.locator("h3").text_content(), "Direction of taste")
            self.assertEqual(card.locator("code").text_content(), "style.md · petals")
            self.assertEqual(card.locator(".dl.del span:last-child").all_text_contents(), ["Petals are bright."])
            self.assertEqual(card.locator(".dl.add span:last-child").all_text_contents(), ["Petals are pale.", "Bees are never drawn."])
            self.assertEqual(card.locator(".dl.same span:last-child").all_text_contents(), ["Stems are green.", "Leaves are glossy."])
            card.locator("[data-a=accept]").click()
            self.assertEqual(card.locator(".state").text_content(), "Accepted: the text changes as shown.")
            self.assertEqual(self.count(page), "Rule: to decide · Taste: 1 of 1 decided")
            answers, lines = self.send_it(page)  # the rule is left undecided: it is not asked
            self.assertEqual(answers, {"taste": {"g1": {"decision": "accept"}}})
            self.assertEqual(lines, ["style.md · petals: Accepted: the text changes as shown."])

        self.at_both_sizes(check)

    def test_a_text_called_constructor_is_undecided_until_it_is_decided(self) -> None:
        def prepare() -> None:
            propose(self.project, taste=[{"id": "constructor", "file": "style.md", "field": "petals", "before": BEFORE, "after": AFTER}])

        def check(page: Any) -> None:
            card = page.locator(".taste")
            self.assertEqual(card.locator(".state").count(), 0)
            self.assertEqual(self.count(page), "Rule: to decide · Taste: 0 of 1 decided")
            card.locator("[data-a=accept]").click()
            self.assertEqual(self.send_it(page)[0], {"taste": {"constructor": {"decision": "accept"}}})

        self.at_both_sizes(check, prepare)

    def test_a_direction_of_taste_can_be_changed(self) -> None:
        def check(page: Any) -> None:
            card = page.locator(".taste")
            card.locator("[data-a=change]").click()
            area = card.locator("textarea")
            self.assertEqual(area.input_value(), AFTER)
            area.fill("")
            self.assertTrue(card.locator(".btn.primary").is_disabled())
            area.fill("Petals are pale.\nStems are green.")
            card.locator(".btn.primary").click()
            self.assertEqual(card.locator(".state").text_content(), "Accepted with your changes.")
            self.assertEqual(card.locator(".dl.add span:last-child").all_text_contents(), ["Petals are pale."])  # the diff shows what will be sent
            self.assertEqual(card.locator(".dl.del span:last-child").all_text_contents(), ["Petals are bright.", "Leaves are glossy."])
            self.assertEqual(self.send_it(page)[0], {"taste": {"g1": {"decision": "change", "after": "Petals are pale.\nStems are green."}}})

        self.at_both_sizes(check)

    def test_a_direction_of_taste_can_be_refused_and_the_answer_given_again(self) -> None:
        def check(page: Any) -> None:
            card = page.locator(".taste")
            card.locator("[data-a=none]").click()
            self.assertEqual(card.locator(".state").text_content(), "No change to this text.")
            card.locator(".linkbtn").click()
            self.assertEqual(card.locator("[data-a]").count(), 3)
            self.assertTrue(page.locator(".bar-actions .btn").is_disabled())
            card.locator("[data-a=none]").click()
            self.decide(page, "none")
            page.locator(".panel .btn.primary").click()
            self.assertEqual(self.send_it(page)[0], {"rule": {"decision": "none", "not_evidence": []}, "taste": {"g1": {"decision": "none"}}})

        self.at_both_sizes(check)

    def test_with_taste_alone_there_is_only_the_cards(self) -> None:
        def check(page: Any) -> None:
            self.assertEqual(page.locator("h1").text_content(), "A direction of taste")
            for gone in (".rulebox", ".ev", ".guess", ".actions", ".warnbox"):
                self.assertEqual(page.locator(gone).count(), 0, gone)
            self.assertEqual(page.locator(".taste").count(), 1)
            self.assertEqual(self.count(page), "Taste: 0 of 1 decided")
            page.locator(".taste [data-a=accept]").click()
            self.assertEqual(self.send_it(page)[0], {"taste": {"g1": {"decision": "accept"}}})

        self.at_both_sizes(check, self.taste_only)

    def test_the_draft_is_found_again_in_another_browser(self) -> None:
        def check(page: Any) -> None:
            page.locator(".chips label", has_text="project").click()
            page.locator(".ev").first.click()
            page.locator(".ov .verd [data-v=irrelevant]").click()
            page.keyboard.press("Escape")
            self.decide(page, "change")
            page.locator("#rule-text").fill("Petals are pale.")
            page.locator(".panel .btn.primary").click()
            page.locator(".taste [data-a=none]").click()
            self.saved(page)
            other = self.open(PHONE if page.viewport_size["width"] > 500 else DESK)  # a browser that never saw the page
            self.assertEqual(other.locator(".rulebox .state").text_content(), "Rule changed and accepted")
            self.assertIn("“Petals are pale.” · holds for project", other.locator(".rulebox .after p").text_content())
            self.assertEqual(other.locator(".ev").first.get_attribute("data-v"), "irrelevant")
            self.assertEqual(other.locator(".taste .state").text_content(), "No change to this text.")
            self.assertEqual(self.count(other), "Rule: changed · Taste: 1 of 1 decided")
            self.assertFalse(other.locator(".bar-actions .btn").is_disabled())
            answers, _ = self.send_it(other)
            self.assertEqual(answers["rule"], {"decision": "change", "text": "Petals are pale.", "scope": PROJECT, "not_evidence": [{"round": "plants-01", "item": "red-flower-1"}]})
            self.assertEqual(answers["taste"], {"g1": {"decision": "none"}})

        self.at_both_sizes(check)

    def test_a_page_with_nothing_decided_cannot_be_sent(self) -> None:
        def check(page: Any) -> None:
            button = page.locator(".bar-actions .btn")
            self.assertTrue(button.is_disabled())
            button.click(force=True)
            self.assertEqual(page.locator(".sheet").count(), 0)  # nothing is asked, since there is nothing to send
            self.decide(page, "accept")
            self.assertFalse(button.is_disabled())
            page.locator(".linkbtn", has_text="Change answer").click()
            self.assertTrue(button.is_disabled())
            self.assertFalse(self.answers.exists())

        self.at_both_sizes(check)

    def test_what_the_question_says_is_what_is_sent_also_if_a_newer_draft_arrives_meanwhile(self) -> None:
        page = self.open_rule()
        other = self.open(PHONE)
        self.decide(page, "accept")
        self.saved(page)
        page.locator(".bar-actions .btn").click()
        self.assertEqual(page.locator(".sheet .dlgline").first.text_content(), "Rule accepted")
        # Another browser changes its mind while the question is open, and its draft is the newer one.
        other.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.assertEqual(other.locator(".rulebox .state").text_content(), "Rule accepted")
        other.locator(".linkbtn", has_text="Change answer").click()
        self.decide(other, "none")
        other.locator(".panel .btn.primary").click()
        self.saved(other)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator(".sheet", has_text="changed in another window").wait_for()  # the question was closed, and this is told
        self.assertEqual(page.locator(".sheet .dlgmsg").text_content(), "The answers changed in another window, so nothing was sent. Look at them again and send.")
        self.assertFalse(self.answers.exists(), "nothing was sent")
        page.locator(".sheet .primary").click()
        self.assertEqual(page.locator(".rulebox .state").text_content(), "No rule. It will not be proposed again without new evidence.")
        answers, lines = self.send_it(page)  # and what is sent now is what the question says now
        self.assertEqual((answers, lines[0]), ({"rule": {"decision": "none", "not_evidence": []}}, "No rule. It will not be proposed again without new evidence."))

    def test_a_page_sent_from_another_browser_is_told_as_sent(self) -> None:
        page = self.open_rule()
        other = self.open(PHONE)
        self.decide(other, "accept")
        self.send_it(other)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator(".sentbanner").wait_for()
        self.assertIn("already been sent", page.locator(".sentbanner").text_content())
        self.assertIn("Rule accepted", page.locator(".sentrule").text_content())

    def test_a_page_that_was_closed_says_so_and_takes_nothing(self) -> None:
        page = self.open_rule()
        self.decide(page, "accept")
        self.saved(page)
        call(self.server.url, "POST", "api/cancel", {"code": call(self.server.url)[1]["code"]})
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator("h1", has_text="This page was closed").wait_for()
        self.assertEqual(page.locator(".bar").count(), 0)
        self.assertEqual(page.locator("button").all_text_contents(), ["Reload"])

    def test_a_page_that_expired_says_so(self) -> None:
        self.start()
        self.server._expires = 0.0  # time passed
        self.server.tick()
        context = self.browser.new_context(**PHONE)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.url)
        page.locator("h1", has_text="This page has expired").wait_for()
        self.assertEqual(page.locator(".bar, .actions").count(), 0)

    def test_what_the_project_wrote_is_text_and_never_markup(self) -> None:
        attack = '<img src="http://example.invalid/x.png" onerror="document.title=\'pwn\'"><script>document.title="pwn"</script><b>bold</b>'

        def prepare() -> None:
            listed = rules.load(self.project)
            next(rule for rule in listed if rule["id"] == "r-002")["text"] = "Rule " + attack
            rules.save(self.project, listed)
            other = {"level": "subject", "name": attack, "family": attack}
            propose(self.project, guess="Guess " + attack, scopes=[other, PROJECT], acts=[{"as": "prompt", "prompt": attack, "negative": attack}, GUIDANCE], contradicts=[{"rule": attack, "text": "Why " + attack}],
                    taste=[{"id": "g1", "file": "keepcool/styles/<b>bold.json", "field": attack, "before": attack, "after": "After " + attack}])
            formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "en", "reasons": [attack]}})

        def made_of_markup(page: Any) -> int:
            return page.locator("body img, body script, b b, .ruletext b, .guess b, code b, q b").count()

        def check(page: Any) -> None:
            self.assertEqual(page.locator(".ruletext").text_content(), "Rule " + attack)
            self.assertEqual(page.locator(".guess").text_content(), "Guess " + attack)
            self.assertIn(attack, page.locator(".chips[role=radiogroup] label").first.text_content())
            self.assertEqual(page.locator(".taste code").text_content(), f"keepcool/styles/<b>bold.json · {attack}")
            self.assertIn(attack, page.locator(".warnbox").text_content())
            self.assertEqual(page.locator(".opts label").first.locator(".detail").text_content(), f"Adds “{attack}” · avoids “{attack}”")
            self.decide(page, "other")
            self.assertEqual(page.locator(".panel .chip", has_text="<img").count(), 1)
            page.locator(".panel .chip", has_text="<img").click()
            page.locator(".panel .btn.primary").click()
            self.assertEqual(made_of_markup(page), 0, "markup was made of the text")
            self.assertEqual(page.title(), "Proposed rule · KeepCool")
            answers, _ = self.send_it(page)
            self.assertEqual(answers["rule"]["defect"], attack)
            self.assertEqual(made_of_markup(page), 0)
            self.assertEqual(page.title(), "Proposed rule · KeepCool")

        self.at_both_sizes(check, prepare)

    def test_it_is_usable_with_the_keyboard(self) -> None:
        page = self.open_rule()
        page.locator("input[name=scope]").first.focus()
        page.keyboard.press("ArrowDown")  # a radio: the arrows move the choice
        self.assertTrue(page.locator("input[name=scope]").nth(1).is_checked())
        page.locator(".ev").first.focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.locator(".ov").count(), 1)
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('aria-label')"), "Close")
        page.keyboard.press("Escape")
        self.assertEqual(page.evaluate("document.activeElement.className"), "ev")  # back where it was
        page.locator(".actions [data-a=accept]").focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Change answer")
        page.locator(".taste [data-a=change]").focus()
        page.keyboard.press("Space")
        self.assertEqual(page.evaluate("document.activeElement.tagName"), "TEXTAREA")
        page.keyboard.press("Tab")  # Save
        page.keyboard.press("Enter")
        page.locator(".bar-actions .btn").focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.locator(".sheet .primary").evaluate("button => document.activeElement === button"), True)
        page.keyboard.press("Enter")
        page.wait_for_selector(".sentbanner")
        answers = formats.read(self.answers, "answers")["answers"]
        self.assertEqual(answers["rule"], {"decision": "accept", "scope": PROJECT, "not_evidence": []})
        self.assertEqual(answers["taste"], {"g1": {"decision": "change", "after": AFTER}})

    def test_on_a_phone_everything_that_can_be_pressed_is_large_enough(self) -> None:
        page = self.open_rule(PHONE)
        self.decide(page, "other")
        small = """() => [...document.querySelectorAll('button, label.pick, label.opt, textarea, input:not([type=radio]), summary')]
            .filter((element) => element.offsetParent !== null && !element.closest('.sr'))
            .map((element) => [element.tagName + '.' + element.className, element.getBoundingClientRect().height, element.getBoundingClientRect().width])
            .filter(([, height, width]) => height < 44 || width < 44)"""
        self.assertEqual(page.evaluate(small), [])
        page.locator(".ev").first.click()
        self.assertEqual(page.evaluate(small), [])
        page.keyboard.press("Escape")
        self.decide(page, "none")
        self.assertEqual(page.evaluate(small), [])

    def test_the_page_speaks_the_language_of_the_project(self) -> None:
        formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"language": "it"}})
        page = self.open_rule(PHONE)
        self.assertEqual(page.locator("h1").text_content(), "Stesso difetto in 2 giri")
        self.assertEqual(page.locator(".k").first.text_content(), "Secondo me:")
        self.assertEqual(page.locator(".actions .btn").all_text_contents(), ["Accetta", "Cambia", "Il difetto è un altro", "Niente regola"])
        self.assertEqual(page.locator(".taste h3").text_content(), "Direzione di gusto")
        self.assertEqual(self.count(page), "Regola: da decidere · Gusto: 0 su 1 decisi")
        self.assertEqual(page.locator("html").get_attribute("lang"), "it")

class Build(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve() / "garden"
        (self.project / "art").mkdir(parents=True)
        (self.project / "art" / "a.png").write_bytes(png())

    def test_the_page_of_a_round_is_in_its_folder(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        self.assertEqual(pages.build(self.project, folder, title="Plants", lead="Two lines", language="it"), folder)
        view = formats.read(folder / "data.json", "view")
        self.assertEqual((view["title"], view["lead"], view["language"], view["project"], view["round"]["round"]), ("Plants", "Two lines", "it", "garden", "plants-01"))
        for asset in filter(Path.is_file, pages.ASSETS.iterdir()):
            self.assertEqual((folder / asset.name).read_bytes(), asset.read_bytes())
        self.assertNotIn(str(self.project), (folder / "data.json").read_text(encoding="utf-8"))

    def test_preferences_not_written_as_they_should_are_refused(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        for reasons in ("dull", [3], [""]):
            with self.subTest(reasons=reasons):
                formats.write(self.project / "keepcool" / "keepcool.json", "config", {"pages": {"reasons": reasons}})
                with self.assertRaisesRegex(rounds.RoundError, "reasons"):
                    pages.build(self.project, folder, title="Plants")

    def replacing(self, **items: bytes) -> Path:
        """A round that replaced another, with the first of the pictures redone, and what else the folder holds."""
        art = self.project / "art"
        for name, content in items.items():
            (art / name).write_bytes(content)
        old = rounds.read(rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants"))["round"]
        (art / "a.png").write_bytes(png(GREEN))
        return rounds.create(
            self.project, kind="choose", source={"folder": "art"}, family="plants", replaces=old, redone={"a": {"why": "two objects", "how": "one"}, **({"cry": {"why": "clicks"}} if "cry.wav" in items else {})}, home=self.project.parent / "home"
        )

    def test_what_was_redone_is_taken_from_the_round(self) -> None:
        folder = self.replacing()
        pages.build(self.project, folder, title="Plants")
        redone = formats.read(folder / "data.json", "view")["redone"]
        self.assertEqual(redone, rounds.read(folder)["redone"])
        self.assertEqual((redone[0]["file"], redone[0]["why"], redone[0]["how"], redone[0]["pass"]), ("redone/1/a.png", "two objects", "one", 1))

    def test_what_is_given_takes_the_place_of_what_the_round_says(self) -> None:
        folder = self.replacing()
        given = [{"subject": "a", "file": "redone/1/a.png", "why": "mine"}]
        pages.build(self.project, folder, title="Plants", redone=given)
        self.assertEqual(formats.read(folder / "data.json", "view")["redone"], given)

    def test_a_sound_that_was_redone_is_listed_without_a_picture(self) -> None:
        folder = self.replacing(**{"cry.wav": wav()})
        pages.build(self.project, folder, title="Plants")
        redone = {entry["id"]: entry for entry in formats.read(folder / "data.json", "view")["redone"]}
        self.assertEqual((redone["cry"]["type"], redone["cry"]["why"]), ("audio", "clicks"))
        self.assertNotIn("file", redone["cry"])
        self.assertNotIn("frames", redone["cry"])
        self.assertIn("file", redone["a"])
        self.assertEqual(rounds.read(folder)["redone"][1]["file"], "redone/2/cry.wav")  # the round keeps it

    def test_a_round_that_redid_nothing_has_no_redone_in_its_page(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        pages.build(self.project, folder, title="Plants")
        self.assertNotIn("redone", formats.read(folder / "data.json", "view"))

    def test_the_checks_given_are_in_the_page(self) -> None:
        folder = rounds.create(self.project, kind="choose", source={"folder": "art"}, family="plants")
        pages.build(self.project, folder, title="Plants", checks={"a": [{"text": "Rule: two", "frame": 1}]})
        self.assertEqual(formats.read(folder / "data.json", "view")["checks"], {"a": [{"text": "Rule: two", "frame": 1}]})

    def test_every_language_has_every_word(self) -> None:
        text = (pages.ASSETS / "texts.js").read_text(encoding="utf-8")
        english, italian = text.split("const ITALIAN")

        def names(part: str) -> "list[str]":
            return sorted(set(re.findall(r"(?:^|[ {,])([a-zA-Z]+): (?=['({])", part)))

        self.assertGreater(len(names(english)), 100)
        self.assertEqual(names(english), names(italian.split("export const")[0]))


if __name__ == "__main__":
    unittest.main()
