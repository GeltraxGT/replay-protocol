"""Contract tests for the web demo (slice C).

The demo is a static timeline scrub through an embedded sample capsule.
These tests pin: files exist, zero external resources, the required
controls/labels are present, and the embedded capsule is a well-formed
replay-capsule/1 document whose hash chain verifies and whose replay
diverges exactly at the discount bug.
"""

import base64
import hashlib
import json
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
INDEX = WEB / "index.html"
CSS = WEB / "replay.css"
JS = WEB / "replay.js"


def read(path):
    return path.read_text(encoding="utf-8")


def extract_json(js, begin, end, declaration):
    block = js.split(begin)[1].split(end)[0].strip()
    assert block.startswith(declaration), block[:80]
    return json.loads(block[len(declaration):].strip().removesuffix(";"))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


class FilesExistTest(unittest.TestCase):
    def test_demo_files_exist(self):
        for path in (INDEX, CSS, JS):
            self.assertTrue(path.is_file(), f"missing {path}")
            self.assertGreater(path.stat().st_size, 0, f"empty {path}")

    def test_index_references_only_local_assets(self):
        html = read(INDEX)
        refs = re.findall(r'(?:src|href)="([^"]+)"', html)
        self.assertEqual(sorted(refs), ["data:,", "replay.css", "replay.js"])


class NoExternalResourcesTest(unittest.TestCase):
    def test_no_external_urls_anywhere(self):
        for path in (INDEX, CSS, JS):
            text = read(path)
            self.assertNotRegex(text, r"https?://", f"external URL in {path.name}")
            self.assertNotRegex(text, r'(?:src|href)="//', f"protocol-relative URL in {path.name}")
            self.assertNotIn("@import", text, f"@import in {path.name}")
            self.assertNotRegex(text, r"url\(\s*['\"]?https?:", f"remote url() in {path.name}")

    def test_no_external_fonts_or_cdns(self):
        for path in (INDEX, CSS, JS):
            text = read(path).lower()
            for needle in ("fonts.googleapis", "cdn.", "unpkg", "jsdelivr"):
                self.assertNotIn(needle, text, f"{needle} in {path.name}")


class RequiredUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read(INDEX)
        cls.css = read(CSS)
        cls.js = read(JS)

    def test_loading_skeleton_first(self):
        # Skeleton is in the initial HTML, before the (hidden) app,
        # so first paint is never blank.
        self.assertIn('id="loading-skeleton"', self.html)
        self.assertLess(self.html.index('id="loading-skeleton"'),
                        self.html.index('id="app"'))
        self.assertIn('<main id="app" hidden>', self.html)
        self.assertIn("Loading recorded capsule", self.html)

    def test_required_ids(self):
        for element_id in (
            "loading-skeleton", "app", "play-pause", "step-prev",
            "step-next", "scrub", "cursor-label", "compare-toggle",
            "divergence-banner", "event-list", "event-detail",
            "event-detail-json", "request-panel", "response-panel",
            "comparison-panel", "comparison-recorded",
            "comparison-replayed", "honest-label",
        ):
            self.assertIn(f'id="{element_id}"', self.html, element_id)
        # Divergence marker is created by JS on the diverging event.
        self.assertIn('"divergence-marker"', self.js)

    def test_honest_label_verbatim(self):
        self.assertIn("recorded sample capsule — simulation of replay",
                      self.html)
        self.assertIn("recorded sample capsule — simulation of replay",
                      self.js)

    def test_transport_and_scrub_controls(self):
        self.assertIn('aria-label="Play timeline"', self.html)
        self.assertIn('aria-label="Step to previous event"', self.html)
        self.assertIn('aria-label="Step to next event"', self.html)
        scrub = re.search(r'<input type="range" id="scrub"[^>]*>', self.html)
        self.assertIsNotNone(scrub)
        self.assertIn('min="0"', scrub.group(0))
        self.assertIn('max="9"', scrub.group(0))
        self.assertIn("Compare replay with fixed code", self.html)
        self.assertIn('type="checkbox" id="compare-toggle"', self.html)

    def test_keyboard_and_reduced_motion(self):
        for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
            self.assertIn(f'"{key}"', self.js)
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("prefers-reduced-motion", self.js)
        self.assertIn(":focus-visible", self.css)

    def test_state_is_pure_function_of_cursor(self):
        self.assertIn("function render()", self.js)
        self.assertIn("pure function of the cursor", self.js)


class EmbeddedCapsuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read(JS)
        cls.capsule = extract_json(
            cls.js, "/* BEGIN SAMPLE CAPSULE */",
            "/* END SAMPLE CAPSULE */", "const CAPSULE =")
        cls.replay = extract_json(
            cls.js, "/* BEGIN REPLAY EVENTS */",
            "/* END REPLAY EVENTS */", "const REPLAY_EVENTS =")

    def test_capsule_format_and_request(self):
        cap = self.capsule
        self.assertEqual(cap["format"], "replay-capsule/1")
        self.assertTrue(cap["id"])
        self.assertTrue(cap["created_at"].endswith("Z"))
        self.assertEqual(cap["request"]["method"], "POST")
        self.assertEqual(cap["request"]["path"], "/checkout")
        body = json.loads(base64.b64decode(cap["request"]["body_b64"]))
        self.assertEqual(body["discount_code"], "SAVE10")

    def test_embedded_events_count_and_kinds(self):
        events = self.capsule["events"]
        self.assertEqual(len(events), 9)
        self.assertEqual([e["seq"] for e in events], list(range(1, 10)))
        self.assertEqual(
            [e["kind"] for e in events],
            ["clock", "uuid", "random", "downstream", "downstream",
             "log", "downstream", "log", "response"])
        self.assertEqual(
            [e["name"] for e in events],
            ["time.now", "uuid.uuid4", "random.random",
             "inventory.reserve", "pricing.quote", "discount.applied",
             "payments.charge", "checkout.failed", "http.response"])
        self.assertEqual(self.capsule["integrity"]["event_count"], 9)

    def test_hash_chain_verifies(self):
        prev = ""
        for event in self.capsule["events"]:
            bare = {k: event[k] for k in ("seq", "kind", "name", "data")}
            expected = hashlib.sha256(
                (prev + canonical(bare)).encode("utf-8")).hexdigest()
            self.assertEqual(event["hash"], expected,
                             f"hash mismatch at seq {event['seq']}")
            prev = event["hash"]
        self.assertEqual(self.capsule["integrity"]["head_hash"], prev)

    def test_discount_bug_and_recorded_500(self):
        discount = self.capsule["events"][5]["data"]
        self.assertEqual(discount["percent"], 10)
        # Bug: 10 applied instead of 0.10 on a $120.00 subtotal.
        self.assertEqual(discount["discount_cents"], 120000)
        self.assertEqual(discount["total_cents"], -108000)
        self.assertEqual(self.capsule["response"]["status"], 500)
        body = json.loads(base64.b64decode(self.capsule["response"]["body_b64"]))
        self.assertEqual(body["error"], "checkout_failed")

    def test_replay_diverges_at_discount_event(self):
        recorded = self.capsule["events"]
        self.assertEqual(len(self.replay), len(recorded))
        divergence = None
        for rec, rep in zip(recorded, self.replay):
            self.assertEqual(rec["seq"], rep["seq"])
            if (rec["kind"] != rep["kind"] or rec["name"] != rep["name"]
                    or canonical(rec["data"]) != canonical(rep["data"])):
                divergence = rec["seq"]
                break
        self.assertEqual(divergence, 6)
        fixed = self.replay[5]["data"]
        self.assertEqual(fixed["discount_cents"], 1200)
        self.assertEqual(fixed["total_cents"], 10800)
        self.assertEqual(self.replay[-1]["data"]["status"], 200)


if __name__ == "__main__":
    unittest.main()
