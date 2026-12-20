#!/usr/bin/env python3
"""Prepare private vendor-SE laboratory inputs from immutable ordinary packages.

No flash device, live DDR, boot selection, release integration or signing.
"""
import argparse
import io
import json
from pathlib import Path
import sys
import zipfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from diagnostics.inspect_ddr_config import digest, flash_report
from inline_ecc import request, require
from experimental.sky1_se.qualify import output_path

# Carrier admission is deliberately separate from CDCB layout support.
MANIFEST = "fb0f22152e9bbb151def688be2a93b748a79a97d9c6395e9f27a26e68874e478"


def carrier(directory: Path, asset: str):
    manifest = (directory / "tester-manifest.json").read_bytes()
    require(digest(manifest) == MANIFEST, "unknown tester manifest")
    row, = [r for r in json.loads(manifest)["images"] if r["asset"] == asset]
    package = (directory / row["asset"]).read_bytes()
    require(digest(package) == row["package_sha256"], "package mismatch")
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        image = archive.read("cix_flash_all.bin")
    require(digest(image) == row["evidence"]["sha256"] and row["evidence"]["firmware_chain_verified"],
            "unexpected carrier or unverified firmware chain")
    return image, row


def prepare(image: bytes, inline: int):
    before = flash_report(image)
    require(before["bl1"]["se_generation"].startswith("radxa-"), "vendor SE required")
    part = before["flash"]["entries"][3]
    start = part["offset"]
    end = start + part["size"]
    result = image[:start] + request(image[start:end], inline) + image[end:]
    after = flash_report(result)
    require(before["bl1"] == after["bl1"] and result[:start] == image[:start] and result[end:] == image[end:],
            "changed data outside memory configuration")
    return result, {"carrier": digest(image), "sha256": digest(result), "bl1": before["bl1"],
                    "config": after["memory_config"]["sha256"], "MemIEcc": inline,
                    "priming_result": "unknown", "effective_protection": "unknown"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="frozen ZIP adjacent to original tester-manifest.json")
    parser.add_argument("--policy", choices=("control-disabled", "inline-experimental"), required=True)
    parser.add_argument("--private-output", type=Path, help="new ignored directory under .agent-work, default discard")
    args = parser.parse_args()
    image, row = carrier(args.package.parent, args.package.name)
    data, note = prepare(image, int(args.policy == "inline-experimental"))
    name = f'{row["board"]}-{row["radxa"]}-{row["edk2"]}-vendor-SE-{args.policy}.bin'
    receipt = json.dumps({"file": name, "asset": row["asset"], **note}, sort_keys=True, indent=2)
    if args.private_output:
        dest = output_path(args.private_output)
        dest.mkdir(mode=0o700)
        with (dest / name).open("xb") as stream:
            stream.write(data)
        require((dest / name).read_bytes() == data, "trial readback mismatch")
        (dest / "input.json").write_text(receipt + "\n")
    print(receipt)


if __name__ == "__main__":
    main()
