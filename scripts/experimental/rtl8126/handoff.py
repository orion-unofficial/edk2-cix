#!/usr/bin/env python3
"""Drive the linked SNP from the actual EDK2 exit and map-key checks, with synthetic services."""

from argparse import ArgumentParser
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.check_orion_network_inventory import ESSENTIAL
from experimental.rtl8126 import exercise as snp
from experimental.rtl8126.exercise import require
from experimental.rtl8126.pci_dma import ALLOCATE, FREE, MAP, ROOT, UNMAP, PciGuest
from experimental.rtl8126.exit_core import NOTIFY, compile_exit, extract

BEFORE, TIMER, FAILED, FINAL = range(1, 5)


def core(workspace, tmp):
    dxe = workspace / 'MdeModulePkg/Core/Dxe'
    policy, header = extract(lambda path: (dxe / path).read_bytes())
    return policy, compile_exit(header, tmp)


def check(policy, attempt, guest, scenario):
    early = policy != 'final-only'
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
        released = list(guest.calls)
        require(status == 0x8000000000000002 and events == expected + [FAILED]
                and not guest.exiting, 'incorrect failed exit')
        # A second stale key must not rearm DMA or repeat reclamation.
        key = guest.map_key
        repeat = [BEFORE] if policy == 'every-attempt' else []
        status = attempt(key - 1, notify, 0)
        expected += [FAILED, *repeat, TIMER]
        if errors:
            raise errors[0]
        require(status == 0x8000000000000002 and events == expected + [FAILED]
                and guest.map_key == key and guest.calls == released, 'non-idempotent stale retry')
        # Loader refreshes its map and uses the new key.
        status = attempt(key, notify, 0)
        if errors:
            raise errors[0]
        expected += [FAILED, *repeat, TIMER]
        require(guest.map_key == key and guest.calls == released, 'retry repeated cleanup')
    require(not status and events == expected + [FINAL], 'exit event order or retry failed')
    retained = scenario not in ('local', 'shutdown') and not changed
    ops = [] if scenario == 'local' else [ALLOCATE, MAP]
    if changed or scenario == 'shutdown':
        ops += [UNMAP, FREE]
    if retained:
        require(guest.calls == [(layer, op) for op in ops for layer in (snp.PCI, ROOT, guest.dma.protocol)]
                and guest.dma.pending is None and guest.dma.pages == {snp.DMA: (144, 0x4001)}
                and list(guest.nic.mappings.values()) == [(snp.DMA, 144 * 4096)]
                and sorted(guest.dma.pool.values()) == [32, 40]
                and guest.attrs == [(next(iter(guest.nic.mappings)), 3)], 'unaccounted DMA retention')
    else:
        guest.verify(*ops)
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
