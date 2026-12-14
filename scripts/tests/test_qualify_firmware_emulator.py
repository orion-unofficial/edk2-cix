#!/usr/bin/env python3
"""Check that a successful emulator process exit alone cannot qualify an image."""

from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest
from unittest.mock import patch

from ci.qualify_firmware_emulator import CPU_SOURCE, apply_extended_overlay, qualify_image


class FirmwareEmulatorTests(unittest.TestCase):
    def check_output(self, output, profile="standard"):
        with patch("ci.qualify_firmware_emulator.command",
                   return_value=subprocess.CompletedProcess([], 0, output)), patch("builtins.print"):
            qualify_image(Path("emulator"), Path("image"), Path("bl2"), {}, profile)

    def test_standard_requires_bl31_entry(self):
        self.check_output("-- reached 0x80200000 after 178 instructions, 0 ms\naudit: 22 returns checked, 0 faults")
        for output in (
            "-- undefined at 0x802048a4 after 5000 instructions, 0 ms\naudit: 22 returns checked, 0 faults",
            "-- reached 0x80200000 after 178 instructions, 0 ms\naudit: 22 returns checked, 1 faults",
            "-- reached 0x80200000 after 178 instructions, 0 ms\naudit: 0 returns checked, 0 faults",
            "-- reached 0x80200000 after 178 instructions, 0 ms",
        ):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "execution boundary"):
                self.check_output(output)

    def test_extended_requires_real_exit_from_el3(self):
        self.check_output("-- eret to EL1 at 0x80500000 after 579 instructions, 0 ms\naudit: 34 returns checked, 0 faults",
                          profile="extended")
        with self.assertRaisesRegex(ValueError, "execution boundary"):
            self.check_output("-- reached 0x80200000 after 178 instructions, 0 ms\naudit: 22 returns checked, 0 faults",
                              profile="extended")

    def test_extended_overlay_requires_patch_preimage_postimage_and_worktree(self):
        before = b"before\n"
        after = b"after\n"
        patch_bytes = "".join(unified_diff(
            before.decode().splitlines(keepends=True), after.decode().splitlines(keepends=True),
            fromfile=f"a/{CPU_SOURCE}", tofile=f"b/{CPU_SOURCE}",
        )).encode()
        # Git tree for one 100644 emu/src/a64/cpu.rs with bytes "after\n".
        expected_tree = "ef82b285bb06c9244ea73565ec2a4a76793401c5"
        overlay = {
            "patch_sha256": sha256(patch_bytes).hexdigest(),
            "cpu_preimage_sha256": sha256(before).hexdigest(),
            "cpu_postimage_sha256": sha256(after).hexdigest(),
            "tree": expected_tree,
        }
        for field, failure in (
            (None, None),
            ("patch_sha256", "reviewed patch"),
            ("cpu_preimage_sha256", "exact pinned preimage"),
            ("cpu_postimage_sha256", "reviewed postimage"),
            ("tree", "reviewed subtree"),
        ):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = root / CPU_SOURCE
                source.parent.mkdir(parents=True)
                source.write_bytes(before)
                source.chmod(0o644)
                patch_path = root / "test.patch"
                patch_path.write_bytes(patch_bytes)
                if failure:
                    with self.assertRaisesRegex(ValueError, failure):
                        apply_extended_overlay(root, patch_path, {**overlay, field: "0" * len(overlay[field])})
                else:
                    self.assertEqual(apply_extended_overlay(root, patch_path, overlay), expected_tree)
                    self.assertEqual(source.read_bytes(), after)


if __name__ == "__main__":
    unittest.main()
