#!/usr/bin/env python3
"""Offline Linux test of a 202611 FD through host-compiled OP-TEE session functions.

Run with python3-unicorn, a host C compiler and the selected component sources:
  python3 scripts/ci/qualify_stmm_lifecycle.py --source OPTEE_DIR --fd BL32_AP_MM.fd

Uses the existing FF-A/NOR service model. The loader, exception transitions,
address translation and devices are modelled. This does not boot linked BL32.
"""
import argparse
import ctypes as ct
from hashlib import sha256
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from uuid import UUID

import unicorn as uc
from unicorn.arm64_const import UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.stmm_security2 import ImageChecks, key_pair, sign_update
from tests import test_optee_component as optee


BASE, IMAGE, HEAP, NS = 0x40000000, 0x200000, 900 * 4096, 0x41000000
SEC = BASE + IMAGE + HEAP
NV_START, NV_END = 0x388000, 0x400000
WAIT, REQUEST, RESPONSE = 0x8400006B, 0xC400006F, 0xC4000070
SERIAL = UUID('2f2e4469-149a-49f4-adb3-73211d8083df').bytes_le
VARIABLE = UUID('ed32d533-99e6-4209-9cc0-2d72cdd998a7').bytes_le
OWNER = UUID('b714a567-8463-447a-a745-aa195a50b4e0').bytes_le
NAME = 'OrionLifecycle\0'.encode('utf-16le')
NOT_FOUND, TOO_SMALL = 0x800000000000000E, 0x8000000000000005
DEVICE_ERROR, SECURITY_VIOLATION = 0x8000000000000007, 0x800000000000001A
GLOBAL = UUID('8be4df61-93ca-11d2-aa0d-00e098032b8c').bytes_le
ENABLE_GUID = UUID('f0a30bc7-af08-4556-99c4-001009c93a44').bytes_le
PK = 'PK\0'.encode('utf-16le')


def handoff(fixture):
    # Same synthetic CIX geometry as the retained offline service tests.
    code = r'''
#include <assert.h>
#include <stdio.h>
#include <sys/mman.h>
#include "stmm_hob.h"
int main(void)
{
    struct stmm_flash_nvram_storage_info flash = {
        0x388000, 0x3b0000, 0x3d8000, 0x28000, 0x28000, 0x28000
    };
    struct stmm_ffa_mem mem = {
        .sp_addr=0x40000000, .sp_size=0x588000,
        .image_addr=0x40000000, .image_region_size=0x200000,
        .heap_addr=0x40200000, .heap_size=900*4096,
        .sec_buf_addr=0x40584000, .sec_buf_size=4*4096,
        .ns_comm_buf_addr=0x41000000, .ns_comm_buf_size=20*4096
    };
    struct stmm_ffa_init_regs regs = {0};
    void *p = mmap((void *)mem.sec_buf_addr, mem.sec_buf_size, PROT_READ|PROT_WRITE,
                   MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
    assert(p == (void *)mem.sec_buf_addr);
    assert(stmm_ffa_init(&mem, &flash, &regs) == TEE_SUCCESS && regs.a0 == mem.sec_buf_addr);
    assert(fwrite(p, 1, mem.sec_buf_size, stdout) == mem.sec_buf_size);
    return 0;
}
'''
    data = fixture.compile_run(code, stdout=subprocess.PIPE, **fixture.hob_fixture()).stdout
    assert sha256(data).hexdigest() == '2dac892c989b646af0547ae19bbfd16e54c8aff285d68c16df6fd07969834e8b'
    return data


class Payload:
    """A fresh partition and controller per cold start. Only synthetic NV bytes survive."""

    response_endpoint = 0x10002

    def __init__(self, fd, hob, nv):
        assert len(nv) == NV_END - NV_START
        self.nv = bytearray(nv)
        self.write_enabled = False
        self.cpu = u = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        u.mem_map(BASE, IMAGE, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
        assert 0 < len(hob) <= 16384
        u.mem_map(BASE + IMAGE, HEAP + 16384, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
        u.mem_map(NS, 20 * 4096, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
        u.mem_write(BASE, fd)
        u.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
        u.hook_add(uc.UC_HOOK_INTR, self.svc)
        self.boot(hob)

    def boot(self, hob):
        self.cpu.mem_write(SEC, hob)
        self.resume(BASE, [SEC])
        assert self.event == [WAIT, 0, 0, 0, 0, 0, 0, 0], self.event

    def resume(self, pc, args):
        self.event = None
        self.set_args(*args)
        self.cpu.emu_start(pc, 0, count=50_000_000)
        assert self.event is not None, f'no completion at {self.cpu.reg_read(UC_ARM64_REG_PC):#x}'

    def set_args(self, *values):
        for i, value in enumerate(values):
            self.cpu.reg_write(UC_ARM64_REG_X0 + i, value)

    def svc(self, u, interrupt, _):
        args = [u.reg_read(UC_ARM64_REG_X0 + i) for i in range(8)]
        fid, endpoint, arg, flags, address, buffer = args[:6]
        if fid in (WAIT, RESPONSE):
            self.event = args
            u.emu_stop()
        elif fid == 0x84000063:  # FFA_VERSION
            self.set_args(0x10002)
        elif fid == 0x84000064:  # FFA_FEATURES, unsupported
            self.set_args(0x84000060, 0, -1, 0, 0, 0, 0, 0)
        elif fid == 0x84000069:  # FFA_ID_GET
            self.set_args(0x84000061, 0, 1, 0, 0, 0, 0, 0)
        elif fid == 0xC4000089:  # FFA_MEM_PERM_SET
            assert endpoint % 4096 == 0 and arg and flags in (3, 5, 7)
            assert BASE <= endpoint < endpoint + arg * 4096 <= SEC + 16384
            prot = uc.UC_PROT_READ
            if flags & 3 == 1:
                prot |= uc.UC_PROT_WRITE
            if not flags & 4:
                prot |= uc.UC_PROT_EXEC
            u.mem_protect(endpoint, arg * 4096, prot)
            self.set_args(0x84000061, 0, 0, 0, 0, 0, 0, 0)
        elif fid == REQUEST:
            dst = endpoint & 0xffff
            if dst == 100:
                assert 0 < buffer <= 4097
                u.mem_read(address, buffer)
            elif dst == 101:
                self.nor(arg & 255, arg >> 32, buffer & 0xffffffff, buffer >> 32)
            else:
                raise AssertionError(f'unexpected service {dst}')
            self.set_args(RESPONSE, (dst << 16) | (endpoint >> 16), 0, 0, 0, 0, 0, 0)
        else:
            raise AssertionError((interrupt, [hex(n) for n in args]))

    def nor(self, command, address, ptr, size):
        if command == 0x9F:
            assert size == 3
            self.cpu.mem_write(ptr, bytes.fromhex('ef4017'))
        elif command in (0x06, 0x04):
            self.write_enabled = command == 0x06
        elif command == 0x05:
            assert size == 1
            self.cpu.mem_write(ptr, bytes([2 if self.write_enabled else 0]))
        else:
            assert command in (0x03, 0x02, 0x20), hex(command)
            if command == 0x20:
                assert address % 4096 == 0 and size == 0
                size = 4096
            assert NV_START <= address < address + size <= NV_END
            region = slice(address - NV_START, address + size - NV_START)
            if command == 0x03:
                self.cpu.mem_write(ptr, bytes(self.nv[region]))
                return
            assert self.write_enabled
            self.write_enabled = False
            if command == 0x20:
                self.nv[region] = b'\xff' * size
            else:
                data = self.cpu.mem_read(ptr, size)
                self.nv[region] = bytes(a & b for a, b in zip(self.nv[region], data))

    def dispatch(self, regs, shared):
        # The host and emulated partition have different addresses for this buffer.
        args = regs[:8]
        size = args[4]
        assert args == [REQUEST, 0x20001, 0, shared, size, 0, 0, 0]
        args[3] = NS
        self.cpu.mem_write(NS, ct.string_at(shared, size))
        self.resume(self.cpu.reg_read(UC_ARM64_REG_PC), args)
        assert self.event == [RESPONSE, self.response_endpoint, 0, 0xC4000061, 0, 0, 0, 0], self.event
        ct.memmove(shared, bytes(self.cpu.mem_read(NS, size)), size)
        for i, value in enumerate(self.event):
            regs[i] = value


class Sessions:
    """Run the same C manager fixture as the host regression with real FD responses."""

    def __init__(self, library, payload):
        self.lib = ct.CDLL(str(library))
        self.lib.communicate.argtypes = [ct.c_void_p, ct.c_uint]
        self.lib.communicate.restype = ct.c_uint32
        self.lib.open_partition.restype = self.lib.close_partition.restype = None
        self.lib.open_partition.argtypes = self.lib.close_partition.argtypes = []
        self.error = None

        @ct.CFUNCTYPE(None, ct.POINTER(ct.c_uint64), ct.c_void_p)
        def enter(regs, shared):
            # ctypes cannot propagate a Python exception through C.
            try:
                payload.dispatch(regs, shared)
            except BaseException as exc:
                self.error = exc

        self.enter = enter
        ct.c_void_p.in_dll(self.lib, 'enter_payload').value = ct.cast(enter, ct.c_void_p).value

    def __enter__(self):
        self.lib.open_partition()
        return self

    def __exit__(self, *_):
        self.lib.close_partition()

    def request(self, guid, function, data, expected=0):
        header = guid + struct.pack('<QQ', 16 + len(data), function)
        packet = header + b'\xff' * 8 + data
        buf = ct.create_string_buffer(packet, len(packet))
        result = self.lib.communicate(buf, len(packet))
        if self.error:
            raise self.error
        assert result == 0 and buf.raw[:32] == header
        status, = struct.unpack_from('<Q', buf.raw, 32)
        assert status == expected, (function, hex(status), hex(expected))
        return buf.raw[40:]

    def serial(self):
        assert self.request(SERIAL, 2, bytes(8)) == struct.pack('<Q', 4096)

    def get(self, value, *, owner=OWNER, name=NAME, attributes=7):
        size = 32 if value is None else len(value)
        header = owner + struct.pack('<QQI', size, len(name), 0) + name
        result = self.request(VARIABLE, 1, header + bytes(size), NOT_FOUND if value is None else 0)
        if value is not None:
            assert result == owner + struct.pack('<QQI', size, len(name), attributes) + name + value, name
            return result[len(header):]

    def set(self, value, expected=0, *, owner=OWNER, name=NAME, attributes=7):
        header = owner + struct.pack('<QQI', len(value), len(name), attributes) + name
        self.request(VARIABLE, 3, header + value, expected)


class ProgramFault(Payload):
    """Model successful transport and WIP clear for an ignored program command."""

    drop = None
    trace = None

    def observe(self, drop=None):
        self.drop = drop
        self.trace = []

    def nor(self, command, address, ptr, size):
        if self.trace is not None and command in (0x02, 0x20):
            assert self.drop is None or len(self.trace) < self.drop, "mutation after an ignored program"
            assert command == 0x02 and self.write_enabled and NV_START <= address < address + size <= NV_END
            data = bytes(self.cpu.mem_read(ptr, size))
            self.trace.append((address, data))
            if len(self.trace) == self.drop:
                old = self.nv[address - NV_START:address - NV_START + size]
                assert any(a & b != a for a, b in zip(old, data)), "no observable program"
                self.write_enabled = False
                return
        super().nor(command, address, ptr, size)


class VendorControl(ProgramFault):
    """Original O6 1.3.3 vendor partition with the OP-TEE FF-A 1.0 handoff."""

    response_endpoint = 0

    def __init__(self, fd, nv):
        assert sha256(fd).hexdigest() == 'bcf541629e956efe8e8f06738314b5b43fcca32340ab3afc62d8723f39e380a1'
        # Legacy stmm_sp.c places a four-page stack between heap and boot records.
        top = SEC + 16384
        info = struct.pack('<BBHI12QIIQ', 7, 1, 120, 0, BASE, top + 16384, BASE, SEC,
                           BASE + IMAGE, NS, top, IMAGE, 16384, HEAP, 20 * 4096, 16384, 6, 1, top + 120)
        mp = struct.pack('<QII', 0, 0, 1)
        flash = struct.pack('<3Q3I4x', NV_START, 0x3b0000, 0x3d8000, 0x28000, 0x28000, 0x28000)
        super().__init__(fd, info + mp + flash, nv)

    def boot(self, records):
        top = SEC + 16384
        self.cpu.mem_map(top, 16384, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
        self.cpu.mem_write(top, records)
        self.cpu.reg_write(UC_ARM64_REG_SP, top)
        self.resume(BASE, [top, len(records)])
        assert self.event == [RESPONSE, 0, 0, 0xC4000061, 0, 0, 0, 0], self.event

    def nor(self, command, address, ptr, size):
        super().nor(command, address, ptr, size)
        # Observe the vendor's subsequent writes after ignoring exactly one
        # command. Source-service tests still require an immediate stop.
        if self.drop is not None and len(self.trace) == self.drop:
            self.drop = None

    def svc(self, u, interrupt, context):
        fid, endpoint, _, action, addr, pages, perm = [u.reg_read(UC_ARM64_REG_X0 + i) for i in range(7)]
        if fid == 0x84000063:
            assert endpoint == 0x10000
            self.set_args(0x10000)
        elif fid == REQUEST and endpoint == 3:  # legacy memory manager
            assert BASE <= addr < SEC + 32768 and addr % 4096 == 0
            if action == 0xc4000064:
                # OP-TEE sp_svc_get_mem_attr reports RO for any user-readable page.
                assert any(a <= addr <= b and p & uc.UC_PROT_READ for a, b, p in u.mem_regions())
                result = 3
            else:
                assert action == 0xc4000065 and perm in (3, 5, 7)
                assert pages and addr + 4096 * pages <= SEC + 32768
                prot = uc.UC_PROT_READ | {3: uc.UC_PROT_EXEC, 5: uc.UC_PROT_WRITE, 7: 0}[perm]
                u.mem_protect(addr, 4096 * pages, prot)
                result = 0
            self.set_args(RESPONSE, 3 << 16, 0, result, 0, 0, 0, 0)
        else:
            assert fid in (REQUEST, RESPONSE)
            super().svc(u, interrupt, context)


def program_errors(fresh, fd, hob, nv, original, updated):
    """Restart from the same committed value, then interrupt each update program."""
    seed = Payload(fd, hob, nv)
    with fresh(seed, "seed") as client:
        client.set(original)
        client.get(original)
    before = bytes(seed.nv)
    control = ProgramFault(fd, hob, before)
    with fresh(control, "control") as client:
        control.observe()
        client.set(updated)
        client.get(updated)
    # EDK2 marks the original in transition, writes the replacement,
    # commits VAR_ADDED and only then retires the original header.
    trace = control.trace
    assert len(trace) >= 4
    assert trace[0][1] == b"\x3e" and trace[-1] == (trace[0][0], b"\x3c")
    assert trace[-2] == (trace[1][0] + 2, b"\x3f")
    for index in range(1, len(trace) + 1):
        fault = ProgramFault(fd, hob, before)
        with fresh(fault, f"drop-{index}") as client:
            fault.observe(index)
            client.set(updated, expected=DEVICE_ERROR)
            assert fault.trace == trace[:index]
        restored = Payload(fd, hob, bytes(fault.nv))
        with fresh(restored, f"restart-{index}") as client:
            # EFI_DEVICE_ERROR also covers failure to retire the prior
            # header after the replacement is already durable.
            client.get(updated if index == len(trace) else original)
    return len(trace)


def pk_fixtures(root):
    key, cert, pk = key_pair(root, "PK")
    return pk, sign_update(root, key, cert, "PK", pk), sign_update(root, key, cert, "PK", b"", 1)


def pk_errors(root, fresh, fd, hob, nv, images=None, vendor=None):
    """Check the PK commit boundary independently of the SecureBootEnable update."""
    pk, enrol, delete = pk_fixtures(root)
    other, _, wrong_signer = pk_fixtures(root)
    assert pk and pk != other
    tampered = delete[:-1] + bytes([delete[-1] ^ 1])
    target = dict(owner=GLOBAL, name=PK, attributes=0x27)

    def check(client, enrolled, flag, *, revoke=True):
        client.get(pk if enrolled else None, **target)
        client.get(bytes([not enrolled]), owner=GLOBAL, name='SetupMode\0'.encode('utf-16le'), attributes=6)
        secure_boot = 'SecureBoot\0'.encode('utf-16le')
        mode = client.get(bytes([enrolled]), owner=GLOBAL, name=secure_boot, attributes=6)
        client.get(b'\1' if flag else None, owner=ENABLE_GUID,
                   name='SecureBootEnable\0'.encode('utf-16le'), attributes=3)

        if images:
            images.check(client, GLOBAL, secure_boot, mode, revoke=revoke)

    def verify(client, payload, enrolled, flag):
        check(client, enrolled, flag)
        if enrolled:
            payload.observe()
            for invalid in (enrol, tampered, wrong_signer):
                client.set(invalid, expected=SECURITY_VIOLATION, **target)
            assert not payload.trace, "rejected PK request modified NOR"
            check(client, enrolled, flag)

    def restart(image, name, enrolled, flag):
        restored = ProgramFault(fd, hob, image)
        with fresh(restored, name) as client:
            verify(client, restored, enrolled, flag)
        if vendor is not None:
            # Start from the exact interrupted bytes, before either implementation
            # has repaired or reclaimed the store.
            comparison = VendorControl(vendor, image)
            with fresh(comparison, name + '-vendor') as client:
                verify(client, comparison, enrolled, flag)
        return bytes(restored.nv)

    def vendor_controls(action, update, before, adding):
        control = VendorControl(vendor, before)
        with fresh(control, action + '-vendor') as client:
            check(client, not adding, not adding)
            control.observe()
            client.set(update, **target)
            trace = control.trace
            verify(client, control, adding, adding)
        restored = VendorControl(vendor, bytes(control.nv))
        with fresh(restored, action + '-vendor-cold') as client:
            verify(client, restored, adding, adding)

        # Negative control on the pinned original service only. Drop the
        # PK state byte, leaving all SecureBootEnable writes untouched.
        if adding:
            index = trace.index((trace[0][0] + 2, b'\x3f')) + 1
        else:
            assert trace[0][1] == b'\x3d'
            index = 1
        ignored = VendorControl(vendor, before)
        with fresh(ignored, action + '-vendor-drop') as client:
            ignored.observe(index)
            client.set(update, **target)  # unexpected EFI_SUCCESS
            assert ignored.trace == trace and index < len(trace)
            verify(client, ignored, adding, adding)
        restored = VendorControl(vendor, bytes(ignored.nv))
        with fresh(restored, action + '-vendor-drop-cold') as client:
            verify(client, restored, not adding, True)
        print(f"KNOWN FAILURE vendor PK {action} returned EFI_SUCCESS after ignored PK state write, "
              f"SecureBoot {int(adding)} immediately and {int(not adding)} after cold start")

    if images:
        # Prove that the revoked signature is otherwise accepted by this verifier.
        before_dbx = Payload(fd, hob, nv)
        with fresh(before_dbx, "before-dbx") as client:
            images.seed(client, revoke=False)
            client.set(enrol, **target)
            check(client, True, True, revoke=False)
        seed = Payload(fd, hob, nv)
        with fresh(seed, "seed-db") as client:
            images.seed(client)
        nv = bytes(seed.nv)
    results = []
    for action, update in (("enrol", enrol), ("delete", delete)):
        adding = action == "enrol"
        if vendor is not None:
            vendor_controls(action, update, nv, adding)
        control = ProgramFault(fd, hob, nv)
        with fresh(control, action) as client:
            check(client, not adding, not adding)
            control.observe()
            client.set(update, **target)
            trace = control.trace
            verify(client, control, adding, adding)
        if adding:
            # Locate both VAR_ADDED writes without relying on a fixed certificate
            # length, number of page boundaries or flash offsets.
            pk_state = trace[0][0] + 2
            commit = trace.index((pk_state, b'\x3f')) + 1
            assert 1 < commit < len(trace) - 1
            enable_state = trace[commit][0] + 2
            assert trace[-1] == (enable_state, b'\x3f')
        else:
            assert trace == [(pk_state, b'\x3d'), (enable_state, b'\x3d')]
            commit = 1
        after = restart(bytes(control.nv), action + "-cold", adding, adding)
        for index in range(1, len(trace) + 1):
            fault = ProgramFault(fd, hob, nv)
            name = f"{action}-{index}"
            enrolled = adding if index > commit else not adding
            with fresh(fault, name) as client:
                fault.observe(index)
                client.set(update, expected=DEVICE_ERROR, **target)
                assert fault.trace == trace[:index]
                verify(client, fault, enrolled, not adding)
            # An enrolled PK regenerates a missing policy flag at cold init.
            # After a failed flag deletion, SetupMode ignores the retained flag.
            restart(bytes(fault.nv), name + "-cold", enrolled, enrolled or not adding)
        results.append((len(trace), len(trace) - commit))
        nv = after
    return results


def exercise(source, fd, *, faults=False, pk_faults=False, firmware=None, vendor=None):
    optee.SOURCE = source.resolve()
    fixture = optee.ComponentTests()
    hob = handoff(fixture)
    nv = b'\xff' * (NV_END - NV_START)
    original, updated = b'first variable', b'reopened variable\0\xff'
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        code = root / 'manager.c'
        code.write_text(fixture.normal_session_fixture())
        library = root / 'manager.so'
        subprocess.run(['cc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror',
                        '-fsanitize=undefined', '-fno-sanitize-recover=undefined',
                        '-shared', '-fPIC', '-DEMULATED_PAYLOAD', *fixture.session_flags(),
                        str(code), '-o', str(library)], check=True)

        def fresh(payload, name):
            # A separate library instance resets all C static state, including keep-alive.
            instance = root / f"{name}.so"
            shutil.copyfile(library, instance)
            return Sessions(instance, payload)

        if faults:
            return program_errors(fresh, fd, hob, nv, original, updated)
        if pk_faults:
            images = ImageChecks(root, firmware) if firmware is not None else None
            result = pk_errors(root, fresh, fd, hob, nv, images, vendor)
            if vendor is not None:
                print(f"PASS vendor fault-free PK updates and cold import of source stores {sha256(vendor).hexdigest()}")
            if images:
                print(f"PASS {images.count} fixed-media Security2 decisions, "
                      f"SecurityStubDxe {sha256(images.driver).hexdigest()}")
            return result
        for boot in range(3):
            payload = Payload(fd, hob, nv)
            sessions = fresh(payload, f'manager-{boot}')
            with sessions as client:
                client.serial()
                if boot == 0:
                    client.get(None)
                    client.set(original)
                    client.get(original)
                elif boot == 1:
                    client.get(updated)
                    client.set(b'')
                else:
                    client.get(None)
            with sessions as client:
                if boot == 0:
                    short = OWNER + struct.pack('<QQI', 1, len(NAME), 0) + NAME + b'\0'
                    result = client.request(VARIABLE, 1, short, TOO_SMALL)
                    assert struct.unpack_from('<Q', result, 16)[0] == len(original)
                    client.get(original)
                    client.set(updated)
                    client.get(updated)
                else:
                    client.get(None)
                client.serial()
            nv = bytes(payload.nv)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required for lifecycle checks')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--fd', required=True, type=Path)
    errors = parser.add_mutually_exclusive_group()
    errors.add_argument('--program-errors', action='store_true',
                        help='exercise source-service readback failures during a variable update')
    errors.add_argument('--pk-errors', action='store_true',
                        help='check authenticated test PK changes across dropped programs and cold starts')
    parser.add_argument('--verify-images', type=Path, metavar='SPI_IMAGE',
                        help='run packaged Security2 on signed and unsigned test files at each PK check')
    parser.add_argument('--vendor-control-fd', type=Path,
                        help='compare the retained O6 1.3.3 vendor FD on PK controls and cold recovery')
    args = parser.parse_args()
    if (args.verify_images or args.vendor_control_fd) and not args.pk_errors:
        parser.error('--verify-images and --vendor-control-fd require --pk-errors')
    image = args.fd.read_bytes()
    assert len(image) == IMAGE
    if args.program_errors:
        count = exercise(args.source, image, faults=True)
        print(f'PASS {sha256(image).hexdigest()} cold recovery after {count} ignored programs')
        raise SystemExit(0)
    if args.pk_errors:
        enrolment, deletion = exercise(
            args.source, image, pk_faults=True,
            firmware=args.verify_images.read_bytes() if args.verify_images else None,
            vendor=args.vendor_control_fd.read_bytes() if args.vendor_control_fd else None,
        )
        print(f'PASS {sha256(image).hexdigest()} cold PK readback, mode, replay, tamper and wrong signer. '
              f'PK changed despite EFI_DEVICE_ERROR for {enrolment[1]}/{enrolment[0]} enrolment '
              f'and {deletion[1]}/{deletion[0]} deletion program faults.')
        raise SystemExit(0)
    exercise(args.source, image)
    print(f'PASS host OP-TEE sessions / emulated FD {sha256(image).hexdigest()} '
          '(3 initialisations, 6 sessions, variable update and deletion persisted)')
