#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Build just TF-A for the original Radxa chain and verify the sealed full image."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

import validate_firmware_chain as chain
from firmware_chain import Certificate, ChainError, parse_fip, require, validate_fip

sha256 = chain.sha256
DEVELOPMENT_KEY = "0f09cb62ae4f6e407cf2d389e5e37065968ef7f7ce144f794398123dbdb37f3e"
SOC_DIGEST = "1.3.6.1.4.1.4128.2100.603"
COMPONENT = "source/unofficial/cix/1.2/tf-a/edk2-stable202611"


def bind(stock, selected, binary, leaf):
    """Preserve vendor delegation, policy, BL32 and every non-SoC member."""
    require(sha256(stock) == selected["trusted_fip_sha256"], "unexpected trusted FIP")
    members = parse_fip(stock)
    before, after = Certificate(members["soc-fw-cert"]), Certificate(leaf)
    require(before.public_key == after.public_key == Certificate(members["soc-fw-key-cert"]).extension("501"),
            "changed SoC delegation")
    require(before.extensions.keys() == after.extensions.keys(), "changed extension set")
    for oid, value in before.extensions.items():
        if oid != SOC_DIGEST:
            require(after.extensions[oid] == value, "changed certificate policy")
    members.update({"soc-fw": binary, "soc-fw-cert": leaf})
    result = bytearray(stock[:16 + 40 * (len(members) + 1)])
    for i, item in enumerate(members.values()):
        result.extend(bytes(-len(result) % 4))
        struct.pack_into("<QQ", result, 32 + 40*i, len(result), len(item))
        result.extend(item)
    struct.pack_into("<Q", result, 32 + 40*len(members), len(result))
    fip = bytes(result)
    require(parse_fip(fip) == members, "unexpected FIP member")
    require(len(fip) <= selected["flash_layout"]["entries"]["2"]["size"], "trusted FIP exceeds slot")
    report = validate_fip(fip, "trusted", selected["trusted_root_spki_sha256"], selected["trusted_counter"])
    require(report["counter"] == selected["trusted_counter"], "changed trusted counter")
    return fip


def verify(package, image, report, fixes):
    """Verify after the SPI packer assigns its serial. No OTA contains this change."""
    selected = chain.reference(package, chain.load_catalog())
    entries = chain.flash_entries(image, selected["flash_layout"])
    require(sha256(entries[1]) == selected["bl1_sha256"], "wrong early boot")
    stock = chain.read(package / "Firmwares/bootloader2.img")
    fip = entries[2]
    parts = parse_fip(fip)
    signed = bind(stock, selected, parts["soc-fw"], parts["soc-fw-cert"])
    version = json.loads((package / "spi_flash_config_all.json").read_bytes())["fip_version"]
    require(fip == signed[:4] + struct.pack("<I", version) + signed[8:], "TF-A image mismatch")
    require(report["tf_a"] == "unofficial" and report["component"] == COMPONENT and
            report["log_fixes"] is fixes and report["trace"] is False and
            report["vendor_fip"] == sha256(stock) and report["signed_fip"] == sha256(signed) and
            report["bl31"] == sha256(parts["soc-fw"]) != sha256(parse_fip(stock)["soc-fw"]) and
            report["bl32"] == sha256(parts["tos-fw"]) and report["key"] == DEVELOPMENT_KEY and
            report["linked_start"] == 0x80200000 < report["linked_end"] <= 0x80400000,
            "unexpected TF-A selection or receipt")
    return report


def source_hash(root):
    """Include local changes. Never compile in the rendered component."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[0] in (".git", "build"):
            continue
        if path.is_symlink():
            value = "link:" + os.readlink(path)
        elif path.is_file():
            value = sha256(path.read_bytes())
        else:
            continue
        digest.update(os.fsencode(rel) + b"\0" + os.fsencode(value) + b"\0")
    return digest.hexdigest()


def tool_id(tool):
    file = Path(shutil.which(tool) or tool).resolve(strict=True)
    return [file.name, sha256(file.read_bytes()),
            subprocess.check_output([tool, "--version"], text=True).splitlines()[0]]


def build(args):
    package = args.package.resolve()
    selected = chain.reference(package, chain.load_catalog())
    stock = chain.read(package / "Firmwares/bootloader2.img")
    key = args.key.resolve()
    require(sha256(key.read_bytes()) == DEVELOPMENT_KEY, "unreviewed CIX development key")
    require(selected["trusted_counter"] == 31, "unsupported counter")
    # Don't inherit TF-A make switches (including private tracing), compiler
    # overrides or stale generated objects from a previous bundled build.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    env.update(LC_ALL="C", TZ="UTC")
    prefix = args.cross
    tools = [prefix + t for t in ("gcc", "ld", "as", "objcopy", "nm")] + ["gcc", "make", "openssl"]
    identity = dict(tf_a="unofficial", component=COMPONENT, source=source_hash(args.source),
                    recipe=sha256(Path(__file__).read_bytes()), vendor_fip=sha256(stock),
                    key=DEVELOPMENT_KEY, trace=False, log_fixes=args.fixes,
                    tools=[tool_id(t) for t in tools])
    # Reuse only the linked binary and leaf for this exact input set. Rebuild
    # the FIP and verify it against the vendor chain even on cache hits.
    cache = args.cache / "tf-a-only" / sha256(json.dumps(identity, sort_keys=True).encode())
    cache.parent.mkdir(parents=True, exist_ok=True)
    if not cache.exists():
        with tempfile.TemporaryDirectory(dir=cache.parent) as work:
            tmp = Path(work).resolve()
            src = tmp / "component"
            shutil.copytree(args.source, src, symlinks=True,
                            ignore=lambda path, names: {".git", "build"} if Path(path) == args.source else set())
            require(source_hash(src) == identity["source"], "component changed during staging")
            out = tmp / "linked"
            label = "Orion-" + identity["source"][:12]
            subprocess.run(["make", "-j" + str(args.jobs), "PLAT=sky1", "SPD=opteed", "DEBUG=0",
                            "CROSS_COMPILE=" + prefix, "CIX_BOARD=evb", "SMP=1", "TRUSTED_BOARD_BOOT=1",
                            "ENABLE_FEAT_HCX=1", "ARM_ROTPK_LOCATION=devel_rsa", "SKY1_SUSPEND_TRACE=0",
                            "ROT_KEY=plat/arm/board/common/rotpk/arm_rotprivk_rsa.pem",
                            "ENABLE_TF_A_FIXES=" + str(int(args.fixes)), "BUILD_STRING=" + label,
                            'BUILD_MESSAGE_TIMESTAMP="reproducible"', "BUILD_BASE=" + str(out), "bl31"],
                           env=env, cwd=src, check=True)
            release = out / "sky1/release"
            symbols = subprocess.check_output([prefix + "nm", "-an", release / "bl31/bl31.elf"],
                                              env=env, text=True)
            bounds = {line.split()[2]: int(line.split()[0], 16) for line in symbols.splitlines()
                      if line.endswith((" __BL31_START__", " __BL31_END__"))}
            start, end = bounds["__BL31_START__"], bounds["__BL31_END__"]
            require(start == 0x80200000 < end <= 0x80400000 and "sky1_trace_" not in symbols,
                    "unexpected BL31 bounds or suspend trace")
            cert = src / "tools/cert_create"
            subprocess.run(["make", "-C", cert, "PLAT=sky1"], env=env, check=True)
            entry = tmp / "entry"
            entry.mkdir()
            binary, leaf = entry / "bl31.bin", entry / "soc-fw.crt"
            shutil.copyfile(release / "bl31.bin", binary)
            # cert_create requires all slots to be supplied. Only emit the
            # SoC content certificate. No other key, cert or payload is replaced.
            keys = [arg for slot in ("rot", "trusted-world", "non-trusted-world", "scp-fw",
                                     "soc-fw", "tos-fw", "nt-fw") for arg in ("--"+slot+"-key", key)]
            subprocess.run([cert / "cert_create", "--key-alg", "rsa", "--key-size", "3072",
                            "--hash-alg", "sha256", "--tfw-nvctr", "31", *keys,
                            "--soc-fw-cert", leaf, "--soc-fw", binary], env=env, check=True)
            signed = bind(stock, selected, binary.read_bytes(), leaf.read_bytes())
            metadata = dict(identity, bl31=sha256(binary.read_bytes()), signed_fip=sha256(signed),
                            bl32=sha256(parse_fip(stock)["tos-fw"]), linked_start=start, linked_end=end)
            (entry / "tf-a.json").write_text(json.dumps(metadata, sort_keys=True, indent=2)+"\n")
            try:
                entry.rename(cache)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                # A parallel build installed the same input set. Verify its result below.
    receipt = (cache / "tf-a.json").read_bytes()
    report = json.loads(receipt)
    signed = bind(stock, selected, chain.read(cache / "bl31.bin"), chain.read(cache / "soc-fw.crt"))
    require(all(report[k] == v for k, v in identity.items()) and report["signed_fip"] == sha256(signed)
            and report["bl31"] == sha256(parse_fip(signed)["soc-fw"]), "stale TF-A cache")
    export_outputs(args.output, signed, receipt)


def export_outputs(output, signed, receipt):
    # The host verifies these two buildbox outputs under a different UID.
    # Set the final mode on the completed inode, never on a key or cache path.
    for dest, data in ((output, signed), (output.parent / "tf-a.json", receipt)):
        stream = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
            temporary.replace(dest)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "key", "package", "cache", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--cross", default="")
    parser.add_argument("--fixes", action="store_true")
    args = parser.parse_args()
    require(args.jobs > 0, "invalid job count")
    build(args)


def check_output(root, raw, fixes):
    require(not os.path.lexists(raw / "cix_flash_ota.bin"), "independent TF-A requires full image only")
    report = json.loads((raw / "tf-a.json").read_bytes())
    require(report["recipe"] == sha256(Path(__file__).read_bytes()), "unexpected TF-A helper")
    return verify(root / chain.PACKAGE, chain.read(raw / "cix_flash_all.bin"), report, fixes)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["verify"]:
            _, _, package, image, receipt, log = sys.argv
            require(log in ("on", "off"), "unknown log mode")
            verify(Path(package), chain.read(Path(image)), json.loads(Path(receipt).read_bytes()), log == "on")
        else:
            main()
    except (ChainError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"[tf-a] {exc}")
