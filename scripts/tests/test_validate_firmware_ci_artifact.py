#!/usr/bin/env python3
"""Exercise evidence binding through the assembled CI artifact interface."""

import base64
import hashlib
import json
from pathlib import Path
import os
import struct
import subprocess
import tempfile
import unittest

from firmware_chain import UUIDS
from build.mirror_build_outputs import record_ci_build
from reconstruction_common import ReconstructionError, release_entry
from ci import validate_firmware_ci_artifact as evidence


RELEASE = "edk2-202208/radxa-1.2.4/unofficial"
BOARD = "O6"
LEAF = "RELEASE_GCC5"
IMAGE_SOURCE = f"/runner/release/src/Build/{BOARD}/{LEAF}/{evidence.FULL_IMAGE}"


class FirmwareEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="test-firmware-ci-evidence-")
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "dist/build"

    def fixture(self, *, fixes=False, experimental=False, cix=False, chain=True, fd_size=0, diagnostic=""):
        mode = "custom+fixes" if fixes else "custom"
        if cix:
            mode += "+cix_1.2"
        root = self.output / RELEASE / mode / BOARD / LEAF
        root.mkdir(parents=True)
        self.image = root / evidence.FULL_IMAGE
        self.bootloader = root / "bootloader1-validation.json"
        self.options = root / "BuildOptions"
        self.chain = root / "firmware-chain-validation.json"
        self.flags = fixes, experimental, cix
        version = evidence.expected_version("1.2.4", *self.flags)
        if diagnostic:
            version += "+verbose+mask" + ("00000400" if diagnostic == "bm" else "80000000")
        bl1 = evidence.selected_bl1(evidence.ROOT, "1.2.4", cix)
        digest = hashlib.sha256(bl1).hexdigest()
        bl33 = evidence.VERSION_MAGIC + version.encode("ascii").ljust(64, b"\0")
        bl33 = bl33.ljust(fd_size, b"\0")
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
        if diagnostic:
            definitions.update(DEBUG_VERBOSE="TRUE", DEBUG_PRINT_ERROR_LEVEL="0x00000400" if diagnostic == "bm" else "0x80000000")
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
        # A renderer commit need not exist in the later artifact reader's clone.
        self.worktree = self.output.parent.parent / "producer"
        subprocess.run(["git", "init", "-q", str(self.worktree)], check=True)
        _, selection = release_entry(evidence.ROOT, RELEASE)
        commit = (f"tree {selection['tree_id']}\nauthor Test <test@example.invalid> 0 +0000\n"
                  "committer Test <test@example.invalid> 0 +0000\n\nrender fixture\n").encode()
        git = ["git", "-C", str(self.worktree)]
        self.render = subprocess.check_output([*git, "hash-object", "-t", "commit", "-w", "--stdin"],
                                              input=commit).decode().strip()
        subprocess.run([*git, "update-ref", "HEAD", self.render], check=True)
        built = self.worktree / "src/Build" / BOARD / LEAF
        built.mkdir(parents=True)
        os.link(self.image, built / self.image.name)
        os.link(self.options, built / self.options.name)
        self.producer = root / "firmware-build-source.json"
        record_ci_build(evidence.ROOT, self.worktree, RELEASE, BOARD, LEAF, self.render, self.producer)
        return version

    def validate(self):
        return evidence.validate(self.output, RELEASE, BOARD, *self.flags)

    def test_install_requires_both_matching_bl1_records_and_exact_current_payload(self):
        self.fixture(fixes=True)
        producer = json.loads(self.producer.read_text())
        root = self.output.parent / "media"
        rel = "edk2/radxa/orion-o6/1.2.4/custom/fixes"
        payload = root / rel
        payload.mkdir(parents=True)
        files = {evidence.FULL_IMAGE: self.image.read_bytes(), "BuildOptions": self.options.read_bytes(),
                 "FlashUpdate.efi": b"tool", "startup.nsh": b"script", "cix_flash_ota.bin": b"ota"}
        for name in evidence.REQUIRED | {"bl33-layout.json", "tools/LoadOpRom.efi"}:
            files.setdefault(name, name.encode())
        for name, data in files.items():
            (payload / name).parent.mkdir(exist_ok=True)
            (payload / name).write_bytes(data)
        manifest = payload / "payload-manifest.json"
        meta = dict(payload=rel, schema=1, full_image_only=False, build_commit=producer["harness_commit"],
                    render_commit=self.render, release=RELEASE, options=dict(
                        FIRMWARE_BOARD=BOARD, FIRMWARE_TARGET="RELEASE", ARTEFACT_MODE="custom",
                        ENABLE_FIRMWARE_FIXES="true", ENABLE_EXPERIMENTAL_UEFI_SETTINGS="false"),
                    sha256={name: hashlib.sha256(data).hexdigest() for name, data in files.items()})
        manifest.write_text(json.dumps(meta))
        raw, = self.bl1_receipt["images"]
        staged = dict(raw, image=f"/runner/release/dist/.orion-12345678/{rel}/{evidence.FULL_IMAGE}")

        def check():
            return evidence.validate(self.output, RELEASE, BOARD, *self.flags, installed=root)

        for images in ([raw], [raw, raw], [raw, dict(staged, sha256="0" * 64)], [raw, staged, staged]):
            self.bootloader.write_text(json.dumps(dict(self.bl1_receipt, images=images)))
            with self.assertRaisesRegex(ReconstructionError, "BL1 record"):
                check()
        self.bootloader.write_text(json.dumps(dict(self.bl1_receipt, images=[raw, staged])))
        with self.assertRaises(ReconstructionError):
            self.validate()
        self.assertEqual(check()["sha256"], meta["sha256"][evidence.FULL_IMAGE])
        for key, value in (("ENABLE_INLINE_ECC", "true"), ("RTL8126_DRIVER", "snp")):
            manifest.write_text(json.dumps(dict(meta, options=dict(meta["options"], **{key: value}))))
            with self.assertRaisesRegex(ReconstructionError, key):
                check()
        for field in ("release", "render_commit", "build_commit", "payload"):
            manifest.write_text(json.dumps(dict(meta, **{field: "other"})))
            with self.assertRaisesRegex(ReconstructionError, "installed "):
                check()
        manifest.write_text(json.dumps(meta))
        (payload / "startup.nsh").write_bytes(b"wrong script")
        with self.assertRaisesRegex(ReconstructionError, "installed bytes"):
            check()

    def test_accepts_matching_producer_and_complete_chain(self):
        version = self.fixture(experimental=True)
        receipt = self.validate()
        self.assertEqual(receipt["version"], version)
        self.assertTrue(receipt["firmware_chain_verified"])
        self.assertEqual(receipt["sha256"], hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual(receipt["render_commit"], self.render)

    def test_debug_identity_uses_normalised_board_fdf_and_matching_commit(self):
        self.fixture(fixes=True)
        version = "1.3.3+fixes-debug+abc1234567"
        original = self.options.read_text()
        explicit = original.replace("'1.2.4+fixes'", f"'{version}', 'COMMIT_HASH': 'abc1234567'")
        options = explicit.replace("'DEBUG_VERBOSE': 'FALSE', ", "")
        self.options.write_text(options)

        def check():
            return evidence.validate_build_options(self.options, BOARD, "1.3.3+fixes", True, False, debug=True)

        self.assertEqual(check(), version)
        for override in (explicit, explicit.replace("'FALSE',", "'TRUE',", 1),
                         explicit.replace("'DEBUG_VERBOSE': 'FALSE'", "'DEBUG_PRINT_ERROR_LEVEL': '0'")):
            self.options.write_text(override)
            with self.assertRaisesRegex(ReconstructionError, "unexpected DEBUG logging override"):
                check()
        for bad in (original, options.replace("O6.fdf", "O6N.fdf"), options.replace("debug+abc", "debug+123")):
            self.options.write_text(bad)
            with self.assertRaises(ReconstructionError):
                check()

    def test_bm_receipt_rejects_error_only_label(self):
        self.fixture(fixes=True, diagnostic="bm")
        receipt = evidence.validate(self.output, RELEASE, BOARD, *self.flags, diagnostic="bm")
        self.assertEqual(receipt["version"], "1.2.4+fixes+verbose+mask00000400")
        with self.assertRaisesRegex(ReconstructionError, "BuildOptions mismatch"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, diagnostic="error")

    def test_loader_diagnostic_requires_its_own_embedded_version_and_mask(self):
        self.fixture(fixes=True, diagnostic="error")
        receipt = evidence.validate(self.output, RELEASE, BOARD, *self.flags, diagnostic="error")
        self.assertEqual(receipt["version"], "1.2.4+fixes+verbose+mask80000000")
        with self.assertRaisesRegex(ReconstructionError, "BuildOptions mismatch"):
            self.validate()
        self.options.write_text(self.options.read_text().replace("0x80000000", "0x80000040"))
        with self.assertRaisesRegex(ReconstructionError, "diagnostic mask"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, diagnostic="error")

    def test_description_is_bound_to_output_path_and_compiler_selection(self):
        self.fixture(fixes=True)
        with self.assertRaisesRegex(ReconstructionError, "outside"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, acpi_only=True)
        options = self.options.read_text()
        self.options.write_text(options.replace("{", "{'ORION_NATIVE_SNP': 'TRUE', ", 1))
        with self.assertRaisesRegex(ReconstructionError, "native RTL8126"):
            evidence.validate_build_options(self.options, BOARD, "1.2.4+fixes", True, False)
        self.options.write_text(options)
        expected = {"ORION_ACPI_ONLY": "TRUE"}
        with self.assertRaisesRegex(ReconstructionError, "ORION_ACPI_ONLY"):
            evidence.validate_build_options(self.options, BOARD, "1.2.4+fixes", True, False, selectors=expected)
        self.options.write_text(options.replace("{", "{'ORION_ACPI_ONLY': 'TRUE', ", 1))
        with self.assertRaisesRegex(ReconstructionError, "ORION_ACPI_ONLY"):
            evidence.validate_build_options(self.options, BOARD, "1.2.4+fixes", True, False)
        evidence.validate_build_options(self.options, BOARD, "1.2.4+fixes", True, False, selectors=expected)

    def test_explicit_network_policy_binds_both_path_and_build_options(self):
        self.fixture(fixes=True)
        with self.assertRaisesRegex(ReconstructionError, "outside"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, network="no-boot", undi="off")
        with self.assertRaisesRegex(ReconstructionError, "invalid network"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, network="off", undi="on")
        with self.assertRaisesRegex(ReconstructionError, "ORION_FIRMWARE_NETWORK"):
            evidence.validate(self.output, RELEASE, BOARD, *self.flags, network="auto")

    def test_image_receipt_cannot_waive_legacy_loader_limit(self):
        self.fixture(fd_size=0x201000)
        with self.assertRaisesRegex(ReconstructionError, "loader ceiling"):
            self.validate()

    def test_requires_chain_for_every_build(self):
        self.fixture()
        self.chain.unlink()
        with self.assertRaisesRegex(ReconstructionError, "exactly one firmware-chain"):
            self.validate()

    def test_rejects_relabelled_edk2_shard_even_with_updated_label(self):
        self.fixture()
        target = RELEASE.replace("202208", "202305")
        row = json.loads(self.producer.read_text())
        row["release"] = target
        self.producer.write_text(json.dumps(row))
        (self.output / "edk2-202208").rename(self.output / "edk2-202305")
        with self.assertRaisesRegex(ReconstructionError, "producer rendered tree differs"):
            evidence.validate(self.output, target, BOARD, *self.flags)

    def test_rejects_mismatched_or_missing_producer(self):
        self.fixture()
        original = json.loads(self.producer.read_text())
        for field, value in (("image_sha256", "0" * 64), ("build_options_sha256", "0" * 64),
                             ("harness_commit", "0" * 40), ("render_commit", "0" * 40),
                             ("render_commit_object", base64.b64encode(b"wrong tree").decode())):
            with self.subTest(field=field):
                self.producer.write_text(json.dumps({**original, field: value}))
                with self.assertRaisesRegex(ReconstructionError, "producer"):
                    self.validate()
        self.producer.unlink()
        with self.assertRaisesRegex(ReconstructionError, "exactly one firmware-build-source"):
            self.validate()

    def test_producer_rejects_checkout_changed_during_build(self):
        self.fixture()
        with self.assertRaisesRegex(ReconstructionError, "changed during firmware build"):
            record_ci_build(evidence.ROOT, self.worktree, RELEASE, BOARD, LEAF, "0" * 40, self.producer)

    def test_rejects_missing_chain_for_cix_signed_even_with_a_verified_bl1(self):
        self.fixture(fixes=True, cix=True, chain=False)
        with self.assertRaisesRegex(ReconstructionError, "exactly one firmware-chain"):
            self.validate()

    def test_rejects_cix_image_mirrored_as_vendor(self):
        self.fixture(fixes=True, cix=True)
        mode = self.output / RELEASE / "custom+fixes+cix_1.2"
        mode.rename(mode.with_name("custom+fixes"))
        with self.assertRaisesRegex(ReconstructionError, "outside the selected"):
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
