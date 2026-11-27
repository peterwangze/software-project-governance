"""REL-108 S0 — the protocol pin is anchored by first/last markers, not line numbers.

Design: .governance/materials/REL-108/design-0.102.1.md §S0. The frozen span and
``content_sha256`` stay as they are; only the anchor kind changes. Red tests
build on temporary copies; the protocol file itself is never edited.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s0_marker_pin.py -q
"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

_INFRA_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_INFRA_DIR))

from tests.test_contracts import _pinned_source_text  # noqa: E402

_MANIFEST_PATH = _INFRA_DIR / "fixtures" / "m0" / "manifest.json"
#: infra → software-project-governance → skills → checkout root.
_REPO_ROOT = _INFRA_DIR.parents[2]
_PROTOCOL_PATH = "skills/software-project-governance/references/behavior-protocol.md"

_START = "BEGIN 4.6"
_END = "END 4.6"


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _protocol_source(manifest):
    return next(source for source in manifest["pin_revision"]["sources"]
                if source["path"] == _PROTOCOL_PATH)


class MarkerAnchorTests(unittest.TestCase):
    """The third anchor kind: the inclusive span between one start and one end marker."""

    pin = {"markers": {"start": _START, "end": _END}, "line_span": [1, 2]}
    span = f"{_START}\nfirst\n\n#### Rule\nlast\n{_END}"

    def test_marker_span_survives_line_insertions_before_and_after(self):
        before, after = "preamble\n" * 3, "\n5. **Commit** ——\nepilogue"
        for text in (before + self.span + after,
                     before + "more preamble\n" + self.span + after + "\ntail"):
            with self.subTest(text=text):
                self.assertEqual(_pinned_source_text(self.pin, text), self.span)

    def test_marker_span_raises_when_a_marker_is_missing_or_duplicated(self):
        for example in (self.span.replace(_START + "\n", ""),   # missing start
                        self.span.removesuffix("\n" + _END),     # missing end
                        _START + "\n" + self.span,               # duplicated start
                        self.span + "\n" + _END):                # duplicated end
            with self.subTest(example=example):
                with self.assertRaises(ValueError):
                    _pinned_source_text(self.pin, example)

    def test_marker_span_follows_edits_between_the_markers(self):
        cases = {
            "inserted": f"{_START}\nnew line\nfirst\n\n#### Rule\nlast\n{_END}",
            "removed": f"{_START}\n\n#### Rule\nlast\n{_END}",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                pinned = _pinned_source_text(self.pin, text)
                start = text.index(_START)
                end = text.index(_END) + len(_END)
                self.assertEqual(pinned, text[start:end])
                self.assertNotEqual(pinned, self.span)


class ProtocolPinMarkerTests(unittest.TestCase):
    """The frozen protocol pin declares the two unique protocol lines as markers."""

    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        cls.source = _protocol_source(cls.manifest)
        cls.text = (_REPO_ROOT / _PROTOCOL_PATH).read_text(encoding="utf-8")
        cls.lines = cls.text.splitlines()

    def setUp(self):
        start, end = self.lines.index(self.source["markers"]["start"]), \
            self.lines.index(self.source["markers"]["end"])
        self.start, self.end = start, end

    def test_protocol_pin_declares_unique_markers(self):
        markers = self.source["markers"]
        self.assertTrue(markers["start"] and markers["end"])
        self.assertEqual(self.lines.count(markers["start"]), 1)
        self.assertEqual(self.lines.count(markers["end"]), 1)
        self.assertLess(self.start, self.end)
        self.assertEqual(len(self.source["line_span"]), 2)

    def test_protocol_pin_still_resolves_to_the_frozen_digest(self):
        pinned = _pinned_source_text(self.source, self.text)
        self.assertEqual(_sha256(pinned), self.source["content_sha256"])
        self.assertEqual(pinned.splitlines()[0], self.source["markers"]["start"])
        self.assertEqual(pinned.splitlines()[-1], self.source["markers"]["end"])
        self.assertEqual(len(pinned.splitlines()), self.end - self.start + 1)

    def test_protocol_pin_survives_insertions_outside_the_markers(self):
        shifted = (self.lines[:self.start] + ["<!-- inserted before the pin -->"] * 4
                   + self.lines[self.start:self.end + 1]
                   + ["<!-- inserted after the pin -->"] * 2 + self.lines[self.end + 1:])
        with tempfile.TemporaryDirectory() as workspace:
            copy = Path(workspace) / "behavior-protocol.md"
            copy.write_text("\n".join(shifted) + "\n", encoding="utf-8")
            pinned = _pinned_source_text(self.source, copy.read_text(encoding="utf-8"))
        self.assertEqual(_sha256(pinned), self.source["content_sha256"])

    def test_protocol_pin_changes_when_the_marked_span_is_edited(self):
        cases = {
            "inserted between markers": self.lines[:self.start + 1]
            + ["<!-- inserted inside the pin -->"] + self.lines[self.start + 1:],
            "removed between markers": self.lines[:self.start + 1] + self.lines[self.start + 2:],
        }
        for name, edited in cases.items():
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory() as workspace:
                    copy = Path(workspace) / "behavior-protocol.md"
                    copy.write_text("\n".join(edited) + "\n", encoding="utf-8")
                    pinned = _pinned_source_text(self.source, copy.read_text(encoding="utf-8"))
                self.assertNotEqual(_sha256(pinned), self.source["content_sha256"])

    def test_span_hash_recipe_documents_marker_selection(self):
        recipe = self.manifest["pin_revision"]["span_hash_recipe"]
        self.assertIn("marker", recipe.lower())


class LegacyLineSpanAnchorTests(unittest.TestCase):
    """S0 keeps the historical 1-based inclusive line-span anchor for pins without markers."""

    def test_line_span_anchor_stays_one_based_and_inclusive(self):
        text = "a\nb\nc\nd"
        self.assertEqual(_pinned_source_text({"line_span": [2, 3]}, text), "b\nc")
        self.assertEqual(_pinned_source_text({"line_span": [1, 4]}, text), text)


if __name__ == "__main__":
    unittest.main()
