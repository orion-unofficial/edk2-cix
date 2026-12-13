#!/usr/bin/env python3
"""Fail-closed tests for source selection and incomplete STMM qualification."""
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ci import stmm_ci as ci


class StmmCiTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(ci.POLICY.read_text())
        self.case = self.policy['cases'][0]
        self.scratch = ci.ROOT / '.worktrees' / ('session-' + os.environ.get('AGENT_SESSION_ID', 'stmm-ci-test'))
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=self.scratch, prefix='stmm-ci-test-')
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.identity = {'key': self.case['key'], 'source': self.case['candidate'], 'input_state': 'qualified-candidate'}

    def result(self):
        result = ci.new_result(self.policy, self.case['key'], 'candidate', 'preflight')
        receipt = (json.dumps(self.identity, indent=2, sort_keys=True) + '\n').encode()
        result.update(subject=self.identity, status='passed',
                      evidence_sha256={'inputs.json': ci.sha(receipt)})
        result['criteria']['input-validation'] = 'passed'
        return result

    def summary(self, rows):
        for index, row in enumerate(rows):
            folder = self.output / str(index)
            folder.mkdir()
            ci.save(folder / 'inputs.json', self.identity)
            ci.save(folder / 'result.json', row)
        policy = dict(self.policy, cases=[self.case])
        with patch.object(ci, 'subject', return_value=self.identity):
            return ci.aggregate(policy, 'candidate', 'preflight', self.output, {'plan': 'success', 'cases': 'success', 'download': 'success'})

    def test_partial_success_never_qualifies_a_descendant(self):
        result = self.summary([self.result()])
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['qualification'], 'incomplete')
        self.assertIn('minimised-clone-rebuild-replay', result['outstanding'])
        self.assertIn('paired-cuts-189-149-40', result['outstanding'])
        self.assertIn('integrated-unqualified', result['qualification_states'])

    def test_missing_case_fails_instead_of_becoming_a_pass(self):
        self.assertEqual(self.summary([])['status'], 'failed')

    def test_maintained_applicability_retains_every_case_and_never_labels_o6n_as_o6(self):
        expected = {case['key'] for case in self.policy['cases']}
        self.assertEqual(len(expected), 6)
        o6 = ci.stage_applicability(self.policy, 'maintained', 'preflight', 'O6')
        o6n = ci.stage_applicability(self.policy, 'maintained', 'preflight', 'O6N')
        self.assertEqual({row['key'] for row in o6['cases']}, expected)
        self.assertEqual({row['key'] for row in o6n['cases']}, expected)
        self.assertEqual(o6['status'], 'applicable')
        self.assertEqual(o6n['status'], 'blocked')
        self.assertTrue(all(row['board'] == 'O6N' and row['status'] == 'blocked' and row['reason']
                            for row in o6n['cases']))
        result = subprocess.run([sys.executable, str(ci.ROOT / 'scripts/ci/stmm_ci.py'),
                                 'matrix', '--selection', 'maintained', '--board', 'O6N'],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn('board-specific full-image and storage control', result.stderr)

    def test_native_applicability_reports_missing_integration_without_truncating_the_plan(self):
        plan = ci.stage_applicability(self.policy, 'maintained', 'native-compile', 'O6')
        expected = {case['key'] for case in self.policy['cases']
                    if case['maintained']['state'] == 'not-integrated'}
        self.assertTrue(expected)
        self.assertEqual(plan['status'], 'blocked')
        self.assertEqual({row['key'] for row in plan['cases'] if row['status'] == 'blocked'}, expected)
        self.assertEqual(len(plan['cases']), len(self.policy['cases']))

    def test_case_selection_requires_an_available_exact_key(self):
        selected = '202608-radxa-1.3.1'
        self.assertEqual(ci.selected_case_keys(self.policy, 'maintained', selected), [selected])
        primaries = {'202608-radxa-1.2.4', '202608-radxa-1.3.2'}
        self.assertEqual(set(ci.selected_case_keys(self.policy, 'maintained')) - primaries, {
            edk2 + '-radxa-1.3.1' for edk2 in ('202208', '202411', '202502', '202608')})
        for key in primaries:
            self.assertEqual(ci.selected_case_keys(self.policy, 'maintained', key), [key])
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                ci.selected_case_keys(self.policy, 'candidate', key)
        self.assertEqual(len(ci.selected_case_keys(self.policy, 'candidate')), 3)
        for selection, invalid in [('maintained', '202608'), ('maintained', ' '),
                                   ('candidate', '202502-radxa-1.3.1')]:
            with self.subTest(selection=selection, invalid=invalid):
                with self.assertRaisesRegex(ValueError, 'unavailable'):
                    ci.selected_case_keys(self.policy, selection, invalid)

    def test_single_case_summary_requires_that_case_and_preserves_full_matrix(self):
        last = ci.selected_case_keys(self.policy, 'candidate')[-1]
        result = self.result()
        deps = {'plan': 'success', 'cases': 'success', 'download': 'success'}
        with patch.object(ci, 'subject', return_value=self.identity):
            ci.save(self.output / 'inputs.json', self.identity)
            ci.save(self.output / 'result.json', result)
            summary = ci.aggregate(self.policy, 'candidate', 'preflight', self.output, deps,
                                   case_key=self.case['key'])
            self.assertEqual(summary['status'], 'passed')
            self.assertEqual(summary['case'], self.case['key'])
            self.assertEqual(summary['qualification'], 'incomplete')

            wrong_case = ci.aggregate(self.policy, 'candidate', 'preflight', self.output, deps, case_key=last)
            self.assertEqual(wrong_case['status'], 'failed')
            self.assertIn('unexpected or duplicate result: ' + self.case['key'], wrong_case['errors'])

            full = ci.aggregate(self.policy, 'candidate', 'preflight', self.output, deps)
            self.assertEqual(full['status'], 'failed')
            self.assertIn('missing result (failed/cancelled/skipped job): ' + last, full['errors'])

            other = self.output / 'another-job'
            other.mkdir()
            ci.save(other / 'result.json', dict(result, key=last))
            extra = ci.aggregate(self.policy, 'candidate', 'preflight', self.output, deps,
                                 case_key=self.case['key'])
            self.assertEqual(extra['status'], 'failed')
            self.assertIn('unexpected or duplicate result: ' + last, extra['errors'])

    def test_duplicate_case_is_not_hidden_by_last_result(self):
        self.assertEqual(self.summary([self.result(), self.result()])['status'], 'failed')

    def test_stale_identity_and_attempt_are_rejected(self):
        row = self.result()
        row['subject'] = dict(self.identity, source={'commit': '0' * 40})
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_other_run_is_rejected(self):
        row = self.result()
        row['run_id'] = 'different-run'
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_claiming_qualified_after_preflight_is_rejected(self):
        row = self.result()
        row['qualification'] = 'qualified-descendant'
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_passing_status_without_required_stage_evidence_is_rejected(self):
        row = self.result()
        row['criteria']['input-validation'] = 'unverified'
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_blocked_failed_incomplete_and_unverified_are_not_passes(self):
        for status in ('blocked', 'failed', 'incomplete', 'unverified'):
            with self.subTest(status=status):
                row = self.result()
                row['status'] = status
                with patch.object(ci, 'subject', return_value=self.identity):
                    folder = self.output / status
                    folder.mkdir()
                    ci.save(folder / 'result.json', row)
                    result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'preflight',
                                          folder, {'plan': 'success', 'cases': 'success', 'download': 'success'})
                    self.assertEqual(result['status'], 'failed')

    def test_502_does_not_silently_substitute_a_maintained_source(self):
        case = next(c for c in self.policy['cases'] if c['edk2'] == '202502')
        with self.assertRaisesRegex(ValueError, 'no full-source candidate'):
            ci.subject(self.policy, case, 'candidate')

    def test_moved_maintained_ref_is_rejected(self):
        with patch.object(ci, 'object_pin'), patch.object(ci, 'git', return_value='f' * 40):
            with self.assertRaisesRegex(ValueError, 'live source differs'):
                ci.subject(self.policy, self.case, 'maintained')

    def test_archived_source_requires_published_pin_and_live_fast_forward(self):
        case = self.case
        selected = case['maintained']
        live = 'a' * 40
        tree = 'b' * 40
        entry = dict(object_id=live, tree_id=tree)
        archived = self.policy['retained_source_manifest']
        original = dict(ref=selected['ref'], object_id=selected['commit'], tree_id=selected['tree'])

        def respond(*args):
            if args == ('rev-parse', selected['ref']):
                return live
            if args == ('rev-parse', live + '^{tree}'):
                return tree
            if args == ('show', f'{archived}:config/refs-unofficial.json'):
                return json.dumps({'refs': [original]})
            if args == ('merge-base', '--is-ancestor', selected['commit'], live):
                return ''
            self.fail(f'unexpected git command: {args}')

        with patch.object(ci, 'git', side_effect=respond) as mock:
            ci.require_maintained_source(self.policy, case, entry, selected)
            mock.assert_called_with('merge-base', '--is-ancestor', selected['commit'], live)
        with patch.object(ci, 'git', side_effect=[live, tree, '{"refs":[]}']):
            with self.assertRaisesRegex(ValueError, 'historical manifest'):
                ci.require_maintained_source(self.policy, case, entry, selected)
        with patch.object(ci, 'git', side_effect=[
            live, tree, json.dumps({'refs': [original]}), subprocess.CalledProcessError(1, 'git'),
        ]):
            with self.assertRaisesRegex(ValueError, 'absent from the live source ancestry'):
                ci.require_maintained_source(self.policy, case, entry, selected)

    def test_local_id_in_registry_field_cannot_trigger_a_compile(self):
        policy = copy.deepcopy(self.policy)
        policy['compiler_image'] = 'sha256:' + 'a' * 64
        with patch.object(ci.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'immutable OCI'):
                ci.compile_native(policy, self.identity, self.output)
            run.assert_not_called()

    def test_failed_workflow_dependency_stays_failed(self):
        ci.save(self.output / 'result.json', self.result())
        with patch.object(ci, 'subject', return_value=self.identity):
            result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'preflight',
                                  self.output, {'cases': 'failure'})
        self.assertEqual(result['status'], 'failed')

    def test_corrupt_artifact_is_rejected(self):
        row = self.result()
        row['evidence_sha256'] = {'inputs.json': ci.sha(b'original')}
        folder = self.output / '0'
        folder.mkdir()
        (folder / 'inputs.json').write_bytes(b'corrupted')
        ci.save(folder / 'result.json', row)
        with patch.object(ci, 'subject', return_value=self.identity):
            result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'preflight',
                                  self.output, {'plan': 'success', 'cases': 'success', 'download': 'success'})
        self.assertEqual(result['status'], 'failed')

    def test_malformed_result_is_reported_as_failure(self):
        (self.output / 'result.json').write_text('{invalid json')
        result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'preflight',
                              self.output, {'plan': 'success', 'cases': 'success', 'download': 'success'})
        self.assertEqual(result['status'], 'failed')

    def test_missing_input_receipt_cannot_pass(self):
        row = self.result()
        row['evidence_sha256'] = {}
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_unevaluated_criteria_cannot_claim_success(self):
        row = self.result()
        row['criteria']['cold-persistence'] = 'passed'
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_missing_workflow_dependencies_cannot_pass(self):
        ci.save(self.output / 'inputs.json', self.identity)
        ci.save(self.output / 'result.json', self.result())
        with patch.object(ci, 'subject', return_value=self.identity):
            result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'preflight',
                                  self.output, {'cases': 'success'})
        self.assertEqual(result['status'], 'failed')

    def test_non_scalar_status_fails_closed(self):
        row = self.result()
        row['status'] = []
        self.assertEqual(self.summary([row])['status'], 'failed')

    def test_manifest_cannot_silently_weaken_acceptance(self):
        for field, value in [('required_criteria', ['input-validation']),
                             ('blocked_criteria', []), ('minimum_disk_gib', 0),
                             ('cases', []), ('cases', [self.case, self.case])]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    ci.validate_policy(dict(self.policy, **{field: value}))

    def test_preflight_with_only_publication_adapter_files(self):
        # Model a clean publication lacking every native WIP module.
        scripts = self.output / 'scripts'
        scripts.mkdir()
        for folder, names in (('ci', ci.HELPERS), ('tests', ci.TESTS)):
            (scripts / folder).mkdir()
            for name in names:
                (scripts / folder / name).write_bytes(b'published adapter')
        config = self.output / 'config'
        config.mkdir()
        entry = dict(self.case['maintained'], object_id=self.case['maintained']['commit'],
                     tree_id=self.case['maintained']['tree'], edk2_base='edk2-stable' + self.case['edk2'],
                     radxa_release=self.case['radxa'])
        ci.save(config / 'refs-unofficial.json', {'refs': [entry]})
        components = [dict(pin, object_id=pin['commit'], tree_id=pin['tree'])
                      for pin in self.policy['components']['maintained'].values()]
        ci.save(config / 'refs-cix.json', {'refs': components})
        policy_path = config / 'stmm-ci.json'
        ci.save(policy_path, self.policy)
        refs = {pin['ref']: pin['commit'] for pin in self.policy['components']['maintained'].values()}
        refs[self.case['maintained']['ref']] = self.case['maintained']['commit']

        def resolve(*args):
            if args[0] == 'show':
                return json.dumps({'refs': [entry]})
            if args[0] == 'merge-base':
                return ''
            if args[-1] == entry['object_id'] + '^{tree}':
                return entry['tree_id']
            return refs.get(args[-1], 'a' * 40)

        with patch.object(ci, 'ROOT', self.output), patch.object(ci, 'POLICY', policy_path):
            with patch.object(ci, 'object_pin'), patch.object(ci, 'git', side_effect=resolve):
                result = ci.subject(self.policy, self.case, 'maintained')
                with patch.object(ci, 'compile_native') as compiler, patch('builtins.print'):
                    status = ci.run_case(self.policy, self.case['key'], 'maintained', 'preflight',
                                         self.output / 'preflight')
                compiler.assert_not_called()
                self.assertEqual(status, 0)
                components[0]['tree_id'] = '0' * 40
                ci.save(config / 'refs-cix.json', {'refs': components})
                with self.assertRaisesRegex(ValueError, 'component manifest mismatch'):
                    ci.subject(self.policy, self.case, 'maintained')
        self.assertEqual(set(result['helpers']), {'stmm_ci.py', 'stmm_release_inputs.py'})
        self.assertEqual(set(result['test_suite']), {'test_stmm_ci.py'})

    def test_native_identity_covers_every_required_test(self):
        # Hashing native inputs is explicit and only requested for this stage.
        with patch.object(ci, 'object_pin'), patch.object(ci, 'git', return_value='a' * 40), patch.object(
                ci, 'file_hashes', side_effect=lambda names: {name: 'a' * 64 for name in names}):
            result = ci.subject(self.policy, self.case, 'candidate', 'native-compile')
        self.assertEqual(set(result['test_suite']), set(ci.TESTS + ci.NATIVE_TESTS))
        self.assertEqual(set(result['helpers']), set(ci.HELPERS + ci.NATIVE_HELPERS))

    def test_not_integrated_source_blocks_native_compilation(self):
        identity = dict(self.identity, input_state='not-integrated')
        with patch.object(ci, 'subject', return_value=identity), patch.object(ci, 'compile_native') as compiler:
            with patch('builtins.print'):
                status = ci.run_case(self.policy, self.case['key'], 'maintained', 'native-compile',
                                     self.output / 'blocked-native')
        self.assertEqual(status, 1)
        compiler.assert_not_called()
        result = json.loads((self.output / 'blocked-native/result.json').read_text())
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['qualification'], 'incomplete')

    def test_native_stage_requires_complete_build_evidence(self):
        row = self.result()
        row['stage'] = 'native-compile'
        row['criteria']['native-compile'] = 'passed'
        ci.save(self.output / 'inputs.json', self.identity)
        ci.save(self.output / 'result.json', row)
        with patch.object(ci, 'subject', return_value=self.identity):
            result = ci.aggregate(dict(self.policy, cases=[self.case]), 'candidate', 'native-compile',
                                  self.output, {'plan': 'success', 'cases': 'success', 'download': 'success'})
        self.assertEqual(result['status'], 'failed')

    def test_candidate_cannot_claim_descendant_state(self):
        case = copy.deepcopy(self.case)
        case['candidate']['state'] = 'qualified-descendant'
        with self.assertRaisesRegex(ValueError, 'invalid state'):
            ci.subject(self.policy, case, 'candidate')

    def test_failed_preflight_writes_a_result_without_building(self):
        output = self.output / 'attempt'
        with patch.object(ci, 'subject', side_effect=ValueError('missing inputs')):
            with patch.object(ci, 'compile_native') as compile_native:
                with patch('builtins.print'):
                    status = ci.run_case(self.policy, self.case['key'], 'candidate', 'preflight', output)
        compile_native.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(json.loads((output / 'result.json').read_text())['status'], 'blocked')
        with self.assertRaises(FileExistsError):
            ci.run_case(self.policy, self.case['key'], 'candidate', 'preflight', output)


class CompilerImageTests(unittest.TestCase):
    def setUp(self):
        from ci import stmm_compiler

        self.compiler = stmm_compiler
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.output = Path(scratch.name)
        self.policy = json.loads(ci.POLICY.read_text())
        self.local = self.policy['local_compiler']
        self.id = self.local['retained_image_ids'][0]
        self.probe = b'checked toolchain output\n'
        self.local['probe_output_sha256'] = ci.sha(self.probe)
        config = {'Cmd': ['bash']}
        self.local['retained_docker_config_sha256'] = self.compiler.docker_config_sha256(config)
        self.inspection = {'Id': self.id, 'Architecture': 'amd64', 'Os': 'linux', 'RepoDigests': [], 'Config': config,
                           'RootFS': {'Layers': self.local['retained_diff_ids']}}

    def docker(self, argv, **kwargs):
        if argv[1] == 'run':
            kwargs['stdout'].write(self.probe)
        if argv[1:3] == ['buildx', 'build']:
            (kwargs['cwd'] / 'compiler-iid.txt').write_text(self.id + '\n')

    def prepare(self, **options):
        with patch.object(self.compiler.subprocess, 'run', side_effect=self.docker) as run:
            with patch.object(self.compiler.subprocess, 'check_output',
                              return_value=json.dumps([self.inspection]).encode()):
                image = self.compiler.prepare(ci.ROOT, self.policy, self.output, **options)
        return image, [item.args[0] for item in run.call_args_list]

    def test_retained_image_is_probed_without_pull_or_build(self):
        image, commands = self.prepare(retained=self.id)
        self.assertEqual(image['mode'], 'retained')
        self.assertEqual(image['id'], self.id)
        self.assertEqual(image['probe_sha256'], ci.sha(self.probe))
        self.assertEqual([cmd[1] for cmd in commands], ['version', 'run'])
        self.assertIn('--pull', commands[-1])
        self.assertIn('never', commands[-1])
        self.assertIn('none', commands[-1])
        self.assertIn(self.id, commands[-1])

    def test_changed_layer_and_unreviewed_id_are_blocked_before_probe(self):
        self.inspection['RootFS'] = {'Layers': ['sha256:' + '0' * 64]}
        with patch.object(self.compiler.subprocess, 'run') as run:
            with patch.object(self.compiler.subprocess, 'check_output',
                              return_value=json.dumps([self.inspection]).encode()):
                with self.assertRaisesRegex(ValueError, 'reviewed image'):
                    self.compiler.prepare(ci.ROOT, self.policy, self.output, retained=self.id)
                with self.assertRaisesRegex(ValueError, 'reviewed immutable image ID'):
                    self.compiler.prepare(ci.ROOT, self.policy, self.output, retained='sha256:' + '0' * 64)
        self.assertEqual([item.args[0][1] for item in run.call_args_list], ['version'])

    def test_ambiguous_local_inputs_are_rejected_before_docker(self):
        with patch.object(self.compiler.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'choose one'):
                self.compiler.prepare(ci.ROOT, self.policy, self.output, build=True, retained=self.id)
        run.assert_not_called()

    def test_retained_image_requires_reviewed_docker_config(self):
        self.inspection['Config'] = {'Entrypoint': ['/other']}
        with patch.object(self.compiler.subprocess, 'run') as run:
            with patch.object(self.compiler.subprocess, 'check_output',
                              return_value=json.dumps([self.inspection]).encode()):
                with self.assertRaisesRegex(ValueError, 'reviewed image'):
                    self.compiler.prepare(ci.ROOT, self.policy, self.output, retained=self.id)
        self.assertEqual([item.args[0][1] for item in run.call_args_list], ['version'])

    def test_wrong_probe_or_recipe_cannot_pass(self):
        expected = self.local['recipe_sha256']
        self.local['recipe_sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'recipe or probe differs'):
            self.prepare(retained=self.id)
        self.local['recipe_sha256'] = expected
        self.local['probe_output_sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'toolchain probe differs'):
            self.prepare(retained=self.id)

    def test_built_image_is_bound_to_build_id_and_toolchain_probe(self):
        self.id = 'sha256:' + 'e' * 64
        self.inspection['Id'] = self.id
        image, commands = self.prepare(build=True)
        self.assertEqual(image['mode'], 'build')
        self.assertEqual(image['id'], self.id)
        build = next(cmd for cmd in commands if cmd[1:3] == ['buildx', 'build'])
        self.assertIn('--no-cache', build)
        self.assertIn('linux/amd64', build)
        self.assertIn('compiler-iid.txt', build)
        self.assertEqual(self.id, (self.output / 'compiler-iid.txt').read_text().strip())

    def test_registry_path_still_pulls_exact_digest_and_requires_amd64(self):
        registry = 'example.com/repo@sha256:' + 'e' * 64
        self.policy['compiler_image'] = registry
        self.inspection['RepoDigests'] = [registry]
        image, commands = self.prepare()
        self.assertEqual(image['mode'], 'registry')
        self.assertEqual(commands, [['docker', 'pull', '--platform', 'linux/amd64', registry]])
        self.inspection['Architecture'] = 'arm64'
        with self.assertRaisesRegex(ValueError, 'Linux amd64'):
            self.prepare()

    def test_native_case_compiles_with_the_verified_local_id(self):
        case = next(row for row in self.policy['cases'] if row['edk2'] == '202608')
        identity = {
            'input_state': 'integrated-unqualified', 'edk2': '202608', 'radxa': '1.3.1',
            'source': case['maintained'],
            'dependencies': {'edk2': 'a' * 40, 'platform': 'b' * 40, 'crypto_header': 'c' * 40},
        }
        output = self.output / 'native-attempt'

        def compile_case(repo, selected, directory, image, jobs, platform):
            self.assertEqual(image, self.id)
            self.assertEqual(platform, 'linux/amd64')
            self.assertEqual(selected['firmware_commit'], case['maintained']['commit'])
            self.assertEqual(jobs, 2)
            fd = bytes(2 * 1024 * 1024)
            (directory / 'BL32_AP_MM.fd').write_bytes(fd)
            (directory / 'compiler.txt').write_text('gcc fixture\n')
            ci.save(directory / 'profile.json', {'toolchain': 'GCC'})
            return {'status': 'built-not-qualified', 'fd_sha256': ci.sha(fd),
                    'compiler': 'gcc fixture\n', 'profile': {'toolchain': 'GCC'}}

        read_text = Path.read_text

        def meminfo(path, *args, **kwargs):
            if path == Path('/proc/meminfo'):
                return 'MemAvailable: 8388608 kB\n'
            return read_text(path, *args, **kwargs)

        with patch.object(ci, 'subject', return_value=identity), patch('builtins.print'), patch.object(
                Path, 'read_text', meminfo), patch.object(ci.shutil, 'disk_usage') as disk, patch.object(
                self.compiler.subprocess, 'run', side_effect=self.docker), patch.object(
                self.compiler.subprocess, 'check_output', return_value=json.dumps([self.inspection]).encode()), patch(
                'ci.qualify_stmm_releases.compile_case', side_effect=compile_case):
            disk.return_value.free = 32 * 1024 ** 3
            self.assertEqual(ci.run_case(self.policy, case['key'], 'maintained', 'native-compile', output,
                                         local_compiler_image=self.id), 0)
        result = json.loads((output / 'result.json').read_text())
        self.assertEqual(result['criteria']['native-compile'], 'passed')
        self.assertEqual(result['qualification'], 'incomplete')

    def test_native_output_binds_the_firmware_and_vendor_service_releases(self):
        native = self.output / 'native'
        native.mkdir()
        fd = bytes(2 * 1024 * 1024)
        (native / 'BL32_AP_MM.fd').write_bytes(fd)
        (native / 'compiler.txt').write_text('gcc fixture')
        binding = {'vendor_service_release': '1.3.1', 'vendor_fd_sha256': 'a' * 64}
        identity = {'radxa': '1.3.2', 'dependencies': {'vendor_service': binding}}
        profile = {'radxa_release': '1.3.2', 'vendor_service': binding}
        build = {'status': 'built-not-qualified', 'fd_sha256': ci.sha(fd), 'profile': profile,
                 'compiler': 'gcc fixture', 'vendor': {'radxa_release': '1.3.1', 'source_fd_sha256': 'a' * 64}}
        ci.save(native / 'profile.json', profile)
        ci.validate_native_output(self.output, build, identity)
        build['vendor']['radxa_release'] = '1.3.2'
        with self.assertRaisesRegex(ValueError, 'native vendor service'):
            ci.validate_native_output(self.output, build, identity)

    def test_summary_rejects_rehashed_but_wrong_local_compiler_probe(self):
        image, _ = self.prepare(retained=self.id)
        case = self.policy['cases'][0]
        self.policy['cases'] = [case]
        identity = {'source': case['candidate']}
        row = ci.new_result(self.policy, case['key'], 'candidate', 'native-compile')
        row.update(subject=identity, status='passed')
        row['criteria'].update({'input-validation': 'passed', 'native-compile': 'passed'})
        ci.save(self.output / 'inputs.json', identity)
        ci.save(self.output / 'image.json', image)
        ci.save(self.output / 'debug-sha256.json', {})
        native = self.output / 'native'
        native.mkdir()
        fd = bytes(2 * 1024 * 1024)
        (native / 'BL32_AP_MM.fd').write_bytes(fd)
        (native / 'compiler.txt').write_text('gcc fixture\n')
        (native / 'build.log').write_text('build fixture\n')
        ci.save(native / 'profile.json', {'toolchain': 'GCC'})
        row['build'] = {'status': 'built-not-qualified', 'fd_sha256': ci.sha(fd),
                        'compiler': 'gcc fixture\n', 'profile': {'toolchain': 'GCC'}}

        def summary():
            row['evidence_sha256'] = {path.relative_to(self.output).as_posix(): ci.sha(path.read_bytes())
                                      for path in self.output.rglob('*') if path.is_file()
                                      and path.name != 'result.json'}
            ci.save(self.output / 'result.json', row)
            with patch.object(ci, 'subject', return_value=identity), patch.dict(os.environ, {'GITHUB_ACTIONS': 'false'}):
                return ci.aggregate(self.policy, 'candidate', 'native-compile', self.output,
                                    {'plan': 'success', 'cases': 'success', 'download': 'success'})

        self.assertEqual('passed', summary()['status'])
        (native / 'BL32_AP_MM.fd').write_bytes(b'wrong fd')
        self.assertEqual('failed', summary()['status'])
        (native / 'BL32_AP_MM.fd').write_bytes(fd)
        (native / 'compiler.txt').write_text('different gcc\n')
        self.assertEqual('failed', summary()['status'])
        (native / 'compiler.txt').write_text('gcc fixture\n')
        (self.output / 'compiler-probe.txt').write_bytes(b'different tools')
        self.assertEqual('failed', summary()['status'])


class NativeWorkflowTests(unittest.TestCase):
    def setUp(self):
        workflow = (ci.ROOT / '.github/workflows/stmm-release-matched.yaml').read_text()
        cases = workflow.split('\n  cases:\n', 1)[1].split('\n  summary:\n', 1)[0]
        self.steps = re.split(r'^      - ', cases, flags=re.M)[1:]
        self.fetch = next(i for i, step in enumerate(self.steps) if 'name: Fetch required source refs' in step)
        self.setup = next(i for i, step in enumerate(self.steps) if 'name: Check exact harness' in step)
        self.gate = next(i for i, step in enumerate(self.steps) if 'name: Native preparation regressions' in step)
        self.compile = next(i for i, step in enumerate(self.steps) if 'name: Validate inputs or compile' in step)

    @staticmethod
    def script(step):
        value = step.split('        run: |\n', 1)[1]
        return '\n'.join(line[10:] for line in value.splitlines()) + '\n'

    def test_native_tests_follow_fetch_identity_and_scratch_setup(self):
        self.assertLess(self.fetch, self.setup)
        self.assertLess(self.setup, self.gate)
        self.assertLess(self.gate, self.compile)
        setup = self.steps[self.setup]
        for guard in ('${WORKFLOW_SHA}', '$(git rev-parse HEAD)', '${REQUESTED_SHA}',
                      'TMPDIR TMP TEMP EDK2_CIX_TMP_ROOT'):
            self.assertIn(guard, setup)
        gate = self.steps[self.gate]
        self.assertIn("if: ${{ inputs.stage == 'native-compile' }}", gate)
        self.assertNotIn('continue-on-error', gate)
        self.assertNotIn('if:', self.steps[self.compile])
        self.assertNotIn('continue-on-error', self.steps[self.compile])
        executed = re.findall(r'-p (test_\w+\.py)', self.script(gate))
        self.assertEqual(executed, list(ci.NATIVE_TESTS))
        self.assertEqual(set(executed), {'test_stmm_release_platform.py', 'test_stmm_release_port.py',
                                         'test_stmm_vendor_control.py'})

    def test_failure_in_any_native_suite_stops_before_compilation(self):
        # Execute the actual workflow shell blocks with a Python command stub:
        # no compiler, Docker, source import or native suite runs in this test.
        for failure in (*ci.NATIVE_TESTS, ''):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(prefix='stmm-gate-') as temporary:
                root = Path(temporary)
                stub = root / 'python3'
                stub.write_text('#!' + sys.executable + '\n'
                                'import os, sys\n'
                                'from pathlib import Path\n'
                                'name = sys.argv[-1] if "unittest" in sys.argv else "compile"\n'
                                'with Path(os.environ["STMM_TEST_LOG"]).open("a") as log:\n'
                                '    log.write(name + "\\n")\n'
                                'if name == "compile" and "--build-compiler" not in sys.argv:\n'
                                '    sys.exit(10)\n'
                                'sys.exit(9 if name == os.environ["STMM_FAIL_TEST"] else 0)\n')
                stub.chmod(0o755)
                jq = root / 'jq'
                jq.write_text('#!/bin/sh\ntest "$*" = "-e .compiler_image == null config/stmm-ci.json"\n')
                jq.chmod(0o755)
                log = root / 'calls'
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'],
                           STMM_TEST_LOG=str(log), STMM_FAIL_TEST=failure, STMM_ROOT=str(root),
                           CASE_KEY='test', SELECTION='candidate', STAGE='native-compile', BOARD='O6')
                script = self.script(self.steps[self.gate]) + self.script(self.steps[self.compile])
                result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=10)
                calls = log.read_text().splitlines()
                if failure:
                    self.assertEqual(result.returncode, 9, result.stderr)
                    self.assertEqual(calls, list(ci.NATIVE_TESTS[:ci.NATIVE_TESTS.index(failure) + 1]))
                    self.assertNotIn('compile', calls)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(calls, list(ci.NATIVE_TESTS) + ['compile'])

    def test_preflight_plan_has_no_native_test_or_tool_dependency(self):
        workflow = (ci.ROOT / '.github/workflows/stmm-release-matched.yaml').read_text()
        plan = workflow.split('\n  plan:\n', 1)[1].split('\n  cases:\n', 1)[0]
        self.assertIn('-p test_stmm_ci.py', plan)
        for name in ci.NATIVE_HELPERS + ci.NATIVE_TESTS:
            self.assertNotIn(name, plan)
        self.assertNotIn('docker', plan)


if __name__ == '__main__':
    unittest.main()
