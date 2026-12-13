#!/usr/bin/env python3
"""Validate the raw opt-in Orion SFH payload and its exact packed flash extent."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack_from

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import ReconstructionError
from build.validate_bootloader1 import check_payload, extract_bl1, load_catalog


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

# The ROM-carved SE digest binds the absolute Thumb loader entry point and
# heap initialiser in sfh_loader_probe.rs to known linked code.
SE_LOADERS = {
    "3b5814c4d3ca337ed7c43e8b904ad409ddab80a78ecde03353313a963f305a5f": 0x20018288,
    "0f1a87a846e68050578a66691b1e778e926c2e06a1db13d5b21bf613f76ee073": 0x200182B8,
}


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


def validate_packaged_payload(image: bytes, payload: bytes) -> int:
    if len(image) != FLASH_SIZE or image[TABLE_OFFSET:TABLE_OFFSET + 4] != TABLE_MAGIC:
        raise ValueError("SFH requires the Orion 8 MiB full SPI image with the known table location")
    count, = unpack_from("<I", image, TABLE_OFFSET + 8)
    if not 0 < count < (PAYLOAD_OFFSET - TABLE_OFFSET) // 16:
        raise ValueError("invalid Orion flash table extent")
    rows = [unpack_from("<4I", image, TABLE_OFFSET + 16 * (index + 1)) for index in range(count)]
    sfh = [(index, entry) for index, entry in enumerate(rows, 1) if entry[0] == IMAGE_TYPE]
    if len(sfh) != 1 or sfh[0][1] != (IMAGE_TYPE, PAYLOAD_OFFSET, len(payload), 0):
        raise ValueError("Orion flash table must contain one exact raw SFH entry")
    sfh_end = PAYLOAD_OFFSET + len(payload)
    for kind, offset, size, _ in rows:
        if kind != IMAGE_TYPE and size and offset < sfh_end and PAYLOAD_OFFSET < offset + size:
            raise ValueError("another Orion flash entry overlaps SFH")
    if image[PAYLOAD_OFFSET:sfh_end] != payload:
        raise ValueError("packaged SFH bytes differ from the explicitly selected source payload")
    return TABLE_OFFSET + 16 * sfh[0][0]


def admit_vendor_loader(image: bytes, label: str) -> tuple[str, bytes, int]:
    bl1 = extract_bl1(image, label)
    approved = check_payload(bl1, label, load_catalog())
    if bl1[:8] != b"CIXBTFF!":
        raise ValueError("unsupported BL1 container")
    kind, flags, reserved, start, size, load_address = unpack_from("<6I", bl1, 0x9EC)
    if ((kind, flags, reserved, load_address) != (1, 1, 0, SRAM_START)
            or start < 0x1000 or not 0 < size <= len(bl1) - start):
        raise ValueError("unexpected vendor SE image descriptor")
    code = bl1[start:start + size]
    loader = SE_LOADERS.get(sha256(code).hexdigest())
    if loader is None:
        raise ValueError("packaged SE has no admitted SFH loader")
    return approved["sha256"], code, loader


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", required=True, type=Path)
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    try:
        with args.payload.open("rb") as source:
            payload = source.read(MAX_PAYLOAD_SIZE + 1)
        validate_payload(payload)
        result = {"source_sfh_sha256": sha256(payload).hexdigest(), "source_sfh_bytes": len(payload)}
        if args.image:
            with args.image.open("rb") as source:
                image = source.read(FLASH_SIZE + 1)
            validate_packaged_payload(image, payload)
            bl1_sha256, code, _ = admit_vendor_loader(image, str(args.image))
            result.update(image_sha256=sha256(image).hexdigest(), sfh_flash_offset=PAYLOAD_OFFSET,
                          bl1_sha256=bl1_sha256, se_sha256=sha256(code).hexdigest())
    except (OSError, ReconstructionError, ValueError) as error:
        parser.exit(1, f"SFH validation: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
