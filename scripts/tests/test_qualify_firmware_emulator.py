#!/usr/bin/env python3
"""Check that a successful emulator process exit alone cannot qualify an image."""

from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from ci.qualify_firmware_emulator import qualify_image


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


if __name__ == "__main__":
    unittest.main()
