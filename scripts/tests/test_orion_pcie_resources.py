"""Exercise native AML producers, model selection and binary resource failures."""
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

from ci.compare_orion_acpi import device, disassemble
from ci.orion_pcie import ROOTS, active, check_resources, status
from tests import test_custom_asl_flags as asl


def template(raw):
    return 'Buffer(%d){%s}' % (len(raw), ','.join(map(str, raw)))


def method(raw):
    return 'Method(_CRS,0,Serialized){Return(' + template(raw) + ')}'


class PcieResources(unittest.TestCase):
    def test_translated_negative_controls(self):
        bus = struct.pack('<BHBBB5H', 0x88, 13, 2, 12, 0, 0, 192, 255, 0, 64)
        low = struct.pack('<BHBBB5I', 0x87, 23, 0, 12, 3, 0, 0x60200000, 0x7fffffff, 0, 0x1fe00000)
        high = struct.pack('<BHBBB5Q', 0x8a, 43, 0, 12, 3, 0, 0x1800000000, 0x1bffffffff, 0, 1 << 34)

        def io(start, translation):
            return struct.pack('<BHBBB5I', 0x87, 23, 1, 12, 3, 0, start, start + 0xfffff, translation, 1 << 20)

        port = io(0, 0x60100000)
        raw = bus + port + low + high + b'\x79\0'
        check_resources(method(raw), 0, 'translated')
        check_resources('Method(_CRS,0,Serialized){Name(RBUF,' + template(raw) + ')Return(RBUF)}', 0, 'translated')
        for bad in (raw.replace(port, b''), raw.replace(port, port * 2),
                    raw.replace(port, io(0x60100000, 0)), raw.replace(port, io(0, 0x50100000)),
                    raw.replace(bus, bus[:-2] + b'\x20\0'), raw.replace(high, b''),
                    raw.replace(low, low[:6] + bytes(8) + low[14:]), raw[:-1]):
            with self.assertRaises(ValueError):
                check_resources(method(bad), 0, 'translated')
        with self.assertRaises(ValueError):
            check_resources(method(raw), 0, 'memory')

    def test_global_arbitration(self):
        both = {'PCI1': 'link', 'PRC1': 'link', 'PRC3': 'link'}
        self.assertEqual(active(both, 10, 0), {'PCI1'})
        self.assertEqual(active(both, 10, 0, sky1_mcfg=False), set(both))
        self.assertEqual(active(both, 8, 0), {'PRC3'})
        self.assertFalse(active(both, 0, 0))
        with self.assertRaises(ValueError):
            status('Method(_STA,0,Serialized){If(GETV(14)){Return(15)}Else{Return(0)}}', 0, False)

    iasl = 'iasl'

    def test_native_generic(self):
        if not shutil.which(self.iasl):
            self.skipTest('requires ACPICA')
        paths = (asl.SOC_TABLES + 'Dsdt-Pcie.asl',
                 'src/edk2-platforms/Platform/CIX/Sky1/Include/AcpiRamVariable.h',
                 'src/edk2-platforms/Silicon/CIX/Sky1/Include/InterruptId.h',
                 'src/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/Mcfg.aslc')
        for ref, (source, offsets, irqs, mcfg) in asl.CustomAslFlagsTests().asl_source_inputs(paths):
            values = re.findall(rb'0[xX][0-9a-fA-F]+', mcfg.split(b' Mcfg=')[-1])
            self.assertEqual([int(value, 16) for value in values],
                             [n for _, _, first, last, _ in ROOTS for n in (0x20000000, 0, first, last, 0)], ref)
            links = b'\n'.join(s for s in offsets.splitlines() if b'_LINK_STS_OFFSET' in s)
            for fixes in (False, True):
                with self.subTest(ref=ref, fixes=fixes), tempfile.TemporaryDirectory() as tmp:
                    flags = ['-DENABLE_FIRMWARE_FIXES'] if fixes else []
                    data = subprocess.check_output(['cc', '-E', '-P', '-x', 'c', *flags,
                                                    f'-DFixedPcdGetBool(x)={int(fixes)}', '-'],
                                                   input=b'\n'.join([irqs, links, source]))
                    path = Path(tmp) / 'pci.asl'
                    path.write_bytes(b'DefinitionBlock ("","SSDT",2,"CIXTEK","SKY1EDK2",1) { Scope (\\_SB) { '
                                     b'Method (GETV,1) {Return (Arg0)}\n' + data + b'\n}}')
                    subprocess.run([self.iasl, '-ve', str(path)], check=True, stdout=subprocess.PIPE)
                    text = disassemble(path.with_suffix('.aml'), self.iasl)
                    for i in range(5):
                        body = device(text, 'PCI' + str(i))
                        if fixes:
                            self.assertEqual(status(body, i, False), 'pcdm')
                        check_resources(body, i, 'translated' if fixes else 'memory')
