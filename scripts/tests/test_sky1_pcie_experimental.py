#!/usr/bin/env python3
"""Run the offline Sky1 outbound planner with retained headers and DXE recipes."""

from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from ci.orion_pcie import HIGH_SIZE, MIB, ROOTS
from reconstruction_common import resolve_ref, show_file

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "scripts/experimental/sky1_pcie"
MDE = "src/edk2/MdePkg/Include"
MODULE = "src/edk2/MdeModulePkg/Include"
CIX = "src/edk2-platforms/Silicon/CIX/Sky1/Include"
DXE = "src/edk2-non-osi/Silicon/CIX/Sky1/Drivers/PcieInitDxe/PcieInitDxe.efi"


class Sky1OutboundTests(unittest.TestCase):
    def test_vendor_handoff_and_per_root_access(self):
        for checkpoint in ("1.2.4/edk2-stable202208", "1.3.3/edk2-stable202611"):
            with self.subTest(checkpoint=checkpoint), tempfile.TemporaryDirectory() as directory:
                ref = resolve_ref(ROOT, "source/unofficial/" + checkpoint)
                tmp = Path(directory)
                headers = (MDE, MODULE + "/Library/PciHostBridgeLib.h",
                           CIX + "/Library/PlatformPcieLib.h")
                with subprocess.Popen(["git", "-C", str(ROOT), "archive", ref, *headers],
                                      stdout=subprocess.PIPE) as archive:
                    subprocess.run(["tar", "-xf", "-", "-C", tmp], stdin=archive.stdout, check=True)
                    self.assertEqual(archive.wait(), 0)

                # 4 slots per root. Only the first seven words form the modeled snapshot.
                image = show_file(ROOT, ref, DXE)
                records = [struct.unpack_from("<7I", image, 0xAF41 + 48 * i) for i in range(20)]
                (tmp / "Vendor.inc").write_text("".join(
                    "{ " + ", ".join(map(hex, row)) + " },\n" for row in records))
                cc = ["cc", "-std=gnu11", "-fshort-wchar", "-fno-builtin", "-Wall", "-Werror",
                      "-I" + str(tmp), "-I" + str(MODEL)]
                cc += ["-I" + str(tmp / path) for path in (MDE, MDE + "/AArch64", MODULE, CIX)]
                subprocess.run(cc + [str(MODEL / "Sky1Pcie.c"), str(MODEL / "Test.c"),
                                     "-o", str(tmp / "test")], check=True)
                result = subprocess.run([tmp / "test"], check=True, timeout=10, stdout=subprocess.PIPE)
                self.check_producers(result.stdout)

    def check_producers(self, raw):
        # A separate five-root registration for each hypothetical route.
        # Linux replaces the CPU offset with logical port minus PCI address.
        logical = {}
        for root, (base, _, _, _, _) in enumerate(ROOTS):
            for high in (False, True):
                start = (6 - root) * HIGH_SIZE if high else base
                for message in (False, True):
                    cpu = start + message * MIB
                    for target in range(2 if high else 3):
                        fmt = '<BHBBB5' + ('Q' if high else 'I')
                        length = struct.calcsize(fmt)
                        size = MIB if target else 65536
                        pci = cpu if target == 2 else 0
                        descriptor, raw = raw[:46], raw[46:]
                        self.assertEqual(struct.unpack_from(fmt, descriptor),
                                         (0x8a if high else 0x87, length - 3, 1, 12, 3,
                                          0, pci, pci + size - 1, cpu - pci, size))
                        self.assertEqual(descriptor[length:], bytes(46 - length))
                        key = high, message, target
                        port = logical.get(key, 0)
                        logical[key] = port + size
                        self.assertLessEqual(port + size, 16 * MIB)
                        offset = (port - pci) % (1 << 64)
                        for delta in (0, 0x1000, size - 1):
                            pio = (pci + delta + offset) % (1 << 64)
                            self.assertEqual(pio, port + delta)
                            self.assertEqual(cpu + pio - port, cpu + delta)
        self.assertEqual(raw, b'')


if __name__ == "__main__":
    unittest.main()
