#!/usr/bin/env python3
"""Run the pinned AArch64 UNDI binding through its first device request, offline."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
import sys

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc, __version__
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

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


def invoke(raw, entry, *, root=3, device=0x8126, port=1, fail_enable=False, lose_master=False):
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
    cfg = bytearray(256)
    pack_into("<HH", cfg, 0, 0x10ec, device)
    cfg[11] = 2
    pack_into("<6I", cfg, 16, port, 0, base + 4, 0, base + 0x10004, 0)
    heap = 0x101000
    trace = []

    def service(uc, addr, _size, _):
        nonlocal heap
        a, b, c, d, e, f = (uc.reg_read(UC_ARM64_REG_X0 + i) for i in range(6))
        op = addr - STUB
        status = 0
        if op == 0x140:  # LocateProtocol, optional
            status = NOT_FOUND
        elif op == 0x118:  # OpenProtocol
            require(a == HANDLE and f in (4, 16), "unexpected open")
            interface = {IMAGE + 0x20040: PATH, IMAGE + 0x20050: PCI}[b]
            if c:
                store(c, interface)
        elif op == 0x120:  # CloseProtocol
            require(a == HANDLE, "unexpected close")
        elif op == 0x40:  # AllocatePool
            store(c, heap)
            heap += (b + 15) & ~15
            require(heap < 0x120000, "pool exceeded")
        elif op == 0x48:  # FreePool
            require(0x101000 <= a < heap, "unexpected free")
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
            elif c == 13 and end == 14:
                cfg[c:end] = uc.mem_read(e, 1)
            else:
                raise ValueError(f"unexpected configuration write {c:#x}")
        elif op == 0x258:  # AllocateBuffer
            require(d == 0x63, "unexpected DMA size")
            uc.mem_map(0x200000, d * 4096)
            store(e, 0x200000)
        elif op == 0x270:  # GetLocation
            for ptr, number in zip((b, c, d, e), (0, bus + 1, 0, 0), strict=True):
                store(ptr, number)
        elif op in (0x210, 0x218, 0x220, 0x228):
            # Stop before returning register data. Never service a port or MMIO request.
            request = {0x210: "Mem.Read", 0x218: "Mem.Write", 0x220: "Io.Read", 0x228: "Io.Write"}[op]
            trace.append(("device", request, b, c, d, e, cfg[4]))
            uc.emu_stop()
            return
        else:
            raise ValueError(f"unmodelled PCI service {op - 0x200:#x}")
        uc.reg_write(UC_ARM64_REG_X0, status)
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_LR))

    cpu.hook_add(UC_HOOK_CODE, service, begin=STUB, end=DONE - 1)
    cpu.emu_start(IMAGE + entry, DONE, count=100000)
    pc = cpu.reg_read(UC_ARM64_REG_PC)
    require(pc == DONE or trace and trace[-1][0] == "device", f"execution stopped at {pc:#x}")
    return cpu.reg_read(UC_ARM64_REG_X0) if pc == DONE else None, trace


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
    parser.add_argument("undi", type=Path)
    check(parser.parse_args().undi.read_bytes())
    print(f"{UNDI} RTL8126 PCI3/4 first request Mem.Read BAR2+0x40, decode 6. Negative controls passed.")
