"""Run the packaged AArch64 Security2 verifier against offline StandaloneMM readbacks."""

from hashlib import sha256
import struct
import subprocess
from uuid import UUID

import unicorn as uc
from unicorn.arm64_const import (UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                 UC_ARM64_REG_SP, UC_ARM64_REG_X0)

DB = UUID('d719b2cb-3d3a-4596-a3bc-dad00e67656f').bytes_le
BLOCK_IO = '964e5b21-6459-11d2-8e39-00a0c969723b'
SECURITY2 = '94ab2f58-1438-4ef1-9152-18941a3a0e68'
END_OF_DXE = '02ce967a-dd7e-4ffc-9ee7-810cf0470880'
DENIED = 0x800000000000000F
NOT_FOUND = 0x800000000000000E
TOO_SMALL = 0x8000000000000005


def key_pair(root, subject):
    """Keep private test keys in memory and pass them to signers through pipes."""
    cert, esl = root / 'test.crt', root / 'test.esl'
    key = subprocess.check_output([
        'openssl', 'req', '-batch', '-x509', '-newkey', 'rsa:2048', '-sha256', '-nodes',
        '-subj', f'/CN=Orion disposable {subject}/', '-keyout', '/dev/stdout', '-out', cert,
    ], stderr=subprocess.PIPE)
    subprocess.run(['cert-to-efi-sig-list', cert, esl], check=True)
    return key, cert, esl.read_bytes()


def sign_update(root, key, cert, name, value, second=0):
    esl, auth = root / 'test.esl', root / 'test.auth'
    esl.write_bytes(value)
    subprocess.run([
        'sign-efi-sig-list', '-t', f'2026-01-01 00:00:{second:02}', '-k', '/dev/stdin',
        '-c', cert, name, esl, auth,
    ], input=key, stdout=subprocess.DEVNULL, check=True)
    return auth.read_bytes()


def packaged(image):
    from ci import check_orion_network_inventory as inventory

    volume = inventory.main_volume(inventory.bl33_payload(image))

    def executable(guid):
        body, = [data for g, _, data in inventory.files(volume) if g == guid]
        pe, = [data for kind, data in inventory.sections(body) if kind == 0x10]
        inventory.arm64_executable(pe, guid)
        return pe

    # O6 202611 Radxa 1.2.4 and 1.3.3, including the linked verification policy.
    # Use the unmodified SnpDxe PE as sample data. Never execute the sample.
    driver = executable('f80697e9-7fd6-4665-8646-88e33ef71dfc')
    sample = executable(inventory.KNOWN['SnpDxe'])
    assert sha256(driver).hexdigest() in {
        'a351638889d5f8babb24a9d26792b4e3fc32481102d7af6c9ecb1930f578c9af',
        '57d6adee7c694ac44ca6255cb725ffd36cc3bddf98b6d734a5e1b44dd769de4d',
    }, 'unreviewed SecurityStubDxe'
    assert sha256(sample).hexdigest() == '95f8711fbf860d7c26233e6f957aee128e30cd22845e55d5dfb6a5c0fe46e4de'
    return driver, sample


def load(cpu, driver, base):
    """The two admitted PE32+ images have a zero base and file offsets equal to RVAs."""
    pe, = struct.unpack_from('<I', driver, 60)
    entry, = struct.unpack_from('<I', driver, pe + 40)
    assert struct.unpack_from('<Q', driver, pe + 48) == (0,)
    cpu.mem_map(base, len(driver))
    cpu.mem_write(base, driver)
    pos, length = struct.unpack_from('<II', driver, pe + 24 + 112 + 5 * 8)
    end = pos + length
    while pos < end:
        page, size = struct.unpack_from('<II', driver, pos)
        assert 8 <= size <= end - pos
        for reloc in struct.unpack_from(f'<{(size - 8) // 2}H', driver, pos + 8):
            if reloc:
                assert reloc >> 12 == 10  # DIR64
                addr = page + (reloc & 4095)
                value, = struct.unpack_from('<Q', driver, addr)
                cpu.mem_write(base + addr, struct.pack('<Q', base + value))
        pos += size
    return base + entry


def authenticate(driver, image, variables):
    """Invoke Security2.FileAuthentication after EndOfDxe on a fixed-media file."""
    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
    cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
    entry = load(cpu, driver, 0x800000)
    system, boot, runtime, stub, done = 0x100000, 0x101000, 0x102000, 0x103000, 0x104000
    block, media, path, pcd, sample = 0x105000, 0x106000, 0x107000, 0x109000, 0x110000
    stack = heap = 0x200000
    cpu.mem_map(system, 0x600000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_protect(stub, 8192, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
    cpu.mem_map(0x40d0000, 4096)  # simulated PL011
    cpu.mem_write(0x40d0018, b'\x90')
    protocol = end_of_dxe = None
    reads = set()

    def store(addr, value):
        cpu.mem_write(addr, struct.pack('<Q', value))

    def ptr(addr):
        return struct.unpack('<Q', cpu.mem_read(addr, 8))[0]

    def guid(addr):
        return str(UUID(bytes_le=bytes(cpu.mem_read(addr, 16))))

    store(system + 0x60, boot)
    store(system + 0x58, runtime)
    for offset in range(0, 0x180, 8):
        store(boot + offset, stub + offset)
        store(runtime + offset, stub + 0x200 + offset)
    store(block + 8, media)
    cpu.mem_write(media + 5, b'\x01')  # present, non-removable
    filename = '\\EFI\\BOOT\\BOOTAA64.EFI\0'.encode('utf-16le')
    cpu.mem_write(path, struct.pack('<BBH', 4, 4, len(filename) + 4) + filename + b'\x7f\xff\x04\0')
    assert sample + len(image) < stack
    cpu.mem_write(sample, image)

    def service(u, pc, _size, _):
        nonlocal heap, protocol, end_of_dxe
        a, b, c, d, e, f = [u.reg_read(UC_ARM64_REG_X0 + i) for i in range(6)]
        op, status = pc - stub, 0
        if op == 0x40:  # AllocatePool
            store(c, heap)
            heap += (b + 15) & ~15
            assert heap < 0x700000
        elif op == 0x48:
            assert stack <= a < heap
        elif op == 0x148:  # InstallMultipleProtocolInterfaces
            if guid(b) == SECURITY2:
                assert not protocol
                protocol = c
            store(a, 0x180000)
        elif op == 0x140:  # LocateProtocol, no measurement or reporting services
            if guid(a) == '13a3f0f6-264a-3ef0-f2e0-dec512342f34':
                store(c, pcd)
                store(pcd + 0x30, stub + 0x330)
            else:
                status = NOT_FOUND
        elif op == 0x330:
            assert guid(a) == 'cf1b0cf3-88c3-7dbe-f86d-b16d4f068fed' and b == 0x161
            status = 1  # PcdMailbox0Initialized
        elif op == 0x50:  # CreateEvent
            store(e, 0x10a100)
        elif op in (0xa8, 0x68):  # notify registrations for absent protocols
            pass
        elif op == 0x170:  # CreateEventEx
            assert guid(e) == END_OF_DXE and not end_of_dxe
            store(f, 0x10c000)
            end_of_dxe = (c, 0x10c000, d)
        elif op == 0xb8:  # LocateDevicePath
            if guid(a) == BLOCK_IO:
                store(c, 0x10b000)
            else:
                status = NOT_FOUND
        elif op == 0x118:  # OpenProtocol
            assert a == 0x10b000 and guid(b) == BLOCK_IO
            store(c, block)
        elif op == 0x248:  # GetVariable using checked readbacks from this exact FD state
            name, = [n for n in variables if u.mem_read(a, len(n)) == n]
            owner, attributes, data = variables[name]
            assert u.mem_read(b, 16) == owner
            reads.add(name)
            if data is None:
                status = NOT_FOUND
            else:
                size = ptr(d)
                store(d, len(data))
                if c:
                    u.mem_write(c, struct.pack('<I', attributes))
                if size < len(data):
                    status = TOO_SMALL
                else:
                    assert e
                    u.mem_write(e, data)
        elif op == 0xc0:  # InstallConfigurationTable for a denied image
            assert u.mem_read(a, 16) == DB
        else:
            raise AssertionError(f'unexpected DXE service {op:#x}')
        u.reg_write(UC_ARM64_REG_X0, status)
        u.reg_write(UC_ARM64_REG_PC, u.reg_read(UC_ARM64_REG_LR))

    cpu.hook_add(uc.UC_HOOK_CODE, service, begin=stub, end=stub + 0x3ff)

    def call(pc, *args):
        cpu.reg_write(UC_ARM64_REG_SP, stack)
        cpu.reg_write(UC_ARM64_REG_LR, done)
        for i, arg in enumerate(args):
            cpu.reg_write(UC_ARM64_REG_X0 + i, arg)
        cpu.emu_start(pc, done, count=100_000_000)
        assert cpu.reg_read(UC_ARM64_REG_PC) == done, 'Security2 did not return'
        return cpu.reg_read(UC_ARM64_REG_X0)

    assert call(entry, 0x10a000, system) == 0 and protocol and end_of_dxe
    call(*end_of_dxe)
    decision = call(ptr(protocol), protocol, path, sample, len(image), 1)
    return decision, reads


class ImageChecks:
    def __init__(self, root, firmware):
        self.driver, sample = packaged(firmware)
        self.count = 0
        self.images = {'unsigned': sample}
        unsigned, signed = root / 'unsigned.efi', root / 'signed.efi'
        unsigned.write_bytes(sample)
        lists = {}
        for label in ('authorised', 'unauthorised', 'revoked'):
            key, cert, lists[label] = key_pair(root, label)
            subprocess.run(['sbsign', '--key', '/dev/stdin', '--cert', cert, '--output', signed, unsigned],
                           input=key, check=True, stderr=subprocess.PIPE)
            subprocess.run(['sbverify', '--cert', cert, signed], check=True, stdout=subprocess.DEVNULL)
            self.images[label] = signed.read_bytes()
        # The revoked signer must otherwise be trusted. All four PEs have the same image hash.
        key, cert, _ = key_pair(root, "database")
        self.db = {}
        for name, value in (('db', lists['authorised'] + lists['revoked']), ('dbx', lists['revoked'])):
            update = sign_update(root, key, cert, name, value)
            self.db[(name + '\0').encode('utf-16le')] = (value, update)

    def seed(self, client, *, revoke=True):
        for name, (_, update) in self.db.items():
            if revoke or name != 'dbx\0'.encode('utf-16le'):
                client.set(update, name=name, owner=DB, attributes=0x27)

    def check(self, client, owner, name, secure_boot, *, revoke=True):
        variables = {name: (owner, 6, secure_boot)}
        for db, (value, _) in self.db.items():
            if not revoke and db == 'dbx\0'.encode('utf-16le'):
                value = None
            variables[db] = (DB, 0x27, client.get(value, owner=DB, name=db, attributes=0x27))
        for label, image in self.images.items():
            decision, reads = authenticate(self.driver, image, variables)
            enabled = secure_boot == b'\1'
            trusted = label == 'authorised' or (label == 'revoked' and not revoke)
            expected = DENIED if enabled and not trusted else 0
            assert decision == expected, (label, secure_boot, hex(decision))
            assert name in reads
            if enabled:
                assert 'dbx\0'.encode('utf-16le') in reads
                if label == 'authorised':
                    assert reads == variables.keys()
            self.count += 1
