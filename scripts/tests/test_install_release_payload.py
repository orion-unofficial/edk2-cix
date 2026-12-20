"""Exercise signed full, OTA and intentionally full-only staging without an ESP."""
import json
import os
import subprocess
import sys
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from build.install_release_payload import (FULL, OFFLINE, OFFLINE_FILES, OTA, OPTIONS, RECEIPT, REQUIRED, START,
                                           main, offline_updaters,
                                           deliver, digest, inspect_stage, require_temporary_root, verify_staged_utilities)
from build.mirror_build_outputs import mirror_raw_outputs
from ci.validate_firmware_ci_artifact import validate_install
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
        layout = {"full_image_only": enlarged}
        if enlarged:
            self.options["DEBUG_ALLOW_LARGE_IMAGE"] = "1"
            layout["offline_only"] = True
        files["bl33-layout.json"] = json.dumps(layout).encode()
        files.update(self.stage_tools(f"source/unofficial/{version}/edk2-stable202611"))
        if board == "O6N":
            del files["tools/LoadOpRom.efi"]
        if not enlarged:
            files[OTA] = signed.ota_fixture()
        for name, data in files.items():
            if not enlarged or name in (FULL, "BuildOptions", "bl33-layout.json"):
                self.write(self.source / (OFFLINE if enlarged and name == FULL else name), data)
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

    def test_explicit_ecc_needs_matching_full_image_without_ota(self):
        self.options.update(ENABLE_INLINE_ECC="true")
        self.rel = self.rel.with_name("fixes+inline_ecc_true")
        self.source = self.stage / self.rel
        self.stage_build()
        with self.assertRaisesRegex(ReconstructionError, "cannot include OTA"):
            self.inspect()
        for folder in (self.raw, self.source):
            (folder / OTA).unlink()
            self.write(folder / "inline-ecc.json", b'{"MemIEcc":1}')
        self.write(self.raw / "Firmwares/memory_config.bin", b"config")
        self.report["images"] = [r for r in self.report["images"] if Path(r["path"]).name == FULL]
        with patch("inline_ecc.verify", return_value={"MemIEcc": 1}) as verify:
            src, rel, files, offline = self.inspect()
            verify.assert_called_once_with((self.raw / FULL).read_bytes(), "true", b"config")
            self.assertFalse(offline)
            self.assertNotIn(OTA, files)
            deliver(src, self.dest, rel, {"sha256": files, "options": self.options}, False)
            self.assertTrue((self.dest / rel / "inline-ecc.json").is_file())
            self.write(self.source / OTA, b"stale")
            with self.assertRaisesRegex(ReconstructionError, "unexpected"):
                self.inspect()
            (self.source / OTA).unlink()
            self.write(self.source / "inline-ecc.json", b"{}")
            with self.assertRaisesRegex(ReconstructionError, "provenance"):
                self.inspect()

    def test_acpi_only_install_checks_the_final_image_and_layout(self):
        self.options.update(ENABLE_DEVICETREE="false")
        self.rel = self.rel.with_name("fixes+acpi_only")
        self.source = self.stage / self.rel
        self.stage_build()
        with patch("ci.check_orion_description.inspect_image") as verify:
            source, rel, _, _ = self.inspect()
            self.assertEqual((source, rel), (self.source, self.rel))
            verify.assert_called_once_with((source / FULL).read_bytes(), "O6", acpi_only=True)
        with self.assertRaises(ReconstructionError):
            self.inspect()
        with patch.dict(self.options, ENABLE_DEVICETREE="true"), self.assertRaises(ReconstructionError):
            self.inspect()

    def test_ext4_without_fixes_has_a_distinct_leaf_and_checks_the_driver(self):
        self.options.update(ENABLE_EXT4="true", ENABLE_FIRMWARE_FIXES="false")
        self.rel = self.rel.parent.with_name("custom+ext4")
        self.source = self.stage / self.rel
        self.stage_build()
        with patch("ci.check_orion_network_inventory.ext4_driver") as verify:
            source, rel, _, _ = self.inspect()
            self.assertEqual((source, rel), (self.source, self.rel))
            verify.assert_called_once_with((source / FULL).read_bytes(), True)
        with self.assertRaises(ReconstructionError):
            self.inspect()  # The fixture has no filesystem driver.
        with patch.dict(self.options, ENABLE_EXT4="false"), self.assertRaises(ReconstructionError):
            self.inspect()

    def test_full_only_does_not_borrow_old_ota_or_select_other_board(self):
        old = self.wt / "dist/firmware/edk2/radxa/orion-o6n/1.3.1"
        for name in (FULL, OTA):
            self.write(old / name, b"old")
        self.stage_build(True)
        source, rel, files, full_only = self.inspect()
        self.assertTrue(full_only)
        self.assertNotIn(OTA, files)
        self.assertEqual(rel, Path("offline-only") / self.rel.relative_to("edk2/radxa"))
        self.assertEqual(set(files), OFFLINE_FILES)
        manifest = dict(sha256=files, offline_only=True, full_image_only=True)
        with self.assertRaises(ReconstructionError):
            deliver(source, self.dest, self.rel, manifest, True)
        with self.assertRaises(ReconstructionError):
            deliver(source, self.dest, rel, {"sha256": files}, True)
        result = deliver(source, self.dest, rel, manifest, False)
        self.assertEqual(digest(result / OFFLINE), digest(self.raw / FULL))
        self.write(result / START, b"stale")
        with self.assertRaises(ReconstructionError):
            deliver(source, self.dest, rel, manifest, True)
        self.assertFalse((result / OTA).exists())
        self.write(self.source / OTA, b"stale")
        with self.assertRaises(ReconstructionError):
            self.inspect()

    def test_enlarged_debug_stages_only_inert_evidence(self):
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
                    self.assertEqual(rel, Path("offline-only") / self.rel.relative_to("edk2/radxa"))
                    manifest = dict(sha256=files, offline_only=True, full_image_only=True)
                    result = deliver(source, self.dest, rel, manifest, False)
                    self.assertEqual({p.name for p in result.iterdir()}, OFFLINE_FILES | {RECEIPT})
                    self.assertEqual(digest(result / OFFLINE), digest(self.raw / FULL))
                    self.assertFalse((result / OTA).exists())
                    self.write(self.raw / OTA, b"stale")
                    with self.assertRaisesRegex(ReconstructionError, "stale OTA"):
                        self.inspect()

    def test_raw_mirror_binds_policy_and_restores_smaller_pair(self):
        validation = self.root / "bootloader1-validation.json"
        chain = self.root / "firmware-chain-validation.json"

        def mirror():
            chain.write_text(json.dumps(self.report))
            return mirror_raw_outputs(self.wt, self.root / "mirror", "fixture", "custom+fixes",
                                      "O6", "RELEASE", validation_report=validation)

        self.stage_build(True)
        image, = [path for path in mirror() if path.name == OFFLINE]
        self.assertEqual(digest(image), digest(self.raw / FULL))
        self.report["images"][0]["bl33_layout"]["full_image_only"] = False
        with self.assertRaisesRegex(ReconstructionError, "deployment policy"):
            mirror()
        self.stage_build(False)
        names = {p.name for p in mirror()}
        self.assertTrue({FULL, OTA} <= names)
        self.assertFalse(image.exists())
        self.report["images"][0]["image_sha256"] = "0" * 64
        with self.assertRaisesRegex(ReconstructionError, "deployment policy"):
            mirror()

    def test_enlarged_export_blocks_update_kits_and_verifies_offline_copy(self):
        self.raw = self.wt / "src/Build/O6/DEBUG_GCC"
        self.stage = self.wt / "dist/.orion-12345678"
        self.rel = Path("edk2/radxa/orion-o6/1.3.3/custom/debug/fixes")
        self.source = self.stage / self.rel
        self.options.update(FIRMWARE_TARGET="DEBUG", ENABLE_EXPERIMENTAL_UEFI_SETTINGS="false")
        self.write(self.wt / "VERSION", b"1.3.3")
        self.stage_build(True, "1.3.3")
        ref = "source/unofficial/1.3.3/edk2-stable202611"
        for name in ("firmware_metadata_audit.py", "firmware_layout.py", "export_firmware_payload.py"):
            self.write(self.wt / "scripts" / name, show_file(ROOT, ref, "scripts/" + name))
        self.write(self.wt / "rules.local", show_file(ROOT, ref, ".github/local/rules.local"))
        platform = "src/edk2-platforms/Platform/Radxa/Orion/O6/O6"
        for ext in (".dsc", ".fdf"):
            self.write(self.wt / (platform + ext), b"fixture")
        self.write(self.raw / "BuildOptions", (f"Active Platform: {platform}.dsc\n"
                                               f"Flash Image Definition: {platform}.fdf\n").encode())
        # Execute the real rendered exporter without any working EFI tool.
        for action in ("stage", "zip", "targz", "install"):
            output = self.source if action == "stage" else self.root / action
            flag = {"stage": "--output-dir", "install": "--install-root"}.get(action, "--output")
            result = subprocess.run([sys.executable, "scripts/export_firmware_payload.py", action,
                                     "--target", "DEBUG_GCC", "--version", "1.3.3", "--artefact-mode", "custom",
                                     flag, str(output)], cwd=self.wt, env=dict(os.environ, EDK2_CIX_GENFW=sys.executable),
                                    text=True, capture_output=True)
            if action == "stage":
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({p.name for p in output.iterdir()}, OFFLINE_FILES)
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("offline only", result.stderr)
                self.assertFalse(output.exists())
        for stale in (False, True):
            if stale:
                self.write(self.raw / OTA, b"stale")
            result = subprocess.run(["make", "-f", "rules.local", "execute_before_dh_install"],
                                    cwd=self.wt, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        (self.raw / OTA).unlink()
        for name in (START, "Shell.efi", "FlashUpdate.efi", "BurnImage.efi", OTA, FULL):
            self.write(self.source / name, b"stale")
            with self.assertRaises(ReconstructionError):
                self.inspect()
            (self.source / name).unlink()
        dist = self.root / "mirror"
        paths = mirror_raw_outputs(self.wt, dist, "fixture", "custom", "O6", "DEBUG")
        self.assertIn(OFFLINE, {p.name for p in paths})
        self.assertFalse(any(p.name in {FULL, OTA} for p in paths))
        chain = self.root / "report.json"
        chain.write_text(json.dumps(self.report))
        release = "edk2-202611/radxa-1.3.3/unofficial"
        argv = ["installer", "--release", release, "--worktree", str(self.wt), "--stage", str(self.stage),
                "--dist-root", str(dist), "--install-root", str(self.dest), "--force"]
        with patch.dict(os.environ, dict(self.options, INSTALL_SOURCE="")), patch.object(sys, "argv", argv), \
                patch("build.install_release_payload.firmware_chain_report_path", return_value=chain):
            # Use the test checkout only for the synthetic producer's Git identity.
            git_dir = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "--absolute-git-dir"], text=True)
            with patch.dict(os.environ, GIT_DIR=git_dir.strip()):
                main()
                with self.assertRaisesRegex(ReconstructionError, "offline only"):
                    main()
        receipt, = self.dest.rglob(RECEIPT)
        m = json.loads(receipt.read_text())
        self.assertTrue(m["offline_only"])
        self.assertEqual(m["updater_input_sha256"], offline_updaters(self.wt))
        self.assertEqual(set(m["sha256"]), OFFLINE_FILES)
        self.assertFalse((dist / "staged").exists())
        self.assertTrue((dist / "offline").is_dir())
        source = dict(harness_commit=m["build_commit"], render_commit=m["render_commit"])
        images = [{"image": str(p)} for p in (self.raw / FULL, self.source / OFFLINE)]
        suffix = ("src", "Build", "O6", "DEBUG_GCC", FULL)
        validate_install(self.dest, {"images": images}, source, "O6", "1.3.3", release, True,
                         digest(self.raw / FULL), self.raw / "BuildOptions", suffix, adaptive_debug=True)
        self.write(self.wt / "src/edk2-non-osi/Platform/CIX/Sky1/FlashTool/FlashUpdate.efi", b"changed")
        with self.assertRaisesRegex(ReconstructionError, "unreviewed offline updater"):
            offline_updaters(self.wt)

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
                           ("ENABLE_EXT4", "true"), ("RTL8126_UNDI", "off"), ("FIRMWARE_TARGET", "DEBUG")):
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
