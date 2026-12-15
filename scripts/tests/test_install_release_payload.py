"""Exercise signed full, OTA and intentionally full-only staging without an ESP."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from build.install_release_payload import (FULL, OTA, OPTIONS, RECEIPT, REQUIRED, START,
                                           deliver, digest, inspect_stage, require_temporary_root, verify_staged_utilities)
from reconstruction_common import ReconstructionError, show_file
from tests.test_firmware_chain import SignedFirmwareFixture
from validate_firmware_chain import check_outputs


ROOT = Path(__file__).resolve().parents[2]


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
        self.write(self.wt / "scripts/firmware_layout.py", show_file(
            ROOT, "source/unofficial/1.3.1/edk2-stable202611", "scripts/firmware_layout.py"))

    def write(self, path, content):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)

    def stage_tools(self, ref):
        # All five retained images have one contiguous CodeView directory and
        # record. Reproduce the observed GenFw --zero edits on real inputs.
        base = "src/edk2-non-osi/"
        flash = base + "Platform/CIX/Sky1/FlashTool/"
        paths = {name: flash + name for name in ("FlashUpdate.efi", "BurnImage.efi")}
        paths["tools/LoadOpRom.efi"] = base + "Emulator/X86EmulatorDxe/AArch64/LoadOpRom.efi"
        exported = {}
        for name, path in paths.items():
            raw = show_file(ROOT, ref, path)
            self.write(self.wt / path, raw)
            debug = int.from_bytes(raw[0xf10:0xf14], "little")
            self.assertEqual(int.from_bytes(raw[0xf14:0xf18], "little"), 28)
            length = int.from_bytes(raw[debug + 16:debug + 20], "little")
            self.assertEqual(int.from_bytes(raw[debug + 24:debug + 28], "little"), debug + 28)
            data = bytearray(raw)
            data[0xf10:0xf18] = bytes(8)
            data[debug:debug + 28 + length] = bytes(28 + length)
            exported[name] = bytes(data)
        return exported

    def stage_build(self, enlarged=False, version="1.3.1"):
        board, target = self.options["FIRMWARE_BOARD"], self.options["FIRMWARE_TARGET"]
        signed = SignedFirmwareFixture(self.root / "pkg", payload=bytes(0x234000 if enlarged else 512), version=version)
        full, end = signed.flash_fixture()
        if enlarged:
            full[end:] = b"\xff" * (len(full) - end)
        files = {name: name.encode() for name in REQUIRED}
        files[FULL] = full
        files["bl33-layout.json"] = json.dumps({"full_image_only": enlarged}).encode()
        files.update(self.stage_tools(f"source/unofficial/{version}/edk2-stable202611"))
        if board == "O6N":
            del files["tools/LoadOpRom.efi"]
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
        records = check_outputs(self.wt, dict(signed.selected, allow_large_bl33=enlarged),
                                board, target, "buildbox-firmware-build")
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

    def test_enlarged_debug_stages_only_its_own_complete_kit(self):
        require_temporary_root(self.dest)
        for root in (Path("/boot/efi"), Path("/efi"), Path(tempfile.gettempdir())):
            with self.assertRaisesRegex(ReconstructionError, "offline only"):
                require_temporary_root(root)
        for version in ("1.3.0", "1.3.1", "1.3.2", "1.3.3"):
            for board in ("O6", "O6N"):
                with self.subTest(version=version, board=board), tempfile.TemporaryDirectory() as tmp:
                    self.root = Path(tmp).resolve()
                    self.wt = self.root / "wt"
                    self.raw = self.wt / f"src/Build/{board}/DEBUG_GCC"
                    self.stage = self.wt / "dist/.orion-unique"
                    self.rel = Path(f"edk2/radxa/orion-{board.lower()}/{version}/custom/debug/fixes")
                    self.source = self.stage / self.rel
                    self.options.update(FIRMWARE_BOARD=board, FIRMWARE_TARGET="DEBUG", DEBUG_ALLOW_LARGE_IMAGE="1")
                    self.write(self.wt / "VERSION", version.encode())
                    ref = f"source/unofficial/{version}/edk2-stable202611"
                    self.write(self.wt / "scripts/firmware_layout.py", show_file(ROOT, ref, "scripts/firmware_layout.py"))
                    self.stage_build(True, version)
                    source, rel, files, full_only = self.inspect()
                    self.assertTrue(full_only)
                    self.assertEqual(rel, self.rel)
                    result = deliver(source, self.dest, rel, {"sha256": files, "offline_only": True}, False)
                    self.assertEqual(digest(result / FULL), files[FULL])
                    self.assertFalse((result / OTA).exists())
                    self.write(self.raw / OTA, b"stale")
                    with self.assertRaisesRegex(ReconstructionError, "stale OTA"):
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

    def test_legacy_layout_does_not_need_modern_selector_flags(self):
        self.stage_build()
        self.write(self.wt / "scripts/firmware_layout.py", show_file(
            ROOT, "source/unofficial/1.2.1/edk2-stable202208", "scripts/firmware_layout.py"))
        self.options.update(STMM="vendor", SFH="vendor", ENABLE_TF_A_FIXES="false")
        self.assertEqual(self.inspect()[1], self.rel)
        self.options.update(SFH="source")
        with self.assertRaisesRegex(ReconstructionError, "source SFH"):
            self.inspect()

    def test_real_utilities_follow_source_and_export_mode(self):
        self.stage_build()
        for name in ("BurnImage.efi", "FlashUpdate.efi", "tools/LoadOpRom.efi"):
            with self.subTest(name=name):
                path = self.source / name
                original = path.read_bytes()
                path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                with self.assertRaisesRegex(ReconstructionError, "wrong staged utility"):
                    self.inspect()
                path.write_bytes(original)
        legacy = self.stage_tools("source/unofficial/1.2.1/edk2-stable202208")
        with self.assertRaisesRegex(ReconstructionError, "wrong staged utility"):
            self.inspect()
        for name, data in legacy.items():
            self.write(self.source / name, data)
        self.inspect()
        flash = self.wt / "src/edk2-non-osi/Platform/CIX/Sky1/FlashTool"
        raw = {name: digest(flash / name) for name in ("BurnImage.efi", "FlashUpdate.efi")}
        zeroed = {name: digest(self.source / name) for name in raw}
        verify_staged_utilities(self.wt, raw, "O6", False)
        verify_staged_utilities(self.wt, zeroed, "O6N", True)
        for custom, files in ((True, raw), (False, zeroed)):
            with self.assertRaisesRegex(ReconstructionError, "wrong staged utility"):
                verify_staged_utilities(self.wt, files, "O6N", custom)
        (flash / "FlashUpdate.efi").write_bytes(b"unreviewed")
        with self.assertRaisesRegex(ReconstructionError, "unreviewed GenFw input"):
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
