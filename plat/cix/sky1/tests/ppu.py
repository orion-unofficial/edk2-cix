# SPDX-License-Identifier: BSD-3-Clause
"""Execute linked Sky1 PSCI coordination and PPU writes. Usage as for resume.py.

The model supplies powered cores, resets, interrupt state and PPU readbacks.
It does not simulate a PCSM, prove WFI completion or infer actual rail state.
"""
from struct import pack
from pathlib import Path
import sys

from unicorn import UC_HOOK_MEM_WRITE
from resume import END, PC, SP, UART, X0, Linked, ret, run

BOOT = 10  # Leafgard boot Aff1, not the Linux logical CPU index
PWPR = 0xf030000
PWSR = PWPR + 8
MASK = 0x16000508
HINT = 's3_0_c15_c3_6'
CORE = 's3_0_c15_c2_7'
OFF, RET = 0x1000100, 0x1000102
SCRATCH = END - 0x6000


def core(n):
    return 0xf080000 + (n << 20)


def vector(n):
    return 0xfc50308 + n * 8


class Machine:
    def __init__(self, image, policy=0x70008, status=0x70008):
        self.image = image
        self.sym = image.symbol
        self.skip = {self.sym[n] for n in """
            psci_arch_setup cm_set_context_by_index cm_init_context_by_index
            cm_init_my_context cm_prepare_el3_exit_ns flush_dcache_range
            plat_cix_gic_pcpu_init plat_cix_gic_cpuif_disable plat_cix_gic_redistif_off
            plat_cix_gic_cpuif_enable tf_log sky1_syscounter_read
            amu_context_save amu_context_restore sdei_cpu_on_init sdei_cpu_wakeup_init
            sky1_cpu_ras_cpu_on_init sky1_ras_dsu_cache_resume
        """.split()}
        self.u = image.cpu(self.step)
        self.hints = [0] * 12
        self.ctrl = [0x20] * 12
        self.prepare = []
        self.pending = 0
        self.tx = bytearray()
        self.reads = []
        for page in [0xfc50000, MASK & ~4095, 0x83bf0000, 0x83c00000,
                     0x16002000, *map(core, range(12))]:
            self.u.mem_map(page, 4096)
        self.u.hook_add(UC_HOOK_MEM_WRITE, self.write)
        self.regs = {PWPR: policy, PWSR: status, UART + 24: 0}
        for base in (PWPR, UART):
            self.u.mmio_map(base, 4096, self.read, base, self.store, base)
        self.u.mem_write(0x83c0000c, pack('<I', 32768))
        self.u.mem_write(0x16002020, pack('<I', 100000000))
        self.u.mem_write(SCRATCH+8, pack('<Q', 0x80201234))
        for n in range(12):
            self.call(n, "init_cpu_ops")
        self.call(BOOT, 'psci_setup', SCRATCH)
        assert self.value(PWPR) == policy and not self.writes

    def value(self, addr):
        return self.regs[addr]

    def write(self, u, access, addr, size, value, arg):
        if core(0) <= addr < 0x10000000:
            assert size == 4
            self.writes.append((addr, value))

    def read(self, u, offset, size, base):
        addr = base + offset
        assert size == 4 and addr in self.regs
        self.reads.append(addr)
        return self.regs[addr]

    def store(self, u, offset, size, value, base):
        assert size == 4 and offset == 0
        if base == UART:
            self.tx.append(value)
        else:
            self.regs[base] = value
            self.writes.append((base, value))

    def step(self, u, pc, size, arg):
        n = self.n
        if pc in (self.sym['cortex_hayes_core_pwr_dwn'], self.sym['cortex_hunter_core_pwr_dwn']):
            family = 'hayes' if n < 4 else 'hunter'
            assert pc == self.sym['cortex_' + family + '_core_pwr_dwn']
            self.prepare.append(n)
        if pc == self.sym['opteed_cpu_off_handler']:
            return ret(u, 0xfffffffd)
        if pc in self.skip:
            return ret(u)
        if pc == self.sym['psci_power_down_wfi'] + 4:
            assert self.image.asm[pc][0] == 'wfi'
            assert self.image.asm[pc-4][0] == 'dsb'
            self.wfi = True
            u.reg_write(PC, END)
            return
        if pc in (self.sym['sky1_pwr_domain_suspend'], self.sym['sky1_pwr_domain_off']):
            self.target = tuple(u.mem_read(u.reg_read(X0), 3))
        op, *args = self.image.asm[pc]
        if op not in ('mrs', 'msr'):
            return
        read = op == 'mrs'
        reg, name = args[0].split(', ')[::1 if read else -1]
        x = X0 + int(reg[1:])
        if read:
            combined = 0
            for hint in self.hints:
                combined |= hint & 3
            values = dict(scr_el3=0x501, sctlr_el1=0, sctlr_el2=0,
                          mpidr_el1=n << 8, tpidr_el3=self.sym['percpu_data'] + 64*n,
                          isr_el1=self.pending, s3_0_c15_c3_1=0x20, s3_0_c15_c3_7=combined,
                          midr_el1=0x410fd801 if n < 4 else 0x410fd811)
            values.update({HINT: self.hints[n], CORE: self.ctrl[n]})
            u.reg_write(x, values[name])
        elif name == HINT:
            self.hints[n] = u.reg_read(x)
        elif name == CORE:
            self.ctrl[n] = u.reg_read(x)
        else:
            assert name == 'cntfrq_el0', name
        u.reg_write(PC, pc+4)

    def call(self, n, function, *args):
        self.n, self.target, self.wfi, self.writes = n, None, False, []
        self.u.reg_write(SP, END-4096)
        for i, arg in enumerate(args):
            self.u.reg_write(X0+i, arg)
        try:
            run(self.u, self.sym[function])
        except Exception:
            print(function, hex(self.u.reg_read(PC)), self.writes, self.target)
            raise
        return self.u.reg_read(X0) & 0xffffffff

    def start(self, n):
        assert self.call(BOOT, 'psci_cpu_on', n << 8, 0x90000000, 0) == 0
        assert self.writes == [(vector(n), 0x80201234), (core(n), 0x108)]

    def warm(self, n):
        self.call(n, 'psci_warmboot_entrypoint')
        assert self.ctrl[n] == 0x20 and not self.writes

    def idle(self, n, level):
        self.call(n, 'psci_cpu_suspend', (level << 24) | 0x10000, 0x90000000, 0)
        assert self.wfi != bool(self.pending)


def off(m, n, cluster=0, system=0):
    m.call(n, 'psci_cpu_off')
    assert m.prepare[-1] == n
    assert m.wfi and m.target == (2, cluster, system)
    assert m.ctrl[n] == 0x21 and not m.hints[n] & 3
    assert m.writes[-1] == (core(n), 0x100)
    return m.writes[:-1]


def lifecycle(image, n, policy, legacy):
    m = Machine(image, policy)
    m.start(n)
    m.warm(n)
    m.hints[n] = 7  # PWRDN, MEMRET and unrelated SHORTSLP
    m.hints[BOOT] = 4
    m.u.mem_write(m.sym['psci_spd_pm'], pack('<Q', m.sym['opteed_pm']))
    assert m.call(n, 'psci_cpu_off') == 0xfffffffd
    assert not m.wfi and not m.writes and m.hints[n] == 7
    m.u.mem_write(m.sym['psci_spd_pm'], bytes(8))
    assert off(m, n) == ([(PWPR, OFF)] if legacy else [])
    assert m.hints[n] == m.hints[BOOT] == 4
    # A masked target fails before RVBAR or PPU programming. The same
    # target can be retried; neither duplicate start can issue a request.
    m.u.mem_write(MASK, pack('<I', 1 << n))
    assert m.call(BOOT, 'psci_cpu_on', n << 8, 0x90000000, 0) == 0xfffffffa
    assert not m.writes
    m.u.mem_write(MASK, bytes(4))
    m.start(n)
    assert m.call(BOOT, 'psci_cpu_on', n << 8, 0x90000000, 0) == 0xfffffffb
    assert not m.writes
    m.warm(n)
    assert m.call(BOOT, 'psci_cpu_on', n << 8, 0x90000000, 0) == 0xfffffffc
    assert not m.writes
    m.pending = 1
    before = m.hints.copy()
    m.idle(n, 1)
    assert not m.writes and m.target is None
    assert m.hints == before
    m.pending = 0
    for cpu in [n, BOOT]:
        m.idle(cpu, 0)
        assert m.target == (2, 0, 0) and m.ctrl[cpu] == 0x21
    for cpu in [n, BOOT]:
        assert m.hints[cpu] == (4 if legacy else 5)
    assert m.value(PWPR) == (OFF if legacy else policy)
    m.warm(BOOT)
    m.warm(n)
    # ClusterPD requests vote for MEM_RET even when peers are still on.
    m.idle(n, 1)
    assert m.target == (2, 0, 0)
    assert m.hints[n] == (4 if legacy else 6)
    m.idle(BOOT, 1)
    assert m.target == (2, 2, 0) and m.value(PWPR) == RET
    assert m.hints[BOOT] == 6
    m.warm(BOOT)
    assert m.hints[BOOT] == (7 if legacy else 5)
    m.warm(n)
    assert off(m, BOOT) == ([(PWPR, OFF)] if legacy else [])
    assert m.value(PWPR) == (OFF if legacy else RET)
    # The first waker (and owner of the RUN hint) has left. Previously
    # there was no veto if the remaining PE next chose only CPU powerdown.
    m.idle(n, 0)
    assert m.target == (2, 0, 0)
    assert (m.hints[n] & 3) == (0 if legacy else 1)
    m.warm(n)
    # Now the PE explicitly allows cluster retention, even if its previous
    # wake left PWRDN set. No subsequent stale PWRDN or MEMRET on CPU_OFF.
    m.idle(n, 1)
    assert m.target == (2, 2, 0) and m.value(PWPR) == RET
    assert m.hints[n] == 6
    m.warm(n)
    assert off(m, n, 2, 2) == [(PWPR, OFF)]


def last(image, legacy):
    for level in (0, 1):
        m = Machine(image)
        m.start(6)
        m.warm(6)
        m.idle(BOOT, level)
        writes = off(m, 6, 2 if level else 0)
        assert writes == ([(PWPR, OFF)] if legacy else ([(PWPR, RET)] if level else []))
        m.warm(BOOT)
    m = Machine(image)
    assert off(m, BOOT, 2, 2) == [(PWPR, OFF)]
    # Even a synthetic zero status cannot justify touching the caller's
    # bank or programming an unsupported cluster power mode.
    m = Machine(image, status=0)
    m.hints[BOOT] = 7
    assert m.call(BOOT, 'psci_cpu_on', 6 << 8, 0x90000000, 0) == 0
    assert m.hints[BOOT] == (6 if legacy else 7)
    assert m.writes[1:-1] == ([(PWPR, 0x100010f)] if legacy else [])


def peers(image, legacy):
    m = Machine(image)
    others = [n for n in range(12) if n != BOOT]
    # Distinct ON_PENDING targets, reverse completion, then serialize the
    # final two takedowns with an intervening wake request still pending.
    for n in others:
        m.start(n)
    for n in reversed(others):
        m.warm(n)
    for n in others:
        assert off(m, n) == ([(PWPR, OFF)] if legacy else [])
    m.start(1)
    m.start(6)
    m.warm(6)
    m.idle(BOOT, 1)
    assert off(m, 6, 2, 0) == [(PWPR, OFF if legacy else RET)]
    m.warm(1)
    m.warm(BOOT)
    assert m.value(PWPR) == (OFF if legacy else RET)
    assert not any(m.u.mem_read(m.sym['psci_locks'], 8))
    assert m.call(BOOT, 'psci_cpu_on', 12 << 8, 0x90000000, 0) == 0xfffffffe
    assert not m.writes
    assert m.call(BOOT, 'psci_cpu_on', 6 << 8, 0, 0) == 0xfffffff7
    assert not m.writes


def diagnostic(image):
    # Use different readbacks for policy and status to detect substitutions.
    m = Machine(image, status=8)
    if 'sky1_trace_ppu' not in image.symbol:
        m.start(1)
        m.warm(1)
        off(m, 1)
        assert not m.tx and not m.reads
        return
    n = int(chr(m.tx[4]), 16)
    assert n < 12
    actual = f'{n:X}'
    request = f'A{actual}FF0020'
    local = actual * 2 + '00'

    def records(*samples):
        return ''.join(f'^P{s}0007000800000008.' for s in samples).encode()

    assert m.tx == records('C' + request)
    if n == BOOT:
        assert off(m, n, 2, 2) == [(PWPR, OFF)]
        assert m.tx.endswith(b'^PDAA2200200100010000000008.')
        return
    other = (n + 1) % 10
    m.start(other)
    m.warm(other)
    assert off(m, other) == []
    assert m.tx == records('C' + request)
    m.start(n)
    m.warm(n)
    m.hints[n] = 7
    assert off(m, n) == []
    m.start(n)
    m.warm(n)
    assert m.tx == records('C' + request, 'N' + request, 'F' + local + '0020',
                           'B' + local + '7320', 'D' + local + '4020',
                           'N' + request, 'F' + local + '4020')
    assert m.reads == [PWPR, PWSR, *([UART + 24] * 28)] * 7
    m.tx.clear()
    m.reads.clear()
    m.regs[UART + 24] = 0x20
    assert off(m, n) == []
    assert not m.tx and m.reads.count(UART + 24) == 2 * 65536


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    image = Linked(Path(sys.argv[1]))
    legacy = sys.argv[2:] == ['--original']
    for n in (1, 6):
        for policy in (0x70008, 8, RET):
            lifecycle(image, n, policy, legacy)
    last(image, legacy)
    peers(image, legacy)
    if not legacy:
        diagnostic(image)
    print('Original policy defects reproduced' if legacy else 'Coordinated hotplug passed')
