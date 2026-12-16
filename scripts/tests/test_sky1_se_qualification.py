"""SE qualification guardrails. These checks never sign a payload."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experimental.sky1_se import qualify as se


class SeQualificationTests(unittest.TestCase):
    def test_only_reviewed_builds_reach_the_package_reader(self):
        data = b"unreviewed"
        with patch.object(se, "git_bytes") as read:
            for digest in (se.sha256(data), *se.SE_BUILDS):
                with self.assertRaisesRegex(se.ChainError, "unexpected compiled SE"):
                    se.candidate("1.2.4", data, digest, {})
            read.assert_not_called()

    def test_restrict_delta_including_unsigned_bytes(self):
        catalog = se.load_catalog()
        for version, (ref, expected, size) in se.REFERENCES.items():
            stock = se.git_bytes(se.ROOT, ref, se.STOCK)
            se.check_payload(stock, version, catalog, {expected})
            payload = stock[se.SE_START:se.SE_START + size]
            se.check_delta(stock, stock, payload, size)
            for offset in (0x1C, 0x9FC, se.SE_DIGEST, se.HEADER_SIG, se.SE_START - 1,
                           se.SE_START, se.SE_START + size, se.SE_SIG + 4 + se.SIG_SIZE,
                           0x53000, 0xA4000, len(stock) - 1):
                with self.subTest(version=version, offset=hex(offset)):
                    changed = bytearray(stock)
                    changed[offset] ^= 1
                    with self.assertRaises(se.ChainError):
                        se.check_delta(stock, changed, payload, size)

    def test_no_export_without_complete_vendor_verification(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            data = root / "test"
            data.write_bytes(b"dummy")
            target = root / "private"
            with self.assertRaises(se.ChainError):
                se.output_path(target)
            argv = ["qualify.py", "--se", str(data), "--se-sha256", se.sha256(data.read_bytes()),
                    "--use-pinned-cix-test-keys", "--private-output", str(target)]
            with (patch.object(sys, "argv", argv), patch.object(se, "output_path", return_value=target),
                  patch.object(se, "candidate", side_effect=[b"legacy", b"later"]),
                  patch.object(se, "verify_payloads", return_value={"status": "verified", "payloads": [
                      {"sha256": se.sha256(b"legacy")}]})):
                with self.assertRaisesRegex(se.ChainError, "incomplete vendor verification"):
                    se.main()
            self.assertFalse(target.exists())
