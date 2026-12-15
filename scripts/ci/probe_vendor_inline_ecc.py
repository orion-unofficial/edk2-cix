#!/usr/bin/env python3
"""Run hash-bound vendor Cortex-M33 DDR slices with modelled I/O on Linux."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import BadZipFile, ZipFile

try:
    from unicorn import (
        Uc, UcError, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_MCLASS, UC_MODE_THUMB,
        __version__ as UNICORN_VERSION,
    )
    from unicorn.arm_const import (
        UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
        UC_ARM_REG_R4, UC_ARM_REG_SP,
    )
except ModuleNotFoundError as exc:
    if exc.name != "unicorn":
        raise
    UNICORN_VERSION = None

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from diagnostics.inspect_ddr_config import flash_report, identity, inline_ecc_evidence, map_model
from build.validate_bootloader1 import extract_bl1

SE_BASE = 0x20000000
SE_FILE_OFFSET = 0x1000
MODEL_RAM = 0x21000000
CONFIG = MODEL_RAM
FEATURE = MODEL_RAM + 0x100
RATE = MODEL_RAM + 0x200
BSET = MODEL_RAM + 0x300
STACK = MODEL_RAM + 0xf000
RETURN = MODEL_RAM + 0xf800
BIST_MODE, BIST_CONTROL, BIST_DONE, BIST_ACK = 0x3e8, 0x3cc, 0x598, 0x5bc
INLINE_MODE, FREQ_MAP = 0x410, 0x2034
SE_UART2 = 0x440d0000
DDR_REGISTERS = set(range(0x3cc, 0x414, 4)) | {0x540, BIST_DONE, BIST_ACK, FREQ_MAP}


@dataclass(frozen=True)
class Vendor:
    flash_sha256: str
    se_sha256: str
    wrapper: int
    bist_entry: int
    bist_return_to_wrapper: int
    channel_active: int
    register_read: int
    register_write: int
    get_ddr_config: int
    get_features: int
    read_link: int
    delay: int | None
    log: int
    irq: int
    uart_enable: int
    ram_log: int
    release_tail: int


LEGACY = Vendor(
    "a774e4750f039b5b49c40333971ec45abdd2fd256adc439b7c330ceccc096cc7",
    "1df4ec5da0595da2b3fe3d21a411d25b66481eb5127f8b69a4090cc46a26285d",
    0x1fcca, 0x1ca6c, 0x1fd5a, 0x1fcb8, 0x1fb20, 0x1fb48, 0x1f324, 0x1f41c,
    0x1ec32, 0x27340, 0x272c4, 0x1ef68, 0x2004681c, 0x1a988, 0x27fb6,
)
LATER = Vendor(
    "bf8528701e132855803fd50c020db520a00d16cc244ea0f39ba8e69463914db3",
    "ec76b91419856f3a76da35afd3ba558a40f525af6c517d7fe4783e7bf96070d5",
    0x206b2, 0x1d454, 0x20742, 0x206a0, 0x20508, 0x20530, 0x1fd0c, 0x1fe04,
    0x1f61a, 0x22a68, 0x229ec, 0x1f950, 0x200468d4, 0x1a9b8, 0x27ffe,
)
MS_R1 = Vendor(
    "b17ae10576a09ef012181126ba85796ae5b6c10da6e9428f1e37fcb9300aec6a",
    "a6587fda681a495ad1afdbf3fda3157c68627c506865cb8dd0087045f5c87bbf",
    0x2725e, 0x263a4, 0x272ee, 0x2724c, 0x270b4, 0x270dc, 0x2827c, 0x285f8,
    0x2900e, None, 0x208a0, 0x2779c, 0x2004644c, 0x162e8, 0x1aeca,
)


def validate_unicorn() -> None:
    # The macOS arm64 JIT wheel hit SIGILL executing the vendor Thumb slices.
    if not sys.platform.startswith("linux"):
        raise RuntimeError("run the Inline ECC probe on Linux with Unicorn 2.1.4")
    if UNICORN_VERSION != "2.1.4":
        raise RuntimeError("the optional Inline ECC probe requires Unicorn 2.1.4")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def address(offset: int) -> int:
    return SE_BASE + offset - SE_FILE_OFFSET


def priming_passed(active: int, started: int, completed: int, passed: int, failures: int) -> bool:
    """Candidate SE decision at mode-4 return. All masks are for this attempt only."""
    return 0 < active <= 0xf and active == started == completed == passed and failures == 0


class DriverRun:
    def __init__(self, bl1: bytes, vendor: Vendor, active: int, *, inline: bool,
                 fails: int = 0, timeouts: int = 0, guard: bool = False) -> None:
        require(identity(bl1)["se_window_sha256"] == vendor.se_sha256, "unexpected vendor SE window")
        self.vendor = vendor
        self.active = active
        self.fails = fails
        self.timeouts = timeouts
        self.guard = guard
        self.stopped = None
        self.started = self.completed = self.pass_reads = 0
        self.ddr = defaultdict(int)
        self.done = [False] * 4
        self.passed = [False] * 4
        self.polls = [0] * 4
        self.events = []
        self.ddrc_reads = 0
        self.bset_reads = 0
        self.bist_masks = []
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_MCLASS | UC_MODE_THUMB)
        self.uc.mem_map(SE_BASE, 0x52000)
        self.uc.mem_write(SE_BASE, bl1[SE_FILE_OFFSET:0x52000])
        self.uc.mem_map(MODEL_RAM, 0x10000)
        self.uc.mem_write(CONFIG + 1, bytes([active.bit_count(), active]))
        self.uc.mem_write(FEATURE + 0x17, bytes([inline]))
        self.stubs = {
            vendor.channel_active: self.is_active,
            vendor.register_read: self.read_ddr,
            vendor.register_write: self.write_ddr,
            vendor.get_ddr_config: lambda: CONFIG,
            vendor.get_features: lambda: FEATURE,
            vendor.log: self.log_timeout,
        }
        if vendor.delay is not None:
            self.stubs[vendor.delay] = lambda: 0
        if vendor is LATER:
            self.stubs.update({0x1fddc: lambda: RATE, 0x28c80: self.read_bset})
        self.uc.hook_add(UC_HOOK_CODE, self.step)

    def r(self, register: int) -> int:
        return self.uc.reg_read(register)

    def w(self, register: int, value: int) -> None:
        self.uc.reg_write(register, value)

    def word(self, address: int) -> int:
        return int.from_bytes(self.uc.mem_read(address, 4), "little")

    def is_active(self) -> int:
        channel = self.r(UC_ARM_REG_R0)
        require(channel < 4, "unmodelled channel index")
        return (self.active >> channel) & 1

    def ddrc_target(self) -> tuple[int, int]:
        register, channel = self.r(UC_ARM_REG_R0), self.r(UC_ARM_REG_R1)
        require(register in DDR_REGISTERS and channel < 4 and self.active & (1 << channel),
                f"unexpected DDRC I/O {channel=} {register=:#x}")
        return channel, register

    def read_ddr(self) -> int:
        channel, reg = self.ddrc_target()
        self.ddrc_reads += 1
        val = self.ddr[channel, reg]
        if reg == BIST_CONTROL:
            if self.passed[channel] and self.completed & (1 << channel):
                self.pass_reads |= 1 << channel
            return (val & ~0x100) | (int(self.passed[channel]) << 8)
        if reg == BIST_DONE:
            self.polls[channel] += 1
            if self.done[channel]:
                self.completed |= 1 << channel
            elif self.vendor == MS_R1 and self.polls[channel] == 64:
                # The MS-R1 loop at 0x265fe has no local timeout. Bound only the simulation.
                self.stopped = "host-poll-limit"
                self.uc.emu_stop()
            return int(self.done[channel])
        return val

    def write_ddr(self) -> int:
        channel, reg = self.ddrc_target()
        value = self.r(UC_ARM_REG_R2)
        old = self.ddr[channel, reg]
        self.ddr[channel, reg] = value
        if reg == INLINE_MODE:
            self.events.append(("inline-mode", channel, (value >> 24) & 3))
        if reg == BIST_MODE:
            self.events.append(("bist-mode", channel, value & 7))
        if reg == BIST_CONTROL and (value & 1) and not (old & 1):
            bit = 1 << channel
            require(self.ddr[channel, BIST_MODE] & 7 == 4 and not self.started & bit,
                    "unexpected or repeated mode-4 start")
            self.started |= bit
            self.done[channel] = not bool(self.timeouts & bit)
            self.passed[channel] = self.done[channel] and not bool(self.fails & bit)
            self.events.append(("bist-start", channel, 1))
        if reg == BIST_CONTROL and not (value & 1):
            self.passed[channel] = False
        if reg == BIST_ACK:
            require(value == 1, "unexpected BIST acknowledgement value")
            self.events.append(("bist-ack", channel, int(self.done[channel])))
            self.done[channel] = False
        return 0

    def log_timeout(self) -> int:
        require(self.r(UC_ARM_REG_R0) == 0x8000, "unexpected DDR log class")
        return 0

    def capture_uart(self, verbosity: int) -> bytearray:
        """Run the SE formatter and UART writer with a ready synthetic FIFO. Bypass RAM logging."""
        del self.stubs[self.vendor.log]
        self.stubs[self.vendor.ram_log] = lambda: 0
        self.uc.mem_map(0xb0030000, 0x1000)
        self.uc.mem_write(0xb0030208, verbosity.to_bytes(4, "little"))
        self.uc.mem_write(self.vendor.uart_enable, (1).to_bytes(4, "little"))
        self.uc.mem_map(SE_UART2, 0x1000)
        result = bytearray()

        def tx(_uc, _access, addr, size, value, _data):
            require(addr == SE_UART2 and size == 4, "unexpected SE UART write")
            result.append(value)

        self.uc.hook_add(UC_HOOK_MEM_WRITE, tx, begin=SE_UART2, end=SE_UART2 + 0xfff)
        return result

    def read_bset(self) -> int:
        require(self.r(UC_ARM_REG_R0) == 0x1007 and self.r(UC_ARM_REG_R2) == 0x2d,
                "unexpected DDR stored block getter")
        self.bset_reads += 1
        self.uc.mem_write(self.r(UC_ARM_REG_R1), bytes(self.uc.mem_read(BSET, 0x2d)))
        return 0

    def step(self, uc: Uc, pc: int, _width: int, _user_data: object) -> None:
        offset = pc - SE_BASE + SE_FILE_OFFSET
        if offset == self.vendor.read_link:
            # FSP2 predicate reads FEAT +0x0f / BSET +0x20 (MemRdLEcc) on eligible DRAM.
            require(self.r(UC_ARM_REG_R0) == 2, "unexpected read Link ECC selector")
            self.events.append(("read-link-query", -1, 2))
        if offset == self.vendor.log and self.r(UC_ARM_REG_R0) == 0x8000:
            self.events.append(("bist-timeout-log-call", -1, 1))
        if offset == self.vendor.bist_entry:
            require(self.r(UC_ARM_REG_R0) == self.active and self.word(self.r(UC_ARM_REG_SP) + 4) == 4,
                    "unexpected mode or active mask into vendor BIST")
        if offset == self.vendor.bist_return_to_wrapper:
            mask = self.r(UC_ARM_REG_R0)
            self.bist_masks.append(mask)
            self.events.append(("bist-return", -1, mask))
            if self.guard and not priming_passed(self.active, self.started, self.completed, self.pass_reads, mask):
                self.stopped = "priming-rejected"
                uc.emu_stop()
        if stub := self.stubs.get(offset):
            self.w(UC_ARM_REG_R0, stub())
            self.w(UC_ARM_REG_PC, self.r(UC_ARM_REG_LR))

    def run(self, entry: int, *, until: int = RETURN, out: int = 0) -> None:
        self.w(UC_ARM_REG_R0, out)
        self.w(UC_ARM_REG_SP, STACK)
        self.w(UC_ARM_REG_LR, RETURN | 1)
        try:
            self.uc.emu_start(address(entry) | 1, until, timeout=10_000_000, count=2_000_000)
        except UcError as exc:
            raise RuntimeError(f"vendor slice stopped at BL1 offset {self.r(UC_ARM_REG_PC)-SE_BASE+SE_FILE_OFFSET:#x}") from exc
        require(self.stopped is not None or self.r(UC_ARM_REG_PC) == until,
                "vendor slice did not reach its selected boundary")


def priming(bl1: bytes, vendor: Vendor) -> list[dict]:
    results = []
    for name, active, inline, failed, timed_out in (
        ("off", 15, False, 0, 0),
        ("pass", 15, True, 0, 0),
        ("mixed-failed", 15, True, 4, 0),
        ("mixed-timeout", 15, True, 0, 2),
        ("sparse-active", 5, True, 0, 0),
    ):
        model = DriverRun(bl1, vendor, active, inline=inline, fails=failed, timeouts=timed_out)
        serial = model.capture_uart(3) if timed_out and vendor != MS_R1 else None
        model.run(vendor.wrapper)
        channels = [ch for ch in range(4) if active & (1 << ch)]
        mode_writes = [(ch, mode) for kind, ch, mode in model.events if kind == "inline-mode"]
        if vendor == MS_R1 and timed_out:
            require(model.stopped == "host-poll-limit" and not model.bist_masks and model.polls == [1, 64, 0, 0]
                    and mode_writes == [(ch, 1) for ch in channels], "unexpected MS-R1 polling path")
            results.append({"case": name, "stop": model.stopped, "polls": model.polls, "mode_writes": mode_writes})
            continue
        require(not model.stopped, f"{name}: unexpected early stop")
        if serial is not None:
            require(serial == b"Channel 1 bist timeout\r\n", f"unexpected SE timeout output {serial!r}")
        want_modes = [(ch, mode) for mode in (1, 3) for ch in channels] if inline else []
        require(mode_writes == want_modes, f"{name}: unexpected Inline mode sequence {mode_writes}")
        mode4 = [(ch, mode) for kind, ch, mode in model.events if kind == "bist-mode"]
        require(mode4 == ([(ch, 4) for ch in channels] if inline else []), f"{name}: unexpected BIST sequence")
        require(model.bist_masks == ([failed | timed_out] if inline else []), f"{name}: wrong firmware failure mask")
        requested = active if inline else 0
        require(model.started == requested and model.completed == requested & ~timed_out
                and model.pass_reads == requested & ~(failed | timed_out), f"{name}: incomplete BIST observation")
        expected_acks = [(ch, int(not bool(timed_out & (1 << ch)))) for ch in channels] if inline else []
        require([(ch, done) for evt, ch, done in model.events if evt == "bist-ack"] == expected_acks,
                f"{name}: incorrect ACK sequence")
        require(sum(evt == "bist-timeout-log-call" for evt, _ch, _value in model.events) == timed_out.bit_count(),
                f"{name}: wrong number of timeout log calls")
        require(sum(evt == "read-link-query" for evt, _ch, _value in model.events) == int(not inline),
                f"{name}: unexpected FSP2 read Link ECC query")
        for ch, mode in want_modes:
            marker = model.events.index(("inline-mode", ch, mode))
            started = model.events.index(("bist-start", ch, 1))
            returned = model.events.index(("bist-return", -1, failed | timed_out))
            require(marker < started < returned if mode == 1 else started < returned < marker,
                    "invalid Inline mode/BIST order")
        observed = {ch: {"inline_mode": (model.ddr[ch, INLINE_MODE] >> 24) & 3} for ch in channels}
        evidence = inline_ecc_evidence(observed, {"channel_mask": active})
        require(evidence["mode_coverage"] == "complete" and evidence["effective_protection"] == "unknown",
                "host decoder promoted model register values to effective protection")
        # Contrast the original path with an interlock at the return instruction. No SE bytes change.
        guarded = DriverRun(bl1, vendor, active, inline=inline, fails=failed, timeouts=timed_out, guard=True)
        quiet = guarded.capture_uart(1)
        guarded.run(vendor.wrapper)
        require(not quiet, f"{name}: unexpected level-1 UART output {quiet!r}")
        rejected = bool(failed | timed_out)
        require(guarded.stopped == ("priming-rejected" if rejected else None)
                and guarded.events == (model.events[:-len(channels)] if rejected else model.events),
                f"{name}: interlock did not isolate the final mode transition")
        results.append({"case": name, "active": active, "completion_failures": failed,
                        "timeout_channels": timed_out, "bist_failure_masks": model.bist_masks,
                        "observed_done": model.completed, "observed_pass": model.pass_reads,
                        "model_interlock": guarded.stopped or "continued",
                        "model_uart_level_1": quiet.decode("ascii"),
                        "model_uart_level_3": serial.decode("ascii") if serial is not None else None,
                        "mode_writes": mode_writes, "polls": model.polls,
                        "bist_span_words_3d0": {ch: model.ddr[ch, 0x3d0] for ch in channels} if inline else {},
                        "timeout_log_calls": timed_out.bit_count(), "decoder": evidence})
    return results


def irq_telemetry(bl1: bytes, vendor: Vendor) -> dict:
    """Trace the actual SE interrupt handler on saved synthetic channel-2 causes."""
    ce, ue, link = 0x438, 0x428, 0x2a8
    status, ack = 0x580, 0x5a4
    causes = 0x03 | 0x04 | 0x800
    observed = {}
    for inline, level in ((True, 1), (True, 0), (False, 3)):
        model = DriverRun(bl1, vendor, 0xf, inline=inline)
        serial = model.capture_uart(level)
        # Execute only the TX/RX decision after the AP release sequence. Link ECC is off.
        model.uc.mem_write(vendor.uart_enable + 4, (1).to_bytes(4, "little"))
        model.run(vendor.release_tail, until=address(vendor.release_tail + 10))
        require(model.word(vendor.uart_enable) == int(inline)
                and model.word(vendor.uart_enable + 4) == int(not inline), "unexpected SE UART handoff")
        pending = causes
        trace = []

        def read() -> int:
            reg = model.r(UC_ARM_REG_R0)
            require(model.r(UC_ARM_REG_R1) == 2, "unexpected SE IRQ channel")
            if reg in (0x57c, 0x584, 0x58c, 0x590, 0x594, 0x598, 0x59c):
                return 0
            if reg == status:
                return pending
            require(reg in range(ue, ce + 16, 4) or reg in range(link, link + 16, 4) or reg == ack,
                    f"unexpected SE IRQ read {reg:#x}")
            trace.append(("read", reg))
            return reg if ue <= reg < ce + 16 else 0

        def write() -> int:
            nonlocal pending
            require(model.r(UC_ARM_REG_R1) == 2 and model.r(UC_ARM_REG_R0) == ack, "unexpected SE IRQ write")
            mask = model.r(UC_ARM_REG_R2)
            pending &= ~mask  # Model write-one-to-clear. Does not establish real latch behaviour.
            trace.append(("ack", mask))
            return 0

        model.stubs.update({vendor.register_read: read, vendor.register_write: write})
        model.uc.mem_write(CONFIG, b"\x02")
        model.run(vendor.irq, out=2 if vendor == MS_R1 else CONFIG)
        expected = []
        for base, mask in ((ce, 3), (ue, 4), (link, 0x800)):
            expected.extend(("read", base + offset) for offset in (0, 4, 8, 12))
            expected.extend((("read", ack), ("ack", mask)))
        require(not pending and trace == expected, f"unexpected SE IRQ order {trace}")
        if inline and level:
            for token in (b"CH2 DDRC IRQ IECC_SBE", b"IECC_DBE", b"ECC_SBE_RD", b"0x00000438", b"0x00000428"):
                require(token in serial, f"missing SE UART output {token!r} in {serial!r}")
        else:
            require(not serial, "muted SE UART emitted data")
        observed[f"inline_{int(inline)}_level_{level}"] = serial.decode("ascii")
    return {"model_uart_base": SE_UART2, "synthetic_status": causes, "trace": trace, "output": observed}


def later_overrides(bl1: bytes) -> list[dict]:
    """Trace the named IECC check helpers. Intercept the entire BSET writer."""
    results = []
    for entry, enabled in ((0x29768, 1), (0x297b8, 0)):
        for status in (0, 1):
            model = DriverRun(bl1, LATER, 15, inline=False)
            original = bytes(range(43)) + b"\xff\x55"
            model.uc.mem_write(BSET, original)
            submitted = []

            def submit() -> int:
                require(model.r(UC_ARM_REG_R0) == 0x1007 and model.r(UC_ARM_REG_R2) == len(original),
                        "unexpected SE configuration write")
                submitted.append(bytes(model.uc.mem_read(model.r(UC_ARM_REG_R1), len(original))))
                return status

            model.stubs[0x28fa8] = submit
            model.run(entry)
            require(model.bset_reads == 1 and submitted == [original[:0x2b] + bytes([enabled]) + original[0x2c:]],
                    "unexpected change outside the Inline override")
            require(not model.events and not model.ddrc_reads and not model.ddr,
                    "override helper accessed a controller")
            require(model.r(UC_ARM_REG_R0) == status, "override helper lost the writer result")
            results.append({"entry": entry, "requested_override": enabled, "model_writer_result": status})
    return results


def later_policy(bl1: bytes) -> tuple[list[dict], list[dict]]:
    dfs = []
    for inline, requested, rate, expected in (
        (False, 0, 1600, 5), (False, 1, 1000, 5), (False, 1, 1600, 7), (True, 1, 1600, 5),
    ):
        model = DriverRun(bl1, LATER, 15, inline=inline)
        model.uc.mem_write(FEATURE + 0x1a, bytes([requested]))
        model.uc.mem_write(RATE, rate.to_bytes(2, "little"))
        model.w(UC_ARM_REG_R4, 0)
        # Tail of the real register writer: it calls the real DFS predicate and writes +0x2034.
        model.run(0x22328, until=address(0x2233e))
        require(model.ddr[0, FREQ_MAP] == expected, "unexpected feature-to-frequency-map result")
        dfs.append({"inline": inline, "requested_dfs": requested, "model_rate": rate,
                    "programmed_freq_map": expected})

    getter = []
    for stored, actual_mode in ((0xff, 3), (1, 0), (0, 3)):
        model = DriverRun(bl1, LATER, 15, inline=False)
        model.ddr[0, INLINE_MODE] = actual_mode << 24
        model.uc.mem_write(BSET + 0x2b, bytes([stored]))
        output = BSET + 0x80
        model.run(0x29724, out=output)
        require(model.word(output) == stored and model.r(UC_ARM_REG_R0) == 0,
                "unexpected stored Inline feature getter return")
        require(not model.events and not model.ddrc_reads and model.bset_reads == 1,
                "stored getter performed unexpected modelled I/O")
        getter.append({"BSET_Inline_override": stored, "unread_controller_mode": actual_mode,
                       "returned": model.word(output)})
    return dfs, getter


def load(path: Path, vendor: Vendor) -> bytes:
    if vendor == MS_R1:
        with path.open("rb") as source:
            data = source.read(6288063)
        require(sha256(data).hexdigest() == vendor.flash_sha256, "unexpected April MS-R1 raw update image")
        require(flash_report(data)["bl1"]["se_window_sha256"] == vendor.se_sha256, "unexpected vendor SE window")
        return extract_bl1(data, str(path))
    if path.suffix == ".zip":
        with ZipFile(path) as archive:
            members = [entry for entry in archive.infolist() if entry.filename.endswith("/cix_flash_all.bin")]
            require(len(members) == 1, "expected exactly one full SPI image in the archive")
            require(members[0].file_size == 0x800000, "the full SPI image must be exactly 8 MiB")
            data = archive.read(members[0])
    else:
        with path.open("rb") as source:
            data = source.read(0x800001)
        require(len(data) == 0x800000, "the full SPI image must be exactly 8 MiB")
    require(sha256(data).hexdigest() == vendor.flash_sha256, "unexpected exact full SPI identity")
    bl1 = extract_bl1(data, str(path))
    require(identity(bl1)["se_window_sha256"] == vendor.se_sha256, "unexpected vendor SE window")
    facts = flash_report(data)
    require(facts["flash"]["entries"][3]["sha256"] ==
            "db2e08be38b5784ee975e5d19a5224cb6600abbd162bb9cedc8e0051f7869c0a",
            "unexpected DDR profile bytes")
    return bl1


def qualified_image(receipt: Path, root: Path) -> dict:
    """Re-use a verified CI image only if the exact SE and DDR inputs also match."""
    data = json.loads(receipt.read_text())
    require(data.get("firmware_chain_verified") is True, "unverified firmware receipt")
    vendor = {"1.2.4+fixes": LEGACY, "1.3.3+fixes": LATER}.get(data.get("version"))
    require(vendor is not None, "unsupported vendor generation")
    path = (root / data["image"]).resolve()
    require(path.is_relative_to(root.resolve()), "image outside the verified output")
    bl1 = load(path, replace(vendor, flash_sha256=data["sha256"]))
    require(sha256(bl1).hexdigest() == data["bl1_sha256"], "inconsistent BL1 receipt")
    validate_unicorn()
    result = {"scope": "Vendor SE slices with modelled I/O, no physical coverage",
              "unicorn_version": UNICORN_VERSION, "image_sha256": data["sha256"],
              "se_sha256": vendor.se_sha256, "cases": priming(bl1, vendor),
              "irq_telemetry": irq_telemetry(bl1, vendor)}
    if vendor == LATER:
        result["dfs"], result["stored_getter"] = later_policy(bl1)
        result["override_helpers"] = later_overrides(bl1)
    return result


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", type=Path,
                        help="maintained O6 1.2.4 vendor-component SPI image or its CI ZIP")
    parser.add_argument("--later", type=Path,
                        help="maintained O6 1.3.3 vendor-component SPI image or its CI ZIP")
    parser.add_argument("--ms-r1", type=Path, help="compare the separate MGP1WSB_20260429 raw update image")
    parser.add_argument("--receipt", type=Path, help="verified packaged firmware CI receipt")
    parser.add_argument("--output", type=Path, help="root of the verified CI image")
    args = parser.parse_args()
    try:
        if args.ms_r1 and not (args.legacy or args.later or args.receipt or args.output):
            result = probe_ms_r1(args.ms_r1)
        elif args.receipt and args.output and not (args.legacy or args.later or args.ms_r1):
            result = qualified_image(args.receipt, args.output)
        elif args.legacy and args.later and not (args.receipt or args.output or args.ms_r1):
            result = probe(args.legacy, args.later)
        else:
            parser.error("supply --legacy and --later, --receipt and --output, or --ms-r1")
    except (AssertionError, RuntimeError, ValueError, OSError, BadZipFile) as exc:
        parser.exit(1, f"Inline ECC probe: {exc}\n")
    print(json.dumps(result, indent=2))


def probe_ms_r1(image: Path) -> dict:
    bl1 = load(image, MS_R1)
    validate_unicorn()
    return {"scope": "April MS-R1 SE slices with modelled I/O, no physical coverage",
            "unicorn_version": UNICORN_VERSION, "image_sha256": MS_R1.flash_sha256, "se_sha256": MS_R1.se_sha256,
            "cases": priming(bl1, MS_R1), "irq_telemetry": irq_telemetry(bl1, MS_R1)}


def probe(legacy_image: Path, later_image: Path) -> dict:
    legacy, later = load(legacy_image, LEGACY), load(later_image, LATER)
    validate_unicorn()
    dfs, getter = later_policy(later)
    return {
        "unicorn_version": UNICORN_VERSION,
        "legacy": {"flash_sha256": LEGACY.flash_sha256, "se_sha256": LEGACY.se_sha256,
                   "cases": priming(legacy, LEGACY), "irq_telemetry": irq_telemetry(legacy, LEGACY)},
        "later": {"flash_sha256": LATER.flash_sha256, "se_sha256": LATER.se_sha256,
                  "cases": priming(later, LATER), "irq_telemetry": irq_telemetry(later, LATER),
                  "dfs": dfs, "stored_getter": getter, "override_helpers": later_overrides(later)},
        "geometry_projection_32_gib": {str(inline): map_model(32, inline, False) for inline in (False, True)},
        "scope": "Exact SE CPU slices; synthetic configuration, channel, MMIO, delay and log helpers. "
                 "Demonstrates software control flow only; no physical DDR, range, correction, rate or retention evidence.",
    }


if __name__ == "__main__":
    main()
