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

# Each PE is admitted independently. The 2.081 comparison never changes
# which driver must be present in a signed compatibility image.
UNDI = "e7177e661c3278ede142f8a4c0185596819806347ae69e868ec77b6acf171de8"
UNDI_2081 = "5792be910d2522a2c002a2f032b13f34cebd5fae2f67ce7cda3aba12a3ff5398"
IMAGE = 0x180000000
SUPPORTED, START, STOP = 0, 8, 16  # EFI_DRIVER_BINDING_PROTOCOL
BOOT, PCI, PATH, HANDLE = 0x100000, 0x100200, 0x100400, 0x100600
STUB, DONE = 0x140000, 0x140400
UNSUPPORTED, DEVICE_ERROR, OUT_OF_RESOURCES, NOT_FOUND = [(1 << 63) | code for code in (3, 7, 9, 14)]


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


SNP = 0x600000
SNP_HASH = "95f8711fbf860d7c26233e6f957aee128e30cd22845e55d5dfb6a5c0fe46e4de"
CHILD = 0x100900
DMA = 0x200000
TX = 0x310000
COMMON_LENGTH = 0x6283e
UNDI_HANDLE, SNP_HANDLE = 0x100700, 0x300100
MAC = bytes.fromhex("021122334455")
PEER = bytes.fromhex("02ffeeddccbb")

IOMMU_HASH = "1c70ed8996b1b449f1cb3eae1f375ceb03b2ed5176ae1b9bf4d2c28c9a4eb3ad"
IOMMU, DXE, CPU, TABLE = 0x700000, 0x300a00, 0x300b00, 0x300c00
MAP_FAILURES = ("common-map", "tx-map")
PENDING = ("pending-exit", "pending-release")
LIFECYCLE = ("reinit", "rebind", "delay", "retry", "install", "disconnect", "exit", *PENDING, *MAP_FAILURES)


def call(cpu, pc, *args, expected=0, stop_on_free=False):
    """Call a guest function. Event callbacks return VOID, but must still return."""
    for index in range(8):
        cpu.reg_write(UC_ARM64_REG_X0 + index, args[index] if index < len(args) else 0)
    cpu.reg_write(UC_ARM64_REG_SP, STUB)
    cpu.reg_write(UC_ARM64_REG_LR, DONE)
    cpu.emu_start(pc, DONE, count=4000000)
    if stop_on_free:
        require(cpu.reg_read(UC_ARM64_REG_PC) == STUB + 0x260, "missing intercepted FreeBuffer")
        return
    status = cpu.reg_read(UC_ARM64_REG_X0)
    require(cpu.reg_read(UC_ARM64_REG_PC) == DONE, f"guest did not return from {pc:#x}")
    require(expected is None or status == expected, f"guest {pc:#x} status {status:#x}, expected {expected}")


class Events:
    """Synthetic handles for real guest CreateEvent[Ex] and CloseEvent requests."""

    def __init__(self, exit_callback):
        self.targets = {"exit": exit_callback, "before": SNP + 0x1630, "wait": SNP + 0x2b24}
        self.active = {}
        self.freed = set()
        self.next_handle = 0x320000

    def register(self, kind, callback, context):
        require(callback == self.targets[kind] and kind not in self.active, ("unexpected event", kind, callback))
        require((context == 0) == (kind == "exit") and context not in self.freed, "invalid event context")
        handle = self.next_handle
        self.next_handle += 8
        self.active[kind] = (handle, callback, context)
        return handle

    def close(self, handle):
        kind, = [name for name, (key, _, _) in self.active.items() if key == handle]
        del self.active[kind]

    def check(self, *kinds, stale=None):
        require(set(self.active) == {"exit", *kinds}, ("events", self.active))
        for kind, (_, _, context) in self.active.items():
            require((context in self.freed) == (kind == stale), ("event lifetime", kind, context))

    def signal(self, cpu, kind):
        handle, callback, context = self.active[kind]
        require(context not in self.freed, "stale notification")
        call(cpu, callback, handle, context, expected=None)


class FirmwareDma:
    """Forward PCI DMA requests to the packaged NonCoherentIoMmuDxe in the same guest."""

    def __init__(self, cpu, image, scenario):
        require(sha256(image).hexdigest() == IOMMU_HASH, "unexpected DMA driver identity")
        self.protocol = None
        self.pending = None
        self.pages = {}
        self.pool = {}
        self.flushes = []
        self.maps = []
        self.fail_index = {"common-map": 1, "tx-map": 2}.get(scenario)
        self.injected = False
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
        if op == 0x248 and len(self.maps) == self.fail_index:
            require(self.injected and status == OUT_OF_RESOURCES, "missing DMA allocation failure")
            nic.rejected = (b, c, ptr(d))
        else:
            require(status == 0, f"DMA request {op:#x} failed {status:#x}")
        if op == 0x248:
            self.maps.append((b, c, ptr(d), status))
            if not status:
                require(ptr(e) == c and self.pool[ptr(f)] == 32 and ptr(f) not in nic.mappings, "DMA mapping")
                nic.mappings[ptr(f)] = (c, ptr(d))
        elif op == 0x250:
            require(b not in self.pool and nic.mappings[b][0] == TX, "unexpected Unmap")
            del nic.mappings[b]
        elif op == 0x258:
            require(self.pages[ptr(e)] == (d, 0x4001), "expected uncached XP pages")
        elif op == 0x260:
            require(c not in self.pages, "pages not returned")
        cpu.reg_write(UC_ARM64_REG_PC, lr)

    def reject_allocation(self, size):
        # Refuse the selected MAP_INFO_INSTANCE in AllocatePool. Let the
        # packaged DMA driver itself construct and return the Map error.
        if not self.pending or self.pending[1] != 0x248 or len(self.maps) != self.fail_index:
            return False
        require(size == 32 and not self.injected, "wrong allocation for Map failure")
        self.injected = True
        return True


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
        self.common = DMA
        self.rejected = None
        self.delay = 0
        self.waited = 0

    def access(self, read, width, bar, offset, buf):
        require(width <= 2 and bar == 2, "unexpected BAR or width")
        end = offset + (1 << width)
        require(end <= len(self.regs), "out of bounds MMIO")
        if read:
            if offset == 0x37 and self.regs[offset] & 0x10 and self.delay:
                self.delay -= 1
                self.waited += 1
                if not self.delay:
                    self.regs[offset] = 0
            self.cpu.mem_write(buf, bytes(self.regs[offset:end]))
            return
        raw = self.cpu.mem_read(buf, 1 << width)
        self.regs[offset:end] = raw
        value = int.from_bytes(raw, "little")
        if offset == 0x37:
            if value & 0x10:
                self.resets += 1
                if not self.delay:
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
            if self.rejected is None:
                self.tx = self.descriptor(0x20)
            else:
                # Observe the doorbell and guest-written memory only. Never
                # follow a rejected address or return descriptor ownership.
                tx, = unpack_from("<Q", self.regs, 0x20)
                rx, = unpack_from("<Q", self.regs, 0xe4)
                require(self.regs[0x37] & 12 == 12, "queues disabled after Map failure")
                if self.rejected == (2, self.common, COMMON_LENGTH):
                    require((tx, rx) == (0x1000, 0), "unexpected failed common-buffer rings")
                else:
                    require(self.rejected == (0, TX, 78) and (tx, rx) == (self.common + 4096, self.common),
                            "unexpected failed TX mapping")
                    require(self.cpu.mem_read(tx, 16) == pack("<IIQ", 0xb000004e, 0, 0),
                            "expected device-owned TX descriptor with null payload address")

    def descriptor(self, register):
        # The test uses one complete frame per initialisation. A reset must
        # point back to descriptor zero and return ownership to the device.
        ring, = unpack_from("<Q", self.regs, register)
        require(self.regs[0x37] & 12 == 12 and self.common <= ring <= self.common + 0x63000 - 16, "inactive ring")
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
        require(length <= flags & 0x3fff and self.common <= addr <= self.common + 0x63000 - length, "RX buffer")
        require(any(start <= addr <= start + size - length for start, size in self.mappings.values()), "unmapped RX")
        self.cpu.mem_write(addr, frame + pack("<I", crc32(frame)))
        self.cpu.mem_write(ring, pack("<I", (flags & 0x40000000) | 0x30000000 | length))
        return ring


def exercise_snp(raw, cpu, nic, fn, binding, protocol, events, undi, scenario):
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

    def ptr(addr):
        return unpack_from("<Q", cpu.mem_read(addr, 8))[0]

    def net(index, *args, expected=0):
        call(cpu, ptr(snp + index * 8), snp, *args, expected=expected)

    def attach():
        call(cpu, ptr(binding[0] + START), binding[0], CHILD, 0,
             expected=DEVICE_ERROR if scenario == "install" else 0)

    def detach():
        call(cpu, ptr(binding[0] + STOP), binding[0], CHILD, 0, 0)
        cpu.mem_write(0x300900, pack("<Q", CHILD))
        pending = scenario == "pending-release"
        call(cpu, ptr(undi + STOP), undi, HANDLE, 1, 0x300900, stop_on_free=pending)
        if not pending:
            call(cpu, ptr(undi + STOP), undi, HANDLE, 0, 0)

    call(cpu, SNP + 0x54ac, SNP_HANDLE, 0x300000)
    attach()
    # The binding itself runs an Initialize / Shutdown pair to probe the MAC.
    probe = [1, 3, 5, 10, 7, 2]
    require(ops == probe, ("binding commands", ops))
    if scenario == "install":
        events.check("before", stale="before")
        return  # Never dispatch a callback into a released SNP instance.

    snp, = protocol
    net(1)  # Start
    net(3, 0, 0)  # Initialize
    if scenario == "reinit":
        net(5)  # Shutdown without Stop
        events.check("before")
        net(3, 0, 0)
    events.check("before", "wait")
    require(events.active["before"][2] == events.active["wait"][2] == snp - 32, "SNP context")
    tx, rx, status, length = TX, 0x311000, 0x300800, 0x300808
    for iteration in range(2):
        if iteration:
            resets = nic.resets
            if scenario == "delay":
                nic.delay = 4  # Hold the reset bit for four guest reads.
            net(4, 1)  # Extended reset
            require(nic.resets > resets and not nic.delay, "missing device reset")
            require(nic.waited == (4 if scenario == "delay" else 0), "reset polling")
        net(6, 5, 0, 1, 0, 0)  # Unicast and broadcast
        payload = bytes(range(64 + iteration))
        cpu.mem_write(tx, bytes(14) + payload)
        cpu.mem_write(0x310800, PEER)
        cpu.mem_write(0x310900, pack("<H", 0x88b5))
        net(12, 14, len(payload) + 14, tx, 0, 0x310800, 0x310900)  # Fill header, transmit
        if scenario in MAP_FAILURES:
            require(nic.polls == 1 and nic.rejected and nic.tx is None, "expected rejected DMA poll")
            events.check("before", "wait")
            return
        if scenario in PENDING:
            require(nic.polls == 1 and nic.tx == (DMA + 4096, 0xb000004e, TX), "missing pending TX")
            break  # No completion supplied by the synthetic endpoint.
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
    if scenario not in PENDING:
        require(nic.polls == 2 and {1, 3, 5, 6, 9, 10, 14, 15, 16, 17} <= set(ops), ops)
    if scenario in ("exit", "pending-exit"):
        # Signal the actual registered callbacks in DXE order. The host
        # supplies event delivery, not a complete CoreExitBootServices.
        count = len(ops)
        events.signal(cpu, "before")
        events.check("wait")
        require(ops[count:] == [7, 2] and not nic.regs[0x37] & 12, ("SNP exit", ops))
        events.signal(cpu, "exit")
        events.check("wait")
        require(ops[count:] == [7, 2] and not nic.regs[0x37] & 12, ("UNDI exit", ops))
        if scenario == "pending-exit":
            require(cpu.mem_read(DMA + 4096, 16) == pack("<IIQ", 0xb000004e, 0, TX), "TX ownership changed")
        return

    if scenario != "disconnect":
        net(5)  # Shutdown
        net(2)  # Stop
        events.check("before")
    detach()
    require(ops[-2:] == [7, 2], ("shutdown", ops))
    if scenario == "disconnect":
        events.check("wait", stale="wait")
        return
    events.check()
    if scenario == "rebind":
        # Reuse the guest and both loaded images. Only the controller and
        # child protocols are disconnected and rebound.
        count = len(ops)
        call(cpu, ptr(undi + START), undi, HANDLE, 0)
        attach()
        snp, = protocol
        net(1)
        net(3, 0, 0)
        events.check("before", "wait")
        net(4, 1)
        net(5)
        net(2)
        detach()
        events.check()
        require(ops[count:] == probe + [1, 5, 10, 6, 7, 2, 7, 2], ("rebind", ops))


def check_dma(dma, nic, scenario):
    """Verify the observed defects as well as the successful DMA operations."""
    first = [(DMA, 0x63)] + [(DMA + i * 4096, 1) for i in range(0x63, 0x66)]
    expected_pages = []
    if scenario in ("install", "pending-release"):
        expected_pages = first[:1]
    elif scenario in ("exit", "pending-exit", *MAP_FAILURES):
        expected_pages = first
    require(not dma.pending and dma.pages == {a: (n, 0x4001) for a, n in expected_pages},
            ("DMA pages", dma.pages))
    # Common mappings are retained even when all their pages were freed.
    common = (2, DMA, COMMON_LENGTH, 0)
    maps = [common]
    if scenario != "install":
        maps.append((2, DMA, COMMON_LENGTH, OUT_OF_RESOURCES if scenario == "common-map" else 0))
    if scenario == "reinit":
        maps.append(common)
    flushes = [(a, n * 4096, 2) for a, n in first]
    if scenario != "install":
        maps.append((0, TX, 78, OUT_OF_RESOURCES if scenario == "tx-map" else 0))
        if scenario != "tx-map":
            flushes.append((TX, 78, 0))
        if scenario not in (*MAP_FAILURES, *PENDING):
            maps.append((0, TX, 79, 0))
            flushes.append((TX, 79, 0))
    if scenario == "rebind":
        second = 0x66000  # 99 common pages and three SNP pages allocated in the first cycle
        maps += [(2, DMA + second, COMMON_LENGTH, 0)] * 2
        flushes += [(a + second, n * 4096, 2) for a, n in first]
    require(dma.maps == maps, ("DMA requests", dma.maps))
    require(dma.flushes == flushes, ("cache maintenance", dma.flushes))
    retained = [(addr, length) for op, addr, length, status in maps
                if not status and (op == 2 or scenario in (*PENDING, "common-map"))]
    require(list(nic.mappings.values()) == retained, ("outstanding DMA", nic.mappings))
    cookies = {addr: size for addr, size in dma.pool.items() if size == 32}
    require(cookies == {cookie: 32 for cookie in nic.mappings} and
            [size for size in dma.pool.values() if size != 32] == [40] * len(expected_pages),
            ("DMA pool", dma.pool))


def invoke(raw, entry, *, root=3, device=0x8126, port=1, fail_enable=False, lose_master=False,
           snp=None, iommu=None, revision=0x64900000, scenario="normal", compare=False):
    require(__version__ == "2.1.4", "use Unicorn 2.1.4")
    require(sha256(raw).hexdigest() == (UNDI_2081 if compare else UNDI), "unexpected UNDI identity")
    require(scenario == "normal" or (scenario in LIFECYCLE and snp and iommu), "invalid lifecycle case")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    # The two PEs share a preferred address and the first seven GUIDs.
    data = IMAGE + (0x23000 if compare else 0x20000)
    hii = data + (0x90 if compare else 0x80)
    undi = data + (0x130 if compare else 0x120)
    events = Events(IMAGE + (0x22048 if compare else 0x1ead0))
    # Exact PE at its preferred address. No relocation or changes to executable bytes.
    pe = unpack_from("<I", raw, 0x3c)[0]
    cpu.mem_map(IMAGE, unpack_from("<I", raw, pe + 80)[0])
    for index in range(6):
        rva, size, offset = unpack_from("<III", raw, pe + 24 + 240 + 40 * index + 12)
        cpu.mem_write(IMAGE + rva, raw[offset:offset + size])
    cpu.mem_map(BOOT, 0x41000)

    def store(addr, value):
        cpu.mem_write(addr, pack("<Q", value))

    cpu.mem_write(PATH, b"\x7f\xff\x04\x00")
    for base, stub, size in ((BOOT, STUB, 0x180), (PCI, STUB + 0x200, 0x90)):
        for offset in range(0, size, 8):
            store(base + offset, stub + offset)
    base, _, bus, _, _ = ROOTS[root]

    def ptr(addr):
        return unpack_from("<Q", cpu.mem_read(addr, 8))[0]

    def guid(offset):
        return bytes(cpu.mem_read(data + offset, 16))

    def child_protocols():
        # The fourth interface and terminator of this variadic EFI call
        # are on the AArch64 stack, after GUID/interface pairs in X1-X7.
        args = [cpu.reg_read(UC_ARM64_REG_X0 + i) for i in range(1, 8)]
        args.extend(unpack_from("<QQ", cpu.mem_read(cpu.reg_read(UC_ARM64_REG_SP), 16)))
        require(not args[-1] and set(args[:8:2]) == {data + i for i in (0x30, 0x40, 0xf0, 0x100)},
                "unexpected child protocols")
        result = {guid(key - data): value for key, value in zip(args[:8:2], args[1:8:2], strict=True)}
        require(result[guid(0x100)] == controller and all(result.values()), "wrong child interfaces")
        return result

    cfg = bytearray(4096)
    pack_into("<HH", cfg, 0, 0x10ec, device)
    cfg[11] = 2
    pack_into("<6I", cfg, 16, port, 0, base + 4, 0, base + 0x10004, 0)
    heap = 0x101000
    trace = []
    bufs = DMA
    nic = Endpoint(cpu, revision)
    child, protocol, binding = {}, [], []
    owners = {}
    child_open = (HANDLE, guid(0x50), UNDI_HANDLE, CHILD)
    controller = None
    cpu.mem_map(0x300000, 0x20000)
    cpu.mem_write(0x300058, pack("<QQ", 0x300400, BOOT))
    if snp is not None:
        cpu.mem_map(0x40d0000, 4096)
        cpu.mem_write(0x40d0018, b"\x90")
    dma = FirmwareDma(cpu, iommu, scenario) if iommu else None

    def service(uc, addr, _size, _):
        nonlocal heap, bufs, controller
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
            if c == 0x63:
                nic.common = bufs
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
                # 2.081 closes the BY_CHILD_CONTROLLER open before uninstall.
                # The packaged driver closes it after releasing the pages.
                require((child_open in owners) == (not compare), "unexpected child open lifetime")
                require(child == child_protocols(), "child uninstall mismatch")
                child.clear()
            else:
                require(a == HANDLE and b == data + 0x100 and c == controller and not child, "wrong controller")
                controller = None
        elif dma and op == 0x320:  # PcdDmaDeviceLimit, non-Android default
            require(a == IOMMU + 0x2030 and b == 0x5a, ("unexpected PCD", a, b))
            status = 0x17fffffff
        elif dma and op == 0x310:
            require(a == CPU and d in (0, 2), "flush request")
            dma.flushes.append((b, c, d))
        elif op == 0x98:  # HandleProtocol for LoadedImage
            store(c, 0x300200)
        elif op == 0x170:  # CreateEventEx
            require((a, b) == (0x200, 8) and uc.mem_read(e, 16) ==
                    bytes.fromhex("74e2e08b7039444b80c51ab9502f3bfc"), "BeforeExitBootServices")
            store(f, events.register("before", c, d))
        elif op == 0x50:  # CreateEvent
            require((a, b) in ((0x100, 16), (0x201, 16)), "event type")
            store(e, events.register("wait" if a == 0x100 else "exit", c, d))
        elif op == 0x70:
            events.close(a)
        elif op in (0x20, 0xf8):  # RestoreTPL, Stall
            pass
        elif op == 0x18:  # RaiseTPL
            status = 4
        elif op == 0x80:  # InstallProtocolInterface
            require(b == SNP + 0x6020 and ptr(a) == CHILD, "unexpected SNP installation")
            require(events.active["before"][2] == d - 32, "wrong SNP installation context")
            if scenario == "install":
                status = DEVICE_ERROR
            else:
                protocol.append(d)
                child[bytes(uc.mem_read(b, 16))] = d
        elif op == 0x90:  # UninstallProtocolInterface
            require(a == CHILD and child.pop(bytes(uc.mem_read(b, 16))) == c, "unexpected uninstall")
            require(protocol.pop() == c, "SNP protocol mismatch")
        elif op == 0xb8:  # LocateDevicePath
            require(uc.mem_read(a, 16) == uc.mem_read(data + 0x50, 16), "expected PCI I/O")
            store(c, HANDLE)
        elif op == 0x148:  # InstallMultipleProtocolInterfaces
            if dma and IOMMU <= c < IOMMU + 0x4000:
                require(dma.protocol is None and ptr(c) == 0x10000 and b == IOMMU + 0x2070, "DMA protocol")
                dma.protocol = c
            elif b in (hii + 0x30, hii + 0x40):
                require(ptr(a) == UNDI_HANDLE and (b != hii + 0x30 or c == undi), "UNDI binding")
            elif d == data + 0x30:
                require(not child and ptr(a) == 0, "unexpected child installation")
                child.update(child_protocols())
                store(a, CHILD)
            elif b == SNP + 0x6100:
                binding.append(c)
            else:
                require(b == data + 0x100 and ptr(a) == HANDLE and controller is None, "controller protocol")
                controller = c
        elif op == 0x140:  # LocateProtocol, optional
            if a in (hii, hii + 0x10, data + 0x60):  # HII database, string and config routing
                store(c, 0x300500)
            elif dma and uc.mem_read(a, 16) == bytes.fromhex("b1ccba26426fd411bce70080c73c8881"):
                store(c, CPU)
            elif dma and a == IOMMU + 0x2010:
                store(c, TABLE + 0x100)
                store(TABLE + 0x120, STUB + 0x320)
            else:
                status = NOT_FOUND
        elif op == 0x118:  # OpenProtocol
            require(a in (HANDLE, CHILD) and f in (2, 4, 8, 16), "unexpected open")
            if f in (8, 16):  # BY_CHILD_CONTROLLER and BY_DRIVER confer ownership
                key = a, bytes(uc.mem_read(b, 16)), d, e
                require(key not in owners, ("duplicate open", key))
                owners[key] = f
            interface = ({data + 0x40: PATH, data + 0x50: PCI}.get(b)
                         if a == HANDLE else child[bytes(uc.mem_read(b, 16))])
            if interface is None:
                require(uc.mem_read(b, 16) == uc.mem_read(data + 0x50, 16), "expected PCI protocol")
                interface = PCI
            if c:
                store(c, interface)
        elif op == 0x120:  # CloseProtocol
            require(a in (HANDLE, CHILD), "unexpected close")
            key = a, bytes(uc.mem_read(b, 16)), c, d
            require(key in owners, ("unexpected owner", key))
            del owners[key]
        elif op == 0x40:  # AllocatePool
            dma_request = dma and IOMMU <= uc.reg_read(UC_ARM64_REG_LR) < IOMMU + 0x4000
            if dma_request and dma.reject_allocation(b):
                status = OUT_OF_RESOURCES
            else:
                if dma_request:
                    dma.pool[heap] = b
                store(c, heap)
                heap += (b + 15) & ~15
                require(heap < 0x120000, "pool exceeded")
        elif op == 0x48:  # FreePool
            require(0x101000 <= a < heap, "unexpected free")
            require(a not in events.freed, "duplicate FreePool")
            events.freed.add(a)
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
        elif op == 0x260 and c == nic.common:
            require(b == 0x63 and not child and not (nic.regs[0x37] & 12), "active queues on release")
            require((child_open in owners) == (not compare), "child open changed before FreeBuffer")
            if scenario == "pending-release":
                require(nic.tx and uc.mem_read(c + 4096, 16) == pack("<IIQ", 0xb000004e, 0, TX),
                        "pending-release TX ownership")
                trace.append(("blocked", cfg[4]))
                uc.emu_stop()  # Do not forward FreeBuffer or synthesize a return.
                return
            require(nic.tx is None, "outstanding TX on release")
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
        call(cpu, IOMMU + 0x1b34, 0x300180, 0x300000)
        require(dma.protocol, "DMA entry")
    call(cpu, IMAGE + unpack_from("<I", raw, pe + 40)[0], UNDI_HANDLE, 0x300000)
    events.check()
    prefix = []
    if scenario == "retry":
        # A failed readback is followed by successful cleanup and a stale
        # EFI_SUCCESS result. No controller ownership survives this Start.
        lose_master = True
        call(cpu, ptr(undi + START), undi, HANDLE, 0)
        prefix = [("enable", 0x600), ("denied", 7), ("readback", 2), ("restore", 0)]
        require(trace == prefix and not cfg[4] and not owners and not child and controller is None and
                not dma.pages and not dma.pool, ("failed Start cleanup", trace, owners))
        events.check()
        lose_master = False
    for index, value in enumerate((undi, HANDLE, 0, 0, 0, 0, 0, 0)):
        cpu.reg_write(UC_ARM64_REG_X0 + index, value)
    cpu.reg_write(UC_ARM64_REG_LR, DONE)
    cpu.reg_write(UC_ARM64_REG_SP, STUB)
    cpu.emu_start(ptr(undi + entry), DONE, count=4000000)
    pc = cpu.reg_read(UC_ARM64_REG_PC)
    require(pc == DONE or trace and trace[-1][0] == "device", f"execution stopped at {pc:#x}")
    result = cpu.reg_read(UC_ARM64_REG_X0) if pc == DONE else None
    if snp is not None:
        require(result == 0 and len(child) == 4 and cfg[4] == 6, "missing UNDI child")
        undi_owners = {(HANDLE, guid(0x50), UNDI_HANDLE, HANDLE): 16,
                       (HANDLE, guid(0x40), UNDI_HANDLE, HANDLE): 16,
                       child_open: 8}
        require(owners == undi_owners and controller, ("UNDI ownership", owners))
        # NII 3.1 Id points to the driver's own !PXE structure.
        header = cpu.mem_read(ptr(child[guid(0x30)] + 8), 32)
        require(header[:4] == b"!PXE" and sum(header) % 256 == 0, "invalid UNDI header")
        exercise_snp(snp, cpu, nic, unpack_from("<Q", header, 16)[0], binding, protocol, events, undi, scenario)
        enabled = [("enable", 0x600), ("denied", 7), ("readback", 6)]
        stopped = enabled + [("free", 6), ("disable", 0x700), ("restore", 0)]
        if scenario == "pending-release":
            if compare:
                del undi_owners[child_open]
            require(owners == undi_owners and controller and not child and not protocol, "pending Stop ownership")
            require(cfg[4] == 6 and trace == enabled + [("blocked", 6)], trace)
        elif scenario in ("exit", "pending-exit", *MAP_FAILURES, "install"):
            expected = undi_owners.copy()
            if scenario != "install":
                expected.update({(CHILD, guid(i), SNP_HANDLE, CHILD): 16 for i in (0x30, 0x40)})
            require(owners == expected and controller and len(child) == (4 if scenario == "install" else 5)
                    and len(protocol) == (0 if scenario == "install" else 1), ("active ownership", owners))
            require(cfg[4] == 6 and trace == enabled, trace)
        else:
            require(not owners and not child and not protocol and controller is None, ("disconnect", owners))
            require(cfg[4] == 0 and trace == prefix + stopped * (2 if scenario == "rebind" else 1), trace)
        if dma:
            check_dma(dma, nic, scenario)
        else:
            require(list(nic.mappings.values()) == [(DMA, COMMON_LENGTH)] * 2, ("unbalanced DMA", nic.mappings))
    return result, trace


def check(data, compare=False):
    def verify(entry, status, trace, **options):
        actual = invoke(data, entry, compare=compare, **options)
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
    # Both drivers report success after cleanup. The retained Radxa binary
    # reaches RVA 2ae8 with a stale success status in x19.
    verify(START, 0, rejected + [("readback", 2), ("restore", 0)], lose_master=True)


def run(data, image, iommu, lifecycle, *, compare=False):
    check(data, compare)
    print(f"{sha256(data).hexdigest()} RTL8126 PCI3/4 first request Mem.Read BAR2+0x40, decode 6. "
          "Negative controls passed.")
    if image is None:
        return
    scenarios = ("normal", *LIFECYCLE) if lifecycle else ("normal",)
    for scenario in scenarios:
        for root in (3, 4):
            for port in (1, 0x3001):
                for revision in (0x64900000, 0x64a00000):
                    invoke(data, START, root=root, port=port, snp=image, revision=revision,
                           iommu=iommu, scenario=scenario, compare=compare)
    print(f"{SNP_HASH} 8 offline SNP/UNDI TX/RX and reset cases passed.")
    if iommu is not None:
        print(f"{IOMMU_HASH} Normal disconnect returned all pages and retained two 32-byte map records.")
    print("UNDI releases the common buffer before disabling bus mastering. Two maps remain.")
    if lifecycle:
        print(f"{8 * len(LIFECYCLE)} lifecycle cases reproduced the pinned outcomes, including stale SNP events, "
              "outstanding TX at exit and attempted release, and transmit polls after failed DMA mappings.")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("undi", type=Path, nargs="?")
    parser.add_argument("--snp", type=Path, help="also exercise the packaged SnpDxe and DMA rings")
    parser.add_argument("--firmware", type=Path, help="run the pinned UNDI, SNP and DMA drivers from a full SPI image")
    parser.add_argument("--lifecycle", action="store_true", help="exercise rebinding, failures and exit with --firmware")
    parser.add_argument("--compare-2081", type=Path, metavar="EFI",
                        help="also run the same lifecycle checks with a private Realtek 2.081 AArch64 PE")
    args = parser.parse_args()
    if args.lifecycle and not args.firmware:
        parser.error("--lifecycle requires --firmware")
    if args.compare_2081 and not args.lifecycle:
        parser.error("--compare-2081 requires --lifecycle")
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

    comparison = None
    if args.compare_2081:
        comparison = args.compare_2081.read_bytes()
        require(sha256(comparison).hexdigest() == UNDI_2081, "expected Realtek 2.081 AArch64 PE")
    run(data, image, iommu, args.lifecycle)
    if comparison is not None:
        run(comparison, image, iommu, args.lifecycle, compare=True)
