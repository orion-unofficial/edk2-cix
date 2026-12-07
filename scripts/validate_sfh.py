#!/usr/bin/env python3
"""Validate the raw opt-in Orion SFH payload and its exact packed flash extent."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack_from


FLASH_SIZE = 8 * 1024 * 1024
TABLE_OFFSET = 0x100000
TABLE_MAGIC = bytes.fromhex("aa55aa55")
IMAGE_TYPE = 8
PAYLOAD_OFFSET = 0x101000
MAX_PAYLOAD_SIZE = 0x43D0
SRAM_START = 0x20000000
INITIAL_MSP = 0x2007FFF0
VECTOR_COUNT = 16 + 64
VECTOR_SIZE = VECTOR_COUNT * 4


def validate_payload(payload: bytes) -> None:
    if not VECTOR_SIZE < len(payload) <= MAX_PAYLOAD_SIZE or len(payload) % 4:
        raise ValueError("SFH payload must have a complete vector table and fit the observed vendor extent")
    sp, entry, *vectors = unpack_from(f"<{VECTOR_COUNT}I", payload)
    if sp != INITIAL_MSP or not entry:
        raise ValueError("SFH initial stack or reset vector differs from the admitted SRAM contract")
    for vector in (entry, *vectors):
        address = vector & ~1
        if vector and (not vector & 1 or not SRAM_START + VECTOR_SIZE <= address < SRAM_START + len(payload)):
            raise ValueError("SFH handler vector is not a Thumb address inside the raw image")


def validate_packaged_payload(image: bytes, payload: bytes) -> None:
    if len(image) != FLASH_SIZE or image[TABLE_OFFSET:TABLE_OFFSET + 4] != TABLE_MAGIC:
        raise ValueError("SFH requires the Orion 8 MiB full SPI image with the known table location")
    count, = unpack_from("<I", image, TABLE_OFFSET + 8)
    if not 0 < count < (PAYLOAD_OFFSET - TABLE_OFFSET) // 16:
        raise ValueError("invalid Orion flash table extent")
    rows = [unpack_from("<4I", image, TABLE_OFFSET + 16 * (index + 1)) for index in range(count)]
    sfh = [(offset, size, flags) for kind, offset, size, flags in rows if kind == IMAGE_TYPE]
    if sfh != [(PAYLOAD_OFFSET, len(payload), 0)]:
        raise ValueError("Orion flash table must contain one exact raw SFH entry")
    sfh_end = PAYLOAD_OFFSET + len(payload)
    for kind, offset, size, _ in rows:
        if kind != IMAGE_TYPE and size and offset < sfh_end and PAYLOAD_OFFSET < offset + size:
            raise ValueError("another Orion flash entry overlaps SFH")
    if image[PAYLOAD_OFFSET:sfh_end] != payload:
        raise ValueError("packaged SFH bytes differ from the explicitly selected source payload")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", required=True, type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    try:
        payload = args.payload.read_bytes()
        validate_payload(payload)
        result = {"source_sfh_sha256": sha256(payload).hexdigest(), "source_sfh_bytes": len(payload)}
        if args.image:
            image = args.image.read_bytes()
            validate_packaged_payload(image, payload)
            result.update(image_sha256=sha256(image).hexdigest(), sfh_flash_offset=PAYLOAD_OFFSET)
    except (OSError, ValueError) as error:
        parser.exit(1, f"SFH validation: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
