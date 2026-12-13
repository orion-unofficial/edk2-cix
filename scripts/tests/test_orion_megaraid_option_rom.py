"""Exercise older Orion Option ROM admission with actual enumerator code."""

import unittest

from tests.test_firmware_acpi_runtime import PREAMBLE, execute, repo_source

PATH = (
    "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/"
    "Pci/PciBusDxe/PciEnumerator.c"
)


class OrionMegaRaidOptionRomTests(unittest.TestCase):
    def test_exclusion_is_fixes_only_and_does_not_leak_to_next_device(self):
        for ref in (
            "source/unofficial/1.2.4/edk2-stable202208",
            "source/unofficial/1.3.1/edk2-stable202611",
        ):
            with self.subTest(ref=ref):
                self.check_enumerator(repo_source(PATH, ref=ref))

    def check_enumerator(self, source):
        start = source.index("VOID\nProcessOptionRom (")
        end = source.index("\n}", start) + 2
        bad_devices = ""
        if "typedef struct _PCI_BAD_DEVICE" in source:
            first = source.index("typedef struct _PCI_BAD_DEVICE")
            bad_devices = source[first:source.index("\n};", first) + 3]
        execute(PREAMBLE + r'''
#define FALSE 0
#define TRUE 1
#define DEBUG(x) ((void)0)
#define UINT64 uint64_t
typedef uint16_t UINT16;
typedef unsigned BOOLEAN;
typedef struct Node { struct Node *ForwardLink; } LIST_ENTRY;
typedef struct {
  LIST_ENTRY Link;
  LIST_ENTRY ChildList;
  UINT64 RomSize;
  struct { struct { UINT16 VendorId, DeviceId; } Hdr; } Pci;
  unsigned loaded;
} PCI_IO_DEVICE;
#define IsListEmpty(list) ((list)->ForwardLink == (list))
#define PCI_IO_DEVICE_FROM_LINK(link) ((PCI_IO_DEVICE *)(link))
static VOID LoadOpRomImage(PCI_IO_DEVICE *dev, UINT32 base) {
  assert(base == 0x1000);
  ++dev->loaded;
}
''' + bad_devices + source[start:end] + r'''
int main(void) {
  PCI_IO_DEVICE root = {0}, raid = {0}, following = {0};
  root.ChildList.ForwardLink = &raid.Link;
  raid.Link.ForwardLink = &following.Link;
  following.Link.ForwardLink = &root.ChildList;
  raid.ChildList.ForwardLink = &raid.ChildList;
  following.ChildList.ForwardLink = &following.ChildList;
  raid.Pci.Hdr.VendorId = following.Pci.Hdr.VendorId = 0x1000;
  raid.Pci.Hdr.DeviceId = 0x005d;
  following.Pci.Hdr.DeviceId = 0x005e;
  raid.RomSize = following.RomSize = 0x800;
  fixes = 1;
  ProcessOptionRom(&root, 0x1000, 0x800);
  assert(raid.loaded == 0 && following.loaded == 1);
  fixes = 0;
  ProcessOptionRom(&root, 0x1000, 0x800);
  assert(raid.loaded == 1 && following.loaded == 2);
  fixes = 1;
  ProcessOptionRom(&root, 0x1000, 0x400);
  assert(raid.loaded == 1 && following.loaded == 2);
}
''')
