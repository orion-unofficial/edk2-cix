#!/usr/bin/env python3
"""Prove BL33 consent, physical bounds, signed payloads and measured resizing."""

import ast
import copy
import hashlib
import struct
import json
import os
from pathlib import Path
import pathlib
import sys
import tempfile
import unittest

from bl33_layout import BL2_2M, CIX_2M_BL1, RADXA_2M_BL1, check_fd, limits, loader_limit, prepare, select
from build_bl33 import build, required_size, resize_fdf
from debug_build_policy import fd_size
from firmware_chain import ChainError
from reconstruction_common import ReconstructionError, unofficial_firmware_refs, show_file
from ci.validate_firmware_ci_artifact import debug_layout
from tests.test_firmware_chain import SignedFirmwareFixture, vendor
from validate_firmware_chain import check_flash, check_ota, validate_uefi
from build.validate_release_inputs import source_fdf
from warn_debug_categories import audit

ROOT = Path(__file__).resolve().parents[2]


class Bl33LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="adaptive-bl33-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.fixture = SignedFirmwareFixture(cls.root / "package", payload=bytes(0x220000))
        (cls.fixture.package / "spi_flash_config_ota.json").write_bytes(vendor("1.3.1", "spi_flash_config_ota.json"))

    def test_catalogued_ap_loaders_with_the_same_contract(self):
        pinned = json.loads((ROOT / "config/bootloader1-payloads.json").read_text())
        affected = set()
        for row in pinned["payloads"]:
            source = row["provenance"][0]
            data = show_file(ROOT, source["commit"], source["path"])
            self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"])
            count, = struct.unpack_from("<I", data, 0x9E8)
            ap, = [record for record in struct.iter_unpack("<6I", data[0x9EC:0x9EC + 24 * count])
                   if record[0] == 3]
            start, length = ap[3:5]
            self.assertLessEqual(start + length, len(data))
            identical = hashlib.sha256(data[start:start + length]).hexdigest() == BL2_2M
            self.assertEqual(loader_limit({"bl1_sha256": row["sha256"]}) == 0x200000, identical)
            if identical:
                affected.add(row["sha256"])
        self.assertEqual(affected, {RADXA_2M_BL1, CIX_2M_BL1})

    def test_legacy_loader_fd_limit_before_and_after_packaging(self):
        for size in (0x200000, 0x201000, 0x20E000):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fixture = SignedFirmwareFixture(root / "pkg", payload=bytes(size), version="1.2.4")
                stage = root / "stage"
                (stage / "Firmwares").mkdir(parents=True)
                (stage / "Firmwares/bootloader3.img").write_bytes(fixture.uefi)
                (fixture.package / "spi_flash_config_ota.json").write_bytes(
                    vendor("1.2.4", "spi_flash_config_ota.json"))
                self.assertGreater(len(fixture.uefi), size)
                selected = dict(fixture.selected, allow_large_bl33=True)
                self.assertEqual(limits(selected)["maximum_fd_size"], 0x200000)
                self.assertEqual(limits(selected)["maximum_slot_size"], 0x402000)
                for fn, args in ((prepare, (stage, fixture.package, True)),
                                 (check_flash, (fixture.flash_fixture()[0], selected)),
                                 (check_ota, (fixture.ota_fixture(), selected))):
                    if size == 0x200000:
                        fn(*args)
                    else:
                        with self.assertRaisesRegex(ChainError, r"loader ceiling 0x200000.*DEBUG_ALLOW_LARGE_IMAGE.*RELEASE.*1\.3\.3"):
                            fn(*args)

    def test_larger_control_and_cix_loader_on_same_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            control = SignedFirmwareFixture(Path(tmp), payload=bytes(0x220000), version="1.3.3")
            check_flash(control.flash_fixture()[0], control.selected)
            check_ota(control.ota_fixture(), control.selected)
            selected = dict(control.selected, output_bl1_sha256=CIX_2M_BL1, allow_large_bl33=True)
            self.assertEqual(limits(selected)["maximum_fd_size"], 0x200000)
            with self.assertRaisesRegex(ChainError, r"loader ceiling 0x200000.*DEBUG_ALLOW_LARGE_IMAGE.*RELEASE.*CIX loader"):
                check_ota(control.ota_fixture(), selected)
            with self.assertRaisesRegex(ChainError, r"loader ceiling 0x200000.*DEBUG_ALLOW_LARGE_IMAGE.*RELEASE.*CIX loader"):
                validate_uefi(control.uefi, selected)

    def test_size_selection_rebuilds_padded_fdf_without_changing_features(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fdf = root / "O6.fdf"
            original = source_fdf(ROOT, "source/unofficial/1.3.3/edk2-stable202611", "O6")
            fdf.write_text(original)
            for target in ("RELEASE", "DEBUG"):
                self.assertEqual(build([sys.executable, "-c", "pass"], fdf, target, root, 0x200000), 0)
                generated = (root / "bl33-sizing/O6-200000.fdf").read_text()
                self.assertEqual(fd_size(generated, target), 0x200000)
                self.assertEqual(generated.split("[FD.", 1)[1], original.split("[FD.", 1)[1])
            self.assertEqual(fdf.read_text(), original)

    def test_actual_fip_boundary_and_consent(self):
        selected = self.fixture.selected
        self.assertEqual(limits(selected)["maximum_slot_size"], 0x3FA000)
        self.assertEqual(select(selected, 0x1F9000, True)["mode"], "original")
        with self.assertRaisesRegex(ChainError, "DEBUG_ALLOW_LARGE_IMAGE=1"):
            select(selected, 0x1F9001)
        self.assertEqual(select(selected, 0x3FA000, True)["slot_size"], 0x3FA000)
        with self.assertRaisesRegex(ChainError, "maximum supported"):
            select(selected, 0x3FA001, True)

    def test_audited_terminal_slots_with_real_vendor_inputs(self):
        for version, original in (("1.3.0", 0x210000), ("1.3.1", 0x1F9000),
                                  ("1.3.2", 0x229000), ("1.3.3", 0x229000)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                # Both boards share PackageTool. The FD alone fits exactly,
                # but its signed wrapper must request the larger allocation.
                fixture = SignedFirmwareFixture(Path(tmp), version=version, payload=bytes(original))
                selected = fixture.selected
                for consent in (False, True):
                    choice = select(selected, original, consent)
                    self.assertEqual(choice["slot_size"], original)
                    self.assertFalse(choice["full_image_only"])
                self.assertGreater(len(fixture.uefi), original)
                with self.assertRaisesRegex(ChainError, "DEBUG_ALLOW_LARGE_IMAGE=1.*no OTA"):
                    select(selected, len(fixture.uefi))
                full, end = fixture.flash_fixture()
                full[end:] = b"\xff" * (len(full) - end)
                enabled = dict(selected, allow_large_bl33=True)
                record = check_flash(full, enabled)["bl33_layout"]
                self.assertEqual(record["slot_size"], 0x3FA000)
                self.assertTrue(record["full_image_only"])
                with self.assertRaisesRegex(ChainError, "reserved size"):
                    check_ota(fixture.ota_fixture(), enabled)
                full[-1] = 0
                with self.assertRaisesRegex(ChainError, "unexpected data"):
                    check_flash(full, enabled)
                self.assertEqual(select(selected, 0x3FA000, True)["slot_size"], 0x3FA000)
                with self.assertRaisesRegex(ChainError, "maximum supported allocation 0x3fa000"):
                    select(selected, 0x3FA001, True)
                for board in ("O6", "O6N"):
                    ref = f"source/unofficial/{version}/edk2-stable202611"
                    self.assertLessEqual(fd_size(source_fdf(ROOT, ref, board), "RELEASE"), original)
                    for path in ("Firmwares/bootloader1.img", "spi_flash_config_all.json"):
                        self.assertEqual(show_file(ROOT, ref, "src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/" + path),
                                         vendor(version, path))

    def test_adaptive_debug_receipt_matches_reauthenticated_full_image(self):
        for board, size in (("O6", 0x234000), ("O6N", 0x220000)):
            with self.subTest(board=board), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fixture = SignedFirmwareFixture(root / "pkg", version="1.3.3", payload=bytes(size))
                (fixture.package / "spi_flash_config_ota.json").write_bytes(vendor("1.3.3", "spi_flash_config_ota.json"))
                (root / "Firmwares").mkdir()
                (root / "Firmwares/bootloader3.img").write_bytes(fixture.uefi)
                layout = prepare(root, fixture.package, True)
                full, end = fixture.flash_fixture()
                full[end:] = b"\xff" * (len(full) - end)
                # Exercise the exact CIX ToC serial transformation and reject
                # even a well-signed but unmodified source FIP in the final SPI.
                with self.assertRaisesRegex(ReconstructionError, "packaged vendor"):
                    debug_layout(full, root, board)
                struct.pack_into("<I", full, 0x288004, 1234)
                ota = root / "cix_flash_ota.bin"
                if board == "O6N":
                    with self.assertRaisesRegex(ReconstructionError, "missing original-layout OTA"):
                        debug_layout(full, root, board)
                    ota.write_bytes(fixture.ota_fixture())
                receipt = debug_layout(full, root, board)
                self.assertEqual(receipt["measured_fd"], size)
                self.assertEqual(receipt["bl33_layout"], layout)
                if board == "O6":
                    ota.write_bytes(fixture.ota_fixture())
                    with self.assertRaisesRegex(ReconstructionError, "stale OTA"):
                        debug_layout(full, root, board)
                    ota.unlink()
                (root / "bl33-layout.json").write_text(json.dumps(dict(layout, offline_only=False)))
                with self.assertRaisesRegex(ReconstructionError, "layout differs"):
                    debug_layout(full, root, board)

    def test_changed_terminal_geometry_cannot_inherit_growth(self):
        for key, value in (("header", 0x200000), ("config_sha256", "0" * 64),
                           ("address", 0x405000), ("size", 0x229000)):
            with self.subTest(key=key):
                selected = copy.deepcopy(self.fixture.selected)
                layout = selected["flash_layout"]
                row = layout if key in ("header", "config_sha256") else layout["entries"]["7"]
                row[key] = value
                with self.assertRaisesRegex(ChainError, "maximum supported"):
                    select(selected, 0x230000, True)
        check_fd(0x400000, self.fixture.selected)
        with self.assertRaisesRegex(ChainError, "reserved RAM"):
            check_fd(0x400001, self.fixture.selected)

    def test_fd_runtime_memory_bound_is_separate_from_flash_capacity(self):
        selected = copy.deepcopy(self.fixture.selected)
        selected["flash_layout"]["entries"]["7"] = {"address": 0x3FE000, "size": 0x402000}
        self.assertEqual(limits(selected)["maximum_slot_size"], 0x402000)
        self.assertEqual(limits(selected)["maximum_fd_size"], 0x400000)
        with tempfile.TemporaryDirectory(prefix="bl33-ram-") as directory:
            oversized = SignedFirmwareFixture(Path(directory), payload=bytes(0x400001))
            with self.assertRaisesRegex(ChainError, "reserved RAM"):
                validate_uefi(oversized.uefi, oversized.selected)

    def test_other_loaders_and_later_allocations_cannot_inherit_extension(self):
        selected = copy.deepcopy(self.fixture.selected)
        selected["bl1_sha256"] = "0" * 64
        with self.assertRaisesRegex(ChainError, "maximum supported"):
            select(selected, 0x200000, True)
        selected = copy.deepcopy(self.fixture.selected)
        selected["flash_layout"]["entries"]["99"] = {"address": 0x700000, "size": 0x1000}
        with self.assertRaisesRegex(ChainError, "overlap"):
            select(selected, 0x200000, True)

    def test_enlargement_keeps_chain_checks_and_requires_full_image(self):
        image, end = self.fixture.flash_fixture()
        image[end:] = b"\xff" * (len(image) - end)
        with self.assertRaisesRegex(ChainError, "reserved size"):
            check_flash(image, self.fixture.selected)
        selected = {**self.fixture.selected, "allow_large_bl33": True}
        result = check_flash(image, selected)
        self.assertEqual(result["bl33_layout"]["mode"], "full-image")
        with self.assertRaisesRegex(ChainError, "reserved size"):
            check_ota(self.fixture.ota_fixture(), selected)
        image[end - 1] ^= 1
        with self.assertRaisesRegex(ChainError, "digest"):
            check_flash(image, selected)

    def test_prepare_changes_only_bl33_slot_and_preserves_source_files(self):
        package = self.fixture.package
        before = {p.name: p.read_bytes() for p in package.glob("spi_flash_config_*.json")}
        with tempfile.TemporaryDirectory(prefix="bl33-stage-") as directory:
            stage = Path(directory)
            (stage / "Firmwares").mkdir()
            (stage / "Firmwares/bootloader3.img").write_bytes(self.fixture.uefi)
            result = prepare(stage, package, True)
            self.assertTrue(result["full_image_only"])
            self.assertTrue(result["offline_only"])
            self.assertTrue((stage / "bl33-full-image-only").is_file())
            for name, original in before.items():
                expected = json.loads(original)
                for row in expected["image_header_groups"]:
                    if row["image_type"] == 7:
                        row["size"] = "0x3fa000"
                self.assertEqual(json.loads((stage / name).read_text()), expected)
                self.assertEqual((package / name).read_bytes(), original)
            self.assertEqual(prepare(stage, package, True), result)
            with self.assertRaisesRegex(ChainError, "DEBUG_ALLOW_LARGE_IMAGE"):
                prepare(stage, package, False)
            config = json.loads((stage / "spi_flash_config_all.json").read_text())
            config["image_header_groups"][0]["size"] = "0x1"
            (stage / "spi_flash_config_all.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(ChainError, "more than"):
                prepare(stage, package, True)

    def test_small_image_after_large_image_restores_original_config_and_ota(self):
        with tempfile.TemporaryDirectory(prefix="bl33-small-") as directory:
            root = Path(directory)
            small = SignedFirmwareFixture(root / "package")
            (small.package / "spi_flash_config_ota.json").write_bytes(vendor("1.3.1", "spi_flash_config_ota.json"))
            stage = root / "stage"
            (stage / "Firmwares").mkdir(parents=True)
            payload = stage / "Firmwares/bootloader3.img"
            payload.write_bytes(self.fixture.uefi)
            self.assertTrue(prepare(stage, small.package, True)["full_image_only"])
            payload.write_bytes(small.uefi)
            self.assertEqual(prepare(stage, small.package, True)["mode"], "original")
            self.assertFalse((stage / "bl33-full-image-only").exists())
            for kind in ("all", "ota"):
                name = f"spi_flash_config_{kind}.json"
                self.assertEqual((stage / name).read_bytes(), (small.package / name).read_bytes())

    def test_source_fdf_resizing_for_every_retained_board_and_target(self):
        seen = set()
        for ref in unofficial_firmware_refs(ROOT):
            for board in ("O6", "O6N"):
                text = source_fdf(ROOT, ref, board)
                if text in seen:
                    continue
                seen.add(text)
                changed = resize_fdf(text, 0x234000)
                for target in ("RELEASE", "DEBUG"):
                    self.assertEqual(fd_size(changed, target), 0x234000, ref)
                self.assertIn("BaseAddress   = 0x84400000", changed)

    def test_only_an_identified_outer_fv_overflow_can_trigger_retry(self):
        text = "FVMAIN_COMPACT.inf\nthe required fv image size 0x201234 exceeds the set fv image size 0x200000\n"
        self.assertEqual(required_size(text, 0x200000), 0x202000)
        for broken in (text.replace("FVMAIN_COMPACT", "OTHER"), text + "file.c:4: error: broken\n",
                       text + "error F002: Failed to build module\n", text + text):
            self.assertIsNone(required_size(broken, 0x200000))
        self.assertIsNone(required_size(text, 0x100000))

    def test_measured_retry_uses_private_fdf_and_preserves_original(self):
        with tempfile.TemporaryDirectory(prefix="bl33-resize-") as directory:
            root = Path(directory)
            fdf = root / "O6.fdf"
            text = source_fdf(ROOT, "source/unofficial/1.3.1/edk2-stable202608", "O6")
            fdf.write_text(text)
            fake = root / "build.py"
            fake.write_text('''import sys
if '-f' not in sys.argv:
 print('FVMAIN_COMPACT.inf')
 print('the required fv image size 0x201234 exceeds the set fv image size 0x1f4000')
 sys.exit(2)
from pathlib import Path
assert '0x202000' in Path(sys.argv[sys.argv.index('-f')+1]).read_text()
print('built')
''')
            self.assertEqual(build([sys.executable, str(fake)], fdf, "RELEASE", root, 0x3FA000), 0)
            self.assertEqual(fdf.read_text(), text)
            attempts = json.loads((root / "bl33-sizing/attempts.json").read_text())
            self.assertEqual([row["fd_size"] for row in attempts], [0x1F4000, 0x202000])
            with self.assertRaisesRegex(ValueError, "selected loader"):
                build([sys.executable, str(fake)], fdf, "RELEASE", root, 0x200000)

    def test_dependency_audit_preserves_dynamic_and_all_level_caveat(self):
        with tempfile.TemporaryDirectory(prefix="debug-sites-") as directory:
            root = Path(directory)
            header = root / "DebugLib.h"
            header.write_text('#define DEBUG_ERROR 0x80000000\n#define DEBUG_BM 0x400\n#define DEBUG_FS 0x8\n')
            source = root / "file.c"
            source.write_text('#define PROGRESS DEBUG_BM\nDEBUG ((PROGRESS, "boot"));\nDebugPrint (-1, "all");\n')
            (root / "file.obj.deps").write_text(f'file.obj: {source} {header}\n')
            report = audit(root, header, 0x408)
            self.assertEqual(report["categories_without_labelled_sites"], ["DEBUG_FS"])
            self.assertIn("Dynamic/all-level", report["limits"])
            source.unlink()
            self.assertFalse(audit(root, header, 0x408)["categories_without_labelled_sites"])

    def test_real_export_mapping_isolates_enlarged_custom_images(self):
        source = show_file(ROOT, 'source/unofficial/1.3.1/edk2-stable202608',
                           'scripts/export_firmware_payload.py').decode()
        function = next(node for node in ast.parse(source).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'payload_mapping')
        scope = {'pathlib': pathlib, 'json': json, 'os': os, 'sys': sys,
                 'should_stage_load_op_rom': lambda *_: False}
        exec(compile(ast.Module(body=[function], type_ignores=[]), 'export_firmware_payload.py', 'exec'), scope)
        with tempfile.TemporaryDirectory(prefix='bl33-export-') as directory:
            root = Path(directory)
            output = root / 'src/Build/O6/RELEASE_GCC'
            output.mkdir(parents=True)
            for enlarged in (False, True, False):
                (output / 'bl33-layout.json').write_text(json.dumps({'full_image_only': enlarged, 'offline_only': enlarged}))
                for mode in ('upstream', 'custom'):
                    names = {dest.name for _, dest in scope['payload_mapping'](root, 'O6', 'RELEASE_GCC', mode)}
                    self.assertEqual('cix_flash_ota.bin' in names, mode == 'upstream' or not enlarged)
                    self.assertEqual('bl33-layout.json' in names, mode == 'custom')
                    if enlarged and mode == 'custom':
                        self.assertEqual(names, {'bl33-offline.spi', 'bl33-layout.json', 'BuildOptions'})
                    else:
                        self.assertTrue({'startup.nsh', 'FlashUpdate.efi', 'cix_flash_all.bin'} <= names)

            # A dangling receipt is still evidence of a previous selection.
            (output / 'tf-a.json').symlink_to('missing-receipt')
            with self.assertRaisesRegex(RuntimeError, 'TF-A receipt without build selection'):
                scope['payload_mapping'](root, 'O6', 'RELEASE_GCC', 'custom')
            (output / '.edk2-cix-build-config').write_text('TF_A=auto\n')
            with self.assertRaisesRegex(RuntimeError, 'stale TF-A selection'):
                scope['payload_mapping'](root, 'O6', 'RELEASE_GCC', 'custom')


if __name__ == "__main__":
    unittest.main()
