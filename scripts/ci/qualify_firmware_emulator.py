#!/usr/bin/env python3
"""Provision the pinned Sky1 emulator and run its offline tests."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import ReconstructionError
from build.validate_bootloader1 import check_payload, extract_bl1, load_catalog

ROOT = Path(__file__).resolve().parents[2]
PIN = ROOT / "config/firmware-emulator.json"
EXTENDED_PATCH = Path(__file__).with_name("sky1emu-spsel.patch")
CPU_SOURCE = Path("emu/src/a64/cpu.rs")


def command(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def text(*args):
    return command(*args, capture_output=True, text=True).stdout.strip()


def pinned_archive(cache: Path, pin: dict) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "sky1emu.tar"
    with (cache / "provision.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if archive.exists() and hashlib.sha256(archive.read_bytes()).hexdigest() == pin["archive_sha256"]:
            return archive
        with tempfile.TemporaryDirectory(dir=cache) as scratch:
            repo = Path(scratch) / "donor"
            # Fetch the commit without vendor blobs. Only archive the emulator subtree.
            command("git", "init", "--quiet", repo)
            command("git", "-C", repo, "remote", "add", "origin", pin["repository"])
            command("git", "-C", repo, "config", "remote.origin.promisor", "true")
            command("git", "-C", repo, "config", "remote.origin.partialclonefilter", "blob:none")
            command("git", "-C", repo, "fetch", "--quiet", "--no-tags", "--depth=1",
                    "--filter=blob:none", "origin", pin["commit"])
            if (text("git", "-C", repo, "rev-parse", "FETCH_HEAD") != pin["commit"]
                    or text("git", "-C", repo, "rev-parse", "FETCH_HEAD:emu") != pin["tree"]):
                raise ValueError("fetched emulator differs from the reviewed commit and tree")
            fresh = Path(scratch) / archive.name
            command("git", "-C", repo, "-c", "tar.umask=0002", "archive", "--format=tar",
                    "--output", fresh, pin["commit"], "emu")
            if hashlib.sha256(fresh.read_bytes()).hexdigest() != pin["archive_sha256"]:
                raise ValueError("emulator archive differs from the reviewed archive")
            fresh.replace(archive)
    return archive


def apply_extended_overlay(scratch: Path, patch: Path, overlay: dict) -> str:
    """Apply and verify the extended overlay in a disposable archive extraction."""
    cpu = scratch / CPU_SOURCE
    if hashlib.sha256(patch.read_bytes()).hexdigest() != overlay["patch_sha256"]:
        raise ValueError("extended emulator patch differs from the reviewed patch")
    if hashlib.sha256(cpu.read_bytes()).hexdigest() != overlay["cpu_preimage_sha256"]:
        raise ValueError("extended emulator CPU source differs from the exact pinned preimage")
    # The extraction may be under the project's cache. Give Git its own index.
    command("git", "init", "--quiet", "--template=", scratch)
    command("git", "apply", "--check", f"--include={CPU_SOURCE}", patch, cwd=scratch)
    command("git", "apply", f"--include={CPU_SOURCE}", patch, cwd=scratch)
    if hashlib.sha256(cpu.read_bytes()).hexdigest() != overlay["cpu_postimage_sha256"]:
        raise ValueError("extended emulator CPU source differs from the reviewed postimage")

    command("git", "-C", scratch, "-c", "core.autocrlf=false", "-c", "core.filemode=true",
            "-c", "core.attributesFile=/dev/null", "add", "--force", "emu")
    root_tree = text("git", "-C", scratch, "write-tree")
    tree = text("git", "-C", scratch, "rev-parse", f"{root_tree}:emu")
    if tree != overlay["tree"]:
        raise ValueError("extended emulator worktree differs from the reviewed subtree")
    return tree


def prepare_image(args, scratch: Path) -> tuple[Path, Path, dict]:
    image = args.image.resolve()
    expected = args.sha256
    if args.receipt:
        receipt = json.loads(args.receipt.read_text())
        if receipt.get("firmware_chain_verified") is not True:
            raise ValueError("firmware receipt does not attest chain validation")
        if (args.output.resolve() / receipt["image"]).resolve() != image:
            raise ValueError("firmware receipt names another image")
        expected = receipt["sha256"]

    with image.open("rb") as source:
        data = source.read(0x800001)
    if len(data) != 0x800000 or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("full flash image differs from its expected size or SHA-256")

    bl1 = extract_bl1(data, str(image))
    approved = check_payload(bl1, str(image), load_catalog())
    if bl1[:8] != b"CIXBTFF!":
        raise ValueError("unsupported BL1 container")
    count = struct.unpack_from("<I", bl1, 0x9E8)[0]
    if not 1 <= count <= 16:
        raise ValueError("invalid BL1 entry count")
    ap = [row for row in (struct.unpack_from("<6I", bl1, 0x9EC + 24 * i)
                          for i in range(count)) if row[0] == 3]
    if len(ap) != 1:
        raise ValueError("BL1 must have exactly one AP image")
    _, _, _, offset, length, _ = ap[0]
    if not length or offset < 0x1000 or offset + length > len(bl1):
        raise ValueError("BL2 lies outside the BL1 payload")
    bl2 = scratch / "bl2.bin"
    bl2.write_bytes(bl1[offset:offset + length])
    snapshot = scratch / "flash.bin"
    snapshot.write_bytes(data)

    return snapshot, bl2, {
        "image_sha256": expected,
        "bl1_sha256": approved["sha256"],
        "bl2_sha256": hashlib.sha256(bl2.read_bytes()).hexdigest(),
    }


def qualify_image(binary: Path, snapshot: Path, bl2: Path, report: dict, profile: str) -> None:
    # The donor command can return zero for a fault or an unsupported instruction.
    # Require the expected stop and an actual, fault-free return audit.
    standard = profile == "standard"
    options = ("--until", "0x80200000") if standard else ()
    terminal = "reached 0x80200000" if standard else "eret to EL1 at 0x80500000"
    result = command(binary, "a64", bl2, "--flash", snapshot, "--audit",
                     "--count", "12000000", *options, capture_output=True, text=True, timeout=120)
    report.update(profile=profile, execution_scope="modelled vendor EL3", terminal=terminal)
    stop = re.findall(r"(?m)^-- (.+?) after (\d+) instructions,", result.stdout)
    audit = re.findall(r"(?m)^audit: (\d+) returns checked, (\d+) faults$", result.stdout)
    if len(stop) != 1 or stop[0][0] != terminal or len(audit) != 1 or int(audit[0][0]) < 1 or int(audit[0][1]):
        print(result.stdout, file=sys.stderr)
        raise ValueError("emulator did not meet the selected execution boundary")
    report.update(instructions=int(stop[0][1]), audited_returns=int(audit[0][0]))
    print(json.dumps(report, sort_keys=True))


def run(args, pin: dict) -> None:
    cargo = shutil.which("cargo")
    rustc = shutil.which("rustc")
    if not cargo or not rustc:
        raise ValueError("emulator qualification requires cargo and rustc")
    toolchain = text(rustc, "--version", "--verbose")
    key = hashlib.sha256(toolchain.encode()).hexdigest()[:16]
    cache = args.cache.resolve() / pin["tree"]
    archive = pinned_archive(cache, pin)
    with tempfile.TemporaryDirectory(dir=cache) as path:
        scratch = Path(path)
        command("tar", "-xf", archive, "-C", scratch)
        tree = pin["tree"]
        patch_sha256 = None
        target = cache / "target" / key
        if args.image and args.profile == "extended":
            overlay = pin["extended_overlay"]
            tree = apply_extended_overlay(scratch, EXTENDED_PATCH, overlay)
            patch_sha256 = overlay["patch_sha256"]
            target = cache / "target" / tree / key
        env = {**os.environ, "CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": str(target)}
        print(f"[emulator] sky1emu {pin['commit']} tree {tree} ({toolchain.splitlines()[0]})",
              file=sys.stderr, flush=True)
        if args.image:
            snapshot, bl2, report = prepare_image(args, scratch)
        command(cargo, "build" if args.image else "test", "--release", "--locked", "--offline",
                "--manifest-path", scratch / "emu/Cargo.toml", env=env)
        if args.image:
            report.update(emulator=pin["commit"], emulator_pinned_tree=pin["tree"],
                          emulator_tree=tree, toolchain=toolchain.splitlines()[0])
            if patch_sha256:
                report["emulator_overlay_sha256"] = patch_sha256
            qualify_image(target / "release/sky1emu", snapshot, bl2, report, args.profile)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--image", type=Path, help="existing full SPI image to qualify")
    parser.add_argument("--sha256", help="expected image identity from a verified source")
    parser.add_argument("--receipt", type=Path, help="validated CI artifact receipt")
    parser.add_argument("--output", type=Path, help="directory relative to which the receipt names the image")
    parser.add_argument("--profile", choices=("standard", "extended"), default="standard")
    args = parser.parse_args()
    if args.receipt:
        if args.image or args.sha256 or not args.output:
            parser.error("--receipt requires --output and supplies the image and its SHA-256")
    elif bool(args.image) != bool(args.sha256) or args.output:
        parser.error("--image and --sha256 must be supplied together")
    try:
        if args.receipt:
            args.image = args.output / json.loads(args.receipt.read_text())["image"]
        run(args, json.loads(PIN.read_text()))
    except (OSError, ValueError, KeyError, ReconstructionError, subprocess.SubprocessError) as exc:
        print(f"[emulator] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
