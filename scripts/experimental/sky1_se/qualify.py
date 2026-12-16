#!/usr/bin/env python3
"""Privately exercise the two Radxa BL1 envelopes with an exact experimental SE.

The signing material is the published CIX development set already pinned by
validate_firmware_chain (CIX edk2-non-osi 94368c7c). It cannot establish
exclusive authorship or eFuse acceptance. No flash or release integration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from build.bootloader1_vendor import VendorUnavailable, verify_payloads
from build.validate_bootloader1 import ROOT, STOCK, check_payload, git_bytes, load_catalog
from firmware_chain import ChainError, require
from reconstruction_common import ReconstructionError
from validate_firmware_chain import CIX_KEY_SHA256, CIX_SIGNING_KEYS, sha256


# Exact EDK2 202611 checkpoints shared by O6 and O6N, before board-specific
# memory_config and PM configuration are packaged separately from BL1.
REFERENCES = {
    "1.2.4": ("b6c79ae984c4f754443ae8283fb2ed662399e369",
              "92fe13e4aee7fe5d18e3cc8a7f693c7d02d0b2d62739c2c031e31b9f1bb6eb5d", 0x51860),
    "1.3.3": ("eabfdc1fb809457ca59384b03360896e46e3b1f0",
              "fcddd093649e243b16e0b9f92ec3bec7e68e03fe78fed2c594952f0eefd72f15", 0x51920),
}
POLICIES = (
    ("b36aa9542c524728640da658e7f918e9", "ddcc18e490a10a0c6992ed2ca458bfdfc7277773c45d9ba792adeab607dc7a7f"),
    ("641a01a0bff53c9083bf47dddd9da441", "6d718b0a6820f7ffb031c9ac060143bb67f3ced5b1cc2c628da69e9852acb255"),
)
SE_BUILDS = {
    POLICIES[0][1]: "control-disabled",
    POLICIES[1][1]: "inline-experimental",
    "08058b51f0424f44a3193dcf783de99151873cfecc3538d3c9674573a4b67f63": "reference",
    "9c011e38c4eb8cea8a2881aa757534ae1f5a14d7657b9ec00aee3a5a81edc61f": "priming-interlock",
}
# CIXBTFF! field offsets for these three-image envelopes. See HeyMeco
# b4f35820216a firmware/se/include/xloader.h and scripts/open/cixfw.py.
SE_START, SE_DIGEST = 0x1000, 0xB7C
HEADER_SIG, SE_SIG, SIG_SIZE = 0xE00, 0x52E00, 384
SRAM = 0x20000000
PSS = ("dgst", "-sha256", "-sigopt", "rsa_padding_mode:pss",
       "-sigopt", "rsa_pss_saltlen:32", "-sigopt", "rsa_mgf1_md:sha256")


def openssl(*args, data: bytes = b"") -> bytes:
    result = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=30)
    require(result.returncode == 0, "OpenSSL key or signature check failed")
    return result.stdout


def check_se(se: bytes, digest: str) -> None:
    require(digest in SE_BUILDS and sha256(se) == digest, "unexpected compiled SE")
    require(8 <= len(se) <= min(n for _, _, n in REFERENCES.values()), "SE does not fit")
    sp, reset = struct.unpack_from("<II", se)
    require(SRAM + len(se) <= sp <= SRAM + 0x70000 and sp % 8 == 0,
            "SE stack outside available SRAM")
    require(reset & 1 and SRAM + 8 <= (reset & ~1) < SRAM + len(se), "invalid SE reset vector")


def check_delta(stock: bytes, result: bytes, se: bytes, size: int) -> None:
    """Constrain even unauthenticated bytes, including both signature tails."""
    require(len(result) == len(stock), "BL1 size changed")
    padded = result[SE_START:SE_START + size]
    require(padded == se.ljust(size, b"\0"), "incorrect SE or slot padding")
    require(result[SE_DIGEST:SE_DIGEST + 32] == hashlib.sha256(padded).digest(), "wrong SE digest")
    restored = bytearray(result)
    for start, n in ((SE_DIGEST, 32), (HEADER_SIG + 4, SIG_SIZE),
                     (SE_START, size), (SE_SIG + 4, SIG_SIZE)):
        restored[start:start + n] = stock[start:start + n]
    require(restored == stock, "non-SE bytes changed")


def candidate(release: str, se: bytes, digest: str, catalog: dict) -> bytes:
    check_se(se, digest)
    commit, expected, size = REFERENCES[release]
    stock = git_bytes(ROOT, commit, STOCK)
    check_payload(stock, release, catalog, {expected})
    require(stock[:8] == b"CIXBTFF!" and struct.unpack_from("<7I", stock, 0x9E8)
            == (3, 1, 1, 0, SE_START, size, SRAM), "unexpected SE slot")
    # Retain the ROM copy length. The source linker places .bss, heap and
    # stack after the file bytes and reserves 0x20070000 onward for the ROM.
    padded = se.ljust(size, b"\0")
    result = bytearray(stock)
    result[SE_START:SE_START + size] = padded
    result[SE_DIGEST:SE_DIGEST + 32] = hashlib.sha256(padded).digest()

    with tempfile.TemporaryDirectory(prefix="se-qualification-") as temporary:
        message = Path(temporary) / "message"
        signature = Path(temporary) / "signature"
        for name, key_id, start, end in (("oem", 1, 0, HEADER_SIG), ("cix", 2, SE_START, SE_SIG)):
            require(struct.unpack_from("<I", stock, end)[0] == SIG_SIZE, "unexpected signature size")
            filename = f"{name}_privatekey.pem"
            key = git_bytes(ROOT, commit, f"{CIX_SIGNING_KEYS}/{filename}")
            require(sha256(key) == CIX_KEY_SHA256[filename], "unexpected CIX development input")
            anchor = ROOT / f"config/bootloader1-keys/key-{key_id}.pem"
            require(openssl("pkey", "-pubout", "-outform", "DER", "-passin", "pass:", data=key)
                    == openssl("pkey", "-pubin", "-in", anchor, "-pubout", "-outform", "DER"),
                    "signer does not match pinned verification key")
            message.write_bytes(result[start:end])
            sig = openssl(*PSS, "-sign", "/dev/stdin", message, data=key)
            require(len(sig) == SIG_SIZE, "incorrect signature length")
            signature.write_bytes(sig)
            openssl(*PSS, "-verify", anchor, "-signature", signature, message)
            result[end + 4:end + 4 + SIG_SIZE] = sig

    check_delta(stock, result, se, size)
    require(sha256(result) not in catalog, "experimental BL1 matches a production input")
    return bytes(result)


def output_path(path: Path) -> Path:
    root = ROOT / ".agent-work"
    target = path.resolve()
    require(root.is_dir() and not root.is_symlink() and target.is_relative_to(root)
            and target.parent.is_dir() and not path.is_symlink() and not target.exists(),
            "expected a new private directory under .agent-work")
    require(subprocess.run(["git", "-C", ROOT, "check-ignore", "-q", "--", target]).returncode == 0,
            "private destination must be ignored")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--se", required=True, type=Path)
    parser.add_argument("--se-sha256", required=True)
    parser.add_argument("--use-pinned-cix-test-keys", action="store_true", required=True)
    parser.add_argument("--private-output", type=Path, help="new directory below .agent-work, default discard")
    args = parser.parse_args()
    target = output_path(args.private_output) if args.private_output else None
    require(args.se.is_file(), "expected a compiled SE file")
    with args.se.open("rb") as stream:
        se = stream.read(0x70001)
    catalog = load_catalog()
    images = {version: candidate(version, se, args.se_sha256, catalog) for version in REFERENCES}
    checks = verify_payloads({sha256(data): data for data in images.values()}, download=False)
    require(checks["status"] == "verified" and [r["sha256"] for r in checks["payloads"]]
            == [sha256(data) for data in images.values()], "incomplete vendor verification")
    if target:
        target.mkdir(mode=0o700)
        for version, image in images.items():
            path = target / f"{version}.bl1"
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(image)
            require(path.read_bytes() == image, "private BL1 readback differs")
    print(json.dumps({"scope": "offline BL1 signatures only", "runner": checks["runner"],
                      "se": SE_BUILDS[args.se_sha256], "se_sha256": args.se_sha256,
                      "bl1_sha256": {v: sha256(data) for v, data in images.items()}}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ChainError, ReconstructionError, VendorUnavailable, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"SE qualification failed: {error}")
