#!/usr/bin/env python3
"""Mirror useful rendered-worktree build outputs to the build-branch dist tree."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import ReconstructionError, bootloader1_report_path, main_wrapper, truthy


HELP = """mirror-build-outputs

The build branch renders firmware source targets into cached worktrees, then
delegates the actual firmware build there. This helper copies the useful output
artefacts back to the build checkout so users do not have to find them below
.cache/edk2-cix/worktrees/.

Mirrored outputs:
  - everything produced below the rendered worktree dist/ directory, preserving
    relative paths;
  - selected raw firmware images and build metadata from src/Build/<board>/<target>.

The mirror is intentionally a copy, not a symlink, so outputs remain available
after stale rendered worktrees are cleaned.
"""

OFFLINE = "bl33-offline.spi"
RAW_OUTPUTS = (
    "BuildOptions",
    "bl33-layout.json",
    "debug-category-audit.json",
    "firmware-rebuild.txt",
    "firmware-rebuild.json",
    "cix_flash_all.bin",
    "cix_flash_all.raw",
    "cix_flash_ota.bin",
    "cix_flash_ota.bin.tmp",
    "sfh-validation.json",
    "inline-ecc.json",
    "tf-a.json",
    "Firmwares/bootloader3.img",
    "Firmwares/csu_pm_config.bin",
    "Firmwares/memory_config.bin",
    "FV/SKY1_BL33_UEFI.fd",
)

SAFE_COMPONENT_RE = re.compile(r"[^A-Za-z0-9._+-]+")
DIST_OUTPUT_TARGETS = {"build-all", "buildbox-targz", "buildbox-zip"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=HELP,
    )
    p.add_argument("--repo-root", type=Path, required=True, help="build-branch checkout root")
    p.add_argument("--worktree", type=Path, required=True, help="rendered source worktree root")
    p.add_argument("--dist-root", type=Path, required=True, help="destination dist directory")
    p.add_argument("--release", required=True, help="source-target label used for destination paths")
    p.add_argument("--build-target", required=True, help="delegated build target that produced the outputs")
    p.add_argument("--board", required=True, help="firmware board, for example O6")
    p.add_argument("--firmware-target", required=True, help="firmware target, for example RELEASE")
    p.add_argument("--artefact-mode", required=True, help="firmware artefact mode, for example custom")
    p.add_argument("--ci-render-commit", default="", help="rendered HEAD observed before the CI build")
    p.add_argument("--v", default=os.environ.get("V", "0"))
    return p


def firmware_target_prefix(target: str) -> str:
    value = target.strip()
    if not value:
        raise ReconstructionError("firmware target must not be empty")
    return value.upper()


def find_firmware_build_root(
    worktree: Path,
    board: str,
    target: str,
) -> tuple[Path, str] | None:
    build_root = worktree / "src" / "Build" / board
    if not build_root.is_dir():
        return None

    prefix = firmware_target_prefix(target)
    if "_" in prefix:
        candidate = build_root / prefix
        return (candidate, prefix) if candidate.is_dir() else None

    candidates = [
        path
        for path in sorted(build_root.glob(f"{prefix}_*"))
        if path.is_dir()
        and re.fullmatch(rf"{re.escape(prefix)}_[A-Z0-9]+", path.name)
        and any((path / relative_name).is_file() for relative_name in RAW_OUTPUTS)
    ]
    if not candidates:
        return None
    if len(candidates) > 1:
        leaves = ", ".join(path.name for path in candidates)
        raise ReconstructionError(
            f"multiple {prefix} firmware output trees exist for {board}: {leaves}; "
            "clean the rendered source worktree before rebuilding"
        )
    return candidates[0], candidates[0].name


def safe_path_components(value: str) -> list[str]:
    label = value.strip()
    for prefix in ("refs/heads/",):
        if label.startswith(prefix):
            label = label[len(prefix) :]
    for prefix in ("source/cache/release/",):
        if label.startswith(prefix):
            label = label[len(prefix) :]

    parts: list[str] = []
    for raw_part in label.split("/"):
        part = raw_part.strip()
        if not part or part in {".", ".."}:
            continue
        parts.append(SAFE_COMPONENT_RE.sub("_", part))
    if not parts:
        return ["default-source-target"]
    return parts


def ensure_inside(path: Path, root: Path) -> None:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ReconstructionError(f"refusing to write outside dist root: {path}") from exc


def copy_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        if destination.exists() or destination.is_symlink():
            if destination.is_dir() and not destination.is_symlink():
                raise ReconstructionError(f"cannot replace directory with symlink: {destination}")
            destination.unlink()
        os.symlink(os.readlink(source), destination)
        return
    shutil.copy2(source, destination)


def mirror_dist_outputs(worktree: Path, dist_root: Path) -> list[Path]:
    source_root = worktree / "dist"
    copied: list[Path] = []
    if not source_root.is_dir():
        return copied

    if any(source_root.rglob(OFFLINE)):
        raise ReconstructionError("refusing to distribute an offline BL33 export")
    for item in sorted(source_root.rglob("*")):
        if item.is_dir():
            continue
        relative = item.relative_to(source_root)
        destination = dist_root / relative
        ensure_inside(destination, dist_root)
        copy_file(item, destination)
        copied.append(destination)
    return copied


def record_ci_build(repo: Path, worktree: Path, release: str, board: str, leaf: str,
                    render_commit: str, destination: Path) -> None:
    def git_bytes(root: Path, *args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(root), *args])

    if git_bytes(worktree, "rev-parse", "HEAD").decode().strip() != render_commit:
        raise ReconstructionError("rendered checkout changed during firmware build")
    commit_object = git_bytes(worktree, "cat-file", "commit", render_commit)
    built = worktree.resolve() / "src" / "Build" / board / leaf
    record = {
        "harness_commit": git_bytes(repo, "rev-parse", "HEAD").decode().strip(),
        "release": release, "board": board, "build_leaf": leaf,
        "render_commit": render_commit,
        # A fresh consumer may lack this ephemeral commit. Preserve the Git
        # object so its hash and tree can be verified independently.
        "render_commit_object": base64.b64encode(commit_object).decode("ascii"),
    }
    for name, field in (("cix_flash_all.bin", "image_sha256"), ("BuildOptions", "build_options_sha256")):
        path = built / name
        if not path.is_file() or path != path.resolve():
            raise ReconstructionError(f"missing or symlinked producer output: {path}")
        record[field] = hashlib.sha256(path.read_bytes()).hexdigest()
    destination.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")


def mirror_raw_outputs(
    worktree: Path,
    dist_root: Path,
    release: str,
    artefact_mode: str,
    board: str,
    firmware_target: str,
    validation_report: Path | None = None,
) -> list[Path]:
    copied: list[Path] = []
    resolved = find_firmware_build_root(worktree, board, firmware_target)
    if resolved is None:
        return copied
    source_root, leaf = resolved

    offline = False
    layout = source_root / "bl33-layout.json"
    if artefact_mode.split("+", 1)[0] == "custom" and layout.is_file():
        data = json.loads(layout.read_text())
        offline = data["full_image_only"]
        if type(offline) is not bool or data.get("offline_only", False) is not offline:
            raise ReconstructionError("inconsistent BL33 deployment policy")
        if offline and os.path.lexists(source_root / "cix_flash_ota.bin"):
            raise ReconstructionError("offline BL33 has stale OTA")
    if validation_report is not None and artefact_mode.split("+", 1)[0] == "custom":
        chain = validation_report.with_name("firmware-chain-validation.json")
        if chain.is_file():
            image = source_root / "cix_flash_all.bin"
            audit = json.loads(chain.read_text())
            rows = [r for r in audit["images"] if r["path"] == str(image)]
            if (audit["status"] != "verified" or len(rows) != 1
                    or rows[0]["bl33_layout"]["full_image_only"] is not offline
                    or rows[0]["image_sha256"] != hashlib.sha256(image.read_bytes()).hexdigest()):
                raise ReconstructionError("raw BL33 deployment policy differs from verified flash image")
    variants = artefact_mode.split("+")
    ecc = next((v.removeprefix("inline_ecc_") for v in variants if v.startswith("inline_ecc_")), None)
    independent = "tf_a_unofficial" in variants
    from build.verify_tf_a import verify_selection
    explicit = [v for v in variants if v in ("tf_a_vendor", "tf_a_unofficial")]
    if (len(explicit) > 1 or (independent and ecc is not None)
            or (explicit and any(v.startswith("cix_") for v in variants))):
        raise ReconstructionError("mixed trusted firmware selections")
    verify_selection(worktree, source_root, explicit[0][5:] if explicit else "auto", "tf_a_fixes" in variants)
    if ecc is not None:
        from inline_ecc import verify
        if os.path.lexists(source_root / "cix_flash_ota.bin") or verify(
                (source_root / "cix_flash_all.bin").read_bytes(), ecc,
                (source_root / "Firmwares/memory_config.bin").read_bytes()
        ) != json.loads((source_root / "inline-ecc.json").read_bytes()):
            raise ReconstructionError("invalid full-image Inline ECC selection")
    source_sfh = "source_sfh" in artefact_mode.split("+")
    if source_sfh:
        try:
            report = json.loads((source_root / "sfh-validation.json").read_text())
            image_digest = hashlib.sha256((source_root / "cix_flash_all.bin").read_bytes()).hexdigest()
        except (OSError, ValueError) as error:
            raise ReconstructionError(f"cannot verify source SFH output: {error}") from error
        if not isinstance(report, dict) or report.get("image_sha256") != image_digest:
            raise ReconstructionError("source SFH receipt does not match the full SPI image")

    destination_root = dist_root / "build"
    for component in safe_path_components(release):
        destination_root /= component
    destination_root = destination_root / artefact_mode / board / leaf
    ensure_inside(destination_root, dist_root)
    if destination_root.exists():
        shutil.rmtree(destination_root)

    if "rtl8126_snp" in variants:
        licence = destination_root / "rge-license"
        copy_file(worktree / "custom/overlay/edk2-platforms/Platform/Radxa/Drivers/OrionSnp/rge-license", licence)
        copied.append(licence)
    for relative_name in RAW_OUTPUTS:
        if relative_name == "tf-a.json" and not independent:
            continue
        if relative_name == "inline-ecc.json" and ecc is None:
            continue
        if relative_name == "sfh-validation.json" and not source_sfh:
            continue
        if source_sfh and relative_name in {"cix_flash_ota.bin", "cix_flash_ota.bin.tmp"}:
            continue
        if artefact_mode.split("+", 1)[0] == "custom" and relative_name in {"cix_flash_all.raw", "cix_flash_ota.bin.tmp"}:
            continue
        if artefact_mode.split("+", 1)[0] != "custom" and relative_name.startswith("firmware-rebuild."):
            continue
        source = source_root / relative_name
        if not source.is_file() and not source.is_symlink():
            continue
        destination = destination_root / (OFFLINE if offline and relative_name == "cix_flash_all.bin" else relative_name)
        ensure_inside(destination, dist_root)
        copy_file(source, destination)
        copied.append(destination)
    if validation_report is not None and validation_report.is_file():
        destination = destination_root / "bootloader1-validation.json"
        copy_file(validation_report, destination)
        copied.append(destination)
    if artefact_mode.split("+", 1)[0] == "custom" and validation_report is not None:
        chain_report = validation_report.with_name("firmware-chain-validation.json")
        if chain_report.is_file():
            destination = destination_root / chain_report.name
            copy_file(chain_report, destination)
            copied.append(destination)
    return copied


def main() -> None:
    args = parser().parse_args()
    verbose = truthy(args.v)
    repo_root = args.repo_root.resolve()
    worktree = args.worktree.resolve()
    dist_root = args.dist_root
    if not dist_root.is_absolute():
        dist_root = repo_root / dist_root
    dist_root = dist_root.resolve()

    if not worktree.is_dir():
        raise ReconstructionError(f"rendered worktree does not exist: {worktree}")
    dist_root.mkdir(parents=True, exist_ok=True)

    copied = []
    copied.extend(
        mirror_raw_outputs(
            worktree,
            dist_root,
            args.release,
            args.artefact_mode,
            args.board,
            args.firmware_target,
            validation_report=bootloader1_report_path(repo_root, worktree, args.board, args.firmware_target),
        )
    )

    if args.build_target in DIST_OUTPUT_TARGETS:
        copied.extend(mirror_dist_outputs(worktree, dist_root))
    if args.ci_render_commit:
        images = [path for path in copied if path.name in ("cix_flash_all.bin", OFFLINE)]
        if len(images) != 1:
            raise ReconstructionError("CI firmware requires exactly one mirrored full flash image")
        directory = images[0].parent
        destination = directory / "firmware-build-source.json"
        record_ci_build(repo_root, worktree, args.release, args.board, directory.name, args.ci_render_commit, destination)
        copied.append(destination)
    if not copied:
        return
    if verbose:
        for path in copied:
            print(f"mirrored {path.relative_to(dist_root)}", file=sys.stderr)
    print(f"[output] Mirrored {len(copied)} build artefact(s) to {dist_root}")
    if args.artefact_mode.split("+", 1)[0] == "custom":
        for path in copied:
            if path.name in ("cix_flash_all.bin", OFFLINE):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                label = "Offline image (do not flash)" if path.name == OFFLINE else "Full-flash image"
                print(f"[output] {label}: {path}")
                print(f"[output] SHA-256: {digest}")


if __name__ == "__main__":
    main_wrapper(main)
