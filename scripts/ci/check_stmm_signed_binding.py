#!/usr/bin/env python3
"""Bind a maintained O6 signed flash image to its selected StandaloneMM inputs."""
import argparse
import hashlib
import json
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from firmware_chain import parse_fip
from reconstruction_common import git, main_wrapper, ref_manifest_records, release_entry, rev_parse, tree_id
from stage_vendor_stmm import verify_embedded
from stmm_integration import profile_components
from validate_firmware_chain import (
    PACKAGE, check_flash, flash_entries, load_catalog, preflight, reference, require, validation_layout,
)


ROOT = Path(__file__).resolve().parents[2]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check(release: str, worktree: Path, mode: str, services: str = 'vendor') -> tuple[dict, Path, Path]:
    require(services == 'vendor' or (mode == 'unofficial' and services == 'source'),
            'source services require the shared StandaloneMM selection')
    _, entry = release_entry(ROOT, release, require=True)
    require(tree_id(worktree, 'HEAD') == entry['tree_id'], 'worktree differs from the selected source tree')
    rows = profile_components(ROOT, '202611', ref_manifest_records(ROOT, 'refs-cix.json'))
    pins = {r['ref']: r for r in rows}
    components = {}
    for step in entry['render']['steps']:
        source = step.get('component')
        if not source:
            continue
        pin = pins.get(source['ref'])
        require(pin and pin['render_path'] == source['path'], 'unexpected secure-world input')
        require(git(worktree, 'rev-parse', f"HEAD:{source['path']}").stdout.strip() == pin['tree_id'],
                f"rendered component differs from pin: {source['path']}")
        require(rev_parse(ROOT, source['ref']) == pin['object_id'], 'component ref differs from its pinned object')
        components[pin['component']] = {'commit': pin['object_id'], 'tree': pin['tree_id']}
    require(set(components) == {'tf-a', 'op-tee', 'standalone-mm'}, 'required secure-world components are missing')

    build = worktree / 'src/Build/O6'
    images = [p for p in build.glob('RELEASE_*/cix_flash_all.bin') if p.is_file()]
    require(len(images) == 1, 'expected one full O6 RELEASE build')
    flash = images[0]
    stage = flash.parent.with_name(flash.parent.name + '.build') / 'Firmwares'
    fd_path = stage / 'BL32_AP_EFI_STMM.fd'
    fd = fd_path.read_bytes()
    require(len(fd) == 2 * 1024 * 1024 and fd[40:44] == b'_FVH', 'invalid dedicated FD')
    data = flash.read_bytes()
    package = worktree / PACKAGE
    selected = reference(package, load_catalog())
    preflight(package, selected, 'unofficial', 'custom')
    chain = check_flash(data, selected)
    fip = parse_fip(flash_entries(data, validation_layout(selected, False))[2])
    report = json.loads((stage / 'vendor-stmm.json').read_text())
    require(report.get('status') == 'verified' and report.get('selection', 'vendor') == mode,
            'missing verified StandaloneMM build receipt for the selected mode')
    require(report.get('source_built_tee_sha256') == sha(fip['tos-fw']), 'BL32 differs from the build receipt')
    stmm = report['standalone_mm' if mode == 'unofficial' else 'vendor_stmm']
    require(stmm.get('fd_sha256') == sha(fd), 'FD differs from the build receipt')
    require(mode == 'vendor' or stmm.get('ffa_version') == 12, 'shared FD must use FF-A 1.2')
    require(stmm.get('services', 'vendor') == services, 'signed image has the wrong StandaloneMM services')
    service_hashes = stmm.get('source_services_sha256', {})
    if services == 'source':
        require(set(service_hashes) == {'SerialOutStandaloneMm.efi', 'NorFlashStandaloneMm.efi',
                                        'FwVersionStandaloneMm.efi'}, 'missing source service identities')
    else:
        require(not service_hashes, 'vendor selection unexpectedly reports source services')
    offset = verify_embedded(fip['tos-fw'], fd)
    require(offset == report['embedded_offset'], 'BL32 embedding differs from the build receipt')
    return {
        'release': release, 'board': 'O6', 'build': rev_parse(ROOT, 'HEAD'),
        'checkpoint': rev_parse(ROOT, entry['source_ref']),
        'render_commit': rev_parse(worktree, 'HEAD'), 'render_tree': entry['tree_id'],
        'components': components, 'stmm_selection': mode, 'vendor_service_release': stmm['radxa_release'],
        'stmm_services': services, 'source_services_sha256': service_hashes,
        'fd_sha256': sha(fd), 'bl31_sha256': sha(fip['soc-fw']), 'bl32_sha256': sha(fip['tos-fw']),
        'fd_offset_in_bl32': offset, 'full_flash_sha256': sha(data), 'image_chain': chain,
        'physical_qualification': 'unverified',
    }, flash, fd_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True)
    parser.add_argument('--worktree', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--stmm', choices=('vendor', 'unofficial'), required=True)
    parser.add_argument('--services', choices=('vendor', 'source'), default='vendor')
    args = parser.parse_args()
    report, flash, fd = check(args.release, args.worktree.resolve(), args.stmm, args.services)
    args.output.mkdir()
    (args.output / 'binding.json').write_text(json.dumps(report, indent=2) + '\n')
    (args.output / 'cix_flash_all.bin').write_bytes(flash.read_bytes())
    (args.output / 'dedicated.fd').write_bytes(fd.read_bytes())
    print(report['full_flash_sha256'])


if __name__ == '__main__':
    main_wrapper(main)
