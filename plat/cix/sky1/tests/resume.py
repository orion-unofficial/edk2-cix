# SPDX-License-Identifier: BSD-3-Clause
"""Run linked Sky1 RELEASE BL31 routines with modelled system registers.

python3 plat/cix/sky1/tests/resume.py build/sky1/release
Requires Unicorn 2 and AArch64 binutils. No target access.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_SP as SP
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0

BASE = 0x80200000
END = BASE + 0x1ff000


class Linked:
    def __init__(self, directory):
        elf = directory / 'bl31/bl31.elf'
        tool = 'aarch64-linux-gnu-'
        self.code = (directory / 'bl31.bin').read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'raw'
            subprocess.run([tool+'objcopy', '-O', 'binary', elf, raw], check=True)
            assert self.code == raw.read_bytes()
        names = subprocess.check_output([tool+'nm', '-an', elf], text=True)
        self.symbol = {n: int(a, 16) for a, n in re.findall(
            r'^([\da-f]+) \w (\w+)$', names, re.M)}
        assert self.symbol['bl31_entrypoint'] == BASE
        self.asm = {}
        for line in subprocess.check_output([tool+'objdump', '-d', elf], text=True).splitlines():
            fields = line.split('\t')
            if len(fields) >= 3 and fields[0].strip().endswith(':'):
                self.asm[int(fields[0].strip()[:-1], 16)] = fields[2:]

    def cpu(self, step):
        u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        u.mem_map(BASE, 0x200000)
        u.mem_write(BASE, self.code)
        u.reg_write(SP, END - 0x1000)
        u.hook_add(UC_HOOK_CODE, step)
        return u


def run(u, entry):
    u.reg_write(LR, END)
    u.emu_start(entry, END, count=10000)
    assert u.reg_read(PC) == END, hex(u.reg_read(PC))


def ret(u, value=0):
    u.reg_write(X0, value)
    u.reg_write(PC, u.reg_read(LR))


def counters(image, version, count, present, offsets, save, warm, running):
    sym = image.symbol
    enabled = [9, present & 5] if version else [0, 0]
    expected = enabled.copy()
    regs = dict(id_aa64pfr0_el1=version << 44, amcgcr_el0=4 | count << 8,
                amcfgr_el0=int(bool(count)) << 28, hcr_el2=save << 51)
    if version >= 2 and count:
        regs['amcg1idr_el0'] = present | offsets << 16
    valid = {}
    if version:
        for group, mask, voff in ((0, 15, 13), (1, present, offsets)):
            for i in range(16):
                for name, bits in (('amevcntr', mask), ('amevcntvoff', voff if save else 0)):
                    if bits & 1 << i:
                        el = 0 if name == 'amevcntr' else 2
                        valid[f'{name}{group}{i}_el{el}'] = group
    values = {name: 0x123400000000 + index for index, name in enumerate(valid)}
    saved = {}
    restored = {}
    sync = False

    def step(u, pc, size, arg):
        nonlocal sync
        if pc in (sym['plat_my_core_pos'], sym['mpmm_enable'], sym['sky1_hwspinlock_unlock']):
            return ret(u, 10)
        if pc == sym['sky1_hwspinlock_trylock']:
            return ret(u, 1)
        op, *args = image.asm[pc]
        if op == 'isb':
            sync = enabled == [0, 0]
        if op not in ('mrs', 'msr'):
            return
        read = op == 'mrs'
        reg, name = args[0].split(', ')[::1 if read else -1]
        x = X0 + int(reg[1:])
        value = u.reg_read(x)
        if name.startswith('amcnten'):
            group = int(name[-5])
            assert not group or count
            if read:
                value = enabled[group]
            elif 'clr' in name:
                enabled[group] &= ~value
                sync = False
            else:
                enabled[group] |= value
        elif name in valid:
            assert sync and enabled == [0, 0], ('running counter', name, enabled)
            if read:
                saved[name] = value = values[name]
            else:
                restored[name] = value
        else:
            assert read and name in regs, ('unsupported register', name)
            value = regs[name]
        if read:
            u.reg_write(x, value)
        u.reg_write(PC, pc + size)

    u = image.cpu(step)
    run(u, sym['amu_context_save'])
    assert saved == values and enabled == [0, 0]
    enabled[:] = running
    regs['hcr_el2'] = warm << 51
    sync = False
    run(u, sym['amu_context_restore'])
    assert restored == saved and enabled == expected


def test_amu(image):
    for case in [
        (0, 0, 0, 0, False, False, (0, 0)),
        (1, 0, 0, 0, False, False, (3, 0)),
        (1, 4, 15, 0, False, False, (0, 8)),
        (2, 0, 0, 0, True, False, (15, 0)),
        (2, 4, 15, 10, True, True, (0, 0)),
        (2, 16, 0xffff, 0x8002, True, False, (0, 0x8002)),
        (2, 8, 0xa5, 0x81, False, True, (2, 4)),
        (2, 8, 0xa5, 0x81, True, True, (15, 0xa5)),
    ]:
        counters(image, *case)
    print('AMU save/restore passed all 8 cases')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    test_amu(Linked(Path(sys.argv[1])))
