"""Tests for the Orion opt-in SFH payload and packaging checks."""

from hashlib import sha256
import json
from pathlib import Path
from struct import pack_into
import subprocess
import sys
import tempfile
from unittest.mock import patch
import unittest

from reconstruction_common import ReconstructionError, git_tree_entries, ref_manifest_records, repo_root, show_file
from build import stage_sfh
from build.validate_sfh import (
    FLASH_SIZE,
    INITIAL_MSP,
    MAX_PAYLOAD_SIZE,
    PAYLOAD_OFFSET,
    SRAM_START,
    TABLE_MAGIC,
    TABLE_OFFSET,
    VECTOR_SIZE,
    validate_packaged_payload,
    validate_payload,
)


def raw_payload() -> bytearray:
    result = bytearray(VECTOR_SIZE + 12)
    pack_into("<III", result, 0, INITIAL_MSP, SRAM_START + VECTOR_SIZE + 1,
              SRAM_START + VECTOR_SIZE + 5)
    return result


def flash_fixture(payload: bytes) -> bytearray:
    flash = bytearray(FLASH_SIZE)
    flash[TABLE_OFFSET:TABLE_OFFSET + 4] = TABLE_MAGIC
    pack_into("<I", flash, TABLE_OFFSET + 8, 2)
    pack_into("<4I", flash, TABLE_OFFSET + 16, 9, 0xF0000, 0x1000, 0)
    pack_into("<4I", flash, TABLE_OFFSET + 32, 8, PAYLOAD_OFFSET, len(payload), 0)
    flash[PAYLOAD_OFFSET:PAYLOAD_OFFSET + len(payload)] = payload
    return flash


class ValidateSfhTests(unittest.TestCase):
    def test_pinned_firmware_packaging_entry_point(self):
        # The delegated build invokes this absolute path outside the host checkout.
        cli = repo_root(Path(__file__)) / "scripts/validate_sfh.py"
        with tempfile.TemporaryDirectory() as directory:
            payload = raw_payload()
            Path(directory, "sfh.bin").write_bytes(payload)
            cmd = [sys.executable, "-E", str(cli), "--payload", "sfh.bin"]
            result = subprocess.check_output(cmd, cwd=directory)
            self.assertEqual(json.loads(result), {
                "source_sfh_bytes": len(payload),
                "source_sfh_sha256": sha256(payload).hexdigest(),
            })
            image = flash_fixture(payload)
            image[PAYLOAD_OFFSET] ^= 1
            Path(directory, "flash.bin").write_bytes(image)
            failure = subprocess.run(cmd + ["--image", "flash.bin"], cwd=directory,
                                     capture_output=True, text=True, check=False)
            self.assertEqual(failure.returncode, 1)
            self.assertIn("packaged SFH bytes differ", failure.stderr)
            self.assertEqual(failure.stdout, "")

    def test_only_the_pinned_sfh_tree_is_staged(self):
        repo = repo_root(Path(__file__))
        pins = [r for r in ref_manifest_records(repo, "refs-cix.json") if r.get("component") == "sfh"]
        self.assertEqual(len(pins), 1)
        pin, = pins
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "source"
            for bad in ([], pins * 2, [dict(pin, tree_id="0" * 40)], [dict(pin, object_id="0" * 40)]):
                with patch.object(stage_sfh, "ref_manifest_records", return_value=bad):
                    with self.assertRaises(ReconstructionError):
                        stage_sfh.stage(repo, dest)
                    self.assertFalse(dest.exists())
            stage_sfh.stage(repo, dest)
            self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()},
                             {name: show_file(repo, pin["object_id"], name)
                              for name in git_tree_entries(repo, pin["tree_id"])})
            self.assertTrue((dest / "Makefile").is_file())
            with self.assertRaises(FileExistsError):
                stage_sfh.stage(repo, dest)

    def test_source_payload_and_second_table_entry(self):
        payload = raw_payload()
        validate_payload(payload)
        self.assertEqual(validate_packaged_payload(flash_fixture(payload), payload), TABLE_OFFSET + 32)

    def test_invalid_vectors_and_size(self):
        for changed in (raw_payload()[:VECTOR_SIZE], bytes(MAX_PAYLOAD_SIZE + 4)):
            with self.assertRaisesRegex(ValueError, "vendor extent"):
                validate_payload(changed)
        for offset, value, text in (
            (0, INITIAL_MSP - 4, "initial stack"),
            (4, 0, "reset vector"),
            (4, SRAM_START + VECTOR_SIZE, "Thumb"),
            (8, SRAM_START + 9, "Thumb"),
        ):
            payload = raw_payload()
            pack_into("<I", payload, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaisesRegex(ValueError, text):
                validate_payload(payload)

    def test_rejects_outside_table_extent_and_mismatched_payload(self):
        payload = raw_payload()
        for offset, value, text in (
            (TABLE_OFFSET + 8, 256, "table extent"),
            (TABLE_OFFSET + 16, 8, "one exact raw SFH"),
            (TABLE_OFFSET + 20, PAYLOAD_OFFSET, "overlaps SFH"),
            (TABLE_OFFSET + 36, PAYLOAD_OFFSET + 4, "one exact raw SFH"),
            (TABLE_OFFSET + 40, len(payload) + 4, "one exact raw SFH"),
            (TABLE_OFFSET + 44, 1, "one exact raw SFH"),
            (PAYLOAD_OFFSET, 0, "bytes differ"),
        ):
            flash = flash_fixture(payload)
            pack_into("<I", flash, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaisesRegex(ValueError, text):
                validate_packaged_payload(flash, payload)
