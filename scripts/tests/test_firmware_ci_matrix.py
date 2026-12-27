#!/usr/bin/env python3
"""Check every primary source, board, fixes and menu qualification dimension."""

import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from ci.firmware_ci_matrix import (
    ROOT, campaign_shard, firmware_matrix, primary_matrix, secure_world_cases, qualification_releases, select_build_keys, stock_matrix, validate_stock_entry,
)
from reconstruction_common import (
    ReconstructionError, matrix_release_branches, release_entries, show_file, source_target_name,
)


class FirmwareCIMatrixTests(unittest.TestCase):
    def test_primary_ci_builds_all_o6_options_and_the_ordinary_o6n_control(self):
        policy = self.policy()
        edk2, radxa = qualification_releases(policy)
        targets = [f'edk2-{release}/radxa-{version}/unofficial' for release in edk2 for version in radxa]
        rows = primary_matrix(targets, policy)['include']
        self.assertEqual(len([row for row in rows if row['board'] == 'O6']), 16)
        self.assertEqual(len([row for row in rows if row['board'] == 'O6N']), 4)
        self.assertTrue(all(row['firmware_fixes'] and not row['experimental']
                            for row in rows if row['board'] == 'O6N'))

    def policy(self):
        return json.loads((ROOT / 'config/policies.json').read_text())

    def test_primary_o6_matrix_has_sixteen_unique_builds(self):
        targets = [f"edk2-{edk2}/radxa-{radxa}/unofficial"
                   for edk2 in ("202208", "202605", "202608") for radxa in ("1.2.4", "1.3.1")]
        rows = firmware_matrix(targets + [targets[0]], ["1.2.4", "1.3.1"],
                               ["202208", "202608"], ["O6"])["include"]
        self.assertEqual(len(rows), 16)
        self.assertEqual(len({row['key'] for row in rows}), 16)
        self.assertFalse(any('202605' in row['release'] for row in rows))
        for target in {row['release'] for row in rows}:
            self.assertEqual({(row['firmware_fixes'], row['experimental'])
                              for row in rows if row['release'] == target},
                             {(False, False), (False, True), (True, False), (True, True)})

    def test_campaign_shards_cover_point_tags_and_primary_configuration_boundaries(self):
        policy = self.policy()
        radxa = policy['firmware_qualification_policy']['stock_radxa_releases']
        supported = ['202208', '202508.01', '202608', '202611']
        targets = [f'edk2-{e}/radxa-{r}/unofficial' for e in supported for r in radxa]
        targets.remove('edk2-202608/radxa-1.3.1/unofficial')
        targets.insert(0, 'edk2-202608/radxa-1.3.1/unofficial-checkpoint')
        for e in supported:
            rows = campaign_shard(targets, policy, supported, e)['include']
            self.assertEqual(len(rows), 28 if e in ('202208', '202611') else 16)
            self.assertEqual({(r['release'], r['board']) for r in rows},
                             {(t, b) for t in targets if t.startswith(f'edk2-{e}/')
                              for b in ('O6', 'O6N')})
            self.assertEqual(len(rows), len({r['key'] for r in rows}))
        with self.assertRaisesRegex(ValueError, 'unknown EDK2'):
            campaign_shard(targets, policy, supported, '209999')
        with self.assertRaisesRegex(ValueError, 'missing primary'):
            campaign_shard(targets[:-1], policy, supported, supported[-1])

    def test_signed_retry_can_reuse_a_verified_vendor_control(self):
        policy = self.policy()
        edk2, radxa = qualification_releases(policy)
        target = f'edk2-{edk2[-1]}/radxa-{radxa[-1]}/unofficial'
        profile = {'render': {'steps': [{'component': {'path': 'src/cix-v1.2/tf-a-unofficial'}}]}}
        with patch('ci.firmware_ci_matrix.release_entry', return_value=(None, profile)), patch(
                'ci.firmware_ci_matrix.validate_inputs'):
            cases = json.dumps([target])
            self.assertEqual(secure_world_cases(ROOT, policy, cases), [
                {'release': target, 'stmm': 'unofficial'}, {'release': target, 'stmm': 'vendor'},
            ])
            self.assertEqual(secure_world_cases(ROOT, policy, cases, include_control=False), [
                {'release': target, 'stmm': 'unofficial'},
            ])

    def test_signed_source_services_require_a_maintained_selection(self):
        policy = self.policy()
        edk2, radxa = qualification_releases(policy)
        target = f'edk2-{edk2[-1]}/radxa-{radxa[-1]}/unofficial'
        profile = {
            'source_ref': 'candidate',
            'render': {'steps': [{'component': {'path': 'src/cix-v1.2/tf-a-unofficial'}}]},
        }
        with patch('ci.firmware_ci_matrix.release_entry', return_value=(None, profile)), patch(
            'ci.firmware_ci_matrix.validate_inputs'
        ), patch('ci.firmware_ci_matrix.show_file', return_value=b'STMM_SERVICES ?= vendor') as selection:
            cases = json.dumps([target])
            self.assertEqual(secure_world_cases(ROOT, policy, cases, source_services=True), [
                {'release': target, 'stmm': 'unofficial', 'services': 'source'},
                {'release': target, 'stmm': 'vendor'},
            ])
            selection.return_value = b'STMM ?= vendor'
            with self.assertRaisesRegex(ValueError, 'no source-service selection'):
                secure_world_cases(ROOT, policy, cases, source_services=True)

    def test_targeted_keys_preserve_the_actual_shard_rows(self):
        target = 'edk2-202608/radxa-1.2.4/unofficial'
        matrix = firmware_matrix([target], ['1.2.4'], ['202608'], ['O6', 'O6N'])
        before = list(matrix['include'])
        picked = [before[1], before[-1]]
        self.assertEqual(select_build_keys(matrix, json.dumps([r['key'] for r in reversed(picked)])),
                         {'include': picked})
        for keys in ([], ['unknown'], [None], [picked[0]['key']] * 2, 'not an array'):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                select_build_keys(matrix, json.dumps(keys))
        self.assertEqual(matrix['include'], before)

    def test_missing_tuple_cannot_be_replaced_by_another_edk2(self):
        with self.assertRaisesRegex(ValueError, 'edk2-202208/radxa-1.3.1'):
            firmware_matrix(['edk2-202608/radxa-1.3.1/unofficial'], ['1.3.1'],
                            ['202208', '202608'], ['O6'])

    def test_matrix_capacity_never_silently_drops_releases(self):
        releases = [str(n) for n in range(33)]
        targets = [f'edk2-{release}/radxa-1.3.1/unofficial' for release in releases]
        with self.assertRaisesRegex(ValueError, 'shard it without dropping source targets'):
            firmware_matrix(targets, ['1.3.1'], releases, ['O6', 'O6N'])

    def test_ci_keeps_o6n_and_both_menu_states(self):
        policy = self.policy()['firmware_qualification_policy']
        edk2, radxa = qualification_releases(self.policy())
        selected = self.policy()['unofficial_source_policy']
        current = selected['lines'][selected['default_line']]
        self.assertEqual(edk2, ['202208', current['current_edk2_release']])
        self.assertEqual(radxa, ['1.2.4', current['current_radxa_release']])
        self.assertEqual(policy['hardware_qualification_boards'], ['O6'])
        branches, _ = matrix_release_branches(ROOT)
        rows = firmware_matrix([source_target_name(branch) for branch in branches],
                               radxa, edk2, policy['boards'])['include']
        self.assertEqual(len(rows), 32)
        self.assertEqual({row['board'] for row in rows}, {'O6', 'O6N'})
        self.assertEqual(sum(row['board'] == 'O6' for row in rows), 16)
        workflow = (ROOT / '.github/workflows/supported-firmware.yaml').read_text()
        self.assertIn('ENABLE_EXPERIMENTAL_UEFI_SETTINGS: ${{ matrix.experimental }}', workflow)
        self.assertIn('ENABLE_EXPERIMENTAL_UEFI_SETTINGS="${ENABLE_EXPERIMENTAL_UEFI_SETTINGS}"', workflow)

    def test_custom_scope_follows_intentional_line_promotion(self):
        policy = self.policy()
        selected = policy['unofficial_source_policy']['default_line']
        policy['unofficial_source_policy']['lines'][selected].update(
            current_edk2_release='202611', current_radxa_release='1.3.4')
        # An unrelated imported line must not become the advertised/qualified one.
        policy['unofficial_source_policy']['lines']['9.9'] = {
            'current_edk2_release': '209911', 'current_radxa_release': '9.9.9'}
        edk2, radxa = qualification_releases(policy)
        self.assertEqual(edk2, ['202208', '202611'])
        self.assertEqual(radxa, ['1.2.4', '1.3.4'])
        old_targets = [f'edk2-{e}/radxa-{r}/unofficial'
                       for e in ('202208', '202608') for r in ('1.2.4', '1.3.1')]
        with self.assertRaisesRegex(ValueError, 'missing primary source targets'):
            firmware_matrix(old_targets, radxa, edk2, ['O6'])
        with self.assertRaisesRegex(ValueError, 'stock replay coverage'):
            stock_matrix([], policy)

    def test_stock_scope_uses_one_shared_harness_for_all_published_inputs(self):
        entries = {source_target_name(branch): entry for branch, entry in release_entries(ROOT).items()}
        rows = stock_matrix(list(entries), self.policy())['include']
        self.assertEqual([row['version'] for row in rows],
                         ['1.2.0-1', '1.2.1', '1.2.2', '1.2.3', '1.2.4', '1.3.0', '1.3.1', '1.3.2', '1.3.3'])
        harness = 'source/unofficial/edk2-stable202208'
        index = json.loads(show_file(ROOT, harness, 'validation/replay-inputs/index.json'))['releases']
        profiles = json.loads(show_file(ROOT, harness, 'validation/expected-hashes.json'))['profiles']
        trust = json.loads(show_file(ROOT, harness, 'src/scripts/firmware-trust.json'))
        pinned_layouts = {item['config_sha256'] for ref in trust['references']
                          for item in ref['flash_layouts']}
        self.assertEqual(set(index), {row['version'] for row in rows})
        for row in rows:
            with self.subTest(version=row['version']):
                entry = entries[row['release']]
                validate_stock_entry(entry, '202208', row['version'])
                overlay = entry['render']['steps'][0]['overlay_paths']
                self.assertEqual(overlay['ref'], harness)
                self.assertIn('validation', overlay['paths'])
                release = index[row['version']]
                self.assertEqual(release['profile'], f"upstream-{row['version']}-bookworm")
                config = show_file(ROOT, entry['source_ref'],
                                   'src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/spi_flash_config_all.json')
                self.assertIn(hashlib.sha256(config).hexdigest(), pinned_layouts)
                layout = json.loads(config)
                expected = {1, 2, 3, 4, 6, 7, 8, 100}
                if row['version'].startswith('1.3.'):
                    expected.add(9)
                self.assertEqual({item['image_type'] for item in layout['image_header_groups']}, expected)
                self.assertEqual(layout['image_count'], len(expected))
                for board in self.policy()['firmware_qualification_policy']['boards']:
                    prefix = f"validation/replay-inputs/{row['version']}/{board}"
                    manifest = json.loads(show_file(ROOT, harness, f'{prefix}/manifest.json'))
                    self.assertEqual(manifest['board'], board)
                    self.assertEqual(release['boards'][board]['manifest'], f"{row['version']}/{board}/manifest.json")
                    self.assertEqual(manifest['reference_artefacts'],
                                     profiles[release['profile']]['boards'][board]['artefacts'])
                    if (row['version'], board) == ('1.2.0-1', 'O6'):
                        pm = show_file(
                            ROOT, entry['source_ref'],
                            'src/edk2-non-osi/Platform/CIX/Sky1/PackageTool/Firmwares/csu_pm_config.bin',
                        )
                        expected_pm = manifest['reference_artefacts']['Firmwares/csu_pm_config.bin']
                        self.assertEqual(hashlib.sha256(pm).hexdigest(), expected_pm['sha256'])

                    self.assertIn('BUILD_DATE', manifest['replay_environment'])
                    self.assertEqual(manifest['reference_artefacts']['cix_flash_all.bin']['size'], 8 * 1024**2)
                    for name, cert in manifest['certificates'].items():
                        data = show_file(ROOT, harness, f'{prefix}/certs/{name}')
                        self.assertEqual(len(data), cert['size'])
                        self.assertEqual(hashlib.sha256(data).hexdigest(), cert['sha256'])

    def test_missing_stock_release_cannot_silently_shrink_matrix(self):
        with self.assertRaisesRegex(ValueError, 'edk2-202208/radxa-1.2.1'):
            stock_matrix(['edk2-202208/radxa-1.3.1'], self.policy())

    def test_stock_source_cannot_use_a_relabelled_or_uplifted_checkpoint(self):
        entry = {'source_ref': 'source/vendor/radxa/1.3.1/edk2-stable202208',
                 'render': {'base': {'ref': 'source/vendor/radxa/1.3.1/edk2-stable202208'}},
                 'radxa_release': '1.3.1', 'edk2_release': 'edk2-stable202208',
                 'unofficial_delta': False}
        for ref in ('source/vendor/radxa/1.2.1/edk2-stable202208',
                    'source/unofficial/1.3.1/edk2-stable202208',
                    'source/port/radxa/1.3.1/edk2-stable202608'):
            for field in ('source_ref', 'render_base'):
                with self.subTest(ref=ref, field=field):
                    changed = copy.deepcopy(entry)
                    if field == 'source_ref':
                        changed['source_ref'] = ref
                    else:
                        changed['render']['base']['ref'] = ref
                    with self.assertRaisesRegex(ReconstructionError, 'exact vendor source'):
                        validate_stock_entry(changed, '202208', '1.3.1')

    def test_help_distinguishes_maintained_stock_custom_and_legacy(self):
        from build.list_source_targets import render_help
        help_text = render_help(ROOT)
        stock = help_text.split('Maintained stock Radxa targets', 1)[1].split('Primary custom qualification targets:')[0]
        custom, legacy = help_text.split('Primary custom qualification targets:', 1)[1].split(
            'Other provenance-compatible source targets', 1)
        for version in self.policy()['firmware_qualification_policy']['stock_radxa_releases']:
            self.assertIn(f'  edk2-202208/radxa-{version}\n', stock)
            self.assertNotIn(f'  edk2-202208/radxa-{version}\n', legacy)
        self.assertIn('Replay-only vendor targets', stock)
        self.assertIn('  edk2-202208/radxa-1.2.0-1\n', stock.split('Replay-only vendor targets')[1])
        self.assertNotIn('1.2.0-1', custom)
        self.assertEqual(custom.count('/unofficial\n'), 4)
        self.assertNotIn('edk2-202211/radxa-1.3.1/unofficial', custom)
        self.assertIn('edk2-202211/radxa-1.3.1/unofficial', legacy)

    def test_ci_calls_exact_replay_for_each_maintained_version_and_requires_enumeration(self):
        workflow = (ROOT / '.github/workflows/build-branch-ci.yaml').read_text()
        self.assertIn('python3 scripts/ci/firmware_ci_matrix.py --stock', workflow)
        self.assertIn("stock_releases: ${{ needs.replay-matrix.outputs.releases || 'invalid' }}", workflow)
        self.assertEqual(workflow.count('uses: ./.github/workflows/deterministic-replay.yaml'), 1)
        self.assertIn('[[ "${REPLAY_MATRIX_RESULT}" == success ]]', workflow)
        self.assertIn('[[ "${UPSTREAM_REPLAY_RESULT}" == success ]]', workflow)
        replay = (ROOT / '.github/workflows/deterministic-replay.yaml').read_text()
        self.assertIn('release: ${{ fromJSON(needs.resolve-release.outputs.releases) }}', replay)
        self.assertIn('STOCK_RELEASES: ${{ inputs.stock_releases }}', replay)
        self.assertIn('RELEASE_TAG: ${{ matrix.release.tag }}', replay)
        self.assertIn('ASSET_URL: ${{ matrix.release.asset_download_url }}', replay)
        self.assertIn('board:\n          - O6\n          - O6N', replay)


if __name__ == '__main__':
    unittest.main()
