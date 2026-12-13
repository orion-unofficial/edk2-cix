#!/usr/bin/env python3
"""Qualify the SFH in one CI full-image build and emit a digest-only receipt."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tempfile

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.qualify_sfh_load import qualify
from reconstruction_common import main_wrapper
from ci.validate_firmware_ci_artifact import read_report, require, validate
from build.validate_sfh import MAX_PAYLOAD_SIZE, PAYLOAD_OFFSET


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--selection", choices=("vendor", "source"), required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    source_sfh = args.selection == "source"
    build = validate(args.output, args.release, "O6", True, False, source_sfh=source_sfh)
    image = args.output / build["image"]
    length = MAX_PAYLOAD_SIZE
    receipt = None
    if source_sfh:
        receipt = read_report(image.with_name("sfh-validation.json"))
        require(receipt.get("image_sha256") == build["sha256"], "packaging receipt is for a different image")
        length = receipt.get("source_sfh_bytes")
        require(type(length) is int and 0 < length <= MAX_PAYLOAD_SIZE, "invalid source SFH receipt length")
    else:
        require(not image.with_name("sfh-validation.json").exists(), "vendor build contains a source SFH receipt")

    with image.open("rb") as stream:
        stream.seek(PAYLOAD_OFFSET)
        payload = stream.read(length)
    require(len(payload) == length, "truncated SFH in full image")
    if receipt is not None:
        require(receipt.get("source_sfh_sha256") == sha256(payload).hexdigest(),
                "packaging receipt is for a different source SFH")
    with tempfile.TemporaryDirectory(prefix="sfh-qualification.") as directory:
        component = Path(directory) / "sfh.bin"
        component.write_bytes(payload)
        execution = qualify(image, component, args.cache, vendor_control=not source_sfh)
    require(execution["image_sha256"] == build["sha256"], "loader model executed a different image")
    print(json.dumps({"release": args.release, "build": build, "sfh": execution}, sort_keys=True))


if __name__ == "__main__":
    main_wrapper(main)
