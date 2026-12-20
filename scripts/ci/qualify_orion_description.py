"""Execute the packaged AArch64 selectors against retained EFI preferences (Unicorn 2.1.4)."""

import argparse
import hashlib
import json
from pathlib import Path
from struct import pack, unpack_from
from uuid import UUID

from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_SP, UC_ARM64_REG_PC, UC_ARM64_REG_X0

from ci.check_orion_description import ACPI_MARKER, DTB, compare, require
from ci.validate_firmware_ci_artifact import FULL_IMAGE, evidence_path
from reconstruction_common import main_wrapper

IMAGE, SYSTEM, BS, RT = 0x100000, 0x200000, 0x201000, 0x202000
FV, LOADED, HII, STUB, DONE = 0x203000, 0x204000, 0x205000, 0x210000, 0x21f000
NOT_FOUND, DEVICE_ERROR = (1 << 63) | 14, (1 << 63) | 7
PREF = "DtAcpiPref\0".encode("utf-16le")
FORM = UUID("2b7a240d-d5ad-4fd6-be1c-dfa4415f5526").bytes_le


def execute(raw, dtb, saved, *, reject_marker=False):
    """Fresh DXE instance. Only the supplied variable survives a simulated reboot."""
    pe = unpack_from("<I", raw, 60)[0]
    entry = unpack_from("<I", raw, pe + 40)[0]
    count, optional = (unpack_from("<H", raw, pe + off)[0] for off in (6, 20))
    require(optional >= 160 and len(raw) <= 0x100000 and entry < len(raw)
            and not any(raw[pe + 176:pe + 184]), "selector needs relocation support")
    for i in range(count):
        address, _, offset = unpack_from("<III", raw, pe + 24 + optional + i * 40 + 12)
        require(address == offset, "expected XIP section layout")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(IMAGE, 0x400000)
    cpu.mem_write(IMAGE, raw)
    cpu.mem_map(0x40d0000, 4096)  # PL011 constructor. Empty transmit FIFO.
    cpu.mem_write(0x40d0018, b"\x90")
    heap, events = 0x280000, []

    def put(address, value):
        cpu.mem_write(address, pack("<Q", value))

    def guid(address):
        return bytes(cpu.mem_read(address, 16))

    put(SYSTEM + 96, BS)
    put(SYSTEM + 88, RT)
    put(LOADED + 24, 0x4321)
    for table in (BS, RT, FV, HII):
        for offset in range(24 if table in (BS, RT) else 0, 384, 8):
            put(table + offset, STUB + table - BS + offset)

    def service(uc, pc, _size, _data):
        nonlocal saved, heap
        a, b, c, d, e, f = (uc.reg_read(UC_ARM64_REG_X0 + i) for i in range(6))
        index, status = pc - STUB, 0
        if index == 0x148:  # InstallMultipleProtocolInterfaces
            if guid(b) == ACPI_MARKER:
                require(c == d == 0, "invalid ACPI marker interface")
                events.append("ACPI")
                if reject_marker:
                    status = DEVICE_ERROR
            else:
                require(guid(b) == UUID("09576e91-6d3f-11d2-8e39-00a0c969723b").bytes_le,
                        "unexpected HII device path")
                put(a, 0x3456)
        elif index == 0xc0:  # InstallConfigurationTable
            require(guid(a) == UUID("b1b621d5-f19c-41a5-830b-d9152c69aae0").bytes_le
                    and dtb and uc.mem_read(b, len(dtb)) == dtb, "unexpected FDT handoff")
            events.append("DT")
        elif index in (0x1048, 0x1058):  # GetVariable / SetVariable
            require(uc.mem_read(a, len(PREF)) == PREF and guid(b) == FORM, "unexpected EFI variable")
            if index == 0x1048:
                events.append("read")
                if saved is None:
                    status = NOT_FOUND
                else:
                    put(d, 4)
                    uc.mem_write(e, pack("<I", saved))
            else:
                require(c == 3 and d == 4, "invalid preference write")
                saved = uc.mem_read(e, 1)[0]
                events.append("write")
        elif index == 0x98:  # LoadedImage / FirmwareVolume2
            require(a in (0x1234, 0x4321), "unexpected device handle")
            put(c, LOADED if a == 0x1234 else FV)
        elif index == 0x2018:  # ReadSection
            require(guid(b) == UUID(DTB).bytes_le and c == 25 and d == 0, "unexpected FV request")
            if dtb:
                put(e, 0x240000)
                put(f, len(dtb))
                uc.mem_write(0x240000, dtb)
            else:
                status = NOT_FOUND
        elif index == 0x138:  # No other firmware volume
            status = NOT_FOUND
        elif index == 0x140:  # HII protocols
            put(c, HII)
        elif index == 0x4000:  # NewPackageList
            put(d, 0x5555)
            events.append("HII")
        elif index == 0x40:  # AllocatePool
            put(c, heap)
            heap += (b + 15) & -16
            require(heap < 0x480000, "probe pool exhausted")
        elif index != 0x48:  # FreePool
            raise ValueError(f"unexpected EFI service {index:#x}")
        uc.reg_write(UC_ARM64_REG_X0, status)
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_LR))

    cpu.reg_write(UC_ARM64_REG_SP, 0x4ff000)
    cpu.reg_write(UC_ARM64_REG_X0, 0x1234)
    cpu.reg_write(UC_ARM64_REG_X0 + 1, SYSTEM)
    cpu.reg_write(UC_ARM64_REG_LR, DONE)
    cpu.hook_add(UC_HOOK_CODE, service, begin=STUB, end=DONE - 1)
    cpu.emu_start(IMAGE + entry, DONE, count=2000000)
    require(cpu.reg_read(UC_ARM64_REG_PC) == DONE and
            cpu.reg_read(UC_ARM64_REG_X0) == (DEVICE_ERROR if reject_marker else 0),
            f"selector failed to return the expected EFI status, events {events}")
    return saved, events


def qualify(control, candidate, board):
    dual, direct, dtb = compare(control, candidate, board)
    for saved in (0, 1, None, 255):
        retained, events = execute(direct, None, saved)
        require((retained, events) == (saved, ["ACPI"]), "ACPI-only path used a preference or published DT")
        restored, events = execute(dual, dtb, retained)
        if dtb:
            expected = ["read"] + (["write"] if saved not in (0, 1) else [])
            expected += ["DT" if saved == 0 else "ACPI", "HII"]
            require(restored == (0 if saved == 0 else 1) and events == expected,
                    f"dual mode did not restore the correct preference: {events}")
        else:
            # Without a DTB the retained selector writes its ACPI default without reading the variable.
            require(restored == 1 and events == ["write", "ACPI"], f"unexpected no-DTB fallback: {events}")
    require(execute(direct, None, 0, reject_marker=True) == (0, ["ACPI"]), "masked installation error")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--board", choices=("O6", "O6N"), required=True)
    args = parser.parse_args()
    images = [evidence_path(root.resolve(), FULL_IMAGE).read_bytes() for root in (args.control, args.candidate)]
    qualify(*images, args.board)
    print(json.dumps(dict(board=args.board, spi_sha256=[hashlib.sha256(i).hexdigest() for i in images],
                          selector_runs=9)))


if __name__ == "__main__":
    main_wrapper(main)
