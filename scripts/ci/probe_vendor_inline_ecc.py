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
        Uc, UcError, UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB,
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
    optional_mbist: int
    delay: int
    log: int


LEGACY = Vendor(
    "a774e4750f039b5b49c40333971ec45abdd2fd256adc439b7c330ceccc096cc7",
    "1df4ec5da0595da2b3fe3d21a411d25b66481eb5127f8b69a4090cc46a26285d",
    0x1fcca, 0x1ca6c, 0x1fd5a, 0x1fcb8, 0x1fb20, 0x1fb48, 0x1f324, 0x1f41c,
    0x1ec32, 0x27340, 0x272c4,
)
LATER = Vendor(
    "bf8528701e132855803fd50c020db520a00d16cc244ea0f39ba8e69463914db3",
    "ec76b91419856f3a76da35afd3ba558a40f525af6c517d7fe4783e7bf96070d5",
    0x206b2, 0x1d454, 0x20742, 0x206a0, 0x20508, 0x20530, 0x1fd0c, 0x1fe04,
    0x1f61a, 0x22a68, 0x229ec,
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


class DriverRun:
    def __init__(self, bl1: bytes, vendor: Vendor, active: int, *, inline: bool,
                 fails: int = 0, timeouts: int = 0) -> None:
        self.vendor = vendor
        self.active = active
        self.fails = fails
        self.timeouts = timeouts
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
            vendor.optional_mbist: self.mbist,
            vendor.delay: lambda: 0,
            vendor.log: self.log_timeout,
        }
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
            return (val & ~0x100) | (int(self.passed[channel]) << 8)
        if reg == BIST_DONE:
            self.polls[channel] += 1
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

    def mbist(self) -> int:
        require(self.r(UC_ARM_REG_R0) == 2, "unexpected optional MBIST selector")
        self.events.append(("optional-mbist-request", -1, 0))
        return 0

    def log_timeout(self) -> int:
        require(self.r(UC_ARM_REG_R0) == 0x8000, "unexpected DDR log class")
        self.events.append(("bist-timeout-log-call", -1, 1))
        return 0

    def read_bset(self) -> int:
        require(self.r(UC_ARM_REG_R0) == 0x1007 and self.r(UC_ARM_REG_R2) == 0x2d,
                "unexpected DDR stored block getter")
        self.bset_reads += 1
        self.uc.mem_write(self.r(UC_ARM_REG_R1), bytes(self.uc.mem_read(BSET, 0x2d)))
        return 0

    def step(self, uc: Uc, pc: int, _width: int, _user_data: object) -> None:
        offset = pc - SE_BASE + SE_FILE_OFFSET
        if offset == self.vendor.bist_entry:
            require(self.r(UC_ARM_REG_R0) == self.active and self.word(self.r(UC_ARM_REG_SP) + 4) == 4,
                    "unexpected mode or active mask into vendor BIST")
        if offset == self.vendor.bist_return_to_wrapper:
            mask = self.r(UC_ARM_REG_R0)
            self.bist_masks.append(mask)
            self.events.append(("bist-return", -1, mask))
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
        require(self.r(UC_ARM_REG_PC) == until, "vendor slice did not reach its selected boundary")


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
        model.run(vendor.wrapper)
        channels = [ch for ch in range(4) if active & (1 << ch)]
        mode_writes = [(ch, mode) for kind, ch, mode in model.events if kind == "inline-mode"]
        want_modes = [(ch, mode) for mode in (1, 3) for ch in channels] if inline else []
        require(mode_writes == want_modes, f"{name}: unexpected Inline mode sequence {mode_writes}")
        mode4 = [(ch, mode) for kind, ch, mode in model.events if kind == "bist-mode"]
        require(mode4 == ([(ch, 4) for ch in channels] if inline else []), f"{name}: unexpected BIST sequence")
        require(model.bist_masks == ([failed | timed_out] if inline else []), f"{name}: wrong firmware failure mask")
        expected_acks = [(ch, int(not bool(timed_out & (1 << ch)))) for ch in channels] if inline else []
        require([(ch, done) for evt, ch, done in model.events if evt == "bist-ack"] == expected_acks,
                f"{name}: incorrect ACK sequence")
        require(sum(evt == "bist-timeout-log-call" for evt, _ch, _value in model.events) == timed_out.bit_count(),
                f"{name}: wrong number of timeout log calls")
        require(sum(evt == "optional-mbist-request" for evt, _ch, _value in model.events) == int(not inline),
                f"{name}: the optional MBIST selector is not isolated")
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
        results.append({"case": name, "active": active, "completion_failures": failed,
                        "timeout_channels": timed_out, "bist_failure_masks": model.bist_masks,
                        "mode_writes": mode_writes, "polls": model.polls,
                        "bist_span_words_3d0": {ch: model.ddr[ch, 0x3d0] for ch in channels} if inline else {},
                        "timeout_log_calls": timed_out.bit_count(), "decoder": evidence})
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
              "se_sha256": vendor.se_sha256, "cases": priming(bl1, vendor)}
    if vendor == LATER:
        result["dfs"], result["stored_getter"] = later_policy(bl1)
    return result


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", type=Path,
                        help="maintained O6 1.2.4 vendor-component SPI image or its CI ZIP")
    parser.add_argument("--later", type=Path,
                        help="maintained O6 1.3.3 vendor-component SPI image or its CI ZIP")
    parser.add_argument("--receipt", type=Path, help="verified packaged firmware CI receipt")
    parser.add_argument("--output", type=Path, help="root of the verified CI image")
    args = parser.parse_args()
    try:
        if args.receipt and args.output and not (args.legacy or args.later):
            result = qualified_image(args.receipt, args.output)
        elif args.legacy and args.later and not (args.receipt or args.output):
            result = probe(args.legacy, args.later)
        else:
            parser.error("supply --legacy and --later, or --receipt and --output")
    except (AssertionError, RuntimeError, ValueError, OSError, BadZipFile) as exc:
        parser.exit(1, f"Inline ECC probe: {exc}\n")
    print(json.dumps(result, indent=2))


def probe(legacy_image: Path, later_image: Path) -> dict:
    legacy, later = load(legacy_image, LEGACY), load(later_image, LATER)
    validate_unicorn()
    dfs, getter = later_policy(later)
    return {
        "unicorn_version": UNICORN_VERSION,
        "legacy": {"flash_sha256": LEGACY.flash_sha256, "se_sha256": LEGACY.se_sha256,
                   "cases": priming(legacy, LEGACY)},
        "later": {"flash_sha256": LATER.flash_sha256, "se_sha256": LATER.se_sha256,
                  "cases": priming(later, LATER), "dfs": dfs, "stored_getter": getter},
        "geometry_projection_32_gib": {str(inline): map_model(32, inline, False) for inline in (False, True)},
        "scope": "Exact SE CPU slices; synthetic configuration, channel, MMIO, delay and log helpers. "
                 "Demonstrates software control flow only; no physical DDR, range, correction, rate or retention evidence.",
    }


if __name__ == "__main__":
    main()
