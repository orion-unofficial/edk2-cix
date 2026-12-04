#!/usr/bin/env python3
"""Exercise evidence binding through the assembled CI artifact interface."""

import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest

from firmware_chain import UUIDS
from reconstruction_common import ReconstructionError
import validate_firmware_ci_artifact as evidence


RELEASE = "edk2-202208/radxa-1.2.4/unofficial"
BOARD = "O6"
LEAF = "RELEASE_GCC5"
IMAGE_SOURCE = f"/runner/release/src/Build/{BOARD}/{LEAF}/{evidence.FULL_IMAGE}"


class FirmwareEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="test-firmware-ci-evidence-")
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "dist/build"

    def fixture(self, *, fixes=False, experimental=False, cix=False, chain=False):
        mode = "custom+fixes" if fixes else "custom"
        root = self.output / RELEASE / mode / BOARD / LEAF
        root.mkdir(parents=True)
        self.image = root / evidence.FULL_IMAGE
        self.bootloader = root / "bootloader1-validation.json"
        self.options = root / "BuildOptions"
        self.chain = root / "firmware-chain-validation.json"
        self.flags = fixes, experimental, cix
        version = evidence.expected_version("1.2.4", *self.flags)
        bl1 = evidence.selected_bl1(evidence.ROOT, "1.2.4", cix)
        digest = hashlib.sha256(bl1).hexdigest()
        bl33 = evidence.VERSION_MAGIC + version.encode("ascii").ljust(64, b"\0")
        fip = (struct.pack("<IIQ", 0xAA640001, 0, 0)
               + struct.pack("<16sQQQ", bytes.fromhex(UUIDS["nt-fw"]), 96, len(bl33), 0)
               + struct.pack("<16sQQQ", bytes(16), 96 + len(bl33), 0, 0) + bl33)
        image = bytearray(evidence.FLASH_SIZE)
        struct.pack_into("<12I", image, 0x100000, 0x55AA55AA, 1, 2, 0,
                         1, 0x180000, len(bl1), 0, 7, 0x400000, len(fip), 0)
        image[0x180000:0x180000 + len(bl1)] = bl1
        image[0x400000:0x400000 + len(fip)] = fip
        self.image.write_bytes(image)
        definitions = {"ARCH": "AARCH64", "DEBUG_VERBOSE": "FALSE",
                       "ENABLE_FIRMWARE_FIXES": "TRUE" if fixes else "FALSE",
                       "ENABLE_EXPERIMENTAL_UEFI_SETTINGS": "TRUE" if experimental else "FALSE",
                       "UEFI_FW_VERSION": version}
        platform = f"src/edk2-platforms/Platform/Radxa/Orion/{BOARD}/{BOARD}"
        self.options.write_text(f"gCommandLineDefines: {definitions}\nActive Platform: {platform}.dsc\n"
                                f"Flash Image Definition: {platform}.fdf\n")
        approval = evidence.load_catalog()[digest]["provenance"]
        self.bl1_receipt = {"check": "vendor-bl1-whole-file-integrity",
                            "acceptance_basis": "approved-vendor-hash-and-signature",
                            "expected_sha256": [digest],
                            "images": [{"sha256": digest, "size": len(bl1), "image": IMAGE_SOURCE}],
                            "approved_payloads": [{"sha256": digest, "size": len(bl1), "provenance": approval}],
                            "vendor_signatures": {"status": "verified", "payloads": [{
                                "sha256": digest, "verifier_output": "Verify signature OK\nCompare hash data of image"}]}}
        self.bootloader.write_text(json.dumps(self.bl1_receipt))
        if chain:
            self.chain.write_text(json.dumps({
                "check": "vendor-anchored-firmware-chain", "status": "verified",
                "reference": {"output_bl1_sha256" if cix else "bl1_sha256": digest},
                "images": [{"path": IMAGE_SOURCE, "image_sha256": hashlib.sha256(image).hexdigest()}]}))
        return version

    def validate(self):
        return evidence.validate(self.output, RELEASE, BOARD, *self.flags)

    def test_accepts_exact_release_with_optional_chain(self):
        version = self.fixture(experimental=True, chain=True)
        receipt = self.validate()
        self.assertEqual(receipt["version"], version)
        self.assertTrue(receipt["firmware_chain_verified"])
        self.assertEqual(receipt["sha256"], hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.chain.unlink()
        self.assertFalse(self.validate()["firmware_chain_verified"])

    def test_point_tag_selects_its_own_output_directory(self):
        self.fixture()
        (self.output / "edk2-202208").rename(self.output / "edk2-202508.01")
        target = RELEASE.replace("202208", "202508.01")
        receipt = evidence.validate(self.output, target, BOARD, *self.flags)
        self.assertTrue(receipt["image"].startswith(target + "/"))

    def test_rejects_missing_chain_for_cix_signed_even_with_a_verified_bl1(self):
        self.fixture(fixes=True, cix=True)
        with self.assertRaisesRegex(ReconstructionError, "exactly one firmware-chain"):
            self.validate()

    def test_requires_cix_chain_to_bind_the_exact_image_bytes(self):
        self.fixture(fixes=True, cix=True, chain=True)
        self.assertTrue(self.validate()["firmware_chain_verified"])
        with self.image.open("r+b") as image:
            image.write(b"corruption outside BL1 or BL33")
        with self.assertRaisesRegex(ReconstructionError, "chain report does not verify this full flash image"):
            self.validate()

    def test_rejects_mismatched_options_and_board(self):
        self.fixture(fixes=True)
        original = self.options.read_text()
        for old, new in (("AARCH64", "X64"), ("/O6/O6.dsc", "/O6N/O6N.dsc"), ("+fixes", "+custom"),
                         ("'ARCH': 'AARCH64'", "'ARCH': 'X64', 'ARCH': 'AARCH64'")):
            with self.subTest(old=old):
                self.options.write_text(original.replace(old, new))
                with self.assertRaisesRegex(ReconstructionError, "BuildOptions|duplicate keys"):
                    self.validate()

    def test_rejects_stale_build_options_that_disagree_with_the_embedded_version(self):
        self.fixture()
        with self.image.open("r+b") as image:
            image.seek(0x400000 + 96 + len(evidence.VERSION_MAGIC))
            image.write(b"1.2.4+fixes\0")
        with self.assertRaisesRegex(ReconstructionError, "image UEFI version"):
            self.validate()

    def test_rejects_stale_reports_after_a_different_approved_bl1_is_selected(self):
        self.fixture()
        alternate = evidence.selected_bl1(evidence.ROOT, "1.2.4", True)
        with self.image.open("r+b") as image:
            image.seek(0x100018)
            image.write(struct.pack("<I", len(alternate)))
            image.seek(0x180000)
            image.write(alternate)
        with self.assertRaisesRegex(ReconstructionError, "selected pinned vendor payload"):
            self.validate()

    def test_rejects_bl1_hash_only_or_a_signature_for_another_payload(self):
        self.fixture()
        signature = self.bl1_receipt["vendor_signatures"]
        signature["status"] = "unavailable"
        self.bootloader.write_text(json.dumps(self.bl1_receipt))
        with self.assertRaisesRegex(ReconstructionError, "signature report is missing or unverified"):
            self.validate()
        signature["status"] = "verified"
        signature["payloads"][0]["sha256"] = "0" * 64
        self.bootloader.write_text(json.dumps(self.bl1_receipt))
        with self.assertRaisesRegex(ReconstructionError, "signature evidence is for a different"):
            self.validate()

    def test_rejects_duplicate_or_non_sibling_evidence(self):
        self.fixture()
        duplicate = self.output / self.options.name
        duplicate.write_bytes(self.options.read_bytes())
        with self.assertRaisesRegex(ReconstructionError, "exactly one BuildOptions"):
            self.validate()
        self.options.unlink()
        with self.assertRaisesRegex(ReconstructionError, "must be siblings"):
            self.validate()


if __name__ == "__main__":
    unittest.main()
