#!/usr/bin/env python3
"""Select a bounded custom BL33 allocation without changing vendor inputs."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path

from firmware_chain import require

# Exact BL2 audited in docs/src/bl33-capacity-review-20260922.md. Other loaders
# may use their vendor-declared slot, but cannot silently inherit this extension.
AUDITED_BL1 = "fcddd093649e243b16e0b9f92ec3bec7e68e03fe78fed2c594952f0eefd72f15"
# These two signed containers carry byte-identical AP loaders. The second
# can replace vendor BL1 even on a board with a larger RELEASE FDF.
RADXA_2M_BL1 = "92fe13e4aee7fe5d18e3cc8a7f693c7d02d0b2d62739c2c031e31b9f1bb6eb5d"
CIX_2M_BL1 = "04be52c3a0df73fe4461cd5b41a5fe1be0e9d02a3b22cb0dd2514e305f102c74"
BL2_2M = "d0b23a2e67a53f79bffabcb9e2047f90b464b1871008cb9f36abf64d1e686dea"
FD_2M = 0x200000
FLASH_SIZE = 0x800000
# O6/O6N FD at 0x84400000, GOP framebuffer at 0x84800000. The FIP certificates
# are not part of the loaded FD; flash space and runtime RAM are separate bounds.
FD_RAM_SIZE = 0x400000
SIZE_GUIDANCE = (
    "Use RELEASE or reduce diagnostic verbosity. A larger signed FIP slot or more runtime RAM "
    "does not raise the loaded FD limit. For a larger build select a compatible loader and "
    "flash layout (for example Radxa 1.3.3 with vendor trusted firmware), then revalidate."
)


def loader_limit(selected: dict) -> int | None:
    loader = selected.get("output_bl1_sha256", selected["bl1_sha256"])
    if loader in (RADXA_2M_BL1, CIX_2M_BL1):
        return FD_2M
    return None


def check_fd(size: int, selected: dict) -> None:
    require(size <= FD_RAM_SIZE, f"BL33 FD 0x{size:x} exceeds reserved RAM 0x{FD_RAM_SIZE:x} before the GOP framebuffer. {SIZE_GUIDANCE}")
    limit = loader_limit(selected)
    if limit is not None:
        require(size <= limit, f"loaded BL33 FD 0x{size:x} exceeds loader ceiling 0x{limit:x}; "
                f"DEBUG_ALLOW_LARGE_IMAGE cannot increase the loader ceiling. {SIZE_GUIDANCE}")


def limits(selected: dict) -> dict:
    layout = selected["flash_layout"]
    slot = layout["entries"]["7"]
    start, original = slot["address"], slot["size"]
    require(layout["size"] == FLASH_SIZE and 0 < start < start + original <= FLASH_SIZE,
            "invalid vendor BL33 allocation")
    maximum = original
    if (selected.get("output_bl1_sha256", selected["bl1_sha256"]) == AUDITED_BL1 and start == 0x406000
            and original == 0x1F9000):
        require(all(row["address"] + row["size"] <= start
                    for kind, row in layout["entries"].items() if kind != "7"),
                "BL33 extension would overlap a later vendor allocation")
        maximum = FLASH_SIZE - start
    return {"address": start, "original_slot_size": original,
            "maximum_slot_size": maximum, "maximum_fd_size": min(maximum, FD_RAM_SIZE, loader_limit(selected) or FD_RAM_SIZE),
            "flash_size": FLASH_SIZE}


def select(selected: dict, payload_size: int, allow_large: bool = False) -> dict:
    result = limits(selected)
    require(0 < payload_size <= result["maximum_slot_size"],
            f"BL33 FIP size 0x{payload_size:x} exceeds maximum supported allocation "
            f"0x{result['maximum_slot_size']:x} (including all certificates and headers). {SIZE_GUIDANCE}")
    enlarged = payload_size > result["original_slot_size"]
    require(not enlarged or allow_large,
            f"BL33 FIP size 0x{payload_size:x} exceeds original slot "
            f"0x{result['original_slot_size']:x}; use DEBUG_ALLOW_LARGE_IMAGE=1 "
            "to permit the audited full-image layout")
    result.update(payload_size=payload_size, mode="full-image" if enlarged else "original",
                  slot_size=result["maximum_slot_size"] if enlarged else result["original_slot_size"],
                  full_image_only=enlarged)
    return result


def validation_layout(selected: dict, allow_large: bool) -> dict:
    result = copy.deepcopy(selected["flash_layout"])
    if allow_large:
        result["entries"]["7"]["size"] = limits(selected)["maximum_slot_size"]
    return result


def prepare(stage: Path, package: Path, allow_large: bool, *, cix_release: str = "") -> dict:
    # Import here so the verifier can also reuse the pure allocation functions.
    from validate_firmware_chain import load_catalog, reference, validate_uefi
    selected = reference(package, load_catalog())
    if cix_release:
        selected["output_bl1_sha256"] = CIX_2M_BL1
    bl1 = stage / "Firmwares/bootloader1.img"
    if bl1.exists():
        require(hashlib.sha256(bl1.read_bytes()).hexdigest() ==
                selected.get("output_bl1_sha256", selected["bl1_sha256"]),
                "staged BL1 differs from selected loader")
    payload = (stage / "Firmwares/bootloader3.img").read_bytes()
    validate_uefi(payload, selected)
    result = select(selected, len(payload), allow_large)
    result["payload_sha256"] = hashlib.sha256(payload).hexdigest()
    result["vendor_bl1_sha256"] = selected["bl1_sha256"]
    for kind in ("all", "ota"):
        name = f"spi_flash_config_{kind}.json"
        original_bytes = (package / name).read_bytes()
        original = json.loads(original_bytes)
        path = stage / name
        if path.exists():
            # Repeated packaging can see our previous selection, but no other
            # change is authorised, even when large-image consent is present.
            current = json.loads(path.read_text())
            for row in current["image_header_groups"]:
                if row["image_type"] == 7:
                    row["size"] = next(r["size"] for r in original["image_header_groups"]
                                       if r["image_type"] == 7)
            require(current == original, "staged flash configuration changes more than the BL33 allocation")
        if result["mode"] == "original":
            path.write_bytes(original_bytes)
        else:
            rows = [row for row in original["image_header_groups"] if row["image_type"] == 7]
            require(len(rows) == 1, "expected exactly one BL33 packaging entry")
            rows[0]["size"] = f"0x{result['slot_size']:x}"
            path.write_text(json.dumps(original, indent=2) + "\n")
    (stage / "bl33-layout.json").write_text(json.dumps(result, indent=2) + "\n")
    marker = stage / "bl33-full-image-only"
    if result["full_image_only"]:
        marker.write_text("Install cix_flash_all.bin through the full-image updater; no OTA image is emitted.\n")
    else:
        marker.unlink(missing_ok=True)
    return result


def main() -> None:
    from firmware_chain import ChainError
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--reference-dir", type=Path, required=True)
    parser.add_argument("--cix-release", choices=("", "1.2", "unofficial"), default="")
    parser.add_argument("--allow-large", choices=("0", "1"), default="0")
    args = parser.parse_args()
    try:
        result = prepare(args.stage, args.reference_dir, args.allow_large == "1", cix_release=args.cix_release)
    except (ChainError, OSError, ValueError) as exc:
        parser.exit(2, f"[bl33-layout] REJECTED: {exc}\n")
    print(f"[bl33-layout] {result['mode']}: FIP=0x{result['payload_size']:x}, "
          f"slot=0x{result['address']:x}..0x{result['address'] + result['slot_size']:x}")


if __name__ == "__main__":
    main()
