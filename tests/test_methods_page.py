"""The page where the methods of reduction are compared, as a person uses it, in a real browser, on a phone (390 pixels) and on a desk (1440).

Needs Playwright with its Chromium; without it these tests are skipped.
"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from keepcool import formats, methods, pixel
from keepcool.methods import MethodsServer

from .pictures_for_tests import BLUE, GREEN, RED, png

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None  # type: ignore[assignment]

PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True}
DESK = {"viewport": {"width": 1440, "height": 900}}

#: The pictures: name, the size of what each method makes of it; the grid refuses all but the last.
SUBJECTS = (("potion", 17, 32), ("mushroom", 34, 32), ("shield", 32, 32), ("white-mushroom", 31, 32))
COLOURS = {"average": RED, "dominant": GREEN, "grid": BLUE}


def build(root: Path, *, scene: bool = False, odd: bool = False, make: Any = png, notes: "list[str] | None" = None, language: str = "en", subjects: Any = None, again: bool = True, refuse: str = "no grid of squares was found in the picture: the best is squares of about 63.7 pixels, but only 3% sure, and 50% is needed") -> "tuple[Path, str, Path]":
    """A project and the page of its comparison, as methods.open_page writes it, without drawing anything. make(colour, width, height) is the picture. odd: the grid refuses every picture, and the first two are of one subject."""
    project = root / "workshop"
    (project / "keepcool" / "styles").mkdir(parents=True)
    (project / "art").mkdir()
    formats.write(project / "keepcool" / "styles" / "icons.json", "style", {"prompt": "flat", "pixel": {"size": {"height": 32}}})
    config: dict = {"pages": {"language": language}}
    if scene:
        (project / "keepcool" / "scenes").mkdir()
        (project / "art" / "ring.png").write_bytes(make(RED, 32, 32))
        (project / "art" / "coin.png").write_bytes(make(BLUE, 32, 32))
        formats.write(project / "keepcool" / "scenes" / "belt.json", "scene", {"type": "row", "files": ["art/ring.png", "art/coin.png"], "position": 1, "gap": 4})
        config["scenes"] = {"icons": "belt"}
    formats.write(project / "keepcool" / "keepcool.json", "config", config)
    made = project / "keepcool" / "generated" / "compare-aaaaaaaa" / "made"
    chosen, result = [], {"methods": {}, "skipped": {}, "large": [], "warnings": []}
    for name in COLOURS:
        result["methods"][name] = {"folder": str(made / name), "files": [], "numbers": {}, "warnings": [], "refused": {}}
        (made / name).mkdir(parents=True)
    for position, (subject, width, height) in enumerate(subjects or SUBJECTS):
        original = project / "art" / f"{subject}.png"
        original.write_bytes(make(GREEN, 64, 64))
        chosen.append({"id": subject, "path": original, "subject": "potion", "seed": 11 + position} if odd and position < 2 else {"id": subject, "path": original, "subject": subject})
        for name, colour in COLOURS.items():
            if name == "grid" and (odd or position < len(subjects or SUBJECTS) - 1):
                result["methods"][name]["refused"][original.name] = refuse
                continue
            (made / name / f"{subject}.png").write_bytes(make(colour, width, height))
            result["methods"][name]["files"].append(str(made / name / f"{subject}.png"))
    folder, _ = methods._build(project, "aaaaaaaa", style="icons", family="icons", round_name="icons-01", chosen=chosen, result=result, size={"height": 32}, title="Which method of reduction?", lead=None, notes=notes, again=again)
    return project, "aaaaaaaa", folder


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
class Case(unittest.TestCase):
    scene = False
    odd = False
    notes: "list[str] | None" = None
    language = "en"
    subjects: Any = None
    again = True
    size: dict = DESK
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
        self.project, self.id, self.folder = build(self.root, scene=self.scene, odd=self.odd, notes=self.notes, language=self.language, subjects=self.subjects, again=self.again)
        self.answers = self.folder / "answers.json"
        view = formats.read(self.folder / "data.json", "methodsview")
        self.server = MethodsServer(view=view, compare_id=self.id, project=self.project, title="Which method of reduction?", home=self.root / "home")
        self.server.start()
        thread = threading.Thread(target=self.server.serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.stop)
        self.problems: "list[str]" = []
        self.addCleanup(self.no_problems)

    def open(self) -> Any:
        """The page in a browser of its own. Anything the browser complains about fails the test."""
        context = self.browser.new_context(**self.size)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("console", lambda message: self.problems.append(message.text) if message.type in ("error", "warning") else None)
        page.on("pageerror", lambda error: self.problems.append(str(error)))
        page.on("request", lambda request: self.problems.append(request.url) if not request.url.startswith((self.server.url, "data:", "blob:")) else None)
        page.goto(self.server.url)
        page.wait_for_selector(".bar-actions .btn, .sentbanner")
        self.settled(page)
        return page

    def settled(self, page: Any) -> None:
        """Waits until every picture has been fitted to its cell (the page does not allow a script in a string, so this asks again and again)."""
        for _ in range(100):
            if page.evaluate("[...document.querySelectorAll('canvas.screen')].every((c) => c.style.width)"):
                return
            page.wait_for_timeout(50)
        self.fail("the pictures were not fitted")

    def no_problems(self) -> None:
        self.assertEqual(self.problems, [], "the browser complained")

    def no_sideways_scroll(self, page: Any) -> None:
        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"), "the page is wider than the screen")

    def pick(self, page: Any, method: str, subject: str = "potion") -> None:
        page.locator(f'.subj[aria-label="{subject.replace("-", " ").capitalize()}"] .pic[data-pick="{method}"]').click()

    def sheet_send(self, page: Any) -> dict:
        page.locator(".sheet .primary").click()
        page.wait_for_selector(".sentbanner")
        return formats.read(self.answers, "answers")["answers"]


class Odd(Case):
    odd = True

    def test_a_method_that_refused_every_picture_has_no_column_and_the_page_says_so(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".mt.no").count(), 0)
        self.assertEqual(page.locator("p.small").all_inner_texts(), ["Found grid works on none of these pictures: they have no regular squares."])

    def test_two_pictures_of_one_subject_are_told_apart(self) -> None:
        page = self.open()
        self.assertEqual(page.locator(".subj > header").all_inner_texts()[:2], ["Potion\nseed 11", "Potion\nseed 12"])
        self.assertEqual(page.locator(".subj").nth(1).get_attribute("aria-label"), "Potion · seed 12")
        self.assertEqual(page.locator(".subj > header").nth(2).inner_text(), "Shield")


class Scenarios:
    """What a person does, on either size."""

    def test_a_row_for_each_picture_with_the_original_and_a_cell_for_each_method(self: Any) -> None:
        page = self.open()
        self.assertEqual(page.locator(".subj").count(), 4)
        row = page.locator(".subj").first
        self.assertEqual(row.locator(".mt").count(), 4)
        self.assertEqual(row.locator(".mt.orig .cap b").inner_text(), "Original")
        self.assertEqual(row.locator(".mt.orig .cap span").inner_text(), "64 × 64")
        cap = row.locator('.mt[data-m="average"] .cap')
        self.assertEqual((cap.locator("b").inner_text(), cap.locator("span").inner_text()), ("Average", "17 × 32 · 1 colour"))
        refused = row.locator('.mt.no[data-m="grid"]')
        self.assertIn("no regular squares", refused.inner_text())
        self.assertEqual(refused.locator(".cap b").inner_text(), "Found grid")
        self.assertEqual(page.locator(".subj").last.locator(".mt.no").count(), 0)  # the grid made a picture of the last one
        self.assertEqual(page.locator("details.det dt").all_text_contents(), ["Average", "Dominant colour", "Found grid"])
        self.assertFalse(page.locator("details.det").evaluate("(element) => element.open"))
        self.assertEqual(page.locator(".views button").all_inner_texts(), ["Enlarged", "Real size"])  # no scene: no tab in its place
        self.assertEqual(page.locator(".bar-count").inner_text(), "No method chosen")
        self.assertTrue(page.locator("#go").is_disabled())
        self.no_sideways_scroll(page)

    def test_touching_a_picture_chooses_its_method_for_every_picture_and_touching_again_takes_it_away(self: Any) -> None:
        page = self.open()
        self.pick(page, "dominant", "mushroom")
        self.assertEqual(page.locator(".mt.sel").count(), 4)
        self.assertEqual(page.locator(".mt.sel .pic[aria-pressed=true]").count(), 4)
        self.assertEqual(page.locator('.mt:not(.sel) .pic[aria-pressed=true]').count(), 0)
        self.assertEqual(page.locator(".bar-count").inner_text(), "Chosen: Dominant colour")
        self.assertTrue(page.locator("#go").is_enabled())
        self.assertTrue(page.locator(".mt.sel .vb").first.is_visible())  # the check mark and the outline say it, not only the colour
        self.assertFalse(page.locator(".mt:not(.sel) .vb").first.is_visible())
        self.assertIn("solid", page.locator(".mt.sel .pic").first.evaluate("(element) => getComputedStyle(element).outlineStyle"))
        self.pick(page, "grid", "white-mushroom")  # another method replaces it
        self.assertEqual(page.locator(".mt.sel").count(), 1)
        self.assertEqual(page.locator(".bar-count").inner_text(), "Chosen: Found grid (works on 1 of 4 pictures)")
        self.pick(page, "grid", "white-mushroom")
        self.assertEqual(page.locator(".mt.sel").count(), 0)
        self.assertEqual(page.locator(".bar-count").inner_text(), "No method chosen")
        self.assertTrue(page.locator("#go").is_disabled())
        self.no_sideways_scroll(page)

    def test_the_pictures_are_enlarged_by_a_whole_number_or_at_their_real_size(self: Any) -> None:
        page = self.open()
        widths = page.locator('.mt[data-m="average"] canvas').evaluate_all("(list) => list.map((c) => [c.width, c.height, parseFloat(c.style.width), parseFloat(c.style.height)])")
        for width, height, shown_width, shown_height in widths:
            self.assertEqual((shown_width / width, shown_height / height), (shown_width // width, shown_width // width))
            self.assertGreaterEqual(shown_width / width, 1)
        self.assertTrue(page.locator("canvas.px").first.is_visible())
        page.locator('.views button:has-text("Real size")').click()
        self.settled(page)
        for width, height, shown_width, shown_height in page.locator('.mt[data-m="average"] canvas').evaluate_all("(list) => list.map((c) => [c.width, c.height, parseFloat(c.style.width), parseFloat(c.style.height)])"):
            self.assertEqual((shown_width, shown_height), (width, height))
        self.assertEqual(page.locator(".views [aria-selected=true]").inner_text(), "Real size")
        self.no_sideways_scroll(page)

    def test_the_choice_is_asked_again_for_the_family_or_the_whole_style_and_sent_once(self: Any) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#note").fill("the outline holds")
        page.locator("#go").click()
        sheet = page.locator(".sheet")
        self.assertIn("Dominant colour", sheet.inner_text())
        self.assertEqual(sheet.locator("input[type=radio]").count(), 2)
        self.assertTrue(sheet.locator("input[type=radio]").first.is_checked())  # the family first
        self.assertIn("For the family “icons”", sheet.inner_text())
        self.no_sideways_scroll(page)
        sheet.locator("button:has-text('Back')").click()
        self.assertEqual(page.locator(".sheet").count(), 0)
        self.assertFalse(self.answers.exists())
        page.locator("#go").click()
        page.locator(".sheet label:has-text('whole style')").click()
        said = self.sheet_send(page)
        self.assertEqual(said, {"decision": "choose", "method": "dominant", "scope": "style", "note": "the outline holds"})
        banner = page.locator(".sentbanner").inner_text()
        self.assertIn("Dominant colour", banner)
        self.assertIn("whole style “icons”", banner)
        self.assertIn("Claude makes the reduction again", page.locator(".lead").inner_text())
        self.assertEqual(page.locator("h1").inner_text(), "Sent")
        self.no_sideways_scroll(page)
        page.reload()  # what was sent stays what the page says
        page.wait_for_selector(".sentbanner")
        self.assertIn("Dominant colour", page.locator(".sentbanner").inner_text())

    def test_the_family_is_the_choice_that_is_made_first(self: Any) -> None:
        page = self.open()
        self.pick(page, "average")
        page.locator("#go").click()
        self.assertEqual(self.sheet_send(page), {"decision": "choose", "method": "average", "scope": "family"})

    def test_none_is_good_is_sent_after_a_question_with_the_note(self: Any) -> None:
        page = self.open()
        page.locator("#note").fill("everything loses the outline")
        page.locator("#none").click()
        self.assertIn("everything loses the outline", page.locator(".sheet").inner_text())
        page.locator(".sheet button:has-text('Cancel')").click()
        self.assertFalse(self.answers.exists())
        page.locator("#none").click()
        self.assertEqual(self.sheet_send(page), {"decision": "none", "note": "everything loses the outline"})
        self.assertIn("No method is good", page.locator(".sentbanner").inner_text())
        self.assertIn("everything loses the outline", page.locator(".quote").inner_text())

    def test_the_choice_and_the_note_are_kept_as_a_draft(self: Any) -> None:
        page = self.open()
        self.pick(page, "average", "shield")
        page.locator("#note").fill("later")
        page.locator(".bar-status", has_text="Draft saved").wait_for()
        page.reload()
        page.wait_for_selector(".bar-actions .btn")
        self.assertEqual(page.locator(".mt.sel").count(), 4)
        self.assertEqual(page.locator("#note").input_value(), "later")

    def test_the_large_view_goes_through_the_pictures_and_chooses_a_method(self: Any) -> None:
        page = self.open()
        page.locator('.subj >> nth=0 >> .exp').first.click()
        big = page.locator(".ov.big")
        big.wait_for()
        self.assertEqual(big.locator(".big-title strong").inner_text(), "Potion")
        self.assertIn("Average", big.locator(".big-title small").inner_text())
        big.locator(".verd .btn", has_text="Choose this method").click()
        big.locator(".x").click()
        self.assertEqual(page.locator(".mt.sel").count(), 4)
        self.assertEqual(page.locator(".bar-count").inner_text(), "Chosen: Average")

    def test_the_page_is_used_from_the_keyboard(self: Any) -> None:
        page = self.open()
        page.locator('.subj >> nth=0 >> .pic[data-pick="dominant"]').focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.locator(".mt.sel").count(), 4)
        page.keyboard.press("Space")
        self.assertEqual(page.locator(".mt.sel").count(), 0)
        page.keyboard.press("Enter")
        page.locator("#go").focus()
        page.keyboard.press("Enter")
        self.assertEqual(page.locator(".sheet").count(), 1)
        self.assertTrue(page.evaluate("document.activeElement.closest('.sheet') !== null"))
        page.keyboard.press("Escape")
        self.assertEqual(page.locator(".sheet").count(), 0)
        page.locator('.views [aria-selected=true]').focus()
        page.keyboard.press("ArrowRight")
        self.assertEqual(page.locator(".views [aria-selected=true]").inner_text(), "Real size")
        self.assertEqual(page.locator('.views [role=tab]').first.get_attribute("tabindex"), "-1")
        self.assertEqual(page.locator("[role=tabpanel]").get_attribute("aria-label"), "Real size")
        self.assertTrue(all(label for label in page.locator(".pic[data-pick]").evaluate_all("(list) => list.map((b) => b.getAttribute('aria-label'))")))

    def test_the_page_that_was_answered_elsewhere_says_so(self: Any) -> None:
        page = self.open()
        self.pick(page, "average")
        # The choice reaches the server as a draft before the answer from elsewhere comes: a draft that came after it would be the first
        # to find the page closed, and the page would close the sheet before the answer below is sent from it.
        page.locator(".bar-status", has_text="Draft saved").wait_for()
        code = json.loads(page.evaluate("fetch('api/state').then((r) => r.text())"))["code"]
        page.evaluate("(code) => fetch('api/submit', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code, answers: {decision: 'none'}})})", code)
        page.locator("#go").click()
        page.locator(".sheet .primary").click()
        page.wait_for_selector(".sentbanner")
        self.problems[:] = [problem for problem in self.problems if "409" not in problem]  # the browser says so of the answer that came too late
        self.assertIn("No method is good", page.locator(".sentbanner").inner_text())
        self.assertIn("already been sent", page.locator("p.mut").first.inner_text())


    def test_a_picture_reached_with_the_tab_key_is_not_left_under_the_bar(self: Any) -> None:
        page = self.open()
        page.locator('.subj >> nth=0 >> .pic[data-pick="average"]').focus()
        for _ in range(14):
            page.keyboard.press("Tab")
            gap = page.evaluate("(() => { const at = document.activeElement.getBoundingClientRect(); return document.querySelector('.bar').getBoundingClientRect().top - at.bottom; })()")
            self.assertGreaterEqual(gap, -1, "the picture that has the focus is under the bar")

    def test_the_sheet_says_that_the_choice_for_the_style_also_replaces_what_the_family_has_of_its_own(self: Any) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#go").click()
        self.assertEqual(page.locator(".sheet .opt").nth(1).locator("small").inner_text(), "It holds for every family that has no method of its own. It also replaces the method that this family has of its own.")
        self.assertNotIn("also replaces", page.locator(".sheet .opt").first.inner_text())

    def test_a_page_that_is_sent_from_another_window_does_not_ask_about_what_is_not_sent_any_more(self: Any) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#go").click()
        page.locator(".sheet").wait_for()
        code = json.loads(page.evaluate("fetch('api/state').then((r) => r.text())"))["code"]
        page.evaluate("(code) => fetch('api/submit', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code, answers: {decision: 'none'}})})", code)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the person comes back to this window
        page.wait_for_selector(".sentbanner")
        page.wait_for_timeout(400)
        self.problems[:] = [problem for problem in self.problems if "409" not in problem]  # the browser says so of a draft that came too late
        self.assertEqual(page.locator(".sheet").count(), 0, page.locator(".sheet").all_inner_texts())
        self.assertIn("No method is good", page.locator(".sentbanner").inner_text())


class OnAPhone(Scenarios, Case):
    size = PHONE


class OnADesk(Scenarios, Case):
    size = DESK


class Notes(Case):
    notes = [
        "only the first 6 of 10 pictures are compared (--most raises it, up to 24)",
        'the scene "belt" is drawn by a command of the project, which is not run here: there is no "in its place" tab',
        "2 pictures left out (a, b): the reduce step is off for them, so a method chosen here would not change them",
    ]

    def test_what_was_left_out_is_said_on_the_page_in_english(self) -> None:
        page = self.open()
        self.assertEqual(
            page.locator("p.note").all_inner_texts(),
            [
                "Only the first 6 of 10 pictures are compared. You can ask for up to 24.",
                "The scene “belt” is drawn by a command of the project, which is not run here: there is no “In their place” tab.",
                "2 pictures are left out (a, b): the reduce step is off for them, so a method chosen here would change nothing.",
            ],
        )
        self.assertEqual(page.title(), "Which method of reduction? · KeepCool")
        self.no_sideways_scroll(page)


class InItalian(Case):
    language = "it"
    notes = ["only the first 1 of 2 pictures are compared"]

    def test_the_page_the_tab_and_the_notes_speak_italian_with_the_plural_that_follows_the_first_number(self) -> None:
        page = self.open()
        self.assertEqual(page.title(), "Quale metodo di riduzione? · KeepCool")
        self.assertEqual(page.locator("p.note").all_inner_texts(), ["È messa a confronto solo la prima immagine su 2."])
        self.pick(page, "grid", "white-mushroom")
        self.assertEqual(page.locator(".bar-count").inner_text(), "Scelto: Griglia trovata (riesce su 1 immagine su 4)")
        page.locator("#go").click()
        self.assertIn("Sostituisce anche il metodo che questa famiglia ha di suo.", page.locator(".sheet").inner_text())


class WithNoNewRound(Case):
    again = False

    def test_the_sent_page_says_that_the_choice_is_kept_and_does_not_promise_a_new_round(self) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#go").click()
        self.sheet_send(page)
        lead = page.locator(".lead").inner_text()
        self.assertIn("kept in the style", lead)
        self.assertNotIn("new round", lead)
        self.assertNotIn("makes the reduction again", lead)


class WithNoNewRoundInItalian(Case):
    language = "it"
    again = False

    def test_the_sent_page_says_it_in_italian_too(self) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#go").click()
        self.sheet_send(page)
        lead = page.locator(".lead").inner_text()
        self.assertIn("resta nello stile", lead)
        self.assertNotIn("giro nuovo", lead)


class WithANewRoundInItalian(Case):
    language = "it"

    def test_the_sent_page_promises_the_new_round_when_it_will_be_made(self) -> None:
        page = self.open()
        self.pick(page, "dominant")
        page.locator("#go").click()
        self.sheet_send(page)
        self.assertIn("giro nuovo", page.locator(".lead").inner_text())


class WideRealSize(Case):
    subjects = (("potion", 300, 32), ("mushroom", 300, 32), ("shield", 300, 32), ("white-mushroom", 300, 32))

    def test_a_picture_wider_than_its_cell_scrolls_inside_the_cell_and_is_not_cut(self) -> None:
        for size in (PHONE, DESK):
            with self.subTest(size["viewport"]["width"]):
                self.size = size
                page = self.open()
                page.locator('.views button:has-text("Real size")').click()
                self.settled(page)
                pic = page.locator('.subj >> nth=0 >> .pic[data-pick="average"]')
                numbers = pic.evaluate("(element) => { const canvas = element.querySelector('canvas').getBoundingClientRect(); const cell = element.getBoundingClientRect(); return {wide: element.scrollWidth > element.clientWidth + 2, left: canvas.left - cell.left}; }")
                self.assertTrue(numbers["wide"], "the picture is not wider than its cell")
                self.assertGreaterEqual(numbers["left"], -1, "the left of the picture is cut")
                self.assertGreater(pic.evaluate("(element) => { element.scrollLeft = 10000; return element.scrollLeft; }"), 0)
                self.no_sideways_scroll(page)


class InTheirPlace(Case):
    scene = True

    def test_a_scene_of_the_family_adds_the_tab_and_puts_the_picture_in_it(self) -> None:
        # The page of the second size starts from the draft that the first one has saved by then, or from none if it has not arrived
        # yet: it touches another method, which is then the one chosen whichever it started from.
        for size, method in ((PHONE, "dominant"), (DESK, "average")):
            with self.subTest(size["viewport"]["width"]):
                self.size = size
                page = self.open()
                self.assertEqual(page.locator(".views button").all_inner_texts(), ["Enlarged", "Real size", "In their place"])
                page.locator('.views button:has-text("In their place")').click()
                self.settled(page)
                first = page.locator('.mt[data-m="average"] canvas').first
                self.assertEqual(first.evaluate("(c) => c.width"), 32 + 4 + 17 + 4 + 32)  # the picture stands in a row with the two that exist already
                self.pick(page, method)
                self.assertEqual(page.locator(".mt.sel").count(), 4)
                self.no_sideways_scroll(page)


if __name__ == "__main__":
    unittest.main()
