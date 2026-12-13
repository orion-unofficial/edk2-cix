#!/usr/bin/env python3
"""Build a pinned CIX StandaloneMM component for offline qualification.

This command cannot select or assemble a board firmware image. Its output is
for qualification; STMM=unofficial remains protected by the normal build gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import resolve_ref


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build(repo: Path, output: Path, image: str, jobs: int, release: str = '1.3.1',
          edk2: str = '202608', services: str = 'vendor') -> dict:
    if release not in {'1.2.4', '1.3.1'}:
        raise ValueError('unsupported Radxa release')
    if edk2 not in {'202608', '202611'} or services not in {'vendor', 'source'}:
        raise ValueError('unsupported StandaloneMM component or service selection')
    if services == 'source' and edk2 != '202611':
        raise ValueError('source services require the shared EDK2 202611 component')
    records = json.loads((repo / 'config/refs-cix.json').read_text())['refs']
    component_ref = f'source/unofficial/stmm/edk2-stable{edk2}'
    records = [r for r in records if r.get('component') == 'standalone-mm' and r.get('ref') == component_ref]
    if len(records) != 1 or records[0].get('type') not in {'qualification-component', 'unofficial-component'}:
        raise ValueError('missing or ambiguous StandaloneMM qualification component')
    record = records[0]

    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()

    def source_file(path):
        return subprocess.check_output(['git', '-C', str(repo), 'show', f"{record['object_id']}:{path}"])

    if (git('rev-parse', resolve_ref(repo, record['ref'])) != record['object_id'] or
            git('rev-parse', record['object_id'] + '^{tree}') != record['tree_id']):
        raise ValueError('StandaloneMM source ref differs from its build pin')
    image_id = subprocess.check_output(['docker', 'image', 'inspect', '--format', '{{.Id}}', image], text=True).strip()
    native_workspace = edk2 == '202611'
    if services == 'source':
        source_file('CixStandaloneMmPkg/SourceServices/Sky1StandaloneMm.dec')
    vendor_relative = 'Vendor/1.2.4' if release == '1.2.4' else 'Vendor'
    vendor = f'CixStandaloneMmPkg/{vendor_relative}'
    manifest = json.loads(source_file(f'{vendor}/manifest.json'))
    if manifest.get('schema_version') != 1 or manifest.get('radxa_release') != release:
        raise ValueError('unsupported vendor component manifest')
    vendor_binaries = {}
    for name, expected in manifest['files'].items():
        if Path(name).name != name:
            raise ValueError(f'vendor StandaloneMM component hash mismatch: {name}')
        data = source_file(f'{vendor}/{name}')
        if sha256(data) != expected:
            raise ValueError(f'vendor StandaloneMM component hash mismatch: {name}')
        if name.endswith('.efi'):
            vendor_binaries[name] = data
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    source = output / 'source'
    epoch = '0' if edk2 == '202611' else git('show', '-s', '--format=%ct', record['object_id'])
    workspace = '/stmm/src' if native_workspace else '/work/source'
    command = '''set -eo pipefail
export GCC_AARCH64_PREFIX=aarch64-linux-gnu-
if [ "$WORKSPACE" != /work/source ]; then
    mkdir -p "$WORKSPACE/Conf"
    tar -xf - -C "$WORKSPACE"
    cp "$WORKSPACE/CixStandaloneMmPkg/BuildRule202611.template" "$WORKSPACE/Conf/build_rule.txt"
else
    export TMPDIR=/work/tmp
fi
cd "$WORKSPACE"
source edksetup.sh
make -C BaseTools -j"$JOBS"
build -p CixStandaloneMmPkg/CixStandaloneMm.dsc -a AARCH64 -t GCC -b RELEASE -n "$JOBS" \
    -D CIX_STMM_VENDOR_PATH="$CIX_STMM_VENDOR_PATH" -D CIX_STMM_SERVICES="$CIX_STMM_SERVICES"
cp Build/StandaloneMm/RELEASE_GCC/FV/BL32_AP_MM.fd /work/
if [ "$CIX_STMM_SERVICES" = SOURCE ]; then
    mkdir /work/source-services
    for module in FwVersionStandaloneMm SerialOutStandaloneMm NorFlashStandaloneMm; do
        root=Build/StandaloneMm/RELEASE_GCC/AARCH64/CixStandaloneMmPkg/SourceServices/Drivers
        cp "$root/$module/$module/OUTPUT/$module.efi" /work/source-services/
    done
fi
aarch64-linux-gnu-gcc --version > /work/compiler.txt
'''
    docker = ['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'bash',
              '-e', f'SOURCE_DATE_EPOCH={epoch}', '-e', f'JOBS={jobs}', '-e', f'WORKSPACE={workspace}',
              '-e', f'CIX_STMM_VENDOR_PATH={vendor_relative}', '-e', f'CIX_STMM_SERVICES={services.upper()}',
              '-v', f'{output}:/work', image_id, '-c', command]
    archive = ['git', '-C', str(repo), 'archive', record['object_id']]
    with (output / 'build.log').open('w') as log:
        if native_workspace:
            export = [*docker[:3], '-i', *docker[3:]]
        else:
            source.mkdir()
            (output / 'tmp').mkdir()
            export = ['tar', '-xf', '-', '-C', str(source)]
        with subprocess.Popen(archive, stdout=subprocess.PIPE) as stream:
            try:
                subprocess.run(export, stdin=stream.stdout, stdout=log, stderr=log, check=True)
            finally:
                stream.stdout.close()
            if stream.wait():
                raise RuntimeError('failed to export StandaloneMM source')
        if not native_workspace:
            subprocess.run(docker, stdout=log, stderr=log, check=True)
    fd = output / 'BL32_AP_MM.fd'
    payload = fd.read_bytes()
    if len(payload) != 2 * 1024 * 1024:
        raise ValueError('unexpected StandaloneMM FD size')
    compiled = {}
    for name, vendor_payload in vendor_binaries.items():
        if services == 'vendor':
            if payload.count(vendor_payload) != 1:
                raise ValueError(f'expected exactly one unchanged vendor executable: {name}')
        else:
            binary = (output / 'source-services' / name).read_bytes()
            if payload.count(binary) != 1 or vendor_payload in payload:
                raise ValueError(f'source FD does not contain exactly one compiled service instead of {name}')
            compiled[name] = sha256(binary)
    report = {'status': 'built-not-qualified', 'source': record, 'buildbox_image': image_id,
              'source_date_epoch': int(epoch), 'compiler': (output / 'compiler.txt').read_text(),
              'fd_sha256': sha256(payload), 'fd_size': len(payload), 'services': services,
              'required_optee_stmm_ffa_version': 12, 'radxa_release': release}
    if services == 'vendor':
        report['vendor'] = manifest
    else:
        report['source_services_sha256'] = compiled
    (output / 'build.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='new durable build directory')
    parser.add_argument('--image', default='edk2-cix-stmm-qualification', help='image built with scripts/ci/stmm.Dockerfile')
    parser.add_argument('--jobs', type=int, default=8)
    parser.add_argument('--radxa-release', choices=('1.2.4', '1.3.1'), default='1.3.1')
    parser.add_argument('--edk2', choices=('202608', '202611'), default='202608')
    parser.add_argument('--services', choices=('vendor', 'source'), default='vendor')
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs must be positive')
    repo = Path(__file__).resolve().parents[2]
    report = build(repo, args.output.resolve(), args.image, args.jobs, args.radxa_release, args.edk2, args.services)
    print(f"Built offline qualification FD {report['fd_sha256']} ({report['services']} services)")


if __name__ == '__main__':
    main()
