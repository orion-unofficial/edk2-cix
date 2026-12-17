#!/usr/bin/env python3
"""Run DHCP and PXE Base Code through native Orion SNP on an offline Ethernet link.

Pass the linked SNP PE and a pinned O6 202611 SPI image. The guest
executes the packaged PCI DMA methods and network protocols. The host supplies
synthetic EFI services, PCI instances, MMIO and packet responses. No packet
reaches a network. The downloaded bytes are never run.
"""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from
import sys
from uuid import UUID

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.check_orion_network_inventory import BOOT, ESSENTIAL, STACK
from experimental.rtl8126 import exercise as snp
from experimental.rtl8126.managed import (
    CHILD, LOADED, MNP, MNP_SHA, ST, STUB, TX, ManagedStack, call, require,
)
from experimental.rtl8126.pci_dma import ALLOCATE, FREE, MAP, UNMAP, PciGuest

PE = {
    "DpcDxe": "0d14e535c74ec04563cf23c294fb84ef77e661a31510b25e91d6534e5a3b6bd0",
    "ArpDxe": "e9865503bc5e1e8a96c738097012b7e02bf4668127847091d157fe4831312f57",
    "Ip4Dxe": "834d6a8b5acdc17dc41b10922b82235b86eb980a477166ddb8df142ccb3b1ac5",
    "Udp4Dxe": "0b888fb09cd90b41bf9e0c7cd29619256f32ae3dfcf390647cb62f457be442c3",
    "Dhcp4Dxe": "95be7e589e8c6818fcc17ba19ceaea7667f0c829e25155228f867b99c355a222",
    "Mtftp4Dxe": "0274535df0e04c8c72433bdff33552c2c9cfd10cf365480ac73f26d81d156bef",
    "UefiPxeBcDxe": "bf87c5d96ef45512a2fe78285e9612e1dafa5233e0af74a57e6ff7ddba77884b",
}
PXE = UUID('03c4e603-ac28-11d3-9a2d-0090273fc14d').bytes_le
DHCP_SB = UUID('9d9a39d8-bd42-4a73-a4d5-8ee94be11380').bytes_le
DHCP = UUID('8a219718-4ef5-4761-91c8-c0f04bda9e56').bytes_le
RNG = UUID('3152bca5-eade-433d-862e-c01cdc291f44').bytes_le
HII_DB = UUID('ef9fc172-a1b2-4693-b327-6d32fc416042').bytes_le
HII_STR = UUID('0fd96974-23aa-4cdc-b9cb-98d17750322a').bytes_le
CALLBACK = STUB + 0x3f0
COMPLETION = 0x330010

SERVER = bytes([192, 0, 2, 1])
LEASE = bytes([192, 0, 2, 40])
MASK = bytes.fromhex('ffffff00')
COOKIE = bytes.fromhex('63825363')
BROADCAST = b'\xff' * 4
FLOOD = b'\xff' * 6
FILE = b'probe.bin'
PAYLOAD = bytes(range(256)) * 2 + bytes(range(99))


def checksum(data):
    data += bytes(len(data) % 2)
    total = sum(unpack_from(f'>{len(data)//2}H', data))
    while total > 0xffff:
        total = (total & 65535) + (total >> 16)
    return total ^ 65535


def datagram(body, src, dst, broadcast=False):
    target = BROADCAST if broadcast else LEASE
    udp = pack('>4H', src, dst, 8 + len(body), 0) + body
    check = checksum(SERVER + target + pack('>HH', 17, len(udp)) + udp)
    ip = pack('>BBHHHBBH', 0x45, 0, 20 + len(udp), 0, 0x4000, 64, 17, 0) + SERVER + target
    eth = (FLOOD if broadcast else snp.MAC) + snp.PEER + b'\x08\0'
    return eth + ip[:10] + pack('>H', checksum(ip)) + ip[12:] + udp[:6] + pack('>H', check or 65535) + body


def parse_udp(frame, broadcast=False):
    mac, addresses = (FLOOD, bytes(4) + BROADCAST) if broadcast else (snp.PEER, LEASE + SERVER)
    require(frame[:14] == mac + snp.MAC + b'\x08\0', 'Ethernet addresses or type')
    ip = frame[14:34]
    length = unpack_from('>H', ip, 2)[0]
    require(ip[0] == 0x45 and ip[9] == 17 and ip[12:] == addresses and not checksum(ip)
            and len(frame) == max(60, length + 14) and not any(frame[length + 14:]), 'IPv4 header or padding')
    udp = frame[34:length + 14]
    src, dst, size, check = unpack_from('>4H', udp)
    require(size == len(udp) and check and not checksum(addresses + pack('>HH', 17, size) + udp), 'UDP packet')
    return src, dst, udp[8:]


def reply(xid, typ):
    body = b'\x02\x01\x06\0' + xid + bytes(8) + LEASE + SERVER + bytes(4) + snp.MAC
    body += bytes(74) + FILE.ljust(128, b'\0') + COOKIE
    body += bytes([53, 1, typ, 54, 4]) + SERVER + b'\x01\x04' + MASK + b'\x03\x04' + SERVER
    body += bytes([51, 4]) + pack('>I', 3600) + b'\xff'
    return datagram(body.ljust(300, b'\0'), 67, 68, broadcast=True)


def request(frame, typ, pxe=False):
    src, dst, body = parse_udp(frame, broadcast=True)
    require((src, dst) == (68, 67) and body[:4] == b'\x01\x01\x06\0' and body[28:34] == snp.MAC
            and body[236:240] == COOKIE, 'BOOTP header')
    opt = body[240:]
    fields = {}
    while opt and opt[0] != 255:
        if opt[0] == 0:
            opt = opt[1:]
            continue
        require(len(opt) >= 2 and len(opt) >= opt[1] + 2 and opt[0] not in fields, 'invalid DHCP option')
        fields[opt[0]] = opt[2:opt[1] + 2]
        opt = opt[opt[1] + 2:]
    require(opt and fields[53] == bytes([typ]), 'unexpected DHCP message type')
    if typ == 3:
        require(fields[50] == LEASE and fields[54] == SERVER, 'wrong address selection')
    if pxe:
        require(fields[93] == b'\0\x0b' and fields[60].startswith(b'PXEClient:Arch:00011:'), 'PXE architecture')
    return body[4:8]


class Client(ManagedStack, PciGuest):
    def __init__(self, raw, image, root):
        ids = STACK | BOOT
        dma, bus, host, mnp, *drivers = snp.packaged(
            image, snp.DMA_GUID, ESSENTIAL['PciBusDxe'], ESSENTIAL['PciHostBridgeDxe'],
            STACK['MnpDxe'], *(ids[name] for name in PE),
        )
        require(sha256(mnp).hexdigest() == MNP_SHA and snp.__version__ == '2.1.4', 'MNP or Unicorn identity')
        self.drivers = dict(zip(PE, drivers))
        self.ranges = {}
        self.handles = 0x360000
        self.notifications = []
        self.frames = []
        self.observers = {}
        self.running = {}
        self.opens = set()
        self.timers = {}
        self.variables = {}
        self.peer = None
        self.waiting_offer = False
        self.ticks = 0
        self.allocators = {}
        self.tail = False
        super().__init__(raw, dma, bus, host, root)
        self.install_mnp(mnp)

    def dispatch(self, name):
        blob = self.drivers[name]
        require(sha256(blob).hexdigest() == PE[name], f'unknown {name}')
        ix = list(PE).index(name)
        base = 0xe00000 + ix * 0x40000
        image = 0x370000 + ix * 8
        self.ranges[name] = range(base, base + len(blob))
        self.protocols[image, LOADED] = ST + 0x800
        call(self.cpu, snp.load(self.cpu, blob, base), image, ST)
        if name != 'DpcDxe':
            driver = self.protocols[image, snp.BINDID]
            self.running[name] = driver, image
            self.invoke(driver, 0, CHILD, 0)
            self.invoke(driver, 1, CHILD, 0)

    def install_dpc(self):
        # Load DpcDxe first so MNP and all subsequent layers share its real queues.
        self.tail = True
        self.dispatch('DpcDxe')
        self.ranges['MnpDxe'] = range(MNP, MNP + 0xa000)

    def bind(self):
        self.tail = False
        super().bind()

    def start(self):
        self.tail = True
        self.store(ST + 0x458, STUB + 0x340)
        self.protocols[ST, RNG] = ST + 0x1000
        self.store(ST + 0x1008, STUB + 0x348)
        self.protocols[ST, HII_DB] = ST + 0x1100
        self.protocols[ST, HII_STR] = ST + 0x1200
        for i in (0, 1):
            self.store(ST + 0x1100 + i * 8, STUB + 0x350 + i * 8)
        for i in (1, 2, 3):
            self.store(ST + 0x1200 + i * 8, STUB + 0x3a0 + i * 8)
        self.invoke(self.driver, 0, CHILD, 0)
        self.invoke(self.driver, 1, CHILD, 0)
        for name in list(PE)[1:]:
            self.dispatch(name)
        self.pxe_handle, = [handle for (handle, guid) in self.protocols if guid == PXE]
        self.pxe = self.protocols[self.pxe_handle, PXE]
        require(self.cfg[4] == 6 and len(self.nic.mappings) == 1, 'SNP DMA not active')

    def frame(self):
        require(self.nic.tx is not None, 'no transmitted frame')
        _, flags, addr = self.nic.tx
        return bytes(self.cpu.mem_read(addr, flags & 0xffff))

    def timer(self, driver, interval):
        event, = [ev for ev, timer in self.timers.items()
                  if timer == (1, interval) and self.pending[ev][2] in self.ranges[driver]]
        return event

    def tick(self, driver, interval):
        event = self.timer(driver, interval)
        _, level, fn, ctx = self.pending[event]
        self.tpl = level
        call(self.cpu, fn, event, ctx, expected=None)
        require(self.tpl == level and not self.notifications and not self.frames, 'pending callbacks')
        self.tpl = 4

    def exchange(self):
        """Drive a separate asynchronous DHCP child with the real MNP polling timer."""
        sb = self.protocols[CHILD, DHCP_SB]
        self.store(TX, 0)
        self.invoke(sb, 0, TX)
        client = self.ptr(TX)
        dhcp = self.protocols[client, DHCP]
        self.cpu.mem_write(TX, bytes(144))
        self.invoke(dhcp, 1, TX)
        self.invoke(dhcp, 2, COMPLETION)
        discover = self.frame()
        xid = request(discover, 1)
        self.nic.complete(discover)
        self.nic.deliver(reply(xid, 2))
        self.tick('MnpDxe', 100000)
        for _ in range(8):
            if self.nic.tx:
                break
            self.tick('Dhcp4Dxe', 10000000)
        packet = self.frame()
        require(request(packet, 3) == xid, 'transaction id')
        self.nic.complete(packet)
        # A well-formed ACK with another transaction ID must not bind this client.
        self.nic.deliver(reply(xid[:3] + bytes([xid[3] ^ 1]), 5))
        self.tick('MnpDxe', 100000)
        self.invoke(dhcp, 0, TX)
        require(self.cpu.mem_read(TX, 4) == pack('<I', 3) and not self.tokens, 'accepted unrelated ACK')
        self.nic.deliver(reply(xid, 5))
        self.tick('MnpDxe', 100000)
        self.invoke(dhcp, 0, TX)
        mode = self.cpu.mem_read(TX, 144)
        require(self.tokens == [COMPLETION] and mode[:4] == pack('<I', 4) and mode[80:90] == LEASE + snp.MAC
                and mode[116:132] == SERVER * 2 + MASK + pack('<I', 3600), 'DHCP lease')
        self.invoke(dhcp, 5)
        self.invoke(sb, 1, client)

    def pxe_boot(self):
        """Service the synchronous PXE Base Code calls as their TX descriptors appear."""
        self.invoke(self.pxe, 1, 0)
        self.peer = self.pxe_dhcp()
        self.invoke(self.pxe, 3, 1)
        mode = self.ptr(self.pxe + 104)
        data = self.cpu.mem_read(mode, 52 + 1472 + 236)
        ack = data[52 + 1472:]
        require(self.peer is None and data[0] and data[8:10] == b'\1\1' and data[20:24] == LEASE
                and data[36:40] == MASK and data[56:60] == ack[4:8] and ack[16:24] == LEASE + SERVER
                and ack[108:236].split(b'\0', 1)[0] == FILE, 'PXE mode or cached reply')
        self.cpu.mem_write(TX, bytes(ack[20:24]) + bytes(12) + bytes(ack[108:236]))
        self.store(TX + 144, 1024)
        # PXE Mtftp has ten AArch64 arguments. Info and DontUseBuffer are stack arguments.
        self.cpu.mem_write(STUB, bytes(16))
        self.peer = self.tftp()
        self.invoke(self.pxe, 5, 2, TX + 160, 0, TX + 144, 0, TX, TX + 16)
        require(self.peer is None and self.ptr(TX + 144) == len(PAYLOAD)
                and self.cpu.mem_read(TX + 160, len(PAYLOAD)) == PAYLOAD, 'TFTP data or final ACK')
        self.invoke(self.pxe, 2)
        require(not self.cpu.mem_read(mode, 1)[0], 'PXE still started')

    def pxe_dhcp(self):
        xid = request(self.frame(), 1, pxe=True)
        self.waiting_offer = True
        yield reply(xid, 2)
        self.waiting_offer = False
        require(request(self.frame(), 3, pxe=True) == xid, 'PXE transaction id')
        return reply(xid, 5)

    def tftp(self):
        arp = self.frame()
        require(arp[:22] == FLOOD + snp.MAC + bytes.fromhex('08060001080006040001')
                and arp[22:32] == snp.MAC + LEASE and arp[38:42] == SERVER, 'invalid ARP request')
        response = snp.MAC + snp.PEER + bytes.fromhex('08060001080006040002') + snp.PEER + SERVER + snp.MAC + LEASE
        yield response.ljust(60, b'\0')
        port, dest, rrq = parse_udp(self.frame())
        require(dest == 69 and port and rrq.startswith(b'\0\1' + FILE + b'\0octet\0'), 'TFTP read request')
        # Ignore optional windowsize. The client must ACK each default 512-byte block.
        for block, chunk in enumerate((PAYLOAD[:512], PAYLOAD[512:]), 1):
            yield datagram(pack('>HH', 3, block) + chunk, 30000, port)
            require(parse_udp(self.frame()) == (port, 30000, pack('>HH', 4, block)), 'TFTP ACK')

    def stop(self):
        for name, (driver, image) in reversed(self.running.items()):
            if name == 'UefiPxeBcDxe':
                handle = self.pxe_handle
            else:
                handle, = [k[0] for k, agent, _, attr in self.opens if agent == image and attr == 16]
            self.invoke(driver, 2, handle, 0, 0)
        self.invoke(self.driver, 2, CHILD, 0, 0)
        require(not self.opens and not self.timers and not self.notifications and not self.frames
                and self.pending.keys() == set(self.observers.values()), 'protocol or event residue')
        require(self.cfg[4] == 2 and not self.nic.tx and not self.nic.mappings and not self.dma.pages,
                'SNP DMA after MNP stop')
        self.tail = False
        self.unbind()
        self.verify(ALLOCATE, MAP, UNMAP, FREE)
        # Drivers stay loaded. Account separately for DpcDxe's free list and
        # Ip4Dxe's all-systems group, both boot-services pool, outside SNP DMA.
        dpc = [p for p in self.allocated if self.allocators[p] in self.ranges['DpcDxe']]
        require(len(dpc) == 64 and all(self.allocated[p] == 32 for p in dpc), 'DPC pool')
        group, = self.allocated.keys() - set(dpc)
        require(self.allocators[group] in self.ranges['Ip4Dxe'] and self.allocated[group] == 80
                and self.cpu.mem_read(group + 24, 4) == pack('<I', 0xe0000001)
                and self.cpu.mem_read(group + 41, 6) == bytes.fromhex('01005e000001'), 'IP4 pool')

    def resume(self, lr, status):
        """Run pending guest notifications in TPL order, including nested callbacks."""
        cpu = self.cpu
        if self.peer is not None and self.tpl == 4 and self.nic.tx:
            frame = self.frame()
            try:
                response = next(self.peer)
            except StopIteration as finished:
                response = finished.value
                self.peer = None
            self.nic.complete(frame)
            if response is not None:
                self.nic.deliver(response)
        elif self.waiting_offer and self.tpl == 4:
            # Synthetic time. Allow DHCP's own timer to close offer collection.
            self.ticks += 1
            if self.ticks % 16 == 0:
                self.notifications.append(self.timer('Dhcp4Dxe', 10000000))
        self.notifications.sort(key=lambda event: self.pending[event][1], reverse=True)
        if self.notifications and self.pending[self.notifications[0]][1] > self.tpl:
            event = self.notifications.pop(0)
            _, level, fn, ctx = self.pending[event]
            self.frames.append((lr, status, self.tpl))
            self.tpl = level
            cpu.reg_write(snp.UC_ARM64_REG_X0, event)
            cpu.reg_write(snp.UC_ARM64_REG_X0 + 1, ctx)
            cpu.reg_write(snp.UC_ARM64_REG_LR, CALLBACK)
            cpu.reg_write(snp.UC_ARM64_REG_PC, fn)
        else:
            cpu.reg_write(snp.UC_ARM64_REG_X0, status)
            cpu.reg_write(snp.UC_ARM64_REG_PC, lr)

    def var(self, name, guid):
        for length in range(0, 256, 2):
            if self.cpu.mem_read(name + length, 2) == bytes(2):
                return bytes(self.cpu.mem_read(name, length)), bytes(self.cpu.mem_read(guid, 16))
        raise ValueError('unterminated variable name')

    def strout(self, dst, size, data):
        capacity = self.ptr(size)
        self.store(size, len(data))
        if capacity < len(data):
            return snp.SMALL
        self.cpu.mem_write(dst, data)
        return 0

    def service(self, cpu, address, size, data):
        lr = cpu.reg_read(snp.UC_ARM64_REG_LR)
        if address == CALLBACK:
            pc, status, self.tpl = self.frames.pop()
            return self.resume(pc, status)
        # Some linked functions tail-call boot services with the caller's LR.
        if not (self.tail and lr in (CALLBACK, snp.DONE)) and not any(lr in r for r in self.ranges.values()):
            return super().service(cpu, address, size, data)
        args = [cpu.reg_read(snp.UC_ARM64_REG_X0 + i) for i in range(8)]
        a, b, c, d, e, f = args[:6]
        op = address - STUB
        status = 0

        def guid(ptr):
            return bytes(cpu.mem_read(ptr, 16))

        if op == 0x18:
            require(a >= self.tpl, 'TPL inversion')
            status, self.tpl = self.tpl, a
        elif op == 0x20:
            require(a <= self.tpl, 'invalid RestoreTPL')
            self.tpl = a
        elif op == 0x40:
            ptr = self.allocate(b)
            self.allocators[ptr] = lr
            self.store(c, ptr)
        elif op == 0x48:
            self.allocated.pop(a)
        elif op == 0x50:
            require(c == 0 or any(c in r for r in self.ranges.values()), 'bad event address')
            self.pending[self.next_event] = a, b, c, d
            self.store(e, self.next_event)
            self.next_event += 8
        elif op == 0x58:
            require(a in self.pending and b in (0, 1, 2), 'bad timer')
            if b:
                self.timers[a] = b, c
            else:
                self.timers.pop(a, None)
        elif op == 0x68:
            if a == COMPLETION:
                self.tokens.append(a)
            elif a not in self.notifications:
                require(self.pending[a][0] & 0x200, 'bad SignalEvent')
                self.notifications.append(a)
        elif op == 0x70:
            self.pending.pop(a)
            self.timers.pop(a, None)
            if a in self.notifications:
                self.notifications.remove(a)
        elif op == 0xa8:
            self.observers[guid(a)] = b
            self.store(c, b)
        elif op == 0x140:
            matches = [v for (_, g), v in self.protocols.items() if g == guid(a)]
            if matches:
                self.store(c, matches[0])
            else:
                status = snp.NOT_FOUND
        elif op in (0x80, 0x90, 0x148, 0x150):
            remove = op in (0x90, 0x150)
            handle = a if remove else self.ptr(a)
            if not handle:
                handle = self.handles
                self.handles += 8
                self.store(a, handle)
            if op in (0x80, 0x90):
                args = [a, b, c if remove else d, 0]
            for i in range(1, len(args), 2):
                if not args[i]:
                    break
                key = handle, guid(args[i])
                if remove:
                    require(self.protocols.pop(key) == args[i+1], 'uninstall mismatch')
                else:
                    require(key not in self.protocols, 'duplicate protocol')
                    self.protocols[key] = args[i+1]
        elif op in (0x118, 0x98):
            key = a, guid(b)
            if key not in self.protocols:
                status = snp.UNSUPPORTED
            else:
                if op == 0x118 and f in (8, 16, 48):
                    entry = key, d, e, f
                    if entry in self.opens and f == 16:
                        status = snp.ERR | 20
                    else:
                        self.opens.add(entry)
                if c:
                    self.store(c, self.protocols[key])
        elif op == 0x120:
            key = a, guid(b)
            entry, = [o for o in self.opens if o[:3] == (key, c, d)]
            self.opens.remove(entry)
        elif op == 0x128:
            key = a, guid(b)
            entries = b''.join(pack('<QQII', agent, controller, attr, 1)
                               for k, agent, controller, attr in sorted(self.opens) if k == key)
            if not entries:
                status = snp.NOT_FOUND
            else:
                ptr = self.allocate(len(entries))
                self.store(c, ptr)
                self.store(d, len(entries) // 24)
                cpu.mem_write(ptr, entries)
        elif op == 0x330:
            value = self.variables.get(self.var(a, b))
            status = self.strout(e, d, value) if value else snp.NOT_FOUND
        elif op == 0x340:
            self.variables[self.var(a, b)] = bytes(cpu.mem_read(e, d)) if d else None
        elif op == 0x348:
            require(a == ST + 0x1000 and 0 < c <= 32, 'RNG')
            cpu.mem_write(d, bytes(range(1, c+1)))
        elif op == 0x350:
            self.store(d, 0x991100)
        elif op == 0x358:
            require(a == ST + 0x1100 and b == 0x991100, 'HII removal')
        elif op == 0x3a8:
            status = self.strout(e, f, 'Network\0'.encode('utf-16le'))
        elif op == 0x3b0:
            require(a == ST + 0x1200, 'HII string')
        elif op == 0x3b8:
            status = self.strout(c, d, b'en-US\0')
        else:
            raise ValueError(f'unknown EFI service {op:#x} from {lr:#x}')
        self.resume(lr, status)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('driver', type=Path)
    parser.add_argument('spi', type=Path)
    args = parser.parse_args()
    raw = args.driver.read_bytes()
    spi = args.spi.read_bytes()
    print('OrionSnp SHA256', sha256(raw).hexdigest(), 'SPI SHA256', sha256(spi).hexdigest())
    for root, rev in zip((3, 4), snp.REVISIONS, strict=True):
        client = Client(raw, spi, root)
        client.start()
        client.exchange()
        client.pxe_boot()
        client.stop()
        print(f'PCI{root} {rev:#x} DHCP4, unrelated ACK rejection, PXE IPv4 DHCP, ARP, TFTP and teardown passed')
    print('Emulated network. Loaded DPC pool and one Ip4Dxe IGMP record remain outside SNP DMA.')
