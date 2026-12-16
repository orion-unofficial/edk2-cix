#!/usr/bin/env python3
"""Run the pinned AArch64 UNDI binding and optional packaged SNP offline."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
import sys
from zlib import crc32

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc, __version__
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.orion_pcie import ROOTS

# The callbacks and global offsets below are specific to this binary.
UNDI = "e7177e661c3278ede142f8a4c0185596819806347ae69e868ec77b6acf171de8"
IMAGE = 0x180000000
SUPPORTED, START = 0x23B0, 0x24F0
BOOT, PCI, PATH, BINDING, HANDLE = 0x100000, 0x100200, 0x100400, 0x100500, 0x100600
STUB, DONE = 0x140000, 0x140400
UNSUPPORTED, DEVICE_ERROR, NOT_FOUND = [(1 << 63) | code for code in (3, 7, 14)]


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


SNP = 0x600000
SNP_HASH = "95f8711fbf860d7c26233e6f957aee128e30cd22845e55d5dfb6a5c0fe46e4de"
CHILD = 0x100900
DMA = 0x200000
MAC = bytes.fromhex("021122334455")
PEER = bytes.fromhex("02ffeeddccbb")

IOMMU_HASH = "1c70ed8996b1b449f1cb3eae1f375ceb03b2ed5176ae1b9bf4d2c28c9a4eb3ad"
IOMMU, DXE, CPU, TABLE = 0x700000, 0x300a00, 0x300b00, 0x300c00


class FirmwareDma:
    """Forward PCI DMA requests to the packaged NonCoherentIoMmuDxe in the same guest."""

    def __init__(self, cpu, image):
        require(sha256(image).hexdigest() == IOMMU_HASH, "unexpected DMA driver identity")
        self.protocol = None
        self.pending = None
        self.pages = {}
        self.pool = {}
        self.flushes = []
        cpu.mem_map(IOMMU, len(image))
        cpu.mem_write(IOMMU, image)
        for reloc in unpack_from("<5H", image, 0x3008):
            require(reloc >> 12 == 10, "expected DMA DIR64")
            offset = 0x2000 + (reloc & 4095)
            cpu.mem_write(IOMMU + offset, pack("<Q", IOMMU + unpack_from("<Q", image, offset)[0]))
        cpu.mem_write(0x300068, pack("<QQ", 1, TABLE))
        cpu.mem_write(TABLE, bytes.fromhex("ba34ad05026f1442952e4da0398e2bb9") + pack("<Q", DXE))
        cpu.mem_write(DXE + 0x38, pack("<QQ", STUB + 0x300, STUB + 0x308))
        cpu.mem_write(CPU, pack("<Q", STUB + 0x310))
        cpu.mem_write(CPU + 68, pack("<I", 64))

    def dispatch(self, cpu, ptr, op, args):
        # PCI and IOMMU use matching DMA arguments after This. Return via
        # our own stub to observe status and guest-owned mapping cookies.
        require(self.protocol and self.pending is None, "nested DMA")
        self.pending = cpu.reg_read(UC_ARM64_REG_LR), op, args
        cpu.reg_write(UC_ARM64_REG_LR, STUB + 0x318)
        cpu.reg_write(UC_ARM64_REG_X0, self.protocol)
        cpu.reg_write(UC_ARM64_REG_PC, ptr(self.protocol + 16 + op - 0x248))

    def returned(self, cpu, ptr, nic, status):
        lr, op, (b, c, d, e, f) = self.pending
        self.pending = None
        require(status == 0, f"DMA request {op:#x} failed {status:#x}")
        if op == 0x248:
            require(ptr(e) == c and ptr(f) in self.pool and ptr(f) not in nic.mappings, "DMA mapping")
            nic.mappings[ptr(f)] = (c, ptr(d))
        elif op == 0x250:
            require(b not in self.pool, "TX mapping leaked")
            del nic.mappings[b]
        elif op == 0x258:
            require(self.pages[ptr(e)] == (d, 0x4001), "expected uncached XP pages")
        elif op == 0x260:
            require(c not in self.pages, "pages not returned")
        cpu.reg_write(UC_ARM64_REG_PC, lr)


class Endpoint:
    """Single queue, identity DMA. No link training, timing, interrupts or real I/O."""

    def __init__(self, cpu, revision):
        self.cpu = cpu
        self.regs = bytearray(0x10000)
        # r8126 rtl8126_get_mac_version methods 2/3. Synthetic link and station address.
        pack_into("<I", self.regs, 0x40, revision)
        self.regs[0x6c] = 0x13
        self.words = {(0xb0, 0x6800 + i): v for i, v in enumerate(unpack_from("<3H", MAC))}
        self.polls = 0
        self.resets = 0
        self.tx = None
        self.mappings = {}
        self.cookie = 0

    def access(self, read, width, bar, offset, buf):
        require(width <= 2 and bar == 2, "unexpected BAR or width")
        end = offset + (1 << width)
        require(end <= len(self.regs), "out of bounds MMIO")
        if read:
            self.cpu.mem_write(buf, bytes(self.regs[offset:end]))
            return
        raw = self.cpu.mem_read(buf, 1 << width)
        self.regs[offset:end] = raw
        value = int.from_bytes(raw, "little")
        if offset == 0x37:
            if value & 0x10:
                self.resets += 1
                self.regs[offset] = 0
            if value & 0x80:
                self.regs[0x41] |= 8  # TX FIFO empty on stop
        elif offset in (0xb0, 0xb8, 0x80, 0x60) and width == 2:
            # MAC/PHY OCP and PHY command ports. Complete commands immediately.
            key = offset, (value >> 16) & 0x7fff
            if value & (1 << 31):
                self.words[key] = value & 0xffff
            result = self.words.get(key, 0) | (~value & (1 << 31))
            pack_into("<I", self.regs, offset, result)
        elif offset in (0x68, 0x74) and width == 2:
            key = offset, value & 0xfff
            if value & (1 << 31):
                self.words[key] = self.regs[offset-4:offset]
            else:
                self.regs[offset-4:offset] = self.words.get(key, bytes(4))
            self.regs[offset+3] ^= 0x80
        elif offset == 0x90:
            require(value == 1 and self.tx is None, "unexpected transmit poll")
            self.polls += 1
            self.tx = self.descriptor(0x20)

    def descriptor(self, register):
        # The test uses one complete frame per initialisation. A reset must
        # point back to descriptor zero and return ownership to the device.
        ring, = unpack_from("<Q", self.regs, register)
        require(self.regs[0x37] & 12 == 12 and DMA <= ring <= DMA + 0x63000 - 16, "inactive ring")
        require(any(start <= ring <= start + size - 16 for start, size in self.mappings.values()), "unmapped ring")
        flags, _, addr = unpack_from("<IIQ", self.cpu.mem_read(ring, 16))
        require(flags & (1 << 31), "descriptor not owned by endpoint")
        return ring, flags, addr

    def complete(self, expected):
        require(self.tx is not None, "missing TX poll")
        ring, flags, addr = self.tx
        self.tx = None
        require(flags & 0x3000ffff == 0x30000000 | len(expected), "TX segment flags or size")
        require(any(start <= addr <= start + size - len(expected)
                    for start, size in self.mappings.values()), "unmapped TX")
        require(self.cpu.mem_read(addr, len(expected)) == expected, "outbound bytes")
        self.cpu.mem_write(ring, pack("<I", flags & 0x7fffffff))

    def deliver(self, frame):
        ring, flags, addr = self.descriptor(0xe4)
        length = len(frame) + 4
        require(length <= flags & 0x3fff and DMA <= addr <= DMA + 0x63000 - length, "RX buffer")
        require(any(start <= addr <= start + size - length for start, size in self.mappings.values()), "unmapped RX")
        self.cpu.mem_write(addr, frame + pack("<I", crc32(frame)))
        self.cpu.mem_write(ring, pack("<I", (flags & 0x40000000) | 0x30000000 | length))
        return ring


def exercise_snp(raw, cpu, nic, fn, binding, protocol):
    """Execute the exact signed-image SNP using its own callbacks into UNDI."""
    require(sha256(raw).hexdigest() == SNP_HASH, "unexpected SNP identity")
    cpu.mem_map(SNP, len(raw))
    cpu.mem_write(SNP, raw)  # PE sections have identical raw and virtual offsets.
    for reloc in unpack_from("<11H", raw, 0x7008):
        require(reloc >> 12 == 10, "expected DIR64")
        offset = 0x6000 + (reloc & 4095)
        cpu.mem_write(SNP + offset, pack("<Q", SNP + unpack_from("<Q", raw, offset)[0]))
    ops = []

    def command(uc, _pc, _size, _data):
        cdb = uc.reg_read(UC_ARM64_REG_X0)
        ops.append(unpack_from("<H", uc.mem_read(cdb, 2))[0])

    cpu.hook_add(UC_HOOK_CODE, command, begin=fn, end=fn)

    def call(pc, *args, expected=0):
        for index in range(8):
            cpu.reg_write(UC_ARM64_REG_X0 + index, args[index] if index < len(args) else 0)
        cpu.reg_write(UC_ARM64_REG_SP, STUB)
        cpu.reg_write(UC_ARM64_REG_LR, DONE)
        cpu.emu_start(pc, DONE, count=4000000)
        status = cpu.reg_read(UC_ARM64_REG_X0)
        require(cpu.reg_read(UC_ARM64_REG_PC) == DONE and status == expected,
                f"SNP {pc:#x} status {status:#x}, commands {ops}")

    def ptr(addr):
        return unpack_from("<Q", cpu.mem_read(addr, 8))[0]

    call(SNP + 0x54ac, 0x300100, 0x300000)  # PE entry, then installed DriverBinding.Start
    call(ptr(binding[0] + 8), binding[0], CHILD, 0)
    snp, = protocol

    def net(index, *args, expected=0):
        call(ptr(snp + index * 8), snp, *args, expected=expected)

    net(1)  # Start
    net(3, 0, 0)  # Initialize
    tx, rx, status, length = 0x310000, 0x311000, 0x300800, 0x300808
    for iteration in range(2):
        if iteration:
            resets = nic.resets
            net(4, 1)  # Extended reset
            require(nic.resets > resets, "missing device reset")
        net(6, 5, 0, 1, 0, 0)  # Unicast and broadcast
        payload = bytes(range(64 + iteration))
        cpu.mem_write(tx, bytes(14) + payload)
        cpu.mem_write(0x310800, PEER)
        cpu.mem_write(0x310900, pack("<H", 0x88b5))
        net(12, 14, len(payload) + 14, tx, 0, 0x310800, 0x310900)  # Fill header, transmit
        nic.complete(PEER + MAC + b"\x88\xb5" + payload)
        cpu.mem_write(status, bytes(8))
        net(11, 0, status)  # GetStatus returns the completed TX pointer
        require(ptr(status) == tx, "transmit buffer was not reclaimed")
        cpu.mem_write(length, pack("<Q", 1536))
        net(13, 0, length, rx, 0, 0, 0, expected=(1 << 63) | 6)  # EFI_NOT_READY
        incoming = MAC + PEER + b"\x88\xb5" + payload[::-1]
        ring = nic.deliver(incoming)
        cpu.mem_write(length, pack("<Q", 1536))
        net(13, 0, length, rx, 0, 0, 0)
        require(ptr(length) == len(incoming) and cpu.mem_read(rx, len(incoming)) == incoming, "RX frame")
        require(cpu.mem_read(ring + 3, 1)[0] & 0x80, "RX descriptor not rearmed")
    net(5)  # Shutdown
    net(2)  # Stop
    call(ptr(binding[0] + 16), binding[0], CHILD, 0, 0)  # Unbind SNP
    require(nic.polls == 2 and ops[-2:] == [7, 2], ("shutdown", ops))
    # Record the retained common-buffer mappings independently from TX.
    # Never fabricate an Unmap for the vendor implementation.
    require(list(nic.mappings.values()) == [(DMA, 0x6283e)] * 2, ("unbalanced DMA", nic.mappings))
    require({1, 3, 5, 6, 9, 10, 14, 15, 16, 17} <= set(ops), ops)
    # Now stop the UNDI child and controller using the pinned DriverBinding.Stop.
    cpu.mem_write(0x300900, pack("<Q", CHILD))
    call(IMAGE + 0x2bb8, BINDING, HANDLE, 1, 0x300900)
    call(IMAGE + 0x2bb8, BINDING, HANDLE, 0, 0)


def invoke(raw, entry, *, root=3, device=0x8126, port=1, fail_enable=False, lose_master=False,
           snp=None, iommu=None, revision=0x64900000):
    require(__version__ == "2.1.4", "use Unicorn 2.1.4")
    require(sha256(raw).hexdigest() == UNDI, "unexpected UNDI identity")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(IMAGE, 0x25000)
    # Exact PE at its preferred address. No relocation or changes to executable bytes.
    pe = unpack_from("<I", raw, 0x3c)[0]
    for index in range(6):
        rva, size, offset = unpack_from("<III", raw, pe + 24 + 240 + 40 * index + 12)
        cpu.mem_write(IMAGE + rva, raw[offset:offset + size])
    cpu.mem_map(BOOT, 0x41000)

    def store(addr, value):
        cpu.mem_write(addr, pack("<Q", value))

    store(IMAGE + 0x219c0, BOOT)
    store(BINDING + 0x28, 0x100700)
    cpu.mem_write(PATH, b"\x7f\xff\x04\x00")
    for base, stub, size in ((BOOT, STUB, 0x180), (PCI, STUB + 0x200, 0x90)):
        for offset in range(0, size, 8):
            store(base + offset, stub + offset)
    cpu.reg_write(UC_ARM64_REG_SP, STUB)
    cpu.reg_write(UC_ARM64_REG_LR, DONE)
    cpu.reg_write(UC_ARM64_REG_X0, BINDING)
    cpu.reg_write(UC_ARM64_REG_X0 + 1, HANDLE)

    base, _, bus, _, _ = ROOTS[root]

    def ptr(addr):
        return unpack_from("<Q", cpu.mem_read(addr, 8))[0]

    cfg = bytearray(4096)
    pack_into("<HH", cfg, 0, 0x10ec, device)
    cfg[11] = 2
    pack_into("<6I", cfg, 16, port, 0, base + 4, 0, base + 0x10004, 0)
    heap = 0x101000
    trace = []
    bufs = DMA
    nic = Endpoint(cpu, revision)
    child, protocol, binding = {}, [], []
    dma = None
    if snp is not None:
        cpu.mem_map(0x40d0000, 4096)
        cpu.mem_write(0x40d0018, b"\x90")
        cpu.mem_map(0x300000, 0x20000)
        cpu.mem_write(0x300060, pack("<Q", BOOT))
        if iommu is not None:
            dma = FirmwareDma(cpu, iommu)

    def service(uc, addr, _size, _):
        nonlocal heap, bufs
        a, b, c, d, e, f = (uc.reg_read(UC_ARM64_REG_X0 + i) for i in range(6))
        op = addr - STUB
        status = 0
        if dma and op == 0x318:
            dma.returned(uc, ptr, nic, a)
            return
        if dma and op == 0x28:
            require(a == 1 and b == 4 and c in (1, 0x63) and bufs + c * 4096 <= ptr(d), "DMA pages")
            uc.mem_map(bufs, c * 4096)
            dma.pages[bufs] = (c, 8)
            store(d, bufs)
            bufs += c * 4096
        elif dma and op == 0x30:
            require(dma.pages.pop(a) == (b, 8), "original page attributes not restored")
            uc.mem_unmap(a, b * 4096)
        elif dma and op == 0x300:  # GCD descriptor, WB initially, UC and XP available
            pages, flags = (1, 8) if a == 0x310000 else dma.pages[a]
            uc.mem_write(b, pack("<4Q", a, pages * 4096, 0x4009, flags))
        elif dma and op == 0x308:
            pages, _ = dma.pages[a]
            require(b == pages * 4096 and c in (8, 0x4001), "DMA attributes")
            dma.pages[a] = (pages, c)
        elif op == 0x150:  # UninstallMultipleProtocolInterfaces
            if a == CHILD:
                require(b == IMAGE + 0x20040 and d == IMAGE + 0x20030, "wrong child protocols")
                require(child.pop(bytes(uc.mem_read(b, 16))) == c and
                        child.pop(bytes(uc.mem_read(d, 16))) == e, "wrong child interfaces")
            else:
                require(a == HANDLE and b == IMAGE + 0x20100 and not child, "wrong controller")
        elif dma and op == 0x320:  # PcdDmaDeviceLimit, non-Android default
            require(a == IOMMU + 0x2030 and b == 0x5a, ("unexpected PCD", a, b))
            status = 0x17fffffff
        elif dma and op == 0x310:
            require(a == CPU and d in (0, 2), "flush request")
            dma.flushes.append((b, c, d))
        elif op == 0x98:  # HandleProtocol for LoadedImage
            store(c, 0x300200)
        elif op == 0x170:  # CreateEventEx
            store(f, 0x300600)
        elif op == 0x50:  # CreateEvent
            store(e, 0x300700)
        elif op in (0x70, 0x20, 0xf8):  # CloseEvent, RestoreTPL, Stall
            pass
        elif op == 0x18:  # RaiseTPL
            status = 4
        elif op == 0x80:  # InstallProtocolInterface
            require(b == SNP + 0x6020 and ptr(a) == CHILD, "unexpected SNP installation")
            protocol.append(d)
            child[bytes(uc.mem_read(b, 16))] = d
        elif op == 0x90:  # UninstallProtocolInterface
            require(a == CHILD and child.pop(bytes(uc.mem_read(b, 16))) == c, "unexpected uninstall")
        elif op == 0xb8:  # LocateDevicePath
            require(uc.mem_read(a, 16) == uc.mem_read(IMAGE + 0x20050, 16), "expected PCI I/O")
            store(c, HANDLE)
        elif op == 0x148:  # InstallMultipleProtocolInterfaces
            if dma and IOMMU <= c < IOMMU + 0x4000:
                require(dma.protocol is None and ptr(c) == 0x10000 and b == IOMMU + 0x2070, "DMA protocol")
                dma.protocol = c
            elif d == IMAGE + 0x20030:
                child[bytes(cpu.mem_read(d, 16))] = e  # NII 3.1
                child[bytes(cpu.mem_read(f, 16))] = uc.reg_read(UC_ARM64_REG_X0 + 6)  # Device path
                store(a, CHILD)
            elif b == SNP + 0x6100:
                binding.append(c)
            else:
                require(b == IMAGE + 0x20100, "unexpected protocol group")
        elif op == 0x140:  # LocateProtocol, optional
            if dma and uc.mem_read(a, 16) == bytes.fromhex("b1ccba26426fd411bce70080c73c8881"):
                store(c, CPU)
            elif dma and a == IOMMU + 0x2010:
                store(c, TABLE + 0x100)
                store(TABLE + 0x120, STUB + 0x320)
            else:
                status = NOT_FOUND
        elif op == 0x118:  # OpenProtocol
            require(a in (HANDLE, CHILD) and f in (2, 4, 8, 16), "unexpected open")
            interface = ({IMAGE + 0x20040: PATH, IMAGE + 0x20050: PCI}.get(b)
                         if a == HANDLE else child[bytes(uc.mem_read(b, 16))])
            if interface is None:
                require(uc.mem_read(b, 16) == uc.mem_read(IMAGE + 0x20050, 16), "expected PCI protocol")
                interface = PCI
            if c:
                store(c, interface)
        elif op == 0x120:  # CloseProtocol
            require(a in (HANDLE, CHILD), "unexpected close")
        elif op == 0x40:  # AllocatePool
            if dma and IOMMU <= uc.reg_read(UC_ARM64_REG_LR) < IOMMU + 0x4000:
                dma.pool[heap] = b
            store(c, heap)
            heap += (b + 15) & ~15
            require(heap < 0x120000, "pool exceeded")
        elif op == 0x48:  # FreePool
            require(0x101000 <= a < heap, "unexpected free")
            if dma:
                dma.pool.pop(a, None)
        elif a != PCI:
            raise ValueError(f"unmodelled boot service {op:#x}")
        elif op == 0x278:  # Attributes
            if b in (0, 4):  # Get and Supported
                store(d, 0 if b == 0 else 0x600)
            elif b == 2:
                trace.append(("enable", c))
                require(c == 0x600, trace)
                if fail_enable:
                    status = DEVICE_ERROR
                else:
                    cfg[4] = 6
            elif b == 3 and c == 0x700:
                # CIX masks EFI_PCI_DEVICE_ENABLE to the supported attributes.
                trace.append(("disable", c))
                cfg[4] = 0
            elif b == 1 and c == 0:
                trace.append(("restore", c))
                cfg[4] = 0
            else:
                raise ValueError(f"unexpected attributes {b} {c:#x}")
        elif op in (0x230, 0x238):  # Pci.Read/Write
            require(b <= 2, "invalid config width")
            end = c + (d << b)
            require(0 <= c < end <= len(cfg), "invalid config access")
            if op == 0x230:
                if c == 4 and lose_master:
                    cfg[4] &= ~4  # Fault after successful enable
                uc.mem_write(e, bytes(cfg[c:end]))
                if c == 4:
                    trace.append(("readback", cfg[4]))
            elif c == 4 and end == 6:
                value = unpack_from("<H", uc.mem_read(e, 2))[0]
                require(value & 1, "expected port enable")
                trace.append(("denied", value))
                status = UNSUPPORTED
            elif (c == 13 or c == 0x70f) and end == c + 1:
                cfg[c:end] = uc.mem_read(e, 1)
            else:
                raise ValueError(f"unexpected configuration write {c:#x}")
        elif op == 0x260 and c == DMA:
            require(not child and not (nic.regs[0x37] & 12) and not nic.tx, "active DMA on release")
            trace.append(("free", cfg[4]))
            if dma:
                dma.dispatch(uc, ptr, op, (b, c, d, e, f))
                return
            uc.mem_unmap(c, b * 4096)
        elif dma and op in (0x248, 0x250, 0x258, 0x260):
            dma.dispatch(uc, ptr, op, (b, c, d, e, f))
            return
        elif op == 0x258:  # AllocateBuffer
            require(d in (1, 0x63), ("unexpected DMA size", d))
            uc.mem_map(bufs, d * 4096)
            store(e, bufs)
            bufs += d * 4096
        elif op == 0x280:  # GetBarAttributes, no port BAR
            if b in (2, 4):
                store(d, heap)
                start = unpack_from("<I", cfg, 16 + b * 4)[0] & ~15
                size = 0x10000 if b == 2 else 0x4000
                desc = pack("<BHBBBQQQQQBB", 0x8a, 43, 0, 0, 0, 64, start, start + size - 1, 0, size, 0x79, 0)
                uc.mem_write(heap, desc)
                heap += len(desc)
            else:
                status = UNSUPPORTED
        elif op == 0x248:  # Map
            length = ptr(d)
            require((b == 2 and c == DMA and 0 < length <= 0x63000) or
                    (b == 0 and c == 0x310000 and 0 < length <= 1514), "unexpected DMA map")
            nic.cookie += 1
            nic.mappings[nic.cookie] = (c, length)
            store(e, c)
            store(f, nic.cookie)
        elif op == 0x250:  # Unmap
            del nic.mappings[b]
        elif op == 0x260:  # FreeBuffer
            uc.mem_unmap(c, b * 4096)
        elif op == 0x270:  # GetLocation
            for addr_out, number in zip((b, c, d, e), (0, bus + 1, 0, 0), strict=True):
                store(addr_out, number)
        elif op in (0x210, 0x218, 0x220, 0x228):
            require(op in (0x210, 0x218) and e == 1 and cfg[4] == 6, "port or invalid MMIO request")
            if snp is not None:
                nic.access(op == 0x210, b, c, d, f)
            else:
                request = "Mem.Read" if op == 0x210 else "Mem.Write"
                trace.append(("device", request, b, c, d, e, cfg[4]))
                uc.emu_stop()
                return
        else:
            raise ValueError(f"unmodelled PCI service {op - 0x200:#x}")
        uc.reg_write(UC_ARM64_REG_X0, status)
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_LR))

    cpu.hook_add(UC_HOOK_CODE, service, begin=STUB, end=DONE - 1)
    if dma:
        cpu.reg_write(UC_ARM64_REG_X0, 0x300180)
        cpu.reg_write(UC_ARM64_REG_X0 + 1, 0x300000)
        cpu.emu_start(IOMMU + 0x1b34, DONE, count=4000000)
        require(cpu.reg_read(UC_ARM64_REG_PC) == DONE and
                cpu.reg_read(UC_ARM64_REG_X0) == 0 and dma.protocol, "DMA entry")
        cpu.reg_write(UC_ARM64_REG_LR, DONE)
        cpu.reg_write(UC_ARM64_REG_SP, STUB)
        cpu.reg_write(UC_ARM64_REG_X0, BINDING)
        cpu.reg_write(UC_ARM64_REG_X0 + 1, HANDLE)
    cpu.emu_start(IMAGE + entry, DONE, count=4000000)
    pc = cpu.reg_read(UC_ARM64_REG_PC)
    require(pc == DONE or trace and trace[-1][0] == "device", f"execution stopped at {pc:#x}")
    result = cpu.reg_read(UC_ARM64_REG_X0) if pc == DONE else None
    if snp is not None:
        require(result == 0 and len(child) == 2 and cfg[4] == 6, "missing UNDI child")
        header = cpu.mem_read(ptr(IMAGE + 0x21a08), 32)
        require(header[:4] == b"!PXE" and sum(header) % 256 == 0, "invalid UNDI header")
        exercise_snp(snp, cpu, nic, unpack_from("<Q", header, 16)[0], binding, protocol)
        require(not child and cfg[4] == 0 and trace == [
            ("enable", 0x600), ("denied", 7), ("readback", 6),
            ("free", 6), ("disable", 0x700), ("restore", 0)], trace)
        if dma:
            # The DMA library returns all pages but retains two map records.
            require(not dma.pages and not dma.pending and len(nic.mappings) == 2 and
                    dma.pool == {cookie: 32 for cookie in nic.mappings}, ("DMA pool", dma.pool))
            require(dma.flushes == [(DMA, 0x63000, 2)] +
                    [(DMA + i * 4096, 4096, 2) for i in range(0x63, 0x66)] +
                    [(0x310000, n, 0) for n in (78, 79)], ("cache maintenance", dma.flushes))
    return result, trace


def check(data):
    def verify(entry, status, trace, **options):
        actual = invoke(data, entry, **options)
        require(actual == (status, trace), (options, actual))

    verify(SUPPORTED, 0, [])
    verify(SUPPORTED, UNSUPPORTED, [], device=0xffff)
    enabled = [("enable", 0x600)]
    rejected = enabled + [("denied", 7)]
    # EFI_PCI_IO_PROTOCOL.Mem.Read(Uint32, BAR2, 0x40, 1) with COMMAND 6.
    request = ("device", "Mem.Read", 2, 2, 0x40, 1, 6)
    for root in (3, 4):
        for port in (1, 0x3001):  # Unassigned or a stale port BAR, both with decode off
            verify(START, None, rejected + [("readback", 6), request], root=root, port=port)
    verify(START, DEVICE_ERROR, enabled + [("restore", 0)], fail_enable=True)
    # Losing bus master reaches the cleanup path at RVA 2ae8 with a stale
    # success status in x19. Only the request trace establishes progress.
    verify(START, 0, rejected + [("readback", 2), ("restore", 0)], lose_master=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("undi", type=Path, nargs="?")
    parser.add_argument("--snp", type=Path, help="also exercise the packaged SnpDxe and DMA rings")
    parser.add_argument("--firmware", type=Path, help="run the pinned UNDI, SNP and DMA drivers from a full SPI image")
    args = parser.parse_args()
    iommu = None
    if args.firmware:
        if args.undi or args.snp:
            parser.error("supply the full image or individual drivers")
        from ci import check_orion_network_inventory as inventory
        volume = inventory.main_volume(inventory.bl33_payload(args.firmware.read_bytes()))
        files = list(inventory.files(volume))

        def driver(identity):
            payload, = [blob for guid, kind, blob in files if guid == identity and kind == 7]
            pe, = [section for kind, section in inventory.sections(payload) if kind == 16]
            return pe

        data, image = driver(inventory.KNOWN["RtkUndiDxe"]), driver(inventory.KNOWN["SnpDxe"])
        iommu = driver("7ed510aa-9cdc-49d2-a306-6e11e359f9b3")
    elif args.undi:
        data = args.undi.read_bytes()
        image = args.snp.read_bytes() if args.snp else None
    else:
        parser.error("supply the UNDI driver or --firmware")

    check(data)
    print(f"{UNDI} RTL8126 PCI3/4 first request Mem.Read BAR2+0x40, decode 6. Negative controls passed.")

    if image is not None:
        for root in (3, 4):
            for port in (1, 0x3001):
                for revision in (0x64900000, 0x64a00000):
                    invoke(data, START, root=root, port=port, snp=image, revision=revision, iommu=iommu)
        print(f"{SNP_HASH} 8 offline SNP/UNDI TX/RX and reset cases passed.")
        if iommu is not None:
            print(f"{IOMMU_HASH} NonCoherentIoMmuDxe returned all pages, retained two 32-byte map records.")
        print("UNDI releases the common buffer before disabling bus mastering. Two maps remain.")
