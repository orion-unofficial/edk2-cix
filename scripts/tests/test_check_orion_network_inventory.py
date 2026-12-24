#!/usr/bin/env python3
"""Exercise final-image selection and nested FFS inspection without a firmware build."""

from __future__ import annotations

import json
import lzma
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from ci import check_orion_network_inventory as inv
from firmware_chain import UUIDS


def section(kind, data):
    return (len(data) + 4).to_bytes(3, "little") + bytes([kind]) + data


def joined(parts):
    return b"".join(p + bytes(-len(p) % 4) for p in parts[:-1]) + parts[-1]


def ffs(guid, kind, data):
    head = bytearray(UUID(guid).bytes_le + bytes([0, 0xaa, kind, 0]))
    head += (24 + len(data)).to_bytes(3, "little") + b"\xf8"
    head[16] = (head[17] + head[23] - sum(head)) % 256
    return head + data + b"\xff" * (-len(data) % 8)


def volume(entries):
    body = b"".join(entries)
    head = bytearray(72)
    head[16:32] = UUID("8c8ce578-8a3d-4f1c-9935-896185c32dd3").bytes_le
    struct.pack_into("<Q4sIH", head, 32, len(head) + len(body), b"_FVH", 0x4feff, 72)
    struct.pack_into("<H", head, 50, -sum(struct.unpack("<36H", head)) % 65536)
    return head + body


def flash(entries):
    inner = section(25, bytes(8)) + section(23, volume(entries))
    encoded = lzma.compress(inner, format=lzma.FORMAT_ALONE, preset=0)
    guided = UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf").bytes_le + b"\x18\0\x01\0" + encoded
    bl33 = volume([ffs("9e21fd93-9c72-4c15-8c4b-e77f1db2d792", 11, section(2, guided))])
    fip = struct.pack("<IIQ", 0xaa640001, 1, 0)
    fip += struct.pack("<16sQQQ", bytes.fromhex(UUIDS["nt-fw"]), 96, len(bl33), 0)
    fip += struct.pack("<16sQQQ", bytes(16), 96 + len(bl33), 0, 0) + bl33
    result = bytearray(inv.FLASH_SIZE)
    struct.pack_into("<12I", result, 0x100000, 0x55aa55aa, 1, 2, 0,
                     1, 0x110000, 16, 0, 7, 0x120000, len(fip), 0)
    result[0x120000:0x120000 + len(fip)] = fip
    return bytes(result)


def executable(label):
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    struct.pack_into("<4sHH12xH2xH", data, 64, b"PE\0\0", 0xaa64, 1, 112, 0x20b)
    struct.pack_into("<II", data, 216, len(label), 256)
    return bytes(data) + label


UNDI = executable(b"Realtek")
EMU = executable(b"emulator")
OTHER = executable(b"sibling")
DEPEX = b"cpu-io-serial"
NETWORK1 = inv.SHELL_NETWORK1 + "ping\0ifconfig\0network1\0".encode("utf-16le")


def module(name, *, uid=None, payload=None, depex=None):
    kind = {"DxeCore": 5, "UiApp": 9, "Shell": 9}.get(name, 7)
    if payload is None:
        payload = [{"X86EmulatorDxe": EMU, "RtkUndiDxe": UNDI}.get(name, executable(name.encode()))]
    if depex is None:
        depex = [DEPEX] if name == "X86EmulatorDxe" else []
    parts = [section(19, p) for p in depex] + [section(16, p) for p in payload]
    parts.append(section(21, (name + "\0").encode("utf-16le")))
    return ffs(uid or inv.KNOWN[name], kind, joined(parts))


def profile(stack=True, boot=True, undi=True, emulator=True):
    names = set(inv.ESSENTIAL)
    if stack:
        names.update(inv.STACK)
    if boot:
        names.update(inv.BOOT)
    if undi:
        names.add("RtkUndiDxe")
    if emulator:
        names.add("X86EmulatorDxe")
    result = {name: module(name) for name in sorted(names)}
    if stack:
        result["Shell"] = module("Shell", payload=[executable(NETWORK1)])
    return result


class InventoryTests(unittest.TestCase):
    def setUp(self):
        binaries = patch.multiple(inv, UNDI=inv.sha(UNDI), EMU_ARM=inv.sha(EMU),
                                  EMU_RISCV=inv.sha(OTHER), EMU_DEPEX=inv.sha(DEPEX))
        binaries.start()
        self.addCleanup(binaries.stop)

    def test_ext4_driver_selection_matches_packaged_code(self):
        guid = "75f2b676-d73b-45cb-b7c1-303c7f4e6fd6"
        module = ffs(guid, 7, section(16, OTHER))
        entries = list(profile().values())
        self.assertEqual(inv.ext4_driver(flash(entries), False), b"")
        self.assertEqual(inv.ext4_driver(flash(entries + [module]), True), OTHER)
        for enabled, extra in [(False, [module]), (True, []), (True, [module, module]),
                               (True, [ffs(guid, 7, section(16, b"not a driver"))])]:
            with self.assertRaises(inv.ReconstructionError):
                inv.ext4_driver(flash(entries + extra), enabled)

    def test_custom_defaults_and_independent_switches(self):
        for board in ("O6", "O6N"):
            result = inv.check(flash(profile(emulator=board == "O6").values()), board, "auto", "auto", "auto")
            self.assertIn("10ec:8125", result["undi_pci_ids"])
            self.assertIn("10ec:8126", result["undi_pci_ids"])
            self.assertEqual(result["x86_oprom_emulator"], board == "O6")
            self.assertEqual(result["boot"], ["HttpBootDxe", "UefiPxeBcDxe"])
        result = inv.check(flash(profile(boot=False, undi=False).values()), "O6N", "no-boot", "off", "on")
        self.assertIn("HttpDxe", result["stack"])
        self.assertFalse(result["boot"] or result["undi_pci_ids"])
        inv.check(flash(profile(False, False, False).values()), "O6", "off", "off", "on")
        inv.check(flash(profile(undi=False).values()), "O6", "on", "off", "auto")
        empty = flash(profile(False, False, False, False).values())
        result = inv.check(empty, "O6", "off", "auto", "off")
        self.assertFalse(result["stack"] or result["shell_network1"])
        self.assertIn("Shell", result["essential"])
        with self.assertRaisesRegex(inv.ReconstructionError, "requires"):
            inv.check(empty, "O6", "off", "on", "off")

    def test_native_snp_is_exclusive(self):
        stack = profile(undi=False)
        image = flash([*stack.values(), module("OrionSnp")])
        inv.check(image, "O6", "auto", "off", "auto", "snp")
        for legacy, driver in (("auto", "auto"), ("off", "off"), ("on", "snp")):
            with self.assertRaises(inv.ReconstructionError):
                inv.check(image, "O6", "auto", legacy, "auto", driver)
        for extra in ([], [module("OrionSnp"), module("RtkUndiDxe")]):
            with self.assertRaises(inv.ReconstructionError):
                inv.check(flash([*stack.values(), *extra]), "O6", "auto", "auto", "auto", "snp")

    def test_native_snp_without_network_boot(self):
        stack = profile(boot=False, undi=False)
        image = flash([*stack.values(), module("OrionSnp")])
        result = inv.check(image, "O6", "no-boot", "auto", "auto", "snp")
        self.assertIn("MnpDxe", result["stack"])
        self.assertFalse(result["boot"] or result["undi_pci_ids"])
        for network in ("auto", "off"):
            with self.assertRaises(inv.ReconstructionError):
                inv.check(image, "O6", network, "auto", "auto", "snp")

    def test_pooled_ping_command(self):
        for literal in ("Single stepping", "Cascade vector mapping"):
            data = bytearray(executable(bytes(32) + (literal + "\0").encode("utf-16le")))
            # Synthetic PE with raw section at 256 and RVA 0x1000.
            struct.pack_into("<I", data, 212, 0x1000)
            struct.pack_into("<I", data, 236, 0x60000020)
            target = len(data) - 256 - 10
            struct.pack_into("<III", data, 256, 0x90000000, 0xd503201f, 0x91000000 | (32 << 10))
            off = profile(False, False, False)
            off["Shell"] = module("Shell", payload=[bytes(data)])
            inv.check(flash(off.values()), "O6", "off", "off", "on")
            # Same text, but the first argument now points at the ping suffix.
            struct.pack_into("<I", data, 264, 0x91000000 | (target << 10))
            off["Shell"] = module("Shell", payload=[bytes(data)])
            with self.assertRaisesRegex(inv.ReconstructionError, "Shell"):
                inv.check(flash(off.values()), "O6", "off", "off", "on")
            struct.pack_into("<I", data, 256, 0x10000000 | ((target & 3) << 29) | ((target >> 2) << 5))
            self.assertTrue(inv.shell_ping_marker(data))

    def test_residual_and_missing_modules(self):
        for network, candidates, extra in (
            ("off", profile(False, False, False), ["SnpDxe", "RtkUndiDxe", "Realtek", "GmacSnpDxe",
                                                   "TftpDynamicCommand", "Realtek-USB-LAN"]),
            ("no-boot", profile(boot=False), ["UefiPxeBcDxe", "HttpBootDxe"]),
            ("on", profile(), ["TlsDxe", "IScsiDxe"]),
        ):
            for name in extra:
                with self.subTest(name=name), self.assertRaisesRegex(inv.ReconstructionError, name):
                    inv.check(flash([*candidates.values(), module(name)]), "O6", network, "auto", "auto")
        for name in ("X86EmulatorDxe", "RtkUndiDxe", "SerialDxe", "ArmPciCpuIo2Dxe", "ArmCpuDxe",
                     "Shell", "UsbMassStorageDxe", "Fat",
                     "CixFirmwareUpdateDxe", "NvmExpressDxe", "Dhcp4Dxe", "DnsDxe", "HttpDxe", "Mtftp6Dxe"):
            with self.subTest(name=name), self.assertRaisesRegex(inv.ReconstructionError, name):
                entries = profile()
                del entries[name]
                inv.check(flash(entries.values()), "O6", "on", "on", "on")

    def test_ffs_identity_and_embedded_commands(self):
        entries = profile()
        entries["X86EmulatorDxe"] = module("X86EmulatorDxe", payload=[EMU, OTHER], depex=[DEPEX, DEPEX])
        inv.check(flash(entries.values()), "O6", "auto", "auto", "auto")
        for name, replacement in (
            ("X86EmulatorDxe", module("X86EmulatorDxe", payload=[OTHER, EMU], depex=[DEPEX, DEPEX])),
            ("X86EmulatorDxe", module("X86EmulatorDxe", depex=[])),
            ("Shell", module("Shell", payload=[executable(inv.SHELL_NETWORK1)])),
            ("RtkUndiDxe", module("RtkUndiDxe", payload=[executable(b"wrong binary")])),
            ("HttpDxe", module("HttpDxe", payload=[])),
            ("HttpDxe", module("HttpDxe", payload=[b"MZ"])),
            ("HttpDxe", module("HttpDxe", uid=str(UUID(int=1)))),
            ("Extra", module("SnpDxe")),
        ):
            with self.subTest(name=name), self.assertRaises(inv.ReconstructionError):
                inv.check(flash((entries | {name: replacement}).values()), "O6", "auto", "auto", "auto")
        off = profile(False, False, False)
        off["Shell"] = module("Shell", payload=[executable(NETWORK1)])
        with self.assertRaisesRegex(inv.ReconstructionError, "Shell"):
            inv.check(flash(off.values()), "O6", "off", "auto", "auto")
        off["Shell"] = module("Shell")
        off["Different"] = module("Different", uid=str(UUID(int=2)), payload=[UNDI])
        with self.assertRaisesRegex(inv.ReconstructionError, "UNDI identity"):
            inv.check(flash(off.values()), "O6", "off", "auto", "auto")

    def test_corrupt_volume_and_compression_fail_closed(self):
        bad = module("SnpDxe")
        bad[16] ^= 1
        with self.assertRaisesRegex(inv.ReconstructionError, "FFS checksum"):
            inv.check(flash([bad]), "O6", "on", "on", "on")
        image = bytearray(flash(profile().values()))
        image[0x120000 + 96 + 72 + 24 + 24] = 255
        with self.assertRaisesRegex(inv.ReconstructionError, "LZMA"):
            inv.check(bytes(image), "O6", "auto", "auto", "auto")

    def test_same_image_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            image = output / "O6/RELEASE_GCC" / inv.FULL_IMAGE
            image.parent.mkdir(parents=True)
            data = flash(profile().values())
            image.write_bytes(data)
            receipt = output / "firmware.json"
            receipt.write_text(json.dumps({"firmware_chain_verified": True, "sha256": inv.sha(data),
                                           "size": len(data), "image": str(image.relative_to(output))}))
            self.assertEqual(inv.read_image(None, output, receipt, "O6"), data)
            with self.assertRaisesRegex(inv.ReconstructionError, "board"):
                inv.read_image(None, output, receipt, "O6N")
            image.write_bytes(data[::-1])
            with self.assertRaisesRegex(inv.ReconstructionError, "SHA-256"):
                inv.read_image(None, output, receipt, "O6")


if __name__ == "__main__":
    unittest.main()
