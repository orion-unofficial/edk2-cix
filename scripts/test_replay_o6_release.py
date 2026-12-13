#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import importlib.util
import json
import pathlib
import tempfile
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "src" / "scripts" / "replay_o6_release.py"
SPEC = importlib.util.spec_from_file_location("replay_o6_release", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
REPLAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPLAY)


class ReplayO6ReleaseTests(unittest.TestCase):
    def test_replay_uses_a_separate_structural_acpi_profile(self) -> None:
        makefile = (REPO_ROOT / ".github" / "local" / "Makefile.local").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "DETERMINISTIC_REPLAY_ACPI_PROFILE ?= upstream-$(word 1,",
            makefile,
        )
        self.assertIn('--profile "$(DETERMINISTIC_REPLAY_ACPI_PROFILE)"', makefile)
        self.assertIn(
            '--baseline-file "$(DETERMINISTIC_REPLAY_ACPI_BASELINE)"', makefile
        )
        self.assertIn(
            "DETERMINISTIC_REPLAY_ACPI_BASELINE ?= "
            "validation/replay-acpi-structures.json",
            makefile,
        )
        self.assertNotIn(
            "DETERMINISTIC_REPLAY_ACPI_BASELINE ?= $(REPO_ROOT)/", makefile
        )

        structures = json.loads(
            (REPO_ROOT / "validation" / "replay-acpi-structures.json").read_text(
                encoding="utf-8"
            )
        )["profiles"]
        self.assertEqual(
            set(structures), {"upstream-1.2-bookworm", "upstream-1.3-bookworm"}
        )
        for profile in structures.values():
            self.assertEqual(set(profile["boards"]), {"O6", "O6N"})

        for board in ("O6", "O6N"):
            tables_12 = set(
                structures["upstream-1.2-bookworm"]["boards"][board]["acpi"][
                    "tables"
                ]
            )
            tables_13 = set(
                structures["upstream-1.3-bookworm"]["boards"][board]["acpi"][
                    "tables"
                ]
            )
            self.assertEqual(
                tables_13 - tables_12,
                {
                    "AARCH64/Platform/CIX/Sky1/Drivers/AcpiSocTables/"
                    "AcpiSocTables/OUTPUT/Iort-NoSmmu.acpi"
                },
            )

    def test_recorded_replay_inputs_match_the_validation_profiles(self) -> None:
        replay_root = REPO_ROOT / "validation" / "replay-inputs"
        index = json.loads((replay_root / "index.json").read_text(encoding="utf-8"))
        profiles = json.loads(
            (REPO_ROOT / "validation" / "expected-hashes.json").read_text(
                encoding="utf-8"
            )
        )["profiles"]
        self.assertEqual(
            set(index["releases"]),
            {"1.2.0-1", "1.2.1", "1.2.2", "1.2.3", "1.2.4", "1.3.0", "1.3.1", "1.3.2", "1.3.3"},
        )

        for version, release in index["releases"].items():
            profile = profiles[release["profile"]]
            for board, board_index in release["boards"].items():
                with self.subTest(version=version, board=board):
                    board_root = replay_root / version / board
                    manifest = json.loads(
                        (replay_root / board_index["manifest"]).read_text(
                            encoding="utf-8"
                        )
                    )
                    self.assertEqual(
                        manifest["reference_artefacts"],
                        profile["boards"][board]["artefacts"],
                    )
                    for name, expected in manifest["certificates"].items():
                        payload = (board_root / "certs" / name).read_bytes()
                        self.assertEqual(len(payload), expected["size"])
                        self.assertEqual(hashlib.sha256(payload).hexdigest(), expected["sha256"])
                    env = REPLAY.recorded_environment(board_root / "manifest.json", board)
                    self.assertEqual(dict(line.split("=", 1) for line in env.splitlines()),
                                     manifest["replay_environment"])
                    self.assertNotIn("SIGNING_CERT_SOURCE_DIR=", env)
                    self.assertNotIn("EXACT_REPLAY_NT_FW_SOURCE=", env)

    def test_rejects_cross_board_and_invalid_recorded_environment(self) -> None:
        source = REPO_ROOT / "validation/replay-inputs/1.2.4/O6/manifest.json"
        with self.assertRaisesRegex(ValueError, "board mismatch"):
            REPLAY.recorded_environment(source, "O6N")
        with tempfile.TemporaryDirectory() as tempdir:
            file = pathlib.Path(tempdir) / "manifest.json"
            for key, value in (("BUILD_DATE", "bad\nEXTRA=value"), ("UNEXPECTED", "0")):
                manifest = json.loads(source.read_bytes())
                manifest["replay_environment"][key] = value
                file.write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, "Invalid recorded"):
                    REPLAY.recorded_environment(file, "O6")

    def test_copies_published_nt_fw_as_reference_only(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            flash_dir = root / "flash"
            output_dir = root / "output"
            flash_dir.mkdir()
            (flash_dir / "nt-fw.bin").write_bytes(b"published-bl33")

            reference = REPLAY.copy_reference_files(
                {"FV/SKY1_BL33_UEFI.fd": flash_dir / "nt-fw.bin"}, output_dir
            )

            assert reference is not None
            copied = reference / "FV" / "SKY1_BL33_UEFI.fd"
            self.assertEqual(copied.read_bytes(), b"published-bl33")

    def test_rebuild_wrapper_rebuilds_nt_fw_from_source(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            wrapper = root / "rebuild.sh"
            env_values = {
                "BUILD_DATE": "2026-03-19T00:00:00+00:00",
                "SOURCE_DATE_EPOCH": "1773878400",
                "PM_CONFIG_SOURCE_DATE_EPOCH": "1773878400",
                "SIGNING_CERT_SOURCE_DIR": str(root / "certs"),
            }

            REPLAY.write_rebuild_wrapper(wrapper, env_values, ("firmware",))

            text = wrapper.read_text(encoding="utf-8")
            self.assertIn("ARTEFACT_MODE=upstream", text)
            self.assertNotIn("EXACT_REPLAY_NT_FW_SOURCE=", text)


if __name__ == "__main__":
    unittest.main()
