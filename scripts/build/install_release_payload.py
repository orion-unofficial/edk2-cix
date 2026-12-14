#!/usr/bin/env python3
"""Safely install a staged rendered-release firmware payload."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from build.mirror_build_outputs import find_firmware_build_root, safe_path_components
from reconstruction_common import ReconstructionError, firmware_chain_report_path, main_wrapper


ROOT = Path(__file__).resolve().parents[2]
FULL, OTA = "cix_flash_all.bin", "cix_flash_ota.bin"
START = "startup.nsh"
RECEIPT = "payload-manifest.json"
REQUIRED = {FULL, START, "BuildOptions", "FlashUpdate.efi", "BurnImage.efi",
            "VariableInfo.efi", "Shell.efi", "EnrollFromDefaultKeysApp.efi"}
OPTIONS = ("FIRMWARE_BOARD FIRMWARE_TARGET ARTEFACT_MODE ENABLE_FIRMWARE_FIXES "
           "ENABLE_CORE_ORDER ENABLE_EXPERIMENTAL_UEFI_SETTINGS CIX_RELEASE STMM STMM_SERVICES SFH "
           "ENABLE_TF_A_FIXES FIRMWARE_NETWORK RTL8126_UNDI X86_OPROM_EMULATOR DEBUG_ON_UART3 "
           "UART3_ENABLE DEBUG_VERBOSE DEBUG_PRINT_ERROR_LEVEL DEBUG_ALLOW_LARGE_IMAGE FIRMWARE_DISTRO").split()


def require(ok, message):
    if not ok:
        raise ReconstructionError(message)


def digest(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size, f"missing or unsafe payload file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect_stage(worktree, stage, options, report):
    """Only this invocation's fresh export may supply the complete payload."""
    board, target = options["FIRMWARE_BOARD"], options["FIRMWARE_TARGET"]
    custom = options["ARTEFACT_MODE"] == "custom"
    require(board in ("O6", "O6N") and target in ("RELEASE", "DEBUG"), "invalid board or target")
    require(custom or options["ARTEFACT_MODE"] == "upstream", "invalid artefact mode")
    version = (worktree / "VERSION").read_text().strip()
    require(re.fullmatch(r"[0-9]+(?:[.][0-9]+){2}(?:-[0-9]+)?", version), "invalid release version")
    prefix = Path("edk2/radxa") / ("orion-" + board.lower()) / version
    entries = list(stage.rglob("*"))
    require(not stage.is_symlink() and all(not p.is_symlink() for p in entries), "symlink in payload")
    images = [p for p in entries if p.name == FULL]
    require(len(images) == 1, "expected exactly one current full image")
    source = images[0].parent
    rel = source.relative_to(stage)
    # Ask the selected release for its layout, including any variant suffix.
    keys = ("FIRMWARE_TARGET", "ARTEFACT_MODE", "ENABLE_FIRMWARE_FIXES", "ENABLE_CORE_ORDER",
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS", "CIX_RELEASE", "STMM", "ENABLE_TF_A_FIXES",
            "DEBUG_ON_UART3", "UART3_ENABLE", "DEBUG_VERBOSE", "DEBUG_PRINT_ERROR_LEVEL")
    query = [sys.executable, str(worktree / "scripts/firmware_layout.py"), "leaf-path"]
    for key in keys:
        if options[key]:
            query.extend(["--" + key.lower().replace("_", "-"), options[key]])
    leaf = subprocess.check_output(query, text=True).strip()
    for name, key in (("network", "FIRMWARE_NETWORK"), ("undi", "RTL8126_UNDI"), ("x86", "X86_OPROM_EMULATOR")):
        if options[key] not in ("", "auto"):
            leaf += f"+{name}_{options[key]}"
    require(rel == prefix / leaf, f"wrong board, version or options: expected {prefix / leaf}, found {rel}")
    resolved = find_firmware_build_root(worktree, board, target)
    require(resolved, f"missing current raw build for {board} {target}")
    raw, _ = resolved
    files = {str(p.relative_to(source)): digest(p) for p in entries if not p.is_dir() and p.is_relative_to(source)}
    require(all(p.is_dir() or p.is_relative_to(source) for p in entries), "mixed staged payloads")
    expected = REQUIRED.copy()
    full_only = False
    if custom:
        expected.add("bl33-layout.json")
        if board == "O6":
            expected.add("tools/LoadOpRom.efi")
        require(report.get("status") == "verified", "missing current chain validation")
        records = {r["path"]: r for r in report["images"]}
        record = records.get(str(source / FULL), {})
        full_only = record.get("bl33_layout", {}).get("full_image_only")
        require(type(full_only) is bool, "missing validated flash layout")
        require(digest(source / "bl33-layout.json") == digest(raw / "bl33-layout.json")
                and json.loads((source / "bl33-layout.json").read_text())["full_image_only"] is full_only,
                "staged layout disagrees with validated full image")
    if not full_only:
        expected.add(OTA)
    require(set(files) == expected, f"missing or unexpected payload files: {sorted(set(files) ^ expected)}")
    for name in (FULL, OTA):
        if name not in expected:
            require(not (raw / name).exists(), "full-only layout has stale OTA")
            continue
        require(files[name] == digest(raw / name), f"staged {name} differs from current build")
        if custom:
            for directory in (raw, source):
                require(records.get(str(directory / name), {}).get("image_sha256") == files[name],
                        f"unverified {name} for {directory}")
            if name == OTA:
                require(records[str(source / name)]["uefi"] == record["uefi"], "OTA and full UEFI differ")
    for name in ("BuildOptions", "Shell.efi", "VariableInfo.efi", "EnrollFromDefaultKeysApp.efi"):
        origin = raw if name == "BuildOptions" else raw / "AARCH64"
        require(files[name] == digest(origin / name), f"wrong build for {name}")
    require(files[START] == digest(worktree / ("custom" if custom else "src") / "scripts" / START),
            "staged startup script differs from selected source")
    # GenFw normalises the custom flash utilities during the fresh export.
    # Pin the exported bytes, not their unnormalised vendor counterparts.
    return source, rel, files, full_only


def mountinfo_mounts() -> list[tuple[Path, bool]]:
    info = Path("/proc/self/mountinfo")
    if not info.exists():
        return []
    mounts: list[tuple[Path, bool]] = []
    for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 6:
            continue
        mount_point = parts[4].replace("\\040", " ")
        options = set(parts[5].split(","))
        mounts.append((Path(mount_point), "rw" in options))
    mounts.sort(key=lambda item: len(str(item[0])), reverse=True)
    return mounts


def containing_mount(path: Path) -> tuple[Path, bool] | None:
    try:
        resolved = path.resolve()
    except FileNotFoundError:
        resolved = path.absolute()
    for mount_point, writable in mountinfo_mounts():
        try:
            resolved.relative_to(mount_point)
        except ValueError:
            continue
        return mount_point, writable
    return None


def filesystem_read_write(path: Path) -> bool:
    mount = containing_mount(path)
    if mount is not None:
        return mount[1]
    try:
        return not bool(os.statvfs(path).f_flag & getattr(os, "ST_RDONLY", 1))
    except OSError as exc:
        raise ReconstructionError(f"cannot inspect filesystem flags for {path}: {exc}") from exc


def check_install_root(install_root: Path, required_bytes: int) -> None:
    if not install_root.exists():
        hint = ""
        if str(install_root) == "/boot/efi":
            hint = " Mount the EFI system partition or rerun with INSTALL_ROOT=/boot if that is correct for this system."
        raise ReconstructionError(f"install root does not exist: {install_root}.{hint}")
    if not install_root.is_dir():
        raise ReconstructionError(f"install root is not a directory: {install_root}")
    if not filesystem_read_write(install_root):
        raise ReconstructionError(f"install root is on a read-only filesystem: {install_root}")
    if not os.access(install_root, os.W_OK):
        raise ReconstructionError(
            f"install root is not writable by this user: {install_root}. "
            "Re-run with appropriate privileges or choose INSTALL_ROOT=<path>."
        )
    try:
        statvfs = os.statvfs(install_root)
    except OSError as exc:
        raise ReconstructionError(f"cannot inspect free space for {install_root}: {exc}") from exc
    available = statvfs.f_bavail * statvfs.f_frsize
    margin = 1024 * 1024
    if available < required_bytes + margin:
        raise ReconstructionError(
            f"not enough free space on {install_root}: need at least {required_bytes + margin} bytes, "
            f"available {available} bytes"
        )


def deliver(source, root, relative, manifest, force):
    """Verify a private copy first and publish the entry script last."""
    files = manifest["sha256"]
    root = root.resolve()
    check_install_root(root, sum((source / name).stat().st_size for name in files))
    dest = root / relative
    names = set(files) | {RECEIPT}
    for name in names | {OTA, "tools/LoadOpRom.efi", "bl33-layout.json"}:
        target = dest / name
        for parent in target.parents:
            if parent == root:
                break
            require(not parent.is_symlink() and (not parent.exists() or parent.is_dir()),
                    f"unsafe destination directory: {parent}")
        require(not target.is_symlink(), f"unsafe destination file: {target}")
        if target.exists():
            require(target.is_file() and name in names, f"stale or conflicting payload: {target}; use an empty directory")
            require(force, f"install would overwrite {target}; review it before using FORCE=1")
    with tempfile.TemporaryDirectory(dir=root, prefix=".orion-copy-") as tmp:
        copy = Path(tmp)
        for name, expected in files.items():
            path = copy / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, path)
            require(digest(path) == expected, f"digest mismatch copying {name}")
        (copy / RECEIPT).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        # Never leave a previous launch script next to a partially updated kit.
        if force:
            (dest / START).unlink(missing_ok=True)
        for name in [*sorted(names - {START}), START]:
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not force:
                require(not path.exists(), f"destination appeared during copy: {path}")
            os.replace(copy / name, path)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--dist-root", type=Path, required=True)
    parser.add_argument("--install-root", type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    wt = args.worktree.resolve()
    options = {key: os.environ.get(key, "") for key in OPTIONS}
    board, target = options["FIRMWARE_BOARD"], options["FIRMWARE_TARGET"]
    require(args.stage.parent == wt / "dist" and args.stage.name.startswith(".orion-"), "invalid invocation directory")
    report = {}
    if options["ARTEFACT_MODE"] == "custom":
        report = json.loads(firmware_chain_report_path(ROOT, wt, board, target).read_text())
    source, rel, files, full_only = inspect_stage(wt, args.stage, options, report)
    selection = os.environ.get("INSTALL_SOURCE")
    if selection:
        require(Path(selection) == rel, f"INSTALL_SOURCE must match the current relative payload path: {rel}")
    render = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
    build = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    manifest = dict(schema=1, release=args.release, options=options, full_image_only=full_only,
                    build_commit=build, render_commit=render,
                    payload=rel.as_posix(), sha256=files)
    mirror = args.dist_root / "staged" / Path(*safe_path_components(args.release)) / board / target
    mirror /= hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    require(mirror.resolve().is_relative_to(args.dist_root.resolve()), "staged path escapes dist")
    mirror.mkdir(parents=True, exist_ok=True)
    path = deliver(source, mirror, rel, manifest, True)
    print(f"[stage] Current verified payload: {path}")
    print(f"[stage] Manifest: {path / RECEIPT}")
    if args.install_root is not None:
        installed = deliver(path, args.install_root, rel, manifest, args.force)
        print(f"[install] Copied verified payload to {installed}")


if __name__ == "__main__":
    main_wrapper(main)
