#!/usr/bin/env python3
"""Check selector boundaries independently of the normal-world EDK2 release."""
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from build_profiles import resolve_profile
from reconstruction_common import NATIVE_STMM_CHECKPOINT_TARGET, NATIVE_STMM_CHECKPOINT_REF, release_entry, resolve_ref, show_file, unofficial_component_steps, unofficial_firmware_refs, unofficial_checkpoints_by_edk2
from build.validate_build_variables import validate_cix_source


ROOT = Path(__file__).resolve().parents[2]
REF = os.environ.get('SOURCE_TEST_REF', 'source/unofficial/1.3/current')


class TrustedSelectionTests(unittest.TestCase):
    def test_locked_adapter_preserves_workspace_and_stmm_contracts(self):
        from reconstruction_common import ReconstructionError
        from stmm_integration import LOCKED_RECIPE_SHA256, compatibility, reviewed_recipe

        profile = compatibility(ROOT)
        seen = {path: set() for path in LOCKED_RECIPE_SHA256}
        # Each commit applied the reviewed workspace-lock migration to its parent.
        representatives = (
            '3e7847ba8cd3ab441e17544789bdf08d5f252ad6',  # 1.2.4 / 202605
            '3181a26ac58d699bb727825f817b3814787608bf',  # 1.3.1 / 202208
            '7c13bcded4594ba7a7c24af535a60bdb8ff4e7fc',  # 1.3.1 / 202302
            'e33365a14a792aa3e4922c7831a211dfd0226d9a',  # 1.3.1 / 202408.01
            '5eaa851e882b6bfe97f05a03a45674e8b0a2313e',  # 1.3.1 / 202605
            '675cd3d55638c007ca4a7b05202bb7f95f210bca',  # 1.3.1 / 202611
        )

        def edits(before, after):
            before = before.splitlines(keepends=True)
            after = after.splitlines(keepends=True)
            matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
            return [(before[i:j], after[k:l]) for op, i, j, k, l in matcher.get_opcodes() if op != 'equal']

        for ref in representatives:
            for path in seen:
                with self.subTest(ref=ref, path=path):
                    current = show_file(ROOT, ref, path)
                    digest = hashlib.sha256(current).hexdigest()
                    if digest in seen[path]:
                        continue
                    seen[path].add(digest)
                    previous = show_file(ROOT, ref + '^', path)
                    self.assertIn(hashlib.sha256(previous).hexdigest(), profile['recipe_preimages'][path])
                    previous_out = reviewed_recipe(previous, path, ref, profile)
                    current_out = reviewed_recipe(current, path, ref, profile)
                    self.assertEqual(edits(previous, current), edits(previous_out, current_out))
                    lock = b'include $(REPO_ROOT)/scripts/repo-lock.mk'
                    self.assertEqual(current_out.count(lock), 1)
                    self.assertIn(b'--stmm "$(STMM)"', current_out)
                    with self.assertRaisesRegex(ReconstructionError, 'unreviewed StandaloneMM recipe preimage'):
                        reviewed_recipe(current.replace(lock, b'# disabled workspace lock'), path, ref, profile)
                    with patch('stmm_integration.adapt_makefile', return_value=current_out + b'\n'):
                        with self.assertRaisesRegex(ReconstructionError, 'unreviewed StandaloneMM recipe output'):
                            reviewed_recipe(current, path, ref, profile)
        self.assertEqual(seen, {path: set(pairs) for path, pairs in LOCKED_RECIPE_SHA256.items()})

    def test_shared_adapter_resolves_remote_tracking_source_refs(self):
        from stmm_integration import feature_files, FEATURE_REF
        source_ref = 'source/unofficial/1.3.1/edk2-stable202208'
        former = '3181a26ac58d699bb727825f817b3814787608bf'
        objects = subprocess.check_output([
            'git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-path', 'objects'], text=True).strip()
        with tempfile.TemporaryDirectory(prefix='stmm-remote-refs-') as directory:
            repo = Path(directory)
            subprocess.run(['git', '-C', directory, 'init', '-q'], check=True)
            (repo / '.git/objects/info/alternates').write_text(objects + '\n')
            for ref in (FEATURE_REF, source_ref):
                oid = former if ref == source_ref else subprocess.check_output([
                    'git', '-C', str(ROOT), 'rev-parse', resolve_ref(ROOT, ref)], text=True).strip()
                subprocess.run(['git', '-C', directory, 'update-ref',
                                'refs/remotes/origin/' + ref, oid], check=True)
            self.assertNotEqual(subprocess.run([
                'git', '-C', directory, 'show-ref', '--verify', '--quiet',
                'refs/heads/' + FEATURE_REF]).returncode, 0)
            files = feature_files(repo, source_ref)
            self.assertIn('src/stmm-integration-v1/PlatformStandaloneMmRpmb.dsc', files)
            self.assertIn(b'--stmm "$(STMM)"', files['src/Makefile'][1])

    def test_hybrid_preflight_requires_the_rendered_component(self):
        _, entry = release_entry(ROOT, NATIVE_STMM_CHECKPOINT_TARGET, require=True)
        with patch.dict(os.environ, CIX_RELEASE='unofficial', STMM='unofficial',
                        FIRMWARE_BOARD='O6', FIRMWARE_TARGET='RELEASE'):
            problems = []
            validate_cix_source(ROOT, entry, problems)
            self.assertEqual(problems, [])
            entry['render']['steps'] = [step for step in entry['render']['steps']
                                        if step.get('component', {}).get('path') != 'src/cix-v1.2/stmm-unofficial']
            validate_cix_source(ROOT, entry, problems)
            self.assertEqual(len(problems), 1)
            self.assertIn('hybrid StandaloneMM component is not selected', problems[0])

            _, current = release_entry(ROOT, 'edk2-202608/radxa-1.3.2/unofficial', require=True)
            problems = []
            validate_cix_source(ROOT, current, problems)
            self.assertEqual(problems, [])

    def test_shared_integration_accepts_old_and_new_normal_world_bases(self):
        with patch.dict(os.environ, CIX_RELEASE='unofficial', STMM='unofficial'):
            for release in ('1.2.4', '1.3.2'):
                _, entry = release_entry(ROOT, f'edk2-202608/radxa-{release}/unofficial', require=True)
                problems = []
                validate_cix_source(ROOT, entry, problems)
                self.assertEqual(problems, [], release)
                _, old = release_entry(ROOT, f'edk2-202208/radxa-{release}/unofficial', require=True)
                validate_cix_source(ROOT, old, problems)
                self.assertEqual(problems, [], release)

    def test_adapter_preserves_the_release_target_and_shell_recipe_contract(self):
        from stmm_integration import adapt_makefile
        for release, radxa in (('202208', '1.3.2'), ('202502', '1.3.1'), ('202608', '1.3.2')):
            ref = f'source/unofficial/{radxa}/edk2-stable{release}'
            original = show_file(ROOT, {'202208': '4548d2024e38359c7b8fee15df4300f04b0319fc', '202608': 'cb1bbf58dcb0b9e1efaf1da8ac2863e0af78feb2'}.get(release, ref), 'src/Makefile')
            adapted = adapt_makefile(original, 'src/Makefile')
            preamble = original[original.index(b'FIRMWARE_TARGET ?='):original.index(b'UNAME :=')]
            self.assertIn(preamble, adapted)
            self.assertIn(b'@python3 "$(CIX_RELEASE_STMM_HELPER)" $(CIX_RELEASE_STMM_ARGS)', adapted)
            signer = adapted[adapted.index(b'bash "$(abspath $(CIX_RELEASE_BOOTLOADER2_HELPER))"'):]
            self.assertIn(b'--stmm "$(STMM)"', signer.split(b'--jobs', 1)[0])

    def test_profile_selects_maintained_component_without_changing_release(self):
        stock = resolve_profile(ROOT, requested_profile='latest')
        for selector, expected in (('1.2', '1.2'), ('v1.2', '1.2'), ('unofficial', 'unofficial')):
            profile = resolve_profile(ROOT, requested_profile='latest', cix_release_override=selector)
            self.assertEqual(profile['release'], stock['release'])
            self.assertEqual(profile['cix_early_boot_release'], expected)

    def test_hybrid_requires_maintained_optee(self):
        make = shutil.which('gmake') or shutil.which('make')
        for selector in ('', 'v1.2', '1.2'):
            result = subprocess.run([make, '-f', str(ROOT / 'Makefile'), '-n', 'help',
                                     f'CIX_RELEASE={selector}', 'STMM=unofficial'],
                                    text=True, capture_output=True, cwd=ROOT)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('requires CIX_RELEASE=unofficial', result.stderr)

    def test_pre_2025_hybrid_rejected_at_every_firmware_entry(self):
        make = shutil.which('gmake') or shutil.which('make')
        with tempfile.TemporaryDirectory(prefix='stmm-selector-') as directory:
            for relative in ('Makefile', '.github/local/Makefile.local', 'src/Makefile'):
                path = Path(directory) / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(show_file(ROOT, NATIVE_STMM_CHECKPOINT_REF, relative))
                result = subprocess.run([make, '-f', str(path), '-n', 'CIX_RELEASE=unofficial',
                                         'STMM=unofficial'], text=True, capture_output=True, cwd=directory)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('pre-2025 bases are not qualified', result.stderr)

    def test_distinct_output_paths_and_version_aliases(self):
        module = types.ModuleType('firmware_layout')
        import sys
        sys.modules[module.__name__] = module
        self.addCleanup(sys.modules.pop, module.__name__, None)
        exec(compile(show_file(ROOT, REF, 'scripts/firmware_layout.py'), 'firmware_layout.py', 'exec'), module.__dict__)
        legacy = module.FirmwareLayout(cix_release='1.2')
        alias = module.FirmwareLayout(cix_release='v1.2')
        maintained = module.FirmwareLayout(cix_release='unofficial')
        self.assertEqual(legacy.leaf_parts(), alias.leaf_parts())
        self.assertNotEqual(legacy.leaf_parts(), maintained.leaf_parts())
        hybrid = module.FirmwareLayout(cix_release='unofficial', stmm='unofficial')
        self.assertNotEqual(maintained.leaf_parts(), hybrid.leaf_parts())
        self.assertIn('stmm_unofficial', hybrid.archive_suffix_tokens())

    def test_shared_layout_keeps_vendor_and_unofficial_payloads_separate(self):
        from stmm_integration import feature_files
        import sys
        for release in ('202208', '202608'):
            ref = f'source/unofficial/1.3.2/edk2-stable{release}'
            module = types.ModuleType('shared_firmware_layout_' + release)
            sys.modules[module.__name__] = module
            self.addCleanup(sys.modules.pop, module.__name__, None)
            files = feature_files(ROOT, ref)
            content = files['scripts/firmware_layout.py'][1] if files else show_file(ROOT, ref, 'scripts/firmware_layout.py')
            exec(compile(content, module.__name__, 'exec'), module.__dict__)
            vendor = module.FirmwareLayout(cix_release='unofficial')
            modern = module.FirmwareLayout(cix_release='unofficial', stmm='unofficial')
            self.assertNotEqual(vendor.leaf_parts(), modern.leaf_parts())
            self.assertNotEqual(vendor.archive_suffix_tokens(), modern.archive_suffix_tokens())
            self.assertIn('stmm_unofficial', modern.leaf_parts())

    def test_hybrid_component_has_no_unresolved_submodules(self):
        entries = subprocess.check_output([
            'git', '-C', str(ROOT), 'ls-tree', '-r',
            resolve_ref(ROOT, 'source/unofficial/stmm/edk2-stable202608')], text=True)
        self.assertFalse(any(line.startswith('160000 ') for line in entries.splitlines()))

    def test_component_refs_are_not_firmware_checkpoints(self):
        firmware = ['source/unofficial/edk2-stable202608',
                    'source/unofficial/1.3/current',
                    'source/unofficial/1.3.1/edk2-stable202608']
        components = ['source/unofficial/stmm/edk2-stable202608',
                      'source/unofficial/cix/1.2/op-tee/3.17.0']
        with patch('reconstruction_common.for_each_ref', return_value=firmware + components):
            self.assertEqual(unofficial_firmware_refs(ROOT), firmware)
            self.assertEqual(unofficial_checkpoints_by_edk2(ROOT), {
                'edk2-stable202608': {'1.3.1': firmware[2]}})

    def test_renderer_uses_one_component_ref(self):
        self.assertEqual(unofficial_component_steps(ROOT), [{'component': {
            'path': 'src/cix-v1.2/tee-unofficial',
            'ref': 'source/unofficial/history/cix/1.2/op-tee/3.17.0',
        }}, {'component': {
            'path': 'src/cix-v1.2/stmm-unofficial',
            'ref': 'source/unofficial/stmm/edk2-stable202608',
        }}])

    def test_profile_lineage_and_legacy_qualification(self):
        from reconstruction_common import ref_manifest_records, rev_parse, tree_id
        from stmm_integration import profile_components
        records = ref_manifest_records(ROOT, 'refs-cix.json')
        legacy, mm = profile_components(ROOT, 'legacy', records)
        tfa, tee, current_mm = profile_components(ROOT, '202611', records)
        policy = json.loads((ROOT / 'config/stmm-ci.json').read_bytes())
        for role, row in [('optee', legacy), ('stmm', mm)]:
            self.assertEqual(policy['components']['maintained'][role], dict(
                ref=row['ref'], commit=rev_parse(ROOT, row['ref']), tree=tree_id(ROOT, row['ref'])))
        self.assertNotEqual(legacy['object_id'], tee['object_id'])
        for row in (tfa, tee):
            base = rev_parse(ROOT, row['base_ref'])
            vendor = rev_parse(ROOT, row['vendor_ref'])
            subprocess.run(['git', '--no-replace-objects', 'merge-base', '--is-ancestor',
                            base, row['object_id']], cwd=ROOT, check=True)
            # These two lines still descend directly from their CIX imports.
            # A future clean upstream port will instead record the reviewed donor.
            subprocess.run(['git', '--no-replace-objects', 'merge-base', '--is-ancestor',
                            vendor, row['object_id']], cwd=ROOT, check=True)
        bases = json.loads((ROOT / 'config/refs-edk2.json').read_bytes())['releases']
        for row in (mm, current_mm):
            base, = [r['components']['edk2']['object_id'] for r in bases
                     if r['edk2_ref'] == row['ref'].split('/')[-1]]
            subprocess.run(['git', '--no-replace-objects', 'merge-base', '--is-ancestor',
                            base, row['object_id']], cwd=ROOT, check=True)

    def test_refresh_cannot_repin_frozen_components(self):
        from integration.refresh_source_metadata import refresh_ref_item
        from reconstruction_common import ReconstructionError, ref_manifest_records
        for row in ref_manifest_records(ROOT, 'refs-cix.json'):
            if row.get('type') == 'historical-component':
                changes = []
                refresh_ref_item(ROOT, row.copy(), 'refs-cix.json', changes)
                for field in ('object_id', 'tree_id'):
                    with self.assertRaisesRegex(ReconstructionError, 'frozen component'):
                        refresh_ref_item(ROOT, dict(row, **{field: '0' * 40}), 'refs-cix.json', changes)
                self.assertEqual(changes, [])

    def test_profile_selection_is_explicit_and_fail_closed(self):
        from reconstruction_common import ReconstructionError, ref_manifest_records
        from stmm_integration import profile_components, independent_tf_a
        records = ref_manifest_records(ROOT, 'refs-cix.json')
        selected = profile_components(ROOT, '202611', records)
        tfa, tee, mm = selected
        other = dict(tee, ref='source/unofficial/cix/1.2/op-tee/4.11.0',
                     base_ref='source/base/arm/op-tee/4.11.0')
        self.assertEqual(profile_components(ROOT, '202611', [other, *records]), selected)
        for bad in ([], [tee, tee], [dict(tee, render_path=mm['render_path'])],
                    [dict(tee, base_ref=tfa['base_ref'])], [dict(tee, vendor_ref=tfa['vendor_ref'])],
                    [dict(tee, immutable=True)], [dict(tee, build_only=True)]):
            with self.subTest(bad=bad), self.assertRaises(ReconstructionError):
                profile_components(ROOT, '202611', [tfa, *bad, mm])
        with self.assertRaises(ReconstructionError):
            profile_components(ROOT, '209901', records)
        with patch('reconstruction_common.load_json', return_value={'independent_tf_a': {}}):
            with self.assertRaisesRegex(ReconstructionError, 'receipt identity'):
                independent_tf_a(ROOT)

    def test_primary_maintenance_targets_select_exact_secure_world_components(self):
        expected = {
            'src/cix-v1.2/tf-a-unofficial': 'source/unofficial/cix/1.2/tf-a/v2.7',
            'src/cix-v1.2/tee-unofficial': 'source/unofficial/cix/1.2/op-tee/3.17.0',
            'src/cix-v1.2/stmm-unofficial': 'source/unofficial/stmm/edk2-stable202611',
        }
        with patch.dict(os.environ, CIX_RELEASE='unofficial', STMM='unofficial',
                        FIRMWARE_BOARD='O6', FIRMWARE_TARGET='RELEASE'):
            for edk2 in ('202208', '202611'):
                for version in ('1.2.4', '1.3.3'):
                    with self.subTest(edk2=edk2, version=version):
                        _, entry = release_entry(ROOT, f'edk2-{edk2}/radxa-{version}/unofficial')
                        components = [step['component'] for step in entry['render']['steps'] if 'component' in step]
                        self.assertEqual({item['path']: item['ref'] for item in components}, expected)
                        problems = []
                        validate_cix_source(ROOT, entry, problems)
                        self.assertEqual(problems, [])
                        entry['render']['steps'] = [step for step in entry['render']['steps']
                                                    if step.get('component', {}).get('path') != 'src/cix-v1.2/tf-a-unofficial']
                        validate_cix_source(ROOT, entry, problems)
                        self.assertIn('required 202611 secure-world components are not selected', problems[0])


if __name__ == '__main__':
    unittest.main()
