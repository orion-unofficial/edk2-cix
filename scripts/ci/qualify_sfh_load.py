#!/usr/bin/env python3
"""Run the exact packaged SFH through the admitted vendor SE load routines."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.qualify_firmware_emulator import PIN, pinned_archive
from reconstruction_common import ReconstructionError
from build.validate_sfh import FLASH_SIZE, MAX_PAYLOAD_SIZE, admit_vendor_loader
from build.validate_sfh import validate_packaged_payload, validate_payload


VENDOR_SFH_SHA256 = "80a2cb58c054a927c84e187be2c986d99567c582616f2a58b73a2a010af49d72"


def qualify(image_path: Path, payload_path: Path, cache: Path, vendor_control: bool) -> dict:
    with image_path.open("rb") as source:
        image = source.read(FLASH_SIZE + 1)
    with payload_path.open("rb") as source:
        payload = source.read(MAX_PAYLOAD_SIZE + 1)
    payload_sha256 = sha256(payload).hexdigest()
    if vendor_control:
        # The common Radxa control uses a different vector layout from the
        # admitted source replacement. Admit only its known exact bytes.
        if payload_sha256 != VENDOR_SFH_SHA256:
            raise ValueError("vendor SFH does not match the common Radxa control")
    else:
        validate_payload(payload)
    row = validate_packaged_payload(image, payload)
    bl1_sha256, code, loader = admit_vendor_loader(image, str(image_path))
    rustc = shutil.which("rustc")
    if not rustc:
        raise ValueError("SFH loader execution requires the emulator's Rust compiler")
    toolchain = subprocess.check_output([rustc, "--version", "--verbose"], text=True).strip()
    pin = json.loads(PIN.read_text())
    cache = cache.resolve() / pin["tree"]
    archive = pinned_archive(cache, pin)
    probe = Path(__file__).with_name("sfh_loader_probe.rs")
    probe_source = probe.read_bytes()
    with tempfile.TemporaryDirectory(dir=cache) as path:
        scratch = Path(path)
        subprocess.run(["tar", "-xf", archive, "-C", scratch], check=True)
        root = scratch / "emu/src" / probe.name
        root.write_bytes(probe_source)
        binary = scratch / "probe"
        subprocess.run([rustc, "--edition=2021", "--cfg", 'feature="arm"', "-O",
                        "-o", binary, root], check=True, timeout=120)
        snapshot, se, sfh = (scratch / name for name in ("flash.bin", "se.bin", "sfh.bin"))
        snapshot.write_bytes(image)
        se.write_bytes(code)
        sfh.write_bytes(payload)
        subprocess.run([binary, snapshot, se, sfh, str(row), str(loader)], check=True, timeout=120)
    return {
        "image_sha256": sha256(image).hexdigest(),
        "bl1_sha256": bl1_sha256,
        "se_sha256": sha256(code).hexdigest(),
        "sfh_sha256": payload_sha256,
        "sfh_bytes": len(payload),
        "sfh_selection": "vendor-control" if vendor_control else "source",
        "emulator": pin["commit"],
        "toolchain": toolchain,
        "probe_sha256": sha256(probe_source).hexdigest(),
        "scope": "modelled QSPI load and SFH start, Boot ROM and physical I/O outside scope",
        "load": "exact packaged bytes copied, reset released, SFH ready handshake",
        "missing_entry": "vendor error 0x930a, reset held",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--vendor-control", action="store_true")
    args = parser.parse_args()
    try:
        report = qualify(args.image, args.payload, args.cache, args.vendor_control)
        print(json.dumps(report, sort_keys=True))
    except (KeyError, OSError, ReconstructionError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"SFH load qualification: {error}\n")


if __name__ == "__main__":
    main()
