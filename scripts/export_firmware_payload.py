#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

import firmware_layout
from firmware_metadata_audit import audit_targets, format_findings


SCRIPT_PATH = pathlib.Path(__file__).resolve()
REPO_ROOT = SCRIPT_PATH.parent.parent
BASETOOLS_GENFW = (
    REPO_ROOT / "src" / "edk2" / "BaseTools" / "Source" / "C" / "bin" / "GenFw"
)
GENFW_ENV = "EDK2_CIX_GENFW"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Stage, install, or archive the deployable firmware payload without "
            "building a Debian package."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo-root", type=pathlib.Path, default=REPO_ROOT)
    common.add_argument("--board", default="O6")
    common.add_argument("--product", default="orion-o6")
    common.add_argument("--target", default="RELEASE_GCC5")
    common.add_argument(
        "--artefact-mode",
        choices=("custom", "upstream"),
        default=os.environ.get("ARTEFACT_MODE", "custom"),
    )
    common.add_argument("--version")
    common.add_argument("--relative-leaf", default="")

    stage = subparsers.add_parser("stage", parents=[common])
    stage.add_argument("--output-dir", type=pathlib.Path, required=True)

    install = subparsers.add_parser("install", parents=[common])
    install.add_argument("--install-root", type=pathlib.Path, required=True)

    zip_cmd = subparsers.add_parser("zip", parents=[common])
    zip_cmd.add_argument("--output", type=pathlib.Path, required=True)

    targz = subparsers.add_parser("targz", parents=[common])
    targz.add_argument("--output", type=pathlib.Path, required=True)

    return parser.parse_args()


def detect_version(repo_root: pathlib.Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    return firmware_layout.read_version(repo_root)


def copy_required_file(source: pathlib.Path, destination: pathlib.Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def parse_build_options(path: pathlib.Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Active Platform: "):
            result["active_platform"] = line.partition(": ")[2].strip()
        elif line.startswith("Flash Image Definition: "):
            result["flash_definition"] = line.partition(": ")[2].strip()
    return result


def cksum_key(value: str) -> str:
    result = subprocess.run(
        ["cksum"],
        input=value,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.split()[0]


def resolve_temp_root(repo_root: pathlib.Path) -> pathlib.Path:
    resolver = repo_root / "scripts" / "resolve_temp_root.sh"
    if resolver.is_file():
        result = subprocess.run(
            [str(resolver)],
            check=True,
            capture_output=True,
            text=True,
        )
        resolved = result.stdout.strip()
        if resolved:
            return pathlib.Path(resolved)

    for name in ("TMPDIR", "TMP", "TEMP", "TEMPDIR", "XDG_RUNTIME_DIR"):
        value = os.environ.get(name)
        if not value:
            continue
        candidate = pathlib.Path(value)
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return candidate

    for candidate in (pathlib.Path("/var/tmp"), pathlib.Path("/tmp")):
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return candidate

    return pathlib.Path("/tmp")


def custom_basetools_genfw(repo_root: pathlib.Path) -> pathlib.Path:
    workspace_root = os.environ.get("CUSTOM_EDK2_WORKSPACE_ROOT")
    if workspace_root:
        return pathlib.Path(workspace_root) / "BaseTools" / "Source" / "C" / "bin" / "GenFw"

    workspace_key = cksum_key(str(repo_root))
    return (
        resolve_temp_root(repo_root)
        / f"edk2-cix-custom-workspace-{workspace_key}"
        / "BaseTools"
        / "Source"
        / "C"
        / "bin"
        / "GenFw"
    )


def resolve_genfw(repo_root: pathlib.Path) -> pathlib.Path:
    explicit_genfw = os.environ.get(GENFW_ENV)
    if explicit_genfw:
        explicit_path = pathlib.Path(explicit_genfw)
        if explicit_path.is_file():
            return explicit_path
        raise RuntimeError(f"{GENFW_ENV} points to {explicit_path}, but that file does not exist.")

    local_genfw = repo_root / "src" / BASETOOLS_GENFW.relative_to(REPO_ROOT / "src")
    if local_genfw.is_file():
        return local_genfw
    custom_genfw = custom_basetools_genfw(repo_root)
    if custom_genfw.is_file():
        return custom_genfw
    resolved = shutil.which("GenFw")
    if resolved:
        return pathlib.Path(resolved)
    raise RuntimeError(
        "GenFw was not found. Run `make -C src prepare-basetools-c` before staging a "
        f"custom payload. Checked {local_genfw} and {custom_genfw}."
    )


def zero_debug_metadata(genfw: pathlib.Path, source: pathlib.Path, destination: pathlib.Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [str(genfw), "--zero", "-o", str(destination), str(source)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip() or "unknown GenFw failure"
        raise RuntimeError(f"Failed to zero debug metadata in {source}: {stderr}")
    sidecar_path = destination.with_suffix(".txt")
    if sidecar_path.exists():
        sidecar_path.unlink()


def resolve_repo_relative_board_file(
    repo_root: pathlib.Path,
    board: str,
    suffix: str,
) -> str:
    search_root = repo_root / "src" / "edk2-platforms" / "Platform" / "Radxa"
    candidates = sorted(search_root.rglob(f"{board}{suffix}"))
    if len(candidates) != 1:
        rendered = ", ".join(candidate.relative_to(repo_root).as_posix() for candidate in candidates)
        raise RuntimeError(
            f"Expected exactly one {board}{suffix} under {search_root}, found {len(candidates)}"
            + (f": {rendered}" if rendered else "")
        )
    return candidates[0].resolve().relative_to(repo_root.resolve()).as_posix()


def normalize_build_options_path(value: str, repo_root: pathlib.Path) -> str:
    rendered = value.strip()
    if not rendered:
        return rendered
    candidate = pathlib.Path(rendered)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            return candidate.as_posix()
    return candidate.as_posix()


def validate_custom_build_options(
    path: pathlib.Path,
    repo_root: pathlib.Path,
    expected_active_platform: str,
    expected_flash_definition: str,
) -> None:
    parsed = parse_build_options(path)
    active_platform = normalize_build_options_path(parsed.get("active_platform", ""), repo_root)
    if active_platform != expected_active_platform:
        raise RuntimeError(
            f"Expected BuildOptions Active Platform to be {expected_active_platform}, got "
            f"{active_platform or 'missing'}"
        )
    flash_definition = normalize_build_options_path(parsed.get("flash_definition", ""), repo_root)
    if flash_definition != expected_flash_definition:
        raise RuntimeError(
            f"Expected BuildOptions Flash Image Definition to be {expected_flash_definition}, got "
            f"{flash_definition or 'missing'}"
        )


def should_stage_load_op_rom(board: str, artefact_mode: str) -> bool:
    return artefact_mode == "custom" and board.upper() == "O6"


def audit_custom_payload(
    stage_root: pathlib.Path,
    build_dir: pathlib.Path,
    board: str,
    target: str,
) -> None:
    if target.upper().startswith("DEBUG"):
        # DEBUG firmware intentionally retains source/debug breadcrumbs, so the
        # release-focused custom payload audit is not applicable there.
        return

    targets: list[tuple[str, pathlib.Path]] = []
    for path in sorted(stage_root.rglob("*")):
        if path.is_file():
            targets.append((path.relative_to(stage_root).as_posix(), path))

    bootloader3_path = build_dir / "Firmwares" / "bootloader3.img"
    targets.append((f"Build/{board}/{target}/Firmwares/bootloader3.img", bootloader3_path))

    findings = audit_targets(targets)
    if findings:
        rendered = "\n".join(f"  - {line}" for line in format_findings(findings))
        raise RuntimeError(
            "Refusing to stage the custom payload because shipped artefacts still expose "
            f"debug metadata or workspace breadcrumbs:\n{rendered}"
        )


def payload_mapping(
    repo_root: pathlib.Path, board: str, target: str, artefact_mode: str
) -> list[tuple[pathlib.Path, pathlib.Path]]:
    build_dir = repo_root / "src" / "Build" / board / target
    flash_tool_dir = (
        repo_root / "src" / "edk2-non-osi" / "Platform" / "CIX" / "Sky1" / "FlashTool"
    )
    payload = [
        (build_dir / "cix_flash_all.bin", pathlib.Path("cix_flash_all.bin")),
        (build_dir / "cix_flash_ota.bin", pathlib.Path("cix_flash_ota.bin")),
        (build_dir / "BuildOptions", pathlib.Path("BuildOptions")),
        (
            build_dir / "AARCH64" / "EnrollFromDefaultKeysApp.efi",
            pathlib.Path("EnrollFromDefaultKeysApp.efi"),
        ),
        (
            build_dir / "AARCH64" / "VariableInfo.efi",
            pathlib.Path("VariableInfo.efi"),
        ),
        (build_dir / "AARCH64" / "Shell.efi", pathlib.Path("Shell.efi")),
        (
            flash_tool_dir / "BurnImage.efi",
            pathlib.Path("BurnImage.efi"),
        ),
        (
            flash_tool_dir / "FlashUpdate.efi",
            pathlib.Path("FlashUpdate.efi"),
        ),
        (repo_root / ("custom" if artefact_mode == "custom" else "src") / "scripts" / "startup.nsh", pathlib.Path("startup.nsh")),
    ]
    stamp = build_dir / ".edk2-cix-build-config"
    if os.path.lexists(build_dir / "tf-a.json") and not stamp.is_file():
        raise RuntimeError("TF-A receipt without build selection")
    if (build_dir / "inline-ecc.json").exists() and not stamp.is_file():
        raise RuntimeError("Inline ECC receipt without build selection")
    if artefact_mode == "custom" and stamp.is_file():
        choices = dict(line.split("=", 1) for line in stamp.read_text().splitlines() if "=" in line)
        ecc = choices.get("ENABLE_INLINE_ECC", "auto")
        if ecc == "auto" and (build_dir / "inline-ecc.json").exists():
            raise RuntimeError("stale Inline ECC selection")
        if ecc != "auto":
            from inline_ecc import verify
            receipt = build_dir / "inline-ecc.json"
            if ((build_dir / "cix_flash_ota.bin").exists() or
                    verify((build_dir / "cix_flash_all.bin").read_bytes(), ecc,
                           (build_dir / "Firmwares/memory_config.bin").read_bytes()) != json.loads(receipt.read_bytes())):
                raise RuntimeError("Inline ECC requires a verified full image without OTA")
            payload = [entry for entry in payload if entry[1].name != "cix_flash_ota.bin"]
            payload.append((receipt, pathlib.Path("inline-ecc.json")))
        if choices.get("TF_A") == "unofficial":
            sys.path.insert(0, str(repo_root / "src/scripts"))
            from independent_tf_a import check_output
            check_output(repo_root, build_dir, choices["TF_A_LOG"] == "on")
            payload = [entry for entry in payload if entry[1].name != "cix_flash_ota.bin"]
            payload.append((build_dir / "tf-a.json", pathlib.Path("tf-a.json")))
        elif os.path.lexists(build_dir / "tf-a.json"):
            raise RuntimeError("stale TF-A selection")
        if choices.get("RTL8126_DRIVER") == "snp":
            driver = repo_root / "custom/overlay/edk2-platforms/Platform/Radxa/Drivers/OrionSnp"
            payload.append((driver / "rge-license", pathlib.Path("rge-license")))
    if should_stage_load_op_rom(board, artefact_mode):
        payload.append(
            (
                repo_root
                / "src"
                / "edk2-non-osi"
                / "Emulator"
                / "X86EmulatorDxe"
                / "AArch64"
                / "LoadOpRom.efi",
                pathlib.Path("tools") / "LoadOpRom.efi",
            )
        )
    if artefact_mode == "custom":
        layout_report = build_dir / "bl33-layout.json"
        if layout_report.is_file():
            layout = json.loads(layout_report.read_text())
            if layout.get("full_image_only") is True:
                if layout.get("offline_only") is not True or (build_dir / "cix_flash_ota.bin").exists():
                    raise RuntimeError("Invalid offline BL33 layout or stale OTA image")
                # No Shell entry point, updater or recognised update filename.
                return [
                    (build_dir / "cix_flash_all.bin", pathlib.Path("bl33-offline.spi")),
                    (build_dir / "BuildOptions", pathlib.Path("BuildOptions")),
                    (layout_report, pathlib.Path("bl33-layout.json")),
                ]
            if layout.get("full_image_only") is not False or layout.get("offline_only", False) is not False:
                raise RuntimeError("Invalid BL33 deployment policy")
            payload.append((layout_report, pathlib.Path("bl33-layout.json")))
    return payload


def stage_payload(
    repo_root: pathlib.Path,
    board: str,
    product: str,
    target: str,
    artefact_mode: str,
    output_dir: pathlib.Path,
    *,
    allow_offline: bool = False,
) -> pathlib.Path:
    payload = payload_mapping(repo_root, board, target, artefact_mode)
    if not allow_offline and any(dest.name == "bl33-offline.spi" for _, dest in payload):
        raise RuntimeError("Enlarged BL33 is offline only and cannot be installed or archived")
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    build_dir = repo_root / "src" / "Build" / board / target
    expected_active_platform = resolve_repo_relative_board_file(repo_root, board, ".dsc")
    expected_flash_definition = resolve_repo_relative_board_file(repo_root, board, ".fdf")
    genfw = resolve_genfw(repo_root) if artefact_mode == "custom" else None
    zero_debug_names = {"BurnImage.efi", "FlashUpdate.efi"}
    if should_stage_load_op_rom(board, artefact_mode):
        zero_debug_names.add("LoadOpRom.efi")

    for source, relative_destination in payload:
        destination = output_dir / relative_destination
        if artefact_mode == "custom" and source.name in zero_debug_names:
            assert genfw is not None
            zero_debug_metadata(genfw, source, destination)
        else:
            copy_required_file(source, destination)

    if artefact_mode == "custom":
        validate_custom_build_options(
            output_dir / "BuildOptions",
            repo_root,
            expected_active_platform,
            expected_flash_definition,
        )
        audit_custom_payload(output_dir, build_dir, board, target)
    return output_dir


def install_payload(
    repo_root: pathlib.Path,
    board: str,
    product: str,
    target: str,
    artefact_mode: str,
    install_root: pathlib.Path,
    version: str,
    relative_leaf: pathlib.Path,
) -> pathlib.Path:
    destination = install_root / version
    if relative_leaf.parts:
        destination /= relative_leaf
    with tempfile.TemporaryDirectory(prefix=f"{product}-{version}-stage-") as tmpdir_text:
        stage_dir = pathlib.Path(tmpdir_text) / version
        if relative_leaf.parts:
            stage_dir /= relative_leaf
        stage_payload(repo_root, board, product, target, artefact_mode, stage_dir)
        if destination.exists():
            shutil.rmtree(destination)
        try:
            shutil.copytree(stage_dir, destination)
        except PermissionError as exc:
            raise SystemExit(
                f"Cannot install firmware payload to {destination}: {exc.strerror}. "
                "Use the stage/zip/targz commands for packaging workflows, or pass "
                "--install-root to a writable live-system mount such as "
                "/boot/efi/edk2/radxa/orion-o6."
            ) from exc
    return destination


def archive_root_path(product: str, version: str, relative_leaf: pathlib.Path) -> pathlib.Path:
    root = pathlib.Path("edk2") / "radxa" / product / version
    if relative_leaf.parts:
        return root / relative_leaf
    return root


def create_zip(
    repo_root: pathlib.Path,
    board: str,
    product: str,
    target: str,
    artefact_mode: str,
    output_path: pathlib.Path,
    version: str,
    relative_leaf: pathlib.Path,
) -> pathlib.Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{product}-{version}-zip-") as tmpdir_text:
        tmpdir = pathlib.Path(tmpdir_text)
        stage_base = tmpdir / archive_root_path(product, version, relative_leaf)
        stage_payload(repo_root, board, product, target, artefact_mode, stage_base)
        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(stage_base.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(tmpdir))
    return output_path


def create_targz(
    repo_root: pathlib.Path,
    board: str,
    product: str,
    target: str,
    artefact_mode: str,
    output_path: pathlib.Path,
    version: str,
    relative_leaf: pathlib.Path,
) -> pathlib.Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{product}-{version}-tar-") as tmpdir_text:
        tmpdir = pathlib.Path(tmpdir_text)
        stage_base = tmpdir / archive_root_path(product, version, relative_leaf)
        stage_payload(repo_root, board, product, target, artefact_mode, stage_base)
        with tarfile.open(output_path, "w:gz") as archive:
            archive.add(tmpdir / "edk2", arcname="edk2")
    return output_path


def main() -> None:
    args = parse_args()
    repo_root = args.repo_root.resolve()
    version = detect_version(repo_root, args.version)
    relative_leaf = pathlib.Path(args.relative_leaf)
    suppress_output = os.environ.get("EDK2_CIX_SUPPRESS_EXPORT_OUTPUT", "0") == "1"

    if args.command == "stage":
        destination = stage_payload(
            repo_root,
            args.board,
            args.product,
            args.target,
            args.artefact_mode,
            args.output_dir.resolve(),
            allow_offline=True,
        )
        if not suppress_output:
            print(destination)
    elif args.command == "install":
        destination = install_payload(
            repo_root,
            args.board,
            args.product,
            args.target,
            args.artefact_mode,
            args.install_root.resolve(),
            version,
            relative_leaf,
        )
        if not suppress_output:
            print(destination)
    elif args.command == "zip":
        destination = create_zip(
            repo_root,
            args.board,
            args.product,
            args.target,
            args.artefact_mode,
            args.output.resolve(),
            version,
            relative_leaf,
        )
        if not suppress_output:
            print(destination)
    elif args.command == "targz":
        destination = create_targz(
            repo_root,
            args.board,
            args.product,
            args.target,
            args.artefact_mode,
            args.output.resolve(),
            version,
            relative_leaf,
        )
        if not suppress_output:
            print(destination)


if __name__ == "__main__":
    main()
