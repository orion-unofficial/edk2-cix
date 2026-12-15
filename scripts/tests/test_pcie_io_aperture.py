#!/usr/bin/env python3
"""Exercise PCI I/O aperture selection from the maintained source overlays."""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from reconstruction_common import ref_manifest_records, show_file

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = 'edk2-platforms/Silicon/CIX/Sky1/Library/PciHostBridgeLib/'


class PciIoApertureTests(unittest.TestCase):
    def test_fixes_require_an_actual_pci_io_window(self):
        refs = [row['ref'] for row in ref_manifest_records(ROOT, 'refs-unofficial.json')
                if row['type'] == 'unofficial-release-checkpoint']
        self.assertEqual(len(refs), 160)
        path = 'custom/overlay/' + LIBRARY + 'PciHostBridgeLib.c'
        sources = {show_file(ROOT, ref, path) for ref in refs}
        for source in sources:
            text = source.decode().replace("\r\n", "\n")
            block = re.search(r'(?ms)^  if \(FixedPcdGetBool \(PcdCustomFirmwareFixesEnable\).*?^  }\n\n'
                              r'(?=  if \(Appeture->Mem)', text)
            self.assertIsNotNone(block)
            harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define MAX_UINT64 UINT64_MAX
#define FixedPcdGetBool(token) fixes
#define EFI_PCI_ATTRIBUTE_VGA_MEMORY 8
struct aperture { uint64_t IoBase, IoSize; };
struct bridge { uint64_t Supports, Attributes; struct { uint64_t Base, Limit; } Io; };

static bool matches(struct aperture *Appeture, bool fixes, uint64_t base, uint64_t limit)
{
    struct bridge value = { .Supports = 15, .Attributes = 15 }, *Bridge = &value;
''' + block[0] + r'''
    assert(Bridge->Supports == (base > limit ? 8 : 15));
    assert(Bridge->Attributes == Bridge->Supports);
    return Bridge->Io.Base == base && Bridge->Io.Limit == limit;
}

int main(void)
{
    struct aperture none = {0, 0}, empty = {0x1000, 0}, real = {0x1000, 0x100};
    assert(matches(&none, false, 0, 0xffff));
    assert(matches(&none, true, UINT64_MAX, 0));
    assert(matches(&empty, true, UINT64_MAX, 0));
    assert(matches(&real, true, 0x1000, 0x10ff));
    assert(matches(&real, false, 0x1000, 0x10ff));
    return 0;
}
'''
            with tempfile.TemporaryDirectory(prefix='orion-pci-aperture-') as directory:
                binary = Path(directory) / 'test'
                subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                                '-x', 'c', '-o', binary, '-'], input=harness, text=True, check=True)
                subprocess.run([binary], check=True)


if __name__ == '__main__':
    unittest.main()
