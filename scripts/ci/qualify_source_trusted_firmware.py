#!/usr/bin/env python3
"""Compile both curated trusted-firmware variants and verify their CIX-rooted FIPs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from firmware_chain import Certificate, parse_fip, validate_fip
from build.verify_tf_a import component_path
from independent_tf_a import COMPONENT, bind, sha256, source_hash
from reconstruction_common import rev_parse, tree_id
from stmm_integration import independent_tf_a
from validate_firmware_chain import CIX_SIGNING_KEYS, PACKAGE, load_catalog, preflight, reference


# This command executes in the rendered buildbox and exercises the same helper
# used by source-built CIX firmware builds.
QUALIFICATION_ROOT = Path('build-cache/trusted-component-qualification')
DELEGATED_KEYS = (
    ("trusted-key-cert", "302", "trusted_world_privatekey.pem"),
    ("soc-fw-key-cert", "501", "bl31_privatekey.pem"),
    ("tos-fw-key-cert", "901", "bl32_privatekey.pem"),
)
DEVELOPMENT_BUILD = r'''
build_root="$PWD/build-cache/trusted-component-qualification/$1"
package="$PWD/src/edk2-non-osi/Platform/CIX/Sky1/PackageTool"
mkdir -p "$build_root"
for directory in Keys certs Firmwares; do
    cp -a "$package/$directory" "$build_root/"
done
host_arch="$(uname -m)"
cross_compile=
if [[ "$host_arch" != aarch64 ]]; then
    cross_compile=aarch64-linux-gnu-
fi
make --no-print-directory -C src/tools/arm-trusted-firmware-fiptool HOST_ARCH="$host_arch" all
fix_args=()
if [[ "$1" == true ]]; then
    fix_args+=(--enable-tf-a-fixes)
fi
if [[ "$3" == unofficial ]]; then
    fix_args+=(--stmm unofficial --stmm-source "$PWD/src/cix-v1.2/stmm-unofficial")
fi
bash src/scripts/build_cix_release_bootloader2.sh \
    --tfa-dir "$PWD/src/cix-v1.2/$4" \
    --tee-dir "$PWD/src/cix-v1.2/$2" \
    --build-root "$build_root" \
    --signing-keys-dir "$PWD/custom/signing-keys/cix-1.2" \
    --fiptool "$PWD/src/tools/arm-trusted-firmware-fiptool/build/$host_arch/fiptool" \
    --output "$build_root/bootloader2.img" \
    --cross-compile "$cross_compile" --jobs "$(nproc)" \
    --cache-root "$PWD/build-cache/cix-release" "${fix_args[@]}"
if [[ -n "$5" ]]; then
    mkdir -p "$build_root/independent"
    flags=()
    if [[ "$1" == true ]]; then flags+=(--fixes); fi
    python3 src/scripts/independent_tf_a.py --source "$PWD/src/$5" \
        --key "$PWD/custom/signing-keys/cix-1.2/cix_privatekey.pem" \
        --package "$package" --cache "$PWD/build-cache/cix-release" \
        --output "$build_root/independent/bootloader2.img" \
        --cross "$cross_compile" --jobs "$(nproc)" "${flags[@]}"
fi
'''


def check_independent(directory, worktree, package, selected, fixes):
    image = (directory / "bootloader2.img").read_bytes()
    receipt = json.loads((directory / "tf-a.json").read_bytes())
    stock = (package / "Firmwares/bootloader2.img").read_bytes()
    entries = parse_fip(image)
    root = Path(__file__).resolve().parents[2]
    pin = independent_tf_a(root)
    source = worktree / "src" / component_path(worktree)
    rendered = "HEAD:" + source.relative_to(worktree).as_posix()
    if (receipt["component"] != COMPONENT or receipt["tf_a"] != "unofficial"
            or rev_parse(root, pin["ref"]) != pin["object_id"]
            or tree_id(root, pin["ref"]) != pin["tree_id"]
            or subprocess.check_output(["git", "rev-parse", rendered], cwd=worktree,
                                       text=True).strip() != pin["tree_id"]
            or image != bind(stock, selected, entries["soc-fw"], entries["soc-fw-cert"])
            or entries["soc-fw"] == parse_fip(stock)["soc-fw"]
            or receipt["trace"] is not False or receipt["log_fixes"] is not fixes
            or receipt["source"] != source_hash(source)
            or receipt["bl31"] != sha256(entries["soc-fw"])
            or receipt["bl32"] != sha256(entries["tos-fw"])
            or receipt["signed_fip"] != sha256(image)):
        raise RuntimeError("unexpected independent TF-A composition")
    # The byte-stable producer uses its original receipt identifier.
    return dict(receipt, source_ref=pin["ref"], source_commit=pin["object_id"], source_tree=pin["tree_id"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worktree', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--distro', choices=('bookworm', 'trixie'),
                        default=os.environ.get('FIRMWARE_DISTRO', 'trixie'))
    parser.add_argument('--cix-release', choices=('1.2', 'unofficial'), default='1.2')
    parser.add_argument('--stmm', choices=('vendor', 'unofficial'), default='vendor')
    args = parser.parse_args()
    if args.stmm == 'unofficial' and args.cix_release != 'unofficial':
        parser.error('hybrid StandaloneMM requires --cix-release unofficial')
    worktree = args.worktree.resolve()
    tfa = 'tf-a'
    if args.cix_release == 'unofficial':
        recipe = (worktree / 'src/Makefile').read_text()
        if 'CIX_SECURE_WORLD := 202611' in recipe.splitlines():
            tfa = 'tf-a-unofficial'
    package = worktree / PACKAGE
    selected = reference(package, load_catalog())
    preflight(package, selected, args.cix_release, 'custom')
    independent = ""
    if args.cix_release == "1.2" and args.stmm == "vendor":
        independent = component_path(worktree)
    records = []
    for fixes in ('false', 'true'):
        # Verify the helper's real signed output before a full-image build.
        subprocess.run([str(worktree / 'scripts/run_in_buildbox.sh'),
                        'bash', '-euc', DEVELOPMENT_BUILD, 'trusted-component-check', fixes,
                        'tee-unofficial' if args.cix_release == 'unofficial' else 'tee', args.stmm, tfa, independent],
                       cwd=worktree, env=dict(os.environ,
                                              CIX_RELEASE='',
                                              EDK2_CIX_BUILDBOX_IMAGE=os.environ.get('EDK2_CIX_BUILDBOX_IMAGE') or f'mcr.microsoft.com/devcontainers/base:{args.distro}',
                                              EDK2_CIX_BUILDBOX_PLATFORM=os.environ.get('BUILDBOX_PLATFORM', 'linux/amd64')), check=True)
        image = worktree / QUALIFICATION_ROOT / fixes / 'bootloader2.img'
        result = validate_fip(image.read_bytes(), 'trusted',
                              selected['trusted_root_spki_sha256'], selected['trusted_counter'])
        entries = parse_fip(image.read_bytes())
        stmm = json.loads((image.parent / 'Firmwares/vendor-stmm.json').read_text())
        if stmm.get('status') != 'verified' or stmm.get('source_built_tee_sha256') != hashlib.sha256(entries['tos-fw']).hexdigest():
            raise RuntimeError('StandaloneMM verification report does not bind to the signed OP-TEE payload')
        delegations = {}
        for certificate, extension, key_name in DELEGATED_KEYS:
            published_spki = subprocess.check_output(
                ['openssl', 'pkey', '-in', str(worktree / CIX_SIGNING_KEYS / key_name),
                 '-pubout', '-outform', 'DER', '-passin', 'pass:'], stderr=subprocess.DEVNULL)
            embedded_spki = Certificate(entries[certificate]).extension(extension)
            if embedded_spki != published_spki:
                raise RuntimeError(f'{certificate} is not delegated to the pinned {key_name}')
            delegations[certificate] = hashlib.sha256(embedded_spki).hexdigest()
        records.append({'tf_a_fixes': fixes, 'compilation': 'passed',
                        'certificate_chain': 'verified', 'image_size': image.stat().st_size,
                        'delegations': delegations, 'fip': result, 'standalone_mm': stmm})
        if independent:
            records[-1]["independent_tf_a"] = check_independent(
                image.parent / "independent", worktree, package, selected, fixes == "true")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = {'status': 'verified', 'cix_release': args.cix_release,
              'stmm': args.stmm, 'variants': records}
    args.report.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
