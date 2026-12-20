#!/usr/bin/env python3
"""Shared Orion CDCB decoder and explicit vendor-SE Inline ECC request."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

ECC_FIELDS = ("MemIEcc", "MemRdLEcc", "MemWrLEcc")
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
BLOCK_SIGNATURES = dict(enumerate(
    (b"BDGM", b"CONF", b"FEAT", b"MSPD", b"BCL4", b"BCL5", b"PADC", b"BSET",
     b"DQMP", b"BDMP", b"TLDF", b"TNOP"), 0x1000,
))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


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
    return {"sha256": sha256(data).hexdigest(), "version": f"{major}.{minor}", "cdcb_offset": 0x20,
            "quick_se_log_level_raw": (data[7] >> 3) & 0xf,
            "cdcb_length": size, "header_checksum": cdcb[0x11], "feature_hash": feat_hash,
            "trailing_bytes": len(data) - size - 0x20, "directory": directory,
            "bset": bset[0], "features": features, "profiles": configs}


def request(config: bytes, inline: int) -> bytes:
    """Set exactly the one-byte override and its block checksum, like ExportBset."""
    require(type(inline) is int and inline in (0, 1), "expected explicit disable or enable")
    cfg = memory_config(config)
    bset, features = cfg["bset"], cfg["features"]
    require(cfg["version"] == "2.0" and len(features) == 1 and features[0]["board_mask"] == 0xffff,
            "unreviewed memory configuration")
    require(not bset["unknown_policy_encodings"] and not features[0]["unknown_policy_encodings"]
            and all(v == (0xffff if k == "MemFreq" else 0xff) for k, v in bset["overrides"].items())
            and all(features[0]["defaults"][k] == 0 for k in (*ECC_FIELDS, "MbistEn")),
            "expected pristine BSET and disabled ECC/MBIST defaults")
    off = bset["offset"]
    out = bytearray(config)
    out[off + 0x2b] = inline
    out[off + 10] = 0
    out[off + 10] = (0xff - sum(out[off:off + bset["length"]])) & 0xff
    observed = memory_config(out)
    require(observed["bset"]["overrides"] == {**bset["overrides"], "MemIEcc": inline}
            and observed["feature_hash"] == cfg["feature_hash"]
            and [i for i, (a, b) in enumerate(zip(config, out, strict=True)) if a != b] == [off + 10, off + 0x2b],
            "unexpected configuration delta")
    return bytes(out)


def verify(image: bytes, selection: str, original: bytes | None = None) -> dict:
    """Check the packaged request separately from the mandatory vendor-chain check."""
    require(selection in ("true", "false") and len(image) == 0x800000, "explicit full SPI image required")
    headers = [i for i in (0x100000, 0x200000) if image[i:i+4] == b"\xaa\x55\xaa\x55"]
    require(len(headers) == 1, "expected one SPI directory")
    hdr, = headers
    _, version, count, flags = struct.unpack_from("<4I", image, hdr)
    require(version == 1 and not flags and 1 <= count <= 128, "invalid SPI header")
    slots = {}
    ranges = [(hdr, hdr + 16 * (1 + count))]
    for n in range(1, count + 1):
        kind, start, size, flags = struct.unpack_from("<4I", image, hdr + 16*n)
        end = start + size
        require(kind not in slots and not flags and end <= len(image), "invalid SPI entry")
        if size:
            require(all(start >= hi or end <= lo for lo, hi in ranges), "overlapping SPI entries")
            ranges.append((start, end))
        slots[kind] = (start, image[start:end])
    require(1 in slots and 3 in slots, "missing bootloader or memory configuration")
    se = sha256(slots[1][1][0x1000:0x52000]).hexdigest()
    address, data = slots[3]
    require(se in {"1df4ec5da0595da2b3fe3d21a411d25b66481eb5127f8b69a4090cc46a26285d",
                   "ec76b91419856f3a76da35afd3ba558a40f525af6c517d7fe4783e7bf96070d5"}
            and address in (0x3f8000, 0x400000), "unexpected vendor SE or type-3 location")
    bset = memory_config(data)["bset"]
    offset = bset["offset"]
    if original is None:
        # Reconstruct the unselected control for verification on export.
        buf = bytearray(data)
        buf[offset + 0x2b] = 0xff
        buf[offset + 10] = 0
        buf[offset + 10] = (0xff - sum(buf[offset:offset + bset["length"]])) & 0xff
        original = bytes(buf)
    require(request(original, int(selection == "true")) == data, "packaged Inline ECC request mismatch")
    return {"MemIEcc": bset["overrides"]["MemIEcc"], "address": address, "se_sha256": se,
            "original_config_sha256": sha256(original).hexdigest(), "config_sha256": sha256(data).hexdigest(),
            "image_sha256": sha256(image).hexdigest(), "priming": "unknown", "protection": "unknown"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selection", choices=("true", "false"))
    parser.add_argument("config", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    # Only the private full-image temporary file is writable. Never edit
    # a cached configuration, vendor package, signed boot stage or live SPI.
    before = args.image.read_bytes()
    source = args.config.read_bytes()
    changed = request(source, int(args.selection == "true"))
    candidates = [i for i in (0x3f8000, 0x400000) if before[i:i+len(source)] == source]
    require(len(candidates) == 1, "generated DDR configuration absent or ambiguous")
    address, = candidates
    after = before[:address] + changed + before[address + len(source):]
    receipt = verify(after, args.selection, source)
    require(receipt["address"] == address, "wrong DDR directory address")
    args.image.write_bytes(after)
    require(args.image.read_bytes() == after, "temporary image readback mismatch")
    print(json.dumps(receipt, sort_keys=True))
