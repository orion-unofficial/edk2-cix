"""Bind a selected TF-A build to the raw payload before export or installation."""
import json
import os
import struct

from firmware_chain import ChainError
from independent_tf_a import check_output, source_hash
from reconstruction_common import ReconstructionError
import validate_firmware_chain as chain


def component_path(worktree):
    src = worktree / "src"
    prefix = "override ORION_TFA_SOURCE := "
    paths = [line[len(prefix):] for line in (src / "Makefile").read_text().splitlines()
             if line.startswith(prefix)]
    if (len(paths) != 1 or paths[0] not in ("cix-v1.2/tf-a-unofficial", "cix-v1.2/tf-a-only")
            or not (src / paths[0] / "Makefile").is_file()):
        raise ReconstructionError("missing or ambiguous independent TF-A source")
    return paths[0]


def verify_selection(worktree, raw, selection, log_fixes):
    try:
        if selection == "auto":
            if os.path.lexists(raw / "tf-a.json"):
                raise ReconstructionError("stale independent TF-A receipt")
            return
        if selection == "unofficial":
            report = check_output(worktree, raw, log_fixes)
            # Use the component consumed by this release's Makefile. A valid
            # signature on a cached binary alone does not identify its source.
            if source_hash(worktree / "src" / component_path(worktree)) != report["source"]:
                raise ReconstructionError("independent TF-A source does not match the build receipt")
            return
        if selection != "vendor" or log_fixes or os.path.lexists(raw / "tf-a.json"):
            raise ReconstructionError("unexpected trusted firmware selection")
        package = worktree / chain.PACKAGE
        selected = chain.reference(package, chain.load_catalog())
        slots = chain.flash_entries(chain.read(raw / "cix_flash_all.bin"), selected["flash_layout"])
        vendor = bytearray(chain.read(package / "Firmwares/bootloader2.img"))
        struct.pack_into("<I", vendor, 4, json.loads((package / "spi_flash_config_all.json").read_bytes())["fip_version"])
        if slots[2] != vendor or chain.sha256(slots[1]) != selected["bl1_sha256"]:
            raise ReconstructionError("explicit vendor selection differs from the original trusted firmware")
    except (KeyError, TypeError, ValueError, OSError, ChainError) as exc:
        raise ReconstructionError(f"invalid TF-A build evidence: {exc}") from exc
