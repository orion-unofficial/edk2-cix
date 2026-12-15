#!/usr/bin/env python3
"""Run the offline Sky1 outbound planner with retained headers and DXE recipes."""

from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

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
                subprocess.run([tmp / "test"], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
