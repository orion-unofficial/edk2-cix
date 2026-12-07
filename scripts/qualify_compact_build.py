#!/usr/bin/env python3
"""Measure the signed O6 compact pilot and check packaged network boot selection."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path
from struct import unpack_from
from uuid import UUID

from firmware_chain import parse_fip
from reconstruction_common import main_wrapper
from validate_firmware_ci_artifact import require, validate

LZMA_GUID = UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf").bytes_le
NETWORK_BOOT = {"UefiPxeBcDxe", "HttpBootDxe"}
RELEASE = "edk2-202611/radxa-1.3.3/unofficial"


def integer(data: bytes, offset: int, size: int) -> int:
    return int.from_bytes(data[offset:offset + size], "little")


def ffs_files(volume: bytes, start: int):
    require(volume[start + 40:start + 44] == b"_FVH", "expected a firmware volume")
    size = integer(volume, start + 32, 8)
    header = integer(volume, start + 48, 2)
    ext = integer(volume, start + 52, 2)
    require(56 <= header <= size and start + size <= len(volume), "invalid FV extent")
    if ext:
        require(56 <= ext <= size - 20, "invalid FV extension position")
        header = ext + integer(volume, start + ext + 16, 4)
        require(ext + 20 <= header <= size, "invalid FV extension extent")
    pos = start + ((header + 7) & ~7)
    end = start + size
    while pos + 24 <= end and volume[pos:pos + 24] != b"\xff" * 24:
        length = integer(volume, pos + 20, 3)
        require(24 <= length < 0xffffff and pos + length <= end, "unsupported or invalid FFS file")
        if volume[pos + 18] != 0xf0:
            yield volume[pos + 24:pos + length]
        pos = (pos + length + 7) & ~7


def sections(data: bytes):
    pos = 0
    while pos + 4 <= len(data):
        size = integer(data, pos, 3)
        require(4 <= size < 0xffffff and pos + size <= len(data), "unsupported or invalid FFS section")
        yield data[pos + 3], data[pos + 4:pos + size]
        pos = (pos + size + 3) & ~3


def contents(image: bytes) -> dict:
    headers = [pos for pos in (0x100000, 0x200000) if image[pos:pos + 4] == b"\xaa\x55\xaa\x55"]
    require(len(image) == 0x800000 and len(headers) == 1, "unexpected Orion flash image")
    header = headers[0]
    count = integer(image, header + 8, 4)
    require(1 <= count <= 128, "invalid flash entry count")
    entries = [unpack_from("<4I", image, header + 16 * i) for i in range(1, count + 1)]
    slots = [(pos, size) for kind, pos, size, flags in entries if kind == 7 and flags == 0]
    require(len(slots) == 1, "missing or duplicate signed BL33")
    [(offset, signed_size)] = slots
    require(0 < signed_size <= len(image) - offset, "signed BL33 falls outside the image")
    fd = parse_fip(image[offset:offset + signed_size])["nt-fw"]
    guided = [value for ffs in ffs_files(fd, 0) for kind, value in sections(ffs)
              if kind == 2 and value[:16] == LZMA_GUID]
    require(len(guided) == 1, "expected one outer BL33 LZMA section")
    [section] = guided
    start = integer(section, 16, 2) - 4
    require(20 <= start <= len(section) - 13, "invalid LZMA guided header")
    compressed = section[start:]
    require(0 < integer(compressed, 5, 8) <= 32 * 1024 * 1024, "unsupported expanded BL33 size")
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=64 * 1024 * 1024)
    expected_size = integer(compressed, 5, 8)
    raw = decompressor.decompress(compressed, max_length=expected_size + 1)
    require(len(raw) == expected_size and decompressor.eof and not decompressor.unused_data,
            "LZMA BL33 decompression differs from its declared extent")
    fv = [value for kind, value in sections(raw) if kind == 0x17]
    require(len(fv) == 1, "unexpected BL33 image section count")
    names = [value.decode("utf-16-le").rstrip("\0") for ffs in ffs_files(fv[0], 0)
             for kind, value in sections(ffs) if kind == 0x15]
    require(len(names) == len(set(names)), "duplicate BL33 FFS UI names")
    return dict(flash_bytes=len(image), bl33_offset=offset, signed_bl33_bytes=signed_size,
                fd_bytes=len(fd), compressed_bytes=len(compressed), ui_names=sorted(names))


def check_boot_modules(report: dict, compact: bool) -> None:
    names = set(report["ui_names"])
    require("Shell" in names, "packaged BL33 lacks the embedded recovery shell")
    require(names & NETWORK_BOOT == (set() if compact else NETWORK_BOOT),
            "packaged network boot drivers do not match the selected firmware")


def compare(ordinary: dict, compact: dict) -> dict:
    a, b = ordinary["build"], compact["build"]
    require(ordinary["selection"] == "off" and compact["selection"] == "no-network-boot",
            "invalid compact control selections")
    for key in ("harness_commit", "source_ref", "source_commit", "source_tree", "render_tree", "bl1_sha256"):
        require(a[key] == b[key], f"compact and ordinary controls have different {key}")
    x, y = ordinary["bl33"], compact["bl33"]
    require((x["flash_bytes"], x["bl33_offset"]) == (y["flash_bytes"], y["bl33_offset"]),
            "compact and ordinary flash geometry differ")
    require(set(x["ui_names"]) - NETWORK_BOOT == set(y["ui_names"]),
            "compact firmware has unexpected FFS changes")
    result = {key: x[key] - y[key] for key in ("fd_bytes", "compressed_bytes", "signed_bl33_bytes")}
    require(result["compressed_bytes"] > 0 and result["signed_bl33_bytes"] >= 0,
            "compact profile grew the signed firmware or failed to reduce the compressed payload")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--selection", choices=("off", "no-network-boot"), required=True)
    args = parser.parse_args()
    compact = args.selection == "no-network-boot"
    receipt = validate(args.output, RELEASE, "O6", True, False, compact=compact)
    image = (args.output / receipt["image"]).read_bytes()
    require(sha256(image).hexdigest() == receipt["sha256"], "packaged image changed during qualification")
    report = contents(image)
    check_boot_modules(report, compact)
    print(json.dumps({"selection": args.selection, "build": receipt, "bl33": report}, sort_keys=True))


if __name__ == "__main__":
    main_wrapper(main)
