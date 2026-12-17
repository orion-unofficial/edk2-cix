"""AP-side decoder for the isolated Orion SE experiment. No hardware transport.

Accept only a response to a single fresh challenge in one measured boot.
The caller binds an independently known boot ID and invalidates the session
before any reset, sleep, ownership change or loss of transport continuity.
"""

from hashlib import sha256
from secrets import token_bytes
from struct import pack, unpack_from
from time import monotonic_ns

from diagnostics.inspect_ddr_config import cdob_record, map_model, remap_windows, require
from experimental.sky1_se.qualify import POLICIES

FID = 0x4f524543
VERSION = 0x0143454f
GROUPS = (3, 12, 0x200, 0x400, 0x800, 0x1000, 0x2000)
SATURATED = 0xffffffff


def boot_discriminator(bl33_entropy):
    """Derive in the trusted boot consumer. Never export or log the input."""
    require(len(bl33_entropy) == 64 and len(set(bl33_entropy)) > 1, 'missing boot entropy')
    return sha256(b'Orion SE boot v1' + bl33_entropy).digest()[:16]


class Session:
    """One ordered stream of observations. No automatic retries or error totals."""

    def __init__(self, se, boot_id, cdob, capacity_gib):
        identities = {digest: (bytes.fromhex(tag), bool(policy))
                      for policy, (tag, digest) in enumerate(POLICIES)}
        digest = sha256(se).hexdigest()
        require(digest in identities, 'unsupported SE binary')
        self.source, self.inline = identities[digest]
        require(len(boot_id) == 16 and any(boot_id), 'missing independent boot identity')
        self.boot_id = bytes(boot_id)
        record = cdob_record(cdob)
        require(record['dram_type'] == 1 and record['channel_mask'] == 15 and record['ranks'] in (1, 2)
                and 0 < record['max_frequency_raw'] <= 3200, 'unreviewed CDOB topology')
        require(capacity_gib in (8, 12, 16, 24, 32, 48, 64), 'unreviewed fitted capacity')
        require(any((record['total_mib'], record['available_mib']) == (layout['total_mib'], layout['available_mib'])
                    for layout in (map_model(capacity_gib, self.inline, mte) for mte in (False, True))),
                'CDOB capacity disagreement')
        self.cdob = record
        self.last = None
        self.invalid = self.failed = False
        self.pending = None

    def invalidate(self, *, failure=False):
        self.failed |= failure
        self.invalid = True
        self.pending = None
        self.last = None

    def _challenge(self):
        return token_bytes(16)

    def request(self, deadline_ns):
        """Build one REE request. The absolute deadline comes from the transport owner."""
        require(not self.invalid and not self.pending, 'session unavailable')
        require(isinstance(deadline_ns, int) and monotonic_ns() < deadline_ns, 'deadline passed')
        challenge = self._challenge()
        if len(challenge) != 16 or not any(challenge) or (self.last and challenge == self.last[12:28]):
            self.invalidate()
            raise ValueError('missing or repeated challenge')
        self.pending = (challenge, deadline_ns)
        return pack('<III', 28, FID, 1) + challenge

    def accept(self, reply):
        """Consume an immutable mailbox copy taken after completion and before reuse."""
        try:
            require(not self.invalid and self.pending is not None, 'unsolicited or stale reply')
            challenge, deadline = self.pending
            self.pending = None
            require(monotonic_ns() < deadline, 'reply timed out')
            require(isinstance(reply, bytes) and len(reply) == 124, 'missing or partial reply')
            require(unpack_from('<3I', reply) == (124, FID, VERSION), 'unexpected framing')
            require(reply[12:28] == challenge and reply[28:44] == self.source and reply[44:60] == self.boot_id,
                    'stale challenge, SE identity or boot')
            flags, start, mib, masks = unpack_from('<4I', reply, 60)
            if masks & 0xfff000:
                self.failed = True
            require(not self.failed, 'positive priming failure')
            bits, link = flags >> 8, (flags >> 4) & 3
            require(flags & 0xcf == (0xcf if self.inline else 15) and mib == self.cdob['total_mib'] and
                    self.cdob['aggregate_ecc_type'] == (5 if self.inline or link else 3), 'policy disagreement')
            if self.inline:
                require(29 <= bits <= 35 and mib == 4 * (1 << (bits - 20)) * 7 // 8 and
                        start == 0x20000000 and masks == 0x0f000fff, 'incomplete cold priming')
            else:
                require(not (bits or start or masks), 'priming on disabled control')
            if self.last:
                require(self.last[60:76] == reply[60:76], 'cold record changed')
            groups = []
            for channel in range(4):
                pos = 76 + channel * 12
                seen, last, count = unpack_from('<3I', reply, pos)
                require(not (seen & ~sum(GROUPS) or last & ~seen) and
                        (not (seen or last or count) or
                         (last and any(not last & ~group for group in GROUPS) and
                          sum(bool(seen & group) for group in GROUPS) <= count)), 'invalid IRQ groups')
                before, prev, total = unpack_from('<3I', self.last, pos) if self.last else (0, 0, 0)
                # Every newly observed group must have arrived. The last
                # report can only cover new bits actually present in it.
                needed = int(bool(last)) + sum(bool(seen & ~before & ~last & group) for group in GROUPS)
                require(count >= total and not before & ~seen and
                        (count == SATURATED or count - total >= needed or
                         (seen, last, count) == (before, prev, total)), 'inconsistent IRQ progression')
                # A group can contain several events. Saturation is irreversible.
                delta = None if count == SATURATED or not self.last else count - total
                groups.append(dict(channel=channel, inline_seen=seen & 15, link_seen=seen & 0x3e00,
                                   last_group=last, reports=count, additional_reports=delta))
            self.last = reply
            return dict(cold_initialisation='primed' if self.inline else 'disabled', link_requested=link,
                        irq_groups=groups, current_mode='unknown', protected_ranges=None)
        except ValueError:
            self.invalidate()
            raise


def check_routing(session, channels):
    """Cross-check the two 32 GiB simulation fixtures. All ranges are half-open.

    CI700 drops two address bits on four-channel configurations. This
    recovers aligned *boundaries*, not a channel hash or an error address.
    CTL555..570 use inclusive, 40-bit limits. Do not silently linearise the
    hole or assume that a BIST generator translates like an AP transaction.
    """
    require(session.last is not None and not session.invalid and set(channels) == set(range(4)),
            'missing cold record or channel')
    cdob = session.cdob
    require(cdob['dram_type'] == 1 and cdob['ranks'] == 2, 'unreviewed remap geometry')
    # Two ranks of 16 row, 10 column and 4 bank bits, 32-bit channel.
    row, col, bank = 16, 10, 4
    shift = (18 - row) + (11 - col) + (4 - bank) + 1
    last = (0xdfff if session.inline else 0xffff) >> shift
    mask = (0xffff >> (shift + 5)) << 8
    for words in channels.values():
        require(len(words) == 25 and all(0 <= word <= SATURATED for word in words), 'short or invalid remap')
        glue, ctl325, ctl326, cs0, mask0, cs1, mask1, order, rotation, *bounds = words
        require(not glue & 0x618 and (ctl325, ctl326) == (0x02000000, 0x00010102),
                'unexpected channel bit drop or rank geometry')
        require((cs0, mask0, cs1, mask1) == (last << 16, mask, ((2 * last + 1) << 16) | (last + 1), mask),
                'chip selects disagree with policy')
        require(order & 0x1f0f == (1 if session.inline else 0x809) and
                bool(rotation & (1 << 24)) == session.inline, 'address order or bank rotation')
        local = remap_windows(bounds)
    remaining = cdob['available_mib'] << 20
    ap = []
    for lo, end in local:
        if remaining:
            span = min(remaining, (end - lo) * 4)
            ap.append([lo * 4, lo * 4 + span])
            remaining -= span
    require(not remaining and ap == cdob['orion_dram_ranges'], 'AP and controller ranges disagree')
    # In this fixture CTL327/329 select contiguous portions of two
    # equally sized ranks. Scale by the ratio of selected CS values,
    # without assuming the counters are DRAM byte addresses.
    gross = (1 << (row + col + bank + 2)) >> 20
    selected = gross * (last + 1) // ((0xffff >> shift) + 1)
    require(selected * cdob['ranks'] * len(channels) == cdob['total_mib'], 'rank and CDOB sizes disagree')
    interval = gap = None
    if session.inline:
        flags, start = unpack_from('<2I', session.last, 60)
        end = start + (1 << (flags >> 8))
        require(start == local[0][0] and end - start == (gross * cdob['ranks']) << 20,
                'BIST parameters disagree with raw channel geometry')
        interval = [start, end]
        if end > local[0][1]:
            gap = [local[0][1], min(end, local[1][0])]
    return dict(ap_data_windows=ap, rank_mib=dict(gross=gross, selected=selected, withheld=gross - selected),
                channel_bist_interval=interval, bist_interval_in_remap_gap=gap, protected_ranges=None)


def simulation_boot():
    """sky1emu's seeded TRNG. The BL2 handoff consumes the first 16 words."""
    state = 0x12345678
    words = []
    for _ in range(32):
        state = (state * 1103515245 + 12345) & 0xffffffff
        words.append(state)
    return boot_discriminator(pack('<16I', *words[16:]))


def check_emulation(se, output, *, reader=None):
    """Replay only the fixed sky1emu challenges and deterministic TRNG fixture."""
    class Simulation(Session):
        challenges = iter((0x00112233, 0xdeadbeef))

        def _challenge(self):
            return pack('<4I', next(self.challenges), 0x44556677, 0x8899aabb, 0xccddeeff)

    def rows(key):
        return [line[len(key):] for line in output.splitlines() if line.startswith(key)]

    record, = rows('cdob=')
    channel_rows = [[int(x, 16) for x in line.split()] for line in rows('remap=')]
    require(len(channel_rows) == 4 and all(channel_rows), 'missing or duplicate remap data')
    cdob = pack('<6I', *(int(x, 16) for x in record.split()))
    boot = simulation_boot()
    session = Simulation(se, boot, cdob, 32)
    first, second = rows('snapshot=')
    for n, reply in enumerate((first, second)):
        session.request(monotonic_ns() + 1000000000)
        report = session.accept(bytes.fromhex(reply))
        expected = [0, 4 if n else 0, 0, 0]
        require([g['reports'] for g in report['irq_groups']] == expected, 'unexpected pre-ACK report count')
    irq = report['irq_groups'][1]
    require((irq['inline_seen'], irq['link_seen'], irq['last_group'], irq['additional_reports']) ==
            (5, 0x1200, 0x1000, 4), 'incorrect IRQ grouping')
    if reader is not None:
        reader(sha256(se).digest(), boot, cdob, bytes.fromhex(first), bytes.fromhex(second))
    return check_routing(session, {ch: words for ch, *words in channel_rows})
