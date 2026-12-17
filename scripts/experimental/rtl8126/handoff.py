#!/usr/bin/env python3
"""Drive the linked SNP from the actual EDK2 exit and map-key checks, with synthetic services."""

from argparse import ArgumentParser
from ctypes import CDLL, CFUNCTYPE, c_int, c_uint64
from hashlib import sha256
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.check_orion_network_inventory import ESSENTIAL
from experimental.rtl8126 import exercise as snp
from experimental.rtl8126.exercise import require
from experimental.rtl8126.pci_dma import PciGuest

CORES = {
    ('372a8d28b006a5140ba9a7f37f9767c313d98e996dc9c73e835df149d1be1434',
     '64bafad6b41887094644022866dcdc6d6703fc7a46d6ef218d26b975fe25d887'): '202208',
    ('712f5c3ae2b484bc90a90a6d5827f7cc27a470a27c204700b7692dea11f01ed9',
     'c908121d2285064440202b44fe8e01b1e882b16e8349c0683a1cd42e832a2295'): '202611',
}
NOTIFY = CFUNCTYPE(c_uint64, c_int)
BEFORE, TIMER, FAILED, FINAL = range(1, 5)


def core(workspace, tmp):
    dxe = workspace / 'MdeModulePkg/Core/Dxe'
    sources = [(dxe / name).read_bytes() for name in ('Mem/Page.c', 'DxeMain/DxeMain.c')]
    version = CORES.get(tuple(sha256(src).hexdigest() for src in sources))
    require(version is not None, 'unreviewed DXE Core sources')
    with (tmp / 'CoreFunctions.h').open('w', encoding='ascii') as out:
        for src, name in zip(sources, ('CoreTerminateMemoryMap', 'CoreExitBootServices'), strict=True):
            text = src.decode().replace('\r\n', '\n')
            start = text.index('\n' + name + ' (\n')
            out.write('EFI_STATUS' + text[start:text.index('\n}', start) + 2] + '\n')
    lib = tmp / 'core.so'
    run(['cc', '-std=c11', '-shared', '-fPIC', '-Werror', '-I', tmp,
         Path(__file__).with_name('TestExit.c'), '-o', lib], check=True)
    attempt = CDLL(str(lib)).Attempt
    attempt.argtypes = [c_uint64, NOTIFY, c_int]
    attempt.restype = c_uint64
    return version, attempt


def check(version, attempt, guest, scenario):
    early = version == '202611'
    if scenario == 'local':
        guest.bind()
    else:
        guest.init()
        snp.send(guest)
        if scenario == 'shutdown':
            guest.net(5)
        elif scenario == 'delayed':
            guest.nic.stuck = True
    events, errors = [], []

    @NOTIFY
    def notify(phase):
        events.append(phase)
        try:
            if phase == BEFORE:
                guest.event(snp.BEFORE)
            elif phase == FINAL:
                guest.nic.stuck = False
                guest.event(snp.EXIT)
        except Exception as error:
            errors.append(error)
        return guest.map_key

    key = guest.map_key
    stale = scenario == 'stale'
    changed = early and scenario in ('active', 'stale')
    retry = changed or stale
    status = attempt(key - int(stale), notify, 1)
    if errors:
        raise errors[0]
    expected = ([BEFORE] if early else []) + [TIMER]
    require((guest.map_key != key) == changed, 'unexpected memory map mutation')
    if retry:
        require(status == 0x8000000000000002 and events == expected + [FAILED]
                and not guest.exiting, 'incorrect failed exit')
        key = guest.map_key  # loader refreshes its map
        status = attempt(key, notify, 0)
        if errors:
            raise errors[0]
        expected += [FAILED, TIMER]
        require(guest.map_key == key, 'retry changed the memory map')
    require(not status and events == expected + [FINAL], 'exit event order or retry failed')
    retained = scenario not in ('local', 'shutdown') and not changed
    require(guest.exiting and guest.cfg[4] == 2 and not guest.nic.tx and
            bool(guest.dma.pages) == bool(guest.nic.mappings) == retained, 'unsafe handoff')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('driver', type=Path)
    parser.add_argument('spi', type=Path)
    parser.add_argument('workspace', type=Path)
    args = parser.parse_args()
    require(snp.__version__ == '2.1.4', 'use Unicorn 2.1.4')
    modules = tuple(snp.packaged(args.spi.read_bytes(), snp.DMA_GUID, ESSENTIAL['PciBusDxe'],
                                 ESSENTIAL['PciHostBridgeDxe']))
    with TemporaryDirectory() as temp:
        tag, exit_attempt = core(args.workspace, Path(temp))
        for case in ('local', 'shutdown', 'active', 'stale', 'delayed'):
            check(tag, exit_attempt, PciGuest(args.driver.read_bytes(), *modules), case)
        print(tag, 'DXE map-key check, notification order and late handoff passed')
