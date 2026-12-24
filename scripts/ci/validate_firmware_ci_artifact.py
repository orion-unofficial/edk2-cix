#!/usr/bin/env python3
"""Bind the selected CI firmware image to its build and vendor evidence."""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import re
import struct

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bl33_layout import AUDITED_BL1, check_fd
from firmware_chain import ChainError, parse_fip
from reconstruction_common import NATIVE_STMM_CHECKPOINT_TARGET, ReconstructionError, main_wrapper, ref_manifest_records, release_entry, rev_parse, tree_id
from build.install_release_payload import GENFW_ZERO, OFFLINE, OFFLINE_FILES, REQUIRED
from build.validate_bootloader1 import FLASH_HEADERS, STOCK, check_payload, extract_bl1, git_bytes, load_catalog


ROOT = Path(__file__).resolve().parents[2]
FLASH_SIZE = 8 * 1024 * 1024
MAX_REPORT_SIZE = 1024 * 1024
FULL_IMAGE = "cix_flash_all.bin"
VERSION_MAGIC = b"$UEFI_FIRMWARE$\x00\x01"
RELEASE = re.compile(r"edk2-(\d{6}(?:\.\d+)?)/radxa-(\d+\.\d+\.\d+(?:-[a-zA-Z0-9.]+)?)/unofficial")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReconstructionError(message)


def evidence_path(output: Path, name: str) -> Path:
    found = list(output.rglob(name))
    require(len(found) == 1, f"expected exactly one {name}, found {len(found)}")
    path = found[0]
    require(path.is_file() and path == path.resolve(), f"not a regular, non-symlinked evidence file: {path}")
    return path


def read_text(path: Path) -> str:
    require(0 < path.stat().st_size <= MAX_REPORT_SIZE, f"{path.name}: invalid evidence size")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise ReconstructionError(f"{path.name}: invalid UTF-8 evidence") from exc


def unique_keys(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "duplicate keys in firmware evidence")
    return result


def read_report(path: Path) -> dict:
    try:
        report = json.loads(read_text(path), object_pairs_hook=unique_keys)
    except ValueError as exc:
        raise ReconstructionError(f"{path.name}: invalid JSON evidence") from exc
    require(isinstance(report, dict), f"{path.name}: expected a JSON object")
    return report


def one_record(records, description: str) -> dict:
    require(isinstance(records, list) and len(records) == 1 and isinstance(records[0], dict),
            f"expected exactly one {description} record")
    return records[0]


def selected_bl1(repo: Path, release: str, cix_signed: bool) -> bytes:
    if cix_signed:
        selected_ref = "source/vendor/cix/1.2/bootloader1"
        manifest = "refs-cix.json"
    else:
        selected_ref = f"source/vendor/radxa/{release}/edk2-stable202208"
        manifest = "refs-radxa.json"
    pins = [pin for pin in ref_manifest_records(repo, manifest) if pin["ref"] == selected_ref]
    pin = one_record(pins, f"pinned BL1 source for {selected_ref}")
    require(bool(re.fullmatch(r"[a-f0-9]{40}", pin.get("object_id", ""))),
            f"invalid pinned BL1 source commit for {selected_ref}")
    return git_bytes(repo, pin["object_id"], pin["file"] if cix_signed else STOCK)


def expected_version(release: str, fixes: bool, experimental: bool, cix_signed: bool) -> str:
    suffix = (["+cix"] if cix_signed else []) + (["+fixes"] if fixes else [])
    if experimental:
        suffix.append("+experimental")
    return release + ("".join(suffix) or "+custom")


def validate_build_options(path: Path, board: str, version: str, fixes: bool, experimental: bool,
                           diagnostic: str = "", selectors: dict | None = None,
                           debug: bool = False) -> str:
    fields = [line.partition(": ") for line in read_text(path).splitlines()]
    platform = f"src/edk2-platforms/Platform/Radxa/Orion/{board}/{board}"
    for name, expected in (("Active Platform", platform + ".dsc"), ("Flash Image Definition", platform + ".fdf")):
        require([value for key, _, value in fields if key == name] == [expected],
                f"BuildOptions mismatch: {name}, expected {expected}")
    definitions = [value for key, _, value in fields if key == "gCommandLineDefines"]
    require(len(definitions) == 1, "expected exactly one BuildOptions command-line defines field")
    try:
        parsed = ast.parse(definitions[0], mode="eval").body
        require(isinstance(parsed, ast.Dict), "BuildOptions command-line defines must be a dictionary")
        defines = unique_keys([(ast.literal_eval(key), ast.literal_eval(value))
                               for key, value in zip(parsed.keys, parsed.values, strict=True)])
    except (SyntaxError, TypeError, ValueError) as exc:
        raise ReconstructionError("BuildOptions has invalid command-line defines") from exc
    if debug:
        # BuildOptions normalises even a private, resized FDF to its board
        # path. Check the real FD in the signed image separately.
        revision = defines.get("COMMIT_HASH", "")
        require(re.fullmatch(r"[0-9a-f]{7,40}", revision), "missing DEBUG source identity")
        version += "-debug+" + revision
    required_defines = {
        "ARCH": "AARCH64",
        "ENABLE_FIRMWARE_FIXES": "TRUE" if fixes else "FALSE",
        "ENABLE_EXPERIMENTAL_UEFI_SETTINGS": "TRUE" if experimental else "FALSE",
        "UEFI_FW_VERSION": version,
    }
    if debug:
        # The adaptive build uses the board's native DEBUG logging. Make
        # emits these defines only for explicit overrides.
        require(not diagnostic and "DEBUG_VERBOSE" not in defines and "DEBUG_PRINT_ERROR_LEVEL" not in defines,
                "BuildOptions mismatch: unexpected DEBUG logging override")
    else:
        required_defines["DEBUG_VERBOSE"] = "TRUE" if diagnostic else "FALSE"
    for key, expected in required_defines.items():
        require(defines.get(key) == expected,
                f"BuildOptions mismatch: {key}={defines.get(key)!r}, expected {expected!r}")
    require("ORION_NATIVE_SNP" not in defines, "unexpected native RTL8126 driver in ordinary CI")
    require(defines.get("ORION_ACPI_ONLY") == (selectors or {}).get("ORION_ACPI_ONLY"),
            "BuildOptions mismatch: ORION_ACPI_ONLY")
    if selectors is not None:
        for key, value in selectors.items():
            require(defines.get(key) == value, f"BuildOptions mismatch: {key} expected {value}")
    if diagnostic:
        mask = {"error": 0x80000000, "bm": 0x400}[diagnostic]
        require(str(defines.get("DEBUG_PRINT_ERROR_LEVEL", "")).lower() in {f"0x{mask:08x}", hex(mask), str(mask)},
                "BuildOptions mismatch: wrong diagnostic mask")
    return version


def validate_image_version(image: bytes, version: str, bl1_digest: str) -> int:
    # extract_bl1 has already validated uniqueness and bounds of this table.
    header, = (offset for offset in FLASH_HEADERS if image[offset:offset + 4] == b"\xaa\x55\xaa\x55")
    count = struct.unpack_from("<I", image, header + 8)[0]
    entries = struct.iter_unpack("<4I", image[header + 16:header + 16 * (count + 1)])
    slots = [(offset, size) for kind, offset, size, _ in entries if kind == 7]
    require(len(slots) == 1, "expected exactly one BL33 FIP in the full flash image")
    offset, size = slots[0]
    try:
        bl33 = parse_fip(image[offset:offset + size]).get("nt-fw", b"")
        check_fd(len(bl33), {"bl1_sha256": bl1_digest})
    except ChainError as exc:
        raise ReconstructionError(f"invalid BL33 FIP: {exc}") from exc
    # FW_VER_HEADER contains the 16-byte signature, revision and 64-byte version.
    require(bl33.count(VERSION_MAGIC) == 1, "expected exactly one stored UEFI version header in BL33")
    start = bl33.index(VERSION_MAGIC) + len(VERSION_MAGIC)
    require(bl33[start:start + 64] == version.encode("ascii").ljust(64, b"\x00"),
            f"full flash image UEFI version does not match {version}")
    return len(bl33)


def validate_bl1_report(report: dict, payload: bytes, catalog: dict, source: bytes, suffix: tuple[str, ...]) -> str:
    record = check_payload(payload, FULL_IMAGE, catalog)
    digest, size = record["sha256"], record["size"]
    require(payload == source, "image BL1 differs from the selected pinned vendor payload")
    require(report.get("check") == "vendor-bl1-whole-file-integrity"
            and report.get("acceptance_basis") == "approved-vendor-hash-and-signature",
            "BL1 report must establish vendor hash and signature verification")
    require(report.get("expected_sha256") == [digest], "BL1 report selected a different vendor payload")
    image = one_record(report.get("images"), "BL1 image")
    require((image.get("sha256"), image.get("size")) == (digest, size)
            and Path(str(image.get("image", ""))).parts[-len(suffix):] == suffix,
            "BL1 report does not bind the selected firmware image")
    approved = one_record(report.get("approved_payloads"), "BL1 approval")
    require((approved.get("sha256"), approved.get("size"), approved.get("provenance"))
            == (digest, size, catalog[digest]["provenance"]), "BL1 report approval differs from the catalogue")
    signature = report.get("vendor_signatures")
    require(isinstance(signature, dict) and signature.get("status") == "verified",
            "BL1 vendor signature report is missing or unverified")
    signed = one_record(signature.get("payloads"), "signed BL1")
    log = signed.get("verifier_output")
    require(signed.get("sha256") == digest and isinstance(log, str)
            and "Verify signature OK" in log and "Compare hash data of image" in log,
            "BL1 vendor signature evidence is for a different or unverified payload")
    return digest


def validate_chain_report(report: dict, image_digest: str, bl1_digest: str,
                          cix_signed: bool, suffix: tuple[str, ...]) -> None:
    require(report.get("check") == "vendor-anchored-firmware-chain" and report.get("status") == "verified",
            "firmware chain report did not verify the image")
    reference = report.get("reference")
    selected = "output_bl1_sha256" if cix_signed else "bl1_sha256"
    require(isinstance(reference, dict) and reference.get(selected) == bl1_digest,
            "firmware chain report is for a different BL1 payload")
    images = report.get("images")
    require(isinstance(images, list) and all(isinstance(record, dict) for record in images),
            "invalid firmware chain image records")
    full = one_record([record for record in images if Path(str(record.get("path", ""))).name == FULL_IMAGE],
                      "full flash chain")
    require(full.get("image_sha256") == image_digest and Path(str(full["path"])).parts[-len(suffix):] == suffix,
            "firmware chain report does not verify this full flash image")


def validate_source(report: dict, repo: Path, release: str, board: str, leaf: str,
                    image_digest: str, options: Path) -> dict:
    expected = {"release": release, "board": board, "build_leaf": leaf,
                "image_sha256": image_digest, "build_options_sha256": hashlib.sha256(options.read_bytes()).hexdigest(),
                "harness_commit": rev_parse(repo, "HEAD")}
    for field, value in expected.items():
        require(report.get(field) == value, f"producer {field} differs from the selected firmware build")

    encoded = report.get("render_commit_object")
    require(isinstance(encoded, str), "missing producer Git commit object")
    try:
        obj = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ReconstructionError("invalid producer Git commit object") from exc
    oid = hashlib.sha1(f"commit {len(obj)}\0".encode() + obj, usedforsecurity=False).hexdigest()
    require(oid == report.get("render_commit"), "producer Git commit object hash differs")
    tree_line = re.fullmatch(rb"tree ([0-9a-f]{40})", obj.partition(b"\n")[0])
    require(tree_line is not None, "producer Git commit is missing its source tree")
    rendered_tree = tree_line[1].decode()
    _, entry = release_entry(repo, release)
    require(rendered_tree == entry.get("tree_id"), "producer rendered tree differs from selected release")
    ref = entry["source_ref"]
    pin = one_record([row for row in ref_manifest_records(repo, "refs-unofficial.json")
                      if row["ref"] == ref], "Unofficial source checkpoint")
    commit, tree = rev_parse(repo, ref), tree_id(repo, ref)
    require((commit, tree) == (pin["object_id"], pin["tree_id"]), "source differs from the build manifest")
    return {"harness_commit": expected["harness_commit"], "render_commit": oid, "render_tree": rendered_tree,
            "source_ref": ref, "source_commit": commit, "source_tree": tree}


def validate_install(root: Path, report: dict, source: dict, board: str, version: str,
                     release: str, fixes: bool, image_digest: str, options: Path, suffix: tuple[str, ...],
                     *, adaptive_debug: bool = False, ext4: bool = False, acpi_only: bool = False) -> dict:
    """Bind both BL1 records and the temporary medium to one fresh producer."""
    root = root.resolve()
    manifest = evidence_path(root, "payload-manifest.json")
    data = read_report(manifest)
    relative = Path("edk2/radxa") / ("orion-" + board.lower()) / version / "custom"
    full_only = adaptive_debug and board == "O6"
    if adaptive_debug:
        relative /= "debug"
        require(data.get("offline_only", False) is full_only and data["options"].get("DEBUG_ALLOW_LARGE_IMAGE") == "1",
                "missing offline DEBUG layout consent")
    if fixes:
        relative /= "fixes"
    if ext4:
        relative = relative.with_name(relative.name + "+ext4")
    if acpi_only:
        relative = relative.with_name(relative.name + "+acpi_only")
    for key in ("ENABLE_INLINE_ECC", "RTL8126_DRIVER", "TF_A"):
        require(data["options"].get(key, "") in ("", "auto"), f"unexpected installed {key}")
    require(data["options"].get("ENABLE_DEVICETREE", "") in ({"false"} if acpi_only else {"", "true"}),
            "installed Device Tree selection differs from the requested build")
    require(data["options"].get("ENABLE_EXT4", "") in ({"true"} if ext4 else {"", "false"}),
            "installed ext4 selection differs from the requested build")
    if full_only:
        relative = Path("offline-only") / relative.relative_to("edk2/radxa")
    require(manifest.parent == root / relative and data.get("payload") == relative.as_posix(),
            f"installed payload path differs from {relative}")
    for key, wanted in (("build_commit", source["harness_commit"]), ("render_commit", source["render_commit"]),
                        ("schema", 1), ("release", release), ("full_image_only", full_only)):
        require(data.get(key) == wanted, f"installed {key} differs from the selected build")
    for key, wanted in (("FIRMWARE_BOARD", board), ("ENABLE_FIRMWARE_FIXES", str(fixes).lower()),
                        ("FIRMWARE_TARGET", "DEBUG" if adaptive_debug else "RELEASE"), ("ARTEFACT_MODE", "custom"),
                        ("ENABLE_EXPERIMENTAL_UEFI_SETTINGS", "false")):
        require(data["options"].get(key) == wanted, f"installed {key} differs from the selected build")
    files = data["sha256"]
    require(files.get(OFFLINE if full_only else FULL_IMAGE) == image_digest, "installed SPI digest differs from the fresh raw image")
    require(files.get("BuildOptions") == hashlib.sha256(options.read_bytes()).hexdigest(),
            "installed BuildOptions differ from producer")
    expected = REQUIRED | {"bl33-layout.json"}
    if adaptive_debug:
        updater = "bb75273d604da80daa694b612108cba9e2c6931b9ad0f684ca96c9bc18c27e34"
        if full_only:
            inputs = data["updater_input_sha256"]
            require(inputs.get("FlashUpdate.efi") == updater and inputs.get("BurnImage.efi") in GENFW_ZERO["BurnImage.efi"],
                    "wrong offline updater input")
        else:
            require(files.get("FlashUpdate.efi") == GENFW_ZERO["FlashUpdate.efi"][updater],
                    "wrong full-image updater")
        require((manifest.parent / "bl33-layout.json").read_bytes() ==
                (options.parent / "bl33-layout.json").read_bytes(), "installed BL33 layout differs from producer")
    if not full_only:
        expected.add("cix_flash_ota.bin")
    if board == "O6":
        expected.add("tools/LoadOpRom.efi")
    if full_only:
        expected = OFFLINE_FILES
    require(set(files) == expected, "missing or unexpected update files")
    paths = list(root.rglob("*"))
    require(not any(p.is_symlink() for p in paths), "symlink on install medium")
    require({p for p in paths if p.is_file()} == {manifest} | {manifest.parent / n for n in files},
            "unexpected installation contents")
    for name, digest in files.items():
        path = manifest.parent / name
        require(path == path.resolve() and path.is_relative_to(manifest.parent) and
                hashlib.sha256(path.read_bytes()).hexdigest() == digest, f"installed bytes differ for {name}")

    # Normal raw builds require exactly one BL1 record. An install produces
    # exactly two, for the raw output and its invocation-private export.
    images = report.get("images")
    require(isinstance(images, list) and len(images) == 2 and all(isinstance(i, dict) for i in images),
            "expected raw and staged BL1 records")
    raw, staged = images
    raw_path = Path(str(raw.get("image", "")))
    require(raw_path.is_absolute() and len(raw_path.parts) > len(suffix), "invalid raw BL1 source path")
    dist = raw_path.parents[len(suffix) - 1] / "dist"
    path = Path(str(staged.get("image", "")))
    staged_leaf = Path("edk2/radxa") / relative.relative_to("offline-only") if full_only else relative
    require(path.is_relative_to(dist) and path != dist and re.fullmatch(r"[.]orion-[A-Za-z0-9]{8}", path.relative_to(dist).parts[0])
            and path.relative_to(dist).parts[1:] == (*staged_leaf.parts, OFFLINE if full_only else FULL_IMAGE)
            and staged == dict(raw, image=str(path)), "staged BL1 record differs from raw build")
    return dict(report, images=[raw])


def debug_layout(image: bytes, output: Path, board: str, repo: Path = ROOT) -> dict:
    """Authenticate the primary DEBUG image and check both outcomes of adaptive sizing."""
    from validate_firmware_chain import PACKAGE, check_flash, check_ota, flash_entries, load_catalog as trust_catalog
    from bl33_layout import validation_layout
    reference = one_record([row for row in trust_catalog() if row["bl1_sha256"] == AUDITED_BL1], "loader")
    layout = one_record([row for row in reference["flash_layouts"] if row["entries"]["7"]["size"] == 0x229000],
                        "primary flash layout")
    selected = dict(reference, flash_layout=layout, allow_large_bl33=True)
    try:
        allocation = check_flash(image, selected)["bl33_layout"]
        slots = flash_entries(image, validation_layout(selected, True))
        fd = parse_fip(slots[7])["nt-fw"]
    except ChainError as error:
        raise ReconstructionError(str(error)) from error
    # The CIX packer writes the configured version to the ToC serial
    # before emitting type 2. Compare every byte, including that field.
    pin = one_record([row for row in ref_manifest_records(repo, "refs-radxa.json")
                      if row["ref"] == "source/vendor/radxa/1.3.3/edk2-stable202208"], "DEBUG vendor inputs")
    config = git_bytes(repo, pin["object_id"], PACKAGE + "/spi_flash_config_all.json")
    trusted = bytearray(git_bytes(repo, pin["object_id"], PACKAGE + "/Firmwares/bootloader2.img"))
    require(hashlib.sha256(config).hexdigest() == layout["config_sha256"] and
            hashlib.sha256(trusted).hexdigest() == reference["trusted_fip_sha256"], "unverified vendor input")
    struct.pack_into("<I", trusted, 4, json.loads(config)["fip_version"])
    require(slots[2] == trusted, "changed packaged vendor trusted FIP")
    # The selected O6 build exercises enlargement. O6N is the smaller
    # same-consent control and must retain its original allocation and OTA.
    full_only = board == "O6"
    require(allocation["full_image_only"] is full_only and allocation["address"] == 0x406000
            and allocation["slot_size"] == (0x3FA000 if full_only else 0x229000)
            and len(slots[7]) > len(fd) > 0, "unexpected primary DEBUG layout")
    ota = output / "cix_flash_ota.bin"
    expected = dict(allocation, vendor_bl1_sha256=AUDITED_BL1, payload_sha256=hashlib.sha256(slots[7]).hexdigest())
    if full_only:
        expected["offline_only"] = True
        require(not ota.exists(), "stale OTA alongside enlarged SPI image")
    else:
        require(ota.is_file() and not ota.is_symlink(), "missing original-layout OTA")
        payload = ota.read_bytes()
        try:
            check_ota(payload, selected)
        except ChainError as error:
            raise ReconstructionError(str(error)) from error
        require(payload[32:32 + len(slots[7])] == slots[7], "OTA differs from full image")
    require(read_report(output / "bl33-layout.json") == expected, "layout differs from signed image")
    return dict(bl33_layout=expected, measured_fd=len(fd))


def validate(output: Path, release: str, board: str, fixes: bool, experimental: bool,
             cix_signed: bool = False, *, repo: Path = ROOT, source_sfh: bool = False,
             diagnostic: str = "", network: str | None = None, undi: str = "auto",
             emulator: str = "auto", installed: Path | None = None,
             adaptive_debug: bool = False, ext4: bool = False, acpi_only: bool = False) -> dict:
    version_target = release.removesuffix("-checkpoint") if release == NATIVE_STMM_CHECKPOINT_TARGET else release
    match = RELEASE.fullmatch(version_target)
    require(match is not None, f"expected a canonical Unofficial release target, got {release!r}")
    require(board in {"O6", "O6N"}, f"unsupported board: {board}")
    if adaptive_debug:
        require(installed is not None and release == "edk2-202611/radxa-1.3.3/unofficial" and fixes
                and not any((experimental, cix_signed, source_sfh, diagnostic, network)),
                "adaptive DEBUG requires a temporary primary vendor-backed installation")
    version = expected_version(match[2], fixes, experimental, cix_signed)
    if diagnostic:
        require((board, fixes, experimental, cix_signed, source_sfh) == ("O6", True, False, False, False),
                "the diagnostic requires the O6 vendor loader and ordinary fixes")
        require(diagnostic in {"bm", "error"}, "unsupported diagnostic profile")
        version += "+verbose+mask" + ("00000400" if diagnostic == "bm" else "80000000")
    output = output.resolve()
    offline = adaptive_debug and board == "O6"
    image = evidence_path(output, OFFLINE if offline else FULL_IMAGE)
    require(not any(output.rglob(FULL_IMAGE if offline else OFFLINE)), "mixed offline and deployment outputs")
    options = evidence_path(output, "BuildOptions")
    bl1_report = evidence_path(output, "bootloader1-validation.json")
    chain = evidence_path(output, "firmware-chain-validation.json")
    producer = evidence_path(output, "firmware-build-source.json")
    mode = "custom+fixes" if fixes else "custom"
    if cix_signed:
        mode += "+cix_1.2"
    require(not source_sfh or (board == "O6" and not cix_signed), "source SFH needs O6 vendor early boot")
    if source_sfh:
        mode += "+source_sfh"
    selectors = None
    if network is not None:
        require(network in ("auto", "on", "off", "no-boot") and undi in ("auto", "on", "off")
                and emulator in ("auto", "on", "off") and (network, undi) != ("off", "on"),
                "invalid network or emulator selection")
        for key, value in (("network", network), ("undi", undi), ("x86", emulator)):
            if value != "auto":
                mode += f"+{key}_{value}"
        selectors = {
            "ORION_FIRMWARE_NETWORK": network.upper().replace("-", "_"),
            "ORION_RTL8126_UNDI": {"auto": "AUTO", "on": "TRUE", "off": "FALSE"}[undi],
            "ORION_X86_OPROM_EMULATOR": "TRUE" if emulator == "on" or (emulator == "auto" and board == "O6") else "FALSE",
        }
    else:
        require(undi == emulator == "auto", "explicit driver selections require a network policy")
    if ext4:
        mode += "+ext4"
        selectors = {**(selectors or {}), "EXT4_DRIVER_SUPPORT": "TRUE", "EXT4_ENABLE": "TRUE"}
    if acpi_only:
        mode += "+acpi_only"
        selectors = {**(selectors or {}), "ORION_ACPI_ONLY": "TRUE"}
    expected_parent = output / release / mode / board
    leaf = image.parent.name
    target = "DEBUG" if adaptive_debug else "RELEASE"
    require(image.parent.parent == expected_parent and bool(re.fullmatch(target + r"_[A-Z0-9]+", leaf)),
            f"full flash image is outside the selected release, mode or board: {image}")
    require(all(item.parent == image.parent for item in (options, bl1_report, chain, producer)),
            "firmware build and validation evidence must be siblings of the full flash image")
    require(image.stat().st_size == FLASH_SIZE, "full flash image is not exactly 8 MiB")
    image_bytes = image.read_bytes()
    require(len(image_bytes) == FLASH_SIZE, "full flash image size changed while reading")
    if acpi_only:
        from ci.check_orion_description import inspect_image
        inspect_image(image_bytes, board, acpi_only=True)
    extra = debug_layout(image_bytes, image.parent, board, repo) if adaptive_debug else {}
    version = validate_build_options(options, board, version, fixes, experimental, diagnostic, selectors,
                                     adaptive_debug)
    signature_path = ("src", "Build", board, leaf, FULL_IMAGE)
    catalog = load_catalog()
    image_digest = hashlib.sha256(image_bytes).hexdigest()
    report = read_report(bl1_report)
    if installed is not None:
        require(not any((diagnostic, experimental, cix_signed, network, source_sfh)) and match[2] in ("1.2.4", "1.3.3"),
                "temporary installation checks require ordinary primary firmware")
        report = validate_install(installed, report, read_report(producer), board, match[2], release, fixes, image_digest,
                                  options, signature_path, adaptive_debug=adaptive_debug, ext4=ext4, acpi_only=acpi_only)
    bl1_digest = validate_bl1_report(report, extract_bl1(image_bytes, str(image)),
                                     catalog, selected_bl1(repo, match[2], cix_signed), signature_path)
    fd_bytes = validate_image_version(image_bytes, version, bl1_digest)
    if adaptive_debug:
        require(fd_bytes == extra.pop("measured_fd"), "loaded DEBUG FD size differs from verified FIP")
    validate_chain_report(read_report(chain), image_digest, bl1_digest, cix_signed, signature_path)
    source = validate_source(read_report(producer), repo, release, board, leaf, image_digest, options)
    return {"image": str(image.relative_to(output)), "sha256": image_digest, "size": len(image_bytes),
            **({"selection": selectors} if selectors is not None else {}),
            **extra, "bl33_fd_bytes": fd_bytes, "version": version, "bl1_sha256": bl1_digest, "firmware_chain_verified": True, **source}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--board", choices=("O6", "O6N"), required=True)
    parser.add_argument("--fixes", choices=("true", "false"), required=True)
    parser.add_argument("--experimental", choices=("true", "false"), required=True)
    parser.add_argument("--adaptive-debug", action="store_true")
    parser.add_argument("--installed", type=Path, help="verify one fresh primary installation")
    parser.add_argument("--acpi-only", action="store_true")
    parser.add_argument("--ext4", action="store_true")
    parser.add_argument("--network")
    parser.add_argument("--rtl8126-undi", default="auto")
    parser.add_argument("--x86-oprom-emulator", default="auto")
    parser.add_argument("--diagnostic", choices=("error", "bm"), default="")
    parser.add_argument("--cix-signed", action="store_true")
    args = parser.parse_args()
    receipt = validate(args.output, args.release, args.board, args.fixes == "true",
                       args.experimental == "true", args.cix_signed, diagnostic=args.diagnostic,
                       network=args.network, undi=args.rtl8126_undi, emulator=args.x86_oprom_emulator, installed=args.installed,
                       adaptive_debug=args.adaptive_debug, ext4=args.ext4, acpi_only=args.acpi_only)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main_wrapper(main)
