# SPDX-License-Identifier: BSD-3-Clause
"""Exercise Cortex-A720 3699561 through the linked C and assembly helpers.

Build in a disposable Sky1 OP-TEE test directory, adding these make arguments:
  CTX_INCLUDE_EL2_REGS=1 'LDFLAGS+=-u cm_el2_sysregs_context_save -u cm_el2_sysregs_context_restore'
Run with the dependencies of resume.py:
  python3 plat/cix/sky1/tests/vmcr.py build/sky1/release
This is a link fixture only. Never package the EL2 test configuration.
"""
import itertools
import struct
import sys
from pathlib import Path

from resume import END, FP, PC, SP, X0, Linked, run


def exercise(image, midr, affected, owner, initial_ns, sel2=True):
    # Model the non-RME per-CPU context pointers and EL3 system registers.
    tls, secure, normal = END - 0x5000, END - 0x4000, END - 0x3000
    original = 0x5000005a0 | (int(sel2) << 18) | initial_ns
    selected = (original & ~1) | owner if affected else original
    system = {'midr_el1': midr, 'scr_el3': original, 'tpidr_el3': tls}
    saved, restored, trace = {}, {}, []
    vmcr = 'ich_vmcr_el2'

    def step(u, pc, size, _):
        op, *args = image.asm[pc]
        if pc == image.symbol['el2_sysregs_context_' + action]:
            assert u.reg_read(X0 + 1) & 0xffffffff == owner
            regs = u.reg_read(X0)
            assert 0 <= regs - (secure, normal)[owner] < 0x800
            trace.append('entry')
        if op == 'isb':
            trace.append('isb')
        if op not in ('mrs', 'msr'):
            return
        read = op == 'mrs'
        reg, name = args[0].split(', ')[::1 if read else -1]
        x = X0 + int(reg[1:])
        if name in system:
            if read:
                u.reg_write(x, system[name])
            else:
                assert name == 'scr_el3'
                system[name] = u.reg_read(x)
                trace.append(system[name])
        else:
            assert read == (action == 'save') and name.endswith('_el2')
            if name == vmcr:
                trace.append((op, system['scr_el3']))
            else:
                assert system['scr_el3'] == original
            if read:
                saved[name] = 0xaabbccdd00000000 + len(saved)
                u.reg_write(x, saved[name])
            else:
                restored[name] = u.reg_read(x)
        u.reg_write(PC, pc + size)

    u = image.cpu(step)
    u.mem_write(tls, struct.pack('<QQ', secure, normal))
    preserved = {X0 + n: 0x1234000000000000 + n for n in range(18, 29)}
    preserved.update({FP: 0x12345678, SP: u.reg_read(SP)})
    for r, value in preserved.items():
        u.reg_write(r, value)
    for action, op in (('save', 'mrs'), ('restore', 'msr')):
        trace.clear()
        u.reg_write(X0, owner)
        u.reg_write(X0 + 1, 1 - owner)
        run(u, image.symbol['cm_el2_sysregs_context_' + action])
        expected = ['entry', (op, selected)]
        if affected:
            expected = ['entry', selected, 'isb', (op, selected), original, 'isb']
        assert trace == (expected if owner or sel2 else []), (midr, action, trace)
        assert system['scr_el3'] == original
        assert all(u.reg_read(r) == v for r, v in preserved.items())
    assert restored == saved and (vmcr in saved) == bool(owner or sel2)
    assert u.mem_read((normal, secure)[owner], 0x1000) == bytes(0x1000)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    image = Linked(Path(sys.argv[1]))
    for midr, affected in ((0x410fd810, True), (0x410fd811, True), (0x410fd812, True),
                           (0x410fd813, False), (0x411fd810, False), (0x410fd801, False),
                           (0x420fd811, False)):
        for owner, ns in itertools.product((0, 1), repeat=2):
            exercise(image, midr, affected, owner, ns)
    for owner in (0, 1):
        exercise(image, 0x410fd811, True, owner, 1, sel2=False)
    print('30 linked EL2 save/restore pairs passed')
