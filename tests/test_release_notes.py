from pathlib import Path
import unittest

from lib.app_version import DISPLAY_VERSION
from lib.release_notes import parse_release_notes


class ReleaseNotesTests(unittest.TestCase):
    def test_both_changelogs_show_the_current_public_version(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("CHANGELOG.md", "CHANGELOG.ru.md"):
            with self.subTest(language=name):
                releases = parse_release_notes((root / name).read_text(encoding="utf-8"), DISPLAY_VERSION)
                self.assertGreaterEqual(len(releases), 2)
                release = releases[0]
                self.assertEqual(release["version"], f"v{DISPLAY_VERSION}")
                self.assertTrue(release["current"])
                self.assertFalse(releases[1]["current"])

    def test_matches_version_tokens_exactly_and_allows_missing_dates(self):
        notes = "## [v1.6.2.1] — 2026-11-05\n- Legacy\n## [v1.6.2] / [v1.6.1]\n- Combined"
        old, combined = parse_release_notes(notes, "v1.6.2")
        self.assertFalse(old["current"])
        self.assertTrue(combined["current"])
        self.assertEqual(combined["date"], "")

    def test_fallback_escapes_html_and_preserves_readable_inline_formatting(self):
        notes = "# Заметки\n- **Запустите `echo <tag>`**\n  - [Справка](https://example.org) & <img src=x>"
        entry, = parse_release_notes(notes, "2.0.8")
        self.assertEqual((entry["version"], entry["date"], entry["current"]), ("", "", False))
        body = entry["body"]
        for fragment in ("#fbbf24", "#818cf8", "#38bdf8", "#ffffff", "Consolas", "Заметки",
                         "echo &lt;tag&gt;", "Справка &amp; &lt;img src=x&gt;"):
            self.assertIn(fragment, body)
        self.assertNotIn("https://example.org", body)
        self.assertNotIn("<img", body)
