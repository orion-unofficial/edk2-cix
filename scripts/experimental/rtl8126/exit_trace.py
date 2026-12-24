#!/usr/bin/env python3
"""Check private UART records against linked SNP exit paths with emulated devices."""
from argparse import ArgumentParser
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experimental.rtl8126.handoff import ESSENTIAL, PciGuest, check, core, require, snp

UART = 0x040d0000


def observe(guest):
    output, polls = bytearray(), []

    def access(cpu, op, address, size, value, data):
        require(size == 4, 'wrong UART width')
        if address == UART:
            require(op == UC_MEM_WRITE, 'unexpected receive')
            output.append(value)
        else:
            require(address == UART + 0x18 and op != UC_MEM_WRITE, 'UART configuration access')
            polls.append(1)

    guest.cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, access, begin=UART, end=UART + 4095)
    return output, polls


def validate(args):
    raw = args.driver.read_bytes()
    modules = tuple(snp.packaged(args.spi.read_bytes(), snp.DMA_GUID, ESSENTIAL['PciBusDxe'],
                                 ESSENTIAL['PciHostBridgeDxe']))
    from ci.check_orion_network_inventory import OPTIONAL
    require(raw == next(snp.packaged(args.spi.read_bytes(), OPTIONAL["OrionSnp"])), "driver differs")
    with TemporaryDirectory() as tmp:
        tag, attempt = core(args.workspace, Path(tmp))
        require(tag == 'first-attempt', 'expected 202611 handoff')
        for root, bus in ((3, '01'), (4, '31')):
            for case, record in (
                ('active', '@Bxx07720.@Exx20020.'),
                ('stale', '@Bxx07720.@Exx20020.'),
                ('local', '@Bxx00020.@Exx20020.'),
                ('shutdown', '@Bxx00020.@Exx20020.'),
                ('delayed', '@Bxx07637.@Exx37736.'),
            ):
                g = PciGuest(raw, *modules, root)
                out, _ = observe(g)
                check(tag, attempt, g, case)
                require(out.decode() == record.replace('xx', bus), f'{case}: {out!r}')
    for flags, budget in ((0x20, 16384), (0xffffffff, 1)):
        g = PciGuest(raw, *modules)
        out, polls = observe(g)
        g.cpu.mem_write(UART + 0x18, flags.to_bytes(4, 'little'))
        check(tag, attempt, g, 'active')
        require(not out and len(polls) == 2 * budget, 'unbounded or unexpected output')
    for fail, result in (('unmap', '3E'), ('free', '3C')):
        g = snp.Guest(raw, modules[0])
        out, _ = observe(g)
        g.init()
        g.fault = fail
        g.event(snp.BEFORE)
        key = g.map_key
        g.event(snp.BEFORE)
        g.event(snp.EXIT)
        require(out.decode() == f'@B01077{result}.@B01{result}0{result}.@E01{result}0{result}.'
                and g.cfg[4] == 2 and g.map_key == key and g.dma.pages, f'{fail}: {out!r}')
    g = PciGuest(raw, *modules)
    out, _ = observe(g)
    g.init()
    g.event(snp.EXIT)
    require(out == b'@E0107726.' and g.dma.pages and g.nic.mappings, f'late: {out!r}')
    # Check the notification reaches the original fail stop after reporting
    # both a drain timeout and an unsuccessful command readback.
    pause = snp.pack('<6I', *([0xd503201f] * 5), 0xd65f03c0)
    require(raw.count(pause) == 1, 'ambiguous CpuPause')
    pc = snp.IMAGE + raw.index(pause)
    for fault, status in (('drain', '6'), ('disable', '5')):
        g = PciGuest(raw, *modules)
        out, _ = observe(g)
        g.init()
        snp.send(g)
        g.nic.stuck = fault == 'drain'
        g.fault = fault
        g.event(snp.BEFORE)
        g.fault = fault
        calls = []

        def halted(cpu, address, size, data):
            calls.append(cpu.reg_read(snp.UC_ARM64_REG_LR))
            if len(calls) == 4:
                cpu.emu_stop()

        g.cpu.hook_add(UC_HOOK_CODE, halted, begin=pc, end=pc)
        try:
            g.event(snp.EXIT)
        except ValueError as error:
            require('guest did not return' in str(error) and len(calls) == 4 and len(set(calls)) == 1
                    and g.dma.pages and g.nic.mappings, 'unexpected fail-stop state')
        else:
            raise ValueError('failed stop returned')
        require(out.decode() == f'@B0107{status}37.@!0137{status}37.', f'{fault}: {out!r}')
    print('Both ports, retry, late stop, quarantine, fail stop and UART budgets passed')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    for name in ('driver', 'spi', 'workspace'):
        parser.add_argument(name, type=Path)
    validate(parser.parse_args())
