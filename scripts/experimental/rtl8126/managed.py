#!/usr/bin/env python3
"""Run the packaged MnpDxe over the experimental Orion SNP offline."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from
import sys
from uuid import UUID

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.check_orion_network_inventory import STACK
from experimental.rtl8126 import exercise as snp
from experimental.rtl8126.exercise import CHILD, ST, STUB, TX, call, require

MNP = 0x800000
MNP_SHA = '486fafeabdfa99db67291b3c918ef3c4996c0c47ff0159cb5daa6ab92632cf28'
DRIVER, CLIENT = 0x100a00, 0x100b00
SERVICE = UUID('f36ff770-a7e1-42cf-9ed2-56f0f271f44c').bytes_le
NETWORK = UUID('7ab33a91-ace5-4326-b572-e7ee33d39f16').bytes_le
DPC = UUID('480f8ae9-0c46-4aa9-bc89-db9fba619806').bytes_le
LOADED = UUID('5b1b31a1-9562-11d2-8e3f-00a0c969723b').bytes_le
VLAN = UUID('9e23d768-d2f3-4366-9fc3-3a7aba864374').bytes_le
TX_EVENT, RX_EVENT = 0x330100, 0x330200


class ManagedStack:
    """MNP setup shared by the synthetic and packaged PCI guests."""

    def install_mnp(self, mnp):
        self.cpu.mem_map(0x1100000, 0x400000)
        self.next = 0x1100000
        self.allocated = {}
        self.pending = {}
        self.next_event = 0x330300
        self.tokens = []
        self.protocols = {(DRIVER, LOADED): ST + 0x800}
        self.store(ST + 0x400 + 0x48, STUB + 0x330)
        self.install_dpc()
        entry = snp.load(self.cpu, mnp, MNP)
        call(self.cpu, entry, DRIVER, ST)
        self.driver = self.protocols[DRIVER, snp.BINDID]
        self.bind()

    def allocate(self, length):
        ptr = self.next
        self.next += (max(1, length) + 15) & ~15
        require(self.next <= 0x1500000, 'network pool exceeded')
        self.allocated[ptr] = length
        return ptr

    def bind(self):
        super().bind()
        self.protocols[CHILD, snp.SNPID] = self.snp
        self.protocols[CHILD, snp.PATHID] = self.path
        self.initial_protocols = self.protocols.copy()

    def unbind(self, expected=0):
        super().unbind(expected)
        if not expected:
            del self.protocols[CHILD, snp.SNPID], self.protocols[CHILD, snp.PATHID]

    def invoke(self, obj, method, *args, expected=0):
        call(self.cpu, self.ptr(obj + method * 8), obj, *args, expected=expected)
        require(self.tpl == 4, 'unbalanced network TPL')


class Managed(ManagedStack, snp.Guest):
    def __init__(self, raw, dma, mnp, root, rev):
        super().__init__(raw, dma, root, rev, 0x100000000)
        self.opened = set()
        self.install_mnp(mnp)

    def install_dpc(self):
        self.store(ST + 0x708, STUB + 0x338)

    def service(self, cpu, address, size, data):
        lr = cpu.reg_read(snp.UC_ARM64_REG_LR)
        # The recycle callback tail-calls FreePool with the caller's LR.
        tail = lr == snp.DONE and address == STUB + 0x48 and cpu.reg_read(snp.UC_ARM64_REG_X0) in self.allocated
        if not tail and not MNP <= lr < MNP + 0xa000:
            return super().service(cpu, address, size, data)
        args = [cpu.reg_read(snp.UC_ARM64_REG_X0 + i) for i in range(8)]
        a, b, c, d, e, f = args[:6]
        op = address - STUB
        status = 0

        def guid(ptr):
            return bytes(cpu.mem_read(ptr, 16))

        if op in (0x18, 0x20):
            return super().service(cpu, address, size, data)
        if op == 0x40:
            self.store(c, self.allocate(b))
        elif op == 0x48:
            self.allocated.pop(a)
        elif op == 0x50:
            require((a, b) in ((0x80000200, 8), (0x200, 16)) and MNP <= c < MNP + 0xa000, 'MNP event')
            self.pending[self.next_event] = (a, b, c, d)
            self.store(e, self.next_event)
            self.next_event += 8
        elif op == 0x58:
            require(a in self.pending and b in (0, 1), 'unknown timer')
        elif op == 0x68:
            require(a in (TX_EVENT, RX_EVENT), 'unexpected event')
            self.tokens.append(a)
        elif op == 0x70:
            self.pending.pop(a)
        elif op == 0x140:
            require(guid(a) == DPC, 'unexpected LocateProtocol')
            self.store(c, ST + 0x700)
        elif op == 0x330:  # No VLAN variable on the simulated interface.
            status = snp.NOT_FOUND
        elif op == 0x338:  # DispatchDpc with no queued callbacks.
            require(a == ST + 0x700, 'wrong DPC protocol')
            status = snp.NOT_FOUND
        elif op in (0x148, 0x150):
            handle = a if op == 0x150 else self.ptr(a)
            if not handle:
                handle = CLIENT
                self.store(a, CLIENT)
            for i in range(1, 8, 2):
                if not args[i]:
                    break
                key = handle, guid(args[i])
                require(i < 7, 'unexpected protocol count')
                value = args[i+1]
                if op == 0x150:
                    require(self.protocols.pop(key) == value, 'uninstall mismatch')
                else:
                    require(key not in self.protocols, 'duplicate protocol')
                    self.protocols[key] = value
        elif op in (0x118, 0x98):
            key = a, guid(b)
            if key not in self.protocols:
                require(key == (CHILD, VLAN) and op == 0x118 and f == 4, 'unexpected missing protocol')
                status = snp.UNSUPPORTED
            else:
                if op == 0x118 and f in (8, 16):
                    require(d == DRIVER and (key, e) not in self.opened, 'unexpected OpenProtocol')
                    self.opened.add((key, e))
                if c:
                    self.store(c, self.protocols[key])
        elif op == 0x120:
            require(c == DRIVER, 'wrong driver closing protocol')
            self.opened.remove(((a, guid(b)), d))
        else:
            raise ValueError(('unexpected MNP service', hex(op), hex(lr), list(map(hex, args))))
        cpu.reg_write(snp.UC_ARM64_REG_X0, status)
        cpu.reg_write(snp.UC_ARM64_REG_PC, lr)

    def start(self, fail=False):
        self.invoke(self.driver, 0, CHILD, 0)
        self.invoke(self.driver, 1, CHILD, 0)
        self.service_binding = self.protocols[CHILD, SERVICE]
        self.store(TX, 0)
        self.invoke(self.service_binding, 0, TX)
        require(self.ptr(TX) == CLIENT, 'MNP child')
        self.mnp = self.protocols[CLIENT, NETWORK]
        self.cpu.mem_write(TX, pack('<IIH7B', 100000, 100000, 0x800, 1, 0, 1, 0, 1, 0, 1))
        if fail:
            self.dma.fail_index = 0
            self.invoke(self.mnp, 1, TX, expected=snp.OUT_OF_RESOURCES)
            require(self.dma.injected and not self.nic.mappings and not self.dma.pages and self.cfg[4] == 2,
                    'MNP configured after failed map')
            self.dma.fail_index = None
            return
        self.invoke(self.mnp, 1, TX)
        require(self.cfg[4] == 6 and self.nic.mappings, 'SNP not initialised')

    def transmit(self):
        self.tokens.clear()
        mem = self.cpu.mem_write
        # Two fragments and an MNP-provided destination exercise SNP header creation.
        mem(TX, pack('<QQQ', TX_EVENT, snp.BUSY, TX + 64))
        mem(TX + 64, pack('<QQH2xIHH4xI4xQI4xQ', TX + 128, 0, 0x800, 64, 0, 2,
                          17, TX + 256, 47, TX + 384))
        mem(TX + 128, snp.PEER + bytes(26))
        mem(TX + 256, snp.PACKET[14:31])
        mem(TX + 384, snp.PACKET[31:])
        self.invoke(self.mnp, 4, TX)
        require(self.tokens == [TX_EVENT] and self.ptr(TX + 8) == 0, ('Tx status', hex(self.ptr(TX + 8))))
        # The completion token covers the client buffer. DMA still owns the copy.
        mem(TX + 256, bytes(256))

    def exchange(self):
        self.transmit()
        self.nic.complete(snp.PACKET)
        self.cpu.mem_write(TX, pack('<QQQ', RX_EVENT, snp.BUSY, 0))
        self.invoke(self.mnp, 5, TX)
        require(self.tokens == [TX_EVENT], 'premature receive')
        self.nic.deliver(snp.RX)
        self.invoke(self.mnp, 7)
        require(self.tokens == [TX_EVENT, RX_EVENT] and self.ptr(TX + 8) == 0, 'receive status')
        data = self.ptr(TX + 16)
        recycle, size, header, addr, length = unpack_from('<Q4I', self.cpu.mem_read(data + 16, 24))
        require((size, header, addr, length) == (len(snp.RX), 14, 6, 64) and
                self.cpu.mem_read(self.ptr(data + 64), header) == snp.RX[:14] and
                self.cpu.mem_read(self.ptr(data + 72), length) == snp.RX[14:], 'bad managed frame')
        kind, tpl, fn, ctx = self.pending[recycle]
        require(kind == 0x200 and tpl == 16, 'recycle notification')
        self.tpl = tpl
        call(self.cpu, fn, recycle, ctx, expected=None)
        require(recycle not in self.pending and self.tpl == tpl, 'recycle not completed')
        self.tpl = 4

    def detach(self):
        self.invoke(self.service_binding, 1, CLIENT)
        self.invoke(self.driver, 2, CHILD, 0, 0)
        require(not self.pending and not self.opened and not self.allocated and
                self.initial_protocols == self.protocols, 'managed driver leak')

    def stop(self):
        self.invoke(self.mnp, 1, 0)
        require(not self.nic.mappings and not self.dma.pages and self.cfg[4] == 2, 'managed shutdown')
        self.detach()
        self.unbind()


def exercise(raw, dma, mnp):
    for root in (3, 4):
        for rev in snp.REVISIONS:
            guest = Managed(raw, dma, mnp, root, rev)
            guest.start()
            guest.exchange()
            guest.exchange()
            guest.stop()
    guest = Managed(raw, dma, mnp, 3, snp.REVISIONS[0])
    guest.start(fail=True)
    guest.detach()
    guest.unbind()
    guest.bind()
    guest.start()
    guest.exchange()
    guest.transmit()
    guest.nic.stuck = True
    guest.invoke(guest.mnp, 1, 0, expected=snp.TIMEOUT)
    guest.detach()
    guest.unbind(snp.TIMEOUT)
    require(guest.cfg[4] == 2 and guest.nic.tx and guest.nic.mappings and guest.dma.pages,
            'lost DMA ownership on managed timeout')
    guest.nic.stuck = False
    guest.unbind()
    print('Managed networking passed for both roots and revisions, map failure, rebind and stuck TX')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('driver', type=Path)
    parser.add_argument('spi', type=Path, help='private 202611 O6 image with MnpDxe and NonCoherentIoMmuDxe')
    args = parser.parse_args()
    raw = args.driver.read_bytes()
    dma, mnp = snp.packaged(args.spi.read_bytes(), snp.DMA_GUID, STACK['MnpDxe'])
    require(snp.__version__ == '2.1.4' and sha256(mnp).hexdigest() == MNP_SHA, 'unexpected MNP or Unicorn')
    print('OrionSnp SHA256', sha256(raw).hexdigest(), 'MnpDxe SHA256', MNP_SHA)
    exercise(raw, dma, mnp)
