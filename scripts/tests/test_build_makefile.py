#!/usr/bin/env python3

from pathlib import Path
import hashlib
import json
import os
import shlex
import sys
import tempfile

from reconstruction_common import unofficial_firmware_refs, show_file
import subprocess
import unittest

from tests.test_buildbox_runtime import fake_buildbox_engine
from ci.record_rolling_replay_comparison import PAYLOADS, compare, identity as payload_identity
from tests.test_render_release_branch import CUSTOM_TARGET, UPSTREAM_TARGET, fixture_source_state, rendering_fixture


REPO_ROOT = Path(__file__).resolve().parents[2]


class BuildMakefileTests(unittest.TestCase):
    def run_rendered_fixture(self, repo, target, verbose, *, exit_code=0, engine=None, options=()):
        # Keep public Make orchestration and the real renderer/preparer. Stub
        # firmware validation and installation, which require real signed inputs.
        dispatcher = repo / ".cache" / "fixture-python.py"
        dispatcher.parent.mkdir(exist_ok=True)
        dispatcher.write_text("""import os, pathlib, sys
script = sys.argv[1]
name = pathlib.Path(script).name
if script == '-c' or name in {'render_release_branch.py', 'prepare_release_worktree.py', 'record_rolling_replay_comparison.py'} or (
        name == 'mirror_build_outputs.py' and os.environ.get('FIXTURE_REAL_MIRROR') == '1'):
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
if pathlib.Path(script).name == 'validate_build_variables.py':
    sys.exit(0)
assert pathlib.Path(script).name in {'validate_bootloader1.py', 'validate_firmware_chain.py', 'mirror_build_outputs.py', 'install_release_payload.py'}, script
worktree = pathlib.Path(sys.argv[sys.argv.index('--worktree') + 1])
assert worktree.is_dir() and (worktree / 'VERSION').read_text() == '1.3.1\\n', repr(str(worktree))
if pathlib.Path(script).name == 'install_release_payload.py':
    pathlib.Path(os.environ['FIXTURE_INSTALL_RECEIPT']).write_text(str(worktree) + '\\n')
print('fixture helper: ' + script, file=sys.stderr)
""")
        env = os.environ.copy()
        env.update(EDK2_CIX_TMP_ROOT=str(repo / ".worktrees" / "scratch"),
                   EDK2_CIX_WORKTREE_NAMESPACE="", FIXTURE_RESULT=str(repo / ".cache/delegated"),
                   FIXTURE_CACHE_ARGS=str(repo / ".cache/cache-args"),
                   FIXTURE_INSTALL_RECEIPT=str(repo / ".cache/install-intercepted"))
        runner = repo / "scripts/run_in_buildbox.sh"
        if engine is None:
            runner = repo / ".cache/buildbox-runner.sh"
            runner.write_text('#!/bin/bash\n[ "$1" != --check-workspace ] || exit 0\nexec "$1" -C "$EDK2_CIX_FIRMWARE_ROOT" "${@:2}"\n')
            runner.chmod(0o755)
            if target in ("deterministic-replay", "rolling-bookworm-replay"):
                env["EDK2_CIX_CONTAINER_RUNTIME"] = str(fake_buildbox_engine(repo / ".cache"))
        else:
            env.update(EDK2_CIX_CONTAINER_RUNTIME=str(engine), FIXTURE_REAL_MIRROR="1")
        certs = repo / ".cache/certs"
        certs.mkdir(exist_ok=True)
        for name in ("trusted_key_no.crt", "nt_fw_cert.crt", "nt_fw_key.crt"):
            (certs / name).write_text("fixture certificate\n")
        return subprocess.run(
            ["make", "--no-print-directory", target, f"V={verbose}", "FIRST_OUTPUT_PROBE=0",
             f"PYTHON={shlex.join([sys.executable, str(dispatcher)])}",
             f"RELEASE={CUSTOM_TARGET}", f"REPLAY_SOURCE_TARGET={UPSTREAM_TARGET}",
             "REPLAY_DOWNLOAD=0", "REPLAY_INPUT=", "REPLAY_VERSION=1.3.1", f"FIXTURE_EXIT={exit_code}",
             f"BUILDBOX_RUNNER={runner}", f"SIGNING_CERT_SOURCE_DIR={certs}", f"INSTALL_ROOT={repo / '.cache/never-install'}", *options],
            cwd=repo, env=env, capture_output=True, text=True,
        )

    def test_public_make_render_capture_paths_at_both_verbosity_levels(self):
        goals = {"build": "firmware-build", "build-all": "build-all",
                 "zip": "zip", "targz": "targz",
                 "buildbox-firmware-build": "firmware-build",
                 "buildbox-firmware-stage": "firmware-stage",
                 "install": "firmware-stage", "deterministic-replay": "deterministic-replay"}
        for verbose in ("0", "1"):
            for target, delegated_goal in goals.items():
                with self.subTest(target=target, verbose=verbose), rendering_fixture() as repo:
                    before = fixture_source_state(repo)
                    result = self.run_rendered_fixture(repo, target, verbose)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = (repo / ".cache/delegated").read_text().splitlines()
                    worktree = Path(lines[0])
                    self.assertTrue(worktree.is_dir())
                    self.assertEqual(lines[1:3], [delegated_goal, verbose])
                    stage = "upstream" if target == "deterministic-replay" else "custom"
                    self.assertIn(f"release_{stage}_edk2-202208_radxa-1.3.1", worktree.name)
                    self.assertIn("fixture delegate stderr", result.stderr)
                    if stage == "custom":
                        self.assertTrue((worktree / lines[3] / "nt_fw_cert.crt").is_file())
                    if target == "install":
                        self.assertEqual((repo / ".cache/install-intercepted").read_text(), str(worktree) + "\n")
                        self.assertFalse((repo / ".cache/never-install").exists())
                    if verbose == "1":
                        self.assertIn("rm '", result.stderr)
                    self.assertEqual(fixture_source_state(repo), before)

    def test_make_preserves_delegated_failure_diagnostics(self):
        for verbose in ("0", "1"):
            for target in ("build", "install", "deterministic-replay"):
                with self.subTest(target=target, verbose=verbose), rendering_fixture() as repo:
                    before = fixture_source_state(repo)
                    result = self.run_rendered_fixture(repo, target, verbose, exit_code=37)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Error 37", result.stderr)
                    self.assertIn("fixture delegate stderr", result.stderr)
                    self.assertNotIn("fixture helper: scripts/build/mirror_build_outputs.py", result.stderr)
                    self.assertFalse((repo / ".cache/install-intercepted").exists())
                    self.assertFalse((repo / ".cache/never-install").exists())
                    self.assertEqual(fixture_source_state(repo), before)

    def test_make_stops_before_delegation_on_render_failure(self):
        for verbose in ("0", "1"):
            for target in ("build", "deterministic-replay"):
                with self.subTest(target=target, verbose=verbose), rendering_fixture() as repo:
                    before = fixture_source_state(repo)
                    hook = repo / ".git/hooks/pre-commit"
                    hook.write_text("#!/bin/sh\necho fixture-render-failure >&2\nexit 1\n")
                    hook.chmod(0o755)
                    result = self.run_rendered_fixture(repo, target, verbose)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("fixture-render-failure", result.stderr)
                    self.assertFalse((repo / ".cache/delegated").exists())
                    self.assertEqual(fixture_source_state(repo), before)

    def test_qualification_build_binds_the_actual_render_and_rejects_reused_outputs(self):
        with rendering_fixture() as repo:
            engine = fake_buildbox_engine(repo / '.cache')
            options = ('CI_FIRMWARE_EVIDENCE=1', 'FIRMWARE_BOARD=O6', 'FIRMWARE_TARGET=RELEASE',
                       'FIRMWARE_DISTRO=trixie', 'ARTEFACT_MODE=custom')
            run = self.run_rendered_fixture(repo, 'build', '0', engine=engine, options=options)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            proof, = (repo / 'dist/build').rglob('firmware-build-source.json')
            row = json.loads(proof.read_text())
            self.assertEqual(row['release'], CUSTOM_TARGET)
            self.assertEqual(row['image_sha256'], hashlib.sha256((proof.parent / 'cix_flash_all.bin').read_bytes()).hexdigest())
            self.assertNotEqual(row['harness_commit'], row['render_commit'])
            retry = self.run_rendered_fixture(repo, 'build', '0', engine=engine, options=options)
            self.assertNotEqual(retry.returncode, 0)
            self.assertIn('CI firmware requires a', retry.stderr)

    def test_public_build_modes_share_the_source_buildbox_and_mirror_separately(self):
        with rendering_fixture() as repo:
            before = fixture_source_state(repo)
            cache = (repo / '.cache/cache with spaces').resolve()
            engine = fake_buildbox_engine(repo / '.cache')
            cases = (('custom', 'false', 'custom'), ('custom', 'TRUE', 'custom+fixes'),
                     ('upstream', 'false', 'upstream'))
            for mode, fixes, directory in cases:
                with self.subTest(mode=mode, fixes=fixes):
                    result = self.run_rendered_fixture(
                        repo, 'build', '0', engine=engine,
                        options=(f'FIRMWARE_CACHE_ROOT={cache}', f'ARTEFACT_MODE={mode}',
                                 f'ENABLE_FIRMWARE_FIXES={fixes}', 'FIRMWARE_BOARD=O6N',
                                 'FIRMWARE_DISTRO=trixie', 'BUILDBOX_PLATFORM=linux/arm64'))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    image, = (repo / 'dist/build').rglob(f'{directory}/O6N/RELEASE_GCC/cix_flash_all.bin')
                    self.assertEqual(image.read_text(), f'{mode}/{fixes}')
            source_cache = cache / 'buildbox-source'
            identity = (source_cache / 'buildbox-name').read_text().strip()
            state = json.loads(engine.with_name('containers.json').read_text())
            mounts = state[identity]['mounts']
            self.assertEqual(mounts['/hosttmp'], [str(source_cache), True])
            self.assertEqual(mounts['/hostcache'], [str(cache), True])
            self.assertEqual(mounts['/build-infra'], [str(repo.resolve()), False])
            self.assertEqual((source_cache / 'ccache/fixture-compiles').read_text(), '3')
            self.assertTrue((source_cache / 'locks/repo-build.lock').is_file())
            self.assertFalse((cache / 'buildbox-replay').exists())
            commands = [json.loads(line) for line in engine.with_name('engine.jsonl').read_text().splitlines()]
            self.assertEqual(sum(cmd[0] == 'run' for cmd in commands), 1, commands)
            workspace = next(Path(src) for dest, (src, _) in mounts.items() if dest.startswith('/workspaces/'))
            self.assertFalse(cache.is_relative_to(workspace))
            for mode, fixes, directory in cases:
                image, = (repo / 'dist/build').rglob(f'{directory}/O6N/RELEASE_GCC/cix_flash_all.bin')
                self.assertEqual(image.read_text(), f'{mode}/{fixes}')
            subprocess.run(['git', '-C', str(workspace), 'diff', '--exit-code', 'HEAD', '--',
                            'Makefile', 'src/Makefile', '.github/local/Makefile.local', 'scripts'],
                           check=True)
            self.assertEqual(fixture_source_state(repo), before)

    def test_public_replay_delegates_external_host_and_container_cache_paths(self):
        with rendering_fixture() as repo:
            cache = (repo / '.cache/cache with spaces').resolve()
            names = ('buildbox-source', 'buildbox-native', 'buildbox')
            for name in names:
                (cache / name).mkdir(parents=True)
                (cache / name / 'buildbox-name').write_text(f'{name}-fixture\n')
            result = self.run_rendered_fixture(repo, 'deterministic-replay', '0',
                                               options=(f'FIRMWARE_CACHE_ROOT={cache}', 'BUILDBOX_PLATFORM=linux/amd64'))
            self.assertEqual(result.returncode, 0, result.stderr)
            replay = cache / 'buildbox-replay'
            fields = (repo / '.cache/cache-args').read_text().splitlines()
            self.assertEqual(fields, [
                str(replay / 'fiptool/.buildbox-distro'), str(cache / 'build-validation'),
                str(replay / 'tmp'), str(replay / 'replay/O6-1.3.1'), str(replay),
                '/hosttmp/ccache', '/hosttmp/ccache-toolchain', str(replay / 'buildbox-name'), '',
                'edk2-cix-replay-bookworm:20260406-amd64', '',
            ])
            self.assertNotIn('fixture standalone image preparation', result.stderr)
            commands = [json.loads(line) for line in (repo / '.cache/engine.jsonl').read_text().splitlines()]
            build, = [cmd for cmd in commands if cmd[0] == 'build']
            self.assertIn('REPLAY_HOST_ARCH=amd64', build)
            self.assertIn('SNAPSHOT_TIMESTAMP=20260406T235959Z', build)
            self.assertEqual(Path(build[-1]), (repo / 'containers/replay-bookworm').resolve())
            self.assertTrue((replay / 'locks/repo-build.lock').is_file())
            for name in names:
                self.assertEqual((cache / name / 'buildbox-name').read_text(), f'{name}-fixture\n')

    def test_rolling_replay_uses_its_own_worktree_and_provenance(self):
        with rendering_fixture() as repo:
            cache = (repo / '.cache/cache with spaces').resolve()
            package = repo / '.cache/fixture-package.deb'
            package.parent.mkdir()
            package.write_bytes(b'fixture vendor release')
            pinned = self.run_rendered_fixture(repo, 'deterministic-replay', '0',
                                               options=(f'FIRMWARE_CACHE_ROOT={cache}', 'BUILDBOX_PLATFORM=linux/amd64'))
            self.assertEqual(pinned.returncode, 0, pinned.stderr)
            pinned_worktree = (repo / '.cache/delegated').read_text().splitlines()[0]
            result = self.run_rendered_fixture(repo, 'rolling-bookworm-replay', '0', exit_code=37,
                                               options=(f'FIRMWARE_CACHE_ROOT={cache}', 'BUILDBOX_PLATFORM=linux/arm64',
                                                        f'REPLAY_INPUT={package}'))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Error 37', result.stderr)
            self.assertNotIn('fixture standalone image preparation', result.stderr)
            self.assertNotIn('fixture helper: scripts/build/mirror_build_outputs.py', result.stderr)
            worktree = (repo / '.cache/delegated').read_text().splitlines()[0]
            self.assertNotEqual(worktree, pinned_worktree)
            self.assertIn('/rolling-bookworm/', worktree)
            replay = cache / 'buildbox-replay-rolling-bookworm'
            identity = 'sha256:' + 'b' * 64
            report, = (replay / 'build-validation').glob('O6-1.3.1.*/environment.txt')
            evidence = report.read_text()
            base = 'mcr.microsoft.com/devcontainers/base'
            self.assertIn('base=' + base + '@sha256:' + 'a' * 64, evidence)
            self.assertIn('image_id=' + identity, evidence)
            self.assertIn('fixture tool identities', evidence)
            self.assertIn('replay_exit=2', evidence)  # GNU Make preserves failure as its own exit status.
            fields = (repo / '.cache/cache-args').read_text().splitlines()
            self.assertEqual(fields[1], str(report.parent))
            self.assertEqual(fields[3], str(report.parent / 'replay'))
            self.assertEqual(fields[4], str(replay))
            self.assertEqual(fields[-2:], [identity, 'firmware'])
            self.assertTrue((cache / 'buildbox-replay/locks/repo-build.lock').is_file())
            self.assertTrue((replay / 'locks/repo-build.lock').is_file())
            commands = [json.loads(line) for line in (repo / '.cache/engine.jsonl').read_text().splitlines()]
            self.assertIn(['pull', '--platform', 'linux/arm64', base + ':bookworm'], commands)
            build, = [cmd for cmd in commands if cmd[0] == 'build' and '--no-cache' in cmd]
            self.assertIn('BASE_IMAGE=' + base + '@sha256:' + 'a' * 64, build)
            self.assertIn('REPLAY_HOST_ARCH=arm64', build)
            self.assertIn('edk2-cix-replay-rolling-bookworm:arm64', build)
            comparison = json.loads((report.parent / 'rolling-comparison.json').read_text())
            self.assertEqual(comparison['FV/SKY1_BL33_UEFI.fd']['status'], 'mismatch')
            self.assertIsNotNone(comparison['FV/SKY1_BL33_UEFI.fd']['rebuilt']['sha256'])
            self.assertEqual(comparison['FV/SKY1_BL33_UEFI.fd']['first_difference'],
                             {'offset': 0, 'rebuilt_byte': ord('c'), 'reference_byte': ord('v')})
            self.assertEqual(comparison['cix_flash_all.bin']['status'], 'rebuilt-unavailable')
            self.assertEqual((report.parent / 'iasl-used.txt').read_text().strip(), '20200925')

    def test_rolling_comparison_does_not_use_stale_binaries(self):
        with tempfile.TemporaryDirectory(prefix='rolling-comparison-') as directory:
            root = Path(directory)
            reference, rebuilt = root / 'reference', root / 'rebuilt'
            reference.mkdir()
            rebuilt.mkdir()
            vendor = reference / 'cix_flash_all.bin'
            candidate = rebuilt / vendor.name
            vendor.write_bytes(b'firmware')
            candidate.write_bytes(b'firmware')
            baseline = {name: payload_identity(rebuilt / name) for name in PAYLOADS}
            comparison = compare(rebuilt, reference, baseline)[vendor.name]
            self.assertEqual(comparison['status'], 'rebuilt-stale')
            self.assertIsNone(comparison['rebuilt'])
            candidate.write_bytes(b'firmware2')
            comparison = compare(rebuilt, reference, baseline)[vendor.name]
            self.assertEqual(comparison['first_difference'],
                             {'offset': 8, 'rebuilt_byte': ord('2'), 'reference_byte': None})

    def test_rolling_image_rejects_wrong_repository_digest_and_unsupported_iasl(self):
        helper = REPO_ROOT / 'scripts/ci/ensure_replay_buildbox_image.sh'
        with tempfile.TemporaryDirectory(prefix='rolling-image-') as directory:
            root = Path(directory)
            engine = fake_buildbox_engine(root)
            report = root / 'environment.txt'
            env = {**os.environ, 'EDK2_CIX_CONTAINER_RUNTIME': str(engine)}
            command = [str(helper), '--rolling-provenance', str(report), '--platform', 'linux/amd64']
            wrong_digest = subprocess.run(command, env={
                **env, 'FIXTURE_REPLAY_DIGESTS': 'other.example/base@sha256:' + 'd' * 64,
            }, capture_output=True, text=True)
            self.assertNotEqual(wrong_digest.returncode, 0)
            self.assertIn('Expected exactly one digest belonging to mcr.microsoft.com/devcontainers/base', wrong_digest.stderr)
            commands = [json.loads(line) for line in (root / 'engine.jsonl').read_text().splitlines()]
            self.assertEqual(commands[0], ['pull', '--platform', 'linux/amd64', 'mcr.microsoft.com/devcontainers/base:bookworm'])
            self.assertFalse(any(cmd[0] == 'build' for cmd in commands))
            incompatible = subprocess.run(command, env={**env, 'FIXTURE_REPLAY_IASL_RELEASE': '20260408'},
                                          capture_output=True, text=True)
            self.assertEqual(incompatible.returncode, 2)
            self.assertEqual(incompatible.stdout, '')
            self.assertIn('retained replay recipe cannot use this distro iASL', incompatible.stderr)
            self.assertIn('iasl_release=20260408', report.read_text())

    def test_rolling_replay_requires_a_reference_even_when_offline(self):
        with rendering_fixture() as repo:
            result = self.run_rendered_fixture(repo, 'rolling-bookworm-replay', '0')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('requires a published payload', result.stderr)
            self.assertFalse((repo / '.cache/delegated').exists())

    def test_targetless_make_dispatches_the_upstream_profile(self) -> None:
        result = subprocess.run(
            ["make", "--no-print-directory", "FIRST_OUTPUT_PROBE=1"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertIn("Resolving firmware profile: <default>", result.stderr)

    def test_default_product_follows_board(self) -> None:
        for board, product in (("O6", "orion-o6"), ("O6N", "orion-o6n")):
            with self.subTest(board=board):
                result = subprocess.run(
                    [
                        "make",
                        "--no-print-directory",
                        "-n",
                        "buildbox-firmware-build",
                        "FIRST_OUTPUT_PROBE=1",
                        f"FIRMWARE_BOARD={board}",
                    ],
                    cwd=REPO_ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertIn(f'FIRMWARE_PRODUCT="{product}"', result.stdout)

    def test_product_cannot_disagree_with_board(self) -> None:
        for mode in ("custom", "upstream"):
            result = subprocess.run(
                ["make", "--no-print-directory", "build", "FIRST_OUTPUT_PROBE=1",
                 "FIRMWARE_BOARD=O6", "FIRMWARE_PRODUCT=orion-o6n", f"ARTEFACT_MODE={mode}"],
                cwd=REPO_ROOT, capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Select only FIRMWARE_BOARD", result.stderr)
            self.assertNotIn("[build]", result.stderr)

    def test_help_has_one_board_selector_and_no_replacement_cix_advice(self) -> None:
        result = subprocess.run(["make", "--no-print-directory", "help-vars"],
                                cwd=REPO_ROOT, check=True, capture_output=True, text=True)
        self.assertIn("FIRMWARE_BOARD=O6|O6N", result.stdout)
        self.assertNotIn("FIRMWARE_PRODUCT=", result.stdout)
        self.assertNotIn("CIX early-boot", result.stdout)
        readme = (REPO_ROOT / 'README.md').read_text()
        self.assertNotIn('FIRMWARE_PRODUCT=<name>', readme)
        self.assertNotIn('RELEASE=edk2-202608/cix-', readme)
        self.assertNotIn('optional CIX early-boot', readme)

    def test_retained_source_wrappers_derive_product_and_reject_mismatch(self):
        candidates = os.environ.get('SOURCE_BOARD_CANDIDATES')
        refs = ([entry['new'] for entry in json.loads(Path(candidates).read_text())]
                if candidates else unofficial_firmware_refs(REPO_ROOT))
        snippets = set()
        for ref in refs:
            text = show_file(REPO_ROOT, ref, '.github/local/Makefile.local').decode()
            snippet = text[text.index('FIRMWARE_BOARD ?='):text.index('DEFAULT_FIRMWARE_TARGET :=')]
            if snippet in snippets:
                continue
            snippets.add(snippet)
            with tempfile.TemporaryDirectory(prefix='board-selector-') as tmp:
                root = Path(tmp)
                (root / 'Makefile').write_text(snippet + '\nall:\n\t@echo $(FIRMWARE_PRODUCT)\n')
                for board, product in (('O6', 'orion-o6'), ('O6N', 'orion-o6n')):
                    for explicit in ([], [f'FIRMWARE_PRODUCT={product}']):
                        result = subprocess.run(['make', '--no-print-directory', f'FIRMWARE_BOARD={board}', *explicit],
                                                cwd=root, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout.strip(), product)
                result = subprocess.run(['make', 'FIRMWARE_BOARD=O6N', 'FIRMWARE_PRODUCT=orion-o6'],
                                        cwd=root, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Select only FIRMWARE_BOARD', result.stderr)

    def test_replay_source_target_follows_release_version(self) -> None:
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "deterministic-replay",
                "FIRST_OUTPUT_PROBE=1",
                "REPLAY_VERSION=1.3.1",
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn(
            "Preparing replay-capable source target: edk2-202208/radxa-1.3.1",
            result.stderr,
        )
        self.assertNotIn("unofficial", result.stderr)

    def test_replay_defaults_to_radxa_1_3_3(self) -> None:
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "deterministic-replay",
                "FIRST_OUTPUT_PROBE=1",
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn(
            "Preparing replay-capable source target: edk2-202208/radxa-1.3.3",
            result.stderr,
        )


if __name__ == "__main__":
    unittest.main()
