#!/usr/bin/env python3
"""Exercise both CIX allocators through the production PCI I/O protocols."""

import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

from ci.orion_pcie import ROOTS, HIGH_SIZE
from reconstruction_common import resolve_ref
from tests import test_custom_asl_flags as asl

ROOT = Path(__file__).resolve().parents[2]
MODULE = "edk2-platforms/Platform/CIX/Sky1/Drivers/Pci/PciBusDxe"
SKY1 = "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Sky1Common.dsc.inc"
MDE = "src/edk2/MdePkg"
CIX = "src/edk2-platforms/Silicon/CIX/Sky1/Include"
PLATFORM = "src/edk2-non-osi/Silicon/CIX/Sky1/Library/PlatformPcieLib/PlatformPcieLib.lib"
BRIDGE = "src/edk2/MdeModulePkg/Bus/Pci/PciHostBridgeDxe/PciHostBridge.c"
CPU = "custom/overlay/edk2/ArmPkg/Drivers/ArmPciCpuIo2Dxe"
INCLUDES = ("custom/overlay/" + MODULE, MDE + "/Include", MDE + "/Include/AArch64",
            MDE + "/Library/BaseLib", "src/edk2/MdeModulePkg/Include", CIX, CPU)


def export(repo, ref, tmp):
    paths = ("src/" + MODULE, "custom/overlay/" + MODULE, SKY1, CPU, PLATFORM, BRIDGE, CIX + "/Library/PlatformPcieLib.h",
             MDE + "/Include", MDE + "/Library/BaseLib/LinkedList.c",
             MDE + "/Library/BaseLib/BaseLibInternals.h", "src/edk2/MdeModulePkg/Include")
    with subprocess.Popen(["git", "-C", repo, "archive", resolve_ref(repo, ref), *paths],
                          stdout=subprocess.PIPE) as archive:
        subprocess.run(["tar", "-xf", "-", "-C", tmp], stdin=archive.stdout, check=True)
        if archive.wait():
            raise AssertionError(f"cannot export PCI sources at {ref}")


# Packed PCI_ROOT_BRIDGE_RESOURCE_APPETURE. The retained binary lists
# the same MMIO ranges twice for ordinary and prefetchable requests.
APERTURES = b"".join(struct.pack("<I12Q", 0, first, last, 0, 0,
                                 *((base, end - base, (6 - i) * HIGH_SIZE, HIGH_SIZE) * 2))
                     for i, (base, end, first, last, _) in enumerate(ROOTS))


class PciMmioAllocatorTests(unittest.TestCase):
    def test_platform_tables(self):
        for ref, (lib,) in asl.CustomAslFlagsTests().asl_source_inputs((PLATFORM,)):
            self.assertIn(b"mPcieResourceAppeture", lib, ref)
            self.assertEqual(lib.count(APERTURES), 1, ref)

    def test_enumeration(self):
        checkpoints = ("1.2.1/edk2-stable202208", "1.2.4/edk2-stable202611",
                       "1.3.0/edk2-stable202208", "1.3.3/edk2-stable202611")
        refs = ["source/unofficial/" + name for name in checkpoints]
        if os.environ.get("SOURCE_TEST_ROOT") or os.environ.get("SOURCE_TEST_REF"):
            refs = [os.environ.get("SOURCE_TEST_REF")]
        for ref in refs:
            with self.subTest(ref=ref), tempfile.TemporaryDirectory(prefix="orion-pcibus-") as temp:
                tmp = Path(temp)
                src = Path(os.environ.get("SOURCE_TEST_ROOT", temp))
                if src == tmp:
                    export(Path(os.environ.get("SOURCE_TEST_REPO", ROOT)), ref, tmp)
                driver = src / INCLUDES[0]
                inf = (driver / "PciBusDxe.inf").read_text()
                for symbol in ("PlatformPcieLib", "PcdCustomFirmwareFixesEnable", "PciResourceSupport.c",
                               "PciEnumeratorSupport.c", "PciIo.c"):
                    self.assertIn(symbol, inf)
                skip = "IsRootBridgeResourceSatisfied" in (driver / "PciLib.c").read_text()
                self.assertEqual(skip, "PcdPciBusHotplugDeviceSupport|FALSE" in (src / SKY1).read_text())
                link = "-Wl,-dead_strip" if sys.platform == "darwin" else "-Wl,--gc-sections"
                cc = ["cc", "-std=gnu11", "-O1", "-fshort-wchar", "-fno-builtin",
                      "-ffunction-sections", "-fdata-sections", "-Wall", "-Werror",
                      "-Wno-unused-but-set-variable", f"-DSKIP_UNSATISFIED={int(skip)}"]
                cc += ["-I" + str(src / path) for path in INCLUDES]
                code = (src / BRIDGE).read_text()
                functions = re.findall(r"^UINT64\nAllocateResource \(.*?^}", code, re.M | re.S)
                self.assertEqual(len(functions), 1)
                (tmp / "AllocateResource.inc").write_text(functions[0] + "\n")
                cc += ["-I" + str(tmp)]
                data = (src / PLATFORM).read_bytes()
                self.assertEqual(data.count(APERTURES), 1)
                start = data.index(APERTURES)
                harness = Path(__file__).with_name("pci_mmio_allocator.c")
                subprocess.run(cc + [str(harness), link, "-o", str(tmp / "test")], check=True)
                subprocess.run([tmp / "test"], input=data[start:start + len(APERTURES)],
                               check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
