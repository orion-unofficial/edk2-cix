#!/usr/bin/env python3
"""Execute the linked Orion SNP and packaged noncoherent DMA PEs offline."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
import sys
from uuid import UUID
from zlib import crc32

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc, __version__
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_X0

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experimental.sky1_pcie.probe_undi import (
    BOOT, CHILD, CPU, DEVICE_ERROR, DMA, DONE, HANDLE, IMAGE, IOMMU, MAC,
    NOT_FOUND, OUT_OF_RESOURCES, PATH, PCI, PEER, ROOTS, STUB, TABLE, TX,
    UNSUPPORTED, Endpoint, FirmwareDma, call, require,
)

DRIVER, ST = 0x100780, 0x300000
ERR = 1 << 63
SMALL, BUSY, TIMEOUT, NOT_STARTED = (ERR | i for i in (5, 6, 18, 19))
OWN, END, FRAME = 1 << 31, 1 << 30, 3 << 28
PCIID = UUID('4cf5b200-68b8-4ca5-9eec-b23e3f50029a').bytes_le
PATHID = UUID('09576e91-6d3f-11d2-8e39-00a0c969723b').bytes_le
SNPID = UUID('a19832b9-ac25-11d3-9a2d-0090273fc14d').bytes_le
BINDID = UUID('18a031ab-b443-4d1a-a5c0-0c09261e9f71').bytes_le
BEFORE_ID = UUID('8be0e274-3970-4b44-80c5-1ab9502f3bfc').bytes_le
BEFORE, EXIT = 0x200, 0x201
REVISIONS = (0x64900000, 0x64a00000)


def load(cpu, raw, base=IMAGE):
    """Map the AArch64 PE32+ UEFI driver and apply its DIR64 relocations."""
    p = unpack_from('<I', raw, 60)[0]
    pe, arch, count = unpack_from('<IHH', raw, p)
    require((pe, arch, count) == (0x4550, 0xaa64, 3), 'expected AArch64 PE')
    require(unpack_from('<H', raw, p + 24)[0] == 0x20b and unpack_from('<H', raw, p + 92)[0] == 11,
            'expected PE32+ boot service driver')
    require(unpack_from('<Q', raw, p + 48)[0] == 0, 'unexpected preferred address')
    size = unpack_from('<I', raw, p + 80)[0]
    require(len(raw) == size <= 0x100000, 'unexpected PE layout')
    cpu.mem_map(base, size)
    for i in range(count):
        rva, length, offset = unpack_from('<III', raw, p + 264 + 40 * i + 12)
        require(rva == offset and rva + length <= size, 'expected flat sections')
    cpu.mem_write(base, raw)
    pos, length = unpack_from('<II', raw, p + 176)
    end = pos + length
    while pos < end:
        page, n = unpack_from('<II', raw, pos)
        if not n:
            require(not any(raw[pos:end]), 'relocation padding')
            break
        require(8 <= n <= end - pos and n % 4 == 0, 'invalid relocation block')
        for item in unpack_from(f'<{(n - 8) // 2}H', raw, pos + 8):
            if not item:
                continue
            location = page + (item & 4095)
            require(item >> 12 == 10 and location <= size - 8, 'expected DIR64')
            cpu.mem_write(base + location, pack('<Q', base + unpack_from('<Q', raw, location)[0]))
        pos += n
    return base + unpack_from('<I', raw, p + 40)[0]


class Controller(Endpoint):
    """Emulate OCP completion, queue pointers and descriptor ownership only."""

    def __init__(self, cpu, rev):
        super().__init__(cpu, rev)
        self.rev = rev
        self.regs[0x19e0:0x19e6] = MAC
        self.regs[0xd3] = 0x32
        pack_into('<H', self.regs, 0xe2, 0x103)
        self.words[0xb8, 0xa420] = 3
        self.words[0xb8, 0xb820] = 0
        self.stuck = False
        self.drain = 0
        self.phys = 0
        self.ti = self.ri = 0
        self.offset = 0

    def access(self, read, width, bar, offset, buf):
        if offset == 0xd3 and read and (self.stuck or self.drain):
            if self.drain:
                self.drain -= 1
            self.cpu.mem_write(buf, b'\x02')
            return
        if offset in (0xb0, 0xb8) and not read:
            require(width == 2 and bar == 2, 'OCP width')
            command = unpack_from('<I', self.cpu.mem_read(buf, 4))[0]
            reg, val = (command >> 15) & 0xfffe, command & 0xffff
            key = offset, reg
            if offset == 0xb0 and 0xf800 <= reg <= 0xf9fe:
                key += (self.words.get((offset, 0xe446), 0) & 3,)
            if key == (0xb8, 0xa438):
                key += (self.words.get((offset, 0xa436), 0),)
            if command & OWN:
                self.words[key] = val & (0x7fff if key == (0xb8, 0xa400) else 0xffff)
                if offset == 0xb8:
                    self.phys += 1
            self.words[0xb8, 0xb800] = 0x40 if self.words[0xb8, 0xb820] & 0x10 else 0
            pack_into('<I', self.regs, offset, self.words.get(key, 0) | (~command & OWN))
            return
        if offset == 0x90 and not read:
            require(self.tx is None and self.cpu.mem_read(buf, 2) == b'\1\0', 'invalid kick')
            self.polls += 1
            ring = self.ring(0x20, self.ti)
            flags, ext, addr = unpack_from('<IIQ', self.cpu.mem_read(ring, 16))
            require((flags & (OWN | FRAME | END)) == OWN | FRAME | (END if self.ti == 255 else 0)
                    and not ext, 'TX descriptor')
            self.tx = ring, flags, self.translate(addr, flags & 0xffff)
            return
        if offset == 0x37 and not read and self.cpu.mem_read(buf, 1)[0] & 0x10:
            require(not self.stuck and not self.drain, 'reset before drain')
            self.tx = None
            self.ti = self.ri = 0
        super().access(read, width, bar, offset, buf)
        if offset == 0x40 and not read:
            value = unpack_from('<I', self.regs, 0x40)[0]
            pack_into('<I', self.regs, 0x40, (value & ~0x7cf00000) | self.rev)

    def translate(self, addr, length):
        host = addr - self.offset
        require(len(self.mappings) == 1 and self.common <= host and
                host + length <= self.common + next(iter(self.mappings.values()))[1], 'DMA outside mapping')
        return host

    def ring(self, reg, i):
        require(self.regs[0x37] & 12 == 12, 'device inactive')
        base = unpack_from('<Q', self.regs, reg)[0]
        require(base and not base % 256, 'unaligned ring')
        return self.translate(base + i * 16, 16)

    def complete(self, expected, error=False):
        ring, flags, addr = self.tx
        require(flags & 0xffff == len(expected) and self.cpu.mem_read(addr, len(expected)) == expected,
                'invalid TX payload')
        self.cpu.mem_write(ring, pack('<I', (flags & ~OWN) | (int(error) << 23)))
        self.tx = None
        self.ti = (self.ti + 1) % 256

    def deliver(self, frame, error=False):
        ring = self.ring(0xe4, self.ri)
        addr, ext, flags = unpack_from('<QII', self.cpu.mem_read(ring, 16))
        require(not ext and flags == OWN | 2048 | (END if self.ri == 255 else 0), 'RX ownership')
        addr = self.translate(addr, len(frame) + 4)
        self.cpu.mem_write(addr, frame + pack('<I', crc32(frame)))
        # Include RSS metadata so accidental reuse as a DMA pointer is caught.
        self.cpu.mem_write(ring, pack('<QII', 0xbad, 0, FRAME | len(frame) + 4 | (int(error) << 22)))
        self.ri = (self.ri + 1) % 256
        return ring


class Guest:
    def __init__(self, raw, iommu, root=3, revision=REVISIONS[0], offset=0):
        self.cpu = cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        entry = load(cpu, raw)
        cpu.mem_map(BOOT, 0x41000)
        cpu.mem_map(ST, 0x20000)
        cpu.mem_map(0x40d0000, 4096)
        cpu.mem_write(0x40d0018, bytes([0x90]))
        cpu.mem_write(ST + 8, pack('<I', 0x2006e))
        cpu.mem_write(ST + 0x58, pack('<QQ', ST + 0x400, BOOT))
        cpu.mem_write(PATH, b'\x7f\xff\x04\0')
        for base, start, size in ((BOOT, STUB, 0x180), (PCI, STUB + 0x200, 0x90)):
            for i in range(0, size, 8):
                self.store(base + i, start + i)
        self.nic = Controller(cpu, revision)
        self.nic.offset = offset
        self.dma = FirmwareDma(cpu, iommu, 'native')
        self.heap = 0x101000
        self.events = {}
        self.pool = {}
        self.owners = set()
        self.private = self.snp = self.binding = None
        self.cfg = bytearray(256)
        self.bus_number = {3: 1, 4: 0x31}.get(root, 0xff)
        self.base = ROOTS[root][0]
        pack_into('<HH', self.cfg, 0, 0x10ec, 0x8126)
        pack_into('<I', self.cfg, 24, self.base + 4)
        self.fault = None
        self.signals = 0
        self.stalls = 0
        self.tpl = 4
        self.exiting = False
        self.map_key = 1
        self.trace = []
        cpu.hook_add(UC_HOOK_CODE, self.service, begin=STUB, end=DONE - 1)
        call(cpu, IOMMU + 0x1b34, ST + 0x180, ST)
        call(cpu, entry, DRIVER, ST)
        require(self.dma.protocol and self.binding, 'binding and DMA entry points')
        self.initial = dict(self.pool)

    def store(self, addr, val):
        self.cpu.mem_write(addr, pack('<Q', val))

    def ptr(self, addr):
        return unpack_from('<Q', self.cpu.mem_read(addr, 8))[0]

    def faulted(self, kind):
        if self.fault == kind:
            self.fault = None
            return True
        return False

    def service(self, cpu, address, size, data):
        a, b, c, d, e, f = (cpu.reg_read(UC_ARM64_REG_X0 + i) for i in range(6))
        op = address - STUB
        dma, nic = self.dma, self.nic
        require(not self.exiting or op not in (0x28, 0x30, 0x40, 0x48, 0x248, 0x250, 0x258, 0x260),
                'ExitBootServices changed memory ownership')
        status = 0
        if op == 0x318:
            _, request, args = dma.pending
            if request == 0x250:
                cookie = args[0]
                require(not a and cookie in nic.mappings and cookie not in dma.pool, 'guest Unmap failed')
                nic.mappings.pop(cookie)
                cpu.reg_write(UC_ARM64_REG_PC, dma.pending[0])
                dma.pending = None
            elif request == 0x248 and not a and nic.offset:
                # The packaged DMA path is identity. Insert an additional
                # synthetic, non-identity PCI translation after it returns.
                dma.returned(cpu, self.ptr, nic, a)
                self.store(args[3], args[1] + nic.offset)
            else:
                dma.returned(cpu, self.ptr, nic, a)
            return
        if op == 0x28:
            require(a == 1 and b == 6 and c == 144 and DMA + c * 4096 <= self.ptr(d), 'runtime DMA arena')
            cpu.mem_map(DMA, c * 4096)
            self.map_key += 1
            dma.pages[DMA] = c, 8
            self.store(d, DMA)
        elif op == 0x30:
            require(not nic.mappings and dma.pages.pop(a) == (b, 8), 'DMA page leak or cache attributes')
            cpu.mem_unmap(a, b * 4096)
            self.map_key += 1
        elif op == 0x300:
            pages, flags = dma.pages[a]
            cpu.mem_write(b, pack('<4Q', a, pages * 4096, 0x4009, flags))
        elif op == 0x308:
            pages, _ = dma.pages[a]
            require(b == pages * 4096 and c in (8, 0x4001), 'DMA attributes')
            dma.pages[a] = (pages, c)
        elif op == 0x310:
            require(a == CPU and d in (0, 2), 'invalid cache request')
            dma.flushes.append((b, c, d))
        elif op == 0x320:
            require(a == IOMMU + 0x2030 and b == 0x5a, 'unexpected PCD')
            status = 0x17fffffff
        elif op == 0x140:
            if cpu.mem_read(a, 16) == bytes.fromhex('b1ccba26426fd411bce70080c73c8881'):
                self.store(c, CPU)
            elif a == IOMMU + 0x2010:
                self.store(c, TABLE + 0x100)
                self.store(TABLE + 0x120, STUB + 0x320)
            else:
                status = NOT_FOUND
        elif op == 0x40:
            guest_dma = IOMMU <= cpu.reg_read(UC_ARM64_REG_LR) < IOMMU + 0x4000
            if guest_dma and dma.reject_allocation(b):
                status = OUT_OF_RESOURCES
            else:
                self.pool[self.heap] = b
                if guest_dma:
                    dma.pool[self.heap] = b
                self.store(c, self.heap)
                self.heap += (b + 15) & ~15
                require(self.heap < 0x120000, 'out of pool')
        elif op == 0x48:
            require(a not in [v[2] for v in self.events.values()], 'free with live event')
            self.pool.pop(a)
            dma.pool.pop(a, None)
        elif op == 0x18:
            require(a >= self.tpl, 'TPL inversion')
            status, self.tpl = self.tpl, a
        elif op == 0x20:
            self.tpl = a
        elif op == 0xf8:
            require(a <= 100000, 'unbounded stall')
            self.stalls += 1
        elif op == 0x170:
            require(a == BEFORE and b == 8 and cpu.mem_read(e, 16) == BEFORE_ID, 'before-exit group')
            if self.faulted('before'):
                status = OUT_OF_RESOURCES
            else:
                self.events[a] = (0x320000 + a, c, d)
                self.store(f, 0x320000 + a)
        elif op == 0x50:
            require(a in (0x100, 0x201) and b == 16, 'event type')
            if (a == 0x100 and self.faulted('event')) or (a == 0x201 and self.faulted('exit')):
                status = OUT_OF_RESOURCES
            else:
                self.events[a] = (0x320000 + a, c, d)
                self.store(e, 0x320000 + a)
        elif op == 0x70:
            self.events.pop(a - 0x320000)
        elif op == 0x68:
            require(a == self.events[0x100][0], 'wrong WaitForPacket signal')
            self.signals += 1
        elif op == 0x80:
            if self.ptr(a) == DRIVER:
                require(cpu.mem_read(b, 16) == BINDID and not self.binding, 'driver binding GUID')
                self.binding = d
            else:
                require(self.ptr(a) == HANDLE and not self.private, 'parent installation')
                self.private = d
        elif op == 0x90:
            require(a == HANDLE and c == self.private and not self.snp, 'parent removal')
            self.private = None
        elif op == 0x98:
            require(a == HANDLE, 'wrong parent')
            self.store(c, PATH if cpu.mem_read(b, 16) == PATHID else self.private)
        elif op == 0x118:
            require(a == HANDLE and cpu.mem_read(b, 16) == PCIID and d == DRIVER and f in (8, 16), 'PCI open')
            if f == 8 and self.faulted('child'):
                status = DEVICE_ERROR
            elif e in self.owners:
                status = ERR | 20
            else:
                self.owners.add(e)
                self.store(c, PCI)
        elif op == 0x120:
            require(a == HANDLE and c == DRIVER, 'wrong close')
            self.owners.remove(d)
        elif op == 0x148:
            if IOMMU <= c < IOMMU + 0x4000:
                require(dma.protocol is None and self.ptr(c) == 0x10000, 'DMA protocol')
                dma.protocol = c
            else:
                require(not self.ptr(a) and not self.snp and not f and cpu.mem_read(b, 16) == SNPID and
                        cpu.mem_read(d, 16) == PATHID and cpu.mem_read(e + 4, 6) == MAC, 'MAC child')
                if self.faulted('install'):
                    status = DEVICE_ERROR
                else:
                    self.snp = c
                    self.path = e
                    self.store(a, CHILD)
        elif op == 0x150:
            require(a == CHILD and CHILD not in self.owners and self.snp == c, 'child release')
            if self.faulted('remove'):
                status = DEVICE_ERROR
            else:
                self.snp = None
        else:
            require(a == PCI, ('unknown service', hex(op)))
            status = self.pci(op, b, c, d, e, f)
            if status is None:
                return
        cpu.reg_write(UC_ARM64_REG_X0, status)
        cpu.reg_write(UC_ARM64_REG_PC, cpu.reg_read(UC_ARM64_REG_LR))

    def pci(self, op, b, c, d, e, f):
        nic, cpu = self.nic, self.cpu
        if op == 0x270:
            require(not self.exiting, 'late PCI location query')
            for slot, value in zip((b, c, d, e), (0, self.bus_number, 0, 0)):
                self.store(slot, value)
        elif op == 0x280:
            require(b == 2, 'access to non-MMIO BAR')
            size = 4096 if self.faulted('bar') else 65536
            descriptor = pack('<BHBBBQQQQQBB', 0x8a, 43, 0, 0, 0, 64, self.base,
                              self.base + size - 1, 0, size, 0x79, 0)
            cpu.mem_write(self.heap, descriptor)
            self.store(d, self.heap)
            self.pool[self.heap] = len(descriptor)
            self.heap += 64
        elif op == 0x230:
            cpu.mem_write(e, bytes(self.cfg[c:c + (d << b)]))
        elif op == 0x278:
            if b == 4:
                self.store(d, 0x600)
            else:
                require(b in (2, 3) and c in (0x200, 0x400), 'unexpected PCI attribute')
                if b == 2:
                    if c == 0x400:
                        require(nic.mappings and not nic.regs[0x37] & 12, 'bus master before mapping')
                    if not (c == 0x400 and self.faulted('master')):
                        self.cfg[4] |= c >> 8
                elif not (c == 0x400 and self.faulted('disable')):
                    self.cfg[4] &= ~(c >> 8)
                self.trace.append(('decode', self.cfg[4]))
        elif op in (0x210, 0x218):
            require(self.cfg[4] & 2 and c == 2 and e == 1, 'MMIO without decoding')
            if op == 0x218 and d == 0x90 and self.faulted('kick'):
                return DEVICE_ERROR
            if op == 0x218 and d == 0xe4 and self.faulted('ring'):
                return DEVICE_ERROR
            if op == 0x218 and d == 0x37 and cpu.mem_read(f, 1) == b'\x0c' and nic.regs[d] == 0:
                require(self.cfg[4] == 6 and nic.mappings, 'early enable')
            nic.access(op == 0x210, b, c, d, f)
        elif op in (0x248, 0x250, 0x258, 0x260):
            require(not self.cfg[4] & 4 and not nic.regs[0x37] & 12 and not nic.tx, 'unsafe DMA release')
            self.trace.append(('dma', op))
            if op == 0x248:
                require(b == 2 and c == DMA and self.ptr(d) == 144 * 4096, 'expected a common buffer')
            elif op == 0x250 and self.faulted('unmap'):
                return DEVICE_ERROR
            elif op == 0x260 and self.faulted('free'):
                return DEVICE_ERROR
            self.dma.dispatch(cpu, self.ptr, op, (b, c, d, e, f))
            return None
        else:
            raise ValueError(f'unsupported port/config access {op:#x}')
        return 0

    def bind(self, expected=0):
        call(self.cpu, self.ptr(self.binding + 8), self.binding, HANDLE, 0, expected=expected)
        if not expected:
            require(self.owners == {HANDLE, CHILD} and set(self.events) == {0x100, BEFORE, EXIT} and self.snp,
                    'incomplete binding')

    def unbind(self, expected=0):
        self.store(TX + 0x800, CHILD)
        call(self.cpu, self.ptr(self.binding + 16), self.binding, HANDLE, 1, TX + 0x800, expected=expected)
        if not expected:
            call(self.cpu, self.ptr(self.binding + 16), self.binding, HANDLE, 0, 0)
            self.clean()

    def clean(self):
        require(not self.owners and not self.events and not self.private and not self.snp and
                not self.nic.mappings and not self.dma.pages and not self.dma.pending and
                self.pool == self.initial and not self.cfg[4] and self.tpl == 4, 'leak after detach')

    def net(self, index, *args, expected=0):
        call(self.cpu, self.ptr(self.snp + index * 8), self.snp, *args, expected=expected)
        require(self.tpl == 4, 'raised TPL on return')

    def event(self, kind):
        event, fn, obj = self.events[kind]
        require(obj in self.pool, 'stale notification')
        self.exiting |= kind == EXIT
        self.tpl = level = 8 if kind == BEFORE else 16
        call(self.cpu, fn, event, obj, expected=None)
        require(self.tpl == level, 'notification TPL leak')
        self.tpl = 4

    def init(self):
        self.bind()
        self.net(1)
        self.net(3, 0, 0)
        self.net(6, 5, 16, 1, 0, 0)


PACKET = PEER + MAC + bytes.fromhex('0800') + bytes(range(64))
RX = MAC + PEER + PACKET[12:]


def send(g):
    g.cpu.mem_write(TX, PACKET)
    g.net(12, 0, len(PACKET), TX)


def recycle(g, addr):
    g.net(11, TX + 256, TX + 264)
    require(g.ptr(TX + 264) == addr, 'TX returned early or lost')


def exchange(g):
    send(g)
    g.net(12, 0, len(PACKET), TX, expected=BUSY)
    recycle(g, 0)
    g.nic.complete(PACKET)
    recycle(g, TX)
    recycle(g, 0)
    signals = g.signals
    g.event(0x100)
    require(g.signals == signals, 'spurious packet indication')
    desc = g.nic.deliver(RX)
    g.event(0x100)
    require(g.signals == signals + 1, 'missing packet indication')
    g.store(TX + 128, 1)
    g.net(13, 0, TX + 128, TX, expected=SMALL)
    require(g.ptr(TX + 128) == len(RX), 'wrong packet size')
    g.net(13, TX + 136, TX + 128, TX, TX + 160, TX + 192, TX + 224)
    require(g.cpu.mem_read(TX, len(RX)) == RX and g.ptr(TX + 136) == 14 and
            g.cpu.mem_read(TX + 160, 6) == PEER and g.cpu.mem_read(TX + 192, 6) == MAC and
            g.cpu.mem_read(TX + 224, 2) == b'\0\x08', 'incorrect received frame')
    require(g.ptr(desc + 8) >> 63, 'RX not returned')


def link_readiness(g):
    """Separate carrier, TX completion and peer response on a single binding."""
    local, peer = bytes([192, 0, 2, 1]), bytes([192, 0, 2, 2])
    arp = bytes.fromhex('0806 0001 0800 06 04')
    request = (PEER + MAC + arp + b'\0\1' + MAC + local + PEER + peer).ljust(60, b'\0')
    reply = (MAC + PEER + arp + b'\0\2' + PEER + peer + MAC + local).ljust(60, b'\0')
    g.nic.regs[0x6c] = 0
    g.init()
    g.net(6, 1, 4, 0, 0, 0)  # Unicast only.
    # AArch64 SNP.Mode (slot 15), EFI_SIMPLE_NETWORK_MODE.MediaPresent.
    media = g.ptr(g.snp + 15 * 8) + 10 * 4 + 19 * 32 + 4
    stalls = g.stalls
    g.cpu.mem_write(TX, request)
    for up in (False, True):
        g.nic.regs[0x6c] = 2 if up else 0
        g.net(11, 0, 0)
        require(g.cpu.mem_read(media, 1) == bytes([up]), 'stale carrier')

    # Lose carrier between GetStatus and Transmit. Each send must check it.
    g.nic.regs[0x6c] = 0
    g.net(12, 0, len(request), TX, expected=BUSY)
    require(g.nic.tx is None and g.cpu.mem_read(media, 1) == b'\0', 'stale link on TX')
    g.nic.regs[0x6c] = 2
    for _ in range(2):
        g.net(12, 0, len(request), TX)
        require(g.cpu.mem_read(media, 1) == b'\1', 'carrier did not recover')
        g.nic.complete(request)
        recycle(g, TX)
        require(g.ptr(TX + 256) == 2, 'TX completion alone signalled RX')
        g.store(TX + 128, len(reply))
        g.net(13, 0, TX + 128, TX, 0, 0, 0, expected=BUSY)

    # Keep carrier up. Only the caller's retry receives a reply.
    g.nic.deliver(reply)
    g.net(11, TX + 256, 0)
    require(g.ptr(TX + 256) == 1, 'missing RX indication')
    g.net(13, 0, TX + 128, TX, 0, 0, 0)
    require(g.ptr(TX + 128) == len(reply) and g.cpu.mem_read(TX, len(reply)) == reply,
            'wrong reply after link recovery')
    require(g.stalls == stalls, 'blocking wait in carrier or packet path')
    g.net(5)
    g.net(2)
    g.unbind()


def exercise(raw, iommu):
    for root, rev in zip((3, 4), REVISIONS, strict=True):
        link_readiness(Guest(raw, iommu, root, rev))
        print(f'PCI{root} {rev:#x}: carrier changes, unanswered request and directed ARP retry passed')
        g = Guest(raw, iommu, root, rev, 0 if root == 3 else 1 << 32)
        call(g.cpu, g.ptr(g.binding), g.binding, HANDLE, 0)
        g.clean()
        g.init()
        require(g.nic.phys >= (7173 if root == 3 else 2449), 'cold PHY path omitted')
        require(g.dma.pages == {DMA: (144, 0x4001)} and len(g.nic.mappings) == 1 and
                g.dma.flushes, 'unexpected cacheability or DMA lifetime')
        g.net(6, 16, 0, 0, 0, 0)
        require(g.nic.regs[0x44] & 15 == 14, 'all-multicast fallback')
        g.nic.regs[0x6c] = 0
        g.net(12, 0, len(PACKET), TX, expected=BUSY)
        g.nic.regs[0x6c] = 2
        g.cpu.mem_write(TX + 160, PEER)
        g.cpu.mem_write(TX + 224, b'\0\x08')
        g.cpu.mem_write(TX, bytes(42))
        g.net(12, 14, 42, TX, 0, TX + 160, TX + 224)
        g.nic.complete(PACKET[:14] + bytes(46))
        g.net(11, 0, TX + 264)
        require(g.ptr(TX + 264) == TX, 'missing completed token')
        for bits in (2, 0):
            g.net(11, TX + 256, 0)
            require(g.ptr(TX + 256) == bits, 'read-to-clear TX status')
        g.nic.deliver(RX, error=True)
        for bits in (1, 0):
            g.net(11, TX + 256, 0)
            require(g.ptr(TX + 256) == bits, 'read-to-clear RX status')
        g.net(13, 0, TX + 128, TX, expected=DEVICE_ERROR)
        send(g)
        g.nic.complete(PACKET, error=True)
        g.net(11, 0, TX + 264, expected=DEVICE_ERROR)
        recycle(g, TX)
        for _ in range(257 if root == 3 else 2):
            exchange(g)
        send(g)
        g.nic.delay = 5
        g.nic.drain = 3
        g.net(4, 1)
        require(g.nic.waited == 5 and not g.nic.drain, 'polling did not wait')
        recycle(g, TX)
        exchange(g)
        g.net(5)
        require(not g.dma.pages and not g.nic.mappings and g.cfg[4] == 2, 'leak at shutdown')
        g.net(3, 0, 0)
        g.net(6, 5, 16, 1, 0, 0)
        exchange(g)
        g.net(5)
        g.net(2)
        g.unbind()
        g.init()
        send(g)
        g.unbind()
        print(f'PCI{root} {rev:#x}: boot, packet I/O, reset with pending TX, reinit, rebind and detach passed')

    def warm():
        guest = Guest(raw, iommu)
        guest.nic.words[0xb8, 0xa438, 0x801e] = 0x33
        return guest

    g = Guest(raw, iommu, revision=0x60800000)
    g.bind(UNSUPPORTED)
    g.clean()
    g = warm()
    for case in ('bar', 'event', 'exit', 'before', 'install', 'child'):
        g.fault = case
        g.bind({'bar': UNSUPPORTED, 'install': DEVICE_ERROR, 'child': DEVICE_ERROR}.get(case, OUT_OF_RESOURCES))
        g.clean()
    g.bind()
    g.net(3, expected=NOT_STARTED)
    g.net(1)
    g.dma.fail_index = 0
    g.net(3, expected=OUT_OF_RESOURCES)
    require(g.dma.injected and not g.dma.pages and g.cfg[4] == 2, 'failed Map leaked pages')
    g.dma.fail_index = None
    for case in ('master', 'ring'):
        g.fault = case
        g.net(3, expected=DEVICE_ERROR)
        require(not g.dma.pages and not g.nic.mappings and g.cfg[4] == 2, 'init error hidden')
    g.net(3)
    g.fault = 'kick'
    g.net(12, 0, len(PACKET), TX, expected=DEVICE_ERROR)
    g.net(12, 0, len(PACKET), TX, expected=DEVICE_ERROR)
    g.net(4)
    g.net(6, 5, 16, 1)
    send(g)
    g.nic.stuck = True
    g.net(5, expected=TIMEOUT)
    require(g.cfg[4] == 2 and g.nic.tx and g.dma.pages and g.nic.mappings, 'freed before drain')
    g.unbind(TIMEOUT)
    g.nic.stuck = False
    g.net(5)
    g.net(3)
    g.fault = 'disable'
    g.net(5, expected=DEVICE_ERROR)
    require(g.cfg[4] == 6 and g.nic.mappings and g.dma.pages, 'failed BME clear went unnoticed')
    g.fault = 'remove'
    g.unbind(DEVICE_ERROR)
    require(CHILD in g.owners and g.snp, 'lost child on failed disconnect')
    g.unbind()
    for case in ('unmap', 'free'):
        g = warm()
        g.init()
        g.fault = case
        g.net(5, expected=DEVICE_ERROR)
        trace = list(g.trace)
        g.unbind(DEVICE_ERROR)
        require(g.trace == trace and g.dma.pages and bool(g.nic.mappings) == (case == 'unmap'),
                'ambiguous release retried')
    print('Binding, allocation, map, kick, enable, drain, disable, disconnect and release faults passed')

    for before in (False, True):
        g = warm()
        g.bind()
        if before:
            g.event(BEFORE)
        g.event(EXIT)
        require(not g.trace[1:] and not g.dma.pages and not g.nic.mappings, 'local boot allocated DMA')
        g = warm()
        g.init()
        send(g)
        if before:
            g.event(BEFORE)
            require(not g.dma.pages and not g.nic.mappings, 'late shutdown retained DMA')
            trace = list(g.trace)
            g.event(BEFORE)
            g.event(0x100)
            require(g.trace == trace, 'before-exit repeated cleanup')
        g.event(EXIT)
        require(g.cfg[4] == 2 and bool(g.dma.pages) == bool(g.nic.mappings) == (not before)
                and not g.nic.tx, 'unsafe exit handoff')
        g.net(3, expected=DEVICE_ERROR)
    print('Local boot and active handoff passed with and without early notification')

    # Stop emulation only after the linked BaseLib CpuPause loop executes
    # repeatedly. A guest instruction limit or an arbitrary hang must fail.
    pause = pack('<6I', *([0xd503201f] * 5), 0xd65f03c0)
    require(raw.count(pause) == 1, 'unexpected BaseLib CpuPause')
    for fault in ('drain', 'disable'):
        g = warm()
        g.init()
        send(g)
        g.nic.stuck = fault == 'drain'
        g.fault = fault
        g.event(BEFORE)
        require(g.dma.pages and g.nic.mappings, 'early failure reclaimed DMA')
        g.fault = fault
        calls = []

        def halted(cpu, pc, size, data):
            calls.append(cpu.reg_read(UC_ARM64_REG_LR))
            if len(calls) == 4:
                cpu.emu_stop()

        pc = IMAGE + raw.index(pause)
        g.cpu.hook_add(UC_HOOK_CODE, halted, begin=pc, end=pc)
        try:
            g.event(EXIT)
        except ValueError as exc:
            require('guest did not return' in str(exc) and len(calls) == 4 and len(set(calls)) == 1
                    and g.dma.pages and g.nic.mappings, 'unexpected final stop result')
        else:
            raise ValueError('handed a DMA-capable device to the OS')
    print('Failed final drain and failed bus-master disable prevented handoff with pages still reserved')


DMA_GUID = '7ed510aa-9cdc-49d2-a306-6e11e359f9b3'


def packaged(payload, *guids):
    from ci import check_orion_network_inventory as inv
    files = list(inv.files(inv.main_volume(inv.bl33_payload(payload))))
    for guid in guids:
        driver, = [data for file_id, kind, data in files if kind == 7 and file_id == guid]
        pe, = [data for kind, data in inv.sections(driver) if kind == 16]
        yield pe


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('driver', type=Path)
    parser.add_argument('iommu', type=Path, help='packaged DMA PE or complete 8 MiB SPI image')
    args = parser.parse_args()
    require(__version__ == '2.1.4', 'use Unicorn 2.1.4')
    image = args.driver.read_bytes()
    print('OrionSnp SHA256', sha256(image).hexdigest())
    payload = args.iommu.read_bytes()
    if len(payload) == 8388608:
        payload, = packaged(payload, DMA_GUID)
    exercise(image, payload)
