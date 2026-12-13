#!/usr/bin/env python3
"""Catch unpublished guide chapters and obsolete build instructions."""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "docs" / "src"


class DocumentationPolicyTests(unittest.TestCase):
    def test_all_chapters_are_indexed_once(self):
        summary = (BOOK / "SUMMARY.md").read_text(encoding="utf-8")
        chapters = re.findall(r"\]\(([^)]+\.md)\)", summary)
        expected = [p.relative_to(BOOK).as_posix() for p in BOOK.rglob("*.md") if p.name != "SUMMARY.md"]
        self.assertCountEqual(chapters, expected)

    def test_documented_build_targets_and_emulator_options(self):
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        build = (BOOK / "build.md").read_text(encoding="utf-8")
        options = (BOOK / "build-variables.md").read_text(encoding="utf-8")
        targets = set(re.findall(r"(?m)(?:^|`)make ([a-z][-a-z0-9]*)\b", build + options))
        declared = re.findall(r"(?m)^([a-z][-a-z0-9 ]*):", makefile)
        self.assertEqual(targets - set(" ".join(declared).split()), set())
        selectors = set(re.findall(r"\$\((EMULATOR_[A-Z_]+)\)", makefile))
        self.assertEqual(selectors, set(re.findall(r"`(EMULATOR_[A-Z_]+)`", options)))
        for name in selectors:
            with self.subTest(option=name):
                self.assertIn(f"{name}=", build)


if __name__ == "__main__":
    unittest.main()
