"""Select native STMM rules; retain the frozen adapter for historical checkpoints."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

FEATURE_REF = 'source/unofficial/stmm/integration-v1'
MATERIALIZED_SHARED_RULES = b'# Shared StandaloneMM integration is maintained in this checkpoint.'
SECURE_WORLD_SELECTION = re.compile(rb'^CIX_SECURE_WORLD := ([0-9]{6})$', re.MULTILINE)
SECURE_WORLD_PATHS = {
    'tf-a': 'src/cix-v1.2/tf-a-unofficial',
    'op-tee': 'src/cix-v1.2/tee-unofficial',
    'standalone-mm': 'src/cix-v1.2/stmm-unofficial',
}

# Locked descendants of the frozen component recipes. Each mapping pins the
# reviewed input and the output of the existing StandaloneMM transformation.
LOCKED_RECIPE_SHA256 = {
    '.github/local/Makefile.local': {
        '1d3a22c5610fc69b6ce55a03b0c6810b7001eef01a24e1486601d6e6bace21e8':
            '1c131346070e036440f4712213dacef288c76afdf0df1f16ab620cae948bc695',
        '7eb7c269f8473768b3235318ef1af87afdf4d8145a4a759075e78b31935d51ea':
            'e30e730b1578e0e33784b27dc095798385a9ecb4b47ed6fca430803a14788396',
        '800dd78ac1cdc073060db5c7b3dc0fffcb9752c56c90456499d614976e8bf848':
            'e30e730b1578e0e33784b27dc095798385a9ecb4b47ed6fca430803a14788396',
        '987d5650753c7f834085195d17187656612ddd37ea8fbc9a8b814f3b66313736':
            '6d9bd651941aab3bd6c6964471dc4a325f2bec91ce32d6b13430b1e59509f1e5',
        'c624aac0b7696cc8671c1379638f1dc210e7ea0280a680097da72bb8cf476e7f':
            'cf06cc81d7e099025219f14ad297319e3a557744c99fcc9bbd8f881cba8f251a',
    },
    'src/Makefile': {
        '75b42f872b1ce3c09242cb8374ab99557af81bcdf4aeaaec566cbd65d4473283':
            '5cb084c8fe22c20ff953dd095528481ae57a5052c73716cd2c3bad6e13b5b725',
        '95a25fae4b63b11e86a01a57f7b2801fc2b9496a177ca2ab172b45ab09471ec2':
            'e57397ce23a98d37d59c056f4338d0a83750795978e90c37ea1fef6720f98941',
        'ae161abe04abfec3ecc456a3a476b7c9db21f2a11eb410c7a516cd95c27aeab8':
            '996cce7f3dfe76570b21312ce361ae740e59f128ef59a328502f83d89624e2ae',
        'c9ce342085d01cc04a78dcb02b2691f11edd3b165f3d193e0374022dcc578746':
            'b1eac00b4b013ed84c2f0116592292ee331c3fdc53ac974f09de5379a5075b48',
        'd663af7f865e529c06eaadd8ab291e85b22be70bf92d8570e08167eaffe859de':
            '29d0dd71cb3269efd1b849ce9cde5eaddbe012da00fec5edfdfcdb0fb275ee51',
        'e3d1b932d7031e3a749abb68d851510327d1ea74e39c536e8dc9f0f86d588e4e':
            'a161c88a7c969d1efe3537b1b6bfa5bf9f9340d5d159ce4e69b752f4427ae3a7',
    },
}


def compatibility(repo: Path) -> dict:
    from reconstruction_common import show_file
    return json.loads(show_file(repo, FEATURE_REF, 'profile.json'))


def native_rules(repo: Path, source_ref: str) -> bool:
    """Native checkpoints own their Make rules and helpers before rendering."""
    from reconstruction_common import show_file
    return b"include $(STMM_FEATURE_ROOT)/src/stmm-integration-v1/selection.mk" in show_file(
        repo, source_ref, 'src/Makefile', check=False)


def materialized_shared_rules(repo: Path, source_ref: str) -> bool:
    """A retained checkpoint carries the reviewed adapter output as source."""
    from reconstruction_common import show_file
    return MATERIALIZED_SHARED_RULES in show_file(repo, source_ref, 'src/Makefile', check=False)


def profile_components(repo: Path, name: str, records: list[dict]) -> list[dict]:
    """Only explicitly bound inputs participate, even when multiple versions coexist."""
    from reconstruction_common import ReconstructionError, load_json
    roles = ('op-tee', 'standalone-mm') if name == 'legacy' else tuple(SECURE_WORLD_PATHS)
    profiles = load_json(repo, 'config/refs-cix.json').get('secure_world_profiles', {})
    profile = profiles.get(name) if isinstance(profiles, dict) else None
    if not isinstance(profile, dict) or set(profile) != set(roles):
        raise ReconstructionError(f'incomplete secure-world component profile {name}')
    result = []
    for role in roles:
        ref = profile[role]
        matches = [r for r in records if r.get('ref') == ref]
        historical = name == 'legacy' and role == 'op-tee'
        kind = 'historical-component' if historical else 'unofficial-component'
        if (not isinstance(ref, str) or len(matches) != 1 or matches[0].get('type') != kind or
                matches[0].get('immutable') is not historical or
                matches[0].get('component') != role or matches[0].get('build_only') or
                matches[0].get('render_path') != SECURE_WORLD_PATHS[role]):
            raise ReconstructionError(f'{name}: missing or incompatible {role} binding: {ref}')
        row = matches[0]
        if role in ('tf-a', 'op-tee') and not historical:
            line = re.fullmatch(rf'source/unofficial/cix/([^/]+)/{role}/([^/]+)', ref)
            if (not line or row.get('base_ref') != f'source/base/arm/{role}/{line[2]}'
                    or row.get('vendor_ref') != f'source/vendor/cix/{line[1]}/{role}'):
                raise ReconstructionError(f'{name}: incorrect {role} lineage: {ref}')
        result.append(row)
    return result


def independent_tf_a(repo: Path) -> dict:
    """The original receipt identifier is a wire field, never a checkout selector."""
    from independent_tf_a import COMPONENT
    from reconstruction_common import ReconstructionError, load_json, ref_manifest_records
    policy = load_json(repo, 'config/refs-cix.json').get('independent_tf_a', {})
    if not isinstance(policy, dict) or policy.get('receipt_component') != COMPONENT:
        raise ReconstructionError('unexpected TF-A receipt identity')
    rows = profile_components(repo, policy.get('profile'), ref_manifest_records(repo, 'refs-cix.json'))
    tfa = [r for r in rows if r['component'] == 'tf-a']
    if len(tfa) != 1:
        raise ReconstructionError('missing or ambiguous maintained TF-A component')
    return tfa[0]


def secure_world_profile(repo: Path, source_ref: str, records: list[dict]) -> list[dict]:
    """Resolve an explicit source-owned profile against the pinned component manifest."""
    from reconstruction_common import ReconstructionError, show_file
    recipe = show_file(repo, source_ref, 'src/Makefile', check=False)
    selectors = [line for line in recipe.splitlines() if line.startswith(b'CIX_SECURE_WORLD ')]
    if not selectors:
        return []
    profile = SECURE_WORLD_SELECTION.fullmatch(selectors[0])
    if len(selectors) != 1 or not profile:
        raise ReconstructionError(f'{source_ref}: invalid secure-world component profile selector')
    version = profile[1].decode('ascii')
    return profile_components(repo, version, records)


def selected(repo: Path, source_ref: str) -> bool:
    if native_rules(repo, source_ref) or materialized_shared_rules(repo, source_ref):
        return False
    if not (repo / "config/refs-cix.json").is_file():
        return False
    from reconstruction_common import ref_manifest_records, NATIVE_STMM_CHECKPOINT_REF
    # Keep the independently promoted native candidate and its helper bindings.
    if source_ref in {NATIVE_STMM_CHECKPOINT_REF, 'source/unofficial/history/1.3.1/edk2-stable202608'}:
        return False
    if not any(record.get('ref') == FEATURE_REF for record in ref_manifest_records(repo, 'refs-cix.json')):
        return False
    # VERSION in an old checkpoint can precede the release metadata overlay.
    from build.validate_release_inputs import baseline_release
    from reconstruction_common import show_file
    recipe = show_file(repo, source_ref, 'src/Makefile', check=False)
    # Earlier 1.2.4 recipes lack the reviewed signing/staging contract.
    if b'CIX_RELEASE_CACHE_HELPER :=' not in recipe or b'CIX_RELEASE_SIGNING_KEYS_DIR :=' not in recipe:
        return False
    return baseline_release(repo, source_ref) in compatibility(repo)['firmware_releases']


def adapt_makefile(data: bytes, path: str) -> bytes:
    text = data.decode()
    # All retained recipes put selection guards before the first root variable.
    markers = {'Makefile': 'ROOT_MAKEFILE :=', '.github/local/Makefile.local': 'LOCAL_MAKEFILE :=',
               'src/Makefile': 'FIRMWARE_TARGET ?='}
    marker = markers[path]
    start = text.index(marker)
    guard = '''STMM ?= vendor
ifeq ($(filter $(strip $(STMM)),vendor unofficial),)
$(error STMM supports vendor or unofficial)
endif
ifeq ($(strip $(STMM)),unofficial)
ifneq ($(strip $(CIX_RELEASE)),unofficial)
$(error STMM=unofficial requires CIX_RELEASE=unofficial)
endif
ifneq ($(or $(FIRMWARE_BOARD),O6):$(or $(FIRMWARE_TARGET),RELEASE),O6:RELEASE)
$(error STMM=unofficial supports O6 RELEASE only)
endif
endif
ifneq ($(strip $(CIX_RELEASE)),)
ifeq ($(filter 1.2 v1.2 V1.2 unofficial,$(strip $(CIX_RELEASE))),)
$(error CIX_RELEASE supports 1.2 or unofficial)
endif
ifneq ($(or $(ARTEFACT_MODE),custom),custom)
$(error CIX_RELEASE requires ARTEFACT_MODE=custom)
endif
endif

'''
    root = {'Makefile': '.', '.github/local/Makefile.local': '../..', 'src/Makefile': '..'}[path]
    guard += f"""STMM_FEATURE_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/{root})
ifeq ($(strip $(STMM)),unofficial)
ifeq ($(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/ArmPkg/Include/IndustryStandard/ArmFfaBootInfo.h)$(wildcard $(STMM_FEATURE_ROOT)/src/cix-v1.2/stmm-unofficial/MdePkg/Include/IndustryStandard/ArmFfaBootInfo.h),)
$(error STMM=unofficial requires the rendered modern secure-world component with FF-A boot information)
endif
endif

"""
    text = guard + text[start:]
    if '--stmm "$(STMM)"' not in text.split('FIRMWARE_LAYOUT_QUERY_ARGS =', 1)[-1].split('\n\n', 1)[0]:
        text = text.replace('FIRMWARE_LAYOUT_QUERY_ARGS = \\\n', 'FIRMWARE_LAYOUT_QUERY_ARGS = \\\n\t--stmm "$(STMM)" \\\n')
    text = text.replace('CIX_RELEASE="$(CIX_RELEASE)"', 'CIX_RELEASE="$(CIX_RELEASE)" STMM="$(STMM)"')
    if path != 'src/Makefile':
        return text.encode()
    text = text.replace('$(filter 1.2,$(CIX_RELEASE_NORMALIZED))', '$(filter 1.2 unofficial,$(CIX_RELEASE_NORMALIZED))')
    text = text.replace('ifeq ($(ARTEFACT_MODE):$(CIX_RELEASE_NORMALIZED),custom:1.2)',
                        'ifneq ($(and $(filter custom,$(ARTEFACT_MODE)),$(filter 1.2 unofficial,$(CIX_RELEASE_NORMALIZED))),)')
    text = text.replace('"$(CIX_RELEASE_NORMALIZED)" != "1.2"', '-z "$(CIX_RELEASE_NORMALIZED)"')
    text = text.replace('"$(CIX_RELEASE_NORMALIZED)" == "1.2"', '-n "$(CIX_RELEASE_NORMALIZED)"')
    text = re.sub(r'^CIX_RELEASE_V12_TEE_SOURCE_DIR := .*$',
                  'CIX_RELEASE_V12_TEE_SOURCE_DIR := $(CIX_RELEASE_SOURCE_DIR)/$(if $(filter unofficial,$(CIX_RELEASE_NORMALIZED)),tee-unofficial,tee)', text, flags=re.M)
    begin = text.index('CIX_RELEASE_BOOTLOADER2_HELPER :=')
    end = text.index('CIX_RELEASE_CACHE_HELPER :=', begin)
    text = text[:begin] + '''CIX_RELEASE_BOOTLOADER2_HELPER := scripts/build_cix_release_bootloader2.sh
CIX_RELEASE_STMM_HELPER := $(if $(filter unofficial,$(STMM)),scripts/build_hybrid_stmm.py,scripts/stage_vendor_stmm.py)
CIX_RELEASE_STMM_SOURCE := $(abspath $(CIX_RELEASE_SOURCE_DIR)/stmm-unofficial)
CIX_RELEASE_STMM_FFA_VERSION := $(if $(filter unofficial,$(STMM)),12,10)
CIX_RELEASE_STMM_MANIFEST := $(CIX_RELEASE_V12_PAYLOAD_DIR)/standalone-mm/manifest.json
CIX_RELEASE_STMM_ARGS = $(if $(filter unofficial,$(STMM)),--source "$(CIX_RELEASE_STMM_SOURCE)" --edk2-source "$(CIX_RELEASE_STMM_SOURCE)" --native-dsc "$(abspath stmm-integration-v1/PlatformStandaloneMmRpmb.dsc)" --edk2-release 202608 --cache-root "$(CIX_RELEASE_CACHE_ROOT)/stmm" --cross-compile "$(GCC_AARCH64_REAL_PREFIX)$(GCC5_AARCH64_REAL_PREFIX)" --jobs "$(HELPER_BUILD_JOBS)")
''' + text[end:]
    # Keep GCC5, board DSC/FDF, packaging and signing rules release-owned.
    stamp = text.index('# Hash the selected sources on every build')
    tail = text[stamp:]
    if '@python3 "$(CIX_RELEASE_STMM_HELPER)"' not in tail:
        tail = tail.replace('\t@python3 "$(CIX_RELEASE_CACHE_HELPER)"', '''\t@python3 "$(CIX_RELEASE_STMM_HELPER)" $(CIX_RELEASE_STMM_ARGS) \\
\t\t--manifest "$(CIX_RELEASE_STMM_MANIFEST)" \\
\t\t--vendor-fip "$(PACKAGE_TOOL)/Firmwares/bootloader2.img" \\
\t\t--output "$(call BUILD_STAGE_DIR,$*)/Firmwares/BL32_AP_EFI_STMM.fd"
\t@python3 "$(CIX_RELEASE_CACHE_HELPER)"''', 1)
    tail = tail.replace('@python3 "$(CIX_RELEASE_STMM_HELPER)" \\',
                        '@python3 "$(CIX_RELEASE_STMM_HELPER)" $(CIX_RELEASE_STMM_ARGS) \\')
    if '--stmm-ffa-version' not in tail:
        tail = tail.replace('--stmm-path "$(abspath $(call BUILD_STAGE_DIR,$*))/Firmwares/BL32_AP_EFI_STMM.fd" \\\n',
                            '--stmm-path "$(abspath $(call BUILD_STAGE_DIR,$*))/Firmwares/BL32_AP_EFI_STMM.fd" \\\n\t\t--stmm-ffa-version "$(CIX_RELEASE_STMM_FFA_VERSION)" \\\n')
    tail = re.sub(r'^\s*--stmm "\$\(STMM\)"[^\n]*\n', '', tail, flags=re.M)
    signer = 'bash "$(abspath $(CIX_RELEASE_BOOTLOADER2_HELPER))" ' + chr(92) + '\n'
    tail = tail.replace(signer, signer + '\t\t--stmm "$(STMM)" --stmm-source "$(CIX_RELEASE_STMM_SOURCE)" --stmm-edk2-release 202608 ' + chr(92) + '\n')
    cache = '@python3 "$(CIX_RELEASE_CACHE_HELPER)" ' + chr(92) + '\n'
    tail = tail.replace(cache, cache + '\t\t--recipe "$(abspath Makefile)" ' + chr(92) + '\n')
    text = text[:stamp] + tail
    if "'STMM=$(STMM)'" not in text:
        text = text.replace("'CIX_RELEASE=$(CIX_RELEASE_NORMALIZED)'", "'CIX_RELEASE=$(CIX_RELEASE_NORMALIZED)' \\\n\t\t'STMM=$(STMM)'")
    return text.encode()


def reviewed_recipe(data: bytes, path: str, source_ref: str, profile: dict) -> bytes:
    from reconstruction_common import ReconstructionError
    digest = hashlib.sha256(data).hexdigest()
    if digest in profile['recipe_preimages'][path]:
        return adapt_makefile(data, path)
    expected = LOCKED_RECIPE_SHA256.get(path, {}).get(digest)
    if expected is None:
        raise ReconstructionError(f'unreviewed StandaloneMM recipe preimage: {source_ref}:{path}')
    output = adapt_makefile(data, path)
    if hashlib.sha256(output).hexdigest() != expected:
        raise ReconstructionError(f'unreviewed StandaloneMM recipe output: {source_ref}:{path}')
    return output


def feature_files(repo: Path, source_ref: str) -> dict[str, tuple[str, bytes]]:
    from reconstruction_common import git, show_file, resolve_ref
    if native_rules(repo, source_ref) or materialized_shared_rules(repo, source_ref):
        return {}
    result = {}
    listing = git(repo, 'ls-tree', '-r', resolve_ref(repo, FEATURE_REF)).stdout.splitlines()
    for line in listing:
        meta, path = line.split('\t')
        if path.startswith('overlay/'):
            result[path.removeprefix('overlay/')] = (meta.split()[0], show_file(repo, FEATURE_REF, path))
    profile = compatibility(repo)
    for path in ('Makefile', '.github/local/Makefile.local', 'src/Makefile'):
        data = show_file(repo, source_ref, path)
        result[path] = ('100644', reviewed_recipe(data, path, source_ref, profile))
    # Preserve each release's compiler suffix and other validation contracts.
    for path in ('scripts/validate_make_inputs.py', 'scripts/firmware_layout.py'):
        text = show_file(repo, source_ref, path).decode()
        text = text.replace('VALID_CIX_RELEASES = {"1.2"}', 'VALID_CIX_RELEASES = {"1.2", "unofficial"}')
        text = text.replace('VALID_CIX_RELEASES = {"", "1.2"}', 'VALID_CIX_RELEASES = {"", "1.2", "unofficial"}')
        text = text.replace('normalized_cix_release == "1.2"', 'normalized_cix_release in VALID_CIX_RELEASES')
        if path.endswith('firmware_layout.py') and '    stmm: str' not in text:
            text = text.replace('    cix_release: str = ""', '    cix_release: str = ""\n    stmm: str = "vendor"')
            text = text.replace('        cix_release = _normalize_cix_release(self.cix_release)', """        cix_release = _normalize_cix_release(self.cix_release)
        if self.stmm not in {"vendor", "unofficial"}:
            raise ValueError("STMM supports vendor or unofficial")
        if self.stmm == "unofficial" and cix_release != "unofficial":
            raise ValueError("STMM=unofficial requires CIX_RELEASE=unofficial")""")
            leaf = 'parts.append("cix_unofficial" if self.cix_release == "unofficial" else "cix")'
            text = text.replace('parts.append("cix")', leaf)
            text = text.replace(leaf, leaf + '\n            if self.stmm == "unofficial":\n                parts.append("stmm_unofficial")')
            text = text.replace('            tokens.append("cix")', '            tokens.append("cix")\n            if self.stmm == "unofficial":\n                tokens.append("stmm_unofficial")')
            text = text.replace('        cix_release=getattr(args, "cix_release", ""),', '        cix_release=getattr(args, "cix_release", ""),\n        stmm=getattr(args, "stmm", "vendor"),')
            text = text.replace('    parser.add_argument("--cix-release")', '    parser.add_argument("--cix-release")\n    parser.add_argument("--stmm", choices=("vendor", "unofficial"), default="vendor")')
        result[path] = ('100755', text.encode())
    path = 'scripts/build_firmware_variants.py'
    text = show_file(repo, source_ref, path).decode()
    text = text.replace('"buildbox-firmware-stage",',
                        '"firmware-stage" if os.environ.get("EDK2_CIX_IN_BUILDBOX") == "1" else "buildbox-firmware-stage",')
    anchor = '    result = subprocess.run(\n        command,\n        cwd=repo_root,'
    replacement = """    if os.environ.get("EDK2_CIX_IN_BUILDBOX") == "1":
        command = ["python3", str(repo_root / "scripts/ccache_stats.py"), "--cache-dir", ccache_dir]
        if ccache_bin:
            command.extend(["--ccache-bin", ccache_bin])
""" + anchor
    text = text.replace(anchor, replacement, 1)
    result[path] = ('100755', text.encode())
    # A direct rendered-worktree build locates its owning build checkout.
    # Exported trees can provide the infrastructure location explicitly.
    result['scripts/run_in_buildbox.sh'] = ('100755', b'''#!/usr/bin/env bash
set -euo pipefail
firmware_root="$(cd -- "$(dirname -- "$0")/.." && pwd -P)"
infra_root="${EDK2_CIX_BUILD_INFRA_ROOT:-}"
if [[ -z "$infra_root" ]]; then
    common="$(git -C "$firmware_root" rev-parse --path-format=absolute --git-common-dir)"
    infra_root="$(dirname -- "$common")"
fi
if [[ "$infra_root" == "$firmware_root" || ! -x "$infra_root/scripts/run_in_buildbox.sh" ]]; then
    printf '%s\n' 'Set EDK2_CIX_BUILD_INFRA_ROOT to the build infrastructure checkout for container builds.' >&2
    exit 1
fi
export EDK2_CIX_FIRMWARE_ROOT="$firmware_root"
exec "$infra_root/scripts/run_in_buildbox.sh" "$@"
''')
    return result


def capability_problems(repo: Path, source_ref: str, *, stmm_ref: str = 'source/unofficial/stmm/edk2-stable202608') -> list[str]:
    """Check the normal-world communication ABI, independent of the secure EDK2."""
    from reconstruction_common import show_file
    paths = (
        'src/edk2/MdePkg/Include/Protocol/MmCommunication2.h',
        'src/edk2/MdeModulePkg/Include/Guid/SmmVariableCommon.h',
        'src/edk2-non-osi/Platform/CIX/Sky1/Drivers/MmCommunicationDxe/ArmMmCommunication.efi',
        'src/edk2-non-osi/Platform/CIX/Sky1/Drivers/MmCommunicationDxe/ArmMmCommunication.inf',
    )
    problems = [f'missing normal-world MM communication prerequisite: {path}'
                for path in paths if not show_file(repo, source_ref, path, check=False)]

    def variable_abi(header):
        text = re.sub(r'/\*.*?\*/|//[^\n]*', '', header.decode(), flags=re.S)
        structures = re.findall(r'typedef\s+struct\s*\{.*?\}\s*\w+\s*;', text, re.S)
        functions = re.findall(r'#define\s+SMM_VARIABLE_FUNCTION_\w+[^\n]*', text)
        return [' '.join(item.split()) for item in structures + functions]

    normal = show_file(repo, source_ref, paths[1], check=False)
    modern = show_file(repo, stmm_ref, 'MdeModulePkg/Include/Guid/SmmVariableCommon.h')
    if not variable_abi(normal) or variable_abi(normal) != variable_abi(modern):
        problems.append('normal-world variable message ABI differs from the modern StandaloneMM service')
    from build.validate_release_inputs import baseline_release
    release = baseline_release(repo, source_ref)
    releases = compatibility(repo)['firmware_releases']
    if release == '1.3.3' and stmm_ref == 'source/unofficial/stmm/edk2-stable202611':
        # The 1.3.3 selection passed the same FIP manifest, decoded FD and
        # normal-world communication identities; retain the exact hash checks.
        row = releases['1.3.1']
    else:
        row = releases.get(release)
    if not row:
        return problems + [f'unsupported {release} StandaloneMM compatibility profile']
    for key, path in (
        ('mm_communication_sha256', paths[2]),
        ('trusted_fip_sha256', 'src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/Firmwares/bootloader2.img'),
    ):
        if hashlib.sha256(show_file(repo, source_ref, path)).hexdigest() != row[key]:
            problems.append(f'unsupported {release} MM communication or vendor-service identity: {path}')
    return problems
