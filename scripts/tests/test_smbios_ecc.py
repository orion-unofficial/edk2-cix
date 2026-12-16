#!/usr/bin/env python3
"""Exercise the real CixSmbiosDxe Type 16 producer at the SMBIOS protocol boundary."""

from pathlib import Path
import subprocess
import tempfile
import unittest

from reconstruction_common import resolve_ref, show_file

ROOT = Path(__file__).resolve().parents[2]
MODULE = "edk2-platforms/Platform/CIX/Sky1/Drivers/CixSmbiosDxe"
MDE = "src/edk2/MdePkg/Include"
CIX = "src/edk2-platforms/Silicon/CIX/Sky1/Include"
HARNESS = r"""
#include "SmbiosType16.c"

static UINTN Records;
static UINT8 Expected;

static EFI_STATUS EFIAPI
Add (CONST EFI_SMBIOS_PROTOCOL *This, EFI_HANDLE Producer,
     EFI_SMBIOS_HANDLE *Handle, EFI_SMBIOS_TABLE_HEADER *Record)
{
  SMBIOS_TABLE_TYPE16 *Array = (SMBIOS_TABLE_TYPE16 *)Record;
  if (*Handle == SMBIOS_HANDLE_MEMORY && Array->Hdr.Type == 16 &&
      Array->Hdr.Length == sizeof (*Array) && Array->NumberOfMemoryDevices == 4 &&
      Array->MemoryErrorCorrection == Expected) {
    Records++;
  }
  return EFI_SUCCESS;
}

int main (void)
{
  EFI_SMBIOS_PROTOCOL Smbios = { .Add = Add };
  MEM_INIT_OUTPUT_BUFFER Info = { .ChannelMask = 15 };
  for (UINTN Raw = 0; Raw <= 255; ++Raw) {
    Info.EccType = Raw;
    Expected = _PCD_VALUE_PcdCustomFirmwareFixesEnable && Raw != 3 ? 2 : Raw;
    if (AddSmbiosType16 (&Smbios, &Info) != EFI_SUCCESS ||
        Info.EccType != Raw || Records != Raw + 1) {
      return 1;
    }
  }
  return 0;
}
"""


class SmbiosEccTests(unittest.TestCase):
    def test_cdob_ecc_type(self):
        for checkpoint in ("1.2.4/edk2-stable202208", "1.3.3/edk2-stable202611"):
            with self.subTest(checkpoint=checkpoint), tempfile.TemporaryDirectory() as directory:
                ref = resolve_ref(ROOT, "source/unofficial/" + checkpoint)
                tmp = Path(directory)
                headers = (MDE, CIX + "/Protocol/SocInfoProtocol.h", CIX + "/Protocol/MemOutputBuffer.h")
                with subprocess.Popen(["git", "-C", str(ROOT), "archive", ref, *headers],
                                      stdout=subprocess.PIPE) as archive:
                    subprocess.run(["tar", "-xf", "-", "-C", tmp], stdin=archive.stdout, check=True)
                    self.assertEqual(archive.wait(), 0)
                inf = show_file(ROOT, ref, f"custom/overlay/{MODULE}/CixSmbiosDxe.inf")
                self.assertIn(b"gCixTokenSpaceGuid.PcdCustomFirmwareFixesEnable", inf)
                (tmp / "CixSmbiosDxe.h").write_bytes(show_file(ROOT, ref, f"src/{MODULE}/CixSmbiosDxe.h"))
                (tmp / "SmbiosType16.c").write_bytes(show_file(ROOT, ref, f"custom/overlay/{MODULE}/SmbiosType16.c"))
                (tmp / "test.c").write_text(HARNESS)
                cc = ["cc", "-std=gnu11", "-fshort-wchar", "-fno-builtin", "-Wall", "-Werror", "-DMDEPKG_NDEBUG"]
                cc += ["-I" + str(tmp / path) for path in (MDE, MDE + "/AArch64", CIX)]
                for fixes in (0, 1):
                    subprocess.run(cc + [f"-D_PCD_VALUE_PcdCustomFirmwareFixesEnable={fixes}",
                                         str(tmp / "test.c"), "-o", str(tmp / "test")], check=True)
                    subprocess.run([tmp / "test"], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
