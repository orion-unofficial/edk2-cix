"""SE qualification guardrails. These checks never sign a payload."""

from hashlib import sha256
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experimental.sky1_se import compare, qualify as se


class SeQualificationTests(unittest.TestCase):
    def test_lab_fingerprints_follow_source_patches(self):
        lab = Path(se.__file__).parent
        script = (lab / 'build.sh').read_text()
        pins = ("b4f35820216a0709abca9ccb799820794b466ffa", "8b3f26a5ac38d4fdccbc5c5366229f3e01dafcc0")
        self.assertEqual(len(set(se.POLICIES)), 2)
        for policy, (tag, digest) in enumerate(se.POLICIES):
            h = sha256(("\n".join((*pins, f"orion-b4f-t1-{policy}")) + "\n").encode())
            for name in ('priming', 'hash-length', 'snapshot', 'volatile'):
                h.update((lab / (name + '.patch')).read_bytes())
            self.assertEqual(h.hexdigest()[:32], tag)
            self.assertIn(digest, script)
            self.assertEqual(se.SE_BUILDS[digest], ('control-disabled', 'inline-experimental')[policy])

    def test_reviewed_differences_do_not_mask_a_failed_secure_boot(self):
        # Small synthetic trace. The actual M33 executes separately in compare.py.
        trace = """DIFF DDR: boot: running (47096 writes to 9757 registers, 1783 read, 0 answers)
     reads of 0xb0030004: CIX 265 (plat_get_core_freq 265) | open 190 (plat_get_core_freq 190)
     reads of 0xb004015e: CIX 31 (memcpy 31) | open 29 (memcpy 29)
     flash 0x3f815a (4 bytes): CIX c9 | open ee
ok   DDR: debug service: running (2 writes to 1 registers, 1 read, 0 answers)
ok   DDR: idle: running (1 writes to 1 registers, 2 read, 0 answers)
"""
        for i, case in enumerate(compare.SECURE):
            state = "running" if i in (0, 11) else "system reset, reason 0x547"
            trace += f"ok   secure boot, {case}: boot: {state} (1 writes to 1 registers, 1 read, 0 answers)\n"
        trace += """3 differences, 3194 expected in 4 kinds
  16 x CIX's DDR driver reads registers back
  3063 x CIX's image starts a CSU_PM that fails its checks under secure boot
  13 x after DRAM training CIX's firmware writes
  102 x the open firmware has its own driver for the crypto engine
"""
        for changed in (trace.replace("  16 x", "  17 x").replace("  13 x", "  12 x"),
                        trace.replace("CSU_PM that fails", "CSU_PM that passes")):
            with self.assertRaises(ValueError):
                compare.check_trace(1, changed, "1.2.4", False, False, "secure")
        compare.check_trace(1, trace, "1.2.4", False, False, "secure")
        for a, b in (("system reset, reason 0x547", "running"), ("as signed: boot: running", "as signed: boot: reset"),
                     ("0xb004015e", "0xb004015f"), ("open 190", "open 192"), ("open ee", "open c9"),
                     ("CSU_PM altered", "BL2 altered"), ("DIFF ", "ok   ")):
            with self.subTest(change=a), self.assertRaises(ValueError):
                compare.check_trace(1, trace.replace(a, b, 1), "1.2.4", False, False, "secure")
        for status, inline in ((0, False), (1, True)):
            with self.assertRaises(ValueError):
                compare.check_trace(status, trace, "1.2.4", False, inline, "secure")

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
