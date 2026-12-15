#!/usr/bin/env python3
"""Compare Orion full and supplemental AML with the selected firmware checkout.

The checkout's source manifests select native producers. --native additionally
checks four extracted, fixes-enabled ACPI FV directories (BOARD/FAMILY).
This compares static contracts and models link/PCDM selection. It does not
observe NVS, controller programming or RAM ownership. Supplemental profiles
inherit the supplied native roots, as does a rejected replacement.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.orion_pcie import check_roots
from diagnostics.diagnose_pcie_smmu import map_rid, parse_iort
from tests import test_custom_asl_flags, test_orion_pptt


SHARED = dict(TZVP=0, TZGB=1, TZGP=2, TZBR=3, TZD0=4, TZD1=5, TZCI=6, TZNP=7, TZTR=12)
NTC = dict(TZN0=14, TZN1=15)
DMA_RANGE = bytes.fromhex('8a2b00000c01') + struct.pack('<5Q', 0, 0x30000000, 0xffffffff, 0x90000000, 0xd0000000)


def require(ok, what):
    if not ok:
        raise ValueError(what)


def table(path, signature, native=False):
    data = path.read_bytes()
    require(len(data) >= 36 and data[:4] == signature.encode()
            and int.from_bytes(data[4:8], 'little') == len(data), f'{path}: invalid {signature}')
    # Native raw sections are checked before the DXE installer fixes checksums.
    require(native or not sum(data) % 256, f'{path}: invalid checksum')
    return data


def disassemble(path, iasl):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([iasl, '-db', '-d', '-p', str(Path(tmp, 'table')), str(path.resolve())],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        text = Path(tmp, 'table.dsl').read_text()
    text = re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S)
    # Some ACPICA versions print an additional separator after a
    # package NameString reference. It is not an extra AML element.
    text = re.sub(r'(?<=[A-Z0-9_]),[ \t]*,', ',', text)
    text = re.sub(r'(?<=[A-Z0-9_]),(?=\s*})', '', text)
    text = re.sub(r'\bZero\b', '0', text)
    text = re.sub(r'\bOne\b', '1', text)
    return re.sub(r'\b0x[0-9A-Fa-f]+\b', lambda m: str(int(m[0], 16)), text)


def objects(text, kind, name):
    # Use the disassembler's nesting, including repeated CUB names under distinct parents.
    pattern = rf'^( *){kind} \({name}\)\s*\n\1\{{\n(.*?)^\1\}}'
    return [re.sub(r'(?<!\\)\\_SB[.]', '', re.sub(r'\s+', '', body)).replace('^', '')
            for _, body in re.findall(pattern, text, re.M | re.S)]


def device(text, name):
    bodies = objects(text, 'Device', name)
    require(len(bodies) == 1, f'{name}: expected one device, found {len(bodies)}')
    return bodies[0]


def temperatures(text, board):
    for zone, sensor in (SHARED | NTC).items():
        bodies = objects(text, 'ThermalZone', zone)
        enabled = board == 'o6' or zone not in NTC
        require(len(bodies) == int(enabled), f'{zone}: board scope or duplicate zone')
        if enabled:
            body, = bodies
            require(re.findall(r'PMMX.SENG\((\d+),0\)', body) == [str(sensor)]
                    and 'Return(Ones)' in body and 'C2DK(' in body, f'{zone}: sensor or error return')
            if zone in NTC:
                require('Local1=3' in body and 'Local1--' in body and 'While(' in body,
                        f'{zone}: bounded retry')


def display(dsdt, board):
    cluster = device(dsdt, 'LNCL')
    paths = ','.join(rf'\\_SB.DPU{i}' for i in range(5))
    require('"CIXH50C0"' in cluster and '"cix,dpu-acpi-paths","' + paths + '"' in cluster
            and re.findall(r'GETV\((\d+)\)', cluster) == [str(i) for i in range(35, 40)]
            and cluster.count('||') == 4 and 'Return(11)' in cluster and 'Return(0)' in cluster,
            'LNCL: cluster identity, members or enable predicate')
    for i in range(5):
        dpu = device(dsdt, f'DPU{i}')
        require('"CIXH5010"' in dpu and f'GETV({35 + i})' in dpu and 'Return(15)' in dpu
                and 'Return(0)' in dpu and '"cix,linlon-dpu-slave",1' in dpu, f'DPU{i}: status or binding')
        dp = device(dsdt, f'DP0{i}')
        resource = struct.pack('<4BII', 0x86, 9, 0, 1, 0x14050000 + i * 0x70000, 0x400)
        require(f'"cfg_adapter_port",{i}' in dp and ','.join(map(str, resource)) + ',' in dp,
                f'DP0{i}: RCSU span or port')
    for hid in ('CIXH5040', 'CIXH5041'):
        require(dsdt.count('"' + hid + '"') == int(board == 'o6'), f'{hid}: board panel scope')


def audio_clocks(aclk):
    # Match complete tuples. SCMI 239 also ends in the AUDSS clock digit 9.
    tables = re.findall(r'Name\(CLKA,Package\(\d+\)\{((?:Package\(3\)\{[^{}]*\},?)+)\}\)', aclk)
    require(len(tables) == 1 and re.findall(r'Package\(3\)\{([^{}]*,DMA[01])\}', tables[0])
            == ['9,"axiclk",DMA1'], 'DMA1 AUDSS supplier')


def suppliers(dsdt):
    d0, d1 = device(dsdt, 'DMA0'), device(dsdt, 'DMA1')
    require('"CIXHA014"' in d0 and '"CIXH1006"' in d1, 'DMA identities')
    require('RST1,11,DMA0,"dma_reset"' in d0 and 'ADSS.ARST,15,DMA1,"dma_reset"' in d1,
            'DMA reset supplier')
    require('"arm,reg-map",Package(2){117506048,536870912}' in d1 and '"arm,remote-ctrl",ACRU' in d1,
            'DMA1 register map or remote control')
    for prop in ('dma-channels', 'dma-requests', 'arm,ram-map'):
        require(prop not in d0 + d1, f'redundant {prop}')
    require(device(dsdt, 'ACRU') and 'Name(CLKT,Package(1){Package(3){239,"",DMA0}}' in d1,
            'DMA0 SCMI supplier')
    aclk = device(dsdt, 'ACLK')
    require('Device(ACLK){' + aclk + '}' in device(dsdt, 'ADSS'), 'AUDSS clock provider scope')
    audio_clocks(aclk)
    for name, hid, protocol in [('DVFS', 'CIXHA008', 19), ('CLKS', 'CIXHA009', 20)]:
        child = device(dsdt, name)
        require(hid in child and f'"reg",{protocol}' in child, f'{name}: SCMI child')
    require('"#power-domain-cells",1' in device(dsdt, 'DVFS'), 'DVFS provider arguments')


def check_full(text, peer, board):
    suppliers(text)
    display(text, board)
    require('Name(_CCA,0)' in device(text, 'GPU') and '"CIXH5000"' in device(text, 'GPU'), 'GPU _CCA')
    for name in ('DSTD', 'RBRR'):
        require('Name(_UID,"' + name + '")' in device(text, name), f'{name}: PRP0001 identity')
    for prefix, count, base in [('SUB', 6, 0), ('HUB', 4, 6)]:
        for i in range(count):
            node = device(text, prefix + str(i)).split('Device(CUB' + str(i) + ')', 1)
            require(len(node) == 2 and '"CIXH2031"' in node[1] and f'Name(_UID,{base + i})' in node[1],
                    f'{prefix}{i}: USB child identity')
    for i in ([0, 2] if board == 'o6' else [0]):
        for path in (f'SUB{i}.CUB{i}.EP00', f'UCP{i}.EP00', f'UCP{i}.EP01'):
            require(peer.count(r'"\\_SB.' + path + '"') == 1, f'board graph: {path}')
            parent, *parts = path.split('.')
            require('Name(' + parts[-1] + ',' in device(text, parent), f'endpoint: {path}')
    require(('ThermalZone (ECTZ)' in peer) == (board == 'o6'), 'EC zone scope')
    if board == 'o6n':
        require('Name(_CRS,Buffer(37)' in device(peer, 'VUS0') and
                '29,0,92,95,83,66,46,71,80,73,52,0,121,0' in device(peer, 'VUS0'), 'VUS0: GPI4.29 only')


def routing(raw):
    iort = parse_iort(raw)
    for rid in (0x100, 0x3100, 0x6100):
        m = map_rid(iort, 0, rid)
        require(m['id'] == rid and m['smmu_base'] == 0xb010000, f'IORT: unexpected mapping for {rid:#x}')


def composition(root, board, family, full, args, native=False):
    names = {p.stem: p for p in root.glob('*.aml')}
    peer = 'SSDT' if native else 'ORION' + board.upper()
    require(('DSDT' in names) == full and (peer in names) == full, 'replacement scope')
    if not native:
        require(('S1XHCSCT' in names) == full and ('IORT' in names) == (full and family == '1.2'),
                'replacement-only table scope')
        require(('MPAM' in names) == args.mpam and 'PPTT' in names, 'paired topology selection')
    if 'IORT' in names:
        routing(table(names['IORT'], 'IORT', native))
    else:
        require(not native, 'missing native default IORT')
    if native:
        names = {k: names[k] for k in ('DSDT', peer)}
    raw = {k: table(path, 'DSDT' if k == 'DSDT' else 'SSDT', native)
           for k, path in names.items() if k not in ('PPTT', 'MPAM', 'IORT')}
    owner = 'DSDT' if native else 'S1DMAR'
    require(raw[owner].count(DMA_RANGE) == 1 and sum(data.count(DMA_RANGE) for data in raw.values()) == 1,
            'DMA1 translation range or duplicate')
    texts = {k: disassemble(names[k], args.iasl) for k in raw}
    if not native:
        require('Scope (\\_SB.DMA1)' in texts[owner] and 'Name (_DMA,' in texts[owner], 'DMA1 mapping')
        clk = texts['S1DMACLK']
        require('Scope (\\_SB.ADSS.ACLK)' in clk and '== 9)' in clk and '[1] = "axiclk"' in clk,
                'supplemental DMA1 clock name')
    joined = '\n'.join(texts.values())
    for key, text in texts.items():
        if key != 'DSDT':
            require(not re.search(r'(?:Device|Scope|Name|Method) \((?:\\_SB[_.]*|\^*)'
                                  r'(?:PCI|PRC)[0-4][,. )]', text),
                    f'{key}: supplemental PCI root change needs review')
    temperatures(joined, board)
    if full:
        translated = args.legacy_native if native else args.legacy_o6 and (board, family) == ('o6', '1.2')
        check_roots(texts['DSDT'], device, board, family, native, translated)
        check_full(joined, texts[peer], board)
        require(joined.count('"cdns,stream-context-quirk"') == 6, 'xHCI stream context')
    print(root, hashlib.sha256(b''.join(raw[k] for k in sorted(raw))).hexdigest())


def main():
    from tests.test_orion_pcie_resources import PcieResources

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profiles', required=True, type=Path)
    parser.add_argument('--native', type=Path)
    parser.add_argument('--mpam', action='store_true', help='require MPAM in all kernel profiles')
    parser.add_argument('--legacy-o6', action='store_true',
                        help='expect translated I/O on the earlier O6 1.2 full replacement')
    parser.add_argument('--legacy-native', action='store_true',
                        help='expect translated I/O on earlier fixes-enabled native images')
    parser.add_argument('--iasl', default='iasl')
    args = parser.parse_args()
    if args.legacy_native and not args.native:
        parser.error('--legacy-native requires --native')
    if not args.native:
        print('No native AML provided. Inherited PCI windows are unchecked.')
    first = {}
    for board in ('o6', 'o6n'):
        for family in ('1.2', '1.3'):
            for full in (False, True):
                root = args.profiles / board / family / ('initramfs-dsdt' if full else 'initramfs')
                root = root / 'kernel/firmware/acpi'
                try:
                    composition(root, board, family, full, args)
                    for kind in (['PPTT', 'MPAM'] if args.mpam else ['PPTT']):
                        path = root / (kind + '.aml')
                        data = table(path, kind)
                        require(first.setdefault(kind, data)[36:] == data[36:], f'inconsistent {kind}')
                        os.environ['KERNEL_ACPI_' + kind] = str(path.resolve())
                except (KeyError, ValueError) as exc:
                    raise SystemExit(f'{root}: {exc}') from exc
            if args.native:
                composition(args.native / board / family, board, family, True, args, True)
    if not args.mpam:
        os.environ.pop('KERNEL_ACPI_MPAM', None)
    native_pcie = PcieResources('test_native_generic')
    native_pcie.iasl = args.iasl
    suite = unittest.TestSuite([test_orion_pptt.OrionPpttTests('test_native_cpu_tables'), native_pcie])
    for name in ('dma_supplier_domains', 'thermal_sensor_ownership', 'trilin_adapter_resources_and_port_ids',
                 'gpu_coherency_follows_firmware_fixes', 'scmi_domain_argument_count_belongs_to_the_dvfs_provider',
                 'cadence_stream_context_is_scoped_to_generic_sky1_usb'):
        suite.addTest(test_custom_asl_flags.CustomAslFlagsTests('test_' + name))
    result = unittest.TextTestRunner().run(suite)
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
