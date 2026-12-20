#!/usr/bin/env python3
"""Exercise repeated configuration changes through the real firmware Makefile."""

import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from reconstruction_common import show_file

ROOT = Path(__file__).resolve().parents[2]
FILES = ("src/Makefile", ".github/local/Makefile.local",
         "scripts/validate_make_inputs.py", "scripts/firmware_layout.py",
         "scripts/debug_build_policy.py",
         "src/edk2/MdePkg/Include/Library/DebugLib.h",
         *(f"src/edk2-platforms/Platform/Radxa/Orion/{board}/{board}.fdf" for board in ("O6", "O6N")),
         *(f"src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/spi_flash_config_{kind}.json" for kind in ("all", "ota")))


class FirmwareReconfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="firmware-reconfiguration-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for relative in FILES:
            local = os.environ.get("SOURCE_TEST_ROOT")
            data = (Path(local) / relative).read_bytes() if local else show_file(
                ROOT, os.environ.get("SOURCE_TEST_REF", "source/unofficial/1.3/current"), relative
            )
            dest = self.root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        for relative in ("src/stmm-integration-v1/selection.mk", "src/stmm-integration-v1/payload.mk",
                         "scripts/acpica.py", "scripts/orion-options.mk", "scripts/repo-lock.mk", "scripts/repo_lock.py", "scripts/with_repo_lock.sh"):
            local = os.environ.get("SOURCE_TEST_ROOT")
            path = Path(local) / relative if local else None
            data = path.read_bytes() if path and path.is_file() else show_file(
                ROOT, os.environ.get("SOURCE_TEST_REF", "source/unofficial/1.3/current"), relative, check=False)
            if data:
                dest = self.root / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                if relative.endswith(".sh"):
                    dest.chmod(0o755)
        (self.root / "src/edk2-platforms/Platform/Radxa").mkdir(parents=True, exist_ok=True)
        self.make = shutil.which("gmake") or shutil.which("make")
        self.toolchain = re.search(
            r"build\s+-a\s+AARCH64\s+-t\s+(\w+)",
            (self.root / 'src/Makefile').read_text(),
        ).group(1)
        self.base = {
            "ACPICA_IDENTITY": "20260930:" + "a" * 40 + ":" + "b" * 64,
            "ARTEFACT_MODE": "custom", "FIRMWARE_TARGET": "RELEASE", "ENABLE_DEVICETREE": "true",
            "ENABLE_FIRMWARE_FIXES": "true", "ENABLE_CORE_ORDER": "cix",
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS": "false", "DEBUG_VERBOSE": "false",
            "DEBUG_ON_UART3": "false", "UART3_ENABLE": "false",
            "DEBUG_PRINT_ERROR_LEVEL": "0x80000040", "CIX_RELEASE": "",
            "FORCE_DEBUG_BUILD": "1",  # Exercise invalidation even for size experiments.
            "DEBUG_ALLOW_LARGE_IMAGE": "0",
            "ENABLE_TF_A_FIXES": "false", "EDK2_CIX_REPO_LOCK_HELD": "1",
            "BUILD_METADATA_SCRIPT": "true", "BUILD_DATE": "2026-09-17T00:00:00Z",
            "SOURCE_COMMIT_HASH": "source", "EDK2_COMMIT_HASH": "edk2",
            "EDK2_NON_OSI_COMMIT_HASH": "nonosi", "EDK2_PLATFORMS_COMMIT_HASH": "platforms",
            "FIRMWARE_VERSION": "1.3.1", "UEFI_FW_VERSION": "1.3.1+fixes",
            "PREFERRED_TMP_ROOT": str(self.root / "tmp"),
        }

    def test_raw_preflight_uses_the_selected_experimental_fdf(self):
        relative = "edk2-platforms/Platform/Radxa/Orion/O6/O6.fdf"
        for prefix, size in (("overlay", "0x1f4000"),
                             ("overlay-experimental-uefi-settings", "0x400000")):
            path = self.root / "custom" / prefix / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"Size = {size}|gArmTokenSpaceGuid.PcdFdSize\n")
        for enabled in ("false", "true"):
            result = subprocess.run([
                sys.executable, str(self.root / "scripts/validate_make_inputs.py"), "validate",
                "--repo-root", str(self.root), "--artefact-mode", "custom",
                "--firmware-board", "O6", "--firmware-target", "RELEASE",
                "--enable-experimental-uefi-settings", enabled, "--force-debug-build", "0",
            ], capture_output=True, text=True)
            # Static FD padding no longer predicts the signed image's size.
            # The real custom builder measures and adjusts its selected FDF.
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_buildbox_host_preflight_accepts_custom_large_image_consent(self):
        # This is the real wrapper target, which validates host/container
        # settings without selecting firmware-target or artefact-mode itself.
        for allow in ("0", "1"):
            result = subprocess.run([
                self.make, "--no-print-directory", "-f", str(self.root / ".github/local/Makefile.local"),
                "preflight-wrapper-buildbox", "ARTEFACT_MODE=custom",
                "DEBUG_ALLOW_LARGE_IMAGE=" + allow, "FIRMWARE_DISTRO=trixie",
                "BUILDBOX_PLATFORM=linux/arm64", "CIX_RELEASE=",
            ], cwd=self.root, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The firmware-aware check must still reject an explicit upstream mode.
        result = subprocess.run([
            sys.executable, str(self.root / "scripts/validate_make_inputs.py"), "validate",
            "--repo-root", str(self.root), "--artefact-mode", "upstream",
            "--debug-allow-large-image", "1",
        ], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only supported with ARTEFACT_MODE=custom", result.stderr)

    def test_packaging_stops_immediately_if_layout_preparation_fails(self):
        source = (self.root / "src/Makefile").read_text()
        blocks = re.findall(
            r'\tif \[\[ "\$\(ARTEFACT_MODE\)" == "custom" \]\]; then \\\n'
            r'\t\tpython3 "\$\(REPO_ROOT\)/src/scripts/bl33_layout.py".*?\n\tfi && \\',
            source, re.S,
        )
        self.assertEqual(len(blocks), 2)
        helper = self.root / "src/scripts/bl33_layout.py"
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text('raise SystemExit(7)\n')
        stage, final = self.root / "stage", self.root / "final"
        stage.mkdir()
        final.mkdir()
        # Stale evidence must not turn a failed guard into apparent success.
        (stage / "bl33-layout.json").write_text('{}')
        (stage / "bl33-full-image-only").touch()
        for kind, block in zip(("ota", "all"), blocks):
            probe = self.root / "guard.mk"
            target = "Build/cix_flash_" + kind + ".bin"
            probe.write_text(
                'SHELL := bash\n.ONESHELL:\n.SHELLFLAGS := -eo pipefail -c\n'
                f'REPO_ROOT := {self.root}\nPACKAGE_TOOL := {self.root}\n'
                'ARTEFACT_MODE := custom\nDEBUG_ALLOW_LARGE_IMAGE := 0\n'
                f'{target}:\n\tstage_dir="{stage}"; final_dir="{final}"; \\\n'
                + block + '\n\tprintf "UNEXPECTED CONTINUATION\\n"\n'
            )
            result = subprocess.run([self.make, "--no-print-directory", "-f", str(probe), target],
                                    cwd=self.root, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("UNEXPECTED CONTINUATION\n", result.stdout)
            self.assertFalse((final / "bl33-layout.json").exists())

    def test_compiler_identity_invalidates_the_board_cache(self):
        for board in ("O6", "O6N"):
            output, initial = self.configure(board=board)
            pin = self.base["ACPICA_IDENTITY"]
            self.assertEqual(initial["ACPICA_IDENTITY"], pin)
            stale = output / "cix_flash_all.bin"
            stale.write_bytes(b"previous")
            replacement = pin[:-1] + "c"
            _, updated = self.configure({"ACPICA_IDENTITY": replacement}, board=board)
            self.assertEqual(updated["ACPICA_IDENTITY"], replacement)
            self.assertFalse(stale.exists())

    def test_driver_selections_invalidate_the_board_cache_and_resolve_auto(self):
        for board, default in (("O6", "TRUE"), ("O6N", "FALSE")):
            output, initial = self.configure(board=board)
            self.assertEqual(initial["ORION_X86_OPROM_EMULATOR"], default)
            stale = output / "cix_flash_all.bin"
            for option, value, canonical in (("FIRMWARE_NETWORK", "NO-BoOt", "no-boot"),
                                             ("RTL8126_UNDI", "nO", "off"),
                                             ("RTL8126_DRIVER", "snp", "snp"),
                                             ("RTL8126_DRIVER", "undi", "undi"),
                                             ("ENABLE_INLINE_ECC", "true", "true"),
                                             ("ENABLE_INLINE_ECC", "false", "false"),
                                             ("ENABLE_EXT4", "YES", "true"),
                                             ("ENABLE_DEVICETREE", "false", "false"),
                                             ("X86_OPROM_EMULATOR", "1", "on")):
                stale.write_bytes(b"previous")
                _, changed = self.configure({option: value}, board)
                self.assertFalse(stale.exists())
                self.assertEqual(changed[option], canonical)
                stale.write_bytes(b"variant")
                _, restored = self.configure(board=board)
                self.assertFalse(stale.exists())
                self.assertEqual(initial, restored)

    def test_ext4_does_not_select_other_corrections(self):
        for fixes in ("false", "true"):
            settings = {"ENABLE_FIRMWARE_FIXES": fixes}
            output, control = self.configure(settings)
            self.assertEqual(control["ENABLE_FIRMWARE_FIXES"], fixes.upper())
            stale = output / "cix_flash_all.bin"
            stale.write_bytes(b"control")
            _, selected = self.configure(settings | {"ENABLE_EXT4": "true"})
            self.assertFalse(stale.exists())
            self.assertEqual(selected, control | {"ENABLE_EXT4": "true"})
            stale.write_bytes(b"ext4")
            _, restored = self.configure(settings | {"ENABLE_EXT4": "false"})
            self.assertFalse(stale.exists())
            self.assertEqual(restored, control)

    def test_custom_payload_metadata_changes_invalidate_cached_images(self):
        for key, value in (("MEM_CFG_MEMFREQ", "2750"), ("SOURCE_DATE_EPOCH", "1700000000"),
                           ("PM_CONFIG_SOURCE_DATE_EPOCH", "1700000001")):
            output, _ = self.configure()
            stale = output / "cix_flash_all.bin"
            stale.write_bytes(b"old image")
            _, config = self.configure({key: value})
            self.assertFalse(stale.exists(), key)
            self.assertEqual(config[key], value)

    def configure(self, changes=None, board="O6"):
        settings = {**self.base, **(changes or {})}
        output = self.root / "src/Build" / board / (settings["FIRMWARE_TARGET"] + "_" + self.toolchain)
        stamp = output / ".edk2-cix-build-config"
        result = subprocess.run(
            [self.make, "--no-print-directory", str(stamp.relative_to(self.root / "src")),
             *(f"{key}={value}" for key, value in settings.items())],
            cwd=self.root / "src", capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values = dict(line.split("=", 1) for line in stamp.read_text().splitlines())
        return output, values

    def test_each_firmware_switch_invalidates_previous_outputs_in_both_directions(self):
        cases = {
            "ENABLE_FIRMWARE_FIXES": ("false", "FALSE"),
            "ENABLE_CORE_ORDER": ("performance", "performance"),
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS": ("true", "TRUE"),
            "DEBUG_VERBOSE": ("true", "TRUE"),
            "DEBUG_ALLOW_LARGE_IMAGE": ("1", "1"),
            "DEBUG_ON_UART3": ("true", "TRUE"),
            "UART3_ENABLE": ("true", "TRUE"),
            "DEBUG_PRINT_ERROR_LEVEL": ("2147483649", "0x80000001"),
            "ENABLE_TF_A_FIXES": ("true", "TRUE"),
        }
        for key, (argument, expected) in cases.items():
            with self.subTest(option=key):
                output, before = self.configure()
                stage = output.with_name(output.name + ".build")
                for changes, value in (({key: argument}, expected), ({}, before[key])):
                    output.mkdir(parents=True, exist_ok=True)
                    stage.mkdir(parents=True, exist_ok=True)
                    old_output = output / "cix_flash_all.bin"
                    old_payload = stage / "old-payload"
                    old_output.write_bytes(b"previous configuration")
                    old_payload.write_bytes(b"previous configuration")
                    _, actual = self.configure(changes)
                    self.assertEqual(actual[key], value)
                    self.assertFalse(old_output.exists(), key)
                    self.assertFalse(old_payload.exists(), key)

    def test_identical_configuration_preserves_outputs_and_board_target_isolation(self):
        output, _ = self.configure()
        image = output / "cix_flash_all.bin"
        image.write_bytes(b"existing output")
        self.configure()
        self.assertTrue(image.exists())
        self.configure(board="O6N")
        self.configure({"FIRMWARE_TARGET": "DEBUG"})
        self.assertEqual(image.read_bytes(), b"existing output")

    def test_public_and_buildbox_arguments_follow_each_new_invocation(self):
        probe = self.root / "probe.mk"
        probe.write_text(".PHONY: capture\ncapture:\n\t@printf '%s\\n' $(CAPTURE_ARGS)\n")
        changed = {
            "DEBUG_ALLOW_LARGE_IMAGE": "1",
            "ENABLE_DEVICETREE": "false", "ENABLE_FIRMWARE_FIXES": "false", "ENABLE_CORE_ORDER": "performance",
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS": "true", "DEBUG_VERBOSE": "true",
            "DEBUG_ON_UART3": "true", "UART3_ENABLE": "true",
            "DEBUG_PRINT_ERROR_LEVEL": "0x80000001", "CIX_RELEASE": "",
        }
        for changes in ({}, changed, {}):
            settings = {**self.base, "FIRMWARE_BOARD": "O6", "FIRMWARE_DISTRO": "trixie", **changes}
            for makefile, variable, normalized in (
                (ROOT / "Makefile", "DELEGATED_BUILD_ARGS", False),
                (self.root / ".github/local/Makefile.local", "BUILDBOX_FIRMWARE_ARGS", True),
            ):
                result = subprocess.run(
                    [self.make, "--no-print-directory", "-f", str(makefile), "-f", str(probe),
                     "capture", f"CAPTURE_ARGS=$({variable})",
                     *(f"{key}={value}" for key, value in settings.items())],
                    cwd=self.root, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                actual = dict(line.split("=", 1) for line in result.stdout.splitlines())
                for key in (*changed, "FIRMWARE_BOARD", "FIRMWARE_TARGET", "FIRMWARE_DISTRO"):
                    expected = settings[key]
                    if key != "ENABLE_DEVICETREE" and normalized and expected in ("true", "false"):
                        expected = expected.upper()
                    self.assertEqual(actual.get(key, ""), expected, (variable, key))


if __name__ == "__main__":
    unittest.main()
