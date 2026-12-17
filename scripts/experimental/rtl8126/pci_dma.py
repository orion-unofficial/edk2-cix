#!/usr/bin/env python3
"""Exercise packaged CIX PCI, root bridge and noncoherent DMA methods under the linked SNP."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import sys

from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_X0

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.check_orion_network_inventory import ESSENTIAL
from experimental.rtl8126 import exercise as snp
from experimental.rtl8126.exercise import DMA, HANDLE, PCI, STUB, require

# The two 6af003a463bc images and the private O6 native SNP build use
# different PciBusDxe layouts. The last pair uses vendor I/O allocation.
# Pin the paired PciHostBridgeDxe too, even though its four RVAs agree.
# Fields are bus SHA-256, host SHA-256, mPciIoInterface.Map and mIoMmuProtocol.
LAYOUTS = {
    ('2471de4613351740d7cfa82834c7a2c55ca09d1967af7237bf52f502b87be681',
     'f3def82e1f028c7f5e67a508f277fa6bcb46dae5d3941893bc6f9e5aaf0d3b0d'): (0x100a0, 0x10628),
    ('213c646bda6e569140ca3690a2ad1988e9442bfec8fbd2804e9ff3d22e5a509c',
     'b008460fc7ed2a3ba4d0f3a7f891a2473361eb1cd41311e179be2aba2b2188fd'): (0xe0a0, 0xe5e0),
    ('6f6c8ef3503e62fa175a552b54a26d8239f3824394ae8d09bcbda108420d448f',
     '14bc2ee1e8eb4966bb7c6de95631369aaeb9ae789d6cff773cd285e03b005c41'): (0xf0a0, 0xf438),
}
BUS, HOST, ROOT = 0x900000, 0xa00000, snp.ST + 0x3000
MAP, UNMAP, ALLOCATE, FREE = 0x248, 0x250, 0x258, 0x260
METHODS = {MAP: 0x3604, UNMAP: 0x34e8, ALLOCATE: 0x1188, FREE: 0x126c}


class PciGuest(snp.Guest):
    """Construct only the PCI instance fields accessed by these DMA wrappers.

    No execution of PCI enumeration, PCI config cycles or real SMMU setup.
    The selected NonCoherentIoMmuDxe SetAttribute provides no isolation.
    """

    def __init__(self, raw, dma, bus, host, root=3):
        layout = LAYOUTS.get((sha256(bus).hexdigest(), sha256(host).hexdigest()))
        require(layout is not None, 'unexpected PCI driver pair')
        table, iommu = layout
        super().__init__(raw, dma, root, snp.REVISIONS[root - 3])
        self.calls = []
        self.attrs = []
        self.reject = None
        self.injected = None
        snp.load(self.cpu, bus, BUS)
        snp.load(self.cpu, host, HOST)
        self.store(BUS + iommu, self.dma.protocol)
        self.store(HOST + 0x5348, self.dma.protocol)
        self.store(PCI - 16, 0x6f696370)  # PCI_IO_DEVICE.Signature
        self.store(PCI - 8, HANDLE)
        self.store(PCI - 16 + 0xc8, snp.PATH)
        self.store(PCI - 16 + 0xd0, ROOT)
        self.store(PCI - 16 + 0x208, 0x200)  # memory decode, no dual address cycle
        self.store(ROOT - 0x1d8, 0x6272705f)  # PCI_ROOT_BRIDGE_INSTANCE.Signature
        self.store(ROOT - 0x20, 1)  # DmaAbove4G
        for op, rva in METHODS.items():
            slot = op - MAP
            entry = self.ptr(BUS + table + slot)
            self.store(PCI + 0x48 + slot, entry)
            self.store(ROOT + 0x50 + slot, HOST + rva)
            for layer, pc in ((PCI, entry), (ROOT, HOST + rva),
                              (self.dma.protocol, self.ptr(self.dma.protocol + 16 + slot))):
                self.cpu.hook_add(UC_HOOK_CODE, self.record, (layer, op), begin=pc, end=pc)
        attr = self.ptr(self.dma.protocol + 8)
        self.cpu.hook_add(UC_HOOK_CODE, self.attribute, begin=attr, end=attr)

    def record(self, cpu, address, size, key):
        layer, op = key
        require(cpu.reg_read(UC_ARM64_REG_X0) == layer and not self.exiting, 'invalid DMA context')
        self.calls.append(key)
        args = tuple(cpu.reg_read(UC_ARM64_REG_X0 + i) for i in range(1, 6))
        if op == MAP:
            require(args[:2] == (2, DMA) and self.ptr(args[2]) == 144 * 4096, 'expected common buffer')
        if op == UNMAP:
            require(args[0] in self.nic.mappings, 'wrong mapping cookie')
        if layer == PCI:
            require(self.cfg[4] == 2 and not self.nic.regs[0x37] & 12 and not self.nic.tx,
                    'DMA operation before quiescence')
            require(self.dma.pending is None, 'nested PCI DMA')
            self.dma.pending = cpu.reg_read(UC_ARM64_REG_LR), op, args
            # Observe the final status at the existing return stub. The PEs
            # make the intermediate calls and consume their actual results.
            cpu.reg_write(UC_ARM64_REG_LR, STUB + 0x318)

    def attribute(self, cpu, address, size, data):
        protocol, handle, cookie, access = (cpu.reg_read(UC_ARM64_REG_X0 + i) for i in range(4))
        require(protocol == self.dma.protocol and handle == HANDLE and cookie in self.dma.pool and
                self.dma.pending[1] == (MAP if access else UNMAP),
                'bad SetAttribute handoff')
        self.attrs.append((cookie, access))

    def service(self, cpu, address, size, data):
        # Fail only the underlying AllocatePages or SetMemorySpaceAttributes
        # service, then check status as it returns through both PCI layers.
        if ((address == STUB + 0x28 and self.reject == ALLOCATE) or
                (address == STUB + 0x308 and self.reject == FREE and cpu.reg_read(UC_ARM64_REG_X0 + 2) == 8)):
            require(self.dma.pending[1] == self.reject and not self.nic.mappings and not self.injected,
                    'unexpected service rejection')
            self.injected = snp.OUT_OF_RESOURCES if self.reject == ALLOCATE else snp.DEVICE_ERROR
            cpu.reg_write(UC_ARM64_REG_X0, self.injected)
            cpu.reg_write(UC_ARM64_REG_PC, cpu.reg_read(UC_ARM64_REG_LR))
        elif address == STUB + 0x318 and self.dma.pending[1] == self.reject:
            require(cpu.reg_read(UC_ARM64_REG_X0) == self.injected, 'lost DMA error')
            cpu.reg_write(UC_ARM64_REG_PC, self.dma.pending[0])
            self.dma.pending = None
        else:
            super().service(cpu, address, size, data)

    def verify(self, *ops):
        require(self.calls == [(layer, op) for op in ops for layer in (PCI, ROOT, self.dma.protocol)],
                ('unexpected DMA path', self.calls))
        require(not self.dma.pending and not self.dma.pool, 'pending DMA call or allocation')
        if UNMAP in ops:
            require(len(self.attrs) == 2 and self.attrs == [(self.attrs[0][0], 3), (self.attrs[0][0], 0)],
                    'missing or mismatched DMA permissions')
        else:
            require(not self.attrs, 'failed Map granted access')


def exercise(raw, payload):
    dma, bus, host = snp.packaged(payload, snp.DMA_GUID, ESSENTIAL['PciBusDxe'], ESSENTIAL['PciHostBridgeDxe'])
    for root in (3, 4):
        g = PciGuest(raw, dma, bus, host, root)
        g.init()
        snp.exchange(g)
        snp.send(g)
        if root == 3:
            g.net(5)
        g.unbind()
        g.verify(ALLOCATE, MAP, UNMAP, FREE)

    g = PciGuest(raw, dma, bus, host)
    g.bind()
    g.net(1)
    g.reject = ALLOCATE
    g.net(3, expected=snp.OUT_OF_RESOURCES)
    g.verify(ALLOCATE)
    g.reject = None
    g.dma.fail_index = 0
    g.net(3, expected=snp.OUT_OF_RESOURCES)
    require(g.dma.injected and not g.dma.pages and not g.nic.mappings, 'failed Map leaked pages')
    g.unbind()
    g.verify(ALLOCATE, ALLOCATE, MAP, FREE)

    g = PciGuest(raw, dma, bus, host)
    g.init()
    g.reject = FREE
    g.net(5, expected=snp.DEVICE_ERROR)
    g.unbind(snp.DEVICE_ERROR)
    require(g.cfg[4] == 2 and g.dma.pages == {DMA: (144, 0x4001)} and not g.nic.mappings,
            'unsafe reclamation after failed attribute restoration')
    g.verify(ALLOCATE, MAP, UNMAP, FREE)

    g = PciGuest(raw, dma, bus, host)
    g.init()
    snp.send(g)
    key = g.map_key
    g.event(snp.BEFORE)
    require(g.map_key != key and not g.dma.pages and not g.nic.mappings, 'early release failed')
    key = g.map_key
    g.event(snp.BEFORE)
    g.event(snp.EXIT)
    require(g.cfg[4] == 2 and g.map_key == key, 'unstable exit retry')
    g.verify(ALLOCATE, MAP, UNMAP, FREE)
    print('Packaged PCI DMA passed on PCI3/4 including allocation, mapping and release faults, exit retry')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('driver', type=Path)
    parser.add_argument('spi', type=Path, help='pinned O6 202611 image')
    args = parser.parse_args()
    require(snp.__version__ == '2.1.4', 'use Unicorn 2.1.4')
    exercise(args.driver.read_bytes(), args.spi.read_bytes())
