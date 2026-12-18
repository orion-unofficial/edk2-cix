#!/usr/bin/env python3
"""Inspect saved CIX DDR configuration, boot identity and diagnostic records."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import ReconstructionError
from build.validate_bootloader1 import FLASH_HEADERS, extract_bl1, read_image


SE_WINDOW = slice(0x1000, 0x52000)
SE_GENERATIONS = {
    "1df4ec5da0595da2b3fe3d21a411d25b66481eb5127f8b69a4090cc46a26285d": "radxa-legacy-cix-2026q1-metacomputing",
    "ec76b91419856f3a76da35afd3ba558a40f525af6c517d7fe4783e7bf96070d5": "radxa-later",
    "a6587fda681a495ad1afdbf3fda3157c68627c506865cb8dd0087045f5c87bbf": "minisforum-ms-r1-20260429",
}
# Diagnostic attribution only. This build halts before publishing CDOB.
INTERLOCK_WINDOW = "27838fdccd926515dd02f710b0a76b29e52b9c6246f815bbee7838858a49e2b8"
TRIAL_CONTROL = "e17005a66bc64d3aa8ec09253e48bb8e8491929f0d0a3392c0850a545b5f2b0f"
TRIAL_INLINE = "d89a26e947ab07841e7f6a1adb4bc812f79f274c4a01e62c93b29e9f27a6e94c"
SE_GENERATIONS.update({TRIAL_CONTROL: "orion-lab-control", TRIAL_INLINE: "orion-lab-inline"})
SETUP_GUID = "5e5b2abf-599a-4329-baa4-6d6eaaac8bc1"
SETUP_LAYOUTS = {"radxa-1.2": (0xea, 0x81), "radxa-1.3": (0xee, 0x82)}
ECC_FIELDS = ("MemIEcc", "MemRdLEcc", "MemWrLEcc")
SETUP_FIELDS = (
    "MemBreakPoint MemEyeScan MemHarvesting WckAlwaysOn DataMask RfmEn AutoPrechargeEn "
    "PbrEn MbistEn MbistMode MemWrLEcc MemRdLEcc PortPriority BdwP0Override BdwP0 "
    "BdwP1Override BdwP1 MemRPriorityP0Override MemRPriorityP0 MemWPriorityP0Override "
    "MemWPriorityP0 MemBdwOvflowP0 MemRPriorityP1Override MemRPriorityP1 "
    "MemWPriorityP1Override MemWPriorityP1 MemBdwOvflowP1 MemIEcc MemWrDbi MemRdDbi"
).split()
BSET_FIELDS = (
    "WckAlwaysOn DataMask RfmEn AutoPrechargeEn PbrEn PortPriority BdwP0 BdwP1 "
    "MbistEn MbistMode MemEyeScan MemBreakPoint MemHarvesting MemWrLEcc MemRdLEcc "
    "MemRPriorityP0 MemWPriorityP0 MemBdwOvflowP0 MemRPriorityP1 MemWPriorityP1 "
    "MemBdwOvflowP1 WrPostamble RdPostamble MemWrDbi MemRdDbi MemIEcc DdrIrqPrt"
).split()
FEAT_FIELDS = (
    "WckAlwaysOn DataMask AutoPrechargeEn PbrEn RfmEn SelBankInQ PortPriority BdwP0 BdwP1 "
    "AddressMode MbistEn MbistMode MemEyeScan MemBreakPoint MemWrLEcc MemRdLEcc "
    "MemRPriorityP0 MemWPriorityP0 MemBdwOvflowP0 MemRPriorityP1 MemWPriorityP1 "
    "MemBdwOvflowP1 TrainMode MemIEcc PeriodicTrain SSC DfsEn Reserved"
).split()
FIXED_PRIORITY_FIELDS = ("MemRPriorityP0", "MemWPriorityP0", "MemRPriorityP1", "MemWPriorityP1")
QOS_FIELDS = ("BdwP0", "BdwP1", "MemBdwOvflowP0", "MemBdwOvflowP1")
BLOCK_SIGNATURES = dict(enumerate(
    (b"BDGM", b"CONF", b"FEAT", b"MSPD", b"BCL4", b"BCL5", b"PADC", b"BSET",
     b"DQMP", b"BDMP", b"TLDF", b"TNOP"), 0x1000,
))
SNAPSHOT_CHANNEL = re.compile(r"channel\[([0-3])\]:\s*num=(\d+),\s*(?:0x)?[0-9a-fA-F]+")
SNAPSHOT_ROW = re.compile(
    r"offset\[(\d+)\]:\s*(0x[0-9a-fA-F]+),\s*type\[\1\]:\s*(0x[0-9a-fA-F]+),"
    r"\s*val\[\1\]:\s*(0x[0-9a-fA-F]+)"
)
MIB = 1 << 20
LOW_BASE, HIGH_BASE, LOW_MIB = 0x80000000, 0x8000000000, 30 * 1024


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def identity(bl1: bytes) -> dict:
    window = digest(bl1[SE_WINDOW]) if len(bl1) >= SE_WINDOW.stop else None
    return {"bytes": len(bl1), "sha256": digest(bl1), "se_window_sha256": window,
            "se_generation": SE_GENERATIONS.get(window, "unknown")}


def flash_report(data: bytes) -> dict:
    bl1 = extract_bl1(data, "SPI image")
    offset = next(offset for offset in FLASH_HEADERS if data[offset:offset + 4] == b"\xaa\x55\xaa\x55")
    _, version, count, _ = struct.unpack_from("<4I", data, offset)
    end = offset + 16 * (count + 1)
    entries = {}
    intervals = [(offset, end)]
    for kind, start, size, flags in struct.iter_unpack("<4I", data[offset + 16:end]):
        require(kind not in entries and not flags, f"invalid or repeated SPI entry {kind}")
        if size:
            require(all(start >= hi or start + size <= lo for lo, hi in intervals),
                    f"SPI entry {kind} overlaps a directory or entry")
            intervals.append((start, start + size))
        entries[kind] = {"offset": start, "size": size, "sha256": digest(data[start:start + size])}
    mem = entries.get(3)
    require(bool(mem and mem["size"]), "missing SPI type-3 memory configuration")
    start = mem["offset"]
    return {
        "flash": {"bytes": len(data), "sha256": digest(data), "directory_offset": offset,
                  "directory_version": version, "entries": entries},
        "bl1": identity(bl1),
        "memory_config": memory_config(data[start:start + mem["size"]]),
    }


def valid_checksum(data: bytes) -> bool:
    return sum(data) & 0xff == 0xff


def policy_encoding_issues(values: dict, allow_inherit: bool) -> dict:
    allowed = dict.fromkeys(ECC_FIELDS + ("MemWrDbi", "MemRdDbi"), (0, 1))
    allowed.update(MbistEn=(0, 1, 2), MbistMode=(0, 1, 2, 3, 4), PortPriority=(0, 1))
    return {field: values[field] for field, choices in allowed.items()
            if field in values and values[field] not in choices and not (allow_inherit and values[field] == 0xff)}


def memory_config(data: bytes) -> dict:
    require(len(data) >= 0x60 and data[0x20:0x24] == b"CDCB", "missing CDCB after quick configuration")
    major, minor, table, count = struct.unpack_from("<HHHB", data, 0x28)
    header_size, _, size = struct.unpack_from("<BBH", data, 0x30)
    cdcb = data[0x20:0x20 + size]
    require((major, minor) in {(1, 6), (2, 0)}, f"unsupported CDCB version {major}.{minor}")
    require(header_size == table == 0x40 and 0 < count and table + 4 * count <= len(cdcb) == size,
            "invalid CDCB header or directory bounds")
    require(valid_checksum(cdcb[:header_size]), "invalid CDCB header checksum")
    table_end = table + count * 4
    bset, features, configs, directory = [], [], [], []
    occupied = []
    feat_hash = 5381
    for kind, offset in struct.iter_unpack("<HH", cdcb[table:table_end]):
        require(table_end <= offset <= size - 16 and offset % 16 == 0, "invalid CDCB block offset")
        sig, _, length, check, compression, mask, _ = struct.unpack_from("<4sIHBBHH", cdcb, offset)
        end = offset + length
        aligned_end = (end + 15) & ~15
        require(16 <= length and aligned_end <= size and not compression, "invalid CDCB block size or compression")
        require(all(offset >= hi or aligned_end <= lo for lo, hi in occupied), "overlapping CDCB blocks")
        occupied.append((offset, aligned_end))
        require(kind not in BLOCK_SIGNATURES or sig == BLOCK_SIGNATURES[kind],
                f"CDCB block signature does not match ID {kind:#x}")
        block = cdcb[offset:end]
        require(valid_checksum(block), f"invalid {sig!r} block checksum at {offset + 0x20:#x}")
        info = {"id": kind, "signature": sig.decode("ascii", errors="backslashreplace"), "offset": offset + 0x20,
                "length": length, "board_mask": mask, "checksum": check}
        directory.append(info)
        if kind == 0x1007:
            require(length == 0x2d and mask == 0xffff, "unsupported BSET layout or board mask")
            values = {"MemFreq": struct.unpack_from("<H", block, 16)[0]}
            values.update(zip(BSET_FIELDS, block[18:], strict=True))
            bset.append({**info, "overrides": values, "unknown_policy_encodings": policy_encoding_issues(values, True)})
        elif kind == 0x1002:
            require(length == 0x2c, "unsupported FEAT layout")
            values = dict(zip(FEAT_FIELDS, block[16:], strict=True))
            features.append({**info, "defaults": values, "unknown_policy_encodings": policy_encoding_issues(values, False)})
            for byte in cdcb[offset:aligned_end]:
                feat_hash = (feat_hash * 33 + byte) & 0xffffffff
        elif kind == 0x1001:
            require(length == 0x18, "unsupported CONF layout")
            frequency, channels, dram, density, width, ranks = struct.unpack_from("<H5B", block, 16)
            configs.append({**info, "max_frequency_raw": frequency, "channel_mask": channels,
                            "dram_type": dram, "device_density_gbit": density, "device_width": width,
                            "ranks": ranks})
    require(len(bset) == 1 and bool(features), "expected one global BSET and at least one FEAT")
    stored_hash = struct.unpack_from("<I", data, 0x0c)[0]
    require(stored_hash == feat_hash, "FEAT hash does not match quick configuration")
    return {"sha256": digest(data), "version": f"{major}.{minor}", "cdcb_offset": 0x20,
            "quick_se_log_level_raw": (data[7] >> 3) & 0xf,
            "cdcb_length": size, "header_checksum": cdcb[0x11], "feature_hash": feat_hash,
            "trailing_bytes": len(data) - size - 0x20, "directory": directory,
            "bset": bset[0], "features": features, "profiles": configs}


def setup_variable(data: bytes, layout: str) -> dict:
    size, start = SETUP_LAYOUTS[layout]
    require(len(data) == size, f"{layout} requires a raw {size:#x}-byte PlatformSetupVar payload")
    values = {"MemFreq": struct.unpack_from("<H", data, start)[0]}
    values.update(zip(SETUP_FIELDS, data[start + 2:start + 2 + len(SETUP_FIELDS)], strict=True))
    return {"layout": layout, "name": "PlatformSetupVar", "guid": SETUP_GUID,
            "sha256": digest(data), "requests": values, "unknown_policy_encodings": policy_encoding_issues(values, True)}


def setup_differences(requests: dict, overrides: dict) -> dict:
    # The vendor updater keeps the inactive priority group's existing flash values.
    mode = requests["PortPriority"]
    retained = (set(FIXED_PRIORITY_FIELDS) if mode != 0 else set())
    if mode != 1:
        retained.update(QOS_FIELDS)
    expected = {}
    for field, value in requests.items():
        if field in overrides and field not in retained:
            selector = requests.get(field + "Override")
            expected[field] = 0xff if selector == 0 else value
    return {field: {"expected_bset": value, "observed_bset": overrides[field]}
            for field, value in expected.items() if value != overrides[field]}


def dram_ranges(available_mib: int) -> list[list[int]]:
    ranges = [[LOW_BASE, LOW_BASE + min(available_mib, LOW_MIB) * MIB]]
    if available_mib > LOW_MIB:
        ranges.append([HIGH_BASE, HIGH_BASE + (available_mib - LOW_MIB) * MIB])
    return ranges


def cdob_record(data: bytes) -> dict:
    require(len(data) == 24, "expected the exact 24-byte SMEM_INFO_MEM record")
    magic, major, minor, dram, channels, ranks, ecc, total, available, freq, _ = struct.unpack(
        "<4sHHBBBBIIH2s", data,
    )
    require(magic == b"CDOB" and (major, minor) == (1, 0), "unsupported CDOB signature or version")
    require(0 < available <= total, "impossible CDOB total or available capacity")
    return {"sha256": digest(data), "version": "1.0", "dram_type": dram, "channel_mask": channels,
            "ranks": ranks, "aggregate_ecc_type": ecc, "total_mib": total, "available_mib": available,
            "max_frequency_raw": freq, "orion_dram_ranges": dram_ranges(available)}


def map_model(capacity_gib: int, inline: bool, mte: bool) -> dict:
    """Four-channel cold-boot path in both inspected Orion SE generations."""
    total = capacity_gib * 1024
    if inline:
        total -= total // 8
    limited = min(total, LOW_MIB)
    available = limited - 64 - limited // 32 if mte else total
    return {"total_mib": total, "available_mib": available, "ranges": dram_ranges(available),
            "linear_dma_ceiling": LOW_BASE + available * MIB - 1}


def parse_snapshot(lines: list[str]) -> dict[int, list[dict]]:
    """Parse the CIX se_ddr_cleartext representation with no target access."""
    channels = {}
    rows = None
    count = 0
    for line in filter(None, map(str.strip, lines)):
        channel = SNAPSHOT_CHANNEL.fullmatch(line)
        if channel:
            require(rows is None or len(rows) == count, "short DDR snapshot channel")
            number, count = map(int, channel.groups())
            require(number not in channels and count <= 65536, "invalid DDR snapshot channel")
            rows = channels[number] = []
            continue
        row = SNAPSHOT_ROW.fullmatch(line)
        require(row is not None and rows is not None and len(rows) < count, "invalid DDR snapshot row")
        index, offset, kind, value = row.groups()
        require(int(index) == len(rows) and int(value, 16) <= 0xffffffff, "invalid DDR snapshot row index or value")
        rows.append({"offset": int(offset, 16), "type": int(kind, 16), "value": int(value, 16)})
    require(rows is not None and len(rows) == count, "missing or short DDR snapshot")
    return channels


def parse_binary_snapshot(data: bytes) -> dict[int, list[dict]]:
    """Decode an extracted CIX ddr_einfo record from the SE crash dump."""
    require(len(data) >= 4, "truncated DDR snapshot header")
    count, = struct.unpack_from("<I", data)
    require(0 < count <= 4, "invalid DDR snapshot channel count")
    channels = {}
    start = 4
    for _ in range(count):
        require(start + 8 <= len(data), "truncated DDR snapshot channel")
        rows, channel = struct.unpack_from("<II", data, start)
        start += 8
        end = start + rows * 12
        require(channel < 4 and channel not in channels and rows <= 65536 and end <= len(data),
                "invalid DDR snapshot channel or row count")
        channels[channel] = [{"offset": offset, "type": kind, "value": value}
                             for offset, kind, value in struct.iter_unpack("<III", data[start:end])]
        start = end
    require(start == len(data), "trailing data after DDR snapshot record")
    return channels


def saved_word(rows: list[dict], channel: int, register_type: int, offset: int) -> int | None:
    values = [row["value"] for row in rows if row["type"] == register_type and row["offset"] == offset]
    require(len(values) <= 1, f"ambiguous DDR snapshot channel {channel} offset {offset:#x}")
    return values[0] if values else None


def ecc_status_candidates(channels: dict, register_type: int) -> dict:
    """Decode saved DDRC status using the CIX BSP and SE IRQ table. Preserve absent evidence."""
    result = {}
    for channel, rows in channels.items():
        status = saved_word(rows, channel, register_type, 0x580)
        if status is None:
            result[channel] = None
            continue
        # The BSP prefers CE on a simultaneous CE/UE. The SE visits both banks.
        capture = {}
        for kind, mask, base in (("ce", 3, 0x438), ("ue", 12, 0x428)):
            if status & mask:
                low = saved_word(rows, channel, register_type, base)
                high = saved_word(rows, channel, register_type, base + 4)
                capture[kind] = None if low is None or high is None else ((high & 0xff) << 32) | low
        flags = {
            0: "inline_ce", 1: "inline_multiple_ce", 2: "inline_ue", 3: "inline_multiple_ue",
            6: "writeback_failed", 7: "scrub_complete", 8: "scrub_read_ce",
            9: "link_write_sbe", 10: "link_write_dbe", 11: "link_read_sbe",
            12: "link_read_dbe", 13: "link_rmw_read_dbe",
        }
        result[channel] = {"raw": status, "causes": [name for bit, name in flags.items() if status & (1 << bit)],
                           "unclassified_bits": status & ~sum(1 << bit for bit in flags),
                           "candidate_controller_addresses": capture}
    return result


def remap_windows(words: list[int]) -> list[tuple[int, int]]:
    """Decode CTL555..570 for the reviewed four-channel configuration."""
    require(len(words) == 16 and all(0 <= w <= 0xffffffff for w in words), "missing or invalid DDRC remap words")
    require(words[-1] == 0x1ff, "remap disabled or unexpected last address")
    values = [lo + (hi << 32) for lo, hi in zip(words[::2], words[1::2])]
    values[-1] &= 0xffffffffff
    local = [(lo, hi + 1) for lo, hi in zip(values[:4:2], values[1:4:2])]
    require(local == [(0x20000000, 0x200000000), (0x2000000000, 0x4000000000)] and
            values[4:] == [0xffffffffff] * 4, "controller remap mismatch")
    return local


def saved_remap(channels: dict, register_type: int, cdob: dict | None) -> dict:
    """Compare saved controller routes. No inference about glue, BIST or covered pages."""
    result = {"state": "unknown", "controller_windows": {}, "protected_ranges": None}
    if not cdob or cdob["channel_mask"] != 15:
        return result
    for channel, rows in channels.items():
        words = [saved_word(rows, channel, register_type, n * 4) for n in range(555, 571)]
        if None in words:
            continue
        try:
            result["controller_windows"][channel] = remap_windows(words)
        except ValueError:
            result["state"] = "unexpected"
            return result
    if set(result["controller_windows"]) == set(range(4)):
        result["state"] = "matches_four_channel_model"
    return result


def controller_candidates(channels: dict, register_type: int) -> dict:
    result = {}
    for channel, rows in channels.items():
        fields = {}
        for offset, keys in {
            0x410: (("inline_mode", 24, 3),),
            0x268: (("read_link_fsp1", 8, 1), ("write_link_fsp1", 16, 1)),
            0x26c: (("read_link_fsp2", 16, 1), ("write_link_fsp2", 24, 1)),
        }.items():
            value = saved_word(rows, channel, register_type, offset)
            for name, shift, mask in keys:
                fields[name] = (value >> shift) & mask if value is not None else None
        result[channel] = fields
    return result


def inline_ecc_evidence(fields: dict[int, dict], cdob: dict | None) -> dict:
    """Report coverage of saved mode fields without inferring effective protection."""
    mask = cdob["channel_mask"] if cdob else None
    active = [channel for channel in range(4) if mask & (1 << channel)] if mask and mask <= 0xf else None
    modes = {channel: row["inline_mode"] for channel, row in fields.items() if row["inline_mode"] is not None}
    missing = None if active is None else [channel for channel in active if channel not in modes]
    return {
        "active_channels_from_cdob": active,
        "observed_modes": modes,
        "missing_active_channel_modes": missing,
        "mode_coverage": "unknown" if active is None else "partial" if missing else "complete",
        "effective_protection": "unknown",
    }


def se_uart_events(data: bytes) -> dict:
    """Recognise complete SE lines, keeping repeated reports and their byte offsets."""
    # UART2 is shared. Never join a partial event with a later boot, and do
    # not treat a timeout message as a positive priming or mode record.
    irq = re.compile(rb"CH([0-3]) DDRC IRQ (IECC_[SD]BE|ECC_[SD]BE_(?:RD|WR)|ECC_DBE_RMW)"
                     rb" detected\. st 0x([0-9a-fA-F]{1,8})\r?\n")
    timeout = re.compile(rb"Channel ([0-3]) bist timeout\r?\n")
    detail = re.compile(rb"\tError Detail: Inline ECC (Correctable|Uncorrectable) Error\r?\n"
                        rb"\t(0x[0-9a-fA-F]{8}) (0x[0-9a-fA-F]{8}) (0x[0-9a-fA-F]{8}) (0x[0-9a-fA-F]{8}) *\r?\n")
    events = []
    for start in re.finditer(rb"(?m)^(?:CH[0-3] DDRC IRQ (?:I?ECC_)|Channel [0-3] bist timeout)", data):
        offset = start.start()
        if match := timeout.match(data, offset):
            events.append({"offset": offset, "channel": int(match[1]), "event": "bist_timeout"})
        elif match := irq.match(data, offset):
            code = match[2].decode("ascii")
            inline = code.startswith("IECC_")
            row = {"offset": offset, "channel": int(match[1]), "event": code,
                   "domain": "inline" if inline else "link", "status": int(match[3], 16)}
            if inline:
                bank = detail.match(data, match.end())
                label = b"Correctable" if code == "IECC_SBE" else b"Uncorrectable"
                row["capture_words"] = ([int(word, 16) for word in bank.groups()[1:]]
                                        if bank and bank[1] == label else None)
            events.append(row)
        else:
            events.append({"offset": offset, "event": "unparsed"})
    return {"sha256": digest(data), "events": events, "effective_protection": "unknown"}


def se_uart_stops(data: bytes) -> list[dict]:
    """Screen a saved Radxa UART2 stream for reasons to stop and review the raw bytes."""
    stops = []
    # The outer SE logger brackets drv_ddr_init even on the early return path.
    # The inner drv_ddr_init messages and AP checkpoints cannot replace it.
    tag = rb"\[SE_FW\]# drv_ddr_init"
    markers = list(re.finditer(rb"(?m)^" + tag + rb" (start|end)\r?\n", data))
    if ([match[1] for match in markers] != [b"start", b"end"]
            or data.count(b"[SE_FW]# drv_ddr_init") != 2):
        stops.append({"reason": "missing_or_ambiguous_ddr_init_markers"})
    else:
        start, end = markers
        # Do not pair a partial boot with the tail of another. Stock AP progress
        # may use a different UART, so AP output after the markers is optional.
        prefixes = (b"[SE_FW]# CiX SE firmware Sky1", b"[SE_FW]# drv_soc_init_pre start")
        if (any(data.count(tag) > 1 or data.find(tag, start.end()) >= 0 for tag in prefixes)
                or data.find(b"PrePiStart", 0, end.start()) >= 0 or data.count(b"PrePiStart") > 1):
            stops.append({"reason": "mixed_boot_markers"})
        for hit in re.compile(rb"(?:ERROR|Error):|FATAL_ERROR").finditer(data, start.end(), end.start()):
            stops.append({"offset": hit.start(), "reason": "ddr_init_error"})

    # Look anywhere in the stream, including torn lines, interleaved AP output
    # and events after takeover. A generic IRQ can include scrub completion, so
    # require review without labelling every hit as a memory error.
    for reason, pattern in (
        ("inline_halt", rb"IECC halt"),
        ("ddrc_irq", rb"DDRC IRQ|Error Detail: (?:Inline|Link) ECC"),
        ("bist_failure", rb"(?:DDR|DDRC|PI) BIST failed|Channel [0-9] bist"),
        ("training_failure", rb"Training (?:[Ff]ailed|timeout)"),
    ):
        for hit in re.finditer(pattern, data):
            stops.append({"offset": hit.start(), "reason": reason})
    return stops


def interlock_halt(data: bytes) -> bool:
    """A confirmed halt never returns from drv_ddr_init or reaches the AP."""
    fields = (b"mask", b"start", b"done", b"pass", b"timeout", b"fail", b"stale")
    record = b" ".join(field + rb"=(?:0x)?[0-9a-fA-F]{1,8}" for field in fields)
    start = re.search(rb"(?m)^\[SE_FW\]# drv_ddr_init start\r?\n", data)
    halt = re.search(rb"(?m)^IECC halt " + record + rb"\r?\n", data)
    return bool(start and halt and start.end() <= halt.start() and data.count(b"IECC halt") == 1
                and data.count(b"[SE_FW]# drv_ddr_init") == 1 and b"PrePiStart" not in data
                and b"IECC primed" not in data)


def source_init(data: bytes, report: dict) -> dict:
    """Interpret a stopped SE's cold-init record, never a live or resumed memory map."""
    require(report.get("bl1", {}).get("se_window_sha256") in (INTERLOCK_WINDOW, TRIAL_INLINE),
            "priming record needs the matching source SE")
    require(len(data) == 136, "invalid OrionPrime length")
    version, size, phase, mask, start, bits, mib, link, launched, done, passed, timeout, failed, stale, *regs = (
        struct.unpack("<34I", data))
    require((version, size) == (1, 136), "unknown OrionPrime version")
    result = {"state": "unknown", "scope": "cold_initialisation_only", "effective_protection": "unknown",
              "controller_start": start, "address_bits": bits, "link_flags": link, "mask": mask,
              "launched": launched, "done": done, "passed": passed, "timeout": timeout, "failed": failed,
              "stale": stale, "status": regs[:4], "bist": regs[4:8], "control": regs[8:12],
              "ecc_status": regs[12:16], "final": regs[16:]}
    if phase == 4 or timeout or failed or stale or report["vendor_inline_ecc"]["state"] == "positively-failed":
        result["state"] = "positively-failed"
        return result
    if (report.get("se_uart", {}).get("stop_reasons") or phase != 3 or link > 3 or
            report.get("candidate_remap", {}).get("state") == "unexpected" or
            report.get("vendor_inline_ecc", {}).get("state") == "failure-observed" or
            (mask, launched, done, passed) != (15,) * 4 or start != 0x20000000 or not 20 <= bits <= 39):
        return result
    cdob = report.get("cdob", {})
    if (cdob.get("channel_mask") != mask or cdob.get("aggregate_ecc_type") != 5 or cdob.get("total_mib") != mib
            or mib != 4 * (1 << (bits - 20)) * 7 // 8):
        return result
    for ch in range(4):
        if (regs[ch] & 0xff0001 != 1 or regs[ch + 4] & 0x13f0100 != 0x1000100 | bits << 16
                or regs[ch + 8] & 0x3000fff != 1 << 24 or regs[ch + 12] != 0
                or regs[ch + 16] & 0x3000fff != 3 << 24):
            return result
    result["state"] = "active-verified"
    return result


def vendor_inline_ecc(report: dict, capacity_gib: int | None, same_boot: bool) -> dict:
    """Correlate passive observations. A final controller mode cannot attest priming."""
    def result(state, reason):
        return {"state": state, "reason": reason, "same_boot_asserted": same_boot,
                "priming_result": "failed" if state == "positively-failed" else "unknown",
                "effective_protection": "unknown"}

    bl1 = report.get("bl1", {})
    uart = report.get("se_uart", {})
    stops = {row["reason"] for row in uart.get("stop_reasons", [])}
    status = [row for row in report.get("candidate_ecc_status", {}).values() if row]
    # A vendor BIST timeout might also be optional MBIST. A controller
    # error is actionable, but says nothing about when priming completed.
    if same_boot and bl1.get("se_window_sha256") in (INTERLOCK_WINDOW, TRIAL_INLINE) and uart.get("interlock_halt"):
        return result("positively-failed", "source_interlock_halt")
    if stops & {"inline_halt", "bist_failure", "training_failure", "ddr_init_error"}:
        return result("failure-observed", "ddr_failure_in_capture")
    if any(event["event"] == "IECC_DBE" for event in uart.get("events", [])):
        return result("failure-observed", "inline_uncorrectable_in_capture")
    if any(row["raw"] & 0x4c for row in status):  # Inline UE, multiple UE or writeback failure
        return result("failure-observed", "inline_error_in_snapshot")
    if not same_boot:
        return result("unknown", "same_boot_not_confirmed")
    if report.get("candidate_remap", {}).get("state") == "unexpected":
        return result("unknown", "controller_remap_requires_review")
    # A scrub-complete flag carries no error by itself. Keep Link faults
    # and other pending errors under review independently of Inline mode.
    if stops or any(row["raw"] & ~0x80 for row in status):
        return result("unknown", "telemetry_requires_review")

    setup, cfg = report.get("setup_variable"), report.get("memory_config")
    if report.get("setup_bset_differences"):
        return result("inconsistent", "setup_differs_from_bset")
    if ((setup and setup["unknown_policy_encodings"]) or
            (cfg and any(block["unknown_policy_encodings"] for block in [cfg["bset"], *cfg["features"]]))):
        return result("unknown", "unrecognised_policy_encoding")
    request = setup["requests"]["MemIEcc"] if setup else None
    if cfg:
        request = cfg["bset"]["overrides"]["MemIEcc"]
        if request == 0xff:
            features = cfg["features"]
            request = (features[0]["defaults"]["MemIEcc"] if len(features) == 1 and
                       features[0]["board_mask"] == 0xffff else None)
    if request not in (0, 1):
        return result("unknown", "unresolved_inline_request")
    modes = report.get("inline_ecc_evidence", {}).get("observed_modes", {})
    if not modes:
        return result("requested" if request else "unknown", "no_controller_modes")
    cdob = report.get("cdob")
    if not cfg or not cdob or not capacity_gib:
        return result("unknown", "missing_configuration_or_geometry")
    generation = bl1.get("se_generation", "")
    if not generation.startswith("radxa-") or cfg["version"] != "2.0" or cdob["channel_mask"] != 0xf:
        return result("unknown", "unsupported_cold_boot_model")
    if set(modes) != set(range(4)):
        return result("unknown", "incomplete_channel_modes")
    if set(modes.values()) != {3 if request else 0}:
        return result("inconsistent", "mode_request_mismatch")
    # MemInitialResultOutput sets 5 for either Inline or Link ECC. Only
    # the contradiction is useful here. Validate rank and fitted capacity
    # against an explicit four-channel CONF, excluding autodetect sentinels.
    if cdob["aggregate_ecc_type"] not in (3, 5) or (request and cdob["aggregate_ecc_type"] != 5):
        return result("inconsistent", "aggregate_ecc_mismatch")
    if not 0 < cdob["max_frequency_raw"] <= min(3200, cfg["bset"]["overrides"]["MemFreq"]):
        return result("unknown", "unsupported_frequency")
    if not any(p["channel_mask"] == 0xf and p["dram_type"] == cdob["dram_type"] == 1
               and p["ranks"] == cdob["ranks"] in (1, 2) and p["device_width"] in (8, 16)
               and 4 * p["ranks"] * p["device_density_gbit"] * (32 // p["device_width"]) == capacity_gib * 8
               for p in cfg["profiles"]):
        return result("inconsistent", "no_matching_dram_profile")
    # MTE can hide a capacity deduction from AvailableSize. Require TotalSize too.
    expected = [map_model(capacity_gib, bool(request), mte) for mte in (False, True)]
    if not any(all(cdob[k] == model[k] for k in ("total_mib", "available_mib")) for model in expected):
        return result("inconsistent", "capacity_mismatch")
    return result("active-unverified" if request else "disabled", "request_geometry_and_modes_agree")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--flash", type=Path, help="saved SPI image with its firmware directory")
    source.add_argument("--memory-config", type=Path, help="extracted SPI type-3 entry")
    parser.add_argument("--bl1", type=Path, help="extracted BL1 from the same source as other captures")
    parser.add_argument("--setup-var", type=Path, help="raw PlatformSetupVar data, excluding attributes")
    parser.add_argument("--setup-layout", choices=SETUP_LAYOUTS)
    parser.add_argument("--cdob", type=Path, help="exact 24-byte SMEM_INFO_MEM record")
    parser.add_argument("--se-uart", type=Path, help="saved raw UART2 log from power-on")
    parser.add_argument("--check-se-uart", action="store_true",
                        help="exit nonzero on missing or mixed Radxa DDR init markers or known stop indications")
    parser.add_argument("--same-boot", action="store_true",
                        help="assert all supplied records are from one identified cold boot for passive correlation")
    parser.add_argument("--se-prime", type=Path, help="stopped source SE OrionPrime v1 cold record")
    parser.add_argument("--snapshot", type=Path, help="saved CIX DDR crash snapshot")
    parser.add_argument("--snapshot-format", choices=("cleartext", "binary"), default="cleartext",
                        help="ddr.txt or extracted ddr_einfo record (default: cleartext)")
    parser.add_argument("--snapshot-controller-type", type=lambda value: int(value, 0),
                        help="capture-provider-confirmed type of controller byte-offset rows")
    parser.add_argument("--capacity-gib", type=int, choices=(8, 12, 16, 24, 32, 48, 64),
                        help="predict four-channel Orion maps for all Inline ECC and MTE combinations")
    args = parser.parse_args(argv)
    if not any((args.flash, args.memory_config, args.bl1, args.setup_var, args.cdob,
                args.snapshot, args.se_uart, args.capacity_gib)):
        parser.error("specify at least one offline input or --capacity-gib")
    if bool(args.setup_var) != bool(args.setup_layout) or (args.flash and args.bl1):
        parser.error("pair --setup-var with --setup-layout and use at most one BL1 source")
    if args.se_prime and not args.same_boot:
        parser.error("--se-prime requires --same-boot")
    if args.check_se_uart and not args.se_uart:
        parser.error("--check-se-uart requires --se-uart")
    if args.snapshot_controller_type is not None and not args.snapshot:
        parser.error("--snapshot-controller-type requires --snapshot")
    if args.snapshot_controller_type is not None and not 0 <= args.snapshot_controller_type <= 0xffffffff:
        parser.error("--snapshot-controller-type must be an unsigned 32-bit integer")
    try:
        report = flash_report(read_image(args.flash)) if args.flash else {}
        if args.bl1:
            report["bl1"] = identity(read_image(args.bl1))
        if args.memory_config:
            report["memory_config"] = memory_config(read_image(args.memory_config))
        if args.setup_var:
            report["setup_variable"] = setup_variable(read_image(args.setup_var), args.setup_layout)
            if "memory_config" in report:
                report["setup_bset_differences"] = setup_differences(
                    report["setup_variable"]["requests"], report["memory_config"]["bset"]["overrides"],
                )
        if args.cdob:
            report["cdob"] = cdob_record(read_image(args.cdob))
        if args.se_uart:
            require(args.se_uart.is_file(), "supply a saved UART capture")
            uart = args.se_uart.read_bytes()
            report["se_uart"] = se_uart_events(uart)
            if args.check_se_uart or args.same_boot or args.snapshot_controller_type is not None:
                report["se_uart"].update(stop_reasons=se_uart_stops(uart), priming_result="unknown")
                if b"IECC halt" in uart:
                    report["se_uart"]["interlock_halt"] = interlock_halt(uart)
        if args.snapshot:
            data = read_image(args.snapshot)
            if args.snapshot_format == "binary":
                snapshot = parse_binary_snapshot(data)
            else:
                snapshot = parse_snapshot(data.decode("ascii").splitlines())
            report["snapshot"] = {"sha256": digest(data), "format": args.snapshot_format, "rows": snapshot}
            if args.snapshot_controller_type is not None:
                require(report.get("bl1", {}).get("se_generation", "unknown") != "unknown",
                        "controller field decoding requires a recognised SE identity from the same capture")
                fields = controller_candidates(snapshot, args.snapshot_controller_type)
                report["candidate_controller_fields"] = fields
                report["candidate_remap"] = saved_remap(snapshot, args.snapshot_controller_type, report.get("cdob"))
                report["candidate_ecc_status"] = ecc_status_candidates(snapshot, args.snapshot_controller_type)
                report["inline_ecc_evidence"] = inline_ecc_evidence(fields, report.get("cdob"))
        if args.capacity_gib:
            report["four_channel_orion_map_model"] = {
                f"inline_{int(inline)}_mte_{int(mte)}": map_model(args.capacity_gib, inline, mte)
                for inline in (False, True) for mte in (False, True)
            }
        if args.same_boot or args.snapshot_controller_type is not None:
            report["vendor_inline_ecc"] = vendor_inline_ecc(report, args.capacity_gib, args.same_boot)
            if args.se_prime:
                report["source_inline_initialisation"] = source_init(read_image(args.se_prime), report)
            if args.se_uart:
                report["se_uart"]["priming_result"] = report["vendor_inline_ecc"]["priming_result"]
    except (OSError, ValueError, ReconstructionError) as exc:
        print(f"DDR inspection: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(args.check_se_uart and bool(report["se_uart"]["stop_reasons"]))


if __name__ == "__main__":
    raise SystemExit(main())
