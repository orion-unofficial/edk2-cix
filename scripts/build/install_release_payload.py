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

from build.mirror_build_outputs import OFFLINE, find_firmware_build_root, safe_path_components
from reconstruction_common import ReconstructionError, firmware_chain_report_path, main_wrapper


ROOT = Path(__file__).resolve().parents[2]
FULL, OTA = "cix_flash_all.bin", "cix_flash_ota.bin"
OFFLINE_FILES = {OFFLINE, "BuildOptions", "bl33-layout.json"}
START = "startup.nsh"
RECEIPT = "payload-manifest.json"
REQUIRED = {FULL, START, "BuildOptions", "FlashUpdate.efi", "BurnImage.efi",
            "VariableInfo.efi", "Shell.efi", "EnrollFromDefaultKeysApp.efi"}
OPTIONS = ("FIRMWARE_BOARD FIRMWARE_TARGET ARTEFACT_MODE ENABLE_FIRMWARE_FIXES "
           "ENABLE_CORE_ORDER ENABLE_EXPERIMENTAL_UEFI_SETTINGS CIX_RELEASE STMM STMM_SERVICES SFH "
           "TF_A ENABLE_TF_A_FIXES FIRMWARE_NETWORK RTL8126_UNDI RTL8126_DRIVER ENABLE_INLINE_ECC X86_OPROM_EMULATOR ENABLE_EXT4 ENABLE_DEVICETREE DEBUG_ON_UART3 "
           "UART3_ENABLE DEBUG_VERBOSE DEBUG_PRINT_ERROR_LEVEL DEBUG_ALLOW_LARGE_IMAGE FIRMWARE_DISTRO").split()


def require(ok, message):
    if not ok:
        raise ReconstructionError(message)


def digest(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size, f"missing or unsafe payload file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Exact vendor SHA-256 -> GenFw --zero SHA-256, verified across the retained
# 202208..202611 tools. A new input must be reviewed against its matching GenFw.
GENFW_ZERO = {
    "BurnImage.efi": {
        "bdf4900f4627c2b3f4369745d526b4e5b9aadf1fe6fbf3956d7d9c4f86600769":
            "744aa3087629362b3782db5814ba1690ef341d42d4013cc31d010ca3ade05a53",
        "45b518013f8bb7aedd2ce3942764d48b71502cd8d30fce77c0d0a0ced651da2a":
            "c1d03d0706ebebe9faacdca85c914c243e136a79442e3a49876cf7e60e61fe47",
    },
    "FlashUpdate.efi": {
        "159551827527b866bd7681e9233b5558227ac8749ab9654399bb672200286efd":
            "fa086671ddcc037e7a97203e47b0e2074e33de7bd0a1d1e819c66ca5ef9edadd",
        "bb75273d604da80daa694b612108cba9e2c6931b9ad0f684ca96c9bc18c27e34":
            "39febb97ccc4393fb502ba6b502d39f7faa8bcc9301dd517a47be95a74f1c79f",
    },
    "tools/LoadOpRom.efi": {
        "cc7ea954a014176d25b559d2a1c1dbd1f73fd899949a04a91e2eb12e465f75f5":
            "69918312b59cf70386a8eb723c09e51bd8b8dd473b2271134fbad5c0cf701448",
    },
}


def verify_staged_utilities(worktree, files, board, custom):
    """Verify copied tools and the exact debug-stripped custom exports."""
    base = worktree / "src/edk2-non-osi"
    flash = base / "Platform/CIX/Sky1/FlashTool"
    tools = {name: flash / name for name in ("BurnImage.efi", "FlashUpdate.efi")}
    if custom and board == "O6":
        tools["tools/LoadOpRom.efi"] = base / "Emulator/X86EmulatorDxe/AArch64/LoadOpRom.efi"
    for name, origin in tools.items():
        expected = digest(origin)
        if custom:
            expected = GENFW_ZERO[name].get(expected)
            require(expected, f"unreviewed GenFw input for {name}")
        require(files.get(name) == expected, f"wrong staged utility for {name}")


def offline_updaters(worktree):
    """Identify the original tools without exporting any executable."""
    flash = worktree / "src/edk2-non-osi/Platform/CIX/Sky1/FlashTool"
    inputs = {name: digest(flash / name) for name in ("FlashUpdate.efi", "BurnImage.efi")}
    for name, value in inputs.items():
        require(value in GENFW_ZERO[name], f"unreviewed offline updater input: {name}")
    return inputs


def inspect_stage(worktree, stage, options, report):
    """Only this invocation's fresh export may supply the complete payload."""
    board, target = options["FIRMWARE_BOARD"], options["FIRMWARE_TARGET"]
    custom = options["ARTEFACT_MODE"] == "custom"
    require(board in ("O6", "O6N") and target in ("RELEASE", "DEBUG"), "invalid board or target")
    require(custom or options["ARTEFACT_MODE"] == "upstream", "invalid artefact mode")
    require(options["SFH"] in ("", "vendor"), "source SFH is restricted to full-image builds")
    version = (worktree / "VERSION").read_text().strip()
    require(re.fullmatch(r"[0-9]+(?:[.][0-9]+){2}(?:-[0-9]+)?", version), "invalid release version")
    prefix = Path("edk2/radxa") / ("orion-" + board.lower()) / version
    entries = list(stage.rglob("*"))
    require(not stage.is_symlink() and all(not p.is_symlink() for p in entries), "symlink in payload")
    images = [p for p in entries if p.name in (FULL, OFFLINE)]
    require(len(images) == 1, "expected exactly one current full image")
    source = images[0].parent
    rel = source.relative_to(stage)
    # Ask the selected release for its layout, including any variant suffix.
    keys = ("FIRMWARE_TARGET", "ARTEFACT_MODE", "ENABLE_FIRMWARE_FIXES", "ENABLE_CORE_ORDER",
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS", "CIX_RELEASE", "STMM", "ENABLE_TF_A_FIXES",
            "DEBUG_ON_UART3", "UART3_ENABLE", "DEBUG_VERBOSE", "DEBUG_PRINT_ERROR_LEVEL")
    tf_a = options.get("TF_A") or "auto"
    if tf_a != "auto":
        require(custom and tf_a in ("unofficial", "vendor") and not options["CIX_RELEASE"],
                "invalid independent TF-A selection")
    log_fixes = options["ENABLE_TF_A_FIXES"].lower() in ("1", "true", "on", "yes")
    query = [sys.executable, str(worktree / "scripts/firmware_layout.py"), "leaf-path"]
    for key in keys:
        # Older release tools predate these switches. Do not send their
        # defaults, and never drop an explicitly requested implementation.
        if key == "STMM" and options[key] == "vendor":
            continue
        if key == "ENABLE_TF_A_FIXES" and (tf_a == "unofficial" or not log_fixes):
            continue
        if options[key]:
            query.extend(["--" + key.lower().replace("_", "-"), options[key]])
    leaf = subprocess.check_output(query, text=True).strip()
    for name, key in (("network", "FIRMWARE_NETWORK"), ("undi", "RTL8126_UNDI"), ("x86", "X86_OPROM_EMULATOR")):
        if options[key] not in ("", "auto"):
            leaf += f"+{name}_{options[key]}"
    require(options["ENABLE_EXT4"] in ("", "true", "false"), "expected canonical ENABLE_EXT4 selection")
    if options["ENABLE_EXT4"] == "true":
        require(custom, "ext4 requires a custom build")
        leaf += "+ext4"
    require(options["ENABLE_DEVICETREE"] in ("", "true", "false"), "expected canonical ENABLE_DEVICETREE")
    if options["ENABLE_DEVICETREE"] == "false":
        require(custom, "ACPI-only firmware requires a custom build")
        leaf += "+acpi_only"
    ecc = options.get("ENABLE_INLINE_ECC") or "auto"
    driver = options.get("RTL8126_DRIVER") or "auto"
    if driver != "auto":
        require(custom and driver in ("snp", "undi", "off"), "invalid RTL8126 selection")
        leaf += "+rtl8126_" + driver
        from ci.check_orion_network_inventory import check
        check(images[0].read_bytes(), board, options["FIRMWARE_NETWORK"], options["RTL8126_UNDI"],
              options["X86_OPROM_EMULATOR"], driver)
    if ecc != "auto":
        require(custom and ecc in ("true", "false"), "invalid Inline ECC selection")
        leaf += "+inline_ecc_" + ecc
    if tf_a != "auto":
        leaf += "+tf_a_" + tf_a
        if log_fixes:
            require(tf_a == "unofficial", "vendor TF-A does not support log changes")
            leaf += "+tf_a_fixes"
    require(rel == prefix / leaf, f"wrong board, version or options: expected {prefix / leaf}, found {rel}")
    if options["ENABLE_EXT4"] == "true":
        from ci.check_orion_network_inventory import ext4_driver
        ext4_driver(images[0].read_bytes(), True)
    if options["ENABLE_DEVICETREE"] == "false":
        from ci.check_orion_description import inspect_image
        inspect_image(images[0].read_bytes(), board, acpi_only=True)
    resolved = find_firmware_build_root(worktree, board, target)
    require(resolved, f"missing current raw build for {board} {target}")
    raw, _ = resolved
    from build.verify_tf_a import verify_selection
    verify_selection(worktree, raw, tf_a, log_fixes)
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
        require(len(records) == len(report["images"]), "duplicate chain validation records")
        record = records.get(str(raw / FULL), {})
        full_only = record.get("bl33_layout", {}).get("full_image_only")
        require(type(full_only) is bool, "missing validated flash layout")
        layout = json.loads((raw / "bl33-layout.json").read_text())
        require(digest(source / "bl33-layout.json") == digest(raw / "bl33-layout.json")
                and layout["full_image_only"] is full_only and layout.get("offline_only", False) is full_only,
                "staged layout disagrees with validated full image")
        if full_only:
            require(options["DEBUG_ALLOW_LARGE_IMAGE"] == "1", "missing offline sizing consent")
            require(set(files) == OFFLINE_FILES, "unexpected offline payload files")
            require(not (raw / OTA).exists() and not (raw / OTA).is_symlink(), "full-only layout has stale OTA")
            require(files[OFFLINE] == digest(raw / FULL) == record.get("image_sha256")
                    and len(records) == 1, "unverified offline image")
            require(files["BuildOptions"] == digest(raw / "BuildOptions"), "wrong offline BuildOptions")
            return source, Path("offline-only") / rel.relative_to("edk2/radxa"), files, True
    if driver == "snp":
        expected.add("rge-license")
        require(files.get("rge-license") == digest(ROOT / "scripts/experimental/rtl8126/rge-license"),
                "missing or incorrect native RTL8126 licence")
    if tf_a == "unofficial":
        expected.add("tf-a.json")
        require(ecc == "auto" and files.get("tf-a.json") == digest(raw / "tf-a.json"),
                "unexpected independent TF-A provenance")
    elif ecc == "auto":
        expected.add(OTA)
    else:
        from inline_ecc import verify
        expected.add("inline-ecc.json")
        require(not os.path.lexists(raw / OTA), "explicit Inline ECC cannot include OTA")
        require(files.get("inline-ecc.json") == digest(raw / "inline-ecc.json") and
                json.loads((raw / "inline-ecc.json").read_bytes()) == verify(
                    (raw / FULL).read_bytes(), ecc, (raw / "Firmwares/memory_config.bin").read_bytes()),
                "incorrect Inline ECC request or provenance")
    require(set(files) == expected, f"missing or unexpected payload files: {sorted(set(files) ^ expected)}")
    for name in (FULL, OTA):
        if name not in expected:
            continue
        require(files[name] == digest(raw / name), f"staged {name} differs from current build")
        if custom:
            # The same digest must hold for the exact raw path in this invocation's
            # chain report, the staged payload, and the copy delivered to the ESP.
            require(records.get(str(raw / name), {}).get("image_sha256") == files[name],
                    f"unverified {name} for {raw}")
            if name == OTA:
                require(records[str(raw / name)]["uefi"] == record["uefi"], "OTA and full UEFI differ")
    if custom:
        required_images = {str(raw / name) for name in expected & {FULL, OTA}}
        require(set(records) == required_images, "unexpected chain validation records")
    for name in ("BuildOptions", "Shell.efi", "VariableInfo.efi", "EnrollFromDefaultKeysApp.efi"):
        origin = raw if name == "BuildOptions" else raw / "AARCH64"
        require(files[name] == digest(origin / name), f"wrong build for {name}")
    require(files[START] == digest(worktree / ("custom" if custom else "src") / "scripts" / START),
            "staged startup script differs from selected source")
    verify_staged_utilities(worktree, files, board, custom)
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


def require_temporary_root(root: Path) -> None:
    """Keep enlarged qualification kits off the default or a mounted boot partition."""
    target = root.resolve()
    scratch = Path(tempfile.gettempdir()).resolve()
    require(target != scratch and target.is_relative_to(scratch)
            and not any(target.is_relative_to(Path(name).resolve()) for name in ("/boot", "/efi"))
            and target.is_dir() and not any(target.iterdir())
            and not any((parent / "EFI").is_dir() for parent in (target, *target.parents) if parent != scratch),
            "Enlarged BL33 images are offline only. Use a new INSTALL_ROOT=$(mktemp -d) on temporary storage.")


def deliver(source, root, relative, manifest, force):
    """Verify a private copy first and publish the entry script last."""
    files = manifest["sha256"]
    offline = manifest.get("offline_only", False)
    require(type(offline) is bool and offline is manifest.get("full_image_only", False),
            "inconsistent deployment flags")
    if offline:
        require(relative.parts[0] == "offline-only" and set(files) == OFFLINE_FILES,
                "refusing mixed offline and deployable payloads")
    else:
        ecc = manifest.get("options", {}).get("ENABLE_INLINE_ECC") in ("true", "false")
        tf_a = manifest.get("options", {}).get("TF_A") == "unofficial"
        require(not (ecc and tf_a), "incompatible trusted firmware selection")
        extra = "inline-ecc.json" if ecc else "tf-a.json" if tf_a else OTA
        require(relative.parts[0] == "edk2" and REQUIRED | {extra} <= set(files)
                and (OTA in files) != (ecc or tf_a) and OFFLINE not in files
                and ("tf-a.json" in files) == tf_a and ("inline-ecc.json" in files) == ecc,
                "incomplete or offline deployment payload")
    root = root.resolve()
    check_install_root(root, sum((source / name).stat().st_size for name in files))
    dest = root / relative
    names = set(files) | {RECEIPT}
    for name in names | {"tf-a.json", "inline-ecc.json", "rge-license", OTA, "tools/LoadOpRom.efi", "bl33-layout.json"}:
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
    if offline and dest.exists():
        require(all(p.is_file() and p.name in names and not p.is_symlink() for p in dest.iterdir()),
                "unexpected files in offline destination")
    with tempfile.TemporaryDirectory(dir=root, prefix=".orion-copy-") as tmp:
        copy = Path(tmp)
        for name, expected in files.items():
            path = copy / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, path)
            require(digest(path) == expected, f"digest mismatch copying {name}")
        (copy / RECEIPT).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        # Never leave a previous launch script next to a partially updated kit.
        if force and not offline:
            (dest / START).unlink(missing_ok=True)
        last = RECEIPT if offline else START
        for name in [*sorted(names - {last}), last]:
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
    if full_only:
        manifest["offline_only"] = True
        manifest["updater_input_sha256"] = offline_updaters(wt)
        print("[stage] Offline only. No update script or utilities. Do not flash: secure NOR may overlap BL33.")
    mirror = args.dist_root / ("offline" if full_only else "staged") / Path(*safe_path_components(args.release)) / board / target
    mirror /= hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    require(mirror.resolve().is_relative_to(args.dist_root.resolve()), "staged path escapes dist")
    mirror.mkdir(parents=True, exist_ok=True)
    path = deliver(source, mirror, rel, manifest, True)
    label = "Offline evidence" if full_only else "Current verified payload"
    print(f"[stage] {label}: {path}")
    print(f"[stage] Manifest: {path / RECEIPT}")
    if args.install_root is not None:
        if full_only:
            require_temporary_root(args.install_root)
        installed = deliver(path, args.install_root, rel, manifest, args.force)
        kind = "offline evidence" if full_only else "verified payload"
        print(f"[install] Copied {kind} to {installed}")


if __name__ == "__main__":
    main_wrapper(main)
