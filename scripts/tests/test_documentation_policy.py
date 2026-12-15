#!/usr/bin/env python3
"""Catch unpublished guide chapters and obsolete build instructions."""

import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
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
        chapters = (
            "build.md", "build-variables.md", "debug.md", "features.md",
            "install.md", "release-qualification.md", "vendor-replay.md",
        )
        guide = "\n".join((BOOK / page).read_text(encoding="utf-8") for page in chapters)
        targets = set(re.findall(r"(?m)(?:^|`)make ([a-z][-a-z0-9]*)\b", guide))
        declared = re.findall(r"(?m)^([a-z][-a-z0-9 ]*):", makefile)
        self.assertEqual(targets - set(" ".join(declared).split()), set())
        self.assertNotRegex(guide, r"(?m)(?:^|`)make\s+-C\s+src")
        self.assertNotRegex(guide, r"\bedk2-(?:install|console)\b")

        for name in set(re.findall(r"\$\((EMULATOR_[A-Z_]+)\)", makefile)):
            with self.subTest(option=name):
                self.assertIn(f"{name}=", guide)

    def test_build_and_stage_examples_select_the_same_firmware(self):
        build = (BOOK / "build.md").read_text(encoding="utf-8")
        install = (BOOK / "install.md").read_text(encoding="utf-8")
        continued_line = "\\\n"
        build_args = next(line for line in build.replace(continued_line, "").splitlines()
                          if line.startswith("make build "))
        stage_args = next(line for line in install.replace(continued_line, "").splitlines()
                          if line.startswith("make buildbox-firmware-stage "))
        release = re.search(r"(?m)^release=([^\s]+)$", install)
        self.assertIsNotNone(release)
        stage_args = stage_args.replace("$release", release[1])
        self.assertCountEqual(shlex.split(build_args)[2:], shlex.split(stage_args)[2:])

    def test_documented_manifest_check_rejects_a_mismatched_copy(self):
        install = (BOOK / "install.md").read_text(encoding="utf-8")
        verifier = re.search(r"(?s)python3 - [^\n]+ <<'PYTHON'\n(.*?)\nPYTHON", install)
        self.assertIsNotNone(verifier)
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory)
            files = ("cix_flash_all.bin", "FlashUpdate.efi", "startup.nsh")
            hashes = {}
            for name in files:
                data = name.encode()
                (payload / name).write_bytes(data)
                hashes[name] = hashlib.sha256(data).hexdigest()
            (payload / "payload-manifest.json").write_text(json.dumps({"sha256": hashes}))
            command = [sys.executable, "-", directory]
            result = subprocess.run(command, input=verifier[1], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for flag in ("offline_only", "full_image_only"):
                (payload / "payload-manifest.json").write_text(json.dumps({"sha256": hashes, flag: True}))
                result = subprocess.run(command, input=verifier[1], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Do not flash", result.stderr)
            (payload / "payload-manifest.json").write_text(json.dumps({"sha256": hashes}))
            (payload / "cix_flash_all.bin").write_bytes(b"different image")
            result = subprocess.run(command, input=verifier[1], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SHA-256 mismatch: cix_flash_all.bin", result.stderr)

    def test_rendered_tree_example_names_its_context(self):
        overlays = (BOOK / "custom-acpi-overlays.md").read_text(encoding="utf-8")
        self.assertRegex(
            overlays,
            r"(?s)From the root of a \*\*rendered firmware source tree\*\*[^\n]*"
            r"\s+```sh\nmake -C src check-custom-acpi-overlays",
        )


if __name__ == "__main__":
    unittest.main()
