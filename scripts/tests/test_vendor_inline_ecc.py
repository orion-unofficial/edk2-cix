"""Input admission and opt-in exact vendor SE software-path regression."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from ci.probe_vendor_inline_ecc import LEGACY, MS_R1, load, priming_passed, probe, probe_ms_r1, qualified_image


class VendorInlineEccInputTests(unittest.TestCase):
    def test_priming_interlock_requires_all_active_results(self):
        for mask in (0xf, 0xc):
            self.assertTrue(priming_passed(mask, mask, mask, mask, 0))
            for field in range(4):
                args = [mask, mask, mask, mask, 0]
                args[field] ^= 4
                self.assertFalse(priming_passed(*args))
            self.assertFalse(priming_passed(mask, mask, mask, mask, 4))
        for mask in (0, -1, 0x1f):
            self.assertFalse(priming_passed(mask, mask, mask, mask, 0))

    def test_rejects_wrong_raw_image_before_emulator_use(self):
        with TemporaryDirectory() as tmp:
            image = Path(tmp) / "flash.bin"
            image.write_bytes(b"")
            with self.assertRaisesRegex(AssertionError, "exactly 8 MiB"):
                load(image, LEGACY)
            with image.open("wb") as f:
                f.truncate(0x800000)
            with self.assertRaisesRegex(AssertionError, "exact full SPI identity"):
                load(image, LEGACY)
            with self.assertRaisesRegex(AssertionError, "MS-R1"):
                load(image, MS_R1)

    def test_requires_approved_receipt_and_pinned_executable(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt = root / "firmware.json"
            image = root / "full.bin"
            with image.open("wb") as stream:
                stream.truncate(0x800000)
            from hashlib import sha256
            data = {"version": "1.2.4+fixes", "image": image.name,
                    "sha256": sha256(image.read_bytes()).hexdigest()}
            receipt.write_text(json.dumps(data))
            with self.assertRaisesRegex(AssertionError, "unverified"):
                qualified_image(receipt, root)
            data.update(firmware_chain_verified=True, image="../wrong")
            receipt.write_text(json.dumps(data))
            with self.assertRaisesRegex(AssertionError, "outside"):
                qualified_image(receipt, root)
            data.update(image=image.name, sha256="0" * 64)
            receipt.write_text(json.dumps(data))
            with self.assertRaisesRegex(AssertionError, "exact full SPI identity"):
                qualified_image(receipt, root)

    def test_rejects_ambiguous_archive(self):
        with TemporaryDirectory() as tmp:
            image = Path(tmp) / "fixture.zip"
            with ZipFile(image, "w") as archive:
                archive.writestr("one/cix_flash_all.bin", b"wrong")
                archive.writestr("two/cix_flash_all.bin", b"wrong")
            with self.assertRaisesRegex(AssertionError, "exactly one full SPI image"):
                load(image, LEGACY)


class VendorInlineEccFixtureTest(unittest.TestCase):
    def test_ms_r1_software_paths(self):
        path = os.environ.get("ORION_INLINE_ECC_MSR1_IMAGE")
        if not path:
            self.skipTest("supply the April MS-R1 raw fixture for the optional comparison")
        result = probe_ms_r1(Path(path))
        self.assertEqual(result["cases"][2]["model_interlock"], "priming-rejected")
        self.assertEqual(result["cases"][3]["stop"], "host-poll-limit")
        self.assertEqual(result["irq_telemetry"]["model_uart_base"], 0x440d0000)

    def test_exact_vendor_software_paths(self):
        legacy = os.environ.get("ORION_INLINE_ECC_LEGACY_IMAGE")
        later = os.environ.get("ORION_INLINE_ECC_LATER_IMAGE")
        if not (legacy or later):
            self.skipTest("supply both exact O6 fixture paths to execute vendor SE software")
        self.assertTrue(legacy and later, "set both ORION_INLINE_ECC_LEGACY_IMAGE and ORION_INLINE_ECC_LATER_IMAGE")
        result = probe(Path(legacy), Path(later))
        for generation in ("legacy", "later"):
            cases = result[generation]["cases"]
            self.assertEqual([case["bist_failure_masks"] for case in cases], [[], [0], [4], [2], [0]])
            self.assertEqual([case["model_interlock"] for case in cases],
                             ["continued", "continued", "priming-rejected", "priming-rejected", "continued"])
            self.assertEqual(result[generation]["irq_telemetry"]["model_uart_base"], 0x440d0000)
            self.assertTrue(all(case["decoder"]["effective_protection"] == "unknown" for case in cases))
        self.assertEqual([case["programmed_freq_map"] for case in result["later"]["dfs"]], [5, 5, 7, 5])
        geometry = result["geometry_projection_32_gib"]
        self.assertEqual((geometry["False"]["available_mib"], len(geometry["False"]["ranges"])), (32768, 2))
        self.assertEqual((geometry["True"]["available_mib"], len(geometry["True"]["ranges"])), (28672, 1))
        self.assertEqual([case["returned"] for case in result["later"]["stored_getter"]], [255, 1, 0])
        self.assertEqual([(case["requested_override"], case["model_writer_result"])
                          for case in result["later"]["override_helpers"]], [(1, 0), (1, 1), (0, 0), (0, 1)])


if __name__ == "__main__":
    unittest.main()
