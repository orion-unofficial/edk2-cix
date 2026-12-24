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

from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_ARM, Uc
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_SP as SP
from unicorn.arm64_const import UC_ARM64_REG_FP as FP
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0

BASE = 0x80200000
END = BASE + 0x1ff000
UART = 0x40d0000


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
    u.emu_start(entry, END, count=2500000)
    assert u.reg_read(PC) == END, hex(u.reg_read(PC))


def ret(u, value=0):
    u.reg_write(X0, value)
    u.reg_write(PC, u.reg_read(LR))


def counters(image, version, count, present, offsets, save, warm, running, *, arm=True, rejected=False):
    sym = image.symbol
    enabled = [9, present & 5] if version else [0, 0]
    expected = enabled.copy()
    regs = dict(mpidr_el1=0xa00, id_aa64pfr0_el1=version << 44, amcgcr_el0=4 | count << 8,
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
                enabled[group] |= value if not rejected or group else value & ~1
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
    output = bytearray()

    def tx(u, access, address, size, value, arg):
        assert address == UART and size == 4
        if value == ord('M'):
            assert sync and enabled == [0, 0] and not restored
        if value == ord('R'):
            assert restored == saved
        output.append(value)

    tracing = 'sky1_trace_arm' in sym and arm
    if tracing:
        u.mem_map(UART, 4096)
        u.mem_write(UART+24, bytes([0x80]))
        u.hook_add(UC_HOOK_MEM_WRITE, tx, begin=UART, end=UART+4095)
        run(u, sym['sky1_trace_arm'])
        run(u, sym['sky1_trace_warm'])
    run(u, sym['amu_context_restore'])
    assert restored == saved
    if rejected:
        expected[0] &= ~1
    assert enabled == expected
    if tracing:
        if version:
            group = '+' if count else '-'
            outcome = '!' if rejected else '='
            assert output == (f'^S^M{group}{running[0]:04X}{running[1]:04X}{present:04X}.'
                              f'^R{outcome}{expected[0]:04X}{expected[1]:04X}.').encode()
        else:
            assert output == b'^S^X'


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
    if 'sky1_trace_arm' in image.symbol:
        counters(image, 2, 4, 15, 10, True, True, (1, 0), arm=False)
        counters(image, 2, 4, 15, 10, True, True, (3, 5), rejected=True)
    print('AMU save/restore passed all 8 cases')



# Simulate peripheral access at the instruction boundary. BL31 supplies the
# actual power policy, message framing, handler tables and call ordering.
def power(image, delay, tee_error=False, full=False, ns=True, stuck=False):
    from struct import pack, unpack
    sym = image.symbol
    state = END - 0x6000
    channel = 0x5080000
    events, writes = [], []
    skip = {sym[n]: n for n in """
        plat_cix_gic_cpuif_disable plat_cix_gic_save plat_cix_gic_redistif_off
        sky1_set_wakeup_enable sky1_gpio_wakeup_set cix_console_runtime_end
        tf_log scmi_core_pwr_state_notify scmi_sys_pwr_state_set
        mbox_get_channel mbox_put_channel mdelay
        cix_console_runtime_init plat_cix_gic_resume cix_configure_sys_timer
        plat_cix_mbox_resume cix_sky1_qos_setting_init cix_sky1_qos_setting_dump
        cix_sky1_nsaid_setting_init sky1_ras_setup_resume sky1_ras_dsu_cache_resume
        plat_cix_gic_cpuif_enable plat_get_syscnt_freq2 plat_my_core_pos
        cm_set_elr_el3 opteed_synchronous_sp_entry console_flush do_panic
        mpmm_enable sky1_hwspinlock_unlock sky1_cpu_ras_cpu_on_init sdei_cpu_wakeup_init
        cm_prepare_el3_exit_ns
    """.split()}
    regs = dict(mpidr_el1=0xa00, s3_0_c15_c3_6=7, s3_0_c15_c2_7=0,
                tpidr_el3=state+256, scr_el3=1, midr_el1=0x410fd811, mdcr_el3=0)
    # Execute the subscriber itself inside PSCI. Model a zero saved
    # mask (cleared cold BSS) and warm hardware with both groups running.
    regs.update(id_aa64pfr0_el1=1 << 44, amcgcr_el0=4 | 4 << 8,
                amcfgr_el0=1 << 28, amcntenset0_el0=15, amcntenset1_el0=7)
    hub, strap, its = 0xd008000, 0xe000300, 0xe050000
    uart = UART

    def step(u, pc, size, arg):
        if pc == sym['amu_context_restore']:
            events.append('amu_context_restore')
        if pc in skip:
            name = skip[pc]
            events.append(name)
            if name == 'do_panic':
                u.emu_stop()
                return
            if name == 'mdelay' and events.count(name) == delay:
                u.mem_write(channel + 0x84, pack('<I', 3))
            if name == 'scmi_core_pwr_state_notify':
                assert (u.reg_read(X0+1), u.reg_read(X0+2)) == (0x42, 10)
            if name == 'scmi_sys_pwr_state_set':
                assert u.reg_read(X0+2) == 4
            return ret(u, {'plat_get_syscnt_freq2': 100000000, 'plat_my_core_pos': 10,
                           'opteed_synchronous_sp_entry': int(tee_error)}.get(name, 0))
        op, *args = image.asm[pc]
        if op == 'mrs':
            x, name = args[0].split(', ')
            u.reg_write(X0+int(x[1:]), regs[name.replace('amcntenclr', 'amcntenset')])
            u.reg_write(PC, pc+4)
        if op == 'msr':
            name, x = args[0].split(', ')
            if name.startswith('amcntenclr'):
                regs[name.replace('clr', 'set')] &= ~u.reg_read(X0+int(x[1:]))
            elif name.startswith('amcntenset'):
                regs[name] |= u.reg_read(X0+int(x[1:]))
            elif name == 'spsel':
                assert x == '#0x1'
                u.reg_write(SP, state+1024)
            else:
                regs[name] = u.reg_read(X0+int(x[1:]))
            u.reg_write(PC, pc+4)

    def write(u, access, address, size, value, arg):
        if address in (hub, strap, its):
            writes.append((address, value))
        if address == channel + 0x80:
            assert value == 1
            msg = unpack('<III', u.mem_read(channel, 12))
            assert msg == (12, 0x82000007, 2), msg
            events.append('doorbell')

    drained = []

    def flags(u, offset, size, arg):
        assert offset == 24 and size == 4
        if writes and writes[-1] == (uart, ord('E')):
            # Do not finish on TXFE+BUSY, or idle with a nonempty FIFO.
            fr = 0x88 if stuck else (0x88, 0, 0x80)[len(drained)]
            drained.append(fr)
            return fr
        return 0x20 if full else 0x80

    def send(u, offset, size, value, arg):
        assert offset == 0 and size == 4
        writes.append((uart, value))

    u = image.cpu(step)
    u.mmio_map(uart, 4096, flags, None, send, None)
    for a in [channel, hub, strap, its, 0xfc50000, 0xf030000, 0xfa80000,
              0x16000000, 0x16002000, 0x16004000, 0x16005000, 0x16006000, 0x83bf0000]:
        u.mem_map(a & ~4095, 4096)
    u.mem_write(state, bytes([2]*3))
    u.mem_write(END - 0x3000, bytes([0xa5])*0x3000)
    u.mem_write(its, pack('<I', 0x80000001))
    u.mem_write(strap, pack('<I', 7))
    u.mem_write(channel+0x84, pack('<I', 3))
    u.mem_write(sym['s_mbox_ctx']+24, pack('<I', 1))
    u.mem_write(sym['psci_plat_pm_ops'], pack('<Q', sym['plat_cix_psci_pm_ops']))
    u.mem_write(sym['psci_spd_pm'], pack('<Q', sym['opteed_pm']))
    u.hook_add(UC_HOOK_MEM_WRITE, write)
    traced = 'sky1_trace_arm' in sym
    if traced:
        # Secondary boots must never emit a resume marker.
        run(u, sym['sky1_trace_warm'])
        u.reg_write(X0, ord('N'))
        run(u, sym['sky1_trace_mark'])
        run(u, sym['sky1_trace_exit'])
        assert not writes
    u.reg_write(X0, state)
    run(u, sym['sky1_pwr_domain_suspend'])
    assert regs['s3_0_c15_c3_6'] == 4  # no PWRDN or MEMRET veto
    assert unpack('<I', u.mem_read(0xf030000, 4))[0] == 0x01000100
    assert unpack('<I', u.mem_read(0xfa80000, 4))[0] == 0x100
    assert events.count('doorbell') == 1
    assert events.count('mdelay') == delay
    assert events.index('plat_cix_gic_save') < events.index('doorbell')
    assert events.index('doorbell') < events.index('scmi_sys_pwr_state_set')
    # Supply the CSU_PM wake policy independently of the CPU hint.
    u.mem_write(0xf030000, pack('<I', 8))
    regs['s3_0_c15_c3_6'] = 0
    # Model core reset/MMU enable. No warm UART access until re-init.
    if traced:
        run(u, sym['sky1_trace_warm'])
        run(u, sym['sky1_trace_exit'])  # intermediate secure entry
    u.reg_write(X0, 10)
    u.reg_write(X0+1, state)
    pc = sym['psci_cpu_suspend_finish']
    if tee_error:
        u.reg_write(LR, END)
        u.emu_start(pc, END, count=2500000)
        assert events[-1] == 'do_panic' and 'amu_context_restore' not in events
    else:
        run(u, pc)
        stages = ['plat_cix_gic_resume', 'sky1_ras_dsu_cache_resume',
                  'plat_cix_gic_cpuif_enable', 'opteed_synchronous_sp_entry',
                  'amu_context_restore', 'sky1_cpu_ras_cpu_on_init',
                  'sdei_cpu_wakeup_init', 'cm_prepare_el3_exit_ns']
        positions = [events.index(s) for s in stages]
        assert positions == sorted(positions)
        assert regs['amcntenset0_el0'] == regs['amcntenset1_el0'] == 0
        # Resume at the instruction after PSCI (locks and EL1/2 context
        # preparation modelled). Supply the saved exception frame and
        # execute the actual late return path up to, excluding, ERET.
        frame = state + 1024
        gp = list(range(501, 532))
        u.mem_write(frame, pack('<31Q', *gp))
        u.mem_write(frame+256, pack('<5Q', ns, 0, 0, 0x3c9, 0x90000000))
        start, = [a + 4 for a, ins in image.asm.items()
                  if ins[0] == 'bl' and '<psci_warmboot_entrypoint>' in ins[1]]
        stop = min(a for a, ins in image.asm.items() if a > sym['el3_exit'] and ins[0] == 'eret')
        u.emu_start(start, stop, count=2500000)
        assert u.reg_read(PC) == stop and regs['elr_el3'] == 0x90000000
        assert regs['spsr_el3'] == 0x3c9 and regs['scr_el3'] == ns
        assert gp == [u.reg_read(r) for r in [*range(X0, X0+29), FP, LR]]
        if traced:
            regs['scr_el3'] = 1
            run(u, sym['sky1_trace_exit'])  # single consumption
    final = traced and ns and not full and not tee_error
    assert len(drained) == ((65536 if stuck else 3) if final else 0)
    assert regs['s3_0_c15_c3_6'] == 1
    assert unpack('<I', u.mem_read(0xf030000, 4))[0] == 8
    assert regs['cntfrq_el0'] == 100000000
    assert [(a, v) for a, v in writes if a != uart] == [
        (its, 0x80000000), (strap, 0x80000007), (hub, 0x100),
        (hub, 0x108), (strap, 7)]
    return bytes(v for a, v in writes if a == uart)


def test_power(image):
    traced = 'sky1_trace_arm' in image.symbol
    prefix = b'^S^W^D^C^K^G^B' if traced else b''
    done = prefix + b'^T^M+000F0007000F.^R=00000000.^A^N' if traced else b''
    assert power(image, delay=2) == (done + b'^E' if traced else b'')
    assert power(image, delay=1, tee_error=True) == prefix
    if traced:
        assert power(image, delay=1, ns=False) == done
        assert power(image, delay=1, stuck=True) == done + b'^E'
        assert power(image, delay=2, full=True) == b''
    print('Sky1 mailbox, hub, PSCI and OP-TEE dispatch passed')



def test_console(image):
    from struct import pack
    u = image.cpu(lambda *args: None)
    console = END-512
    u.mem_write(console+40, pack('<Q', UART))
    out = bytearray()
    reads = []

    def rx(u, offset, size, arg):
        assert size == 4 and offset == 24
        reads.append(offset)
        return fr

    def tx(u, offset, size, value, arg):
        assert size == 4 and offset == 0
        out.append(value)

    u.mmio_map(UART, 4096, rx, None, tx, None)
    for fr in (0x80, 0xffffffff):
        reads.clear()
        out.clear()
        u.reg_write(X0, 10)
        u.reg_write(X0+1, console)
        run(u, image.symbol['console_cix_uart_putc'])
        assert (u.reg_read(X0) & 0xffffffff) == (10 if fr == 0x80 else 0xffffffff)
        u.reg_write(X0, console)
        run(u, image.symbol['console_cix_uart_flush'])
        assert len(reads) == (3 if fr == 0x80 else 4096+65536)
        assert out == (b'\r\n' if fr == 0x80 else b'')
    reads.clear()
    u.reg_write(X0, ord('M'))
    run(u, image.symbol['sky1_trace_masks'])
    assert len(reads) == 65536 and not out
    print('Bounded console, full FIFO, TXFE and transmitter BUSY passed')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    image = Linked(Path(sys.argv[1]))
    test_amu(image)
    test_power(image)
    if 'sky1_trace_arm' in image.symbol:
        test_console(image)
