"""Offline AP rejection and address-boundary tests for the temporary SE transport."""

from hashlib import sha256
from struct import pack
import unittest
from unittest.mock import patch

from experimental.sky1_se import compare, qualify, snapshot as snap


class TestReadOnlySnapshot(unittest.TestCase):
    def setUp(self):
        self.boot = bytes(range(16))
        self.policies = tuple(((bytes([n + 1]) * 16).hex(), sha256(bytes([n])).hexdigest()) for n in range(2))
        for p in (patch.object(snap, 'POLICIES', self.policies), patch.object(snap, 'monotonic_ns', return_value=9)):
            p.start()
            self.addCleanup(p.stop)

    def session(self, enabled=1, **overrides):
        mib = 28672 if enabled else 32768
        cdob = pack('<6I', 0x424f4443, 1, 0x05020f01 if enabled else 0x03020f01, mib, mib, 2750)
        args = dict(se=bytes([enabled]), boot_id=self.boot, cdob=cdob, capacity_gib=32)
        return snap.Session(**{**args, **overrides})

    def response(self, session, irq=(0, 0, 0)):
        request = session.request(10)
        self.assertEqual(request[:12], pack('<3I', 28, snap.FID, 1))
        self.assertEqual(len(request), 28)
        fields = (0x21cf, 0x20000000, 28672, 0x0f000fff) if session.inline else (15, 0, 32768, 0)
        return pack('<III16s16s16s4I3I36x', 124, snap.FID, snap.VERSION, request[12:],
                    session.source, self.boot, *fields, *irq)

    def test_boot_discriminator(self):
        for bad in (b'', bytes(range(63)), bytes([128]) * 64):
            with self.assertRaises(ValueError):
                snap.boot_discriminator(bad)
        for seed in (bytes(range(64)), bytes(range(1, 65))):
            self.assertEqual(snap.boot_discriminator(seed), sha256(b'Orion SE boot v1' + seed).digest()[:16])

    def test_missing_or_wrong_identity(self):
        for changes in (dict(se=b'other'), dict(boot_id=bytes(16)), dict(capacity_gib=16), dict(cdob=bytes(24))):
            with self.assertRaises(ValueError):
                self.session(**changes)

    def test_torn_malformed_or_stale(self):
        for offset in (0, 4, 8, 12, 28, 44, 60, 61, 64, 68, 72, 75, 76, 80, 84, 123, 124):
            s = self.session()
            reply = bytearray(self.response(s))
            if offset == 124:
                reply.pop()
            else:
                reply[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                s.accept(bytes(reply))
            self.assertTrue(s.invalid)
            self.assertIsNone(s.last)
        for bit in (12, 16, 20):
            s = self.session()
            with self.assertRaisesRegex(ValueError, 'positive priming failure'):
                s.accept(self.response(s)[:72] + pack('<I', 0x0f000fff | (1 << bit)) + bytes(48))
            self.assertTrue(s.failed)

    def test_nonce_reuse_closes_session(self):
        s = self.session()
        with patch.object(s, '_challenge', return_value=bytes(range(16))):
            s.accept(self.response(s))
            with self.assertRaisesRegex(ValueError, 'repeated challenge'):
                s.request(10)
        self.assertTrue(s.invalid)
        self.assertIsNone(s.last)

    def test_single_use_and_invalidation(self):
        for event in ('timeout', 'sleep', 'replay'):
            s = self.session()
            reply = self.response(s)
            with self.assertRaises(ValueError):
                s.request(10)
            if event == 'sleep':
                s.invalidate()
            elif event == 'replay':
                s.accept(reply)
                s.request(10)
            with patch.object(snap, 'monotonic_ns', return_value=10 if event == 'timeout' else 9):
                with self.assertRaises(ValueError):
                    s.accept(reply)
            with self.assertRaises(ValueError):
                s.request(11)

    def test_irq_progression(self):
        s = self.session()
        for count, delta in ((2, None), (2, 0), (3, 1), (0xffffffff, None), (0xffffffff, None)):
            r = s.accept(self.response(s, (0x201, 0x200, count)))
            row = r['irq_groups'][0]
            self.assertEqual((row['inline_seen'], row['link_seen'], row['additional_reports']), (1, 0x200, delta))
            self.assertEqual((r['cold_initialisation'], r['current_mode'], r['protected_ranges']),
                             ('primed', 'unknown', None))
        for invalid in ((0x201, 1, 1), (0x205, 1, 3), (0x201, 1, 2), (1, 1, 3),
                        (0x201, 0x201, 3), (0x301, 0x100, 3)):
            s = self.session()
            s.accept(self.response(s, (0x201, 0x200, 2)))
            with self.assertRaises(ValueError):
                s.accept(self.response(s, invalid))

    def test_controller_and_ap_boundaries(self):
        for enabled in (0, 1):
            s = self.session(enabled)
            self.assertEqual(s.accept(self.response(s))['cold_initialisation'], 'primed' if enabled else 'disabled')
            words = [1, 0x02000000, 0x10102, 0x0dff0000 if enabled else 0x0fff0000, 0x7f00,
                     0x1bff0e00 if enabled else 0x1fff1000, 0x7f00, 1 if enabled else 0x809, enabled << 24,
                     0x20000000, 0, 0xffffffff, 1, 0, 32, 0xffffffff, 63] + [0xffffffff, 255] * 4
            words[-1] |= 0x100
            rows = {ch: list(words) for ch in range(4)}
            routing = snap.check_routing(s, rows)
            expected = [[0x80000000, 0x780000000]] if enabled else [
                [0x80000000, 0x800000000], [0x8000000000, 0x8080000000]]
            self.assertEqual(routing['ap_data_windows'], expected)
            self.assertEqual(routing['rank_mib'], dict(gross=4096, selected=4096 - 512 * enabled, withheld=512 * enabled))
            self.assertEqual(routing['channel_bist_interval'], [0x20000000, 0x220000000] if enabled else None)
            self.assertEqual(routing['bist_interval_in_remap_gap'], [0x200000000, 0x220000000] if enabled else None)
            self.assertIsNone(routing['protected_ranges'])
            with patch.dict(s.cdob, total_mib=s.cdob['total_mib'] - 1), self.assertRaisesRegex(ValueError, 'rank'):
                snap.check_routing(s, rows)
            if enabled:
                shorter = s.last[:61] + bytes([32]) + s.last[62:]
                with patch.object(s, 'last', shorter), self.assertRaisesRegex(ValueError, 'BIST'):
                    snap.check_routing(s, rows)
            for pos in range(len(words)):
                rows[2][pos] ^= {0: 8, 8: 1 << 24, 24: 256}.get(pos, 1)
                with self.subTest(position=pos), self.assertRaises(ValueError):
                    snap.check_routing(s, rows)
                rows[2][pos] = words[pos]
            del rows[3]
            with self.assertRaises(ValueError):
                snap.check_routing(s, rows)


class TestNativeReader(unittest.TestCase):
    def test_both_measured_policies(self):
        # Emulate the two deterministic challenges and the four reports on ch1.
        # compare.py additionally exercises the actual source-SE output.
        boot = snap.simulation_boot()
        self.assertEqual(boot.hex(), '5e7da9f879482743744d08e596cc801e')
        for policy, (tag, digest) in enumerate(qualify.POLICIES):
            fields = (0x21cf, 0x20000000, 28672, 0x0f000fff) if policy else (15, 0, 32768, 0)
            cdob = pack('<6I', 0x424f4443, 1, 0x05020f01 if policy else 0x03020f01, fields[2], fields[2], 2750)
            frames = []
            for i, nonce in enumerate((0x00112233, 0xdeadbeef)):
                frames.append(pack('<7I16s16s4I12x3I24x', 124, snap.FID, snap.VERSION, nonce, 0x44556677,
                                   0x8899aabb, 0xccddeeff, bytes.fromhex(tag), boot, *fields,
                                   i * 0x1205, i * 0x1000, i * 4))
            compare.check_reader(bytes.fromhex(digest), boot, cdob, *frames)
