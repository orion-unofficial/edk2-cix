"""Exercise signed full, OTA and intentionally full-only staging without an ESP."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from build.install_release_payload import (FULL, OTA, OPTIONS, RECEIPT, REQUIRED, START,
                                           deliver, digest, inspect_stage)
from reconstruction_common import ReconstructionError
from tests.test_firmware_chain import SignedFirmwareFixture
from validate_firmware_chain import check_outputs


class PayloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.wt = self.root / "worktree"
        self.raw = self.wt / "src/Build/O6/RELEASE_GCC"
        self.stage = self.wt / "dist/.orion-fresh"
        self.rel = Path("edk2/radxa/orion-o6/1.3.1/custom/fixes")
        self.source = self.stage / self.rel
        self.dest = self.root / "esp"
        self.dest.mkdir()
        self.options = dict.fromkeys(OPTIONS, "")
        self.options.update(FIRMWARE_BOARD="O6", FIRMWARE_TARGET="RELEASE",
                            ENABLE_FIRMWARE_FIXES="true", ARTEFACT_MODE="custom")
        self.write(self.wt / "VERSION", b"1.3.1\n")
        self.write(self.wt / "scripts/firmware_layout.py", subprocess.check_output(
            ["git", "show", "source/unofficial/1.3.1/edk2-stable202611:scripts/firmware_layout.py"],
            cwd=Path(__file__).resolve().parents[2]))

    def write(self, path, content):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)

    def stage_build(self, enlarged=False):
        signed = SignedFirmwareFixture(self.root / "pkg", payload=bytes(0x220000 if enlarged else 512))
        full, end = signed.flash_fixture()
        if enlarged:
            full[end:] = b"\xff" * (len(full) - end)
        files = {name: name.encode() for name in REQUIRED}
        files[FULL] = full
        files["bl33-layout.json"] = json.dumps({"full_image_only": enlarged}).encode()
        files["tools/LoadOpRom.efi"] = b"utility"
        if not enlarged:
            files[OTA] = signed.ota_fixture()
        for name, data in files.items():
            self.write(self.source / name, data)
            if name == START:
                self.write(self.wt / "custom/scripts" / name, data)
            elif name in ("Shell.efi", "VariableInfo.efi", "EnrollFromDefaultKeysApp.efi"):
                self.write(self.raw / "AARCH64" / name, data)
            elif not name.endswith(".efi"):
                self.write(self.raw / name, data)
        with patch.dict(os.environ, ORION_STAGE_DIR=str(self.stage)):
            records = check_outputs(self.wt, dict(signed.selected, allow_large_bl33=enlarged),
                                    "O6", "RELEASE", "buildbox-firmware-stage")
        self.report = {"status": "verified", "images": records}

    def inspect(self):
        return inspect_stage(self.wt, self.stage, self.options, self.report)

    def test_full_only_does_not_borrow_old_ota_or_select_other_board(self):
        old = self.wt / "dist/firmware/edk2/radxa/orion-o6n/1.3.1"
        for name in (FULL, OTA):
            self.write(old / name, b"old")
        self.stage_build(True)
        source, rel, files, full_only = self.inspect()
        self.assertTrue(full_only)
        self.assertNotIn(OTA, files)
        self.assertEqual(rel, self.rel)
        result = deliver(source, self.dest, rel, {"sha256": files}, False)
        self.assertEqual(digest(result / FULL), files[FULL])
        self.assertFalse((result / OTA).exists())
        self.write(self.source / OTA, b"stale")
        with self.assertRaises(ReconstructionError):
            self.inspect()

    def test_missing_conflicting_or_mutated_files(self):
        self.stage_build()
        for name in (OTA, "FlashUpdate.efi", START, FULL, "BuildOptions", "tools/LoadOpRom.efi"):
            with self.subTest(name=name):
                item = self.source / name
                content = item.read_bytes()
                item.unlink()
                with self.assertRaises(ReconstructionError):
                    self.inspect()
                item.write_bytes(content)
        self.report["status"] = "failed"
        with self.assertRaisesRegex(ReconstructionError, "missing current chain"):
            self.inspect()
        self.report["status"] = "verified"
        self.write(self.wt / "VERSION", b"1.2.4")
        with self.assertRaisesRegex(ReconstructionError, "version"):
            self.inspect()
        self.write(self.wt / "VERSION", b"1.3.1")
        self.write(self.stage / "other" / FULL, b"old")
        with self.assertRaisesRegex(ReconstructionError, "exactly one"):
            self.inspect()
        (self.stage / "other" / FULL).unlink()
        for key, value in (("FIRMWARE_BOARD", "O6N"), ("ENABLE_FIRMWARE_FIXES", "false"),
                           ("RTL8126_UNDI", "off"), ("FIRMWARE_TARGET", "DEBUG")):
            with patch.dict(self.options, {key: value}), self.assertRaises(ReconstructionError):
                self.inspect()
        self.write(self.raw / FULL, b"wrong")
        self.write(self.source / FULL, b"wrong")
        with self.assertRaisesRegex(ReconstructionError, "unverified"):
            self.inspect()

    def test_overwrite_requires_consent_and_digest_and_stays_in_root(self):
        self.stage_build()
        source, rel, files, full_only = self.inspect()
        self.assertFalse(full_only)
        manifest = {"sha256": files}
        link = self.dest / 'edk2'
        link.symlink_to(self.root)
        with self.assertRaises(ReconstructionError):
            deliver(source, self.dest, rel, manifest, True)
        link.unlink()
        target = deliver(source, self.dest, rel, manifest, False)
        self.assertEqual(json.loads((target / RECEIPT).read_text()), manifest)
        with self.assertRaisesRegex(ReconstructionError, "overwrite"):
            deliver(source, self.dest, rel, manifest, False)
        (target / OTA).write_bytes(b"old")
        deliver(source, self.dest, rel, manifest, True)
        self.assertEqual(digest(target / OTA), files[OTA])
        (source / "BurnImage.efi").write_bytes(b"changed")
        with self.assertRaisesRegex(ReconstructionError, "digest mismatch"):
            deliver(source, self.dest, rel, manifest, True)
        self.assertEqual(digest(target / START), files[START])
        shutil.rmtree(self.stage)
        with self.assertRaises(ReconstructionError):
            self.inspect()
