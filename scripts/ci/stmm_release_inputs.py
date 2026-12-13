"""Verify the release-native O6 inputs used for the primary 202608 cases."""
import hashlib
import json
from pathlib import Path
import re
import subprocess


COMPATIBILITY_REF = 'source/unofficial/stmm/integration-v1'
FIP = 'src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/Firmwares/bootloader2.img'
MM_DRIVER = 'src/edk2-non-osi/Platform/CIX/Sky1/Drivers/MmCommunicationDxe/ArmMmCommunication.efi'
PAYLOAD_MANIFEST = 'src/cix-v1.2/release-payloads/standalone-mm/manifest.json'


def vendor_inputs(repo: Path, source: str, platform_tree: str, radxa: str, edk2: str) -> dict | None:
    if radxa == '1.3.2' and edk2 != '202608':
        raise ValueError('release-native 1.3.2 qualification requires EDK2 202608')
    if edk2 != '202608' or radxa not in ('1.2.4', '1.3.2'):
        return None

    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args])

    pins = json.loads((repo / 'config/refs-cix.json').read_bytes())['refs']
    pin, = (r for r in pins if r['ref'] == COMPATIBILITY_REF)
    profile_commit = pin['object_id']
    if (not re.fullmatch('[0-9a-f]{40}', profile_commit)
            or git('rev-parse', profile_commit + '^{commit}').decode().strip() != profile_commit
            or git('rev-parse', profile_commit + '^{tree}').decode().strip() != pin['tree_id']):
        raise ValueError('STMM compatibility profile tree differs from manifest')
    profile = json.loads(git('show', profile_commit + ':profile.json'))
    row = profile['firmware_releases'][radxa]
    for key, path in [('trusted_fip_sha256', FIP), ('mm_communication_sha256', MM_DRIVER)]:
        if hashlib.sha256(git('show', source + ':' + path)).hexdigest() != row[key]:
            raise ValueError('selected firmware differs from STMM compatibility profile: ' + path)
    images = json.loads(git('show', source + ':' + PAYLOAD_MANIFEST))['images']
    matched = [img for img in images if img['vendor_fip_sha256'] == row['trusted_fip_sha256']]
    service = row['vendor_service_release']
    directory = {'1.2.4': 'Vendor/1.2.4', '1.3.1': 'Vendor'}[service]
    services = json.loads(git('show', platform_tree + ':' + directory + '/manifest.json'))
    if (len(matched) != 1 or matched[0]['radxa_release'] != service
            or services['radxa_release'] != service or services['source_fd_sha256'] != matched[0]['fd_sha256']):
        raise ValueError('vendor service manifest differs from the selected firmware payload')
    return dict(row, compatibility_commit=profile_commit, vendor_fd_sha256=services['source_fd_sha256'])
