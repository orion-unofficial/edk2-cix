#!/usr/bin/env python3
"""Keep new build safeguards and provenance out of upstream replay."""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from mirror_build_outputs import mirror_raw_outputs
from qualify_compact_build import NETWORK_BOOT, check_boot_modules, compare
from reconstruction_common import ReconstructionError
from test_firmware_build_recipe import source

ROOT = Path(__file__).resolve().parents[1]


class CustomBoundaryTests(unittest.TestCase):
    def test_public_chain_hook_is_absent_for_upstream(self):
        text = (ROOT/'Makefile').read_text()
        definition = re.search(r'define check_firmware_chain\n.*?\nendef', text, re.S).group()
        for mode in ('upstream', 'custom'):
            result = subprocess.run(['make', '-s', '-f', '-', 'probe'], input=definition +
                                    '\nprobe:\n\t@echo \'$(call check_firmware_chain,inputs,build,' + mode + ',)\'\n',
                                    text=True, capture_output=True, check=True)
            if mode == 'upstream':
                self.assertEqual(result.stdout.strip(), ':')
            else:
                self.assertIn('validate_firmware_chain.py', result.stdout)

    def test_source_chain_hooks_execute_only_for_custom(self):
        text = source('src/Makefile')
        lines = [line for line in text.splitlines() if 'python3 "$(FIRMWARE_CHAIN_VALIDATOR)"' in line
                 and '--print-scratch-layout' not in line]
        self.assertGreaterEqual(len(lines), 5)
        # Execute each real guard with a harmless stand-in for its validator;
        # this checks shell branching rather than just looking for a mode label.
        for line in lines:
            self.assertIn('if [[ "$(ARTEFACT_MODE)" == "custom" ]]', line)
            command = re.sub(r'python3 "\$\(FIRMWARE_CHAIN_VALIDATOR\)".*?; fi', 'printf ran; fi', line.strip().removeprefix('@'))
            command = command.removesuffix(' && \\')
            for mode in ('upstream', 'custom'):
                result = subprocess.run(['bash', '-c', command.replace('$(ARTEFACT_MODE)', mode)],
                                        capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout, 'ran' if mode == 'custom' else '')

    def test_raw_mirroring_preserves_upstream_outputs(self):
        with tempfile.TemporaryDirectory(prefix='mirror-boundary-') as tmp:
            root = Path(tmp)
            build = root/'source/src/Build/O6/RELEASE_GCC'
            build.mkdir(parents=True)
            for name in ('cix_flash_all.bin', 'cix_flash_all.raw', 'cix_flash_ota.bin.tmp', 'firmware-rebuild.txt'):
                (build/name).write_text(name)
            for mode in ('upstream', 'custom', 'custom+fixes'):
                paths = mirror_raw_outputs(root/'source', root/'dist', 'release', mode, 'O6', 'RELEASE')
                names = {p.name for p in paths}
                self.assertIn('cix_flash_all.bin', names)
                if mode == 'upstream':
                    self.assertIn('cix_flash_all.raw', names)
                    self.assertIn('cix_flash_ota.bin.tmp', names)
                    self.assertNotIn('firmware-rebuild.txt', names)
                else:
                    self.assertNotIn('cix_flash_all.raw', names)
                    self.assertNotIn('cix_flash_ota.bin.tmp', names)
                    self.assertIn('firmware-rebuild.txt', names)

    def test_compact_mirror_has_separate_full_image_and_no_ota(self):
        with tempfile.TemporaryDirectory(prefix='mirror-compact-') as tmp:
            root = Path(tmp)
            worktree = root / 'source'
            dist = root / 'dist'
            build = worktree / 'src/Build/O6/RELEASE_GCC'
            build.mkdir(parents=True)
            (build / 'cix_flash_all.bin').write_bytes(b'full image')
            (build / 'cix_flash_ota.bin').write_bytes(b'OTA')
            mode = 'custom+fixes+compact-no-network-boot'
            compact, = mirror_raw_outputs(worktree, dist, 'release', mode, 'O6', 'RELEASE')
            self.assertEqual(compact.name, 'cix_flash_all.bin')
            ordinary = mirror_raw_outputs(worktree, dist, 'release', 'custom+fixes', 'O6', 'RELEASE')
            self.assertEqual({path.name for path in ordinary}, {'cix_flash_all.bin', 'cix_flash_ota.bin'})
            self.assertNotEqual(compact.parent, ordinary[0].parent)

    def test_compact_signed_evidence_requires_matching_control_and_recovery_shell(self):
        build = dict.fromkeys(("harness_commit", "source_ref", "source_commit", "source_tree",
                               "render_tree", "bl1_sha256"), "same")
        control = {"selection": "off", "build": build,
                   "bl33": {"flash_bytes": 8, "bl33_offset": 4, "fd_bytes": 4, "compressed_bytes": 3,
                            "signed_bl33_bytes": 4, "ui_names": ["Shell", *NETWORK_BOOT]}}
        compact = {"selection": "no-network-boot", "build": build,
                   "bl33": control["bl33"] | {"compressed_bytes": 2, "signed_bl33_bytes": 3,
                                              "ui_names": ["Shell"]}}
        check_boot_modules(control["bl33"], False)
        check_boot_modules(compact["bl33"], True)
        self.assertEqual(compare(control, compact), {"fd_bytes": 0, "compressed_bytes": 1, "signed_bl33_bytes": 1})
        with self.assertRaisesRegex(ReconstructionError, "network boot drivers"):
            check_boot_modules(control["bl33"], True)
        with self.assertRaisesRegex(ReconstructionError, "embedded recovery shell"):
            check_boot_modules({"ui_names": []}, True)
        with self.assertRaisesRegex(ReconstructionError, "render_tree"):
            compare(control, compact | {"build": build | {"render_tree": "different"}})

    def test_source_sfh_mirror_is_bound_to_full_image_and_keeps_vendor_ota(self):
        with tempfile.TemporaryDirectory(prefix='mirror-sfh-') as tmp:
            root = Path(tmp)
            worktree = root / 'source'
            dist = root / 'dist'
            build = worktree / 'src/Build/O6/RELEASE_GCC'
            build.mkdir(parents=True)
            image = b'compiled full image'
            (build / 'cix_flash_all.bin').write_bytes(image)
            (build / 'cix_flash_ota.bin').write_bytes(b'vendor OTA')
            report = build / 'sfh-validation.json'
            report.write_text(json.dumps({'image_sha256': sha256(image).hexdigest()}))

            source_outputs = mirror_raw_outputs(worktree, dist, 'release', 'custom+source_sfh', 'O6', 'RELEASE')
            self.assertEqual({path.name for path in source_outputs}, {'cix_flash_all.bin', 'sfh-validation.json'})

            vendor_outputs = mirror_raw_outputs(worktree, dist, 'release', 'custom', 'O6', 'RELEASE')
            self.assertEqual({path.name for path in vendor_outputs}, {'cix_flash_all.bin', 'cix_flash_ota.bin'})

            (build / 'cix_flash_all.bin').write_bytes(b'new image with stale receipt')
            with self.assertRaisesRegex(ReconstructionError, 'receipt does not match'):
                mirror_raw_outputs(worktree, dist, 'release', 'custom+source_sfh', 'O6', 'RELEASE')
            output, = (path for path in source_outputs if path.name == 'cix_flash_all.bin')
            self.assertEqual(output.read_bytes(), image)


if __name__ == '__main__':
    unittest.main()
